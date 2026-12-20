"""Gen-4 look recipe schema (zve10-look/1), validator and binary packer.

Shared with the ZV-E10 project and the .a7look / camera-look/2 contracts:
- strict field & range validation (3x3 matrix, 8 coefs, 96-pt monotonic 10-bit
  Gamma, optional 5x9x9 grid)
- SHA-256 recipe identity and CRC32 binary sealing (ZVLOOK01)
"""
import hashlib
import json
import struct
import zlib

SCHEMA = "zve10-look/1"
SCHEMA_V2 = "zve10-look/2"
BUNDLE_MAGIC = b"ZVLOOK01"
NUM_GAMMA = 96
NUM_GRID = 405
GRID_MASK = 0x007F7F7F
MAX_DYN_LOOKS = 24
BUNDLE_ENTRY_SIZE = 2156
BUNDLE_ENTRY_SIZE_V2 = 2204
# 三态端点范围：base / base+Δ1 / base+Δ2 叠加机身修正后仍须落在 int16 内。
# 前 4 项有符号（带 ±256 修正余量），后 4 项无符号（只能向下修正）。
COEF24_ENDPOINTS = [(-32640, 32640)] * 4 + [(-32768, 32512)] * 4
# 设备域参考向量（与 src/fl4_kmod/dyn_look.h 的 reference_t 一致，对 R_{+1} 不变）。
REFERENCE_T = [-32, -32, -32, -32, 128, 128, 128, 128]
# 设备域可写范围（与内核 stage 校验一致）：前 4 项有符号，后 4 项无符号。
COEF_DEVICE_RANGE = [(-256, 255)] * 4 + [(0, 255)] * 4


def _rot_dev(c):
    """模型域 coef -> 设备域 coef（R_{+1}，两个半区独立）。"""
    return [c[1], c[2], c[3], c[0], c[5], c[6], c[7], c[4]]


def _rot_model(d):
    """设备域 coef -> 模型域 coef（R_{+1} 的逆）。"""
    return [d[3], d[0], d[1], d[2], d[7], d[4], d[5], d[6]]


