"""滤镜工坊训练引擎：目标烘焙、快速拟合、精训、指标、重放与对比图。

- 训练关键参数从本地 data/studio/training_params.json 读取（缺失时报明确错误）；
- 基础风格包从本地 data/studio/base_pack/ 读取；
- 训练帧：内置 assets/ 使用预解码 raw_linear 缓存，本地帧解码后缓存到 data/studio/frame_cache/；
- 最终条目经 backend/bundle.py 打包为 ZVLOOK01 v2 单 Look，并用独立解码字段重放校验。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image

import bundle as B
import look_schema as ls
import render as R

from . import config as C
from . import fitmath as F
from . import polish as PL
from . import preview as PV
from . import quickfit as Q
from .dcp_render import (
    PROPHOTO_TO_SRGB,
    SRGB_TO_PROPHOTO,
    DcpProfile,
    srgb_decode,
    srgb_encode,
)
from .pre_adjust import apply_pre_adjust, is_identity

PROPHOTO_GAMMA = 1.8
RAW_WHITE = 4096.0 / 16383.0
DCP_TARGET_SAT = 0.78
DISPLAY_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float64)
NEUTRAL_DEFAULTS = {
    "contrast": 0, "highlights": 0, "shadows": 0,
    "saturation": 0, "fade": 0, "strength10": 10,
}
NEUTRAL_ADJUST = dict(NEUTRAL_DEFAULTS)
REQUIRED_PARAM_KEYS = (
    "raw_white", "pixels_per_frame", "sample_seed", "coef_sample",
    "coef_shear", "coef_gain", "grid_model", "grid_lams", "grid_limits",
    "grid_deadband", "grid_neutral_anchor", "split_train_frac",
    "split_dev_frac", "split_seed",
)


class TrainingError(ValueError):
    """训练流程可预期的失败（参数缺失/帧不可用/样本不足等）。"""


class TrainingConfigError(TrainingError):
    """本地训练关键参数或基础风格包缺失/非法。"""


# ---------------------------------------------------------------- 本地配置

ADVANCED_OVERRIDE_KEYS = ("fit_matrix", "fit_gamma", "polish_rounds", "dcp_target_sat")


def normalize_training_overrides(raw) -> dict:
    """校验单次训练的高级参数覆盖（仅允许不影响本地私有常量的少量开关）。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise TrainingError("高级参数必须是对象")
    unknown = set(raw) - set(ADVANCED_OVERRIDE_KEYS)
    if unknown:
        raise TrainingError(f"不支持的高级参数：{', '.join(sorted(unknown))}")
    out: dict = {}
    for key in ("fit_matrix", "fit_gamma"):
        if key in raw:
            if not isinstance(raw[key], bool):
                raise TrainingError(f"{key} 必须是布尔值")
            out[key] = raw[key]
    if "polish_rounds" in raw:
        val = raw["polish_rounds"]
        if isinstance(val, bool):
            raise TrainingError("polish_rounds 必须是 0..3 的整数")
        try:
            rounds = int(val)
        except (TypeError, ValueError) as exc:
            raise TrainingError("polish_rounds 必须是 0..3 的整数") from exc
        if rounds < 0 or rounds > 3:
            raise TrainingError("polish_rounds 需在 0..3")
        out["polish_rounds"] = rounds
    if "dcp_target_sat" in raw:
        val = raw["dcp_target_sat"]
        if isinstance(val, bool):
            raise TrainingError("dcp_target_sat 必须是数值")
        try:
            sat = float(val)
        except (TypeError, ValueError) as exc:
            raise TrainingError("dcp_target_sat 必须是数值") from exc
        if not (0.0 <= sat <= 2.0):
            raise TrainingError("dcp_target_sat 需在 0..2")
        out["dcp_target_sat"] = sat
    return out


def apply_training_overrides(params: dict, overrides: dict | None) -> dict:
    clean = normalize_training_overrides(overrides)
    if not clean:
        return params
    merged = dict(params)
    merged.update(clean)
    return merged


def load_training_params(overrides: dict | None = None) -> dict:
    path = C.training_params_path()
    if not path.is_file():
        raise TrainingConfigError(
            "缺少本地训练关键参数：请配置 data/studio/training_params.json"
            "（可用环境变量 LUT_STUDIO_TRAINING_PARAMS 指定），该文件不入公开仓库")
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TrainingConfigError(f"训练关键参数文件无法解析：{exc}") from exc
    if not isinstance(data, dict):
        raise TrainingConfigError("训练关键参数文件格式错误（应为 JSON 对象）")
    missing = [k for k in REQUIRED_PARAM_KEYS if k not in data]
    if missing:
        raise TrainingConfigError("训练关键参数文件缺少字段：" + ", ".join(missing))
    try:
        out = {
            "raw_white": float(data["raw_white"]),
            "pixels_per_frame": int(data["pixels_per_frame"]),
            "sample_seed": int(data["sample_seed"]),
            "coef_sample": int(data["coef_sample"]),
            "coef_shear": int(data["coef_shear"]),
            "coef_gain": [int(v) for v in data["coef_gain"]],
            "grid_model": str(data["grid_model"]),
            "grid_lams": [float(v) for v in data["grid_lams"]],
            "grid_limits": data["grid_limits"],
            "grid_deadband": int(data["grid_deadband"]),
            "grid_neutral_anchor": float(data["grid_neutral_anchor"]),
            "split_train_frac": float(data["split_train_frac"]),
            "split_dev_frac": float(data["split_dev_frac"]),
            "split_seed": int(data["split_seed"]),
            "max_compare_frames": int(data.get("max_compare_frames", 5)),
            # v17 生产配置（原管线 fit_18 固定 --fit-matrix --fit-gamma + polish）
            "fit_matrix": bool(data.get("fit_matrix", True)),
            "fit_gamma": bool(data.get("fit_gamma", True)),
            "polish_rounds": int(data.get("polish_rounds", 1)),
            "polish_samples": int(data.get("polish_samples", 3000)),
            "polish_nfev": int(data.get("polish_nfev", 180)),
            "coef_prior": str(data.get("coef_prior", "identity")),
            "f_scale": float(data.get("f_scale", 2.5)),
            "matrix_band": [float(v) for v in data.get("matrix_band", [900, 1215])],
            "matrix_prior_weight": float(data.get("matrix_prior_weight", 7.0)),
            "dcp_target_sat": float(data.get("dcp_target_sat", 0.78)),
            "dcp_tone": str(data.get("dcp_tone", "color-only")),
        }
    except (TypeError, ValueError) as exc:
        raise TrainingConfigError(f"训练关键参数非法：{exc}") from exc
    if out["raw_white"] <= 0 or out["pixels_per_frame"] < 2000:
        raise TrainingConfigError("训练关键参数超出合理范围")
    if len(out["coef_gain"]) != 2:
        raise TrainingConfigError("coef_gain 必须是 [下限, 上限]")
    if len(out["matrix_band"]) != 2:
        raise TrainingConfigError("matrix_band 必须是 [下限, 上限]")
    if not (0.0 <= out["dcp_target_sat"] <= 2.0):
        raise TrainingConfigError("dcp_target_sat 超出合理范围")
    if out["dcp_tone"] != "color-only":
        raise TrainingConfigError("v17 对齐要求 dcp_tone=color-only")
    F._validate_grid_model(out["grid_model"])
    if overrides:
        out = apply_training_overrides(out, overrides)
    return out


