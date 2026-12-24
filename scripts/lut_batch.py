#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量流水线：拟合产物 → 评价渲染/AI 评分 → 规范化入库。

用法（cwd = a7c_lut_studio 仓库根）：
  python -B scripts/lut_batch.py --fit-root ../a7c_custom_lut/tmp/train_look --render-only --no-import
  python -B scripts/lut_batch.py --fit-root ../a7c_custom_lut/tmp/train_look

输入：包含 fit_summary.json 的目录（可多次 --fit-root / --fit-summary），
输出：data/studio/evaluations/<subject_sha>/<run_id>/ 与 Studio SQLite 数据库。

评价只警告不阻断：AI 评价失败/缺失时仍允许入库并记录 warning；可用
--render-only 只渲染评价包不调用视觉模型 API，--dry-run 只打印计划。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import bundle as B  # noqa: E402
import store as S  # noqa: E402
from studio import config as C  # noqa: E402
from studio import look_eval as EV  # noqa: E402
from studio import look_edit as LE  # noqa: E402
from studio import taxonomy as TAX  # noqa: E402


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_path(value, bases: list[Path]) -> Path | None:
    if not value:
        return None
    p = Path(str(value))
    if p.is_absolute():
        return p if p.exists() else None
    for base in bases:
        cand = (base / p).resolve()
        if cand.exists():
            return cand
    return None


def find_summaries(roots: list[str], explicit: list[str]) -> list[Path]:
    out: list[Path] = []
    for item in explicit or []:
        p = Path(item)
        if not p.is_absolute():
            p = (Path.cwd() / p).resolve()
        if p.is_dir():
            p = p / "fit_summary.json"
        if p.is_file():
            out.append(p)
    for root in roots or []:
        p = Path(root)
        if not p.is_absolute():
            p = (Path.cwd() / p).resolve()
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out.extend(sorted(p.rglob("fit_summary.json")))
    seen = set()
    uniq = []
    for p in out:
        key = str(p.resolve())
        if key not in seen:
            seen.add(key)
            uniq.append(p.resolve())
    return uniq


def _read_source_manifest(source_path: Path | None) -> dict:
    if not source_path or not source_path.parent.is_dir():
        return {}
    mp = source_path.parent / "manifest.json"
    if not mp.is_file():
        return {}
    try:
        data = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def meta_from_summary(summary: dict, summary_path: Path, args) -> tuple[dict, dict, Path | None]:
    src = str(summary.get("source") or "")
    bases = [summary_path.parent, ROOT, ROOT.parent, ROOT.parent / "a7c_custom_lut"]
    src_path = _resolve_path(src, bases)
    src_fmt = (src_path.suffix.lstrip(".").lower() if src_path else
               Path(src).suffix.lstrip(".").lower())
    manifest = _read_source_manifest(src_path)
    look_id = str(summary.get("look") or (summary.get("bundle") or {}).get("look") or "")
    if not look_id:
        look_id = Path(str(summary.get("bundle") or summary_path.parent.name)).stem
    name = str(summary.get("name") or look_id)
    source_url = ""
    m_source = str(manifest.get("source") or "")
    if m_source.startswith("http://") or m_source.startswith("https://"):
        source_url = m_source
    meta = {
        "look_id": look_id,
        "look_name": name,
        "source_form": src_fmt if src_fmt in ("cube", "dcp") else "bin_fit",
        "source_filename": src_path.name if src_path else Path(src).name,
        "source_sha256": _sha256_file(src_path) if src_path and src_path.is_file() else "",
        "source_url": source_url,
        "license": str(manifest.get("license") or ""),
        "source_author": str(manifest.get("author") or manifest.get("profile_author") or ""),
        "input_chain": summary.get("chain") or {},
        "chain_status": summary.get("chain_status") or EV.CHAIN_STATUS_TEMP,
        "chain_revision": summary.get("chain_revision") or EV.CHAIN_REVISION_TEMP,
        "requires_engineering_audit": bool(
            summary.get("requires_engineering_audit", True)),
        "audit_note": summary.get("audit_note") or EV.CHAIN_AUDIT_NOTE,
        "pipeline": {
            k: summary.get(k) for k in
            ("tool", "mode", "kind", "source", "style", "scale",
             "target_sat", "exposure_ev", "frames", "holdout_files")
            if summary.get(k) is not None
        },
        "fit_summary": summary,
    }
    for key in ("canonical_key", "brand", "family", "variant", "tags",
                "look_type", "description"):
        if getattr(args, key, None):
            meta[key] = getattr(args, key)
    return meta, summary, src_path


