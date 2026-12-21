"""滤镜工坊训练数学（从 new_training_v11 选择性蒸馏，仅依赖 numpy/scipy）。

包含：
- A7C 冻结前向模型：matrix_q10 → gamma96 → 8 项 coef 色度 → 5×9×9 非线性压扩网格；
- coef8 连续最小二乘（scipy least_squares）；
- 405 网格 IRLS + 平滑（dev 上按 ΔE00 选 lam）；
- ΔE00 / ΔE76 / 子集指标；
- 405 网格逻辑序与相机物理序的打包/解包（与 backend/bundle.py 的 GRID_PERMUTATION 对齐）。

不引入 Edit / sony-look-bridge / vendor 数据；原训练管线代码不被修改。
"""
from __future__ import annotations

import numpy as np

from bundle import GRID_PERMUTATION

FULL14 = 16383.0

# 与 render.py / edit_truth.py 一致的 96 点 10-bit gamma 轴（输入 0..1 线性域）
_AXIS_STARTS = (0, 32, 64, 128, 256, 512, 1024, 2048, 4096)
_AXIS_WIDTHS = (32, 32, 64, 128, 256, 512, 1024, 2048, 4096)
_AXIS_EXPONENTS = (2, 2, 3, 4, 4, 4, 4, 3, 3)
GAMMA_AXIS = np.asarray(
    [min(8191, start + (width >> exp) * k) * 256
     for start, width, exp in zip(_AXIS_STARTS, _AXIS_WIDTHS, _AXIS_EXPONENTS)
     for k in range(1, (1 << exp) + 1)],
    dtype=np.float64,
) / (128.0 * FULL14)

MODEL_LUMA = np.array([19.25, 37.5, 7.25], dtype=np.float64) / 64.0
IDENTITY_COEF = np.array([-42, -86, -42, -86, 64, 64, 64, 64], dtype=np.int64)
COEF_LO = np.array([-256] * 4 + [0] * 4, dtype=np.int64)
COEF_HI = np.full(8, 255, dtype=np.int64)

M_RGB2YCC = np.array([
    [0.299, 0.587, 0.114],
    [-0.168736, -0.331264, 0.500000],
    [0.500000, -0.418688, -0.081312],
], dtype=np.float64)
M_YCC2RGB = np.linalg.inv(M_RGB2YCC)

DEFAULT_GRID_MODEL = "nonlinear"
COMP_A = np.array([0.2601, 0.2539], dtype=np.float64)
COMP_K = np.array([2.7235, 2.7382], dtype=np.float64)
COMP_SCALE = 0.5 / (np.log1p(COMP_K / COMP_A * 0.5) / COMP_K)

_DEFAULT_LIMITS = np.tile([40, 45, 45], (405, 1))
_DEFAULT_LIMITS[:81] = [20, 23, 23]
_DEFAULT_LIMITS[40] = [9, 12, 12]


def scaled_grid_limits(max_limit: int) -> np.ndarray:
    """v17 `--grid-limits`：按默认 profile(最大 45) 比例逐节点缩放。"""
    lim = int(max_limit)
    if not 1 <= lim <= 63:
        raise ValueError("grid_limits 需在 1..63")
    return np.maximum(1, np.rint(_DEFAULT_LIMITS * (float(lim) / 45.0))).astype(int)


# ---------------------------------------------------------------- 前向模型

def apply_matrix(lin01: np.ndarray, matrix_q10) -> np.ndarray:
    m = np.asarray(matrix_q10, dtype=np.float64).reshape(3, 3) / 1024.0
    return np.asarray(lin01, dtype=np.float64) @ m.T


def apply_gamma96(x: np.ndarray, gamma96) -> np.ndarray:
    xs = np.r_[0.0, GAMMA_AXIS]
    ys = np.r_[0.0, np.asarray(gamma96, dtype=np.float64) / 1023.0]
    return np.sign(x) * np.interp(np.abs(x), xs, ys)