def coef_bounds(params: dict) -> tuple[np.ndarray, np.ndarray]:
    shear = int(params["coef_shear"])
    lo_g, hi_g = params["coef_gain"]
    lo = np.array([-shear] * 4 + [int(lo_g)] * 4, dtype=np.int64)
    hi = np.array([shear] * 4 + [int(hi_g)] * 4, dtype=np.int64)
    return np.clip(lo, F.COEF_LO, F.COEF_HI), np.clip(hi, F.COEF_LO, F.COEF_HI)


def grid_limits_array(value) -> np.ndarray:
    if isinstance(value, (int, float)):
        lim = int(value)
        if not 1 <= lim <= 63:
            raise TrainingConfigError("grid_limits 需在 1..63")
        # 与 v17 / fit_target --grid-limits 一致：逐节点按默认 profile 比例缩放
        return F.scaled_grid_limits(lim)
    arr = np.asarray(value, dtype=int)
    if arr.shape != (405, 3):
        raise TrainingConfigError("grid_limits 需为整数或 405×3 数组")
    return np.clip(arr, 1, 63)


def load_base_pack() -> dict:
    path = C.base_pack_path()
    if not path.is_file():
        raise TrainingConfigError(
            f"基础风格包未就绪：缺少 {path.name}（应放在本地 data/studio/base_pack/，"
            "可用 LUT_STUDIO_BASE_PACK 指定）")
    try:
        data = json.loads(path.read_text("utf-8"))
        table = data["table"]
        matrix = [int(v) for v in table["matrix_q10"]]
        gamma = [int(v) for v in table["gamma96"]]
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise TrainingConfigError(f"基础风格包无法读取：{exc}") from exc
    if len(matrix) != 9 or len(gamma) != 96:
        raise TrainingConfigError("基础风格包 matrix/gamma 维度非法")
    return {"style": data.get("style"), "matrix_q10": matrix, "gamma96": gamma}


# ---------------------------------------------------------------- 帧加载

def resolve_frame(frame_id: str) -> dict:
    for item in C.list_training_frames():
        if item["id"] == frame_id:
            for source, folder in C.training_frame_dirs():
                if source != item["source"]:
                    continue
                path = folder / item["filename"]
                if path.is_file():
                    return {**item, "path": path}
    raise TrainingError(f"训练帧不可用：{frame_id}")


def frame_cache_paths(item: dict, max_side: int = 1100, scale: int = 4) -> tuple[Path, Path]:
    """返回 (raw_linear.npz, preview.png) 缓存路径。"""
    path = Path(item["path"])
    if item["source"] == "builtin":
        cache_dir = C.builtin_cache_dir()
        stem = Path(item["filename"]).stem
        return (cache_dir / f"{stem}_raw_linear.npz",
                cache_dir / f"{stem}_preview.png")
    cache_dir = C.studio_data_dir() / "frame_cache"
    stat = path.stat()
    key = hashlib.sha1(
        f"{path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}|{max_side}|{scale}".encode("utf-8")
    ).hexdigest()[:16]
    prefix = "custom" if item["source"] == "custom" else "local"
    return (cache_dir / f"{prefix}_{path.stem}_{key}.npz",
            cache_dir / f"{prefix}_{path.stem}_{key}_preview.png")


def frame_edit_path(item: dict, max_side: int = 1100, scale: int = 4) -> Path:
    """相机 Edit 渲染缓存（显示域 14-bit uint16，形状与 raw_linear 对齐）。"""
    npz_path, _png = frame_cache_paths(item, max_side, scale)
    return npz_path.with_name(npz_path.stem + "_edit14.npy")


def ensure_frame_edit(frame_id: str, max_side: int = 1100, scale: int = 4) -> Path:
    """确保帧的相机 Edit 渲染缓存存在（v17 DCP 目标口径：Edit → color-only）。"""
    item = resolve_frame(frame_id)
    path = item["path"]
    edit_path = frame_edit_path(item, max_side, scale)
    if edit_path.is_file():
        return edit_path
    with _FRAME_ASSET_LOCK:
        if edit_path.is_file():
            return edit_path
        try:
            data = path.read_bytes()
            R.decode_arw_base_linear(data, max_side=max_side, scale=scale,
                                     edit_cache=edit_path)
        except R.ArwUnavailable as exc:
            raise TrainingError(f"Edit 渲染缓存生成失败（{item['filename']}）：{exc}") from exc
        except Exception as exc:
            raise TrainingError(f"Edit 渲染缓存生成失败（{item['filename']}）：{exc}") from exc
        if not edit_path.is_file():
            raise TrainingError(f"Edit 渲染缓存未生成（{item['filename']}）")
    return edit_path


def load_frame_edit(frame_id: str, max_side: int = 1100, scale: int = 4) -> np.ndarray:
    """读取相机 Edit 渲染（显示域 sRGB 0..1，float32，(H,W,3)）。"""
    p = ensure_frame_edit(frame_id, max_side, scale)
    arr = np.asarray(np.load(str(p)), dtype=np.float32)
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise TrainingError("Edit 渲染缓存形状异常")
    return np.clip(arr / np.float32(16383.0), 0.0, 1.0)


def load_frame_linear(frame_id: str, max_side: int = 1100, scale: int = 4) -> np.ndarray:
    """读取/解码训练帧的相机线性数组（float32 归一化到 0..1 附近）。"""
    item = resolve_frame(frame_id)
    path = item["path"]
    cache, _png = frame_cache_paths(item, max_side, scale)
    if cache.is_file():
        try:
            arr = np.asarray(np.load(str(cache))["arr"], dtype=np.float32)
            if arr.ndim == 3 and arr.shape[2] == 3:
                return arr
        except Exception:
            pass
    try:
        data = path.read_bytes()
        arr, _ow, _oh = R._load_or_decode_arw(data, cache, max_side, scale)
    except R.ArwUnavailable as exc:
        raise TrainingError(f"训练帧解码失败（{item['filename']}）：{exc}") from exc
    except Exception as exc:
        raise TrainingError(f"训练帧读取失败（{item['filename']}）：{exc}") from exc
    if not cache.is_file():
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_name(cache.name + ".tmp.npz")
            np.savez(str(tmp), arr=np.asarray(arr, dtype=np.float32))
            os.replace(tmp, cache)
        except Exception:
            pass
    return np.asarray(arr, dtype=np.float32)


_FRAME_ASSET_LOCK = threading.Lock()


def ensure_frame_assets(frame_id: str, max_side: int = 1100, scale: int = 4) -> dict:
    """确保训练帧的 raw_linear.npz 与 preview.png 都已生成（自定义/本地帧按需解码）。"""
    item = resolve_frame(frame_id)
    path = item["path"]
    npz_path, png_path = frame_cache_paths(item, max_side, scale)
    if npz_path.is_file() and png_path.is_file():
        return {"item": item, "raw_linear": npz_path, "preview": png_path}
    with _FRAME_ASSET_LOCK:
        if npz_path.is_file() and png_path.is_file():
            return {"item": item, "raw_linear": npz_path, "preview": png_path}
        try:
            data = path.read_bytes()
            result = R.render_original(data, max_side=max_side, name=item["filename"],
                                       arw_cache=npz_path)
        except R.ArwUnavailable as exc:
            raise TrainingError(f"训练帧解码失败（{item['filename']}）：{exc}") from exc
        except Exception as exc:
            raise TrainingError(f"训练帧读取失败（{item['filename']}）：{exc}") from exc
        png_path.parent.mkdir(parents=True, exist_ok=True)
        png_path.write_bytes(result["before_png"])
    return {"item": item, "raw_linear": npz_path, "preview": png_path}


