"""Look 自动 AI 评价：固定评价帧集渲染 + 视觉模型 API + 结构化评分。

流程：
  1. 用内置 RAW 预览缓存渲染「原图 / 源目标（可选）/ 机内 Look」；
  2. 生成联系表 contact_sheet.jpg 与局部放大对比 crop_sheet.jpg；
  3. 结合词表特征卡构造 prompt，调用 OpenAI 兼容视觉模型 API；
  4. 校验并归一化评分 JSON，写入 evaluations 结果文件（可再导入 Studio 数据库）。

说明：DCP 源目标参考需要 Studio 的相机 Edit 4.1 缓存，批量离线评价默认仅渲染
原图与机内 Look；cube 源可额外渲染 display/linear/prophoto/camera 目标参考。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from . import config as C
from . import taxonomy as TAX

RUBRIC_VERSION = "look-eval/1"
PROMPT_VERSION = "look-eval-prompt/1"
EVAL_SET_VERSION = "eval_set_v1"

DIMENSIONS = [
    ("identity_fidelity", "滤镜风格还原度", "是否符合该滤镜族/源目标的核心风格特征"),
    ("skin_tone", "肤色", "肤色是否自然、是否明显偏色"),
    ("highlight_rolloff", "高光过渡", "高光过渡是否自然、有无硬切或细节丢失"),
    ("shadow_detail", "暗部层次", "暗部是否有层次、是否死黑"),
    ("hue_saturation", "色相与饱和", "色相、饱和度和整体色彩倾向是否协调"),
    ("neutral_consistency", "中性灰一致性", "中性灰是否稳定、有无异常色偏"),
    ("artifacts", "伪影", "有无色带、断层、光晕、异常削波"),
]
DIMENSION_KEYS = [d[0] for d in DIMENSIONS]
VERDICTS = ("pass", "warn", "fail", "review_required")

DEFAULT_CONFIG = {
    "provider": "openai-compatible",
    "base_url": "",
    "model": "",
    "api_key_env": "LUT_EVAL_API_KEY",
    "prompt_version": PROMPT_VERSION,
    "rubric_version": RUBRIC_VERSION,
    "eval_set_version": EVAL_SET_VERSION,
    "concurrency": 2,
    "timeout_sec": 120,
    "max_retries": 2,
    "max_images": 4,
    "frame_limit": 5,
    "json_mode": True,
    "temperature": 0,
    "max_tokens": 1600,
}

CROP_BOXES = {
    "center": (0.375, 0.375, 0.625, 0.625),
    "upper": (0.25, 0.05, 0.75, 0.35),
    "lower": (0.25, 0.65, 0.75, 0.95),
}
TILE_W = 480
CROP_TILE_W = 360


class EvaluationError(ValueError):
    pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def eval_root() -> Path:
    override = os.environ.get("LUT_STUDIO_EVAL_DIR", "").strip()
    if override:
        return Path(override)
    return C.studio_data_dir() / "evaluations"


def eval_config_path() -> Path:
    override = os.environ.get("LUT_EVAL_CONFIG", "").strip()
    if override:
        return Path(override)
    return C.studio_data_dir() / "eval_config.json"


def load_eval_config(path: str | Path | None = None, overrides: dict | None = None) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    p = Path(path) if path else eval_config_path()
    if p and p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EvaluationError(f"评价配置读取失败：{exc}") from exc
        if isinstance(raw, dict):
            cfg.update(raw)
    for env_key, key in (
            ("LUT_EVAL_BASE_URL", "base_url"), ("LUT_EVAL_MODEL", "model"),
            ("LUT_EVAL_PROMPT_VERSION", "prompt_version"),
            ("LUT_EVAL_RUBRIC_VERSION", "rubric_version")):
        if os.environ.get(env_key, "").strip():
            cfg[key] = os.environ[env_key].strip()
    if overrides:
        cfg.update({k: v for k, v in overrides.items() if v is not None})
    cfg["config_path"] = str(p) if p else ""
    return cfg


# ---------------------------------------------------------------- 渲染
def _builtin_frames(limit: int = 5) -> list[dict]:
    """返回内置评价帧（iso100 优先，其余按文件名排序），只取已有预览缓存者。"""
    base = C.builtin_dir()
    cache = C.builtin_cache_dir()
    if not base.is_dir():
        return []
    files = [p for p in base.iterdir()
             if p.is_file() and p.suffix.lower() == ".arw"]
    files.sort(key=lambda p: (0 if p.stem.lower() == "iso100" else 1, p.name.lower()))
    out = []
    for p in files:
        png = cache / f"{p.stem}_preview.png"
        npz = cache / f"{p.stem}_raw_linear.npz"
        if png.is_file() and npz.is_file():
            out.append({"id": p.stem, "arw": p, "preview": png, "raw_linear": npz})
        if limit and len(out) >= int(limit):
            break
    return out


def _load_rgb_u8(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB"), dtype=np.uint8)


def _render_look_u8(recipe: dict, raw_npz: Path) -> np.ndarray:
    import render as R
    from . import look_edit as LE
    canon = LE.canonical_recipe(recipe)
    arr = np.asarray(np.load(str(raw_npz))["arr"], dtype=np.float32)
    look = LE.recipe_to_render_look(canon)
    adj = R._clamp_adjust(LE.recipe_defaults(canon))
    return R._render_base(arr, look, adj, arr.shape)


def _apply_cube_domain(table, input_domain: str, before_u8: np.ndarray,
                       raw_npz: Path | None) -> np.ndarray:
    from .preview import apply_cube_chunked
    from .dcp_render import (PROPHOTO_TO_SRGB, SRGB_TO_PROPHOTO,
                             srgb_decode, srgb_encode)
    size, dmin, dmax, cube = table
    orig = before_u8.astype(np.float64) / 255.0
    h, w = orig.shape[:2]
    if input_domain == "camera":
        base = None
        if raw_npz is not None and Path(raw_npz).is_file():
            try:
                arr = np.asarray(np.load(str(raw_npz))["arr"], dtype=np.float64)
                if arr.shape[:2] != (h, w):
                    from .preview import _resize_rgb
                    arr = _resize_rgb(arr, w, h)
                base = np.clip(arr, 0.0, 1.0).reshape(-1, 3)
            except Exception:
                base = None
        if base is None:
            from render import srgb_to_base_linear
            base = srgb_to_base_linear(orig.reshape(-1, 3))
        out = apply_cube_chunked(base, size, dmin, dmax, cube)
        disp = out.reshape(h, w, 3)
    elif input_domain == "linear":
        out = apply_cube_chunked(srgb_decode(orig.reshape(-1, 3)),
                                 size, dmin, dmax, cube)
        disp = srgb_encode(out).reshape(h, w, 3)
    elif input_domain == "prophoto":
        lin = srgb_decode(orig.reshape(-1, 3)) @ SRGB_TO_PROPHOTO.T
        coded = np.clip(lin, 0.0, 1.0) ** (1.0 / 1.8)
        out = apply_cube_chunked(coded, size, dmin, dmax, cube)
        back = np.clip(out, 0.0, None) ** 1.8
        disp = srgb_encode(np.clip(back @ PROPHOTO_TO_SRGB.T, 0.0, 1.0)).reshape(h, w, 3)
    else:
        out = apply_cube_chunked(orig.reshape(-1, 3), size, dmin, dmax, cube)
        disp = out.reshape(h, w, 3)
    return np.clip(disp * 255.0 + 0.5, 0, 255).astype(np.uint8)


def _render_target_u8(source_path, fmt: str, input_domain: str,
                      before_u8: np.ndarray, raw_npz: Path | None,
                      terms: list[dict] | None = None) -> np.ndarray | None:
    if not source_path:
        return None
    p = Path(source_path)
    if not p.is_file():
        return None
    fmt = (fmt or p.suffix.lstrip(".")).lower()
    if fmt != "cube":
        # DCP 目标参考依赖 Studio Edit 4.1 缓存，离线评价不强行伪造
        return None
    from .preview import load_cube_table
    try:
        table = load_cube_table(p)
        domain = input_domain or "display"
        if domain not in ("display", "linear", "prophoto", "camera"):
            # 从词表链信息推断 cube 输入域（仅取值映射）
            domain = "display"
        return _apply_cube_domain(table, domain, before_u8, raw_npz)
    except Exception:
        return None


def _crop(arr: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
    h, w = arr.shape[:2]
    x0 = max(0, min(w - 2, int(round(box[0] * w))))
    y0 = max(0, min(h - 2, int(round(box[1] * h))))
    x1 = max(x0 + 1, min(w, int(round(box[2] * w))))
    y1 = max(y0 + 1, min(h, int(round(box[3] * h))))
    return arr[y0:y1, x0:x1]


def _fit_tile(arr: np.ndarray, width: int) -> Image.Image:
    img = Image.fromarray(arr, mode="RGB")
    h, w = arr.shape[:2]
    if w <= width:
        return img
    nh = max(1, int(round(h * width / float(w))))
    return img.resize((width, nh), Image.LANCZOS)


def _draw_label(draw: ImageDraw.ImageDraw, xy, text: str, size=14):
    try:
        draw.text(xy, text, fill=(240, 240, 240))
    except Exception:
        pass


def _make_contact_sheet(rows: list[dict], out_path: Path) -> None:
    """rows: [{id, before: arr, target: arr|None, look: arr}]"""
    rendered = []
    for row in rows:
        cols = [("BEFORE", row["before"])]
        if row.get("target") is not None:
            cols.append(("TARGET", row["target"]))
        cols.append(("LOOK", row["look"]))
        tiles = [(label, _fit_tile(arr, TILE_W)) for label, arr in cols]
        h = max(im.height for _, im in tiles)
        rendered.append((row["id"], tiles, h))
    label_bar = 22
    pad = 8
    max_cols = max(len(t) for _, t, _ in rendered)
    width = pad + max_cols * (TILE_W + pad)
    height = sum(label_bar + h + pad for _, _, h in rendered) + pad
    sheet = Image.new("RGB", (max(1, width), max(1, height)), (18, 18, 20))
    draw = ImageDraw.Draw(sheet)
    y = pad
    for fid, tiles, h in rendered:
        _draw_label(draw, (pad, y), f"{fid}", 14)
        y += label_bar
        x = pad
        for label, tile in tiles:
            sheet.paste(tile, (x, y))
            _draw_label(draw, (x + 6, y + 4), label, 13)
            x += TILE_W + pad
        y += h + pad
    sheet.save(out_path, format="JPEG", quality=88)


def _make_crop_sheet(rows: list[dict], out_path: Path) -> None:
    """前 2 帧 × 3 个局部区域：BEFORE | (TARGET) | LOOK 并列。"""
    entries = []
    for row in rows[:2]:
        cols = [("BEFORE", row["before"])]
        if row.get("target") is not None:
            cols.append(("TARGET", row["target"]))
        cols.append(("LOOK", row["look"]))
        for region, box in CROP_BOXES.items():
            tiles = []
            for label, arr in cols:
                c = _crop(arr, box)
                img = Image.fromarray(c, mode="RGB")
                if img.width > CROP_TILE_W:
                    nh = max(1, int(round(img.height * CROP_TILE_W / float(img.width))))
                    img = img.resize((CROP_TILE_W, nh), Image.LANCZOS)
                tiles.append((label, img))
            entries.append((f"{row['id']} / {region}", tiles))
    if not entries:
        return
    label_bar = 20
    pad = 8
    max_cols = max(len(t) for _, t in entries)
    cell_w = max(max(im.width for _, im in tiles) for _, tiles in entries)
    cell_h = max(max(im.height for _, im in tiles) for _, tiles in entries)
    width = pad + max_cols * (cell_w + pad)
    height = sum(label_bar + cell_h + pad for _ in entries) + pad
    sheet = Image.new("RGB", (max(1, width), max(1, height)), (18, 18, 20))
    draw = ImageDraw.Draw(sheet)
    y = pad
    for title, tiles in entries:
        _draw_label(draw, (pad, y), title, 13)
        y += label_bar
        x = pad
        for label, img in tiles:
            sheet.paste(img, (x, y))
            _draw_label(draw, (x + 4, y + 3), label, 12)
            x += cell_w + pad
        y += cell_h + pad
    sheet.save(out_path, format="JPEG", quality=90)


def render_eval_pack(recipe: dict, *, look_id: str, look_name: str,
                     meta: dict | None = None, source_path: str | None = None,
                     input_domain: str = "display",
                     out_root: str | Path | None = None,
                     frame_limit: int | None = None,
                     terms: list[dict] | None = None) -> dict:
    """渲染固定评价帧集，返回 manifest（同时落盘图像与 manifest.json）。"""
    from . import look_edit as LE
    canon = LE.canonical_recipe(recipe)
    subject_sha = TAX.subject_sha256(canon)
    norm = TAX.normalize_record(
        {**(meta or {}), "look_id": look_id, "look_name": look_name},
        {"id": look_id, "name": look_name, "recipe": canon}, terms=terms)
    frames = _builtin_frames(int(frame_limit if frame_limit is not None else 5))
    if not frames:
        raise EvaluationError("没有可用的内置 RAW 预览缓存（请先预处理 assets/previews）")
    root = Path(out_root) if out_root else eval_root()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    out_dir = root / subject_sha / run_id
    (out_dir / "frames").mkdir(parents=True, exist_ok=True)
    (out_dir / "crops").mkdir(parents=True, exist_ok=True)

    source_fmt = ""
    if source_path:
        p = Path(source_path)
        source_fmt = p.suffix.lstrip(".").lower()
    rendered_rows = []
    frame_records = []
    for fr in frames:
        before_u8 = _load_rgb_u8(fr["preview"])
        look_u8 = _render_look_u8(canon, fr["raw_linear"])
        target_u8 = _render_target_u8(source_path, source_fmt, input_domain,
                                      before_u8, fr["raw_linear"], terms=terms)
        row = {"id": fr["id"], "before": before_u8, "look": look_u8,
               "target": target_u8}
        rendered_rows.append(row)
        images = {}
        for kind, arr in (("before", before_u8), ("look", look_u8), ("target", target_u8)):
            if arr is None:
                continue
            rel = f"frames/{fr['id']}_{kind}.png"
            Image.fromarray(arr, mode="RGB").save(out_dir / rel)
            images[kind] = rel
        frame_records.append({
            "id": fr["id"],
            "width": int(before_u8.shape[1]),
            "height": int(before_u8.shape[0]),
            "images": images,
        })
        for region, box in CROP_BOXES.items():
            for kind, arr in (("before", before_u8), ("look", look_u8),
                              ("target", target_u8)):
                if arr is None:
                    continue
                rel = f"crops/{fr['id']}_{region}_{kind}.jpg"
                Image.fromarray(_crop(arr, box), mode="RGB").save(
                    out_dir / rel, format="JPEG", quality=92)
        # 仅导出 crop manifest 引用用（not AI list yet）

    contact_rel = "contact_sheet.jpg"
    crop_rel = "crop_sheet.jpg"
    _make_contact_sheet(rendered_rows, out_dir / contact_rel)
    _make_crop_sheet(rendered_rows, out_dir / crop_rel)
    ai_images = [contact_rel, crop_rel]

    files = {}
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.name != "manifest.json":
            rel = str(p.relative_to(out_dir)).replace("\\", "/")
            files[rel] = _sha256_file(p)
    manifest = {
        "schema": "studio-look-eval-pack/1",
        "subject_sha256": subject_sha,
        "look_id": look_id,
        "look_name": look_name,
        "canonical_key": norm["canonical_key"],
        "family": norm["family"],
        "tags": norm["tags"],
        "source": {
            "path": str(source_path) if source_path else "",
            "format": source_fmt,
            "input_domain": input_domain if source_fmt == "cube" else "",
        },
        "eval_set_version": EVAL_SET_VERSION,
        "frames": frame_records,
        "contact_sheet": contact_rel,
        "crop_sheet": crop_rel,
        "ai_images": ai_images,
        "files": files,
        "created_at": _now(),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "subject_sha256": subject_sha,
        "out_dir": str(out_dir),
        "manifest": manifest,
        "normalized": norm,
    }


# ---------------------------------------------------------------- 视觉模型
def _extract_json(content) -> dict:
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(item.get("text") or "")
            else:
                parts.append(str(item))
        text = "\n".join(parts)
    else:
        text = str(content or "")
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    raise EvaluationError("视觉模型返回内容不是有效 JSON 对象")


def _image_data_uri(path: Path) -> str:
    mime = "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{data}"


def build_prompt(manifest: dict, normalized: dict, terms: list[dict] | None = None) -> tuple[str, str]:
    rubric = TAX.eval_rubric_for_family(normalized.get("family") or "", terms=terms)
    traits = rubric.get("traits") or {}
    dim_lines = "\n".join(
        f"- {key}: {label}（{desc}）" for key, label, desc in DIMENSIONS)
    traits_text = json.dumps(traits, ensure_ascii=False, indent=2)
    frame_ids = ", ".join(f["id"] for f in manifest.get("frames") or [])
    system = (
        "你是严格的摄影调色评测员。你会看到一张效果对比联系表和一张局部放大对比图："
        "BEFORE 为原图，LOOK 为待评滤镜效果，若存在 TARGET 则为该滤镜的参考目标渲染。"
        "请只输出一个 JSON 对象，不要输出 Markdown 或额外说明。评分范围为 1-5，"
        "5 表示完全达到预期，1 表示明显失败。必须基于实际画面观察，不得编造。")
    user = f"""请按以下信息评价这个滤镜效果：

