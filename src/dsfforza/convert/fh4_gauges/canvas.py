"""XAML crop checks, styles and recursive gauge canvas evaluation."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import digital_dash
from dsfforza.convert.fh4_gauge_layers import _over
from dsfforza.convert.fh4_gauges.geometry import (
    _ALLOWED_TRANSFORM_ATTRS,
    _IDENT_2D,
    _TRANSFORM_ORDER,
    _animated_box_aabb,
    _animated_outside,
    _apply_tg_overrides,
    _elem_local_matrix,
    _elem_transformed_bounds,
    _element_affine_matrix,
    _element_transform,
    _has_transform_overrides,
    _is_axis_aligned_pos,
    _is_pure_translation,
    _iter_transforms,
    _parse_affine_rt,
    _parse_rto,
    _parse_rto_str,
    _parse_transform_group,
    _trans_2d,
    _transform_box_aabb,
)
from dsfforza.convert.fh4_gauges.resources import (
    _BINDING_SPECS,
    _DG_ALL_FAMILIES,
    _DG_MAX_BOT_EM,
    _DG_MAX_OVERHANG_EM,
    _DG_MIN_TOP_EM,
    _DIGIT_CHARS,
    _GEAR_CHARS,
    _LOCAL,
    _NAME,
    _NON_DSF_TEXT_BINDINGS,
    _PAGE,
    _STYLE_REF,
    _UI,
    _UNRESOLVED_TEXT_BINDINGS,
    _composite_dx11_affine_image,
    _composite_dx11_image,
    _composite_dx11_rect,
    _composite_dx11_stroked_rect,
    _Font,
    _Glyph,
    _literal_supported,
    _speed_font_metrics,
    _SpeedFontMetrics,
    _transform_xy,
    _valid_image_stretch,
    _vfont_coverage,
    _vfont_glyph_xy,
    _xaml_colour,
    _xaml_colour_alpha,
)
from dsfforza.convert.fh4_gauges.storyboards import _EMPTY_FUEL_T1, _VIS_TRIGGER_SENTINEL, _AnalogGearPlan

_UNSUPPORTED_ELEM_ATTRS = frozenset(
    {"RenderTransform", "LayoutTransform", "Clip", "Margin", "Canvas.Right", "Canvas.Bottom", "Style"}
)
_UNSUPPORTED_TEXT_ATTRS = frozenset(
    {"RenderTransform", "LayoutTransform", "Clip", "Margin", "Canvas.Right", "Canvas.Bottom"}
)


def _sort_children_zindex(node: ET.Element) -> list[ET.Element]:
    """Stable WPF Panel.ZIndex ordering of direct Canvas children (default 0; rejects non-integers)."""

    def zkey(child: ET.Element) -> int:
        for k, v in child.attrib.items():
            if k.endswith("ZIndex"):
                return int(v)
        return 0

    return sorted(node, key=zkey)


def _is_centre_origin(value: str | None) -> bool:
    if not value:
        return False
    parts = value.split(",")
    if len(parts) != 2:
        return False
    return float(parts[0]) == 0.5 and float(parts[1]) == 0.5


def _node_name(node: ET.Element, default: str = "") -> str:
    """Return a XAML element's `x:Name` or unqualified `Name`, falling back to `default`."""
    return node.get(_NAME) or node.get("Name") or default


def _subtree_has_target(node: ET.Element, targets: set[str] | frozenset[str]) -> bool:
    """True when `node` or any descendant carries an `x:Name` or unqualified `Name` in `targets`."""
    return any(el.get(_NAME) in targets or el.get("Name") in targets for el in node.iter())


def _font_chain(font: _Font) -> list[_Font]:
    chain: list[_Font] = []
    cur: _Font | None = font
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.fallback
    return chain


def _resolve_glyph(font: _Font, ch: str) -> tuple[_Font, _Glyph] | None:
    """Resolve `ch` through `font` and its declared `fontsettings.xml` fallback chain."""
    for cur in _font_chain(font):
        g = cur.glyphs.get(ch)
        if g is not None:
            return cur, g
    return None


def _resolve_binding_glyphs(font: _Font, text: str) -> tuple[bool, list[tuple[_Font, _Glyph]] | None]:
    """Resolve every glyph of `_BINDING_SPECS[text]` through `font`'s fallback chain.

    Returns `(False, None)` when `text` has no spec or `font` is a synthetic partial test font
    lacking `0..9`; `(True, None)` when a real font cannot resolve a required glyph (fail closed);
    `(True, pairs)` when every required glyph resolved cleanly.
    """
    spec = _BINDING_SPECS.get(text)
    if spec is None or not (font.glyphs.keys() >= _DIGIT_CHARS):
        return False, None
    pairs: list[tuple[_Font, _Glyph]] = []
    for ch in spec[1]:
        hit = _resolve_glyph(font, ch)
        if hit is None:
            return True, None
        pairs.append(hit)
    return True, pairs


def _font_y_bounds_em(font: _Font | None, text: str = "") -> tuple[float, float]:
    """Return `(min_top_em, max_bot_em)` relative to Canvas.Top derived from `.vfont` + fallback chain."""
    if font is None or not font.glyphs:
        return _DG_MIN_TOP_EM, _DG_MAX_BOT_EM
    if text:
        if text.startswith("{Binding "):
            checked, pairs = _resolve_binding_glyphs(font, text)
            if checked:
                if pairs is None:
                    return _DG_MIN_TOP_EM, _DG_MAX_BOT_EM
                items = pairs
            else:
                items = [(cur, g) for cur in _font_chain(font) for g in cur.glyphs.values()]
        else:
            resolved = [_resolve_glyph(font, ch) for ch in text]
            if any(hit is None for hit in resolved):
                return _DG_MIN_TOP_EM, _DG_MAX_BOT_EM
            items = [hit for hit in resolved if hit is not None]
    else:
        items = [(cur, g) for cur in _font_chain(font) for g in cur.glyphs.values()]
    min_top = math.inf
    max_bot = 0.0
    for cur, g in items:
        if g.triangles.size:
            ys = g.triangles[..., 1]
            min_top = min(min_top, cur.ascent - float(ys.max()))
            max_bot = max(max_bot, cur.ascent - float(ys.min()))
    return (0.0 if not math.isfinite(min_top) else min_top), (max_bot if max_bot > 0.0 else _DG_MAX_BOT_EM)


def _text_outside_crop(
    ff: str | None,
    left: float,
    top: float,
    w: float,
    sz: float,
    align: str,
    sx: float,
    skew_x: float,
    box_n: tuple[float, float, float, float],
    *,
    rto_centre: bool,
    vert_extent: float,
    min_top_em: float = 0.0,
    max_bot_em: float = _DG_MAX_BOT_EM,
    check_y: bool = True,
) -> bool:
    """True when an un-rotated DG FastTextBlock cannot reach `box_n` regardless of string length."""
    if ff not in _DG_ALL_FAMILIES or abs(skew_x) >= 89.0:
        return False
    nx0, ny0, nx1, ny1 = box_n
    if check_y and (top + sz * min_top_em >= ny1 or top + sz * max_bot_em <= ny0):
        return True
    if (sx != 1.0 or skew_x != 0.0) and not rto_centre:
        return False
    mid_x = left + w / 2.0
    bx0, bx1 = mid_x - w * sx / 2.0, mid_x + w * sx / 2.0
    # Horizontal shear from SkewTransform(AngleX) over full layout/glyph height `vert_extent`.
    pad_x = _DG_MAX_OVERHANG_EM * sz * sx + abs(math.tan(math.radians(skew_x))) * vert_extent
    if align == "Right" and bx1 + pad_x <= nx0:
        return True
    return align == "Left" and bx0 - pad_x >= nx1


def _font_overhang_em(font: _Font) -> float:
    """Exact max horizontal glyph overhang past [0, advance] in em across `.vfont` + fallback chain."""
    if not font.glyphs:
        return _DG_MAX_OVERHANG_EM
    over = 0.0
    for cur in _font_chain(font):
        for g in cur.glyphs.values():
            if g.triangles.size:
                gx = np.abs(g.triangles[..., 0]) - 0.5
                over = max(over, float(-gx.min()), float(gx.max() - g.advance))
    return max(0.0, over)


def _bounded_text_span(text: str, font: _Font | None, sz: float) -> float | None:
    if font is None:
        return None
    if text.startswith("{Binding "):
        spec = _BINDING_SPECS.get(text)
        if spec is None or not font.glyphs:
            return None
        max_chars, charset = spec
        checked, pairs = _resolve_binding_glyphs(font, text)
        if checked:
            if pairs is None:
                return None
            max_adv = max(g.advance for _, g in pairs)
            pos_kern = max(
                (
                    cur.max_pos_kern
                    for cur, _ in pairs
                    if any(len(p) == 2 and p[0] in charset and p[1] in charset for p in cur.pairs)
                ),
                default=0.0,
            )
        else:
            max_adv = max(g.advance for g in font.glyphs.values())
            pos_kern = font.max_pos_kern
        return (max_chars * max_adv + max(0, max_chars - 1) * pos_kern) * sz
    resolved = [_resolve_glyph(font, ch) for ch in text]
    if any(hit is None for hit in resolved):
        return None
    adv_sum = sum(hit[1].advance for hit in resolved if hit is not None)
    pos_kern = max((hit[0].max_pos_kern for hit in resolved if hit is not None), default=0.0)
    return (adv_sum + max(0, len(text) - 1) * pos_kern) * sz


def _bounded_text_x_bounds(
    text: str,
    font: _Font | None,
    left: float,
    w: float,
    sz: float,
    align: str,
    sx: float,
    skew_x: float,
    *,
    rto_centre: bool,
    vert_extent: float,
) -> tuple[float, float] | None:
    """Provable horizontal `[lo_x, hi_x]` envelope for literal or bounded-binding text."""
    if abs(skew_x) >= 89.0 or ((sx != 1.0 or skew_x != 0.0) and not rto_centre):
        return None
    span = _bounded_text_span(text, font, sz)
    if span is None:
        return None
    mid_x = left + w / 2.0
    # Derived .vfont overhang + local round() pen shift (<= 0.5 * sx) + 1-px AA margin + skew shear.
    over_em = _font_overhang_em(font)
    pad_x = over_em * sz * sx + 0.5 * sx + 1.0 + abs(math.tan(math.radians(skew_x))) * vert_extent
    if w == 0.0:
        # Auto-width FastTextBlock: any anchor in [left-span, left+span] scaled by sx around rto_x in [0, 1]
        # stays inside [left - (1 + sx) * span - pad_x, left + (1 + sx) * span + pad_x].
        return left - (1.0 + sx) * span - pad_x, left + (1.0 + sx) * span + pad_x
    if align == "Right":
        return mid_x + sx * (w / 2.0 - span) - pad_x, mid_x + sx * (w / 2.0) + pad_x
    if align == "Center":
        return mid_x - sx * (span / 2.0) - pad_x, mid_x + sx * (span / 2.0) + pad_x
    if align == "Left":
        return mid_x - sx * (w / 2.0) - pad_x, mid_x + sx * (span - w / 2.0) + pad_x
    return None


def _bounded_text_outside_crop(
    text: str,
    font: _Font | None,
    left: float,
    w: float,
    sz: float,
    align: str,
    sx: float,
    skew_x: float,
    box_n: tuple[float, float, float, float],
    *,
    rto_centre: bool,
    vert_extent: float,
) -> bool:
    """Provable horizontal bound for literal or bounded-binding text using `.vfont` glyph advances."""
    xb = _bounded_text_x_bounds(
        text, font, left, w, sz, align, sx, skew_x, rto_centre=rto_centre, vert_extent=vert_extent
    )
    if xb is None:
        return False
    nx0, _, nx1, _ = box_n
    return xb[1] <= nx0 or xb[0] >= nx1


