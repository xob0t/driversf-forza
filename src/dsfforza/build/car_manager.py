"""Car manager: installs, enables, disables and removes car packages (.dsfcar,
src/dsfforza/build/dsfcar.py) in the game folder, for dsfcars.asi [archive] packages
(research/car-packages.md, "Manager").

    uv run dsff car_manager install out/packages/*.dsfcar [--game <game>]
    uv run dsff car_manager status
    uv run dsff car_manager disable forza.fh1.BMW_M3E30_91
    uv run dsff car_manager enable forza.fh1.BMW_M3E30_91
    uv run dsff car_manager remove forza.fh1.BMW_M3E30_91
    uv run dsff car_manager verify

What it owns, all under the game folder (no game file is written):

    dsfcars\\cars\\manager.json       its state: the key -> model ID map, the installed cars
                                     (what the manager owns of each: ID, version, enabled, the
                                     installed car.sp's SHA-256; the rest is the car's car.json)
                                     and a compact per-car resource/part UID cache ("uids")
    dsfcars\\cars\\cars.txt           the plugin's list, "id path" per enabled car
    dsfcars\\cars\\<key>\\            one car: the package's car.sp, manifest and images as they
                                     are (car.sp, car.json, *.png, *.dds). car.sp holds its
                                     builder's model ID; dsfcars.asi writes the listed one into
                                     the data it serves (research/car-packages.md)
    Common\\UserLuaScripts\\dsfcars\\packages.lua   vehicleStats entries of the enabled cars

IDs. A key keeps its model ID for good: across upgrades, disable and enable, and after a
remove (the ID stays reserved, so a new car doesn't inherit the old one's save flags,
which the game and dsfcars.asi keep per model ID). A new key takes the lowest ID the
installed vehicle archive's SSLP doesn't use (its own cars, a merged install's or another
mod's), that isn't RESERVED (other mods' vehicleStats entries) and that no key holds, in
port_batch's "asi" order (1..303, then 304 up). Installed IDs above 999 require the
plugin's extended LOD spacing. Package files keep their original builder IDs.
`seed` records a merged install's cars (its ported.lua, from a release
before packages) with their IDs, once, before install.ps1 removes that install: the same
cars then come back as packages on the IDs their save flags are for.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import io
import json
import os
import re
import shutil
import struct
import sys
import threading
import time
import zlib
from copy import deepcopy
from pathlib import Path

from dsfforza.build import _fs, car_compression, dsfcar

STATE_FORMAT = 2  # 2: a car's manifest is its car.json only, no longer copied into the state
CAR_FIELDS = ("id", "version", "enabled", "sha256")  # what the state keeps of an installed car
CARS_DIR = Path("dsfcars") / "cars"
STATE = "manager.json"
LIST = "cars.txt"
LUA = Path("Common") / "UserLuaScripts" / "dsfcars" / "packages.lua"
PORTED = Path("Common") / "UserLuaScripts" / "dsfcars" / "ported.lua"
ARCHIVE = Path("Install") / "dngvehicles.sp"
ARCHIVE_UID_CACHE_ENV = "DSFFORZA_ARCHIVE_UID_CACHE"
ARCHIVE_UID_CACHE_MAX = 8  # LRU entries kept in the on-disk archive UID cache
_ARCHIVE_UIDS_CACHE: dict[tuple[str, int, int], frozenset[bytes]] = {}
_ARCHIVE_SOUND_IDS_CACHE: dict[tuple[str, int, int, str, int, int], frozenset[int]] = {}
_ARCHIVE_IDS_CACHE: dict[tuple[str, int, int], frozenset[int]] = {}
# Installed IDs are remapped by the ASI. The on-disk car.sp still uses
# dsfcar.MAX_BASE_ID and vanilla LOD offsets. See mod_garage.cpp kExtMax.
MAX_INSTALLED_ID = 2200
ROSTER_CAPABILITY = "archive.roster_2k"
PLUGIN = Path("plugins") / "dsfcars.asi"
# The plugin's capability marker (tools/asi/src/patch.h DSF_CAPABILITIES_MARKER): then
# space-separated names up to a NUL. A plugin from before it has none.
CAPABILITIES_MARKER = b"DSFCARS-CAPABILITIES: "
# The game-side names before the runtime was renamed to dsfcars. An install of an older
# release has them; tools\install.ps1 moves such an install to the new names (-Migrate, and
# before an install or uninstall), with every car on its ID. This manager doesn't work on
# them: it refuses (old_layout) and names the installer.
LEGACY_CAPABILITIES_MARKER = b"DSFFORZA-CAPABILITIES: "  # a plugin that reads dsfforza\cars\cars.txt
LEGACY_PARTS = (
    Path("dsfforza"),  # cars\ (manager.json, the packages, cars.txt) and generated\
    Path("Common") / "UserLuaScripts" / "dsfforza",
    Path("plugins") / "dsfforza.asi",
    Path("plugins") / "dsfforza.ini",
    Path("dsfforza-backup"),  # install.ps1's record and backups
)
# What every car this manager lists needs of the plugin, whatever its package says: car.sp
# is installed as it is, so the plugin must write the listed ID into its data; and the
# register.lua installed with this checkout registers a package car only when the plugin
# says it loaded it (lua.packages, #511).
MANAGER_NEEDS = {"archive.packages", "archive.ids", "lua.packages"}


_PLUGIN_CAPS_CACHE: dict[tuple[str, int, int, int, int, int], frozenset[str]] = {}


def plugin_capabilities(plugin: Path) -> set[str] | None:
    """The capabilities an installed dsfcars.asi names in its file; None when there is no
    plugin, an empty set for one from before the marker."""
    try:
        resolved = plugin.resolve()
        st = resolved.stat()
    except OSError:
        return None
    key = (os.path.normcase(str(resolved)), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    cached = _PLUGIN_CAPS_CACHE.get(key)
    if cached is not None:
        return set(cached)
    try:
        data = plugin.read_bytes()
    except OSError:
        return None
    at = data.find(CAPABILITIES_MARKER)
    if at < 0:
        caps: frozenset[str] = frozenset()
    else:
        end = data.find(b"\0", at)
        caps = frozenset(
            data[at + len(CAPABILITIES_MARKER) : end if end >= 0 else None].decode("ascii", "replace").split()
        )
    if len(_PLUGIN_CAPS_CACHE) >= 16:
        _PLUGIN_CAPS_CACHE.clear()
    _PLUGIN_CAPS_CACHE[key] = caps
    return set(caps)


def check_plugin(plugin: Path, requires, what: str) -> None:
    """SystemExit unless the plugin file has MANAGER_NEEDS and everything in `requires`."""
    caps = plugin_capabilities(plugin)
    missing = (MANAGER_NEEDS | set(requires)) - (caps or set())
    if not missing:
        return
    state = "isn't there" if caps is None else f"is older (it has {sorted(caps) or 'no capability list'})"
    if caps == set() and LEGACY_CAPABILITIES_MARKER in plugin.read_bytes():
        state = r"is from before the rename to dsfcars (it reads dsfforza\cars\)"
    raise SystemExit(
        f"{what}: {plugin} {state}; these cars need {sorted(missing)}. Update dsfcars.asi with"
        r" tools\install.ps1 (it installs the plugin and the packages of one checkout), then run this again."
        " Nothing was changed."
    )


def old_layout(game: Path) -> list[Path]:
    """The parts of an install from before the rename to dsfcars that `game` has (LEGACY_PARTS)."""
    return [part for part in LEGACY_PARTS if (Path(game) / part).exists()]


def refuse_old_layout(game: Path) -> None:
    """SystemExit when the game folder has an install of the old names: the plugin and the Lua
    of that install read dsfforza\\, so this manager's files (dsfcars\\) would reach neither."""
    parts = old_layout(game)
    if parts:
        raise SystemExit(
            f"{game} has an install from before the rename to dsfcars ({', '.join(map(str, parts))}). Move it"
            rf" first: tools\install.ps1 -GamePath '{game}' -Migrate (every car keeps its ID). Nothing was changed."
        )


def reserved_ids() -> set[int]:
    from dsfforza.build.port_batch import RESERVED_IDS

    return set(RESERVED_IDS)


def id_order() -> list[int]:
    """The order free IDs are taken in: port_batch's "asi" policy (1..303, then 304 up)."""
    from dsfforza.build.port_batch import ASI_LOW_IDS

    return [*ASI_LOW_IDS, *range(dsfcar.VANILLA_IDS, MAX_INSTALLED_ID + 1)]


def id_requirements(model_id: int) -> list[str]:
    """Runtime requirements of an assignment, independent of the package's own ID."""
    if type(model_id) is not int or not 1 <= model_id <= MAX_INSTALLED_ID:
        raise SystemExit(f"invalid installed model ID {model_id}, expected 1..{MAX_INSTALLED_ID}")
    return [ROSTER_CAPABILITY] if model_id > dsfcar.MAX_BASE_ID else []


def read_archive_ids(archive: Path) -> set[int]:
    """Base model IDs (kind 0 records) of a vehicle archive's SSLP; empty when there is none."""
    from dsfforza.build.clone_vehicle import read_leaf
    from dsfforza.formats.chnk import read_root
    from dsfforza.formats.vehicles import find, parse_sslp

    if not archive.exists():
        return set()
    with archive.open("rb") as stream:
        root = read_root(stream)
        nonr = find(find(root.entries, "SSIC").children, "NONR")
        records = parse_sslp(read_leaf(stream, find(nonr.children, "SSLP")))
    return {spool_id for spool_id, _, kind in records if kind == 0}


def archive_ids(archive: Path) -> set[int]:
    """Cache the SSLP read across package operations on the same installed archive."""
    if not archive.exists():
        return set()
    st = archive.stat()
    key = (os.path.normcase(str(archive.resolve())), st.st_size, st.st_mtime_ns)
    cached = _ARCHIVE_IDS_CACHE.get(key)
    if cached is not None:
        return set(cached)
    ids = frozenset(read_archive_ids(archive))
    if len(_ARCHIVE_IDS_CACHE) >= ARCHIVE_UID_CACHE_MAX:
        _ARCHIVE_IDS_CACHE.clear()
    _ARCHIVE_IDS_CACHE[key] = ids
    return set(ids)


def _encode_uids(uids: set[bytes] | frozenset[bytes]) -> str:
    """Compact deterministic encoding of 8-byte UIDs for JSON caches (empty -> '')."""
    if not uids:
        return ""
    return base64.b64encode(zlib.compress(b"".join(sorted(uids)), level=1)).decode("ascii")


def _decode_uids(text: object) -> frozenset[bytes] | None:
    """Inverse of _encode_uids; None when the cached value is malformed."""
    if not isinstance(text, str):
        return None
    if not text:
        return frozenset()
    try:
        raw = zlib.decompress(base64.b64decode(text.encode("ascii"), validate=True))
    except (ValueError, zlib.error):
        return None
    if len(raw) % 8 != 0:
        return None
    return frozenset(raw[i : i + 8] for i in range(0, len(raw), 8))


def _encode_sound_ids(ids: set[int] | frozenset[int]) -> str:
    """Compact deterministic encoding of u32 Wwise IDs for JSON caches (empty -> '')."""
    if not ids:
        return ""
    ordered = sorted(ids)
    return base64.b64encode(zlib.compress(struct.pack(f"<{len(ordered)}I", *ordered), level=1)).decode("ascii")


def _decode_sound_ids(text: object) -> frozenset[int] | None:
    """Inverse of _encode_sound_ids; None when the cached value is malformed."""
    if not isinstance(text, str):
        return None
    if not text:
        return frozenset()
    try:
        raw = zlib.decompress(base64.b64decode(text.encode("ascii"), validate=True))
    except (ValueError, zlib.error):
        return None
    if len(raw) % 4 != 0:
        return None
    return frozenset(v for (v,) in struct.iter_unpack("<I", raw))


