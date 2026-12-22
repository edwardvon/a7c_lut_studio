"""参考图风格模拟：提取参考图的影调/色彩风格签名，并优化出一组 pre_adjust 初调参数。

这不是逐像素风格迁移（参考图与拍摄内容通常不同），而是：
1. 从参考图统计感知色彩空间（CIELAB）中的亮度分位、色度分位与全局/阴影/高光色偏；
2. 在源 Base Look 对内置 RAW 探针样本的渲染结果上，用同一套真实 pre_adjust 算子优化参数，
   使渲染结果的风格签名接近参考图；
3. 输出规范化后的 pre_adjust，供微调界面继续手动调整和烘焙。
"""
from __future__ import annotations

import copy
import io
import json
import threading
from collections import OrderedDict

import numpy as np
from PIL import Image

from . import config as C
from . import fitmath as F
from . import pre_adjust as PA

_L_LEVELS = np.array([0.02, 0.10, 0.25, 0.50, 0.75, 0.90, 0.98], dtype=np.float64)
_C_LEVELS = np.array([0.50, 0.75, 0.90, 0.97], dtype=np.float64)
_DESC_WEIGHTS = np.array(
    [1.0] * len(_L_LEVELS)
    + [0.9] * len(_C_LEVELS)
    + [0.5, 0.5]       # 全局 mean(a,b)
    + [0.7, 0.7]       # 阴影区 mean(a,b)
    + [0.7, 0.7],      # 高光区 mean(a,b)
    dtype=np.float64,
)

# (key, lo, hi, initial_step, cyclic)
_SPECS = [
    ("exposure", -1.5, 1.5, 0.25, False),
    ("contrast", -60.0, 60.0, 6.0, False),
    ("highlights", -55.0, 55.0, 6.0, False),
    ("shadows", -55.0, 55.0, 6.0, False),
    ("whites", -40.0, 40.0, 4.0, False),
    ("blacks", -40.0, 40.0, 4.0, False),
    ("fade", 0.0, 40.0, 3.0, False),
    ("temperature", -60.0, 60.0, 5.0, False),
    ("tint", -40.0, 40.0, 4.0, False),
    ("vibrance", -50.0, 50.0, 5.0, False),
    ("saturation", -50.0, 50.0, 5.0, False),
    ("hue", -30.0, 30.0, 4.0, False),
    ("split_shadow_hue", 0.0, 360.0, 20.0, True),
    ("split_shadow_sat", 0.0, 45.0, 4.0, False),
    ("split_highlight_hue", 0.0, 360.0, 20.0, True),
    ("split_highlight_sat", 0.0, 45.0, 4.0, False),
    ("split_balance", -50.0, 50.0, 5.0, False),
]

_PROBE_CACHE: "OrderedDict[str, np.ndarray]" = OrderedDict()
_PROBE_LOCK = threading.Lock()
_PROBE_MAX = 4
_PER_FRAME = 420


def _to8(rgb: np.ndarray) -> np.ndarray:
    return np.clip(np.asarray(rgb) * 255.0 + 0.5, 0, 255).astype(np.uint8)


def _descriptor(rgb01: np.ndarray) -> np.ndarray:
    lab = F.srgb_to_lab(_to8(rgb01))
    light = lab[:, 0] / 100.0
    aa = lab[:, 1] / 100.0
    bb = lab[:, 2] / 100.0
    chroma = np.hypot(aa, bb)
    ql = np.quantile(light, _L_LEVELS)
    qc = np.quantile(chroma, _C_LEVELS)
    mean_ab = np.array([aa.mean(), bb.mean()], dtype=np.float64)
    lo = light <= np.quantile(light, 0.25)
    hi = light >= np.quantile(light, 0.75)
    shadow_ab = np.array([aa[lo].mean(), bb[lo].mean()], dtype=np.float64)
    high_ab = np.array([aa[hi].mean(), bb[hi].mean()], dtype=np.float64)
    return np.concatenate([ql, qc, mean_ab, shadow_ab, high_ab])


