"""Vanilla vehicle bank index, WWiseDefault.pck ID scanning, and fresh ID allocation."""

from __future__ import annotations

import json
import os
import struct
from pathlib import Path

from dsfforza.formats import wwise_bank as wb
from dsfforza.formats.chnk import read_root

from .constants import (
    CACHE,
    DEFAULT_DSF,
    ENGINE_TYPE_FIELD,
    ID_LOCAL_BITS,
    ID_NAMESPACE_MAX,
    TEMPLATE_SLOTS,
    VANILLA_INDEX_VERSION,
    fnv1,
    write_atomic,
)
from .template import loop_sets, set_media


def game_dir(dsf: Path | None = None) -> Path:
    if os.environ.get("DSF_GAME_DIR"):
        return Path(os.environ["DSF_GAME_DIR"])
    if dsf is not None:
        from dsfforza.game import game_paths

        found = game_paths.game_dir_of(dsf)
        if found is not None and found.resolve() != game_paths.REPO_VANILLA.resolve():
            return found.parent if found.name in game_paths.BACKUPS else found
    from dsfforza.game import game_paths

    return game_paths.game_dir()


def find_pck(game: Path) -> Path | None:
    for media in ("Media", "media"):
        path = game / media / "WWiseDefault.pck"
        if path.is_file():
            return path
    return None


_PCK_BANK_TAGS = frozenset((b"BKHD", b"DIDX", b"DATA", b"HIRC", b"STID", b"STMG", b"ENVS", b"FXPR"))


def _pck_bank_ids(f, q: int, out: set[int]) -> None:
    """Collect DIDX media IDs and HIRC object IDs from a bank without reading DATA payloads."""
    f.seek(q)
    chdr = f.read(8)
    if len(chdr) < 8 or chdr[:4] != b"BKHD":
        return
    while len(chdr) == 8 and chdr[:4] in _PCK_BANK_TAGS:
        tag, n = chdr[:4], struct.unpack_from("<I", chdr, 4)[0]
        body = q + 8
        if tag == b"DIDX":
            didx = f.read(n)
            out.update(struct.unpack_from("<I", didx, i)[0] for i in range(0, n, 12))
        elif tag == b"HIRC":
            hirc = f.read(n)
            p = 4
            for _ in range(struct.unpack_from("<I", hirc, 0)[0]):
                _t, osize, oid = struct.unpack_from("<III", hirc, p)
                out.add(oid)
                p += 8 + osize
        else:
            f.seek(body + n)
        q = body + n
        chdr = f.read(8)


def pck_ids(path: Path) -> set[int]:
    """Bank, HIRC object, media and streamed file IDs of an AKPK package
    (header: magic, header size, version, then the language map, bank and stream
    lookup tables; LUT entries {u32 id, u32 block, u64 size, u32 start block, u32 language})."""
    out: set[int] = set()
    with path.open("rb") as f:
        hdr = f.read(0x18)
        if len(hdr) < 0x18 or hdr[:4] != b"AKPK":
            raise ValueError(f"{path}: not an AKPK package")
        _magic, _hsize, _ver, lang, banks, streams = struct.unpack("<4sIIIII", hdr)
        for is_banks, at, size in ((True, 0x18 + lang, banks), (False, 0x18 + lang + banks, streams)):
            if size < 4:
                continue
            f.seek(at)
            lut = f.read(size)
            count = struct.unpack_from("<I", lut, 0)[0]
            if not count:
                continue
            step = (size - 4) // count
            for k in range(count):
                fid, block, _size, start, _lang = struct.unpack_from("<IIQII", lut, 4 + k * step)
                out.add(fid)
                if is_banks:
                    _pck_bank_ids(f, start * block, out)
    return out


