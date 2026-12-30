"""Keep each Xbox side pane on one DSF transform and crack state (#1323), and bind
lid-embedded `glassT`/`lexanT` components to their opening lid panel (#1342)."""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.core import DOORS, POSITION_UNITS, Box
from dsfforza.convert.damage.host import section_rule
from dsfforza.convert.damage.parts import part_components
from dsfforza.convert.glass import _SIDE_SECTIONS
from dsfforza.formats import upvh

_LID_ROLES = (("hood", 4), ("trunk", 5))
_OPAQUE_GLASS = frozenset({"black_glass", "black_glass_breakable"})


def _is_glazing(material: str) -> bool:
    return fm.classify(material)[0] == fm.GLASS or fm.technique_source(material) in _OPAQUE_GLASS


def _packed_tri_edges(triangles):
    """Undirected packed 4096-grid edge lists per triangle; degenerate triangles yield []."""
    keys = []
    for triangle in np.rint(triangles * POSITION_UNITS).astype(np.int64).tolist():
        corners = sorted(set(map(tuple, triangle)))
        keys.append(list(combinations(corners, 2)) if len(corners) == 3 else [])
    return keys


def _panes(triangles):
    """A shared edge joins a pane, a shared corner does not. DSF projects one UV frame
    per named section, so a duplicate Forza index at a texture seam is immaterial.
    """
    panes = defaultdict(list)
    for i, group in enumerate(part_components(_packed_tri_edges(triangles))):
        panes[group].append(i)
    return panes.values()


def _areas(tris):
    a, b, c = tris.transpose(1, 0, 2)
    return np.linalg.norm(np.cross(b - a, c - a), axis=1)


def _inside_z(tris, lo, hi):
    return lo <= tris[:, :, 2].min() and tris[:, :, 2].max() <= hi


def _owner(tris, labels, boxes, chassis):
    """Resolve the panel for one connected glazing or opaque-insert surface."""
    if len(set(labels)) == 1:
        return labels[0]
    areas = _areas(tris)
    if not areas.sum():
        return None
    x, _, z = np.average(tris.mean(axis=1), axis=0, weights=areas)
    votes = Counter()
    for pair, area in zip(labels, areas, strict=True):
        votes[pair] += area
    # A coarse body may have lost its front shut line, leaving only rear
    # door and chassis votes. Use the actual swinging doors at the finest
    # LOD, preferring existing votes where more than one skin spans Z.
    candidates = [pair for pair, box in boxes.items() if x * box.centre[0] > 0 and box.lo[2] <= z <= box.hi[2]]
    if candidates:
        return max(candidates, key=votes.__getitem__)
    return chassis if chassis in votes else votes.most_common(1)[0][0]


def _windows(plan, section, lod, pool_cache, sizes):
    refs, chunks, clear = [], [], []
    for sub in section.subsections:
        if sub.lod != lod:
            continue
        glass = fm.classify(sub.material)[0] == fm.GLASS
        if not glass and fm.technique_source(sub.material) not in _OPAQUE_GLASS:
            continue
        _, pool = plan._get_placed_pool(section, sub, pool_cache, plan.place.dy, plan.place.dz)
        indices = sub.tri_array()
        chunks.append(pool[1][indices])
        sizes[id(sub)] = len(indices)
        refs.extend((id(sub), k) for k in range(len(indices)))
        clear.extend([glass] * len(indices))
    if not refs:
        return
    triangles = np.concatenate(chunks)
    for indices in _panes(triangles):
        # Keep the frit out of the glass area vote when a clear pane shares an
        # edge; resolve disconnected opaque inserts on their own triangles (#1330).
        pane = [i for i in indices if clear[i]]
        vote = pane or indices
        yield bool(pane), triangles[vote], triangles[indices], [refs[i] for i in vote], [refs[i] for i in indices]


def _trim_components(plan, section, lod, pool_cache, sizes):
    """Yield `(tris, edge_set, refs)` per packed-edge connected component of non-glass trim
    subsections in a side-window section (#1379)."""
    refs, chunks = [], []
    for sub in section.subsections:
        if sub.lod != lod or _is_glazing(sub.material):
            continue
        indices = sub.tri_array()
        if not len(indices):
            continue
        _, pool = plan._get_placed_pool(section, sub, pool_cache, plan.place.dy, plan.place.dz)
        chunks.append(pool[1][indices])
        sizes[id(sub)] = len(indices)
        refs.extend((id(sub), k) for k in range(len(indices)))
    if not refs:
        return
    triangles = np.concatenate(chunks)
    edge_keys = _packed_tri_edges(triangles)
    comps = defaultdict(list)
    for i, group in enumerate(part_components(edge_keys)):
        comps[group].append(i)
    for indices in comps.values():
        yield triangles[indices], {e for i in indices for e in edge_keys[i]}, [refs[i] for i in indices]


