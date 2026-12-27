"""Gear and speed digit layouts, atlas packing, mesh slicing and binding."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import digital_dash
from dsfforza.convert.fh4_gauges.canvas import _eval_node, _make_eval_state, _pad_box_bc3, _text_node_outside_box
from dsfforza.convert.fh4_gauges.geometry import (
    _clip_poly_cell,
    _consistent_uv_winding,
    _emit_sliced_quad,
    _is_planar_3d,
    _locate_island,
    _poly_area_2d,
    _slots_covered_by_triangles,
)
from dsfforza.convert.fh4_gauges.resources import (
    _DIGIT_STEP,
    _DIGITS,
    _GEAR_CHARS,
    _GEAR_MAX_CELL_PX,
    _GEAR_STEP,
    _GEAR_VALUES,
    _LOCAL,
    _PAGE,
    _SIZE,
    _SPEED_CHARS,
    _SPEED_SLOTS,
    _UI,
    _Font,
    _mask,
    _speed_font_metrics,
    _SpeedFontMetrics,
    _vfont_coverage,
    _vfont_glyph_xy,
)
from dsfforza.convert.fh4_gauges.storyboards import _AnalogGearPlan, _page_context
from dsfforza.formats import carbin


def _gear_cells_layout(ymin_s: float, ymax_s: float, oy: int) -> list[tuple[int, int, int]] | None:
    """Return 7 (row_i, block_row_start, block_row_end) tuples if all 4x4 BC3 block rows are disjoint."""
    used: set[int] = set()
    cells: list[tuple[int, int, int]] = []
    for i in range(len(_GEAR_CHARS)):
        dv = float(np.float32(i) * _GEAR_STEP) * _SIZE
        row_i = round(dv)
        # +/-1 texel covers bilinear (0.5), f16 UV quantization (<=0.25) and sub-texel shift.
        lo = (ymin_s - oy) + dv - 1.0
        hi = (ymax_s - oy) + dv + 1.0
        b0 = math.floor(lo) // 4
        b1 = (math.ceil(hi) + 3) // 4
        if b0 < 0 or b1 > _SIZE // 4:
            return None
        blocks = set(range(b0, b1))
        if used & blocks:
            return None
        used |= blocks
        cells.append((row_i, b0 * 4, b1 * 4))
    return cells


def _gear_island(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    xy: np.ndarray,
    triangles: np.ndarray,
):
    """One isolated verified-font live gear island rendered for R,1-6, fitting 7 BC3-isolated cells."""
    try:
        return _gear_island_inner(page, resolve, fonts, all_fonts, xy, triangles)
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _gear_candidate_scales(h_nat: float) -> list[float]:
    scales = [1.0, 0.5]
    if h_nat * 0.5 > _GEAR_MAX_CELL_PX:
        scales.append(_GEAR_MAX_CELL_PX / h_nat)
    return scales


def _gear_crop_and_cells(
    lo_n: np.ndarray, hi_n: np.ndarray, scale: float
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int], int, list[tuple[int, int, int]]] | None:
    xmin_s, ymin_s = float(lo_n[0] * scale), float(lo_n[1] * scale)
    xmax_s, ymax_s = float(hi_n[0] * scale), float(hi_n[1] * scale)
    ox, oy = math.floor(xmin_s - 1.0), math.floor(ymin_s - 1.0)
    x_end, y_end = math.ceil(xmax_s + 1.0), math.ceil(ymax_s + 1.0)
    tw = x_end - ox
    col_w = ((tw + 3) // 4) * 4
    if ox < 0 or oy < 0 or x_end > math.ceil(_PAGE[0] * scale) or y_end > math.ceil(_PAGE[1] * scale) or col_w > _SIZE:
        return None
    cells = _gear_cells_layout(ymin_s, ymax_s, oy)
    if cells is None:
        return None
    box_n = (
        max(0, math.floor(ox / scale)),
        max(0, math.floor(oy / scale)),
        min(_PAGE[0], math.ceil(x_end / scale)),
        min(_PAGE[1], math.ceil(y_end / scale)),
    )
    return (ox, oy, x_end, y_end), box_n, col_w, cells


def _gear_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    xy: np.ndarray,
    triangles: np.ndarray,
):
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    page_ctx = _page_context(page)
    for scale in _gear_candidate_scales(float(hi_n[1] - lo_n[1])):
        geom = _gear_crop_and_cells(lo_n, hi_n, scale)
        if geom is None:
            continue
        crop_s, box_n, col_w, cells = geom
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        probe = _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, "1")
        if not _eval_node(root, root, 0.0, 0.0, probe) or probe.rgb is None or len(probe.gear_blocks) != 1:
            continue
        font, left, top, w, sz, align, sx = probe.gear_blocks[0]
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        if not _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale):
            continue
        tiles = []
        for ch in _GEAR_CHARS:
            st = _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, ch)
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None:
                tiles = []
                break
            tiles.append(st.rgb)
        if len(tiles) == len(_GEAR_CHARS):
            return font.family, scale, (ox, oy, col_w), cells, tiles
    return None


def _analog_gear_island(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    analog_gear: _AnalogGearPlan,
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    max_scale: float = 1.0,
):
    """One live AnalogGear storyboard island rendered across DSF's 7 GEAR states (-1, 1..6)."""
    try:
        return _analog_gear_island_inner(
            page, resolve, fonts, all_fonts, analog_gear, xy, triangles, max_scale=max_scale
        )
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _analog_gear_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    analog_gear: _AnalogGearPlan,
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    max_scale: float = 1.0,
):
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    page_ctx = _page_context(page)
    for scale in (s for s in _gear_candidate_scales(float(hi_n[1] - lo_n[1])) if s <= max_scale):
        geom = _gear_crop_and_cells(lo_n, hi_n, scale)
        if geom is None:
            continue
        crop_s, box_n, col_w, cells = geom
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        tiles: list[np.ndarray] = []
        total_hits = 0
        skipped: dict[int, tuple[ET.Element, float, float]] = {}
        last_st = None
        for g in _GEAR_VALUES:
            st = _make_eval_state(
                crop_s,
                box_n,
                scale,
                fonts,
                all_fonts,
                page_ctx,
                resolve,
                analog_gear=analog_gear,
                analog_t=analog_gear.seek_pct(g),
            )
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None or st.gear_blocks or st.speed_blocks:
                tiles = []
                break
            total_hits += st.analog_hits
            for tn, tpx, tpy in st.skipped_texts or ():
                skipped.setdefault(id(tn), (tn, tpx, tpy))
            last_st = st
            tiles.append(st.rgb)
        if len(tiles) != len(_GEAR_VALUES) or total_hits == 0:
            continue
        if len({t.tobytes() for t in tiles}) < 2:
            continue
        stack = np.stack(tiles, axis=0)
        diff_mask = np.any(stack != stack[0], axis=(0, 3))
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        live_mask = diff_mask & tri_mask
        if not np.any(live_mask):
            continue
        if skipped and last_st is not None:
            ly, lx = np.nonzero(live_mask)
            diff_box = _pad_box_bc3(
                (
                    (ox + int(lx.min())) / scale,
                    (oy + int(ly.min())) / scale,
                    (ox + int(lx.max()) + 1) / scale,
                    (oy + int(ly.max()) + 1) / scale,
                ),
                scale,
            )
            if not all(
                _text_node_outside_box(tn, tpx, tpy, last_st, diff_box, use_font_y_bounds=True)
                for tn, tpx, tpy in skipped.values()
            ):
                continue
        return "AnalogGear", scale, (ox, oy, col_w), cells, tiles
    return None


