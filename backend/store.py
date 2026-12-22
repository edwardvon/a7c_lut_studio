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
"""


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
                return {"duplicate": True, "pack": self._pack_summary(conn, row["id"])}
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
            return {"duplicate": False, "pack": self._pack_summary(conn, pack_id)}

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
            pack["looks"] = [dict(r) for r in rows]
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

    def _get_pack_conn(self, conn: sqlite3.Connection, pack_id: int) -> dict:
        pack = self._pack_summary(conn, pack_id)
        rows = conn.execute(
            """SELECT id, pack_id, slot, look_id, name, code, look_crc, revision,
                      grid_enabled, is_v2, contrast, highlights, shadows, saturation,
                      fade, strength10
               FROM looks WHERE pack_id = ? ORDER BY slot""", (pack_id,)).fetchall()
        pack["looks"] = [dict(r) for r in rows]
        return pack

    @staticmethod
    def _get_look_conn(conn: sqlite3.Connection, look_id: int) -> dict:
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
    def list_looks(self, query: str = "") -> list[dict]:
        sql = """SELECT l.id, l.pack_id, p.name AS pack_name, p.version AS pack_version,
                        l.slot, l.look_id, l.name, l.code, l.look_crc, l.revision,
                        l.grid_enabled, l.is_v2, l.contrast, l.highlights, l.shadows,
                        l.saturation, l.fade, l.strength10
                 FROM looks l JOIN packs p ON p.id = l.pack_id"""
        params: list = []
        if query:
            sql += """ WHERE l.look_id LIKE ? OR l.name LIKE ? OR l.code LIKE ?
                            OR p.name LIKE ?"""
            like = f"%{query}%"
            params = [like, like, like, like]
        sql += " ORDER BY p.id DESC, l.slot ASC"
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_look(self, look_id: int) -> dict:
        with self._conn() as conn:
            row = conn.execute(
                """SELECT l.*, p.name AS pack_name, p.version AS pack_version
                   FROM looks l JOIN packs p ON p.id = l.pack_id WHERE l.id = ?""",
                (look_id,),
            ).fetchone()
            if not row:
                raise StoreError("look 不存在")
            out = dict(row)
            for key in ("matrix_json", "gamma96_json", "grid_json", "coef24_json",
                        "coef8_json", "model_coef8_json", "recipe_json"):
                if out.get(key) is not None:
                    out[key[:-5]] = json.loads(out[key])
            out["entry"] = bytes(out["entry"])
            return out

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