def _resolve_bundle(summary: dict, summary_path: Path) -> Path:
    b = summary.get("bundle")
    if isinstance(b, dict):
        raw = b.get("path") or b.get("bundle") or ""
    else:
        raw = b or ""
    p = _resolve_path(raw, [summary_path.parent, ROOT, ROOT.parent, ROOT.parent / "a7c_custom_lut"])
    if p and p.is_file():
        return p
    # 默认同目录 looks/a7c_<look>.bin
    lid = str(summary.get("look") or "")
    for cand in (summary_path.parent / "looks" / f"a7c_{lid}.bin",
                 summary_path.parent / "looks" / f"{lid}.bin"):
        if cand.is_file():
            return cand.resolve()
    if isinstance(summary.get("bundle"), dict) and summary["bundle"].get("path"):
        return Path(summary["bundle"]["path"])
    raise ValueError(f"找不到 bundle 文件：{raw!r}（summary={summary_path}）")


def _meta_and_recipe(summary: dict, summary_path: Path, args, terms: list[dict]):
    meta, _, src_path = meta_from_summary(summary, summary_path, args)
    bundle_path = _resolve_bundle(summary, summary_path)
    data = bundle_path.read_bytes()
    info = B.parse_bundle(data)
    lid = meta["look_id"]
    entry = next((e for e in info["entries"] if e["id"] == lid), None)
    if entry is None:
        if len(info["entries"]) == 1:
            entry = info["entries"][0]
            meta["look_id"] = entry["id"]
            meta["look_name"] = entry["name"]
        else:
            raise ValueError(f"bundle 中找不到 look {lid!r}: {bundle_path}")
    recipe = entry["recipe"]
    norm = TAX.normalize_record(
        {**meta, "look_id": entry["id"], "look_name": entry["name"]},
        entry, terms=terms)
    meta["canonical_key"] = norm["canonical_key"]
    meta["brand"] = norm["brand"]
    meta["family"] = norm["family"]
    meta["variant"] = norm["variant"]
    meta["tags"] = norm["tags"]
    meta["look_type"] = norm["look_type"]
    if not meta.get("description"):
        meta["description"] = norm["description"]
    return {
        "bundle_path": bundle_path,
        "bundle_bytes": data,
        "entry": entry,
        "recipe": recipe,
        "meta": meta,
        "normalized": norm,
        "source_path": src_path,
        "subject_sha256": LE.recipe_sha256(recipe),
    }


