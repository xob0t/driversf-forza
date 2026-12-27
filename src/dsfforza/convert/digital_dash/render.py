"""Offline DSF digital-dash state calculation and RT-space preview renderer."""

from __future__ import annotations

import itertools
import math

import numpy as np

from dsfforza.convert import dash_shader
from dsfforza.convert.digital_dash.model import (
    CELL_MARGIN,
    DIGIT_PITCH,
    GEAR,
    KMH_DIGITS,
    KMH_PER_MPH,
    RPM,
    RT_H,
    RT_W,
    SPEED_DIGITS,
    STATIC,
    TACH_DIGITS,
    TACH_PITCH,
    DigitalPlan,
)
from dsfforza.convert.digital_dash.needles import needle_mask


def digi_data(mph: float, rpm: float, gear: int, redline: float, *, rpm_floor: float = 0.0) -> dict:
    """g_fDigiData as FUN_00891670 fills it: (id, comp) -> v offset."""
    rpm = min(max(rpm, rpm_floor), redline)
    out = {RPM: 0.5 * rpm / max(1.0, redline), GEAR: gear / 7.0, (7, 0): 0.5 if gear else 0.0}
    for slots, value in ((SPEED_DIGITS, mph), (KMH_DIGITS, mph * KMH_PER_MPH), (TACH_DIGITS, rpm)):  # km/h: dsfcars.asi
        pitch = TACH_PITCH if slots == TACH_DIGITS else DIGIT_PITCH
        digits = str(int(abs(value) + 0.5))
        for k, slot in enumerate(slots):
            out[slot] = (int(digits[-1 - k]) + 1) * pitch if k < len(digits) else 0.0
    return out


def _sample(tex, u, v):
    """One bilinear wrap fetch, with u and v in texels (centre = n + 0.5)."""
    h, w = tex.shape[:2]
    x, y = np.floor(u - 0.5).astype(int), np.floor(v - 0.5).astype(int)
    fx, fy = (u - 0.5 - x)[..., None], (v - 0.5 - y)[..., None]
    top = (1 - fx) * tex[y % h, x % w] + fx * tex[y % h, (x + 1) % w]
    bottom = (1 - fx) * tex[(y + 1) % h, x % w] + fx * tex[(y + 1) % h, (x + 1) % w]
    return top * (1 - fy) + bottom * fy


def _cell_sample(plan, tex, slot, off, u, v, gradients):
    """Mirror Dashboard2K's screen-space box filter and VS strip bounds."""
    if slot not in plan.filter_cells or np.max(np.sum(gradients**2, axis=1)) <= 1:
        return _sample(tex, u, v)
    width, edge = plan.filter_cells[slot]
    if slot == STATIC:
        left, top, right, bottom = 0, 0, width, edge or plan.height
    else:
        tach = slot in TACH_DIGITS
        start = plan.height // 2 if tach and TACH_DIGITS.index(slot) % 2 else 0
        pitch = (TACH_PITCH if tach else DIGIT_PITCH) * plan.height
        row = start + off * plan.height
        left, right = edge + CELL_MARGIN, edge + width - CELL_MARGIN
        top, bottom = row + CELL_MARGIN, row + pitch - CELL_MARGIN
    total = np.zeros((*u.shape, 4))
    for x, y in itertools.product((np.arange(4) + 0.5) / 4 - 0.5, repeat=2):
        du, dv = x * gradients[0] + y * gradients[1]
        total += _sample(tex, np.clip(u + du, left + 0.5, right - 0.5), np.clip(v + dv, top + 0.5, bottom - 0.5))
    return total / 16


def _axis_coverage(centre, width, lo, hi):
    left = np.maximum(centre - width / 2, lo)
    right = np.minimum(centre + width / 2, hi)
    return (left + right) / 2, np.clip((right - left) / width, 0, 1)


