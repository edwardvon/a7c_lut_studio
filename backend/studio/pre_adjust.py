"""预调节真实调色算子（作用于目标效果，训练时同样被烘焙进目标）。

输入/输出均为显示域 sRGB 0..1，按专业调色顺序处理：
  线性光白平衡与曝光 → sRGB 显示编码 → 对比度/高光/阴影/白色/黑色/褪色
  → 自然饱和度/饱和度/色相 → HSL 8 色带颜色混合 → 分离色调 → 强度混合。
"""
from __future__ import annotations

import numpy as np

from .config import DEFAULT_PRE_ADJUST, HSL_CHANNELS, PRE_ADJUST_DEFS

LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
HSL_CENTERS = np.array([0, 30, 60, 120, 180, 240, 280, 320], dtype=np.float32)
_HSL_KEYS = [c["key"] for c in HSL_CHANNELS]
_NUMERIC_DEFAULTS = {d["key"]: d["default"] for d in PRE_ADJUST_DEFS}
_CURVE_KEYS = ("rgb", "r", "g", "b")


def _srgb_decode(x: np.ndarray) -> np.ndarray:
    x = np.clip(np.asarray(x, dtype=np.float32), 0.0, None)
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def _srgb_encode_ext(lin: np.ndarray) -> np.ndarray:
    """保留高光余量的 sRGB 编码（允许 >1，便于后续高光恢复）。"""
    x = np.maximum(np.asarray(lin, dtype=np.float32), 0.0)
    return np.where(x <= 0.0031308, x * 12.92,
                    1.055 * np.power(x, 1.0 / 2.4) - 0.055)


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def rgb_to_hsv(rgb: np.ndarray) -> np.ndarray:
    rgb = np.atleast_2d(np.asarray(rgb, dtype=np.float32))
    r, g, b = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    diff = mx - mn
    h = np.zeros_like(mx)
    nz = diff > 1e-12
    mask_r = nz & (mx == r)
    mask_g = nz & (~mask_r) & (mx == g)
    mask_b = nz & (~mask_r) & (~mask_g)
    h[mask_r] = (60.0 * ((g[mask_r] - b[mask_r]) / diff[mask_r])) % 360.0
    h[mask_g] = (60.0 * ((b[mask_g] - r[mask_g]) / diff[mask_g]) + 120.0) % 360.0
    h[mask_b] = (60.0 * ((r[mask_b] - g[mask_b]) / diff[mask_b]) + 240.0) % 360.0
    s = np.divide(diff, mx, out=np.zeros_like(mx), where=mx > 1e-12)
    return np.column_stack((h, s, mx))


def hsv_to_rgb(hsv: np.ndarray) -> np.ndarray:
    hsv = np.atleast_2d(np.asarray(hsv, dtype=np.float32))
    h = np.mod(hsv[:, 0], 360.0) / 60.0
    s = np.clip(hsv[:, 1], 0.0, 1.0)
    v = np.clip(hsv[:, 2], 0.0, 1.0)
    c = v * s
    x = c * (1.0 - np.abs(np.mod(h, 2.0) - 1.0))
    m = v - c
    sector = np.floor(h).astype(int) % 6
    r = np.select([sector == 0, sector == 1, sector == 2, sector == 3, sector == 4, sector == 5],
                  [c, x, 0.0, 0.0, x, c]) + m
    g = np.select([sector == 0, sector == 1, sector == 2, sector == 3, sector == 4, sector == 5],
                  [x, c, c, x, 0.0, 0.0]) + m
    b = np.select([sector == 0, sector == 1, sector == 2, sector == 3, sector == 4, sector == 5],
                  [0.0, 0.0, x, c, c, x]) + m
    return np.column_stack((r, g, b))


def _luma(rgb: np.ndarray) -> np.ndarray:
    return rgb @ LUMA


def _get(adj: dict, key: str) -> float:
    try:
        return float(adj.get(key, _NUMERIC_DEFAULTS.get(key, 0)))
    except (TypeError, ValueError):
        return float(_NUMERIC_DEFAULTS.get(key, 0))


def _curve_identity(points) -> bool:
    if not isinstance(points, (list, tuple)) or len(points) != 2:
        return False
    try:
        (x0, y0), (x1, y1) = points
        return (abs(float(x0)) < 1e-6 and abs(float(y0)) < 1e-6
                and abs(float(x1) - 1.0) < 1e-6 and abs(float(y1) - 1.0) < 1e-6)
    except (TypeError, ValueError):
        return False


