"""Connected lamp assemblies and their nearest mounting surfaces."""

from __future__ import annotations

from collections import defaultdict

import numpy as np

from dsfforza.convert.damage.assign_map import _AssignMap
from dsfforza.convert.damage.core import MOUNT_REACH, MOUNT_TOUCH
from dsfforza.convert.damage.uv import _closest

_MOUNT_SKIP_SECTIONS = frozenset({"interior", "steering_wheel", "cagerace"})
_MOUNT_CHUNK_PAIRS = 65_536


def _tri_components(tri_pts: np.ndarray, snap: float) -> list[list[int]]:
    """Group triangles (T, 3, 3) sharing a corner within `snap` metres."""
    n = len(tri_pts)
    if not n:
        return []
    parent = list(range(n))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen: dict[tuple[int, int, int], int] = {}
    q = np.rint(tri_pts / snap).astype(np.int64)
    for ti, tri in enumerate(q.tolist()):
        for pt in tri:
            k = (pt[0], pt[1], pt[2])
            other = seen.setdefault(k, ti)
            ra, rb = root(ti), root(other)
            if ra != rb:
                parent[ra] = rb
    groups: dict[int, list[int]] = defaultdict(list)
    for ti in range(n):
        groups[root(ti)].append(ti)
    return list(groups.values())


def _boxes_overlap(lo_a: np.ndarray, hi_a: np.ndarray, lo_b: np.ndarray, hi_b: np.ndarray) -> bool:
    """Exact 3D axis-aligned bounding box intersection."""
    return bool(((lo_a <= hi_b) & (lo_b <= hi_a)).all())


def _head_assembly_boxes(
    sections, lod: int, mixed: set[str], dy: float, dz: float
) -> list[tuple[np.ndarray, np.ndarray]]:
    """3D boxes of forward lamp assemblies containing emitting HEAD techniques at `lod`.

    Connected components (CLEAR_PIECE_SNAP) across mixed and headlight sections are
    seeded from emitting HEAD triangles and closed transitively over exact AABB
    overlap so internal bulbs, bezels and covers overlapping a headlamp stay with it.
    """
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert import lights
    from dsfforza.formats.carbin import pool_arrays

    has_fh1 = any(sub.material in lights.FH1_HEAD_EMITTERS for s in sections for sub in s.subsections if sub.lod == lod)
    pts_chunks: list[np.ndarray] = []
    head_flags: list[bool] = []
    for section in sections:
        gn = fm.glass_name(section.name)
        if gn not in mixed and not gn.startswith("headlight") and gn not in ("glasslhl", "glassrhl"):
            continue
        for sub in section.subsections:
            if sub.lod != lod or fm.classify(sub.material)[0] == fm.SKIP:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            p_pos = pool_arrays(section.vertices_for(sub))[0]
            placed = np.column_stack((-p_pos[:, 0], p_pos[:, 1] + dy, -p_pos[:, 2] + dz))
            tp = placed[t_arr]
            fwd = (tp[:, :, 2] > 0).all(axis=1)
            if not fwd.any():
                continue
            is_head = (
                (sub.material in lights.FH1_HEAD_EMITTERS or sub.material == "fullbeam")
                if has_fh1
                else (lights.TECHNIQUE_FUNCTION.get(sub.material, (None,))[0] == lights.HEAD)
            )
            pts_chunks.append(tp[fwd])
            head_flags.extend([is_head] * int(fwd.sum()))
    if not pts_chunks:
        return []
    all_pts = pts_chunks[0] if len(pts_chunks) == 1 else np.concatenate(pts_chunks, axis=0)
    comps = _tri_components(all_pts, lights.CLEAR_PIECE_SNAP)
    boxes = [(all_pts[idxs].reshape(-1, 3).min(axis=0), all_pts[idxs].reshape(-1, 3).max(axis=0)) for idxs in comps]
    in_head = [any(head_flags[i] for i in idxs) for idxs in comps]
    if not any(in_head):
        return []
    changed = True
    while changed:
        changed = False
        for i, box_i in enumerate(boxes):
            if in_head[i]:
                continue
            if any(in_head[j] and _boxes_overlap(*box_i, *boxes[j]) for j in range(len(boxes))):
                in_head[i] = True
                changed = True
    return [boxes[i] for i, ok in enumerate(in_head) if ok]


