"""The DSF hierarchy and collision: moving subtrees, their fields, collision boxes, compact."""

from __future__ import annotations

import itertools
import math
import struct
from dataclasses import replace

import numpy as np

from dsfforza.convert.damage.core import HULL_TRIM, Box
from dsfforza.formats import upvh as upvh_mod
from dsfforza.formats.upvh import (
    parents as _parents,
)
from dsfforza.formats.upvh import (
    read_tree_fields as _read_tree_fields,
)
from dsfforza.formats.upvh import (
    tree_fields as _tree_fields,
)
from dsfforza.formats.upvh_writer import Node, Tree


def _move_in_turn(data: bytes, records: list, parent) -> bytes | None:
    """move_subtree each record (and its subtree) in turn under `parent`, found again
    by type, role, slot and panel-data index after every move; None if one can't go."""

    def find(h, r):
        return next(
            x.index for x in h.records if (x.type, x.role, x.slot, x.model) == (r.type, r.role, r.slot, r.model)
        )

    for r in records:
        h = upvh_mod.parse(data)
        data = move_subtree(data, find(h, r), find(h, parent))
        if data is None:
            return None
    return data


def _child_phase(rec) -> int:
    """Child ordering phase matching upvh_writer._check_node: lights (17), gauges (18), others."""
    kind = struct.unpack_from("<H", rec, 0x08)[0]
    return 0 if kind == 17 else 1 if kind == 18 else 2


def _valid_parent_for(parent_rec, moved_rec) -> bool:
    p_kind, p_role = struct.unpack_from("<HH", parent_rec, 0x08)
    if p_kind in (17, 18):
        return False
    m_kind = struct.unpack_from("<H", moved_rec, 0x08)[0]
    if m_kind == 17 and p_kind != 1:
        return False
    return not (m_kind == 18 and p_role != 185)


def _child_bounds(rest_raw, rest_sub, pp: int, moved_phase: int) -> list[int]:
    children = []
    c = pp + 1
    end = pp + rest_sub[pp]
    while c < end:
        children.append(c)
        c += rest_sub[c]
    phases = [_child_phase(rest_raw[c]) for c in children]
    return [
        children[i] if i < len(children) else end
        for i in range(len(children) + 1)
        if (i == 0 or phases[i - 1] <= moved_phase) and (i == len(children) or moved_phase <= phases[i])
    ]


def _collisions(records) -> list[int]:
    return [c for r in records if (c := struct.unpack_from("<i", r, 0x20)[0]) >= 0]


def _part_numbers(records) -> list[tuple[int, int]]:
    return [
        (struct.unpack_from("<h", r, 0x34)[0], struct.unpack_from("<h", r, 0x2A)[0])
        for r in records
        if struct.unpack_from("<H", r, 0x08)[0] == 1
    ]


def _find_insert_bound(rest_raw, block_raw, bounds: list[int], *, check_pdl: bool) -> int | None:
    mine = _part_numbers(block_raw)
    mine_coll = _collisions(block_raw) if check_pdl else []
    for b in bounds:
        before, after = _part_numbers(rest_raw[:b]), _part_numbers(rest_raw[b:])
        if not all(
            all(v[a] < m[a] for v in before if v[a] >= 0 for m in mine if m[a] >= 0)
            and all(v[a] > m[a] for v in after if v[a] >= 0 for m in mine if m[a] >= 0)
            for a in (0, 1)
        ):
            continue
        if mine_coll:
            before_coll, after_coll = _collisions(rest_raw[:b]), _collisions(rest_raw[b:])
            if (before_coll and before_coll[-1] <= mine_coll[0]) or (after_coll and after_coll[0] >= mine_coll[-1]):
                continue
        return b
    return None


