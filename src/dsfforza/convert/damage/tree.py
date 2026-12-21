"""The DSF hierarchy and collision: moving subtrees, their fields, collision boxes, compact."""

from __future__ import annotations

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


def move_subtree(data: bytes, index: int, parent: int) -> bytes | None:
    """Move record `index` and its subtree to be a child of record `parent` (UPVH
    records are depth-first with subtree sizes). Every vanilla hierarchy numbers its
    part records' transform slots (+0x34) and panel-data indices (+0x2A) in record
    order, and vertices carry those numbers, so the subtree goes between the new
    parent's children where that order holds; None if there is no such place (a
    mirror moved under a bonnet after it crashed forceOpenPanels, VM run
    vm2-20261029-030631)."""
    if index <= parent < index + upvh_mod.parse(data).records[index].subtree:
        raise ValueError(f"record {parent} is inside record {index}'s subtree")
    h = upvh_mod.parse(data)
    par = _parents(h)
    size = upvh_mod.RECORD_SIZE
    count = h.records[index].subtree
    if any(r.type == 2 for r in h.records[index : index + count]):
        raise ValueError(f"record {index}'s subtree holds a wheel (+0x0C bit 1 isn't kept)")
    raw = [bytearray(r.raw) for r in h.records]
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
    bounds, c = [], pp + 1
    while c < pp + rest_sub[pp]:
        bounds.append(c)
        c += rest_sub[c]
    bounds.append(pp + rest_sub[pp])

    def numbers(records):
        return [
            v
            for r in records
            if struct.unpack_from("<H", r, 0x08)[0] == 1
            for v in [(struct.unpack_from("<h", r, 0x34)[0], struct.unpack_from("<h", r, 0x2A)[0])]
        ]

    mine = numbers(block_raw)

    def fits(b) -> bool:
        before, after = numbers(rest_raw[:b]), numbers(rest_raw[b:])
        return all(
            all(v[a] < m[a] for v in before if v[a] >= 0 for m in mine if m[a] >= 0)
            and all(v[a] > m[a] for v in after if v[a] >= 0 for m in mine if m[a] >= 0)
            for a in (0, 1)
        )

    at = next((b for b in bounds if fits(b)), None)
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
    if final_model is None or next_slot >= 32 or final_model >= 64 or moved[0, 0] != 0 or moved[1, 0] != 0:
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


def _scale_collision(data: bytearray, at: int, scale) -> None:
    """Scale every primitive of one PDL collision model (in its body's frame):
    translation and extents per axis, radius by the largest factor."""
    _size, _nbytes, radius, n = struct.unpack_from("<IIfI", data, at)
    struct.pack_into("<f", data, at + 8, radius * max(scale))
    for k in range(n):
        p = at + 0x10 + k * 0x60
        t = struct.unpack_from("<3f", data, p + 0x30)
        struct.pack_into("<3f", data, p + 0x30, *(t[a] * scale[a] for a in range(3)))
        e = struct.unpack_from("<3f", data, p + 0x50)
        struct.pack_into("<3f", data, p + 0x50, *(e[a] * scale[a] for a in range(3)))


def _map_collision(data: bytearray, at: int, host: Box, forza: Box) -> None:
    """Root hull: primitive centres mapped host box -> Forza box, extents scaled."""
    scale = host.scale_to(forza)
    _size, _nbytes, radius, n = struct.unpack_from("<IIfI", data, at)
    struct.pack_into("<f", data, at + 8, radius * max(scale))
    for k in range(n):
        p = at + 0x10 + k * 0x60
        t = struct.unpack_from("<3f", data, p + 0x30)
        struct.pack_into("<3f", data, p + 0x30, *host.to(forza, t))
        e = struct.unpack_from("<3f", data, p + 0x50)
        struct.pack_into("<3f", data, p + 0x50, *(e[a] * scale[a] for a in range(3)))


def _primitive_bottom(data, p) -> tuple[float, int]:
    """(lowest y of one PDL box primitive's corners, the box axis nearest vertical)."""
    m = struct.unpack_from("<12f", data, p)
    rows = (m[0:3], m[4:7], m[8:11])
    t = struct.unpack_from("<3f", data, p + 0x30)
    e = struct.unpack_from("<3f", data, p + 0x50)
    return t[1] - sum(abs(e[a] * rows[a][1]) for a in range(3)), max(range(3), key=lambda a: abs(rows[a][1]))


def _collision_bottom(data, at: int) -> float:
    """Lowest corner (y) over every primitive of one PDL collision model."""
    n = struct.unpack_from("<I", data, at + 12)[0]
    return min(_primitive_bottom(data, at + 0x10 + k * 0x60)[0] for k in range(n))


def _floor_collision(data: bytearray, at: int, floor: float) -> float:
    """Raise the bottom of every primitive that reaches below `floor` to it, keeping its top:
    the box shrinks and moves up along its most vertical axis. Returns the largest raise.
    The mapped root hull may end no lower than the host's own (mapped onto a low
    race car's sill, the R8 LMS's ended 5 cm above the ground, lower than any vanilla
    hull's 8 cm)."""
    n = struct.unpack_from("<I", data, at + 12)[0]
    most = 0.0
    for k in range(n):
        p = at + 0x10 + k * 0x60
        low, a = _primitive_bottom(data, p)
        if low >= floor - 1e-6:
            continue
        row = struct.unpack_from("<3f", data, p + a * 0x10)
        e = list(struct.unpack_from("<3f", data, p + 0x50))
        half = min((floor - low) / 2 / abs(row[1]), e[a])  # along the axis: half the raise each side
        t = struct.unpack_from("<3f", data, p + 0x30)
        up = 1.0 if row[1] > 0 else -1.0
        struct.pack_into("<3f", data, p + 0x30, *(t[c] + up * half * row[c] for c in range(3)))
        e[a] -= half
        struct.pack_into("<3f", data, p + 0x50, *e)
        most = max(most, floor - low)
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
