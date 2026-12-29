"""Decode the UPVH vehicle hierarchy (AWHF format) in dngvehicles.sp.

UPVH sits in VEHC/NONR of a vehicle's full entry (spool ID N). Layout,
little-endian, checked against all 150 vanilla vehicles (see research/upvh.md):

    header (0x60)
      0x00 "AWHF"
      0x04 u32 model UID high dword, 0x08 u32 low dword (MODL part 0's UID; DPL kept a
           format byte in the low byte of 0x04, DSF doesn't)
      0x0C u32 type = 26          0x10 u32 record count
      0x14 u32 hierarchy ID = spool ID    0x18 u32 PDL size (PDL runs to the end)
      0x26 u16 animation key count (13 vehicles)
      0x28 u8 markers   0x29 u8 opt_29  0x2A u8 hinges  0x2B u8 bodies  0x2C u8 seats  0x2D u8 mirrors
      0x2E u16 animation descriptor count
      0x32 u16 lights   0x34 u16 0x0CE8   0x36 u16 lod_links
      0x50 u16 attachments  0x52 u16 wheels  0x54 12 constant bytes
    records   count x 0x50, depth-first; see Record
    hinges    x 0x30 {vec4 pivot, vec4 axis, f32 limit, f32 param, 8 bytes 0}
    bodies    x 0xB0 {3x4 rotation, vec4 position, vec4 inertia xyz + mass,
                      4x4 matrix (identity), 0x20 bytes 0}
    markers   x 0x20 {vec4 position, vec4 quaternion}
    seats     x 0x30 {vec4 position, vec4 quaternion, u32, u32, 8 bytes 0}
    mirrors   x 0x10 {vec4 position}
    animation 16-byte descriptors then 16-byte keys (independent u16 counts)
    lights    x 0x40 {vec4 position, vec4 direction, f32, f32, u32 id, u32 flags, vec4 junk}
    lod_links x 0x10 {u64 interior part UID, u64 exterior part UID} (halves swapped, -1 = none)
    attach    x 0x20 {vec4 position, 16 bytes partly junk}
    wheels    x 0x20 {vec4 hub position, vec4 quaternion}
    PDL       {u32 1, u32 model count, u32 size, u32 0x10}, then collision models:
              {u32 size = 0x10 + n * 0x60, u32 n * 0x60, f32 radius, u32 n}, n x 0x60
              primitives {4x4 matrix, u32 0x60, u32 flags, 8 bytes, vec4 extents, ...}

Part UIDs are stored with their two 32-bit halves swapped relative to MODL.

Usage:
    uv run dsff upvh summary <archive> 3            # VEHC index of a full entry
    uv run dsff upvh summary <archive> --id 304     # or a spool ID
    uv run dsff upvh lint <archive> --id 304        # cross-checks for converted cars
"""

from __future__ import annotations

import argparse
import struct
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from dsfforza.formats.chnk import Entry, child, find, leaf_bytes, read_chunk
from dsfforza.formats.vehicles import parse_sslp

RECORD_SIZE = 0x50
HEADER_SIZE = 0x60
NONE_UID = b"\xff" * 8

RECORD_TYPES = {1: "part", 2: "wheel", 3: "marker", 4: "root", 5: "chassis", 17: "light", 18: "seat"}

# +0x0C u32 descendant subtree bitmask (Driver.exe 0088D810 / 0088D930 / 0088D540 / 0086FBD0):
# bits 0..29 = 1 << (descendant.type - 1); bit 30 = any strict descendant has hinge >= 0.
SUBTREE_HINGED_BIT = 1 << 30

# +0x10 u32 panel damage/swing/mirror flags (Driver.exe 00880280 / 0087EA00 / 00874B00 / 0088E310 / 0089DE20 / 008A3820).
FLAG_CAN_OPEN = 0x00000001  # bit 0: panel damage enabled (type 1; 00880460 skips wheels)
FLAG_CAN_DETACH = 0x00000002  # bit 1: panel can detach (cleared on doors / special roles by 0088E3F0)
FLAG_HAS_MIRROR = 0x00000004  # bit 2: wing-mirror spring damper (mirror >= 0 on 10,959/10,959 vanilla)
FLAG_HINGE_AXIS_MASK = 0x003F0000  # bits 16..21: signed hinge axis; runtime tests only != 0
FLAG_FRONT_ZONE = 0x00400000  # bit 22: overwritten at load time by 0088E401 (0 on disk)
FLAG_REAR_ZONE = 0x00800000  # bit 23: overwritten at load time by 0088E42B (0 on disk)
FLAG_RUNTIME_MASK = FLAG_CAN_OPEN | FLAG_CAN_DETACH | FLAG_HAS_MIRROR | FLAG_HINGE_AXIS_MASK

# Signed hinge axis bit values shifted into +0x10 bits 16..21 (i.e. +0x12 bits 0..5).
HINGE_AXIS_BITS = {"-X": 0x01, "-Y": 0x02, "-Z": 0x04, "+X": 0x08, "+Y": 0x10, "+Z": 0x20}

# Roles whose +0x10 bit 1 (can_detach) or bits 16..21 (hinge axis) are cleared at load time (0088E3F0..0088E3F6).
LOAD_CLEAR_DETACH_ROLES = frozenset({31, 32, 52, 53, 54, 55, 56, 57, 0x0E, 0x58, 0x8F, 0x90, 0xC0})
LOAD_CLEAR_AXIS_ROLES = frozenset({0x0E, 0x58, 0x8F, 0x90, 0xC0})

# (name, entry size) in file order; counts come from the header.
TABLES = [
    ("hinges", 0x30),
    ("bodies", 0xB0),
    ("markers", 0x20),
    ("seats", 0x30),
    ("mirrors", 0x10),
    # Driver.exe 00890377, 00890386, including disabled tracks.
    ("anim_descriptors", 0x10),
    ("anim_keys", 0x10),
    ("lights", 0x40),
    ("lod_links", 0x10),
    ("attachments", 0x20),
    ("wheels", 0x20),
]


_RECORD_STRUCT = struct.Struct("<8sHH8xH4xhhhixxbbxxh4xh2xh8xhhh12x")
_HEADER_COUNTS_STRUCT = struct.Struct("<HBxBBBBH2xH2xH24xHH")


def swap_uid(uid: bytes) -> bytes:
    """UPVH <-> MODL UID byte order (the two 32-bit halves are swapped)."""
    return uid[4:] + uid[:4]


@dataclass(slots=True)
class Record:
    index: int
    uid: bytes | None  # in MODL byte order
    type: int
    role: int  # +0x0A, part role enum (wheels 27..30, marker kinds ...)
    subtree: int  # +0x14, records in this subtree, self included
    marker: int  # +0x1A -> markers
    hinge: int  # +0x1C -> hinges
    body: int  # +0x1E -> bodies
    collision: int  # +0x20, offset of the collision model from PDL + 0x10, or -1
    seat: int  # +0x26 (i8) -> seats
    mirror: int  # +0x27 (i8) -> mirrors
    model: int  # +0x2A, running number over part/wheel records
    light: int  # +0x30 -> lights
    slot: int  # +0x34, running number over most part records (meaning unknown)
    lod_link: int  # +0x3E -> lod_links
    attachment: int  # +0x40 -> attachments
    wheel: int  # +0x42 -> wheels
    raw: bytes

    @property
    def type_name(self) -> str:
        return RECORD_TYPES.get(self.type, f"type{self.type}")


@dataclass
class Hierarchy:
    model_uid: bytes  # MODL byte order
    format: int
    type: int
    hierarchy_id: int
    pdl_size: int
    counts: dict[str, int]
    offsets: dict[str, int]  # table name -> file offset
    records: list[Record] = field(default_factory=list)
    data: bytes = b""

    def table(self, name: str) -> list[bytes]:
        size = dict(TABLES)[name]
        start = self.offsets[name]
        return [self.data[start + i * size : start + (i + 1) * size] for i in range(self.counts[name])]

    def vec4s(self, name: str, at: int = 0) -> list[tuple[float, ...]]:
        return [struct.unpack_from("<4f", entry, at) for entry in self.table(name)]

    def lod_links(self) -> list[tuple[bytes | None, bytes | None]]:
        out = []
        for entry in self.table("lod_links"):
            pair = []
            for raw in (entry[:8], entry[8:]):
                pair.append(None if raw == NONE_UID else swap_uid(raw))
            out.append(tuple(pair))
        return out

    @property
    def pdl_offset(self) -> int:
        return len(self.data) - self.pdl_size


def parse(data: bytes) -> Hierarchy:
    if len(data) < HEADER_SIZE or data[:4] != b"AWHF":
        raise ValueError(f"not AWHF: {data[:4]!r}")
    word1, word2, type_, count, hierarchy_id, pdl_size = struct.unpack_from("<6I", data, 4)
    model_uid = struct.pack("<II", word2, word1)
    (
        anim_keys,
        markers,
        hinges,
        bodies,
        seats,
        mirrors,
        anim_descriptors,
        lights,
        lod_links,
        attachments,
        wheels,
    ) = _HEADER_COUNTS_STRUCT.unpack_from(data, 0x26)
    counts = {
        "hinges": hinges,
        "bodies": bodies,
        "markers": markers,
        "seats": seats,
        "mirrors": mirrors,
        "anim_descriptors": anim_descriptors,
        "anim_keys": anim_keys,
        "lights": lights,
        "lod_links": lod_links,
        "attachments": attachments,
        "wheels": wheels,
    }
    offsets, offset = {}, HEADER_SIZE + count * RECORD_SIZE
    for name, size in TABLES:
        offsets[name] = offset
        offset += counts[name] * size
    if offset + pdl_size != len(data):
        raise ValueError(f"tables end at {offset:#x}, but PDL ({pdl_size:#x}) starts at {len(data) - pdl_size:#x}")
    rec_unpack = _RECORD_STRUCT.unpack_from
    none_uid = NONE_UID
    rec_cls = Record
    records: list[Record] = []
    append = records.append
    r = HEADER_SIZE
    for i in range(count):
        (
            raw_uid,
            rtype,
            role,
            subtree,
            marker,
            hinge,
            body,
            collision,
            seat,
            mirror,
            model,
            light,
            slot,
            lod_link,
            attachment,
            wheel,
        ) = rec_unpack(data, r)
        append(
            rec_cls(
                i,
                None if raw_uid == none_uid else raw_uid[4:] + raw_uid[:4],
                rtype,
                role,
                subtree,
                marker,
                hinge,
                body,
                collision,
                seat,
                mirror,
                model,
                light,
                slot,
                lod_link,
                attachment,
                wheel,
                data[r : r + RECORD_SIZE],
            )
        )
        r += RECORD_SIZE
    return Hierarchy(
        model_uid, word1 & 0xFF, type_, hierarchy_id, pdl_size, counts, offsets, records=records, data=data
    )


# --- hierarchy tree -------------------------------------------------------------


def parents(h: Hierarchy) -> list[int | None]:
    """Record index -> its parent's (depth-first, subtree sizes)."""
    out: list[int | None] = [None] * len(h.records)
    stack: list[tuple[int, int]] = []
    for r in h.records:
        while stack and stack[-1][1] <= r.index:
            stack.pop()
        out[r.index] = stack[-1][0] if stack else None
        stack.append((r.index, r.index + r.subtree))
    return out


def read_tree_fields(raw: bytes | bytearray) -> tuple[int, int, int]:
    """(+0x0C bit 0, +0x16, +0x18) of one raw UPVH record."""
    return (struct.unpack_from("<H", raw, 0x0C)[0] & 1,) + struct.unpack_from("<HH", raw, 0x16)


def read_subtree_mask(raw: bytes | bytearray) -> int:
    """Full 32-bit descendant subtree bitmask at record +0x0C..+0x0F."""
    return struct.unpack_from("<I", raw, 0x0C)[0]


