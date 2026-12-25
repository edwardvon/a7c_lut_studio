"""照片接收：Sony A7C「发送到智能手机」DLNA 图库客户端与下载任务。

相机进入 Send to Smartphone 模式后作为热点（默认 192.168.122.1）提供
UPnP MediaServer：64321 端口负责设备描述与 ContentDirectory Browse，
60151 端口提供 ORG/SM/TN 等 JPEG 资源。

本模块不依赖外部项目，仅使用标准库：
- 递归遍历 PhotoRoot 日期目录，解析 dc:date / 分辨率 / 大小；
- 同一张照片的 JPG 与 ARW 条目按文件名合并，默认图库只展示 JPG 预览；
- 原厂固件只服务 .JPG；相机侧打 DLNA RAW 补丁后，可把 ORG JPG 的路径扩展名
  换成 .ARW（沿用 query token）下载原生 RAW，或直接使用枚举出的 ARW 资源；
- 批量下载在后台线程流式写入 ZIP（存储模式，不重复压缩），提供进度查询。
"""
from __future__ import annotations

import hashlib
import io
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, OrderedDict
from datetime import datetime
from pathlib import Path

DEFAULT_HOST = "192.168.122.1"
DEFAULT_PORT = 64321
USER_AGENT = "A7C-LUT-Studio-Photo/1.0"

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_TMP = _PROJECT_ROOT / "tmp" / "photo_downloads"
_DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
_DATETIME_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})")
_RESOLUTION_RE = re.compile(r"(\d+)\s*[xX×]\s*(\d+)")
_MAX_THUMB_BYTES = 4 * 1024 * 1024
_MAX_JOBS_KEEP = 2


class PhotoError(Exception):
    """照片接收模块的统一错误（code 供 HTTP 层映射状态码）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------
# URL / 文本工具
# --------------------------------------------------------------------------
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find_text(elem: ET.Element, name: str) -> str | None:
    for sub in elem.iter():
        if _local(sub.tag) == name:
            text = (sub.text or "").strip()
            if text:
                return text
    return None


def _int_or_none(value) -> int | None:
    if value is None:
        return None
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def resolve_url(url: str, base_url: str) -> str:
    if url.startswith(("http://", "https://")):
        return url
    return urllib.parse.urljoin(base_url.rstrip("/") + "/", url.lstrip("/"))


def derive_arw_url(jpg_url: str) -> str | None:
    """把 /ORG_<name>.JPG?... 换成 /ORG_<name>.ARW?...（query 原样保留）。"""
    parsed = urllib.parse.urlsplit(jpg_url)
    path = parsed.path
    lower = path.lower()
    for ext in (".jpg", ".jpeg"):
        idx = lower.rfind(ext)
        if idx >= 0:
            new_path = path[:idx] + ".ARW"
            return urllib.parse.urlunsplit(
                (parsed.scheme, parsed.netloc, new_path, parsed.query, "")
            )
    return None


def _stem_and_ext(title: str) -> tuple[str, str]:
    name = (title or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, ext = name.rpartition(".")
    if dot and len(ext) <= 5:
        return (stem or name), ext.upper()
    return name, ""


def _safe_filename(name: str, default: str = "photo") -> str:
    clean = "".join(c for c in str(name or "") if c not in '\\/:*?"<>|\r\n\t')
    clean = clean.strip(" .")
    return clean or default


def _unique_arcname(name: str, seen: set[str]) -> str:
    if name not in seen:
        seen.add(name)
        return name
    stem, ext = _stem_and_ext(name)
    n = 2
    while True:
        candidate = f"{stem}_{n}{'.' + ext if ext else ''}"
        if candidate not in seen:
            seen.add(candidate)
            return candidate
        n += 1


def _open_url(url: str, timeout: float):
    """绕过系统代理访问相机热点资源。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return opener.open(req, timeout=timeout)


def _fetch_full_bytes(url: str, *, timeout: float = 90.0, max_bytes: int = 64 * 1024 * 1024) -> bytes:
    """完整读取到 EOF（供本地生成缩略图用；不可提前关闭连接）。"""
    try:
        with _open_url(url, timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status != 200:
                raise PhotoError("dlna_error", f"相机返回 HTTP {status}")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise PhotoError("too_large", "图片超过大小上限")
                chunks.append(chunk)
    except urllib.error.HTTPError as exc:
        raise PhotoError("dlna_error", f"相机返回 HTTP {exc.code}") from exc
    except PhotoError:
        raise
    except OSError as exc:
        raise PhotoError("dlna_unreachable", f"访问相机失败：{exc}") from exc
    if not chunks:
        raise PhotoError("dlna_error", "相机返回空内容")
    return b"".join(chunks)


def _make_jpeg_thumbnail(data: bytes, max_size: int = 480) -> bytes:
    """把完整 JPG 缩成小尺寸 JPEG 预览（相机缩略图变体不可用时兜底）。"""
    try:
        from PIL import Image, ImageOps
    except Exception as exc:  # noqa: BLE001
        raise PhotoError("dlna_error", f"无法生成缩略图（缺少 Pillow）：{exc}") from exc
    try:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode != "RGB":
                im = im.convert("RGB")
            im.thumbnail((max_size, max_size))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=85)
            return out.getvalue()
    except Exception as exc:  # noqa: BLE001
        raise PhotoError("dlna_error", f"无法生成缩略图：{exc}") from exc


