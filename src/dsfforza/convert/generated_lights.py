"""Generate one DSF entry per emitter group when every damage parent is known.

The unit of allocation is a drawn LampPlan group, including all its LODs.
Only the actual DamagePlan can name the parent. See research/lights.md.
"""

from __future__ import annotations

import math
import struct
from collections import defaultdict
from dataclasses import dataclass

from dsfforza.convert import lights
from dsfforza.formats import upvh

# Driver 1.04 0x8E82B0 has 32 objects, GPCH 130 has 32 colours including
# the no-light colour. s9 byte 2 = id + 1 (research/lights-re.md).
MAX_LIGHTS = 31
LIGHT = 17  # UPVH record type, research/upvh.md
LIGHT_BELOW = 0x0E  # bit 0 on all and only ancestors of type 17, research/lights.md


class UnsupportedError(ValueError):
    """No proven assignment. Keep the entire host plan, including its geometry IDs."""


def identity(record: upvh.Record) -> tuple:
    """Record numbers change during mirror, gauge and exhaust edits."""
    return record.uid, record.role, record.slot, record.model


def parents(plan: lights.LampPlan, damage, chase=None) -> dict:
    """Resolve every emitting triangle through the same assignment as full_lod/exterior.

    Do this before native optics. Shatter-only surfaces follow their backing
    lamp and never vote for an emitter's parent.
    """
    sections = damage.car.body
    lods = {id(sub): sub.lod for section in sections for sub in section.subsections}
    assignments = {lod: damage.assignment(sections, lod) for lod in sorted({lods[sid] for sid, _ in plan.tri_lamp})}
    pairs = defaultdict(set)
    for tri, key in plan.tri_lamp.items():
        pairs[key].add(assignments[lods[tri[0]]].get(tri))
    if chase is not None:
        # A chase cabin can retain just the lamp subsections of a body section.
        # Check its actual assignment too, even during a full-only size probe.
        filtered, lod = chase
        subs = {id(sub) for s in filtered for sub in s.subsections if sub.lod == lod}
        assign = damage.assignment(filtered, lod)
        for tri, key in plan.tri_lamp.items():
            if tri[0] in subs:
                pairs[key].add(assign.get(tri))
    result = {}
    for lamp in plan.drawn_lamps():
        choices = pairs[lamp.key]
        if len(choices) != 1 or None in choices:
            raise UnsupportedError(f"{lamp.key} spans damage panels {sorted(map(str, choices))}")
        panel = damage.panels.get(next(iter(choices)))
        if panel is None or len(panel.records) != 1 or panel.record.uid is None or panel.part is None:
            raise UnsupportedError(f"{lamp.key} has no unique MODL parent")
        result[lamp.key] = identity(panel.record)
    return result


@dataclass(frozen=True)
class Entry:
    parent: tuple
    lamp: lights.Lamp


def allocate(plan: lights.LampPlan, by_key: dict) -> list[Entry]:
    """Reject the entire plan before changing any IDs if even one group cannot fit."""
    order = plan.drawn_lamps()
    if not order:
        raise UnsupportedError("no emitting groups")
    if len(order) > MAX_LIGHTS:
        raise UnsupportedError(f"{len(order)} emitting groups exceed {MAX_LIGHTS}")
    if plan.slots or plan.optics_tri_lamp or any(l.light_id is not None for l in plan.lamps.values()):
        raise ValueError("expected a fresh LampPlan")
    if any(l.key not in by_key for l in order):
        raise UnsupportedError("missing damage parent")
    entries = [Entry(by_key[l.key], l) for l in order]
    plan.set_daytime(order, order)
    for i, lamp in enumerate(order):
        lamp.light_id = i
    plan.slots = [(None, i, entry.lamp) for i, entry in enumerate(entries)]
    plan.__dict__.pop("_by_sub_light", None)
    plan.__dict__.pop("_by_sub_emit_light", None)
    return entries


def _entry(lamp: lights.Lamp, tail: bytes) -> bytes:
    # All 2,179 vanilla entries have these w values and angles. The last
    # 16 bytes are constant within each vehicle (research/host-free.md).
    return (
        struct.pack("<10fII", *lamp.position, 1, *lamp.direction, 0, math.pi, math.pi, lamp.light_id, lamp.flags) + tail
    )


def assign(plan: lights.LampPlan, data: bytes, damage, chase=None) -> tuple[list[Entry] | None, str | None]:
    """Select the complete plan before building s9, backing materials or cover uniforms."""
    if damage is None:
        reason = "no damage plan"
    elif not upvh.parse(data).counts["lights"]:
        reason = "no donor light record template"
    else:
        try:
            return allocate(plan, parents(plan, damage, chase)), None
        except UnsupportedError as error:
            reason = str(error)
    plan.assign(data)
    return None, reason


