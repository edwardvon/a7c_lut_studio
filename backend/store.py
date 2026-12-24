"""SQLite LUT 包库：ZVLOOK01 包入库、look 拆分存储、查询与组包。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import bundle as B

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS packs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    filename    TEXT    NOT NULL,
    version     INTEGER NOT NULL,
    entry_size  INTEGER NOT NULL,
    look_count  INTEGER NOT NULL,
    size        INTEGER NOT NULL,
    md5         TEXT    NOT NULL UNIQUE,
    digest      TEXT    NOT NULL,
    source      TEXT    NOT NULL DEFAULT 'import',
    raw         BLOB    NOT NULL,
    created_at  TEXT    NOT NULL,
    meta_json   TEXT
);

CREATE TABLE IF NOT EXISTS looks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    pack_id         INTEGER NOT NULL REFERENCES packs(id) ON DELETE CASCADE,
    slot            INTEGER NOT NULL,
    look_id         TEXT    NOT NULL,
    name            TEXT    NOT NULL,
    code            TEXT    NOT NULL,
    look_crc        TEXT    NOT NULL,
    revision        INTEGER NOT NULL,
    flags           INTEGER NOT NULL,
    grid_enabled    INTEGER NOT NULL,
    is_v2           INTEGER NOT NULL,
    contrast        INTEGER NOT NULL,
    highlights      INTEGER NOT NULL,
    shadows         INTEGER NOT NULL,
    saturation      INTEGER NOT NULL,
    fade            INTEGER NOT NULL,
    strength10      INTEGER NOT NULL,
    matrix_json     TEXT    NOT NULL,
    gamma96_json    TEXT    NOT NULL,
    grid_json       TEXT    NOT NULL,
    coef24_json     TEXT,
    coef8_json      TEXT,
    model_coef8_json TEXT   NOT NULL,
    entry_crc       TEXT    NOT NULL,
    entry           BLOB    NOT NULL,
    recipe_json     TEXT    NOT NULL,
    UNIQUE(pack_id, slot)
);

CREATE INDEX IF NOT EXISTS idx_looks_pack ON looks(pack_id);
CREATE INDEX IF NOT EXISTS idx_looks_look_id ON looks(look_id);

CREATE TABLE IF NOT EXISTS taxonomy_terms (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    facet         TEXT    NOT NULL,
    term          TEXT    NOT NULL,
    label_zh      TEXT,
    label_en      TEXT,
    parent_id     INTEGER REFERENCES taxonomy_terms(id) ON DELETE SET NULL,
    aliases_json  TEXT    NOT NULL DEFAULT '[]',
    description   TEXT,
    traits_json   TEXT,
    sort_order    INTEGER NOT NULL DEFAULT 0,
    UNIQUE(facet, term)
);

CREATE TABLE IF NOT EXISTS look_provenance (
    look_db_id        INTEGER PRIMARY KEY REFERENCES looks(id) ON DELETE CASCADE,
    canonical_key     TEXT    NOT NULL DEFAULT '',
    brand_term_id     INTEGER REFERENCES taxonomy_terms(id) ON DELETE SET NULL,
    family_term_id    INTEGER REFERENCES taxonomy_terms(id) ON DELETE SET NULL,
    variant           TEXT    NOT NULL DEFAULT '',
    look_type         TEXT    NOT NULL DEFAULT '',
    source_form       TEXT    NOT NULL DEFAULT '',
    source_vendor     TEXT    NOT NULL DEFAULT '',
    source_author     TEXT    NOT NULL DEFAULT '',
    source_url        TEXT    NOT NULL DEFAULT '',
    license           TEXT    NOT NULL DEFAULT '',
    source_filename   TEXT    NOT NULL DEFAULT '',
    source_sha256     TEXT    NOT NULL DEFAULT '',
    input_chain_json  TEXT,
    pipeline_json     TEXT,
    fit_summary_json  TEXT,
    chain_status      TEXT    NOT NULL DEFAULT 'temporary_compromise',
    chain_revision    TEXT    NOT NULL DEFAULT 'temp-2026-12-24',
    requires_engineering_audit INTEGER NOT NULL DEFAULT 1,
    description       TEXT    NOT NULL DEFAULT '',
    created_at        TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS look_tags (
    look_db_id  INTEGER NOT NULL REFERENCES looks(id) ON DELETE CASCADE,
    term_id     INTEGER NOT NULL REFERENCES taxonomy_terms(id) ON DELETE CASCADE,
    PRIMARY KEY (look_db_id, term_id)
);

CREATE TABLE IF NOT EXISTS evaluations (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    look_db_id           INTEGER REFERENCES looks(id) ON DELETE CASCADE,
    pack_id              INTEGER REFERENCES packs(id) ON DELETE CASCADE,
    canonical_key        TEXT    NOT NULL DEFAULT '',
    subject_sha256       TEXT    NOT NULL,
    eval_kind            TEXT    NOT NULL DEFAULT 'ai_visual',
    eval_set_version     TEXT    NOT NULL DEFAULT '',
    model                TEXT    NOT NULL DEFAULT '',
    prompt_version       TEXT    NOT NULL DEFAULT '',
    rubric_version       TEXT    NOT NULL DEFAULT '',
    quality_score        REAL,
    style_score          REAL,
    style_fidelity_score REAL,
    fit_to_target_score  REAL,
    overall_score        REAL,
    verdict              TEXT    NOT NULL DEFAULT '',
    dimensions_json      TEXT,
    expected_traits_json TEXT,
    flags_json           TEXT,
    summary              TEXT    NOT NULL DEFAULT '',
    assets_json          TEXT,
    metrics_json         TEXT,
    raw_response_json    TEXT,
    eval_dir             TEXT    NOT NULL DEFAULT '',
    eval_mode            TEXT    NOT NULL DEFAULT '',
    target_status        TEXT    NOT NULL DEFAULT '',
    target_sanity_json   TEXT,
    chain_status         TEXT    NOT NULL DEFAULT 'temporary_compromise',
    chain_revision       TEXT    NOT NULL DEFAULT 'temp-2026-12-24',
    requires_engineering_audit INTEGER NOT NULL DEFAULT 1,
    created_at           TEXT    NOT NULL,
    accepted             INTEGER NOT NULL DEFAULT 0,
    is_override          INTEGER NOT NULL DEFAULT 0,
    override_reason      TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_look_tags_term ON look_tags(term_id);
CREATE INDEX IF NOT EXISTS idx_prov_canonical ON look_provenance(canonical_key);
CREATE INDEX IF NOT EXISTS idx_eval_look ON evaluations(look_db_id, created_at);
CREATE INDEX IF NOT EXISTS idx_eval_subject ON evaluations(subject_sha256);
"""


def _json_dumps(value) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads_or_none(text):
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return None