def subtree_masks(records, sub_of=None) -> list[int]:
    """Confirmed-static 32-bit +0x0C subtree bitmask per raw record (10,959/10,959 vanilla).

    For each strict descendant d of record k: sets bit ``d.type - 1`` (bits 0..29) and
    bit 30 (``SUBTREE_HINGED_BIT``) if ``d.hinge >= 0``. Read by ``0088D810`` /
    ``0088D930`` (using traversal mask table ``0x00E39C88``), ``0088D540``, ``0086FBD0``
    and leaf-skip checks (``dword [rec+0x0C] == 0``) in ``0088E310`` and friends.
    """
    sub = sub_of or [struct.unpack_from("<H", r, 0x14)[0] for r in records]
    types = [struct.unpack_from("<H", r, 0x08)[0] for r in records]
    hinged = [struct.unpack_from("<h", r, 0x1C)[0] >= 0 for r in records]
    out: list[int] = []
    for k in range(len(records)):
        mask = 0
        for j in range(k + 1, k + sub[k]):
            t = types[j]
            if 1 <= t <= 30:
                mask |= 1 << (t - 1)
            if hinged[j]:
                mask |= SUBTREE_HINGED_BIT
        out.append(mask)
    return out


def read_record_flags(raw: bytes | bytearray) -> int:
    """32-bit panel damage/swing/mirror flags dword at record +0x10..+0x13."""
    return struct.unpack_from("<I", raw, 0x10)[0]


def hinge_axis_bit(axis: tuple[float, float, float]) -> int:
    """Dominant signed axis bit (0x01..0x20) for +0x10 bits 16..21 from a 3D hinge axis."""
    ax, ay, az = axis
    best = max(abs(ax), abs(ay), abs(az))
    if best == 0.0:
        return 0
    if abs(ax) == best:
        return HINGE_AXIS_BITS["+X" if ax >= 0 else "-X"]
    if abs(ay) == best:
        return HINGE_AXIS_BITS["+Y" if ay >= 0 else "-Y"]
    return HINGE_AXIS_BITS["+Z" if az >= 0 else "-Z"]


def record_flags(
    kind: int,
    *,
    can_detach: bool = False,
    has_mirror: bool = False,
    hinge_axis_bits: int = 0,
) -> int:
    """Build the confirmed-static runtime-read +0x10 u32 flags dword for a UPVH record.

    Bits 22..23 (front/rear damage zone) are always 0 on disk and overwritten at load
    time by ``0088E401..0088E439``. Unread exporter bits (3..15, 24..31) are 0.
    """
    flags = FLAG_CAN_OPEN if kind == 1 else 0
    if can_detach:
        flags |= FLAG_CAN_DETACH
    if has_mirror:
        flags |= FLAG_HAS_MIRROR
    flags |= (hinge_axis_bits & 0x3F) << 16
    return flags


def read_variant_mask(raw: bytes | bytearray) -> int:
    """Chassis-variant visibility bitmask at record +0x32 (``0088CC50``, ``00871EC0``)."""
    return struct.unpack_from("<H", raw, 0x32)[0]


def read_hull_primitives(raw: bytes | bytearray) -> tuple[int, int]:
    """(root-PDL byte offset +0x36, primitive count +0x3C) disabled on variant/detach."""
    return struct.unpack_from("<h", raw, 0x36)[0], struct.unpack_from("<H", raw, 0x3C)[0]


def read_alt_collision(raw: bytes | bytearray) -> int:
    """Alternate/damaged PDL collision model offset at record +0x38 (``-1`` if none)."""
    return struct.unpack_from("<i", raw, 0x38)[0]


def tree_fields(records, sub_of=None) -> list[tuple[int, int, int]]:
    """Per raw record, what vanilla hierarchies write from the tree's shape (10,956 of
    10,959 vanilla records; the rest are three headlights on hosts 210 and 217):
    +0x0C bit 0, set if the record has any strict part (type 1) descendant (aligned with
    ``subtree_masks`` bit 0); +0x18, how many hinged records among it and its ancestors
    end their subtree where its own ends (the hinge transforms the engine pops there);
    +0x16, the same on a leaf but the list's last, else 0. A door left with bit 0 and no
    mirror crashed forceOpenPanels, and so did a mirror moved under the chassis with its
    old pop counts (research/damage.md)."""
    sub = sub_of or [struct.unpack_from("<H", r, 0x14)[0] for r in records]
    types = [struct.unpack_from("<H", r, 0x08)[0] for r in records]
    hinged = [struct.unpack_from("<h", r, 0x1C)[0] >= 0 for r in records]
    par: list[int | None] = [None] * len(records)
    stack: list[tuple[int, int]] = []
    for k in range(len(records)):
        while stack and stack[-1][1] <= k:
            stack.pop()
        par[k] = stack[-1][0] if stack else None
        stack.append((k, k + sub[k]))
    out = []
    for k in range(len(records)):
        end = k + sub[k]
        has_part = int(any(types[j] == 1 for j in range(k + 1, end)))
        pops, x = 0, k
        while x is not None:
            pops += hinged[x] and x + sub[x] == end
            x = par[x]
        leaf = pops if sub[k] == 1 and end < len(records) else 0
        out.append((has_part, leaf, pops))
    return out


