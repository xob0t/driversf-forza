"""Gear and speed digit layouts, atlas packing, mesh slicing and binding."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import dash_tracks, digital_dash
from dsfforza.convert.fh4_gauges.canvas import (
    _eval_node,
    _gear_block_box,
    _make_eval_state,
    _needle_swept_annulus,
    _pad_box_bc3,
    _speed_geometry,
    _SpeedBlock,
    _text_clear_of_needle,
    _text_node_outside_box,
)
from dsfforza.convert.fh4_gauges.geometry import (
    _box_clear_of_annulus,
    _boxes_disjoint,
    _clamped_bc3_crop,
    _clip_poly_cell,
    _consistent_uv_winding,
    _emit_sliced_quad,
    _emit_sliced_quad_uv4,
    _locate_island,
    _pad_clamped_rgb,
    _poly_area_2d,
    _slice_tris_into_cutouts,
    _slots_covered_by_triangles,
    _tri_area_3d,
    _wrapped_bc3_tiles,
)
from dsfforza.convert.fh4_gauges.needle import (
    _build_needle_dict,
    _needle_plane,
    _NeedleIsland,
    _NeedlePlan,
    _pack_static_box,
    _swept_disk_mask_clear,
    _validate_needle_hit,
)
from dsfforza.convert.fh4_gauges.resources import (
    _DIGIT_STEP,
    _DIGITS,
    _GEAR_CHARS,
    _GEAR_STEP,
    _GEAR_VALUES,
    _LOCAL,
    _PAGE,
    _SIZE,
    _SPEED_CHARS,
    _SPEED_SLOTS,
    _UI,
    _blit_padded_rgb,
    _Font,
    _gear_max_cell_px,
    _glyph_contour_xy,
    _mask,
    _speed_font_metrics,
    _speed_max_ink_px,
    _SpeedFontMetrics,
    _transform_xy,
    _vfont_coverage,
    _vfont_glyph_xy,
)
from dsfforza.convert.fh4_gauges.storyboards import _AnalogGearPlan, _page_context, _TachPlan
from dsfforza.convert.fh4_gauges.tach import (
    _apply_static_op_srgb,
    _build_tach_island_layers,
    _eval_tach_node,
    _layer_key,
    _TachEvalState,
)
from dsfforza.formats import carbin


def _gear_cells_layout(
    ymin_s: float, ymax_s: float, oy: int, *, atlas_h: int = _SIZE
) -> list[tuple[int, int, int]] | None:
    """Return 7 (row_i, block_row_start, block_row_end) tuples if all 4x4 BC3 block rows are disjoint."""
    used: set[int] = set()
    cells: list[tuple[int, int, int]] = []
    for i in range(len(_GEAR_CHARS)):
        dv = float(np.float32(i) * _GEAR_STEP) * atlas_h
        row_i = round(dv)
        # +/-1 texel covers bilinear (0.5), f16 UV quantization (<=0.25) and sub-texel shift.
        lo = (ymin_s - oy) + dv - 1.0
        hi = (ymax_s - oy) + dv + 1.0
        b0 = math.floor(lo) // 4
        b1 = (math.ceil(hi) + 3) // 4
        if b0 < 0 or b1 > atlas_h // 4:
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
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
):
    """One isolated verified-font live gear island rendered for R,1-6, fitting 7 BC3-isolated cells."""
    try:
        return _gear_island_inner(page, resolve, fonts, all_fonts, xy, triangles, atlas_w=atlas_w, atlas_h=atlas_h)
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _gear_candidate_scales(h_nat: float, *, atlas_h: int = _SIZE) -> list[float]:
    max_cell = _gear_max_cell_px(atlas_h)
    scales = [1.0, 0.5]
    if h_nat * 0.5 > max_cell:
        scales.append(max_cell / h_nat)
    return scales


def _gear_crop_and_cells(
    lo_n: np.ndarray,
    hi_n: np.ndarray,
    scale: float,
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int], int, list[tuple[int, int, int]]] | None:
    xmin_s, ymin_s = float(lo_n[0] * scale), float(lo_n[1] * scale)
    xmax_s, ymax_s = float(hi_n[0] * scale), float(hi_n[1] * scale)
    ox, oy = math.floor(xmin_s - 1.0), math.floor(ymin_s - 1.0)
    x_end, y_end = math.ceil(xmax_s + 1.0), math.ceil(ymax_s + 1.0)
    tw = x_end - ox
    col_w = ((tw + 3) // 4) * 4
    if (
        ox < 0
        or oy < 0
        or x_end > math.ceil(_PAGE[0] * scale)
        or y_end > math.ceil(_PAGE[1] * scale)
        or col_w > atlas_w
    ):
        return None
    cells = _gear_cells_layout(ymin_s, ymax_s, oy, atlas_h=atlas_h)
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
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
):
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    page_ctx = _page_context(page)
    for scale in _gear_candidate_scales(float(hi_n[1] - lo_n[1]), atlas_h=atlas_h):
        geom = _gear_crop_and_cells(lo_n, hi_n, scale, atlas_w=atlas_w, atlas_h=atlas_h)
        if geom is None:
            continue
        crop_s, box_n, col_w, cells = geom
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        probe = _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, "1")
        if not _eval_node(root, root, 0.0, 0.0, probe) or probe.rgb is None or len(probe.gear_blocks) != 1:
            continue
        font, left, top, w, sz, align, sx, transform = probe.gear_blocks[0]
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        if not _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale, transform):
            continue
        tiles = []
        for ch in _GEAR_CHARS:
            st = _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, ch)
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None:
                tiles = []
                break
            tiles.append(st.rgb)
        if len(tiles) == len(_GEAR_CHARS) and any(not np.array_equal(t, tiles[0]) for t in tiles[1:]):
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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
):
    """One live AnalogGear storyboard island rendered across DSF's 7 GEAR states (-1, 1..6)."""
    try:
        return _analog_gear_island_inner(
            page,
            resolve,
            fonts,
            all_fonts,
            analog_gear,
            xy,
            triangles,
            max_scale=max_scale,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _gear_block_sig(block: tuple) -> tuple:
    font, left, top, w, sz, align, sx, transform = block
    t_bytes = transform.tobytes() if transform is not None else b""
    return (font.family, left, top, w, sz, align, sx, t_bytes)


def _merge_single_gear_block(cur: tuple | None, blocks: list | None) -> tuple[bool, tuple | None]:
    """Track at most one consistent `{Binding Gear}` block across 7 AnalogGear states."""
    if not blocks:
        return True, cur
    if len(blocks) > 1:
        return False, None
    blk = blocks[0]
    if cur is not None and _gear_block_sig(cur) != _gear_block_sig(blk):
        return False, None
    return True, blk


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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
):
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    page_ctx = _page_context(page)
    for scale in (s for s in _gear_candidate_scales(float(hi_n[1] - lo_n[1]), atlas_h=atlas_h) if s <= max_scale):
        geom = _gear_crop_and_cells(lo_n, hi_n, scale, atlas_w=atlas_w, atlas_h=atlas_h)
        if geom is None:
            continue
        crop_s, box_n, col_w, cells = geom
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        tiles: list[np.ndarray] = []
        total_hits = 0
        gear_block: tuple | None = None
        skipped: dict[int, tuple[ET.Element, float, float, np.ndarray | None]] = {}
        last_st = None
        for ch, g in zip(_GEAR_CHARS, _GEAR_VALUES, strict=True):
            st = _make_eval_state(
                crop_s,
                box_n,
                scale,
                fonts,
                all_fonts,
                page_ctx,
                resolve,
                gear_char=ch,
                analog_gear=analog_gear,
                analog_t=analog_gear.seek_pct(g),
            )
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None or st.speed_blocks:
                tiles = []
                break
            ok_gb, gear_block = _merge_single_gear_block(gear_block, st.gear_blocks)
            if not ok_gb:
                tiles = []
                break
            total_hits += st.analog_hits
            for tn, tpx, tpy, tm in st.skipped_texts or ():
                skipped.setdefault(id(tn), (tn, tpx, tpy, tm))
            last_st = st
            tiles.append(st.rgb)
        if len(tiles) != len(_GEAR_VALUES) or (total_hits == 0 and gear_block is None):
            continue
        if len({t.tobytes() for t in tiles}) < 2:
            continue
        stack = np.stack(tiles, axis=0)
        diff_mask = np.any(stack != stack[0], axis=(0, 3))
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        live_mask = diff_mask & tri_mask
        if not np.any(live_mask):
            continue
        if gear_block is not None:
            font, left, top, w, sz, align, sx, transform = gear_block
            if not _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale, transform):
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
                _text_node_outside_box(tn, tpx, tpy, last_st, diff_box, use_font_y_bounds=True, parent_m=tm)
                for tn, tpx, tpy, tm in skipped.values()
            ):
                continue
        font_label = gear_block[0].family if gear_block is not None else "AnalogGear"
        return font_label, scale, (ox, oy, col_w), cells, tiles
    return None


