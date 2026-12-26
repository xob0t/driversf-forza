"""Host-free compound root collision hull PDL generator (#903 Item 4c).

Builds a vehicle's root compound collision hull directly from Forza's finest-LOD
structural exterior mesh and ``Data_CarBody`` ride height — with zero donor root
templates (replacing template 266's ``ROOT_HULL_266_PRIMS``) and zero arbitrary
percentile trimming (``HULL_TRIM``).

Confirmed-static basis (``Driver.exe 1.04`` + 150 vanilla UPVHs + 48 pairs,
``research/pdl.md``):
- 110/150 vanilla roots are 4-box pure-X compounds (104/110 sharing the exact
  lower tub + flat roof + front/rear slope silhouette); pickups, flat-back vans,
  and wedges use 3-box compounds.
- ``Driver.exe 008905C3..0089074B``: for any root model with ``< 6`` active
  primitives (``008905E2: cmp eax, 6``), the engine selects the largest
  half-diagonal primitive (``spec+0x48E8``) and stores its longest axis
  (``spec+0x4934``, ``2 = Z`` on every car tub). Box 0 (the lower tub) is
  therefore always constructed as the largest half-diagonal primitive with
  ``ez > ex, ey``.
- Ground clearance: excluding ``+0x46`` bit-1 trailer ramps, every vanilla root
  hull has solid ground clearance ``>= 119.3 mm`` (``sid=156``).
- Compound aggregate ``prim 0`` and bounding radius at ``+8`` are computed via
  ``rebuild_pdl_bounds`` (exact ``Driver.exe 00BD4340 / 00BD4C10 / 00BD5200``).
"""

from __future__ import annotations

import math
import struct
from collections import defaultdict
from dataclasses import dataclass, replace

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.parts import part_components_arrays
from dsfforza.convert.damage.tree import (
    PDL_CAR_BOX_FLAGS,
    PDL_SHAPE_BOX,
    PDL_SHAPE_CYLINDER,
    _active_primitives,
    rebuild_pdl_bounds,
)
from dsfforza.formats import carbin, upvh
from dsfforza.formats.upvh_writer import Tree

Vec3 = tuple[float, float, float]

# Lowest solid ground clearance across all 150 vanilla UPVH root hulls excluding
# +0x46 bit-1 trailer ramps (sid=156, 119.3 mm; research/pdl.md).
SOLID_MIN_CLEARANCE = 0.1193  # m

# Connected-component surface area floor (m^2) on non-glass exterior sections:
# across all 721 cached FH1+FM4 cars, every whip antenna and body-integrated
# mirror stalk/bracket component has area <= 0.020 m^2, while real body panels,
# roofs, fenders, and rollbars have area >= 0.036 m^2.
MIN_STRUCTURAL_AREA = 0.03  # m^2

# Minimum longitudinal Z-span (m) of the lower-body outer flank: strictly above
# every body-integrated wing mirror housing (<= 0.25 m) and strictly below every
# wheel arch / tyre diameter (>= 0.50 m).
MIN_FLANK_Z_SPAN = 0.35  # m

# Minimum non-degenerate slope/roof horizontal run (m), maximum slope pitch (rad),
# and minimum tilted-box half-thickness (m):
# - MIN_SLOPE_RUN (0.08 m): discretization guard (> 1.5x the 0.05 m Z-envelope step;
#   well below the 104-car vanilla 4-box minimum sloped-face run of 0.209 m) so a
#   single-bin grid step cannot emit a degenerate sliver ramp.
# - MAX_SLOPE_PITCH (65 deg): steepest passenger-car/SUV sloped box across the 150
#   vanilla vehicles is -64.77 deg (sid=150 SUV 02); the only steeper standard 0x900
#   compound is sid=170 (Van 02: -77.80 deg / +72.84 deg). Steeper faces (pickup cab
#   backs e.g. DOD_RamSRT10_06 -75.3 deg, flat-back vans CHE_Express2500Cargo_05 -71 deg,
#   bus windscreens BUS_TOUR_12 +79 deg) are vertical walls, yielding automatic 3-box /
#   2-box compounds matching vanilla pickups/vans (181, 252, 200, 259).
# - MIN_SLOPE_THICKNESS (0.04 m): non-degenerate box half-thickness guard (well below
#   the 104-car vanilla 4-box minimum tilted half-thickness of 0.076 m).
MIN_SLOPE_RUN = 0.08  # m
MAX_SLOPE_PITCH = math.radians(65.0)
MIN_SLOPE_THICKNESS = 0.04  # m

