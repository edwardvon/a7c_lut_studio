"""`.dcp`（DNG Camera Profile）校验骨架（M0）。

本阶段只解析 TIFF/DCP 标签并检查关键结构，给出摘要与校验报告；
完整 DNG 渲染链将在 M2 迁入（numpy + scipy）。输出 report 结构与 cube.py 一致。
"""
from __future__ import annotations

import math
import struct

import numpy as np

from .config import DCP_MAX_BYTES

_TIFF_TYPE_SIZES = {
    1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1,
    8: 2, 9: 4, 10: 8, 11: 4, 12: 8,
}

ILLUMINANT_KELVIN = {
    1: 5500, 2: 4230, 3: 2850, 4: 5500, 9: 5500, 10: 6500, 11: 7500,
    12: 6430, 13: 5000, 14: 4150, 15: 3450, 16: 2940, 17: 2856, 18: 4874,
    19: 6774, 20: 5503, 21: 6504, 22: 7504, 23: 5003, 24: 3200,
}

# 关键 DCP 标签
TAG_MAKE = 271
TAG_MODEL = 272
TAG_UNIQUE_CAMERA_MODEL = 50708
TAG_COLOR_MATRIX1 = 50721
TAG_COLOR_MATRIX2 = 50722
TAG_CALIB_ILLUMINANT1 = 50778
TAG_CALIB_ILLUMINANT2 = 50779
TAG_PROFILE_NAME = 50936
TAG_PROFILE_TONE_CURVE = 50940
TAG_PROFILE_COPYRIGHT = 50942
TAG_HUE_SAT_DIMS = 50937
TAG_HUE_SAT_DATA1 = 50938
TAG_HUE_SAT_DATA2 = 50939
TAG_LOOK_TABLE_DIMS = 50981
TAG_LOOK_TABLE_DATA = 50982
TAG_HUE_SAT_ENCODING = 51107
TAG_LOOK_TABLE_ENCODING = 51108
TAG_BASELINE_EXPOSURE = 51109
TAG_THIRD_HUE_SAT = 52537


class DcpError(ValueError):
    pass


def _check(checks: list[dict], key: str, label: str, status: str, detail: str = "") -> None:
    checks.append({"key": key, "label": label, "status": status, "detail": detail})