def _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale) -> bool:
    x0, y0, x1, y1 = crop_s
    for ch in _GEAR_CHARS:
        cx, cy, _, _, _ = _vfont_glyph_xy(font, ch, left=left, top=top, width=w, size=sz, align=align, scale_x=sx)
        sx_pts, sy_pts = cx * scale, cy * scale
        if sx_pts.min() < x0 or sx_pts.max() > x1 or sy_pts.min() < y0 or sy_pts.max() > y1:
            return False
        cov = _vfont_coverage(
            font, ch, crop_s, left=left, top=top, width=w, size=sz, align=align, scale_x=sx, opacity=1.0, scale=scale
        )
        lit = cov > 0.5
        if not lit.any() or not tri_mask[lit].all():
            return False
    return True


def _page_use_mph(page: ET.Element) -> bool | None:
    """Read FH4's `<local:DigitalGaugeConfig UseMPH="True|False"/>` (case-insensitive XAML bool)."""
    cfgs = list(page.iter(f"{_LOCAL}DigitalGaugeConfig"))
    if len(cfgs) != 1:
        return None
    raw = cfgs[0].get("UseMPH")
    if raw is None:
        return None
    low = raw.strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return None


def _speed_cells_layout(ymin_s: float, ymax_s: float, oy: int) -> tuple[int, list[tuple[int, int, int]]] | None:
    """Find shift_v in (0, 1, 2) giving 11 pairwise-disjoint 4x4 BC3 block rows at DIGIT_PITCH = 23/256."""
    for shift_v in (2, 1, 0):
        used: set[int] = set()
        cells: list[tuple[int, int, int]] = []
        ok = True
        for i in range(len(_SPEED_CHARS)):
            dv = float(np.float32(i) * _DIGIT_STEP) * _SIZE
            row_i = round(dv) + shift_v
            lo = (ymin_s - oy) + shift_v + dv - 1.0
            hi = (ymax_s - oy) + shift_v + dv + 1.0
            b0 = math.floor(lo) // 4
            b1 = (math.ceil(hi) + 3) // 4
            if b0 < 0 or b1 > _SIZE // 4:
                ok = False
                break
            blocks = set(range(b0, b1))
            if used & blocks:
                ok = False
                break
            used |= blocks
            cells.append((row_i, b0 * 4, b1 * 4))
        if ok:
            return shift_v, cells
    return None


