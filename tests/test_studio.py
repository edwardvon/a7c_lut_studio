"""滤镜工坊 M0 单测：cube/DCP 校验、草稿存储、配置摘要与 HTTP 接口。

运行：python -m unittest tests.test_studio -v
"""
from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import server as SRV  # noqa: E402
import store as S  # noqa: E402
from studio import config as C  # noqa: E402
from studio.cube import validate_cube  # noqa: E402
from studio.dcp import validate_dcp  # noqa: E402
from studio.drafts import DraftConflict, DraftNotFound, DraftStore  # noqa: E402
from studio.errors import StudioError  # noqa: E402
from studio.service import StudioService  # noqa: E402


def make_tmp_dir():
    tmp = ROOT / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=str(tmp))


def identity_cube(size: int = 2) -> bytes:
    lines = ["TITLE \"identity test\"", f"LUT_3D_SIZE {size}",
             "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0"]
    for bi in range(size):
        for gi in range(size):
            for ri in range(size):
                lines.append(f"{ri / (size - 1):.6f} {gi / (size - 1):.6f} {bi / (size - 1):.6f}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def build_dcp(tags: list[tuple[int, int, bytes]]) -> bytes:
    """构造最小 TIFF/DCP 文件（小端）。tags: (tag_id, type, payload_bytes)。"""
    ifd_offset = 8
    entries = []
    extra = b""
    base = ifd_offset + 2 + len(tags) * 12 + 4
    for tag, kind, payload in sorted(tags):
        unit = {2: 1, 3: 2, 4: 4, 10: 8, 11: 4}[kind]
        count = len(payload) // unit
        if len(payload) <= 4:
            val = payload.ljust(4, b"\0")
            entries.append(struct.pack("<HHI", tag, kind, count) + val)
        else:
            off = base + len(extra)
            entries.append(struct.pack("<HHII", tag, kind, count, off))
            extra += payload
            if len(extra) % 2:
                extra += b"\0"
    header = b"II" + struct.pack("<HI", 42, ifd_offset)
    body = struct.pack("<H", len(tags)) + b"".join(entries) + struct.pack("<I", 0)
    return header + body + extra


def rational_payload(values: list[float]) -> bytes:
    return b"".join(struct.pack("<ii", int(round(v * 1024)), 1024) for v in values)


def minimal_dcp(*, with_look: bool = True, with_matrix: bool = True) -> bytes:
    tags: list[tuple[int, int, bytes]] = [
        (50708, 2, b"TestCam\0"),
        (50936, 2, b"Test Profile\0"),
    ]
    if with_matrix:
        tags.append((50721, 10, rational_payload([1, 0, 0, 0, 1, 0, 0, 0, 1])))
    if with_look:
        tags.append((50940, 11, struct.pack("<4f", 0.0, 0.0, 1.0, 1.0)))
    return build_dcp(tags)


class CubeValidationTests(unittest.TestCase):
    def test_valid_cube(self):
        report = validate_cube(identity_cube(2), "identity.cube")
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["summary"]["size"], 2)
        self.assertEqual(report["summary"]["entries"], 8)
        self.assertEqual(len(report["tone_curve"]), 96)
        self.assertAlmostEqual(report["tone_curve"][0], 0.0, places=3)
        self.assertAlmostEqual(report["tone_curve"][-1], 1.0, places=3)
        self.assertEqual(report["format"], "cube")

    def test_reject_1d_and_bad_count_and_size(self):
        one_d = b"LUT_1D_SIZE 16\n" + b"0 0 0\n" * 16
        r = validate_cube(one_d, "one.cube")
        self.assertFalse(r["valid"])
        self.assertIn("1D", r["error"])

        bad_count = identity_cube(2).replace(b"0.000000 0.000000 1.000000\n", b"")
        r = validate_cube(bad_count, "bad.cube")
        self.assertFalse(r["valid"])
        self.assertIn("数据行数", r["error"])

        no_size = b"0 0 0\n1 1 1\n"
        r = validate_cube(no_size, "nosize.cube")
        self.assertFalse(r["valid"])
        self.assertIn("LUT_3D_SIZE", r["error"])

        bad_size = b"LUT_3D_SIZE 1\n0 0 0\n"
        r = validate_cube(bad_size, "size1.cube")
        self.assertFalse(r["valid"])

    def test_warn_out_of_range_values(self):
        data = identity_cube(2).replace(b"1.000000 1.000000 1.000000", b"1.500000 1.000000 1.000000")
        report = validate_cube(data, "over.cube")
        self.assertTrue(report["valid"])
        self.assertTrue(any(c["key"] == "range" and c["status"] == "warn" for c in report["checks"]))

    def test_reject_empty(self):
        r = validate_cube(b"", "empty.cube")
        self.assertFalse(r["valid"])


