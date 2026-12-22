"""滤镜工坊配置：本地数据目录、基础风格包、训练帧池与预调参数定义。

原则：
- 基础风格包、训练帧与训练关键参数只放本地（data/studio、baseline），不随公开仓库发布；
- 对前端只暴露文件名/数量/可用状态，不暴露本机绝对路径。
"""
from __future__ import annotations

import math
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

CUBE_MAX_BYTES = 64 * 1024 * 1024
DCP_MAX_BYTES = 16 * 1024 * 1024
CUBE_MIN_SIZE = 2
CUBE_MAX_SIZE = 129

HSL_CHANNELS = [
    {"key": "red", "label": "红", "color": "#e0655a"},
    {"key": "orange", "label": "橙", "color": "#e69a52"},
    {"key": "yellow", "label": "黄", "color": "#e3cc57"},
    {"key": "green", "label": "绿", "color": "#6cba6e"},
    {"key": "aqua", "label": "青", "color": "#58bfc0"},
    {"key": "blue", "label": "蓝", "color": "#5b8fde"},
    {"key": "purple", "label": "紫", "color": "#9975d6"},
    {"key": "magenta", "label": "洋红", "color": "#d46fb5"},
]

# 预调节控件定义（前后端共用，顺序即显示顺序）
PRE_ADJUST_DEFS = [
    {"key": "exposure", "label": "曝光", "group": "tone", "min": -3.0, "max": 3.0,
     "step": 0.05, "default": 0.0, "decimals": 2, "unit": "EV"},
    {"key": "contrast", "label": "对比度", "group": "tone", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "highlights", "label": "高光", "group": "tone", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "shadows", "label": "阴影", "group": "tone", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "whites", "label": "白色", "group": "tone", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "blacks", "label": "黑色", "group": "tone", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "fade", "label": "褪色", "group": "tone", "min": 0, "max": 100,
     "step": 1, "default": 0},
    {"key": "temperature", "label": "色温", "group": "color", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "tint", "label": "色调", "group": "color", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "vibrance", "label": "自然饱和度", "group": "color", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "saturation", "label": "饱和度", "group": "color", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "hue", "label": "色相微调", "group": "color", "min": -60, "max": 60,
     "step": 1, "default": 0, "unit": "°"},
    # 分离色调
    {"key": "split_shadow_hue", "label": "阴影色相", "group": "split", "min": 0, "max": 360,
     "step": 1, "default": 210, "unit": "°"},
    {"key": "split_shadow_sat", "label": "阴影饱和度", "group": "split", "min": 0, "max": 100,
     "step": 1, "default": 0},
    {"key": "split_highlight_hue", "label": "高光色相", "group": "split", "min": 0, "max": 360,
     "step": 1, "default": 40, "unit": "°"},
    {"key": "split_highlight_sat", "label": "高光饱和度", "group": "split", "min": 0, "max": 100,
     "step": 1, "default": 0},
    {"key": "split_balance", "label": "平衡", "group": "split", "min": -100, "max": 100,
     "step": 1, "default": 0},
    {"key": "strength", "label": "强度", "group": "effect", "min": 0, "max": 100,
     "step": 1, "default": 100, "unit": "%"},
]

# 颜色混合（HSL）：8 个色带 × 色相/饱和度/明亮度
_HSL_ASPECTS = [("h", "色相"), ("s", "饱和度"), ("l", "明亮度")]
for _ch in HSL_CHANNELS:
    for _aspect, _aspect_label in _HSL_ASPECTS:
        PRE_ADJUST_DEFS.append({
            "key": f"{_ch['key']}_{_aspect}",
            "label": f"{_ch['label']} · {_aspect_label}",
            "group": "hsl",
            "channel": _ch["key"],
            "aspect": _aspect,
            "min": -100, "max": 100, "step": 1, "default": 0,
        })

CURVE_CHANNELS = [
    {"key": "rgb", "label": "RGB", "color": "#f0a35e"},
    {"key": "r", "label": "红", "color": "#e0655a"},
    {"key": "g", "label": "绿", "color": "#6cba6e"},
    {"key": "b", "label": "蓝", "color": "#5b8fde"},
]

PRE_ADJUST_GROUPS = [
    {"key": "tone", "label": "影调"},
    {"key": "curve", "label": "曲线"},
    {"key": "color", "label": "色彩"},
    {"key": "hsl", "label": "颜色混合"},
    {"key": "split", "label": "分离色调"},
    {"key": "effect", "label": "强度"},
]


def default_curves() -> dict:
    return {ch["key"]: [[0.0, 0.0], [1.0, 1.0]] for ch in CURVE_CHANNELS}


