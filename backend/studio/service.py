"""滤镜工坊业务服务：配置摘要、导入校验、草稿、预览、训练任务、验收与入库（M1）。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import bundle as B
from . import config as C
from .cube import validate_cube
from .dcp import validate_dcp
from .drafts import DraftConflict, DraftNotFound, DraftStore
from .errors import StudioError
from .preview import StudioPreviewService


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


def _read_json(path: Path) -> dict | None:
    for attempt in range(6):
        try:
            data = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == 5:
                return None
            time.sleep(0.02)
            continue
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None
    return None


class StudioService:
    def __init__(self, drafts_root: str | Path | None = None, store=None,
                 preview: StudioPreviewService | None = None):
        self.drafts = DraftStore(drafts_root or C.drafts_dir())
        self.preview = preview or StudioPreviewService()
        self.store = store
        self._jobs_lock = threading.RLock()
        self._jobs: dict[str, dict] = {}

    # ---------------- 配置 ----------------
    def config_payload(self) -> dict:
        base_pack = C.base_pack_path()
        params_file = C.training_params_path()
        frames = C.list_training_frames()
        advanced = {
            "fit_matrix": True,
            "fit_gamma": True,
            "polish_rounds": 1,
            "dcp_target_sat": 0.78,
        }
        grid_model = "nonlinear"
        if params_file.is_file():
            try:
                from . import training as T
                tp = T.load_training_params()
                advanced = {k: tp[k] for k in advanced}
                grid_model = tp.get("grid_model") or grid_model
            except Exception:
                pass
        return {
            "stage": "M1",
            "base_pack": {
                "ready": base_pack.is_file(),
                "filename": base_pack.name if base_pack.is_file() else None,
            },
            "training_params": {
                "ready": params_file.is_file(),
                "filename": params_file.name,
            },
            "training_frames": {
                "items": frames,
                "builtin": sum(1 for f in frames if f["source"] == "builtin"),
                "local": sum(1 for f in frames if f["source"] == "local"),
                "custom": sum(1 for f in frames if f["source"] == "custom"),
            },
            "limits": {
                "cube_bytes": C.CUBE_MAX_BYTES,
                "dcp_bytes": C.DCP_MAX_BYTES,
                "cube_min_size": C.CUBE_MIN_SIZE,
                "cube_max_size": C.CUBE_MAX_SIZE,
            },
            "input_domains": C.INPUT_DOMAINS,
            "pre_adjust_defs": C.PRE_ADJUST_DEFS,
            "pre_adjust_groups": C.PRE_ADJUST_GROUPS,
            "hsl_channels": C.HSL_CHANNELS,
            "curve_channels": C.CURVE_CHANNELS,
            "default_pre_adjust": C.DEFAULT_PRE_ADJUST,
            "advanced_params": {
                "ready": params_file.is_file(),
                "defaults": advanced,
                "grid_model": grid_model,
            },
            "training_modes": [
                {"key": "precise", "label": "精训",
                 "desc": "v17 流程：联合精修 matrix / gamma / coef8（ΔE00 polish），再拟合 405 网格"},
                {"key": "quick", "label": "快速拟合",
                 "desc": "从 cube 格点秒级拟合（显示域 cube，不读训练帧），导入的 RAW 可用于结果对比预览"},
            ],
            "features": {
                "preview": True,
                "quick_fit": True,
                "train": True,
                "approve": True,
                "v1_export": True,
                "look_tune": True,
            },
        }

    # ---------------- 草稿 ----------------
    def list_drafts(self) -> list[dict]:
        return self.drafts.list_summaries()

    def get_draft(self, draft_id: str) -> dict:
        try:
            return self.drafts.get(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc

    def update_draft(self, draft_id: str, patch: dict) -> dict:
        try:
            return self.drafts.update(draft_id, patch)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        except DraftConflict as exc:
            raise StudioError(409, "conflict", str(exc)) from exc
        except ValueError as exc:
            raise StudioError(400, "bad_request", str(exc)) from exc

    # ---------------- 真实目标预览 ----------------
    def render_preview(self, draft_id: str, body: dict) -> dict:
        draft = self.get_draft(draft_id)
        if not isinstance(body, dict):
            raise StudioError(400, "bad_request", "请求体必须是 JSON 对象")
        image = body.get("image") or {}
        kind = image.get("kind", "builtin") if isinstance(image, dict) else ""
        if kind not in ("builtin", "custom"):
            raise StudioError(400, "bad_request", "预览仅支持内置或自定义 RAW 样张")
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        from . import training as T
        need_edit = (draft.get("source") or {}).get("format") == "dcp"
        if kind == "custom":
            frame_id = str(image.get("id") or "") if isinstance(image, dict) else ""
            if not frame_id.startswith("custom:"):
                raise StudioError(400, "bad_request", "自定义样张 ID 不合法")
            try:
                assets = T.ensure_frame_assets(frame_id)
                edit_path = T.ensure_frame_edit(frame_id) if need_edit else None
            except T.TrainingError as exc:
                raise StudioError(404, "not_found", str(exc)) from exc
            return self.preview.render(
                draft_id, folder, draft, None, body.get("pre_adjust"),
                frame_assets={"id": frame_id, "preview": assets["preview"],
                              "raw_linear": assets["raw_linear"]},
                edit_path=edit_path)
        builtin_id = str(image.get("id") or "iso100") if isinstance(image, dict) else "iso100"
        edit_path = None
        if need_edit:
            try:
                item = next(f for f in C.list_training_frames()
                            if f["source"] == "builtin"
                            and f["filename"].lower() == f"{builtin_id}.arw".lower())
                edit_path = T.ensure_frame_edit(item["id"])
            except StopIteration:
                raise StudioError(404, "not_found", "内置样张不存在")
            except T.TrainingError as exc:
                raise StudioError(422, "edit_required", str(exc)) from exc
        return self.preview.render(draft_id, folder, draft, builtin_id,
                                   body.get("pre_adjust"), edit_path=edit_path)

    def preview_png(self, pid: str, kind: str) -> bytes:
        return self.preview.get_png(pid, kind)

    def copy_draft(self, draft_id: str) -> dict:
        try:
            draft = self.drafts.copy(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        except ValueError as exc:
            raise StudioError(400, "bad_request", str(exc)) from exc
        return {"draft": draft}

    def delete_draft(self, draft_id: str) -> bool:
        self._stop_if_running(draft_id)
        try:
            deleted = self.drafts.delete(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        if not deleted:
            raise StudioError(404, "not_found", "草稿不存在")
        return True

    # ---------------- 导入校验 ----------------
    def import_file(self, filename: str, data: bytes) -> dict:
        filename = (filename or "").strip()
        if not filename or "/" in filename or "\\" in filename or len(filename) > 200:
            raise StudioError(400, "bad_name", "文件名不合法")
        ext = Path(filename).suffix.lower()
        if ext not in (".cube", ".dcp"):
            raise StudioError(400, "bad_name", "只支持 .cube 或 .dcp 文件")
        fmt = ext.lstrip(".")
        max_bytes = C.CUBE_MAX_BYTES if fmt == "cube" else C.DCP_MAX_BYTES
        if len(data) > max_bytes:
            raise StudioError(
                413, "too_large",
                f"文件超过 {max_bytes // (1024 * 1024)} MB 上限")
        if not data:
            raise StudioError(400, "bad_request", "文件内容为空")

        sha256 = hashlib.sha256(data).hexdigest()
        try:
            if fmt == "cube":
                report = validate_cube(data, filename)
            else:
                report = validate_dcp(data, filename)
        except Exception as exc:  # 兜底：校验器自身异常也转为校验失败报告
            report = {
                "format": fmt,
                "filename": filename,
                "valid": False,
                "checks": [{"key": "format", "label": "文件格式", "status": "error",
                            "detail": f"解析失败：{exc}"}],
                "warnings": [],
                "error": str(exc),
                "summary": {},
                "tone_curve": None,
            }

        duplicate = self.drafts.find_by_sha256(sha256)
        if duplicate:
            detail = f"与已有草稿「{duplicate.get('filename')}」内容相同（SHA-256 一致）"
            report["checks"].append({
                "key": "duplicate", "label": "重复来源", "status": "warn", "detail": detail})
            report.setdefault("warnings", []).append(detail)

        if not report.get("valid"):
            return {"valid": False, "report": report, "draft": None}
        draft = self.drafts.create(filename, data, report, sha256)
        return {"valid": True, "report": report, "draft": draft}

    # ---------------- 已有 Look 微调（不走训练拟合） ----------------
    @staticmethod
    def _safe_bin_name(filename: str) -> str:
        raw = str(filename or "").replace("\\", "/")
        base = Path(raw).name.strip()
        if not base.lower().endswith(".bin"):
            raise StudioError(400, "bad_name", "只支持上传 ZVLOOK01 .bin 包")
        if not base or len(base.encode("utf-8")) > 160:
            raise StudioError(400, "bad_name", "文件名过长或为空")
        safe = "".join(
            "_" if (ord(ch) < 32 or ch in '<>:"/\\|?*') else ch for ch in base).strip(" .")
        if not safe.lower().endswith(".bin"):
            safe = (safe or "look") + ".bin"
        return safe

    def _taken_look_ids(self) -> set[str]:
        used: set[str] = set()
        try:
            for item in self.drafts.list_summaries():
                lid = (item.get("meta") or {}).get("look_id")
                if lid:
                    used.add(lid)
        except Exception:
            pass
        if self.store is not None:
            try:
                for item in self.store.list_looks():
                    lid = item.get("look_id")
                    if lid:
                        used.add(lid)
            except Exception:
                pass
        return used

    @staticmethod
    def _fit_suffix(base: str, suffix: str, max_bytes: int = 31) -> str:
        head = (base or "look").strip() or "look"
        while head and len((head + suffix).encode("utf-8")) > max_bytes:
            head = head[:-1]
        return (head or "look") + suffix

    def _unique_tune_look_id(self, base_id: str) -> str:
        used = self._taken_look_ids()
        cand = self._fit_suffix(base_id, "-tune")
        if cand not in used:
            return cand
        n = 2
        while True:
            cand = self._fit_suffix(base_id, f"-tune{n}")
            if cand not in used:
                return cand
            n += 1

    @staticmethod
    def _tune_look_name(base_name: str) -> str:
        name = str(base_name or "").strip() or "look"
        suffix = " 微调"
        while name and len((name + suffix).encode("utf-8")) > 63:
            name = name[:-1]
        return (name or "look") + suffix

    def _create_look_draft(self, recipe: dict, filename: str, sha256: str,
                           origin: dict, source_version: int) -> dict:
        from . import look_edit as LE
        canon = LE.canonical_recipe(recipe)
        origin = {**origin, "filename": filename}
        meta_seed = {
            "look_id": self._unique_tune_look_id(canon["id"]),
            "look_name": self._tune_look_name(canon["name"]),
            "short_code": "",
            "revision": 1,
        }
        controls = LE.default_controls(canon)
        report = LE.build_report(canon, origin, source_version)
        try:
            draft = self.drafts.create_look(
                filename, canon, report, sha256, meta_seed, controls, origin)
        except ValueError as exc:
            raise StudioError(400, "bad_look", str(exc)) from exc
        return {"valid": True, "report": report, "draft": draft}

    def import_look_from_library(self, look_db_id) -> dict:
        if self.store is None:
            raise StudioError(503, "store_unavailable", "素材库不可用")
        try:
            lid = int(look_db_id)
        except (TypeError, ValueError) as exc:
            raise StudioError(400, "bad_request", "look_id 必须是整数") from exc
        from store import StoreError
        try:
            look = self.store.get_look(lid)
        except StoreError as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        recipe = look.get("recipe") or look.get("recipe_json")
        if not isinstance(recipe, dict):
            raise StudioError(422, "bad_look", "素材库 Look 缺少配方")
        from . import look_edit as LE
        try:
            canon = LE.canonical_recipe(recipe)
        except ValueError as exc:
            raise StudioError(422, "bad_look", str(exc)) from exc
        source_version = 2 if "coef24" in recipe else 1
        filename = f"{canon['name']}.bin"
        origin = {
            "kind": "library",
            "library_look_id": lid,
            "pack_id": look.get("pack_id"),
            "pack_name": look.get("pack_name"),
            "pack_version": look.get("pack_version"),
            "slot": look.get("slot"),
            "source_version": source_version,
            "source_look_id": canon["id"],
            "source_name": canon["name"],
            "source_revision": canon["revision"],
        }
        return self._create_look_draft(
            canon, filename, LE.recipe_sha256(canon), origin, source_version)

    def inspect_look_bundle(self, filename: str, data: bytes) -> dict:
        safe = self._safe_bin_name(filename)
        if not data:
            raise StudioError(400, "bad_request", "上传文件内容为空")
        if len(data) > 64 * 1024 * 1024:
            raise StudioError(413, "too_large", "Look 包不能超过 64 MB")
        try:
            info = B.parse_bundle(data)
        except B.BundleError as exc:
            raise StudioError(422, "bad_pack", f"无法解析 Look 包：{exc}") from exc
        return {
            "filename": safe,
            "size": info["size"],
            "version": info["version"],
            "count": info["count"],
            "digest": info["digest"],
            "entries": [
                {
                    "slot": e["slot"],
                    "id": e["id"],
                    "name": e["name"],
                    "code": e["code"],
                    "revision": e["revision"],
                    "grid_enabled": e["grid_enabled"],
                    "is_v2": e["is_v2"],
                    "defaults": e["recipe"]["defaults"],
                }
                for e in info["entries"]
            ],
        }

    def import_look_upload(self, filename: str, data: bytes, slot=None) -> dict:
        safe = self._safe_bin_name(filename)
        if not data:
            raise StudioError(400, "bad_request", "上传文件内容为空")
        if len(data) > 64 * 1024 * 1024:
            raise StudioError(413, "too_large", "Look 包不能超过 64 MB")
        try:
            info = B.parse_bundle(data)
        except B.BundleError as exc:
            raise StudioError(422, "bad_pack", f"无法解析 Look 包：{exc}") from exc
        entries = info["entries"]
        idx = 0
        if slot not in (None, ""):
            try:
                slot_num = int(slot)
            except (TypeError, ValueError) as exc:
                raise StudioError(400, "bad_request", "slot 必须是整数") from exc
            if not 1 <= slot_num <= len(entries):
                raise StudioError(400, "bad_request", f"slot 需在 1..{len(entries)}")
            idx = slot_num - 1
        elif len(entries) > 1:
            raise StudioError(400, "bad_request", "该包包含多个 Look，请先选择要微调的槽位")
        entry = entries[idx]
        from . import look_edit as LE
        try:
            canon = LE.canonical_recipe(entry["recipe"])
        except ValueError as exc:
            raise StudioError(422, "bad_look", str(exc)) from exc
        origin = {
            "kind": "upload",
            "pack_version": info["version"],
            "slot": entry["slot"],
            "source_version": info["version"],
            "source_look_id": canon["id"],
            "source_name": canon["name"],
            "source_revision": canon["revision"],
        }
        return self._create_look_draft(
            canon, safe, info["sha256"], origin, info["version"])

    def _look_bake_for_draft(self, draft: dict, controls=None, refine: bool = True) -> dict:
        source = draft.get("source") or {}
        if source.get("format") != "look":
            raise StudioError(400, "bad_request", "只有 Look 微调草稿支持该操作")
        look = draft.get("look") or {}
        base = look.get("base")
        if not isinstance(base, dict):
            raise StudioError(422, "bad_look", "Look 微调草稿缺少源配方")
        from . import look_edit as LE
        use_controls = controls if controls is not None else look.get("controls")
        try:
            return LE.bake_result(base, use_controls, draft.get("meta") or {}, refine=refine)
        except ValueError as exc:
            raise StudioError(400, "bad_look", str(exc)) from exc

    def _look_recipe_for_draft(self, draft: dict, controls=None) -> dict:
        return self._look_bake_for_draft(draft, controls)["recipe"]

    def simulate_style_from_reference(self, draft_id: str, filename: str, data: bytes) -> dict:
        draft = self.get_draft(draft_id)
        source = draft.get("source") or {}
        if source.get("format") != "look":
            raise StudioError(400, "bad_request", "只有 Look 微调草稿支持参考图风格模拟")
        base = (draft.get("look") or {}).get("base")
        if not isinstance(base, dict):
            raise StudioError(422, "bad_look", "Look 微调草稿缺少源配方")
        from . import style_match as SM
        try:
            result = SM.simulate(base, data, filename)
        except ValueError as exc:
            raise StudioError(422, "bad_image", str(exc)) from exc
        return result

    def parse_external_style(self, draft_id: str, body: dict) -> dict:
        draft = self.get_draft(draft_id)
        if (draft.get("source") or {}).get("format") != "look":
            raise StudioError(400, "bad_request", "只有 Look 微调草稿支持外部风格参数解析")
        if not isinstance(body, dict):
            raise StudioError(400, "bad_request", "请求体必须是 JSON 对象")
        from . import style_match as SM
        try:
            return SM.parse_external_text(body.get("text") or "")
        except ValueError as exc:
            raise StudioError(400, "bad_style_text", str(exc)) from exc

    def render_look_preview(self, draft_id: str, body: dict) -> dict:
        draft = self.get_draft(draft_id)
        if not isinstance(body, dict):
            raise StudioError(400, "bad_request", "请求体必须是 JSON 对象")
        look = draft.get("look") or {}
        base = look.get("base")
        if not isinstance(base, dict):
            raise StudioError(422, "bad_look", "Look 微调草稿缺少源配方")
        controls = body.get("controls") if "controls" in body else look.get("controls")
        fast = bool(body.get("fast"))
        baked = self._look_bake_for_draft(draft, controls, refine=not fast)
        recipe, bake_info = baked["recipe"], baked["bake"]
        image = body.get("image") or {}
        kind = image.get("kind", "builtin") if isinstance(image, dict) else ""
        if kind == "custom":
            frame_id = str(image.get("id") or "") if isinstance(image, dict) else ""
            if not frame_id.startswith("custom:"):
                raise StudioError(400, "bad_request", "自定义样张 ID 不合法")
            from . import training as T
            try:
                assets = T.ensure_frame_assets(frame_id)
            except T.TrainingError as exc:
                raise StudioError(404, "not_found", str(exc)) from exc
            return self.preview.render_look(
                draft_id, draft, base, recipe,
                frame_assets={"id": frame_id, "preview": assets["preview"],
                              "raw_linear": assets["raw_linear"]},
                bake_info=bake_info)
        if kind != "builtin":
            raise StudioError(400, "bad_request", "预览仅支持内置或自定义 RAW 样张")
        builtin_id = str(image.get("id") or "iso100") if isinstance(image, dict) else "iso100"
        return self.preview.render_look(
            draft_id, draft, base, recipe, builtin_id=builtin_id, bake_info=bake_info)

    # ---------------- 自定义 RAW 帧 ----------------
    def _safe_arw_name(self, filename: str) -> str:
        raw = str(filename or "").replace("\\", "/")
        base = Path(raw).name.strip()
        if not base.lower().endswith(".arw"):
            raise StudioError(400, "bad_request", "只支持导入 .ARW 文件")
        if not base or len(base.encode("utf-8")) > 160:
            raise StudioError(400, "bad_request", "文件名过长或为空")
        safe = "".join(
            "_" if (ord(ch) < 32 or ch in '<>:"/\\|?*') else ch for ch in base).strip(" .")
        if not safe.lower().endswith(".arw"):
            safe = (safe or "frame") + ".arw"
        return safe

    def import_frame(self, filename: str, data: bytes) -> dict:
        """导入用户自定义 RAW 帧：落到本地 custom_frames/ 并生成预览与线性缓存。"""
        if not data:
            raise StudioError(400, "bad_request", "缺少 RAW 文件数据")
        if len(data) > 128 * 1024 * 1024:
            raise StudioError(413, "too_large", "RAW 文件不能超过 128 MB")
        from . import training as T
        safe = self._safe_arw_name(filename)
        folder = C.custom_frames_dir()
        folder.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256(data).hexdigest()
        target = folder / safe
        duplicate = False
        if target.is_file():
            if hashlib.sha256(target.read_bytes()).hexdigest() == sha:
                duplicate = True
            else:
                stem, suffix = target.stem, target.suffix
                target = folder / f"{stem}_{sha[:8]}{suffix}"
                if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == sha:
                    duplicate = True
        if not duplicate:
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        frame_id = f"custom:{target.name}"
        try:
            T.ensure_frame_assets(frame_id)
        except Exception as exc:
            if not duplicate:
                try:
                    target.unlink()
                except OSError:
                    pass
            raise StudioError(422, "arw_unavailable", str(exc)) from exc
        frame = next((f for f in C.list_training_frames() if f["id"] == frame_id), None)
        if frame is None:
            raise StudioError(500, "internal", "导入的 RAW 帧未能登记到帧池")
        return {"frame": frame, "duplicate": duplicate}

    def delete_custom_frame(self, frame_id: str) -> dict:
        if not str(frame_id or "").startswith("custom:"):
            raise StudioError(400, "bad_request", "只能删除自定义导入的 RAW")
        from . import training as T
        try:
            item = T.resolve_frame(frame_id)
        except T.TrainingError as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        path = Path(item["path"])
        custom_root = C.custom_frames_dir().resolve()
        try:
            in_root = path.resolve().parent == custom_root
        except OSError:
            in_root = False
        if not in_root:
            raise StudioError(400, "bad_request", "只能删除自定义导入的 RAW")
        npz_path, png_path = T.frame_cache_paths(item)
        for p in (path, npz_path, png_path):
            try:
                if p.is_file():
                    p.unlink()
            except OSError:
                pass
        return {"deleted": frame_id}

    def frame_preview_png(self, frame_id: str) -> bytes:
        from . import training as T
        try:
            assets = T.ensure_frame_assets(frame_id)
        except T.TrainingError as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        png = assets["preview"]
        if not png.is_file():
            raise StudioError(404, "not_found", "预览图不存在")
        return png.read_bytes()

    # ---------------- 训练任务 ----------------
    def _validate_training_request(self, draft: dict, body: dict) -> tuple[str, list[str], dict]:
        mode = body.get("mode") or "precise"
        if mode not in ("precise", "quick"):
            raise StudioError(400, "bad_request", "mode 只能是 precise 或 quick")
        source = draft.get("source") or {}
        fmt = source.get("format")
        if fmt == "look":
            raise StudioError(400, "bad_request", "Look 微调草稿无需训练拟合，可直接微调后入库/导出")
        advanced_raw = body.get("advanced")
        advanced: dict = {}
        if mode == "quick":
            if advanced_raw not in (None, {}):
                raise StudioError(400, "bad_request", "快速拟合不支持高级参数")
            if fmt != "cube":
                raise StudioError(400, "bad_request", "DCP 不支持快速拟合，请使用精训")
            if (draft.get("input_domain") or "display") != "display":
                raise StudioError(400, "bad_request", "快速拟合仅支持显示域 .cube（当前输入域不是 display）")
            frames: list[str] = []
        else:
            items = {f["id"] for f in C.list_training_frames()}
            raw = body.get("frames")
            if raw is None:
                frames = [f["id"] for f in C.list_training_frames()]
            elif isinstance(raw, list):
                frames = []
                seen = set()
                for value in raw:
                    if not isinstance(value, str) or value not in items:
                        raise StudioError(400, "bad_request", f"训练帧不存在：{value}")
                    if value not in seen:
                        frames.append(value)
                        seen.add(value)
            else:
                raise StudioError(400, "bad_request", "frames 必须是字符串数组")
            if len(frames) < 3:
                raise StudioError(400, "bad_request", "精训至少需要选择 3 张训练帧（按帧划分 train/dev/test）")
        from . import training as T
        try:
            if advanced_raw is not None:
                advanced = T.normalize_training_overrides(advanced_raw)
        except T.TrainingError as exc:
            raise StudioError(400, "bad_request", str(exc)) from exc
        try:
            if mode == "quick":
                T.load_base_pack()
            else:
                T.load_training_params(advanced)
                T.load_base_pack()
        except T.TrainingConfigError as exc:
            raise StudioError(422, "training_not_ready", str(exc)) from exc
        return mode, frames, advanced

    def start_training(self, draft_id: str, body: dict) -> dict:
        draft = self.get_draft(draft_id)
        if not isinstance(body, dict):
            raise StudioError(400, "bad_request", "请求体必须是 JSON 对象")
        with self._jobs_lock:
            info = self._jobs.get(draft_id)
            if info and info["proc"].poll() is None:
                raise StudioError(409, "conflict", "该草稿已有训练任务进行中")
        if draft.get("status") == "training":
            raise StudioError(409, "conflict", "该草稿已有训练任务进行中")
        mode, frames, advanced = self._validate_training_request(draft, body)
        folder = self.drafts.draft_dir(draft_id)
        now = _now()
        req_payload = {"mode": mode, "frames": frames, "requested_at": now}
        if advanced:
            req_payload["advanced"] = advanced
        _atomic_json(folder / "train_request.json", req_payload)
        job = {"status": "queued", "stage": "排队中", "progress": 0,
               "detail": "", "started_at": now, "steps": []}
        _atomic_json(folder / "job.json", job)
        mode_label = "快速拟合" if mode == "quick" else "精训"
        training = {
            "mode": mode, "mode_label": mode_label, "frames": frames,
            "status": "queued", "stage": "排队中", "progress": 0, "started_at": now,
        }
        updated = self.drafts.set_fields(draft_id, status="training", training=training)
        backend = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(backend) + (os.pathsep + pp if pp else "")
        cmd = [sys.executable, "-m", "studio.train_worker",
               "--drafts-root", str(self.drafts.root.resolve()),
               "--draft-id", draft_id]
        log_file = open(folder / "train.log", "wb")
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(backend), env=env, stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as exc:
            try:
                log_file.close()
            except Exception:
                pass
            tr = dict(training)
            tr.update(status="failed", error=f"无法启动训练进程：{exc}")
            self.drafts.set_fields(draft_id, status="failed", training=tr)
            raise StudioError(500, "internal", f"无法启动训练进程：{exc}") from exc
        with self._jobs_lock:
            self._jobs[draft_id] = {"proc": proc, "log": log_file, "started": time.time()}
        return {"job": job, "draft": updated}

    def _poll_job(self, draft_id: str) -> None:
        with self._jobs_lock:
            info = self._jobs.get(draft_id)
        if not info:
            return
        rc = info["proc"].poll()
        if rc is None:
            return
        try:
            info["log"].close()
        except Exception:
            pass
        with self._jobs_lock:
            self._jobs.pop(draft_id, None)
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound:
            return
        job = _read_json(folder / "job.json") or {}
        if job.get("status") in ("done", "failed", "cancelled"):
            return
        log_tail = ""
        try:
            lines = (folder / "train.log").read_text("utf-8", errors="replace").strip().splitlines()
            log_tail = lines[-1] if lines else ""
        except Exception:
            pass
        err = f"训练进程异常退出（退出码 {rc}）"
        if log_tail:
            err += f"：{log_tail[:200]}"
        now = _now()
        job.update(status="failed", stage="失败", detail=err, error=err, finished_at=now)
        try:
            _atomic_json(folder / "job.json", job)
        except Exception:
            pass
        try:
            draft = self.drafts.get(draft_id)
            tr = dict(draft.get("training") or {})
            tr.update(status="failed", error=err, finished_at=now)
            self.drafts.set_fields(draft_id, status="failed", training=tr)
        except Exception:
            pass

    def job_status(self, draft_id: str) -> dict:
        self.get_draft(draft_id)
        self._poll_job(draft_id)
        draft = self.get_draft(draft_id)
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        job = _read_json(folder / "job.json")
        if not job:
            job = {"status": "idle", "stage": draft.get("status"), "progress": 0,
                   "detail": "", "steps": []}
        return {
            "job": job,
            "draft_status": draft.get("status"),
            "result_ready": (folder / "result" / "result.json").is_file(),
            "draft": draft,
        }

    def _stop_if_running(self, draft_id: str) -> None:
        with self._jobs_lock:
            info = self._jobs.get(draft_id)
        if not info:
            return
        proc = info["proc"]
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            info["log"].close()
        except Exception:
            pass
        with self._jobs_lock:
            self._jobs.pop(draft_id, None)

    def cancel_training(self, draft_id: str) -> dict:
        self.get_draft(draft_id)
        with self._jobs_lock:
            info = self._jobs.get(draft_id)
        if not info or info["proc"].poll() is not None:
            self._poll_job(draft_id)
            raise StudioError(409, "not_running", "没有正在运行的训练任务")
        self._stop_if_running(draft_id)
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        shutil.rmtree(folder / "result_stage", ignore_errors=True)
        now = _now()
        job = _read_json(folder / "job.json") or {}
        job.update(status="cancelled", stage="已取消", detail="用户取消", finished_at=now)
        _atomic_json(folder / "job.json", job)
        draft = self.get_draft(draft_id)
        has_result = (folder / "result" / "result.json").is_file()
        tr = dict(draft.get("training") or {})
        tr.update(status="cancelled", finished_at=now)
        updated = self.drafts.set_fields(
            draft_id, status="awaiting" if has_result else "preview", training=tr)
        return {"job": job, "draft": updated}

    # ---------------- 训练结果 / 导出 ----------------
    def result_payload(self, draft_id: str) -> dict:
        draft = self.get_draft(draft_id)
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        path = folder / "result" / "result.json"
        if not path.is_file():
            raise StudioError(404, "no_result", "尚无训练结果，请先完成拟合")
        data = _read_json(path)
        if data is None:
            raise StudioError(422, "bad_result", "训练结果文件损坏")
        summary_recipe = data.setdefault("recipe_summary", {})
        if (summary_recipe.get("curve_axis") != "standard_display_ref"
                or not summary_recipe.get("target_curve")
                or not summary_recipe.get("model_curve")
                or not summary_recipe.get("target_rgb")
                or not summary_recipe.get("model_rgb")):
            try:
                from . import training as T
                gm = ((summary_recipe.get("fit") or {}).get("grid_model")
                      or (data.get("params_out") or {}).get("grid_model")
                      or "nonlinear")
                try:
                    tparams = T.load_training_params()
                    sat = float(tparams.get("dcp_target_sat", T.DCP_TARGET_SAT))
                except Exception:
                    sat = T.DCP_TARGET_SAT
                curves = T.compute_review_curves(
                    draft, folder, data.get("params_out") or {}, gm,
                    dcp_target_sat=sat)
                summary_recipe["curve_axis"] = curves.get("curve_axis")
                summary_recipe["target_curve"] = curves["target_curve"]
                summary_recipe["model_curve"] = curves["model_curve"]
                summary_recipe["target_rgb"] = curves.get("target_rgb")
                summary_recipe["model_rgb"] = curves.get("model_rgb")
            except Exception:
                pass
        if not data.get("quality"):
            try:
                from . import training as T
                data["quality"] = T.evaluate_quality(
                    data, T.load_training_params() if data.get("mode") == "precise" else None)
            except Exception:
                pass
        base = f"/api/studio/drafts/{draft_id}/result"
        for frame in data.get("frames") or []:
            images = frame.pop("images", None)
            if isinstance(images, dict):
                frame["urls"] = {kind: f"{base}/{rel}" for kind, rel in images.items()}
        res_meta = draft.get("result") or {}
        data["urls"] = {
            "result": base,
            "export_v2": f"/api/studio/drafts/{draft_id}/export?format=v2",
            "export_v1": f"/api/studio/drafts/{draft_id}/export?format=v1",
        }
        data["draft_status"] = draft.get("status")
        data["pack"] = res_meta.get("pack")
        data["approved_at"] = res_meta.get("approved_at")
        data["look_meta"] = draft.get("meta")
        return data

    def render_review_image(self, draft_id: str, filename: str, data: bytes) -> dict:
        """对比验收阶段：用用户自选的 ARW / JPG / PNG / WebP 查看当前结果 Look 效果。"""
        draft = self.get_draft(draft_id)
        raw_name = str(filename or "").replace("\\", "/")
        safe_name = Path(raw_name).name[:120] or "image"
        ext = Path(safe_name).suffix.lower()
        allowed = (".arw", ".jpg", ".jpeg", ".png", ".webp", ".bmp")
        if ext not in allowed:
            raise StudioError(400, "bad_request", "仅支持 .ARW / .JPG / .PNG / .WEBP 图片")
        if not data:
            raise StudioError(400, "bad_request", "缺少图片数据")
        limit = 128 * 1024 * 1024 if ext == ".arw" else 40 * 1024 * 1024
        if len(data) > limit:
            raise StudioError(413, "too_large", "图片文件过大")
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        result_path = folder / "result" / "result.json"
        if not result_path.is_file():
            raise StudioError(404, "no_result", "尚无训练结果，请先完成拟合")
        result = _read_json(result_path) or {}
        params_out = result.get("params_out")
        if not isinstance(params_out, dict) or "matrix" not in params_out:
            raise StudioError(422, "bad_result", "训练结果缺少配方参数")

        import numpy as np
        import render as R
        from . import training as T

        try:
            base_pack = T.load_base_pack()
        except Exception as exc:
            raise StudioError(422, "training_not_ready", str(exc)) from exc
        try:
            tparams = T.load_training_params()
            dcp_sat = float(tparams.get("dcp_target_sat", T.DCP_TARGET_SAT))
        except Exception:
            dcp_sat = T.DCP_TARGET_SAT

        if ext == ".arw":
            try:
                arr, _orig_w, _orig_h = R._load_or_decode_arw(data, None, max_side=1100)
            except R.ArwUnavailable as exc:
                raise StudioError(422, "arw_unavailable", str(exc)) from exc
            except Exception as exc:
                raise StudioError(422, "bad_image", f"RAW 解码失败：{exc}") from exc
            h, w = arr.shape[:2]
            lin = np.asarray(arr, dtype=np.float64).reshape(-1, 3)
            before_u8 = R._render_base(lin, R._stock_look(), R._clamp_adjust({}), (h, w, 3))
            domain = "arw"
        else:
            try:
                before_u8, w, h, _orig_w, _orig_h = R._decode_image(data, 1100)
            except R.RenderError as exc:
                raise StudioError(422, "bad_image", str(exc)) from exc
            lin = R.srgb_to_base_linear(
                np.asarray(before_u8, dtype=np.float64) / 255.0).reshape(-1, 3)
            domain = "jpg"

        try:
            s2 = T.F.stage2(lin, base_pack["matrix_q10"], base_pack["gamma96"])
            pipeline = T.TargetPipeline(
                draft, folder, T.RAW_WHITE, dcp_target_sat=dcp_sat)
            target = pipeline.target(lin, s2)
        except T.TrainingError as exc:
            raise StudioError(422, "bad_target", str(exc)) from exc
        except Exception as exc:
            raise StudioError(422, "bad_target", f"目标效果渲染失败：{exc}") from exc
        target_u8 = np.clip(
            target.reshape(h, w, 3) * 255.0 + 0.5, 0, 255).astype(np.uint8)

        look = {
            "matrix": params_out["matrix"],
            "gamma96": params_out["gamma96"],
            "model_coef8": params_out["coef8"],
            "grid_enabled": bool(params_out.get("grid_enabled")),
            "grid": params_out.get("grid_1620") or [],
        }
        try:
            fitted_u8 = R._render_base(lin, look, T.NEUTRAL_ADJUST, (h, w, 3))
        except Exception as exc:
            raise StudioError(422, "render_failed", f"机内 Look 渲染失败：{exc}") from exc
        diff_u8 = np.clip(
            np.abs(fitted_u8.astype(np.int16) - target_u8.astype(np.int16)) * 4,
            0, 255).astype(np.uint8)
        out_dir = folder / "review_image"
        out_dir.mkdir(parents=True, exist_ok=True)
        for kind, arr_u8 in (("before", before_u8), ("target", target_u8),
                             ("fitted", fitted_u8), ("diff", diff_u8)):
            tmp = out_dir / f"{kind}.png.tmp"
            tmp.write_bytes(R._png_bytes(arr_u8))
            os.replace(tmp, out_dir / f"{kind}.png")
        metrics = {}
        try:
            ev = T.F.evaluate(
                fitted_u8.astype(np.float64) / 255.0,
                target_u8.astype(np.float64) / 255.0,
                T.F.luma_mask(target.reshape(-1, 3)))
            metrics = {
                "de00_mean": round(float(ev["de00_mean"]), 4),
                "de00_p95": round(float(ev["de00_p95"]), 4),
                "de76_mean": round(float(ev["de76_mean"]), 4),
            }
        except Exception:
            metrics = {}
        stamp = hashlib.sha256(data).hexdigest()[:12]
        base_url = f"/api/studio/drafts/{draft_id}/review-image"
        return {
            "filename": safe_name,
            "domain": domain,
            "width": int(w),
            "height": int(h),
            "metrics": metrics,
            "urls": {k: f"{base_url}/{k}?v={stamp}"
                     for k in ("before", "target", "fitted", "diff")},
        }

    def review_image_file(self, draft_id: str, kind: str) -> bytes:
        if kind not in ("before", "target", "fitted", "diff"):
            raise StudioError(404, "not_found", "预览图不存在")
        self.get_draft(draft_id)
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        path = folder / "review_image" / f"{kind}.png"
        if not path.is_file():
            raise StudioError(404, "not_found", "尚未生成所选样张的对比预览")
        return path.read_bytes()

    def result_file(self, draft_id: str, subpath: str) -> bytes:
        self.get_draft(draft_id)
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        base = (folder / "result").resolve()
        target = (base / subpath).resolve()
        try:
            target.relative_to(base)
        except ValueError as exc:
            raise StudioError(404, "not_found", "结果文件不存在") from exc
        if target.suffix.lower() != ".png" or not target.is_file():
            raise StudioError(404, "not_found", "结果文件不存在")
        return target.read_bytes()

    def export_bundle(self, draft_id: str, fmt: str = "v2") -> dict:
        fmt = (fmt or "v2").lower()
        if fmt not in ("v1", "v2"):
            raise StudioError(400, "bad_request", "format 只能是 v2 或 v1")
        draft = self.get_draft(draft_id)
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        if (draft.get("source") or {}).get("format") == "look":
            recipe = self._look_recipe_for_draft(draft)
            meta = draft.get("meta") or {}
            try:
                bundle = B.build_bundle([recipe], version=1 if fmt == "v1" else 2)
            except (B.BundleError, ValueError) as exc:
                raise StudioError(422, "export_failed", f"生成 {fmt} 包失败：{exc}") from exc
            safe = "".join(c for c in str(meta.get("look_id") or "look")
                           if c.isascii() and (c.isalnum() or c in "._-")).strip("._-") or "look"
            return {"data": bundle, "filename": f"{safe}_{fmt}.bin", "format": fmt}
        path = folder / "result" / "result.json"
        if not path.is_file():
            raise StudioError(404, "no_result", "尚无训练结果，无法导出")
        data = _read_json(path) or {}
        params_out = data.get("params_out")
        if not isinstance(params_out, dict):
            raise StudioError(422, "bad_result", "训练结果缺少配方参数")
        meta = draft.get("meta") or {}
        from . import training as T
        try:
            _recipe, bundle = T.build_single_pack(params_out, meta, version=2 if fmt == "v2" else 1)
        except ValueError as exc:
            raise StudioError(422, "export_failed", f"生成 {fmt} 包失败：{exc}") from exc
        safe = "".join(c for c in str(meta.get("look_id") or "look")
                       if c.isascii() and (c.isalnum() or c in "._-")).strip("._-") or "look"
        return {"data": bundle, "filename": f"{safe}_{fmt}.bin", "format": fmt}

    # ---------------- 验收入库 ----------------
    # ---------------- 规范化元信息 / AI 评价 ----------------
    def _raw_meta_for_draft(self, draft: dict, meta_core: dict, recipe: dict,
                            extra: dict | None = None) -> dict:
        raw = dict(draft.get("meta") or {})
        raw.update({
            "look_id": meta_core.get("look_id"),
            "look_name": meta_core.get("look_name"),
            "revision": meta_core.get("revision", 1),
        })
        src = draft.get("source") or {}
        raw.setdefault("source_filename", src.get("filename"))
        raw.setdefault("source_sha256", src.get("sha256"))
        fmt = str(src.get("format") or "").lower()
        if fmt in ("cube", "dcp"):
            raw.setdefault("source_form", fmt)
        elif draft.get("look"):
            raw.setdefault("source_form", "look_tune")
        origin = (draft.get("look") or {}).get("origin") or {}
        for key, val in origin.items():
            if key in ("filename",) and val:
                raw.setdefault("source_filename", val)
            elif key in ("license", "source_url", "author", "source_author") and val:
                raw.setdefault("source_author" if key == "author" else key, val)
        res = draft.get("result") or {}
        if res and not raw.get("pipeline"):
            raw["pipeline"] = {
                "tool": "a7c_lut_studio",
                "mode": res.get("mode") or res.get("mode_label"),
                "trained_at": res.get("trained_at"),
            }
        if extra:
            for key, val in extra.items():
                if val is not None:
                    raw.setdefault(key, val)
        return raw

    @staticmethod
    def _attach_norm_meta(meta_info: dict, norm: dict, evaluation: dict | None) -> None:
        prov = norm.get("provenance") or {}
        meta_info.update({
            "canonical_key": norm.get("canonical_key"),
            "brand": norm.get("brand"),
            "family": norm.get("family"),
            "variant": norm.get("variant"),
            "tags": norm.get("tags") or [],
            "look_type": norm.get("look_type") or "",
            "description": norm.get("description") or "",
            "source_form": prov.get("source_form") or "",
            "source_vendor": prov.get("source_vendor") or "",
            "source_author": prov.get("source_author") or "",
            "source_url": prov.get("source_url") or "",
            "license": prov.get("license") or "",
            "source_filename": prov.get("source_filename") or "",
            "source_sha256": prov.get("source_sha256") or "",
            "input_chain": prov.get("input_chain"),
            "pipeline": prov.get("pipeline"),
        })
        if evaluation:
            meta_info["evaluation"] = evaluation
            meta_info["eval_summary"] = {
                "verdict": evaluation.get("verdict"),
                "overall_score": evaluation.get("overall_score"),
                "model": evaluation.get("model"),
                "eval_dir": evaluation.get("eval_dir"),
            }

    def _normalized_meta(self, raw: dict, meta_core: dict, recipe: dict) -> dict:
        from . import taxonomy as TAX
        terms = None
        if self.store is not None:
            try:
                terms = self.store.list_taxonomy()
            except Exception:
                terms = None
        norm = TAX.normalize_record(
            raw, {"id": meta_core.get("look_id"), "name": meta_core.get("look_name"),
                  "recipe": recipe}, terms=terms)
        return norm

    @staticmethod
    def _pick_evaluation(draft: dict, body: dict, subject_sha: str,
                         folder: Path | None = None) -> dict | None:
        from . import look_eval as EV
        cands = []
        if isinstance(body, dict) and isinstance(body.get("evaluation"), dict):
            cands.append(body["evaluation"])
        if isinstance(draft.get("evaluation"), dict):
            cands.append(draft["evaluation"])
        if folder is not None:
            for rel in ("evaluations/latest.json",):
                p = folder / rel
                if p.is_file():
                    try:
                        cands.append(json.loads(p.read_text("utf-8")))
                    except (OSError, json.JSONDecodeError):
                        pass
        for rec in cands:
            sha = str(rec.get("subject_sha256") or "")
            if sha and sha == subject_sha:
                return rec
        try:
            hit = EV.load_latest_eval(EV.eval_root(), subject_sha)
        except Exception:
            hit = None
        if hit:
            return hit
        for rec in cands:
            if not rec.get("subject_sha256"):
                rec = dict(rec)
                rec["subject_sha256"] = subject_sha
                return rec
        return None

    def evaluate_draft(self, draft_id: str, body: dict) -> dict:
        """对草稿当前配方渲染评价包并调用视觉模型（不写相机）。"""
        from . import look_eval as EV
        from . import look_edit as LE
        from . import training as T
        draft = self.get_draft(draft_id)
        body = body if isinstance(body, dict) else {}
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        meta_core = draft.get("meta") or {}
        try:
            meta_core = C.validate_meta(
                meta_core,
                fallback_stem=Path((draft.get("source") or {}).get("filename") or "look").stem)
        except ValueError as exc:
            raise StudioError(400, "bad_meta", f"滤镜信息不合法：{exc}") from exc
        source = draft.get("source") or {}
        fmt = str(source.get("format") or "").lower()
        if fmt == "look":
            look = draft.get("look") or {}
            try:
                recipe = LE.bake_result(look.get("base"), look.get("controls"), meta_core)["recipe"]
            except ValueError as exc:
                raise StudioError(400, "bad_look", f"Look 参数不合法：{exc}") from exc
            source_path = None
            input_domain = "display"
        else:
            rp = folder / "result" / "result.json"
            if not rp.is_file():
                raise StudioError(409, "no_result", "尚无训练结果，无法评价")
            result = _read_json(rp) or {}
            params_out = result.get("params_out")
            if not isinstance(params_out, dict):
                raise StudioError(422, "bad_result", "训练结果缺少配方参数")
            try:
                recipe, _bundle = T.build_single_pack(params_out, meta_core, version=2)
            except Exception as exc:
                raise StudioError(422, "bad_result", f"生成配方失败：{exc}") from exc
            source_path = folder / (source.get("stored_name") or f"source.{fmt}")
            input_domain = str(draft.get("input_domain") or "display")
        raw = self._raw_meta_for_draft(draft, meta_core, recipe)
        cfg = EV.load_eval_config(body.get("config") if isinstance(body.get("config"), str) else None)
        if isinstance(body.get("config"), dict):
            cfg.update(body["config"])
        try:
            record = EV.evaluate_recipe(
                recipe, look_id=meta_core["look_id"], look_name=meta_core["look_name"],
                meta=raw, source_path=str(source_path) if source_path and source_path.is_file() else None,
                input_domain=input_domain, config=cfg,
                out_root=body.get("out_root"), render_only=bool(body.get("render_only")))
        except EV.EvaluationError as exc:
            raise StudioError(422, "eval_failed", str(exc)) from exc
        self.drafts.set_fields(draft_id, evaluation=record)
        return {"evaluation": record, "draft": self.get_draft(draft_id)}

    def _approve_look_draft(self, draft: dict, draft_id: str, body: dict) -> dict:
        from . import look_edit as LE
        look = draft.get("look") or {}
        meta = draft.get("meta") or {}
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound:
            folder = None
        try:
            meta = C.validate_meta(
                meta, fallback_stem=Path((draft.get("source") or {}).get("filename") or "look").stem)
            baked = LE.bake_result(look.get("base"), look.get("controls"), meta)
            recipe = baked["recipe"]
            bake_info = baked["bake"]
        except ValueError as exc:
            raise StudioError(400, "bad_look", f"Look 参数不合法：{exc}") from exc
        look_q = LE.look_quality(recipe)
        bake_q = bake_info.get("quality") or {}
        warnings = list(bake_q.get("warnings") or []) + list(look_q.get("warnings") or [])
        if any(w.get("severity") == "error" for w in warnings):
            level = "error"
        elif warnings:
            level = "warn"
        else:
            level = "ok"
        quality = {
            "level": level,
            "warnings": warnings,
            "stats": {**look_q.get("stats", {}), **(bake_q.get("stats") or {})},
        }
        errors = [w for w in warnings if w.get("severity") == "error"]
        force = bool(body.get("force"))
        if errors and not force:
            detail = "；".join(
                f"{w['label']}（{w.get('detail', '')}）" for w in errors)
            raise StudioError(
                409, "quality_gate",
                f"烘焙质量门禁未通过：{detail}。可降低调节幅度，或确认强制入库后重试")
        try:
            bundle = B.build_bundle([recipe], version=2)
        except (B.BundleError, ValueError) as exc:
            raise StudioError(422, "bad_pack", f"生成入库包失败：{exc}") from exc
        def _ascii_part(value) -> str:
            return "".join(
                ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "_"
                for ch in str(value or "")
            ).strip("._-")

        raw_name = body.get("pack_name")
        if raw_name is None or not str(raw_name).strip():
            derived = _ascii_part(meta.get("look_name"))[:56]
            if not derived:
                id_part = _ascii_part(meta.get("look_id"))[:40]
                derived = f"tune_{id_part}" if id_part else f"tune_{draft_id[:8]}"
            pack_name = derived.rstrip(".")
        else:
            pack_name = str(raw_name).strip()
        from store import StoreError, validate_pack_name
        err = validate_pack_name(pack_name)
        if err:
            raise StudioError(400, "bad_name", f"包名不合法：{err}")
        approved_at = _now()
        origin = dict(look.get("origin") or {})
        meta_info = {
            "schema": "studio-look/1",
            "draft_id": draft_id,
            "look_id": meta.get("look_id"),
            "display_name": meta.get("look_name"),
            "revision": meta.get("revision"),
            "source": {
                k: (draft.get("source") or {}).get(k)
                for k in ("filename", "format", "size", "sha256")
            },
            "input_domain": "look",
            "pre_adjust": None,
            "mode": "tune",
            "mode_label": "Look 微调",
            "trained_at": None,
            "duration_ms": None,
            "replay_passed": True,
            "quality": quality,
            "forced_approval": bool(errors and force),
            "forced_warnings": errors if (errors and force) else [],
            "bake": {
                "candidate": bake_info.get("candidate"),
                "metrics": bake_info.get("metrics"),
                "grid_rail_pct": bake_info.get("grid_rail_pct"),
                "lam": bake_info.get("lam"),
            },
            "metrics": {},
            "recipe": {
                "matrix": recipe["matrix"],
                "gamma96": recipe["gamma96"],
                "coef8": LE.model_coef8_from_recipe(recipe),
                "grid_stats": quality.get("stats"),
                "fit": None,
            },
            "training": {},
            "look_source": origin,
            "approved_at": approved_at,
        }
        subject_sha = LE.recipe_sha256(recipe)
        evaluation = self._pick_evaluation(draft, body, subject_sha, folder)
        raw_meta = self._raw_meta_for_draft(draft, meta, recipe, origin)
        norm = self._normalized_meta(raw_meta, meta, recipe)
        self._attach_norm_meta(meta_info, norm, evaluation)
        try:
            imported = self.store.import_pack(
                bundle, pack_name + ".bin", source="studio", meta=meta_info)
        except B.BundleError as exc:
            raise StudioError(422, "bad_pack", str(exc)) from exc
        except StoreError as exc:
            raise StudioError(400, "bad_request", str(exc)) from exc
        pack = imported["pack"]
        res_meta = {
            "mode": "tune",
            "mode_label": "Look 微调",
            "pack": pack,
            "pack_name": pack_name,
            "approved_at": approved_at,
            "quality": quality,
            "forced": bool(errors and force),
        }
        updated = self.drafts.set_fields(draft_id, status="approved", result=res_meta)
        return {"pack": pack, "duplicate": imported["duplicate"], "draft": updated}

    def approve_draft(self, draft_id: str, body: dict) -> dict:
        if self.store is None:
            raise StudioError(503, "store_unavailable", "素材库不可用")
        draft = self.get_draft(draft_id)
        if draft.get("status") == "approved":
            pack = (draft.get("result") or {}).get("pack")
            if pack:
                return {"pack": pack, "duplicate": True, "draft": draft}
            raise StudioError(409, "conflict", "草稿已入库")
        if not isinstance(body, dict):
            body = {}
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        if (draft.get("source") or {}).get("format") == "look":
            return self._approve_look_draft(draft, draft_id, body)
        result_path = folder / "result" / "result.json"
        if not result_path.is_file():
            raise StudioError(409, "no_result", "尚无训练结果，无法入库")
        result = _read_json(result_path) or {}
        params_out = result.get("params_out")
        if not isinstance(params_out, dict):
            raise StudioError(422, "bad_result", "训练结果缺少配方参数")
        meta = draft.get("meta") or {}
        try:
            meta = C.validate_meta(
                meta, fallback_stem=Path((draft.get("source") or {}).get("filename") or "look").stem)
        except ValueError as exc:
            raise StudioError(400, "bad_meta", f"滤镜信息不合法：{exc}") from exc
        from . import training as T
        try:
            tparams = T.load_training_params() if result.get("mode") == "precise" else None
        except Exception:
            tparams = None
        quality = result.get("quality") or T.evaluate_quality(result, tparams)
        errors = [w for w in (quality.get("warnings") or [])
                  if w.get("severity") == "error"]
        force = bool(body.get("force"))
        if errors and not force:
            detail = "；".join(f"{w.get('label')}：{w.get('detail')}" for w in errors)
            raise StudioError(
                409, "quality_gate",
                f"质量门禁未通过：{detail}。如确认仍要入库，请勾选强制入库后重试")
        try:
            recipe, bundle = T.build_single_pack(params_out, meta, version=2)
        except ValueError as exc:
            raise StudioError(422, "bad_pack", f"生成入库包失败：{exc}") from exc

        raw_name = body.get("pack_name")
        if raw_name is None or not str(raw_name).strip():
            def _ascii_part(value) -> str:
                return "".join(
                    ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "_"
                    for ch in str(value or "")
                ).strip("._-")

            derived = _ascii_part(meta.get("look_name"))[:56]
            if not derived:
                id_part = _ascii_part(meta.get("look_id"))[:40]
                derived = f"studio_{id_part}" if id_part else f"studio_{draft_id[:8]}"
            pack_name = derived[:56].rstrip(".")
        else:
            pack_name = str(raw_name).strip()
        from store import StoreError, validate_pack_name

        err = validate_pack_name(pack_name)
        if err:
            raise StudioError(400, "bad_name", f"包名不合法：{err}")

        approved_at = _now()
        metrics_summary = result.get("metrics_summary") or (draft.get("result") or {}).get("metrics") or {}
        recipe_summary = result.get("recipe_summary") or {}
        meta_info = {
            "schema": "studio-look/1",
            "draft_id": draft_id,
            "look_id": meta.get("look_id"),
            "display_name": meta.get("look_name"),
            "revision": meta.get("revision"),
            "source": {
                k: (draft.get("source") or {}).get(k)
                for k in ("filename", "format", "size", "sha256")
            },
            "input_domain": draft.get("input_domain"),
            "pre_adjust": draft.get("pre_adjust"),
            "mode": result.get("mode"),
            "mode_label": result.get("mode_label"),
            "trained_at": result.get("trained_at"),
            "duration_ms": result.get("duration_ms"),
            "replay_passed": (result.get("replay") or {}).get("passed"),
            "quality": quality,
            "forced_approval": bool(errors and force),
            "forced_warnings": [w for w in errors] if (errors and force) else [],
            "metrics": metrics_summary,
            "recipe": {
                "matrix": (result.get("params_out") or {}).get("matrix"),
                "gamma96": (result.get("params_out") or {}).get("gamma96"),
                "coef8": (result.get("params_out") or {}).get("coef8"),
                "grid_stats": (result.get("params_out") or {}).get("grid_stats"),
                "fit": recipe_summary.get("fit") or result.get("fit_info"),
            },
            "training": {
                k: (result.get("training") or {}).get(k)
                for k in ("frames", "pixels", "splits", "groups", "eval_frame", "synthetic")
            },
            "approved_at": approved_at,
        }
        from . import look_edit as LE
        subject_sha = LE.recipe_sha256(recipe)
        evaluation = self._pick_evaluation(draft, body, subject_sha, folder)
        raw_meta = self._raw_meta_for_draft(draft, meta, recipe)
        norm = self._normalized_meta(raw_meta, meta, recipe)
        self._attach_norm_meta(meta_info, norm, evaluation)
        try:
            imported = self.store.import_pack(
                bundle, pack_name + ".bin", source="studio", meta=meta_info)
        except B.BundleError as exc:
            raise StudioError(422, "bad_pack", str(exc)) from exc
        except StoreError as exc:
            raise StudioError(400, "bad_request", str(exc)) from exc
        pack = imported["pack"]
        res_meta = dict(draft.get("result") or {})
        res_meta.update({"pack": pack, "pack_name": pack_name, "approved_at": approved_at})
        updated = self.drafts.set_fields(draft_id, status="approved", result=res_meta)
        return {"pack": pack, "duplicate": imported["duplicate"], "draft": updated}