def _glazing_surfaces_and_edges(plan, windows, lod, pool_cache, assigned):
    """Collect resolved clear-containing and opaque-only glazing assemblies and their
    per-section packed edges at `lod`."""
    clear_asm, opaque_asm = [], []
    clear_edges: dict[str, dict] = defaultdict(lambda: defaultdict(set))
    opaque_edges: dict[str, dict] = defaultdict(lambda: defaultdict(set))
    for section in windows:
        for has_clear, _, whole, vote_refs, _ in _windows(plan, section, lod, pool_cache, {}):
            pair = assigned[vote_refs[0]]
            edges_map = clear_edges[section.name] if has_clear else opaque_edges[section.name]
            (clear_asm if has_clear else opaque_asm).append((whole, pair))
            for tri_edges in _packed_tri_edges(whole):
                for edge in tri_edges:
                    edges_map[edge].add(pair)
    return clear_asm, opaque_asm, clear_edges, opaque_edges


def _finest_trim_surfaces(plan, windows, finest, pool_cache, assigned):
    """Collect resolved nonzero-area trim components at `finest` for coarse-LOD projection."""
    surfaces = []
    for section in windows:
        for tris, _, refs in _trim_components(plan, section, finest, pool_cache, {}):
            if not _areas(tris).sum():
                continue
            owners = {assigned[ref] for ref in refs}
            if len(owners) == 1:
                surfaces.append((tris, next(iter(owners))))
    return surfaces


def _hingeless_door(plan, pair, boxes) -> bool:
    return not plan._host_free_mesh and pair in plan.swinging and pair not in boxes


def _project_allowed(tris, surface_groups, plan, boxes):
    if not (plan._host_free_mesh or boxes):
        return None
    for surfaces in surface_groups:
        if not surfaces:
            continue
        owner = _projected_owner(tris, surfaces)
        if owner == plan.chassis or owner in boxes:
            return owner
    return None


def _edge_owner(comp_edges, edge_map, plan, boxes):
    hits = {pair for edge in comp_edges for pair in edge_map.get(edge, ())}
    if len(hits) != 1:
        return None
    cand = next(iter(hits))
    return None if _hingeless_door(plan, cand, boxes) else cand


def _resolve_trim_glazing(
    tris, comp_edges, sec_clear_edges, sec_opaque_edges, clear_groups, opaque_groups, plan, boxes
):
    """Resolve a trim component against clear-containing glazing first, then opaque-only glazing."""
    owner = _edge_owner(comp_edges, sec_clear_edges, plan, boxes)
    if owner is not None:
        return owner
    owner = _project_allowed(tris, clear_groups, plan, boxes)
    if owner is not None:
        return owner
    owner = _edge_owner(comp_edges, sec_opaque_edges, plan, boxes)
    if owner is not None:
        return owner
    return _project_allowed(tris, opaque_groups, plan, boxes)


def _resolve_trim_disconnected(tris, labels, trim_groups, plan, boxes, supported, carried):
    """Resolve trim that neither shares edges with nor projects onto glazing."""
    owner = _project_allowed(tris, trim_groups, plan, boxes)
    if owner is not None:
        return owner
    if len(set(labels)) <= 1:
        return None
    pair = _owner(tris, labels, boxes, plan.chassis)
    if pair is None:
        return None
    if _hingeless_door(plan, pair, boxes):
        pair = plan.chassis
    area = _areas(tris).sum()
    if pair in boxes and plan.chassis in labels and supported[pair] > area and not _inside_z(tris, *carried[pair]):
        pair = plan.chassis
    return pair


