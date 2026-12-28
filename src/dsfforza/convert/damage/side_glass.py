"""Keep each Xbox side pane on one DSF transform and crack state (#1323)."""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.core import DOORS, POSITION_UNITS
from dsfforza.convert.damage.parts import part_components
from dsfforza.convert.glass import _SIDE_SECTIONS


def _panes(triangles):
    """A shared edge joins a pane, a shared corner does not. DSF projects one UV frame
    per named section, so a duplicate Forza index at a texture seam is immaterial.
    """
    keys = []
    for triangle in np.rint(triangles * POSITION_UNITS).astype(np.int64).tolist():
        corners = sorted(set(map(tuple, triangle)))
        keys.append(list(combinations(corners, 2)) if len(corners) == 3 else [])
    panes = defaultdict(list)
    for i, group in enumerate(part_components(keys)):
        panes[group].append(i)
    return panes.values()


def _owner(tris, labels, boxes, chassis):
    """Place the pane's area centroid above the actual door skin in side view.

    Door boxes come from the finest body shut lines. A coarse LOD can lose
    the frame or merge it with the roof. The extra margin used for door trim
    must not extend the door over a separate quarter light.
    """
    a, b, c = tris.transpose(1, 0, 2)
    areas = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    if not areas.sum():
        return None
    x, _, z = np.average(tris.mean(axis=1), axis=0, weights=areas)
    votes = Counter()
    for pair, area in zip(labels, areas, strict=True):
        votes[pair] += area
    for pair, _ in votes.most_common():
        box = boxes.get(pair)
        if box is not None and x * box.centre[0] > 0 and box.lo[2] <= z <= box.hi[2]:
            return pair
    return chassis if chassis in votes else votes.most_common(1)[0][0]


def bind_panes(plan, sections, lod, pool_cache, out, per_section):
    """Resolve conflicting span votes on glass only, preserving the original box votes."""
    boxes = {
        pair: plan._hf_panel_boxes[panel.role]
        for pair, panel in plan.panels.items()
        if panel.role in DOORS and panel.role in plan._hf_panel_boxes and pair in plan.swinging
    }
    for section in sections:
        if fm.glass_name(section.name) not in _SIDE_SECTIONS or len(per_section.get(section.name, {})) < 2:
            continue
        _bind_section(plan, section, lod, pool_cache, out, per_section[section.name], boxes)


def _bind_section(plan, section, lod, pool_cache, out, counts, boxes):
    refs, chunks, sizes = [], [], {}
    for sub in section.subsections:
        if sub.lod != lod or fm.classify(sub.material)[0] != fm.GLASS:
            continue
        _, pool = plan._get_placed_pool(section, sub, pool_cache, plan.place.dy, plan.place.dz)
        indices = sub.tri_array()
        chunks.append(pool[1][indices])
        sizes[id(sub)] = len(indices)
        refs.extend((id(sub), k) for k in range(len(indices)))
    if not refs:
        return
    triangles = np.concatenate(chunks)
    for indices in _panes(triangles):
        labels = [out[refs[i]] for i in indices]
        if len(set(labels)) == 1:
            continue
        pair = _owner(triangles[indices], labels, boxes, plan.chassis)
        if pair is None:
            continue
        for i, old in zip(indices, labels, strict=True):
            if old == pair:
                continue
            sid, k = refs[i]
            if sid not in out.box_votes:
                out.box_votes[sid] = out.sub_pairs_ks(sid, sizes[sid])
            out[sid, k] = pair
            counts[old] -= 1
            if not counts[old]:
                del counts[old]
            counts[pair] += 1
