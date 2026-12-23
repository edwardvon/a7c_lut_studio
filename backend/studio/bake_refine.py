"""烘焙细化：对手写前向（matrix → gamma96 → coef8 → 405 网格）做联合梯度优化。

网格拟合得到的整数解只是分步最优；在合法字段范围内继续微调
matrix / gamma96 / coef8 并交替重拟合网格，配合按 ΔE00 的自适应样本加权，
可把验证集 ΔE00 再压低约 10%~30%。
所有优化结果都会重新走 look_schema.validate_recipe，越界候选直接丢弃。
"""
from __future__ import annotations

import copy

import numpy as np

import look_schema as ls
import render as R

from . import fitmath as F

_AXIS = np.r_[0.0, R.GAMMA_AXIS]
_MRGB2YCC = R.M_RGB2YCC
_MYCC2RGB = R.M_YCC2RGB
_MLUMA = R.MODEL_LUMA
_COMP_A = R.COMP_A
_COMP_K = R.COMP_K
_COMP_SCALE = R.COMP_SCALE
_CR_COEF = np.array([1.402, -0.7141, 0.0])
_CB_COEF = np.array([0.0, -0.3441, 1.772])
_DI = np.array([0, 1, 0, 1, 0, 1, 0, 1])
_DJ = np.array([0, 0, 1, 1, 0, 0, 1, 1])
_DK = np.array([0, 0, 0, 0, 1, 1, 1, 1])
_C_LO = np.array([-256, -256, -256, -256, 0, 0, 0, 0], dtype=np.float64)
_C_HI = np.array([255, 255, 255, 255, 255, 255, 255, 255], dtype=np.float64)
_NEUTRAL_DEFAULTS = {
    "contrast": 0, "highlights": 0, "shadows": 0, "saturation": 0, "fade": 0, "strength10": 10,
}