def _live_rgb(plan, slot, tex, texel, rx, ry, weights, extent, rpm: float = 0.0):
    from dsfforza.convert import dash_tracks

    rgb = np.sqrt(np.maximum(texel[..., :3], 0.0))
    last, first = divmod(-slot[0] - 1, dash_tracks.ROW)
    area = None
    if (
        first == last
        and plan.width == dash_shader.HD_SIZE
        and min(extent) > 0
        # First of the four identical taps for Dashboard2K's field(a,60).
        and tex[first // 2 * 4 + 1, first % 2 * 256 + 2 * 60, 3] > 0
    ):
        (left, right, top, bottom), _, _ = plan.layers[first]
        rx, fx = _axis_coverage(rx, extent[0], left, right)
        ry, fy = _axis_coverage(ry, extent[1], top, bottom)
        area = (fx * fy)[..., None]
    for j, ((left, right, top, bottom), (u0, u1, v0, v1), index) in enumerate(
        plan.layers[first : last + 1], start=first
    ):
        hit = (rx >= left) & (rx < right) & (ry >= top) & (ry < bottom)
        if not hit.any():
            continue
        u = u0 + (rx[hit] - left) * (u1 - u0) / (right - left)
        v = v0 + (ry[hit] - top) * (v1 - v0) / (bottom - top)
        colour = _sample(tex, u, v)
        a = colour[:, 3:4]
        row_y = j // 2 * 4 + 1
        col_x = j % 2 * 256
        mode = float(tex[row_y, col_x + 2 * 61, 3]) if plan.width >= dash_shader.SIZE else 0.0
        if 0.25 < mode < 0.75:
            t_lo = round(255.0 * float(tex[row_y, col_x + 2 * 62, 3]))
            t_hi = round(255.0 * float(tex[row_y, col_x + 2 * 63, 3]))
            tach_max = max(1.0, float(t_lo + 256 * t_hi))
            p = min(1.0, max(0.0, rpm / tach_max)) * (dash_tracks.WIPE_LEVELS / 255.0)
            w = np.clip((p - a) * 255.0 + 1.0, 0.0, 1.0)
            rgb[hit] += (np.sqrt(np.maximum(colour[:, :3], 0.0)) - rgb[hit]) * w
        else:
            w = weights[index]
            if mode > 0.75:
                w *= w
            rgb[hit] += w * (np.minimum(colour[:, :3], a) - rgb[hit] * a)
    linear = np.clip(rgb, 0.0, 1.0) ** 2
    if area is not None:
        linear = texel[..., :3] + area * (linear - texel[..., :3])
    texel[..., :3] = linear


def _preview_needle(out, n, value, x0, y0, scale):
    from PIL import Image

    h, w = out.shape[:2]
    deg = n["per_unit"] * value * (1 if n["reverse"] else -1)  # y down: negative is clockwise
    c, sn = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    px, py = n["pivot"]
    poly = []
    for x, y in n["rt"]:
        dx, dy = x - px, -(y - py)
        poly.append(((px + dx * c - dy * sn - x0) * scale, (py - (dx * sn + dy * c) - y0) * scale))
    # Invert the rotated crop's two screen-space axes for Pillow's
    # output -> input transform. The mesh follows whole source texels.
    art = Image.fromarray(n["rgba"])
    origin, right, _, bottom = np.asarray(poly)
    inv = np.diag(art.size) @ np.linalg.inv(np.column_stack((right - origin, bottom - origin)))
    transform = np.column_stack((inv, -inv @ origin))
    layer = np.asarray(art.transform((w, h), Image.Transform.AFFINE, transform.ravel(), Image.Resampling.BILINEAR))
    mask = Image.fromarray(needle_mask(n["rgba"]))
    visible = np.asarray(mask.transform((w, h), Image.Transform.AFFINE, transform.ravel()))
    out[visible] = layer[visible, :3]


def preview(
    plan: DigitalPlan,
    mph: float,
    rpm: float,
    gear: int,
    redline: float,
    window=None,
    scale: float = 1.0,
    label: bool = True,
    flash_ms: float = 0.0,
    rpm_floor: float = 0.0,
):
    """Offline RT-space preview using the native pass's opaque, filtered RGB.
    Supply decoded BC3 bytes in plan.rgba to include compression in comparisons.
    For a packaged vehicle, supply p40 as rpm_floor and p42 as redline."""
    from PIL import Image, ImageDraw

    from dsfforza.convert import forza_materials as fm

    tex = np.frombuffer(plan.rgba, np.uint8).reshape(plan.height, plan.width, 4).astype(np.float32) / 255
    tex[:, :, :3] = fm.srgb_to_linear(tex[:, :, :3])
    rpm = min(max(rpm, rpm_floor), redline)
    weights = [track.opacity(rpm, redline, flash_ms) for track in plan.tracks]
    digi = digi_data(mph, rpm, gear, redline)
    pts = [p for q in plan.quads for p in q.rt]
    x0, x1, y0, y1 = window or (
        min(p[0] for p in pts),
        max(p[0] for p in pts),
        min(p[1] for p in pts),
        max(p[1] for p in pts),
    )
    w, h = int((x1 - x0) * scale) + 1, int((y1 - y0) * scale) + 1
    out = np.zeros((h, w, 3), np.uint8)
    gx, gy = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
    for q in plan.quads:
        uvs = np.asarray(q.uvs, np.float16).astype(float)
        off = digi.get(q.slot, 0.0)
        for tri in q.triangles():
            P = [((q.rt[i][0] - x0) * scale, (q.rt[i][1] - y0) * scale) for i in tri]
            (ax, ay), (bx, by), (cx, cy) = P
            d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(d) < 1e-9:
                continue
            bx0, bx1 = int(max(0, min(ax, bx, cx))), int(min(w, max(ax, bx, cx) + 1))
            by0, by1 = int(max(0, min(ay, by, cy))), int(min(h, max(ay, by, cy) + 1))
            if bx1 <= bx0 or by1 <= by0:
                continue
            X, Y = gx[by0:by1, bx0:bx1], gy[by0:by1, bx0:bx1]
            l1 = ((by - cy) * (X - cx) + (cx - bx) * (Y - cy)) / d
            l2 = ((cy - ay) * (X - cx) + (ax - cx) * (Y - cy)) / d
            l3 = 1 - l1 - l2
            m = (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
            if not m.any():
                continue
            l1, l2, l3 = l1[m], l2[m], l3[m]
            # Screen derivatives of the barycentric UV interpolant.
            grad = np.array([[by - cy, cy - ay], [cx - bx, ax - cx]]) @ (uvs[list(tri[:2])] - uvs[tri[2]]) / d
            U = l1 * uvs[tri[0]][0] + l2 * uvs[tri[1]][0] + l3 * uvs[tri[2]][0]
            V = l1 * uvs[tri[0]][1] + l2 * uvs[tri[1]][1] + l3 * uvs[tri[2]][1] + off
            gradients = grad[:, :2] * [plan.width, plan.height]
            cell = q.slot if uvs.shape[1] == 2 else None
            texel = _cell_sample(plan, tex, cell, off, U * plan.width, V * plan.height, gradients)
            if uvs.shape[1] == 4:
                scene = [l1 * uvs[tri[0], k] + l2 * uvs[tri[1], k] + l3 * uvs[tri[2], k] for k in (2, 3)]
                span = q.slot if q.slot[0] < 0 else (-(1 + 128 * (len(plan.layers) - 1)), 0)
                extent = np.linalg.norm(grad[:, 2:], axis=0)
                _live_rgb(plan, span, tex, texel, scene[0] + RT_W / 2, scene[1] + RT_H / 2, weights, extent, rpm)
            region = out[by0:by1, bx0:bx1]
            region[m] = np.rint(255 * fm.linear_to_srgb(texel[..., :3])).astype(np.uint8)
    for n in plan.needles:  # turned as the engine turns them (clockwise unless reverse)
        _preview_needle(out, n, rpm if n["family"] == "tach" else mph, x0, y0, scale)
    img = Image.fromarray(out)
    if label:
        ImageDraw.Draw(img).text((4, 4), f"{mph:.0f} mph {rpm:.0f} rpm gear {gear}", fill=(255, 255, 0))
    return img
