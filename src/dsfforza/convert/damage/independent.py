"""Bind rigid groups identified by the source animation reader to DSF panels."""

from __future__ import annotations

import math
import struct
from collections import Counter
from dataclasses import dataclass, replace

import numpy as np

from dsfforza.formats import panel_animation, upvh
from dsfforza.formats.upvh_writer import Node, Tree


@dataclass(frozen=True)
class PanelGroup:
    """One rigid motion across all LODs. Names match car.body exactly.
    The pivot is in placed vehicle metres. Tracks are relative to that pivot.
    """

    sections: tuple[str, ...]
    pivot: tuple[float, float, float]
    tracks: tuple[panel_animation.Track, ...]


def validate_groups(groups: tuple[PanelGroup, ...], body) -> None:
    """Reject ambiguous ownership before touching any donor or assignment cache."""
    available = Counter(s.name for s in body)
    used = set()
    for group in groups:
        if not group.sections or len(group.pivot) != 3 or not all(map(math.isfinite, group.pivot)):
            raise ValueError("empty panel group or invalid pivot")
        # Speed alone, speed-gated air brake (vanilla 224), or staged speed and
        # air brake (225, 226). 0087D6C9 sets +C50 above 27 m/s whenever +2E > 0,
        # enabling kind 0 at 0087D710. Other triggers are outside this path.
        if tuple(t.kind for t in group.tracks) not in ((1,), (0,), (1, 0)):
            raise ValueError("unsupported panel tracks")
        for name in group.sections:
            if available[name] != 1 or name in used:
                raise ValueError(f"missing or ambiguous panel section {name!r}")
            used.add(name)


type Pair = tuple[int, int]


@dataclass
class Allocation:
    hierarchy: bytes
    modl: bytes
    owner: Pair
    sections: dict[str, Pair]
    groups: dict[Pair, PanelGroup]
    moved: np.ndarray

    def finish(self, data: bytes) -> bytes:
        """Restore source pivots after hub proximity and damage box edits.
        Mirror moves may have changed the record indices, so resolve by pair.
        """
        h = upvh.parse(data)
        _check_animation(upvh.parse(self.hierarchy), h)
        records = {(r.slot, r.model): r for r in h.records if r.type == 1}
        out = bytearray(data)
        for pair, group in self.groups.items():
            r = records[pair]
            if r.hinge < 0 or r.raw[0x29] != len(group.tracks):
                raise ValueError("lost independent panel binding")
            at = h.offsets["hinges"] + r.hinge * 0x30
            struct.pack_into("<3f", out, at, *group.pivot)
        return bytes(out)


def _check_animation(expected: upvh.Hierarchy, actual: upvh.Hierarchy) -> None:
    """Catch stale absolute table writes, even if the result still decodes.
    A light or marker insertion can change every subsequent record index.
    """

    def bindings(h):
        return Counter(
            (r.uid, r.type, r.role, r.slot, r.model, r.raw[0x28:0x2A])
            for r in h.records
            if r.raw[0x28:0x2A] != b"\xff\x00"
        )

    if (
        expected.table("anim_descriptors") != actual.table("anim_descriptors")
        or expected.table("anim_keys") != actual.table("anim_keys")
        or bindings(expected) != bindings(actual)
    ):
        raise ValueError("panel animation changed after allocation; plan lamps after bind_panels")


def _spoiler(tree: Tree) -> Node:
    candidates = [n for n in tree.root.walk() if n.record.type == 1 and n.record.role == 124]
    if len(candidates) != 1:
        raise ValueError("expected one spoiler")
    node = candidates[0]
    r = node.record
    if (
        r.slot <= 0
        or r.body < 0
        or node.collision is None
        or any(c.record.type != 17 for c in node.children)
        or r.lod_link >= 0
    ):
        raise ValueError("expected independent spoiler leaf with a collision body")
    if any(
        n is not node and (n.record.uid == r.uid or (n.record.type == 1 and n.record.model == r.model))
        for n in tree.root.walk()
    ):
        raise ValueError("shared spoiler part or damage index")
    parent = next(n for n in tree.root.walk() if node in n.children)
    if parent.record.type != 1 or parent.record.role not in (5, 38):
        raise ValueError("unsupported spoiler parent")
    return node


def _child(parent: Node, uid: bytes, offset: int) -> Node:
    # Vanilla 160 record 55: type 1, role 0, independent transform and
    # panel data under a hinged part. No body, collision or indexed payload
    # except the hinge. Retain the donor's opaque +44..4F exporter tail.
    r = parent.record
    raw = bytearray(r.raw)
    struct.pack_into("<4H", raw, 0x0C, 0, 0, 3, 8)
    raw[0x1A:0x44] = b"\xff" * (0x44 - 0x1A)
    struct.pack_into("<HHHH", raw, 0x28, 0xFF, r.model + offset, 0x401, 0xFFFF)
    struct.pack_into("<H", raw, 0x3C, 0)
    return Node(
        replace(r, uid=uid, role=0, raw=bytes(raw), slot=r.slot + offset, model=r.model + offset, body=-1, collision=-1)
    )


def _hinge(node: Node, group: PanelGroup) -> None:
    # Speed-panel hinge layout of 240 and 242: +X, zero limit and
    # parameter. The clip carries the rotation axis, not this physics row.
    default = struct.pack("<12f", 0, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0)
    node.entries["hinges"] = struct.pack("<3f", *group.pivot) + node.entries.get("hinges", default)[12:]


