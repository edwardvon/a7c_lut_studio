"""滤镜工坊真实目标预览：输入样张 → 目标滤镜（cube/DCP）→ 专业预调节 → PNG。

- 预览样张使用内置 RAW 已解码的 sRGB 预览与 camera-linear 缓存；
- cube 按输入域（display/linear/prophoto/camera）求值；
- DCP 通过 studio.dcp_render 在相机线性域上执行 HueSatMap/LookTable/ProfileToneCurve；
- 预调节使用 studio.pre_adjust 的真实调色算子（与后续训练烘焙目标共用数学）。
"""
from __future__ import annotations

import io
import re
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote

import numpy as np
from PIL import Image

import render as R

from . import config as C
from .dcp_render import DcpProfile, PROPHOTO_TO_SRGB, SRGB_TO_PROPHOTO, srgb_decode, srgb_encode
from .errors import StudioError
from .pre_adjust import apply_pre_adjust

_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
RAW_WHITE = 4096.0 / 16383.0
DCP_TARGET_SAT = 0.78
_DISPLAY_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float64)
PROPHOTO_GAMMA = 1.8
RESULT_CACHE_MAX = 16
TARGET_CACHE_MAX = 6
TABLE_CACHE_MAX = 4
PROFILE_CACHE_MAX = 4
ORIG_CACHE_MAX = 5
PREVIEW_MAX_SIDE = 1100
HIST_BINS = 64


def _histogram(after_u8: np.ndarray) -> dict:
    """计算成片的 RGB / 亮度直方图（归一化 0..1）与高光/阴影裁剪比例。"""
    arr = after_u8.reshape(-1, 3).astype(np.float32)
    luma = arr[:, 0] * 0.2126 + arr[:, 1] * 0.7152 + arr[:, 2] * 0.0722

    def counts(values: np.ndarray) -> np.ndarray:
        h, _ = np.histogram(values, bins=HIST_BINS, range=(0.0, 256.0))
        return h.astype(np.float64)

    channels = {
        "r": counts(arr[:, 0]),
        "g": counts(arr[:, 1]),
        "b": counts(arr[:, 2]),
        "luma": counts(luma),
    }
    all_counts = np.concatenate(list(channels.values()))
    nonzero = all_counts[all_counts > 0]
    scale = max(float(np.percentile(nonzero, 97)) if nonzero.size else 1.0, 1.0)

    def norm(h: np.ndarray) -> list[float]:
        return [round(min(1.0, float(v) / scale), 4) for v in h]

    max_c = arr.max(axis=1)
    total = max(float(arr.shape[0]), 1.0)
    clip_high = float(np.count_nonzero(max_c >= 254.0)) / total
    clip_low = float(np.count_nonzero(max_c <= 2.0)) / total
    return {
        "bins": HIST_BINS,
        **{k: norm(v) for k, v in channels.items()},
        "clip_highlight": round(clip_high, 4),
        "clip_shadow": round(clip_low, 4),
    }


def _resize_rgb(arr: np.ndarray, width: int, height: int) -> np.ndarray:
    """把 float RGB 数组缩放到目标尺寸（逐通道 LANCZOS）。"""
    chans = []
    for c in range(3):
        ch = np.asarray(arr[..., c], dtype=np.float32)
        chans.append(np.asarray(Image.fromarray(ch, mode="F").resize((width, height), Image.LANCZOS),
                                dtype=np.float64))
    return np.clip(np.stack(chans, axis=-1), 0.0, None)


def _fit_preview(orig: np.ndarray) -> np.ndarray:
    h, w = orig.shape[:2]
    if max(h, w) <= PREVIEW_MAX_SIDE:
        return orig
    scale = PREVIEW_MAX_SIDE / float(max(h, w))
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    return np.clip(_resize_rgb(orig, nw, nh), 0.0, 1.0)


def _png_bytes(arr_u8: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr_u8, mode="RGB").save(buf, format="PNG", compress_level=1)
    return buf.getvalue()