def _mount_surface_db(sections, lod: int, assign: dict, panels: dict, mixed: set[str], dy: float, dz: float) -> dict:
    """Exterior non-mixed triangles grouped by assigned panel pair at `lod`."""
    from dsfforza.convert import forza_materials as fm
    from dsfforza.formats.carbin import pool_arrays

    by_pair: dict[tuple, list[np.ndarray]] = defaultdict(list)
    for section in sections:
        if fm.glass_name(section.name) in mixed:
            continue
        sn = section.name.lower()
        if sn in _MOUNT_SKIP_SECTIONS or sn.startswith(("seat", "undercarriage")):
            continue
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            p_pos = pool_arrays(section.vertices_for(sub))[0]
            placed = np.column_stack((-p_pos[:, 0], p_pos[:, 1] + dy, -p_pos[:, 2] + dz))
            tp = placed[t_arr]
            sid = id(sub)
            if isinstance(assign, _AssignMap):
                for pr, ks in assign.sub_pairs_ks(sid, len(t_arr)).items():
                    if pr in panels and panels[pr].role != 8:
                        by_pair[pr].append(tp[ks])
            else:
                groups: dict[tuple, list[int]] = defaultdict(list)
                for k in range(len(t_arr)):
                    pr = assign.get((sid, k))
                    if pr is not None and pr in panels and panels[pr].role != 8:
                        groups[pr].append(k)
                for pr, ks in groups.items():
                    by_pair[pr].append(tp[ks])
    db = {}
    for pr, chunks in by_pair.items():
        arr = chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)
        ax, ay, az = arr[:, 0, 0], arr[:, 0, 1], arr[:, 0, 2]
        bx, by, bz = arr[:, 1, 0], arr[:, 1, 1], arr[:, 1, 2]
        cx, cy, cz = arr[:, 2, 0], arr[:, 2, 1], arr[:, 2, 2]
        edges = (bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az)
        db[pr] = (ax, ay, az, bx, by, bz, cx, cy, cz, edges, arr.min(axis=1), arr.max(axis=1))
    return db


def _nearest_mount_panel(pts: np.ndarray, surface_db: dict) -> tuple | None:
    """Physical mounting panel for a lamp component (same MOUNT_TOUCH / MOUNT_REACH
    rule as DamagePlan._mirror_mount, measured to exact exterior triangles)."""
    if not len(pts) or not surface_db:
        return None
    p_lo = pts.min(axis=0) - MOUNT_REACH
    p_hi = pts.max(axis=0) + MOUNT_REACH
    n_pts = len(pts)
    best = None
    for pr, (ax, ay, az, bx, by, bz, cx, cy, cz, edges, tri_lo, tri_hi) in surface_db.items():
        cand = np.flatnonzero(((tri_hi >= p_lo) & (tri_lo <= p_hi)).all(axis=1))
        n_c = len(cand)
        if not n_c:
            continue
        ax_c, ay_c, az_c = ax[cand], ay[cand], az[cand]
        bx_c, by_c, bz_c = bx[cand], by[cand], bz[cand]
        cx_c, cy_c, cz_c = cx[cand], cy[cand], cz[cand]
        ed_c = tuple(e[cand] for e in edges)
        best_d2 = np.full(n_pts, np.inf, dtype=np.float64)
        step = max(1, _MOUNT_CHUNK_PAIRS // n_c)
        for s0 in range(0, n_pts, step):
            s1 = min(n_pts, s0 + step)
            m = s1 - s0
            px = np.repeat(pts[s0:s1, 0], n_c)
            py = np.repeat(pts[s0:s1, 1], n_c)
            pz = np.repeat(pts[s0:s1, 2], n_c)
            d2 = _closest(
                (px, py, pz),
                np.tile(ax_c, m),
                np.tile(ay_c, m),
                np.tile(az_c, m),
                np.tile(bx_c, m),
                np.tile(by_c, m),
                np.tile(bz_c, m),
                np.tile(cx_c, m),
                np.tile(cy_c, m),
                np.tile(cz_c, m),
                edges=tuple(np.tile(e, m) for e in ed_c),
            )[0].reshape(m, n_c)
            best_d2[s0:s1] = d2.min(axis=1)
        dmin = float(np.sqrt(best_d2.min()))
        if dmin > MOUNT_REACH:
            continue
        score = (int((best_d2 <= MOUNT_TOUCH * MOUNT_TOUCH).sum()), -dmin)
        if best is None or score > best[0]:
            best = (score, pr)
    return best[1] if best else None
