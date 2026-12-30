"""Live tachometer layers, shift lights, atlas packing and binding."""

from __future__ import annotations

import math
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import dash_tracks, digital_dash
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4_gauge_layers import _over
from dsfforza.convert.fh4_gauges import wipe
from dsfforza.convert.fh4_gauges.canvas import (
    _UNSUPPORTED_ELEM_ATTRS,
    _UNSUPPORTED_TEXT_ATTRS,
    _analog_tx_ty,
    _canvas_transform_matrix,
    _compose_canvas_frame,
    _eval_needle_image,
    _eval_text_binding,
    _fuel_ov,
    _fuel_vis_op,
    _GearEvalState,
    _image_resolved_dims,
    _is_empty_path,
    _is_fuel_zero_op,
    _is_static_hidden,
    _make_eval_state,
    _node_name,
    _parse_rect_paint,
    _rect_covers_box_interior,
    _rect_or_image_outside,
    _resolve_rgba8,
    _resolve_text_style,
    _sort_children_zindex,
    _static_path_outside,
    _subtree_has_target,
    _subtree_outside_crop,
    _text_fg_alpha,
    _text_layout,
    _text_node_outside_crop,
)
from dsfforza.convert.fh4_gauges.geometry import (
    _elem_transformed_bounds,
    _element_affine_matrix,
    _has_transform_overrides,
    _is_axis_aligned_pos,
    _locate_island,
    _trans_2d,
    _transform_box_aabb,
)
from dsfforza.convert.fh4_gauges.resources import (
    _HD_SIZE,
    _NAME,
    _NON_DSF_TEXT_BINDINGS,
    _PAGE,
    _SIZE,
    _TACH_MAX_LAYERS,
    _TACH_SLIDE_DUR,
    _UI,
    _UNRESOLVED_TEXT_BINDINGS,
    _blit_padded_rgb,
    _blit_padded_rgba,
    _composite_dx11_affine_image,
    _composite_dx11_image,
    _composite_dx11_rect,
    _composite_dx11_stroked_rect,
    _edram_premul_from_srgb_premul,
    _encode_tach_tile,
    _Font,
    _literal_supported,
    _mask,
    _sample_dx11_affine_image,
    _sample_dx11_image,
    _sample_dx11_rect,
    _sample_dx11_stroked_rect,
    _valid_image_stretch,
    _vfont_coverage,
    _xaml_colour,
    _xaml_colour_alpha,
)
from dsfforza.convert.fh4_gauges.storyboards import _chain_opacity_curve, _page_context, _sum_curves, _TachPlan
from dsfforza.formats import carbin


def _curve_constant_value(curve: tuple[tuple[float, float, float], ...]) -> float | None:
    v0 = curve[0][2]
    if all(abs(vl - v0) <= 1e-6 and abs(vr - v0) <= 1e-6 for _, vl, vr in curve):
        return v0
    return None


def _curve_to_slide(curve: tuple[tuple[float, float, float], ...]) -> dash_tracks.Slide | None:
    """Compile a piecewise-linear/step opacity curve onto a FORZA_Dashboard `Slide` (<= 6 keys)."""
    if _curve_constant_value(curve) is not None:
        return None
    # Expand into raw (tick, pct) pairs; FORZA_Dashboard holds first/last value outside [t0, t_last].
    raw: list[tuple[int, float]] = []
    for i, (t, vl, vr) in enumerate(curve):
        tick = round(t * _TACH_SLIDE_DUR)
        if i > 0 and abs(vl - vr) > 1e-6:
            raw.append((tick, vl * 100.0))
            raw.append((tick, vr * 100.0))
        else:
            raw.append((tick, vr * 100.0))
    # Trim leading/trailing constant holds (FORZA_Dashboard clamps s=0 before first key, returns last after).
    while len(raw) >= 3 and abs(raw[0][1] - raw[1][1]) <= 1e-4 and abs(raw[1][1] - raw[2][1]) <= 1e-4:
        raw.pop(0)
    if len(raw) >= 2 and abs(raw[0][1] - raw[1][1]) <= 1e-4:
        raw.pop(0)
    while len(raw) >= 3 and abs(raw[-1][1] - raw[-2][1]) <= 1e-4 and abs(raw[-2][1] - raw[-3][1]) <= 1e-4:
        raw.pop()
    if len(raw) >= 2 and abs(raw[-1][1] - raw[-2][1]) <= 1e-4:
        raw.pop()
    if not (2 <= len(raw) <= dash_tracks.KEYS):
        return None
    if any(raw[i + 1][0] < raw[i][0] for i in range(len(raw) - 1)):
        return None
    keys: list[tuple[int, float, int, float, int, float]] = []
    for i, (ti, vi) in enumerate(raw):
        if i + 1 < len(raw):
            _, vj = raw[i + 1]
            # Exact linear interpolation in cubic Bezier form: h1 = v0 + (v1-v0)/3, h2 = v0 + 2*(v1-v0)/3.
            h1 = vi + (vj - vi) / 3.0
            h2 = vi + 2.0 * (vj - vi) / 3.0
            keys.append((ti, vi, 0, h1, 0, h2))
        else:
            keys.append((ti, vi, 0, 0.0, 0, 0.0))
    return dash_tracks.Slide(_TACH_SLIDE_DUR, tuple(keys))


@dataclass
class _TachOp:
    kind: str  # "static" | "live" | "wipe"
    # For static: ("fill", col) | ("rect", col, bounds, op) | ("img", img, bounds, op) | ("text", ...)
    # For live: (py0, py1, px0, px1, rgba_sub, curve)
    # For wipe: (geometry, canvas_offset, col, opacity)
    payload: tuple


@dataclass
class _TachEvalState:
    base_st: _GearEvalState
    plan: _TachPlan
    ops: list[_TachOp]
    has_base: bool = False
    composite: bool = False
    needle_op_idx: dict[str, int] | None = None

    def __post_init__(self):
        if self.needle_op_idx is None:
            self.needle_op_idx = {}


def _tach_static_skip(node: ET.Element, name: str, op: float, st: _GearEvalState) -> bool:
    """True when an un-animated element is a harmless startup opacity=0/hidden mask or static hidden node."""
    if name in st.startup_hidden or _is_fuel_zero_op(node, st):
        return True
    if op == 0.0 and name not in st.controlled_targets:
        return True
    return _is_static_hidden(node, st)


def _curve_is_binary(curve: tuple[tuple[float, float, float], ...]) -> bool:
    """True when the effective opacity curve is strictly constant 0 or 1 on every open interval."""
    if not all(
        (abs(vl) <= 1e-6 or abs(vl - 1.0) <= 1e-6) and (abs(vr) <= 1e-6 or abs(vr - 1.0) <= 1e-6) for _, vl, vr in curve
    ):
        return False
    return all(
        abs(curve[i][2] - curve[i + 1][1]) <= 1e-6
        for i in range(len(curve) - 1)
        if curve[i + 1][0] > curve[i][0] + 1e-9
    )