滤镜规范键：{normalized.get('canonical_key')}
品牌/族：{normalized.get('brand')} / {rubric.get('label_zh')} ({rubric.get('label_en')})
滤镜类型：{normalized.get('look_type')}
源类型：{(normalized.get('provenance') or {}).get('source_form')}
描述：{rubric.get('description') or ''}
该滤镜应有的特征卡：
{traits_text}
评价帧：{frame_ids}

评分维度（每个维度给出 score 1-5、confidence 0-1、reason）：
{dim_lines}

请检查：
1) LOOK 是否符合上述风格特征并与 TARGET（若存在）一致；
2) 肤色是否自然、中性灰是否稳定；
3) 高光过渡与暗部层次是否自然，有无死白死黑；
4) 有无色带、断层、光晕、异常削波等伪影。

只输出如下 JSON：
{{
  "verdict": "pass|warn|fail|review_required",
  "overall_score": 4.0,
  "dimensions": {{
    "identity_fidelity": {{"score": 4, "confidence": 0.8, "reason": "..."}},
    "skin_tone": {{"score": 4, "confidence": 0.8, "reason": "..."}},
    "highlight_rolloff": {{"score": 4, "confidence": 0.8, "reason": "..."}},
    "shadow_detail": {{"score": 4, "confidence": 0.8, "reason": "..."}},
    "hue_saturation": {{"score": 4, "confidence": 0.8, "reason": "..."}},
    "neutral_consistency": {{"score": 4, "confidence": 0.8, "reason": "..."}},
    "artifacts": {{"score": 4.5, "confidence": 0.8, "reason": "..."}}
  }},
  "expected_traits": [{{"trait": "特征名", "match": 4, "observed": "..."}}],
  "flags": [],
  "summary": "一句话总结"
}}"""
    return system, user


def _api_key(cfg: dict) -> str:
    env_name = str(cfg.get("api_key_env") or "LUT_EVAL_API_KEY")
    key = os.environ.get(env_name, "").strip()
    if not key:
        key = str(cfg.get("api_key") or "").strip()
    if not key:
        raise EvaluationError(
            f"缺少视觉模型 API Key：请设置环境变量 {env_name} 或写入本地 eval_config.json")
    return key


def call_vision_model(pack_dir: str | Path, manifest: dict, normalized: dict,
                      cfg: dict, terms: list[dict] | None = None) -> dict:
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
    model = str(cfg.get("model") or "").strip()
    if not base_url or not model:
        raise EvaluationError(
            f"评价配置缺少 base_url 或 model（配置文件：{cfg.get('config_path') or eval_config_path()}）")
    endpoint = base_url if base_url.endswith("/chat/completions") else (
        base_url + "/chat/completions")
    key = _api_key(cfg)
    system, user = build_prompt(manifest, normalized, terms=terms)
    images = []
    for rel in (manifest.get("ai_images") or [])[:int(cfg.get("max_images") or 4)]:
        p = Path(pack_dir) / rel
        if p.is_file():
            images.append({"type": "image_url",
                           "image_url": {"url": _image_data_uri(p)}})
    user_content = [{"type": "text", "text": user}, *images]
    payload = {
        "model": model,
        "temperature": cfg.get("temperature", 0),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
    }
    if cfg.get("max_tokens"):
        payload["max_tokens"] = int(cfg["max_tokens"])
    if cfg.get("json_mode", True):
        payload["response_format"] = {"type": "json_object"}
    raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
    }
    retries = max(0, int(cfg.get("max_retries") or 0))
    timeout = float(cfg.get("timeout_sec") or 120)
    last_err = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(endpoint, data=raw_body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(body)
            choices = data.get("choices") or []
            if not choices:
                raise EvaluationError(f"视觉模型响应缺少 choices: {body[:400]}")
            message = choices[0].get("message") or {}
            content = message.get("content")
            if content is None:
                content = choices[0].get("text")
            return {"response": data, "content": content,
                    "parsed": _extract_json(content)}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            last_err = EvaluationError(f"视觉模型 HTTP {exc.code}: {detail}")
            if exc.code in (400, 401, 403, 404, 422):
                break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = EvaluationError(f"视觉模型请求失败：{exc}")
        except EvaluationError as exc:
            last_err = exc
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise last_err or EvaluationError("视觉模型调用失败")


def normalize_eval_result(raw: dict, *, cfg: dict, subject_sha: str,
                          allow_missing_dims: bool = True) -> dict:
    if not isinstance(raw, dict):
        raise EvaluationError("评价结果必须是 JSON 对象")
    raw_dims = raw.get("dimensions") or raw.get("dimension_scores") or {}
    if not isinstance(raw_dims, dict):
        raw_dims = {}
    dims = {}
    scores = []
    for key in DIMENSION_KEYS:
        item = raw_dims.get(key)
        if not isinstance(item, dict):
            item = {"score": item} if item is not None else {}
        try:
            score = float(item.get("score"))
        except (TypeError, ValueError):
            score = None
        if score is not None:
            score = max(1.0, min(5.0, round(score, 2)))
            scores.append(score)
        try:
            conf = float(item.get("confidence"))
            conf = max(0.0, min(1.0, round(conf, 3)))
        except (TypeError, ValueError):
            conf = None
        dims[key] = {
            "score": score,
            "confidence": conf,
            "reason": str(item.get("reason") or ""),
        }
    if not scores and not allow_missing_dims:
        raise EvaluationError("评价结果缺少有效评分维度")
    overall = raw.get("overall_score", raw.get("overall"))
    try:
        overall = float(overall)
    except (TypeError, ValueError):
        overall = None
    if overall is None and scores:
        overall = round(sum(scores) / len(scores), 2)
    if overall is not None:
        overall = max(1.0, min(5.0, round(overall, 2)))
    verdict = str(raw.get("verdict") or "").strip().lower()
    if verdict not in VERDICTS:
        if overall is None:
            verdict = "review_required"
        elif overall >= 3.5:
            verdict = "pass"
        elif overall >= 2.5:
            verdict = "warn"
        else:
            verdict = "fail"
    flags = raw.get("flags") or []
    if not isinstance(flags, list):
        flags = [str(flags)]
    expected = raw.get("expected_traits") or []
    if not isinstance(expected, list):
        expected = [expected]
    return {
        "eval_kind": "ai_visual",
        "subject_sha256": subject_sha,
        "eval_set_version": cfg.get("eval_set_version") or EVAL_SET_VERSION,
        "model": str(cfg.get("model") or ""),
        "prompt_version": cfg.get("prompt_version") or PROMPT_VERSION,
        "rubric_version": cfg.get("rubric_version") or RUBRIC_VERSION,
        "overall_score": overall,
        "verdict": verdict,
        "dimensions": dims,
        "expected_traits": expected,
        "flags": [str(f) for f in flags],
        "summary": str(raw.get("summary") or raw.get("reason") or ""),
        "raw_response": raw,
    }


def evaluate_recipe(recipe: dict, *, look_id: str, look_name: str,
                    meta: dict | None = None,
                    source_path: str | None = None,
                    input_domain: str = "display",
                    config: str | Path | dict | None = None,
                    out_root: str | Path | None = None,
                    render_only: bool = False,
                    fake_response: dict | None = None,
                    terms: list[dict] | None = None,
                    frame_limit: int | None = None) -> dict:
    """渲染评价包并调用视觉模型；返回可直接入库的评价记录。

    render_only=True 只生成评价渲染包，不调用 API（用于离线检查/测试）。
    fake_response 注入模拟模型 JSON（测试用）。
    """
    if isinstance(config, dict):
        cfg = {**DEFAULT_CONFIG, **config}
    else:
        cfg = load_eval_config(config)
    if frame_limit is None:
        frame_limit = int(cfg.get("frame_limit") or 5)
    pack = render_eval_pack(
        recipe, look_id=look_id, look_name=look_name, meta=meta,
        source_path=source_path, input_domain=input_domain,
        out_root=out_root, frame_limit=frame_limit, terms=terms)
    out_dir = Path(pack["out_dir"])
    manifest = pack["manifest"]
    normalized = pack["normalized"]
    result = {
        "status": "rendered",
        "subject_sha256": pack["subject_sha256"],
        "look_id": look_id,
        "look_name": look_name,
        "canonical_key": normalized["canonical_key"],
        "family": normalized["family"],
        "eval_kind": "ai_visual",
        "eval_set_version": cfg.get("eval_set_version") or EVAL_SET_VERSION,
        "model": str(cfg.get("model") or ""),
        "prompt_version": cfg.get("prompt_version") or PROMPT_VERSION,
        "rubric_version": cfg.get("rubric_version") or RUBRIC_VERSION,
        "assets": {
            "eval_dir": str(out_dir),
            "contact_sheet": manifest.get("contact_sheet"),
            "crop_sheet": manifest.get("crop_sheet"),
            "frames": manifest.get("frames"),
            "files": manifest.get("files"),
        },
        "eval_dir": str(out_dir),
        "created_at": _now(),
    }
    if render_only and fake_response is None:
        result["verdict"] = "review_required"
        result["summary"] = "仅渲染评价包，未调用视觉模型"
        (out_dir / "result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    try:
        if fake_response is not None:
            parsed = fake_response
            raw_resp = {"fake": True, "parsed": fake_response}
            prompt_text = ""
        else:
            system, user = build_prompt(manifest, normalized, terms=terms)
            prompt_text = system + "\n\n" + user
            (out_dir / "prompt.txt").write_text(prompt_text, encoding="utf-8")
            call = call_vision_model(out_dir, manifest, normalized, cfg, terms=terms)
            parsed = call["parsed"]
            raw_resp = call["response"]
            result["model"] = str(cfg.get("model") or "")
        norm = normalize_eval_result(parsed, cfg=cfg,
                                     subject_sha=pack["subject_sha256"])
        result.update(norm)
        result["status"] = "evaluated"
        result["raw_response"] = raw_resp
        result["subject"] = {
            "look_id": look_id, "look_name": look_name,
            "canonical_key": normalized["canonical_key"],
            "family": normalized["family"], "tags": normalized["tags"],
        }
        result["metrics"] = None
    except EvaluationError as exc:
        result["status"] = "failed"
        result["error"] = str(exc)
        result["verdict"] = "review_required"
        (out_dir / "result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        raise
    (out_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def list_eval_results(out_root: str | Path | None, subject_sha: str) -> list[Path]:
    root = Path(out_root) if out_root else eval_root()
    base = root / subject_sha
    if not base.is_dir():
        return []
    return sorted(base.glob("*/result.json"),
                  key=lambda p: p.stat().st_mtime, reverse=True)


def load_latest_eval(out_root: str | Path | None, subject_sha: str,
                     require_evaluated: bool = True) -> dict | None:
    for p in list_eval_results(out_root, subject_sha):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if require_evaluated and data.get("status") not in ("evaluated", None):
            continue
        if data.get("verdict"):
            return data
    return None
