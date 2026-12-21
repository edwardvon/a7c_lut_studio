"""已有 Look 微调：专业预调节风格的控件，直接映射到 ZVLOOK01 原生机内参数。

设计约束：
- 所有调整最终写成 ZVLOOK01 v2 recipe 字段（matrix / coef24 / gamma96 / grid / defaults），
  预览直接走 render.py 的机内前向模型，因此「预览 = 机内默认渲染」；
- 影调（曝光/对比/高光/阴影/白色/黑色/褪色）、色彩（色温/色调/自然饱和度/饱和度/色相）、
  RGB 主曲线与强度均用确定性公式映射：线性光增益/饱和度/色相左乘到 matrix，
  影调与曲线直接改写 gamma96（保持单调），不涉及任何迭代拟合；
- 颜色混合（HSL）与分离色调需要逐色带/分区域修改，无法仅靠全局 matrix/gamma96 表达，
  不在本路径提供（仍可在 .cube/.dcp 训练路径中通过拟合烘焙）；
- 405 网格保留源 Look 原值，不提供逐点手改。
"""
from __future__ import annotations

import copy
import hashlib
import json

import numpy as np

import bundle as B
import look_schema as ls

from . import config as C
from . import fitmath as F
from . import pre_adjust as PA

CONTROLS_SCHEMA = "studio-look-tune/2"
_ROT_T = [int(v) for v in ls._rot_model(list(ls.REFERENCE_T))]
GRADE_KEYS = (
    "exposure", "contrast", "highlights", "shadows", "whites", "blacks", "fade",
    "temperature", "tint", "vibrance", "saturation", "hue", "strength",
)
_GRADE_DEFS = {d["key"]: d for d in C.PRE_ADJUST_DEFS if d["key"] in GRADE_KEYS}
_MATRIX_GRADE_KEYS = ("exposure", "temperature", "tint", "vibrance", "saturation", "hue", "fade")
DEFAULT_KEYS = ("contrast", "highlights", "shadows", "saturation", "fade", "strength10")
_DEFAULT_RANGES = {
    "contrast": (-9, 9), "highlights": (-9, 9), "shadows": (-9, 9),
    "saturation": (-9, 9), "fade": (0, 9), "strength10": (1, 10),
}
_IDENTITY_CURVE = [[0.0, 0.0], [1.0, 1.0]]
_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float64)


def canonical_recipe(recipe: dict) -> dict:
    """校验 Look recipe，并把 v1 统一升级为 v2 配方。"""
    if not isinstance(recipe, dict):
        raise ValueError("Look 配方必须是对象")
    try:
        canon = ls.validate_recipe(recipe)
    except ValueError as exc:
        raise ValueError(f"Look 配方不合法：{exc}") from exc
    if canon.get("schema") == ls.SCHEMA:
        try:
            canon = ls.validate_recipe(B.recipe_to_v2(canon))
        except ValueError as exc:
            raise ValueError(f"v1→v2 配方升级失败：{exc}") from exc
    return canon


def model_coef8_from_recipe(recipe: dict) -> list[int]:
    """取模型域 8 项色度系数（与 bundle.unpack_entry / render 前向一致）。"""
    canon = canonical_recipe(recipe)
    return [int(base) + int(t) for base, t in zip(canon["coef24"][:8], _ROT_T)]


def default_controls(base_recipe: dict) -> dict:
    canon = canonical_recipe(base_recipe)
    grade = {k: _GRADE_DEFS[k]["default"] for k in GRADE_KEYS}
    grade["curves"] = {"rgb": [list(p) for p in _IDENTITY_CURVE]}
    return {
        "schema": CONTROLS_SCHEMA,
        "grade": grade,
        "defaults": {k: int(canon["defaults"][k]) for k in DEFAULT_KEYS},
        "matrix_override": None,
        "coef8_override": None,
    }


def _integer(value, label: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{label} 必须是整数")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{label} 必须是整数")
    try:
        num = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是整数") from exc
    return max(lo, min(hi, num))