def _text_node_params(node: ET.Element, px: float, py: float, st: _GearEvalState):
    if _subtree_has_target(node, st.geom_targets) or node.attrib.keys() & _UNSUPPORTED_TEXT_ATTRS:
        return None
    st_props = _resolve_text_style(node, st)
    if st_props is None or st_props.keys() & _UNSUPPORTED_TEXT_ATTRS:
        return None
    ff = node.get("FontFamily") or st_props.get("FontFamily")
    align = node.get("TextAlignment") or st_props.get("TextAlignment") or "Left"
    rto = node.get("RenderTransformOrigin") or st_props.get("RenderTransformOrigin")
    left = px + float(node.get("Canvas.Left", 0))
    top = py + float(node.get("Canvas.Top", 0))
    w = float(node.get("Width", 0))
    sz = float(node.get("FontSize", st_props.get("FontSize", 0)))
    height = node.get("Height", st_props.get("Height"))
    h_decl = float(height) if height is not None else None
    transform = _text_transform(node)
    if transform is None:
        return None
    sx, sy, skew_x, tx, ty = transform
    left += tx
    top += ty
    if (
        not all(math.isfinite(v) for v in (left, top, w, sz, sx, sy, skew_x))
        or w < 0
        or sz <= 0
        or (h_decl is not None and (not math.isfinite(h_decl) or h_decl < 0))
        or sx <= 0
        or sy <= 0
    ):
        return None
    if (sy != 1.0 or skew_x != 0.0) and ("LineHeight" in node.attrib or "LineHeight" in st_props):
        return None
    if height is None and (sy != 1 or skew_x != 0):
        font = st.fonts.get(ff or "")
        if font is not None and font.auto_height_em is not None:
            # Include the pivot in crop / needle bounds even when it lies beyond the ink.
            h_decl = sz * font.auto_height_em
    return ff, align, rto, left, top, w, sz, h_decl, sx, sy, skew_x


def _text_node_outside_box(
    node: ET.Element,
    px: float,
    py: float,
    st: _GearEvalState,
    box_n: tuple[float, float, float, float],
    *,
    use_font_y_bounds: bool = False,
    parent_m: np.ndarray | None = None,
) -> bool:
    if parent_m is not None:
        return _text_node_outside_box_transformed(node, st, box_n, parent_m, use_font_y_bounds=use_font_y_bounds)
    params = _text_node_params(node, px, py, st)
    if params is None:
        return False
    ff, align, rto, left, top, w, sz, h_decl, sx, sy, skew_x = params
    font = st.all_fonts.get(ff or "")
    text = node.get("Text", "")
    font_min_top, font_max_bot = _font_y_bounds_em(font, text)
    min_top_em = font_min_top if use_font_y_bounds else min(0.0, font_min_top)
    max_bot_em = font_max_bot if use_font_y_bounds else _DG_MAX_BOT_EM
    g_top = sz * min_top_em
    g_max = sz * max_bot_em
    h_max = max(h_decl or 0.0, g_max)
    if w == 0.0:
        _, ny0, _, ny1 = box_n
        if ff not in _DG_ALL_FAMILIES or sy != 1.0 or skew_x != 0.0:
            return False
        if top + g_top >= ny1 or top + g_max <= ny0:
            return True
        return _bounded_text_outside_crop(
            node.get("Text", ""),
            font,
            left,
            0.0,
            sz,
            align,
            sx,
            0.0,
            box_n,
            rto_centre=_is_centre_origin(rto),
            vert_extent=h_max - min(0.0, g_top),
        )
    rto_c = _is_centre_origin(rto)
    if sy != 1.0:
        if ff not in _DG_ALL_FAMILIES:
            return False
        rto_pt = _parse_rto_str(rto)
        if rto_pt is None or not (0.0 <= rto_pt[1] <= 1.0):
            return False
        # Exact affine envelope for y' = (1 - sy)*py + sy*y with py in [top, top+h_max], y in [top+g_top, top+g_max].
        y_lo = top + sy * g_top - (sy - 1.0) * h_max if sy > 1.0 else top + sy * g_top
        y_hi = top + sy * g_max if sy > 1.0 else top + h_max
        _, ny0, _, ny1 = box_n
        if y_lo >= ny1 or y_hi <= ny0:
            return True
        # Vertical scaling cannot move Right-aligned text rightward or Left-aligned text leftward;
        # skew shear uses the full scaled vertical extent (including conservative max-em height when omitted).
        skew_h = max(h_max, sz * _DG_MAX_BOT_EM) if (h_decl is None and skew_x != 0.0) else h_max
        vert_extent = sy * (skew_h - min(0.0, g_top))
        if _text_outside_crop(
            ff,
            left,
            top,
            w,
            sz,
            align,
            sx,
            skew_x,
            box_n,
            rto_centre=rto_c,
            vert_extent=vert_extent,
            check_y=False,
        ):
            return True
        return _bounded_text_outside_crop(
            node.get("Text", ""),
            font,
            left,
            w,
            sz,
            align,
            sx,
            skew_x,
            box_n,
            rto_centre=rto_c,
            vert_extent=vert_extent,
        )
    if _text_outside_crop(
        ff,
        left,
        top,
        w,
        sz,
        align,
        sx,
        skew_x,
        box_n,
        rto_centre=rto_c,
        vert_extent=h_max - min(0.0, g_top),
        min_top_em=min_top_em,
        max_bot_em=max_bot_em,
    ):
        return True
    return _bounded_text_outside_crop(
        node.get("Text", ""),
        font,
        left,
        w,
        sz,
        align,
        sx,
        skew_x,
        box_n,
        rto_centre=rto_c,
        vert_extent=h_max - min(0.0, g_top),
    )


def _text_node_bounds(
    node: ET.Element, px: float, py: float, st: _GearEvalState
) -> tuple[float, float, float, float] | None:
    """Return conservative 2D Canvas AABB `(x0, y0, x1, y1)` for a bounded DG FastTextBlock."""
    params = _text_node_params(node, px, py, st)
    if params is None:
        return None
    ff, align, rto, left, top, w, sz, h_decl, sx, sy, skew_x = params
    if ff not in _DG_ALL_FAMILIES:
        return None
    font = st.all_fonts.get(ff or "")
    text = node.get("Text", "")
    min_top_em, max_bot_em = _font_y_bounds_em(font, text)
    g_top, g_max = sz * min_top_em, sz * max_bot_em
    h_max = max(h_decl or 0.0, g_max)
    if h_decl is None and (sy != 1.0 or skew_x != 0.0):
        h_max = max(h_max, sz * _DG_MAX_BOT_EM)
    if sy != 1.0:
        rto_pt = _parse_rto_str(rto)
        if rto_pt is None or not (0.0 <= rto_pt[1] <= 1.0):
            return None
        y0 = top + sy * g_top - (sy - 1.0) * h_max if sy > 1.0 else top + sy * g_top
        y1 = top + sy * g_max if sy > 1.0 else top + h_max
        vert_extent = sy * (h_max - min(0.0, g_top))
    else:
        y0, y1, vert_extent = top + g_top, top + g_max, h_max - min(0.0, g_top)
    xb = _bounded_text_x_bounds(
        node.get("Text", ""),
        font,
        left,
        w,
        sz,
        align,
        sx,
        skew_x,
        rto_centre=_is_centre_origin(rto),
        vert_extent=vert_extent,
    )
    if xb is None:
        return None
    return xb[0], y0, xb[1], y1


def _text_node_outside_box_transformed(
    node: ET.Element,
    st: _GearEvalState,
    box_n: tuple[float, float, float, float],
    parent_m: np.ndarray,
    *,
    use_font_y_bounds: bool = False,
) -> bool:
    nx0, ny0, nx1, ny1 = box_n
    lb = _text_node_bounds(node, 0.0, 0.0, st)
    if lb is not None:
        rx0, ry0, rx1, ry1 = _transform_box_aabb(parent_m, *lb)
        if rx1 <= nx0 or rx0 >= nx1 or ry1 <= ny0 or ry0 >= ny1:
            return True
    params = _text_node_params(node, 0.0, 0.0, st)
    if params is None:
        return False
    ff, _, rto, _, top, _, sz, h_decl, _, sy, _ = params
    if ff not in _DG_ALL_FAMILIES:
        return False
    font = st.all_fonts.get(ff or "")
    text = node.get("Text", "")
    font_min_top, font_max_bot = _font_y_bounds_em(font, text)
    min_top_em = font_min_top if use_font_y_bounds else min(0.0, font_min_top)
    max_bot_em = font_max_bot if use_font_y_bounds else _DG_MAX_BOT_EM
    g_top, g_max = sz * min_top_em, sz * max_bot_em
    h_max = max(h_decl or 0.0, g_max)
    if sy != 1.0:
        rto_pt = _parse_rto_str(rto)
        if rto_pt is None or not (0.0 <= rto_pt[1] <= 1.0):
            return False
        y0 = top + sy * g_top - (sy - 1.0) * h_max if sy > 1.0 else top + sy * g_top
        y1 = top + sy * g_max if sy > 1.0 else top + h_max
    else:
        y0, y1 = top + g_top, top + g_max
    if abs(float(parent_m[0, 0])) <= 1e-12 and abs(float(parent_m[1, 1])) <= 1e-12:
        # Exact +/-90 deg rotated Canvas: local Y band maps solely to root X band.
        a = float(parent_m[0, 1]) * y0 + float(parent_m[0, 2])
        b = float(parent_m[0, 1]) * y1 + float(parent_m[0, 2])
        return max(a, b) <= nx0 or min(a, b) >= nx1
    if abs(float(parent_m[0, 1])) <= 1e-12 and abs(float(parent_m[1, 0])) <= 1e-12:
        # Exact axis-aligned scaled/flipped Canvas: local Y band maps solely to root Y band.
        a = float(parent_m[1, 1]) * y0 + float(parent_m[1, 2])
        b = float(parent_m[1, 1]) * y1 + float(parent_m[1, 2])
        return max(a, b) <= ny0 or min(a, b) >= ny1
    return False


def _text_node_outside_crop(
    node: ET.Element, px: float, py: float, st: _GearEvalState, parent_m: np.ndarray | None = None
) -> bool:
    return _text_node_outside_box(node, px, py, st, st.box_n, parent_m=parent_m)


