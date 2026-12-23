"""已有 Look 微调的色彩烘焙模型。

思路：
- 目标 = 源 Look 机内默认渲染（浮点显示域）→ 预调节（完整专业面板）输出，避免预调前先量化成 8-bit；
- 以源 Look 的 matrix / gamma96 / coef8 / defaults 为基础候选，仅重拟合 405 网格残差；
  对强全局影调/曝光及最终高精度烘焙，额外评估「显示域 gamma96 映射」候选初始解，按验证集 ΔE00 择优；
- 网格拟合复用 fitmath 的感知加权 IRLS + 平滑正则（build design 与机内前向同一数学），
  并在合法字段范围内用 bake_refine 联合微调 matrix/gamma96/coef8 与网格（交替重拟合 + ΔE 自适应加权），
  样本来自扩展合成色立体（含高光/饱和色/记忆色）+ 内置 RAW 实际像素，按 train/tune/val 划分；纯 numpy 计算；
- 输出仍是标准 ZVLOOK01 v2 recipe，预览与导出一致。
"""
from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np

import render as R

from . import config as C
from . import fitmath as F
from . import pre_adjust as PA

_BAKE_CACHE_MAX = 16
_CACHE: "OrderedDict[str, tuple[dict, dict]]" = OrderedDict()
_CACHE_LOCK = threading.Lock()
_SAMPLE_LOCK = threading.Lock()
_SAMPLE_CACHE: dict | None = None
_NEUTRAL_DEFAULTS = {
    "contrast": 0, "highlights": 0, "shadows": 0, "saturation": 0, "fade": 0, "strength10": 10,
}
_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float64)
_GRID_SAMPLE_NAMES = ("iso100", "DSC07392", "DSC07417", "DSC07839", "DSC07871")


def _display_luma() -> np.ndarray:
    return _LUMA


def _make_synthetic(seed: int = 20261221) -> np.ndarray:
    # 覆盖暗部到高光（相机线性域 0..1，考虑白平衡增益可略超 1）与饱和色，
    # 避免 405 网格在高光/纯色区域缺样本而失准。
    levels = np.array([0.0, 0.015, 0.04, 0.08, 0.13, 0.20, 0.28, 0.38, 0.50, 0.65, 0.82, 1.0])
    cube = np.stack(np.meshgrid(levels, levels, levels, indexing="ij"), axis=-1).reshape(-1, 3)
    ramp = np.linspace(0.0, 1.15, 64)[:, None] * np.ones((1, 3))
    p = np.linspace(0.08, 1.0, 12)
    primaries = []
    for i in range(3):
        for j in range(3):
            if i == j:
                continue
            for v in p:
                vec = np.zeros((len(p), 3))
                vec[:, i] = v
                vec[:, j] = v * (0.28 if i < j else 0.55)
                primaries.append(vec)
    warm = np.column_stack([
        np.linspace(0.10, 0.95, 16),
        np.linspace(0.07, 0.72, 16),
        np.linspace(0.05, 0.55, 16),
    ])
    cool = np.column_stack([
        np.linspace(0.08, 0.55, 12),
        np.linspace(0.10, 0.68, 12),
        np.linspace(0.12, 0.85, 12),
    ])
    rng = np.random.default_rng(seed)
    rand = (rng.random((900, 3)) ** 1.25) * 0.95
    return np.vstack([
        cube, ramp, np.vstack(primaries), warm, cool, rand,
    ]).astype(np.float64)


def _sample_files(per_file: int = 600, extra_per_file: int = 200) -> list[tuple[Path, int]]:
    """内置 RAW 缓存 + 本地/自定义帧缓存（若存在）作为真实场景样本来源。"""
    entries: list[tuple[Path, int]] = []
    cache_dir = C.builtin_cache_dir()
    for name in _GRID_SAMPLE_NAMES:
        path = cache_dir / f"{name}_raw_linear.npz"
        if path.is_file():
            entries.append((path, per_file))
    extra_dir = C.studio_data_dir() / "frame_cache"
    if extra_dir.is_dir():
        for path in sorted(extra_dir.glob("*.npz"))[:8]:
            entries.append((path, extra_per_file))
    return entries


