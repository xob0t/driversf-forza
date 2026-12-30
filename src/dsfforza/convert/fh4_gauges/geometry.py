"""Gauge transforms, bounds, mesh clipping and backing slab geometry."""

from __future__ import annotations

import copy
import math
import struct
from collections.abc import Mapping
from dataclasses import dataclass, replace
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import decals, digital_dash
from dsfforza.convert.fh4_gauges.resources import _NAME, _PAGE, _PLANAR_MAX_DEV_M, _SIZE, _UI
from dsfforza.convert.forza2dsf.materials import POSITION_SCALE

# Exact DSF int16 position quantization lattice (forza2dsf.POSITION_SCALE = 4096 -> 1/4096 m = 0.2441 mm):
# each axis rounds by at most 0.5/4096 m (sqrt(3)/8192 = 0.2114 mm Euclidean), so two independently
# quantized surfaces (Digital_Dials/FORZA_Dashboard vs _Interior backing) can drift relative to each
# other by at most sqrt(3)/4096 = 0.4229 mm along any direction.
_DSF_QUANT_PAIR = math.sqrt(3.0) / POSITION_SCALE
_F32_EPS = float(np.finfo(np.float32).eps)
_F64_EPS = float(np.finfo(np.float64).eps)
# Behind-display backing subtraction (#1140): DSF's _Interior pass (GPCH 136de89864000000)
# transforms with camera-relative g_mtxWorldRotationToScreen, whereas Digital_Dials
# (GPCH d1a1ec7a64000000) and FORZA_Dashboard transform through raw world coordinates
# (g_ObjectToWorld + s_WorldToScreen), producing up to ~2.9 mm float32 depth jitter at SF
# world coords plus sqrt(3)/4096 = 0.423 mm int16 position quantization
# (digital_dash.SHEET_SAFE_DEPTH = 3.5 mm; research/cockpit.md #195). All 147/147 vanilla
# kind-1 _Interior MACOs set rs_cullmode = 0 (D3DCULL_NONE), so both front- and back-facing
# backing faces draw and Z-fight; rs_zbias is unrestored at Driver.exe 0x00BBC420
# (research/forza-decal-re.md), and lifting the display forward would pierce needles
# (+0.07..+2.5 mm) and bezel rims (+0.04..+1.1 mm).
_BACKING_SAFE_DEPTH = digital_dash.SHEET_SAFE_DEPTH
# Slab depth and recess shift add _DSF_QUANT_PAIR so that even under worst-case opposing int16
# quantization of the digital display and the backing face, packed depth stays >= SHEET_SAFE_DEPTH.
_BACKING_SLAB_DEPTH = _BACKING_SAFE_DEPTH + _DSF_QUANT_PAIR
_BACKING_RECESS_DEPTH = _BACKING_SLAB_DEPTH
# Coplanar / shared-edge float32 precision bound (8 ULPs of float32 = 9.54e-7 m):
# Forza cabin coordinates lie in [-2, +2] m (per-axis ULP <= 2 * _F32_EPS, Euclidean <=
# 2 * sqrt(3) * _F32_EPS = 4.13e-7 m; 8 * _F32_EPS bounds the difference of two float32
# vertices / plane-distance dot products across ~2 m without merging distinct vertices or
# touching geometry strictly in front of the display).
_BACKING_F32_TOL = 8.0 * _F32_EPS
# Exact 45-degree face-vs-wall partition (|dot(n_back, n_island)| >= cos(45 deg) = sqrt(1/2)):
# keeps opaque backing faces parallel to the display plane and excludes perpendicular recess walls.
_BACKING_FACE_COS_MIN = math.sqrt(0.5)
# Float64 barycentric clip guard (256 ULPs of float64 = 5.68e-14 m): absorbs worst-case
# float64 dot-product cancellation over ~2 m cabin coordinates across sequential plane clips
# while remaining 7 orders of magnitude below _BACKING_F32_TOL.
_BACKING_CLIP_EPS = 256.0 * _F64_EPS
# Exact square of float32 machine epsilon (1.42e-14 m^2), below which triangle edges cannot be
# distinguished at float32 vertex precision (6 orders below one 1/4096 m int16 lattice cell).
_BACKING_MIN_AREA_M2 = _F32_EPS * _F32_EPS
# Non-opaque / needle techniques excluded from _Interior backing recession:
# - decals.COCKPIT_CUTOUT (7 alpha-tested decal techniques routed later by decals.plan_cockpit)
# - gauge_needle / dsf_needle (parked or synthetic dial needles, cockpit/interior.py:parked_needle)
_BACKING_SKIP_TECHNIQUES = decals.COCKPIT_CUTOUT | frozenset({"gauge_needle", "dsf_needle"})


def _parse_rto_str(rto: str | None) -> tuple[float, float] | None:
    if not rto:
        return (0.0, 0.0)
    parts = rto.split(",")
    if len(parts) != 2:
        return None
    ox_f, oy_f = float(parts[0]), float(parts[1])
    return (ox_f, oy_f) if (math.isfinite(ox_f) and math.isfinite(oy_f)) else None


def _parse_rto(node: ET.Element) -> tuple[float, float] | None:
    return _parse_rto_str(node.get("RenderTransformOrigin"))


_TRANSFORM_ORDER = {
    "ScaleTransform": 0,
    "SkewTransform": 1,
    "RotateTransform": 2,
    "TranslateTransform": 3,
}

_IDENT_2D = np.eye(3, dtype=float)
_ALLOWED_TRANSFORM_ATTRS = {
    "TranslateTransform": frozenset({"X", "Y"}),
    "ScaleTransform": frozenset({"ScaleX", "ScaleY", "CenterX", "CenterY"}),
    "SkewTransform": frozenset({"AngleX", "AngleY", "CenterX", "CenterY"}),
    "RotateTransform": frozenset({"Angle", "CenterX", "CenterY"}),
    "MatrixTransform": frozenset({"Matrix"}),
}
_MATRIX_ELEM_ATTRS = frozenset({"M11", "M12", "M21", "M22", "OffsetX", "OffsetY"})
_TRANSFORM_OVERRIDE_KEYS = frozenset({"sx", "sy", "rot", "tx", "ty"})


def _has_transform_overrides(overrides: Mapping[str, str | float] | None) -> bool:
    return bool(overrides and (overrides.keys() & _TRANSFORM_OVERRIDE_KEYS))


def _apply_tg_overrides(
    tg: tuple[float, float, float, float, float],
    overrides: Mapping[str, str | float] | None,
) -> tuple[float, float, float, float, float]:
    if not _has_transform_overrides(overrides):
        return tg
    assert overrides is not None
    sx, sy, tx, ty, angle = tg
    return (
        float(overrides["sx"]) if "sx" in overrides else sx,
        float(overrides["sy"]) if "sy" in overrides else sy,
        float(overrides["tx"]) if "tx" in overrides else tx,
        float(overrides["ty"]) if "ty" in overrides else ty,
        float(overrides["rot"]) if "rot" in overrides else angle,
    )


def _trans_2d(tx: float, ty: float) -> np.ndarray:
    return np.array(((1.0, 0.0, tx), (0.0, 1.0, ty), (0.0, 0.0, 1.0)), dtype=float)


def _is_pure_translation(m: np.ndarray) -> bool:
    return (
        abs(float(m[0, 0]) - 1.0) <= 1e-12
        and abs(float(m[0, 1])) <= 1e-12
        and abs(float(m[1, 0])) <= 1e-12
        and abs(float(m[1, 1]) - 1.0) <= 1e-12
    )


def _is_axis_aligned_pos(m: np.ndarray) -> bool:
    return (
        abs(float(m[0, 1])) <= 1e-12 and abs(float(m[1, 0])) <= 1e-12 and float(m[0, 0]) > 0.0 and float(m[1, 1]) > 0.0
    )


def _rot_cos_sin(angle_deg: float) -> tuple[float, float]:
    axes = ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))
    rem = math.remainder(angle_deg, 360.0)
    if rem % 90.0 == 0.0:
        return axes[int(rem / 90.0) % 4]
    rad = math.radians(rem)
    return math.cos(rad), math.sin(rad)


def _parse_matrix_str(raw: str) -> np.ndarray | None:
    s = raw.strip()
    if s == "Identity":
        return _IDENT_2D.copy()
    parts = [p for p in s.replace(",", " ").split() if p]
    if len(parts) != 6:
        return None
    try:
        m11, m12, m21, m22, ox, oy = (float(p) for p in parts)
    except ValueError:
        return None
    if not all(math.isfinite(v) for v in (m11, m12, m21, m22, ox, oy)):
        return None
    return np.array(((m11, m21, ox), (m12, m22, oy), (0.0, 0.0, 1.0)), dtype=float)


