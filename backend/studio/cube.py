"""3D `.cube` LUT 解析、校验与目标亮度曲线采样（M0）。

只做校验与摘要，不在此处生成机内配方；输出结构统一为 report：
  { format, filename, valid, checks[], warnings[], error, summary, tone_curve }
"""
from __future__ import annotations

import math

import numpy as np

from .config import CUBE_MAX_BYTES, CUBE_MAX_SIZE, CUBE_MIN_SIZE


class CubeError(ValueError):
    pass


def _check(checks: list[dict], key: str, label: str, status: str, detail: str = "") -> None:
    checks.append({"key": key, "label": label, "status": status, "detail": detail})


def _base_report(filename: str) -> dict:
    return {
        "format": "cube",
        "filename": filename,
        "valid": False,
        "checks": [],
        "warnings": [],
        "error": None,
        "summary": {
            "title": "",
            "size": 0,
            "entries": 0,
            "domain_min": [0.0, 0.0, 0.0],
            "domain_max": [1.0, 1.0, 1.0],
            "output_min": None,
            "output_max": None,
        },
        "tone_curve": None,
    }


def _finalize(report: dict) -> dict:
    warnings = [c["detail"] for c in report["checks"] if c["status"] == "warn"]
    errors = [c["detail"] for c in report["checks"] if c["status"] == "error"]
    report["warnings"] = warnings
    report["error"] = errors[0] if errors else None
    report["valid"] = not errors
    return report


def _fail(report: dict, message: str) -> dict:
    _check(report["checks"], "format", "文件格式", "error", message)
    return _finalize(report)


def _eval_neutral(arr: np.ndarray, size: int, dmin: list[float],
                  dmax: list[float], value: float) -> tuple[float, float, float]:
    """三线性插值取中性对角线上 (value, value, value) 的 cube 输出。"""
    coords: list[float] = []
    for ch in range(3):
        span = dmax[ch] - dmin[ch]
        t = (value - dmin[ch]) / span if abs(span) > 1e-9 else 0.0
        coords.append(max(0.0, min(1.0, t)) * (size - 1))
    fr, fg, fb = coords
    r0 = min(int(fr), size - 2)
    g0 = min(int(fg), size - 2)
    b0 = min(int(fb), size - 2)
    dr, dg, db = fr - r0, fg - g0, fb - b0
    # .cube 标准顺序：R 最快、G 次之、B 最慢；reshape(size,size,size,3) 索引为 [b,g,r,ch]
    c000 = arr[b0, g0, r0]
    c100 = arr[b0, g0, r0 + 1]
    c010 = arr[b0, g0 + 1, r0]
    c110 = arr[b0, g0 + 1, r0 + 1]
    c001 = arr[b0 + 1, g0, r0]
    c101 = arr[b0 + 1, g0, r0 + 1]
    c011 = arr[b0 + 1, g0 + 1, r0]
    c111 = arr[b0 + 1, g0 + 1, r0 + 1]
    c00 = c000 * (1.0 - dr) + c100 * dr
    c10 = c010 * (1.0 - dr) + c110 * dr
    c01 = c001 * (1.0 - dr) + c101 * dr
    c11 = c011 * (1.0 - dr) + c111 * dr
    c0 = c00 * (1.0 - dg) + c10 * dg
    c1 = c01 * (1.0 - dg) + c11 * dg
    out = c0 * (1.0 - db) + c1 * db
    return float(out[0]), float(out[1]), float(out[2])


def _neutral_tone_curve(arr: np.ndarray, size: int, dmin: list[float],
                        dmax: list[float]) -> list[float]:
    curve: list[float] = []
    for t in np.linspace(0.0, 1.0, 96):
        r, g, b = _eval_neutral(arr, size, dmin, dmax, float(t))
        luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
        curve.append(round(max(0.0, min(1.0, luma)), 4))
    return curve