# Measured medians across the 104 vanilla (2 AA, 2 tilted) 4-box car root hulls in
# dngvehicles.sp (research/pdl.md): used only for geometry-less synthetic Box fallbacks
# (build_root_hull_from_box) and 0-glass / 0-hood / sparse-cabin edge fallbacks.
_VANILLA_4BOX_BELT_FRAC = 0.641  # median (y_belt - y_floor) / (y_roof - y_floor)
_VANILLA_4BOX_CABIN_WIDTH_RATIO = 0.708  # median ex_cab / ex_tub
_VANILLA_4BOX_Z_FRACS = (0.006, 0.301, 0.551, 0.716)  # median outer-face (z_rb, z_rt, z_ft, z_fb) / L

# Peak-height fraction for bimodal open-cockpit rollover bridging: genuine open-top
# roadsters with both a windscreen and a rear rollbar/headrest fairing have both peaks
# at >= 0.89 * height (SHE_Cobra427_65 windscreen 0.91*H / rollbar 1.00*H; MER_300SLR_55
# windscreen 0.89*H / headrest fairing 1.00*H), whereas pickup bed rails (< 0.10*H) and
# LMP1 wind deflectors (AUD_2_R15TDI_09 < 0.30*H) sit far below 0.75 * height (0% fill).
_ROLLOVER_PEAK_FRAC = 0.75

# Non-structural Forza section roles excluded from the collision silhouette:
# interior, underbody trays, breakable mirrors/aero wings, exhaust stacks, and
# lamp housings (which on F350/XC70 include mirror repeater markers).
_EXCLUDED_EXACT = frozenset({"interior", "steering_wheel", "cagerace"})
_EXCLUDED_PREFIX = (
    "seat",
    "undercarriage",
    "mirror",
    "wing",
    "spoiler",
    "exhaust",
    "headlight",
    "taillight",
    "glasslhl",
    "glassrhl",
    "glassltl",
    "glassrtl",
    "lexanlhl",
    "lexanrhl",
)


@dataclass(frozen=True)
class HullBox:
    """One active pure-X oriented box primitive of a root compound collision hull."""

    pitch: float  # rad about car X: Rx(pitch) = [[1,0,0],[0,cos,sin],[0,-sin,cos]]
    centre: Vec3
    half_extents: Vec3

    def matrix_4x4(self) -> tuple[float, ...]:
        c, s = math.cos(self.pitch), math.sin(self.pitch)
        tx, ty, tz = self.centre
        return (
            1.0,
            0.0,
            0.0,
            0.0,
            0.0,
            c,
            s,
            0.0,
            0.0,
            -s,
            c,
            0.0,
            tx,
            ty,
            tz,
            1.0,
        )

    def half_diagonal(self) -> float:
        ex, ey, ez = self.half_extents
        return math.sqrt(ex * ex + ey * ey + ez * ez)

    def aabb(self) -> tuple[Vec3, Vec3]:
        c, s = abs(math.cos(self.pitch)), abs(math.sin(self.pitch))
        ex, ey, ez = self.half_extents
        hy = ey * c + ez * s
        hz = ey * s + ez * c
        tx, ty, tz = self.centre
        return (tx - ex, ty - hy, tz - hz), (tx + ex, ty + hy, tz + hz)


@dataclass(frozen=True)
class RootHullSpec:
    """Derived host-free root collision hull geometry in DSF model space."""

    boxes: tuple[HullBox, ...]
    y_floor: float
    y_belt: float
    y_roof: float
    body_box: Box
    clearance: float


def _is_dummy_cube(pts: np.ndarray) -> bool:
    """True for FH1 origin-dummy placeholder cubes (all 17-vert cubes < 0.25 m near x=0)."""
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    sz = hi - lo
    return bool(sz.max() < 0.25 and abs(0.5 * (lo[0] + hi[0])) < 0.15)


