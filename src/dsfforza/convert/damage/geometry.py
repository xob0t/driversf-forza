"""Build and merge panel geometry, plates and levels of detail."""

from __future__ import annotations

import struct
from collections import defaultdict

import numpy as np

from dsfforza.convert.damage.assign_map import _AssignMap
from dsfforza.convert.damage.core import BODY, LAYOUT
from dsfforza.convert.damage.host import HostField, Panel, section_rule
from dsfforza.convert.damage.normals import _write_normal_deltas
from dsfforza.convert.damage.tree import compact
from dsfforza.convert.damage.uv import _closest

# Conservative float64 rounding guards for AABB prefiltering before exact _closest.
_AABB_REL_GUARD = 1.0 + 1e-12
_AABB_ABS_GUARD = 1e-15


def _is_vec3(value) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 3
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)
    )


def _plate_query_points(plate, lod: int, centre: tuple[float, float, float]) -> np.ndarray:
    pts = [(float(centre[0]), float(centre[1]), float(centre[2]))]
    corners_fn = getattr(plate, "corners", None)
    if callable(corners_fn):
        raw = corners_fn(lod)
        if isinstance(raw, (list, tuple)):
            pts.extend((float(p[0]), float(p[1]), float(p[2])) for p in raw if _is_vec3(p))
    return np.asarray(pts, dtype=np.float64)


def _assigned_body_source(dmg):
    """Return `(body, finest_lod, assign, dy, dz)` for `dmg.car.body`, or None when unavailable."""
    car = getattr(dmg, "car", None)
    body = getattr(car, "body", None)
    place = getattr(dmg, "place", None)
    if not isinstance(body, (list, tuple)) or not body or place is None:
        return None
    dy, dz = getattr(place, "dy", None), getattr(place, "dz", None)
    if not (isinstance(dy, (int, float)) and not isinstance(dy, bool)):
        return None
    if not (isinstance(dz, (int, float)) and not isinstance(dz, bool)):
        return None
    pos_lods = [
        sub.lod
        for s in body
        for sub in (getattr(s, "subsections", None) or ())
        if isinstance(getattr(sub, "lod", None), int) and sub.lod > 0
    ]
    if not pos_lods:
        return None
    finest = min(pos_lods)
    assign_map = getattr(dmg, "_assign", None)
    assign = assign_map.get((id(body), finest)) if isinstance(assign_map, dict) else None
    if assign is None:
        assign_fn = getattr(dmg, "assignment", None)
        assign = assign_fn(body, finest) if callable(assign_fn) else None
    if not isinstance(assign, (_AssignMap, dict)):
        return None
    return body, finest, assign, float(dy), float(dz)


def _assigned_panel_tris(dmg, pairs: set[tuple[int, int]]) -> dict[tuple[int, int], np.ndarray]:
    """Extract placed DSF car-space triangles `(T, 3, 3)` per panel pair from `dmg.car.body`
    at its finest positive LOD via `dmg.assignment`, covering all roles including trunk (5)
    and bumpers (35/36) which `HostField.tris` omits in host-free mode."""
    source = _assigned_body_source(dmg)
    if source is None:
        return {}
    body, finest, assign, dy_f, dz_f = source
    d_dict = getattr(dmg, "__dict__", None)
    cache_key = (id(body), finest, id(assign))
    cached = d_dict.get("_plate_body_tris") if isinstance(d_dict, dict) else None
    if cached is not None and cached[0] == cache_key:
        by_pair_cache = cached[1]
    else:
        by_pair_cache = {}
        if isinstance(d_dict, dict):
            d_dict["_plate_body_tris"] = (cache_key, by_pair_cache)

    missing = {pr for pr in pairs if pr not in by_pair_cache}
    if missing:
        from dsfforza.formats.carbin import pool_arrays

        pair_sub_tris, _ = _GeometryMixin._group_sub_tris(body, finest, assign)
        sub_pool = {
            id(sub): pool_arrays(s.vertices_for(sub))[0] for s in body for sub in s.subsections if sub.lod == finest
        }
        for pr in missing:
            chunks = []
            for sid, (_, tri_arr) in pair_sub_tris.get(pr, {}).items():
                pos = sub_pool.get(sid)
                if pos is None or not len(tri_arr):
                    continue
                pts = pos[tri_arr]
                dsf = np.empty_like(pts, dtype=np.float64)
                dsf[:, :, 0] = -pts[:, :, 0]
                dsf[:, :, 1] = pts[:, :, 1] + dy_f
                dsf[:, :, 2] = -pts[:, :, 2] + dz_f
                chunks.append(dsf)
            by_pair_cache[pr] = (
                (chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0))
                if chunks
                else np.empty((0, 3, 3), dtype=np.float64)
            )
    return {pr: by_pair_cache[pr] for pr in pairs if len(by_pair_cache[pr])}


