"""Wheel arch edges, fit and clearance measurements."""

from __future__ import annotations

import math

import numpy as np

from ._depth import ARCH_CELL, _arch_wheel_gap, _side_depth_from_tris

ARCH_RAY_DEG = 70.0  # the lip rays, either side of straight up
ARCH_BIN_DEG = 5.0
ARCH_ROUNDS = 4
ARCH_MIN_LIPS = 8  # fewer lip points: no arch fitted
ARCH_REACH = 2.5  # rays out to this many tyre radii from the tyre's centre
ARCH_INNER = 0.6  # ... from this share of the radius (inside: hubs, calipers)
ARCH_LIP_DEG = 60.0  # the fender line: the arch edge within this of straight up


ARCH_SIDE_HEIGHTS = (0.3, 0.91, 0.05)  # fore/aft: the arch's sides at these heights (tyre radii above its centre)

# The 5th and 95th percentiles of the vanilla cars and SUVs (120 of the 140 four-wheeled
# vehicles: no trucks, buses, vans, pickups or the trailer), per axle, from `wheel_fit survey`
# on the vanilla archive (research/wheels.md, "Wheel fit"): a yardstick for surveys only
# (in_band); the converter does not use it (car.arch_fit uses physical tyre-to-arch geometry).
VANILLA_BAND = {
    ("fore_aft_mm", "front"): (-12.5, 16.6),
    ("fore_aft_mm", "rear"): (-17.5, 12.5),
    ("top_gap_mm", "front"): (-18.2, 117.8),
    ("top_gap_mm", "rear"): (3.4, 141.3),
    ("lateral_mm", "front"): (-99.9, 16.2),
    ("lateral_mm", "rear"): (-90.7, 20.2),
}


def in_band(measure: str, axle: str, value_mm) -> bool:
    """Whether a reading (mm) lies within vanilla's range (VANILLA_BAND)."""
    lo, hi = VANILLA_BAND[(measure, axle)]
    return value_mm is not None and lo <= value_mm <= hi


def step_edge(v: np.ndarray):
    """(edge index, crest value) of the first step out along a depth profile (NaN: nothing
    there): the profile split into climbs (runs where the surface keeps stepping out), the
    first climb that rises at least half as much as the profile's biggest one, and in it the
    first cell at least halfway up; the crest is the climb's top, the fender's surface. None
    without a climb."""
    idx = np.flatnonzero(np.isfinite(v))
    if len(idx) < 2:
        return None
    w = v[idx]
    climbs, start = [], 0
    for k in range(1, len(w) + 1):
        if k == len(w) or w[k] < w[k - 1]:
            if k - 1 > start:
                climbs.append((start, k - 1, w[k - 1] - w[start]))
            start = k
    if not climbs:
        return None
    biggest = max(c[2] for c in climbs)
    if biggest <= 0:
        return None
    a, b, rise = next(c for c in climbs if c[2] >= 0.5 * biggest)
    half = w[a] + rise / 2
    k = a + int(np.flatnonzero(w[a : b + 1] >= half)[0])
    return int(idx[k]), float(w[b])


def arch_edge(depth, origin, centre2, radius: float, angles) -> np.ndarray:
    """Per ray from ``centre2`` (forward, up) at each angle (degrees from straight up, + forward),
    the arch's visible edge, from ARCH_INNER to ARCH_REACH tyre radii out: the first step from
    the wheel well out to the fender, at half its height (step_edge). Rows (forward, up, the
    fender's x at the step's crest, the edge's x)."""
    n = depth.shape[0]
    radii = np.arange(ARCH_INNER * radius, ARCH_REACH * radius, ARCH_CELL)
    out = []
    for a in np.radians(angles):
        f = centre2[0] + radii * math.sin(a)
        u = centre2[1] + radii * math.cos(a)
        i = np.floor((f - origin[0]) / ARCH_CELL).astype(int)
        j = np.floor((u - origin[1]) / ARCH_CELL).astype(int)
        ok = (i >= 0) & (i < n) & (j >= 0) & (j < n)
        v = np.full(len(radii), np.nan)
        v[ok] = depth[i[ok], j[ok]]
        found = step_edge(v)
        if found is None:
            continue  # no step out along the ray: no opening here
        k, crest = found
        out.append((f[k], u[k], crest, v[k]))
    return np.array(out).reshape(-1, 4)