def _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale, transform=None) -> bool:
    x0, y0, x1, y1 = crop_s
    for ch in _GEAR_CHARS:
        cx, cy, _, _, _ = _vfont_glyph_xy(
            font, ch, left=left, top=top, width=w, size=sz, align=align, scale_x=sx, transform=transform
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
            width=w,
            size=sz,
            align=align,
            scale_x=sx,
            opacity=1.0,
            scale=scale,
            transform=transform,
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


def _speed_cells_layout(
    ymin_s: float, ymax_s: float, oy: int, *, atlas_h: int = _SIZE
) -> tuple[int, list[tuple[int, int, int]]] | None:
    """Find shift_v in (2, 1, 0) giving 11 pairwise-disjoint 4x4 BC3 block rows at DIGIT_PITCH = 23/256."""
    for shift_v in (2, 1, 0):
        used: set[int] = set()
        cells: list[tuple[int, int, int]] = []
        ok = True
        for i in range(len(_SPEED_CHARS)):
            dv = float(np.float32(i) * _DIGIT_STEP) * atlas_h
            row_i = round(dv) + shift_v
            lo = (ymin_s - oy) + shift_v + dv - 1.0
            hi = (ymax_s - oy) + shift_v + dv + 1.0
            b0 = math.floor(lo) // 4
            b1 = (math.ceil(hi) + 3) // 4
            if b0 < 0 or b1 > atlas_h // 4:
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
    transform: np.ndarray | None = None,
) -> bool:
    x0, y0, x1, y1 = crop_s
    centre = width / 2.0
    baseline = top + size * font.ascent
    for ch in _DIGITS:
        # Check the exact d >= 0 glyph interior contour (PS 0x56c9970 fades to alpha == 0 at
        # 0.5 output pixels outside d = 0, well inside the 2-px crop margin, whereas exterior
        # d < 0 AA skirt triangle vertices can extend > 2 px on large native-scale fonts).
        contour = _glyph_contour_xy(font.glyphs[ch].triangles)
        if contour is None:
            return False
        gx, gy = contour
        cx, cy = _transform_xy(left + centre + scale_x * (pen - centre + size * gx), baseline - size * gy, transform)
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
            transform=transform,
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
    block: _SpeedBlock,
    slot_idx: int,
    *,
    digit_scale: float,
    y_top: float,
    y_bot: float,
    s_slope: float,
    s_lo: float,
    s_hi: float,
    needle_targets: frozenset[str] = frozenset(),
    skip_gear: bool = False,
    analog_gear: _AnalogGearPlan | None = None,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _SpeedSlotColumn | None:
    font, left, top, w, sz, sx, transform = block
    x_corners = [s_lo - s_slope * y_top, s_hi - s_slope * y_top, s_lo - s_slope * y_bot, s_hi - s_slope * y_bot]
    xmin_s, xmax_s = min(x_corners) * digit_scale, max(x_corners) * digit_scale
    ymin_s, ymax_s = y_top * digit_scale, y_bot * digit_scale
    ox, oy = math.floor(xmin_s - 1.0), math.floor(ymin_s - 1.0)
    x_end, y_end = math.ceil(xmax_s + 1.0), math.ceil(ymax_s + 1.0)
    tw, th = x_end - ox, y_end - oy
    col_w = ((tw + 3) // 4) * 4
    if ox < 0 or oy < 0 or x_end > math.ceil(_PAGE[0] * digit_scale) or y_end > math.ceil(_PAGE[1] * digit_scale):
        return None
    if col_w <= 0 or col_w > atlas_w:
        return None
    layout = _speed_cells_layout(ymin_s, ymax_s, oy, atlas_h=atlas_h)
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
        transform=transform,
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
            needle_targets=needle_targets,
            skip_gear=skip_gear,
            analog_gear=analog_gear,
            analog_t=analog_gear.seek_pct(1) if analog_gear is not None else None,
        )
        if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None or len(st.speed_blocks) != 1:
            return None
        if digit_scale not in (1.0, 0.5) and st.used_image:
            return None
        tiles.append(st.rgb)
    return _SpeedSlotColumn(ox, oy, col_w, shift_v, cells, tiles)