def move_subtree(data: bytes, index: int, parent: int) -> bytes | None:
    """Move record `index` and its subtree to be a child of record `parent` (UPVH
    records are depth-first with subtree sizes). Every vanilla hierarchy numbers its
    part records' transform slots (+0x34) and panel-data indices (+0x2A) in record
    order, and vertices carry those numbers, so the subtree goes between the new
    parent's children where that order holds (and after leading light/gauge
    children, without breaking reverse-record PDL collision offsets); None if
    there is no such place (a mirror moved under a bonnet after it crashed
    forceOpenPanels, VM run vm2-20261029-030631)."""
    if index <= parent < index + upvh_mod.parse(data).records[index].subtree:
        raise ValueError(f"record {parent} is inside record {index}'s subtree")
    h = upvh_mod.parse(data)
    par = _parents(h)
    size = upvh_mod.RECORD_SIZE
    count = h.records[index].subtree
    if any(r.type == 2 for r in h.records[index : index + count]):
        raise ValueError(f"record {index}'s subtree holds a wheel (+0x0C bit 1 isn't kept)")
    raw = [bytearray(r.raw) for r in h.records]
    if not _valid_parent_for(raw[parent], raw[index]):
        return None
    sub = [r.subtree for r in h.records]
    p = par[index]
    while p is not None:
        sub[p] -= count
        p = par[p]
    moved = set(range(index, index + count))
    keep = [i for i in range(len(raw)) if i not in moved]
    where = {old: new for new, old in enumerate(keep)}
    ancestors = []
    p = parent
    while p is not None:
        ancestors.append(where[p])
        p = par[p]
    rest_raw, rest_sub = [raw[i] for i in keep], [sub[i] for i in keep]
    block_raw, block_sub = raw[index : index + count], sub[index : index + count]
    pp = where[parent]
    bounds = _child_bounds(rest_raw, rest_sub, pp, _child_phase(block_raw[0]))
    all_coll = _collisions(raw)
    check_pdl = len(all_coll) >= 2 and all(a > b for a, b in itertools.pairwise(all_coll))
    at = _find_insert_bound(rest_raw, block_raw, bounds, check_pdl=check_pdl)
    if at is None:
        return None
    for a in ancestors:
        rest_sub[a] += count
    new_raw = rest_raw[:at] + block_raw + rest_raw[at:]
    new_sub = rest_sub[:at] + block_sub + rest_sub[at:]
    for r, s in zip(new_raw, new_sub, strict=True):
        struct.pack_into("<H", r, 0x14, s)
    # Fields that follow the tree (_tree_fields) are written again for the new one, on
    # every record that followed them before (a few vanilla exporter quirks stay).
    before = _tree_fields(raw, sub_of=[r.subtree for r in h.records])
    by_id = {id(r): k for k, r in enumerate(raw)}
    for r, fields in zip(new_raw, _tree_fields(new_raw), strict=True):
        if _read_tree_fields(r) == before[by_id[id(r)]]:
            struct.pack_into("<H", r, 0x0C, (struct.unpack_from("<H", r, 0x0C)[0] & ~1) | fields[0])
            struct.pack_into("<HH", r, 0x16, *fields[1:])
    start, end = upvh_mod.HEADER_SIZE, upvh_mod.HEADER_SIZE + len(raw) * size
    return data[:start] + b"".join(bytes(r) for r in new_raw) + data[end:]


def _splits_shared_model(nodes: list[Node]) -> bool:
    """True if two type-1 records sharing one panel-data index are no longer adjacent."""
    seen: set[int] = set()
    last: int | None = None
    for node in nodes:
        if node.record.type != 1:
            continue
        m = node.record.model
        if m != last:
            if m in seen:
                return True
            seen.add(m)
            last = m
    return False


def _best_insert_index(
    tree: Tree,
    src: Node,
    dst: Node,
    orig_pos: dict[Node, int],
    *,
    dst_is_ancestor: bool,
) -> int | None:
    """Valid child index in `dst.children` (after leading lights and gauges) that
    keeps shared-model groups contiguous and crosses the fewest type-1 records."""
    first_other = 0
    while first_other < len(dst.children) and dst.children[first_other].record.type in (17, 18):
        first_other += 1
    src_p = orig_pos[src]
    src_sub = set(src.walk())
    best: tuple[tuple[int, int, int], int] | None = None
    for k in range(first_other, len(dst.children) + 1):
        dst.children.insert(k, src)
        cand = list(tree.root.walk())
        dst.children.pop(k)
        if _splits_shared_model(cand):
            continue
        new_idx = cand.index(src)
        before_src = set(cand[:new_idx])
        crossed = [n for n in cand if n not in src_sub and ((orig_pos[n] < src_p) != (n in before_src))]
        c_type1 = sum(1 for n in crossed if n.record.type == 1)
        c_hinged = sum(1 for n in crossed if n.record.type == 1 and n.record.hinge >= 0)
        score = (c_type1, c_hinged, len(crossed) if dst_is_ancestor else -k)
        if best is None or score < best[0]:
            best = (score, k)
    return best[1] if best is not None else None


def _assign_deferred_models(
    deferred: list[Node], next_model: int, model_map: dict[int, int], moved: np.ndarray
) -> int | None:
    if deferred and next_model >= 32:
        return None
    for node in deferred:
        r = node.record
        if r.model in model_map:
            new_model = model_map[r.model]
        else:
            next_model += 1
            new_model = next_model
            model_map[r.model] = new_model
        moved[1, r.model] = new_model
        node.record = replace(r, model=new_model)
    return next_model


