"""Bind rigid groups identified by the source animation reader to DSF panels."""

from __future__ import annotations

import math
import struct
from collections import Counter
from dataclasses import dataclass, replace

import numpy as np

from dsfforza.formats import panel_animation, upvh
from dsfforza.formats.upvh_writer import Node, Tree

_OWNER_ROLES = frozenset({124, 37, 5, 38})
_SPOILER_PARENT_ROLES = frozenset({5, 38})
_SPOILER_KINDS = frozenset({(1,), (0,), (1, 0)})
_HEADLAMP_KINDS = frozenset({(panel_animation.POPUP_HEADLAMP,), (panel_animation.POPUP_SWAP,)})


@dataclass(frozen=True)
class PanelGroup:
    """One rigid motion across all LODs. Names match car.body exactly.
    The pivot is in placed vehicle metres. Tracks are relative to that pivot.
    """

    sections: tuple[str, ...]
    pivot: tuple[float, float, float]
    tracks: tuple[panel_animation.Track, ...]
    owner_role: int = 124
    reuse_owner: bool = True
    vmask: int = 0xFFFF
    needs_hinge: bool = True


def validate_groups(groups: tuple[PanelGroup, ...], body) -> None:
    """Reject ambiguous ownership before touching any donor or assignment cache."""
    available = Counter(s.name for s in body)
    used = set()
    for group in groups:
        if not group.sections or len(group.pivot) != 3 or not all(map(math.isfinite, group.pivot)):
            raise ValueError("empty panel group or invalid pivot")
        if group.owner_role not in _OWNER_ROLES:
            raise ValueError(f"unsupported panel owner role {group.owner_role}")
        kinds = tuple(t.kind for t in group.tracks)
        if group.owner_role == 124:
            # Speed alone, speed-gated air brake (vanilla 224), or staged speed and
            # air brake (225, 226). 0087D6C9 sets +C50 above 27 m/s whenever +2E > 0,
            # enabling kind 0 at 0087D710. Other triggers are outside this path.
            if kinds not in _SPOILER_KINDS or group.vmask != 0xFFFF or not group.needs_hinge:
                raise ValueError("unsupported panel tracks")
        elif group.owner_role in (5, 38):
            # Active rear wing mounted as bodyless hinged children under boot (role 5)
            # or chassis (role 38) on hosts with no spoiler record (#823). Never reuse
            # the structural owner so stationary boot/chassis geometry stays intact.
            if kinds not in _SPOILER_KINDS or group.reuse_owner or group.vmask != 0xFFFF or not group.needs_hinge:
                raise ValueError("unsupported structural spoiler panel tracks")
        elif group.owner_role == 37:
            # Pop-up / hidden headlamps under front structure (role 37): always
            # bodyless children so stationary front-end geometry stays fixed (#122).
            if kinds not in _HEADLAMP_KINDS or group.reuse_owner:
                raise ValueError("unsupported pop-up headlamp panel tracks")
            if kinds == (panel_animation.POPUP_HEADLAMP,) and (group.vmask != 0xFFFF or not group.needs_hinge):
                raise ValueError("animated pop-up headlamp must be active and hinged")
            if kinds == (panel_animation.POPUP_SWAP,) and (group.vmask not in (0x0000, 0xFFFF) or group.needs_hinge):
                raise ValueError("mesh-swap pop-up headlamp must be hinge-less with vmask 0 or 0xFFFF")
        for name in group.sections:
            if available[name] != 1 or name in used:
                raise ValueError(f"missing or ambiguous panel section {name!r}")
            used.add(name)


type Pair = tuple[int, int]


