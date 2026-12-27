"""Nearest-panel voting, triangle indexing and native vote acceleration."""

from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict

import numpy as np

from dsfforza.convert.damage.assign_map import _field_token
from dsfforza.convert.damage.core import _SHELLS, PAINT_REACH, PANEL_FACING, _dot
from dsfforza.convert.damage.host import HostField
from dsfforza.convert.damage.uv import _closest, _tri_arrays, closest_on_triangle

VOTE_RINGS = (1, 2, 3, 5, 7)  # DamagePlan._votes: rings (at most 7) up to which points are decided in turn
VOTE_BLOCK = 4  # DamagePlan._votes: candidates are found per block of this many cells a side
VOTE_CHUNK = 400_000  # DamagePlan._votes: candidates scored at once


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


class _VotesMixin:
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