# ---------------------------------------------------------------- 目标流水线

def edit_proxy_from_lin(lin01: np.ndarray) -> np.ndarray:
    """用 Standard 基座近似相机 Edit 渲染（仅用于中性轴曲线等无真实 ARW 场景）。"""
    flat = np.asarray(lin01, dtype=np.float64).reshape(-1, 3)
    out = R._render_base(flat, R._stock_look(), NEUTRAL_ADJUST, (len(flat), 1, 3))
    return out.reshape(-1, 3).astype(np.float64) / 255.0


class TargetPipeline:
    """与 studio.preview 一致的目标滤镜 + 预调烘焙实现（作用于像素数组）。

    DCP 对齐 v17 管线：相机 Edit 渲染 → linear sRGB → linear ProPhoto(D50)
    → portable look（color-only，跳过 ProfileToneCurve，忽略 ColorMatrix）
    → 饱和度缩放（默认 0.78）→ 预调烘焙。
    """

    def __init__(self, draft: dict, folder: Path, raw_white: float = RAW_WHITE,
                 dcp_target_sat: float = DCP_TARGET_SAT):
        source = draft.get("source") or {}
        self.fmt = source.get("format")
        self.filename = source.get("filename") or ""
        self.input_domain = draft.get("input_domain") or "display"
        self.adj = C.normalize_pre_adjust(draft.get("pre_adjust") or {})
        self.identity_pre = is_identity(self.adj)
        self.raw_white = float(raw_white)
        self.dcp_target_sat = float(dcp_target_sat)
        src_path = Path(folder) / (source.get("stored_name") or f"source.{self.fmt}")
        if not src_path.is_file():
            raise TrainingError("草稿源文件缺失")
        self._cube = None
        self._profile = None
        try:
            if self.fmt == "cube":
                self._cube = PV.load_cube_table(src_path)
            elif self.fmt == "dcp":
                self._profile = DcpProfile.from_bytes(src_path.read_bytes(), self.filename)
            else:
                raise TrainingError(f"不支持的来源格式：{self.fmt}")
        except TrainingError:
            raise
        except Exception as exc:
            raise TrainingError(f"目标滤镜加载失败：{exc}") from exc

    def render(self, lin01: np.ndarray, s2: np.ndarray,
               edit01: np.ndarray | None = None) -> np.ndarray:
        lin = np.asarray(lin01, dtype=np.float64).reshape(-1, 3)
        disp = np.asarray(s2, dtype=np.float64).reshape(-1, 3)
        if self.fmt == "cube":
            size, dmin, dmax, table = self._cube
            if self.input_domain == "camera":
                out = PV.apply_cube_chunked(np.clip(lin, 0.0, 1.0), size, dmin, dmax, table)
            elif self.input_domain == "linear":
                out = PV.apply_cube_chunked(srgb_decode(disp), size, dmin, dmax, table)
                out = srgb_encode(out)
            elif self.input_domain == "prophoto":
                linp = srgb_decode(disp) @ SRGB_TO_PROPHOTO.T
                coded = np.clip(linp, 0.0, 1.0) ** (1.0 / PROPHOTO_GAMMA)
                out = PV.apply_cube_chunked(coded, size, dmin, dmax, table)
                back = np.clip(out, 0.0, None) ** PROPHOTO_GAMMA
                out = srgb_encode(np.clip(back @ PROPHOTO_TO_SRGB.T, 0.0, 1.0))
            else:
                out = PV.apply_cube_chunked(disp, size, dmin, dmax, table)
        else:
            if edit01 is None:
                edit01 = edit_proxy_from_lin(lin)
            edit = np.asarray(edit01, dtype=np.float64).reshape(-1, 3)
            pro = srgb_decode(edit) @ SRGB_TO_PROPHOTO.T
            out = self._profile.render(
                pro, ev=-self._profile.baseline_exposure_offset,
                apply_tone=False)
            out = np.asarray(out, dtype=np.float64).reshape(-1, 3)
            out = np.clip(out, 0.0, 1.0)
            if abs(self.dcp_target_sat - 1.0) > 1e-9:
                y = out @ DISPLAY_LUMA
                out = np.clip(y[:, None] + (out - y[:, None]) * self.dcp_target_sat,
                              0.0, 1.0)
        return np.clip(np.asarray(out, dtype=np.float64), 0.0, 1.0)

    def target(self, lin01: np.ndarray, s2: np.ndarray,
               edit01: np.ndarray | None = None) -> np.ndarray:
        out = self.render(lin01, s2, edit01)
        if not self.identity_pre:
            out = apply_pre_adjust(out.reshape(-1, 3), self.adj).reshape(out.shape)
        return np.clip(out, 0.0, 1.0)


# ---------------------------------------------------------------- recipe / 打包

def make_recipe(params_out: dict, meta: dict) -> dict:
    rot_t = ls._rot_model(list(ls.REFERENCE_T))
    coef8 = [int(v) for v in params_out["coef8"]]
    base_model = [c - int(t) for c, t in zip(coef8, rot_t)]
    recipe = {
        "schema": ls.SCHEMA_V2,
        "id": meta["look_id"],
        "name": meta["look_name"],
        "revision": int(meta.get("revision", 1)),
        "matrix": [int(v) for v in params_out["matrix"]],
        "coef24": base_model + [0] * 16,
        "gamma96": [int(v) for v in params_out["gamma96"]],
        "grid_enabled": bool(params_out.get("grid_enabled")),
        "grid_1620": [int(w) for w in (params_out.get("grid_1620") or [])],
        "defaults": dict(NEUTRAL_DEFAULTS),
    }
    return ls.validate_recipe(recipe)


def build_single_pack(params_out: dict, meta: dict, version: int = 2) -> tuple[dict, bytes]:
    recipe = make_recipe(params_out, meta)
    data = B.build_bundle([recipe], version=version)
    info = B.parse_bundle(data)  # 回读自检
    if info["count"] != 1 or info["version"] != version:
        raise TrainingError("打包回读自检失败")
    return recipe, data


def _grid_stats(grid: np.ndarray) -> dict:
    return {
        "nonzero": int(np.count_nonzero(grid)),
        "min": int(grid.min()),
        "max": int(grid.max()),
        "rms": round(float(np.sqrt(np.mean(np.asarray(grid, dtype=np.float64) ** 2))), 3),
    }


_DISPLAY_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float64)


