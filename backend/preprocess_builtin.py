#!/usr/bin/env python3
"""预处理 assets/ 下的内置 RAW（*.arw），生成 assets/previews/ 内容：

  <id>_preview.png        解码后的原图预览（相机线性域 + 原厂 Standard 链）
  <id>_preview.json       尺寸/域等元数据
  <id>_raw_linear.npz     线性域数组缓存（渲染 Look 时复用，无需重复解码）

用法：
  python backend/preprocess_builtin.py [--force]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import server as SRV  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="预处理内置 RAW 预览图")
    ap.add_argument("--force", action="store_true", help="忽略已有缓存重新解码")
    args = ap.parse_args(argv)
    files = SRV._builtin_files()
    if not files:
        print(f"未找到内置 RAW：{SRV.BUILTIN_DIR}")
        return 1
    ok = 0
    for p in files:
        if args.force:
            for cache_file in SRV._builtin_cache_paths(p.stem):
                if cache_file.exists():
                    cache_file.unlink()
        try:
            meta = SRV._ensure_builtin_preview(p)
            default_tag = "（默认）" if p.stem == files[0].stem else ""
            print(f"[ok] {p.name}{default_tag}: {meta['orig_width']}×{meta['orig_height']}")
            ok += 1
        except Exception as exc:
            print(f"[fail] {p.name}: {exc}", file=sys.stderr)
    print(f"完成: {ok}/{len(files)}，缓存目录 {SRV.BUILTIN_CACHE_DIR}")
    return 0 if ok == len(files) else 1


if __name__ == "__main__":
    raise SystemExit(main())
