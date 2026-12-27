"""Structure verification and archive-wide engine sound linting."""

from __future__ import annotations

import contextlib
import hashlib
import struct

from dsfforza.formats import wwise_bank as wb

from .constants import EVENT_FIELDS, RPM, VSVH_EVENTS, VSVH_SIZE
from .index import bank_ids
from .rtpc import _rpm_volume
from .template import loop_sets, play_target, set_media


def same_structure(host: wb.Bank, new: wb.Bank, mapping: dict[int, int], old_bank: int) -> list[str]:
    """The new bank must be the template's hierarchy under the ID mapping: same objects
    in the same order and sizes apart from layer crossfade and RPM volume points,
    same parsed fields; only curve points, Sound initial
    volume, media offsets/sizes and IDs may differ."""
    m = dict(mapping)
    m[old_bank] = new.bank_id

    def norm(v, key="", *, allow_volume: bool = False):
        if key in ("points", "refs", "at", "offset", "size", "offset_at"):
            return None
        if allow_volume and key in ("volume", "volume_at"):
            return None
        if isinstance(v, dict):
            return {k: norm(x, k, allow_volume=allow_volume) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [norm(x, allow_volume=allow_volume) for x in v]
        if isinstance(v, int):
            return m.get(v, v)
        return v

    def fixed_size(obj):
        size = len(obj.body)
        for layer in obj.info.get("layers", []):
            size -= 12 * sum(len(pts) for _, pts, _ in layer["assoc"])
            if layer["xfade_rtpc"] == RPM:
                size -= 12 * sum(len(rt["points"]) for rt in layer["rtpcs"] if _rpm_volume(rt))
        return size

    problems = []
    if len(host.objects) != len(new.objects):
        return [f"object count {len(host.objects)} -> {len(new.objects)}"]
    for a, b in zip(host.objects, new.objects):
        if a.type != b.type or m.get(a.id) != b.id or fixed_size(a) != fixed_size(b):
            problems.append(f"{a.kind} {a.id:08x}: type/id/size changed")
            continue
        allow_vol = a.type == 2
        info = {k: v for k, v in a.info.items() if k != "layers"}
        layers = [{**l, "assoc": [(c, None, None) for c, _, _ in l["assoc"]]} for l in a.info.get("layers", [])]
        new_layers = [{**l, "assoc": [(c, None, None) for c, _, _ in l["assoc"]]} for l in b.info.get("layers", [])]
        if norm(info, allow_volume=allow_vol) != norm(
            {k: v for k, v in b.info.items() if k != "layers"}, allow_volume=allow_vol
        ) or norm(layers) != norm(new_layers):
            problems.append(f"{a.kind} {a.id:08x}: fields differ")
    if [len(w) > 0 for _, w in host.media] != [len(w) > 0 for _, w in new.media] or [
        m.get(i, i) for i, _ in host.media
    ] != [i for i, _ in new.media]:
        problems.append("media list differs")
    return problems


def lint_bank(bank: wb.Bank, vsvh: bytes) -> list[str]:
    """Problems of a vehicle bank with its VSVH: every event field resolves to an
    Event of the bank whose actions are in the bank and whose Play/Stop targets
    exist (in the bank or not: shared objects live in other banks)."""
    problems = []
    objs = bank.by_id()
    for off in EVENT_FIELDS:
        v = struct.unpack_from("<I", vsvh, off)[0]
        if not v:
            continue
        ev = objs.get(v)
        if ev is None or ev.type != 4:
            problems.append(f"VSVH+{off:02X} {v:08x} is not an Event of bank {bank.bank_id:08x}")
            continue
        missing = [a for a in ev.info["actions"] if a not in objs or objs[a].type != 3]
        if missing:
            problems.append(f"VSVH+{off:02X} event {v:08x}: actions {[f'{a:08x}' for a in missing]} not in the bank")
    for name, off in zip("AB", VSVH_EVENTS):
        v = struct.unpack_from("<I", vsvh, off)[0]
        if v and play_target(bank, v) not in objs:
            problems.append(f"set {name} (VSVH+{off:02X}) plays nothing in the bank")
    return problems


def _content(bank: wb.Bank, raw_sbak: bytes | None = None) -> dict[int, bytes]:
    """ID -> content digest for everything a bank defines. Masked, as they differ
    between vanilla banks sharing an object: references to the bank's own ID (Sound
    file IDs, Play actions' bank), a Sound's media offset (where the media sits in
    this bank file) and an ActorMixer's children list (each bank lists only its
    own children of a shared mixer)."""
    out = {bank.bank_id: hashlib.sha1(raw_sbak if raw_sbak is not None else bank.build()).digest()}
    for mid, wem in bank.media:
        out[mid] = hashlib.sha1(wem).digest()
    own = struct.pack("<I", bank.bank_id)
    for o in bank.objects:
        body = bytearray(o.body)
        for at in o.info["refs"]:
            if body[at : at + 4] == own:
                body[at : at + 4] = b"\0\0\0\0"
        if "offset_at" in o.info:
            body[o.info["offset_at"] : o.info["offset_at"] + 4] = b"\0\0\0\0"
        if o.type == 7:
            body = body[: len(body) - 4 - 4 * len(o.info["children"])]
        out[o.id] = hashlib.sha1(bytes([o.type]) + bytes(body)).digest()
        for layer in o.info.get("layers", []):
            out[layer["id"]] = out[o.id]
    return out


def is_forza_bank(bank: wb.Bank) -> bool:
    try:
        return any(name.startswith("dsfforza") for bid, name in bank.stid() if bid == bank.bank_id)
    except StopIteration:
        return False


def bank_defined_ids(raw_sbak: bytes) -> tuple[bool, frozenset[int]]:
    """`(is_forza, defined_ids)` of a raw SBAK Wwise bank (bank, HIRC objects, layers, media)."""
    bank = wb.Bank.parse(raw_sbak)
    return is_forza_bank(bank), frozenset(bank_ids(bank, references=False))


def _vsrt_children(stream, vehc):
    """Return the child entries of `vehc`'s `NONR/VSRT`, or None. Works on both parsed
    and depth-0 shallow VEHC entries without parsing `MDXN/DRSP`."""
    from dsfforza.formats.chnk import read_chunk

    if vehc.children is not None:
        nonr = next((c for c in vehc.children if c.tag == "NONR"), None)
        if nonr is None:
            return None
        vsrt = next((c for c in nonr.children if c.tag == "VSRT"), None)
        return vsrt.children if vsrt is not None else None
    top = read_chunk(stream, vehc.offset, depth=0).entries
    nonr = next((c for c in top if c.tag == "NONR"), None)
    if nonr is None:
        return None
    nonr_ch = read_chunk(stream, nonr.offset, depth=0).entries
    vsrt = next((c for c in nonr_ch if c.tag == "VSRT"), None)
    if vsrt is None:
        return None
    return read_chunk(stream, vsrt.offset, depth=0).entries


def _sound_records(stream, root_entries) -> dict:
    """lint's per-archive tables, streamed one car at a time so the archive's hundreds of
    raw SBAK blobs and parsed Banks (~1.6 GiB on a full roster) are never held at once:
    "index" {spool ID: root entry index or None}, "content" {spool ID: {id: sha1}},
    "by_id" {id: set[spool ID]}."""
    from dsfforza.build import clone_vehicle as cv

    index_map: dict[int, int] = {}
    has_vsrt: dict[int, bool] = {}
    content: dict[int, dict[int, bytes]] = {}
    by_id: dict[int, set[int]] = {}
    by_sha1: dict[bytes, dict[int, bytes]] = {}
    for sid, index, kind in cv.sslp_records(stream, root_entries):
        if kind != 0:
            continue
        index_map[sid] = index
        vsrt_ch = _vsrt_children(stream, root_entries[index])
        has_vsrt[sid] = vsrt_ch is not None
        if vsrt_ch is None:
            continue
        sbak_entry = next((c for c in vsrt_ch if c.tag == "SBAK"), None)
        vsvh_entry = next((c for c in vsrt_ch if c.tag == "VSVH"), None)
        if sbak_entry is None or vsvh_entry is None:
            continue
        raw_sbak = cv.read_leaf(stream, sbak_entry)
        sig = hashlib.sha1(raw_sbak).digest()
        c = by_sha1.get(sig)
        if c is None:
            with contextlib.suppress(ValueError, KeyError, struct.error):
                bank = wb.Bank.parse(raw_sbak)
                c = _content(bank, raw_sbak)
                by_sha1[sig] = c
        if c is not None:
            content[sid] = c
            for i in c:
                by_id.setdefault(i, set()).add(sid)
    return {"index": index_map, "has_vsrt": has_vsrt, "content": content, "by_id": by_id}


def lint(
    stream, root_entries, spool_id: int, reserved: set[int] | None = None, cache: dict | None = None
) -> list[tuple[bool, str]]:
    """Checks of a vehicle's engine sound in an archive: VSRT parts, the bank's parse and
    byte-identical rebuild, media/offset consistency, VSVH event fields, and ID
    uniqueness across the archive. A dsfforza bank's IDs (bank, objects, layers,
    media) must be its own: no other vehicle's bank and no reserved (vanilla or
    WWiseDefault.pck) ID may equal them. Any other bank may share IDs only with
    banks that give them the same content (clones and sound hosts share their
    template's bank, as vanilla cars do). `cache` (a dict kept between calls for the
    same archive): every vehicle's bank indexed once, for linting many cars."""
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.formats.vehicles import find

    if cache is None:
        cache = {}
    if "index" not in cache:
        cache.update(_sound_records(stream, root_entries))
    rows: list[tuple[bool, str]] = []
    if spool_id not in cache["index"]:
        return [(False, f"sound: no kind-0 entry for spool {spool_id}")]
    if not cache["has_vsrt"].get(spool_id):
        return [(False, "sound: the full entry has no NONR/VSRT")]
    nonr = find(root_entries[cache["index"][spool_id]].children, "NONR")
    vsrt = next(c for c in nonr.children if c.tag == "VSRT")
    own = {c.tag: cv.read_leaf(stream, c) for c in vsrt.children}
    vsvh = own.get("VSVH", b"")
    rows.append(
        (
            len(vsvh) == VSVH_SIZE and struct.unpack_from("<I", vsvh, 0)[0] == spool_id,
            f"sound: VSVH is {VSVH_SIZE:#x} bytes with the spool ID at +0",
        )
    )
    try:
        raw_sbak = own["SBAK"]
        bank = wb.Bank.parse(raw_sbak)
    except (ValueError, KeyError, struct.error) as error:
        rows.append((False, f"sound: SBAK does not parse or rebuild byte-identically ({error})"))
        return rows
    rows.append(
        (
            True,
            f"sound: bank {bank.bank_id:08x} parses (v{bank.header[0]}, {len(bank.objects)} objects, "
            f"{len(bank.media)} media) and rebuilds byte-identically",
        )
    )
    problems = bank.validate()
    rows.append(
        (
            not problems,
            "sound: every Sound's offset/size points at its media, whole ADPCM blocks"
            + (": " + "; ".join(problems[:3]) if problems else ""),
        )
    )
    problems = lint_bank(bank, vsvh) if len(vsvh) == VSVH_SIZE else ["short VSVH"]
    rows.append(
        (
            not problems,
            "sound: VSVH event fields resolve to Events of the bank"
            + (": " + "; ".join(problems[:3]) if problems else ""),
        )
    )
    forza = is_forza_bank(bank)
    mine = cache["content"].get(spool_id) or _content(bank, raw_sbak)
    clashes, shared = [], set()
    near = set().union(*(cache["by_id"].get(i, ()) for i in mine))
    cache.setdefault("near", {})[spool_id] = sorted(sid for sid in near if sid != spool_id)
    for sid in cache["content"]:
        if sid == spool_id or sid not in near:
            continue
        theirs = cache["content"][sid]
        for i in set(mine) & set(theirs):
            if forza or mine[i] != theirs[i]:
                clashes.append(f"{i:08x} with {sid}")
            else:
                shared.add(sid)
    if forza:
        lo, hi = struct.unpack_from("<II", vsvh, 0x94)
        sets = loop_sets(bank, vsvh)
        rows.append((0 < lo < 5000 and lo < hi < 15000, f"sound: rpm range {lo}..{hi} within the VSVH+94/+98 rules"))
        rows.append(
            (all(sets.values()), f"sound: both loop sets hold embedded loops ({len(sets['A'])}+{len(sets['B'])})")
        )
        extra = set_media(bank, vsvh) - {s.media for v in sets.values() for s in v}
        rows.append(
            (
                not extra,
                "sound: the loop sets play no media but the rpm loops (no template idle grains)"
                + (f" ({len(extra)} more)" if extra else ""),
            )
        )
        rows.append(
            (
                not clashes,
                "sound: Forza bank IDs are unique in the archive"
                + (f" (clashes: {', '.join(clashes[:4])})" if clashes else f" ({len(mine)} IDs)"),
            )
        )
        if reserved is not None:
            hit = sorted(i for i in mine if i in reserved)
            rows.append(
                (
                    not hit,
                    "sound: no Forza bank ID is a vanilla or WWiseDefault.pck ID"
                    + (f" ({', '.join(f'{i:08x}' for i in hit[:4])})" if hit else ""),
                )
            )
    else:
        rows.append(
            (
                not clashes,
                "sound: IDs shared with other vehicles' banks have the same content"
                + (f" (shared with {sorted(shared)[:6]})" if shared and not clashes else "")
                + (f" (differ: {', '.join(clashes[:4])})" if clashes else ""),
            )
        )
    return rows
