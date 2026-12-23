"""已有 Look 微调：专业预调节控件 → 机内 Look 参数烘焙。

控件层就是完整的 pre_adjust（影调/曲线/色彩/颜色混合 HSL/分离色调/强度）；
真正写进机内条目时由 look_bake.py 建立色彩烘焙模型：以源 Look 的
matrix / gamma96 / coef8 / defaults 为基础重拟合 405 网格残差，最终高精度烘焙
再以多候选与联合梯度细化（bake_refine）压低相对「源 Look + 预调节」目标的 ΔE00。
本模块保留控件规范化、旧草稿迁移与配方校验/报告等纯逻辑。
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

CONTROLS_SCHEMA = "studio-look-tune/3"
DEFAULT_KEYS = ("contrast", "highlights", "shadows", "saturation", "fade", "strength10")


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
    rot_t = [int(v) for v in ls._rot_model(list(ls.REFERENCE_T))]
    return [int(base) + int(t) for base, t in zip(canon["coef24"][:8], rot_t)]


def default_controls(base_recipe: dict) -> dict:
    canonical_recipe(base_recipe)
    return {"schema": CONTROLS_SCHEMA, "adj": copy.deepcopy(C.DEFAULT_PRE_ADJUST)}


def _legacy_to_adj(raw: dict) -> dict:
    """把旧 studio-look-tune/1(common/tone) 与 /2(grade) 控件迁移到 pre_adjust。"""
    adj = copy.deepcopy(C.DEFAULT_PRE_ADJUST)
    adj.pop("curves", None)
    if isinstance(raw.get("grade"), dict):
        grade = raw["grade"]
        for key in ("exposure", "contrast", "highlights", "shadows", "whites", "blacks",
                    "fade", "temperature", "tint", "vibrance", "saturation", "hue", "strength"):
            if key in grade:
                adj[key] = grade[key]
        curves = grade.get("curves")
        if isinstance(curves, dict) and isinstance(curves.get("rgb"), list):
            adj["curves"] = {"rgb": curves["rgb"]}
    elif isinstance(raw.get("common"), dict) or isinstance(raw.get("tone"), dict):
        common = raw.get("common") if isinstance(raw.get("common"), dict) else {}
        tone = raw.get("tone") if isinstance(raw.get("tone"), dict) else {}
        for key in ("exposure", "temperature", "tint"):
            if key in common:
                adj[key] = common[key]
        if "vibrance" in common:
            adj["vibrance"] = common["vibrance"]
        if "contrast" in tone:
            adj["contrast"] = tone["contrast"]
        if tone.get("black"):
            adj["blacks"] = -min(100.0, float(tone["black"]) * 100.0 / 60.0)
        if tone.get("highlight"):
            adj["highlights"] = -min(100.0, float(tone["highlight"]) * 100.0 / 60.0)
    return adj


def normalize_controls(raw, base_recipe: dict) -> dict:
    """规范化微调控件；缺省补默认，类型/范围非法抛 ValueError。"""
    out = default_controls(base_recipe)
    if raw is None:
        return out
    if not isinstance(raw, dict):
        raise ValueError("look_controls 必须是对象")
    if "adj" not in raw and any(k in raw for k in ("common", "tone", "grade")):
        raw = {"schema": CONTROLS_SCHEMA, "adj": _legacy_to_adj(raw)}
    allowed = {"schema", "adj"}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"不支持的微调字段：{', '.join(sorted(unknown))}")
    if "adj" in raw:
        out["adj"] = C.normalize_pre_adjust(raw.get("adj"))
    return out


def bake_result(base_recipe: dict, controls, meta: dict | None = None, refine: bool = True) -> dict:
    """返回 {recipe, bake}：把控件烘焙为最终 Look 配方与精度评估。

    refine=False 时跳过联合梯度细化，用于拖动参数时的快速交互预览；
    入库、导出与最终预览使用 refine=True 的高精度结果。
    """
    canon_base = canonical_recipe(base_recipe)
    ctrl = normalize_controls(controls, canon_base)
    from . import look_bake as LB
    return LB.bake_look(canon_base, ctrl["adj"], meta or {}, refine=refine)


def effective_recipe(base_recipe: dict, controls, meta: dict | None = None) -> dict:
    return bake_result(base_recipe, controls, meta)["recipe"]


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
    """Look 微调质量统计（只做提示）。"""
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
            "detail": f"{rails}/{total}（{pct:.1f}%）节点顶在 ±63",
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
    canon = canonical_recipe(recipe)
    return {
        "matrix": list(canon["matrix"]),
        "gamma96": list(canon["gamma96"]),
        "model_coef8": model_coef8_from_recipe(canon),
        "defaults": recipe_defaults(canon),
        "grid_enabled": bool(canon["grid_enabled"]),
    }


def build_report(canon_recipe: dict, origin: dict, source_version: int) -> dict:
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
