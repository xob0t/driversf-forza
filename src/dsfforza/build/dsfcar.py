"""The distributed car package, format 1: one zip per car (research/car-packages.md,
"Package format").

    <key>.dsfcar (zip, members at its root, nothing else)
      car.json      the manifest (below)
      car.sp        the installed form dsfcars.asi [archive] packages reads: an uncompressed
                    CHNK v3 or v4 of four root entries, the car's three VEHC (kinds 0, 1, 2: full
                    car, interior, clean exterior) and a VSCT of its three 28-byte records
      picture.dds   the garage picture: 512 x 256 DXT5, no mips (as gui.sp's car pictures)
      badge.png     the maker badge as the HUD and the maker list draw it (RGBA)
      plate.png     the model nameplate as the HUD draws it (RGBA)
      emblem.dds    the garage card emblem of the car's source (whatever the source is: the
                    format names no game): 412 x 292 DXT5 tile or legacy 512 x 256 canvas,
                    no mips. car_gui adapts tiles for plugins without hud.hires_emblem.

The manifest says what the car is and nothing the manager allocates: no model ID the game
will use, no glyph code, string ID, picture name or garage group. The model ID inside
car.sp is whatever the builder had (`car.model_id` says which); the manager installs car.sp
as it is and dsfcars.asi writes the listed ID into the data it serves. Images are optional: without one the manager leaves
that part as the host's (picture) or the game's own for the maker or model.

    {
      "format": "dsfforza-car", "format_version": 1,
      "key": "forza.fh1.BMW_M3E30_91",          # <source>.<game>.<media>, stable across versions
      "version": 3,                              # this package's version (higher replaces lower)
      "car": {"file": "car.sp", "sha256": "...", "model_id": 1, "host": 205, "sound_host": 205},
      "names": {"display": "BMW M3E30 (1991)", "make": "BMW", "model": "M3",
                "family": null, "year": 1991, "maker_group": "BMW"},
      "garage": {"speed": 0.48, "strength": 0.3, "drift": 0.65},
      "images": {"picture": "picture.dds", "badge": "badge.png", "plate": "plate.png",
                 "emblem": "emblem.dds"},
      "requires": ["archive.packages", "archive.ids"],
      "source": {"pipeline": "dsfforza", "game": "FH1", "media": "BMW_M3E30_91", "builder": "release v0.3.2"}
    }

    uv run dsff car_package pack --build out/build --media BMW_M3E30_91 --out out/packages
    uv run dsff car_package validate out/packages/forza.fh1.BMW_M3E30_91.dsfcar
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import struct
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path

from dsfforza.build import _fs, builder_version, car_compression
from dsfforza.formats import vehicle_spool
from dsfforza.formats.chnk import ENTRY, HEADER, Chunk, Entry, read_chunk
from dsfforza.formats.vehicles import VSCT_RECORD

FORMAT = "dsfforza-car"
FORMAT_VERSION = 1
MANIFEST = "car.json"
CAR = "car.sp"
PICTURE = "picture.dds"
BADGE = "badge.png"
PLATE = "plate.png"
# The garage card emblem texture, as gui_assets.build puts it in Fonts.fchunk
# (research/gui-assets.md, "Garage card emblem"): each package carries its source's emblem, so
# a package is self-contained. The format is source-neutral; this pipeline writes the FH1
# Forza Horizon lockup for FH1 cars and FM4's Forza Motorsport swoosh for FM4 cars.
EMBLEM = "emblem.dds"
MEMBERS = {MANIFEST, CAR, PICTURE, BADGE, PLATE, EMBLEM}
IMAGE_MEMBERS = {"picture": PICTURE, "badge": BADGE, "plate": PLATE, "emblem": EMBLEM}
SUFFIX = ".dsfcar"

# Capabilities a package can ask of dsfcars.asi; the plugin lists its own in its DLL
# (tools/asi/src/patch.h DSF_CAPABILITIES; car_manager.plugin_capabilities reads them).
# "archive.packages": [archive] packages, the loader of car.sp (research/car-packages.md).
# "archive.ids": the plugin writes the listed model ID into car.sp's data as it serves it, so
# car.sp holds its builder's ID ("Model ID in memory"). Packages from this pipeline need both.
# "archive.redirect_chain": the plugin's file redirect passes other files on to DSF Enhanced's
# (worldlod's map); no package needs it.
# "lua.packages": the plugin tells register.lua which packages it loaded (research/asi.md,
# "Telling Lua the plugin is there"); register.lua registers no package car without it.
# "archive.slots": [archive] vehicle_slots, more vehicle models at once than the vanilla 35
# (research/traffic.md, "The spool slot limit"); the car manager's traffic budget needs it.
# "lua.bootstrap": [lua] bootstrap, built-in Lua bootstrapper hooking OpenScriptLoader (0x005E7E04)
# so dsfcars.asi loads Common\UserLuaScripts\bootstrap.lua and logs print() without DriverNGHook.
# "archive.gui_pictures": [archive] pictures_list, virtual Install\gui.sp SPOI injection from per-car
# picture.dds files (tools/asi/src/gui_virtual.cpp) without writing dsfcars\generated\gui.sp.
# "locale.strings": [locale] strings_list, runtime ID:n lookup hook at 0x008352B0/00835320/008353A0
# (tools/asi/src/mod_locale.cpp) without copying Locale\<lang>\global.fchunk.
# "hud.fonts": [archive] glyphs_list, virtual media\Fonts.fchunk extra glyph pages and card emblem
# injection (tools/asi/src/font_virtual.cpp) without writing dsfcars\generated\Fonts.fchunk.
# "hud.multi_emblem": [hud] card_emblem + font_virtual multi-slot emblem atlas (up to 12 distinct
# garage card emblems simultaneously in the same maker carousel).
# "archive.lamp_shaders_v4": runtime injection of v4 lamp-optics GPCHs into SSIC
# (tools/asi/src/ssic_optics.cpp): LensMultiply/LensReflect (0xF024A011..0xF024A013),
# unsplit uniform-slot LampCover (0xF024A034..0xF024A035), opaque LampBacking
# (0xF024A036..0xF024A037), and translucent LampGlass (0xF024A038..0xF024A039).
# "archive.rear_hubs_v1" lets tagged type-1 rear uprights follow their wheels in the
# clean transform loop (tools/asi/src/mod_rear_hubs.cpp).
CAPABILITIES = {
    "archive.packages",
    "archive.ids",
    "archive.roster_2k",  # extended installed IDs only, never required by the builder ID
    "archive.redirect_chain",
    "lua.packages",
    "archive.slots",
    "lua.bootstrap",
    "archive.gui_pictures",
    "locale.strings",
    "hud.fonts",
    "hud.multi_emblem",
    "hud.hires_emblem",
    "archive.lamp_shaders_v4",
    "archive.lamp_shaders_v5",
    "archive.decal_shaders_v1",
    "archive.rear_hubs_v1",
    vehicle_spool.CAPABILITY,
    vehicle_spool.CAPABILITY_V2,
    car_compression.CAPABILITY,
    car_compression.CAPABILITY_V2,  # DSFZ v2 car.sp with Zstd (codec 2) and Zstd + F1 unfilter (codec 3)
    "archive.trim_shaders_v1",
    "archive.wheel_shaders_v1",
    "archive.cockpit_emboss_v1",
    "archive.dash_shaders_v1",
    "archive.dash_shaders_v2",
    "archive.dash_shaders_v3",
}
PIPELINE_REQUIRES = ["archive.packages", "archive.ids"]

KEY = re.compile(r"^[a-z0-9]+\.[a-z0-9]+\.[A-Za-z0-9_\-]+$")
TOP_KEYS = {"format", "format_version", "key", "version", "car", "names", "garage", "images", "requires", "source"}
CAR_KEYS = {"file", "sha256", "model_id", "host", "sound_host"}
NAME_KEYS = {"display", "make", "model", "family", "year", "maker_group"}
GARAGE_BAR_KEYS = {"speed", "strength", "drift"}  # vehicleStats Speed/Strength/Drift: HUD/garage stat bars, 0..1
GARAGE_STR_KEYS = (
    "cylinders",
    "drivetrain",
    "powerImperial",
    "powerMetric",
    "torqueImperial",
    "torqueMetric",
    "weightImperial",
    "weightMetric",
    "onlineGroup",
)
GARAGE_INT_KEYS = ("tier", "price")
GARAGE_KEYS = GARAGE_BAR_KEYS | set(GARAGE_STR_KEYS) | set(GARAGE_INT_KEYS)

# Limits from the game's data and the plugin:
VANILLA_IDS = 304  # vehicleStats IDs 0..303 are the game's (dsfcars.asi [garage]: added cars start at 304)
MAX_BASE_ID = 999  # FUN_005A7FC0 requests the interior and exterior as id + 1000 and id + 2000 (short)
# The slot buffer each kind's NONR is copied into: the vanilla dngvehicles.sp SSLP header
# (+0x08 + 4 * kind); dsfcars.asi leaves out a package whose NONR is larger (h_sslp_load).
NONR_LIMITS = (0x6D000, 0x1000, 0x1000)
VSCT_SIZE = 3 * VSCT_RECORD.size  # three 28-byte records


def _gui():
    from dsfforza.game import gui_assets

    return gui_assets


def image_limits() -> dict[str, tuple[int, int]]:
    """Largest width x height of each glyph image: what gui_assets fits them to. The
    vehicles_font cell is CELL wide; a badge is a logo fitted to BADGE_BOX or a text badge of
    CELL - 1 x TEXT_BADGE_H (badge_glyph); a plate is nameplate()'s 98 x 34. Packages made
    before BADGE_BOX carry logos fitted to a 58 square (LEGACY_BADGE_H), which stay valid."""
    g = _gui()
    return {BADGE: (g.CELL - 1, max(g.BADGE_BOX[1], g.TEXT_BADGE_H, LEGACY_BADGE_H)), PLATE: (98, 34)}


LEGACY_BADGE_H = 58  # the badge glyphs' square before gui_assets.BADGE_BOX (v0.2.0 packages)


def sha256(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


# --- reading the parts -----------------------------------------------------------------


def png_size(data: bytes) -> tuple[int, int, int, int]:
    """(width, height, bit depth, colour type) from a PNG's IHDR."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError("not a PNG")
    w, h, depth, colour = struct.unpack(">IIBB", data[16:26])
    return w, h, depth, colour


def dds_info(data: bytes) -> tuple[int, int, bytes, int]:
    """(width, height, FourCC, mip count) from a DDS header."""
    if data[:4] != b"DDS " or len(data) < 128:
        raise ValueError("not a DDS")
    h, w = struct.unpack_from("<II", data, 12)
    mips = struct.unpack_from("<I", data, 28)[0]
    return w, h, data[84:88], mips