class DcpValidationTests(unittest.TestCase):
    def test_valid_dcp(self):
        report = validate_dcp(minimal_dcp(), "minimal.dcp")
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["summary"]["color_matrices"], ["ColorMatrix1"])
        self.assertEqual(report["summary"]["tone_curve_points"], 2)
        self.assertEqual(len(report["tone_curve"]), 96)

    def test_missing_look_and_matrix(self):
        r = validate_dcp(minimal_dcp(with_look=False), "nolook.dcp")
        self.assertFalse(r["valid"])
        self.assertIn("便携 look", r["error"])
        r2 = validate_dcp(minimal_dcp(with_matrix=False), "nomatrix.dcp")
        self.assertFalse(r2["valid"])
        self.assertIn("ColorMatrix", r2["error"])

    def test_bad_container(self):
        r = validate_dcp(b"not a tiff", "bad.dcp")
        self.assertFalse(r["valid"])
        self.assertIn("字节序", r["error"])


class DraftServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp_dir()
        self.drafts_dir = Path(self.tmp.name) / "drafts"
        self.service = StudioService(self.drafts_dir)

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_list_update_delete(self):
        res = self.service.import_file("my_look.cube", identity_cube(2))
        self.assertTrue(res["valid"])
        draft = res["draft"]
        self.assertEqual(draft["status"], "preview")
        self.assertEqual(draft["meta"]["look_name"], "my_look")
        self.assertEqual(draft["input_domain"], "display")
        self.assertEqual(draft["pre_adjust"]["exposure"], 0.0)
        self.assertEqual(draft["pre_adjust"]["strength"], 100)

        listed = self.service.list_drafts()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], draft["id"])
        self.assertEqual(listed[0]["format"], "cube")

        # 重复导入：生成草稿但带重复来源 warning
        dup = self.service.import_file("copy.cube", identity_cube(2))
        self.assertTrue(dup["valid"])
        self.assertTrue(any(c["key"] == "duplicate" and c["status"] == "warn"
                            for c in dup["report"]["checks"]))

        updated = self.service.update_draft(draft["id"], {
            "meta": {"look_name": "暖调胶片", "look_id": "warm-film",
                     "short_code": "WARM", "revision": 2},
            "input_domain": "linear",
            "pre_adjust": {"exposure": 9, "contrast": 25, "unknown": 1},
        })
        self.assertEqual(updated["meta"]["look_name"], "暖调胶片")
        self.assertEqual(updated["meta"]["revision"], 2)
        self.assertEqual(updated["input_domain"], "linear")
        self.assertEqual(updated["pre_adjust"]["exposure"], 3.0)   # 夹取上限
        self.assertEqual(updated["pre_adjust"]["contrast"], 25)
        self.assertNotIn("unknown", updated["pre_adjust"])

        # 非法字段/值
        with self.assertRaises(StudioError) as ctx:
            self.service.update_draft(draft["id"], {"meta": {"look_name": "长" * 30}})
        self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(StudioError):
            self.service.update_draft(draft["id"], {"input_domain": "nope"})
        with self.assertRaises(StudioError):
            self.service.update_draft(draft["id"], {"status": "trained"})

        # 唯一 ID 冲突（另一草稿已默认 copy）
        with self.assertRaises(StudioError) as ctx:
            self.service.update_draft(draft["id"], {"meta": {"look_id": "copy"}})
        self.assertEqual(ctx.exception.status, 409)

        self.assertTrue(self.service.delete_draft(draft["id"]))
        with self.assertRaises(StudioError) as ctx:
            self.service.get_draft(draft["id"])
        self.assertEqual(ctx.exception.status, 404)

    def test_invalid_import_no_draft(self):
        res = self.service.import_file("bad.cube", b"LUT_1D_SIZE 4\n")
        self.assertFalse(res["valid"])
        self.assertIsNone(res["draft"])
        self.assertEqual(self.service.list_drafts(), [])
        with self.assertRaises(StudioError) as ctx:
            self.service.import_file("note.txt", b"hello")
        self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(StudioError) as ctx:
            self.service.import_file("../evil.cube", identity_cube(2))
        self.assertEqual(ctx.exception.status, 400)

    def test_dcp_draft_and_domain_fixed(self):
        res = self.service.import_file("astia.dcp", minimal_dcp())
        self.assertTrue(res["valid"])
        draft = res["draft"]
        self.assertIsNone(draft["input_domain"])
        with self.assertRaises(StudioError):
            self.service.update_draft(draft["id"], {"input_domain": "display"})
        # pre_adjust 部分更新保留其余默认值
        upd = self.service.update_draft(draft["id"], {"pre_adjust": {"saturation": -20}})
        self.assertEqual(upd["pre_adjust"]["saturation"], -20)
        self.assertEqual(upd["pre_adjust"]["strength"], 100)

    def test_config_payload_isolated(self):
        base = Path(self.tmp.name) / "base_pack.json"
        base.write_text("{}", "utf-8")
        frames_dir = Path(self.tmp.name) / "frames"
        frames_dir.mkdir()
        env = {
            "LUT_STUDIO_DATA_DIR": str(Path(self.tmp.name)),
            "LUT_STUDIO_BASE_PACK": str(base),
            "LUT_STUDIO_TRAINING_FRAMES": str(frames_dir),
        }
        with mock.patch.dict(os.environ, env, clear=False):
            cfg = self.service.config_payload()
        self.assertTrue(cfg["base_pack"]["ready"])
        self.assertEqual(cfg["stage"], "M1")
        self.assertEqual(cfg["training_frames"]["local"], 0)
        self.assertEqual(cfg["training_frames"]["builtin"], len(
            [p for p in (ROOT / "assets").iterdir() if p.suffix.lower() == ".arw"]))
        self.assertTrue(any(d["key"] == "display" for d in cfg["input_domains"]))
        keys = [d["key"] for d in cfg["pre_adjust_defs"]]
        for key in ("exposure", "highlights", "shadows", "saturation", "temperature", "strength",
                    "split_shadow_sat", "split_balance", "red_h", "blue_s", "magenta_l"):
            self.assertIn(key, keys)
        self.assertEqual(len(cfg["hsl_channels"]), 8)
        self.assertEqual([c["key"] for c in cfg["curve_channels"]], ["rgb", "r", "g", "b"])
        self.assertIn("curves", cfg["default_pre_adjust"])