def _probe_base(base_recipe: dict) -> np.ndarray:
    """源 Look 在内置 RAW 抽样像素上的显示域渲染结果（缓存）。"""
    from . import look_bake as LB

    key = LB._visual_key(base_recipe)
    with _PROBE_LOCK:
        hit = _PROBE_CACHE.get(key)
        if hit is not None:
            _PROBE_CACHE.move_to_end(key)
            return hit
    parts = []
    for name in LB._GRID_SAMPLE_NAMES:
        path = C.builtin_cache_dir() / f"{name}_raw_linear.npz"
        if not path.is_file():
            continue
        try:
            arr = np.load(str(path))["arr"].reshape(-1, 3)
        except Exception:
            continue
        if len(arr) == 0:
            continue
        if len(arr) > _PER_FRAME:
            idx = np.linspace(0, len(arr) - 1, _PER_FRAME).astype(np.int64)
            arr = arr[idx]
        parts.append(np.asarray(arr, dtype=np.float64))
    if not parts:
        raise ValueError("缺少内置 RAW 预览缓存，无法进行参考图风格分析")
    px = np.vstack(parts)
    rendered = np.clip(LB._forward_recipe(base_recipe, px), 0.0, 1.0)
    with _PROBE_LOCK:
        _PROBE_CACHE[key] = rendered
        _PROBE_CACHE.move_to_end(key)
        while len(_PROBE_CACHE) > _PROBE_MAX:
            _PROBE_CACHE.popitem(last=False)
    return rendered


def _decode_reference(data: bytes) -> np.ndarray:
    if not data:
        raise ValueError("参考图内容为空")
    if len(data) > 24 * 1024 * 1024:
        raise ValueError("参考图不能超过 24 MB")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        img = img.convert("RGB")
    except Exception as exc:
        raise ValueError(f"无法解析参考图：{exc}") from exc
    if max(img.size) > 256:
        img.thumbnail((256, 256), Image.LANCZOS)
    return np.asarray(img, dtype=np.float64) / 255.0


def _make_adj(base_adj: dict, values: dict) -> dict:
    adj = copy.deepcopy(base_adj)
    for key, value in values.items():
        adj[key] = value
    return adj


def _simulate_from_arrays(base_recipe: dict, ref_rgb: np.ndarray) -> dict:
    base_disp = _probe_base(base_recipe)
    ref_desc = _descriptor(ref_rgb)
    base_desc = _descriptor(base_disp)
    base_adj = C.normalize_pre_adjust(copy.deepcopy(C.DEFAULT_PRE_ADJUST))
    base_adj["strength"] = 100.0

    def evaluate(values: dict) -> float:
        out = PA.apply_pre_adjust(base_disp, _make_adj(base_adj, values))
        desc = _descriptor(out)
        diff = (desc - ref_desc) * _DESC_WEIGHTS
        return float(np.mean(diff * diff))

    # 从亮度中位数差异给出曝光初值，避免坐标搜索在错误曝光区徘徊
    values = {}
    for key, lo, hi, _, _ in _SPECS:
        values[key] = float(np.clip(float(base_adj.get(key, 0.0)), lo, hi))
    d_med = float(ref_desc[3] - base_desc[3])  # L 中位数（0..1）
    values["exposure"] = float(np.clip(round(d_med * 3.2 / 0.05) * 0.05, -1.2, 1.2))
    best = evaluate(values)
    best_values = dict(values)

    for step_scale in (1.0, 0.6, 0.36, 0.22, 0.13):
        improved = False
        for key, lo, hi, step, cyclic in _SPECS:
            delta = step * step_scale
            cur = values[key]
            candidates = []
            for sign in (-1.0, 1.0):
                val = cur + sign * delta
                if cyclic:
                    val = val % 360.0
                else:
                    val = float(np.clip(val, lo, hi))
                if abs(val - cur) < 1e-9:
                    continue
                candidates.append(val)
            for val in candidates:
                trial = dict(values)
                trial[key] = val
                loss = evaluate(trial)
                if loss < best - 1e-10:
                    best = loss
                    best_values = dict(trial)
                    values[key] = val
                    improved = True
        if not improved and step_scale <= 0.13:
            break
    return {
        "adj": C.normalize_pre_adjust(_make_adj(base_adj, best_values)),
        "match_error": round(float(np.sqrt(max(best, 0.0)) * 100.0), 2),
        "reference": {
            "light_mean": round(float(np.mean(ref_desc[:len(_L_LEVELS)])), 4),
            "shadow_ab": [round(float(ref_desc[-4]), 4), round(float(ref_desc[-3]), 4)],
            "highlight_ab": [round(float(ref_desc[-2]), 4), round(float(ref_desc[-1]), 4)],
        },
    }