def _renumber_part_nodes(nodes: list[Node]) -> np.ndarray | None:
    """Renumber type-1 transform slots (+0x34) and panel-data indices (+0x2A) in
    preorder. vmask == 0 hidden swap panels take model indices after all vmask != 0
    records (< 32). Returns the 2x256 uint8 remap table, or None on invalid input."""
    moved = np.tile(np.arange(256, dtype=np.uint8), (2, 1))
    next_slot, next_model = 0, -1
    model_map: dict[int, int] = {}
    deferred_hidden: list[Node] = []
    for node in nodes:
        r = node.record
        if r.type != 1:
            continue
        if r.model < 0:
            return None
        new_slot = next_slot if r.slot >= 0 else -1
        if r.slot >= 0:
            moved[0, r.slot] = new_slot
            next_slot += 1
        if struct.unpack_from("<H", r.raw, 0x32)[0] == 0:
            node.record = replace(r, slot=new_slot)
            deferred_hidden.append(node)
            continue
        if r.model in model_map:
            new_model = model_map[r.model]
            if new_model != next_model:
                return None
        else:
            next_model += 1
            new_model = next_model
            model_map[r.model] = new_model
        moved[1, r.model] = new_model
        node.record = replace(r, slot=new_slot, model=new_model)
    final_model = _assign_deferred_models(deferred_hidden, next_model, model_map, moved)
    # Shader arrays g_PanelTransforms[32] and g_v4PerPanelData[64]; chassis stays (0, 0).
    if final_model is None or next_slot > 32 or final_model >= 64 or moved[0, 0] != 0 or moved[1, 0] != 0:
        return None
    return moved


def _is_ancestor(parent_of: dict[Node, Node | None], node: Node, candidate: Node) -> bool:
    anc = parent_of[node]
    while anc is not None:
        if anc is candidate:
            return True
        anc = parent_of[anc]
    return False


def _resolve_moves(tree: Tree, orig_nodes: list[Node], moves: list[tuple[int, int]]) -> list[tuple[Node, Node]] | None:
    resolved: list[tuple[Node, Node]] = []
    for src_idx, dst_idx in moves:
        src, dst = orig_nodes[src_idx], orig_nodes[dst_idx]
        if src is tree.root or src is dst:
            return None
        sub_nodes = list(src.walk())
        if dst in sub_nodes or any(n.record.type == 2 for n in sub_nodes):
            return None
        resolved.append((src, dst))
    return resolved


def move_subtrees_renumber(
    data: bytes,
    moves: list[tuple[int, int]],
) -> tuple[bytes, np.ndarray] | None:
    """Move each `(src_index, dst_parent_index)` subtree under its new parent and
    renumber part transform slots (+0x34) and panel-data indices (+0x2A) in preorder.

    Uses `upvh_writer.Tree` so PDL collision models stay in reverse record order,
    `bodies` (+0x1E) and `mirrors` (+0x27) stay in preorder (plus `lights`/
    `attachments` if carried by a moved subtree), and `+0x0C` / `+0x14` / `+0x16` /
    `+0x18` match the new tree. Hinges, markers, seats, lod_links and wheels keep
    their existing table indices so pre-read cockpit/hub indices remain valid.
    Returns `(new_upvh, moved)` where `moved[0, old_slot] = new_slot` and
    `moved[1, old_model] = new_model`, or None if a move is invalid."""
    if not moves:
        return data, np.tile(np.arange(256, dtype=np.uint8), (2, 1))
    try:
        tree = Tree.decode(data)
    except ValueError:
        return None
    orig_nodes = list(tree.root.walk())
    orig_pos = {n: i for i, n in enumerate(orig_nodes)}
    parent_of: dict[Node, Node | None] = {tree.root: None}
    for node in orig_nodes:
        for child_node in node.children:
            parent_of[child_node] = node

    resolved = _resolve_moves(tree, orig_nodes, moves)
    if resolved is None:
        return None

    reindex: set[str] = {"bodies", "mirrors"}
    for src, dst in resolved:
        dst_is_ancestor = _is_ancestor(parent_of, src, dst)
        old_parent = parent_of[src]
        if old_parent is None:
            return None
        old_parent.children.remove(src)
        for n in src.walk():
            reindex.update(t for t in ("lights", "attachments") if t in n.entries)
        at = _best_insert_index(tree, src, dst, orig_pos, dst_is_ancestor=dst_is_ancestor)
        if at is None:
            return None
        dst.children.insert(at, src)
        parent_of[src] = dst

    moved = _renumber_part_nodes(list(tree.root.walk()))
    if moved is None:
        return None
    try:
        out = tree.encode(reindex=reindex)
        Tree.decode(out)
    except ValueError:
        return None
    return out, moved


def robust_box(points, trim: float = 0.02) -> Box | None:
    """Box over the 2nd to 98th percentile per axis (a few stray triangles
    assigned to a panel don't stretch it)."""
    points = list(points)
    if not points:
        return None
    lo, hi = [], []
    for a in range(3):
        v = sorted(p[a] for p in points)
        k = int(len(v) * trim)
        lo.append(v[k])
        hi.append(v[len(v) - 1 - k])
    return Box(tuple(lo), tuple(hi))


def trimmed_box(points, trim: float = HULL_TRIM) -> Box | None:
    """Box leaving out `trim` of the points at each end per axis (stray vertices)."""
    p = (
        np.asarray(points, dtype=float).reshape(-1, 3)
        if isinstance(points, np.ndarray)
        else np.array(list(points), dtype=float).reshape(-1, 3)
    )
    if not len(p):
        return None
    lo, hi = np.percentile(p, (100 * trim, 100 * (1 - trim)), axis=0)
    return Box(tuple(float(c) for c in lo), tuple(float(c) for c in hi))