def load_cube_table(path: str | Path):
    """解析已校验的 3D cube 为 (size, dmin, dmax, table[b,g,r,3])。"""
    size = None
    dmin = np.zeros(3, dtype=np.float64)
    dmax = np.ones(3, dtype=np.float64)
    rows: list[tuple[float, float, float]] = []
    for raw in Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        toks = line.split()
        head = toks[0].upper()
        if head == "LUT_3D_SIZE":
            size = int(toks[1])
        elif head == "DOMAIN_MIN":
            dmin = np.array([float(v) for v in toks[1:4]], dtype=np.float64)
        elif head == "DOMAIN_MAX":
            dmax = np.array([float(v) for v in toks[1:4]], dtype=np.float64)
        elif head in ("TITLE", "LUT_1D_SIZE", "LUT_3D_INPUT_RANGE", "LUT_1D_INPUT_RANGE"):
            continue
        elif len(toks) == 3:
            rows.append((float(toks[0]), float(toks[1]), float(toks[2])))
    if size is None or len(rows) != size ** 3:
        raise ValueError("cube 数据不完整")
    table = np.asarray(rows, dtype=np.float64).reshape(size, size, size, 3)
    return size, dmin, dmax, table


def apply_cube_chunked(rgb01: np.ndarray, size: int, dmin: np.ndarray, dmax: np.ndarray,
                       table: np.ndarray, chunk: int = 120000) -> np.ndarray:
    """.cube 三线性插值（分块执行，R 最快 / G / B 最慢）。"""
    flat = np.asarray(rgb01, dtype=np.float64).reshape(-1, 3)
    out = np.empty_like(flat)
    span = np.maximum(dmax - dmin, 1e-9)
    for start in range(0, len(flat), chunk):
        part = flat[start:start + chunk]
        rgb = np.clip((part - dmin) / span, 0.0, 1.0)
        x = rgb * (size - 1)
        i0 = np.minimum(np.floor(x).astype(np.int64), size - 1)
        i1 = np.minimum(i0 + 1, size - 1)
        f = x - i0
        r0, g0, b0 = i0[:, 0], i0[:, 1], i0[:, 2]
        r1, g1, b1 = i1[:, 0], i1[:, 1], i1[:, 2]
        fr, fg, fb = f[:, 0:1], f[:, 1:2], f[:, 2:3]

        def at(r, g, b):
            return table[b, g, r]

        res = (((1 - fr) * (1 - fg) * (1 - fb)) * at(r0, g0, b0)
               + ((1 - fr) * (1 - fg) * fb) * at(r0, g0, b1)
               + ((1 - fr) * fg * (1 - fb)) * at(r0, g1, b0)
               + ((1 - fr) * fg * fb) * at(r0, g1, b1)
               + (fr * (1 - fg) * (1 - fb)) * at(r1, g0, b0)
               + (fr * (1 - fg) * fb) * at(r1, g0, b1)
               + (fr * fg * (1 - fb)) * at(r1, g1, b0)
               + (fr * fg * fb) * at(r1, g1, b1))
        out[start:start + chunk] = np.clip(res, 0.0, 1.0)
    return out.reshape(np.asarray(rgb01).shape)


def decode_png_rgb(png: bytes) -> np.ndarray:
    img = Image.open(io.BytesIO(png)).convert("RGB")
    return np.asarray(img, dtype=np.float64) / 255.0


def compute_histogram(after_u8: np.ndarray, graded: np.ndarray) -> dict:
    """当前效果图的 R/G/B/亮度直方图（256 档原始计数，供曲线页背景显示）。"""
    out = {}
    for idx, key in enumerate(("r", "g", "b")):
        counts = np.bincount(after_u8[..., idx].ravel(), minlength=256)
        out[key] = counts.tolist()
    luma = (graded[..., 0] * 0.2126 + graded[..., 1] * 0.7152 + graded[..., 2] * 0.0722)
    luma_u8 = np.clip(luma * 255.0 + 0.5, 0, 255).astype(np.uint8)
    out["luma"] = np.bincount(luma_u8.ravel(), minlength=256).tolist()
    return out