def _bind_side_trim(
    plan, windows, lod, finest, pool_cache, out, per_section, boxes, supported, carried, fine_assigned, skip_subs
):
    """Consolidate connected non-glass trim components in `_SIDE_SECTIONS` onto their glazing
    pane's panel (or resolved trim / area-centroid panel when disconnected) (#1379)."""
    cur_clear, cur_opaque, clear_edges, opaque_edges = _glazing_surfaces_and_edges(plan, windows, lod, pool_cache, out)
    fine_clear, fine_opaque, fine_trim = [], [], []
    if fine_assigned is not None:
        fine_clear, fine_opaque, _, _ = _glazing_surfaces_and_edges(plan, windows, finest, pool_cache, fine_assigned)
        fine_trim = _finest_trim_surfaces(plan, windows, finest, pool_cache, fine_assigned)
    clear_groups = (cur_clear, fine_clear)
    opaque_groups = (cur_opaque, fine_opaque)
    sizes = {}
    for section in windows:
        resolved_sec_trim, unresolved = [], []
        for tris, comp_edges, refs in _trim_components(plan, section, lod, pool_cache, sizes):
            if not _areas(tris).sum():
                continue
            if skip_subs and all(sid in skip_subs for sid, _ in refs):
                owners = {out[ref] for ref in refs}
                if len(owners) == 1:
                    resolved_sec_trim.append((tris, next(iter(owners))))
                continue
            owner = _resolve_trim_glazing(
                tris,
                comp_edges,
                clear_edges[section.name],
                opaque_edges[section.name],
                clear_groups,
                opaque_groups,
                plan,
                boxes,
            )
            if owner is not None:
                _bind(out, refs, sizes, owner, per_section[section.name], skip_subs=skip_subs)
                resolved_sec_trim.append((tris, owner))
            else:
                unresolved.append((tris, refs))
        trim_groups = (resolved_sec_trim, fine_trim)
        for tris, refs in unresolved:
            labels = [out[ref] for ref in refs]
            owner = _resolve_trim_disconnected(tris, labels, trim_groups, plan, boxes, supported, carried)
            if owner is not None:
                _bind(out, refs, sizes, owner, per_section[section.name], skip_subs=skip_subs)


def _projected_owner(tris, surfaces):
    """Look through the coarse pane along X at the finest glass on this side (#1327).

    Section names can change between levels (LFA rear quarter), and a single
    section can contain both moving and fixed lights. Only interior hits count.
    """
    centres = tris[_areas(tris) > 0].mean(axis=1)
    x = tris[:, :, 0].mean()
    owner = None
    for fine, pair in surfaces:
        if x * fine[:, :, 0].mean() <= 0:
            continue
        yz = fine[:, :, 1:]
        edges = np.roll(yz, -1, axis=1) - yz
        delta = centres[:, None, None, 1:] - yz
        cross = edges[:, :, 0] * delta[..., 1] - edges[:, :, 1] * delta[..., 0]
        if ((cross > 0).all(axis=2) | (cross < 0).all(axis=2)).any():
            if owner is not None and owner != pair:
                return None
            owner = pair
    return owner


def _finest_surfaces(plan, windows, finest, pool_cache, assigned):
    # Clear glass locates an opening. A coarse opaque sheet may replace
    # an entire window (Leaf) or back its ceramic surround (787B), so
    # compare those sheets with the complete finest assemblies.
    openings, assemblies = [], []
    for section in windows:
        for clear, tris, whole, refs, _ in _windows(plan, section, finest, pool_cache, {}):
            pair = assigned[refs[0]]
            assemblies.append((whole, pair))
            if clear:
                openings.append((tris, pair))
    return openings, assemblies


def _opening_door(panel) -> bool:
    # UPVH +0x10 gates damage opening on bit 0 and a signed hinge axis.
    # A zero hinge *limit* is normal for doors (research/damage.md, #1329).
    records = getattr(panel, "records", None)
    if not records:
        return False
    record = records[0]
    raw = getattr(record, "raw", None)
    if not isinstance(raw, (bytes, bytearray, memoryview)) or len(raw) < upvh.RECORD_SIZE:
        return False
    flags = upvh.read_record_flags(raw)
    return bool(
        record.hinge >= 0
        and record.slot > 0
        and upvh.read_variant_mask(raw)
        and flags & upvh.FLAG_CAN_OPEN
        and flags & upvh.FLAG_HINGE_AXIS_MASK
    )


def _legacy_door_boxes(plan, sections, finest, pool_cache, assigned):
    """Measure the actual door skin, excluding the glass and interior it will carry."""
    doors = {p.pair for p in plan.panels_with(DOORS) if p.pair in plan.swinging and _opening_door(p)}
    if not doors:
        return {}
    best, boxes = {}, {}
    for section in sections:
        if section_rule(section.name)[0] != "nearest":
            continue
        # As in part_spans, use the largest index-connected component by
        # area. Measure its placed corners, not centroids padded for trim.
        groups = defaultdict(list)
        for sub in section.subsections:
            if sub.lod != finest:
                continue
            tris = sub.tri_array()
            votes = assigned.sub_pairs_ks(id(sub), len(tris))
            for pair in doors.intersection(votes):
                pid, _ = plan._get_placed_pool(section, sub, pool_cache, plan.place.dy, plan.place.dz)
                groups[pair, pid].append(tris[votes[pair]])
        for (pair, pid), chunks in groups.items():
            indices = np.concatenate(chunks)
            triangles = pool_cache[pid][1][indices]
            components = np.asarray(part_components(indices.tolist()))
            areas = np.bincount(components, weights=_areas(triangles))
            i = areas.argmax()
            if areas[i] > best.get(pair, 0):
                best[pair] = areas[i]
                points = triangles[components == i].reshape(-1, 3)
                boxes[pair] = Box(tuple(points.min(axis=0)), tuple(points.max(axis=0)))
    return boxes