def _modl_uids(data: bytes) -> set[bytes]:
    """MODL part UIDs (clone_vehicle.part_uids / upvh.modl_part_uids), bounds-checked."""
    if len(data) < 4:
        return set()
    count = struct.unpack_from("<I", data)[0]
    if count == 0 or 0x10 + count * 0x60 > len(data):
        return set()
    return {data[0x10 + p * 0x60 + 0x40 : 0x10 + p * 0x60 + 0x48] for p in range(count)}


def _drsp_defined_uids(stream, drsp_entries) -> set[bytes]:
    """Resource UIDs (SBMC/VXCK/IXCK/TEXC/MACO) defined in one DRSP's depth-0 entries."""
    from dsfforza.formats import chnk, upvh

    targets = sorted(
        (
            (c.offset, min(c.size, 512), c.size, upvh._UID_HEADER_BYTES[c.tag], upvh._UID_HEADER[c.tag])
            for c in drsp_entries
            if c.tag in upvh._UID_HEADER
        ),
        key=lambda item: item[0],
    )
    out: set[bytes] = set()
    i, n_t = 0, len(targets)
    while i < n_t:
        span_start = targets[i][0]
        span_end = span_start + targets[i][1]
        j = i + 1
        while j < n_t:
            nxt_off, nxt_len = targets[j][0], targets[j][1]
            nxt_end = nxt_off + nxt_len
            if nxt_off - span_end <= 4096 and nxt_end - span_start <= 131072:
                span_end = max(span_end, nxt_end)
                j += 1
            else:
                break
        stream.seek(span_start)
        buf = stream.read(span_end - span_start)
        for k in range(i, j):
            off, _rlen, res_size, want_b, want_s = targets[k]
            uid = upvh._extract_child_uid_from_buf(buf, off - span_start, want_b, res_size)
            if uid is None:
                sub = next((e for e in chnk.read_chunk(stream, off, depth=0).entries if e.tag == want_s), None)
                if sub is not None and sub.size >= 8:
                    uid = chnk.leaf_bytes(stream, sub)[:8]
            if uid is not None and len(uid) == 8:
                out.add(uid)
        i = j
    return out


def _vehc_defined_uids(stream, vehc) -> set[bytes]:
    """All resource (DRSP) and MODL part UIDs defined by one depth-0 VEHC entry."""
    from dsfforza.formats import chnk

    out: set[bytes] = set()
    top = chnk.read_chunk(stream, vehc.offset, depth=0).entries
    for entry in top:
        if entry.tag == "NONR":
            for child in chnk.read_chunk(stream, entry.offset, depth=0).entries:
                if child.tag == "MODL":
                    out |= _modl_uids(chnk.leaf_bytes(stream, child))
        elif entry.tag == "MDXN":
            for child in chnk.read_chunk(stream, entry.offset, depth=0).entries:
                if child.tag == "DRSP":
                    out |= _drsp_defined_uids(stream, chnk.read_chunk(stream, child.offset, depth=0).entries)
    return out


def _stream_defined_uids(stream) -> frozenset[bytes]:
    """All resource and MODL part UIDs defined across every VEHC root entry in `stream`."""
    from dsfforza.formats import chnk

    if isinstance(stream, io.BytesIO):
        with stream.getbuffer() as buf:
            fast = _bytes_defined_uids(buf)
        if fast is not None:
            return fast
    root = chnk.read_chunk(stream, 0, depth=0)
    uids: set[bytes] = set()
    for entry in root.entries:
        if entry.tag == "VEHC":
            uids |= _vehc_defined_uids(stream, entry)
    return frozenset(uids)


def _raw_chnk_children(mv: memoryview, base: int, end: int) -> list[tuple[bytes, int, int]] | None:
    """Unpack direct `(tag_bytes, abs_off, size)` children of an uncompressed CHNK at `[base, end)`;
    returns None if compressed, malformed, or any child extends past `end`."""
    from dsfforza.formats import chnk

    hdr_sz = chnk.HEADER.size
    ent_sz = chnk.ENTRY.size
    if base < 0 or end > len(mv) or end - base < hdr_sz:
        return None
    magic, _, count, ver = chnk.HEADER.unpack_from(mv, base)
    if magic != chnk.MAGIC or (ver & 0x80000000) or base + hdr_sz + count * ent_sz > end:
        return None
    out: list[tuple[bytes, int, int]] = []
    pos = base + hdr_sz
    for _ in range(count):
        tag, rel_off, _, _, _, _, size = chnk.ENTRY.unpack_from(mv, pos)
        pos += ent_sz
        abs_off = base + rel_off
        if abs_off < base or abs_off + size > end:
            return None
        out.append((tag, abs_off, size))
    return out


def _drsp_bytes_uids(
    mv: memoryview, drsp_off: int, drsp_end: int, uid_hdr_b: dict[bytes, bytes], uids: set[bytes]
) -> bool:
    """Populate `uids` from one DRSP container in `mv`; False if malformed/compressed."""
    res_entries = _raw_chnk_children(mv, drsp_off, drsp_end)
    if res_entries is None:
        return False
    for dtag, abs_r, dsize in res_entries:
        want_b = uid_hdr_b.get(dtag)
        if want_b is None:
            continue
        end_r = abs_r + dsize
        if abs_r < drsp_off or end_r > drsp_end:
            return False
        sub_entries = _raw_chnk_children(mv, abs_r, end_r)
        if sub_entries is None:
            return False
        for ctag, abs_c, csize in sub_entries:
            if ctag == want_b:
                if csize >= 8:
                    if abs_c + 8 > end_r:
                        return False
                    uids.add(bytes(mv[abs_c : abs_c + 8]))
                break
    return True


def _vehc_bytes_uids(mv: memoryview, roff: int, rend: int, uid_hdr_b: dict[bytes, bytes], uids: set[bytes]) -> bool:
    """Populate `uids` from one VEHC container in `mv`; False if malformed/compressed."""
    top = _raw_chnk_children(mv, roff, rend)
    if top is None:
        return False
    for vtag, abs_v, vsize in top:
        end_v = abs_v + vsize
        if abs_v < roff or end_v > rend:
            return False
        if vtag == b"NONR":
            children = _raw_chnk_children(mv, abs_v, end_v)
            if children is None:
                return False
            for ntag, abs_n, nsize in children:
                if ntag == b"MODL":
                    if abs_n + nsize > end_v:
                        return False
                    uids |= _modl_uids(bytes(mv[abs_n : abs_n + nsize]))
        elif vtag == b"MDXN":
            children = _raw_chnk_children(mv, abs_v, end_v)
            if children is None:
                return False
            for mtag, abs_d, msize in children:
                if mtag == b"DRSP" and not _drsp_bytes_uids(mv, abs_d, abs_d + msize, uid_hdr_b, uids):
                    return False
    return True


def _bytes_defined_uids(data: bytes | bytearray | memoryview) -> frozenset[bytes] | None:
    """Direct-byte UID scan over an uncompressed CHNK buffer (zero BytesIO/Entry overhead)."""
    from dsfforza.formats import upvh

    with memoryview(data) as mv:
        root_entries = _raw_chnk_children(mv, 0, len(mv))
        if root_entries is None:
            return None
        uid_hdr_b = {tag.encode("ascii"): val for tag, val in upvh._UID_HEADER_BYTES.items()}
        uids: set[bytes] = set()
        for rtag, roff, rsize in root_entries:
            if rtag == b"VEHC" and not _vehc_bytes_uids(mv, roff, roff + rsize, uid_hdr_b, uids):
                return None
        return frozenset(uids)


def _dsfz_defined_uids(data: bytes | bytearray | memoryview) -> frozenset[bytes]:
    """Scan resource and MODL part UIDs inside a DSFZ v1 compressed `car.sp`."""
    from dsfforza.formats import upvh

    info = car_compression.parse_dsfz(data)
    uid_hdr_b = {tag.encode("ascii"): val for tag, val in upvh._UID_HEADER_BYTES.items()}
    uids: set[bytes] = set()
    for entry in info.entries:
        payload = car_compression.inflate_entry(data, entry)
        with memoryview(payload) as pmv:
            if not _vehc_bytes_uids(pmv, 0, entry.size, uid_hdr_b, uids):
                return _stream_defined_uids(io.BytesIO(car_compression.decompress_car_sp(data)))
    return frozenset(uids)


def sp_uids(source: bytes | bytearray | memoryview | Path) -> frozenset[bytes]:
    """All resource and MODL part UIDs defined by a car.sp (bytes or file path),
    matching port_car.uid_clashes (clone_vehicle.defined_uids + part_uids)."""
    if isinstance(source, (bytes, bytearray, memoryview)):
        if car_compression.is_compressed(source):
            return _dsfz_defined_uids(source)
        return _stream_defined_uids(io.BytesIO(source))
    path = Path(source)
    with path.open("rb") as stream:
        head = stream.read(4)
        stream.seek(0)
        if head == car_compression.MAGIC_DSFZ:
            return _dsfz_defined_uids(stream.read())
        return _stream_defined_uids(stream)


def _archive_uid_cache_path(cache_dir: Path | None = None) -> Path | None:
    """On-disk archive UID cache path (outside the game folder), or None when disabled."""
    env = os.environ.get(ARCHIVE_UID_CACHE_ENV)
    if env is not None:
        return None if env.strip().lower() in ("off", "0", "") else Path(env)
    if cache_dir is not None:
        return Path(cache_dir) / "archive-uids.json"
    env_cache = os.environ.get("DSFFORZA_CACHE_DIR")
    if env_cache and env_cache.strip():
        return Path(env_cache) / "archive-uids.json"
    base = os.environ.get("LOCALAPPDATA") or (Path.home() / ".cache")
    return Path(base) / "dsfforza" / "archive-uids.json"


def _read_archive_uid_cache(
    resolved: str, size: int, mtime_ns: int, *, cache_dir: Path | None = None
) -> frozenset[bytes] | None:
    path = _archive_uid_cache_path(cache_dir)
    if path is None or not path.is_file():
        return None
    raw = _fs.read_json(path)
    if not isinstance(raw, dict) or raw.get("format") != 1:
        return None
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return None
    item = entries.get(resolved)
    if not isinstance(item, dict) or item.get("size") != size or item.get("mtime_ns") != mtime_ns:
        return None
    return _decode_uids(item.get("data"))


def _write_archive_uid_cache(
    resolved: str, size: int, mtime_ns: int, uids: frozenset[bytes], *, cache_dir: Path | None = None
) -> None:
    path = _archive_uid_cache_path(cache_dir)
    if path is None or not uids:
        return
    raw = _fs.read_json(path) if path.is_file() else None
    entries = dict(raw["entries"]) if isinstance(raw, dict) and isinstance(raw.get("entries"), dict) else {}
    entries[resolved] = {"size": size, "mtime_ns": mtime_ns, "data": _encode_uids(uids), "used": time.time()}
    if len(entries) > ARCHIVE_UID_CACHE_MAX:
        keep = sorted(
            entries.items(),
            key=lambda kv: kv[1].get("used", 0) if isinstance(kv[1], dict) else 0,
            reverse=True,
        )[:ARCHIVE_UID_CACHE_MAX]
        entries = dict(keep)
    with contextlib.suppress(OSError):
        _fs.write_atomic(path, json.dumps({"format": 1, "entries": entries}, sort_keys=True), keep_if_locked=True)


