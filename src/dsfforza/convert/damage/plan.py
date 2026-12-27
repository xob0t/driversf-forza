"""DamagePlan: one car's damage model on its host (panels, crush fields, decal UVs, exposed
geometry, hierarchy)."""

from __future__ import annotations

import itertools
import math
import struct
from collections import Counter, defaultdict
from collections.abc import Mapping

import numpy as np

from dsfforza.convert.damage import independent as panel_binding
from dsfforza.convert.damage.core import (
    _SHELLS,
    BODY,
    COLLISION_SCALE,
    DOORS,
    LAYOUT,
    MAX_HINGE_MOVE,
    MIRRORS,
    MOUNT_REACH,
    MOUNT_TOUCH,
    NOT_MOVED,
    PAINT_REACH,
    PANEL_FACING,
    POSITION_UNITS,
    SEAM_BORDER,
    SEAM_NEAR,
    SEAM_REACH,
    SEAM_STILL,
    SIDE_PARTNER,
    Box,
    Grid,
    _dot,
    role_name,
)
from dsfforza.convert.damage.exposed import (
    BAY_DEPTH,
    BOOT_DEPTH,
    EXPOSED_MAP,
    EXPOSED_SENTINEL,
    _kind_of,
    exposed_sky,
    exposed_zones,
    smooth_labels,
    smooth_labels_arrays,
)
from dsfforza.convert.damage.host import (
    HostField,
    Panel,
    headlight_articulated,
    host_panels,
    mirror_key,
    section_rule,
    wing_articulated,
)
from dsfforza.convert.damage.host_cache import DamageOptions, host_setup
from dsfforza.convert.damage.hull import (
    build_root_hull,
    can_replace_root_hull,
    pack_root_hull_pdl,
    replace_root_hull_in_upvh,
    y_ground_from_upvh,
)
from dsfforza.convert.damage.markers import FRONT_BUMPER_ROLE, patch_markers
from dsfforza.convert.damage.parts import (
    CARD_DEPTH,
    PART_MARGIN,
    PART_MIN_AREA,
    PART_SHARE,
    SWINGS,
    in_door_card,
    part_components,
    part_components_arrays,
    part_relabel,
    part_spans,
    part_stats,
    part_trim,
    surface_edges,
    surface_edges_arrays,
    tear_length,
    tear_length_arrays,
    within_span,
)
from dsfforza.convert.damage.tree import (
    PDL_CAR_BOX_FLAGS,
    TILTED_PANEL_ROLES,
    _collision_bottom,
    _floor_collision,
    _map_collision,
    _move_in_turn,
    _parents,
    _scale_collision,
    compact,
    move_subtrees_renumber,
    panel_body_mass,
    panel_box_from_points,
    panel_box_inertia,
    robust_box,
    trimmed_box,
    write_single_box_panel,
)
from dsfforza.convert.damage.uv import _closest, _tri_arrays, closest_on_triangle, local_materials, stored_normal
from dsfforza.formats import upvh as upvh_mod
from dsfforza.formats import vehicle_mesh as vm
from dsfforza.formats.vehicle_mesh import child, payload

VOTE_RINGS = (1, 2, 3, 5, 7)  # DamagePlan._votes: rings (at most 7) up to which points are decided in turn
_PIN_NEIGHBORS = tuple(itertools.product((-1, 0, 1), repeat=3))
_PIN_NEIGHBORS_ARR = np.array(_PIN_NEIGHBORS, dtype=np.int64)
_SEAM_FWD13 = tuple(off for off in itertools.product((-1, 0, 1), repeat=3) if off > (0, 0, 0))
# Front structure (37) is the parent of headlights (50/51) in DSF hierarchies;
# forward components of a mixed lamp section sitting on it stay on the headlights,
# while components physically mounted on mirrors, chassis, wings, doors, bonnet or
# front bumper follow their mounting panel (#847).
_KEEP_HEAD_MOUNT_ROLES = frozenset({37, 50, 51})
_MOUNT_SKIP_SECTIONS = frozenset({"interior", "steering_wheel", "cagerace"})
_MOUNT_CHUNK_PAIRS = 65_536
_FIELD_TOKENS = itertools.count(1)


def _field_token(f) -> int | tuple[str, int]:
    """Monotonic per-instance cache key for a HostField, immune to id() address reuse."""
    d = getattr(f, "__dict__", None)
    if d is None:
        return ("id", id(f))
    tok = d.get("_cache_token")
    if tok is None:
        tok = d["_cache_token"] = next(_FIELD_TOKENS)
    return tok


class _AssignMap(Mapping):
    """Compact per-subsection panel assignment map compatible with `dict[(sid, k), pair]`.

    Stores uniform subsections as `(pair, count)` and mixed subsections as `(int16 ids, pair_table)`,
    eliminating hundreds of thousands of per-triangle `(sid, k)` tuple keys and `dict.get` calls.
    """

    __slots__ = ("_arrays", "_extra", "_len", "_uniform", "box_votes")

    def __init__(self):
        self._uniform: dict[int, tuple[tuple, int]] = {}
        self._arrays: dict[int, tuple[np.ndarray, list[tuple]]] = {}
        self._extra: dict[tuple[int, int], tuple] = {}
        self.box_votes: dict[int, dict[tuple, np.ndarray]] = {}
        self._len: int | None = 0

    def set_sub_uniform(self, sid: int, pair: tuple, count: int) -> None:
        if count <= 0:
            return
        self._arrays.pop(sid, None)
        self._uniform[sid] = (pair, count)
        self._len = None

    def set_sub_array(self, sid: int, pair_ids: np.ndarray, pair_table: list[tuple]) -> None:
        if not len(pair_ids):
            return
        self._uniform.pop(sid, None)
        self._arrays[sid] = (pair_ids, pair_table)
        self._len = None

    def reassign_sub(self, sub, pair, counts: Counter) -> None:
        """Replace all previous votes, including individual slow-path entries."""
        sid, n = id(sub), len(sub.tri_array())
        previous = self.sub_pairs_ks(sid, n)
        if not previous:
            return
        # Preserve the original partition for mirror mounts, collision boxes
        # and final UPVH pivots. A tall static wing must not lift the hinge.
        self.box_votes[sid] = previous
        for old, indices in previous.items():
            counts[old] -= len(indices)
            if not counts[old]:
                del counts[old]
        if sid not in self._uniform and sid not in self._arrays:
            for k in range(n):
                self._extra.pop((sid, k), None)
        self.set_sub_uniform(sid, pair, n)
        counts[pair] += n

    def set_sub_labels(self, sid: int, labels: list[tuple], start: int, count: int) -> None:
        if count <= 0:
            return
        first = labels[start]
        all_same = True
        for i in range(start + 1, start + count):
            if labels[i] != first:
                all_same = False
                break
        if all_same:
            self.set_sub_uniform(sid, first, count)
            return
        pair_table: list[tuple] = []
        pmap: dict[tuple, int] = {}
        ids = np.empty(count, dtype=np.int16)
        for j in range(count):
            pr = labels[start + j]
            pid = pmap.get(pr)
            if pid is None:
                pid = len(pair_table)
                pmap[pr] = pid
                pair_table.append(pr)
            ids[j] = pid
        self.set_sub_array(sid, ids, pair_table)

    def __setitem__(self, key: tuple[int, int], pair: tuple) -> None:
        sid, k = key
        u = self._uniform.get(sid)
        if u is not None:
            if u[0] == pair and 0 <= k < u[1]:
                return
            arr = np.zeros(max(u[1], k + 1), dtype=np.int16)
            arr[u[1] :] = -1
            self._arrays[sid] = (arr, [u[0]])
            del self._uniform[sid]
        a = self._arrays.get(sid)
        if a is not None:
            ids, ptable = a
            if 0 <= k < len(ids):
                try:
                    pid = ptable.index(pair)
                except ValueError:
                    pid = len(ptable)
                    ptable.append(pair)
                ids[k] = pid
                self._len = None
                return
        self._extra[key] = pair
        self._len = None

    def get(self, key: tuple[int, int], default=None):
        sid, k = key
        u = self._uniform.get(sid)
        if u is not None:
            return u[0] if 0 <= k < u[1] else default
        a = self._arrays.get(sid)
        if a is not None:
            ids, ptable = a
            if 0 <= k < len(ids):
                pid = int(ids[k])
                return ptable[pid] if pid >= 0 else default
            return default
        return self._extra.get(key, default)

    def __getitem__(self, key: tuple[int, int]):
        val = self.get(key, _MISSING)
        if val is _MISSING:
            raise KeyError(key)
        return val

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, tuple) or len(key) != 2:
            return False
        return self.get(key, _MISSING) is not _MISSING

    def __len__(self) -> int:
        if self._len is None:
            total = sum(cnt for _, cnt in self._uniform.values()) + len(self._extra)
            for ids, _ in self._arrays.values():
                total += int((ids >= 0).sum())
            self._len = total
        return self._len

    def __iter__(self):
        for sid, (_, cnt) in self._uniform.items():
            for k in range(cnt):
                yield (sid, k)
        for sid, (ids, _) in self._arrays.items():
            for k in np.flatnonzero(ids >= 0).tolist():
                yield (sid, k)
        yield from self._extra

    def sub_pairs_ks(self, sid: int, n_t: int) -> dict[tuple, np.ndarray]:
        """Return `{pair: k_arr (int64)}` for subsection `sid` without per-triangle dict lookups."""
        u = self._uniform.get(sid)
        if u is not None:
            cnt = min(u[1], n_t)
            return {u[0]: np.arange(cnt, dtype=np.int64)} if cnt > 0 else {}
        a = self._arrays.get(sid)
        if a is not None:
            ids, ptable = a
            if len(ids) > n_t:
                ids = ids[:n_t]
            out: dict[tuple, np.ndarray] = {}
            for pid, pr in enumerate(ptable):
                ks = np.flatnonzero(ids == pid)
                if len(ks):
                    out[pr] = ks.astype(np.int64, copy=False)
            return out
        if not self._extra:
            return {}
        by_p: dict[tuple, list[int]] = defaultdict(list)
        extra_get = self._extra.get
        for k in range(n_t):
            pr = extra_get((sid, k))
            if pr is not None:
                by_p[pr].append(k)
        return {pr: np.asarray(ks, dtype=np.int64) for pr, ks in by_p.items()}

    def sub_pairs(self, sid: int) -> set[tuple]:
        u = self._uniform.get(sid)
        if u is not None:
            return {u[0]}
        a = self._arrays.get(sid)
        if a is not None:
            ids, ptable = a
            return {ptable[int(pid)] for pid in np.unique(ids).tolist() if pid >= 0}
        return {pr for (s, _), pr in self._extra.items() if s == sid}

    def subset(self, sub_owner: dict[int, int]) -> tuple[_AssignMap, dict[tuple, set]]:
        """Filter to subsections in `sub_owner` and build `members` in O(subsections)."""
        out = _AssignMap()
        members: dict[tuple, set] = defaultdict(set)
        for sid, val in self._uniform.items():
            owner = sub_owner.get(sid)
            if owner is not None:
                out._uniform[sid] = val
                members[val[0]].add(owner)
        for sid, val in self._arrays.items():
            owner = sub_owner.get(sid)
            if owner is not None:
                out._arrays[sid] = val
                ids, ptable = val
                for pid in np.unique(ids).tolist():
                    if pid >= 0:
                        members[ptable[pid]].add(owner)
        for (sid, k), pr in self._extra.items():
            owner = sub_owner.get(sid)
            if owner is not None:
                out._extra[(sid, k)] = pr
                members[pr].add(owner)
        out._len = None
        return out, members

    def members_by_owner(self, sub_owner: dict[int, int]) -> dict[tuple, set]:
        members: dict[tuple, set] = defaultdict(set)
        for sid, (pr, _) in self._uniform.items():
            members[pr].add(sub_owner[sid])
        for sid, (ids, ptable) in self._arrays.items():
            owner = sub_owner[sid]
            for pid in np.unique(ids).tolist():
                if pid >= 0:
                    members[ptable[pid]].add(owner)
        for (sid, _), pr in self._extra.items():
            members[pr].add(sub_owner[sid])
        return members


_MISSING = object()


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


def _union_bucket_pairs(
    parent: list[int],
    a_idxs: list[int],
    b_idxs: list[int],
    kx_l: list[int],
    ky_l: list[int],
    kz_l: list[int],
    tags: list[int],
    order_keys,
    near2: float,
    *,
    same_cell: bool,
) -> None:
    for pos_a, ia in enumerate(a_idxs):
        pa = tags[ia]
        x0, y0, z0 = kx_l[ia], ky_l[ia], kz_l[ia]
        for ib in b_idxs[pos_a + 1 :] if same_cell else b_idxs:
            if tags[ib] == pa:
                continue
            ex, ey, ez = x0 - kx_l[ib], y0 - ky_l[ib], z0 - kz_l[ib]
            if ex * ex + ey * ey + ez * ez > near2:
                continue
            ra, rb = ia, ib
            while parent[ra] != ra:
                parent[ra] = parent[parent[ra]]
                ra = parent[ra]
            while parent[rb] != rb:
                parent[rb] = parent[parent[rb]]
                rb = parent[rb]
            if ra != rb:
                if order_keys[ra] < order_keys[rb]:
                    parent[rb] = ra
                else:
                    parent[ra] = rb


def _group_seam_cells_packed(codes: np.ndarray, pair_masks: np.ndarray, near: float) -> dict[int, int]:
    """Union-find parent map (child_idx -> parent_idx) for packed int64 vertex codes whose
    near-coincident positions belong to different rigid panel sets."""
    n = len(codes)
    if not n:
        return {}
    near2 = near * near
    kx = (codes >> 32) - 32768
    ky = ((codes >> 16) & 0xFFFF) - 32768
    kz = (codes & 0xFFFF) - 32768
    cx = np.floor(kx / near).astype(np.int64)
    cy = np.floor(ky / near).astype(np.int64)
    cz = np.floor(kz / near).astype(np.int64)
    ccode = ((cx + 32768) << 36) | ((cy + 32768) << 18) | (cz + 32768)
    order = np.argsort(ccode, kind="mergesort")
    sc = ccode[order]
    cuts = np.flatnonzero(sc[1:] != sc[:-1]) + 1
    starts = np.r_[0, cuts]
    stops = np.r_[cuts, n]
    cell_buckets: dict[int, tuple[list[int], int]] = {}
    ord_l = order.tolist()
    pm_l = pair_masks.tolist()
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        bucket = ord_l[a:b]
        first_m = pm_l[bucket[0]]
        uniform = first_m if all(pm_l[i] == first_m for i in bucket[1:]) else -1
        cell_buckets[int(sc[a])] = (bucket, uniform)
    parent = list(range(n))
    kx_l, ky_l, kz_l = kx.tolist(), ky.tolist(), kz.tolist()
    codes_l = codes.tolist()
    fwd_deltas = tuple((dx << 36) + (dy << 18) + dz for dx, dy, dz in _SEAM_FWD13)
    cb_get = cell_buckets.get
    for ck, (bucket, u_a) in cell_buckets.items():
        if u_a < 0:
            _union_bucket_pairs(parent, bucket, bucket, kx_l, ky_l, kz_l, pm_l, codes_l, near2, same_cell=True)
        for delta in fwd_deltas:
            other = cb_get(ck + delta)
            if other is not None:
                other_bucket, u_b = other
                if not (u_a >= 0 and u_b == u_a):
                    _union_bucket_pairs(
                        parent, bucket, other_bucket, kx_l, ky_l, kz_l, pm_l, codes_l, near2, same_cell=False
                    )
    return {i: p for i, p in enumerate(parent) if p != i}


_SN_SIN = np.array([math.sin(b / 255 * 2 * math.pi - math.pi) for b in range(256)], dtype=np.float64)
_SN_COS = np.array([math.cos(b / 255 * 2 * math.pi - math.pi) for b in range(256)], dtype=np.float64)
_SN_SIN_L = _SN_SIN.tolist()
_SN_COS_L = _SN_COS.tolist()
_STORED_NORMAL_CACHE: dict[tuple[int, int], tuple[float, float, float]] = {}


def _stored_normal_cached(b0: int, b1: int) -> tuple[float, float, float]:
    key = (b0, b1)
    hit = _STORED_NORMAL_CACHE.get(key)
    if hit is None:
        s0 = _SN_SIN_L[b0]
        hit = (s0 * _SN_SIN_L[b1], _SN_COS_L[b0], s0 * _SN_COS_L[b1])
        _STORED_NORMAL_CACHE[key] = hit
    return hit


def _stored_normals_arr(b0: np.ndarray, b1: np.ndarray) -> np.ndarray:
    """Vectorized stored_normal for uint8 arrays (b0, b1), bit-exact with _normal_of(_angles_of)."""
    s0 = _SN_SIN[b0]
    out = np.empty((len(b0), 3), dtype=np.float64)
    out[:, 0] = s0 * _SN_SIN[b1]
    out[:, 1] = _SN_COS[b0]
    out[:, 2] = s0 * _SN_COS[b1]
    return out


def _pack_raw_codes(raw_v: np.ndarray) -> np.ndarray:
    """Pack int16/int64 (N, 3) quantised coordinates into unique int64 keys."""
    r = raw_v.astype(np.int64, copy=False)
    return ((r[:, 0] + 32768) << 32) | ((r[:, 1] + 32768) << 16) | (r[:, 2] + 32768)


def _unpack_raw_code(code: int) -> tuple[int, int, int]:
    return ((code >> 32) - 32768, ((code >> 16) & 0xFFFF) - 32768, (code & 0xFFFF) - 32768)


def _group_seam_cells(users: dict, near: float) -> dict:
    """Union-find parent map linking near-coincident positions belonging to different panel sets."""
    if not users:
        return {}
    near2 = near * near
    keys_list = list(users)
    n = len(keys_list)
    k_arr = np.array(keys_list, dtype=np.int64)
    c_arr = np.floor(k_arr / near).astype(np.int64)
    pair_map: dict[frozenset, int] = {}
    pair_ids = [0] * n
    for i, key in enumerate(keys_list):
        fs = frozenset(users[key])
        pid = pair_map.get(fs)
        if pid is None:
            pid = len(pair_map)
            pair_map[fs] = pid
        pair_ids[i] = pid
    cell: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for i, ck in enumerate(zip(c_arr[:, 0].tolist(), c_arr[:, 1].tolist(), c_arr[:, 2].tolist(), strict=True)):
        cell[ck].append(i)
    cell_uniform = {
        ck: (pair_ids[b[0]] if all(pair_ids[i] == pair_ids[b[0]] for i in b[1:]) else -1) for ck, b in cell.items()
    }
    parent = list(range(n))
    kx_l, ky_l, kz_l = k_arr[:, 0].tolist(), k_arr[:, 1].tolist(), k_arr[:, 2].tolist()
    cell_get = cell.get
    for ck, bucket in cell.items():
        cx, cy, cz = ck
        u_a = cell_uniform[ck]
        if u_a < 0:
            _union_bucket_pairs(parent, bucket, bucket, kx_l, ky_l, kz_l, pair_ids, keys_list, near2, same_cell=True)
        for dx, dy, dz in _SEAM_FWD13:
            nb_ck = (cx + dx, cy + dy, cz + dz)
            other_bucket = cell_get(nb_ck)
            if other_bucket is not None and not (u_a >= 0 and cell_uniform[nb_ck] == u_a):
                _union_bucket_pairs(
                    parent, bucket, other_bucket, kx_l, ky_l, kz_l, pair_ids, keys_list, near2, same_cell=False
                )
    return {keys_list[i]: keys_list[p] for i, p in enumerate(parent) if p != i}


class _LazyTriCells:
    """Dict-like wrapper around a triangle cell grid built lazily on first lookup."""

    __slots__ = ("_built", "_hi", "_ids", "_lo")

    def __init__(self, tri_ids: np.ndarray, lo: np.ndarray, hi: np.ndarray):
        self._ids = tri_ids
        self._lo = lo
        self._hi = hi
        self._built: tuple | None = None

    def materialize(self) -> tuple:
        if self._built is None:
            cells: dict = defaultdict(list)
            for n, lo, hi in zip(self._ids.tolist(), self._lo.tolist(), self._hi.tolist(), strict=True):
                for i in range(lo[0], hi[0] + 1):
                    for j in range(lo[1], hi[1] + 1):
                        for k in range(lo[2], hi[2] + 1):
                            cells[(i, j, k)].append(n)
            cells = dict(cells)
            self._built = (cells, np.array(list(cells), dtype=np.int64).reshape(-1, 3), list(cells.values()))
        return self._built

    def get(self, key, default=()):
        return self.materialize()[0].get(key, default)

    def __bool__(self) -> bool:
        return len(self._ids) > 0


def _area_weighted_normals(pos_arr: np.ndarray, t0, t1, t2, tri_flat, nv: int):
    e1 = pos_arr[t1] - pos_arr[t0]
    e2 = pos_arr[t2] - pos_arr[t0]
    nx = np.bincount(tri_flat, weights=np.repeat(e1[:, 1] * e2[:, 2] - e1[:, 2] * e2[:, 1], 3), minlength=nv)
    ny = np.bincount(tri_flat, weights=np.repeat(e1[:, 2] * e2[:, 0] - e1[:, 0] * e2[:, 2], 3), minlength=nv)
    nz = np.bincount(tri_flat, weights=np.repeat(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0], 3), minlength=nv)
    return nx, ny, nz, np.sqrt(nx * nx + ny * ny + nz * nz)


def _rotate_normals_rodrigues(vnx, vny, vnz, f0, f1) -> None:
    f0x, f0y, f0z = f0
    f1x, f1y, f1z = f1
    cx = f0y * f1z - f0z * f1y
    cy = f0z * f1x - f0x * f1z
    cz = f0x * f1y - f0y * f1x
    s = np.sqrt(cx * cx + cy * cy + cz * cz)
    rot = s >= 1e-9
    if not rot.any():
        return
    sr = s[rot]
    cr = (f0x * f1x + f0y * f1y + f0z * f1z)[rot]
    omc = 1.0 - cr
    kx, ky, kz = cx[rot] / sr, cy[rot] / sr, cz[rot] / sr
    vrx, vry, vrz = vnx[rot], vny[rot], vnz[rot]
    kd = kx * vrx + ky * vry + kz * vrz
    vnx[rot] = vrx * cr + (ky * vrz - kz * vry) * sr + kx * kd * omc
    vny[rot] = vry * cr + (kz * vrx - kx * vrz) * sr + ky * kd * omc
    vnz[rot] = vrz * cr + (kx * vry - ky * vrx) * sr + kz * kd * omc


def _write_normal_deltas(
    buf: bytearray,
    stride: int,
    o5: int,
    base: int,
    idx,
    verts: list[int],
    pos,
    dmg,
):
    """Write s5 normal delta bytes from intact/crushed area-weighted face normals."""
    nv = len(verts)
    if nv == 0:
        return
    v_arr = np.asarray(verts, dtype=np.int64)
    pos_arr = pos if isinstance(pos, np.ndarray) else np.array([pos[v] for v in verts], dtype=np.float64)
    dmg_arr = dmg if isinstance(dmg, np.ndarray) else np.array([dmg[v] for v in verts], dtype=np.float64)
    n_tris = len(idx) // 3
    idx_arr = np.asarray(idx[: n_tris * 3], dtype=np.int64) + base
    if int(v_arr[-1] - v_arr[0]) + 1 == nv:
        tri_loc = (idx_arr - v_arr[0]).reshape(n_tris, 3)
    else:
        tri_loc = np.searchsorted(v_arr, idx_arr).reshape(n_tris, 3)
    same_pos = bool((dmg_arr == pos_arr).all())
    from dsfforza import _accel

    if _accel.damage_normal_deltas(buf, stride, o5, tri_loc, v_arr, pos_arr, dmg_arr, same_pos=same_pos):
        return
    u8 = np.frombuffer(buf, dtype=np.uint8)
    offs = v_arr * stride + o5
    t0, t1, t2 = tri_loc[:, 0], tri_loc[:, 1], tri_loc[:, 2]
    tri_flat = tri_loc.ravel()
    n0x, n0y, n0z, l0 = _area_weighted_normals(pos_arr, t0, t1, t2, tri_flat, nv)
    if same_pos:
        valid = l0 > 1e-12
    else:
        n1x, n1y, n1z, l1 = _area_weighted_normals(dmg_arr, t0, t1, t2, tri_flat, nv)
        valid = (l0 > 1e-12) & (l1 > 1e-12)
    d0 = np.full(nv, 128, dtype=np.uint8)
    d1 = np.full(nv, 128, dtype=np.uint8)
    if valid.any():
        vi = np.flatnonzero(valid)
        b0 = u8[offs[vi]]
        b1 = u8[offs[vi] + 1]
        two_pi = 2.0 * math.pi
        a0 = b0.astype(np.float64) / 255.0 * two_pi - math.pi
        a1 = b1.astype(np.float64) / 255.0 * two_pi - math.pi
        sa0 = _SN_SIN[b0]
        vnx, vny, vnz = sa0 * _SN_SIN[b1], _SN_COS[b0], sa0 * _SN_COS[b1]
        if not same_pos:
            il0, il1 = 1.0 / l0[vi], 1.0 / l1[vi]
            _rotate_normals_rodrigues(
                vnx,
                vny,
                vnz,
                (n0x[vi] * il0, n0y[vi] * il0, n0z[vi] * il0),
                (n1x[vi] * il1, n1y[vi] * il1, n1z[vi] * il1),
            )
        dp = ((np.arccos(np.clip(vny, -1.0, 1.0)) - a0) + math.pi) % two_pi - math.pi
        da = ((np.arctan2(vnx, vnz) - a1) + math.pi) % two_pi - math.pi
        d0[vi] = np.clip(np.rint((dp + math.pi) / two_pi * 255.0), 0.0, 255.0).astype(np.uint8)
        d1[vi] = np.clip(np.rint((da + math.pi) / two_pi * 255.0), 0.0, 255.0).astype(np.uint8)
    u8[offs + 2] = d0
    u8[offs + 3] = d1


_EXPOSED_TAGS_U32 = {struct.unpack("<I", struct.pack("<2e", *uv))[0]: tag for tag, uv in EXPOSED_SENTINEL.items()}
_EXPOSED_SENTINEL_ARR = np.sort(np.array(list(_EXPOSED_TAGS_U32), dtype=np.uint32))
_EXPOSED_MIN_U32 = np.uint32(int(_EXPOSED_SENTINEL_ARR[0]))
_EXPOSED_MAX_U32 = np.uint32(int(_EXPOSED_SENTINEL_ARR[-1]))


VOTE_BLOCK = 4  # DamagePlan._votes: candidates are found per block of this many cells a side
VOTE_CHUNK = 400_000  # DamagePlan._votes: candidates scored at once


def _exposed_boxes_from_secs(sec_boxes: list[tuple[str, Box]], engine: str | None) -> dict[str, Box]:
    exposed_boxes: dict[str, Box] = {}
    for name in ("hood", "trunk"):
        box = Box.of([p for n, b in sec_boxes if n.startswith(name) for p in (b.lo, b.hi)])
        if box is not None:
            exposed_boxes[name] = box
    for kind, is_panel, axis, sign, _, reach in exposed_zones(engine):
        box = Box.of([p for n, b in sec_boxes if is_panel(n) for p in (b.lo, b.hi)])
        if box is None:
            continue
        lo, hi = list(box.lo), list(box.hi)
        if kind in ("bay", "boot"):
            lo[1] -= BAY_DEPTH if kind == "bay" else BOOT_DEPTH
        elif sign > 0:
            hi[axis] = lo[axis] + reach
        else:
            lo[axis] = hi[axis] - reach
        exposed_boxes[kind] = Box(tuple(lo), tuple(hi))
    return exposed_boxes


def _body_boxes(body, place, engine: str | None) -> tuple[Box | None, Box | None, dict[str, Box]]:
    """(forza_box, forza_hull_box, exposed_boxes) computed in a single pass over lods[0]."""
    from dsfforza.formats.carbin import pool_arrays

    lod0 = min(sub.lod for s in body for sub in s.subsections if sub.lod > 0)
    has_fast = hasattr(place, "dy") and hasattr(place, "dz")
    dy = place.dy if has_fast else 0.0
    dz = place.dz if has_fast else 0.0
    sec_boxes: list[tuple[str, Box]] = []
    all_pts_chunks: list[np.ndarray] = []
    for s in body:
        used_by_pool: dict[int, tuple[object, list[np.ndarray]]] = {}
        for sub in s.subsections:
            if sub.lod != lod0:
                continue
            t_arr = sub.tri_array()
            if len(t_arr):
                pool = s.vertices_for(sub)
                used_by_pool.setdefault(id(pool), (pool, []))[1].append(t_arr.ravel())
        if not used_by_pool:
            continue
        sec_chunks = []
        for pool, idx_list in used_by_pool.values():
            u_idx = np.unique(idx_list[0] if len(idx_list) == 1 else np.concatenate(idx_list))
            p_pos = pool_arrays(pool)[0][u_idx]
            placed = (
                np.column_stack((-p_pos[:, 0], p_pos[:, 1] + dy, -p_pos[:, 2] + dz))
                if has_fast
                else np.array([place.point(p) for p in p_pos.tolist()], dtype=np.float64)
            )
            sec_chunks.append(placed)
        sec_arr = sec_chunks[0] if len(sec_chunks) == 1 else np.concatenate(sec_chunks, axis=0)
        if len(sec_arr):
            lo_s, hi_s = sec_arr.min(axis=0), sec_arr.max(axis=0)
            sec_boxes.append(
                (
                    s.name.lower(),
                    Box(
                        (float(lo_s[0]), float(lo_s[1]), float(lo_s[2])),
                        (float(hi_s[0]), float(hi_s[1]), float(hi_s[2])),
                    ),
                )
            )
            all_pts_chunks.append(sec_arr)
    forza_box = Box.of([p for _, b in sec_boxes for p in (b.lo, b.hi)])
    if all_pts_chunks:
        all_pts = all_pts_chunks[0] if len(all_pts_chunks) == 1 else np.concatenate(all_pts_chunks, axis=0)
        forza_hull_box = trimmed_box(np.unique(all_pts + 0.0, axis=0))
    else:
        forza_hull_box = None
    return forza_box, forza_hull_box, _exposed_boxes_from_secs(sec_boxes, engine)