def _native_thumb_candidates(entries) -> list[str]:
    """筛出可直接从相机取的原生缩略图 URL。

    相机侧「转换型」资源（protocolInfo 含 DLNA.ORG_CI=1 且未给出 size）在
    手动调起的 DMS 上会挂起 worker（实测 LRG/SM/TN 均超时，仅 ORG 可用），
    因此这类资源不直接请求，改由 ORG 原图在本地生成缩略图。
    """
    out: list[str] = []
    for item in entries or []:
        if isinstance(item, str):
            out.append(item)
            continue
        url = item.get("url") or ""
        proto = (item.get("protocol") or "").upper()
        if "DLNA.ORG_CI=1" in proto and not item.get("size"):
            continue
        if url and url not in out:
            out.append(url)
    return out


def _fetch_bytes(url: str, *, max_bytes: int, timeout: float = 15.0) -> bytes:
    try:
        with _open_url(url, timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status != 200:
                raise PhotoError("dlna_error", f"相机返回 HTTP {status}")
            data = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        raise PhotoError("dlna_error", f"相机返回 HTTP {exc.code}") from exc
    except PhotoError:
        raise
    except OSError as exc:
        raise PhotoError("dlna_unreachable", f"访问相机失败：{exc}") from exc
    if not data:
        raise PhotoError("dlna_error", "相机返回空内容")
    if len(data) > max_bytes:
        raise PhotoError("too_large", "缩略图超过大小上限")
    return data


# --------------------------------------------------------------------------
# DLNA / UPnP 解析
# --------------------------------------------------------------------------
def _parse_dd(body: bytes) -> dict:
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise PhotoError("dlna_error", f"无效的相机设备描述：{exc}") from exc
    control_url = None
    scpd_url = None
    for elem in root.iter():
        if _local(elem.tag) != "service":
            continue
        service_type = _find_text(elem, "serviceType") or ""
        if "ContentDirectory" not in service_type:
            continue
        control_url = _find_text(elem, "controlURL")
        scpd_url = _find_text(elem, "SCPDURL")
        if control_url:
            break
    return {
        "friendly_name": _find_text(root, "friendlyName") or "",
        "manufacturer": _find_text(root, "manufacturer") or "",
        "model_name": _find_text(root, "modelName") or "",
        "udn": _find_text(root, "UDN") or "",
        "control_url": control_url,
        "scpd_url": scpd_url,
    }


def _browse_envelope(object_id: str, start: int, count: int) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        "<s:Body>"
        '<u:Browse xmlns:u="urn:schemas-upnp-org:service:ContentDirectory:1">'
        "<ObjectID>%s</ObjectID>"
        "<BrowseFlag>BrowseDirectChildren</BrowseFlag>"
        "<Filter>*</Filter>"
        "<StartingIndex>%d</StartingIndex>"
        "<RequestedCount>%d</RequestedCount>"
        "<SortCriteria></SortCriteria>"
        "</u:Browse>"
        "</s:Body></s:Envelope>"
    ) % (object_id, start, count)


def _parse_browse(body: bytes, base_url: str) -> dict:
    try:
        envelope = ET.fromstring(body)
    except ET.ParseError as exc:
        raise PhotoError("dlna_error", f"Browse 响应不是有效 XML：{exc}") from exc
    number_returned = _int_or_none(_find_text(envelope, "NumberReturned")) or 0
    total_matches = _int_or_none(_find_text(envelope, "TotalMatches")) or 0
    result_text = _find_text(envelope, "Result")
    containers: list[dict] = []
    items: list[dict] = []
    if result_text:
        try:
            didl = ET.fromstring(result_text)
        except ET.ParseError as exc:
            raise PhotoError("dlna_error", f"DIDL 内容无效：{exc}") from exc
        for obj in didl:
            tag = _local(obj.tag)
            if tag not in ("container", "item"):
                continue
            title = _find_text(obj, "title") or ""
            if tag == "container":
                containers.append({
                    "id": obj.attrib.get("id") or "",
                    "title": title,
                    "child_count": _int_or_none(obj.attrib.get("childCount")),
                })
                continue
            resources = []
            for elem in obj.iter():
                if _local(elem.tag) != "res" or not elem.text:
                    continue
                resources.append({
                    "url": resolve_url(elem.text.strip(), base_url),
                    "protocol": elem.attrib.get("protocolInfo", ""),
                    "size": _int_or_none(elem.attrib.get("size")),
                    "resolution": elem.attrib.get("resolution"),
                })
            items.append({
                "id": obj.attrib.get("id") or "",
                "title": title,
                "object_class": _find_text(obj, "class") or "",
                "date": _find_text(obj, "date") or "",
                "resources": resources,
            })
    return {
        "containers": containers,
        "items": items,
        "number_returned": number_returned,
        "total_matches": total_matches,
    }