def compute_review_curves(draft: dict, folder: Path, params_out: dict,
                          grid_model: str = "nonlinear", points: int = 96,
                          dcp_target_sat: float | None = None) -> dict:
    """结果页曲线：横轴为 Standard 渲染参考亮度（0→1），纵轴为最终显示域响应。

    先按 Standard 基座的中性响应反查相机线性输入，使横轴均匀铺满 0..1
    （避免直接在线性 0..1 上采样时 0.3 以后全部顶到 1 的“探顶”观感）；
    目标与模型仍在同一相机线性输入点上求值，只是展示坐标系换成显示参考域。
    """
    base = load_base_pack()
    dense = np.linspace(0.0, 1.0, 2049)
    dense_rgb = np.repeat(dense[:, None], 3, axis=1)
    ref_dense = F.stage2(dense_rgb, base["matrix_q10"], base["gamma96"]) @ _DISPLAY_LUMA
    keep = np.r_[True, np.diff(ref_dense) > 1e-7]
    xp = ref_dense[keep]
    fp = dense[keep]
    xs_ref = np.linspace(0.0, 1.0, points)
    xs_lin = np.interp(xs_ref, xp, fp)
    lin = np.repeat(xs_lin[:, None], 3, axis=1)
    s2 = F.stage2(lin, base["matrix_q10"], base["gamma96"])
    pipeline = TargetPipeline(
        draft, folder, RAW_WHITE,
        dcp_target_sat=DCP_TARGET_SAT if dcp_target_sat is None else float(dcp_target_sat))
    target = pipeline.target(
        lin, s2, edit_proxy_from_lin(lin) if pipeline.fmt == "dcp" else None)
    pre = F.student_prefix(lin, params_out["matrix"], params_out["gamma96"],
                           params_out["coef8"])
    if params_out.get("grid_enabled") and params_out.get("grid_1620"):
        grid = F.unpack_grid(params_out["grid_1620"])
        post = F.apply_grid(pre, grid, grid_model or "nonlinear")
    else:
        post = np.clip(pre, 0.0, 1.0)
    target_luma = np.clip(target @ _DISPLAY_LUMA, 0.0, 1.0)
    model_luma = np.clip(post @ _DISPLAY_LUMA, 0.0, 1.0)

    def _rgb_channels(rgb):
        arr = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
        return {
            ch: [round(float(v), 4) for v in arr[:, i]]
            for i, ch in enumerate(("r", "g", "b"))
        }

    return {
        "curve_axis": "standard_display_ref",
        "target_curve": [round(float(v), 4) for v in target_luma],
        "model_curve": [round(float(v), 4) for v in model_luma],
        "target_rgb": _rgb_channels(target),
        "model_rgb": _rgb_channels(post),
    }


# ---------------------------------------------------------------- 划分 / 采样 / 指标

def split_groups(labels: np.ndarray, *, train_frac: float, dev_frac: float,
                 seed: int, min_groups: int = 3) -> dict:
    labels = np.asarray(labels)
    uniq, inverse = np.unique(labels, return_inverse=True)
    n = len(uniq)
    if n < min_groups:
        raise TrainingError(
            f"训练帧不足：场景组需要至少 {min_groups} 个（当前 {n} 个），"
            "请多选几张不同训练帧")
    order = np.random.default_rng(seed).permutation(n)
    n_train = max(1, int(round(n * train_frac)))
    n_dev = max(1, int(round(n * dev_frac)))
    if n_train + n_dev >= n:
        n_train = max(1, n - 2)
        n_dev = 1
    parts = dict(train=order[:n_train], dev=order[n_train:n_train + n_dev],
                 test=order[n_train + n_dev:])
    out = {}
    for name, idx in parts.items():
        keep = np.zeros(n, bool)
        keep[idx] = True
        out[name] = np.flatnonzero(keep[inverse])
    out["groups"] = {name: [str(int(uniq[i])) for i in idx] for name, idx in parts.items()}
    return out


def _split_masks(labels: np.ndarray, splits: dict) -> dict:
    masks = {}
    for name in ("train", "dev", "test"):
        keep = np.zeros(len(labels), bool)
        keep[splits[name]] = True
        masks[name] = keep
    return masks


def _metrics_block(pre: np.ndarray, post: np.ndarray, target: np.ndarray,
                   splits_masks: dict | None) -> dict:
    lum = F.luma_mask(target)
    out = {}
    names = [("all", None)]
    if splits_masks:
        names += list(splits_masks.items())
    for name, keep in names:
        mask = lum if keep is None else (lum & keep)
        block = {
            "pre": F.evaluate(pre, target, mask),
            "post": F.evaluate(post, target, mask),
        }
        block["qualify"] = F.qualify(block["post"], block["pre"])
        out[name] = block
    return out


def _replay_check(params_out: dict, meta: dict, pre: np.ndarray | None,
                  target: np.ndarray | None, grid_model: str,
                  baseline_metrics: dict | None) -> tuple[dict, bytes]:
    recipe, data = build_single_pack(params_out, meta, version=2)
    info = B.parse_bundle(data)
    ent = info["entries"][0]
    fitted_grid = (F.unpack_grid(params_out["grid_1620"])
                   if params_out.get("grid_enabled") else np.zeros((405, 3), dtype=int))
    decoded_grid = (F.unpack_grid(ent["grid_1620"])
                    if ent["grid_enabled"] else np.zeros((405, 3), dtype=int))
    equal = {
        "matrix": [int(v) for v in params_out["matrix"]] == [int(v) for v in ent["matrix"]],
        "gamma96": [int(v) for v in params_out["gamma96"]] == [int(v) for v in ent["gamma96"]],
        "coef8": [int(v) for v in params_out["coef8"]] == [int(v) for v in ent["model_coef8"]],
        "grid": bool(np.array_equal(fitted_grid, decoded_grid)),
        "version": info["version"] == 2 and info["entry_size"] == ls.BUNDLE_ENTRY_SIZE_V2,
    }
    max_de00_delta = None
    consistency = None
    if pre is not None and target is not None:
        # 重放直接用解码字段重算 post；pre 已由拟合参数算出，二者系数相等时 pre 一致
        post_decoded = F.apply_grid(pre, decoded_grid, grid_model)
        mask = F.luma_mask(target)
        m = F.evaluate(post_decoded, target, mask)
        consistency = round(float(m["de00_mean"]), 9)
        if baseline_metrics is not None:
            max_de00_delta = abs(float(m["de00_mean"]) - float(baseline_metrics["post"]["de00_mean"]))
    passed = all(equal.values()) and (
        max_de00_delta is None or max_de00_delta < 1e-9)
    replay = {
        "passed": bool(passed),
        "equal": equal,
        "version": info["version"],
        "entry_size": info["entry_size"],
        "entry_bytes": info["size"],
        "entry_crc": ent["entry_crc"],
        "entry_sha256": hashlib.sha256(ent["entry"]).hexdigest(),
        "bundle_sha256": info["sha256"],
        "decoded_de00_mean": consistency,
        "max_de00_delta": max_de00_delta,
    }
    return replay, data


# ---------------------------------------------------------------- 快速拟合