def _box_corners(box: Box) -> list[tuple[float, float, float]]:
    lo, hi = box.lo, box.hi
    return [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]


def _box_surface_tris(box: Box) -> np.ndarray:
    """12 outward-facing surface triangles (12, 3, 3) of an axis-aligned Box."""
    x0, y0, z0 = box.lo
    x1, y1, z1 = box.hi
    return np.array(
        [
            ((x1, y0, z0), (x1, y1, z0), (x1, y1, z1)),
            ((x1, y0, z0), (x1, y1, z1), (x1, y0, z1)),
            ((x0, y0, z1), (x0, y1, z1), (x0, y1, z0)),
            ((x0, y0, z1), (x0, y1, z0), (x0, y0, z0)),
            ((x0, y1, z0), (x0, y1, z1), (x1, y1, z1)),
            ((x0, y1, z0), (x1, y1, z1), (x1, y1, z0)),
            ((x0, y0, z1), (x0, y0, z0), (x1, y0, z0)),
            ((x0, y0, z1), (x1, y0, z0), (x1, y0, z1)),
            ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1)),
            ((x0, y0, z1), (x1, y1, z1), (x0, y1, z1)),
            ((x1, y0, z0), (x0, y0, z0), (x0, y1, z0)),
            ((x1, y0, z0), (x0, y1, z0), (x1, y1, z0)),
        ],
        dtype=np.float64,
    )


def _build_host_free_field(panels: dict[tuple, Panel], layout, upvh_data: bytes) -> HostField:
    """Build a donor-free HostField purely from Forza panel boxes and shut-line triangles
    (zero reads of any donor MODL vertex/index buffer, s12, or UV1)."""
    from dsfforza.convert.damage.hierarchy_gen import _glass_side

    h = upvh_mod.parse(upvh_data)
    body_box = layout.body_box
    centre = np.asarray(body_box.centre, dtype=np.float64)
    half_size = np.maximum(np.asarray(body_box.size, dtype=np.float64) * 0.5, 1e-3)

    points: list[tuple[float, float, float]] = []
    disp: list[tuple[float, float, float]] = []
    pairs_out: list[tuple[int, int]] = []
    by_pair: dict[tuple[int, int], Grid] = {}
    pair_box_cache: dict[tuple[int, int], Box] = {}
    all_norm: list[tuple[float, float, float]] = []
    tris: list[tuple] = []

    for pair, panel in sorted(panels.items()):
        if panel.role == 8:
            side = _glass_side(h, panel.record)
            spec = layout.windscreen if side == "front" else layout.rear_glass
            box = spec[0] if spec is not None else None
        else:
            box = layout.panels.get(panel.role)
        if box is None:
            continue
        pair_box_cache[pair] = box
        corners = _box_corners(box)
        base_idx = len(points)
        norm_c = [tuple(((corners[i][a] - centre[a]) / half_size[a]) for a in range(3)) for i in range(len(corners))]
        points.extend(corners)
        disp.extend([(0.0, 0.0, 0.0)] * len(corners))
        pairs_out.extend([pair] * len(corners))
        all_norm.extend(norm_c)
        by_pair[pair] = Grid(norm_c, list(range(base_idx, base_idx + len(corners))))

        if panel.role not in BODY:
            continue
        is_paint = panel.role != 37
        raw_tris = None if panel.role == 37 else layout.panel_tris.get(panel.role)
        tri_arr = raw_tris if (raw_tris is not None and len(raw_tris)) else _box_surface_tris(box)
        e1 = tri_arr[:, 1] - tri_arr[:, 0]
        e2 = tri_arr[:, 2] - tri_arr[:, 0]
        cr = np.cross(e1, e2)
        clen = np.sqrt((cr * cr).sum(axis=1))
        valid = clen > 1e-12
        if not valid.any():
            continue
        t_ok = tri_arr[valid]
        n_ok = cr[valid] / clen[valid, None]
        nt = (t_ok - centre) / half_size
        nt_list = nt.tolist()
        nm_list = n_ok.tolist()
        for tri_c, nm in zip(nt_list, nm_list, strict=True):
            tris.append(
                (
                    (
                        (tri_c[0][0], tri_c[0][1], tri_c[0][2]),
                        (tri_c[1][0], tri_c[1][1], tri_c[1][2]),
                        (tri_c[2][0], tri_c[2][1], tri_c[2][2]),
                    ),
                    pair,
                    (nm[0], nm[1], nm[2]),
                    is_paint,
                )
            )

    f = HostField(
        points=points,
        disp=disp,
        pairs=pairs_out,
        box=body_box,
        by_pair=by_pair,
        all_grid=Grid(all_norm, list(range(len(all_norm)))) if all_norm else None,
        uv1=None,
        local=set(),
        tris=tris,
    )
    f._pair_box_cache = pair_box_cache
    return f


def _remap_host_free_field(f: HostField, moved: np.ndarray) -> HostField:
    """Remap all panel pair keys in a host-free HostField after UPVH renumbering."""

    def mp(pair: tuple[int, int]) -> tuple[int, int]:
        return (int(moved[0, pair[0]]), int(moved[1, pair[1]]))

    out = HostField(
        points=f.points,
        disp=f.disp,
        pairs=[mp(p) for p in f.pairs],
        box=f.box,
        by_pair={mp(k): v for k, v in f.by_pair.items()},
        all_grid=f.all_grid,
        uv1=None,
        local=set(),
        tris=[(corners, mp(pair), nrm, is_paint) for corners, pair, nrm, is_paint in f.tris],
    )
    old_cache = f.__dict__.get("_pair_box_cache")
    if old_cache is not None:
        out._pair_box_cache = {mp(k): v for k, v in old_cache.items()}
    return out


