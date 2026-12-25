#!/usr/bin/env python3
"""A7C LUT Studio 本地服务。

用法：
  python backend/server.py [--host 127.0.0.1] [--port 8765] [--db PATH]

仅依赖 Python 标准库 + numpy / Pillow；默认只监听本机回环地址。
前端构建产物位于 static/（frontend/ 由 Vite 构建输出），提供四个页面：
预览工作台、相机、素材库、组包。
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import threading
import time
import urllib.error
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import bundle as B  # noqa: E402
import photo_dlna as PD  # noqa: E402
import render as R  # noqa: E402
import store as S  # noqa: E402
from studio.errors import StudioError  # noqa: E402
from studio.service import StudioService  # noqa: E402

PROJECT_ROOT = HERE.parent
STATIC_DIR = PROJECT_ROOT / "static"
DEFAULT_DB = PROJECT_ROOT / "data" / "lut_library.db"
# 照片接收（DLNA）：相机 Send to Smartphone 热点默认地址
PHOTO_DLNA_HOST = PD.DEFAULT_HOST
PHOTO_DLNA_PORT = PD.DEFAULT_PORT
# 内置预览图：梳理 assets/ 下的 *.arw，预处理产物统一放在 assets/previews/
BUILTIN_DIR = Path(os.environ.get("LUT_STUDIO_BUILTIN_DIR", "").strip()
                   or (PROJECT_ROOT / "assets"))
BUILTIN_CACHE_DIR = BUILTIN_DIR / "previews"
DEFAULT_BUILTIN_ID = "iso100"
_BUILTIN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MAX_IMPORT_BYTES = 65536
MAX_IMAGE_BYTES = 40 * 1024 * 1024
MAX_ARW_BYTES = 128 * 1024 * 1024
MAX_JSON_BYTES = 1 * 1024 * 1024
MAX_STUDIO_IMPORT_BYTES = 64 * 1024 * 1024
MAX_RENDER_LOOKS = 6
RESULT_CACHE_MAX = 12

_result_cache: "OrderedDict[str, dict]" = OrderedDict()
# 渲染含大量 numpy 数组运算，串行执行避免并发渲染瞬时占用过高内存/触发原生库崩溃
_render_lock = threading.Lock()
_default_lock = threading.Lock()


def _builtin_files() -> list[Path]:
    """assets/ 下的内置 RAW（*.arw），默认图 iso100 排最前，其余按文件名排序。"""
    if not BUILTIN_DIR.is_dir():
        return []
    files = [p for p in BUILTIN_DIR.iterdir()
             if p.is_file() and p.suffix.lower() == ".arw"]
    files.sort(key=lambda p: (0 if p.stem.lower() == DEFAULT_BUILTIN_ID else 1, p.name.lower()))
    return files


def _default_builtin_path() -> Path | None:
    files = _builtin_files()
    return files[0] if files else None


def _builtin_cache_paths(stem: str) -> tuple[Path, Path, Path]:
    return (
        BUILTIN_CACHE_DIR / f"{stem}_preview.png",
        BUILTIN_CACHE_DIR / f"{stem}_preview.json",
        BUILTIN_CACHE_DIR / f"{stem}_raw_linear.npz",
    )


def _resolve_builtin(builtin_id: str) -> Path:
    bid = (builtin_id or "").strip()
    if not bid or not _BUILTIN_ID_RE.match(bid) or bid in (".", ".."):
        raise ApiError(400, "bad_request", "内置图 ID 不合法")
    for p in _builtin_files():
        if p.stem == bid:
            return p
    raise ApiError(404, "not_found", f"内置图不存在：{bid}")


def _ensure_builtin_preview(path: Path) -> dict:
    """预处理单个内置 RAW：解码原图 PNG + 缓存线性域数组，源文件更新后自动重建。"""
    png_path, meta_path, cache_npz = _builtin_cache_paths(path.stem)
    with _default_lock:
        src_mtime = path.stat().st_mtime
        meta = None
        if meta_path.is_file() and png_path.is_file():
            try:
                meta = json.loads(meta_path.read_text("utf-8"))
            except Exception:
                meta = None
            if meta is not None and png_path.stat().st_mtime >= src_mtime:
                meta.update({"id": path.stem, "filename": path.name, "name": path.stem,
                             "size": path.stat().st_size})
                return meta
        BUILTIN_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        data = path.read_bytes()
        try:
            with _render_lock:
                result = R.render_original(data, name=path.name, arw_cache=cache_npz)
        except R.ArwUnavailable as exc:
            raise ApiError(503, "arw_unavailable", str(exc)) from exc
        except R.RenderError as exc:
            raise ApiError(422, "bad_image", str(exc)) from exc
        png_path.write_bytes(result["before_png"])
        meta = {
            "width": result["width"],
            "height": result["height"],
            "orig_width": result["orig_width"],
            "orig_height": result["orig_height"],
            "domain": result["domain"],
        }
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        meta.update({"id": path.stem, "filename": path.name, "name": path.stem,
                     "size": path.stat().st_size})
        return meta


def _builtin_payload(path: Path) -> dict:
    default = _default_builtin_path()
    base = {
        "id": path.stem,
        "filename": path.name,
        "name": path.stem,
        "size": path.stat().st_size if path.is_file() else 0,
        "default": bool(default and default.stem == path.stem),
        "ready": False,
    }
    try:
        meta = _ensure_builtin_preview(path)
    except ApiError as exc:
        base["error"] = exc.message
        return base
    payload = {**base, **{k: meta[k] for k in (
        "width", "height", "orig_width", "orig_height", "domain")}, "ready": True}
    payload["urls"] = {
        "before": f"/api/preview/builtin/{quote(path.stem)}/preview",
        "raw": f"/api/preview/builtin/{quote(path.stem)}/raw",
    }
    return payload


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _cache_put(entry_id: str, data: dict) -> None:
    _result_cache[entry_id] = data
    _result_cache.move_to_end(entry_id)
    while len(_result_cache) > RESULT_CACHE_MAX:
        _result_cache.popitem(last=False)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LutPlatform/1.0"

    # ---------------- 基础响应 ----------------
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        extra = dict(extra or {})
        cache_control = extra.pop("Cache-Control", "no-store")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _json(self, status: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, code: str, message: str):
        self._json(status, {"ok": False, "error": code, "message": message})

    def log_message(self, fmt, *args):  # noqa: A003
        sys.stderr.write("[lut-platform] %s - %s\n" % (self.address_string(), fmt % args))

    # ---------------- 请求体 ----------------
    def _content_length(self) -> int:
        raw = self.headers.get("Content-Length")
        if raw is None:
            return 0
        try:
            n = int(raw)
        except ValueError as exc:
            raise ApiError(400, "bad_request", "Content-Length 非法") from exc
        if n < 0:
            raise ApiError(400, "bad_request", "Content-Length 非法")
        return n

    def _read_body(self, max_bytes: int) -> bytes:
        n = self._content_length()
        if n > max_bytes:
            raise ApiError(413, "too_large", f"请求体超过 {max_bytes} 字节上限")
        if n == 0:
            return b""
        data = self.rfile.read(n)
        if len(data) != n:
            raise ApiError(400, "bad_request", "请求体不完整")
        return data

    def _read_json_body(self) -> dict:
        body = self._read_body(MAX_JSON_BYTES)
        try:
            req = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(400, "bad_request", f"JSON 解析失败: {exc}") from exc
        if not isinstance(req, dict):
            raise ApiError(400, "bad_request", "请求体必须是 JSON 对象")
        return req

    def _attachment_disposition(self, filename: str) -> str:
        safe = "".join(c for c in str(filename or "") if c not in '\\/:*?"<>|\r\n') or "download"
        ascii_name = safe.encode("ascii", "ignore").decode() or "download"
        return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(safe)}'

    def _photo_error(self, exc: PD.PhotoError):
        status = {
            "bad_request": 400,
            "no_files": 400,
            "too_many": 400,
            "not_found": 404,
            "no_file": 404,
            "no_thumbnail": 404,
            "too_large": 413,
        }.get(exc.code, 502)
        raise ApiError(status, exc.code, exc.message) from exc

    # ---------------- 路由 ----------------
    def do_GET(self):  # noqa: N802
        try:
            self._route_get()
        except ApiError as exc:
            self._error(exc.status, exc.code, exc.message)
        except Exception as exc:  # pragma: no cover - 兜底
            self._error(500, "internal", f"服务器内部错误: {exc}")

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_POST(self):  # noqa: N802
        try:
            self._route_post()
        except ApiError as exc:
            self._error(exc.status, exc.code, exc.message)
        except Exception as exc:  # pragma: no cover - 兜底
            self._error(500, "internal", f"服务器内部错误: {exc}")

    def do_DELETE(self):  # noqa: N802
        try:
            self._route_delete()
        except ApiError as exc:
            self._error(exc.status, exc.code, exc.message)
        except Exception as exc:  # pragma: no cover - 兜底
            self._error(500, "internal", f"服务器内部错误: {exc}")

    def do_PATCH(self):  # noqa: N802
        try:
            self._route_patch()
        except ApiError as exc:
            self._error(exc.status, exc.code, exc.message)
        except Exception as exc:  # pragma: no cover - 兜底
            self._error(500, "internal", f"服务器内部错误: {exc}")

    # ---------------- 滤镜工坊 ----------------
    def _studio(self):
        if getattr(self.server, "studio", None) is None:
            self.server.studio = StudioService(store=self.server.store)
        return self.server.studio

    def _studio_call(self, fn):
        try:
            return fn()
        except StudioError as exc:
            raise ApiError(exc.status, exc.code, exc.message) from exc

    def _route_get(self):
        parts = urlsplit(self.path)
        path = parts.path
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if path == "/api/preview/builtin":
            items = [_builtin_payload(p) for p in _builtin_files()]
            return self._json(200, {"ok": True, "items": items})
        if path.startswith("/api/preview/builtin/"):
            segs = [s for s in path[len("/api/preview/builtin/"):].split("/") if s]
            if len(segs) == 2 and segs[1] in ("preview", "raw"):
                p = _resolve_builtin(unquote(segs[0]))
                if segs[1] == "preview":
                    png = _builtin_cache_paths(p.stem)[0]
                    if not png.is_file():
                        _ensure_builtin_preview(p)
                    return self._send(200, png.read_bytes(), "image/png")
                return self._send(200, p.read_bytes(), "application/octet-stream",
                                  {"Content-Disposition": f'inline; filename="{p.name}"'})
            if len(segs) == 1:
                p = _resolve_builtin(unquote(segs[0]))
                return self._json(200, {"ok": True, "item": _builtin_payload(p)})
        if path == "/api/preview/default-original":
            default_path = _default_builtin_path()
            if default_path is None:
                raise ApiError(404, "not_found", "未找到内置预览图")
            payload = _builtin_payload(default_path)
            if not payload.get("ready"):
                raise ApiError(503, "arw_unavailable", payload.get("error") or "默认预览图尚未就绪")
            return self._json(200, {"ok": True, **payload})
        if path == "/api/preview/default-preview":
            default_path = _default_builtin_path()
            if default_path is None:
                raise ApiError(404, "not_found", "未找到内置预览图")
            png = _builtin_cache_paths(default_path.stem)[0]
            if not png.is_file():
                _ensure_builtin_preview(default_path)
            return self._send(200, png.read_bytes(), "image/png")
        if path == "/api/preview/default":
            default_path = _default_builtin_path()
            if default_path is None or not default_path.is_file():
                raise ApiError(404, "not_found", "未找到内置预览图")
            return self._send(200, default_path.read_bytes(), "application/octet-stream",
                              {"Content-Disposition": f'inline; filename="{default_path.name}"'})
        if path == "/api/library/packs":
            return self._json(200, {"ok": True, "packs": self.server.store.list_packs()})
        if path.startswith("/api/library/packs/"):
            rest = path[len("/api/library/packs/"):]
            segs = [s for s in rest.split("/") if s]
            if len(segs) == 1 and segs[0].isdigit():
                pack = self.server.store.get_pack(int(segs[0]))
                return self._json(200, {"ok": True, "pack": pack})
            if len(segs) == 2 and segs[0].isdigit() and segs[1] == "download":
                fmt = parse_qs(parts.query).get("format", ["v2"])[0]
                return self._download_pack(int(segs[0]), fmt)
        if path == "/api/library/looks":
            qs = parse_qs(parts.query)
            q = qs.get("q", [""])[0]
            looks = self.server.store.list_looks(
                q,
                brand=qs.get("brand", [None])[0],
                family=qs.get("family", [None])[0],
                tag=qs.get("tag", [None])[0],
                eval_status=qs.get("eval_status", [None])[0])
            return self._json(200, {"ok": True, "looks": looks})
        if path.startswith("/api/library/looks/"):
            rest = path[len("/api/library/looks/"):].strip("/")
            segs = [s for s in rest.split("/") if s]
            if len(segs) == 1 and segs[0].isdigit():
                return self._send_look_detail(int(segs[0]))
            if len(segs) == 2 and segs[0].isdigit() and segs[1] == "evaluations":
                looks = self.server.store.list_evaluations(int(segs[0]))
                return self._json(200, {"ok": True, "evaluations": looks})
        if path == "/api/library/taxonomy":
            facet = parse_qs(parts.query).get("facet", [None])[0]
            return self._json(200, {"ok": True, "terms": self.server.store.list_taxonomy(facet)})
        if path == "/api/photos/library":
            payload = self.server.photo_state.library_payload()
            return self._json(200, {"ok": True, **payload})
        if path.startswith("/api/photos/download/"):
            segs = [s for s in path[len("/api/photos/download/"):].split("/") if s]
            if len(segs) == 1:
                try:
                    job = self.server.photo_state.job_payload(segs[0])
                except PD.PhotoError as exc:
                    self._photo_error(exc)
                return self._json(200, {"ok": True, "job": job})
            if len(segs) == 2 and segs[1] == "file":
                return self._photo_job_file(segs[0])
            raise ApiError(404, "not_found", "接口不存在")
        if path.startswith("/api/photos/"):
            segs = [s for s in path[len("/api/photos/"):].split("/") if s]
            if len(segs) == 2 and segs[1] == "thumb":
                return self._photo_thumb(unquote(segs[0]))
            if len(segs) == 2 and segs[1] == "download":
                fmt = parse_qs(parts.query).get("format", ["jpg"])[0]
                return self._photo_single_download(unquote(segs[0]), fmt)
            raise ApiError(404, "not_found", "接口不存在")
        if path.startswith("/api/library/evaluations/"):
            segs = [s for s in path[len("/api/library/evaluations/"):].strip("/").split("/") if s]
            if len(segs) == 1 and segs[0].isdigit():
                try:
                    ev = self.server.store.get_evaluation(int(segs[0]))
                except S.StoreError as exc:
                    raise ApiError(404, "not_found", str(exc)) from exc
                return self._json(200, {"ok": True, "evaluation": ev})
            if len(segs) >= 3 and segs[0].isdigit() and segs[1] == "asset":
                return self._send_eval_asset(int(segs[0]), "/".join(segs[2:]))
        if path.startswith("/api/render/result/"):
            rest = path[len("/api/render/result/"):]
            segs = [s for s in rest.split("/") if s]
            if len(segs) >= 2:
                return self._serve_render_result(segs[0], "/".join(segs[1:]))
        if path == "/api/studio/config":
            service = self._studio()
            payload = self._studio_call(lambda: service.config_payload())
            return self._json(200, {"ok": True, **payload})
        if path.startswith("/api/studio/preview/"):
            segs = [s for s in path[len("/api/studio/preview/"):].split("/") if s]
            if len(segs) == 2:
                service = self._studio()
                png = self._studio_call(lambda: service.preview_png(segs[0], segs[1]))
                return self._send(200, png, "image/png",
                                  {"Cache-Control": "private, max-age=3600, immutable"})
            raise ApiError(404, "not_found", "预览结果不存在")
        if path == "/api/studio/drafts":
            service = self._studio()
            drafts = self._studio_call(lambda: service.list_drafts())
            return self._json(200, {"ok": True, "drafts": drafts})
        if path.startswith("/api/studio/frames/"):
            segs = [s for s in path[len("/api/studio/frames/"):].split("/") if s]
            if len(segs) == 2 and segs[1] == "preview":
                frame_id = unquote(segs[0])
                service = self._studio()
                png = self._studio_call(lambda: service.frame_preview_png(frame_id))
                return self._send(200, png, "image/png",
                                  {"Cache-Control": "private, max-age=3600, immutable"})
        if path.startswith("/api/studio/drafts/"):
            segs = [s for s in path[len("/api/studio/drafts/"):].split("/") if s]
            if len(segs) == 1:
                service = self._studio()
                draft = self._studio_call(lambda: service.get_draft(segs[0]))
                return self._json(200, {"ok": True, "draft": draft})
            if len(segs) >= 2 and segs[1] == "job":
                service = self._studio()
                payload = self._studio_call(lambda: service.job_status(segs[0]))
                return self._json(200, {"ok": True, **payload})
            if len(segs) >= 2 and segs[1] == "result":
                service = self._studio()
                if len(segs) == 2:
                    payload = self._studio_call(lambda: service.result_payload(segs[0]))
                    return self._json(200, {"ok": True, **payload})
                subpath = unquote("/".join(segs[2:]))
                png = self._studio_call(lambda: service.result_file(segs[0], subpath))
                return self._send(200, png, "image/png",
                                  {"Cache-Control": "private, max-age=3600, immutable"})
            if len(segs) == 3 and segs[1] == "review-image":
                service = self._studio()
                png = self._studio_call(lambda: service.review_image_file(segs[0], segs[2]))
                return self._send(200, png, "image/png",
                                  {"Cache-Control": "private, max-age=3600, immutable"})
            if len(segs) == 2 and segs[1] == "export":
                fmt = parse_qs(parts.query).get("format", ["v2"])[0]
                service = self._studio()
                exp = self._studio_call(lambda: service.export_bundle(segs[0], fmt))
                return self._send_download(exp["data"], exp["filename"])
            raise ApiError(404, "not_found", "接口不存在")
        if path.startswith("/api/"):
            raise ApiError(404, "not_found", "接口不存在")
        return self._serve_static(path)

    def _route_post(self):
        parts = urlsplit(self.path)
        path = parts.path
        if path.startswith("/api/library/import/"):
            filename = unquote(path[len("/api/library/import/"):])
            return self._import_pack(filename)
        if path == "/api/library/build":
            return self._build_pack()
        if path == "/api/render/preview":
            return self._render_preview(parts.query)
        if path == "/api/render/hd":
            return self._render_hd(parts.query)
        if path == "/api/render/original":
            return self._render_original(parts.query)
        if path == "/api/photos/connect":
            return self._photo_connect()
        if path == "/api/photos/disconnect":
            if self.headers.get("Content-Length"):
                self._read_body(MAX_JSON_BYTES)
            return self._json(200, {"ok": True, **self.server.photo_state.disconnect()})
        if path == "/api/photos/download":
            req = self._read_json_body()
            try:
                job = self.server.photo_state.start_download(req.get("ids"), req.get("format", "jpg"))
            except PD.PhotoError as exc:
                self._photo_error(exc)
            return self._json(200, {"ok": True, "job": job})
        if path == "/api/studio/import":
            filename = parse_qs(parts.query).get("filename", [""])[0]
            data = self._read_body(MAX_STUDIO_IMPORT_BYTES)
            service = self._studio()
            result = self._studio_call(lambda: service.import_file(filename, data))
            return self._json(200, {"ok": True, **result})
        if path == "/api/studio/frames/import":
            filename = parse_qs(parts.query).get("filename", [""])[0]
            data = self._read_body(MAX_ARW_BYTES)
            service = self._studio()
            result = self._studio_call(lambda: service.import_frame(filename, data))
            return self._json(200, {"ok": True, **result})
        if path == "/api/studio/looks/from-library":
            body = self._read_body(MAX_JSON_BYTES)
            try:
                req = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ApiError(400, "bad_request", f"JSON 解析失败: {exc}") from exc
            if not isinstance(req, dict):
                raise ApiError(400, "bad_request", "请求体必须是 JSON 对象")
            service = self._studio()
            result = self._studio_call(
                lambda: service.import_look_from_library(req.get("look_id")))
            return self._json(200, {"ok": True, **result})
        if path == "/api/studio/style/parse":
            body = self._read_body(MAX_JSON_BYTES)
            try:
                req = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ApiError(400, "bad_request", f"JSON 解析失败: {exc}") from exc
            if not isinstance(req, dict):
                raise ApiError(400, "bad_request", "请求体必须是 JSON 对象")
            service = self._studio()
            result = self._studio_call(
                lambda: service.parse_external_style(req.get("draft_id") or "", req))
            return self._json(200, {"ok": True, **result})
        if path == "/api/studio/style/simulate":
            qs = parse_qs(parts.query)
            draft_id = qs.get("draft_id", [""])[0]
            filename = qs.get("filename", [""])[0]
            data = self._read_body(MAX_STUDIO_IMPORT_BYTES)
            service = self._studio()
            result = self._studio_call(
                lambda: service.simulate_style_from_reference(draft_id, filename, data))
            return self._json(200, {"ok": True, **result})
        if path in ("/api/studio/looks/inspect", "/api/studio/looks/import"):
            qs = parse_qs(parts.query)
            filename = qs.get("filename", [""])[0]
            data = self._read_body(MAX_STUDIO_IMPORT_BYTES)
            service = self._studio()
            if path.endswith("/inspect"):
                result = self._studio_call(
                    lambda: service.inspect_look_bundle(filename, data))
            else:
                result = self._studio_call(
                    lambda: service.import_look_upload(filename, data, qs.get("slot", [None])[0]))
            return self._json(200, {"ok": True, **result})
        if path.startswith("/api/studio/drafts/"):
            segs = [s for s in path[len("/api/studio/drafts/"):].split("/") if s]
            if len(segs) == 2 and segs[1] == "review-image":
                qs = parse_qs(parts.query)
                filename = qs.get("filename", [""])[0]
                is_arw = filename.lower().endswith(".arw")
                data = self._read_body(MAX_ARW_BYTES if is_arw else MAX_IMAGE_BYTES)
                service = self._studio()
                result = self._studio_call(
                    lambda: service.render_review_image(segs[0], filename, data))
                return self._json(200, {"ok": True, **result})
            if len(segs) == 2 and segs[1] in ("preview", "train", "approve",
                                              "look-preview", "evaluate"):
                body = self._read_body(MAX_JSON_BYTES)
                try:
                    req = json.loads(body.decode("utf-8") or "{}")
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ApiError(400, "bad_request", f"JSON 解析失败: {exc}") from exc
                service = self._studio()
                if segs[1] == "preview":
                    result = self._studio_call(lambda: service.render_preview(segs[0], req))
                elif segs[1] == "train":
                    result = self._studio_call(lambda: service.start_training(segs[0], req))
                elif segs[1] == "look-preview":
                    result = self._studio_call(lambda: service.render_look_preview(segs[0], req))
                elif segs[1] == "evaluate":
                    result = self._studio_call(lambda: service.evaluate_draft(segs[0], req))
                else:
                    result = self._studio_call(lambda: service.approve_draft(segs[0], req))
                return self._json(200, {"ok": True, **result})
            if len(segs) == 2 and segs[1] == "copy":
                if self.headers.get("Content-Length"):
                    self._read_body(MAX_JSON_BYTES)
                service = self._studio()
                result = self._studio_call(lambda: service.copy_draft(segs[0]))
                return self._json(200, {"ok": True, **result})
            if len(segs) == 2 and segs[1] == "cancel":
                if self.headers.get("Content-Length"):
                    self._read_body(MAX_JSON_BYTES)
                service = self._studio()
                result = self._studio_call(lambda: service.cancel_training(segs[0]))
                return self._json(200, {"ok": True, **result})
        raise ApiError(404, "not_found", "接口不存在")

    def _route_patch(self):
        parts = urlsplit(self.path)
        path = parts.path
        if path.startswith("/api/library/packs/") or path.startswith("/api/library/looks/"):
            body = self._read_body(MAX_JSON_BYTES)
            try:
                patch = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ApiError(400, "bad_request", f"JSON 解析失败: {exc}") from exc
            if not isinstance(patch, dict):
                raise ApiError(400, "bad_request", "请求体必须是 JSON 对象")
            try:
                if path.startswith("/api/library/packs/"):
                    seg = path[len("/api/library/packs/"):].strip("/")
                    if not seg.isdigit():
                        raise ApiError(404, "not_found", "接口不存在")
                    pack = self.server.store.update_pack(int(seg), patch)
                    return self._json(200, {"ok": True, "pack": pack})
                seg = path[len("/api/library/looks/"):].strip("/")
                if not seg.isdigit():
                    raise ApiError(404, "not_found", "接口不存在")
                look_db_id = int(seg)
                meta_keys = {
                    "canonical_key", "brand", "family", "variant", "tags",
                    "look_type", "description", "source_form", "source_vendor",
                    "source_author", "source_url", "license", "source_filename",
                    "source_sha256", "input_chain", "pipeline",
                }
                core_patch = {k: v for k, v in patch.items() if k in ("name", "look_id")}
                meta_patch = {k: v for k, v in patch.items() if k in meta_keys}
                if core_patch:
                    updated = self.server.store.update_look(look_db_id, core_patch)
                    look = updated["look"]
                    pack = updated["pack"]
                else:
                    look = self.server.store.get_look(look_db_id)
                    pack = self.server.store.get_pack(look["pack_id"])
                if meta_patch:
                    self.server.store.set_look_metadata(look_db_id, meta_patch)
                    look = self.server.store.get_look(look_db_id)
                keys = ("id", "pack_id", "pack_name", "pack_version", "slot", "look_id",
                        "name", "code", "look_crc", "revision", "grid_enabled", "is_v2",
                        "contrast", "highlights", "shadows", "saturation", "fade",
                        "strength10", "canonical_key", "brand", "family", "variant",
                        "family_label", "family_label_zh", "tags", "provenance",
                        "eval_status", "eval_score", "eval_verdict", "latest_evaluation")
                return self._json(200, {
                    "ok": True,
                    "look": {k: look.get(k) for k in keys},
                    "pack": pack,
                })
            except S.StoreError as exc:
                msg = str(exc)
                status = 404 if "不存在" in msg else 400
                raise ApiError(status, "not_found" if status == 404 else "bad_request", msg) from exc
        if path.startswith("/api/studio/drafts/"):
            segs = [s for s in path[len("/api/studio/drafts/"):].split("/") if s]
            if len(segs) == 1:
                body = self._read_body(MAX_JSON_BYTES)
                try:
                    patch = json.loads(body.decode("utf-8") or "{}")
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ApiError(400, "bad_request", f"JSON 解析失败: {exc}") from exc
                if not isinstance(patch, dict):
                    raise ApiError(400, "bad_request", "请求体必须是 JSON 对象")
                service = self._studio()
                draft = self._studio_call(lambda: service.update_draft(segs[0], patch))
                return self._json(200, {"ok": True, "draft": draft})
        raise ApiError(404, "not_found", "接口不存在")

    def _route_delete(self):
        path = urlsplit(self.path).path
        if path.startswith("/api/studio/drafts/"):
            seg = path[len("/api/studio/drafts/"):].strip("/")
            if seg and "/" not in seg:
                service = self._studio()
                self._studio_call(lambda: service.delete_draft(seg))
                return self._json(200, {"ok": True, "deleted": seg})
        if path.startswith("/api/studio/frames/"):
            seg = unquote(path[len("/api/studio/frames/"):].strip("/"))
            if seg.startswith("custom:") and "/" not in seg:
                service = self._studio()
                result = self._studio_call(lambda: service.delete_custom_frame(seg))
                return self._json(200, {"ok": True, **result})
        if path.startswith("/api/library/packs/"):
            seg = path[len("/api/library/packs/"):].strip("/")
            if seg.isdigit():
                ok = self.server.store.delete_pack(int(seg))
                if not ok:
                    raise ApiError(404, "not_found", "包不存在")
                return self._json(200, {"ok": True, "deleted": int(seg)})
        raise ApiError(404, "not_found", "接口不存在")

    # ---------------- 静态资源（Vite 构建产物 + SPA 回退） ----------------
    def _serve_static(self, url_path: str):
        root = STATIC_DIR.resolve()
        index = root / "index.html"
        if not index.is_file():
            raise ApiError(404, "not_found",
                           "缺少前端构建产物，请先在 frontend/ 执行 npm run build")
        rel = unquote(url_path).lstrip("/") or "index.html"
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise ApiError(404, "not_found", "资源不存在") from None
        if not target.is_file():
            # 带扩展名的资源缺失按 404 处理；其余路径交给前端路由
            if "." in Path(rel).name or rel.startswith("assets/"):
                raise ApiError(404, "not_found", f"缺少静态文件 {rel}")
            target = index
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in (
                "application/javascript", "application/json", "image/svg+xml"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    # ---------------- 包库 ----------------
    def _import_pack(self, filename: str):
        filename = filename.strip()
        if not filename or "/" in filename or "\\" in filename:
            raise ApiError(400, "bad_name", "文件名不合法")
        if not filename.lower().endswith(".bin"):
            raise ApiError(400, "bad_name", "只支持 .bin 文件")
        if len(filename) > 200:
            raise ApiError(400, "bad_name", "文件名过长")
        data = self._read_body(MAX_IMPORT_BYTES)
        if not data:
            raise ApiError(400, "bad_request", "请求体为空")
        try:
            result = self.server.store.import_pack(data, filename, source="import")
        except B.BundleError as exc:
            raise ApiError(422, "bad_pack", str(exc)) from exc
        except S.StoreError as exc:
            raise ApiError(400, "bad_request", str(exc)) from exc
        self._json(200, {"ok": True, **result})

    def _send_download(self, raw: bytes, filename: str):
        safe = "".join(c for c in filename if c not in '\\/:*?"<>|\r\n')
        if not safe.lower().endswith(".bin"):
            safe += ".bin"
        ascii_name = safe.encode("ascii", "ignore").decode() or "pack.bin"
        disposition = (f'attachment; filename="{ascii_name}"; '
                       f"filename*=UTF-8''{quote(safe)}")
        self._send(200, raw, "application/octet-stream",
                   {"Content-Disposition": disposition})

    def _download_pack(self, pack_id: int, fmt: str = "v2"):
        try:
            raw, filename = self.server.store.get_pack_raw(pack_id)
        except S.StoreError as exc:
            raise ApiError(404, "not_found", str(exc)) from exc
        fmt = (fmt or "v2").lower()
        if fmt == "v1":
            try:
                raw = B.export_bundle_v1(raw)
            except B.BundleError as exc:
                raise ApiError(422, "bad_pack", f"无法转换 v1 兼容包：{exc}") from exc
            stem = filename[:-4] if filename.lower().endswith(".bin") else filename
            filename = stem + "_v1.bin"
        elif fmt != "v2":
            raise ApiError(400, "bad_request", "format 只能是 v2 或 v1")
        self._send_download(raw, filename)

    def _send_look_detail(self, look_id: int):
        try:
            look = self.server.store.get_look(look_id)
        except S.StoreError as exc:
            raise ApiError(404, "not_found", str(exc)) from exc
        keys = ("id", "pack_id", "pack_name", "pack_version", "slot", "look_id",
                "name", "code", "look_crc", "revision", "grid_enabled", "is_v2",
                "contrast", "highlights", "shadows", "saturation", "fade",
                "strength10", "canonical_key", "brand", "family", "variant",
                "provenance", "tags", "evaluations", "latest_evaluation",
                "eval_status", "eval_score", "eval_verdict")
        self._json(200, {"ok": True, "look": {k: look.get(k) for k in keys}})

    def _send_eval_asset(self, eval_id: int, rel: str):
        try:
            ev = self.server.store.get_evaluation(eval_id)
        except S.StoreError as exc:
            raise ApiError(404, "not_found", str(exc)) from exc
        base = Path(str(ev.get("eval_dir") or ""))
        if not base.is_dir():
            raise ApiError(404, "not_found", "评价资产目录不存在")
        target = (base / unquote(rel)).resolve()
        try:
            target.relative_to(base.resolve())
        except ValueError:
            raise ApiError(404, "not_found", "评价资产路径不合法") from None
        if not target.is_file():
            raise ApiError(404, "not_found", "评价资产不存在")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self._send(200, target.read_bytes(), ctype,
                   {"Cache-Control": "private, max-age=3600, immutable"})

    def _build_pack(self):
        body = self._read_body(MAX_JSON_BYTES)
        try:
            req = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(400, "bad_request", f"JSON 解析失败: {exc}") from exc
        if not isinstance(req, dict):
            raise ApiError(400, "bad_request", "请求体必须是 JSON 对象")
        name = str(req.get("name", "")).strip()
        err = S.validate_pack_name(name)
        if err:
            raise ApiError(400, "bad_name", err)
        try:
            version = int(req.get("version", 2))
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "bad_request", "version 只能是 1 或 2") from exc
        if version not in (1, 2):
            raise ApiError(400, "bad_request", "version 只能是 1 或 2")
        raw_ids = req.get("look_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ApiError(400, "bad_request", "look_ids 不能为空")
        if len(raw_ids) > B.MAX_CAMERA_LOOKS:
            raise ApiError(400, "too_many", f"最多选择 {B.MAX_CAMERA_LOOKS} 个 look")
        try:
            look_ids = [int(v) for v in raw_ids]
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "bad_request", "look_ids 必须是整数数组") from exc
        if len(set(look_ids)) != len(look_ids):
            raise ApiError(400, "bad_request", "look_ids 中存在重复项")
        try:
            result = self.server.store.build_pack(name, look_ids, version=version)
        except B.BundleError as exc:
            raise ApiError(422, "bad_pack", str(exc)) from exc
        except S.StoreError as exc:
            raise ApiError(400, "bad_request", str(exc)) from exc
        info = result["bundle"]
        pack = result["pack"]
        self._json(200, {
            "ok": True,
            "duplicate": result["duplicate"],
            "pack": pack,
            "bundle": {
                "version": info["version"],
                "entry_size": info["entry_size"],
                "count": info["count"],
                "size": info["size"],
                "digest": info["digest"],
                "md5": info["md5"],
                "sha256": info["sha256"],
                "looks": [
                    {"slot": e["slot"], "id": e["id"], "name": e["name"],
                     "code": e["code"]}
                    for e in info["entries"]
                ],
            },
            "download_url": f"/api/library/packs/{pack['id']}/download",
        })

    # ---------------- 渲染 ----------------
    @staticmethod
    def _look_meta(look: dict) -> dict:
        return {
            "id": look["id"],
            "look_id": look["look_id"],
            "name": look["name"],
            "code": look["code"],
            "pack_id": look["pack_id"],
            "pack_name": look["pack_name"],
            "slot": look["slot"],
        }

    def _parse_render_looks(self, q: dict) -> list[dict]:
        raw_ids: list[str] = []
        if "looks" in q:
            raw_ids = [s.strip() for s in q["looks"][0].split(",") if s.strip()]
        elif "look" in q and q["look"][0].strip():
            raw_ids = [q["look"][0].strip()]
        if not raw_ids:
            raise ApiError(400, "bad_request", "缺少 look 参数（数据库 look id）")
        if len(raw_ids) > MAX_RENDER_LOOKS:
            raise ApiError(400, "too_many",
                           f"最多同时对比 {MAX_RENDER_LOOKS} 个 Look")
        if any(not v.isdigit() for v in raw_ids):
            raise ApiError(400, "bad_request", "look id 必须是数字")
        ids = [int(v) for v in raw_ids]
        if len(set(ids)) != len(ids):
            raise ApiError(400, "bad_request", "look 列表中存在重复项")
        looks = []
        for look_id in ids:
            try:
                looks.append(self.server.store.get_look(look_id))
            except S.StoreError as exc:
                raise ApiError(404, "not_found", str(exc)) from exc
        return looks

    # ---------------- 照片接收（DLNA） ----------------
    def _photo_connect(self):
        req = self._read_json_body()
        raw_host = req.get("host")
        host = str(raw_host).strip() if raw_host is not None and str(raw_host).strip() else PHOTO_DLNA_HOST
        if len(host) > 253 or not re.match(r"^[A-Za-z0-9][A-Za-z0-9.\-:]*$", host):
            raise ApiError(400, "bad_request", "相机地址不合法")
        raw_port = req.get("port", PHOTO_DLNA_PORT)
        if raw_port is None or raw_port == "":
            raw_port = PHOTO_DLNA_PORT
        try:
            port = int(raw_port)
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "bad_request", "端口必须是整数") from exc
        if not 1 <= port <= 65535:
            raise ApiError(400, "bad_request", "端口超出范围")
        try:
            payload = self.server.photo_state.connect(host, port)
        except PD.PhotoError as exc:
            self._photo_error(exc)
        return self._json(200, {"ok": True, **payload})

    def _photo_thumb(self, photo_id: str):
        try:
            data = self.server.photo_state.thumb_bytes(photo_id)
        except PD.PhotoError as exc:
            self._photo_error(exc)
        self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=3600"})

    def _photo_single_download(self, photo_id: str, fmt: str):
        try:
            info = self.server.photo_state.download_info(photo_id, fmt)
        except PD.PhotoError as exc:
            self._photo_error(exc)
        try:
            resp = PD._open_url(info["url"], timeout=90.0)
        except urllib.error.HTTPError as exc:
            msg = f"相机返回 HTTP {exc.code}"
            if (fmt or "").lower() == "raw" and exc.code in (403, 404):
                msg += "（RAW 下载需相机侧 DLNA RAW 补丁）"
            raise ApiError(502, "dlna_download", msg) from exc
        except OSError as exc:
            raise ApiError(502, "dlna_unreachable", f"连接相机失败：{exc}") from exc
        try:
            status = getattr(resp, "status", None) or resp.getcode()
            if status != 200:
                raise ApiError(502, "dlna_download", f"相机返回 HTTP {status}")
            headers = {k.lower(): v for k, v in resp.headers.items()}
            length = headers.get("content-length")
            self.send_response(200)
            self.send_header("Content-Type", info["content_type"])
            if length and length.isdigit():
                self.send_header("Content-Length", length)
            else:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.send_header("Content-Disposition", self._attachment_disposition(info["filename"]))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command == "HEAD":
                return
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            try:
                resp.close()
            except OSError:
                pass

    def _photo_job_file(self, job_id: str):
        try:
            path, filename = self.server.photo_state.job_file(job_id)
        except PD.PhotoError as exc:
            self._photo_error(exc)
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ApiError(404, "not_found", "下载文件不存在") from exc
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", self._attachment_disposition(filename))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with path.open("rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _render_original(self, query: str):
        q = parse_qs(query)
        default_path = _default_builtin_path()
        fallback_name = default_path.name if default_path else "input.arw"
        raw_name = q.get("name", [fallback_name])[0].strip() or fallback_name
        is_arw = raw_name.lower().endswith(".arw")
        data = self._read_body(MAX_ARW_BYTES if is_arw else MAX_IMAGE_BYTES)
        if not data:
            raise ApiError(400, "bad_request", "缺少图片数据")
        try:
            with _render_lock:
                result = R.render_original(data, name=raw_name)
        except R.ArwUnavailable as exc:
            raise ApiError(503, "arw_unavailable", str(exc)) from exc
        except R.RenderError as exc:
            raise ApiError(422, "bad_image", str(exc)) from exc
        entry_id = uuid.uuid4().hex
        _cache_put(entry_id, {"before": result["before_png"], "items": [], "at": time.time()})
        self._json(200, {
            "ok": True,
            "id": entry_id,
            "width": result["width"],
            "height": result["height"],
            "orig_width": result["orig_width"],
            "orig_height": result["orig_height"],
            "domain": result["domain"],
            "urls": {"before": f"/api/render/result/{entry_id}/before"},
        })

    def _render_preview(self, query: str):
        q = parse_qs(query)
        looks = self._parse_render_looks(q)
        overrides = {}
        for key in ("contrast", "highlights", "shadows", "saturation", "fade",
                    "strength10"):
            if key in q and q[key][0] != "":
                try:
                    overrides[key] = int(q[key][0])
                except ValueError as exc:
                    raise ApiError(400, "bad_request", f"{key} 必须是整数") from exc
        raw_name = q.get("name", [""])[0].strip()
        source = q.get("source", [""])[0].strip()
        builtin_id = q.get("builtin", [""])[0].strip()
        use_builtin = source in ("builtin", "default")
        if use_builtin:
            if source == "default" and not builtin_id:
                bpath = _default_builtin_path()
                if bpath is None:
                    raise ApiError(404, "not_found", "未找到内置预览图")
            else:
                bpath = _resolve_builtin(builtin_id)
            raw_name = raw_name or bpath.name
            if self.headers.get("Content-Length"):
                self._read_body(0)
            cache_path = _builtin_cache_paths(bpath.stem)[2]
            data = b"" if cache_path.is_file() else bpath.read_bytes()
            arw_cache = cache_path
        else:
            is_arw = raw_name.lower().endswith(".arw")
            data = self._read_body(MAX_ARW_BYTES if is_arw else MAX_IMAGE_BYTES)
            if not data:
                raise ApiError(400, "bad_request", "缺少图片数据")
            arw_cache = None
        try:
            with _render_lock:
                result = R.render_image_multi(data, looks, overrides, name=raw_name,
                                              arw_cache=arw_cache)
        except R.ArwUnavailable as exc:
            raise ApiError(503, "arw_unavailable", str(exc)) from exc
        except R.RenderError as exc:
            raise ApiError(422, "bad_image", str(exc)) from exc
        entry_id = uuid.uuid4().hex
        _cache_put(entry_id, {
            "before": result["before_png"],
            "items": [
                {"rendered": it["rendered_png"], "diff": it["diff_png"]}
                for it in result["items"]
            ],
            "at": time.time(),
        })
        items_payload = []
        for idx, (look, it) in enumerate(zip(looks, result["items"])):
            items_payload.append({
                "look": self._look_meta(look),
                "adjust": it["adjust"],
                "urls": {
                    "rendered": f"/api/render/result/{entry_id}/item/{idx}/rendered",
                    "diff": f"/api/render/result/{entry_id}/item/{idx}/diff",
                },
            })
        first = items_payload[0]
        self._json(200, {
            "ok": True,
            "id": entry_id,
            "width": result["width"],
            "height": result["height"],
            "orig_width": result["orig_width"],
            "orig_height": result["orig_height"],
            "domain": result.get("domain", "jpg"),
            "look": first["look"],
            "adjust": first["adjust"],
            "urls": {
                "before": f"/api/render/result/{entry_id}/before",
                "rendered": first["urls"]["rendered"],
                "diff": first["urls"]["diff"],
            },
            "items": items_payload,
        })

    def _render_hd(self, query: str):
        q = parse_qs(query)
        looks = self._parse_render_looks(q)
        if len(looks) != 1:
            raise ApiError(400, "bad_request", "高清导出一次仅支持 1 个 Look")
        look = looks[0]
        overrides = {}
        for key in ("contrast", "highlights", "shadows", "saturation", "fade", "strength10"):
            if key in q and q[key][0] != "":
                try:
                    overrides[key] = int(q[key][0])
                except ValueError as exc:
                    raise ApiError(400, "bad_request", f"{key} 必须是整数") from exc
        raw_name = q.get("name", [""])[0].strip()
        source = q.get("source", [""])[0].strip()
        builtin_id = q.get("builtin", [""])[0].strip()
        if source in ("builtin", "default"):
            if source == "default" and not builtin_id:
                bpath = _default_builtin_path()
                if bpath is None:
                    raise ApiError(404, "not_found", "未找到内置预览图")
            else:
                bpath = _resolve_builtin(builtin_id)
            raw_name = raw_name or bpath.name
            if self.headers.get("Content-Length"):
                self._read_body(0)
            data = bpath.read_bytes()
        else:
            is_arw = raw_name.lower().endswith(".arw")
            data = self._read_body(MAX_ARW_BYTES if is_arw else MAX_IMAGE_BYTES)
            if not data:
                raise ApiError(400, "bad_request", "缺少图片数据")
        try:
            with _render_lock:
                result = R.render_hd_png(data, look, overrides, name=raw_name)
        except R.ArwUnavailable as exc:
            raise ApiError(503, "arw_unavailable", str(exc)) from exc
        except R.RenderError as exc:
            raise ApiError(422, "bad_image", str(exc)) from exc
        stem = "".join(c for c in Path(raw_name).stem if c not in '\\/:*?"<>|\r\n') or "image"
        code = str(look.get("code") or "look")
        code = "".join(c for c in code if c not in '\\/:*?"<>|\r\n') or "look"
        filename = f"{stem}_{code}_HD.png"
        ascii_name = filename.encode("ascii", "ignore").decode() or "render_HD.png"
        disposition = (f'attachment; filename="{ascii_name}"; '
                       f"filename*=UTF-8''{quote(filename)}")
        self._send(200, result["png"], "image/png", {
            "Content-Disposition": disposition,
            "X-Image-Width": str(result["width"]),
            "X-Image-Height": str(result["height"]),
        })

    def _serve_render_result(self, entry_id: str, rest: str):
        segs = [s for s in rest.split("/") if s]
        data = _result_cache.get(entry_id)
        if not data:
            raise ApiError(404, "not_found", "渲染结果已过期，请重新渲染")
        if segs == ["before"]:
            return self._send(200, data["before"], "image/png")
        if segs in (["rendered"], ["diff"]):
            idx, kind = 0, segs[0]
        elif (len(segs) == 3 and segs[0] == "item" and segs[1].isdigit()
              and segs[2] in ("rendered", "diff")):
            idx, kind = int(segs[1]), segs[2]
        else:
            raise ApiError(404, "not_found", "结果类型不存在")
        items = data.get("items") or []
        if idx < 0 or idx >= len(items):
            raise ApiError(404, "not_found", "结果索引不存在")
        self._send(200, items[idx][kind], "image/png")


class PlatformServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, store: S.Store, studio: StudioService | None = None,
                 photo_state: PD.PhotoState | None = None):
        super().__init__(addr, handler)
        self.store = store
        self.studio = studio
        self.photo_state = photo_state or PD.PhotoState()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="A7C LUT Studio 本地服务")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = ap.parse_args(argv)
    if not (STATIC_DIR / "index.html").is_file():
        print(f"缺少前端构建产物: {STATIC_DIR / 'index.html'}（请先在 frontend/ 执行 npm run build）",
              file=sys.stderr)
        return 1
    store = S.Store(args.db)
    builtin_files = _builtin_files()
    if builtin_files:
        ready = 0
        for p in builtin_files:
            try:
                meta = _ensure_builtin_preview(p)
                ready += 1
                print(f"内置预览图就绪: {p.name} ({meta['orig_width']}×{meta['orig_height']})")
            except Exception as exc:
                print(f"内置预览图预处理失败 {p.name}: {exc}", file=sys.stderr)
        print(f"内置预览图: {ready}/{len(builtin_files)} 已就绪（目录 {BUILTIN_DIR}）")
    httpd = PlatformServer((args.host, args.port), Handler, store, StudioService(store=store))
    print(f"A7C LUT Studio 已启动: http://{args.host}:{args.port}/")
    print(f"数据库: {args.db}")
    print("按 Ctrl+C 停止")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
