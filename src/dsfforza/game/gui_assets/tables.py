"""Read and extend the GUI picture archive and its name and spool tables."""

from __future__ import annotations

import copy
import io
import struct
from pathlib import Path

from dsfforza.formats import chnk
from dsfforza.formats.vehicle_mesh import child, payload
from dsfforza.game import game_paths


def vanilla_file(relative: str) -> Path:
    """Use the same original files as the rest of the build after an install."""
    return game_paths.vanilla(game_paths.game_dir() / relative, quiet=True)


# --- names ------------------------------------------------------------------------


def name_hash(name: str) -> int:
    from dsfforza.formats.lua_scripts import crc

    return crc(name.lower())


# --- gui.sp ---------------------------------------------------------------------------


def _texc(entry: chnk.Entry) -> chnk.Entry:
    return child(child(child(entry, "MDXN"), "DRSP"), "TEXC")


def read_tables(stream, root) -> dict:
    ssic = next(e for e in root.entries if e.tag == "SSIC")
    if ssic.children is None:
        ssic = chnk.parse_entry(stream, ssic)
    nonr = child(ssic, "NONR")
    uidl, spol, sslp = (payload(stream, child(nonr, t)) for t in ("UIDL", "SPOL", "SSLP"))
    n = struct.unpack_from("<I", uidl)[0]
    names = {struct.unpack_from("<I", uidl, 4 + 12 * i)[0]: uidl[8 + 12 * i : 16 + 12 * i] for i in range(n)}
    m = struct.unpack_from("<I", spol)[0]
    order = [spol[4 + 8 * i : 12 + 8 * i] for i in range(m)]
    count = struct.unpack_from("<H", sslp, 2)[0]
    records = [struct.unpack_from("<HHH", sslp, 0x1C + 6 * i) for i in range(count)]
    return {"ssic": ssic, "names": names, "order": order, "records": records, "sslp_header": sslp[:0x1C]}


def _find_picture_in_tables(stream, root, t: dict, name: str) -> bytes | None:
    uid = t["names"].get(name_hash(name))
    if uid is None:
        return None
    index = t["order"].index(uid)
    root_index = next(r[1] for r in t["records"] if r[0] == index)
    entry = root.entries[root_index]
    if entry.children is None:
        entry = chnk.parse_entry(stream, entry)
    drsp = child(child(entry, "MDXN"), "DRSP")
    for texc in (c for c in drsp.children if c.tag == "TEXC"):  # several when pictures share a SPOI
        if payload(stream, child(texc, "UIDC"))[:8] == uid:
            return payload(stream, child(texc, "DXTC"))
    return payload(stream, child(_texc(entry), "DXTC"))


def find_picture(stream, root, name: str) -> bytes | None:
    """The DDS of a named gui.sp image, or None."""
    return _find_picture_in_tables(stream, root, read_tables(stream, root), name)


