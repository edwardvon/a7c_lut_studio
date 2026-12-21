"""ZVLOOK01（v1/v2）LUT 包的解析、校验、解包与打包。

格式权威实现见本项目 backend/look_schema.py（源自 a7c_custom_lut）；
短码规则与相机 lutmgr_store.c 的 zvc_make_look_code 保持一致。
"""
from __future__ import annotations

import hashlib
import importlib.util
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import look_schema as ls  # noqa: E402

ENTRY_SIZES = {1: ls.BUNDLE_ENTRY_SIZE, 2: ls.BUNDLE_ENTRY_SIZE_V2}
MAX_CAMERA_LOOKS = 18
MAX_BUNDLE_BYTES = 65536


class BundleError(ValueError):
    """包格式/校验错误，message 为可读原因。"""


def _load_grid_perm() -> tuple[int, ...]:
    path = HERE / "grid_perm.py"
    if not path.is_file():
        raise BundleError(f"找不到 405 网格置换表: {path}")
    spec = importlib.util.spec_from_file_location("_lut_studio_grid_perm", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    perm = tuple(int(v) for v in module.PERMUTATION)
    if len(perm) != 405 or sorted(perm) != list(range(405)):
        raise BundleError(f"grid_perm 表非法: {path}")
    return perm


GRID_PERMUTATION = _load_grid_perm()

# 与 lutmgr_store.c 的 k_code_exact 一致（大小写不敏感匹配）。
_CODE_EXACT = (
    ("zv1m2-st", "ST"), ("zv1m2-pt", "PT"), ("zv1m2-nt", "NT"),
    ("zv1m2-vv", "VV"), ("zv1m2-vv2", "VV2"), ("zv1m2-fl", "FL"),
    ("sony-fl2", "FL2"), ("sony-fl3", "FL3"), ("zv1m2-in", "IN"), ("zv1m2-sh", "SH"),
    ("fuji-provia", "PRV"), ("fuji-velvia", "VLV"), ("fuji-astia", "AST"),
    ("fuji-cc", "CC"), ("fuji-nc", "NC"), ("fuji-nn", "NN"),
    ("fuji-reala", "RLA"), ("fuji-pnhi", "PNH"), ("fuji-pnstd", "PNS"),
    ("fuji-eterna", "ETR"), ("fuji-ebb", "EBB"), ("fuji-acros", "ACR"),
    ("kodak-portra-160", "P160"), ("kodak-portra-400", "P400"), ("kodak-portra-800", "P800"),
    ("kodak-gold-200", "G200"), ("kodak-ektar-100", "E100"), ("kodak-ultramax-400", "U400"),
    ("kodak-colorplus-200", "C200"), ("kodak-ektachrome-e100", "EKT"), ("kodak-2383", "2383"),
    ("kodak-trix-400", "TX4"), ("kodak-tmax-100", "TM1"), ("kodak-tmax-400", "TM4"),
    ("kodak-tmax-p3200", "3200"), ("kodak-double-x", "XX"), ("cinestill-800t", "800T"),
    ("leica-m9-standard", "M9"), ("leica-m9-embedded", "M9E"),
    ("leica-m10r-standard", "M10R"), ("leica-m8-standard", "M8"),
    ("leica-dlux7-standard", "STD"), ("leica-dlux7-natural", "NAT"),
    ("leica-dlux7-portrait", "PRT"), ("leica-dlux7-vivid", "VVD"),
    ("leica-dlux7-scenery", "SCN"), ("leica-dlux7-mono", "BW"),
    ("leica-dlux7-mono-hc", "HC"), ("leica-dlux7-mono-hc-plus", "HC+"),
    ("ricoh-gr-pos", "POS"), ("ricoh-gr-neg", "NEG"),
    ("ricoh-gr-standard", "STD"), ("ricoh-gr-vivid", "VVD"),
    ("ricoh-gr-mono", "BW"), ("ricoh-gr-soft-mono", "SBW"),
)
_CODE_EXACT_MAP = {key: value for key, value in _CODE_EXACT}
_CODE_PREFIXES = (
    "zv1m2-", "sony-", "fuji-", "kodak-", "ricoh-gr-", "ricoh-",
    "leica-", "cinestill-", "agfa-", "ilford-", "nikon-", "canon-",
)


def make_look_code(look_id: str) -> str:
    """与相机 zvc_make_look_code 一致的 2-4 字符短码。"""
    if not look_id:
        return "LUT"
    low = look_id.lower()
    if low in _CODE_EXACT_MAP:
        return _CODE_EXACT_MAP[low]
    rest = look_id
    for prefix in _CODE_PREFIXES:
        if low.startswith(prefix):
            rest = look_id[len(prefix):]
            break
    buf = ""
    for ch in rest:
        c = ch.upper()
        if ("A" <= c <= "Z") or ("0" <= c <= "9") or c == "+":
            buf += c
            if len(buf) == 4:
                break
    return buf if len(buf) >= 2 else "LUT"


def _text_field(raw: bytes, limit: int, label: str) -> str:
    head = raw.split(b"\x00", 1)[0]
    if not head or len(head) > limit:
        raise BundleError(f"{label} 长度需为 1..{limit} 字节")
    try:
        return head.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BundleError(f"{label} 不是合法 UTF-8: {exc}") from exc


def unpack_entry(entry: bytes, version: int) -> dict:
    """把单条 entry 解成规范 recipe + 平台展示/渲染所需字段。"""
    size = ENTRY_SIZES.get(version)
    if size is None:
        raise BundleError(f"不支持的 version {version}")
    if len(entry) != size:
        raise BundleError(f"entry 长度 {len(entry)} != {size}")
    body, crc = entry[:-4], struct.unpack_from("<I", entry, size - 4)[0]
    if zlib.crc32(body) & 0xFFFFFFFF != crc:
        raise BundleError("entry CRC 校验失败")
    look_id = _text_field(body[0:32], 31, "id")
    name = _text_field(body[32:96], 63, "name")
    revision, flags = struct.unpack_from("<II", body, 96)
    if flags > 3:
        raise BundleError(f"flags 非法: {flags}")
    con, hlt, shd, sat, fade, str10 = struct.unpack_from("<bbbbBB", body, 104)
    grid_enabled = bool(flags & 1)
    is_v2 = bool(flags & 2)
    if is_v2 != (version == 2):
        raise BundleError(f"flags.is_v2={is_v2} 与包版本 {version} 不一致")
    recipe = {
        "schema": ls.SCHEMA_V2 if version == 2 else ls.SCHEMA,
        "id": look_id,
        "name": name,
        "revision": revision,
        "matrix": list(struct.unpack_from("<9h", body, 112)),
        "gamma96": list(struct.unpack_from("<96I", body, 148)),
        "grid_enabled": grid_enabled,
        "grid_1620": list(struct.unpack_from("<405I", body, 532)) if grid_enabled else [],
        "defaults": {
            "contrast": con,
            "highlights": hlt,
            "shadows": shd,
            "saturation": sat,
            "fade": fade,
            "strength10": str10,
        },
    }
    if version == 2:
        base_dev = struct.unpack_from("<8h", body, 2152)
        delta1 = struct.unpack_from("<8h", body, 2168)
        delta2 = struct.unpack_from("<8h", body, 2184)
        # 条目存设备域 base；recipe 是模型域，解码做 R_{-1}。
        recipe["coef24"] = ls._rot_model(list(base_dev)) + list(delta1) + list(delta2)
    else:
        recipe["coef"] = ls._rot_model(struct.unpack_from("<8h", body, 132))
    try:
        canonical = ls.validate_recipe(recipe)
        packed = ls.pack_recipe_entry(canonical)
    except ValueError as exc:
        raise BundleError(f"recipe 校验失败: {exc}") from exc
    if packed != entry:
        raise BundleError("entry 字节与规范打包结果不一致")

    if version == 2:
        rot_t = ls._rot_model(list(ls.REFERENCE_T))
        model_coef8 = [int(base) + int(t) for base, t in
                       zip(canonical["coef24"][:8], rot_t)]
    else:
        model_coef8 = [int(v) for v in canonical["coef"]]

    return {
        "recipe": canonical,
        "id": look_id,
        "name": name,
        "code": make_look_code(look_id),
        "look_crc": f"{zlib.crc32(entry[:32]) & 0xFFFFFFFF:08x}",
        "entry_crc": f"{crc:08x}",
        "revision": revision,
        "flags": flags,
        "grid_enabled": grid_enabled,
        "is_v2": is_v2,
        "contrast": con,
        "highlights": hlt,
        "shadows": shd,
        "saturation": sat,
        "fade": fade,
        "strength10": str10,
        "matrix": canonical["matrix"],
        "gamma96": canonical["gamma96"],
        "grid_1620": canonical["grid_1620"],
        "coef24": canonical.get("coef24"),
        "coef8": canonical.get("coef"),
        "model_coef8": model_coef8,
        "entry": entry,
    }


def parse_bundle(data: bytes) -> dict:
    """校验整个 ZVLOOK01 包并返回元数据与全部条目。"""
    if not isinstance(data, (bytes, bytearray)):
        raise BundleError("包数据必须是字节串")
    data = bytes(data)
    if len(data) < 24:
        raise BundleError("包过短（至少 24 字节）")
    magic, version, count, entry_size = struct.unpack_from("<8sIII", data, 0)
    if magic != ls.BUNDLE_MAGIC:
        raise BundleError("magic 不是 ZVLOOK01")
    if version not in ENTRY_SIZES:
        raise BundleError(f"不支持的包版本 {version}")
    if entry_size != ENTRY_SIZES[version]:
        raise BundleError(f"entry_size {entry_size} 与版本 {version} 不匹配")
    if not 1 <= count <= MAX_CAMERA_LOOKS:
        raise BundleError(f"look 数 {count} 超出 1..{MAX_CAMERA_LOOKS}")
    expected = 20 + count * entry_size + 4
    if len(data) != expected:
        raise BundleError(f"包长度 {len(data)} != {expected}")
    stored_crc = struct.unpack_from("<I", data, len(data) - 4)[0]
    if zlib.crc32(data[:-4]) & 0xFFFFFFFF != stored_crc:
        raise BundleError("整包 CRC32 校验失败")

    entries = []
    seen = {}
    for i in range(count):
        start = 20 + i * entry_size
        try:
            info = unpack_entry(data[start:start + entry_size], version)
        except BundleError as exc:
            raise BundleError(f"第 {i + 1} 槽: {exc}") from exc
        if info["id"] in seen:
            raise BundleError(f"look id 重复: {info['id']!r}（槽 {seen[info['id']]} 与 {i + 1}）")
        seen[info["id"]] = i + 1
        info["slot"] = i + 1
        entries.append(info)

    return {
        "version": version,
        "entry_size": entry_size,
        "count": count,
        "digest": f"{ls.bundle_digest(data):08x}",
        "md5": hashlib.md5(data).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "entries": entries,
    }


def recipe_to_v2(recipe: dict) -> dict:
    """把 v1 recipe 升级成 v2（base = coef - REFERENCE_T，Δ1=Δ2=0）。"""
    if recipe["schema"] == ls.SCHEMA_V2:
        return dict(recipe)
    ref = list(ls.REFERENCE_T)
    base = [int(c) - int(t) for c, t in zip(recipe["coef"], ref)]
    out = {
        "schema": ls.SCHEMA_V2,
        "id": recipe["id"],
        "name": recipe["name"],
        "revision": recipe["revision"],
        "matrix": list(recipe["matrix"]),
        "coef24": base + [0] * 16,
        "gamma96": list(recipe["gamma96"]),
        "grid_enabled": recipe["grid_enabled"],
        "grid_1620": list(recipe["grid_1620"]) if recipe["grid_enabled"] else [],
        "defaults": dict(recipe["defaults"]),
    }
    return out


def recipe_to_v1(recipe: dict) -> dict:
    """把 v2 recipe 降级为 v1（丢弃 coef24，模型域 coef8 还原到 coef）。"""
    if recipe.get("schema") == ls.SCHEMA:
        return dict(recipe)
    if recipe.get("schema") != ls.SCHEMA_V2:
        raise BundleError(f"不支持的 recipe schema: {recipe.get('schema')!r}")
    rot_t = ls._rot_model(list(ls.REFERENCE_T))
    coef = [int(b) + int(t) for b, t in zip(recipe["coef24"][:8], rot_t)]
    out = {
        "schema": ls.SCHEMA,
        "id": recipe["id"],
        "name": recipe["name"],
        "revision": recipe.get("revision", 1),
        "matrix": list(recipe["matrix"]),
        "coef": coef,
        "gamma96": list(recipe["gamma96"]),
        "grid_enabled": bool(recipe.get("grid_enabled", False)),
        "grid_1620": list(recipe.get("grid_1620") or []),
        "defaults": dict(recipe.get("defaults") or {}),
    }
    return out


def build_bundle(recipes: list[dict], version: int = 2) -> bytes:
    """把 1..18 条 recipe 按顺序打成 ZVLOOK01 包（默认 v2，version=1 兼容社区）。"""
    if version not in ENTRY_SIZES:
        raise BundleError(f"不支持的打包版本: {version}")
    if not 1 <= len(recipes) <= MAX_CAMERA_LOOKS:
        raise BundleError(f"需要选择 1..{MAX_CAMERA_LOOKS} 个 look")
    entries = []
    seen = set()
    for idx, recipe in enumerate(recipes, 1):
        try:
            if version == 2:
                target = recipe_to_v2(recipe)
            else:
                target = recipe_to_v1(recipe)
            canonical = ls.validate_recipe(target)
        except (ValueError, BundleError) as exc:
            raise BundleError(f"第 {idx} 个 look（{recipe.get('id')}）校验失败: {exc}") from exc
        if canonical["id"] in seen:
            raise BundleError(f"所选 look 中存在重复 id: {canonical['id']!r}")
        seen.add(canonical["id"])
        entries.append(ls.pack_recipe_entry(canonical))
    header = struct.pack(
        "<8sIII", ls.BUNDLE_MAGIC, version, len(entries), ENTRY_SIZES[version])
    body = header + b"".join(entries)
    return body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)


def export_bundle_v1(data: bytes) -> bytes:
    """把现有 v1/v2 包即时转换为 v1 兼容包（社区/旧插件用）。"""
    info = parse_bundle(data)
    return build_bundle([e["recipe"] for e in info["entries"]], version=1)