def train_quick(draft: dict, folder: Path, progress) -> dict:
    source = draft.get("source") or {}
    if source.get("format") != "cube":
        raise TrainingError("DCP 不支持快速拟合，请使用精训")
    if (draft.get("input_domain") or "display") != "display":
        raise TrainingError("快速拟合仅支持显示域 .cube（当前输入域不是 display）")
    base_pack = load_base_pack()
    progress("拟合色调曲线与矩阵", 15, "基于 cube 格点与基础风格包")
    adj = C.normalize_pre_adjust(draft.get("pre_adjust") or {})
    src_path = folder / (source.get("stored_name") or "source.cube")
    qp = Q.fit_cube(src_path, base_pack, "display", None if is_identity(adj) else adj)
    params_out = {
        "matrix": qp["matrix"],
        "gamma96": qp["gamma96"],
        "coef8": qp["coef8"],
        "grid_enabled": qp["grid_enabled"],
        "grid_1620": qp["grid_1620"],
    }
    grid = np.asarray(qp["grid"], dtype=int)
    progress("重放校验", 45, "打包 v2 条目并独立解码")
    pipeline = TargetPipeline(draft, folder)

    # 评估样本：内置默认帧（iso100）抽样，不依赖训练帧选择
    eval_lin = eval_target = eval_pre = eval_post = None
    metrics = {}
    eval_frame = _pick_eval_builtin()
    if eval_frame is not None:
        progress("评估拟合残差", 55, f"样张 {eval_frame['filename']}")
        arr = load_frame_linear(eval_frame["id"])
        flat = np.asarray(arr, dtype=np.float64).reshape(-1, 3)
        rng = np.random.default_rng(0)
        n = min(24000, len(flat))
        idx = rng.choice(len(flat), size=n, replace=False)
        eval_lin = flat[idx]
        s2 = F.stage2(eval_lin, base_pack["matrix_q10"], base_pack["gamma96"])
        eval_edit = None
        if pipeline.fmt == "dcp":
            try:
                eval_arr = load_frame_edit(eval_frame["id"])
                eval_edit = np.asarray(eval_arr, dtype=np.float64).reshape(-1, 3)[idx]
            except TrainingError:
                eval_edit = edit_proxy_from_lin(eval_lin)
        eval_target = pipeline.target(eval_lin, s2, eval_edit)
        eval_pre = F.student_prefix(
            eval_lin, params_out["matrix"], params_out["gamma96"], params_out["coef8"])
        eval_post = F.apply_grid(eval_pre, grid, "nonlinear")
        metrics = _metrics_block(eval_pre, eval_post, eval_target, None)
    replay, bundle = _replay_check(
        params_out, draft.get("meta") or {}, eval_pre, eval_target, "nonlinear",
        metrics.get("all") if metrics else None)
    summary = {
        "matrix": params_out["matrix"],
        "gamma96": params_out["gamma96"],
        "coef8": params_out["coef8"],
        "grid_enabled": params_out["grid_enabled"],
        "grid_1620": params_out["grid_1620"],
    }
    return {
        "mode": "quick",
        "mode_label": "快速拟合",
        "params_out": summary,
        "metrics": metrics,
        "replay": replay,
        "bundle": bundle,
        "grid_total": grid,
        "grid_model": "nonlinear",
        "fit_info": qp["fit"],
        "training": {
            "mode": "quick",
            "eval_frame": eval_frame["filename"] if eval_frame else None,
            "pixels": int(len(eval_lin)) if eval_lin is not None else 0,
            "frames": [{"id": eval_frame["id"], "filename": eval_frame["filename"],
                        "source": eval_frame["source"], "pixels": int(len(eval_lin))}]
            if eval_frame is not None else [],
            "synthetic": qp["fit"],
        },
    }


def _pick_eval_builtin() -> dict | None:
    frames = [f for f in C.list_training_frames() if f["source"] == "builtin"]
    for f in frames:
        stem = Path(f["filename"]).stem
        if (C.builtin_cache_dir() / f"{stem}_raw_linear.npz").is_file():
            if stem == "iso100":
                return f
    for f in frames:
        stem = Path(f["filename"]).stem
        if (C.builtin_cache_dir() / f"{stem}_raw_linear.npz").is_file():
            return f
    return None


# ---------------------------------------------------------------- 精训