class StudioPreviewService:
    def __init__(self):
        self._lock = threading.Lock()
        self._results: "OrderedDict[str, dict]" = OrderedDict()
        self._targets: "OrderedDict[tuple, np.ndarray]" = OrderedDict()
        self._cubes: "OrderedDict[str, tuple]" = OrderedDict()
        self._profiles: "OrderedDict[str, DcpProfile]" = OrderedDict()
        self._origs: "OrderedDict[str, tuple]" = OrderedDict()
        self._look_inputs: "OrderedDict[str, np.ndarray]" = OrderedDict()
        self._look_bases: "OrderedDict[tuple, np.ndarray]" = OrderedDict()
        self._look_afters: "OrderedDict[tuple, np.ndarray]" = OrderedDict()

    # ---------------- 缓存 ----------------
    @staticmethod
    def _lru_put(cache: OrderedDict, key, value, limit: int):
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > limit:
            cache.popitem(last=False)

    @staticmethod
    def _builtin_paths(builtin_id: str) -> tuple[Path, Path]:
        bid = (builtin_id or "").strip()
        if not bid or not _ID_RE.match(bid) or bid in (".", ".."):
            raise StudioError(400, "bad_request", "内置预览图 ID 不合法")
        bdir = C.builtin_dir()
        match = None
        if bdir.is_dir():
            for p in bdir.iterdir():
                if p.is_file() and p.suffix.lower() == ".arw" and p.stem == bid:
                    match = p
                    break
        if match is None:
            raise StudioError(404, "not_found", f"内置预览图不存在：{bid}")
        png = C.builtin_cache_dir() / f"{bid}_preview.png"
        if not png.is_file():
            raise StudioError(503, "preview_not_ready", f"内置预览图尚未预处理：{bid}")
        return png, C.builtin_cache_dir() / f"{bid}_raw_linear.npz"

    def _cube_table(self, sha: str, path: Path):
        table = self._cubes.get(sha)
        if table is None:
            table = load_cube_table(path)
            self._lru_put(self._cubes, sha, table, TABLE_CACHE_MAX)
        return table

    def _dcp_profile(self, sha: str, source: bytes, filename: str) -> DcpProfile:
        prof = self._profiles.get(sha)
        if prof is None:
            prof = DcpProfile.from_bytes(source, filename)
            self._lru_put(self._profiles, sha, prof, PROFILE_CACHE_MAX)
        return prof

    # ---------------- 目标渲染 ----------------
    def _target_cube(self, table, input_domain: str, orig: np.ndarray,
                     raw_npz: Path) -> np.ndarray:
        size, dmin, dmax, cube = table
        h, w = orig.shape[:2]
        if input_domain == "camera":
            base = None
            if raw_npz.is_file():
                try:
                    arr = np.asarray(np.load(str(raw_npz))["arr"], dtype=np.float64)
                    if arr.shape[:2] != (h, w):
                        arr = _resize_rgb(arr, w, h)
                    base = np.clip(arr, 0.0, 1.0).reshape(-1, 3)
                except Exception:
                    base = None
            if base is None:
                # 非 RAW 缓存时用 inverse-ST 近似
                from render import srgb_to_base_linear
                base = srgb_to_base_linear(orig.reshape(-1, 3))
            out = apply_cube_chunked(base, size, dmin, dmax, cube)
            return out.reshape(h, w, 3).astype(np.float32)
        if input_domain == "linear":
            lin = srgb_decode(orig.reshape(-1, 3))
            out = apply_cube_chunked(lin, size, dmin, dmax, cube)
            disp = srgb_encode(out)
            return disp.reshape(h, w, 3).astype(np.float32)
        if input_domain == "prophoto":
            lin = srgb_decode(orig.reshape(-1, 3)) @ SRGB_TO_PROPHOTO.T
            coded = np.clip(lin, 0.0, 1.0) ** (1.0 / PROPHOTO_GAMMA)
            out = apply_cube_chunked(coded, size, dmin, dmax, cube)
            back = np.clip(out, 0.0, None) ** PROPHOTO_GAMMA
            disp = srgb_encode(np.clip(back @ PROPHOTO_TO_SRGB.T, 0.0, 1.0))
            return disp.reshape(h, w, 3).astype(np.float32)
        # display（默认）
        out = apply_cube_chunked(orig.reshape(-1, 3), size, dmin, dmax, cube)
        return out.reshape(h, w, 3).astype(np.float32)

    def _target_dcp(self, profile: DcpProfile, orig: np.ndarray, raw_npz: Path,
                    edit_path: Path | None = None,
                    target_sat: float = DCP_TARGET_SAT) -> np.ndarray:
        """DCP 目标对齐 v17 管线：Edit 渲染 → ProPhoto（color-only）→ 饱和度缩放。"""
        h, w = orig.shape[:2]
        if edit_path is None or not Path(edit_path).is_file():
            raise StudioError(422, "edit_required", "DCP 预览需要相机 Edit 渲染缓存")
        try:
            edit14 = np.asarray(np.load(str(edit_path)), dtype=np.float32)
        except Exception as exc:
            raise StudioError(422, "edit_required", f"读取 Edit 渲染缓存失败：{exc}") from exc
        if edit14.shape[:2] != (h, w):
            edit14 = _resize_rgb(edit14, w, h)
        edit01 = np.clip(edit14 / np.float32(16383.0), 0.0, 1.0)
        pro = srgb_decode(edit01) @ SRGB_TO_PROPHOTO.T
        out = profile.render(
            pro, ev=-profile.baseline_exposure_offset, apply_tone=False)
        out = np.asarray(out, dtype=np.float64).reshape(h, w, 3)
        y = out @ _DISPLAY_LUMA
        out = np.clip(y[..., None] + (out - y[..., None]) * float(target_sat), 0.0, 1.0)
        return out.astype(np.float32)

    # ---------------- 对外接口 ----------------
    def render(self, draft_id: str, source_dir: Path, draft: dict,
               builtin_id: str | None, pre_adjust_raw: dict | None,
               frame_assets: dict | None = None,
               edit_path: Path | None = None) -> dict:
        source = draft.get("source") or {}
        fmt = source.get("format")
        sha = source.get("sha256") or ""
        filename = source.get("filename") or ""
        stored = source.get("stored_name") or f"source.{fmt}"
        input_domain = draft.get("input_domain") or "display"
        if frame_assets is not None:
            image_id = str(frame_assets["id"])
            png_path = Path(frame_assets["preview"])
            raw_npz = Path(frame_assets["raw_linear"])
            image_key = f"frame:{image_id}"
            before_url = f"/api/studio/frames/{quote(image_id, safe='')}/preview"
        else:
            image_id = str(builtin_id or "")
            png_path, raw_npz = self._builtin_paths(image_id)
            image_key = f"builtin:{image_id}"
            before_url = f"/api/preview/builtin/{quote(image_id, safe='')}/preview"
        t0 = time.time()
        with self._lock:
            cached = self._origs.get(image_key)
            if cached is None:
                orig = _fit_preview(decode_png_rgb(png_path.read_bytes()))
                before_u8 = np.clip(orig * 255.0 + 0.5, 0, 255).astype(np.uint8)
                before_png = _png_bytes(before_u8)
                cached = (orig.astype(np.float32), before_u8, before_png)
                self._lru_put(self._origs, image_key, cached, ORIG_CACHE_MAX)
            else:
                self._origs.move_to_end(image_key)
            orig, before_u8, before_png = cached
            target_key = (sha, image_key, input_domain if fmt == "cube" else "dcp-v17", fmt)
            target = self._targets.get(target_key)
            if target is not None:
                self._targets.move_to_end(target_key)
            else:
                src_path = Path(source_dir) / stored
                if not src_path.is_file():
                    raise StudioError(404, "not_found", "草稿源文件缺失")
                try:
                    if fmt == "cube":
                        table = self._cube_table(sha, src_path)
                        target = self._target_cube(table, input_domain, orig, raw_npz)
                    elif fmt == "dcp":
                        profile = self._dcp_profile(sha, src_path.read_bytes(), filename)
                        target = self._target_dcp(profile, orig, raw_npz, edit_path)
                    else:
                        raise StudioError(422, "bad_source", f"不支持的来源格式：{fmt}")
                except StudioError:
                    raise
                except Exception as exc:
                    raise StudioError(422, "bad_source", f"目标渲染失败：{exc}") from exc
                self._lru_put(self._targets, target_key, target, TARGET_CACHE_MAX)

            raw_adj = pre_adjust_raw if pre_adjust_raw is not None else (draft.get("pre_adjust") or {})
            try:
                adj = C.normalize_pre_adjust(raw_adj)
            except ValueError as exc:
                raise StudioError(400, "bad_request", str(exc)) from exc
            graded = apply_pre_adjust(target, adj)

            after_u8 = np.clip(graded * 255.0 + 0.5, 0, 255).astype(np.uint8)
            after_png = _png_bytes(after_u8)

            pid = uuid.uuid4().hex
            self._results[pid] = {
                "before": before_png,
                "after": after_png,
                "before_arr": before_u8,
                "after_arr": after_u8,
                "diff": None,
                "width": int(after_u8.shape[1]),
                "height": int(after_u8.shape[0]),
                "at": time.time(),
            }
            self._results.move_to_end(pid)
            while len(self._results) > RESULT_CACHE_MAX:
                self._results.popitem(last=False)
            elapsed = int(round((time.time() - t0) * 1000))
            return {
                "preview_id": pid,
                "image_id": image_id,
                "format": fmt,
                "input_domain": input_domain,
                "width": int(after_u8.shape[1]),
                "height": int(after_u8.shape[0]),
                "pre_adjust": adj,
                "elapsed_ms": elapsed,
                "histogram": _histogram(after_u8),
                "urls": {
                    # 原片地址保持稳定（复用内置/自定义帧预览路由），避免调参时重复加载造成闪烁
                    "before": before_url,
                    "after": f"/api/studio/preview/{pid}/after",
                    "diff": f"/api/studio/preview/{pid}/diff",
                },
            }

    def render_look(self, draft_id: str, draft: dict, base_recipe: dict, recipe: dict,
                    builtin_id: str | None = None,
                    frame_assets: dict | None = None,
                    bake_info: dict | None = None) -> dict:
        """已有 Look 微调预览：before=源 Look，after=微调后 Look，均走机内前向模型。"""
        from . import look_edit as LE
        if frame_assets is not None:
            image_id = str(frame_assets["id"])
            raw_npz = Path(frame_assets["raw_linear"])
            image_key = f"frame:{image_id}"
        else:
            bid = str(builtin_id or "iso100")
            _png, raw_npz = self._builtin_paths(bid)
            image_id = bid
            image_key = f"builtin:{bid}"
        t0 = time.time()
        with self._lock:
            raw = self._look_inputs.get(image_key)
            if raw is None:
                if not raw_npz.is_file():
                    raise StudioError(404, "not_found", "预览帧线性缓存缺失")
                try:
                    arr = np.asarray(np.load(str(raw_npz))["arr"], dtype=np.float32)
                except Exception as exc:
                    raise StudioError(422, "bad_frame", f"读取预览帧失败：{exc}") from exc
                if arr.ndim != 3 or arr.shape[2] != 3:
                    raise StudioError(422, "bad_frame", "预览帧线性缓存格式错误")
                raw = arr
                self._lru_put(self._look_inputs, image_key, raw, ORIG_CACHE_MAX)
            else:
                self._look_inputs.move_to_end(image_key)
            h, w = raw.shape[:2]
            try:
                base_sha = LE.recipe_sha256(base_recipe)
                recipe_sha = LE.recipe_sha256(recipe)
            except Exception as exc:
                raise StudioError(422, "bad_look", f"Look 参数无法渲染：{exc}") from exc
            base_key = (image_key, base_sha)
            before_u8 = self._look_bases.get(base_key)
            if before_u8 is None:
                try:
                    base_look = LE.recipe_to_render_look(base_recipe)
                    base_adj = R._clamp_adjust(LE.recipe_defaults(base_recipe))
                    before_u8 = R._render_base(raw, base_look, base_adj, (h, w, 3))
                except Exception as exc:
                    raise StudioError(422, "bad_look", f"Look 参数无法渲染：{exc}") from exc
                self._lru_put(self._look_bases, base_key, before_u8, 6)
            else:
                self._look_bases.move_to_end(base_key)
            after_key = (image_key, recipe_sha)
            after_u8 = self._look_afters.get(after_key)
            if after_u8 is None:
                try:
                    edit_look = LE.recipe_to_render_look(recipe)
                    edit_adj = R._clamp_adjust(LE.recipe_defaults(recipe))
                    after_u8 = R._render_base(raw, edit_look, edit_adj, (h, w, 3))
                except Exception as exc:
                    raise StudioError(422, "bad_look", f"Look 参数无法渲染：{exc}") from exc
                self._lru_put(self._look_afters, after_key, after_u8, 12)
            else:
                self._look_afters.move_to_end(after_key)
            before_png = _png_bytes(before_u8)
            after_png = _png_bytes(after_u8)
            pid = uuid.uuid4().hex
            self._results[pid] = {
                "before": before_png,
                "after": after_png,
                "before_arr": before_u8,
                "after_arr": after_u8,
                "diff": None,
                "width": int(w),
                "height": int(h),
                "at": time.time(),
            }
            self._results.move_to_end(pid)
            while len(self._results) > RESULT_CACHE_MAX:
                self._results.popitem(last=False)
        elapsed = int(round((time.time() - t0) * 1000))
        quality = LE.look_quality(recipe)
        if bake_info:
            bq = bake_info.get("quality") or {}
            warnings = list(bq.get("warnings") or []) + list(quality.get("warnings") or [])
            if any(w.get("severity") == "error" for w in warnings):
                quality["level"] = "error"
            elif warnings:
                quality["level"] = "warn"
            else:
                quality["level"] = "ok"
            quality["warnings"] = warnings
            quality["stats"] = {**quality.get("stats", {}), **(bq.get("stats") or {})}
        return {
            "preview_id": pid,
            "image_id": image_id,
            "format": "look",
            "width": int(w),
            "height": int(h),
            "elapsed_ms": elapsed,
            "histogram": _histogram(after_u8),
            "effective": LE.effective_payload(recipe),
            "quality": quality,
            "bake": bake_info or {},
            "urls": {
                "before": f"/api/studio/preview/{pid}/before",
                "after": f"/api/studio/preview/{pid}/after",
                "diff": f"/api/studio/preview/{pid}/diff",
            },
        }

    def get_png(self, pid: str, kind: str) -> bytes:
        if kind not in ("before", "after", "diff"):
            raise StudioError(404, "not_found", "预览类型不存在")
        with self._lock:
            data = self._results.get(pid)
            if not data:
                raise StudioError(404, "not_found", "预览结果已过期，请重新调整")
            if kind == "diff" and data.get("diff") is None:
                diff_u8 = np.clip(
                    np.abs(data["after_arr"].astype(np.int16) - data["before_arr"].astype(np.int16)) * 4,
                    0, 255).astype(np.uint8)
                data["diff"] = _png_bytes(diff_u8)
            return data[kind]