@dataclass
class Allocation:
    hierarchy: bytes
    modl: bytes
    owners: dict[Pair, Pair]
    reserved_owners: frozenset[Pair]
    sections: dict[str, Pair]
    groups: dict[Pair, PanelGroup]
    moved: np.ndarray

    @property
    def owner(self) -> Pair:
        """Unique owner pair when all allocated groups share one owner."""
        unique = set(self.owners.values())
        if len(unique) != 1:
            raise ValueError("multiple independent panel owners")
        return next(iter(unique))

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
            if r.raw[0x29] != len(group.tracks):
                raise ValueError("lost independent panel binding")
            if group.needs_hinge:
                if r.hinge < 0:
                    raise ValueError("lost independent panel binding")
                at = h.offsets["hinges"] + r.hinge * 0x30
                struct.pack_into("<3f", out, at, *group.pivot)
            elif r.hinge >= 0:
                raise ValueError("unexpected hinge on hinge-less swap panel")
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


def is_spoiler_parent(parent: upvh.Record | None) -> bool:
    """Whether `parent` is an eligible structural parent (boot role 5 or chassis role 38)
    for a native active-aero spoiler owner record."""
    return parent is not None and parent.type == 1 and parent.role in _SPOILER_PARENT_ROLES


def native_spoiler_record(h: upvh.Hierarchy, anim: panel_animation.Animation) -> upvh.Record | None:
    """Resolve the host's native active-aero owner record, or None if absent/ineligible/ambiguous.

    Primary: unique type-1 role-124 record with an eligible boot (5) or chassis (38) parent
    (43/150 vanilla hosts; the other 4 single-124 hosts 163/181/244/265 parent their
    trackless role-124 record under role 36 or 0, which `_spoiler` rejects).
    Secondary (only when no role-124 record exists): unique type-1 record with non-empty
    bound kind 0/1 descriptors, own slot/body/collision/hinge, no lod_link, vmask 0xFFFF,
    eligible boot/chassis parent, and only type-17 light children (uniquely matches vanilla
    224 record 3 across all 150 hosts).
    """
    parents = upvh.parents(h)
    r124 = [r for r in h.records if r.type == 1 and r.role == 124]
    if r124:
        if len(r124) != 1:
            return None
        par = parents[r124[0].index]
        return r124[0] if is_spoiler_parent(h.records[par] if par is not None else None) else None
    children: list[list[upvh.Record]] = [[] for _ in h.records]
    for idx, par in enumerate(parents):
        if par is not None:
            children[par].append(h.records[idx])
    candidates = []
    for r in h.records:
        if r.type != 1:
            continue
        bound = anim.bindings.get(r.index)
        if not bound or any(anim.tracks[i].kind not in (0, 1) for i in bound):
            continue
        par = parents[r.index]
        if (
            not is_spoiler_parent(h.records[par] if par is not None else None)
            or r.slot <= 0
            or r.body < 0
            or r.collision < 0
            or r.hinge < 0
            or r.lod_link >= 0
            or upvh.read_variant_mask(r.raw) != 0xFFFF
            or any(c.type != 17 for c in children[r.index])
        ):
            continue
        candidates.append(r)
    return candidates[0] if len(candidates) == 1 else None


def has_structural_owner(data: bytes, role: int) -> bool:
    """Whether `data` has a unique, active, unshared structural owner for role 5 or 38."""
    if role not in (5, 38):
        return False
    h = upvh.parse(data)
    anim = panel_animation.read(data)
    candidates = [r for r in h.records if r.type == 1 and r.role == role]
    if len(candidates) != 1:
        return False
    r = candidates[0]
    if r.body < 0 or r.collision < 0 or r.lod_link >= 0 or upvh.read_variant_mask(r.raw) != 0xFFFF:
        return False
    if any(x is not r and (x.uid == r.uid or (x.type == 1 and x.model == r.model)) for x in h.records):
        return False
    par = upvh.parents(h)[r.index]
    if par is None:
        return False
    parent = h.records[par]
    if role == 5:
        return parent.type == 1 and parent.role == 38 and r.index not in anim.bindings
    return parent.type == 4


