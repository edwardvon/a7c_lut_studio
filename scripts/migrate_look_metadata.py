#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次性迁移：为 Studio 旧库创建规范化表并回填 Look 溯源/标签。

用法：
  python -B scripts/migrate_look_metadata.py [--db data/lut_library.db] [--overwrite]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import store as S  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(ROOT / "data" / "lut_library.db"))
    ap.add_argument("--overwrite", action="store_true",
                    help="覆盖已有 provenance（默认只补缺失项）")
    args = ap.parse_args(argv)
    db = Path(args.db)
    if not db.is_absolute():
        db = (ROOT / db).resolve()
    st = S.Store(db)
    stats = st.backfill_metadata(overwrite=args.overwrite)
    miss = 0
    with st._conn() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM looks").fetchone()["c"]
        have = conn.execute("SELECT COUNT(*) c FROM look_provenance").fetchone()["c"]
        miss = int(total) - int(have)
    print(f"db={db}")
    print(f"backfill: packs={stats['packs']} new_looks={stats['looks']} "
          f"skipped={stats['skipped']} total_looks={total} with_provenance={have} "
          f"missing={miss}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