# PDL primitive shape types at +0x44 u8 (Driver.exe 00BD1E00 / 00BD4340).
PDL_SHAPE_BOX = 0
PDL_SHAPE_CYLINDER = 1  # local Y axis: +0x50 half-length, +0x54 radius (00BD44D6..00BD4542)
PDL_SHAPE_SPHERE = 2  # +0x50 radius (00BD4578..00BD45C9)

# PDL primitive collision bitflags at +0x46 u16 (Driver.exe 00BD1E50 / 00BD2090).
PDL_FLAG_DISABLED = 0x0001  # skipped in raycast/prim/world (00BCC3D8, 00BE90CF, 00BF9E87)
PDL_FLAG_NO_STATIC = 0x0002  # ignores static world & static bodies (00BF9E94, 00BE90FC)
PDL_FLAG_TRAILER_WALL = 0x0004  # drive-in trailer wall check (0089590B -> 00895C15)
PDL_FLAG_TRAILER_GUARD = 0x0008  # trailer under-run normal clamp (0089591A -> 00895F1B)
# Standard car panel/body box +0x44 u32: shape 0 (box), material 0x09 (Car), flags 0.
PDL_CAR_BOX_FLAGS = 0x00000900

# UPVH rigid-body mass formula (Driver.exe 0089B3BB -> 00BD1440; confirmed-static across
# 3,462/3,462 vanilla bodies — 2,838 panels + 624 wheels — to 0.0000% float32 error):
#   mass = max(BODY_MIN_MASS, BODY_DENSITY * sum(active primitive volumes)).
BODY_DENSITY = 20.0  # kg/m^3 uniform collision-volume density
BODY_MIN_MASS = 5.0  # kg minimum rigid-body mass floor

# Panel roles whose vanilla body frame R_body tilts around car X (pitch only: 119/140 bonnets,
# 110/133 boots, 190/358 glass; 100% of tilted vanilla instances are pure X-axis rotations).
TILTED_PANEL_ROLES = frozenset({4, 5, 8})

# Confirmed-static UPVH hinge (+0x20 limit [rad], +0x24 spring stiffness k [N*m/rad])
# defaults from Driver.exe 0089AAE0 / 0089A8E0 / 0089D0D6 / 0089D10D / 00C1E11A and the
# 150-car vanilla fleet (2,565+/2,616 hinges; research/damage.md):
# - Bonnet/boot/default upper limit: 0.18*pi = 0.56548667 rad (+32.4 deg; 0x00E39FAC),
#   swinging from lo = -0.245*pi = -0.7696902 rad (-44.1 deg) -> 76.5 deg arc.
# - Doors (31, 32, 52..57): limit = 0.0 (closed stop) so doors swing strictly outward
#   across [-0.76969, 0.0] (-44.1 deg) with k = 0.0 (free-swinging; 0089A969).
# - Front wings (33, 34): limit = 0.0, k = 0.0 (swings across [-0.07854, 0.0], 4.5 deg).
# - Bumpers (35, 36): limit = 0.04*pi = 0.12566371 rad (+7.2 deg; 0x00E2E7E4), k = 4000.0.
# - Misc (0): limit = -0.2*pi = -0.62831855 rad (-36.0 deg; 0x00E39FB0), k = 20.0.
HINGE_DEFAULT_LIMIT = 0.18 * math.pi  # 0.56548667 rad (0x00E39FAC)
HINGE_ROLE_DEFAULTS: dict[int, tuple[float, float]] = {
    0: (-0.2 * math.pi, 20.0),
    4: (HINGE_DEFAULT_LIMIT, 24.0),
    5: (HINGE_DEFAULT_LIMIT, 15.0),
    31: (0.0, 0.0),
    32: (0.0, 0.0),
    33: (0.0, 0.0),
    34: (0.0, 0.0),
    35: (0.04 * math.pi, 4000.0),
    36: (0.04 * math.pi, 4000.0),
    52: (0.0, 0.0),
    53: (0.0, 0.0),
    54: (0.0, 0.0),
    55: (0.0, 0.0),
    56: (0.0, 0.0),
    57: (0.0, 0.0),
}


def hinge_defaults(role: int, *, record_type: int = 1) -> tuple[float, float]:
    """Confirmed-static default `(limit, param)` for a UPVH hinge entry (Driver.exe
    0089AAE0 / 0089A8E0). Wheels (type 2) store `(0.0, 0.0)`; other non-listed
    type-1 roles default to `(0.18*pi, 0.0)` matching 0x00E39FAC and 0089AA40."""
    if record_type != 1:
        return (0.0, 0.0)
    return HINGE_ROLE_DEFAULTS.get(role, (HINGE_DEFAULT_LIMIT, 0.0))


def _active_primitives(data, at: int) -> range:
    """Indices of active collision primitives in one PDL model (Driver.exe 00BD1E90).
    Model +0x0C is a u8 primitive count; compounds (count > 1) store an aggregate
    AABB in primitive 0 and collide only with primitives 1..count-1."""
    n = data[at + 12]
    return range(1, n) if n > 1 else range(n)