def _curves_identity(curves) -> bool:
    if not isinstance(curves, dict):
        return True
    return all(_curve_identity(curves.get(k)) for k in _CURVE_KEYS)


def eval_curve(points, x: np.ndarray) -> np.ndarray:
    """单调三次 Hermite（PCHIP）曲线求值，与前端 CurveEditor 绘制算法一致。"""
    pts = np.asarray(points, dtype=np.float64)
    xs, ys = pts[:, 0], pts[:, 1]
    xq = np.clip(np.asarray(x, dtype=np.float64), 0.0, 1.0)
    n = len(xs)
    if n == 2:
        slope = (ys[1] - ys[0]) / max(xs[1] - xs[0], 1e-9)
        return np.clip(ys[0] + slope * (xq - xs[0]), 0.0, 1.0)
    h = np.diff(xs)
    delta = np.diff(ys) / h
    d = np.zeros(n, dtype=np.float64)
    for i in range(1, n - 1):
        if delta[i - 1] * delta[i] <= 0:
            d[i] = 0.0
        else:
            w1 = 2.0 * h[i] + h[i - 1]
            w2 = h[i] + 2.0 * h[i - 1]
            d[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])

    def endpoint(h0, h1, d0, d1):
        val = ((2.0 * h0 + h1) * d0 - h0 * d1) / (h0 + h1)
        if val * d0 <= 0:
            return 0.0
        if d0 * d1 <= 0 and abs(val) > 3.0 * abs(d0):
            return 3.0 * d0
        return val

    d[0] = endpoint(h[0], h[1], delta[0], delta[1])
    d[-1] = endpoint(h[-1], h[-2], delta[-1], delta[-2])
    idx = np.clip(np.searchsorted(xs, xq, side="right") - 1, 0, n - 2)
    hh = h[idx]
    t = (xq - xs[idx]) / hh
    h00 = 2 * t ** 3 - 3 * t ** 2 + 1
    h10 = t ** 3 - 2 * t ** 2 + t
    h01 = -2 * t ** 3 + 3 * t ** 2
    h11 = t ** 3 - t ** 2
    y = (h00 * ys[idx] + h10 * hh * d[idx]
         + h01 * ys[idx + 1] + h11 * hh * d[idx + 1])
    return np.clip(y, 0.0, 1.0)


def _build_curve_lut(points, size: int = 1024) -> np.ndarray:
    """把曲线预采样为 1025 点查找表，避免对整幅图逐像素做样条求值。"""
    grid = np.linspace(0.0, 1.0, size + 1)
    return eval_curve(points, grid).astype(np.float32)


def _apply_curve_lut(lut: np.ndarray, x: np.ndarray) -> np.ndarray:
    xq = np.clip(np.asarray(x, dtype=np.float32), 0.0, 1.0) * (len(lut) - 1)
    i0 = np.floor(xq).astype(np.int32)
    np.minimum(i0, len(lut) - 2, out=i0)
    t = (xq - i0).astype(np.float32)
    return lut[i0] + (lut[i0 + 1] - lut[i0]) * t


def _apply_curves(disp: np.ndarray, curves: dict) -> np.ndarray:
    out = np.asarray(disp, dtype=np.float32).copy()
    rgb_pts = curves.get("rgb")
    if rgb_pts and not _curve_identity(rgb_pts):
        lut = _build_curve_lut(rgb_pts)
        out = _apply_curve_lut(lut, out)
    for idx, key in enumerate(("r", "g", "b")):
        pts = curves.get(key)
        if pts and not _curve_identity(pts):
            lut = _build_curve_lut(pts)
            out[:, idx] = _apply_curve_lut(lut, out[:, idx])
    return np.clip(out, 0.0, 1.0)


def is_identity(adj: dict) -> bool:
    for key, default in _NUMERIC_DEFAULTS.items():
        if abs(_get(adj, key) - float(default)) > 1e-9:
            return False
    if not _curves_identity(adj.get("curves")):
        return False
    return True