def _sample_signature(entries: list[tuple[Path, int]]) -> str:
    rows = []
    for path, per_file in entries:
        try:
            st = path.stat()
            rows.append((path.name, st.st_mtime_ns, st.st_size, per_file))
        except OSError:
            continue
    return hashlib.sha1(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()[:16]


def _load_iso_points(entries: list[tuple[Path, int]]) -> np.ndarray:
    pts = []
    for path, per_file in entries:
        try:
            arr = np.load(str(path))["arr"].reshape(-1, 3)
        except Exception:
            continue
        step = max(1, len(arr) // per_file)
        pts.append(np.asarray(arr[::step][:per_file], dtype=np.float64))
    if not pts:
        return np.zeros((0, 3), dtype=np.float64)
    return np.vstack(pts)


def _samples() -> dict:
    """样本集与 train/tune/val 划分（内置缓存 + 本地/自定义帧缓存，懒加载并随文件变化刷新）。"""
    global _SAMPLE_CACHE
    entries = _sample_files()
    sig = _sample_signature(entries)
    if _SAMPLE_CACHE is not None and _SAMPLE_CACHE.get("signature") == sig:
        return _SAMPLE_CACHE
    with _SAMPLE_LOCK:
        if _SAMPLE_CACHE is not None and _SAMPLE_CACHE.get("signature") == sig:
            return _SAMPLE_CACHE
        syn = _make_synthetic()
        iso = _load_iso_points(entries)
        xs = np.vstack([syn, iso]) if len(iso) else syn
        rng = np.random.default_rng(20261221)
        perm = rng.permutation(len(xs))
        n_train = int(len(xs) * 0.65)
        n_tune = int(len(xs) * 0.85)
        _SAMPLE_CACHE = {
            "signature": sig,
            "x": xs,
            "train": perm[:n_train],
            "tune": perm[n_train:n_tune],
            "val": perm[n_tune:],
        }
        return _SAMPLE_CACHE


def _visual_key(recipe: dict) -> str:
    clean = {
        k: recipe.get(k)
        for k in ("matrix", "coef24", "gamma96", "grid_enabled", "grid_1620", "defaults")
    }
    raw = json.dumps(clean, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _forward_prefix(recipe: dict, lin: np.ndarray):
    """与 render._render_base 一致的 matrix→gamma96→coef 阶段（含 defaults 混合），返回 pre-grid 颜色。"""
    defaults = recipe.get("defaults") or {}
    adjust = R._clamp_adjust(defaults)
    blend = (int(adjust["strength10"]) * 52429 + 256) >> 9
    mat = R._blend_matrix(recipe["matrix"], blend, int(adjust["saturation"]))
    model_coef8 = [int(base) + int(t) for base, t in
                   zip(recipe["coef24"][:8], _ROT_T())]
    coef = R._blend_coef(model_coef8, blend, int(adjust["saturation"]))
    gamma = R._compose_gamma10(recipe["gamma96"], blend, adjust)
    v = np.asarray(lin, dtype=np.float64) @ mat.T
    v = np.sign(v) * np.interp(np.abs(v), R._GAMMA_X, np.r_[0.0, gamma])
    v = R._apply_chroma(v, coef)
    return v, blend


def _ROT_T() -> list[int]:
    import look_schema as ls
    return [int(v) for v in ls._rot_model(list(ls.REFERENCE_T))]


def _forward_recipe(recipe: dict, lin: np.ndarray) -> np.ndarray:
    """float 机内前向（含默认混合与网格），输出裁剪到 [0,1]。"""
    prefix, blend = _forward_prefix(recipe, lin)
    if recipe.get("grid_enabled"):
        grid = R._unpack_grid(recipe.get("grid_1620") or [])
        grid = R._scale_grid(grid, blend)
        out = R._apply_grid(prefix, grid)
    else:
        out = prefix
    return np.clip(out, 0.0, 1.0)


def _to8(norm: np.ndarray) -> np.ndarray:
    return np.clip(np.asarray(norm) * 255.0 + 0.5, 0, 255).astype(np.uint8)


def _base_target(base_recipe: dict, xs: np.ndarray, adj: dict) -> np.ndarray:
    """源 Look 机内默认渲染（浮点显示域）→ 预调节。

    不先量化成 uint8，避免预调前先丢失暗部/高光精度；最终评估仍按 8-bit 输出计算 ΔE00。
    """
    out = np.clip(_forward_recipe(base_recipe, xs), 0.0, 1.0)
    return np.clip(PA.apply_pre_adjust(out, adj), 0.0, 1.0)


def _store_grid_for_blend(grid_eff: np.ndarray, blend: int) -> np.ndarray:
    """把按 render 全强度求得的有效网格反算成存储网格（考虑 _scale_grid 的强度缩放）。"""
    g_eff = np.asarray(grid_eff, dtype=np.int64)
    if blend == 1024:
        return g_eff
    # 逐元素在反算值附近搜索最接近的存储整数
    approx = np.rint(g_eff * 1024.0 / max(blend, 1)).astype(np.int64)
    out = np.empty_like(g_eff)
    for idx in np.ndindex(g_eff.shape):
        target = int(g_eff[idx])
        base = int(approx[idx])
        best = None
        for cand in (base - 1, base, base + 1):
            cand = max(-64, min(63, cand))
            mag = abs(cand)
            sc = (mag * int(blend) + 512) >> 10
            eff = -sc if cand < 0 else sc
            if best is None or abs(eff - target) < abs(best[0] - target):
                best = (eff, cand)
        out[idx] = best[1]
    return out


# ---------------------------------------------------------------- 候选初始解

def _hue_matrix(degrees: float) -> np.ndarray:
    rad = np.deg2rad(float(degrees))
    c, s = float(np.cos(rad)), float(np.sin(rad))
    return np.array([
        [0.213 + c * 0.787 - s * 0.213, 0.715 - c * 0.715 - s * 0.715, 0.072 - c * 0.072 + s * 0.928],
        [0.213 - c * 0.213 + s * 0.143, 0.715 + c * 0.285 + s * 0.140, 0.072 - c * 0.072 - s * 0.283],
        [0.213 - c * 0.213 - s * 0.787, 0.715 - c * 0.715 + s * 0.715, 0.072 + c * 0.928 + s * 0.072],
    ], dtype=np.float64)


def _display_gamma96(base_gamma: list[int], adj: dict) -> list[int]:
    y0 = np.asarray(base_gamma, dtype=np.float64) / 1023.0
    y = y0.copy()
    ev = float(adj.get("exposure", 0))
    if abs(ev) > 1e-9:
        y = PA._srgb_encode_ext(PA._srgb_decode(y) * float(2.0 ** ev))
    contrast = float(adj.get("contrast", 0)) / 100.0
    if abs(contrast) > 1e-9:
        y = (y - 0.5) * (1.0 + 0.75 * contrast) + 0.5
    highlights = float(adj.get("highlights", 0)) / 100.0
    shadows = float(adj.get("shadows", 0)) / 100.0
    whites = float(adj.get("whites", 0)) / 100.0
    blacks = float(adj.get("blacks", 0)) / 100.0
    if any(abs(v) > 1e-9 for v in (highlights, shadows, whites, blacks)):
        lc = np.clip(y, 0.0, 1.0)
        w_sh = (1.0 - PA._smoothstep(0.0, 0.55, lc)) ** 1.2
        w_hi = PA._smoothstep(0.45, 1.0, lc) ** 1.2
        w_bl = np.exp(-((lc / 0.20) ** 2))
        w_wh = np.exp(-(((1.0 - lc) / 0.20) ** 2))
        y = (y + 0.28 * (shadows * w_sh + highlights * w_hi)
             + 0.16 * (blacks * w_bl + whites * w_wh))
    fade = float(adj.get("fade", 0)) / 100.0
    if fade > 1e-9:
        lift = 0.12 * fade
        y = lift + y * (1.0 - lift)
    y = np.clip(y, 0.0, 1.0)
    curves = adj.get("curves") or {}
    rgb_pts = curves.get("rgb")
    if rgb_pts and not PA._curve_identity(rgb_pts):
        y = PA.eval_curve(rgb_pts, y)
    strength = max(0.0, min(1.0, float(adj.get("strength", 100)) / 100.0))
    if strength < 1.0 - 1e-9:
        y = y0 * (1.0 - strength) + y * strength
    q = np.clip(np.rint(np.clip(y, 0.0, 1.0) * 1023.0), 0, 1023).astype(np.int64)
    return [int(v) for v in np.maximum.accumulate(q)]


def _display_map_candidate(base_recipe: dict, adj: dict, base_meta: dict) -> dict | None:
    defaults = base_recipe.get("defaults") or {}
    if any(int(defaults.get(k, _NEUTRAL_DEFAULTS[k])) != _NEUTRAL_DEFAULTS[k]
           for k in _NEUTRAL_DEFAULTS):
        return None
    candidate = copy.deepcopy(base_recipe)
    m0 = np.asarray(base_recipe["matrix"], dtype=np.float64).reshape(3, 3) / 1024.0
    temp = float(adj.get("temperature", 0)) / 100.0
    tint = float(adj.get("tint", 0)) / 100.0
    gains = np.array([
        float(np.exp2(0.32 * temp)),
        float(np.exp2(-0.20 * tint)),
        float(np.exp2(-0.32 * temp)),
    ], dtype=np.float64)
    gains = gains / float(_LUMA @ gains)
    saturation = float(adj.get("saturation", 0)) / 100.0
    vibrance = float(adj.get("vibrance", 0)) / 100.0
    fade = float(adj.get("fade", 0)) / 100.0
    factor = max(0.0, 1.0 + saturation + 0.75 * vibrance - 0.12 * fade)
    sat_mat = np.zeros((3, 3), dtype=np.float64)
    for i in range(3):
        for j in range(3):
            sat_mat[i, j] = (1.0 - factor) * _LUMA[j] + (factor if i == j else 0.0)
    hue = float(adj.get("hue", 0))
    hue_mat = _hue_matrix(hue) if abs(hue) > 1e-9 else np.eye(3)
    madj = hue_mat @ sat_mat @ np.diag(gains) @ m0
    strength = max(0.0, min(1.0, float(adj.get("strength", 100)) / 100.0))
    madj = m0 * (1.0 - strength) + madj * strength
    candidate["matrix"] = [
        int(v) for v in np.clip(np.rint(madj.reshape(-1) * 1024.0), -4096, 4096)
    ]
    candidate["gamma96"] = _display_gamma96(base_recipe["gamma96"], adj)
    candidate["grid_enabled"] = True
    candidate["grid_1620"] = F.pack_grid(np.zeros((405, 3), dtype=int))
    # 校验候选 recipe
    try:
        import look_schema as ls
        ls.validate_recipe({
            **candidate, "id": base_meta["look_id"], "name": base_meta["look_name"],
            "revision": base_meta["revision"],
        })
    except Exception:
        return None
    return candidate


def _needs_display_candidate(adj: dict) -> bool:
    """只有强全局影调/大幅曲线调整时，才额外评估显示域 gamma96 候选（减少常见烘焙耗时）。"""
    for key, threshold in (
        ("exposure", 0.5), ("contrast", 45.0), ("saturation", 50.0), ("vibrance", 60.0),
        ("shadows", 50.0), ("highlights", 50.0), ("blacks", 40.0), ("whites", 40.0),
    ):
        if abs(float(adj.get(key, 0))) >= threshold:
            return True
    curves = adj.get("curves") or {}
    probe = np.linspace(0.05, 0.95, 19)
    for key in ("rgb", "r", "g", "b"):
        pts = curves.get(key)
        if not pts:
            continue
        if PA._curve_identity(pts):
            continue
        shifted = PA.eval_curve(pts, probe)
        if float(np.max(np.abs(shifted - probe))) > 0.06:
            return True
    return False


def _fit_candidate(base_recipe: dict, candidate: dict, adj: dict, samples: dict):
    xs = samples["x"]
    target = _base_target(base_recipe, xs, adj)
    prefix, blend = _forward_prefix(candidate, xs)
    gres = F.fit_grid_checked(
        prefix, target, samples["train"], samples["tune"],
        grid_model="nonlinear", lams=(0.002, 0.01),
        limits=np.full((405, 3), 63, dtype=int), deadband=0, neutral_anchor=0.0,
    )
    grid_eff = np.asarray(gres["grid"], dtype=np.int64)
    stored = _store_grid_for_blend(grid_eff, blend)
    baked = copy.deepcopy(candidate)
    baked["grid_enabled"] = bool(np.any(stored != 0))
    baked["grid_1620"] = F.pack_grid(stored)
    return baked, gres, stored


def _score_on_val(recipe: dict, samples: dict, target: np.ndarray):
    val = samples["val"]
    out = _forward_recipe(recipe, samples["x"][val])
    de = F._de00(_to8(out), _to8(target[val]))
    return {
        "mean": float(de.mean()),
        "p95": float(np.percentile(de, 95)),
        "max": float(de.max()),
        "score": float(de.mean() + 0.12 * np.percentile(de, 95)),
    }


def bake_look(base_recipe: dict, adj: dict, meta: dict, refine: bool = True) -> dict:
    """烘焙返回 {recipe, bake}；adj 为规范化 pre_adjust。

    refine=False 走快速交互预览路径（仅网格拟合，约百毫秒），
    refine=True 在网格拟合后追加联合梯度细化以降低 ΔE00。
    """
    from . import look_edit as LE
    canon_base = LE.canonical_recipe(base_recipe)
    norm_adj = C.normalize_pre_adjust(adj)
    base_meta = {
        "look_id": str(meta.get("look_id") or canon_base["id"]),
        "look_name": str(meta.get("look_name") or canon_base["name"]),
        "revision": int(meta.get("revision", canon_base.get("revision", 1)) or 1),
    }
    def _with_meta(base_dict: dict) -> dict:
        import look_schema as ls
        out = dict(base_dict)
        out["id"] = base_meta["look_id"]
        out["name"] = base_meta["look_name"]
        out["revision"] = base_meta["revision"]
        out.pop("payload_sha256", None)
        return ls.validate_recipe(out)

    if PA.is_identity(norm_adj):
        recipe = _with_meta(canon_base)
        bake = {
            "identity": True, "candidate": "source",
            "metrics": {"de00_mean": 0.0, "de00_p95": 0.0, "de00_max": 0.0},
            "grid_rails": int(np.count_nonzero(np.abs(
                F.unpack_grid(canon_base["grid_1620"])) >= 63)) if canon_base.get("grid_enabled") else 0,
            "grid_total": 1215, "rail_pct": 0.0, "elapsed_ms": 0,
            "refined": False, "fast": not refine,
            "quality": {"level": "ok", "warnings": [], "stats": {}},
        }
        return {"recipe": recipe, "bake": bake}

    adj_json = json.dumps(norm_adj, sort_keys=True, separators=(",", ":"))
    samples = _samples()
    key = (_visual_key(canon_base) + "|" + hashlib.sha256(adj_json.encode()).hexdigest()
           + ("|full" if refine else "|fast") + "|" + str(samples.get("signature", "")))
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            visual_recipe, bake_cached = cached
            recipe = _with_meta(visual_recipe)
            bake_info = copy.deepcopy(bake_cached)
            bake_info["cache_hit"] = True
            return {"recipe": recipe, "bake": bake_info}

    t0 = time.time()
    target = _base_target(canon_base, samples["x"], norm_adj)
    candidates = [("source-prefix", canon_base)]
    # 快速交互预览只在强调整时评估显示域候选；最终高精度烘焙总是多试一个候选，按验证集取优。
    if _needs_display_candidate(norm_adj) or refine:
        alt = _display_map_candidate(canon_base, norm_adj, base_meta)
        if alt is not None:
            candidates.append(("display-map", alt))
    best = None
    for name, cand in candidates:
        baked, gres, stored = _fit_candidate(canon_base, cand, norm_adj, samples)
        m = _score_on_val(baked, samples, target)
        rails = int(np.count_nonzero(np.abs(stored) >= 63))
        entry = {
            "name": name, "recipe": baked, "metrics": m, "grid": stored,
            "lam": float(gres.get("best_lam", 0.0)), "chosen": gres.get("chosen"),
            "rails": rails,
        }
        if best is None or m["score"] < best["metrics"]["score"]:
            best = entry
    # 联合梯度细化当前最优候选（中性 defaults 时才有意义的纯前向模型）；
    # 快速交互预览路径跳过该阶段，避免拖动参数时每次预览等待数秒。
    refine_outer = None
    already_good = (best["metrics"]["mean"] <= 1.0 and best["metrics"]["p95"] <= 2.8)
    if refine and not already_good:
        try:
            from . import bake_refine as BR
            ref = BR.refine_candidate(best["recipe"], target, samples, base_meta)
            if ref is not None and ref["metrics"]["score"] < best["metrics"]["score"] - 1e-9:
                best["recipe"] = ref["recipe"]
                best["metrics"] = ref["metrics"]
                best["grid"] = F.unpack_grid(ref["recipe"]["grid_1620"]).astype(np.int64)
                refine_outer = int(ref["outer"])
        except Exception:
            refine_outer = None
    # 输出配方加 meta
    recipe = _with_meta(best["recipe"])
    total = 1215
    rails = int(np.count_nonzero(np.abs(best["grid"]) >= 63))
    rail_pct = round(rails * 100.0 / total, 2)
    de_mean = round(best["metrics"]["mean"], 3)
    de_p95 = round(best["metrics"]["p95"], 3)
    de_max = round(best["metrics"]["max"], 3)
    warnings: list[dict] = []
    if de_mean > 3.0 or de_p95 > 8.0 or rail_pct >= 25.0:
        warnings.append({
            "key": "bake_accuracy", "label": "烘焙误差偏大", "severity": "error",
            "detail": f"相对预调节目标 ΔE00 均值 {de_mean} / P95 {de_p95} / max {de_max}；网格顶轨 {rail_pct}%",
        })
    elif de_mean > 1.5 or de_p95 > 4.0 or rail_pct >= 10.0:
        warnings.append({
            "key": "bake_accuracy", "label": "烘焙有轻微近似", "severity": "warn",
            "detail": f"相对预调节目标 ΔE00 均值 {de_mean} / P95 {de_p95} / max {de_max}；网格顶轨 {rail_pct}%",
        })
    level = "error" if any(w["severity"] == "error" for w in warnings) else (
        "warn" if warnings else "ok")
    bake_info = {
        "identity": False,
        "candidate": best["name"],
        "candidates_tried": [c[0] for c in candidates],
        "metrics": {"de00_mean": de_mean, "de00_p95": de_p95, "de00_max": de_max},
        "grid_rails": rails,
        "grid_total": total,
        "grid_rail_pct": rail_pct,
        "lam": best["lam"],
        "fit_chosen": best["chosen"],
        "refined": refine_outer is not None,
        "refine_outer": refine_outer,
        "fast": not refine,
        "elapsed_ms": int(round((time.time() - t0) * 1000)),
        "quality": {
            "level": level, "warnings": warnings,
            "stats": {
                "de00_mean": de_mean, "de00_p95": de_p95, "de00_max": de_max,
                "grid_rails": rails, "grid_total": total, "grid_rail_pct": rail_pct,
            },
        },
    }
    with _CACHE_LOCK:
        visual = {k: v for k, v in recipe.items() if k not in ("id", "name", "revision", "payload_sha256")}
        _CACHE[key] = (visual, copy.deepcopy(bake_info))
        _CACHE.move_to_end(key)
        while len(_CACHE) > _BAKE_CACHE_MAX:
            _CACHE.popitem(last=False)
    return {"recipe": recipe, "bake": bake_info}