def _speed_slot_glyphs_fit(
    font: _Font,
    tri_mask: np.ndarray,
    crop_s: tuple[int, int, int, int],
    *,
    left: float,
    top: float,
    width: float,
    size: float,
    scale_x: float,
    pen: float,
    scale: float,
    y_top: float,
    y_bot: float,
    s_slope: float,
    s_lo: float,
    s_hi: float,
) -> bool:
    x0, y0, x1, y1 = crop_s
    for ch in _DIGITS:
        cx, cy, _, _, _ = _vfont_glyph_xy(
            font, ch, left=left, top=top, width=width, size=size, align="Right", scale_x=scale_x, pen=pen
        )
        sx_pts, sy_pts = cx * scale, cy * scale
        if sx_pts.min() < x0 or sx_pts.max() > x1 or sy_pts.min() < y0 or sy_pts.max() > y1:
            return False
        cov = _vfont_coverage(
            font,
            ch,
            crop_s,
            left=left,
            top=top,
            width=width,
            size=size,
            align="Right",
            scale_x=scale_x,
            opacity=1.0,
            scale=scale,
            pen=pen,
        )
        lit = cov > 0.5
        if not lit.any():
            return False
        yy, xx = np.nonzero(lit)
        if not tri_mask[yy, xx].all():
            return False
        px = (xx + x0 + 0.5) / scale
        py = (yy + y0 + 0.5) / scale
        ps = px + s_slope * py
        if (py < y_top).any() or (py > y_bot).any() or (ps < s_lo).any() or (ps > s_hi).any():
            return False
    return True