def _parse_matrix_transform(el: ET.Element) -> np.ndarray | None:
    if "Matrix" in el.attrib:
        return None if len(el) else _parse_matrix_str(el.attrib["Matrix"])
    if not len(el):
        return _IDENT_2D.copy()
    if len(el) != 1 or not el[0].tag.endswith("MatrixTransform.Matrix") or len(el[0]) != 1:
        return None
    mat = el[0][0]
    if mat.tag.split("}")[-1] != "Matrix" or len(mat) or (mat.attrib.keys() - _MATRIX_ELEM_ATTRS):
        return None
    try:
        m11 = float(mat.get("M11", 1.0))
        m12 = float(mat.get("M12", 0.0))
        m21 = float(mat.get("M21", 0.0))
        m22 = float(mat.get("M22", 1.0))
        ox = float(mat.get("OffsetX", 0.0))
        oy = float(mat.get("OffsetY", 0.0))
    except ValueError:
        return None
    if not all(math.isfinite(v) for v in (m11, m12, m21, m22, ox, oy)):
        return None
    return np.array(((m11, m21, ox), (m12, m22, oy), (0.0, 0.0, 1.0)), dtype=float)


def _parse_affine_leaf(
    el: ET.Element, tag: str, overrides: Mapping[str, str | float] | None = None
) -> np.ndarray | None:
    allowed = _ALLOWED_TRANSFORM_ATTRS.get(tag)
    if allowed is None or (el.attrib.keys() - allowed):
        return None
    if tag == "MatrixTransform":
        return _parse_matrix_transform(el)
    if len(el):
        return None
    try:
        if tag == "TranslateTransform":
            tx = float(overrides["tx"]) if (overrides and "tx" in overrides) else float(el.get("X", 0.0))
            ty = float(overrides["ty"]) if (overrides and "ty" in overrides) else float(el.get("Y", 0.0))
            return _trans_2d(tx, ty) if (math.isfinite(tx) and math.isfinite(ty)) else None
        cx, cy = float(el.get("CenterX", 0.0)), float(el.get("CenterY", 0.0))
        if not (math.isfinite(cx) and math.isfinite(cy)):
            return None
        if tag == "ScaleTransform":
            sx = float(overrides["sx"]) if (overrides and "sx" in overrides) else float(el.get("ScaleX", 1.0))
            sy = float(overrides["sy"]) if (overrides and "sy" in overrides) else float(el.get("ScaleY", 1.0))
            if not (math.isfinite(sx) and math.isfinite(sy)):
                return None
            lin = np.array(((sx, 0.0, 0.0), (0.0, sy, 0.0), (0.0, 0.0, 1.0)), dtype=float)
        elif tag == "RotateTransform":
            ang = float(overrides["rot"]) if (overrides and "rot" in overrides) else float(el.get("Angle", 0.0))
            if not math.isfinite(ang):
                return None
            c, s = _rot_cos_sin(ang)
            lin = np.array(((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0)), dtype=float)
        else:
            ax, ay = float(el.get("AngleX", 0.0)), float(el.get("AngleY", 0.0))
            if not (math.isfinite(ax) and math.isfinite(ay)):
                return None
            if abs(math.remainder(ax, 180.0)) >= 89.999 or abs(math.remainder(ay, 180.0)) >= 89.999:
                return None
            tx_s, ty_s = math.tan(math.radians(ax)), math.tan(math.radians(ay))
            lin = np.array(((1.0, tx_s, 0.0), (ty_s, 1.0, 0.0), (0.0, 0.0, 1.0)), dtype=float)
    except ValueError:
        return None
    return lin if (cx == 0.0 and cy == 0.0) else (_trans_2d(cx, cy) @ lin @ _trans_2d(-cx, -cy))


def _parse_affine_item(el: ET.Element) -> np.ndarray | None:
    """Parse any static WPF 2D Transform (or nested TransformGroup) into a 3x3 column-vector matrix."""
    if el.get(_NAME) or el.get("Name"):
        return None
    tag = el.tag.split("}")[-1]
    if tag == "TransformGroup":
        if el.attrib:
            return None
        acc = _IDENT_2D.copy()
        for child in el:
            cm = _parse_affine_item(child)
            if cm is None:
                return None
            acc = cm @ acc
        return acc
    return _parse_affine_leaf(el, tag)


def _parse_affine_rt(
    rt: ET.Element, *, transform_overrides: Mapping[str, str | float] | None = None
) -> np.ndarray | None:
    if len(rt) != 1 or any(e.get(_NAME) or e.get("Name") for e in rt.iter()):
        return None
    if not _has_transform_overrides(transform_overrides):
        return _parse_affine_item(rt[0])
    tg_el = rt[0]
    if tg_el.tag.split("}")[-1] != "TransformGroup" or tg_el.attrib:
        return None
    tags = [c.tag.split("}")[-1] for c in tg_el]
    if len(tags) != len(set(tags)):
        return None
    assert transform_overrides is not None
    need_tags = {
        "ScaleTransform" if k in {"sx", "sy"} else ("RotateTransform" if k == "rot" else "TranslateTransform")
        for k in transform_overrides
        if k in _TRANSFORM_OVERRIDE_KEYS
    }
    if not (need_tags <= set(tags)):
        return None
    acc = _IDENT_2D.copy()
    for child, ctag in zip(tg_el, tags, strict=True):
        cm = _parse_affine_leaf(child, ctag, overrides=transform_overrides)
        if cm is None:
            return None
        acc = cm @ acc
    return acc if np.isfinite(acc).all() else None


def _elem_local_matrix(
    rx: float, ry: float, rw: float, rh: float, rto: tuple[float, float], rt_m: np.ndarray
) -> np.ndarray:
    """Compose WPF element placement `(rx, ry)` with `RenderTransform` `rt_m` about `rto * (rw, rh)`."""
    if _is_pure_translation(rt_m):
        return _trans_2d(rx + float(rt_m[0, 2]), ry + float(rt_m[1, 2]))
    px, py = rto[0] * rw, rto[1] * rh
    if px == 0.0 and py == 0.0:
        return _trans_2d(rx, ry) @ rt_m
    return _trans_2d(rx + px, ry + py) @ rt_m @ _trans_2d(-px, -py)