def validate_recipe(obj: dict) -> dict:
    schema = obj.get("schema")
    if schema not in (SCHEMA, SCHEMA_V2):
        raise ValueError(f"unsupported schema: {schema!r}")
    is_v2 = schema == SCHEMA_V2
    if is_v2 != ("coef24" in obj):
        raise ValueError("coef24 is required for zve10-look/2 and forbidden in zve10-look/1")
    look_id = obj.get("id")
    name = obj.get("name")
    if not isinstance(look_id, str) or not isinstance(name, str) or "\0" in look_id + name:
        raise ValueError("id and name must be strings without embedded NULs")
    look_id, name = look_id.strip(), name.strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in look_id + name):
        raise ValueError("id and name must not contain ASCII control characters")
    if not look_id or len(look_id.encode("utf-8")) > 31:
        raise ValueError("id must be 1..31 UTF-8 bytes")
    if not name or len(name.encode("utf-8")) > 63:
        raise ValueError("name must be 1..63 UTF-8 bytes")
    rev = obj.get("revision", 1)
    if type(rev) is not int or not 1 <= rev <= 0xFFFFFFFF:
        raise ValueError("revision must be a positive uint32")

    mat = obj.get("matrix")
    if not isinstance(mat, list) or len(mat) != 9 or not all(
            type(x) is int and -4096 <= x <= 4096 for x in mat):
        raise ValueError("matrix must be 9 int16 in [-4096, 4096]")

    if is_v2:
        coef24 = obj["coef24"]
        if not isinstance(coef24, list) or len(coef24) != 24 or not all(
                type(x) is int and -32768 <= x <= 32767 for x in coef24):
            raise ValueError(
                "coef24 must contain 24 signed int16 values in base/delta1/delta2 order")
        for i, base in enumerate(coef24[:8]):
            low, high = COEF24_ENDPOINTS[i]
            for label, value in (("base", base),
                                 ("base+delta1", base + coef24[8 + i]),
                                 ("base+delta2", base + coef24[16 + i])):
                if not low <= value <= high:
                    raise ValueError(
                        f"coef24 endpoint {i + 1} ({label}={value}) overflows "
                        f"[{low}, {high}] with camera correction")
        # 第二层：与内核 stage 校验对齐。条目存设备域 base = rot_dev(model base)，
        # 设备重建 effective = base_dev + REFERENCE_T 必须落在设备域可写范围内，
        # 否则整槽会被内核 -EINVAL 拒收，这里提前拦下。
        device = _rot_dev(coef24[:8])
        for i, (lo, hi) in enumerate(COEF_DEVICE_RANGE):
            value = device[i] + REFERENCE_T[i]
            if not lo <= value <= hi:
                raise ValueError(
                    f"coef24 device coef {i + 1} (effective={value}) out of "
                    f"[{lo}, {hi}] after reference_t")
    else:
        coef = obj.get("coef")
        if not isinstance(coef, list) or len(coef) != 8 or not all(
                type(x) is int and lo <= x <= hi
                for x, (lo, hi) in zip(coef, [(-256, 255)] * 4 + [(0, 255)] * 4)):
            raise ValueError("coef must contain four signed 9-bit and four unsigned 8-bit values")

    gamma = obj.get("gamma96")
    if not isinstance(gamma, list) or len(gamma) != NUM_GAMMA:
        raise ValueError("gamma96 must have 96 points")
    for i, v in enumerate(gamma):
        if type(v) is not int or not (0 <= v <= 1023):
            raise ValueError(f"gamma96[{i}]={v} out of [0, 1023]")
        if i > 0 and v < gamma[i - 1]:
            raise ValueError(f"gamma96 not monotonic at {i}: {v} < {gamma[i - 1]}")

    grid_enabled = obj.get("grid_enabled", False)
    if type(grid_enabled) is not bool:
        raise ValueError("grid_enabled must be a boolean")
    grid = obj.get("grid_1620", [])
    if grid_enabled:
        if not isinstance(grid, list) or len(grid) != NUM_GRID or not all(
                type(x) is int and x >= 0 and not x & ~GRID_MASK for x in grid):
            raise ValueError("grid_1620 must be 405 packed signed-7 triples with zero reserved bits")

    d = obj.get("defaults", {})
    if not isinstance(d, dict):
        raise ValueError("defaults must be an object")
    con, hlt, shd, fade, sat, str10 = (
        d.get(key, default) for key, default in (
            ("contrast", 0), ("highlights", 0), ("shadows", 0),
            ("fade", 0), ("saturation", 0), ("strength10", 10),
        )
    )
    if any(type(value) is not int for value in (con, hlt, shd, fade, sat, str10)):
        raise ValueError("adjustment defaults must be integers")
    if not (-9 <= con <= 9 and -9 <= hlt <= 9 and -9 <= shd <= 9 and -9 <= sat <= 9
            and 0 <= fade <= 9 and 1 <= str10 <= 10):
        raise ValueError("defaults out of Gen-4 ZV-1M2 range")

    canonical = {
        "schema": schema,
        "id": look_id,
        "name": name,
        "revision": rev,
        "matrix": mat,
        "gamma96": gamma,
        "grid_enabled": grid_enabled,
        "grid_1620": grid if grid_enabled else [],
        "defaults": {
            "contrast": con,
            "highlights": hlt,
            "shadows": shd,
            "fade": fade,
            "saturation": sat,
            "strength10": str10,
        },
    }
    if is_v2:
        canonical["coef24"] = coef24
    else:
        canonical["coef"] = coef
    payload_bytes = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    canonical["payload_sha256"] = hashlib.sha256(payload_bytes).hexdigest()
    return canonical


def format_zvelook(rec: dict) -> str:
    """Format a validated recipe cleanly (~13 lines, single-line arrays)."""
    lines = ["{"]
    items = list(rec.items())
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        lines.append(f'  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}{comma}')
    lines.append("}")
    return "\n".join(lines) + "\n"


def pack_recipe_entry(recipe: dict) -> bytes:
    """Pack a validated recipe into a v1 (2156 B) or v2 (2204 B) camera entry."""
    r = validate_recipe(recipe)
    is_v2 = r["schema"] == SCHEMA_V2
    id_b = r["id"].encode("utf-8")[:31].ljust(32, b"\x00")
    name_b = r["name"].encode("utf-8")[:63].ljust(64, b"\x00")
    d = r["defaults"]
    flags = (1 if r["grid_enabled"] else 0) | (2 if is_v2 else 0)
    hdr = struct.pack(
        "<32s64sIIbbbbBB2x",
        id_b, name_b, r["revision"], flags,
        d["contrast"], d["highlights"], d["shadows"], d["saturation"],
        d["fade"], d["strength10"],
    )
    mat_b = struct.pack("<9h2x", *r["matrix"])
    if is_v2:
        # v2 把 offset 132 的 8 项 coef 清零保留，24 项另放在 entry 尾部。
        coef_b = struct.pack("<8h", *([0] * 8))
    else:
        # A7C 运行期把 coef 两个半区各循环一位后应用（docs/30-色彩与训练/14 §6.9 实测：
        # 设备结果 coef[i] = bundle[(i-1)%4]，即 bundle 项 d_k 落到模型 m_{(k+1)%4}，
        # 半区独立）。.zvelook 里的 coef 是模型域语义，这里在「recipe → 设备条目」
        # 序列化边界做 R_{+1}（d[i] = c[(i+1)%4]），设备端才会复现模型域 c 的 look。
        # 离线渲染 / 训练链一律用模型域 coef，不得再加这一次旋转。
        coef_b = struct.pack("<8h", *_rot_dev(r["coef"]))
    gam_b = struct.pack("<96I", *r["gamma96"])
    grid_vals = r["grid_1620"] if r["grid_enabled"] else [0] * NUM_GRID
    grid_b = struct.pack("<405I", *grid_vals)
    body = hdr + mat_b + coef_b + gam_b + grid_b
    if is_v2:
        # 24 项按 base/delta1/delta2 排列。R_{+1} 只作用于 base（与 v1 相同），
        # Δ 组是机身域的增量，P2 标定后按原值写入（docs/30-色彩与训练/19 R8）。
        coef24 = r["coef24"]
        body += struct.pack("<24h", *_rot_dev(coef24[:8]) + list(coef24[8:]))
    crc = zlib.crc32(body) & 0xFFFFFFFF
    return body + struct.pack("<I", crc)