def _shape_half_extents(data, p: int) -> tuple[float, float, float]:
    """Local half-extents of one PDL primitive's AABB (Driver.exe 00BD4340)."""
    shape = data[p + 0x44]
    e0, e1, e2 = struct.unpack_from("<3f", data, p + 0x50)
    if shape == PDL_SHAPE_BOX:
        return (e0, e1, e2)
    if shape == PDL_SHAPE_CYLINDER:
        return (e1, e0, e1)
    if shape == PDL_SHAPE_SPHERE:
        return (e0, e0, e0)
    raise ValueError(f"unsupported PDL primitive shape type {shape}")


def _primitive_aabb(data, p: int, body_rot: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """World/car-aligned AABB (lo, hi) of one PDL primitive (Driver.exe 00BD4340).
    When `body_rot` (UPVH bodies +0x00, car-to-body 3x3 rotation) is supplied, the
    primitive is rotated back to car space via `body_rot.T` before projection."""
    mat = np.array(struct.unpack_from("<16f", data, p), dtype=float).reshape(4, 4)
    rot, pos = mat[:3, :3], mat[3, :3]
    if body_rot is not None:
        rot = rot @ body_rot.T
        pos = pos @ body_rot.T
    half = np.array(_shape_half_extents(data, p), dtype=float) @ np.abs(rot)
    return pos - half, pos + half


def rebuild_pdl_bounds(data: bytearray, at: int, body_rot: np.ndarray | None = None) -> None:
    """Recompute a PDL model's compound aggregate primitive 0 (when count > 1) and
    bounding radius at +8 using Driver.exe 00BD4340 / 00BD4C10 / 00BD5200.

    Vanilla UPVH builds every PDL model in car space, runs 00BD5200 there, and then
    multiplies all primitives (including prim 0) into the body's local frame by
    `body_rot` (verified across 3,612/3,612 vanilla models to <= 1.25 um and all
    151/151 vanilla compound prim 0 boxes; research/pdl.md). Panel PDLs are never
    recomputed on load (0088C820 runs only on the root), while 008809F0 reads
    panel radius (+8) for impact hit-sphere gating and 00C007D0 reads prim 0 for
    detached-panel (actor type 0x65) broadphase AABBs."""
    active = _active_primitives(data, at)
    if not active:
        return
    boxes = [_primitive_aabb(data, at + 0x10 + k * 0x60, body_rot) for k in active]
    lo = np.min([b[0] for b in boxes], axis=0)
    hi = np.max([b[1] for b in boxes], axis=0)
    mid_car = (lo + hi) * 0.5
    half_car = (hi - lo) * 0.5
    if data[at + 12] > 1:
        r0 = body_rot if body_rot is not None else np.eye(3)
        t0 = mid_car @ body_rot if body_rot is not None else mid_car
        mat0 = (
            float(r0[0, 0]),
            float(r0[0, 1]),
            float(r0[0, 2]),
            0.0,
            float(r0[1, 0]),
            float(r0[1, 1]),
            float(r0[1, 2]),
            0.0,
            float(r0[2, 0]),
            float(r0[2, 1]),
            float(r0[2, 2]),
            0.0,
            float(t0[0]),
            float(t0[1]),
            float(t0[2]),
            1.0,
        )
        p0 = at + 0x10
        struct.pack_into("<16f", data, p0, *mat0)
        struct.pack_into("<4f", data, p0 + 0x50, float(half_car[0]), float(half_car[1]), float(half_car[2]), 0.0)
    struct.pack_into("<f", data, at + 8, float(np.linalg.norm(half_car)))


def pdl_volume(data, at: int) -> float | None:
    """Total collision volume (m^3) over active primitives of one PDL model
    (Driver.exe 00BD1E90 / 00BD4340). Returns None on empty/negative extents."""
    active = _active_primitives(data, at)
    if not active:
        return None
    total = 0.0
    for k in active:
        p = at + 0x10 + k * 0x60
        shape = data[p + 0x44]
        e0, e1, e2 = struct.unpack_from("<3f", data, p + 0x50)
        if shape == PDL_SHAPE_BOX:
            if e0 < 0.0 or e1 < 0.0 or e2 < 0.0:
                return None
            total += 8.0 * e0 * e1 * e2
        elif shape == PDL_SHAPE_CYLINDER:
            if e0 < 0.0 or e1 < 0.0:
                return None
            total += 2.0 * math.pi * e1 * e1 * e0
        elif shape == PDL_SHAPE_SPHERE:
            if e0 < 0.0:
                return None
            total += (4.0 / 3.0) * math.pi * (e0**3)
        else:
            return None
    return total if math.isfinite(total) else None


def panel_body_mass(data, at: int) -> float | None:
    """Exact UPVH rigid-body mass `max(5.0, 20.0 * sum(V_active))` in kg.
    Verified on all 3,462/3,462 vanilla bodies (2,838 panels + 624 wheels)
    to 0.0000% relative error (research/damage.md)."""
    vol = pdl_volume(data, at)
    if vol is None:
        return None
    return max(BODY_MIN_MASS, BODY_DENSITY * vol)


def _valid_f32_inertia(vals: tuple[float, float, float]) -> bool:
    """True when every inertia component packs to a strictly positive finite float32
    whose float32 reciprocal (`Driver.exe 00BD1B70` unchecked `divss 1.0f / I_a`) is
    also finite."""
    with np.errstate(over="ignore", under="ignore", divide="ignore", invalid="ignore"):
        for v in vals:
            if not math.isfinite(v) or v <= 0.0:
                return False
            f32 = np.float32(v)
            if not np.isfinite(f32) or f32 <= np.float32(0.0) or not np.isfinite(np.float32(1.0) / f32):
                return False
    return True


def panel_box_inertia(data, at: int, mass: float) -> tuple[float, float, float] | None:
    """Exact solid-cuboid principal inertia in the body frame for a single-box PDL
    model: diag(R_prim^T * diag(m/3 * (ej^2 + ek^2)) * R_prim). Verified on all
    2,738/2,738 vanilla single-box panels to < 2%, including flat zero-thickness
    glass panes where one half-extent is 0 (research/pdl.md)."""
    if not math.isfinite(mass) or mass <= 0.0 or data[at + 12] != 1:
        return None
    p = at + 0x10
    if data[p + 0x44] != PDL_SHAPE_BOX:
        return None
    ex, ey, ez = struct.unpack_from("<3f", data, p + 0x50)
    if (
        not (math.isfinite(ex) and math.isfinite(ey) and math.isfinite(ez))
        or ex < 0.0
        or ey < 0.0
        or ez < 0.0
        or (ex > 0.0) + (ey > 0.0) + (ez > 0.0) < 2
    ):
        return None
    r = np.array(struct.unpack_from("<12f", data, p), dtype=float).reshape(3, 4)[:, :3]
    if not np.all(np.isfinite(r)):
        return None
    c = mass / 3.0
    i_local = np.diag([c * (ey * ey + ez * ez), c * (ex * ex + ez * ez), c * (ex * ex + ey * ey)])
    i_body = r.T @ i_local @ r
    vals = (float(i_body[0, 0]), float(i_body[1, 1]), float(i_body[2, 2]))
    return vals if _valid_f32_inertia(vals) else None


def _convex_hull_2d(pts: np.ndarray) -> np.ndarray:
    """Andrew's monotone chain 2D convex hull over an (N, 2) float array."""
    uniq = np.unique(pts, axis=0)
    if len(uniq) < 3:
        return uniq

    def _cross(o, a, b) -> float:
        return float((a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]))

    lower: list[np.ndarray] = []
    for p in uniq:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0.0:
            lower.pop()
        lower.append(p)
    upper: list[np.ndarray] = []
    for p in reversed(uniq):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0.0:
            upper.pop()
        upper.append(p)
    return np.asarray(lower[:-1] + upper[:-1], dtype=float)