def validate_cube(data: bytes, filename: str) -> dict:
    report = _base_report(filename)
    try:
        if not data:
            raise CubeError("文件为空")
        if len(data) > CUBE_MAX_BYTES:
            raise CubeError(f"文件超过 {CUBE_MAX_BYTES // (1024 * 1024)} MB 上限")
        text = data.decode("utf-8-sig", errors="replace")

        size: int | None = None
        dmin = [0.0, 0.0, 0.0]
        dmax = [1.0, 1.0, 1.0]
        title = ""
        entries: list[tuple[float, float, float]] = []
        ignored: list[str] = []

        for lineno, raw_line in enumerate(text.splitlines(), 1):
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            toks = line.split()
            head = toks[0].upper()
            if head == "TITLE":
                title = line[5:].strip().strip('"')[:200]
                continue
            if head == "LUT_1D_SIZE":
                raise CubeError(f"第 {lineno} 行：检测到 1D LUT（暂仅支持 3D .cube）")
            if head == "LUT_3D_SIZE":
                if size is not None:
                    raise CubeError(f"第 {lineno} 行：重复声明 LUT_3D_SIZE")
                if len(toks) != 2 or not toks[1].isdigit():
                    raise CubeError(f"第 {lineno} 行：LUT_3D_SIZE 参数无效")
                size = int(toks[1])
                continue
            if head in ("DOMAIN_MIN", "DOMAIN_MAX"):
                if len(toks) != 4:
                    raise CubeError(f"第 {lineno} 行：{head} 需要 3 个数值")
                try:
                    vals = [float(v) for v in toks[1:4]]
                except ValueError as exc:
                    raise CubeError(f"第 {lineno} 行：{head} 包含非法数值") from exc
                if not all(math.isfinite(v) for v in vals):
                    raise CubeError(f"第 {lineno} 行：{head} 包含非有限数值")
                if head == "DOMAIN_MIN":
                    dmin = vals
                else:
                    dmax = vals
                continue
            if head in ("LUT_3D_INPUT_RANGE", "LUT_1D_INPUT_RANGE"):
                ignored.append(f"第 {lineno} 行：暂忽略字段 {head}")
                continue
            if len(toks) == 3:
                try:
                    r, g, b = float(toks[0]), float(toks[1]), float(toks[2])
                except ValueError as exc:
                    raise CubeError(f"第 {lineno} 行：无法解析为 3 个数值") from exc
                if not (math.isfinite(r) and math.isfinite(g) and math.isfinite(b)):
                    raise CubeError(f"第 {lineno} 行：存在非有限数值（NaN/Inf）")
                entries.append((r, g, b))
                continue
            ignored.append(f"第 {lineno} 行：忽略未知字段 {toks[0]}")

        if size is None:
            raise CubeError("缺少 LUT_3D_SIZE 声明")
        if not (CUBE_MIN_SIZE <= size <= CUBE_MAX_SIZE):
            raise CubeError(
                f"LUT_3D_SIZE={size} 超出支持范围（{CUBE_MIN_SIZE}..{CUBE_MAX_SIZE}）")
        expected = size ** 3
        if len(entries) != expected:
            raise CubeError(f"数据行数 {len(entries)} 与 {size}³ = {expected} 不符")
        if any(dmax[i] <= dmin[i] for i in range(3)):
            raise CubeError("DOMAIN_MAX 必须大于 DOMAIN_MIN")

        arr = np.asarray(entries, dtype=np.float64).reshape(size, size, size, 3)
        vmin, vmax = float(arr.min()), float(arr.max())
        report["summary"].update({
            "title": title,
            "size": size,
            "entries": expected,
            "domain_min": [round(v, 6) for v in dmin],
            "domain_max": [round(v, 6) for v in dmax],
            "output_min": round(vmin, 4),
            "output_max": round(vmax, 4),
        })

        _check(report["checks"], "format", "文件格式", "ok",
               f"3D .cube（{size}×{size}×{size}，{expected} 条数据）")
        _check(report["checks"], "size", "LUT 尺寸", "ok",
               f"LUT_3D_SIZE={size}，在支持范围内（{CUBE_MIN_SIZE}..{CUBE_MAX_SIZE}）")
        _check(report["checks"], "domain", "输入域范围", "ok",
               f"DOMAIN_MIN={dmin} → DOMAIN_MAX={dmax}")
        if vmin < -0.002 or vmax > 1.002:
            _check(report["checks"], "range", "输出数值范围", "warn",
                   f"输出值范围 {vmin:.4f}..{vmax:.4f} 超出常规 0..1，将按裁剪处理")
        else:
            _check(report["checks"], "range", "输出数值范围", "ok",
                   f"输出值范围 {vmin:.4f}..{vmax:.4f}")
        if ignored:
            _check(report["checks"], "unknown", "其他声明", "warn",
                   "；".join(ignored[:3]) + ("…" if len(ignored) > 3 else ""))
        else:
            _check(report["checks"], "unknown", "其他声明", "ok", "未发现未知字段")
        _check(report["checks"], "domain_hint", "输入域", "ok",
               "默认按 display（sRGB 显示域）解析；如来源为线性 / ProPhoto 请在信息面板切换")
        if title:
            report["summary"]["title"] = title

        report["tone_curve"] = _neutral_tone_curve(arr, size, dmin, dmax)
        return _finalize(report)
    except CubeError as exc:
        return _fail(report, str(exc))