_PATH_TOKEN = re.compile(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_PATH_ALLOWED_STROKES = frozenset(
    {"Stroke", "StrokeThickness", "StrokeLineJoin", "StrokeMiterLimit", "StrokeStartLineCap", "StrokeEndLineCap"}
)


def _fuel_ov(node: ET.Element, st: _GearEvalState) -> Mapping[str, str | float] | None:
    """Return any static full-tank `{Binding Fuel}` override for `node` by explicit `x:Name`/`Name` only."""
    return st.fuel_t1.get(_node_name(node))


def _fuel_vis_op(node: ET.Element, st: _GearEvalState) -> tuple[str, float]:
    """Return `(Visibility, Opacity)` for `node`, applying any static full-tank `{Binding Fuel}` override."""
    ov = _fuel_ov(node, st)
    vis = str(ov["vis"]) if (ov and "vis" in ov) else node.get("Visibility", "Visible")
    op = float(ov["op"]) if (ov and "op" in ov) else float(node.get("Opacity", 1))
    return vis, op


def _is_fuel_zero_op(node: ET.Element, st: _GearEvalState) -> bool:
    """True when static `{Binding Fuel}` sets `Opacity = 0.0` at `t = 1.0` on an exclusive target."""
    name = _node_name(node)
    ov = st.fuel_t1.get(name)
    return bool(ov and "op" in ov and float(ov["op"]) == 0.0 and name not in st.controlled_targets)


def _is_static_hidden(node: ET.Element, st: _GearEvalState) -> bool:
    """True when `node` has static (or Fuel t=1.0) Visibility='Hidden'/'Collapsed' and no active storyboard/trigger can alter it."""
    ov = _fuel_ov(node, st)
    vis = str(ov["vis"]) if (ov and "vis" in ov) else node.get("Visibility", "Visible")
    if vis not in {"Hidden", "Collapsed"}:
        return False
    if _VIS_TRIGGER_SENTINEL in st.all_targets or _subtree_has_target(node, st.all_targets):
        return False
    if "Style" in node.attrib:
        return node.tag == f"{_LOCAL}FastTextBlock" and _resolve_text_style(node, st) is not None
    return True


def _read_path_nums(tokens: list[str], start: int) -> tuple[list[float], int] | None:
    nums: list[float] = []
    i = start
    while i < len(tokens) and not tokens[i].isalpha():
        try:
            val = float(tokens[i])
        except ValueError:
            return None
        if not math.isfinite(val):
            return None
        nums.append(val)
        i += 1
    return nums, i


def _step_path_cmd(
    cmd: str, count: int, segs: int, *, in_subpath: bool, has_joins: bool
) -> tuple[bool, int, bool] | None:
    if cmd in {"Z", "z"}:
        return (False, 0, True) if (in_subpath and count == 0) else None
    if cmd in {"M", "m"}:
        if count < 2 or count % 2 != 0:
            return None
        new_segs = (count // 2) - 1
        return True, new_segs, has_joins or new_segs >= 2
    if not in_subpath or count == 0:
        return None
    if cmd in {"L", "l"}:
        if count % 2 != 0:
            return None
        new_segs = segs + count // 2
    elif cmd in {"H", "h", "V", "v"}:
        new_segs = segs + count
    else:
        return None
    return True, new_segs, has_joins or new_segs >= 2


def _path_data_poly_info(data: str) -> tuple[bool, bool] | None:
    """Validate strictly polygonal WPF Path mini-language (`M/m/L/l/H/h/V/v/Z/z`); return `(True, has_joins)` or None."""
    if not data:
        return None
    tokens = _PATH_TOKEN.findall(data)
    if not tokens or "".join(tokens) != re.sub(r"[\s,]+", "", data):
        return None
    i = 0
    in_subpath = False
    segs = 0
    has_joins = False
    while i < len(tokens):
        cmd = tokens[i]
        if not cmd.isalpha():
            return None
        parsed = _read_path_nums(tokens, i + 1)
        if parsed is None:
            return None
        nums, i = parsed
        stepped = _step_path_cmd(cmd, len(nums), segs, in_subpath=in_subpath, has_joins=has_joins)
        if stepped is None:
            return None
        in_subpath, segs, has_joins = stepped
    return True, has_joins


def _path_stroke_pad(node: ET.Element, *, has_joins: bool) -> float | None:
    if any("Stroke" in k and k not in _PATH_ALLOWED_STROKES for k in node.attrib):
        return None
    if "Stroke" not in node.attrib or node.get("Stroke") in {"Transparent", "#00000000"}:
        return 0.0
    try:
        sw = float(node.get("StrokeThickness", 1.0))
    except ValueError:
        return None
    if not math.isfinite(sw) or sw < 0.0:
        return None
    if sw == 0.0:
        return 0.0
    join = node.get("StrokeLineJoin", "Miter")
    if not has_joins or join in {"Round", "Bevel"}:
        return sw / 2.0
    if join == "Miter":
        try:
            miter = float(node.get("StrokeMiterLimit", 10.0))
        except ValueError:
            return None
        return (sw * miter / 2.0) if (math.isfinite(miter) and miter >= 1.0) else None
    return None


def _static_path_box_and_matrix(
    node: ET.Element, rx: float, ry: float, st: _GearEvalState
) -> tuple[np.ndarray, float, float, float] | None:
    """Return `(local_m, rw, rh, pad)` for a static untargeted bounded polygonal `<Path>`, else None."""
    if (
        _subtree_has_target(node, st.all_targets)
        or node.attrib.keys() & (_UNSUPPORTED_ELEM_ATTRS | {"OpacityMask", "Effect"})
        or node.get("Stretch") not in {"Fill", "Uniform"}
        or "Width" not in node.attrib
        or "Height" not in node.attrib
        or any(c.tag != f"{_UI}Path.RenderTransform" for c in node)
    ):
        return None
    try:
        rw, rh = float(node.attrib["Width"]), float(node.attrib["Height"])
    except ValueError:
        return None
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh)) or rw < 0.0 or rh < 0.0:
        return None
    poly = _path_data_poly_info(node.get("Data", ""))
    if poly is None:
        return None
    pad = _path_stroke_pad(node, has_joins=poly[1])
    if pad is None:
        return None
    local_m = _element_affine_matrix(node, "Path", rx, ry, rw, rh)
    if local_m is None:
        return None
    return local_m, rw, rh, pad


def _static_path_outside(
    node: ET.Element, px: float, py: float, st: _GearEvalState, parent_m: np.ndarray | None = None
) -> bool:
    rx = float(node.get("Canvas.Left", 0)) if parent_m is not None else px + float(node.get("Canvas.Left", 0))
    ry = float(node.get("Canvas.Top", 0)) if parent_m is not None else py + float(node.get("Canvas.Top", 0))
    info = _static_path_box_and_matrix(node, rx, ry, st)
    if info is None:
        return False
    local_m, rw, rh, pad = info
    tot_m = (parent_m @ local_m) if parent_m is not None else local_m
    x0, y0, x1, y1 = _transform_box_aabb(tot_m, -pad, -pad, rw + pad, rh + pad)
    nx0, ny0, nx1, ny1 = st.box_n
    return x1 <= nx0 or x0 >= nx1 or y1 <= ny0 or y0 >= ny1


def _static_path_local_aabb(node: ET.Element, st: _GearEvalState) -> tuple[float, float, float, float] | None:
    rx, ry = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    info = _static_path_box_and_matrix(node, rx, ry, st)
    if info is None:
        return None
    local_m, rw, rh, pad = info
    return _transform_box_aabb(local_m, -pad, -pad, rw + pad, rh + pad)


def _is_empty_path(node: ET.Element, name: str, st: _GearEvalState) -> bool:
    """Zero-size unstroked Blend Path artefact (Stretch='Fill' or no Fill; e.g. Data='M-32,608')."""
    return (
        float(node.get("Width", -1)) == 0.0
        and float(node.get("Height", -1)) == 0.0
        and "Stroke" not in node.attrib
        and (node.get("Stretch") == "Fill" or "Fill" not in node.attrib)
        and not (node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS)
        and name not in st.all_targets
        and len(node) == 0
    )


def _rect_or_image_outside(
    node: ET.Element,
    tag: str,
    px: float,
    py: float,
    name: str,
    st: _GearEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    rx = float(node.get("Canvas.Left", 0)) if parent_m is not None else px + float(node.get("Canvas.Left", 0))
    ry = float(node.get("Canvas.Top", 0)) if parent_m is not None else py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh)) or rw < 0 or rh < 0:
        return False
    if tag == "Rectangle" and "Stroke" in node.attrib:
        sw = float(node.get("StrokeThickness", 1.0))
        if not math.isfinite(sw) or sw < 0:
            return False
    if tag == "Image" and (rw <= 0 or rh <= 0):
        if "Width" in node.attrib and "Height" in node.attrib:
            return False
        img = _resolve_rgba8(node, st)
        if img is None:
            return False
        dims = _image_resolved_dims(node, img.shape[1], img.shape[0])
        if dims is None:
            return False
        rw, rh = dims
    rto = _parse_rto(node)
    if rto is None:
        return False
    tg = _element_transform(node, tag)
    if tg is not None:
        if name not in st.anim_map and name not in st.geom_targets:
            tg = _apply_tg_overrides(tg, _fuel_ov(node, st))
        # WPF Rectangle.Stroke is strictly inset inside [0, W] x [0, H] (stroke_pad = 0.0).
        return _animated_outside(
            rx, ry, rw, rh, tg, rto, st.anim_map.get(name), st.box_n, stroke_pad=0.0, parent_m=parent_m
        )
    if name in st.anim_map or name in st.geom_targets:
        return False
    local_m = _element_affine_matrix(node, tag, rx, ry, rw, rh, transform_overrides=_fuel_ov(node, st))
    if local_m is None:
        return False
    tot_m = (parent_m @ local_m) if parent_m is not None else local_m
    x0, y0, x1, y1 = _transform_box_aabb(tot_m, 0.0, 0.0, rw, rh)
    nx0, ny0, nx1, ny1 = st.box_n
    return x1 <= nx0 or x0 >= nx1 or y1 <= ny0 or y0 >= ny1


def _canvas_bg_outside(
    node: ET.Element,
    next_px: float,
    next_py: float,
    next_m: np.ndarray | None,
    box_n: tuple[int, int, int, int],
) -> bool:
    if node.get("Background", "Transparent") in {"Transparent", "#00000000"}:
        return True
    cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not (math.isfinite(cw) and math.isfinite(ch)) or cw < 0 or ch < 0:
        return False
    nx0, ny0, nx1, ny1 = box_n
    if next_m is None:
        return next_px >= nx1 or next_px + cw <= nx0 or next_py >= ny1 or next_py + ch <= ny0
    x0, y0, x1, y1 = _transform_box_aabb(next_m, 0.0, 0.0, cw, ch)
    return x1 <= nx0 or x0 >= nx1 or y1 <= ny0 or y0 >= ny1


_EMPTY_AABB: tuple[float, float, float, float] = (math.inf, math.inf, -math.inf, -math.inf)


def _union_aabb(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> tuple[float, float, float, float]:
    if a == _EMPTY_AABB:
        return b
    if b == _EMPTY_AABB:
        return a
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def _rect_or_image_local_aabb(
    node: ET.Element, tag: str, name: str, st: _GearEvalState
) -> tuple[float, float, float, float] | None:
    """Conservative parent-space AABB of one Rectangle/Image over base + storyboard keyframes."""
    if _is_static_hidden(node, st) or _is_fuel_zero_op(node, st):
        return _EMPTY_AABB
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return None
    rx, ry = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh)) or rw < 0 or rh < 0:
        return None
    if tag == "Rectangle" and "Stroke" in node.attrib:
        sw = float(node.get("StrokeThickness", 1.0))
        if not math.isfinite(sw) or sw < 0:
            return None
    if tag == "Image" and (rw <= 0 or rh <= 0):
        if "Width" in node.attrib and "Height" in node.attrib:
            return None
        img = _resolve_rgba8(node, st)
        if img is None:
            return None
        dims = _image_resolved_dims(node, img.shape[1], img.shape[0])
        if dims is None:
            return None
        rw, rh = dims
    rto = _parse_rto(node)
    if rto is None:
        return None
    tg = _element_transform(node, tag)
    if tg is not None:
        if name not in st.anim_map and name not in st.geom_targets:
            tg = _apply_tg_overrides(tg, _fuel_ov(node, st))
        return _animated_box_aabb(rx, ry, rw, rh, tg, rto, st.anim_map.get(name), stroke_pad=0.0)
    if name in st.anim_map or name in st.geom_targets:
        return None
    local_m = _element_affine_matrix(node, tag, rx, ry, rw, rh, transform_overrides=_fuel_ov(node, st))
    return _transform_box_aabb(local_m, 0.0, 0.0, rw, rh) if local_m is not None else None