def _transform_box_aabb(m: np.ndarray, x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
    xs = [float(m[0, 0] * x + m[0, 1] * y + m[0, 2]) for x in (x0, x1) for y in (y0, y1)]
    ys = [float(m[1, 0] * x + m[1, 1] * y + m[1, 2]) for x in (x0, x1) for y in (y0, y1)]
    return min(xs), min(ys), max(xs), max(ys)


def _element_affine_matrix(
    node: ET.Element,
    tag: str,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    *,
    override_tx: float | None = None,
    override_ty: float | None = None,
    transform_overrides: Mapping[str, str | float] | None = None,
) -> np.ndarray | None:
    """Exact local-to-parent 3x3 affine matrix for a Rectangle/Image element."""
    has_tf_ov = _has_transform_overrides(transform_overrides)
    if has_tf_ov and (override_tx is not None or override_ty is not None):
        return None
    if not len(node):
        if override_tx is not None or override_ty is not None or has_tf_ov:
            return None
        return _trans_2d(rx, ry)
    rt = node.find(f"{_UI}{tag}.RenderTransform")
    if rt is None or len(node) != 1:
        return None
    if override_tx is not None or override_ty is not None:
        tg = _parse_transform_group(rt)
        if tg is None or tg[4] or tg[0] <= 0 or tg[1] <= 0:
            return None
        sx, sy, tx, ty, _ = tg
        tx = override_tx if override_tx is not None else tx
        ty = override_ty if override_ty is not None else ty
        rt_m = np.array(((sx, 0.0, tx), (0.0, sy, ty), (0.0, 0.0, 1.0)), dtype=float)
    else:
        rt_m = _parse_affine_rt(rt, transform_overrides=transform_overrides)
        if rt_m is None:
            return None
    if abs(float(rt_m[0, 0] * rt_m[1, 1] - rt_m[0, 1] * rt_m[1, 0])) <= 1e-12:
        return None
    rto = _parse_rto(node)
    if rto is None:
        return None
    return _elem_local_matrix(rx, ry, rw, rh, rto, rt_m)


def _iter_transforms(rt: ET.Element) -> list[ET.Element] | None:
    if len(rt) != 1:
        return None
    child = rt[0]
    if child.tag.split("}")[-1] == "TransformGroup":
        return None if any(len(c) > 0 for c in child) else list(child)
    return None if len(child) > 0 else [child]


def _parse_transform_group(rt: ET.Element) -> tuple[float, float, float, float, float] | None:
    """Parse strict Scale->Skew->Rotate->Translate into (sx, sy, tx, ty, angle in degrees)."""
    # A named transform can be targeted directly. Its angle keys would
    # be missing from the owning Rectangle/Image's animation ranges.
    if any(e.get(_NAME) or e.get("Name") for e in rt.iter()):
        return None
    items = _iter_transforms(rt)
    if items is None:
        return None
    sx, sy, tx, ty = 1.0, 1.0, 0.0, 0.0
    angle = 0.0
    last_rank = -1
    for el in items:
        etag = el.tag.split("}")[-1]
        rank = _TRANSFORM_ORDER.get(etag)
        if rank is None or rank <= last_rank:
            return None
        last_rank = rank
        if etag == "ScaleTransform":
            if float(el.get("CenterX", 0)) != 0.0 or float(el.get("CenterY", 0)) != 0.0:
                return None
            s_x, s_y = float(el.get("ScaleX", 1)), float(el.get("ScaleY", 1))
            if not (math.isfinite(s_x) and math.isfinite(s_y)):
                return None
            sx, sy = s_x, s_y
        elif etag == "SkewTransform":
            if any(float(v) != 0.0 for v in el.attrib.values()):
                return None
        elif etag == "RotateTransform":
            if float(el.get("CenterX", 0)) != 0.0 or float(el.get("CenterY", 0)) != 0.0:
                return None
            angle = float(el.get("Angle", 0))
            if not math.isfinite(angle):
                return None
        else:
            dx, dy = float(el.get("X", 0)), float(el.get("Y", 0))
            if not (math.isfinite(dx) and math.isfinite(dy)):
                return None
            tx, ty = dx, dy
    return sx, sy, tx, ty, angle


def _element_transform(node: ET.Element, tag: str) -> tuple[float, float, float, float, float] | None:
    """Return (sx, sy, tx, ty, angle) for a Rectangle/Image element, rejecting unknown children."""
    if not len(node):
        return (1.0, 1.0, 0.0, 0.0, 0.0)
    rt = None
    allowed_paint = {f"{_UI}{tag}.Fill", f"{_UI}{tag}.OpacityMask"}
    for child in node:
        if child.tag == f"{_UI}{tag}.RenderTransform":
            if rt is not None:
                return None
            rt = child
        elif child.tag not in allowed_paint:
            return None
    return _parse_transform_group(rt) if rt is not None else (1.0, 1.0, 0.0, 0.0, 0.0)


def _swept_bounds(corners: list[tuple[float, float]], angles: tuple[float, float]) -> tuple[float, float, float, float]:
    """Bound the continuous rotation of pivot-relative corners, in XAML degrees (#935)."""
    lo, hi = sorted(angles)
    span = hi - lo
    if span >= 360.0:
        r = max(math.hypot(x, y) for x, y in corners)
        return -r, -r, r, r

    # Each coordinate is sinusoidal. Include both endpoints, then the axis
    # extrema each corner reaches along the directed arc, including wraparound.
    axes = ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))
    points = []
    for angle in (lo, hi):
        degrees = math.remainder(angle, 360.0)
        if degrees % 90.0 == 0.0:
            c, s = axes[int(degrees / 90.0)]  # Exact even at a crop boundary.
        else:
            theta = math.radians(degrees)
            c, s = math.cos(theta), math.sin(theta)
        points.extend((c * x - s * y, s * x + c * y) for x, y in corners)
    if span:
        for x, y in corners:
            start = math.degrees(math.atan2(y, x)) + math.remainder(lo, 360.0)
            r = math.hypot(x, y)
            for axis, (c, s) in enumerate(axes):
                if (90.0 * axis - start) % 360.0 <= span:
                    points.append((r * c, r * s))
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _box_hull_for_params(
    cx: float,
    cy: float,
    lx0: float,
    ly0: float,
    lx1: float,
    ly1: float,
    px: float,
    py: float,
    sx: float,
    sy: float,
    *,
    angles: tuple[float, float] = (0.0, 0.0),
) -> tuple[float, float, float, float]:
    """Swept AABB of local box `[lx0, ly0, lx1, ly1]` under Scale->Rotate about local `(px, py)` at `(cx, cy)`."""
    if angles != (0.0, 0.0):
        corners = [((x - px) * sx, (y - py) * sy) for x in (lx0, lx1) for y in (ly0, ly1)]
        x0, y0, x1, y1 = _swept_bounds(corners, angles)
        return cx + px + x0, cy + py + y0, cx + px + x1, cy + py + y1
    a, b = cx + px + (lx0 - px) * sx, cx + px + (lx1 - px) * sx
    c, d = cy + py + (ly0 - py) * sy, cy + py + (ly1 - py) * sy
    return min(a, b), min(c, d), max(a, b), max(c, d)


def _hull_for_params(
    rx: float,
    ry: float,
    w: float,
    h: float,
    rto,
    sx: float,
    sy: float,
    *,
    angles: tuple[float, float] = (0.0, 0.0),
    pad: float = 0.0,
):
    return _box_hull_for_params(rx, ry, -pad, -pad, w + pad, h + pad, rto[0] * w, rto[1] * h, sx, sy, angles=angles)


def _animated_box_aabb(
    cx: float,
    cy: float,
    rw: float,
    rh: float,
    tg: tuple[float, float, float, float, float],
    rto: tuple[float, float],
    anim: dict | None,
    *,
    local_box: tuple[float, float, float, float] | None = None,
    include_self_rect: bool = True,
    stroke_pad: float = 0.0,
) -> tuple[float, float, float, float] | None:
    """Conservative parent-space AABB over base transform and all storyboard keyframes.

    When `local_box` is provided (e.g. union of drawable children of an animated `<Canvas>`),
    sweeps `local_box` (unioned with `[0, w] x [0, h]` if `include_self_rect`) through the
    element's `Scale -> Rotate -> Translate` envelope about `(rto[0] * w, rto[1] * h)`.
    """
    if anim and "other" in anim:
        return None
    base_sx, base_sy, base_tx, base_ty, angle = tg
    rot = (angle, *(anim["rot"] if anim and "rot" in anim else ()))
    angles = min(rot), max(rot)
    sx_vals = {base_sx, *(anim["sx"] if anim and "sx" in anim else ())}
    sy_vals = {base_sy, *(anim["sy"] if anim and "sy" in anim else ())}
    tx_vals = {base_tx, *(anim["tx"] if anim and "tx" in anim else ())}
    ty_vals = {base_ty, *(anim["ty"] if anim and "ty" in anim else ())}
    w_vals = {rw, *(anim["w"] if anim and "w" in anim else ())}
    h_vals = {rh, *(anim["h"] if anim and "h" in anim else ())}
    if any(v < 0 for v in w_vals) or any(v < 0 for v in h_vals):
        return None
    w_ends = {min(w_vals), max(w_vals)}
    h_ends = {min(h_vals), max(h_vals)}
    sx_ends = {min(sx_vals), max(sx_vals)}
    sy_ends = {min(sy_vals), max(sy_vals)}
    # At any fixed angle each corner coordinate is affine in each size, scale,
    # translation, and local coordinate separately, even with a size-dependent pivot.
    # Their independent endpoint combinations therefore strictly enclose every pose.
    hulls: list[tuple[float, float, float, float]] = []
    for w in w_ends:
        for h in h_ends:
            if include_self_rect:
                lx0, ly0, lx1, ly1 = -stroke_pad, -stroke_pad, w + stroke_pad, h + stroke_pad
                if local_box is not None:
                    lx0 = min(lx0, local_box[0])
                    ly0 = min(ly0, local_box[1])
                    lx1 = max(lx1, local_box[2])
                    ly1 = max(ly1, local_box[3])
            else:
                if local_box is None:
                    return None
                lx0, ly0, lx1, ly1 = local_box
            px, py = rto[0] * w, rto[1] * h
            for sx in sx_ends:
                for sy in sy_ends:
                    hulls.append(_box_hull_for_params(cx, cy, lx0, ly0, lx1, ly1, px, py, sx, sy, angles=angles))
    x0 = min(b[0] for b in hulls) + min(tx_vals)
    y0 = min(b[1] for b in hulls) + min(ty_vals)
    x1 = max(b[2] for b in hulls) + max(tx_vals)
    y1 = max(b[3] for b in hulls) + max(ty_vals)
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        return None
    return x0, y0, x1, y1


_ROT_SAT_MAX_DEPTH = 6