def _int_list(value, label: str, length: int, lo: int, hi: int) -> list[int]:
    if not isinstance(value, list) or len(value) != length:
        raise ValueError(f"{label} 必须是 {length} 个整数")
    out = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"{label} 必须是 {length} 个整数")
        num = int(round(item))
        if not lo <= num <= hi:
            raise ValueError(f"{label} 每项需在 [{lo}, {hi}]")
        out.append(num)
    return out


def _quantize_grade(defn: dict, value, label: str):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{label} 必须是数值")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是数值") from exc
    if not np.isfinite(num):
        raise ValueError(f"{label} 必须是有限数值")
    lo = float(defn["min"])
    hi = float(defn["max"])
    step = float(defn.get("step") or 1.0)
    decimals = int(defn.get("decimals", 0))
    clamped = max(lo, min(hi, num))
    q = lo + round((clamped - lo) / step) * step
    if decimals == 0:
        return int(round(q))
    return round(q, decimals)


def _normalize_curve(raw) -> list[list[float]]:
    if raw is None:
        return [list(p) for p in _IDENTITY_CURVE]
    if not isinstance(raw, dict):
        raise ValueError("curves 必须是对象")
    extra = set(raw) - {"rgb"}
    if extra:
        raise ValueError("Look 微调仅支持 RGB 主曲线（不支持分通道曲线）")
    normalized = C.normalize_curves({"rgb": raw.get("rgb")})
    return normalized["rgb"]


def _migrate_legacy_controls(raw: dict) -> dict:
    """兼容 studio-look-tune/1（common/tone）旧草稿，转换为专业预调 grade 结构。"""
    grade = {k: _GRADE_DEFS[k]["default"] for k in GRADE_KEYS}
    grade["curves"] = {"rgb": [list(p) for p in _IDENTITY_CURVE]}
    common = raw.get("common") if isinstance(raw.get("common"), dict) else {}
    tone = raw.get("tone") if isinstance(raw.get("tone"), dict) else {}
    for key in ("exposure", "temperature", "tint"):
        if key in common:
            grade[key] = common[key]
    if "vibrance" in common:
        grade["saturation"] = common["vibrance"]
    if "contrast" in tone:
        grade["contrast"] = tone["contrast"]
    if tone.get("black"):
        grade["blacks"] = -min(100.0, float(tone["black"]) * 100.0 / 60.0)
    if tone.get("highlight"):
        grade["highlights"] = -min(100.0, float(tone["highlight"]) * 100.0 / 60.0)
    out = {"schema": CONTROLS_SCHEMA, "grade": grade}
    for key in ("defaults", "matrix_override", "coef8_override"):
        if key in raw:
            out[key] = raw[key]
    return out


def normalize_controls(raw, base_recipe: dict) -> dict:
    """规范化微调控件状态；缺省字段补默认，类型/范围非法抛 ValueError。"""
    out = default_controls(base_recipe)
    if raw is None:
        return out
    if not isinstance(raw, dict):
        raise ValueError("look_controls 必须是对象")
    if "grade" not in raw and ("common" in raw or "tone" in raw):
        raw = _migrate_legacy_controls(raw)
    allowed = {"schema", "grade", "defaults", "matrix_override", "coef8_override"}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"不支持的微调字段：{', '.join(sorted(unknown))}")

    if "grade" in raw:
        block = raw["grade"]
        if not isinstance(block, dict):
            raise ValueError("grade 必须是对象")
        extra = set(block) - set(GRADE_KEYS) - {"curves"}
        if extra:
            raise ValueError(f"不支持的预调节字段：{', '.join(sorted(extra))}")
        for key in GRADE_KEYS:
            if key in block:
                out["grade"][key] = _quantize_grade(
                    _GRADE_DEFS[key], block[key], f"grade.{key}")
        if "curves" in block:
            out["grade"]["curves"] = {"rgb": _normalize_curve(block["curves"])}

    if "defaults" in raw:
        block = raw["defaults"]
        if not isinstance(block, dict):
            raise ValueError("defaults 必须是对象")
        extra = set(block) - set(DEFAULT_KEYS)
        if extra:
            raise ValueError(f"不支持的机内默认参数字段：{', '.join(sorted(extra))}")
        for key, (lo, hi) in _DEFAULT_RANGES.items():
            if key in block:
                out["defaults"][key] = _integer(block[key], f"defaults.{key}", lo, hi)
    if "matrix_override" in raw:
        value = raw["matrix_override"]
        out["matrix_override"] = (
            None if value is None
            else _int_list(value, "matrix_override", 9, -4096, 4096))
    if "coef8_override" in raw:
        value = raw["coef8_override"]
        out["coef8_override"] = (
            None if value is None
            else _int_list(value, "coef8_override", 8, -16384, 16384))
    return out