def pure_x_obb(points) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Minimum-area 2D OBB in the car YZ plane extruded along X (`|pitch| <= 45 deg`).

    Matches vanilla's pure-X body frame convention (`body = car @ R_body + pos_body`,
    with `R_body = [[1, 0, 0], [0, cos t, sin t], [0, -sin t, cos t]]`), where all
    119/119 tilted bonnets, 110/110 tilted boots, and 190/190 tilted glass panels
    use pure X-axis rotations within [-45, +45] deg (research/pdl.md).
    Returns `(R_body (3x3), center_car (3,), half_extents (3,))`."""
    p = np.asarray(points, dtype=float).reshape(-1, 3)
    hull = _convex_hull_2d(p[:, 1:3])
    best_theta = 0.0
    if len(hull) >= 2:
        edges = np.roll(hull, -1, axis=0) - hull
        best_area = math.inf
        quarter_pi = math.pi * 0.25 + 1e-9
        two_pi = 2.0 * math.pi
        for dy, dz in edges.tolist():
            if dy == 0.0 and dz == 0.0:
                continue
            ang = math.atan2(dy, dz)
            for shift in (0.0, math.pi * 0.5, -math.pi * 0.5, math.pi):
                t = (ang + shift + math.pi) % two_pi - math.pi
                if abs(t) > quarter_pi:
                    continue
                c, s = math.cos(t), math.sin(t)
                u = hull[:, 0] * c - hull[:, 1] * s
                v = hull[:, 0] * s + hull[:, 1] * c
                area = float((u.max() - u.min()) * (v.max() - v.min()))
                if area < best_area:
                    best_area = area
                    best_theta = t
    c, s = math.cos(best_theta), math.sin(best_theta)
    r_body = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]], dtype=float)
    rot_p = p @ r_body
    lo, hi = rot_p.min(axis=0), rot_p.max(axis=0)
    mid_body = (lo + hi) * 0.5
    ext = (hi - lo) * 0.5
    scale = float(np.max(np.abs(rot_p)))
    if math.isfinite(scale):
        ext = np.where(ext <= 1e-12 * max(1.0, scale), 0.0, ext)
    return r_body, mid_body @ r_body.T, ext


def panel_box_from_points(points, *, tilted: bool = False) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Host-free single-box panel OBB/AABB directly from intact car-space panel
    vertices. Uses pure-X min-area YZ OBB when `tilted=True` (`TILTED_PANEL_ROLES`)
    and exact car-aligned AABB otherwise. Returns `(R_body, center_car, half_extents)`."""
    p = (
        np.asarray(points, dtype=float).reshape(-1, 3)
        if isinstance(points, np.ndarray)
        else np.array(list(points), dtype=float).reshape(-1, 3)
    )
    if not len(p):
        return None
    if tilted:
        return pure_x_obb(p)
    lo, hi = p.min(axis=0), p.max(axis=0)
    return np.eye(3, dtype=float), (lo + hi) * 0.5, (hi - lo) * 0.5