def _apply_hsl_mixer(disp: np.ndarray, adj: dict) -> np.ndarray:
    hue_vals = np.array([_get(adj, f"{k}_h") / 100.0 for k in _HSL_KEYS])
    sat_vals = np.array([_get(adj, f"{k}_s") / 100.0 for k in _HSL_KEYS])
    lum_vals = np.array([_get(adj, f"{k}_l") / 100.0 for k in _HSL_KEYS])
    hsv = rgb_to_hsv(disp)
    h, s, v = hsv[:, 0], hsv[:, 1], hsv[:, 2]
    idx = np.searchsorted(HSL_CENTERS, h, side="right") - 1
    idx = np.clip(idx, 0, len(HSL_CENTERS) - 1)
    idx_hi = (idx + 1) % len(HSL_CENTERS)
    lo = HSL_CENTERS[idx]
    hi = np.where(idx == len(HSL_CENTERS) - 1, HSL_CENTERS[0] + 360.0, HSL_CENTERS[idx_hi])
    t = np.clip((h - lo) / np.maximum(hi - lo, 1e-6), 0.0, 1.0)
    w_lo = 1.0 - t
    w_hi = t
    # 每个色带对相邻两个中心取线性权重
    dh = np.zeros_like(h)
    ds = np.zeros_like(h)
    dv = np.zeros_like(h)
    for b in range(len(HSL_CENTERS)):
        weight = np.where(idx == b, w_lo, 0.0) + np.where(idx_hi == b, w_hi, 0.0)
        dh += weight * (hue_vals[b] * 30.0)
        ds += weight * (sat_vals[b] * 0.8)
        dv += weight * (lum_vals[b] * 0.45)
    # 中性像素不受色带影响
    sat_mask = _smoothstep(0.015, 0.12, s)
    h2 = h + dh * sat_mask
    s2 = np.clip(s * (1.0 + ds * sat_mask), 0.0, 1.0)
    v2 = np.clip(v * (1.0 + dv * sat_mask), 0.0, 1.0)
    return hsv_to_rgb(np.column_stack((h2, s2, v2)))


