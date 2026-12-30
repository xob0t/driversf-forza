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

import functools
import struct
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import dash_tracks, digital_dash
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
    _GEAR_CHARS,
    _GEAR_MAX_CELL_PX,
    _HD_SIZE,
    _MPH_PER_MS,
    _PAGE,
    _RENDER_VFONTS,
    _SIZE,
    _SPEED_SLOTS,
    _UI,
    _VOLT_TIERS,
    _X,
    _composite_dx11_image,
    _Font,
    _Glyph,
    _glyph_contour_xy,
    _load_dg_fonts,
    _speed_max_ink_px,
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
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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
                (xy[used, 0] * cand.comp_scale - ox + b_tile.dst_x) / atlas_w,
                (xy[used, 1] * cand.comp_scale - oy + b_tile.dst_y) / atlas_h,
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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> list[_CompositeCandidate]:
    comp_cands: list[_CompositeCandidate] = []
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
            allow_speed=allow_speed,
            max_scale=max_scale,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if cand is None or (
            not cand.tach_layers and cand.gear is None and cand.speed is None and not cand.needle_specs
        ):
            continue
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
    base_occ: list[tuple[int, int, int, int]],
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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
        atlas_w=atlas_w,
        atlas_h=atlas_h,
        occupied=occ,
    )
    if group is not None:
        built_comps, _ = _materialize_tach_composites(tach_comps, group, cur_right, atlas_w=atlas_w, atlas_h=atlas_h)
        return group, [*extra_nontach_built, *built_comps]
    if matched and (tach_comps or extra_nontach_built):
        # Never let a composite tach candidate drop standalone shift-light LEDs.
        std_group = _pack_tach_group(
            matched,
            max_rpm,
            right_limit=right_limit,
            reserved_y=reserved_y,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
            occupied=base_occ,
        )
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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[_TachGroup | None, list[_CompositeIsland]]:
    if atlas_w != atlas_h or atlas_w not in (_SIZE, _HD_SIZE):
        return None, []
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
            tdata = _tach_island(
                page,
                resolve,
                fonts,
                all_fonts,
                tach_plan,
                xy,
                sel_tris,
                max_scale=max_scale,
                atlas_w=atlas_w,
                atlas_h=atlas_h,
            )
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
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
        base_occ = list(occ)
        for nc in nontach_comps:
            placed = _pack_composite_nontach(nc, occ, cur_right, atlas_w=atlas_w, atlas_h=atlas_h)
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
            base_occ=base_occ,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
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
    atlas_w: int = _SIZE
    atlas_h: int = _SIZE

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
                and _slice_speed_island(section, self.speed, atlas_w=self.atlas_w, atlas_h=self.atlas_h) is not None
            ):
                return ("speed",)
        for comp in self.composites:
            if comp.speed is None:
                continue
            section = static_sections.get(comp.section)
            if (
                section is not None
                and any(getattr(sub, "_source_sub", sub) is comp.subsection for sub in section.subsections)
                and _slice_composite_island(section, comp, atlas_w=self.atlas_w, atlas_h=self.atlas_h) is not None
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
        rgba = np.full((self.atlas_h, self.atlas_w, 4), 255, np.uint8)
        quads: list = []
        removed: dict[tuple[int, int], np.ndarray] = {}
        static_tris, gear_tris, bound_gears = _bind_simple_islands(sections, islands, rgba, quads, removed)
        speed_tris = (
            _bind_speed(sections, self.speed, rgba, quads, removed, atlas_w=self.atlas_w, atlas_h=self.atlas_h)
            if self.speed is not None
            else 0
        )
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
                atlas_w=self.atlas_w,
                atlas_h=self.atlas_h,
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
            self.atlas_w,
            self.atlas_h,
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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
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
        parts.append("FH4 live tach wipe" if any(layer.track.wipe for layer in tach.layers) else "FH4 live tach LEDs")
        report["tach_layers"] = len(tach.layers)
        report["tach_islands"] = {
            "islands": bound_tach_islands,
            "layers": len(tach.layers),
            "max_rpm": tach.max_rpm,
            "triangles": tach_tris,
        }
    report["source"] = " + ".join(parts)
    return report


def _find_speed_island(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed,
    static_hit,
    right_limit,
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _SpeedIsland | None:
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if sdata is not None:
            if speed_hit is not None:
                return None
            speed_hit = sdata
    return speed_hit


def _pack_gear_islands(
    matched: list, other: list, min_x: int, *, atlas_w: int = _SIZE, atlas_h: int = _SIZE
) -> tuple[list[_GearIsland], list]:
    right_x = atlas_w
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
        g_uv = np.column_stack(((xy[used, 0] * scale - ox + col_x) / atlas_w, (xy[used, 1] * scale - oy) / atlas_h))
        hits.append(_GearIsland(section, sub, selected, g_uv, col_x, col_w, scale, cells, tiles, font_family))
        right_x = col_x
    return hits, remaining


def _find_analog_gear_islands(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed,
    static_hit,
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
    defer_downscaled_gears: bool = False,
) -> tuple[list[_GearIsland], list[tuple[tuple, tuple]], list]:
    analog_gear = _parse_analog_gear(page)
    if analog_gear is None:
        return [], [], unclaimed
    min_x = static_hit.pixels.shape[1] if static_hit is not None else 0
    matched = []
    deferred = []
    other = []
    for item in unclaimed:
        _, _, _, xy, sel_tris = item
        gdata = _analog_gear_island(
            page, resolve, fonts, all_fonts, analog_gear, xy, sel_tris, atlas_w=atlas_w, atlas_h=atlas_h
        )
        if gdata is None:
            other.append(item)
        elif _should_defer_gear(xy, sel_tris, gdata[1], defer_downscaled_gears=defer_downscaled_gears):
            deferred.append((item, gdata))
            other.append(item)
        else:
            matched.append((item, gdata))
    if not matched:
        return [], deferred, unclaimed
    # If multiple AnalogGear islands exceed available atlas width at 1.0, downscale to 0.5 so all fit.
    if sum(gdata[2][2] for _, gdata in matched) > atlas_w - min_x:
        rescaled = []
        for item, gdata in matched:
            _, _, _, xy, sel_tris = item
            alt = _analog_gear_island(
                page,
                resolve,
                fonts,
                all_fonts,
                analog_gear,
                xy,
                sel_tris,
                max_scale=0.5,
                atlas_w=atlas_w,
                atlas_h=atlas_h,
            )
            rescaled.append((item, alt if alt is not None else gdata))
        matched = rescaled
    hits, rem = _pack_gear_islands(matched, other, min_x, atlas_w=atlas_w, atlas_h=atlas_h)
    return hits, deferred, rem


def _should_defer_gear(xy: np.ndarray, sel_tris: np.ndarray, scale: float, *, defer_downscaled_gears: bool) -> bool:
    if scale >= 1.0 - 1e-6:
        return False
    if defer_downscaled_gears:
        return True
    # Pigeonhole bound: an island taller than 1024 / 7 - 2 px (~144.3 px) cannot fit
    # unsliced at 1.0x across 7 gear cells even on 1024x1024. Defer it at 512x512 so
    # tight-slicing can claim it at 1.0x native without escalating 512x512 -> 1024x1024.
    ys = xy[sel_tris, 1]
    return float(ys.max() - ys.min()) + 2.0 > (2 * _SIZE) / len(_GEAR_CHARS)


def _safe_panel(page, resolve, capture, xy, sel_tris, *, atlas_w: int = _SIZE, atlas_h: int = _SIZE):
    try:
        return panel(page, resolve, capture, xy, sel_tris, atlas_w=atlas_w, atlas_h=atlas_h)
    except ValueError:
        return None


def _drop_claimed(unclaimed: list, hit) -> list:
    return [
        item
        for item in unclaimed
        if not (item[0] == hit.section and item[1] is hit.subsection and np.array_equal(item[2], hit.selected))
    ]


def _island_key(hit) -> tuple[str, int, bytes]:
    return (hit.section, id(hit.subsection), hit.selected.tobytes())


def _tach_coverage(
    group: _TachGroup | None, comp_tach: list[_CompositeIsland] = ()
) -> dict[tuple[str, int, bytes], tuple[tuple[dash_tracks.Track, tuple[int, int, int, int]], ...]]:
    """Map each live LED island key to its `(track, canvas_box)` layer signatures."""
    cov: dict[tuple[str, int, bytes], tuple[tuple[dash_tracks.Track, tuple[int, int, int, int]], ...]] = {}
    if group is None:
        return cov
    for isl in group.islands:
        layers = group.layers[isl.first_layer : isl.last_layer + 1]
        cov[_island_key(isl)] = tuple((rec.track, rec.box) for rec in layers)
    for comp in comp_tach:
        if comp.tach_range is not None:
            lo, hi = comp.tach_range
            layers = group.layers[lo : hi + 1]
            cov[_island_key(comp)] = tuple((rec.track, rec.box) for rec in layers)
    return cov


def _layers_preserve(
    cand_layers: tuple[tuple[dash_tracks.Track, tuple[int, int, int, int]], ...],
    base_layers: tuple[tuple[dash_tracks.Track, tuple[int, int, int, int]], ...],
) -> bool:
    """True when each base `(track, canvas_box)` matches a distinct candidate layer (same track, overlapping box)."""
    if len(cand_layers) < len(base_layers):
        return False
    adj = [
        [
            j
            for j, (c_trk, (cx0, cx1, cy0, cy1)) in enumerate(cand_layers)
            if c_trk == b_trk and cx0 < bx1 and cx1 > bx0 and cy0 < by1 and cy1 > by0
        ]
        for b_trk, (bx0, bx1, by0, by1) in base_layers
    ]
    match_cand: dict[int, int] = {}

    def augment(i: int, seen: set[int]) -> bool:
        for j in adj[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in match_cand or augment(match_cand[j], seen):
                match_cand[j] = i
                return True
        return False

    return all(augment(i, set()) for i in range(len(base_layers)))


def _tach_group_preserves(
    cand: _TachGroup | None,
    base: _TachGroup | None,
    cand_comps: list[_CompositeIsland] = (),
    base_comps: list[_CompositeIsland] = (),
) -> bool:
    """True when `(cand, cand_comps)` retains every live LED island and distinct `(track, box)` layer in `base`."""
    base_cov = _tach_coverage(base, base_comps)
    if not base_cov:
        return True
    cand_cov = _tach_coverage(cand, cand_comps)
    return all(k in cand_cov and _layers_preserve(cand_cov[k], blayers) for k, blayers in base_cov.items())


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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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
                atlas_w=atlas_w,
                atlas_h=atlas_h,
            )
            if cand is None or (cand.gear is None and cand.speed is None):
                break
            placed = _pack_composite_nontach(cand, occupied, right_limit, atlas_w=atlas_w, atlas_h=atlas_h)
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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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
                atlas_w=atlas_w,
                atlas_h=atlas_h,
            )
            if cand is None or not cand.needle_specs:
                break
            placed = _pack_composite_nontach(cand, occupied, right_limit, atlas_w=atlas_w, atlas_h=atlas_h)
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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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
        atlas_w=atlas_w,
        atlas_h=atlas_h,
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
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
                atlas_w=atlas_w,
                atlas_h=atlas_h,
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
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
                atlas_w=atlas_w,
                atlas_h=atlas_h,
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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
        atlas_w=atlas_w,
        atlas_h=atlas_h,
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
        atlas_w=atlas_w,
        atlas_h=atlas_h,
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


def _partition_initial_islands(
    page,
    resolve,
    capture,
    fonts,
    all_fonts,
    meshes,
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
    defer_downscaled_gears: bool = False,
):
    static_hit: _StaticIsland | None = None
    ambiguous_static = False
    width, height = _PAGE
    matched_gears: list[tuple[tuple, tuple]] = []
    deferred_gears: list[tuple[tuple, tuple]] = []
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
                data = _safe_panel(page, resolve, capture, xy, sel_tris, atlas_w=atlas_w, atlas_h=atlas_h)
                if data is not None:
                    if static_hit is not None:
                        ambiguous_static = True
                        static_hit = None
                    else:
                        pixels, lo, name = data
                        s_uv = (xy[used] - lo) / (atlas_w, atlas_h)
                        static_hit = _StaticIsland(section, sub, selected, s_uv, pixels, name)
                        continue
            item = (section, sub, selected, xy, sel_tris)
            if fonts:
                gdata = _gear_island(page, resolve, fonts, all_fonts, xy, sel_tris, atlas_w=atlas_w, atlas_h=atlas_h)
                if gdata is not None:
                    if _should_defer_gear(xy, sel_tris, gdata[1], defer_downscaled_gears=defer_downscaled_gears):
                        deferred_gears.append((item, gdata))
                    else:
                        matched_gears.append((item, gdata))
                        continue
            unclaimed.append(item)
    return static_hit, matched_gears, deferred_gears, unclaimed


def _pack_deferred_gears(
    deferred: list[tuple[tuple, tuple]],
    rem: list,
    occupied: list[tuple[int, int, int, int]],
    right_limit: int,
    *,
    atlas_w: int,
    atlas_h: int,
) -> tuple[list[_GearIsland], list, int]:
    """Pack any whole-island gears deferred for tight-slicing that remained unclaimed."""
    if not deferred:
        return [], rem, right_limit
    min_x = max((ox1 for _, _, ox1, _ in occupied), default=0)
    rem_keys = {(s, id(sub), sel.tobytes()) for s, sub, sel, _, _ in rem}
    cur_x = right_limit
    hits: list[_GearIsland] = []
    new_rem = list(rem)
    for item, gdata in deferred:
        section, sub, selected, xy, sel_tris = item
        if (section, id(sub), selected.tobytes()) not in rem_keys:
            continue
        font_family, scale, (ox, oy, col_w), cells, tiles = gdata
        col_x = cur_x - col_w
        if col_x < min_x:
            continue
        used = np.unique(sel_tris)
        g_uv = np.column_stack(((xy[used, 0] * scale - ox + col_x) / atlas_w, (xy[used, 1] * scale - oy) / atlas_h))
        hit = _GearIsland(section, sub, selected, g_uv, col_x, col_w, scale, cells, tiles, font_family)
        hits.append(hit)
        new_rem = _drop_claimed(new_rem, hit)
        cur_x = col_x
    return hits, new_rem, cur_x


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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
    deferred_gears: list[tuple[tuple, tuple]] = (),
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
    else:
        composites, rem, rl = [], list(unclaimed), right_limit
    extra_gears: list[_GearIsland] = []
    if deferred_gears and not gear_hits and not any(c.gear is not None for c in composites):
        occ_now = _occupied_boxes(static_hit, speed_hit, composites=tuple(composites))
        extra_gears, rem, rl = _pack_deferred_gears(
            list(deferred_gears), rem, occ_now, rl, atlas_w=atlas_w, atlas_h=atlas_h
        )
    all_gears = [*gear_hits, *extra_gears]
    has_text_gear = any(g.font != "AnalogGear" for g in all_gears) or any(
        c.gear is not None and c.gear.font != "AnalogGear" for c in composites
    )
    has_analog_gear = any(g.font == "AnalogGear" for g in all_gears) or any(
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
        atlas_w=atlas_w,
        atlas_h=atlas_h,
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
        atlas_w=atlas_w,
        atlas_h=atlas_h,
    )
    composites.extend(extra_comps)
    if speed_needle_hit is None:
        sn_from_tach = [n for c in extra_comps for n in c.needles if n.family == "speed"]
        if len(sn_from_tach) == 1:
            speed_needle_hit = sn_from_tach[0]
    if tach_needle_hit is not None:
        rem = _drop_claimed(rem, tach_needle_hit)
    for comp in extra_comps:
        rem = _drop_claimed(rem, comp)
    if tach_group is not None:
        for tisl in tach_group.islands:
            rem = _drop_claimed(rem, tisl)
    return speed_needle_hit, tach_needle_hit, tach_group, composites, extra_gears, rem


def _find_islands_at(
    page, resolve, capture, fonts, all_fonts, meshes, *, atlas_w: int = _SIZE, atlas_h: int = _SIZE
) -> tuple[tuple, list]:
    # On taller atlas tiers (1024/2048), defer downscaled whole-island gears so tight-slicing can
    # claim >136 px / >284 px composite islands at 1.0x native without escalating unnecessarily to
    # 2048x2048, while keeping all whole-island 1.0x gears unsliced and 512x512 byte-identical.
    defer_downscaled = atlas_h >= 2 * _SIZE
    static_hit, matched_gears, deferred_gears, unclaimed = _partition_initial_islands(
        page,
        resolve,
        capture,
        fonts,
        all_fonts,
        meshes,
        atlas_w=atlas_w,
        atlas_h=atlas_h,
        defer_downscaled_gears=defer_downscaled,
    )
    min_x = static_hit.pixels.shape[1] if static_hit is not None else 0
    gear_hits, unclaimed = _pack_gear_islands(matched_gears, unclaimed, min_x, atlas_w=atlas_w, atlas_h=atlas_h)
    if not gear_hits:
        gear_hits, deferred_ag, unclaimed = _find_analog_gear_islands(
            page,
            resolve,
            fonts,
            all_fonts,
            unclaimed,
            static_hit,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
            defer_downscaled_gears=defer_downscaled,
        )
        if not deferred_gears:
            deferred_gears = deferred_ag
    right_limit = min((g.col_x for g in gear_hits), default=atlas_w)
    speed_hit = _find_speed_island(
        page, resolve, fonts, all_fonts, unclaimed, static_hit, right_limit, atlas_w=atlas_w, atlas_h=atlas_h
    )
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
        atlas_w=atlas_w,
        atlas_h=atlas_h,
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
            deferred_gears=deferred_gears,
        )
        if base_tach_only is None or _tach_group_preserves(res[2], base_tach_only, res[3], []):
            chosen = res
            break
    if chosen is None:
        rem = list(unclaimed)
        if base_tach_only is not None:
            for tisl in base_tach_only.islands:
                rem = _drop_claimed(rem, tisl)
        chosen = (None, None, base_tach_only, [], [], rem)
    speed_needle_hit, tach_needle_hit, tach_group, composites, extra_gears, final_rem = chosen
    return (
        static_hit,
        (*gear_hits, *extra_gears),
        speed_hit,
        speed_needle_hit,
        tach_needle_hit,
        tach_group,
        tuple(composites),
    ), final_rem


