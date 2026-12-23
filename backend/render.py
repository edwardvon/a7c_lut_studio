"""LUT 效果示意渲染（PC 端 look 管线）。

输入域与仓库训练/相机实现对齐：
  - ARW：经 arw_worker.py（项目内置 A7C 解码器 + rawpy）得到
    相机线性 raw / 16383，直接进入模型，与训练/replay 同域。
  - JPG/PNG：按 fit_look.invert_st_to_base_linear 反推相机 Standard 渲染前的
    线性域（stock gamma96 + ST 矩阵逆），是近似入口（高光已裁切）。
之后统一走：matrix/1024 → gamma96（与 STOCK_GAMMA 按 strength 混合，再套
contrast/highlights/shadows/fade 的 tone10）→ 8 项 coef 色度 → 405 网格
（5×9×9，nonlinear 色度压扩）。
数学模型与机内调参语义按项目内部实现对齐；此处仅保留渲染所需部分。
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from bundle import GRID_PERMUTATION

WHITE_SCALE = 0.250015
FULL_RANGE_WHITE = 1.0
FULL14 = 16383.0
REPO_ROOT = Path(__file__).resolve().parents[1]
IDENTITY_COEF = np.array([-42, -86, -42, -86, 64, 64, 64, 64], dtype=np.int64)

# 96 点 10-bit gamma 轴（与内部模型一致）
_AXIS_STARTS = (0, 32, 64, 128, 256, 512, 1024, 2048, 4096)
_AXIS_WIDTHS = (32, 32, 64, 128, 256, 512, 1024, 2048, 4096)
_AXIS_EXPONENTS = (2, 2, 3, 4, 4, 4, 4, 3, 3)
GAMMA_AXIS = np.asarray(
    [min(8191, start + (width >> exp) * k) * 256
     for start, width, exp in zip(_AXIS_STARTS, _AXIS_WIDTHS, _AXIS_EXPONENTS)
     for k in range(1, (1 << exp) + 1)],
    dtype=np.float64,
) / (128.0 * 16383.0)
_GAMMA_X = np.r_[0.0, GAMMA_AXIS]

# 相机原厂 10-bit 曲线（机内原厂曲线）
STOCK_GAMMA10 = (
    15, 30, 47, 63, 80, 97, 113, 129, 145, 160, 174, 188,
    201, 214, 226, 239, 250, 262, 273, 285, 296, 307, 318, 329,
    340, 351, 361, 372, 383, 393, 403, 413, 431, 448, 464, 479,
    493, 506, 518, 531, 542, 554, 565, 577, 588, 599, 609, 620,
    640, 658, 675, 691, 706, 720, 734, 746, 758, 769, 779, 788,
    797, 806, 814, 821, 850, 877, 898, 914, 929, 942, 953, 961,
    972, 982, 989, 996, 1003, 1009, 1016, 1023, 1023, 1023, 1023, 1023,
    1023, 1023, 1023, 1023, 1023, 1023, 1023, 1023, 1023, 1023, 1023, 1023,
)

MODEL_LUMA = np.array([19.25, 37.5, 7.25], dtype=np.float64) / 64.0
M_RGB2YCC = np.array([
    [0.299, 0.587, 0.114],
    [-0.168736, -0.331264, 0.500000],
    [0.500000, -0.418688, -0.081312],
], dtype=np.float64)
M_YCC2RGB = np.linalg.inv(M_RGB2YCC)
COMP_A = np.array([0.2601, 0.2539], dtype=np.float64)
COMP_K = np.array([2.7235, 2.7382], dtype=np.float64)
COMP_SCALE = 0.5 / (np.log1p(COMP_K / COMP_A * 0.5) / COMP_K)


class RenderError(ValueError):
    pass


class ArwUnavailable(RenderError):
    """ARW 解码环境不可用（缺少 rawpy / 桥接或子进程失败）。"""


# A7C Standard 标定常量（training/data/reference_calibration_a7c.json；
# training/ 不入库，故内嵌，保证平台可独立运行）。
_STOCK_GAMMA_CAL = np.asarray((
    15, 30, 47, 63, 80, 97, 113, 129, 144, 159, 174, 188, 201, 214, 226, 238,
    250, 262, 273, 284, 295, 307, 318, 329, 340, 350, 361, 372, 382, 393, 403, 412,
    430, 448, 463, 478, 492, 505, 518, 530, 542, 553, 565, 576, 587, 598, 609, 619,
    639, 657, 674, 690, 705, 720, 733, 745, 757, 768, 778, 788, 796, 805, 813, 821,
    835, 849, 863, 876, 887, 897, 905, 913, 920, 928, 934, 941, 946, 952, 956, 960,
    971, 981, 989, 996, 1002, 1008, 1015, 1022, 1022, 1022, 1022, 1022, 1022, 1022,
    1022, 1022,
), dtype=np.float64)
_ST_MATRIX_Q10 = np.asarray(
    (1141, -205, 88, -52, 1229, -154, 70, -225, 1179),
    dtype=np.float64).reshape(3, 3)
_STOCK_MATRIX_Q10 = np.asarray(
    (1177, -211, 91, -54, 1267, -159, 72, -232, 1216),
    dtype=np.float64).reshape(3, 3)


def _build_inverse_st():
    """拟合 fit_look.invert_st_to_base_linear 的查表与逆矩阵。"""
    y = np.r_[0.0, _STOCK_GAMMA_CAL / 1023.0]
    x = np.r_[0.0, GAMMA_AXIS]
    uy, idx = np.unique(y, return_index=True)
    ux = x[idx]
    inv_mat = np.linalg.inv(_ST_MATRIX_Q10 / 1024.0)
    return uy, ux, inv_mat


_ST_INV_Y, _ST_INV_X, _ST_INV_MAT = _build_inverse_st()


def srgb_to_base_linear(rgb01: np.ndarray) -> np.ndarray:
    """相机 Standard 显示 sRGB → camera-linear（训练旧管线的反推入口）。

    仅对同机型未改动的 Standard JPEG 近似可逆；用于 JPG/PNG 快速预览。
    """
    rgb01 = np.clip(np.asarray(rgb01, dtype=np.float64), 0.0, 1.0)
    linear_post_mat = np.interp(rgb01, _ST_INV_Y, _ST_INV_X)
    return linear_post_mat @ _ST_INV_MAT.T


def _srgb_to_linear(c):
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _unpack_grid(words) -> np.ndarray:
    w = np.asarray(words, dtype=np.int64)
    w = w[np.asarray(GRID_PERMUTATION)]
    vals = np.stack(((w >> 16) & 0x7F, (w >> 8) & 0x7F, w & 0x7F), axis=1)
    return np.where(vals & 0x40, vals - 0x80, vals)


def _scale_grid(grid: np.ndarray, blend: int) -> np.ndarray:
    """固件 scale_grid：按 |v|*blend+512>>10 缩放并夹到 [-64,63]。"""
    out = np.empty_like(grid)
    flat_in = grid.ravel().tolist()
    flat_out = []
    for v in flat_in:
        mag = -v if v < 0 else v
        sc = (mag * blend + 512) >> 10
        res = -sc if v < 0 else sc
        if res < -64:
            res = -64
        elif res > 63:
            res = 63
        flat_out.append(res)
    out[:] = np.asarray(flat_out, dtype=np.int64).reshape(grid.shape)
    return out


def _tone10(x: int, low: int, high: int, floor10: int) -> int:
    if x > 1023:
        x = 1023
    if x < 471:
        y = x - ((low * ((x * (471 - x)) >> 8)) >> 4)
    else:
        y = x + ((high * (((x - 471) * (1023 - x)) >> 8)) >> 4)
    if y < 0:
        y = 0
    elif y > 1023:
        y = 1023
    n = y * (1023 - floor10) + 511
    return floor10 + ((n + 1 + (n >> 10)) >> 10)


def _compose_gamma10(look_gamma, blend: int, adjust: dict) -> np.ndarray:
    low = int(adjust["contrast"]) - int(adjust["shadows"])
    high = int(adjust["contrast"]) + int(adjust["highlights"])
    floor10 = int(adjust["fade"]) * 18
    out = []
    prev = 0
    for i in range(96):
        target = int(look_gamma[i])
        if target > 1023:
            target = 1023
        x = int(STOCK_GAMMA10[i]) + (((target - int(STOCK_GAMMA10[i])) * blend + 512) >> 10)
        if x < 0:
            x = 0
        y = _tone10(x, low, high, floor10)
        if y < prev:
            y = prev
        out.append(y)
        prev = y
    return np.asarray(out, dtype=np.float64) / 1023.0


def _blend_matrix(matrix, blend: int, saturation: int) -> np.ndarray:
    eye = (1024, 0, 0, 0, 1024, 0, 0, 0, 1024)
    target = [int(v) for v in matrix]
    m = [eye[i] + (((target[i] - eye[i]) * blend + 512) >> 10) for i in range(9)]
    gain = 1024 + int(saturation) * 64
    weights = (306, 601, 117)
    out = [0] * 9
    for row in range(3):
        for col in range(3):
            acc = 0
            for k in range(3):
                mix = ((1024 - gain) * weights[k]) >> 10
                if row == k:
                    mix += gain
                acc += mix * m[k * 3 + col]
            out[row * 3 + col] = (acc + 512) >> 10
    return np.asarray(out, dtype=np.float64).reshape(3, 3) / 1024.0


def _blend_coef(coef8, blend: int, saturation: int) -> np.ndarray:
    out = []
    for i in range(8):
        neutral = 0 if i < 4 else 128
        target = int(coef8[i])
        value = neutral + (((target - neutral) * blend + 512) >> 10)
        if i >= 4:
            value = (value * (1024 + int(saturation) * 48) + 512) >> 10
        if value > 255:
            value = 255
        out.append(value)
    return np.asarray(out, dtype=np.float64)


def _apply_chroma(rgb, coef) -> np.ndarray:
    shear = coef[:4] / 256.0
    gains = coef[4:] / 128.0
    lum = rgb @ MODEL_LUMA
    rg = rgb[:, 0] - rgb[:, 1]
    bg = rgb[:, 2] - rgb[:, 1]
    cr = rg + np.where(bg < 0.0, shear[2], shear[0]) * bg
    cb = bg + np.where(rg < 0.0, shear[3], shear[1]) * rg
    cr = cr * np.where(cr < 0.0, gains[3], gains[1])
    cb = cb * np.where(cb < 0.0, gains[2], gains[0])
    cr = np.clip(cr, -0.5, 0.5)
    cb = np.clip(cb, -0.5, 0.5)
    out = lum[:, None] + np.column_stack(
        (1.402 * cr, -0.7141 * cr - 0.3441 * cb, 1.772 * cb))
    return np.clip(out, 0.0, 1.0)


def _compress_ycc(ycc):
    out = ycc.copy()
    chroma = out[:, 1:]
    out[:, 1:] = np.sign(chroma) * np.log1p(
        COMP_K / COMP_A * np.abs(chroma)) / COMP_K
    return out


def _expand_ycc(z):
    out = z.copy()
    chroma = out[:, 1:]
    out[:, 1:] = np.sign(chroma) * COMP_A / COMP_K * np.expm1(
        COMP_K * np.abs(chroma))
    return out


def _apply_grid(rgb, grid405: np.ndarray, chunk: int = 120000) -> np.ndarray:
    """405 网格非线性压扩前向（与 grid405.apply_grid 同数学）。"""
    g = np.asarray(grid405, dtype=np.float64).reshape(5, 9, 9, 3)
    out = np.empty_like(rgb)
    for start in range(0, len(rgb), chunk):
        x = rgb[start:start + chunk]
        ycc = x @ M_RGB2YCC.T
        z = _compress_ycc(ycc)
        coords = z.copy()
        coords[:, 1:] *= COMP_SCALE
        u = np.clip(coords[:, 0], 0.0, 1.0) * 4.0
        v = np.clip(coords[:, 1] + 0.5, 0.0, 1.0) * 8.0
        w = np.clip(coords[:, 2] + 0.5, 0.0, 1.0) * 8.0
        i0 = np.minimum(np.floor(u).astype(np.int64), 3)
        j0 = np.minimum(np.floor(v).astype(np.int64), 7)
        k0 = np.minimum(np.floor(w).astype(np.int64), 7)
        du, dv, dw = u - i0, v - j0, w - k0
        delta = np.zeros_like(x)
        for di in (0, 1):
            wi = du if di else 1.0 - du
            for dj in (0, 1):
                wj = dv if dj else 1.0 - dv
                for dk in (0, 1):
                    wk = dw if dk else 1.0 - dw
                    weight = wi * wj * wk
                    delta += weight[:, None] * g[i0 + di, j0 + dj, k0 + dk]
        shifted = z + delta / 256.0
        out[start:start + chunk] = _expand_ycc(shifted) @ M_YCC2RGB.T
    return np.clip(out, 0.0, 1.0)


def _clamp_adjust(adjust: dict) -> dict:
    def clamp(name, lo, hi, default):
        try:
            v = int(adjust.get(name, default))
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))
    return {
        "contrast": clamp("contrast", -9, 9, 0),
        "highlights": clamp("highlights", -9, 9, 0),
        "shadows": clamp("shadows", -9, 9, 0),
        "saturation": clamp("saturation", -9, 9, 0),
        "fade": clamp("fade", 0, 9, 0),
        "strength10": clamp("strength10", 1, 10, 10),
    }


def _render_base(base_linear: np.ndarray, look: dict, adjust: dict,
                 shape) -> np.ndarray:
    """从 camera-linear 模型输入域渲染（返回 uint8 RGB，shape 为输出图像形状）。"""
    flat = np.asarray(base_linear, dtype=np.float64).reshape(-1, 3)
    strength = int(adjust["strength10"])
    blend = (strength * 52429 + 256) >> 9

    mat = _blend_matrix(look["matrix"], blend, int(adjust["saturation"]))
    coef = _blend_coef(look["model_coef8"], blend, int(adjust["saturation"]))
    gamma = _compose_gamma10(look["gamma96"], blend, adjust)

    x = flat @ mat.T
    ys = np.r_[0.0, gamma]
    x = np.sign(x) * np.interp(np.abs(x), _GAMMA_X, ys)
    x = _apply_chroma(x, coef)

    if look.get("grid_enabled"):
        grid = _unpack_grid(look.get("grid") or [])
        grid = _scale_grid(grid, blend)
        x = _apply_grid(x, grid)

    out = np.clip(x, 0.0, 1.0).reshape(shape)
    return np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8)


def render_rgb(rgb_u8: np.ndarray, look: dict, adjust: dict) -> np.ndarray:
    """对 JPG/PNG 的 uint8 RGB 图像应用 look（inverse-ST 近似入口）。"""
    rgb01 = np.asarray(rgb_u8, dtype=np.float64) / 255.0
    base = srgb_to_base_linear(rgb01)
    return _render_base(base, look, adjust, rgb_u8.shape)


def _stock_look() -> dict:
    """A7C Standard 原厂链（用于 ARW 的“原图”显示，不含任何 look 调整）。"""
    return {
        "matrix": [int(v) for v in _STOCK_MATRIX_Q10.reshape(-1)],
        "gamma96": [int(round(v)) for v in _STOCK_GAMMA_CAL],
        "model_coef8": [int(v) for v in IDENTITY_COEF],
        "grid_enabled": False,
    }


def _arw_python_candidates() -> list[Path]:
    seen = set()
    out = []
    override = (os.environ.get("LUT_STUDIO_PYTHON", "").strip()
                or os.environ.get("LUT_PLATFORM_PYTHON", "").strip())
    cands = []
    if override:
        cands.append(Path(override))
    cands += [
        REPO_ROOT.parent / ".venv" / "Scripts" / "python.exe",
        REPO_ROOT / ".venv" / "Scripts" / "python.exe",
        REPO_ROOT.parent / ".venv" / "bin" / "python",
        Path(sys.executable),
    ]
    for p in cands:
        try:
            key = str(p.resolve()).lower()
        except Exception:
            key = str(p).lower()
        if key in seen or not p.exists():
            continue
        seen.add(key)
        out.append(p)
    return out


def _resize_linear(base: np.ndarray, max_side: int) -> np.ndarray:
    h, w = base.shape[:2]
    if max(h, w) <= max_side:
        return base
    scale = max_side / float(max(h, w))
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    chans = []
    for c in range(3):
        ch = np.asarray(base[..., c], dtype=np.float32)
        chans.append(np.asarray(
            Image.fromarray(ch, mode="F").resize((nw, nh), Image.LANCZOS),
            dtype=np.float32))
    return np.clip(np.stack(chans, axis=-1), 0.0, None)


def decode_arw_base_linear(image_bytes: bytes, max_side: int = 1100,
                           scale: int = 4, edit_cache: Path | None = None):
    """用带 rawpy 的解释器解码 ARW，返回 camera-linear 输入域数组。

    指定 edit_cache 时同时生成相机 Standard 显示链的 14-bit 渲染缓存，
    供 DCP 精训/预览目标口径使用。
    """
    worker = Path(__file__).with_name("arw_worker.py")
    tmp_root = REPO_ROOT / "tmp"
    try:
        tmp_root.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        raise ArwUnavailable(f"无法创建临时目录: {exc}") from exc
    workdir = Path(tempfile.mkdtemp(prefix="lut_arw_", dir=str(tmp_root)))
    arw_path = workdir / "input.ARW"
    out_path = workdir / "raw.npy"
    edit_out_path = workdir / "edit14.npy" if edit_cache is not None else None
    last_err = ""
    try:
        arw_path.write_bytes(image_bytes)
        for py in _arw_python_candidates():
            try:
                cmd = [str(py), str(worker), str(arw_path), str(out_path), str(scale)]
                if edit_out_path is not None:
                    cmd.append(str(edit_out_path))
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            except subprocess.TimeoutExpired:
                last_err = f"{py}: 解码超时"
                continue
            except Exception as exc:
                last_err = f"{py}: {exc}"
                continue
            if proc.returncode == 0 and out_path.exists():
                arr = np.asarray(np.load(str(out_path)), dtype=np.float32)
                if arr.ndim != 3 or arr.shape[2] != 3:
                    last_err = f"{py}: worker 输出形状异常 {arr.shape}"
                    continue
                orig_h, orig_w = arr.shape[:2]
                arr = _resize_linear(arr, max_side)
                if edit_out_path is not None:
                    if not edit_out_path.exists():
                        last_err = f"{py}: worker 未输出 Edit 渲染缓存"
                        continue
                    try:
                        edit14 = np.asarray(np.load(str(edit_out_path)), dtype=np.float32)
                        h, w = arr.shape[:2]
                        if edit14.shape[:2] != (h, w):
                            edit14 = _resize_linear(edit14, max_side)
                        if edit14.shape[:2] != (h, w):
                            last_err = f"{py}: Edit 渲染形状不匹配 {edit14.shape} vs {arr.shape}"
                            continue
                        edit_cache.parent.mkdir(parents=True, exist_ok=True)
                        tmp_edit = edit_cache.with_name(edit_cache.name + ".tmp.npy")
                        np.save(str(tmp_edit), np.clip(edit14, 0, 16383).astype(np.uint16))
                        os.replace(tmp_edit, edit_cache)
                    except Exception as exc:
                        last_err = f"{py}: 写入 Edit 渲染缓存失败 {exc}"
                        continue
                return arr, orig_w, orig_h
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            last_err = (detail[-1] if detail else f"{py}: worker 退出码 {proc.returncode}")
        raise ArwUnavailable(
            "ARW 预览需要带 rawpy 的 Python 环境（可用环境变量 LUT_STUDIO_PYTHON 指定虚拟环境）；"
            + (f"最近错误：{last_err}" if last_err else "未找到可用 Python 解释器"))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _png_bytes(arr: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG", compress_level=3)
    return buf.getvalue()


def _decode_image(image_bytes: bytes, max_side: int):
    try:
        img = Image.open(io.BytesIO(image_bytes))
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception as exc:
        raise RenderError(f"无法解析图片: {exc}") from exc
    orig_w, orig_h = img.size
    w, h = orig_w, orig_h
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        w, h = max(1, round(w * scale)), max(1, round(h * scale))
        img = img.resize((w, h), Image.LANCZOS)
    return np.asarray(img, dtype=np.uint8), w, h, orig_w, orig_h


def _look_defaults(look: dict) -> dict:
    return {
        "contrast": look.get("contrast", 0),
        "highlights": look.get("highlights", 0),
        "shadows": look.get("shadows", 0),
        "saturation": look.get("saturation", 0),
        "fade": look.get("fade", 0),
        "strength10": look.get("strength10", 10),
    }


def render_image_multi(image_bytes: bytes, looks: list[dict],
                       overrides: dict | None = None,
                       max_side: int = 1100, name: str = "",
                       arw_cache: Path | None = None) -> dict:
    """同一张图依次套用多个 look，返回原图与每个 look 的渲染/差异 PNG。"""
    if not looks:
        raise RenderError("缺少 look")
    is_arw = str(name or "").strip().lower().endswith(".arw")
    if is_arw:
        base, orig_w, orig_h = _load_or_decode_arw(image_bytes, arw_cache, max_side)
        h, w = base.shape[:2]
        before = _render_base(base, _stock_look(), _clamp_adjust({}), (h, w, 3))
        domain = "arw"
    else:
        before, w, h, orig_w, orig_h = _decode_image(image_bytes, max_side)
        base = srgb_to_base_linear(np.asarray(before, dtype=np.float64) / 255.0)
        domain = "jpg"
    items = []
    for look in looks:
        adjust = _clamp_adjust({**_look_defaults(look), **(overrides or {})})
        rendered = _render_base(base, look, adjust, before.shape)
        diff = np.clip(
            np.abs(rendered.astype(np.int16) - before.astype(np.int16)) * 4,
            0, 255).astype(np.uint8)
        items.append({
            "adjust": adjust,
            "rendered_png": _png_bytes(rendered),
            "diff_png": _png_bytes(diff),
        })
    return {
        "width": w,
        "height": h,
        "orig_width": orig_w,
        "orig_height": orig_h,
        "domain": domain,
        "before_png": _png_bytes(before),
        "items": items,
    }


def render_hd_png(image_bytes: bytes, look: dict, overrides: dict | None = None,
                  name: str = "", timeout: int = 300) -> dict:
    """按原分辨率渲染单个 Look，返回 PNG 字节与宽高。"""
    is_arw = str(name or "").strip().lower().endswith(".arw")
    worker = Path(__file__).with_name("hd_render_worker.py")
    tmp_root = REPO_ROOT / "tmp"
    try:
        tmp_root.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        raise RenderError(f"无法创建临时目录: {exc}") from exc
    workdir = Path(tempfile.mkdtemp(prefix="lut_hd_", dir=str(tmp_root)))
    inp = workdir / ("input.ARW" if is_arw else "input.img")
    out_png = workdir / "output.png"
    look_json = workdir / "look.json"
    overrides_json = workdir / "overrides.json"
    try:
        inp.write_bytes(image_bytes)
        look_payload = {
            k: look.get(k) for k in (
                "matrix", "gamma96", "model_coef8", "grid_enabled", "grid",
                "contrast", "highlights", "shadows", "saturation", "fade", "strength10",
            )
        }
        look_json.write_text(json.dumps(look_payload, ensure_ascii=False), encoding="utf-8")
        overrides_json.write_text(json.dumps(overrides or {}, ensure_ascii=False), encoding="utf-8")

        cands = _arw_python_candidates()
        if not is_arw:
            # 非 ARW 不依赖 rawpy，优先用当前解释器
            seen = {str(Path(sys.executable).resolve()).lower()}
            cands = [Path(sys.executable)] + [
                p for p in cands if str(p.resolve()).lower() not in seen
            ]
        last_err = ""
        for py in cands:
            try:
                cmd = [
                    str(py), str(worker), str(inp), str(out_png),
                    str(look_json), str(overrides_json), "1" if is_arw else "0",
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                last_err = f"{py}: 渲染超时"
                continue
            except Exception as exc:
                last_err = f"{py}: {exc}"
                continue
            if proc.returncode == 0 and out_png.exists():
                data = out_png.read_bytes()
                try:
                    with Image.open(io.BytesIO(data)) as im:
                        w, h = im.size
                except Exception as exc:
                    last_err = f"{py}: 输出图片无法解析 {exc}"
                    continue
                return {"png": data, "width": w, "height": h}
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            last_err = (detail[-1] if detail else f"{py}: worker 退出码 {proc.returncode}")
        msg = "高清渲染失败"
        if last_err:
            msg += f"：{last_err}"
        if is_arw:
            raise ArwUnavailable(msg + "（ARW 高清渲染需要带 rawpy 的 Python 环境）")
        raise RenderError(msg)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _load_or_decode_arw(image_bytes: bytes, cache_path: Path | None,
                        max_side: int = 1100, scale: int = 4):
    """优先读取预处理好的 ARW 线性域缓存；缺失时解码并写回缓存。"""
    if cache_path is not None and cache_path.is_file():
        try:
            z = np.load(str(cache_path))
            arr = np.asarray(z["arr"], dtype=np.float32)
            orig_w, orig_h = int(z["orig_w"]), int(z["orig_h"])
            if arr.ndim == 3 and arr.shape[2] == 3:
                return arr, orig_w, orig_h
        except Exception:
            pass
    base, orig_w, orig_h = decode_arw_base_linear(image_bytes, max_side, scale)
    if cache_path is not None:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = cache_path.with_name(cache_path.name + ".tmp.npz")
            np.savez(str(tmp_path), arr=np.asarray(base, dtype=np.float32),
                     orig_w=np.int64(orig_w), orig_h=np.int64(orig_h))
            os.replace(tmp_path, cache_path)
        except Exception:
            pass
    return base, orig_w, orig_h


def render_original(image_bytes: bytes, max_side: int = 1100, name: str = "",
                    arw_cache: Path | None = None) -> dict:
    """只解码原图（ARW 走相机线性域 + 原厂 Standard 链），不套任何 Look。"""
    is_arw = str(name or "").strip().lower().endswith(".arw")
    if is_arw:
        base, orig_w, orig_h = _load_or_decode_arw(image_bytes, arw_cache, max_side)
        h, w = base.shape[:2]
        before = _render_base(base, _stock_look(), _clamp_adjust({}), (h, w, 3))
        domain = "arw"
    else:
        before, w, h, orig_w, orig_h = _decode_image(image_bytes, max_side)
        domain = "jpg"
    return {
        "width": w,
        "height": h,
        "orig_width": orig_w,
        "orig_height": orig_h,
        "domain": domain,
        "before_png": _png_bytes(before),
    }


def render_image(image_bytes: bytes, look: dict, overrides: dict | None = None,
                 max_side: int = 1100, name: str = "") -> dict:
    """单 look 渲染（向后兼容包装）。"""
    res = render_image_multi(image_bytes, [look], overrides, max_side, name=name)
    item = res["items"][0]
    return {
        "width": res["width"],
        "height": res["height"],
        "orig_width": res["orig_width"],
        "orig_height": res["orig_height"],
        "domain": res["domain"],
        "adjust": item["adjust"],
        "before_png": res["before_png"],
        "rendered_png": item["rendered_png"],
        "diff_png": item["diff_png"],
    }
