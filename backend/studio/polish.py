"""v17 同款联合 ΔE00 精修（matrix + gamma + coef8，网格冻结后再重拟合）。

从 new_training_v11/pipeline/jointfit.py 选择性蒸馏（纯 numpy/scipy）：
- 96 点 gamma 通过 18 个控制节点插值并强制单调；
- 矩阵带行和软约束（默认 900..1215 q10）+ 风格包先验；
- coef8 软先验默认 identity（与 v17 --coef-prior identity 一致）；
- soft_l1 f_scale=2.5、最大迭代 180、每轮 3000 训练像素。

输入 lin01 为 studio 相机线性归一化域（lin14/16383），target 为显示 sRGB 0..1。
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import least_squares

from . import fitmath as F

CONTROL_KNOTS = np.array([0, 3, 7, 11, 15, 20, 25, 31, 36, 42, 48, 55, 62, 68,
                          74, 81, 88, 95])
_SRGB_M = np.array([[0.4124564, 0.3575761, 0.1804375],
                    [0.2126729, 0.7151522, 0.0721750],
                    [0.0193339, 0.1191920, 0.9503041]])
_D65 = np.array([0.95047, 1.0, 1.08883])


def lab01(rgb01: np.ndarray) -> np.ndarray:
    """连续 CIEDE2000 用 Lab（不做 8-bit 量化）。"""
    c = np.clip(np.asarray(rgb01, np.float64), 0.0, 1.0)
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    xyz = c @ _SRGB_M.T / _D65
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack((116 * f[..., 1] - 16,
                     500 * (f[..., 0] - f[..., 1]),
                     200 * (f[..., 1] - f[..., 2])), -1)


def _delta_e00_parts(lab_a: np.ndarray, lab_b: np.ndarray):
    L1, a1, b1 = lab_a.T
    L2, a2, b2 = lab_b.T
    c1, c2 = np.hypot(a1, b1), np.hypot(a2, b2)
    cbar7 = (0.5 * (c1 + c2)) ** 7
    g = 0.5 * (1.0 - np.sqrt(cbar7 / (cbar7 + 25.0 ** 7)))
    a1p, a2p = (1.0 + g) * a1, (1.0 + g) * a2
    c1p, c2p = np.hypot(a1p, b1), np.hypot(a2p, b2)
    h1p = np.degrees(np.arctan2(b1, a1p)) % 360.0
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360.0
    d_l, d_c = L2 - L1, c2p - c1p
    d_h = h2p - h1p
    d_h = np.where(d_h > 180.0, d_h - 360.0, np.where(d_h < -180.0, d_h + 360.0, d_h))
    zero = (c1p * c2p) == 0.0
    d_h = np.where(zero, 0.0, d_h)
    d_big_h = 2.0 * np.sqrt(c1p * c2p) * np.sin(np.radians(d_h) / 2.0)
    lbar, cbarp = 0.5 * (L1 + L2), 0.5 * (c1p + c2p)
    hbar = h1p + h2p
    wrap = np.abs(h1p - h2p) > 180.0
    hbar = np.where(wrap, np.where(hbar < 360.0, (hbar + 360.0) / 2.0,
                                  (hbar - 360.0) / 2.0), hbar / 2.0)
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
    return d_l / s_l, d_c / s_c, d_big_h / s_h, r_t


def _delta_e00(lab_a: np.ndarray, lab_b: np.ndarray, comp_weight=None) -> np.ndarray:
    l_term, c_term, h_term, r_t = _delta_e00_parts(lab_a, lab_b)
    if comp_weight is None:
        return np.sqrt(l_term ** 2 + c_term ** 2 + h_term ** 2 + r_t * c_term * h_term)
    w_l, w_c, w_h = (float(v) for v in comp_weight)
    return np.sqrt(w_l * l_term ** 2 + w_c * c_term ** 2 + w_h * h_term ** 2
                   + r_t * np.sqrt(w_c * w_h) * c_term * h_term)


def coef_prior_ref(mode: str = "identity"):
    """v17 `--coef-prior`: identity = IDENTITY_COEF 的 shear/gain 归一化值。"""
    if mode == "none":
        return None
    if mode == "identity":
        ident = np.asarray(F.IDENTITY_COEF, np.float64)
        return ident[:4] / 256.0, ident[4:] / 128.0
    # gain1（fit_target 默认）：shear 0 / gain 1.0
    return None


def project_row_band(matrix_q10, band) -> np.ndarray:
    """按 q10 行和硬约束缩放矩阵（与 fit_target._project_row_band 一致）。"""
    m = np.asarray(matrix_q10, np.float64).reshape(3, 3)
    rs = m.sum(axis=1)
    target = np.clip(rs, float(band[0]), float(band[1]))
    m = m * (target / rs)[:, None]
    return np.rint(m).reshape(-1).astype(np.int64)


def polish_joint(lin01: np.ndarray, target: np.ndarray, train: np.ndarray,
                 matrix_q10, gamma96, coef8, grid, *,
                 grid_model: str = F.DEFAULT_GRID_MODEL, sample: int = 3000,
                 max_nfev: int = 180, seed: int = 0, sample_weight=None,
                 fit_matrix: bool = True, fit_coef: bool = True,
                 fit_gamma: bool = True, coef_bounds=None,
                 matrix_prior=None, row_band=(900.0, 1215.0),
                 coef_prior=None, coef_weight=(8.0, 5.0), f_scale: float = 2.5,
                 comp_weight=None, matrix_weight: float = 7.0):
    cam_all = np.asarray(lin01, np.float64)
    tgt_all = np.asarray(target, np.float64)
    train = np.asarray(train, np.int64)
    extra = None if sample_weight is None else np.asarray(sample_weight, np.float64)
    if len(train) > sample:
        rng = np.random.default_rng(seed)
        if extra is None:
            train = rng.choice(train, sample, replace=False)
        else:
            p = extra[train]
            train = rng.choice(train, sample, replace=False, p=p / p.sum())
    cam, tgt = cam_all[train], tgt_all[train]

    tgt_lab = lab01(tgt)
    weight = F.balanced_weights(F.srgb_to_lab(F.to8(tgt)))
    if extra is not None:
        weight = weight * extra[train]
    lum_mask = tgt @ np.array([0.299, 0.587, 0.114]) > 0.002
    weight = weight * lum_mask

    axis = F.GAMMA_AXIS
    axis_full = np.r_[0.0, axis]
    knots0 = np.asarray(gamma96, np.float64)[CONTROL_KNOTS] / 1023.0
    mat0 = np.asarray(matrix_q10, np.float64).reshape(3, 3) / 1024.0
    c = np.asarray(coef8, np.float64)
    n_mat = 9 if fit_matrix else 0
    n_coef = 8 if fit_coef else 0
    n_gamma = len(CONTROL_KNOTS) if fit_gamma else 0
    base = n_mat + n_coef
    init = np.r_[mat0.ravel() if fit_matrix else [],
                 c[:4] / 256.0 if fit_coef else [],
                 c[4:] / 128.0 if fit_coef else [],
                 np.clip(knots0, 1e-5, 0.99999) if fit_gamma else []]

    eye = np.eye(3)
    if coef_bounds is None:
        c_lo, c_hi = np.full(8, -256.0), np.full(8, 255.0)
    else:
        c_lo = np.asarray(coef_bounds[0], np.float64)
        c_hi = np.asarray(coef_bounds[1], np.float64)
    coef_lo = np.r_[c_lo[:4] / 256.0, c_lo[4:] / 128.0][:n_coef]
    coef_hi = np.r_[c_hi[:4] / 256.0, c_hi[4:] / 128.0][:n_coef]
    bound_lo = np.r_[np.full(n_mat, -1.35), coef_lo, np.zeros(n_gamma)]
    bound_hi = np.r_[np.full(n_mat, 2.35), coef_hi, np.ones(n_gamma)]
    init = np.clip(init, bound_lo, bound_hi)

    def unpack(x):
        mat = x[:9].reshape(3, 3) if fit_matrix else mat0
        if fit_coef:
            shear, gains = x[n_mat:n_mat + 4], x[n_mat + 4:n_mat + 8]
        else:
            shear, gains = c[:4] / 256.0, c[4:] / 128.0
        if fit_gamma:
            curve = np.interp(axis, axis[CONTROL_KNOTS],
                              np.maximum.accumulate(x[base:]))
        else:
            curve = np.interp(axis, axis[CONTROL_KNOTS], knots0)
        return mat, shear, gains, curve

    def forward(x):
        mat, shear, gains, curve = unpack(x)
        lin_f = cam @ mat.T
        rgb = np.sign(lin_f) * np.interp(np.abs(lin_f), axis_full, np.r_[0.0, curve])
        pred = F._chroma(rgb, np.r_[shear, gains], clip=False)
        return rgb, F.apply_grid(pred, grid, grid_model)

    def objective(x):
        mat, shear, gains, _ = unpack(x)
        rgb, pred = forward(x)
        color = _delta_e00(lab01(pred), tgt_lab, comp_weight) * weight
        stock = np.asarray(gamma96, np.float64)[CONTROL_KNOTS] / 1023.0
        prior = eye if matrix_prior is None else (
            np.asarray(matrix_prior, np.float64).reshape(3, 3) / 1024.0)
        if not fit_matrix:
            mat_soft = np.zeros(0)
        else:
            rs = mat.sum(axis=1)
            if row_band is None:
                band = np.array([9.0 * (rs.mean() - 1.0)])
            else:
                band = 40.0 * (np.minimum(rs - row_band[0] / 1024.0, 0.0)
                               + np.maximum(rs - row_band[1] / 1024.0, 0.0))
            mat_soft = np.r_[float(matrix_weight) * (mat - prior).ravel(), band]
        if coef_weight is None:
            coef_soft = np.zeros(0)
        else:
            shear_ref, gain_ref = ((np.zeros(4), np.ones(4)) if coef_prior is None
                                   else (np.asarray(coef_prior[0], np.float64),
                                         np.asarray(coef_prior[1], np.float64)))
            coef_soft = np.r_[float(coef_weight[0]) * (shear - shear_ref),
                              float(coef_weight[1]) * (gains - gain_ref)]
        if fit_gamma:
            knots = x[base:]
            slope = np.diff(knots) / np.maximum(np.diff(stock), 0.035)
            gamma_soft = np.r_[110.0 * np.minimum(np.diff(knots), 0.0),
                               2.5 * np.diff(slope),
                               5.0 * (knots[-3:] - np.array([0.98, 1.0, 1.0]))]
        else:
            gamma_soft = np.zeros(0)
        soft = np.r_[
            mat_soft, coef_soft, gamma_soft,
            750.0 * np.minimum(rgb @ F.MODEL_LUMA - 0.002, 0.0),
        ]
        return np.r_[color, soft]

    res = least_squares(objective, init, bounds=(bound_lo, bound_hi), loss="soft_l1",
                        f_scale=f_scale, max_nfev=max_nfev, ftol=1e-4)
    mat, shear, gains, curve = unpack(res.x)
    matrix_new = np.clip(np.rint(mat.ravel() * 1024.0), -4096, 4096).astype(np.int64)
    coef_new = np.r_[np.clip(np.rint(shear * 256.0), -256, 255),
                     np.clip(np.rint(gains * 128.0), 0, 255)].astype(np.int64)
    coef_new = np.clip(coef_new, np.rint(c_lo), np.rint(c_hi)).astype(np.int64)
    if fit_gamma:
        curve96 = np.interp(axis, axis[CONTROL_KNOTS], np.maximum.accumulate(res.x[base:]))
        gamma_new = np.maximum.accumulate(
            np.clip(np.rint(curve96 * 1023.0), 0, 1023).astype(np.int64))
    else:
        gamma_new = np.asarray(gamma96, np.int64).copy()

    def _diag_chain(mat_q10, gam96, coef_arr):
        mat_d = np.asarray(mat_q10, np.float64).reshape(3, 3) / 1024.0
        lin_f = cam @ mat_d.T
        cv = np.r_[0.0, np.asarray(gam96, np.float64) / 1023.0]
        rgb = np.sign(lin_f) * np.interp(np.abs(lin_f), axis_full, cv)
        cc = np.asarray(coef_arr, np.float64)
        pred = F._chroma(rgb, np.r_[cc[:4] / 256.0, cc[4:] / 128.0], clip=False)
        return F.apply_grid(pred, grid, grid_model)

    before = _delta_e00(lab01(_diag_chain(matrix_q10, gamma96, coef8)), tgt_lab)
    after = _delta_e00(lab01(_diag_chain(matrix_new, gamma_new, coef_new)), tgt_lab)
    info = dict(nfev=int(res.nfev), status=int(res.status), message=res.message,
                de00_before=float(before.mean()), de00_after=float(after.mean()),
                matrix_delta=int(np.abs(matrix_new - np.asarray(matrix_q10)).max()),
                gamma_max_abs=int(np.abs(gamma_new - np.asarray(gamma96)).max()))
    return matrix_new, coef_new, gamma_new, info