def run(args) -> int:
    summaries = find_summaries(args.fit_root, args.fit_summary)
    if args.look:
        summaries = [p for p in summaries if args.look in str(p)]
    if not summaries:
        print("没有找到 fit_summary.json", file=sys.stderr)
        return 2
    db_path = Path(args.db) if args.db else (ROOT / "data" / "lut_library.db")
    if not db_path.is_absolute():
        db_path = (ROOT / db_path).resolve()
    store = S.Store(db_path) if (not args.no_import or args.db) else None
    terms = store.list_taxonomy() if store is not None else TAX.terms_with_seed()
    eval_root = Path(args.eval_root) if args.eval_root else EV.eval_root()
    if not eval_root.is_absolute():
        eval_root = (ROOT / eval_root).resolve()
    cfg = None
    if not args.no_eval and not args.dry_run:
        cfg = EV.load_eval_config(args.eval_config)
        if args.render_only:
            cfg["model"] = cfg.get("model") or "render-only"
    results = []
    for idx, sp in enumerate(summaries, 1):
        item = {"fit_summary": str(sp)}
        t0 = time.time()
        try:
            summary = json.loads(sp.read_text(encoding="utf-8"))
            if not isinstance(summary, dict):
                raise ValueError("fit_summary 不是 JSON 对象")
            prepared = _meta_and_recipe(summary, sp, args, terms)
            lid = prepared["entry"]["id"]
            name = prepared["entry"]["name"]
            meta = prepared["meta"]
            subject_sha = prepared["subject_sha256"]
            item.update({
                "look_id": lid, "look_name": name,
                "canonical_key": meta["canonical_key"],
                "family": meta["family"],
                "subject_sha256": subject_sha,
                "bundle": str(prepared["bundle_path"]),
            })
            print(f"[{idx}/{len(summaries)}] {lid} -> {meta['canonical_key']} "
                  f"({subject_sha[:12]})", flush=True)
            if args.dry_run:
                item["status"] = "dry_run"
                results.append(item)
                continue
            evaluation = None
            chain = summary.get("chain") or {}
            if not isinstance(chain, dict):
                chain = {}
            if not args.no_eval:
                evaluation = None if args.force_eval else EV.load_latest_eval(
                    eval_root, subject_sha)
                if evaluation is not None:
                    item["eval"] = "cached"
                else:
                    try:
                        src = prepared["source_path"]
                        domain = str(chain.get("cube_input") or "display")
                        evaluation = EV.evaluate_recipe(
                            prepared["recipe"], look_id=lid, look_name=name,
                            meta=meta, source_path=str(src) if src else None,
                            input_domain=domain, config=cfg, out_root=eval_root,
                            render_only=bool(args.render_only), terms=terms,
                            include_target=bool(args.with_target) and not bool(args.no_target),
                            chain=chain)
                        item["eval"] = "evaluated"
                        item["eval_verdict"] = evaluation.get("verdict")
                        item["eval_score"] = evaluation.get("overall_score")
                    except EV.EvaluationError as exc:
                        item["eval"] = "failed"
                        item["eval_error"] = str(exc)
                        print(f"  [eval] warning: {exc}", file=sys.stderr, flush=True)
                        if args.strict_eval:
                            raise
            if evaluation is not None:
                item["eval_dir"] = evaluation.get("eval_dir")
            if not args.no_import:
                look_meta = {**meta}
                if evaluation is not None:
                    look_meta["evaluation"] = evaluation
                pack_meta = {**meta, "looks": {lid: look_meta},
                             "batch": {"fit_summary": str(sp)}}
                imported = store.import_pack(
                    prepared["bundle_bytes"], prepared["bundle_path"].name,
                    source="batch", meta=pack_meta)
                item["pack_id"] = imported["pack"]["id"]
                item["duplicate"] = imported["duplicate"]
                item["status"] = "imported"
                print(f"  [import] pack #{imported['pack']['id']} "
                      f"{'duplicate' if imported['duplicate'] else 'new'}", flush=True)
            else:
                item["status"] = "evaluated_only"
        except Exception as exc:  # 单条失败不影响整批
            item["status"] = "failed"
            item["error"] = str(exc)
            print(f"  [failed] {exc}", file=sys.stderr, flush=True)
        item["elapsed_s"] = round(time.time() - t0, 1)
        results.append(item)
    out_summary = {
        "schema": "studio-lut-batch/1",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "db": str(db_path),
        "eval_root": str(eval_root),
        "render_only": bool(args.render_only),
        "include_target": bool(args.with_target) and not bool(args.no_target),
        "chain_status": EV.CHAIN_STATUS_TEMP,
        "chain_revision": EV.CHAIN_REVISION_TEMP,
        "requires_engineering_audit": True,
        "audit_note": EV.CHAIN_AUDIT_NOTE,
        "no_eval": bool(args.no_eval),
        "no_import": bool(args.no_import),
        "total": len(results),
        "imported": sum(1 for r in results if r.get("status") == "imported"),
        "failed": sum(1 for r in results if r.get("status") == "failed"),
        "items": results,
    }
    out_path = Path(args.summary_out) if args.summary_out else (ROOT / "tmp" / "lut_batch_summary.json")
    if not out_path.is_absolute():
        out_path = (ROOT / out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out_summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"done: total={out_summary['total']} imported={out_summary['imported']} "
          f"failed={out_summary['failed']} summary={out_path}", flush=True)
    return 0 if out_summary["failed"] == 0 else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fit-root", action="append", default=[],
                    help="包含 fit_summary.json 的目录（递归）")
    ap.add_argument("--fit-summary", action="append", default=[],
                    help="显式 fit_summary.json 路径/目录")
    ap.add_argument("--db", default=None, help="Studio SQLite 路径（默认 data/lut_library.db）")
    ap.add_argument("--eval-root", default=None, help="评价产物根目录")
    ap.add_argument("--eval-config", default=None, help="视觉模型配置 JSON")
    ap.add_argument("--with-target", action="store_true",
                    help="渲染 TARGET（仅 edit-base cube/DCP；raw DCP 需待 oracle 审计）；"
                         "默认仅做 BEFORE+特征卡风格还原度评价")
    ap.add_argument("--no-target", action="store_true",
                    help="兼容旧参数：评价包不渲染 TARGET")
    ap.add_argument("--render-only", action="store_true",
                    help="只渲染评价包，不调用视觉模型 API")
    ap.add_argument("--no-eval", action="store_true", help="跳过 AI 评价")
    ap.add_argument("--no-import", action="store_true", help="只评价不入库")
    ap.add_argument("--dry-run", action="store_true", help="只解析并打印计划")
    ap.add_argument("--force-eval", action="store_true",
                    help="忽略缓存评价重新调用模型")
    ap.add_argument("--strict-eval", action="store_true",
                    help="评价失败时中止该条处理（默认记录 warning 后继续入库）")
    ap.add_argument("--look", action="append", default=[], help="只处理匹配的 fit_summary 路径")
    ap.add_argument("--summary-out", default=None, help="批处理汇总 JSON 输出路径")
    ap.add_argument("--canonical-key", default=None, help="覆盖规范键")
    ap.add_argument("--brand", default=None)
    ap.add_argument("--family", default=None)
    ap.add_argument("--variant", default=None)
    ap.add_argument("--tags", default=None, help="逗号分隔标签")
    ap.add_argument("--description", default=None)
    args = ap.parse_args(argv)
    if args.tags:
        args.tags = [s.strip() for s in args.tags.split(",") if s.strip()]
    if not args.fit_root and not args.fit_summary:
        args.fit_root = [str(ROOT.parent / "a7c_custom_lut" / "tmp" / "train_look")]
    if args.look:
        args.look = args.look[0] if len(args.look) == 1 else " ".join(args.look)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