def _move_later(tree: Tree, parent: Node, count: int) -> np.ndarray:
    # Same two independent s9 lookups as hubs.install. Keep slotless
    # surfaces on the chassis, preserving shared panel numbers.
    moved = np.tile(np.arange(256, dtype=np.uint8), (2, 1))
    for node in tree.root.walk():
        r = node.record
        if r.type != 1 or r.index <= parent.record.index:
            continue
        if r.slot >= 0:
            moved[0, r.slot] = r.slot + count
            r.slot += count
        moved[1, r.model] = r.model + count
        r.model += count
    return moved


def _bind(tree: Tree, owner: Node, targets: list[Node], groups: tuple[PanelGroup, ...]) -> bytes:
    # Leave the old tracks in place, even unbound. Existing descriptor
    # indices and the buffers for unrelated kinds must not change.
    data = tree.encode(reindex={"hinges"})
    anim = panel_animation.read(data)
    nodes = list(tree.root.walk())
    bindings = anim.bindings.copy()
    previous = bindings.pop(nodes.index(owner), ())
    if any(anim.tracks[i].kind not in (0, 1) for i in previous):
        raise ValueError("unrelated track on spoiler")
    tracks = list(anim.tracks)
    for node, group in zip(targets, groups, strict=True):
        start = len(tracks)
        tracks.extend(group.tracks)
        bindings[nodes.index(node)] = range(start, len(tracks))
    result = panel_animation.write(data, panel_animation.Animation(tuple(tracks), bindings))
    Tree.decode(result)
    h = upvh.parse(result)
    parents = upvh.parents(h)
    for node in targets:
        i = parents[nodes.index(node)]
        while i is not None:
            if not any(h.records[i].raw[12:16]):  # FUN_0088E310 skips this subtree
                raise ValueError("inactive ancestor of panel")
            i = parents[i]
    return result


def allocate(data: bytes, modl: bytes, groups: tuple[PanelGroup, ...], seed: bytes) -> Allocation:
    """Plan in private bytes. No mutations of the vehicle or host caches."""
    from dsfforza.convert.forza2dsf.builder import Builder
    from dsfforza.convert.forza2dsf.entry import add_modl_part

    if not groups or len(seed) != 4:
        raise ValueError("expected panel groups and a four-byte UID seed")
    h = upvh.parse(data)
    tree = Tree.decode(data)
    owner = _spoiler(tree)
    r = owner.record
    parts = upvh.modl_part_uids(modl)
    if parts.count(r.uid) != 1 or parts[0] == r.uid:
        raise ValueError("unresolved spoiler part")
    # One speed panel can reuse the existing part and body. A collection
    # of different motions needs a stationary common damage parent.
    count = len(groups) if len(groups) > 1 else 0
    added_hinges = count or int(r.hinge < 0)
    # Shader c0..95, c96..159, and 32 hinge states at 0089A850.
    if (
        max(x.slot for x in h.records) + count >= 32
        or max(x.model for x in h.records) + count >= 64
        or h.counts["hinges"] + added_hinges > 32
    ):
        raise ValueError("independent panel exceeds slot, damage or hinge limit")
    moved = _move_later(tree, owner, count)
    targets = [owner]
    if count:
        # Reserve a separate Builder namespace, independent of wheels,
        # calipers and the full and exterior submodel counters. Keep any
        # existing type-17 light children first under the spoiler owner.
        ids = Builder(seed[:3] + bytes([seed[3] ^ 0x31]))
        added = []
        for i in range(1, count + 1):
            uid = ids.new_uid()
            if uid in parts:
                raise ValueError("duplicate panel part UID")
            modl, _ = add_modl_part(modl, parts.index(r.uid), uid)
            child = _child(owner, uid, i)
            owner.children.append(child)
            added.append(child)
        targets = added
    section_pairs, by_pair = {}, {}
    for node, group in zip(targets, groups, strict=True):
        _hinge(node, group)
        pair = node.record.slot, node.record.model
        by_pair[pair] = group
        section_pairs.update(dict.fromkeys(group.sections, pair))
    result = _bind(tree, owner, targets, groups)
    _check_existing(h, upvh.parse(result))
    return Allocation(result, modl, (r.slot, r.model), section_pairs, by_pair, moved)


def _check_existing(before, after):
    # The cockpit and brake mounts were already read before DamagePlan.
    # Reject changes to those owners, including a reordered gauge hinge.
    def owners(h):
        return [
            (r.uid, r.slot, r.model, r.hinge if r.role in (1, 185) else None)
            for r in h.records
            if r.type == 1 and r.role in (1, 185, 155, 156, 157, 158)
        ]

    if owners(before) != owners(after):
        raise ValueError("panel would invalidate a cockpit or hub binding")


def rebind_fields(stream, entries, moved):
    """Read the donor fields with the final s9 numbering. Stage writes so a
    rejected conversion cannot leave changed buffers in a retry or fallback.
    """
    from dsfforza.convert.damage.host_cache import host_setup
    from dsfforza.convert.forza2dsf.hubs import _buffers

    updates = []
    for entry in entries:
        if entry is None:
            continue
        for target, data, panel, _ in _buffers(stream, entry):
            panel[:, 0] = moved[0, panel[:, 0]]
            panel[:, 1] = moved[1, panel[:, 1]]
            updates.append((target, target.payload, bytes(data)))
    success = False
    try:
        for target, _, new in updates:
            target.payload = new
        fields = host_setup(stream, *entries, cache=None)
        success = True
        return fields
    finally:
        if not success:
            for target, old, _ in updates:
                target.payload = old
