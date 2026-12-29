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
        if not glass and fm.technique_source(sub.material) not in ("black_glass", "black_glass_breakable"):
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
    record = panel.record
    flags = upvh.read_record_flags(record.raw)
    return bool(
        record.hinge >= 0
        and record.slot > 0
        and upvh.read_variant_mask(record.raw)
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


def bind_panes(plan, sections, lod, pool_cache, out, per_section, *, finest=None):
    """Keep pane ownership across LODs, preserving the original box votes."""
    independent = plan.independent.sections if getattr(plan, "independent", None) else ()
    windows = [s for s in sections if fm.glass_name(s.name) in _SIDE_SECTIONS and s.name not in independent]
    openings, assemblies = [], []
    assigned = out
    if finest is not None and lod != finest:
        assigned = plan._assign[id(sections), finest]
        openings, assemblies = _finest_surfaces(plan, windows, finest, pool_cache, assigned)
    if not assemblies and not any(len(per_section.get(s.name, {})) > 1 for s in windows):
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
            # Coarse body components can lose a shut line or shrink to
            # one triangle. Even unanimous span votes then fail (#1327).
            if assemblies and (plan._host_free_mesh or boxes):
                owner = _projected_owner(tris, openings if has_clear else assemblies)
                if owner == plan.chassis or owner in boxes:
                    _bind(out, refs, sizes, owner, per_section[section.name])
                    continue
            if len({out[ref] for ref in refs}) > 1:
                pending.append((section.name, pair, tris, labels, refs, area))

    # A lower corner of the skin can extend under a separate quarter light.
    # If the door already carries a larger pane wholly over its skin, keep
    # a split insert crossing beyond that door and its supported glazing
    # assembly fixed (#1323, #1330).
    for name, pair, tris, labels, refs, area in pending:
        # A donor can have a slot and win a shut line without a hinge
        # (281 rear doors). Never extend such a vote across a split pane.
        if not plan._host_free_mesh and pair in plan.swinging and pair not in boxes:
            pair = plan.chassis
        if pair in boxes and plan.chassis in labels and supported[pair] > area and not _inside_z(tris, *carried[pair]):
            pair = plan.chassis
        _bind(out, refs, sizes, pair, per_section[name])


def _bind(out, refs, sizes, pair, counts):
    for sid, k in refs:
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
    independent = plan.independent.sections if plan.independent else ()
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
