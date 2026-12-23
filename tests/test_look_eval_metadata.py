"""规范化元信息 / 溯源标签 / AI 评价链路测试。

运行：python -m unittest tests.test_look_eval_metadata -v
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import bundle as B  # noqa: E402
import look_schema as L  # noqa: E402
import server as SRV  # noqa: E402
import store as S  # noqa: E402
from studio import config as C  # noqa: E402
from studio import fitmath as F  # noqa: E402
from studio import look_eval as EV  # noqa: E402
from studio import look_edit as LE  # noqa: E402
from studio import taxonomy as TAX  # noqa: E402
from studio.service import StudioService  # noqa: E402


def make_tmp_dir():
    tmp = ROOT / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=str(tmp))


def neutral_recipe(look_id="warm", name="暖色测试") -> dict:
    return {
        "schema": L.SCHEMA_V2,
        "id": look_id,
        "name": name,
        "revision": 1,
        "matrix": [1024, 0, 0, 0, 1024, 0, 0, 0, 1024],
        "coef24": [int(v) for v in F.IDENTITY_COEF] + [0] * 16,
        "gamma96": [min(1023, int(round(i * 1023 / 95))) for i in range(96)],
        "grid_enabled": False,
        "grid_1620": [],
        "defaults": {"contrast": 0, "highlights": 0, "shadows": 0,
                     "saturation": 0, "fade": 0, "strength10": 10},
    }


def neutral_params() -> dict:
    return {
        "matrix": [1024, 0, 0, 0, 1024, 0, 0, 0, 1024],
        "gamma96": [min(1023, int(round(i * 1023 / 95))) for i in range(96)],
        "coef8": [int(v) for v in F.IDENTITY_COEF],
        "grid_enabled": False,
        "grid_1620": [],
    }


def warm_cube(size: int = 2) -> bytes:
    lines = ["TITLE \"warm test\"", f"LUT_3D_SIZE {size}",
             "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0"]
    for bi in range(size):
        for gi in range(size):
            for ri in range(size):
                lines.append(f"{ri / (size - 1):.6f} {gi / (size - 1):.6f} "
                             f"{bi / (size - 1):.6f}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def fake_eval_response(verdict="pass", score=4.4) -> dict:
    return {
        "verdict": verdict,
        "overall_score": score,
        "dimensions": {
            "identity_fidelity": {"score": 4.5, "confidence": 0.9, "reason": "符合"},
            "skin_tone": {"score": 4.0, "confidence": 0.8, "reason": "自然"},
            "highlight_rolloff": {"score": 4.2, "confidence": 0.8, "reason": "柔和"},
            "shadow_detail": {"score": 4.1, "confidence": 0.8, "reason": "有层次"},
            "hue_saturation": {"score": 4.3, "confidence": 0.8, "reason": "协调"},
            "neutral_consistency": {"score": 4.4, "confidence": 0.8, "reason": "稳定"},
            "artifacts": {"score": 4.8, "confidence": 0.9, "reason": "无伪影"},
        },
        "expected_traits": [{"trait": "high_contrast", "match": 4, "observed": "ok"}],
        "flags": [],
        "summary": "整体符合预期",
    }


class TaxonomyTests(unittest.TestCase):
    def test_aliases_and_brand_guards(self):
        terms = TAX.terms_with_seed()
        cases = [
            ({"look_id": "fuji-nc", "look_name": "Classic Negative"},
             "fujifilm.classic_negative"),
            ({"family": "富士NC", "look_id": "x"}, "fujifilm.classic_negative"),
            ({"look_id": "zv1m2-st", "look_name": "ST"}, "sony.st"),
            ({"look_id": "hncs_x2d_100c", "look_name": "Hasselblad HNCS X2D 100C"},
             "hasselblad.hncs.x2d_100c"),
            ({"family": "hasselblad.hncs", "variant": "x2d_ii"},
             "hasselblad.hncs.x2d_ii"),
            ({"look_id": "gr4-cinema-green-t0", "look_name": "GR4 CinemaGreen Tone0"},
             "other.unclassified"),
        ]
        for raw, expect in cases:
            norm = TAX.normalize_record(
                raw, {"id": raw.get("look_id", ""), "name": raw.get("look_name", "")},
                terms=terms)
            self.assertEqual(norm["canonical_key"], expect, raw)
        norm = TAX.normalize_record({"family": "富士NC", "tags": ["高反差", "富士NC"]},
                                    {}, terms=terms)
        self.assertIn("trait.high_contrast", norm["tags"])
        self.assertIn("fujifilm.classic_negative", norm["tags"])


class StoreMetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp_dir()
        self.db = Path(self.tmp.name) / "meta.db"
        self.store = S.Store(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def _bundle(self, look_id="warm", name="测试"):
        rec = neutral_recipe(look_id, name)
        return rec, B.build_bundle([rec], version=2)

    def test_import_metadata_eval_and_filters(self):
        rec, data = self._bundle("fuji-nc", "Classic Negative")
        meta = {
            "look_id": "fuji-nc",
            "display_name": "Classic Negative",
            "family": "富士NC",
            "tags": ["高反差", "富士NC", "人像"],
            "source_form": "cube",
            "source_filename": "Classic_Negative.cube",
            "source_sha256": "abc123",
            "source_url": "https://example.test/lut",
            "license": "MIT",
            "tags_note": "ignored",
            "evaluation": {
                **fake_eval_response(),
                "subject_sha256": LE.recipe_sha256(rec),
                "model": "test-vision",
                "prompt_version": "look-eval-prompt/1",
                "rubric_version": "look-eval/1",
                "eval_set_version": "eval_set_v1",
                "eval_dir": str(Path(self.tmp.name) / "eval"),
                "created_at": "2026-12-23 12:00:00",
            },
        }
        res = self.store.import_pack(data, "a7c_fuji-nc.bin", source="batch", meta=meta)
        self.assertFalse(res["duplicate"])
        pack_id = res["pack"]["id"]
        pack = self.store.get_pack(pack_id)
        look = pack["looks"][0]
        self.assertEqual(look["canonical_key"], "fujifilm.classic_negative")
        self.assertEqual(look["family"], "fujifilm.classic_negative")
        self.assertEqual(look["eval_status"], "pass")
        self.assertAlmostEqual(look["eval_score"], 4.4)
        tag_terms = {t["term"] for t in look["tags"]}
        self.assertIn("fujifilm.classic_negative", tag_terms)
        self.assertIn("trait.high_contrast", tag_terms)
        prov = self.store.get_look_metadata(look["id"])["provenance"]
        self.assertEqual(prov["canonical_key"], "fujifilm.classic_negative")
        self.assertEqual(prov["source_url"], "https://example.test/lut")
        self.assertEqual(prov["license"], "MIT")
        self.assertEqual(prov["source_form"], "cube")
        # 过滤：品牌中文别名 / 族英文别名 / 标签别名 / 评价状态
        self.assertEqual(len(self.store.list_looks(family="Classic Negative")), 1)
        self.assertEqual(len(self.store.list_looks(brand="富士")), 1)
        self.assertEqual(len(self.store.list_looks(tag="高反差")), 1)
        self.assertEqual(len(self.store.list_looks(eval_status="pass")), 1)
        self.assertEqual(len(self.store.list_looks(eval_status="missing")), 0)
        # 评价记录
        evals = self.store.list_evaluations(look["id"])
        self.assertEqual(len(evals), 1)
        self.assertEqual(evals[0]["verdict"], "pass")
        self.assertEqual(evals[0]["dimensions"]["skin_tone"]["score"], 4.0)

    def test_pending_eval_links_on_import_and_manual_metadata_update(self):
        rec, data = self._bundle("look2", "另一个")
        sha = LE.recipe_sha256(rec)
        ev = {**fake_eval_response("warn", 3.1), "subject_sha256": sha,
              "model": "m1", "prompt_version": "p1", "rubric_version": "r1",
              "eval_set_version": "eval_set_v1"}
        self.store.add_evaluation(ev)
        res = self.store.import_pack(data, "look2.bin", source="import",
                                     meta={"look_id": "look2", "display_name": "另一个"})
        look = self.store.get_pack(res["pack"]["id"])["looks"][0]
        self.assertEqual(look["eval_status"], "warn")
        self.assertAlmostEqual(look["eval_score"], 3.1)
        # 手动改溯源/标签
        upd = self.store.set_look_metadata(look["id"], {
            "canonical_key": "fujifilm.classic_negative",
            "variant": "v2",
            "tags": ["经典负片", "街拍"],
            "source_author": "tester",
        })
        self.assertEqual(upd["provenance"]["canonical_key"],
                         "fujifilm.classic_negative.v2")
        self.assertEqual(upd["provenance"]["source_author"], "tester")
        self.assertIn("use.street", {t["term"] for t in upd["tags"]})

    def test_backfill_legacy_pack(self):
        rec, data = self._bundle("fuji-cc", "ClassicChrome")
        # 不带 meta 导入后再清空溯源，模拟迁移前的旧库数据
        res = self.store.import_pack(data, "old.bin", source="import")
        with self.store._conn() as conn:
            conn.execute("DELETE FROM look_tags")
            conn.execute("DELETE FROM look_provenance")
        look = self.store.get_pack(res["pack"]["id"])["looks"][0]
        self.assertEqual(look["family"], "")
        stats = self.store.backfill_metadata(overwrite=True)
        self.assertGreaterEqual(stats["packs"], 1)
        look = self.store.get_pack(res["pack"]["id"])["looks"][0]
        self.assertEqual(look["canonical_key"], "fujifilm.classic_chrome")


class LookEvalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp_dir()
        cache = C.builtin_cache_dir()
        self.ready = ((cache / "iso100_preview.png").is_file()
                      and (cache / "iso100_raw_linear.npz").is_file())

    def tearDown(self):
        self.tmp.cleanup()

    def test_normalize_result(self):
        cfg = {"model": "m", "prompt_version": "p", "rubric_version": "r",
               "eval_set_version": "v"}
        norm = EV.normalize_eval_result(fake_eval_response("pass", 4.4), cfg=cfg,
                                        subject_sha="deadbeef")
        self.assertEqual(norm["verdict"], "pass")
        self.assertEqual(norm["overall_score"], 4.4)
        self.assertEqual(set(norm["dimensions"]), set(EV.DIMENSION_KEYS))
        self.assertEqual(norm["quality_score"], 4.3)
        self.assertEqual(norm["style_score"], 4.5)
        # 越界夹取 + 双轴汇总：画质 1 分即使风格 5 分也必须 fail
        norm2 = EV.normalize_eval_result({
            "dimensions": {"identity_fidelity": {"score": 9},
                           "skin_tone": {"score": 1}},
        }, cfg=cfg, subject_sha="x")
        self.assertEqual(norm2["dimensions"]["identity_fidelity"]["score"], 5.0)
        self.assertEqual(norm2["quality_score"], 1.0)
        self.assertEqual(norm2["style_score"], 5.0)
        self.assertEqual(norm2["overall_score"], 3.0)
        self.assertEqual(norm2["verdict"], "fail")
        # 画面干净但滤镜效果缺失/过弱：模型给 pass 也必须被规则降级
        norm3 = EV.normalize_eval_result({
            "verdict": "pass",
            "quality_score": 4.5,
            "style_score": 4.2,
            "dimensions": {
                "identity_fidelity": {"score": 4},
                "effect_strength": {"score": 4},
                "artifacts": {"score": 4.5},
            },
            "flags": ["effect_too_weak"],
        }, cfg=cfg, subject_sha="y")
        self.assertEqual(norm3["verdict"], "warn")
        norm4 = EV.normalize_eval_result({
            "verdict": "pass",
            "quality_score": 4.5,
            "style_score": 4.2,
            "dimensions": {
                "identity_fidelity": {"score": 4},
                "effect_strength": {"score": 4},
                "artifacts": {"score": 4.5},
            },
            "flags": ["filter_mismatch"],
        }, cfg=cfg, subject_sha="z")
        self.assertEqual(norm4["verdict"], "fail")

    def test_prompt_separates_quality_and_style(self):
        manifest = {
            "frames": [{"id": "iso100", "images": {"before": "a.png", "look": "b.png"}}],
        }
        normalized = {
            "canonical_key": "hasselblad.hncs",
            "brand": "hasselblad",
            "family": "hasselblad.hncs",
            "look_type": "look_type.camera_profile",
            "provenance": {"source_form": "dcp"},
        }
        system, user = EV.build_prompt(manifest, normalized)
        self.assertIn("成片质量", user)
        self.assertIn("风格还原", user)
        self.assertIn("effect_strength", user)
        self.assertIn("quality_score", user)
        self.assertIn("style_score", user)
        self.assertIn("没有 TARGET", user)
        self.assertIn("effect_missing", user)
        self.assertIn("不得判 pass", user)

    def test_render_pack_and_fake_response(self):
        if not self.ready:
            self.skipTest("缺少内置 RAW 预览缓存")
        recipe = neutral_recipe()
        rendered = EV.evaluate_recipe(
            recipe, look_id="warm", look_name="暖色测试",
            meta={"family": "富士NC", "source_form": "cube",
                  "source_filename": "Classic_Negative.cube"},
            out_root=self.tmp.name, render_only=True, frame_limit=1)
        self.assertEqual(rendered["status"], "rendered")
        self.assertEqual(rendered["canonical_key"], "fujifilm.classic_negative")
        d = Path(rendered["eval_dir"])
        self.assertTrue((d / "manifest.json").is_file())
        self.assertTrue((d / "contact_sheet.jpg").is_file())
        self.assertTrue((d / "crop_sheet.jpg").is_file())
        self.assertTrue((d / "result.json").is_file())
        manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["eval_set_version"], EV.EVAL_SET_VERSION)
        self.assertTrue(manifest["ai_images"])
        self.assertEqual(len(manifest["frames"]), 1)

        out_root = Path(self.tmp.name) / "eval2"
        record = EV.evaluate_recipe(
            recipe, look_id="warm", look_name="暖色测试",
            meta={"family": "富士NC", "source_form": "cube"},
            out_root=out_root, frame_limit=1,
            config={"model": "fake-model", "prompt_version": "look-eval-prompt/1",
                    "rubric_version": "look-eval/1", "eval_set_version": "eval_set_v1"},
            fake_response=fake_eval_response("pass", 4.4))
        self.assertEqual(record["status"], "evaluated")
        self.assertEqual(record["verdict"], "pass")
        self.assertEqual(record["subject_sha256"], TAX.subject_sha256(recipe))
        hit = EV.load_latest_eval(out_root, record["subject_sha256"])
        self.assertIsNotNone(hit)
        self.assertEqual(hit["verdict"], "pass")

    def test_call_vision_model_builds_request(self):
        if not self.ready:
            self.skipTest("缺少内置 RAW 预览缓存")
        pack = EV.render_eval_pack(
            neutral_recipe(), look_id="warm", look_name="暖色测试",
            meta={"family": "富士NC"}, out_root=self.tmp.name, frame_limit=1)
        cfg = {"base_url": "https://api.example.test/v1", "model": "vision-x",
               "api_key_env": "TEST_EVAL_KEY", "timeout_sec": 5,
               "max_retries": 0, "json_mode": True}
        captured = {}

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["headers"] = dict(req.headers)
            captured["body"] = json.loads(req.data.decode("utf-8"))
            content = json.dumps(fake_eval_response("pass", 4.2))
            payload = {"choices": [{"message": {"content": content}}]}
            return FakeResp(json.dumps(payload).encode("utf-8"))

        with mock.patch.dict("os.environ", {"TEST_EVAL_KEY": "secret"}), \
                mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            call = EV.call_vision_model(pack["out_dir"], pack["manifest"],
                                        pack["normalized"], cfg)
        self.assertTrue(captured["url"].endswith("/chat/completions"))
        self.assertEqual(captured["headers"].get("Authorization"), "Bearer secret")
        self.assertEqual(captured["body"]["model"], "vision-x")
        content = captured["body"]["messages"][1]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertTrue(any(c.get("type") == "image_url" for c in content))
        self.assertEqual(call["parsed"]["verdict"], "pass")


class StudioEvalFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp_dir()
        self.db = S.Store(Path(self.tmp.name) / "studio.db")
        self.service = StudioService(Path(self.tmp.name) / "drafts", store=self.db)
        cache = C.builtin_cache_dir()
        self.ready = ((cache / "iso100_preview.png").is_file()
                      and (cache / "iso100_raw_linear.npz").is_file())

    def tearDown(self):
        self.tmp.cleanup()

    def test_draft_evaluate_and_approve_metadata(self):
        if not self.ready:
            self.skipTest("缺少内置 RAW 预览缓存")
        imp = self.service.import_file("Classic_Negative.cube", warm_cube(2))
        draft = imp["draft"]
        draft_id = draft["id"]
        self.service.update_draft(draft_id, {"meta": {
            "look_name": "Classic Negative",
            "look_id": "fuji-nc",
            "family": "富士NC",
            "tags": ["人像"],
        }})
        folder = self.service.drafts.draft_dir(draft_id)
        (folder / "result").mkdir(parents=True, exist_ok=True)
        (folder / "result" / "result.json").write_text(json.dumps({
            "params_out": neutral_params(),
            "mode": "quick",
            "mode_label": "快速拟合",
            "quality": {"level": "ok", "warnings": [],
                        "stats": {"grid_nonzero": 0}},
            "metrics_summary": {"all": {"de00_mean": 0.5}},
            "recipe_summary": {},
            "training": {},
        }), encoding="utf-8")
        ev_out = self.tmp.name + "/eval_http"
        res = self.service.evaluate_draft(draft_id, {
            "render_only": True, "out_root": ev_out,
            "config": {"frame_limit": 1},
        })
        ev = res["evaluation"]
        self.assertEqual(ev["status"], "rendered")
        self.assertEqual(ev["canonical_key"], "fujifilm.classic_negative")
        ap = self.service.approve_draft(draft_id, {})
        pack = self.db.get_pack(ap["pack"]["id"])
        look = pack["looks"][0]
        self.assertEqual(look["canonical_key"], "fujifilm.classic_negative")
        self.assertEqual(look["family"], "fujifilm.classic_negative")
        self.assertEqual(look["eval_status"], "review_required")
        self.assertIn("fujifilm.classic_negative", {t["term"] for t in look["tags"]})
        # 审核接口可查询评价历史
        evals = self.db.list_evaluations(look["id"])
        self.assertEqual(len(evals), 1)
        self.assertTrue(evals[0]["eval_dir"])


class HttpMetadataTests(unittest.TestCase):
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

    def _json(self, path: str, method="GET", payload=None):
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_library_metadata_endpoints(self):
        rec = neutral_recipe("fuji-nc", "Classic Negative")
        data = B.build_bundle([rec], version=2)
        self.store.import_pack(data, "x.bin", source="batch", meta={
            "look_id": "fuji-nc", "display_name": "Classic Negative",
            "family": "富士NC", "tags": ["人像"],
        })
        rows = self._json("/api/library/looks?family=Classic%20Negative")["looks"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["canonical_key"], "fujifilm.classic_negative")
        terms = self._json("/api/library/taxonomy?facet=brand")["terms"]
        self.assertIn("fujifilm", {t["term"] for t in terms})
        look_id = rows[0]["id"]
        detail = self._json(f"/api/library/looks/{look_id}")["look"]
        self.assertEqual(detail["family"], "fujifilm.classic_negative")
        self.assertEqual(detail["eval_status"], "missing")
        patched = self._json(f"/api/library/looks/{look_id}", method="PATCH",
                             payload={"tags": ["经典负片", "街拍"],
                                      "source_author": "tester"})
        self.assertIn("use.street",
                      {t["term"] for t in patched["look"]["tags"]})
        self.assertEqual(patched["look"]["provenance"]["source_author"], "tester")


if __name__ == "__main__":
    unittest.main()