def normalize_curves(raw) -> dict:
    """校验曲线控制点：4 条通道，每条 2..12 个点，x 严格递增且端点固定 0/1。"""
    if raw is None:
        return default_curves()
    if not isinstance(raw, dict):
        raise ValueError("curves 必须是对象")
    out = {}
    for ch in CURVE_CHANNELS:
        key = ch["key"]
        points = raw.get(key)
        if points is None:
            out[key] = [[0.0, 0.0], [1.0, 1.0]]
            continue
        if not isinstance(points, list) or not (2 <= len(points) <= 12):
            raise ValueError(f"曲线「{ch['label']}」需要 2..12 个控制点")
        cleaned: list[list[float]] = []
        for pt in points:
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                raise ValueError("曲线控制点必须是 [x, y]")
            try:
                x, y = float(pt[0]), float(pt[1])
            except (TypeError, ValueError) as exc:
                raise ValueError("曲线控制点必须是数字") from exc
            if not (math.isfinite(x) and math.isfinite(y)):
                raise ValueError("曲线控制点必须是有限数值")
            cleaned.append([max(0.0, min(1.0, x)), max(0.0, min(1.0, y))])
        cleaned.sort(key=lambda p: p[0])
        if abs(cleaned[0][0]) > 1e-6 or abs(cleaned[-1][0] - 1.0) > 1e-6:
            raise ValueError("曲线首尾控制点必须固定在 x=0 与 x=1")
        cleaned[0][0] = 0.0
        cleaned[-1][0] = 1.0
        for a, b in zip(cleaned, cleaned[1:]):
            if b[0] - a[0] <= 1e-4:
                raise ValueError("曲线控制点的 x 必须严格递增")
        out[key] = [[round(x, 4), round(y, 4)] for x, y in cleaned]
    return out


DEFAULT_PRE_ADJUST = {d["key"]: d["default"] for d in PRE_ADJUST_DEFS}
DEFAULT_PRE_ADJUST["curves"] = default_curves()

INPUT_DOMAINS = [
    {"key": "display", "label": "显示域 sRGB",
     "desc": "最常见：Lightroom / 达芬奇等导出的显示域创意 LUT"},
    {"key": "linear", "label": "线性 sRGB",
     "desc": "线性光空间应用，输出再编码为显示 sRGB"},
    {"key": "prophoto", "label": "ProPhoto（D50, γ1.8）",
     "desc": "如 DXO / Sony Look 的 ProPhoto 编码 cube"},
    {"key": "camera", "label": "相机线性域",
     "desc": "白平衡后的 camera-linear 作为输入"},
]
def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip()
    return Path(raw) if raw else None


def builtin_dir() -> Path:
    """内置 RAW 样张目录（与 server.py 的 LUT_STUDIO_BUILTIN_DIR 保持一致）。"""
    return _env_path("LUT_STUDIO_BUILTIN_DIR") or (PROJECT_ROOT / "assets")


def builtin_cache_dir() -> Path:
    return builtin_dir() / "previews"


def studio_data_dir() -> Path:
    """本地配置目录（基础风格包、训练参数等），默认 data/studio/。"""
    return _env_path("LUT_STUDIO_DATA_DIR") or (PROJECT_ROOT / "data" / "studio")


def drafts_dir() -> Path:
    """草稿目录，默认 data/drafts/；可用 LUT_STUDIO_DRAFTS_DIR 单独覆盖。"""
    override = _env_path("LUT_STUDIO_DRAFTS_DIR")
    if override:
        return override
    data_dir = _env_path("LUT_STUDIO_DATA_DIR")
    if data_dir:
        return data_dir / "drafts"
    return PROJECT_ROOT / "data" / "drafts"


def base_pack_path() -> Path:
    """本地基础风格包（冻结 matrix/gamma 基座）。"""
    return _env_path("LUT_STUDIO_BASE_PACK") or (
        studio_data_dir() / "base_pack" / "coef8_wb_Standard.json")


def training_params_path() -> Path:
    """本地训练关键参数文件（暂不公开的参数放这里）。"""
    return _env_path("LUT_STUDIO_TRAINING_PARAMS") or (
        studio_data_dir() / "training_params.json")


def custom_frames_dir() -> Path:
    """用户手动导入的自定义 RAW 帧目录（本地私有，data/studio/custom_frames/）。"""
    return _env_path("LUT_STUDIO_CUSTOM_FRAMES") or (
        studio_data_dir() / "custom_frames")


def _local_training_frames_dir() -> Path | None:
    """本地帧池目录：读取 data/studio/training_frames_dir.txt（本地配置，不入库）。"""
    path = studio_data_dir() / "training_frames_dir.txt"
    try:
        raw = path.read_text("utf-8").strip()
    except OSError:
        return None
    return Path(raw) if raw else None