def _eval_tach_rect_live(
    fill_col: tuple[int, int, int] | None,
    fill_a: float,
    stroke_col: tuple[int, int, int] | None,
    stroke_a: float,
    sw: float,
    tot_m: np.ndarray,
    rw: float,
    rh: float,
    clipped: tuple[float, float, float, float],
    chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
) -> bool:
    curve = _chain_opacity_curve(tst.plan, chain)
    if curve is None:
        return False
    has_active_stroke = stroke_col is not None and sw > 0.0 and stroke_a > 0.0
    axis_pos = _is_axis_aligned_pos(tot_m)
    bounds = _transform_box_aabb(tot_m, 0.0, 0.0, rw, rh)
    const_v = _curve_constant_value(curve)
    if const_v is not None:
        if const_v > 0.0:
            if not has_active_stroke and axis_pos and fill_col is not None:
                tst.ops.append(_TachOp("static", ("rect", fill_col, bounds, clipped, const_v * fill_a)))
            else:
                tst.ops.append(
                    _TachOp(
                        "static",
                        (
                            "stroked_rect",
                            fill_col,
                            stroke_col if has_active_stroke else None,
                            sw,
                            tot_m,
                            rw,
                            rh,
                            const_v * fill_a,
                            const_v * stroke_a,
                        ),
                    )
                )
        return True
    if has_active_stroke and fill_col is not None and not _curve_is_binary(curve):
        return False
    if not has_active_stroke and axis_pos and fill_col is not None:
        rgba = _sample_dx11_rect(fill_col, bounds, tst.base_st.crop_s, tst.base_st.scale) * fill_a
    else:
        rgba = _sample_dx11_stroked_rect(
            fill_col,
            stroke_col if has_active_stroke else None,
            sw,
            tot_m,
            rw,
            rh,
            tst.base_st.crop_s,
            tst.base_st.scale,
            fill_a,
            stroke_op=stroke_a,
        )
    yy, xx = np.nonzero(rgba[..., 3] > 0.0)
    if not len(xx):
        return True
    py0, py1, px0, px1 = int(yy.min()), int(yy.max()) + 1, int(xx.min()), int(xx.max()) + 1
    tst.ops.append(_TachOp("live", (py0, py1, px0, px1, rgba[py0:py1, px0:px1].copy(), curve)))
    return True


def _eval_tach_analog_leaf_vis(
    node: ET.Element,
    tag: str,
    px: float,
    py: float,
    name: str,
    vis: str,
    op: float,
    st: _GearEvalState,
    parent_m: np.ndarray | None = None,
) -> tuple[bool, bool, str, float]:
    """Evaluate AnalogGear visibility/opacity on a composite leaf. Returns `(ok, skipped, vis, op)`."""
    assert st.analog_gear is not None and st.analog_t is not None
    vis = st.analog_gear.eval_visibility(name, st.analog_t, vis)
    op = st.analog_gear.eval_double(name, "op", st.analog_t, op)
    if not (math.isfinite(op) and 0.0 <= op <= 1.0):
        return False, False, vis, op
    if vis != "Visible" or op == 0.0:
        if not _rect_or_image_outside(node, tag, px, py, name, st, parent_m):
            st.record_analog_hit()
        return True, True, vis, op
    return True, False, vis, op


def _eval_tach_rect_geom(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    st: _GearEvalState,
    *,
    is_ag: bool,
    parent_m: np.ndarray | None = None,
) -> (
    tuple[np.ndarray, float, float, tuple[int, int, int] | None, float, tuple[int, int, int] | None, float, float]
    | None
):
    rx = float(node.get("Canvas.Left", 0)) if parent_m is not None else px + float(node.get("Canvas.Left", 0))
    ry = float(node.get("Canvas.Top", 0)) if parent_m is not None else py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    rad_x, rad_y = float(node.get("RadiusX", 0)), float(node.get("RadiusY", 0))
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh, rad_x, rad_y)) or rw < 0 or rh < 0:
        return None
    if rad_x != 0.0 or rad_y != 0.0:
        return None
    paint = _parse_rect_paint(node)
    if paint is None:
        return None
    fill_col, fill_a, stroke_col, stroke_a, sw = paint
    ov_tx, ov_ty = _analog_tx_ty(name, st, node, "Rectangle") if is_ag else (None, None)
    fuel_ov = None if is_ag else _fuel_ov(node, st)
    local_m = _element_affine_matrix(
        node, "Rectangle", rx, ry, rw, rh, override_tx=ov_tx, override_ty=ov_ty, transform_overrides=fuel_ov
    )
    if local_m is None:
        return None
    tot_m = (parent_m @ local_m) if parent_m is not None else local_m
    return tot_m, rw, rh, fill_col, fill_a, stroke_col, stroke_a, sw


def _eval_wipe(node, px, py, name, vis, op, anc_chain, tst, parent_m=None):
    st = tst.base_st
    if _rect_or_image_outside(node, "Rectangle", px, py, name, st, parent_m):
        return True
    col_a = _xaml_colour_alpha(node.get("Fill"))
    if (
        parent_m is not None
        or anc_chain
        or not tst.has_base
        or vis != "Visible"
        or col_a is None
        or col_a[1] <= 0.0
        or node.attrib.keys() & (_UNSUPPORTED_ELEM_ATTRS | {"Stroke", "ClipToBounds"})
        or any(child.tag != _UI + "Rectangle.RenderTransform" for child in node)
        or any(float(node.get(k, 0)) != 0 for k in ("RadiusX", "RadiusY"))
    ):
        return False
    tst.ops.append(_TachOp("wipe", (tst.plan.wipes[name], (px, py), col_a[0], op * col_a[1])))
    return True


def _emit_tach_rect_op(
    geom: tuple[
        np.ndarray, float, float, tuple[int, int, int] | None, float, tuple[int, int, int] | None, float, float
    ],
    vis: str,
    op: float,
    chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
    *,
    is_live: bool,
) -> bool:
    tot_m, rw, rh, fill_col, fill_a, stroke_col, stroke_a, sw = geom
    has_active_stroke = stroke_col is not None and sw > 0.0 and stroke_a > 0.0
    nx0, ny0, nx1, ny1 = tst.base_st.box_n
    bounds = _transform_box_aabb(tot_m, 0.0, 0.0, rw, rh)
    clipped = (max(nx0, bounds[0]), max(ny0, bounds[1]), min(nx1, bounds[2]), min(ny1, bounds[3]))
    if clipped[2] <= clipped[0] or clipped[3] <= clipped[1]:
        return True
    if fill_col is None and not has_active_stroke:
        return tst.has_base
    if not is_live:
        if vis != "Visible":
            return False
        if (
            op * fill_a == 1.0
            and fill_col is not None
            and _rect_covers_box_interior(
                tot_m, rw, rh, sw, has_stroke=has_active_stroke and stroke_col != fill_col, box_n=tst.base_st.box_n
            )
        ):
            tst.ops.append(_TachOp("static", ("fill", fill_col)))
            tst.has_base = True
            return True
    if not tst.has_base:
        return False
    if is_live:
        return _eval_tach_rect_live(fill_col, fill_a, stroke_col, stroke_a, sw, tot_m, rw, rh, clipped, chain, tst)
    if not has_active_stroke and _is_axis_aligned_pos(tot_m):
        assert fill_col is not None
        tst.ops.append(_TachOp("static", ("rect", fill_col, bounds, clipped, op * fill_a)))
    else:
        tst.ops.append(
            _TachOp(
                "static",
                (
                    "stroked_rect",
                    fill_col,
                    stroke_col if has_active_stroke else None,
                    sw,
                    tot_m,
                    rw,
                    rh,
                    op * fill_a,
                    op * stroke_a,
                ),
            )
        )
    return True


