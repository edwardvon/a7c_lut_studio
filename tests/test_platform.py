"""A7C LUT Studio 离线单测（包解析/入库/组包/渲染/HTTP 路由）。

不触碰相机，不写项目外路径；数据库用项目内临时目录并在结束时清理。
运行：python -m unittest tests.test_platform -v
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import bundle as B  # noqa: E402
import look_schema as L  # noqa: E402
import render as R  # noqa: E402
import server as SRV  # noqa: E402
import store as S  # noqa: E402


def sample_bundle() -> Path:
    preferred = ROOT / "samples" / "sample18.bin"
    if preferred.is_file():
        return preferred
    cands = sorted((ROOT / "samples").glob("*.bin"))
    if not cands:
        raise unittest.SkipTest("samples/ 下没有样例包")
    return cands[-1]


def make_tmp_dir():
    tmp = ROOT / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=str(tmp))


def v1_bundle() -> bytes:
    recipe = {
        "schema": L.SCHEMA,
        "id": "test-v1-look",
        "name": "测试 V1",
        "revision": 1,
        "matrix": [1024, 0, 0, 0, 1024, 0, 0, 0, 1024],
        "coef": [-20, 10, -30, 5, 80, 90, 100, 110],
        "gamma96": [min(1023, i * 11) for i in range(96)],
        "grid_enabled": False,
        "grid_1620": [],
        "defaults": {"contrast": 0, "highlights": 0, "shadows": 0,
                     "fade": 0, "saturation": 0, "strength10": 10},
    }
    return L.pack_bundle([recipe])


def tiny_png(w=40, h=28) -> bytes:
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = (x * 255 // max(1, w - 1), y * 255 // max(1, h - 1),
                        (x * 13 + y * 29) % 256)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class BundleTests(unittest.TestCase):
    def test_parse_real_v2_bundle(self):
        data = sample_bundle().read_bytes()
        info = B.parse_bundle(data)
        self.assertEqual(info["version"], 2)
        self.assertEqual(info["entry_size"], 2204)
        self.assertEqual(info["count"], 18)
        self.assertEqual(info["digest"], f"{L.bundle_digest(data):08x}")
        self.assertEqual(len(info["entries"]), 18)
        codes = {e["id"]: e["code"] for e in info["entries"]}
        if "fuji-nc" in codes:
            self.assertEqual(codes["fuji-nc"], "NC")
        for ent in info["entries"]:
            self.assertEqual(len(ent["entry"]), 2204)
            self.assertEqual(len(ent["model_coef8"]), 8)

    def test_bad_bundle_rejected(self):
        data = bytearray(sample_bundle().read_bytes())
        data[0] = ord("X")
        with self.assertRaises(B.BundleError):
            B.parse_bundle(bytes(data))
        with self.assertRaises(B.BundleError):
            B.parse_bundle(b"ZVLOOK01" + b"\x00" * 10)

    def test_short_code_rules(self):
        self.assertEqual(B.make_look_code("fuji-nc"), "NC")
        self.assertEqual(B.make_look_code("FUJI-VELVIA"), "VLV")
        self.assertEqual(B.make_look_code("custom-abc"), "CUST")
        self.assertEqual(B.make_look_code("x"), "LUT")

    def test_v1_upgrade_to_v2(self):
        data = v1_bundle()
        info = B.parse_bundle(data)
        self.assertEqual(info["version"], 1)
        ent = info["entries"][0]
        self.assertEqual(ent["code"], "TEST")
        v2 = B.build_bundle([ent["recipe"]])
        info2 = B.parse_bundle(v2)
        self.assertEqual(info2["version"], 2)
        self.assertEqual(info2["entry_size"], 2204)
        self.assertEqual(info2["entries"][0]["model_coef8"], ent["model_coef8"])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp_dir()
        self.store = S.Store(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_detail_delete(self):
        raw = sample_bundle().read_bytes()
        res = self.store.import_pack(raw, "sample18.bin")
        self.assertFalse(res["duplicate"])
        pack_id = res["pack"]["id"]
        self.assertEqual(res["pack"]["look_count"], 18)
        again = self.store.import_pack(raw, "sample18.bin")
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["pack"]["id"], pack_id)

        pack = self.store.get_pack(pack_id)
        self.assertEqual(len(pack["looks"]), 18)
        self.assertEqual(pack["looks"][0]["slot"], 1)
        looks = self.store.list_looks("fuji")
        self.assertTrue(looks)

        got = self.store.get_look(pack["looks"][0]["id"])
        self.assertEqual(len(got["matrix"]), 9)
        self.assertEqual(len(got["gamma96"]), 96)
        self.assertEqual(len(got["grid"]), 405)
        self.assertEqual(len(got["model_coef8"]), 8)

        self.assertTrue(self.store.delete_pack(pack_id))
        self.assertEqual(self.store.list_packs(), [])
        self.assertEqual(self.store.list_looks(), [])

    def test_build_pack_from_db(self):
        raw = sample_bundle().read_bytes()
        first = self.store.import_pack(raw, "default.bin")["pack"]
        looks = self.store.get_pack(first["id"])["looks"]
        picked = [looks[0]["id"], looks[3]["id"]]
        built = self.store.build_pack("my_pack", picked)
        self.assertFalse(built["duplicate"])
        pack = built["pack"]
        self.assertEqual(pack["version"], 2)
        self.assertEqual(pack["look_count"], 2)
        self.assertEqual(pack["source"], "built")
        raw2, filename = self.store.get_pack_raw(pack["id"])
        self.assertEqual(filename, "my_pack.bin")
        info = B.parse_bundle(raw2)
        self.assertEqual(info["count"], 2)
        self.assertEqual([e["id"] for e in info["entries"]],
                         [looks[0]["look_id"], looks[3]["look_id"]])

        built2 = self.store.build_pack("my_pack2", picked)
        self.assertTrue(built2["duplicate"])
        self.assertEqual(built2["pack"]["id"], pack["id"])

    def test_build_rejects_duplicate_ids(self):
        raw = sample_bundle().read_bytes()
        first = self.store.import_pack(raw, "default.bin")["pack"]
        looks = self.store.get_pack(first["id"])["looks"]
        with self.assertRaises(S.StoreError):
            self.store.build_pack("dup_pack", [looks[0]["id"], looks[0]["id"]])

    def test_build_v1_mixed(self):
        raw = sample_bundle().read_bytes()
        first = self.store.import_pack(raw, "default.bin")["pack"]
        looks = self.store.get_pack(first["id"])["looks"]
        v1 = self.store.import_pack(v1_bundle(), "old.bin")["pack"]
        v1_look = self.store.get_pack(v1["id"])["looks"][0]
        built = self.store.build_pack("mix_pack", [looks[0]["id"], v1_look["id"]])
        raw2, _ = self.store.get_pack_raw(built["pack"]["id"])
        info = B.parse_bundle(raw2)
        self.assertEqual(info["version"], 2)
        self.assertEqual(info["count"], 2)
        self.assertEqual(info["entries"][1]["id"], "test-v1-look")

    def test_name_validation(self):
        self.assertIsNone(S.validate_pack_name("abc_1-2.bin"))
        self.assertIsNotNone(S.validate_pack_name(""))
        self.assertIsNotNone(S.validate_pack_name(".hidden"))
        self.assertIsNotNone(S.validate_pack_name("bad name"))
        self.assertIsNotNone(S.validate_pack_name("x" * 57))

    def test_edit_pack_and_look(self):
        raw = sample_bundle().read_bytes()
        first = self.store.import_pack(raw, "default.bin")["pack"]
        pack_id = first["id"]
        old_md5 = first["md5"]
        updated = self.store.update_pack(pack_id, {"name": "我的胶片风格", "filename": "我的胶片风格.bin"})
        self.assertEqual(updated["name"], "我的胶片风格")
        self.assertEqual(updated["filename"], "我的胶片风格.bin")
        with self.assertRaises(S.StoreError):
            self.store.update_pack(pack_id, {"filename": "bad name.txt"})

        looks = self.store.get_pack(pack_id)["looks"]
        target = looks[0]
        edited = self.store.update_look(target["id"], {"name": "中文 Look 01", "look_id": "zh-look-01"})
        look = edited["look"]
        self.assertEqual(look["name"], "中文 Look 01")
        self.assertEqual(look["look_id"], "zh-look-01")
        self.assertEqual(look["code"], B.make_look_code("zh-look-01"))
        self.assertEqual(look["recipe"]["name"], "中文 Look 01")
        self.assertEqual(look["recipe"]["id"], "zh-look-01")
        raw2, fn = self.store.get_pack_raw(pack_id)
        self.assertEqual(fn, "我的胶片风格.bin")
        self.assertNotEqual(edited["pack"]["md5"], old_md5)
        info = B.parse_bundle(raw2)
        self.assertEqual(info["entries"][0]["id"], "zh-look-01")
        self.assertEqual(info["entries"][0]["name"], "中文 Look 01")
        with self.assertRaises(S.StoreError):
            self.store.update_look(looks[1]["id"], {"look_id": "zh-look-01"})


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp_dir()
        self.store = S.Store(Path(self.tmp.name) / "render.db")
        self.pack = self.store.import_pack(sample_bundle().read_bytes(), "default.bin")["pack"]
        self.look_summary = self.store.get_pack(self.pack["id"])["looks"][0]
        self.look = self.store.get_look(self.look_summary["id"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_render_image_outputs_png(self):
        src = tiny_png()
        res = R.render_image(src, self.look)
        self.assertEqual((res["width"], res["height"]), (40, 28))
        before = Image.open(io.BytesIO(res["before_png"])).convert("RGB")
        rendered = Image.open(io.BytesIO(res["rendered_png"])).convert("RGB")
        diff = Image.open(io.BytesIO(res["diff_png"])).convert("RGB")
        self.assertEqual(before.size, rendered.size)
        self.assertEqual(before.tobytes(), Image.open(io.BytesIO(src)).convert("RGB").tobytes())
        self.assertEqual(diff.size, before.size)

    def test_strength_and_adjust_change_output(self):
        src = tiny_png()
        full = R.render_image(src, self.look, {"strength10": 10})["rendered_png"]
        weak = R.render_image(src, self.look, {"strength10": 1})["rendered_png"]
        self.assertNotEqual(full, weak)
        adj = R.render_image(src, self.look, {"contrast": 5, "fade": 3})["rendered_png"]
        self.assertNotEqual(full, adj)

    def test_v1_render(self):
        pack = self.store.import_pack(v1_bundle(), "old.bin")["pack"]
        look = self.store.get_look(self.store.get_pack(pack["id"])["looks"][0]["id"])
        res = R.render_image(tiny_png(), look)
        self.assertEqual((res["width"], res["height"]), (40, 28))

    def test_render_multi_looks(self):
        pack = self.store.import_pack(sample_bundle().read_bytes(), "default.bin")["pack"]
        looks = self.store.get_pack(pack["id"])["looks"]
        full1 = self.store.get_look(looks[0]["id"])
        full2 = self.store.get_look(looks[9]["id"])
        res = R.render_image_multi(tiny_png(), [full1, full2], {"strength10": 8})
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual(res["items"][0]["adjust"]["strength10"], 8)
        self.assertEqual(res["items"][1]["adjust"]["strength10"], 8)
        self.assertNotEqual(res["items"][0]["rendered_png"],
                            res["items"][1]["rendered_png"])
        self.assertEqual(res["width"], 40)

    def test_jpg_inverse_st_matches_stock_chain(self):
        # JPG 入口按 inverse-ST 反推，再走原厂 Standard 链应还原显示图
        ramp = np.linspace(0.0, 1.0, 64)[None, :, None] * np.ones((8, 1, 3))
        rgb = np.clip(np.rint(ramp * 255.0), 0, 255).astype(np.uint8)
        base = R.srgb_to_base_linear(rgb.astype(np.float64) / 255.0)
        adjust = {"contrast": 0, "highlights": 0, "shadows": 0,
                  "saturation": 0, "fade": 0, "strength10": 10}
        out = R._render_base(base, R._stock_look(), adjust, rgb.shape)
        mae = float(np.abs(out.astype(np.int16) - rgb.astype(np.int16)).mean())
        self.assertLess(mae, 2.5)


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp_dir()
        self.store = S.Store(Path(self.tmp.name) / "http.db")
        self.httpd = SRV.PlatformServer(("127.0.0.1", 0), SRV.Handler, self.store)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _get(self, path: str) -> bytes:
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            return resp.read()

    def _get_json(self, path: str) -> dict:
        return json.loads(self._get(path).decode("utf-8"))

    def test_static_and_library_flow(self):
        if not (ROOT / "static" / "index.html").is_file():
            self.skipTest("尚未构建前端 static/index.html")
        html = self._get("/").decode("utf-8")
        self.assertIn("A7C LUT Studio", html)
        # SPA 回退：/camera 返回同一入口页
        self.assertEqual(self._get("/camera"), html.encode("utf-8"))

        req = urllib.request.Request(
            self.base + "/api/library/import/default.bin",
            data=sample_bundle().read_bytes(),
            method="POST",
            headers={"Content-Type": "application/octet-stream"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            imported = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(imported["ok"])
        pack_id = imported["pack"]["id"]

        packs = self._get_json("/api/library/packs")["packs"]
        self.assertEqual(len(packs), 1)
        looks = self._get_json("/api/library/looks")["looks"]
        self.assertEqual(len(looks), 18)

        build_req = urllib.request.Request(
            self.base + "/api/library/build",
            data=json.dumps({"name": "http_test", "look_ids": [looks[0]["id"], looks[1]["id"]]}).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(build_req, timeout=10) as resp:
            built = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(built["ok"])
        self.assertEqual(built["bundle"]["count"], 2)
        self.assertEqual(built["pack"]["look_count"], 2)

        preview_req = urllib.request.Request(
            self.base + f"/api/render/preview?look={looks[0]['id']}&contrast=2&strength10=8",
            data=tiny_png(),
            method="POST",
            headers={"Content-Type": "application/octet-stream"},
        )
        with urllib.request.urlopen(preview_req, timeout=10) as resp:
            preview = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["adjust"]["contrast"], 2)
        png = self._get(preview["urls"]["rendered"])
        self.assertEqual(Image.open(io.BytesIO(png)).convert("RGB").size, (40, 28))

        dl = self._get(f"/api/library/packs/{pack_id}/download")
        self.assertEqual(dl, sample_bundle().read_bytes())

        # 跨包搜索
        found = self._get_json("/api/library/looks?q=fuji")["looks"]
        self.assertTrue(found)
        self.assertTrue(all(
            "fuji" in (x["name"] + x["look_id"] + x["code"] + x["pack_name"]).lower()
            for x in found))
        # 编辑包与 Look 信息
        def patch_json(path, payload):
            r = urllib.request.Request(
                self.base + path, data=json.dumps(payload).encode("utf-8"),
                method="PATCH", headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(r, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))

        p = patch_json(f"/api/library/packs/{pack_id}", {"name": "测试包", "filename": "测试包.bin"})
        self.assertEqual(p["pack"]["name"], "测试包")
        self.assertEqual(p["pack"]["filename"], "测试包.bin")
        lid = p["pack"]["looks"][0]["id"]
        e = patch_json(f"/api/library/looks/{lid}", {"name": "测试 Look", "look_id": "test-cn-look"})
        self.assertEqual(e["look"]["name"], "测试 Look")
        self.assertEqual(e["look"]["look_id"], "test-cn-look")
        self.assertEqual(e["look"]["code"], B.make_look_code("test-cn-look"))
        raw_after = self._get(f"/api/library/packs/{pack_id}/download")
        info = B.parse_bundle(raw_after)
        self.assertEqual(info["entries"][0]["id"], "test-cn-look")
        self.assertEqual(info["entries"][0]["name"], "测试 Look")

    def test_multi_look_preview(self):
        req = urllib.request.Request(
            self.base + "/api/library/import/default.bin",
            data=sample_bundle().read_bytes(),
            method="POST",
            headers={"Content-Type": "application/octet-stream"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            json.loads(resp.read().decode("utf-8"))
        looks = self._get_json("/api/library/looks")["looks"]
        picked = [looks[0]["id"], looks[9]["id"]]
        preview_req = urllib.request.Request(
            self.base + "/api/render/preview?looks=" + ",".join(str(v) for v in picked),
            data=tiny_png(),
            method="POST",
            headers={"Content-Type": "application/octet-stream"},
        )
        with urllib.request.urlopen(preview_req, timeout=10) as resp:
            preview = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["domain"], "jpg")
        self.assertEqual(len(preview["items"]), 2)
        self.assertEqual([it["look"]["id"] for it in preview["items"]], picked)
        for it in preview["items"]:
            png = self._get(it["urls"]["rendered"])
            self.assertEqual(Image.open(io.BytesIO(png)).convert("RGB").size, (40, 28))
            diff = self._get(it["urls"]["diff"])
            self.assertEqual(Image.open(io.BytesIO(diff)).convert("RGB").size, (40, 28))
        before = self._get(preview["urls"]["before"])
        self.assertEqual(Image.open(io.BytesIO(before)).convert("RGB").size, (40, 28))

        too_many = ",".join(str(looks[i]["id"]) for i in range(7))
        bad_req = urllib.request.Request(
            self.base + "/api/render/preview?looks=" + too_many,
            data=tiny_png(),
            method="POST",
            headers={"Content-Type": "application/octet-stream"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(bad_req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