class DlnaPhotoClient:
    """只读 DLNA MediaServer 客户端（发现 + Browse）。"""

    def __init__(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 timeout: float = 8.0):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self.base_url = f"http://{host}:{self.port}"

    def _request(self, url: str, *, data: bytes | None = None,
                 headers: dict[str, str] | None = None) -> tuple[int, bytes]:
        req_headers = {"User-Agent": USER_AGENT}
        if headers:
            req_headers.update(headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, data=data, headers=req_headers)
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                return status, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(2048)
            except OSError:
                body = b""
            return exc.code, body
        except OSError as exc:
            raise PhotoError(
                "dlna_unreachable",
                f"无法连接相机 {self.host}:{self.port}：请确认相机已进入「发送到智能手机」模式，且电脑已连接相机热点",
            ) from exc

    def get_device(self) -> dict:
        url = self.base_url + "/dd.xml"
        status, body = self._request(url)
        if status != 200 or not body:
            raise PhotoError(
                "dlna_error",
                f"相机 DLNA 设备描述读取失败（HTTP {status}），请确认相机处于「发送到智能手机」模式",
            )
        device = _parse_dd(body)
        if not device.get("control_url"):
            raise PhotoError("dlna_error", "相机设备描述中缺少 ContentDirectory 服务")
        device["control_url"] = resolve_url(device["control_url"], self.base_url)
        return device

    def _browse_children(self, control_url: str, object_id: str,
                         page_size: int = 200, max_pages: int = 100) -> tuple[list[dict], list[dict]]:
        containers: list[dict] = []
        items: list[dict] = []
        seen_containers: set[str] = set()
        start = 0
        for _ in range(max_pages):
            envelope = _browse_envelope(object_id, start, page_size).encode("utf-8")
            status, body = self._request(
                control_url,
                data=envelope,
                headers={
                    "Content-Type": 'text/xml; charset="utf-8"',
                    "SOAPAction": '"urn:schemas-upnp-org:service:ContentDirectory:1#Browse"',
                },
            )
            if status != 200 or not body:
                raise PhotoError(
                    "dlna_error",
                    f"相机图库浏览失败（ObjectID={object_id}, HTTP {status}）",
                )
            page = _parse_browse(body, self.base_url)
            for c in page["containers"]:
                key = c.get("id") or c.get("title") or ""
                if key and key not in seen_containers:
                    seen_containers.add(key)
                    containers.append(c)
            items.extend(page["items"])
            got = page["number_returned"] or len(page["items"])
            if got <= 0:
                break
            start += got
            total = page["total_matches"]
            if total and start >= total:
                break
        return containers, items

    def walk(self) -> tuple[dict, list[dict]]:
        """从根目录递归遍历整棵 ContentDirectory 图库。"""
        device = self.get_device()
        control_url = device["control_url"]
        items: list[dict] = []
        seen_objects: set[str] = {"0"}
        queue: list[tuple[str, tuple[str, ...], int]] = [("0", (), 0)]
        max_depth = 6
        while queue:
            object_id, path, depth = queue.pop(0)
            children, entries = self._browse_children(control_url, object_id)
            for entry in entries:
                items.append({**entry, "path": path})
            if depth >= max_depth:
                continue
            for child in children:
                child_id = child.get("id") or ""
                if not child_id or child_id in seen_objects:
                    continue
                seen_objects.add(child_id)
                child_path = path + (child.get("title") or "",)
                queue.append((child_id, child_path, depth + 1))
        return device, items


# --------------------------------------------------------------------------
# 图库整理
# --------------------------------------------------------------------------
def _extract_datetime(raw_date: str, path: tuple[str, ...]) -> tuple[str, str, str]:
    m = _DATETIME_RE.search(raw_date or "")
    if m:
        return m.group(1), m.group(2), raw_date
    m = _DATE_RE.search(raw_date or "")
    if m:
        return m.group(1), "", raw_date
    for part in reversed(path):
        m = _DATE_RE.search(part or "")
        if m:
            return m.group(1), "", m.group(1)
    return "", "", ""


def _jpg_score(path_upper: str) -> int:
    if "/ORG_" in path_upper:
        return 100
    if "/LRG_" in path_upper:
        return 60
    if "/SM_" in path_upper:
        return 20
    if "/TN_" in path_upper:
        return 5
    return 50


_PUBLIC_PHOTO_KEYS = (
    "id", "name", "title", "date", "time", "datetime",
    "width", "height", "size", "raw_size", "has_jpg", "has_raw",
)