# ---------------------------------------------------------------- 影调 / 色彩映射

def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _hue_matrix(degrees: float) -> np.ndarray:
    """标准色相旋转矩阵（围绕亮度轴），用于把色相微调写入 3×3 matrix。"""
    rad = np.deg2rad(float(degrees))
    c, s = float(np.cos(rad)), float(np.sin(rad))
    return np.array([
        [0.213 + c * 0.787 - s * 0.213, 0.715 - c * 0.715 - s * 0.715, 0.072 - c * 0.072 + s * 0.928],
        [0.213 - c * 0.213 + s * 0.143, 0.715 + c * 0.285 + s * 0.140, 0.072 - c * 0.072 - s * 0.283],
        [0.213 - c * 0.213 - s * 0.787, 0.715 - c * 0.715 + s * 0.715, 0.072 + c * 0.928 + s * 0.072],
    ], dtype=np.float64)


def _grade_matrix(base_matrix: list[int], grade: dict) -> np.ndarray:
    """线性光白平衡/曝光 + 饱和度/自然饱和度 + 色相旋转，左乘到源 Look 的 matrix。"""
    m0 = np.asarray(base_matrix, dtype=np.float64).reshape(3, 3) / 1024.0
    temp = float(grade["temperature"]) / 100.0
    tint = float(grade["tint"]) / 100.0
    gains = np.array([
        float(np.exp2(0.32 * temp)),
        float(np.exp2(-0.20 * tint)),
        float(np.exp2(-0.32 * temp)),
    ], dtype=np.float64)
    gains = gains / float(_LUMA @ gains)
    gains = gains * float(2.0 ** float(grade["exposure"]))
    saturation = float(grade["saturation"]) / 100.0
    vibrance = float(grade["vibrance"]) / 100.0
    fade = float(grade["fade"]) / 100.0
    factor = max(0.0, 1.0 + saturation + 0.75 * vibrance - 0.12 * fade)
    sat_mat = np.zeros((3, 3), dtype=np.float64)
    for i in range(3):
        for j in range(3):
            sat_mat[i, j] = (1.0 - factor) * _LUMA[j] + (factor if i == j else 0.0)
    hue = _hue_matrix(float(grade["hue"])) if abs(float(grade["hue"])) > 1e-9 else np.eye(3)
    return hue @ sat_mat @ np.diag(gains) @ m0


def _grade_gamma96(base_gamma: list[int], grade: dict) -> list[int]:
    """把影调（对比/高光/阴影/白色/黑色/褪色）与 RGB 主曲线写入 gamma96。"""
    y0 = np.asarray(base_gamma, dtype=np.float64) / 1023.0
    y = y0.copy()
    contrast = float(grade["contrast"]) / 100.0
    if abs(contrast) > 1e-9:
        y = (y - 0.5) * (1.0 + 0.75 * contrast) + 0.5
    highlights = float(grade["highlights"]) / 100.0
    shadows = float(grade["shadows"]) / 100.0
    whites = float(grade["whites"]) / 100.0
    blacks = float(grade["blacks"]) / 100.0
    if any(abs(v) > 1e-9 for v in (highlights, shadows, whites, blacks)):
        lc = np.clip(y, 0.0, 1.0)
        w_sh = (1.0 - _smoothstep(0.0, 0.55, lc)) ** 1.2
        w_hi = _smoothstep(0.45, 1.0, lc) ** 1.2
        w_bl = np.exp(-((lc / 0.20) ** 2))
        w_wh = np.exp(-(((1.0 - lc) / 0.20) ** 2))
        delta = (0.28 * (shadows * w_sh + highlights * w_hi)
                 + 0.16 * (blacks * w_bl + whites * w_wh))
        y = y + delta
    fade = float(grade["fade"]) / 100.0
    if fade > 1e-9:
        lift = 0.12 * fade
        y = lift + y * (1.0 - lift)
    y = np.clip(y, 0.0, 1.0)
    points = ((grade.get("curves") or {}).get("rgb")) or _IDENTITY_CURVE
    is_identity = (
        len(points) == 2
        and abs(float(points[0][0])) < 1e-6 and abs(float(points[0][1])) < 1e-6
        and abs(float(points[1][0]) - 1.0) < 1e-6 and abs(float(points[1][1]) - 1.0) < 1e-6
    )
    if not is_identity:
        y = PA.eval_curve(points, y)
    strength = max(0.0, min(1.0, float(grade["strength"]) / 100.0))
    if strength < 1.0 - 1e-9:
        y = y0 * (1.0 - strength) + y * strength
    y = np.clip(y, 0.0, 1.0)
    q = np.clip(np.rint(y * 1023.0), 0, 1023).astype(np.int64)
    q = np.maximum.accumulate(q)
    return [int(v) for v in q]