def _eval_tach_rect(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    vis: str,
    op: float,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    st = tst.base_st
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    chain = (*anc_chain, (name, vis, op))
    self_managed = name in tst.plan.tracks or name in tst.plan.flash_t0
    is_live = self_managed or any(nm in tst.plan.tracks or nm in tst.plan.flash_t0 for nm, _, _ in anc_chain)
    is_ag = tst.composite and not is_live and st.is_analog_target(name)
    if is_ag:
        ok, skipped, vis, op = _eval_tach_analog_leaf_vis(node, "Rectangle", px, py, name, vis, op, st, parent_m)
        if not ok or skipped:
            return ok
    elif not self_managed and _tach_static_skip(node, name, op, st):
        return True
    if _rect_or_image_outside(node, "Rectangle", px, py, name, st, parent_m):
        return True
    if name in tst.plan.unsupported or (name in st.all_targets and not self_managed and not is_ag):
        return False
    geom = _eval_tach_rect_geom(node, px, py, name, st, is_ag=is_ag, parent_m=parent_m)
    if geom is None:
        return False
    if is_ag:
        st.record_analog_hit()
    return _emit_tach_rect_op(geom, vis, op, chain, tst, is_live=is_live)


def _eval_tach_image_live(
    img: np.ndarray,
    tot_m: np.ndarray | None,
    rw: float,
    rh: float,
    bounds: tuple[float, float, float, float],
    chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
) -> bool:
    curve = _chain_opacity_curve(tst.plan, chain)
    if curve is None:
        return False
    const_v = _curve_constant_value(curve)
    if const_v is not None:
        if const_v > 0.0:
            if tot_m is None:
                tst.ops.append(_TachOp("static", ("img", img, bounds, const_v)))
            else:
                tst.ops.append(_TachOp("static", ("affine_img", img, tot_m, rw, rh, const_v)))
        return True
    if tot_m is None:
        bx0, by0, bx1, by1 = bounds
        rgba = _sample_dx11_image(img, bx0, by0, bx1 - bx0, by1 - by0, tst.base_st.crop_s, tst.base_st.scale)
    else:
        rgba = _sample_dx11_affine_image(img, tot_m, rw, rh, tst.base_st.crop_s, tst.base_st.scale)
    if rgba is None:
        return False
    yy, xx = np.nonzero(rgba[..., 3] > 0.0)
    if not len(xx):
        return True
    py0, py1, px0, px1 = int(yy.min()), int(yy.max()) + 1, int(xx.min()), int(xx.max()) + 1
    tst.ops.append(_TachOp("live", (py0, py1, px0, px1, rgba[py0:py1, px0:px1].copy(), curve)))
    return True


def _resolve_tach_image(
    node: ET.Element,
    rx: float,
    ry: float,
    st: _GearEvalState,
    *,
    override_tx: float | None = None,
    override_ty: float | None = None,
    transform_overrides: Mapping[str, str | float] | None = None,
    parent_m: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray | None, float, float, tuple[float, float, float, float]] | str | None:
    """Resolve Image affine matrix + bounds, cull off-crop before loading explicit-sized Sources, validate Stretch."""
    img: np.ndarray | None = None
    if "Width" in node.attrib and "Height" in node.attrib:
        rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
        if not (math.isfinite(rw) and math.isfinite(rh)) or rw <= 0 or rh <= 0:
            return None
    else:
        img = _resolve_rgba8(node, st)
        if img is None:
            return None
        dims = _image_resolved_dims(node, img.shape[1], img.shape[0])
        if dims is None:
            return None
        rw, rh = dims
    tot_m: np.ndarray | None = None
    axis_bounds = (
        _elem_transformed_bounds(node, "Image", rx, ry, rw, rh, override_tx=override_tx, override_ty=override_ty)
        if (parent_m is None and not _has_transform_overrides(transform_overrides))
        else None
    )
    if axis_bounds is not None:
        bx0, by0, bx1, by1 = axis_bounds
    else:
        local_m = _element_affine_matrix(
            node,
            "Image",
            rx,
            ry,
            rw,
            rh,
            override_tx=override_tx,
            override_ty=override_ty,
            transform_overrides=transform_overrides,
        )
        if local_m is None:
            return None
        cand_m = (parent_m @ local_m) if parent_m is not None else local_m
        bx0, by0, bx1, by1 = _transform_box_aabb(cand_m, 0.0, 0.0, rw, rh)
        tot_m = None if _is_axis_aligned_pos(cand_m) else cand_m
    nx0, ny0, nx1, ny1 = st.box_n
    if bx1 <= bx0 or by1 <= by0:
        return None
    if bx1 <= nx0 or bx0 >= nx1 or by1 <= ny0 or by0 >= ny1:
        return "outside"
    if img is None:
        img = _resolve_rgba8(node, st)
        if img is None:
            return None
    sh, sw = img.shape[:2]
    if not _valid_image_stretch(node, rw, rh, sw, sh):
        return None
    return img, tot_m, rw, rh, (bx0, by0, bx1, by1)


def _eval_tach_image_composite_needle(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    vis: str,
    op: float,
    tst: _TachEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    st = tst.base_st
    if vis != "Visible" or not tst.has_base:
        return False
    if _rect_or_image_outside(node, "Image", px, py, name, st, parent_m):
        return True
    if parent_m is not None:
        return False
    # _eval_needle_image expects st.rgb non-None; provide a lightweight placeholder during op collection.
    prev_rgb = st.rgb
    if st.rgb is None:
        ox, oy, xe, ye = st.crop_s
        st.rgb = np.zeros((ye - oy, xe - ox, 3), np.uint8)
    ok = _eval_needle_image(node, name, px, py, op, st)
    st.rgb = prev_rgb
    if ok and tst.needle_op_idx is not None:
        tst.needle_op_idx[name] = len(tst.ops)
    return ok


def _emit_tach_image_op(
    resolved: tuple[np.ndarray, np.ndarray | None, float, float, tuple[float, float, float, float]],
    vis: str,
    op: float,
    chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
    *,
    is_live: bool,
) -> bool:
    img, tot_m, rw, rh, bounds = resolved
    if is_live:
        return _eval_tach_image_live(img, tot_m, rw, rh, bounds, chain, tst)
    if vis != "Visible":
        return False
    if tot_m is None:
        tst.ops.append(_TachOp("static", ("img", img, bounds, op)))
    else:
        tst.ops.append(_TachOp("static", ("affine_img", img, tot_m, rw, rh, op)))
    return True


def _eval_tach_image(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    vis: str,
    op: float,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    st = tst.base_st
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    chain = (*anc_chain, (name, vis, op))
    self_managed = name in tst.plan.tracks or name in tst.plan.flash_t0
    is_live = self_managed or any(nm in tst.plan.tracks or nm in tst.plan.flash_t0 for nm, _, _ in anc_chain)
    if tst.composite and not is_live and name in st.needle_targets:
        return _eval_tach_image_composite_needle(node, px, py, name, vis, op, tst, parent_m)
    is_ag = tst.composite and not is_live and st.is_analog_target(name)
    if is_ag:
        ok, skipped, vis, op = _eval_tach_analog_leaf_vis(node, "Image", px, py, name, vis, op, st, parent_m)
        if not ok or skipped:
            return ok
    elif not self_managed and _tach_static_skip(node, name, op, st):
        return True
    if _rect_or_image_outside(node, "Image", px, py, name, st, parent_m):
        return True
    if name in tst.plan.unsupported or (name in st.all_targets and not self_managed and not is_ag):
        return False
    rx = float(node.get("Canvas.Left", 0)) if parent_m is not None else px + float(node.get("Canvas.Left", 0))
    ry = float(node.get("Canvas.Top", 0)) if parent_m is not None else py + float(node.get("Canvas.Top", 0))
    if not (math.isfinite(rx) and math.isfinite(ry)) or not tst.has_base:
        return False
    ov_tx, ov_ty = _analog_tx_ty(name, st, node, "Image") if is_ag else (None, None)
    fuel_ov = None if is_ag else _fuel_ov(node, st)
    resolved = _resolve_tach_image(
        node, rx, ry, st, override_tx=ov_tx, override_ty=ov_ty, transform_overrides=fuel_ov, parent_m=parent_m
    )
    if resolved == "outside":
        if is_ag:
            st.record_analog_hit()
        return True
    if resolved is None:
        return False
    if is_ag:
        st.record_analog_hit()
    return _emit_tach_image_op(resolved, vis, op, chain, tst, is_live=is_live)


def _eval_tach_text(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    vis: str,
    op: float,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    st = tst.base_st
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
    if any(nm in tst.plan.tracks or nm in tst.plan.flash_t0 for nm, _, _ in (*anc_chain, (name, vis, op))):
        return False
    if name in st.startup_hidden or _is_static_hidden(node, st):
        return True
    if vis != "Visible":
        return False
    if op == 0.0 and name not in st.controlled_targets:
        return True
    if tst.composite and text in _NON_DSF_TEXT_BINDINGS:
        if _subtree_has_target(node, st.all_targets):
            return False
        assert st.skipped_texts is not None
        st.skipped_texts.append((node, px, py, parent_m))
        return True
    layout = _text_layout(node, px, py, st, st_props, parent_m)
    if layout is None or not tst.has_base:
        return False
    font, left, top, w, sz, align, sx, transform, fg = layout
    eff_op = op * _text_fg_alpha(node, st_props)
    if tst.composite and text in {"{Binding Speed}", "{Binding Gear}"}:
        if text == "{Binding Gear}" and not st.skip_gear:
            return False
        ok, _, _ = _eval_text_binding(text, font, left, top, w, sz, align, sx, st, transform)
        return ok
    if not _literal_supported(font, text):
        return False
    tst.ops.append(_TachOp("static", ("text", font, text, left, top, w, sz, align, sx, fg, eff_op, transform)))
    return True


def _paint_tach_root_bg(
    node: ET.Element,
    col: tuple[int, int, int],
    next_px: float,
    next_py: float,
    next_m: np.ndarray | None,
    tst: _TachEvalState,
) -> bool:
    if next_m is None and next_px == 0.0 and next_py == 0.0:
        tst.ops.append(_TachOp("static", ("fill", col)))
        tst.has_base = True
        return True
    cw, ch = float(node.get("Width", _PAGE[0])), float(node.get("Height", _PAGE[1]))
    if not (math.isfinite(cw) and math.isfinite(ch)) or cw < 0 or ch < 0:
        return False
    root_m = next_m if next_m is not None else _trans_2d(next_px, next_py)
    if _rect_covers_box_interior(root_m, cw, ch, 0.0, has_stroke=False, box_n=tst.base_st.box_n):
        tst.ops.append(_TachOp("static", ("fill", col)))
        tst.has_base = True
        return True
    # FH4 clears DigitalGaugeTexture to (0, 0, 0, 0) before painting the root Canvas.
    tst.ops.append(_TachOp("static", ("fill", (0, 0, 0))))
    tst.has_base = True
    if cw == 0.0 or ch == 0.0:
        return True
    nx0, ny0, nx1, ny1 = tst.base_st.box_n
    bx0, by0, bx1, by1 = _transform_box_aabb(root_m, 0.0, 0.0, cw, ch)
    if bx1 <= nx0 or bx0 >= nx1 or by1 <= ny0 or by0 >= ny1:
        return True
    if next_m is None:
        bounds = (next_px, next_py, next_px + cw, next_py + ch)
        clipped = (max(bounds[0], nx0), max(bounds[1], ny0), min(bounds[2], nx1), min(bounds[3], ny1))
        tst.ops.append(_TachOp("static", ("rect", col, bounds, clipped, 1.0)))
    else:
        tst.ops.append(_TachOp("static", ("stroked_rect", col, None, 0.0, next_m, cw, ch, 1.0, 0.0)))
    return True


def _eval_tach_canvas_bg(
    node: ET.Element,
    root: ET.Element,
    next_px: float,
    next_py: float,
    next_m: np.ndarray | None,
    *,
    is_tach_canvas: bool,
    tst: _TachEvalState,
) -> bool:
    bg = node.get("Background", "Transparent")
    if bg in {"Transparent", "#00000000"}:
        if tst.composite and node is root and not tst.has_base:
            tst.ops.append(_TachOp("static", ("fill", (0, 0, 0))))
            tst.has_base = True
        return True
    if is_tach_canvas:
        return False
    col = _xaml_colour(bg)
    if col is None:
        return False
    if node is root:
        return _paint_tach_root_bg(node, col, next_px, next_py, next_m, tst)
    cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
    nx0, ny0, nx1, ny1 = tst.base_st.box_n
    if not (math.isfinite(cw) and math.isfinite(ch)) or cw < 0 or ch < 0:
        return False
    if next_m is None:
        if next_px < nx1 and next_px + cw > nx0 and next_py < ny1 and next_py + ch > ny0:
            if next_px <= nx0 and next_px + cw >= nx1 and next_py <= ny0 and next_py + ch >= ny1:
                tst.ops.append(_TachOp("static", ("fill", col)))
                tst.has_base = True
                return True
            return False
        return True
    bx0, by0, bx1, by1 = _transform_box_aabb(next_m, 0.0, 0.0, cw, ch)
    if bx1 <= nx0 or bx0 >= nx1 or by1 <= ny0 or by0 >= ny1:
        return True
    if _rect_covers_box_interior(next_m, cw, ch, 0.0, has_stroke=False, box_n=tst.base_st.box_n):
        tst.ops.append(_TachOp("static", ("fill", col)))
        tst.has_base = True
        return True
    return False


def _eval_tach_canvas(
    node: ET.Element,
    root: ET.Element,
    px: float,
    py: float,
    name: str,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    st = tst.base_st
    vis, op = _fuel_vis_op(node, st)
    if not (math.isfinite(op) and 0.0 <= op <= 1.0):
        return False
    is_tach_canvas = name in tst.plan.tracks
    if name in tst.plan.unsupported:
        return _subtree_outside_crop(node, px, py, st, parent_m)
    if not is_tach_canvas:
        if tst.composite and st.is_analog_target(name):
            assert st.analog_gear is not None and st.analog_t is not None
            if set(st.analog_gear.tracks[name]) - {"vis"} or op != 1.0:
                return False
            vis = st.analog_gear.eval_visibility(name, st.analog_t, vis)
            if vis != "Visible":
                if not _subtree_outside_crop(node, px, py, st, parent_m):
                    st.record_analog_hit()
                return True
            st.record_analog_hit()
        elif (
            name in st.startup_hidden
            or (op == 0.0 and name not in st.controlled_targets)
            or _is_static_hidden(node, st)
        ):
            return True
        elif name in st.startup_visible and op == 1.0:
            vis = "Visible"
        elif name in st.all_targets or vis != "Visible" or op != 1.0:
            return _subtree_outside_crop(node, px, py, st, parent_m)
    if node.get("ClipToBounds", "False") == "True" or node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    local_m = _canvas_transform_matrix(node, name, st)
    if local_m is None:
        return False
    next_px, next_py, next_m = _compose_canvas_frame(px, py, parent_m, local_m)
    if not _eval_tach_canvas_bg(node, root, next_px, next_py, next_m, is_tach_canvas=is_tach_canvas, tst=tst):
        return False
    next_chain = (*anc_chain, (name, vis, op)) if is_tach_canvas else anc_chain
    return all(
        _eval_tach_node(child, root, next_px, next_py, next_chain, tst, next_m)
        for child in _sort_children_zindex(node)
        if child.tag != f"{_UI}Canvas.RenderTransform"
    )


def _eval_tach_path(node, name, px, py, anc_chain, tst, parent_m=None):
    st = tst.base_st
    if (
        _is_empty_path(node, name, st)
        or _is_static_hidden(node, st)
        or _is_fuel_zero_op(node, st)
        or _static_path_outside(node, px, py, st, parent_m)
    ):
        return True
    if (
        parent_m is not None
        or not tst.plan.wipes
        or tst.composite
        or anc_chain
        or _subtree_has_target(node, st.all_targets)
        or node.get("Stretch") != "Fill"
        or node.attrib.keys() & (_UNSUPPORTED_ELEM_ATTRS | {"Stroke"})
    ):
        return False
    x, y = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    w, h = float(node.get("Width", 0)), float(node.get("Height", 0))
    bounds = _elem_transformed_bounds(node, "Path", x, y, w, h)
    if bounds is None or min(w, h) <= 0 or not all(map(math.isfinite, bounds)):
        return False
    a, b, c, d = st.box_n
    if bounds[2] < a or bounds[3] < b or bounds[0] > c or bounds[1] > d:
        return True
    col_a = _xaml_colour_alpha(node.get("Fill"))
    vis, op = _fuel_vis_op(node, st)
    rects = wipe.path_rects(node.get("Data", ""), bounds)
    if not rects or col_a is None or not 0 <= op <= 1 or vis != "Visible":
        return False
    col, fa = col_a
    if fa <= 0.0:
        return True
    for rect in rects:
        clipped = (max(a, rect[0]), max(b, rect[1]), min(c, rect[2]), min(d, rect[3]))
        if clipped[0] < clipped[2] and clipped[1] < clipped[3]:
            tst.ops.append(_TachOp("static", ("rect", col, rect, clipped, op * fa)))
    return True


def _eval_tach_node(
    node: ET.Element,
    root: ET.Element,
    px: float,
    py: float,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
    parent_m: np.ndarray | None = None,
) -> bool:
    tag = node.tag.split("}")[-1]
    name = _node_name(node, tag) if tst.composite else node.get(_NAME, tag)
    if tst.plan.wipes:
        name = _node_name(node)
    if tst.plan.wipes and node.attrib.keys() & {"OpacityMask", "Effect"}:
        return False
    if tag == "StoryboardController":
        return True
    if tag == "VisualStateManager.VisualStateGroups":
        return not any(
            e.tag not in {_UI + "VisualState", _UI + "VisualStateGroup"} or e.attrib.keys() - {_NAME}
            for e in node.iter()
            if e is not node
        )
    if tag == "Path":
        return _eval_tach_path(node, name, px, py, anc_chain, tst, parent_m)
    if tag == "Canvas":
        return _eval_tach_canvas(node, root, px, py, name, anc_chain, tst, parent_m)
    vis, op = _fuel_vis_op(node, tst.base_st)
    if not (math.isfinite(op) and 0.0 <= op <= 1.0):
        return False
    if tag == "Rectangle":
        if name in tst.plan.wipes:
            return _eval_wipe(node, px, py, name, vis, op, anc_chain, tst, parent_m)
        return _eval_tach_rect(node, px, py, name, vis, op, anc_chain, tst, parent_m)
    if tag == "Image":
        return _eval_tach_image(node, px, py, name, vis, op, anc_chain, tst, parent_m)
    if tag == "FastTextBlock":
        return _eval_tach_text(node, px, py, name, vis, op, anc_chain, tst, parent_m)
    return False


def _apply_static_op_srgb(
    rgb: np.ndarray, op_data: tuple, crop_s: tuple[int, int, int, int], box_n: tuple[int, int, int, int], scale: float
) -> bool:
    kind = op_data[0]
    ox, oy, x_end, y_end = crop_s
    if kind == "fill":
        rgb[:] = op_data[1]
        return True
    if kind == "rect":
        _, col, bounds, clipped, op = op_data
        if op == 1.0 and clipped == box_n:
            rgb[:] = col
            return True
        se = [v * scale for v in clipped]
        if any(abs(v - round(v)) > 1e-6 for v in se):
            _composite_dx11_rect(rgb, col, bounds, crop_s, scale, op)
            return True
        ix0, iy0, ix1, iy1 = (int(round(v)) for v in se)
        _over(rgb[iy0 - oy : iy1 - oy, ix0 - ox : ix1 - ox], np.array((*col, 255), np.uint8), op)
        return True
    if kind == "stroked_rect":
        _, fill_col, stroke_col, sw, tot_m, rw, rh, fill_op, stroke_op = op_data
        _composite_dx11_stroked_rect(
            rgb, fill_col, stroke_col, sw, tot_m, rw, rh, crop_s, scale, fill_op, stroke_op=stroke_op
        )
        return True
    if kind == "img":
        _, img, (bx0, by0, bx1, by1), op = op_data
        bw, bh = bx1 - bx0, by1 - by0
        sh, sw = img.shape[:2]
        exact_aligned = (
            (sh, sw) == (bh, bw)
            and bx0.is_integer()
            and by0.is_integer()
            and (scale == 1.0 or (scale == 0.5 and all(int(v) % 2 == 0 for v in (bx0, by0, bw, bh))))
        )
        if exact_aligned:
            nx0, ny0, nx1, ny1 = box_n
            ex0, ey0, ex1, ey1 = max(nx0, bx0), max(ny0, by0), min(nx1, bx1), min(ny1, by1)
            ix0, iy0, ix1, iy1 = int(ex0), int(ey0), int(ex1), int(ey1)
            src = img[iy0 - int(by0) : iy1 - int(by0), ix0 - int(bx0) : ix1 - int(bx0)]
            if scale == 1.0:
                _over(rgb[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
            else:
                nat = np.repeat(np.repeat(rgb, 2, axis=0), 2, axis=1)
                _over(nat[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
                rgb[:] = np.rint(nat.reshape(y_end - oy, 2, x_end - ox, 2, 3).mean((1, 3))).astype(np.uint8)
            return True
        return _composite_dx11_image(rgb, img, bx0, by0, bw, bh, crop_s, scale, op)
    if kind == "affine_img":
        _, img, tot_m, rw, rh, op = op_data
        ok, _ = _composite_dx11_affine_image(rgb, img, tot_m, rw, rh, crop_s, scale, op)
        return ok
    if kind == "text":
        _, font, ch, left, top, w, sz, align, sx, fg, op, transform = op_data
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
            opacity=op,
            scale=scale,
            transform=transform,
        )
        rgb[:] = np.rint(rgb * (1.0 - cov[..., None]) + np.array(fg, float) * cov[..., None]).astype(np.uint8)
        return True
    return False


def _static_op_edram_rgba(
    op_data: tuple, crop_s: tuple[int, int, int, int], scale: float
) -> tuple[np.ndarray, np.ndarray] | None:
    """Premultiplied EDRAM (E_rgb, alpha) of one static op over crop_s, for folding static foreground over live layers."""
    ox, oy, x_end, y_end = crop_s
    kind = op_data[0]
    if kind == "fill":
        e = np.sqrt(np.maximum(fm.srgb_to_linear(np.array(op_data[1], float) / 255.0), 0.0))
        return np.broadcast_to(e, (y_end - oy, x_end - ox, 3)).copy(), np.ones((y_end - oy, x_end - ox), float)
    if kind == "rect":
        _, col, bounds, _, op = op_data
        rgba = _sample_dx11_rect(col, bounds, crop_s, scale) * op
        return _edram_premul_from_srgb_premul(rgba)
    if kind == "stroked_rect":
        _, fill_col, stroke_col, sw, tot_m, rw, rh, fill_op, stroke_op = op_data
        rgba = _sample_dx11_stroked_rect(
            fill_col, stroke_col, sw, tot_m, rw, rh, crop_s, scale, fill_op, stroke_op=stroke_op
        )
        return _edram_premul_from_srgb_premul(rgba)
    if kind == "img":
        _, img, (bx0, by0, bx1, by1), op = op_data
        rgba = _sample_dx11_image(img, bx0, by0, bx1 - bx0, by1 - by0, crop_s, scale)
        if rgba is None:
            return None
        return _edram_premul_from_srgb_premul(rgba * op)
    if kind == "affine_img":
        _, img, tot_m, rw, rh, op = op_data
        rgba = _sample_dx11_affine_image(img, tot_m, rw, rh, crop_s, scale)
        if rgba is None:
            return None
        return _edram_premul_from_srgb_premul(rgba * op)
    if kind == "text":
        _, font, ch, left, top, w, sz, align, sx, fg, op, transform = op_data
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
            opacity=op,
            scale=scale,
            transform=transform,
        )
        e = np.sqrt(np.maximum(fm.srgb_to_linear(np.array(fg, float) / 255.0), 0.0))
        return cov[..., None] * e, cov
    return None


def _merge_identical_live_ops(ops: list[_TachOp]) -> list[_TachOp]:
    """Collapse matching `*_On` + `*_Flashing` pairs with identical box & RGBA across time-disjoint live ops."""
    out = list(ops)
    i = 0
    while i < len(out):
        if out[i].kind != "live":
            i += 1
            continue
        py0, py1, px0, px1, rgba_a, curve_a = out[i].payload
        merged = False
        for j in range(i + 1, len(out)):
            if out[j].kind == "static":
                # Any static layer between i and j could alter painter order -> stop searching.
                break
            qy0, qy1, qx0, qx1, rgba_b, curve_b = out[j].payload
            same_box = (py0, py1, px0, px1) == (qy0, qy1, qx0, qx1)
            if same_box and rgba_a.shape == rgba_b.shape and np.allclose(rgba_a, rgba_b, atol=1e-6):
                # Commuting j backward past intervening live ops k in (i, j) is exact when every
                # spatially overlapping k has strictly disjoint non-zero time support with j.
                can_commute = all(
                    not (
                        out[k].payload[0] < qy1
                        and out[k].payload[1] > qy0
                        and out[k].payload[2] < qx1
                        and out[k].payload[3] > qx0
                    )
                    or _sum_curves(out[k].payload[5], curve_b) is not None
                    for k in range(i + 1, j)
                )
                summed = _sum_curves(curve_a, curve_b) if can_commute else None
                if summed is not None and _curve_to_slide(summed) is not None:
                    out[i] = _TachOp("live", (py0, py1, px0, px1, rgba_a, summed))
                    out.pop(j)
                    merged = True
                    break
        if not merged:
            i += 1
    return out


@dataclass
class _PaddedWipe:
    # Keep the logical shader footprint separate from the BC3 allocation.
    width: int
    height: int
    pixels: np.ndarray


type _Layer = tuple[tuple[int, int, int, int], dash_tracks.Track, np.ndarray | _PaddedWipe]


def _tile_data(tile: np.ndarray | _PaddedWipe) -> tuple[int, int, np.ndarray]:
    if isinstance(tile, _PaddedWipe):
        return tile.width, tile.height, tile.pixels
    return tile.shape[1], tile.shape[0], tile


def _layer_key(layer: _Layer) -> tuple:
    box, track, tile = layer
    w, h, pixels = _tile_data(tile)
    return box, track.pack(), w, h, pixels.tobytes()


def _build_wipe(ops, plan, crop_s, box_n, scale, tri_mask):
    # Exactly one moving rectangle. Paint every static op in order on BOTH
    # endpoints so opaque hatches and their partially covered edges survive.
    dynamic = [op for op in ops if op.kind != "static"]
    if len(dynamic) != 1 or dynamic[0].kind != "wipe":
        return None
    bar, offset, col, opacity = dynamic[0].payload
    ox, oy, xe, ye = crop_s
    base = np.zeros((ye - oy, xe - ox, 3), np.uint8)
    full = np.zeros_like(base)
    for op in ops:
        for rgb, index in ((base, 0), (full, -1)):
            if op.kind == "wipe":
                rect = bar.bounds(offset, index)
                if rect[2] > rect[0] and rect[3] > rect[1]:
                    _composite_dx11_rect(rgb, col, rect, crop_s, scale, opacity)
            elif not _apply_static_op_srgb(rgb, op.payload, crop_s, box_n, scale):
                return None
    changed = np.any(base != full, axis=2)
    if not np.any(changed & tri_mask):
        return None
    yy, xx = np.nonzero(changed)
    x, y = int(xx.min()), int(yy.min())
    w, h = int(xx.max()) + 1 - x, int(yy.max()) + 1 - y
    sl = np.s_[y : y + h, x : x + w]
    box = tuple(round(v / scale) for v in (ox + x, ox + x + w, oy + y, oy + y + h))
    axis = bar.axis
    start = (ox + x, oy + y)[axis]
    times = bar.thresholds(start + np.arange((w, h)[axis]), offset[axis], scale)
    thresholds = np.broadcast_to(times[:, None] if axis else times, (h, w)).astype(np.float32)
    # The v3 shader lerps in E = sqrt(linear) and squares once at output.
    # _filtered_wipe_tile expects E in byte units and encodes sRGB(E²).
    e = 255 * np.sqrt(fm.srgb_to_linear(full[sl].astype(np.float32) / 255))
    padded = dash_tracks._filtered_wipe_tile(e, thresholds, changed[sl], box, (0, w, 0, h), [])
    slide = _curve_to_slide(((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)))
    assert slide is not None
    track = dash_tracks.Track(slide, None, plan.max_rpm, wipe=True)
    return base, [(box, track, _PaddedWipe(w, h, padded))]


def _build_tach_island_layers(
    ops: list[_TachOp],
    plan: _TachPlan,
    crop_s: tuple[int, int, int, int],
    box_n: tuple[int, int, int, int],
    scale: float,
    tri_mask: np.ndarray,
    *,
    allow_empty_live: bool = False,
) -> tuple[np.ndarray, list[_Layer]] | None:
    ox, oy, x_end, y_end = crop_s
    tw, th = x_end - ox, y_end - oy
    last_fill = -1
    for idx, op in enumerate(ops):
        if op.kind == "static" and op.payload[0] == "fill":
            last_fill = idx
    active_ops = ops[last_fill:] if last_fill >= 0 else ops
    if any(op.kind == "wipe" for op in active_ops):
        return _build_wipe(active_ops, plan, crop_s, box_n, scale, tri_mask)
    base_rgb = np.zeros((th, tw, 3), dtype=np.uint8)
    active_ops = _merge_identical_live_ops(active_ops)
    if not allow_empty_live and not any(o.kind == "live" for o in active_ops):
        return None
    for op in active_ops:
        if op.kind == "static" and not _apply_static_op_srgb(base_rgb, op.payload, crop_s, box_n, scale):
            return None
    # Precompute static foreground above each live op in painter order.
    step = round(1.0 / scale)
    fg_rgb = np.zeros((th, tw, 3), dtype=float)
    fg_a = np.zeros((th, tw), dtype=float)
    has_fg = False
    layers_rev: list[tuple[tuple[int, int, int, int], dash_tracks.Track, np.ndarray]] = []
    any_visible_on_tris = False
    for op in reversed(active_ops):
        if op.kind == "static":
            ed = _static_op_edram_rgba(op.payload, crop_s, scale)
            if ed is None:
                return None
            er, ea = ed
            # Static op lies beneath already-accumulated foreground `fg`.
            fg_rgb = fg_rgb + (1.0 - fg_a[..., None]) * er
            fg_a = fg_a + (1.0 - fg_a) * ea
            has_fg = True
            continue
        py0, py1, px0, px1, rgba_sub, curve = op.payload
        slide = _curve_to_slide(curve)
        if slide is None:
            return None
        e_premul, a = _edram_premul_from_srgb_premul(rgba_sub)
        if has_fg:
            f_r = fg_rgb[py0:py1, px0:px1]
            f_a = fg_a[py0:py1, px0:px1]
            # Affine foreground fold: F(L over B) = F(B) + (a * f_r + (1 - f_a) * e_premul - a * F(B)).
            e_premul = a[..., None] * f_r + (1.0 - f_a[..., None]) * e_premul
        tile = _encode_tach_tile(e_premul, a)
        if np.any((tile[..., 3] > 0) & tri_mask[py0:py1, px0:px1]):
            any_visible_on_tris = True
        x0, x1 = (ox + px0) * step, (ox + px1) * step
        y0, y1 = (oy + py0) * step, (oy + py1) * step
        if not (0 <= x0 < x1 <= _PAGE[0] and 0 <= y0 < y1 <= _PAGE[1]):
            return None
        track = dash_tracks.Track(slide, None, plan.max_rpm, square_alpha=False)
        layers_rev.append(((x0, x1, y0, y1), track, tile))
    if not any_visible_on_tris or not layers_rev:
        return (base_rgb, []) if allow_empty_live else None
    layers_rev.reverse()
    return base_rgb, layers_rev


def _tach_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    plan: _TachPlan,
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
    for scale in (s for s in (1.0, 0.5) if s <= max_scale):
        ox = (math.floor(float(lo_n[0] * scale) - 1.0) // 4) * 4
        oy = (math.floor(float(lo_n[1] * scale) - 1.0) // 4) * 4
        x_end = ((math.ceil(float(hi_n[0] * scale) + 1.0) + 3) // 4) * 4
        y_end = ((math.ceil(float(hi_n[1] * scale) + 1.0) + 3) // 4) * 4
        if ox < 0 or oy < 0 or x_end > int(_PAGE[0] * scale) or y_end > int(_PAGE[1] * scale):
            continue
        tw, th = x_end - ox, y_end - oy
        if tw <= 0 or th <= 0 or tw > atlas_w or th > atlas_h:
            continue
        step = round(1.0 / scale)
        box_n = (ox * step, oy * step, x_end * step, y_end * step)
        crop_s = (ox, oy, x_end, y_end)
        base_st = _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve)
        tst = _TachEvalState(base_st, plan, [])
        if not _eval_tach_node(root, root, 0.0, 0.0, (), tst) or not tst.has_base:
            continue
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        built = _build_tach_island_layers(tst.ops, plan, crop_s, box_n, scale, tri_mask)
        if built is not None:
            base_rgb, layers = built
            return scale, (ox, oy), base_rgb, layers
    return None


def _tach_island(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    plan: _TachPlan,
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    max_scale: float = 1.0,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
):
    try:
        return _tach_island_inner(
            page, resolve, fonts, all_fonts, plan, xy, triangles, max_scale=max_scale, atlas_w=atlas_w, atlas_h=atlas_h
        )
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


@dataclass
class _TachBaseTile:
    dst_x: int
    dst_y: int
    pixels: np.ndarray  # (th, tw, 3) uint8


@dataclass
class _TachLayerRecord:
    box: tuple[int, int, int, int]  # (x0, x1, y0, y1) in 1280x720 Canvas
    track: dash_tracks.Track
    tile: np.ndarray  # RGBA8, includes the complete BC3 padding for wipes only
    uv_rect: tuple[int, int, int, int]  # (a, b, c, d) inside 512x512 atlas


@dataclass
class _TachIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    uv4: np.ndarray  # (N_used, 4): (u_base, v_base, page_x - 640, page_y - 360)
    first_layer: int
    last_layer: int
    scale: float


@dataclass
class _TachGroup:
    max_rpm: int
    bases: tuple[_TachBaseTile, ...]
    layers: tuple[_TachLayerRecord, ...]
    islands: tuple[_TachIsland, ...]
    extra_placements: tuple[tuple[tuple[int, int], _TachBaseTile], ...] = ()


def _shelf_pack_rects(
    rects: list[tuple[int, int, int]], width: int, y_start: int, height: int
) -> dict[int, tuple[int, int]] | None:
    """Pack BC3-aligned (idx, cw, ch) rectangles into [0, width) x [y_start, height)."""
    x, y, row = 0, y_start, 0
    placed: dict[int, tuple[int, int]] = {}
    for idx, cw, ch in sorted(rects, key=lambda r: (-r[2], -r[1], r[0])):
        if cw > width:
            return None
        if x + cw > width:
            x, y, row = 0, y + row, 0
        if y + ch > height:
            return None
        placed[idx] = (x, y)
        x += cw
        row = max(row, ch)
    return placed


def _free_x_intervals(y0: int, y1: int, width: int, blocked: list[tuple[int, int, int, int]]) -> list[tuple[int, int]]:
    """Return sorted maximal free X intervals in [0, width) avoiding `blocked` boxes intersecting [y0, y1)."""
    spans = sorted(
        (max(0, bx0), min(width, bx1))
        for bx0, by0, bx1, by1 in blocked
        if by0 < y1 and by1 > y0 and bx0 < width and bx1 > 0
    )
    free: list[tuple[int, int]] = []
    cur = 0
    for sx0, sx1 in spans:
        if sx0 > cur:
            free.append((cur, sx0))
        cur = max(cur, sx1)
    if cur < width:
        free.append((cur, width))
    return free


def _open_shelf_2d(
    cw: int,
    ch: int,
    width: int,
    height: int,
    cand_ys: list[int],
    blocked: list[tuple[int, int, int, int]],
    shelves: list[list[int]],
) -> tuple[int, int] | None:
    for cy in cand_ys:
        if cy + ch > height:
            break
        for fx0, fx1 in _free_x_intervals(cy, cy + ch, width, blocked):
            if fx1 - fx0 >= cw:
                shelves.append([cy, ch, fx0 + cw, fx1])
                blocked.append((fx0, cy, fx1, cy + ch))
                nxt_y = cy + ch
                if nxt_y < height and nxt_y not in cand_ys:
                    cand_ys.append(nxt_y)
                    cand_ys.sort()
                return fx0, cy
    return None


def _pack_rects_2d(
    rects: list[tuple[int, int, int]],
    width: int,
    height: int,
    obstacles: list[tuple[int, int, int, int]],
) -> dict[int, tuple[int, int]] | None:
    """2D obstacle-aware BC3 shelf packer inside [0, width) x [0, height) avoiding `obstacles`.

    Used on 2048x2048 FORZA_Dashboard2K so tiles pack both alongside the top-left [0, 512) x
    [0, ctrl_h) control rows (`x in [512, right_limit)`) and below obstacles with zero overlap.
    """
    blocked = list(obstacles)
    cand_ys = sorted({0, *(by1 for _, _, _, by1 in blocked if 0 <= by1 < height)})
    shelves: list[list[int]] = []
    placed: dict[int, tuple[int, int]] = {}
    for idx, cw, ch in sorted(rects, key=lambda r: (-r[2], -r[1], r[0])):
        if cw > width or ch > height:
            return None
        hit: tuple[int, int] | None = None
        for shelf in shelves:
            if ch <= shelf[1] and shelf[3] - shelf[2] >= cw:
                hit = (shelf[2], shelf[0])
                shelf[2] += cw
                break
        if hit is None:
            hit = _open_shelf_2d(cw, ch, width, height, cand_ys, blocked, shelves)
            if hit is None:
                return None
        placed[idx] = hit
    return placed


def _pack_tach_group(
    matched: list[tuple[tuple, tuple]],
    max_rpm: int,
    *,
    right_limit: int,
    reserved_y: int,
    extra_layers: list[list[tuple[tuple[int, int, int, int], dash_tracks.Track, np.ndarray]]] | None = None,
    extra_bases: list[tuple[float, int, int, np.ndarray]] | None = None,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
    occupied: list[tuple[int, int, int, int]] | None = None,
) -> _TachGroup | None:
    """Deduplicate identical base crops / live layer sequences and BC3-pack into a square FORZA_Dashboard atlas."""
    if atlas_w != atlas_h or atlas_w not in (_SIZE, _HD_SIZE):
        return None
    # Deduplicate layer sequences so symmetric/shared-UV LED islands share identical layer ranges.
    global_layers: list[_Layer] = []
    seq_to_range: dict[tuple, tuple[int, int]] = {}
    island_ranges: list[tuple[int, int]] = []
    all_layer_seqs = [layers for _, (_, _, _, layers) in matched] + list(extra_layers or ())
    for layers in all_layer_seqs:
        seq_key = tuple(map(_layer_key, layers))
        rng = seq_to_range.get(seq_key)
        if rng is None:
            first = len(global_layers)
            global_layers.extend(layers)
            last = len(global_layers) - 1
            if len(global_layers) > _TACH_MAX_LAYERS:
                return None
            rng = (first, last)
            seq_to_range[seq_key] = rng
        island_ranges.append(rng)

    # Deduplicate identical base crops.
    base_list: list[tuple[float, int, int, np.ndarray]] = []
    base_map: dict[tuple, int] = {}
    island_base_idx: list[int] = []
    all_base_specs = [(scale, ox, oy, base_rgb) for _, (scale, (ox, oy), base_rgb, _) in matched] + list(
        extra_bases or ()
    )
    for scale, ox, oy, base_rgb in all_base_specs:
        bkey = (scale, ox, oy, base_rgb.shape, base_rgb.tobytes())
        bidx = base_map.get(bkey)
        if bidx is None:
            bidx = len(base_list)
            base_list.append((scale, ox, oy, base_rgb))
            base_map[bkey] = bidx
        island_base_idx.append(bidx)

    ctrl_h = dash_tracks.BLOCK * ((len(global_layers) + 1) // 2)
    # Build packing items: base crops (0..nb-1) with 1-px edge pad + layer tiles (nb..nb+nl-1) with 1-px edge pad.
    nb = len(base_list)
    rects: list[tuple[int, int, int]] = []
    for i, (_, _, _, rgb) in enumerate(base_list):
        bh, bw = rgb.shape[:2]
        rects.append((i, ((bw + 5) // 4) * 4, ((bh + 5) // 4) * 4))
    for j, (_, _, tile) in enumerate(global_layers):
        tw, th, _ = _tile_data(tile)
        rects.append((nb + j, ((tw + 5) // 4) * 4, ((th + 5) // 4) * 4))
    if atlas_w == _SIZE:
        y_start = max(ctrl_h, reserved_y)
        placed = _shelf_pack_rects(rects, right_limit, y_start, atlas_h)
    else:
        obstacles = list(occupied or ())
        if ctrl_h > 0:
            obstacles.append((0, 0, _SIZE, ctrl_h))
        placed = _pack_rects_2d(rects, right_limit, atlas_h, obstacles)
    if placed is None:
        return None

    bases = tuple(_TachBaseTile(placed[i][0] + 1, placed[i][1] + 1, base_list[i][3]) for i in range(nb))
    layer_recs: list[_TachLayerRecord] = []
    for j, (box, track, tile) in enumerate(global_layers):
        px, py = placed[nb + j]
        tw, th, pixels = _tile_data(tile)
        layer_recs.append(_TachLayerRecord(box, track, pixels, (px + 1, px + 1 + tw, py + 1, py + 1 + th)))

    n_std = len(matched)
    islands: list[_TachIsland] = []
    for k, ((section, sub, selected, xy, sel_tris), (scale, (ox, oy), _, _)) in enumerate(matched):
        b_tile = bases[island_base_idx[k]]
        used = np.unique(sel_tris)
        pts_u = xy[used]
        u_base = (pts_u[:, 0] * scale - ox + b_tile.dst_x) / atlas_w
        v_base = (pts_u[:, 1] * scale - oy + b_tile.dst_y) / atlas_h
        uv4 = np.column_stack((u_base, v_base, pts_u[:, 0] - _PAGE[0] / 2.0, pts_u[:, 1] - _PAGE[1] / 2.0))
        first, last = island_ranges[k]
        islands.append(_TachIsland(section, sub, selected, uv4, first, last, scale))
    extra_placements = tuple(
        (island_ranges[n_std + k], bases[island_base_idx[n_std + k]]) for k in range(len(extra_layers or ()))
    )
    return _TachGroup(max_rpm, bases, tuple(layer_recs), tuple(islands), extra_placements)


def _bind_tach(
    sections: list,
    tach: _TachGroup,
    rgba: np.ndarray,
    quads: list,
    removed: dict[tuple[int, int], np.ndarray],
    *,
    extra_active: bool = False,
) -> tuple[int, int, list[dash_tracks.Track], list[tuple]]:
    tach_tris = 0
    bound_islands = 0
    for isl in tach.islands:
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
        code = 1 + isl.first_layer + dash_tracks.ROW * isl.last_layer
        quads.append(
            digital_dash.Quad(
                corners,
                isl.uv4[np.searchsorted(vertices, used)].tolist(),
                (-code, 0),
                local.reshape(-1, 3).tolist(),
                single_sided=True,
            )
        )
        tach_tris += len(chosen)
        bound_islands += 1
    if not tach_tris and not extra_active:
        return 0, 0, [], []
    for base in tach.bases:
        _blit_padded_rgb(rgba, base.dst_x, base.dst_y, base.pixels)
    tracks: list[dash_tracks.Track] = []
    layers_meta: list[tuple] = []
    for i, rec in enumerate(tach.layers):
        a, _, c, _ = rec.uv_rect
        if rec.track.wipe:
            h, w = rec.tile.shape[:2]
            rgba[c - 1 : c - 1 + h, a - 1 : a - 1 + w] = rec.tile
        else:
            _blit_padded_rgba(rgba, a, c, rec.tile)
        if rec.track not in tracks:
            tracks.append(rec.track)
        tidx = tracks.index(rec.track)
        data = bytearray(rec.track.pack())
        struct.pack_into("<4H", data, 52, *rec.box)
        struct.pack_into("<4H", data, dash_tracks.HALF + 52, *rec.uv_rect)
        xx, yy = (i % 2) * 256, (i // 2) * dash_tracks.BLOCK
        rgba[yy : yy + dash_tracks.BLOCK, xx : xx + 256, 3] = np.repeat(np.frombuffer(data, np.uint8), 2)
        layers_meta.append((rec.box, rec.uv_rect, tidx))
    return tach_tris, bound_islands, tracks, layers_meta