def _extract_vsct_hosts(data: bytes | bytearray | memoryview, vsct) -> tuple[int, ...] | None:
    if vsct.size != VSCT_SIZE or vsct.offset < 0 or vsct.offset + VSCT_SIZE > len(data):
        return None
    return tuple(struct.unpack_from("<H", data, vsct.offset + k * VSCT_RECORD.size)[0] for k in range(3))


def _vsct_problems(
    data: bytes,
    vsct,
    host: int | None,
    *,
    model_id: int | None = None,
    vsct_hosts: tuple[int, ...] | None = None,
) -> list[str]:
    if vsct.size != VSCT_SIZE:
        return [f"{CAR}: VSCT is {vsct.size} bytes, not {VSCT_SIZE} (three records)"]
    if host is None:
        return []
    if vsct_hosts is not None:
        ids = set(vsct_hosts)
    else:
        ids = {struct.unpack_from("<H", data, vsct.offset + k * VSCT_RECORD.size)[0] for k in range(3)}
    allowed = {host} if model_id is None else {host, model_id}
    return (
        []
        if (len(ids) == 1 and ids <= allowed)
        else [f"{CAR}: VSCT records are for {sorted(ids)}, not the host {host}"]
    )


@dataclass(frozen=True)
class CarSpSummary:
    """Shallow single-pass summary of a `car.sp` CHNK (skips SBMC/VXCK/IXCK/TEXC/MARP)."""

    root: object | None
    parse_error: str | None
    version: int | None
    version_error: str | None
    vehc_children: tuple[list | None, ...]
    id_fields: tuple[tuple[str, int], ...]
    shader_uids: frozenset[bytes]
    needs_rear_hubs: bool
    buffer_capability: str | None = None
    compressed: bool = False
    compression_capability: str | None = None
    defined_uids: frozenset[bytes] | None = None
    sound_ids: frozenset[int] | None = None
    car_sp_sha256: str = ""
    vsct_hosts: tuple[int, ...] | None = None


def _parse_raw_chnk(mv: memoryview, base: int, limit: int) -> list[tuple[bytes, int, int]] | None:
    """Return `[(tag_bytes, abs_off, size), ...]` for an uncompressed CHNK at `[base, limit)`,
    or `None` if compressed, malformed, or any child extends past `limit`."""
    if base < 0 or base + HEADER.size > limit:
        return None
    magic, _, count, raw_ver = HEADER.unpack_from(mv, base)
    if magic != b"CHNK" or (raw_ver & 0x80000000):
        return None
    table_end = base + HEADER.size + count * ENTRY.size
    if table_end > limit:
        return None
    out: list[tuple[bytes, int, int]] = []
    pos = base + HEADER.size
    for _ in range(count):
        tag_b, rel_off, _ver, _nlen, _al, _res, size = ENTRY.unpack_from(mv, pos)
        pos += ENTRY.size
        abs_off = base + rel_off
        if abs_off < base or abs_off + size > limit:
            return None
        out.append((tag_b, abs_off, size))
    return out


def _scan_maco_shader_uids_mv(mv: memoryview, maco_off: int, maco_end: int, known: set[bytes], out: set[bytes]) -> bool:
    entries = _parse_raw_chnk(mv, maco_off, maco_end)
    if entries is None:
        return False
    for mtag, moff, msize in entries:
        if mtag != b"MARC":
            continue
        leaves = _parse_raw_chnk(mv, moff, moff + msize)
        if leaves is None:
            return False
        for ltag, loff, lsize in leaves:
            if ltag == b"MARH":
                if lsize >= 40 and loff + 40 <= len(mv):
                    uid = bytes(mv[loff + 16 : loff + 24])
                    if uid in known:
                        out.add(uid)
                break
    return True


def _scan_vehc_shader_uids_mv(mv: memoryview, vehc_off: int, vehc_end: int, known: set[bytes], out: set[bytes]) -> bool:
    """Direct-byte walk VEHC -> MDXN -> DRSP -> MACO -> MARC -> MARH; False on malformed/compressed."""
    top = _parse_raw_chnk(mv, vehc_off, vehc_end)
    if top is None:
        return False
    for ttag, toff, tsize in top:
        if ttag != b"MDXN":
            continue
        subs = _parse_raw_chnk(mv, toff, toff + tsize)
        if subs is None:
            return False
        for stag, soff, ssize in subs:
            if stag != b"DRSP":
                continue
            res = _parse_raw_chnk(mv, soff, soff + ssize)
            if res is None:
                return False
            for etag, eoff, esize in res:
                if etag == b"MACO" and not _scan_maco_shader_uids_mv(mv, eoff, eoff + esize, known, out):
                    return False
    return True


_ID_FIELDS_BYTES: dict[bytes, tuple[str, int]] = {}


def _id_fields_bytes() -> dict[bytes, tuple[str, int]]:
    if not _ID_FIELDS_BYTES:
        from dsfforza.build.clone_vehicle import ID_FIELDS

        _ID_FIELDS_BYTES.update({tag.encode("ascii"): (tag, at) for tag, at in ID_FIELDS.items()})
    return _ID_FIELDS_BYTES


def _walk_nonr_mv(
    mv: memoryview,
    base: int,
    limit: int,
    id_fields_b: dict[bytes, tuple[str, int]],
    found_ids: list[tuple[str, int]],
    upvh_mod,
) -> tuple[bool, bool]:
    """Recursively scan an uncompressed NONR subtree; returns `(needs_rear_hubs, ok)`."""
    entries = _parse_raw_chnk(mv, base, limit)
    if entries is None:
        return False, False
    needs_rear_hubs = False
    for tag_b, off, size in entries:
        end = off + size
        if size >= HEADER.size and mv[off : off + 4] == b"CHNK":
            sub_hubs, ok = _walk_nonr_mv(mv, off, end, id_fields_b, found_ids, upvh_mod)
            if not ok:
                return False, False
            if sub_hubs:
                needs_rear_hubs = True
            continue
        spec = id_fields_b.get(tag_b)
        if spec is not None:
            tag_s, at = spec
            if at + 4 <= size and off + at + 4 <= len(mv):
                found_ids.append((tag_s, struct.unpack_from("<I", mv, off + at)[0]))
        if tag_b == b"UPVH" and size >= 4 and mv[off : off + 4] == b"AWHF":
            try:
                hierarchy = upvh_mod.parse(bytes(mv[off:end]))
                if any(r.type == 1 and r.role in (157, 158) for r in hierarchy.records):
                    needs_rear_hubs = True
            except (ValueError, struct.error, IndexError):
                pass
    return needs_rear_hubs, True


def _scan_full_nonr_mv(mv: memoryview, vehc_off: int, vehc_end: int) -> tuple[tuple[tuple[str, int], ...], bool, bool]:
    """Direct-byte scan of VEHC 0's NONR subtree; returns `(found_ids, needs_rear_hubs, ok)`."""
    from dsfforza.formats import upvh

    top = _parse_raw_chnk(mv, vehc_off, vehc_end)
    if top is None:
        return (), False, False
    id_fields_b = _id_fields_bytes()
    found_ids: list[tuple[str, int]] = []
    needs_rear_hubs = False
    for tag_b, off, size in top:
        if tag_b == b"MDXN":
            continue
        if tag_b == b"NONR":
            sub_hubs, ok = _walk_nonr_mv(mv, off, off + size, id_fields_b, found_ids, upvh)
            if not ok:
                return (), False, False
            if sub_hubs:
                needs_rear_hubs = True
        else:
            spec = id_fields_b.get(tag_b)
            if spec is not None:
                tag_s, at = spec
                if at + 4 <= size and off + at + 4 <= len(mv):
                    found_ids.append((tag_s, struct.unpack_from("<I", mv, off + at)[0]))
    return tuple(found_ids), needs_rear_hubs, True


def _read_depth0_entries(stream: io.BytesIO, offset: int) -> list:
    try:
        return read_chunk(stream, offset, depth=0).entries
    except (ValueError, struct.error):
        return []


def _scan_maco_shaders_ref(
    stream: io.BytesIO, mv: memoryview, maco_off: int, known: set[bytes], out: set[bytes]
) -> None:
    for marc in _read_depth0_entries(stream, maco_off):
        if marc.tag != "MARC":
            continue
        for leaf in _read_depth0_entries(stream, marc.offset):
            if leaf.tag == "MARH":
                if leaf.size >= 40 and leaf.offset + 40 <= len(mv):
                    uid = bytes(mv[leaf.offset + 16 : leaf.offset + 24])
                    if uid in known:
                        out.add(uid)
                break


def _scan_vehc_shaders_ref(
    stream: io.BytesIO, mv: memoryview, vehc_off: int, known: set[bytes], out: set[bytes]
) -> None:
    """Exact shallow offset-based `read_chunk(..., depth=0)` fallback matching the original scanner
    (handles compressed flags and declared-size quirks such as MACO size < HEADER.size)."""
    for entry in _read_depth0_entries(stream, vehc_off):
        if entry.tag != "MDXN":
            continue
        for sub in _read_depth0_entries(stream, entry.offset):
            if sub.tag != "DRSP":
                continue
            for res in _read_depth0_entries(stream, sub.offset):
                if res.tag == "MACO":
                    _scan_maco_shaders_ref(stream, mv, res.offset, known, out)


def _scan_full_nonr_ref(stream: io.BytesIO, mv: memoryview, vehc_off: int) -> tuple[tuple[tuple[str, int], ...], bool]:
    """Reference `read_chunk` fallback for VEHC 0 NONR model-ID fields and rear hubs."""
    from dsfforza.build.clone_vehicle import ID_FIELDS
    from dsfforza.formats import chnk, upvh

    try:
        top = read_chunk(stream, vehc_off).entries
    except (ValueError, struct.error):
        return (), False
    found_ids: list[tuple[str, int]] = []
    needs_rear_hubs = False
    for entry in top:
        if entry.tag == "MDXN":
            continue
        for _path, sub in chnk.walk([entry]):
            if sub.is_chunk:
                continue
            at = ID_FIELDS.get(sub.tag)
            if at is not None and at + 4 <= sub.size and sub.offset + at + 4 <= len(mv):
                found_ids.append((sub.tag, struct.unpack_from("<I", mv, sub.offset + at)[0]))
            if sub.tag == "UPVH" and sub.size >= 4 and sub.offset + sub.size <= len(mv):
                raw = bytes(mv[sub.offset : sub.offset + sub.size])
                if raw[:4] == b"AWHF":
                    try:
                        hierarchy = upvh.parse(raw)
                        if any(r.type == 1 and r.role in (157, 158) for r in hierarchy.records):
                            needs_rear_hubs = True
                    except (ValueError, struct.error, IndexError):
                        pass
    return tuple(found_ids), needs_rear_hubs


