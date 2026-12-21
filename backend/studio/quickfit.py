"""快速拟合：直接从 .cube 与基础风格包生成 v2 条目（秒级，numpy only）。

思路来自社区 a7c_pack_lut_bundle.py 的 4 级启发式，并按本项目前向模型校正：
  1. 96 点噪声曲线：沿基础风格包 Standard 中性轴取样 cube，得到单调 gamma96；
  2. 3×3 矩阵：由 cube 显示域格点经 gamma96 反函数求目标线性值，再对相机线性输入做最小二乘；
  3. coef8 固定中性，颜色差异交给网格；
  4. 405 网格：在真实非线性压扩 YCC 空间对合成显示域样本做残差回归（含平滑/IRLS）。

只支持显示域 3D .cube；不读取训练帧、不依赖 scipy/rawpy。预调会烘焙进目标。
"""
from __future__ import annotations

import numpy as np

from . import fitmath as F
from .dcp_render import PROPHOTO_TO_SRGB, SRGB_TO_PROPHOTO, srgb_decode, srgb_encode
from .pre_adjust import apply_pre_adjust
from .preview import apply_cube_chunked, load_cube_table

PROPHOTO_GAMMA = 1.8
NEUTRAL_COEF = F.IDENTITY_COEF.copy()
GRID_LIMIT = 63


def _step(base_pack: dict, target_cube, adj: dict | None):
    """在显示域 s 上依次应用 cube 与预调。"""
    out = target_cube(s)
    if adj:
        out = apply_pre_adjust(out, adj)
    return np.clip(out, 0.0, 1.0)


