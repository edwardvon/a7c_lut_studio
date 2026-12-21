"""滤镜工坊 M1 单测：v1/v2 打包、快速拟合、精训、结果/验收/入库/导出与 HTTP 流程。

运行：python -m unittest tests.test_m1 -v
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import bundle as B  # noqa: E402
import look_schema as ls  # noqa: E402
import render as R  # noqa: E402
import server as SRV  # noqa: E402
import store as S  # noqa: E402
from studio import config as C  # noqa: E402
from studio import fitmath as F  # noqa: E402
from studio import preview as PV  # noqa: E402
from studio import quickfit as Q  # noqa: E402
from studio import training as T  # noqa: E402
from studio.drafts import DraftStore  # noqa: E402
from studio.errors import StudioError  # noqa: E402
from studio.service import StudioService  # noqa: E402


def make_tmp_dir():
    tmp = ROOT / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=str(tmp))


def warm_cube(size: int = 4) -> bytes:
    lines = ["TITLE \"warm test\"", f"LUT_3D_SIZE {size}"]
    for bi in range(size):
        for gi in range(size):
            for ri in range(size):
                r, g, b = ri / (size - 1), gi / (size - 1), bi / (size - 1)
                out = [
                    min(1.0, max(0.0, r * 0.92 + 0.04)),
                    min(1.0, max(0.0, g * 0.97 + 0.01 + 0.02 * r)),
                    min(1.0, max(0.0, b * 1.03 - 0.01 + 0.03 * g)),
                ]
                lines.append(f"{out[0]:.6f} {out[1]:.6f} {out[2]:.6f}")
    return ("\n".join(lines) + "\n").encode("utf-8")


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


def builtin_ready() -> bool:
    cache = C.builtin_cache_dir()
    return ((cache / "iso100_preview.png").is_file()
            and (cache / "iso100_raw_linear.npz").is_file())


def training_ready() -> bool:
    return (C.base_pack_path().is_file() and C.training_params_path().is_file()
            and builtin_ready())


class BundleVersionTests(unittest.TestCase):
    def test_v2_v1_roundtrip_and_export(self):
        meta = {"look_id": "warm-look", "look_name": "暖色测试", "revision": 3}
        recipe, v2 = T.build_single_pack(neutral_params(), meta, version=2)
        info2 = B.parse_bundle(v2)
        self.assertEqual(info2["version"], 2)
        self.assertEqual(info2["entry_size"], 2204)
        self.assertEqual(len(v2), 20 + 2204 + 4)
        _r, v1 = T.build_single_pack(neutral_params(), meta, version=1)
        info1 = B.parse_bundle(v1)
        self.assertEqual(info1["version"], 1)
        self.assertEqual(info1["entry_size"], 2156)
        self.assertEqual(len(v1), 20 + 2156 + 4)
        self.assertEqual(info1["entries"][0]["coef8"], info2["entries"][0]["model_coef8"])
        self.assertEqual(info1["entries"][0]["matrix"], info2["entries"][0]["matrix"])
        self.assertEqual(info1["entries"][0]["gamma96"], info2["entries"][0]["gamma96"])
        self.assertEqual(info1["entries"][0]["id"], "warm-look")
        self.assertEqual(info1["entries"][0]["flags"], 0)
        # 从 v2 包即时导出 v1 与直接 v1 打包逐字节一致
        exported = B.export_bundle_v1(v2)
        self.assertEqual(exported, v1)
        # 重复 ID 拒绝
        with self.assertRaises(B.BundleError):
            B.build_bundle([recipe, recipe], version=2)

    def test_v1_matches_community_packer(self):
        candidates = [
            ROOT.parent / "a7c_custom_lut" / "tmp" / "upstream-look-picker-v5.1"
            / "release" / "v0.3-sd-boot" / "a7c_pack_lut_bundle.py",
            ROOT.parent / "a7c_custom_lut" / "tmp" / "upstream-look-picker-v5.1"
            / "tools" / "a7c_pack_lut_bundle.py",
        ]
        script = next((p for p in candidates if p.is_file()), None)
        if script is None:
            self.skipTest("社区 a7c_pack_lut_bundle.py 不在本地，跳过逐字节对照")
        spec = importlib.util.spec_from_file_location("_community_packer", script)
        cm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cm)
        tmp = make_tmp_dir()
        try:
            cube = Path(tmp.name) / "warm.cube"
            cube.write_bytes(warm_cube(4))
            cr = cm.convert_cube_to_recipe(cube, look_id="warm", name="暖色")
            # 社区脚本直接写 coef（设备域）；本项目 v1 写设备域前做 R_{+1}
            model_coef = ls._rot_model(cr["coef"])
            recipe = {
                "schema": ls.SCHEMA, "id": cr["id"], "name": cr["name"],
                "revision": 1, "matrix": cr["matrix"], "coef": model_coef,
                "gamma96": cr["gamma96"], "grid_enabled": cr["grid_enabled"],
                "grid_1620": cr["grid405"],
                "defaults": {"contrast": 0, "highlights": 0, "shadows": 0,
                             "saturation": 0, "fade": 0, "strength10": 10},
            }
            ours = B.build_bundle([recipe], version=1)
            theirs = cm.pack_bundle([cr])
            self.assertEqual(ours, theirs)
            self.assertEqual(cm.inspect_bundle(ours)["count"], 1)
        finally:
            tmp.cleanup()


class StoreMetaTests(unittest.TestCase):
    def test_meta_json_migration_and_v1_convert(self):
        tmp = make_tmp_dir()
        try:
            db = Path(tmp.name) / "old.db"
            import sqlite3
            conn = sqlite3.connect(str(db))
            conn.executescript(
                "CREATE TABLE packs (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,"
                " filename TEXT NOT NULL, version INTEGER NOT NULL, entry_size INTEGER NOT NULL,"
                " look_count INTEGER NOT NULL, size INTEGER NOT NULL, md5 TEXT NOT NULL UNIQUE,"
                " digest TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'import', raw BLOB NOT NULL,"
                " created_at TEXT NOT NULL);")
            conn.commit()
            conn.close()
            store = S.Store(db)
            meta = {"schema": "studio-look/1", "mode": "quick", "look_id": "warm"}
            _r, v2 = T.build_single_pack(neutral_params(), {"look_id": "warm", "look_name": "暖", "revision": 1}, 2)
            res = store.import_pack(v2, "warm.bin", source="studio", meta=meta)
            self.assertFalse(res["duplicate"])
            packs = store.list_packs()
            self.assertEqual(packs[0]["meta"], meta)
            self.assertEqual(packs[0]["source"], "studio")
            pack = store.get_pack(packs[0]["id"])
            self.assertEqual(pack["meta"]["schema"], "studio-look/1")
            raw, _fn = store.get_pack_raw(packs[0]["id"])
            v1 = B.export_bundle_v1(raw)
            info1 = B.parse_bundle(v1)
            self.assertEqual(info1["version"], 1)
            look_db_id = store.get_pack(packs[0]["id"])["looks"][0]["id"]
            built = store.build_pack("combo_v1", [look_db_id], version=1)
            self.assertEqual(built["bundle"]["version"], 1)
        finally:
            tmp.cleanup()


class QuickFitMathTests(unittest.TestCase):
    def test_quickfit_forward_consistency(self):
        if not C.base_pack_path().is_file():
            self.skipTest("缺少本地基础风格包")
        tmp = make_tmp_dir()
        try:
            cube_path = Path(tmp.name) / "warm.cube"
            cube_path.write_bytes(warm_cube(4))
            pack = T.load_base_pack()
            qp = Q.fit_cube(cube_path, pack, "display", None)
            params = {
                "matrix": qp["matrix"], "gamma96": qp["gamma96"],
                "coef8": qp["coef8"], "grid_enabled": qp["grid_enabled"],
                "grid_1620": qp["grid_1620"],
            }
            meta = {"look_id": "warm", "look_name": "暖色", "revision": 1}
            recipe, data = T.build_single_pack(params, meta, 2)
            info = B.parse_bundle(data)
            ent = info["entries"][0]
            self.assertTrue(ent["is_v2"])
            if ent["grid_enabled"]:
                grid = F.unpack_grid(ent["grid_1620"])
                self.assertEqual(F.pack_grid(grid), ent["grid_1620"])
            # 在真实帧上核对 fitmath 与 render 前向逐像素一致，并检查拟合残差
            if builtin_ready():
                import numpy as np
                arr = np.load(str(C.builtin_cache_dir() / "iso100_raw_linear.npz"))["arr"].astype("float64")
                flat = arr.reshape(-1, 3)
                idx = np.random.default_rng(1).choice(len(flat), 1500, replace=False)
                lin = flat[idx]
                size, dmin, dmax, table = PV.load_cube_table(cube_path)
                s2 = F.stage2(lin, pack["matrix_q10"], pack["gamma96"])
                target = PV.apply_cube_chunked(s2, size, dmin, dmax, table)
                pre = F.student_prefix(lin, ent["matrix"], ent["gamma96"], ent["model_coef8"])
                if ent["grid_enabled"]:
                    post = F.apply_grid(pre, F.unpack_grid(ent["grid_1620"]), "nonlinear")
                else:
                    post = pre
                ev = F.evaluate(post, target)
                self.assertLess(ev["de00_mean"], 6.0)
                look = {
                    "matrix": ent["matrix"], "gamma96": ent["gamma96"],
                    "model_coef8": ent["model_coef8"], "grid_enabled": ent["grid_enabled"],
                    "grid": ent["grid_1620"],
                }
                rendered = R._render_base(lin, look, T.NEUTRAL_ADJUST, (len(lin), 3)).astype("float64") / 255.0
                self.assertLessEqual(float(np.abs(np.round(rendered * 255) - np.round(post * 255)).max()), 1.0)
        finally:
            tmp.cleanup()

    def test_quickfit_rejects_dcp_and_non_display(self):
        tmp = make_tmp_dir()
        try:
            svc = StudioService(Path(tmp.name) / "drafts")
            dcp = svc.import_file("x.dcp", _minimal_dcp())["draft"]
            with self.assertRaises(StudioError) as ctx:
                svc.start_training(dcp["id"], {"mode": "quick"})
            self.assertEqual(ctx.exception.status, 400)
            cube = svc.import_file("warm.cube", warm_cube(2))["draft"]
            svc.update_draft(cube["id"], {"input_domain": "linear"})
            with self.assertRaises(StudioError) as ctx2:
                svc.start_training(cube["id"], {"mode": "quick"})
            self.assertEqual(ctx2.exception.status, 400)
            with self.assertRaises(StudioError) as ctx3:
                svc.start_training(cube["id"], {"mode": "precise", "frames": ["builtin:iso100.arw"]})
            self.assertEqual(ctx3.exception.status, 400)
        finally:
            tmp.cleanup()


def _minimal_dcp() -> bytes:
    import struct as st

    def rational_payload(values):
        return b"".join(st.pack("<ii", int(round(v * 1024)), 1024) for v in values)

    tags = [
        (50708, 2, b"TestCam\0"),
        (50936, 2, b"Test Profile\0"),
        (50721, 10, rational_payload([1, 0, 0, 0, 1, 0, 0, 0, 1])),
        (50940, 11, st.pack("<4f", 0.0, 0.0, 1.0, 1.0)),
    ]
    entries = []
    extra = b""
    base = 8 + 2 + len(tags) * 12 + 4
    units = {2: 1, 3: 2, 4: 4, 10: 8, 11: 4}
    for tag, kind, payload in sorted(tags):
        unit = units[kind]
        count = len(payload) // unit
        if len(payload) <= 4:
            entries.append(st.pack("<HHI", tag, kind, count) + payload.ljust(4, b"\0"))
        else:
            off = base + len(extra)
            entries.append(st.pack("<HHII", tag, kind, count, off))
            extra += payload
            if len(extra) % 2:
                extra += b"\0"
    header = b"II" + st.pack("<HI", 42, 8)
    body = st.pack("<H", len(tags)) + b"".join(entries) + st.pack("<I", 0)
    return header + body + extra


class TrainingEngineTests(unittest.TestCase):
    def test_precise_training_and_replay(self):
        if not training_ready():
            self.skipTest("缺少本地训练参数/基础风格包/内置预览缓存")
        tmp = make_tmp_dir()
        try:
            root = Path(tmp.name) / "drafts"
            svc = StudioService(root)
            draft = svc.import_file("warm.cube", warm_cube(4))["draft"]
            did = draft["id"]
            folder = root / did
            frames = [f["id"] for f in C.list_training_frames()
                      if f["source"] == "builtin"][:3]
            req = {"mode": "precise", "frames": frames}
            (folder / "train_request.json").write_text(json.dumps(req), encoding="utf-8")
            out = T.run_training(root, did, lambda *a, **k: None)
            self.assertEqual(out["mode"], "precise")
            for split in ("train", "dev", "test"):
                self.assertIn(split, out["metrics"])
            self.assertLess(out["metrics"]["all"]["post"]["de00_mean"],
                            out["metrics"]["all"]["pre"]["de00_mean"])
            self.assertTrue(out["replay"]["passed"], out["replay"])
            self.assertTrue(all(out["replay"]["equal"].values()))
            self.assertEqual(out["replay"]["entry_size"], 2204)
            # v17 精修流程：matrix + gamma + coef8 联合 polish 已执行并记录
            fit = out["recipe_summary"]["fit"]
            self.assertEqual(fit.get("profile"), "v17")
            polish = fit["v17"]["polish"]
            self.assertEqual(len(polish), 1)
            self.assertIn("nfev", polish[0])
            # 合成 warm cube 接近基座，polish 允许小幅波动；验证基座确实参与精修
            self.assertLess(polish[0]["de00_after"], polish[0]["de00_before"] + 0.1)
            self.assertGreater(polish[0]["matrix_delta"] + polish[0]["gamma_max_abs"], 0)
            # 同域曲线：相机线性中性轴 96 点，目标与拟合模型都存在且彼此接近
            import numpy as np
            tc = np.asarray(out["recipe_summary"]["target_curve"], dtype=float)
            mc = np.asarray(out["recipe_summary"]["model_curve"], dtype=float)
            self.assertEqual(len(tc), 96)
            self.assertEqual(len(mc), 96)
            self.assertLess(float(tc[0]), 0.05)
            self.assertGreater(float(tc[-1]), 0.9)
            self.assertLess(float(np.abs(tc - mc).mean()), 0.06)
            params_out = out["params_out"]
            _r, v1 = T.build_single_pack(params_out, draft["meta"], 1)
            self.assertEqual(B.parse_bundle(v1)["version"], 1)
            d2 = DraftStore(root).get(did)
            self.assertEqual(d2["status"], "awaiting")
            self.assertTrue(d2["result"]["replay_passed"])
        finally:
            tmp.cleanup()


class TrainingAdvancedTests(unittest.TestCase):
    def test_precise_advanced_override_plumbing(self):
        if not training_ready():
            self.skipTest("缺少本地训练参数/基础风格包/内置预览缓存")
        tmp = make_tmp_dir()
        try:
            root = Path(tmp.name) / "drafts"
            svc = StudioService(root)
            draft = svc.import_file("warm.cube", warm_cube(4))["draft"]
            did = draft["id"]
            folder = root / did
            frames = [f["id"] for f in C.list_training_frames()
                      if f["source"] == "builtin"][:3]
            req = {"mode": "precise", "frames": frames,
                   "advanced": {"polish_rounds": 0, "fit_gamma": False, "fit_matrix": True}}
            (folder / "train_request.json").write_text(json.dumps(req), encoding="utf-8")
            out = T.run_training(root, did, lambda *a, **k: None)
            fit = out["recipe_summary"]["fit"]
            self.assertEqual(fit.get("profile"), "v17")
            self.assertEqual(fit["v17"]["polish"], [])
            self.assertFalse(fit["v17"].get("fit_gamma", True))
            self.assertTrue(fit["v17"].get("fit_matrix", True))
            self.assertEqual(out["training"]["params_overrides"],
                             {"polish_rounds": 0, "fit_gamma": False, "fit_matrix": True})
            self.assertTrue(out["replay"]["passed"])
            self.assertIn("quality", out)
        finally:
            tmp.cleanup()


class DcpV17TargetTests(unittest.TestCase):
    def test_target_pipeline_and_preview_use_v17_edit_target(self):
        import numpy as np
        from studio.dcp_render import DcpProfile, PROPHOTO_TO_SRGB
        tmp = make_tmp_dir()
        try:
            raw_dcp = _minimal_dcp()
            folder = Path(tmp.name) / "draft"
            folder.mkdir()
            (folder / "source.dcp").write_bytes(raw_dcp)
            draft = {
                "source": {"format": "dcp", "filename": "x.dcp", "stored_name": "source.dcp"},
                "input_domain": "display",
                "pre_adjust": {},
            }
            pipeline = T.TargetPipeline(draft, folder)
            rng = np.random.default_rng(7)
            edit01 = rng.uniform(0.05, 0.95, size=(4, 5, 3))
            lin = np.zeros((20, 3))
            out = pipeline.target(lin, lin, edit01.reshape(-1, 3)).reshape(4, 5, 3)
            # 恒等 DCP（仅单位色调曲线，color-only 跳过）：目标是 Edit 渲染后再按 0.78 缩放饱和度
            y = edit01 @ T.DISPLAY_LUMA
            expect = np.clip(y[..., None] + (edit01 - y[..., None]) * 0.78, 0.0, 1.0)
            self.assertLess(float(np.abs(out - expect).max()), 1e-6)
            # 未提供 Edit 时退回 Standard 基座近似（用于曲线场景）
            proxy_out = pipeline.render(lin, lin)
            self.assertEqual(proxy_out.shape, (20, 3))
            self.assertTrue(np.isfinite(proxy_out).all())
            # preview._target_dcp 与训练目标管线逐像素一致
            edit14 = np.clip(edit01 * 16383.0 + 0.5, 0, 16383).astype(np.uint16)
            edit_path = Path(tmp.name) / "edit14.npy"
            np.save(str(edit_path), edit14)
            pvs = PV.StudioPreviewService()
            profile = DcpProfile.from_bytes(raw_dcp, "x.dcp")
            pv_out = pvs._target_dcp(
                profile, np.zeros((4, 5, 3)), Path(tmp.name) / "unused.npz",
                edit_path=edit_path)
            pv_target = np.clip(edit14.astype(np.float64) / 16383.0, 0.0, 1.0)
            # 线路近似：uint16 量化后经 sRGB→ProPhoto→sRGB 往返 + 饱和度 0.78 应接近解析值
            pv_y = pv_target @ T.DISPLAY_LUMA
            pv_expect = np.clip(
                pv_y[..., None] + (pv_target - pv_y[..., None]) * 0.78, 0.0, 1.0)
            self.assertLess(float(np.abs(pv_out - pv_expect).max()), 0.02)
            pv_pipe = pipeline.target(lin, lin, pv_target.reshape(-1, 3)).reshape(4, 5, 3)
            self.assertLess(float(np.abs(pv_out - pv_pipe).max()), 1e-4)
            # 缺少 Edit 缓存时预览明确报错
            with self.assertRaises(StudioError) as ctx:
                pvs._target_dcp(profile, np.zeros((4, 5, 3)), Path(tmp.name) / "unused.npz")
            self.assertEqual(ctx.exception.code, "edit_required")
        finally:
            tmp.cleanup()


class QualityGateTests(unittest.TestCase):
    def _good_result(self, **overrides):
        import numpy as np
        base = {
            "mode": "quick",
            "params_out": neutral_params(grid_1620=F.pack_grid(np.zeros((405, 3), dtype=int))),
            "replay": {"passed": True},
            "metrics": {"all": {"pre": {"de00_mean": 4.0},
                                "post": {"de00_mean": 1.2, "de00_p95": 3.5, "de00_max": 9.0}}},
        }
        base.update(overrides)
        return base

    def test_evaluate_quality_levels(self):
        import numpy as np
        good = T.evaluate_quality(self._good_result())
        self.assertEqual(good["level"], "ok", good)
        self.assertEqual(good["stats"]["grid_rails"], 0)
        # 网格大量顶轨 → 阻断
        rails = F.pack_grid(np.full((405, 3), 63, dtype=int))
        bad = T.evaluate_quality(self._good_result(
            params_out=neutral_params(grid_1620=rails)))
        self.assertEqual(bad["level"], "error")
        self.assertIn("grid_rails", [w["key"] for w in bad["warnings"]])
        self.assertEqual(bad["warnings"][0]["severity"], "error")
        # 少量顶轨 + ΔE00 偏高 → 仅警告
        few = np.zeros((405, 3), dtype=int)
        few[:12] = 63  # 12/1215 ≈ 0.99%
        warn = T.evaluate_quality(self._good_result(
            params_out=neutral_params(grid_1620=F.pack_grid(few)),
            metrics={"all": {"pre": {"de00_mean": 4.0},
                             "post": {"de00_mean": 3.4, "de00_p95": 8.0, "de00_max": 12.0}}}))
        self.assertEqual(warn["level"], "warn")
        keys = [w["key"] for w in warn["warnings"]]
        self.assertIn("grid_rails", keys)
        self.assertIn("metrics", keys)
        # 重放失败 → error
        replay = T.evaluate_quality(self._good_result(replay={"passed": False}))
        self.assertEqual(replay["level"], "error")
        self.assertIn("replay", [w["key"] for w in replay["warnings"]])

    def test_approve_blocks_quality_error_and_allows_force(self):
        tmp = make_tmp_dir()
        try:
            store = S.Store(Path(tmp.name) / "store.db")
            svc = StudioService(Path(tmp.name) / "drafts", store=store)
            draft = svc.import_file("warm.cube", warm_cube(4))["draft"]
            did = draft["id"]
            svc.update_draft(did, {"meta": {"look_name": "门禁测试", "look_id": "gate-test"}})
            folder = Path(tmp.name) / "drafts" / did
            result = self._good_result(
                params_out=neutral_params(),
                replay={"passed": False},
                metrics={"all": {"pre": {"de00_mean": 4.0},
                                 "post": {"de00_mean": 5.5, "de00_p95": 13.0, "de00_max": 30.0}}})
            (folder / "result").mkdir(parents=True, exist_ok=True)
            (folder / "result" / "result.json").write_text(
                json.dumps(result, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(StudioError) as ctx:
                svc.approve_draft(did, {"pack_name": "gate_pack"})
            self.assertEqual(ctx.exception.status, 409)
            self.assertEqual(ctx.exception.code, "quality_gate")
            res = svc.approve_draft(did, {"pack_name": "gate_pack", "force": True})
            pack = res["pack"]
            self.assertEqual(pack["name"], "gate_pack")
            self.assertTrue(pack["meta"]["forced_approval"])
            forced_keys = [w["key"] for w in pack["meta"]["forced_warnings"]]
            self.assertIn("replay", forced_keys)
            self.assertIn("metrics", forced_keys)
            self.assertEqual(pack["meta"]["quality"]["level"], "error")
        finally:
            tmp.cleanup()


class AdvancedParamTests(unittest.TestCase):
    def test_normalize_overrides_and_local_merge(self):
        self.assertEqual(
            T.normalize_training_overrides(
                {"fit_matrix": False, "fit_gamma": True, "polish_rounds": 2, "dcp_target_sat": 0.9}),
            {"fit_matrix": False, "fit_gamma": True, "polish_rounds": 2, "dcp_target_sat": 0.9})
        for bad in ("x", {"unknown": 1}, {"fit_matrix": "yes"}, {"polish_rounds": 4},
                    {"polish_rounds": True}, {"dcp_target_sat": 2.5}, {"dcp_target_sat": "a"}):
            with self.assertRaises(T.TrainingError):
                T.normalize_training_overrides(bad)
        if not C.training_params_path().is_file():
            self.skipTest("缺少本地训练参数")
        base = T.load_training_params()
        merged = T.load_training_params({"polish_rounds": 0, "dcp_target_sat": 0.85})
        self.assertEqual(base["polish_rounds"], 1)
        self.assertEqual(merged["polish_rounds"], 0)
        self.assertAlmostEqual(merged["dcp_target_sat"], 0.85)
        # 不覆盖其他本机参数
        self.assertEqual(merged["raw_white"], base["raw_white"])

    def test_service_validates_advanced_request_and_config(self):
        if not training_ready():
            self.skipTest("缺少本地训练参数/基础风格包/内置预览缓存")
        tmp = make_tmp_dir()
        try:
            svc = StudioService(Path(tmp.name) / "drafts")
            pack = svc.config_payload()
            self.assertIn("advanced_params", pack)
            defaults = pack["advanced_params"]["defaults"]
            for key in ("fit_matrix", "fit_gamma", "polish_rounds", "dcp_target_sat"):
                self.assertIn(key, defaults)
            draft = svc.import_file("warm.cube", warm_cube(4))["draft"]
            frames = [f["id"] for f in C.list_training_frames() if f["source"] == "builtin"][:3]
            mode, picked, adv = svc._validate_training_request(
                draft, {"mode": "precise", "frames": frames,
                        "advanced": {"fit_matrix": False, "polish_rounds": 0, "dcp_target_sat": 0.9}})
            self.assertEqual(mode, "precise")
            self.assertEqual(picked, frames)
            self.assertEqual(adv, {"fit_matrix": False, "polish_rounds": 0, "dcp_target_sat": 0.9})
            with self.assertRaises(StudioError) as ctx:
                svc._validate_training_request(
                    draft, {"mode": "precise", "frames": frames, "advanced": {"polish_rounds": 9}})
            self.assertEqual(ctx.exception.status, 400)
            with self.assertRaises(StudioError) as ctx2:
                svc._validate_training_request(
                    draft, {"mode": "quick", "advanced": {"polish_rounds": 0}})
            self.assertEqual(ctx2.exception.status, 400)
        finally:
            tmp.cleanup()


class CustomFrameTests(unittest.TestCase):
    def test_custom_raw_import_priority_and_delete(self):
        tmp = make_tmp_dir()
        try:
            custom_dir = Path(tmp.name) / "custom_frames"
            data_dir = Path(tmp.name) / "studio_data"
            env = {"LUT_STUDIO_CUSTOM_FRAMES": str(custom_dir),
                   "LUT_STUDIO_DATA_DIR": str(data_dir)}
            with mock.patch.dict(os.environ, env, clear=False):
                svc = StudioService(Path(tmp.name) / "drafts")
                with mock.patch.object(T, "ensure_frame_assets",
                                       return_value={"preview": Path(tmp.name) / "p.png"}) as m_ens:
                    with self.assertRaises(StudioError) as ctx:
                        svc.import_frame("bad.jpg", b"123")
                    self.assertEqual(ctx.exception.status, 400)
                    with self.assertRaises(StudioError):
                        svc.import_frame("empty.ARW", b"")
                    res = svc.import_frame("MyShot.ARW", b"fake-arw-bytes")
                    self.assertFalse(res["duplicate"])
                    fid = res["frame"]["id"]
                    self.assertEqual(fid, "custom:MyShot.ARW")
                    self.assertEqual(res["frame"]["source"], "custom")
                    self.assertTrue((custom_dir / "MyShot.ARW").is_file())
                    m_ens.assert_called_with(fid)
                    # 同名同内容幂等；同名不同内容改名保留
                    dup = svc.import_frame("MyShot.ARW", b"fake-arw-bytes")
                    self.assertTrue(dup["duplicate"])
                    other = svc.import_frame("MyShot.ARW", b"different-bytes")
                    self.assertFalse(other["duplicate"])
                    self.assertNotEqual(other["frame"]["filename"], "MyShot.ARW")
                    self.assertTrue(other["frame"]["filename"].startswith("MyShot_"))
                    self.assertEqual(svc.config_payload()["training_frames"]["custom"], 2)
                # 预览资产就绪后：快速拟合优先展示自定义 RAW，其次 iso100
                for f in C.list_training_frames():
                    if f["source"] != "custom":
                        continue
                    item = T.resolve_frame(f["id"])
                    npz, png = T.frame_cache_paths(item)
                    npz.parent.mkdir(parents=True, exist_ok=True)
                    npz.write_bytes(b"0")
                    png.write_bytes(b"0")
                quick = T._compare_frame_ids("quick", [], 5)
                self.assertEqual(quick[0], fid)
                self.assertIn("builtin:iso100.arw", quick)
                precise = T._compare_frame_ids(
                    "precise", ["builtin:iso100.arw", fid], 5)
                self.assertEqual(precise[0], fid)
                # 删除自定义 RAW 及缓存
                svc.delete_custom_frame(fid)
                self.assertFalse((custom_dir / "MyShot.ARW").is_file())
                self.assertEqual(svc.config_payload()["training_frames"]["custom"], 1)
                with self.assertRaises(StudioError) as ctx2:
                    svc.delete_custom_frame("builtin:iso100.arw")
                self.assertEqual(ctx2.exception.status, 400)
                # 第 2 步预览也支持自定义 RAW 样张
                from PIL import Image
                png_path = Path(tmp.name) / "preview.png"
                Image.new("RGB", (16, 12), (120, 86, 52)).save(png_path)
                raw_path = Path(tmp.name) / "fake_raw.npz"
                cube_res = svc.import_file("warm.cube", warm_cube(4))
                draft = cube_res["draft"]
                frame_id = f"custom:{other['frame']['filename']}"
                with mock.patch.object(T, "ensure_frame_assets",
                                       return_value={"preview": png_path,
                                                     "raw_linear": raw_path,
                                                     "item": other["frame"]}):
                    out = svc.render_preview(draft["id"], {
                        "image": {"kind": "custom", "id": frame_id},
                        "pre_adjust": {},
                    })
                self.assertEqual(out["image_id"], frame_id)
                self.assertIn("/api/studio/frames/custom%3A", out["urls"]["before"])
                self.assertEqual((out["width"], out["height"]), (16, 12))
                png = svc.preview_png(out["preview_id"], "after")
                self.assertTrue(png.startswith(b"\x89PNG"))
                with self.assertRaises(StudioError) as ctx3:
                    svc.render_preview(draft["id"], {
                        "image": {"kind": "custom", "id": "builtin:iso100.arw"}})
                self.assertEqual(ctx3.exception.status, 400)
        finally:
            tmp.cleanup()


class StudioHttpM1Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp_dir()
        self.db = Path(self.tmp.name) / "studio.db"
        self.store = S.Store(self.db)
        studio = StudioService(Path(self.tmp.name) / "drafts", store=self.store)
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

    def _req(self, method: str, path: str, data: bytes | None = None,
             headers: dict | None = None, raw: bool = False):
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read()
                if raw:
                    return resp.status, body, dict(resp.headers)
                return resp.status, json.loads(body.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read()
            if raw:
                return exc.code, body, dict(exc.headers)
            return exc.code, json.loads(body.decode("utf-8"))

    def test_quick_training_approve_and_export_http(self):
        if not training_ready():
            self.skipTest("缺少本地训练参数/基础风格包/内置预览缓存")
        status, res = self._req(
            "POST", "/api/studio/import?filename=warm.cube", warm_cube(4),
            {"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 200)
        self.assertTrue(res["valid"])
        did = res["draft"]["id"]
        self._req("PATCH", f"/api/studio/drafts/{did}",
                  json.dumps({"meta": {"look_name": "工坊测试", "look_id": "studio-warm"}}).encode(),
                  {"Content-Type": "application/json"})
        status, started = self._req(
            "POST", f"/api/studio/drafts/{did}/train",
            json.dumps({"mode": "quick"}).encode(),
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200, started)
        self.assertEqual(started["draft"]["status"], "training")
        deadline = time.time() + 90
        job = None
        while time.time() < deadline:
            status, payload = self._req("GET", f"/api/studio/drafts/{did}/job")
            self.assertEqual(status, 200, payload)
            job = payload["job"]
            if job.get("status") in ("done", "failed", "cancelled"):
                break
            time.sleep(0.4)
        self.assertEqual(job.get("status"), "done", job)
        status, detail = self._req("GET", f"/api/studio/drafts/{did}")
        self.assertEqual(detail["draft"]["status"], "awaiting")

        status, result = self._req("GET", f"/api/studio/drafts/{did}/result")
        self.assertEqual(status, 200, result)
        self.assertIn("all", result["metrics"])
        self.assertTrue(result["replay"]["passed"])
        self.assertTrue(result["frames"])
        frame = result["frames"][0]
        for kind in ("before", "target", "fitted", "diff"):
            self.assertIn(kind, frame["urls"])
            st, png, _h = self._req("GET", frame["urls"][kind], raw=True)
            self.assertEqual(st, 200)
            self.assertTrue(png.startswith(b"\x89PNG"))
        # 导出 v2 / v1
        st, v2, h2 = self._req("GET", result["urls"]["export_v2"], raw=True)
        self.assertEqual(st, 200)
        self.assertEqual(B.parse_bundle(v2)["version"], 2)
        st, v1, h1 = self._req("GET", result["urls"]["export_v1"], raw=True)
        self.assertEqual(st, 200)
        self.assertEqual(B.parse_bundle(v1)["version"], 1)
        self.assertEqual(B.parse_bundle(v1)["count"], 1)
        # 入库
        status, approved = self._req(
            "POST", f"/api/studio/drafts/{did}/approve",
            json.dumps({"pack_name": "studio_warm"}).encode(),
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200, approved)
        pack = approved["pack"]
        self.assertEqual(pack["source"], "studio")
        self.assertEqual(pack["meta"]["schema"], "studio-look/1")
        self.assertEqual(pack["meta"]["mode"], "quick")
        # 素材库下载 v2 / v1
        st, pack_v2, _h = self._req("GET", f"/api/library/packs/{pack['id']}/download", raw=True)
        self.assertEqual(st, 200)
        self.assertEqual(B.parse_bundle(pack_v2)["version"], 2)
        st, pack_v1, _h = self._req("GET", f"/api/library/packs/{pack['id']}/download?format=v1", raw=True)
        self.assertEqual(st, 200)
        self.assertEqual(B.parse_bundle(pack_v1)["version"], 1)
        # 重复入库保持幂等
        status, again = self._req(
            "POST", f"/api/studio/drafts/{did}/approve", b"{}",
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200, again)
        self.assertEqual(again["pack"]["id"], pack["id"])

    def test_draft_copy_and_build_v1_http(self):
        status, res = self._req(
            "POST", "/api/studio/import?filename=warm.cube", warm_cube(4),
            {"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 200)
        did = res["draft"]["id"]
        status, patched = self._req(
            "PATCH", f"/api/studio/drafts/{did}",
            json.dumps({"meta": {"look_name": "复制测试", "look_id": "copy-src"},
                        "pre_adjust": {"vibrance": 25},
                        "input_domain": "linear"}).encode(),
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200, patched)
        status, copied = self._req(
            "POST", f"/api/studio/drafts/{did}/copy", b"{}",
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200, copied)
        cd = copied["draft"]
        self.assertNotEqual(cd["id"], did)
        self.assertEqual(cd["status"], "preview")
        self.assertIsNone(cd["result"])
        self.assertIsNone(cd["training"])
        self.assertEqual(cd["copied_from"], did)
        self.assertEqual(cd["meta"]["look_name"], "复制测试 副本")
        self.assertNotEqual(cd["meta"]["look_id"], "copy-src")
        self.assertTrue(cd["meta"]["look_id"].startswith("copy-src"))
        self.assertEqual(cd["input_domain"], "linear")
        self.assertEqual(cd["pre_adjust"], patched["draft"]["pre_adjust"])
        copy_file = Path(self.tmp.name) / "drafts" / cd["id"] / "source.cube"
        self.assertEqual(copy_file.read_bytes(), warm_cube(4))
        # 再次复制：look_id 继续唯一化，且不影响原草稿
        status, copied2 = self._req(
            "POST", f"/api/studio/drafts/{did}/copy", b"{}",
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200, copied2)
        self.assertNotEqual(copied2["draft"]["meta"]["look_id"], cd["meta"]["look_id"])
        status, got = self._req("GET", f"/api/studio/drafts/{did}")
        self.assertEqual(status, 200)
        self.assertEqual(got["draft"]["meta"]["look_id"], "copy-src")
        self.assertEqual(got["draft"]["status"], "preview")
        status, _err = self._req(
            "POST", f"/api/studio/drafts/{'0' * 32}/copy", b"{}",
            {"Content-Type": "application/json"})
        self.assertEqual(status, 404)

        # 组包：默认 v2，显式 version=1 输出 v1 兼容包并可下载
        _r, v2 = T.build_single_pack(
            neutral_params(), {"look_id": "v1look", "look_name": "v1测试", "revision": 1}, 2)
        self.store.import_pack(v2, "v2look.bin", source="studio")
        look_id = self.store.list_looks()[0]["id"]
        status, built1 = self._req(
            "POST", "/api/library/build",
            json.dumps({"name": "combo_v1", "look_ids": [look_id], "version": 1}).encode(),
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200, built1)
        self.assertEqual(built1["bundle"]["version"], 1)
        st, raw, _h = self._req("GET", built1["download_url"], raw=True)
        self.assertEqual(st, 200)
        self.assertEqual(B.parse_bundle(raw)["version"], 1)
        status, built2 = self._req(
            "POST", "/api/library/build",
            json.dumps({"name": "combo_v2", "look_ids": [look_id]}).encode(),
            {"Content-Type": "application/json"})
        self.assertEqual(status, 200, built2)
        self.assertEqual(built2["bundle"]["version"], 2)
        status, bad = self._req(
            "POST", "/api/library/build",
            json.dumps({"name": "combo_v3", "look_ids": [look_id], "version": 3}).encode(),
            {"Content-Type": "application/json"})
        self.assertEqual(status, 400)


class LookTuneTests(unittest.TestCase):
    @staticmethod
    def _recipe(look_id="base-look", name="基础 Look", revision=1, grid=False):
        import numpy as np
        params = neutral_params(
            grid_enabled=grid,
            grid_1620=F.pack_grid(np.zeros((405, 3), dtype=int)) if grid else [])
        return T.make_recipe(params, {"look_id": look_id, "look_name": name, "revision": revision})

    def test_look_edit_controls_and_validation(self):
        import numpy as np
        from studio import look_edit as LE
        recipe = self._recipe(grid=True)
        base_ctrl = LE.default_controls(recipe)
        eff = LE.effective_recipe(recipe, base_ctrl)
        self.assertEqual(LE.recipe_sha256(eff), LE.recipe_sha256(recipe))
        self.assertEqual(LE.model_coef8_from_recipe(eff),
                         LE.model_coef8_from_recipe(recipe))
        # 专业预调风格：影调/色彩/曲线 + 默认参数
        grade = {
            **base_ctrl["grade"],
            "exposure": 0.5, "contrast": 30, "highlights": -20, "shadows": 20,
            "whites": -10, "blacks": 15, "fade": 10, "temperature": 20, "tint": -10,
            "vibrance": 30, "saturation": 15, "hue": 10, "strength": 100,
            "curves": {"rgb": [[0.0, 0.0], [0.5, 0.6], [1.0, 1.0]]},
        }
        ctrl = {
            **base_ctrl,
            "grade": grade,
            "defaults": {"contrast": 2, "highlights": -1, "shadows": 2,
                         "saturation": 1, "fade": 1, "strength10": 9},
        }
        eff2 = LE.effective_recipe(recipe, ctrl)
        self.assertNotEqual(eff2["matrix"], recipe["matrix"])
        self.assertNotEqual(eff2["gamma96"], recipe["gamma96"])
        self.assertTrue(all(eff2["gamma96"][i] <= eff2["gamma96"][i + 1]
                            for i in range(95)))
        self.assertEqual(eff2["defaults"]["contrast"], 2)
        self.assertEqual(eff2["defaults"]["strength10"], 9)
        self.assertEqual(eff2["grid_enabled"], True)
        self.assertEqual(eff2["grid_1620"], recipe["grid_1620"])
        # 强度混合：0 完全回到源 Look，50 介于中间
        half = {**ctrl, "grade": {**grade, "strength": 50}}
        zero = {**ctrl, "grade": {**grade, "strength": 0}}
        eff_half = LE.effective_recipe(recipe, half)
        eff_zero = LE.effective_recipe(recipe, zero)
        self.assertEqual(eff_zero["matrix"], recipe["matrix"])
        self.assertEqual(eff_zero["gamma96"], recipe["gamma96"])
        self.assertNotEqual(eff_half["matrix"], eff2["matrix"])
        self.assertNotEqual(eff_half["matrix"], recipe["matrix"])
        # RGB 主曲线确实改写 gamma96
        no_curve = {**ctrl, "grade": {**grade, "curves": {"rgb": [[0, 0], [1, 1]]}}}
        eff_nc = LE.effective_recipe(recipe, no_curve)
        self.assertNotEqual(eff_nc["gamma96"], eff2["gamma96"])
        # 手动矩阵覆盖优先于映射；coef8 覆盖写回模型域
        mat = list(recipe["matrix"])
        mat[0] = 1024
        ctrl2 = {**ctrl, "matrix_override": mat,
                 "coef8_override": [-61, -181, -113, -192, 97, 178, 48, 199]}
        eff3 = LE.effective_recipe(recipe, ctrl2)
        self.assertEqual(eff3["matrix"], mat)
        self.assertEqual(LE.model_coef8_from_recipe(eff3),
                         [-61, -181, -113, -192, 97, 178, 48, 199])
        # 非法规格与越界校验
        for bad in (
            {"grade": {"unknown": 1}},
            {"grade": {"exposure": "abc"}},
            {"grade": {"curves": {"r": [[0, 0], [1, 1]]}}},
            {"defaults": {"contrast": 1.5}},
            {"matrix_override": [0] * 8},
            {"coef8_override": [9999] * 8},
        ):
            with self.assertRaises(ValueError):
                clean = LE.normalize_controls({**base_ctrl, **bad}, recipe)
                LE.effective_recipe(recipe, clean)
        # 归一化会夹取/量化范围
        clamped = LE.normalize_controls(
            {**base_ctrl, "grade": {"exposure": 9, "contrast": 999, "hue": -999,
                                    "strength": 200, "fade": -5}}, recipe)
        self.assertEqual(clamped["grade"]["exposure"], 3.0)
        self.assertEqual(clamped["grade"]["contrast"], 100)
        self.assertEqual(clamped["grade"]["hue"], -60)
        self.assertEqual(clamped["grade"]["strength"], 100)
        self.assertEqual(clamped["grade"]["fade"], 0)
        # 旧 studio-look-tune/1（common/tone）草稿自动迁移
        migrated = LE.normalize_controls({
            "schema": "studio-look-tune/1",
            "common": {"exposure": 0.5, "temperature": 10, "tint": 0, "vibrance": 25},
            "tone": {"contrast": 20, "gamma": 1.0, "black": 30, "highlight": 15},
            "defaults": {"contrast": 1, "highlights": 0, "shadows": 0,
                         "saturation": 0, "fade": 0, "strength10": 8},
            "matrix_override": None,
            "coef8_override": None,
        }, recipe)
        self.assertEqual(migrated["schema"], LE.CONTROLS_SCHEMA)
        self.assertEqual(migrated["grade"]["exposure"], 0.5)
        self.assertEqual(migrated["grade"]["saturation"], 25)
        self.assertEqual(migrated["grade"]["contrast"], 20)
        self.assertEqual(migrated["grade"]["blacks"], -50)
        self.assertEqual(migrated["grade"]["highlights"], -25)
        self.assertEqual(migrated["defaults"]["strength10"], 8)
        # 渲染结构
        look = LE.recipe_to_render_look(eff2)
        self.assertEqual(look["grid_enabled"], True)
        self.assertEqual(look["model_coef8"], LE.model_coef8_from_recipe(recipe))
        self.assertEqual(LE.recipe_defaults(eff2)["strength10"], 9)
        self.assertEqual(LE.recipe_to_render_look(eff2)["gamma96"], eff2["gamma96"])

    def test_service_look_tune_flow_upload_export_approve(self):
        from studio import look_edit as LE
        tmp = make_tmp_dir()
        try:
            store = S.Store(Path(tmp.name) / "store.db")
            svc = StudioService(Path(tmp.name) / "drafts", store=store)
            src_recipe = self._recipe(look_id="src-look", name="源 Look", revision=3, grid=True)
            src_bundle = B.build_bundle([src_recipe], version=2)
            store.import_pack(src_bundle, "src.bin", source="import")
            look_db_id = store.list_looks()[0]["id"]
            res = svc.import_look_from_library(look_db_id)
            draft = res["draft"]
            did = draft["id"]
            self.assertEqual(draft["source"]["format"], "look")
            self.assertEqual(draft["status"], "preview")
            self.assertEqual(draft["meta"]["revision"], 1)
            self.assertNotEqual(draft["meta"]["look_id"], "src-look")
            self.assertTrue(draft["meta"]["look_id"].endswith("-tune"))
            self.assertTrue(draft["meta"]["look_name"].endswith("微调"))
            self.assertEqual(draft["look"]["origin"]["kind"], "library")
            self.assertTrue(draft["report"]["valid"])
            # 默认控件不改变源配方
            eff0 = LE.effective_recipe(draft["look"]["base"], draft["look"]["controls"])
            self.assertEqual(LE.recipe_sha256(eff0), LE.recipe_sha256(src_recipe))
            # 修改控件并保存
            ctrl = dict(draft["look"]["controls"])
            ctrl["grade"] = {
                **ctrl["grade"],
                "exposure": 0.3, "temperature": 15, "tint": 0, "vibrance": 20,
                "contrast": 25, "shadows": 15,
            }
            ctrl["defaults"] = {**ctrl["defaults"], "contrast": 2, "strength10": 9}
            saved = svc.update_draft(did, {"look_controls": ctrl})
            self.assertEqual(saved["look"]["controls"]["defaults"]["strength10"], 9)
            # 预览（需要内置 RAW 缓存）
            if builtin_ready():
                pv = svc.render_look_preview(did, {
                    "image": {"kind": "builtin", "id": "iso100"}})
                self.assertEqual(pv["format"], "look")
                self.assertTrue(pv["urls"]["after"])
                self.assertEqual(pv["effective"]["defaults"]["strength10"], 9)
                self.assertNotEqual(pv["effective"]["matrix"], src_recipe["matrix"])
                for kind in ("before", "after", "diff"):
                    png = svc.preview_png(pv["preview_id"], kind)
                    self.assertTrue(png.startswith(b"\x89PNG"))
            # 导出 v2 / v1
            exp2 = svc.export_bundle(did, "v2")
            info2 = B.parse_bundle(exp2["data"])
            self.assertEqual(info2["version"], 2)
            eff = LE.effective_recipe(src_recipe, ctrl, draft["meta"])
            self.assertEqual(info2["entries"][0]["recipe"]["matrix"], eff["matrix"])
            self.assertEqual(info2["entries"][0]["recipe"]["gamma96"], eff["gamma96"])
            self.assertEqual(info2["entries"][0]["recipe"]["defaults"]["strength10"], 9)
            exp1 = svc.export_bundle(did, "v1")
            info1 = B.parse_bundle(exp1["data"])
            self.assertEqual(info1["version"], 1)
            self.assertEqual(info1["entries"][0]["gamma96"], eff["gamma96"])
            # 入库为新 Look（meta mode=tune）
            ap = svc.approve_draft(did, {"pack_name": "tuned_pack"})
            meta_info = ap["pack"]["meta"]
            self.assertEqual(meta_info["mode"], "tune")
            self.assertEqual(meta_info["mode_label"], "Look 微调")
            self.assertEqual(meta_info["recipe"]["matrix"], eff["matrix"])
            self.assertEqual(ap["draft"]["status"], "approved")
            self.assertEqual(ap["draft"]["result"]["pack_name"], "tuned_pack")
            # 复制已入库微调草稿保留 base/controls/look，状态回到 preview
            copied = svc.copy_draft(did)["draft"]
            self.assertEqual(copied["status"], "preview")
            self.assertEqual(copied["look"]["base"], draft["look"]["base"])
            self.assertEqual(copied["look"]["controls"]["defaults"]["strength10"], 9)
            # 上传播放：v1 包升级提示，多 Look 必须选槽位
            up = svc.import_look_upload("legacy.bin", exp1["data"], 1)["draft"]
            self.assertEqual(up["source"]["format"], "look")
            self.assertEqual(up["report"]["summary"]["source_version"], 1)
            self.assertTrue(any("v1" in w for w in up["report"]["warnings"]))
            self.assertNotEqual(up["meta"]["look_id"], draft["meta"]["look_id"])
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
        finally:
            tmp.cleanup()

    def test_look_tune_http_endpoints(self):
        if not builtin_ready():
            self.skipTest("缺少内置 RAW 预览缓存")
        tmp = make_tmp_dir()
        try:
            store = S.Store(Path(tmp.name) / "store.db")
            studio = StudioService(Path(tmp.name) / "drafts", store=store)
            httpd = SRV.PlatformServer(("127.0.0.1", 0), SRV.Handler, store, studio)
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"

            def req(method, path, data=None, headers=None, raw=False):
                r = urllib.request.Request(base + path, data=data, method=method,
                                           headers=headers or {})
                try:
                    with urllib.request.urlopen(r, timeout=60) as resp:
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
            ctrl = res["draft"]["look"]["controls"]
            ctrl = {**ctrl, "grade": {**ctrl["grade"], "contrast": 25, "fade": 10},
                    "defaults": {**ctrl["defaults"], "fade": 2}}
            st, patched = req("PATCH", f"/api/studio/drafts/{did}",
                              json.dumps({"look_controls": ctrl}).encode(),
                              {"Content-Type": "application/json"})
            self.assertEqual(st, 200, patched)
            st, pv = req("POST", f"/api/studio/drafts/{did}/look-preview",
                         json.dumps({"controls": ctrl,
                                     "image": {"kind": "builtin", "id": "iso100"}}).encode(),
                         {"Content-Type": "application/json"})
            self.assertEqual(st, 200, pv)
            self.assertEqual(pv["format"], "look")
            st, png, _h = req("GET", pv["urls"]["after"], raw=True)
            self.assertEqual(st, 200)
            self.assertTrue(png.startswith(b"\x89PNG"))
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
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