def retree(h: Hierarchy, records: bytearray, source: list[int]) -> bytearray:
    """``records`` (the edited list, raw) with the fields that follow the tree's shape
    (``tree_fields``: +0x0C bit 0, the hinge pop counts +0x16/+0x18) written again for
    the new tree, on every record whose source (``source[k]``, its index in ``h``)
    followed them (a few vanilla exporter quirks stay)."""
    size = RECORD_SIZE
    old = [r.raw for r in h.records]
    before = tree_fields(old)
    raw = [records[k * size : (k + 1) * size] for k in range(len(records) // size)]
    for k, (r, fields) in enumerate(zip(raw, tree_fields(raw), strict=True)):
        if read_tree_fields(old[source[k]]) == before[source[k]]:
            struct.pack_into("<H", r, 0x0C, (struct.unpack_from("<H", r, 0x0C)[0] & ~1) | fields[0])
            struct.pack_into("<HH", r, 0x16, *fields[1:])
    return bytearray(b"".join(raw))


# --- archive access -------------------------------------------------------------


def entries_for(stream, root_entries: list[Entry], spool_id: int | None, vehc: int | None) -> dict[int, Entry]:
    """Kind -> VEHC entry for a vehicle, from its spool ID (or the full entry's VEHC index)."""
    ssic = find(root_entries, "SSIC")
    records = parse_sslp(leaf_bytes(stream, find(find(ssic.children, "NONR").children, "SSLP")))
    if spool_id is None:
        spool_id = next(sid for sid, index, kind in records if index == vehc and kind == 0)
    by_id = {sid: index for sid, index, _ in records}
    return {kind: root_entries[by_id[spool_id + kind * 1000]] for kind in (0, 1, 2) if spool_id + kind * 1000 in by_id}


def modl_part_uids(data: bytes) -> list[bytes]:
    count = struct.unpack_from("<I", data)[0]
    return [data[0x10 + p * 0x60 + 0x40 : 0x10 + p * 0x60 + 0x48] for p in range(count)]


def drsp_uids(stream, vehc: Entry) -> list[tuple[str, int, str, bytes]]:
    """(tag, child index, field, uid) for every UID a DRSP defines or references."""
    out = []
    header = {"SBMC": "SBBH", "VXCK": "VXHD", "IXCK": "IXHD", "TEXC": "UIDC", "MACO": "MAHE"}
    drsp = child(child(vehc, "MDXN"), "DRSP")
    view_fn = getattr(stream, "view_part", None)
    viewed = view_fn(vehc.offset) if view_fn is not None else None
    mv = viewed[0] if viewed is not None else None
    bias = viewed[1] if viewed is not None else 0
    unpack_u32 = struct.Struct("<I").unpack_from

    def _get_view(entry: Entry):
        if entry.payload is not None:
            return entry.payload, 0, len(entry.payload)
        if mv is not None:
            rel = entry.offset - bias
            if rel >= 0 and rel + entry.size <= len(mv):
                return mv, rel, entry.size
        raw = leaf_bytes(stream, entry)
        return raw, 0, len(raw)

    for n, c in enumerate(drsp.children):
        want = header.get(c.tag)
        if want is None:
            continue
        sub = child(c, want)
        buf, off, _sz = _get_view(sub)
        out.append((c.tag, n, "uid", bytes(buf[off : off + 8])))
        if c.tag == "SBMC":
            out += [
                (c.tag, n, "material", bytes(buf[off + 8 : off + 16])),
                (c.tag, n, "vertex_buffer", bytes(buf[off + 16 : off + 24])),
                (c.tag, n, "index_buffer", bytes(buf[off + 0x30 : off + 0x38])),
            ]
        elif c.tag == "MACO":
            # MARP: {char name[32], u8 value[16], u32 type}; type 9 holds a texture UID.
            for marc in c.children:
                if marc.tag != "MARC":
                    continue
                for marp in marc.children:
                    if marp.tag != "MARP":
                        continue
                    pbuf, poff, plen = _get_view(marp)
                    for k in range(0, plen - 51, 52):
                        if unpack_u32(pbuf, poff + k + 48)[0] == 9:
                            out.append((c.tag, n, "texture", bytes(pbuf[poff + k + 32 : poff + k + 40])))
    return out


def shared_uids(stream, root_entries: list[Entry]) -> set[bytes]:
    """Material (MAHE) and texture (UIDC) UIDs the archive's shared chunk SSIC defines."""
    from dsfforza.formats.chnk import walk

    out = set()
    for e in root_entries:
        if e.tag == "SSIC":
            for _, leaf in walk(e.children):
                if leaf.children is None and leaf.tag in ("MAHE", "UIDC"):
                    out.add(_leaf(stream, leaf)[:8])
    return out


_leaf = leaf_bytes


_UID_HEADER = {"SBMC": "SBBH", "VXCK": "VXHD", "IXCK": "IXHD", "TEXC": "UIDC", "MACO": "MAHE"}
_UID_HEADER_BYTES = {k: v.encode("latin-1") for k, v in _UID_HEADER.items()}


def _extract_child_uid_from_buf(
    buf: bytes | memoryview, rel: int, want_tag: bytes, res_size: int | None = None
) -> bytes | None:
    """Extract the first 8 bytes of child `want_tag` from an in-memory CHNK header slice,
    bounded to the resource's declared extent `res_size`."""
    from dsfforza.formats import chnk as chnk_mod

    avail = len(buf) - rel
    if res_size is not None and res_size < avail:
        avail = res_size
    if avail < chnk_mod.HEADER.size:
        return None
    magic, _total, count, _ver = chnk_mod.HEADER.unpack_from(buf, rel)
    if magic != chnk_mod.MAGIC:
        return None
    table_end = chnk_mod.HEADER.size + count * chnk_mod.ENTRY.size
    if avail < table_end:
        return None
    pos = rel + chnk_mod.HEADER.size
    for _ in range(count):
        tag_raw, offset, _ver, _nlen, _al, _res, size = chnk_mod.ENTRY.unpack_from(buf, pos)
        pos += chnk_mod.ENTRY.size
        if tag_raw == want_tag:
            if offset + 8 <= avail and size >= 8:
                return buf[rel + offset : rel + offset + 8]
            return None
    return None


def _mv_chunk_header(mv: memoryview, off: int, end: int):
    from dsfforza.formats import chnk as chnk_mod

    hdr_sz, ent_sz = chnk_mod.HEADER.size, chnk_mod.ENTRY.size
    if off < 0 or end > len(mv) or end - off < hdr_sz:
        return None
    magic, _, cnt, ver = chnk_mod.HEADER.unpack_from(mv, off)
    if magic != chnk_mod.MAGIC or (ver & 0x80000000) or off + hdr_sz + cnt * ent_sz > end:
        return None
    return cnt, off + hdr_sz, ent_sz


def _mv_find_child(mv: memoryview, off: int, end: int, want_tag: bytes) -> tuple[int, int] | None:
    from dsfforza.formats import chnk as chnk_mod

    hdr = _mv_chunk_header(mv, off, end)
    if hdr is None:
        return None
    cnt, pos, ent_sz = hdr
    ent_unpack = chnk_mod.ENTRY.unpack_from
    for _ in range(cnt):
        tag_b, rel, _, _, _, _, sz = ent_unpack(mv, pos)
        pos += ent_sz
        if tag_b == want_tag:
            c_off = off + rel
            return (c_off, sz) if c_off + sz <= end else None
    return None


def _mv_modl_parts(mv: memoryview, nonr_off: int, nonr_end: int) -> set[bytes] | None:
    modl = _mv_find_child(mv, nonr_off, nonr_end, b"MODL")
    if modl is None:
        return None
    m_off, m_sz = modl
    if m_sz < 4:
        return None
    p_cnt = struct.unpack_from("<I", mv, m_off)[0]
    if 0x10 + p_cnt * 0x60 > m_sz:
        return None
    return {bytes(mv[m_off + 0x10 + p * 0x60 + 0x40 : m_off + 0x10 + p * 0x60 + 0x48]) for p in range(p_cnt)}


def _mv_drsp_resources(mv: memoryview, mdxn_off: int, mdxn_end: int) -> set[bytes] | None:
    from dsfforza.formats import chnk as chnk_mod

    drsp = _mv_find_child(mv, mdxn_off, mdxn_end, b"DRSP")
    if drsp is None:
        return None
    drsp_off, drsp_sz = drsp
    drsp_end = drsp_off + drsp_sz
    hdr = _mv_chunk_header(mv, drsp_off, drsp_end)
    if hdr is None:
        return None
    d_cnt, pos, ent_sz = hdr
    ent_unpack = chnk_mod.ENTRY.unpack_from
    resources: set[bytes] = set()
    uid_hdr_b = _UID_HEADER_BYTES_B
    for _ in range(d_cnt):
        tag_b, rel, _, _, _, _, sz = ent_unpack(mv, pos)
        pos += ent_sz
        want_b = uid_hdr_b.get(tag_b)
        if want_b is None:
            continue
        r_off = drsp_off + rel
        found = _mv_find_child(mv, r_off, r_off + sz, want_b) if r_off + sz <= drsp_end else None
        if found is None or found[1] < 8:
            return None
        resources.add(bytes(mv[found[0] : found[0] + 8]))
    return resources


def _defined_by_mv(mv: memoryview, vehc_rel: int, vehc_size: int) -> tuple[set[bytes], set[bytes]] | None:
    """Zero-allocation direct-memoryview UID scan for an uncompressed shallow VEHC entry."""
    vehc_end = vehc_rel + vehc_size
    nonr = _mv_find_child(mv, vehc_rel, vehc_end, b"NONR")
    mdxn = _mv_find_child(mv, vehc_rel, vehc_end, b"MDXN")
    if nonr is None or mdxn is None:
        return None
    parts = _mv_modl_parts(mv, nonr[0], nonr[0] + nonr[1])
    if parts is None:
        return None
    resources = _mv_drsp_resources(mv, mdxn[0], mdxn[0] + mdxn[1])
    if resources is None:
        return None
    return resources, parts


_UID_HEADER_BYTES_B = {k.encode("latin-1"): v for k, v in _UID_HEADER_BYTES.items()}


def _defined_by_shallow(stream, vehc: Entry) -> tuple[set[bytes], set[bytes]]:
    """Fast streaming equivalent of `defined_by` for depth-0 shallow VEHC entries: reads
    only MODL and the 8-byte UID headers of DRSP resources with coalesced I/O, without
    retaining CHNK trees."""
    view_fn = getattr(stream, "view_part", None)
    if view_fn is not None:
        viewed = view_fn(vehc.offset)
        if viewed is not None:
            fast = _defined_by_mv(viewed[0], vehc.offset - viewed[1], vehc.size)
            if fast is not None:
                return fast
    top = read_chunk(stream, vehc.offset, depth=0).entries
    nonr = find(top, "NONR")
    nonr_ch = read_chunk(stream, nonr.offset, depth=0).entries
    parts = set(modl_part_uids(_leaf(stream, find(nonr_ch, "MODL"))))

    mdxn = find(top, "MDXN")
    mdxn_ch = read_chunk(stream, mdxn.offset, depth=0).entries
    drsp = find(mdxn_ch, "DRSP")
    drsp_ch = read_chunk(stream, drsp.offset, depth=0).entries

    view_fn = getattr(stream, "view_part", None)
    if view_fn is not None:
        viewed = view_fn(drsp.offset)
        if viewed is not None:
            mv, bias = viewed
            mv_len = len(mv)
            resources: set[bytes] = set()
            for c in drsp_ch:
                want_b = _UID_HEADER_BYTES.get(c.tag)
                if want_b is None:
                    continue
                rel = c.offset - bias
                uid = _extract_child_uid_from_buf(mv, rel, want_b, c.size) if 0 <= rel < mv_len else None
                if uid is None:
                    sub = find(read_chunk(stream, c.offset, depth=0).entries, _UID_HEADER[c.tag])
                    uid = _leaf(stream, sub)[:8]
                else:
                    uid = bytes(uid)
                resources.add(uid)
            return resources, parts

    targets = sorted(
        (
            (c.offset, min(c.size, 512), c.size, _UID_HEADER_BYTES[c.tag], _UID_HEADER[c.tag])
            for c in drsp_ch
            if c.tag in _UID_HEADER
        ),
        key=lambda item: item[0],
    )
    resources: set[bytes] = set()
    i = 0
    n_t = len(targets)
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
            uid = _extract_child_uid_from_buf(buf, off - span_start, want_b, res_size)
            if uid is None:
                sub = find(read_chunk(stream, off, depth=0).entries, want_s)
                uid = _leaf(stream, sub)[:8]
            resources.add(uid)
        i = j
    return resources, parts


def defined_by(stream, vehc: Entry) -> tuple[set[bytes], set[bytes]]:
    """(resource UIDs the VEHC's DRSP defines, its MODL part UIDs)."""
    if vehc.children is None:
        return _defined_by_shallow(stream, vehc)
    resources = set()
    for c in child(child(vehc, "MDXN"), "DRSP").children:
        want = _UID_HEADER.get(c.tag)
        if want is not None:
            resources.add(_leaf(stream, child(c, want))[:8])
    return resources, set(modl_part_uids(_leaf(stream, child(child(vehc, "NONR"), "MODL"))))


def references(
    stream,
    kinds: dict[int, Entry],
    *,
    pre_uids: dict[int, list[tuple[str, int, str, bytes]]] | None = None,
    pre_modls: dict[int, bytes] | None = None,
    pre_h: Hierarchy | None = None,
) -> list[tuple[str, bytes]]:
    """(where, uid) for every UID a vehicle's entries refer to: SBBH material and
    buffers, material texture parameters, MDID, buffer dependency lists, MODL LOD
    submodel lists, and the UPVH's part references (header, records, LOD links,
    attachments). Part UIDs come back in MODL byte order."""
    out = []
    for kind, vehc in kinds.items():
        du = pre_uids[kind] if (pre_uids is not None and kind in pre_uids) else drsp_uids(stream, vehc)
        out += [(f"kind {kind} {tag} {f}", u) for tag, _, f, u in du if f != "uid"]
        drsp = child(child(vehc, "MDXN"), "DRSP")
        for c in drsp.children:
            if c.tag == "MDID":
                d = _leaf(stream, c)
                out += [(f"kind {kind} MDID", d[i : i + 8]) for i in range(0, len(d) - 7, 8)]
            elif c.tag in ("VXCK", "IXCK"):
                dep = next(k for k in c.children if k.tag in ("VXDP", "IXDP"))
                d = _leaf(stream, dep)
                # VXDP: n UIDs then n zero bytes; IXDP: n UIDs (vanilla layout)
                n = len(d) // 9 if dep.tag == "VXDP" else len(d) // 8
                out += [(f"kind {kind} {dep.tag}", d[i * 8 : i * 8 + 8]) for i in range(n)]
        modl = (
            pre_modls[kind]
            if (pre_modls is not None and kind in pre_modls)
            else _leaf(stream, child(child(vehc, "NONR"), "MODL"))
        )
        part_count = struct.unpack_from("<I", modl)[0]
        for p in range(part_count):
            count, offset = struct.unpack_from("<II", modl, 0x10 + p * 0x60 + 0x48)
            for k in range(count):
                mask, n, uid_offset, _ = struct.unpack_from("<4I", modl, offset + k * 16)
                out += [
                    (f"kind {kind} MODL part {p} mask {mask}", modl[uid_offset + i * 8 : uid_offset + i * 8 + 8])
                    for i in range(n)
                ]
    if 0 in kinds:
        h = pre_h if pre_h is not None else parse(_leaf(stream, child(child(kinds[0], "NONR"), "UPVH")))
        out.append(("UPVH model UID", h.model_uid))
        out += [(f"UPVH record {r.index}", r.uid) for r in h.records if r.uid]
        for n, (interior, exterior) in enumerate(h.lod_links()):
            out += [
                (f"UPVH lod_link {n} {which}", u) for which, u in (("interior", interior), ("exterior", exterior)) if u
            ]
        for n, a in enumerate(h.table("attachments")):
            out.append((f"UPVH attachment {n}", swap_uid(a[0x10:0x18])))
    return [(where, u) for where, u in out if u not in (bytes(8), NONE_UID)]


def uid_owners(stream, root_entries: list[Entry]) -> dict[bytes, list[tuple[int, str]]]:
    """UID -> (id of the entry, its name) of every VEHC entry that defines it (resource or
    MODL part UID), in archive order: foreign_uids' table, made once per archive."""
    out: dict[bytes, list[tuple[int, str]]] = {}
    for e in root_entries:
        if e.tag != "VEHC":
            continue
        r, p = defined_by(stream, e)
        for u in r | p:
            out.setdefault(u, []).append((id(e), e.name or "?"))
    return out


def foreign_uids(
    stream,
    root_entries: list[Entry],
    kinds: dict[int, Entry],
    owners: dict | None = None,
    facts: dict | None = None,
    *,
    pre_uids: dict[int, list[tuple[str, int, str, bytes]]] | None = None,
    pre_parts: dict[int, list[bytes]] | None = None,
    pre_modls: dict[int, bytes] | None = None,
    pre_h: Hierarchy | None = None,
) -> list[str]:
    """Cross-vehicle UID problems for one vehicle (its three VEHC entries):

    - a UID it references that another vehicle defines but it doesn't (the
      game resolves UIDs through global tables, so that reference draws the
      other vehicle's data whenever that vehicle is loaded);
    - a resource or MODL part UID it defines that another vehicle defines too.

    UIDs no vehicle defines (the engine's shared materials) are fine. Vanilla
    vehicles never share part or resource UIDs; clones that kept the host's
    part UIDs turned into the host in game. `owners`:
    uid_owners of the archive (made here when not given). `facts` (a dict) gets
    "refs_ext", the UIDs the vehicle references but doesn't define (hex): what another
    vehicle's change must not define for this result to hold, and, when it has a
    "defined" key, the UIDs the vehicle defines (src/dsfforza/build/pack_reuse.py)."""
    mine = {id(e) for e in kinds.values()}
    own_res, own_parts = set(), set()
    if pre_uids is not None and pre_parts is not None:
        for k in kinds:
            own_res.update(u for _, _, f, u in pre_uids[k] if f == "uid")
            own_parts.update(pre_parts[k])
    else:
        for e in kinds.values():
            r, p = defined_by(stream, e)
            own_res |= r
            own_parts |= p
    if owners is None:
        owners = uid_owners(stream, root_entries)
    refs = references(stream, kinds, pre_uids=pre_uids, pre_modls=pre_modls, pre_h=pre_h)
    if facts is not None:
        none = (bytes(8), NONE_UID)
        facts["refs_ext"] = sorted(
            {u.hex() for _, u in refs if u not in own_res and u not in own_parts and u not in none}
        )
        if "defined" in facts:  # asked for (lint-many --defined)
            facts["defined"] = sorted(u.hex() for u in own_res | own_parts)
    # UID -> the first other vehicle entry (archive order) that defines it.
    others: dict[bytes, str] = {}
    for u in {u for _, u in refs} | own_res | own_parts:
        name = next((n for key, n in owners.get(u, ()) if key not in mine), None)
        if name is not None:
            others[u] = name
    problems = []
    for what, own in (("resource", own_res), ("MODL part", own_parts)):
        shared = sorted(u.hex() for u in own if u in others)
        if shared:
            problems.append(f"{len(shared)} {what} UIDs are also defined by other vehicles, e.g. {shared[:3]}")
    foreign: dict[str, list[str]] = {}
    for where, u in refs:
        if u in others and u not in own_res and u not in own_parts:
            foreign.setdefault(where.split(" ", 2)[0] + " " + where.split(" ", 2)[1], []).append(
                f"{where}: {u.hex()} ({others[u]})"
            )
    for group, items in foreign.items():
        problems.append(f"{len(items)} references only another vehicle defines ({group}), e.g. {items[:2]}")
    return problems


def borrowed_from_full(stream, kinds: dict[int, Entry]) -> set[bytes]:
    """Material and texture UIDs that the interior/exterior entries use but only the
    full entry defines."""
    uids = {kind: drsp_uids(stream, e) for kind, e in kinds.items()}
    full = {u for _, _, f, u in uids.get(0, []) if f == "uid"}
    out = set()
    for kind in (1, 2):
        local = {u for _, _, f, u in uids.get(kind, []) if f == "uid"}
        out |= {u for _, _, f, u in uids.get(kind, []) if f in ("material", "texture") and u not in local and u in full}
    return out


# --- commands -----------------------------------------------------------------


def _part_submodels(modl: bytes, p: int) -> int:
    count, offset = struct.unpack_from("<II", modl, 0x10 + p * 0x60 + 0x48)
    return sum(struct.unpack_from("<I", modl, offset + k * 16 + 4)[0] for k in range(count))


def fmt_index(value: int) -> str:
    return "-" if value < 0 else str(value)


def cmd_summary(args: argparse.Namespace) -> None:
    with args.archive.open("rb") as stream:
        root = read_chunk(stream, 0)
        kinds = entries_for(stream, root.entries, args.id, args.vehc)
        full = kinds[0]
        h = parse(leaf_bytes(stream, child(child(full, "NONR"), "UPVH")))
        modl = modl_part_uids(leaf_bytes(stream, child(child(full, "NONR"), "MODL")))
    print(
        f"UPVH '{full.name}': model {h.model_uid.hex()}, type {h.type}, {len(h.records)} records, "
        f"hierarchy ID {h.hierarchy_id}, PDL {h.pdl_size:#x} at {h.pdl_offset:#x}"
    )
    width = max(len(name) for name, _ in TABLES)
    for name, _ in TABLES:
        print(f"  {name:{width}s} {h.counts[name]:3d} at {h.offsets[name]:#06x}")
    print("  rec  off   type     role sub  uid               modl  mk hg bd  coll   st mr mdl lt slot ll at wh")
    for r in h.records:
        part = modl.index(r.uid) if r.uid in modl else None
        print(
            f"  {r.index:3d} {HEADER_SIZE + r.index * RECORD_SIZE:#06x} {r.type_name:8s} {r.role:4d} {r.subtree:3d}  "
            f"{r.uid.hex() if r.uid else '-':16s}  {'-' if part is None else part:>4}  "
            + " ".join(f"{fmt_index(v):>2}" for v in (r.marker, r.hinge, r.body))
            + f" {r.collision if r.collision >= 0 else '-':>5}  "
            + " ".join(
                f"{fmt_index(v):>2}"
                for v in (r.seat, r.mirror, r.model, r.light, r.slot, r.lod_link, r.attachment, r.wheel)
            )
        )
    if args.tables:
        for i, (pivot, axis) in enumerate(zip(h.vec4s("hinges"), h.vec4s("hinges", 0x10))):
            limit, param = struct.unpack_from("<2f", h.table("hinges")[i], 0x20)
            print(
                f"  hinge {i:2d} at {h.offsets['hinges'] + i * 0x30:#06x}: pivot {fmt3(pivot)} "
                f"axis {fmt3(axis)} limit {limit:.4f} param {param:g}"
            )
        for i, pos in enumerate(h.vec4s("wheels")):
            print(f"  wheel {i} at {h.offsets['wheels'] + i * 0x20:#06x}: hub {fmt3(pos)}")
        for i, (interior, exterior) in enumerate(h.lod_links()):
            print(
                f"  lod_link {i}: interior {interior.hex() if interior else '-'} "
                f"exterior {exterior.hex() if exterior else '-'}"
            )


def fmt3(v) -> str:
    return "({:.4f}, {:.4f}, {:.4f})".format(*v[:3])


class LintContext:
    """What the lints of several cars in one archive share: the archive's root, which
    vehicle defines each UID, the engine sound banks, and the vanilla archive's host
    tables. One lint walks the whole archive for these; a batch walks it once."""

    def __init__(
        self,
        stream,
        root_entries: list[Entry],
        vanilla: Path | None = None,
        patches: dict[int, tuple[int, int]] | None = None,
    ):
        self.stream, self.entries, self.vanilla_path = stream, root_entries, vanilla
        self._patches = patches or {}
        self._owners = None
        self.sound: dict = {}  # engine_sound.lint's cache
        self._vanilla = None  # (stream, root entries, shared UIDs, owns_stream)
        self._hosts: dict[int, tuple] = {}
        self._sslp: dict[int, int] | None = None
        self._sslp_by_vehc: dict[int, int] | None = None
        self._shared: set[bytes] | None = None
        self._ephemeral: set[int] = set()  # id(Entry) parsed on demand in kinds_for

    @property
    def owners(self) -> dict:
        if self._owners is None:
            self._owners = uid_owners(self.stream, self.entries)
        return self._owners

    def _sslp_maps(self) -> tuple[dict[int, int], dict[int, int]]:
        if self._sslp is None:
            ssic = find(self.entries, "SSIC")
            recs = parse_sslp(leaf_bytes(self.stream, find(find(ssic.children, "NONR").children, "SSLP")))
            self._sslp = {sid: index for sid, index, _ in recs}
            self._sslp_by_vehc = {index: sid for sid, index, kind in recs if kind == 0}
        assert self._sslp_by_vehc is not None
        return self._sslp, self._sslp_by_vehc

    def kinds_for(self, spool_id: int | None, vehc: int | None) -> dict[int, Entry]:
        by_id, by_vehc = self._sslp_maps()
        if spool_id is None:
            assert vehc is not None
            spool_id = by_vehc[vehc]
        out: dict[int, Entry] = {}
        try:
            for kind in (0, 1, 2):
                sid = spool_id + kind * 1000
                if sid in by_id:
                    e = self.entries[by_id[sid]]
                    if e.children is None:
                        e.children = read_chunk(self.stream, e.offset).entries
                        try:
                            patch = self._patches.get(id(e))
                            if patch is not None:
                                from dsfforza.build import clone_vehicle

                                clone_vehicle.patch_ids(self.stream, e, patch[0], patch[1])
                        except BaseException:
                            e.children = None
                            raise
                        self._ephemeral.add(id(e))
                    out[kind] = e
        except BaseException:
            self.release_kinds(out)
            raise
        return out

    def release_kinds(self, kinds: dict[int, Entry]) -> None:
        """Drop on-demand CHNK trees after linting one car so peak RAM stays flat."""
        for e in kinds.values():
            if id(e) in self._ephemeral:
                e.children = None
                self._ephemeral.discard(id(e))

    def _open_vanilla(self) -> tuple:
        if self._vanilla is None:
            from dsfforza.formats import chnk as chnk_mod
            from dsfforza.formats.vehicles import open_shallow

            raw_stream = self.vanilla_path.open("rb")
            stream = chnk_mod.MappedStream(raw_stream)
            # Shallow depth=0 root + SSIC only + on-demand VEHC parsing avoids duplicating a 60 MiB vanilla tree.
            root_entries, ssic, sslp_recs = open_shallow(stream)
            by_id = {sid: index for sid, index, _ in sslp_recs}
            self._vanilla = (stream, root_entries, by_id, shared_uids(stream, [ssic]), raw_stream)
        return self._vanilla[:4]

    def host_kinds(self, source: int) -> tuple:
        """(vanilla archive stream, {kind: entry}) of a vanilla host."""
        stream, entries, by_id, _ = self._open_vanilla()
        kinds = {}
        for kind in (0, 1, 2):
            sid = source + kind * 1000
            if sid in by_id:
                idx = by_id[sid]
                e = entries[idx]
                if e.children is None:
                    e.children = read_chunk(stream, e.offset).entries
                kinds[kind] = e
        return stream, kinds

    def host(self, source: int) -> tuple[set[bytes], list, set[bytes]]:
        """(borrowed_from_full, the host's DRSP UIDs, SSIC's shared UIDs) of a vanilla host."""
        if source not in self._hosts:
            stream, _, _, shared = self._open_vanilla()
            _, host = self.host_kinds(source)
            uids_by_kind = {kind: drsp_uids(stream, e) for kind, e in host.items()}
            full_def = {u for _, _, f, u in uids_by_kind.get(0, []) if f == "uid"}
            borrowed = set()
            for kind in (1, 2):
                items = uids_by_kind.get(kind, [])
                local = {u for _, _, f, u in items if f == "uid"}
                borrowed |= {
                    u for _, _, f, u in items if f in ("material", "texture") and u not in local and u in full_def
                }
            self._hosts[source] = (
                borrowed,
                [item for items in uids_by_kind.values() for item in items],
                shared,
            )
        return self._hosts[source]

    def reserved_sound_ids(self, vanilla: Path | None):
        """Cached `engine_sound.vanilla_index(vanilla)["reserved"]` per LintContext so
        multi-car lint never re-parses or re-loads vanilla sound banks on every car."""
        if vanilla is None:
            return None
        cache = getattr(self, "_reserved_sound", None)
        if cache is None:
            cache = {}
            self._reserved_sound = cache
        key = str(vanilla)
        if key not in cache:
            from dsfforza.convert import engine_sound

            cache[key] = engine_sound.vanilla_index(vanilla)["reserved"]
        return cache[key]

    def ssic_gpchs(self) -> tuple[set[bytes], set[bytes]]:
        """(GPCH GPCI UIDs defined in SSIC, UIDs listed in SSIC DRSP[4]/MDID), cached once."""
        cached = getattr(self, "_ssic_gpchs", None)
        if cached is not None:
            return cached
        ssic = find(self.entries, "SSIC", None)
        gpch_uids: set[bytes] = set()
        mdid_uids: set[bytes] = set()
        if ssic is not None:
            if ssic.children is None:
                ssic.children = read_chunk(self.stream, ssic.offset).entries
            mdxn = find(ssic.children, "MDXN", None)
            if mdxn is not None:
                if mdxn.children is None:
                    mdxn.children = read_chunk(self.stream, mdxn.offset).entries
                for drsp in mdxn.children:
                    if drsp.children is None:
                        drsp.children = read_chunk(self.stream, drsp.offset).entries
                    for e in drsp.children:
                        if e.tag == "GPCH":
                            if e.children is None:
                                e.children = read_chunk(self.stream, e.offset).entries
                            gpch_uids.add(leaf_bytes(self.stream, child(e, "GPCI")))
                if len(mdxn.children) > 4:
                    mdid = find(mdxn.children[4].children, "MDID", None)
                    if mdid is not None:
                        raw = leaf_bytes(self.stream, mdid)
                        mdid_uids = {raw[i : i + 8] for i in range(0, len(raw), 8)}
        self._ssic_gpchs = (gpch_uids, mdid_uids)
        return self._ssic_gpchs

    def close(self) -> None:
        if self._vanilla is not None:
            self._vanilla[0].close()
            if len(self._vanilla) > 4:
                self._vanilla[4].close()


def lint_vehicle(
    ctx: LintContext, spool_id: int | None, vehc: int | None, args, emit=print, facts: dict | None = None
) -> int:
    """The lint of one vehicle (args: source, vanilla, verbose, allow_shared, no_sound, as
    the lint command takes them); emit(line) per reported check. Returns the problem count.
    `facts` (a dict) gets what ties the result to other vehicles: foreign_uids' "refs_ext"
    and "defined", and "near", the spool IDs of the other banks sharing a sound ID."""
    problems = 0

    def report(ok: bool, message: str) -> None:
        nonlocal problems
        problems += not ok
        if not ok or args.verbose:
            emit(("ok    " if ok else "FAIL  ") + message)

    kinds = ctx.kinds_for(spool_id, vehc)
    try:
        _lint_vehicle_body(ctx, kinds, spool_id, vehc, args, report, facts)
    finally:
        ctx.release_kinds(kinds)
    return problems


def _lint_vehicle_body(
    ctx: LintContext,
    kinds: dict[int, Entry],
    spool_id: int | None,
    vehc: int | None,
    args,
    report,
    facts: dict | None,
) -> None:
    stream, root_entries = ctx.stream, ctx.entries
    full = kinds[0]
    h = parse(leaf_bytes(stream, child(child(full, "NONR"), "UPVH")))
    modls = {kind: leaf_bytes(stream, child(child(e, "NONR"), "MODL")) for kind, e in kinds.items()}
    parts = {kind: modl_part_uids(data) for kind, data in modls.items()}
    uids = {kind: drsp_uids(stream, e) for kind, e in kinds.items()}
    cross = (
        None
        if args.allow_shared
        else foreign_uids(
            stream,
            root_entries,
            kinds,
            ctx.owners,
            facts,
            pre_uids=uids,
            pre_parts=parts,
            pre_modls=modls,
            pre_h=h,
        )
    )
    # Converted glass must sit in its window's slot of the shared glass
    # texture, or the damage states draw cracks and holes across the window.
    from dsfforza.convert import glass

    glass_rows = glass.check(
        stream,
        kinds,
        host=ctx.host_kinds(args.source) if args.vanilla else None,
        window_cracks=False if getattr(args, "plain_glass", False) else None,
    )
    # Engine sound: bank round trip, VSVH events, Wwise IDs across the archive (src/dsfforza/convert/engine_sound.py).
    sound_rows = []
    if not args.no_sound:
        from dsfforza.convert import engine_sound

        spool = (
            spool_id
            if spool_id is not None
            else next(
                sid
                for sid, index, kind in parse_sslp(
                    leaf_bytes(stream, find(find(find(root_entries, "SSIC").children, "NONR").children, "SSLP"))
                )
                if index == vehc and kind == 0
            )
        )
        reserved = ctx.reserved_sound_ids(args.vanilla)
        sound_rows = engine_sound.lint(stream, root_entries, spool, reserved, cache=ctx.sound)
        if facts is not None:
            facts["near"] = ctx.sound.get("near", {}).get(spool, [])

    report(True, f"UPVH layout parses ({len(h.records)} records)")
    if cross is not None:
        report(
            not cross,
            "no UID shared with, or only defined by, another vehicle" + ("" if not cross else ": " + "; ".join(cross)),
        )
    report(h.model_uid == parts[0][0], f"AWHF model UID {h.model_uid.hex()} is MODL part 0")
    missing = [r.index for r in h.records if r.uid and r.uid not in parts[0]]
    report(not missing, f"every record UID is a MODL part of the full entry (missing: records {missing})")
    # +0x0C bit 0 and the hinge pop counts +0x16/+0x18 follow the tree's shape; an
    # inserted or moved record that left them stale crashed the game (research/damage.md).
    # Hosts 210 and 217 keep a vanilla exporter quirk on three headlight records.
    stray = [
        r.index
        for r, fields in zip(h.records, tree_fields([r.raw for r in h.records]), strict=True)
        if read_tree_fields(r.raw) != fields and r.role not in (50, 51)
    ]
    report(not stray, f"records' +0x0C bit 0, +0x16, +0x18 follow the tree (not: records {stray})")
    # Hosts with several chassis records (172: roles 257 and 256) draw a variant
    # part; an empty one made the body invisible (src/dsfforza/convert/chassis_variants.py).
    from dsfforza.convert import chassis_variants

    for kind, plist in chassis_variants.variant_parts(h.data, modls).items():
        empty = [p for p in plist if not _part_submodels(modls[kind], p)]
        if plist and _part_submodels(modls[kind], 0):
            report(not empty, f"kind {kind}: chassis variant parts {plist} have geometry (empty: {empty})")
    for kind, which in ((1, "interior"), (2, "exterior")):
        if kind not in parts:
            continue
        refs = {link[kind - 1] for link in h.lod_links() if link[kind - 1]}
        bad = sorted(u.hex() for u in refs - set(parts[kind]))
        report(not bad, f"lod_links resolve to {which} MODL parts ({len(refs)} UIDs, unresolved {bad})")
    for kind, items in uids.items():
        signed = sorted({u.hex() for _, _, _, u in items if u not in (bytes(8), NONE_UID) and u[7] & 0x80})
        report(not signed, f"kind {kind}: no DRSP UID has bit 63 set ({len(signed)} do, e.g. {signed[:2]})")
    defined = {kind: {u for tag, _, f, u in items if f == "uid"} for kind, items in uids.items()}
    for kind, items in uids.items():
        refs = {(f, u) for tag, _, f, u in items if f in ("vertex_buffer", "index_buffer")}
        bad = sorted(u.hex() for f, u in refs if u not in defined[kind])
        report(not bad, f"kind {kind}: every SBMC buffer UID is defined in the same DRSP (unresolved {bad[:3]})")
    if args.vanilla:
        needed, host_uids, shared = ctx.host(args.source)
        # Materials/textures the host uses that none of its entries define, and every
        # material/texture SSIC defines: the engine's shared vehicle materials
        # (research/vehicle-model.md).
        host_defined = {u for _, _, f, u in host_uids if f == "uid"}
        engine = {u for _, _, f, u in host_uids if f in ("material", "texture") and u not in host_defined} | shared
        if needed <= defined.get(0, set()):
            report(
                True,
                f"the {len(needed)} materials/textures the vanilla interior/exterior take from "
                f"the full entry are still defined there",
            )
        else:
            # Renewed UIDs (clone_vehicle --new-uids): check the car's own borrowing instead.
            # Most vanilla exteriors use _LOD1 materials their interior or full entry defines
            # (the Desanne's are local), so any of the car's three entries will do.
            own = set().union(*defined.values())
            for kind in (1, 2):
                refs = {u for _, _, f, u in uids.get(kind, []) if f in ("material", "texture")}
                bad = sorted(u.hex() for u in refs - own - engine)
                report(
                    not bad,
                    f"kind {kind}: every material/texture is defined by one of the car's entries "
                    f"or is a shared engine material ({len(refs)} referenced, unresolved {bad[:3]})",
                )
        refs = {u for _, _, f, u in uids.get(0, []) if f in ("material", "texture")}
        bad = sorted(u.hex() for u in refs - defined.get(0, set()) - engine)
        report(
            not bad,
            f"kind 0: every material/texture is local or a shared engine material the host "
            f"uses ({len(refs)} referenced, unresolved {bad[:3]})",
        )
    if 1 in kinds:
        # The engine turns a needle only through a gauge record for the gauge id its
        # vertices carry, read through a DashboardInstrument declaration.
        from dsfforza.convert import cockpit

        unturned, blind = cockpit.needle_check(stream, kinds[1], h)
        report(
            not unturned and not blind,
            f"every interior needle has a gauge record for its id (ids without one: {unturned}; "
            f"needle triangles in a buffer without gauge ids: {blind})",
        )
    for ok, message in (*glass_rows, *sound_rows):
        report(ok, message)
    _lint_lamp_optics(ctx, kinds, modls, report)


def _expected_optics_spec(kind: int, name: str) -> tuple[bytes, int, int, int, bool] | None:
    """Return expected (gpch_uid, rs_srcblend, rs_destblend, rs_cullmode, is_opaque) for a FORZA_* MACO."""
    from dsfforza.convert import lamp_shaders as ls

    lod1 = kind == 2
    if name.startswith(ls.MAT_PREFIX_MUL):
        return (ls.UID_LENS_MUL, ls.RS_BLEND_DESTCOLOR, ls.RS_BLEND_ZERO, ls.RS_CULL_CW, False)
    if name.startswith(ls.MAT_PREFIX_EMISSIVE_REFL):
        uid = ls.UID_EMISSIVE_REFL_LOD1 if lod1 else ls.UID_EMISSIVE_REFL_FULL
        return (uid, ls.RS_BLEND_ONE, ls.RS_BLEND_ONE, ls.RS_CULL_CW, False)
    if name.startswith(ls.MAT_PREFIX_FH4_BACKING):
        uid = ls.UID_FH4_BACKING_LOD1 if lod1 else ls.UID_FH4_BACKING_FULL
        return (uid, -1, -1, ls.RS_CULL_CW, True)
    if name.startswith(ls.MAT_PREFIX_REFL):
        uid = ls.UID_LENS_REFL_LOD1 if lod1 else ls.UID_LENS_REFL_FULL
        return (uid, ls.RS_BLEND_ONE, ls.RS_BLEND_ONE, ls.RS_CULL_CW, False)
    if name.startswith(ls.MAT_PREFIX_COVER):
        uid = ls.UID_LAMP_COVER_LOD1 if lod1 else ls.UID_LAMP_COVER_FULL
        return (uid, ls.RS_BLEND_ONE, ls.RS_BLEND_INVSRCALPHA, ls.RS_CULL_CW, False)
    if name.startswith(ls.MAT_PREFIX_BACKING):
        uid = ls.UID_LAMP_BACKING_LOD1 if lod1 else ls.UID_LAMP_BACKING_FULL
        return (uid, -1, -1, ls.RS_CULL_CW, True)
    if name.startswith(ls.MAT_PREFIX_LAMP_GLASS):
        uid = ls.UID_LAMP_GLASS_LOD1 if lod1 else ls.UID_LAMP_GLASS_FULL
        return (uid, ls.RS_BLEND_ONE, ls.RS_BLEND_INVSRCALPHA, ls.RS_CULL_CW, False)
    return None


def _leaf_view_fallback(stream, entry: Entry):
    raw = leaf_bytes(stream, entry)
    return raw, 0, len(raw)


def _decal_marc_params(marc, view) -> tuple[dict[str, bytes], dict[str, int], int]:
    unpack_u32 = struct.Struct("<I").unpack_from
    params: dict[str, bytes] = {}
    types: dict[str, int] = {}
    count = 0
    for e in marc.children:
        if e.tag == "MARP":
            count += 1
            pbuf, poff, plen = view(e)
            pname = bytes(pbuf[poff : poff + 32]).split(b"\0", 1)[0].decode("latin-1", "replace")
            params[pname] = bytes(pbuf[poff + 32 : poff + 48])
            types[pname] = unpack_u32(pbuf, poff + 48)[0] if plen >= 52 else -1
    return params, types, count


def _decal_rs_bad(params: dict[str, bytes], *, blended_grille: bool, is_colour: bool, want_grille_rs: dict) -> bool:
    if blended_grille and is_colour:
        unpack_2u32 = struct.Struct("<II").unpack_from
        got_rs = {k: unpack_2u32(v)[1] for k, v in params.items() if k.startswith("rs_") or k == "SortMode"}
        return got_rs != want_grille_rs
    return any(k.startswith("rs_") for k in params)


def _decal_tex_types_bad(types: dict[str, int], tex_names: tuple[str, ...], *, is_trim_colour: bool) -> bool:
    # MARP type 9 = texture UID (lamp_shaders.marp_tex, Driver.exe 0xBBA48E-4C6).
    if any(types.get(t) != 9 for t in tex_names):
        return True
    return is_trim_colour and types.get("g_texWeaveMap") != 9


def _check_decal_maco(stream, kind, name, maco, gpch_uids, mdid_uids, get_view=None):
    from dsfforza.convert import decal_shaders as fx
    from dsfforza.convert import decals, trims
    from dsfforza.convert import lamp_shaders as ls

    tech = name.removeprefix(decals.PREFIX).split(".")[0]
    blended_grille = tech in trims.CLIPPED
    clipped = tech in decals.CUTOUT | decals.WHEEL | trims.CLIPPED
    if tech in trims.TECHNIQUES:
        prog_name = fx.TRIM_EXTERIOR if kind == 2 else fx.TRIM_FULL
        colour = fx.TRIM_UIDS[prog_name]
        required = {
            "g_v4TrimMode",
            "g_v4TrimTint",
            "g_v4TrimGloss",
            "g_v4TrimThread",
            "g_fTrimReflection",
            "g_texWeaveMap",
        }
    else:
        prog_name = fx.EXTERIOR if kind == 2 else fx.FULL
        colour = fx.UIDS[prog_name]
        required = {"g_v4DecalMode", "g_v4DecalTint", "g_v4DecalGloss"}
    multi_colour = fx.MULTI_BASE_UIDS[fx.MULTI_BASE_NAMES[prog_name]]
    multi_depth = fx.MULTI_BASE_UIDS[fx.MULTI_BASE_NAMES[fx.DEPTH]]
    expected = dict.fromkeys(ls.COLOUR_PASSES, (colour, multi_colour))
    if clipped:
        expected.update(dict.fromkeys((fx.CLEAN_DEPTH, fx.DAMAGED_DEPTH), (fx.UIDS[fx.DEPTH], multi_depth)))
    want_grille_rs = {
        "rs_alphablendenable": 1,
        "rs_srcblend": ls.RS_BLEND_SRCALPHA,
        "rs_destblend": ls.RS_BLEND_INVSRCALPHA,
        "rs_blendfunction": ls.RS_BLENDOP_ADD,
        "rs_srcblendalpha": ls.RS_BLEND_ZERO,
        "rs_destblendalpha": ls.RS_BLEND_ONE,
        "rs_blendfunctionalpha": ls.RS_BLENDOP_ADD,
        "rs_cullmode": ls.RS_CULL_CW,
        "rs_zwriteenable": 0,
        "SortMode": 1,
    }
    missing, bad = [], []
    textures, base_sets, normals, multi_modes = set(), set(), set(), set()
    unpack_u32 = struct.Struct("<I").unpack_from
    view = get_view or (lambda e: _leaf_view_fallback(stream, e))
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        hbuf, hoff, hlen = view(child(marc, "MARH"))
        pass_id = unpack_u32(hbuf, hoff)[0]
        if pass_id not in expected:
            continue
        uid = bytes(hbuf[hoff + 16 : hoff + 24])
        if uid not in gpch_uids or uid not in mdid_uids:
            missing.append(f"{name} -> {uid.hex()}")
        params, types, marp_count = _decal_marc_params(marc, view)
        declared_count = unpack_u32(hbuf, hoff + 0x20)[0] if hlen >= 0x24 else -1
        single_uid, multi_uid = expected.pop(pass_id)
        is_multi = uid == multi_uid
        multi_modes.add(is_multi)
        textures.add(params.get("g_texDiffuseMap"))
        if is_multi:
            base_sets.add(tuple(params.get(t) for t in fx.BASE_TEXTURES))
        is_colour = uid in (colour, multi_colour)
        if is_colour and tech in trims.CARBON:
            normals.add(params.get("g_texWeaveMap"))
        damage = pass_id in ls.DAMAGED_COLOUR_PASSES or pass_id == fx.DAMAGED_DEPTH
        want_clip = 0.0 if (blended_grille and is_colour) else (0.5 if clipped else -1.0)
        rs_bad = _decal_rs_bad(
            params, blended_grille=blended_grille, is_colour=is_colour, want_grille_rs=want_grille_rs
        )
        tex_bad = _decal_tex_types_bad(
            types,
            fx.BASE_TEXTURES if is_multi else ("g_texDiffuseMap",),
            is_trim_colour=is_colour and tech in trims.TECHNIQUES,
        )
        if (
            uid not in (single_uid, multi_uid)
            or declared_count != marp_count
            or params.get("g_fAlphaClip", b"")[:4] != struct.pack("<f", want_clip)
            or params.get("g_fDamageEnabled", b"")[:4] != struct.pack("<f", float(damage))
            or (is_colour and not required <= params.keys())
            or (is_multi and not set(fx.BASE_TEXTURES) <= params.keys())
            or tex_bad
            or rs_bad
        ):
            bad.append(f"kind {kind} {name} pass {pass_id:#x}: decal program, parameters or states")
    if tech in trims.CARBON and (len(normals) != 1 or None in normals or normals & textures):
        bad.append(f"kind {kind} {name}: missing or inconsistent carbon normal map")
    if expected or None in textures or len(textures) != 1 or len(multi_modes) != 1:
        bad.append(f"kind {kind} {name}: missing passes or inconsistent textures")
    elif True in multi_modes and (len(base_sets) != 1 or any(None in s for s in base_sets)):
        bad.append(f"kind {kind} {name}: inconsistent multi-base texture bindings")
    return missing, bad


def _check_optics_maco(
    stream, kind: int, name: str, maco: Entry, gpch_uids: set[bytes], mdid_uids: set[bytes], get_view=None
) -> tuple[list[str], list[str]]:
    from dsfforza.convert import lamp_shaders

    expected = _expected_optics_spec(kind, name)
    missing: list[str] = []
    bad_marps: list[str] = []
    unpack_10u32 = struct.Struct("<10I").unpack_from
    unpack_u32 = struct.Struct("<I").unpack_from
    unpack_f32 = struct.Struct("<f").unpack_from
    view = get_view or (lambda e: _leaf_view_fallback(stream, e))
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        hbuf, hoff, _ = view(child(marc, "MARH"))
        mh = unpack_10u32(hbuf, hoff)
        if mh[0] not in lamp_shaders.COLOUR_PASSES:
            continue
        gp_uid = bytes(hbuf[hoff + 16 : hoff + 24])
        if gp_uid not in gpch_uids or gp_uid not in mdid_uids:
            missing.append(f"kind {kind} {name} -> {gp_uid.hex()}")
        if expected is not None and gp_uid != expected[0]:
            bad_marps.append(f"kind {kind} {name} pass {mh[0]:#x}: GPCH {gp_uid.hex()} != {expected[0].hex()}")
        rs: dict[str, int] = {}
        tex_uids: dict[str, bytes] = {}
        floats: dict[str, float] = {}
        for marp in marc.children:
            if marp.tag != "MARP":
                continue
            pbuf, poff, _ = view(marp)
            ptype = unpack_u32(pbuf, poff + 48)[0]
            if ptype == 1:
                pname = bytes(pbuf[poff : poff + 32]).split(b"\0", 1)[0].decode("latin-1", "replace")
                floats[pname] = unpack_f32(pbuf, poff + 32)[0]
            elif ptype in (10, 11):
                pname = bytes(pbuf[poff : poff + 32]).split(b"\0", 1)[0].decode("latin-1", "replace")
                rs[pname] = unpack_u32(pbuf, poff + 36)[0]
            elif ptype == 9:
                pname = bytes(pbuf[poff : poff + 32]).split(b"\0", 1)[0].decode("latin-1", "replace")
                tex_uids[pname] = bytes(pbuf[poff + 32 : poff + 40])
        want_src, want_dst, want_cull, is_opaque = expected[1:] if expected is not None else (-1, -1, -1, False)
        want_dmg = 1.0 if mh[0] in lamp_shaders.DAMAGED_COLOUR_PASSES else 0.0
        if is_opaque:
            bad = (
                rs.get("rs_alphablendenable") != 0
                or rs.get("rs_zwriteenable") != 1
                or rs.get("SortMode") != 0
                or rs.get("rs_cullmode") != want_cull
                or tex_uids.get("g_texDecalNormalMap") != lamp_shaders.SHARED_DECAL_NORMAL_UID
                or floats.get("g_fDamageEnabled") != want_dmg
            )
        else:
            bad = (
                rs.get("rs_alphablendenable") != 1
                or rs.get("rs_zwriteenable") != 0
                or rs.get("rs_blendfunction") != lamp_shaders.RS_BLENDOP_ADD
                or rs.get("SortMode") != 1
                or rs.get("rs_srcblend") != want_src
                or rs.get("rs_destblend") != want_dst
                or rs.get("rs_cullmode") != want_cull
                or tex_uids.get("g_texDecalNormalMap") != lamp_shaders.SHARED_DECAL_NORMAL_UID
                or floats.get("g_fDamageEnabled") != want_dmg
            )
        if bad:
            bad_marps.append(
                f"kind {kind} {name} pass {mh[0]:#x}: rs={rs} decal={tex_uids.get('g_texDecalNormalMap')} "
                f"dmg={floats.get('g_fDamageEnabled')}!={want_dmg}"
            )
    return missing, bad_marps


def _check_wheel_maco(
    stream, kind: int, name: str, role: str, maco: Entry, gpch_uids: set[bytes], mdid_uids: set[bytes], get_view=None
) -> tuple[list[str], list[str]]:
    from dsfforza.convert import lamp_shaders as ls
    from dsfforza.convert import wheel_shaders as ws

    lod1 = kind == 2
    if role == "wheel_rim":
        want_gpch = ws.UIDS[ws.RIM_EXTERIOR if lod1 else ws.RIM_FULL]
        want_zwrite = 1
    else:
        want_gpch = ws.UIDS[ws.BLUR_EXTERIOR if lod1 else ws.BLUR_FULL]
        want_zwrite = 0
    missing: list[str] = []
    bad_marps: list[str] = []
    unpack_10u32 = struct.Struct("<10I").unpack_from
    unpack_u32 = struct.Struct("<I").unpack_from
    view = get_view or (lambda e: _leaf_view_fallback(stream, e))
    colour_passes_seen = 0
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        hbuf, hoff, _ = view(child(marc, "MARH"))
        mh = unpack_10u32(hbuf, hoff)
        if mh[0] not in ls.COLOUR_PASSES:
            continue
        colour_passes_seen += 1
        gp_uid = bytes(hbuf[hoff + 16 : hoff + 24])
        if gp_uid not in gpch_uids or gp_uid not in mdid_uids:
            missing.append(f"kind {kind} {name} -> {gp_uid.hex()}")
        if gp_uid != want_gpch:
            bad_marps.append(f"kind {kind} {name} pass {mh[0]:#x}: GPCH {gp_uid.hex()} != {want_gpch.hex()}")
        rs: dict[str, int] = {}
        tex_uids: dict[str, bytes] = {}
        for marp in marc.children:
            if marp.tag != "MARP":
                continue
            pbuf, poff, _ = view(marp)
            ptype = unpack_u32(pbuf, poff + 48)[0]
            if ptype in (10, 11):
                pname = bytes(pbuf[poff : poff + 32]).split(b"\0", 1)[0].decode("latin-1", "replace")
                rs[pname] = unpack_u32(pbuf, poff + 36)[0]
            elif ptype == 9:
                pname = bytes(pbuf[poff : poff + 32]).split(b"\0", 1)[0].decode("latin-1", "replace")
                tex_uids[pname] = bytes(pbuf[poff + 32 : poff + 40])
        bad = (
            rs.get("rs_alphablendenable") != 1
            or rs.get("rs_srcblend") != ls.RS_BLEND_SRCALPHA
            or rs.get("rs_destblend") != ls.RS_BLEND_INVSRCALPHA
            or rs.get("rs_blendfunction") != ls.RS_BLENDOP_ADD
            or rs.get("rs_cullmode") != ls.RS_CULL_CW
            or rs.get("SortMode") != 1
            or (want_zwrite == 0 and rs.get("rs_zwriteenable") != 0)
            or (want_zwrite == 1 and rs.get("rs_zwriteenable", 1) != 1)
            or "g_texDiffuseMap" not in tex_uids
        )
        if bad:
            bad_marps.append(f"kind {kind} {name} pass {mh[0]:#x}: rs={rs} tex={list(tex_uids)}")
    if not colour_passes_seen:
        bad_marps.append(f"kind {kind} {name}: no colour passes")
    return missing, bad_marps


def _valid_transparent_role_order(roles: list[str]) -> bool:
    """Valid transparent pass order: optional alpha-blended grilles (`grille_alpha`) and sharp
    wheel rims (`wheel_rim`), optional inner lamp_glass/covers before `mul`, all `mul` before all
    `refl`, optional outer lamp_glass/covers and wheel blur discs (`wheel_blur`) after `refl`,
    and `glass` strictly last."""
    # Phase state machine: 0=grille_alpha/wheel_rim/inner lamp_glass/cover, 1=mul, 2=refl,
    # 3=outer lamp_glass/cover/wheel_blur, 4=glass.
    phase = 0
    for role in roles:
        if role in ("grille_alpha", "wheel_rim"):
            if phase > 0:
                return False
        elif role in ("cover", "lamp_glass"):
            if phase == 1 or phase > 3:
                return False
            if phase == 2:
                phase = 3
        elif role == "wheel_blur":
            if phase > 3:
                return False
            phase = 3
        elif role == "mul":
            if phase > 1:
                return False
            phase = 1
        elif role == "refl":
            if phase > 2:
                return False
            phase = 2
        else:  # glass
            phase = 4
    return True


def _shared_transparent_role(mat_uid: bytes) -> str:
    from dsfforza.convert.dsf_common import SPOKE_DISC, SPOKE_DISC_LOD1, WHEEL_BLUR_UIDS

    if mat_uid in WHEEL_BLUR_UIDS:
        return "wheel_rim"
    if mat_uid in (SPOKE_DISC, SPOKE_DISC_LOD1):
        return "wheel_blur"
    return "glass"


def _slice_triangles(
    slices: list[tuple], ix_data: dict[bytes, tuple[object, int, int]]
) -> Counter[tuple[bytes, int, int, int]] | None:
    """Decode `(vb_uid, v0, v1, v2)` triangle multiset covered by `slices`, or None if missing/invalid."""
    tris: Counter[tuple[bytes, int, int, int]] = Counter()
    for vb_uid, ib_uid, first, count, base_v in slices:
        if count % 3 != 0:
            return None
        ix = ix_data.get(ib_uid)
        if ix is None:
            return None
        ibuf, ioff, ilen = ix
        byte_start = first * 2
        if byte_start + count * 2 > ilen:
            return None
        vals = struct.unpack_from(f"<{count}H", ibuf, ioff + byte_start)
        for j in range(0, count, 3):
            tris[(vb_uid, base_v + vals[j], base_v + vals[j + 1], base_v + vals[j + 2])] += 1
    return tris


def _mul_refl_match(
    mul_slices: list[tuple],
    refl_slices: list[tuple],
    ix_data: dict[bytes, tuple[object, int, int]] | None,
) -> bool:
    """True when `mul_slices` and `refl_slices` cover the exact same triangle multiset without duplicate slices."""
    if len(mul_slices) != len(set(mul_slices)) or len(refl_slices) != len(set(refl_slices)):
        return False
    if sorted(mul_slices) == sorted(refl_slices):
        return True
    if not ix_data or sum(s[3] for s in mul_slices) != sum(s[3] for s in refl_slices):
        return False
    mul_tris = _slice_triangles(mul_slices, ix_data)
    return mul_tris is not None and mul_tris == _slice_triangles(refl_slices, ix_data)


def _check_optics_lod(
    kind: int,
    p: int,
    mask: int,
    n_subs: int,
    uid_off: int,
    flags: list[int],
    modl: bytes,
    uid_role: dict[bytes, str],
    sub_by_uid: dict[bytes, tuple[bytes, tuple]],
    ix_data: dict[bytes, tuple[object, int, int]] | None = None,
) -> list[str]:
    bad: list[str] = []
    roles: list[str] = []
    mul_slices: list[tuple] = []
    refl_slices: list[tuple] = []
    for i in range(n_subs):
        info = sub_by_uid.get(modl[uid_off + i * 8 : uid_off + (i + 1) * 8])
        if info is None:
            continue
        mat_uid, sl = info
        optics_role = uid_role.get(mat_uid)
        if optics_role in ("backing", "decal"):
            if flags[i] != 5:
                bad.append(
                    f"kind {kind} part {p} mask {mask} sub {i}: optics {optics_role} has extra={flags[i]} (want 5)"
                )
            continue
        if optics_role is not None and flags[i] != 7:
            bad.append(f"kind {kind} part {p} mask {mask} sub {i}: optics {optics_role} has extra={flags[i]} (want 7)")
        if flags[i] != 7:
            continue
        role = optics_role or _shared_transparent_role(mat_uid)
        roles.append(role)
        if role == "mul":
            mul_slices.append(sl)
        elif role == "refl":
            refl_slices.append(sl)
    if not _valid_transparent_role_order(roles):
        bad.append(f"kind {kind} part {p} mask {mask}: transparent pass roles {roles} out of order")
    if not _mul_refl_match(mul_slices, refl_slices, ix_data):
        bad.append(
            f"kind {kind} part {p} mask {mask}: mul/refl triangle coverage mismatch "
            f"({len(mul_slices)} mul [{sum(s[3] for s in mul_slices) // 3} tris] vs "
            f"{len(refl_slices)} refl [{sum(s[3] for s in refl_slices) // 3} tris])"
        )
    return bad


def _check_optics_modl(
    kind: int,
    modl: bytes,
    uid_role: dict[bytes, str] | None = None,
    sub_by_uid: dict[bytes, tuple[bytes, tuple]] | None = None,
    ix_data: dict[bytes, tuple[object, int, int]] | None = None,
) -> list[str]:
    """Validate MODL transparent submodel ordering (0..T-1, T < 16), strict pass ordering
    (inner cover/lamp_glass <= mul <= refl <= outer lamp_glass/cover <= glass), and matching mul/refl coverage."""
    bad: list[str] = []
    part_count = struct.unpack_from("<I", modl)[0]
    for p in range(part_count):
        lod_count, lod_offset = struct.unpack_from("<II", modl, 0x10 + p * 0x60 + 0x48)
        for k in range(lod_count):
            mask, n_subs, uid_off, extra_off = struct.unpack_from("<4I", modl, lod_offset + k * 16)
            flags = [struct.unpack_from("<I", modl, extra_off + i * 4)[0] for i in range(n_subs)]
            trans = [i for i, fl in enumerate(flags) if fl == 7]
            if len(trans) >= 16:
                bad.append(f"kind {kind} part {p} mask {mask}: {len(trans)} transparent (>= 16)")
            elif trans and trans != list(range(len(trans))):
                bad.append(f"kind {kind} part {p} mask {mask}: transparent indices {trans} not 0..T-1")
            if uid_role and sub_by_uid:
                bad.extend(
                    _check_optics_lod(kind, p, mask, n_subs, uid_off, flags, modl, uid_role, sub_by_uid, ix_data)
                )
    return bad


def _optics_role(name: str, ls) -> str | None:
    if name.startswith("FORZA_WheelRim_"):
        return "wheel_rim"
    if name.startswith("FORZA_WheelBlur"):
        return "wheel_blur"
    if name.startswith("FORZA_Decal_"):
        from dsfforza.convert import trims

        tech = name.removeprefix("FORZA_Decal_").split(".")[0]
        return "grille_alpha" if tech in trims.CLIPPED else "decal"
    if name.startswith(ls.MAT_PREFIX_MUL):
        return "mul"
    if name.startswith((ls.MAT_PREFIX_REFL, ls.MAT_PREFIX_EMISSIVE_REFL)):
        return "refl"
    if name.startswith(ls.MAT_PREFIX_COVER):
        return "cover"
    if name.startswith((ls.MAT_PREFIX_BACKING, ls.MAT_PREFIX_FH4_BACKING)):
        return "backing"
    if name.startswith(ls.MAT_PREFIX_LAMP_GLASS):
        return "lamp_glass"
    return None


def _check_optics_strides(kind: int, uid_role: dict[bytes, str], sub_by_uid: dict, vb_stride: dict[bytes, int]):
    bad = []
    for suid, (mat_uid, sl) in sub_by_uid.items():
        if mat_uid not in uid_role or sl[0] not in vb_stride:
            continue
        role = uid_role[mat_uid]
        want = 20 if role in ("wheel_rim", "wheel_blur") else 32
        if vb_stride[sl[0]] != want:
            bad.append(f"kind {kind} sub {suid.hex()} optics {role}: stride {vb_stride[sl[0]]} != {want}")
    return bad


def _check_custom_maco(stream, kind: int, name: str, role: str, entry: Entry, gpch_uids, mdid_uids, get_view):
    if role in ("wheel_rim", "wheel_blur"):
        return _check_wheel_maco(stream, kind, name, role, entry, gpch_uids, mdid_uids, get_view)
    check = _check_decal_maco if role in ("decal", "grille_alpha") else _check_optics_maco
    return check(stream, kind, name, entry, gpch_uids, mdid_uids, get_view)


def _scan_optics_drsp(stream, kind: int, drsp: Entry, gpch_uids, mdid_uids, get_view, ls):
    """Collect custom FORZA_* MACO roles, SBMC slices, VB strides, and IXDT views from one DRSP."""
    unpack_u32 = struct.Struct("<I").unpack_from
    unpack_2u32 = struct.Struct("<II").unpack_from
    uid_role: dict[bytes, str] = {}
    sub_by_uid: dict[bytes, tuple[bytes, tuple]] = {}
    vb_stride: dict[bytes, int] = {}
    ix_data: dict[bytes, tuple[object, int, int]] = {}
    missing_gpch: list[str] = []
    bad_marps: list[str] = []
    custom_count = 0
    for entry in drsp.children:
        if entry.tag == "VXCK":
            vbuf, voff, _ = get_view(child(entry, "VXHD"))
            vb_stride[bytes(vbuf[voff : voff + 8])] = unpack_u32(vbuf, voff + 12)[0]
        elif entry.tag == "IXCK":
            ibuf, ioff, _ = get_view(child(entry, "IXHD"))
            ix_data[bytes(ibuf[ioff : ioff + 8])] = get_view(child(entry, "IXDT"))
        elif entry.tag == "SBMC":
            dbuf, doff, _ = get_view(child(entry, "SBBH"))
            (base_v,) = unpack_u32(dbuf, doff + 0x20)
            first, count = unpack_2u32(dbuf, doff + 0x38)
            sub_by_uid[bytes(dbuf[doff : doff + 8])] = (
                bytes(dbuf[doff + 8 : doff + 16]),
                (bytes(dbuf[doff + 16 : doff + 24]), bytes(dbuf[doff + 0x30 : doff + 0x38]), first, count, base_v),
            )
        elif entry.tag == "MACO":
            mbuf, moff, mlen = get_view(child(entry, "MATX"))
            matx = bytes(mbuf[moff : moff + mlen]).split(b"\0", 1)[0].decode("latin-1", "replace")
            name = matx.rsplit("\\", 1)[-1]
            role = _optics_role(name, ls)
            if role is None:
                continue
            custom_count += 1
            hbuf, hoff, _ = get_view(child(entry, "MAHE"))
            uid_role[bytes(hbuf[hoff : hoff + 8])] = role
            miss, bad = _check_custom_maco(stream, kind, name, role, entry, gpch_uids, mdid_uids, get_view)
            missing_gpch.extend(miss)
            bad_marps.extend(bad)
    return custom_count, uid_role, sub_by_uid, vb_stride, ix_data, missing_gpch, bad_marps


def _lint_lamp_optics(ctx: LintContext, kinds: dict[int, Entry], modls: dict[int, bytes], report) -> None:
    """Validate custom FORZA_* lamp-optics MACOs (GPCH bindings, shader-specific MARP states)
    and MODL transparent submodel ordering (0..T-1, T < 16, pass order, matching mul/refl coverage)."""
    from dsfforza.convert import lamp_shaders as ls

    stream = ctx.stream
    gpch_uids, mdid_uids = ctx.ssic_gpchs()
    missing_gpch: list[str] = []
    bad_marps: list[str] = []
    bad_modl: list[str] = []
    custom_count = 0

    view_fn = getattr(stream, "view_part", None)
    for kind in (0, 2):
        vehc = kinds.get(kind)
        if vehc is None:
            continue
        drsp = child(child(vehc, "MDXN"), "DRSP")
        viewed = view_fn(vehc.offset) if view_fn is not None else None
        mv = viewed[0] if viewed is not None else None
        bias = viewed[1] if viewed is not None else 0

        def _get_view(entry: Entry, _mv=mv, _bias=bias):
            if entry.payload is not None:
                return entry.payload, 0, len(entry.payload)
            if _mv is not None:
                rel = entry.offset - _bias
                if rel >= 0 and rel + entry.size <= len(_mv):
                    return _mv, rel, entry.size
            raw = leaf_bytes(stream, entry)
            return raw, 0, len(raw)

        cnt, uid_role, sub_by_uid, vb_stride, ix_data, miss, bad = _scan_optics_drsp(
            stream, kind, drsp, gpch_uids, mdid_uids, _get_view, ls
        )
        custom_count += cnt
        missing_gpch.extend(miss)
        bad_marps.extend(bad)
        if uid_role:
            bad_modl.extend(_check_optics_strides(kind, uid_role, sub_by_uid, vb_stride))
            if kind in modls:
                bad_modl.extend(_check_optics_modl(kind, modls[kind], uid_role, sub_by_uid, ix_data))

    if custom_count:
        report(
            not missing_gpch,
            f"lamp optics: all {custom_count} custom FORZA_* MACOs resolve in SSIC GPCH & MDID "
            f"(missing: {missing_gpch[:3]})",
        )
        report(
            not bad_marps,
            f"lamp optics: all custom FORZA_* MARP render states & GPCH bindings are valid (bad: {bad_marps[:3]})",
        )
        report(
            not bad_modl,
            f"lamp optics: all MODL transparent submodels sit at 0..T-1 (T < 16) in strict pass order "
            f"with twin mul/refl slices (bad: {bad_modl[:3]})",
        )


def cmd_lint(args: argparse.Namespace) -> None:
    """Checks a converted vehicle against the rules in research/upvh.md."""
    with args.archive.open("rb") as stream:
        ctx = LintContext(stream, read_chunk(stream, 0).entries, args.vanilla)
        try:
            problems = lint_vehicle(ctx, args.id, args.vehc, args)
        finally:
            ctx.close()
    print(f"{problems} problem(s)")
    if problems:
        sys.exit(1)


_LINT_WORKER: dict = {}


def _lint_one_car(
    ctx: LintContext,
    car: str,
    base_args: dict,
    plain_glass: set[int],
    defined_ids: set[int],
) -> tuple[bool, dict]:
    import traceback

    spool_id_s, _, source = car.partition(":")
    spool_id = int(spool_id_s)
    one = argparse.Namespace(
        **{
            **base_args,
            "source": int(source) if source else 266,
            "plain_glass": spool_id in plain_glass,
        }
    )
    lines: list[str] = []
    facts = None
    if base_args.get("facts"):
        facts = {"defined": None} if spool_id in defined_ids else {}
    try:
        problems = lint_vehicle(ctx, spool_id, None, one, emit=lines.append, facts=facts)
        lines.append(f"{problems} problem(s)")
    except Exception:  # noqa: BLE001 - this car's lint crashed (traceback shown); the others still run
        problems = 1
        lines.append(traceback.format_exc().rstrip())
    row: dict = {"id": spool_id, "ok": not problems, "text": "\n".join(lines)}
    if facts is not None:
        row["facts"] = facts
    return bool(problems), row


def _open_lint_source(archive: Path | None, plan: Path | None):
    if plan is not None:
        from dsfforza.build import port_batch

        return port_batch.merged_view_shallow(*port_batch.read_plan(plan))
    from dsfforza.formats.vehicles import open_shallow

    assert archive is not None
    stream = archive.open("rb")
    try:
        entries, ssic, _ = open_shallow(stream)
        for i, e in enumerate(entries):
            if e.tag == "SSIC":
                entries[i] = ssic
                break
    except BaseException:
        stream.close()
        raise
    return stream, entries, None


def _close_lint_worker() -> None:
    ctx = _LINT_WORKER.pop("ctx", None)
    if ctx is not None:
        ctx.close()
    stream = _LINT_WORKER.pop("stream", None)
    if stream is not None:
        stream.close()


def _init_lint_worker(
    archive: Path | None,
    plan: Path | None,
    vanilla: Path | None,
    owners_by_idx: dict[bytes, list[tuple[int, str]]] | None,
    sound_cache: dict | None,
    ssic_gpchs: tuple[set[bytes], set[bytes]],
    base_args: dict,
    plain_glass: set[int],
    defined_ids: set[int],
) -> None:
    import atexit

    from dsfforza.build import gentle

    gentle.set_idle()
    gentle.apply()
    stream, entries, patches = _open_lint_source(archive, plan)
    ctx = LintContext(stream, entries, vanilla, patches=patches)
    if owners_by_idx is not None:
        ctx._owners = {u: [(id(entries[idx]), name) for idx, name in items] for u, items in owners_by_idx.items()}
    if sound_cache is not None:
        ctx.sound = dict(sound_cache)
    ctx._ssic_gpchs = ssic_gpchs
    _LINT_WORKER.update(
        stream=stream,
        ctx=ctx,
        base_args=base_args,
        plain_glass=plain_glass,
        defined_ids=defined_ids,
    )
    atexit.register(_close_lint_worker)


def _run_lint_worker_car(car: str) -> tuple[bool, dict]:
    return _lint_one_car(
        _LINT_WORKER["ctx"],
        car,
        _LINT_WORKER["base_args"],
        _LINT_WORKER["plain_glass"],
        _LINT_WORKER["defined_ids"],
    )


def _load_lint_many_spec(args: argparse.Namespace) -> tuple[list[str], set[int], set[int]]:
    import json

    cars = list(args.car or [])
    plain_glass = set(args.plain_glass or [])
    defined_ids = set(args.defined or [])
    cars_file = getattr(args, "cars_file", None)
    if cars_file is not None:
        spec = json.loads(Path(cars_file).read_text(encoding="utf-8"))
        cars.extend(spec.get("cars") or [])
        plain_glass.update(spec.get("plain_glass") or [])
        defined_ids.update(spec.get("defined") or [])
    return cars, plain_glass, defined_ids


def cmd_lint_many(args: argparse.Namespace) -> None:
    """lint for several vehicles of one archive (--car ID:SOURCE ...), walking the
    archive once: one JSON line per car, {"id", "ok", "text"}, where text is what
    `lint --id ID --source SOURCE` prints. Exit code 1 if any car has problems. With
    --plan, the archive is port_batch's merge of the plan's cars in memory. With
    --jobs N > 1, builds cross-vehicle UID and sound tables once and lints cars in
    parallel worker processes, preserving exact output order."""
    import contextlib
    import json
    from concurrent.futures import ProcessPoolExecutor

    cars, plain_glass, defined_ids = _load_lint_many_spec(args)
    if not cars:
        return
    base_args = {k: v for k, v in vars(args).items() if k not in ("car", "plain_glass", "defined", "cars_file", "jobs")}
    jobs = max(1, int(getattr(args, "jobs", 1) or 1))
    use_pool = jobs > 1 and len(cars) > 1 and sys.platform != "emscripten"

    failed = 0
    stream, entries, patches = _open_lint_source(args.archive, args.plan)
    if use_pool:
        with contextlib.closing(stream):
            ctx = LintContext(stream, entries, args.vanilla, patches=patches)
            try:
                if args.allow_shared:
                    owners_by_idx = None
                else:
                    id_to_idx = {id(e): i for i, e in enumerate(entries)}
                    owners_by_idx = {
                        u: [(id_to_idx[eid], name) for eid, name in items] for u, items in ctx.owners.items()
                    }
                if args.no_sound:
                    sound_cache = None
                else:
                    from dsfforza.convert import engine_sound

                    sound_cache = engine_sound._sound_records(stream, entries)
                ssic_gpchs = ctx.ssic_gpchs()
            finally:
                ctx.close()
        n_workers = min(jobs, len(cars))
        chunksize = max(1, len(cars) // (n_workers * 4))
        with ProcessPoolExecutor(
            max_workers=n_workers,
            initializer=_init_lint_worker,
            initargs=(
                args.archive,
                args.plan,
                args.vanilla,
                owners_by_idx,
                sound_cache,
                ssic_gpchs,
                base_args,
                plain_glass,
                defined_ids,
            ),
        ) as pool:
            for is_failed, row in pool.map(_run_lint_worker_car, cars, chunksize=chunksize):
                failed += is_failed
                print(json.dumps(row), flush=True)
    else:
        with contextlib.closing(stream):
            ctx = LintContext(stream, entries, args.vanilla, patches=patches)
            try:
                for car in cars:
                    is_failed, row = _lint_one_car(ctx, car, base_args, plain_glass, defined_ids)
                    failed += is_failed
                    print(json.dumps(row), flush=True)
            finally:
                ctx.close()
    if failed:
        sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("summary", "print the header, tables and records"),
        ("lint", "check a (converted) vehicle's UPVH and UID rules"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("archive", type=Path)
        p.add_argument("vehc", type=int, nargs="?", help="VEHC index of the full entry")
        p.add_argument("--id", type=int, help="spool ID instead of a VEHC index")
        if name == "summary":
            p.add_argument("--tables", action="store_true", help="also print hinges, wheels and LOD links")
        else:
            p.add_argument("--verbose", "-v", action="store_true", help="print passing checks too")
            p.add_argument(
                "--vanilla",
                type=Path,
                help="vanilla archive, to check what the interior and exterior borrow from the full entry",
            )
            p.add_argument("--source", type=int, default=266, help="host's vanilla spool ID (default 266)")
            p.add_argument(
                "--no-sound",
                action="store_true",
                help="skip the engine sound checks (Wwise bank round trip, VSVH events, IDs)",
            )
            p.add_argument(
                "--allow-shared",
                action="store_true",
                help="skip the cross-vehicle UID check (clones made without --new-uids "
                "share the host's UIDs on purpose)",
            )
            p.add_argument(
                "--plain-glass",
                action="store_true",
                help="the cockpit has no window that gets cracks (port_car's cockpit report: only lamp "
                "covers and small panes), so interior glass without crack lines is fine",
            )
    many = sub.add_parser("lint-many", help="lint several vehicles of one archive (one JSON line each)")
    many.add_argument("archive", type=Path, nargs="?")
    many.add_argument(
        "--plan",
        type=Path,
        help="in place of the archive: port_batch's merge plan (dngvehicles.plan.json), the cars merged in "
        "memory as the archive would hold them (a build too large for one archive)",
    )
    many.add_argument("--car", action="append", metavar="ID:SOURCE", help="spool ID and vanilla host")
    many.add_argument("--cars-file", type=Path, help="JSON file with cars, plain_glass, and defined lists")
    many.add_argument("--vanilla", type=Path, help="vanilla archive (as lint --vanilla)")
    many.add_argument("--verbose", "-v", action="store_true")
    many.add_argument("--no-sound", action="store_true")
    many.add_argument("--allow-shared", action="store_true")
    many.add_argument(
        "--plain-glass", type=int, action="append", metavar="ID", help="as lint --plain-glass, for this car"
    )
    many.add_argument(
        "--facts",
        action="store_true",
        help="also print each car's ties to other vehicles (lint_vehicle's facts; pack_reuse.py)",
    )
    many.add_argument("--defined", type=int, action="append", metavar="ID", help="with --facts: and its defined UIDs")
    many.add_argument("--jobs", "-j", type=int, default=1, help="worker processes for linting cars in parallel")
    args = parser.parse_args(argv)
    if args.command == "lint-many" and (args.archive is None) == (args.plan is None):
        parser.error("lint-many: give the archive or --plan")
    if args.command == "lint-many" and not args.car and args.cars_file is None:
        parser.error("lint-many: give --car or --cars-file")
    if args.command == "lint-many":
        cmd_lint_many(args)
        return
    if args.id is None and args.vehc is None:
        parser.error("give a VEHC index or --id")
    {"summary": cmd_summary, "lint": cmd_lint}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