def _pack_speed_comp(
    comp_w: int, comp_h: int, right_x: int, static: _StaticIsland | None, *, atlas_h: int = _SIZE
) -> tuple[int, int] | None:
    if right_x < 0:
        return None
    if static is None:
        return (0, 0) if comp_w <= right_x and comp_h <= atlas_h else None
    sh, sw = static.pixels.shape[:2]
    if sw > right_x:
        return None
    if comp_w <= right_x and sh + comp_h <= atlas_h:
        return (0, sh)
    if sw + comp_w <= right_x and comp_h <= atlas_h:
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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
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
    block: _SpeedBlock,
    metrics: _SpeedFontMetrics,
    *,
    digit_scale: float,
    comp_w: int,
    comp_h: int,
    right_limit: int,
    static_hit: _StaticIsland | None,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> (
    tuple[float, float, float, tuple[float, float, float, float], tuple[_SpeedSlotColumn, ...], tuple[int, int]] | None
):
    ink_top, ink_bot, s_slope, s_edges = _speed_geometry(block, metrics)
    y_top = ink_top - 1.0 / digit_scale
    y_bot = ink_bot + 1.0 / digit_scale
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
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if col is None:
            return None
        cols.append(col)
    total_col_w = sum(c.col_w for c in cols)
    comp_dst = _pack_speed_comp(comp_w, comp_h, right_limit - total_col_w, static_hit, atlas_h=atlas_h)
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
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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

    max_ink = _speed_max_ink_px(atlas_h)
    for comp_scale in (1.0, 0.5):
        ox = (math.floor(float(lo_n[0] * comp_scale) - 1.0) // 4) * 4
        oy = (math.floor(float(lo_n[1] * comp_scale) - 1.0) // 4) * 4
        x_end = ((math.ceil(float(hi_n[0] * comp_scale) + 1.0) + 3) // 4) * 4
        y_end = ((math.ceil(float(hi_n[1] * comp_scale) + 1.0) + 3) // 4) * 4
        if ox < 0 or oy < 0 or x_end > int(_PAGE[0] * comp_scale) or y_end > int(_PAGE[1] * comp_scale):
            continue
        comp_w, comp_h = x_end - ox, y_end - oy
        if comp_w <= 0 or comp_h <= 0 or comp_w > right_limit or comp_h > atlas_h:
            continue
        box_n = (int(ox / comp_scale), int(oy / comp_scale), int(x_end / comp_scale), int(y_end / comp_scale))
        crop_s = (ox, oy, x_end, y_end)
        probe = _make_eval_state(crop_s, box_n, comp_scale, fonts, all_fonts, page_ctx, resolve, speed_slot=-1)
        if not _eval_node(root, root, 0.0, 0.0, probe) or probe.rgb is None or len(probe.speed_blocks) != 1:
            continue
        block = probe.speed_blocks[0]
        font = block[0]
        metrics = _speed_font_metrics(font)
        if metrics is None:
            continue
        ink_top, ink_bot, _, _ = _speed_geometry(block, metrics)
        h_ink_nat = ink_bot - ink_top
        cand_scales = [1.0, 0.5]
        if h_ink_nat * 0.5 > max_ink:
            cand_scales.append(max_ink / h_ink_nat)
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
                atlas_w=atlas_w,
                atlas_h=atlas_h,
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
) -> tuple[list[np.ndarray], list[list[np.ndarray]], list[float]] | None:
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
        if _poly_area_2d(xy_tri) <= 1e-9:
            if _tri_area_3d(p3_tri) <= 1e-12:
                continue
            return None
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
    section: carbin.Section,
    isl: _SpeedIsland,
    visible_tris: np.ndarray | None = None,
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[list[digital_dash.Quad], int] | None:
    """Slice visible island triangles in exact 5D barycentric coords into zero-T-junction complement + 3 digit quads."""
    orig_indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
    orig_verts = np.unique(orig_indices[isl.selected])
    if visible_tris is None:
        chosen = orig_indices[isl.selected]
    else:
        keep = np.isin(visible_tris[:, 0], orig_verts)
        if not keep.any():
            return None
        chosen = visible_tris[keep]

    grid = _slice_tris_into_grid(section, isl, orig_verts, chosen)
    if grid is None:
        return None
    comp_polys, digit_polys, digit_areas = grid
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
        atlas_w=atlas_w,
        atlas_h=atlas_h,
    )
    if comp_q is not None:
        quads.append(comp_q)
        total_tris += comp_n
    slots = digital_dash.SPEED_DIGITS if isl.use_mph else digital_dash.KMH_DIGITS
    for k in range(_SPEED_SLOTS):
        col = isl.columns[k]
        dq, dn = _emit_sliced_quad(
            digit_polys[k],
            slots[k],
            isl.digit_scale,
            col.ox,
            col.oy,
            col.col_x,
            col.shift_v,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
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
    sections: list,
    speed: _SpeedIsland,
    rgba: np.ndarray,
    quads: list,
    removed: dict[tuple[int, int], np.ndarray],
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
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
    sliced = _slice_speed_island(section, speed, visible, atlas_w=atlas_w, atlas_h=atlas_h)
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


# --- Tight-sliced Gear/AnalogGear & composite multi-feature single UV islands (#935 Part 9A-1) ---


@dataclass
class _GearCutout:
    font: str
    scale: float
    ox: int
    oy: int
    col_w: int
    col_x: int
    cells: list[tuple[int, int, int]]
    tiles: list[np.ndarray]
    box: tuple[float, float, float, float]  # (x0, y0, x1, y1) Canvas cutout


@dataclass
class _SpeedCutout:
    use_mph: bool
    font: str
    slant_em: float
    digit_scale: float
    y_top: float
    y_bot: float
    s_slope: float
    s_edges: tuple[float, float, float, float]
    columns: tuple[_SpeedSlotColumn, _SpeedSlotColumn, _SpeedSlotColumn]
    box: tuple[float, float, float, float]  # (x0, y0, x1, y1) Canvas AABB of 3 digit slots


@dataclass
class _CompositeIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    orig_xy: np.ndarray
    comp_scale: float
    comp_ox: int
    comp_oy: int
    comp_pixels: np.ndarray
    comp_dst_x: int
    comp_dst_y: int
    comp_padded: bool = False
    gear: _GearCutout | None = None
    speed: _SpeedCutout | None = None
    needles: tuple[_NeedleIsland, ...] = ()
    tach_range: tuple[int, int] | None = None


@dataclass
class _CompositeCandidate:
    item: tuple
    comp_scale: float
    crop_s: tuple[int, int, int, int]
    comp_pixels: np.ndarray
    gear: _GearCutout | None
    speed: _SpeedCutout | None
    needle_specs: tuple[tuple[_NeedlePlan, tuple[float, float], float, tuple, np.ndarray], ...]
    tach_layers: list[tuple[tuple[int, int, int, int], dash_tracks.Track, np.ndarray]] | None


def _render_tight_gear_cutout(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts: np.ndarray,
    block: tuple[_Font, float, float, float, float, str, float, np.ndarray | None],
    *,
    analog_gear: _AnalogGearPlan | None = None,
    needle_targets: frozenset[str] = frozenset(),
    speed_present: bool = False,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _GearCutout | None:
    font, left, top, w, sz, align, sx, transform = block
    gx0, gy0, gx1, gy1 = _gear_block_box(block)
    for scale in _gear_candidate_scales(gy1 - gy0, atlas_h=atlas_h):
        pad = 1.0 / scale
        cut_box = (
            max(0.0, gx0 - pad),
            max(0.0, gy0 - pad),
            min(float(_PAGE[0]), gx1 + pad),
            min(float(_PAGE[1]), gy1 + pad),
        )
        geom = _gear_crop_and_cells(
            np.array([cut_box[0], cut_box[1]]),
            np.array([cut_box[2], cut_box[3]]),
            scale,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if geom is None:
            continue
        crop_s, box_n, col_w, cells = geom
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        if not _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale, transform):
            continue
        tiles: list[np.ndarray] = []
        for ch, g in zip(_GEAR_CHARS, _GEAR_VALUES, strict=True):
            st = _make_eval_state(
                crop_s,
                box_n,
                scale,
                fonts,
                all_fonts,
                page_ctx,
                resolve,
                ch,
                analog_gear=analog_gear,
                analog_t=analog_gear.seek_pct(g) if analog_gear is not None else None,
                speed_slot=-1 if speed_present else None,
                needle_targets=needle_targets,
            )
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None or len(st.gear_blocks or ()) != 1:
                tiles = []
                break
            tiles.append(st.rgb)
        if len(tiles) == len(_GEAR_CHARS) and any(not np.array_equal(t, tiles[0]) for t in tiles[1:]):
            return _GearCutout(font.family, scale, ox, oy, col_w, 0, cells, tiles, cut_box)
    return None


def _render_tight_analog_gear_cutout(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    analog_gear: _AnalogGearPlan,
    pts: np.ndarray,
    diff_box: tuple[float, float, float, float],
    comp_scale: float,
    *,
    gear_block: tuple[_Font, float, float, float, float, str, float, np.ndarray | None] | None = None,
    needle_targets: frozenset[str] = frozenset(),
    speed_present: bool = False,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _GearCutout | None:
    target_box = diff_box
    if gear_block is not None:
        gbox = _gear_block_box(gear_block)
        target_box = (
            min(diff_box[0], gbox[0]),
            min(diff_box[1], gbox[1]),
            max(diff_box[2], gbox[2]),
            max(diff_box[3], gbox[3]),
        )
    pad = 1.0 / comp_scale
    cut_box = (
        max(0.0, target_box[0] - pad),
        max(0.0, target_box[1] - pad),
        min(float(_PAGE[0]), target_box[2] + pad),
        min(float(_PAGE[1]), target_box[3] + pad),
    )
    for scale in _gear_candidate_scales(cut_box[3] - cut_box[1], atlas_h=atlas_h):
        geom = _gear_crop_and_cells(
            np.array([cut_box[0], cut_box[1]]),
            np.array([cut_box[2], cut_box[3]]),
            scale,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if geom is None:
            continue
        crop_s, box_n, col_w, cells = geom
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        if gear_block is not None:
            font, left, top, w, sz, align, sx, transform = gear_block
            if not _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale, transform):
                continue
        tiles: list[np.ndarray] = []
        total_hits = 0
        seen_gb: tuple | None = gear_block
        skipped: dict[int, tuple[ET.Element, float, float, np.ndarray | None]] = {}
        last_st = None
        for ch, g in zip(_GEAR_CHARS, _GEAR_VALUES, strict=True):
            st = _make_eval_state(
                crop_s,
                box_n,
                scale,
                fonts,
                all_fonts,
                page_ctx,
                resolve,
                gear_char=ch if gear_block is not None else "",
                analog_gear=analog_gear,
                analog_t=analog_gear.seek_pct(g),
                speed_slot=-1 if speed_present else None,
                needle_targets=needle_targets,
                defer_skip_check=True,
            )
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None:
                tiles = []
                break
            if gear_block is None and st.gear_blocks:
                tiles = []
                break
            ok_gb, seen_gb = _merge_single_gear_block(seen_gb, st.gear_blocks)
            if not ok_gb:
                tiles = []
                break
            total_hits += st.analog_hits
            for tn, tpx, tpy, tm in st.skipped_texts or ():
                skipped.setdefault(id(tn), (tn, tpx, tpy, tm))
            last_st = st
            tiles.append(st.rgb)
        if len(tiles) != len(_GEAR_VALUES) or total_hits == 0 or len({t.tobytes() for t in tiles}) < 2:
            continue
        stack = np.stack(tiles, axis=0)
        live_mask = np.any(stack != stack[0], axis=(0, 3)) & tri_mask
        if not np.any(live_mask):
            continue
        if skipped and last_st is not None:
            pbox = _pad_box_bc3(target_box, scale)
            in_tile = [
                (tn, tpx, tpy, tm)
                for tn, tpx, tpy, tm in skipped.values()
                if not _text_node_outside_box(tn, tpx, tpy, last_st, box_n, use_font_y_bounds=True, parent_m=tm)
            ]
            if not all(
                _text_node_outside_box(tn, tpx, tpy, last_st, pbox, use_font_y_bounds=True, parent_m=tm)
                for tn, tpx, tpy, tm in in_tile
            ):
                continue
        font_label = gear_block[0].family if gear_block is not None else "AnalogGear"
        return _GearCutout(font_label, scale, ox, oy, col_w, 0, cells, tiles, cut_box)
    return None


def _render_speed_cutout(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts: np.ndarray,
    block: _SpeedBlock,
    *,
    use_mph: bool,
    needle_targets: frozenset[str] = frozenset(),
    skip_gear: bool = False,
    analog_gear: _AnalogGearPlan | None = None,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _SpeedCutout | None:
    font = block[0]
    metrics = _speed_font_metrics(font)
    if metrics is None:
        return None
    ink_top, ink_bot, s_slope, s_edges = _speed_geometry(block, metrics)
    h_ink_nat = ink_bot - ink_top
    max_ink = _speed_max_ink_px(atlas_h)
    cand_scales = [1.0, 0.5]
    if h_ink_nat * 0.5 > max_ink:
        cand_scales.append(max_ink / h_ink_nat)
    for digit_scale in cand_scales:
        y_top = ink_top - 1.0 / digit_scale
        y_bot = ink_bot + 1.0 / digit_scale
        if not _slots_covered_by_triangles(pts, y_top, y_bot, s_slope, s_edges):
            continue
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
                needle_targets=needle_targets,
                skip_gear=skip_gear,
                analog_gear=analog_gear,
                atlas_w=atlas_w,
                atlas_h=atlas_h,
            )
            if col is None:
                cols = []
                break
            cols.append(col)
        if len(cols) == _SPEED_SLOTS:
            xs = (
                s_edges[0] - s_slope * y_top,
                s_edges[3] - s_slope * y_top,
                s_edges[0] - s_slope * y_bot,
                s_edges[3] - s_slope * y_bot,
            )
            sbox = (min(xs), y_top, max(xs), y_bot)
            return _SpeedCutout(
                use_mph, font.family, metrics.slant_em, digit_scale, y_top, y_bot, s_slope, s_edges, tuple(cols), sbox
            )
    return None


def _dilate_mask_1px(mask: np.ndarray) -> np.ndarray:
    """Expand a 2D boolean mask by 1 pixel in all 8 directions (covering bilinear filter support)."""
    if not np.any(mask):
        return mask
    pad = np.pad(mask, ((1, 1), (1, 1)), mode="constant", constant_values=False)
    h, w = mask.shape
    out = np.zeros_like(mask)
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            out |= pad[dy : dy + h, dx : dx + w]
    return out


def _eval_composite_backing_nontach(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts: np.ndarray,
    render_s: tuple[int, int, int, int],
    box_n: tuple[int, int, int, int],
    scale: float,
    *,
    analog_gear: _AnalogGearPlan | None,
    needle_targets: frozenset[str],
    allow_gear: bool,
    allow_speed: bool,
    tri_mask_override: np.ndarray | None = None,
):
    """Evaluate non-tach backing pass, optionally across 7 AnalogGear states."""
    if analog_gear is not None and allow_gear:
        tiles: list[np.ndarray] = []
        skipped: dict[int, tuple[ET.Element, float, float, np.ndarray | None]] = {}
        total_hits = 0
        gear_block: tuple | None = None
        gear_z: int | None = None
        ref_st = None
        for g in _GEAR_VALUES:
            st = _make_eval_state(
                render_s,
                box_n,
                scale,
                fonts,
                all_fonts,
                page_ctx,
                resolve,
                analog_gear=analog_gear,
                analog_t=analog_gear.seek_pct(g),
                speed_slot=-1 if allow_speed else None,
                skip_gear=True,
                needle_targets=needle_targets,
                defer_skip_check=True,
            )
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None:
                return None
            ok_gb, gear_block = _merge_single_gear_block(gear_block, st.gear_blocks)
            if not ok_gb:
                return None
            if st.gear_z is not None:
                gear_z = st.gear_z if gear_z is None else max(gear_z, st.gear_z)
            tiles.append(st.rgb)
            total_hits += st.analog_hits
            for tn, tpx, tpy, tm in st.skipped_texts or ():
                skipped.setdefault(id(tn), (tn, tpx, tpy, tm))
            if g == 1:
                ref_st = st
        if ref_st is None:
            return None
        ref_st.skipped_texts = list(skipped.values())
        ref_st.gear_blocks = [gear_block] if gear_block is not None else []
        ref_st.gear_z = gear_z
        diff_box = None
        if total_hits > 0 and len({t.tobytes() for t in tiles}) >= 2:
            rx0, ry0, rx1, ry1 = render_s
            tri_mask = (
                tri_mask_override
                if tri_mask_override is not None
                else _mask(pts * scale - (rx0, ry0), rx1 - rx0, ry1 - ry0)
            )
            stack = np.stack(tiles, axis=0)
            live = np.any(stack != stack[0], axis=(0, 3)) & tri_mask
            if np.any(live):
                ly, lx = np.nonzero(live)
                diff_box = (
                    (rx0 + int(lx.min())) / scale,
                    (ry0 + int(ly.min())) / scale,
                    (rx0 + int(lx.max()) + 1) / scale,
                    (ry0 + int(ly.max()) + 1) / scale,
                )
        return ref_st, ref_st.rgb, diff_box, None, None
    st = _make_eval_state(
        render_s,
        box_n,
        scale,
        fonts,
        all_fonts,
        page_ctx,
        resolve,
        speed_slot=-1 if allow_speed else None,
        skip_gear=allow_gear,
        needle_targets=needle_targets,
        defer_skip_check=True,
    )
    if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None:
        return None
    return st, st.rgb, None, None, None


def _analog_diff_box(
    tiles: list[np.ndarray],
    total_hits: int,
    tri_mask: np.ndarray,
    rx0: int,
    ry0: int,
    scale: float,
) -> tuple[float, float, float, float] | None:
    if total_hits <= 0 or len({t.tobytes() for t in tiles}) < 2:
        return None
    stack = np.stack(tiles, axis=0)
    live = np.any(stack != stack[0], axis=(0, 3)) & tri_mask
    if not np.any(live):
        return None
    ly, lx = np.nonzero(live)
    return (
        (rx0 + int(lx.min())) / scale,
        (ry0 + int(ly.min())) / scale,
        (rx0 + int(lx.max()) + 1) / scale,
        (ry0 + int(ly.max()) + 1) / scale,
    )


def _eval_composite_backing_tach(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts: np.ndarray,
    render_s: tuple[int, int, int, int],
    box_n: tuple[int, int, int, int],
    scale: float,
    tach_plan: _TachPlan,
    *,
    analog_gear: _AnalogGearPlan | None,
    needle_targets: frozenset[str],
    allow_gear: bool,
    allow_speed: bool,
    tri_mask_override: np.ndarray | None = None,
):
    """Evaluate composite TachOp backing pass (with optional AnalogGear / Gear / Speed / Needles)."""
    rx0, ry0, rx1, ry1 = render_s
    tri_mask = (
        tri_mask_override if tri_mask_override is not None else _mask(pts * scale - (rx0, ry0), rx1 - rx0, ry1 - ry0)
    )

    def run_one(ag_t: float | None):
        st = _make_eval_state(
            render_s,
            box_n,
            scale,
            fonts,
            all_fonts,
            page_ctx,
            resolve,
            analog_gear=analog_gear if ag_t is not None else None,
            analog_t=ag_t,
            speed_slot=-1 if allow_speed else None,
            skip_gear=allow_gear,
            needle_targets=needle_targets,
            defer_skip_check=True,
        )
        tst = _TachEvalState(st, tach_plan, [], composite=True)
        if not _eval_tach_node(root, root, 0.0, 0.0, (), tst) or not tst.has_base:
            return None
        built = _build_tach_island_layers(tst.ops, tach_plan, render_s, box_n, scale, tri_mask, allow_empty_live=True)
        return (st, tst, built) if built is not None else None

    if analog_gear is None or not allow_gear:
        out = run_one(None)
        if out is None:
            return None
        st, tst, (base_rgb, layers) = out
        return st, base_rgb, None, layers, tst

    tiles: list[np.ndarray] = []
    skipped: dict[int, tuple[ET.Element, float, float, np.ndarray | None]] = {}
    total_hits = 0
    gear_block: tuple | None = None
    gear_z: int | None = None
    ref = None
    ref_layer_sig = None
    for g in _GEAR_VALUES:
        out = run_one(analog_gear.seek_pct(g))
        if out is None:
            return None
        st, tst, (base_rgb, layers) = out
        ok_gb, gear_block = _merge_single_gear_block(gear_block, st.gear_blocks)
        if not ok_gb:
            return None
        if st.gear_z is not None:
            gear_z = st.gear_z if gear_z is None else max(gear_z, st.gear_z)
        sig = tuple(map(_layer_key, layers))
        if ref_layer_sig is not None and sig != ref_layer_sig:
            return None
        ref_layer_sig = sig
        tiles.append(base_rgb)
        total_hits += st.analog_hits
        for tn, tpx, tpy, tm in st.skipped_texts or ():
            skipped.setdefault(id(tn), (tn, tpx, tpy, tm))
        if g == 1:
            ref = (st, tst, base_rgb, layers)
    if ref is None:
        return None
    ref_st, ref_tst, ref_rgb, ref_layers = ref
    ref_st.skipped_texts = list(skipped.values())
    ref_st.gear_blocks = [gear_block] if gear_block is not None else []
    ref_st.gear_z = gear_z
    diff_box = _analog_diff_box(tiles, total_hits, tri_mask, rx0, ry0, scale)
    return ref_st, ref_rgb, diff_box, ref_layers, ref_tst


def _tach_static_post_needle_clear(
    tst: _TachEvalState,
    name: str,
    render_s: tuple[int, int, int, int],
    box_n: tuple[int, int, int, int],
    scale: float,
    piv: tuple[float, float],
    radius: float,
) -> bool:
    """Confirm no static op after needle `name` in `_TachEvalState` paints inside the needle's swept disk.

    Evaluates post-needle static ops over dual `(0, 255)` sentinel buffers so any non-zero alpha draw
    is detected even when its RGB matches the underlying dial colour.
    """
    assert tst.needle_op_idx is not None
    idx = tst.needle_op_idx.get(name, len(tst.ops))
    ox, oy, xe, ye = render_s
    buf0 = np.zeros((ye - oy, xe - ox, 3), np.uint8)
    buf1 = np.full((ye - oy, xe - ox, 3), 255, np.uint8)
    for op in tst.ops[idx:]:
        if op.kind == "static":
            if not _apply_static_op_srgb(buf0, op.payload, render_s, box_n, scale):
                return False
            if not _apply_static_op_srgb(buf1, op.payload, render_s, box_n, scale):
                return False
    painted = np.any(buf0 != 0, axis=-1) | np.any(buf1 != 255, axis=-1)
    return _swept_disk_mask_clear(painted, render_s, scale, piv, radius)


def _extract_composite_needles(
    st,
    final_rgb: np.ndarray,
    needle_plans: dict[str, _NeedlePlan],
    pts: np.ndarray,
    render_s: tuple[int, int, int, int],
    box_n: tuple[int, int, int, int],
    scale: float,
    tst: _TachEvalState | None,
):
    """Validate every needle hit on a composite island, returning `(specs, hit_map)` or `None`."""
    specs = []
    hit_map: dict[str, tuple[tuple, tuple[float, float, float, float], int]] = {}
    seen: set[str] = set()
    for name, hit in zip(st.needle_hit_names or (), st.needle_hits or (), strict=True):
        if name in seen or name not in needle_plans:
            return None
        seen.add(name)
        plan = needle_plans[name]
        if tst is not None:
            validated = _validate_needle_hit(
                hit, plan, pts, render_s, scale, final_rgb, final_rgb, check_swept_unchanged=False
            )
            if validated is None:
                return None
            piv, radius, rt_corners, rgba = validated
            if not _tach_static_post_needle_clear(tst, name, render_s, box_n, scale, piv, radius):
                return None
        else:
            post_rgb = (st.post_needle_rgbs or {}).get(name)
            if post_rgb is None:
                return None
            post_painted = (st.post_needle_painted or {}).get(name)
            validated = _validate_needle_hit(
                hit, plan, pts, render_s, scale, post_rgb, final_rgb, post_painted=post_painted
            )
            if validated is None:
                return None
            piv, radius, rt_corners, rgba = validated
        ann = _needle_swept_annulus(hit)
        if ann is None:
            return None
        z_n = (st.needle_z or {}).get(name, 0)
        specs.append((plan, piv, radius, rt_corners, rgba))
        hit_map[name] = (hit, ann, z_n)
    # Require distinct needles on the same island to have disjoint swept disks.
    for i in range(len(specs)):
        for j in range(i + 1, len(specs)):
            _, p1, r1, _, _ = specs[i]
            _, p2, r2, _, _ = specs[j]
            if math.hypot(p1[0] - p2[0], p1[1] - p2[1]) < r1 + r2 + 1.0 / scale:
                return None
    return tuple(specs), hit_map


def _check_needle_z_clear(
    st,
    scale: float,
    gear_cut: _GearCutout | None,
    speed_cut: _SpeedCutout | None,
    needle_hits_map: dict[str, tuple[tuple, tuple[float, float, float, float], int]],
    tst: _TachEvalState | None,
) -> bool:
    for name, (_, ann, z_n) in needle_hits_map.items():
        piv_x, piv_y, r_min, r_max = ann
        gear_zs = [z for z in (st.gear_z, st.analog_z_max) if z is not None]
        gear_z = max(gear_zs) if gear_zs else None
        if (
            gear_cut is not None
            and gear_z is not None
            and gear_z > z_n
            and not _box_clear_of_annulus(gear_cut.box, piv_x, piv_y, r_min, r_max, pad=1.0 / scale)
        ):
            return False
        if (
            speed_cut is not None
            and st.speed_z is not None
            and st.speed_z > z_n
            and not _box_clear_of_annulus(speed_cut.box, piv_x, piv_y, r_min, r_max, pad=1.0 / scale)
        ):
            return False
        if tst is not None and tst.needle_op_idx is not None:
            n_idx = tst.needle_op_idx.get(name, len(tst.ops))
            ox, oy = st.crop_s[0], st.crop_s[1]
            step = round(1.0 / scale)
            for op in tst.ops[n_idx:]:
                if op.kind == "live":
                    py0, py1, px0, px1, _, _ = op.payload
                    obox = (
                        float((ox + px0) * step),
                        float((oy + py0) * step),
                        float((ox + px1) * step),
                        float((oy + py1) * step),
                    )
                    if not _box_clear_of_annulus(obox, piv_x, piv_y, r_min, r_max, pad=1.0 / scale):
                        return False
                elif op.kind == "wipe":
                    bar, offset, _, _ = op.payload
                    b0, b1 = bar.bounds(offset, 0), bar.bounds(offset, -1)
                    obox = (min(b0[0], b1[0]), min(b0[1], b1[1]), max(b0[2], b1[2]), max(b0[3], b1[3]))
                    if not _box_clear_of_annulus(obox, piv_x, piv_y, r_min, r_max, pad=1.0 / scale):
                        return False
    return True


def _check_skipped_texts_clear(
    st,
    scale: float,
    gear_cut: _GearCutout | None,
    speed_cut: _SpeedCutout | None,
    needle_hits_map: dict[str, tuple[tuple, tuple[float, float, float, float], int]],
    layer_boxes: list[tuple[float, float, float, float]],
) -> bool:
    for tn, tpx, tpy, tm in st.skipped_texts or ():
        if gear_cut is not None:
            gbox = _pad_box_bc3(gear_cut.box, gear_cut.scale) if gear_cut.font != "AnalogGear" else gear_cut.box
            if not _text_node_outside_box(tn, tpx, tpy, st, gbox, use_font_y_bounds=True, parent_m=tm):
                return False
        if speed_cut is not None:
            spad = _pad_box_bc3(speed_cut.box, speed_cut.digit_scale)
            if not _text_node_outside_box(tn, tpx, tpy, st, spad, use_font_y_bounds=True, parent_m=tm):
                return False
        for hit, _, _ in needle_hits_map.values():
            if not _text_clear_of_needle(tn, tpx, tpy, st, hit, tm):
                return False
        for lbox in layer_boxes:
            if not _text_node_outside_box(
                tn, tpx, tpy, st, _pad_box_bc3(lbox, scale), use_font_y_bounds=True, parent_m=tm
            ):
                return False
    return True


def _check_composite_disjointness(
    st,
    scale: float,
    gear_cut: _GearCutout | None,
    speed_cut: _SpeedCutout | None,
    needle_hits_map: dict[str, tuple[tuple, tuple[float, float, float, float], int]],
    tach_layers: list | None,
    tst: _TachEvalState | None,
) -> bool:
    """Enforce strict pairwise disjointness, Z-order annulus clearance, and non-DSF text BC3 isolation."""
    if gear_cut is not None and speed_cut is not None:
        pad = 1.0 / min(scale, gear_cut.scale, speed_cut.digit_scale)
        if not _boxes_disjoint(gear_cut.box, speed_cut.box, pad=pad):
            return False
    layer_boxes = [(float(b[0]), float(b[2]), float(b[1]), float(b[3])) for b, _, _ in (tach_layers or ())]
    for lbox in layer_boxes:
        if gear_cut is not None and not _boxes_disjoint(lbox, gear_cut.box, pad=1.0 / scale):
            return False
        if speed_cut is not None and not _boxes_disjoint(lbox, speed_cut.box, pad=1.0 / scale):
            return False
    if not _check_needle_z_clear(st, scale, gear_cut, speed_cut, needle_hits_map, tst):
        return False
    return _check_skipped_texts_clear(st, scale, gear_cut, speed_cut, needle_hits_map, layer_boxes)


def _probe_composite_island(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    item: tuple,
    *,
    analog_gear: _AnalogGearPlan | None,
    needle_plans: dict[str, _NeedlePlan],
    tach_plan: _TachPlan | None,
    allow_gear: bool,
    allow_speed: bool,
    max_scale: float = 1.0,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _CompositeCandidate | None:
    """Probe one unclaimed island for tight-sliced Gear/AnalogGear and/or multi-feature composition."""
    try:
        return _probe_composite_island_inner(
            page,
            resolve,
            fonts,
            all_fonts,
            item,
            analog_gear=analog_gear,
            needle_plans=needle_plans,
            tach_plan=tach_plan,
            allow_gear=allow_gear,
            allow_speed=allow_speed,
            max_scale=max_scale,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _build_composite_cutouts(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts: np.ndarray,
    gear_blocks: list,
    speed_blocks: list,
    diff_box: tuple[float, float, float, float] | None,
    scale: float,
    *,
    analog_gear: _AnalogGearPlan | None,
    use_mph: bool | None,
    needle_targets: frozenset[str],
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[_GearCutout | None, _SpeedCutout | None] | None:
    gear_cut: _GearCutout | None = None
    if diff_box is not None and analog_gear is not None:
        gear_cut = _render_tight_analog_gear_cutout(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            analog_gear,
            pts,
            diff_box,
            scale,
            gear_block=gear_blocks[0] if gear_blocks else None,
            needle_targets=needle_targets,
            speed_present=bool(speed_blocks),
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if gear_cut is None:
            return None
    elif gear_blocks:
        gear_cut = _render_tight_gear_cutout(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            pts,
            gear_blocks[0],
            analog_gear=analog_gear,
            needle_targets=needle_targets,
            speed_present=bool(speed_blocks),
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if gear_cut is None:
            return None
    speed_cut: _SpeedCutout | None = None
    if speed_blocks and use_mph is not None:
        speed_cut = _render_speed_cutout(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            pts,
            speed_blocks[0],
            use_mph=use_mph,
            needle_targets=needle_targets,
            skip_gear=bool(gear_blocks),
            analog_gear=analog_gear if diff_box is not None else None,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if speed_cut is None:
            return None
    return gear_cut, speed_cut


def _eval_backing_pass(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts: np.ndarray,
    render_s: tuple[int, int, int, int],
    box_n: tuple[int, int, int, int],
    scale: float,
    *,
    tach_plan: _TachPlan | None,
    analog_gear: _AnalogGearPlan | None,
    needle_targets: frozenset[str],
    allow_gear: bool,
    allow_speed: bool,
    tri_mask_override: np.ndarray | None = None,
):
    if tach_plan is not None:
        return _eval_composite_backing_tach(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            pts,
            render_s,
            box_n,
            scale,
            tach_plan,
            analog_gear=analog_gear,
            needle_targets=needle_targets,
            allow_gear=allow_gear,
            allow_speed=allow_speed,
            tri_mask_override=tri_mask_override,
        )
    return _eval_composite_backing_nontach(
        root,
        page_ctx,
        resolve,
        fonts,
        all_fonts,
        pts,
        render_s,
        box_n,
        scale,
        analog_gear=analog_gear,
        needle_targets=needle_targets,
        allow_gear=allow_gear,
        allow_speed=allow_speed,
        tri_mask_override=tri_mask_override,
    )


def _eval_wrapped_oob_composite(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts: np.ndarray,
    lo_n: np.ndarray,
    hi_n: np.ndarray,
    scale: float,
    *,
    tach_plan: _TachPlan | None,
    analog_gear: _AnalogGearPlan | None,
    needle_targets: frozenset[str],
    allow_gear: bool,
    allow_speed: bool,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
):
    """Evaluate an out-of-bounds composite crop modulo `(_PAGE * scale)` (`g_samplerLinearWrap`, #935 Part 9F).

    Fails closed if any wrapped `k != (0, 0)` strip fails evaluation or contains any live
    gear/speed/needle/tach op overlapping wrapped triangle pixels (expanded by 1 px for bilinear).
    """
    wrapped = _wrapped_bc3_tiles(lo_n, hi_n, scale, atlas_w=atlas_w, atlas_h=atlas_h)
    if wrapped is None:
        return None
    crop_s, tiles = wrapped
    ox, oy, x_end, y_end = crop_s
    primary = next(t for t in tiles if t[0] == 0 and t[1] == 0)
    _, _, p_dst, p_src, p_box_n = primary
    ev = _eval_backing_pass(
        root,
        page_ctx,
        resolve,
        fonts,
        all_fonts,
        pts,
        p_src,
        p_box_n,
        scale,
        tach_plan=tach_plan,
        analog_gear=analog_gear,
        needle_targets=needle_targets,
        allow_gear=allow_gear,
        allow_speed=allow_speed,
    )
    if ev is None:
        return None
    st, primary_rgb, diff_box, tach_layers, tst = ev
    if not (st.gear_blocks or diff_box is not None or st.speed_blocks or st.needle_hits or tach_layers):
        return None
    full_rgb = np.zeros((y_end - oy, x_end - ox, 3), dtype=np.uint8)
    full_rgb[p_dst[1] - oy : p_dst[3] - oy, p_dst[0] - ox : p_dst[2] - ox] = primary_rgb
    for kx, ky, (dx0, dy0, dx1, dy1), src_s, box_n in tiles:
        if kx == 0 and ky == 0:
            continue
        pts_shifted = pts - np.array([kx * _PAGE[0], ky * _PAGE[1]], dtype=float)
        sx0, sy0, sx1, sy1 = src_s
        sub_mask = _dilate_mask_1px(_mask(pts_shifted * scale - (sx0, sy0), sx1 - sx0, sy1 - sy0))
        wev = _eval_backing_pass(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            pts_shifted,
            src_s,
            box_n,
            scale,
            tach_plan=tach_plan,
            analog_gear=analog_gear,
            needle_targets=needle_targets,
            allow_gear=allow_gear,
            allow_speed=allow_speed,
            tri_mask_override=sub_mask,
        )
        if wev is None:
            return None
        wst, wrgb, w_diff_box, w_tach_layers, _ = wev
        if wst.gear_blocks or wst.speed_blocks or wst.needle_hits or w_diff_box is not None or w_tach_layers:
            return None
        full_rgb[dy0 - oy : dy1 - oy, dx0 - ox : dx1 - ox] = wrgb
    return crop_s, p_src, p_box_n, st, primary_rgb, full_rgb, diff_box, tach_layers, tst


def _oob_needles_in_page(
    needle_specs: tuple[tuple[_NeedlePlan, tuple[float, float], float, tuple, np.ndarray], ...], scale: float
) -> bool:
    """Require every needle swept disk + 1-px bilinear margin on an OOB island to stay inside `[0, _PAGE]`."""
    margin = 1.0 / scale
    return all(
        piv[0] - (radius + margin) >= 0.0
        and piv[0] + (radius + margin) <= _PAGE[0]
        and piv[1] - (radius + margin) >= 0.0
        and piv[1] + (radius + margin) <= _PAGE[1]
        for _, piv, radius, _, _ in needle_specs
    )


def _probe_composite_at_scale(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    item: tuple,
    pts: np.ndarray,
    lo_n: np.ndarray,
    hi_n: np.ndarray,
    scale: float,
    *,
    analog_gear: _AnalogGearPlan | None,
    needle_plans: dict[str, _NeedlePlan],
    tach_plan: _TachPlan | None,
    allow_gear: bool,
    allow_speed: bool,
    use_mph: bool | None,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _CompositeCandidate | None:
    needle_targets = frozenset(needle_plans)
    eff_allow_speed = allow_speed and use_mph is not None
    oob = bool((lo_n < 0).any() or (hi_n > _PAGE).any())
    if oob:
        wrapped = _eval_wrapped_oob_composite(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            pts,
            lo_n,
            hi_n,
            scale,
            tach_plan=tach_plan,
            analog_gear=analog_gear,
            needle_targets=needle_targets,
            allow_gear=allow_gear,
            allow_speed=eff_allow_speed,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if wrapped is None:
            return None
        crop_s, render_s, box_n, st, raw_rgb, comp_pixels, diff_box, tach_layers, tst = wrapped
    else:
        clamped = _clamped_bc3_crop(lo_n, hi_n, scale)
        if clamped is None:
            return None
        crop_s, render_s, box_n = clamped
        if crop_s[2] - crop_s[0] > atlas_w or crop_s[3] - crop_s[1] > atlas_h:
            return None
        if tach_plan is not None and crop_s != render_s:
            return None
        ev = _eval_backing_pass(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            pts,
            render_s,
            box_n,
            scale,
            tach_plan=tach_plan,
            analog_gear=analog_gear,
            needle_targets=needle_targets,
            allow_gear=allow_gear,
            allow_speed=eff_allow_speed,
        )
        if ev is None:
            return None
        st, raw_rgb, diff_box, tach_layers, tst = ev
        comp_pixels = _pad_clamped_rgb(raw_rgb, crop_s, render_s)
    gear_blocks = st.gear_blocks or []
    speed_blocks = st.speed_blocks or []
    if len(gear_blocks) > 1 or len(speed_blocks) > 1:
        return None
    if speed_blocks and use_mph is None:
        return None
    ext_n = _extract_composite_needles(st, raw_rgb, needle_plans, pts, render_s, box_n, scale, tst)
    if ext_n is None:
        return None
    needle_specs, hit_map = ext_n
    if oob and not _oob_needles_in_page(needle_specs, scale):
        return None
    if not (gear_blocks or diff_box is not None or speed_blocks or needle_specs or tach_layers):
        return None
    cutouts = _build_composite_cutouts(
        root,
        page_ctx,
        resolve,
        fonts,
        all_fonts,
        pts,
        gear_blocks,
        speed_blocks,
        diff_box,
        scale,
        analog_gear=analog_gear,
        use_mph=use_mph,
        needle_targets=needle_targets,
        atlas_w=atlas_w,
        atlas_h=atlas_h,
    )
    if cutouts is None:
        return None
    gear_cut, speed_cut = cutouts
    if not _check_composite_disjointness(st, scale, gear_cut, speed_cut, hit_map, tach_layers, tst):
        return None
    return _CompositeCandidate(item, scale, crop_s, comp_pixels, gear_cut, speed_cut, needle_specs, tach_layers)


def _probe_composite_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    item: tuple,
    *,
    analog_gear: _AnalogGearPlan | None,
    needle_plans: dict[str, _NeedlePlan],
    tach_plan: _TachPlan | None,
    allow_gear: bool,
    allow_speed: bool,
    max_scale: float = 1.0,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _CompositeCandidate | None:
    _, _, _, xy, sel_tris = item
    if not _consistent_uv_winding(xy, sel_tris):
        return None
    pts = xy[sel_tris]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if not (np.isfinite(lo_n).all() and np.isfinite(hi_n).all()):
        return None
    (root,) = page.findall(_UI + "Canvas")
    page_ctx = _page_context(page)
    use_mph = _page_use_mph(page) if allow_speed else None
    for scale in (s for s in (1.0, 0.5) if s <= max_scale):
        cand = _probe_composite_at_scale(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            item,
            pts,
            lo_n,
            hi_n,
            scale,
            analog_gear=analog_gear,
            needle_plans=needle_plans,
            tach_plan=tach_plan,
            allow_gear=allow_gear,
            allow_speed=allow_speed,
            use_mph=use_mph,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if cand is not None:
            return cand
    return None


def _pack_composite_nontach(
    cand: _CompositeCandidate,
    occupied: list[tuple[int, int, int, int]],
    right_limit: int,
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[_CompositeIsland, int] | None:
    """Pack a non-tach `_CompositeCandidate`'s strip columns + backing crop into an `(atlas_w, atlas_h)` atlas."""
    col_need = (cand.gear.col_w if cand.gear is not None else 0) + (
        sum(c.col_w for c in cand.speed.columns) if cand.speed is not None else 0
    )
    new_right = right_limit - col_need
    if col_need > 0 and new_right < max((ox1 for _, _, ox1, _ in occupied), default=0):
        return None
    th, tw = cand.comp_pixels.shape[:2]
    dst = _pack_static_box(tw, th, new_right, occupied, atlas_h=atlas_h)
    if dst is None:
        return None
    cur_x = right_limit
    gear_placed = cand.gear
    if gear_placed is not None:
        cur_x -= gear_placed.col_w
        gear_placed.col_x = cur_x
    speed_placed = cand.speed
    if speed_placed is not None:
        for col in speed_placed.columns:
            cur_x -= col.col_w
            col.col_x = cur_x
    section, sub, selected, xy, sel_tris = cand.item
    used = np.unique(sel_tris)
    ox, oy = cand.crop_s[0], cand.crop_s[1]
    uv_norm = np.column_stack(
        (
            (xy[used, 0] * cand.comp_scale - ox + dst[0]) / atlas_w,
            (xy[used, 1] * cand.comp_scale - oy + dst[1]) / atlas_h,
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
            dst_x=dst[0],
            dst_y=dst[1],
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
    isl = _CompositeIsland(
        section=section,
        subsection=sub,
        selected=selected,
        orig_xy=xy[used],
        comp_scale=cand.comp_scale,
        comp_ox=ox,
        comp_oy=oy,
        comp_pixels=cand.comp_pixels,
        comp_dst_x=dst[0],
        comp_dst_y=dst[1],
        comp_padded=False,
        gear=gear_placed,
        speed=speed_placed,
        needles=needles,
        tach_range=None,
    )
    return isl, new_right


def _emit_composite_quads(
    isl: _CompositeIsland,
    comp_polys: list[np.ndarray],
    cut_polys: list[list[np.ndarray]],
    speed_indices: list[int],
    gear_idx: int,
    *,
    require_all_speed: bool,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[list[digital_dash.Quad], int, int, int, int] | None:
    quads: list[digital_dash.Quad] = []
    comp_tris = gear_tris = speed_tris = tach_tris = 0
    if isl.tach_range is not None:
        first, last = isl.tach_range
        code = 1 + first + dash_tracks.ROW * last
        cq, cn = _emit_sliced_quad_uv4(
            comp_polys,
            (-code, 0),
            isl.comp_scale,
            isl.comp_ox,
            isl.comp_oy,
            isl.comp_dst_x,
            isl.comp_dst_y,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if cq is not None:
            quads.append(cq)
            tach_tris += cn
    else:
        cq, cn = _emit_sliced_quad(
            comp_polys,
            digital_dash.STATIC,
            isl.comp_scale,
            isl.comp_ox,
            isl.comp_oy,
            isl.comp_dst_x,
            isl.comp_dst_y,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if cq is not None:
            quads.append(cq)
            comp_tris += cn
    if isl.speed is not None:
        slots = digital_dash.SPEED_DIGITS if isl.speed.use_mph else digital_dash.KMH_DIGITS
        for k in range(_SPEED_SLOTS):
            col = isl.speed.columns[k]
            dq, dn = _emit_sliced_quad(
                cut_polys[speed_indices[k]],
                slots[k],
                isl.speed.digit_scale,
                col.ox,
                col.oy,
                col.col_x,
                col.shift_v,
                atlas_w=atlas_w,
                atlas_h=atlas_h,
            )
            if dq is None:
                if require_all_speed:
                    return None
                continue
            quads.append(dq)
            speed_tris += dn
    if gear_idx >= 0 and isl.gear is not None:
        gq, gn = _emit_sliced_quad(
            cut_polys[gear_idx],
            digital_dash.GEAR,
            isl.gear.scale,
            isl.gear.ox,
            isl.gear.oy,
            isl.gear.col_x,
            0,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if gq is not None:
            quads.append(gq)
            gear_tris += gn
    return (quads, comp_tris, gear_tris, speed_tris, tach_tris) if quads else None


def _slice_composite_island(
    section: carbin.Section,
    isl: _CompositeIsland,
    visible_tris: np.ndarray | None = None,
    *,
    include_gear: bool = True,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[list[digital_dash.Quad], int, int, int, int] | None:
    """Slice visible triangles of a composite island in exact 5D barycentric coords (zero T-junctions)."""
    orig_indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
    orig_verts = np.unique(orig_indices[isl.selected])
    if visible_tris is None:
        chosen = orig_indices[isl.selected]
    else:
        keep = np.isin(visible_tris[:, 0], orig_verts)
        if not keep.any():
            return None
        chosen = visible_tris[keep]

    cutouts: list[tuple[float, float, float, float, float]] = []
    speed_indices: list[int] = []
    if isl.speed is not None:
        s2, s1, s0, s_hi = isl.speed.s_edges
        for slo, shi in ((s0, s_hi), (s1, s0), (s2, s1)):
            speed_indices.append(len(cutouts))
            cutouts.append((isl.speed.y_top, isl.speed.y_bot, isl.speed.s_slope, slo, shi))
    gear_idx = -1
    if isl.gear is not None and include_gear:
        gx0, gy0, gx1, gy1 = isl.gear.box
        gear_idx = len(cutouts)
        cutouts.append((gy0, gy1, 0.0, gx0, gx1))

    sliced_res = _slice_tris_into_cutouts(section, isl.orig_xy, orig_verts, chosen, cutouts)
    if sliced_res is None:
        return None
    comp_polys, cut_polys, cut_areas = sliced_res
    if isl.speed is not None:
        s2, s1, s0, s_hi = isl.speed.s_edges
        h = isl.speed.y_bot - isl.speed.y_top
        expected = [(s_hi - s0) * h, (s0 - s1) * h, (s1 - s2) * h]
        got = [cut_areas[i] for i in speed_indices]
        if visible_tris is None:
            if any(abs(a - e) > 1e-4 * e for a, e in zip(got, expected, strict=True)):
                return None
        elif any(a > e * (1.0 + 1e-4) for a, e in zip(got, expected, strict=True)):
            return None
    return _emit_composite_quads(
        isl,
        comp_polys,
        cut_polys,
        speed_indices,
        gear_idx,
        require_all_speed=visible_tris is None,
        atlas_w=atlas_w,
        atlas_h=atlas_h,
    )


def _bind_composite(
    sections: list,
    isl: _CompositeIsland,
    rgba: np.ndarray,
    quads: list,
    removed: dict[tuple[int, int], np.ndarray],
    *,
    include_gear: bool,
    active_needle_families: frozenset[str],
    eye: tuple,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[int, int, int, int, list[tuple[_NeedleIsland, dict, int]]]:
    """Bind one `_CompositeIsland` (backing + sliced cutouts + any shared-island 2D needles)."""
    if any(n.family not in active_needle_families for n in isl.needles):
        return 0, 0, 0, 0, []
    if not include_gear and isl.speed is None and not isl.needles and isl.tach_range is None:
        return 0, 0, 0, 0, []
    found = _locate_island(sections, isl)
    if found is None:
        return 0, 0, 0, 0, []
    si, ui = found
    section = sections[si]
    sub = section.subsections[ui]
    built_needles: list[tuple[_NeedleIsland, dict, int]] = []
    for n in isl.needles:
        if _needle_plane(section, n) is None:
            return 0, 0, 0, 0, []
        nd = _build_needle_dict(section, n, eye)
        if nd is None:
            return 0, 0, 0, 0, []
        built_needles.append((n, nd, 0))
    indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
    vertices = np.unique(indices[isl.selected])
    visible = np.asarray(sub.indices).reshape(-1, 3)
    keep = np.isin(visible[:, 0], vertices)
    if not keep.any():
        return 0, 0, 0, 0, []
    sliced = _slice_composite_island(section, isl, visible, include_gear=include_gear, atlas_w=atlas_w, atlas_h=atlas_h)
    if sliced is None:
        return 0, 0, 0, 0, []
    c_quads, comp_tris, gear_tris, speed_tris, tach_tris = sliced
    prev = removed.get((si, ui))
    removed[si, ui] = keep if prev is None else (prev | keep)
    quads.extend(c_quads)
    if isl.tach_range is None:
        if isl.comp_padded:
            _blit_padded_rgb(rgba, isl.comp_dst_x, isl.comp_dst_y, isl.comp_pixels)
        else:
            ch, cw = isl.comp_pixels.shape[:2]
            rgba[isl.comp_dst_y : isl.comp_dst_y + ch, isl.comp_dst_x : isl.comp_dst_x + cw, :3] = isl.comp_pixels
    if isl.gear is not None and include_gear:
        _blit_strip_column(rgba, isl.gear.col_x, isl.gear.col_w, isl.gear.cells, isl.gear.tiles)
    if isl.speed is not None:
        for col in isl.speed.columns:
            _blit_strip_column(rgba, col.col_x, col.col_w, col.cells, col.tiles)
    total_face_tris = comp_tris + tach_tris
    final_needles = [(n, nd, total_face_tris or len(visible[keep])) for n, nd, _ in built_needles]
    return comp_tris, gear_tris, speed_tris, tach_tris, final_needles