def _valid_dsf_gearbox(vo3d_data: bytes | None) -> bool:
    """Confirm DSF's gearbox count stays inside 1..6 forward gears with reverse < 0.

    Gear 7 would add float32(7) * float32(1/7) == 1.0 to V, wrapping onto R.
    Note: at Panel.bind time (cockpit/interior.py), `vo3d_data` is the host's VO3D
    before handling.apply runs later in port_car.
    """
    if vo3d_data is None:
        return True
    from dsfforza.build import handling

    try:
        vo3d = handling.VO3D.parse(vo3d_data)
    except (ValueError, struct.error):
        return False
    count = vo3d.get(282)
    rev = vo3d.get(275)
    if count is None or rev is None or not math.isfinite(count) or not count.is_integer():
        return False
    n = int(count)
    if not (1 <= n <= handling.MAX_GEARS) or not (math.isfinite(rev) and rev < 0):
        return False
    return all((r := vo3d.get(276 + i)) is not None and math.isfinite(r) and r > 0 for i in range(n))


@dataclass
class _StaticIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    uv: np.ndarray
    pixels: np.ndarray
    image: str | None


@dataclass
class _GearIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    uv: np.ndarray  # normalized into its 512x512 column
    col_x: int
    col_w: int
    scale: float
    cells: list[tuple[int, int, int]]
    tiles: list[np.ndarray]
    font: str = "DG2_LCD"


@dataclass
class _SpeedSlotColumn:
    ox: int
    oy: int
    col_w: int
    shift_v: int
    cells: list[tuple[int, int, int]]
    tiles: list[np.ndarray]  # 11 RGB tiles: blank, 0..9
    col_x: int = 0


@dataclass
class _SpeedIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    orig_xy: np.ndarray  # Canvas (x, y) matching sorted unique vertices of isl.subsection.indices[selected]
    use_mph: bool
    font: str
    slant_em: float
    comp_scale: float
    comp_ox: int
    comp_oy: int
    comp_pixels: np.ndarray
    comp_dst_x: int
    comp_dst_y: int
    digit_scale: float
    y_top: float
    y_bot: float
    s_slope: float
    s_edges: tuple[float, float, float, float]  # (s_2_lo, s_1_lo, s_0_lo, s_0_hi)
    columns: tuple[_SpeedSlotColumn, _SpeedSlotColumn, _SpeedSlotColumn]  # units, tens, hundreds


def _blit_strip_column(
    rgba: np.ndarray, col_x: int, col_w: int, cells: list[tuple[int, int, int]], tiles: list[np.ndarray]
) -> None:
    """Blit strip tiles into [col_x, col_x + col_w), clamped strictly inside each cell's [b0, b1) BC3 rows."""
    for (row_i, b0, b1), tile in zip(cells, tiles, strict=True):
        th, tw = tile.shape[:2]
        padded = np.empty((th, col_w, 3), np.uint8)
        padded[:, :tw] = tile
        if tw < col_w:
            padded[:, tw:] = tile[:, -1:]
        dst0, dst1 = max(row_i, b0), min(row_i + th, b1)
        if dst0 < dst1:
            rgba[dst0:dst1, col_x : col_x + col_w, :3] = padded[dst0 - row_i : dst1 - row_i]
        if b0 < dst0:
            rgba[b0:dst0, col_x : col_x + col_w, :3] = padded[0:1]
        if dst1 < b1:
            rgba[dst1:b1, col_x : col_x + col_w, :3] = padded[-1:]


def _blit_gear_column(rgba: np.ndarray, gear: _GearIsland) -> None:
    """Blit 7 gear tiles into [col_x, col_x + col_w), clamped strictly inside each cell's [b0, b1) BC3 rows."""
    _blit_strip_column(rgba, gear.col_x, gear.col_w, gear.cells, gear.tiles)