class StoreError(ValueError):
    pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(SCHEMA_SQL)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(packs)")}
            if "meta_json" not in cols:
                conn.execute("ALTER TABLE packs ADD COLUMN meta_json TEXT")
            # 兼容旧库：补齐后加列
            for table, column, ddl in (
                    ("look_provenance", "description", "TEXT NOT NULL DEFAULT ''"),
                    ("look_provenance", "look_type", "TEXT NOT NULL DEFAULT ''"),
                    ("look_provenance", "chain_status",
                     "TEXT NOT NULL DEFAULT 'temporary_compromise'"),
                    ("look_provenance", "chain_revision",
                     "TEXT NOT NULL DEFAULT 'temp-2026-12-24'"),
                    ("look_provenance", "requires_engineering_audit",
                     "INTEGER NOT NULL DEFAULT 1"),
                    ("evaluations", "eval_dir", "TEXT NOT NULL DEFAULT ''"),
                    ("evaluations", "quality_score", "REAL"),
                    ("evaluations", "style_score", "REAL"),
                    ("evaluations", "style_fidelity_score", "REAL"),
                    ("evaluations", "fit_to_target_score", "REAL"),
                    ("evaluations", "eval_mode", "TEXT NOT NULL DEFAULT ''"),
                    ("evaluations", "target_status", "TEXT NOT NULL DEFAULT ''"),
                    ("evaluations", "target_sanity_json", "TEXT"),
                    ("evaluations", "chain_status",
                     "TEXT NOT NULL DEFAULT 'temporary_compromise'"),
                    ("evaluations", "chain_revision",
                     "TEXT NOT NULL DEFAULT 'temp-2026-12-24'"),
                    ("evaluations", "requires_engineering_audit",
                     "INTEGER NOT NULL DEFAULT 1")):
                tcols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
                if tcols and column not in tcols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            self._seed_taxonomy(conn)

    # ---------------- 词表 ----------------
    @staticmethod
    def _seed_taxonomy(conn: sqlite3.Connection) -> None:
        from studio import taxonomy as TAX
        for t in TAX.seed_terms():
            conn.execute(
                """INSERT INTO taxonomy_terms
                       (facet, term, label_zh, label_en, aliases_json, description,
                        traits_json, sort_order)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(facet, term) DO UPDATE SET
                       label_zh = excluded.label_zh,
                       label_en = excluded.label_en,
                       aliases_json = excluded.aliases_json,
                       description = excluded.description,
                       traits_json = excluded.traits_json,
                       sort_order = excluded.sort_order""",
                (t["facet"], t["term"], t["label_zh"], t["label_en"],
                 _json_dumps(t["aliases"]), t.get("description") or "",
                 _json_dumps(t.get("traits") or {}), int(t.get("sort_order") or 0)))

    @staticmethod
    def _load_taxonomy(conn: sqlite3.Connection) -> list[dict]:
        rows = conn.execute(
            "SELECT * FROM taxonomy_terms ORDER BY facet, sort_order, id").fetchall()
        out = []
        for r in rows:
            try:
                aliases = json.loads(r["aliases_json"] or "[]")
            except json.JSONDecodeError:
                aliases = []
            try:
                traits = json.loads(r["traits_json"] or "{}")
            except json.JSONDecodeError:
                traits = {}
            out.append({
                "id": r["id"], "facet": r["facet"], "term": r["term"],
                "label_zh": r["label_zh"] or r["term"],
                "label_en": r["label_en"] or r["term"],
                "parent_id": r["parent_id"],
                "aliases": aliases if isinstance(aliases, list) else [],
                "description": r["description"] or "",
                "traits": traits if isinstance(traits, dict) else {},
                "sort_order": r["sort_order"],
            })
        return out

    @staticmethod
    def _ensure_term(conn: sqlite3.Connection, term: dict) -> int:
        row = conn.execute(
            "SELECT id FROM taxonomy_terms WHERE facet = ? AND term = ?",
            (term["facet"], term["term"])).fetchone()
        if row:
            return int(row["id"])
        cur = conn.execute(
            """INSERT INTO taxonomy_terms
                   (facet, term, label_zh, label_en, aliases_json, description,
                    traits_json, sort_order)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (term.get("facet") or "tag", term["term"],
             term.get("label_zh") or term["term"],
             term.get("label_en") or term["term"],
             _json_dumps(term.get("aliases") or []),
             term.get("description") or "",
             _json_dumps(term.get("traits") or {}),
             int(term.get("sort_order") or 0)))
        return int(cur.lastrowid)

    @staticmethod
    def _term_id(conn: sqlite3.Connection, facet: str, term: str) -> int | None:
        if not term:
            return None
        row = conn.execute(
            "SELECT id FROM taxonomy_terms WHERE facet = ? AND term = ?",
            (facet, term)).fetchone()
        if row:
            return int(row["id"])
        # 未预置的项按 slug 自动登记，保证标签可写入
        return Store._ensure_term(conn, {
            "facet": facet, "term": term, "label_zh": term, "label_en": term,
            "aliases": [], "sort_order": 500,
        })

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(str(self.path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---------------- 包 ----------------
    def import_pack(self, data: bytes, filename: str, source: str = "import",
                    meta: dict | None = None) -> dict:
        if len(data) > B.MAX_BUNDLE_BYTES:
            raise StoreError(f"文件超过 {B.MAX_BUNDLE_BYTES} 字节上限")
        info = B.parse_bundle(data)
        filename = Path(filename).name
        stem = filename[:-4] if filename.lower().endswith(".bin") else filename
        stem = stem.strip() or "pack"
        meta_json = json.dumps(meta, ensure_ascii=False) if meta is not None else None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id FROM packs WHERE md5 = ?", (info["md5"],)
            ).fetchone()
            if row:
                pack_id = int(row["id"])
                # 重复包也允许补充评价/溯源（批量重跑时幂等续传）
                self._apply_pack_metadata(conn, pack_id, info, meta, overwrite=False)
                return {"duplicate": True, "pack": self._pack_summary(conn, pack_id)}
            cur = conn.execute(
                """INSERT INTO packs (name, filename, version, entry_size, look_count,
                                      size, md5, digest, source, raw, created_at, meta_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (stem, filename if filename.lower().endswith(".bin") else stem + ".bin",
                 info["version"], info["entry_size"], info["count"], info["size"],
                 info["md5"], info["digest"], source, sqlite3.Binary(data), _now(),
                 meta_json),
            )
            pack_id = cur.lastrowid
            for ent in info["entries"]:
                conn.execute(
                    """INSERT INTO looks (
                           pack_id, slot, look_id, name, code, look_crc, revision, flags,
                           grid_enabled, is_v2, contrast, highlights, shadows, saturation,
                           fade, strength10, matrix_json, gamma96_json, grid_json,
                           coef24_json, coef8_json, model_coef8_json, entry_crc, entry,
                           recipe_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                               ?, ?, ?, ?, ?, ?)""",
                    (pack_id, ent["slot"], ent["id"], ent["name"], ent["code"],
                     ent["look_crc"], ent["revision"], ent["flags"],
                     int(ent["grid_enabled"]), int(ent["is_v2"]),
                     ent["contrast"], ent["highlights"], ent["shadows"], ent["saturation"],
                     ent["fade"], ent["strength10"],
                     json.dumps(ent["matrix"]), json.dumps(ent["gamma96"]),
                     json.dumps(ent["grid_1620"]),
                     json.dumps(ent["coef24"]) if ent["coef24"] is not None else None,
                     json.dumps(ent["coef8"]) if ent["coef8"] is not None else None,
                     json.dumps(ent["model_coef8"]), ent["entry_crc"],
                     sqlite3.Binary(ent["entry"]),
                     json.dumps(ent["recipe"], ensure_ascii=False)),
                )
            self._apply_pack_metadata(conn, pack_id, info, meta, overwrite=False)
            return {"duplicate": False, "pack": self._pack_summary(conn, pack_id)}

    # ---------------- 规范化元信息 / 溯源 / 标签 / 评价 ----------------
    @staticmethod
    def _per_look_meta(meta: dict | None, ent: dict) -> dict:
        raw = dict(meta or {})
        nested = raw.pop("looks", None)
        raw.pop("evaluations", None)
        item = None
        if isinstance(nested, dict):
            item = (nested.get(ent["id"]) or nested.get(str(ent["slot"]))
                    or nested.get(str(ent["slot"]).lower()))
        elif isinstance(nested, list):
            for cand in nested:
                if not isinstance(cand, dict):
                    continue
                if (cand.get("look_id") == ent["id"] or cand.get("id") == ent["id"]
                        or str(cand.get("slot")) == str(ent["slot"])):
                    item = cand
                    break
        if isinstance(item, dict):
            raw.update({k: v for k, v in item.items() if k != "evaluation"})
            raw["_evaluation"] = item.get("evaluation")
        # 单 Look 包：顶层 meta 直接作为该 Look 的元信息
        if ent.get("id") and raw.get("look_id") and raw.get("look_id") != ent["id"]:
            # 顶层 look_id 属于包内其它 Look 时不覆盖
            raw.pop("look_id", None)
        return raw

    @staticmethod
    def _collect_evaluations(meta: dict | None, ent: dict,
                             per_look: dict, subject_sha: str) -> list[dict]:
        out: list[dict] = []
        if isinstance(per_look.get("_evaluation"), dict):
            out.append(per_look["_evaluation"])
        for key in ("evaluations", "evaluation"):
            val = per_look.get(key)
            if isinstance(val, dict):
                out.append(val)
            elif isinstance(val, list):
                out.extend(v for v in val if isinstance(v, dict))
        top = (meta or {}).get("evaluations")
        if isinstance(top, dict):
            hit = top.get(ent["id"]) or top.get(str(ent["slot"])) or top.get(subject_sha)
            if isinstance(hit, dict):
                out.append(hit)
            elif isinstance(hit, list):
                out.extend(v for v in hit if isinstance(v, dict))
        elif isinstance(top, list):
            for item in top:
                if not isinstance(item, dict):
                    continue
                lid = item.get("look_id") or item.get("id")
                sha = item.get("subject_sha256")
                if ((lid and lid == ent["id"]) or (sha and sha == subject_sha)
                        or (not lid and not sha and len(top) == 1)):
                    out.append(item)
        # 去重（同一 dict 对象或同配置同目录）
        uniq, seen = [], set()
        for rec in out:
            key = (rec.get("eval_dir"), rec.get("model"), rec.get("prompt_version"),
                   rec.get("rubric_version"), rec.get("eval_set_version"),
                   rec.get("created_at"))
            if key in seen:
                continue
            seen.add(key)
            uniq.append(rec)
        return uniq

    def _write_provenance(self, conn: sqlite3.Connection, look_db_id: int,
                          norm: dict) -> None:
        prov = norm.get("provenance") or {}
        for extra in norm.get("extra_terms") or []:
            self._ensure_term(conn, extra)
        brand_id = self._term_id(conn, "brand", norm.get("brand") or "other")
        family_id = self._term_id(conn, "family", norm.get("family") or "other.unclassified")
        conn.execute(
            """INSERT OR REPLACE INTO look_provenance (
                   look_db_id, canonical_key, brand_term_id, family_term_id, variant,
                   look_type, source_form, source_vendor, source_author, source_url,
                   license, source_filename, source_sha256, input_chain_json,
                   pipeline_json, fit_summary_json, chain_status, chain_revision,
                   requires_engineering_audit, description, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (look_db_id, norm.get("canonical_key") or "", brand_id, family_id,
             norm.get("variant") or "", norm.get("look_type") or "",
             prov.get("source_form") or "", prov.get("source_vendor") or "",
             prov.get("source_author") or "", prov.get("source_url") or "",
             prov.get("license") or "", prov.get("source_filename") or "",
             prov.get("source_sha256") or "",
             _json_dumps(prov.get("input_chain")),
             _json_dumps(prov.get("pipeline")),
             _json_dumps(prov.get("fit_summary")),
             prov.get("chain_status") or "temporary_compromise",
             prov.get("chain_revision") or "temp-2026-12-24",
             1 if prov.get("requires_engineering_audit", True) else 0,
             prov.get("description") or norm.get("description") or "",
             _now()))
        conn.execute("DELETE FROM look_tags WHERE look_db_id = ?", (look_db_id,))
        for slug in norm.get("tags") or []:
            row = conn.execute(
                "SELECT id, facet FROM taxonomy_terms WHERE term = ? ORDER BY id LIMIT 1",
                (slug,)).fetchone()
            if row:
                tid = int(row["id"])
            else:
                facet = "tag"
                for prefix, f in (("family.", "family"), ("brand.", "brand"),
                                  ("trait.", "trait"), ("use.", "use"),
                                  ("look_type.", "look_type")):
                    if slug.startswith(prefix):
                        facet = f
                        break
                tid = self._ensure_term(conn, {
                    "facet": facet, "term": slug, "label_zh": slug, "label_en": slug,
                    "aliases": [], "sort_order": 500,
                })
            conn.execute(
                "INSERT OR IGNORE INTO look_tags (look_db_id, term_id) VALUES (?, ?)",
                (look_db_id, tid))

    def _write_evaluation(self, conn: sqlite3.Connection, rec: dict, *,
                          look_db_id: int | None, pack_id: int | None,
                          canonical_key: str, subject_sha: str) -> int | None:
        if not isinstance(rec, dict):
            return None
        sha = str(rec.get("subject_sha256") or subject_sha or "").strip()
        if not sha:
            return None
        model = str(rec.get("model") or "")
        prompt_v = str(rec.get("prompt_version") or "")
        rubric_v = str(rec.get("rubric_version") or "")
        set_v = str(rec.get("eval_set_version") or rec.get("eval_set") or "")
        eval_kind = str(rec.get("eval_kind") or rec.get("kind") or "ai_visual")
        existing = conn.execute(
            """SELECT id FROM evaluations
               WHERE subject_sha256 = ? AND eval_kind = ? AND model = ?
                 AND prompt_version = ? AND rubric_version = ? AND eval_set_version = ?
               ORDER BY id LIMIT 1""",
            (sha, eval_kind, model, prompt_v, rubric_v, set_v)).fetchone()
        if existing:
            if look_db_id:
                conn.execute(
                    """UPDATE evaluations SET look_db_id = COALESCE(look_db_id, ?),
                           pack_id = COALESCE(pack_id, ?),
                           canonical_key = CASE WHEN canonical_key = '' THEN ? ELSE canonical_key END
                       WHERE id = ?""",
                    (look_db_id, pack_id, canonical_key, existing["id"]))
            return int(existing["id"])
        dimensions = rec.get("dimensions")
        if dimensions is None and isinstance(rec.get("dimension_scores"), dict):
            dimensions = rec["dimension_scores"]
        expected = rec.get("expected_traits")
        flags = rec.get("flags")
        assets = rec.get("assets") or rec.get("render_manifest")
        metrics = rec.get("metrics") or rec.get("objective")
        raw = rec.get("raw_response") or rec.get("raw") or rec.get("response")
        overall = rec.get("overall_score", rec.get("overall"))
        try:
            overall = None if overall is None else float(overall)
        except (TypeError, ValueError):
            overall = None
        quality = rec.get("quality_score")
        style = rec.get("style_score")
        try:
            quality = None if quality is None else float(quality)
        except (TypeError, ValueError):
            quality = None
        try:
            style = None if style is None else float(style)
        except (TypeError, ValueError):
            style = None
        def _num(key):
            val = rec.get(key)
            try:
                return None if val is None else float(val)
            except (TypeError, ValueError):
                return None
        style_fidelity = _num("style_fidelity_score")
        if style_fidelity is None:
            style_fidelity = style
        fit_target = _num("fit_to_target_score")
        cur = conn.execute(
            """INSERT INTO evaluations (
                   look_db_id, pack_id, canonical_key, subject_sha256, eval_kind,
                   eval_set_version, model, prompt_version, rubric_version,
                   quality_score, style_score, style_fidelity_score, fit_to_target_score,
                   overall_score, verdict,
                   dimensions_json, expected_traits_json,
                   flags_json, summary, assets_json, metrics_json, raw_response_json,
                   eval_dir, eval_mode, target_status, target_sanity_json,
                   chain_status, chain_revision, requires_engineering_audit,
                   created_at, accepted)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (look_db_id, pack_id, canonical_key, sha, eval_kind, set_v, model,
             prompt_v, rubric_v, quality, style, style_fidelity, fit_target,
             overall, str(rec.get("verdict") or ""),
             _json_dumps(dimensions), _json_dumps(expected), _json_dumps(flags),
             str(rec.get("summary") or ""), _json_dumps(assets),
             _json_dumps(metrics), _json_dumps(raw),
             str(rec.get("eval_dir") or rec.get("dir") or ""),
             str(rec.get("eval_mode") or ""),
             str(rec.get("target_status") or ""),
             _json_dumps(rec.get("target_sanity")),
             str(rec.get("chain_status") or "temporary_compromise"),
             str(rec.get("chain_revision") or "temp-2026-12-24"),
             1 if rec.get("requires_engineering_audit", True) else 0,
             str(rec.get("created_at") or _now()),
             int(bool(rec.get("accepted")))))
        eval_id = int(cur.lastrowid)
        if look_db_id is None:
            conn.execute(
                """UPDATE evaluations SET look_db_id = ?, pack_id = ?,
                       canonical_key = CASE WHEN canonical_key = '' THEN ? ELSE canonical_key END
                   WHERE look_db_id IS NULL AND subject_sha256 = ?""",
                (look_db_id, pack_id, canonical_key, sha))
        return eval_id

    def _apply_pack_metadata(self, conn: sqlite3.Connection, pack_id: int,
                             info: dict, meta: dict | None,
                             overwrite: bool = False) -> None:
        from studio import taxonomy as TAX
        terms = self._load_taxonomy(conn)
        rows = conn.execute(
            "SELECT id, slot, look_id FROM looks WHERE pack_id = ?", (pack_id,)).fetchall()
        by_id = {r["look_id"]: int(r["id"]) for r in rows}
        by_slot = {str(r["slot"]): int(r["id"]) for r in rows}
        for ent in info.get("entries") or []:
            look_db_id = by_id.get(ent["id"]) or by_slot.get(str(ent["slot"]))
            if not look_db_id:
                continue
            per_look = self._per_look_meta(meta, ent)
            subject_sha = TAX.subject_sha256(ent.get("recipe") or {})
            existing = conn.execute(
                "SELECT canonical_key FROM look_provenance WHERE look_db_id = ?",
                (look_db_id,)).fetchone()
            if overwrite or not existing:
                norm = TAX.normalize_record(per_look, ent, terms=terms)
                self._write_provenance(conn, look_db_id, norm)
                canonical_key = norm["canonical_key"]
            else:
                canonical_key = str(existing["canonical_key"] or "")
            # 评价可先于入库写入（仅按 subject_sha256 挂起），入库时补挂
            conn.execute(
                """UPDATE evaluations SET look_db_id = ?, pack_id = ?,
                       canonical_key = CASE WHEN canonical_key = '' THEN ? ELSE canonical_key END
                   WHERE look_db_id IS NULL AND subject_sha256 = ?""",
                (look_db_id, pack_id, canonical_key, subject_sha))
            for rec in self._collect_evaluations(meta, ent, per_look, subject_sha):
                rec = dict(rec)
                rec.setdefault("subject_sha256", subject_sha)
                self._write_evaluation(
                    conn, rec, look_db_id=look_db_id, pack_id=pack_id,
                    canonical_key=canonical_key, subject_sha=subject_sha)

    def backfill_metadata(self, overwrite: bool = False) -> dict:
        """为历史导入的包补齐溯源/标签（幂等）。"""
        stats = {"packs": 0, "looks": 0, "skipped": 0}
        with self._conn() as conn:
            packs = conn.execute(
                "SELECT id, raw, meta_json FROM packs ORDER BY id").fetchall()
            for p in packs:
                meta = None
                if p["meta_json"]:
                    try:
                        meta = json.loads(p["meta_json"])
                    except json.JSONDecodeError:
                        meta = None
                try:
                    info = B.parse_bundle(bytes(p["raw"]))
                except B.BundleError:
                    stats["skipped"] += 1
                    continue
                before = conn.execute(
                    "SELECT COUNT(*) c FROM look_provenance lp JOIN looks l ON l.id = lp.look_db_id WHERE l.pack_id = ?",
                    (p["id"],)).fetchone()["c"]
                self._apply_pack_metadata(conn, int(p["id"]), info, meta, overwrite=overwrite)
                after = conn.execute(
                    "SELECT COUNT(*) c FROM look_provenance lp JOIN looks l ON l.id = lp.look_db_id WHERE l.pack_id = ?",
                    (p["id"],)).fetchone()["c"]
                stats["packs"] += 1
                stats["looks"] += max(0, after - before)
        return stats

    def _metadata_for_looks(self, conn: sqlite3.Connection,
                            look_ids: list[int]) -> dict[int, dict]:
        if not look_ids:
            return {}
        marks = ",".join("?" for _ in look_ids)
        prov_rows = conn.execute(
            f"""SELECT lp.*, tb.term AS brand, tb.label_zh AS brand_zh,
                       tb.label_en AS brand_en, tf.term AS family,
                       tf.label_zh AS family_zh, tf.label_en AS family_en,
                       tf.description AS family_description, tf.traits_json AS family_traits
                FROM look_provenance lp
                LEFT JOIN taxonomy_terms tb ON tb.id = lp.brand_term_id
                LEFT JOIN taxonomy_terms tf ON tf.id = lp.family_term_id
                WHERE lp.look_db_id IN ({marks})""", look_ids).fetchall()
        prov_map = {int(r["look_db_id"]): r for r in prov_rows}
        tag_rows = conn.execute(
            f"""SELECT lt.look_db_id, t.id, t.facet, t.term, t.label_zh, t.label_en
                FROM look_tags lt JOIN taxonomy_terms t ON t.id = lt.term_id
                WHERE lt.look_db_id IN ({marks})
                ORDER BY t.facet, t.sort_order, t.id""", look_ids).fetchall()
        tags_map: dict[int, list[dict]] = {}
        for r in tag_rows:
            tags_map.setdefault(int(r["look_db_id"]), []).append({
                "id": int(r["id"]), "facet": r["facet"], "term": r["term"],
                "label_zh": r["label_zh"], "label_en": r["label_en"],
            })
        eval_rows = conn.execute(
            f"""SELECT * FROM evaluations WHERE look_db_id IN ({marks})
                ORDER BY created_at DESC, id DESC""", look_ids).fetchall()
        eval_map: dict[int, list[dict]] = {}
        for r in eval_rows:
            eval_map.setdefault(int(r["look_db_id"]), []).append(self._eval_row(r))
        out: dict[int, dict] = {}
        for lid in look_ids:
            pr = prov_map.get(lid)
            prov = None
            if pr:
                prov = {
                    "look_db_id": lid,
                    "canonical_key": pr["canonical_key"],
                    "brand": pr["brand"],
                    "brand_label": pr["brand_en"] or pr["brand_zh"],
                    "brand_label_zh": pr["brand_zh"],
                    "family": pr["family"],
                    "family_label": pr["family_en"] or pr["family_zh"],
                    "family_label_zh": pr["family_zh"],
                    "family_description": pr["family_description"],
                    "variant": pr["variant"],
                    "look_type": pr["look_type"],
                    "source_form": pr["source_form"],
                    "source_vendor": pr["source_vendor"],
                    "source_author": pr["source_author"],
                    "source_url": pr["source_url"],
                    "license": pr["license"],
                    "source_filename": pr["source_filename"],
                    "source_sha256": pr["source_sha256"],
                    "input_chain": _loads_or_none(pr["input_chain_json"]),
                    "pipeline": _loads_or_none(pr["pipeline_json"]),
                    "fit_summary": _loads_or_none(pr["fit_summary_json"]),
                    "description": pr["description"],
                    "created_at": pr["created_at"],
                }
            evals = eval_map.get(lid, [])
            out[lid] = {
                "provenance": prov,
                "tags": tags_map.get(lid, []),
                "evaluations": evals,
                "latest_evaluation": evals[0] if evals else None,
            }
        return out

    @staticmethod
    def _eval_row(r: sqlite3.Row) -> dict:
        out = dict(r)
        for key in ("dimensions_json", "expected_traits_json", "flags_json",
                    "assets_json", "metrics_json", "raw_response_json"):
            out[key[:-5]] = _loads_or_none(out.pop(key, None))
        return out

    def add_evaluation(self, record: dict, *, look_db_id: int | None = None,
                       pack_id: int | None = None) -> int | None:
        """写入评价记录（可先于入库，仅按 subject_sha256 挂起）。"""
        with self._conn() as conn:
            canonical_key = str(record.get("canonical_key") or "")
            if look_db_id and not canonical_key:
                row = conn.execute(
                    "SELECT canonical_key FROM look_provenance WHERE look_db_id = ?",
                    (look_db_id,)).fetchone()
                canonical_key = row["canonical_key"] if row else ""
            return self._write_evaluation(
                conn, record, look_db_id=look_db_id, pack_id=pack_id,
                canonical_key=canonical_key,
                subject_sha=str(record.get("subject_sha256") or ""))

    def list_evaluations(self, look_db_id: int) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT * FROM evaluations WHERE look_db_id = ?
                   ORDER BY created_at DESC, id DESC""", (look_db_id,)).fetchall()
            return [self._eval_row(r) for r in rows]

    def get_evaluation(self, eval_id: int) -> dict:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM evaluations WHERE id = ?", (eval_id,)).fetchone()
            if not row:
                raise StoreError("评价记录不存在")
            return self._eval_row(row)

    def set_look_metadata(self, look_db_id: int, patch: dict) -> dict:
        """规范化修改 Look 的溯源与标签（不改配方字节）。"""
        if not isinstance(patch, dict):
            raise StoreError("请求体必须是 JSON 对象")
        from studio import taxonomy as TAX
        with self._conn() as conn:
            row = conn.execute(
                """SELECT l.id, l.look_id, l.name, l.recipe_json, lp.*
                   FROM looks l LEFT JOIN look_provenance lp ON lp.look_db_id = l.id
                   WHERE l.id = ?""", (look_db_id,)).fetchone()
            if not row:
                raise StoreError("Look 不存在")
            base = {}
            if row["canonical_key"]:
                base = {
                    "canonical_key": row["canonical_key"],
                    "variant": row["variant"], "look_type": row["look_type"],
                    "source_form": row["source_form"],
                    "source_vendor": row["source_vendor"],
                    "source_author": row["source_author"],
                    "source_url": row["source_url"],
                    "license": row["license"],
                    "source_filename": row["source_filename"],
                    "source_sha256": row["source_sha256"],
                    "input_chain": _loads_or_none(row["input_chain_json"]),
                    "pipeline": _loads_or_none(row["pipeline_json"]),
                    "fit_summary": _loads_or_none(row["fit_summary_json"]),
                    "description": row["description"],
                }
            tags = [r["term"] for r in conn.execute(
                """SELECT t.term FROM look_tags lt JOIN taxonomy_terms t ON t.id = lt.term_id
                   WHERE lt.look_db_id = ?""", (look_db_id,)).fetchall()]
            base["tags"] = tags
            merged = {**base, **patch}
            merged.setdefault("look_id", row["look_id"])
            merged.setdefault("look_name", row["name"])
            terms = self._load_taxonomy(conn)
            norm = TAX.normalize_record(merged, {
                "id": row["look_id"], "name": row["name"],
                "recipe": _loads_or_none(row["recipe_json"]) or {},
            }, terms=terms)
            self._write_provenance(conn, look_db_id, norm)
        return self.get_look_metadata(look_db_id)

    def get_look_metadata(self, look_db_id: int) -> dict:
        with self._conn() as conn:
            meta = self._metadata_for_looks(conn, [look_db_id]).get(look_db_id, {})
            meta["look_db_id"] = look_db_id
            return meta

    def list_taxonomy(self, facet: str | None = None) -> list[dict]:
        with self._conn() as conn:
            terms = self._load_taxonomy(conn)
        if facet:
            terms = [t for t in terms if t["facet"] == facet]
        return terms

    @staticmethod
    def _pack_row(row: sqlite3.Row) -> dict:
        out = dict(row)
        raw_meta = out.pop("meta_json", None)
        if raw_meta:
            try:
                out["meta"] = json.loads(raw_meta)
            except json.JSONDecodeError:
                out["meta"] = None
        else:
            out["meta"] = None
        return out

    def list_packs(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT id, name, filename, version, entry_size, look_count, size,
                          md5, digest, source, created_at, meta_json
                   FROM packs ORDER BY id DESC"""
            ).fetchall()
            return [self._pack_row(r) for r in rows]

    def _pack_summary(self, conn: sqlite3.Connection, pack_id: int) -> dict:
        row = conn.execute(
            """SELECT id, name, filename, version, entry_size, look_count, size,
                      md5, digest, source, created_at, meta_json
               FROM packs WHERE id = ?""",
            (pack_id,),
        ).fetchone()
        if not row:
            raise StoreError("包不存在")
        return self._pack_row(row)

    def get_pack(self, pack_id: int) -> dict:
        with self._conn() as conn:
            pack = self._pack_summary(conn, pack_id)
            rows = conn.execute(
                """SELECT id, pack_id, slot, look_id, name, code, look_crc, revision,
                          grid_enabled, is_v2, contrast, highlights, shadows, saturation,
                          fade, strength10
                   FROM looks WHERE pack_id = ? ORDER BY slot""",
                (pack_id,),
            ).fetchall()
            looks = [dict(r) for r in rows]
            self._attach_metadata(conn, looks)
            pack["looks"] = looks
            return pack

    def delete_pack(self, pack_id: int) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM packs WHERE id = ?", (pack_id,))
            return cur.rowcount > 0

    def update_pack(self, pack_id: int, patch: dict) -> dict:
        """编辑素材库中的包显示名与文件名（不修改包内 Look 字节）。"""
        if not isinstance(patch, dict):
            raise StoreError("请求体必须是 JSON 对象")
        fields = {}
        if "name" in patch:
            name = str(patch.get("name") or "").strip()
            err = validate_library_pack_name(name)
            if err:
                raise StoreError(err)
            fields["name"] = name
        if "filename" in patch:
            filename = str(patch.get("filename") or "").strip()
            err = validate_library_filename(filename)
            if err:
                raise StoreError(err)
            fields["filename"] = filename
        if not fields:
            raise StoreError("没有可更新的字段")
        with self._conn() as conn:
            exists = conn.execute("SELECT id FROM packs WHERE id = ?", (pack_id,)).fetchone()
            if not exists:
                raise StoreError("包不存在")
            sets = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE packs SET {sets} WHERE id = ?", [*fields.values(), pack_id])
        return self.get_pack(pack_id)

    def update_look(self, look_db_id: int, patch: dict) -> dict:
        """编辑 Look 的名称 / Look ID，并重建所在包的条目字节以保持一致。"""
        if not isinstance(patch, dict):
            raise StoreError("请求体必须是 JSON 对象")
        with self._conn() as conn:
            row = conn.execute(
                """SELECT l.id, l.pack_id, l.slot, l.look_id, l.name, l.recipe_json,
                          p.version AS pack_version, p.meta_json AS pack_meta,
                          p.name AS pack_name, p.filename AS pack_filename
                   FROM looks l JOIN packs p ON p.id = l.pack_id WHERE l.id = ?""",
                (look_db_id,),
            ).fetchone()
            if not row:
                raise StoreError("Look 不存在")
            pack_id = row["pack_id"]
            old_id, old_name = row["look_id"], row["name"]
            new_name = old_name
            new_id = old_id
            if "name" in patch:
                new_name = str(patch.get("name") or "").strip()
                err = validate_look_name(new_name)
                if err:
                    raise StoreError(err)
            if "look_id" in patch:
                new_id = str(patch.get("look_id") or "").strip()
                err = validate_look_id(new_id)
                if err:
                    raise StoreError(err)
            if new_name == old_name and new_id == old_id:
                return {"look": self._get_look_conn(conn, look_db_id),
                        "pack": self._get_pack_conn(conn, pack_id)}
            rows = conn.execute(
                """SELECT id, slot, recipe_json FROM looks
                   WHERE pack_id = ? ORDER BY slot""", (pack_id,)).fetchall()
            recipes = []
            for r in rows:
                recipe = json.loads(r["recipe_json"])
                if r["id"] == look_db_id:
                    recipe = dict(recipe)
                    recipe["id"] = new_id
                    recipe["name"] = new_name
                recipes.append(recipe)
            try:
                raw = B.build_bundle(recipes, version=int(row["pack_version"]))
                info = B.parse_bundle(raw)
            except (B.BundleError, ValueError) as exc:
                raise StoreError(str(exc)) from exc
            dup = conn.execute(
                "SELECT id FROM packs WHERE md5 = ? AND id <> ?",
                (info["md5"], pack_id)).fetchone()
            if dup:
                raise StoreError("修改后包内容与素材库已有包重复")
            meta = None
            if row["pack_meta"]:
                try:
                    meta = json.loads(row["pack_meta"])
                except json.JSONDecodeError:
                    meta = None
            if isinstance(meta, dict):
                if meta.get("look_id") == old_id:
                    meta["look_id"] = new_id
                if meta.get("display_name") == old_name:
                    meta["display_name"] = new_name
                meta_json = json.dumps(meta, ensure_ascii=False)
            else:
                meta_json = row["pack_meta"]
            conn.execute(
                """UPDATE packs SET raw = ?, entry_size = ?, look_count = ?, size = ?,
                       md5 = ?, digest = ?, version = ?, meta_json = ? WHERE id = ?""",
                (sqlite3.Binary(raw), info["entry_size"], info["count"], info["size"],
                 info["md5"], info["digest"], info["version"], meta_json, pack_id))
            entry_by_slot = {e["slot"]: e for e in info["entries"]}
            for r in rows:
                ent = entry_by_slot[r["slot"]]
                conn.execute(
                    """UPDATE looks SET look_id = ?, name = ?, code = ?, look_crc = ?,
                           revision = ?, flags = ?, grid_enabled = ?, is_v2 = ?,
                           contrast = ?, highlights = ?, shadows = ?, saturation = ?,
                           fade = ?, strength10 = ?, matrix_json = ?, gamma96_json = ?,
                           grid_json = ?, coef24_json = ?, coef8_json = ?,
                           model_coef8_json = ?, entry_crc = ?, entry = ?, recipe_json = ?
                       WHERE id = ?""",
                    (ent["id"], ent["name"], ent["code"], ent["look_crc"],
                     ent["revision"], ent["flags"], int(ent["grid_enabled"]),
                     int(ent["is_v2"]), ent["contrast"], ent["highlights"],
                     ent["shadows"], ent["saturation"], ent["fade"], ent["strength10"],
                     json.dumps(ent["matrix"]), json.dumps(ent["gamma96"]),
                     json.dumps(ent["grid_1620"]),
                     json.dumps(ent["coef24"]) if ent["coef24"] is not None else None,
                     json.dumps(ent["coef8"]) if ent["coef8"] is not None else None,
                     json.dumps(ent["model_coef8"]), ent["entry_crc"],
                     sqlite3.Binary(ent["entry"]),
                     json.dumps(ent["recipe"], ensure_ascii=False), r["id"]))
            return {"look": self._get_look_conn(conn, look_db_id),
                    "pack": self._get_pack_conn(conn, pack_id)}

    def _attach_metadata(self, conn: sqlite3.Connection, looks: list[dict]) -> None:
        ids = [int(x["id"]) for x in looks if x.get("id") is not None]
        meta_map = self._metadata_for_looks(conn, ids)
        for item in looks:
            lid = int(item["id"])
            meta = meta_map.get(lid) or {}
            prov = meta.get("provenance")
            latest = meta.get("latest_evaluation")
            item["canonical_key"] = prov.get("canonical_key") if prov else ""
            item["brand"] = prov.get("brand") if prov else ""
            item["family"] = prov.get("family") if prov else ""
            item["variant"] = prov.get("variant") if prov else ""
            item["family_label"] = prov.get("family_label") if prov else ""
            item["family_label_zh"] = prov.get("family_label_zh") if prov else ""
            item["tags"] = meta.get("tags") or []
            item["eval_status"] = self._eval_status(item, meta)
            item["eval_score"] = latest.get("overall_score") if latest else None
            item["eval_verdict"] = latest.get("verdict") if latest else None
            item["provenance"] = prov

    @staticmethod
    def _eval_status(item: dict, meta: dict) -> str:
        evals = meta.get("evaluations") or []
        if not evals:
            return "missing"
        recipe = item.get("recipe")
        if isinstance(recipe, dict):
            try:
                from studio import taxonomy as TAX
                sha = TAX.subject_sha256(recipe)
                latest = evals[0]
                if latest.get("subject_sha256") and latest["subject_sha256"] != sha:
                    return "stale"
            except Exception:
                pass
        verdict = str(evals[0].get("verdict") or "").strip().lower()
        return verdict or "evaluated"

    def _get_pack_conn(self, conn: sqlite3.Connection, pack_id: int) -> dict:
        pack = self._pack_summary(conn, pack_id)
        rows = conn.execute(
            """SELECT id, pack_id, slot, look_id, name, code, look_crc, revision,
                      grid_enabled, is_v2, contrast, highlights, shadows, saturation,
                      fade, strength10
               FROM looks WHERE pack_id = ? ORDER BY slot""", (pack_id,)).fetchall()
        looks = [dict(r) for r in rows]
        self._attach_metadata(conn, looks)
        pack["looks"] = looks
        return pack

    def _get_look_conn(self, conn: sqlite3.Connection, look_id: int) -> dict:
        row = conn.execute(
            """SELECT l.*, p.name AS pack_name, p.version AS pack_version
               FROM looks l JOIN packs p ON p.id = l.pack_id WHERE l.id = ?""",
            (look_id,)).fetchone()
        if not row:
            raise StoreError("look 不存在")
        out = dict(row)
        for key in ("matrix_json", "gamma96_json", "grid_json", "coef24_json",
                    "coef8_json", "model_coef8_json", "recipe_json"):
            if out.get(key) is not None:
                out[key[:-5]] = json.loads(out[key])
        out["entry"] = bytes(out["entry"])
        meta = self._metadata_for_looks(conn, [look_id]).get(look_id, {})
        prov = meta.get("provenance")
        latest = meta.get("latest_evaluation")
        out["provenance"] = prov
        out["canonical_key"] = prov.get("canonical_key") if prov else ""
        out["brand"] = prov.get("brand") if prov else ""
        out["family"] = prov.get("family") if prov else ""
        out["variant"] = prov.get("variant") if prov else ""
        out["family_label"] = prov.get("family_label") if prov else ""
        out["family_label_zh"] = prov.get("family_label_zh") if prov else ""
        out["tags"] = meta.get("tags") or []
        out["evaluations"] = meta.get("evaluations") or []
        out["latest_evaluation"] = latest
        out["eval_status"] = self._eval_status(out, meta)
        out["eval_score"] = latest.get("overall_score") if latest else None
        out["eval_verdict"] = latest.get("verdict") if latest else None
        return out

    def get_pack_raw(self, pack_id: int) -> tuple[bytes, str]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT raw, filename FROM packs WHERE id = ?", (pack_id,)
            ).fetchone()
            if not row:
                raise StoreError("包不存在")
            return bytes(row["raw"]), row["filename"]

    # ---------------- look ----------------
    def list_looks(self, query: str = "", brand: str | None = None,
                   family: str | None = None, tag: str | None = None,
                   eval_status: str | None = None) -> list[dict]:
        sql = """SELECT l.id, l.pack_id, p.name AS pack_name, p.version AS pack_version,
                        l.slot, l.look_id, l.name, l.code, l.look_crc, l.revision,
                        l.grid_enabled, l.is_v2, l.contrast, l.highlights, l.shadows,
                        l.saturation, l.fade, l.strength10, l.recipe_json,
                        lp.canonical_key, tb.term AS brand_term,
                        tf.term AS family_term, tf.label_zh AS family_zh,
                        tf.label_en AS family_en, tf.description AS family_description
                 FROM looks l JOIN packs p ON p.id = l.pack_id
                 LEFT JOIN look_provenance lp ON lp.look_db_id = l.id
                 LEFT JOIN taxonomy_terms tb ON tb.id = lp.brand_term_id
                 LEFT JOIN taxonomy_terms tf ON tf.id = lp.family_term_id"""
        where: list[str] = []
        params: list = []
        if query:
            like = f"%{query}%"
            where.append("""(l.look_id LIKE ? OR l.name LIKE ? OR l.code LIKE ?
                            OR p.name LIKE ? OR lp.canonical_key LIKE ?)""")
            params += [like, like, like, like, like]
        if brand:
            where.append("(tb.term = ? OR tb.term = ? OR tb.label_en = ? OR tb.label_zh = ?)")
            from studio import taxonomy as TAX
            with self._conn() as conn:
                hit = TAX.resolve_term(self._load_taxonomy(conn), brand, "brand")
            bterm = hit["term"] if hit else brand
            params += [bterm, brand.lower(), brand, brand]
        if family:
            from studio import taxonomy as TAX
            with self._conn() as conn:
                hit = TAX.resolve_term(self._load_taxonomy(conn), family, "family")
            fterm = hit["term"] if hit else family
            where.append("(tf.term = ? OR tf.term LIKE ? OR lp.canonical_key LIKE ?)")
            params += [fterm, fterm + ".%", fterm + ".%"]
        if tag:
            from studio import taxonomy as TAX
            with self._conn() as conn:
                hit = TAX.resolve_term(self._load_taxonomy(conn), tag)
            tterm = hit["term"] if hit else tag
            where.append("""EXISTS (SELECT 1 FROM look_tags lt
                               JOIN taxonomy_terms tt ON tt.id = lt.term_id
                               WHERE lt.look_db_id = l.id
                                 AND (tt.term = ? OR tt.term LIKE ? OR tt.label_zh = ?))""")
            params += [tterm, tterm + ".%", tag]
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY p.id DESC, l.slot ASC"
        with self._conn() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            for r in rows:
                raw_recipe = r.pop("recipe_json", None)
                if raw_recipe:
                    try:
                        r["recipe"] = json.loads(raw_recipe)
                    except json.JSONDecodeError:
                        pass
            self._attach_metadata(conn, rows)
        for row in rows:
            row["brand"] = row.get("brand_term") or ""
            row["family"] = row.get("family_term") or ""
            row["family_label"] = row.get("family_en") or ""
            row["family_label_zh"] = row.get("family_zh") or ""
            row.pop("brand_term", None)
            row.pop("family_term", None)
            row.pop("family_en", None)
            row.pop("family_zh", None)
            row.pop("family_description", None)
            row.pop("canonical_key", None)
            row["canonical_key"] = (row.get("provenance") or {}).get("canonical_key") or ""
            prov = row.pop("provenance", None)
            row.pop("recipe", None)
            row["source_form"] = (prov or {}).get("source_form") or ""
            row["source_vendor"] = (prov or {}).get("source_vendor") or ""
        if eval_status:
            want = eval_status.strip().lower()
            rows = [r for r in rows if str(r.get("eval_status") or "").lower() == want]
        return rows

    def get_look(self, look_id: int) -> dict:
        with self._conn() as conn:
            return self._get_look_conn(conn, look_id)

    # ---------------- 组包 ----------------
    def build_pack(self, name: str, look_ids: list[int], version: int = 2) -> dict:
        if len(look_ids) < 1 or len(look_ids) > B.MAX_CAMERA_LOOKS:
            raise StoreError(f"需要选择 1..{B.MAX_CAMERA_LOOKS} 个 look")
        if len(set(look_ids)) != len(look_ids):
            raise StoreError("look_ids 中存在重复项")
        looks = [self.get_look(i) for i in look_ids]
        recipes = [look["recipe"] for look in looks]
        data = B.build_bundle(recipes, version=version)
        info = B.parse_bundle(data)  # 回读自检
        result = self.import_pack(data, name + ".bin", source="built")
        result["bundle"] = info
        return result