def _door_boxes(plan, sections, finest, pool_cache, assigned):
    if plan._host_free_mesh:
        return {
            pair: plan._hf_panel_boxes[panel.role]
            for pair, panel in plan.panels.items()
            if panel.role in DOORS and panel.role in plan._hf_panel_boxes and pair in plan.swinging
        }
    return _legacy_door_boxes(plan, sections, finest, pool_cache, assigned)


def _has_trim(windows, lod) -> bool:
    return any(
        not _is_glazing(sub.material) and len(sub.tri_array())
        for section in windows
        for sub in section.subsections
        if sub.lod == lod
    )


def _resolve_pending_panes(plan, pending, boxes, supported, carried, out, sizes, per_section, *, skip_subs=frozenset()):
    # A lower corner of the skin can extend under a separate quarter light.
    # If the door already carries a larger pane wholly over its skin, keep
    # a split insert crossing beyond that door and its supported glazing
    # assembly fixed (#1323, #1330).
    for name, pair, tris, labels, refs, area in pending:
        # A donor can have a slot and win a shut line without a hinge
        # (281 rear doors). Never extend such a vote across a split pane.
        if _hingeless_door(plan, pair, boxes):
            pair = plan.chassis
        if pair in boxes and plan.chassis in labels and supported[pair] > area and not _inside_z(tris, *carried[pair]):
            pair = plan.chassis
        _bind(out, refs, sizes, pair, per_section[name], skip_subs=skip_subs)


def bind_panes(plan, sections, lod, pool_cache, out, per_section, *, finest=None, skip_subs=frozenset()):
    """Keep pane and side-trim ownership across LODs, preserving the original box votes."""
    independent = plan.independent.sections if getattr(plan, "independent", None) else ()
    windows = [s for s in sections if fm.glass_name(s.name) in _SIDE_SECTIONS and s.name not in independent]
    has_trim = _has_trim(windows, lod)
    openings, assemblies = [], []
    assigned = out
    fine_assigned = None
    if finest is not None and lod != finest:
        assigned = fine_assigned = plan._assign[id(sections), finest]
        openings, assemblies = _finest_surfaces(plan, windows, finest, pool_cache, assigned)
    if not assemblies and not has_trim and not any(len(per_section.get(s.name, {})) > 1 for s in windows):
        return
    boxes = _door_boxes(plan, sections, finest or lod, pool_cache, assigned)
    sizes, supported, pending = {}, Counter(), []
    carried = {pair: (box.lo[2], box.hi[2]) for pair, box in boxes.items()}
    for section in windows:
        for has_clear, tris, whole, vote_refs, refs in _windows(plan, section, lod, pool_cache, sizes):
            labels = [out[ref] for ref in vote_refs]
            pair = _owner(tris, labels, boxes, plan.chassis)
            if pair is None:
                continue
            area = _areas(tris).sum()
            if has_clear:
                # Support is geometric. A coarse LOD may put the main window
                # entirely on the chassis even where the door skin fits it.
                x = tris[:, :, 0].mean()
                for door, box in boxes.items():
                    if x * box.centre[0] > 0 and _inside_z(tris, box.lo[2], box.hi[2]):
                        supported[door] = max(supported[door], area)
                        lo, hi = carried[door]
                        carried[door] = (min(lo, whole[:, :, 2].min()), max(hi, whole[:, :, 2].max()))
            if skip_subs and all(sid in skip_subs for sid, _ in refs):
                continue
            # Coarse body components can lose a shut line or shrink to
            # one triangle. Even unanimous span votes then fail (#1327).
            if assemblies and (plan._host_free_mesh or boxes):
                owner = _projected_owner(tris, openings if has_clear else assemblies)
                if owner == plan.chassis or owner in boxes:
                    _bind(out, refs, sizes, owner, per_section[section.name], skip_subs=skip_subs)
                    continue
            if len({out[ref] for ref in refs}) > 1:
                pending.append((section.name, pair, tris, labels, refs, area))

    _resolve_pending_panes(plan, pending, boxes, supported, carried, out, sizes, per_section, skip_subs=skip_subs)
    if has_trim:
        _bind_side_trim(
            plan,
            windows,
            lod,
            finest,
            pool_cache,
            out,
            per_section,
            boxes,
            supported,
            carried,
            fine_assigned,
            skip_subs,
        )


