"""滤镜工坊业务服务：配置摘要、导入校验与草稿生命周期（M0）。"""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import config as C
from .cube import validate_cube
from .dcp import validate_dcp
from .drafts import DraftConflict, DraftNotFound, DraftStore
from .errors import StudioError
from .preview import StudioPreviewService


class StudioService:
    def __init__(self, drafts_root: str | Path | None = None):
        self.drafts = DraftStore(drafts_root or C.drafts_dir())
        self.preview = StudioPreviewService()

    # ---------------- 配置 ----------------
    def config_payload(self) -> dict:
        base_pack = C.base_pack_path()
        frames = C.list_training_frames()
        return {
            "stage": "M0",
            "base_pack": {
                "ready": base_pack.is_file(),
                "filename": base_pack.name if base_pack.is_file() else None,
            },
            "training_params": {"ready": C.training_params_path().is_file()},
            "training_frames": {
                "items": frames,
                "builtin": sum(1 for f in frames if f["source"] == "builtin"),
                "local": sum(1 for f in frames if f["source"] == "local"),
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
            "features": {
                "preview": True,
                "quick_fit": False,
                "train": False,
                "approve": False,
                "v1_export": False,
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
        if kind != "builtin":
            raise StudioError(400, "bad_request", "预览当前仅支持内置 RAW 样张")
        builtin_id = str(image.get("id") or "iso100") if isinstance(image, dict) else "iso100"
        try:
            folder = self.drafts.draft_dir(draft_id)
        except DraftNotFound as exc:
            raise StudioError(404, "not_found", str(exc)) from exc
        return self.preview.render(draft_id, folder, draft, builtin_id,
                                   body.get("pre_adjust"))

    def preview_png(self, pid: str, kind: str) -> bytes:
        return self.preview.get_png(pid, kind)

    def delete_draft(self, draft_id: str) -> bool:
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
