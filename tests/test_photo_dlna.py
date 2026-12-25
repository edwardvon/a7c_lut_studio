"""照片接收（DLNA 图库 / 日期 / JPG+RAW 下载）离线单测。

用本地假 DLNA MediaServer 模拟相机，不连接真实相机、不写项目外路径。
运行：python -m unittest tests.test_photo_dlna -v
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import photo_dlna as PD  # noqa: E402
import server as SRV  # noqa: E402
import store as S  # noqa: E402


def make_tmp_dir():
    tmp = ROOT / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=str(tmp))


def _jpg_bytes(name: str) -> bytes:
    return b"\xff\xd8\xff\xe0ORG-" + name.encode("ascii") + b"\xff\xd9"


def _arw_bytes(name: str, explicit: bool = False) -> bytes:
    tag = b"EXPLICIT" if explicit else b"DERIVED"
    return b"II*\x00" + tag + b"-" + name.encode("ascii")


def _thumb_bytes(name: str, size: str = "SM") -> bytes:
    return b"\xff\xd8\xff\xe0" + size.encode("ascii") + b"-THUMB-" + name.encode("ascii") + b"\xff\xd9"


class FakeDlnaServer:
    """最小 DLNA MediaServer：PhotoRoot -> Date -> 日期容器 -> 照片条目。"""

    def __init__(self, photos: list[dict], *, raw_ready: bool = True,
                 patched_enum: bool = False, include_thumbs: bool = True,
                 sm_fails: bool = False):
        self.photos = photos
        self.raw_ready = raw_ready
        self.patched_enum = patched_enum
        self.include_thumbs = include_thumbs
        self.sm_fails = sm_fails
        self.requests: list[str] = []
        self.port = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # noqa: A003
                return

            def _send(self, status: int, body: bytes, ctype: str = "text/xml; charset=utf-8"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                fake.requests.append(self.path)
                path = urlsplit(self.path).path
                if path == "/dd.xml":
                    body = (
                        '<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0">'
                        "<device><friendlyName>TestCam</friendlyName>"
                        "<manufacturer>Sony Corporation</manufacturer>"
                        "<modelName>SonyImagingDevice</modelName>"
                        "<UDN>uuid:test-dlna</UDN>"
                        "<serviceList><service>"
                        "<serviceType>urn:schemas-upnp-org:service:ContentDirectory:1</serviceType>"
                        "<serviceId>urn:upnp-org:serviceId:ContentDirectory</serviceId>"
                        "<SCPDURL>/CdsDesc.xml</SCPDURL>"
                        "<controlURL>/upnp/control/ContentDirectory</controlURL>"
                        "</service></serviceList></device></root>"
                    ).encode("utf-8")
                    return self._send(200, body)
                upper = path.upper()
                if upper.endswith(".ARW"):
                    if not fake.raw_ready:
                        return self._send(404, b"", "application/octet-stream")
                    token = urlsplit(self.path).query
                    name = Path(path).stem.replace("ORG_", "")
                    explicit = fake.patched_enum and "ARW" in token.upper()
                    if not fake.patched_enum:
                        explicit = False
                    return self._send(200, _arw_bytes(name, explicit=explicit),
                                      "application/octet-stream")
                if upper.endswith((".JPG", ".JPEG")):
                    name = Path(path).stem
                    if name.startswith("SM_"):
                        if fake.sm_fails:
                            return self._send(404, b"", "image/jpeg")
                        return self._send(200, _thumb_bytes(name[3:], "SM"), "image/jpeg")
                    if name.startswith("TN_"):
                        return self._send(200, _thumb_bytes(name[3:], "TN"), "image/jpeg")
                    if name.startswith("ORG_"):
                        return self._send(200, _jpg_bytes(name[4:]), "image/jpeg")
                    return self._send(404, b"", "image/jpeg")
                return self._send(404, b"not found")

            def _didl_response(self, didl: str, count: int):
                envelope = (
                    '<?xml version="1.0"?><s:Envelope '
                    'xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
                    "<s:Body><u:BrowseResponse "
                    'xmlns:u="urn:schemas-upnp-org:service:ContentDirectory:1">'
                    f"<Result>{escape(didl)}</Result>"
                    f"<NumberReturned>{count}</NumberReturned>"
                    f"<TotalMatches>{count}</TotalMatches>"
                    "</u:BrowseResponse></s:Body></s:Envelope>"
                ).encode("utf-8")
                self._send(200, envelope)

            def _container_didl(self, cid: str, title: str, child_count: int):
                return (
                    '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
                    'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
                    'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
                    f'<container id="{cid}" parentID="x" restricted="1" childCount="{child_count}">'
                    f"<dc:title>{escape(title)}</dc:title>"
                    "<upnp:class>object.container</upnp:class>"
                    "</container></DIDL-Lite>"
                )

            def _res_url(self, prefix: str, name: str, ext: str, token: str, size: int | None = None):
                url = f"http://127.0.0.1:{fake.port}/{prefix}_{name}.{ext}?token={token}"
                pn = {"LRG": "JPEG_LRG", "SM": "JPEG_SM", "TN": "JPEG_TN"}.get(prefix)
                proto = (f"http-get:*:image/jpeg:DLNA.ORG_PN={pn};DLNA.ORG_CI=1"
                         if pn and size is None else "http-get:*:image/jpeg:*")
                if size is None:
                    return f'<res protocolInfo="{proto}">{escape(url)}</res>'
                return (
                    f'<res protocolInfo="{proto}" size="{size}" '
                    f'resolution="6000x4000">{escape(url)}</res>'
                )

            def _item_didl(self, photo: dict, *, arw: bool, item_id: str, token: str):
                name = photo["name"]
                date = "" if photo.get("_no_date") else (photo.get("date") or "")
                date_xml = f"<dc:date>{escape(date + 'T' + photo.get('time', '00:00:00'))}</dc:date>" if date else ""
                if arw:
                    body = _arw_bytes(name, explicit=True)
                    res = self._res_url("ORG", name, "ARW", token, len(body))
                    title = f"{name}.ARW"
                else:
                    jpg = _jpg_bytes(name)
                    res = self._res_url("LRG", name, "JPG", token)
                    if fake.include_thumbs:
                        res += (
                            self._res_url("SM", name, "JPG", token)
                            + self._res_url("TN", name, "JPG", token)
                        )
                    res += self._res_url("ORG", name, "JPG", token, len(jpg))
                    title = f"{name}.JPG"
                return (
                    '<item id="' + item_id + '" parentID="' + (photo.get("_cid") or "") +
                    '" restricted="1">'
                    f"<dc:title>{escape(title)}</dc:title>"
                    "<upnp:class>object.item.imageItem.photo</upnp:class>"
                    f"{date_xml}{res}</item>"
                )

            def do_POST(self):  # noqa: N802
                if urlsplit(self.path).path != "/upnp/control/ContentDirectory":
                    return self._send(404, b"")
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8", "replace")
                start = body.find("<ObjectID>")
                end = body.find("</ObjectID>")
                object_id = body[start + 10:end] if start >= 0 and end > start else ""
                if object_id == "0":
                    didl = self._container_didl("PhotoRoot", "PhotoRoot", 1)
                    return self._didl_response(didl, 1)
                if object_id == "PhotoRoot":
                    didl = self._container_didl("C_DATE", "Date", 2)
                    return self._didl_response(didl, 1)
                if object_id == "C_DATE":
                    dates = sorted({p["date"] or "unknown" for p in fake.photos}, reverse=True)
                    items = "".join(
                        (
                            '<container id="C_' + d + '" parentID="C_DATE" restricted="1" childCount="1">'
                            f"<dc:title>{escape(d)}</dc:title>"
                            "<upnp:class>object.container</upnp:class></container>"
                        )
                        for d in dates
                    )
                    return self._didl_response(
                        '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
                        'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
                        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
                        + items + "</DIDL-Lite>",
                        len(dates),
                    )
                if object_id.startswith("C_"):
                    date = object_id[2:]
                    entries = []
                    counter = 0
                    for photo in fake.photos:
                        if (photo.get("date") or "unknown") != date:
                            continue
                        photo = {**photo, "_cid": object_id}
                        counter += 1
                        item_id = f"J_{photo['name']}_{counter}"
                        entries.append(self._item_didl(photo, arw=False, item_id=item_id,
                                                       token=item_id))
                        if fake.patched_enum:
                            arw_id = f"ARW_{photo['name']}_{counter}"
                            entries.append(self._item_didl(photo, arw=True, item_id=arw_id,
                                                           token=arw_id))
                    didl = (
                        '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
                        'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
                        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
                        + "".join(entries) + "</DIDL-Lite>"
                    )
                    return self._didl_response(didl, len(entries))
                return self._didl_response(
                    '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
                    'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
                    'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"></DIDL-Lite>',
                    0,
                )

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class PhotoDlnaTests(unittest.TestCase):
    PHOTOS = [
        {"name": "DSC00412", "date": "2026-12-23", "time": "10:25:00"},
        {"name": "DSC00413", "date": "2026-12-23", "time": "10:25:30"},
        # 故意不提供 dc:date，验证按日期目录名回退
        {"name": "DSC00438", "date": "2026-12-24", "time": "", "_no_date": True},
    ]

    def setUp(self):
        self.tmp = make_tmp_dir()
        self.store = S.Store(Path(self.tmp.name) / "photo.db")
        self.photo_state = PD.PhotoState(tmp_dir=Path(self.tmp.name) / "jobs")
        self.httpd = SRV.PlatformServer(
            ("127.0.0.1", 0), SRV.Handler, self.store, photo_state=self.photo_state
        )
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"
        self.fake = None

    def tearDown(self):
        if self.fake is not None:
            self.fake.close()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _fake(self, photos=None, **kwargs):
        if photos is None:
            photos = [dict(p) for p in self.PHOTOS]
        self.fake = FakeDlnaServer(photos, **kwargs)
        return self.fake

    def _json(self, path: str, payload=None, method=None):
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _error(self, path: str, payload=None, method=None):
        try:
            self._json(path, payload, method)
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
        self.fail("expected HTTPError")

    def _get_bytes(self, path: str):
        with urllib.request.urlopen(self.base + path, timeout=20) as resp:
            return resp.read(), dict(resp.headers)

    def _connect(self, fake=None, **kwargs):
        fake = fake or self._fake(**kwargs)
        res = self._json("/api/photos/connect", {
            "host": "127.0.0.1", "port": fake.port,
        })
        return res, fake

    def _wait_job(self, job_id: str, timeout: float = 8.0):
        deadline = time.time() + timeout
        job = None
        while time.time() < deadline:
            job = self._json(f"/api/photos/download/{job_id}")["job"]
            if job["status"] != "running":
                return job
            time.sleep(0.05)
        self.fail(f"job timeout: {job}")

    def test_connect_library_date_filter_and_single_download(self):
        before = self._json("/api/photos/library")
        self.assertFalse(before["connected"])

        res, fake = self._connect()
        self.assertTrue(res["connected"])
        self.assertEqual(res["host"], "127.0.0.1")
        self.assertEqual(res["port"], fake.port)
        self.assertEqual(res["camera"]["friendly_name"], "TestCam")
        self.assertEqual(res["total"], 3)
        # 枚举无显式 ARW 时，通过探测推导的 ARW 地址确认 RAW 可用
        self.assertTrue(res["raw_supported"])
        self.assertEqual(res["raw_source"], "probed")
        self.assertEqual(res["raw_message"], "")
        self.assertEqual(res["dates"], [
            {"date": "2026-12-24", "count": 1},
            {"date": "2026-12-23", "count": 2},
        ])
        self.assertEqual([p["name"] for p in res["photos"]],
                         ["DSC00438", "DSC00413", "DSC00412"])
        latest = res["photos"][0]
        self.assertEqual(latest["date"], "2026-12-24")
        self.assertEqual(latest["width"], 6000)
        self.assertEqual(latest["height"], 4000)
        self.assertTrue(latest["has_jpg"])
        self.assertTrue(latest["has_raw"])
        self.assertNotIn("_raw_url", latest)
        self.assertNotIn("_jpg_url", latest)
        self.assertEqual(latest["size"], len(_jpg_bytes("DSC00438")))

        # 缩略图严格走原机 DIDL 提供的 SM 链接（DLNA.ORG_PN=JPEG_SM; DLNA.ORG_CI=1，无 size）
        thumb = self._get_bytes(f"/api/photos/{latest['id']}/thumb")[0]
        self.assertIn(b"SM-THUMB-DSC00438", thumb)
        reqs = list(fake.requests)
        self.assertTrue(any(p.startswith("/SM_DSC00438.JPG?token=") for p in reqs))
        self.assertFalse(any(p.startswith("/ORG_DSC00438.JPG") for p in reqs))
        # 单张 JPG
        body, headers = self._get_bytes(f"/api/photos/{latest['id']}/download?format=jpg")
        self.assertEqual(body, _jpg_bytes("DSC00438"))
        self.assertIn("DSC00438.JPG", headers.get("Content-Disposition", ""))
        # 单张 RAW（由 ORG JPG 推导 .ARW 并沿用 query）
        raw, headers = self._get_bytes(f"/api/photos/{latest['id']}/download?format=raw")
        self.assertEqual(raw, _arw_bytes("DSC00438"))
        self.assertIn("DSC00438.ARW", headers.get("Content-Disposition", ""))

        # 批量 JPG ZIP
        ids = [p["id"] for p in res["photos"]]
        started = self._json("/api/photos/download", {"ids": ids, "format": "jpg"})
        job = self._wait_job(started["job"]["id"])
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["completed_files"], 3)
        self.assertEqual(job["failed_files"], 0)
        self.assertTrue(job["download_url"])
        zdata = self._get_bytes(job["download_url"])[0]
        zf = zipfile.ZipFile(io.BytesIO(zdata))
        self.assertEqual(sorted(zf.namelist()),
                         ["DSC00412.JPG", "DSC00413.JPG", "DSC00438.JPG"])
        self.assertEqual(zf.read("DSC00412.JPG"), _jpg_bytes("DSC00412"))

        # 批量 RAW ZIP
        started = self._json("/api/photos/download", {"ids": ids[:2], "format": "raw"})
        job = self._wait_job(started["job"]["id"])
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["completed_files"], 2)
        zf = zipfile.ZipFile(io.BytesIO(self._get_bytes(job["download_url"])[0]))
        self.assertEqual(sorted(zf.namelist()), ["DSC00413.ARW", "DSC00438.ARW"])
        self.assertTrue(zf.read("DSC00413.ARW").startswith(b"II*\x00"))

        # 同时下载 JPG + RAW
        started = self._json("/api/photos/download", {"ids": ids[:1], "format": "both"})
        job = self._wait_job(started["job"]["id"])
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["total_files"], 2)
        zf = zipfile.ZipFile(io.BytesIO(self._get_bytes(job["download_url"])[0]))
        self.assertEqual(sorted(zf.namelist()), ["DSC00438.ARW", "DSC00438.JPG"])

        # 刷新与断开
        again = self._json("/api/photos/connect", {"host": "127.0.0.1", "port": fake.port})
        self.assertEqual(again["total"], 3)
        off = self._json("/api/photos/disconnect", {}, method="POST")
        self.assertFalse(off["connected"])
        self.assertFalse(self._json("/api/photos/library")["connected"])
        code, _ = self._error(f"/api/photos/{latest['id']}/thumb")
        self.assertEqual(code, 404)

    def test_patched_enumeration_merges_jpg_and_raw(self):
        res, _ = self._connect(patched_enum=True)
        # 相机分别枚举 JPG 与 ARW 条目时，同一张照片仍只生成一条记录
        self.assertEqual(res["total"], 3)
        self.assertEqual(len(res["photos"]), 3)
        self.assertTrue(res["raw_supported"])
        self.assertEqual(res["raw_source"], "enumerated")
        photo = next(p for p in res["photos"] if p["name"] == "DSC00412")
        self.assertTrue(photo["has_jpg"])
        self.assertTrue(photo["has_raw"])
        self.assertTrue(photo["title"].upper().endswith(".JPG"))
        # 优先使用枚举出的 ARW 资源（token 带 ARW 标记），不是从 JPG 推导
        raw, _ = self._get_bytes(f"/api/photos/{photo['id']}/download?format=raw")
        self.assertEqual(raw, _arw_bytes("DSC00412", explicit=True))

    def test_raw_unavailable_detected_and_disabled(self):
        res, _ = self._connect(raw_ready=False)
        self.assertFalse(res["raw_supported"])
        self.assertIsNone(res["raw_source"])
        self.assertIn("RAW", res["raw_message"])
        self.assertIn("404", res["raw_message"])
        self.assertTrue(all(not p["has_raw"] for p in res["photos"]))
        photo = res["photos"][0]
        # 单张 RAW 被拒绝（前端按钮禁用，后端也不放行）
        code, data = self._error(f"/api/photos/{photo['id']}/download?format=raw")
        self.assertEqual(code, 404)
        self.assertEqual(data["error"], "no_file")
        # 批量 RAW 没有任何可用文件时直接拒绝
        code, data = self._error("/api/photos/download", {
            "ids": [p["id"] for p in res["photos"]], "format": "raw",
        })
        self.assertEqual(code, 400)
        self.assertEqual(data["error"], "no_files")
        # JPG 仍正常可用
        jpg, _ = self._get_bytes(f"/api/photos/{photo['id']}/download?format=jpg")
        self.assertTrue(jpg.startswith(b"\xff\xd8"))

    def test_enumerated_raw_link_probe_failure_disables_raw(self):
        res, _ = self._connect(raw_ready=False, patched_enum=True)
        self.assertFalse(res["raw_supported"])
        self.assertIsNone(res["raw_source"])
        self.assertIn("枚举到 RAW 链接但测试失败", res["raw_message"])
        self.assertTrue(all(not p["has_raw"] for p in res["photos"]))

    def test_thumbnail_falls_back_to_original_tn_link(self):
        res, fake = self._connect(sm_fails=True)
        photo = next(p for p in res["photos"] if p["name"] == "DSC00412")
        thumb = self._get_bytes(f"/api/photos/{photo['id']}/thumb")[0]
        self.assertIn(b"TN-THUMB-DSC00412", thumb)
        reqs = list(fake.requests)
        self.assertTrue(any(p.startswith("/SM_DSC00412.JPG?token=") for p in reqs))
        self.assertTrue(any(p.startswith("/TN_DSC00412.JPG?token=") for p in reqs))
        self.assertFalse(any(p.startswith("/ORG_DSC00412.JPG") for p in reqs))

    def test_thumbnail_without_camera_links_does_not_download_org(self):
        res, fake = self._connect(include_thumbs=False)
        photo = next(p for p in res["photos"] if p["name"] == "DSC00412")
        code, data = self._error(f"/api/photos/{photo['id']}/thumb")
        self.assertEqual(code, 404)
        self.assertEqual(data["error"], "no_thumbnail")
        # 严格不使用 ORG 原图兜底或本地生成缩略图
        self.assertFalse(any(p.startswith("/ORG_DSC00412.JPG") for p in fake.requests))

    def test_validation_and_unreachable_errors(self):
        code, data = self._error("/api/photos/connect", {"host": "bad host/", "port": 64321})
        self.assertEqual(code, 400)
        code, data = self._error("/api/photos/connect", {"host": "127.0.0.1", "port": 70000})
        self.assertEqual(code, 400)

        # 找一个未监听端口，验证连接失败信息
        probe = FakeDlnaServer([])
        closed_port = probe.port
        probe.close()
        code, data = self._error("/api/photos/connect", {
            "host": "127.0.0.1", "port": closed_port,
        })
        self.assertEqual(code, 502)
        self.assertEqual(data["error"], "dlna_unreachable")

        res, _ = self._connect()
        ids = [p["id"] for p in res["photos"]]
        code, _ = self._error("/api/photos/download", {"ids": [], "format": "jpg"})
        self.assertEqual(code, 400)
        code, _ = self._error("/api/photos/download", {"ids": ids, "format": "tiff"})
        self.assertEqual(code, 400)
        code, _ = self._error("/api/photos/download", {"ids": ["p_missing"], "format": "jpg"})
        self.assertEqual(code, 404)


if __name__ == "__main__":
    unittest.main()
