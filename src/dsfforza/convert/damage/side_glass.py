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


def bind_panes(plan, sections, lod, pool_cache, out, per_section):
    """Resolve conflicting span votes on glass only, preserving the original box votes."""
    windows = [s for s in sections if fm.glass_name(s.name) in _SIDE_SECTIONS]
    if not any(len(per_section.get(s.name, {})) > 1 for s in windows):
        return
    boxes = {
        pair: plan._hf_panel_boxes[panel.role]
        for pair, panel in plan.panels.items()
        if panel.role in DOORS and panel.role in plan._hf_panel_boxes and pair in plan.swinging
    }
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
            if len({out[ref] for ref in refs}) > 1:
                pending.append((section.name, pair, tris, labels, refs, area))

    # A lower corner of the skin can extend under a separate quarter light.
    # If the door already carries a larger pane wholly over its skin, keep
    # a split insert crossing beyond that door and its supported glazing
    # assembly fixed (#1323, #1330).
    for name, pair, tris, labels, refs, area in pending:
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
