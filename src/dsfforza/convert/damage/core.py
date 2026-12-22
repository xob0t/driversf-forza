"""Shared pieces of the damage model: UPVH roles, vector helpers, Box and Grid (nearest-point
lookup), normals and load_mesh."""

from __future__ import annotations

import math
import struct
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from dsfforza.convert._geom import (
    vec_cross as _cross,
)
from dsfforza.convert._geom import (
    vec_dot as _dot,
)
from dsfforza.convert._geom import (
    vec_sub as _sub,  # noqa: F401 - re-exported to sibling damage modules
)
from dsfforza.convert._geom import (
    vec_unit as _norm,  # noqa: F401 - re-exported to sibling damage modules
)
from dsfforza.formats import vehicle_mesh as vm
from dsfforza.formats.vehicle_mesh import child, payload

# --- UPVH roles (record +0x0A) of part records, from a fleet survey of the 150
# vanilla vehicles (MODL part box centres; research/damage.md). "+x" is the car's
# left (DSF: +z forward, +y up, right-handed); vanilla names don't say which.
ROLES = {
    38: "chassis",
    37: "front structure",
    8: "glass",
    1: "steering wheel",
    185: "gauges",
    32: "door front -x",
    31: "door front +x",
    55: "door rear -x",
    54: "door rear +x",
    4: "bonnet",
    5: "boot",
    124: "hatch/spoiler",
    35: "front bumper",
    36: "rear bumper",
    34: "wing front -x",
    33: "wing front +x",
    51: "headlight -x",
    50: "headlight +x",
    41: "mirror -x",
    40: "mirror +x",
    188: "front suspension",
    190: "rear suspension",
    156: "front hub -x",
    155: "front hub +x",
    136: "exhaust -x",
    15: "exhaust +x",
    53: "side door -x",
    52: "side door +x",
    0: "misc",
}
# Side doors 52/53 hinge like the front doors (vertical axis, limit 0): the Vista
# Cruiser's rear doors (231, which has no 54/55), the vans' side doors (198, 200) and
# the airport fire truck's lockers (186).
DOORS = (31, 32, 54, 55, 52, 53)
# Roles that come in +x/-x pairs.
SIDE_PARTNER = {
    a: b
    for x, y in ((31, 32), (54, 55), (33, 34), (50, 51), (40, 41), (15, 136), (52, 53), (155, 156))
    for a, b in ((x, y), (y, x))
}
BODY = (38, 37, 33, 34) + DOORS
# Records whose hinges/bodies other code owns or that have no Forza geometry.
NOT_MOVED = {1, 185, 188, 190, 155, 156}

# Vertex layout of the converter's damage-capable strides: offsets of s9, s5, s12.
LAYOUT = {32: (16, 20, 24), 28: (12, 16, 20)}
K_NEAREST = 6
COLLISION_SCALE = (0.67, 1.5)  # clamp for a panel's collision box scale
# The root hull is mapped between boxes that leave out this share of the vertices at each
# end per axis: 8 stray vertices 0.4 m above the Spark's roof made its hull that tall.
HULL_TRIM = 0.002
FACING_WEIGHT = 0.15  # normalised-distance penalty per unit of normal mismatch (UV1 lookup)
MAX_HINGE_MOVE = 0.35  # m; a panel hinge mapped further than this keeps the host's
PANEL_FACING = 0.15  # normalised-distance penalty per unit of normal mismatch (panel vote)
NEAREST_RINGS = 2  # Grid.nearest_many: the rings looked in first
NEAREST_FEW = 32  # Grid.nearest_many: fewer query points than this go to Grid.nearest one by one
NEAREST_CUBE = 4  # Grid.nearest_many: every point instead of a cube of more than this many cells per occupied one
NEAREST_CHUNK = 400_000  # Grid.nearest_many: candidates measured at once
NEAREST_SLACK = 1e-9  # Grid.nearest_many: numpy distances this near a decision go to Grid.nearest
PAINT_REACH = 0.12  # normalised score within which a host paint triangle decides a paint triangle's panel
PAINT_MATERIALS = {bytes.fromhex("001283358afd1027"), bytes.fromhex("10122b9653b14e2a")}  # GLOBAL_Chassis(_LOD1)
ISLAND_AREA = 0.08  # m2; smaller connected patches of one panel inside another are merged into it
ISLAND_TRIANGLES = 3  # patches of this many triangles or fewer too (below ISLAND_AREA_MAX)
ISLAND_AREA_MAX = 0.3  # m2
SEAM_NEAR = 0.003  # m; positions of two rigid panels this close form a seam too (not only identical ones)
SEAM_BORDER = 0.015  # m; host vertices of two rigid panels this close are a host panel border
SEAM_STILL = 0.03  # m; host borders of a role pair whose median crush is below this are pinned
SEAM_REACH = 0.2  # m; crush fades in over this distance from a pinned seam
MIRRORS = (40, 41)
MOUNT_TOUCH = 0.02  # m; mirror points this close to a panel's count towards it as the mirror's mount
MOUNT_REACH = 0.06  # m; no panel touched: the nearest one within this is the mount
# Vertex positions are int16 in 1/4096 m (forza2dsf.POSITION_SCALE); the w
# component (baked sky term) uses the same scale, 4096 = 1.
POSITION_UNITS = 4096