class PreAdjustMathTests(unittest.TestCase):
    def _img(self):
        import numpy as np
        # 4 个像素：[红, 绿, 蓝, 灰]，形状 (4, 3)
        return np.array([
            [0.5, 0.2, 0.2],
            [0.2, 0.5, 0.2],
            [0.2, 0.2, 0.5],
            [0.5, 0.5, 0.5],
        ], dtype=np.float32)

    def test_identity_and_exposure(self):
        from studio.pre_adjust import apply_pre_adjust
        img = self._img()
        out = apply_pre_adjust(img, C.DEFAULT_PRE_ADJUST)
        self.assertTrue(np_allclose(out, img, atol=1e-5))
        bright = apply_pre_adjust(img, {"exposure": 1.0})
        self.assertGreater(float(bright[3].mean()), float(img[3].mean()))
        # 强度 0 应回到原始
        none = apply_pre_adjust(img, {"exposure": 2.0, "strength": 0})
        self.assertTrue(np_allclose(none, img, atol=1e-5))

    def test_saturation_temperature_and_hsl(self):
        from studio.pre_adjust import apply_pre_adjust
        img = self._img()
        gray = apply_pre_adjust(img, {"saturation": -100})
        spread = gray.max(axis=1) - gray.min(axis=1)
        self.assertLess(float(spread.max()), 0.03)
        warm = apply_pre_adjust(img, {"temperature": 60})
        self.assertGreater(float(warm[3, 0] - warm[3, 2]),
                           float(img[3, 0] - img[3, 2]))
        # HSL：把红色通道的饱和度降为 -100，红色像素应变灰一些
        hsl = apply_pre_adjust(img, {"red_s": -100})
        self.assertLess(float(hsl[0, 0] - hsl[0, 1]), float(img[0, 0] - img[0, 1]))
        # 分离色调：阴影加蓝，暗灰像素应偏蓝
        dark = img * 0.25
        toned = apply_pre_adjust(dark, {"split_shadow_sat": 60, "split_shadow_hue": 240})
        self.assertGreater(float(toned[3, 2]), float(toned[3, 0]))

    def test_highlights_and_shadows(self):
        import numpy as np
        from studio.pre_adjust import apply_pre_adjust
        high = np.full((2, 2, 3), 0.85, dtype=np.float32)
        low = np.full((2, 2, 3), 0.1, dtype=np.float32)
        self.assertLess(float(apply_pre_adjust(high, {"highlights": -80}).mean()),
                        float(high.mean()))
        self.assertGreater(float(apply_pre_adjust(low, {"shadows": 80}).mean()),
                           float(low.mean()))

    def test_curves_and_normalize(self):
        import numpy as np
        from studio.pre_adjust import apply_pre_adjust, eval_curve
        # 单调曲线端点与单调性
        pts = [[0, 0], [0.25, 0.15], [0.75, 0.85], [1, 1]]
        xs = np.linspace(0, 1, 32)
        ys = eval_curve(pts, xs)
        self.assertTrue(np.all(np.diff(ys) >= -1e-6))
        self.assertAlmostEqual(float(ys[0]), 0.0, places=5)
        self.assertAlmostEqual(float(ys[-1]), 1.0, places=5)
        # RGB 曲线提亮中间调
        mid = np.full((2, 2, 3), 0.4, dtype=np.float32)
        curves = {"rgb": [[0, 0], [0.4, 0.62], [1, 1]]}
        lifted = apply_pre_adjust(mid, {"curves": curves})
        self.assertGreater(float(lifted.mean()), 0.5)
        # R 通道压暗只影响红通道
        curves_r = {"r": [[0, 0], [0.4, 0.2], [1, 1]]}
        lowered = apply_pre_adjust(mid, {"curves": curves_r})
        self.assertLess(float(lowered[0, 0, 0]), 0.3)
        self.assertAlmostEqual(float(lowered[0, 0, 1]), 0.4, places=3)
        # 校验：非法曲线被拒绝
        with self.assertRaises(ValueError):
            C.normalize_curves({"rgb": [[0, 0], [0, 1], [1, 1]]})
        with self.assertRaises(ValueError):
            C.normalize_curves({"rgb": [[0.2, 0], [1, 1]]})
        norm = C.normalize_curves({"rgb": [[0, 0], [0.5, 0.6], [1, 1]]})
        self.assertEqual(norm["rgb"][1], [0.5, 0.6])
        self.assertEqual(norm["r"], [[0.0, 0.0], [1.0, 1.0]])

    def test_curves_service_persist_and_preview(self):
        tmp = make_tmp_dir()
        try:
            svc = StudioService(Path(tmp.name) / "drafts")
            did = svc.import_file("c.cube", identity_cube(2))["draft"]["id"]
            upd = svc.update_draft(did, {"pre_adjust": {
                "curves": {"rgb": [[0, 0], [0.5, 0.65], [1, 1]]},
            }})
            self.assertEqual(upd["pre_adjust"]["curves"]["rgb"][1], [0.5, 0.65])
            self.assertEqual(upd["pre_adjust"]["curves"]["r"], [[0.0, 0.0], [1.0, 1.0]])
            with self.assertRaises(StudioError):
                svc.update_draft(did, {"pre_adjust": {"curves": {"rgb": [[0.5, 0.5], [1, 1]]}}})
            if (C.builtin_cache_dir() / "iso100_preview.png").is_file():
                out = svc.render_preview(did, {
                    "image": {"kind": "builtin", "id": "iso100"},
                    "pre_adjust": upd["pre_adjust"],
                })
                self.assertTrue(svc.preview_png(out["preview_id"], "after").startswith(b"\x89PNG"))
        finally:
            tmp.cleanup()


