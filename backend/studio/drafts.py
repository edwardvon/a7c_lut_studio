"""滤镜工坊草稿存储：data/drafts/<uuid>/ 下的 draft.json + 源文件。"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from .config import (
    DEFAULT_PRE_ADJUST,
    INPUT_DOMAINS,
    normalize_pre_adjust,
    validate_meta,
)

_DRAFT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_DOMAIN_KEYS = {d["key"] for d in INPUT_DOMAINS}


class DraftNotFound(LookupError):
    pass


class DraftConflict(ValueError):
    pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _default_short_code(look_id: str) -> str:
    code = "".join(ch for ch in look_id.upper() if ch.isalnum())[:6]
    return code or "LOOK"


_EXTRA_META_KEYS = (
    "canonical_key", "brand", "family", "variant", "tags", "look_type",
    "description", "source_form", "source_vendor", "source_author",
    "source_url", "license", "source_filename", "source_sha256",
    "input_chain", "pipeline",
)


def _merge_extra_meta(base: dict, raw: dict) -> dict:
    """校验函数只返回四个核心字段；其余规范化元信息原样保留供入库使用。"""
    out = dict(base)
    for key in _EXTRA_META_KEYS:
        if key not in raw:
            continue
        val = raw[key]
        if key == "tags":
            if isinstance(val, str):
                val = [s.strip() for s in val.split(",") if s.strip()]
            if not isinstance(val, list):
                val = []
            out[key] = [str(v).strip() for v in val if str(v).strip()]
        elif key in ("input_chain", "pipeline"):
            out[key] = val if isinstance(val, dict) else None
        elif val is None:
            continue
        else:
            out[key] = str(val).strip()
    return out


class DraftStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # ---------------- 内部工具 ----------------
    def _dir(self, draft_id: str) -> Path:
        if not isinstance(draft_id, str) or not _DRAFT_ID_RE.match(draft_id):
            raise DraftNotFound("草稿 ID 不合法")
        target = (self.root / draft_id).resolve()
        try:
            target.relative_to(self.root.resolve())
        except ValueError as exc:
            raise DraftNotFound("草稿路径不合法") from exc
        return target

    @staticmethod
    def _read_json(path: Path) -> dict:
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DraftNotFound("草稿文件损坏或无法读取") from exc
        if not isinstance(data, dict):
            raise DraftNotFound("草稿文件格式错误")
        return data

    @staticmethod
    def _write_json(path: Path, data: dict) -> None:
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

    @staticmethod
    def _summary(draft: dict) -> dict:
        report = draft.get("report") or {}
        source = draft.get("source") or {}
        result = draft.get("result") or {}
        train = draft.get("training") or {}
        out = {
            "id": draft.get("id"),
            "status": draft.get("status", "preview"),
            "created_at": draft.get("created_at"),
            "updated_at": draft.get("updated_at"),
            "filename": source.get("filename"),
            "format": source.get("format"),
            "size": source.get("size"),
            "sha256": source.get("sha256"),
            "meta": draft.get("meta") or {},
            "input_domain": draft.get("input_domain"),
            "valid": bool(report.get("valid")),
            "summary": report.get("summary") or {},
            "warning_count": len(report.get("warnings") or []),
        }
        if result:
            all_metrics = (result.get("metrics") or {}).get("all") or {}
            pack = result.get("pack") or {}
            out["result"] = {
                "mode": result.get("mode"),
                "mode_label": result.get("mode_label"),
                "de00_mean": all_metrics.get("de00_mean"),
                "de00_p95": all_metrics.get("de00_p95"),
                "replay_passed": result.get("replay_passed"),
                "trained_at": result.get("trained_at"),
                "pack_id": pack.get("id"),
                "pack_name": result.get("pack_name") or pack.get("name"),
                "quality_level": (result.get("quality") or {}).get("level"),
            }
        if draft.get("copied_from"):
            out["copied_from"] = draft.get("copied_from")
        if train:
            out["training"] = {
                "mode": train.get("mode"),
                "status": train.get("status"),
                "stage": train.get("stage"),
                "progress": train.get("progress"),
                "error": train.get("error"),
            }
        return out

    def draft_dir(self, draft_id: str) -> Path:
        target = self._dir(draft_id)
        if not (target / "draft.json").is_file():
            raise DraftNotFound("草稿不存在")
        return target

    def source_path(self, draft_id: str, stored_name: str) -> Path:
        folder = self.draft_dir(draft_id)
        target = (folder / stored_name).resolve()
        try:
            target.relative_to(folder.resolve())
        except ValueError as exc:
            raise DraftNotFound("草稿源文件路径不合法") from exc
        if not target.is_file():
            raise DraftNotFound("草稿源文件缺失")
        return target

    # ---------------- 查询 ----------------
    def list_summaries(self) -> list[dict]:
        items: list[dict] = []
        if not self.root.is_dir():
            return items
        for entry in self.root.iterdir():
            if not entry.is_dir() or not _DRAFT_ID_RE.match(entry.name):
                continue
            draft_path = entry / "draft.json"
            if not draft_path.is_file():
                continue
            try:
                items.append(self._summary(self._read_json(draft_path)))
            except DraftNotFound:
                continue
        items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return items

    def get(self, draft_id: str) -> dict:
        target = self._dir(draft_id)
        draft_path = target / "draft.json"
        if not draft_path.is_file():
            raise DraftNotFound("草稿不存在")
        return self._read_json(draft_path)

    def find_by_sha256(self, sha256: str) -> dict | None:
        for item in self.list_summaries():
            if item.get("sha256") == sha256:
                return item
        return None

    # ---------------- 创建 ----------------
    def create(self, filename: str, data: bytes, report: dict, sha256: str) -> dict:
        stem = Path(filename).stem or "look"
        fmt = report.get("format") or Path(filename).suffix.lstrip(".").lower()
        ext = "." + fmt
        meta = validate_meta({}, fallback_stem=stem)
        if not meta["short_code"]:
            meta["short_code"] = _default_short_code(meta["look_id"])
        draft_id = uuid.uuid4().hex
        with self._lock:
            folder = self._dir(draft_id)
            folder.mkdir(parents=True, exist_ok=False)
            stored_name = f"source{ext}"
            (folder / stored_name).write_bytes(data)
            now = _now()
            draft = {
                "id": draft_id,
                "status": "preview",
                "created_at": now,
                "updated_at": now,
                "source": {
                    "filename": filename,
                    "format": fmt,
                    "size": len(data),
                    "sha256": sha256,
                    "stored_name": stored_name,
                },
                "report": report,
                "meta": meta,
                "input_domain": "display" if fmt == "cube" else None,
                "pre_adjust": dict(DEFAULT_PRE_ADJUST),
                "training": None,
                "result": None,
            }
            self._write_json(folder / "draft.json", draft)
            return draft

    def create_look(self, filename: str, recipe: dict, report: dict, sha256: str,
                    meta: dict, controls: dict, origin: dict) -> dict:
        """创建「已有 Look 微调」草稿：源配方以 JSON 落盘，初始不进入训练流程。"""
        draft_id = uuid.uuid4().hex
        payload = json.dumps(recipe, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        with self._lock:
            folder = self._dir(draft_id)
            folder.mkdir(parents=True, exist_ok=False)
            stored_name = "source.look.json"
            (folder / stored_name).write_bytes(payload)
            now = _now()
            draft = {
                "id": draft_id,
                "status": "preview",
                "created_at": now,
                "updated_at": now,
                "source": {
                    "filename": filename,
                    "format": "look",
                    "size": len(payload),
                    "sha256": sha256,
                    "stored_name": stored_name,
                },
                "report": report,
                "meta": validate_meta(meta, fallback_stem=Path(filename).stem or "look"),
                "input_domain": None,
                "pre_adjust": {},
                "look": {
                    "schema": controls.get("schema"),
                    "base": recipe,
                    "controls": controls,
                    "origin": origin,
                },
                "training": None,
                "result": None,
            }
            self._write_json(folder / "draft.json", draft)
            return draft

    # ---------------- 复制 ----------------
    def _unique_look_id(self, base: str, exclude_id: str) -> str:
        used = set()
        for item in self.list_summaries():
            if item.get("id") == exclude_id:
                continue
            lid = (item.get("meta") or {}).get("look_id")
            if lid:
                used.add(lid)
        base = (base or "look").strip() or "look"
        max_bytes = 31

        def fit(name: str, suffix: str) -> str:
            head = name
            while head and len((head + suffix).encode("utf-8")) > max_bytes:
                head = head[:-1]
            return (head or "look") + suffix

        cand = fit(base, "-copy")
        if cand not in used:
            return cand
        n = 2
        while True:
            cand = fit(base, f"-copy{n}")
            if cand not in used:
                return cand
            n += 1

    def copy(self, draft_id: str) -> dict:
        """复制草稿：保留源文件/校验报告/meta/pre_adjust/输入域，清空训练与结果。"""
        with self._lock:
            src = self.get(draft_id)
            src_dir = self.draft_dir(draft_id)
            source = dict(src.get("source") or {})
            stored_name = source.get("stored_name") or f"source.{source.get('format')}"
            src_path = self.source_path(draft_id, stored_name)
            data = src_path.read_bytes()
            meta = dict(src.get("meta") or {})
            meta["look_id"] = self._unique_look_id(meta.get("look_id") or "", draft_id)
            name = str(meta.get("look_name") or "").strip()
            suffix = " 副本"
            if name and len((name + suffix).encode("utf-8")) <= 63:
                meta["look_name"] = name + suffix
            try:
                meta = validate_meta(meta, fallback_stem=Path(source.get("filename") or "look").stem)
                meta = _merge_extra_meta(meta, src.get("meta") or {})
            except ValueError:
                meta = dict(src.get("meta") or {})
            new_id = uuid.uuid4().hex
            with self._lock:
                dst_dir = self._dir(new_id)
                dst_dir.mkdir(parents=True, exist_ok=False)
                (dst_dir / stored_name).write_bytes(data)
                now = _now()
                draft = {
                    "id": new_id,
                    "status": "preview",
                    "created_at": now,
                    "updated_at": now,
                    "copied_from": draft_id,
                    "source": source,
                    "report": src.get("report") or {},
                    "meta": meta,
                    "input_domain": src.get("input_domain"),
                    "pre_adjust": dict(src.get("pre_adjust") or DEFAULT_PRE_ADJUST),
                    "training": None,
                    "result": None,
                }
                if src.get("look"):
                    look_copy = copy.deepcopy(src["look"])
                    origin = dict(look_copy.get("origin") or {})
                    if origin:
                        origin["copied_from"] = draft_id
                        look_copy["origin"] = origin
                    draft["look"] = look_copy
                self._write_json(dst_dir / "draft.json", draft)
                return draft

    # ---------------- 更新 ----------------
    def update(self, draft_id: str, patch: dict) -> dict:
        if not isinstance(patch, dict):
            raise ValueError("请求体必须是 JSON 对象")
        allowed = {"meta", "pre_adjust", "input_domain", "look_controls"}
        unknown = set(patch) - allowed
        if unknown:
            raise ValueError(f"不支持更新的字段：{', '.join(sorted(unknown))}")
        with self._lock:
            draft = self.get(draft_id)
            source = draft.get("source") or {}
            fmt = source.get("format")

            if "meta" in patch:
                raw_meta = patch["meta"]
                if not isinstance(raw_meta, dict):
                    raise ValueError("meta 必须是对象")
                merged = {**(draft.get("meta") or {}), **raw_meta}
                stem = Path(source.get("filename") or "look").stem
                new_meta = validate_meta(merged, fallback_stem=stem)
                new_meta = _merge_extra_meta(new_meta, merged)
                for other in self.list_summaries():
                    if other["id"] == draft_id:
                        continue
                    other_id = (other.get("meta") or {}).get("look_id")
                    if other_id and other_id == new_meta["look_id"]:
                        raise DraftConflict(
                            f"唯一 ID「{new_meta['look_id']}」已被草稿 {other.get('filename')} 使用")
                draft["meta"] = new_meta

            if "input_domain" in patch:
                value = patch["input_domain"]
                if fmt == "cube":
                    if value not in _DOMAIN_KEYS:
                        raise ValueError("输入域不合法")
                    draft["input_domain"] = value
                elif fmt == "dcp":
                    if value not in (None, ""):
                        raise ValueError("DCP 固定使用相机 Edit 渲染口径，无需指定输入域")
                    draft["input_domain"] = None
                else:
                    draft["input_domain"] = None

            if "pre_adjust" in patch:
                raw = patch["pre_adjust"]
                if not isinstance(raw, dict):
                    raise ValueError("pre_adjust 必须是对象")
                if fmt == "look":
                    raise ValueError("Look 微调草稿不使用 pre_adjust，请调整 look_controls")
                merged_pre = {**(draft.get("pre_adjust") or {}), **raw}
                draft["pre_adjust"] = normalize_pre_adjust(merged_pre)

            if "look_controls" in patch:
                if fmt != "look":
                    raise ValueError("只有 Look 微调草稿支持 look_controls")
                look = dict(draft.get("look") or {})
                base = look.get("base")
                if not isinstance(base, dict):
                    raise ValueError("Look 微调草稿缺少源配方")
                from .look_edit import normalize_controls
                look["controls"] = normalize_controls(patch["look_controls"], base)
                draft["look"] = look

            draft["updated_at"] = _now()
            self._write_json(self._dir(draft_id) / "draft.json", draft)
            return draft

    def set_fields(self, draft_id: str, **fields) -> dict:
        """服务端/训练子进程内部更新字段（不经过 HTTP 白名单）。"""
        with self._lock:
            draft = self.get(draft_id)
            draft.update(fields)
            draft["updated_at"] = _now()
            self._write_json(self._dir(draft_id) / "draft.json", draft)
            return draft

    # ---------------- 删除 ----------------
    def delete(self, draft_id: str) -> bool:
        with self._lock:
            target = self._dir(draft_id)
            if not (target / "draft.json").is_file():
                return False
            shutil.rmtree(target, ignore_errors=False)
            return True