def arch_sides(depth, origin, centre2, radius: float, heights) -> np.ndarray:
    """The arch's front and rear edges at each height (m above ``centre2``, the tyre's centre in
    the side view (forward, up)): going forward and back from the tyre's centre line, the step
    out to the fender at half its height (arch_edge's rule). Rows (height, front edge, rear
    edge), forward coordinates; rows without both edges are left out."""
    n = depth.shape[0]
    out = []
    reach = np.arange(0.0, ARCH_REACH * radius, ARCH_CELL)
    for h in heights:
        j = int(math.floor((centre2[1] + h - origin[1]) / ARCH_CELL))
        if not 0 <= j < n:
            continue
        edges = []
        for sign in (1.0, -1.0):
            f = centre2[0] + sign * reach
            i = np.floor((f - origin[0]) / ARCH_CELL).astype(int)
            ok = (i >= 0) & (i < n)
            v = np.full(len(reach), np.nan)
            v[ok] = depth[i[ok], j]
            found = step_edge(v)
            if found is None:
                break
            edges.append(f[found[0]])
        if len(edges) == 2:
            out.append((h, edges[0], edges[1]))
    return np.array(out).reshape(-1, 3)


def fit_arch(depth, origin, centre2, radius: float):
    """(centre (forward, up), radius, rms, edge points (arch_edge rows)) of the circle
    through the arch's visible edge (arch_edge on rays ARCH_BIN_DEG apart within ARCH_RAY_DEG
    of straight up, cast again from the fitted centre ARCH_ROUNDS times), or None with fewer
    than ARCH_MIN_LIPS edge points."""
    c = np.asarray(centre2, float)
    angles = np.arange(-ARCH_RAY_DEG, ARCH_RAY_DEG + 1e-9, ARCH_BIN_DEG)
    edge = None
    for _ in range(ARCH_ROUNDS):
        edge = arch_edge(depth, origin, c, radius, angles)
        if len(edge) < ARCH_MIN_LIPS:
            return None
        pts = edge[:, :2]
        a = np.c_[2 * pts, np.ones(len(pts))]
        sol = np.linalg.lstsq(a, (pts**2).sum(1), rcond=None)[0]
        c = sol[:2]
        rad = math.sqrt(max(sol[2] + c @ c, 0.0))
    res = np.hypot(*(edge[:, :2] - c).T) - rad
    return c, rad, float(np.sqrt((res**2).mean())), edge


def measure_wheel(
    body: np.ndarray,
    centre: np.ndarray,
    radius: float,
    width: float,
    outboard: float,
    *,
    full: bool = True,
    bounds=None,
):
    """(fore_aft, arch_up, arch_radius, top_gap, lateral, rms, edge points) in metres for a tyre
    whose centre is ``centre`` (car frame: +x left, +y up, +z forward); outboard: +1 for a wheel
    on the +x side, -1 on the -x side. With ``full=False``, only ``top_gap`` and ``lateral``
    are computed (what ``arch_fit`` reads)."""
    extent = ARCH_REACH * radius + 0.05
    c0 = np.array([centre[2], centre[1]])
    needed = None
    if not full:
        n_grid = int(math.ceil(2 * extent / ARCH_CELL))
        oz, oy = float(centre[2] - extent), float(centre[1] - extent)
        radii = np.arange(ARCH_INNER * radius, ARCH_REACH * radius, ARCH_CELL)
        angles = np.radians(np.unique(np.append(np.arange(-ARCH_LIP_DEG, ARCH_LIP_DEG + 1e-9, ARCH_BIN_DEG), 0.0)))
        ii = np.floor((c0[0] + np.outer(np.sin(angles), radii) - oz) / ARCH_CELL).astype(np.int32)
        jj = np.floor((c0[1] + np.outer(np.cos(angles), radii) - oy) / ARCH_CELL).astype(np.int32)
        ok = (ii >= 0) & (ii < n_grid) & (jj >= 0) & (jj < n_grid)
        needed = np.zeros((n_grid, n_grid), dtype=bool)
        needed[ii[ok], jj[ok]] = True
    got = _side_depth_from_tris(
        body, centre, outboard, extent, radius, abs(centre[0]) + width / 2, bounds=bounds, needed=needed
    )
    if got is None:
        return None
    depth, origin = got
    top = arch_edge(depth, origin, c0, radius, [0.0])
    top_gap = float(top[0, 1] - c0[1] - radius) if len(top) else None
    fan = arch_edge(depth, origin, c0, radius, np.arange(-ARCH_LIP_DEG, ARCH_LIP_DEG + 1e-9, ARCH_BIN_DEG))
    lateral = abs(centre[0]) + width / 2 - float(fan[:, 2].max()) if len(fan) else None
    if not full:
        return None, None, None, top_gap, lateral, None, 0
    sides = arch_sides(depth, origin, c0, radius, radius * np.arange(*ARCH_SIDE_HEIGHTS))
    fore_aft = float(np.median((sides[:, 1] + sides[:, 2]) / 2) - c0[0]) if len(sides) else None
    fit = fit_arch(depth, origin, c0, radius)
    if fit is None:
        return fore_aft, None, None, top_gap, lateral, None, 0
    c, rad, rms, edge = fit
    return fore_aft, float(c[1] - c0[1]), rad, top_gap, lateral, rms, len(edge)