def _forward_backward(x, m, g, c, v, target, weights):
    """与 render._render_base 等价的 float 前向，及加权 RGB MSE 反向传播。"""
    n = len(x)
    sw = np.asarray(weights, dtype=np.float64)
    # 1) matrix
    a = x @ m.T
    # 2) gamma96（对称符号扩展）
    ax = np.abs(a)
    idx = np.clip(np.searchsorted(_AXIS, ax, side="right") - 1, 0, len(_AXIS) - 2)
    span = _AXIS[idx + 1] - _AXIS[idx]
    w = np.clip((ax - _AXIS[idx]) / span, 0.0, 1.0)
    left = np.where(idx == 0, 0.0, g[np.maximum(idx - 1, 0)])
    right = g[np.minimum(idx, len(g) - 1)]
    val = (1.0 - w) * left + w * right
    b = np.sign(a) * val
    slope = np.where(ax >= _AXIS[-1], 0.0, (right - left) / span)
    # 3) chroma coef8
    shear = c[:4] / 256.0
    gains = c[4:] / 128.0
    lum = b @ _MLUMA
    rg = b[:, 0] - b[:, 1]
    bg = b[:, 2] - b[:, 1]
    neg_bg = bg < 0.0
    s_cr = np.where(neg_bg, shear[2], shear[0])
    cr0 = rg + s_cr * bg
    neg_rg = rg < 0.0
    s_cb = np.where(neg_rg, shear[3], shear[1])
    cb0 = bg + s_cb * rg
    neg_cr0 = cr0 < 0.0
    g_cr = np.where(neg_cr0, gains[3], gains[1])
    cr_raw = cr0 * g_cr
    neg_cb0 = cb0 < 0.0
    g_cb = np.where(neg_cb0, gains[2], gains[0])
    cb_raw = cb0 * g_cb
    cr_clip = np.clip(cr_raw, -0.5, 0.5)
    cb_clip = np.clip(cb_raw, -0.5, 0.5)
    c_raw = lum[:, None] + np.column_stack((
        1.402 * cr_clip,
        -0.7141 * cr_clip - 0.3441 * cb_clip,
        1.772 * cb_clip,
    ))
    cc = np.clip(c_raw, 0.0, 1.0)
    # 4) 405 网格（非线性压缩 YCC → 三线性残差 → 展开）
    ycc = cc @ _MRGB2YCC.T
    z = ycc.copy()
    der_comp = np.ones_like(ycc)
    for j in range(2):
        yj = ycc[:, 1 + j]
        der_comp[:, 1 + j] = 1.0 / (_COMP_A[j] + _COMP_K[j] * np.abs(yj))
        z[:, 1 + j] = np.sign(yj) * np.log1p(
            _COMP_K[j] / _COMP_A[j] * np.abs(yj)) / _COMP_K[j]
    coords = z.copy()
    coords[:, 1:] *= _COMP_SCALE
    u_raw = coords[:, 0]
    v_raw = coords[:, 1] + 0.5
    w_raw = coords[:, 2] + 0.5
    inside_u = (u_raw > 0) & (u_raw < 1)
    inside_v = (v_raw > 0) & (v_raw < 1)
    inside_w = (w_raw > 0) & (w_raw < 1)
    u = np.clip(u_raw, 0, 1) * 4.0
    vv = np.clip(v_raw, 0, 1) * 8.0
    ww = np.clip(w_raw, 0, 1) * 8.0
    i0 = np.minimum(np.floor(u).astype(np.int64), 3)
    j0 = np.minimum(np.floor(vv).astype(np.int64), 7)
    k0 = np.minimum(np.floor(ww).astype(np.int64), 7)
    du = u - i0
    dv = vv - j0
    dw = ww - k0
    nodes = (i0[:, None] + _DI) * 81 + (j0[:, None] + _DJ) * 9 + (k0[:, None] + _DK)
    wu = np.where(_DI[None, :] == 1, du[:, None], 1.0 - du[:, None])
    wv = np.where(_DJ[None, :] == 1, dv[:, None], 1.0 - dv[:, None])
    wkw = np.where(_DK[None, :] == 1, dw[:, None], 1.0 - dw[:, None])
    grid_w = wu * wv * wkw
    vf = v.reshape(405, 3)
    vals = vf[nodes]
    delta = np.einsum("nc,ncd->nd", grid_w, vals)
    shifted = z + delta / 256.0
    expd = shifted.copy()
    for j in range(2):
        sj = shifted[:, 1 + j]
        expd[:, 1 + j] = np.sign(sj) * _COMP_A[j] / _COMP_K[j] * np.expm1(
            _COMP_K[j] * np.abs(sj))
    out_raw = expd @ _MYCC2RGB.T
    out = np.clip(out_raw, 0.0, 1.0)
    diff = out - target
    loss = float(np.sum(sw * np.sum(diff * diff, axis=1)) / max(np.sum(sw), 1e-9))
    # ---- 反向 ----
    gout = (2.0 * sw[:, None] * diff) / max(np.sum(sw), 1e-9)
    gout = gout * ((out_raw > 0.0) & (out_raw < 1.0))
    g_exp = gout @ _MYCC2RGB
    exp_der = np.ones_like(shifted)
    for j in range(2):
        sj = shifted[:, 1 + j]
        exp_der[:, 1 + j] = _COMP_A[j] * np.exp(_COMP_K[j] * np.abs(sj))
    g_shifted = g_exp * exp_der
    g_v = np.zeros((405, 3), dtype=np.float64)
    g_delta = g_shifted / 256.0
    for ch in range(8):
        np.add.at(g_v, nodes[:, ch], g_delta * grid_w[:, ch, None])
    sign_di = np.where(_DI == 1, 1.0, -1.0)[None, :]
    sign_dj = np.where(_DJ == 1, 1.0, -1.0)[None, :]
    sign_dk = np.where(_DK == 1, 1.0, -1.0)[None, :]
    dw_du = sign_di * wv * wkw
    dw_dv = wu * sign_dj * wkw
    dw_dw = wu * wv * sign_dk
    dd_du = np.einsum("nc,ncd->nd", dw_du, vals)
    dd_dv = np.einsum("nc,ncd->nd", dw_dv, vals)
    dd_dw = np.einsum("nc,ncd->nd", dw_dw, vals)
    jac = np.empty((n, 3, 3), dtype=np.float64)
    jac[:, :, 0] = dd_du * (4.0 * inside_u[:, None])
    jac[:, :, 1] = dd_dv * (8.0 * _COMP_SCALE[0] * inside_v[:, None])
    jac[:, :, 2] = dd_dw * (8.0 * _COMP_SCALE[1] * inside_w[:, None])
    g_z = g_shifted + np.einsum("ni,nij->nj", g_shifted / 256.0, jac)
    g_ycc = np.empty_like(g_z)
    g_ycc[:, 0] = g_z[:, 0]
    g_ycc[:, 1:] = g_z[:, 1:] * der_comp[:, 1:]
    g_c = g_ycc @ _MRGB2YCC
    g_c = g_c * ((c_raw > 0.0) & (c_raw < 1.0))
    d_cr_out = g_c @ _CR_COEF
    d_cb_out = g_c @ _CB_COEF
    mask_cr = (cr_raw > -0.5) & (cr_raw < 0.5)
    mask_cb = (cb_raw > -0.5) & (cb_raw < 0.5)
    d_cr_raw = d_cr_out * mask_cr
    d_cb_raw = d_cb_out * mask_cb
    d_cr0 = d_cr_raw * g_cr
    d_cb0 = d_cb_raw * g_cb
    d_c = np.zeros(8, dtype=np.float64)
    dg_cr = d_cr_raw * cr0
    dg_cb = d_cb_raw * cb0
    d_c[5] += np.sum(dg_cr[~neg_cr0]) / 128.0
    d_c[7] += np.sum(dg_cr[neg_cr0]) / 128.0
    d_c[4] += np.sum(dg_cb[~neg_cb0]) / 128.0
    d_c[6] += np.sum(dg_cb[neg_cb0]) / 128.0
    ds_cr = d_cr0 * bg
    ds_cb = d_cb0 * rg
    d_c[0] += np.sum(ds_cr[~neg_bg]) / 256.0
    d_c[2] += np.sum(ds_cr[neg_bg]) / 256.0
    d_c[1] += np.sum(ds_cb[~neg_rg]) / 256.0
    d_c[3] += np.sum(ds_cb[neg_rg]) / 256.0
    d_lum = np.sum(g_c, axis=1)
    d_rg = d_cr0 + d_cb0 * s_cb
    d_bg = d_cr0 * s_cr + d_cb0
    g_b = np.empty_like(b)
    g_b[:, 0] = d_lum * _MLUMA[0] + d_rg
    g_b[:, 1] = d_lum * _MLUMA[1] - d_rg - d_bg
    g_b[:, 2] = d_lum * _MLUMA[2] + d_bg
    g_val = g_b * np.sign(a)
    g_a = g_b * slope
    g_g = np.zeros_like(g)
    ln = len(g)
    flat_idx = idx.ravel()
    flat_w = w.ravel()
    flat_g = g_val.ravel()
    m0 = flat_idx == 0
    np.add.at(g_g, 0, np.sum(flat_g[m0] * flat_w[m0]))
    m1 = ~m0
    right_idx = np.minimum(flat_idx, ln - 1)
    left_idx = np.maximum(flat_idx - 1, 0)
    np.add.at(g_g, right_idx[m1], flat_g[m1] * flat_w[m1])
    np.add.at(g_g, left_idx[m1], flat_g[m1] * (1.0 - flat_w[m1]))
    g_m = g_a.T @ x
    return loss, dict(M=g_m, G=g_g, C=d_c, V=g_v)


