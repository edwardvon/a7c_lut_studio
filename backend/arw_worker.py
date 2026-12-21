"""ARW 解码工作脚本（由平台服务器用带 rawpy + sony-look-bridge 的解释器调用）。

用法: python arw_worker.py <input.ARW> <output.npy> [scale]
输出 float32 数组 (h,w,3) = front_end_sony(...) / 16383，
即训练/replay 使用的白平衡相机线性输入域。
"""
import os
import sys
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _custom_lut_root() -> Path:
    """新项目独立存在；ARW 解码复用 a7c_custom_lut 的 edit_truth 与 sony-look-bridge。"""
    override = os.environ.get("A7C_CUSTOM_LUT_DIR", "").strip()
    if override:
        return Path(override)
    return PROJECT_ROOT.parent / "a7c_custom_lut"
# LibRaw flip -> np.rot90 次数（逆时针）：5=90° CCW, 6=90° CW, 3=180°
FLIP_ROT90 = {3: 2, 5: 1, 6: 3}


def _orientation(path: Path) -> int:
    try:
        import rawpy
        with rawpy.imread(str(path)) as raw:
            return int(raw.sizes.flip)
    except Exception:
        return 0


def main() -> int:
    arw_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    scale = int(sys.argv[3]) if len(sys.argv) > 3 else 4
    sys.path.insert(0, str(_custom_lut_root() / "new_training_v11"))
    import edit_truth as ET

    lin, look, _looks = ET.load(str(arw_path), style="Standard", scale=scale)
    arr = np.asarray(lin, dtype=np.float32) / np.float32(ET.FULL14)
    k = FLIP_ROT90.get(_orientation(arw_path), 0)
    if k:
        arr = np.ascontiguousarray(np.rot90(arr, k))
    np.save(str(out_path), arr)
    edit_out = sys.argv[4] if len(sys.argv) > 4 else ""
    if edit_out:
        # 相机 Edit 渲染（legacy 链）显示域 14-bit，用于 v17 DCP 精训目标口径
        edit = np.clip(np.asarray(look.render(lin), dtype=np.float64) / float(ET.FULL14), 0.0, 1.0)
        if k:
            edit = np.ascontiguousarray(np.rot90(edit, k))
        edit14 = np.clip(edit * float(ET.FULL14) + 0.5, 0, 16383).astype(np.uint16)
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
