"""ARW 解码工作脚本（由平台服务器用带 rawpy 的解释器调用）。

使用项目内置的 A7C 解码器（arw_decode.py），仅依赖 rawpy + numpy，
不依赖外部项目。

用法: python arw_worker.py <input.ARW> <output.npy> [scale] [edit_out.npy]
输出 float32 数组 (h,w,3) 为白平衡相机线性输入域（0..1）。
指定 edit_out 时额外输出相机 Standard 显示链的 14-bit 渲染缓存（用于 DCP 目标口径）。
"""
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import arw_decode as AD  # noqa: E402

# LibRaw flip -> np.rot90 次数（逆时针）：5=90° CCW, 6=90° CW, 3=180°
FLIP_ROT90 = {3: 2, 5: 1, 6: 3}


def main() -> int:
    arw_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    scale = int(sys.argv[3]) if len(sys.argv) > 3 else 4
    edit_out = sys.argv[4] if len(sys.argv) > 4 else ""

    lin = AD.decode_camera_linear(arw_path, scale=scale)
    arr = np.asarray(lin, dtype=np.float32) / np.float32(AD.FULL14)
    k = FLIP_ROT90.get(AD.orientation_flip(arw_path), 0)
    if k:
        arr = np.ascontiguousarray(np.rot90(arr, k))
    np.save(str(out_path), arr)

    if edit_out:
        import render as R
        look = R._stock_look()
        adjust = R._clamp_adjust({})
        rgb8 = R._render_base(arr, look, adjust, (arr.shape[0], arr.shape[1], 3))
        edit14 = np.clip(
            np.round(rgb8.astype(np.float32) * np.float32(16383.0 / 255.0)),
            0, 16383,
        ).astype(np.uint16)
        np.save(edit_out, edit14)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print(f"arw_worker: {exc}", file=sys.stderr)
        raise