def _canvas_rt_child(node: ET.Element, st: _GearEvalState) -> tuple[bool, ET.Element | None]:
    """Validate property children on `<Canvas>`, returning `(ok, RenderTransform_or_None)`."""
    rt_tag = f"{_UI}Canvas.RenderTransform"
    rt_node: ET.Element | None = None
    for c in node:
        ctag = c.tag.split("}")[-1]
        if "." not in ctag or c.tag.endswith("VisualStateGroups"):
            continue
        if c.tag == rt_tag and rt_node is None and not _subtree_has_target(c, st.all_targets):
            rt_node = c
            continue
        return False, None
    return True, rt_node


def _canvas_children_aabb(node: ET.Element, st: _GearEvalState) -> tuple[float, float, float, float] | None:
    acc = _EMPTY_AABB
    for child in node:
        if child.tag == f"{_UI}Canvas.RenderTransform":
            continue
        cb = _subtree_local_aabb(child, st)
        if cb is None:
            return None
        acc = _union_aabb(acc, cb)
    return acc


def _animated_canvas_local_aabb(
    node: ET.Element, name: str, st: _GearEvalState
) -> tuple[float, float, float, float] | None:
    """Conservative parent-space swept AABB for an animated nested `<Canvas>` subtree (#935 Part 9F)."""
    if node.get("ClipToBounds", "False") == "True" or node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return None
    ok_rt, rt_node = _canvas_rt_child(node, st)
    if not ok_rt:
        return None
    anim = st.anim_map.get(name)
    if anim is None or "other" in anim:
        return None
    tg = _parse_transform_group(rt_node) if rt_node is not None else (1.0, 1.0, 0.0, 0.0, 0.0)
    if tg is None:
        return None
    rto = _parse_rto(node)
    if rto is None:
        return None
    cx, cy = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not all(math.isfinite(v) for v in (cx, cy, cw, ch)) or cw < 0 or ch < 0:
        return None
    has_non_trans = tg[0] != 1.0 or tg[1] != 1.0 or tg[4] != 0.0 or any(k in anim for k in ("sx", "sy", "rot"))
    if has_non_trans and rto != (0.0, 0.0) and ("Width" not in node.attrib or "Height" not in node.attrib):
        return None
    child_box = _canvas_children_aabb(node, st)
    if child_box is None:
        return None
    has_bg = node.get("Background", "Transparent") not in {"Transparent", "#00000000"}
    if child_box == _EMPTY_AABB and not has_bg:
        return _EMPTY_AABB
    return _animated_box_aabb(
        cx,
        cy,
        cw,
        ch,
        tg,
        rto,
        anim,
        local_box=None if child_box == _EMPTY_AABB else child_box,
        include_self_rect=has_bg,
    )


def _subtree_local_aabb(node: ET.Element, st: _GearEvalState) -> tuple[float, float, float, float] | None:
    """Conservative parent-space AABB enclosing all poses of every drawable element under `node`."""
    tag = node.tag.split("}")[-1]
    name = _node_name(node, tag)
    if tag in {"StoryboardController", "VisualStateManager.VisualStateGroups"}:
        return _EMPTY_AABB
    if tag == "Path":
        if _is_empty_path(node, name, st) or _is_static_hidden(node, st) or _is_fuel_zero_op(node, st):
            return _EMPTY_AABB
        return _static_path_local_aabb(node, st)
    if tag == "Canvas":
        if _is_static_hidden(node, st) or _is_fuel_zero_op(node, st):
            return _EMPTY_AABB
        if name in st.geom_targets or name in st.anim_map:
            return _animated_canvas_local_aabb(node, name, st)
        if node.get("ClipToBounds", "False") == "True" or node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
            return None
        local_m = _canvas_transform_matrix(node, name, st)
        if local_m is None:
            return None
        child_box = _canvas_children_aabb(node, st)
        if child_box is None:
            return None
        if node.get("Background", "Transparent") not in {"Transparent", "#00000000"}:
            cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
            if not (math.isfinite(cw) and math.isfinite(ch)) or cw < 0 or ch < 0:
                return None
            child_box = _union_aabb(child_box, (0.0, 0.0, cw, ch))
        return _EMPTY_AABB if child_box == _EMPTY_AABB else _transform_box_aabb(local_m, *child_box)
    if tag in ("Rectangle", "Image"):
        return _rect_or_image_local_aabb(node, tag, name, st)
    if tag == "FastTextBlock":
        if (
            _is_static_hidden(node, st)
            or _is_fuel_zero_op(node, st)
            or (node.get("Text", "") in _UNRESOLVED_TEXT_BINDINGS and not _subtree_has_target(node, st.all_targets))
        ):
            return _EMPTY_AABB
        return _text_node_bounds(node, 0.0, 0.0, st)
    return None


def _subtree_outside_crop(
    node: ET.Element,
    px: float,
    py: float,
    st: _GearEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    """True if every drawable element in `node`'s subtree is strictly outside `st.box_n`."""
    tag = node.tag.split("}")[-1]
    name = _node_name(node, tag)
    if tag in {"StoryboardController", "VisualStateManager.VisualStateGroups"}:
        return True
    if tag == "Path":
        return (
            _is_empty_path(node, name, st)
            or _is_static_hidden(node, st)
            or _is_fuel_zero_op(node, st)
            or _static_path_outside(node, px, py, st, parent_m)
        )
    if tag == "Canvas":
        if _is_static_hidden(node, st) or _is_fuel_zero_op(node, st):
            return True
        if name in st.geom_targets:
            local_box = _animated_canvas_local_aabb(node, name, st)
            if local_box is None:
                return False
            if local_box == _EMPTY_AABB:
                return True
            x0, y0, x1, y1 = (
                _transform_box_aabb(parent_m, *local_box)
                if parent_m is not None
                else (local_box[0] + px, local_box[1] + py, local_box[2] + px, local_box[3] + py)
            )
            nx0, ny0, nx1, ny1 = st.box_n
            return x1 <= nx0 or x0 >= nx1 or y1 <= ny0 or y0 >= ny1
        if node.get("ClipToBounds", "False") == "True" or node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
            return False
        local_m = _canvas_transform_matrix(node, name, st)
        if local_m is None:
            return False
        next_px, next_py, next_m = _compose_canvas_frame(px, py, parent_m, local_m)
        if not _canvas_bg_outside(node, next_px, next_py, next_m, st.box_n):
            return False
        return all(
            _subtree_outside_crop(child, next_px, next_py, st, next_m)
            for child in node
            if child.tag != f"{_UI}Canvas.RenderTransform"
        )
    if tag in ("Rectangle", "Image"):
        return (
            _is_static_hidden(node, st)
            or _is_fuel_zero_op(node, st)
            or _rect_or_image_outside(node, tag, px, py, name, st, parent_m)
        )
    if tag == "FastTextBlock":
        if (
            _is_static_hidden(node, st)
            or _is_fuel_zero_op(node, st)
            or (node.get("Text", "") in _UNRESOLVED_TEXT_BINDINGS and not _subtree_has_target(node, st.all_targets))
        ):
            return True
        return _text_node_outside_crop(node, px, py, st, parent_m)
    return False


def _resolve_text_style(node: ET.Element, st: _GearEvalState) -> dict[str, str] | None:
    if "Style" not in node.attrib:
        return {}
    match = _STYLE_REF.search(node.attrib["Style"])
    if match is None:
        return None
    key = match.group(1).strip()
    return st.styles.get(key)


def _text_transform(node: ET.Element) -> tuple[float, float, float, float, float] | None:
    """Static Scale -> SkewX -> Translate. Explicit centres and rotation remain unsupported."""
    if not len(node):
        return 1.0, 1.0, 0.0, 0.0, 0.0
    if len(node) != 1 or node[0].tag != f"{_LOCAL}FastTextBlock.RenderTransform":
        return None
    items = _iter_transforms(node[0])
    if items is None:
        return None
    values = {}
    last = -1
    for el in items:
        tag = el.tag.split("}")[-1]
        rank = _TRANSFORM_ORDER.get(tag)
        if rank is None or rank <= last or el.attrib.keys() - _ALLOWED_TRANSFORM_ATTRS[tag] - {_NAME, "Name"}:
            return None
        last = rank
        values.update({k: float(v) for k, v in el.items() if k not in {_NAME, "Name"}})
        if any(values.get(k, 0) != 0 for k in ("CenterX", "CenterY", "AngleY", "Angle")):
            return None
    return (
        values.get("ScaleX", 1.0),
        values.get("ScaleY", 1.0),
        values.get("AngleX", 0.0),
        values.get("X", 0.0),
        values.get("Y", 0.0),
    )


_SpeedBlock = tuple[_Font, float, float, float, float, float, np.ndarray | None]


@dataclass
class _GearEvalState:
    crop_s: tuple[int, int, int, int]
    box_n: tuple[int, int, int, int]
    scale: float
    fonts: dict[str, _Font]
    all_fonts: dict[str, _Font]
    styles: dict[str, dict[str, str]]
    all_targets: set[str]
    controlled_targets: set[str]
    geom_targets: set[str]
    anim_map: dict[str, dict]
    resolve: object
    gear_char: str
    rgb: np.ndarray | None = None
    gear_blocks: list[tuple[_Font, float, float, float, float, str, float, np.ndarray | None]] | None = None
    speed_slot: int | None = None  # None: gear mode, -1: speed complement, 0..2: digit slot
    speed_char: str = ""
    speed_blocks: list[_SpeedBlock] | None = None
    used_image: bool = False
    analog_gear: _AnalogGearPlan | None = None
    analog_t: float | None = None
    analog_hits: int = 0
    startup_hidden: frozenset[str] = frozenset()
    startup_visible: frozenset[str] = frozenset()
    fuel_t1: Mapping[str, Mapping[str, str | float]] = _EMPTY_FUEL_T1
    needle_target: str | None = None
    needle_targets: frozenset[str] = frozenset()
    needle_hits: list | None = None
    needle_hit_names: list[str] | None = None
    post_needle_rgb: np.ndarray | None = None
    post_needle_rgbs: dict[str, np.ndarray] | None = None
    post_needle_painted: dict[str, np.ndarray] | None = None
    skipped_texts: list[tuple[ET.Element, float, float, np.ndarray | None]] | None = None
    skip_gear: bool = False
    defer_skip_check: bool = False
    z_seq: int = 0
    gear_z: int | None = None
    speed_z: int | None = None
    needle_z: dict[str, int] | None = None
    analog_z_min: int | None = None
    analog_z_max: int | None = None

    def __post_init__(self):
        self.gear_blocks = []
        self.speed_blocks = []
        self.needle_hits = []
        self.needle_hit_names = []
        self.post_needle_rgbs = {}
        self.post_needle_painted = {}
        self.needle_z = {}
        self.skipped_texts = []
        if self.needle_target is not None:
            self.needle_targets = self.needle_targets | {self.needle_target}

    def is_analog_target(self, name: str) -> bool:
        return self.analog_gear is not None and self.analog_t is not None and name in self.analog_gear.tracks

    def next_z(self) -> int:
        self.z_seq += 1
        return self.z_seq

    def record_analog_hit(self) -> None:
        self.analog_hits += 1
        z = self.next_z()
        self.analog_z_min = z if self.analog_z_min is None else min(self.analog_z_min, z)
        self.analog_z_max = z if self.analog_z_max is None else max(self.analog_z_max, z)


def _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, gear_char="", **kw) -> _GearEvalState:
    styles, all_targets, ctrl_targets, geom_targets, anim_map, startup_hidden, startup_visible, fuel_t1 = page_ctx
    return _GearEvalState(
        crop_s,
        box_n,
        scale,
        fonts,
        all_fonts,
        styles,
        all_targets,
        ctrl_targets,
        geom_targets,
        anim_map,
        resolve,
        gear_char,
        startup_hidden=startup_hidden,
        startup_visible=startup_visible,
        fuel_t1=fuel_t1,
        **kw,
    )