def simulate(base_recipe: dict, data: bytes, filename: str = "") -> dict:
    """根据参考图字节生成 pre_adjust 初调建议；返回 {adj, match_error, reference}。"""
    _ = filename
    ref_rgb = _decode_reference(data)
    if ref_rgb.shape[0] < 4 or ref_rgb.shape[1] < 4:
        raise ValueError("参考图尺寸过小")
    return _simulate_from_arrays(base_recipe, ref_rgb.reshape(-1, 3))


_KNOWN_KEYS = set(C.DEFAULT_PRE_ADJUST.keys()) - {"curves"}


def _clean_curves(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    out = {}
    for channel in ("rgb", "r", "g", "b"):
        pts = raw.get(channel)
        if not isinstance(pts, (list, tuple)):
            continue
        clean = []
        for pt in pts:
            if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                continue
            try:
                x = float(pt[0])
                y = float(pt[1])
            except (TypeError, ValueError):
                continue
            clean.append([min(1.0, max(0.0, x)), min(1.0, max(0.0, y))])
        if clean:
            out[channel] = clean
    return out or None


def parse_external_text(text: str) -> dict:
    """解析外部 AI 返回的文本/JSON，校验并归一化为完整 pre_adjust。"""
    if not isinstance(text, str):
        raise ValueError("返回内容必须是文本")
    raw = text.strip()
    if not raw:
        raise ValueError("请先粘贴 AI 返回的内容")
    if len(raw) > 200_000:
        raise ValueError("粘贴内容过长")
    obj = None
    decoder = json.JSONDecoder()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            obj = parsed
    except Exception:
        pass
    if obj is None:
        for idx, ch in enumerate(raw):
            if ch != "{":
                continue
            try:
                parsed, _end = decoder.raw_decode(raw[idx:])
            except Exception:
                continue
            if isinstance(parsed, dict):
                obj = parsed
                break
    if obj is None:
        raise ValueError("未在返回内容中找到 JSON 对象，请让 AI 只输出 JSON")
    for wrapper in ("adj", "pre_adjust", "parameters", "params", "suggested", "suggestion", "result"):
        if isinstance(obj.get(wrapper), dict):
            obj = obj[wrapper]
            break
    cleaned = {}
    curves = None
    ignored = []
    for key, value in obj.items():
        if key == "curves":
            curves = _clean_curves(value)
            continue
        if key not in _KNOWN_KEYS:
            ignored.append(str(key))
            continue
        if isinstance(value, bool):
            ignored.append(key)
            continue
        try:
            num = float(value)
        except (TypeError, ValueError):
            ignored.append(key)
            continue
        if not np.isfinite(num):
            ignored.append(key)
            continue
        cleaned[key] = num
    if not cleaned and not curves:
        raise ValueError("返回的 JSON 中没有可识别的调色参数")
    merged = copy.deepcopy(C.DEFAULT_PRE_ADJUST)
    merged.update(cleaned)
    if curves:
        base_curves = copy.deepcopy(C.DEFAULT_PRE_ADJUST.get("curves") or {})
        base_curves.update(curves)
        merged["curves"] = base_curves
    try:
        adj = C.normalize_pre_adjust(merged)
    except ValueError:
        merged.pop("curves", None)
        adj = C.normalize_pre_adjust(merged)
        ignored.append("curves")
    applied = sorted(cleaned.keys()) + (["curves"] if curves and "curves" not in ignored else [])
    return {
        "adj": adj,
        "applied": applied,
        "applied_count": len(applied),
        "ignored": ignored[:30],
    }