def _rot_t() -> list[int]:
    return [int(v) for v in ls._rot_model(list(ls.REFERENCE_T))]


def _build_recipe(candidate: dict, m, g, c, v) -> dict | None:
    rot_t = _rot_t()
    recipe = copy.deepcopy(candidate)
    recipe["matrix"] = [int(x) for x in np.clip(np.rint(m.reshape(-1) * 1024.0), -4096, 4096)]
    gamma = np.clip(np.rint(np.maximum.accumulate(np.clip(g, 0.0, 1.0)) * 1023.0), 0, 1023)
    recipe["gamma96"] = [int(x) for x in gamma.astype(np.int64)]
    cint = np.clip(np.rint(c), _C_LO, _C_HI).astype(np.int64)
    recipe["coef24"] = [int(x) - int(t) for x, t in zip(cint, rot_t)] + list(candidate["coef24"][8:])
    recipe["grid_enabled"] = True
    recipe["grid_1620"] = F.pack_grid(np.clip(np.rint(v), -63, 63).astype(np.int64))
    try:
        return ls.validate_recipe(recipe)
    except Exception:
        return None


def refine_candidate(candidate: dict, target: np.ndarray, samples: dict, meta: dict,
                     outer: int = 8, iters: int = 40, train_n: int = 3200) -> dict | None:
    """对已拟合的候选 recipe 做交替联合细化，返回验证集分数更优的新 recipe。

    每次外循环后用当前 ΔE00 对训练样本做轻度自适应加权，让优化更关注尾部/难色样本；
    网格拟合与基座参数交替更新，最终按验证集 ΔE00（mean + 0.12·P95）保留最优解。
    """
    from . import look_bake as LB
    from . import look_edit as LE

    defaults = candidate.get("defaults") or {}
    if any(int(defaults.get(k, _NEUTRAL_DEFAULTS[k])) != _NEUTRAL_DEFAULTS[k]
           for k in _NEUTRAL_DEFAULTS):
        return None
    xs = samples["x"]
    tr = samples["train"][:train_n]
    if len(tr) < 200:
        return None
    x = xs[tr]
    t = target[tr]
    base_sw = F.balanced_weights(F.srgb_to_lab(LB._to8(t)))
    sw = base_sw.copy()
    m = np.asarray(candidate["matrix"], dtype=np.float64).reshape(3, 3) / 1024.0
    g = np.asarray(candidate["gamma96"], dtype=np.float64) / 1023.0
    c = np.asarray(LE.model_coef8_from_recipe(candidate), dtype=np.float64)
    limits = np.full((405, 3), 63, dtype=int)
    lams = (0.002, 0.01)
    try:
        prefix, _ = LB._forward_prefix(candidate, xs)
        gres = F.fit_grid_checked(
            prefix, target, samples["train"], samples["tune"],
            grid_model="nonlinear", lams=lams, limits=limits,
            deadband=0, neutral_anchor=0,
        )
    except Exception:
        return None
    v = np.asarray(gres["grid"], dtype=np.float64)
    recipe = _build_recipe(candidate, m, g, c, v)
    if recipe is None:
        return None
    metrics = LB._score_on_val(recipe, samples, target)
    best = (metrics["score"], recipe, metrics, 0, (m.copy(), g.copy(), c.copy()))
    lrs = {"M": 0.008, "G": 0.008, "C": 0.005, "V": 0.014}
    for o in range(outer):
        params = {"M": m, "G": g, "C": c / 128.0, "V": v / 64.0}
        mm = {k: np.zeros_like(arr) for k, arr in params.items()}
        vv = {k: np.zeros_like(arr) for k, arr in params.items()}
        decay = 1.0 - 0.45 * o / max(outer, 1)
        for it in range(1, iters + 1):
            loss, grads = _forward_backward(
                x, params["M"], params["G"], params["C"] * 128.0,
                params["V"] * 64.0, t, sw)
            gm = {
                "M": grads["M"], "G": grads["G"],
                "C": grads["C"] / 128.0, "V": grads["V"] / 64.0,
            }
            for k in params:
                mm[k] = 0.9 * mm[k] + 0.1 * gm[k]
                vv[k] = 0.999 * vv[k] + 0.001 * gm[k] ** 2
                mh = mm[k] / (1.0 - 0.9 ** it)
                vh = vv[k] / (1.0 - 0.999 ** it)
                params[k] -= decay * lrs[k] * mh / (np.sqrt(vh) + 1e-8)
            params["G"] = np.maximum.accumulate(np.clip(params["G"], 0.0, 1.0))
            params["G"][0] = 0.0
            params["V"] = np.clip(params["V"], -1.0, 63.0 / 64.0)
            params["C"] = np.clip(params["C"], _C_LO / 128.0, _C_HI / 128.0)
        m, g, c = params["M"], params["G"], params["C"] * 128.0
        c = np.clip(c, _C_LO, _C_HI)
        r0 = _build_recipe(candidate, m, g, c, v)
        if r0 is None:
            break
        try:
            prefix, _ = LB._forward_prefix(r0, xs)
            # 外循环中间轮用快速单正则网格拟合；最终对最优基座再做完整双正则+连续取整拟合
            _lam, gfast = F.fit_grid(
                prefix, target, samples["train"], samples["tune"],
                grid_model="nonlinear", lams=(0.004,), rounds=2, limits=limits,
                deadband=0, neutral_anchor=0, metric_fn=F._de00,
            )
            v = np.asarray(gfast, dtype=np.float64)
        except Exception:
            break
        recipe = _build_recipe(candidate, m, g, c, v)
        if recipe is None:
            break
        metrics = LB._score_on_val(recipe, samples, target)
        if metrics["score"] < best[0]:
            best = (metrics["score"], recipe, metrics, o + 1, (m.copy(), g.copy(), c.copy()))
        # 以当前训练集 ΔE00 轻度强调高误差颜色（尾部/记忆色），为下一轮联合细化加权
        try:
            pred = LB._forward_recipe(recipe, x)
            d00 = F.delta_e00_from_lab(
                F.srgb_to_lab(LB._to8(pred)), F.srgb_to_lab(LB._to8(t)))
            focus = 0.75 + 0.55 * np.clip(d00 / 3.0, 0.0, 2.0)
            sw = base_sw * focus
            sw = sw / max(float(np.sqrt(np.mean(sw ** 2))), 1e-9)
        except Exception:
            sw = base_sw
    # 对最优基座做一次完整网格拟合（双 lam + continuous round），通常可再降一点误差
    bm, bg, bc = best[4]
    try:
        rb = _build_recipe(candidate, bm, bg, bc, v)
        if rb is not None:
            prefix, _ = LB._forward_prefix(rb, xs)
            gres = F.fit_grid_checked(
                prefix, target, samples["train"], samples["tune"],
                grid_model="nonlinear", lams=lams, limits=limits,
                deadband=0, neutral_anchor=0,
            )
            final_recipe = _build_recipe(candidate, bm, bg, bc, np.asarray(gres["grid"], dtype=np.float64))
            if final_recipe is not None:
                final_metrics = LB._score_on_val(final_recipe, samples, target)
                if final_metrics["score"] < best[0]:
                    best = (final_metrics["score"], final_recipe, final_metrics, best[3], best[4])
    except Exception:
        pass
    return {
        "recipe": best[1],
        "metrics": best[2],
        "outer": best[3],
        "loss": loss if "loss" in locals() else 0.0,
    }