def archive_uids(archive: Path, *, cache_dir: Path | None = None) -> frozenset[bytes]:
    """All resource and MODL part UIDs defined by a vehicle archive's VEHCs; empty when absent.

    Cached in memory and on disk (keyed by resolved path, size and mtime_ns) so reading the
    483 MB vanilla or 3.4 GB merged archive happens once per archive version, not per car.
    """
    if not archive.exists():
        return frozenset()
    st = archive.stat()
    resolved = os.path.normcase(str(archive.resolve()))
    mem_key = (resolved, st.st_size, st.st_mtime_ns)
    cached = _ARCHIVE_UIDS_CACHE.get(mem_key)
    if cached is not None:
        return cached
    disk_uids = _read_archive_uid_cache(resolved, st.st_size, st.st_mtime_ns, cache_dir=cache_dir)
    if disk_uids is not None:
        if len(_ARCHIVE_UIDS_CACHE) >= ARCHIVE_UID_CACHE_MAX:
            _ARCHIVE_UIDS_CACHE.clear()
        _ARCHIVE_UIDS_CACHE[mem_key] = disk_uids
        return disk_uids
    with archive.open("rb") as stream:
        uids = _stream_defined_uids(stream)
    if len(_ARCHIVE_UIDS_CACHE) >= ARCHIVE_UID_CACHE_MAX:
        _ARCHIVE_UIDS_CACHE.clear()
    _ARCHIVE_UIDS_CACHE[mem_key] = uids
    _write_archive_uid_cache(resolved, st.st_size, st.st_mtime_ns, uids, cache_dir=cache_dir)
    return uids


def _vehc_sbak_mv(mv: memoryview, vehc_off: int, vehc_end: int) -> bytes | None:
    """Extract raw `NONR/VSRT/SBAK` bytes from one VEHC container in `mv`, or None."""
    top = _raw_chnk_children(mv, vehc_off, vehc_end)
    if not top:
        return None
    for tag, off, size in top:
        if tag != b"NONR":
            continue
        for ntag, noff, nsize in _raw_chnk_children(mv, off, off + size) or ():
            if ntag != b"VSRT":
                continue
            for vtag, voff, vsize in _raw_chnk_children(mv, noff, noff + nsize) or ():
                if vtag == b"SBAK" and voff + vsize <= len(mv):
                    return bytes(mv[voff : voff + vsize])
    return None


def _stream_first_vehc_sbak(stream) -> bytes | None:
    """Read raw `NONR/VSRT/SBAK` bytes from the first VEHC root entry of a plain CHNK stream."""
    from dsfforza.formats import chnk

    try:
        root = chnk.read_chunk(stream, 0, depth=0)
    except (ValueError, struct.error):
        return None
    vehc = next((e for e in root.entries if e.tag == "VEHC"), None)
    if vehc is None:
        return None
    from dsfforza.convert import engine_sound

    try:
        vsrt_ch = engine_sound._vsrt_children(stream, vehc)
    except (ValueError, struct.error):
        return None
    sbak_e = next((c for c in vsrt_ch or () if c.tag == "SBAK"), None)
    return chnk.leaf_bytes(stream, sbak_e) if sbak_e is not None else None


def _forza_sbak_ids(raw_sbak: bytes | None) -> frozenset[int]:
    if not raw_sbak:
        return frozenset()
    from dsfforza.convert import engine_sound

    try:
        is_forza, ids = engine_sound.bank_defined_ids(raw_sbak)
    except (ValueError, KeyError, struct.error):
        return frozenset()
    return ids if is_forza else frozenset()


def sp_sound_ids(source: bytes | bytearray | memoryview | Path) -> frozenset[int]:
    """Wwise IDs (bank, HIRC objects, layers, media) defined by a car.sp's Forza sound bank
    (empty when the car has no SBAK or keeps a vanilla host bank)."""
    if isinstance(source, (bytes, bytearray, memoryview)):
        if car_compression.is_compressed(source):
            info = car_compression.parse_dsfz(source)
            payload = car_compression.inflate_entry(source, info.entries[0])
            with memoryview(payload) as pmv:
                return _forza_sbak_ids(_vehc_sbak_mv(pmv, 0, info.entries[0].size))
        with memoryview(source) as mv:
            root = _raw_chnk_children(mv, 0, len(mv))
            if root is not None:
                vehc = next(((off, off + sz) for tag, off, sz in root if tag == b"VEHC"), None)
                return _forza_sbak_ids(_vehc_sbak_mv(mv, vehc[0], vehc[1]) if vehc else None)
        return _forza_sbak_ids(_stream_first_vehc_sbak(io.BytesIO(source)))
    path = Path(source)
    with path.open("rb") as stream:
        head = stream.read(4)
        stream.seek(0)
        if head == car_compression.MAGIC_DSFZ:
            return sp_sound_ids(stream.read())
        return _forza_sbak_ids(_stream_first_vehc_sbak(stream))


def _archive_sound_cache_path(cache_dir: Path | None = None) -> Path | None:
    uid_cache = _archive_uid_cache_path(cache_dir)
    if uid_cache is None:
        return None
    return uid_cache.with_name(f"{uid_cache.stem}-sound{uid_cache.suffix}")


def _read_archive_sound_cache(cache_key: str, sig: list, *, cache_dir: Path | None = None) -> frozenset[int] | None:
    path = _archive_sound_cache_path(cache_dir)
    if path is None or not path.is_file():
        return None
    raw = _fs.read_json(path)
    if not isinstance(raw, dict) or raw.get("format") != 1:
        return None
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return None
    item = entries.get(cache_key)
    if not isinstance(item, dict) or item.get("sig") != sig:
        return None
    return _decode_sound_ids(item.get("data"))


def _write_archive_sound_cache(
    cache_key: str, sig: list, ids: frozenset[int], *, cache_dir: Path | None = None
) -> None:
    path = _archive_sound_cache_path(cache_dir)
    if path is None or not ids:
        return
    raw = _fs.read_json(path) if path.is_file() else None
    entries = dict(raw["entries"]) if isinstance(raw, dict) and isinstance(raw.get("entries"), dict) else {}
    entries[cache_key] = {"sig": sig, "data": _encode_sound_ids(ids), "used": time.time()}
    if len(entries) > ARCHIVE_UID_CACHE_MAX:
        keep = sorted(
            entries.items(),
            key=lambda kv: kv[1].get("used", 0) if isinstance(kv[1], dict) else 0,
            reverse=True,
        )[:ARCHIVE_UID_CACHE_MAX]
        entries = dict(keep)
    with contextlib.suppress(OSError):
        _fs.write_atomic(path, json.dumps({"format": 1, "entries": entries}, sort_keys=True), keep_if_locked=True)


def _scan_archive_sound_ids(archive: Path, pck: Path | None) -> frozenset[int]:
    from dsfforza.convert import engine_sound
    from dsfforza.formats import chnk
    from dsfforza.formats import wwise_bank as wb

    ids: set[int] = set()
    found_bank = False
    with archive.open("rb") as stream:
        root = chnk.read_chunk(stream, 0, depth=0)
        for entry in root.entries:
            if entry.tag != "VEHC":
                continue
            vsrt_ch = engine_sound._vsrt_children(stream, entry)
            sbak_e = next((c for c in vsrt_ch or () if c.tag == "SBAK"), None)
            if sbak_e is None:
                continue
            with contextlib.suppress(ValueError, KeyError, struct.error):
                ids |= engine_sound.bank_ids(wb.Bank.parse(chnk.leaf_bytes(stream, sbak_e)))
                found_bank = True
    if pck is not None:
        with contextlib.suppress(OSError, ValueError, struct.error):
            ids |= engine_sound.pck_ids(pck)
            found_bank = True
    if found_bank:
        ids |= set(wb.KNOWN_IDS)
    return frozenset(ids)


def archive_sound_ids(archive: Path, *, game: Path | None = None, cache_dir: Path | None = None) -> frozenset[int]:
    """All Wwise IDs used by a vehicle archive's sound banks (and WWiseDefault.pck when
    present under `game`); empty when absent. Cached in memory and on disk by file stat."""
    if not archive.exists():
        return frozenset()
    from dsfforza.convert import engine_sound

    st = archive.stat()
    resolved = os.path.normcase(str(archive.resolve()))
    pck = engine_sound.find_pck(game) if game is not None else None
    if pck is not None:
        pst = pck.stat()
        pck_key = (os.path.normcase(str(pck.resolve())), pst.st_size, pst.st_mtime_ns)
    else:
        pck_key = ("", 0, 0)
    mem_key = (resolved, st.st_size, st.st_mtime_ns, *pck_key)
    cached = _ARCHIVE_SOUND_IDS_CACHE.get(mem_key)
    if cached is not None:
        return cached
    sig = [st.st_size, st.st_mtime_ns, pck_key[0], pck_key[1], pck_key[2]]
    disk_ids = _read_archive_sound_cache(resolved, sig, cache_dir=cache_dir)
    if disk_ids is not None:
        if len(_ARCHIVE_SOUND_IDS_CACHE) >= ARCHIVE_UID_CACHE_MAX:
            _ARCHIVE_SOUND_IDS_CACHE.clear()
        _ARCHIVE_SOUND_IDS_CACHE[mem_key] = disk_ids
        return disk_ids
    ids = _scan_archive_sound_ids(archive, pck)
    if len(_ARCHIVE_SOUND_IDS_CACHE) >= ARCHIVE_UID_CACHE_MAX:
        _ARCHIVE_SOUND_IDS_CACHE.clear()
    _ARCHIVE_SOUND_IDS_CACHE[mem_key] = ids
    _write_archive_sound_cache(resolved, sig, ids, cache_dir=cache_dir)
    return ids


def _format_uid_sample(uids: list[str], limit: int = 3) -> str:
    sample = ", ".join(uids[:limit])
    return f"{len(uids)} UID(s), e.g. {sample}"


def _format_sound_sample(ids: list[str], limit: int = 3) -> str:
    sample = ", ".join(ids[:limit])
    return f"{len(ids)} Wwise ID(s), e.g. {sample}"


_PORTED_ROW = re.compile(r'\[(\d+)\]\s*=\s*\{[^}]*?media\s*=\s*"([^"]+)"[^}]*?game\s*=\s*"([^"]*)"')


def merged_cars(ported: Path) -> dict[str, int]:
    """{key: ID} of a merged install's cars (port_car.lua_snippet's ported.lua rows; a merged
    install is what install.ps1 did before packages)."""
    if not ported.exists():
        return {}
    text = ported.read_text(encoding="utf-8", errors="replace")
    return {dsfcar.key_of(game or "fh1", media): int(i) for i, media, game in _PORTED_ROW.findall(text)}


def _write_text(path: Path, text: str) -> None:
    _fs.write_atomic(path, text)


def _replace_folder(source: Path, target: Path) -> None:
    """Allow a short-lived Windows handle on a freshly staged or moved folder to close."""
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            source.replace(target)
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32):  # access denied, sharing violation
                raise
            time.sleep(delay)
        else:
            return
    source.replace(target)  # propagate a persistent lock to the transaction's rollback


def _lua_string(text) -> str:
    """A Lua string literal: backslash, quote and every control character escaped (a raw
    CR or LF inside a quoted string is a Lua syntax error; \\ddd is Lua's decimal escape,
    always three digits so a following digit isn't read into it)."""
    out = []
    for ch in str(text):
        if ch in ('"', "\\"):
            out.append("\\" + ch)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\{ord(ch):03d}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


