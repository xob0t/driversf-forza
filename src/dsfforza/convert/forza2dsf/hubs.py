"""Non-spinning wheel transforms in the host hierarchy (research/wheels.md).

Driver 1.04 0x8a3c2e..0x8a3d5b dispatches roles 155..162 via the table
at 0xf3ee88 to wheel indices 2,0,3,1,5,4,6,7. A rear knuckle needs its own
role even when its wheel and hinge are both at the rear.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass

import numpy as np

from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.convert.forza2dsf.entry import add_modl_part
from dsfforza.formats import upvh
from dsfforza.formats.chnk import child, read_chunk
from dsfforza.formats.vehicle_mesh import parse_vdcl, payload

# UPVH wheel role -> (Forza file, corresponding DSF knuckle role)
CORNERS = {27: ("LF", 155), 28: ("RF", 156), 29: ("LR", 157), 30: ("RR", 158)}
CAPABILITY = "archive.rear_hubs_v1"
# Reserve Builder counters 0xf01..0xf08 in this namespace. mod_rear_hubs
# recognises the resulting part UID on the record itself, in both archive
# modes, without model IDs, a package list or a global change to other mods.
_UID_BASE = 0xF00


@dataclass(frozen=True)
class Hub:
    wheel: int
    slot: int
    model: int
    full: int
    exterior: int


def needs_runtime(car_sp: bytes) -> bool:
    """Check the actual full hierarchy, independent of any conversion report.

    Desktop and web package builders both read car.sp after budget retries.
    Check the complete UPVH records, never a byte pattern in a texture.
    """
    stream = io.BytesIO(car_sp)
    try:
        root = read_chunk(stream)
        if not root.entries or root.entries[0].tag != "VEHC":
            return False
        nonr = child(root.entries[0], "NONR", None)
        node = child(nonr, "UPVH", None) if nonr else None
        if node is None:
            return False
        data = payload(stream, node)
        if data[:4] != b"AWHF":
            return False
        hierarchy = upvh.parse(data)
    except (ValueError, struct.error, IndexError):
        return False  # invalid CHNK/UPVH diagnostics belong to the package reader
    return any(r.type == 1 and r.role in (157, 158) for r in hierarchy.records)


def _new_record(uid, role, hinge, model, slot):
    # Vanilla 227 front knuckle, no
    # collision, attachment or physics body. One wheel child. +16/+18
    # are recomputed from the complete tree below.
    rec = bytearray(upvh.RECORD_SIZE)
    rec[:8] = upvh.swap_uid(uid)
    struct.pack_into("<7H", rec, 8, 1, role, 2, 0x4000, 1, 1, 2)
    rec[0x1A:0x44] = b"\xff" * (0x44 - 0x1A)
    struct.pack_into("<h", rec, 0x1C, hinge)
    struct.pack_into("<3H", rec, 0x28, 0xFF, model, 0x403)
    struct.pack_into("<H", rec, 0x34, slot)
    struct.pack_into("<H", rec, 0x3C, 0)
    struct.pack_into("<II", rec, 0x44, 1, 4)
    return rec


def _buffers(stream, vehc):
    """Only VDCL semantic 9 carries the panel pair. Leave needle data alone."""
    drsp = child(child(vehc, "MDXN"), "DRSP")
    for e in drsp.children:
        if e.tag != "VXCK":
            continue
        count, stride = struct.unpack_from("<II", payload(stream, child(e, "VXHD")), 8)
        layout = parse_vdcl(payload(stream, child(e, "VDCL")))
        for field in layout:
            if count and field.semantic == 9 and field.components == 4 and field.type in (2, 6):
                target = child(e, "VXDT")
                data = bytearray(payload(stream, target))
                panel = np.ndarray((count, 2), np.uint8, data, field.offset, (stride, 1))
                yield target, data, panel, stride


def _rebind(stream, entries, moved):
    # Panel and transform indices are independent. In particular a rigid
    # panel uses the chassis slot even when it has its own model number.
    for vehc in entries:
        if vehc is None:
            continue
        for target, data, panel, _ in _buffers(stream, vehc):
            panel[:, 0] = moved[0, panel[:, 0]]
            panel[:, 1] = moved[1, panel[:, 1]]
            target.payload = bytes(data)


def _hinge(points, wheel):
    # Hub pivot and the vanilla 227 front hinge axis and limit.
    return points[wheel][:16] + struct.pack("<8f", -1, 0, 0, 0, 0.56548672914505, 0, 0, 0)


def _insert(h, missing, unhinged, modl, ids):
    """Keep the donor's preorder numbering and each wheel's physics data."""
    raw, source, hinges = [], [], []
    moved = np.tile(np.arange(256, dtype=np.uint8), (2, 1))
    points = h.table("wheels")
    slot = model = inserted = 0
    for r in h.records:
        if r.index in missing:
            uid = ids.new_uid()
            modl, _ = add_modl_part(modl, 0, uid)
            raw.append(_new_record(uid, missing[r.index], h.counts["hinges"] + len(hinges), model + 1, slot + 1))
            source.append(None)
            hinges.append(_hinge(points, r.wheel))
            slot += 1
            model += 1
            inserted += 1
        rec = bytearray(r.raw)
        count = sum(r.index < k < r.index + r.subtree for k in missing)
        struct.pack_into("<H", rec, 0x14, r.subtree + count)
        if r.type == 1:
            if r.slot >= 0:
                slot = r.slot + len(hinges)
                moved[0, r.slot] = slot
                struct.pack_into("<h", rec, 0x34, slot)
            if r.model >= 0:
                model = r.model + inserted
                moved[1, r.model] = model
                struct.pack_into("<h", rec, 0x2A, model)
            if r.index in unhinged:
                # Three hosts have the knuckle part but no pivot or slot.
                slot += 1
                rec = _new_record(r.uid, r.role, h.counts["hinges"] + len(hinges), model, slot)
                hinges.append(_hinge(points, unhinged[r.index]))
        raw.append(rec)
        source.append(r.index)
    old = upvh.tree_fields([r.raw for r in h.records])
    for rec, before, (kids, leaf, pops) in zip(raw, source, upvh.tree_fields(raw), strict=True):
        if before is None or upvh.read_tree_fields(h.records[before].raw) == old[before]:
            rec[0xC] = (rec[0xC] & ~1) | kids
            struct.pack_into("<HH", rec, 0x16, leaf, pops)
    header = bytearray(h.data[: upvh.HEADER_SIZE])
    struct.pack_into("<I", header, 16, len(raw))
    header[0x2A] += len(hinges)
    a, b = h.offsets["hinges"], h.offsets["bodies"]
    data = bytes(header) + b"".join(raw) + h.data[a:b] + b"".join(hinges) + h.data[b:]
    return upvh.parse(data), modl, moved


def install(stream, full, exterior, interior, corners, prefix):
    """Give each selected corner a full and exterior part. Run before reading
    any damage, cockpit or light bindings so all use the same panel numbers.
    """
    main = child(full, "NONR")
    ue, me = child(main, "UPVH"), child(main, "MODL")
    ee = child(child(exterior, "NONR"), "MODL")
    h = upvh.parse(payload(stream, ue))
    wheels = {r.role: r for r in h.records if r.type == 2}
    if wheels.keys() != CORNERS.keys() or h.counts["wheels"] != 4:
        return {}
    existing = {r.role: r for r in h.records if r.type == 1}
    if existing.keys() & {157, 158}:
        return {}  # another conversion or mod already owns these parts
    wanted = {hub: (corner, wheels[role].wheel) for role, (corner, hub) in CORNERS.items() if corner in corners}
    missing = {wheels[role].index: hub for role, (_, hub) in CORNERS.items() if hub in wanted and hub not in existing}
    unhinged = {
        r.index: wanted[r.role][1]
        for r in existing.values()
        if r.role in wanted and r.slot < 0 and r.hinge < 0 and r.subtree == 2
    }
    max_vis_model = max(
        (r.model for r in h.records if r.type == 1 and upvh.read_variant_mask(r.raw) != 0),
        default=-1,
    )
    # 32 panel matrices, 32-bit variant_initial_mask (0088CD89: 1u << model for
    # vmask != 0), 64-bit runtime panel mask. Never wrap any index.
    if (
        max(r.slot for r in h.records) + len(missing) + len(unhinged) >= 32
        or max_vis_model + len(missing) >= 32
        or max(r.model for r in h.records) + len(missing) >= 64
    ):
        return {}
    ids = Builder(prefix, counter=_UID_BASE)
    modl, ext = payload(stream, me), payload(stream, ee)
    h, modl, moved = _insert(h, missing, unhinged, modl, ids)
    if any(r.type == 1 and r.model >= 32 and upvh.read_variant_mask(r.raw) != 0 for r in h.records):
        return {}
    parts = upvh.modl_part_uids(modl)
    links = bytearray()
    data = bytearray(h.data)
    result = {}
    for r in h.records:
        if r.type != 1 or r.role not in wanted:
            continue
        if r.lod_link >= 0 or r.hinge < 0 or r.slot < 0 or r.uid not in parts:
            return {}
        corner, wheel = wanted[r.role]
        uid = ids.new_uid()
        ext, p = add_modl_part(ext, 0, uid)
        struct.pack_into(
            "<h", data, upvh.HEADER_SIZE + r.index * upvh.RECORD_SIZE + 0x3E, h.counts["lod_links"] + len(result)
        )
        links += upvh.NONE_UID + upvh.swap_uid(uid)
        pivot = h.offsets["hinges"] + r.hinge * 0x30
        data[pivot : pivot + 16] = h.table("wheels")[wheel][:16]
        result[corner] = Hub(wheel, r.slot, r.model, parts.index(r.uid), p)
    at = h.offsets["lod_links"] + 16 * h.counts["lod_links"]
    data[at:at] = links
    struct.pack_into("<H", data, 0x36, h.counts["lod_links"] + len(result))
    _rebind(stream, (full, exterior, interior), moved)
    ue.payload, me.payload, ee.payload = bytes(data), modl, ext
    return result