def _spoiler(tree: Tree, anim: panel_animation.Animation) -> Node:
    nodes = list(tree.root.walk())
    r124 = [n for n in nodes if n.record.type == 1 and n.record.role == 124]
    if len(r124) == 1:
        node = r124[0]
    elif len(r124) > 1:
        raise ValueError("expected one spoiler")
    else:
        candidates = []
        for idx, n in enumerate(nodes):
            r = n.record
            if r.type != 1:
                continue
            bound = anim.bindings.get(idx)
            if not bound or any(anim.tracks[i].kind not in (0, 1) for i in bound):
                continue
            if (
                r.slot <= 0
                or r.body < 0
                or n.collision is None
                or r.hinge < 0
                or r.lod_link >= 0
                or upvh.read_variant_mask(r.raw) != 0xFFFF
                or any(c.record.type != 17 for c in n.children)
            ):
                continue
            par = next((x for x in nodes if n in x.children), None)
            if is_spoiler_parent(par.record if par is not None else None):
                candidates.append(n)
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
        n is not node and (n.record.uid == r.uid or (n.record.type == 1 and n.record.model == r.model)) for n in nodes
    ):
        raise ValueError("shared spoiler part or damage index")
    parent = next((n for n in nodes if node in n.children), None)
    if not is_spoiler_parent(parent.record if parent is not None else None):
        raise ValueError("unsupported spoiler parent")
    return node


def _structural_owner(tree: Tree, role: int, anim: panel_animation.Animation) -> Node:
    nodes = list(tree.root.walk())
    candidates = [n for n in nodes if n.record.type == 1 and n.record.role == role]
    if len(candidates) != 1:
        raise ValueError(f"expected one structural owner for role {role}")
    node = candidates[0]
    r = node.record
    if r.body < 0 or node.collision is None or r.lod_link >= 0 or upvh.read_variant_mask(r.raw) != 0xFFFF:
        raise ValueError(f"expected active variant-independent owner with collision body for role {role}")
    if any(
        n is not node and (n.record.uid == r.uid or (n.record.type == 1 and n.record.model == r.model)) for n in nodes
    ):
        raise ValueError(f"shared part or damage index for role {role}")
    parent = next(n for n in nodes if node in n.children)
    if role == 5:
        if parent.record.type != 1 or parent.record.role != 38:
            raise ValueError("unsupported boot parent")
        if nodes.index(node) in anim.bindings:
            raise ValueError("animated boot cannot host spoiler children")
    elif parent.record.type != 4:
        raise ValueError("unsupported chassis parent")
    return node


def _front_structure(tree: Tree) -> Node:
    candidates = [n for n in tree.root.walk() if n.record.type == 1 and n.record.role == 37]
    if len(candidates) != 1:
        raise ValueError("expected one front structure")
    node = candidates[0]
    r = node.record
    if r.body < 0 or node.collision is None or r.lod_link >= 0 or struct.unpack_from("<H", r.raw, 0x32)[0] != 0xFFFF:
        raise ValueError("expected active variant-independent front structure with collision body")
    if any(
        n is not node and (n.record.uid == r.uid or (n.record.type == 1 and n.record.model == r.model))
        for n in tree.root.walk()
    ):
        raise ValueError("shared front structure part or damage index")
    parent = next(n for n in tree.root.walk() if node in n.children)
    if parent.record.type != 1 or parent.record.role != 38:
        raise ValueError("unsupported front structure parent")
    return node


def _owner(tree: Tree, role: int, anim: panel_animation.Animation) -> Node:
    if role == 124:
        return _spoiler(tree, anim)
    if role == 37:
        return _front_structure(tree)
    if role in (5, 38):
        return _structural_owner(tree, role, anim)
    raise ValueError(f"unsupported panel owner role {role}")