def _analog_tx_ty(name: str, st: _GearEvalState, node: ET.Element, tag: str) -> tuple[float | None, float | None]:
    if not st.is_analog_target(name):
        return None, None
    assert st.analog_gear is not None and st.analog_t is not None
    tracks = st.analog_gear.tracks[name]
    if "tx" not in tracks and "ty" not in tracks:
        return None, None
    tg = _element_transform(node, tag)
    if tg is None:
        return None, None
    tx = st.analog_gear.eval_double(name, "tx", st.analog_t, tg[2]) if "tx" in tracks else None
    ty = st.analog_gear.eval_double(name, "ty", st.analog_t, tg[3]) if "ty" in tracks else None
    return tx, ty


def _mark_post_needle_mask(st: _GearEvalState, mask: np.ndarray) -> None:
    if not st.post_needle_painted:
        return
    for buf in st.post_needle_painted.values():
        buf |= mask


def _mark_post_needle_rect(
    st: _GearEvalState,
    bounds: tuple[float, float, float, float],
    clipped: tuple[float, float, float, float],
    op: float,
) -> None:
    if not st.post_needle_painted or op <= 0.0:
        return
    ox, oy, x_end, y_end = st.crop_s
    th, tw = y_end - oy, x_end - ox
    ex0, ey0, ex1, ey1 = clipped
    if clipped == st.box_n:
        _mark_post_needle_mask(st, np.ones((th, tw), dtype=bool))
        return
    se = [v * st.scale for v in (ex0, ey0, ex1, ey1)]
    if any(abs(v - round(v)) > 1e-6 for v in se):
        tmp = np.zeros((th, tw, 3), np.uint8)
        _composite_dx11_rect(tmp, (255, 255, 255), bounds, st.crop_s, st.scale, op)
        _mark_post_needle_mask(st, tmp[..., 0] > 0)
        return
    ix0, iy0, ix1, iy1 = (int(round(v)) for v in se)
    mask = np.zeros((th, tw), dtype=bool)
    mask[iy0 - oy : iy1 - oy, ix0 - ox : ix1 - ox] = True
    _mark_post_needle_mask(st, mask)


def _fill_rect_pixels(
    st: _GearEvalState,
    col: tuple[int, int, int],
    bounds: tuple[float, float, float, float],
    clipped: tuple[float, float, float, float],
    op: float,
) -> bool:
    ox, oy, x_end, y_end = st.crop_s
    ex0, ey0, ex1, ey1 = clipped
    if op == 1.0 and clipped == st.box_n:
        st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
        _mark_post_needle_rect(st, bounds, clipped, op)
        return True
    if st.rgb is None:
        return False
    se = [v * st.scale for v in (ex0, ey0, ex1, ey1)]
    if any(abs(v - round(v)) > 1e-6 for v in se):
        _composite_dx11_rect(st.rgb, col, bounds, st.crop_s, st.scale, op)
        _mark_post_needle_rect(st, bounds, clipped, op)
        return True
    ix0, iy0, ix1, iy1 = (int(round(v)) for v in se)
    _over(st.rgb[iy0 - oy : iy1 - oy, ix0 - ox : ix1 - ox], np.array((*col, 255), np.uint8), op)
    _mark_post_needle_rect(st, bounds, clipped, op)
    return True


def _parse_rect_paint(
    node: ET.Element,
) -> tuple[tuple[int, int, int] | None, float, tuple[int, int, int] | None, float, float] | None:
    """Parse Rectangle Fill, Stroke and StrokeThickness with brush alpha (WPF default thickness 1.0)."""
    if any("Stroke" in k and k not in {"Stroke", "StrokeThickness"} for k in node.attrib):
        return None
    fill_raw = node.get("Fill")
    if fill_raw is None or fill_raw in {"Transparent", "#00000000"}:
        fill_col, fill_a = None, 0.0
    else:
        parsed_fill = _xaml_colour_alpha(fill_raw)
        if parsed_fill is None:
            return None
        fill_col, fill_a = parsed_fill if parsed_fill[1] > 0.0 else (None, 0.0)
    if "Stroke" not in node.attrib:
        return fill_col, fill_a, None, 0.0, 0.0
    sw = float(node.get("StrokeThickness", 1.0))
    if not math.isfinite(sw) or sw < 0.0:
        return None
    stroke_raw = node.get("Stroke")
    if stroke_raw in {"Transparent", "#00000000"}:
        return fill_col, fill_a, None, 0.0, 0.0
    parsed_stroke = _xaml_colour_alpha(stroke_raw)
    if parsed_stroke is None:
        return None
    stroke_col, stroke_a = parsed_stroke if parsed_stroke[1] > 0.0 else (None, 0.0)
    return fill_col, fill_a, stroke_col, stroke_a, sw


def _rect_covers_box_interior(
    m: np.ndarray,
    rw: float,
    rh: float,
    sw: float,
    *,
    has_stroke: bool,
    box_n: tuple[int, int, int, int],
) -> bool:
    """True when the stroke-clear fill interior [t, rw-t] x [t, rh-t] mapped by `m` covers `box_n`."""
    t = sw if has_stroke else 0.0
    if rw - 2.0 * t <= 0.0 or rh - 2.0 * t <= 0.0:
        return False
    det = float(m[0, 0] * m[1, 1] - m[0, 1] * m[1, 0])
    if abs(det) <= 1e-12:
        return False
    inv = np.linalg.inv(m)
    nx0, ny0, nx1, ny1 = box_n
    for x in (nx0, nx1):
        for y in (ny0, ny1):
            lx = float(inv[0, 0] * x + inv[0, 1] * y + inv[0, 2])
            ly = float(inv[1, 0] * x + inv[1, 1] * y + inv[1, 2])
            if lx < t - 1e-9 or lx > rw - t + 1e-9 or ly < t - 1e-9 or ly > rh - t + 1e-9:
                return False
    return True


def _mark_same_colour_post_needle(
    st: _GearEvalState,
    fill_col: tuple[int, int, int],
    stroke_col: tuple[int, int, int] | None,
    sw: float,
    tot_m: np.ndarray,
    rw: float,
    rh: float,
    bounds: tuple[float, float, float, float],
    clipped: tuple[float, float, float, float],
    fill_op: float,
    *,
    stroke_op: float,
    has_active_stroke: bool,
    rad_x: float,
    rad_y: float,
) -> bool:
    if not st.post_needle_painted or (fill_op <= 0.0 and stroke_op <= 0.0):
        return True
    if rad_x != 0.0 or rad_y != 0.0:
        return False
    if _is_axis_aligned_pos(tot_m) and not has_active_stroke:
        _mark_post_needle_rect(st, bounds, clipped, fill_op)
        return True
    assert st.rgb is not None
    tmp = np.zeros_like(st.rgb)
    mask = _composite_dx11_stroked_rect(
        tmp,
        fill_col,
        stroke_col if has_active_stroke else None,
        sw,
        tot_m,
        rw,
        rh,
        st.crop_s,
        st.scale,
        fill_op,
        stroke_op=stroke_op,
    )
    if mask is not None:
        _mark_post_needle_mask(st, mask)
    return True


def _paint_rect_on_crop(
    st: _GearEvalState,
    fill_col: tuple[int, int, int] | None,
    stroke_col: tuple[int, int, int] | None,
    sw: float,
    tot_m: np.ndarray,
    rw: float,
    rh: float,
    bounds: tuple[float, float, float, float],
    clipped: tuple[float, float, float, float],
    fill_op: float,
    *,
    stroke_op: float,
    rad_x: float,
    rad_y: float,
) -> bool:
    has_active_stroke = stroke_col is not None and sw > 0.0 and stroke_op > 0.0
    if fill_col is None and not has_active_stroke:
        return st.rgb is not None
    # Identical colour over an already-uniform buffer is an exact no-op on backing RGB,
    # unless a live 2D needle was already recorded in painter order or a contrasting stroke is present.
    same_colour = (
        fill_col is not None
        and (not has_active_stroke or stroke_col == fill_col)
        and st.rgb is not None
        and (st.rgb == np.array(fill_col, np.uint8)).all()
    )
    if same_colour:
        return _mark_same_colour_post_needle(
            st,
            fill_col,
            stroke_col,
            sw,
            tot_m,
            rw,
            rh,
            bounds,
            clipped,
            fill_op,
            stroke_op=stroke_op,
            has_active_stroke=has_active_stroke,
            rad_x=rad_x,
            rad_y=rad_y,
        )
    if rad_x != 0.0 or rad_y != 0.0:
        return False
    if (
        fill_op == 1.0
        and fill_col is not None
        and _rect_covers_box_interior(
            tot_m, rw, rh, sw, has_stroke=has_active_stroke and stroke_col != fill_col, box_n=st.box_n
        )
    ):
        ox, oy, x_end, y_end = st.crop_s
        st.rgb = np.full((y_end - oy, x_end - ox, 3), fill_col, np.uint8)
        _mark_post_needle_mask(st, np.ones((y_end - oy, x_end - ox), dtype=bool))
        return True
    if not has_active_stroke and _is_axis_aligned_pos(tot_m):
        assert fill_col is not None
        return _fill_rect_pixels(st, fill_col, bounds, clipped, fill_op)
    if st.rgb is None:
        return False
    mask = _composite_dx11_stroked_rect(
        st.rgb,
        fill_col,
        stroke_col if has_active_stroke else None,
        sw,
        tot_m,
        rw,
        rh,
        st.crop_s,
        st.scale,
        fill_op,
        stroke_op=stroke_op,
    )
    if mask is not None:
        _mark_post_needle_mask(st, mask)
    return True