def training_frame_dirs() -> list[tuple[str, Path]]:
    """训练帧池目录：内置 assets/ 固定参与；本地帧池可用环境变量或本地配置覆盖；另含自定义导入。"""
    dirs: list[tuple[str, Path]] = [("builtin", PROJECT_ROOT / "assets")]
    env = os.environ.get("LUT_STUDIO_TRAINING_FRAMES", "").strip()
    if env:
        for raw in env.split(os.pathsep):
            piece = raw.strip()
            if piece:
                dirs.append(("local", Path(piece)))
    else:
        local_dir = _local_training_frames_dir()
        if local_dir:
            dirs.append(("local", local_dir))
    dirs.append(("custom", custom_frames_dir()))
    return dirs


def list_training_frames() -> list[dict]:
    """列出可用训练帧（只返回文件名/来源/大小，不暴露绝对路径）。"""
    items: list[dict] = []
    seen: set[str] = set()
    for source, folder in training_frame_dirs():
        if not folder.is_dir():
            continue
        files = [p for p in folder.iterdir()
                 if p.is_file() and p.suffix.lower() == ".arw"]
        files.sort(key=lambda p: p.name.lower())
        for p in files:
            key = f"{source}:{p.name.lower()}"
            if key in seen:
                continue
            seen.add(key)
            items.append({
                "id": f"{source}:{p.name}",
                "filename": p.name,
                "source": source,
                "size": p.stat().st_size,
            })
    return items


def normalize_pre_adjust(raw) -> dict:
    """把任意输入整理为合法预调字典（缺省补默认、越界夹取、按步进量化）。"""
    out = {d["key"]: d["default"] for d in PRE_ADJUST_DEFS}
    if not isinstance(raw, dict):
        out["curves"] = default_curves()
        return out
    by_key = {d["key"]: d for d in PRE_ADJUST_DEFS}
    for key, value in raw.items():
        d = by_key.get(key)
        if d is None or isinstance(value, bool):
            continue
        try:
            num = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"预调参数「{d['label']}」必须是数字") from exc
        if not math.isfinite(num):
            raise ValueError(f"预调参数「{d['label']}」必须是有限数值")
        lo, hi, step = float(d["min"]), float(d["max"]), float(d["step"])
        num = max(lo, min(hi, num))
        num = lo + round((num - lo) / step) * step
        if d.get("decimals") is None:
            out[key] = int(round(num))
        else:
            out[key] = round(num, int(d["decimals"]))
    out["curves"] = normalize_curves(raw.get("curves"))
    return out


def validate_meta(meta: dict, fallback_stem: str = "look") -> dict:
    """校验并规范化可编辑元信息（名称/唯一 ID/短码/修订号）。"""
    import re

    if not isinstance(meta, dict):
        raise ValueError("元信息必须是对象")

    def has_control(text: str) -> bool:
        return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)

    stem = Path(fallback_stem).stem or "look"
    raw_name = meta.get("look_name", "")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if not name:
        name = stem.strip()[:63] or "look"
    if has_control(name):
        raise ValueError("显示名不能包含控制字符")
    name_bytes = len(name.encode("utf-8"))
    if not (1 <= name_bytes <= 63):
        raise ValueError("显示名需为 1..63 字节（UTF-8，一个汉字 3 字节）")

    raw_id = meta.get("look_id", "")
    look_id = raw_id.strip() if isinstance(raw_id, str) else ""
    if not look_id:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", stem).strip("-").lower() or "studio-look"
        look_id = slug[:31]
    if has_control(look_id):
        raise ValueError("唯一 ID 不能包含控制字符")
    id_bytes = len(look_id.encode("utf-8"))
    if not (1 <= id_bytes <= 31):
        raise ValueError("唯一 ID 需为 1..31 字节（UTF-8）")

    raw_code = meta.get("short_code", "")
    short_code = raw_code.strip() if isinstance(raw_code, str) else ""
    if has_control(short_code):
        raise ValueError("短码不能包含控制字符")
    if len(short_code.encode("utf-8")) > 16:
        raise ValueError("短码最长 16 字节（UTF-8）")

    raw_rev = meta.get("revision", 1)
    if isinstance(raw_rev, bool):
        raise ValueError("修订号必须是整数")
    try:
        revision = int(raw_rev)
    except (TypeError, ValueError) as exc:
        raise ValueError("修订号必须是整数") from exc
    if not (1 <= revision <= 0xFFFFFFFF):
        raise ValueError("修订号需为 1..4294967295")

    return {
        "look_name": name,
        "look_id": look_id,
        "short_code": short_code,
        "revision": revision,
    }