def _result_scales(res: tuple) -> tuple[float, ...]:
    static_hit, gear_hits, speed_hit, speed_needle_hit, tach_needle_hit, tach_group, composites = res
    scales: list[float] = []
    if static_hit is not None:
        scales.append(1.0)
    scales.extend(g.scale for g in gear_hits)
    if speed_hit is not None:
        scales.extend((speed_hit.comp_scale, speed_hit.digit_scale))
    if speed_needle_hit is not None and not speed_needle_hit.shared_island:
        scales.append(speed_needle_hit.scale)
    if tach_needle_hit is not None and not tach_needle_hit.shared_island:
        scales.append(tach_needle_hit.scale)
    if tach_group is not None:
        scales.extend(isl.scale for isl in tach_group.islands)
    for comp in composites:
        scales.append(comp.comp_scale)
        if comp.gear is not None:
            scales.append(comp.gear.scale)
        if comp.speed is not None:
            scales.append(comp.speed.digit_scale)
    return tuple(scales)


def _result_readout_islands(res: tuple) -> dict[str, set[tuple[str, int, bytes]]]:
    """Map each non-tach live readout family to the physical UV island keys carrying it."""
    static_hit, gear_hits, speed_hit, speed_needle_hit, tach_needle_hit, _, composites = res
    by_fam: dict[str, set[tuple[str, int, bytes]]] = {
        "static": {_island_key(static_hit)} if static_hit is not None else set(),
        "gear": {_island_key(g) for g in gear_hits},
        "speed": {_island_key(speed_hit)} if speed_hit is not None else set(),
        "speed_needle": {_island_key(speed_needle_hit)} if speed_needle_hit is not None else set(),
        "tach_needle": {_island_key(tach_needle_hit)} if tach_needle_hit is not None else set(),
    }
    for comp in composites:
        ck = _island_key(comp)
        if comp.gear is not None:
            by_fam["gear"].add(ck)
        if comp.speed is not None:
            by_fam["speed"].add(ck)
        for needle in comp.needles:
            by_fam[f"{needle.family}_needle"].add(ck)
    return by_fam