def apply_pre_adjust(rgb01: np.ndarray, adj: dict | None) -> np.ndarray:
    """对显示域 sRGB 数组应用预调节；保持输入形状，输出 [0,1] float64。"""
    x = np.asarray(rgb01, dtype=np.float32)
    shape = x.shape
    flat = np.clip(x.reshape(-1, 3), 0.0, 1.0)
    adj = adj or {}
    if is_identity(adj):
        return flat.reshape(shape).copy()

    ev = _get(adj, "exposure")
    temp = _get(adj, "temperature") / 100.0
    tint = _get(adj, "tint") / 100.0
    contrast = _get(adj, "contrast") / 100.0
    highlights = _get(adj, "highlights") / 100.0
    shadows = _get(adj, "shadows") / 100.0
    whites = _get(adj, "whites") / 100.0
    blacks = _get(adj, "blacks") / 100.0
    fade = _get(adj, "fade") / 100.0
    vibrance = _get(adj, "vibrance") / 100.0
    saturation = _get(adj, "saturation") / 100.0
    hue_shift = _get(adj, "hue")
    strength = _get(adj, "strength") / 100.0

    # 1) 线性光：白平衡增益（保持亮度）+ 曝光
    lin = _srgb_decode(flat)
    rg = float(np.exp2(0.32 * temp))
    bg = float(np.exp2(-0.32 * temp))
    gg = float(np.exp2(-0.20 * tint))
    gains = np.array([rg, gg, bg], dtype=np.float32)
    gains = gains / float(LUMA @ gains)
    lin = np.clip(lin * gains[None, :] * float(2.0 ** ev), 0.0, 8.0)
    disp = _srgb_encode_ext(lin)

    # 2) 影调：对比度
    if abs(contrast) > 1e-9:
        disp = (disp - 0.5) * (1.0 + 0.75 * contrast) + 0.5

    # 3) 高光 / 阴影 / 白色 / 黑色：按亮度区域平滑加权
    if any(abs(v) > 1e-9 for v in (highlights, shadows, whites, blacks)):
        lum = _luma(disp)
        lc = np.clip(lum, 0.0, 1.0)
        w_sh = (1.0 - _smoothstep(0.0, 0.55, lc)) ** 1.2
        w_hi = _smoothstep(0.45, 1.0, lc) ** 1.2
        w_bl = np.exp(-((lc / 0.20) ** 2))
        w_wh = np.exp(-(((1.0 - lc) / 0.20) ** 2))
        delta = (0.28 * (shadows * w_sh + highlights * w_hi)
                 + 0.16 * (blacks * w_bl + whites * w_wh))
        # 高光/白余额外对 >1 的余量做比例压缩，便于恢复过曝区
        excess = np.maximum(lum - 1.0, 0.0)
        if highlights < 0 or whites < 0:
            pull = (abs(min(highlights, 0.0)) * 0.35 + abs(min(whites, 0.0)) * 0.35)
            delta = delta - excess * pull
        disp = disp + delta[:, None]

    # 4) 褪色：抬黑 + 轻微降低反差
    if fade > 1e-9:
        lift = 0.12 * fade
        disp = lift + disp * (1.0 - lift)

    disp = np.clip(disp, 0.0, 1.0)

    # 曲线：RGB 主曲线 + 单通道曲线（单调三次 Hermite）
    curves = adj.get("curves")
    if isinstance(curves, dict) and not _curves_identity(curves):
        disp = _apply_curves(disp, curves)

    # 5) 自然饱和度 / 饱和度
    if abs(vibrance) > 1e-9 or abs(saturation) > 1e-9 or fade > 1e-9:
        lum = _luma(disp)
        mx = disp.max(axis=1)
        mn = disp.min(axis=1)
        sat = np.where(mx > 1e-6, (mx - mn) / np.maximum(mx, 1e-6), 0.0)
        factor = (1.0 + saturation
                  + vibrance * (1.0 - sat * 0.65) * 0.75
                  - fade * 0.12)
        factor = np.maximum(factor, 0.0)
        disp = lum[:, None] + (disp - lum[:, None]) * factor[:, None]
        disp = np.clip(disp, 0.0, 1.0)

    # 6) 色相微调 + HSL 颜色混合
    hsl_active = any(abs(_get(adj, f"{k}_{a}")) > 1e-9
                     for k in _HSL_KEYS for a in ("h", "s", "l"))
    if abs(hue_shift) > 1e-9 or hsl_active:
        if abs(hue_shift) > 1e-9:
            hsv = rgb_to_hsv(disp)
            hsv[:, 0] = np.mod(hsv[:, 0] + hue_shift, 360.0)
            disp = hsv_to_rgb(hsv)
            disp = np.clip(disp, 0.0, 1.0)
        if hsl_active:
            disp = _apply_hsl_mixer(disp, adj)
            disp = np.clip(disp, 0.0, 1.0)

    # 7) 分离色调
    sh_sat = _get(adj, "split_shadow_sat") / 100.0
    hi_sat = _get(adj, "split_highlight_sat") / 100.0
    if sh_sat > 1e-9 or hi_sat > 1e-9:
        balance = _get(adj, "split_balance") / 100.0
        lum = np.clip(_luma(disp), 0.0, 1.0)
        pivot = 0.5 - 0.35 * balance
        w_hi = _smoothstep(pivot - 0.35, pivot + 0.35, lum)
        w_sh = 1.0 - w_hi
        if sh_sat > 1e-9:
            tint_rgb = hsv_to_rgb(np.array([[ _get(adj, "split_shadow_hue") % 360.0, 1.0, 1.0 ]]))[0]
            tint_lum = max(float(tint_rgb @ LUMA), 1e-6)
            tinted = tint_rgb[None, :] * (lum / tint_lum)[:, None]
            alpha = (min(sh_sat, 1.0) * 0.85 * w_sh)[:, None]
            disp = disp * (1.0 - alpha) + np.clip(tinted, 0.0, 1.0) * alpha
        if hi_sat > 1e-9:
            tint_rgb = hsv_to_rgb(np.array([[ _get(adj, "split_highlight_hue") % 360.0, 1.0, 1.0 ]]))[0]
            tint_lum = max(float(tint_rgb @ LUMA), 1e-6)
            tinted = tint_rgb[None, :] * (lum / tint_lum)[:, None]
            alpha = (min(hi_sat, 1.0) * 0.85 * w_hi)[:, None]
            disp = disp * (1.0 - alpha) + np.clip(tinted, 0.0, 1.0) * alpha
        disp = np.clip(disp, 0.0, 1.0)

    # 8) 强度混合（与未预调的目标效果混合）
    if strength < 1.0 - 1e-9:
        s = max(0.0, min(1.0, strength))
        disp = flat * (1.0 - s) + disp * s

    return np.clip(disp, 0.0, 1.0).reshape(shape)