def _inv_gamma_curve(gamma_norm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """gamma96 (0..1) 的逆插值表（允许重复输出值，单调去重）。"""
    ys = np.maximum.accumulate(np.asarray(gamma_norm, dtype=np.float64))
    xs = np.r_[0.0, F.GAMMA_AXIS]
    ys = np.r_[0.0, ys]
    # interp 要求 x 单调递增：按 y 去重取首次出现位置
    uniq_y, idx = np.unique(ys, return_index=True)
    uniq_x = xs[idx]
    return uniq_y, uniq_x


def _invert_base(s: np.ndarray, matrix_q10, gamma96) -> np.ndarray:
    """近似求 camera-linear 输入，使 Standard 渲染出来接近显示域 s。"""
    y = np.asarray(gamma96, dtype=np.float64) / 1023.0
    ys = np.r_[0.0, y]
    xs = np.r_[0.0, F.GAMMA_AXIS]
    # 去重保证 interp 合法
    uy, idx = np.unique(ys, return_index=True)
    ux = xs[idx]
    post = np.interp(np.clip(s, 0.0, 1.0), uy, ux)
    inv_mat = np.linalg.inv(np.asarray(matrix_q10, dtype=np.float64).reshape(3, 3) / 1024.0)
    lin = post @ inv_mat.T
    return np.clip(lin, 0.0, 1.0)


def _parse_cube(path, input_domain: str):
    size, dmin, dmax, table = load_cube_table(path)

    def apply(rgb01: np.ndarray) -> np.ndarray:
        rgb = np.clip(np.asarray(rgb01, dtype=np.float64), 0.0, 1.0)
        if input_domain == "linear":
            out = apply_cube_chunked(srgb_decode(rgb), size, dmin, dmax, table)
            return srgb_encode(out)
        if input_domain == "prophoto":
            lin = srgb_decode(rgb) @ SRGB_TO_PROPHOTO.T
            coded = np.clip(lin, 0.0, 1.0) ** (1.0 / PROPHOTO_GAMMA)
            out = apply_cube_chunked(coded, size, dmin, dmax, table)
            back = np.clip(out, 0.0, None) ** PROPHOTO_GAMMA
            return srgb_encode(np.clip(back @ PROPHOTO_TO_SRGB.T, 0.0, 1.0))
        return apply_cube_chunked(rgb, size, dmin, dmax, table)

    return apply


def _dense_design(z: np.ndarray) -> np.ndarray:
    """5×9×9 三线性设计矩阵（numpy 稠密实现，不依赖 scipy）。"""
    coords = np.asarray(z, dtype=np.float64).copy()
    coords[:, 1:] *= F.COMP_SCALE
    n = coords.shape[0]
    u = np.clip(coords[:, 0], 0.0, 1.0) * 4.0
    v = np.clip(coords[:, 1] + 0.5, 0.0, 1.0) * 8.0
    w = np.clip(coords[:, 2] + 0.5, 0.0, 1.0) * 8.0
    i0 = np.minimum(np.floor(u).astype(int), 3)
    j0 = np.minimum(np.floor(v).astype(int), 7)
    k0 = np.minimum(np.floor(w).astype(int), 7)
    du, dv, dw = u - i0, v - j0, w - k0
    design = np.zeros((n, 405), dtype=np.float64)
    rows = np.arange(n)
    idx = 0
    for a, wa in ((0, 1.0 - du), (1, du)):
        for b, wb in ((0, 1.0 - dv), (1, dv)):
            for c, wc in ((0, 1.0 - dw), (1, dw)):
                cols = (i0 + a) * 81 + (j0 + b) * 9 + (k0 + c)
                design[rows, cols] += wa * wb * wc
                idx += 1
    return design


def _dense_smooth() -> np.ndarray:
    """405 网格一阶三维邻接差分矩阵的 Gram（L^T L）。"""
    edges = []
    for i in range(5):
        for j in range(9):
            for k in range(9):
                p = i * 81 + j * 9 + k
                for di, dj, dk in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
                    ni, nj, nk = i + di, j + dj, k + dk
                    if ni < 5 and nj < 9 and nk < 9:
                        edges.append((p, ni * 81 + nj * 9 + nk))
    lap = np.zeros((len(edges), 405), dtype=np.float64)
    for r, (p, q) in enumerate(edges):
        lap[r, p] = 1.0
        lap[r, q] = -1.0
    return lap.T @ lap


def _apply_design(z: np.ndarray, design: np.ndarray, grid: np.ndarray) -> np.ndarray:
    shifted = z + (design @ np.asarray(grid, dtype=np.float64)) / 256.0
    out_ycc = F.expand_ycc(shifted)
    return np.clip(out_ycc @ F.M_YCC2RGB.T, 0.0, 1.0)


def _fit_matrix(lin_pts: np.ndarray, target_lin: np.ndarray) -> list[int]:
    """最小二乘求 3×3 矩阵（行最小二乘 + 轻微 ridge），返回 q10 整数。"""
    x = np.asarray(lin_pts, dtype=np.float64)
    t = np.asarray(target_lin, dtype=np.float64)
    xtx = x.T @ x + 1e-3 * np.eye(3)
    matrix = []
    for ch in range(3):
        xty = x.T @ t[:, ch]
        row = np.linalg.solve(xtx, xty)
        matrix.extend(int(np.clip(round(float(v) * 1024.0), -4096, 4096)) for v in row)
    return matrix


def fit_cube(cube_path, base_pack: dict, input_domain: str = "display",
             pre_adjust: dict | None = None) -> dict:
    """从显示域 cube 快速生成参数（matrix / gamma96 / coef8 / grid_1620）。"""
    apply_cube = _parse_cube(cube_path, input_domain)
    base_matrix = [int(v) for v in base_pack["matrix_q10"]]
    base_gamma = [int(v) for v in base_pack["gamma96"]]

    def target(s: np.ndarray) -> np.ndarray:
        out = apply_cube(s)
        if pre_adjust:
            out = apply_pre_adjust(out, pre_adjust)
        return np.clip(out, 0.0, 1.0)

    # 1) 96 点 gamma：沿基础 Standard 中性轴取样目标亮度
    axis = np.asarray(F.GAMMA_AXIS, dtype=np.float64)
    lin_neutral = np.repeat(axis[:, None], 3, axis=1)
    disp_neutral = F.stage2(lin_neutral, base_matrix, base_gamma)
    tgt_neutral = target(disp_neutral)
    luma = tgt_neutral @ np.array([0.2126, 0.7152, 0.0722])
    gamma96 = []
    prev = 0
    for v in luma:
        g = int(np.clip(round(float(v) * 1023.0), prev, 1023))
        gamma96.append(g)
        prev = g
    gamma_norm = np.asarray(gamma96, dtype=np.float64) / 1023.0

    # 2) 3×3 矩阵：对显示域内部格点，用 gamma 逆函数求目标线性值后拟合
    pts1d = np.array([0.15, 0.38, 0.62, 0.85], dtype=np.float64)
    grid = np.stack(np.meshgrid(pts1d, pts1d, pts1d, indexing="ij"), axis=-1).reshape(-1, 3)
    lin_pts = _invert_base(grid, base_matrix, base_gamma)
    cube_out = target(grid)
    inv_y, inv_x = _inv_gamma_curve(gamma_norm)
    target_lin = np.interp(cube_out, inv_y, inv_x)
    matrix = _fit_matrix(lin_pts, target_lin)

    # 3) 405 网格：在合成显示域样本上回归真实前向残差
    levels = np.array([0.0, 0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0], dtype=np.float64)
    disp_pts = np.stack(np.meshgrid(levels, levels, levels, indexing="ij"), axis=-1).reshape(-1, 3)
    lin_pts = _invert_base(disp_pts, base_matrix, base_gamma)
    actual_disp = F.stage2(lin_pts, base_matrix, base_gamma)
    tgt = target(actual_disp)
    pre = F.student_prefix(lin_pts, matrix, gamma96, NEUTRAL_COEF)

    a_ycc = pre @ F.M_RGB2YCC.T
    b_ycc = tgt @ F.M_RGB2YCC.T
    z_a = F.compress_ycc(a_ycc)
    z_b = F.compress_ycc(b_ycc)
    design = _dense_design(z_a)
    delta = (z_b - z_a) * 256.0
    smooth = _dense_smooth()
    weights0 = F.balanced_weights(F.srgb_to_lab(F.to8(tgt))) ** 2
    ridge = np.full(405, 0.16)
    ridge[:81] = 0.32
    ridge[40] = 1.7
    best = None
    for lam in (0.12, 0.22, 0.34):
        robust = np.ones(len(z_a))
        grid_vals = None
        for _ in range(3):
            w = weights0 * robust
            lhs = design.T @ (design * w[:, None]) + (lam ** 2) * smooth + np.diag(ridge ** 2)
            rhs = design.T @ (delta * w[:, None])
            grid_vals = np.clip(np.rint(np.linalg.solve(lhs, rhs)), -GRID_LIMIT, GRID_LIMIT).astype(int)
            post = _apply_design(z_a, design, grid_vals)
            d00 = F.delta_e00_from_lab(F.srgb_to_lab(F.to8(post)), F.srgb_to_lab(F.to8(tgt)))
            score = float(d00.mean() + 0.12 * np.percentile(d00, 95))
            robust = np.minimum(1.0, 3.0 / np.maximum(d00, 1e-6))
        if best is None or score < best[0]:
            best = (score, float(lam), grid_vals)
    score, lam, grid_vals = best
    post = _apply_design(z_a, design, grid_vals)
    d00 = F.delta_e00_from_lab(F.srgb_to_lab(F.to8(post)), F.srgb_to_lab(F.to8(tgt)))
    grid_words = F.pack_grid(grid_vals)
    has_grid = bool(np.any(grid_vals != 0))
    return {
        "matrix": matrix,
        "gamma96": [int(v) for v in gamma96],
        "coef8": [int(v) for v in NEUTRAL_COEF],
        "grid_enabled": has_grid,
        "grid_1620": grid_words if has_grid else [],
        "grid": grid_vals.tolist(),
        "fit": {
            "grid_lam": lam,
            "synthetic_de00_mean": float(d00.mean()),
            "synthetic_de00_p95": float(np.percentile(d00, 95)),
            "synthetic_points": int(len(disp_pts)),
        },
    }