def train_precise(draft: dict, folder: Path, frame_ids: list[str], progress,
                  params: dict | None = None) -> dict:
    params = params or load_training_params()
    base_pack = load_base_pack()
    bounds = coef_bounds(params)
    limits = grid_limits_array(params["grid_limits"])
    source = draft.get("source") or {}
    pipeline = TargetPipeline(
        draft, folder, params["raw_white"],
        dcp_target_sat=float(params.get("dcp_target_sat", DCP_TARGET_SAT)))
    need_edit = pipeline.fmt == "dcp"
    base_matrix = base_pack["matrix_q10"]
    base_gamma = base_pack["gamma96"]

    progress("加载训练帧", 8, f"共 {len(frame_ids)} 张")
    lins, labels, frame_infos = [], [], []
    edit_lins: list[np.ndarray] = []
    rng = np.random.default_rng(params["sample_seed"])
    for gi, fid in enumerate(frame_ids):
        arr = load_frame_linear(fid)
        flat = np.asarray(arr, dtype=np.float64).reshape(-1, 3)
        n = min(int(params["pixels_per_frame"]), len(flat))
        idx = rng.choice(len(flat), size=n, replace=False)
        lins.append(flat[idx])
        if need_edit:
            edit_arr = load_frame_edit(fid)
            if edit_arr.shape[:2] != arr.shape[:2]:
                raise TrainingError(f"Edit 渲染缓存与原始帧尺寸不一致（{fid}）")
            edit_lins.append(np.asarray(edit_arr, dtype=np.float64).reshape(-1, 3)[idx])
        labels.append(np.full(n, gi, dtype=np.int64))
        item = resolve_frame(fid)
        frame_infos.append({
            "id": fid, "filename": item["filename"], "source": item["source"],
            "pixels": int(n), "height": int(arr.shape[0]), "width": int(arr.shape[1]),
        })
        progress("加载训练帧", 8 + int(27 * (gi + 1) / max(len(frame_ids), 1)),
                 f"{item['filename']}（{arr.shape[1]}×{arr.shape[0]}）")
    lin = np.concatenate(lins, axis=0)
    labels = np.concatenate(labels)
    del lins
    lin_edit = np.concatenate(edit_lins, axis=0) if edit_lins else None
    del edit_lins
    progress("求值训练目标（含预调）", 38, f"{len(lin)} 采样像素")
    s2 = F.stage2(lin, base_matrix, base_gamma)
    target = pipeline.target(lin, s2, lin_edit)
    del lin_edit
    progress("划分场景组", 46, "整帧划分 train / dev / test")
    splits = split_groups(
        labels, train_frac=params["split_train_frac"], dev_frac=params["split_dev_frac"],
        seed=params["split_seed"])
    train_idx, dev_idx = splits["train"], splits["dev"]
    masks = _split_masks(labels, splits)

    progress("拟合 coef8", 52, "8 项色度系数最小二乘")
    coef8, fit_rms = F.fit_coef8(
        s2[train_idx], target[train_idx], sample=params["coef_sample"],
        seed=params["sample_seed"], bounds=bounds)
    matrix_q10 = np.asarray(base_matrix, dtype=np.int64).copy()
    gamma96 = np.asarray(base_gamma, dtype=np.int64).copy()
    pre = F.student_prefix(lin, matrix_q10, gamma96, coef8)
    progress("拟合 405 网格", 58, f"IRLS + 平滑，逐节点上限 max={int(limits.max())}")
    gres = F.fit_grid_checked(
        pre, target, train_idx, dev_idx, grid_model=params["grid_model"],
        lams=tuple(params["grid_lams"]), limits=limits,
        deadband=int(params["grid_deadband"]),
        neutral_anchor=float(params["grid_neutral_anchor"]))

    # v17 生产流程：联合 ΔE00 精修 matrix + gamma + coef8，再重拟合 405 网格
    polish_rounds = int(params.get("polish_rounds", 1))
    polish_log: list[dict] = []
    coef_prior = PL.coef_prior_ref(params.get("coef_prior", "identity"))
    for rnd in range(polish_rounds):
        progress("联合 ΔE00 精修", 64 + int(6 * rnd / max(polish_rounds, 1)),
                 f"matrix + gamma + coef8（第 {rnd + 1}/{polish_rounds} 轮）")
        matrix_new, coef_new, gamma_new, pinfo = PL.polish_joint(
            lin, target, train_idx, matrix_q10, gamma96, coef8, gres["grid"],
            grid_model=params["grid_model"], sample=int(params["polish_samples"]),
            max_nfev=int(params["polish_nfev"]), seed=int(params["sample_seed"]),
            sample_weight=None, fit_matrix=bool(params.get("fit_matrix", True)),
            fit_coef=True, fit_gamma=bool(params.get("fit_gamma", True)),
            coef_bounds=bounds, matrix_prior=base_matrix,
            row_band=tuple(params["matrix_band"]), coef_prior=coef_prior,
            coef_weight=(8.0, 5.0), f_scale=float(params["f_scale"]),
            comp_weight=None, matrix_weight=float(params["matrix_prior_weight"]))
        matrix_q10 = PL.project_row_band(matrix_new, params["matrix_band"])
        coef8 = np.asarray(coef_new, dtype=np.int64)
        gamma96 = np.asarray(gamma_new, dtype=np.int64)
        polish_log.append(pinfo)
        pre = F.student_prefix(lin, matrix_q10, gamma96, coef8)
        progress("重拟合 405 网格", 70 + int(4 * (rnd + 1) / max(polish_rounds, 1)),
                 "精修基座后重拟合网格")
        gres = F.fit_grid_checked(
            pre, target, train_idx, dev_idx, grid_model=params["grid_model"],
            lams=tuple(params["grid_lams"]), limits=limits,
            deadband=int(params["grid_deadband"]),
            neutral_anchor=float(params["grid_neutral_anchor"]))

    grid = np.asarray(gres["grid"], dtype=int)
    progress("评估指标", 76, "ΔE00 / ΔE76 / 子集")
    post = F.apply_grid(pre, grid, params["grid_model"])
    metrics = _metrics_block(pre, post, target, masks)

    params_out = {
        "matrix": [int(v) for v in matrix_q10],
        "gamma96": [int(v) for v in gamma96],
        "coef8": [int(v) for v in coef8],
        "grid_enabled": bool(np.any(grid != 0)),
        "grid_1620": F.pack_grid(grid),
    }
    progress("重放校验", 84, "打包 ZVLOOK01 v2 条目并独立解码")
    replay, bundle = _replay_check(
        params_out, draft.get("meta") or {}, pre, target, params["grid_model"],
        metrics.get("all"))
    recipe_summary = {
        "matrix": params_out["matrix"],
        "gamma96": params_out["gamma96"],
        "coef8": params_out["coef8"],
        "grid_enabled": params_out["grid_enabled"],
        "grid_1620": params_out["grid_1620"],
        "fit": {
            "best_lam": gres["best_lam"],
            "grid_model": gres["grid_model"],
            "chosen": gres["chosen"],
            "tune": gres["tune"],
            "fit_rms": round(float(fit_rms), 6),
            "grid_stats": _grid_stats(grid),
            "profile": "v17",
            "v17": {
                "fit_matrix": bool(params.get("fit_matrix", True)),
                "fit_gamma": bool(params.get("fit_gamma", True)),
                "polish_rounds": polish_rounds,
                "polish_samples": int(params["polish_samples"]),
                "polish_nfev": int(params["polish_nfev"]),
                "polish": polish_log,
                "coef_prior": params.get("coef_prior", "identity"),
                "coef_shear": int(params["coef_shear"]),
                "coef_gain": [int(v) for v in params["coef_gain"]],
                "matrix_band": [float(v) for v in params["matrix_band"]],
                "matrix_prior_weight": float(params["matrix_prior_weight"]),
                "f_scale": float(params["f_scale"]),
                "grid_limits_max": int(limits.max()),
                "grid_limits_mode": "scaled_from_45",
                "lams": list(params["grid_lams"]),
            },
        },
    }
    return {
        "mode": "precise",
        "mode_label": "精训",
        "params_out": params_out,
        "metrics": metrics,
        "replay": replay,
        "bundle": bundle,
        "grid_total": grid,
        "grid_model": params["grid_model"],
        "recipe_summary": recipe_summary,
        "training": {
            "mode": "precise",
            "frames": frame_infos,
            "pixels": int(len(lin)),
            "splits": {k: len(v) for k, v in splits.items() if k != "groups"},
            "groups": {k: len(v) for k, v in splits["groups"].items()},
            "source_format": source.get("format"),
            "input_domain": draft.get("input_domain"),
        },
    }


# ---------------------------------------------------------------- 对比图