def _inspect_dsfz(
    car_sp: bytes | bytearray | memoryview,
    known: set[bytes],
    *,
    collect_uids: bool = False,
    collect_sound_ids: bool = False,
    car_sha256: str | None = None,
) -> CarSpSummary:
    """Validate and inspect a DSFZ v1/v2 compressed `car.sp`."""
    digest = sha256(car_sp) if car_sha256 is None else car_sha256
    try:
        info = car_compression.parse_dsfz(car_sp)
        comp_cap = car_compression.capability_for_codec(info.codec, info.format_version)
        payloads = [car_compression.inflate_entry(car_sp, entry) for entry in info.entries]
    except ValueError as error:
        return CarSpSummary(
            None, str(error), None, None, (), (), frozenset(), False, compressed=True, car_sp_sha256=digest
        )

    synth_entries: list[Entry] = []
    vehc_children: list[list | None] = []
    shader_uids: set[bytes] = set()
    found_ids: tuple[tuple[str, int], ...] = ()
    needs_rear_hubs = False
    defined_uids_acc: set[bytes] | None = set() if collect_uids else None
    defined_uids_ok = collect_uids
    sound_ids_res: frozenset[int] | None = frozenset() if collect_sound_ids else None
    if collect_uids or collect_sound_ids:
        from dsfforza.build import car_manager as _cm
        from dsfforza.formats import upvh as _upvh

        uid_hdr_b = {tag.encode("ascii"): val for tag, val in _upvh._UID_HEADER_BYTES.items()} if collect_uids else None
    else:
        _cm = None
        uid_hdr_b = None

    for idx, (entry, payload) in enumerate(zip(info.entries, payloads, strict=True)):
        synth_entries.append(
            Entry(
                tag="VEHC",
                offset=0,
                size=entry.size,
                version=entry.version,
                align_log2=entry.align_log2,
                name=entry.name_raw.decode("ascii", "replace") if entry.name_raw else None,
                name_raw=entry.name_raw,
                reserved=entry.flag,
            )
        )
        with memoryview(payload) as pmv, io.BytesIO(payload) as pstream:
            kids: list | None = None
            try:
                kids = read_chunk(pstream, 0, depth=0).entries
            except (ValueError, struct.error):
                kids = None
            vehc_children.append(kids)
            if kids:
                if idx == 0:
                    found_ids, needs_rear_hubs, ok_nonr = _scan_full_nonr_mv(pmv, 0, entry.size)
                    if not ok_nonr:
                        found_ids, needs_rear_hubs = _scan_full_nonr_ref(pstream, pmv, 0)
                v_uids: set[bytes] = set()
                if _scan_vehc_shader_uids_mv(pmv, 0, entry.size, known, v_uids):
                    shader_uids |= v_uids
                else:
                    _scan_vehc_shaders_ref(pstream, pmv, 0, known, shader_uids)
            if (
                defined_uids_ok
                and defined_uids_acc is not None
                and _cm is not None
                and uid_hdr_b is not None
                and not _cm._vehc_bytes_uids(pmv, 0, entry.size, uid_hdr_b, defined_uids_acc)
            ):
                defined_uids_ok = False
            if collect_sound_ids and idx == 0 and _cm is not None:
                sound_ids_res = _cm._forza_sbak_ids(_cm._vehc_sbak_mv(pmv, 0, entry.size))

    final_uids: frozenset[bytes] | None = None
    if collect_uids:
        if defined_uids_ok and defined_uids_acc is not None:
            final_uids = frozenset(defined_uids_acc)
        elif _cm is not None:
            final_uids = _cm._stream_defined_uids(io.BytesIO(car_compression.decompress_car_sp(car_sp)))

    vsct_entry = Entry(tag="VSCT", offset=info.vsct_offset, size=info.vsct_size, version=0, align_log2=4, name=None)
    synth_entries.append(vsct_entry)
    root = Chunk(offset=0, total_size=len(car_sp), version=info.root_version, compressed=False, entries=synth_entries)
    return CarSpSummary(
        root=root,
        parse_error=None,
        version=info.root_version,
        buffer_capability=vehicle_spool.buffer_capability(info.peak_read),
        version_error=None,
        vehc_children=tuple(vehc_children),
        id_fields=found_ids,
        shader_uids=frozenset(shader_uids),
        needs_rear_hubs=needs_rear_hubs,
        compressed=True,
        compression_capability=comp_cap,
        defined_uids=final_uids,
        sound_ids=sound_ids_res,
        car_sp_sha256=digest,
        vsct_hosts=_extract_vsct_hosts(car_sp, vsct_entry),
    )


def compressed_summary_from_plain(
    plain_summary: CarSpSummary,
    car_sp: bytes | bytearray | memoryview,
    *,
    car_sha256: str | None = None,
) -> CarSpSummary:
    """Build a compressed `CarSpSummary` from an already-inspected plain summary + DSFZ bytes
    without re-inflating the three VEHC entries."""
    info = car_compression.parse_dsfz(car_sp)
    digest = sha256(car_sp) if car_sha256 is None else car_sha256
    synth_entries = [
        Entry(
            tag="VEHC",
            offset=0,
            size=entry.size,
            version=entry.version,
            align_log2=entry.align_log2,
            name=entry.name_raw.decode("ascii", "replace") if entry.name_raw else None,
            name_raw=entry.name_raw,
            reserved=entry.flag,
        )
        for entry in info.entries
    ]
    synth_entries.append(
        Entry(tag="VSCT", offset=info.vsct_offset, size=info.vsct_size, version=0, align_log2=4, name=None)
    )
    plain_entries = getattr(plain_summary.root, "entries", ())
    rebased_children: list[list | None] = []
    for idx, kids in enumerate(plain_summary.vehc_children):
        if kids is None:
            rebased_children.append(None)
            continue
        base_off = plain_entries[idx].offset if idx < len(plain_entries) else 0
        rebased_children.append([replace(c, offset=c.offset - base_off) for c in kids])
    root = Chunk(offset=0, total_size=len(car_sp), version=info.root_version, compressed=False, entries=synth_entries)
    return replace(
        plain_summary,
        root=root,
        version=info.root_version,
        buffer_capability=vehicle_spool.buffer_capability(info.peak_read),
        version_error=None,
        vehc_children=tuple(rebased_children),
        compressed=True,
        compression_capability=car_compression.capability_for_codec(info.codec, info.format_version),
        car_sp_sha256=digest,
    )


def _plain_vehc_inspect(stream, mv: memoryview, n_sp: int, idx: int, entry, known: set[bytes]):
    """Inspect one uncompressed VEHC entry; return (kids, found_ids, needs_rear_hubs, shader_uids)."""
    kids: list | None = None
    if entry.size >= HEADER.size and entry.offset + HEADER.size <= n_sp:
        try:
            kids = read_chunk(stream, entry.offset, depth=0).entries
        except (ValueError, struct.error):
            kids = None
    found_ids: tuple[tuple[str, int], ...] = ()
    needs_rear_hubs = False
    shader_uids: set[bytes] = set()
    v_end = entry.offset + entry.size
    if kids:
        if idx == 0:
            ok_nonr = False
            if v_end <= n_sp:
                found_ids, needs_rear_hubs, ok_nonr = _scan_full_nonr_mv(mv, entry.offset, v_end)
            if not ok_nonr:
                found_ids, needs_rear_hubs = _scan_full_nonr_ref(stream, mv, entry.offset)
        v_uids: set[bytes] = set()
        if v_end <= n_sp and _scan_vehc_shader_uids_mv(mv, entry.offset, v_end, known, v_uids):
            shader_uids |= v_uids
        else:
            _scan_vehc_shaders_ref(stream, mv, entry.offset, known, shader_uids)
    return kids, found_ids, needs_rear_hubs, shader_uids


def _plain_collect_extras(car_sp, mv: memoryview, n_sp: int, root, *, collect_uids: bool, collect_sound_ids: bool):
    """Optional single-pass UID and Wwise sound-ID extraction over uncompressed VEHC entries."""
    if not (collect_uids or collect_sound_ids):
        return None, None
    from dsfforza.build import car_manager as _cm
    from dsfforza.formats import upvh as _upvh

    uid_hdr_b = {tag.encode("ascii"): val for tag, val in _upvh._UID_HEADER_BYTES.items()} if collect_uids else None
    uids_acc: set[bytes] = set()
    uids_ok = collect_uids
    sound_ids_res: frozenset[int] | None = frozenset() if collect_sound_ids else None
    first_vehc_seen = False
    for entry in root.entries:
        if entry.tag != "VEHC":
            continue
        v_end = entry.offset + entry.size
        if (
            uids_ok
            and uid_hdr_b is not None
            and (v_end > n_sp or not _cm._vehc_bytes_uids(mv, entry.offset, v_end, uid_hdr_b, uids_acc))
        ):
            uids_ok = False
        if collect_sound_ids and not first_vehc_seen:
            first_vehc_seen = True
            sbak = (
                _cm._vehc_sbak_mv(mv, entry.offset, v_end)
                if v_end <= n_sp
                else _cm._stream_first_vehc_sbak(io.BytesIO(car_sp))
            )
            sound_ids_res = _cm._forza_sbak_ids(sbak)
    final_uids: frozenset[bytes] | None = None
    if collect_uids:
        final_uids = frozenset(uids_acc) if uids_ok else _cm._stream_defined_uids(io.BytesIO(car_sp))
    return final_uids, sound_ids_res


def _inspect_plain_car_sp(
    car_sp: bytes | bytearray | memoryview,
    known: set[bytes],
    *,
    collect_uids: bool = False,
    collect_sound_ids: bool = False,
    car_sha256: str | None = None,
) -> CarSpSummary:
    digest = sha256(car_sp) if car_sha256 is None else car_sha256
    with memoryview(car_sp) as mv, io.BytesIO(car_sp) as stream:
        n_sp = len(mv)
        try:
            root = read_chunk(stream, 0, depth=0)
        except (ValueError, struct.error) as error:
            return CarSpSummary(None, str(error), None, None, (), (), frozenset(), False, car_sp_sha256=digest)
        version: int | None = None
        buffer_capability = None
        version_error: str | None = None
        try:
            version, buffer_capability = _vehicle_version(mv, root)
        except ValueError as error:
            version_error = str(error)
        shader_uids: set[bytes] = set()
        vehc_children: list[list | None] = []
        found_ids: tuple[tuple[str, int], ...] = ()
        needs_rear_hubs = False
        for idx, entry in enumerate(root.entries):
            if entry.tag != "VEHC":
                if idx < 3:
                    vehc_children.append(None)
                continue
            kids, e_ids, e_hubs, e_sh = _plain_vehc_inspect(stream, mv, n_sp, idx, entry, known)
            if idx < 3:
                vehc_children.append(kids)
            if idx == 0:
                found_ids, needs_rear_hubs = e_ids, e_hubs
            shader_uids |= e_sh
        final_uids, sound_ids_res = _plain_collect_extras(
            car_sp, mv, n_sp, root, collect_uids=collect_uids, collect_sound_ids=collect_sound_ids
        )
        vsct_hosts = (
            _extract_vsct_hosts(mv, root.entries[3])
            if len(root.entries) == 4 and root.entries[3].tag == "VSCT"
            else None
        )
        return CarSpSummary(
            root=root,
            parse_error=None,
            version=version,
            buffer_capability=buffer_capability,
            version_error=version_error,
            vehc_children=tuple(vehc_children),
            id_fields=found_ids,
            shader_uids=frozenset(shader_uids),
            needs_rear_hubs=needs_rear_hubs,
            defined_uids=final_uids,
            sound_ids=sound_ids_res,
            car_sp_sha256=digest,
            vsct_hosts=vsct_hosts,
        )


