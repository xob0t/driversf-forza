"""Sample, weight and prefetch crush displacements."""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from dsfforza.convert.damage.assign_map import _field_token
from dsfforza.convert.damage.core import Grid
from dsfforza.convert.damage.host import HostField


class _MotionMixin:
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