def _render_speed_slot_column(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts_2d: np.ndarray,
    block: tuple[_Font, float, float, float, float, float],
    slot_idx: int,
    *,
    digit_scale: float,
    y_top: float,
    y_bot: float,
    s_slope: float,
    s_lo: float,
    s_hi: float,
) -> _SpeedSlotColumn | None:
    font, left, top, w, sz, sx = block
    x_corners = [s_lo - s_slope * y_top, s_hi - s_slope * y_top, s_lo - s_slope * y_bot, s_hi - s_slope * y_bot]
    xmin_s, xmax_s = min(x_corners) * digit_scale, max(x_corners) * digit_scale
    ymin_s, ymax_s = y_top * digit_scale, y_bot * digit_scale
    ox, oy = math.floor(xmin_s - 1.0), math.floor(ymin_s - 1.0)
    x_end, y_end = math.ceil(xmax_s + 1.0), math.ceil(ymax_s + 1.0)
    tw, th = x_end - ox, y_end - oy
    col_w = ((tw + 3) // 4) * 4
    if ox < 0 or oy < 0 or x_end > math.ceil(_PAGE[0] * digit_scale) or y_end > math.ceil(_PAGE[1] * digit_scale):
        return None
    if col_w <= 0 or col_w > _SIZE:
        return None
    layout = _speed_cells_layout(ymin_s, ymax_s, oy)
    if layout is None:
        return None
    shift_v, cells = layout
    box_n = (
        max(0, math.floor(ox / digit_scale)),
        max(0, math.floor(oy / digit_scale)),
        min(_PAGE[0], math.ceil(x_end / digit_scale)),
        min(_PAGE[1], math.ceil(y_end / digit_scale)),
    )
    crop_s = (ox, oy, x_end, y_end)
    tri_mask = _mask(pts_2d * digit_scale - (ox, oy), tw, th)
    step = sz * font.glyphs["0"].advance
    pen = round(w - step) - slot_idx * step
    if not _speed_slot_glyphs_fit(
        font,
        tri_mask,
        crop_s,
        left=left,
        top=top,
        width=w,
        size=sz,
        scale_x=sx,
        pen=pen,
        scale=digit_scale,
        y_top=y_top,
        y_bot=y_bot,
        s_slope=s_slope,
        s_lo=s_lo,
        s_hi=s_hi,
    ):
        return None
    # Driver.exe FUN_00891670 (0x008917A1..0x008918E0) sets offset_add = 23/256 only after the
    # first nonzero digit, so at 0 mph it writes 0.0f for all places including units (comp=0),
    # while 10/20/... writes 1*23/256 (cell 1) and mod_dash.cpp writes 1*23/256 at 0 km/h.
    # Putting '0' in cell 0 of the units column (slot_idx == 0, matching vanilla MP4-12C's
    # 0,0,1..9 strip) shows "  0" at rest while keeping cell 0 blank on tens and hundreds.
    chars = ("0", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9") if slot_idx == 0 else _SPEED_CHARS
    tiles: list[np.ndarray] = []
    for ch in chars:
        st = _make_eval_state(
            crop_s,
            box_n,
            digit_scale,
            fonts,
            all_fonts,
            page_ctx,
            resolve,
            speed_slot=slot_idx,
            speed_char=ch,
        )
        if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None or len(st.speed_blocks) != 1:
            return None
        if digit_scale not in (1.0, 0.5) and st.used_image:
            return None
        tiles.append(st.rgb)
    return _SpeedSlotColumn(ox, oy, col_w, shift_v, cells, tiles)


def _pack_speed_comp(comp_w: int, comp_h: int, right_x: int, static: _StaticIsland | None) -> tuple[int, int] | None:
    if right_x < 0:
        return None
    if static is None:
        return (0, 0) if comp_w <= right_x and comp_h <= _SIZE else None
    sh, sw = static.pixels.shape[:2]
    if sw > right_x:
        return None
    if comp_w <= right_x and sh + comp_h <= _SIZE:
        return (0, sh)
    if sw + comp_w <= right_x and comp_h <= _SIZE:
        return (sw, 0)
    return None


def _speed_island(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    section: str,
    sub: carbin.SubSection,
    selected: np.ndarray,
    static_hit: _StaticIsland | None,
    right_limit: int,
) -> _SpeedIsland | None:
    """One verified right-aligned monospace `{Binding Speed}` island, packed alongside static/gear."""
    try:
        return _speed_island_inner(
            page,
            resolve,
            fonts,
            all_fonts,
            xy,
            triangles,
            section=section,
            sub=sub,
            selected=selected,
            static_hit=static_hit,
            right_limit=right_limit,
        )
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _try_speed_digit_scale(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts: np.ndarray,
    block: tuple[_Font, float, float, float, float, float],
    metrics: _SpeedFontMetrics,
    *,
    digit_scale: float,
    comp_w: int,
    comp_h: int,
    right_limit: int,
    static_hit: _StaticIsland | None,
) -> (
    tuple[float, float, float, tuple[float, float, float, float], tuple[_SpeedSlotColumn, ...], tuple[int, int]] | None
):
    font, left, top, w, sz, sx = block
    baseline = top + sz * font.ascent
    s_slope = sx * metrics.slant_em
    step_local = sz * metrics.advance
    pen_0 = round(w - step_local)
    centre = w / 2.0
    s_orig_0 = left + centre + sx * (pen_0 - centre) + s_slope * baseline
    s_slot_w = sx * step_local
    s_0_lo = s_orig_0 + sx * sz * (metrics.u_min - metrics.gap_em / 2.0)
    s_0_hi = s_orig_0 + sx * sz * (metrics.u_max + metrics.gap_em / 2.0)
    s_edges = (s_0_lo - 2.0 * s_slot_w, s_0_lo - s_slot_w, s_0_lo, s_0_hi)
    y_top = (baseline - sz * metrics.y_max) - 1.0 / digit_scale
    y_bot = (baseline - sz * metrics.y_min) + 1.0 / digit_scale
    if not _slots_covered_by_triangles(pts, y_top, y_bot, s_slope, s_edges):
        return None
    slot_bounds = [(s_edges[2], s_edges[3]), (s_edges[1], s_edges[2]), (s_edges[0], s_edges[1])]
    cols: list[_SpeedSlotColumn] = []
    for k, (slo, shi) in enumerate(slot_bounds):
        col = _render_speed_slot_column(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            pts,
            block,
            k,
            digit_scale=digit_scale,
            y_top=y_top,
            y_bot=y_bot,
            s_slope=s_slope,
            s_lo=slo,
            s_hi=shi,
        )
        if col is None:
            return None
        cols.append(col)
    total_col_w = sum(c.col_w for c in cols)
    comp_dst = _pack_speed_comp(comp_w, comp_h, right_limit - total_col_w, static_hit)
    if comp_dst is None:
        return None
    cur_x = right_limit
    for col in cols:
        cur_x -= col.col_w
        col.col_x = cur_x
    return y_top, y_bot, s_slope, s_edges, (cols[0], cols[1], cols[2]), comp_dst


def _speed_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    section: str,
    sub: carbin.SubSection,
    selected: np.ndarray,
    static_hit: _StaticIsland | None,
    right_limit: int,
) -> _SpeedIsland | None:
    use_mph = _page_use_mph(page)
    if use_mph is None or not _consistent_uv_winding(xy, triangles):
        return None
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    page_ctx = _page_context(page)

    for comp_scale in (1.0, 0.5):
        ox = (math.floor(float(lo_n[0] * comp_scale) - 1.0) // 4) * 4
        oy = (math.floor(float(lo_n[1] * comp_scale) - 1.0) // 4) * 4
        x_end = ((math.ceil(float(hi_n[0] * comp_scale) + 1.0) + 3) // 4) * 4
        y_end = ((math.ceil(float(hi_n[1] * comp_scale) + 1.0) + 3) // 4) * 4
        if ox < 0 or oy < 0 or x_end > int(_PAGE[0] * comp_scale) or y_end > int(_PAGE[1] * comp_scale):
            continue
        comp_w, comp_h = x_end - ox, y_end - oy
        if comp_w <= 0 or comp_h <= 0 or comp_w > right_limit or comp_h > _SIZE:
            continue
        box_n = (int(ox / comp_scale), int(oy / comp_scale), int(x_end / comp_scale), int(y_end / comp_scale))
        crop_s = (ox, oy, x_end, y_end)
        probe = _make_eval_state(crop_s, box_n, comp_scale, fonts, all_fonts, page_ctx, resolve, speed_slot=-1)
        if not _eval_node(root, root, 0.0, 0.0, probe) or probe.rgb is None or len(probe.speed_blocks) != 1:
            continue
        block = probe.speed_blocks[0]
        font, _, _, _, sz, _ = block
        metrics = _speed_font_metrics(font)
        if metrics is None:
            continue
        h_ink_nat = sz * (metrics.y_max - metrics.y_min)
        cand_scales = [1.0, 0.5]
        # When 0.5x ink height exceeds the 39-texel guaranteed phase-independent interior of
        # the 42-texel BC3-disjoint cell (42 - 1 integer row phase - 2 +/-1 texel padding),
        # evaluate the exact analytical vector scale (39.0 / h_ink_nat) if no raster Image overlaps.
        if h_ink_nat * 0.5 > 39.0:
            cand_scales.append(39.0 / h_ink_nat)
        for digit_scale in cand_scales:
            built = _try_speed_digit_scale(
                root,
                page_ctx,
                resolve,
                fonts,
                all_fonts,
                pts,
                block,
                metrics,
                digit_scale=digit_scale,
                comp_w=comp_w,
                comp_h=comp_h,
                right_limit=right_limit,
                static_hit=static_hit,
            )
            if built is None:
                continue
            y_top, y_bot, s_slope, s_edges, cols, comp_dst = built
            used = np.unique(triangles)
            return _SpeedIsland(
                section=section,
                subsection=sub,
                selected=selected,
                orig_xy=xy[used],
                use_mph=use_mph,
                font=font.family,
                slant_em=metrics.slant_em,
                comp_scale=comp_scale,
                comp_ox=ox,
                comp_oy=oy,
                comp_pixels=probe.rgb,
                comp_dst_x=comp_dst[0],
                comp_dst_y=comp_dst[1],
                digit_scale=digit_scale,
                y_top=y_top,
                y_bot=y_bot,
                s_slope=s_slope,
                s_edges=s_edges,
                columns=cols,
            )
    return None


def _slice_tris_into_grid(
    section: carbin.Section, isl: _SpeedIsland, orig_verts: np.ndarray, chosen: np.ndarray
) -> tuple[list[np.ndarray], list[list[np.ndarray]], list[float]]:
    y_bands = ((None, isl.y_top), (isl.y_top, isl.y_bot), (isl.y_bot, None))
    s2, s1, s0, s_hi = isl.s_edges
    s_bands = ((None, s2), (s2, s1), (s1, s0), (s0, s_hi), (s_hi, None))
    comp_polys: list[np.ndarray] = []
    digit_polys: list[list[np.ndarray]] = [[], [], []]
    digit_areas = [0.0, 0.0, 0.0]

    for tri in chosen:
        v_idx = np.searchsorted(orig_verts, tri)
        xy_tri = isl.orig_xy[v_idx]
        p3_tri = np.asarray([section.lod0_vertices[int(vi)].position for vi in tri], dtype=float)
        poly5 = np.hstack((xy_tri, p3_tri))
        for iy, (ylo, yhi) in enumerate(y_bands):
            y_clipped = _clip_poly_cell(poly5, ylo, yhi, isl.s_slope, None, None)
            if len(y_clipped) < 3:
                continue
            for is_idx, (slo, shi) in enumerate(s_bands):
                cell_poly = _clip_poly_cell(y_clipped, None, None, isl.s_slope, slo, shi)
                if len(cell_poly) < 3:
                    continue
                if iy == 1 and is_idx in (1, 2, 3):
                    slot_k = 3 - is_idx  # is_idx 3->0 (units), 2->1 (tens), 1->2 (hundreds)
                    digit_polys[slot_k].append(cell_poly)
                    digit_areas[slot_k] += _poly_area_2d(cell_poly)
                else:
                    comp_polys.append(cell_poly)
    return comp_polys, digit_polys, digit_areas


def _slice_speed_island(
    section: carbin.Section, isl: _SpeedIsland, visible_tris: np.ndarray | None = None
) -> tuple[list[digital_dash.Quad], int] | None:
    """Verify strict 3D planarity and slice visible island triangles into zero-T-junction complement + 3 digit quads."""
    orig_indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
    orig_verts = np.unique(orig_indices[isl.selected])
    if visible_tris is None:
        chosen = orig_indices[isl.selected]
    else:
        keep = np.isin(visible_tris[:, 0], orig_verts)
        if not keep.any():
            return None
        chosen = visible_tris[keep]
    used_verts = np.unique(chosen)
    pos3_all = np.asarray([section.lod0_vertices[i].position for i in used_verts], dtype=float)
    if not _is_planar_3d(pos3_all):
        return None

    comp_polys, digit_polys, digit_areas = _slice_tris_into_grid(section, isl, orig_verts, chosen)
    s2, s1, s0, s_hi = isl.s_edges
    h = isl.y_bot - isl.y_top
    expected = [(s_hi - s0) * h, (s0 - s1) * h, (s1 - s2) * h]
    if visible_tris is None:
        if any(abs(a - e) > 1e-4 * e for a, e in zip(digit_areas, expected, strict=True)):
            return None
    elif any(a > e * (1.0 + 1e-4) for a, e in zip(digit_areas, expected, strict=True)):
        return None

    quads: list[digital_dash.Quad] = []
    total_tris = 0
    comp_q, comp_n = _emit_sliced_quad(
        comp_polys,
        digital_dash.STATIC,
        isl.comp_scale,
        isl.comp_ox,
        isl.comp_oy,
        isl.comp_dst_x,
        isl.comp_dst_y,
    )
    if comp_q is not None:
        quads.append(comp_q)
        total_tris += comp_n
    slots = digital_dash.SPEED_DIGITS if isl.use_mph else digital_dash.KMH_DIGITS
    for k in range(_SPEED_SLOTS):
        col = isl.columns[k]
        dq, dn = _emit_sliced_quad(digit_polys[k], slots[k], isl.digit_scale, col.ox, col.oy, col.col_x, col.shift_v)
        if dq is None:
            if visible_tris is None:
                return None
            continue
        quads.append(dq)
        total_tris += dn
    if not quads:
        return None
    return quads, total_tris


def _bind_speed(
    sections: list, speed: _SpeedIsland, rgba: np.ndarray, quads: list, removed: dict[tuple[int, int], np.ndarray]
) -> int:
    found = _locate_island(sections, speed)
    if found is None:
        return 0
    si, ui = found
    section = sections[si]
    sub = section.subsections[ui]
    indices = np.asarray(speed.subsection.indices).reshape(-1, 3)
    vertices = np.unique(indices[speed.selected])
    visible = np.asarray(sub.indices).reshape(-1, 3)
    keep = np.isin(visible[:, 0], vertices)
    if not keep.any():
        return 0
    sliced = _slice_speed_island(section, speed, visible)
    if sliced is None:
        return 0
    s_quads, s_tris = sliced
    prev = removed.get((si, ui))
    removed[si, ui] = keep if prev is None else (prev | keep)
    quads.extend(s_quads)
    ch, cw = speed.comp_pixels.shape[:2]
    dx, dy = speed.comp_dst_x, speed.comp_dst_y
    rgba[dy : dy + ch, dx : dx + cw, :3] = speed.comp_pixels
    for col in speed.columns:
        _blit_strip_column(rgba, col.col_x, col.col_w, col.cells, col.tiles)
    return s_tris