def _chroma(rgb: np.ndarray, params, clip: bool) -> np.ndarray:
    p = np.asarray(params, dtype=np.float64)
    shear, gains = p[:4], p[4:]
    lum = rgb @ MODEL_LUMA
    rg = rgb[:, 0] - rgb[:, 1]
    bg = rgb[:, 2] - rgb[:, 1]
    cr = rg + np.where(bg < 0.0, shear[2], shear[0]) * bg
    cb = bg + np.where(rg < 0.0, shear[3], shear[1]) * rg
    cr = cr * np.where(cr < 0.0, gains[3], gains[1])
    cb = cb * np.where(cb < 0.0, gains[2], gains[0])
    if clip:
        cr = np.clip(cr, -0.5, 0.5)
        cb = np.clip(cb, -0.5, 0.5)
    out = lum[:, None] + np.column_stack(
        (1.402 * cr, -0.7141 * cr - 0.3441 * cb, 1.772 * cb))
    return np.clip(out, 0.0, 1.0) if clip else out


def chroma_quantized(rgb: np.ndarray, coef8) -> np.ndarray:
    c = np.asarray(coef8, dtype=np.float64)
    params = np.r_[c[:4] / 256.0, c[4:] / 128.0]
    return _chroma(rgb, params, clip=True)


def stage2(lin01: np.ndarray, matrix_q10, gamma96) -> np.ndarray:
    return apply_gamma96(apply_matrix(lin01, matrix_q10), gamma96)


def student_prefix(lin01: np.ndarray, matrix_q10, gamma96, coef8) -> np.ndarray:
    return chroma_quantized(stage2(lin01, matrix_q10, gamma96), coef8)


def fit_coef8(stage2_rgb: np.ndarray, target: np.ndarray, sample: int = 20000,
              seed: int = 0, bounds=None) -> tuple[np.ndarray, float]:
    """8 项色度系数连续最小二乘，结果夹取到机内容器范围。"""
    from scipy.optimize import least_squares

    rgb_in = np.asarray(stage2_rgb, dtype=np.float64).reshape(-1, 3)
    target = np.asarray(target, dtype=np.float64).reshape(-1, 3)
    lum = rgb_in @ MODEL_LUMA
    keep = np.flatnonzero((lum > 0.03) & (lum < 0.97))
    if keep.size < 1000:
        keep = np.arange(len(rgb_in))
    rng = np.random.default_rng(seed)
    idx = rng.choice(keep, size=min(int(sample), keep.size), replace=False)
    x, t = rgb_in[idx], target[idx]

    def resid(p):
        return (_chroma(x, p, clip=False) - t).ravel()

    p0 = np.r_[-42 / 256, -86 / 256, -42 / 256, -86 / 256, 0.5, 0.5, 0.5, 0.5]
    lo = np.r_[[-1.5] * 4, [0.1] * 4]
    hi = np.r_[[1.5] * 4, [3.0] * 4]
    res = least_squares(resid, p0, bounds=(lo, hi), method="trf", max_nfev=300)
    shear = np.round(res.x[:4] * 256).astype(np.int64)
    gains = np.round(res.x[4:] * 128).astype(np.int64)
    coef = np.clip(np.r_[shear, gains], COEF_LO, COEF_HI)
    if bounds is not None:
        coef = np.clip(coef, np.asarray(bounds[0], np.int64), np.asarray(bounds[1], np.int64))
    return coef.astype(np.int64), float(np.sqrt(np.mean(res.fun ** 2)))


# ---------------------------------------------------------------- 指标

def to8(norm: np.ndarray) -> np.ndarray:
    return np.clip(np.asarray(norm, dtype=np.float64) * (FULL14 / 64.0), 0.0, 255.0)


def srgb_to_lab(rgb8: np.ndarray) -> np.ndarray:
    c = np.asarray(rgb8, dtype=np.float64) / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    m = np.array([[0.4124564, 0.3575761, 0.1804375],
                  [0.2126729, 0.7151522, 0.0721750],
                  [0.0193339, 0.1191920, 0.9503041]])
    xyz = c @ m.T / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack((116 * f[..., 1] - 16,
                     500 * (f[..., 0] - f[..., 1]),
                     200 * (f[..., 1] - f[..., 2])), -1)