def _child(parent: Node, uid: bytes, *, vmask: int = 0xFFFF) -> Node:
    # Vanilla 160 record 55: type 1, role 0, independent transform and
    # panel data under a hinged or structural part. No body, collision or
    # indexed payload except an optional hinge. Variant mask +0x32 is 0xFFFF
    # (active in all chassis variants) or 0x0000 (hidden at spawn in 0088CD83
    # for FM4 raised pop-up swap panels, #122). Retain the donor's opaque +44..4F tail.
    r = parent.record
    raw = bytearray(r.raw)
    struct.pack_into("<4H", raw, 0x0C, 0, 0, 3, 8)
    raw[0x1A:0x44] = b"\xff" * (0x44 - 0x1A)
    struct.pack_into("<HHHH", raw, 0x28, 0xFF, 0, 0x401, 0xFFFF)
    struct.pack_into("<H", raw, 0x32, vmask)
    struct.pack_into("<H", raw, 0x3C, 0)
    return Node(replace(r, uid=uid, role=0, raw=bytes(raw), slot=0, model=0, hinge=-1, body=-1, collision=-1))


def _hinge(node: Node, group: PanelGroup) -> None:
    # Speed-panel hinge layout of 240 and 242: +X, zero limit and
    # parameter. The clip carries the rotation axis, not this physics row.
    default = struct.pack("<12f", 0, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0)
    node.entries["hinges"] = struct.pack("<3f", *group.pivot) + node.entries.get("hinges", default)[12:]


def _renumber_new_node(
    node: Node,
    next_slot: int,
    next_model: int,
    share_prev: set[Node] | frozenset[Node],
    deferred_hidden: list[Node],
) -> tuple[int, int]:
    r = node.record
    if struct.unpack_from("<H", r.raw, 0x32)[0] == 0:
        node.record = replace(r, slot=next_slot, model=0)
        deferred_hidden.append(node)
        return next_slot + 1, next_model
    if node in share_prev:
        if next_model < 0:
            raise ValueError("shared panel child has no preceding visible model")
        new_model = next_model
    else:
        next_model += 1
        new_model = next_model
    node.record = replace(r, slot=next_slot, model=new_model)
    return next_slot + 1, next_model


def _renumber_with_new(
    tree: Tree,
    new_nodes: set[Node],
    share_prev: set[Node] | frozenset[Node] = frozenset(),
) -> np.ndarray:
    """Renumber type-1 transform slots (+0x34) and panel-data indices (+0x2A) in
    preorder, keeping shared-model groups contiguous and chassis at (0, 0).

    Driver.exe 0088CD89 builds the spawn variant_initial_mask with a 32-bit shift
    (`1u << model`) for records whose vmask (+0x32) is non-zero, and 008E63E0 zeroes
    the upper 32 bits of [vehicle + 0x1300]. 0088CD83 skips vmask == 0 records while
    008A3D6E/008A456B test the full 64-bit snapshot mask. Assign all vmask != 0 models
    first (strictly < 32), then any vmask == 0 new records afterwards (< 64), so no
    visible panel can ever wrap past 31."""
    moved = np.tile(np.arange(256, dtype=np.uint8), (2, 1))
    next_slot = 0
    next_model = -1
    model_map: dict[int, int] = {}
    deferred_hidden: list[Node] = []
    for node in tree.root.walk():
        r = node.record
        if r.type != 1:
            continue
        if node in new_nodes:
            next_slot, next_model = _renumber_new_node(node, next_slot, next_model, share_prev, deferred_hidden)
            continue
        if r.model < 0:
            raise ValueError("invalid panel data index")
        if r.model in model_map:
            new_model = model_map[r.model]
            if new_model != next_model:
                raise ValueError("panel insertion split a shared variant model")
        else:
            next_model += 1
            new_model = next_model
            model_map[r.model] = new_model
        if r.slot >= 0:
            new_slot = next_slot
            next_slot += 1
            moved[0, r.slot] = new_slot
        else:
            new_slot = -1
        moved[1, r.model] = new_model
        node.record = replace(r, slot=new_slot, model=new_model)
    if next_model >= 32:
        raise ValueError("visible panel model exceeds 32-bit variant mask limit")
    for node in deferred_hidden:
        next_model += 1
        node.record = replace(node.record, model=next_model)
    if next_slot > 32 or next_model >= 64 or moved[0, 0] != 0 or moved[1, 0] != 0:
        raise ValueError("independent panel exceeds slot or damage limit")
    return moved