def pack_bundle(recipes: list[dict]) -> bytes:
    if not 1 <= len(recipes) <= MAX_DYN_LOOKS:
        raise ValueError(f"bundle requires 1..{MAX_DYN_LOOKS} recipes")
    validated = [validate_recipe(recipe) for recipe in recipes]
    if len({r["id"] for r in validated}) != len(validated):
        raise ValueError("duplicate look ID")
    is_v2 = validated[0]["schema"] == SCHEMA_V2
    if any((r["schema"] == SCHEMA_V2) != is_v2 for r in validated):
        raise ValueError("bundle cannot mix zve10-look/1 and zve10-look/2 recipes")
    version = 2 if is_v2 else 1
    entry_size = BUNDLE_ENTRY_SIZE_V2 if is_v2 else BUNDLE_ENTRY_SIZE
    entries = [pack_recipe_entry(r) for r in validated]
    hdr = struct.pack("<8sIII", BUNDLE_MAGIC, version, len(entries), entry_size)
    body = hdr + b"".join(entries)
    return body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)


def bundle_digest(bundle: bytes) -> int:
    """Catalog identity the camera derives for MATCH/COMMIT.

    The trailing CRC32 of a ``ZVLOOK01`` bundle is content independent: every
    entry ends with its own CRC32, so the CRC residue only depends on the
    header.  zvc_boot / load_looks / lut_view therefore derive the digest from
    the header fields plus each entry's stored CRC word (12 + 4*count bytes).
    """
    magic, version, count, entry_size = struct.unpack_from("<8sIII", bundle, 0)
    if magic != BUNDLE_MAGIC:
        raise ValueError("bad bundle magic")
    end = 20 + count * entry_size
    if len(bundle) != end + 4:
        raise ValueError(f"bundle is {len(bundle)} bytes, expected {end + 4}")
    data = bytearray(bundle[8:20])
    for i in range(count):
        stop = 20 + (i + 1) * entry_size
        data += bundle[stop - 4:stop]
    return zlib.crc32(data) & 0xFFFFFFFF


def unpack_recipe_entry(entry: bytes) -> dict:
    """Decode a v1 (2156 B) entry back to a model-domain .zvelook recipe.

    This is the structural inverse of :func:`pack_recipe_entry` for v1 and the
    input to the v1 -> v2 upgrade path.  The 8 coefs are un-rotated back to the
    model domain; the 405 grid words are already in physical order, so they are
    returned verbatim.
    """
    if len(entry) != BUNDLE_ENTRY_SIZE:
        raise ValueError(f"v1 entry is {len(entry)} bytes, expected {BUNDLE_ENTRY_SIZE}")
    body, crc = entry[:-4], struct.unpack_from("<I", entry, BUNDLE_ENTRY_SIZE - 4)[0]
    if zlib.crc32(body) & 0xFFFFFFFF != crc:
        raise ValueError("entry CRC mismatch")
    look_id, name_b, revision, flags = struct.unpack_from("<32s64sII", body, 0)
    con, hlt, shd, sat, fade, str10 = struct.unpack_from("<bbbbBB", body, 104)
    grid_enabled = bool(flags & 1)
    return {
        "schema": SCHEMA,
        "id": look_id.split(b"\x00")[0].decode("utf-8"),
        "name": name_b.split(b"\x00")[0].decode("utf-8"),
        "revision": revision,
        "matrix": list(struct.unpack_from("<9h", body, 112)),
        "coef": _rot_model(struct.unpack_from("<8h", body, 132)),
        "gamma96": list(struct.unpack_from("<96I", body, 148)),
        "grid_enabled": grid_enabled,
        "grid_1620": list(struct.unpack_from("<405I", body, 532)) if grid_enabled else [],
        "defaults": {
            "contrast": con, "highlights": hlt, "shadows": shd,
            "fade": fade, "saturation": sat, "strength10": str10,
        },
    }