def _base_report(filename: str) -> dict:
    return {
        "format": "dcp",
        "filename": filename,
        "valid": False,
        "checks": [],
        "warnings": [],
        "error": None,
        "summary": {
            "profile_name": "",
            "make": "",
            "model": "",
            "unique_camera_model": "",
            "copyright": "",
            "baseline_exposure": 0.0,
            "color_matrices": [],
            "illuminants": [],
            "look_table_dims": None,
            "hue_sat_map_dims": None,
            "tone_curve_points": 0,
            "stages": [],
            "encodings": {},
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


def parse_dcp_tags(raw: bytes) -> tuple[str, dict[int, tuple[int, int, bytes]]]:
    """解析顶层 TIFF/DCP IFD0 标签：{tag_id: (type, count, raw_bytes)}。"""
    if len(raw) < 8:
        raise DcpError("文件过短，不是有效的 DCP / TIFF")
    if raw[:2] == b"II":
        endian = "<"
    elif raw[:2] == b"MM":
        endian = ">"
    else:
        raise DcpError("无效的 TIFF/DCP 字节序标记")
    magic, ifd_offset = struct.unpack_from(endian + "HI", raw, 2)
    if magic not in (42, 0x4352):
        raise DcpError(f"不支持的 TIFF/DCP 魔数：{magic:#x}")
    if ifd_offset + 2 > len(raw):
        raise DcpError("IFD0 偏移越界")
    count, = struct.unpack_from(endian + "H", raw, ifd_offset)
    tags: dict[int, tuple[int, int, bytes]] = {}
    pos = ifd_offset + 2
    for _ in range(count):
        if pos + 12 > len(raw):
            raise DcpError("IFD 条目被截断")
        tag, kind, num, val_or_off = struct.unpack_from(endian + "HHII", raw, pos)
        unit = _TIFF_TYPE_SIZES.get(kind, 0)
        if unit == 0:
            raise DcpError(f"标签 {tag} 使用了未知数据类型 {kind}")
        size = num * unit
        if size <= 4:
            payload = raw[pos + 8:pos + 8 + size]
        else:
            if val_or_off + size > len(raw):
                raise DcpError(f"标签 {tag} 的数据超出文件范围")
            payload = raw[val_or_off:val_or_off + size]
        tags[tag] = (kind, num, payload)
        pos += 12
    return endian, tags


def _text(tags: dict, tag: int) -> str:
    item = tags.get(tag)
    if not item:
        return ""
    return item[2].rstrip(b"\0").decode("utf-8", errors="replace").strip()


def _numeric(tags: dict, endian: str, tag: int, dtype: str) -> np.ndarray:
    kind, num, payload = tags[tag]
    want = {"u2": 3, "u4": 4, "f4": 11}[dtype]
    if kind != want:
        raise DcpError(f"标签 {tag} 数据类型不符合预期（期望 {dtype}）")
    return np.frombuffer(payload, dtype=endian + dtype).astype(np.float64)


def _srational(tags: dict, endian: str, tag: int) -> np.ndarray:
    kind, num, payload = tags[tag]
    if kind != 10:
        raise DcpError(f"标签 {tag} 必须是 SRATIONAL")
    pairs = np.frombuffer(payload, dtype=endian + "i4").astype(np.float64).reshape(-1, 2)
    if np.any(pairs[:, 1] == 0):
        raise DcpError(f"标签 {tag} 存在分母为 0 的有理数")
    return pairs[:, 0] / pairs[:, 1]


def validate_dcp(data: bytes, filename: str) -> dict:
    report = _base_report(filename)
    summary = report["summary"]
    try:
        if not data:
            raise DcpError("文件为空")
        if len(data) > DCP_MAX_BYTES:
            raise DcpError(f"文件超过 {DCP_MAX_BYTES // (1024 * 1024)} MB 上限")
        endian, tags = parse_dcp_tags(data)
    except DcpError as exc:
        _check(report["checks"], "format", "文件格式", "error", str(exc))
        return _finalize(report)

    _check(report["checks"], "format", "文件格式", "ok",
           f"TIFF/DCP 容器，共 {len(tags)} 个顶层标签")

    # 基本信息
    summary["profile_name"] = _text(tags, TAG_PROFILE_NAME) or filename.rsplit(".", 1)[0]
    summary["make"] = _text(tags, TAG_MAKE)
    summary["model"] = _text(tags, TAG_MODEL)
    summary["unique_camera_model"] = _text(tags, TAG_UNIQUE_CAMERA_MODEL)
    summary["copyright"] = _text(tags, TAG_PROFILE_COPYRIGHT)
    device_bits = [b for b in (summary["unique_camera_model"], summary["model"],
                               summary["make"]) if b]
    if device_bits:
        _check(report["checks"], "device", "设备描述", "ok", " / ".join(device_bits))
    else:
        _check(report["checks"], "device", "设备描述", "warn",
               "未标明适用相机型号（Make / Model / UniqueCameraModel 均为空）")

    # 光源与基线曝光
    illuminants: list[str] = []
    for tag in (TAG_CALIB_ILLUMINANT1, TAG_CALIB_ILLUMINANT2):
        if tag in tags:
            try:
                code = int(_numeric(tags, endian, tag, "u2")[0])
            except DcpError:
                continue
            kelvin = ILLUMINANT_KELVIN.get(code)
            illuminants.append(f"{code} ({kelvin}K)" if kelvin else str(code))
    summary["illuminants"] = illuminants
    if TAG_BASELINE_EXPOSURE in tags:
        try:
            summary["baseline_exposure"] = round(
                float(_srational(tags, endian, TAG_BASELINE_EXPOSURE)[0]), 6)
        except DcpError as exc:
            _check(report["checks"], "exposure", "基线曝光", "warn", str(exc))

    # 颜色矩阵
    matrices: list[str] = []
    matrix_ok = True
    for tag, label in ((TAG_COLOR_MATRIX1, "ColorMatrix1"), (TAG_COLOR_MATRIX2, "ColorMatrix2")):
        if tag not in tags:
            continue
        try:
            values = _srational(tags, endian, tag)
            if values.size != 9 or not np.isfinite(values).all():
                raise DcpError("需要 9 个有限有理数")
            matrices.append(label)
        except DcpError as exc:
            matrix_ok = False
            _check(report["checks"], "color_matrix", "颜色矩阵", "error",
                   f"{label} 无效：{exc}")
    summary["color_matrices"] = matrices
    if matrices:
        detail = " + ".join(matrices)
        if len(illuminants) >= 2:
            detail += f"（双光源：{illuminants[0]} / {illuminants[1]}）"
        if matrix_ok:
            _check(report["checks"], "color_matrix", "颜色矩阵", "ok", detail)
    elif matrix_ok:
        _check(report["checks"], "color_matrix", "颜色矩阵", "error",
               "缺少 ColorMatrix1/2，无法把相机线性域映射到 XYZ(D50)")

    # 便携 look 部件
    stages: list[str] = []
    encodings: dict[str, int] = {}
    look_error = False

    # ProfileToneCurve
    if TAG_PROFILE_TONE_CURVE in tags:
        try:
            kind, num, payload = tags[TAG_PROFILE_TONE_CURVE]
            if kind != 11 or num < 4 or num % 2 != 0:
                raise DcpError("ProfileToneCurve 必须是至少 2 对 FLOAT 点")
            curve = np.frombuffer(payload, dtype=endian + "f4").astype(np.float64).reshape(-1, 2)
            x, y = curve[:, 0], curve[:, 1]
            if not np.isfinite(curve).all():
                raise DcpError("ProfileToneCurve 含非有限数值")
            if np.any(np.diff(x) <= 0):
                raise DcpError("ProfileToneCurve 的输入必须严格递增")
            if (not math.isclose(x[0], 0.0, abs_tol=1e-4)
                    or not math.isclose(y[0], 0.0, abs_tol=1e-4)
                    or not math.isclose(x[-1], 1.0, abs_tol=1e-4)
                    or not math.isclose(y[-1], 1.0, abs_tol=1e-4)):
                raise DcpError("ProfileToneCurve 端点需为 (0,0) 与 (1,1)")
            if np.any((y < -1e-6) | (y > 1 + 1e-6)):
                raise DcpError("ProfileToneCurve 输出超出 0..1")
            summary["tone_curve_points"] = int(x.size)
            stages.append(f"ProfileToneCurve（{x.size} 点）")
            samples = np.interp(np.linspace(0.0, 1.0, 96), x, np.clip(y, 0.0, 1.0))
            report["tone_curve"] = [round(float(v), 4) for v in samples]
        except DcpError as exc:
            look_error = True
            _check(report["checks"], "tone_curve", "色调曲线", "error", str(exc))

    # HueSatMap
    if TAG_HUE_SAT_DIMS in tags or TAG_HUE_SAT_DATA1 in tags:
        try:
            if TAG_HUE_SAT_DIMS not in tags or TAG_HUE_SAT_DATA1 not in tags:
                raise DcpError("HueSatMap 缺少维度或数据标签")
            dims = [int(v) for v in _numeric(tags, endian, TAG_HUE_SAT_DIMS, "u4")]
            if len(dims) != 3:
                raise DcpError("HueSatMap 维度应为 3 个整数")
            nh, ns, nv = dims
            if not (1 <= nh <= 360 and 2 <= ns <= 256 and 1 <= nv <= 256):
                raise DcpError(f"HueSatMap 维度不合法：{dims}")
            samples = _numeric(tags, endian, TAG_HUE_SAT_DATA1, "f4")
            expected = nh * ns * nv * 3
            if samples.size != expected:
                raise DcpError(f"HueSatMap 样本数 {samples.size} != {expected}")
            if TAG_HUE_SAT_DATA2 in tags:
                second = _numeric(tags, endian, TAG_HUE_SAT_DATA2, "f4")
                if second.size != samples.size:
                    raise DcpError("HueSatMap 双光源表样本数不一致")
                if TAG_CALIB_ILLUMINANT2 not in tags:
                    _check(report["checks"], "huesat", "HueSatMap 光源", "warn",
                           "存在第二组 HueSatMap 但缺少光源信息，M2 渲染可能无法混合")
            rows = samples.reshape(-1, 3)
            finite_rows = rows[np.isfinite(rows).all(axis=1)]
            if finite_rows.size and np.any(finite_rows[:, 1:] < 0):
                raise DcpError("HueSatMap 饱和度/明度样本不能为负")
            enc = 0
            if TAG_HUE_SAT_ENCODING in tags:
                enc = int(_numeric(tags, endian, TAG_HUE_SAT_ENCODING, "u4")[0])
                if enc not in (0, 1):
                    raise DcpError(f"HueSatMap 编码值 {enc} 不受支持")
            encodings["hue_sat_map"] = enc
            summary["hue_sat_map_dims"] = dims
            stages.append(f"HueSatMap（{nh}×{ns}×{nv}）")
        except DcpError as exc:
            look_error = True
            _check(report["checks"], "huesat", "HueSatMap", "error", str(exc))

    # LookTable
    if TAG_LOOK_TABLE_DIMS in tags or TAG_LOOK_TABLE_DATA in tags:
        try:
            if TAG_LOOK_TABLE_DIMS not in tags or TAG_LOOK_TABLE_DATA not in tags:
                raise DcpError("LookTable 缺少维度或数据标签")
            dims = [int(v) for v in _numeric(tags, endian, TAG_LOOK_TABLE_DIMS, "u4")]
            if len(dims) != 3:
                raise DcpError("LookTable 维度应为 3 个整数")
            nh, ns, nv = dims
            if not (1 <= nh <= 360 and 2 <= ns <= 256 and 1 <= nv <= 256):
                raise DcpError(f"LookTable 维度不合法：{dims}")
            samples = _numeric(tags, endian, TAG_LOOK_TABLE_DATA, "f4")
            expected = nh * ns * nv * 3
            if samples.size != expected:
                raise DcpError(f"LookTable 样本数 {samples.size} != {expected}")
            enc = 0
            if TAG_LOOK_TABLE_ENCODING in tags:
                enc = int(_numeric(tags, endian, TAG_LOOK_TABLE_ENCODING, "u4")[0])
                if enc not in (0, 1):
                    raise DcpError(f"LookTable 编码值 {enc} 不受支持")
            encodings["look_table"] = enc
            summary["look_table_dims"] = dims
            stages.append(f"LookTable（{nh}×{ns}×{nv}）")
        except DcpError as exc:
            look_error = True
            _check(report["checks"], "looktable", "LookTable", "error", str(exc))

    summary["stages"] = stages
    summary["encodings"] = encodings
    if TAG_THIRD_HUE_SAT in tags:
        _check(report["checks"], "unsupported", "不支持项", "error",
               "包含第三光源 HueSatMap（标签 52537），暂不支持")
    else:
        _check(report["checks"], "unsupported", "不支持项", "ok", "未检测到已声明不支持的标签")

    if stages and not look_error:
        _check(report["checks"], "stages", "便携 look 部件", "ok", "、".join(stages))
    elif not stages and not look_error:
        _check(report["checks"], "stages", "便携 look 部件", "error",
               "未找到可用的便携 look 部件（HueSatMap / LookTable / ProfileToneCurve）")

    if not report["tone_curve"]:
        _check(report["checks"], "curve_hint", "色调曲线", "warn",
               "未包含有效的 ProfileToneCurve；v17 目标为 color-only，色调曲线不参与渲染")

    _check(report["checks"], "domain_hint", "输入域", "ok",
           "DCP 以相机 Edit 渲染为输入（v17 目标：Edit → color-only → 饱和度 0.78）；内置 RAW 可直接用于预览/训练")
    return _finalize(report)