def _bind(
    tree: Tree,
    reused_owners: list[Node],
    targets: list[tuple[Node, PanelGroup]],
) -> bytes:
    # Preserve all existing hinge indices (new hinges were appended at old_count..).
    # Leave old tracks in place, even unbound, so existing descriptor indices and
    # buffers for unrelated kinds do not change.
    data = tree.encode(preserve_indices=True)
    anim = panel_animation.read(data)
    nodes = list(tree.root.walk())
    bindings = anim.bindings.copy()
    for owner in reused_owners:
        previous = bindings.pop(nodes.index(owner), ())
        if any(anim.tracks[i].kind not in (0, 1) for i in previous):
            raise ValueError("unrelated track on spoiler")
    tracks = list(anim.tracks)
    for node, group in targets:
        start = len(tracks)
        tracks.extend(group.tracks)
        bindings[nodes.index(node)] = range(start, len(tracks))
    result = panel_animation.write(data, panel_animation.Animation(tuple(tracks), bindings))
    Tree.decode(result)
    h = upvh.parse(result)
    parents = upvh.parents(h)
    for node, group in targets:
        idx = nodes.index(node)
        if struct.unpack_from("<H", h.records[idx].raw, 0x32)[0] != group.vmask:
            raise ValueError("variant-restricted independent panel")
        i = parents[idx]
        while i is not None:
            if not any(h.records[i].raw[12:16]):  # FUN_0088E310 skips this subtree
                raise ValueError("inactive ancestor of panel")
            if struct.unpack_from("<H", h.records[i].raw, 0x32)[0] != 0xFFFF:
                raise ValueError("variant-restricted ancestor of panel")
            i = parents[i]
    return result


def _child_shares_prev(role: int, role_groups: list[PanelGroup]) -> list[bool]:
    """Per-child flag for whether a new bodyless child shares the preceding visible
    panel-data model (+0x2A) in preorder.

    - Role 124 (spoiler owner, empty or root-bound with only type-17 light children,
      enforced by ``_spoiler``): every bodyless child immediately follows the owner
      in preorder and shares the owner's model index, tying its 64-bit visibility bit
      (008A456B/008A3D6E) and panel-data slot (008A3410) directly to its collision
      owner without consuming extra < 32 bits.
    - Role 5 (boot lid, detachable): bodyless children are inserted immediately after
      any leading type-17 light children of the boot and share the boot's model index
      so boot detachment (0089D8F0 -> 008E5F40 clearing bit ``boot.model``) hides the
      wing in both ``008A3D6E`` (stack loop) and ``008A456B`` (no-stack fast loop,
      where ``008759FA`` never clears ``body == -1`` model bits), consuming 0 extra
      visible model bits.
    - Role 38 (non-detachable chassis) and role 37 (front structure): children sit at
      the end of the owner's children and cannot share its model, so contiguous
      ``vmask != 0`` siblings of the same mode share 1 new bodyless visible model index
      while keeping distinct transform slots and hinges; ``POPUP_SWAP`` ``DOWN``
      (``vmask != 0``) and ``UP`` (``vmask == 0``) stay distinct.
    """
    flags: list[bool] = []
    prev_key: tuple[int, bool] | None = None
    for group in role_groups:
        if group.vmask == 0:
            flags.append(False)
            prev_key = None
            continue
        if role in (124, 5):
            flags.append(True)
            continue
        key = (group.vmask, any(t.kind == panel_animation.POPUP_SWAP for t in group.tracks))
        flags.append(key == prev_key)
        prev_key = key
    return flags