def _bind(out, refs, sizes, pair, counts, *, skip_subs=frozenset()):
    for sid, k in refs:
        if sid in skip_subs:
            continue
        old = out[sid, k]
        if old == pair:
            continue
        if sid not in out.box_votes:
            out.box_votes[sid] = out.sub_pairs_ks(sid, sizes[sid])
        out[sid, k] = pair
        counts[old] -= 1
        if not counts[old]:
            del counts[old]
        counts[pair] += 1


def _lid_role(name: str) -> int | None:
    low = name.lower()
    for prefix, role in _LID_ROLES:
        if low.startswith(prefix):
            return role
    return None


def _section_edges(plan, section, lod, pool_cache):
    """All undirected packed 4096-grid edges of `section` at `lod`."""
    edges = set()
    for sub in section.subsections:
        if sub.lod != lod:
            continue
        indices = sub.tri_array()
        if not len(indices):
            continue
        _, pool = plan._get_placed_pool(section, sub, pool_cache, plan.place.dy, plan.place.dz)
        for tri_edges in _packed_tri_edges(pool[1][indices]):
            edges.update(tri_edges)
    return edges


def _lid_panels(plan, sections, per_section):
    """Opening-lid sections (`hood*` on role 4, `trunk*` on role 5) mapped by section id."""
    lids = {}
    for section in sections:
        role = _lid_role(section.name)
        if role is None:
            continue
        counts = per_section.get(section.name)
        if not counts or len(counts) != 1:
            continue
        pair = next(iter(counts))
        panel = plan.panels.get(pair)
        if panel is not None and panel.role == role:
            lids[id(section)] = (section, pair)
    return lids


def _glass_t_components(plan, section, lod, pool_cache, sizes):
    """Yield `(edge_set, refs)` per packed-edge connected component of a `glassT`/`lexanT` section."""
    refs, chunks = [], []
    for sub in section.subsections:
        if sub.lod != lod:
            continue
        indices = sub.tri_array()
        if not len(indices):
            continue
        _, pool = plan._get_placed_pool(section, sub, pool_cache, plan.place.dy, plan.place.dz)
        chunks.append(pool[1][indices])
        sizes[id(sub)] = len(indices)
        refs.extend((id(sub), k) for k in range(len(indices)))
    if not refs:
        return
    edge_keys = _packed_tri_edges(np.concatenate(chunks))
    comps = defaultdict(list)
    for i, group in enumerate(part_components(edge_keys)):
        comps[group].append(i)
    for indices in comps.values():
        yield {edge for i in indices for edge in edge_keys[i]}, [refs[i] for i in indices]


def bind_lid_glass(plan, sections, lod, pool_cache, out, per_section):
    """Bind `glassT`/`lexanT` components sharing packed 4096-grid edges exclusively with one
    opening lid (`hood*` role 4 or `trunk*` role 5) to that lid panel instead of chassis 38 (#1342)."""
    independent = plan.independent.sections if getattr(plan, "independent", None) else ()
    targets = [s for s in sections if fm.glass_name(s.name) == "glasst" and s.name not in independent]
    if not targets:
        return
    lids = _lid_panels(plan, sections, per_section)
    if not lids:
        return
    lid_edges: dict[tuple, set] = defaultdict(set)
    for section, pair in lids.values():
        lid_edges[pair].update(_section_edges(plan, section, lod, pool_cache))
    sizes, candidates = {}, []
    for section in targets:
        for comp_edges, refs in _glass_t_components(plan, section, lod, pool_cache, sizes):
            hits = [pair for pair, edges in lid_edges.items() if comp_edges & edges]
            if len(hits) == 1:
                candidates.append((section.name, hits[0], comp_edges, refs))
    if not candidates:
        return
    target_ids = {id(s) for s in targets}
    other_edges = set()
    for section in sections:
        if id(section) in target_ids or id(section) in lids:
            continue
        other_edges.update(_section_edges(plan, section, lod, pool_cache))
    for name, pair, comp_edges, refs in candidates:
        if not (comp_edges & other_edges):
            _bind(out, refs, sizes, pair, per_section[name])
