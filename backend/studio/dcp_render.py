"""DCP 渲染器（从 new_training_v11/pipeline/dcp.py 蒸馏，仅保留渲染所需部分）。

与训练管线的差异：
- 不依赖 scipy：ProfileToneCurve 使用本项目内的自然三次样条实现；
- 复用 studio.dcp 的 TIFF 标签解析，避免重复解析代码；
- 只实现预览/后续训练需要的 portable look 渲染（HueSatMap / LookTable / ProfileToneCurve）。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .dcp import ILLUMINANT_KELVIN, parse_dcp_tags

PROPHOTO_TO_SRGB = np.array([
    [2.03419304, -0.72742007, -0.30676621],
    [-0.22882779, 1.23175049, -0.00292270],
    [-0.00856542, -0.15327260, 1.16183802],
], dtype=np.float64)
SRGB_TO_PROPHOTO = np.linalg.inv(PROPHOTO_TO_SRGB)

D50_WHITE = np.array([0.96422, 1.0, 0.82521], dtype=np.float64)
PROPHOTO_TO_XYZ_D50 = np.array([
    [0.7976749, 0.1351917, 0.0313534],
    [0.2880402, 0.7118741, 0.0000857],
    [0.0, 0.0, 0.8252100],
], dtype=np.float64)
XYZ_TO_PROPHOTO_D50 = np.linalg.inv(PROPHOTO_TO_XYZ_D50)


def srgb_decode(rgb: np.ndarray) -> np.ndarray:
    x = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def srgb_encode(linear: np.ndarray) -> np.ndarray:
    x = np.clip(np.asarray(linear, dtype=np.float64), 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92,
                    1.055 * np.power(np.maximum(x, 0.0), 1.0 / 2.4) - 0.055)


def rgb_to_hsv(rgb: np.ndarray) -> np.ndarray:
    rgb = np.atleast_2d(np.asarray(rgb, dtype=np.float64))
    r, g, b = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    diff = mx - mn
    h = np.zeros_like(mx)
    nz = diff > 1e-12
    mask_r = nz & (mx == r)
    mask_g = nz & (~mask_r) & (mx == g)
    mask_b = nz & (~mask_r) & (~mask_g)
    h[mask_r] = (60.0 * ((g[mask_r] - b[mask_r]) / diff[mask_r])) % 360.0
    h[mask_g] = (60.0 * ((b[mask_g] - r[mask_g]) / diff[mask_g]) + 120.0) % 360.0
    h[mask_b] = (60.0 * ((r[mask_b] - g[mask_b]) / diff[mask_b]) + 240.0) % 360.0
    s = np.divide(diff, mx, out=np.zeros_like(mx), where=mx > 1e-12)
    return np.column_stack((h, s, mx))


def hsv_to_rgb(hsv: np.ndarray) -> np.ndarray:
    hsv = np.atleast_2d(np.asarray(hsv, dtype=np.float64))
    h = np.mod(hsv[:, 0], 360.0) / 60.0
    s = np.clip(hsv[:, 1], 0.0, 1.0)
    v = np.clip(hsv[:, 2], 0.0, 1.0)
    c = v * s
    x = c * (1.0 - np.abs(np.mod(h, 2.0) - 1.0))
    m = v - c
    sector = np.floor(h).astype(int) % 6
    r = np.select([sector == 0, sector == 1, sector == 2, sector == 3, sector == 4, sector == 5],
                  [c, x, 0.0, 0.0, x, c]) + m
    g = np.select([sector == 0, sector == 1, sector == 2, sector == 3, sector == 4, sector == 5],
                  [x, c, c, x, 0.0, 0.0]) + m
    b = np.select([sector == 0, sector == 1, sector == 2, sector == 3, sector == 4, sector == 5],
                  [0.0, 0.0, x, c, c, x]) + m
    return np.column_stack((r, g, b))


class NaturalSpline:
    """自然三次样条（替代 scipy.interpolate.CubicSpline，行为与 bc_type='natural' 一致）。"""

    def __init__(self, x: np.ndarray, y: np.ndarray):
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        n = len(x)
        h = np.diff(x)
        self.x, self.y, self.h = x, y, h
        self.m = np.zeros(n, dtype=np.float64)
        if n > 2:
            size = n - 2
            mat = np.zeros((size, size), dtype=np.float64)
            rhs = np.zeros(size, dtype=np.float64)
            for i in range(1, n - 1):
                row = i - 1
                mat[row, row] = 2.0 * (h[i - 1] + h[i])
                if row > 0:
                    mat[row, row - 1] = h[i - 1]
                if row < size - 1:
                    mat[row, row + 1] = h[i]
                rhs[row] = 6.0 * ((y[i + 1] - y[i]) / h[i] - (y[i] - y[i - 1]) / h[i - 1])
            self.m[1:-1] = np.linalg.solve(mat, rhs)

    def __call__(self, q: np.ndarray) -> np.ndarray:
        q = np.asarray(q, dtype=np.float64)
        x, y, h, m = self.x, self.y, self.h, self.m
        idx = np.clip(np.searchsorted(x, q, side="right") - 1, 0, len(x) - 2)
        x0, x1 = x[idx], x[idx + 1]
        hh = h[idx]
        a = (x1 - q) / hh
        b = (q - x0) / hh
        return (a * y[idx] + b * y[idx + 1]
                + ((a ** 3 - a) * m[idx] + (b ** 3 - b) * m[idx + 1]) * (hh * hh) / 6.0)


class HueSatTable:
    def __init__(self, dims, data: np.ndarray, encoding: int):
        nh, ns, nv = map(int, dims)
        if (not 1 <= nh <= 360 or not 2 <= ns <= 256 or not 1 <= nv <= 256
                or data.size != nh * ns * nv * 3 or encoding not in (0, 1)):
            raise ValueError("unsupported DCP hue/saturation table shape or encoding")
        data = np.array(data, np.float64, copy=True)
        bad = ~np.isfinite(data)
        if bad.any():
            data[bad] = np.where(np.arange(data.size)[bad] % 3 == 0, 0.0, 1.0)
        if np.any(data[1::3] < 0) or np.any(data[2::3] < 0):
            raise ValueError("invalid DCP hue/saturation samples")
        self.dims = (nh, ns, nv)
        self.data = data.reshape(nv, nh, ns, 3)
        self.encoding = int(encoding)

    def apply(self, rgb: np.ndarray, chunk: int = 120000) -> np.ndarray:
        rgb = np.asarray(rgb, dtype=np.float64).reshape(-1, 3)
        out = np.empty_like(rgb)
        nh, ns, nv = self.dims
        for start in range(0, len(rgb), chunk):
            part = rgb[start:start + chunk]
            work = srgb_encode(np.clip(part, 0.0, 1.0)) if self.encoding else np.clip(part, 0.0, 1.0)
            h, s, v = rgb_to_hsv(work).T
            coords = np.array([h * nh / 360.0, s * (ns - 1), v * (nv - 1)])
            lower = np.minimum(np.floor(coords).astype(int),
                               [[nh - 1], [ns - 2], [max(0, nv - 2)]])
            hi, si, vi = lower
            hf, sf, vf = coords - lower
            delta = np.zeros_like(work)
            for dh, wh in ((0, 1.0 - hf), (1, hf)):
                for ds, ws in ((0, 1.0 - sf), (1, sf)):
                    for dv, wv in (((0, 1.0 - vf), (1, vf)) if nv > 1 else ((0, 1.0),)):
                        delta += self.data[vi + dv, (hi + dh) % nh, si + ds] * (wh * ws * wv)[:, None]
            res = hsv_to_rgb(np.column_stack((
                (h + delta[:, 0]) % 360.0,
                np.clip(s * delta[:, 1], 0.0, 1.0),
                np.clip(v * delta[:, 2], 0.0, 1.0),
            )))
            out[start:start + chunk] = srgb_decode(res) if self.encoding else res
        return out


class DcpProfile:
    def __init__(self, path: str | Path, kelvin: float = 5200.0):
        path = Path(path)
        self.name = path.stem
        self.sha256 = ""
        raw = path.read_bytes()
        self._parse(raw, path, kelvin)

    @classmethod
    def from_bytes(cls, raw: bytes, filename: str, kelvin: float = 5200.0) -> "DcpProfile":
        obj = cls.__new__(cls)
        obj.name = Path(filename).stem
        obj.sha256 = ""
        obj._parse(raw, Path(filename), kelvin)
        return obj

    def _parse(self, raw: bytes, path: Path, kelvin: float):
        endian, tags = parse_dcp_tags(raw)
        from .dcp import DcpError

        def value(tag: int, dtype: str) -> np.ndarray:
            kind, _, data = tags[tag]
            if kind != {"u2": 3, "u4": 4, "f4": 11}[dtype]:
                raise DcpError(f"unexpected DCP data type for tag {tag}")
            return np.frombuffer(data, dtype=endian + dtype).astype(np.float64)

        def text(tag: int) -> str:
            return tags.get(tag, (0, 0, b""))[2].rstrip(b"\0").decode("utf-8", errors="replace")

        def encoding(tag: int) -> int:
            return int(value(tag, "u4")[0]) if tag in tags else 0

        def srational(tag: int) -> np.ndarray:
            kind, num, data = tags[tag]
            if kind != 10:
                raise DcpError(f"unexpected DCP data type for tag {tag}")
            pairs = np.frombuffer(data, dtype=endian + "i4").astype(np.float64).reshape(-1, 2)
            if np.any(pairs[:, 1] == 0):
                raise DcpError(f"zero denominator in DCP tag {tag}")
            return pairs[:, 0] / pairs[:, 1]

        self.profile_name = text(50936) or path.stem
        self.baseline_exposure_offset = 0.0
        if 51109 in tags and tags[51109][0] == 10 and len(tags[51109][2]) >= 8:
            num, den = struct_unpack_rational(tags[51109][2], endian)
            if den != 0:
                self.baseline_exposure_offset = float(num) / float(den)
        self.light_weight = None
        if 50778 in tags and 50779 in tags:
            light_a = ILLUMINANT_KELVIN.get(int(value(50778, "u2")[0]))
            light_b = ILLUMINANT_KELVIN.get(int(value(50779, "u2")[0]))
            if light_a is not None and light_b is not None and light_a != light_b:
                self.light_weight = float(np.clip(
                    (1.0 / kelvin - 1.0 / light_a) / (1.0 / light_b - 1.0 / light_a), 0.0, 1.0))

        self.look = None
        self.hue_sat = None
        self.map_weight = None
        if 50981 in tags or 50982 in tags:
            self.look = HueSatTable(value(50981, "u4"), value(50982, "f4"), encoding(51108))
        if 52537 in tags:
            raise DcpError("third illuminant hue/saturation maps are not supported")
        if 50937 in tags or 50938 in tags or 50939 in tags:
            dims = value(50937, "u4")
            samples = value(50938, "f4")
            if 50939 in tags:
                second = value(50939, "f4")
                if samples.shape != second.shape:
                    raise DcpError("DCP illuminant tables have different shapes")
                if self.light_weight is None:
                    raise DcpError("unsupported DCP dual-illuminant pair")
                self.map_weight = self.light_weight
                samples = samples * (1.0 - self.map_weight) + second * self.map_weight
            self.hue_sat = HueSatTable(dims, samples, encoding(51107))

        self.curve = value(50940, "f4").reshape(-1, 2) if 50940 in tags else None
        if self.curve is not None:
            x, y = self.curve.T
            if (len(x) < 2 or not np.isfinite(self.curve).all() or np.any(np.diff(x) <= 0)
                    or not np.allclose(self.curve[[0, -1]], [[0, 0], [1, 1]], atol=1e-4)
                    or np.any((y < 0) | (y > 1))):
                raise DcpError("invalid DCP tone curve")
            self.spline = NaturalSpline(x, y)
        if self.look is None and self.hue_sat is None and self.curve is None:
            raise DcpError("no portable DCP rendering stages found")

    def render(self, linear_prophoto: np.ndarray, ev: float = 0.0,
               apply_tone: bool = True) -> np.ndarray:
        shape = np.asarray(linear_prophoto).shape
        rgb = np.asarray(linear_prophoto, dtype=np.float64).reshape(-1, 3)
        if self.hue_sat is not None:
            rgb = self.hue_sat.apply(rgb)
        rgb = np.clip(rgb * (2.0 ** (ev + self.baseline_exposure_offset)), 0.0, 1.0)
        if self.look is not None:
            rgb = self.look.apply(rgb)
        if self.curve is not None and apply_tone:
            rgb = np.clip(self.spline(np.clip(rgb, 0.0, 1.0)), 0.0, 1.0)
        out = np.clip(srgb_encode(rgb @ PROPHOTO_TO_SRGB.T), 0.0, 1.0)
        return out.reshape(shape)

    def render_camera(self, camera01: np.ndarray, use_color_matrix: bool = False,
                      apply_tone: bool = True) -> np.ndarray:
        cam = np.clip(np.asarray(camera01, dtype=np.float64), 0.0, 1.0)
        if use_color_matrix:
            raise ValueError("DCP camera ColorMatrix rendering is not available in preview")
        return self.render(cam, ev=0.0, apply_tone=apply_tone)


def struct_unpack_rational(payload: bytes, endian: str) -> tuple[int, int]:
    import struct
    return struct.unpack(endian + "ii", payload[:8])
