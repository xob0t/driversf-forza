"""DSF glass: the shared glass texture's panel slots, UVs for converted glass, and a lint.

The engine's damage-aware glass techniques (GLOBAL_Glass programs 47 and 50,
GLOBAL_Glass_LOD1 55; research/vehicle-model.md, "Glass") draw

    v' = v + 0.25 * floor(g_v4PerPanelData[s9.byte1].y)

so each glass vertex shows the crack state of the panel record it is bound
to (semantic 9 byte 1): band 0 clean, 1 light cracks, 2 heavy cracks, 3
shattered. In band 3 the texture is mostly holes (blue 0: the pixel shader's
texkill), with a shattered rim around each hole.

The texture (SSIC 00122b77dffa1227, 512 x 1024) is laid out as four panel
slots per band, and vanilla cars map each window over its own slot so the
cracks and the hole line up with the window:

    slot          u            v (band 0)   vanilla use (147, 176, 205, 227, 266)
    windscreen    0.13-0.665   0-0.125      windscreen, u along x, v down the glass
    side_front    0.67-1       0-0.125      front door glass (u along -z), lamp glass
    rear          0.17-0.62    0.125-0.25   rear window (defroster lines in band 0)
    side_rear     0.67-1       0.125-0.25   rear door / quarter glass

`slot_uvs` maps each converted window by its own geometry onto its slot, so state k
looks like a vanilla window in state k. Forza's own window UVs, squashed into the
slots, draw the slot layouts across the window in any crack state (the M5's rear
window in state 3: a hole with a band of shattered glass where the gap between two
hole slots fell).

    uv run dsff glass check <archive> --id N      # lint one converted vehicle
    uv run dsff glass survey <chunk-or-archive>... # state-3 look of every glass panel
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import math
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from dsfforza import REPO
from dsfforza.convert._geom import (
    vec_cross as _cross,
)
from dsfforza.convert._geom import (
    vec_dot as _dot,
)
from dsfforza.convert._geom import (
    vec_sub as _sub,
)
from dsfforza.convert._geom import (
    vec_unit as _unit,
)
from dsfforza.convert.forza_materials import glass_name

# Shared glass materials (SSIC): GLOBAL_Glass, _LOD1 (vanilla exteriors), _LOD5 (interiors).
EXTERIOR_GLASS = {bytes.fromhex("001283369afd1027"), bytes.fromhex("10122b9953b14e2a")}
INTERIOR_GLASS = bytes.fromhex("0012cc8576953429")
GLASS_TEXTURE = bytes.fromhex("00122b77dffa1227")
BAND = 0.25

# Band-0 rectangles (u0, u1, v0, v1). Each covers its slot's band-3 hole
# (windscreen u 0.18-0.64, side_front 0.70-0.97, rear 0.16-0.63,
# side_rear 0.70-0.98) with a rim, like vanilla windows, and stays clear of
# the slot edges so bilinear filtering never reads the neighbour.
SLOTS = {
    "windscreen": (0.135, 0.665, 0.006, 0.122),
    "side_front": (0.672, 0.994, 0.006, 0.122),
    "rear": (0.170, 0.620, 0.128, 0.244),
    "side_rear": (0.672, 0.994, 0.128, 0.244),
}


# Interior glass (GLOBAL_Glass_LOD5): see "interior (cockpit) glass" below.


# --- which slot a converted glass triangle goes to ---------------------------------

LAMP_MATERIALS = ("glass", "lights_glass", "lights_gls_noemit")  # Forza lamp-cover techniques
# Forza's named side-window sections (after glass_name maps lexan* -> glass*).
_SIDE_SECTIONS = frozenset({"glasslf", "glassrf", "glasslm", "glassrm", "glasslr", "glassrr"})


def slot_for(section: str, centroid, normal, material: str | None = None) -> tuple[str, str]:
    """(slot, group) for a glass triangle in DSF car space (+z front, +x left).
    Forza names its glass sections glassF (windscreen), glassR (rear window),
    glassLF/RF (front doors), glassLM/RM, glassLR/RR (rear doors, quarter
    lights), glassT (roof), glassLHL/RHL/LTL/RTL (lamp covers); other
    sections (body, trunk, headlight*, bumper*) hold lamp covers or the odd
    window, which go by position and facing. `material` (the Forza technique)
    marks lamp covers outside the lamp sections (`glass` on a trunk lid; the
    same technique on a glassF section is a windscreen). Race cars name them
    lexan<suffix> (forza_materials.glass_name). `group` names the window the
    triangle belongs to: the triangles of one group share one mapping."""
    n = section.lower()
    key = glass_name(section)  # the name's window; groups keep the section's own name
    side = "l" if centroid[0] > 0 else "r"
    named = {
        "glassf": "windscreen",
        "glassr": "rear",
        "glasslf": "side_front",
        "glassrf": "side_front",
        "glasslm": "side_rear",
        "glassrm": "side_rear",
        "glasslr": "side_rear",
        "glassrr": "side_rear",
        "glasst": "side_front",
    }
    if key in named:
        return named[key], f"{n}/{named[key]}"
    lamp = (
        re.fullmatch(r"glass[lr](hl|tl)", key)
        or "light" in n
        or n.startswith(("bumper", "hood", "mirror"))
        or (material or "").lower() in LAMP_MATERIALS
    )
    if lamp:
        return "side_front", f"{n}/lamp/{side}"
    if abs(normal[2]) >= abs(normal[0]) and abs(normal[2]) >= 0.25 * abs(normal[1]):
        slot = "windscreen" if centroid[2] > 0 else "rear"
        return slot, f"{n}/{slot}"
    if abs(normal[1]) > abs(normal[0]):
        return "side_front", f"{n}/roof"
    slot = "side_front" if centroid[2] > 0 else "side_rear"
    return slot, f"{n}/{slot}/{side}"


class SlotMapper:
    """Planar UVs for converted glass, one frame per window (slot_for group).

    Feed every glass triangle of a section first (`add`, all of them, so the
    damage converter's per-panel calls agree), then `uv(group, point)`.
    The frame: the window's area-weighted normal; u along the car's x
    (windscreen, rear) or -z (side windows, lamps, roof), v down the glass;
    the window's extent in that frame fills the slot rectangle."""

    def __init__(self):
        self._tris: dict[str, list] = defaultdict(list)
        self._slot: dict[str, str] = {}
        self._frames: dict[str, tuple] = {}
        self._normals: dict[str, tuple] = {}

    def classify(self, section: str, pts, material: str | None = None) -> tuple[str, str]:
        p0, p1, p2 = pts
        c = ((p0[0] + p1[0] + p2[0]) / 3.0, (p0[1] + p1[1] + p2[1]) / 3.0, (p0[2] + p1[2] + p2[2]) / 3.0)
        ax, ay, az = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        bx, by, bz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nrm = (ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx)
        return slot_for(section, c, nrm, material)

    def add(self, section: str, pts, material: str | None = None) -> str:
        slot, group = self.classify(section, pts, material)
        self._slot[group] = slot
        self._tris[group].append(pts)
        self._frames.pop(group, None)
        return group

    def _frame(self, group: str):
        if group in self._frames:
            return self._frames[group]
        slot, tris = self._slot[group], self._tris[group]
        nx = ny = nz = 0.0
        for p0, p1, p2 in tris:
            ax, ay, az = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            bx, by, bz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
            cx = ay * bz - az * by
            cy = az * bx - ax * bz
            cz = ax * by - ay * bx
            # Consistent orientation: outward-ish = away from the car's centre line.
            mx = (p0[0] + p1[0] + p2[0]) / 3.0
            my = (p0[1] + p1[1] + p2[1]) / 3.0
            mz = (p0[2] + p1[2] + p2[2]) / 3.0
            if cx * mx + cy * (0.3 * my) + cz * (0.5 * mz) < 0.0:
                nx -= cx
                ny -= cy
                nz -= cz
            else:
                nx += cx
                ny += cy
                nz += cz
        normal = _unit((nx, ny, nz)) or (0.0, 1.0, 0.0)
        along = (1.0, 0.0, 0.0) if slot in ("windscreen", "rear") else (0.0, 0.0, -1.0)
        a_axis = _unit(_sub(along, tuple(normal[i] * _dot(along, normal) for i in range(3))))
        if a_axis is None:  # facing along `along` (a lamp cover facing forward): fall back to x
            along = (1.0, 0.0, 0.0)
            a_axis = _unit(_sub(along, tuple(normal[i] * _dot(along, normal) for i in range(3)))) or (1.0, 0.0, 0.0)
        b_axis = _unit(_cross(normal, a_axis)) or (0.0, -1.0, 0.0)
        down = -b_axis[1] if abs(b_axis[1]) > 0.2 else -b_axis[2]  # flat roofs: v toward the rear
        if down < 0:
            b_axis = (-b_axis[0], -b_axis[1], -b_axis[2])
        a0, a1, a2 = a_axis
        b0, b1, b2 = b_axis
        s0 = t0 = math.inf
        s1 = t1 = -math.inf
        for tri in tris:
            for qx, qy, qz in tri:
                sv = qx * a0 + qy * a1 + qz * a2
                tv = qx * b0 + qy * b1 + qz * b2
                s0 = min(s0, sv)
                s1 = max(s1, sv)
                t0 = min(t0, tv)
                t1 = max(t1, tv)
        frame = (SLOTS[slot], a_axis, b_axis, s0, s1, t0, t1)
        self._frames[group] = frame
        self._normals[group] = normal
        return frame

    def normal(self, group: str) -> tuple:
        """The window's outward (away from the car's centre) unit normal."""
        self._frame(group)
        return self._normals[group]

    def slot(self, group: str) -> str:
        return self._slot[group]

    def uv(self, group: str, point) -> tuple[float, float]:
        (u0, u1, v0, v1), a_axis, b_axis, s0, s1, t0, t1 = self._frame(group)
        s, t = _dot(point, a_axis), _dot(point, b_axis)
        fs = (s - s0) / (s1 - s0) if s1 - s0 > 1e-6 else 0.5
        ft = (t - t0) / (t1 - t0) if t1 - t0 > 1e-6 else 0.5
        fs, ft = min(1.0, max(0.0, fs)), min(1.0, max(0.0, ft))
        return u0 + (u1 - u0) * fs, v0 + (v1 - v0) * ft


# --- interior (cockpit) glass ------------------------------------------------------
#
# GLOBAL_Glass_LOD5, the interior's glass material, samples the same texture
# with the same crack-state shift (programs 61 and 63: v += 0.25 * floor(
# c96[s9.y].y); 60 and 62 have no shift), but vanilla interiors use the left
# strip u 0-0.125 only (64 texels of the 512-wide texture), cut into four
# blocks whose texels show in different states (blue >= 0.01 survives the
# texkill; share of each block's texels per state 0/1/2/3, measured on the
# texture, research/vehicle-model.md "Interior glass"):
#
#   surface      u 0-0.125,      v 0-0.0625      1.00 1.00 1.00 0.01  smear: a faint
#                reflective layer in states 0-2. Side and rear windows are covered;
#                the windscreen only along its top and pillars, its centre is open.
#   crack        u 0-0.0625,     v 0.125-0.25    0.01 0.55 1.00 0.00  crack lines:
#                rows v 0.18-0.25 from state 1, the rest in state 2.
#   shard_dull   u 0-0.125,      v 0.0625-0.125  0.04 0.03 0.04 0.96  rim shards,
#   shard_bright u 0.0625-0.125, v 0.125-0.25    0.01 0.03 0.09 0.94  state 3 only.
#
# Every vanilla interior window carries its own crack and shard geometry, made by
# DSF's artists (#459: on the vanilla Gallardo 212 and Charger 176 the shattered
# windscreen keeps a few irregular clusters of slivers at its corners and edges,
# 354 and 659 shard triangles, 3 mm wide at the median). InteriorGlass builds the
# surface from the converted window's shape and takes the cracks and shards of the
# vanilla interior window that matches it best (donor_library, mismatch), placed on
# the converted window's rim where the vanilla window has them on its own. The crack lines and bright shards are fins
# and slab walls standing 3 to 5 mm across the glass, not flat slivers, and
# their vertex normals are their own triangles' facing; both come along with them
# (research/vehicle-model.md, "Crack and shard fins", "Crack and shard normals").
INTERIOR_BLOCKS = {
    "surface": (0.0, 0.125, 0.0, 0.0625),
    "crack": (0.0, 0.0625, 0.125, 0.25),
    "shard_dull": (0.0, 0.125, 0.0625, 0.125),
    "shard_bright": (0.0625, 0.125, 0.125, 0.25),
}
SMEAR_RECT = (0.012, 0.108, 0.008, 0.052)  # surface, inset from the strip edges (bilinear and wrap bleed)
# The windscreen surface is kept only outside this box (normalised s across,
# t down the glass from the top): the vanilla frame of smear, open centre.
WINDSCREEN_OPEN = (0.06, 0.94, 0.22)
WINDSCREEN_OPEN_AREA = 0.3  # m2: smaller windscreens keep their whole surface
CELL = 0.01  # occupancy grid of a window in its own plane (m)
LIFT = 0.002  # cracks and shards sit this far inside the glass (m)
MIN_WINDOW_AREA = 0.02  # smaller panes (and lamp covers) get the surface only
RIM_BINS = 180  # directions round a window's centre in which its rim is measured (2 degrees each)
SIDE_SPLIT = 0.2  # m: a vanilla side-glass record with triangles this far out on both sides holds two panes
# Exact two-sided Moller-Trumbore ray-trimming tolerances for windscreen daylight opening
# from eye_dsf (pure numerical tolerances, zero fitted constants; tile grid is spatial-only).
_RAY_DET_MIN = 1e-12
_RAY_BARY_EPS = 1e-7
_RAY_T_MIN = 1e-4
_RAY_T_MAX = 1.0 - 1e-4
_RAY_TILE_X = 32
_RAY_TILE_Y = 16
# Host crack and shard triangles that share a vertex move as one piece. Interior
# positions are int16 x, y, z in steps of 1/4096 m (vehicle_mesh.POSITION_SCALE). Two
# corners are one vertex when no coordinate differs by more than one step: on vanilla
# windscreens that share these triangles, corners that decode bit-identical (7.4M) or
# one step apart (67k) stay together on the partner window (in-plane median 0, p99
# 0.0 and 0.5 mm); two steps apart, 2.8% move more than 5 mm apart
# (research/vehicle-model.md, "Broken glass moves in pieces").
PIECE_STEP = 1 / 4096


def interior_block(uvs, tol: float = 0.001) -> str | None:
    """The INTERIOR_BLOCKS key all of a triangle's UVs fall in, else None."""
    if len(uvs) == 3:
        (u0, v0), (u1, v1), (u2, v2) = uvs
        u_lo, u_hi = -tol, 0.125 + tol
        v_lo, v_hi = -tol, 0.25 + tol
        if not (
            u_lo <= u0 <= u_hi
            and u_lo <= u1 <= u_hi
            and u_lo <= u2 <= u_hi
            and v_lo <= v0 <= v_hi
            and v_lo <= v1 <= v_hi
            and v_lo <= v2 <= v_hi
        ):
            return None
        umin = u0 if u0 <= u1 else u1
        umin = min(umin, u2)
        umax = u0 if u0 >= u1 else u1
        umax = max(umax, u2)
        vmin = v0 if v0 <= v1 else v1
        vmin = min(vmin, v2)
        vmax = v0 if v0 >= v1 else v1
        vmax = max(vmax, v2)
        if vmax <= 0.0625 + tol:
            return "surface"
        if umax <= 0.0625 + tol and vmin >= 0.125 - tol:
            return "crack"
        if vmin >= 0.0625 - tol and vmax <= 0.125 + tol:
            return "shard_dull"
        if umin >= 0.0625 - tol and vmin >= 0.125 - tol:
            return "shard_bright"
        return None
    for name, (u0, u1, v0, v1) in INTERIOR_BLOCKS.items():
        if all(u0 - tol <= u <= u1 + tol and v0 - tol <= v <= v1 + tol for u, v in uvs):
            return name
    return None


def _lerp(a, b, w):
    return tuple(a[i] + (b[i] - a[i]) * w for i in range(len(a)))


def _lerp_vertex(a, b, w):
    """(pos, normal, sky) vertices of a planar polygon, linear along an edge."""
    return (_lerp(a[0], b[0], w), _unit(_lerp(a[1], b[1], w)) or a[1], a[2] + (b[2] - a[2]) * w)


def _split(poly, f):
    """Cut a convex polygon of (pos, normal, sky) by the sign of f(pos):
    (part where f < 0, part where f >= 0), each None if empty."""
    neg, pos = [], []
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        fa, fb = f(a[0]), f(b[0])
        (neg if fa < 0 else pos).append(a)
        if (fa < 0) != (fb < 0):
            m = _lerp_vertex(a, b, fa / (fa - fb))
            neg.append(m)
            pos.append(m)
    return (neg if len(neg) >= 3 else None), (pos if len(pos) >= 3 else None)


def _bary(q, p):
    (ax, ay), (bx, by), (cx, cy) = q
    d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(d) < 1e-12:
        return None
    w0 = ((by - cy) * (p[0] - cx) + (cx - bx) * (p[1] - cy)) / d
    w1 = ((cy - ay) * (p[0] - cx) + (ax - cx) * (p[1] - cy)) / d
    return (w0, w1, 1.0 - w0 - w1)


def _distance(q, p) -> float:
    """Distance from plane point p to the plane triangle q (0 inside it)."""
    w = _bary(q, p)
    if w is not None and min(w) >= 0.0:
        return 0.0
    best = math.inf
    for (ax, ay), (bx, by) in ((q[0], q[1]), (q[1], q[2]), (q[2], q[0])):
        ex, ey = bx - ax, by - ay
        ee = ex * ex + ey * ey
        f = min(1.0, max(0.0, ((p[0] - ax) * ex + (p[1] - ay) * ey) / ee)) if ee > 0 else 0.0
        best = min(best, math.hypot(p[0] - ax - f * ex, p[1] - ay - f * ey))
    return best


def _build_csr(flat_idx, tri_k, total_cells: int):
    """Build (starts, ends, tris, occ_flat) CSR lists from parallel cell/triangle arrays."""
    import numpy as np

    if len(flat_idx) == 0:
        zeros = [0] * total_cells
        return zeros, zeros, [], np.empty(0, dtype=np.int32)
    order = np.argsort(flat_idx, kind="stable")
    sf = flat_idx[order]
    sk = tri_k[order]
    counts = np.bincount(sf, minlength=total_cells)
    ends = np.cumsum(counts)
    starts = ends - counts
    occ_flat = np.flatnonzero(counts).astype(np.int32)
    return starts.tolist(), ends.tolist(), sk.tolist(), occ_flat


def _bin_pane_csr_py(q, s0: float, t0: float):
    """Pure-NumPy triangle-to-cell binning returning CSR arrays for touch and cells."""
    import numpy as np

    n = len(q)
    ax, ay = q[:, 0, 0], q[:, 0, 1]
    bx, by = q[:, 1, 0], q[:, 1, 1]
    cx, cy = q[:, 2, 0], q[:, 2, 1]
    inv_cell = 1.0 / CELL
    i0 = ((np.minimum(np.minimum(ax, bx), cx) - s0) * inv_cell).astype(np.int64)
    i1 = ((np.maximum(np.maximum(ax, bx), cx) - s0) * inv_cell).astype(np.int64)
    j0 = ((np.minimum(np.minimum(ay, by), cy) - t0) * inv_cell).astype(np.int64)
    j1 = ((np.maximum(np.maximum(ay, by), cy) - t0) * inv_cell).astype(np.int64)
    span_i, span_j = int(i1.max()), int(j1.max())
    gw, gh = span_i + 1, span_j + 1
    bh = j1 - j0 + 1
    size = (i1 - i0 + 1) * bh
    d_bary = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    valid_d = np.abs(d_bary) >= 1e-12
    inv_d = np.where(valid_d, 1.0 / np.where(valid_d, d_bary, 1.0), 0.0)
    by_cy, cx_bx = by - cy, cx - bx
    cy_ay, ax_cx = cy - ay, ax - cx

    t_flats, t_ks, c_flats, c_ks = [], [], [], []
    done, chunk = 0, 1 << 18
    while done < n:
        end = done + max(1, int(np.searchsorted(np.cumsum(size[done:], dtype=np.int64), chunk, "right")))
        sel = np.arange(done, end, dtype=np.intp)
        done = end
        k_sz = size[sel].astype(np.intp, copy=False)
        tri = np.repeat(sel, k_sz)
        local = np.arange(int(k_sz.sum()), dtype=np.intp) - np.repeat(np.cumsum(k_sz) - k_sz, k_sz)
        bht = bh[tri]
        ci, cj = i0[tri] + local // bht, j0[tri] + local % bht
        flat = ci * gh + cj
        t_flats.append(flat)
        t_ks.append(tri)
        vd = valid_d[tri]
        if vd.any():
            px_c = s0 + (ci + 0.5) * CELL - cx[tri]
            py_c = t0 + (cj + 0.5) * CELL - cy[tri]
            inv_dt = inv_d[tri]
            u = (by_cy[tri] * px_c + cx_bx[tri] * py_c) * inv_dt
            v = (cy_ay[tri] * px_c + ax_cx[tri] * py_c) * inv_dt
            hit = vd & (u >= -1e-6) & (v >= -1e-6) & ((1.0 - u - v) >= -1e-6)
            if hit.any():
                c_flats.append(flat[hit])
                c_ks.append(tri[hit])
    total = gw * gh
    tf = t_flats[0] if len(t_flats) == 1 else np.concatenate(t_flats)
    tk = t_ks[0] if len(t_ks) == 1 else np.concatenate(t_ks)
    t_csr = _build_csr(tf, tk, total)
    if c_flats:
        cf = c_flats[0] if len(c_flats) == 1 else np.concatenate(c_flats)
        ck = c_ks[0] if len(c_ks) == 1 else np.concatenate(c_ks)
        c_csr = _build_csr(cf, ck, total)
    else:
        c_csr = ([0] * total, [0] * total, [], np.empty(0, dtype=np.int32))
    return (span_i, span_j), gw, gh, t_csr, c_csr


def _bin_pane_csr(tris, s0: float, t0: float, q=None):
    """Vectorized triangle-to-cell binning returning CSR arrays for touch and cells."""
    import numpy as np

    from dsfforza import _accel

    if q is None:
        q = np.array([t[0] for t in tris], dtype=np.float64)  # (n, 3, 2)
    fast = _accel.glass_bin_pane(q, s0, t0, CELL)
    if fast is not None:
        return fast
    return _bin_pane_csr_py(q, s0, t0)


def _pane_filled_grid(c_ci, c_cj):
    """Fill interior holes of occupied cells by flood-filling outside from (0, 0).
    Returns (filled_2d boolean array of shape (ni + 1, nj + 1), filled_set)."""
    import numpy as np

    ni = int(c_ci.max()) + 3
    nj = int(c_cj.max()) + 3
    # Grid covers [-1..ni] x [-1..nj] plus a 1-cell sentinel border on all sides so
    # the DFS needs no bounds checks or divmod.
    sw, sh = ni + 4, nj + 4
    blocked = bytearray(sw * sh)
    # Mark sentinel border as blocked (1).
    blocked[:sh] = b"\x01" * sh
    blocked[(sw - 1) * sh :] = b"\x01" * sh
    for r in range(1, sw - 1):
        base = r * sh
        blocked[base] = 1
        blocked[base + sh - 1] = 1
    for ci, cj in zip(c_ci.tolist(), c_cj.tolist(), strict=True):
        if -1 <= ci <= ni and -1 <= cj <= nj:
            blocked[(ci + 2) * sh + (cj + 2)] = 1
    start = 2 * sh + 2  # (0, 0)
    out = bytearray(sw * sh)
    if not blocked[start]:
        out[start] = 1
        todo = [start]
        push = todo.append
        pop = todo.pop
        while todo:
            idx = pop()
            nb = idx + sh
            if not blocked[nb] and not out[nb]:
                out[nb] = 1
                push(nb)
            nb = idx - sh
            if not blocked[nb] and not out[nb]:
                out[nb] = 1
                push(nb)
            nb = idx + 1
            if not blocked[nb] and not out[nb]:
                out[nb] = 1
                push(nb)
            nb = idx - 1
            if not blocked[nb] and not out[nb]:
                out[nb] = 1
                push(nb)
    out_arr = np.frombuffer(out, dtype=np.uint8).reshape(sw, sh)
    filled_2d = out_arr[2 : ni + 3, 2 : nj + 3] == 0
    fi, fj = np.nonzero(filled_2d)
    filled = set(zip(fi.tolist(), fj.tolist(), strict=True))
    return filled_2d, filled


def _pane_rim(filled_2d, s0: float, t0: float) -> list:
    """Rim cell centres and inward unit directions from a filled occupancy array."""
    import numpy as np

    h, w = filled_2d.shape
    pad = np.pad(filled_2d, 4)
    interior = (
        filled_2d
        & pad[5 : h + 5, 4 : w + 4]
        & pad[3 : h + 3, 4 : w + 4]
        & pad[4 : h + 4, 5 : w + 5]
        & pad[4 : h + 4, 3 : w + 3]
    )
    ri, rj = np.nonzero(filled_2d & ~interior)
    if not len(ri):
        return []
    ds = np.zeros(len(ri), dtype=np.int32)
    dt = np.zeros(len(ri), dtype=np.int32)
    for di in range(-4, 5):
        pi = ri + 4 + di
        for dj in range(-4, 5):
            if di == 0 and dj == 0:
                continue
            hit = pad[pi, rj + 4 + dj]
            if di:
                ds += hit * di
            if dj:
                dt += hit * dj
    rim = []
    for i, j, s_val, t_val in zip(ri.tolist(), rj.tolist(), ds.tolist(), dt.tolist(), strict=True):
        length = math.hypot(s_val, t_val)
        if length > 1e-6:
            rim.append(((s0 + (i + 0.5) * CELL, t0 + (j + 0.5) * CELL), (s_val / length, t_val / length)))
    rim.sort()
    return rim


def _ring_offsets(r: int) -> tuple[tuple[int, int], ...]:
    if r == 0:
        return ((0, 0),)
    return tuple((di, dj) for di in range(-r, r + 1) for dj in ((-r, r) if abs(di) != r else range(-r, r + 1)))


_SMALL_RINGS = tuple(_ring_offsets(r) for r in range(4))


class _Pane:
    """One window in its own plane (s, t metres along the frame axes): an
    occupancy grid, its rim, and points lifted back onto the glass."""

    def __init__(self, items, a_axis, b_axis, outward):
        self.a, self.b, self.out = a_axis, b_axis, outward
        self.tris = []
        for pts, normals, _, _ in items:
            q = [(_dot(p, a_axis), _dot(p, b_axis)) for p in pts]
            if abs((q[1][0] - q[0][0]) * (q[2][1] - q[0][1]) - (q[1][1] - q[0][1]) * (q[2][0] - q[0][0])) < 1e-9:
                continue  # edge-on (the glass's thickness rim)
            self.tris.append((q, pts, normals))
        self._gw = self._gh = 0
        self._t_starts: list[int] = []
        self._t_ends: list[int] = []
        self._t_tris: list[int] = []
        self._c_starts: list[int] = []
        self._c_ends: list[int] = []
        self._c_tris: list[int] = []
        self._t_ci = self._t_cj = self._t_flat = None
        self._c_ci = self._c_cj = self._c_flat = None
        self._filled_2d = None
        self._rim_arr = None
        self._tri_q_arr = None
        self._tri_pts_arr = None
        self._tri_nrm_arr = None
        self._t_csr_arr = None
        self._c_csr_arr = None
        self._past_cache: dict[tuple[float, float], float] = {}
        self._lift_cache: dict[tuple[float, float], object] = {}
        self.span = (0, 0)
        if not self.tris:
            self.s0 = self.t0 = 0.0
            self.area, self.rim, self.filled = 0.0, [], set()
            return
        import numpy as np

        q_arr = np.array([t[0] for t in self.tris], dtype=np.float64)
        self._tri_q_arr = q_arr
        self.s0 = float(q_arr[:, :, 0].min()) - 2 * CELL
        self.t0 = float(q_arr[:, :, 1].min()) - 2 * CELL
        self.span, self._gw, self._gh, t_csr, c_csr = _bin_pane_csr(self.tris, self.s0, self.t0, q_arr)
        self._t_starts, self._t_ends, self._t_tris, self._t_flat = t_csr
        self._c_starts, self._c_ends, self._c_tris, self._c_flat = c_csr
        if isinstance(self._t_starts, np.ndarray):
            self._t_csr_arr = (self._t_starts, self._t_ends, self._t_tris)
        if isinstance(self._c_starts, np.ndarray):
            self._c_csr_arr = (self._c_starts, self._c_ends, self._c_tris)
        self._t_ci, self._t_cj = self._t_flat // self._gh, self._t_flat % self._gh
        self._c_ci, self._c_cj = self._c_flat // self._gh, self._c_flat % self._gh
        if not len(self._c_flat):
            # Every triangle too small to cover a cell centre (a sliver of lamp
            # glass): no area, so the window gets its surface only (max() over
            # the empty grid would raise).
            self.area, self.rim, self.filled = 0.0, [], set()
            return
        # Outside = empty cells reachable from the grid's border; gaps inside the
        # pane (cracks between Forza triangles, cut-outs) count as glass, so
        # neither rim shards nor crack stops appear in the middle of a window.
        from dsfforza import _accel

        fast_fr = _accel.glass_filled_and_rim(self._c_ci, self._c_cj, self.s0, self.t0, CELL)
        if fast_fr is not None:
            filled_2d, rim_arr = fast_fr
            self._filled_2d = filled_2d
            self.area = int(filled_2d.sum()) * CELL * CELL
            self._rim_arr = rim_arr
        else:
            filled_2d, filled = _pane_filled_grid(self._c_ci, self._c_cj)
            self._filled_2d = filled_2d.astype("uint8")
            self.filled = filled
            self.area = len(filled) * CELL * CELL
            self.rim = _pane_rim(filled_2d, self.s0, self.t0)

    @cached_property
    def rim(self) -> list:
        if self._rim_arr is None:
            return []
        return [((r[0], r[1]), (r[2], r[3])) for r in self._rim_arr.tolist()]

    @cached_property
    def filled(self) -> set:
        import numpy as np

        if self._filled_2d is None:
            return set()
        fi, fj = np.nonzero(self._filled_2d)
        return set(zip(fi.tolist(), fj.tolist(), strict=True))

    def _ensure_accel_arrays(self):
        import numpy as np

        if self._tri_q_arr is None:
            self._tri_q_arr = np.array([t[0] for t in self.tris], dtype=np.float64).reshape(-1, 3, 2)
        if self._t_csr_arr is None:
            self._t_csr_arr = (
                np.asarray(self._t_starts, dtype=np.int32),
                np.asarray(self._t_ends, dtype=np.int32),
                np.asarray(self._t_tris, dtype=np.int32),
            )

    def _ensure_lift_arrays(self):
        import numpy as np

        self._ensure_accel_arrays()
        if self._tri_pts_arr is None:
            self._tri_pts_arr = np.array([t[1] for t in self.tris], dtype=np.float64).reshape(-1, 3, 3)
            self._tri_nrm_arr = np.array([t[2] for t in self.tris], dtype=np.float64).reshape(-1, 3, 3)
        if self._c_csr_arr is None:
            self._c_csr_arr = (
                np.asarray(self._c_starts, dtype=np.int32),
                np.asarray(self._c_ends, dtype=np.int32),
                np.asarray(self._c_tris, dtype=np.int32),
            )

    def past_many(self, qpts) -> list[float]:
        from dsfforza import _accel

        if not self.tris:
            return [math.inf] * len(qpts)
        if self._filled_2d is not None and _accel.load() is not None:
            self._ensure_accel_arrays()
            ts, te, tt = self._t_csr_arr
            res = _accel.glass_pane_past_batch(
                self._tri_q_arr,
                self._gw,
                self._gh,
                ts,
                te,
                tt,
                self._t_ci,
                self._t_cj,
                self._t_flat,
                self._filled_2d,
                self.s0,
                self.t0,
                CELL,
                qpts,
            )
            if res is not None:
                return res.tolist()
        return [self.past(p) for p in qpts]

    def lift_many(self, qpts):
        from dsfforza import _accel

        if self._c_flat is None or not len(self._c_flat):
            return [None] * len(qpts)
        if _accel.load() is not None:
            self._ensure_lift_arrays()
            cs, ce, ct = self._c_csr_arr
            res = _accel.glass_pane_lift_batch(
                self._tri_q_arr,
                self._tri_pts_arr,
                self._tri_nrm_arr,
                self.out,
                self._gw,
                self._gh,
                cs,
                ce,
                ct,
                self._c_ci,
                self._c_cj,
                self._c_flat,
                self.s0,
                self.t0,
                CELL,
                LIFT,
                qpts,
            )
            if res is not None:
                ok, pos, nrm = res
                pos_l = pos.tolist()
                nrm_l = nrm.tolist()
                return [
                    ((p[0], p[1], p[2]), (n[0], n[1], n[2])) if o else None
                    for o, p, n in zip(ok.tolist(), pos_l, nrm_l, strict=True)
                ]
        return [self.lift(p) for p in qpts]

    def _i(self, s):
        return int((s - self.s0) / CELL)

    def _j(self, t):
        return int((t - self.t0) / CELL)

    def _centre(self, i, j):
        return (self.s0 + (i + 0.5) * CELL, self.t0 + (j + 0.5) * CELL)

    def inside(self, p) -> bool:
        i, j = self._i(p[0]), self._j(p[1])
        if self._filled_2d is not None:
            fh, fw = self._filled_2d.shape
            return 0 <= i < fh and 0 <= j < fw and bool(self._filled_2d[i, j])
        return (i, j) in self.filled

    def _touch_has(self, i: int, j: int) -> bool:
        if 0 <= i < self._gw and 0 <= j < self._gh:
            flat = i * self._gh + j
            return self._t_starts[flat] < self._t_ends[flat]
        return False

    def past(self, p) -> float:
        """How far plane point p lies outside the window's glass, in metres: 0 on a
        triangle or in a gap the pane counts as glass (a filled cell no triangle
        reaches), else the distance to the nearest triangle (inf without glass)."""
        key = (p[0], p[1])
        cached = self._past_cache.get(key)
        if cached is not None:
            return cached
        res = self._past_uncached(p)
        self._past_cache[key] = res
        return res

    def _past_cell_dist(self, flat: int, p, best: float, seen_k: set[int]) -> float:
        tris = self.tris
        tris_idx = self._t_tris
        for pos in range(self._t_starts[flat], self._t_ends[flat]):
            k = tris_idx[pos]
            if k not in seen_k:
                seen_k.add(k)
                d = _distance(tris[k][0], p)
                if d < best:
                    best = d
                    if best == 0.0:
                        return 0.0
        return best

    def _past_far(self, i: int, j: int, p, best: float, seen_k: set[int]) -> float:
        import numpy as np

        cheb = np.maximum(np.abs(self._t_ci - i), np.abs(self._t_cj - j))
        far = np.flatnonzero(cheb >= 3)
        if not len(far):
            return best
        far_r = cheb[far]
        order = np.argsort(far_r)
        far_sorted, r_sorted = far[order], far_r[order]
        flats = self._t_flat
        idx, nf = 0, len(far_sorted)
        while idx < nf:
            r = int(r_sorted[idx])
            if (r - 1) * CELL >= best:
                break
            end = idx + 1
            while end < nf and r_sorted[end] == r:
                end += 1
            for m in range(idx, end):
                best = self._past_cell_dist(int(flats[far_sorted[m]]), p, best, seen_k)
                if best == 0.0:
                    return 0.0
            idx = end
        return best

    def _past_uncached(self, p) -> float:
        if not self.tris:
            return math.inf
        i, j = self._i(p[0]), self._j(p[1])
        if (i, j) in self.filled and not self._touch_has(i, j):
            return 0.0
        best = math.inf
        seen_k: set[int] = set()
        gw, gh = self._gw, self._gh
        for r in range(3):
            if (r - 1) * CELL >= best:
                return best
            for di, dj in _SMALL_RINGS[r]:
                ci, cj = i + di, j + dj
                if 0 <= ci < gw and 0 <= cj < gh:
                    best = self._past_cell_dist(ci * gh + cj, p, best, seen_k)
                    if best == 0.0:
                        return 0.0
        if best <= 2 * CELL:
            return best
        return self._past_far(i, j, p, best, seen_k)

    def _eval_lift(self, k: int, p, best):
        q, pts, normals = self.tris[k]
        w = _bary(q, p)
        if w is None:
            return best
        w0, w1, w2 = w
        mn = w0 if w0 <= w1 else w1
        mn = min(mn, w2)
        miss = -mn if mn < 0.0 else 0.0
        p0, p1, p2 = pts
        pos = (
            w0 * p0[0] + w1 * p1[0] + w2 * p2[0],
            w0 * p0[1] + w1 * p1[1] + w2 * p2[1],
            w0 * p0[2] + w1 * p1[2] + w2 * p2[2],
        )
        out = self.out
        key = (round(miss, 4), pos[0] * out[0] + pos[1] * out[1] + pos[2] * out[2])
        if best is not None and not (key < best[0]):
            return best
        c0 = w0 if w0 > 0.0 else 0.0
        c1 = w1 if w1 > 0.0 else 0.0
        c2 = w2 if w2 > 0.0 else 0.0
        total = (c0 + c1 + c2) or 1.0
        c0, c1, c2 = c0 / total, c1 / total, c2 / total
        n0, n1, n2 = normals
        nrm = _unit(
            (
                c0 * n0[0] + c1 * n1[0] + c2 * n2[0],
                c0 * n0[1] + c1 * n1[1] + c2 * n2[1],
                c0 * n0[2] + c1 * n1[2] + c2 * n2[2],
            )
        )
        return (key, pos, nrm or out)

    def lift(self, p):
        """(position, normal) on the glass under plane point p, LIFT inside it;
        outside the pane the plane of the nearest triangle (within three cells,
        else the first one found further out) is extended. Where the glass has
        two layers, the inner one."""
        key = (p[0], p[1])
        if key in self._lift_cache:
            return self._lift_cache[key]
        res = self._lift_uncached(p)
        self._lift_cache[key] = res
        return res

    def _lift_uncached(self, p):
        import numpy as np

        if self._c_flat is None or not len(self._c_flat):
            return None
        i, j = self._i(p[0]), self._j(p[1])
        best = None
        seen_k: set[int] = set()
        gw, gh = self._gw, self._gh
        starts, ends, tris_idx = self._c_starts, self._c_ends, self._c_tris
        for r in range(4):
            if best is not None and best[0][0] == 0:
                break
            ring_k: set[int] = set()
            for di, dj in _SMALL_RINGS[r]:
                ci, cj = i + di, j + dj
                if 0 <= ci < gw and 0 <= cj < gh:
                    flat = ci * gh + cj
                    a, b = starts[flat], ends[flat]
                    if a < b:
                        ring_k.update(tris_idx[a:b])
            ring_k -= seen_k
            seen_k |= ring_k
            for k in sorted(ring_k):
                best = self._eval_lift(k, p, best)
        if best is None:
            cheb = np.maximum(np.abs(self._c_ci - i), np.abs(self._c_cj - j))
            far = np.flatnonzero(cheb >= 4)
            if len(far):
                far_r = cheb[far]
                order = np.argsort(far_r)
                far_sorted = far[order]
                r_sorted = far_r[order]
                flats = self._c_flat
                idx, nf = 0, len(far_sorted)
                while idx < nf and best is None:
                    r = int(r_sorted[idx])
                    end = idx + 1
                    while end < nf and r_sorted[end] == r:
                        end += 1
                    ring_k = set()
                    for m in range(idx, end):
                        flat = int(flats[far_sorted[m]])
                        ring_k.update(tris_idx[starts[flat] : ends[flat]])
                    ring_k -= seen_k
                    seen_k |= ring_k
                    for k in sorted(ring_k):
                        best = self._eval_lift(k, p, best)
                    idx = end
        if best is None:
            return None
        _, pos, nrm = best
        return tuple(pos[c] - LIFT * self.out[c] for c in range(3)), nrm


def _rotate(d, angle):
    c, s = math.cos(angle), math.sin(angle)
    return (d[0] * c - d[1] * s, d[0] * s + d[1] * c)


def _moller_trumbore_blocked(eye, dirs, occ_tris):
    """Exact two-sided single-origin Moller-Trumbore ray-segment test from `eye` along
    `dirs` (R, 3) against `occ_tris` (T, 3, 3): True where any triangle intersects
    `t in (_RAY_T_MIN, _RAY_T_MAX)` (strictly ahead of `eye` and strictly closer than
    the ray endpoint on the windscreen glass). Precomputes per-triangle triple-product
    vectors once (`nrm = e1 x e2`, `e2 x T`, `T x e1`) so each ray-triangle test is a
    dot product without per-pair cross products."""
    import numpy as np

    r_count = len(dirs)
    blocked = np.zeros(r_count, dtype=bool)
    if r_count == 0 or len(occ_tris) == 0:
        return blocked
    a = occ_tris[:, 0, :]
    e1 = occ_tris[:, 1, :] - a
    e2 = occ_tris[:, 2, :] - a
    t_vec = eye[None, :] - a
    nrm = np.cross(e1, e2)
    num_t = np.einsum("ij,ij->i", t_vec, nrm)
    nz = np.abs(num_t) > 1e-16
    if not np.any(nz):
        return blocked
    e1, e2, t_vec, nrm, num_t = e1[nz], e2[nz], t_vec[nz], nrm[nz], num_t[nz]
    e2_x_t = np.cross(e2, t_vec)
    t_x_e1 = np.cross(t_vec, e1)
    active = np.arange(r_count, dtype=np.int32)
    chunk = 512
    for s in range(0, len(nrm), chunk):
        if not len(active):
            break
        nc, ntc = nrm[s : s + chunk], num_t[s : s + chunk]
        d_act = dirs[active]
        det = -(d_act @ nc.T)
        nt_b = ntc[None, :]
        ok = ((det > _RAY_DET_MIN) & (nt_b > det * _RAY_T_MIN) & (nt_b < det * _RAY_T_MAX)) | (
            (det < -_RAY_DET_MIN) & (nt_b < det * _RAY_T_MIN) & (nt_b > det * _RAY_T_MAX)
        )
        ri, ti = np.nonzero(ok)
        if not len(ri):
            continue
        inv_det = 1.0 / det[ri, ti]
        t_abs = s + ti
        d_sub = d_act[ri]
        u = np.einsum("ij,ij->i", d_sub, e2_x_t[t_abs]) * inv_det
        m2 = (u >= -_RAY_BARY_EPS) & (u <= 1.0 + _RAY_BARY_EPS)
        if not np.any(m2):
            continue
        ri, t_abs, d_sub, inv_det, u = ri[m2], t_abs[m2], d_sub[m2], inv_det[m2], u[m2]
        v = np.einsum("ij,ij->i", d_sub, t_x_e1[t_abs]) * inv_det
        m3 = (v >= -_RAY_BARY_EPS) & (u + v <= 1.0 + _RAY_BARY_EPS)
        if np.any(m3):
            blocked[active[ri[m3]]] = True
            active = active[~blocked[active]]
    return blocked


def _tile_bin_tris(tx, ty, x_lo: float, y_lo: float, inv_dx: float, inv_dy: float):
    """Map projected in-front triangles (N, 3) to CSR over `_RAY_TILE_X x _RAY_TILE_Y` tiles."""
    import numpy as np

    pad = 1e-6
    ix0 = np.clip(np.floor((tx.min(axis=1) - x_lo - pad) * inv_dx).astype(np.int32), 0, _RAY_TILE_X - 1)
    ix1 = np.clip(np.floor((tx.max(axis=1) - x_lo + pad) * inv_dx).astype(np.int32), 0, _RAY_TILE_X - 1)
    iy0 = np.clip(np.floor((ty.min(axis=1) - y_lo - pad) * inv_dy).astype(np.int32), 0, _RAY_TILE_Y - 1)
    iy1 = np.clip(np.floor((ty.max(axis=1) - y_lo + pad) * inv_dy).astype(np.int32), 0, _RAY_TILE_Y - 1)
    th = iy1 - iy0 + 1
    cnt = (ix1 - ix0 + 1) * th
    total = int(cnt.sum())
    if total == 0:
        return None
    tri_rep = np.repeat(np.arange(len(tx), dtype=np.int32), cnt)
    local = np.arange(total, dtype=np.int32) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    gx = ix0[tri_rep] + local // th[tri_rep]
    gy = iy0[tri_rep] + local % th[tri_rep]
    tid = gx * _RAY_TILE_Y + gy
    order = np.argsort(tid, kind="stable")
    n_tiles = _RAY_TILE_X * _RAY_TILE_Y
    counts = np.bincount(tid[order], minlength=n_tiles)
    ends = np.cumsum(counts)
    return ends - counts, ends, tri_rep[order]


def _ray_blocked_tiled(eye, dirs, occ_f, vx_f, vy_f, vz_f, px, py, bounds):
    """Exact pure-NumPy tile-accelerated ray-occlusion test for single-origin frustum rays."""
    import numpy as np

    x_lo, x_hi, y_lo, y_hi = bounds
    blocked = np.zeros(len(dirs), dtype=bool)
    straddle = vz_f.min(axis=1) <= 1e-6
    if np.any(straddle):
        blocked |= _moller_trumbore_blocked(eye, dirs, occ_f[straddle])
    front_mask = ~straddle
    if not np.any(front_mask):
        return blocked
    occ_front = occ_f[front_mask]
    inv_dx = _RAY_TILE_X / max(x_hi - x_lo, 1e-9)
    inv_dy = _RAY_TILE_Y / max(y_hi - y_lo, 1e-9)
    tri_csr = _tile_bin_tris(
        vx_f[front_mask] / vz_f[front_mask],
        vy_f[front_mask] / vz_f[front_mask],
        x_lo,
        y_lo,
        inv_dx,
        inv_dy,
    )
    if tri_csr is None:
        return blocked
    t_starts, t_ends, t_ids = tri_csr
    n_tiles = _RAY_TILE_X * _RAY_TILE_Y
    rx = np.clip(np.floor((px - x_lo) * inv_dx).astype(np.int32), 0, _RAY_TILE_X - 1)
    ry = np.clip(np.floor((py - y_lo) * inv_dy).astype(np.int32), 0, _RAY_TILE_Y - 1)
    r_tid = rx * _RAY_TILE_Y + ry
    r_order = np.argsort(r_tid, kind="stable")
    r_counts = np.bincount(r_tid[r_order], minlength=n_tiles)
    r_ends = np.cumsum(r_counts)
    r_starts = r_ends - r_counts
    both = np.flatnonzero((r_counts > 0) & (t_ends > t_starts))
    for tile in both.tolist():
        r_idx = r_order[r_starts[tile] : r_ends[tile]]
        r_idx = r_idx[~blocked[r_idx]]
        if not len(r_idx):
            continue
        occ_tile = occ_front[t_ids[t_starts[tile] : t_ends[tile]]]
        hit = _moller_trumbore_blocked(eye, dirs[r_idx], occ_tile)
        if np.any(hit):
            blocked[r_idx[hit]] = True
    return blocked


def _pane_surface_cells(pane: _Pane):
    """Return `(s, t, valid, pts)` for every occupied cell centre of `pane`, lifted to
    the exact 3D glass surface (undoing `pane.lift`'s `-LIFT * pane.out` shift so
    opaque frits 0.2-5 mm inward of the glass pinch-weld sit strictly at `t < 1.0`)."""
    import numpy as np

    from dsfforza import _accel

    if pane._filled_2d is not None:
        fi, fj = np.nonzero(pane._filled_2d)
        s = pane.s0 + (fi.astype(np.float64) + 0.5) * CELL
        t = pane.t0 + (fj.astype(np.float64) + 0.5) * CELL
    else:
        cells = [pane._centre(i, j) for i, j in pane.filled]
        if not cells:
            return None
        s = np.array([c[0] for c in cells], dtype=np.float64)
        t = np.array([c[1] for c in cells], dtype=np.float64)
    if len(s) == 0:
        return None
    out_shift = np.asarray(pane.out, dtype=np.float64) * LIFT
    if pane._c_flat is not None and len(pane._c_flat) and _accel.load() is not None:
        pane._ensure_lift_arrays()
        cs, ce, ct = pane._c_csr_arr
        res = _accel.glass_pane_lift_batch(
            pane._tri_q_arr,
            pane._tri_pts_arr,
            pane._tri_nrm_arr,
            pane.out,
            pane._gw,
            pane._gh,
            cs,
            ce,
            ct,
            pane._c_ci,
            pane._c_cj,
            pane._c_flat,
            pane.s0,
            pane.t0,
            CELL,
            LIFT,
            np.column_stack((s, t)),
        )
        if res is not None:
            ok, pos, _ = res
            valid = np.flatnonzero(ok).astype(np.int64, copy=False)
            if not len(valid):
                return None
            pts = pos[valid] + out_shift[None, :]
            fin_pts = np.isfinite(pts).all(axis=1)
            if not fin_pts.all():
                pts, valid = pts[fin_pts], valid[fin_pts]
            return (s, t, valid, pts) if len(pts) else None
    lifted = pane.lift_many(list(zip(s.tolist(), t.tolist(), strict=True)))
    valid_i = [k for k, r in enumerate(lifted) if r is not None]
    if not valid_i:
        return None
    pts = np.array([lifted[k][0] for k in valid_i], dtype=np.float64) + out_shift[None, :]
    valid = np.asarray(valid_i, dtype=np.int64)
    fin_pts = np.isfinite(pts).all(axis=1)
    if not fin_pts.all():
        pts, valid = pts[fin_pts], valid[fin_pts]
    return (s, t, valid, pts) if len(pts) else None


def _aabb_cull_occluders(eye, pts, occ):
    """Fast sequential 3D AABB prefilter of `occ` against `{eye} U pts`."""
    import numpy as np

    lo = np.minimum(eye, pts.min(axis=0)) - 1e-4
    hi = np.maximum(eye, pts.max(axis=0)) + 1e-4
    out = occ
    for axis in (2, 0, 1):
        c = out[:, :, axis]
        lo_a, hi_a = float(lo[axis]), float(hi[axis])
        m = ((c[:, 0] >= lo_a) | (c[:, 1] >= lo_a) | (c[:, 2] >= lo_a)) & (
            (c[:, 0] <= hi_a) | (c[:, 1] <= hi_a) | (c[:, 2] <= hi_a)
        )
        out = out[m]
        if not len(out):
            return out
    return out


def _frustum_cull_occluders(eye, occ, fwd, right, up, bounds, z_max: float):
    """Conservative 6-plane eye-frustum prefilter returning `(occ_f, vx_f, vy_f, vz_f)`."""

    x_lo, x_hi, y_lo, y_hi = bounds
    pad = 1e-6
    vz = (occ @ fwd) - float(eye @ fwd)
    k1 = (vz.max(axis=1) > pad) & (vz.min(axis=1) < z_max + pad)
    occ, vz = occ[k1], vz[k1]
    if not len(occ):
        return occ, None, None, None
    vx = (occ @ right) - float(eye @ right)
    k2 = (vx >= x_lo * vz - pad).any(axis=1) & (vx <= x_hi * vz + pad).any(axis=1)
    occ, vx, vz = occ[k2], vx[k2], vz[k2]
    if not len(occ):
        return occ, None, None, None
    vy = (occ @ up) - float(eye @ up)
    k3 = (vy >= y_lo * vz - pad).any(axis=1) & (vy <= y_hi * vz + pad).any(axis=1)
    return occ[k3], vx[k3], vy[k3], vz[k3]


def _ray_blocked_bvh(eye, dirs, occ_f):
    """Exact two-sided BVH ray test via `_accel.ray_hits_bvh`, or `None` if unavailable."""
    import numpy as np

    from dsfforza import _accel

    if _accel.load() is None:
        return None
    bvh = _accel.body_sky_bvh_create(np.ascontiguousarray(occ_f, dtype=np.float64))
    if bvh is None:
        return None
    try:
        origins = np.broadcast_to(eye[None, :], dirs.shape).copy()
        return _accel.ray_hits_bvh(bvh, origins, dirs, t_min=_RAY_T_MIN, t_max=_RAY_T_MAX, two_sided=True)
    finally:
        bvh.close()


def _ray_blocked_by_occluders(eye, pts, occ):
    """Return `(len(pts),)` bool array where the ray from `eye` to `pts[k]` is strictly
    blocked by an opaque triangle in `occ`, or `None` when no occluder meets the frustum."""
    import numpy as np

    occ_aabb = _aabb_cull_occluders(eye, pts, occ)
    if not len(occ_aabb):
        return None
    fin_occ = np.isfinite(occ_aabb).all(axis=(1, 2))
    if not fin_occ.all():
        occ_aabb = occ_aabb[fin_occ]
        if not len(occ_aabb):
            return None
    dirs = pts - eye[None, :]
    mean_d = dirs.mean(axis=0)
    norm_d = float(np.linalg.norm(mean_d))
    if not math.isfinite(norm_d) or norm_d < 1e-6:
        return None
    fwd = mean_d / norm_d
    ref = np.array([0.0, 1.0, 0.0]) if abs(float(fwd[1])) < 0.9 else np.array([1.0, 0.0, 0.0])
    right = np.cross(ref, fwd)
    right /= np.linalg.norm(right)
    up = np.cross(fwd, right)
    rz = dirs @ fwd
    if float(rz.min()) > 1e-4:
        px = (dirs @ right) / rz
        py = (dirs @ up) / rz
        bounds = (float(px.min()), float(px.max()), float(py.min()), float(py.max()))
        occ_f, vx_f, vy_f, vz_f = _frustum_cull_occluders(eye, occ_aabb, fwd, right, up, bounds, float(rz.max()))
        if not len(occ_f):
            return None
        fast = _ray_blocked_bvh(eye, dirs, occ_f)
        if fast is not None:
            return fast
        return _ray_blocked_tiled(eye, dirs, occ_f, vx_f, vy_f, vz_f, px, py, bounds)
    fast = _ray_blocked_bvh(eye, dirs, occ_aabb)
    if fast is not None:
        return fast
    return _moller_trumbore_blocked(eye, dirs, occ_aabb)


def _ray_trim_cells(pane: _Pane, eye_dsf, occluders):
    """Return `(s_vis, t_vis)` of `pane` cells unoccluded from `eye_dsf` by opaque
    `occluders` (N, 3, 3) in DSF model space, or `None` when nothing is trimmed or
    fail-closed guards trigger (invalid input, empty occluders, or visible daylight
    opening smaller than `MIN_WINDOW_AREA` / degenerate 1D span)."""
    import numpy as np

    eye = np.asarray(eye_dsf, dtype=np.float64)
    if eye.shape != (3,) or not np.isfinite(eye).all():
        return None
    occ = np.asarray(occluders, dtype=np.float64)
    if occ.ndim != 3 or occ.shape[1:] != (3, 3) or len(occ) == 0:
        return None
    cells = _pane_surface_cells(pane)
    if cells is None:
        return None
    s, t, valid, pts = cells
    blocked = _ray_blocked_by_occluders(eye, pts, occ)
    if blocked is None or not np.any(blocked):
        return None
    vis = valid[~blocked]
    if len(vis) * CELL * CELL < MIN_WINDOW_AREA:
        return None
    s_vis, t_vis = s[vis], t[vis]
    if float(s_vis.max() - s_vis.min()) < CELL or float(t_vis.max() - t_vis.min()) < CELL:
        return None
    return s_vis, t_vis


class _Rim:
    """A pane's rim seen from the centre of its box: in each of RIM_BINS
    directions, how far out the glass reaches, in units of the box's half
    extents (1 on the box's edges)."""

    def __init__(self, pane: _Pane, *, coords: tuple | None = None):
        import numpy as np

        half = CELL / 2  # cell centres: the glass reaches half a cell further
        if coords is not None:
            s, t = coords
        elif pane._filled_2d is not None:
            fi, fj = np.nonzero(pane._filled_2d)
            s = pane.s0 + (fi.astype(np.float64) + 0.5) * CELL
            t = pane.t0 + (fj.astype(np.float64) + 0.5) * CELL
        else:
            cells = [pane._centre(i, j) for i, j in pane.filled]
            s = np.array([c[0] for c in cells], dtype=np.float64)
            t = np.array([c[1] for c in cells], dtype=np.float64)
        s_min, s_max = float(s.min()), float(s.max())
        t_min, t_max = float(t.min()), float(t.max())
        self.centre = ((s_min + s_max) / 2, (t_min + t_max) / 2)
        self.half = ((s_max - s_min) / 2 + half, (t_max - t_min) / 2 + half)
        x = (s - self.centre[0]) / self.half[0]
        y = (t - self.centre[1]) / self.half[1]
        theta = np.arctan2(y, x)
        rho = np.hypot(x, y)
        bins = np.floor((theta + math.pi) / (2 * math.pi) * RIM_BINS).astype(np.int64) % RIM_BINS
        reach_arr = np.full(RIM_BINS, -1.0, dtype=np.float64)
        np.maximum.at(reach_arr, bins, rho)
        reach: list[float | None] = [float(v) if v >= 0.0 else None for v in reach_arr.tolist()]
        known = [k for k in range(RIM_BINS) if reach[k] is not None]
        for k in range(RIM_BINS):  # directions with no cell (a notch, a gap): the nearest measured one
            if reach[k] is None:
                reach[k] = reach[min(known, key=lambda n: min(abs(n - k), RIM_BINS - abs(n - k)))]
        self.reach = reach

    def polar(self, p) -> tuple[float, float]:
        x = (p[0] - self.centre[0]) / self.half[0]
        y = (p[1] - self.centre[1]) / self.half[1]
        return math.atan2(y, x), math.hypot(x, y)

    @staticmethod
    def bin(theta: float) -> int:
        return int((theta + math.pi) / (2 * math.pi) * RIM_BINS) % RIM_BINS

    def ray(self, theta: float) -> tuple[float, float]:
        """Metres per unit of reach in direction theta."""
        return (math.cos(theta) * self.half[0], math.sin(theta) * self.half[1])

    @classmethod
    def of(cls, centre, half, reach) -> _Rim:
        """A rim from its stored centre, half extents and reach (DonorSet)."""
        rim = cls.__new__(cls)
        rim.centre, rim.half, rim.reach = tuple(centre), tuple(half), list(reach)
        return rim


def _carry(hrim: _Rim, rim: _Rim, g) -> tuple:
    """Where a host piece with centroid g (host plane metres) goes on a window with
    rim `rim`: the same direction from the box centre (in units of the box's half
    extents, so corners go to corners) and the same depth inside the rim, in
    metres. (along, centroid on the window, turn): along < 0 is past the window's
    centre; turn is the change of the direction's angle in metres, by which the
    piece turns as one body."""
    theta, rho = hrim.polar(g)
    k = _Rim.bin(theta)
    ray_h, ray_p = hrim.ray(theta), rim.ray(theta)
    depth = (hrim.reach[k] - rho) * math.hypot(*ray_h)  # metres inside the host's rim
    along = rim.reach[k] - depth / (math.hypot(*ray_p) or 1.0)
    gp = (rim.centre[0] + along * ray_p[0], rim.centre[1] + along * ray_p[1])
    turn = math.atan2(ray_p[1], ray_p[0]) - math.atan2(ray_h[1], ray_h[0])
    return along, gp, turn


@dataclass(eq=False)
class HostWindow:
    """One window of a vanilla interior (an s9 group of its glass): every
    triangle as (points, UVs, sky terms, normals), which of them are its crack
    and shard layers (interior_block crack, shard_dull, shard_bright), its kind
    (host_kinds: "front", "rear" or "side") and the vanilla car (spool ID) whose
    interior it is. Normals may be left out (three-element triangles): the
    triangle's own facing stands in, as vanilla stores it (_own_normals).
    `exterior`: the points of the car's exterior glass on the same panel record
    and facing like the window (host_windows), the rest of its glass where the
    interior draws none (the windscreen's open centre)."""

    s9: tuple[int, int]
    tris: list
    overlay: list
    kind: str = ""
    car: int | None = None
    exterior: list = field(default_factory=list)

    @cached_property
    def centre(self) -> tuple:
        pts = [p for t in self.tris for p in t[0]]
        return tuple(sum(p[a] for p in pts) / len(pts) for a in range(3))

    def _pane_tris(self) -> list:
        """Pane geometry for classifying and framing this window: its interior
        triangles when it carries interior glass surface (smear or exterior-slot
        pane), else its record's exterior glass when present (for overlay-only
        windows like Cobra 248's wind-wings, whose interior mesh consists purely
        of perpendicular crack/shard fins), else its interior triangles (#856)."""
        layers = {id(t) for t in self.overlay}
        if any(id(t) not in layers for t in self.tris) or not self.exterior:
            return [t[0] for t in self.tris]
        return list(self.exterior)

    @cached_property
    def sideways(self) -> bool:
        """Whether this window faces sideways rather than fore/aft.

        Conventional side windows satisfy `_sideways` (`ax >= max(ay, az)`).
        Steeply sloped side windows whose inward tumblehome exceeds 45 deg
        (vanilla Countach 210 doors at 52.7 deg, Diablo 211 quarter lights at
        48.4 deg, #775) satisfy `_sloped_side`: `ax > az` on one side of
        `x = 0`, while wraparound windscreens/rear windows span `x = 0` and
        split rear doors face aft (`az > ax`). Overlay-only windows with
        exterior glass on their record classify from `self.exterior` (#856)."""
        tris = self._pane_tris()
        return _sideways(tris) or _sloped_side(tris)

    @cached_property
    def side(self) -> int | None:
        """+1 on the car's left (+x), -1 on its right, for side glass; 0 for the
        others; None for one record holding panes on both sides (quarter lights
        on the chassis record): its pieces would land on one window from two."""
        if not self.sideways:
            return 0
        xs = [sum(p[0] for p in t[0]) / 3 for t in self.tris]
        if min(xs) < -SIDE_SPLIT and max(xs) > SIDE_SPLIT:
            return None
        return 1 if self.centre[0] > 0 else -1

    @cached_property
    def _axes(self) -> tuple:
        """(u axis, v axis, outward normal) of the window without building a `_Pane`."""
        frames = SlotMapper()
        section = "glasslf" if self.sideways else "glassf"
        for pts in self._pane_tris():
            group = frames.add(section, pts)
        _, a_axis, b_axis, *_ = frames._frame(group)
        outward = frames.normal(group)
        return a_axis, b_axis, outward

    @cached_property
    def frame(self) -> tuple:
        """(u axis, v axis, outward normal, _Pane) of the window, framed like a
        converted window of its kind (SlotMapper: u along x for windscreens and
        rear windows, along -z for side glass; v down the glass). Overlay-only
        windows with exterior glass frame from their exterior pane rather than
        perpendicular crack/shard fins (#856)."""
        a_axis, b_axis, outward = self._axes
        items = [(tri[0], (outward,) * 3, tri[2], b"") for tri in self.tris]
        return a_axis, b_axis, outward, _Pane(items, a_axis, b_axis, outward)

    @cached_property
    def rim(self):
        """Rim of the window's glass (HostWindow.glass), matching the converted
        window's rim (_Rim(pane) on its glass alone): measuring on frame[3]
        included the overhanging crack/shard set and left windscreens with an
        open-centre smear frame (#629)."""
        if "glass" not in self.__dict__:
            from dsfforza import _accel

            if _accel.load() is not None:
                import numpy as np

                ha, hb, _ = self._axes
                layers = {id(t) for t in self.overlay}
                pts = [t[0] for t in self.tris if id(t) not in layers] + list(self.exterior)
                if not pts:
                    pts = [t[0] for t in self.tris]
                if not pts:
                    return None
                fast = _accel.glass_window_rim(np.array(pts, dtype=np.float64), ha, hb, CELL, RIM_BINS)
                if fast is not None:
                    has_rim, centre, half, reach = fast
                    return _Rim.of(centre, half, reach) if has_rim else None
        pane = self.glass
        return _Rim(pane) if pane.area > 0.0 else None

    @cached_property
    def pieces(self) -> list[list[int]]:
        return _pieces([tri[0] for tri in self.overlay])

    @cached_property
    def fin_heights(self) -> list[list[float]]:
        return _fin_heights([tri[0] for tri in self.overlay], self._axes[2])

    @cached_property
    def glass(self) -> _Pane:
        """The window's glass in its own frame, without the set: its interior glass
        other than the crack and shard layers (the smear) and the exterior glass on
        its panel record; the set's own triangles for a window with neither."""
        ha, hb, hn = self._axes
        layers = {id(t) for t in self.overlay}
        pts = [t[0] for t in self.tris if id(t) not in layers] + list(self.exterior)
        if not pts:
            return self.frame[3]
        return _Pane([(p, (hn,) * 3, (0.5,) * 3, b"") for p in pts], ha, hb, hn)

    @cached_property
    def overhang(self) -> list[tuple[float, ...]]:
        """Per crack and shard triangle, how far (metres, in the window's plane) its
        three corners and its centroid lie outside the window's glass (glass, past):
        vanilla's sets reach past their window's glass, rooted at its edge
        (research/vehicle-model.md, "How far a set reaches past its window")."""
        ha, hb, _ = self._axes
        if not self.overlay:
            return []
        qpts = []
        for tri in self.overlay:
            q0 = (_dot(tri[0][0], ha), _dot(tri[0][0], hb))
            q1 = (_dot(tri[0][1], ha), _dot(tri[0][1], hb))
            q2 = (_dot(tri[0][2], ha), _dot(tri[0][2], hb))
            c = (sum((q0[0], q1[0], q2[0])) / 3, sum((q0[1], q1[1], q2[1])) / 3)
            qpts.extend((q0, q1, q2, c))
        dists = self.glass.past_many(qpts)
        return [(dists[i], dists[i + 1], dists[i + 2], dists[i + 3]) for i in range(0, len(dists), 4)]


def _projected_areas(tris) -> tuple[float, float, float]:
    """Twice the projected area of `tris` onto the y-z, x-z and x-y planes."""
    ax = ay = az = 0.0
    for p in tris:
        c = _cross(_sub(p[1], p[0]), _sub(p[2], p[0]))
        ax += abs(c[0])
        ay += abs(c[1])
        az += abs(c[2])
    return ax, ay, az


def _sideways(tris) -> bool:
    """A side window (facing along x) rather than a windscreen, rear window or
    roof glass: the larger part of its area projects onto the car's y-z plane."""
    ax, ay, az = _projected_areas(tris)
    return ax >= max(ay, az)


def _sloped_side(tris) -> bool:
    """A single-sided window tilted inward past 45 deg tumblehome (`ay > ax > az`,
    all triangle centroids on one side of `x = 0`). Rotating a side window inward
    around z trades `ax` for `ay` while keeping `ax > az`; wraparound windscreens
    and rear windows span `x = 0`, and split rear doors face aft (`az > ax`)."""
    if not tris:
        return False
    ax, _, az = _projected_areas(tris)
    if ax <= az:
        return False
    xs = [sum(p[0] for p in t) / 3 for t in tris]
    return not (min(xs) < 0.0 < max(xs))


def _exterior_matches(pts, window: HostWindow) -> bool:
    """Whether an exterior glass triangle `pts` on `window.s9` faces like `window`
    and (for side glass) lies on its side. Steeply tumbled side windows (like
    Countach 210's 52.7 deg doors) have exterior triangles with `ay > ax > az`,
    so side windows accept `_sideways([pts]) or ax > az` rather than `_sideways`
    alone (#775)."""
    if window.sideways:
        ax, _, az = _projected_areas([pts])
        facing = _sideways([pts]) or ax > az
    else:
        facing = not _sideways([pts])
    return facing and (not window.side or (sum(p[0] for p in pts) > 0) == (window.side > 0))


def _spans_centre(tris) -> bool:
    """Whether `tris` spans the car's `x = 0` longitudinal centreline."""
    if not tris:
        return False
    xs = [p[0] for t in tris for p in t]
    return min(xs) < 0.0 < max(xs)


def host_kinds(windows: list[HostWindow]) -> list[HostWindow]:
    """Set each host window's kind: "side" when it faces sideways (`HostWindow.sideways`);
    of the forward-facing others (`w._axes[2][2] > 0`), the frontmost (largest centre z)
    spanning the car's `x = 0` centreline is the windscreen ("front") and the rest are
    "rear" (falling back to all forward-facing non-sideways windows if none span `x = 0`).
    Vanilla interiors don't sit their windscreen on a fixed side of z = 0 (on the 212 at
    z +1.0, on the 248 at -0.04), so the outward normal's z sign and order decide rather
    than position sign: all 143 vanilla interior windscreens have `normal.z >= +0.302` and
    span `x = 0`, whereas `161 (2, 2)` is a backward-facing hardtop rear window
    (`z in [-1.01, -0.79]`, `normal.z = -0.738`; its exterior windscreen `(0, 6)` has no
    interior `GLOBAL_Glass_LOD5` mesh). Requiring `x = 0` also excludes one-sided glass
    pieces ahead of the windscreen such as headlights (`216 (10, 12)`) and spotlight/
    mirror glass (`302 (0, 0)`, #855)."""
    ahead = [w for w in windows if not w.sideways and w._axes[2][2] > 0]
    candidates = [w for w in ahead if _spans_centre(w._pane_tris())] or ahead
    front = max(candidates, key=lambda w: w.centre[2], default=None)
    for w in windows:
        w.kind = "side" if w.sideways else "front" if w is front else "rear"
    return windows


def _build_host_window(s9: tuple[int, int], tris: list, ext: list, car: int | None) -> HostWindow:
    """Build one HostWindow from its interior triangles and optional same-record
    exterior triangles, filtering `ext` to match the window's facing and side.

    When an interior window carries only crack/shard overlay geometry (zero
    interior surface triangles, like Cobra 248's wind-wings), its interior mesh
    is mostly perpendicular fins whose projected areas don't reflect the pane;
    probe facing from `ext` (restricted to the overlay's side of `x = 0` when
    the overlay is one-sided, so a multi-pane chassis record cannot pull in the
    opposite side) before filtering edge strips and constructing the window (#856)."""
    overlay = [t for t in tris if interior_block(t[1]) not in (None, "surface")]
    if ext and len(overlay) == len(tris):
        raw_pts = [t[0] for t in tris]
        probe_ext = ext
        if not _spans_centre(raw_pts):
            cx = sum(p[0] for tri in raw_pts for p in tri) / (3 * len(raw_pts))
            same_side = [pts for pts in ext if (sum(p[0] for p in pts) > 0) == (cx > 0)]
            if same_side:
                probe_ext = same_side
        probe = HostWindow(s9, tris, overlay, car=car, exterior=probe_ext)
        matched = [pts for pts in ext if _exterior_matches(pts, probe)]
        return HostWindow(s9, tris, overlay, car=car, exterior=matched)
    w = HostWindow(s9, tris, overlay, car=car)
    if ext:
        w.exterior = [pts for pts in ext if _exterior_matches(pts, w)]
    return w


def host_windows(stream, vehc, car: int | None = None, exterior=None) -> list[HostWindow]:
    """The vanilla interior's glass (GLOBAL_Glass_LOD5 in part 0, mask 64) as
    windows, one per s9 group: vanilla binds each window to its own panel
    record (windscreen (0, 5) on the Desanne, rear (0, 20), doors), in the
    full, interior and exterior entries alike. With `exterior` (the car's
    exterior VEHC entry) each window also gets the exterior glass on its record
    (HostWindow.exterior) that faces like it (_sideways) and, for side glass,
    lies on its side: a record can hold the glass's edge strips, or the
    chassis record several panes."""
    import numpy as np

    from dsfforza.convert.damage import load_mesh
    from dsfforza.formats import vehicle_mesh as vm

    mesh = load_mesh(stream, vehc)
    chosen = {k for lod in mesh.parts[0].lods if lod.mask == 64 for k in lod.submodels}
    groups: dict[tuple, list] = defaultdict(list)
    vb_cache: dict = {}
    two_pi = 2.0 * math.pi
    for k in sorted(chosen):
        sub = mesh.submodels[k]
        vb = mesh.vertex_buffers.get(sub.vertex_buffer)
        if sub.material != INTERIOR_GLASS or vb is None:
            continue
        tris = vm.submodel_tris(mesh, sub)
        if not len(tris):
            continue
        cached = vb_cache.get(vb.uid)
        if cached is None:
            raw0 = vm.element_array(vb, vb.elements[0]).astype(np.float64) * vm.POSITION_SCALE
            pos_arr = raw0[:, :3]
            sky_arr = raw0[:, 3]
            uv_arr = vm.element_array(vb, vb.element(8))[:, :2].astype(np.float64)
            s9_arr = vm.element_array(vb, vb.element(9))[:, :2]
            e5 = vb.element(5)
            if e5 is not None:
                b5 = vm.element_array(vb, e5)[:, :2].astype(np.float64)
                a0 = b5[:, 0] / 255.0 * two_pi - math.pi
                a1 = b5[:, 1] / 255.0 * two_pi - math.pi
                sa0 = np.sin(a0)
                nrm_arr = np.column_stack((sa0 * np.sin(a1), np.cos(a0), sa0 * np.cos(a1)))
            else:
                nrm_arr = None
            cached = (pos_arr, sky_arr, uv_arr, s9_arr, nrm_arr)
            vb_cache[vb.uid] = cached
        pos_arr, sky_arr, uv_arr, s9_arr, nrm_arr = cached
        pts_l = pos_arr[tris].tolist()
        uvs_l = uv_arr[tris].tolist()
        sky_l = sky_arr[tris].tolist()
        s9_l = s9_arr[tris[:, 0]].tolist()
        nrm_l = nrm_arr[tris].tolist() if nrm_arr is not None else None
        if nrm_l is not None:
            for p, u, sk, s9, nrm in zip(pts_l, uvs_l, sky_l, s9_l, nrm_l, strict=True):
                groups[(s9[0], s9[1])].append(
                    (
                        ((p[0][0], p[0][1], p[0][2]), (p[1][0], p[1][1], p[1][2]), (p[2][0], p[2][1], p[2][2])),
                        ((u[0][0], u[0][1]), (u[1][0], u[1][1]), (u[2][0], u[2][1])),
                        (sk[0], sk[1], sk[2]),
                        (
                            (nrm[0][0], nrm[0][1], nrm[0][2]),
                            (nrm[1][0], nrm[1][1], nrm[1][2]),
                            (nrm[2][0], nrm[2][1], nrm[2][2]),
                        ),
                    )
                )
        else:
            for p, u, sk, s9 in zip(pts_l, uvs_l, sky_l, s9_l, strict=True):
                groups[(s9[0], s9[1])].append(
                    (
                        ((p[0][0], p[0][1], p[0][2]), (p[1][0], p[1][1], p[1][2]), (p[2][0], p[2][1], p[2][2])),
                        ((u[0][0], u[0][1]), (u[1][0], u[1][1]), (u[2][0], u[2][1])),
                        (sk[0], sk[1], sk[2]),
                        None,
                    )
                )
    outside: dict[tuple, list] = defaultdict(list)
    if exterior is not None:
        for _, s9s, pts in _glass_triangles(stream, exterior, (2,)):
            outside[tuple(s9s[0])].append(tuple(pts))
    return host_kinds(
        [_build_host_window(s9, tris, outside.get(tuple(s9), []), car) for s9, tris in sorted(groups.items())]
    )


# --- donors: the vanilla windows whose crack and shard sets ports take (#459) ---------
#
# DSF's crack and shard sets are hand-made, one per window, and DSF reused them between
# windows by moving them as pieces (research/vehicle-model.md, "Broken glass moves in
# pieces"). A converted window takes the set of the vanilla window, of all vanilla
# interiors' windows of its kind, that the move changes least (mismatch; research/
# vehicle-model.md, "Which vanilla window a converted window takes its set from").

DONOR_CACHE_ENV = "DSFF_GLASS_DONOR_CACHE"  # a folder, or "off"; default out/cache/glass-donors
DONOR_CACHE_VERSION = 2  # raise when what donor_set makes changes through code outside this file


@dataclass(frozen=True)
class DonorSet:
    """What choosing a donor needs of a vanilla window with a crack and shard set,
    in the window's own frame (HostWindow.frame): its glass rim (HostWindow.rim:
    centre and half extents of its box, reach per direction) and per piece
    (_pieces) the centroid (s, t metres), the number of corners and their mean
    squared distance from it."""

    car: int | None
    s9: tuple
    kind: str
    side: int
    centre: tuple
    half: tuple
    reach: tuple
    pieces: tuple

    @cached_property
    def rim(self) -> _Rim:
        return _Rim.of(self.centre, self.half, self.reach)


def donor_set(host: HostWindow) -> DonorSet | None:
    """The DonorSet of a vanilla window, None when it has no crack and shard set,
    no area, or holds panes on both sides of the car."""
    if not host.overlay or host.side is None or host.rim is None:
        return None
    ha, hb, _ = host._axes
    from dsfforza import _accel

    pieces = None
    if _accel.load() is not None:
        import numpy as np

        pieces = _accel.glass_donor_pieces(
            np.array([tri[0] for tri in host.overlay], dtype=np.float64), ha, hb, PIECE_STEP
        )
    if pieces is None:
        flat = [[(_dot(p, ha), _dot(p, hb)) for p in tri[0]] for tri in host.overlay]
        pieces = []
        for piece in host.pieces:
            corners = [c for n in piece for c in flat[n]]
            gs, gt = sum(x for x, _ in corners) / len(corners), sum(y for _, y in corners) / len(corners)
            r2 = sum((x - gs) ** 2 + (y - gt) ** 2 for x, y in corners) / len(corners)
            pieces.append((gs, gt, len(corners), r2))
    rim = host.rim
    return DonorSet(
        host.car, tuple(host.s9), host.kind, host.side, rim.centre, rim.half, tuple(rim.reach), tuple(pieces)
    )


def _mismatch_metrics(donor: DonorSet, rim: _Rim) -> tuple[float, float, float]:
    """(rms_m, dropped_share, norm_rms): metre RMS corner move, share of corners
    whose piece crosses the window's centre, and dimensionless RMS corner move
    in the target pane's unit-box coordinates (`[-1, +1] x [-1, +1]`, matching
    `_Rim.polar`, where 1 is the centre-to-rim half-extent along each axis).

    For a corner at offset `(r_s, r_t)` from its piece centroid rotated by `phi`,
    the mean squared unit-box move is `(ds / hs)^2 + (dt / ht)^2 +
    (1 - cos phi) * r^2 * (1/hs^2 + 1/ht^2)` (with `r^2 = mean(r_s^2 + r_t^2)`).
    When `norm_rms > 1`, moving the donor's rigid pieces displaces corners on
    average by more than the target pane's own half-extent from rim to centre.
    Leave-one-out across all 526 vanilla donors >= `MIN_WINDOW_AREA` in
    `dngvehicles.sp` gives `0 / 526` over 1.0 (max front 0.192, rear 0.499,
    side 0.635)."""
    hrim = donor.rim
    inv_hs2 = 1.0 / (rim.half[0] * rim.half[0])
    inv_ht2 = 1.0 / (rim.half[1] * rim.half[1])
    rot_scale = inv_hs2 + inv_ht2
    total = squared = norm_sq = dropped = 0.0
    for gs, gt, n, r2 in donor.pieces:
        along, gp, turn = _carry(hrim, rim, (gs, gt))
        ds = (gp[0] - rim.centre[0]) - (gs - hrim.centre[0])
        dt = (gp[1] - rim.centre[1]) - (gt - hrim.centre[1])
        one_minus_cos = 1.0 - math.cos(turn)
        squared += n * (ds * ds + dt * dt + 2.0 * one_minus_cos * r2)
        norm_sq += n * (ds * ds * inv_hs2 + dt * dt * inv_ht2 + one_minus_cos * r2 * rot_scale)
        total += n
        dropped += n * (along < 0)
    return math.sqrt(squared / total), dropped / total, math.sqrt(norm_sq / total)


def mismatch(donor: DonorSet, rim: _Rim) -> tuple[float, float]:
    """(RMS distance, metres, by which moving the donor's set onto a window with rim
    `rim` moves its crack and shard corners; share of the corners whose piece goes
    past the window's centre and is left out).

    The move is _overlay's: each piece goes rigidly to the same direction and depth
    inside the rim (_carry). A corner at r from its piece's centroid moves by the
    centroid's shift d (relative to the windows' box centres) plus the turn phi of
    r, so over a piece's corners, whose r average 0, the mean squared move is
    |d|^2 + 2 (1 - cos phi) mean |r|^2. A window of the donor's own shape moves
    nothing (0); a larger, smaller or differently shaped one moves the pieces with
    its rim and turns them with its aspect. Left-out pieces count with the move
    that takes them past the centre."""
    rms, dropped, _ = _mismatch_metrics(donor, rim)
    return rms, dropped


class Donors:
    """The vanilla windows a port's converted windows choose their crack and shard sets
    from (DonorSet), and which of them this port has taken: a set goes to one window of
    the port only, as no vanilla interior carries one set on two windows. One Donors per
    port, shared by its InteriorGlass (the cockpit's sections, then the shell's).
    `windows`: HostWindows to choose from (tests; host_kinds is applied per car);
    `sets` and `load` ((car, s9) -> HostWindow): donor_library's. `eye_z`: the
    driver's eye (InteriorGlass._kind); None puts no side glass behind it."""

    def __init__(
        self,
        windows: list[HostWindow] | None = None,
        sets: list[DonorSet] | None = None,
        load=None,
        eye_z: float | None = None,
        eye_dsf: tuple[float, float, float] | None = None,
        occluders=None,
    ):
        if eye_z is None and eye_dsf is not None:
            eye_z = float(eye_dsf[2])
        self.eye_z = eye_z
        self.eye_dsf = tuple(float(c) for c in eye_dsf) if eye_dsf is not None else None
        self.occluders = occluders
        self.taken: set[tuple] = set()
        self._windows: dict[tuple, HostWindow] = {}
        if windows is not None:
            by_car: dict = defaultdict(list)
            for w in windows:
                by_car[w.car].append(w)
            for ws in by_car.values():
                if any(not w.kind for w in ws):
                    host_kinds(ws)
            sets = []
            for w in windows:
                d = donor_set(w)
                if d is not None:
                    sets.append(d)
                    self._windows[(d.car, d.s9)] = w
        self.sets = sets or []
        self._load = load

    def fresh(
        self,
        eye_z: float | None = None,
        *,
        eye_dsf: tuple[float, float, float] | None = None,
        occluders=None,
    ) -> Donors:
        """The same windows, none taken, for one conversion attempt whose driver's eye
        is at z = eye_z (DSF model space, as the converted glass), optionally with the
        full 3D `eye_dsf` and opaque kind-1 `occluders` for windscreen rim trimming."""
        if eye_z is None and eye_dsf is not None:
            eye_z = float(eye_dsf[2])
        out = Donors(sets=self.sets, load=self._load, eye_z=eye_z, eye_dsf=eye_dsf, occluders=occluders)
        out._windows = self._windows
        return out

    def candidates(self, kind: str, side: int) -> list[DonorSet]:
        return [d for d in self.sets if d.kind == kind and d.side == side and (d.car, d.s9) not in self.taken]

    def window(self, donor: DonorSet) -> HostWindow:
        key = (donor.car, donor.s9)
        if key not in self._windows:
            self._windows[key] = self._load(*key)
        return self._windows[key]


_LIBRARY: dict = {}  # cache key -> (DonorSets, {car: interior entry}, {car: exterior entry}, OrderedDict loaded)
_LOADED_HOSTS_MAX = 32
_GLASS_SOURCE_DIGEST_CACHE: list[bytes] = []


def _glass_source_digest() -> bytes:
    if not _GLASS_SOURCE_DIGEST_CACHE:
        import hashlib

        _GLASS_SOURCE_DIGEST_CACHE.append(hashlib.blake2b(Path(__file__).read_bytes(), digest_size=16).digest())
    return _GLASS_SOURCE_DIGEST_CACHE[0]


def _donor_cache_dir() -> Path | None:
    import os

    value = os.environ.get(DONOR_CACHE_ENV, "")
    if value.lower() == "off":
        return None
    return Path(value) if value else REPO / "out" / "cache" / "glass-donors"


def clear_loaded() -> None:
    """Drop per-car cached donor HostWindow/_Pane/_Rim objects while keeping the compact DonorSet list."""
    for _, _, _, loaded in _LIBRARY.values():
        loaded.clear()


def _collect_interior_glass_arrays(stream, int_vehc):
    import numpy as np

    from dsfforza.convert.damage import load_mesh
    from dsfforza.formats import vehicle_mesh as vm

    mesh = load_mesh(stream, int_vehc)
    chosen = {k for lod in mesh.parts[0].lods if lod.mask == 64 for k in lod.submodels}
    vb_cache: dict = {}
    pos_parts: dict[tuple[int, int], list] = defaultdict(list)
    uv_parts: dict[tuple[int, int], list] = defaultdict(list)
    for k in sorted(chosen):
        sub = mesh.submodels[k]
        vb = mesh.vertex_buffers.get(sub.vertex_buffer)
        if sub.material != INTERIOR_GLASS or vb is None:
            continue
        tris = vm.submodel_tris(mesh, sub)
        if not len(tris):
            continue
        cached = vb_cache.get(vb.uid)
        if cached is None:
            pos_arr = vm.element_array(vb, vb.elements[0])[:, :3].astype(np.float64) * vm.POSITION_SCALE
            uv_arr = vm.element_array(vb, vb.element(8))[:, :2].astype(np.float64)
            s9_arr = vm.element_array(vb, vb.element(9))[:, :2]
            cached = (pos_arr, uv_arr, s9_arr)
            vb_cache[vb.uid] = cached
        pos_arr, uv_arr, s9_arr = cached
        t_pos, t_uv, t_s9 = pos_arr[tris], uv_arr[tris], s9_arr[tris[:, 0]]
        keys_i = t_s9[:, 0].astype(np.int32) * 65536 + t_s9[:, 1].astype(np.int32)
        uniq = np.unique(keys_i)
        if len(uniq) == 1:
            key = (int(t_s9[0, 0]), int(t_s9[0, 1]))
            pos_parts[key].append(t_pos)
            uv_parts[key].append(t_uv)
        else:
            for uk in uniq.tolist():
                sel = keys_i == uk
                key = (uk >> 16, uk & 0xFFFF)
                pos_parts[key].append(t_pos[sel])
                uv_parts[key].append(t_uv[sel])
    return pos_parts, uv_parts


def _collect_exterior_glass_arrays(stream, ext_vehc, wanted: set[tuple[int, int]]):
    import numpy as np

    from dsfforza.convert.damage import load_mesh
    from dsfforza.formats import vehicle_mesh as vm

    ext_parts: dict[tuple[int, int], list] = defaultdict(list)
    if ext_vehc is None:
        return ext_parts
    emesh = load_mesh(stream, ext_vehc)
    echosen = {k for lod in emesh.parts[0].lods if lod.mask == 2 for k in lod.submodels}
    evb_cache: dict = {}
    for k in sorted(echosen):
        sub = emesh.submodels[k]
        vb = emesh.vertex_buffers.get(sub.vertex_buffer)
        if sub.material not in EXTERIOR_GLASS or vb is None:
            continue
        tris = vm.submodel_tris(emesh, sub)
        if not len(tris):
            continue
        cached = evb_cache.get(vb.uid)
        if cached is None:
            pos_arr = vm.element_array(vb, vb.elements[0])[:, :3].astype(np.float64) * vm.POSITION_SCALE
            s9_arr = vm.element_array(vb, vb.element(9))[:, :2]
            cached = (pos_arr, s9_arr)
            evb_cache[vb.uid] = cached
        pos_arr, s9_arr = cached
        t_s9 = s9_arr[tris[:, 0]]
        keys_i = t_s9[:, 0].astype(np.int32) * 65536 + t_s9[:, 1].astype(np.int32)
        uniq = np.unique(keys_i)
        if len(uniq) == 1:
            key = (int(t_s9[0, 0]), int(t_s9[0, 1]))
            if key in wanted:
                ext_parts[key].append(pos_arr[tris])
        else:
            t_pos = pos_arr[tris]
            for uk in uniq.tolist():
                key = (uk >> 16, uk & 0xFFFF)
                if key in wanted:
                    ext_parts[key].append(t_pos[keys_i == uk])
    return ext_parts


def _arr_is_sideways(pts_a) -> bool:
    import numpy as np

    if not len(pts_a):
        return False
    c = np.cross(pts_a[:, 1] - pts_a[:, 0], pts_a[:, 2] - pts_a[:, 0])
    ax, ay, az = float(np.abs(c[:, 0]).sum()), float(np.abs(c[:, 1]).sum()), float(np.abs(c[:, 2]).sum())
    if ax >= max(ay, az):
        return True
    if ax <= az:
        return False
    xs = pts_a[:, :, 0].mean(axis=1)
    return not (float(xs.min()) < 0.0 < float(xs.max()))


def _arr_spans_centre(pts_a) -> bool:
    if not len(pts_a):
        return False
    xs = pts_a[:, :, 0]
    return float(xs.min()) < 0.0 < float(xs.max())


def _arr_match_ext(ext_a, *, sideways: bool, side: int | None):
    import numpy as np

    c = np.cross(ext_a[:, 1] - ext_a[:, 0], ext_a[:, 2] - ext_a[:, 0])
    ax, ay, az = np.abs(c[:, 0]), np.abs(c[:, 1]), np.abs(c[:, 2])
    sw = ax >= np.maximum(ay, az)
    facing = (sw | (ax > az)) if sideways else ~sw
    if side:
        facing = facing & ((ext_a[:, :, 0].sum(axis=1) > 0.0) == (side > 0))
    return ext_a[facing]


def _arr_compute_side(pts_a, *, sideways: bool) -> int | None:
    if not sideways:
        return 0
    xs = pts_a[:, :, 0].mean(axis=1)
    if float(xs.min()) < -SIDE_SPLIT and float(xs.max()) > SIDE_SPLIT:
        return None
    return 1 if float(pts_a[:, :, 0].mean()) > 0.0 else -1


def _arr_slot_axes(pane_pts, *, sideways: bool):
    import numpy as np

    slot = "side_front" if sideways else "windscreen"
    c = np.cross(pane_pts[:, 1] - pane_pts[:, 0], pane_pts[:, 2] - pane_pts[:, 0])
    m = pane_pts.mean(axis=1)
    flip = c[:, 0] * m[:, 0] + c[:, 1] * (0.3 * m[:, 1]) + c[:, 2] * (0.5 * m[:, 2]) < 0.0
    signed = np.where(flip[:, None], -c, c)
    # Sequential float64 sum matches SlotMapper._frame exactly.
    nx = ny = nz = 0.0
    for row in signed.tolist():
        nx += row[0]
        ny += row[1]
        nz += row[2]
    normal = _unit((nx, ny, nz)) or (0.0, 1.0, 0.0)
    along = (1.0, 0.0, 0.0) if slot in ("windscreen", "rear") else (0.0, 0.0, -1.0)
    a_axis = _unit(_sub(along, tuple(normal[i] * _dot(along, normal) for i in range(3))))
    if a_axis is None:
        along = (1.0, 0.0, 0.0)
        a_axis = _unit(_sub(along, tuple(normal[i] * _dot(along, normal) for i in range(3)))) or (1.0, 0.0, 0.0)
    b_axis = _unit(_cross(normal, a_axis)) or (0.0, -1.0, 0.0)
    down = -b_axis[1] if abs(b_axis[1]) > 0.2 else -b_axis[2]
    if down < 0:
        b_axis = (-b_axis[0], -b_axis[1], -b_axis[2])
    return a_axis, b_axis, normal


def _arr_overlay_mask(uv_a):
    tol = 0.001
    u, v = uv_a[:, :, 0], uv_a[:, :, 1]
    in_strip = (
        (u >= -tol).all(axis=1)
        & (u <= 0.125 + tol).all(axis=1)
        & (v >= -tol).all(axis=1)
        & (v <= 0.25 + tol).all(axis=1)
    )
    is_surface = in_strip & (v.max(axis=1) <= 0.0625 + tol)
    is_crack = in_strip & ~is_surface & (u.max(axis=1) <= 0.0625 + tol) & (v.min(axis=1) >= 0.125 - tol)
    is_sdull = in_strip & ~is_surface & ~is_crack & (v.min(axis=1) >= 0.0625 - tol) & (v.max(axis=1) <= 0.125 + tol)
    is_sbright = (
        in_strip
        & ~is_surface
        & ~is_crack
        & ~is_sdull
        & (u.min(axis=1) >= 0.0625 - tol)
        & (v.min(axis=1) >= 0.125 - tol)
    )
    return is_crack | is_sdull | is_sbright


def _build_donor_window_record(s9: tuple[int, int], pts_a, uv_a, ext_raw) -> dict:
    ov_mask = _arr_overlay_mask(uv_a)
    ov_count = int(ov_mask.sum())
    if ext_raw is not None and ov_count == len(pts_a):
        probe_ext = ext_raw
        if not _arr_spans_centre(pts_a):
            cx = float(pts_a[:, :, 0].mean())
            same_side = (ext_raw[:, :, 0].sum(axis=1) > 0.0) == (cx > 0.0)
            if same_side.any():
                probe_ext = ext_raw[same_side]
        probe_sw = _arr_is_sideways(probe_ext)
        probe_side = _arr_compute_side(pts_a, sideways=probe_sw)
        matched_ext = _arr_match_ext(ext_raw, sideways=probe_sw, side=probe_side)
        pane_pts = matched_ext if len(matched_ext) else pts_a
        sideways = _arr_is_sideways(pane_pts)
        side = _arr_compute_side(pts_a, sideways=sideways)
    else:
        pane_pts = pts_a
        sideways = _arr_is_sideways(pane_pts)
        side = _arr_compute_side(pts_a, sideways=sideways)
        matched_ext = _arr_match_ext(ext_raw, sideways=sideways, side=side) if ext_raw is not None else None
    a_axis, b_axis, normal = _arr_slot_axes(pane_pts, sideways=sideways)
    return {
        "s9": s9,
        "pts": pts_a,
        "ov_mask": ov_mask,
        "ov_count": ov_count,
        "pane_pts": pane_pts,
        "ext": matched_ext,
        "sideways": sideways,
        "side": side,
        "axes": (a_axis, b_axis),
        "normal": normal,
        "centre_z": float(pts_a[:, :, 2].mean()),
    }


_HOST_WINDOWS_DEFAULT = host_windows


def _donor_sets_for_car(stream, int_vehc, car: int, ext_vehc) -> list[DonorSet]:
    """Fast vectorized DonorSet extraction for one vanilla car, matching
    `[d for w in host_windows(...) if (d := donor_set(w)) is not None]` bit-for-bit."""
    import numpy as np

    from dsfforza import _accel

    if _accel.load() is None or not hasattr(int_vehc, "children") or host_windows is not _HOST_WINDOWS_DEFAULT:
        return [d for w in host_windows(stream, int_vehc, car, ext_vehc) if (d := donor_set(w)) is not None]

    pos_parts, uv_parts = _collect_interior_glass_arrays(stream, int_vehc)
    if not pos_parts:
        return []
    ext_parts = _collect_exterior_glass_arrays(stream, ext_vehc, set(pos_parts))

    win_records = []
    for s9 in sorted(pos_parts):
        pts_a = pos_parts[s9][0] if len(pos_parts[s9]) == 1 else np.concatenate(pos_parts[s9], axis=0)
        uv_a = uv_parts[s9][0] if len(uv_parts[s9]) == 1 else np.concatenate(uv_parts[s9], axis=0)
        ext_raw = (
            (ext_parts[s9][0] if len(ext_parts[s9]) == 1 else np.concatenate(ext_parts[s9], axis=0))
            if s9 in ext_parts
            else None
        )
        win_records.append(_build_donor_window_record(s9, pts_a, uv_a, ext_raw))

    ahead = [r for r in win_records if not r["sideways"] and r["normal"][2] > 0]
    cands = [r for r in ahead if _arr_spans_centre(r["pane_pts"])] or ahead
    front = max(cands, key=lambda r: r["centre_z"], default=None)

    out: list[DonorSet] = []
    for r in win_records:
        if r["ov_count"] == 0 or r["side"] is None:
            continue
        kind = "side" if r["sideways"] else ("front" if r is front else "rear")
        a_axis, b_axis = r["axes"]
        non_ov, ext_m = r["pts"][~r["ov_mask"]], r["ext"]
        if len(non_ov) and ext_m is not None and len(ext_m):
            glass_pts = np.concatenate((non_ov, ext_m), axis=0)
        elif len(non_ov):
            glass_pts = non_ov
        elif ext_m is not None and len(ext_m):
            glass_pts = ext_m
        else:
            glass_pts = r["pts"]
        fast_rim = _accel.glass_window_rim(glass_pts, a_axis, b_axis, CELL, RIM_BINS)
        if fast_rim is None or not fast_rim[0]:
            continue
        _, centre, half, reach = fast_rim
        pieces = _accel.glass_donor_pieces(r["pts"][r["ov_mask"]], a_axis, b_axis, PIECE_STEP)
        if pieces is None:
            continue
        out.append(DonorSet(car, r["s9"], kind, r["side"], centre, half, tuple(reach), tuple(pieces)))
    return out


def _parse_vehc_mesh_only(stream, orig):
    """Parse only NONR (depth=0, for MODL) and MDXN/DRSP/{VXCK,IXCK,SBMC} (skipping MACO/TEXC/SBAK)."""
    from dsfforza.formats.chnk import parse_entry

    if getattr(parse_entry, "__module__", "") != "dsfforza.formats.chnk":
        return parse_entry(stream, orig)
    vehc = parse_entry(stream, orig, depth=0)
    new_kids = []
    for c in vehc.children:
        if c.tag == "NONR":
            new_kids.append(parse_entry(stream, c, depth=0))
        elif c.tag == "MDXN":
            mdxn = parse_entry(stream, c, depth=1)
            for drsp in mdxn.children:
                if drsp.tag != "DRSP" or drsp.children is None:
                    continue
                drsp.children = [
                    parse_entry(stream, sub, depth=0) if sub.tag in ("VXCK", "IXCK", "SBMC") else sub
                    for sub in drsp.children
                ]
            new_kids.append(mdxn)
        else:
            new_kids.append(c)
    vehc.children = new_kids
    return vehc


def donor_library(stream) -> Donors:
    """Every vanilla interior window with a crack and shard set (DonorSet), from the
    vanilla archive `stream` (dngvehicles.sp). The sets take about a minute to make
    and depend only on the archive and this file, so they are kept in
    out/cache/glass-donors under a key of both (the archive by size and modification
    time), and in memory for the process. Files are written under a temporary name and
    renamed: parallel workers may write the same key but never read half a file."""
    import hashlib
    import os
    import pickle
    from collections import OrderedDict

    from dsfforza.formats.chnk import mapped_view
    from dsfforza.formats.vehicles import open_shallow

    st = os.fstat(stream.fileno())
    h = hashlib.blake2b(digest_size=12)
    h.update(f"{DONOR_CACHE_VERSION} {sys.version_info[:2]} {st.st_size} {st.st_mtime_ns}".encode())
    h.update(_glass_source_digest())
    key = h.hexdigest()
    if key not in _LIBRARY:
        # Shallow depth=0 root + SSIC only: avoids duplicating a 60 MiB parsed tree of the
        # entire vanilla archive in worker memory; individual donor VEHC entries are read on demand.
        with mapped_view(stream) as mstream:
            root_entries, _, records = open_shallow(mstream, ssic_depth=2)
            interiors = {sid - 1000: root_entries[i] for sid, i, kind in records if kind == 1}
            exteriors = {sid - 2000: root_entries[i] for sid, i, kind in records if kind == 2}
            folder = _donor_cache_dir()
            path = folder / f"{key}.pkl" if folder else None
            sets = None
            if path is not None and path.exists():
                with contextlib.suppress(OSError, pickle.UnpicklingError, EOFError):
                    sets = pickle.loads(path.read_bytes())
            if sets is None:
                sets = [
                    d
                    for car in sorted(interiors)
                    for d in _donor_sets_for_car(
                        mstream,
                        _parse_vehc_mesh_only(mstream, interiors[car]),
                        car,
                        _parse_vehc_mesh_only(mstream, exteriors[car]) if car in exteriors else None,
                    )
                ]
                if path is not None:
                    from dsfforza.build import _fs

                    with contextlib.suppress(OSError):
                        _fs.write_atomic(path, pickle.dumps(sets))
        _LIBRARY[key] = (sets, interiors, exteriors, OrderedDict())
    sets, interiors, exteriors, loaded = _LIBRARY[key]

    def load(car, s9):
        hit = loaded.get(car)
        if hit is not None:
            loaded.move_to_end(car)
        else:
            ext_orig = exteriors.get(car)
            with mapped_view(stream) as mstream:
                windows = host_windows(
                    mstream,
                    _parse_vehc_mesh_only(mstream, interiors[car]),
                    car,
                    _parse_vehc_mesh_only(mstream, ext_orig) if ext_orig is not None else None,
                )
            hit = {tuple(w.s9): w for w in windows}
            loaded[car] = hit
            while len(loaded) > _LOADED_HOSTS_MAX:
                loaded.popitem(last=False)
        return hit[s9]

    return Donors(sets=list(sets), load=load)


class InteriorGlass:
    """Interior (cockpit) glass laid out like vanilla interiors (see above).

    Feed every glass triangle of the entry with `add` (DSF positions, normals,
    sky terms, s9 bytes); `triangles()` then gives, per window (SlotMapper
    group): the surface (smear rows, planar per window; the windscreen's
    centre cut out; side glass behind the driver's eye on its exterior slot
    instead, as vanilla draws it), and the crack and shard layers of the vanilla window it
    takes them from (`host`: a Donors, donor_library's, or a list of
    HostWindows to choose from), all bound to the window's own s9 so they
    follow its panel's crack state. A Donors shared by several InteriorGlass
    (the cockpit's sections, then the shell's) gives each vanilla window to one
    window. Every donor triangle that lands on its window is kept, seen from
    the driver's eye or not: the donor draws all its own window layers."""

    def __init__(
        self,
        host: Donors | list[HostWindow] | None = None,
        *,
        eye_dsf: tuple[float, float, float] | None = None,
        occluders=None,
    ):
        self.frames = SlotMapper()
        self.items: dict[str, list] = defaultdict(list)
        self.donors = host if isinstance(host, Donors) else Donors(windows=list(host or []))
        self.eye_dsf = tuple(float(c) for c in eye_dsf) if eye_dsf is not None else self.donors.eye_dsf
        self.occluders = occluders if occluders is not None else self.donors.occluders
        self.report: dict[str, dict] = {}

    def add(self, section: str, pts, normals, skies, s9: bytes, material: str | None = None) -> str:
        group = self.frames.add(section, pts, material)
        self.items[group].append((tuple(pts), tuple(normals), tuple(skies), s9))
        return group

    def panes(self) -> dict[str, _Pane]:
        """Each window (group) in its own plane."""
        panes = {}
        for group in sorted(self.items):
            _, a_axis, b_axis, *_ = self.frames._frame(group)
            panes[group] = _Pane(self.items[group], a_axis, b_axis, self.frames.normal(group))
        return panes

    def _rim(self, group: str, pane: _Pane) -> _Rim:
        """Rim used to match and place crack/shard overlays on `group`: for the
        front windscreen, ray-trimmed from `eye_dsf` against opaque kind-1
        `occluders` so overlays hug the true visible daylight opening instead of
        being buried behind ceramic frits, pillars, headliners, cowls, or banners."""
        if (
            self.eye_dsf is not None
            and self.occluders is not None
            and "/lamp/" not in group
            and self.frames.slot(group) == "windscreen"
        ):
            coords = _ray_trim_cells(pane, self.eye_dsf, self.occluders)
            if coords is not None:
                return _Rim(pane, coords=coords)
        return _Rim(pane)

    def triangles(self) -> list[tuple[list, str]]:
        """[(three (position, uv, normal, sky, s9) vertices, region)], region a
        key of INTERIOR_BLOCKS, or "slot:<name>" for the surface of side glass
        behind the driver's eye (on its exterior slot, _window)."""
        panes = self.panes()
        eligible = {
            g: pane for g, pane in panes.items() if "/lamp/" not in g and pane.area >= MIN_WINDOW_AREA and pane.rim
        }
        rims = {g: self._rim(g, pane) for g, pane in eligible.items()}
        donors = self._match(eligible, rims=rims)
        out = []
        for group in sorted(self.items):
            out += self._window(group, panes[group], donors.get(group), rim=rims.get(group))
        return out

    def _window(self, group: str, pane: _Pane, donor: tuple | None, *, rim: _Rim | None = None) -> list:
        from collections import Counter

        items = self.items[group]
        _, a_axis, b_axis, s0, s1, t0, t1 = self.frames._frame(group)
        slot = self.frames.slot(group)
        ws, wt = max(s1 - s0, 1e-6), max(t1 - t0, 1e-6)
        u0, u1, v0, v1 = SMEAR_RECT
        k = min((u1 - u0) / ws, (v1 - v0) / wt)  # isotropic: the smear's clouds keep their shape
        uc, vc, sc, tc = (u0 + u1) / 2, (v0 + v1) / 2, (s0 + s1) / 2, (t0 + t1) / 2

        def surface_uv(p):
            s, t = _dot(p, a_axis), _dot(p, b_axis)
            return (min(u1, max(u0, uc + (s - sc) * k)), min(v1, max(v0, vc + (t - tc) * k)))

        region = "surface"
        behind = self._behind_eye(group)
        if behind:
            # Side glass behind the driver's eye: the window's own exterior slot, mapped
            # as the exterior glass (SlotMapper), whose bands 1-3 crack and shatter.
            # Vanilla draws 66 of its 74 such interior windows on the exterior slots,
            # most with the very UVs of the exterior glass on the same panel record
            # (research/vehicle-model.md, "Side glass behind the driver's eye").
            def surface_uv(p):
                return self.frames.uv(group, p)

            region = "slot:" + slot

        lamp = "/lamp/" in group
        s9 = Counter(it[3] for it in items).most_common(1)[0][0]
        cut = slot == "windscreen" and not lamp and not behind and pane.area >= WINDSCREEN_OPEN_AREA
        lo, hi, top = WINDSCREEN_OPEN
        cuts = [
            lambda p: (_dot(p, a_axis) - s0) / ws - lo,
            lambda p: hi - (_dot(p, a_axis) - s0) / ws,
            lambda p: (_dot(p, b_axis) - t0) / wt - top,
        ]
        out, kept = [], 0.0
        for pts, normals, skies, tri_s9 in items:
            polys = [list(zip(pts, normals, skies))]
            if cut:  # keep the frame: left of lo, right of hi, above top; drop the rest
                frame, rest = [], polys[0]
                for f in cuts:
                    if rest is None:
                        break
                    piece, rest = _split(rest, f)
                    if piece:
                        frame.append(piece)
                polys = frame
            for poly in polys:
                for n in range(1, len(poly) - 1):
                    tri = (poly[0], poly[n], poly[n + 1])
                    out.append(([(p, surface_uv(p), nrm, sky, tri_s9) for p, nrm, sky in tri], region))
                    c = _cross(_sub(tri[1][0], tri[0][0]), _sub(tri[2][0], tri[0][0]))
                    kept += 0.5 * math.sqrt(_dot(c, c))
        info = {
            "slot": slot,
            "surface": region,
            "s9": list(s9[:2]),
            "area": round(pane.area, 3),
            "surface_m2": round(kept, 3),
            "triangles_in": len(items),
        }
        self.report[group] = info
        if donor is None:
            return out
        chosen, rms = donor
        overlay = self._overlay(pane, self.donors.window(chosen), s9, rim=rim)
        if not overlay:
            return out
        regions = Counter(region for _, region in overlay)
        info.update(
            {
                "host_window": list(chosen.s9),
                "donor_car": chosen.car,
                "donor_rms_mm": round(rms * 1000, 1),
                "crack_triangles": regions["crack"],
                "shard_triangles": regions["shard_dull"] + regions["shard_bright"],
            }
        )
        return out + overlay

    def _is_side(self, group: str) -> bool:
        """Whether `group` is a side window (not roof glass, a lamp cover, a
        windscreen or a rear window).

        Unnamed sections and conventional side glass satisfy `_sideways`
        (`ax >= max(ay, az)`). Forza's named side-window sections
        (`glassLF/RF/LM/RM/LR/RR`, `lexan*`) also include steeply sloped
        gullwing/canopy side windows whose inward tumblehome exceeds 45 deg
        (`ay > ax`; vanilla Countach 210 door windows sit at 52.7 deg and Diablo
        211 quarter lights at 48.4 deg, #766). Rotating a side window inward
        around z trades `ax` for `ay` while keeping `ax > az`, and each pane lies
        on one side of the car's `x = 0` centreline — excluding Forza's misnamed
        non-side sections (front headlight covers on FER_2_312PB_72, forward aero
        deflectors on MER_SLRStirlingMoss_10, and centreline-spanning rear
        bulkheads on FOR_GT_05 and ALF_33Stradale_68, all with `az > ax`) as well
        as `glassT`/`lexanT` roof glass."""
        if "/roof" in group or "/lamp/" in group:
            return False
        if self.frames.slot(group) in ("windscreen", "rear"):
            return False
        key = glass_name(group.split("/", 1)[0])
        if key == "glasst":
            return False
        tris = [it[0] for it in self.items[group]]
        if not tris:
            return False
        if _sideways(tris):
            return True
        if key not in _SIDE_SECTIONS:
            return False
        return _sloped_side(tris)

    def _kind(self, group: str) -> tuple[str, int] | None:
        """(kind, side) of the vanilla windows a converted window takes its set from:
        ("front", 0) for the windscreen, ("rear", 0) for the rear window, ("side", +1
        left or -1 right) for side glass; None for roof glass, lamp covers, and side
        glass whose front edge is behind the driver's eye (Donors.eye_z), which takes
        none. SlotMapper's windscreen/rear slot (Forza's glassF/lexanF and glassR/lexanR
        section names, or facing on unnamed sections) runs before `_is_side` so a
        wraparound windscreen like JAG_DType_56's glassF aeroscreen stays "front" (#614).
        Vanilla gives a set to 267 of the 286 side windows that reach the eye or lie
        ahead of it (the 19 others are mostly passenger doors of vans and buses whose
        driver's door has one) and to 2 of the 74 wholly behind it, 66 of which
        sample the exterior glass's slots instead (_window); 141 of 144 windscreens and
        117 of 138 rear windows have one (research/vehicle-model.md, "Which vanilla
        window a converted window takes its set from"). Forza's section names don't
        say it: a vent window is glassLF and the door beside the driver glassLM."""
        if "/roof" in group or "/lamp/" in group:
            return None
        kind = {"windscreen": "front", "rear": "rear"}.get(self.frames.slot(group))
        if kind is not None:
            return kind, 0
        if self._is_side(group):
            if self._behind_eye(group):
                return None
            tris = [it[0] for it in self.items[group]]
            x = sum(p[0] for t in tris for p in t)
            return "side", 1 if x > 0 else -1
        return None

    def _behind_eye(self, group: str) -> bool:
        """Side glass (no lamp cover, no roof glass, no windscreen/rear) whose front edge
        is behind the driver's eye (Donors.eye_z; never without an eye)."""
        eye = self.donors.eye_z
        if eye is None or not self._is_side(group):
            return False
        return max(p[2] for it in self.items[group] for p in it[0]) < eye

    def _match(
        self, panes: dict[str, _Pane], *, rims: dict[str, _Rim] | None = None
    ) -> dict[str, tuple[DonorSet, float]]:
        """Window group -> (the vanilla window whose cracks and shards it takes, the
        RMS move in metres): of the vanilla windows of its kind and side not yet
        taken (_kind, Donors) whose unit-box normalized RMS corner move does not
        exceed 1.0 (`_mismatch_metrics`, so rigid transport does not displace
        corners on average past the target pane's centre), the one whose set the
        move onto this window changes least (mismatch). Pairs go best first, and
        each vanilla window to one window."""
        pairs = []
        for group, pane in panes.items():
            kind = self._kind(group)
            if kind is None:
                continue
            rim = rims[group] if rims is not None and group in rims else self._rim(group, pane)
            for d in self.donors.candidates(*kind):
                rms, _, nrms = _mismatch_metrics(d, rim)
                if nrms <= 1.0:
                    pairs.append((rms, group, -1 if d.car is None else d.car, d.s9, d))
        out = {}
        for rms, group, _, _, d in sorted(pairs, key=lambda t: t[:4]):
            if group not in out and (d.car, d.s9) not in self.donors.taken:
                out[group] = (d, rms)
                self.donors.taken.add((d.car, d.s9))
        return out

    def _overlay(self, pane: _Pane, host: HostWindow, s9, *, rim: _Rim | None = None) -> list:
        """The host window's crack and shard triangles on this window. They move
        as their host pieces (_pieces: triangles joined by shared vertices), each
        piece as one rigid body, as vanilla moves them between windows. A piece
        goes to the same direction from the window's centre (in units of the
        box's half extents, so corners go to corners) at the same depth inside
        the rim, in metres, both taken at the piece's centroid, turned with that
        direction; then its triangles are lifted onto the glass. A piece deeper
        than a smaller window reaches (past its centre) is left out; so is a
        triangle that reaches further past this window's glass than it reached
        past its own window's glass (HostWindow.overhang): vanilla's shards are
        rooted at the glass's edge and reach over the frame, by 3 to 7 mm at the
        median and up to 13 cm, so the glass alone is not the window's extent
        (research/vehicle-model.md, "How far a set reaches past its window").

        Each vertex keeps the host's normal, turned with its piece (_turn_normal):
        vanilla stores on every crack and shard vertex the facing of its own
        triangle, which is the inward side on two thirds of the windscreen
        shards, and the glass shader's lighting, Fresnel and reflection all
        read it. And each vertex keeps its height above its fin's root
        (_fin_heights): vanilla's crack lines and bright shards are fins and slab
        walls standing 3 to 5 mm across the glass, which lifting every corner
        onto the glass flattened to lines (research/vehicle-model.md, "Crack and
        shard fins")."""
        ha, hb, hn = host._axes
        hrim, fin_heights, overhang = host.rim, host.fin_heights, host.overhang
        if hrim is None:
            return []
        if rim is None:
            rim = _Rim(pane)
        # Frames of opposite handedness mirror the plane coordinates, and with them
        # each triangle's facing (_turn_normal).
        flip = _dot(ha, _cross(hb, hn)) * _dot(pane.a, _cross(pane.b, pane.out)) < 0
        host_frame, frame = (ha, hb, hn), (pane.a, pane.b, pane.out)
        out = []
        flat_tris = [[(_dot(p, ha), _dot(p, hb)) for p in tri[0]] for tri in host.overlay]
        cands = []
        past_pts = []
        for piece in host.pieces:
            corners_h = [c for n in piece for c in flat_tris[n]]
            g = (sum(x for x, _ in corners_h) / len(corners_h), sum(y for _, y in corners_h) / len(corners_h))
            along, gp, turn = _carry(hrim, rim, g)
            if along < 0:
                continue  # past the centre of this window: it would cross to the far side
            ct, st = math.cos(turn), math.sin(turn)
            g0, g1, gp0, gp1 = g[0], g[1], gp[0], gp[1]
            for n in piece:
                q = flat_tris[n]
                f0 = (
                    gp0 + ((q[0][0] - g0) * ct - (q[0][1] - g1) * st),
                    gp1 + ((q[0][0] - g0) * st + (q[0][1] - g1) * ct),
                )
                f1 = (
                    gp0 + ((q[1][0] - g0) * ct - (q[1][1] - g1) * st),
                    gp1 + ((q[1][0] - g0) * st + (q[1][1] - g1) * ct),
                )
                f2 = (
                    gp0 + ((q[2][0] - g0) * ct - (q[2][1] - g1) * st),
                    gp1 + ((q[2][0] - g0) * st + (q[2][1] - g1) * ct),
                )
                cent = (sum((f0[0], f1[0], f2[0])) / 3, sum((f0[1], f1[1], f2[1])) / 3)
                cands.append((n, turn, (f0, f1, f2)))
                past_pts.extend((f0, f1, f2, cent))
        if not cands:
            return []
        dists = pane.past_many(past_pts)
        kept = []
        lift_pts = []
        for ci, (n, turn, flat) in enumerate(cands):
            ov = overhang[n]
            base = ci * 4
            if (
                dists[base] > ov[0] + CELL
                or dists[base + 1] > ov[1] + CELL
                or dists[base + 2] > ov[2] + CELL
                or dists[base + 3] > ov[3] + CELL
            ):
                continue
            kept.append((n, turn))
            lift_pts.extend(flat)
        if not kept:
            return []
        lifted = pane.lift_many(lift_pts)
        p_out = pane.out
        for ki, (n, turn) in enumerate(kept):
            c0, c1, c2 = lifted[ki * 3], lifted[ki * 3 + 1], lifted[ki * 3 + 2]
            if c0 is None or c1 is None or c2 is None:
                continue
            tri = host.overlay[n]
            normals = [
                _turn_normal(m, host_frame, frame, turn, flip) for m in (_host_normals(tri) or _own_normals(tri[0]))
            ]
            uvs, skies = tri[1], tri[2]
            heights = fin_heights[n]
            vertices = [
                (
                    (p[0] + h * p_out[0], p[1] + h * p_out[1], p[2] + h * p_out[2]),
                    tuple(uv),
                    nrm,
                    sky,
                    s9,
                )
                for (p, _), uv, sky, nrm, h in zip((c0, c1, c2), uvs, skies, normals, heights)
            ]
            out.append((vertices, interior_block(uvs)))
        return out

    @staticmethod
    def _place(pane: _Pane, tri, q, g, gp, turn, s9, normals, heights, overhang) -> list:
        """One host triangle (plane points q) of a piece moved from g to gp and
        turned by turn, lifted onto the glass and raised off it by each corner's
        height (metres, along the window's outward normal), with the given vertex
        normals; [] where a corner or the centroid lands further outside the glass
        than `overhang` (the host's own, per corner and centroid) lets it, to one
        CELL: the move knows each window's rim to half a cell (_Rim measures it on
        cell centres), so where a piece lands against the true edge is known to a
        cell. With HostWindow.rim measured on HostWindow.glass (#629), vanilla
        sets placed on their own windows' glass lose 0 of 215,734 triangles
        (research/vehicle-model.md, "How far a set reaches past its window")."""
        uvs, skies = tri[1], tri[2]
        flat = []
        for x, y in q:
            d = _rotate((x - g[0], y - g[1]), turn)
            flat.append((gp[0] + d[0], gp[1] + d[1]))
        centroid = (sum(x for x, _ in flat) / 3, sum(y for _, y in flat) / 3)
        if any(pane.past(x) > allowed + CELL for x, allowed in zip((*flat, centroid), overhang)):
            return []
        corners = [pane.lift(c) for c in flat]
        if any(c is None for c in corners):
            return []
        vertices = [
            (tuple(p[i] + h * pane.out[i] for i in range(3)), tuple(uv), nrm, sky, s9)
            for (p, _), uv, sky, nrm, h in zip(corners, uvs, skies, normals, heights)
        ]
        return [(vertices, interior_block(uvs))]


_NEIGHBOR_27 = tuple(itertools.product((-1, 0, 1), repeat=3))


def _fin_heights(tris, outward) -> list[list[float]]:
    """How far each corner of tris (host crack and shard triangles, three points
    each) stands outward (along the window's normal) of its fin's root: of the
    nearest corner it shares a triangle with, 0 where that corner is not lower."""
    if not tris:
        return []
    from dsfforza import _accel

    fast = _accel.glass_fin_heights(tris, outward, PIECE_STEP)
    if fast is not None:
        return fast.tolist()
    inv_step = 1.0 / PIECE_STEP
    keys = [[(round(p[0] * inv_step), round(p[1] * inv_step), round(p[2] * inv_step)) for p in pts] for pts in tris]
    cells: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for n, ks in enumerate(keys):
        for k in ks:
            cells[k].append(n)
    ox, oy, oz = outward
    cells_get = cells.get
    out = []
    for pts, ks in zip(tris, keys):
        heights = []
        for p, (kx, ky, kz) in zip(pts, ks):
            px, py, pz = p
            best_d2 = math.inf
            best_q = None
            for dx, dy, dz in _NEIGHBOR_27:
                ms = cells_get((kx + dx, ky + dy, kz + dz))
                if ms is None:
                    continue
                for m in ms:
                    t_m = tris[m]
                    k_m = keys[m]
                    for j in range(3):
                        kqx, kqy, kqz = k_m[j]
                        if -1 <= kx - kqx <= 1 and -1 <= ky - kqy <= 1 and -1 <= kz - kqz <= 1:
                            continue  # p itself
                        qx, qy, qz = t_m[j]
                        ddx = px - qx
                        ddy = py - qy
                        ddz = pz - qz
                        d2 = ddx * ddx + ddy * ddy + ddz * ddz
                        if d2 < best_d2:
                            best_d2 = d2
                            best_q = (qx, qy, qz)
            if best_q is not None:
                h = (px * ox + py * oy + pz * oz) - (best_q[0] * ox + best_q[1] * oy + best_q[2] * oz)
                heights.append(h if h > 0.0 else 0.0)
            else:
                heights.append(0.0)
        out.append(heights)
    return out


def _host_normals(tri):
    """The host vertex normals of a HostWindow triangle, None when it has none."""
    return tri[3] if len(tri) > 3 and tri[3] is not None else None


def _own_normals(pts):
    """The triangle's own facing (by its winding) at each corner: what vanilla stores
    on its crack and shard vertices (research/vehicle-model.md, "Crack and shard normals")."""
    n = _unit(_cross(_sub(pts[1], pts[0]), _sub(pts[2], pts[0]))) or (0.0, 1.0, 0.0)
    return (n, n, n)


def _turn_normal(m, host_frame, frame, turn, flip):
    """A host normal moved with its piece: its components along the host window's
    frame (u axis, v axis, outward normal), the in-plane part turned by `turn`,
    put back on the converted window's frame. With `flip` (frames of opposite
    handedness: the move is a mirror, which turns every triangle's winding round)
    the normal is reversed too, so it keeps agreeing with its triangle's facing."""
    (ha, hb, hn), (a, b, n) = host_frame, frame
    s, t = _rotate((_dot(m, ha), _dot(m, hb)), turn)
    w = _dot(m, hn)
    sign = -1.0 if flip else 1.0
    return _unit(tuple(sign * (s * a[i] + t * b[i] + w * n[i]) for i in range(3))) or n


_PIECE_BIAS = 1 << 20
_PIECE_LIMIT = _PIECE_BIAS - 2
_HALF_NEIGHBOR_13 = tuple(
    (dx, dy, dz)
    for dx, dy, dz in itertools.product((-1, 0, 1), repeat=3)
    if dx > 0 or (dx == 0 and (dy > 0 or (dy == 0 and dz > 0)))
)
_HALF_NEIGHBOR_13_PACKED = tuple((dx << 42) + (dy << 21) + dz for dx, dy, dz in _HALF_NEIGHBOR_13)


def _pieces_fallback(tris, step: float) -> list[list[int]]:
    parent = list(range(len(tris)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    t_rep: dict[tuple[int, int, int], int] = {}
    t_get = t_rep.get
    for n, tri in enumerate(tris):
        for p in tri:
            tkey = (round(p[0] / step), round(p[1] / step), round(p[2] / step))
            rep = t_get(tkey)
            if rep is None:
                t_rep[tkey] = n
            elif rep != n:
                a, b = root(n), root(rep)
                if a != b:
                    parent[a] = b
    for (kx, ky, kz), rep in t_rep.items():
        for dx, dy, dz in _HALF_NEIGHBOR_13:
            other = t_get((kx + dx, ky + dy, kz + dz))
            if other is not None:
                a, b = root(rep), root(other)
                if a != b:
                    parent[a] = b
    groups: dict[int, list[int]] = defaultdict(list)
    for n in range(len(tris)):
        groups[root(n)].append(n)
    return list(groups.values())


def _pieces_py(tris, step: float) -> list[list[int]]:
    n_tris = len(tris)
    parent = list(range(n_tris))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    bias = _PIECE_BIAS
    limit = _PIECE_LIMIT
    cell_rep: dict[int, int] = {}
    cell_get = cell_rep.get
    for n, tri in enumerate(tris):
        for p in tri:
            kx, ky, kz = round(p[0] / step), round(p[1] / step), round(p[2] / step)
            if not (-limit <= kx <= limit and -limit <= ky <= limit and -limit <= kz <= limit):
                return _pieces_fallback(tris, step)
            key = ((kx + bias) << 42) | ((ky + bias) << 21) | (kz + bias)
            rep = cell_get(key)
            if rep is None:
                cell_rep[key] = n
            elif rep != n:
                a, b = root(n), root(rep)
                if a != b:
                    parent[a] = b

    for key, rep in cell_rep.items():
        for d in _HALF_NEIGHBOR_13_PACKED:
            other = cell_get(key + d)
            if other is not None:
                a, b = root(rep), root(other)
                if a != b:
                    parent[a] = b

    groups: dict[int, list[int]] = defaultdict(list)
    for n in range(n_tris):
        groups[root(n)].append(n)
    return list(groups.values())


def _pieces(tris, step: float = PIECE_STEP) -> list[list[int]]:
    """Indices of tris (three points each, decoded host positions) grouped into
    pieces: triangles that share a vertex (two corners no coordinate of which
    differs by more than one position step) are one piece."""
    n_tris = len(tris)
    if not n_tris:
        return []
    from dsfforza import _accel

    if _accel.load() is not None:
        import numpy as np

        fast = _accel.glass_pieces(np.asarray(tris, dtype=np.float64), step)
        if fast is not None:
            gids, n_groups = fast
            groups_out: list[list[int]] = [[] for _ in range(n_groups)]
            for idx, gid in enumerate(gids.tolist()):
                groups_out[gid].append(idx)
            return groups_out
    return _pieces_py(tris, step)


# --- lint -------------------------------------------------------------------------


def _which_slot(u: float, v: float, tol: float = 0.004) -> str | None:
    for name, (u0, u1, v0, v1) in SLOTS.items():
        if u0 - tol <= u <= u1 + tol and v0 - tol <= v <= v1 + tol:
            return name
    return None


def _glass_triangles(stream, vehc, masks, materials=EXTERIOR_GLASS):
    """(uvs, s9 pairs, points) per glass triangle (`materials`) in part 0 of the given masks."""
    import numpy as np

    from dsfforza.convert.damage import load_mesh
    from dsfforza.formats import vehicle_mesh as vm

    mesh = load_mesh(stream, vehc)
    buffers, subs = mesh.vertex_buffers, mesh.submodels
    chosen = {k for lod in mesh.parts[0].lods if lod.mask in masks for k in lod.submodels}
    vb_cache: dict = {}
    for k in sorted(chosen):
        sub = subs[k]
        vb = buffers.get(sub.vertex_buffer)
        if sub.material not in materials or vb is None:
            continue
        tris = vm.submodel_tris(mesh, sub)
        if not len(tris):
            continue
        cached = vb_cache.get(vb.uid)
        if cached is None:
            pos_arr = vm.element_array(vb, vb.elements[0])[:, :3].astype(np.float64) * vm.POSITION_SCALE
            uv_arr = vm.element_array(vb, vb.element(8))[:, :2].astype(np.float64)
            s9_arr = vm.element_array(vb, vb.element(9))[:, :2]
            cached = (pos_arr, uv_arr, s9_arr)
            vb_cache[vb.uid] = cached
        pos_arr, uv_arr, s9_arr = cached
        for u, s9, p in zip(uv_arr[tris].tolist(), s9_arr[tris].tolist(), pos_arr[tris].tolist(), strict=True):
            yield (
                [(u[0][0], u[0][1]), (u[1][0], u[1][1]), (u[2][0], u[2][1])],
                [(s9[0][0], s9[0][1]), (s9[1][0], s9[1][1]), (s9[2][0], s9[2][1])],
                [(p[0][0], p[0][1], p[0][2]), (p[1][0], p[1][1], p[1][2]), (p[2][0], p[2][1], p[2][2])],
            )


def _glass_uvs(stream, vehc, masks, materials=EXTERIOR_GLASS):
    """`(T, 3, 2)` float64 UVs of every glass triangle (`materials`) in part 0 of `masks`."""
    import numpy as np

    from dsfforza.convert.damage import load_mesh
    from dsfforza.formats import vehicle_mesh as vm

    mesh = load_mesh(stream, vehc)
    buffers, subs = mesh.vertex_buffers, mesh.submodels
    chosen = {k for lod in mesh.parts[0].lods if lod.mask in masks for k in lod.submodels}
    vb_cache: dict = {}
    parts = []
    for k in sorted(chosen):
        sub = subs[k]
        vb = buffers.get(sub.vertex_buffer)
        if sub.material not in materials or vb is None:
            continue
        tris = vm.submodel_tris(mesh, sub)
        if not len(tris):
            continue
        uv_arr = vb_cache.get(vb.uid)
        if uv_arr is None:
            uv_arr = vm.element_array(vb, vb.element(8))[:, :2].astype(np.float64)
            vb_cache[vb.uid] = uv_arr
        parts.append(uv_arr[tris])
    return np.concatenate(parts, axis=0) if parts else np.zeros((0, 3, 2), dtype=np.float64)


def _slot_ids_arr(u, v, tol: float = 0.004):
    """Vectorized `_which_slot`: index into `SLOTS` (or -1) per UV, preserving SLOTS dict order."""
    import numpy as np

    sid = np.full(u.shape, -1, dtype=np.int8)
    for idx, (_name, (u0, u1, v0, v1)) in enumerate(SLOTS.items()):
        hit = (sid < 0) & (u >= u0 - tol) & (u <= u1 + tol) & (v >= v0 - tol) & (v <= v1 + tol)
        sid[hit] = idx
    return sid


def _uv_signature_arr(uvs) -> list:
    return sorted(tuple(sorted((round(u0, 4), round(v0, 4)) for u0, v0 in tri)) for tri in uvs.tolist())


def _interior_region(uvs, tol: float = 0.002) -> str | None:
    """The INTERIOR_BLOCKS key (or "slot:<name>") all three UVs of an
    interior glass triangle fall in, else None."""
    name = interior_block(uvs, tol)
    if name is not None:
        return name
    slots = {_which_slot(u, v) for u, v in uvs}
    if len(slots) == 1 and None not in slots:
        return "slot:" + slots.pop()
    return None


def _uv_signature(tris) -> list:
    return sorted(tuple(sorted((round(u, 4), round(v, 4)) for u, v in uvs)) for uvs, _, _ in tris)


def _count_interior_regions(uvs) -> tuple[dict[str, int], int]:
    """Vectorized interior glass region counts matching `_interior_region(uvs, tol=0.002)`."""
    import numpy as np

    regions: dict[str, int] = defaultdict(int)
    n_tris = len(uvs)
    if not n_tris:
        return regions, 0
    u, v = uvs[:, :, 0], uvs[:, :, 1]
    tol = 0.002
    block_names = list(INTERIOR_BLOCKS)
    block_id = np.full(n_tris, -1, dtype=np.int8)
    for idx, name in enumerate(block_names):
        u0, u1, v0, v1 = INTERIOR_BLOCKS[name]
        in_b = ((u >= u0 - tol) & (u <= u1 + tol) & (v >= v0 - tol) & (v <= v1 + tol)).all(axis=1)
        block_id[(block_id < 0) & in_b] = idx
    for idx, name in enumerate(block_names):
        cnt = int((block_id == idx).sum())
        if cnt:
            regions[name] = cnt
    rem = np.flatnonzero(block_id < 0)
    if not len(rem):
        return regions, 0
    sid = _slot_ids_arr(u[rem], v[rem])
    good = (sid[:, 0] >= 0) & (sid[:, 0] == sid[:, 1]) & (sid[:, 0] == sid[:, 2])
    stray = len(rem) - int(good.sum())
    if good.any():
        for idx, sname in enumerate(SLOTS):
            cnt = int((sid[good, 0] == idx).sum())
            if cnt:
                regions["slot:" + sname] = cnt
    return regions, stray


def check(stream, kinds: dict, host: tuple | None = None, window_cracks: bool | None = None) -> list[tuple[bool, str]]:
    """Lint rows (ok, message) for the converted vehicle's glass: exterior
    (full entry part 0 mask 4, exterior entry mask 2) in one panel slot per
    triangle; interior (mask 64) in the vanilla interior layout, with crack
    lines and rim shards (InteriorGlass).

    host: (vanilla stream, the host's {kind: entry}). An interior whose glass is
    the host's own (a stub cockpit keeps the host's interior, cockpit.md) is
    vanilla data, not converted: its layout isn't checked (vanilla interiors don't
    follow it either: the GMC Savana's straddles 448 of 1678 triangles).
    window_cracks: False when the cockpit report says no window took cracks and
    shards (only lamp covers, panes under MIN_WINDOW_AREA, panes with no
    fitting vanilla donor within unit-box RMS <= 1, as in open race cars and
    roadsters, or side glass behind the driver's eye); then glass without them
    is expected."""
    rows = []
    for kind, masks in ((0, (4,)), (2, (2,))):
        if kind not in kinds:
            continue
        uvs = _glass_uvs(stream, kinds[kind], masks)
        n_tris = len(uvs)
        if n_tris:
            u, v = uvs[:, :, 0], uvs[:, :, 1]
            outside = int((~((v >= -0.002) & (v <= BAND + 0.002))).any(axis=1).sum())
            sid = _slot_ids_arr(u, v)
            good_slot = (sid[:, 0] >= 0) & (sid[:, 0] == sid[:, 1]) & (sid[:, 0] == sid[:, 2])
            straddle = n_tris - int(good_slot.sum())
        else:
            outside = straddle = 0
        rows.append(
            (
                outside == 0,
                f"kind {kind}: glass UVs in the clean band v 0-0.25 ({outside} of {n_tris} triangles outside)",
            )
        )
        rows.append(
            (
                straddle == 0,
                f"kind {kind}: every glass triangle inside one panel slot of the glass "
                f"texture ({straddle} of {n_tris} straddle or miss; src/dsfforza/convert/glass.py)",
            )
        )
    if 1 in kinds:
        uvs = _glass_uvs(stream, kinds[1], (64,), {INTERIOR_GLASS})
        n_tris = len(uvs)
        if n_tris and host is not None and 1 in host[1]:
            host_uvs = _glass_uvs(host[0], host[1][1], (64,), {INTERIOR_GLASS})
            if len(host_uvs) == n_tris and _uv_signature_arr(uvs) == _uv_signature_arr(host_uvs):
                rows.append(
                    (
                        True,
                        f"kind 1: interior glass is the host's own vanilla interior ({n_tris} triangles, "
                        "a stub cockpit keeps it; vanilla layout, not checked)",
                    )
                )
                return rows
        regions, stray = _count_interior_regions(uvs)
        rows.append(
            (
                stray == 0,
                f"kind 1: interior glass triangles each inside one block of the glass texture's "
                f"interior strip (smear surface, cracks, shards; src/dsfforza/convert/glass.py) or a "
                f"panel slot ({stray} of {n_tris} straddle or miss)",
            )
        )
        if regions.get("surface") and window_cracks is False:
            rows.append(
                (
                    True,
                    f"kind 1: no interior window took cracks and shards (cockpit report: lamp covers, panes "
                    f"under {MIN_WINDOW_AREA} m2, panes without a fitting vanilla donor, or none on the "
                    f"host's interior), so its glass is surface only (surface {regions['surface']})",
                )
            )
        elif regions.get("surface"):
            have = {k: regions.get(k, 0) for k in ("crack", "shard_dull", "shard_bright")}
            ok = sum(have.values()) > 0
            rows.append(
                (
                    ok,
                    "kind 1: interior glass has the host's crack lines (states 1-2) or rim shards (state 3), "
                    "so damage shows from the cockpit ("
                    + ", ".join(f"{k} {v}" for k, v in have.items())
                    + f", surface {regions['surface']})",
                )
            )
    return rows


# --- survey: what each glass panel shows in the shattered state -------------------


def _texture():
    from PIL import Image

    here = REPO
    png = here / "out" / "dmg" / "glass" / "tex_00122b77dffa1227.png"
    if png.exists():
        im = Image.open(png).convert("RGBA")
        return im.width, im.height, im.tobytes()
    from dsfforza.formats.chnk import read_chunk, walk
    from dsfforza.formats.dds import decode_dds
    from dsfforza.formats.vehicle_mesh import child, payload
    from dsfforza.game import game_paths

    with (game_paths.REPO_VANILLA / "Install" / "dngvehicles.sp").open("rb") as s:
        root = read_chunk(s, 0)
        ssic = next(e for e in root.entries if e.tag == "SSIC")
        for _, e in walk(ssic.children):
            if e.tag == "TEXC" and payload(s, child(e, "UIDC"))[:8] == GLASS_TEXTURE:
                return decode_dds(payload(s, child(e, "DXTC")))
    raise FileNotFoundError("glass texture")


def panel_looks(tris, tex, state: int = 3, steps: int = 6) -> dict:
    """Per s9 group (panel record): share of the window's central area (inner
    70% x 60% of its own extent) that is NOT a hole in `state`. Vanilla-like
    mapping: ~0 (the hole fills the middle, shattered glass only at the rim)."""
    w, h, rgba = tex
    by_pair = defaultdict(list)
    for uvs, s9s, pts in tris:
        by_pair[s9s[0]].append((uvs, pts))
    groups = {}
    for pair, items in by_pair.items():
        # One record can hold two separate panes (left and right quarter
        # lights on the chassis): split at x = 0 when nothing crosses the middle.
        xs = [p[0] for _, ps in items for p in ps]
        if min(xs) < 0 < max(xs) and not any(abs(x) < 0.2 for x in xs):
            for sign in (-1, 1):
                groups[(pair, sign)] = [it for it in items if sum(p[0] for p in it[1]) * sign > 0]
        else:
            groups[(pair, 0)] = items
    out = {}
    for pair, items in groups.items():
        us = [uv for uvs, _ in items for uv in uvs]
        if max(u for u, _ in us) - min(u for u, _ in us) < 0.02:
            continue  # parked on one texel (hidden or blacked-out glass)
        if sum(p[1] for _, ps in items for p in ps) / (3 * len(items)) < 0.15:
            continue  # below the beltline: lamp covers, not windows
        pts = [p for _, ps in items for p in ps]
        lo = [min(p[a] for p in pts) for a in range(3)]
        hi = [max(p[a] for p in pts) for a in range(3)]
        span = [hi[a] - lo[a] for a in range(3)]
        thin = span.index(min(span))  # the window's thickness axis
        axes = [a for a in range(3) if a != thin]
        inner = total = 0
        for uvs, ps in items:
            for i in range(steps + 1):
                for j in range(steps + 1 - i):
                    b = (i / steps, j / steps, 1 - i / steps - j / steps)
                    p = [sum(b[k] * ps[k][a] for k in range(3)) for a in range(3)]
                    if not all(
                        abs(p[a] - (lo[a] + hi[a]) / 2) <= (0.35 if n == 0 else 0.30) * span[a]
                        for n, a in enumerate(axes)
                    ):
                        continue
                    u = sum(b[k] * uvs[k][0] for k in range(3))
                    v = sum(b[k] * uvs[k][1] for k in range(3)) + BAND * state
                    x = min(w - 1, max(0, int(u * w)))
                    y = min(h - 1, max(0, int(v * h)))
                    total += 1
                    inner += rgba[(y * w + x) * 4 + 2] >= 3
        if total:
            out[pair] = (inner / total, len(items), tuple(round((lo[a] + hi[a]) / 2, 2) for a in range(3)))
    return out


def cmd_check(args) -> None:
    from dsfforza.formats import upvh as upvh_mod
    from dsfforza.formats.chnk import read_chunk

    with args.archive.open("rb") as stream:
        root = read_chunk(stream, 0)
        rows = check(stream, upvh_mod.entries_for(stream, root.entries, args.id, None))
    for ok, message in rows:
        print(("ok    " if ok else "FAIL  ") + message)
    sys.exit(0 if all(ok for ok, _ in rows) else 1)


def cmd_survey(args) -> None:
    """For each archive/chunk (all VEHC entries of kind 0 found, or --id):
    per glass panel group, the non-hole share of its middle in state 3."""
    from dsfforza.formats import upvh as upvh_mod
    from dsfforza.formats.chnk import read_chunk

    tex = _texture()
    for path in args.archives:
        with path.open("rb") as stream:
            root = read_chunk(stream, 0)
            if args.id is not None:
                vehcs = [upvh_mod.entries_for(stream, root.entries, args.id, None)[args.kind]]
            else:
                vehcs = [e for e in root.entries if e.tag == "VEHC"]
                vehcs = vehcs[2:3] if len(vehcs) == 3 and args.kind == 2 else vehcs[:1]
            for vehc in vehcs:
                tris = list(_glass_triangles(stream, vehc, (args.mask,)))
                looks = panel_looks(tris, tex, args.state)
                bad = {p: r for p, r in looks.items() if r[0] > args.threshold and r[1] >= 4}
                worst = max((r[0] for p, r in looks.items() if r[1] >= 4), default=0.0)
                print(
                    f"{path.stem}: {len(tris)} glass triangles, worst middle shatter {worst:.0%}"
                    + (
                        ""
                        if not bad
                        else "  MISALIGNED "
                        + ", ".join(f"{p} at {r[2]} {r[0]:.0%}" for p, r in sorted(bad.items(), key=lambda t: -t[1][0]))
                    )
                )
                if args.verbose:
                    for p, r in sorted(looks.items()):
                        print(f"    s9 {p}: {r[1]} tris, centre {r[2]}, middle not a hole {r[0]:.0%}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="lint a converted vehicle's exterior glass UVs")
    c.add_argument("archive", type=Path)
    c.add_argument("--id", type=int, required=True)
    s = sub.add_parser("survey", help="state-3 look of each glass panel (middle that is not a hole)")
    s.add_argument("archives", type=Path, nargs="+")
    s.add_argument("--id", type=int, help="spool ID inside a full archive (default: a port_batch chunk)")
    s.add_argument("--kind", type=int, default=2, choices=(0, 2))
    s.add_argument("--mask", type=int, default=None)
    s.add_argument("--state", type=int, default=3)
    s.add_argument("--threshold", type=float, default=0.15)
    s.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "survey" and args.mask is None:
        args.mask = 2 if args.kind == 2 else 4
    {"check": cmd_check, "survey": cmd_survey}[args.command](args)


if __name__ == "__main__":
    main()