def _filter_structural_components(tri_pts: np.ndarray, tris_cat: np.ndarray, nv: int) -> np.ndarray:
    """Drop tiny non-structural connected components (whip antennas, badges, mirror stalks)
    by vertex-index connectivity and surface area >= MIN_STRUCTURAL_AREA."""
    comps = part_components_arrays(tris_cat, nv)
    areas = 0.5 * np.linalg.norm(np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0]), axis=1)
    by_comp: dict[int, list[int]] = defaultdict(list)
    for ti, cid in enumerate(comps):
        by_comp[cid].append(ti)
    total_area = float(areas.sum())
    kept_idx: list[int] = []
    kept_area = 0.0
    for idxs in by_comp.values():
        area = float(areas[idxs].sum())
        if area >= MIN_STRUCTURAL_AREA:
            kept_idx.extend(idxs)
            kept_area += area
    if kept_idx and kept_area >= 0.5 * total_area:
        return tri_pts[kept_idx]
    return tri_pts


def extract_structural_shell(
    car,
    place,
    *,
    exclude_sections: frozenset[str] = frozenset(),
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Extract clean placed finest-LOD structural exterior triangles ``(T, 3, 3)`` and
    per-section point clouds in DSF model space, excluding accessories/interior by Forza
    section role and whip antennas / integrated mirror brackets by component surface area."""
    body = getattr(car, "body", None)
    if not body:
        return np.zeros((0, 3, 3), dtype=np.float64), {}
    has_fast = hasattr(place, "dy") and hasattr(place, "dz")
    dy = place.dy if has_fast else 0.0
    dz = place.dz if has_fast else 0.0
    tri_chunks: list[np.ndarray] = []
    by_role: dict[str, list[np.ndarray]] = defaultdict(list)

    for section in body:
        if section.name in exclude_sections:
            continue
        gn = fm.glass_name(section.name)
        if gn in _EXCLUDED_EXACT or gn.startswith(_EXCLUDED_PREFIX):
            continue
        lods = [sub.lod for sub in section.subsections if sub.lod > 0 and fm.classify(sub.material)[0] != fm.SKIP]
        if not lods:
            continue
        finest = min(lods)

        pool_off: dict[int, int] = {}
        p_chunks: list[np.ndarray] = []
        t_chunks: list[np.ndarray] = []
        nv = 0
        for sub in section.subsections:
            if sub.lod != finest or fm.classify(sub.material)[0] == fm.SKIP:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pool = section.vertices_for(sub)
            pid = id(pool)
            if pid not in pool_off:
                raw_p = carbin.pool_arrays(pool)[0]
                placed = (
                    np.column_stack((-raw_p[:, 0], raw_p[:, 1] + dy, -raw_p[:, 2] + dz))
                    if has_fast
                    else np.array([place.point(p) for p in raw_p.tolist()], dtype=np.float64)
                )
                pool_off[pid] = nv
                p_chunks.append(placed)
                nv += len(placed)
            t_chunks.append(t_arr + pool_off[pid])
        if not t_chunks:
            continue
        pts_cat = p_chunks[0] if len(p_chunks) == 1 else np.concatenate(p_chunks, axis=0)
        tris_cat = t_chunks[0] if len(t_chunks) == 1 else np.concatenate(t_chunks, axis=0)
        tri_pts = pts_cat[tris_cat]

        if gn != "body" and _is_dummy_cube(tri_pts.reshape(-1, 3)):
            continue
        if not gn.startswith(("glass", "lexan")):
            tri_pts = _filter_structural_components(tri_pts, tris_cat, nv)

        tri_chunks.append(tri_pts)
        by_role[gn].append(tri_pts.reshape(-1, 3))

    tris = np.concatenate(tri_chunks, axis=0) if tri_chunks else np.zeros((0, 3, 3), dtype=np.float64)
    roles = {k: (v[0] if len(v) == 1 else np.concatenate(v, axis=0)) for k, v in by_role.items()}
    return tris, roles


def _rasterize_yz_upper_envelope(tris: np.ndarray, z_grid: np.ndarray) -> np.ndarray:
    """Exact upper Y envelope of 3D triangles projected onto Z at every sample in ``z_grid``."""
    n = len(z_grid)
    y_env = np.full(n, -np.inf, dtype=np.float64)
    z0 = float(z_grid[0])
    step = float(z_grid[1] - z_grid[0])

    ez = np.concatenate([tris[:, [0, 1], 2], tris[:, [1, 2], 2], tris[:, [2, 0], 2]], axis=0)
    ey = np.concatenate([tris[:, [0, 1], 1], tris[:, [1, 2], 1], tris[:, [2, 0], 1]], axis=0)
    swap = ez[:, 0] > ez[:, 1]
    za = np.where(swap, ez[:, 1], ez[:, 0])
    zb = np.where(swap, ez[:, 0], ez[:, 1])
    ya = np.where(swap, ey[:, 1], ey[:, 0])
    yb = np.where(swap, ey[:, 0], ey[:, 1])

    iv_a = np.clip(np.rint((za - z0) / step).astype(np.int64), 0, n - 1)
    iv_b = np.clip(np.rint((zb - z0) / step).astype(np.int64), 0, n - 1)
    np.maximum.at(y_env, iv_a, ya)
    np.maximum.at(y_env, iv_b, yb)

    ia = np.clip(np.ceil((za - z0) / step).astype(np.int64), 0, n - 1)
    ib = np.clip(np.floor((zb - z0) / step).astype(np.int64), 0, n - 1)
    valid = (ib >= ia) & ((zb - za) > 1e-9)
    if valid.any():
        za_v, zb_v, ya_v, yb_v = za[valid], zb[valid], ya[valid], yb[valid]
        ia_v, ib_v = ia[valid], ib[valid]
        counts = ib_v - ia_v + 1
        tot = int(counts.sum())
        if tot > 0:
            ends = np.cumsum(counts)
            g_idx = np.arange(tot, dtype=np.int64) + np.repeat(ia_v - (ends - counts), counts)
            e_id = np.repeat(np.arange(len(counts), dtype=np.int64), counts)
            t = (z_grid[g_idx] - za_v[e_id]) / (zb_v[e_id] - za_v[e_id])
            np.maximum.at(y_env, g_idx, ya_v[e_id] + t * (yb_v[e_id] - ya_v[e_id]))

    good = np.isfinite(y_env)
    if not good.all() and good.any():
        y_env = np.interp(z_grid, z_grid[good], y_env[good])
    return y_env


def _bridge_rollover_valley(h: np.ndarray, height: float) -> np.ndarray:
    """Connect bimodal cabin peaks (>= 75% of cabin height) along their linear rollover chord.

    No-op on closed-roof vehicles, pickups, vans, and windscreen-only roadsters. On
    open-top roadsters with both a windscreen and a rear rollbar / headrest fairing
    (e.g. ``SHE_Cobra427_65``, ``MER_300SLR_55``), bridges the open cockpit along the
    physical rollover plane matching vanilla ``sid=248 Shelby_Cobra_427_1966``.
    """
    high = np.flatnonzero(h >= _ROLLOVER_PEAK_FRAC * height)
    if len(high) < 2:
        return h
    i0, i1 = int(high[0]), int(high[-1])
    if i1 - i0 < 2:
        return h
    out = h.copy()
    chord = np.linspace(h[i0], h[i1], i1 - i0 + 1)
    out[i0 : i1 + 1] = np.maximum(out[i0 : i1 + 1], chord)
    return out


def _fit_trapezoid_l1(z_grid: np.ndarray, h: np.ndarray, height: float) -> tuple[float, float, float, float]:
    """Exact global L1-optimal trapezoid ``(z_rb, z_rt, z_ft, z_fb)`` of height ``height``
    matching ``h(z)`` via separable prefix-sum minimization (deterministic, zero local minima)."""
    n = len(z_grid)
    p0 = np.concatenate([[0.0], np.cumsum(h)])
    ph = np.concatenate([[0.0], np.cumsum(height - h)])
    idx = np.arange(n, dtype=np.float64)

    best_rear_cost = p0[:n].copy()
    best_rb = np.arange(n, dtype=np.int64)
    for j in range(1, n):
        ii = idx[:j, None]
        kk = idx[None, :j]
        ramp = height * (kk - ii) / (j - ii)
        err = np.where(kk >= ii, np.abs(ramp - h[None, :j]), 0.0).sum(axis=1) + p0[:j]
        m_i = int(np.argmin(err))
        if float(err[m_i]) < best_rear_cost[j]:
            best_rear_cost[j] = float(err[m_i])
            best_rb[j] = m_i

    total_h = float(p0[n])
    best_front_cost = total_h - p0[1:]
    best_fb = np.arange(n, dtype=np.int64)
    for l_idx in range(n - 1):
        mm = idx[l_idx + 1 :, None]
        kk = idx[None, l_idx + 1 :]
        ramp = height * (mm - kk) / (mm - l_idx)
        err = np.where(kk <= mm, np.abs(ramp - h[None, l_idx + 1 :]), 0.0).sum(axis=1) + (total_h - p0[l_idx + 2 :])
        m_off = int(np.argmin(err))
        if float(err[m_off]) < best_front_cost[l_idx]:
            best_front_cost[l_idx] = float(err[m_off])
            best_fb[l_idx] = l_idx + 1 + m_off

    a = best_rear_cost - ph[:n]
    b = best_front_cost + ph[1:]
    pref_min_val = np.minimum.accumulate(a)
    best_j_for_l = np.zeros(n, dtype=np.int64)
    cur_j = 0
    for l_idx in range(n):
        if a[l_idx] < a[cur_j]:
            cur_j = l_idx
        best_j_for_l[l_idx] = cur_j
    l_opt = int(np.argmin(pref_min_val + b))
    j_opt = int(best_j_for_l[l_opt])
    return (
        float(z_grid[int(best_rb[j_opt])]),
        float(z_grid[j_opt]),
        float(z_grid[l_opt]),
        float(z_grid[int(best_fb[l_opt])]),
    )


def _solid_tub_half_width(pts_all: np.ndarray, y_belt: float) -> float:
    """Max ``|x|`` of the solid lower-body flank (excluding welded mirror housings whose
    longitudinal Z-span is ``< MIN_FLANK_Z_SPAN``)."""
    lower = pts_all[pts_all[:, 1] <= y_belt]
    src = lower if len(lower) >= 16 else pts_all
    abs_x = np.abs(src[:, 0])
    z = src[:, 2]
    x_max = float(abs_x.max())
    x_cur = x_max
    while x_cur > 0.30:
        m = abs_x >= x_cur - 0.03
        if m.any() and float(z[m].max() - z[m].min()) >= MIN_FLANK_Z_SPAN:
            return x_cur
        x_cur -= 0.01
    return x_max


def _beltline_height(roles: dict[str, np.ndarray], y_floor: float, y_roof: float) -> float:
    """Beltline ``y_belt`` separating lower tub from cabin greenhouse using Forza cowl
    (``glassf`` bottom) and ``hood*`` top, falling back to side glass or silhouette ratio."""
    cands: list[float] = []
    gf = roles.get("glassf")
    if gf is not None and len(gf) and float(gf[:, 1].max() - gf[:, 1].min()) >= 0.10:
        cands.append(float(gf[:, 1].min()))
    hood_tops = [float(p[:, 1].max()) for k, p in roles.items() if k.startswith("hood") and len(p)]
    if hood_tops:
        cands.append(max(hood_tops))
    if cands:
        y_belt = float(np.mean(cands))
    else:
        side_bots = [
            float(p[:, 1].min())
            for k, p in roles.items()
            if k in ("glasslf", "glassrf", "glasslm", "glassrm") and len(p)
        ]
        y_belt = min(side_bots) if side_bots else (y_floor + _VANILLA_4BOX_BELT_FRAC * (y_roof - y_floor))
    if y_roof - y_floor < 0.20:
        return y_roof
    return max(y_floor + 0.15, min(y_belt, y_roof - 0.05))


def _make_slope_box(
    z_bot: float,
    z_top: float,
    y_floor: float,
    y_belt: float,
    y_roof: float,
    ex_cab: float,
    sign: float,
) -> HullBox | None:
    """Construct one pure-X tilted slope box whose upper face coincides exactly with the
    segment ``(z_bot, y_belt) -> (z_top, y_roof)`` and whose thickness equals the inscribed
    right-triangle altitude ``0.5 * dy * cos(theta)``, capped above ``y_floor``."""
    dz = abs(z_bot - z_top)
    if dz < MIN_SLOPE_RUN:
        return None
    dy = y_roof - y_belt
    pitch_mag = math.atan2(dy, dz)
    if pitch_mag > MAX_SLOPE_PITCH:
        return None
    theta = sign * pitch_mag
    c, s = math.cos(theta), math.sin(theta)
    ez = 0.5 * math.hypot(dy, dz)
    ey = 0.5 * dy * c
    # Exact geometric floor bound: lowest corner of the recessed tilted box is
    # y_min = y_belt - 2 * ey * cos(theta) >= y_floor <=> ey <= 0.5 * (y_belt - y_floor) / cos(theta).
    max_ey = 0.5 * (y_belt - y_floor) / max(c, 1e-6)
    ey = max(MIN_SLOPE_THICKNESS, min(ey, max_ey))
    my = 0.5 * (y_belt + y_roof)
    mz = 0.5 * (z_bot + z_top)
    return HullBox(theta, (0.0, my - ey * c, mz - ey * s), (ex_cab, ey, ez))


def _enforce_tub_primary_invariant(boxes: list[HullBox]) -> tuple[HullBox, ...]:
    """Ensure ``Driver.exe 008905C3..0089074B`` invariants on Box 0 (lower tub):
    strictly largest half-diagonal among all active boxes and longest axis Z (``ez > ex, ey``)."""
    tub = boxes[0]
    ex, ey, ez = tub.half_extents
    if ez <= max(ex, ey):
        ez = max(ex, ey) + 0.01
        tub = HullBox(tub.pitch, tub.centre, (ex, ey, ez))
        boxes[0] = tub
    tub_diag = tub.half_diagonal()
    out = [tub]
    for b in boxes[1:]:
        if b.half_diagonal() >= tub_diag:
            scale = (tub_diag * 0.98) / b.half_diagonal()
            be = b.half_extents
            b = HullBox(b.pitch, b.centre, (be[0] * scale, be[1] * scale, be[2] * scale))
        out.append(b)
    return tuple(out)


def build_root_hull_from_shell(
    tris: np.ndarray,
    roles: dict[str, np.ndarray],
    *,
    y_ground: float,
    ride_height: float,
) -> RootHullSpec | None:
    """Build a 1..4-box compound ``RootHullSpec`` directly from clean structural triangles."""
    if not len(tris):
        return None
    pts_all = tris.reshape(-1, 3)
    z_min = float(pts_all[:, 2].min())
    z_max = float(pts_all[:, 2].max())
    if z_max - z_min < 0.20:
        return None
    y_shell_min = float(pts_all[:, 1].min())
    y_floor = max(y_shell_min, y_ground + max(SOLID_MIN_CLEARANCE, 0.0, ride_height))

    n_grid = max(40, min(80, int(round((z_max - z_min) / 0.05)) + 1))
    z_grid = np.linspace(z_min, z_max, n_grid)
    y_env = _rasterize_yz_upper_envelope(tris, z_grid)
    y_roof = float(y_env.max())
    if y_roof <= y_floor + 0.20:
        # Shell is too flat above y_floor to split into a >= 0.15 m tub plus a
        # non-degenerate >= 0.05 m greenhouse: emit a single solid lower-tub box.
        y_top = max(y_roof, y_floor + 0.15)
        ex_tub = max(0.25, _solid_tub_half_width(pts_all, y_top))
        tub = HullBox(
            0.0,
            (0.0, 0.5 * (y_floor + y_top), 0.5 * (z_min + z_max)),
            (ex_tub, 0.5 * (y_top - y_floor), 0.5 * (z_max - z_min)),
        )
        return RootHullSpec(
            boxes=_enforce_tub_primary_invariant([tub]),
            y_floor=y_floor,
            y_belt=y_top,
            y_roof=y_top,
            body_box=Box((-ex_tub, y_shell_min, z_min), (ex_tub, y_top, z_max)),
            clearance=y_floor - y_ground,
        )

    y_belt = _beltline_height(roles, y_floor, y_roof)
    ex_tub = max(0.25, _solid_tub_half_width(pts_all, y_belt))
    tub = HullBox(
        0.0,
        (0.0, 0.5 * (y_floor + y_belt), 0.5 * (z_min + z_max)),
        (ex_tub, 0.5 * (y_belt - y_floor), 0.5 * (z_max - z_min)),
    )
    boxes: list[HullBox] = [tub]
    body_box = Box((-ex_tub, y_shell_min, z_min), (ex_tub, y_roof, z_max))

    dy_cab = y_roof - y_belt
    if dy_cab >= MIN_SLOPE_RUN:
        h = _bridge_rollover_valley(np.clip(y_env - y_belt, 0.0, dy_cab), dy_cab)
        z_rb, z_rt, z_ft, z_fb = _fit_trapezoid_l1(z_grid, h, dy_cab)
        # Mid-cabin half-width (within one Z-grid step of mid-height y_belt + 0.5*dy_cab)
        # gives the volume-matched width of a linearly tapered greenhouse.
        above = pts_all[
            (pts_all[:, 1] >= y_belt + 0.5 * dy_cab - 0.05) & (pts_all[:, 2] >= z_rb) & (pts_all[:, 2] <= z_fb)
        ]
        if len(above) < 4:
            above = pts_all[pts_all[:, 1] >= y_belt]
        ex_cab = (
            min(ex_tub, max(0.20, float(np.abs(above[:, 0]).max())))
            if len(above)
            else ex_tub * _VANILLA_4BOX_CABIN_WIDTH_RATIO
        )

        rear_box = _make_slope_box(z_rb, z_rt, y_floor, y_belt, y_roof, ex_cab, -1.0)
        front_box = _make_slope_box(z_fb, z_ft, y_floor, y_belt, y_roof, ex_cab, +1.0)
        if rear_box is None:
            z_rt = 0.5 * (z_rt + z_rb)
        if front_box is None:
            z_ft = 0.5 * (z_ft + z_fb)
        roof_len = z_ft - z_rt
        if roof_len >= MIN_SLOPE_RUN:
            boxes.append(
                HullBox(
                    0.0,
                    (0.0, 0.5 * (y_belt + y_roof), 0.5 * (z_rt + z_ft)),
                    (ex_cab, 0.5 * dy_cab, 0.5 * roof_len),
                )
            )
        if rear_box is not None:
            boxes.append(rear_box)
        if front_box is not None:
            boxes.append(front_box)

    final_boxes = _enforce_tub_primary_invariant(boxes)
    return RootHullSpec(
        boxes=final_boxes,
        y_floor=y_floor,
        y_belt=y_belt,
        y_roof=y_roof,
        body_box=body_box,
        clearance=y_floor - y_ground,
    )


def build_root_hull(
    car,
    place,
    *,
    y_ground: float,
    ride_height: float | None = None,
    exclude_sections: frozenset[str] = frozenset(),
) -> RootHullSpec | None:
    """Derive a host-free compound root collision hull directly from a Forza ``Car``."""
    tris, roles = extract_structural_shell(car, place, exclude_sections=exclude_sections)
    if not len(tris):
        return None
    rh = ride_height if ride_height is not None else (max(0.0, place.dy - y_ground) if hasattr(place, "dy") else 0.0)
    return build_root_hull_from_shell(tris, roles, y_ground=y_ground, ride_height=rh)


def build_root_hull_from_box(body_box: Box, *, y_ground: float | None = None) -> RootHullSpec:
    """Synthesize a clean 4-box compound root hull from a ``Box`` alone (for synthetic
    ``CarLayout`` instances without a Forza carbin mesh — zero template 266 bytes)."""
    z_min, z_max = float(body_box.lo[2]), float(body_box.hi[2])
    length = max(0.50, z_max - z_min)
    ex_tub = max(0.25, abs(body_box.lo[0]), abs(body_box.hi[0]))
    y_lo = float(body_box.lo[1])
    y_roof = float(body_box.hi[1])
    if y_ground is not None:
        y_floor = max(y_lo, y_ground + SOLID_MIN_CLEARANCE)
    else:
        y_floor = y_lo
    height = max(0.40, y_roof - y_floor)
    y_roof = y_floor + height
    y_belt = y_floor + _VANILLA_4BOX_BELT_FRAC * height
    dy_cab = y_roof - y_belt
    ex_cab = max(0.20, min(ex_tub, _VANILLA_4BOX_CABIN_WIDTH_RATIO * ex_tub))

    tub = HullBox(
        0.0, (0.0, 0.5 * (y_floor + y_belt), 0.5 * (z_min + z_max)), (ex_tub, 0.5 * (y_belt - y_floor), 0.5 * length)
    )
    f_rb, f_rt, f_ft, f_fb = _VANILLA_4BOX_Z_FRACS
    z_rb = z_min + f_rb * length
    z_rt = z_min + f_rt * length
    z_ft = z_min + f_ft * length
    z_fb = z_min + f_fb * length
    boxes: list[HullBox] = [
        tub,
        HullBox(0.0, (0.0, 0.5 * (y_belt + y_roof), 0.5 * (z_rt + z_ft)), (ex_cab, 0.5 * dy_cab, 0.5 * (z_ft - z_rt))),
    ]
    rear = _make_slope_box(z_rb, z_rt, y_floor, y_belt, y_roof, ex_cab, -1.0)
    front = _make_slope_box(z_fb, z_ft, y_floor, y_belt, y_roof, ex_cab, +1.0)
    if rear is not None:
        boxes.append(rear)
    if front is not None:
        boxes.append(front)
    final_boxes = _enforce_tub_primary_invariant(boxes)
    clearance = (y_floor - y_ground) if y_ground is not None else SOLID_MIN_CLEARANCE
    return RootHullSpec(final_boxes, y_floor, y_belt, y_roof, body_box, clearance)


def _pack_box_prim(mat4: tuple[float, ...], ext: Vec3, *, active: bool) -> bytes:
    return struct.pack(
        "<16fIBBH8x4f",
        *mat4,
        0x60,
        PDL_SHAPE_BOX,
        0x09 if active else 0x00,
        0,
        ext[0],
        ext[1],
        ext[2],
        0.0,
    )


def pack_root_hull_pdl(spec: RootHullSpec) -> bytes:
    """Serialize ``spec`` into a DSF PDL collision model with exact ``Driver.exe 00BD5200``
    compound aggregate ``prim 0`` and car-space bounding radius."""
    active_prims = [_pack_box_prim(b.matrix_4x4(), b.half_extents, active=True) for b in spec.boxes]
    if len(active_prims) > 1:
        ident = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        prims = [_pack_box_prim(ident, (1.0, 1.0, 1.0), active=False), *active_prims]
    else:
        prims = active_prims
    n = len(prims)
    buf = bytearray(struct.pack("<IIfI", 0x10 + n * 0x60, n * 0x60, 0.0, n) + b"".join(prims))
    rebuild_pdl_bounds(buf, 0)
    return bytes(buf)


def y_ground_from_upvh(data: bytes) -> float | None:
    """Compute exact tyre-bottom ground plane ``min(hub_y - wheel_radius)`` from UPVH
    type-2 wheel records and wheel cylinder PDL radii (Driver.exe 00BD44D6)."""
    h = upvh.parse(data)
    wheels = h.table("wheels")
    bottoms: list[float] = []
    for r in h.records:
        if r.type != 2 or r.wheel < 0 or r.collision < 0:
            continue
        hy = struct.unpack_from("<f", wheels[r.wheel], 4)[0]
        p_at = h.pdl_offset + 0x10 + r.collision + 0x10
        if data[p_at + 0x44] == PDL_SHAPE_CYLINDER:
            rad = struct.unpack_from("<f", data, p_at + 0x54)[0]
            bottoms.append(hy - rad)
    return min(bottoms) if bottoms else None


def can_replace_root_hull(h: upvh.Hierarchy, data: bytes) -> bool:
    """True when the root PDL is a standard car box compound (all active primitives
    ``0x00000900`` and zero records with ``+0x36`` root-hull primitive links).

    Special trailer ramps (``+0x46`` bit 1), drive-in walls (bit 2), under-run guards
    (bit 3), open-wheel root cylinders, and detachable root-hull primitive records
    keep their donor root structure."""
    if not h.records or h.records[0].collision < 0:
        return False
    if any(upvh.read_hull_primitives(r.raw) != (-1, 0) for r in h.records):
        return False
    at = h.pdl_offset + 0x10 + h.records[0].collision
    active = list(_active_primitives(data, at))
    if not active:
        return False
    return all(struct.unpack_from("<I", data, at + 0x10 + k * 0x60 + 0x44)[0] == PDL_CAR_BOX_FLAGS for k in active)


def replace_root_hull_in_upvh(data: bytes, pdl: bytes) -> bytes:
    """Replace record 0's root collision PDL in ``data`` with ``pdl``.

    Uses fast in-place replacement when byte length is unchanged and ``Tree.encode(
    preserve_indices=True)`` otherwise (updating header ``pdl_size``, offsets, and any
    trailing ``+0x38`` alternate PDL offset such as vanilla ``273`` record 29)."""
    h = upvh.parse(data)
    if not h.records or h.records[0].collision < 0:
        raise ValueError("UPVH root record has no collision model")
    root_off = h.records[0].collision
    coll_at = h.pdl_offset + 0x10 + root_off
    old_len = struct.unpack_from("<I", data, coll_at)[0]
    if old_len == len(pdl):
        out = bytearray(data)
        out[coll_at : coll_at + old_len] = pdl
        return bytes(out)

    tree = Tree.decode(data)
    delta = len(pdl) - old_len
    if tree.trailing_models and delta != 0:
        trailing_start = root_off + old_len
        for node in tree.root.walk():
            alt = upvh.read_alt_collision(node.record.raw)
            if alt >= trailing_start:
                raw = bytearray(node.record.raw)
                struct.pack_into("<i", raw, 0x38, alt + delta)
                node.record = replace(node.record, raw=bytes(raw))
    tree.root.collision = pdl
    return tree.encode(preserve_indices=True)
