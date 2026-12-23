"""A7C ARW 相机线性域解码（独立实现，仅依赖 rawpy + numpy）。

流程：
  ARW（rawpy 取可见 CFA 原始像素）
    → 解密 Sony SR2SubIFD，读取黑电平 / 白平衡 / 缩放系数
    → 与相机前端一致的逐像素缩放（黑电平扣除、白平衡增益、0x7311 缩放）
    → s×s CFA 块平均成 RGB 三分量（白平衡后的相机线性域，14-bit 标度）
输入域与训练/回放一致：输出为 14-bit 标度线性值（未除 16383）。
"""
from __future__ import annotations

import math
import struct
from functools import lru_cache
from pathlib import Path

import numpy as np

FULL14 = 16383.0
SCALE_2_19 = 1.9073486328125e-06

# Sony 默认裁切区域（与相机输出对齐；超出可见区域时按实际边界截断）
CROP_TOP = 8
CROP_LEFT = 12
CROP_HEIGHT = 4672
CROP_WIDTH = 7008

_TYPES = {
    1: ("B", 1), 2: ("s", 1), 3: ("H", 2), 4: ("I", 4), 5: ("II", 8),
    6: ("b", 1), 7: ("B", 1), 8: ("h", 2), 9: ("i", 4), 10: ("ii", 8),
    11: ("f", 4), 12: ("d", 8), 13: ("I", 4),
}

_DEV_SIG = (struct.pack("<H", 3) + struct.pack("<HHII", 0xD000, 4, 1, 1)
            + struct.pack("<HHI", 0xD001, 4, 2))

WB_MODE, WB_TEMPERATURE, WB_TINT, RB_FACTOR = 0x8002, 0x8013, 0x8014, 0x8015
EXPOSURE = 0x8018


def _read_ifd(buf: bytes, off: int, base: int = 0) -> dict:
    n = struct.unpack_from("<H", buf, off - base)[0]
    out = {}
    for i in range(n):
        tag, typ, cnt, raw = struct.unpack_from("<HHI4s", buf, off - base + 2 + 12 * i)
        fmt, size = _TYPES.get(typ, ("B", 1))
        total = size * cnt
        data = raw[:total] if total <= 4 else buf[struct.unpack("<I", raw)[0] - base:
                                                         struct.unpack("<I", raw)[0] - base + total]
        if typ == 2:
            val = data.split(b"\0")[0].decode("latin-1")
        elif typ in (5, 10):
            val = list(struct.unpack("<%d%s" % (2 * cnt, fmt[0]), data))
        else:
            val = list(struct.unpack("<%d%s" % (cnt, fmt), data))
        out[tag] = (typ, val, raw)
    return out


