"""Experimental light allocation. The production converter still uses LampPlan.assign.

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


def parents(plan: lights.LampPlan, damage) -> dict:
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
    """Assign once, before any geometry, optical shaders or light maps are made.

    Reserve one entry for each distinct switch/colour/variant/parent first.
    Side and end also matter to native optical shaders. Only duplicate groups
    can give up their separate flare position, in reverse LampPlan priority.
    """
    order = plan.drawn_lamps()
    if not order:
        raise UnsupportedError("no emitting groups")
    if plan.slots or plan.optics_tri_lamp or any(l.light_id is not None for l in plan.lamps.values()):
        raise ValueError("expected a fresh LampPlan")
    if any(l.key not in by_key for l in order):
        raise UnsupportedError("missing damage parent")
    first = {}
    owners = {}
    for lamp in order:
        signature = by_key[lamp.key], lamp.front, lamp.side, lamp.function, lamp.flags
        owners[lamp.key] = first.setdefault(signature, lamp.key)
    if len(first) > MAX_LIGHTS:
        raise UnsupportedError(f"{len(first)} distinct light states exceed {MAX_LIGHTS}")
    # Every running group has its own function, including those sharing an
    # identical entry. None fall back to head/tail as on a short host.
    plan.set_daytime(order, order)
    chosen = set(first.values())
    for lamp in order:
        if len(chosen) == MAX_LIGHTS:
            break
        chosen.add(lamp.key)
    entries = [Entry(by_key[l.key], l) for l in order if l.key in chosen]
    ids = {entry.lamp.key: i for i, entry in enumerate(entries)}
    for lamp in order:
        lamp.light_id = ids[lamp.key if lamp.key in chosen else owners[lamp.key]]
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


def _mark_ancestors(root) -> None:
    """Recompute after all moves, including former light parents and indirect ancestors."""
    marked = set()
    for node in reversed(list(root.walk())):
        below = any(c.record.type == LIGHT or c in marked for c in node.children)
        if below:
            marked.add(node)
        raw = bytearray(node.record.raw)
        raw[LIGHT_BELOW] = (raw[LIGHT_BELOW] & ~1) | int(below)
        node.record.raw = bytes(raw)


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
    _mark_ancestors(tree.root)
    result = tree.encode(reindex={"lights"})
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