def bank_ids(bank: wb.Bank, references: bool = True) -> set[int]:
    """IDs a bank defines (bank, objects, layers, media) and, with references,
    every ID it refers to (children, parents, buses, RTPCs, switches, states)."""
    out = {bank.bank_id} | {m for m, _ in bank.media}
    for o in bank.objects:
        out.add(o.id)
        i = o.info
        out |= {layer["id"] for layer in i.get("layers", [])}
        if not references:
            continue
        out |= {struct.unpack_from("<I", o.body, at)[0] for at in i["refs"]}
        out |= {rt["rtpc"] for rt in i.get("rtpcs", [])}
        for layer in i.get("layers", []):
            out.add(layer["xfade_rtpc"])
            out |= {rt["rtpc"] for rt in layer["rtpcs"]}
        if o.type == 6:
            out |= {i["group"], i["default"]} | {sw for sw, _ in i["switches"]}
        for state in i.get("states", []):
            out |= {state[0], state[2]}
        if "bus" in i:
            out.add(i["bus"])
    out.discard(0)
    return out


_VANILLA_INDEX_MEMO: dict[tuple[str, str, int], dict] = {}


def _read_vanilla_index_cache(cache: Path, key: str) -> dict | None:
    if not cache.is_file():
        return None
    try:
        cache_mtime = cache.stat().st_mtime_ns
    except OSError:
        cache_mtime = -1
    memo_key = (str(cache), key, cache_mtime)
    if memo_key in _VANILLA_INDEX_MEMO:
        return _VANILLA_INDEX_MEMO[memo_key]
    try:
        data = json.loads(cache.read_text())
        if data.get("key") == key:
            data["reserved"] = set(data["reserved"])
            data["banks"] = {int(k): v for k, v in data["banks"].items()}
            _VANILLA_INDEX_MEMO.clear()
            _VANILLA_INDEX_MEMO[memo_key] = data
            return data
    except (ValueError, KeyError, OSError):
        pass
    return None


def vanilla_index(
    dsf: Path = DEFAULT_DSF, cache: Path = CACHE / "vanilla-banks.json", game: Path | None = None
) -> dict:
    """Facts about the vanilla vehicle banks, cached by archive (and pck) size and mtime:
    "reserved": every ID the vanilla vehicle banks and WWiseDefault.pck define or use
    (fresh IDs avoid them); "banks": per base spool ID, the loop sets, sizes, rpm range,
    granular flag and whether it can be a template."""
    pck = find_pck(game or game_dir(dsf))
    stat = dsf.stat()
    # Neither the archive's nor the pck's path: they may be read from the game folder,
    # its dsfcars-backup copy, or a different mount point (handling_dsf.load_fleet).
    key = f"{VANILLA_INDEX_VERSION}:{stat.st_size}:{int(stat.st_mtime)}"
    if pck:
        pck_stat = pck.stat()
        key += f":{pck_stat.st_size}:{int(pck_stat.st_mtime)}"
    cached = _read_vanilla_index_cache(cache, key)
    if cached is not None:
        return cached
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.formats.vehicles import find

    reserved = set(wb.KNOWN_IDS)
    banks = {}
    with dsf.open("rb") as s:
        entries = read_root(s).entries
        for sid, index, kind in cv.sslp_records(s, entries):
            if kind != 0:
                continue
            nonr = find(entries[index].children, "NONR")
            vsrt = next((c for c in nonr.children if c.tag == "VSRT"), None)
            if vsrt is None:
                continue
            parts = {c.tag: cv.read_leaf(s, c) for c in vsrt.children}
            bank = wb.Bank.parse(parts["SBAK"])
            reserved |= bank_ids(bank)
            vsvh = parts["VSVH"]
            row = {
                "name": entries[index].name,
                "sbak": len(parts["SBAK"]),
                "grbk": "GRBK" in parts,
                "vsrt": vsrt.size,
                "bank_id": bank.bank_id,
                "rpm": list(struct.unpack_from("<II", vsvh, 0x94)),
                "engine_type": struct.unpack_from("<I", vsvh, ENGINE_TYPE_FIELD)[0],
                "sets": {},
                "why": "",
            }
            try:
                sets = loop_sets(bank, vsvh)
                row["sets"] = {k: [round(s.rpm) for s in v] for k, v in sets.items()}
                row["other_media"] = len(set_media(bank, vsvh) - {s.media for v in sets.values() for s in v})
            except ValueError as error:
                row["why"] = str(error)
            if not row["why"]:
                counts = [len(row["sets"].get(k, [])) for k in "AB"]
                if row["grbk"]:
                    row["why"] = "granular (GRBK)"
                elif not all(counts):
                    row["why"] = "no sample loop sets"
                elif not all(c in TEMPLATE_SLOTS for c in counts):
                    row["why"] = f"{counts[0]}+{counts[1]} loops (not the 370Z layout)"
                elif row["other_media"]:
                    # e.g. 126/129/184/178/302: a random container of 0.13 s idle grains
                    # pitched on its parent; they would keep playing the template's engine
                    row["why"] = f"{row['other_media']} more embedded media in the loop sets (idle grains)"
            banks[sid] = row
    if pck:
        reserved |= pck_ids(pck)
    data = {"key": key, "pck": str(pck) if pck else None, "reserved": sorted(reserved), "banks": banks}
    write_atomic(cache, json.dumps(data).encode())
    data["reserved"] = reserved
    try:
        cache_mtime = cache.stat().st_mtime_ns
    except OSError:
        cache_mtime = -1
    _VANILLA_INDEX_MEMO.clear()
    _VANILLA_INDEX_MEMO[(str(cache), key, cache_mtime)] = data
    return data