def _rot_sat_box_rel(
    box_n: tuple[int, int, int, int], piv_x: float, piv_y: float, parent_m: np.ndarray | None
) -> list[tuple[float, float]] | None:
    nx0, ny0, nx1, ny1 = box_n
    if parent_m is None:
        return [(nx - piv_x, ny - piv_y) for nx in (nx0, nx1) for ny in (ny0, ny1)]
    det = float(parent_m[0, 0] * parent_m[1, 1] - parent_m[0, 1] * parent_m[1, 0])
    if abs(det) <= 1e-12:
        return None
    inv = np.linalg.inv(parent_m)
    if not np.isfinite(inv).all():
        return None
    return [
        (
            float(inv[0, 0] * nx + inv[0, 1] * ny + inv[0, 2]) - piv_x,
            float(inv[1, 0] * nx + inv[1, 1] * ny + inv[1, 2]) - piv_y,
        )
        for nx in (nx0, nx1)
        for ny in (ny0, ny1)
    ]


def _rot_sat_outside(
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    tg: tuple[float, float, float, float, float],
    rto: tuple[float, float],
    angles: tuple[float, float],
    box_n: tuple[int, int, int, int],
    *,
    stroke_pad: float = 0.0,
    parent_m: np.ndarray | None = None,
) -> bool:
    """Dual-frame interval-bisection SAT proof that a pure-rotation element stays strictly disjoint from `box_n`.

    Tests each continuous sub-interval `[lo, hi]` in both world frame (forward `_swept_bounds`)
    and the element's local frame (inverse rotation `(-hi, -lo)` of `box_n` about the pivot).
    Fails closed when any sub-interval remains unseparated at `_ROT_SAT_MAX_DEPTH`.
    """
    sx, sy, tx, ty, _ = tg
    px, py = rto[0] * rw, rto[1] * rh
    piv_x, piv_y = rx + px + tx, ry + py + ty
    box_rel = _rot_sat_box_rel(box_n, piv_x, piv_y, parent_m)
    if box_rel is None:
        return False
    ex0, ex1 = sorted(((-stroke_pad - px) * sx, (rw + stroke_pad - px) * sx))
    ey0, ey1 = sorted(((-stroke_pad - py) * sy, (rh + stroke_pad - py) * sy))
    elem_corners = [(ex0, ey0), (ex1, ey0), (ex1, ey1), (ex0, ey1)]
    nx0, ny0, nx1, ny1 = box_n

    def separated(lo: float, hi: float) -> bool:
        wx0, wy0, wx1, wy1 = _swept_bounds(elem_corners, (lo, hi))
        wx0, wy0, wx1, wy1 = wx0 + piv_x, wy0 + piv_y, wx1 + piv_x, wy1 + piv_y
        if parent_m is not None:
            wx0, wy0, wx1, wy1 = _transform_box_aabb(parent_m, wx0, wy0, wx1, wy1)
        if wx1 <= nx0 or wx0 >= nx1 or wy1 <= ny0 or wy0 >= ny1:
            return True
        bx0, by0, bx1, by1 = _swept_bounds(box_rel, (-hi, -lo))
        return bx1 <= ex0 or bx0 >= ex1 or by1 <= ey0 or by0 >= ey1

    a_lo, a_hi = sorted(angles)
    if a_hi - a_lo > 360.0:
        a_lo, a_hi = 0.0, 360.0
    if parent_m is None and (not separated(a_lo, a_lo) or not separated(a_hi, a_hi)):
        return False

    def bisect(lo: float, hi: float, depth: int) -> bool:
        if separated(lo, hi):
            return True
        if depth >= _ROT_SAT_MAX_DEPTH or hi - lo <= 1e-9:
            return False
        mid = 0.5 * (lo + hi)
        if parent_m is None and not separated(mid, mid):
            return False
        return bisect(lo, mid, depth + 1) and bisect(mid, hi, depth + 1)

    return bisect(a_lo, a_hi, 0)


def _animated_outside(
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    tg: tuple[float, float, float, float, float],
    rto: tuple[float, float],
    anim: dict | None,
    box_n: tuple[int, int, int, int],
    *,
    stroke_pad: float = 0.0,
    parent_m: np.ndarray | None = None,
) -> bool:
    """True when an element stays strictly outside `box_n` over its base transform and all storyboard keyframes."""
    aabb = _animated_box_aabb(rx, ry, rw, rh, tg, rto, anim, stroke_pad=stroke_pad)
    if aabb is None:
        return False
    x0, y0, x1, y1 = _transform_box_aabb(parent_m, *aabb) if parent_m is not None else aabb
    nx0, ny0, nx1, ny1 = box_n
    if x1 <= nx0 or x0 >= nx1 or y1 <= ny0 or y0 >= ny1:
        return True
    if (anim is None or set(anim) <= {"rot"}) and (tg[4] != 0.0 or (anim and "rot" in anim)):
        rot_vals = (tg[4], *(anim["rot"] if anim and "rot" in anim else ()))
        return _rot_sat_outside(
            rx,
            ry,
            rw,
            rh,
            tg,
            rto,
            (min(rot_vals), max(rot_vals)),
            box_n,
            stroke_pad=stroke_pad,
            parent_m=parent_m,
        )
    return False


def _elem_transformed_bounds(
    node: ET.Element,
    tag: str,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    *,
    override_tx: float | None = None,
    override_ty: float | None = None,
) -> tuple[float, float, float, float] | None:
    """Exact axis-aligned bounds of a Rectangle/Image with pure Scale/Translate RenderTransform."""
    if not len(node):
        if override_tx is not None or override_ty is not None:
            return None
        return (rx, ry, rx + rw, ry + rh)
    rt = node.find(f"{_UI}{tag}.RenderTransform")
    if rt is None or len(node) != 1:
        return None
    tg = _parse_transform_group(rt)
    if tg is None or tg[4] or tg[0] <= 0 or tg[1] <= 0:
        return None
    sx, sy, tx, ty, _ = tg
    if override_tx is not None:
        tx = override_tx
    if override_ty is not None:
        ty = override_ty
    if (sx != 1.0 or sy != 1.0) and "RenderTransformOrigin" not in node.attrib:
        return None
    rto = _parse_rto(node)
    if rto is None:
        return None
    x0, y0, x1, y1 = _hull_for_params(rx, ry, rw, rh, rto, sx, sy)
    return x0 + tx, y0 + ty, x1 + tx, y1 + ty


def _clip_poly_halfplane(poly: np.ndarray, a: float, b: float, c: float) -> np.ndarray:
    """Clip convex polygon (N, D) with xy in columns 0..1 to half-plane a*x + b*y <= c."""
    n = len(poly)
    if n < 3:
        return poly[:0]
    vals = a * poly[:, 0] + b * poly[:, 1] - c
    if np.all(vals <= 0.0):
        return poly
    if np.all(vals >= 0.0):
        return poly[:0]
    out: list[np.ndarray] = []
    for i in range(n):
        j = (i + 1) % n
        vi, vj = float(vals[i]), float(vals[j])
        in_i, in_j = vi <= 0.0, vj <= 0.0
        if in_i:
            out.append(poly[i])
        if in_i != in_j and vi != 0.0 and vj != 0.0:
            t = min(1.0, max(0.0, vi / (vi - vj)))
            out.append(poly[i] + t * (poly[j] - poly[i]))
    return np.asarray(out, dtype=float) if len(out) >= 3 else poly[:0]


def _clip_poly_cell(
    poly: np.ndarray,
    y_lo: float | None,
    y_hi: float | None,
    s_slope: float,
    s_lo: float | None,
    s_hi: float | None,
) -> np.ndarray:
    cur = poly
    if y_lo is not None and len(cur) >= 3:
        cur = _clip_poly_halfplane(cur, 0.0, -1.0, -y_lo)
    if y_hi is not None and len(cur) >= 3:
        cur = _clip_poly_halfplane(cur, 0.0, 1.0, y_hi)
    if s_lo is not None and len(cur) >= 3:
        cur = _clip_poly_halfplane(cur, -1.0, -s_slope, -s_lo)
    if s_hi is not None and len(cur) >= 3:
        cur = _clip_poly_halfplane(cur, 1.0, s_slope, s_hi)
    return cur


