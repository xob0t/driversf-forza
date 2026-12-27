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
from pathlib import Path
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
    _bind_speed,
    _blit_gear_column,
    _gear_island,
    _GearIsland,
    _pack_speed_comp,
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


def _find_tach_group(
    page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, speed_needle_hit, tach_needle_hit, right_limit
) -> _TachGroup | None:
    tach_plan = _parse_tach_plan(page)
    if tach_plan is None or not unclaimed:
        return None
    reserved_y = 0
    if static_hit is not None:
        reserved_y = max(reserved_y, ((static_hit.pixels.shape[0] + 3) // 4) * 4)
    if speed_hit is not None:
        reserved_y = max(reserved_y, ((speed_hit.comp_dst_y + speed_hit.comp_pixels.shape[0] + 3) // 4) * 4)
    for nhit in (speed_needle_hit, tach_needle_hit):
        if nhit is not None:
            reserved_y = max(reserved_y, ((nhit.dst_y + nhit.pixels.shape[0] + 3) // 4) * 4)
    for max_scale in (1.0, 0.5):
        matched = []
        for item in unclaimed:
            _, _, _, xy, sel_tris = item
            tdata = _tach_island(page, resolve, fonts, all_fonts, tach_plan, xy, sel_tris, max_scale=max_scale)
            if tdata is not None:
                matched.append((item, tdata))
        if not matched:
            return None
        group = _pack_tach_group(matched, tach_plan.max_rpm, right_limit=right_limit, reserved_y=reserved_y)
        if group is not None:
            return group
    return None


@dataclass
class Panel:
    static: _StaticIsland | None = None
    gears: tuple[_GearIsland, ...] = ()
    speed: _SpeedIsland | None = None
    speed_needle: _NeedleIsland | None = None
    tach_needle: _NeedleIsland | None = None
    tach: _TachGroup | None = None

    @property
    def gear(self) -> _GearIsland | None:
        return self.gears[0] if self.gears else None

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
        active_gears = self.gears if (self.gears and _valid_dsf_gearbox(vo3d_data)) else ()
        active_speed_needle = self.speed_needle if self._needle_active(fit, self.speed_needle) else None
        active_tach_needle = self.tach_needle if self._needle_active(fit, self.tach_needle) else None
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
        ):
            return fit
        rgba = np.full((_SIZE, _SIZE, 4), 255, np.uint8)
        quads = []
        removed: dict[tuple[int, int], np.ndarray] = {}
        static_tris = 0
        gear_tris = 0
        bound_gears: list[tuple[_GearIsland, int]] = []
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
        speed_tris = _bind_speed(sections, self.speed, rgba, quads, removed) if self.speed is not None else 0
        plan_needles: list[dict] = []
        bound_needles: dict[str, tuple[_NeedleIsland, int]] = {}
        for active_needle in (active_speed_needle, active_tach_needle):
            if active_needle is None:
                continue
            ntris, nsec = _bind_needle_face(sections, active_needle, rgba, quads, removed)
            if ntris and nsec is not None:
                built = _build_needle_dict(nsec, active_needle, fit.eye)
                if built is not None:
                    plan_needles.append(built)
                bound_needles[active_needle.family] = (active_needle, ntris)
        needle_tris = sum(nt for _, nt in bound_needles.values())
        tach_tris, bound_tach_islands, tach_tracks, tach_layers = (
            _bind_tach(sections, self.tach, rgba, quads, removed) if self.tach is not None else (0, 0, [], [])
        )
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
            self.speed,
            bound_needles,
            self.tach,
            static_tris,
            gear_tris,
            speed_tris,
            tach_tris,
            bound_tach_islands,
        )
        return replace(
            fit,
            digital_plan=plan,
            digital_displays=report,
            digital=fit.digital + static_tris + gear_tris + speed_tris + needle_tris + tach_tris,
        )


def _build_report(
    static: _StaticIsland | None,
    bound_gears: list[tuple[_GearIsland, int]],
    speed: _SpeedIsland | None,
    bound_needles: dict[str, tuple[_NeedleIsland, int]],
    tach: _TachGroup | None,
    static_tris: int,
    gear_tris: int,
    speed_tris: int,
    tach_tris: int,
    bound_tach_islands: int,
) -> dict:
    parts = []
    provides: list[str] = []
    needle_tris = sum(nt for _, nt in bound_needles.values())
    report: dict = {"triangles": static_tris + gear_tris + speed_tris + needle_tris + tach_tris, "provides": provides}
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
        units = "mph" if speed.use_mph else "kmh"
        parts.append(f"FH4 {speed.font} live speed ({units})")
        report["speed"] = _SPEED_SLOTS
        provides.append("speed")
        report["speed_island"] = {
            "font": speed.font,
            "units": units,
            "scale": speed.comp_scale,
            "digit_scale": round(speed.digit_scale, 5),
            "slant_em": round(speed.slant_em, 5),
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


def _tach_coverage(group: _TachGroup | None) -> dict[tuple[str, int, bytes], int]:
    if group is None:
        return {}
    return {
        (isl.section, id(isl.subsection), isl.selected.tobytes()): isl.last_layer - isl.first_layer + 1
        for isl in group.islands
    }


def _tach_group_preserves(cand: _TachGroup | None, base: _TachGroup | None) -> bool:
    """True when `cand` retains every live LED island and layer count present in `base`."""
    if base is None:
        return True
    if cand is None:
        return False
    cand_cov = _tach_coverage(cand)
    return all(cand_cov.get(k, 0) >= n for k, n in _tach_coverage(base).items())


def _resolve_tach_features(
    page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, speed_needle_hit, right_limit
) -> tuple[_NeedleIsland | None, _TachGroup | None]:
    """Pack `{Binding Tach}` 2D needle and LED shift-light group without letting a needle drop any LED."""
    tach_needle_hit = _find_tach_needle_island(
        page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, speed_needle_hit, right_limit
    )
    if tach_needle_hit is None:
        tach_group = _find_tach_group(
            page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, speed_needle_hit, None, right_limit
        )
        return None, tach_group
    base_group = _find_tach_group(
        page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, speed_needle_hit, None, right_limit
    )
    rem = _drop_claimed(unclaimed, tach_needle_hit)
    tach_group = _find_tach_group(
        page, resolve, fonts, all_fonts, rem, static_hit, speed_hit, speed_needle_hit, tach_needle_hit, right_limit
    )
    if _tach_group_preserves(tach_group, base_group):
        return tach_needle_hit, tach_group
    # Full-scale tach needle reduced or dropped a live shift-light group: retry needle at half scale so
    # all LEDs still fit, and fall back to preserving the full shift-light group alone if not.
    if tach_needle_hit.scale > 0.5:
        half_needle = _find_tach_needle_island(
            page,
            resolve,
            fonts,
            all_fonts,
            unclaimed,
            static_hit,
            speed_hit,
            speed_needle_hit,
            right_limit,
            max_scale=0.5,
        )
        if half_needle is not None:
            half_rem = _drop_claimed(unclaimed, half_needle)
            half_group = _find_tach_group(
                page,
                resolve,
                fonts,
                all_fonts,
                half_rem,
                static_hit,
                speed_hit,
                speed_needle_hit,
                half_needle,
                right_limit,
            )
            if _tach_group_preserves(half_group, base_group):
                return half_needle, half_group
    return None, base_group


def _find_islands(page, resolve, capture, fonts, all_fonts, meshes):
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
    min_x = static_hit.pixels.shape[1] if static_hit is not None else 0
    gear_hits, unclaimed = _pack_gear_islands(matched_gears, unclaimed, min_x)
    if not gear_hits:
        gear_hits, unclaimed = _find_analog_gear_islands(page, resolve, fonts, all_fonts, unclaimed, static_hit)
    right_limit = min((g.col_x for g in gear_hits), default=_SIZE)
    speed_hit = _find_speed_island(page, resolve, fonts, all_fonts, unclaimed, static_hit, right_limit)
    if speed_hit is not None:
        unclaimed = _drop_claimed(unclaimed, speed_hit)
        right_limit = min(c.col_x for c in speed_hit.columns)
    speed_needle_hit = _find_speed_needle_island(
        page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, right_limit
    )
    if speed_needle_hit is not None:
        unclaimed = _drop_claimed(unclaimed, speed_needle_hit)
    tach_needle_hit, tach_group = _resolve_tach_features(
        page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, speed_needle_hit, right_limit
    )
    return static_hit, tuple(gear_hits), speed_hit, speed_needle_hit, tach_needle_hit, tach_group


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
        return _swatch(ns, z.read(files["ui/" + path.removesuffix(".png") + ".swatchbin"]), 13)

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
        static_hit, gear_hits, speed_hit, speed_needle_hit, tach_needle_hit, tach_group = _find_islands(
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
    ):
        return None
    return Panel(
        static=static_hit,
        gears=gear_hits,
        speed=speed_hit,
        speed_needle=speed_needle_hit,
        tach_needle=tach_needle_hit,
        tach=tach_group,
    )
