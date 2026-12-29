"""Split decal seams and write final damage data to vertex buffers."""

from __future__ import annotations

import struct
from collections import Counter, defaultdict

import numpy as np

from dsfforza.convert.damage.assign_map import _field_token
from dsfforza.convert.damage.core import LAYOUT, POSITION_UNITS
from dsfforza.convert.damage.host import HostField
from dsfforza.convert.damage.normals import _stored_normals_arr, _write_normal_deltas
from dsfforza.convert.damage.seam_cells import _pack_raw_codes, _unpack_raw_code
from dsfforza.convert.damage.uv import stored_normal


class _FinishMixin:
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

    def _apply_host_free_uv1_splits(self, builder, sub, v_arr: np.ndarray, mesh_uv) -> None:
        """Duplicate vertices across host-free decal UV1 chart boundaries (#1317)."""
        if mesh_uv is None or not len(mesh_uv.split_src):
            return
        buf = builder.buffers[sub.stride]
        stride = sub.stride
        new_global = np.empty(len(mesh_uv.split_src), dtype=np.int64)
        any_copied = False
        for k, (loc_i, uv_row) in enumerate(zip(mesh_uv.split_src.tolist(), mesh_uv.split_uv1.tolist(), strict=True)):
            v = int(v_arr[loc_i])
            new = len(buf) // stride
            if new - sub.base_vertex > 0xFFFF:
                stats = self.report.setdefault("seam_skipped", {})
                stats["16-bit range"] = stats.get("16-bit range", 0) + 1
                new_global[k] = v
                continue
            buf += buf[v * stride : (v + 1) * stride]
            struct.pack_into("<2e", buf, new * stride + 12, uv_row[0], uv_row[1])
            new_global[k] = new
            any_copied = True
            self.report["seam_vertices"] = self.report.get("seam_vertices", 0) + 1
        if not any_copied:
            return
        full_map = np.concatenate([v_arr, new_global])
        updated = (full_map[mesh_uv.tris.ravel()] - sub.base_vertex).tolist()
        builder.indices[sub.first_index : sub.first_index + len(updated)] = updated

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
            if self._host_free_mesh and uv_res is not None and uv_res[1] is not None:
                self._apply_host_free_uv1_splits(builder, sub, v_arr, uv_res[1])
            elif has_charts and si in sub_seams:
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