def _result_features(res: tuple) -> tuple[int, int, int, int, int, int, int]:
    static_hit, gear_hits, speed_hit, speed_needle_hit, tach_needle_hit, tach_group, composites = res
    tach_cov = _tach_coverage(tach_group, [c for c in composites if c.tach_range is not None])
    return (
        len(tach_cov),
        sum(len(layers) for layers in tach_cov.values()),
        len(gear_hits) + sum(1 for c in composites if c.gear is not None),
        int(speed_hit is not None or any(c.speed is not None for c in composites)),
        int(speed_needle_hit is not None),
        int(tach_needle_hit is not None),
        int(static_hit is not None),
    )


def _result_strictly_better(cand: tuple, best: tuple) -> bool:
    """True when larger-tier `cand` strictly improves features or native resolution over `best` without regressions."""
    if not _tach_group_preserves(cand[5], best[5], cand[6], best[6]):
        return False
    cand_ids, best_ids = _result_readout_islands(cand), _result_readout_islands(best)
    if any(not (best_ids[fam] <= cand_ids[fam]) for fam in best_ids):
        return False
    cf, bf = _result_features(cand), _result_features(best)
    if any(c < b for c, b in zip(cf, bf, strict=True)):
        return False
    if cf > bf:
        return True
    cs, bs = _result_scales(cand), _result_scales(best)
    if not cs:
        return False
    c_key = (round(min(cs), 5), sum(s >= 1.0 - 1e-6 for s in cs), round(sum(cs), 5))
    b_key = (round(min(bs), 5), sum(s >= 1.0 - 1e-6 for s in bs), round(sum(bs), 5)) if bs else (0.0, 0, 0.0)
    return c_key > b_key