def _poly_area_2d(poly: np.ndarray) -> float:
    if len(poly) < 3:
        return 0.0
    x, y = poly[:, 0], poly[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _consistent_uv_winding(xy: np.ndarray, triangles: np.ndarray) -> bool:
    """Require all non-degenerate island UV triangles to share the same 2D orientation (no UV folds)."""
    pts = xy[triangles]
    a, b, c = pts[:, 0], pts[:, 1], pts[:, 2]
    cross = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    nz = cross[np.abs(cross) > 1e-6]
    return bool(len(nz) and (np.all(nz > 0) or np.all(nz < 0)))


def _slots_covered_by_triangles(
    pts_2d: np.ndarray, y_top: float, y_bot: float, s_slope: float, s_edges: tuple[float, float, float, float]
) -> bool:
    """Verify exact 2D triangle-union containment of all 3 digit parallelograms."""
    s2, s1, s0, s_hi = s_edges
    h = y_bot - y_top
    if h <= 0:
        return False
    slot_bounds = [(s0, s_hi), (s1, s0), (s2, s1)]
    for slo, shi in slot_bounds:
        expected = (shi - slo) * h
        if expected <= 0:
            return False
        covered = 0.0
        for tri in pts_2d:
            clipped = _clip_poly_cell(tri, y_top, y_bot, s_slope, slo, shi)
            if len(clipped) >= 3:
                covered += _poly_area_2d(clipped)
        if abs(covered - expected) > 1e-4 * expected:
            return False
    return True


def _is_planar_3d(pts3: np.ndarray) -> bool:
    if len(pts3) < 3:
        return False
    c = pts3 - pts3.mean(axis=0)
    _, sv, vh = np.linalg.svd(c, full_matrices=False)
    if sv[1] <= 1e-6:
        return False
    return float(np.abs(c @ vh[-1]).max()) <= _PLANAR_MAX_DEV_M


def _tri_area_3d(p3: np.ndarray) -> float:
    return float(0.5 * np.linalg.norm(np.cross(p3[1] - p3[0], p3[2] - p3[0])))


def _emit_sliced_quad(
    polys: list[np.ndarray],
    slot: tuple[int, int],
    uv_scale: float,
    uv_ox: int,
    uv_oy: int,
    dst_x: int,
    dst_y: int,
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[digital_dash.Quad | None, int]:
    corners: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    tris: list[list[int]] = []
    for poly in polys:
        if len(poly) < 3 or _poly_area_2d(poly) <= 1e-9:
            continue
        base = len(corners)
        for v in poly:
            corners.append((float(v[2]), float(v[3]), float(v[4])))
            uvs.append(
                (
                    (float(v[0]) * uv_scale - uv_ox + dst_x) / atlas_w,
                    (float(v[1]) * uv_scale - uv_oy + dst_y) / atlas_h,
                )
            )
        for j in range(1, len(poly) - 1):
            tris.append([base, base + j, base + j + 1])
    if not tris:
        return None, 0
    return digital_dash.Quad(corners, uvs, slot, tris, single_sided=True), len(tris)


def _emit_sliced_quad_uv4(
    polys: list[np.ndarray],
    slot: tuple[int, int],
    uv_scale: float,
    uv_ox: int,
    uv_oy: int,
    dst_x: int,
    dst_y: int,
    *,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> tuple[digital_dash.Quad | None, int]:
    """Emit a FORZA_Dashboard Quad with 4-component (u_base, v_base, page_x - 640, page_y - 360)."""
    corners: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float, float, float]] = []
    tris: list[list[int]] = []
    hx, hy = _PAGE[0] / 2.0, _PAGE[1] / 2.0
    for poly in polys:
        if len(poly) < 3 or _poly_area_2d(poly) <= 1e-9:
            continue
        base = len(corners)
        for v in poly:
            corners.append((float(v[2]), float(v[3]), float(v[4])))
            uvs.append(
                (
                    (float(v[0]) * uv_scale - uv_ox + dst_x) / atlas_w,
                    (float(v[1]) * uv_scale - uv_oy + dst_y) / atlas_h,
                    float(v[0]) - hx,
                    float(v[1]) - hy,
                )
            )
        for j in range(1, len(poly) - 1):
            tris.append([base, base + j, base + j + 1])
    if not tris:
        return None, 0
    return digital_dash.Quad(corners, uvs, slot, tris, single_sided=True), len(tris)


def _split_poly_by_line(poly: np.ndarray, a: float, b: float, c: float) -> list[np.ndarray]:
    """Split convex polygon along line a*x + b*y = c into 1 or 2 non-empty halves."""
    vals = a * poly[:, 0] + b * poly[:, 1] - c
    if np.all(vals <= 0.0) or np.all(vals >= 0.0):
        return [poly]
    out: list[np.ndarray] = []
    p_lo = _clip_poly_halfplane(poly, a, b, c)
    if len(p_lo) >= 3 and _poly_area_2d(p_lo) > 1e-9:
        out.append(p_lo)
    p_hi = _clip_poly_halfplane(poly, -a, -b, -c)
    if len(p_hi) >= 3 and _poly_area_2d(p_hi) > 1e-9:
        out.append(p_hi)
    return out


def _unique_cutout_lines(
    cutouts: list[tuple[float, float, float, float, float]],
) -> list[tuple[float, float, float]]:
    """Collect deduplicated cutting lines `(a, b, c)` (`a*x + b*y = c`) for all cutouts."""
    lines: list[tuple[float, float, float]] = []

    def add(a: float, b: float, c: float) -> None:
        for ea, eb, ec in lines:
            if abs(ea - a) <= 1e-9 and abs(eb - b) <= 1e-9 and abs(ec - c) <= 1e-9:
                return
        lines.append((a, b, c))

    for y_lo, y_hi, s_slope, s_lo, s_hi in cutouts:
        add(0.0, 1.0, y_lo)
        add(0.0, 1.0, y_hi)
        add(1.0, s_slope, s_lo)
        add(1.0, s_slope, s_hi)
    return lines


def _slice_tris_into_cutouts(
    section,
    orig_xy: np.ndarray,
    orig_verts: np.ndarray,
    chosen: np.ndarray,
    cutouts: list[tuple[float, float, float, float, float]],
) -> tuple[list[np.ndarray], list[list[np.ndarray]], list[float]] | None:
    """Per-triangle 5D barycentric full-line-arrangement slicer with zero T-junctions.

    Each cutout is `(y_lo, y_hi, s_slope, s_lo, s_hi)` covering `y in [y_lo, y_hi]` and
    `x + s_slope * y in [s_lo, s_hi]`. Cutouts must be pairwise disjoint.
    Returns `None` if any non-zero-3D-area face is UV-degenerate (avoiding both dropped
    surface area and unmatched T-junctions along shared edges).
    """
    lines = _unique_cutout_lines(cutouts)
    comp_polys: list[np.ndarray] = []
    cut_polys: list[list[np.ndarray]] = [[] for _ in cutouts]
    cut_areas = [0.0 for _ in cutouts]
    for tri in chosen:
        v_idx = np.searchsorted(orig_verts, tri)
        xy_tri = orig_xy[v_idx]
        p3_tri = np.asarray([section.lod0_vertices[int(vi)].position for vi in tri], dtype=float)
        tri5 = np.hstack((xy_tri, p3_tri))
        if _poly_area_2d(xy_tri) <= 1e-9:
            if _tri_area_3d(p3_tri) <= 1e-12:
                continue
            return None
        polys = [tri5]
        for a, b, c in lines:
            nxt: list[np.ndarray] = []
            for p in polys:
                nxt.extend(_split_poly_by_line(p, a, b, c))
            polys = nxt
        for p in polys:
            area = _poly_area_2d(p)
            if len(p) < 3 or area <= 1e-9:
                continue
            cx = float(p[:, 0].mean())
            cy = float(p[:, 1].mean())
            hit = -1
            for k, (ylo, yhi, slope, slo, shi) in enumerate(cutouts):
                sv = cx + slope * cy
                if ylo <= cy <= yhi and slo <= sv <= shi:
                    hit = k
                    break
            if hit >= 0:
                cut_polys[hit].append(p)
                cut_areas[hit] += area
            else:
                comp_polys.append(p)
    return comp_polys, cut_polys, cut_areas


def _pt_tri_dist2_2d(px: float, py: float, tri: np.ndarray) -> float:
    """Exact squared Euclidean distance from 2D point `(px, py)` to closed triangle `tri` `(3, 2)`."""
    a, b, c = tri[0], tri[1], tri[2]
    c0 = (b[0] - a[0]) * (py - a[1]) - (b[1] - a[1]) * (px - a[0])
    c1 = (c[0] - b[0]) * (py - b[1]) - (c[1] - b[1]) * (px - b[0])
    c2 = (a[0] - c[0]) * (py - c[1]) - (a[1] - c[1]) * (px - c[0])
    if (c0 >= 0.0 and c1 >= 0.0 and c2 >= 0.0) or (c0 <= 0.0 and c1 <= 0.0 and c2 <= 0.0):
        return 0.0
    best = math.inf
    for u, v in ((a, b), (b, c), (c, a)):
        dx, dy = float(v[0] - u[0]), float(v[1] - u[1])
        l2 = dx * dx + dy * dy
        t = 0.0 if l2 <= 1e-18 else max(0.0, min(1.0, ((px - float(u[0])) * dx + (py - float(u[1])) * dy) / l2))
        qx, qy = float(u[0]) + t * dx, float(u[1]) + t * dy
        best = min(best, (px - qx) ** 2 + (py - qy) ** 2)
    return best


def _tris_intersecting_disk(xy_tris: np.ndarray, piv_x: float, piv_y: float, radius: float) -> np.ndarray:
    """Boolean mask of 2D triangles `(N, 3, 2)` intersecting closed disk `(piv_x, piv_y, radius)`."""
    r2 = radius * radius
    return np.array([_pt_tri_dist2_2d(piv_x, piv_y, tri) <= r2 for tri in xy_tris], dtype=bool)


def _boxes_disjoint(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 0.0
) -> bool:
    """True when 2D AABBs `a` and `b` are separated by at least `pad` along X or Y."""
    return a[2] + pad <= b[0] or a[0] >= b[2] + pad or a[3] + pad <= b[1] or a[1] >= b[3] + pad


def _box_clear_of_annulus(
    box: tuple[float, float, float, float],
    piv_x: float,
    piv_y: float,
    r_min: float,
    r_max: float,
    pad: float = 0.0,
) -> bool:
    """True when AABB `box` lies strictly outside circular annulus `[r_min - pad, r_max + pad]`."""
    x0, y0, x1, y1 = box
    # Check strictly outside outer disk (point-to-AABB distance >= r_max + pad).
    dx = max(x0 - piv_x, 0.0, piv_x - x1)
    dy = max(y0 - piv_y, 0.0, piv_y - y1)
    if math.hypot(dx, dy) >= r_max + pad:
        return True
    # Check strictly inside hollow center ring (farthest AABB corner <= r_min - pad).
    if r_min - pad <= 0.0:
        return False
    far = max(math.hypot(cx - piv_x, cy - piv_y) for cx in (x0, x1) for cy in (y0, y1))
    return far <= r_min - pad


def _clamped_bc3_crop(
    lo_n: np.ndarray, hi_n: np.ndarray, scale: float
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]] | None:
    """Return `(crop_s, render_s, box_n)` with BC3-aligned `crop_s` and Canvas-clamped `render_s`.

    When the island lies at least 1 scaled texel inside `[0, _PAGE]`, `render_s == crop_s`
    (identical to un-clamped BC3 crops). When an island touches the 1280x720 Canvas boundary
    (e.g. `FER_488Pista_19`), `render_s` clamps to `[0, _PAGE * scale]` and `_pad_clamped_rgb`
    edge-repeats the exterior border matching DX11 `CLAMP` addressing.
    """
    ox = (math.floor(float(lo_n[0] * scale) - 1.0) // 4) * 4
    oy = (math.floor(float(lo_n[1] * scale) - 1.0) // 4) * 4
    x_end = ((math.ceil(float(hi_n[0] * scale) + 1.0) + 3) // 4) * 4
    y_end = ((math.ceil(float(hi_n[1] * scale) + 1.0) + 3) // 4) * 4
    max_w, max_h = int(_PAGE[0] * scale), int(_PAGE[1] * scale)
    rx0, ry0 = max(0, ox), max(0, oy)
    rx1, ry1 = min(max_w, x_end), min(max_h, y_end)
    if rx1 <= rx0 or ry1 <= ry0:
        return None
    step = round(1.0 / scale)
    box_n = (rx0 * step, ry0 * step, rx1 * step, ry1 * step)
    return (ox, oy, x_end, y_end), (rx0, ry0, rx1, ry1), box_n


def _pad_clamped_rgb(
    rgb: np.ndarray, crop_s: tuple[int, int, int, int], render_s: tuple[int, int, int, int]
) -> np.ndarray:
    """Edge-pad `rgb` rendered on `render_s` out to BC3-aligned `crop_s` (no-op when equal)."""
    if crop_s == render_s:
        return rgb
    ox, oy, x_end, y_end = crop_s
    rx0, ry0, rx1, ry1 = render_s
    return np.pad(rgb, ((ry0 - oy, y_end - ry1), (rx0 - ox, x_end - rx1), (0, 0)), mode="edge")


def _wrapped_bc3_tiles(
    lo_n: np.ndarray, hi_n: np.ndarray, scale: float, *, atlas_w: int = _SIZE, atlas_h: int = _SIZE
) -> (
    tuple[
        tuple[int, int, int, int],
        list[tuple[int, int, tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]]],
    ]
    | None
):
    """Split an out-of-bounds BC3 crop modulo `(_PAGE * scale)` matching DX11 `g_samplerLinearWrap` (#935).

    Returns `(crop_s, tiles)` where each tile is `(kx, ky, dst_s, src_s, box_n)` with `src_s`
    strictly inside `[0, _PAGE * scale]` and `(0, 0)` present, or `None` if oversized/invalid.
    """
    if not (np.isfinite(lo_n).all() and np.isfinite(hi_n).all()):
        return None
    ox = (math.floor(float(lo_n[0] * scale) - 1.0) // 4) * 4
    oy = (math.floor(float(lo_n[1] * scale) - 1.0) // 4) * 4
    x_end = ((math.ceil(float(hi_n[0] * scale) + 1.0) + 3) // 4) * 4
    y_end = ((math.ceil(float(hi_n[1] * scale) + 1.0) + 3) // 4) * 4
    tw, th = x_end - ox, y_end - oy
    if tw <= 0 or th <= 0 or tw > atlas_w or th > atlas_h:
        return None
    pw_s, ph_s = int(_PAGE[0] * scale), int(_PAGE[1] * scale)
    step = round(1.0 / scale)
    tiles: list[tuple[int, int, tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]]] = []
    has_primary = False
    for ky in range(oy // ph_s, (y_end - 1) // ph_s + 1):
        dy0, dy1 = max(oy, ky * ph_s), min(y_end, (ky + 1) * ph_s)
        sy0, sy1 = dy0 - ky * ph_s, dy1 - ky * ph_s
        for kx in range(ox // pw_s, (x_end - 1) // pw_s + 1):
            dx0, dx1 = max(ox, kx * pw_s), min(x_end, (kx + 1) * pw_s)
            sx0, sx1 = dx0 - kx * pw_s, dx1 - kx * pw_s
            if kx == 0 and ky == 0:
                has_primary = True
            box_n = (sx0 * step, sy0 * step, sx1 * step, sy1 * step)
            tiles.append((kx, ky, (dx0, dy0, dx1, dy1), (sx0, sy0, sx1, sy1), box_n))
    return ((ox, oy, x_end, y_end), tiles) if has_primary else None


def _locate_island(sections, isl) -> tuple[int, int] | None:
    for si, section in enumerate(sections):
        if section.name != isl.section:
            continue
        for ui, sub in enumerate(section.subsections):
            if getattr(sub, "_source_sub", sub) is isl.subsection:
                return si, ui
    return None


def _strip_moved_faces(sections, removed: dict[tuple[int, int], np.ndarray]) -> None:
    by_section: dict[int, list[tuple[int, np.ndarray]]] = {}
    for (si, ui), mask in removed.items():
        by_section.setdefault(si, []).append((ui, mask))
    for si, items in by_section.items():
        updated = copy.copy(sections[si])
        subs = list(updated.subsections)
        for ui, mask in sorted(items, reverse=True):
            sub = subs[ui]
            visible = np.asarray(sub.indices).reshape(-1, 3)
            rest = visible[~mask]
            subs[ui : ui + 1] = [replace(sub, indices=rest.ravel().tolist())] if rest.size else []
        updated.subsections = subs
        sections[si] = updated


@dataclass(frozen=True)
class _BackingSlab:
    origins: np.ndarray  # (5, 3) inward plane points: 3 eye-edge planes + front + back
    normals: np.ndarray  # (5, 3) unit inward plane normals
    bmin: np.ndarray  # (3,) world-space AABB min
    bmax: np.ndarray  # (3,) world-space AABB max
    quad_normal: np.ndarray  # (3,) unit area-weighted quad normal toward eye


def _backing_camera_eyes(eye_or_fit, vo3d_data: bytes | None) -> tuple[np.ndarray, tuple[np.ndarray, ...]] | None:
    """Resolve rest cockpit eye plus host camera-envelope eyes (VO3D p542 speed advance, p583 right look)."""
    if hasattr(eye_or_fit, "eye") or hasattr(eye_or_fit, "camera"):
        raw_eye = getattr(eye_or_fit, "camera", None) or getattr(eye_or_fit, "eye", None)
        fit_eye = getattr(eye_or_fit, "eye", None) if getattr(eye_or_fit, "camera", None) else None
    else:
        raw_eye = eye_or_fit
        fit_eye = None
    if raw_eye is None or len(raw_eye) != 3:
        return None
    eye = np.asarray(raw_eye, dtype=np.float64)
    if not np.all(np.isfinite(eye)):
        return None
    extras: list[np.ndarray] = []
    if fit_eye is not None and len(fit_eye) == 3:
        fe = np.asarray(fit_eye, dtype=np.float64)
        if np.all(np.isfinite(fe)) and float(np.linalg.norm(fe - eye)) > _BACKING_F32_TOL:
            extras.append(fe)
    if vo3d_data is not None:
        from dsfforza.formats.vo3d import VO3D

        try:
            v = VO3D.parse(vo3d_data)
            p542 = float(v.get(542) or 0.0)
            p583 = float(v.get(583) or 0.0)
        except (ValueError, KeyError, TypeError, struct.error):
            p542 = p583 = 0.0
        for advance in (p542, p583):
            if advance > 0.0:
                # Forza forward is -Z (DSF +Z); see cockpit/visibility.py:cull_offsets.
                extras.append(eye + np.array((0.0, 0.0, -advance), dtype=np.float64))
    return eye, tuple(extras)


def _tri_max_cos_view(d0: np.ndarray, d1: np.ndarray, d2: np.ndarray, dn: np.ndarray, ek: np.ndarray) -> float:
    """Exact upper bound on dn · (ek - p) / |ek - p| for p in triangle (d0, d1, d2)
    expanded by _DSF_QUANT_PAIR in-plane (accounting for int16 display vertex rounding)."""
    h = float(np.dot(dn, ek - d0))
    if h <= _BACKING_F32_TOL:
        return 0.0
    foot = ek - h * dn
    # Inside-triangle test in the plane of (d0, d1, d2): if `foot` is inside, max cos = 1.0.
    s0 = float(np.dot(np.cross(d1 - d0, foot - d0), dn))
    s1 = float(np.dot(np.cross(d2 - d1, foot - d1), dn))
    s2 = float(np.dot(np.cross(d0 - d2, foot - d2), dn))
    if (s0 >= 0.0 and s1 >= 0.0 and s2 >= 0.0) or (s0 <= 0.0 and s1 <= 0.0 and s2 <= 0.0):
        return 1.0
    min_d = float("inf")
    for va, vb in ((d0, d1), (d1, d2), (d2, d0)):
        ab = vb - va
        ab2 = float(np.dot(ab, ab))
        t = 0.0 if ab2 <= _BACKING_MIN_AREA_M2 else max(0.0, min(1.0, float(np.dot(foot - va, ab)) / ab2))
        d = float(np.linalg.norm(foot - (va + t * ab)))
        min_d = min(min_d, d)
    return h / math.hypot(h, max(0.0, min_d - _DSF_QUANT_PAIR))


def _slab_extra_pad(
    verts: tuple[np.ndarray, ...],
    dn: np.ndarray,
    inward: np.ndarray,
    eye: np.ndarray,
    extra_eyes: tuple[np.ndarray, ...],
    z_n_req: float,
    floor: float = 0.0,
) -> float:
    pad = floor
    for ek in extra_eyes:
        for dv in verts:
            h = float(np.dot(dn, ek - dv))
            if h <= _BACKING_F32_TOL:
                continue
            ray = dv - ek
            rl = float(np.linalg.norm(ray))
            if rl > _BACKING_F32_TOL:
                cos_ek = h / rl
                d_ray = min(
                    z_n_req / max(cos_ek, _F32_EPS), _BACKING_SAFE_DEPTH + _DSF_QUANT_PAIR / max(cos_ek, _F32_EPS)
                )
                p_back = dv + (d_ray / rl) * ray
                pad = max(pad, -float(np.dot(p_back - eye, inward)))
    return pad


def _slab_bevel_planes(
    corners: tuple[np.ndarray, np.ndarray, np.ndarray],
    dn: np.ndarray,
    side_normals: list[np.ndarray],
    side_pads: list[float],
    eye: np.ndarray,
    extra_eyes: tuple[np.ndarray, ...],
    z_n_req: float,
) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Corner bevel planes whenever an offset corner miter exceeds the right-angle miter sqrt(2)*pad:
    - both adjacent edges expanded: angle < 90 deg (dot(sn_prev, sn_next) < 0)
    - one adjacent edge expanded:   angle < 45 deg (dot(sn_prev, sn_next) < -sqrt(1/2))
    Clamps unbounded spikes on sliver display triangles (e.g. POR_911TurboS_14) to <= pad while
    preserving the full Minkowski quantization + camera radius around every display vertex."""
    bevel_origins: list[np.ndarray] = []
    bevel_normals: list[np.ndarray] = []
    for k in range(3):
        prev_i = (k - 1) % 3
        p_prev, p_next = side_pads[prev_i], side_pads[k]
        if p_prev <= 0.0 and p_next <= 0.0:
            continue
        sn_prev, sn_next = side_normals[prev_i], side_normals[k]
        limit = 0.0 if (p_prev > 0.0 and p_next > 0.0) else -_BACKING_FACE_COS_MIN
        if float(np.dot(sn_prev, sn_next)) >= limit:
            continue
        b = sn_prev + sn_next
        bl = float(np.linalg.norm(b))
        if bl <= _BACKING_MIN_AREA_M2:
            continue
        b /= bl
        b_pad = _slab_extra_pad((corners[k],), dn, b, eye, extra_eyes, z_n_req, floor=max(p_prev, p_next))
        bevel_origins.append(eye - b_pad * b)
        bevel_normals.append(b)
    return bevel_origins, bevel_normals


def _tri_backing_slab(
    d0: np.ndarray,
    d1: np.ndarray,
    d2: np.ndarray,
    eye: np.ndarray,
    quad_normal: np.ndarray,
    extra_eyes: tuple[np.ndarray, ...] = (),
    expand_edges: tuple[bool, bool, bool] = (True, True, True),
) -> _BackingSlab | None:
    dn = np.cross(d1 - d0, d2 - d0)
    dl = float(np.linalg.norm(dn))
    if dl <= _BACKING_MIN_AREA_M2:
        return None
    dn /= dl
    to_eye = eye - (d0 + d1 + d2) / 3.0
    eye_dist = float(np.linalg.norm(to_eye))
    if eye_dist <= _BACKING_F32_TOL:
        return None
    cos_view = float(np.dot(dn, to_eye / eye_dist))
    if cos_view < 0.0:
        dn = -dn
        cos_view = -cos_view
        d1, d2 = d2, d1
        expand_edges = (expand_edges[2], expand_edges[1], expand_edges[0])
    if cos_view <= _F32_EPS:
        return None
    front_eyes = [ek for ek in (eye, *extra_eyes) if float(np.dot(dn, ek - d0)) > _BACKING_F32_TOL]
    if not front_eyes:
        return None
    cos_max = max(_tri_max_cos_view(d0, d1, d2, dn, ek) for ek in front_eyes)
    # Exact normal-plane depth guaranteeing quantized ray depth >= SHEET_SAFE_DEPTH from every
    # eye in `front_eyes` under worst-case opposing int16 rounding (_DSF_QUANT_PAIR along `dn`
    # is NOT shrunk by cos_max): z_n_unquantized - _DSF_QUANT_PAIR >= SHEET_SAFE_DEPTH * cos_max.
    z_n_req = _BACKING_SAFE_DEPTH * cos_max + _DSF_QUANT_PAIR
    d_ray_eye = z_n_req / max(cos_view, _F32_EPS)
    # Worst-case opposing int16 quantization drift across a frustum side plane pivoting at `eye`:
    # display edge vertex moves <= Q_HALF (amplified by 1 + D/L at depth D), backing vertex <= Q_HALF.
    q_side_pad = _DSF_QUANT_PAIR * (1.0 + d_ray_eye / (2.0 * eye_dist))
    side_origins = []
    side_normals = []
    side_pads = []
    max_pad = q_side_pad
    for (va, vb, opp), expand in zip(((d0, d1, d2), (d1, d2, d0), (d2, d0, d1)), expand_edges, strict=True):
        sn = np.cross(vb - eye, va - eye)
        if float(np.dot(sn, opp - eye)) < 0.0:
            sn = -sn
        nl = float(np.linalg.norm(sn))
        if nl <= _BACKING_MIN_AREA_M2:
            return None
        sn /= nl
        pad = q_side_pad + _slab_extra_pad((va, vb), dn, sn, eye, extra_eyes, z_n_req) if expand else 0.0
        max_pad = max(max_pad, pad)
        side_origins.append(eye - pad * sn)
        side_normals.append(sn)
        side_pads.append(pad)
    bevel_origins, bevel_normals = _slab_bevel_planes(
        (d0, d1, d2), dn, side_normals, side_pads, eye, extra_eyes, z_n_req
    )
    o_front = d0 + _BACKING_F32_TOL * dn
    o_back = d0 - z_n_req * dn
    origins = np.array((*side_origins, *bevel_origins, o_front, o_back), dtype=np.float64)
    normals = np.array((*side_normals, *bevel_normals, -dn, dn), dtype=np.float64)
    bmin, bmax = _slab_exact_aabb(origins, normals, (d0, d1, d2), max_pad + _DSF_QUANT_PAIR)
    return _BackingSlab(origins, normals, bmin, bmax, quad_normal)


def _slab_exact_aabb(
    origins: np.ndarray,
    normals: np.ndarray,
    fallback_pts: tuple[np.ndarray, ...],
    fallback_pad: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Exact conservative AABB of the expanded slab polyhedron
    {x : normals @ (x - origins) >= -_BACKING_F32_TOL} via exact 3-plane vertex intersections
    on the front and back planes (<= 30 3x3 Cramer solves; exact at any steep tilt angle)."""
    m = len(normals)
    n_side = m - 2
    rhs = (origins * normals).sum(axis=1) - _BACKING_F32_TOL
    verts: list[np.ndarray] = []
    for fb in (m - 2, m - 1):
        n2, r2 = normals[fb], float(rhs[fb])
        for i in range(n_side):
            n0, r0 = normals[i], float(rhs[i])
            for j in range(i + 1, n_side):
                n1, r1 = normals[j], float(rhs[j])
                c12 = np.cross(n1, n2)
                det = float(np.dot(n0, c12))
                if abs(det) <= _BACKING_MIN_AREA_M2:
                    continue
                x = (r0 * c12 + r1 * np.cross(n2, n0) + r2 * np.cross(n0, n1)) / det
                if np.all(normals @ x >= rhs - _BACKING_F32_TOL):
                    verts.append(x)
    if verts:
        arr = np.asarray(verts, dtype=np.float64)
        return arr.min(axis=0) - _BACKING_F32_TOL, arr.max(axis=0) + _BACKING_F32_TOL
    fb_arr = np.asarray(fallback_pts, dtype=np.float64)
    return fb_arr.min(axis=0) - fallback_pad, fb_arr.max(axis=0) + fallback_pad


def _quad_backing_slabs(quads: list, eye: np.ndarray, extra_eyes: tuple[np.ndarray, ...] = ()) -> list[_BackingSlab]:
    # Detect internal shared edges geometrically across all quads (unwelded multi-segment
    # displays like MAZ_RX8R3_11 duplicate corner vertices across segments and across quads).
    geom = _GeomPointRegistry()
    raw_tris: list[tuple[np.ndarray, np.ndarray, np.ndarray, int, int, int, np.ndarray]] = []
    edge_counts: dict[tuple[int, int], int] = {}
    for quad in quads:
        q_tris = quad.triangles()
        if not q_tris:
            continue
        pts = np.asarray(quad.corners, dtype=np.float64)
        tri3 = pts[np.asarray(q_tris, dtype=np.intp)]
        nsum = np.cross(tri3[:, 1] - tri3[:, 0], tri3[:, 2] - tri3[:, 0]).sum(axis=0)
        nlen = float(np.linalg.norm(nsum))
        if nlen <= _BACKING_MIN_AREA_M2:
            continue
        q_n = nsum / nlen
        if float(np.dot(q_n, eye - pts.mean(axis=0))) < 0.0:
            q_n = -q_n
        gids = [geom.intern(p) for p in pts]
        for i, j, k in q_tris:
            gi, gj, gk = gids[i], gids[j], gids[k]
            if len({gi, gj, gk}) < 3:
                continue
            raw_tris.append((pts[i], pts[j], pts[k], gi, gj, gk, q_n))
            for gu, gv in ((gi, gj), (gj, gk), (gk, gi)):
                ek = (gu, gv) if gu < gv else (gv, gu)
                edge_counts[ek] = edge_counts.get(ek, 0) + 1
    slabs: list[_BackingSlab] = []
    for d0, d1, d2, gi, gj, gk, q_n in raw_tris:
        exp = (
            edge_counts[(gi, gj) if gi < gj else (gj, gi)] == 1,
            edge_counts[(gj, gk) if gj < gk else (gk, gj)] == 1,
            edge_counts[(gk, gi) if gk < gi else (gi, gk)] == 1,
        )
        slab = _tri_backing_slab(d0, d1, d2, eye, q_n, extra_eyes, expand_edges=exp)
        if slab is not None:
            slabs.append(slab)
    return slabs


def _split_bary_poly(
    poly: list[np.ndarray], planes: np.ndarray
) -> tuple[list[list[np.ndarray]], list[np.ndarray] | None]:
    """Partition a convex polygon against a 5-plane slab in barycentric coordinates:
    returns (outside_pieces, inside_piece_or_None). Leaves a miss untouched."""
    eps = _BACKING_CLIP_EPS
    inside = poly
    pieces: list[list[np.ndarray]] = []
    for plane in planes:
        outside: list[np.ndarray] = []
        rest: list[np.ndarray] = []
        for i, end in enumerate(inside):
            start = inside[i - 1]
            a = float(start @ plane)
            b = float(end @ plane)
            if (a < -eps and b > eps) or (b < -eps and a > eps):
                cut = start + (end - start) * (a / (a - b))
                outside.append(cut)
                rest.append(cut)
            if b <= eps:
                outside.append(end)
            if b >= -eps:
                rest.append(end)
        if len(rest) < 3 or not any(float(v @ plane) > eps for v in rest):
            return [poly], None
        if len(outside) >= 3 and any(float(v @ plane) < -eps for v in outside):
            pieces.append(outside)
        inside = rest
    return pieces, inside


def _bary_poly_area(poly: list[np.ndarray], tri_area: float) -> float:
    if len(poly) < 3:
        return 0.0
    acc = 0.0
    n = len(poly)
    for i in range(n):
        u, v = poly[i], poly[(i + 1) % n]
        acc += float(u[0] * v[1] - v[0] * u[1])
    return abs(acc) * tri_area


def _blend_quat_one(quats: np.ndarray, weights: np.ndarray, dtype) -> np.ndarray:
    q_raw = quats.astype(np.float64)
    ref = q_raw[0]
    aligned = [ref]
    for qi in q_raw[1:]:
        aligned.append(-qi if float(np.dot(ref, qi)) < 0.0 else qi)
    blended = weights @ np.asarray(aligned, dtype=np.float64)
    ql = float(np.linalg.norm(blended))
    if ql > _F64_EPS:
        unit = blended / ql
    else:
        rlen = float(np.linalg.norm(ref))
        unit = ref / rlen if rlen > _F64_EPS else ref
    if np.issubdtype(dtype, np.integer):
        scale = float(np.iinfo(dtype).max)
        return np.clip(np.rint(unit * scale), -scale, scale).astype(dtype)
    return unit.astype(dtype)


def _quat_match(q1: np.ndarray, q2: np.ndarray, dtype) -> bool:
    if np.issubdtype(dtype, np.integer):
        return bool(np.array_equal(q1, q2) or np.array_equal(q1, -q2))
    d1 = q1.astype(np.float64)
    d2 = q2.astype(np.float64)
    n1 = float(np.linalg.norm(d1))
    n2 = float(np.linalg.norm(d2))
    if n1 <= _F64_EPS or n2 <= _F64_EPS:
        return bool(np.allclose(d1, d2, atol=_BACKING_F32_TOL))
    return abs(float(np.dot(d1, d2))) / (n1 * n2) >= 1.0 - _BACKING_F32_TOL


class _GeomPointRegistry:
    """Cockpit-wide geometric position registry separating 3D position identity from per-vertex attributes."""

    def __init__(self) -> None:
        self._cell = _BACKING_F32_TOL * 2.0
        self._grid: dict[tuple[int, int, int], list[int]] = {}
        self.pos: list[np.ndarray] = []

    def intern(self, p: np.ndarray) -> int:
        inv = 1.0 / self._cell
        cx, cy, cz = math.floor(p[0] * inv), math.floor(p[1] * inv), math.floor(p[2] * inv)
        tol2 = _BACKING_F32_TOL * _BACKING_F32_TOL
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for gid in self._grid.get((cx + dx, cy + dy, cz + dz), ()):
                        d = self.pos[gid] - p
                        if float(np.dot(d, d)) <= tol2:
                            return gid
        gid = len(self.pos)
        self.pos.append(np.asarray(p, dtype=np.float64).copy())
        self._grid.setdefault((cx, cy, cz), []).append(gid)
        return gid
