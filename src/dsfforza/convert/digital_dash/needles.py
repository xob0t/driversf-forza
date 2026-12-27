"""Turning needle detection, sweep fitting, silhouette meshing, and pivot-frame projection."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.convert.digital_dash.model import (
    KMH_PER_MPH,
    NEEDLE_ASPECT,
    NEEDLE_LIFT,
    NEEDLE_METERS,
    NEEDLE_SAMPLES,
    RPM_METERS,
    RT_H,
    RT_W,
    SCALE,
    run_outline,
    zipper,
)
from dsfforza.convert.digital_dash.scene import _rest_state, _subtree


def needle_mask(image):
    """The opaque _Dials shader needs a binary silhouette (research/cockpit.md, #1203).
    A unit texel of coverage a loses area a when empty, 1-a when filled.
    Minimise mismatched area: fill at a >= 1/2, i.e. 128..255 in RGBA8."""
    return image[..., 3] >= 128


def needle_geometry(image):
    """UVs and double-sided triangle indices over the covered source texels.
    Both callers reject empty masks before removing the sprite from its scene."""
    h, w = image.shape[:2]
    mask = np.pad(needle_mask(image), ((0, 0), (1, 1)))
    edges = mask[:, 1:] != mask[:, :-1]
    # Coalesce identical consecutive rows, including empty gaps.
    starts = np.r_[0, np.flatnonzero(np.any(edges[1:] != edges[:-1], axis=1)) + 1, h]
    rows = [np.flatnonzero(edges[y]).reshape(-1, 2).tolist() for y in starts[:-1]]
    points, indices = {}, []
    for i, runs in enumerate(rows):
        for run in runs:
            top, bottom = run_outline(rows, i, run)
            ids = []
            for y, chain in ((starts[i], top), (starts[i + 1], bottom)):
                for x in chain:
                    key = (x, int(y))
                    ids.append(points.setdefault(key, len(points)))
            for a, b, c in zipper(top, bottom):
                indices.extend((ids[a], ids[b], ids[c], ids[a], ids[c], ids[b]))

    return np.asarray(list(points), dtype=float).reshape(-1, 2) / (w, h), indices


def _turning(dash) -> dict:
    """Elements an rpm or speed meter turns: {element: family} for those with a
    rotation track on the meter's PROGRESS slide."""
    from dsfforza.convert import dash_scene as ds

    out = {}
    for key, family in NEEDLE_METERS.items():
        c = dash.bound(key)
        for s in dash.slides.get(c, []) if c is not None else []:
            if s["name"].upper() != "PROGRESS":
                continue
            for en in s["entries"]:
                for on, ti in en["tracks"]:
                    name = ds.HP.get(dash.bgf["tracks"][ti]["prop"] & 0xFFFFFF, "")
                    if on and name.startswith("rotation"):
                        out.setdefault(en["elem"], family)
    return out


def _pose(dash, element: int):
    """(2 x 2 A, t) of the first quad drawn in an element's subtree: world = local @ A + t."""
    sub = _subtree(dash, element)
    for d in dash.drawables():
        if d[-2] in sub and d[0] in ("quad", "mesh"):
            m = d[1]
            return m[:2, :2].copy(), m[3, :2].copy()
    return None


def _set_meter(dash, family: str, value: float, tach_max: float, speed_max: float) -> None:
    if family == "tach":
        for key in RPM_METERS:
            if dash.bound(key) is not None:
                dash.progress(key, value / tach_max)
    else:
        dash.progress("METER_SPEED", value / speed_max)


def gauge_scale(family: str, per_unit: float, top: float, units: str) -> tuple[float, float]:
    """(degrees per gauge unit, top in gauge units) for a needle fitted in the scene's
    units. DSF's gauges count rpm and mph (cockpit.geometry.GAUGE_UNITS: gauge 2's input
    is mph x 0.0125, FUN_00891670), so a speed needle on a km/h scene (speed_units) turns
    KMH_PER_MPH times as far per mph as per km/h, and its top in mph is the km/h top over
    KMH_PER_MPH. The sweep over the face (per_unit x top) stays the scene's."""
    if family == "speed" and units == "kmh":
        return per_unit * KMH_PER_MPH, top / KMH_PER_MPH
    return per_unit, top


def _fit_needle_turn(pose0, poses, values, top: float):
    """Fit pivot (RT pixels) and linear turn rate/rest angle from sampled needle poses."""

    def turn(p, q):
        r = np.linalg.solve(p[0], q[0])  # local rotation from pose p to pose q
        return math.atan2(r[0, 1], r[0, 0])

    # the world point the rest and the full-scale pose both hold (scene units, y up)
    A = np.linalg.solve(pose0[0], poses[-1][0])
    t = poses[-1][1] - pose0[1] @ A
    try:
        fixed = np.linalg.solve(np.eye(2) - A.T, t)
    except np.linalg.LinAlgError:
        return None
    pivot = (fixed[0] + RT_W / 2, RT_H / 2 - fixed[1])  # render-target pixels
    # Angles from the rest pose, unwrapped step by step; DSF's needle is linear, so
    # fit unweighted OLS angle = rest + rate x value over the full 0..top range
    # (matching cockpit.geometry.calibrate_gauge).
    angles, last = [], 0.0
    for q in poses:
        a_ = turn(pose0, q)
        while a_ - last > math.pi:
            a_ -= 2 * math.pi
        while a_ - last < -math.pi:
            a_ += 2 * math.pi
        angles.append(a_)
        last = a_
    rate, rest = np.polyfit(np.array([0.0, *values]), np.array([0.0, *angles]), 1)
    return pivot, rate, rest, rate * top


def _needle_pivot(patch, pivot):
    """Return the frontmost triangle and pivot point, without extrapolation."""
    from fractions import Fraction

    def point(k, weights):
        a, b, c = patch.points[k]
        u, v, w = weights
        return tuple(u * a[i] + v * b[i] + w * c[i] for i in range(3))

    hit = patch._locate(*pivot)
    if hit is None:
        return None
    if min(hit[1:]) >= 0:
        return hit[0], point(hit[0], hit[1:])

    # Rounded barycentrics can miss both sides of a shared edge and the
    # smallest miss may be on the wrong side. Recheck every candidate at
    # the represented RT coordinates without widening the footprint.
    x, y = (Fraction(float(q)) for q in pivot)
    best, depth = None, -math.inf
    for k, ax, ay, bx, by, cx, cy, _, _, xlo, xhi, ylo, yhi in patch._tri_meta():
        if not (xlo <= pivot[0] <= xhi and ylo <= pivot[1] <= yhi):
            continue
        a, b, c = [(Fraction(float(u)) - x, Fraction(float(v)) - y) for u, v in ((ax, ay), (bx, by), (cx, cy))]
        areas = [u[0] * v[1] - u[1] * v[0] for u, v in ((b, c), (c, a), (a, b))]
        total = sum(areas)
        if not total or min(areas) < 0 < max(areas):
            continue
        p = point(k, [float(area / total) for area in areas])
        z = np.dot(p, patch.towards_eye)
        if z > depth:
            best, depth = (k, p), z
    return best


def _needle_frame(patch, pivot, rt):
    """Extend the pivot triangle's RT-to-3D map over one rigid sweep plane.

    The pivot is the only point fixed throughout the sweep. Other faces
    under a moving crop can be recessed or absent (Omni, Aventador, #1203).
    Project displacements perpendicular to DSF's existing rotation axis.
    """
    hit = _needle_pivot(patch, pivot)
    if hit is None:  # no UV triangle with a usable area
        return None
    k, pivot3d = hit
    xy = np.array([patch.rt(uv) for uv in patch.uv0[k]])
    xyz = np.array(patch.points[k])
    normal = np.asarray(patch.towards_eye)
    edges = xyz[1:] - xyz[0]
    # The projected triangle needs two independent directions perpendicular
    # to the axis. Reject a collapsed face or an edge-on face.
    if np.linalg.matrix_rank(np.vstack((edges, normal))) < 3:
        return None
    try:
        basis = np.linalg.solve(xy[1:] - xy[0], edges)
    except np.linalg.LinAlgError:
        return None
    offset = (np.asarray(rt) - pivot) @ basis
    offset -= (offset @ normal)[:, None] * normal
    return pivot3d, (pivot3d + normal * NEEDLE_LIFT + offset).tolist()


def _needle_candidate(dash, elem_set: set[int], view):
    """Render `elem_set` cropped and return `(nbox, img, aspect)` if valid, else `None`."""
    from dsfforza.convert import dash_scene as ds

    nbox, img = ds.render_cropped(dash, RT_W * SCALE, keep=lambda i, ks=elem_set: i in ks, view=view, threshold=0.0)
    if nbox is None or img is None:
        return None
    alpha = img[..., 3] / 255.0
    ys, xs = np.nonzero(alpha > 0.3)
    if len(xs) < 6 or not needle_mask(img).any():
        return None
    pts = np.stack([xs + nbox[0], ys + nbox[2]], 1).astype(np.float64) / SCALE + (view[0], view[2])
    centre = pts.mean(0)
    _, vecs = np.linalg.eigh(np.cov((pts - centre).T))
    major, minor = vecs[:, 1], vecs[:, 0]
    a = (pts - centre) @ major
    b = (pts - centre) @ minor
    aspect = float((a.max() - a.min()) / max(1.0, b.max() - b.min()))
    return nbox, img, aspect


def _select_needle_tree(dash, element: int, view):
    """Return `(nbox, img, removed_elements, pose_element)` for a turning element, or `None`.

    Whole-subtree needles (aspect >= NEEDLE_ASPECT) extract the full subtree unchanged.
    Multi-child turning groups whose combined aspect is lowered by a round hub (e.g.
    fh1/VIP_Viper_13's Pivot -> Needle [8.78] + Hub [1.00]) check per-child-model aspect
    and extract only the needle child model(s) onto _Dials, leaving non-needle children
    (Hub) on the display so foreground layers in front of the hub remain visible.
    """
    keep_tree = _subtree(dash, element)
    cand = _needle_candidate(dash, keep_tree, view)
    if cand is None:
        return None
    nbox, img, aspect = cand
    if aspect >= NEEDLE_ASPECT:
        return nbox, img, keep_tree, element

    models = [
        m
        for m in sorted(keep_tree)
        if m != element and dash.E[m].type == 1 and (obj := dash.objs.get(dash.E[m].id)) is not None and obj.type == 4
    ]
    if len(models) <= 1:
        return None  # a cover or mask turning over a bar, not a needle
    passing = []
    for m in models:
        mcand = _needle_candidate(dash, {m}, view)
        if mcand is not None and mcand[2] >= NEEDLE_ASPECT:
            passing.append((m, mcand))
    if not passing:
        return None
    if len(passing) == 1:
        m0, (nbox, img, _) = passing[0]
        return nbox, img, _subtree(dash, m0) | {element}, m0
    sub_tree = {x for m, _ in passing for x in _subtree(dash, m)}
    combined = _needle_candidate(dash, sub_tree, view)
    if combined is None or combined[2] < NEEDLE_ASPECT:
        return None
    return combined[0], combined[1], sub_tree | {element}, passing[0][0]


def _needles(dash, view, patches, tach_max: float, top_rpm: float) -> tuple[list, set]:
    """Needles the scene turns with rpm or speed, as DSF needles: artwork mapped
    over the needle's rest pose, turned by the engine (gauge id 1 or 2) about the pivot
    the scene turns it about, at the scene's degrees per rpm or speed unit (mph or km/h:
    build_plan turns them into the gauge's, gauge_scale). Returns ([needle dicts], the
    elements they are made of)."""
    # Forza's CDigitalGauge (FM4 0x824f4904) reads LONG_MAX_SPEED (SPEED_MAX) directly
    # from the Anark scene with no default; all 8 turning speed needles define it.
    speed_max = dash.number("SPEED_MAX")
    found, elements = [], set()
    for element, family in _turning(dash).items():
        if any(n["family"] == family for n in found) or (family == "speed" and not speed_max):
            continue
        _rest_state(dash, tach_max)
        selected = _select_needle_tree(dash, element, view)
        if selected is None:
            continue
        nbox, img, removed, pose_elem = selected
        top = top_rpm if family == "tach" else speed_max
        pose0 = _pose(dash, pose_elem)
        values = [top * k / NEEDLE_SAMPLES for k in range(1, NEEDLE_SAMPLES + 1)]
        poses = []
        for value in values:
            _set_meter(dash, family, value, tach_max, speed_max)
            poses.append(_pose(dash, pose_elem))
        _rest_state(dash, tach_max)
        if pose0 is None or any(q is None for q in poses):
            continue
        fit = _fit_needle_turn(pose0, poses, values, top)
        if fit is None:
            continue
        pivot, rate, rest, full = fit
        if abs(full) < 1e-3:
            continue
        # PCA above only recognises needles. Keep the complete straight-alpha
        # render, including the hub and antialiasing. render_cropped returns
        # half-open pixel bounds: map the four texel *edges* in TL, TR, BR, BL
        # order, then turn the whole image to the fitted rest (0 rpm / 0 mph).
        c, sn = math.cos(rest), math.sin(rest)
        x0, x1, y0, y1 = nbox
        ends = [(x / SCALE + view[0], y / SCALE + view[2]) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        # render-target y is down: a scene angle r turns (dx, -dy) by r
        ends = [
            np.array(
                (
                    pivot[0] + (e[0] - pivot[0]) * c - (-(e[1] - pivot[1])) * sn,
                    pivot[1] - ((e[0] - pivot[0]) * sn + (-(e[1] - pivot[1])) * c),
                )
            )
            for e in ends
        ]
        # A bounding rectangle can span holes or overlap another display.
        for p in patches:
            if p.contains(*pivot) and (frame := _needle_frame(p, pivot, ends)) is not None:
                break
        else:
            continue
        pivot3d, corners = frame
        # The scene turns counter-clockwise for positive angles (y up); seen on the
        # display the same, so a negative angle is clockwise for the driver.
        found.append(
            {
                "family": family,
                "patch": p,
                "pivot": pivot,  # render-target pixels
                "pivot3d": pivot3d,
                "rt": [tuple(float(c) for c in e) for e in ends],
                "corners": corners,
                "rgba": img,
                "per_unit": float(abs(math.degrees(rate))),  # degrees per rpm or scene speed unit
                "rest_deg": float(math.degrees(rest)),
                "reverse": bool(full > 0),  # counter-clockwise as the driver sees it
                "top": float(top),
            }
        )
        elements |= removed
    return found, elements