def _decrypt_sr2(block: bytes, key: int) -> bytes:
    pad = [0] * 128
    for p in range(4):
        key = (key * 48828125 + 1) & 0xFFFFFFFF
        pad[p] = key
    pad[3] = ((pad[3] << 1) | ((pad[0] ^ pad[2]) >> 31)) & 0xFFFFFFFF
    for p in range(4, 127):
        pad[p] = (((pad[p - 4] ^ pad[p - 2]) << 1) | ((pad[p - 3] ^ pad[p - 1]) >> 31)) & 0xFFFFFFFF
    pad = [int.from_bytes(v.to_bytes(4, "little"), "big") for v in pad]
    words = list(struct.unpack("<%dI" % (len(block) // 4), block[:len(block) // 4 * 4]))
    p = 127
    for i in range(len(words)):
        pad[p & 127] = pad[(p + 1) & 127] ^ pad[(p + 65) & 127]
        words[i] ^= pad[p & 127]
        p += 1
    return struct.pack("<%dI" % len(words), *words) + block[len(words) * 4:]


@lru_cache(maxsize=2)
def _arw_tags_cached(key: tuple[str, int, int]) -> dict:
    path = key[0]
    data = Path(path).read_bytes()
    if data[:2] != b"II":
        raise ValueError("不是小端 TIFF/ARW 文件")
    ifd0 = _read_ifd(data, struct.unpack_from("<I", data, 4)[0])
    priv = struct.unpack("<I", ifd0[0xC634][2])[0]
    sr2p = _read_ifd(data, priv)
    off, length = sr2p[0x7200][1][0], sr2p[0x7201][1][0]
    key_int = struct.unpack("<I", sr2p[0x7221][2])[0]
    block = _decrypt_sr2(data[off:off + length], key_int)
    sub = _read_ifd(block, off, base=off)
    return {f"0x{k:04x}": _fmt(*sub[k][:2]) for k in sorted(sub)}


def _fmt(typ: int, val):
    if typ == 7:
        return "base64:" + __import__("base64").b64encode(bytes(val)).decode()
    if typ == 2:
        return val
    return val[0] if len(val) == 1 else " ".join(str(v) for v in val)


def _arw_tags(path: Path) -> dict:
    st = path.stat()
    return _arw_tags_cached((str(path.resolve()), st.st_mtime_ns, st.st_size))


def _ints(s) -> list[int]:
    return [int(v) for v in str(s).split()]


# ---------------- 白平衡 ----------------

def _short(v: int) -> int:
    v = int(v) & 0xFFFF
    return v - 0x10000 if v >= 0x8000 else v


def _interp_wb(kelvin, table):
    k = float(kelvin)
    if k < 3200.0:
        lo, hi = table[0], table[1]
        d = k * 0.0014285714285714286 - 3.5714285714285716
    elif k < 4500.0:
        lo, hi = table[1], table[2]
        d = k * 0.0007692307692307692 - 2.4615384615384617
    elif k < 6000.0:
        lo, hi = table[2], table[3]
        d = k * 0.0006666666666666666 - 3.0
    elif k < 8500.0:
        lo, hi = table[3], table[4]
        d = k * 0.0004 - 2.4
    else:
        lo, hi = table[4], table[3]
        d = k * 0.0004 - 3.4
        return tuple(_short(int(float(a) + float(a - b) * d)) for a, b in zip(lo[1:], hi[1:]))
    return tuple(_short(int(float(a) + float(b - a) * d)) for a, b in zip(lo[1:], hi[1:]))


def _cct_from_red(r, table):
    R = [t[1] for t in table]
    if r < R[0]:
        den = R[1] - R[0]
        return 2500 - int((float(R[0] - r) * 700.0) / den) if den else 2500
    if r < R[1]:
        den = R[1] - R[0]
        return int((float(r - R[0]) * 700.0) / den) + 2500 if den else 3200
    if r < R[2]:
        den = R[2] - R[1]
        return int((float(r - R[1]) * 1300.0) / den) + 3200 if den else 4500
    if r < R[3]:
        den = R[3] - R[2]
        return int((float(r - R[2]) * 1500.0) / den) + 4500 if den else 6000
    if r < R[4]:
        den = R[4] - R[3]
        return int((float(r - R[3]) * 2500.0) / den) + 6000 if den else 8500
    den = R[4] - R[3]
    return int((float(r - R[4]) * 2500.0) / den) + 8500 if den else 8500


def _apply_tint(gains, cct, tint, table):
    if cct < 3200:
        lo, hi, scale = table[0], table[1], 0.0014285714285714286
    elif cct < 4500:
        lo, hi, scale = table[1], table[2], 0.0007692307692307692
    elif cct < 6000:
        lo, hi, scale = table[2], table[3], 0.0006666666666666666
    else:
        lo, hi, scale = table[3], table[4], 0.0004
    d = float(tint) * scale
    return tuple(_short(g + _short(int(d * float(h - l)))) for g, l, h in zip(gains, lo[1:], hi[1:]))


def _wb_temperature_table(tags: dict):
    get = lambda t: _ints(tags[f"0x{t:04x}"])
    return [(2500, *get(0x782D)), (3200, *get(0x782C)), (4500, *get(0x7824)),
            (6000, *get(0x782B)), (8500, *get(0x782A))]


def _wb_presets(tags: dict):
    out = []
    for t in (0x7820, 0x7821, 0x7825, 0x7826, 0x7828, 0x7827, 0x7829, 0x7822, 0x7823):
        out.append(tuple(_ints(tags[f"0x{t:04x}"])))
    return out


def _wb_gains(levels_rggb, tags: dict, k_7809: int, *, mode: int = 1,
              temperature: int = 6000, tint: int = 0, exposure: int = 0,
              rb_factor: int = 0) -> tuple[int, int, int, int]:
    r, g, _, b = (int(v) for v in levels_rggb)
    temp_table = presets = None
    if mode == 1:
        cur = (r, g, b)
    elif mode == 2:
        temp_table = _wb_temperature_table(tags)
        cur = _interp_wb(temperature, temp_table)
    elif 4 <= mode <= 0xC:
        presets = _wb_presets(tags)
        cur = tuple(int(v) for v in presets[mode - 4])
    else:
        # 自定义/取色器白平衡在普通预览场景极少出现，回退到机内设定值
        cur = (r, g, b)
    if tint and mode not in (2, 3):
        if temp_table is None:
            temp_table = _wb_temperature_table(tags)
        cur = _apply_tint(cur, _cct_from_red(cur[0], temp_table), tint, temp_table)
    gains = (cur[0], cur[1], cur[1], cur[2])
    d0 = float(np.float32(k_7809)) * 0.00390625 * float(np.exp2(float(exposure) / 300.0))
    out = [_short(int(d0 * v)) for v in gains]
    e = float(np.exp2(abs(float(rb_factor)) * 0.01 * 0.6780719051126377))
    f = e if rb_factor >= 0 else 2.0 - e
    for i in (0, 3):
        out[i] = _short(int(f * int(d0 * gains[i])))
    return tuple(out)


# ---------------- 内嵌 develop 设置（Edit 保存的 ARW） ----------------

def _ifd_settings(data: bytes, base: int, off: int) -> dict:
    start = base + off
    n = struct.unpack_from("<H", data, start)[0]
    if n > 200:
        raise ValueError("develop settings IFD 异常")
    out = {}
    for i in range(n):
        tag, typ, cnt, val = struct.unpack_from("<HHII", data, start + 2 + 12 * i)
        fmt, size = _TYPES.get(typ, ("B", 1))
        total = size * cnt
        if total <= 4:
            raw = struct.pack("<I", val)[:total]
        else:
            raw = data[start + val:start + val + total]
        if typ == 2:
            out[tag] = raw.split(b"\0")[0].decode("latin-1")
        elif typ in (5, 10):
            out[tag] = struct.unpack("<%d%s" % (2 * cnt, fmt[0]), raw)
        else:
            vals = struct.unpack("<%d%s" % (cnt, fmt), raw)
            out[tag] = vals[0] if cnt == 1 else vals
    return out


def _read_develop_settings(path: Path) -> dict:
    """读取 Edit 保存的 ARW 末尾 develop 设置块（原始相机 ARW 返回 {}）。"""
    data = path.read_bytes()
    pos = len(data)
    while True:
        pos = data.rfind(_DEV_SIG, 0, pos)
        if pos < 0:
            return {}
        try:
            off2 = struct.unpack_from("<I", data, pos + 22)[0]
            cur, init = struct.unpack_from("<2I", data, pos + off2)
            if 0 < cur < len(data) - pos and 0 < init < len(data) - pos:
                cam = _ifd_settings(data, pos, cur)
                edit = _ifd_settings(data, pos, init)
                return edit if edit else cam
        except (struct.error, IndexError, ValueError):
            continue


# ---------------- 像素级前端 ----------------

def _itp_scale(raw: np.ndarray, black: list[int], gains: tuple[int, int, int, int],
               scale_7311: int) -> np.ndarray:
    # rawpy 的可见区按 RGGB 物理位置排布：R G / G B
    idx = np.empty(raw.shape, np.int64)
    for y in range(2):
        for x in range(2):
            idx[y::2, x::2] = x | (y << 1)
    f17 = np.float32(np.float32(scale_7311) * np.float32(3.0517578e-05))
    k = np.array([np.float32(f17 * np.float32(g)) for g in gains], np.float32)
    d = (raw - np.asarray(black, np.int64)[idx]).astype(np.float32)
    return ((k[idx] * np.float32(0.0625)).astype(np.float32) * d).astype(np.float32)


def _block_average(cfa: np.ndarray, s: int, colors=((0, 1), (1, 2))) -> np.ndarray:
    if s % 2:
        raise ValueError("scale 必须为偶数")
    h, w = cfa.shape[0] // s * s, cfa.shape[1] // s * s
    out = np.zeros((h // s, w // s, 3))
    cnt = np.zeros(3)
    for y in range(2):
        for x in range(2):
            c = colors[y][x]
            sub = cfa[y:h:2, x:w:2].astype(np.float64)
            out[..., c] += sub.reshape(h // s, s // 2, w // s, s // 2).mean(axis=(1, 3))
            cnt[c] += 1
    return out / cnt


def decode_camera_linear(path: str | Path, scale: int = 4) -> np.ndarray:
    """解码 ARW 为相机线性域数组（float64，14-bit 标度），形状 (H/scale, W/scale, 3)。"""
    import rawpy

    path = Path(path)
    tags = _arw_tags(path)
    st = _read_develop_settings(path)
    black = _ints(tags["0x7310"])
    levels = _ints(tags["0x7313"])
    k7809 = int(tags.get("0x7809", 256))
    s7311 = int(tags["0x7311"])
    mode = int(st.get(WB_MODE, 1))
    temperature = int(st.get(WB_TEMPERATURE, 6000))
    tint = int(st.get(WB_TINT, 0))
    exposure = int(st.get(EXPOSURE, 0))
    rb_factor = int(st.get(RB_FACTOR, 0))
    gains = _wb_gains(levels, tags, k7809, mode=mode, temperature=temperature,
                      tint=tint, exposure=exposure, rb_factor=rb_factor)

    with rawpy.imread(str(path)) as r:
        if r.raw_pattern.tolist() != [[0, 1], [3, 2]] or r.color_desc != b"RGBG":
            raise ValueError("仅支持 RGGB（RGBG）CFA 排布的索尼 ARW")
        raw = r.raw_image_visible[
            CROP_TOP:CROP_TOP + CROP_HEIGHT,
            CROP_LEFT:CROP_LEFT + CROP_WIDTH,
        ]
        cfa = _itp_scale(np.asarray(raw), black, gains, s7311)
    return _block_average(cfa, scale) - 0.5


def _avg_h_right(sub):
    """偶数行 R 格点 → 奇数行（横向相邻格点平均，右边界复制）。"""
    p = np.concatenate([sub, sub[:, -1:]], axis=1)
    return (p[:, :-1] + p[:, 1:]) * np.float32(0.5)


def _avg_h_left(sub):
    p = np.concatenate([sub[:, :1], sub], axis=1)
    return (p[:, :-1] + p[:, 1:]) * np.float32(0.5)


def _avg_v_down(sub):
    p = np.concatenate([sub, sub[-1:, :]], axis=0)
    return (p[:-1, :] + p[1:, :]) * np.float32(0.5)


def _avg_v_up(sub):
    p = np.concatenate([sub[:1, :], sub], axis=0)
    return (p[:-1, :] + p[1:, :]) * np.float32(0.5)


def _avg_diag_down_right(sub):
    p = np.concatenate([sub, sub[-1:, :]], axis=0)
    p = np.concatenate([p, p[:, -1:]], axis=1)
    return (p[:-1, :-1] + p[:-1, 1:] + p[1:, :-1] + p[1:, 1:]) * np.float32(0.25)


def _avg_diag_up_left(sub):
    p = np.concatenate([sub[:1, :], sub], axis=0)
    p = np.concatenate([p[:, :1], p], axis=1)
    return (p[:-1, :-1] + p[:-1, 1:] + p[1:, :-1] + p[1:, 1:]) * np.float32(0.25)


def _demosaic_rggb(cfa: np.ndarray) -> np.ndarray:
    """RGGB CFA → 全分辨率相机线性 RGB（float32，14-bit 标度，双线性插值）。"""
    h, w = cfa.shape
    h -= h & 1
    w -= w & 1
    cfa = cfa[:h, :w]
    r00 = cfa[0::2, 0::2]
    g01 = cfa[0::2, 1::2]
    g10 = cfa[1::2, 0::2]
    b11 = cfa[1::2, 1::2]

    out = np.empty((h, w, 3), dtype=np.float32)
    # R（R 格点在偶数行/偶数列）
    out[0::2, 0::2, 0] = r00
    out[0::2, 1::2, 0] = _avg_h_right(r00)
    out[1::2, 0::2, 0] = _avg_v_down(r00)
    out[1::2, 1::2, 0] = _avg_diag_down_right(r00)
    # B（B 格点在奇数行/奇数列）
    out[1::2, 1::2, 2] = b11
    out[0::2, 1::2, 2] = _avg_v_up(b11)
    out[1::2, 0::2, 2] = _avg_h_left(b11)
    out[0::2, 0::2, 2] = _avg_diag_up_left(b11)
    # G（G 格点在偶数行/奇数列与奇数行/偶数列）
    out[0::2, 1::2, 1] = g01
    out[1::2, 0::2, 1] = g10
    g_left = np.concatenate([g01[:, :1], g01[:, :-1]], axis=1)
    g_up = np.concatenate([g10[:1, :], g10[:-1, :]], axis=0)
    out[0::2, 0::2, 1] = (g_left + g01 + g_up + g10) * np.float32(0.25)
    g_right = np.concatenate([g10[:, 1:], g10[:, -1:]], axis=1)
    g_down = np.concatenate([g01[1:, :], g01[-1:, :]], axis=0)
    out[1::2, 1::2, 1] = (g10 + g_right + g01 + g_down) * np.float32(0.25)
    return out


def decode_camera_linear_hd(path: str | Path) -> tuple[np.ndarray, int]:
    """全分辨率 ARW 解码：返回 (相机线性 RGB float32 14-bit 标度, LibRaw flip)。"""
    import rawpy

    path = Path(path)
    tags = _arw_tags(path)
    st = _read_develop_settings(path)
    black = _ints(tags["0x7310"])
    levels = _ints(tags["0x7313"])
    k7809 = int(tags.get("0x7809", 256))
    s7311 = int(tags["0x7311"])
    gains = _wb_gains(
        levels, tags, k7809,
        mode=int(st.get(WB_MODE, 1)),
        temperature=int(st.get(WB_TEMPERATURE, 6000)),
        tint=int(st.get(WB_TINT, 0)),
        exposure=int(st.get(EXPOSURE, 0)),
        rb_factor=int(st.get(RB_FACTOR, 0)),
    )
    with rawpy.imread(str(path)) as r:
        if r.raw_pattern.tolist() != [[0, 1], [3, 2]] or r.color_desc != b"RGBG":
            raise ValueError("仅支持 RGGB（RGBG）CFA 排布的索尼 ARW")
        flip = int(r.sizes.flip)
        raw = r.raw_image_visible[
            CROP_TOP:CROP_TOP + CROP_HEIGHT,
            CROP_LEFT:CROP_LEFT + CROP_WIDTH,
        ]
        cfa = _itp_scale(np.asarray(raw), black, gains, s7311)
    return _demosaic_rggb(cfa), flip


def orientation_flip(path: str | Path) -> int:
    import rawpy
    with rawpy.imread(str(path)) as r:
        return int(r.sizes.flip)