def _public_photo(photo: dict) -> dict:
    return {k: photo.get(k) for k in _PUBLIC_PHOTO_KEYS}


def probe_arw_url(url: str, timeout: float = 30.0) -> tuple[bool, str]:
    """验证 RAW 地址是否真的可下载（避免 404/非 ARW 内容）。

    读到文件头后继续把剩余内容读空到 EOF 再关闭，避免半途断开把相机
    媒体连接留在 CLOSE_WAIT 而卡住后续请求；超时只给在等待响应/数据上。
    """
    try:
        with _open_url(url, timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status != 200:
                return False, f"HTTP {status}"
            head = resp.read(64)
            ok_magic = head[:4] in (b"II*\x00", b"MM\x00*")
            try:
                while resp.read(65536):
                    pass
            except OSError:
                pass
            if ok_magic:
                return True, ""
            return False, "返回内容不是 ARW 文件"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except OSError as exc:
        return False, f"连接失败：{exc}"


def evaluate_raw_support(photos: list[dict]) -> tuple[bool, str | None, str]:
    """判断相机是否真的提供 RAW 下载。

    - 枚举结果中存在显式 ARW 资源时，探测其中最多 3 个链接；
    - 枚举中没有 ARW 资源时，抽取最多 3 个照片的推导 ARW 地址探测（兼容相机只枚举 JPG、
      但相机侧已打 DLNA RAW 补丁的情况）；
    - 全部失败则判定 RAW 不可用，前端会置灰 RAW 按钮并提示。
    """
    explicit = [p for p in photos if p.get("_raw_explicit") and p.get("_raw_url")]
    targets = (explicit if explicit else [p for p in photos if p.get("_raw_url")])[:3]
    if not targets:
        return False, None, "相机枚举中未发现 RAW 链接，RAW 下载不可用，仅支持 JPG。"
    last_reason = "不可用"
    for photo in targets:
        ok, reason = probe_arw_url(photo["_raw_url"])
        if ok:
            return True, ("enumerated" if explicit else "probed"), ""
        last_reason = reason
        if reason.startswith("连接失败"):
            break
    if explicit:
        message = f"枚举到 RAW 链接但测试失败（{last_reason}），RAW 下载已禁用，仅支持 JPG。"
    else:
        message = f"相机枚举中未发现 RAW 链接，RAW 地址测试失败（{last_reason}），RAW 下载已禁用，仅支持 JPG。"
    return False, None, message


def build_library(device: dict, items: list[dict], host: str, port: int) -> tuple[dict, list[dict]]:
    """把 DIDL 条目按文件名合并成照片列表（每张照片一条，JPG 为默认展示）。"""
    groups: dict[tuple[str, str], dict] = {}
    for item in items:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        stem, ext = _stem_and_ext(title)
        if not stem:
            continue
        resources = item.get("resources") or []
        jpg_best_url = None
        jpg_best_score = -1
        jpg_title = None
        jpg_size = None
        width = height = None
        thumb_sm: list[dict] = []
        thumb_tn: list[dict] = []
        arw_direct = None
        arw_size = None
        arw_title = None
        for res in resources:
            url = res.get("url") or ""
            if not url:
                continue
            parsed = urllib.parse.urlsplit(url)
            path_upper = parsed.path.upper()
            if path_upper.endswith(".ARW"):
                if arw_direct is None:
                    arw_direct = url
                if arw_size is None and res.get("size"):
                    arw_size = res["size"]
                if arw_title is None:
                    arw_title = title if ext == "ARW" else f"{stem}.ARW"
                continue
            if not path_upper.endswith((".JPG", ".JPEG", ".MPO")):
                continue
            if "/SM_" in path_upper:
                thumb_sm.append({"url": url, "protocol": res.get("protocol") or "", "size": res.get("size")})
            if "/TN_" in path_upper:
                thumb_tn.append({"url": url, "protocol": res.get("protocol") or "", "size": res.get("size")})
            score = _jpg_score(path_upper)
            if score > jpg_best_score:
                jpg_best_score = score
                jpg_best_url = url
            if jpg_title is None:
                jpg_title = title if ext in ("JPG", "JPEG", "MPO") else f"{stem}.JPG"
            if res.get("size") and (jpg_size is None or "/ORG_" in path_upper):
                jpg_size = res["size"]
            if res.get("resolution") and width is None:
                m = _RESOLUTION_RE.search(str(res["resolution"]))
                if m:
                    width, height = int(m.group(1)), int(m.group(2))
        if not jpg_best_url and not arw_direct:
            continue
        date, time_text, datetime_text = _extract_datetime(
            item.get("date") or "", tuple(item.get("path") or ())
        )
        key = (stem.casefold(), date)
        g = groups.get(key)
        if g is None:
            g = {
                "key": key,
                "name": stem,
                "date": date,
                "time": time_text,
                "datetime": datetime_text,
                "jpg_title": None,
                "raw_title": None,
                "jpg_url": None,
                "_jpg_score": -1,
                "raw_url": None,
                "_raw_explicit": False,
                "thumb_urls": [],
                "size": None,
                "raw_size": None,
                "width": None,
                "height": None,
            }
            groups[key] = g
        if date and not g["date"]:
            g["date"] = date
            g["time"] = time_text
            g["datetime"] = datetime_text
        elif time_text and not g["time"] and g["date"] == date:
            g["time"] = time_text
            g["datetime"] = datetime_text or g["datetime"]
        if jpg_best_url and jpg_best_score > g["_jpg_score"]:
            g["jpg_url"] = jpg_best_url
            g["_jpg_score"] = jpg_best_score
            if jpg_title:
                g["jpg_title"] = jpg_title
            if jpg_size:
                g["size"] = jpg_size
            if width and height:
                g["width"], g["height"] = width, height
        if thumb_sm or thumb_tn:
            existing = g["thumb_urls"]
            seen_urls = {x.get("url") if isinstance(x, dict) else x for x in existing}
            for item in thumb_sm + thumb_tn:
                if item["url"] not in seen_urls:
                    seen_urls.add(item["url"])
                    existing.append(item)
        if arw_direct:
            if not g["_raw_explicit"]:
                g["raw_url"] = arw_direct
                g["_raw_explicit"] = True
            if arw_size and not g["raw_size"]:
                g["raw_size"] = arw_size
            if arw_title:
                g["raw_title"] = arw_title
        elif jpg_best_url and not g["raw_url"]:
            derived = derive_arw_url(jpg_best_url)
            if derived:
                g["raw_url"] = derived
    photos: list[dict] = []
    for g in groups.values():
        jpg_url = g["jpg_url"]
        raw_url = g["raw_url"] or (derive_arw_url(jpg_url) if jpg_url else None)
        has_jpg = bool(jpg_url)
        has_raw = bool(raw_url)
        if not has_jpg and not has_raw:
            continue
        digest = hashlib.sha1(f"{g['key'][0]}|{g['key'][1]}".encode("utf-8")).hexdigest()[:12]
        name = _safe_filename(g["name"], "photo")
        photo = {
            "id": f"p_{digest}",
            "name": name,
            "title": g["jpg_title"] or g["raw_title"] or name,
            "jpg_title": g["jpg_title"] or f"{name}.JPG",
            "raw_title": g["raw_title"] or f"{name}.ARW",
            "date": g["date"],
            "time": g["time"],
            "datetime": g["datetime"],
            "width": g["width"],
            "height": g["height"],
            "size": g["size"],
            "raw_size": g["raw_size"],
            "has_jpg": has_jpg,
            "has_raw": has_raw,
            "_jpg_url": jpg_url,
            "_raw_url": raw_url,
            "_raw_explicit": bool(g["_raw_explicit"]),
            "_thumb_urls": list(g["thumb_urls"]),
        }
        photos.append(photo)
    photos.sort(key=lambda p: (p["date"], p["time"], p["name"]), reverse=True)
    counts = Counter(p["date"] for p in photos)
    dates = [
        {"date": d, "count": n}
        for d, n in sorted(counts.items(), key=lambda kv: (kv[0] != "", kv[0]), reverse=True)
    ]
    public_photos = [_public_photo(p) for p in photos]
    payload = {
        "connected": True,
        "host": host,
        "port": port,
        "camera": {
            "friendly_name": device.get("friendly_name") or "",
            "manufacturer": device.get("manufacturer") or "",
            "model_name": device.get("model_name") or "",
            "udn": device.get("udn") or "",
        },
        "scanned_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(photos),
        "dates": dates,
        "photos": public_photos,
    }
    return payload, photos


# --------------------------------------------------------------------------
# 会话与后台批量下载
# --------------------------------------------------------------------------
class PhotoState:
    """保存当前连接的图库快照、缩略图缓存与批量下载任务。"""

    def __init__(self, tmp_dir: Path | str | None = None, job_keep: int = _MAX_JOBS_KEEP):
        self.tmp_dir = Path(tmp_dir) if tmp_dir else _DEFAULT_TMP
        self.job_keep = max(1, int(job_keep))
        self._lock = threading.RLock()
        self._session: dict | None = None
        self._photos: dict[str, dict] = {}
        self._thumb_cache: "OrderedDict[str, bytes]" = OrderedDict()
        self._thumb_fetch_lock = threading.Lock()
        self._native_thumbs_ok = True
        self._jobs: dict[str, dict] = {}
        self._jobs_lock = threading.Lock()
        self._cleanup_stale()

    def _cleanup_stale(self):
        if not self.tmp_dir.is_dir():
            return
        cutoff = time.time() - 6 * 3600
        for path in self.tmp_dir.iterdir():
            try:
                if path.is_file() and path.suffix in (".zip", ".part") and path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                continue

    # ---- 连接 / 图库 ----
    def connect(self, host: str, port: int) -> dict:
        client = DlnaPhotoClient(host, port)
        device, items = client.walk()
        payload, photos = build_library(device, items, host, port)
        raw_supported, raw_source, raw_message = evaluate_raw_support(photos)
        for photo in photos:
            if not raw_supported:
                photo["has_raw"] = False
            elif raw_source == "enumerated":
                photo["has_raw"] = bool(photo.get("_raw_explicit") and photo.get("_raw_url"))
            else:
                photo["has_raw"] = bool(photo.get("_raw_url"))
        # 去掉既无 JPG 也无可用 RAW 的条目（例如 RAW 探测失败后的纯 ARW 条目）
        photos = [p for p in photos if p.get("has_jpg") or p.get("has_raw")]
        counts = Counter(p["date"] for p in photos)
        payload["photos"] = [_public_photo(p) for p in photos]
        payload["total"] = len(photos)
        payload["dates"] = [
            {"date": d, "count": n}
            for d, n in sorted(counts.items(), key=lambda kv: (kv[0] != "", kv[0]), reverse=True)
        ]
        payload["raw_supported"] = raw_supported
        payload["raw_source"] = raw_source
        payload["raw_message"] = raw_message
        with self._lock:
            self._session = payload
            self._photos = {p["id"]: p for p in photos}
            self._thumb_cache.clear()
            self._native_thumbs_ok = True
        return self.library_payload()

    def library_payload(self) -> dict:
        with self._lock:
            if self._session is None:
                return {"connected": False}
            return {
                **self._session,
                "photos": [dict(p) for p in self._session["photos"]],
                "dates": [dict(d) for d in self._session["dates"]],
                "camera": dict(self._session["camera"]),
            }

    def disconnect(self) -> dict:
        with self._lock:
            self._session = None
            self._photos = {}
            self._thumb_cache.clear()
            self._native_thumbs_ok = True
        return {"connected": False}

    def _photo_or_error(self, photo_id: str) -> dict:
        with self._lock:
            photo = self._photos.get(photo_id)
        if photo is None:
            raise PhotoError("not_found", "照片不存在或图库已刷新，请重新连接相机")
        return photo

    # ---- 缩略图 ----
    def thumb_bytes(self, photo_id: str) -> bytes:
        with self._lock:
            photo = self._photos.get(photo_id)
            if photo is None:
                raise PhotoError("not_found", "照片不存在或图库已刷新，请重新连接相机")
            cached = self._thumb_cache.get(photo_id)
            if cached is not None:
                self._thumb_cache.move_to_end(photo_id)
                return cached
            urls = list(photo.get("_thumb_urls") or [])
        jpg_url = photo.get("_jpg_url")
        native = _native_thumb_candidates(urls) if self._native_thumbs_ok else []
        last_error = None
        if native:
            all_failed = True
            for url in native:
                try:
                    data = _fetch_bytes(url, max_bytes=_MAX_THUMB_BYTES, timeout=15.0)
                except PhotoError as exc:
                    last_error = exc
                    continue
                all_failed = False
                self._cache_thumb(photo_id, data)
                return data
            if all_failed:
                # 原生缩略图不可用：本会话后续都改走 ORG 兜底，避免继续挂相机 worker
                self._native_thumbs_ok = False
        if not jpg_url:
            if last_error is not None:
                raise PhotoError("dlna_error", last_error.message)
            raise PhotoError("no_thumbnail", "该照片没有可用的缩略图")
        # 兜底：完整读取 ORG 原图，在本地缩放成预览（串行下载，避免并发拖垮相机）
        with self._thumb_fetch_lock:
            with self._lock:
                cached = self._thumb_cache.get(photo_id)
                if cached is not None:
                    self._thumb_cache.move_to_end(photo_id)
                    return cached
            jpg = _fetch_full_bytes(jpg_url, timeout=90.0)
            data = _make_jpeg_thumbnail(jpg)
            self._cache_thumb(photo_id, data)
            return data

    def _cache_thumb(self, photo_id: str, data: bytes) -> None:
        with self._lock:
            self._thumb_cache[photo_id] = data
            self._thumb_cache.move_to_end(photo_id)
            while len(self._thumb_cache) > 400:
                self._thumb_cache.popitem(last=False)

    # ---- 单张下载信息 ----
    def download_info(self, photo_id: str, fmt: str) -> dict:
        if fmt is None or fmt == "":
            fmt = "jpg"
        if not isinstance(fmt, str):
            raise PhotoError("bad_request", "format 只能是 jpg 或 raw")
        fmt = fmt.lower()
        if fmt not in ("jpg", "raw"):
            raise PhotoError("bad_request", "format 只能是 jpg 或 raw")
        photo = self._photo_or_error(photo_id)
        if fmt == "jpg":
            if not photo.get("has_jpg") or not photo.get("_jpg_url"):
                raise PhotoError("no_file", "该照片没有可用的 JPG 文件")
            return {
                "url": photo["_jpg_url"],
                "filename": _safe_filename(photo.get("jpg_title") or f"{photo['name']}.JPG", "photo.JPG"),
                "content_type": "image/jpeg",
            }
        if not photo.get("has_raw") or not photo.get("_raw_url"):
            raise PhotoError("no_file", "该照片没有可用的 RAW 文件")
        return {
            "url": photo["_raw_url"],
            "filename": _safe_filename(photo.get("raw_title") or f"{photo['name']}.ARW", "photo.ARW"),
            "content_type": "application/octet-stream",
        }

    # ---- 批量下载任务 ----
    def start_download(self, ids, fmt: str) -> dict:
        if fmt is None or fmt == "":
            fmt = "jpg"
        if not isinstance(fmt, str):
            raise PhotoError("bad_request", "format 只能是 jpg、raw 或 both")
        fmt = fmt.lower()
        if fmt not in ("jpg", "raw", "both"):
            raise PhotoError("bad_request", "format 只能是 jpg、raw 或 both")
        if not isinstance(ids, list) or not ids:
            raise PhotoError("bad_request", "请先选择要下载的照片")
        if len(ids) > 1000:
            raise PhotoError("too_many", "单次最多下载 1000 张照片")
        clean_ids: list[str] = []
        for raw_id in ids:
            if not isinstance(raw_id, str) or not raw_id.strip():
                raise PhotoError("bad_request", "照片 ID 不合法")
            pid = raw_id.strip()
            if pid not in clean_ids:
                clean_ids.append(pid)
        with self._lock:
            photos = {pid: self._photos.get(pid) for pid in clean_ids}
        missing = [pid for pid, p in photos.items() if p is None]
        if missing:
            raise PhotoError("not_found", "部分照片不存在或图库已刷新，请重新连接相机")
        formats = ["jpg", "raw"] if fmt == "both" else [fmt]
        entries: list[dict] = []
        initial_errors: list[dict] = []
        seen_arc: set[str] = set()
        for pid in clean_ids:
            photo = photos[pid]
            for one_fmt in formats:
                if one_fmt == "jpg":
                    url = photo.get("_jpg_url")
                    title = photo.get("jpg_title") or f"{photo['name']}.JPG"
                    size = photo.get("size")
                    ok = bool(photo.get("has_jpg") and url)
                    ctype = "image/jpeg"
                else:
                    url = photo.get("_raw_url")
                    title = photo.get("raw_title") or f"{photo['name']}.ARW"
                    size = photo.get("raw_size")
                    ok = bool(photo.get("has_raw") and url)
                    ctype = "application/octet-stream"
                if not ok:
                    initial_errors.append({
                        "name": photo.get("name") or pid,
                        "format": one_fmt,
                        "error": "该照片没有可用的文件",
                    })
                    continue
                arcname = _unique_arcname(_safe_filename(title, f"{pid}.{one_fmt}"), seen_arc)
                entries.append({
                    "photo_id": pid,
                    "format": one_fmt,
                    "name": photo.get("name") or pid,
                    "title": title,
                    "url": url,
                    "arcname": arcname,
                    "size": size,
                    "content_type": ctype,
                })
        if not entries:
            raise PhotoError("no_files", "所选照片没有可下载的 JPG/RAW 文件")
        job_id = uuid.uuid4().hex
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        suffix = {"jpg": "JPG", "raw": "RAW", "both": "JPG_RAW"}[fmt]
        job = {
            "id": job_id,
            "status": "running",
            "format": fmt,
            "total_files": len(entries) + len(initial_errors),
            "completed_files": 0,
            "failed_files": len(initial_errors),
            "current": "",
            "downloaded_bytes": 0,
            "total_bytes": sum(int(e["size"] or 0) for e in entries),
            "errors": initial_errors,
            "error": None,
            "filename": f"A7C_Photos_{stamp}_{suffix}.zip",
            "created_at": time.time(),
            "finished_at": None,
            "file_path": None,
            "_entries": entries,
        }
        with self._jobs_lock:
            self._jobs[job_id] = job
            self._prune_jobs_locked()
        thread = threading.Thread(target=self._run_job, args=(job_id,), daemon=True)
        thread.start()
        return self.job_payload(job_id)

    def _prune_jobs_locked(self):
        finished = [
            j for j in self._jobs.values()
            if j.get("status") in ("done", "error")
        ]
        finished.sort(key=lambda j: j.get("finished_at") or j.get("created_at") or 0)
        while len(finished) > self.job_keep:
            old = finished.pop(0)
            path = old.get("file_path")
            if path:
                try:
                    Path(path).unlink(missing_ok=True)
                except OSError:
                    pass
            self._jobs.pop(old["id"], None)

    def _job_update(self, job_id: str, **fields):
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.update(fields)

    def _run_job(self, job_id: str):
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            entries = list(job.get("_entries") or [])
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        zip_path = self.tmp_dir / f"{job_id}.zip"
        completed = 0
        failed = 0
        with self._jobs_lock:
            failed = int(job.get("failed_files") or 0)
        try:
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
                for idx, entry in enumerate(entries):
                    self._job_update(job_id, current=entry["arcname"])
                    temp_path = self.tmp_dir / f"{job_id}_{idx}.part"
                    try:
                        try:
                            resp = _open_url(entry["url"], timeout=90.0)
                        except urllib.error.HTTPError as exc:
                            msg = f"HTTP {exc.code}"
                            if entry["format"] == "raw" and exc.code in (403, 404):
                                msg += "（相机未启用 DLNA RAW 下载，或该照片没有 RAW）"
                            raise PhotoError("dlna_download", msg) from exc
                        except OSError as exc:
                            raise PhotoError("dlna_unreachable", f"网络错误：{exc}") from exc
                        try:
                            status = getattr(resp, "status", None) or resp.getcode()
                            if status != 200:
                                raise PhotoError("dlna_download", f"相机返回 HTTP {status}")
                            headers = {k.lower(): v for k, v in resp.headers.items()}
                            content_length = _int_or_none(headers.get("content-length"))
                            if entry.get("size") in (None, 0) and content_length:
                                self._job_update(job_id, total_bytes=(
                                    self._job_bytes(job_id) + content_length
                                ))
                            written = 0
                            with temp_path.open("wb") as fh:
                                while True:
                                    chunk = resp.read(65536)
                                    if not chunk:
                                        break
                                    fh.write(chunk)
                                    written += len(chunk)
                                    self._job_add_bytes(job_id, len(chunk))
                            if written <= 0:
                                raise PhotoError("dlna_download", "相机返回空文件")
                        finally:
                            try:
                                resp.close()
                            except OSError:
                                pass
                        zf.write(temp_path, entry["arcname"])
                        completed += 1
                        self._job_update(job_id, completed_files=completed)
                    except PhotoError as exc:
                        failed += 1
                        with self._jobs_lock:
                            job = self._jobs.get(job_id)
                            if job is not None:
                                job["failed_files"] = failed
                                job.setdefault("errors", []).append({
                                    "name": entry["name"],
                                    "format": entry["format"],
                                    "error": exc.message,
                                })
                    except Exception as exc:  # noqa: BLE001
                        failed += 1
                        with self._jobs_lock:
                            job = self._jobs.get(job_id)
                            if job is not None:
                                job["failed_files"] = failed
                                job.setdefault("errors", []).append({
                                    "name": entry["name"],
                                    "format": entry["format"],
                                    "error": str(exc),
                                })
                    finally:
                        try:
                            temp_path.unlink(missing_ok=True)
                        except OSError:
                            pass
            if completed <= 0:
                try:
                    zip_path.unlink(missing_ok=True)
                except OSError:
                    pass
                self._job_update(
                    job_id, status="error", current="", finished_at=time.time(),
                    file_path=None, error="全部文件下载失败",
                )
                return
            self._job_update(
                job_id, status="done", current="", finished_at=time.time(),
                file_path=str(zip_path),
            )
        except Exception as exc:  # noqa: BLE001
            try:
                zip_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._job_update(
                job_id, status="error", current="", finished_at=time.time(),
                file_path=None, error=str(exc),
            )

    def _job_bytes(self, job_id: str) -> int:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            return int(job.get("total_bytes") or 0) if job else 0

    def _job_add_bytes(self, job_id: str, n: int):
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["downloaded_bytes"] = int(job.get("downloaded_bytes") or 0) + int(n)

    def job_payload(self, job_id: str) -> dict:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise PhotoError("not_found", "下载任务不存在")
            data = {
                k: job.get(k) for k in (
                    "id", "status", "format", "total_files", "completed_files",
                    "failed_files", "current", "downloaded_bytes", "total_bytes",
                    "errors", "error", "filename", "created_at", "finished_at",
                )
            }
            data["errors"] = list(job.get("errors") or [])
            data["processed_files"] = (
                int(data.get("completed_files") or 0) + int(data.get("failed_files") or 0)
            )
            done = job.get("status") == "done" and job.get("file_path")
            data["download_url"] = (
                f"/api/photos/download/{job_id}/file" if done else None
            )
        return data

    def job_file(self, job_id: str) -> tuple[Path, str]:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise PhotoError("not_found", "下载任务不存在")
            if job.get("status") != "done" or not job.get("file_path"):
                raise PhotoError("bad_request", "下载任务尚未完成")
            path = Path(job["file_path"])
            filename = job.get("filename") or f"{job_id}.zip"
        if not path.is_file():
            raise PhotoError("not_found", "下载文件已被清理，请重新下载")
        return path, filename