def _needs_escalation(res: tuple, unclaimed: list, atlas_w: int, atlas_h: int, *, has_tach_plan: bool) -> bool:
    scales = _result_scales(res)
    if scales and any(s < 1.0 - 1e-6 for s in scales):
        return True
    if not unclaimed:
        return False
    if scales or (has_tach_plan and res[5] is None):
        return True
    max_ink2 = 2.0 * _speed_max_ink_px(atlas_h)
    for _, _, _, xy, sel_tris in unclaimed:
        pts = xy[sel_tris]
        lo, hi = pts.min((0, 1)), pts.max((0, 1))
        w, h = float(hi[0] - lo[0]), float(hi[1] - lo[1])
        if w + 8.0 > atlas_w or h + 8.0 > atlas_h or h > max_ink2:
            return True
    return False


def _find_islands(page, resolve, capture, fonts, all_fonts, meshes):
    res_512, rem_512 = _find_islands_at(page, resolve, capture, fonts, all_fonts, meshes, atlas_w=_SIZE, atlas_h=_SIZE)
    best_res, best_w, best_h = res_512, _SIZE, _SIZE
    has_tach_plan = _parse_tach_plan(page) is not None
    if not _needs_escalation(res_512, rem_512, _SIZE, _SIZE, has_tach_plan=has_tach_plan):
        return (*best_res, best_w, best_h)
    if res_512[5] is not None:
        # Tracks non-empty: FORZA_Dashboard is square-only (512x512 -> 2048x2048 FORZA_Dashboard2K).
        cand_2k, _ = _find_islands_at(
            page, resolve, capture, fonts, all_fonts, meshes, atlas_w=_HD_SIZE, atlas_h=_HD_SIZE
        )
        if _result_strictly_better(cand_2k, best_res):
            return (*cand_2k, _HD_SIZE, _HD_SIZE)
        return (*best_res, best_w, best_h)
    # Trackless on 512x512: escalate Volt 1024x512 -> 1024x1024 -> 2048x2048
    # (2048x2048 also probes FORZA_Dashboard2K when `has_tach_plan` is True).
    for tw, th in _VOLT_TIERS[1:]:
        cand, rem = _find_islands_at(page, resolve, capture, fonts, all_fonts, meshes, atlas_w=tw, atlas_h=th)
        if _result_strictly_better(cand, best_res):
            best_res, best_w, best_h = cand, tw, th
        if not _needs_escalation(best_res, rem, tw, th, has_tach_plan=has_tach_plan):
            break
    return (*best_res, best_w, best_h)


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

    @functools.cache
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
        (
            static_hit,
            gear_hits,
            speed_hit,
            speed_needle_hit,
            tach_needle_hit,
            tach_group,
            composites,
            atlas_w,
            atlas_h,
        ) = _find_islands(page, resolve, capture, fonts, all_fonts, meshes)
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
        atlas_w=atlas_w,
        atlas_h=atlas_h,
    )
