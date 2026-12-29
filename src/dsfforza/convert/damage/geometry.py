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

    def exterior(self, builder, lod: int, sections=None, *, vista=None, **kwargs) -> list:
        """Exterior entry: the merged body only (vanilla exteriors have no panel parts).
        sections: the body's sections to draw (default all; cockpit.chase leaves out the LOD-1 cabin)."""
        hf_plates = kwargs.pop("host_free_plates", None)
        panel_subs = self._geometry(
            builder, self.car.body if sections is None else sections, lod, self.ext_field, vista=vista, **kwargs
        )
        if hf_plates:
            self.append_host_free_plates(builder, panel_subs, hf_plates, lod, exterior=True)
        if vista:
            vista.install(self, builder, panel_subs, kwargs["textures"])
        sources = [] if builder.dial_trace else None
        merged = self._merge(builder, panel_subs, sources=sources)
        drop = {id(s) for subs in panel_subs.values() for s in subs}
        compact(builder, [s for s in builder.subs if id(s) not in drop])
        if sources is not None:
            builder.rebase_dial(sources)
        return merged
