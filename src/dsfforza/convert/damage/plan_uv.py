"""Project exposed surfaces and damage UVs for exterior and interior geometry."""

from __future__ import annotations

import struct
from collections import Counter, defaultdict

import numpy as np

from dsfforza.convert.damage.assign_map import _field_token
from dsfforza.convert.damage.core import LAYOUT, POSITION_UNITS, Box
from dsfforza.convert.damage.exposed import EXPOSED_MAP, EXPOSED_SENTINEL, _kind_of, exposed_sky
from dsfforza.convert.damage.host import HostField
from dsfforza.convert.damage.normals import _stored_normal_cached, _stored_normals_arr
from dsfforza.convert.damage.uv import stored_normal
from dsfforza.formats import vehicle_mesh as vm
from dsfforza.formats.vehicle_mesh import child, payload

_EXPOSED_TAGS_U32 = {struct.unpack("<I", struct.pack("<2e", *uv))[0]: tag for tag, uv in EXPOSED_SENTINEL.items()}
_EXPOSED_SENTINEL_ARR = np.sort(np.array(list(_EXPOSED_TAGS_U32), dtype=np.uint32))
_EXPOSED_MIN_U32 = np.uint32(int(_EXPOSED_SENTINEL_ARR[0]))
_EXPOSED_MAX_U32 = np.uint32(int(_EXPOSED_SENTINEL_ARR[-1]))


class _PlanUVMixin:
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
        for si, (sub, idx, v_arr, _raw_codes, pos_v, _seam_pos) in enumerate(parsed_subs):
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
            n_tris = len(idx) // 3
            if n_tris > 0:
                tri_v = np.asarray(idx[: n_tris * 3], dtype=np.int64).reshape(n_tris, 3) + sub.base_vertex
                tri_loc = (
                    tri_v - v_arr[0] if int(v_arr[-1] - v_arr[0]) + 1 == len(v_arr) else np.searchsorted(v_arr, tri_v)
                )
                mesh_uv = mesh_fields.synthesize_decal_uv1_triangles(
                    pos_v,
                    nrm,
                    roles,
                    tri_loc,
                    self.forza_box,
                    is_lit_lamp=is_lit,
                    is_plate=is_plate,
                    panel_boxes=self._hf_panel_boxes,
                )
                results[si] = (mesh_uv.uv1, mesh_uv, np.ones(len(v_arr), dtype=bool))
            else:
                uv_arr = mesh_fields.synthesize_decal_uv1(
                    pos_v,
                    nrm,
                    roles,
                    self.forza_box,
                    is_lit_lamp=is_lit,
                    is_plate=is_plate,
                    panel_boxes=self._hf_panel_boxes,
                )
                results[si] = (uv_arr, None, np.ones(len(v_arr), dtype=bool))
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