class DamagePlan:
    """Everything the damage conversion needs from the host, read before the
    converter replaces the host's geometry."""

    independent: panel_binding.Allocation | None = None
    _host_free_mesh: bool = False

    def __init__(
        self,
        stream,
        full,
        exterior,
        car,
        place,
        opts: DamageOptions | None = None,
        log=print,
        interior=None,
        engine: str | None = None,
        *,
        host_cache: dict | None = None,
        exclude_box_sections: frozenset[str] = frozenset(),
        host_free_layout=None,
    ):
        from dsfforza.convert import forza2dsf

        self.f2d = forza2dsf
        self.opts = opts or DamageOptions()
        self.place = place
        self.car = car
        # Fallback to self.opts.engine (e.g. FH4 where opts.gamedbs is withheld) drives
        # _patch_markers only; an explicit `engine` argument always wins.
        self.engine = engine or self.opts.engine
        self.log = log
        self._host_free_mesh = host_free_layout is not None
        self._hf_panel_boxes: dict[int, Box] = dict(host_free_layout.panels) if host_free_layout is not None else {}
        nonr = child(full, "NONR")
        self._entries = stream, full, exterior, interior
        self.upvh = payload(stream, child(nonr, "UPVH"))
        self._init_host_fields(stream, full, exterior, interior, nonr, host_cache, host_free_layout)
        self.chassis = (0, 0) if (0, 0) in self.panels else min(self.panels)
        # The Forza car's box (placed), over its finest body LOD, plus projection boxes for
        # exposed inner geometry (split_exposed, _expose).
        self._host_cache, self._exclude_box_sections = host_cache, frozenset(exclude_box_sections)
        box_body = [s for s in car.body if s.name not in exclude_box_sections] if exclude_box_sections else car.body
        # Intentionally pass the explicit `engine` argument (not `self.engine`) to
        # _body_boxes so exposed-bay projection boxes stay matched with
        # forza2dsf/conversion.py's damage.split_exposed(..., engine=...) until FH4
        # exposed-bay wiring lands in a separate PR.
        if host_cache is not None:
            box_key = ("dmg_boxes", tuple(id(s) for s in box_body), place.dy, place.dz, engine)
            boxes_hit = host_cache.get(box_key)
            if boxes_hit is None:
                boxes_hit = _body_boxes(box_body, place, engine)
                host_cache[box_key] = boxes_hit
            self.forza_box, self.forza_hull_box, self.exposed_boxes = boxes_hit
            self._grids = host_cache.setdefault("_dmg_grids", {})
            self._motion = host_cache.setdefault("_dmg_motion", {})
            box_ns = (self.forza_box.lo, self.forza_box.hi)
            self._disp_cache = host_cache.setdefault(("_dmg_disp_cache", box_ns, self.opts.k), {})
            self._uv1_cache = host_cache.setdefault(("_dmg_uv1_cache", box_ns), {})
        else:
            self.forza_box, self.forza_hull_box, self.exposed_boxes = _body_boxes(box_body, place, engine)
            self._grids: dict[tuple, Grid] = {}
            self._motion: dict = {}  # _field_token(HostField) -> {frozenset of roles: median host border crush}
        self._assign: dict[tuple, dict] = {}
        self._members: dict[tuple, dict] = {}
        self.boxes: dict[tuple, list] = defaultdict(list)  # pair -> placed points (finest LOD built)
        self.drawn: set = set()  # pairs given geometry in any LOD built so far
        self._boxes_lod: int | None = None
        self._seam: dict = {}  # quantised position -> rigid panels sharing it (current LOD)
        self._seam_written: set = set()  # (field, position) given a shared crushed position
        self._seam_rep: dict = {}  # quantised position -> its near-coincident group's position
        self._seam_paint: set = set()  # quantised positions on body paint (the outer skin)
        self._pin_near: dict = {}  # pair -> {cell: [pinned seam points in 27-cell neighborhood]}
        self.swinging: set = set()  # doors/wings that are Forza parts (assignment): own transform slot
        self.report: dict = {"panels": {}}
        self._mirror_plan_report: dict = {}

    def _init_host_fields(self, stream, full, exterior, interior, nonr, host_cache, host_free_layout) -> None:
        """Initialise panel map and crush/UV1 fields from either Forza layout (host-free) or the donor."""
        if self._host_free_mesh:
            self.panels = host_panels(self.upvh, payload(stream, child(nonr, "MODL")))
            self.full_field = self.ext_field = _build_host_free_field(self.panels, host_free_layout, self.upvh)
            self.int_uv1 = None
            return
        cache_key = None
        if host_cache is not None:
            cache_key = (
                "damage_host",
                frozenset(local_materials(stream, full)),
                frozenset(local_materials(stream, exterior)),
                interior is not None,
            )
            cached = host_cache.get(cache_key)
        else:
            cached = None
        if cached is not None:
            self.panels, self.full_field, self.ext_field, self.int_uv1, int_local = cached
            if int_local is not None:
                self.int_local = int_local
            return
        self.panels = host_panels(self.upvh, payload(stream, child(nonr, "MODL")))
        self.full_field, self.ext_field, self.int_uv1 = host_setup(stream, full, exterior, interior)
        int_local = local_materials(stream, interior) if interior is not None else None
        if int_local is not None:
            self.int_local = int_local
        if host_cache is not None and cache_key is not None:
            host_cache[cache_key] = (self.panels, self.full_field, self.ext_field, self.int_uv1, int_local)

    def bind_panels(self, groups: tuple[panel_binding.PanelGroup, ...], *, seed: bytes) -> bool:
        """Install the complete plan before the first lighting or geometry assignment."""
        if not groups:
            return False
        if self._assign or self.independent:
            raise ValueError("bind panels once, before assigning geometry")
        stream, full, exterior, interior = self._entries
        nonr = child(full, "NONR")
        modl = child(nonr, "MODL")
        try:
            allocation = self._allocate_panels(groups, payload(stream, modl), seed)
            panels = host_panels(allocation.hierarchy, allocation.modl)
            identity = np.tile(np.arange(256, dtype=np.uint8), (2, 1))
            if not np.array_equal(allocation.moved, identity):
                if self._host_free_mesh:
                    self.full_field = self.ext_field = _remap_host_free_field(self.full_field, allocation.moved)
                else:
                    fields = panel_binding.rebind_fields(stream, (full, exterior, interior), allocation.moved)
                    self.full_field, self.ext_field, self.int_uv1 = fields
        except (ValueError, OverflowError) as exc:
            self.report["independent_panels"] = {"fallback": str(exc)}
            return False
        self.independent = allocation
        self.upvh = child(nonr, "UPVH").payload = allocation.hierarchy
        modl.payload = allocation.modl
        self.panels = panels
        # Source ownership and numbering can change between budget retries.
        # Do not read or populate assignment or field caches for another plan.
        self._host_cache = None
        self._motion, self._grids, self._disp_cache, self._uv1_cache = {}, {}, {}, {}
        unique_owners = sorted(set(allocation.owners.values()))
        self.report["independent_panels"] = {
            "owner": unique_owners[0] if len(unique_owners) == 1 else unique_owners,
            "groups": [
                {
                    "sections": group.sections,
                    "pair": pair,
                    "owner": allocation.owners[pair],
                    "owner_role": group.owner_role,
                    "part": panels[pair].part,
                    "hinge": panels[pair].record.hinge,
                }
                for pair, group in allocation.groups.items()
            ],
        }
        return True

    def _allocate_panels(self, groups, modl, seed):
        from dsfforza.formats import panel_animation

        roles = {g.owner_role for g in groups}
        if (
            124 in roles
            and not getattr(getattr(self.car, "scene", None), "panel_groups", None)
            and wing_articulated(self.car.folder) is not True
        ):
            raise ValueError("no in-race source wing")
        r37_groups = [g for g in groups if g.owner_role == 37]
        hl_groups = [g for g in r37_groups if any(t.kind == panel_animation.POPUP_HEADLAMP for t in g.tracks)]
        if (
            hl_groups
            and not getattr(getattr(self.car, "scene", None), "panel_groups", None)
            and headlight_articulated(self.car.folder) is not True
        ):
            # Allow geometry-derived FM4 pure-hinge pop-up groups only when every
            # target section is an explicit `<base>down` paired with `<base>up` in
            # `self.car.sections` (#940).
            from dsfforza.convert import active_aero

            pair_downs, _ = active_aero.popup_swap_pairs(
                getattr(self.car, "sections", ()), self.car.body, self.car.folder
            )
            hl_sections = {name for g in hl_groups for name in g.sections}
            if not hl_sections or not hl_sections <= set(pair_downs):
                raise ValueError("no in-race source headlight")
        swap_groups = [g for g in r37_groups if any(t.kind == panel_animation.POPUP_SWAP for t in g.tracks)]
        if swap_groups and not (any(g.vmask == 0xFFFF for g in swap_groups) and any(g.vmask == 0 for g in swap_groups)):
            raise ValueError("mesh-swap pop-up requires both stowed (0xFFFF) and raised (0x0000) groups")
        panel_binding.validate_groups(groups, self.car.body)
        allocation = panel_binding.allocate(self.upvh, modl, groups, seed)
        for owner in set(allocation.owners.values()):
            if owner not in self.full_field.by_pair:
                raise ValueError(f"no donor geometry for panel collision owner {owner}")
        return allocation

    def _bodyless_child(self, pair):
        return bool(self.independent and pair in self.independent.groups and pair != self.independent.owners[pair])

    def _box_owner(self, pair):
        """Damage-box owner for `pair`, or None for hidden raised pop-up swap panels (vmask == 0)."""
        if not self.independent:
            return pair
        group = self.independent.groups.get(pair)
        if group is not None and group.vmask == 0:
            return None
        return self.independent.owners[pair] if pair in self.independent.groups else pair

    def _record_box(self, pair, pts) -> None:
        owner = self._box_owner(pair)
        if owner is not None:
            self.boxes[owner] += pts

    def panel_skin(self, skin: dict[str, bytes] | None) -> dict[str, bytes]:
        """Also bind the shadow pass, which bypasses _geometry."""
        from dsfforza.convert.forza2dsf.vertices import RIGID

        result = dict(skin or {})
        if self.independent:
            for name, pair in self.independent.sections.items():
                result[name] = bytes(pair) + result.get(name, RIGID)[2:]
        return result

    # -- panel lookup --
    def panels_with(self, roles) -> list[Panel]:
        # Keep stationary geometry out of moving panels and reserved spoiler boxes.
        reserved = (*self.independent.groups, *self.independent.reserved_owners) if self.independent else ()
        return [p for p in self.panels.values() if p.role in roles and p.pair not in reserved]

    def _partner(self, pair) -> tuple | None:
        """The other side's panel of a sided role (mirror +x for mirror -x)."""
        p = self.panels.get(pair)
        role = SIDE_PARTNER.get(p.role) if p is not None else None
        cands = sorted(q.pair for q in self.panels_with((role,))) if role is not None else []
        return cands[0] if cands else None

    def _source(self, f: HostField, pair) -> tuple[tuple | None, bool]:
        """(the panel whose host vertices in `f` stand for `pair`, mirrored in x).
        A sided panel the host has a record for but no vertices in this entry's
        part 0 (278's full entry has no +x mirror; its exterior has) borrows its
        partner's, mirrored."""
        if pair in f.by_pair:
            return pair, False
        partner = self._partner(pair)
        if partner is not None and partner in f.by_pair:
            return partner, True
        return None, False

    def _host_box(self, pair, f: HostField | None = None) -> Box | None:
        f = f or self.full_field
        src, flip = self._source(f, pair)
        if src is None:
            return None
        box_cache = f.__dict__.setdefault("_pair_box_cache", {})
        box = box_cache.get(src)
        if box is None:
            box = Box.of(f.points[n] for n in f.by_pair[src].values)
            box_cache[src] = box
        return Box((-box.hi[0], box.lo[1], box.lo[2]), (-box.lo[0], box.hi[1], box.hi[2])) if flip else box

    def _forza_norm(self, p):
        c, s = self.forza_box.centre, self.forza_box.size
        return tuple((p[a] - c[a]) / (s[a] / 2) for a in range(3))

    def _nearest_pair(self, p_dsf, allowed: set, f: HostField, normal=None, paint: bool = False) -> tuple | None:
        """The panel of the host surface nearest to a placed point: a vote of
        the 3 host triangles (of the allowed panels) closest to it in
        normalised coordinates, by surface distance plus PANEL_FACING per unit
        of normal mismatch. Host triangles, not vertices: the host's door skins
        are large triangles with vertices only at their edges, so a point
        mid-door was nearer to vertices of the chassis behind it (door jambs,
        cabin), and the vertex vote put chassis islands into the M5's door
        skins, which tore open when crushed (testdrive3). A paint triangle
        votes among the host's paint triangles first: the outer skins are
        shared paint, while the structure a few centimetres under them (the
        front structure under the M5's wings) is trim or the host's own
        chassis texture."""
        return self._nearest_pairs([p_dsf], allowed, f, [normal], [paint])[0]

    def _nearest_pairs(self, points, allowed: set, f: HostField, normals, paints) -> list:
        """_nearest_pair for many points at once (_votes)."""
        n = len(points)
        if not n:
            return []
        pts_arr = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        good_arr = np.fromiter((bool(nm) for nm in normals), dtype=bool, count=n)
        nrms_arr = np.array([nm if nm else (0.0, 0.0, 0.0) for nm in normals], dtype=np.float64).reshape(-1, 3)
        paint_arr = np.asarray(paints, dtype=bool)
        return self._nearest_pairs_arrays(pts_arr, allowed, f, nrms_arr, good_arr, paint_arr)

    def _nearest_pairs_arrays(
        self,
        pts_arr: np.ndarray,
        allowed: set,
        f: HostField,
        nrms_arr: np.ndarray,
        good_arr: np.ndarray,
        paint_arr: np.ndarray,
    ) -> list:
        """Array-native _nearest_pairs avoiding Python tuple boxing."""
        n = len(pts_arr)
        out: list = [None] * n
        if not n:
            return out
        if paint_arr.any():
            ask = np.flatnonzero(paint_arr)
            index = self._tri_index(f, allowed, paint=True)
            got = self._votes_arrays(index, f, pts_arr[ask], nrms_arr[ask], good_arr[ask], PAINT_REACH)
            todo_list: list[int] = []
            for idx_i, pair in zip(ask.tolist(), got, strict=True):
                if pair is not None:
                    out[idx_i] = pair
                else:
                    todo_list.append(idx_i)
            non_paint = np.flatnonzero(~paint_arr)
            if todo_list and len(non_paint):
                todo = np.sort(np.concatenate((non_paint, np.asarray(todo_list, dtype=np.intp))))
            elif todo_list:
                todo = np.asarray(todo_list, dtype=np.intp)
            else:
                todo = non_paint
        else:
            todo = np.arange(n, dtype=np.intp)
        if len(todo):
            index = self._tri_index(f, allowed)
            if len(todo) == n:
                return self._votes_arrays(index, f, pts_arr, nrms_arr, good_arr)
            got = self._votes_arrays(index, f, pts_arr[todo], nrms_arr[todo], good_arr[todo])
            for idx_i, pair in zip(todo.tolist(), got, strict=True):
                out[idx_i] = pair
        return out

    @staticmethod
    def _vote_candidates(qt, lo_cols, hi_cols, rmax: int):
        """Group query cells by VOTE_BLOCK and find candidate triangles within rmax rings."""
        lo0, lo1, lo2 = lo_cols
        hi0, hi1, hi2 = hi_cols
        qb = qt // VOTE_BLOCK
        if int(qt.min()) >= -500 and int(qt.max()) <= 500:
            packed = (
                ((qb[:, 0] + 512) << 50)
                | ((qb[:, 1] + 512) << 40)
                | ((qb[:, 2] + 512) << 30)
                | ((qt[:, 0] + 512) << 20)
                | ((qt[:, 1] + 512) << 10)
                | (qt[:, 2] + 512)
            )
            upacked, first_idx, inv = np.unique(packed, return_index=True, return_inverse=True)
            ub = upacked >> 30
            bounds = np.flatnonzero(ub[1:] != ub[:-1]) + 1
            ukeys = qt[first_idx]
        else:
            ukeys, inv = np.unique(np.hstack((qb, qt)), axis=0, return_inverse=True)
            inv = inv.reshape(-1)
            bounds = np.flatnonzero((ukeys[1:, :3] != ukeys[:-1, :3]).any(axis=1)) + 1
            ukeys = ukeys[:, 3:]
        found = []
        for k0, k1 in itertools.pairwise([0, *bounds.tolist(), len(ukeys)]):
            kk = ukeys[k0:k1]
            k0c, k1c, k2c = kk[:, 0], kk[:, 1], kk[:, 2]
            near = np.flatnonzero(
                (lo0 <= int(k0c.max()) + rmax)
                & (lo1 <= int(k1c.max()) + rmax)
                & (lo2 <= int(k2c.max()) + rmax)
                & (hi0 >= int(k0c.min()) - rmax)
                & (hi1 >= int(k1c.min()) - rmax)
                & (hi2 >= int(k2c.min()) - rmax)
            )
            if not len(near):
                continue
            dl0 = lo0[near][None, :] - k0c[:, None]
            dh0 = k0c[:, None] - hi0[near][None, :]
            dl1 = lo1[near][None, :] - k1c[:, None]
            dh1 = k1c[:, None] - hi1[near][None, :]
            dl2 = lo2[near][None, :] - k2c[:, None]
            dh2 = k2c[:, None] - hi2[near][None, :]
            dmin = np.maximum(
                np.maximum(np.maximum(dl0, dh0), 0),
                np.maximum(np.maximum(np.maximum(dl1, dh1), 0), np.maximum(np.maximum(dl2, dh2), 0)),
            )
            kp, tp = np.nonzero(dmin <= rmax)  # grouped by cell
            if not len(kp):
                continue
            dmax = np.maximum(
                np.maximum(np.abs(dl0[kp, tp]), np.abs(dh0[kp, tp])),
                np.maximum(
                    np.maximum(np.abs(dl1[kp, tp]), np.abs(dh1[kp, tp])),
                    np.maximum(np.abs(dl2[kp, tp]), np.abs(dh2[kp, tp])),
                ),
            )
            found.append((kp + k0, near[tp], dmin[kp, tp], dmax))
        return ukeys, inv, found

    @staticmethod
    def _pick_vote_winners(sel, g, t, dlo, dhi, score, bad, limit, rmax: int, rank, pairs, reach, out):
        """Find each point's stop ring and tally the three best votes within reach.
        Returns indices of undecided points in `sel`."""
        stop = np.full(len(sel), -1)
        in_lim = np.flatnonzero(score <= limit[rmax])
        if len(in_lim):
            g_l, s_l, dlo_l, dhi_l = g[in_lim], score[in_lim], dlo[in_lim], dhi[in_lim]
            for r in range(rmax + 1):
                mult = np.clip(np.minimum(dhi_l, r) - dlo_l + 1, 0, None) * (s_l <= limit[r])
                stop[(stop < 0) & (np.bincount(g_l, weights=mult, minlength=len(sel)) >= 3)] = r
                if (stop >= 0).all():
                    break
        undec = sel[(stop < 0) & ~bad]
        if not len(in_lim):
            return undec
        ring = stop[g_l]
        mult = np.clip(np.minimum(dhi_l, ring) - dlo_l + 1, 0, None)
        ok_l = np.flatnonzero((ring >= 0) & ~bad[g_l] & (mult > 0) & (s_l <= limit[ring]))
        if not len(ok_l):
            return undec
        t_ok = t[in_lim[ok_l]]
        s_ok = s_l[ok_l]
        g_ok = g_l[ok_l]
        m_ok = mult[ok_l]
        order = np.lexsort((rank[t_ok], s_ok, g_ok))
        gp, mp, sp, tp = g_ok[order], m_ok[order], s_ok[order], t_ok[order]
        acc = np.cumsum(mp)
        start = np.searchsorted(gp, gp)  # each point's first entry
        take = np.minimum(mp, 3 - (acc - mp - (acc[start] - mp[start])))
        keep = take > 0
        if reach is not None:
            keep &= sp <= reach
        best: dict[int, list] = defaultdict(list)
        for j, s, n, c in zip(
            gp[keep].tolist(), sp[keep].tolist(), tp[keep].tolist(), take[keep].tolist(), strict=True
        ):
            best[j] += [(s, pairs[n])] * c
        for j, picks in best.items():
            votes = Counter()
            for s, pair in picks:
                votes[pair] += 1.0 / (s + 0.005)
            out[int(sel[j])] = votes.most_common(1)[0][0]
        return undec

    @staticmethod
    def _build_vote_accel_data(index, f: HostField):
        from dsfforza import _accel

        _, _, _, _, tri_ids, lo, hi, rank, pairs = index
        corners, tnormals, edges = _tri_arrays(f)
        corners_p = np.ascontiguousarray(np.column_stack([c[tri_ids] for c in corners]), dtype=np.float64)
        edges_p = np.ascontiguousarray(np.column_stack([e[tri_ids] for e in edges]), dtype=np.float64)
        tnormals_p = np.ascontiguousarray(np.column_stack([c[tri_ids] for c in tnormals]), dtype=np.float64)
        lo_p = np.ascontiguousarray(lo, dtype=np.int64)
        hi_p = np.ascontiguousarray(hi, dtype=np.int64)
        rank_p = np.ascontiguousarray(rank, dtype=np.int32)
        uniq_pairs: list = []
        pair_map: dict = {}
        pair_ids = np.empty(len(pairs), dtype=np.int32)
        for idx_p, pr in enumerate(pairs):
            pid = pair_map.get(pr)
            if pid is None:
                pid = len(uniq_pairs)
                pair_map[pr] = pid
                uniq_pairs.append(pr)
            pair_ids[idx_p] = pid
        tri_data = (corners_p, edges_p, tnormals_p, lo_p, hi_p, rank_p, pair_ids)
        handle = _accel.damage_votes_create(tri_data)
        return tri_data, uniq_pairs, handle

    def _get_vote_accel_entry(self, index, f: HostField):
        sig = f.__dict__.get("_tri_index_sig", {}).get(id(index))
        if sig is not None:
            sig_cache = f.__dict__.setdefault("_vote_accel_sig", {})
            entry = sig_cache.get(sig)
            if entry is None:
                entry = self._build_vote_accel_data(index, f)
                if len(sig_cache) >= 32:
                    for old in sig_cache.values():
                        if old[2] is not None:
                            old[2].close()
                    sig_cache.clear()
                sig_cache[sig] = entry
            return entry
        vote_cache = f.__dict__.setdefault("_vote_accel_cache", {})
        vkey = id(index)
        vdata = vote_cache.get(vkey)
        if vdata is None or vdata[0] is not index:
            tri_data, uniq_pairs, handle = self._build_vote_accel_data(index, f)
            vdata = (index, tri_data, uniq_pairs, handle)
            if len(vote_cache) >= 32:
                for old in vote_cache.values():
                    if len(old) > 3 and old[3] is not None:
                        old[3].close()
                vote_cache.clear()
            vote_cache[vkey] = vdata
        return vdata[1], vdata[2], vdata[3]

    def _votes_accel(
        self,
        index,
        f: HostField,
        pts_arr: np.ndarray,
        nrm: np.ndarray,
        has: np.ndarray,
        q: np.ndarray,
        reach: float | None,
    ) -> list | None:
        """Accelerated path for _votes using dsff_accel.damage_votes; returns None if unavailable."""
        from dsfforza import _accel

        if _accel.load() is None:
            return None
        cell = index[0]
        tri_data, uniq_pairs, handle = self._get_vote_accel_entry(index, f)
        if handle is not None and not handle.closed:
            fast = _accel.damage_votes_query(handle, q, has, nrm, cell, PANEL_FACING, reach)
        else:
            fast = _accel.damage_votes(tri_data, q, has, nrm, cell, PANEL_FACING, reach)
        if fast is None:
            return None
        out_pair, out_slow = fast
        out: list = [uniq_pairs[pid] if pid >= 0 else None for pid in out_pair.tolist()]
        if out_slow.any():
            for i in np.flatnonzero(out_slow).tolist():
                p_i = tuple(pts_arr[i].tolist())
                n_i = tuple(nrm[i].tolist()) if bool(has[i]) else None
                out[i] = self._vote(index, f, p_i, n_i, reach)
        return out

    def _votes(self, index, f: HostField, points, normals, reach: float | None = None) -> list:
        """_vote for many points at once, with the same result for each."""
        if index is None or not points:
            return [None] * len(points)
        pts_arr = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        has = np.fromiter((bool(n) for n in normals), dtype=bool, count=len(normals))
        nrm = np.array([n if n else (0.0, 0.0, 0.0) for n in normals], dtype=np.float64).reshape(-1, 3)
        return self._votes_arrays(index, f, pts_arr, nrm, has, reach)

    def _votes_arrays(
        self,
        index,
        f: HostField,
        pts_arr: np.ndarray,
        nrm: np.ndarray,
        has: np.ndarray,
        reach: float | None = None,
    ) -> list:
        """Array-native _votes: same result per point as _vote."""
        n_pts = len(pts_arr)
        out: list = [None] * n_pts
        if index is None or not n_pts:
            return out
        cell, _, _, _, tri_ids, lo, hi, rank, pairs = index
        if "_forza_norm" not in self.__dict__ and hasattr(self, "forza_box"):
            fc = np.asarray(self.forza_box.centre, dtype=np.float64)
            fhs = np.asarray(self.forza_box.size, dtype=np.float64) / 2.0
            q = np.ascontiguousarray((pts_arr - fc) / fhs, dtype=np.float64)
        else:
            q = np.array([self._forza_norm(tuple(p)) for p in pts_arr.tolist()], dtype=np.float64).reshape(-1, 3)
        fast_out = self._votes_accel(index, f, pts_arr, nrm, has, q, reach)
        if fast_out is not None:
            return fast_out
        qkey = np.floor(q / cell).astype(np.int64)
        corners, tnormals, edges = _tri_arrays(f)
        corners = tuple(c[tri_ids] for c in corners)
        edges = tuple(e[tri_ids] for e in edges)
        tnormals = tuple(c[tri_ids] for c in tnormals)
        lo_cols = (lo[:, 0], lo[:, 1], lo[:, 2])
        hi_cols = (hi[:, 0], hi[:, 1], hi[:, 2])
        limit = np.array([r * cell for r in range(8)])  # _vote's r * cell
        todo, slow = np.arange(n_pts), []
        for rmax in VOTE_RINGS:
            undecided = []
            ukeys, inv, found = self._vote_candidates(qkey[todo], lo_cols, hi_cols, rmax)
            if not found:
                (undecided if rmax < VOTE_RINGS[-1] else slow).append(todo)
                todo = np.concatenate(undecided) if undecided else np.empty(0, dtype=np.intp)
                if not len(todo):
                    break
                continue
            kp, ct, cdlo, cdhi = (np.concatenate(a) for a in zip(*found, strict=True))
            cnt = np.bincount(kp, minlength=len(ukeys))
            kstart = np.cumsum(cnt) - cnt
            # The points by cell, in chunks of about VOTE_CHUNK candidates.
            rows = np.argsort(inv, kind="stable")
            lens = cnt[inv[rows]]
            total_cands = int(lens.sum(dtype=np.int64))
            ends = np.searchsorted(
                np.cumsum(lens, dtype=np.int64),
                np.arange(VOTE_CHUNK, total_cands, VOTE_CHUNK, dtype=np.int64),
            )
            for rs in np.split(rows, np.unique(ends)):
                if not len(rs):
                    continue
                sel, lk = todo[rs], inv[rs]
                lens = cnt[lk]
                first = np.cumsum(lens) - lens
                g = np.repeat(np.arange(len(sel), dtype=np.intp), lens.astype(np.intp, copy=False))
                at = np.arange(int(lens.sum())) - np.repeat(first - kstart[lk], lens.astype(np.intp, copy=False))
                t, dlo, dhi = ct[at], cdlo[at], cdhi[at]
                pt = sel[g]
                d = _closest(
                    (q[pt, 0], q[pt, 1], q[pt, 2]), *(c[t] for c in corners), edges=tuple(e[t] for e in edges)
                )[0]
                dot = nrm[pt, 0] * tnormals[0][t] + nrm[pt, 1] * tnormals[1][t] + nrm[pt, 2] * tnormals[2][t]
                score = np.sqrt(d) + np.where(has[pt], PANEL_FACING * (1 - dot), 0.0)
                bad = np.zeros(len(sel), dtype=bool)
                bad[g[~np.isfinite(score)]] = True
                undec = self._pick_vote_winners(sel, g, t, dlo, dhi, score, bad, limit, rmax, rank, pairs, reach, out)
                (undecided if rmax < VOTE_RINGS[-1] else slow).append(undec)
                slow.append(sel[bad])
            todo = np.concatenate(undecided) if undecided else todo[:0]
            if not len(todo):
                break
        for i in np.concatenate(slow).tolist() if slow else ():
            p_i = tuple(pts_arr[i].tolist())
            n_i = tuple(nrm[i].tolist()) if bool(has[i]) else None
            out[i] = self._vote(index, f, p_i, n_i, reach)
        return out

    def _vote(self, index, f: HostField, p_dsf, normal, reach: float | None = None) -> tuple | None:
        """The panel of the host triangles nearest to p_dsf (normalised distance plus a
        facing penalty), its three best scores weighted: the triangles of the grid
        cells ring by ring around p's cell (a triangle once per ring it touches), up
        to the first ring at which the third best is within reach of the ring."""
        if index is None:
            return None
        cell, cells, keys, members = self._ensure_tri_cells(index)
        q = self._forza_norm(p_dsf)
        key = tuple(int(math.floor(q[a] / cell)) for a in range(3))
        order = at = None
        scores: dict[int, tuple] = {}  # triangle -> (score, pair)
        scored = []
        for r in range(8):
            seen = set()
            if r < 3:  # the cells of the ring's shell
                for dx, dy, dz in _SHELLS[r]:
                    seen.update(cells.get((key[0] + dx, key[1] + dy, key[2] + dz), ()))
            else:  # farther out: the occupied cells by ring (Chebyshev distance), order[at[r]:at[r + 1]]
                if order is None:
                    ring = np.abs(keys - np.array(key, dtype=np.int64)).max(axis=1)
                    near = np.flatnonzero((ring >= 3) & (ring < 8))
                    near = near[ring[near].argsort()]
                    at = (np.searchsorted(ring[near], np.arange(9))).tolist()
                    order = near.tolist()
                for i in order[at[r] : at[r + 1]]:
                    seen.update(members[i])
            new = [n for n in seen if n not in scores]
            if new:
                self._score_triangles(f, q, normal, new, scores)
            scored += (scores[n] for n in seen)
            # Cells within r of q's cell cover every triangle closer than r * cell.
            if len(scored) >= 3 and sorted(scored)[2][0] <= r * cell:
                break
        if reach is not None:
            scored = [sc for sc in scored if sc[0] <= reach]
        if not scored:
            return None
        votes = Counter()
        for score, pair in sorted(scored)[:3]:
            votes[pair] += 1.0 / (score + 0.005)
        return votes.most_common(1)[0][0]

    @staticmethod
    def _score_triangles(f: HostField, q, normal, ns: list[int], out: dict) -> None:
        """out[n] = (distance from q to triangle n + facing penalty, its pair); a few
        triangles one by one, more at once (closest_on_triangles, the same floats)."""
        if len(ns) < 24:
            for n in ns:
                t = f.tris[n]
                d, _ = closest_on_triangle(q, *t[0])
                out[n] = (math.sqrt(d) + (PANEL_FACING * (1 - _dot(normal, t[2])) if normal else 0.0), t[1])
            return
        corners, normals, edges = _tri_arrays(f)
        index = np.array(ns, dtype=np.int64)
        d = _closest(q, *(c[index] for c in corners), edges=tuple(e[index] for e in edges))[0]
        score = np.sqrt(d)
        if normal:
            nx, ny, nz = (c[index] for c in normals)
            score = score + PANEL_FACING * (1 - (normal[0] * nx + normal[1] * ny + normal[2] * nz))
        else:
            score = score + 0.0
        for n, value in zip(ns, score.tolist(), strict=True):
            out[n] = (value, f.tris[n][1])

    @staticmethod
    def _ensure_tri_cells(index) -> tuple:
        """Build the cell hash grid for _vote lazily (only if the slow fallback runs)."""
        cells, keys, members = index[1].materialize()
        return index[0], cells, keys, members

    @staticmethod
    def _tri_meta(f: HostField) -> tuple:
        """Precompute per-triangle cell bounds, pairs, and paint flags once per HostField."""
        meta = f.__dict__.get("_tri_meta")
        if meta is None or meta[0] != len(f.tris):
            cell = 0.08
            n = len(f.tris)
            if n:
                corners, _, _ = _tri_arrays(f)
                ax, ay, az, bx, by, bz, cx, cy, cz = corners
                lo = np.stack(
                    (
                        np.floor(np.minimum(np.minimum(ax, bx), cx) / cell),
                        np.floor(np.minimum(np.minimum(ay, by), cy) / cell),
                        np.floor(np.minimum(np.minimum(az, bz), cz) / cell),
                    ),
                    axis=1,
                ).astype(np.int64)
                hi = np.stack(
                    (
                        np.floor(np.maximum(np.maximum(ax, bx), cx) / cell),
                        np.floor(np.maximum(np.maximum(ay, by), cy) / cell),
                        np.floor(np.maximum(np.maximum(az, bz), cz) / cell),
                    ),
                    axis=1,
                ).astype(np.int64)
            else:
                lo = np.empty((0, 3), dtype=np.int64)
                hi = np.empty((0, 3), dtype=np.int64)
            pairs_all = [t[1] for t in f.tris]
            paint_all = np.fromiter((bool(t[3]) for t in f.tris), dtype=bool, count=n)
            meta = f._tri_meta = (n, cell, lo, hi, pairs_all, paint_all)
        return meta

    def _tri_index(self, f: HostField, allowed: set, paint: bool = False):
        """Host part-0 triangles of the allowed panels (paint: only the shared
        paint ones), with cell boxes for _votes and a lazy cell hash grid for _vote."""
        sig = (frozenset(allowed), bool(paint))
        key = (_field_token(f), sig[0], "tris", sig[1])
        if key not in self._grids:
            f_idx_cache = f.__dict__.setdefault("_tri_index_cache", {})
            if sig in f_idx_cache:
                self._grids[key] = f_idx_cache[sig]
                return self._grids[key]
            _, cell, lo_all, hi_all, pairs_all, paint_all = self._tri_meta(f)
            if paint:
                ids = [
                    n
                    for n, (p, is_p) in enumerate(zip(pairs_all, paint_all.tolist(), strict=True))
                    if is_p and p in allowed
                ]
            else:
                ids = [n for n, p in enumerate(pairs_all) if p in allowed]
            if not ids:
                res = None
            else:
                id_arr = np.array(ids, dtype=np.int64)
                lo_sub = lo_all[id_arr]
                hi_sub = hi_all[id_arr]
                pairs = [pairs_all[n] for n in ids]
                rank = {p: i for i, p in enumerate(sorted(set(pairs)))}
                lazy_cells = _LazyTriCells(id_arr, lo_sub, hi_sub)
                res = (
                    cell,
                    lazy_cells,
                    None,
                    None,
                    id_arr,
                    lo_sub,
                    hi_sub,
                    np.array([rank[p] for p in pairs], dtype=np.int64),
                    pairs,
                )
                f.__dict__.setdefault("_tri_index_sig", {})[id(res)] = sig
            f_idx_cache[sig] = res
            self._grids[key] = res
        return self._grids[key]

    def _side_panel(self, roles, centroid) -> tuple | None:
        """The record of `roles` on the section's side (or a centred one: a
        twin exhaust); None (the chassis) if the host has none there. A part
        never goes on the other side's record: both mirrors on one panel came
        off together, as one body centred between them (testdrive9: the S2000's
        mirror hung in the air, host 278 has no +x mirror in its full entry)."""
        cands = [p for p in self.panels_with(roles) if self._host_box(p.pair) is not None]
        if not cands:
            return None
        if abs(centroid[0]) > 0.1 * self.forza_box.size[0] / 2:
            reach = 0.1 * self.full_field.box.size[0] / 2

            def fits(p):
                box = self._host_box(p.pair)
                return (box.lo[0] < -reach and box.hi[0] > reach) or (box.centre[0] > 0) == (centroid[0] > 0)

            cands = [p for p in cands if fits(p)]
            if not cands:
                return None
        q = self._forza_norm(centroid)
        return min(cands, key=lambda p: math.dist(q, self.full_field.normalise(self._host_box(p.pair).centre))).pair

    def _glass_panel(self, which: str) -> tuple | None:
        """The host's centred glass panel (role 8) in the front (z > 0) or rear
        half: windscreen or rear window. None if the host has none there (the
        vanilla 370Z's rear window is part of its hatch)."""
        cands = [
            p
            for p in self.panels_with((8,))
            if p.pair in self.full_field.by_pair
            and abs(self._host_box(p.pair).centre[0]) < 0.3
            and (self._host_box(p.pair).centre[2] > 0) == (which == "front")
        ]
        if not cands:
            return None
        return (max if which == "front" else min)(cands, key=lambda p: self._host_box(p.pair).centre[2]).pair

    def _first(self, roles) -> tuple | None:
        for role in roles:
            for p in self.panels_with((role,)):
                if p.pair in self.full_field.by_pair or role == 1:
                    return p.pair
        return None

    def _assign_cache_key(self, sections, lod: int):
        if self._host_cache is None:
            return None
        geo_sig = tuple(
            (
                id(sub),
                id(idx),
                len(idx) if idx is not None else len(sub.triangles()),
                len(s.vertices_for(sub)),
            )
            for s in sections
            for sub in getattr(s, "subsections", ())
            if sub.lod == lod
            for idx in (getattr(sub, "indices", None),)
        )
        return ("dmg_assign", _field_token(self.full_field), tuple(id(s) for s in sections), lod, geo_sig)

    def _assign_cache_get(self, sections, lod: int):
        hc = self._host_cache
        if hc is None:
            return None
        hit = hc.get(self._assign_cache_key(sections, lod))
        if hit is None:
            return None
        out, members, swinging, shut_line, tears, islands, sec_rep = hit
        key = (id(sections), lod)
        self._assign[key] = out
        self._members[key] = members
        if swinging is not None:
            self.swinging = set(swinging)
        if shut_line is not None and "shut_line_parts" not in self.report:
            self.report["shut_line_parts"] = shut_line
        if tears is not None:
            self.report.setdefault("door_tears_m", {})[str(lod)] = list(tears)
        if islands is not None:
            self.report.setdefault("islands_merged", {})[str(lod)] = islands
        self.report.setdefault("sections", {})[str(lod)] = sec_rep
        return out

    def _assign_cache_put(self, sections, lod: int, out, members, sec_rep) -> None:
        hc = self._host_cache
        if hc is None:
            return
        hc[self._assign_cache_key(sections, lod)] = (
            out,
            members,
            set(self.swinging),
            self.report.get("shut_line_parts"),
            self.report.get("door_tears_m", {}).get(str(lod)),
            self.report.get("islands_merged", {}).get(str(lod)),
            sec_rep,
        )

    def _mixed_lamps(self):
        """Identify both-end sections from the source techniques across all LODs (#842)."""
        from dsfforza.convert import lights
        from dsfforza.convert.forza_materials import glass_name

        mixed = set()
        for section in self.car.body:
            name = glass_name(section.name)
            if name not in ("glasslhl", "glassrhl", "taillightl", "taillightr"):
                continue
            functions = {lights.TECHNIQUE_FUNCTION.get(u.material, (None,))[0] for u in section.subsections}
            if name.startswith("glass") and lights.TAIL in functions:
                mixed.add(name)
            if name.startswith("taillight") and lights.HEAD in functions:
                mixed.update((name, "glass" + name[-1] + "tl"))
        return mixed

    def _rear_lens_votes(self, tris, shape, rear):
        """Run the tail majority rule on just the rear of a mixed section (#842)."""
        _, roles = section_rule("glassLTL")
        f = self.full_field
        allowed = {p.pair for p in self.panels_with(roles)} & set(f.by_pair) or {self.chassis}
        points = [tris[i][2] for i in rear]
        normals = [shape[i][0] for i in rear]
        labels = [
            pair or self.chassis
            for pair in self._nearest_pairs(points, allowed, f, normals, [shape[i][3] for i in rear])
        ]
        picks = [(tris[i][0], tris[i][1], p, tris[i][2], shape[i][0]) for i, p in zip(rear, labels, strict=True)]
        return picks, Counter(labels)

    def _ensure_mixed_mounts(self, mixed: set[str], lod: int, sections, out: dict) -> tuple[list, dict]:
        """Finest-LOD headlamp assembly boxes and exterior mounting surfaces (#847)."""
        cached = self.__dict__.get("_mixed_mounts")
        if cached is not None:
            return cached
        body = self.car.body
        finest = min(sub.lod for s in body for sub in s.subsections if sub.lod > 0)
        dy, dz = self.place.dy, self.place.dz
        head_boxes = _head_assembly_boxes(body, finest, mixed, dy, dz)
        if not head_boxes:
            result: tuple[list, dict] = ([], {})
        else:
            finest_assign = out if (sections is body and lod == finest) else self.assignment(body, finest)
            surface_db = _mount_surface_db(body, finest, finest_assign, self.panels, mixed, dy, dz)
            result = (head_boxes, surface_db)
        self._mixed_mounts = result
        return result

    def _assign_side_tris(self, name: str, roles, tris: list, out: dict, per_section: dict) -> None:
        """Assign sided lamp triangles (both sides split across x=0, else one side)."""
        if not tris:
            return
        off = 0.1 * self.forza_box.size[0] / 2
        votes = Counter()
        if min(t[2][0] for t in tris) < -off and max(t[2][0] for t in tris) > off:
            halves = {s: [t for t in tris if (t[2][0] > 0) == s] for s in (True, False)}
            for half in halves.values():
                if not half:
                    continue
                c = tuple(sum(t[2][a] for t in half) / len(half) for a in range(3))
                p = self._side_panel(roles, c) or self.chassis
                for sid, k, _ in half:
                    out[(sid, k)] = p
                votes[p] += len(half)
        else:
            centroid = tuple(sum(t[2][a] for t in tris) / len(tris) for a in range(3))
            pair = self._side_panel(roles, centroid) or self.chassis
            for sid, k, _ in tris:
                out[(sid, k)] = pair
            votes[pair] += len(tris)
        per_section.setdefault(name, Counter()).update(votes)

    def _assign_mixed_front(
        self, mixed_front: list, mixed: set[str], lod: int, sections, out: dict, per_section: dict
    ) -> None:
        """Assign forward faces of mixed lamp sections: headlamp assemblies keep the
        headlight split (50/51), while separate cab, side, mirror, wing and bumper
        markers follow the exterior panel they physically mount on (#847)."""
        from dsfforza.convert import lights

        _, roles = section_rule("glassLHL")
        head_boxes, surface_db = self._ensure_mixed_mounts(mixed, lod, sections, out)
        for name, tris, fwd_pts in mixed_front:
            if not head_boxes or not surface_db:
                self._assign_side_tris(name, roles, tris, out, per_section)
                continue
            stay = []
            mounted = Counter()
            for idxs in _tri_components(fwd_pts, lights.CLEAR_PIECE_SNAP):
                pts = fwd_pts[idxs].reshape(-1, 3)
                lo, hi = pts.min(axis=0), pts.max(axis=0)
                if any(_boxes_overlap(lo, hi, hlo, hhi) for hlo, hhi in head_boxes):
                    stay.extend(tris[i] for i in idxs)
                    continue
                u_pts = np.unique(np.round(pts, 4), axis=0)
                mount = _nearest_mount_panel(u_pts, surface_db)
                if mount is not None and self.panels[mount].role not in _KEEP_HEAD_MOUNT_ROLES:
                    for i in idxs:
                        sid, k, _ = tris[i]
                        out[(sid, k)] = mount
                    mounted[mount] += len(idxs)
                else:
                    stay.extend(tris[i] for i in idxs)
            if mounted:
                per_section.setdefault(name, Counter()).update(mounted)
            self._assign_side_tris(name, roles, stay, out, per_section)

    @staticmethod
    def _get_placed_pool(section, sub, pool_cache: dict, dy: float, dz: float):
        from dsfforza.formats.carbin import pool_arrays

        pool = section.vertices_for(sub)
        pid = id(pool)
        cached = pool_cache.get(pid)
        if cached is None:
            p_pos = pool_arrays(pool)[0]
            placed_arr = np.column_stack((-p_pos[:, 0], p_pos[:, 1] + dy, -p_pos[:, 2] + dz))
            cached = [pool, placed_arr, None]
            pool_cache[pid] = cached
        return pid, cached

    def _assign_interior_fast(
        self, section, lod: int, roles, dy: float, dz: float, pool_cache: dict, out, per_section, cabin
    ) -> None:
        sub_spans: list[tuple[int, int]] = []
        cents_chunks: list[np.ndarray] = []
        nrms_chunks: list[np.ndarray] = []
        good_chunks: list[np.ndarray] = []
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            t_arr = sub.tri_array()
            n_t = len(t_arr)
            if not n_t:
                continue
            _, cached = self._get_placed_pool(section, sub, pool_cache, dy, dz)
            placed_arr = cached[1]
            p0, p1, p2 = placed_arr[t_arr[:, 0]], placed_arr[t_arr[:, 1]], placed_arr[t_arr[:, 2]]
            cents_chunks.append((p0 + p1 + p2) / 3.0)
            cr = np.cross(p1 - p0, p2 - p0)
            clen = np.sqrt((cr * cr).sum(axis=1))
            good = clen > 1e-12
            safe = np.where(good, clen, 1.0)[:, None]
            nrms_chunks.append(np.where(good[:, None], cr / safe, 0.0))
            good_chunks.append(good)
            sub_spans.append((id(sub), n_t))
        if not sub_spans:
            return
        pair = self._first(roles) or self.chassis
        total_t = 0
        for sid, cnt in sub_spans:
            out.set_sub_uniform(sid, pair, cnt)
            total_t += cnt
        per_section[section.name] = Counter({pair: total_t})
        cents_arr = cents_chunks[0] if len(cents_chunks) == 1 else np.concatenate(cents_chunks, axis=0)
        nrms_arr = nrms_chunks[0] if len(nrms_chunks) == 1 else np.concatenate(nrms_chunks, axis=0)
        good_arr = good_chunks[0] if len(good_chunks) == 1 else np.concatenate(good_chunks)
        cabin.append(("arr", section.name, sub_spans, cents_arr, nrms_arr, good_arr, pair))

    def _assign_side_fast(
        self, section, lod: int, roles, dy: float, dz: float, pool_cache: dict, out, per_section
    ) -> None:
        sub_spans: list[tuple[int, int]] = []
        cents_chunks: list[np.ndarray] = []
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            t_arr = sub.tri_array()
            n_t = len(t_arr)
            if not n_t:
                continue
            _, cached = self._get_placed_pool(section, sub, pool_cache, dy, dz)
            placed_arr = cached[1]
            p0, p1, p2 = placed_arr[t_arr[:, 0]], placed_arr[t_arr[:, 1]], placed_arr[t_arr[:, 2]]
            cents_chunks.append((p0 + p1 + p2) / 3.0)
            sub_spans.append((id(sub), n_t))
        if not sub_spans:
            return
        cents_arr = cents_chunks[0] if len(cents_chunks) == 1 else np.concatenate(cents_chunks, axis=0)
        n_t = len(cents_arr)
        off = 0.1 * self.forza_box.size[0] / 2
        if float(cents_arr[:, 0].min()) < -off and float(cents_arr[:, 0].max()) > off:
            pos_m = cents_arr[:, 0] > 0
            p_pos = self._side_panel(roles, tuple(cents_arr[pos_m].mean(axis=0).tolist())) or self.chassis
            p_neg = self._side_panel(roles, tuple(cents_arr[~pos_m].mean(axis=0).tolist())) or self.chassis
            cursor = 0
            for sid, cnt in sub_spans:
                sm = pos_m[cursor : cursor + cnt]
                cursor += cnt
                if p_pos == p_neg or sm.all():
                    out.set_sub_uniform(sid, p_pos, cnt)
                elif not sm.any():
                    out.set_sub_uniform(sid, p_neg, cnt)
                else:
                    out.set_sub_array(sid, np.where(sm, 0, 1).astype(np.int16), [p_pos, p_neg])
            votes = Counter()
            votes[p_pos] += int(pos_m.sum())
            votes[p_neg] += int((~pos_m).sum())
            per_section[section.name] = votes
            return
        centroid = tuple(cents_arr.mean(axis=0).tolist())
        pair = self._side_panel(roles, centroid) or self.chassis
        for sid, cnt in sub_spans:
            out.set_sub_uniform(sid, pair, cnt)
        per_section[section.name] = Counter({pair: n_t})

    @staticmethod
    def _pool_q2000(cached: list):
        if cached[2] is None:
            placed_arr = cached[1]
            q_arr = np.rint(placed_arr * 2000.0).astype(np.int64)
            q_ok = len(q_arr) == 0 or (int(q_arr.min()) >= -0x100000 and int(q_arr.max()) < 0x100000)
            q_code = (
                ((q_arr[:, 0] + 0x100000) << 42) | ((q_arr[:, 1] + 0x100000) << 21) | (q_arr[:, 2] + 0x100000)
                if q_ok
                else None
            )
            cached[2] = (q_arr, q_code)
        return cached[2]

    def _assign_nearest_fast(
        self,
        section,
        lod: int,
        roles,
        f: HostField,
        dy: float,
        dz: float,
        pool_cache: dict,
        pending,
        keys_of,
        *,
        exclude=None,
        skip_subs=None,
    ) -> bool:
        from dsfforza.convert import forza_materials as fm

        sub_spans: list[tuple[int, int]] = []
        cents_chunks: list[np.ndarray] = []
        nrms_chunks: list[np.ndarray] = []
        good_chunks: list[np.ndarray] = []
        area_chunks: list[np.ndarray] = []
        paint_chunks: list[np.ndarray] = []
        sec_pool_offs: dict[int, int] = {}
        sec_n_verts = 0
        sec_q2000_chunks: list[np.ndarray] = []
        sec_vid_chunks: list[np.ndarray] = []
        sec_qcode_chunks: list[np.ndarray] = []
        for sub in section.subsections:
            if sub.lod != lod or (skip_subs and id(sub) in skip_subs):
                continue
            t_arr = sub.tri_array()
            n_t = len(t_arr)
            if not n_t:
                continue
            pid, cached = self._get_placed_pool(section, sub, pool_cache, dy, dz)
            q_arr_p, q_code_p = self._pool_q2000(cached)
            if q_code_p is None:
                return False
            placed_arr = cached[1]
            p0, p1, p2 = placed_arr[t_arr[:, 0]], placed_arr[t_arr[:, 1]], placed_arr[t_arr[:, 2]]
            cents_chunks.append((p0 + p1 + p2) / 3.0)
            cr = np.cross(p1 - p0, p2 - p0)
            clen = np.sqrt((cr * cr).sum(axis=1))
            good = clen > 1e-12
            nrms_chunks.append(np.where(good[:, None], cr / np.where(good, clen, 1.0)[:, None], 0.0))
            good_chunks.append(good)
            area_chunks.append(clen * 0.5)
            paint_chunks.append(np.full(n_t, fm.classify(sub.material)[0] == fm.PAINT, dtype=bool))
            p_off = sec_pool_offs.get(pid)
            if p_off is None:
                p_off = sec_n_verts
                sec_pool_offs[pid] = p_off
                sec_n_verts += len(q_arr_p)
                sec_q2000_chunks.append(q_arr_p)
            sec_vid_chunks.append(t_arr.astype(np.int32) + p_off)
            sec_qcode_chunks.append(q_code_p[t_arr])
            sub_spans.append((id(sub), n_t))
        if not sub_spans:
            return True
        cents_arr = cents_chunks[0] if len(cents_chunks) == 1 else np.concatenate(cents_chunks, axis=0)
        nrms_arr = nrms_chunks[0] if len(nrms_chunks) == 1 else np.concatenate(nrms_chunks, axis=0)
        good_arr = good_chunks[0] if len(good_chunks) == 1 else np.concatenate(good_chunks)
        areas_list = (area_chunks[0] if len(area_chunks) == 1 else np.concatenate(area_chunks)).tolist()
        paint_arr = paint_chunks[0] if len(paint_chunks) == 1 else np.concatenate(paint_chunks)
        allowed = ({p.pair for p in self.panels_with(roles)} & set(f.by_pair) - (exclude or set())) or {self.chassis}
        labels = [
            pr or self.chassis
            for pr in self._nearest_pairs_arrays(cents_arr, allowed, f, nrms_arr, good_arr, paint_arr)
        ]
        tri_vids = sec_vid_chunks[0] if len(sec_vid_chunks) == 1 else np.concatenate(sec_vid_chunks, axis=0)
        tri_qcodes = sec_qcode_chunks[0] if len(sec_qcode_chunks) == 1 else np.concatenate(sec_qcode_chunks, axis=0)
        q2000_verts = sec_q2000_chunks[0] if len(sec_q2000_chunks) == 1 else np.concatenate(sec_q2000_chunks, axis=0)
        labels, merged = smooth_labels_arrays(labels, areas_list, tri_qcodes)
        self.report.setdefault("islands_merged", {})[str(lod)] = (
            self.report.get("islands_merged", {}).get(str(lod), 0) + merged
        )
        pending.append(
            (
                section.name,
                ("arr", sub_spans, cents_arr),
                areas_list,
                part_components_arrays(tri_vids, sec_n_verts),
                labels,
            )
        )
        keys_of[section.name] = ("arr", tri_vids, q2000_verts)
        return True

    def _assign_fh4_body_doors(
        self, sections, lod: int, dy: float, dz: float, pool_cache: dict, active_doors: dict, out, per_section: dict
    ) -> tuple[set[int], dict, dict[str, Counter]]:
        """Assign proved rigid FH4 front-door body subsections directly to their swinging door."""
        from dsfforza.convert import fh4_doors, fh4_glass

        skip_subs: set[int] = set()
        by_pair: dict[tuple, list[np.ndarray]] = defaultdict(list)
        door_counts: dict[str, Counter] = {}
        for section in sections:
            if section_rule(section.name)[0] != "nearest":
                continue
            counts = Counter()
            for sub in section.subsections:
                if sub.lod != lod or not isinstance(sub, fh4_glass.DoorSection):
                    continue
                pair = active_doors.get(sub.origin.bone)
                if pair is None:
                    continue
                t_arr = sub.tri_array()
                n_t = len(t_arr)
                if not n_t:
                    continue
                skip_subs.add(id(sub))
                out.set_sub_uniform(id(sub), pair, n_t)
                counts[pair] += n_t
                _, cached = self._get_placed_pool(section, sub, pool_cache, dy, dz)
                placed_arr = cached[1]
                by_pair[pair].append(
                    (placed_arr[t_arr[:, 0]] + placed_arr[t_arr[:, 1]] + placed_arr[t_arr[:, 2]]) / 3.0
                )
            if counts:
                door_counts[section.name] = counts
                per_section[section.name] = counts.copy()
        door_spans = {pair: fh4_doors.span_from_centroids(chunks) for pair, chunks in by_pair.items()}
        return skip_subs, door_spans, door_counts

    def _assign_nearest_slow(
        self,
        section,
        lod: int,
        roles,
        f: HostField,
        dy: float,
        dz: float,
        pool_cache: dict,
        pending,
        keys_of,
        exclude,
        skip_subs,
    ) -> None:
        from dsfforza.convert import forza_materials as fm

        tris, shape = [], []
        for sub in section.subsections:
            if sub.lod != lod or (skip_subs and id(sub) in skip_subs):
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pid, cached_pool = self._get_placed_pool(section, sub, pool_cache, dy, dz)
            placed_arr = cached_pool[1]
            sid = id(sub)
            i0, i1, i2 = t_arr[:, 0], t_arr[:, 1], t_arr[:, 2]
            p0, p1, p2 = placed_arr[i0], placed_arr[i1], placed_arr[i2]
            cents = (p0 + p1 + p2) / 3.0
            cents_list = list(zip(cents[:, 0].tolist(), cents[:, 1].tolist(), cents[:, 2].tolist(), strict=True))
            cr = np.cross(p1 - p0, p2 - p0)
            clen = np.sqrt((cr * cr).sum(axis=1))
            good = clen > 1e-12
            safe = np.where(good, clen, 1.0)[:, None]
            nrms = np.where(good[:, None], cr / safe, 0.0)
            nrms_list = [
                nrm if ok else None
                for nrm, ok in zip(
                    zip(nrms[:, 0].tolist(), nrms[:, 1].tolist(), nrms[:, 2].tolist(), strict=True),
                    good.tolist(),
                    strict=True,
                )
            ]
            is_paint = fm.classify(sub.material)[0] == fm.PAINT
            areas = (clen * 0.5).tolist()
            q_arr_p = np.rint(placed_arr * 2000.0).astype(np.int64)
            q2000 = list(zip(q_arr_p[:, 0].tolist(), q_arr_p[:, 1].tolist(), q_arr_p[:, 2].tolist(), strict=True))
            i0_l, i1_l, i2_l = i0.tolist(), i1.tolist(), i2.tolist()
            for k in range(len(t_arr)):
                a0, a1, a2 = i0_l[k], i1_l[k], i2_l[k]
                tris.append((sid, k, cents_list[k]))
                shape.append(
                    (
                        nrms_list[k],
                        areas[k],
                        [q2000[a0], q2000[a1], q2000[a2]],
                        is_paint,
                        [(pid, a0), (pid, a1), (pid, a2)],
                    )
                )
        if not tris:
            return
        allowed = ({p.pair for p in self.panels_with(roles)} & set(f.by_pair) - exclude) or {self.chassis}
        labels = [
            pair or self.chassis
            for pair in self._nearest_pairs(
                [t[2] for t in tris], allowed, f, [s[0] for s in shape], [s[3] for s in shape]
            )
        ]
        labels, merged = smooth_labels(labels, [s[1] for s in shape], [s[2] for s in shape])
        self.report.setdefault("islands_merged", {})[str(lod)] = (
            self.report.get("islands_merged", {}).get(str(lod), 0) + merged
        )
        comps = part_components([s[4] for s in shape])
        pending.append((section.name, tris, [s[1] for s in shape], comps, labels))
        keys_of[section.name] = [(s[4], s[2]) for s in shape]

    def _repartition_fh4_body(
        self,
        sections,
        lod: int,
        f: HostField,
        dy: float,
        dz: float,
        pool_cache: dict,
        active_doors: dict,
        out,
        per_section,
    ):
        """Re-run nearest-surface body voting at finest LOD excluding proved swinging front doors."""
        active_pairs = set(active_doors.values())
        self.report.setdefault("islands_merged", {})[str(lod)] = 0
        skip_subs, door_spans, door_counts = self._assign_fh4_body_doors(
            sections, lod, dy, dz, pool_cache, active_doors, out, per_section
        )
        pending, keys_of = [], {}
        use_fast = "_nearest_pairs" not in self.__dict__ and hasattr(self, "_grids")
        for section in sections:
            kind, roles = section_rule(section.name)
            if kind != "nearest":
                continue
            if use_fast and self._assign_nearest_fast(
                section,
                lod,
                roles,
                f,
                dy,
                dz,
                pool_cache,
                pending,
                keys_of,
                exclude=active_pairs,
                skip_subs=skip_subs,
            ):
                continue
            self._assign_nearest_slow(
                section, lod, roles, f, dy, dz, pool_cache, pending, keys_of, active_pairs, skip_subs
            )
        return pending, keys_of, door_spans, door_counts

    @staticmethod
    def _apply_cabin_door_cards(cabin: list, doors: list, span: dict, out, per_section: dict) -> None:
        for entry in cabin:
            if entry[0] == "arr":
                _, name, sub_spans, cents_arr, nrms_arr, good_arr, base_pair = entry
                if not doors:
                    continue
                n_t = len(cents_arr)
                door_idx = np.full(n_t, -1, dtype=np.int16)
                for di in range(len(doors) - 1, -1, -1):
                    sp = span[doors[di]]
                    m = (
                        good_arr
                        & (cents_arr[:, 2] >= sp[0])
                        & (cents_arr[:, 2] <= sp[1])
                        & (cents_arr[:, 0] * sp[2] > 0)
                        & (np.abs(cents_arr[:, 0]) >= sp[3] - CARD_DEPTH)
                        & (cents_arr[:, 1] >= sp[4] - PART_MARGIN)
                        & (cents_arr[:, 1] <= sp[5] + PART_MARGIN)
                        & (nrms_arr[:, 0] * sp[2] < -0.3)
                    )
                    if m.any():
                        door_idx[m] = di
                if not (door_idx >= 0).any():
                    continue
                ptable = [base_pair, *doors]
                pid_all = (door_idx + 1).astype(np.int16)
                cursor = 0
                counts = Counter()
                for sid, cnt in sub_spans:
                    sub_ids = pid_all[cursor : cursor + cnt]
                    cursor += cnt
                    first_id = int(sub_ids[0])
                    if (sub_ids == first_id).all():
                        out.set_sub_uniform(sid, ptable[first_id], cnt)
                        counts[ptable[first_id]] += cnt
                    else:
                        out.set_sub_array(sid, sub_ids.copy(), list(ptable))
                        for pid, c in enumerate(np.bincount(sub_ids, minlength=len(ptable)).tolist()):
                            if c:
                                counts[ptable[pid]] += c
                per_section[name] = counts
            else:
                name, tris, normals = entry
                for (sid, k, c), normal in zip(tris, normals):
                    hit = [d for d in doors if in_door_card(c, normal, span[d])]
                    if hit:
                        out[(sid, k)] = hit[0]
                per_section[name] = Counter(out[(sid, k)] for sid, k, _ in tris)

    def assignment(self, sections, lod: int) -> dict:
        """{(id(sub), triangle index): panel pair} for every body triangle at `lod`."""
        from dsfforza.convert import forza_materials as fm

        key = (id(sections), lod)
        if key in self._assign:
            return self._assign[key]
        cached = self._assign_cache_get(sections, lod)
        if cached is not None:
            return cached
        # Reuse car.body's assignment when `sections` only omits fixed-rule sections (e.g. LOD1_CABIN).
        body_key = (id(self.car.body), lod)
        if body_key in self._assign and sections is not self.car.body:
            body_ids = {id(s) for s in self.car.body}
            sec_ids = {id(s) for s in sections}
            if sec_ids <= body_ids and all(
                section_rule(s.name)[0] == "fixed" for s in self.car.body if id(s) not in sec_ids
            ):
                base_assign = self._assign[body_key]
                sub_owner = {id(sub): id(s) for s in sections for sub in s.subsections if sub.lod == lod}
                if isinstance(base_assign, _AssignMap):
                    out, members = base_assign.subset(sub_owner)
                else:
                    out = {k: v for k, v in base_assign.items() if k[0] in sub_owner}
                    members = defaultdict(set)
                    for (sid, _), pair in out.items():
                        members[pair].add(sub_owner[sid])
                self._assign[key] = out
                self._members[key] = members
                return out
        f = self.full_field
        finest = min(sub.lod for s in sections for sub in s.subsections if sub.lod > 0)
        if lod != finest and (id(sections), finest) not in self._assign:
            self.assignment(sections, finest)  # decides which doors and wings are Forza parts
        out = _AssignMap()
        per_section = {}
        majority: dict[str, list] = {}
        mixed_front: list = []  # forward triangles of mixed lamp sections (#847)
        pending = []  # "nearest" sections: (name, tris, areas, components, labels)
        door_groups = set()  # majority groups of side windows
        keys_of = {}  # "nearest" section -> per triangle (vertex keys, position keys)
        cabin = []  # the `interior` section: (name, tris, normals), door cards
        dy, dz = self.place.dy, self.place.dz
        mixed_lamps = self._mixed_lamps()
        pool_cache: dict[int, list] = {}
        door_bones = getattr(getattr(self.car, "scene", None), "door_bones", ())
        active_doors = {}
        active_pairs: set = set()
        door_sub_ids: set[int] = set()
        door_spans: dict = {}
        door_counts: dict[str, Counter] = {}
        if door_bones and lod != finest:
            from dsfforza.convert import fh4_doors

            active_doors = fh4_doors.swinging_doors(self, door_bones)
            active_pairs = set(active_doors.values())
            if active_doors:
                door_sub_ids, door_spans, door_counts = self._assign_fh4_body_doors(
                    sections, lod, dy, dz, pool_cache, active_doors, out, per_section
                )
        for section in sections:
            kind, roles = section_rule(section.name)
            is_interior_sec = section.name.lower() == "interior"
            assigned = self.independent.sections.get(section.name) if self.independent else None
            if assigned is not None or (kind == "fixed" and not is_interior_sec):
                pair = assigned or self._first(roles) or self.chassis
                total_t = 0
                for sub in section.subsections:
                    if sub.lod != lod:
                        continue
                    n_t = len(sub.tri_array())
                    if not n_t:
                        continue
                    out.set_sub_uniform(id(sub), pair, n_t)
                    total_t += n_t
                if total_t:
                    per_section[section.name] = Counter({pair: total_t})
                continue
            mixed = fm.glass_name(section.name) in mixed_lamps
            if not mixed and kind == "fixed" and is_interior_sec:
                self._assign_interior_fast(section, lod, roles, dy, dz, pool_cache, out, per_section, cabin)
                continue
            if not mixed and kind == "side":
                self._assign_side_fast(section, lod, roles, dy, dz, pool_cache, out, per_section)
                continue
            if (
                not mixed
                and kind == "nearest"
                and "_nearest_pairs" not in self.__dict__
                and hasattr(self, "_grids")
                and self._assign_nearest_fast(
                    section,
                    lod,
                    roles,
                    f,
                    dy,
                    dz,
                    pool_cache,
                    pending,
                    keys_of,
                    exclude=active_pairs,
                    skip_subs=door_sub_ids,
                )
            ):
                continue
            rear = []
            mixed_fwd_pts: list[np.ndarray] = []
            need_full_shape = mixed or kind not in ("fixed", "side") or is_interior_sec
            tris, shape = [], []  # (sub id, index, centroid); (unit normal, area, corner keys, paint)
            for sub in section.subsections:
                if sub.lod != lod or (kind == "nearest" and id(sub) in door_sub_ids):
                    continue
                t_arr = sub.tri_array()
                if not len(t_arr):
                    continue
                pid, cached_pool = self._get_placed_pool(section, sub, pool_cache, dy, dz)
                placed_arr = cached_pool[1]
                sid = id(sub)
                i0, i1, i2 = t_arr[:, 0], t_arr[:, 1], t_arr[:, 2]
                p0, p1, p2 = placed_arr[i0], placed_arr[i1], placed_arr[i2]
                if mixed:
                    if kind == "side":
                        aft = (p0[:, 2] < 0) & (p1[:, 2] < 0) & (p2[:, 2] < 0)
                    else:
                        aft = (p0[:, 2] <= 0) | (p1[:, 2] <= 0) | (p2[:, 2] <= 0)
                    rear.extend((len(tris) + np.flatnonzero(aft)).tolist())
                    fwd_mask = ~aft
                    if fwd_mask.any():
                        mixed_fwd_pts.append(placed_arr[t_arr[fwd_mask]])
                cents = (p0 + p1 + p2) / 3.0
                cents_list = list(zip(cents[:, 0].tolist(), cents[:, 1].tolist(), cents[:, 2].tolist(), strict=True))
                if not need_full_shape:
                    for k, c in enumerate(cents_list):
                        tris.append((sid, k, c))
                    continue
                cr = np.cross(p1 - p0, p2 - p0)
                clen = np.sqrt((cr * cr).sum(axis=1))
                good = clen > 1e-12
                safe = np.where(good, clen, 1.0)[:, None]
                nrms = np.where(good[:, None], cr / safe, 0.0)
                nrms_list = [
                    nrm if ok else None
                    for nrm, ok in zip(
                        zip(nrms[:, 0].tolist(), nrms[:, 1].tolist(), nrms[:, 2].tolist(), strict=True),
                        good.tolist(),
                        strict=True,
                    )
                ]
                if kind == "fixed":
                    for k in range(len(t_arr)):
                        tris.append((sid, k, cents_list[k]))
                        shape.append((nrms_list[k],))
                    continue
                is_paint = fm.classify(sub.material)[0] == fm.PAINT
                areas = (clen * 0.5).tolist()
                if kind == "nearest":
                    q_arr_p = np.rint(placed_arr * 2000.0).astype(np.int64)
                    q2000 = list(
                        zip(q_arr_p[:, 0].tolist(), q_arr_p[:, 1].tolist(), q_arr_p[:, 2].tolist(), strict=True)
                    )
                    i0_l, i1_l, i2_l = i0.tolist(), i1.tolist(), i2.tolist()
                    for k in range(len(t_arr)):
                        a0, a1, a2 = i0_l[k], i1_l[k], i2_l[k]
                        tris.append((sid, k, cents_list[k]))
                        shape.append(
                            (
                                nrms_list[k],
                                areas[k],
                                [q2000[a0], q2000[a1], q2000[a2]],
                                is_paint,
                                [(pid, a0), (pid, a1), (pid, a2)],
                            )
                        )
                else:
                    for k in range(len(t_arr)):
                        tris.append((sid, k, cents_list[k]))
                        shape.append((nrms_list[k], areas[k], None, is_paint, None))
            if rear:
                picks, votes = self._rear_lens_votes(tris, shape, rear)
                group = "glassLTL" if fm.glass_name(section.name).startswith("glass") else "taillightL"
                majority.setdefault(mirror_key(group), []).append((section.name, picks, votes))
                aft_indices = set(rear)
                tris = [t for i, t in enumerate(tris) if i not in aft_indices]
            if not tris:
                continue
            if mixed:
                fwd_arr = mixed_fwd_pts[0] if len(mixed_fwd_pts) == 1 else np.concatenate(mixed_fwd_pts, axis=0)
                mixed_front.append((section.name, tris, fwd_arr))
                continue
            centroid = tuple(sum(t[2][a] for t in tris) / len(tris) for a in range(3))
            pair = None
            if kind == "fixed":
                pair = self._first(roles)
            elif kind == "side":
                pair = self._side_panel(roles, centroid)
            elif kind == "glass":
                pair = self._glass_panel(roles[0])
            if kind == "glass" and pair is None:
                kind, roles = "majority", ((4, 37, 38) if roles[0] == "front" else (124, 5, 38))
            off = 0.1 * self.forza_box.size[0] / 2
            if kind == "side" and min(t[2][0] for t in tris) < -off and max(t[2][0] for t in tris) > off:
                halves = {s: [t for t in tris if (t[2][0] > 0) == s] for s in (True, False)}
                votes = Counter()
                for half in halves.values():
                    c = tuple(sum(t[2][a] for t in half) / len(half) for a in range(3))
                    p = self._side_panel(roles, c) or self.chassis
                    for sid, k, _ in half:
                        out[(sid, k)] = p
                    votes[p] += len(half)
                per_section[section.name] = votes
                continue
            if kind in ("fixed", "side", "glass"):
                pair = pair or self.chassis
                by_sub_cnt: dict[int, int] = defaultdict(int)
                for sid, _, _ in tris:
                    by_sub_cnt[sid] += 1
                for sid, cnt in by_sub_cnt.items():
                    out.set_sub_uniform(sid, pair, cnt)
                per_section[section.name] = Counter({pair: len(tris)})
                if section.name.lower() == "interior":
                    cabin.append((section.name, tris, [s[0] for s in shape]))
                continue
            allowed = (
                {p.pair for p in self.panels_with(roles)}
                & set(f.by_pair) - (active_pairs if kind == "nearest" else set())
            ) or {self.chassis}
            labels = [
                pair or self.chassis
                for pair in self._nearest_pairs(
                    [t[2] for t in tris], allowed, f, [s[0] for s in shape], [s[3] for s in shape]
                )
            ]
            if kind == "nearest":
                labels, merged = smooth_labels(labels, [s[1] for s in shape], [s[2] for s in shape])
                self.report.setdefault("islands_merged", {})[str(lod)] = (
                    self.report.get("islands_merged", {}).get(str(lod), 0) + merged
                )
                comps = part_components([s[4] for s in shape])
                pending.append((section.name, tris, [s[1] for s in shape], comps, labels))
                keys_of[section.name] = [(s[4], s[2]) for s in shape]
                continue
            votes = Counter(labels)
            picks = [(sid, k, pair, c, sh[0]) for (sid, k, c), pair, sh in zip(tris, labels, shape)]
            if kind == "majority":
                group = mirror_key(section.name) if not set(roles) & set(DOORS) else section.name
                if set(roles) & set(DOORS):
                    door_groups.add(group)
                majority.setdefault(group, []).append((section.name, picks, votes))
                continue
            for sid, k, pair, _, _ in picks:
                out[(sid, k)] = pair
            per_section[section.name] = votes
        if pending:
            if lod == finest:
                swings = {p.pair for p in self.panels_with(SWINGS)}
                stats = Counter(), Counter()
                for _, _, areas, comps, labels in pending:
                    clean, total = part_stats(labels, areas, comps, swings)
                    stats[0].update(clean)
                    stats[1].update(total)
                found = {p for p in swings if stats[0][p] >= PART_MIN_AREA and stats[0][p] >= PART_SHARE * stats[1][p]}
                self.swinging = {p for p in found if self._partner(p) is None or self._partner(p) in found}
                self.report["shut_line_parts"] = {
                    self.label(p): {
                        "part m2": round(stats[0][p], 3),
                        "labelled m2": round(stats[1][p], 3),
                        "swings": p in self.swinging,
                    }
                    for p in sorted(swings)
                    if stats[1][p]
                }
                if door_bones:
                    from dsfforza.convert import fh4_doors

                    active_doors = fh4_doors.swinging_doors(self, door_bones)
                    active_pairs = set(active_doors.values())
                    if active_doors:
                        pending, keys_of, door_spans, door_counts = self._repartition_fh4_body(
                            sections, lod, f, dy, dz, pool_cache, active_doors, out, per_section
                        )
            rem_swing = self.swinging - active_pairs
            relabelled = [
                part_relabel(labels, areas, comps, rem_swing, self.chassis) for _, _, areas, comps, labels in pending
            ]
            span = part_spans([(t, a, c, lab) for (_, t, a, c, _), lab in zip(pending, relabelled)], rem_swing)
            swings = {p.pair for p in self.panels_with(SWINGS)} - active_pairs
            for (name, tris, areas, comps, before), labels in zip(pending, relabelled):
                labels = part_trim(tris, areas, comps, labels, span, self.chassis)
                tears = self.report.setdefault("door_tears_m", {}).setdefault(str(lod), [0.0, 0.0])
                k_entry = keys_of[name]
                if isinstance(k_entry, tuple) and len(k_entry) == 3 and k_entry[0] == "arr":
                    edges_arr = surface_edges_arrays(k_entry[1], k_entry[2])
                    tears[0] += tear_length_arrays(before, edges_arr, swings)
                    tears[1] += tear_length_arrays(labels, edges_arr, rem_swing)
                else:
                    edges = surface_edges(k_entry)
                    tears[0] += tear_length(before, k_entry, swings, edges=edges)
                    tears[1] += tear_length(labels, k_entry, rem_swing, edges=edges)
                if isinstance(tris, tuple) and len(tris) == 3 and tris[0] == "arr":
                    off_l = 0
                    for sid, cnt in tris[1]:
                        out.set_sub_labels(sid, labels, off_l, cnt)
                        off_l += cnt
                else:
                    for (sid, k, _), pair in zip(tris, labels):
                        out[(sid, k)] = pair
                per_section[name] = Counter(labels) + door_counts.get(name, Counter())
            span.update(door_spans)
        else:
            span = dict(door_spans)
        doors = [d for d in span if self.panels[d].role in DOORS and d not in active_pairs]
        self._apply_cabin_door_cards(cabin, doors, span, out, per_section)
        if active_doors:
            from dsfforza.convert import fh4_doors

            fh4_doors.assign_interior_doors(sections, lod, active_doors, out, per_section)
        # The finest assignment has now resolved the moving door pairs.
        # Leave other draws (including trim in the same section) to the
        # original majority and span votes, before caching part membership.
        pane_owners = {}
        if names := getattr(getattr(self.car, "scene", None), "door_panes", ()):
            from dsfforza.convert import fh4_glass

            owners = fh4_glass.swinging_panes(self, names)
            pane_owners = {
                id(sub): owners[s.name]
                for s in sections
                if s.name in owners
                for sub in s.subsections
                if sub.lod == lod and sub.material == "window"
            }
        if active_doors:
            from dsfforza.convert import fh4_doors

            pane_owners.update(fh4_doors.majority_door_subs(sections, lod, active_doors))
        for group, members_ in majority.items():
            total = sum((v for _, _, v in members_), Counter())
            pair = total.most_common(1)[0][0]
            doors = [d for d in span if self.panels[d].role in DOORS] if group in door_groups else []
            for name, picks, _ in members_:
                for sid, k, _, c, normal in picks:
                    if sid in pane_owners:
                        out[(sid, k)] = pane_owners[sid]
                        continue
                    side = normal is not None and abs(normal[0]) >= 0.5  # not a sunroof or T-top
                    inside = [d for d in doors if side and within_span(c, span[d])]
                    if inside:
                        out[(sid, k)] = inside[0]
                    elif pair in span and not (side and within_span(c, span[pair])):
                        out[(sid, k)] = self.chassis
                    else:
                        out[(sid, k)] = pair
                per_section.setdefault(name, Counter()).update(out[(sid, k)] for sid, k, *_ in picks)
        if mixed_front:
            self._assign_mixed_front(mixed_front, mixed_lamps, lod, sections, out, per_section)
        # Keep the original body votes for shut lines, door spans and majorities.
        # Only an existing lid can take its rigid accessories (#1161). Never use
        # the skin's fallback role or change the sections that define the hinges.
        if getattr(self.car, "scene", None) is not None:
            from dsfforza.convert import fh4

            for sub, role in fh4.lid_accessories(self.car.body, sections, lod):
                if (pair := self._first((role,))) is not None:
                    out.reassign_sub(sub, pair, per_section["body"])
        self._assign[key] = out
        sub_owner = {id(sub): id(section) for section in sections for sub in section.subsections}
        members = out.members_by_owner(sub_owner)
        self._members[key] = members
        sec_rep = {name: {self.label(p): n for p, n in votes.items()} for name, votes in per_section.items()}
        self.report.setdefault("sections", {})[str(lod)] = sec_rep
        self._assign_cache_put(sections, lod, out, members, sec_rep)
        return out

    def label(self, pair) -> str:
        p = self.panels.get(pair)
        return f"{pair[0]},{pair[1]} {role_name(p.role) if p else '?'}"

    @staticmethod
    def _group_sub_tris(sections, lod: int, assign, partial_tris=None) -> tuple[dict, dict]:
        pair_sub_tris: dict[tuple, dict[int, tuple[np.ndarray, np.ndarray]]] = defaultdict(dict)
        sub_pair_ks: dict[int, dict[tuple, np.ndarray]] = {}
        use_map = isinstance(assign, _AssignMap)
        assign_get = assign.get
        for s in sections:
            for sub in s.subsections:
                if sub.lod != lod:
                    continue
                t_arr = sub.tri_array()
                n_t = len(t_arr)
                if not n_t:
                    continue
                sid = id(sub)
                if use_map:
                    sub_ks = assign.sub_pairs_ks(sid, n_t)
                else:
                    by_p: dict[tuple, list[int]] = defaultdict(list)
                    for k in range(n_t):
                        pr = assign_get((sid, k))
                        if pr is not None:
                            by_p[pr].append(k)
                    sub_ks = {pr: np.asarray(ks, dtype=np.int64) for pr, ks in by_p.items()}
                # Preserve source indices for native material routes. The draws
                # and seam users must see the same subset, without changing
                # the full entry's cached assignment (#1205).
                if partial_tris and sid in partial_tris:
                    allowed = list(partial_tris[sid])
                    sub_ks = {pr: ks[np.isin(ks, allowed)] for pr, ks in sub_ks.items()}
                    sub_ks = {pr: ks for pr, ks in sub_ks.items() if len(ks)}
                if sub_ks:
                    for pr, k_arr in sub_ks.items():
                        full_span = len(k_arr) == n_t and int(k_arr[0]) == 0 and int(k_arr[-1]) == n_t - 1
                        pair_sub_tris[pr][sid] = (k_arr, t_arr if full_span else t_arr[k_arr])
                    sub_pair_ks[sid] = sub_ks
        return pair_sub_tris, sub_pair_ks

    # -- geometry --
    def _geometry(
        self, builder, sections, lod, f: HostField, record_box: bool = False, vista=None, **kwargs
    ) -> dict[tuple, list]:
        """Per panel: add_geometry over that panel's triangles, then s9, s12 and
        normal deltas written into the new vertices."""
        assign = self.assignment(sections, lod)
        by_pair = self._members[(id(sections), lod)]
        kwargs.pop("glass_links", None)  # panels replace the glass links
        out = {}
        if record_box and self._boxes_lod is not None and lod > self._boxes_lod:
            record_box = False  # keep the boxes of the finest full-entry LOD
        if record_box and self._boxes_lod != lod:
            self.boxes.clear()
            self._boxes_lod = lod
        pair_sub_tris, sub_pair_ks = self._group_sub_tris(sections, lod, assign, kwargs.pop("partial_tris", None))
        self._seam = self._seam_map(sections, lod, assign, sub_pair_ks=sub_pair_ks)
        self._pin_near = self._pin_map(f)
        self._pin_cache: dict[tuple, float] = {}
        kwargs["exposed"] = True  # split_exposed's subsections: UV0/sky from the host (_expose)
        # Build SlotMapper once per LOD when section names are distinct (slot_for prefixes each
        # group with section.name.lower(), so panels' SlotMappers are independent per section).
        glass_slots = None
        if "glass_rect" not in kwargs and len({s.name.lower() for s in sections}) == len(sections):
            glass_slots = self.f2d.build_glass_slots(
                sections,
                lod,
                self.place,
                textures=kwargs.get("textures"),
                shared=kwargs.get("shared"),
            )
        for pair in sorted(by_pair):
            secs = [s for s in sections if id(s) in by_pair[pair]]
            triangles = pair_sub_tris.get(pair, {})
            coarse = vista.separate(secs, triangles) if vista else None
            subs = self.f2d.add_geometry(
                builder,
                secs,
                lod,
                self.place,
                wheel=False,
                sub_tris=triangles,
                glass_slots=glass_slots,
                **kwargs,
            )
            if coarse:
                original = self.f2d.add_geometry(
                    builder, secs, lod, self.place, wheel=False, sub_tris=coarse, glass_slots=glass_slots, **kwargs
                )
                vista.coarse.update(s.uid for s in original)
                subs.extend(original)
            pts = self._finish(builder, subs, pair, f, record_box=record_box)
            if record_box:
                self._record_box(pair, pts)
            if subs:
                out[pair] = subs
                self.drawn.add(pair)
        if record_box and isinstance(assign, _AssignMap) and assign.box_votes:
            self._restore_lid_boxes(assign, lod)
        backing = getattr(getattr(self.car, "scene", None), "exterior_backing", ())
        if backing and kwargs.get("textures") is not None:
            from dsfforza.convert import fh4_backing

            # Draw only on existing body panels. Keep the original points for
            # shut lines, seam pinning, hinge placement and collision boxes.
            owners = {pair: self.panels[pair].role for pair in out if self._rigid(pair)}
            for role in fh4_backing.BUMPER_ROLES.values():
                bumper = fh4_backing.bumper_panel(self.panels, role)
                if bumper in out and not self._bodyless_child(bumper):
                    owners[bumper] = role
            for pair, sub in fh4_backing.draw(
                backing, lod, sections, assign, builder, self.place, kwargs["textures"], owners
            ):
                self._finish(builder, [sub], pair, f, record_box=False)
                out[pair].append(sub)
        self.report["seam_positions"] = len(self._seam_written)
        return out

    def _rigid(self, pair) -> bool:
        """A panel that only crushes on a converted car (chassis, front
        structure, doors, wings), so its seams with others can be kept
        shut; bound() keeps it from swinging."""
        p = self.panels.get(pair)
        return p is not None and p.role in BODY

    # Doors and wings swing on vanilla cars. Their hinge limit is 0, but
    # forceOpenPanels opens vanilla doors wide (227, 266) and the converted RX-7's
    # and Mustang's door panels too, and a crash knocks them ajar. A converted door or
    # wing is a patch of the one-piece Forza skin cut along the host's panel
    # layout, not a Forza shut line, with no jamb or door card behind it (the
    # door cards are on the chassis): swung, its border opens into a jagged
    # slit onto the hollow body (testdrive9: the S5S Raptor behind its door,
    # the 250 GTO across its nose, where both wings meet with no bumper
    # section between them). Pinned seams (_pin_map) only hold while the
    # panels share a transform. So every rigid panel's vertices take the
    # chassis' transform slot (s9 byte 0) and keep their own panel-data index
    # (byte 1): they still dent with their own damage amount, and never swing.
    # A door or wing that is a Forza part (self.swinging, assignment) has the
    # Forza shut line as its border and keeps its own slot: it swings as vanilla.

    def bound(self, pair) -> tuple:
        """s9 bytes 0, 1 written on a panel's vertices: (transform slot, panel
        data index). Rigid panels use the chassis' slot, unless they swing."""
        return (self.chassis[0], pair[1]) if self._rigid(pair) and pair not in self.swinging else pair

    def _collect_seam_users(self, sections, lod: int, assign: dict, *, sub_pair_ks: dict | None = None) -> defaultdict:
        from dsfforza.convert import forza_materials as fm
        from dsfforza.formats.carbin import pool_arrays

        users = defaultdict(set)
        self._seam_paint = set()
        dy, dz = self.place.dy, self.place.dz
        q_cache: dict[int, tuple[object, np.ndarray, np.ndarray, np.ndarray]] = {}
        rigid_pairs = {p for p in self.panels if self._rigid(p)}
        for section in sections:
            for sub in section.subsections:
                if sub.lod != lod:
                    continue
                t_arr = sub.tri_array()
                if not len(t_arr):
                    continue
                sid = id(sub)
                if sub_pair_ks is not None:
                    raw_by_p = sub_pair_ks.get(sid)
                    if not raw_by_p:
                        continue
                    by_p = {p: ks for p, ks in raw_by_p.items() if p in rigid_pairs}
                else:
                    by_p_list: dict[tuple, list[int]] = defaultdict(list)
                    for k in range(len(t_arr)):
                        pair = assign.get((sid, k))
                        if pair in rigid_pairs:
                            by_p_list[pair].append(k)
                    by_p = by_p_list
                if not by_p:
                    continue
                pool = section.vertices_for(sub)
                pid = id(pool)
                cached_q = q_cache.get(pid)
                if cached_q is None:
                    p_pos = pool_arrays(pool)[0]
                    qx = np.clip(np.rint(-p_pos[:, 0] * POSITION_UNITS), -32768.0, 32767.0).astype(np.int64)
                    qy = np.clip(np.rint((p_pos[:, 1] + dy) * POSITION_UNITS), -32768.0, 32767.0).astype(np.int64)
                    qz = np.clip(np.rint((-p_pos[:, 2] + dz) * POSITION_UNITS), -32768.0, 32767.0).astype(np.int64)
                    cached_q = (pool, qx, qy, qz)
                    q_cache[pid] = cached_q
                else:
                    _, qx, qy, qz = cached_q
                paint = fm.classify(sub.material)[0] == fm.PAINT
                for pair, ks in by_p.items():
                    u_idx = np.unique(t_arr[ks])
                    for key in zip(qx[u_idx].tolist(), qy[u_idx].tolist(), qz[u_idx].tolist(), strict=True):
                        users[key].add(pair)
                        if paint:
                            self._seam_paint.add(key)
        return users

    @staticmethod
    def _quantised_pool_codes(pool, dy: float, dz: float) -> np.ndarray:
        from dsfforza.formats.carbin import pool_arrays

        p_pos = pool_arrays(pool)[0]
        qx = np.clip(np.rint(-p_pos[:, 0] * POSITION_UNITS), -32768.0, 32767.0).astype(np.int64)
        qy = np.clip(np.rint((p_pos[:, 1] + dy) * POSITION_UNITS), -32768.0, 32767.0).astype(np.int64)
        qz = np.clip(np.rint((-p_pos[:, 2] + dz) * POSITION_UNITS), -32768.0, 32767.0).astype(np.int64)
        return ((qx + 32768) << 32) | ((qy + 32768) << 16) | (qz + 32768)

    @staticmethod
    def _sub_rigid_ks(sid: int, n_t: int, assign, sub_pair_ks: dict | None, pair_bit: dict) -> dict:
        if sub_pair_ks is not None:
            raw_by_p = sub_pair_ks.get(sid)
            return {p: ks for p, ks in raw_by_p.items() if p in pair_bit} if raw_by_p else {}
        if isinstance(assign, _AssignMap):
            raw_by_p = assign.sub_pairs_ks(sid, n_t)
            return {p: ks for p, ks in raw_by_p.items() if p in pair_bit} if raw_by_p else {}
        by_p: dict = defaultdict(list)
        for k in range(n_t):
            pair = assign.get((sid, k))
            if pair in pair_bit:
                by_p[pair].append(k)
        return by_p

    def _collect_seam_arrays(self, sections, lod: int, assign: dict, *, sub_pair_ks: dict | None = None):
        """Collect packed int64 quantised vertex codes, rigid pair bitmasks, and paint flags."""
        from dsfforza.convert import forza_materials as fm

        dy, dz = self.place.dy, self.place.dz
        q_cache: dict[int, tuple[object, np.ndarray]] = {}
        rigid_pairs = sorted(p for p in self.panels if self._rigid(p))
        if len(rigid_pairs) > 62:
            return None
        pair_bit = {p: 1 << i for i, p in enumerate(rigid_pairs)}
        code_chunks: list[np.ndarray] = []
        bit_chunks: list[np.ndarray] = []
        paint_chunks: list[np.ndarray] = []
        for section in sections:
            for sub in section.subsections:
                if sub.lod != lod:
                    continue
                t_arr = sub.tri_array()
                n_t = len(t_arr)
                if not n_t:
                    continue
                by_p = self._sub_rigid_ks(id(sub), n_t, assign, sub_pair_ks, pair_bit)
                if not by_p:
                    continue
                pool = section.vertices_for(sub)
                pid = id(pool)
                cached_q = q_cache.get(pid)
                if cached_q is None:
                    pcodes = self._quantised_pool_codes(pool, dy, dz)
                    q_cache[pid] = (pool, pcodes)
                else:
                    _, pcodes = cached_q
                is_paint = fm.classify(sub.material)[0] == fm.PAINT
                for pair, ks in by_p.items():
                    full_span = (
                        isinstance(ks, np.ndarray) and len(ks) == n_t and int(ks[0]) == 0 and int(ks[-1]) == n_t - 1
                    )
                    c_u = pcodes[np.unique(t_arr if full_span else t_arr[ks])]
                    code_chunks.append(c_u)
                    bit_chunks.append(np.full(len(c_u), pair_bit[pair], dtype=np.int64))
                    paint_chunks.append(np.full(len(c_u), is_paint, dtype=bool))
        if not code_chunks:
            return rigid_pairs, np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64), np.empty(0, dtype=bool)
        all_codes = code_chunks[0] if len(code_chunks) == 1 else np.concatenate(code_chunks)
        all_bits = bit_chunks[0] if len(bit_chunks) == 1 else np.concatenate(bit_chunks)
        all_paint = paint_chunks[0] if len(paint_chunks) == 1 else np.concatenate(paint_chunks)
        order = np.argsort(all_codes, kind="mergesort")
        s_codes, s_bits, s_paint = all_codes[order], all_bits[order], all_paint[order]
        first_mask = np.empty(len(s_codes), dtype=bool)
        first_mask[0] = True
        first_mask[1:] = s_codes[1:] != s_codes[:-1]
        starts = np.flatnonzero(first_mask)
        return (
            rigid_pairs,
            s_codes[starts],
            np.bitwise_or.reduceat(s_bits, starts),
            np.logical_or.reduceat(s_paint, starts),
        )

    def _seam_map_fallback(self, sections, lod: int, assign: dict, *, sub_pair_ks: dict | None = None) -> dict:
        users = self._collect_seam_users(sections, lod, assign, sub_pair_ks=sub_pair_ks)
        parent = _group_seam_cells(users, SEAM_NEAR * POSITION_UNITS)

        def find_k(k):
            while parent.get(k, k) != k:
                parent[k] = parent.get(parent[k], parent[k])
                k = parent[k]
            return k

        groups = defaultdict(set)
        for key in list(parent):
            root = find_k(key)
            groups[root].update((key, root))
        self._seam_rep = {}
        for root, members in groups.items():
            pairs = set().union(*(users[k] for k in members))
            paint = any(k in self._seam_paint for k in members)
            for k in members:
                users[k] = pairs
                self._seam_rep[k] = root
                if paint:
                    self._seam_paint.add(k)
        out = {k: tuple(sorted(v)) for k, v in users.items() if len(v) > 1}
        self._seam_codes = {((k[0] + 32768) << 32) | ((k[1] + 32768) << 16) | (k[2] + 32768): v for k, v in out.items()}
        self._seam_code_arr = np.array(sorted(self._seam_codes), dtype=np.int64)
        self._seam_rep_codes = {
            ((k[0] + 32768) << 32) | ((k[1] + 32768) << 16) | (k[2] + 32768): (
                r[0] / POSITION_UNITS,
                r[1] / POSITION_UNITS,
                r[2] / POSITION_UNITS,
            )
            for k, r in self._seam_rep.items()
        }
        return out

    def _seam_map(self, sections, lod: int, assign: dict, *, sub_pair_ks: dict | None = None) -> dict:
        """Quantised position (int16 x3, as encoded) -> the rigid panels whose
        triangles use it, for positions on more than one."""
        packed = self._collect_seam_arrays(sections, lod, assign, sub_pair_ks=sub_pair_ks)
        if packed is None:
            return self._seam_map_fallback(sections, lod, assign, sub_pair_ks=sub_pair_ks)
        rigid_pairs, u_codes, u_masks, u_paint = packed
        parent_idx = _group_seam_cells_packed(u_codes, u_masks, SEAM_NEAR * POSITION_UNITS)

        def find_i(i: int) -> int:
            while parent_idx.get(i, i) != i:
                parent_idx[i] = parent_idx.get(parent_idx[i], parent_idx[i])
                i = parent_idx[i]
            return i

        groups_i: dict[int, list[int]] = defaultdict(list)
        for idx_c in list(parent_idx):
            rt = find_i(idx_c)
            if rt not in groups_i:
                groups_i[rt].append(rt)
            groups_i[rt].append(idx_c)
        self._seam_rep = {}
        self._seam_rep_codes: dict[int, tuple[float, float, float]] = {}
        for rt, members in groups_i.items():
            comb_mask = 0
            comb_paint = False
            for mi in members:
                comb_mask |= int(u_masks[mi])
                comb_paint = comb_paint or bool(u_paint[mi])
            rt_t = _unpack_raw_code(int(u_codes[rt]))
            rt_p = (rt_t[0] / POSITION_UNITS, rt_t[1] / POSITION_UNITS, rt_t[2] / POSITION_UNITS)
            for mi in members:
                u_masks[mi] = comb_mask
                if comb_paint:
                    u_paint[mi] = True
                mc = int(u_codes[mi])
                self._seam_rep[_unpack_raw_code(mc)] = rt_t
                self._seam_rep_codes[mc] = rt_p
        seam_idx = np.flatnonzero((u_masks & (u_masks - 1)) != 0)
        self._seam_paint = set()
        mask_to_tuple: dict[int, tuple] = {}
        out_dict: dict[tuple[int, int, int], tuple] = {}
        seam_codes: dict[int, tuple] = {}
        for si in seam_idx.tolist():
            m = int(u_masks[si])
            ptup = mask_to_tuple.get(m)
            if ptup is None:
                ptup = tuple(rigid_pairs[b] for b in range(len(rigid_pairs)) if (m >> b) & 1)
                mask_to_tuple[m] = ptup
            code = int(u_codes[si])
            k_t = _unpack_raw_code(code)
            out_dict[k_t] = ptup
            seam_codes[code] = ptup
            if u_paint[si]:
                self._seam_paint.add(k_t)
        self._seam_codes = seam_codes
        self._seam_code_arr = u_codes[seam_idx].copy() if len(seam_idx) else np.empty(0, dtype=np.int64)
        return out_dict

    # Seams that stay shut whatever the damage amounts (testdrive7: the S5S
    # Raptor's door panel border ran through the rear quarter and the front
    # wing as a sawtooth of Forza triangle edges, and opened into jagged black
    # slits after a side hit). A seam vertex is drawn at p + f * d on each
    # side, f being that panel's damage amount; sharing d closes the seam only
    # when both panels get the same f, which fullVisualDamage does and a real
    # impact doesn't. Only d = 0 keeps it shut for any f. Vanilla cars do that:
    # the vertices where doors, wings, sills and the chassis meet barely move
    # (median 0-3 mm on 147, 163, 227), while their middles dent; where they
    # move (wings against the front structure, 0.2-0.3 m on 163), the seam is
    # under the bonnet and backed by structure. Forza skins have no backing,
    # so seams between rigid panels on body paint are always pinned (d = 0;
    # 163's wing/front-structure border sits on the S5S Raptor's arch flare),
    # trim seams where the host's border stays still too, and the crush
    # fades in over SEAM_REACH. Other trim seams keep the shared d.

    @staticmethod
    def _border_nearest_py(f: HostField, cells: dict, n: int) -> int | None:
        ck = tuple(int(math.floor(c / SEAM_BORDER)) for c in f.points[n])
        best = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for m in cells.get((ck[0] + dx, ck[1] + dy, ck[2] + dz), ()):
                        if f.pairs[m] == f.pairs[n]:
                            continue
                        d = math.dist(f.points[m], f.points[n])
                        if d <= SEAM_BORDER and (best is None or d < best[0]):
                            best = (d, m)
        return None if best is None else best[1]

    @staticmethod
    def _border_motion_accel(f: HostField, rigid: list[int]):
        from dsfforza import _accel

        if not rigid:
            return np.empty(0, dtype=np.int32)
        uniq_pairs: dict = {}
        pair_ids = np.empty(len(rigid), dtype=np.int32)
        for i, n in enumerate(rigid):
            pr = f.pairs[n]
            pid = uniq_pairs.get(pr)
            if pid is None:
                pid = len(uniq_pairs)
                uniq_pairs[pr] = pid
            pair_ids[i] = pid
        r_pts = np.array([f.points[n] for n in rigid], dtype=np.float64)
        return _accel.border_motion(r_pts, pair_ids, SEAM_BORDER)

    def _border_motion(self, f: HostField) -> dict:
        """{frozenset of the two roles: median crush (m) of the host's vertices
        where panels of those roles meet} over the host's rigid panels."""
        if self._host_free_mesh:
            self.report["host_free_mesh"] = True
            return {}
        key = _field_token(f)
        if key in self._motion:
            out = self._motion[key]
            self.report.setdefault(
                "host_border_motion", {" | ".join(sorted(role_name(r) for r in k)): round(v, 3) for k, v in out.items()}
            )
            return out
        role_sig = tuple(sorted((pr, p.role) for pr, p in self.panels.items() if p.role in BODY))
        bm_cache = f.__dict__.setdefault("_border_motion_cache", {})
        if role_sig in bm_cache:
            out = bm_cache[role_sig]
            self._motion[key] = out
            self.report.setdefault(
                "host_border_motion", {" | ".join(sorted(role_name(r) for r in k)): round(v, 3) for k, v in out.items()}
            )
            return out
        rigid = [n for n, pr in enumerate(f.pairs) if self._rigid(pr)]
        moved = defaultdict(list)
        fast = self._border_motion_accel(f, rigid)
        cells = None
        if fast is None or (fast == -2).any():
            cells = defaultdict(list)
            for n in rigid:
                cells[tuple(int(math.floor(c / SEAM_BORDER)) for c in f.points[n])].append(n)
        if fast is not None:
            for i, m_idx in enumerate(fast.tolist()):
                n = rigid[i]
                m = self._border_nearest_py(f, cells, n) if m_idx == -2 else (rigid[m_idx] if m_idx >= 0 else None)
                if m is not None:
                    roles = frozenset((self.panels[f.pairs[n]].role, self.panels[f.pairs[m]].role))
                    moved[roles].append(math.sqrt(_dot(f.disp[n], f.disp[n])))
        else:
            for n in rigid:
                m = self._border_nearest_py(f, cells, n)
                if m is not None:
                    roles = frozenset((self.panels[f.pairs[n]].role, self.panels[f.pairs[m]].role))
                    moved[roles].append(math.sqrt(_dot(f.disp[n], f.disp[n])))
        out = {k: sorted(v)[len(v) // 2] for k, v in moved.items()}
        bm_cache[role_sig] = out
        self._motion[key] = out
        self.report.setdefault(
            "host_border_motion", {" | ".join(sorted(role_name(r) for r in k)): round(v, 3) for k, v in out.items()}
        )
        return out

    def _pinned(self, a, b, motion: dict) -> bool:
        """Is the seam between rigid panels a and b pinned: the host's border
        of these two roles stays still, or the host has no such border."""
        m = motion.get(frozenset((self.panels[a].role, self.panels[b].role)))
        return m is None or m <= SEAM_STILL

    def _pin_map(self, f: HostField) -> dict:
        """pair -> (pinned_pts (M, 3) float64, sorted_27cell_codes (C,) int64)."""
        motion = self._border_motion(f)
        pair_pts: dict[tuple, list] = defaultdict(list)
        count = 0
        for key, pairs in self._seam.items():
            if key not in self._seam_paint and not any(
                self._pinned(a, b, motion) for a in pairs for b in pairs if a < b
            ):
                continue
            p = (key[0] / POSITION_UNITS, key[1] / POSITION_UNITS, key[2] / POSITION_UNITS)
            for pair in pairs:
                pair_pts[pair].append(p)
            count += 1
        self.report.setdefault("pinned_seam_positions", []).append(count)
        inv_r = 1.0 / SEAM_REACH
        near: dict[tuple, tuple[np.ndarray, np.ndarray]] = {}
        for pair, pts_list in pair_pts.items():
            pts_arr = np.asarray(pts_list, dtype=np.float64).reshape(-1, 3)
            cells = np.floor(pts_arr * inv_r).astype(np.int64)
            nb = (cells[:, None, :] + _PIN_NEIGHBORS_ARR[None, :, :]).reshape(-1, 3)
            ccodes = ((nb[:, 0] + 4096) << 28) | ((nb[:, 1] + 4096) << 14) | (nb[:, 2] + 4096)
            near[pair] = (pts_arr, np.unique(ccodes))
        return near

    def _pin_weight(self, pair, p) -> float:
        """0 on a pinned seam of `pair`, rising smoothly to 1 at SEAM_REACH from it."""
        entry = self._pin_near.get(pair)
        if not entry:
            return 1.0
        px, py, pz = p
        inv_r = 1.0 / SEAM_REACH
        if isinstance(entry, tuple):
            pts_arr, cell_codes = entry
            qcode = (
                ((int(math.floor(px * inv_r)) + 4096) << 28)
                | ((int(math.floor(py * inv_r)) + 4096) << 14)
                | (int(math.floor(pz * inv_r)) + 4096)
            )
            at = int(np.searchsorted(cell_codes, qcode))
            if at >= len(cell_codes) or int(cell_codes[at]) != qcode:
                return 1.0
            ckey = (pair, p)
            cached = self._pin_cache.get(ckey)
            if cached is not None:
                return cached
            dx = pts_arr[:, 0] - px
            dy = pts_arr[:, 1] - py
            dz = pts_arr[:, 2] - pz
            best2 = min(SEAM_REACH * SEAM_REACH, float((dx * dx + dy * dy + dz * dz).min()))
            t = math.sqrt(best2) * inv_r
            val = t * t * (3 - 2 * t)
            self._pin_cache[ckey] = val
            return val
        pts = entry.get((int(math.floor(px * inv_r)), int(math.floor(py * inv_r)), int(math.floor(pz * inv_r))))
        if pts is None:
            return 1.0
        ckey = (pair, p)
        cached = self._pin_cache.get(ckey)
        if cached is not None:
            return cached
        best2 = SEAM_REACH * SEAM_REACH
        for qx, qy, qz in pts:
            ex, ey, ez = px - qx, py - qy, pz - qz
            d2 = ex * ex + ey * ey + ez * ez
            best2 = min(best2, d2)
        t = math.sqrt(best2) * inv_r
        val = t * t * (3 - 2 * t)
        self._pin_cache[ckey] = val
        return val

    def _pin_weights_batch(self, pair, pos_v: np.ndarray) -> np.ndarray | None:
        """Vectorized `_pin_weight(pair, p)` for an (N, 3) array; returns None if all 1.0."""
        entry = self._pin_near.get(pair)
        if not entry or not len(pos_v):
            return None
        if not isinstance(entry, tuple):
            return np.array([self._pin_weight(pair, tuple(r)) for r in pos_v.tolist()], dtype=np.float64)
        pts_arr, cell_codes = entry
        inv_r = 1.0 / SEAM_REACH
        qc = np.floor(pos_v * inv_r).astype(np.int64)
        qcodes = ((qc[:, 0] + 4096) << 28) | ((qc[:, 1] + 4096) << 14) | (qc[:, 2] + 4096)
        at = np.searchsorted(cell_codes, qcodes)
        hit = (at < len(cell_codes)) & (cell_codes[np.minimum(at, len(cell_codes) - 1)] == qcodes)
        if not hit.any():
            return None
        w = np.ones(len(pos_v), dtype=np.float64)
        hi = np.flatnonzero(hit)
        p_hi = pos_v[hi]
        from dsfforza import _accel

        w_hi = _accel.pin_weights(pts_arr, p_hi, SEAM_REACH)
        if w_hi is not None:
            w[hi] = w_hi
            return w
        lo_b = p_hi.min(axis=0) - SEAM_REACH
        hi_b = p_hi.max(axis=0) + SEAM_REACH
        in_box = (
            (pts_arr[:, 0] >= lo_b[0])
            & (pts_arr[:, 0] <= hi_b[0])
            & (pts_arr[:, 1] >= lo_b[1])
            & (pts_arr[:, 1] <= hi_b[1])
            & (pts_arr[:, 2] >= lo_b[2])
            & (pts_arr[:, 2] <= hi_b[2])
        )
        near_pts = pts_arr[in_box] if in_box.any() else pts_arr[:0]
        if not len(near_pts):
            return None
        r2_max = SEAM_REACH * SEAM_REACH
        chunk = max(1, 200_000 // max(1, len(near_pts)))
        for s0 in range(0, len(hi), chunk):
            sel = hi[s0 : s0 + chunk]
            diff = pos_v[sel, None, :] - near_pts[None, :, :]
            d2_min = (diff * diff).sum(axis=2).min(axis=1)
            best2 = np.minimum(r2_max, d2_min)
            t = np.sqrt(best2) * inv_r
            w[sel] = t * t * (3.0 - 2.0 * t)
        return w

    def _synth_disp_for_pair(self, pair, pos_v: np.ndarray) -> np.ndarray:
        """Synthesize host-free crush displacement `(N, 3)` via `mesh_fields.synthesize_crush`."""
        from dsfforza.convert.damage import mesh_fields

        if not len(pos_v):
            return np.empty((0, 3), dtype=np.float64)
        role = self.panels[pair].role if pair in self.panels else mesh_fields.CHASSIS_ROLE
        roles = np.full(len(pos_v), role, dtype=np.int32)
        s12_pos, _ = mesh_fields.synthesize_crush(
            pos_v,
            None,
            roles,
            self.forza_box,
            panel_boxes=self._hf_panel_boxes,
        )
        return s12_pos - pos_v

    def _disp(self, f: HostField, pair, p) -> tuple:
        """Crush displacement (s12 - position) at placed point p: the host
        panel's, inverse-distance weighted over its nearest vertices in
        normalised coordinates, scaled by the car size ratio."""
        cache = self.__dict__.setdefault("_disp_cache", {})
        key = (_field_token(f), pair, p)
        if key not in cache:
            if self._host_free_mesh:
                d = self._synth_disp_for_pair(pair, np.asarray([p], dtype=np.float64))[0]
                cache[key] = (float(d[0]), float(d[1]), float(d[2]))
            else:
                src, flip = self._source(f, pair)
                grid = f.by_pair[src] if src is not None else f.all_grid
                q = self._forza_norm(p)
                hits = grid.nearest((-q[0], q[1], q[2]) if flip else q, self.opts.k)
                cache[key] = self._weighted_disp(f, grid, flip, hits, f.box.scale_to(self.forza_box))
        return cache[key]

    @staticmethod
    def _weighted_disp(f: HostField, grid: Grid, flip: bool, hits, scale) -> tuple:
        """_disp from the nearest host vertices (grid.nearest's hits)."""
        wsum, d = 0.0, [0.0, 0.0, 0.0]
        for dist, n in hits:
            w = 1.0 / (dist + 0.02) ** 2
            disp = f.disp[grid.values[n]]
            if flip:
                disp = (-disp[0], disp[1], disp[2])
            for a in range(3):
                d[a] += w * disp[a]
            wsum += w
        return tuple(d[a] / wsum * scale[a] for a in range(3)) if wsum else (0.0, 0.0, 0.0)

    @staticmethod
    def _weighted_disp_uniform_arr(
        f_disp: np.ndarray, gvals: np.ndarray, d2: np.ndarray, idxs: np.ndarray, scale, *, flip: bool
    ) -> np.ndarray:
        """Vectorized _weighted_disp returning (N, 3) float64 directly."""
        n_ps, m = d2.shape
        disp_m = f_disp[gvals[idxs]].reshape(n_ps, m, 3)
        if flip:
            disp_m = disp_m.copy()
            disp_m[:, :, 0] = -disp_m[:, :, 0]
        wsum = np.zeros(n_ps, dtype=np.float64)
        acc0 = np.zeros(n_ps, dtype=np.float64)
        acc1 = np.zeros(n_ps, dtype=np.float64)
        acc2 = np.zeros(n_ps, dtype=np.float64)
        for j in range(m):
            dt = d2[:, j] + 0.02
            w = 1.0 / (dt * dt)
            acc0 += w * disp_m[:, j, 0]
            acc1 += w * disp_m[:, j, 1]
            acc2 += w * disp_m[:, j, 2]
            wsum += w
        ok = wsum != 0.0
        out = np.zeros((n_ps, 3), dtype=np.float64)
        np.divide(acc0, wsum, out=out[:, 0], where=ok)
        np.divide(acc1, wsum, out=out[:, 1], where=ok)
        np.divide(acc2, wsum, out=out[:, 2], where=ok)
        out[:, 0] *= scale[0]
        out[:, 1] *= scale[1]
        out[:, 2] *= scale[2]
        return out

    @staticmethod
    def _weighted_disp_uniform(
        f_disp: np.ndarray, gvals: np.ndarray, d2: np.ndarray, idxs: np.ndarray, scale, *, flip: bool
    ) -> tuple[list, list, list]:
        """Vectorized _weighted_disp for uniform hit count m per point, exact summation order."""
        out = DamagePlan._weighted_disp_uniform_arr(f_disp, gvals, d2, idxs, scale, flip=flip)
        return out[:, 0].tolist(), out[:, 1].tolist(), out[:, 2].tolist()

    def _disp_array(self, f: HostField, pair, pos_v: np.ndarray, raw_codes: np.ndarray) -> np.ndarray:
        """Array-native crush displacement (N, 3) float64 for one panel's vertices."""
        n = len(pos_v)
        if not n:
            return np.empty((0, 3), dtype=np.float64)
        if self._host_free_mesh:
            return self._synth_disp_for_pair(pair, pos_v)
        _, first, inv = np.unique(raw_codes, return_index=True, return_inverse=True)
        pos_u = pos_v[first]
        src, flip = self._source(f, pair)
        grid = f.by_pair[src] if src is not None else f.all_grid
        scale = f.box.scale_to(self.forza_box)
        if "_forza_norm" not in self.__dict__ and hasattr(self, "forza_box"):
            fc = np.asarray(self.forza_box.centre, dtype=np.float64)
            fhs = np.asarray(self.forza_box.size, dtype=np.float64) / 2.0
            qs = np.ascontiguousarray((pos_u - fc) / fhs, dtype=np.float64)
            if flip:
                qs[:, 0] = -qs[:, 0]
        else:
            qs = np.array([self._forza_norm(tuple(p)) for p in pos_u.tolist()], dtype=np.float64)
            if flip:
                qs[:, 0] = -qs[:, 0]
        dists, idxs, lens = grid.nearest_arrays(qs, self.opts.k)
        f_disp = f.__dict__.get("_disp_arr")
        if f_disp is None:
            f_disp = f._disp_arr = np.asarray(f.disp, dtype=np.float64).reshape(-1, 3)
        gvals = grid.__dict__.get("_val_arr")
        if gvals is None:
            gvals = grid._val_arr = np.asarray(grid.values, dtype=np.intp)
        n_ps = len(pos_u)
        if n_ps and len(lens) == n_ps and int(lens[0]) > 0 and (lens == lens[0]).all():
            m = int(lens[0])
            disp_u = self._weighted_disp_uniform_arr(f_disp, gvals, dists.reshape(n_ps, m), idxs, scale, flip=flip)
        else:
            disp_u = np.empty((n_ps, 3), dtype=np.float64)
            off = 0
            d_list = dists.tolist()
            i_list = idxs.tolist()
            for row_i, c in enumerate(lens.tolist()):
                hits = [(d_list[j], i_list[j]) for j in range(off, off + c)]
                off += c
                disp_u[row_i] = self._weighted_disp(f, grid, flip, hits, scale)
        return disp_u[inv]

    def _norm_queries(self, ps: list, *, flip: bool):
        if "_forza_norm" not in self.__dict__ and hasattr(self, "forza_box"):
            fc = np.asarray(self.forza_box.centre, dtype=np.float64)
            fhs = np.asarray(self.forza_box.size, dtype=np.float64) / 2.0
            qs = (np.array(ps, dtype=np.float64) - fc) / fhs
            if flip:
                qs[:, 0] = -qs[:, 0]
            return qs, qs.tolist()
        qs = [self._forza_norm(p) for p in ps]
        if flip:
            qs = [(-q[0], q[1], q[2]) for q in qs]
        return qs, qs

    def _disp_prefetch_host_free(self, cache: dict, fid: int, keys) -> None:
        by_pair: dict[tuple, list] = defaultdict(list)
        seen_k: set[tuple] = set()
        for pair, p in keys:
            ck = (fid, pair, p)
            if ck not in cache and ck not in seen_k:
                seen_k.add(ck)
                by_pair[pair].append(p)
        for pair, pts_list in by_pair.items():
            disp_arr = self._synth_disp_for_pair(pair, np.asarray(pts_list, dtype=np.float64).reshape(-1, 3))
            for p, row in zip(pts_list, disp_arr.tolist(), strict=True):
                cache[(fid, pair, p)] = (row[0], row[1], row[2])

    def _disp_prefetch(self, f: HostField, keys) -> None:
        """_disp for many (pair, p) at once into its cache (Grid.nearest_arrays per
        host grid; exact math.dist on the k winners matches _disp bit-for-bit)."""
        cache = self.__dict__.setdefault("_disp_cache", {})
        fid = _field_token(f)
        if self._host_free_mesh:
            self._disp_prefetch_host_free(cache, fid, keys)
            return
        groups = defaultdict(dict)  # (source panel, flip) -> {p: [pairs]}
        for pair, p in keys:
            if (fid, pair, p) not in cache:
                groups[self._source(f, pair)].setdefault(p, []).append(pair)
        if not groups:
            return
        scale = f.box.scale_to(self.forza_box)
        f_disp = f.__dict__.get("_disp_arr")
        if f_disp is None:
            f_disp = f._disp_arr = np.asarray(f.disp, dtype=np.float64).reshape(-1, 3)
        for (src, flip), todo in groups.items():
            grid = f.by_pair[src] if src is not None else f.all_grid
            ps = list(todo)
            qs, qs_list = self._norm_queries(ps, flip=flip)
            _, idxs, lens = grid.nearest_arrays(qs, self.opts.k)
            n_ps = len(ps)
            gpts = grid.points
            gvals = grid.__dict__.get("_val_arr")
            if gvals is None:
                gvals = grid._val_arr = np.asarray(grid.values, dtype=np.intp)
            if n_ps and len(lens) == n_ps and int(lens[0]) > 0 and (lens == lens[0]).all():
                m = int(lens[0])
                d2 = np.fromiter(
                    (
                        math.dist(q, gpts[n])
                        for q, row in zip(qs_list, idxs.reshape(n_ps, m).tolist(), strict=True)
                        for n in row
                    ),
                    dtype=np.float64,
                    count=n_ps * m,
                ).reshape(n_ps, m)
                o0, o1, o2 = self._weighted_disp_uniform(f_disp, gvals, d2, idxs, scale, flip=flip)
                for p, v0, v1, v2 in zip(ps, o0, o1, o2, strict=True):
                    value = (v0, v1, v2)
                    for pair in todo[p]:
                        cache[(fid, pair, p)] = value
            else:
                off = 0
                i_list = idxs.tolist()
                for q, p, c in zip(qs_list, ps, lens.tolist(), strict=True):
                    hits = [(math.dist(q, gpts[i_list[j]]), i_list[j]) for j in range(off, off + c)]
                    off += c
                    value = self._weighted_disp(f, grid, flip, hits, scale)
                    for pair in todo[p]:
                        cache[(fid, pair, p)] = value

    def _exposed_box(self, tag: str, pair, p) -> Box | None:
        """Projection box of an exposed vertex: the bay's, or its panel's (bonnet,
        else boot lid, by the panel's role or the nearer one)."""
        kind = _kind_of(tag)
        if kind != "inner":
            return self.exposed_boxes.get(kind)
        role = self.panels[pair].role if pair in self.panels else None
        name = "trunk" if role in (5, 124) else "hood" if role == 4 else None
        boxes = {k: b for k, b in self.exposed_boxes.items() if k in ("hood", "trunk")}
        if name is None and boxes:
            name = min(boxes, key=lambda k: abs(boxes[k].centre[2] - p[2]))
        return boxes.get(name)

    def _expose(self, builder, sub, pair, verts: list[int] | None = None) -> None:
        """UV0 and baked sky for the vertices add_geometry marked with an
        EXPOSED_SENTINEL (split_exposed's inner faces and bay trims): a planar
        projection of the vertex in its box onto the tag's picture of the shared
        chassis texture (EXPOSED_MAP), and exposed_sky."""
        stride, buf = sub.stride, builder.buffers[sub.stride]
        if verts is None:
            first, count = sub.first_index, sub.index_count
            verts = sorted({sub.base_vertex + i for i in builder.indices[first : first + count]})
        if len(verts) == 0:
            return
        v_arr = np.asarray(verts, dtype=np.int64)
        u32 = np.frombuffer(buf, dtype=np.uint32)
        uv_u32 = u32[(v_arr * stride + 8) >> 2]
        cand_mask = (uv_u32 >= _EXPOSED_MIN_U32) & (uv_u32 <= _EXPOSED_MAX_U32)
        if not cand_mask.any():
            return
        cand_idx = np.flatnonzero(cand_mask)
        cand_u32 = uv_u32[cand_idx]
        at = np.searchsorted(_EXPOSED_SENTINEL_ARR, cand_u32)
        sub_hit = (at < len(_EXPOSED_SENTINEL_ARR)) & (
            _EXPOSED_SENTINEL_ARR[np.minimum(at, len(_EXPOSED_SENTINEL_ARR) - 1)] == cand_u32
        )
        if not sub_hit.any():
            return
        hit_idx = cand_idx[sub_hit]
        tags_u32 = _EXPOSED_TAGS_U32
        stats = self.report.setdefault("exposed", Counter())
        for v, code in zip(v_arr[hit_idx].tolist(), uv_u32[hit_idx].tolist(), strict=True):
            at = v * stride
            tag = tags_u32[code]
            p = tuple(c / POSITION_UNITS for c in struct.unpack_from("<3h", buf, at))
            box = self._exposed_box(tag, pair, p)
            rect, au, av = EXPOSED_MAP[tag]
            if box is None:
                uv = ((rect[0] + rect[1]) / 2, (rect[2] + rect[3]) / 2)
            else:
                t = [
                    min(1.0, max(0.0, (p[a] - box.lo[a]) / box.size[a])) if box.size[a] > 1e-3 else 0.5
                    for a in (au, av)
                ]
                uv = (
                    rect[0] + t[0] * (rect[1] - rect[0]),
                    rect[3] - t[1] * (rect[3] - rect[2]) if av == 1 else rect[2] + t[1] * (rect[3] - rect[2]),
                )
            struct.pack_into("<2e", buf, at + 8, *uv)
            sky = exposed_sky(tag, stored_normal(buf, at + LAYOUT[stride][1]))
            struct.pack_into("<h", buf, at + 6, round(sky * POSITION_UNITS))
            stats[_kind_of(tag) + " vertices"] += 1

    def _is_local(self, f: HostField, material: bytes) -> bool:
        """A material of the entry itself (Chassis/Lights) rather than a shared one."""
        if material in f.local:
            return True
        cached = f.__dict__.get("_shared_materials")  # (uv1 it was made from, set)
        if cached is None or cached[0] is not f.uv1:
            shared = set(self.f2d.SHARED.values()) | set(self.f2d.SHARED_EXTERIOR.values())
            if f.uv1 is not None:
                shared |= {t[3] for t in f.uv1.tris if not t[4]}
            cached = f._shared_materials = (f.uv1, shared)
        return material not in cached[1]

    def _uv1(
        self,
        f: HostField,
        p,
        pair,
        material: bytes,
        any_panel: bool = False,
        normal=None,
        chart: int | None = None,
        *,
        lamp: bool = False,
    ):
        """(UV1, host chart) or None."""
        fid = _field_token(f)
        key = (
            (fid, pair, material, p, any_panel, normal, chart, True)
            if lamp
            else (fid, pair, material, p, any_panel, normal, chart)
        )
        cache = self.__dict__.setdefault("_uv1_cache", {})
        if key not in cache:
            cache[key] = f.uv1.lookup(
                self._forza_norm(p), pair, material, self._is_local(f, material), any_panel, normal, chart, lamp=lamp
            )
        return cache[key]

    def _uv1_prefetch(self, f: HostField, items) -> None:
        """_uv1 for many (p, pair, material, any_panel, normal, chart[, lamp]) at once into
        its cache (Uv1Field.lookup_many)."""
        cache = self.__dict__.setdefault("_uv1_cache", {})
        fid = _field_token(f)
        todo_keys = []
        todo_raw = []
        seen = set()
        for item in items:
            p, pair, material, any_panel, normal, chart = item[:6]
            lamp = bool(item[6]) if len(item) > 6 else False
            key = (
                (fid, pair, material, p, any_panel, normal, chart, True)
                if lamp
                else (fid, pair, material, p, any_panel, normal, chart)
            )
            if key not in cache and key not in seen:
                seen.add(key)
                todo_keys.append(key)
                todo_raw.append((p, pair, material, any_panel, normal, chart, lamp))
        if not todo_keys:
            return
        if "_forza_norm" not in self.__dict__ and hasattr(self, "forza_box"):
            fc = np.asarray(self.forza_box.centre, dtype=np.float64)
            fhs = np.asarray(self.forza_box.size, dtype=np.float64) / 2.0
            normed = ((np.array([r[0] for r in todo_raw], dtype=np.float64) - fc) / fhs).tolist()
            vals = [
                (tuple(qn), pair, material, self._is_local(f, material), any_panel, normal, chart, lamp)
                for qn, (_, pair, material, any_panel, normal, chart, lamp) in zip(normed, todo_raw, strict=True)
            ]
        else:
            vals = [
                (self._forza_norm(p), pair, material, self._is_local(f, material), any_panel, normal, chart, lamp)
                for p, pair, material, any_panel, normal, chart, lamp in todo_raw
            ]
        for key, hit in zip(todo_keys, f.uv1.lookup_many(vals), strict=True):
            cache[key] = hit

    _UNPACK_3H = struct.Struct("<3h").unpack_from
    _PACK_3E = struct.Struct("<3e").pack_into
    _PACK_2E = struct.Struct("<2e").pack_into

    def _paint_mat(self, f: HostField) -> bytes:
        """Host paint material UID for `f` (exterior uses SHARED_EXTERIOR['paint'] when present)."""
        ext_paint = self.f2d.SHARED_EXTERIOR["paint"]
        if f.uv1 is not None and ("m", ext_paint) in f.uv1.groups:
            return ext_paint
        return self.f2d.PAINT

    def _prefetch(self, builder, subs, pair, f: HostField) -> list:
        """Fill the _disp and _uv1 caches with what _finish asks of them, at once, and
        return per-sub parsed vertex data so _finish doesn't unpack each vertex twice."""
        rigid = self._rigid(pair)
        seam = self._seam
        seam_rep = self._seam_rep
        disp, uv1 = [], []
        parsed = []
        has_uv1 = f.uv1 is not None
        paint_mat = self._paint_mat(f)
        check_seam = rigid and bool(seam)
        for sub in subs:
            if sub.stride not in LAYOUT:
                parsed.append(None)
                continue
            o9, o5, _ = LAYOUT[sub.stride]
            buf, stride = builder.buffers[sub.stride], sub.stride
            idx = builder.indices[sub.first_index : sub.first_index + sub.index_count]
            base = sub.base_vertex
            if not idx:
                parsed.append((idx, np.empty(0, dtype=np.int64), np.empty((0, 3), dtype=np.float64), [], [], [], None))
                continue
            v_arr = np.unique(np.asarray(idx, dtype=np.int64) + base)
            n_buf = len(buf) // stride
            raw_v = np.ndarray((n_buf, 3), dtype="<i2", buffer=buf, offset=0, strides=(stride, 2))[v_arr]
            pos_v = raw_v.astype(np.float64) / POSITION_UNITS
            raw_list = list(zip(raw_v[:, 0].tolist(), raw_v[:, 1].tolist(), raw_v[:, 2].tolist(), strict=True))
            pos_list = list(zip(pos_v[:, 0].tolist(), pos_v[:, 1].tolist(), pos_v[:, 2].tolist(), strict=True))
            seam_info: list[tuple[tuple, tuple] | None] = [None] * len(v_arr)
            if check_seam:
                seam_get = seam.get
                rep_get = seam_rep.get
                for vi, (raw, p) in enumerate(zip(raw_list, pos_list, strict=True)):
                    others = seam_get(raw)
                    if others and pair in others:
                        rep = rep_get(raw, raw)
                        at_p = (rep[0] / POSITION_UNITS, rep[1] / POSITION_UNITS, rep[2] / POSITION_UNITS)
                        seam_info[vi] = (others, at_p)
                        for q in others:
                            disp.append((q, at_p))
                    else:
                        disp.append((pair, p))
            else:
                for p in pos_list:
                    disp.append((pair, p))
            uv1_info = None
            if stride == 32 and has_uv1:
                sub_local = self._is_local(f, sub.material)
                u8 = np.frombuffer(buf, dtype=np.uint8)
                offs_base = v_arr * stride
                is_lamp_l = (u8[offs_base + (o9 + 2)] > 0).tolist()
                b0_l = u8[offs_base + o5].tolist()
                b1_l = u8[offs_base + (o5 + 1)].tolist()
                sub_mat = sub.material
                uv1_info = []
                for p, is_lamp, b0, b1 in zip(pos_list, is_lamp_l, b0_l, b1_l, strict=True):
                    material = paint_mat if (not is_lamp and sub_local) else sub_mat
                    nrm = _stored_normal_cached(b0, b1)
                    uv1.append((p, pair, material, False, nrm, None, is_lamp))
                    uv1_info.append((material, nrm, is_lamp))
            parsed.append((idx, v_arr, pos_v, raw_list, pos_list, seam_info, uv1_info))
        self._disp_prefetch(f, disp)
        if uv1:
            self._uv1_prefetch(f, uv1)
        return parsed

    def _group_uv1_subs(self, builder, parsed_subs: list, f: HostField):
        paint_mat = self._paint_mat(f)
        groups: dict[tuple[bytes, bool], list] = defaultdict(list)
        sub_sizes: dict[int, int] = {}
        o9, o5, _ = LAYOUT[32]
        for si, (sub, _idx, v_arr, raw_codes, pos_v, _seam_pos) in enumerate(parsed_subs):
            if sub.stride != 32 or not len(v_arr):
                continue
            u8 = np.frombuffer(builder.buffers[32], dtype=np.uint8)
            offs_base = v_arr * 32
            is_lamp = u8[offs_base + (o9 + 2)] > 0
            b0 = u8[offs_base + o5].copy()
            b1 = u8[offs_base + (o5 + 1)].copy()
            del u8
            sub_local = self._is_local(f, sub.material)
            sub_sizes[si] = len(v_arr)
            mat = paint_mat if sub_local else sub.material
            if is_lamp.all():
                groups[(sub.material, True)].append(
                    (si, np.arange(len(v_arr), dtype=np.intp), pos_v, raw_codes, b0, b1)
                )
            elif not is_lamp.any():
                groups[(mat, False)].append((si, np.arange(len(v_arr), dtype=np.intp), pos_v, raw_codes, b0, b1))
            else:
                li, ni = np.flatnonzero(is_lamp), np.flatnonzero(~is_lamp)
                groups[(sub.material, True)].append((si, li, pos_v[li], raw_codes[li], b0[li], b1[li]))
                groups[(mat, False)].append((si, ni, pos_v[ni], raw_codes[ni], b0[ni], b1[ni]))
        return groups, sub_sizes

    def _finish_uv1_host_free(self, builder, parsed_subs: list, pair) -> dict[int, tuple]:
        """Synthesize host-free planar decal UV1 arrays for all 32-byte subs of one panel."""
        from dsfforza.convert.damage import mesh_fields
        from dsfforza.convert.plates import PLATE_UV

        buf = builder.buffers.get(32)
        if buf is None:
            return {}
        role = self.panels[pair].role if pair in self.panels else mesh_fields.CHASSIS_ROLE
        o9, o5, _ = LAYOUT[32]
        u8 = np.frombuffer(buf, dtype=np.uint8)
        n_buf = len(buf) // 32
        uv0_all = np.ndarray((n_buf, 2), dtype="<f2", buffer=buf, offset=8, strides=(32, 2))
        u0, v0, u1, v1 = PLATE_UV
        plate_mats = {self.f2d.PAINT, self.f2d.SHARED_EXTERIOR["paint"]}
        results: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        for si, (sub, _idx, v_arr, _raw_codes, pos_v, _seam_pos) in enumerate(parsed_subs):
            if sub.stride != 32 or not len(v_arr):
                continue
            offs = v_arr * 32
            is_lit = u8[offs + (o9 + 2)] > 0
            nrm = _stored_normals_arr(u8[offs + o5], u8[offs + (o5 + 1)])
            roles = np.full(len(v_arr), role, dtype=np.int32)
            if sub.material in plate_mats:
                sub_uv0 = uv0_all[v_arr].astype(np.float64)
                is_plate = (
                    (sub_uv0[:, 0] >= u0 - 1e-3)
                    & (sub_uv0[:, 0] <= u1 + 1e-3)
                    & (sub_uv0[:, 1] >= v0 - 1e-3)
                    & (sub_uv0[:, 1] <= v1 + 1e-3)
                )
            else:
                is_plate = None
            uv_arr = mesh_fields.synthesize_decal_uv1(
                pos_v,
                nrm,
                roles,
                self.forza_box,
                is_lit_lamp=is_lit,
                is_plate=is_plate,
                panel_boxes=self._hf_panel_boxes,
            )
            results[si] = (uv_arr, np.zeros(len(v_arr), dtype=np.int32), np.ones(len(v_arr), dtype=bool))
        del u8, uv0_all
        return results

    def _finish_uv1_batch(self, builder, parsed_subs: list, pair, f: HostField) -> dict[int, tuple]:
        """Compute UV1 and host chart arrays for all 32-byte subs of one panel in coalesced batches."""
        if self._host_free_mesh:
            return self._finish_uv1_host_free(builder, parsed_subs, pair)
        if f.uv1 is None:
            return {}
        groups, sub_sizes = self._group_uv1_subs(builder, parsed_subs, f)
        if not groups:
            return {}
        results: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {
            si: (
                np.empty((nv, 2), dtype=np.float64),
                np.full(nv, -1, dtype=np.int32),
                np.zeros(nv, dtype=bool),
            )
            for si, nv in sub_sizes.items()
        }
        use_fast_norm = "_forza_norm" not in self.__dict__ and hasattr(self, "forza_box")
        if use_fast_norm:
            fc = np.asarray(self.forza_box.centre, dtype=np.float64)
            fhs = np.asarray(self.forza_box.size, dtype=np.float64) / 2.0
        uv1_field = f.uv1
        for (material, lamp), chunks in groups.items():
            is_loc = self._is_local(f, material)
            gkey = uv1_field.resolve_group(pair, material, local=is_loc, any_panel=False, chart=None, lamp=lamp)
            if gkey is None:
                continue
            pos_all = chunks[0][2] if len(chunks) == 1 else np.concatenate([c[2] for c in chunks], axis=0)
            rc_all = chunks[0][3] if len(chunks) == 1 else np.concatenate([c[3] for c in chunks])
            b0_all = chunks[0][4] if len(chunks) == 1 else np.concatenate([c[4] for c in chunks])
            b1_all = chunks[0][5] if len(chunks) == 1 else np.concatenate([c[5] for c in chunks])
            b01 = (b0_all.astype(np.uint64) << np.uint64(8)) | b1_all.astype(np.uint64)
            _, first, inv = np.unique(
                (rc_all.astype(np.uint64) << np.uint64(16)) | b01, return_index=True, return_inverse=True
            )
            pos_u = pos_all[first]
            q_pts = (
                np.ascontiguousarray((pos_u - fc) / fhs, dtype=np.float64)
                if use_fast_norm
                else np.array([self._forza_norm(tuple(p)) for p in pos_u.tolist()], dtype=np.float64)
            )
            uv_u, ch_u, val_u = uv1_field.lookup_group_arrays(
                gkey,
                q_pts,
                _stored_normals_arr(b0_all[first], b1_all[first]),
                np.ones(len(pos_u), dtype=bool),
                pair,
                material,
                local=is_loc,
                any_panel=False,
                chart=None,
                lamp=lamp,
            )
            uv_all, ch_all, val_all = uv_u[inv], ch_u[inv], val_u[inv]
            off = 0
            for si, loc_idx, _, _, _, _ in chunks:
                m = len(loc_idx)
                dst_uv, dst_ch, dst_val = results[si]
                dst_uv[loc_idx] = uv_all[off : off + m]
                dst_ch[loc_idx] = ch_all[off : off + m]
                dst_val[loc_idx] = val_all[off : off + m]
                off += m
        return results

    def _collect_panel_seams(self, builder, parsed_subs: list, uv1_results: dict, f: HostField):
        paint_mat = self._paint_mat(f)
        stride = 32
        o9, o5, _ = LAYOUT[32]
        o9_2 = o9 + 2
        u8 = np.frombuffer(builder.buffers[32], dtype=np.uint8)
        sub_seams: dict[int, tuple] = {}
        by_grp: dict[tuple[bytes, int, bool], list] = defaultdict(list)
        for si, (sub, _idx, v_arr, raw_codes, pos_v, _seam_pos) in enumerate(parsed_subs):
            uv_res = uv1_results.get(si)
            if uv_res is None or not len(v_arr) or sub.index_count < 3 or not uv_res[2].any():
                continue
            chart_arr = uv_res[1]
            n_tris = sub.index_count // 3
            idx_arr = np.asarray(builder.indices[sub.first_index : sub.first_index + n_tris * 3], dtype=np.int64)
            tri_v = idx_arr.reshape(n_tris, 3) + sub.base_vertex
            tri_loc = tri_v - v_arr[0] if int(v_arr[-1] - v_arr[0]) + 1 == len(v_arr) else np.searchsorted(v_arr, tri_v)
            c0, c1, c2 = chart_arr[tri_loc[:, 0]], chart_arr[tri_loc[:, 1]], chart_arr[tri_loc[:, 2]]
            seam_idx = np.flatnonzero((c0 >= 0) & (c1 >= 0) & (c2 >= 0) & ((c0 != c1) | (c1 != c2)))
            if not len(seam_idx):
                continue
            sc0, sc1, sc2 = c0[seam_idx], c1[seam_idx], c2[seam_idx]
            target_ch = np.where(sc1 == sc2, sc1, sc0)
            tri_lists = tri_v[seam_idx].tolist()
            loc_lists = tri_loc[seam_idx].tolist()
            sc_lists = list(zip(sc0.tolist(), sc1.tolist(), sc2.tolist(), target_ch.tolist(), strict=True))
            sub_seams[si] = ((sub.first_index + seam_idx * 3).tolist(), tri_lists, sc_lists)
            sub_local = self._is_local(f, sub.material)
            asks_seen: set[tuple[int, int]] = set()
            for tv_row, tl_row, (ca, cb, cc, ch) in zip(tri_lists, loc_lists, sc_lists, strict=True):
                for j, cj in enumerate((ca, cb, cc)):
                    if cj == ch:
                        continue
                    v = tv_row[j]
                    k = (v, ch)
                    if k in asks_seen:
                        continue
                    asks_seen.add(k)
                    at_v = v * stride
                    is_lamp = bool(u8[at_v + o9_2] > 0)
                    mat = paint_mat if (not is_lamp and sub_local) else sub.material
                    loc_j = tl_row[j]
                    by_grp[(mat, ch, is_lamp)].append(
                        (si, v, ch, int(raw_codes[loc_j]), int(u8[at_v + o5]), int(u8[at_v + o5 + 1]), pos_v[loc_j])
                    )
        del u8
        return sub_seams, by_grp

    def _split_seams_panel_prefetch(
        self,
        builder,
        parsed_subs: list,
        uv1_results: dict,
        pair,
        f: HostField,
    ) -> tuple[dict[int, tuple], dict[tuple[int, int, int], tuple | None]]:
        """Coalesce UV1 seam queries across all 32-byte submodels of one panel."""
        if self._host_free_mesh or f.uv1 is None or not uv1_results:
            return {}, {}
        sub_seams, by_grp = self._collect_panel_seams(builder, parsed_subs, uv1_results, f)
        panel_hits: dict[tuple[int, int, int], tuple | None] = {}
        if not by_grp:
            return sub_seams, panel_hits
        use_fast_norm = "_forza_norm" not in self.__dict__ and hasattr(self, "forza_box")
        if use_fast_norm:
            fc = np.asarray(self.forza_box.centre, dtype=np.float64)
            fhs = np.asarray(self.forza_box.size, dtype=np.float64) / 2.0
        uv1_field = f.uv1
        for (mat, ch, is_lamp), items in by_grp.items():
            is_loc = self._is_local(f, mat)
            gkey = uv1_field.resolve_group(pair, mat, local=is_loc, any_panel=False, chart=ch, lamp=is_lamp)
            if gkey is None:
                for si, v, ch_i, *_ in items:
                    panel_hits[(si, v, ch_i)] = None
                continue
            m = len(items)
            rc_g = np.fromiter((it[3] for it in items), dtype=np.uint64, count=m)
            b0_g = np.fromiter((it[4] for it in items), dtype=np.uint8, count=m)
            b1_g = np.fromiter((it[5] for it in items), dtype=np.uint8, count=m)
            dedup_u64 = (rc_g << np.uint64(16)) | (b0_g.astype(np.uint64) << np.uint64(8)) | b1_g.astype(np.uint64)
            _, first, inv = np.unique(dedup_u64, return_index=True, return_inverse=True)
            pos_u = np.array([items[i][6] for i in first.tolist()], dtype=np.float64)
            q_pts = (
                np.ascontiguousarray((pos_u - fc) / fhs, dtype=np.float64)
                if use_fast_norm
                else np.array([self._forza_norm(tuple(p)) for p in pos_u.tolist()], dtype=np.float64)
            )
            uv_u, ch_u, val_u = uv1_field.lookup_group_arrays(
                gkey,
                q_pts,
                _stored_normals_arr(b0_g[first], b1_g[first]),
                np.ones(len(first), dtype=bool),
                pair,
                mat,
                local=is_loc,
                any_panel=False,
                chart=ch,
                lamp=is_lamp,
            )
            uv_list, ch_list, val_list = uv_u.tolist(), ch_u.tolist(), val_u.tolist()
            for (si, v, ch_i, *_), ui in zip(items, inv.tolist(), strict=True):
                panel_hits[(si, v, ch_i)] = ((uv_list[ui][0], uv_list[ui][1]), ch_list[ui]) if val_list[ui] else None
        return sub_seams, panel_hits

    def _apply_split_seams_arr(
        self,
        builder,
        sub,
        si: int,
        seam_data: tuple,
        panel_hits: dict[tuple[int, int, int], tuple | None],
    ) -> None:
        buf = builder.buffers[sub.stride]
        stride = sub.stride
        seam_starts, tri_lists, sc_lists = seam_data
        copies: dict[tuple[int, int], int | None] = {}
        for t, tv_row, (ca, cb, cc, ch) in zip(seam_starts, tri_lists, sc_lists, strict=True):
            for j, cj in enumerate((ca, cb, cc)):
                if cj == ch:
                    continue
                v = tv_row[j]
                key = (v, ch)
                if key not in copies:
                    copies[key] = None
                    hit = panel_hits[(si, v, ch)]
                    new = len(buf) // stride
                    why = (
                        "no hit"
                        if hit is None
                        else "other chart"
                        if hit[1] != ch
                        else "16-bit range"
                        if new - sub.base_vertex > 0xFFFF
                        else None
                    )
                    if why:
                        stats = self.report.setdefault("seam_skipped", {})
                        stats[why] = stats.get(why, 0) + 1
                    if why is None:
                        buf += buf[v * stride : (v + 1) * stride]
                        struct.pack_into("<2e", buf, new * stride + 12, *hit[0])
                        copies[key] = new
                        self.report["seam_vertices"] = self.report.get("seam_vertices", 0) + 1
                if copies[key] is not None:
                    builder.indices[t + j] = copies[key] - sub.base_vertex

    def _parse_finish_subs(self, builder, subs, pair, *, rigid: bool):
        seam_codes = self.__dict__.get("_seam_codes")
        seam_code_arr = self.__dict__.get("_seam_code_arr")
        seam_rep_codes = self.__dict__.get("_seam_rep_codes")
        check_seam = rigid and bool(seam_codes) and seam_code_arr is not None and len(seam_code_arr) > 0
        parsed_subs, non_seam_pos, non_seam_rc, seam_disp_asks = [], [], [], []
        for sub in subs:
            if sub.stride not in LAYOUT:
                continue
            buf, stride = builder.buffers[sub.stride], sub.stride
            idx = builder.indices[sub.first_index : sub.first_index + sub.index_count]
            if not idx:
                continue
            v_arr = np.unique(np.asarray(idx, dtype=np.int64) + sub.base_vertex)
            raw_v = np.ndarray((len(buf) // stride, 3), dtype="<i2", buffer=buf, offset=0, strides=(stride, 2))[v_arr]
            raw_codes = _pack_raw_codes(raw_v)
            pos_v = raw_v.astype(np.float64) / POSITION_UNITS
            seam_pos = (
                self._extract_sub_seams(raw_codes, pair, seam_codes, seam_code_arr, seam_rep_codes, seam_disp_asks)
                if check_seam
                else []
            )
            if seam_pos:
                seam_mask = np.zeros(len(v_arr), dtype=bool)
                for vi, _, _, _ in seam_pos:
                    seam_mask[vi] = True
                ns_m = ~seam_mask
                if ns_m.any():
                    non_seam_pos.append(pos_v[ns_m])
                    non_seam_rc.append(raw_codes[ns_m])
            else:
                non_seam_pos.append(pos_v)
                non_seam_rc.append(raw_codes)
            parsed_subs.append((sub, idx, v_arr, raw_codes, pos_v, seam_pos))
        return parsed_subs, non_seam_pos, non_seam_rc, seam_disp_asks

    @staticmethod
    def _extract_sub_seams(raw_codes, pair, seam_codes, seam_code_arr, seam_rep_codes, seam_disp_asks):
        at = np.searchsorted(seam_code_arr, raw_codes)
        cand_m = (at < len(seam_code_arr)) & (seam_code_arr[np.minimum(at, len(seam_code_arr) - 1)] == raw_codes)
        if not cand_m.any():
            return []
        seam_pos: list[tuple[int, int, tuple, tuple]] = []
        for vi in np.flatnonzero(cand_m).tolist():
            code = int(raw_codes[vi])
            others = seam_codes.get(code)
            if others and pair in others:
                at_p = seam_rep_codes.get(code)
                if at_p is None:
                    r_t = _unpack_raw_code(code)
                    at_p = (r_t[0] / POSITION_UNITS, r_t[1] / POSITION_UNITS, r_t[2] / POSITION_UNITS)
                seam_pos.append((vi, code, others, at_p))
                for q in others:
                    seam_disp_asks.append((q, at_p))
        return seam_pos

    def _prefetch_seam_pins(self, seam_pos: list) -> None:
        pin_cache = self._pin_cache
        by_q: dict[tuple, list[tuple]] = defaultdict(list)
        seen_q: set[tuple] = set()
        for _, _, others, at_p in seam_pos:
            for q in others:
                ck = (q, at_p)
                if ck not in pin_cache and ck not in seen_q:
                    seen_q.add(ck)
                    by_q[q].append(at_p)
        for q, pts_list in by_q.items():
            w_q = self._pin_weights_batch(q, np.asarray(pts_list, dtype=np.float64).reshape(-1, 3))
            if w_q is None:
                for at_p in pts_list:
                    pin_cache[(q, at_p)] = 1.0
            else:
                for at_p, wv in zip(pts_list, w_q.tolist(), strict=True):
                    pin_cache[(q, at_p)] = wv

    def _sub_disp_array(
        self, pos_v, seam_pos, all_ns_disp, ns_off: int, disp_cache, fid: int, pair, *, rigid: bool
    ) -> tuple[np.ndarray, int]:
        nv = len(pos_v)
        if not seam_pos:
            disp_arr = all_ns_disp[ns_off : ns_off + nv].copy()
            if rigid:
                w_arr = self._pin_weights_batch(pair, pos_v)
                if w_arr is not None:
                    disp_arr *= w_arr[:, None]
            return disp_arr, ns_off + nv
        disp_arr = np.empty((nv, 3), dtype=np.float64)
        seam_mask = np.zeros(nv, dtype=bool)
        for vi, _, _, _ in seam_pos:
            seam_mask[vi] = True
        ns_idx = np.flatnonzero(~seam_mask)
        n_ns = len(ns_idx)
        if n_ns:
            ns_d = all_ns_disp[ns_off : ns_off + n_ns]
            ns_off += n_ns
            if rigid:
                w_ns = self._pin_weights_batch(pair, pos_v[ns_idx])
                if w_ns is not None:
                    ns_d = ns_d * w_ns[:, None]
            disp_arr[ns_idx] = ns_d
        if rigid:
            self._prefetch_seam_pins(seam_pos)
        for vi, code, others, at_p in seam_pos:
            ds = [disp_cache[(fid, q, at_p)] for q in others]
            inv_n = 1.0 / len(ds)
            d0 = sum(d[0] for d in ds) * inv_n
            d1 = sum(d[1] for d in ds) * inv_n
            d2 = sum(d[2] for d in ds) * inv_n
            self._seam_written.add((fid, _unpack_raw_code(code)))
            if rigid:
                w = min(self._pin_cache[(q, at_p)] for q in others)
                d0, d1, d2 = w * d0, w * d1, w * d2
            disp_arr[vi, 0], disp_arr[vi, 1], disp_arr[vi, 2] = d0, d1, d2
        return disp_arr, ns_off

    def _finish(self, builder, subs, pair, f: HostField, *, record_box: bool = True) -> list:
        """Write s9 bytes 0-1, s12, the s5 normal delta and (32-byte vertices) the
        decal-atlas UV1 of the vertices `subs` use."""
        points: list = []
        rigid = self._rigid(pair)
        b0_bnd, b1_bnd = self.bound(pair)
        fid = _field_token(f)
        parsed_subs, non_seam_pos, non_seam_rc, seam_disp_asks = self._parse_finish_subs(
            builder, subs, pair, rigid=rigid
        )
        if not parsed_subs:
            return points
        if non_seam_pos:
            all_ns_pos = non_seam_pos[0] if len(non_seam_pos) == 1 else np.concatenate(non_seam_pos, axis=0)
            all_ns_rc = non_seam_rc[0] if len(non_seam_rc) == 1 else np.concatenate(non_seam_rc)
            if self._bodyless_child(pair):
                # Bodyless child of a damage panel, as on 160 record 55.
                # No independent crush field. See research/hierarchy.md.
                all_ns_disp = np.zeros_like(all_ns_pos)
            else:
                all_ns_disp = self._disp_array(f, pair, all_ns_pos, all_ns_rc)
        else:
            all_ns_disp = np.empty((0, 3), dtype=np.float64)
        if seam_disp_asks:
            self._disp_prefetch(f, seam_disp_asks)
        disp_cache = self.__dict__.setdefault("_disp_cache", {})
        uv1_results = self._finish_uv1_batch(builder, parsed_subs, pair, f)
        sub_seams, panel_seam_hits = self._split_seams_panel_prefetch(builder, parsed_subs, uv1_results, pair, f)
        ns_off = 0
        for si, (sub, idx, v_arr, _raw_codes, pos_v, seam_pos) in enumerate(parsed_subs):
            self._expose(builder, sub, pair, verts=v_arr)
            o9, o5, o12 = LAYOUT[sub.stride]
            buf, stride = builder.buffers[sub.stride], sub.stride
            n_buf = len(buf) // stride
            disp_arr, ns_off = self._sub_disp_array(
                pos_v, seam_pos, all_ns_disp, ns_off, disp_cache, fid, pair, rigid=rigid
            )
            dmg_arr = pos_v + disp_arr
            u8 = np.frombuffer(buf, dtype=np.uint8)
            s9_offs = v_arr * stride + o9
            u8[s9_offs] = b0_bnd
            u8[s9_offs + 1] = b1_bnd
            del u8
            np.ndarray((n_buf, 3), dtype="<f2", buffer=buf, offset=o12, strides=(stride, 2))[v_arr] = dmg_arr.astype(
                "<f2"
            )
            uv_res = uv1_results.get(si)
            has_charts = False
            if uv_res is not None and uv_res[2].any():
                uv_arr, _chart_arr, val_mask = uv_res
                has_charts = True
                dst_v = v_arr if val_mask.all() else v_arr[val_mask]
                src_uv = uv_arr if val_mask.all() else uv_arr[val_mask]
                np.ndarray((n_buf, 2), dtype="<f2", buffer=buf, offset=12, strides=(stride, 2))[dst_v] = src_uv.astype(
                    "<f2"
                )
            if record_box:
                points.extend(zip(pos_v[:, 0].tolist(), pos_v[:, 1].tolist(), pos_v[:, 2].tolist(), strict=True))
            if len(idx) >= 3:
                _write_normal_deltas(buf, stride, o5, sub.base_vertex, idx, v_arr, pos_v, dmg_arr)
            if has_charts and si in sub_seams:
                self._apply_split_seams_arr(builder, sub, si, sub_seams[si], panel_seam_hits)
        return points

    @staticmethod
    def _seam_tri_starts(builder, sub, charts: dict) -> list[int]:
        n_tris = sub.index_count // 3
        if not n_tris or not charts:
            return []
        idx_arr = np.asarray(builder.indices[sub.first_index : sub.first_index + n_tris * 3], dtype=np.int64)
        tri_v = idx_arr.reshape(n_tris, 3) + sub.base_vertex
        max_v = int(tri_v.max())
        chart_arr = np.full(max_v + 1, -1, dtype=np.int32)
        c_keys = np.fromiter(charts.keys(), dtype=np.int64, count=len(charts))
        c_vals = np.fromiter(charts.values(), dtype=np.int32, count=len(charts))
        valid_c = c_keys <= max_v
        chart_arr[c_keys[valid_c]] = c_vals[valid_c]
        c0 = chart_arr[tri_v[:, 0]]
        c1 = chart_arr[tri_v[:, 1]]
        c2 = chart_arr[tri_v[:, 2]]
        seam_idx = np.flatnonzero((c0 >= 0) & (c1 >= 0) & (c2 >= 0) & ((c0 != c1) | (c1 != c2)))
        return [sub.first_index + ti * 3 for ti in seam_idx.tolist()]

    def _split_seams(self, builder, sub, f: HostField, pair, pos, charts) -> None:
        """A triangle whose corners took UV1 from different host charts would
        stretch across the decal atlas (scratch rows between the tiles show as
        long streaks). Put the triangle on the chart most of its corners use:
        the other corners get a copy of their vertex with UV1 from that chart."""
        buf = builder.buffers[sub.stride]
        stride, o5 = sub.stride, LAYOUT[sub.stride][1]
        seam_ts = self._seam_tri_starts(builder, sub, charts)
        if not seam_ts:
            return
        # The lookups below at once (_uv1_prefetch): the loop only appends vertices
        # and changes the indices of the triangle it is at.
        asks = {}
        o9_2 = LAYOUT[stride][0] + 2
        for t in seam_ts:
            tri = [sub.base_vertex + builder.indices[t + j] for j in range(3)]
            cs = [charts[v] for v in tri]
            chart = Counter(cs).most_common(1)[0][0]
            for j, v in enumerate(tri):
                if cs[j] != chart and (v, chart) not in asks:
                    is_lamp = buf[v * stride + o9_2] > 0
                    material = sub.material
                    if not is_lamp and self._is_local(f, material):
                        material = self._paint_mat(f)
                    asks[(v, chart)] = (
                        pos[v],
                        pair,
                        material,
                        False,
                        stored_normal(buf, v * stride + o5),
                        chart,
                        is_lamp,
                    )
        if asks:
            self._uv1_prefetch(f, list(asks.values()))
        copies: dict[tuple, int | None] = {}
        for t in seam_ts:
            tri = [sub.base_vertex + builder.indices[t + j] for j in range(3)]
            cs = [charts[v] for v in tri]
            chart = Counter(cs).most_common(1)[0][0]
            for j, v in enumerate(tri):
                if cs[j] == chart:
                    continue
                key = (v, chart)
                if key not in copies:
                    copies[key] = None
                    is_lamp = buf[v * stride + o9_2] > 0
                    material = sub.material
                    if not is_lamp and self._is_local(f, material):
                        material = self._paint_mat(f)  # as in _finish: non-lamp Lights triangles
                    hit = self._uv1(
                        f, pos[v], pair, material, normal=stored_normal(buf, v * stride + o5), chart=chart, lamp=is_lamp
                    )
                    new = len(buf) // stride
                    why = (
                        "no hit"
                        if hit is None
                        else "other chart"
                        if hit[1] != chart
                        else "16-bit range"
                        if new - sub.base_vertex > 0xFFFF
                        else None
                    )
                    if why:
                        stats = self.report.setdefault("seam_skipped", {})
                        stats[why] = stats.get(why, 0) + 1
                    if why is None:
                        buf += buf[v * stride : (v + 1) * stride]
                        struct.pack_into("<2e", buf, new * stride + 12, *hit[0])
                        copies[key] = new
                        self.report["seam_vertices"] = self.report.get("seam_vertices", 0) + 1
                if copies[key] is not None:
                    builder.indices[t + j] = copies[key] - sub.base_vertex

    def _merge(self, builder, panel_subs: dict[tuple, list], *, sources=None) -> list:
        """Part-0 submodels: every panel's triangles again, one submodel per
        material (split when the vertex span passes 16 bits), on the same vertices."""
        by_material = defaultdict(list)
        for pair in sorted(panel_subs):
            for s in panel_subs[pair]:
                by_material[s.material].append(s)
        merged = []
        from dsfforza.convert.dsf_common import PAINT_LOD1

        for material, subs in by_material.items():
            # Keep the exterior's native paint-panel draws for decoded scenes.
            # See research/fh4-import.md, "Panel draws".
            separate = material == PAINT_LOD1 and getattr(self.car, "scene", None) is not None
            groups, current = [], []
            lo = hi = None
            for s in sorted(subs, key=lambda s: s.base_vertex):
                idx = builder.indices[s.first_index : s.first_index + s.index_count]
                s_lo, s_hi = s.base_vertex + min(idx), s.base_vertex + max(idx)
                if current and (separate or max(hi, s_hi) - min(lo, s_lo) > 0xFFFF):
                    groups.append((lo, current))
                    current, lo, hi = [], None, None
                current.append(s)
                lo = s_lo if lo is None else min(lo, s_lo)
                hi = s_hi if hi is None else max(hi, s_hi)
            if current:
                groups.append((lo, current))
            for base, group in groups:
                first = len(builder.indices)
                b_idx = builder.indices
                for s in group:
                    delta = s.base_vertex - base
                    sl = b_idx[s.first_index : s.first_index + s.index_count]
                    if delta == 0:
                        b_idx.extend(sl)
                    else:
                        b_idx.extend([i + delta for i in sl])
                new = self.f2d.NewSub(
                    builder.new_uid(),
                    material,
                    group[0].stride,
                    base,
                    first,
                    len(builder.indices) - first,
                    group[0].flag,
                )
                builder.subs.append(new)
                merged.append(new)
                if sources is not None:
                    sources.append((new, group))
        return merged

    def plate_panel(self, plate, lod: int) -> tuple[int, int]:
        """Resolve the damage panel pair `(slot, model)` for a host-free `Plate`."""
        from dsfforza.convert import plates as plates_mod

        kind, roles = section_rule(f"{plate.surface}{plates_mod.SECTION_SUFFIX}{plate.end}")
        centre = plate.point(0.0, 0.0, lod)
        if kind == "fixed":
            return self._first(roles) or self.chassis
        if kind == "side":
            return self._side_panel(roles, centre) or self.chassis
        if kind == "majority":
            cands = [p for p in self.panels_with(roles) if self._host_box(p.pair) is not None]
            if cands:

                def _box_dist2(panel: Panel) -> float:
                    box = self._host_box(panel.pair)
                    assert box is not None
                    return sum(
                        (
                            (box.lo[a] - centre[a]) ** 2
                            if centre[a] < box.lo[a]
                            else ((centre[a] - box.hi[a]) ** 2 if centre[a] > box.hi[a] else 0.0)
                        )
                        for a in range(3)
                    )

                return min(cands, key=_box_dist2).pair
        return self._first(roles) or self.chassis

    def append_host_free_plates(
        self,
        builder,
        panel_subs: dict[tuple, list],
        plates_list: list,
        lod: int,
        *,
        exterior: bool,
    ) -> None:
        """Synthesize host-free stride-32 plate submodels via `plates.synthesize_plate_mesh`
        with panel-matched `s9`, synthesized `s12` crush targets, and `PLATE_CLEAN_UV1`."""
        from dsfforza.convert import plates as plates_mod
        from dsfforza.convert.damage import mesh_fields

        if not plates_list:
            return
        for plate in plates_list:
            pair = self.plate_panel(plate, lod)
            b0, b1 = self.bound(pair)
            s9 = (b0, b1, 0, 1)
            base_pm = plates_mod.synthesize_plate_mesh(
                plate, lod=lod, exterior=exterior, s9=s9, uv1=plates_mod.PLATE_CLEAN_UV1
            )
            pos_arr = np.asarray(base_pm.positions, dtype=np.float64)
            nrm_arr = np.asarray(base_pm.normals, dtype=np.float64)
            role = self.panels[pair].role if pair in self.panels else mesh_fields.CHASSIS_ROLE
            roles = np.full(len(pos_arr), role, dtype=np.int32)
            s12_pos, _ = mesh_fields.synthesize_crush(
                pos_arr,
                nrm_arr,
                roles,
                self.forza_box,
                panel_boxes=self._hf_panel_boxes,
            )
            pm = plates_mod.synthesize_plate_mesh(
                plate,
                lod=lod,
                exterior=exterior,
                s9=s9,
                uv1=plates_mod.PLATE_CLEAN_UV1,
                crush_positions=[tuple(row) for row in s12_pos.tolist()],
            )
            idx_list = list(struct.unpack(f"<{len(pm.indices) // 2}H", pm.indices))
            sub = builder.add_flat(pm.material, pm.vertices, idx_list)
            if not np.allclose(s12_pos, pos_arr, atol=1e-6):
                verts = list(range(sub.base_vertex, sub.base_vertex + pm.vertex_count))
                _write_normal_deltas(
                    builder.buffers[sub.stride],
                    sub.stride,
                    LAYOUT[sub.stride][1],
                    sub.base_vertex,
                    idx_list,
                    verts,
                    pos_arr,
                    s12_pos,
                )
            panel_subs.setdefault(pair, []).append(sub)
            self.drawn.add(pair)

    def full_lod(self, builder, part_lods: dict, mask: int, lod: int, **kwargs) -> None:
        """Full entry, one detail mask: per-panel MODL parts plus the merged part 0."""
        hf_plates = kwargs.pop("host_free_plates", None)
        if kwargs.get("lamps") is not None:
            self._lamps = kwargs["lamps"]
        vista = kwargs.pop("vista", None)
        panel_subs = self._geometry(
            builder, self.car.body, lod, self.full_field, record_box=True, vista=vista, **kwargs
        )
        if hf_plates:
            self.append_host_free_plates(builder, panel_subs, hf_plates, lod, exterior=False)
        if vista:
            vista.install(self, builder, panel_subs, kwargs["textures"])
        for pair, subs in panel_subs.items():
            part = self.panels[pair].part if pair in self.panels else None
            if part is not None and part != 0:
                part_lods.setdefault(part, {}).setdefault(mask, []).extend(subs)
        part_lods.setdefault(0, {})[mask] = self._merge(builder, panel_subs)
        self.report["panels"].setdefault(
            str(mask), {self.label(p): sum(s.index_count // 3 for s in subs) for p, subs in panel_subs.items()}
        )

    def exterior(self, builder, lod: int, sections=None, **kwargs) -> list:
        """Exterior entry: the merged body only (vanilla exteriors have no panel parts).
        sections: the body's sections to draw (default all; cockpit.chase leaves out the LOD-1 cabin)."""
        hf_plates = kwargs.pop("host_free_plates", None)
        panel_subs = self._geometry(
            builder, self.car.body if sections is None else sections, lod, self.ext_field, **kwargs
        )
        if hf_plates:
            self.append_host_free_plates(builder, panel_subs, hf_plates, lod, exterior=True)
        sources = [] if builder.dial_trace else None
        merged = self._merge(builder, panel_subs, sources=sources)
        drop = {id(s) for subs in panel_subs.values() for s in subs}
        compact(builder, [s for s in builder.subs if id(s) not in drop])
        if sources is not None:
            builder.rebase_dial(sources)
        return merged

    @staticmethod
    def _collect_interior_uv1_buffers(stream, interior):
        from dsfforza.convert.cockpit import DASHBOARD_INSTRUMENT

        drsp = child(child(interior, "MDXN"), "DRSP")
        buffers, index_buffers, users = {}, {}, defaultdict(dict)
        for e in drsp.children:
            if e.tag == "VXCK":
                hd = payload(stream, child(e, "VXHD"))
                stride = struct.unpack_from("<I", hd, 12)[0]
                elements = vm.parse_vdcl(payload(stream, child(e, "VDCL")))
                e8 = next((x for x in elements if x.semantic == 8), None)
                e5 = next((x for x in elements if x.semantic == 5), None)
                if (
                    e8 is not None
                    and e8.components == 4
                    and e8.type == 8
                    and elements[0].semantic == 0
                    and e8.name_hash != DASHBOARD_INSTRUMENT
                ):
                    buffers[hd[:8]] = (child(e, "VXDT"), stride, e8.offset + 4, e5.offset if e5 else None)
            elif e.tag == "IXCK":
                index_buffers[payload(stream, child(e, "IXHD"))[:8]] = payload(stream, child(e, "IXDT"))
        for e in drsp.children:
            if e.tag != "SBMC":
                continue
            d = payload(stream, child(e, "SBBH"))
            if d[16:24] not in buffers:
                continue
            (base,) = struct.unpack_from("<I", d, 0x20)
            first, count = struct.unpack_from("<II", d, 0x38)
            ib = index_buffers[d[0x30:0x38]]
            vs_arr = np.unique(np.frombuffer(ib, dtype="<u2", count=count, offset=first * 2).astype(np.int64) + base)
            mat = d[8:16]
            u_map = users[d[16:24]]
            for v in vs_arr.tolist():
                u_map[v] = mat
        return buffers, users

    def _interior_uv1_host_free(self, stream, interior) -> int:
        """Synthesize host-free planar decal UV1 on the rebuilt interior entry's 32-byte vertices."""
        from dsfforza.convert.damage import mesh_fields

        buffers, users = self._collect_interior_uv1_buffers(stream, interior)
        written = 0
        bonnet_box = self._hf_panel_boxes.get(mesh_fields.BONNET_ROLE)
        for uid, (vxdt, stride, o_uv1, o5) in buffers.items():
            u_map = users[uid]
            if not u_map:
                continue
            buf = bytearray(payload(stream, vxdt))
            n_buf = len(buf) // stride
            v_arr = np.asarray(sorted(u_map), dtype=np.int64)
            raw_all = np.ndarray((n_buf, 3), dtype="<i2", buffer=buf, offset=0, strides=(stride, 2))
            pos_v = raw_all[v_arr].astype(np.float64) / POSITION_UNITS
            u8 = np.frombuffer(buf, dtype=np.uint8)
            if o5 is not None:
                nrm_arr = _stored_normals_arr(u8[v_arr * stride + o5], u8[v_arr * stride + o5 + 1])
            else:
                nrm_arr = np.zeros((len(v_arr), 3), dtype=np.float64)
            roles = np.full(len(v_arr), mesh_fields.CHASSIS_ROLE, dtype=np.int32)
            if bonnet_box is not None:
                lo_b = np.asarray(bonnet_box.lo, dtype=np.float64) - 0.02
                hi_b = np.asarray(bonnet_box.hi, dtype=np.float64) + 0.02
                roles[((pos_v >= lo_b) & (pos_v <= hi_b)).all(axis=1)] = mesh_fields.BONNET_ROLE
            uv_arr = mesh_fields.synthesize_decal_uv1(
                pos_v,
                nrm_arr,
                roles,
                self.forza_box,
                panel_boxes=self._hf_panel_boxes,
            )
            np.ndarray((n_buf, 2), dtype="<f2", buffer=buf, offset=o_uv1, strides=(stride, 2))[v_arr] = uv_arr.astype(
                "<f2"
            )
            written += len(v_arr)
            del raw_all, u8
            vxdt.payload = bytes(buf)
        self.report["interior_uv1"] = written
        return written

    def interior_uv1(self, stream, interior) -> int:
        """Decal-atlas UV1 for the rebuilt interior entry's 32-byte vertices (its
        outer shell's paint: the bonnet seen from the cockpit), from the host
        interior's shell by nearest triangle of the same material class, any
        panel. Call after the interior is rebuilt. Returns vertices written."""
        if self._host_free_mesh:
            return self._interior_uv1_host_free(stream, interior)
        if self.int_uv1 is None:
            return 0
        f = self.__dict__.get("_int_field")
        if f is None:
            f = self._int_field = HostField([], [], [], self.int_uv1.box, uv1=self.int_uv1, local=self.int_local)
        buffers, users = self._collect_interior_uv1_buffers(stream, interior)
        written = 0
        use_fast_norm = "_forza_norm" not in self.__dict__ and hasattr(self, "forza_box")
        if use_fast_norm:
            fc = np.asarray(self.forza_box.centre, dtype=np.float64)
            fhs = np.asarray(self.forza_box.size, dtype=np.float64) / 2.0
        uv1_field = f.uv1
        for uid, (vxdt, stride, o_uv1, o5) in buffers.items():
            u_map = users[uid]
            if not u_map:
                continue
            buf = bytearray(payload(stream, vxdt))
            n_buf = len(buf) // stride
            by_mat: dict[bytes, list[int]] = defaultdict(list)
            for v, mat in u_map.items():
                by_mat[mat].append(v)
            raw_all = np.ndarray((n_buf, 3), dtype="<i2", buffer=buf, offset=0, strides=(stride, 2))
            u8 = np.frombuffer(buf, dtype=np.uint8)
            for material, v_list in by_mat.items():
                is_loc = self._is_local(f, material)
                gkey = uv1_field.resolve_group((0, 0), material, local=is_loc, any_panel=True, chart=None, lamp=False)
                if gkey is None:
                    continue
                v_arr = np.asarray(v_list, dtype=np.int64)
                pos_v = raw_all[v_arr].astype(np.float64) / POSITION_UNITS
                q_pts = (
                    np.ascontiguousarray((pos_v - fc) / fhs, dtype=np.float64)
                    if use_fast_norm
                    else np.array([self._forza_norm(tuple(p)) for p in pos_v.tolist()], dtype=np.float64)
                )
                if o5 is not None:
                    nrm_arr = _stored_normals_arr(u8[v_arr * stride + o5], u8[v_arr * stride + o5 + 1])
                    has_arr = np.ones(len(v_arr), dtype=bool)
                else:
                    nrm_arr = np.zeros((len(v_arr), 3), dtype=np.float64)
                    has_arr = np.zeros(len(v_arr), dtype=bool)
                uv_arr, _, val_mask = uv1_field.lookup_group_arrays(
                    gkey,
                    q_pts,
                    nrm_arr,
                    has_arr,
                    (0, 0),
                    material,
                    local=is_loc,
                    any_panel=True,
                    chart=None,
                    lamp=False,
                )
                if val_mask.any():
                    v_hit = v_arr if val_mask.all() else v_arr[val_mask]
                    uv_hit = uv_arr if val_mask.all() else uv_arr[val_mask]
                    np.ndarray((n_buf, 2), dtype="<f2", buffer=buf, offset=o_uv1, strides=(stride, 2))[v_hit] = (
                        uv_hit.astype("<f2")
                    )
                    written += len(v_hit)
            del raw_all, u8
            vxdt.payload = bytes(buf)
        self.report["interior_uv1"] = written
        return written

    # -- hierarchy --
    def _unbind_fixed_spoiler(self, h: upvh_mod.Hierarchy, out: bytearray, report: dict) -> None:
        # A single wing section can include the entire engine lid and stop lamp.
        # Keep the panel's damage binding, but give it the vanilla no-animation
        # range when Forza has no articulated wing. The exterior can use the
        # slot even if no full LOD does. See research/upvh.md, "Panel animations".
        for r in h.records:
            if r.type == 1 and r.role == 124 and r.raw[0x29] and wing_articulated(self.car.folder) is False:
                at = upvh_mod.HEADER_SIZE + r.index * upvh_mod.RECORD_SIZE + 0x28
                out[at : at + 2] = b"\xff\x00"
                report["fixed_spoiler"] = {"slot": r.slot, "model": r.model, "tracks": r.raw[0x29]}

    @staticmethod
    def _shared_lamp_body(record, data, pdl, centre):
        """A front lens cannot size a stock collision volume spanning both ends (#842)."""
        if record.role not in (50, 51) or record.collision < 0:
            return False
        # PDL bounding radius at model +8, in the body's frame (_scale_collision).
        # Only one of 288 stock headlight volumes reaches behind the origin.
        radius = struct.unpack_from("<f", data, pdl + 0x10 + record.collision + 8)[0]
        return centre[2] < radius

    def _move_body(self, r, out, h, hb, fb, scale, centred, entry):
        """Return whether the collision model should follow the resized body."""
        at = h.offsets["bodies"] + r.body * 0xB0
        m = struct.unpack_from("<12f", out, at)
        rows = (m[0:3], m[4:7], m[8:11])
        pos = struct.unpack_from("<3f", out, at + 0x30)
        centre = tuple(-_dot(rows[a], pos) for a in range(3))
        if self._shared_lamp_body(r, out, h.pdl_offset, centre):
            entry["kept_stock_body"] = True
            return False
        new_c = hb.to(fb, centre)
        if abs(centre[0]) < 0.02 and centred:
            new_c = (centre[0],) + new_c[1:]
        new_pos = tuple(-sum(rows[k][a] * new_c[k] for k in range(3)) for a in range(3))
        struct.pack_into("<3f", out, at + 0x30, *new_pos)
        inertia = struct.unpack_from("<3f", out, at + 0x40)
        new_i = (
            inertia[0] * (scale[1] ** 2 + scale[2] ** 2) / 2,
            inertia[1] * (scale[0] ** 2 + scale[2] ** 2) / 2,
            inertia[2] * (scale[0] ** 2 + scale[1] ** 2) / 2,
        )
        struct.pack_into("<3f", out, at + 0x40, *new_i)
        entry["centre"] = [round(c, 3) for c in new_c]
        return True

    @staticmethod
    def _resize_panel_collision(r, out: bytearray, h, scale) -> None:
        """Scale a panel's PDL primitives (donor fallback for compound/cylinder/
        shared-model panels), rebuild 00BD5200 bounds/radius in car space, and update
        body mass (`max(5, 20*V)`) and single-box cuboid inertia."""
        coll_at = h.pdl_offset + 0x10 + r.collision
        body_rot = None
        if r.body >= 0:
            bat = h.offsets["bodies"] + r.body * 0xB0
            body_rot = np.array(struct.unpack_from("<12f", out, bat), dtype=float).reshape(3, 4)[:, :3]
        _scale_collision(out, coll_at, scale, body_rot=body_rot)
        if r.body >= 0:
            mass = panel_body_mass(out, coll_at)
            if mass is not None:
                struct.pack_into("<f", out, bat + 0x4C, mass)
            else:
                mass = struct.unpack_from("<f", out, bat + 0x4C)[0]
            exact_i = panel_box_inertia(out, coll_at, mass)
            if exact_i is not None:
                struct.pack_into("<3f", out, bat + 0x40, *exact_i)

    def _patch_hinge(self, r, out, h, hb, fb, pair, centred, entry) -> None:
        at = h.offsets["hinges"] + r.hinge * 0x30
        old = struct.unpack_from("<3f", out, at)
        # The animation pivot is already in placed vehicle coordinates.
        group = self.independent.groups.get(pair) if self.independent else None
        door_hinges = getattr(getattr(self.car, "scene", None), "door_hinges", None) or {}
        fh4_hinge = door_hinges.get(r.role) if door_hinges and pair in getattr(self, "swinging", ()) else None
        if group is not None:
            new = group.pivot
        elif fh4_hinge is not None:
            new = self.place.point(fh4_hinge.pivot)
            ax = (-fh4_hinge.axis[0], fh4_hinge.axis[1], -fh4_hinge.axis[2])
            struct.pack_into("<3f", out, at + 0x10, *ax)
            entry["hinge_source"] = "fh4"
            entry["hinge_axis"] = [round(c, 4) for c in ax]
        elif hb is not None:
            new = hb.to(fb, old)
            if abs(old[0]) < 0.02 and centred:
                new = (old[0],) + new[1:]  # keep centred hinges centred
            if math.dist(old, new) > MAX_HINGE_MOVE:
                entry["hinge_kept"] = round(math.dist(old, new), 3)  # implausible: keep the host's
                new = old
        else:
            return
        struct.pack_into("<3f", out, at, *new)
        entry["hinge"] = [round(c, 3) for c in new]
        entry["hinge_moved"] = round(math.dist(old, new), 3)

    @staticmethod
    def _try_direct_panel_box(r, panel, pts, out: bytearray, h, entry: dict) -> bool:
        """Build a single-box panel's rigid body and PDL collision box directly from
        its intact Forza vertices (host-free, no donor scaling or COLLISION_SCALE).
        Returns True when written, False to fall back to donor scaling."""
        if len(panel.records) != 1 or r.body < 0 or r.collision < 0:
            return False
        if upvh_mod.read_alt_collision(r.raw) >= 0:
            return False
        coll_at = h.pdl_offset + 0x10 + r.collision
        if out[coll_at + 12] != 1 or struct.unpack_from("<I", out, coll_at + 0x10 + 0x44)[0] != PDL_CAR_BOX_FLAGS:
            return False
        box = panel_box_from_points(pts, tilted=r.role in TILTED_PANEL_ROLES)
        if box is None:
            return False
        bat = h.offsets["bodies"] + r.body * 0xB0
        written = write_single_box_panel(out, bat, coll_at, box)
        if written is None:
            return False
        mass, _ = written
        _, centre_car, half_ext = box
        entry["centre"] = [round(float(c), 3) for c in centre_car]
        entry["extents"] = [round(float(e), 3) for e in half_ext]
        entry["mass"] = round(mass, 3)
        entry["collision_source"] = "forza_box"
        return True

    def _patch_panel_record(self, r, panel, pair, pts, hb, fb, out: bytearray, h) -> dict:
        entry = {"role": role_name(r.role)}
        # Centred hinges and bodies stay centred while the Forza panel
        # spans the centre line too; a host twin exhaust taken by the
        # RX-7's one-sided pipe gets its body moved onto the pipe.
        centred = fb.lo[0] < 0 < fb.hi[0]
        if r.hinge >= 0:
            self._patch_hinge(r, out, h, hb, fb, pair, centred, entry)
        if self._try_direct_panel_box(r, panel, pts, out, h, entry):
            return entry
        if hb is None:
            return entry
        scale = tuple(min(COLLISION_SCALE[1], max(COLLISION_SCALE[0], c)) for c in hb.scale_to(fb))
        resize = r.body < 0 or self._move_body(r, out, h, hb, fb, scale, centred, entry)
        if resize and r.collision >= 0:
            self._resize_panel_collision(r, out, h, scale)
            entry["collision_scale"] = [round(s, 3) for s in scale]
        return entry

    def patch_upvh(self, data: bytes) -> tuple[bytes, dict]:
        """Build host-free single-box panel bodies/PDLs directly from Forza panel
        vertices (with donor-box scaling fallback for compounds/cylinders/shared
        models), and map panel hinge pivots. With opts.hull, build the host-free
        root collision hull directly from Forza geometry (with donor-box fallback
        only on non-standard trailer/ramp/cylinder donor roots)."""
        h = upvh_mod.parse(data)
        out = bytearray(data)
        report = {}
        for pair, pts in sorted(self.boxes.items()):
            panel = self.panels.get(pair)
            hb, fb = self._host_box(pair), robust_box(pts)
            if panel is None or fb is None:
                continue
            for r in panel.records:
                if r.role in NOT_MOVED or r.type != 1:
                    continue
                if r.role == 38 and not self.opts.hull:
                    continue  # the chassis body/box is the car's; only with the hull option
                report[f"record {r.index}"] = self._patch_panel_record(r, panel, pair, pts, hb, fb, out, h)
        out, mirrors = self._remount_mirrors(bytes(out))
        planned_mirrors = self.__dict__.get("_mirror_plan_report")
        if planned_mirrors:
            mirrors = {**planned_mirrors, **mirrors}
        report["mirrors"] = mirrors
        out = bytearray(out)
        if self.opts.hull:
            out = self._patch_root_hull(out, report)
        data = bytes(out)
        data = self.independent.finish(data) if self.independent else data
        out = bytearray(data)
        self._unbind_fixed_spoiler(upvh_mod.parse(data), out, report)
        data = bytes(out)
        data = self._patch_markers(data, report)
        self.report["upvh"] = report
        return data, report

    def _patch_root_hull(self, out: bytearray, report: dict) -> bytearray:
        """Build a host-free compound root collision hull directly from Forza geometry
        on all standard ``0x900`` car box roots, falling back to donor-box mapping only
        for special non-box / ramp / trailer-guard / linked-primitive roots."""
        raw = bytes(out)
        h = upvh_mod.parse(raw)
        if not h.records or h.records[0].collision < 0:
            return out
        car = getattr(self, "car", None)
        place = getattr(self, "place", None)
        if car is not None and place is not None and can_replace_root_hull(h, raw):
            y_g = y_ground_from_upvh(raw)
            if y_g is not None:
                spec = build_root_hull(
                    car,
                    place,
                    y_ground=y_g,
                    exclude_sections=getattr(self, "_exclude_box_sections", frozenset()),
                )
                if spec is not None:
                    pdl = pack_root_hull_pdl(spec)
                    report["hull"] = {
                        "source": "forza_silhouette",
                        "boxes": len(spec.boxes),
                        "clearance": round(spec.clearance, 4),
                        "y_floor": round(spec.y_floor, 4),
                        "y_belt": round(spec.y_belt, 4),
                        "y_roof": round(spec.y_roof, 4),
                        "forza": [
                            [round(c, 3) for c in spec.body_box.lo],
                            [round(c, 3) for c in spec.body_box.hi],
                        ],
                    }
                    return bytearray(replace_root_hull_in_upvh(raw, pdl))
        host_box, forza_box = trimmed_box(self.full_field.points), self.forza_hull_box
        at = h.pdl_offset + 0x10 + h.records[0].collision
        floor = _collision_bottom(out, at)
        _map_collision(out, at, host_box, forza_box)
        raised = _floor_collision(out, at, floor)
        report["hull"] = {
            "source": "donor_map",
            **{
                k: [[round(c, 3) for c in b.lo], [round(c, 3) for c in b.hi]]
                for k, b in (("host", host_box), ("forza", forza_box))
            },
        }
        if raised:
            report["hull"]["bottom_raised"] = round(raised, 3)
        return out

    def _patch_markers(self, data: bytes, report: dict) -> bytes:
        car = getattr(self, "car", None)
        place = getattr(self, "place", None)
        if car is None or place is None:
            return data
        bumper_boxes = None
        for pair, pts in sorted(self.boxes.items()):
            panel = self.panels.get(pair)
            if panel is not None and panel.role == FRONT_BUMPER_ROLE:
                hb, fb = self._host_box(pair), robust_box(pts)
                if hb is not None and fb is not None:
                    bumper_boxes = (hb, fb)
                    break
        data, markers = patch_markers(
            data,
            car,
            place,
            bumper_boxes=bumper_boxes,
            lamps=getattr(self, "_lamps", None),
            engine=getattr(self, "engine", None),
        )
        if markers:
            report["markers"] = markers
        return data

    # A side mirror's record hangs under the record of what the mirror is mounted on,
    # and moves with it: vanilla mirrors sit on the door skin and hang under the door
    # record (253 of 277), the rest under the front structure, the chassis or the
    # bonnet (276, 197, 232...). Forza mirrors are often mounted on the A-pillar or the
    # sail ahead of the window, which the converted car draws through the chassis
    # (or on a door held shut, DamagePlan.bound). Under the host's door record they
    # swung out with the door whenever a crash knocked it ajar, and floated beside the
    # body (Devon GTX, Lancer Evo X). Such a mirror goes under the record
    # that moves its mount as drawn.

    def _restore_lid_boxes(self, assign: _AssignMap, lod: int) -> None:
        """Keep the pre-accessory panel shapes even when the full entry starts at a coarser LOD."""
        affected = {pair for votes in assign.box_votes.values() for pair in votes}
        for sid in assign.box_votes:
            affected.update(assign.sub_pairs(sid))
        original = self._finest_panel_points(lod=lod, pairs=affected)
        for pair in affected:
            if pair in original:
                self.boxes[pair] = original[pair].tolist()
            else:
                self.boxes.pop(pair, None)

    def _finest_panel_points(self, *, lod=None, pairs=None) -> dict[tuple, np.ndarray]:
        """Placed, quantised panel points without DSF buffers. Mirror planning
        uses the finest body LOD. Box restoration uses the full entry's LOD."""
        from dsfforza.convert import forza_materials as fm
        from dsfforza.formats.carbin import pool_arrays

        lods = [sub.lod for s in self.car.body for sub in s.subsections if sub.lod > 0]
        if not lods:
            return {}
        finest = min(lods) if lod is None else lod
        assign = self.assignment(self.car.body, finest)
        dy, dz = self.place.dy, self.place.dz
        chunks: dict[tuple, list[np.ndarray]] = defaultdict(list)
        pool_pos: dict[int, np.ndarray] = {}
        for section in self.car.body:
            for sub in section.subsections:
                if sub.lod != finest or fm.classify(sub.material)[0] == fm.SKIP:
                    continue
                t_arr = sub.tri_array()
                if not len(t_arr):
                    continue
                pool = section.vertices_for(sub)
                pid = id(pool)
                placed = pool_pos.get(pid)
                if placed is None:
                    p = pool_arrays(pool)[0]
                    raw = np.column_stack((-p[:, 0], p[:, 1] + dy, -p[:, 2] + dz))
                    placed = np.clip(np.rint(raw * POSITION_UNITS), -32768.0, 32767.0) / POSITION_UNITS
                    pool_pos[pid] = placed
                sid = id(sub)
                if isinstance(assign, _AssignMap):
                    by_p = assign.box_votes.get(sid) or assign.sub_pairs_ks(sid, len(t_arr))
                else:
                    by_p = defaultdict(list)
                    for k in range(len(t_arr)):
                        pr = assign.get((sid, k))
                        if pr is not None:
                            by_p[pr].append(k)
                n_t = len(t_arr)
                for pr, ks in by_p.items():
                    owner = self._box_owner(pr)
                    if owner is not None and (pairs is None or owner in pairs):
                        if isinstance(ks, np.ndarray) and len(ks) == n_t and int(ks[0]) == 0 and int(ks[-1]) == n_t - 1:
                            chunks[owner].append(placed[np.unique(t_arr)])
                        else:
                            chunks[owner].append(placed[np.unique(t_arr[ks])])
        return {pr: (arrs[0] if len(arrs) == 1 else np.concatenate(arrs, axis=0)) for pr, arrs in chunks.items()}

    def _remap_independent(self, moved: np.ndarray, new_upvh: bytes) -> None:
        """Keep independent panel bindings aligned after mirror renumbering."""
        ind = self.independent
        if ind is None:
            return

        def mp(pair: tuple[int, int]) -> tuple[int, int]:
            return (int(moved[0, pair[0]]), int(moved[1, pair[1]]))

        ind.hierarchy = new_upvh
        ind.owners = {mp(pair): mp(owner) for pair, owner in ind.owners.items()}
        ind.reserved_owners = frozenset(mp(owner) for owner in ind.reserved_owners)
        ind.sections = {name: mp(pair) for name, pair in ind.sections.items()}
        ind.groups = {mp(pair): group for pair, group in ind.groups.items()}
        unique_owners = sorted(set(ind.owners.values()))
        self.report["independent_panels"] = {
            "owner": unique_owners[0] if len(unique_owners) == 1 else unique_owners,
            "groups": [
                {
                    "sections": group.sections,
                    "pair": pair,
                    "owner": ind.owners[pair],
                    "owner_role": group.owner_role,
                    "part": self.panels[pair].part,
                    "hinge": self.panels[pair].record.hinge,
                }
                for pair, group in ind.groups.items()
            ],
        }

    def _plan_renumber_moves(self, data: bytes, pending: dict) -> list[tuple[int, int, tuple, tuple, int, int]]:
        """Resolve `(mirror_rec_idx, target_rec_idx, pair, mount, from_role, to_role)` for
        each mirror still blocked after the order-preserving remount pass."""
        h = upvh_mod.parse(data)
        par = _parents(h)
        chassis = next((r for r in h.records if r.type == 1 and r.role == 38), None)
        moves: list[tuple[int, int, tuple, tuple, int, int]] = []
        for pair, mount in pending.items():
            slot = self.bound(mount)[0]
            mirror = next((r for r in h.records if r.type == 1 and (r.slot, r.model) == pair), None)
            if mirror is None or par[mirror.index] is None:
                continue
            parent = h.records[par[mirror.index]]
            parent_slot = parent.slot if parent.slot >= 0 else self.chassis[0]
            if parent_slot == slot:
                continue
            target = next((r for r in h.records if r.type == 1 and (r.slot, r.model) == mount), None)
            if target is None or target.slot != slot:
                target = chassis if slot == self.chassis[0] else None
            if target is None and chassis is not None and parent_slot != self.chassis[0]:
                target = chassis
            if target is None or target.index == parent.index:
                continue
            moves.append((mirror.index, target.index, pair, mount, parent.role, target.role))
        moves.sort(key=lambda item: item[0])
        return moves

    def _commit_renumbered_mirrors(
        self,
        old_upvh: bytes,
        new_upvh: bytes,
        moved: np.ndarray,
        pass1_moves: dict[tuple, tuple[tuple, dict]],
        moves: list[tuple[int, int, tuple, tuple, int, int]],
    ) -> None:
        stream, full, exterior, interior = self._entries
        nonr = child(full, "NONR")
        modl_data = payload(stream, child(nonr, "MODL"))
        new_panels = host_panels(new_upvh, modl_data)
        self.upvh = child(nonr, "UPVH").payload = new_upvh
        self.panels = new_panels
        if self._host_free_mesh:
            self.full_field = self.ext_field = _remap_host_free_field(self.full_field, moved)
            self.int_uv1 = None
        else:
            fields = panel_binding.rebind_fields(stream, (full, exterior, interior), moved)
            self.full_field, self.ext_field, self.int_uv1 = fields
        self.chassis = (0, 0) if (0, 0) in self.panels else min(self.panels)
        self._host_cache = None
        self._assign.clear()
        self._members.clear()
        self.swinging.clear()
        self._motion, self._grids, self._disp_cache, self._uv1_cache = {}, {}, {}, {}
        self.__dict__.pop("_mixed_mounts", None)
        self.__dict__.pop("_int_field", None)
        ind_report = self.report.get("independent_panels")
        self.report.clear()
        self.report["panels"] = {}
        if ind_report is not None:
            self.report["independent_panels"] = ind_report
        self._remap_independent(moved, new_upvh)

        def remap_pair(p: tuple[int, int]) -> tuple[int, int]:
            return (int(moved[0, p[0]]), int(moved[1, p[1]]))

        n_renumbered = sum(
            1
            for r in upvh_mod.parse(old_upvh).records
            if r.type == 1
            and ((r.slot >= 0 and moved[0, r.slot] != r.slot) or (r.model >= 0 and moved[1, r.model] != r.model))
        )
        plan_rep: dict[str, dict] = {}
        for old_pair, (old_mount, entry) in pass1_moves.items():
            plan_rep[self.label(remap_pair(old_pair))] = {**entry, "mount": self.label(remap_pair(old_mount))}
        for _, _, old_pair, old_mount, from_role, to_role in moves:
            new_pair = remap_pair(old_pair)
            new_mount = remap_pair(old_mount)
            plan_rep[self.label(new_pair)] = {
                "mount": self.label(new_mount),
                "from": role_name(from_role),
                "to": role_name(to_role),
                "renumbered": {
                    "from": list(old_pair),
                    "to": list(new_pair),
                    "records": n_renumbered,
                },
            }
        self._mirror_plan_report = plan_rep

    def plan_mirrors(self) -> np.ndarray | None:
        """Remount any mirror blocked by record-slot order before lights and geometry are
        built, renumbering UPVH part records and rebinding donor fields so every vertex
        buffer, caliper and generated light uses the final (slot, model) pairs (#269).

        When every mirror moves without renumbering (or needs no move), returns None and
        leaves the hierarchy untouched for patch_upvh._remount_mirrors."""
        if not any(p.role in MIRRORS for p in self.panels.values()):
            return None
        boxes = self._finest_panel_points()
        pending = {
            pair: mount
            for pair, panel in sorted(self.panels.items())
            if panel.role in MIRRORS and pair in boxes and (mount := self._mirror_mount(pair, boxes=boxes)) is not None
        }
        if not pending:
            return None
        trial = self.upvh
        drawn = set(boxes)
        pass1_moves: dict[tuple, tuple[tuple, dict]] = {}
        while pending:
            moved_any = False
            for pair, mount in list(pending.items()):
                out, entry = self._remount(trial, pair, mount, drawn=drawn)
                if out is not None:
                    trial, moved_any = out, True
                    del pending[pair]
                    if entry:
                        pass1_moves[pair] = (mount, entry)
            if not moved_any:
                break
        if not pending:
            return None
        moves = self._plan_renumber_moves(trial, pending)
        if not moves:
            return None
        res = move_subtrees_renumber(trial, [(m_idx, t_idx) for m_idx, t_idx, *_ in moves])
        if res is None:
            return None
        new_upvh, moved = res
        self._commit_renumbered_mirrors(trial, new_upvh, moved, pass1_moves, moves)
        return moved

    def _mirror_mount(self, pair, *, boxes=None) -> tuple | None:
        """The panel a mirror panel is mounted on: the one with the most mirror points
        within MOUNT_TOUCH of its own (finest full-entry LOD), else the nearest within
        MOUNT_REACH; None if no panel is that close."""
        src = self.boxes if boxes is None else boxes
        pts = np.asarray(src.get(pair, ()), dtype=float).reshape(-1, 3)
        if not len(pts):
            return None
        lo, hi = pts.min(0) - MOUNT_REACH, pts.max(0) + MOUNT_REACH
        best = None
        for other, opts in src.items():
            panel = self.panels.get(other)
            if other == pair or panel is None or panel.role in MIRRORS:
                continue
            q = np.asarray(opts, dtype=float).reshape(-1, 3)
            q = q[((q >= lo) & (q <= hi)).all(1)]
            if not len(q):
                continue
            d = np.full(len(pts), np.inf)
            for k in range(0, len(q), 2048):
                d = np.minimum(d, np.sqrt(((pts[:, None, :] - q[None, k : k + 2048, :]) ** 2).sum(-1)).min(1))
            if d.min() > MOUNT_REACH:
                continue
            score = (int((d <= MOUNT_TOUCH).sum()), -float(d.min()))
            if best is None or score > best[0]:
                best = (score, other)
        return best[1] if best else None

    def _remount_mirrors(self, data: bytes) -> tuple[bytes, dict]:
        """Put each mirror record under the record whose transform slot draws its
        mount (DamagePlan.bound), where its host parent is another (move_subtree).
        When that record can't take it in slot order, under the chassis' instead: a
        mirror on a bonnet the door record held (ARX-01b), or on a door the bonnet
        record held (DBR9), stays on the body rather than leaving with a panel it
        isn't on."""
        report = {}
        pending = {}
        for pair, panel in sorted(self.panels.items()):
            if panel.role in MIRRORS and pair in self.boxes:
                mount = self._mirror_mount(pair)
                if mount is not None:
                    pending[pair] = mount
        # Both mirrors under one record (the DBR9's bonnet): the one with the higher slot
        # has to leave first, so the rest are tried again until none moves.
        while pending:
            moved = False
            for pair, mount in list(pending.items()):
                out, entry = self._remount(data, pair, mount)
                if out is not None:
                    data, moved = out, True
                    del pending[pair]
                    if entry:
                        report[self.label(pair)] = entry
            if not moved:
                break
        for pair, mount in pending.items():
            report[self.label(pair)] = {"mount": self.label(mount), "kept": "host parent"}
        return data, report

    def _remount(self, data: bytes, pair, mount, *, drawn=None) -> tuple[bytes | None, dict | None]:
        """One mirror of _remount_mirrors: (the hierarchy, what moved), the hierarchy
        unchanged and None if its parent already moves its mount, (None, None) if it
        can't move in slot order (yet)."""
        slot = self.bound(mount)[0]
        h = upvh_mod.parse(data)
        par = _parents(h)
        mirror = next((r for r in h.records if r.type == 1 and (r.slot, r.model) == pair), None)
        if mirror is None or par[mirror.index] is None:
            return data, None
        parent = h.records[par[mirror.index]]
        # A record without a slot of its own (the front structure) moves with the chassis.
        parent_slot = parent.slot if parent.slot >= 0 else self.chassis[0]
        if parent_slot == slot:
            return data, None
        chassis = next((r for r in h.records if r.type == 1 and r.role == 38), None)
        target = next((r for r in h.records if r.type == 1 and (r.slot, r.model) == mount), None)
        if target is None or target.slot != slot:
            target = chassis if slot == self.chassis[0] else None
        targets = [target] if target is not None else []
        if chassis is not None and target is not chassis and parent_slot != self.chassis[0]:
            targets.append(chassis)
        blockers = self._blockers(h, par, mirror, drawn=drawn)
        for to in targets:
            for k in range(len(blockers) + 1 if to is chassis else 1):
                out = _move_in_turn(data, blockers[:k][::-1] + [mirror], to)
                if out is not None:
                    entry = {"mount": self.label(mount), "from": role_name(parent.role), "to": role_name(to.role)}
                    if k:
                        entry["with"] = [self.label((max(r.slot, 0), r.model)) for r in blockers[:k]]
                    return out, entry
        return None, None

    # On 22 hosts the door record holds a door-glass record after the mirror (the DB9's
    # host 133: door slot 8 / index 10, mirror 9 / 11, glass index 12), so the mirror
    # alone has no place outside the door that keeps both orders. The
    # converted car draws nothing through those glass records (the side windows are on
    # their door's or the chassis' panel, section_rule), so they go under the chassis
    # first, last one first, then the mirror between the door and them. Markers (the
    # door's role 65/67) stay where they are.

    def _blockers(self, h, par, mirror, *, drawn=None) -> list:
        """The part records after a mirror among its siblings that may leave with it, in
        record order: up to the first that is a mirror, holds a record other than parts
        and markers, or has a part drawn through its own transform slot. They only go
        under the chassis."""
        if drawn is None:
            drawn = set(self.boxes) | self.drawn
        out = []
        c = mirror.index + mirror.subtree
        stop = par[mirror.index] + h.records[par[mirror.index]].subtree
        while c < stop:
            sub = h.records[c : c + h.records[c].subtree]
            c += sub[0].subtree
            if sub[0].type != 1 and not any(r.type == 1 for r in sub):
                continue  # markers, lights, seats: no numbers in the way
            if any(r.type not in (1, 3) or r.role in MIRRORS for r in sub) or any(
                r.type == 1
                and r.slot >= 0
                and (r.slot, r.model) in drawn
                and self.bound((r.slot, r.model))[0] == r.slot
                for r in sub
            ):
                break
            out.append(sub[0])
        return out