def effective_recipe(base_recipe: dict, controls, meta: dict | None = None) -> dict:
    """由源 Look + 微调控件 + 滤镜信息合成最终 ZVLOOK01 v2 recipe。"""
    canon_base = canonical_recipe(base_recipe)
    ctrl = normalize_controls(controls, canon_base)
    grade = ctrl["grade"]
    strength = max(0.0, min(1.0, float(grade["strength"]) / 100.0))
    if ctrl["matrix_override"] is not None:
        matrix = list(ctrl["matrix_override"])
    else:
        m0_q10 = np.asarray(canon_base["matrix"], dtype=np.float64)
        m0 = m0_q10.reshape(3, 3) / 1024.0
        m_adj = _grade_matrix(canon_base["matrix"], grade)
        if strength < 1.0 - 1e-9:
            m_adj = m0 * (1.0 - strength) + m_adj * strength
        q = np.clip(np.rint(m_adj.reshape(-1) * 1024.0), -4096, 4096).astype(np.int64)
        matrix = [int(v) for v in q]
    gamma = _grade_gamma96(canon_base["gamma96"], grade)
    base_model = model_coef8_from_recipe(canon_base)
    model = list(ctrl["coef8_override"]) if ctrl["coef8_override"] is not None else base_model
    coef24_base = [int(c) - int(t) for c, t in zip(model, _ROT_T)]
    old_coef24 = list(canon_base.get("coef24") or ([0] * 24))
    deltas = old_coef24[8:24] if len(old_coef24) >= 24 else [0] * 16
    meta = meta or {}
    recipe = {
        "schema": ls.SCHEMA_V2,
        "id": str(meta.get("look_id") or canon_base["id"]),
        "name": str(meta.get("look_name") or canon_base["name"]),
        "revision": int(meta.get("revision", canon_base.get("revision", 1)) or 1),
        "matrix": matrix,
        "coef24": coef24_base + deltas,
        "gamma96": gamma,
        "grid_enabled": bool(canon_base.get("grid_enabled", False)),
        "grid_1620": list(canon_base.get("grid_1620") or []) if canon_base.get("grid_enabled") else [],
        "defaults": {k: int(ctrl["defaults"][k]) for k in DEFAULT_KEYS},
    }
    try:
        return ls.validate_recipe(recipe)
    except ValueError as exc:
        raise ValueError(f"微调后的 Look 参数不合法：{exc}") from exc


def recipe_to_render_look(recipe: dict) -> dict:
    canon = canonical_recipe(recipe)
    return {
        "matrix": list(canon["matrix"]),
        "gamma96": list(canon["gamma96"]),
        "model_coef8": model_coef8_from_recipe(canon),
        "grid_enabled": bool(canon["grid_enabled"]),
        "grid": list(canon["grid_1620"]) if canon["grid_enabled"] else [],
    }


def recipe_defaults(recipe: dict) -> dict:
    canon = canonical_recipe(recipe)
    return {k: int(canon["defaults"][k]) for k in DEFAULT_KEYS}


