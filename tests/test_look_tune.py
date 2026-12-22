"""已有 Look 微调（专业预调节 + 烘焙模型）测试。"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import bundle as B  # noqa: E402
import render as R  # noqa: E402
import server as SRV  # noqa: E402
import store as S  # noqa: E402
from studio import config as C  # noqa: E402
from studio import fitmath as F  # noqa: E402
from studio import look_bake as LB  # noqa: E402
from studio import look_edit as LE  # noqa: E402
from studio import training as T  # noqa: E402
from studio.errors import StudioError  # noqa: E402
from studio.service import StudioService  # noqa: E402


def make_tmp_dir():
    tmp = ROOT / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=str(tmp))


def builtin_ready() -> bool:
    cache = C.builtin_cache_dir()
    return ((cache / "iso100_preview.png").is_file()
            and (cache / "iso100_raw_linear.npz").is_file())


def neutral_params(**overrides) -> dict:
    params = {
        "matrix": [1024, 0, 0, 0, 1024, 0, 0, 0, 1024],
        "gamma96": [min(1023, int(round(i * 1023 / 95))) for i in range(96)],
        "coef8": [int(v) for v in F.IDENTITY_COEF],
        "grid_enabled": False,
        "grid_1620": [],
    }
    params.update(overrides)
    return params


def base_adj(**updates) -> dict:
    adj = copy.deepcopy(C.DEFAULT_PRE_ADJUST)
    adj.update(updates)
    return adj


def moderate_adj() -> dict:
    return base_adj(
        exposure=0.2, contrast=18, highlights=-15, shadows=15, fade=5,
        temperature=10, tint=-4, vibrance=12, saturation=8, hue=4, strength=100,
        orange_h=-10, orange_s=15, orange_l=5, blue_h=8, blue_s=-10, blue_l=-4,
        split_shadow_hue=210, split_shadow_sat=14,
        split_highlight_hue=40, split_highlight_sat=10, split_balance=4,
        curves={
            "rgb": [[0, 0], [0.25, 0.23], [0.75, 0.77], [1, 1]],
            "r": [[0, 0.01], [0.5, 0.51], [1, 1]],
            "g": [[0, 0], [0.5, 0.51], [1, 0.99]],
            "b": [[0, 0], [0.6, 0.59], [1, 0.97]],
        },
    )


class LookTuneTests(unittest.TestCase):
    @staticmethod
    def _recipe(look_id="base-look", name="基础 Look", revision=1, grid=False):
        import numpy as np
        params = neutral_params(
            grid_enabled=grid,
            grid_1620=F.pack_grid(np.zeros((405, 3), dtype=int)) if grid else [])
        return T.make_recipe(params, {"look_id": look_id, "look_name": name, "revision": revision})

    def test_controls_and_bake_accuracy(self):
        recipe = self._recipe(grid=True)
        base_ctrl = LE.default_controls(recipe)
        self.assertEqual(base_ctrl["schema"], LE.CONTROLS_SCHEMA)
        self.assertEqual(set(base_ctrl["adj"]["curves"].keys()), {"rgb", "r", "g", "b"})
        # 未调节 → 原配方零误差
        meta = {"look_id": "tuned-look", "look_name": "微调 Look", "revision": 2}
        ident = LE.bake_result(recipe, base_ctrl, meta)
        self.assertTrue(ident["bake"]["identity"])
        self.assertEqual(ident["recipe"]["id"], meta["look_id"])
        self.assertEqual(ident["recipe"]["name"], meta["look_name"])
        self.assertEqual(ident["recipe"]["revision"], 2)
        self.assertEqual(LE.recipe_sha256({**ident["recipe"], "id": recipe["id"],
                                           "name": recipe["name"],
                                           "revision": recipe["revision"]}),
                         LE.recipe_sha256(recipe))
        # 完整专业预调：影调/色彩/HSL/分离色调/分通道曲线 → 烘焙到网格
        ctrl = LE.normalize_controls({"adj": moderate_adj()}, recipe)
        out = LE.bake_result(recipe, ctrl, meta)
        self.assertFalse(out["bake"]["identity"])
        self.assertEqual(out["recipe"]["schema"], "zve10-look/2")
        self.assertTrue(out["recipe"]["grid_enabled"])
        # 保留源 Look 的结构与默认混合参数；允许在合法范围内小幅微调 matrix/gamma/coef
        self.assertEqual(out["recipe"]["defaults"], recipe["defaults"])
        self.assertEqual(out["recipe"]["coef24"][8:], recipe["coef24"][8:])
        self.assertLessEqual(
            max(abs(a - b) for a, b in zip(out["recipe"]["matrix"], recipe["matrix"])), 256)
        self.assertLessEqual(
            max(abs(a - b) for a, b in zip(out["recipe"]["gamma96"], recipe["gamma96"])), 128)
        self.assertLessEqual(
            max(abs(a - b) for a, b in zip(out["recipe"]["coef24"][:8], recipe["coef24"][:8])), 64)
        metrics = out["bake"]["metrics"]
        self.assertIn(out["bake"]["quality"]["level"], ("ok", "warn"))
        self.assertLess(metrics["de00_mean"], 2.5)
        self.assertLess(metrics["de00_p95"], 6.0)
        self.assertGreater(metrics["de00_mean"], 0.0)
        # 缓存命中
        cached = LE.bake_result(recipe, ctrl, meta)
        self.assertTrue(cached["bake"].get("cache_hit"))
        self.assertEqual(out["recipe"]["matrix"], cached["recipe"]["matrix"])
        # 交互快速预览跳过联合细化，且与最终高精度缓存分离
        fast = LE.bake_result(recipe, ctrl, meta, refine=False)
        self.assertTrue(fast["bake"]["fast"])
        self.assertFalse(fast["bake"].get("refined"))
        # 强分离色调超过 405 网格表达能力 → error 质量项
        strong = LE.normalize_controls({"adj": base_adj(
            split_shadow_sat=60, split_highlight_sat=60)}, recipe)
        out_strong = LE.bake_result(recipe, strong, meta)
        self.assertEqual(out_strong["bake"]["quality"]["level"], "error")
        self.assertTrue(any(w["key"] == "bake_accuracy"
                            for w in out_strong["bake"]["quality"]["warnings"]))
        # 强曝光触发显示域候选评估
        strong_exp = LE.normalize_controls({"adj": base_adj(exposure=1.2)}, recipe)
        self.assertTrue(LB._needs_display_candidate(strong_exp["adj"]))
        self.assertFalse(LB._needs_display_candidate(base_ctrl["adj"]))

    def test_controls_validation_and_legacy_migration(self):
        recipe = self._recipe()
        with self.assertRaises(ValueError):
            LE.normalize_controls("bad", recipe)
        with self.assertRaises(ValueError):
            LE.normalize_controls({"unknown": 1}, recipe)
        with self.assertRaises(ValueError):
            LE.normalize_controls({"adj": {"exposure": "abc"}}, recipe)
        # 夹取与曲线规范化
        norm = LE.normalize_controls({"adj": {
            "exposure": 99, "contrast": -999, "hue": 999, "strength": 500,
            "curves": {"rgb": [[0, 0], [1, 1]]},
        }}, recipe)
        self.assertEqual(norm["adj"]["exposure"], 3.0)
        self.assertEqual(norm["adj"]["contrast"], -100.0)
        self.assertEqual(norm["adj"]["hue"], 60.0)
        self.assertEqual(norm["adj"]["strength"], 100.0)
        self.assertEqual(set(norm["adj"]["curves"].keys()), {"rgb", "r", "g", "b"})
        # 旧 /2 grade 草稿迁移
        old2 = LE.normalize_controls({
            "schema": "studio-look-tune/2",
            "grade": {"exposure": 0.3, "contrast": 20, "blacks": -30,
                      "curves": {"rgb": [[0, 0], [0.5, 0.6], [1, 1]]}},
            "defaults": {"strength10": 9},
            "matrix_override": None, "coef8_override": None,
        }, recipe)
        self.assertEqual(old2["schema"], LE.CONTROLS_SCHEMA)
        self.assertEqual(old2["adj"]["exposure"], 0.3)
        self.assertEqual(old2["adj"]["contrast"], 20.0)
        self.assertEqual(old2["adj"]["blacks"], -30.0)
        self.assertEqual(old2["adj"]["curves"]["rgb"], [[0, 0], [0.5, 0.6], [1, 1]])
        # 旧 /1 common/tone 草稿迁移
        old1 = LE.normalize_controls({
            "schema": "studio-look-tune/1",
            "common": {"exposure": 0.5, "temperature": 10, "tint": 0, "vibrance": 25},
            "tone": {"contrast": 20, "gamma": 1.0, "black": 30, "highlight": 15},
            "defaults": {"contrast": 1, "highlights": 0, "shadows": 0,
                         "saturation": 0, "fade": 0, "strength10": 8},
            "matrix_override": None, "coef8_override": None,
        }, recipe)
        self.assertEqual(old1["adj"]["exposure"], 0.5)
        self.assertEqual(old1["adj"]["vibrance"], 25.0)
        self.assertEqual(old1["adj"]["contrast"], 20.0)
        self.assertEqual(old1["adj"]["blacks"], -50.0)
        self.assertEqual(old1["adj"]["highlights"], -25.0)

    def test_service_look_tune_flow_upload_export_approve(self):
        tmp = make_tmp_dir()
        try:
            store = S.Store(Path(tmp.name) / "store.db")
            svc = StudioService(Path(tmp.name) / "drafts", store=store)
            src_recipe = self._recipe(look_id="src-look", name="源 Look", revision=3, grid=True)
            store.import_pack(B.build_bundle([src_recipe], version=2), "src.bin", source="import")
            look_db_id = store.list_looks()[0]["id"]
            draft = svc.import_look_from_library(look_db_id)["draft"]
            did = draft["id"]
            self.assertEqual(draft["source"]["format"], "look")
            self.assertEqual(draft["status"], "preview")
            self.assertEqual(draft["meta"]["revision"], 1)
            self.assertNotEqual(draft["meta"]["look_id"], "src-look")
            self.assertTrue(draft["meta"]["look_id"].endswith("-tune"))
            self.assertTrue(draft["meta"]["look_name"].endswith("微调"))
            self.assertEqual(draft["look"]["origin"]["kind"], "library")
            self.assertTrue(draft["report"]["valid"])
            # 默认控件 identity
            self.assertTrue(draft["look"]["controls"]["adj"]["curves"])
            # 修改专业预调并保存
            adj = moderate_adj()
            saved = svc.update_draft(did, {"look_controls": {"adj": adj}})
            ctrl = saved["look"]["controls"]
            self.assertEqual(ctrl["adj"]["exposure"], 0.2)
            self.assertEqual(ctrl["adj"]["curves"]["rgb"][1][1], 0.23)
            eff = LE.effective_recipe(src_recipe, ctrl, saved["meta"])
            # 预览（需内置 RAW 缓存）
            if builtin_ready():
                pv = svc.render_look_preview(did, {
                    "controls": ctrl,
                    "image": {"kind": "builtin", "id": "iso100"},
                })
                self.assertEqual(pv["format"], "look")
                self.assertIn("bake", pv)
                self.assertFalse(pv["bake"]["identity"])
                self.assertLess(pv["bake"]["metrics"]["de00_mean"], 2.5)
                for kind in ("before", "after", "diff"):
                    png = svc.preview_png(pv["preview_id"], kind)
                    self.assertTrue(png.startswith(b"\x89PNG"))
            # 导出 v2 / v1 与烘焙结果一致
            info2 = B.parse_bundle(svc.export_bundle(did, "v2")["data"])
            self.assertEqual(info2["version"], 2)
            self.assertEqual(info2["entries"][0]["recipe"]["matrix"], eff["matrix"])
            self.assertEqual(info2["entries"][0]["recipe"]["gamma96"], eff["gamma96"])
            self.assertEqual(info2["entries"][0]["recipe"]["grid_1620"], eff["grid_1620"])
            info1 = B.parse_bundle(svc.export_bundle(did, "v1")["data"])
            self.assertEqual(info1["version"], 1)
            self.assertEqual(info1["entries"][0]["gamma96"], eff["gamma96"])
            # 入库为新 Look（meta mode=tune + bake 指标）
            ap = svc.approve_draft(did, {"pack_name": "tuned_pack"})
            meta_info = ap["pack"]["meta"]
            self.assertEqual(meta_info["mode"], "tune")
            self.assertEqual(meta_info["mode_label"], "Look 微调")
            self.assertEqual(meta_info["recipe"]["matrix"], eff["matrix"])
            self.assertIn("bake", meta_info)
            self.assertEqual(ap["draft"]["status"], "approved")
            self.assertEqual(ap["draft"]["result"]["pack_name"], "tuned_pack")
            # 复制已入库微调草稿保留 base/controls/look，状态回到 preview
            copied = svc.copy_draft(did)["draft"]
            self.assertEqual(copied["status"], "preview")
            self.assertEqual(copied["look"]["base"], draft["look"]["base"])
            self.assertEqual(copied["look"]["controls"]["adj"]["exposure"], 0.2)
            # 上传播放：v1 包升级提示，多 Look 必须选槽位
            exp1_data = svc.export_bundle(did, "v1")["data"]
            up = svc.import_look_upload("legacy.bin", exp1_data, 1)["draft"]
            self.assertEqual(up["source"]["format"], "look")
            self.assertEqual(up["report"]["summary"]["source_version"], 1)
            self.assertTrue(any("v1" in w for w in up["report"]["warnings"]))
            second = {**src_recipe, "id": "second-look", "name": "第二个"}
            multi_bundle = B.build_bundle([src_recipe, second], version=2)
            ins = svc.inspect_look_bundle("multi.bin", multi_bundle)
            self.assertEqual(ins["count"], 2)
            self.assertEqual([e["slot"] for e in ins["entries"]], [1, 2])
            with self.assertRaises(StudioError) as ctx:
                svc.import_look_upload("multi.bin", multi_bundle)
            self.assertEqual(ctx.exception.status, 400)
            up2 = svc.import_look_upload("multi.bin", multi_bundle, 2)["draft"]
            self.assertEqual(up2["report"]["summary"]["look_id"], "second-look")
            self.assertEqual(up2["look"]["origin"]["slot"], 2)
            # 训练接口阻断
            with self.assertRaises(StudioError) as ctx2:
                svc._validate_training_request(draft, {"mode": "precise", "frames": []})
            self.assertEqual(ctx2.exception.status, 400)
            # 烘焙质量门禁：强分离色调先阻断，force 后允许并记录
            gate_draft = svc.import_look_from_library(look_db_id)["draft"]
            gid = gate_draft["id"]
            svc.update_draft(gid, {"look_controls": {"adj": base_adj(
                split_shadow_sat=60, split_highlight_sat=60)}})
            with self.assertRaises(StudioError) as ctx3:
                svc.approve_draft(gid, {"pack_name": "gate_tuned"})
            self.assertEqual(ctx3.exception.status, 409)
            self.assertEqual(ctx3.exception.code, "quality_gate")
            forced = svc.approve_draft(gid, {"pack_name": "gate_tuned", "force": True})
            self.assertTrue(forced["pack"]["meta"]["forced_approval"])
            self.assertTrue(forced["pack"]["meta"]["forced_warnings"])
        finally:
            tmp.cleanup()

    def test_look_tune_http_endpoints(self):
        if not builtin_ready():
            self.skipTest("缺少内置 RAW 预览缓存")
        tmp = make_tmp_dir()
        httpd = None
        try:
            store = S.Store(Path(tmp.name) / "store.db")
            studio = StudioService(Path(tmp.name) / "drafts", store=store)
            httpd = SRV.PlatformServer(("127.0.0.1", 0), SRV.Handler, store, studio)
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"

            def req(method, path, data=None, headers=None, raw=False):
                r = urllib.request.Request(base_url + path, data=data, method=method,
                                           headers=headers or {})
                try:
                    with urllib.request.urlopen(r, timeout=90) as resp:
                        body = resp.read()
                        if raw:
                            return resp.status, body, dict(resp.headers)
                        return resp.status, json.loads(body.decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    body = exc.read()
                    if raw:
                        return exc.code, body, dict(exc.headers)
                    return exc.code, json.loads(body.decode("utf-8"))

            recipe = self._recipe(look_id="http-look", name="HTTP Look", grid=False)
            bundle = B.build_bundle([recipe], version=2)
            store.import_pack(bundle, "http.bin", source="import")
            look_db_id = store.list_looks()[0]["id"]
            st, res = req("POST", "/api/studio/looks/from-library",
                          json.dumps({"look_id": look_db_id}).encode(),
                          {"Content-Type": "application/json"})
            self.assertEqual(st, 200, res)
            did = res["draft"]["id"]
            st, pv = req("POST", f"/api/studio/drafts/{did}/look-preview",
                         json.dumps({"controls": {"adj": moderate_adj()},
                                     "image": {"kind": "builtin", "id": "iso100"}}).encode(),
                         {"Content-Type": "application/json"})
            self.assertEqual(st, 200, pv)
            self.assertEqual(pv["format"], "look")
            self.assertIn("bake", pv)
            self.assertLess(pv["bake"]["metrics"]["de00_mean"], 2.5)
            st, png, _h = req("GET", pv["urls"]["after"], raw=True)
            self.assertEqual(st, 200)
            self.assertTrue(png.startswith(b"\x89PNG"))
            # 参考图风格模拟：上传暖色参考图，返回可用的 pre_adjust 初调参数
            import io
            import numpy as np
            from PIL import Image
            xx = np.linspace(0.0, 1.0, 64, dtype=np.float32)[None, :]
            yy = np.linspace(0.0, 1.0, 48, dtype=np.float32)[:, None]
            ref_arr = np.zeros((48, 64, 3), dtype=np.uint8)
            ref_arr[..., 0] = np.clip(150 + 85 * xx, 0, 255).astype(np.uint8)
            ref_arr[..., 1] = np.clip(120 + 70 * yy, 0, 255).astype(np.uint8)
            ref_arr[..., 2] = np.clip(70 + 45 * xx, 0, 255).astype(np.uint8)
            buf = io.BytesIO()
            Image.fromarray(ref_arr, mode="RGB").save(buf, format="PNG")
            st, sim = req(
                "POST",
                f"/api/studio/style/simulate?draft_id={did}&filename=warm.png",
                buf.getvalue(), {"Content-Type": "application/octet-stream"})
            self.assertEqual(st, 200, sim)
            self.assertIn("adj", sim)
            self.assertIsInstance(sim.get("match_error"), (int, float))
            norm_sim = LE.normalize_controls({"adj": sim["adj"]}, recipe)
            self.assertEqual(norm_sim["adj"]["strength"], 100.0)
            # 外部 AI 返回文本解析：围栏 JSON + 未知字段 + 非法字符串
            ai_text = (
                "```json\n"
                '{"exposure":0.4,"contrast":20,"temperature":350,"note":"bad","bogus":1,'
                '"curves":{"rgb":[[0,0],[0.5,0.55],[1,1]]}}\n'
                "```"
            )
            st, parsed = req("POST", "/api/studio/style/parse",
                json.dumps({"draft_id": did, "text": ai_text}).encode("utf-8"),
                {"Content-Type": "application/json"})
            self.assertEqual(st, 200, parsed)
            self.assertAlmostEqual(parsed["adj"]["exposure"], 0.4, places=4)
            self.assertEqual(parsed["adj"]["contrast"], 20)
            self.assertEqual(parsed["adj"]["temperature"], 100)  # 越界被规范化为上限
            self.assertIn("bogus", parsed["ignored"])
            self.assertIn("note", parsed["ignored"])
            st_bad, bad = req("POST", "/api/studio/style/parse",
                json.dumps({"draft_id": did, "text": "not a json"}).encode("utf-8"),
                {"Content-Type": "application/json"})
            self.assertEqual(st_bad, 400, bad)
            st, patched = req("PATCH", f"/api/studio/drafts/{did}",
                              json.dumps({"look_controls": {"adj": moderate_adj()}}).encode(),
                              {"Content-Type": "application/json"})
            self.assertEqual(st, 200, patched)
            st, v1, _h = req("GET", f"/api/studio/drafts/{did}/export?format=v1", raw=True)
            self.assertEqual(st, 200)
            self.assertEqual(B.parse_bundle(v1)["version"], 1)
            st, approved = req("POST", f"/api/studio/drafts/{did}/approve",
                               json.dumps({"pack_name": "http_tuned"}).encode(),
                               {"Content-Type": "application/json"})
            self.assertEqual(st, 200, approved)
            self.assertEqual(approved["pack"]["meta"]["mode_label"], "Look 微调")
            # 上传解析 + 导入
            st, ins = req("POST", "/api/studio/looks/inspect?filename=http.bin", bundle,
                          {"Content-Type": "application/octet-stream"})
            self.assertEqual(st, 200, ins)
            self.assertEqual(ins["count"], 1)
            st, upload = req("POST", "/api/studio/looks/import?filename=http.bin&slot=1", bundle,
                             {"Content-Type": "application/octet-stream"})
            self.assertEqual(st, 200, upload)
            self.assertEqual(upload["draft"]["source"]["format"], "look")
        finally:
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()
            tmp.cleanup()
