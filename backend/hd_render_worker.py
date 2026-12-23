"""高分辨率（原分辨率）单 Look 渲染工作脚本。

由服务端用合适的 Python 解释器启动，读入原图与 Look 参数，按原分辨率输出 PNG：
  - ARW：全分辨率相机线性域（双线性去马赛克），分块渲染
  - JPG/PNG：原始像素尺寸（按 EXIF 方向校正），分块渲染

用法: python hd_render_worker.py <input> <output.png> <look.json> <overrides.json> <is_arw 0/1>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import arw_decode as AD  # noqa: E402
import render as R  # noqa: E402

FLIP_ROT90 = {3: 2, 5: 1, 6: 3}
TILE = 768


def _render_tiles(get_base, h: int, w: int, look: dict, adjust: dict) -> np.ndarray:
    out = np.empty((h, w, 3), dtype=np.uint8)
    for y0 in range(0, h, TILE):
        y1 = min(y0 + TILE, h)
        for x0 in range(0, w, TILE):
            x1 = min(x0 + TILE, w)
            base = get_base(y0, y1, x0, x1)
            out[y0:y1, x0:x1] = R._render_base(
                base, look, adjust, (y1 - y0, x1 - x0, 3))
    return out


def main() -> int:
    inp = Path(sys.argv[1])
    out_png = Path(sys.argv[2])
    look = json.loads(Path(sys.argv[3]).read_text("utf-8"))
    overrides = json.loads(Path(sys.argv[4]).read_text("utf-8"))
    is_arw = bool(int(sys.argv[5]))
    adjust = R._clamp_adjust({**R._look_defaults(look), **overrides})

    if is_arw:
        rgb14, flip = AD.decode_camera_linear_hd(inp)
        k = FLIP_ROT90.get(flip, 0)
        if k:
            rgb14 = np.rot90(rgb14, k)
        h, w = rgb14.shape[:2]

        def get_base(y0, y1, x0, x1):
            return rgb14[y0:y1, x0:x1].astype(np.float64) / AD.FULL14
    else:
        with Image.open(inp) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            arr = np.asarray(im, dtype=np.uint8)
        h, w = arr.shape[:2]

        def get_base(y0, y1, x0, x1):
            tile01 = arr[y0:y1, x0:x1].astype(np.float64) / 255.0
            return R.srgb_to_base_linear(tile01)

    rendered = _render_tiles(get_base, h, w, look, adjust)
    Image.fromarray(rendered, mode="RGB").save(out_png, format="PNG", compress_level=3)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print(f"hd_render_worker: {exc}", file=sys.stderr)
        raise
