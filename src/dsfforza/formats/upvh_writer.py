"""Assemble an AWHF hierarchy from a tree of records and their owned payloads.

Layout, table indices, tree fields and all confirmed-static runtime-read header/record
words can be generated directly (see ``make_header``, ``make_record``, and
``Tree.encode(derive_flags=True)``). See research/hierarchy.md and research/upvh.md.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass, field

from dsfforza.formats import upvh

# Table -> (Record field, index offset, signed type, header count offset).
# research/upvh.md, "Header" and "Records". The animation blob is shared.
_INDEX = {
    "hinges": ("hinge", 0x1C, "h", 0x2A),
    "bodies": ("body", 0x1E, "h", 0x2B),
    "markers": ("marker", 0x1A, "h", 0x28),
    "seats": ("seat", 0x26, "b", 0x2C),
    "mirrors": ("mirror", 0x27, "b", 0x2D),
    "lights": ("light", 0x30, "h", 0x32),
    "lod_links": ("lod_link", 0x3E, "h", 0x36),
    "attachments": ("attachment", 0x40, "h", 0x50),
    "wheels": ("wheel", 0x42, "h", 0x52),
}
_SIZES = dict(upvh.TABLES)
# 008902F0..00890368 read hinges, bodies, markers (+0x28), seats, mirrors as u8;
# +0x29 is an optional u8 table count (0 on 150/150 vanilla).
_BYTE_COUNTS = {"hinges", "bodies", "markers", "seats", "mirrors"}


def make_header(
    model_uid: bytes,
    *,
    hierarchy_id: int = 0,
    header_type: int = 26,
) -> bytes:
    """Build a host-free 96-byte AWHF header with zero donor template bytes.

    All table counts, record count (+0x10) and PDL size (+0x18) are filled by
    ``Tree.encode()``. Optional table counts (+0x1C, +0x24, +0x29, +0x30) are 0;
    unread bytes (+0x34, +0x54..+0x5F) are 0 and +0x38..+0x4F is 0xFF (vanilla fill).
    """
    if len(model_uid) != 8:
        raise ValueError("model_uid must be 8 bytes")
    header = bytearray(upvh.HEADER_SIZE)
    header[:4] = b"AWHF"
    header[4:12] = upvh.swap_uid(model_uid)
    struct.pack_into("<III", header, 0x0C, header_type, 0, hierarchy_id)
    header[0x38:0x50] = b"\xff" * 0x18
    return bytes(header)


def make_record(
    kind: int,
    role: int,
    *,
    uid: bytes | None = None,
    slot: int = -1,
    model: int = -1,
    can_detach: bool = False,
    has_mirror: bool = False,
    hinge_axis_bits: int = 0,
    vmask: int = 0xFFFF,
    tracks: tuple[int, int] = (-1, 0),
    hull_prim_offset: int = -1,
    hull_prim_count: int = 0,
    alt_collision: int = -1,
) -> upvh.Record:
    """Build a host-free 80-byte UPVH Record from confirmed-static fields alone.

    All tree-derived fields (+0x0C subtree mask, +0x14 subtree size, +0x16/+0x18 hinge
    pops) and table/PDL indices are populated by ``Tree.encode(derive_flags=True)``.
    Unread exporter words (+0x2C, +0x44..+0x4F) are 0; unused optional table indices
    (+0x24, +0x2E) are -1.
    """
    if (uid is not None) != (kind in (1, 2, 5)):
        raise ValueError("part UID must be set iff kind is 1, 2 or 5")
    if uid is not None and (len(uid) != 8 or uid == upvh.NONE_UID):
        raise ValueError("invalid MODL part UID")
    raw = bytearray(upvh.RECORD_SIZE)
    raw[:8] = upvh.swap_uid(uid) if uid is not None else upvh.NONE_UID
    struct.pack_into("<HH", raw, 0x08, kind, role)
    struct.pack_into(
        "<I",
        raw,
        0x10,
        upvh.record_flags(kind, can_detach=can_detach, has_mirror=has_mirror, hinge_axis_bits=hinge_axis_bits),
    )
    struct.pack_into("<HHH", raw, 0x14, 1, 0, 0)
    struct.pack_into("<hhhihbb", raw, 0x1A, -1, -1, -1, -1, -1, -1, -1)
    struct.pack_into("<bBh", raw, 0x28, tracks[0], tracks[1], model)
    struct.pack_into("<BBhhH", raw, 0x2C, 0, 0, -1, -1, vmask)
    struct.pack_into("<hhiHhhh", raw, 0x34, slot, hull_prim_offset, alt_collision, hull_prim_count, -1, -1, -1)
    return upvh.Record(0, uid, kind, role, 1, -1, -1, -1, -1, -1, -1, model, -1, slot, -1, -1, -1, bytes(raw))


def _check_model(model: bytes) -> None:
    # Model header followed by n fixed-stride primitives (upvh.md, "PDL").
    if len(model) < 16:
        raise ValueError("short PDL model")
    size, payload, _, n = struct.unpack_from("<4I", model)
    if size != len(model) or payload != size - 16 or payload != 0x60 * n:
        raise ValueError("invalid PDL model length or primitive count")


def _models(h: upvh.Hierarchy) -> list[bytes]:
    data = h.data[h.pdl_offset :]
    if len(data) < 16:
        raise ValueError("short PDL header")
    version, count, size, start = struct.unpack_from("<4I", data)
    if (version, size, start) != (1, len(data) - 16, 16):
        raise ValueError("invalid PDL header")
    offsets = []
    models = []
    while start < len(data):
        offsets.append(start - 16)
        end = start + int.from_bytes(data[start : start + 4], "little")
        model = data[start:end]
        _check_model(model)
        models.append(model)
        start = end
    refs = [r.collision for r in reversed(h.records) if r.collision >= 0]
    if count != len(models) or offsets[: len(refs)] != refs:
        raise ValueError("PDL count or reverse record offsets disagree")
    return models


@dataclass(eq=False)
class Node:
    """The record supplies template bytes and part bindings. Entries own
    the rows keyed by upvh.TABLES names. Children determine record order.
    """

    record: upvh.Record
    entries: dict[str, bytes] = field(default_factory=dict)
    collision: bytes | None = None
    children: list[Node] = field(default_factory=list)
    _extra_pop: bool = field(default=False, init=False, repr=False)

    def walk(self) -> Iterator[Node]:
        stack = [self]
        seen = set()
        while stack:
            node = stack.pop()
            if node in seen:
                raise ValueError("cycle or repeated UPVH node")
            seen.add(node)
            yield node
            stack.extend(reversed(node.children))


def _check_order(nodes: list[Node], tracks: int) -> None:
    # Shader arrays and forceOpenPanels: research/damage.md. The vertex
    # buffers already refer to these numbers. Never sort or renumber them.
    slot, model = 0, -1
    exhausts = 0
    deferred_models: list[tuple[int, int]] = []
    for i, node in enumerate(nodes):
        r = node.record
        if (i == 0) != (r.type == 4):
            raise ValueError("expected exactly one type-4 root")
        if not (-1 <= r.slot < 32 and -1 <= r.model < 64):
            raise ValueError(f"record {i}: panel index outside shader arrays")
        if r.type == 1:
            if r.model < 0:
                raise ValueError(f"record {i}: panel data out of order")
            if struct.unpack_from("<H", r.raw, 0x32)[0] == 0:
                # vmask == 0 records (hidden pop-up swap panels, #122) take model indices
                # after all vmask != 0 records so 0088CD89's 32-bit shift never wraps.
                deferred_models.append((i, r.model))
            else:
                if r.model not in (model, model + 1):
                    raise ValueError(f"record {i}: panel data out of order")
                model = r.model
            if r.slot >= 0:
                if r.slot != slot:
                    raise ValueError(f"record {i}: transform out of order")
                slot += 1
        exhausts += r.type == 3 and r.role == 77
        _check_node(node)
    for i, m in deferred_models:
        if m != model + 1:
            raise ValueError(f"record {i}: panel data out of order")
        model = m
    if exhausts > 4:  # FUN_0088E310 spec+0x39A0..0x3A50, upvh.md
        raise ValueError("more than four exhaust markers")
    _check_bindings(nodes, tracks)


def _check_bindings(nodes: list[Node], tracks: int) -> None:
    used = set()
    lights = []
    for node in nodes:
        first, count = struct.unpack_from("<bB", node.record.raw, 0x28)
        if count:
            # 00876FD5 zero-extends the sum to a byte. FF means no
            # descriptor. See research/panel-playback.md, Counts and binding.
            indices = range(first, first + count)
            if first < 0 or first + count > min(tracks, 0xFF) or used.intersection(indices):
                raise ValueError("invalid animation range")
            used.update(indices)
        elif first != -1:
            raise ValueError("invalid empty animation range")
        if "lights" in node.entries:
            entry = node.entries["lights"]
            if len(entry) != _SIZES["lights"]:
                raise ValueError("invalid light entry")
            lights.append(struct.unpack_from("<I", entry, 0x28)[0])
    # IDs, unlike table indices, are also encoded in s9 byte 2 (ID + 1).
    # Slot zero means no light. See research/lights-re.md.
    if len(lights) > 31 or sorted(lights) != list(range(len(lights))):
        raise ValueError("invalid light IDs")


def _check_node(node: Node) -> None:
    r = node.record
    if len(r.raw) != upvh.RECORD_SIZE or (r.uid is not None) != (r.type in (1, 2, 5)):
        raise ValueError("invalid record template or part UID")
    if r.uid is not None and (len(r.uid) != 8 or r.uid == upvh.NONE_UID):
        raise ValueError("invalid MODL part UID")
    if node.entries.keys() - _INDEX.keys():
        raise ValueError("unknown UPVH table")
    required = {3: "markers", 17: "lights", 18: "seats"}.get(r.type)
    if required and required not in node.entries:
        raise ValueError(f"missing {required} entry")
    # Vanilla includes marker parents (267/268), but lights and gauges are leaves.
    if r.type in (17, 18) and node.children:
        raise ValueError("light or gauge has children")
    phase = 0
    for child in node.children:
        kind = child.record.type
        order = {17: 0, 18: 1}.get(kind, 2)
        if order < phase or (kind == 17 and r.type != 1) or (kind == 18 and r.role != 185):
            raise ValueError("invalid light or gauge parent/order")
        phase = order


def _records(nodes: list[Node]) -> list[bytearray]:
    sizes = {}
    wheels = set()
    rows = []
    for node in reversed(nodes):
        r = node.record
        raw = bytearray(r.raw)
        raw[:8] = upvh.swap_uid(r.uid) if r.uid is not None else upvh.NONE_UID
        struct.pack_into("<HH", raw, 8, r.type, r.role)
        sizes[node] = 1 + sum(sizes[c] for c in node.children)
        struct.pack_into("<H", raw, 0x14, sizes[node])
        below = any(c in wheels for c in node.children)
        if below or r.type == 2:
            wheels.add(node)
        raw[12] = (raw[12] & ~2) | (int(below) << 1)
        struct.pack_into("<h", raw, 0x2A, r.model)
        struct.pack_into("<h", raw, 0x34, r.slot)
        rows.append(raw)
    rows.reverse()
    return rows


def _nested_headlight(node):
    r = node.record
    return (
        r.type == 1
        and r.role in (50, 51)
        and any(c.record.type == 1 and c.record.role == r.role for c in node.children)
    )


def _tree_fields(nodes, rows, *, derive_flags: bool = False):
    # Compute after indexing: +0x1C says which nodes actually have hinges.
    masks = upvh.subtree_masks(rows) if derive_flags else None
    for i, (node, raw, fields) in enumerate(zip(nodes, rows, upvh.tree_fields(rows), strict=True)):
        part, leaf, pops = fields
        if masks is not None:
            struct.pack_into("<I", raw, 0x0C, masks[i])
            fl = struct.unpack_from("<I", raw, 0x10)[0]
            fl &= ~(upvh.FLAG_HAS_MIRROR | upvh.FLAG_FRONT_ZONE | upvh.FLAG_REAR_ZONE)
            if "mirrors" in node.entries:
                fl |= upvh.FLAG_HAS_MIRROR
            struct.pack_into("<I", raw, 0x10, fl)
        else:
            raw[12] = (raw[12] & ~1) | part
        if node._extra_pop:
            if fields != (1, 0, 0) or not _nested_headlight(node):
                raise ValueError("edit changes an unresolved headlight pop")
            pops = 1
        struct.pack_into("<HH", raw, 0x16, leaf, pops)


def _table(name, nodes, rows, header, *, reindex):
    attr, offset, fmt, at = _INDEX[name]
    entries = {}
    for node, raw in zip(nodes, rows, strict=True):
        index = -1
        if name in node.entries:
            index = len(entries) if reindex else getattr(node.record, attr)
            value = node.entries[name]
            if len(value) != _SIZES[name] or index < 0 or index in entries:
                raise ValueError(f"invalid {name} entry or index {index}")
            entries[index] = value
        struct.pack_into("<" + fmt, raw, offset, index)
    if entries.keys() != set(range(len(entries))):
        raise ValueError(f"gap in {name} indices")
    limit = 0xFF if name in _BYTE_COUNTS else 0xFFFF
    if len(entries) > limit:
        raise ValueError(f"too many {name} entries: {len(entries)}")
    struct.pack_into("<B" if name in _BYTE_COUNTS else "<H", header, at, len(entries))
    return b"".join(entries[i] for i in range(len(entries)))


def _pdl(nodes, rows, trailing):
    data = bytearray()
    count = 0
    for node, raw in zip(reversed(nodes), reversed(rows), strict=True):
        model = node.collision
        struct.pack_into("<i", raw, 0x20, -1 if model is None else len(data))
        if model is not None:
            _check_model(model)
            data += model
            count += 1
    for model in trailing:
        _check_model(model)
        data += model
        count += 1
    return struct.pack("<4I", 1, count, len(data), 16) + data


@dataclass
class Tree:
    header: bytes
    root: Node
    anim_descriptors: bytes = b""
    anim_keys: bytes = b""
    # Trailing PDL models after the root's (vanilla 273 has one at offset 2960,
    # referenced by record 29's +0x38 alternate/damaged PDL collision offset).
    trailing_models: tuple[bytes, ...] = ()

    @classmethod
    def decode(cls, data: bytes) -> Tree:
        h = upvh.parse(data)
        if not h.records or h.records[0].subtree != len(h.records):
            raise ValueError("invalid root size")
        nodes = [Node(r) for r in h.records]
        for node, parent in zip(nodes, upvh.parents(h), strict=True):
            r = node.record
            if r.subtree < 1 or r.collision < -1:
                raise ValueError("invalid subtree size or collision offset")
            if parent is not None:
                p = h.records[parent]
                if r.index + r.subtree > parent + p.subtree:
                    raise ValueError("subtree crosses parent boundary")
                nodes[parent].children.append(node)
        _read_entries(h, nodes)
        models = _models(h)
        used = 0
        for node in reversed(nodes):
            if node.record.collision >= 0:
                node.collision = models[used]
                used += 1
        _check_order(nodes, h.counts["anim_descriptors"])
        _read_fields(nodes)
        descriptors = data[h.offsets["anim_descriptors"] : h.offsets["anim_keys"]]
        keys = data[h.offsets["anim_keys"] : h.offsets["lights"]]
        return cls(data[: upvh.HEADER_SIZE], nodes[0], descriptors, keys, tuple(models[used:]))

    def encode(
        self,
        *,
        preserve_indices: bool = False,
        reindex: set[str] | None = None,
        derive_flags: bool = False,
    ) -> bytes:
        """Write tables in preorder, or only those named in reindex.

        preserve_indices=True is shorthand for an empty reindex set, for
        ports whose existing tables are permutations of the vanilla order.
        When derive_flags=True, recompute the full 32-bit +0x0C subtree
        bitmask (upvh.subtree_masks), sync +0x10 bit 2 (FLAG_HAS_MIRROR)
        with ``mirrors`` entries, and clear load-time zone bits 22..23.
        """
        if preserve_indices:
            if reindex is not None:
                raise ValueError("choose preserve_indices or reindex")
            reindex = set()
        if reindex is not None and reindex - _INDEX.keys():
            raise ValueError("unknown table to reindex")
        if len(self.header) != upvh.HEADER_SIZE or self.header[:4] != b"AWHF":
            raise ValueError("invalid AWHF header")
        nodes = list(self.root.walk())
        header = bytearray(self.header)
        struct.pack_into("<I", header, 0x10, len(nodes))
        shared = {"anim_descriptors": self.anim_descriptors, "anim_keys": self.anim_keys}
        for name, at in (("anim_keys", 0x26), ("anim_descriptors", 0x2E)):
            count, remainder = divmod(len(shared[name]), _SIZES[name])
            if remainder or count > 0xFFFF:
                raise ValueError(f"invalid {name} size")
            struct.pack_into("<H", header, at, count)
        _check_order(nodes, len(self.anim_descriptors) // _SIZES["anim_descriptors"])
        rows = _records(nodes)
        tables = []
        for name, _ in upvh.TABLES:
            if name in shared:
                tables.append(shared[name])
            else:
                tables.append(_table(name, nodes, rows, header, reindex=reindex is None or name in reindex))
        _tree_fields(nodes, rows, derive_flags=derive_flags)
        pdl = _pdl(nodes, rows, self.trailing_models)
        struct.pack_into("<I", header, 0x18, len(pdl))
        return b"".join([header, *rows, *tables, pdl])


def _read_entries(h, nodes):
    for name, (attr, *_rest) in _INDEX.items():
        table = h.table(name)
        seen = set()
        for node in nodes:
            i = getattr(node.record, attr)
            if i == -1:
                continue
            if not 0 <= i < len(table) or i in seen:
                raise ValueError(f"invalid {name} index {i}")
            node.entries[name] = table[i]
            seen.add(i)
        if len(seen) != len(table):
            raise ValueError(f"unreferenced {name} entries")


def _read_fields(nodes):
    raw = [node.record.raw for node in nodes]
    for node, expected in zip(nodes, upvh.tree_fields(raw), strict=True):
        r = node.record
        actual = upvh.read_tree_fields(r.raw)
        if actual == expected:
            continue
        # Preserve the three nested headlight exceptions on import only.
        if expected == (1, 0, 0) and actual == (1, 0, 1) and _nested_headlight(node):
            node._extra_pop = True
        else:
            raise ValueError(f"record {r.index}: stale tree fields")