def _validated_single_box(
    box: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> tuple[np.ndarray, np.ndarray, tuple[float, float, float], float, tuple[float, float, float]] | None:
    """Validate `(R_body, center_car, half_extents)` and precompute float32-safe
    `(r32, pos32, (ex, ey, ez), mass, inertia)` before mutating any UPVH buffer."""
    r_arr = np.asarray(box[0], dtype=float)
    c_arr = np.asarray(box[1], dtype=float)
    e_arr = np.asarray(box[2], dtype=float)
    if (
        r_arr.shape != (3, 3)
        or c_arr.shape != (3,)
        or e_arr.shape != (3,)
        or not (np.all(np.isfinite(r_arr)) and np.all(np.isfinite(c_arr)) and np.all(np.isfinite(e_arr)))
    ):
        return None
    with np.errstate(over="ignore", under="ignore"):
        r32 = np.asarray(r_arr, dtype=np.float32)
        pos32 = np.asarray(-(c_arr @ r_arr), dtype=np.float32)
        e32 = np.asarray(e_arr, dtype=np.float32)
    if not (np.all(np.isfinite(r32)) and np.all(np.isfinite(pos32)) and np.all(np.isfinite(e32))):
        return None
    ex, ey, ez = (float(e32[0]), float(e32[1]), float(e32[2]))
    if ex < 0.0 or ey < 0.0 or ez < 0.0 or (ex > 0.0) + (ey > 0.0) + (ez > 0.0) < 2:
        return None
    mass = max(BODY_MIN_MASS, BODY_DENSITY * (8.0 * ex * ey * ez))
    with np.errstate(over="ignore", under="ignore"):
        mass_ok = math.isfinite(mass) and bool(np.isfinite(np.float32(mass)))
    if not mass_ok:
        return None
    c = mass / 3.0
    inertia = (
        float(c * (ey * ey + ez * ez)),
        float(c * (ex * ex + ez * ez)),
        float(c * (ex * ex + ey * ey)),
    )
    if not _valid_f32_inertia(inertia):
        return None
    return r32, pos32, (ex, ey, ez), mass, inertia


def write_single_box_panel(
    out: bytearray,
    body_at: int,
    coll_at: int,
    box: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> tuple[float, tuple[float, float, float]] | None:
    """Write a host-free single-box panel rigid body (`bodies +0x00..+0x4F`) and PDL
    collision model (`+0x08` radius, prim 0 identity frame + half-extents) directly
    from `(R_body, center_car, half_extents)`.

    Matches vanilla's exact invariants: `t_prim == 0` and `R_prim == I` (2,832/2,832
    vanilla single-box panels), `bodies +0x30 = -(center_car @ R_body)`, `00BD5200`
    car-space bounding radius, `mass = max(5.0, 20.0 * 8*ex*ey*ez)` (3,462/3,462),
    and solid-cuboid principal inertia (2,738/2,738). Validates all inputs and
    float32 mass/inertia before mutating `out`; returns `(mass, inertia)` or None
    leaving `out` untouched."""
    if out[coll_at + 12] != 1 or out[coll_at + 0x10 + 0x44] != PDL_SHAPE_BOX:
        return None
    checked = _validated_single_box(box)
    if checked is None:
        return None
    r32, pos32, (ex, ey, ez), mass, inertia = checked
    struct.pack_into(
        "<16f",
        out,
        body_at,
        float(r32[0, 0]),
        float(r32[0, 1]),
        float(r32[0, 2]),
        0.0,
        float(r32[1, 0]),
        float(r32[1, 1]),
        float(r32[1, 2]),
        0.0,
        float(r32[2, 0]),
        float(r32[2, 1]),
        float(r32[2, 2]),
        0.0,
        float(pos32[0]),
        float(pos32[1]),
        float(pos32[2]),
        1.0,
    )
    p0 = coll_at + 0x10
    struct.pack_into(
        "<16f",
        out,
        p0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
    )
    struct.pack_into("<4f", out, p0 + 0x50, ex, ey, ez, 0.0)
    rebuild_pdl_bounds(out, coll_at, body_rot=r32.astype(float))
    struct.pack_into("<4f", out, body_at + 0x40, *inertia, mass)
    return mass, inertia


def _scale_collision(data: bytearray, at: int, scale, body_rot: np.ndarray | None = None) -> None:
    """Scale active primitives of one PDL collision model (in its body's frame)
    and rebuild compound prim 0 and bounding radius via Driver.exe 00BD5200."""
    for k in _active_primitives(data, at):
        p = at + 0x10 + k * 0x60
        t = struct.unpack_from("<3f", data, p + 0x30)
        struct.pack_into("<3f", data, p + 0x30, *(t[a] * scale[a] for a in range(3)))
        e = struct.unpack_from("<3f", data, p + 0x50)
        struct.pack_into("<3f", data, p + 0x50, *(e[a] * scale[a] for a in range(3)))
    rebuild_pdl_bounds(data, at, body_rot=body_rot)


def _map_collision(data: bytearray, at: int, host: Box, forza: Box) -> None:
    """Root hull: map active primitive centres host box -> Forza box, scale extents,
    and rebuild compound prim 0 and bounding radius via Driver.exe 00BD5200."""
    scale = host.scale_to(forza)
    for k in _active_primitives(data, at):
        p = at + 0x10 + k * 0x60
        t = struct.unpack_from("<3f", data, p + 0x30)
        struct.pack_into("<3f", data, p + 0x30, *host.to(forza, t))
        e = struct.unpack_from("<3f", data, p + 0x50)
        struct.pack_into("<3f", data, p + 0x50, *(e[a] * scale[a] for a in range(3)))
    rebuild_pdl_bounds(data, at)


def _primitive_bottom(data, p) -> tuple[float, int]:
    """(lowest y of one PDL primitive's AABB, the primitive axis nearest vertical)."""
    m = struct.unpack_from("<12f", data, p)
    rows = (m[0:3], m[4:7], m[8:11])
    t = struct.unpack_from("<3f", data, p + 0x30)
    e = _shape_half_extents(data, p)
    return t[1] - sum(abs(e[a] * rows[a][1]) for a in range(3)), max(range(3), key=lambda a: abs(rows[a][1]))


def _solid_primitives(data, at: int) -> list[int]:
    """Active primitive indices that collide with the static world (excluding
    +0x46 bit 1 / PDL_FLAG_NO_STATIC trailer ramps/floors; 00BF9E94)."""
    active = list(_active_primitives(data, at))
    solid = [
        k for k in active if not (struct.unpack_from("<H", data, at + 0x10 + k * 0x60 + 0x46)[0] & PDL_FLAG_NO_STATIC)
    ]
    return solid or active


def _collision_bottom(data, at: int) -> float:
    """Lowest corner (y) over active static-colliding primitives of one PDL model."""
    return min(_primitive_bottom(data, at + 0x10 + k * 0x60)[0] for k in _solid_primitives(data, at))


def _floor_collision(data: bytearray, at: int, floor: float) -> float:
    """Raise the bottom of every active static-colliding primitive that reaches
    below `floor` to it, keeping its top (boxes shrink and move up along their
    most vertical axis; cylinders/spheres shift up), then rebuild prim 0 and
    bounding radius via 00BD5200. Returns the largest raise.
    The mapped root hull may end no lower than the host's own (mapped onto a low
    race car's sill, the R8 LMS's ended 5 cm above the ground, lower than any
    vanilla solid hull's 11.9 cm clearance)."""
    most = 0.0
    for k in _solid_primitives(data, at):
        p = at + 0x10 + k * 0x60
        low, a = _primitive_bottom(data, p)
        if low >= floor - 1e-6:
            continue
        t = struct.unpack_from("<3f", data, p + 0x30)
        if data[p + 0x44] == PDL_SHAPE_BOX:
            row = struct.unpack_from("<3f", data, p + a * 0x10)
            e = list(struct.unpack_from("<3f", data, p + 0x50))
            half = min((floor - low) / 2 / abs(row[1]), e[a])  # along the axis: half the raise each side
            up = 1.0 if row[1] > 0 else -1.0
            struct.pack_into("<3f", data, p + 0x30, *(t[c] + up * half * row[c] for c in range(3)))
            e[a] -= half
            struct.pack_into("<3f", data, p + 0x50, *e)
        else:
            struct.pack_into("<3f", data, p + 0x30, t[0], t[1] + (floor - low), t[2])
        most = max(most, floor - low)
    if most > 0.0:
        rebuild_pdl_bounds(data, at)
    return most


def compact(builder, keep: list) -> None:
    """Keep only `keep` submodels in a forza2dsf.Builder and rebuild its index list."""
    indices = []
    for s in keep:
        seg = builder.indices[s.first_index : s.first_index + s.index_count]
        s.first_index = len(indices)
        indices.extend(seg)
    builder.indices = indices
    builder.subs = list(keep)