def append_patch(source: Path, data: bytearray, root, replace: dict, add: list) -> bytearray:
    """Edit a CHNK file without moving any vanilla byte: the entries in
    `replace` (root index -> Entry with children) and `add` are serialized and
    appended at the end, each at its alignment, and the root entry table is
    patched to point at them (replaced rows retargeted, added rows after the
    last one). When the root table has no room before the first payload, the
    payloads are moved down to make room (gui.sp has room for 100 rows)."""
    with source.open("rb") as stream:
        blobs = []
        for e in list(replace.values()) + list(add):
            buf = io.BytesIO()
            if e.children is not None:
                chnk.write_chunk(buf, stream, e.children, e.chunk_version)
            else:
                buf.write(e.payload)
            blobs.append((e, buf.getvalue()))
    magic, _total, count, version = chnk.HEADER.unpack_from(data, 0)
    table_end = chnk.HEADER.size + chnk.ENTRY.size * (count + len(add))
    first_payload = min(chnk.ENTRY.unpack_from(data, chnk.HEADER.size + chnk.ENTRY.size * i)[1] for i in range(count))
    if table_end > first_payload:
        # Grow the root table: move every root payload (vanilla bytes unchanged,
        # nested CHNK offsets are relative) down by a multiple of the largest
        # alignment, and shift the existing rows' offsets with them.
        largest = 1 << max(e.align_log2 for e in root.entries)
        delta = -(-(table_end - first_payload) // largest) * largest
        data[first_payload:first_payload] = chnk.FILL * delta
        for i in range(count):
            o = chnk.HEADER.size + chnk.ENTRY.size * i
            struct.pack_into("<I", data, o + 4, chnk.ENTRY.unpack_from(data, o)[1] + delta)
    rows = []
    for e, blob in blobs:
        data += chnk.FILL * (-len(data) % (1 << e.align_log2))
        rows.append((e, len(data), len(blob)))
        data += blob + e.name_raw
    largest = max(e.align_log2 for e in root.entries)
    data += chnk.FILL * (-len(data) % (1 << largest))

    def row(e, offset, size):
        return chnk.ENTRY.pack(
            e.tag.encode("latin-1"), offset, e.version, len(e.name_raw), e.align_log2, e.reserved, size
        )

    slots = list(replace) + [count + k for k in range(len(add))]
    for slot, (e, offset, size) in zip(slots, rows):
        data[chnk.HEADER.size + chnk.ENTRY.size * slot : chnk.HEADER.size + chnk.ENTRY.size * (slot + 1)] = row(
            e, offset, size
        )
    chnk.HEADER.pack_into(data, 0, magic, len(data), count + len(add), version)
    return data


# One picture per SPOI, as every SPOI of the vanilla gui.sp holds one TEXC. The game loads a
# gui.sp item (kind 0, the car pictures) into one slot of graphics pool 19, "GUI Image large":
# 0x80 SYS range nodes over its 10 slots (pool tables 0x00FD25D0 and 0x00FD2678), 12 per slot, 3
# taken when the slot is set up, and each texture takes two render objects (FUN_00BBA890: 0x28
# and 0x40 bytes), one node each: room for 4 textures. Items that held several pictures (shared
# SPOIs, written here until issue #540) ran a slot out of nodes, and the game read address 0 at
# 0x00BB47EC: 5 pictures to an item on the garage page, and 3 to an item when leaving it, where
# one slot held 4 1/2 textures, more than one load of such an item (research/gui-assets.md,
# "Shared SPOIs crash the garage").


def add_pictures(
    source: Path, out: Path, pictures: dict[str, bytes], uid_seed: int = 0x2E5A00, root_limit: int = chnk.ENTRY_LIMIT
) -> dict:
    """Write a copy of gui.sp with `pictures` (name -> DDS) added. Names that
    already exist get their image replaced in the copy instead (a new SPOI,
    the name pointed at it). One SPOI per picture, so the root must have room
    for them under `root_limit` entries (gui.sp: 923, so 177 pictures with the
    vanilla reader; dsfcars.asi [archive] reads more); more raise ValueError.
    Returns a report."""
    with source.open("rb") as stream:
        root = chnk.read_chunk(stream, 0, depth=0)
        t = read_tables(stream, root)
        template_raw = next(e for e in root.entries if e.tag == "SPOI")
        template = chnk.parse_entry(stream, template_raw) if template_raw.children is None else template_raw
        ssic_index = next(i for i, e in enumerate(root.entries) if e.tag == "SSIC")
        data = bytearray(source.read_bytes())
    used_uids = set(t["order"]) | set(t["names"].values())
    names, order, records = dict(t["names"]), list(t["order"]), list(t["records"])
    new_entries, report = [], {"added": [], "replaced": []}
    room = max(0, root_limit - len(root.entries))
    if len(pictures) > room:
        raise ValueError(
            f"{len(pictures)} pictures, room for {room} under {root_limit} root entries (one SPOI each); "
            "raise root_limit (dsfcars.asi [archive] reads more entries)"
        )
    for n, (name, dds) in enumerate(pictures.items()):
        spoi = copy.deepcopy(template)
        drsp = child(child(spoi, "MDXN"), "DRSP")
        texc = _texc(spoi)
        uid = _new_uid(uid_seed + n, used_uids)
        used_uids.add(uid)
        child(texc, "UIDC").payload = uid
        child(texc, "DXTC").payload = dds
        child(drsp, "MDID").payload = uid
        h = name_hash(name)
        (report["replaced"] if h in names else report["added"]).append(name)
        names[h] = uid
        records.append((len(order), len(root.entries) + len(new_entries), 0))
        order.append(uid)
        new_entries.append(spoi)

    # The new SSIC: same chunk layout, tables rebuilt.
    ssic = copy.deepcopy(t["ssic"])
    nonr = child(ssic, "NONR")
    child(nonr, "UIDL").payload = struct.pack("<I", len(names)) + b"".join(
        struct.pack("<I", h) + u for h, u in names.items()
    )
    child(nonr, "SPOL").payload = struct.pack("<I", len(order)) + b"".join(order)
    header = bytearray(t["sslp_header"])
    struct.pack_into("<H", header, 2, len(records))
    child(nonr, "SSLP").payload = bytes(header) + b"".join(struct.pack("<HHH", *r) for r in records)

    data = append_patch(source, data, root, {ssic_index: ssic}, new_entries)
    count = len(root.entries)
    out.write_bytes(data)
    report.update({"entries": count + len(new_entries), "size": len(data), "images": len(order)})
    return report


def _new_uid(n: int, used: set) -> bytes:
    """Vanilla-shaped texture UID (byte 1 = 0x12, byte 7 below 0x80, research/upvh.md)."""
    while True:
        uid = bytes([(n << 4) & 0xFF, 0x12, (n >> 4) & 0xFF, (n >> 12) & 0xFF, 0xF0, 0x5A, 0x2E, 0x2D])
        if uid not in used:
            return uid
        n += 1