def np_allclose(a, b, atol=1e-5):
    import numpy as np
    return bool(np.allclose(a, b, atol=atol))


class StudioPreviewTests(unittest.TestCase):
    def _need_cache(self):
        cache = C.builtin_cache_dir()
        if not (cache / "iso100_preview.png").is_file():
            self.skipTest("内置预览缓存不存在，先运行 preprocess_builtin.py")
        return cache

    def test_cube_preview_real_render(self):
        self._need_cache()
        tmp = make_tmp_dir()
        try:
            svc = StudioService(Path(tmp.name) / "drafts")
            res = svc.import_file("identity.cube", identity_cube(2))
            did = res["draft"]["id"]
            out = svc.render_preview(did, {
                "image": {"kind": "builtin", "id": "iso100"},
                "pre_adjust": {"exposure": 0.5, "contrast": 20, "saturation": 10},
            })
            self.assertLessEqual(max(out["width"], out["height"]), 1100)
            self.assertGreaterEqual(max(out["width"], out["height"]), 900)
            self.assertEqual(out["input_domain"], "display")
            self.assertEqual(out["urls"]["before"], "/api/preview/builtin/iso100/preview")
            hist = out["histogram"]
            self.assertEqual(hist["bins"], 64)
            for key in ("r", "g", "b", "luma"):
                self.assertEqual(len(hist[key]), 64)
                self.assertTrue(all(0.0 <= v <= 1.0 for v in hist[key]))
            self.assertGreaterEqual(hist["clip_highlight"], 0.0)
            self.assertLessEqual(hist["clip_highlight"], 1.0)
            before = svc.preview_png(out["preview_id"], "before")
            after = svc.preview_png(out["preview_id"], "after")
            diff = svc.preview_png(out["preview_id"], "diff")
            self.assertTrue(before.startswith(b"\x89PNG"))
            self.assertTrue(after.startswith(b"\x89PNG"))
            self.assertNotEqual(before, after)
            self.assertTrue(diff.startswith(b"\x89PNG"))
            # 缓存命中：第二次应更快且仍返回结果
            t0 = __import__("time").time()
            out2 = svc.render_preview(did, {
                "image": {"kind": "builtin", "id": "iso100"},
                "pre_adjust": {"exposure": 0.5, "contrast": 20, "saturation": 10},
            })
            self.assertLess(__import__("time").time() - t0, 3.0)
            self.assertEqual(out2["width"], out["width"])
            with self.assertRaises(StudioError) as ctx:
                svc.preview_png("missing", "after")
            self.assertEqual(ctx.exception.status, 404)
        finally:
            tmp.cleanup()

    def test_dcp_preview(self):
        cache = self._need_cache()
        if not (cache / "iso100_raw_linear.npz").is_file():
            self.skipTest("缺少 RAW 线性域缓存")
        tmp = make_tmp_dir()
        try:
            svc = StudioService(Path(tmp.name) / "drafts")
            res = svc.import_file("test.dcp", minimal_dcp())
            self.assertTrue(res["valid"], res["report"]["error"])
            did = res["draft"]["id"]
            out = svc.render_preview(did, {
                "image": {"kind": "builtin", "id": "iso100"},
                "pre_adjust": {"vibrance": 25},
            })
            self.assertEqual(out["format"], "dcp")
            png = svc.preview_png(out["preview_id"], "after")
            self.assertTrue(png.startswith(b"\x89PNG"))
        finally:
            tmp.cleanup()


class StudioHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp_dir()
        self.store = S.Store(Path(self.tmp.name) / "studio.db")
        studio = StudioService(Path(self.tmp.name) / "drafts")
        self.httpd = SRV.PlatformServer(("127.0.0.1", 0), SRV.Handler, self.store, studio)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _request(self, method: str, path: str, data: bytes | None = None,
                 headers: dict | None = None) -> tuple[int, dict]:
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_studio_flow(self):
        status, cfg = self._request("GET", "/api/studio/config")
        self.assertEqual(status, 200)
        self.assertTrue(cfg["ok"])
        self.assertEqual(cfg["stage"], "M1")
        self.assertIn("pre_adjust_defs", cfg)

        # 导入合法 cube
        status, res = self._request(
            "POST", "/api/studio/import?filename=warm.cube", identity_cube(2),
            {"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 200)
        self.assertTrue(res["valid"])
        draft_id = res["draft"]["id"]

        # 导入非法 cube：200 + valid false，不生成草稿
        status, bad = self._request(
            "POST", "/api/studio/import?filename=bad.cube", b"LUT_1D_SIZE 2\n0 0 0\n",
            {"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 200)
        self.assertFalse(bad["valid"])
        self.assertIsNone(bad["draft"])
        self.assertIn("1D", bad["report"]["error"])

        # 不支持的扩展名：400
        status, err = self._request(
            "POST", "/api/studio/import?filename=note.txt", b"hello",
            {"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 400)
        self.assertEqual(err["error"], "bad_name")

        status, listed = self._request("GET", "/api/studio/drafts")
        self.assertEqual(len(listed["drafts"]), 1)

        status, detail = self._request("GET", f"/api/studio/drafts/{draft_id}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["draft"]["meta"]["look_id"], "warm")

        status, patched = self._request(
            "PATCH", f"/api/studio/drafts/{draft_id}",
            json.dumps({"meta": {"look_name": "测试滤镜", "short_code": "TEST"},
                        "pre_adjust": {"highlights": -30, "shadows": 20},
                        "input_domain": "prophoto"}).encode("utf-8"),
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(patched["draft"]["meta"]["look_name"], "测试滤镜")
        self.assertEqual(patched["draft"]["pre_adjust"]["highlights"], -30)
        self.assertEqual(patched["draft"]["input_domain"], "prophoto")

        status, conflicted = self._request(
            "PATCH", f"/api/studio/drafts/{draft_id}",
            json.dumps({"meta": {"look_name": ""}}).encode("utf-8"),
            {"Content-Type": "application/json"})
        # 空名称回退到文件名 stem，不报错
        self.assertEqual(status, 200)
        self.assertEqual(conflicted["draft"]["meta"]["look_name"], "warm")

        status, deleted = self._request("DELETE", f"/api/studio/drafts/{draft_id}")
        self.assertEqual(status, 200)
        self.assertTrue(deleted["ok"])
        status, missing = self._request("GET", f"/api/studio/drafts/{draft_id}")
        self.assertEqual(status, 404)

    def test_preview_http(self):
        if not (C.builtin_cache_dir() / "iso100_preview.png").is_file():
            self.skipTest("内置预览缓存不存在")
        status, res = self._request(
            "POST", "/api/studio/import?filename=warm.cube", identity_cube(2),
            {"Content-Type": "application/octet-stream"})
        draft_id = res["draft"]["id"]
        status, out = self._request(
            "POST", f"/api/studio/drafts/{draft_id}/preview",
            json.dumps({"image": {"kind": "builtin", "id": "iso100"},
                        "pre_adjust": {"exposure": 0.3}}).encode("utf-8"),
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertTrue(out["ok"])
        url = self.base + out["urls"]["after"]
        with urllib.request.urlopen(url, timeout=15) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), "image/png")
            self.assertTrue(resp.read().startswith(b"\x89PNG"))
        status, err = self._request(
            "POST", f"/api/studio/drafts/{draft_id}/preview",
            json.dumps({"image": {"kind": "builtin", "id": "../evil"}}).encode("utf-8"),
            {"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, err = self._request("GET", "/api/studio/preview/missing/after")
        self.assertEqual(status, 404)

    def test_bad_draft_id_and_body(self):
        status, err = self._request("GET", "/api/studio/drafts/not-a-valid-id")
        self.assertEqual(status, 404)
        status, err = self._request("PATCH", "/api/studio/drafts/" + "0" * 32,
                                    b"not-json", {"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, err = self._request("DELETE", "/api/studio/drafts/" + "0" * 32)
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