def _field_panel_tris(f, pairs: set[tuple[int, int]]) -> dict[tuple[int, int], np.ndarray]:
    """Return `{pair: world_tris (T, 3, 3)}` in DSF car-space metres for `pairs`, or empty dict."""
    box = getattr(f, "box", None)
    if box is None:
        return {}
    b_centre = getattr(box, "centre", None)
    b_size = getattr(box, "size", None)
    if not (_is_vec3(b_centre) and _is_vec3(b_size)):
        return {}
    tris = getattr(f, "tris", None)
    if tris is None:
        return {}
    c_arr = np.asarray(b_centre, dtype=np.float64)
    hs_arr = np.maximum(np.asarray(b_size, dtype=np.float64) * 0.5, 1e-3)

    raw_corners = getattr(tris, "_corners", None)
    raw_pairs = getattr(tris, "_pairs", None)
    if (
        isinstance(raw_corners, np.ndarray)
        and raw_corners.ndim == 3
        and raw_corners.shape[1:] == (3, 3)
        and isinstance(raw_pairs, (list, tuple))
        and len(raw_pairs) == len(raw_corners)
    ):
        n_tris = len(raw_corners)
        f_dict = getattr(f, "__dict__", None)
        cache = f_dict.get("_plate_world_tris") if isinstance(f_dict, dict) else None
        if cache is None or cache[0] != n_tris:
            by_idx: dict[tuple[int, int], list[int]] = defaultdict(list)
            for idx, pr in enumerate(raw_pairs):
                by_idx[pr].append(idx)
            cache = (n_tris, by_idx, {})
            if isinstance(f_dict, dict):
                f_dict["_plate_world_tris"] = cache
        _, by_idx, world_cache = cache
        out: dict[tuple[int, int], np.ndarray] = {}
        for pr in pairs:
            if pr in world_cache:
                out[pr] = world_cache[pr]
                continue
            idxs = by_idx.get(pr)
            if idxs:
                w = raw_corners[np.asarray(idxs, dtype=np.intp)] * hs_arr + c_arr
                world_cache[pr] = w
                out[pr] = w
        return out

    if not isinstance(tris, (list, tuple)) or not tris:
        return {}
    by_pair: dict[tuple[int, int], list] = defaultdict(list)
    for item in tris:
        if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1] in pairs:
            by_pair[item[1]].append(item[0])
    return {pr: np.asarray(cs, dtype=np.float64) * hs_arr + c_arr for pr, cs in by_pair.items() if cs}