def _split_role_groups(role: int, role_groups: list[PanelGroup]) -> tuple[PanelGroup | None, list[PanelGroup]]:
    """Split a role's groups into `(owner_bound_root, bodyless_children)`.

    - Single group with ``reuse_owner=True`` (role 124): binds directly to owner.
    - Multi-group role 124 with all ``reuse_owner`` equal (legacy default all-True or
      all-False): leaves owner empty and emits all N groups as children (unchanged).
    - Multi-group role 124 with exactly one ``reuse_owner=True`` and N-1 ``False``
      (Option B slot reclamation): binds the root directly to the role-124 owner and
      emits the remaining N-1 descendants as children under it.
    """
    if len(role_groups) == 1 and role_groups[0].reuse_owner:
        return role_groups[0], []
    if role == 124 and len(role_groups) > 1:
        reused = [g for g in role_groups if g.reuse_owner]
        if len(reused) == 1:
            return reused[0], [g for g in role_groups if not g.reuse_owner]
        if 1 < len(reused) < len(role_groups):
            raise ValueError("at most one panel group may reuse the owner")
    return None, role_groups


def _plan_owners(tree: Tree, parts: list[bytes], groups: tuple[PanelGroup, ...], anim: panel_animation.Animation):
    by_role: dict[int, list[PanelGroup]] = {}
    for group in groups:
        by_role.setdefault(group.owner_role, []).append(group)
    plan_roles: list[tuple[int, Node, PanelGroup | None, list[PanelGroup], list[bool]]] = []
    total_children = 0
    total_added_vis_models = 0
    total_added_models = 0
    total_added_hinges = 0
    for role, role_groups in by_role.items():
        owner = _owner(tree, role, anim)
        r = owner.record
        if parts.count(r.uid) != 1 or parts[0] == r.uid:
            raise ValueError(f"unresolved owner part for role {role}")
        root_group, child_groups = _split_role_groups(role, role_groups)
        share_flags = _child_shares_prev(role, child_groups)
        total_children += len(child_groups)
        if root_group is not None:
            total_added_hinges += int(root_group.needs_hinge and r.hinge < 0)
        total_added_hinges += sum(1 for g in child_groups if g.needs_hinge)
        added_vis = sum(1 for g, sh in zip(child_groups, share_flags, strict=True) if g.vmask != 0 and not sh)
        added_hid = sum(1 for g in child_groups if g.vmask == 0)
        total_added_vis_models += added_vis
        total_added_models += added_vis + added_hid
        plan_roles.append((role, owner, root_group, child_groups, share_flags))
    return plan_roles, total_children, total_added_vis_models, total_added_models, total_added_hinges


