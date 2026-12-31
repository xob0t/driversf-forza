"""DamagePlan: one car's damage model on its host (panels, crush fields, decal UVs, exposed
geometry, hierarchy)."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace

import numpy as np

from dsfforza.convert.damage import independent as panel_binding
from dsfforza.convert.damage.assign_map import _AssignMap, _field_token
from dsfforza.convert.damage.assignment import _AssignmentMixin
from dsfforza.convert.damage.core import DOORS, POSITION_UNITS, SEAM_REACH, SIDE_PARTNER, Box, Grid, role_name
from dsfforza.convert.damage.exposed import smooth_labels
from dsfforza.convert.damage.finish import _FinishMixin
from dsfforza.convert.damage.geometry import _GeometryMixin
from dsfforza.convert.damage.hierarchy_patch import _HierarchyPatchMixin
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
from dsfforza.convert.damage.mirrors import _MirrorsMixin
from dsfforza.convert.damage.motion import _MotionMixin
from dsfforza.convert.damage.normals import _write_normal_deltas
from dsfforza.convert.damage.parts import (
    PART_MIN_AREA,
    PART_SHARE,
    SWINGS,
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
from dsfforza.convert.damage.plan_fields import _body_boxes, _build_host_free_field, _remap_host_free_field
from dsfforza.convert.damage.plan_uv import _PlanUVMixin
from dsfforza.convert.damage.seam_cells import _group_seam_cells, _group_seam_cells_packed, _pack_raw_codes
from dsfforza.convert.damage.seams import _PIN_NEIGHBORS_ARR, _SeamsMixin
from dsfforza.convert.damage.uv import local_materials
from dsfforza.convert.damage.votes import _VotesMixin
from dsfforza.formats import upvh as upvh_mod
from dsfforza.formats.vehicle_mesh import child, payload

__all__ = [
    "POSITION_UNITS",
    "SEAM_REACH",
    "_PIN_NEIGHBORS_ARR",
    "DamageOptions",
    "DamagePlan",
    "_AssignMap",
    "_field_token",
    "_group_seam_cells",
    "_group_seam_cells_packed",
    "_pack_raw_codes",
    "_write_normal_deltas",
]


class DamagePlan(
    _VotesMixin,
    _AssignmentMixin,
    _GeometryMixin,
    _SeamsMixin,
    _MotionMixin,
    _PlanUVMixin,
    _FinishMixin,
    _HierarchyPatchMixin,
    _MirrorsMixin,
):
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
        self._hf_mid_z: float | None = (
            getattr(host_free_layout, "axle_mid_z", None) if host_free_layout is not None else None
        )
        if (
            self._hf_mid_z is None
            and host_free_layout is not None
            and 27 in host_free_layout.wheel_hubs
            and 29 in host_free_layout.wheel_hubs
        ):
            self._hf_mid_z = 0.5 * (host_free_layout.wheel_hubs[27][2] + host_free_layout.wheel_hubs[29][2])
        self._hf_panel_boxes: dict[int, Box] = dict(host_free_layout.panels) if host_free_layout is not None else {}
        if host_free_layout is not None and host_free_layout.windscreen is not None:
            # Expose front windscreen box (role 8) so host-free crush bounds front crumple
            # zones strictly ahead of the rigid windscreen (#1316).
            self._hf_panel_boxes[8] = host_free_layout.windscreen[0]
        if host_free_layout is not None and host_free_layout.wheel_hubs:
            # Expose rigid tyre cylinders (roles 27..30) as exact cylinder AABBs so
            # host-free crush clamps bodywork outside the tyres.
            for w_role, hub in host_free_layout.wheel_hubs.items():
                rad, wid = host_free_layout.front_tyre if w_role in (27, 28) else host_free_layout.rear_tyre
                hw = wid * 0.5
                self._hf_panel_boxes[w_role] = Box(
                    (hub[0] - hw, hub[1] - rad, hub[2] - rad),
                    (hub[0] + hw, hub[1] + rad, hub[2] + rad),
                )
        nonr = child(full, "NONR")
        self._entries = stream, full, exterior, interior
        self.upvh = payload(stream, child(nonr, "UPVH"))
        # The Forza car's box (placed), over its finest body LOD, plus projection boxes for
        # exposed inner geometry (split_exposed, _expose). Computed before _init_host_fields
        # so host-free HostField triangles normalize in the exact same forza_box frame that
        # _forza_norm / _votes_arrays use during assignment.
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
        self._init_host_fields(stream, full, exterior, interior, nonr, host_cache, host_free_layout)
        self.chassis = (0, 0) if (0, 0) in self.panels else min(self.panels)
        self._assign: dict[tuple, dict] = {}
        self._members: dict[tuple, dict] = {}
        self._finest_spans: dict[tuple, dict] = {}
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
        self._inner_core_base_env: object | None = None
        self._inner_core_env_cache: dict[bool, object] = {}
        self._inner_core_mesh_cache: dict[tuple[bool, bool, int], object] = {}
        self._inner_core_emit_cache: dict[tuple, object] = {}

    def _host_free_layout_with_front_struct(self, layout):
        """Restore `Fenders` `front_struct_fh4` triangles into `panel_tris[38]` for
        `_build_host_free_field` so moving undercarriage tubs out of `body` never
        alters `_split_front_structure_tris` or triggers a 12-tri bounding-box fallback
        (e.g. ALF_4C_14, LAM_DiabloGTR_99)."""
        body = getattr(self.car, "body", None)
        if not body or not hasattr(layout, "panel_tris"):
            return layout
        fs_sec = next((s for s in body if s.name == "front_struct_fh4"), None)
        if fs_sec is None:
            return layout
        from dsfforza.convert.fh4.parts import BumperRadiatorSection
        from dsfforza.formats.carbin import pool_arrays

        lods = [sub.lod for s in body for sub in s.subsections if sub.lod > 0]
        if not lods:
            return layout
        finest = min(lods)
        dy, dz = self.place.dy, self.place.dz
        chunks = []
        for sub in fs_sec.subsections:
            if sub.lod != finest or isinstance(sub, BumperRadiatorSection):
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pos = pool_arrays(fs_sec.vertices_for(sub))[0][t_arr]
            placed = np.empty_like(pos, dtype=np.float64)
            placed[:, :, 0] = -pos[:, :, 0]
            placed[:, :, 1] = pos[:, :, 1] + dy
            placed[:, :, 2] = -pos[:, :, 2] + dz
            chunks.append(placed)
        if not chunks:
            return layout
        extra = chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)
        panel_tris = dict(layout.panel_tris)
        base_38 = panel_tris.get(38)
        panel_tris[38] = np.concatenate((base_38, extra), axis=0) if base_38 is not None and len(base_38) else extra
        paint_map = dict(getattr(layout, "panel_tris_paint", None) or {})
        base_paint = paint_map.get(38)
        if base_paint is not None and base_38 is not None and len(base_paint) == len(base_38):
            paint_map[38] = np.concatenate((base_paint, np.zeros(len(extra), dtype=bool)))
        elif base_38 is None or not len(base_38):
            paint_map[38] = np.zeros(len(extra), dtype=bool)
        return replace(layout, panel_tris=panel_tris, panel_tris_paint=paint_map)

    def _init_host_fields(self, stream, full, exterior, interior, nonr, host_cache, host_free_layout) -> None:
        """Initialise panel map and crush/UV1 fields from either Forza layout (host-free) or the donor."""
        if self._host_free_mesh:
            self.panels = host_panels(self.upvh, payload(stream, child(nonr, "MODL")))
            field_layout = self._host_free_layout_with_front_struct(host_free_layout)
            self.full_field = self.ext_field = _build_host_free_field(
                self.panels, field_layout, self.upvh, norm_box=self.forza_box
            )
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

    def _assign_fixed_section(self, section, lod: int, roles, assigned, out: _AssignMap, per_section: dict) -> None:
        pair = assigned or self._first(roles) or self.chassis
        radiator_pair = None
        bumper_rad_cls = None
        if assigned is None and section.name == "front_struct_fh4" and self._first((37,)) is None:
            # In legacy host mode without role 37, keep BumperF radiators on bumperFa (role 35)
            # rather than rigid chassis (38) so they crush with the bumper and never poke through.
            from dsfforza.convert.fh4.parts import BumperRadiatorSection

            bumper_rad_cls = BumperRadiatorSection
            radiator_pair = self._first((35, 38)) or self.chassis
        counts: Counter = Counter()
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            n_t = len(sub.tri_array())
            if not n_t:
                continue
            sub_pair = radiator_pair if bumper_rad_cls is not None and isinstance(sub, bumper_rad_cls) else pair
            out.set_sub_uniform(id(sub), sub_pair, n_t)
            counts[sub_pair] += n_t
        if counts:
            per_section[section.name] = counts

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
                fspans = self.__dict__.setdefault("_finest_spans", {})
                body_span = fspans.get(self._span_key(self.car.body))
                if body_span is not None:
                    fspans[self._span_key(sections)] = body_span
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
                self._assign_fixed_section(section, lod, roles, assigned, out, per_section)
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
                proved_doors: set = set()
                if self._host_free_mesh and door_bones:
                    from dsfforza.convert import fh4_doors

                    proved_roles = {role for bone, role in fh4_doors.ALL_DOOR_ROLES if bone in door_bones}
                    proved_doors = {p for p in found if self.panels[p].role in proved_roles}
                self.swinging = {
                    p for p in found if p in proved_doors or self._partner(p) is None or self._partner(p) in found
                }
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
            span = self._resolve_part_spans(sections, lod, finest, pending, relabelled, rem_swing)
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
                        out[(sid, k)] = pair if pair in inside else inside[0]
                    elif pair in span and not (side and within_span(c, span[pair])):
                        out[(sid, k)] = self.chassis
                    else:
                        out[(sid, k)] = pair
                per_section.setdefault(name, Counter()).update(out[(sid, k)] for sid, k, *_ in picks)
        if mixed_front:
            self._assign_mixed_front(mixed_front, mixed_lamps, lod, sections, out, per_section)
        from dsfforza.convert.damage import side_glass

        side_glass.bind_panes(
            self,
            sections,
            lod,
            pool_cache,
            out,
            per_section,
            finest=finest,
            skip_subs=frozenset(pane_owners),
        )
        side_glass.bind_lid_glass(self, sections, lod, pool_cache, out, per_section)
        # Keep the original body votes for shut lines, door spans and majorities.
        # Apply FH4 FenderSection wings, FixedWingSection (role 124), mirror child-bone
        # splits (40/41), and rigid lid accessories (#1161, #1272, P0 #2B).
        if getattr(self.car, "scene", None) is not None:
            self._apply_fh4_accessories(sections, lod, dy, dz, pool_cache, active_doors, out, per_section)
        self._assign[key] = out
        sub_owner = {id(sub): id(section) for section in sections for sub in section.subsections}
        members = out.members_by_owner(sub_owner)
        self._members[key] = members
        sec_rep = {name: {self.label(p): n for p, n in votes.items()} for name, votes in per_section.items()}
        self.report.setdefault("sections", {})[str(lod)] = sec_rep
        self._assign_cache_put(sections, lod, out, members, sec_rep)
        return out

    @staticmethod
    def _reassign_sub_direct(out: _AssignMap, sub, pair, counts: Counter) -> None:
        """Reassign every triangle of `sub` to `pair` without recording `box_votes`."""
        sid, n = id(sub), len(sub.tri_array())
        if not n:
            return
        previous = out.sub_pairs_ks(sid, n)
        for old, indices in previous.items():
            counts[old] -= len(indices)
            if not counts[old]:
                del counts[old]
        if sid not in out._uniform and sid not in out._arrays:
            for k in range(n):
                out._extra.pop((sid, k), None)
        out.set_sub_uniform(sid, pair, n)
        counts[pair] += n

    @staticmethod
    def _reassign_sub_by_ids(
        out: _AssignMap, sub, pair_ids: np.ndarray, pair_table: list[tuple], counts: Counter
    ) -> None:
        """Reassign per-triangle pairs on `sub` without recording `box_votes`."""
        sid, n = id(sub), len(pair_ids)
        if not n:
            return
        previous = out.sub_pairs_ks(sid, n)
        for old, indices in previous.items():
            counts[old] -= len(indices)
            if not counts[old]:
                del counts[old]
        if sid not in out._uniform and sid not in out._arrays:
            for k in range(n):
                out._extra.pop((sid, k), None)
        first = int(pair_ids[0])
        if (pair_ids == first).all():
            out.set_sub_uniform(sid, pair_table[first], n)
            counts[pair_table[first]] += n
        else:
            out.set_sub_array(sid, pair_ids, pair_table)
            for pid, pr in enumerate(pair_table):
                cnt = int((pair_ids == pid).sum())
                if cnt:
                    counts[pr] += cnt

    def _assign_fh4_fender_sub(
        self,
        section,
        sub,
        dy: float,
        dz: float,
        pool_cache: dict,
        wing_l,
        wing_r,
        mid_z: float,
        out: _AssignMap,
        counts: Counter,
    ) -> None:
        t_arr = sub.tri_array()
        n_t = len(t_arr)
        if not n_t:
            return
        _, cached = self._get_placed_pool(section, sub, pool_cache, dy, dz)
        placed_arr = cached[1]
        comps = part_components_arrays(t_arr, len(placed_arr))
        by_comp: dict[int, list[int]] = defaultdict(list)
        for ti, cid in enumerate(comps):
            by_comp[cid].append(ti)
        cur_ks = out.sub_pairs_ks(id(sub), n_t)
        pair_table: list[tuple] = []
        pmap: dict[tuple, int] = {}

        def _pid(pr: tuple) -> int:
            pid = pmap.get(pr)
            if pid is None:
                pid = len(pair_table)
                pmap[pr] = pid
                pair_table.append(pr)
            return pid

        pair_ids = np.zeros(n_t, dtype=np.int16)
        for pr, ks in cur_ks.items():
            pair_ids[ks] = _pid(pr)
        changed = False
        from dsfforza.convert.damage.hierarchy_gen import fender_wing_role

        for idxs in by_comp.values():
            c_pts = placed_arr[t_arr[idxs]].reshape(-1, 3)
            c_box = Box(
                (float(c_pts[:, 0].min()), float(c_pts[:, 1].min()), float(c_pts[:, 2].min())),
                (float(c_pts[:, 0].max()), float(c_pts[:, 1].max()), float(c_pts[:, 2].max())),
            )
            f_role = fender_wing_role(c_box, mid_z)
            if f_role == 33:
                target = wing_l
            elif f_role == 34:
                target = wing_r
            else:
                target = self.chassis
            if target is not None:
                tid = _pid(target)
                idx_arr = np.asarray(idxs, dtype=np.intp)
                if not (pair_ids[idx_arr] == tid).all():
                    pair_ids[idx_arr] = tid
                    changed = True
        if changed:
            self._reassign_sub_by_ids(out, sub, pair_ids, pair_table, counts)

    def _chassis_spoiler_pair(self) -> tuple | None:
        """Return the role-124 panel pair eligible for a chassis-mounted fixed rear wing.

        In host-free mode hierarchy_gen emits unhinged role 124 directly under chassis (38).
        In legacy host mode, verify the donor's role-124 record is unhinged (hinge < 0) and
        parented under chassis (38) so a chassis-mounted wing never binds to a boot-mounted
        or hinged donor spoiler.
        """
        pair = self._first((124,))
        if pair is None or self._host_free_mesh:
            return pair
        panel = self.panels.get(pair)
        raw = getattr(self, "upvh", None)
        if panel is None or not isinstance(raw, (bytes, bytearray, memoryview)):
            return None
        try:
            h = upvh_mod.parse(bytes(raw))
        except ValueError:
            return None
        parents = upvh_mod.parents(h)
        recs = getattr(panel, "records", None) or ()
        if not recs:
            return None
        for rec in recs:
            idx = getattr(rec, "index", None)
            if not isinstance(idx, int) or not 0 <= idx < len(h.records):
                return None
            r = h.records[idx]
            par = h.records[parents[idx]].role if parents[idx] is not None else -1
            if r.hinge >= 0 or par != 38:
                return None
        return pair

    def _apply_fh4_accessories(
        self,
        sections,
        lod: int,
        dy: float,
        dz: float,
        pool_cache: dict,
        active_doors: dict,
        out: _AssignMap,
        per_section: dict,
    ) -> None:
        from dsfforza.convert import fh4, fh4_doors, fh4_glass
        from dsfforza.convert.fh4.lids import FixedWingSection
        from dsfforza.convert.fh4.parts import FenderSection

        wing_l = p if (p := self._first((33,))) in self.swinging else None
        wing_r = p if (p := self._first((34,))) in self.swinging else None
        hf_mid = getattr(self, "_hf_mid_z", None)
        mid_z = (
            hf_mid
            if isinstance(hf_mid, (int, float))
            else (self.forza_box.centre[2] if getattr(self, "forza_box", None) is not None else 0.0)
        )
        pair_124 = self._chassis_spoiler_pair()
        door_map = active_doors
        if not door_map and (db := getattr(getattr(self.car, "scene", None), "door_bones", ())):
            door_map = fh4_doors.swinging_doors(self, db)
        mirror_pairs = {
            bone: self._first((role,)) or door_map.get(fh4_doors.MIRROR_FALLBACK_DOOR[bone])
            for bone, role in fh4_doors.MIRROR_BONE_ROLES
        }
        sub_sec: dict[int, str] = {}
        for section in sections:
            sname = section.name
            counts = per_section.get(sname)
            for sub in section.subsections:
                if sub.lod != lod:
                    continue
                sub_sec[id(sub)] = sname
                if counts is None:
                    continue
                if isinstance(sub, FenderSection):
                    self._assign_fh4_fender_sub(section, sub, dy, dz, pool_cache, wing_l, wing_r, mid_z, out, counts)
                elif isinstance(sub, FixedWingSection) and pair_124 is not None:
                    self._reassign_sub_direct(out, sub, pair_124, counts)
                elif (
                    isinstance(sub, fh4_glass.DoorSection)
                    and sname not in ("mirrorL", "mirrorR")
                    and (mpair := mirror_pairs.get(sub.origin.bone)) is not None
                ):
                    out.reassign_sub(sub, mpair, counts)
        for sub, role in fh4.lid_accessories(self.car.body, sections, lod):
            if (pair := self._first((role,))) is not None:
                sec_name = sub_sec.get(id(sub), "body")
                if sec_name in per_section:
                    out.reassign_sub(sub, pair, per_section[sec_name])

    def _span_key(self, sections) -> tuple:
        return (_field_token(self.full_field), tuple(id(s) for s in sections))

    def _resolve_part_spans(self, sections, lod: int, finest: int, pending: list, relabelled: list, rem_swing: set):
        """Measure part_spans at the finest LOD and reuse those physical spans at coarser LODs (#1389)."""
        items = [(t, a, c, lab) for (_, t, a, c, _), lab in zip(pending, relabelled)]
        fspans = self.__dict__.setdefault("_finest_spans", {})
        skey = self._span_key(sections)
        if lod == finest:
            span = part_spans(items, rem_swing)
            fspans[skey] = dict(span)
            return span
        return part_spans(items, rem_swing, ref=fspans.get(skey))

    def label(self, pair) -> str:
        p = self.panels.get(pair)
        return f"{pair[0]},{pair[1]} {role_name(p.role) if p else '?'}"

    @staticmethod
    def _weighted_disp_uniform(
        f_disp: np.ndarray, gvals: np.ndarray, d2: np.ndarray, idxs: np.ndarray, scale, *, flip: bool
    ) -> tuple[list, list, list]:
        """Vectorized _weighted_disp for uniform hit count m per point, exact summation order."""
        out = DamagePlan._weighted_disp_uniform_arr(f_disp, gvals, d2, idxs, scale, flip=flip)
        return out[:, 0].tolist(), out[:, 1].tolist(), out[:, 2].tolist()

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