def _png_bytes(arr_u8: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(np.asarray(arr_u8, dtype=np.uint8), mode="RGB").save(
        buf, format="PNG", compress_level=1)
    return buf.getvalue()


def _is_default_iso100(frame_id: str) -> bool:
    name = frame_id.split(":", 1)[-1]
    return Path(name).stem.lower() == "iso100"


def _frame_preview_ready(item: dict) -> bool:
    try:
        _npz, png = frame_cache_paths(item)
        return png.is_file() and (item["source"] == "builtin" or _npz.is_file())
    except Exception:
        return False


def _compare_frame_ids(mode: str, selected_ids: list[str], limit: int) -> list[str]:
    limit = max(1, limit)
    items = C.list_training_frames()
    by_id = {f["id"]: f for f in items}
    ready = set()
    for f in items:
        try:
            if _frame_preview_ready(resolve_frame(f["id"])):
                ready.add(f["id"])
        except Exception:
            continue
    builtin_ready = [f["id"] for f in items if f["source"] == "builtin" and f["id"] in ready]
    custom_ready = [f["id"] for f in items if f["source"] == "custom" and f["id"] in ready]
    if mode == "quick":
        # 快速拟合不选训练帧：优先展示用户导入的自定义 RAW，其后再补默认 iso100
        chosen = custom_ready[:limit]
        if len(chosen) < limit:
            default = [i for i in builtin_ready if _is_default_iso100(i)]
            for fid in default or builtin_ready[:1]:
                if fid not in chosen:
                    chosen.append(fid)
        return chosen[:limit]
    selected = [i for i in selected_ids if i in by_id]
    custom_chosen = [i for i in selected if by_id[i]["source"] == "custom" and i in ready]
    builtin_chosen = [i for i in selected if by_id[i]["source"] == "builtin" and i in ready]
    other_chosen = [i for i in selected
                    if by_id[i]["source"] not in ("builtin", "custom") and i in ready]
    if not custom_chosen and not builtin_chosen and not other_chosen:
        custom_chosen = custom_ready
        default = [i for i in builtin_ready if _is_default_iso100(i)] or builtin_ready[:1]
        builtin_chosen = default
    # 自定义 RAW 优先，其次默认 iso100，其余保持选择顺序
    chosen = custom_chosen[:limit]
    ordered_builtin = sorted(builtin_chosen,
                             key=lambda i: (0 if _is_default_iso100(i) else 1, i))
    for fid in ordered_builtin + other_chosen:
        if len(chosen) >= limit:
            break
        if fid not in chosen:
            chosen.append(fid)
    return chosen[:limit]


def build_compare_images(draft: dict, folder: Path, stage_dir: Path, result: dict,
                         params: dict, progress) -> list[dict]:
    source = draft.get("source") or {}
    frame_ids = [f["id"] for f in (result["training"].get("frames") or [])]
    mode = result["mode"]
    limit = int(params.get("max_compare_frames", 5))
    chosen = _compare_frame_ids(mode, frame_ids or [], limit)
    if not chosen:
        return []
    base_pack = load_base_pack()
    pipeline = TargetPipeline(
        draft, folder, params["raw_white"],
        dcp_target_sat=float(params.get("dcp_target_sat", DCP_TARGET_SAT)))
    need_edit = pipeline.fmt == "dcp"
    params_out = result["params_out"]
    look = {
        "matrix": params_out["matrix"],
        "gamma96": params_out["gamma96"],
        "model_coef8": params_out["coef8"],
        "grid_enabled": bool(params_out.get("grid_enabled")),
        "grid": params_out.get("grid_1620") or [],
    }
    frames = []
    total = len(chosen)
    for i, fid in enumerate(chosen):
        progress("生成对比图", 88 + int(10 * i / max(total, 1)), fid)
        try:
            assets = ensure_frame_assets(fid)
            arr = load_frame_linear(fid)
            item = resolve_frame(fid)
            png_path = assets["preview"]
            if not png_path.is_file():
                continue
            h, w = arr.shape[:2]
            lin = np.asarray(arr, dtype=np.float64).reshape(-1, 3)
            s2 = F.stage2(lin, base_pack["matrix_q10"], base_pack["gamma96"])
            edit_flat = None
            if need_edit:
                edit_arr = load_frame_edit(fid)
                if edit_arr.shape[:2] != (h, w):
                    raise TrainingError(f"Edit 渲染缓存与原始帧尺寸不一致（{fid}）")
                edit_flat = np.asarray(edit_arr, dtype=np.float64).reshape(-1, 3)
            target = pipeline.target(lin, s2, edit_flat)
            target_u8 = np.clip(target.reshape(h, w, 3) * 255.0 + 0.5, 0, 255).astype(np.uint8)
            fitted_u8 = R._render_base(lin, look, NEUTRAL_ADJUST, (h, w, 3))
            diff_u8 = np.clip(
                np.abs(fitted_u8.astype(np.int16) - target_u8.astype(np.int16)) * 4,
                0, 255).astype(np.uint8)
            key = f"frame_{i + 1:02d}"
            out_dir = stage_dir / "frames" / key
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "before.png").write_bytes(png_path.read_bytes())
            (out_dir / "target.png").write_bytes(_png_bytes(target_u8))
            (out_dir / "fitted.png").write_bytes(_png_bytes(fitted_u8))
            (out_dir / "diff.png").write_bytes(_png_bytes(diff_u8))
            ev = F.evaluate(fitted_u8.astype(np.float64) / 255.0,
                            target_u8.astype(np.float64) / 255.0,
                            F.luma_mask(target.reshape(-1, 3)))
            frames.append({
                "key": key,
                "id": fid,
                "filename": item["filename"],
                "width": int(w), "height": int(h),
                "metrics": {
                    "de00_mean": round(float(ev["de00_mean"]), 4),
                    "de00_p95": round(float(ev["de00_p95"]), 4),
                    "de76_mean": round(float(ev["de76_mean"]), 4),
                },
                "images": {
                    kind: f"frames/{key}/{kind}.png"
                    for kind in ("before", "target", "fitted", "diff")
                },
            })
        except Exception as exc:
            progress("生成对比图", 88 + int(10 * i / max(total, 1)), f"跳过 {fid}: {exc}")
    return frames


# ---------------------------------------------------------------- 质量门禁

def evaluate_quality(result: dict, params: dict | None = None) -> dict:
    """结果质量门禁：重放、网格触轨、coef 触界、ΔE00 劣化与帧数/划分提示。"""
    warnings: list[dict] = []

    def add(severity: str, key: str, label: str, detail: str):
        warnings.append({"key": key, "label": label,
                         "severity": severity, "detail": detail})

    replay = result.get("replay") or {}
    if not replay.get("passed"):
        detail = (replay.get("detail") or replay.get("error")
                  or "ZVLOOK01 v2 重放校验未通过")
        add("error", "replay", "重放校验失败", str(detail))

    p = result.get("params_out") or {}
    grid = F.unpack_grid(p["grid_1620"]) if p.get("grid_1620") else np.zeros((405, 3), int)
    rails = int(np.count_nonzero(np.abs(grid) >= 63))
    total = int(grid.size) if grid.size else 1
    rail_pct = rails * 100.0 / total
    grid_stats = p.get("grid_stats") or {}
    if rail_pct >= 10.0:
        add("error", "grid_rails", "405 网格大量顶轨",
            f"{rails}/{total}（{rail_pct:.1f}%）节点顶在 ±63，高饱和/色域外可能失真")
    elif rail_pct >= 2.0:
        add("warn", "grid_rails", "405 网格存在顶轨",
            f"{rails}/{total}（{rail_pct:.1f}%）节点顶在 ±63")

    if params is None:
        try:
            params = load_training_params()
        except Exception:
            params = None
    if params:
        try:
            lo, hi = coef_bounds(params)
            coef = np.asarray(p.get("coef8") or [], dtype=np.int64)
            if coef.shape == (8,):
                hit = [i for i in range(8)
                       if coef[i] <= int(lo[i]) or coef[i] >= int(hi[i])]
                if hit:
                    add("warn", "coef_bounds", "coef8 触及约束边界",
                        "索引 " + ",".join(str(i) for i in hit)
                        + f" 触及边界（值 {[int(coef[i]) for i in hit]}）")
        except Exception:
            pass

    allm = ((result.get("metrics") or {}).get("all") or {}).get("post") or {}
    mean = allm.get("de00_mean")
    p95 = allm.get("de00_p95")
    maxv = allm.get("de00_max")
    if mean is not None and p95 is not None:
        if mean > 5.0 or p95 > 12.0:
            add("error", "metrics", "ΔE00 劣化",
                f"all 均值 {mean:.2f} / P95 {p95:.2f}"
                + (f" / max {maxv:.2f}" if maxv is not None else ""))
        elif mean > 3.0 or p95 > 7.0 or (maxv is not None and maxv > 25.0):
            add("warn", "metrics", "ΔE00 偏高",
                f"all 均值 {mean:.2f} / P95 {p95:.2f}"
                + (f" / max {maxv:.2f}" if maxv is not None else ""))

    training = result.get("training") or {}
    if result.get("mode") == "precise":
        nframes = len(training.get("frames") or [])
        if nframes < 3:
            add("error", "frames", "训练帧数不足",
                f"仅 {nframes} 张有效训练帧（至少需要 3 张）")
        splits = training.get("splits") or {}
        if splits and (int(splits.get("dev") or 0) < 1 or int(splits.get("test") or 0) < 1):
            add("warn", "splits", "场景组划分不完整",
                f"train/dev/test = {splits.get('train', 0)}/{splits.get('dev', 0)}/{splits.get('test', 0)}")

    level = ("error" if any(w["severity"] == "error" for w in warnings)
             else "warn" if warnings else "ok")
    return {
        "level": level,
        "warnings": warnings,
        "stats": {
            "grid_rails": rails,
            "grid_total": total,
            "grid_rail_pct": round(rail_pct, 2),
            "grid_rms": grid_stats.get("rms"),
            "grid_nonzero": grid_stats.get("nonzero"),
            "de00_mean": mean,
            "de00_p95": p95,
            "de00_max": maxv,
        },
    }