class Manager:
    """The state of one game folder; every change writes the state and the outputs again."""

    def __init__(self, game: Path, archive: Path | None = None, log=print, gui_base: Path | None = None):
        self.game = Path(game)
        self.cars_dir = self.game / CARS_DIR
        self.archive = archive or self.game / ARCHIVE
        self.gui_base = Path(gui_base) if gui_base else self.game  # the game files car_gui starts from
        self.defer_gui = False  # batch(): defer state/list/GUI/traffic writes transactionally to batch exit
        self._batch_depth = 0
        self._batch_seq = 0
        self._batch_flushed = False
        self._batch_atomic = False
        self._dirty = False
        self._batch_pending: list[tuple] = []
        self.log = log
        self._manifests: dict[str, dict | None] = {}  # key -> its car.json, read once
        self._car_uids: dict[str, tuple[str | None, frozenset[bytes]]] = {}
        self._uid_owners: dict[bytes, set[str]] | None = None
        self._car_sound_ids: dict[str, tuple[str | None, frozenset[int]]] = {}
        self._sound_owners: dict[int, set[str]] | None = None
        self._emblem_lock = threading.Lock()
        self._emblem_sources: dict[str, Path] | None = None
        path = self.cars_dir / STATE
        if path.exists():
            self.state = json.loads(path.read_text(encoding="utf-8"))
            self.state.pop("merged", None)  # a state from before packages-only installs: its IDs are in "ids"
            if self.state.get("format") == 1:
                self._upgrade_from_1(path)
            if self.state.get("format") != STATE_FORMAT:
                raise SystemExit(f"{path}: state format {self.state.get('format')}, this manager knows {STATE_FORMAT}")
        else:
            self.state = {"format": STATE_FORMAT, "ids": {}, "cars": {}}

    # --- state ---

    def _upgrade_from_1(self, path: Path) -> None:
        """Format 1 kept each car's whole manifest in the state, a copy of the car's car.json.
        Format 2 keeps what the manager owns (CAR_FIELDS) and reads the rest from car.json. The
        upgrade writes car.json from the state where a car's folder lacks it, then the state."""
        for key, car in self.state["cars"].items():
            manifest = car.get("manifest")
            folder = self.cars_dir / key
            if isinstance(manifest, dict) and folder.is_dir() and not (folder / dsfcar.MANIFEST).exists():
                _write_text(folder / dsfcar.MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
            self.state["cars"][key] = {k: car[k] for k in CAR_FIELDS if k in car}
        self.state["format"] = STATE_FORMAT
        _write_text(path, json.dumps(self.state, indent=1, sort_keys=True) + "\n")
        self.log(f"{path}: state format 1 -> {STATE_FORMAT} ({len(self.state['cars'])} cars; manifests in car.json)")

    def manifest(self, key: str) -> dict | None:
        """The installed car's manifest, its folder's car.json; None when it is missing or
        isn't JSON (verify reports it, and the car is left out of the outputs)."""
        if key not in self._manifests:
            try:
                m = json.loads((self.cars_dir / key / dsfcar.MANIFEST).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                m = None
            self._manifests[key] = m if isinstance(m, dict) else None
        return self._manifests[key]

    def builder(self, key: str) -> str | None:
        """The installed car's converter builder version (car.json source.builder), or None."""
        return dsfcar.builder_of(self.manifest(key))

    def key_clash(self, key: str) -> str | None:
        """A known key that differs from `key` only in case: on Windows both name the same
        package folder."""
        folded = key.casefold()
        known = set(self.state["ids"]) | set(self.state["cars"])
        return next((k for k in sorted(known) if k != key and k.casefold() == folded), None)

    def taken(self) -> set[int]:
        return archive_ids(self.archive) | reserved_ids() | set(self.state["ids"].values())

    def allocate(self, key: str) -> int:
        ids = self.state["ids"]
        if key in ids:
            model_id = ids[key]
        else:
            taken = self.taken()
            model_id = next((i for i in id_order() if i not in taken), None)
            if model_id is None:
                raise SystemExit(f"no free model ID below {MAX_INSTALLED_ID + 1} for {key}")
        # Reservations from seed, previous installs and reassignment all
        # pass through here. On refusal keep the original map unchanged.
        if requirements := id_requirements(model_id):
            self.require_plugin(requirements, key)
        ids[key] = model_id
        return model_id

    def sp_path(self, key: str) -> Path:
        """The installed form, in the car's folder under the package's name for it."""
        return self.cars_dir / key / dsfcar.CAR

    def car_uids(
        self,
        key: str,
        *,
        expected_sha: str | None = None,
        warn_missing: bool = False,
    ) -> frozenset[bytes] | None:
        """Defined resource and MODL part UIDs of an installed car, reading the manager.json
        cache when its sha256 matches and falling back to car.sp on disk for older states.
        Returns None when uncached and car.sp is absent (e.g. Web Builder staging)."""
        car = self.state["cars"].get(key)
        if not isinstance(car, dict):
            return None
        want_sha = expected_sha if expected_sha is not None else car.get("sha256")
        mem = self.__dict__.setdefault("_car_uids", {})
        hit = mem.get(key)
        if hit is not None and hit[0] == want_sha:
            return hit[1]
        cached_map = self.state.get("uids")
        if isinstance(cached_map, dict):
            entry = cached_map.get(key)
            if isinstance(entry, dict) and entry.get("sha256") == want_sha:
                decoded = _decode_uids(entry.get("data"))
                if decoded is not None:
                    mem[key] = (want_sha, decoded)
                    return decoded
        sp = self.sp_path(key)
        if not sp.is_file():
            if warn_missing:
                self.log(f"{key}: no cached UIDs and {sp} is missing; skipped in UID clash check")
            return None
        try:
            uids = sp_uids(sp)
        except (OSError, ValueError, struct.error):
            return None
        mem[key] = (want_sha, uids)
        return uids

    def _uid_owner_index(self) -> dict[bytes, set[str]]:
        """Lazy reverse index {uid_bytes: {installed keys}} across installed cars."""
        owners: dict[bytes, set[str]] | None = self.__dict__.get("_uid_owners")
        if owners is not None:
            return owners
        owners = {}
        for key in sorted(self.state["cars"]):
            uids = self.car_uids(key, warn_missing=True)
            if uids:
                for u in uids:
                    owners.setdefault(u, set()).add(key)
        self._uid_owners = owners
        return owners

    def _drop_key_from_uid_index(self, key: str) -> None:
        owners: dict[bytes, set[str]] | None = self.__dict__.get("_uid_owners")
        if owners is None:
            return
        prev = self.__dict__.get("_car_uids", {}).get(key)
        if prev is None:
            # The index only contains keys with cached IDs. New cars have nothing
            # to drop, and resetting here would reindex the roster on every insert.
            return
        for u in prev[1]:
            bucket = owners.get(u)
            if bucket is not None:
                bucket.discard(key)
                if not bucket:
                    del owners[u]

    def _set_cached_uids(self, key: str, sha: str, uids: frozenset[bytes]) -> None:
        self._drop_key_from_uid_index(key)
        self.__dict__.setdefault("_car_uids", {})[key] = (sha, uids)
        owners: dict[bytes, set[str]] | None = self.__dict__.get("_uid_owners")
        if owners is not None:
            for u in uids:
                owners.setdefault(u, set()).add(key)

    def _invalidate_uid_cache(self, key: str, *, reset_index: bool = False) -> None:
        if reset_index:
            self._uid_owners = None
        else:
            self._drop_key_from_uid_index(key)
        self.__dict__.get("_car_uids", {}).pop(key, None)

    def _check_uid_clashes(self, key: str, uids: frozenset[bytes]) -> None:
        """Refuse installing `key` when any resource or MODL part UID it defines clashes with
        the base vehicle archive or another installed package (same-key upgrades are allowed).
        Never bypassed by --force because colliding UIDs corrupt Driver.exe's global tables."""
        if not uids:
            return
        parts: list[str] = []
        arch_shared = sorted(u.hex() for u in (uids & archive_uids(self.archive)))
        if arch_shared:
            parts.append(f"{self.archive} ({_format_uid_sample(arch_shared)})")
        by_car: dict[str, list[str]] = {}
        owners = self._uid_owner_index()
        for u in uids:
            for other in owners.get(u, ()):
                if other != key:
                    by_car.setdefault(other, []).append(u.hex())
        for other, shared in sorted(by_car.items()):
            shared.sort()
            parts.append(f"{other} ({_format_uid_sample(shared)})")
        if parts:
            raise SystemExit(f"{key}: resource/part UID clash with {'; '.join(parts)}; not installed")

    def car_sound_ids(
        self,
        key: str,
        *,
        expected_sha: str | None = None,
        warn_missing: bool = False,
    ) -> frozenset[int] | None:
        """Defined Wwise IDs of an installed car's Forza sound bank, reading manager.json's
        cache when its sha256 matches and falling back to car.sp on disk for older states."""
        car = self.state["cars"].get(key)
        if not isinstance(car, dict):
            return None
        want_sha = expected_sha if expected_sha is not None else car.get("sha256")
        mem = self.__dict__.setdefault("_car_sound_ids", {})
        hit = mem.get(key)
        if hit is not None and hit[0] == want_sha:
            return hit[1]
        cached_map = self.state.get("sound_ids")
        if isinstance(cached_map, dict):
            entry = cached_map.get(key)
            if isinstance(entry, dict) and entry.get("sha256") == want_sha:
                decoded = _decode_sound_ids(entry.get("data"))
                if decoded is not None:
                    mem[key] = (want_sha, decoded)
                    return decoded
        sp = self.sp_path(key)
        if not sp.is_file():
            if warn_missing:
                self.log(f"{key}: no cached sound IDs and {sp} is missing; skipped in Wwise ID clash check")
            return None
        try:
            ids = sp_sound_ids(sp)
        except (OSError, ValueError, struct.error):
            return None
        mem[key] = (want_sha, ids)
        return ids

    def _sound_owner_index(self) -> dict[int, set[str]]:
        owners: dict[int, set[str]] | None = self.__dict__.get("_sound_owners")
        if owners is not None:
            return owners
        owners = {}
        for key in sorted(self.state["cars"]):
            ids = self.car_sound_ids(key, warn_missing=True)
            if ids:
                for i in ids:
                    owners.setdefault(i, set()).add(key)
        self._sound_owners = owners
        return owners

    def _drop_key_from_sound_index(self, key: str) -> None:
        owners: dict[int, set[str]] | None = self.__dict__.get("_sound_owners")
        if owners is None:
            return
        prev = self.__dict__.get("_car_sound_ids", {}).get(key)
        if prev is None:
            # As for UIDs, a new key has no previous owners to remove.
            return
        for i in prev[1]:
            bucket = owners.get(i)
            if bucket is not None:
                bucket.discard(key)
                if not bucket:
                    del owners[i]

    def _set_cached_sound_ids(self, key: str, sha: str, ids: frozenset[int]) -> None:
        self._drop_key_from_sound_index(key)
        self.__dict__.setdefault("_car_sound_ids", {})[key] = (sha, ids)
        owners: dict[int, set[str]] | None = self.__dict__.get("_sound_owners")
        if owners is not None:
            for i in ids:
                owners.setdefault(i, set()).add(key)

    def _invalidate_sound_cache(self, key: str, *, reset_index: bool = False) -> None:
        if reset_index:
            self._sound_owners = None
        else:
            self._drop_key_from_sound_index(key)
        self.__dict__.get("_car_sound_ids", {}).pop(key, None)

    def _check_sound_clashes(self, key: str, sound_ids: frozenset[int]) -> None:
        """Refuse installing `key` when any Forza Wwise sound ID it defines clashes with
        the base archive/WWiseDefault.pck or another installed package (same-key upgrades ok).
        Never bypassed by --force because Wwise indexes banks, objects and media globally."""
        if not sound_ids:
            return
        parts: list[str] = []
        arch_shared = sorted(f"{i:08x}" for i in (sound_ids & archive_sound_ids(self.archive, game=self.gui_base)))
        if arch_shared:
            parts.append(f"{self.archive} ({_format_sound_sample(arch_shared)})")
        by_car: dict[str, list[str]] = {}
        owners = self._sound_owner_index()
        for i in sound_ids:
            for other in owners.get(i, ()):
                if other != key:
                    by_car.setdefault(other, []).append(f"{i:08x}")
        for other, shared in sorted(by_car.items()):
            shared.sort()
            parts.append(f"{other} ({_format_sound_sample(shared)})")
        if parts:
            raise SystemExit(f"{key}: Wwise sound ID clash with {'; '.join(parts)}; not installed")

    def listed(self) -> dict[int, str]:
        """{ID: path} the plugin's list should hold: the enabled packages, less those without a
        readable car.json (packages.lua and the GUI files are made from it)."""
        return {
            c["id"]: str(CARS_DIR / k / dsfcar.CAR).replace("/", "\\")
            for k, c in self.state["cars"].items()
            if c["enabled"] and self.manifest(k) is not None
        }

    def save_state(self) -> None:
        """manager.json alone (the traffic settings' changes need no other file of save's)."""
        if self._batch_atomic:
            raise RuntimeError("save_state() is not allowed inside an atomic batch")
        _write_text(self.cars_dir / STATE, json.dumps(self.state, indent=1, sort_keys=True) + "\n")

    def _write_state_and_lists(self) -> list[tuple[int, str]]:
        """Persist manager.json, cars.txt, and packages.lua atomically as a group: stage all
        three texts in memory and snapshot prior files so a failure on cars.txt or packages.lua
        restores earlier published files cleanly; returns sorted enabled [(id, key)]."""
        for key in self.state["cars"]:
            if self.manifest(key) is None:
                self.log(f"{key}: no readable {dsfcar.MANIFEST} in its folder; left out (install the package again)")
        state_text = json.dumps(self.state, indent=1, sort_keys=True) + "\n"
        listed = self.listed()
        lines = ["# written by dsff car_manager; one line per enabled car: model ID, package (game folder relative)"]
        lines += [f"{i} {path}" for i, path in sorted(listed.items())]
        list_text = "\n".join(lines) + "\n"
        by_id = {c["id"]: k for k, c in self.state["cars"].items()}
        enabled = [(i, by_id[i]) for i in sorted(listed)]
        lua_text = self.lua(enabled)

        targets = [
            (self.cars_dir / STATE, state_text),
            (self.cars_dir / LIST, list_text),
            (self.game / LUA, lua_text),
        ]
        snapshots: list[tuple[Path, bytes | None]] = []
        for path, _text in targets:
            snapshots.append((path, path.read_bytes() if path.is_file() else None))
        written: list[tuple[Path, bytes | None]] = []
        try:
            for (path, text), (_sp, prev) in zip(targets, snapshots, strict=True):
                _write_text(path, text)
                written.append((path, prev))
        except BaseException:
            for path, prev in reversed(written):
                with contextlib.suppress(OSError):
                    if prev is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        tmp = path.with_name(path.name + ".rollback.tmp")
                        tmp.write_bytes(prev)
                        tmp.replace(path)
            raise
        return enabled

    def _snapshot_id_caches(self, key: str) -> tuple:
        had_uids = "uids" in self.state
        old_uids = self.state["uids"].get(key) if isinstance(self.state.get("uids"), dict) else None
        had_sound = "sound_ids" in self.state
        old_sound = self.state["sound_ids"].get(key) if isinstance(self.state.get("sound_ids"), dict) else None
        return (old_uids, had_uids, old_sound, had_sound)

    def _restore_state_field(self, field: str, key: str, old_val: dict | None, *, had_field: bool) -> None:
        if old_val is not None:
            self.state.setdefault(field, {})[key] = old_val
        elif isinstance(self.state.get(field), dict):
            self.state[field].pop(key, None)
            if not self.state[field] and not had_field:
                del self.state[field]

    def _restore_id_caches(self, key: str, snap: tuple) -> None:
        old_uids, had_uids, old_sound, had_sound = snap
        self._restore_state_field("uids", key, old_uids, had_field=had_uids)
        self._restore_state_field("sound_ids", key, old_sound, had_field=had_sound)
        self._invalidate_uid_cache(key, reset_index=True)
        self._invalidate_sound_cache(key, reset_index=True)

    def _rollback_pending(self, pending: list[tuple]) -> None:
        """Undo every uncommitted batch operation in strict LIFO order."""
        for item in reversed(pending):
            op = item[0]
            if op == "install":
                _, key, folder, backup, moved, old, id_snap, new_key = item
                shutil.rmtree(folder, ignore_errors=True)
                if moved and backup.exists():
                    _replace_folder(backup, folder)
                self._manifests.pop(key, None)
                if old is not None:
                    self.state["cars"][key] = old
                else:
                    self.state["cars"].pop(key, None)
                if new_key:
                    self.state["ids"].pop(key, None)
                self._restore_id_caches(key, id_snap)
            elif op == "enabled":
                _, key, old_enabled = item
                if key in self.state["cars"]:
                    self.state["cars"][key]["enabled"] = old_enabled
            elif op == "remove":
                _, key, folder, gone, old, id_snap = item
                if gone is not None and gone.exists():
                    shutil.rmtree(folder, ignore_errors=True)
                    _replace_folder(gone, folder)
                self._manifests.pop(key, None)
                self.state["cars"][key] = old
                self._restore_id_caches(key, id_snap)
            elif op == "reassign":
                _, key, old_id = item
                if key in self.state["cars"]:
                    self.state["cars"][key]["id"] = old_id
                self.state["ids"][key] = old_id

    @staticmethod
    def _rmtree_many(paths: list[Path], *, ignore_errors: bool = True) -> None:
        if not paths:
            return
        if len(paths) >= 4:
            from concurrent.futures import ThreadPoolExecutor

            workers = min(8, os.cpu_count() or 8, len(paths))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(lambda p: shutil.rmtree(p, ignore_errors=ignore_errors), paths))
        else:
            for p in paths:
                shutil.rmtree(p, ignore_errors=ignore_errors)

    @classmethod
    def _cleanup_pending_backups(cls, pending: list[tuple]) -> None:
        dirs = [item[3] for item in pending if item[0] == "install" or (item[0] == "remove" and item[3] is not None)]
        cls._rmtree_many(dirs, ignore_errors=True)

    def _flush_batch_state(self) -> list[tuple[int, str]]:
        """Durably write manager.json/cars.txt/packages.lua for all pending batch commits,
        rolling back every pending folder swap and state file if persistence fails, then
        remove rollback backups."""
        pending = list(self._batch_pending)
        try:
            enabled = self._write_state_and_lists()
        except BaseException:
            if pending:
                self._batch_pending.clear()
                self._rollback_pending(pending)
            raise
        self._batch_pending.clear()
        self._cleanup_pending_backups(pending)
        return enabled

    def save(self) -> None:
        """The state, the plugin's list and packages.lua.

        Always persists manager.json, cars.txt, and packages.lua durably (and flushes any
        pending transactional batch backups before returning). Inside `batch()`, defers
        expensive GUI generation and traffic refresh until batch exit. Refused inside
        `batch(atomic=True)` so an atomic batch cannot commit prematurely."""
        if self._batch_atomic:
            raise RuntimeError("explicit save() is not allowed inside an atomic batch")
        enabled = self._flush_batch_state()
        if self.defer_gui:
            self._batch_flushed = True
            self._dirty = True
            return
        self._dirty = False
        self.generate_gui(enabled)
        self.write_traffic()

    def write_traffic(self) -> None:
        """Refresh traffic for car changes; optional live-pool failures are logged."""
        from dsfforza.build import traffic

        for r in traffic.TrafficControl(self).write(strict=False):
            for note in r.notes:
                self.log(f"traffic: {r.name}: {note}")

    @contextlib.contextmanager
    def batch(self, *, atomic: bool = False):
        """Defer manager.json, cars.txt, packages.lua, GUI, and traffic writes until outermost
        exit while keeping rollback backups for every pending install/upgrade/remove.

        - When `atomic=False` (default, preserving CLI multi-car install semantics): completed
          changes before an error are flushed once on exit (and GUI/traffic refreshed once for
          what succeeded), while any persistence failure on manager.json/cars.txt/packages.lua
          rolls back all uncommitted folders and state files atomically.
        - When `atomic=True`: commits ONLY on clean outermost exit; any exception inside the
          batch (or nested batch savepoint) rolls back all uncommitted changes in reverse order."""
        start_len = len(self._batch_pending)
        prev_atomic = self._batch_atomic
        prev_dirty = self._dirty
        effective_atomic = atomic or prev_atomic
        if self._batch_depth == 0:
            self._batch_flushed = False
        self._batch_atomic = effective_atomic
        self._batch_depth += 1
        self.defer_gui = True
        failed = False
        try:
            yield self
        except BaseException:
            failed = True
            if effective_atomic:
                if len(self._batch_pending) > start_len:
                    to_undo = self._batch_pending[start_len:]
                    del self._batch_pending[start_len:]
                    self._rollback_pending(to_undo)
                self._dirty = prev_dirty
            raise
        finally:
            self._batch_depth -= 1
            self._batch_atomic = prev_atomic
            if self._batch_depth == 0:
                self.defer_gui = False
                if not (failed and effective_atomic):
                    enabled: list[tuple[int, str]] | None = None
                    if self._batch_pending:
                        try:
                            enabled = self._flush_batch_state()
                        except BaseException:
                            if not self._batch_flushed:
                                self._dirty = False
                            raise
                    if self._dirty:
                        self._dirty = False
                        if enabled is None:
                            listed = self.listed()
                            by_id = {c["id"]: k for k, c in self.state["cars"].items()}
                            enabled = [(i, by_id[i]) for i in sorted(listed)]
                        self.generate_gui(enabled)
                        self.write_traffic()

    def has_gui_files(self) -> bool:
        """Whether the game's GUI files are there for car_gui to start from."""
        from dsfforza.build import car_gui

        return (self.gui_base / car_gui.GUI).exists() and (self.gui_base / car_gui.FONTS).exists()

    def require_gui_data(self) -> None:
        """Stop before a change when the GUI copies would be made without the vanilla vehicleStats
        (gui_assets.require_vanilla_stats, issue #544), so a refusal writes nothing."""
        if self.has_gui_files():
            from dsfforza.game import gui_assets

            gui_assets.require_vanilla_stats()

    def generate_gui(self, enabled: list[tuple[int, str]]) -> None:
        """The enabled cars' pictures, badges, plates and names (car_gui), when the game's GUI
        files are there to start from."""
        from dsfforza.build import car_gui

        if not self.has_gui_files():
            self.log(f"no {car_gui.GUI} and {car_gui.FONTS} in {self.gui_base}: no garage pictures, badges or plates")
            return
        cars = [{"id": i, "key": k, "manifest": self.manifest(k), "folder": self.cars_dir / k} for i, k in enabled]
        caps = plugin_capabilities(self.game / PLUGIN) or set()
        car_gui.generate(self.game, cars, base=self.gui_base, log=self.log, capabilities=caps)

    def lua(self, enabled: list[tuple[int, str]]) -> str:
        """packages.lua: what ported.lua gives register.lua per car, for the enabled packages."""
        rows = []
        for i, key in enabled:
            m = self.manifest(key)
            n, g, src = m["names"], m.get("garage", {}), m.get("source", {})
            fields = (
                [
                    f"host = {m['car']['host']}",
                    f"key = {_lua_string(key)}",
                    f"media = {_lua_string(src.get('media') or key)}",
                    f"name = {_lua_string(n['display'])}",
                    f"make = {_lua_string(n['make'])}",
                    f"model = {_lua_string(n['model'])}",
                    f"year = {_lua_string(n.get('year') or '')}",
                    f"game = {_lua_string(src.get('game') or '')}",
                ]
                + [f"{k} = {g[k]}" for k in ("speed", "strength", "drift") if k in g]
                + [f"{k} = {_lua_string(g[k])}" for k in dsfcar.GARAGE_STR_KEYS if k in g]
                + [f"{k} = {g[k]}" for k in dsfcar.GARAGE_INT_KEYS if k in g]
            )
            rows.append(f"\t\t[{i}] = {{ " + ", ".join(fields) + " },")
        return "\n".join(
            [
                "-- Written by dsff car_manager (src/dsfforza/build/car_manager.py); do not edit.",
                "-- vehicleStats entries of the enabled car packages, as ported.lua's (register.lua",
                "-- copies each host's entry and sets these fields).",
                "return {",
                "\tcars = {",
                *rows,
                "\t},",
                "}",
                "",
            ]
        )

    # --- the plugin ---

    def require_plugin(self, requires, what: str) -> None:
        """Refuse (before anything is written) unless the installed dsfcars.asi has what the
        cars need: MANAGER_NEEDS for every car, and what their packages' `requires` list. A
        plugin from before "archive.ids" would serve car.sp's builder ID under the listed one."""
        check_plugin(self.game / PLUGIN, requires, what)

    # --- commands ---

    def install(
        self,
        package: Path,
        *,
        force: bool = False,
        summary: dsfcar.CarSpSummary | None = None,
    ) -> str:
        """Install or upgrade one package; returns its key.

        `force` allows downgrading over a newer installed version; it never bypasses plugin,
        case-folded key, model-ID or resource/part UID clash refusals.
        `summary`, when given for a freshly built package, skips redundant DSFZ re-inflation.
        """
        manifest, car_sp, images, uids, sound_ids = dsfcar.read_for_install(package, summary=summary)
        return self._install_loaded(
            manifest,
            car_sp,
            images,
            force=force,
            uids=uids,
            sound_ids=sound_ids,
            car_sha256=manifest["car"]["sha256"],
        )

    def _install_loaded(
        self,
        manifest: dict,
        car_sp: bytes,
        images: dict,
        *,
        force: bool = False,
        uids: frozenset[bytes] | None = None,
        sound_ids: frozenset[int] | None = None,
        car_sha256: str | None = None,
        pre_staged: Path | None = None,
    ) -> str:
        """Install an already-validated `(manifest, car_sp, images)` package."""
        key = manifest["key"]
        self.require_plugin(manifest["requires"], key)
        clash = self.key_clash(key)
        if clash:
            raise SystemExit(f"{key}: {clash} differs only in case and would share its files; not installed")
        old = self.state["cars"].get(key)
        old_builder = self.builder(key) if old else None
        if old and old["version"] > manifest["version"] and not force:
            raise SystemExit(f"{key}: version {old['version']} is installed, the package is {manifest['version']}")
        car_uids = sp_uids(car_sp) if uids is None else uids
        self._check_uid_clashes(key, car_uids)
        car_sounds = sp_sound_ids(car_sp) if sound_ids is None else sound_ids
        self._check_sound_clashes(key, car_sounds)
        new_key = key not in self.state["ids"]
        model_id = self.allocate(key)
        if model_id in archive_ids(self.archive):
            if new_key:
                del self.state["ids"][key]
            raise SystemExit(f"{key}: ID {model_id} is in {self.archive} (another mod's car?); not installed")
        entry = {
            "id": model_id,
            "version": manifest["version"],
            "enabled": old["enabled"] if old else True,
            "sha256": "",
        }
        try:
            self._commit(
                key,
                manifest,
                car_sp,
                images,
                entry,
                old,
                uids=car_uids,
                sound_ids=car_sounds,
                car_sha256=car_sha256,
                new_key=new_key,
                pre_staged=pre_staged,
            )
        except BaseException:
            if new_key:
                self.state["ids"].pop(key, None)
            raise
        self._record_emblem_source(images.get(dsfcar.EMBLEM), self.cars_dir / key / dsfcar.EMBLEM)
        if old:
            new_builder = dsfcar.builder_of(manifest)
            if old["version"] == manifest["version"] and old_builder != new_builder and (old_builder or new_builder):
                how = (
                    f"upgraded from version {old['version']} ({old_builder or 'unknown'} -> {new_builder or 'unknown'})"
                )
            else:
                how = f"upgraded from version {old['version']}"
        else:
            how = "installed"
        self.log(f"{key}: {how} as ID {model_id} ({manifest['names']['display']})")
        return key

    def _rollback_commit(
        self,
        key: str,
        folder: Path,
        staged: Path,
        backup: Path,
        old_copy: dict | None,
        id_snap,
        *,
        moved: bool,
        new_key: bool,
    ) -> None:
        if not staged.exists():
            shutil.rmtree(folder, ignore_errors=True)
        if moved:
            _replace_folder(backup, folder)
        shutil.rmtree(staged, ignore_errors=True)
        self._manifests.pop(key, None)  # read again from the folder that is back
        if old_copy is not None:
            self.state["cars"][key] = old_copy
        else:
            self.state["cars"].pop(key, None)
        if new_key:
            self.state["ids"].pop(key, None)
        self._restore_id_caches(key, id_snap)
        if not self.defer_gui:
            self.save()

    def _commit(
        self,
        key: str,
        manifest: dict,
        car_sp: bytes,
        images: dict,
        entry: dict,
        old: dict | None,
        *,
        uids: frozenset[bytes] | None = None,
        sound_ids: frozenset[int] | None = None,
        car_sha256: str | None = None,
        new_key: bool = False,
        pre_staged: Path | None = None,
    ) -> None:
        """Stage the car's folder next to the installed one (<key>.new), then swap it in and
        save the state (or defer durably inside `batch()` with a unique rollback backup until
        the batch commits); on any failure the installed folder and state are put back."""
        folder = self.cars_dir / key
        staged = pre_staged if pre_staged is not None else folder.with_name(key + ".new")
        legacy_backup = folder.with_name(key + ".old")
        if legacy_backup.exists() and not folder.exists():
            _replace_folder(legacy_backup, folder)  # an earlier swap stopped half-way
        if self.defer_gui:
            seq = self._batch_seq
            self._batch_seq += 1
            backup = folder.with_name(f"{key}.tx{seq}.old")
        else:
            backup = legacy_backup
        shutil.rmtree(backup, ignore_errors=True)
        old_copy = dict(old) if old is not None else None
        id_snap = self._snapshot_id_caches(key)
        try:
            if pre_staged is None:
                shutil.rmtree(staged, ignore_errors=True)
                staged.mkdir(parents=True)
                self._stage(staged, manifest, car_sp, images)
            entry["sha256"] = dsfcar.sha256(car_sp) if car_sha256 is None else car_sha256
            car_uids = sp_uids(car_sp) if uids is None else uids
            car_sounds = sp_sound_ids(car_sp) if sound_ids is None else sound_ids
            new_uids = {"sha256": entry["sha256"], "data": _encode_uids(car_uids)}
            new_sounds = {"sha256": entry["sha256"], "data": _encode_sound_ids(car_sounds)}
        except BaseException:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        moved = False
        try:
            if folder.exists():
                _replace_folder(folder, backup)
                moved = True
            _replace_folder(staged, folder)
            self.state["cars"][key] = entry
            self.state.setdefault("uids", {})[key] = new_uids
            self.state.setdefault("sound_ids", {})[key] = new_sounds
            self._manifests[key] = manifest
            self._set_cached_uids(key, entry["sha256"], car_uids)
            self._set_cached_sound_ids(key, entry["sha256"], car_sounds)
            if self.defer_gui:
                self._dirty = True
                self._batch_pending.append(("install", key, folder, backup, moved, old_copy, id_snap, new_key))
                return
            self.save()
        except BaseException:
            # The new folder goes if it got in place; the old one comes back.
            self._rollback_commit(key, folder, staged, backup, old_copy, id_snap, moved=moved, new_key=new_key)
            raise
        shutil.rmtree(backup, ignore_errors=True)

    def _emblem_index(self) -> dict[str, Path]:
        """Lazily map emblem SHA-256 -> an existing installed emblem.dds path for hardlink dedup."""
        sources = self.__dict__.get("_emblem_sources")
        if sources is None:
            sources = {}
            for k in sorted(self.state.get("cars", ())):
                p = self.cars_dir / k / dsfcar.EMBLEM
                if p.is_file():
                    with contextlib.suppress(OSError):
                        sources.setdefault(_fs.sha256_file(p), p)
            self._emblem_sources = sources
        return sources

    def _record_emblem_source(self, data: bytes | None, path: Path) -> None:
        if data is None:
            return
        lock = self.__dict__.get("_emblem_lock")
        if lock is None:
            lock = self._emblem_lock = threading.Lock()
        digest = dsfcar.sha256(data)
        with lock:
            self._emblem_index()[digest] = path

    def _write_dedup_emblem(self, dst: Path, data: bytes) -> None:
        """Hardlink identical emblem.dds files across installed cars (NTFS saves ~99.7% on 721 cars),
        falling back to a direct write on filesystems without hardlinks."""
        lock = self.__dict__.get("_emblem_lock")
        if lock is None:
            lock = self._emblem_lock = threading.Lock()
        digest = dsfcar.sha256(data)
        with lock:
            sources = self._emblem_index()
            src = sources.get(digest)
            if src is not None and src != dst:
                try:
                    if src.is_file() and src.stat().st_size == len(data):
                        os.link(src, dst)
                        return
                except OSError:
                    pass
                sources.pop(digest, None)
            dst.write_bytes(data)
            sources.setdefault(digest, dst)

    def _stage(self, folder: Path, manifest: dict, car_sp: bytes, images: dict) -> None:
        """The package's files as they are. car.sp keeps its builder's model ID (the plugin
        writes the listed ID into the data it serves), so it stays the package's own bytes
        and its car.sha256 checks it."""
        (folder / dsfcar.CAR).write_bytes(car_sp)
        for name, data in images.items():
            if name == dsfcar.EMBLEM:
                self._write_dedup_emblem(folder / name, data)
            else:
                (folder / name).write_bytes(data)
        _write_text(folder / dsfcar.MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")

    def _car(self, key: str) -> dict:
        if key not in self.state["cars"]:
            raise SystemExit(f"{key} is not installed")
        return self.state["cars"][key]

    def requires(self, key: str) -> list[str]:
        """What an installed car's package asks of the plugin (its manifest's `requires`)."""
        car = self._car(key)
        return [*((self.manifest(key) or {}).get("requires") or []), *id_requirements(car["id"])]

    def set_enabled(self, key: str, *, enabled: bool) -> None:
        if enabled:
            self.require_plugin(self.requires(key), key)
        car = self._car(key)
        with self.batch(atomic=True):
            self._batch_pending.append(("enabled", key, car["enabled"]))
            car["enabled"] = enabled
            self._dirty = True
        self.log(f"{key}: {'enabled' if enabled else 'disabled'} (ID {car['id']})")

    def _set_aside(self, key: str, suffix: str = ".removed") -> Path | None:
        """Move the car's folder out of the way (<key>.removed) for deleting; returns it. The
        move fails as a whole while the game has a file in it open, before anything changes."""
        folder = self.cars_dir / key
        if not folder.exists():
            return None
        gone = folder.with_name(key + suffix)
        shutil.rmtree(gone, ignore_errors=True)  # an earlier delete's leftover
        _replace_folder(folder, gone)
        return gone

    def _drop_state_uids(self, key: str) -> None:
        for field in ("uids", "sound_ids"):
            if isinstance(self.state.get(field), dict):
                self.state[field].pop(key, None)
                if not self.state[field]:
                    del self.state[field]
        self._invalidate_uid_cache(key)
        self._invalidate_sound_cache(key)

    def remove(self, key: str) -> None:
        car = dict(self._car(key))
        folder = self.cars_dir / key
        id_snap = self._snapshot_id_caches(key)
        if self.defer_gui:
            seq = self._batch_seq
            self._batch_seq += 1
            gone = self._set_aside(key, suffix=f".tx{seq}.removed")
            del self.state["cars"][key]
            self._manifests.pop(key, None)
            self._drop_state_uids(key)
            self._dirty = True
            self._batch_pending.append(("remove", key, folder, gone, car, id_snap))
            self.log(f"{key}: removed; ID {car['id']} stays reserved for it")
            return
        gone = self._set_aside(key)
        try:
            del self.state["cars"][key]
            self._manifests.pop(key, None)
            self._drop_state_uids(key)
            self.save()
        except BaseException:
            if gone is not None and gone.exists():
                shutil.rmtree(folder, ignore_errors=True)
                _replace_folder(gone, folder)
            self.state["cars"][key] = car
            self._manifests.pop(key, None)
            self._restore_id_caches(key, id_snap)
            with contextlib.suppress(Exception):
                self.save()
            raise
        if gone:
            shutil.rmtree(gone)
        self.log(f"{key}: removed; ID {car['id']} stays reserved for it")

    def uninstall(self, *, forget_ids: bool = False) -> None:
        """Every file the manager wrote goes: the cars' folders, the plugin's
        list, the generated GUI copies, packages.lua and packages_hud.lua. The key -> ID map
        stays in manager.json (unless `forget_ids`): the save keeps its flags per model ID
        (autosave.dat below 304, dsfcars-garage.dat above), so a later install gives every
        car the ID those flags are for."""
        if self._batch_atomic:
            raise RuntimeError("uninstall() is not allowed inside an atomic batch")
        from dsfforza.build import car_gui

        set_aside = []
        try:
            for key in list(self.state["cars"]):
                set_aside.append(self._set_aside(key))
                del self.state["cars"][key]
                self._drop_state_uids(key)
        except BaseException:
            self.save()  # the cars still in place stay installed and listed
            raise
        finally:
            self._rmtree_many([g for g in set_aside if g is not None], ignore_errors=False)
        (self.cars_dir / LIST).unlink(missing_ok=True)
        (self.game / LUA).unlink(missing_ok=True)
        from dsfforza.build import traffic

        traffic.TrafficControl(self).clear()
        car_gui.clear(self.game)
        state = self.cars_dir / STATE
        if forget_ids:
            state.unlink(missing_ok=True)
            self.log("car packages uninstalled; the ID map is gone too (--forget-ids)")
        else:
            _write_text(state, json.dumps(self.state, indent=1, sort_keys=True) + "\n")
            self.log(f"car packages uninstalled; {len(self.state['ids'])} IDs kept in {state} for a later install")
        for folder in (self.cars_dir, self.cars_dir.parent):  # dsfcars\cars, dsfcars: when empty
            with contextlib.suppress(OSError):
                folder.rmdir()

    def seed(self) -> int:
        """Record a merged install's IDs (its ported.lua) in the map, so they outlive it:
        install.ps1 runs this once before it removes a merged install (an earlier release's),
        and the same cars then come back as packages on the same IDs, keeping their save flags
        (kept per model ID). A key the map already has keeps its ID. Returns the number of
        the merged install's cars."""
        if self._batch_atomic:
            raise RuntimeError("seed() is not allowed inside an atomic batch")
        merged = merged_cars(self.game / PORTED)
        for key, i in merged.items():
            self.state["ids"].setdefault(key, i)
        _write_text(self.cars_dir / STATE, json.dumps(self.state, indent=1, sort_keys=True) + "\n")
        self.log(f"{len(merged)} IDs of the merged install recorded ({len(self.state['ids'])} in the map)")
        return len(merged)

    def reassign(self, key: str) -> int:
        """A new free ID for an installed car whose ID another archive took (verify reports
        it): the plugin leaves a clashing package out. The car's save flags stay with the old
        ID, which isn't ours any more. Only the state and the outputs change: the plugin
        writes the listed ID into the car's data. Returns the new ID."""
        car = self._car(key)
        self.require_plugin(self.requires(key), key)
        old = car["id"]
        if old not in archive_ids(self.archive):
            raise SystemExit(f"{key}: ID {old} doesn't clash with {self.archive}; nothing to do")
        with self.batch(atomic=True):
            self._batch_pending.append(("reassign", key, old))
            del self.state["ids"][key]
            new = self.allocate(key)
            car["id"] = new
            self._dirty = True
        self.log(f"{key}: ID {old} -> {new} (another archive has {old}; its save flags stay with {old})")
        return new

    def status_data(self) -> dict:
        """Structured view of installed and removed-reserved cars (for CLI --json and tools)."""
        cars = []
        for key, car in sorted(self.state["cars"].items(), key=lambda kv: kv[1]["id"]):
            m = self.manifest(key)
            src = (m or {}).get("source")
            src = src if isinstance(src, dict) else {}
            cars.append(
                {
                    "key": key,
                    "id": car["id"],
                    "version": car["version"],
                    "enabled": car["enabled"],
                    "sha256": car["sha256"],
                    "display": m["names"]["display"] if m else None,
                    "builder": dsfcar.builder_of(m),
                    "game": src.get("game"),
                    "media": src.get("media"),
                }
            )
        removed = [
            {"key": k, "id": self.state["ids"][k]} for k in sorted(set(self.state["ids"]) - set(self.state["cars"]))
        ]
        return {"cars": cars, "removed": removed}

    def status(self) -> list[str]:
        out = []
        for key, car in sorted(self.state["cars"].items(), key=lambda kv: kv[1]["id"]):
            flag = "on " if car["enabled"] else "off"
            m = self.manifest(key)
            name = m["names"]["display"] if m else f"(no {dsfcar.MANIFEST})"
            builder = dsfcar.builder_of(m)
            suffix = f"  [{builder}]" if builder else ""
            out.append(f"{car['id']:4} {flag} {key} v{car['version']}  {name}{suffix}")
        removed = sorted(set(self.state["ids"]) - set(self.state["cars"]))
        out += [f"{self.state['ids'][k]:4} --  {k} (removed; ID reserved)" for k in removed]
        return out

    def good_sha256(self, key: str) -> set[str]:
        """The checksums an installed car.sp may have: the package's own (its car.json's
        car.sha256), or the one recorded at install by a manager that wrote the car's ID
        into the file (an install from before the plugin wrote it in memory)."""
        m = self.manifest(key) or {}
        return {m.get("car", {}).get("sha256"), self.state["cars"][key]["sha256"]} - {None}

    def _verify_uid_clashes(self, sp_hashes: dict[str, str]) -> list[str]:
        """UID clashes across installed packages and against the base vehicle archive."""
        if not sp_hashes:
            return []
        per_car: dict[str, frozenset[bytes]] = {}
        for key in sorted(sp_hashes):
            uids = self.car_uids(key, expected_sha=sp_hashes[key])
            if uids:
                per_car[key] = uids
        if not per_car:
            return []
        out: list[str] = []
        arch_uids = archive_uids(self.archive)
        owners: dict[bytes, list[str]] = {}
        for key, uids in per_car.items():
            if arch_uids:
                shared = sorted(u.hex() for u in (uids & arch_uids))
                if shared:
                    out.append(f"{key}: resource/part UID clash with {self.archive} ({_format_uid_sample(shared)})")
            for u in uids:
                owners.setdefault(u, []).append(key)
        pairs: dict[tuple[str, str], list[str]] = {}
        for u, keys in owners.items():
            if len(keys) > 1:
                hx = u.hex()
                for i, ka in enumerate(keys):
                    for kb in keys[i + 1 :]:
                        pairs.setdefault((ka, kb), []).append(hx)
        for (ka, kb), shared in sorted(pairs.items()):
            shared.sort()
            out.append(f"{ka}: resource/part UID clash with {kb} ({_format_uid_sample(shared)})")
        return out

    def _verify_sound_clashes(self, sp_hashes: dict[str, str]) -> list[str]:
        """Wwise sound ID clashes across installed Forza packages and against the base archive."""
        if not sp_hashes:
            return []
        per_car: dict[str, frozenset[int]] = {}
        for key in sorted(sp_hashes):
            ids = self.car_sound_ids(key, expected_sha=sp_hashes[key])
            if ids:
                per_car[key] = ids
        if not per_car:
            return []
        out: list[str] = []
        arch_ids = archive_sound_ids(self.archive, game=self.game)
        owners: dict[int, list[str]] = {}
        for key, ids in per_car.items():
            if arch_ids:
                shared = sorted(f"{i:08x}" for i in (ids & arch_ids))
                if shared:
                    out.append(f"{key}: Wwise sound ID clash with {self.archive} ({_format_sound_sample(shared)})")
            for i in ids:
                owners.setdefault(i, []).append(key)
        pairs: dict[tuple[str, str], list[str]] = {}
        for i, keys in owners.items():
            if len(keys) > 1:
                hx = f"{i:08x}"
                for idx_a, ka in enumerate(keys):
                    for kb in keys[idx_a + 1 :]:
                        pairs.setdefault((ka, kb), []).append(hx)
        for (ka, kb), shared in sorted(pairs.items()):
            shared.sort()
            out.append(f"{ka}: Wwise sound ID clash with {kb} ({_format_sound_sample(shared)})")
        return out

    def verify(self) -> list[str]:
        """What is wrong with the installed packages (empty: all is well)."""
        out = []
        in_archive = archive_ids(self.archive)
        listed = {}
        list_path = self.cars_dir / LIST
        if list_path.exists():
            for line in list_path.read_text(encoding="utf-8").splitlines():
                parts = line.split(maxsplit=1)
                if parts and parts[0].isdigit() and len(parts) == 2:
                    listed[int(parts[0])] = parts[1].strip()
        sp_hashes: dict[str, str] = {}
        caps = plugin_capabilities(self.game / PLUGIN) or set()
        for key, car in self.state["cars"].items():
            try:
                missing = set(id_requirements(car["id"])) - caps
            except SystemExit as exc:
                out.append(f"{key}: {exc}")
            else:
                if car["enabled"] and missing:
                    out.append(f"{key}: ID {car['id']} requires {ROSTER_CAPABILITY}")
            sp = self.sp_path(key)
            if not sp.exists():
                out.append(f"{key}: {sp} is missing")
            else:
                digest = _fs.sha256_file(sp)
                sp_hashes[key] = digest
                if digest not in self.good_sha256(key):
                    out.append(f"{key}: {sp} is not the package's car.sp (changed since it was installed)")
            if self.manifest(key) is None:
                out.append(f"{key}: {self.cars_dir / key / dsfcar.MANIFEST} is missing or not JSON (left out)")
            if car["id"] in in_archive:
                out.append(f"{key}: ID {car['id']} is in {self.archive} now (the plugin leaves the package out)")
        out += self._verify_uid_clashes(sp_hashes)
        out += self._verify_sound_clashes(sp_hashes)
        expected = self.listed()
        for i in sorted(set(expected) | set(listed)):
            if expected.get(i) != listed.get(i):
                out.append(
                    f"{LIST}: ID {i} lists {listed.get(i) or 'nothing'}, the state says {expected.get(i) or 'nothing'}"
                    "; run any command to write it again"
                )
        return out


def build_parser() -> argparse.ArgumentParser:
    # --game and --archive before or after the command: the commands' copies default to
    # SUPPRESS, so they don't overwrite a value given before the command.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--game", type=Path, default=argparse.SUPPRESS, help="the game folder (default $DSF_GAME_DIR)")
    common.add_argument(
        "--archive", type=Path, default=argparse.SUPPRESS, help="the vehicle archive to keep IDs apart from"
    )
    common.add_argument("--gui-base", type=Path, default=argparse.SUPPRESS, help="the GUI files' source folder")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--game", type=Path, help="the game folder (default $DSF_GAME_DIR)")
    parser.add_argument("--archive", type=Path, help="the vehicle archive to keep IDs apart from (default the game's)")
    parser.add_argument("--gui-base", type=Path, help="the folder whose GUI files the generated ones start from")
    sub = parser.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install", parents=[common], help="install or upgrade .dsfcar packages")
    i.add_argument(
        "packages",
        type=Path,
        nargs="+",
        help=".dsfcar files, or folders: every .dsfcar in them (a roster's 573"
        " paths don't fit on one Windows command line)",
    )
    i.add_argument("--force", action="store_true", help="install over a newer version")
    for name, text in KEY_COMMANDS.items():
        sub.add_parser(name, parents=[common], help=text).add_argument("keys", nargs="+")
    st = sub.add_parser("status", parents=[common], help="list the installed cars")
    st.add_argument("--json", action="store_true", help="print status as JSON")
    sub.add_parser("verify", parents=[common], help="check the installed cars")
    u = sub.add_parser("uninstall", parents=[common], help="remove every car package and file the manager wrote")
    u.add_argument(
        "--forget-ids", action="store_true", help="also drop the key -> ID map (save flags then may not match)"
    )
    sub.add_parser(
        "seed", parents=[common], help="record a merged install's IDs (its ported.lua) before it is uninstalled"
    )
    c = sub.add_parser(
        "check-plugin",
        parents=[common],
        help="check a dsfcars.asi against what the packages need (install.ps1, before the game folder changes)",
    )
    c.add_argument("--plugin", type=Path, help="the plugin file (default the game's plugins\\dsfcars.asi)")
    c.add_argument("packages", type=Path, nargs="*", help=".dsfcar files or folders whose requires count too")
    add_traffic_parser(sub, common)
    sub.add_parser("gui", parents=[common], help="the car manager window (tkinter)")
    return parser


def _ints(text: str) -> list[int]:
    return [int(x) for x in text.replace(";", ",").split(",") if x.strip()]


def parse_regions(text: str) -> list[int]:
    try:
        regions = _ints(text)
    except ValueError as error:
        raise ValueError("Regions are numbers 1 to 17, separated by commas.") from error
    if not regions:
        raise ValueError("Enter at least one region to pin.")
    return regions


def _regions(text: str) -> list[int]:
    try:
        return parse_regions(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def add_traffic_parser(sub, common) -> None:
    t = sub.add_parser(
        "traffic",
        parents=[common],
        help="who drives in traffic: cars on or off, the traffic sets, interesting vehicles",
    )
    ts = t.add_subparsers(dest="action", required=True)
    ts.add_parser("status", help="the settings and what they do per traffic set")
    for name, text in (("on", "these cars in traffic"), ("off", "these cars out of traffic (both kinds)")):
        ts.add_parser(name, help=text).add_argument(
            "selectors", nargs="+", help="a key, make:<MAKE>, game:FH1|FM4, dlc, all"
        )
    pin = ts.add_parser("pin", help="these cars always in these interesting-vehicle regions (1 to 17)")
    pin.add_argument("selectors", nargs="+")
    pin.add_argument("--regions", required=True, type=_regions)
    ts.add_parser("unpin", help="these cars back to automatic regions").add_argument("selectors", nargs="+")
    a = ts.add_parser(
        "ambient",
        help="the traffic sets: ports, share, weights, the pool (off by default; this turns them on)",
    )
    a.add_argument("--set", dest="set_name", help="one set (e.g. 'Chapter 7'); default: every story set's default")
    a.add_argument(
        "--ports", help="fill (automatic streaming budget), max cached models, or legacy keys separated by commas"
    )
    a.add_argument(
        "--pool", help="candidate cars: all, none, or keys/selectors separated by commas (make:Ford, game:FH1)"
    )
    a.add_argument("--share", help="mean (each as likely as an average vanilla car) or the added models' share (0..1)")
    a.add_argument("--weights", choices=["vanilla", "equal", "custom"])
    a.add_argument("--blend", type=float, help="0 = the game's weights .. 1 = equal")
    a.add_argument("--custom", help="ID_or_key=factor, separated by commas")
    a.add_argument("--vanilla-off", type=_ints, help="vanilla model IDs out of the set")
    a.add_argument("--extra", type=_ints, help="vanilla model IDs of other sets added in")
    a.add_argument("--reset", nargs="+", help="these fields back to the default's (or the game's)")
    a.add_argument("--off", action="store_true", help="no traffic set changes at all")
    ts.add_parser("shuffle", help="legacy static presets only; live pools select automatically")
    iv = ts.add_parser("iv", help="interesting vehicles: ports in their regions or not")
    iv.add_argument("state", choices=["on", "off"])
    iv.add_argument("--per-region", type=int)
    iv.add_argument("--vanilla", choices=["on", "off"], help="the game's own interesting vehicles")


def run_traffic(m: Manager, args) -> None:
    """Apply a traffic command; persist settings only after its strict write succeeds."""
    from dsfforza.build import traffic

    tc = traffic.TrafficControl(m)
    act = args.action
    if act == "status":
        print("\n".join(tc.status()))
        return
    before = deepcopy(tc.t)
    try:
        if act in ("on", "off"):
            tc.set_traffic(tc.select(args.selectors), on=act == "on")
        elif act == "pin":
            tc.pin(tc.select(args.selectors), args.regions)
        elif act == "unpin":
            tc.pin(tc.select(args.selectors), None)
        elif act == "shuffle":
            tc.shuffle()
        elif act == "iv":
            tc.t["iv"]["ports"] = args.state == "on"
            if args.vanilla is not None:
                tc.t["iv"]["vanilla"] = args.vanilla == "on"
            if args.per_region is not None:
                tc.t["iv"]["per_region"] = args.per_region
        elif act == "ambient":
            if args.off:
                tc.ambient_off()
            else:
                tc.set_ambient(args.set_name, **ambient_fields(tc, args))
        reports = tc.write()
        m.save_state()
    except (SystemExit, ValueError, OSError):
        tc.t.clear()
        tc.t.update(before)
        raise
    for r in reports:
        for note in r.notes:
            m.log(f"traffic: {r.name}: {note}")
    print("\n".join(tc.status()))


def ambient_fields(tc, args) -> dict:
    fields = {}
    if args.pool is not None:
        pool = args.pool.casefold()
        fields["pool"] = "all" if pool == "all" else [] if pool == "none" else tc.select(args.pool.split(","))
    if args.ports is not None:
        if args.ports == "fill" or args.ports.isdigit():
            fields["ports"] = "fill" if args.ports == "fill" else int(args.ports)
        else:
            fields["ports"] = tc.select(args.ports.split(","))
    if args.share is not None:
        fields["share"] = "mean" if args.share == "mean" else float(args.share)
    for name in ("weights", "blend", "vanilla_off", "extra"):
        if getattr(args, name) is not None:
            fields[name] = getattr(args, name)
    if args.custom:
        pairs = (x.split("=", 1) for x in args.custom.split(",") if x.strip())
        fields["custom"] = {k.strip(): float(v) for k, v in pairs}
    for name in args.reset or []:
        fields[name.replace("-", "_")] = None
    return fields


KEY_COMMANDS = {
    "enable": "enable installed cars by key",
    "disable": "disable installed cars by key (they keep their IDs)",
    "remove": "remove installed cars by key (their IDs stay reserved)",
    "reassign": "new IDs for installed cars whose IDs another archive took",
}


_INSTALL_GAME_ORDER = {"FH4": 0, "FH1": 1, "FM4": 2}


def _package_game(path: Path) -> str:
    """Source game of a .dsfcar package for batch ID ordering (FH4 > FH1 > FM4 > other)."""
    parts = path.stem.split(".", 2)
    if len(parts) == 3 and parts[0].lower() == "forza":
        game = parts[1].upper()
        if game in _INSTALL_GAME_ORDER:
            return game
    import zipfile

    try:
        with zipfile.ZipFile(path) as zf:
            raw = json.loads(zf.read(dsfcar.MANIFEST).decode("utf-8"))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, zlib.error):
        return ""
    if not isinstance(raw, dict):
        return ""
    source = raw.get("source")
    if isinstance(source, dict) and isinstance(source.get("game"), str) and source["game"].strip():
        return source["game"].strip().upper()
    key = raw.get("key")
    if isinstance(key, str):
        kparts = key.split(".", 2)
        if len(kparts) == 3 and kparts[0].lower() == "forza":
            return kparts[1].upper()
    return ""


def order_install_packages(paths: list[Path]) -> list[Path]:
    """Order batch-installed packages so newly allocated IDs place FH4 before FH1 before FM4
    before other games (DSF's garage walks model IDs ascending), preserving relative order
    within each game. Existing reserved keys keep their IDs unchanged in allocate()."""
    return sorted(paths, key=lambda p: _INSTALL_GAME_ORDER.get(_package_game(p), len(_INSTALL_GAME_ORDER)))


def package_paths(paths: list[Path]) -> list[Path]:
    """The .dsfcar files to install: each file as given, each folder's *.dsfcar (sorted).
    install.ps1 passes a build's packages folder, as 573 file paths are longer than a
    Windows command line can be (32767 characters)."""
    out: list[Path] = []
    for path in paths:
        if path.is_dir():
            found = sorted(p for p in path.glob("*" + dsfcar.SUFFIX) if p.is_file())
            if not found:
                raise SystemExit(f"{path}: no {dsfcar.SUFFIX} packages in this folder")
            out += found
        else:
            out.append(path)
    return out


def run_key_command(m: Manager, cmd: str, keys: list[str]) -> None:
    """enable, disable, remove or reassign each key; one GUI generation for all of them.
    enable and reassign check the plugin for all of them first, so a refusal writes nothing."""
    if cmd in ("enable", "reassign"):
        known = [k for k in keys if k in m.state["cars"]]
        m.require_plugin({r for k in known for r in m.requires(k)}, cmd)
    with m.batch():
        for key in keys:
            if cmd in ("enable", "disable"):
                m.set_enabled(key, enabled=cmd == "enable")
            elif cmd == "remove":
                m.remove(key)
            else:
                m.reassign(key)


def _print_status(m: Manager, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(m.status_data(), indent=2, ensure_ascii=False))
    else:
        print("\n".join(m.status()) or "no car packages installed")


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.game is None:
        from dsfforza.game import game_paths

        args.game = game_paths.game_dir()
    if args.cmd == "check-plugin":  # reads no state and writes nothing
        paths = package_paths(args.packages)
        plugin = args.plugin or Path(args.game) / PLUGIN
        check_plugin(plugin, {r for p in paths for r in dsfcar.requires_of(p)}, "check-plugin")
        print(f"{plugin}: {' '.join(sorted(plugin_capabilities(plugin)))}")
        return
    refuse_old_layout(args.game)
    reading = args.cmd in ("status", "verify", "gui") or (args.cmd == "traffic" and args.action == "status")
    if not reading:
        from dsfforza.build.install import game_running

        if game_running(args.game):
            raise SystemExit("Driver.exe is running from this folder; close the game first")
    m = Manager(args.game, args.archive, gui_base=args.gui_base)
    if args.cmd in ("install", "seed", *KEY_COMMANDS):  # the commands that make the GUI copies
        m.require_gui_data()
    if args.cmd == "install":
        paths = order_install_packages(package_paths(args.packages))
        # The plugin first, for every package: a refusal then writes nothing.
        m.require_plugin({r for p in paths for r in dsfcar.requires_of(p)}, "install")
        with m.batch():
            for path in paths:
                m.install(path, force=args.force)
    elif args.cmd in KEY_COMMANDS:
        run_key_command(m, args.cmd, args.keys)
    elif args.cmd == "uninstall":
        m.uninstall(forget_ids=args.forget_ids)
    elif args.cmd == "seed":
        m.seed()
    elif args.cmd == "traffic":
        run_traffic(m, args)
    elif args.cmd == "gui":
        from dsfforza.build import car_manager_gui

        car_manager_gui.run(m)
    elif args.cmd == "status":
        _print_status(m, as_json=args.json)
    else:
        problems = m.verify()
        print("\n".join(problems) or "ok")
        sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