def allocate(data: bytes, modl: bytes, groups: tuple[PanelGroup, ...], seed: bytes) -> Allocation:
    """Plan in private bytes. No mutations of the vehicle or host caches."""
    from dsfforza.convert.forza2dsf.builder import Builder
    from dsfforza.convert.forza2dsf.entry import add_modl_part

    if not groups or len(seed) != 4:
        raise ValueError("expected panel groups and a four-byte UID seed")
    h = upvh.parse(data)
    anim = panel_animation.read(data)
    tree = Tree.decode(data)
    parts = upvh.modl_part_uids(modl)
    plan_roles, total_children, total_added_vis_models, total_added_models, total_added_hinges = _plan_owners(
        tree, parts, groups, anim
    )

    # Shader c0..95 (32 transforms), 0088CD89 32-bit variant_initial_mask
    # (model < 32 for every vmask != 0 record; 008E63E0 zeroes upper 32 bits),
    # c96..159 (64 panel-data entries), and 32 hinge states at 0089A850.
    max_vis_model = max(
        (x.model for x in h.records if x.type == 1 and upvh.read_variant_mask(x.raw) != 0),
        default=-1,
    )
    if (
        max(x.slot for x in h.records) + total_children >= 32
        or max_vis_model + total_added_vis_models >= 32
        or max(x.model for x in h.records) + total_added_models >= 64
        or h.counts["hinges"] + total_added_hinges > 32
    ):
        raise ValueError("independent panel exceeds slot, damage or hinge limit")

    # Reserve a separate Builder namespace, independent of wheels, calipers and
    # the full and exterior submodel counters. Keep any existing type-17 light
    # children first under each owner (append places new type-1 children after;
    # role 5 inserts right after leading type-17 lights so children share boot's
    # model index contiguously even when the boot already has a type-1 child).
    ids = Builder(seed[:3] + bytes([seed[3] ^ 0x31]))
    new_nodes: set[Node] = set()
    share_prev: set[Node] = set()
    next_hinge = h.counts["hinges"]
    reused_owners: list[Node] = []
    targets: list[tuple[Node, Node, PanelGroup]] = []
    reserved_owner_nodes: list[Node] = []

    for role, owner, root_group, child_groups, share_flags in plan_roles:
        if role == 124:
            reserved_owner_nodes.append(owner)
            reused_owners.append(owner)
        if root_group is not None:
            if owner.record.hinge < 0:
                owner.record = replace(owner.record, hinge=next_hinge)
                next_hinge += 1
            _hinge(owner, root_group)
            targets.append((owner, owner, root_group))
        insert_at = sum(1 for c in owner.children if c.record.type == 17) if role == 5 else len(owner.children)
        for group, share in zip(child_groups, share_flags, strict=True):
            uid = ids.new_uid()
            if uid in parts:
                raise ValueError("duplicate panel part UID")
            modl, _ = add_modl_part(modl, parts.index(owner.record.uid), uid)
            parts = upvh.modl_part_uids(modl)
            child = _child(owner, uid, vmask=group.vmask)
            if group.needs_hinge:
                child.record = replace(child.record, hinge=next_hinge)
                next_hinge += 1
                _hinge(child, group)
            owner.children.insert(insert_at, child)
            insert_at += 1
            new_nodes.add(child)
            if share:
                share_prev.add(child)
            targets.append((owner, child, group))

    moved = (
        _renumber_with_new(tree, new_nodes, share_prev)
        if new_nodes
        else np.tile(np.arange(256, dtype=np.uint8), (2, 1))
    )
    result = _bind(tree, reused_owners, [(node, group) for _, node, group in targets])
    _check_existing(h, upvh.parse(result), moved, {n.record.uid for n in new_nodes})

    def node_pair(node: Node) -> Pair:
        return (max(node.record.slot, 0), node.record.model)

    owners_map: dict[Pair, Pair] = {}
    section_pairs: dict[str, Pair] = {}
    by_pair: dict[Pair, PanelGroup] = {}
    for owner, node, group in targets:
        pair = node_pair(node)
        owners_map[pair] = node_pair(owner)
        by_pair[pair] = group
        section_pairs.update(dict.fromkeys(group.sections, pair))
    reserved = frozenset(node_pair(n) for n in reserved_owner_nodes)
    return Allocation(result, modl, owners_map, reserved, section_pairs, by_pair, moved)


def _check_existing(before: upvh.Hierarchy, after: upvh.Hierarchy, moved: np.ndarray, new_uids: set[bytes]) -> None:
    # Preserve every pre-existing hinge index (gauges, hubs, doors, spoilers)
    # and verify critical pre-read owners match the returned `moved` remap table.
    before_hinges = {
        (r.uid, r.type, r.role, r.hinge) for r in before.records if r.hinge >= 0 and not (r.type == 1 and r.role == 124)
    }
    after_hinges = {
        (r.uid, r.type, r.role, r.hinge)
        for r in after.records
        if r.hinge >= 0 and r.uid not in new_uids and not (r.type == 1 and r.role == 124)
    }
    if before_hinges != after_hinges:
        raise ValueError("panel would reindex an existing hinge")

    def owners(h, *, remap: bool):
        out = []
        for r in h.records:
            if r.type == 1 and r.role in (1, 185, 155, 156, 157, 158):
                slot = int(moved[0, r.slot]) if (remap and r.slot >= 0) else r.slot
                model = int(moved[1, r.model]) if (remap and r.model >= 0) else r.model
                out.append((r.uid, slot, model, r.hinge if r.role in (1, 185) else None))
        return out

    if owners(before, remap=True) != owners(after, remap=False):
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