# ---------------------------------------------------------------- 结果封装

def _summary_from_result(result: dict) -> dict:
    metrics = {}
    for name, block in (result.get("metrics") or {}).items():
        post = block.get("post") or {}
        pre = block.get("pre") or {}
        metrics[name] = {
            "pixels": post.get("pixels"),
            "de00_mean": post.get("de00_mean"),
            "de00_p95": post.get("de00_p95"),
            "de00_max": post.get("de00_max"),
            "de76_mean": post.get("de76_mean"),
            "mae8": post.get("mae8"),
            "neutral_de00": (post.get("neutral_dark") or {}).get("de00_mean"),
            "skin_de00": (post.get("skin") or {}).get("de00_mean"),
            "pre_de00_mean": pre.get("de00_mean"),
            "improved": bool((block.get("qualify") or {}).get("passed")),
        }
    p = result["params_out"]
    grid = F.unpack_grid(p["grid_1620"]) if p.get("grid_enabled") else np.zeros((405, 3), int)
    return {
        "mode": result["mode"],
        "mode_label": result["mode_label"],
        "trained_at": result["trained_at"],
        "duration_ms": result["duration_ms"],
        "metrics": metrics,
        "replay_passed": bool((result.get("replay") or {}).get("passed")),
        "quality": result.get("quality") or {},
        "recipe_summary": {
            "matrix": p["matrix"],
            "gamma96": p["gamma96"],
            "coef8": p["coef8"],
            "grid_enabled": bool(p.get("grid_enabled")),
            "grid_stats": _grid_stats(grid),
            "gamma_curve": (result.get("recipe_summary") or {}).get("gamma_curve") or [],
            "target_curve": (result.get("recipe_summary") or {}).get("target_curve") or [],
            "model_curve": (result.get("recipe_summary") or {}).get("model_curve") or [],
            "target_rgb": (result.get("recipe_summary") or {}).get("target_rgb"),
            "model_rgb": (result.get("recipe_summary") or {}).get("model_rgb"),
            "curve_axis": (result.get("recipe_summary") or {}).get("curve_axis"),
            "fit": (result.get("recipe_summary") or {}).get("fit")
            or result.get("fit_info") or {},
        },
        "frames": [
            {"key": f["key"], "id": f["id"], "filename": f["filename"],
             "metrics": f["metrics"]}
            for f in result.get("frames") or []
        ],
    }


def _replace_dir(stage_dir: Path, target_dir: Path) -> None:
    old = target_dir.with_name(target_dir.name + "_old")
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)
    if target_dir.exists():
        os.replace(target_dir, old)
    os.replace(stage_dir, target_dir)
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)


def run_training(drafts_root: Path, draft_id: str, progress) -> dict:
    """子进程入口：执行一次训练请求并写入结果目录与草稿状态。"""
    from .drafts import DraftStore

    store = DraftStore(drafts_root)
    folder = store.draft_dir(draft_id)
    draft = store.get(draft_id)
    req_path = folder / "train_request.json"
    if not req_path.is_file():
        raise TrainingError("缺少训练请求文件")
    try:
        request = json.loads(req_path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TrainingError(f"训练请求无法解析：{exc}") from exc
    mode = request.get("mode")
    frame_ids = request.get("frames") or []
    started = time.time()
    stage_dir = folder / "result_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    if mode == "quick":
        # 快速拟合只依赖本地基础风格包，不读取训练关键参数
        params = {"raw_white": RAW_WHITE, "max_compare_frames": 5}
        result = train_quick(draft, folder, progress)
    elif mode == "precise":
        if not frame_ids:
            raise TrainingError("精训至少需要选择 3 张训练帧")
        overrides = normalize_training_overrides(request.get("advanced"))
        params = load_training_params(overrides)
        result = train_precise(draft, folder, frame_ids, progress, params=params)
        if overrides:
            result["training"]["params_overrides"] = overrides
    else:
        raise TrainingError(f"不支持的训练模式：{mode}")
    result["trained_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    result["source"] = {
        "filename": (draft.get("source") or {}).get("filename"),
        "format": (draft.get("source") or {}).get("format"),
        "sha256": (draft.get("source") or {}).get("sha256"),
        "input_domain": draft.get("input_domain"),
    }
    if result["mode"] == "quick":
        result.setdefault("recipe_summary", {"fit": result.get("fit_info") or {}})
    progress("生成对比图", 88, "原片 / 目标 / 机内模拟 / 差异")
    result["frames"] = build_compare_images(draft, folder, stage_dir, result, params, progress)
    result["duration_ms"] = int(round((time.time() - started) * 1000))
    result["training"]["params_checked"] = True
    result.pop("bundle", None)
    result.pop("grid_total", None)
    p_out = result["params_out"]
    grid = F.unpack_grid(p_out["grid_1620"]) if p_out.get("grid_enabled") else np.zeros((405, 3), int)
    gamma_norm = np.asarray(p_out["gamma96"], dtype=np.float64) / 1023.0
    gamma_curve = np.interp(
        np.linspace(0.0, 1.0, 96), np.r_[0.0, F.GAMMA_AXIS], np.r_[0.0, gamma_norm])
    result.setdefault("recipe_summary", {})["gamma_curve"] = [
        round(float(v), 4) for v in gamma_curve]
    result["params_out"] = {**p_out, "grid_stats": _grid_stats(grid)}
    result["quality"] = evaluate_quality(result, params if mode == "precise" else None)
    try:
        gm = ((result.get("recipe_summary") or {}).get("fit") or {}).get("grid_model") \
            or result.get("grid_model") or "nonlinear"
        curves = compute_review_curves(
            draft, folder, result["params_out"], gm,
            dcp_target_sat=float(params.get("dcp_target_sat", DCP_TARGET_SAT)))
        result["recipe_summary"]["curve_axis"] = curves.get("curve_axis")
        result["recipe_summary"]["target_curve"] = curves["target_curve"]
        result["recipe_summary"]["model_curve"] = curves["model_curve"]
        result["recipe_summary"]["target_rgb"] = curves.get("target_rgb")
        result["recipe_summary"]["model_rgb"] = curves.get("model_rgb")
    except Exception:
        result["recipe_summary"]["target_curve"] = []
        result["recipe_summary"]["model_curve"] = []
    result["metrics_summary"] = _summary_from_result(result)["metrics"]
    (stage_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    target_dir = folder / "result"
    _replace_dir(stage_dir, target_dir)
    summary = _summary_from_result(result)
    training_summary = {
        **{k: v for k, v in result["training"].items()},
        "status": "done",
        "finished_at": result["trained_at"],
        "duration_ms": result["duration_ms"],
    }
    store.set_fields(
        draft_id, status="awaiting", result=summary, training=training_summary)
    return result