def inspect_car_sp(
    car_sp: bytes | bytearray | memoryview,
    *,
    collect_uids: bool = False,
    collect_sound_ids: bool = False,
    car_sha256: str | None = None,
) -> CarSpSummary:
    """Shallow single-pass inspection of `car.sp` for reuse across `car_sp_problems`,
    `shader_requirements`, `_shader_problems`, `write`, and `validate`."""
    from dsfforza.convert import lamp_shaders

    known = lamp_shaders.ALL_GPCH_UIDS | lamp_shaders.RETIRED_GPCH_UIDS
    if car_compression.is_compressed(car_sp):
        return _inspect_dsfz(
            car_sp, known, collect_uids=collect_uids, collect_sound_ids=collect_sound_ids, car_sha256=car_sha256
        )
    return _inspect_plain_car_sp(
        car_sp, known, collect_uids=collect_uids, collect_sound_ids=collect_sound_ids, car_sha256=car_sha256
    )


def _vehc_problems(k: int, e, kids: list | None = None) -> list[str]:
    """A VEHC is a CHNK whose entries lie inside it; its NONR fits kind k's slot buffer."""
    children = e.children if kids is None else kids
    if not children:
        return [f"{CAR}: VEHC {k} is not a CHNK"]
    out = []
    for kid in children:
        if kid.offset + kid.size > e.offset + e.size:  # offsets are from the file's start
            out.append(f"{CAR}: VEHC {k}: {kid.tag} ends past the VEHC")
        if kid.tag == "NONR" and kid.size > NONR_LIMITS[k]:
            out.append(f"{CAR}: VEHC {k}: NONR {kid.size:#x} is larger than the slot buffer {NONR_LIMITS[k]:#x}")
    return out


def _model_id_problems_from_fields(
    found: list[tuple[str, int]] | tuple[tuple[str, int], ...], model_id: int | None, *, has_children: bool
) -> list[str]:
    from dsfforza.build.clone_vehicle import ID_FIELDS

    if model_id is None or not has_children:
        return []
    tags = sorted(tag for tag, _ in found)
    out = []
    if tags != sorted(ID_FIELDS):
        out.append(f"{CAR}: the full VEHC's model-ID fields are {tags}, not {sorted(ID_FIELDS)} once each")
    out += [f"{CAR}: {tag} holds model ID {v}, the manifest says {model_id}" for tag, v in found if v != model_id]
    return out


def _vehicle_version(data: bytes, root) -> tuple[int, str | None]:
    """Check pkg_open's storage contract against the actual outer table."""
    if root.compressed:
        raise ValueError("compressed (the loader reads it as stored)")
    peak = 0
    for i, entry in enumerate(root.entries):
        # read_chunk can return a short name slice at EOF.
        name_len = ENTRY.unpack_from(data, HEADER.size + i * ENTRY.size)[3]
        span = vehicle_spool.entry_span(entry, entry.size)
        if name_len != len(entry.name_raw) or entry.offset + span > len(data):
            raise ValueError(f"entry {i} ends past the file")
        if entry.tag == "VEHC":
            peak = max(peak, vehicle_spool.read_size(entry, entry.size))
    expected = vehicle_spool.root_version(peak)
    if root.version != expected:
        raise ValueError(f"CHNK version {root.version}, expected {expected} for VEHC read size {peak:#x}")
    return expected, vehicle_spool.buffer_capability(peak)


def car_sp_problems(
    data: bytes,
    model_id: int | None = None,
    host: int | None = None,
    *,
    summary: CarSpSummary | None = None,
) -> list[str]:
    """What is wrong with car.sp for dsfcars.asi's loader (pkg_open's checks, plus the
    model ID and the VSCT records' host)."""
    info = inspect_car_sp(data) if summary is None else summary
    if info.parse_error is not None or info.root is None:
        return [f"{CAR}: not a CHNK ({info.parse_error})"]
    if info.version_error is not None:
        return [f"{CAR}: {info.version_error}"]
    root = info.root
    out = []
    tags = [e.tag for e in root.entries]
    if tags != ["VEHC", "VEHC", "VEHC", "VSCT"]:
        return [*out, f"{CAR}: entries {tags}, not VEHC, VEHC, VEHC, VSCT"]
    out += _vsct_problems(data, root.entries[3], host, model_id=model_id, vsct_hosts=info.vsct_hosts)
    for k, e in enumerate(root.entries[:3]):
        kids = info.vehc_children[k] if k < len(info.vehc_children) else None
        out += _vehc_problems(k, e, kids)
    has_full_kids = bool(info.vehc_children and info.vehc_children[0])
    out += _model_id_problems_from_fields(info.id_fields, model_id, has_children=has_full_kids)
    out += _shader_problems(data, summary=info)
    return out


# --- the manifest ------------------------------------------------------------------------


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _unknown(where: str, obj: dict, known: set) -> list[str]:
    extra = set(obj) - known
    return (
        [f"{where}: unknown fields {sorted(extra)} (a package carries nothing the manager allocates)"] if extra else []
    )


def _head_problems(m: dict) -> list[str]:
    out = _unknown("manifest", m, TOP_KEYS)
    if m.get("format") != FORMAT:
        out.append(f"format is {m.get('format')!r}, not {FORMAT!r}")
    if m.get("format_version") != FORMAT_VERSION:
        out.append(f"format_version {m.get('format_version')!r}: this reader knows {FORMAT_VERSION}")
    if not isinstance(m.get("key"), str) or not KEY.match(m["key"]):
        out.append(f"key {m.get('key')!r} is not <source>.<game>.<name> (lower-case source and game)")
    if not _is_int(m.get("version")) or m["version"] < 1:
        out.append("version must be a whole number from 1")
    req = m.get("requires")
    if not isinstance(req, list) or "archive.packages" not in req or set(req) - CAPABILITIES:
        out.append(f"requires must list archive.packages (known: {sorted(CAPABILITIES)})")
    if "source" in m:
        src = m["source"]
        if not isinstance(src, dict):
            out.append("source must be an object")
        else:
            if "builder" in src and (not isinstance(src["builder"], str) or not src["builder"].strip()):
                out.append("source.builder must be a non-empty string")
            if "plate_source" in src and src["plate_source"] not in ("vanilla", "emblem", "text"):
                out.append("source.plate_source must be vanilla, emblem or text")
    return out