def validate_library_pack_name(name: str) -> str | None:
    """素材库显示名允许中文与空格，仅限制长度与控制字符。"""
    if not name:
        return "包名不能为空"
    if len(name) > 56:
        return "包名长度需为 1..56 字符"
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        return "包名不能包含控制字符"
    if "/" in name or "\\" in name:
        return "包名不能包含斜杠"
    return None


def validate_library_filename(filename: str) -> str | None:
    if not filename:
        return "文件名不能为空"
    if len(filename) > 120:
        return "文件名过长（最多 120 字符）"
    if not filename.lower().endswith(".bin"):
        return "文件名必须以 .bin 结尾"
    if filename.startswith("."):
        return "文件名不能以点开头"
    if any(ord(c) < 32 or ord(c) == 127 for c in filename):
        return "文件名不能包含控制字符"
    if any(c in '/\\:*?"<>|' for c in filename):
        return '文件名不能包含 / \\ : * ? " < > |'
    if not filename[:-4].strip():
        return "文件名主体不能为空"
    return None


def validate_look_name(name: str) -> str | None:
    if not name:
        return "Look 名称不能为空"
    if len(name.encode("utf-8")) > 63:
        return "Look 名称最多 63 字节（约 21 个中文字符）"
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        return "Look 名称不能包含控制字符"
    return None


def validate_look_id(look_id: str) -> str | None:
    if not look_id:
        return "Look ID 不能为空"
    if len(look_id.encode("utf-8")) > 31:
        return "Look ID 最多 31 字节"
    if any(ord(c) < 32 or ord(c) == 127 for c in look_id):
        return "Look ID 不能包含控制字符"
    return None


def validate_pack_name(name: str) -> str | None:
    """与相机 SD 包名规则一致；合法返回 None，否则返回原因。"""
    if not name:
        return "包名不能为空"
    if len(name) > 56:
        return "包名长度需为 1..56 字符"
    if not all(c.isascii() and (c.isalnum() or c in "._-") for c in name):
        return "包名只能包含字母、数字、点、下划线和连字符"
    if name.startswith(".") or name.endswith("."):
        return "包名不能以点开头或结尾"
    return None


def file_md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()
