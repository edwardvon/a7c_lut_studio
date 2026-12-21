"""训练子进程入口：`python -m studio.train_worker --drafts-root DIR --draft-id ID`。

写入 draft 目录下 job.json（进度/日志）、result.json（结果）并更新草稿状态。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from studio import training as T  # noqa: E402
from studio.drafts import DraftStore  # noqa: E402


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _atomic_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="滤镜工坊训练子进程")
    ap.add_argument("--drafts-root", required=True)
    ap.add_argument("--draft-id", required=True)
    args = ap.parse_args(argv)
    root = Path(args.drafts_root)
    store = DraftStore(root)
    folder = store.draft_dir(args.draft_id)
    job_path = folder / "job.json"
    started = _now()
    job = {
        "status": "running", "stage": "准备", "progress": 2, "detail": "",
        "started_at": started, "steps": [],
    }
    last_stage = [None]

    def write_job():
        job["updated_at"] = _now()
        _atomic_json(job_path, job)

    def progress(stage: str, percent: int, detail: str = ""):
        job["status"] = "running"
        job["stage"] = stage
        job["progress"] = int(percent)
        job["detail"] = detail or ""
        if stage != last_stage[0]:
            job["steps"].append({"stage": stage, "detail": detail or "", "at": _now()})
            last_stage[0] = stage
        write_job()

    write_job()
    try:
        result = T.run_training(root, args.draft_id, progress)
        job.update(status="done", stage="完成", progress=100,
                   detail=f"{result.get('mode_label') or result.get('mode')} 完成",
                   finished_at=_now())
        write_job()
        return 0
    except Exception as exc:  # noqa: BLE001
        print(traceback.format_exc(), file=sys.stderr)
        job.update(status="failed", stage="失败", detail=str(exc), error=str(exc),
                   finished_at=_now())
        try:
            write_job()
        except Exception:
            pass
        try:
            draft = store.get(args.draft_id)
            tr = dict(draft.get("training") or {})
            tr.update(status="failed", error=str(exc), finished_at=_now())
            store.set_fields(args.draft_id, status="failed", training=tr)
        except Exception:
            pass
        shutil.rmtree(folder / "result_stage", ignore_errors=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