def _car_problems(car) -> list[str]:
    if not isinstance(car, dict):
        return ["car is missing"]
    out = _unknown("car", car, CAR_KEYS)
    if car.get("file") != CAR:
        out.append(f"car.file must be {CAR!r}")
    if not isinstance(car.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", car["sha256"]):
        out.append("car.sha256 must be the file's SHA-256 (64 lower-case hex digits)")
    if not _is_int(car.get("model_id")) or not 1 <= car["model_id"] <= MAX_BASE_ID:
        out.append(f"car.model_id must be 1..{MAX_BASE_ID} (the ID car.sp holds)")
    if "host" not in car:
        out.append("car.host is missing (the vanilla car whose VSCT records and vehicleStats it copies)")
    for field in ("host", "sound_host"):
        if field in car and (not _is_int(car[field]) or not 0 <= car[field] < VANILLA_IDS):
            out.append(f"car.{field} must be a vanilla model ID (0..{VANILLA_IDS - 1})")
    return out


def _names_problems(names) -> list[str]:
    if not isinstance(names, dict):
        return ["names is missing"]
    out = _unknown("names", names, NAME_KEYS)
    for field in ("display", "make", "model", "maker_group"):
        if not isinstance(names.get(field), str) or not names[field].strip():
            out.append(f"names.{field} must be a non-empty string")
    if names.get("family") is not None and not isinstance(names["family"], str):
        out.append("names.family must be a string or null")
    if names.get("year") is not None and not _is_int(names["year"]):
        out.append("names.year must be a whole number or null")
    return out


def _garage_images_problems(m: dict) -> list[str]:
    out = []
    garage = m.get("garage", {})
    if not isinstance(garage, dict) or set(garage) - GARAGE_KEYS:
        out.append(f"garage holds only {sorted(GARAGE_KEYS)}")
    else:
        for k, v in garage.items():
            if k in GARAGE_BAR_KEYS:
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                    out.append(f"garage.{k} must be a number from 0 to 1")
            elif k in GARAGE_STR_KEYS:
                if not isinstance(v, str) or not v.strip():
                    out.append(f"garage.{k} must be a non-empty string")
            elif k == "tier":
                if not _is_int(v) or not 1 <= v <= 5:
                    out.append("garage.tier must be an integer from 1 to 5")
            elif k == "price" and (not _is_int(v) or v < 0):
                out.append("garage.price must be a non-negative integer")
    images = m.get("images", {})
    want = IMAGE_MEMBERS
    if not isinstance(images, dict) or any(images.get(k) != want.get(k) for k in images):
        out.append(f"images maps picture/badge/plate/emblem to {sorted(want.values())}")
    return out


def manifest_problems(m) -> list[str]:
    """What is wrong with a manifest (its own fields; the files are checked in validate)."""
    if not isinstance(m, dict):
        return ["the manifest is not a JSON object"]
    return (
        _head_problems(m) + _car_problems(m.get("car")) + _names_problems(m.get("names")) + _garage_images_problems(m)
    )


# --- writing and checking a package --------------------------------------------------------


def write(
    out: Path,
    manifest: dict,
    car_sp: bytes | bytearray | memoryview,
    images: dict[str, bytes],
    *,
    summary: CarSpSummary | None = None,
    car_sha256: str | None = None,
    pkg_sha256_out: list[str] | None = None,
) -> Path:
    """Write a package: the manifest (car.sha256 set from car_sp, images from what is given),
    car.sp and the images ({member name: bytes}). Stored, not deflated: car.sp is mostly
    compressed textures and the picture is DXT5. Returns the path."""
    manifest = dict(manifest)
    car_section = dict(manifest["car"]) if isinstance(manifest.get("car"), dict) else {}
    car_section["file"] = CAR
    car_section["sha256"] = sha256(car_sp) if car_sha256 is None else car_sha256
    manifest["car"] = car_section
    manifest["images"] = {k: v for k, v in IMAGE_MEMBERS.items() if v in images}
    problems = manifest_problems(manifest)
    checked_summary = summary if summary is not None and summary.car_sp_sha256 == car_section["sha256"] else None
    problems += _shader_problems(car_sp, manifest.get("requires"), summary=checked_summary)
    if problems:
        raise ValueError("; ".join(problems))
    out.parent.mkdir(parents=True, exist_ok=True)
    temp = out.with_name(out.name + ".tmp")
    if pkg_sha256_out is not None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            z.writestr(MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
            z.writestr(CAR, car_sp)
            for name in sorted(images):
                comp = zipfile.ZIP_DEFLATED if name == EMBLEM else zipfile.ZIP_STORED
                z.writestr(name, images[name], compress_type=comp)
        with buf.getbuffer() as mv:
            pkg_sha256_out.append(hashlib.sha256(mv).hexdigest())
            temp.write_bytes(mv)
    else:
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_STORED) as z:
            z.writestr(MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
            z.writestr(CAR, car_sp)
            for name in sorted(images):
                comp = zipfile.ZIP_DEFLATED if name == EMBLEM else zipfile.ZIP_STORED
                z.writestr(name, images[name], compress_type=comp)
    temp.replace(out)
    return out


def _glyph_problems(member: str, data: bytes, *, vanilla: bool = False) -> list[str]:
    try:
        w, h, depth, colour = png_size(data)
    except (ValueError, struct.error) as error:
        return [f"{member}: {error}"]
    out = []
    if depth != 8 or colour != 6:
        out.append(f"{member}: 8-bit RGBA expected (depth {depth}, colour type {colour})")
    mw, mh = image_limits()[member]
    if vanilla and member == PLATE:
        # vehicles_font's 141 original FNTD rectangles (research/gui-assets.md,
        # "Nameplate transport"). These use the stock code, never a new cell.
        mw, mh = 100, 47
    if not (0 < w <= mw and 0 < h <= mh):
        out.append(f"{member}: {w} x {h}, larger than the glyph's {mw} x {mh}")
    return out


def _picture_problems(data: bytes) -> list[str]:
    try:
        w, h, fourcc, _ = dds_info(data)
    except (ValueError, struct.error) as error:
        return [f"{PICTURE}: {error}"]
    if (w, h) != _gui().PICTURE_SIZE or fourcc != b"DXT5":
        return [f"{PICTURE}: {w} x {h} {fourcc!r}, not 512 x 256 DXT5 (gui.sp's car pictures)"]
    return []


def emblem_problems(data: bytes) -> list[str]:
    """A package's emblem texture: either a compact high-res single-slot tile (412 x 292 DXT5,
    1 mip, 120,432 B) or a legacy 512 x 256 DXT5 full-atlas canvas (1 mip, 131,200 B)."""
    try:
        w, h, fourcc, mips = dds_info(data)
    except (ValueError, struct.error) as error:
        return [f"{EMBLEM}: {error}"]
    g = _gui()
    valid_sizes = (getattr(g, "EMBLEM_TILE_SIZE", (412, 292)), g.CARD_ATLAS_SIZE)
    if (w, h) not in valid_sizes or fourcc != b"DXT5" or mips > 1 or len(data) != 128 + w * h:
        return [f"{EMBLEM}: {w} x {h} {fourcc!r}, {len(data)} bytes, not one level of 412 x 292 or 512 x 256 DXT5"]
    return []


def _member_problems(
    z: zipfile.ZipFile,
    names: list[str],
    manifest: dict,
    *,
    loaded: dict | None = None,
    collect_ids: bool = False,
    summary: CarSpSummary | None = None,
) -> list[str]:
    """car.sp against the manifest, and each image the manifest names."""
    out = []
    car = manifest.get("car")
    data = z.read(CAR)
    if loaded is not None:
        loaded["car_sp"] = data
    actual_sha = sha256(data)
    use_summary = (
        summary is not None
        and bool(summary.car_sp_sha256)
        and summary.car_sp_sha256 == actual_sha
        and (not collect_ids or (summary.defined_uids is not None and summary.sound_ids is not None))
    )
    info = (
        summary
        if use_summary
        else inspect_car_sp(data, collect_uids=collect_ids, collect_sound_ids=collect_ids, car_sha256=actual_sha)
    )
    if loaded is not None and collect_ids:
        loaded["uids"] = info.defined_uids
        loaded["sound_ids"] = info.sound_ids
    if isinstance(car, dict):
        if car.get("sha256") != actual_sha:
            out.append(f"{CAR}: SHA-256 differs from the manifest's")
        mid = car.get("model_id") if _is_int(car.get("model_id")) else None
        host = car.get("host") if _is_int(car.get("host")) else None
        out += car_sp_problems(data, mid, host, summary=info)
    out += _shader_problems(data, manifest.get("requires"), include_retired=not isinstance(car, dict), summary=info)
    images = manifest.get("images", {})
    listed = set(images.values()) if isinstance(images, dict) else set()
    out += [f"images names {m}, which the zip doesn't hold" for m in sorted(listed) if m not in names]
    out += [f"{m} is in the zip but not in images" for m in IMAGE_MEMBERS.values() if m in names and m not in listed]
    loaded_images = loaded["images"] if loaded is not None else None
    for member in (BADGE, PLATE):
        if member in names:
            raw = z.read(member)
            if loaded_images is not None and member in listed:
                loaded_images[member] = raw
            source = manifest.get("source")
            vanilla = isinstance(source, dict) and source.get("plate_source") == "vanilla"
            out += _glyph_problems(member, raw, vanilla=vanilla)
    if PICTURE in names:
        raw = z.read(PICTURE)
        if loaded_images is not None and PICTURE in listed:
            loaded_images[PICTURE] = raw
        out += _picture_problems(raw)
    if EMBLEM in names:
        raw = z.read(EMBLEM)
        if loaded_images is not None and EMBLEM in listed:
            loaded_images[EMBLEM] = raw
        out += emblem_problems(raw)
    return out


def _validate_open(
    path: Path,
    *,
    collect: bool = False,
    collect_ids: bool = False,
    summary: CarSpSummary | None = None,
) -> tuple[list[str], dict | None, bytes | None, dict[str, bytes], frozenset[bytes] | None, frozenset[int] | None]:
    try:
        z = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as error:
        return [f"not a zip ({error})"], None, None, {}, None, None
    with z:
        names = z.namelist()
        out = [f"unexpected member {n!r}" for n in names if n not in MEMBERS]
        if len(set(names)) != len(names):
            out.append("a member is stored twice")
        if MANIFEST not in names or CAR not in names:
            return [*out, f"{MANIFEST} and {CAR} are required"], None, None, {}, None, None
        try:
            manifest = json.loads(z.read(MANIFEST).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            return [*out, f"{MANIFEST}: {error}"], None, None, {}, None, None
        out += manifest_problems(manifest)
        loaded: dict | None = {"car_sp": None, "images": {}, "uids": None, "sound_ids": None} if collect else None
        if isinstance(manifest, dict):
            out += _member_problems(z, names, manifest, loaded=loaded, collect_ids=collect_ids, summary=summary)
    if loaded is not None and isinstance(manifest, dict):
        return out, manifest, loaded["car_sp"], loaded["images"], loaded["uids"], loaded["sound_ids"]
    return out, None, None, {}, None, None


def validate(path: Path, *, summary: CarSpSummary | None = None) -> list[str]:
    """Everything wrong with a package; empty when the manager may install it."""
    return _validate_open(path, collect=False, summary=summary)[0]


def requires_of(path: Path) -> set[str]:
    """The capabilities a package's manifest asks for, read without checking the rest (a
    first look before anything is installed; read() checks the whole package). Empty when
    the manifest can't be read."""
    try:
        with zipfile.ZipFile(path) as z:
            req = json.loads(z.read(MANIFEST).decode("utf-8")).get("requires")
            if not isinstance(req, list):
                return set()
            out = {r for r in req if isinstance(r, str)}
            try:
                with z.open(CAR) as sp:
                    hdr = sp.read(12)
            except (KeyError, OSError, zipfile.BadZipFile):
                hdr = b""
            if len(hdr) == 12 and hdr[:4] == car_compression.MAGIC_DSFZ:
                fmt_ver, codec = struct.unpack_from("<II", hdr, 4)
                if fmt_ver == car_compression.FORMAT_VERSION_V2 or codec in (
                    car_compression.CODEC_ZSTD,
                    car_compression.CODEC_ZSTD_F1,
                ):
                    out.add(car_compression.CAPABILITY_V2)
    except (OSError, KeyError, ValueError, AttributeError, zipfile.BadZipFile):
        return set()
    return out


def read(path: Path, *, summary: CarSpSummary | None = None) -> tuple[dict, bytes, dict[str, bytes]]:
    """(manifest, car.sp, {image member: bytes}) of a valid package; ValueError otherwise."""
    problems, manifest, car_sp, images, _uids, _sids = _validate_open(path, collect=True, summary=summary)
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    assert manifest is not None and car_sp is not None
    return manifest, car_sp, images


def read_for_install(
    path: Path,
    *,
    summary: CarSpSummary | None = None,
) -> tuple[dict, bytes, dict[str, bytes], frozenset[bytes] | None, frozenset[int] | None]:
    """Validate and read a package, extracting resource/MODL UIDs and Wwise sound IDs in the
    same single DSFZ inflate pass (or reusing a pre-validated `CarSpSummary`)."""
    problems, manifest, car_sp, images, uids, sids = _validate_open(
        path, collect=True, collect_ids=True, summary=summary
    )
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    assert manifest is not None and car_sp is not None
    return manifest, car_sp, images, uids, sids


# --- from a port_batch build ------------------------------------------------------------------


def builder_of(manifest: dict | None) -> str | None:
    """The converter builder version recorded in a manifest's source.builder, or None."""
    if not isinstance(manifest, dict):
        return None
    src = manifest.get("source")
    if not isinstance(src, dict):
        return None
    value = src.get("builder")
    return value if isinstance(value, str) and value.strip() else None


def key_of(game: str, media: str) -> str:
    return f"forza.{game.lower()}.{media}"


def _png_bytes(image) -> bytes:
    from dsfforza.formats import xds

    return xds.png_bytes(image.w, image.h, bytearray(image.px))


def _build_images_index(build: Path) -> dict[str, Path]:
    """Map of pack/pack.json `"images"` keys -> cached image file paths (read on demand)."""
    from dsfforza.build import pack_reuse

    record = _fs.read_json(build / pack_reuse.FOLDER / pack_reuse.RECORD)
    if not isinstance(record, dict):
        return {}
    folder = build / pack_reuse.FOLDER / pack_reuse.IMAGES
    return {key: folder / name for key, name in record.get("images", {}).items()}


def _load_cached_image(gui, path: Path):
    from dsfforza.build import pack_reuse

    try:
        return pack_reuse.unpack_image(gui.Image, path.read_bytes())
    except (OSError, ValueError):
        return None


def _feature_require_problems(info: CarSpSummary, requires) -> list[str]:
    from dsfforza.convert.forza2dsf import hubs

    req = set(requires) if isinstance(requires, list) else set()
    out: list[str] = []
    if info.parse_error is not None:
        out.append(f"{CAR}: {info.parse_error}")
    elif info.version_error is not None:
        out.append(f"{CAR}: {info.version_error}")
    elif info.buffer_capability and info.buffer_capability not in req:
        out.append(f"{CAR}: extended vehicle reads require '{info.buffer_capability}' in manifest.requires")
    comp_cap = info.compression_capability or (car_compression.CAPABILITY if info.compressed else None)
    if comp_cap and comp_cap not in req:
        out.append(f"{CAR}: compressed car.sp requires '{comp_cap}' in manifest.requires")
    if info.needs_rear_hubs and hubs.CAPABILITY not in req:
        out.append(f"{CAR}: rear hubs require '{hubs.CAPABILITY}' in manifest.requires")
    return out


def _shader_problems(
    car_sp: bytes,
    requires=None,
    *,
    include_retired: bool = True,
    summary: CarSpSummary | None = None,
) -> list[str]:
    """Validate the runtime features used by the car.

    - Retired v1 (0xF024A001..05), v2 cover (0xF024A014..15), and v3 cover (0xF024A024..25) UIDs
      are always rejected.
    - Active lamp-optics GPCH UIDs (0xF024A011..13, 0xF024A034..39) require
      `archive.lamp_shaders_v4` in `manifest.requires`.
    - Decal colour and depth passes require `archive.decal_shaders_v1` independently.
    - Native exterior trim colour passes require `archive.trim_shaders_v1`.
    - Live dashboard colour passes require the matching dashboard shader.
    - Type-1 rear hub records require `archive.rear_hubs_v1`, including after ID remapping.
    - Extended reads require the v4 root and a buffer capability covering the largest read.
    - Compressed DSFZ packages require `archive.compressed_packages` (v1) or
      `archive.compressed_packages_v2` (v2 Zstd / Zstd+F1).
    """
    from dsfforza.convert import dash_shader, decal_shaders, lamp_shaders, wheel_shaders

    info = inspect_car_sp(car_sp) if summary is None else summary
    uids = info.shader_uids
    out: list[str] = _feature_require_problems(info, requires) if requires is not None else []
    if include_retired:
        retired = sorted(uids & lamp_shaders.RETIRED_GPCH_UIDS)
        if retired:
            out.append(
                f"{CAR}: references retired lamp-optics GPCH UID(s) {', '.join(u.hex() for u in retired)}; "
                "rebuild the car before packaging"
            )
    if (
        requires is not None
        and uids.intersection(decal_shaders.UIDS.values())
        and (not isinstance(requires, list) or decal_shaders.CAPABILITY not in requires)
    ):
        out.append(f"{CAR}: uses decal GPCH shaders but manifest.requires lacks 'archive.decal_shaders_v1'")
    if (
        requires is not None
        and uids.intersection(decal_shaders.TRIM_UIDS.values())
        and (not isinstance(requires, list) or decal_shaders.TRIM_CAPABILITY not in requires)
    ):
        out.append(f"{CAR}: uses trim GPCH shaders but manifest.requires lacks 'archive.trim_shaders_v1'")
    if (
        requires is not None
        and uids.intersection(decal_shaders.EMBOSS_UIDS.values())
        and (not isinstance(requires, list) or decal_shaders.EMBOSS_CAPABILITY not in requires)
    ):
        out.append(f"{CAR}: uses cockpit emboss GPCH shader but manifest.requires lacks 'archive.cockpit_emboss_v1'")
    if (
        requires is not None
        and uids.intersection(wheel_shaders.UIDS.values())
        and (not isinstance(requires, list) or wheel_shaders.CAPABILITY not in requires)
    ):
        out.append(f"{CAR}: uses wheel GPCH shaders but manifest.requires lacks 'archive.wheel_shaders_v1'")
    if requires is not None:
        for uid, cap in dash_shader.CAPABILITIES.items():
            if uid in uids and (not isinstance(requires, list) or cap not in requires):
                out.append(f"{CAR}: uses dashboard GPCH but manifest.requires lacks '{cap}'")
    if requires is not None and (uids & lamp_shaders.LAMP_GPCH_UIDS):
        req = set(requires) if isinstance(requires, list) else set()
        if "archive.lamp_shaders_v4" not in req:
            out.append(f"{CAR}: uses lamp-optics GPCH shaders but manifest.requires lacks 'archive.lamp_shaders_v4'")
    if (
        requires is not None
        and (uids & lamp_shaders.FH4_GPCH_UIDS)
        and (not isinstance(requires, list) or "archive.lamp_shaders_v5" not in requires)
    ):
        out.append(f"{CAR}: uses FH4 lamp GPCH shaders but manifest.requires lacks 'archive.lamp_shaders_v5'")
    return out


def shader_requirements(car_sp: bytes, *, summary: CarSpSummary | None = None) -> list[str]:
    """Only require runtime features present in the final car."""
    from dsfforza.convert import dash_shader, decal_shaders, lamp_shaders, wheel_shaders
    from dsfforza.convert.forza2dsf import hubs

    info = inspect_car_sp(car_sp) if summary is None else summary
    uids = info.shader_uids
    retired = sorted(uids & lamp_shaders.RETIRED_GPCH_UIDS)
    if retired:
        raise ValueError(
            f"{CAR}: references retired lamp-optics GPCH UID(s) {', '.join(u.hex() for u in retired)}; "
            "rebuild the car before packaging"
        )
    requires = []
    if uids & lamp_shaders.LAMP_GPCH_UIDS:
        requires.append("archive.lamp_shaders_v4")
    if uids & lamp_shaders.FH4_GPCH_UIDS:
        requires.append("archive.lamp_shaders_v5")
    if uids.intersection(decal_shaders.UIDS.values()):
        requires.append(decal_shaders.CAPABILITY)
    if uids.intersection(decal_shaders.TRIM_UIDS.values()):
        requires.append(decal_shaders.TRIM_CAPABILITY)
    if uids.intersection(decal_shaders.EMBOSS_UIDS.values()):
        requires.append(decal_shaders.EMBOSS_CAPABILITY)
    if uids.intersection(wheel_shaders.UIDS.values()):
        requires.append(wheel_shaders.CAPABILITY)
    for uid, cap in dash_shader.CAPABILITIES.items():
        if uid in uids and cap not in requires:
            requires.append(cap)
    if info.needs_rear_hubs:
        requires.append(hubs.CAPABILITY)
    if info.parse_error is not None:
        raise ValueError(info.parse_error)
    if info.version_error is not None:
        raise ValueError(info.version_error)
    if info.buffer_capability:
        requires.append(info.buffer_capability)
    comp_cap = info.compression_capability or (car_compression.CAPABILITY if info.compressed else None)
    if comp_cap:
        requires.append(comp_cap)
    return requires


def _clean_builder(value) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _build_builder(build: Path, data: dict) -> str | None:
    """The builder version recorded by a finished build folder (dngvehicles.json,
    batch-report.json, or pack/pack.json), or None when none recorded it."""
    found = _clean_builder(data.get("builder")) or _clean_builder((data.get("batch") or {}).get("builder"))
    if found:
        return found
    report = _fs.read_json(build / "batch-report.json")
    if isinstance(report, dict):
        found = _clean_builder(report.get("builder")) or _clean_builder((report.get("reuse") or {}).get("builder"))
        if found:
            return found
    from dsfforza.build import pack_reuse

    record = _fs.read_json(build / pack_reuse.FOLDER / pack_reuse.RECORD)
    if isinstance(record, dict):
        return _clean_builder(record.get("builder"))
    return None


def _car_job_builder(build: Path, media: str) -> str | None:
    """The builder version recorded in work/<media>.job.json, or None."""
    job = _fs.read_json(build / "work" / f"{media}.job.json")
    return _clean_builder(job.get("builder")) if isinstance(job, dict) else None


def _gui_sp_tables(stream, root) -> tuple[dict[int, bytes], dict[bytes, int], dict[int, int]]:
    """Parse `gui.sp`'s SSIC/NONR UIDL, SPOL, SSLP tables into lookup dicts."""
    from dsfforza.formats.chnk import child, find, leaf_bytes

    ssic_entry = find(root.entries, "SSIC")
    nonr = find(read_chunk(stream, ssic_entry.offset, depth=2).entries, "NONR")
    uidl, spol, sslp = (leaf_bytes(stream, child(nonr, tag)) for tag in ("UIDL", "SPOL", "SSLP"))
    n = struct.unpack_from("<I", uidl)[0]
    by_hash = {struct.unpack_from("<I", uidl, 4 + 12 * i)[0]: uidl[8 + 12 * i : 16 + 12 * i] for i in range(n)}
    m = struct.unpack_from("<I", spol)[0]
    order = {spol[4 + 8 * i : 12 + 8 * i]: i for i in range(m)}
    count = struct.unpack_from("<H", sslp, 2)[0]
    by_spool: dict[int, int] = {}
    for i in range(count):
        sid, root_index, _ = struct.unpack_from("<HHH", sslp, 0x1C + 6 * i)
        by_spool.setdefault(sid, root_index)
    return by_hash, order, by_spool


def _spoi_texture(stream, offset: int, uid: bytes) -> bytes | None:
    """Read the DXTC payload matching `uid` from a single SPOI root entry."""
    from dsfforza.formats.chnk import child, find, leaf_bytes

    spoi = read_chunk(stream, offset)
    drsp = child(find(spoi.entries, "MDXN"), "DRSP")
    for entry in drsp.children or ():
        if entry.tag == "TEXC" and leaf_bytes(stream, child(entry, "UIDC"))[:8] == uid:
            return leaf_bytes(stream, child(entry, "DXTC"))
    return None


def _gui_sp_pictures(gui_sp: Path, media_list: list[str]) -> dict[str, bytes]:
    """Read `{media: dds_bytes}` from `<build>/gui/gui.sp` for cars absent from `pack/pictures/`."""
    from dsfforza.formats.lua_scripts import crc

    if not media_list or not gui_sp.is_file():
        return {}
    try:
        with gui_sp.open("rb") as stream:
            root = read_chunk(stream, 0, depth=0)
            by_hash, order, by_spool = _gui_sp_tables(stream, root)
            out: dict[str, bytes] = {}
            for media in dict.fromkeys(media_list):
                uid = by_hash.get(crc(f"dsfforza_{media.lower()}"))
                index = order.get(uid) if uid is not None else None
                root_index = by_spool.get(index) if index is not None else None
                if root_index is None or root_index >= len(root.entries):
                    continue
                dds = _spoi_texture(stream, root.entries[root_index].offset, uid)
                if dds is not None:
                    out[media] = dds
            return out
    except (OSError, ValueError, struct.error, StopIteration):
        return {}


PACKAGE_INDEX = "packages.index.json"
PACKAGE_INDEX_FORMAT = 3


def _load_package_reuse_candidates(
    reuse_dirs: list[Path] | None,
) -> dict[str, tuple[Path, str, list[int], int, list[str], str]]:
    """Build `{key: (pkg_path, fp, stat, sp_len, img_names, pkg_sha256)}` from earlier builds'
    `packages.index.json`, rejecting symlinks and malformed entries."""
    candidates: dict[str, tuple[Path, str, list[int], int, list[str], str]] = {}
    if not reuse_dirs:
        return candidates
    from dsfforza.build import pack_reuse

    for pkg_dir in reuse_dirs:
        if not pkg_dir.is_dir():
            continue
        idx_path = pkg_dir.parent / pack_reuse.FOLDER / PACKAGE_INDEX
        rec = _fs.read_json(idx_path)
        if not isinstance(rec, dict) or rec.get("format") != PACKAGE_INDEX_FORMAT:
            continue
        entries = rec.get("entries")
        if not isinstance(entries, dict):
            continue
        for key, item in entries.items():
            if key in candidates or not isinstance(item, dict):
                continue
            fp = item.get("fp")
            stat = item.get("stat")
            sp_len = item.get("sp_len")
            img_names = item.get("images")
            pkg_sha = item.get("pkg_sha256")
            if (
                isinstance(fp, str)
                and isinstance(stat, list)
                and len(stat) == 2
                and all(_is_int(x) for x in stat)
                and _is_int(sp_len)
                and isinstance(img_names, list)
                and all(isinstance(n, str) for n in img_names)
                and isinstance(pkg_sha, str)
                and len(pkg_sha) == 64
            ):
                pkg_path = pkg_dir / f"{key}{SUFFIX}"
                if not pkg_path.is_symlink() and pkg_path.is_file():
                    candidates[key] = (pkg_path, fp, stat, sp_len, list(img_names), pkg_sha)
    return candidates


def _garage_manifest_fields(car: dict) -> dict[str, object]:
    """Assemble `manifest["garage"]`: stat bars plus optional host-free `vehicleStats` metadata."""
    bars = (car.get("handling") or {}).get("bars") or {}
    garage: dict[str, object] = {k.lower(): v for k, v in bars.items() if k.lower() in GARAGE_BAR_KEYS}
    vs = car.get("vehicle_stats")
    if isinstance(vs, dict):
        for k in GARAGE_STR_KEYS:
            val = vs.get(k)
            if isinstance(val, str) and val.strip():
                garage[k] = val
        for k in GARAGE_INT_KEYS:
            val = vs.get(k)
            if _is_int(val):
                garage[k] = val
        for k in GARAGE_BAR_KEYS:
            if k not in garage and isinstance(vs.get(k), (int, float)) and not isinstance(vs.get(k), bool):
                garage[k] = vs[k]
    return garage


def _manifest_year(car: dict, t: dict) -> int | None:
    """Resolve `names.year`: car manifest year, else string-table year, else `vehicle_stats.year`."""
    if _is_int(car.get("year")):
        return car["year"]
    if _is_int(t.get("year")):
        return t["year"]
    vs = car.get("vehicle_stats")
    if isinstance(vs, dict):
        raw = vs.get("year")
        if _is_int(raw):
            return raw
        if isinstance(raw, str):
            text = raw.strip()
            if text.isascii() and text.isdigit():
                return int(text)
    return None


def _package_input_fp(
    *,
    chunk_sha256: str,
    vsct_sha256: str,
    car: dict,
    t: dict,
    group: str,
    version: int,
    car_builder: str | None,
    picture_sha256: str | None,
    badge_sha256: str,
    plate_sha256: str,
    emblem_sha256: str,
    compression: str = car_compression.DEFAULT,
) -> str:
    payload = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "car_compression": compression,
        "chunk": chunk_sha256,
        "vsct": vsct_sha256,
        "game": car["game"],
        "media": car["media"],
        "name": car["name"],
        "host": car["host"],
        "sound_host": (car.get("sound") or {}).get("sound_host"),
        "year": _manifest_year(car, t),
        "make": t["make"],
        "model": t["model"],
        "family": t["family"],
        "group": group,
        "garage": _garage_manifest_fields(car),
        "version": version,
        "builder": car_builder,
        "picture": picture_sha256,
        "badge": badge_sha256,
        "plate": plate_sha256,
        "plate_source": t["plate_source"],
        "emblem": emblem_sha256,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _pack_one_car(
    car: dict,
    t: dict,
    group: str,
    badge_png: bytes,
    plate_png: bytes,
    emblem: bytes,
    build: Path,
    out_dir: Path,
    version: int,
    vanilla: Path,
    builder: str | None = None,
    fallback_builder: str | None = None,
    fallback_picture: bytes | None = None,
    *,
    badge_sha256: str | None = None,
    plate_sha256: str | None = None,
    emblem_sha256: str | None = None,
    chunk_digest: str | None = None,
    reuse_candidate: tuple[Path, str, list[int], int, list[str], str] | None = None,
    record_index: bool = False,
    compression: str = car_compression.DEFAULT,
    parallel_compression: bool = True,
    compression_workers: int | None = None,
) -> tuple[Path, int, list[str], dict | None]:
    from dsfforza.build import car_package, clone_vehicle, port_car

    comp_mode = car_compression.normalize_mode(compression)
    key = key_of(car["game"], car["media"])
    out_path = out_dir / f"{key}{SUFFIX}"
    car_builder = builder if builder is not None else (_car_job_builder(build, car["media"]) or fallback_builder)
    picture_path = build / "pack" / "pictures" / f"dsfforza_{car['media'].lower()}.dds"
    pic_bytes = picture_path.read_bytes() if picture_path.exists() else fallback_picture
    chnk_path = build / "work" / f"{car['media']}.chnk"
    vsct_spec = port_car.vsct_spec_from_dict(car.get("vsct"))

    def package_fingerprint(c_digest: str) -> str:
        vsct_bytes = (
            clone_vehicle.build_vsct_records(0, vsct_spec)
            if vsct_spec is not None
            else car_package.host_vsct(vanilla, car["host"])
        )
        return _package_input_fp(
            chunk_sha256=c_digest,
            vsct_sha256=sha256(vsct_bytes),
            car=car,
            t=t,
            group=group,
            version=version,
            car_builder=car_builder,
            picture_sha256=sha256(pic_bytes) if pic_bytes is not None else None,
            badge_sha256=badge_sha256 if badge_sha256 is not None else sha256(badge_png),
            plate_sha256=plate_sha256 if plate_sha256 is not None else sha256(plate_png),
            emblem_sha256=emblem_sha256 if emblem_sha256 is not None else sha256(emblem),
            compression=comp_mode,
        )

    fp: str | None = None
    if reuse_candidate is not None:
        c_digest = chunk_digest if chunk_digest is not None else _fs.sha256_file(chnk_path)
        fp = package_fingerprint(c_digest)
        src_pkg, exp_fp, exp_stat, sp_len, img_names, exp_pkg_sha = reuse_candidate
        if exp_fp == fp and not src_pkg.is_symlink():
            try:
                st = src_pkg.stat()
                if [st.st_size, st.st_mtime_ns] == exp_stat and _fs.sha256_file(src_pkg) == exp_pkg_sha:
                    if not (out_path.exists() and src_pkg.samefile(out_path)):
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        _fs.link_or_copy(src_pkg, out_path)
                    dst_st = out_path.stat()
                    meta = {
                        "fp": fp,
                        "stat": [dst_st.st_size, dst_st.st_mtime_ns],
                        "sp_len": sp_len,
                        "images": img_names,
                        "pkg_sha256": exp_pkg_sha,
                    }
                    return out_path, sp_len, img_names, meta
            except OSError:
                pass

    images = {BADGE: badge_png, PLATE: plate_png}
    if pic_bytes is not None:
        images[PICTURE] = pic_bytes
    images[EMBLEM] = emblem
    raw_sha_box: list[str] | None = [] if (record_index and fp is None and chunk_digest is None) else None
    model_id, car_sp = car_package.make_bytes(
        chnk_path,
        None,
        car["host"],
        vanilla,
        as_bytearray=True,
        raw_sha256_out=raw_sha_box,
        vsct_override=vsct_spec,
    )
    if record_index and fp is None:
        c_digest = (
            chunk_digest
            if chunk_digest is not None
            else (raw_sha_box[0] if raw_sha_box else _fs.sha256_file(chnk_path))
        )
        fp = package_fingerprint(c_digest)
    summary = inspect_car_sp(car_sp)
    if comp_mode != "off":
        car_sp = car_compression.compress_car_sp(
            car_sp, comp_mode, parallel=parallel_compression, max_workers=compression_workers
        )
        summary = compressed_summary_from_plain(summary, car_sp)
    requires = list(PIPELINE_REQUIRES)
    requires.extend(shader_requirements(car_sp, summary=summary))
    source = {"pipeline": "dsfforza", "game": car["game"], "media": car["media"]}
    source["plate_source"] = t["plate_source"]
    if car_builder is not None:
        source["builder"] = car_builder
    manifest = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "key": key,
        "version": version,
        "car": {"file": CAR, "sha256": "", "model_id": model_id, "host": car["host"]},
        "names": {
            "display": car["name"],
            "make": t["make"],
            "model": t["model"],
            "family": t["family"],
            "year": _manifest_year(car, t),
            "maker_group": group,
        },
        "garage": _garage_manifest_fields(car),
        "requires": requires,
        "source": source,
    }
    sound_host = (car.get("sound") or {}).get("sound_host")
    if _is_int(sound_host):
        manifest["car"]["sound_host"] = sound_host
    pkg_sha_box: list[str] | None = [] if fp is not None else None
    path = write(
        out_path,
        manifest,
        car_sp,
        images,
        summary=summary,
        car_sha256=summary.car_sp_sha256 or None,
        pkg_sha256_out=pkg_sha_box,
    )
    img_names = sorted(images)
    meta = None
    if fp is not None:
        dst_st = path.stat()
        meta = {
            "fp": fp,
            "stat": [dst_st.st_size, dst_st.st_mtime_ns],
            "sp_len": len(car_sp),
            "images": img_names,
            "pkg_sha256": pkg_sha_box[0] if pkg_sha_box else _fs.sha256_file(path),
        }
    return path, len(car_sp), img_names, meta


@contextlib.contextmanager
def _leased_thread_pool(label: str, wanted: int):
    """Lease up to `wanted` slots from the shared job pool for a short-lived ThreadPoolExecutor."""
    from concurrent.futures import ThreadPoolExecutor

    from dsfforza.build import jobpool

    slots = jobpool.lease(label, wanted, 100_000_000)
    try:
        with ThreadPoolExecutor(max_workers=max(1, len(slots))) as pool:
            yield pool
    finally:
        for slot in slots:
            slot.release()


_PACK_PARALLEL_MIN = 12  # below this, serial avoids ~0.5 s jobpool.lease startup overhead


def _package_plates(build, chosen, texts, logo, pool, *, isos=None):
    """Use the final PNGs of this GUI build, or resolve from source when
    packaging a legacy or GUI-less build. Never select by display text."""
    from dsfforza.game import gui_assets as gui

    plates = {}
    overrides = {}
    cars = {car["media"]: car for car in chosen}
    path = build / "gui" / "nameplates.zip"
    if path.is_file():
        with zipfile.ZipFile(path) as archive:
            index = json.loads(archive.read("index.json"))
            for m, car in cars.items():
                info = index.get(m)
                if not info or info["car"] != gui.plate_car_key(car):
                    continue
                # Preserve the GUI's names too, even if the disc with the
                # string table is no longer available at packaging time.
                texts[m] = info["names"]
                if info["override"]:
                    overrides[m] = texts[m]["model"]
                png = archive.read(f"{m}.png")
                if sha256(png) == info["sha256"]:
                    plates[m] = info["source"], png
    missing = [car for m, car in cars.items() if m not in plates]
    if missing:
        unnamed = [car for car in missing if car["media"] not in texts]
        if unnamed:
            texts.update(gui.car_texts(unnamed, isos))
        fresh = gui.standalone_nameplates(missing, texts, overrides, logo, isos=isos, pool=pool)
        plates.update({m: (plate.source, _png_bytes(plate.image)) for m, plate in fresh.items()})
    return plates


def _prepare_pack_tasks(
    build: Path,
    gui,
    chosen: list[dict],
    img_index: dict[str, Path],
    isos,
    *,
    image_cache: dict[str, object] | None = None,
    pool=None,
) -> list[tuple]:
    """Prepare `(car, t, group, badge_png, plate_png)` deduplicating badge/plate renders,
    loading only cached images needed by `chosen`, and rendering uncached plates in parallel."""
    logo_cache: dict[str, object] = {}
    ui = None

    def logo(make: str):
        nonlocal ui
        if make in logo_cache:
            return logo_cache[make]
        k = json.dumps(["logo", make])
        if image_cache is not None:
            if k in image_cache:
                img = image_cache[k]
                logo_cache[make] = img
                return img
        elif k in img_index:
            img = _load_cached_image(gui, img_index[k])
            if img is not None:
                logo_cache[make] = img
                return img
        if hasattr(gui, "cached_logo_image"):
            cached = gui.cached_logo_image(isos, make)
            if isinstance(cached, tuple) and len(cached) == 2 and cached[0]:
                logo_cache[make] = cached[1]
                return cached[1]
        if ui is None:
            ui = gui.ForzaUI.of(isos)
        img = gui.logo_image(ui, make.title()) or gui.logo_image(ui, make)
        logo_cache[make] = img
        return img

    badge_pngs: dict[tuple[str, str], bytes] = {}
    tasks: list[tuple] = []
    texts = {}
    try:
        plates = _package_plates(build, chosen, texts, logo, pool, isos=isos)
        for car in chosen:
            media = car["media"]
            source, png = plates[media]
            t = dict(texts[media], plate_source=source)
            group = gui.dsf_make(t["make"], t["model"])
            bkey = (group, t["make"])
            badge_png = badge_pngs.get(bkey)
            if badge_png is None:
                art = logo(group) or logo(t["make"]) or gui.maker_badge(group)
                badge_png = _png_bytes(gui.badge_glyph(art))
                badge_pngs[bkey] = badge_png
            tasks.append((car, t, group, badge_png, png))
        return tasks
    finally:
        if ui is not None:
            ui.close()


def _dedupe_pack_tasks(tasks: list[tuple], *, need_hashes: bool):
    """Deduplicate pack tasks by destination package key before threading."""
    unique_tasks: list[tuple] = []
    key_to_idx: dict[str, int] = {}
    order_idx: list[int] = []
    badge_shas: dict[bytes, str] = {}
    plate_shas: dict[bytes, str] = {}
    for item in tasks:
        k = key_of(item[0]["game"], item[0]["media"])
        idx = key_to_idx.get(k)
        if idx is None:
            idx = len(unique_tasks)
            key_to_idx[k] = idx
            unique_tasks.append(item)
            if need_hashes:
                badge_shas.setdefault(item[3], sha256(item[3]))
                plate_shas.setdefault(item[4], sha256(item[4]))
        order_idx.append(idx)
    return unique_tasks, order_idx, badge_shas, plate_shas


def _pack_pool_ctx(n_chosen: int, jobs: int | None):
    """Select serial or jobpool-leased thread pool for `pack`."""
    from dsfforza.build import jobpool

    max_jobs = jobs if jobs is not None and jobs > 0 else (os.cpu_count() or 8)
    cap = min(max_jobs, n_chosen, jobpool.capacity())
    if n_chosen >= 2 and cap > 1:
        return _leased_thread_pool("dsfcar pack", cap)
    return contextlib.nullcontext()


def pack(
    build: Path,
    media: list[str],
    out_dir: Path,
    version: int = 1,
    isos=None,
    log=print,
    *,
    builder: str | None = None,
    reuse_dirs: list[Path] | None = None,
    reuse_index_path: Path | None = None,
    chunk_digests: dict[str, str] | None = None,
    compression: str = car_compression.DEFAULT,
    image_cache: dict[str, object] | None = None,
    jobs: int | None = None,
    allow_gui_sp: bool = True,
) -> list[Path]:
    """One package per car of a port_batch build (its manifest dngvehicles.json, work/<media>.chnk,
    pack/pictures or gui/gui.sp, and pack/images): car.sp with the build's model ID, the garage
    picture, the badge (the Forza logo, else a text badge, as gui_assets draws them), the plate
    and the garage card emblem (from disc or prepared XDS, shared by cars of the same game).

    `builder`, when given, is written to source.builder; otherwise it is read from the build
    folder (dngvehicles.json, batch-report.json, pack/pack.json, or work/<media>.job.json)
    and falls back to builder_version.current().

    When `reuse_dirs` is given, unchanged `.dsfcar` packages whose input fingerprint and file
    stat match an earlier `packages.index.json` entry are hard-linked instead of rebuilt."""
    from dsfforza.build import car_package

    gui = _gui()
    data = json.loads((build / "dngvehicles.json").read_text())
    cars = {c["media"]: c for c in data["cars"]}
    missing = [m for m in media if m not in cars]
    if missing:
        raise ValueError(f"not in {build / 'dngvehicles.json'}: {', '.join(missing)}")
    chosen = [cars[m] for m in media]
    vanilla = Path(data.get("vanilla") or "out/vanilla/Install/dngvehicles.sp")
    emblems_by_game: dict[str, bytes] = {}
    for gname in dict.fromkeys((c.get("game") or "FM4").upper() for c in chosen):
        emb = gui.emblem_texture(isos, game=gname)
        problems = emblem_problems(emb)
        if problems:
            raise ValueError(f"{gname} emblem: {'; '.join(problems)}")
        emblems_by_game[gname] = emb
    resolved_builder = builder if builder is not None else _build_builder(build, data)
    fallback_builder = None if resolved_builder is not None else _clean_builder(builder_version.current())

    img_index = {} if image_cache is not None else _build_images_index(build)
    missing_pictures = (
        [
            car["media"]
            for car in chosen
            if not (build / "pack" / "pictures" / f"dsfforza_{car['media'].lower()}.dds").is_file()
        ]
        if allow_gui_sp
        else []
    )
    gui_pictures = _gui_sp_pictures(build / "gui" / "gui.sp", missing_pictures) if missing_pictures else {}
    out_dir.mkdir(parents=True, exist_ok=True)
    reuse_candidates = _load_package_reuse_candidates(reuse_dirs) if reuse_dirs else {}
    record_index = reuse_index_path is not None
    need_hashes = bool(reuse_candidates or record_index)
    emblem_shas = {gname: sha256(emb) for gname, emb in emblems_by_game.items()} if need_hashes else {}

    n_unique_media = len(dict.fromkeys(media))
    with _pack_pool_ctx(n_unique_media, jobs) as pool:
        tasks = _prepare_pack_tasks(build, gui, chosen, img_index, isos, image_cache=image_cache, pool=pool)
        unique_tasks, order_idx, badge_shas, plate_shas = _dedupe_pack_tasks(tasks, need_hashes=need_hashes)
        use_pkg_pool = pool is not None and len(unique_tasks) > 1

        def _run_item(item):
            car = item[0]
            k = key_of(car["game"], car["media"])
            gname = (car.get("game") or "FM4").upper()
            return _pack_one_car(
                *item,
                emblems_by_game[gname],
                build,
                out_dir,
                version,
                vanilla,
                resolved_builder,
                fallback_builder,
                gui_pictures.get(car["media"]),
                badge_sha256=badge_shas.get(item[3]),
                plate_sha256=plate_shas.get(item[4]),
                emblem_sha256=emblem_shas.get(gname),
                chunk_digest=(chunk_digests or {}).get(car["media"]),
                reuse_candidate=reuse_candidates.get(k),
                record_index=record_index,
                compression=compression,
                parallel_compression=(pool is None) and (jobs is None or jobs > 1),
                compression_workers=jobs,
            )

        if use_pkg_pool:
            if vanilla.is_file():
                car_package.host_vsct_map(vanilla)
            unique_results = list(pool.map(_run_item, unique_tasks))
        else:
            unique_results = [_run_item(item) for item in unique_tasks]

    if reuse_index_path is not None:
        index_entries = {
            key_of(item[0]["game"], item[0]["media"]): res[3]
            for item, res in zip(unique_tasks, unique_results, strict=True)
            if res[3] is not None
        }
        _fs.write_atomic(
            reuse_index_path,
            json.dumps({"format": PACKAGE_INDEX_FORMAT, "entries": index_entries}, sort_keys=True) + "\n",
        )

    written = []
    for idx in order_idx:
        path, sp_len, img_names, _meta = unique_results[idx]
        log(f"{path}: {sp_len >> 10} KiB car.sp, {', '.join(img_names)}")
        written.append(path)
    return written