def recipe_sha256(recipe: dict) -> str:
    canon = canonical_recipe(recipe)
    clean = {k: v for k, v in canon.items() if k != "payload_sha256"}
    raw = json.dumps(clean, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def look_quality(recipe: dict) -> dict:
    """Look 微调质量统计（只做提示，不阻断入库）。"""
    canon = canonical_recipe(recipe)
    warnings: list[dict] = []
    if canon.get("grid_enabled") and canon.get("grid_1620"):
        grid = F.unpack_grid(canon["grid_1620"])
        rails = int(np.count_nonzero(np.abs(grid) >= 63))
        total = int(grid.size)
    else:
        rails = 0
        total = 1215
    pct = rails * 100.0 / max(total, 1)
    if pct >= 10.0:
        warnings.append({
            "key": "grid_rails", "label": "405 网格大量顶轨", "severity": "warn",
            "detail": f"{rails}/{total}（{pct:.1f}%）节点顶在 ±63（来自源 Look，微调未改网格）",
        })
    elif pct >= 2.0:
        warnings.append({
            "key": "grid_rails", "label": "405 网格存在顶轨", "severity": "warn",
            "detail": f"{rails}/{total}（{pct:.1f}%）节点顶在 ±63",
        })
    return {
        "level": "warn" if warnings else "ok",
        "warnings": warnings,
        "stats": {
            "grid_rails": rails,
            "grid_total": total,
            "grid_rail_pct": round(pct, 2),
            "grid_enabled": bool(canon.get("grid_enabled", False)),
        },
    }


def effective_payload(recipe: dict) -> dict:
    """返回前端需要的有效参数摘要（matrix / gamma96 / coef8 等）。"""
    canon = canonical_recipe(recipe)
    return {
        "matrix": list(canon["matrix"]),
        "gamma96": list(canon["gamma96"]),
        "model_coef8": model_coef8_from_recipe(canon),
        "defaults": recipe_defaults(canon),
        "grid_enabled": bool(canon["grid_enabled"]),
    }


def build_report(canon_recipe: dict, origin: dict, source_version: int) -> dict:
    """构造 look 微调草稿的校验报告（与 cube/dcp 草稿结构兼容）。"""
    canon = canonical_recipe(canon_recipe)
    grid_enabled = bool(canon.get("grid_enabled"))
    defaults = canon["defaults"]
    checks = [
        {"key": "format", "label": "Look 配方", "status": "ok",
         "detail": f"ZVLOOK01 v{source_version} · {'随源 v2' if source_version == 2 else '已升级为 v2 微调'} · ID {canon['id']}"},
        {"key": "gamma", "label": "gamma96", "status": "ok",
         "detail": f"96 点 10-bit 单调曲线（{canon['gamma96'][0]} → {canon['gamma96'][-1]}）"},
        {"key": "matrix", "label": "色彩矩阵", "status": "ok",
         "detail": "3×3 q10（" + ",".join(str(v) for v in canon["matrix"][:3]) + " …）"},
        {"key": "grid", "label": "405 网格", "status": "ok",
         "detail": "启用 · 1215 节点（微调保留）" if grid_enabled else "未启用"},
        {"key": "defaults", "label": "机内默认参数", "status": "ok",
         "detail": " · ".join(f"{k}={defaults[k]}" for k in DEFAULT_KEYS)},
    ]
    warnings: list[str] = []
    if source_version == 1:
        warnings.append("源包为 ZVLOOK01 v1，已升级为 v2 配方（coef24 补齐，效果保持一致）")
    quality = look_quality(canon)
    for w in quality["warnings"]:
        warnings.append(w["detail"])
    summary = {
        "look_id": canon["id"],
        "look_name": canon["name"],
        "source_version": source_version,
        "grid_enabled": grid_enabled,
        "defaults": {k: int(defaults[k]) for k in DEFAULT_KEYS},
        "source_kind": origin.get("kind"),
        "pack_name": origin.get("pack_name"),
        "slot": origin.get("slot"),
        "quality": quality,
    }
    return {
        "format": "look",
        "filename": origin.get("filename") or f"{canon['name']}.bin",
        "valid": True,
        "checks": checks,
        "warnings": warnings,
        "error": "",
        "summary": summary,
        "tone_curve": None,
    }


def clone_controls(controls: dict) -> dict:
    return copy.deepcopy(controls)
