"""FH4 printed instrument markings and live vector-font gear/speed displays on DSF's Volt digital dial path.

Static markings use the first flat-backed image under a separate reading layer,
cross-checked against the shipped capture. Live gear islands composite literal
XAML layers and FH4's decoded `.vfont` glyphs (DG2_LCD, Moire, DG4_PF_Ronda_Seven,
DG5_QuartzMS) via the disassembled VS (0x5b0fbc0) and Loop-Blinn/linear PS
(0x56c9970) onto a 7-cell R,1-6 column with disjoint 4x4 BC3 block rows for DSF's
gear channel (6, 0). Live right-aligned `{Binding Speed}` islands slice strictly
planar meshes along `.vfont`-derived (optionally slanted) digit parallelograms
onto DSF's 11-cell `SPEED_DIGITS` (2, 0..2) or `KMH_DIGITS` (3, 0..2) channels
with the complement on `STATIC` (5, 0). Neither path copies capture pixels. See
research/fh4-digital-gauges.md.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import digital_dash
from dsfforza.convert.damage.parts import part_components_arrays
from dsfforza.convert.fh4_gauges.backing import (
    _BackingSectionPool,
    _clip_backing_faces,
    _pool_positions,
    _split_tjunctions_single_pass,
)
from dsfforza.convert.fh4_gauges.canvas import _font_overhang_em, _image_resolved_dims
from dsfforza.convert.fh4_gauges.digits import (
    _analog_gear_island,
    _bind_composite,
    _bind_speed,
    _blit_gear_column,
    _CompositeCandidate,
    _CompositeIsland,
    _gear_island,
    _GearCutout,
    _GearIsland,
    _pack_composite_nontach,
    _pack_speed_comp,
    _probe_composite_island,
    _slice_composite_island,
    _slice_speed_island,
    _speed_island,
    _SpeedIsland,
    _StaticIsland,
    _valid_dsf_gearbox,
)
from dsfforza.convert.fh4_gauges.geometry import (
    _BACKING_SLAB_DEPTH,
    _DSF_QUANT_PAIR,
    _backing_camera_eyes,
    _bary_poly_area,
    _clip_poly_halfplane,
    _GeomPointRegistry,
    _locate_island,
    _poly_area_2d,
    _quad_backing_slabs,
    _split_bary_poly,
    _strip_moved_faces,
)
from dsfforza.convert.fh4_gauges.needle import (
    _NEEDLE_SOURCES,
    _bind_needle_face,
    _build_needle_dict,
    _find_speed_needle_island,
    _find_tach_needle_island,
    _NeedleIsland,
    _occupied_boxes,
    _parse_analog_speed,
    _parse_tach_needle,
)
from dsfforza.convert.fh4_gauges.resources import (
    _GEAR_MAX_CELL_PX,
    _MPH_PER_MS,
    _PAGE,
    _RENDER_VFONTS,
    _SIZE,
    _SPEED_SLOTS,
    _UI,
    _X,
    _composite_dx11_image,
    _Font,
    _Glyph,
    _glyph_contour_xy,
    _load_dg_fonts,
    _swatch,
    _valid_image_stretch,
    _vfont_coverage,
    _vfont_glyph_xy,
    panel,
    read_vfont,
)
from dsfforza.convert.fh4_gauges.storyboards import _parse_analog_gear, _parse_tach_plan, _sum_curves
from dsfforza.convert.fh4_gauges.tach import _bind_tach, _pack_tach_group, _tach_island, _TachGroup
from dsfforza.formats import carbin

__all__ = [
    "_BACKING_SLAB_DEPTH",
    "_DSF_QUANT_PAIR",
    "_GEAR_MAX_CELL_PX",
    "_UI",
    "_X",
    "Panel",
    "_BackingSectionPool",
    "_Font",
    "_GearIsland",
    "_GeomPointRegistry",
    "_Glyph",
    "_StaticIsland",
    "_backing_camera_eyes",
    "_bary_poly_area",
    "_blit_gear_column",
    "_clip_backing_faces",
    "_clip_poly_halfplane",
    "_composite_dx11_image",
    "_font_overhang_em",
    "_glyph_contour_xy",
    "_image_resolved_dims",
    "_pack_speed_comp",
    "_parse_analog_speed",
    "_parse_tach_needle",
    "_parse_tach_plan",
    "_poly_area_2d",
    "_pool_positions",
    "_quad_backing_slabs",
    "_slice_speed_island",
    "_split_bary_poly",
    "_split_tjunctions_single_pass",
    "_sum_curves",
    "_swatch",
    "_valid_image_stretch",
    "_vfont_coverage",
    "_vfont_glyph_xy",
    "find",
    "panel",
    "read_vfont",
]


def _tach_reserved_y(static_hit, speed_hit, speed_needle_hit, tach_needle_hit, composites: tuple = ()) -> int:
    reserved_y = 0
    if static_hit is not None:
        reserved_y = max(reserved_y, ((static_hit.pixels.shape[0] + 3) // 4) * 4)
    if speed_hit is not None:
        reserved_y = max(reserved_y, ((speed_hit.comp_dst_y + speed_hit.comp_pixels.shape[0] + 3) // 4) * 4)
    for nhit in (speed_needle_hit, tach_needle_hit):
        if nhit is not None and not nhit.shared_island:
            reserved_y = max(reserved_y, ((nhit.dst_y + nhit.pixels.shape[0] + 3) // 4) * 4)
    for comp in composites:
        if comp.tach_range is None:
            reserved_y = max(reserved_y, ((comp.comp_dst_y + comp.comp_pixels.shape[0] + 3) // 4) * 4)
    return reserved_y


def _materialize_tach_composites(
    comp_cands: list[_CompositeCandidate],
    tach_group: _TachGroup,
    right_limit: int,
) -> tuple[list[_CompositeIsland], int]:
    cur_x = right_limit
    built: list[_CompositeIsland] = []
    for cand, (rng, b_tile) in zip(comp_cands, tach_group.extra_placements, strict=True):
        if cand.gear is not None:
            cur_x -= cand.gear.col_w
            cand.gear.col_x = cur_x
        if cand.speed is not None:
            for col in cand.speed.columns:
                cur_x -= col.col_w
                col.col_x = cur_x
        section, sub, selected, xy, sel_tris = cand.item
        used = np.unique(sel_tris)
        ox, oy = cand.crop_s[0], cand.crop_s[1]
        uv_norm = np.column_stack(
            (
                (xy[used, 0] * cand.comp_scale - ox + b_tile.dst_x) / _SIZE,
                (xy[used, 1] * cand.comp_scale - oy + b_tile.dst_y) / _SIZE,
            )
        )
        needles = tuple(
            _NeedleIsland(
                family=plan.family,
                section=section,
                subsection=sub,
                selected=selected,
                orig_xy=xy[used],
                uv=uv_norm,
                scale=cand.comp_scale,
                pixels=cand.comp_pixels,
                dst_x=b_tile.dst_x,
                dst_y=b_tile.dst_y,
                max_value=plan.max_value,
                a0=plan.a0,
                a1=plan.a1,
                pivot_canvas=piv,
                rt_corners=rt_corners,
                needle_rgba=rgba,
                target_name=plan.target_name,
                swept_radius=radius,
                shared_island=True,
            )
            for plan, piv, radius, rt_corners, rgba in cand.needle_specs
        )
        built.append(
            _CompositeIsland(
                section=section,
                subsection=sub,
                selected=selected,
                orig_xy=xy[used],
                comp_scale=cand.comp_scale,
                comp_ox=ox,
                comp_oy=oy,
                comp_pixels=cand.comp_pixels,
                comp_dst_x=b_tile.dst_x,
                comp_dst_y=b_tile.dst_y,
                comp_padded=True,
                gear=cand.gear,
                speed=cand.speed,
                needles=needles,
                tach_range=rng,
            )
        )
    return built, cur_x


def _collect_tach_composites(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed_rem: list,
    tach_plan,
    *,
    analog_gear,
    needle_plans: dict,
    allow_gear: bool,
    allow_speed: bool,
    max_scale: float,
) -> list[_CompositeCandidate]:
    comp_cands: list[_CompositeCandidate] = []
    has_speed = not allow_speed
    used_needle_families: set[str] = set()
    for item in unclaimed_rem:
        cand = _probe_composite_island(
            page,
            resolve,
            fonts,
            all_fonts,
            item,
            analog_gear=analog_gear,
            needle_plans={k: v for k, v in needle_plans.items() if v.family not in used_needle_families},
            tach_plan=tach_plan,
            allow_gear=allow_gear,
            allow_speed=not has_speed,
            max_scale=max_scale,
        )
        if cand is None or (
            not cand.tach_layers and cand.gear is None and cand.speed is None and not cand.needle_specs
        ):
            continue
        if cand.speed is not None:
            has_speed = True
        for plan, *_ in cand.needle_specs:
            used_needle_families.add(plan.family)
        comp_cands.append(cand)
    return comp_cands


def _tach_comps_col_need(
    tach_comps: list[_CompositeCandidate], occ: list[tuple[int, int, int, int]], cur_right: int
) -> tuple[list[_CompositeCandidate], int]:
    col_need = sum(
        (c.gear.col_w if c.gear is not None else 0)
        + (sum(col.col_w for col in c.speed.columns) if c.speed is not None else 0)
        for c in tach_comps
    )
    if col_need > 0 and cur_right - col_need < max((ox1 for _, _, ox1, _ in occ), default=0):
        return [], 0
    return tach_comps, col_need


def _pack_tach_group_with_composites(
    matched: list,
    tach_comps: list[_CompositeCandidate],
    extra_nontach_built: list[_CompositeIsland],
    occ: list[tuple[int, int, int, int]],
    cur_right: int,
    max_rpm: int,
    *,
    static_hit,
    speed_hit,
    speed_needle_hit,
    tach_needle_hit,
    composites: tuple,
    right_limit: int,
    reserved_y: int,
) -> tuple[_TachGroup | None, list[_CompositeIsland]] | None:
    tach_comps, col_need = _tach_comps_col_need(tach_comps, occ, cur_right)
    if not matched and not tach_comps:
        return (None, extra_nontach_built) if extra_nontach_built else None
    eff_reserved_y = _tach_reserved_y(
        static_hit, speed_hit, speed_needle_hit, tach_needle_hit, (*composites, *extra_nontach_built)
    )
    group = _pack_tach_group(
        matched,
        max_rpm,
        right_limit=cur_right - col_need,
        reserved_y=eff_reserved_y,
        extra_layers=[c.tach_layers for c in tach_comps if c.tach_layers is not None],
        extra_bases=[(c.comp_scale, c.crop_s[0], c.crop_s[1], c.comp_pixels) for c in tach_comps],
    )
    if group is not None:
        built_comps, _ = _materialize_tach_composites(tach_comps, group, cur_right)
        return group, [*extra_nontach_built, *built_comps]
    if matched and (tach_comps or extra_nontach_built):
        # Never let a composite tach candidate drop standalone shift-light LEDs.
        std_group = _pack_tach_group(matched, max_rpm, right_limit=right_limit, reserved_y=reserved_y)
        if std_group is not None:
            return std_group, []
    return None


def _find_tach_group(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed,
    static_hit,
    speed_hit,
    speed_needle_hit,
    tach_needle_hit,
    right_limit,
    *,
    composites: tuple = (),
    analog_gear=None,
    needle_plans: dict | None = None,
    allow_gear: bool = True,
    allow_speed: bool = True,
) -> tuple[_TachGroup | None, list[_CompositeIsland]]:
    tach_plan = _parse_tach_plan(page)
    if tach_plan is None or not unclaimed:
        return None, []
    reserved_y = _tach_reserved_y(static_hit, speed_hit, speed_needle_hit, tach_needle_hit, composites)
    n_plans = needle_plans or {}
    for max_scale in (1.0, 0.5):
        matched = []
        rem = []
        for item in unclaimed:
            _, _, _, xy, sel_tris = item
            tdata = _tach_island(page, resolve, fonts, all_fonts, tach_plan, xy, sel_tris, max_scale=max_scale)
            if tdata is not None:
                matched.append((item, tdata))
            else:
                rem.append(item)
        comp_cands = _collect_tach_composites(
            page,
            resolve,
            fonts,
            all_fonts,
            rem,
            tach_plan,
            analog_gear=analog_gear,
            needle_plans=n_plans,
            allow_gear=allow_gear,
            allow_speed=allow_speed,
            max_scale=max_scale,
        )
        if not matched and not comp_cands:
            return None, []
        tach_comps = [c for c in comp_cands if c.tach_layers]
        nontach_comps = [c for c in comp_cands if not c.tach_layers]
        extra_nontach_built: list[_CompositeIsland] = []
        cur_right = right_limit
        occ = _occupied_boxes(static_hit, speed_hit, speed_needle_hit, composites=composites)
        if tach_needle_hit is not None and not tach_needle_hit.shared_island:
            nh, nw = tach_needle_hit.pixels.shape[:2]
            occ.append(
                (
                    tach_needle_hit.dst_x,
                    tach_needle_hit.dst_y,
                    tach_needle_hit.dst_x + ((nw + 3) // 4) * 4,
                    tach_needle_hit.dst_y + ((nh + 3) // 4) * 4,
                )
            )
        for nc in nontach_comps:
            placed = _pack_composite_nontach(nc, occ, cur_right)
            if placed is not None:
                n_isl, cur_right = placed
                extra_nontach_built.append(n_isl)
                ch, cw = n_isl.comp_pixels.shape[:2]
                occ.append((n_isl.comp_dst_x, n_isl.comp_dst_y, n_isl.comp_dst_x + cw, n_isl.comp_dst_y + ch))
        packed = _pack_tach_group_with_composites(
            matched,
            tach_comps,
            extra_nontach_built,
            occ,
            cur_right,
            tach_plan.max_rpm,
            static_hit=static_hit,
            speed_hit=speed_hit,
            speed_needle_hit=speed_needle_hit,
            tach_needle_hit=tach_needle_hit,
            composites=composites,
            right_limit=right_limit,
            reserved_y=reserved_y,
        )
        if packed is not None:
            return packed
    return None, []


@dataclass
class Panel:
    static: _StaticIsland | None = None
    gears: tuple[_GearIsland, ...] = ()
    speed: _SpeedIsland | None = None
    speed_needle: _NeedleIsland | None = None
    tach_needle: _NeedleIsland | None = None
    tach: _TachGroup | None = None
    composites: tuple[_CompositeIsland, ...] = ()

    @property
    def gear(self) -> _GearIsland | _GearCutout | None:
        if self.gears:
            return self.gears[0]
        for comp in self.composites:
            if comp.gear is not None:
                return comp.gear
        return None

    @property
    def image(self) -> str | None:
        return self.static.image if self.static is not None else None

    def provides(self, static_sections: dict[str, carbin.Section]) -> tuple[str, ...]:
        """Return live digital-digit gauge readouts this panel provides (checked before VO3D p605 patching)."""
        if self.speed is not None:
            section = static_sections.get(self.speed.section)
            if (
                section is not None
                and any(getattr(sub, "_source_sub", sub) is self.speed.subsection for sub in section.subsections)
                and _slice_speed_island(section, self.speed) is not None
            ):
                return ("speed",)
        for comp in self.composites:
            if comp.speed is None:
                continue
            section = static_sections.get(comp.section)
            if (
                section is not None
                and any(getattr(sub, "_source_sub", sub) is comp.subsection for sub in section.subsections)
                and _slice_composite_island(section, comp) is not None
            ):
                return ("speed",)
        return ()

    def bind_gauges(self, fit) -> None:
        """Bind any live 2D AnalogSpeed/Tach needles into `fit.gauges` / `fit.calibration` via `dash_needles`."""
        from dsfforza.convert.cockpit.displays import dash_needles

        for isl in (self.speed_needle, self.tach_needle):
            if isl is None or isl.family in fit.gauges:
                continue
            section = fit.static.get(isl.section)
            if section is None:
                continue
            needle_dict = _build_needle_dict(section, isl, fit.eye)
            if needle_dict is None:
                continue
            (g, cal) = dash_needles(SimpleNamespace(needles=[needle_dict]), section.version)[0]
            cal.source = _NEEDLE_SOURCES[isl.family]
            fit.gauges[isl.family] = g
            fit.calibration[isl.family] = cal

    @staticmethod
    def _needle_active(fit, isl: _NeedleIsland | None) -> bool:
        if isl is None or isl.family in getattr(fit, "unturned", ()):
            return False
        return (
            isl.family in fit.gauges
            and getattr(fit.calibration.get(isl.family), "source", None) == _NEEDLE_SOURCES[isl.family]
        )

    def bind(self, fit, sections, *, vo3d_data: bytes | None = None, place=None):
        """Move only surviving faces of verified islands to the digital draw."""
        valid_gearbox = _valid_dsf_gearbox(vo3d_data)
        active_gears = self.gears if (self.gears and valid_gearbox) else ()
        active_speed_needle = self.speed_needle if self._needle_active(fit, self.speed_needle) else None
        active_tach_needle = self.tach_needle if self._needle_active(fit, self.tach_needle) else None
        active_needle_families = frozenset(n.family for n in (active_speed_needle, active_tach_needle) if n is not None)
        islands: list[_StaticIsland | _GearIsland] = [
            *([self.static] if self.static is not None else []),
            *active_gears,
        ]
        if (
            not islands
            and self.speed is None
            and active_speed_needle is None
            and active_tach_needle is None
            and self.tach is None
            and not self.composites
        ):
            return fit
        rgba = np.full((_SIZE, _SIZE, 4), 255, np.uint8)
        quads: list = []
        removed: dict[tuple[int, int], np.ndarray] = {}
        static_tris, gear_tris, bound_gears = _bind_simple_islands(sections, islands, rgba, quads, removed)
        speed_tris = _bind_speed(sections, self.speed, rgba, quads, removed) if self.speed is not None else 0
        plan_needles: list[dict] = []
        bound_needles: dict[str, tuple[_NeedleIsland, int]] = {}
        _bind_standalone_needles(
            sections,
            (active_speed_needle, active_tach_needle),
            rgba,
            quads,
            removed,
            fit.eye,
            plan_needles,
            bound_needles,
        )
        comp_static_tris, c_gear_tris, c_speed_tris, comp_tach_tris, comp_tach_islands, comp_speed_src = (
            _bind_all_composites(
                sections,
                self.composites,
                rgba,
                quads,
                removed,
                valid_gearbox=valid_gearbox,
                active_needle_families=active_needle_families,
                eye=fit.eye,
                bound_gears=bound_gears,
                plan_needles=plan_needles,
                bound_needles=bound_needles,
            )
        )
        gear_tris += c_gear_tris
        speed_tris += c_speed_tris
        speed_report_src = comp_speed_src if comp_speed_src is not None else self.speed
        needle_tris = sum(nt for n_isl, nt in bound_needles.values() if not n_isl.shared_island)
        tach_tris, bound_tach_islands, tach_tracks, tach_layers = (
            _bind_tach(sections, self.tach, rgba, quads, removed, extra_active=bool(comp_tach_tris))
            if self.tach is not None
            else (0, 0, [], [])
        )
        tach_tris += comp_tach_tris
        bound_tach_islands += comp_tach_islands
        if not quads:
            return fit
        _strip_moved_faces(sections, removed)
        _clip_backing_faces(sections, quads, fit, vo3d_data=vo3d_data, place=place)
        plan = digital_dash.DigitalPlan(
            _SIZE,
            _SIZE,
            bytearray(rgba.tobytes()),
            quads,
            needles=plan_needles,
            tracks=tach_tracks,
            layers=tach_layers,
        )
        report = _build_report(
            self.static,
            bound_gears,
            speed_report_src,
            bound_needles,
            self.tach,
            static_tris,
            gear_tris,
            speed_tris,
            tach_tris,
            bound_tach_islands,
            comp_static_tris=comp_static_tris,
        )
        return replace(
            fit,
            digital_plan=plan,
            digital_displays=report,
            digital=fit.digital + static_tris + comp_static_tris + gear_tris + speed_tris + needle_tris + tach_tris,
        )


def _bind_simple_islands(
    sections: list,
    islands: list[_StaticIsland | _GearIsland],
    rgba: np.ndarray,
    quads: list,
    removed: dict[tuple[int, int], np.ndarray],
) -> tuple[int, int, list[tuple[_GearIsland | _GearCutout, int]]]:
    static_tris = gear_tris = 0
    bound_gears: list[tuple[_GearIsland | _GearCutout, int]] = []
    for isl in islands:
        found = _locate_island(sections, isl)
        if found is None:
            continue
        si, ui = found
        section = sections[si]
        sub = section.subsections[ui]
        indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
        vertices = np.unique(indices[isl.selected])
        visible = np.asarray(sub.indices).reshape(-1, 3)
        keep = np.isin(visible[:, 0], vertices)
        if not keep.any():
            continue
        prev = removed.get((si, ui))
        removed[si, ui] = keep if prev is None else (prev | keep)
        chosen = visible[keep]
        used, local = np.unique(chosen, return_inverse=True)
        corners = [section.lod0_vertices[i].position for i in used]
        slot = digital_dash.STATIC if isinstance(isl, _StaticIsland) else digital_dash.GEAR
        quads.append(
            digital_dash.Quad(
                corners,
                isl.uv[np.searchsorted(vertices, used)],
                slot,
                local.reshape(-1, 3).tolist(),
                single_sided=True,
            )
        )
        if isinstance(isl, _StaticIsland):
            h, w = isl.pixels.shape[:2]
            rgba[:h, :w, :3] = isl.pixels
            static_tris += len(chosen)
        else:
            _blit_gear_column(rgba, isl)
            gear_tris += len(chosen)
            bound_gears.append((isl, len(chosen)))
    return static_tris, gear_tris, bound_gears


def _bind_standalone_needles(
    sections: list,
    needles: tuple[_NeedleIsland | None, ...],
    rgba: np.ndarray,
    quads: list,
    removed: dict[tuple[int, int], np.ndarray],
    eye: tuple,
    plan_needles: list[dict],
    bound_needles: dict[str, tuple[_NeedleIsland, int]],
) -> None:
    for active_needle in needles:
        if active_needle is None or active_needle.shared_island:
            continue
        ntris, nsec = _bind_needle_face(sections, active_needle, rgba, quads, removed)
        if ntris and nsec is not None:
            built = _build_needle_dict(nsec, active_needle, eye)
            if built is not None:
                plan_needles.append(built)
            bound_needles[active_needle.family] = (active_needle, ntris)


def _bind_all_composites(
    sections: list,
    composites: tuple[_CompositeIsland, ...],
    rgba: np.ndarray,
    quads: list,
    removed: dict[tuple[int, int], np.ndarray],
    *,
    valid_gearbox: bool,
    active_needle_families: frozenset[str],
    eye: tuple,
    bound_gears: list[tuple[_GearIsland | _GearCutout, int]],
    plan_needles: list[dict],
    bound_needles: dict[str, tuple[_NeedleIsland, int]],
) -> tuple[int, int, int, int, int, _CompositeIsland | None]:
    comp_static = comp_gear = comp_speed = comp_tach = comp_tach_islands = 0
    speed_src: _CompositeIsland | None = None
    for comp in composites:
        ct, gt, st_n, tt, c_needles = _bind_composite(
            sections,
            comp,
            rgba,
            quads,
            removed,
            include_gear=valid_gearbox,
            active_needle_families=active_needle_families,
            eye=eye,
        )
        comp_static += ct
        if gt and comp.gear is not None:
            comp_gear += gt
            bound_gears.append((comp.gear, gt))
        if st_n and comp.speed is not None:
            comp_speed += st_n
            speed_src = comp
        if tt:
            comp_tach += tt
            comp_tach_islands += 1
        for n_isl, n_dict, n_tris in c_needles:
            plan_needles.append(n_dict)
            bound_needles[n_isl.family] = (n_isl, n_tris)
    return comp_static, comp_gear, comp_speed, comp_tach, comp_tach_islands, speed_src


def _build_report(
    static: _StaticIsland | None,
    bound_gears: list[tuple[_GearIsland | _GearCutout, int]],
    speed: _SpeedIsland | _CompositeIsland | None,
    bound_needles: dict[str, tuple[_NeedleIsland, int]],
    tach: _TachGroup | None,
    static_tris: int,
    gear_tris: int,
    speed_tris: int,
    tach_tris: int,
    bound_tach_islands: int,
    *,
    comp_static_tris: int = 0,
) -> dict:
    parts = []
    provides: list[str] = []
    needle_tris = sum(nt for n_isl, nt in bound_needles.values() if not n_isl.shared_island)
    report: dict = {
        "triangles": static_tris + comp_static_tris + gear_tris + speed_tris + needle_tris + tach_tris,
        "provides": provides,
    }
    if static_tris and static is not None:
        parts.append("FH4 static markings")
        report["image"] = static.image
    if gear_tris and bound_gears:
        first = bound_gears[0][0]
        parts.append(f"FH4 {first.font} live gear")
        report["gear"] = len(bound_gears)
        report["gear_island"] = {"font": first.font, "scale": round(first.scale, 5), "triangles": gear_tris}
        if len(bound_gears) > 1:
            report["gear_islands"] = [
                {"font": g.font, "scale": round(g.scale, 5), "triangles": nt} for g, nt in bound_gears
            ]
    if speed_tris and speed is not None:
        sp = speed.speed if isinstance(speed, _CompositeIsland) else speed
        if sp is not None:
            units = "mph" if sp.use_mph else "kmh"
            parts.append(f"FH4 {sp.font} live speed ({units})")
            report["speed"] = _SPEED_SLOTS
            provides.append("speed")
            report["speed_island"] = {
                "font": sp.font,
                "units": units,
                "scale": speed.comp_scale,
                "digit_scale": round(sp.digit_scale, 5),
                "slant_em": round(sp.slant_em, 5),
                "triangles": speed_tris,
            }
    needles: list[str] = []
    if "speed" in bound_needles:
        speed_needle, sn_tris = bound_needles["speed"]
        parts.append("FH4 AnalogSpeed live needle")
        needles.append("speed")
        if "speed" not in provides:
            provides.append("speed")
        report["speed_needle_island"] = {
            "target": speed_needle.target_name,
            "scale": speed_needle.scale,
            "max_speed_mph": round(speed_needle.max_speed_ms * _MPH_PER_MS, 2),
            "sweep_deg": round(speed_needle.a1 - speed_needle.a0, 2),
            "triangles": sn_tris,
        }
    if "tach" in bound_needles:
        tach_needle, tn_tris = bound_needles["tach"]
        parts.append("FH4 Tach live needle")
        needles.append("tach")
        if "tach" not in provides:
            provides.append("tach")
        report["tach_needle_island"] = {
            "target": tach_needle.target_name,
            "scale": tach_needle.scale,
            "max_rpm": tach_needle.max_rpm,
            "sweep_deg": round(tach_needle.a1 - tach_needle.a0, 2),
            "triangles": tn_tris,
        }
    if needles:
        report["needles"] = needles
    if tach_tris and tach is not None:
        parts.append("FH4 live tach LEDs")
        report["tach_layers"] = len(tach.layers)
        report["tach_islands"] = {
            "islands": bound_tach_islands,
            "layers": len(tach.layers),
            "max_rpm": tach.max_rpm,
            "triangles": tach_tris,
        }
    report["source"] = " + ".join(parts)
    return report


def _find_speed_island(page, resolve, fonts, all_fonts, unclaimed, static_hit, right_limit) -> _SpeedIsland | None:
    if not fonts:
        return None
    speed_hit: _SpeedIsland | None = None
    for section, sub, selected, xy, sel_tris in unclaimed:
        sdata = _speed_island(
            page,
            resolve,
            fonts,
            all_fonts,
            xy,
            sel_tris,
            section=section,
            sub=sub,
            selected=selected,
            static_hit=static_hit,
            right_limit=right_limit,
        )
        if sdata is not None:
            if speed_hit is not None:
                return None
            speed_hit = sdata
    return speed_hit


def _pack_gear_islands(matched: list, other: list, min_x: int) -> tuple[list[_GearIsland], list]:
    right_x = _SIZE
    hits: list[_GearIsland] = []
    remaining = list(other)
    for item, gdata in matched:
        section, sub, selected, xy, sel_tris = item
        font_family, scale, (ox, oy, col_w), cells, tiles = gdata
        col_x = right_x - col_w
        if col_x < min_x:
            remaining.append(item)
            continue
        used = np.unique(sel_tris)
        g_uv = np.column_stack(((xy[used, 0] * scale - ox + col_x) / _SIZE, (xy[used, 1] * scale - oy) / _SIZE))
        hits.append(_GearIsland(section, sub, selected, g_uv, col_x, col_w, scale, cells, tiles, font_family))
        right_x = col_x
    return hits, remaining


def _find_analog_gear_islands(page, resolve, fonts, all_fonts, unclaimed, static_hit) -> tuple[list[_GearIsland], list]:
    analog_gear = _parse_analog_gear(page)
    if analog_gear is None:
        return [], unclaimed
    min_x = static_hit.pixels.shape[1] if static_hit is not None else 0
    matched = []
    other = []
    for item in unclaimed:
        _, _, _, xy, sel_tris = item
        gdata = _analog_gear_island(page, resolve, fonts, all_fonts, analog_gear, xy, sel_tris)
        if gdata is None:
            other.append(item)
        else:
            matched.append((item, gdata))
    if not matched:
        return [], unclaimed
    # If multiple AnalogGear islands exceed available atlas width at 1.0, downscale to 0.5 so all fit.
    if sum(gdata[2][2] for _, gdata in matched) > _SIZE - min_x:
        rescaled = []
        for item, gdata in matched:
            _, _, _, xy, sel_tris = item
            alt = _analog_gear_island(page, resolve, fonts, all_fonts, analog_gear, xy, sel_tris, max_scale=0.5)
            rescaled.append((item, alt if alt is not None else gdata))
        matched = rescaled
    return _pack_gear_islands(matched, other, min_x)


def _safe_panel(page, resolve, capture, xy, sel_tris):
    try:
        return panel(page, resolve, capture, xy, sel_tris)
    except ValueError:
        return None


def _drop_claimed(unclaimed: list, hit) -> list:
    return [
        item
        for item in unclaimed
        if not (item[0] == hit.section and item[1] is hit.subsection and np.array_equal(item[2], hit.selected))
    ]


def _tach_coverage(
    group: _TachGroup | None, comp_tach: list[_CompositeIsland] = ()
) -> dict[tuple[str, int, bytes], int]:
    cov: dict[tuple[str, int, bytes], int] = {}
    if group is not None:
        for isl in group.islands:
            cov[(isl.section, id(isl.subsection), isl.selected.tobytes())] = isl.last_layer - isl.first_layer + 1
    for comp in comp_tach:
        if comp.tach_range is not None:
            cov[(comp.section, id(comp.subsection), comp.selected.tobytes())] = (
                comp.tach_range[1] - comp.tach_range[0] + 1
            )
    return cov


def _tach_group_preserves(
    cand: _TachGroup | None,
    base: _TachGroup | None,
    cand_comps: list[_CompositeIsland] = (),
    base_comps: list[_CompositeIsland] = (),
) -> bool:
    """True when `(cand, cand_comps)` retains every live LED island and layer count in `(base, base_comps)`."""
    base_cov = _tach_coverage(base, base_comps)
    if not base_cov:
        return True
    cand_cov = _tach_coverage(cand, cand_comps)
    return all(cand_cov.get(k, 0) >= n for k, n in base_cov.items())


def _find_composite_nontach_islands(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed: list,
    static_hit,
    gear_hits: list[_GearIsland],
    speed_hit,
    right_limit: int,
    *,
    max_scale: float = 1.0,
) -> tuple[list[_CompositeIsland], list, int]:
    """Find tight-sliced Gear/AnalogGear and composite Gear+Speed islands before needle packing."""
    has_text_gear = any(g.font != "AnalogGear" for g in gear_hits)
    has_analog_gear = any(g.font == "AnalogGear" for g in gear_hits)
    analog_gear = None if has_text_gear else _parse_analog_gear(page)
    allow_speed = speed_hit is None
    composites: list[_CompositeIsland] = []
    remaining = list(unclaimed)
    scales = tuple(s for s in (1.0, 0.5) if s <= max_scale)
    for item in list(unclaimed):
        allow_gear = (not has_analog_gear and bool(fonts)) or (analog_gear is not None and not has_text_gear)
        if not allow_gear and not allow_speed:
            break
        occupied = _occupied_boxes(static_hit, speed_hit, composites=tuple(composites))
        placed = None
        for sc_lim in scales:
            cand = _probe_composite_island(
                page,
                resolve,
                fonts,
                all_fonts,
                item,
                analog_gear=None if has_text_gear else analog_gear,
                needle_plans={},
                tach_plan=None,
                allow_gear=allow_gear,
                allow_speed=allow_speed,
                max_scale=sc_lim,
            )
            if cand is None or (cand.gear is None and cand.speed is None):
                break
            placed = _pack_composite_nontach(cand, occupied, right_limit)
            if placed is not None or cand.comp_scale <= 0.5:
                break
        if placed is None:
            continue
        isl, right_limit = placed
        composites.append(isl)
        remaining = _drop_claimed(remaining, isl)
        if isl.gear is not None:
            if isl.gear.font == "AnalogGear":
                has_analog_gear = True
            else:
                has_text_gear = True
        if isl.speed is not None:
            allow_speed = False
    return composites, remaining, right_limit


def _find_composite_needle_island(
    plan,
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed: list,
    occupied: list[tuple[int, int, int, int]],
    right_limit: int,
    *,
    analog_gear,
    allow_gear: bool,
    allow_speed: bool,
    max_scale: float = 1.0,
) -> tuple[_CompositeIsland, int] | None:
    if plan is None or not unclaimed:
        return None
    matched_cands: list[tuple[_CompositeIsland, int]] = []
    for item in unclaimed:
        placed = None
        for sc_lim in (s for s in (1.0, 0.5) if s <= max_scale):
            cand = _probe_composite_island(
                page,
                resolve,
                fonts,
                all_fonts,
                item,
                analog_gear=analog_gear,
                needle_plans={plan.target_name: plan},
                tach_plan=None,
                allow_gear=allow_gear,
                allow_speed=allow_speed,
                max_scale=sc_lim,
            )
            if cand is None or not cand.needle_specs:
                break
            placed = _pack_composite_nontach(cand, occupied, right_limit)
            if placed is not None or cand.comp_scale <= 0.5:
                break
        if placed is not None:
            matched_cands.append(placed)
    return matched_cands[0] if len(matched_cands) == 1 else None


def _resolve_tach_features(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed,
    static_hit,
    speed_hit,
    speed_needle_hit,
    right_limit,
    *,
    composites: list[_CompositeIsland],
    analog_gear,
    allow_gear: bool,
    allow_speed: bool,
) -> tuple[_NeedleIsland | None, _TachGroup | None, list[_CompositeIsland], int]:
    """Pack `{Binding Tach}` 2D needle and LED shift-light group without letting a needle drop any LED."""
    comp_tuple = tuple(composites)
    speed_plan = _parse_analog_speed(page) if speed_needle_hit is None else None
    tach_needle_plan = _parse_tach_needle(page)
    base_nplans = {speed_plan.target_name: speed_plan} if speed_plan is not None else {}
    base_group, base_comp_tach = _find_tach_group(
        page,
        resolve,
        fonts,
        all_fonts,
        unclaimed,
        static_hit,
        speed_hit,
        speed_needle_hit,
        None,
        right_limit,
        composites=comp_tuple,
        analog_gear=analog_gear,
        needle_plans=base_nplans,
        allow_gear=allow_gear,
        allow_speed=allow_speed,
    )

    def try_tach_needle(max_scale: float):
        tn = _find_tach_needle_island(
            page,
            resolve,
            fonts,
            all_fonts,
            unclaimed,
            static_hit,
            speed_hit,
            speed_needle_hit,
            right_limit,
            composites=comp_tuple,
            max_scale=max_scale,
        )
        if tn is not None:
            rem = _drop_claimed(unclaimed, tn)
            grp, c_tach = _find_tach_group(
                page,
                resolve,
                fonts,
                all_fonts,
                rem,
                static_hit,
                speed_hit,
                speed_needle_hit,
                tn,
                right_limit,
                composites=comp_tuple,
                analog_gear=analog_gear,
                needle_plans=base_nplans,
                allow_gear=allow_gear,
                allow_speed=allow_speed,
            )
            return tn, grp, c_tach, None, right_limit
        occ = _occupied_boxes(static_hit, speed_hit, speed_needle_hit, composites=comp_tuple)
        c_placed = _find_composite_needle_island(
            tach_needle_plan,
            page,
            resolve,
            fonts,
            all_fonts,
            unclaimed,
            occ,
            right_limit,
            analog_gear=analog_gear,
            allow_gear=allow_gear,
            allow_speed=allow_speed,
            max_scale=max_scale,
        )
        if c_placed is not None:
            c_isl, new_rl = c_placed
            tn_c = c_isl.needles[0]
            rem = _drop_claimed(unclaimed, c_isl)
            grp, c_tach = _find_tach_group(
                page,
                resolve,
                fonts,
                all_fonts,
                rem,
                static_hit,
                speed_hit,
                speed_needle_hit,
                tn_c,
                new_rl,
                composites=(*comp_tuple, c_isl),
                analog_gear=analog_gear,
                needle_plans=base_nplans,
                allow_gear=allow_gear and c_isl.gear is None,
                allow_speed=allow_speed and c_isl.speed is None,
            )
            return tn_c, grp, [c_isl, *c_tach], c_isl, new_rl
        return None, None, [], None, right_limit

    for sc_lim in (1.0, 0.5):
        tn, grp, c_tach, _, new_rl = try_tach_needle(sc_lim)
        if tn is None:
            break
        if _tach_group_preserves(grp, base_group, c_tach, base_comp_tach):
            return tn, grp, c_tach, new_rl
        if tn.scale <= 0.5:
            break
    # Also check composite TachOp + Tach needle on the same island if standalone/nontach failed.
    if tach_needle_plan is not None:
        all_nplans = {**base_nplans, tach_needle_plan.target_name: tach_needle_plan}
        grp, c_tach = _find_tach_group(
            page,
            resolve,
            fonts,
            all_fonts,
            unclaimed,
            static_hit,
            speed_hit,
            speed_needle_hit,
            None,
            right_limit,
            composites=comp_tuple,
            analog_gear=analog_gear,
            needle_plans=all_nplans,
            allow_gear=allow_gear,
            allow_speed=allow_speed,
        )
        tn_found = [n for c in c_tach for n in c.needles if n.family == "tach"]
        if len(tn_found) == 1 and _tach_group_preserves(grp, base_group, c_tach, base_comp_tach):
            return tn_found[0], grp, c_tach, right_limit
    return None, base_group, base_comp_tach, right_limit


def _find_speed_needle_or_composite(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed: list,
    static_hit,
    speed_hit,
    composites: list[_CompositeIsland],
    right_limit: int,
    *,
    analog_gear,
    allow_gear: bool,
    allow_speed: bool,
    comp_max_scale: float | None = 1.0,
) -> tuple[_NeedleIsland | None, list, int, bool, bool]:
    if comp_max_scale is None:
        return None, unclaimed, right_limit, allow_gear, allow_speed
    speed_needle_hit = _find_speed_needle_island(
        page,
        resolve,
        fonts,
        all_fonts,
        unclaimed,
        static_hit,
        speed_hit,
        right_limit,
        composites=tuple(composites),
        max_scale=comp_max_scale,
    )
    if speed_needle_hit is not None:
        return speed_needle_hit, _drop_claimed(unclaimed, speed_needle_hit), right_limit, allow_gear, allow_speed
    sn_plan = _parse_analog_speed(page)
    occ = _occupied_boxes(static_hit, speed_hit, composites=tuple(composites))
    c_sn = _find_composite_needle_island(
        sn_plan,
        page,
        resolve,
        fonts,
        all_fonts,
        unclaimed,
        occ,
        right_limit,
        analog_gear=analog_gear,
        allow_gear=allow_gear,
        allow_speed=allow_speed,
        max_scale=comp_max_scale,
    )
    if c_sn is None:
        return None, unclaimed, right_limit, allow_gear, allow_speed
    c_isl, right_limit = c_sn
    composites.append(c_isl)
    unclaimed = _drop_claimed(unclaimed, c_isl)
    if c_isl.speed is not None:
        allow_speed = False
    if c_isl.gear is not None:
        allow_gear = False
    return c_isl.needles[0], unclaimed, right_limit, allow_gear, allow_speed


def _partition_initial_islands(page, resolve, capture, fonts, all_fonts, meshes):
    static_hit: _StaticIsland | None = None
    ambiguous_static = False
    width, height = _PAGE
    matched_gears: list[tuple[tuple, tuple]] = []
    unclaimed: list[tuple[str, carbin.SubSection, np.ndarray, np.ndarray, np.ndarray]] = []
    for section, sub, uv, indices in meshes:
        xy = uv * (width, -height) + (0, height)
        triangles = indices.reshape(-1, 3)
        groups = np.asarray(part_components_arrays(triangles, len(xy)))
        for group in np.unique(groups):
            selected = groups == group
            sel_tris = triangles[selected]
            used = np.unique(sel_tris)
            if capture is not None and not ambiguous_static:
                data = _safe_panel(page, resolve, capture, xy, sel_tris)
                if data is not None:
                    if static_hit is not None:
                        ambiguous_static = True
                        static_hit = None
                    else:
                        pixels, lo, name = data
                        static_hit = _StaticIsland(section, sub, selected, (xy[used] - lo) / _SIZE, pixels, name)
                        continue
            item = (section, sub, selected, xy, sel_tris)
            if fonts:
                gdata = _gear_island(page, resolve, fonts, all_fonts, xy, sel_tris)
                if gdata is not None:
                    matched_gears.append((item, gdata))
                    continue
            unclaimed.append(item)
    return static_hit, matched_gears, unclaimed


def _resolve_optional_composites_and_tach(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed: list,
    static_hit,
    gear_hits,
    speed_hit,
    right_limit: int,
    *,
    comp_max_scale: float | None,
):
    if comp_max_scale is not None:
        composites, rem, rl = _find_composite_nontach_islands(
            page,
            resolve,
            fonts,
            all_fonts,
            unclaimed,
            static_hit,
            gear_hits,
            speed_hit,
            right_limit,
            max_scale=comp_max_scale,
        )
    else:
        composites, rem, rl = [], list(unclaimed), right_limit
    has_text_gear = any(g.font != "AnalogGear" for g in gear_hits) or any(
        c.gear is not None and c.gear.font != "AnalogGear" for c in composites
    )
    has_analog_gear = any(g.font == "AnalogGear" for g in gear_hits) or any(
        c.gear is not None and c.gear.font == "AnalogGear" for c in composites
    )
    analog_gear = None if has_text_gear else _parse_analog_gear(page)
    allow_gear = (not has_analog_gear and bool(fonts)) or (analog_gear is not None and not has_text_gear)
    allow_speed = speed_hit is None and not any(c.speed is not None for c in composites)
    speed_needle_hit, rem, rl, allow_gear, allow_speed = _find_speed_needle_or_composite(
        page,
        resolve,
        fonts,
        all_fonts,
        rem,
        static_hit,
        speed_hit,
        composites,
        rl,
        analog_gear=analog_gear,
        allow_gear=allow_gear,
        allow_speed=allow_speed,
        comp_max_scale=comp_max_scale,
    )
    tach_needle_hit, tach_group, extra_comps, _ = _resolve_tach_features(
        page,
        resolve,
        fonts,
        all_fonts,
        rem,
        static_hit,
        speed_hit,
        speed_needle_hit,
        rl,
        composites=composites,
        analog_gear=analog_gear,
        allow_gear=allow_gear,
        allow_speed=allow_speed,
    )
    composites.extend(extra_comps)
    if speed_needle_hit is None:
        sn_from_tach = [n for c in extra_comps for n in c.needles if n.family == "speed"]
        if len(sn_from_tach) == 1:
            speed_needle_hit = sn_from_tach[0]
    return speed_needle_hit, tach_needle_hit, tach_group, composites


def _find_islands(page, resolve, capture, fonts, all_fonts, meshes):
    static_hit, matched_gears, unclaimed = _partition_initial_islands(page, resolve, capture, fonts, all_fonts, meshes)
    min_x = static_hit.pixels.shape[1] if static_hit is not None else 0
    gear_hits, unclaimed = _pack_gear_islands(matched_gears, unclaimed, min_x)
    if not gear_hits:
        gear_hits, unclaimed = _find_analog_gear_islands(page, resolve, fonts, all_fonts, unclaimed, static_hit)
    right_limit = min((g.col_x for g in gear_hits), default=_SIZE)
    speed_hit = _find_speed_island(page, resolve, fonts, all_fonts, unclaimed, static_hit, right_limit)
    if speed_hit is not None:
        unclaimed = _drop_claimed(unclaimed, speed_hit)
        right_limit = min(c.col_x for c in speed_hit.columns)
    # Establish baseline shift-light LED coverage BEFORE packing optional non-tach composites so
    # an optional tight-gear / composite island can never drop standalone shift-light LEDs.
    base_tach_only, _ = _find_tach_group(
        page,
        resolve,
        fonts,
        all_fonts,
        unclaimed,
        static_hit,
        speed_hit,
        None,
        None,
        right_limit,
    )
    scales: tuple[float | None, ...] = (1.0, 0.5, None) if base_tach_only is not None else (1.0,)
    chosen = None
    for sc in scales:
        res = _resolve_optional_composites_and_tach(
            page,
            resolve,
            fonts,
            all_fonts,
            unclaimed,
            static_hit,
            gear_hits,
            speed_hit,
            right_limit,
            comp_max_scale=sc,
        )
        if base_tach_only is None or _tach_group_preserves(res[2], base_tach_only, res[3], []):
            chosen = res
            break
    if chosen is None:
        chosen = (None, None, base_tach_only, [])
    speed_needle_hit, tach_needle_hit, tach_group, composites = chosen
    return static_hit, tuple(gear_hits), speed_hit, speed_needle_hit, tach_needle_hit, tach_group, tuple(composites)


def find(ns, z, media, meshes, *, font: _Font | dict[str, _Font] | None = None):
    if not meshes:
        return None
    files = {f.lower(): f for f in z.namelist()}
    pages = [f for f in files if f.startswith("ui/") and f.endswith(".xaml")]
    if len(pages) != 1:
        return None
    if font is None:
        fonts, all_fonts = (
            _load_dg_fonts(Path(z.filename).parent.parent / "ui" / "Fonts.zip")
            if getattr(z, "filename", None)
            else ({}, {})
        )
    elif isinstance(font, _Font):
        fonts = {font.family: font} if font.family in _RENDER_VFONTS else {}
        all_fonts = {font.family: font}
    else:
        fonts = {k: v for k, v in font.items() if v.family in _RENDER_VFONTS}
        all_fonts = dict(font)

    def resolve(source):
        path = source.lower().removeprefix(f"game:/media/cars/{media.lower()}/ui/")
        return _swatch(ns, z.read(files["ui/" + str(PurePosixPath(path).with_suffix(".swatchbin"))]), 13)

    try:
        page = ET.fromstring(z.read(files[pages[0]]))
        (root,) = page.findall(_UI + "Canvas")
        if (float(root.attrib["Width"]), float(root.attrib["Height"])) != _PAGE:
            return None
        capture = None
        cap_key = files.get("textures/gauges/digitalgaugecapture.swatchbin")
        if cap_key is not None:
            raw_cap = _swatch(ns, z.read(cap_key), 19)[:, :, 0]
            if raw_cap.shape in ((720, 1280), (360, 640)):
                capture = raw_cap
        static_hit, gear_hits, speed_hit, speed_needle_hit, tach_needle_hit, tach_group, composites = _find_islands(
            page, resolve, capture, fonts, all_fonts, meshes
        )
    except (ValueError, KeyError, OverflowError, IndexError, ET.ParseError, struct.error):
        return None
    if (
        static_hit is None
        and not gear_hits
        and speed_hit is None
        and speed_needle_hit is None
        and tach_needle_hit is None
        and tach_group is None
        and not composites
    ):
        return None
    return Panel(
        static=static_hit,
        gears=gear_hits,
        speed=speed_hit,
        speed_needle=speed_needle_hit,
        tach_needle=tach_needle_hit,
        tach=tach_group,
        composites=composites,
    )