def role_name(role: int) -> str:
    return ROLES.get(role, f"role {role}")


@dataclass
class Box:
    lo: tuple
    hi: tuple

    @staticmethod
    def of(points) -> Box | None:
        points = list(points)
        if not points:
            return None
        return Box(
            tuple(min(p[a] for p in points) for a in range(3)), tuple(max(p[a] for p in points) for a in range(3))
        )

    @property
    def centre(self):
        lo, hi = self.lo, self.hi
        return ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2)

    @property
    def size(self):
        lo, hi = self.lo, self.hi
        return (hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])

    def to(self, other: Box, p):
        """Map a point by its relative position in this box to `other`; a flat
        axis maps by the centre offset."""
        out = []
        for a in range(3):
            s = self.hi[a] - self.lo[a]
            if s < 1e-3:
                out.append(p[a] - self.centre[a] + other.centre[a])
            else:
                out.append(other.lo[a] + (p[a] - self.lo[a]) / s * (other.hi[a] - other.lo[a]))
        return tuple(out)

    def scale_to(self, other: Box):
        return tuple((other.size[a] / self.size[a]) if self.size[a] > 1e-3 else 1.0 for a in range(3))


# Cell offsets at Chebyshev distance 0, 1, 2 (the shells of the first rings _vote visits).
_SHELLS = [
    [
        (dx, dy, dz)
        for dx in range(-r, r + 1)
        for dy in range(-r, r + 1)
        for dz in range(-r, r + 1)
        if max(abs(dx), abs(dy), abs(dz)) == r
    ]
    for r in range(3)
]