def _eval_rect(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    op: float,
    st: _GearEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    if _rect_or_image_outside(node, "Rectangle", px, py, name, st, parent_m):
        return True
    is_ag = st.is_analog_target(name)
    rx = float(node.get("Canvas.Left", 0)) if parent_m is not None else px + float(node.get("Canvas.Left", 0))
    ry = float(node.get("Canvas.Top", 0)) if parent_m is not None else py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    rad_x, rad_y = float(node.get("RadiusX", 0)), float(node.get("RadiusY", 0))
    if (
        not all(math.isfinite(v) for v in (rx, ry, rw, rh, rad_x, rad_y))
        or rw < 0
        or rh < 0
        or (name in st.all_targets and not is_ag)
    ):
        return False
    paint = _parse_rect_paint(node)
    if paint is None:
        return False
    fill_col, fill_a, stroke_col, stroke_a, sw = paint
    ov_tx, ov_ty = _analog_tx_ty(name, st, node, "Rectangle")
    fuel_ov = None if is_ag else _fuel_ov(node, st)
    local_m = _element_affine_matrix(
        node, "Rectangle", rx, ry, rw, rh, override_tx=ov_tx, override_ty=ov_ty, transform_overrides=fuel_ov
    )
    if local_m is None:
        return False
    tot_m = (parent_m @ local_m) if parent_m is not None else local_m
    if is_ag:
        st.record_analog_hit()
    nx0, ny0, nx1, ny1 = st.box_n
    bounds = _transform_box_aabb(tot_m, 0.0, 0.0, rw, rh)
    clipped = (max(nx0, bounds[0]), max(ny0, bounds[1]), min(nx1, bounds[2]), min(ny1, bounds[3]))
    if clipped[2] <= clipped[0] or clipped[3] <= clipped[1]:
        return is_ag
    return _paint_rect_on_crop(
        st,
        fill_col,
        stroke_col,
        sw,
        tot_m,
        rw,
        rh,
        bounds,
        clipped,
        op * fill_a,
        stroke_op=op * stroke_a,
        rad_x=rad_x,
        rad_y=rad_y,
    )


def _eval_needle_image(node: ET.Element, name: str, px: float, py: float, op: float, st: _GearEvalState) -> bool:
    """Validate and record a live AnalogSpeed/Tach rotating Image needle without baking it into st.rgb."""
    if op != 1.0 or st.rgb is None or st.needle_hits is None or st.needle_hit_names is None:
        return False
    # Reject OpacityMask or any non-RenderTransform property-element child on the needle Image.
    if any(child.tag != f"{_UI}Image.RenderTransform" for child in node):
        return False
    rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh)) or rw <= 0 or rh <= 0:
        return False
    rto = _parse_rto(node)
    tg = _element_transform(node, "Image")
    if rto is None or tg is None or tg[0] == 0.0 or tg[1] == 0.0:
        return False
    sx, sy, tx, ty, _ = tg
    img = st.resolve(node.attrib["Source"])
    if img.dtype != np.uint8 or img.ndim != 3 or img.shape[2] != 4 or np.any(img[..., :3] > img[..., 3:]):
        return False
    sh, sw = img.shape[:2]
    if not _valid_image_stretch(node, rw, rh, sw, sh):
        return False
    st.needle_hits.append((rx, ry, rw, rh, rto[0], rto[1], sx, sy, tx, ty, img))
    st.needle_hit_names.append(name)
    snap = st.rgb.copy()
    st.post_needle_rgb = snap
    if st.post_needle_rgbs is not None:
        st.post_needle_rgbs[name] = snap
    if st.post_needle_painted is not None:
        st.post_needle_painted[name] = np.zeros(st.rgb.shape[:2], dtype=bool)
    if st.needle_z is not None:
        st.needle_z[name] = st.next_z()
    return True


def _mark_post_needle_image_aligned(
    st: _GearEvalState,
    src: np.ndarray,
    iy0: int,
    iy1: int,
    ix0: int,
    ix1: int,
    op: float,
) -> None:
    if not st.post_needle_painted or op <= 0.0:
        return
    nx0, ny0 = st.box_n[0], st.box_n[1]
    ox, oy, x_end, y_end = st.crop_s
    if st.scale == 1.0:
        mask = np.zeros((y_end - oy, x_end - ox), dtype=bool)
        mask[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0] = src[..., 3] > 0
        _mark_post_needle_mask(st, mask)
        return
    nat_m = np.zeros(((y_end - oy) * 2, (x_end - ox) * 2), dtype=bool)
    nat_m[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0] = src[..., 3] > 0
    _mark_post_needle_mask(st, nat_m.reshape(y_end - oy, 2, x_end - ox, 2).any((1, 3)))


def _mark_post_needle_image_dx11(
    st: _GearEvalState,
    img: np.ndarray,
    bx0: float,
    by0: float,
    bw: float,
    bh: float,
    op: float,
) -> None:
    if not st.post_needle_painted or op <= 0.0:
        return
    alpha_img = np.empty_like(img)
    alpha_img[..., :3] = img[..., 3:4]
    alpha_img[..., 3] = img[..., 3]
    ox, oy, x_end, y_end = st.crop_s
    tmp = np.zeros((y_end - oy, x_end - ox, 3), np.uint8)
    _composite_dx11_image(tmp, alpha_img, bx0, by0, bw, bh, st.crop_s, st.scale, op)
    _mark_post_needle_mask(st, tmp[..., 0] > 0)


def _resolve_image_size(node: ET.Element, st: _GearEvalState) -> tuple[float, float, np.ndarray | None] | None:
    if "Width" in node.attrib and "Height" in node.attrib:
        rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
        return (rw, rh, None) if (math.isfinite(rw) and math.isfinite(rh) and rw > 0 and rh > 0) else None
    img = _resolve_rgba8(node, st)
    if img is None:
        return None
    dims = _image_resolved_dims(node, img.shape[1], img.shape[0])
    return (dims[0], dims[1], img) if dims is not None else None