def delta_e76(a8: np.ndarray, b8: np.ndarray) -> np.ndarray:
    return np.linalg.norm(srgb_to_lab(a8) - srgb_to_lab(b8), axis=-1)


def delta_e00_from_lab(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    L1, a1, b1 = np.asarray(lab1, dtype=np.float64).T
    L2, a2, b2 = np.asarray(lab2, dtype=np.float64).T
    c1 = np.hypot(a1, b1)
    c2 = np.hypot(a2, b2)
    cbar = 0.5 * (c1 + c2)
    cbar7 = cbar ** 7
    g = 0.5 * (1.0 - np.sqrt(cbar7 / (cbar7 + 25.0 ** 7)))
    a1p, a2p = (1.0 + g) * a1, (1.0 + g) * a2
    c1p, c2p = np.hypot(a1p, b1), np.hypot(a2p, b2)

    def hue(a, b):
        return np.degrees(np.arctan2(b, a)) % 360.0

    h1p, h2p = hue(a1p, b1), hue(a2p, b2)
    d_l = L2 - L1
    d_c = c2p - c1p
    d_h = h2p - h1p
    d_h = np.where(d_h > 180.0, d_h - 360.0, np.where(d_h < -180.0, d_h + 360.0, d_h))
    zero = (c1p * c2p) == 0.0
    d_h = np.where(zero, 0.0, d_h)
    d_big_h = 2.0 * np.sqrt(c1p * c2p) * np.sin(np.radians(d_h) / 2.0)

    lbar = 0.5 * (L1 + L2)
    cbarp = 0.5 * (c1p + c2p)
    hbar = h1p + h2p
    wrap = np.abs(h1p - h2p) > 180.0
    hbar = np.where(wrap, np.where(hbar < 360.0, (hbar + 360.0) / 2.0, (hbar - 360.0) / 2.0),
                    hbar / 2.0)
    hbar = np.where(zero, h1p + h2p, hbar)
    t = (1.0 - 0.17 * np.cos(np.radians(hbar - 30.0))
         + 0.24 * np.cos(np.radians(2.0 * hbar))
         + 0.32 * np.cos(np.radians(3.0 * hbar + 6.0))
         - 0.20 * np.cos(np.radians(4.0 * hbar - 63.0)))
    d_theta = 30.0 * np.exp(-(((hbar - 275.0) / 25.0) ** 2))
    cbarp7 = cbarp ** 7
    r_c = 2.0 * np.sqrt(cbarp7 / (cbarp7 + 25.0 ** 7))
    s_l = 1.0 + 0.015 * (lbar - 50.0) ** 2 / np.sqrt(20.0 + (lbar - 50.0) ** 2)
    s_c = 1.0 + 0.045 * cbarp
    s_h = 1.0 + 0.015 * cbarp * t
    r_t = -np.sin(np.radians(2.0 * d_theta)) * r_c

    l_term = d_l / s_l
    c_term = d_c / s_c
    h_term = d_big_h / s_h
    return np.sqrt(l_term ** 2 + c_term ** 2 + h_term ** 2 + r_t * c_term * h_term)


def balanced_weights(lab: np.ndarray) -> np.ndarray:
    light, a, b = lab.T
    chroma = np.hypot(a, b)
    hue = np.floor((np.arctan2(b, a) + np.pi) * 8.0 / (2.0 * np.pi)).astype(int) % 8
    key = np.minimum(np.maximum(light.astype(int), 0) // 12, 8) * 9 + np.where(chroma < 7.0, 0, hue + 1)
    w = np.bincount(key)[key] ** -0.22
    return np.clip(w / np.sqrt(np.mean(w ** 2)), 0.4, 3.0)


def luma_mask(target01: np.ndarray, lo: float = 0.02, hi: float = 0.98) -> np.ndarray:
    target = np.asarray(target01, dtype=np.float64).reshape(-1, 3)
    y = target @ np.array([0.299, 0.587, 0.114])
    return (y > lo) & (y < hi)


def _subset(d: np.ndarray, mask: np.ndarray) -> dict:
    if not mask.any():
        return {"pixels": 0, "de00_mean": None, "coverage": 0.0}
    return {"pixels": int(mask.sum()), "de00_mean": float(d[mask].mean()),
            "coverage": float(mask.mean())}


def neutral_dark_mask(rgb8: np.ndarray, max_spread: float = 3.0,
                      max_y: float = 60.0) -> np.ndarray:
    spread = rgb8.max(axis=1) - rgb8.min(axis=1)
    y = rgb8 @ np.array([0.299, 0.587, 0.114])
    return (spread <= max_spread) & (y <= max_y)


def skin_mask(rgb8: np.ndarray) -> np.ndarray:
    r, g, b = rgb8.T
    cb = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b
    return (cb >= 77.0) & (cb <= 127.0) & (cr >= 133.0) & (cr <= 173.0)


def evaluate(pred01: np.ndarray, target01: np.ndarray, mask=None) -> dict:
    """ΔE00 为主的验收指标（含中性色/肤色/高光暗部子集）。"""
    pred = np.asarray(pred01, dtype=np.float64).reshape(-1, 3)
    target = np.asarray(target01, dtype=np.float64).reshape(-1, 3)
    if mask is not None:
        pred, target = pred[mask], target[mask]
    a8, b8 = to8(pred), to8(target)
    d76 = delta_e76(a8, b8)
    lab_pred, lab_target = srgb_to_lab(a8), srgb_to_lab(b8)
    d00 = delta_e00_from_lab(lab_pred, lab_target)
    out = dict(
        pixels=int(len(d76)),
        mae8=float(np.abs(a8 - b8).mean()) if len(d76) else 0.0,
        rmse=float(np.sqrt(np.mean((pred - target) ** 2))) if len(d76) else 0.0,
        de76_mean=float(d76.mean()) if len(d76) else 0.0,
        de76_p95=float(np.percentile(d76, 95)) if len(d76) else 0.0,
        de00_mean=float(d00.mean()) if len(d00) else 0.0,
        de00_p95=float(np.percentile(d00, 95)) if len(d00) else 0.0,
        de00_max=float(d00.max()) if len(d00) else 0.0,
        neutral_dark=_subset(d00, neutral_dark_mask(b8)),
        skin=_subset(d00, skin_mask(b8)),
    )
    hi = (pred >= 0.995).any(axis=1).mean() if len(pred) else 0.0
    tgt_hi = (target >= 0.995).any(axis=1).mean() if len(target) else 0.0
    out["highlight"] = _subset(d00, (b8 >= 250).any(axis=1))
    out["highlight_clip"] = {"pred": float(hi), "target": float(tgt_hi)}
    return out


def qualify(candidate: dict, baseline: dict, tol: float = 1e-4) -> dict:
    checks = {}
    for key in ("de00_mean", "de00_p95", "de00_max", "rmse"):
        a, b = candidate.get(key), baseline.get(key)
        if a is None or b is None:
            continue
        checks[key] = dict(candidate=float(a), baseline=float(b),
                           passed=bool(float(a) <= float(b) + tol))
    checks["passed"] = all(v["passed"] for v in checks.values()) if checks else False
    return checks


# ---------------------------------------------------------------- 405 网格

def _validate_grid_model(grid_model: str) -> str:
    if grid_model not in ("nonlinear", "linear"):
        raise ValueError(f"unsupported grid_model {grid_model!r}")
    return grid_model


def compress_ycc(ycc: np.ndarray) -> np.ndarray:
    out = np.asarray(ycc, dtype=np.float64).copy()
    chroma = out[:, 1:]
    out[:, 1:] = np.sign(chroma) * np.log1p(
        COMP_K / COMP_A * np.abs(chroma)) / COMP_K
    return out


def expand_ycc(z: np.ndarray) -> np.ndarray:
    out = np.asarray(z, dtype=np.float64).copy()
    chroma = out[:, 1:]
    out[:, 1:] = np.sign(chroma) * COMP_A / COMP_K * np.expm1(
        COMP_K * np.abs(chroma))
    return out


def build_trilinear_matrix(ycc: np.ndarray):
    from scipy.sparse import csr_matrix

    n = ycc.shape[0]
    u = np.clip(ycc[:, 0], 0.0, 1.0) * 4.0
    v = np.clip(ycc[:, 1] + 0.5, 0.0, 1.0) * 8.0
    w = np.clip(ycc[:, 2] + 0.5, 0.0, 1.0) * 8.0
    i0 = np.minimum(np.floor(u).astype(int), 3)
    j0 = np.minimum(np.floor(v).astype(int), 7)
    k0 = np.minimum(np.floor(w).astype(int), 7)
    du, dv, dw = u - i0, v - j0, w - k0
    rows = np.repeat(np.arange(n), 8)
    cols = np.empty((n, 8), dtype=int)
    vals = np.empty((n, 8), dtype=np.float64)
    idx = 0
    for a, wa in ((0, 1.0 - du), (1, du)):
        for b, wb in ((0, 1.0 - dv), (1, dv)):
            for c, wc in ((0, 1.0 - dw), (1, dw)):
                cols[:, idx] = (i0 + a) * 81 + (j0 + b) * 9 + (k0 + c)
                vals[:, idx] = wa * wb * wc
                idx += 1
    return csr_matrix((vals.ravel(), (rows, cols.ravel())), shape=(n, 405))


def build_grid_design(z: np.ndarray, grid_model: str = DEFAULT_GRID_MODEL):
    _validate_grid_model(grid_model)
    if grid_model == "nonlinear":
        coords = np.asarray(z, dtype=np.float64).copy()
        coords[:, 1:] *= COMP_SCALE
    else:
        coords = np.asarray(z, dtype=np.float64)
    return build_trilinear_matrix(coords)


def build_laplacian_405():
    from scipy.sparse import csr_matrix

    r_list, c_list, v_list = [], [], []
    row = 0
    for i in range(5):
        for j in range(9):
            for k in range(9):
                p = i * 81 + j * 9 + k
                for di, dj, dk in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
                    ni, nj, nk = i + di, j + dj, k + dk
                    if ni < 5 and nj < 9 and nk < 9:
                        q = ni * 81 + nj * 9 + nk
                        r_list.extend([row, row])
                        c_list.extend([p, q])
                        v_list.extend([1.0, -1.0])
                        row += 1
    return csr_matrix((v_list, (r_list, c_list)), shape=(row, 405))


def _apply_from_design(z: np.ndarray, design, grid: np.ndarray,
                       grid_model: str) -> np.ndarray:
    shifted = z + (design @ np.asarray(grid, dtype=np.float64)) / 256.0
    out_ycc = expand_ycc(shifted) if grid_model == "nonlinear" else shifted
    return np.clip(out_ycc @ M_YCC2RGB.T, 0.0, 1.0)


def apply_grid(rgb: np.ndarray, grid_405x3: np.ndarray,
               grid_model: str = DEFAULT_GRID_MODEL) -> np.ndarray:
    _validate_grid_model(grid_model)
    ycc = np.asarray(rgb, dtype=np.float64) @ M_RGB2YCC.T
    z = compress_ycc(ycc) if grid_model == "nonlinear" else ycc
    design = build_grid_design(z, grid_model=grid_model)
    return _apply_from_design(z, design, grid_405x3, grid_model)


def pack_grid(grid) -> list[int]:
    """405×3 逻辑网格（Y/Cb/Cr 残差）→ 相机条目 405 个打包字（含物理置换）。"""
    arr = np.asarray(grid, dtype=np.int64)
    if arr.shape != (405, 3):
        raise ValueError(f"grid shape {arr.shape} != (405, 3)")
    if int(arr.min()) < -64 or int(arr.max()) > 63:
        raise ValueError("grid 残差超出 signed-7 范围")
    vals = ((arr[:, 0] & 0x7F) << 16) | ((arr[:, 1] & 0x7F) << 8) | (arr[:, 2] & 0x7F)
    words = np.zeros(405, dtype=np.int64)
    words[np.asarray(GRID_PERMUTATION, dtype=np.int64)] = vals
    return [int(w) for w in words]


def unpack_grid(words) -> np.ndarray:
    w = np.asarray(words, dtype=np.int64)
    if w.shape != (405,):
        raise ValueError("grid_1620 必须有 405 项")
    w = w[np.asarray(GRID_PERMUTATION, dtype=np.int64)]
    vals = np.stack(((w >> 16) & 0x7F, (w >> 8) & 0x7F, w & 0x7F), axis=1)
    return np.where(vals & 0x40, vals - 0x80, vals)


def _de00(a8: np.ndarray, b8: np.ndarray) -> np.ndarray:
    return delta_e00_from_lab(srgb_to_lab(a8), srgb_to_lab(b8))


def _tune_score(grid: np.ndarray, pre: np.ndarray, target: np.ndarray,
                tune: np.ndarray, grid_model: str) -> dict:
    a8 = to8(apply_grid(pre[tune], grid, grid_model))
    b8 = to8(target[tune])
    d00 = _de00(a8, b8)
    d76 = delta_e76(a8, b8)
    return dict(score=float(d00.mean() + 0.12 * np.percentile(d00, 95)),
                de00_mean=float(d00.mean()),
                de00_p95=float(np.percentile(d00, 95)),
                de76_mean=float(d76.mean()),
                de76_p95=float(np.percentile(d76, 95)))


def _round_continuous(pre: np.ndarray, target: np.ndarray, train: np.ndarray,
                      grid_model: str, sample_weight=None, limits=None,
                      neutral_anchor: float = 0.0) -> np.ndarray:
    a = np.asarray(pre, dtype=np.float64)[train]
    b = np.asarray(target, dtype=np.float64)[train]
    a_ycc = a @ M_RGB2YCC.T
    b_ycc = b @ M_RGB2YCC.T
    if grid_model == "nonlinear":
        z_a, z_b = compress_ycc(a_ycc), compress_ycc(b_ycc)
    else:
        z_a, z_b = a_ycc, b_ycc
    design = build_grid_design(z_a, grid_model=grid_model)
    delta = (z_b - z_a) * 256.0
    weights = balanced_weights(srgb_to_lab(to8(b))) ** 2
    if sample_weight is not None:
        weights = weights * np.asarray(sample_weight, dtype=np.float64)[train]
    ridge = np.full(405, 0.16)
    ridge[:81] = 0.32
    ridge[40] = 1.7
    if neutral_anchor:
        ridge[40::81] = float(neutral_anchor)
    lhs = (design.T @ design.multiply(weights[:, None])).toarray() + np.diag(ridge ** 2)
    rhs = design.T @ (delta * weights[:, None])
    continuous = np.linalg.solve(lhs, rhs)
    lim = _DEFAULT_LIMITS if limits is None else np.asarray(limits, int)
    return np.clip(np.rint(continuous), -lim, lim).astype(int)


def fit_grid(pre_rgb: np.ndarray, target_rgb: np.ndarray, train: np.ndarray,
             tune: np.ndarray, *, grid_model: str = DEFAULT_GRID_MODEL,
             lams=(0.12, 0.22, 0.34, 0.49), rounds: int = 3,
             limits=None, sample_weight=None, deadband: int = 0,
             neutral_anchor: float = 0.0, metric_fn=None) -> tuple[float, np.ndarray]:
    _validate_grid_model(grid_model)
    limits = _DEFAULT_LIMITS if limits is None else np.asarray(limits, int)
    a, b = np.asarray(pre_rgb, dtype=np.float64)[train], np.asarray(target_rgb, dtype=np.float64)[train]
    a_ycc = a @ M_RGB2YCC.T
    b_ycc = b @ M_RGB2YCC.T
    if grid_model == "nonlinear":
        z_a, z_b = compress_ycc(a_ycc), compress_ycc(b_ycc)
    else:
        z_a, z_b = a_ycc, b_ycc
    design = build_grid_design(z_a, grid_model=grid_model)
    smooth_gram = (build_laplacian_405().T @ build_laplacian_405()).toarray()
    delta = (z_b - z_a) * 256.0
    target_lab = srgb_to_lab(to8(b))
    base_weight = balanced_weights(target_lab)
    extra = (np.ones(len(a)) if sample_weight is None
             else np.asarray(sample_weight, dtype=np.float64)[train])
    ridge = np.full(405, 0.16)
    ridge[:81] = 0.32
    ridge[40] = 1.7
    if neutral_anchor:
        ridge[40::81] = float(neutral_anchor)

    pre_tune = np.asarray(pre_rgb, dtype=np.float64)[tune]
    if grid_model == "nonlinear":
        z_tune = compress_ycc(pre_tune @ M_RGB2YCC.T)
    else:
        z_tune = pre_tune @ M_RGB2YCC.T
    design_tune = build_grid_design(z_tune, grid_model=grid_model)
    target_tune = np.asarray(target_rgb, dtype=np.float64)[tune]

    metric = metric_fn or delta_e76
    best = None
    for lam in lams:
        robust = np.ones(len(a))
        for _ in range(int(rounds)):
            weights = (base_weight ** 2) * robust * extra
            lhs = (design.T @ design.multiply(weights[:, None])).toarray()
            lhs += (float(lam) ** 2) * smooth_gram + np.diag(ridge ** 2)
            rhs = design.T @ (delta * weights[:, None])
            grid = np.clip(np.rint(np.linalg.solve(lhs, rhs)), -limits, limits).astype(int)
            if deadband:
                grid = np.where(np.abs(grid) <= deadband, 0, grid)
            d = metric(to8(_apply_from_design(z_a, design, grid, grid_model)), to8(b))
            robust = np.minimum(1.0, 3.0 / np.maximum(d, 1e-6))
        d_tune = metric(to8(_apply_from_design(z_tune, design_tune, grid, grid_model)),
                        to8(target_tune))
        score = float(d_tune.mean() + 0.12 * np.percentile(d_tune, 95))
        if best is None or score < best[0]:
            best = (score, float(lam), grid)
    return best[1], best[2]


def fit_grid_checked(pre: np.ndarray, target: np.ndarray, train: np.ndarray,
                     tune: np.ndarray, *, grid_model: str = DEFAULT_GRID_MODEL,
                     lams=(0.12, 0.22, 0.34, 0.49), sample_weight=None,
                     limits=None, deadband: int = 0,
                     neutral_anchor: float = 0.0) -> dict:
    lam, grid = fit_grid(pre, target, train, tune, grid_model=grid_model, lams=lams,
                         sample_weight=sample_weight, limits=limits, deadband=deadband,
                         neutral_anchor=neutral_anchor, metric_fn=_de00)
    fit_score = _tune_score(grid, pre, target, tune, grid_model)
    rounded = _round_continuous(pre, target, train, grid_model, sample_weight, limits,
                                neutral_anchor=neutral_anchor)
    if deadband:
        rounded = np.where(np.abs(rounded) <= deadband, 0, rounded)
    round_score = _tune_score(rounded, pre, target, tune, grid_model)
    chosen = "regularized"
    if round_score["score"] < fit_score["score"] - 1e-4:
        grid, chosen = rounded, "continuous_round"
    tune_metrics = round_score if chosen != "regularized" else fit_score
    return dict(grid=grid, best_lam=float(lam), grid_model=grid_model,
                chosen=chosen, tune=tune_metrics,
                alternatives=dict(regularized=fit_score, continuous_round=round_score))