class Grid:
    """k-nearest neighbours over 3D points (a uniform hash grid)."""

    def __init__(self, points, values, cell: float = 0.08):
        self.cell = cell
        self.cells: dict[tuple, list[int]] = defaultdict(list)
        self.points, self.values = points, values
        self._keys = None  # occupied cells as an array (nearest)
        self._arrays = None  # the grid as arrays (nearest_many)
        self._accel_handle = None
        fl = math.floor
        cells = self.cells
        for n, p in enumerate(points):
            cells[(fl(p[0] / cell), fl(p[1] / cell), fl(p[2] / cell))].append(n)

    def __getstate__(self):
        state = self.__dict__.copy()
        state["_accel_handle"] = None
        return state

    def _key(self, p):
        return (int(math.floor(p[0] / self.cell)), int(math.floor(p[1] / self.cell)), int(math.floor(p[2] / self.cell)))

    def nearest(self, p, k: int = K_NEAREST) -> list[tuple[float, int]]:
        """The k nearest points as sorted (distance, index) pairs: the points of the
        cells in rings 0..r around p's cell (Chebyshev distance in cells), for the
        first ring r at which the k-th nearest of them is within r * cell (then
        nothing outside is nearer), or all points. Rings 0 and 1 are looked up cell
        by cell; farther out only the occupied cells are visited (the rings in
        between add nothing, so the stop test is solved for them)."""
        if not self.points:
            return []
        total, want, cell = len(self.points), min(k, len(self.points)), self.cell
        key = self._key(p)
        found: list[tuple[float, int]] = []

        def stops(lo: int, hi: float) -> bool:
            """Does the ring loop stop at a ring t in lo..hi with the points found so far?"""
            if len(found) < want:
                return False
            kth = sorted(found)[want - 1][0]
            t = max(lo, math.ceil(kth / cell))
            while t > lo and kth <= (t - 1) * cell:
                t -= 1
            while not kth <= t * cell:
                t += 1
            return t <= hi

        for r in (0, 1):
            for dx, dy, dz in _SHELLS[r]:
                for n in self.cells.get((key[0] + dx, key[1] + dy, key[2] + dz), ()):
                    found.append((math.dist(p, self.points[n]), n))
            if stops(r, r) or len(found) == total:
                found.sort()
                return found[:k]
        if self._keys is None:
            self._members = list(self.cells.values())
            self._keys = np.array(list(self.cells), dtype=np.int64).reshape(-1, 3)
        ring = np.abs(self._keys - np.array(key, dtype=np.int64)).max(axis=1)
        far = np.flatnonzero(ring >= 2)
        far = far[ring[far].argsort()]
        rings, order = ring[far].tolist(), far.tolist()
        i, m, done = 0, len(order), 1  # rings 0..done are counted
        while i < m:
            r = rings[i]
            if stops(done + 1, r - 1):  # the empty rings before this one
                break
            while i < m and rings[i] == r:
                found.extend((math.dist(p, self.points[n]), n) for n in self._members[order[i]])
                i += 1
            done = r
            if len(found) == total or stops(r, rings[i] - 1 if i < m else math.inf):
                break
        found.sort()
        return found[:k]

    def _ensure_arrays(self):
        if self._arrays is None:
            members = list(self.cells.values())
            ccount = np.array([len(m) for m in members], dtype=np.intp)
            ckeys = np.array(list(self.cells), dtype=np.int64).reshape(-1, 3)
            corder = np.array([n for m in members for n in m], dtype=np.intp)
            pkeys = np.empty((len(self.points), 3), dtype=np.int64)
            pkeys[corder] = np.repeat(ckeys, ccount, axis=0)
            pts = np.array(self.points, dtype=np.float64).reshape(-1, 3)
            lo, hi = ckeys.min(axis=0), ckeys.max(axis=0)
            size = hi - lo + 1
            code = ((ckeys[:, 0] - lo[0]) * size[1] + (ckeys[:, 1] - lo[1])) * size[2] + (ckeys[:, 2] - lo[2])
            sort = np.argsort(code)
            cstart = np.cumsum(ccount) - ccount
            accel_meta = (
                lo,
                size,
                np.ascontiguousarray(ckeys[sort], dtype=np.int64),
                np.ascontiguousarray(code[sort], dtype=np.int64),
                np.ascontiguousarray(cstart[sort], dtype=np.int64),
                np.ascontiguousarray(ccount[sort], dtype=np.int64),
                np.ascontiguousarray(corder, dtype=np.int64),
            )
            self._arrays = (
                tuple(np.ascontiguousarray(pts[:, a]) for a in range(3)),
                tuple(np.ascontiguousarray(pkeys[:, a]) for a in range(3)),
                (ckeys, lo, hi, size, code[sort], sort),
                (cstart, ccount, corder),
                pts,
                (pts * pts).sum(axis=1),
                accel_meta,
            )
        return self._arrays

    def _nearest_direct(self, ps, q: np.ndarray, k: int):
        """Exact k-nearest via direct Euclidean distances for small point sets (total <= 2048)."""
        (px, py, pz), _, _, _, pts, p2, _ = self._ensure_arrays()
        n_ps, total = len(q), len(pts)
        want = min(k, total)
        out_d = np.empty((n_ps, want), dtype=np.float64)
        out_i = np.empty((n_ps, want), dtype=np.intp)
        slack = NEAREST_SLACK
        p2_max = float(p2.max()) if total else 0.0
        # Fast exact squared distance via BLAS gemm for pre-selection, then exact dx^2+dy^2+dz^2 on top candidates.
        # Keep chunk small enough for L2/L3 cache.
        chunk = max(1, 200_000 // max(1, total))
        # Select a few extra candidates when total > want so gemm rounding can't miss the k-th point.
        extra = min(total, want + 8)
        slow = []
        for s0 in range(0, n_ps, chunk):
            s1 = min(n_ps, s0 + chunk)
            qc = q[s0:s1]
            m = s1 - s0
            q2 = (qc * qc).sum(axis=1)
            d2_approx = q2[:, None] + p2[None, :] - 2.0 * (qc @ pts.T)
            if total > extra:
                cand = np.argpartition(d2_approx, extra - 1, axis=1)[:, :extra]
                cand.sort(axis=1)
            else:
                cand = np.broadcast_to(np.arange(total, dtype=np.intp), (m, total))
            dx = qc[:, 0:1] - px[cand]
            dy = qc[:, 1:2] - py[cand]
            dz = qc[:, 2:3] - pz[cand]
            d = np.sqrt(dx * dx + dy * dy + dz * dz)
            order = np.argsort(d, axis=1, kind="stable")
            rows = np.arange(m)[:, None]
            d_s = d[rows, order]
            c_s = cand[rows, order]
            # Fallback to nearest on non-finite, exact cell-boundary distances, argpartition
            # truncation ties (e.g. >extra duplicates at kth_d), or k-th cross-position ties.
            kth_d = d_s[:, want - 1]
            cell = self.cell
            bad = ~np.isfinite(d_s[:, :want]).all(axis=1) | (
                (kth_d > 0.0) & (np.abs(kth_d - np.rint(kth_d / cell) * cell) <= slack)
            )
            if total > extra:
                d2_tol = 1e-9 * (1.0 + q2 + p2_max)
                bad |= ~np.isfinite(d_s[:, -1]) | ((d_s[:, -1] * d_s[:, -1] - kth_d * kth_d) <= d2_tol)
            if c_s.shape[1] > want:
                near_tie = (d_s[:, want] - kth_d) <= 2.0 * slack
                if near_tie.any():
                    ti = np.flatnonzero(near_tie)
                    ref = c_s[ti, want - 1]
                    close = np.abs(d_s[ti] - kth_d[ti, None]) <= 2.0 * slack
                    diff_pos = (
                        (px[c_s[ti]] != px[ref][:, None])
                        | (py[c_s[ti]] != py[ref][:, None])
                        | (pz[c_s[ti]] != pz[ref][:, None])
                    )
                    bad[ti] |= (close & diff_pos).any(axis=1)
            out_d[s0:s1] = d_s[:, :want]
            out_i[s0:s1] = c_s[:, :want]
            if bad.any():
                slow.extend((s0 + np.flatnonzero(bad)).tolist())
        for i in slow:
            h = self.nearest(ps[i], k)
            for col_j, (dv, nv) in enumerate(h):
                out_d[i, col_j] = dv
                out_i[i, col_j] = nv
        self._resort_inner_ties(ps, out_d, out_i, None)
        return out_d.reshape(-1), out_i.reshape(-1), np.full(n_ps, want, dtype=np.intp)

    def _resort_inner_ties(self, ps, out_d: np.ndarray, out_i: np.ndarray, out_c: np.ndarray | None) -> None:
        """Re-sort rows whose selected k candidates contain near-equal distances at
        distinct 3D positions using exact math.dist(p, pts[n]) so nearest_arrays matches
        nearest_many's tie order within k (identical positions already sort by index)."""
        if out_d.shape[1] < 2:
            return
        diffs = out_d[:, 1:] - out_d[:, :-1]
        close = diffs <= 2.0 * NEAREST_SLACK
        if out_c is not None:
            close &= np.arange(1, out_d.shape[1])[None, :] < out_c[:, None]
        if not close.any():
            return
        rows, cols = np.nonzero(close)
        (px, py, pz), *_ = self._ensure_arrays()
        a_idx = out_i[rows, cols]
        b_idx = out_i[rows, cols + 1]
        diff_pos = (px[a_idx] != px[b_idx]) | (py[a_idx] != py[b_idx]) | (pz[a_idx] != pz[b_idx])
        if not diff_pos.any():
            return
        pts = self.points
        is_arr = isinstance(ps, np.ndarray)
        for i in np.unique(rows[diff_pos]).tolist():
            c = int(out_c[i]) if out_c is not None else out_d.shape[1]
            p = tuple(ps[i].tolist()) if is_arr else ps[i]
            ranked = sorted((math.dist(p, pts[int(n)]), int(n)) for n in out_i[i, :c].tolist())
            for col_j, (dv, nv) in enumerate(ranked):
                out_d[i, col_j] = dv
                out_i[i, col_j] = nv

    def _ring_candidates(self, qkey_part: np.ndarray, rmax: int, cell_info: tuple, pt_info: tuple):
        """Return (upts, ustart, lens) of all candidate points within `rmax` rings of `qkey_part`."""
        ckeys, lo, hi, size, codes, sort = cell_info
        cstart, ccount, corder = pt_info
        ukeys, inv = np.unique(qkey_part, axis=0, return_inverse=True)
        inv = inv.reshape(-1)
        pu, pc = [], []
        if (2 * rmax + 1) ** 3 <= NEAREST_CUBE * len(codes):
            span = np.arange(-rmax, rmax + 1)
            offs = np.stack(np.meshgrid(span, span, indexing="ij"), axis=-1).reshape(-1, 2)
            step = max(1, NEAREST_CHUNK // len(offs))
            for u0 in range(0, len(ukeys), step):
                u = ukeys[u0 : u0 + step]
                near = u[:, None, :2] + offs[None, :, :]
                inside = ((near >= lo[:2]) & (near <= hi[:2])).all(axis=2)
                near = near - lo[:2]
                row = (near[:, :, 0] * size[1] + near[:, :, 1]) * size[2]
                z0 = np.maximum(u[:, 2] - rmax, lo[2]) - lo[2]
                z1 = np.minimum(u[:, 2] + rmax, hi[2]) - lo[2]
                a = np.searchsorted(codes, row + z0[:, None], "left")
                n = np.where(inside & (z0 <= z1)[:, None], np.searchsorted(codes, row + z1[:, None], "right") - a, 0)
                pu.append(np.repeat(np.arange(u0, u0 + len(u)), n.sum(axis=1, dtype=np.intp)))
                pc.append(sort[_ranges(a.reshape(-1), n.reshape(-1))])
        else:
            step = max(1, NEAREST_CHUNK // len(ckeys))
            for u0 in range(0, len(ukeys), step):
                rings = np.abs(ckeys[None, :, :] - ukeys[u0 : u0 + step, None, :]).max(axis=2)
                ku, kc = np.nonzero(rings <= rmax)
                pu.append(ku + u0)
                pc.append(kc)
        pu, pc = np.concatenate(pu), np.concatenate(pc)
        ucount = np.bincount(pu, weights=ccount[pc], minlength=len(ukeys)).astype(np.intp)
        upts = corder[_ranges(cstart[pc], ccount[pc])]
        ustart = (np.cumsum(ucount) - ucount)[inv]
        return upts, ustart, ucount[inv]

    def _filter_nearest_chunk(self, sel, g, d2, j, rmax: int, want: int, last, reach, *, every: bool):
        """Evaluate distances and ring-boundary guards, filtering out far candidates before sorting."""
        cell, slack, m = self.cell, NEAREST_SLACK, len(sel)
        nonfin = ~np.isfinite(d2)
        d = np.sqrt(d2, out=d2)
        near_b = (d > 0.0) & (np.abs(d - np.rint(d / cell) * cell) <= slack)
        bad_mask = nonfin | near_b
        bad = (
            np.bincount(g, weights=bad_mask.astype(np.float64), minlength=m) > 0
            if bad_mask.any()
            else np.zeros(m, bool)
        )
        if every:
            done = ~bad
            o = np.flatnonzero(done[g])
            return [sel[bad]], [], done, g[o], d[o], j[o]
        max_d = rmax * cell
        cnt_in = np.bincount(g, weights=(d <= max_d - slack).astype(np.float64), minlength=m)
        done = ~bad & (cnt_in >= want)
        later = ~bad & ~done
        undec = []
        if later.any():
            reach[sel[later]] = np.minimum(last[sel[later]], rmax * 2 + 1)
            undec.append(sel[later])
        sub = np.flatnonzero(done[g] & (d <= max_d + 4.0 * slack))
        return [sel[bad]], undec, done, g[sub], d[sub], j[sub]

    def _score_nearest_chunk(
        self, sel, n, q_xyz, p_xyz, j, rmax: int, k: int, want: int, last, reach, out_d, out_i, out_c, *, every: bool
    ):
        """Score one chunk of candidate pairs; returns (slow_indices, undecided_indices)."""
        qx, qy, qz = q_xyz
        px, py, pz = p_xyz
        slack, m = NEAREST_SLACK, len(sel)
        g = np.repeat(np.arange(m), n)
        qg = sel[g]
        dx = qx[qg] - px[j]
        dy = qy[qg] - py[j]
        dz = qz[qg] - pz[j]
        d2 = dx * dx
        d2 += dy * dy
        d2 += dz * dz
        slow_out, undec_out, done, g_o, d_o, j_o = self._filter_nearest_chunk(
            sel, g, d2, j, rmax, want, last, reach, every=every
        )
        if not len(g_o):
            return slow_out, undec_out
        ord_o = np.lexsort((j_o, d_o, g_o))
        gk, dk, jk = g_o[ord_o], d_o[ord_o], j_o[ord_o]
        cnt = np.bincount(gk, minlength=m)
        at = np.cumsum(cnt) - cnt
        over = done & (cnt > k)
        tie = np.zeros(m, dtype=bool)
        tie[over] = dk[at[over] + k] - dk[at[over] + k - 1] <= 2 * slack
        if tie.any():
            kth = np.where(tie, at + k - 1, 0)
            e = np.flatnonzero(tie[gk])
            ref = jk[kth[gk[e]]]
            other = (np.abs(dk[e] - dk[kth[gk[e]]]) <= 2 * slack) & (
                (px[jk[e]] != px[ref]) | (py[jk[e]] != py[ref]) | (pz[jk[e]] != pz[ref])
            )
            tie &= np.bincount(gk[e], weights=other.astype(np.float64), minlength=m) > 0
        slow_out.append(sel[tie])
        ok = np.flatnonzero(done & ~tie)
        if len(ok):
            take = np.minimum(cnt[ok], k)
            dst_rows = sel[ok]
            out_c[dst_rows] = take
            rng = _ranges(at[ok], take)
            if (take == want).all():
                out_d[dst_rows] = dk[rng].reshape(len(ok), want)
                out_i[dst_rows] = jk[rng].reshape(len(ok), want)
            else:
                row_idx = np.repeat(dst_rows, take)
                col_idx = _ranges(np.zeros(len(ok), dtype=np.intp), take)
                out_d[row_idx, col_idx] = dk[rng]
                out_i[row_idx, col_idx] = jk[rng]
        return slow_out, undec_out

    def _nearest_arrays_few(self, ps, k: int):
        is_arr = isinstance(ps, np.ndarray)
        hits = [self.nearest(tuple(p) if is_arr else p, k) for p in (ps.tolist() if is_arr else ps)]
        lens = np.array([len(h) for h in hits], dtype=np.intp)
        total_h = int(lens.sum())
        if not total_h:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.intp), lens
        dists = np.fromiter((d for h in hits for d, _ in h), dtype=np.float64, count=total_h)
        idxs = np.fromiter((n for h in hits for _, n in h), dtype=np.intp, count=total_h)
        return dists, idxs, lens

    def accel_handle(self, pts_arr: np.ndarray | None = None):
        from dsfforza import _accel

        if not self.points or _accel.load() is None:
            return None
        handle = getattr(self, "_accel_handle", None)
        if handle is None or handle.closed:
            if len(self.points) > 64 and self._arrays is None:
                pts = pts_arr if pts_arr is not None else np.asarray(self.points, dtype=np.float64).reshape(-1, 3)
                handle = _accel.grid_create_bvh(pts, self.cell)
            if handle is None:
                _, _, _, _, pts, _, accel_meta = self._ensure_arrays()
                handle = _accel.grid_create(pts, accel_meta, self.cell)
            self._accel_handle = handle
        return handle

    def _nearest_arrays_accel(self, ps, q: np.ndarray, k: int, pts: np.ndarray, accel_meta: tuple):
        from dsfforza import _accel

        handle = getattr(self, "_accel_handle", None)
        if handle is None or handle.closed:
            handle = _accel.grid_create(pts, accel_meta, self.cell)
            self._accel_handle = handle
        if handle is not None:
            fast = _accel.grid_nearest_handle(handle, q, k, NEAREST_SLACK)
        else:
            fast = _accel.grid_nearest(pts, accel_meta, q, k, self.cell, NEAREST_SLACK)
        if fast is None:
            return None
        out_d, out_i, out_c, out_slow = fast
        want = out_d.shape[1]
        if out_slow.any():
            is_arr = isinstance(ps, np.ndarray)
            for i in np.flatnonzero(out_slow).tolist():
                h = self.nearest(tuple(ps[i].tolist()) if is_arr else ps[i], k)
                out_c[i] = len(h)
                for col_j, (dv, nv) in enumerate(h):
                    out_d[i, col_j] = dv
                    out_i[i, col_j] = nv
        self._resort_inner_ties(ps, out_d, out_i, out_c)
        if (out_c == want).all():
            return out_d.reshape(-1), out_i.reshape(-1), out_c
        mask = np.arange(want)[None, :] < out_c[:, None]
        return out_d[mask], out_i[mask], out_c

    def nearest_arrays(self, ps, k: int = K_NEAREST):
        """Fast array-returning sibling of nearest_many: returns (dists_flat, idx_flat, lens)
        as numpy float64/int64 arrays (same candidates & order as nearest_many, without Python
        tuple/math.dist overhead for non-tie points)."""
        n_ps = len(ps)
        if not self.points or not n_ps:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.intp), np.zeros(n_ps, dtype=np.intp)
        from dsfforza import _accel

        use_accel = _accel.load() is not None
        if n_ps < NEAREST_FEW and not (use_accel and (self._arrays is not None or n_ps >= 4)):
            return self._nearest_arrays_few(ps, k)
        total = len(self.points)
        q = np.asarray(ps, dtype=np.float64).reshape(-1, 3)
        p_xyz, _, cell_info, pt_info, pts, _, accel_meta = self._ensure_arrays()
        if use_accel:
            res = self._nearest_arrays_accel(ps, q, k, pts, accel_meta)
            if res is not None:
                return res
        if total <= 2048:
            return self._nearest_direct(ps, q, k)
        _, lo, hi, _, _, _ = cell_info
        want = min(k, total)
        qkey = np.floor(q / self.cell).astype(np.int64)
        q_xyz = tuple(np.ascontiguousarray(q[:, a]) for a in range(3))
        last = np.maximum(np.abs(lo - qkey), np.abs(hi - qkey)).max(axis=1)
        reach = np.full(n_ps, NEAREST_RINGS, dtype=np.int64)
        todo, slow = np.arange(n_ps), []
        out_d = np.empty((n_ps, want), dtype=np.float64)
        out_i = np.empty((n_ps, want), dtype=np.intp)
        out_c = np.zeros(n_ps, dtype=np.intp)
        while len(todo):
            undecided = []
            for rmax in np.unique(reach[todo]).tolist():
                part = todo[reach[todo] == rmax]
                every = rmax >= last[part].max()
                if every:
                    lens = np.full(len(part), total, dtype=np.intp)
                    ustart = np.zeros(len(part), dtype=np.intp)
                    upts = np.arange(total, dtype=np.intp)
                else:
                    upts, ustart, lens = self._ring_candidates(qkey[part], rmax, cell_info, pt_info)
                total_pairs = int(lens.sum(dtype=np.int64))
                ends = np.searchsorted(
                    np.cumsum(lens, dtype=np.int64),
                    np.arange(NEAREST_CHUNK, total_pairs, NEAREST_CHUNK, dtype=np.int64),
                )
                for rows in np.split(np.arange(len(part)), np.unique(ends)):
                    if not len(rows):
                        continue
                    j = upts[_ranges(ustart[rows], lens[rows])]
                    sl, un = self._score_nearest_chunk(
                        part[rows],
                        lens[rows],
                        q_xyz,
                        p_xyz,
                        j,
                        rmax,
                        k,
                        want,
                        last,
                        reach,
                        out_d,
                        out_i,
                        out_c,
                        every=every,
                    )
                    slow.extend(sl)
                    undecided.extend(un)
            todo = np.concatenate(undecided) if undecided else todo[:0]
        for i in np.concatenate(slow).tolist() if slow else ():
            h = self.nearest(ps[i], k)
            out_c[i] = len(h)
            for col_j, (dv, nv) in enumerate(h):
                out_d[i, col_j] = dv
                out_i[i, col_j] = nv
        self._resort_inner_ties(ps, out_d, out_i, out_c)
        if (out_c == want).all():
            return out_d.reshape(-1), out_i.reshape(-1), out_c
        mask = np.arange(want)[None, :] < out_c[:, None]
        return out_d[mask], out_i[mask], out_c

    def nearest_many(self, ps, k: int = K_NEAREST) -> list[list[tuple[float, int]]]:
        """nearest for many points at once, with the same result for each."""
        from dsfforza import _accel

        if not self.points or (len(ps) < NEAREST_FEW and not (_accel.load() is not None and len(ps) >= 4)):
            return [self.nearest(p, k) for p in ps]
        _, idxs, lens = self.nearest_arrays(ps, k)
        picked = idxs.tolist()
        out: list = []
        pos = 0
        pts = self.points
        for p, c in zip(ps, lens.tolist(), strict=True):
            out.append(sorted((math.dist(p, pts[n]), n) for n in picked[pos : pos + c]))
            pos += c
        return out


def _ranges(starts, counts) -> np.ndarray:
    """The concatenated ranges starts[i] .. starts[i] + counts[i] - 1."""
    counts = np.asarray(counts, dtype=np.intp)
    ends = np.cumsum(counts)
    return np.arange(int(ends[-1]) if len(ends) else 0, dtype=np.intp) + np.repeat(
        np.asarray(starts, dtype=np.intp) - (ends - counts), counts
    )


# --- normals ----------------------------------------------------------------------


def _angles_of(b0: int, b1: int) -> tuple[float, float]:
    return b0 / 255 * 2 * math.pi - math.pi, b1 / 255 * 2 * math.pi - math.pi


def _normal_of(a0: float, a1: float):
    return (math.sin(a0) * math.sin(a1), math.cos(a0), math.sin(a0) * math.cos(a1))


def _rotate(v, a, b):
    """Rotate v by the rotation that takes unit a onto unit b (Rodrigues)."""
    axis = _cross(a, b)
    s = math.sqrt(_dot(axis, axis))
    c = _dot(a, b)
    if s < 1e-9:
        return v
    k = (axis[0] / s, axis[1] / s, axis[2] / s)
    kv = _cross(k, v)
    kd = _dot(k, v)
    return tuple(v[i] * c + kv[i] * s + k[i] * kd * (1 - c) for i in range(3))


def normal_delta(b0: int, b1: int, face0, face1) -> tuple[int, int]:
    """s5 bytes 2, 3: the polar/azimuth change that turns the stored normal
    (bytes 0, 1) the way the face normals turn from intact to crushed. The
    shader adds (byte / 255 * 2pi - pi) x fDamage to each angle; 127/128 is no change."""
    if face0 is None or face1 is None:
        return 128, 128
    a0, a1 = _angles_of(b0, b1)
    n = _rotate(_normal_of(a0, a1), face0, face1)
    polar = math.acos(max(-1.0, min(1.0, n[1])))
    azimuth = math.atan2(n[0], n[2])
    out = []
    for d in (polar - a0, azimuth - a1):
        d = (d + math.pi) % (2 * math.pi) - math.pi
        out.append(max(0, min(255, round((d + math.pi) / (2 * math.pi) * 255))))
    return out[0], out[1]


def load_mesh(stream, vehc) -> vm.Mesh:
    """One VEHC entry's mesh (its DRSP buffers and submodels, its MODL parts),
    read from `stream` (vehicle_mesh.load opens an archive by entry index)."""
    mesh = vm.Mesh()
    for e in child(child(vehc, "MDXN"), "DRSP").children:
        if e.tag == "VXCK":
            hd = payload(stream, child(e, "VXHD"))
            mesh.vertex_buffers[hd[:8]] = vm.VertexBuffer(
                hd[:8],
                *struct.unpack_from("<II", hd, 8),
                vm.parse_vdcl(payload(stream, child(e, "VDCL"))),
                payload(stream, child(e, "VXDT")),
            )
        elif e.tag == "IXCK":
            mesh.index_buffers[payload(stream, child(e, "IXHD"))[:8]] = payload(stream, child(e, "IXDT"))
        elif e.tag == "SBMC":
            d = payload(stream, child(e, "SBBH"))
            mesh.submodels.append(
                vm.SubModel(
                    d[0:8],
                    d[8:16],
                    d[16:24],
                    struct.unpack_from("<I", d, 0x20)[0],
                    d[0x30:0x38],
                    *struct.unpack_from("<II", d, 0x38),
                )
            )
    mesh.parts = vm.parse_modl(payload(stream, child(child(vehc, "NONR"), "MODL")), mesh.submodels)
    return mesh
