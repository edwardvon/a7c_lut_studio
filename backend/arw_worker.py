"""ARW 解码工作脚本（由平台服务器用带 rawpy 的解释器调用）。

上游解码模块不入库，由环境变量 LUT_STUDIO_UPSTREAM_DIR 或本地配置
data/studio/arw_worker.json（字段：upstream_dir / sys_path / module）指定。

用法: python arw_worker.py <input.ARW> <output.npy> [scale]
输出 float32 数组 (h,w,3) 为白平衡相机线性输入域（0..1）。
"""
import importlib
import json
import os
import sys
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _local_config() -> dict:
    path = PROJECT_ROOT / "data" / "studio" / "arw_worker.json"
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _upstream_root() -> Path:
    override = os.environ.get("LUT_STUDIO_UPSTREAM_DIR", "").strip()
    if override:
        return Path(override)
    raw = str(_local_config().get("upstream_dir") or "").strip()
    if raw:
        return Path(raw)
    raise RuntimeError(
        "未配置 ARW 解码上游目录：请设置 LUT_STUDIO_UPSTREAM_DIR 或 data/studio/arw_worker.json")


def _load_upstream_module():
    cfg = _local_config()
    module_name = str(cfg.get("module") or "").strip()
    if not module_name:
        raise RuntimeError("未配置 ARW 解码模块：请在 data/studio/arw_worker.json 指定 module")
    rel = str(cfg.get("sys_path") or "").strip()
    root = _upstream_root()
    sys.path.insert(0, str(root / rel) if rel else str(root))
    return importlib.import_module(module_name)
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
    ET = _load_upstream_module()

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
