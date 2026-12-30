"""Find panel seams and pin vertices along rigid borders."""

from __future__ import annotations

import itertools
import math
from collections import defaultdict

import numpy as np

from dsfforza.convert.damage.assign_map import _AssignMap, _field_token
from dsfforza.convert.damage.core import (
    BODY,
    POSITION_UNITS,
    SEAM_BORDER,
    SEAM_NEAR,
    SEAM_REACH,
    SEAM_STILL,
    _dot,
    role_name,
)
from dsfforza.convert.damage.host import HostField
from dsfforza.convert.damage.seam_cells import _group_seam_cells, _group_seam_cells_packed, _unpack_raw_code

_PIN_NEIGHBORS = tuple(itertools.product((-1, 0, 1), repeat=3))
_PIN_NEIGHBORS_ARR = np.array(_PIN_NEIGHBORS, dtype=np.int64)

# Fleet median border crush (m) per rigid-panel role pair measured across all 147 crushable
# vanilla vehicles in out/vanilla/Install/dngvehicles.sp (MODL part 0 mask 4, SEAM_BORDER=0.015;
# exterior mask 2 agrees on every FREE (> SEAM_STILL=0.03) vs PIN decision; research/damage.md).
# Wing/front-structure seams ({33,37}, {34,37}) and rear barn-door centre seams ({54,55}) move
# freely on trim while paint seams stay pinned; all other rigid borders remain pinned.
HOST_FREE_BORDER_MOTION: dict[frozenset[int], float] = {
    frozenset((33, 37)): 0.1436,
    frozenset((34, 37)): 0.1140,
    frozenset((54, 55)): 0.0766,
    frozenset((31, 52)): 0.0290,
    frozenset((32, 53)): 0.0149,
    frozenset((38, 52)): 0.0127,
    frozenset((31, 33)): 0.0068,
    frozenset((38, 53)): 0.0058,
    frozenset((32, 55)): 0.0057,
    frozenset((32, 34)): 0.0056,
    frozenset((31, 54)): 0.0049,
    frozenset((32, 37)): 0.0045,
    frozenset((31, 37)): 0.0040,
    frozenset((34, 38)): 0.0038,
    frozenset((33, 38)): 0.0034,
    frozenset((37, 54)): 0.0029,
    frozenset((38, 54)): 0.0023,
    frozenset((37, 38)): 0.0021,
    frozenset((38, 55)): 0.0020,
    frozenset((37, 55)): 0.0019,
    frozenset((31, 38)): 0.0010,
    frozenset((32, 38)): 0.0008,
}


class _SeamsMixin:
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
            self.report.setdefault(
                "host_border_motion",
                {" | ".join(sorted(role_name(r) for r in k)): round(v, 3) for k, v in HOST_FREE_BORDER_MOTION.items()},
            )
            return HOST_FREE_BORDER_MOTION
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