def _blit_axis_image(st: _GearEvalState, img: np.ndarray, bounds: tuple[float, float, float, float], op: float) -> bool:
    assert st.rgb is not None
    nx0, ny0, nx1, ny1 = st.box_n
    ox, oy, x_end, y_end = st.crop_s
    bx0, by0, bx1, by1 = bounds
    bw, bh = bx1 - bx0, by1 - by0
    sh, sw = img.shape[:2]
    # Keep exact screen-aligned native-size images (1.0 integer or 0.5 even-aligned) byte-identical.
    exact_aligned = (
        (sh, sw) == (bh, bw)
        and bx0.is_integer()
        and by0.is_integer()
        and (st.scale == 1.0 or (st.scale == 0.5 and all(int(v) % 2 == 0 for v in (bx0, by0, bw, bh))))
    )
    if exact_aligned:
        ex0, ey0, ex1, ey1 = max(nx0, bx0), max(ny0, by0), min(nx1, bx1), min(ny1, by1)
        ix0, iy0, ix1, iy1 = int(ex0), int(ey0), int(ex1), int(ey1)
        src = img[iy0 - int(by0) : iy1 - int(by0), ix0 - int(bx0) : ix1 - int(bx0)]
        if st.scale == 1.0:
            _over(st.rgb[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
        else:
            nat = np.repeat(np.repeat(st.rgb, 2, axis=0), 2, axis=1)
            _over(nat[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
            st.rgb[:] = np.rint(nat.reshape(y_end - oy, 2, x_end - ox, 2, 3).mean((1, 3))).astype(np.uint8)
        _mark_post_needle_image_aligned(st, src, iy0, iy1, ix0, ix1, op)
        return True
    ok = _composite_dx11_image(st.rgb, img, bx0, by0, bw, bh, st.crop_s, st.scale, op)
    if ok:
        _mark_post_needle_image_dx11(st, img, bx0, by0, bw, bh, op)
    return ok


def _resolve_image_placement(
    node: ET.Element,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    ov_tx: float | None,
    ov_ty: float | None,
    parent_m: np.ndarray | None,
    *,
    transform_overrides: Mapping[str, str | float] | None = None,
) -> tuple[np.ndarray | None, tuple[float, float, float, float]] | None:
    if parent_m is None and not _has_transform_overrides(transform_overrides):
        axis_bounds = _elem_transformed_bounds(node, "Image", rx, ry, rw, rh, override_tx=ov_tx, override_ty=ov_ty)
        if axis_bounds is not None:
            return None, axis_bounds
    local_m = _element_affine_matrix(
        node,
        "Image",
        rx,
        ry,
        rw,
        rh,
        override_tx=ov_tx,
        override_ty=ov_ty,
        transform_overrides=transform_overrides,
    )
    if local_m is None:
        return None
    tot_m = (parent_m @ local_m) if parent_m is not None else local_m
    bounds = _transform_box_aabb(tot_m, 0.0, 0.0, rw, rh)
    return (None, bounds) if _is_axis_aligned_pos(tot_m) else (tot_m, bounds)


def _paint_resolved_image(
    node: ET.Element,
    st: _GearEvalState,
    img: np.ndarray | None,
    tot_m: np.ndarray | None,
    rw: float,
    rh: float,
    bounds: tuple[float, float, float, float],
    op: float,
) -> bool:
    assert st.rgb is not None
    if img is None:
        img = _resolve_rgba8(node, st)
        if img is None:
            return False
    if not _valid_image_stretch(node, rw, rh, img.shape[1], img.shape[0]):
        return False
    st.used_image = True
    if tot_m is None:
        return _blit_axis_image(st, img, bounds, op)
    ok, mask = _composite_dx11_affine_image(st.rgb, img, tot_m, rw, rh, st.crop_s, st.scale, op)
    if ok and mask is not None:
        _mark_post_needle_mask(st, mask)
    return ok


def _eval_image(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    op: float,
    st: _GearEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    if name in st.needle_targets:
        if _rect_or_image_outside(node, "Image", px, py, name, st, parent_m):
            return True
        return False if parent_m is not None else _eval_needle_image(node, name, px, py, op, st)
    if _rect_or_image_outside(node, "Image", px, py, name, st, parent_m):
        return True
    is_ag = st.is_analog_target(name)
    rx = float(node.get("Canvas.Left", 0)) if parent_m is not None else px + float(node.get("Canvas.Left", 0))
    ry = float(node.get("Canvas.Top", 0)) if parent_m is not None else py + float(node.get("Canvas.Top", 0))
    if not (math.isfinite(rx) and math.isfinite(ry)) or (name in st.all_targets and not is_ag) or st.rgb is None:
        return False
    sized = _resolve_image_size(node, st)
    if sized is None:
        return False
    rw, rh, img = sized
    ov_tx, ov_ty = _analog_tx_ty(name, st, node, "Image")
    fuel_ov = None if is_ag else _fuel_ov(node, st)
    placed = _resolve_image_placement(node, rx, ry, rw, rh, ov_tx, ov_ty, parent_m, transform_overrides=fuel_ov)
    if placed is None:
        return False
    tot_m, bounds = placed
    if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        return False
    if is_ag:
        st.record_analog_hit()
    nx0, ny0, nx1, ny1 = st.box_n
    if bounds[2] <= nx0 or bounds[0] >= nx1 or bounds[3] <= ny0 or bounds[1] >= ny1:
        return True
    return _paint_resolved_image(node, st, img, tot_m, rw, rh, bounds, op)


def _text_fg_alpha(node: ET.Element, props: dict[str, str]) -> float:
    parsed = _xaml_colour_alpha(node.get("Foreground") or props.get("Foreground"))
    return parsed[1] if parsed is not None else 0.0


def _text_layout(node, px, py, st, props, parent_m):
    """Resolve the same single-line layout for canvas, static tach ops and live cutouts."""
    if (
        _subtree_has_target(node, st.all_targets)
        or "LineHeight" in node.attrib
        or "LineHeight" in props
        or (parent_m is not None and node.get("Text") == "{Binding Speed}")
    ):
        return None
    params = _text_node_params(node, px if parent_m is None else 0, py if parent_m is None else 0, st)
    if params is None:
        return None
    ff, align, rto, left, top, w, sz, h, sx, sy, angle = params
    font = st.fonts.get(ff or "")
    fg_parsed = _xaml_colour_alpha(node.get("Foreground") or props.get("Foreground"))
    fg = fg_parsed[0] if (fg_parsed is not None and fg_parsed[1] > 0.0) else None
    origin = _parse_rto_str(rto)
    if font is None or fg is None or w <= 0 or origin is None or align not in ("Left", "Center", "Right"):
        return None
    # _vfont_glyph_xy applies ScaleX about W/2. Shift its anchor for other origins.
    left += (1 - sx) * (origin[0] - 0.5) * w
    if not math.isfinite(left):
        return None
    if sy != 1 or angle != 0:
        if origin[1] != 0 and h is None:
            return None
        if abs(math.remainder(angle, 180)) >= 89.999:
            return None
        # Translation is already in (left, top), so it also shifts the pivot.
        pivot = top + origin[1] * (h or 0.0)
        shear = math.tan(math.radians(angle)) * sy
        local = np.array(((1, shear, -shear * pivot), (0, sy, (1 - sy) * pivot), (0, 0, 1)))
        parent_m = local if parent_m is None else parent_m @ local
        if not np.isfinite(parent_m).all():
            return None
    return font, left, top, w, sz, align, sx, parent_m, fg


def _eval_text_binding(
    text: str,
    font: _Font,
    left: float,
    top: float,
    w: float,
    sz: float,
    align: str,
    sx: float,
    st: _GearEvalState,
    transform: np.ndarray | None = None,
) -> tuple[bool, str | None, float | None]:
    """Resolve a live binding or literal run. None skips drawing the binding into the base."""
    if text == "{Binding Speed}":
        if st.speed_slot is None or align != "Right" or _speed_font_metrics(font) is None:
            return False, None, None
        assert st.speed_blocks is not None
        st.speed_blocks.append((font, left, top, w, sz, sx, transform))
        st.speed_z = st.next_z()
        if st.speed_slot < 0 or not st.speed_char:
            return True, None, None
        step = sz * font.glyphs["0"].advance
        return True, st.speed_char, round(w - step) - st.speed_slot * step
    if text == "{Binding Gear}":
        if (st.speed_slot is not None and st.speed_slot >= 0 and not st.skip_gear) or (
            not st.skip_gear and not st.gear_char
        ):
            return False, None, None
        assert st.gear_blocks is not None
        st.gear_blocks.append((font, left, top, w, sz, align, sx, transform))
        st.gear_z = st.next_z()
        return (True, None, None) if st.skip_gear else (True, st.gear_char, None)
    if _literal_supported(font, text):
        return True, text, None
    return False, None, None


def _eval_text(
    node: ET.Element, px: float, py: float, op: float, st: _GearEvalState, parent_m: np.ndarray | None = None
) -> bool:
    if node.attrib.keys() & _UNSUPPORTED_TEXT_ATTRS:
        return False
    st_props = _resolve_text_style(node, st)
    fuel_ov = _fuel_ov(node, st)
    has_fuel_vis = bool(fuel_ov and "vis" in fuel_ov)
    if (
        st_props is None
        or (not has_fuel_vis and st_props.get("Visibility", "Visible") != "Visible")
        or st_props.keys() & _UNSUPPORTED_TEXT_ATTRS
    ):
        return False
    text = node.get("Text", "")
    if text in _UNRESOLVED_TEXT_BINDINGS:
        return not _subtree_has_target(node, st.all_targets)
    if _text_node_outside_crop(node, px, py, st, parent_m):
        return True
    if text in _NON_DSF_TEXT_BINDINGS:
        if _subtree_has_target(node, st.all_targets) or (st.speed_slot is not None and st.speed_slot >= 0):
            return False
        assert st.skipped_texts is not None
        st.skipped_texts.append((node, px, py, parent_m))
        return True
    layout = _text_layout(node, px, py, st, st_props, parent_m)
    if layout is None or st.rgb is None:
        return False
    font, left, top, w, sz, align, sx, transform, fg = layout
    eff_op = op * _text_fg_alpha(node, st_props)
    ok, ch, pen = _eval_text_binding(text, font, left, top, w, sz, align, sx, st, transform)
    if not ok or ch is None:
        return ok
    cov = _vfont_coverage(
        font,
        ch,
        st.crop_s,
        left=left,
        top=top,
        width=w,
        size=sz,
        align=align,
        scale_x=sx,
        opacity=eff_op,
        scale=st.scale,
        pen=pen,
        transform=transform,
    )
    st.rgb[:] = np.rint(st.rgb * (1.0 - cov[..., None]) + np.array(fg, float) * cov[..., None]).astype(np.uint8)
    if st.post_needle_painted and eff_op > 0.0:
        _mark_post_needle_mask(st, cov > 0.0)
    return True


def _eval_leaf_visibility(
    node: ET.Element,
    tag: str,
    px: float,
    py: float,
    name: str,
    st: _GearEvalState,
    parent_m: np.ndarray | None = None,
) -> tuple[bool, float | None]:
    """Resolve leaf visibility/opacity. Returns `(ok, opacity_or_None_if_skipped)`."""
    vis, op = _fuel_vis_op(node, st)
    if not (math.isfinite(op) and 0 <= op <= 1):
        return False, None
    if st.is_analog_target(name):
        assert st.analog_gear is not None and st.analog_t is not None
        vis = st.analog_gear.eval_visibility(name, st.analog_t, vis)
        op = st.analog_gear.eval_double(name, "op", st.analog_t, op)
        if not (math.isfinite(op) and 0 <= op <= 1):
            return False, None
        if vis != "Visible" or op == 0.0:
            if not _rect_or_image_outside(node, tag, px, py, name, st, parent_m):
                st.record_analog_hit()
            return True, None
        return True, op
    if name in st.startup_hidden or _is_static_hidden(node, st):
        return True, None
    if vis != "Visible":
        return _subtree_outside_crop(node, px, py, st, parent_m), None
    if op == 0.0 and name not in st.controlled_targets:
        return True, None
    return True, op


def _eval_node(
    node: ET.Element,
    root: ET.Element,
    px: float,
    py: float,
    st: _GearEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    tag = node.tag.split("}")[-1]
    name = _node_name(node, tag)
    if tag == "StoryboardController":
        return True
    if tag == "VisualStateManager.VisualStateGroups":
        return not any(
            e.tag not in {_UI + "VisualState", _UI + "VisualStateGroup"} or e.attrib.keys() - {_NAME}
            for e in node.iter()
            if e is not node
        )
    if tag == "Path":
        return (
            _is_empty_path(node, name, st)
            or _is_static_hidden(node, st)
            or _is_fuel_zero_op(node, st)
            or _static_path_outside(node, px, py, st, parent_m)
        )
    if tag == "Canvas":
        return _eval_canvas(node, root, px, py, name, st, parent_m)
    ok, op = _eval_leaf_visibility(node, tag, px, py, name, st, parent_m)
    if not ok or op is None:
        return ok
    if tag == "Rectangle":
        return _eval_rect(node, px, py, name, op, st, parent_m)
    if tag == "Image":
        return _eval_image(node, px, py, name, op, st, parent_m)
    if tag == "FastTextBlock":
        return _eval_text(node, px, py, op, st, parent_m)
    return False


def _gear_block_box(
    block: tuple[_Font, float, float, float, float, str, float, np.ndarray | None],
) -> tuple[float, float, float, float]:
    font, left, top, w, sz, align, sx, transform = block
    xs_lo, ys_lo, xs_hi, ys_hi = [], [], [], []
    for ch in _GEAR_CHARS:
        cx, cy, _, _, _ = _vfont_glyph_xy(
            font, ch, left=left, top=top, width=w, size=sz, align=align, scale_x=sx, transform=transform
        )
        xs_lo.append(float(cx.min()))
        ys_lo.append(float(cy.min()))
        xs_hi.append(float(cx.max()))
        ys_hi.append(float(cy.max()))
    return min(xs_lo), min(ys_lo), max(xs_hi), max(ys_hi)


def _speed_geometry(block: _SpeedBlock, metrics: _SpeedFontMetrics):
    """Map the shared digit hull to screen stripes s = x + slope*y, before AA padding."""
    font, left, top, w, sz, sx, transform = block
    step = sz * metrics.advance
    centre = w / 2.0
    x = left + centre + sx * (round(w - step) - centre)
    x, baseline = _transform_xy(x, top + sz * font.ascent, transform)
    x, baseline = float(x), float(baseline)
    # With x' = x + shear*y + tx, y' = sy*y + ty, cancelling the glyph's
    # intrinsic slant requires shear + slope*sy = sx*slant_em.
    sy = 1.0 if transform is None else float(transform[1, 1])
    shear = 0.0 if transform is None else float(transform[0, 1])
    if not (math.isfinite(x) and math.isfinite(baseline) and math.isfinite(sy) and sy != 0.0 and math.isfinite(shear)):
        raise ValueError("Non-finite or singular speed transform")
    slope = (sx * metrics.slant_em - shear) / sy
    if not math.isfinite(slope):
        raise ValueError("Non-finite speed slant slope")
    origin = x + slope * baseline
    lo = origin + sx * sz * (metrics.u_min - metrics.gap_em / 2.0)
    hi = origin + sx * sz * (metrics.u_max + metrics.gap_em / 2.0)
    edges = (lo - 2.0 * sx * step, lo - sx * step, lo, hi)
    y_top, y_bot = baseline - sy * sz * metrics.y_max, baseline - sy * sz * metrics.y_min
    if not all(math.isfinite(v) for v in (y_top, y_bot, slope, *edges)):
        raise ValueError("Non-finite speed geometry")
    return y_top, y_bot, slope, edges


def _speed_block_box(block: _SpeedBlock) -> tuple[float, float, float, float] | None:
    metrics = _speed_font_metrics(block[0])
    if metrics is None:
        return None
    try:
        y_top, y_bot, slope, edges = _speed_geometry(block, metrics)
    except ValueError:
        return None
    xs = [s - slope * y for s in (edges[0], edges[3]) for y in (y_top, y_bot)]
    if not all(math.isfinite(v) for v in (*xs, y_top, y_bot)):
        return None
    return min(xs), y_top, max(xs), y_bot


def _needle_swept_annulus(hit: tuple) -> tuple[float, float, float, float] | None:
    """Return `(piv_x, piv_y, r_min, r_max)` for the covered texels of a rotating needle sprite."""
    rx, ry, rw, rh, rto_x, rto_y, sx, sy, tx, ty, sprite = hit
    ys, xs = np.nonzero(digital_dash.needle_mask(sprite))
    if not len(xs):
        return None
    sh, sw = sprite.shape[:2]
    piv_x = rx + rto_x * rw + tx
    piv_y = ry + rto_y * rh + ty
    px_s, py_s = sw * rto_x, sh * rto_y
    scale_x, scale_y = rw * abs(sx) / sw, rh * abs(sy) / sh
    dx_far = np.maximum(np.abs(xs - px_s), np.abs(xs + 1 - px_s)) * scale_x
    dy_far = np.maximum(np.abs(ys - py_s), np.abs(ys + 1 - py_s)) * scale_y
    r_max = float(np.hypot(dx_far, dy_far).max())
    dx_near = np.maximum(0.0, np.maximum(xs - px_s, px_s - (xs + 1))) * scale_x
    dy_near = np.maximum(0.0, np.maximum(ys - py_s, py_s - (ys + 1))) * scale_y
    r_min = float(np.hypot(dx_near, dy_near).min())
    return piv_x, piv_y, r_min, r_max


def _pad_box_bc3(box: tuple[float, float, float, float], scale: float) -> tuple[float, float, float, float]:
    """Expand a live Canvas box by one 4x4 BC3 block (4 atlas texels) on every side.

    Phase-invariant: guarantees zero shared 4x4 BC3 blocks at every atlas strip/cell placement.
    """
    pad = 4.0 / scale
    x0, y0, x1, y1 = box
    return x0 - pad, y0 - pad, x1 + pad, y1 + pad


def _text_clear_of_needle(
    node: ET.Element, px: float, py: float, st: _GearEvalState, hit: tuple, parent_m: np.ndarray | None = None
) -> bool:
    ann = _needle_swept_annulus(hit)
    if ann is None:
        return False
    piv_x, piv_y, r_min, r_max = ann
    pad = 4.0 / st.scale
    outer_box = (piv_x - r_max - pad, piv_y - r_max - pad, piv_x + r_max + pad, piv_y + r_max + pad)
    if _text_node_outside_box(node, px, py, st, outer_box, use_font_y_bounds=True, parent_m=parent_m):
        return True
    if r_min - pad <= 0.0:
        return False
    tb = _text_node_bounds(node, 0.0 if parent_m is not None else px, 0.0 if parent_m is not None else py, st)
    if tb is None:
        return False
    x0, y0, x1, y1 = _transform_box_aabb(parent_m, *tb) if parent_m is not None else tb
    return max(math.hypot(cx - piv_x, cy - piv_y) for cx in (x0, x1) for cy in (y0, y1)) <= r_min - pad


def _skipped_texts_clear_live(st: _GearEvalState) -> bool:
    """Confirm every skipped non-DSF text binding is BC3-block-disjoint from live channels."""
    if not st.skipped_texts:
        return True
    for block in st.gear_blocks or ():
        gbox = _pad_box_bc3(_gear_block_box(block), st.scale)
        if not all(
            _text_node_outside_box(tn, tpx, tpy, st, gbox, use_font_y_bounds=True, parent_m=tm)
            for tn, tpx, tpy, tm in st.skipped_texts
        ):
            return False
    if st.speed_slot == -1:
        for block in st.speed_blocks or ():
            sbox = _speed_block_box(block)
            if sbox is None:
                return False
            sbox = _pad_box_bc3(sbox, st.scale)
            if not all(
                _text_node_outside_box(tn, tpx, tpy, st, sbox, use_font_y_bounds=True, parent_m=tm)
                for tn, tpx, tpy, tm in st.skipped_texts
            ):
                return False
    for hit in st.needle_hits or ():
        if not all(_text_clear_of_needle(tn, tpx, tpy, st, hit, tm) for tn, tpx, tpy, tm in st.skipped_texts):
            return False
    return True


def _paint_root_bg(
    node: ET.Element,
    col: tuple[int, int, int],
    next_px: float,
    next_py: float,
    next_m: np.ndarray | None,
    st: _GearEvalState,
) -> bool:
    ox, oy, x_end, y_end = st.crop_s
    if next_m is None and next_px == 0.0 and next_py == 0.0:
        st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
        return True
    cw, ch = float(node.get("Width", _PAGE[0])), float(node.get("Height", _PAGE[1]))
    if not (math.isfinite(cw) and math.isfinite(ch)) or cw < 0 or ch < 0:
        return False
    root_m = next_m if next_m is not None else _trans_2d(next_px, next_py)
    if _rect_covers_box_interior(root_m, cw, ch, 0.0, has_stroke=False, box_n=st.box_n):
        st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
        return True
    # FH4 clears DigitalGaugeTexture to (0, 0, 0, 0) before painting the root Canvas.
    st.rgb = np.zeros((y_end - oy, x_end - ox, 3), np.uint8)
    if cw == 0.0 or ch == 0.0:
        return True
    nx0, ny0, nx1, ny1 = st.box_n
    bx0, by0, bx1, by1 = _transform_box_aabb(root_m, 0.0, 0.0, cw, ch)
    if bx1 <= nx0 or bx0 >= nx1 or by1 <= ny0 or by0 >= ny1:
        return True
    if next_m is None:
        bounds = (next_px, next_py, next_px + cw, next_py + ch)
        clipped = (max(bounds[0], nx0), max(bounds[1], ny0), min(bounds[2], nx1), min(bounds[3], ny1))
        return _fill_rect_pixels(st, col, bounds, clipped, 1.0)
    _composite_dx11_stroked_rect(st.rgb, col, None, 0.0, next_m, cw, ch, st.crop_s, st.scale, 1.0)
    return True


def _eval_canvas_bg(
    node: ET.Element,
    root: ET.Element,
    next_px: float,
    next_py: float,
    next_m: np.ndarray | None,
    st: _GearEvalState,
) -> bool:
    bg = node.get("Background", "Transparent")
    if bg in {"Transparent", "#00000000"}:
        if node is root and st.rgb is None:
            # FH4 clears DigitalGaugeTexture to (0, 0, 0, 0) before painting XAML, and the
            # digitalgauge / digitalgauge_clearcoat PS samples .xyz only.
            ox, oy, x_end, y_end = st.crop_s
            st.rgb = np.zeros((y_end - oy, x_end - ox, 3), np.uint8)
        return True
    col = _xaml_colour(bg)
    if col is None:
        return False
    ox, oy, x_end, y_end = st.crop_s
    if node is root:
        return _paint_root_bg(node, col, next_px, next_py, next_m, st)
    cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not (math.isfinite(cw) and math.isfinite(ch)) or cw < 0 or ch < 0:
        return False
    nx0, ny0, nx1, ny1 = st.box_n
    if next_m is None:
        if next_px < nx1 and next_px + cw > nx0 and next_py < ny1 and next_py + ch > ny0:
            if next_px <= nx0 and next_px + cw >= nx1 and next_py <= ny0 and next_py + ch >= ny1:
                st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
                _mark_post_needle_mask(st, np.ones((y_end - oy, x_end - ox), dtype=bool))
                return True
            return False
        return True
    bx0, by0, bx1, by1 = _transform_box_aabb(next_m, 0.0, 0.0, cw, ch)
    if bx1 <= nx0 or bx0 >= nx1 or by1 <= ny0 or by0 >= ny1:
        return True
    if _rect_covers_box_interior(next_m, cw, ch, 0.0, has_stroke=False, box_n=st.box_n):
        st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
        _mark_post_needle_mask(st, np.ones((y_end - oy, x_end - ox), dtype=bool))
        return True
    return False


def _eval_canvas(
    node: ET.Element,
    root: ET.Element,
    px: float,
    py: float,
    name: str,
    st: _GearEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    vis, op = _fuel_vis_op(node, st)
    if not (math.isfinite(op) and 0 <= op <= 1):
        return False
    if st.is_analog_target(name):
        assert st.analog_gear is not None and st.analog_t is not None
        if set(st.analog_gear.tracks[name]) - {"vis"} or op != 1.0:
            return False
        vis = st.analog_gear.eval_visibility(name, st.analog_t, vis)
        if vis != "Visible":
            if not _subtree_outside_crop(node, px, py, st, parent_m):
                st.record_analog_hit()
            return True
        st.record_analog_hit()
    else:
        if name in st.startup_hidden or (op == 0.0 and name not in st.controlled_targets):
            return True
        # In WPF, a Canvas with static Visibility="Hidden"/"Collapsed" and no storyboard targeting it
        # hides its entire subtree regardless of any descendant's Visibility.
        if _is_static_hidden(node, st):
            return True
        if name in st.startup_visible and op == 1.0:
            vis = "Visible"
        elif name in st.all_targets or vis != "Visible" or op != 1.0:
            return _subtree_outside_crop(node, px, py, st, parent_m)
    if node.get("ClipToBounds", "False") == "True" or node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    local_m = _canvas_transform_matrix(node, name, st)
    if local_m is None:
        return False
    next_px, next_py, next_m = _compose_canvas_frame(px, py, parent_m, local_m)
    if not _eval_canvas_bg(node, root, next_px, next_py, next_m, st):
        return False
    if not all(
        _eval_node(child, root, next_px, next_py, st, next_m)
        for child in _sort_children_zindex(node)
        if child.tag != f"{_UI}Canvas.RenderTransform"
    ):
        return False
    return (_skipped_texts_clear_live(st) if not st.defer_skip_check else True) if node is root else True


def _resolve_rgba8(node: ET.Element, st: _GearEvalState) -> np.ndarray | None:
    """Resolve an Image's `Source` into a validated uint8 RGBA array, or None on missing/invalid source."""
    src = node.get("Source", "")
    if not src:
        return None
    try:
        img = st.resolve(src)
    except (KeyError, ValueError):
        return None
    return img if (img.dtype == np.uint8 and img.ndim == 3 and img.shape[2] == 4) else None


def _image_resolved_dims(node: ET.Element, sw: int, sh: int) -> tuple[float, float] | None:
    """Resolve WPF Image (width, height), supporting Auto omitted Width or Height from native aspect."""
    if sw <= 0 or sh <= 0 or node.get("Stretch", "Uniform") not in {"Uniform", "Fill"}:
        return None
    has_w, has_h = "Width" in node.attrib, "Height" in node.attrib
    if not has_w and not has_h:
        return (float(sw), float(sh))
    rw = float(node.get("Width", 0)) if has_w else 0.0
    rh = float(node.get("Height", 0)) if has_h else 0.0
    if not (math.isfinite(rw) and math.isfinite(rh)):
        return None
    if has_w and not has_h and rw > 0:
        rh = rw * (sh / sw)
    elif has_h and not has_w and rh > 0:
        rw = rh * (sw / sh)
    return (rw, rh) if (rw > 0 and rh > 0) else None


def _compose_canvas_frame(
    px: float, py: float, parent_m: np.ndarray | None, local_m: np.ndarray
) -> tuple[float, float, np.ndarray | None]:
    if parent_m is None and _is_pure_translation(local_m):
        return px + float(local_m[0, 2]), py + float(local_m[1, 2]), None
    cur = parent_m if parent_m is not None else _trans_2d(px, py)
    tot = cur @ local_m
    if _is_pure_translation(tot):
        return float(tot[0, 2]), float(tot[1, 2]), None
    return 0.0, 0.0, tot


def _canvas_transform_matrix(node: ET.Element, name: str, st: _GearEvalState) -> np.ndarray | None:
    """Validate Canvas property children and return its local-to-parent 3x3 affine matrix."""
    rt_tag = f"{_UI}Canvas.RenderTransform"
    rt_node: ET.Element | None = None
    for c in node:
        ctag = c.tag.split("}")[-1]
        if "." not in ctag or c.tag.endswith("VisualStateGroups"):
            continue
        if (
            c.tag == rt_tag
            and rt_node is None
            and name not in st.geom_targets
            and not _subtree_has_target(c, st.all_targets)
        ):
            rt_node = c
            continue
        return None
    cx, cy = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    if not (math.isfinite(cx) and math.isfinite(cy)):
        return None
    fuel_ov = _fuel_ov(node, st)
    has_fuel_tf = _has_transform_overrides(fuel_ov)
    if rt_node is None:
        if has_fuel_tf:
            return None
        rt_m = _IDENT_2D
    else:
        rt_m = _parse_affine_rt(rt_node, transform_overrides=fuel_ov)
    if rt_m is None:
        return None
    if _is_pure_translation(rt_m):
        return _trans_2d(cx + float(rt_m[0, 2]), cy + float(rt_m[1, 2]))
    if abs(float(rt_m[0, 0] * rt_m[1, 1] - rt_m[0, 1] * rt_m[1, 0])) <= 1e-12:
        return None
    rto = _parse_rto(node)
    if rto is None:
        return None
    if rto != (0.0, 0.0) and ("Width" not in node.attrib or "Height" not in node.attrib):
        return None
    cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not (math.isfinite(cw) and math.isfinite(ch)) or cw < 0 or ch < 0:
        return None
    return _elem_local_matrix(cx, cy, cw, ch, rto, rt_m)