def _point_to_tris_d2(pts: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Exact minimum squared Euclidean distance from each query point (M, 3) to `tris` (T, 3, 3)."""
    lo = tris.min(axis=1)
    hi = tris.max(axis=1)
    ax, ay, az = tris[:, 0, 0], tris[:, 0, 1], tris[:, 0, 2]
    bx, by, bz = tris[:, 1, 0], tris[:, 1, 1], tris[:, 1, 2]
    cx, cy, cz = tris[:, 2, 0], tris[:, 2, 1], tris[:, 2, 2]
    edges = (bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az)
    n = len(lo)
    out = np.empty(len(pts), dtype=np.float64)
    for i, p in enumerate(pts):
        if n <= 16:
            out[i] = float(_closest(p, ax, ay, az, bx, by, bz, cx, cy, cz, edges)[0].min())
            continue
        dx = np.maximum(np.maximum(lo[:, 0] - p[0], 0.0), p[0] - hi[:, 0])
        dy = np.maximum(np.maximum(lo[:, 1] - p[1], 0.0), p[1] - hi[:, 1])
        dz = np.maximum(np.maximum(lo[:, 2] - p[2], 0.0), p[2] - hi[:, 2])
        box_d2 = dx * dx + dy * dy + dz * dz
        near = np.argpartition(box_d2, 8)[:8]
        ub = float(
            _closest(
                p,
                ax[near],
                ay[near],
                az[near],
                bx[near],
                by[near],
                bz[near],
                cx[near],
                cy[near],
                cz[near],
                tuple(e[near] for e in edges),
            )[0].min()
        )
        cand = np.flatnonzero(box_d2 <= ub * _AABB_REL_GUARD + _AABB_ABS_GUARD)
        if not len(cand):
            out[i] = ub
        else:
            out[i] = float(
                _closest(
                    p,
                    ax[cand],
                    ay[cand],
                    az[cand],
                    bx[cand],
                    by[cand],
                    bz[cand],
                    cx[cand],
                    cy[cand],
                    cz[cand],
                    tuple(e[cand] for e in edges),
                )[0].min()
            )
    return np.maximum(out, 0.0)


class _GeometryMixin:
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
            backing_uids: set[bytes] = set()
            for pair, sub in fh4_backing.draw(
                backing, lod, sections, assign, builder, self.place, kwargs["textures"], owners
            ):
                self._finish(builder, [sub], pair, f, record_box=False)
                out[pair].append(sub)
                backing_uids.add(sub.uid)
            self._last_fh4_backing_uids = frozenset(backing_uids)
        else:
            self._last_fh4_backing_uids = frozenset()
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

                cand_pairs = {p.pair for p in cands}
                q_pts = _plate_query_points(plate, lod, centre)

                body_tris = _assigned_panel_tris(self, cand_pairs)
                if body_tris:
                    scored = [p for p in cands if p.pair in body_tris]
                    return min(
                        scored,
                        key=lambda p: float(np.sqrt(_point_to_tris_d2(q_pts, body_tris[p.pair])).mean()),
                    ).pair

                f = getattr(self, "full_field", None)
                src_map: dict[tuple[int, int], tuple[tuple[int, int], bool]] = {}
                source_fn = getattr(self, "_source", None)
                for p in cands:
                    src, flip = (p.pair, False)
                    if callable(source_fn) and f is not None:
                        got = source_fn(f, p.pair)
                        if (
                            isinstance(got, tuple)
                            and len(got) == 2
                            and isinstance(got[0], tuple)
                            and isinstance(got[1], bool)
                        ):
                            src, flip = got
                    src_map[p.pair] = (src, flip)
                world_tris = _field_panel_tris(f, {src for src, _ in src_map.values()}) if f is not None else {}
                if world_tris and all(src_map[p.pair][0] in world_tris for p in cands):

                    def _surface_dist(panel: Panel) -> float:
                        src, flip = src_map[panel.pair]
                        tris = world_tris[src]
                        if flip:
                            tris = tris.copy()
                            tris[:, :, 0] *= -1.0
                        return float(np.sqrt(_point_to_tris_d2(q_pts, tris)).mean())

                    return min(cands, key=_surface_dist).pair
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

    def append_inner_core(
        self,
        builder,
        panel_subs: dict[tuple, list],
        *,
        mask: int,
        lod: int,
        vista=None,
        exterior: bool = False,
    ) -> None:
        """Append procedural recessed `GLOBAL_Chassis_Simple` inner core + wheel-well housings."""
        from dsfforza.convert.damage import inner_core

        inner_core.append_inner_core(
            self,
            builder,
            panel_subs,
            mask=mask,
            lod=lod,
            vista=vista,
            exterior=exterior,
        )

    def clamp_forzavista_crush(
        self,
        builder,
        added_subs: list[tuple[tuple[int, int], object]],
        *,
        mask: int,
        exterior: bool = False,
    ) -> None:
        """Clamp `role 37` Forzavista bay submodels' `s12` inside the crushed outer shell."""
        from dsfforza.convert.damage import inner_core

        inner_core.clamp_forzavista_crush(self, builder, added_subs, mask=mask, exterior=exterior)

    def append_panel_backfaces(
        self,
        builder,
        panel_subs: dict[tuple, list],
        *,
        mask: int,
        exterior: bool = False,
        textures=None,
        exclude_sub_uids: frozenset[bytes] | set[bytes] = frozenset(),
    ) -> None:
        """Append inward-facing `GLOBAL_Chassis_Simple` back-faces for unbacked detachable panels."""
        from dsfforza.convert.damage import panel_backing

        panel_backing.append_panel_backfaces(
            self,
            builder,
            panel_subs,
            mask=mask,
            exterior=exterior,
            textures=textures,
            exclude_sub_uids=exclude_sub_uids,
        )

    def full_lod(self, builder, part_lods: dict, mask: int, lod: int, **kwargs) -> None:
        """Full entry, one detail mask: per-panel MODL parts plus the merged part 0."""
        hf_plates = kwargs.pop("host_free_plates", None)
        if kwargs.get("lamps") is not None:
            self._lamps = kwargs["lamps"]
        vista = kwargs.pop("vista", None)
        textures = kwargs.get("textures")
        panel_subs = self._geometry(
            builder, self.car.body, lod, self.full_field, record_box=True, vista=vista, **kwargs
        )
        exclude_back_uids: set[bytes] = set(getattr(self, "_last_fh4_backing_uids", ()))
        if hf_plates:
            before_plate_uids = {s.uid for subs in panel_subs.values() for s in subs}
            self.append_host_free_plates(builder, panel_subs, hf_plates, lod, exterior=False)
            exclude_back_uids.update(
                s.uid for subs in panel_subs.values() for s in subs if s.uid not in before_plate_uids
            )
        if vista:
            before_vista_uids = {s.uid for subs in panel_subs.values() for s in subs}
            vista.install(self, builder, panel_subs, kwargs["textures"])
            vista_added = [(p, s) for p, subs in panel_subs.items() for s in subs if s.uid not in before_vista_uids]
            exclude_back_uids.update(s.uid for _, s in vista_added)
            clamp_fv = getattr(self, "clamp_forzavista_crush", None)
            if vista_added and callable(clamp_fv):
                clamp_fv(builder, vista_added, mask=mask, exterior=False)
        append_ic = getattr(self, "append_inner_core", None)
        if callable(append_ic):
            before_ic_uids = {s.uid for subs in panel_subs.values() for s in subs}
            append_ic(builder, panel_subs, mask=mask, lod=lod, vista=vista, exterior=False)
            exclude_back_uids.update(s.uid for subs in panel_subs.values() for s in subs if s.uid not in before_ic_uids)
        append_pb = getattr(self, "append_panel_backfaces", None)
        if callable(append_pb):
            append_pb(
                builder,
                panel_subs,
                mask=mask,
                exterior=False,
                textures=textures,
                exclude_sub_uids=exclude_back_uids,
            )
        for pair, subs in panel_subs.items():
            part = self.panels[pair].part if pair in self.panels else None
            if part is not None and part != 0:
                part_lods.setdefault(part, {}).setdefault(mask, []).extend(subs)
        part_lods.setdefault(0, {})[mask] = self._merge(builder, panel_subs)
        self.report["panels"].setdefault(
            str(mask), {self.label(p): sum(s.index_count // 3 for s in subs) for p, subs in panel_subs.items()}
        )

    def exterior(self, builder, lod: int, sections=None, *, vista=None, **kwargs) -> list:
        """Exterior entry: the merged body only (vanilla exteriors have no panel parts).
        sections: the body's sections to draw (default all; cockpit.chase leaves out the LOD-1 cabin)."""
        from dsfforza.convert.forza2dsf.materials import EXTERIOR_MASK

        hf_plates = kwargs.pop("host_free_plates", None)
        textures = kwargs.get("textures")
        panel_subs = self._geometry(
            builder, self.car.body if sections is None else sections, lod, self.ext_field, vista=vista, **kwargs
        )
        exclude_back_uids: set[bytes] = set(getattr(self, "_last_fh4_backing_uids", ()))
        if hf_plates:
            before_plate_uids = {s.uid for subs in panel_subs.values() for s in subs}
            self.append_host_free_plates(builder, panel_subs, hf_plates, lod, exterior=True)
            exclude_back_uids.update(
                s.uid for subs in panel_subs.values() for s in subs if s.uid not in before_plate_uids
            )
        if vista:
            before_vista_uids = {s.uid for subs in panel_subs.values() for s in subs}
            vista.install(self, builder, panel_subs, kwargs["textures"])
            vista_added = [(p, s) for p, subs in panel_subs.items() for s in subs if s.uid not in before_vista_uids]
            exclude_back_uids.update(s.uid for _, s in vista_added)
            clamp_fv = getattr(self, "clamp_forzavista_crush", None)
            if vista_added and callable(clamp_fv):
                clamp_fv(builder, vista_added, mask=EXTERIOR_MASK, exterior=True)
        append_ic = getattr(self, "append_inner_core", None)
        if callable(append_ic):
            before_ic_uids = {s.uid for subs in panel_subs.values() for s in subs}
            append_ic(builder, panel_subs, mask=EXTERIOR_MASK, lod=lod, vista=vista, exterior=True)
            exclude_back_uids.update(s.uid for subs in panel_subs.values() for s in subs if s.uid not in before_ic_uids)
        append_pb = getattr(self, "append_panel_backfaces", None)
        if callable(append_pb):
            append_pb(
                builder,
                panel_subs,
                mask=EXTERIOR_MASK,
                exterior=True,
                textures=textures,
                exclude_sub_uids=exclude_back_uids,
            )
        sources = [] if builder.dial_trace else None
        merged = self._merge(builder, panel_subs, sources=sources)
        drop = {id(s) for subs in panel_subs.values() for s in subs}
        compact(builder, [s for s in builder.subs if id(s) not in drop])
        if sources is not None:
            builder.rebase_dial(sources)
        return merged