# Minimum vertical cosine span across arch_edge rays for arch_vertical_offset: half of the
# full [-60 deg, +60 deg] fan's cos(0) - cos(60 deg) = 0.50 span, preventing narrowly
# clustered top-only rays from amplifying grid jitter into multi-metre vertical slopes.
ARCH_MIN_COS_SPAN = 0.25


def arch_vertical_offset(edge: np.ndarray, centre2: np.ndarray) -> float | None:
    """Vertical offset (m, + arch above wheel) of a round arch's centre from ``centre2``, from
    the first-order relation ``d(theta) = R + dy * cos(theta)`` over the ``arch_edge`` points.
    Avoids circle-fit blowup on flat-topped arches; returns None with fewer than
    ``ARCH_MIN_LIPS`` edge points or when ``cos(theta)`` spans less than ``ARCH_MIN_COS_SPAN``."""
    if len(edge) < ARCH_MIN_LIPS:
        return None
    df = edge[:, 0] - centre2[0]
    du = edge[:, 1] - centre2[1]
    d = np.hypot(df, du)
    ok = d > 1e-6
    if int(ok.sum()) < ARCH_MIN_LIPS:
        return None
    c = du[ok] / d[ok]
    if float(c.max() - c.min()) < ARCH_MIN_COS_SPAN:
        return None
    dc = c - c.mean()
    denom = float((dc * dc).sum())
    if denom <= 1e-9:
        return None
    return float((dc * (d[ok] - d[ok].mean())).sum() / denom)


def arch_fit_wheel(
    body: np.ndarray,
    centre: np.ndarray,
    radius: float,
    width: float,
    outboard: float,
    *,
    bounds=None,
    tri_edges=None,
) -> tuple[float, float | None, float | None]:
    """Physical wheel-to-arch readings for one wheel at ``centre`` on ``body`` (metres):
    ``(gap, lateral, dy)`` where ``gap`` is the 3D clearance from the tyre's outboard half to
    the body (``wheel_clearance.gap``; negative = penetrates body), ``lateral`` is the tyre's
    outer sidewall minus the arch's fender crest (positive = protrudes outside fender), and
    ``dy`` is the vertical offset of the arch opening's centre from the tyre's centre
    (``arch_vertical_offset``; 0 = concentric)."""
    reach = math.hypot(radius, width / 2) + 0.08
    gap = _arch_wheel_gap(body, centre, radius, width, outboard, reach, bounds=bounds, tri_edges=tri_edges)

    extent = ARCH_REACH * radius + 0.05
    c0 = np.array([centre[2], centre[1]])
    n_grid = int(math.ceil(2 * extent / ARCH_CELL))
    oz, oy = float(centre[2] - extent), float(centre[1] - extent)
    radii = np.arange(ARCH_INNER * radius, ARCH_REACH * radius, ARCH_CELL)
    angles_deg = np.arange(-ARCH_LIP_DEG, ARCH_LIP_DEG + 1e-9, ARCH_BIN_DEG)
    angles = np.radians(angles_deg)
    ii = np.floor((c0[0] + np.outer(np.sin(angles), radii) - oz) / ARCH_CELL).astype(np.int32)
    jj = np.floor((c0[1] + np.outer(np.cos(angles), radii) - oy) / ARCH_CELL).astype(np.int32)
    ok = (ii >= 0) & (ii < n_grid) & (jj >= 0) & (jj < n_grid)
    needed = np.zeros((n_grid, n_grid), dtype=bool)
    needed[ii[ok], jj[ok]] = True
    got = _side_depth_from_tris(
        body,
        centre,
        outboard,
        extent,
        radius,
        abs(centre[0]) + width / 2,
        bounds=bounds,
        needed=needed,
        tri_edges=tri_edges,
    )
    if got is None:
        return gap, None, None
    depth, origin = got
    fan = arch_edge(depth, origin, c0, radius, angles_deg)
    lateral = abs(centre[0]) + width / 2 - float(fan[:, 2].max()) if len(fan) else None
    dy = arch_vertical_offset(fan, c0)
    return gap, lateral, dy