def car_namespace(game: str, media: str) -> int:
    """Deterministic 23-bit Wwise ID namespace (1..ID_NAMESPACE_MAX) from the car's
    Wwise bank name (`dsfforza_<game>_<media>`, hashed with Wwise's own 32-bit FNV-1).
    Independent of build-time spool ID so converted chunks stay ID-neutral (#635)."""
    return 1 + (fnv1(f"dsfforza_{game.lower()}_{media}") % ID_NAMESPACE_MAX)


def fresh_ids(namespace: int, tag: str, olds, reserved: set[int]) -> dict[int, int]:
    """old -> new ID: `(namespace << ID_LOCAL_BITS) | local` within the namespace's
    512-ID slice, starting from `fnv1("tag:old") & mask` and linearly probing until
    the value is non-zero, not reserved, not one of the old IDs and not already given.
    Deterministic; distinct namespaces occupy disjoint slices and can never collide."""
    if not 0 < namespace <= ID_NAMESPACE_MAX:
        raise ValueError(f"ID namespace {namespace} out of range (1..{ID_NAMESPACE_MAX})")
    olds = set(olds)
    slots = 1 << ID_LOCAL_BITS
    mask = slots - 1
    base = namespace << ID_LOCAL_BITS
    out, given = {}, set()
    for old in sorted(olds):
        start = fnv1(f"{tag}:{old:08x}") & mask
        for step in range(slots):
            new = base | ((start + step) & mask)
            if new and new not in reserved and new not in olds and new not in given:
                out[old] = new
                given.add(new)
                break
        else:
            raise ValueError(f"Wwise ID namespace {namespace} exhausted ({len(olds)} IDs)")
    return out


def engine_type(cylinders: int | None, layout: str | None) -> int | None:
    """VSVH+4C for a Forza engine (host_select.Engine fields), or None (keep the template's).
    The value picks a tone of 1, 1.25 or 1.5 times the crank frequency (half the
    firing frequency of 4, 5 and 6 cylinders): 6-cylinders get v6, since 10 (il6)
    is mapped to il5 by Driver.exe."""
    if not cylinders or layout == "E":
        return None
    if layout == "R":  # rotors fire once per eccentric shaft turn
        return 8 if cylinders <= 2 else 1
    if layout == "F":
        return 6 if cylinders <= 4 else 7
    if cylinders <= 4:
        return 8
    if cylinders == 5:
        return 9
    if cylinders == 6:
        return 5 if layout == "W" else 1  # Forza files the VR6 as W
    return {8: 2, 10: 3, 12: 4, 16: 2}.get(cylinders, 2)