def refresh_flags(data: bytes) -> bytes:
    """Set +0x0E bit 0 exactly on final light ancestors, also for donor plans."""
    h = upvh.parse(data)
    par = upvh.parents(h)
    marked = set()
    out = bytearray(data)
    for r in reversed(h.records):
        below = r.index in marked
        if below or r.type == LIGHT:
            marked.add(par[r.index])
        if bool(r.raw[LIGHT_BELOW] & 1) == below:
            continue
        # FUN_0088E310 skips the subtree on a zero +0x0C word. Never
        # remove a marker's only traversal bit or fabricate a marker flag.
        if (
            not below
            and int.from_bytes(r.raw[12:16], "little") == 1 << 16
            and any(c.type == 3 for c in h.records[r.index + 1 : r.index + r.subtree])
        ):
            raise ValueError(f"clearing light flag would hide a marker under record {r.index}")
        out[upvh.HEADER_SIZE + r.index * upvh.RECORD_SIZE + LIGHT_BELOW] ^= 1
    return bytes(out)


def _invariants(h: upvh.Hierarchy) -> tuple:
    """All non-light payloads, including PDL, and non-light record bindings.

    Only the light bit, subtree size and hinge pops at +0x14..19 can change
    on the remaining records. +0x28..29 includes the animation range.
    """
    return (
        [
            (r.raw[:LIGHT_BELOW], r.raw[LIGHT_BELOW] & ~1, r.raw[0x0F:0x14], r.raw[0x1A:])
            for r in h.records
            if r.type != LIGHT
        ],
        h.data[h.offsets["hinges"] : h.offsets["lights"]],
        h.data[h.offsets["lod_links"] :],
    )


def rebuild(data: bytes, entries: list[Entry]) -> bytes:
    """Replace type-17 leaves and their table after mirror/gauge/exhaust edits."""
    from dsfforza.formats.upvh_writer import Node, Tree

    tree = Tree.decode(data)
    nodes = list(tree.root.walk())
    template = next((n for n in nodes if n.record.type == LIGHT), None)
    if template is None:
        raise ValueError("no donor leaf template")
    if not 0 < len(entries) <= MAX_LIGHTS or any(e.lamp.light_id != i for i, e in enumerate(entries)):
        raise ValueError("invalid generated light IDs")
    tail = template.entries["lights"][0x30:]
    parts = defaultdict(list)
    for node in nodes:
        if node.record.type == 1:
            parts[identity(node.record)].append(node)
        node.children = [c for c in node.children if c.record.type != LIGHT]
    for entry in entries:
        matches = parts[entry.parent]
        if len(matches) != 1:
            raise ValueError(f"generated light parent changed or ambiguous: {entry.parent}")
        # Every vanilla parent lists lights before gauges and other children.
        leaf = Node(template.record, entries={"lights": _entry(entry.lamp, tail)})
        matches[0].children.insert(0, leaf)
    result = refresh_flags(tree.encode(reindex={"lights"}))
    if _invariants(upvh.parse(data)) != _invariants(upvh.parse(result)):
        raise ValueError("light edit changed unrelated records or tables")
    verify(result, entries)
    return result


def verify(data: bytes, entries: list[Entry]) -> None:
    """Read back table order, IDs and final parent identities independently."""
    h = upvh.parse(data)
    par = upvh.parents(h)
    leaves = [r for r in h.records if r.type == LIGHT]
    indices = {r.index for r in leaves}
    for r in h.records:
        below = any(i in indices for i in range(r.index + 1, r.index + r.subtree))
        if bool(r.raw[LIGHT_BELOW] & 1) != below:
            raise ValueError(f"wrong light subtree bit on record {r.index}")
    table = h.table("lights")
    if [r.light for r in leaves] != list(range(len(entries))) or len(table) != len(entries):
        raise ValueError("light record/table mismatch")
    ids = [struct.unpack_from("<I", row, 0x28)[0] for row in table]
    if sorted(ids) != list(range(len(entries))):
        raise ValueError("light IDs are not a permutation")
    for leaf, row, lid in zip(leaves, table, ids, strict=True):
        parent = par[leaf.index]
        if parent is None or identity(h.records[parent]) != entries[lid].parent:
            raise ValueError(f"light {lid} on wrong damage parent")
        if row != _entry(entries[lid].lamp, row[0x30:]):
            raise ValueError(f"wrong table entry for light {lid}")
