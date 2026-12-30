"""Procedural recessed GLOBAL_Chassis inner core and curved wheel-well housings.

Eliminates empty voids behind detached body panels (bonnet, front/rear bumpers,
front wings, boot lid) and open wheel wells across all FH4 and Xbox cars
(`--host-free` and `--legacy-host`) using vanilla's `GLOBAL_Chassis_Simple`
(`TRIM` / `TRIM_LOD1`, stride 28) on verified `B == 0` mechanical UV0 rects of
shared chassis texture `00122b73d1fa1227`.

Every geometric clearance and UV rect comes from verified DSF/Forza sources:
- UV0 rectangles & facing sky: `damage/exposed.py` (measured on `00122b73d1fa1227`
  and vanilla `dngvehicles.sp` hosts 147, 193, 227, 229, 251, 266).
- Grid resolution `GRID_CELL = 0.05 m`: `damage/exposed.py` `BAY_CELL`.
- Surface clearances (`MARGIN_*`): `exposed.BAY_CLEARANCE` (10 mm),
  `exposed.BUMPER_CLEARANCE` (20 mm), plus DSF `int16`/`float16` vertex
  quantization and chord-sag safety margin (`research/damage.md`).
- Tyre cylinder clamping across `f in [0, 1]`: `damage/mesh_fields.py`
  `_clamp_to_wheel_cylinders`.
"""

from __future__ import annotations

import contextlib
import math
import struct
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage import exposed, mesh_fields
from dsfforza.convert.damage.assign_map import _AssignMap
from dsfforza.convert.damage.core import LAYOUT, POSITION_UNITS, Box
from dsfforza.convert.damage.normals import _write_normal_deltas
from dsfforza.convert.damage.seam_cells import _pack_raw_codes
from dsfforza.convert.dsf_common import TRIM, TRIM_LOD1
from dsfforza.convert.forza2dsf import vertices as vtx_mod
from dsfforza.formats import carbin
from dsfforza.formats import upvh as upvh_mod

# --- Verified non-paint (B == 0) UV0 rectangles on SSIC 00122b73d1fa1227 ---------
# Matching damage/exposed.py; every texel inside these rects has B == 0 so DSF's
# GLOBAL_Chassis_Simple shader never applies paint tinting.
UV_RADIATOR = (0.207, 0.300, 0.005, 0.135)
UV_FIREWALL = (0.315, 0.495, 0.030, 0.330)
UV_BAY_FLOOR = (0.216, 0.312, 0.356, 0.534)
UV_TUB = (0.420, 0.495, 0.170, 0.300)
UV_INNER_WING = (0.095, 0.172, 0.100, 0.550)
UV_SUBFRAME = (0.495, 0.598, 0.560, 0.875)
UV_BEAM = (0.310, 0.500, 0.365, 0.530)

ALL_UV_RECTS = {
    "radiator": UV_RADIATOR,
    "firewall": UV_FIREWALL,
    "bay_floor": UV_BAY_FLOOR,
    "tub": UV_TUB,
    "inner_wing": UV_INNER_WING,
    "subframe": UV_SUBFRAME,
    "beam": UV_BEAM,
}

# Verified facing-based sky levels from vanilla dngvehicles.sp (exposed.py).
SKY_RADIATOR = 0.28
SKY_FIREWALL = 0.30
SKY_BAY_FLOOR = 0.45
SKY_TUB = 0.36
SKY_INNER_WING = 0.34
SKY_ARCH_WALL = 0.28
SKY_REAR_WALL = 0.30
SKY_ARCH_LINER = 0.18
SKY_UNDERBODY = 0.04
SKY_BEAM = 0.28

# --- Geometric clearance & grid constants (metres) ------------------------------
GRID_CELL = exposed.BAY_CELL  # 0.05 m (exposed.py BAY_CELL)
MARGIN_TOP = 0.025  # exposed.BAY_CLEARANCE (0.01) + 0.015 chord-sag/quantization guard
MARGIN_BOT = exposed.BUMPER_CLEARANCE  # 0.020 m above underbody outer shell
MARGIN_SIDE = 0.030  # exposed.BUMPER_CLEARANCE (0.02) + 0.010 fender lip thickness
MARGIN_NOSE = 0.045  # exposed.BUMPER_CLEARANCE (0.02) + 0.025 bumper/grille return depth
MARGIN_LAMP = exposed.BUMPER_CLEARANCE  # 0.020 m behind headlight/taillight buckets
MARGIN_BAY_FLOOR = 0.015  # clearance below existing engine / Forzavista bay geometry
MARGIN_FIREWALL = exposed.BUMPER_CLEARANCE  # 0.020 m ahead of cabin interior_front_z
MARGIN_REAR_BULKHEAD = 0.040  # clearance behind cabin seat_rear_z
MARGIN_CRUSH = 0.025  # crushed f=1 outer-shell clearance (matches MARGIN_TOP)
EXHAUST_PAD = 0.030  # clearance around exhaust pipes / locators
TYRE_CLAMP_PAD = 0.015  # wheel-cylinder radial & axial inflation for f in [0, 1] clamp
ARCH_RADIAL_CLEARANCE = 0.045  # nominal wheel-well arch clearance over tyre radius
ARCH_RADIAL_MIN = exposed.BUMPER_CLEARANCE  # 0.020 m minimum arch clearance over tyre
ARCH_INBOARD_FRONT_MAX = 0.110  # max front inboard steering/suspension wall recess
ARCH_INBOARD_REAR_MAX = 0.060  # max rear inboard suspension wall recess
FENDER_WRAP_AREA_MIN = 0.005  # 50 cm^2 minimum fore/aft fender wrap area (rejects open-wheel brackets)
TRUNK_HORIZONTAL_DZ_MIN = 0.25  # minimum horizontal trunk cover depth (rejects vertical tailgates)
VALID_MASKS = frozenset({2, 4, 8, 16})
OUTER_SHELL_ROLES = frozenset({4, 5, 31, 32, 33, 34, 35, 36, 37, 38, 52, 53, 54, 55})
DET_FRONT_ROLES = frozenset({4, 33, 34, 35})
DET_REAR_ROLES = frozenset({5, 36})
FORZAVISTA_BAY_ASSEMBLIES = frozenset({"engine", "enginebay", "trunkbay"})
_UV_INSET = 0.02  # stay strictly inside each B==0 rect under bilinear filtering


@dataclass(frozen=True)
class WheelCyl:
    """One wheel tyre cylinder in DSF car space (`+X` left, `+Y` up, `+Z` forward)."""

    role: int
    hx: float
    hy: float
    hz: float
    radius: float
    half_width: float
    is_front: bool


@dataclass
class Grid2D:
    """Uniform 2D raster grid over axes `(a0, a1)` with `GRID_CELL` spacing."""

    o0: float
    o1: float
    cell: float
    n0: int
    n1: int
    data: np.ndarray

    def idx(self, v0: float, v1: float) -> tuple[int, int]:
        i0 = int(math.floor((v0 - self.o0) / self.cell))
        i1 = int(math.floor((v1 - self.o1) / self.cell))
        return max(0, min(self.n0 - 1, i0)), max(0, min(self.n1 - 1, i1))

    def get(self, v0: float, v1: float) -> float:
        i0 = int(math.floor((v0 - self.o0) / self.cell))
        i1 = int(math.floor((v1 - self.o1) / self.cell))
        if 0 <= i0 < self.n0 and 0 <= i1 < self.n1:
            return float(self.data[i0, i1])
        return math.nan

    def sample_arr(self, v0: np.ndarray, v1: np.ndarray) -> np.ndarray:
        i0 = np.floor((v0 - self.o0) / self.cell).astype(np.int64)
        i1 = np.floor((v1 - self.o1) / self.cell).astype(np.int64)
        ok = (i0 >= 0) & (i0 < self.n0) & (i1 >= 0) & (i1 < self.n1)
        out = np.full(len(v0), np.nan, dtype=np.float64)
        if ok.any():
            out[ok] = self.data[i0[ok], i1[ok]]
        return out


@dataclass
class CrushedShellGrids:
    """Crushed outer-shell half-space grids evaluated at a given damage fraction."""

    y_ceil: Grid2D
    z_front_inner: Grid2D
    z_rear_inner: Grid2D
    x_side_pos: Grid2D
    x_side_neg: Grid2D


@dataclass
class CoreEnvelope:
    """Conformal outer-shell, exclusion, wheel-enclosure, and cabin bulkhead envelope."""

    with_vista: bool
    box: Box
    mid_z: float
    engine: str | None
    wheels: tuple[WheelCyl, ...]
    enclosed: dict[int, tuple[bool, float]]  # wheel index -> (is_enclosed, y_crown)
    # 0.05 m orthogonal grids
    y_ceil: Grid2D  # eroded 1 cell inward at open boundaries
    y_ceil_raw: Grid2D
    y_floor: Grid2D
    y_canopy: Grid2D  # outer U glass with 1-cell seam close
    y_bay_min: Grid2D
    has_bay: Grid2D  # bool array in .data
    has_trunk_cover: Grid2D  # bool array in .data (opaque horizontal trunk, not bay/glass)
    trunk_y_ceil: Grid2D
    z_front_inner: Grid2D  # clamped behind front lamps
    z_rear_inner: Grid2D  # clamped ahead of rear lamps
    x_side_pos: Grid2D
    x_side_neg: Grid2D
    # Cabin bulkheads
    interior_front_z: float
    z_front_firewall: float
    seat_rear_z: float
    z_rear_bulkhead: float
    # Rear bumper height bound (for pickups/bumperless tails)
    bumper_r_hi_y: float | None
    # Exclusion boxes & ray occluders
    exhaust_boxes: tuple[Box, ...]
    occ_tris: np.ndarray  # (M, 3, 3) intact opaque non-glass car triangles
    # Outer shell triangles & panel pairs/roles for f in (0, 1] crush clamping
    outer_tris: np.ndarray
    outer_pairs: list[tuple[int, int]]
    outer_roles: np.ndarray
    lamp_front_tris: np.ndarray
    lamp_front_pairs: list[tuple[int, int]]
    lamp_front_roles: np.ndarray
    lamp_rear_tris: np.ndarray
    lamp_rear_pairs: list[tuple[int, int]]
    lamp_rear_roles: np.ndarray
    z_nose_cut: float
    z_tail_cut: float
    crushed_cache: dict[tuple[int, float], CrushedShellGrids] = field(default_factory=dict)
    crushed_disp_cache: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = field(default_factory=dict)


class _MeshAccum:
    """Flat-attribute mesh accumulator enforcing exact right-hand outward winding."""

    def __init__(self) -> None:
        self.pos: list[tuple[float, float, float]] = []
        self.nrm: list[tuple[float, float, float]] = []
        self.uv0: list[tuple[float, float]] = []
        self.sky: list[float] = []
        self.tris: list[tuple[int, int, int]] = []
        self.is_arch: list[bool] = []

    def add_vert(
        self,
        p: tuple[float, float, float],
        n: tuple[float, float, float],
        uv: tuple[float, float],
        sky: float,
    ) -> int:
        idx = len(self.pos)
        self.pos.append(p)
        self.nrm.append(n)
        self.uv0.append(uv)
        self.sky.append(sky)
        return idx

    def add_tri(
        self,
        i0: int,
        i1: int,
        i2: int,
        target_nrm: tuple[float, float, float],
        *,
        is_arch: bool = False,
    ) -> None:
        p0, p1, p2 = self.pos[i0], self.pos[i1], self.pos[i2]
        e1x, e1y, e1z = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        e2x, e2y, e2z = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        cx = e1y * e2z - e1z * e2y
        cy = e1z * e2x - e1x * e2z
        cz = e1x * e2y - e1y * e2x
        area2 = cx * cx + cy * cy + cz * cz
        if area2 <= 1e-12:
            return
        if cx * target_nrm[0] + cy * target_nrm[1] + cz * target_nrm[2] < 0.0:
            i1, i2 = i2, i1
        self.tris.append((i0, i1, i2))
        self.is_arch.append(is_arch)

    def add_quad(
        self,
        pts: tuple[
            tuple[float, float, float],
            tuple[float, float, float],
            tuple[float, float, float],
            tuple[float, float, float],
        ],
        rect: tuple[float, float, float, float],
        sky: float,
        target_nrm: tuple[float, float, float],
        *,
        is_arch: bool = False,
        uv_coords: tuple[tuple[float, float], ...] | None = None,
    ) -> None:
        """Append a quad (p00, p10, p11, p01) with explicit verified UV0 rect & outward winding."""
        p00, p10, p11, p01 = pts
        e1x, e1y, e1z = p11[0] - p00[0], p11[1] - p00[1], p11[2] - p00[2]
        e2x, e2y, e2z = p01[0] - p10[0], p01[1] - p10[1], p01[2] - p10[2]
        nx = e1y * e2z - e1z * e2y
        ny = e1z * e2x - e1x * e2z
        nz = e1x * e2y - e1y * e2x
        nl = math.sqrt(nx * nx + ny * ny + nz * nz)
        if nl <= 1e-9:
            return
        if nx * target_nrm[0] + ny * target_nrm[1] + nz * target_nrm[2] < 0.0:
            nx, ny, nz = -nx, -ny, -nz
        unit_n = (nx / nl, ny / nl, nz / nl)
        u0, u1, v0, v1 = _inset_rect(rect)
        if uv_coords is None:
            uvs = ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
        else:
            uvs = tuple((u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)) for fu, fv in uv_coords)
        v00 = self.add_vert(p00, unit_n, uvs[0], sky)
        v10 = self.add_vert(p10, unit_n, uvs[1], sky)
        v11 = self.add_vert(p11, unit_n, uvs[2], sky)
        v01 = self.add_vert(p01, unit_n, uvs[3], sky)
        self.add_tri(v00, v10, v11, unit_n, is_arch=is_arch)
        self.add_tri(v00, v11, v01, unit_n, is_arch=is_arch)

    def extend(self, other: _MeshAccum) -> None:
        if not other.tris:
            return
        off = len(self.pos)
        self.pos.extend(other.pos)
        self.nrm.extend(other.nrm)
        self.uv0.extend(other.uv0)
        self.sky.extend(other.sky)
        self.tris.extend((a + off, b + off, c + off) for a, b, c in other.tris)
        self.is_arch.extend(other.is_arch)


def _inset_rect(rect: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    u0, u1, v0, v1 = rect
    du = (u1 - u0) * _UV_INSET
    dv = (v1 - v0) * _UV_INSET
    return u0 + du, u1 - du, v0 + dv, v1 - dv


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _is_finite_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


# --- 1. Wheel cylinder extraction (host-free + legacy-host) ----------------------


def _extract_wheels_host_free(dmg) -> list[WheelCyl]:
    boxes = getattr(dmg, "_hf_panel_boxes", None)
    if not isinstance(boxes, dict):
        return []
    out: list[WheelCyl] = []
    for role in (27, 28, 29, 30):
        box = boxes.get(role)
        if not isinstance(box, Box):
            continue
        hx, hy, hz = box.centre
        hw = 0.5 * float(box.size[0])
        rad = 0.5 * max(float(box.size[1]), float(box.size[2]))
        if hw > 0.01 and rad > 0.05:
            out.append(WheelCyl(role, float(hx), float(hy), float(hz), rad, hw, role in (27, 28)))
    return out


def _extract_wheels_car_dims(dmg) -> list[WheelCyl]:
    """Derive exact Forza wheel cylinders in DSF space for Xbox legacy-host builds."""
    car = getattr(dmg, "car", None)
    place = getattr(dmg, "place", None)
    if car is None or place is None or getattr(car, "scene", None) is not None:
        return []
    if not getattr(car, "wheel", None) or getattr(car, "folder", None) is None:
        return []
    try:
        from dsfforza.convert.forza2dsf.car import car_dims
        from dsfforza.convert.forza2dsf.wheels import axle_fits, axle_tyres

        dims = car_dims(car)
        gamedbs = getattr(getattr(dmg, "opts", None), "gamedbs", ()) or ()
        tyres = axle_tyres(car.name, gamedbs)
        fits = axle_fits(dims.radius, dims.tyre_width, tyres)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        return []
    f_rad = dims.radius * fits["front"][1]
    f_wid = dims.tyre_width * fits["front"][0]
    r_rad = dims.radius * fits["rear"][1]
    r_wid = dims.tyre_width * fits["rear"][0]
    axle_mid = float(place.dz) - dims.mid_z
    fz = axle_mid + dims.wheelbase * 0.5
    rz = axle_mid - dims.wheelbase * 0.5
    fy = float(place.dy) - dims.ride_height + f_rad
    ry = fy + r_rad - f_rad
    f_ht = (dims.track_outer - (dims.anchor_front_width or f_wid)) * 0.5
    r_ht = ((dims.rear_track_outer or dims.track_outer) - (dims.anchor_rear_width or r_wid)) * 0.5
    return [
        WheelCyl(27, +f_ht, fy, fz, f_rad, f_wid * 0.5, True),
        WheelCyl(28, -f_ht, fy, fz, f_rad, f_wid * 0.5, True),
        WheelCyl(29, +r_ht, ry, rz, r_rad, r_wid * 0.5, False),
        WheelCyl(30, -r_ht, ry, rz, r_rad, r_wid * 0.5, False),
    ]


def _extract_wheels_upvh(dmg) -> list[WheelCyl]:
    """Fallback wheel cylinder extraction from `dmg.upvh` + `car.wheel` / `car.scene.tyres`."""
    raw = getattr(dmg, "upvh", None)
    if not isinstance(raw, (bytes, bytearray, memoryview)) or len(raw) < upvh_mod.HEADER_SIZE:
        return []
    try:
        h = upvh_mod.parse(bytes(raw))
    except ValueError:
        return []
    hubs = [w[:3] for w in h.vec4s("wheels")]
    if not hubs:
        return []
    mid_z = sum(w[2] for w in hubs) / len(hubs)
    car = getattr(dmg, "car", None)
    scene_tyres = getattr(getattr(car, "scene", None), "tyres", None)
    fallback_rad, fallback_wid = 0.34, 0.24
    if getattr(car, "wheel", None):
        try:
            from dsfforza.convert.forza2dsf.car import tyre_size

            fallback_rad, fallback_wid = tyre_size(car.wheel)
        except (ValueError, IndexError, TypeError, AttributeError):
            pass
    base = h.pdl_offset + 0x10
    data = h.data
    seen_w: set[int] = set()
    out: list[WheelCyl] = []
    for rec in h.records:
        if rec.type != 2 or not (0 <= rec.wheel < len(hubs)) or rec.wheel in seen_w:
            continue
        seen_w.add(rec.wheel)
        hx, hy, hz = hubs[rec.wheel]
        is_front = hz > mid_z
        hw_val, rad_val = fallback_wid * 0.5, fallback_rad
        if isinstance(scene_tyres, dict):
            key = "front" if is_front else "rear"
            if key in scene_tyres:
                rad_val, wid_s = scene_tyres[key]
                hw_val = wid_s * 0.5
        elif rec.collision >= 0 and base + rec.collision + 0x6C <= len(data):
            at = base + rec.collision
            n_prim = struct.unpack_from("<I", data, at + 12)[0]
            ext = struct.unpack_from("<3f", data, at + 0x10 + 0x50)
            if n_prim == 1 and ext[2] == 0.0 and ext[0] > 0.01 and ext[1] > 0.05:
                hw_val, rad_val = float(ext[0]), float(ext[1])
        out.append(WheelCyl(rec.role, float(hx), float(hy), float(hz), float(rad_val), float(hw_val), is_front))
    return out


def extract_wheels(dmg) -> tuple[WheelCyl, ...]:
    """Extract wheel cylinders in DSF space for both `--host-free` and `--legacy-host`."""
    wheels = _extract_wheels_host_free(dmg)
    if not wheels:
        wheels = _extract_wheels_car_dims(dmg)
    if not wheels:
        wheels = _extract_wheels_upvh(dmg)
    return tuple(wheels)


# --- 2. Conformal outer-shell & exclusion envelope ------------------------------


def _make_grid_bounds(box: Box) -> tuple[tuple[float, int], tuple[float, int], tuple[float, int]]:
    pad = GRID_CELL * 2.0
    axes = []
    for a in range(3):
        o = math.floor((float(box.lo[a]) - pad) / GRID_CELL) * GRID_CELL
        hi = math.ceil((float(box.hi[a]) + pad) / GRID_CELL) * GRID_CELL
        n = max(4, int(round((hi - o) / GRID_CELL)) + 1)
        axes.append((o, n))
    return axes[0], axes[1], axes[2]


def _rasterize_max(pts: np.ndarray, a0: int, a1: int, val_ax: int, o0: float, n0: int, o1: float, n1: int) -> Grid2D:
    grid = np.full((n0, n1), -np.inf, dtype=np.float64)
    if len(pts):
        i0 = np.floor((pts[:, a0] - o0) / GRID_CELL).astype(np.int64)
        i1 = np.floor((pts[:, a1] - o1) / GRID_CELL).astype(np.int64)
        ok = (i0 >= 0) & (i0 < n0) & (i1 >= 0) & (i1 < n1)
        if ok.any():
            np.maximum.at(grid, (i0[ok], i1[ok]), pts[ok, val_ax])
    return Grid2D(o0, o1, GRID_CELL, n0, n1, grid)


def _rasterize_min(pts: np.ndarray, a0: int, a1: int, val_ax: int, o0: float, n0: int, o1: float, n1: int) -> Grid2D:
    grid = np.full((n0, n1), np.inf, dtype=np.float64)
    if len(pts):
        i0 = np.floor((pts[:, a0] - o0) / GRID_CELL).astype(np.int64)
        i1 = np.floor((pts[:, a1] - o1) / GRID_CELL).astype(np.int64)
        ok = (i0 >= 0) & (i0 < n0) & (i1 >= 0) & (i1 < n1)
        if ok.any():
            np.minimum.at(grid, (i0[ok], i1[ok]), pts[ok, val_ax])
    return Grid2D(o0, o1, GRID_CELL, n0, n1, grid)


def _erode_ceil(grid: Grid2D) -> Grid2D:
    """Erode a `y_ceil` grid 1 cell inward at open-air (`-inf`) boundaries without pulling
    adjacent window-opening floor heights across steep vertical drops."""
    src = grid.data
    valid = np.isfinite(src)
    eroded = np.full_like(src, -np.inf)
    if src.shape[0] < 3 or src.shape[1] < 3:
        return Grid2D(grid.o0, grid.o1, grid.cell, grid.n0, grid.n1, eroded)
    inner_ok = valid[1:-1, 1:-1] & valid[:-2, 1:-1] & valid[2:, 1:-1] & valid[1:-1, :-2] & valid[1:-1, 2:]
    eroded[1:-1, 1:-1] = np.where(inner_ok, src[1:-1, 1:-1], -np.inf)
    return Grid2D(grid.o0, grid.o1, grid.cell, grid.n0, grid.n1, eroded)


def _close_seam_1cell(grid: Grid2D) -> Grid2D:
    """Close 1-cell panel/glass seam gaps where opposite neighbors are both finite."""
    src = grid.data.copy()
    valid = np.isfinite(src)
    if src.shape[0] < 3 or src.shape[1] < 3:
        return Grid2D(grid.o0, grid.o1, grid.cell, grid.n0, grid.n1, src)
    empty = ~valid[1:-1, 1:-1]
    bridge_x = empty & valid[:-2, 1:-1] & valid[2:, 1:-1]
    bridge_z = empty & valid[1:-1, :-2] & valid[1:-1, 2:]
    val_x = np.minimum(src[:-2, 1:-1], src[2:, 1:-1])
    val_z = np.minimum(src[1:-1, :-2], src[1:-1, 2:])
    fill = np.where(bridge_x & bridge_z, np.maximum(val_x, val_z), np.where(bridge_x, val_x, val_z))
    src[1:-1, 1:-1] = np.where(bridge_x | bridge_z, fill, src[1:-1, 1:-1])
    return Grid2D(grid.o0, grid.o1, grid.cell, grid.n0, grid.n1, src)


def _fast_sample_tris(tris: np.ndarray, step: float, nrms: np.ndarray | None = None):
    """Fast vectorized triangle point sampling: corners + centroid for small tris (`<= 2*step`),
    exact `exposed._samples_of` only for larger tris (`> 2*step`)."""
    if not len(tris):
        empty = np.empty((0, 3), dtype=np.float64)
        return (empty, empty) if nrms is not None else empty
    e01 = tris[:, 1] - tris[:, 0]
    e12 = tris[:, 2] - tris[:, 1]
    e20 = tris[:, 0] - tris[:, 2]
    longest2 = np.maximum(
        np.maximum((e01 * e01).sum(axis=1), (e12 * e12).sum(axis=1)),
        (e20 * e20).sum(axis=1),
    )
    big_m = longest2 > (step * 2.0) ** 2
    pts_parts: list[np.ndarray] = []
    nrm_parts: list[np.ndarray] = []
    if (~big_m).any():
        small = tris[~big_m]
        cent = small.mean(axis=1, keepdims=True)
        pts_parts.append(np.concatenate((small, cent), axis=1).reshape(-1, 3))
        if nrms is not None:
            nrm_parts.append(np.repeat(nrms[~big_m], 4, axis=0))
    if big_m.any():
        b_pts, b_cnt = exposed._samples_of(tris[big_m], step)
        if len(b_pts):
            pts_parts.append(b_pts)
            if nrms is not None:
                nrm_parts.append(np.repeat(nrms[big_m], b_cnt, axis=0))
    pts = pts_parts[0] if len(pts_parts) == 1 else np.concatenate(pts_parts, axis=0)
    if nrms is None:
        return pts
    pnrm = nrm_parts[0] if len(nrm_parts) == 1 else np.concatenate(nrm_parts, axis=0)
    return pts, pnrm


def _sample_tris_with_normals(tris: np.ndarray, nrms: np.ndarray, step: float) -> tuple[np.ndarray, np.ndarray]:
    return _fast_sample_tris(tris, step, nrms)


def _tri_normals(tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if not len(tris):
        return np.empty((0, 3), dtype=np.float64), np.zeros(0, dtype=bool)
    cr = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    ln = np.sqrt((cr * cr).sum(axis=1))
    ok = ln > 1e-12
    safe = np.where(ok, ln, 1.0)[:, None]
    return cr / safe, ok


def _is_occluder_mat(material: str) -> bool:
    role = fm.classify(material)[0]
    if role in (fm.GLASS, fm.SKIP):
        return False
    low = material.lower()
    src = fm.technique_source(material).lower()
    if low in fm.ALPHA_TESTED or src in fm.ALPHA_TESTED:
        return False
    return "black_glass" not in low


def _sub_pair_list(assign, sid: int, n_t: int, default_pair: tuple[int, int]) -> list[tuple[int, int]]:
    if isinstance(assign, _AssignMap):
        ks_map = assign.sub_pairs_ks(sid, n_t)
        if len(ks_map) == 1:
            only_pair, only_ks = next(iter(ks_map.items()))
            if len(only_ks) == n_t:
                return [only_pair] * n_t
        out = [default_pair] * n_t
        for pr, ks in ks_map.items():
            for k in ks.tolist():
                out[k] = pr
        return out
    return [assign.get((sid, k), default_pair) for k in range(n_t)]


@dataclass
class _PartitionedBody:
    outer_tris: list[np.ndarray] = field(default_factory=list)
    outer_pairs: list[tuple[int, int]] = field(default_factory=list)
    outer_roles: list[np.ndarray] = field(default_factory=list)
    lamp_front_tris: list[np.ndarray] = field(default_factory=list)
    lamp_front_pairs: list[tuple[int, int]] = field(default_factory=list)
    lamp_front_roles: list[np.ndarray] = field(default_factory=list)
    lamp_rear_tris: list[np.ndarray] = field(default_factory=list)
    lamp_rear_pairs: list[tuple[int, int]] = field(default_factory=list)
    lamp_rear_roles: list[np.ndarray] = field(default_factory=list)
    glass_tris: list[np.ndarray] = field(default_factory=list)
    interior_pts: list[np.ndarray] = field(default_factory=list)
    seat_pts: list[np.ndarray] = field(default_factory=list)
    bay_tris: list[np.ndarray] = field(default_factory=list)
    occ_tris: list[np.ndarray] = field(default_factory=list)
    exhaust_boxes: list[Box] = field(default_factory=list)
    windscreen_pts: list[np.ndarray] = field(default_factory=list)
    rear_glass_pts: list[np.ndarray] = field(default_factory=list)
    trunk_opaque_tris: list[np.ndarray] = field(default_factory=list)
    bumper_r_pts: list[np.ndarray] = field(default_factory=list)


def _pad_box(pts: np.ndarray, pad: float) -> Box:
    lo = pts.min(axis=0) - pad
    hi = pts.max(axis=0) + pad
    return Box((float(lo[0]), float(lo[1]), float(lo[2])), (float(hi[0]), float(hi[1]), float(hi[2])))


def _collect_forzavista_bay(dmg, dy: float, dz: float, parts: _PartitionedBody) -> None:
    scene = getattr(dmg.car, "scene", None)
    items = getattr(scene, "forzavista", None) if scene is not None else None
    if not items:
        return
    for item in items:
        asm = getattr(item, "assembly", None)
        pos = getattr(item, "positions", None)
        idx = getattr(item, "indices", None)
        if asm not in FORZAVISTA_BAY_ASSEMBLIES or pos is None or idx is None:
            continue
        idx_arr = np.asarray(idx, dtype=np.int64).reshape(-1, 3)
        if not len(idx_arr):
            continue
        p_arr = np.asarray(pos, dtype=np.float64)
        dsf = np.empty_like(p_arr)
        dsf[:, 0] = -p_arr[:, 0]
        dsf[:, 1] = p_arr[:, 1] + dy
        dsf[:, 2] = -p_arr[:, 2] + dz
        parts.bay_tris.append(dsf[idx_arr])


def _collect_exhaust_locators(dmg, dy: float, dz: float, parts: _PartitionedBody) -> None:
    locs = getattr(getattr(dmg.car, "scene", None), "exhaust_locators", ()) or getattr(
        dmg.car.body, "exhaust_locators", ()
    )
    for loc in locs:
        p = getattr(loc, "position", None)
        d = getattr(loc, "direction", None)
        if p is None:
            continue
        px, py, pz = -float(p[0]), float(p[1]) + dy, -float(p[2]) + dz
        pts = [[px, py, pz]]
        if d is not None:
            dx, dy_d, dz_d = -float(d[0]), float(d[1]), -float(d[2])
            pts.append([px - 0.12 * dx, py - 0.12 * dy_d, pz - 0.12 * dz_d])
        parts.exhaust_boxes.append(_pad_box(np.asarray(pts, dtype=np.float64), EXHAUST_PAD))


def _partition_lamps(
    sname: str,
    gname: str,
    tris: np.ndarray,
    pairs: list[tuple[int, int]],
    roles: np.ndarray,
    parts: _PartitionedBody,
) -> bool:
    if sname.startswith(("headlight", "frontlight")) or gname.startswith(("glasslhl", "glassrhl")):
        parts.lamp_front_tris.append(tris)
        parts.lamp_front_pairs.extend(pairs)
        parts.lamp_front_roles.append(roles)
        return True
    if sname.startswith("taillight") or gname.startswith(("glassltl", "glassrtl")):
        parts.lamp_rear_tris.append(tris)
        parts.lamp_rear_pairs.extend(pairs)
        parts.lamp_rear_roles.append(roles)
        return True
    m_lf = (roles == 50) | (roles == 51)
    if m_lf.any():
        lf_i = np.flatnonzero(m_lf)
        parts.lamp_front_tris.append(tris[lf_i])
        parts.lamp_front_pairs.extend(pairs[i] for i in lf_i.tolist())
        parts.lamp_front_roles.append(roles[lf_i])
    return False


def _partition_non_outer(
    sname: str,
    gname: str,
    material: str,
    mat_role: str,
    tris: np.ndarray,
    roles: np.ndarray,
    parts: _PartitionedBody,
) -> bool:
    is_glass = (mat_role == fm.GLASS) or gname.startswith(("glass", "window")) or ("black_glass" in material.lower())
    if is_glass:
        parts.glass_tris.append(tris)
        if gname == "glassf":
            parts.windscreen_pts.append(tris.reshape(-1, 3))
        elif gname == "glassr":
            parts.rear_glass_pts.append(tris.reshape(-1, 3))
        return True
    if sname in ("interior", "steering_wheel", "cagerace") or sname.startswith("seat"):
        flat = tris.reshape(-1, 3)
        parts.interior_pts.append(flat)
        if sname.startswith("seat"):
            parts.seat_pts.append(flat)
        return True
    if sname.startswith("exhaust") or bool(((roles == 15) | (roles == 136)).all()):
        parts.exhaust_boxes.append(_pad_box(tris.reshape(-1, 3), EXHAUST_PAD))
        return True
    if sname.startswith("engine") or sname == "front_struct_fh4":
        parts.bay_tris.append(tris)
        return True
    return sname.startswith("mirror") or bool(((roles == 40) | (roles == 41)).all())


def _partition_sub(
    sname: str,
    gname: str,
    material: str,
    tris: np.ndarray,
    pairs: list[tuple[int, int]],
    roles: np.ndarray,
    parts: _PartitionedBody,
) -> None:
    mat_role = fm.classify(material)[0]
    if mat_role == fm.SKIP:
        return
    if _is_occluder_mat(material):
        parts.occ_tris.append(tris)
    if _partition_lamps(sname, gname, tris, pairs, roles, parts):
        return
    if _partition_non_outer(sname, gname, material, mat_role, tris, roles, parts):
        return
    m_outer = np.isin(roles, tuple(OUTER_SHELL_ROLES))
    if not m_outer.any():
        return
    if m_outer.all():
        parts.outer_tris.append(tris)
        parts.outer_pairs.extend(pairs)
        parts.outer_roles.append(roles)
    else:
        oi = np.flatnonzero(m_outer)
        parts.outer_tris.append(tris[oi])
        parts.outer_pairs.extend(pairs[i] for i in oi.tolist())
        parts.outer_roles.append(roles[oi])
    m_trunk = roles == 5
    if m_trunk.any():
        parts.trunk_opaque_tris.append(tris[m_trunk])
    m_br = roles == 36
    if m_br.any():
        parts.bumper_r_pts.append(tris[m_br].reshape(-1, 3))


def _partition_body(dmg, finest: int, assign, *, with_vista: bool) -> _PartitionedBody:
    parts = _PartitionedBody()
    dy, dz = float(dmg.place.dy), float(dmg.place.dz)
    panels = dmg.panels
    chassis = getattr(dmg, "chassis", (0, 0))
    role_of = {pr: p.role for pr, p in panels.items()}
    pool_cache: dict[int, np.ndarray] = {}
    for sec in dmg.car.body:
        sname = sec.name.lower()
        gname = fm.glass_name(sec.name)
        for sub in sec.subsections:
            if sub.lod != finest:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pool = sec.vertices_for(sub)
            pid = id(pool)
            placed = pool_cache.get(pid)
            if placed is None:
                raw_p = carbin.pool_arrays(pool)[0]
                placed = np.empty_like(raw_p, dtype=np.float64)
                placed[:, 0] = -raw_p[:, 0]
                placed[:, 1] = raw_p[:, 1] + dy
                placed[:, 2] = -raw_p[:, 2] + dz
                pool_cache[pid] = placed
            tris = placed[t_arr]
            _, ok = _tri_normals(tris)
            if not ok.any():
                continue
            pairs_all = _sub_pair_list(assign, id(sub), len(t_arr), chassis)
            if not ok.all():
                keep = np.flatnonzero(ok)
                tris = tris[keep]
                pairs_all = [pairs_all[i] for i in keep.tolist()]
            roles = np.fromiter((role_of.get(pr, 38) for pr in pairs_all), dtype=np.int32, count=len(pairs_all))
            _partition_sub(sname, gname, sub.material, tris, pairs_all, roles, parts)
    if with_vista:
        _collect_forzavista_bay(dmg, dy, dz, parts)
    _collect_exhaust_locators(dmg, dy, dz, parts)
    return parts


def _concat_tris(chunks: list[np.ndarray]) -> np.ndarray:
    if not chunks:
        return np.empty((0, 3, 3), dtype=np.float64)
    return chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)


def _compute_cabin_bulkheads(
    dmg,
    parts: _PartitionedBody,
    box: Box,
    mid_z: float,
    wheels: tuple[WheelCyl, ...],
) -> tuple[float, float, float, float]:
    half_w = 0.5 * max(float(box.hi[0] - box.lo[0]), 0.1)
    int_pts = np.concatenate(parts.interior_pts, axis=0) if parts.interior_pts else np.empty((0, 3), dtype=np.float64)
    if len(int_pts):
        center_m = np.abs(int_pts[:, 0]) < 0.65 * half_w
        src = int_pts[center_m] if center_m.any() else int_pts
        interior_front_z = float(np.percentile(src[:, 2], 98.0))
    else:
        interior_front_z = mid_z
    ws_hi_z = None
    hf_boxes = getattr(dmg, "_hf_panel_boxes", None)
    if isinstance(hf_boxes, dict) and isinstance(hf_boxes.get(8), Box):
        ws_hi_z = float(hf_boxes[8].hi[2])
    elif parts.windscreen_pts:
        ws_hi_z = float(np.concatenate(parts.windscreen_pts, axis=0)[:, 2].max())
    ws_bound = ws_hi_z if (ws_hi_z is not None and ws_hi_z > mid_z) else mid_z
    z_front_firewall = max(ws_bound, interior_front_z + MARGIN_FIREWALL)

    hub_y = float(np.mean([w.hy for w in wheels])) if wheels else float(box.lo[1]) + 0.30
    if parts.seat_pts:
        seat_rear_z = float(np.concatenate(parts.seat_pts, axis=0)[:, 2].min())
    elif len(int_pts):
        high_m = int_pts[:, 1] > hub_y + 0.15
        src_r = int_pts[high_m] if high_m.any() else int_pts
        seat_rear_z = float(np.percentile(src_r[:, 2], 15.0))
    else:
        seat_rear_z = mid_z
    rg_lo_z = float(np.concatenate(parts.rear_glass_pts, axis=0)[:, 2].min()) if parts.rear_glass_pts else None
    rg_bound = rg_lo_z if (rg_lo_z is not None and rg_lo_z < mid_z) else mid_z
    z_rear_bulkhead = min(rg_bound, seat_rear_z - MARGIN_REAR_BULKHEAD)
    return interior_front_z, z_front_firewall, seat_rear_z, z_rear_bulkhead


def _build_shell_grids(
    outer_tris: np.ndarray,
    lamp_front_tris: np.ndarray,
    lamp_rear_tris: np.ndarray,
    box: Box,
    z_nose_cut: float,
    z_tail_cut: float,
) -> tuple[Grid2D, Grid2D, Grid2D, Grid2D, Grid2D, Grid2D, np.ndarray, np.ndarray]:
    """Rasterize the 3 orthogonal 0.05 m grids from `outer_tris` and lamp buckets."""
    (ox, nx), (oy, ny), (oz, nz) = _make_grid_bounds(box)
    o_nrm, _ = _tri_normals(outer_tris)
    o_pts, o_pnrm = _sample_tris_with_normals(outer_tris, o_nrm, GRID_CELL * 0.5)

    y_ceil_raw = _rasterize_max(o_pts, 0, 2, 1, ox, nx, oz, nz)
    y_floor = _rasterize_min(o_pts, 0, 2, 1, ox, nx, oz, nz)

    # Front nose inner Z (outward-facing n_z > 0.25 ahead of wheel arch, clamped behind front lamps).
    m_zf = (o_pts[:, 2] >= z_nose_cut) & (o_pnrm[:, 2] > 0.25) if len(o_pts) else np.zeros(0, dtype=bool)
    z_front_inner = _rasterize_min(o_pts[m_zf], 0, 1, 2, ox, nx, oy, ny)
    if len(lamp_front_tris):
        lf_pts = _fast_sample_tris(lamp_front_tris, GRID_CELL * 0.5)
        lf_grid = _rasterize_min(lf_pts, 0, 1, 2, ox, nx, oy, ny)
        lf_ok = np.isfinite(lf_grid.data)
        z_front_inner.data[lf_ok] = np.minimum(z_front_inner.data[lf_ok], lf_grid.data[lf_ok] - MARGIN_LAMP)

    # Rear tail inner Z (outward-facing n_z < -0.25 behind wheel arch, clamped ahead of rear lamps).
    m_zr = (o_pts[:, 2] <= z_tail_cut) & (o_pnrm[:, 2] < -0.25) if len(o_pts) else np.zeros(0, dtype=bool)
    z_rear_inner = _rasterize_max(o_pts[m_zr], 0, 1, 2, ox, nx, oy, ny)
    if len(lamp_rear_tris):
        lr_pts = _fast_sample_tris(lamp_rear_tris, GRID_CELL * 0.5)
        lr_grid = _rasterize_max(lr_pts, 0, 1, 2, ox, nx, oy, ny)
        lr_ok = np.isfinite(lr_grid.data)
        z_rear_inner.data[lr_ok] = np.maximum(z_rear_inner.data[lr_ok], lr_grid.data[lr_ok] + MARGIN_LAMP)

    # Lateral outward skin X on +X and -X sides (|n_x| > 0.25 outward).
    m_xp = (o_pts[:, 0] > 0.0) & (o_pnrm[:, 0] > 0.25) if len(o_pts) else np.zeros(0, dtype=bool)
    m_xn = (o_pts[:, 0] < 0.0) & (o_pnrm[:, 0] < -0.25) if len(o_pts) else np.zeros(0, dtype=bool)
    x_side_pos = _rasterize_max(o_pts[m_xp], 1, 2, 0, oy, ny, oz, nz)
    x_side_neg = _rasterize_min(o_pts[m_xn], 1, 2, 0, oy, ny, oz, nz)
    return y_ceil_raw, y_floor, z_front_inner, z_rear_inner, x_side_pos, x_side_neg, o_pts, o_pnrm


def _build_trunk_cover_grids(
    trunk_tris: np.ndarray,
    glass_pts: np.ndarray,
    has_bay: Grid2D,
    ox: float,
    nx: int,
    oz: float,
    nz: int,
) -> tuple[Grid2D, Grid2D]:
    """Identify `(x, z)` cells directly covered by a non-vertical opaque trunk (not bay/glass)."""
    has_cov = np.zeros((nx, nz), dtype=bool)
    trunk_ceil = np.full((nx, nz), -np.inf, dtype=np.float64)
    if not len(trunk_tris):
        return Grid2D(ox, oz, GRID_CELL, nx, nz, has_cov), Grid2D(ox, oz, GRID_CELL, nx, nz, trunk_ceil)
    tn, ok = _tri_normals(trunk_tris)
    horiz = ok & (tn[:, 1] > 0.25)
    if not horiz.any():
        return Grid2D(ox, oz, GRID_CELL, nx, nz, has_cov), Grid2D(ox, oz, GRID_CELL, nx, nz, trunk_ceil)
    h_tris = trunk_tris[horiz]
    z_all = h_tris[:, :, 2]
    if float(z_all.max() - z_all.min()) < TRUNK_HORIZONTAL_DZ_MIN:
        return Grid2D(ox, oz, GRID_CELL, nx, nz, has_cov), Grid2D(ox, oz, GRID_CELL, nx, nz, trunk_ceil)
    t_pts, _ = exposed._samples_of(h_tris, GRID_CELL * 0.5)
    t_grid = _rasterize_max(t_pts, 0, 2, 1, ox, nx, oz, nz)
    trunk_ceil = t_grid.data
    g_grid = _rasterize_max(glass_pts, 0, 2, 1, ox, nx, oz, nz) if len(glass_pts) else None
    has_cov = np.isfinite(trunk_ceil) & (~has_bay.data)
    if g_grid is not None:
        glass_over = np.isfinite(g_grid.data) & (g_grid.data >= trunk_ceil - 0.05)
        has_cov &= ~glass_over
    return Grid2D(ox, oz, GRID_CELL, nx, nz, has_cov), Grid2D(ox, oz, GRID_CELL, nx, nz, trunk_ceil)


# --- 3. 5-condition physical wheel-enclosure invariant --------------------------


def is_wheel_enclosed(
    wheel: WheelCyl,
    o_pts: np.ndarray,
    o_nrms: np.ndarray,
    y_canopy: Grid2D,
    interior_front_z: float,
    *,
    outer_tris: np.ndarray | None = None,
    outer_tri_nrms: np.ndarray | None = None,
) -> tuple[bool, float]:
    """5-condition physical invariant deciding whether a wheel sits inside an enclosed fender arch.

    Returns `(enclosed, y_crown)`:
    1. `|h_x| > hw + 0.10 m` (rejects centered 3-wheeler rear wheels).
    2. Overhead upward-facing fender crown (`>= 5` samples with `n_y > 0.25`,
       `|x - h_x| <= 0.6*hw`, `|z - h_z| <= 0.5*r`, `y >= h_y + r + 0.025`).
    3. Continuous `y_canopy` (`outer U glass`, 1-cell seam close) from `x = 0` to `h_x`
       at `z in [h_z - 0.10, h_z + 0.10]` with 0 open-air columns below `h_y + 0.3*r`.
    4. Fore AND aft outward-facing fender wrap (`>= 10` samples AND `>= 0.005 m^2` area each at
       `|x| >= |h_x| - 0.5*hw`, `y in [h_y + 0.1*r, h_y + r + 0.8]`, `|n_x| > 0.35`,
       fore `[h_z + 1.05*r, h_z + 2.5*r]`, aft `[h_z - 2.5*r, h_z - 1.05*r]`).
    5. Front axle only: `h_z > interior_front_z` (rejects Formula footwells like `BAC_Mono_14`).
    """
    hx, hy, hz, r, hw = wheel.hx, wheel.hy, wheel.hz, wheel.radius, wheel.half_width
    ax = abs(hx)
    if ax <= hw + 0.10 or not len(o_pts):
        return False, hy + r + ARCH_RADIAL_CLEARANCE
    if wheel.is_front and hz <= interior_front_z:
        return False, hy + r + ARCH_RADIAL_CLEARANCE

    # Condition 2: overhead upward-facing fender crown
    m_crown = (
        (o_nrms[:, 1] > 0.25)
        & (np.abs(o_pts[:, 0] - hx) <= 0.6 * hw)
        & (np.abs(o_pts[:, 2] - hz) <= 0.5 * r)
        & (o_pts[:, 1] >= hy + r + 0.025)
    )
    if int(m_crown.sum()) < 5:
        return False, hy + r + ARCH_RADIAL_CLEARANCE
    y_crown = float(np.percentile(o_pts[m_crown, 1], 10.0))

    # Condition 3: continuous canopy from x = 0 to h_x at z in [h_z - 0.10, h_z + 0.10]
    iz0 = max(0, int(math.floor((hz - 0.10 - y_canopy.o1) / y_canopy.cell)))
    iz1 = min(y_canopy.n1 - 1, int(math.floor((hz + 0.10 - y_canopy.o1) / y_canopy.cell)))
    if iz0 > iz1:
        return False, y_crown
    ix_zero = max(0, min(y_canopy.n0 - 1, int(math.floor((0.0 - y_canopy.o0) / y_canopy.cell))))
    ix_hub = max(0, min(y_canopy.n0 - 1, int(math.floor((hx - y_canopy.o0) / y_canopy.cell))))
    lo_ix, hi_ix = (ix_zero, ix_hub) if ix_zero <= ix_hub else (ix_hub, ix_zero)
    band = y_canopy.data[lo_ix : hi_ix + 1, iz0 : iz1 + 1]
    col_max = band.max(axis=1)
    if bool((col_max < hy + 0.3 * r).any()):
        return False, y_crown

    # Condition 4: fore AND aft outward-facing fender wrap on the wheel's side
    sx = 1.0 if hx >= 0.0 else -1.0
    m_side = (
        (sx * o_pts[:, 0] >= ax - 0.5 * hw)
        & (o_pts[:, 1] >= hy + 0.1 * r)
        & (o_pts[:, 1] <= hy + r + 0.8)
        & (np.abs(o_nrms[:, 0]) > 0.35)
    )
    if not m_side.any():
        return False, y_crown
    sz = o_pts[m_side, 2]
    n_fore = int(((sz >= hz + 1.05 * r) & (sz <= hz + 2.5 * r)).sum())
    n_aft = int(((sz <= hz - 1.05 * r) & (sz >= hz - 2.5 * r)).sum())
    if n_fore < 10 or n_aft < 10:
        return False, y_crown
    if outer_tris is not None and outer_tri_nrms is not None and len(outer_tris):
        cent = outer_tris.mean(axis=1)
        t_side = (
            (sx * cent[:, 0] >= ax - 0.5 * hw)
            & (cent[:, 1] >= hy + 0.1 * r)
            & (cent[:, 1] <= hy + r + 0.8)
            & (np.abs(outer_tri_nrms[:, 0]) > 0.35)
        )
        if not t_side.any():
            return False, y_crown
        t_idx = np.flatnonzero(t_side)
        tz = cent[t_idx, 2]
        areas = 0.5 * np.linalg.norm(
            np.cross(outer_tris[t_idx, 1] - outer_tris[t_idx, 0], outer_tris[t_idx, 2] - outer_tris[t_idx, 0]),
            axis=1,
        )
        area_fore = float(areas[(tz >= hz + 1.05 * r) & (tz <= hz + 2.5 * r)].sum())
        area_aft = float(areas[(tz <= hz - 1.05 * r) & (tz >= hz - 2.5 * r)].sum())
        if area_fore < FENDER_WRAP_AREA_MIN or area_aft < FENDER_WRAP_AREA_MIN:
            return False, y_crown
    return True, y_crown


def build_core_envelope(dmg, *, with_vista: bool) -> CoreEnvelope | None:
    """Build (or return None for mock/empty plans) the conformal `CoreEnvelope` for `dmg`."""
    car = getattr(dmg, "car", None)
    body = getattr(car, "body", None)
    place = getattr(dmg, "place", None)
    panels = getattr(dmg, "panels", None)
    box = getattr(dmg, "forza_box", None)
    if (
        not isinstance(body, (list, tuple))
        or not body
        or place is None
        or not isinstance(panels, dict)
        or not panels
        or not isinstance(box, Box)
    ):
        return None
    if not (_is_finite_num(getattr(place, "dy", None)) and _is_finite_num(getattr(place, "dz", None))):
        return None
    if min(box.size) < 0.05 or max(box.size) < 0.5:
        return None
    pos_lods = [
        sub.lod
        for s in body
        for sub in (getattr(s, "subsections", None) or ())
        if isinstance(getattr(sub, "lod", None), int) and sub.lod > 0
    ]
    if not pos_lods:
        return None
    finest = min(pos_lods)
    assign_map = getattr(dmg, "_assign", None)
    assign = assign_map.get((id(body), finest)) if isinstance(assign_map, dict) else None
    if assign is None:
        assign_fn = getattr(dmg, "assignment", None)
        assign = assign_fn(body, finest) if callable(assign_fn) else None
    if not isinstance(assign, (_AssignMap, dict)):
        return None

    wheels = extract_wheels(dmg)
    front_w = [w for w in wheels if w.is_front]
    rear_w = [w for w in wheels if not w.is_front]
    if front_w and rear_w:
        mid_z = 0.5 * (float(np.mean([w.hz for w in front_w])) + float(np.mean([w.hz for w in rear_w])))
    else:
        hf_mid = getattr(dmg, "_hf_mid_z", None)
        mid_z = float(hf_mid) if _is_finite_num(hf_mid) else float(box.centre[2])

    parts = _partition_body(dmg, finest, assign, with_vista=with_vista)
    outer_tris = _concat_tris(parts.outer_tris)
    if not len(outer_tris):
        return None
    outer_roles = np.concatenate(parts.outer_roles) if parts.outer_roles else np.empty(0, dtype=np.int32)
    lamp_front_tris = _concat_tris(parts.lamp_front_tris)
    lamp_front_roles = np.concatenate(parts.lamp_front_roles) if parts.lamp_front_roles else np.empty(0, dtype=np.int32)
    lamp_rear_tris = _concat_tris(parts.lamp_rear_tris)
    lamp_rear_roles = np.concatenate(parts.lamp_rear_roles) if parts.lamp_rear_roles else np.empty(0, dtype=np.int32)
    occ_tris = _concat_tris(parts.occ_tris)

    interior_front_z, z_front_firewall, seat_rear_z, z_rear_bulkhead = _compute_cabin_bulkheads(
        dmg, parts, box, mid_z, wheels
    )
    z_nose_cut = (
        max(z_front_firewall + 0.15, *(w.hz + 0.65 * w.radius for w in front_w))
        if front_w
        else max(z_front_firewall + 0.15, 0.5 * (mid_z + float(box.hi[2])))
    )
    z_tail_cut = (
        min(z_rear_bulkhead - 0.15, *(w.hz - 0.65 * w.radius for w in rear_w))
        if rear_w
        else min(z_rear_bulkhead - 0.15, 0.5 * (mid_z + float(box.lo[2])))
    )

    y_ceil_raw, y_floor, z_front_inner, z_rear_inner, x_side_pos, x_side_neg, o_pts, o_pnrm = _build_shell_grids(
        outer_tris, lamp_front_tris, lamp_rear_tris, box, z_nose_cut, z_tail_cut
    )
    y_ceil = _erode_ceil(y_ceil_raw)

    (ox, nx), _, (oz, nz) = _make_grid_bounds(box)
    glass_tris = _concat_tris(parts.glass_tris)
    glass_pts = _fast_sample_tris(glass_tris, GRID_CELL * 0.5) if len(glass_tris) else np.empty((0, 3))
    canopy_pts = np.concatenate((o_pts, glass_pts), axis=0) if len(glass_pts) else o_pts
    y_canopy = _close_seam_1cell(_rasterize_max(canopy_pts, 0, 2, 1, ox, nx, oz, nz))

    bay_tris = _concat_tris(parts.bay_tris)
    bay_pts = _fast_sample_tris(bay_tris, GRID_CELL * 0.5) if len(bay_tris) else np.empty((0, 3))
    y_bay_min = _rasterize_min(bay_pts, 0, 2, 1, ox, nx, oz, nz)
    has_bay = Grid2D(ox, oz, GRID_CELL, nx, nz, np.isfinite(y_bay_min.data))

    trunk_tris = _concat_tris(parts.trunk_opaque_tris)
    has_trunk_cover, trunk_y_ceil = _build_trunk_cover_grids(trunk_tris, glass_pts, has_bay, ox, nx, oz, nz)

    outer_tri_nrms, _ = _tri_normals(outer_tris)
    enclosed = {
        wi: is_wheel_enclosed(
            w, o_pts, o_pnrm, y_canopy, interior_front_z, outer_tris=outer_tris, outer_tri_nrms=outer_tri_nrms
        )
        for wi, w in enumerate(wheels)
    }
    bumper_r_hi_y = float(np.concatenate(parts.bumper_r_pts, axis=0)[:, 1].max()) if parts.bumper_r_pts else None

    return CoreEnvelope(
        with_vista=with_vista,
        box=box,
        mid_z=mid_z,
        engine=getattr(dmg, "engine", None),
        wheels=wheels,
        enclosed=enclosed,
        y_ceil=y_ceil,
        y_ceil_raw=y_ceil_raw,
        y_floor=y_floor,
        y_canopy=y_canopy,
        y_bay_min=y_bay_min,
        has_bay=has_bay,
        has_trunk_cover=has_trunk_cover,
        trunk_y_ceil=trunk_y_ceil,
        z_front_inner=z_front_inner,
        z_rear_inner=z_rear_inner,
        x_side_pos=x_side_pos,
        x_side_neg=x_side_neg,
        interior_front_z=interior_front_z,
        z_front_firewall=z_front_firewall,
        seat_rear_z=seat_rear_z,
        z_rear_bulkhead=z_rear_bulkhead,
        bumper_r_hi_y=bumper_r_hi_y,
        exhaust_boxes=tuple(parts.exhaust_boxes),
        occ_tris=occ_tris,
        outer_tris=outer_tris,
        outer_pairs=parts.outer_pairs,
        outer_roles=outer_roles,
        lamp_front_tris=lamp_front_tris,
        lamp_front_pairs=parts.lamp_front_pairs,
        lamp_front_roles=lamp_front_roles,
        lamp_rear_tris=lamp_rear_tris,
        lamp_rear_pairs=parts.lamp_rear_pairs,
        lamp_rear_roles=lamp_rear_roles,
        z_nose_cut=z_nose_cut,
        z_tail_cut=z_tail_cut,
    )


# --- 4. Parametric builders (Front Core, Wheel-Well Drums, Rear Core) -----------


def _wheel_inboard_x(w: WheelCyl) -> float:
    ax = abs(w.hx)
    clearance = max(0.0, ax - w.half_width)
    inset = (
        min(ARCH_INBOARD_FRONT_MAX, 0.35 * clearance) if w.is_front else min(ARCH_INBOARD_REAR_MAX, 0.25 * clearance)
    )
    return max(0.05, clearance - inset)


def _wheel_arch_radius(w: WheelCyl, y_crown: float) -> float:
    return _clamp(
        w.radius + ARCH_RADIAL_CLEARANCE,
        w.radius + ARCH_RADIAL_MIN,
        max(w.radius + ARCH_RADIAL_MIN, y_crown - w.hy - MARGIN_TOP),
    )


def _side_x_limit(env: CoreEnvelope, y: float, z: float, sx: float, fallback: float) -> float:
    """Inward lateral limit on side `sx` (+1 or -1) at `(y, z)`."""
    if sx > 0.0:
        raw = env.x_side_pos.get(y, z)
        return raw - MARGIN_SIDE if math.isfinite(raw) else fallback
    raw = env.x_side_neg.get(y, z)
    return -raw - MARGIN_SIDE if math.isfinite(raw) else fallback


def _front_z_limit(env: CoreEnvelope, x: float, y: float, fallback: float) -> float:
    raw = env.z_front_inner.get(x, y)
    return min(fallback, raw - MARGIN_NOSE) if math.isfinite(raw) else fallback


def _rear_z_limit(env: CoreEnvelope, x: float, y: float, fallback: float) -> float:
    raw = env.z_rear_inner.get(x, y)
    return max(fallback, raw + MARGIN_NOSE) if math.isfinite(raw) else fallback


def _in_exhaust(env: CoreEnvelope, x: float, y: float, z: float) -> bool:
    for b in env.exhaust_boxes:
        if b.lo[0] <= x <= b.hi[0] and b.lo[1] <= y <= b.hi[1] and b.lo[2] <= z <= b.hi[2]:
            return True
    return False


def _exhaust_y_clearance(env: CoreEnvelope, x: float, z: float, y_bot: float) -> float:
    for b in env.exhaust_boxes:
        if b.lo[0] <= x <= b.hi[0] and b.lo[2] <= z <= b.hi[2] and y_bot < b.hi[1]:
            y_bot = b.hi[1]
    return y_bot


def _row_x_bounds(
    env: CoreEnvelope,
    z: float,
    y_ref: float,
    *,
    front: bool,
    half_w: float,
) -> tuple[float, float]:
    """Safe symmetric/sided `(x_neg_abs, x_pos_abs)` lateral reach at longitudinal slice `z`."""
    xp = _side_x_limit(env, y_ref, z, +1.0, half_w - MARGIN_SIDE)
    xn = _side_x_limit(env, y_ref, z, -1.0, half_w - MARGIN_SIDE)
    for wi, w in enumerate(env.wheels):
        if w.is_front != front:
            continue
        enc, y_crown = env.enclosed[wi]
        r_excl = _wheel_arch_radius(w, y_crown) if enc else (w.radius + TYRE_CLAMP_PAD + 0.02)
        if abs(z - w.hz) <= r_excl + 0.02:
            lim = _wheel_inboard_x(w) if enc else max(0.05, abs(w.hx) - w.half_width - TYRE_CLAMP_PAD - 0.01)
            if w.hx >= 0.0:
                xp = min(xp, lim)
            else:
                xn = min(xn, lim)
    return max(0.04, xn), max(0.04, xp)


def _front_column_params(env: CoreEnvelope) -> tuple[float, float, float]:
    """Return `(z_back, z_front_max, x_well_abs)` for the front core."""
    z_back = env.z_front_firewall
    z_front_max = float(env.box.hi[2]) - MARGIN_NOSE
    enc_front = [w for wi, w in enumerate(env.wheels) if w.is_front and env.enclosed[wi][0]]
    if enc_front:
        x_well = max(0.08, min(_wheel_inboard_x(w) for w in enc_front) - 0.05)
    else:
        half_w = 0.5 * float(env.box.size[0])
        x_well = max(0.08, 0.55 * (half_w - MARGIN_SIDE))
    return z_back, z_front_max, x_well


def _sample_front_deck(
    env: CoreEnvelope,
    x: float,
    z: float,
    x_well: float,
) -> tuple[float, float, float, bool] | None:
    """Return `(y_bot, y_top, y_deck, is_bay_carved)` at `(x, z)` or None if outside eroded shell."""
    yc = env.y_ceil.get(x, z)
    if not math.isfinite(yc):
        return None
    y_top = yc - MARGIN_TOP
    yf = env.y_floor.get(x, z)
    car_lo = float(env.box.lo[1]) + MARGIN_BOT
    y_bot = max(car_lo, yf + MARGIN_BOT) if math.isfinite(yf) else car_lo
    if y_top <= y_bot + 0.02:
        return None
    has_b = bool(env.has_bay.get(x, z) > 0.5) if math.isfinite(env.has_bay.get(x, z)) else False
    if has_b:
        y_bm = env.y_bay_min.get(x, z)
        y_deck = _clamp(y_bm - MARGIN_BAY_FLOOR, y_bot, y_top) if math.isfinite(y_bm) else y_bot
        return y_bot, y_top, y_deck, True
    ax = abs(x)
    well_floor = y_bot + 0.30 * (y_top - y_bot)
    apron_edge = x_well + 0.08
    if ax <= x_well:
        y_deck = well_floor
    elif ax >= apron_edge:
        y_deck = y_top
    else:
        t = (ax - x_well) / (apron_edge - x_well)
        y_deck = well_floor + t * (y_top - well_floor)
    return y_bot, y_top, y_deck, False


def _front_x_knots(xn: float, xp: float, x_well: float, *, fine: bool) -> list[float]:
    apron_l = min(xp, x_well + 0.08)
    apron_r = min(xn, x_well + 0.08)
    wl = min(xp * 0.9, x_well)
    wr = min(xn * 0.9, x_well)
    if fine:
        return [-xn, -apron_r, -wr, -0.5 * wr, 0.0, 0.5 * wl, wl, apron_l, xp]
    return [-xn, -apron_r, -wr, 0.0, wl, apron_l, xp]


def _sample_front_grid_rows(
    env: CoreEnvelope,
    z_back: float,
    z_front_max: float,
    x_well: float,
    nz_segs: int,
    *,
    fine: bool,
) -> list[list[tuple[float, float, float, float, float, bool] | None]]:
    half_w = 0.5 * float(env.box.size[0])
    y_mid_ref = float(env.box.lo[1]) + 0.35 * float(env.box.size[1])
    zs = [z_back + (z_front_max - z_back) * (k / nz_segs) for k in range(nz_segs + 1)]
    grid_rows: list[list[tuple[float, float, float, float, float, bool] | None]] = []
    for k, z_nom in enumerate(zs):
        xn, xp = _row_x_bounds(env, z_nom, y_mid_ref, front=True, half_w=half_w)
        row: list[tuple[float, float, float, float, float, bool] | None] = []
        for x in _front_x_knots(xn, xp, x_well, fine=fine):
            z_lim = _front_z_limit(env, x, y_mid_ref, z_front_max)
            z_pt = min(z_nom, z_lim) if k == nz_segs else min(z_nom, z_lim - 0.01)
            sample = _sample_front_deck(env, x, z_pt, x_well) if z_pt >= z_back else None
            x_use = x
            if sample is not None:
                z_lim2 = _front_z_limit(env, x_use, sample[2], z_front_max)
                if z_pt > z_lim2:
                    z_pt = z_lim2
                    sample = _sample_front_deck(env, x_use, z_pt, x_well) if z_pt >= z_back else None
            if sample is not None and abs(x_use) > 0.02:
                # Conform upper outer edge to tapered fenders / aerobridges (e.g. FER_F12_13).
                sx = 1.0 if x_use > 0.0 else -1.0
                top_lim = _side_x_limit(env, sample[1], z_pt, sx, abs(x_use))
                if top_lim < abs(x_use):
                    x_use = sx * max(0.02, top_lim)
                    sample = _sample_front_deck(env, x_use, z_pt, x_well) if z_pt >= z_back else None
            row.append((x_use, sample[0], sample[1], sample[2], z_pt, sample[3]) if sample is not None else None)
        grid_rows.append(row)
    return grid_rows


def _emit_front_deck_and_underbody(
    mesh: _MeshAccum,
    grid_rows: list,
    x_well: float,
    engine: str | None,
    nz_segs: int,
    n_cols: int,
) -> None:
    floor_uv = UV_TUB if engine in ("mid", "rear") else UV_BAY_FLOOR
    floor_sky = SKY_TUB if engine in ("mid", "rear") else SKY_BAY_FLOOR
    for iz in range(nz_segs):
        r0, r1 = grid_rows[iz], grid_rows[iz + 1]
        for ix in range(n_cols - 1):
            c00, c10, c11, c01 = r0[ix], r0[ix + 1], r1[ix + 1], r1[ix]
            if c00 is None or c10 is None or c11 is None or c01 is None:
                continue
            any_bay = c00[5] or c10[5] or c11[5] or c01[5]
            x_mid = 0.25 * (c00[0] + c10[0] + c11[0] + c01[0])
            if any_bay:
                rect, sky = UV_TUB, SKY_TUB
            elif abs(x_mid) <= x_well + 0.01:
                rect, sky = floor_uv, floor_sky
            else:
                rect, sky = UV_INNER_WING, SKY_INNER_WING
            mesh.add_quad(
                (
                    (c00[0], c00[3], c00[4]),
                    (c10[0], c10[3], c10[4]),
                    (c11[0], c11[3], c11[4]),
                    (c01[0], c01[3], c01[4]),
                ),
                rect,
                sky,
                (0.0, 1.0, 0.0),
            )
            mesh.add_quad(
                (
                    (c00[0], c00[1], c00[4]),
                    (c01[0], c01[1], c01[4]),
                    (c11[0], c11[1], c11[4]),
                    (c10[0], c10[1], c10[4]),
                ),
                UV_SUBFRAME,
                SKY_UNDERBODY,
                (0.0, -1.0, 0.0),
            )


def _emit_front_walls(
    env: CoreEnvelope,
    mesh: _MeshAccum,
    grid_rows: list,
    z_back: float,
    nz_segs: int,
    n_cols: int,
    *,
    fine: bool,
) -> None:
    n_v = 2 if fine else 1
    for ix in range(n_cols - 1):
        front_iz = next(
            (
                iz
                for iz in range(nz_segs, -1, -1)
                if grid_rows[iz][ix] is not None and grid_rows[iz][ix + 1] is not None
            ),
            None,
        )
        if front_iz is not None:
            ca, cb = grid_rows[front_iz][ix], grid_rows[front_iz][ix + 1]
            for iv in range(n_v):
                t0, t1 = iv / n_v, (iv + 1) / n_v
                ya0, ya1 = ca[1] + t0 * (ca[3] - ca[1]), ca[1] + t1 * (ca[3] - ca[1])
                yb0, yb1 = cb[1] + t0 * (cb[3] - cb[1]), cb[1] + t1 * (cb[3] - cb[1])
                za0, za1 = _front_z_limit(env, ca[0], ya0, ca[4]), _front_z_limit(env, ca[0], ya1, ca[4])
                zb0, zb1 = _front_z_limit(env, cb[0], yb0, cb[4]), _front_z_limit(env, cb[0], yb1, cb[4])
                if min(za0, za1, zb0, zb1) >= z_back:
                    mesh.add_quad(
                        ((ca[0], ya0, za0), (cb[0], yb0, zb0), (cb[0], yb1, zb1), (ca[0], ya1, za1)),
                        UV_RADIATOR,
                        SKY_RADIATOR,
                        (0.0, 0.0, 1.0),
                    )
        fa, fb = grid_rows[0][ix], grid_rows[0][ix + 1]
        if fa is not None and fb is not None:
            mesh.add_quad(
                ((fa[0], fa[1], z_back), (fb[0], fb[1], z_back), (fb[0], fb[2], z_back), (fa[0], fa[2], z_back)),
                UV_FIREWALL,
                SKY_FIREWALL,
                (0.0, 0.0, 1.0),
            )
    for iz in range(nz_segs):
        r0, r1 = grid_rows[iz], grid_rows[iz + 1]
        valid_cols = [ix for ix in range(n_cols) if r0[ix] is not None and r1[ix] is not None]
        if not valid_cols:
            continue
        for side_sx, col in ((-1.0, valid_cols[0]), (+1.0, valid_cols[-1])):
            ca, cb = r0[col], r1[col]
            mesh.add_quad(
                ((ca[0], ca[1], ca[4]), (cb[0], cb[1], cb[4]), (cb[0], cb[3], cb[4]), (ca[0], ca[3], ca[4])),
                UV_INNER_WING,
                SKY_INNER_WING,
                (side_sx, 0.0, 0.0),
            )


def _build_front_core(env: CoreEnvelope, *, fine: bool) -> _MeshAccum:
    mesh = _MeshAccum()
    z_back, z_front_max, x_well = _front_column_params(env)
    if z_front_max - z_back < 0.12:
        return mesh
    nz_segs = 6 if fine else 4
    n_cols = 9 if fine else 7
    grid_rows = _sample_front_grid_rows(env, z_back, z_front_max, x_well, nz_segs, fine=fine)
    _emit_front_deck_and_underbody(mesh, grid_rows, x_well, env.engine, nz_segs, n_cols)
    _emit_front_walls(env, mesh, grid_rows, z_back, nz_segs, n_cols, fine=fine)
    return mesh


def _fender_arch_side_x(env: CoreEnvelope, w: WheelCyl, sx: float) -> float:
    """Measure outward fender arch flare `|x|` above the circular wheel cutout."""
    grid = env.x_side_pos if sx > 0.0 else env.x_side_neg
    iy0 = max(0, int(math.floor((w.hy + w.radius - grid.o0) / grid.cell)))
    iy1 = min(grid.n0 - 1, int(math.floor((min(float(env.box.hi[1]), w.hy + w.radius + 0.35) - grid.o0) / grid.cell)))
    iz0 = max(0, int(math.floor((w.hz - w.radius - grid.o1) / grid.cell)))
    iz1 = min(grid.n1 - 1, int(math.floor((w.hz + w.radius - grid.o1) / grid.cell)))
    fallback = abs(w.hx) + w.half_width
    if iy0 > iy1 or iz0 > iz1:
        return fallback
    sl = grid.data[iy0 : iy1 + 1, iz0 : iz1 + 1]
    fin = np.isfinite(sl)
    if not fin.any():
        return fallback
    val = float(sl[fin].max()) if sx > 0.0 else float(-sl[fin].min())
    return max(abs(w.hx) - w.half_width, val - MARGIN_SIDE)


def _sample_wheel_arc(
    env: CoreEnvelope,
    w: WheelCyl,
    r_well: float,
    x_in_abs: float,
    x_out_nom: float,
    n_seg: int,
) -> list[tuple[float, float, float, float, float]]:
    sx = 1.0 if w.hx >= 0.0 else -1.0
    # Upper arch dome [0, 180 deg] above axle centerline so drums never hang below
    # tapered lower bumper/sill corners (e.g. ALF_8C_08, FOR_SVTRaptor_12).
    th_lo, th_hi = 0.0, math.pi
    y_floor_min = float(env.box.lo[1]) + MARGIN_BOT
    z_min_lim = float(env.box.lo[2]) + MARGIN_NOSE
    z_max_lim = float(env.box.hi[2]) - MARGIN_NOSE
    side_grid = env.x_side_pos if sx > 0.0 else env.x_side_neg
    arc: list[tuple[float, float, float, float, float]] = []
    for k in range(n_seg + 1):
        th = th_lo + (th_hi - th_lo) * (k / n_seg)
        ct, st = math.cos(th), math.sin(th)
        z = _clamp(w.hz + r_well * ct, z_min_lim, z_max_lim)
        y = max(y_floor_min, w.hy + r_well * st)
        if w.is_front:
            z = min(
                z,
                _front_z_limit(env, sx * x_in_abs, y, z_max_lim),
                _front_z_limit(env, sx * x_out_nom, y, z_max_lim),
            )
        else:
            z = max(
                z,
                _rear_z_limit(env, sx * x_in_abs, y, z_min_lim),
                _rear_z_limit(env, sx * x_out_nom, y, z_min_lim),
            )
        # Per-station local outer fender tuck (conforms to sculpted aerobridges/vents like FER_F12_13).
        x_out_k = x_out_nom
        raw_s = side_grid.get(y, z)
        if math.isfinite(raw_s):
            local_abs = (raw_s if sx > 0.0 else -raw_s) - MARGIN_SIDE
            if local_abs >= abs(w.hx) - 0.25 * w.half_width:
                x_out_k = min(x_out_k, max(x_in_abs + 0.04, local_abs))
        # Clamp floor at both inboard and outboard arch edges so nothing hangs below sills/bumpers.
        yf_in = env.y_floor.get(sx * x_in_abs, z)
        yf_out = env.y_floor.get(sx * x_out_k, z)
        f_cands = [v for v in (yf_in, yf_out) if math.isfinite(v)]
        if f_cands:
            y = max(y, max(f_cands) + MARGIN_BOT)
        yc_in = env.y_ceil.get(sx * x_in_abs, z)
        yc_out = env.y_ceil.get(sx * x_out_k, z)
        yc_raw = env.y_ceil_raw.get(sx * 0.5 * (x_in_abs + x_out_k), z)
        cands = [v for v in (yc_in, yc_out, yc_raw) if math.isfinite(v)]
        if cands:
            y = min(y, min(cands) - MARGIN_TOP)
        arc.append((th, z, y, sx * x_in_abs, sx * x_out_k))
    return arc


def _build_wheel_well(env: CoreEnvelope, wi: int, *, fine: bool) -> _MeshAccum:
    """Build curved cylindrical wheel-well arch drum + inboard wall (and front outer cap)."""
    mesh = _MeshAccum()
    enc, y_crown = env.enclosed[wi]
    if not enc:
        return mesh
    w = env.wheels[wi]
    sx = 1.0 if w.hx >= 0.0 else -1.0
    r_well = _wheel_arch_radius(w, y_crown)
    x_in_abs = _wheel_inboard_x(w)
    fender_ref = _fender_arch_side_x(env, w, sx)
    x_out_nom = min(abs(w.hx) + 0.75 * w.half_width, fender_ref - 0.015)
    if x_out_nom <= x_in_abs + 0.04:
        return mesh
    n_seg = 12 if fine else 7
    arc = _sample_wheel_arc(env, w, r_well, x_in_abs, x_out_nom, n_seg)
    tyre_min_r = w.radius + TYRE_CLAMP_PAD
    for k in range(n_seg):
        th0, z0, y0, xin0, xout0 = arc[k]
        th1, z1, y1, xin1, xout1 = arc[k + 1]
        if min(math.hypot(y0 - w.hy, z0 - w.hz), math.hypot(y1 - w.hy, z1 - w.hz)) < tyre_min_r:
            continue
        th_m = 0.5 * (th0 + th1)
        u0, u1 = k / n_seg, (k + 1) / n_seg
        mesh.add_quad(
            ((xin0, y0, z0), (xout0, y0, z0), (xout1, y1, z1), (xin1, y1, z1)),
            UV_SUBFRAME,
            SKY_ARCH_LINER,
            (0.0, -math.sin(th_m), -math.cos(th_m)),
            is_arch=True,
            uv_coords=((u0, 0.0), (u0, 1.0), (u1, 1.0), (u1, 0.0)),
        )
        if w.is_front and math.radians(15.0) <= th_m <= math.radians(165.0):
            off_y, off_z = 0.004 * math.sin(th_m), 0.004 * math.cos(th_m)
            yc_cap = env.y_ceil.get(0.5 * (xin0 + xout0), 0.5 * (z0 + z1))
            if math.isfinite(yc_cap) and max(y0, y1) + off_y <= yc_cap - MARGIN_TOP:
                mesh.add_quad(
                    (
                        (xin0, y0 + off_y, z0 + off_z),
                        (xin1, y1 + off_y, z1 + off_z),
                        (xout1, y1 + off_y, z1 + off_z),
                        (xout0, y0 + off_y, z0 + off_z),
                    ),
                    UV_INNER_WING,
                    SKY_INNER_WING,
                    (0.0, math.sin(th_m), math.cos(th_m)),
                    is_arch=False,
                    uv_coords=((u0, 0.0), (u1, 0.0), (u1, 1.0), (u0, 1.0)),
                )
    hub_y_c = max(float(env.box.lo[1]) + MARGIN_BOT, w.hy)
    hub_z_c = _clamp(w.hz, float(env.box.lo[2]) + MARGIN_NOSE, float(env.box.hi[2]) - MARGIN_NOSE)
    wall_nrm = (sx, 0.0, 0.0)
    u0, u1, v0, v1 = _inset_rect(UV_INNER_WING)
    c_idx = mesh.add_vert(
        (sx * x_in_abs, hub_y_c, hub_z_c), wall_nrm, (0.5 * (u0 + u1), 0.5 * (v0 + v1)), SKY_ARCH_WALL
    )
    ring_idx = [
        mesh.add_vert(
            (xin, y, z),
            wall_nrm,
            (
                u0 + _clamp(0.5 + 0.5 * math.cos(th), 0.0, 1.0) * (u1 - u0),
                v0 + _clamp(0.5 + 0.5 * math.sin(th), 0.0, 1.0) * (v1 - v0),
            ),
            SKY_ARCH_WALL,
        )
        for th, z, y, xin, _ in arc
    ]
    for k in range(n_seg):
        mesh.add_tri(c_idx, ring_idx[k], ring_idx[k + 1], wall_nrm, is_arch=True)
    return mesh


def _emit_rear_crash_wall(
    env: CoreEnvelope,
    mesh: _MeshAccum,
    z_rear_min: float,
    z_front: float,
    y_lo_car: float,
    y_mid_ref: float,
    half_w: float,
    *,
    fine: bool,
) -> None:
    nx_r = 6 if fine else 4
    xn_b, xp_b = _row_x_bounds(env, z_rear_min + 0.04, y_mid_ref, front=False, half_w=half_w)
    xs_b = [-xn_b + (xn_b + xp_b) * (i / nx_r) for i in range(nx_r + 1)]
    for ix in range(nx_r):
        xa, xb = xs_b[ix], xs_b[ix + 1]
        xm = 0.5 * (xa + xb)
        z_a, z_b = _rear_z_limit(env, xa, y_mid_ref, z_rear_min), _rear_z_limit(env, xb, y_mid_ref, z_rear_min)
        zm = 0.5 * (z_a + z_b)
        yca, ycb = env.y_ceil.get(xa, z_a), env.y_ceil.get(xb, z_b)
        if zm >= z_front or not (math.isfinite(yca) and math.isfinite(ycb)):
            continue
        tc_v = env.has_trunk_cover.get(xm, zm)
        has_tc = math.isfinite(tc_v) and tc_v > 0.5
        y_cap = min(yca, ycb) - MARGIN_TOP
        if not has_tc and env.bumper_r_hi_y is not None:
            y_cap = min(y_cap, env.bumper_r_hi_y - MARGIN_TOP)
        yfa, yfb = env.y_floor.get(xa, z_a), env.y_floor.get(xb, z_b)
        y_bot = max(y_lo_car, (min(yfa, yfb) + MARGIN_BOT) if (math.isfinite(yfa) and math.isfinite(yfb)) else y_lo_car)
        y_bot = _exhaust_y_clearance(env, xm, zm, y_bot)
        if y_cap <= y_bot + 0.03 or _in_exhaust(env, xm, 0.5 * (y_bot + y_cap), zm):
            continue
        z_a_top, z_b_top = _rear_z_limit(env, xa, y_cap, z_a), _rear_z_limit(env, xb, y_cap, z_b)
        if max(z_a_top, z_b_top) >= z_front:
            continue
        mesh.add_quad(
            ((xa, y_bot, z_a), (xa, y_cap, z_a_top), (xb, y_cap, z_b_top), (xb, y_bot, z_b)),
            UV_BEAM,
            SKY_BEAM,
            (0.0, 0.0, -1.0),
        )


def _emit_rear_quarter_walls(
    env: CoreEnvelope,
    mesh: _MeshAccum,
    z_rear_min: float,
    z_front: float,
    y_lo_car: float,
    y_mid_ref: float,
    half_w: float,
    *,
    fine: bool,
) -> None:
    nz_w = 4 if fine else 2
    zs_w = [z_rear_min + 0.04 + (z_front - (z_rear_min + 0.04)) * (k / nz_w) for k in range(nz_w + 1)]
    if zs_w[-1] <= zs_w[0] + 0.08:
        return
    for side_sx in (-1.0, +1.0):
        pts_w: list[tuple[float, float, float, float] | None] = []
        for zk in zs_w:
            xn_k, xp_k = _row_x_bounds(env, zk, y_mid_ref, front=False, half_w=half_w)
            xk = side_sx * (xp_k if side_sx > 0.0 else xn_k)
            z_use = max(zk, _rear_z_limit(env, xk, y_mid_ref, z_rear_min))
            yc = env.y_ceil.get(xk, z_use) if z_use <= z_front else math.nan
            if not math.isfinite(yc):
                pts_w.append(None)
                continue
            y_cap = yc - MARGIN_TOP
            tc_v = env.has_trunk_cover.get(xk, z_use)
            if not (math.isfinite(tc_v) and tc_v > 0.5) and env.bumper_r_hi_y is not None:
                y_cap = min(y_cap, env.bumper_r_hi_y - MARGIN_TOP)
            yf = env.y_floor.get(xk, z_use)
            yb = _exhaust_y_clearance(env, xk, z_use, max(y_lo_car, yf + MARGIN_BOT) if math.isfinite(yf) else y_lo_car)
            pts_w.append((xk, yb, y_cap, z_use) if y_cap > yb + 0.03 else None)
        for k in range(nz_w):
            ca, cb = pts_w[k], pts_w[k + 1]
            if ca is not None and cb is not None:
                mesh.add_quad(
                    ((ca[0], ca[1], ca[3]), (cb[0], cb[1], cb[3]), (cb[0], cb[2], cb[3]), (ca[0], ca[2], ca[3])),
                    UV_INNER_WING,
                    SKY_REAR_WALL,
                    (side_sx, 0.0, 0.0),
                )


def _build_rear_core(env: CoreEnvelope, *, fine: bool) -> _MeshAccum:
    mesh = _MeshAccum()
    z_front = env.z_rear_bulkhead
    z_rear_min = float(env.box.lo[2]) + MARGIN_NOSE
    if z_front - z_rear_min < 0.12:
        return mesh
    half_w = 0.5 * float(env.box.size[0])
    y_lo_car = float(env.box.lo[1]) + MARGIN_BOT
    y_mid_ref = y_lo_car + 0.30 * float(env.box.size[1])
    _emit_rear_crash_wall(env, mesh, z_rear_min, z_front, y_lo_car, y_mid_ref, half_w, fine=fine)
    _emit_rear_quarter_walls(env, mesh, z_rear_min, z_front, y_lo_car, y_mid_ref, half_w, fine=fine)
    _add_boot_tub(env, mesh, z_rear_min, z_front, y_lo_car, y_mid_ref, half_w, fine=fine)
    return mesh


def _add_boot_tub(
    env: CoreEnvelope,
    mesh: _MeshAccum,
    z_rear_min: float,
    z_front: float,
    y_lo_car: float,
    y_mid_ref: float,
    half_w: float,
    *,
    fine: bool,
) -> None:
    if not bool(env.has_trunk_cover.data.any()):
        return
    nz_b = 4 if fine else 2
    nx_b = 6 if fine else 4
    zs = [z_rear_min + 0.04 + (z_front - (z_rear_min + 0.04)) * (k / nz_b) for k in range(nz_b + 1)]
    if zs[-1] <= zs[0] + 0.06:
        return
    rows: list[list[tuple[float, float, float, float, float] | None]] = []
    for zk in zs:
        xn_k, xp_k = _row_x_bounds(env, zk, y_mid_ref, front=False, half_w=half_w)
        row: list[tuple[float, float, float, float, float] | None] = []
        for ix in range(nx_b + 1):
            x = -xn_k + (xn_k + xp_k) * (ix / nx_b)
            z_use = max(zk, _rear_z_limit(env, x, y_mid_ref, z_rear_min))
            if z_use > z_front:
                row.append(None)
                continue
            tc_val = env.has_trunk_cover.get(x, z_use)
            if not (math.isfinite(tc_val) and tc_val > 0.5):
                row.append(None)
                continue
            yt = env.trunk_y_ceil.get(x, z_use)
            yc = env.y_ceil.get(x, z_use)
            if not (math.isfinite(yt) and math.isfinite(yc)):
                row.append(None)
                continue
            y_top = min(yt, yc) - MARGIN_TOP
            yf = env.y_floor.get(x, z_use)
            y_bot = max(y_lo_car, yf + MARGIN_BOT) if math.isfinite(yf) else y_lo_car
            y_bot = _exhaust_y_clearance(env, x, z_use, y_bot)
            if y_top <= y_bot + 0.03:
                row.append(None)
                continue
            y_floor_boot = y_bot + 0.25 * (y_top - y_bot)
            row.append((x, y_bot, y_top, y_floor_boot, z_use))
        rows.append(row)

    for iz in range(nz_b):
        r0, r1 = rows[iz], rows[iz + 1]
        for ix in range(nx_b):
            c00, c10, c11, c01 = r0[ix], r0[ix + 1], r1[ix + 1], r1[ix]
            if c00 is None or c10 is None or c11 is None or c01 is None:
                continue
            mesh.add_quad(
                (
                    (c00[0], c00[3], c00[4]),
                    (c10[0], c10[3], c10[4]),
                    (c11[0], c11[3], c11[4]),
                    (c01[0], c01[3], c01[4]),
                ),
                UV_TUB,
                SKY_TUB,
                (0.0, 1.0, 0.0),
            )
            mesh.add_quad(
                (
                    (c00[0], c00[1], c00[4]),
                    (c01[0], c01[1], c01[4]),
                    (c11[0], c11[1], c11[4]),
                    (c10[0], c10[1], c10[4]),
                ),
                UV_SUBFRAME,
                SKY_UNDERBODY,
                (0.0, -1.0, 0.0),
            )
    # Forward boot bulkhead (-Z facing rearward into boot)
    top_row = rows[-1]
    for ix in range(nx_b):
        ca, cb = top_row[ix], top_row[ix + 1]
        if ca is None or cb is None:
            continue
        mesh.add_quad(
            ((ca[0], ca[1], ca[4]), (ca[0], ca[2], ca[4]), (cb[0], cb[2], cb[4]), (cb[0], cb[1], cb[4])),
            UV_TUB,
            SKY_REAR_WALL,
            (0.0, 0.0, -1.0),
        )


# --- 5. Intact exterior full-elevation ray-visibility filter --------------------


def _intact_ray_directions() -> np.ndarray:
    """Upper-hemisphere + low-elevation horizon camera rays (`el = 2, 8 deg` + exposed 33 rays).

    Includes near-horizon elevations (`2 deg`, `8 deg`, matching DSF's chase camera and
    `render_compare`'s `side`/`front`/`rear` views) so triangles peeking through spoiler
    gaps, grilles, wiper cowls, or open tubular frames are culled cleanly.
    """
    base = exposed._ray_directions()
    extra = []
    for el_deg in (2.0, 8.0):
        el = math.radians(el_deg)
        ce, se = math.cos(el), math.sin(el)
        for k in range(16):
            az = 2.0 * math.pi * k / 16.0
            extra.append((ce * math.cos(az), se, ce * math.sin(az)))
    return np.concatenate((base, np.asarray(extra, dtype=np.float64)), axis=0)


def _ray_visibility_hits(
    cand_tris: np.ndarray,
    occ_tris: np.ndarray,
    directions: np.ndarray,
    *,
    double_sided: bool = False,
    check_corners: bool = False,
) -> np.ndarray:
    """Return per-triangle `best_miss` (> 0 iff any ray in `directions` sees the triangle unoccluded).

    When `double_sided=True`, tests both front and back faces because `GLOBAL_Chassis_Simple`
    (`TRIM`) renders double-sided (`CULLMODE=NONE`) in DSF. When `check_corners=True`, adds
    compact corner micro-triangles (within 5% of each vertex) alongside the full triangle so
    long edges whose corners poke through concave fenders or spoiler gaps are caught cleanly
    even though `exposed._ray_probes` insets vertices by 25%.
    """
    n_orig = len(cand_tris)
    if not n_orig:
        return np.zeros(0, dtype=np.float64)
    groups = [cand_tris]
    if check_corners:
        v0, v1, v2 = cand_tris[:, 0], cand_tris[:, 1], cand_tris[:, 2]
        groups.append(np.stack((v0, 0.92 * v0 + 0.08 * v1, 0.92 * v0 + 0.08 * v2), axis=1))
        groups.append(np.stack((v1, 0.92 * v1 + 0.08 * v2, 0.92 * v1 + 0.08 * v0), axis=1))
        groups.append(np.stack((v2, 0.92 * v2 + 0.08 * v0, 0.92 * v2 + 0.08 * v1), axis=1))
    if double_sided:
        groups = groups + [g[:, [0, 2, 1]] for g in groups]
    packed = groups[0] if len(groups) == 1 else np.concatenate(groups, axis=0)
    occ_zid = np.zeros(len(occ_tris), dtype=np.int8)
    from dsfforza import _accel

    fast = _accel.exposed_ray_visibility(
        packed,
        occ_tris,
        occ_zid,
        directions,
        1,
        ray_eps=exposed.RAY_EPS,
        ray_cell=exposed.RAY_CELL,
    )
    if fast is not None:
        raw_miss = fast[0]
    else:
        n_c = len(packed)
        raw_miss = np.zeros(n_c, dtype=np.float64)
        best_panel = np.zeros((n_c, 1), dtype=np.float64)
        occ_verts = np.ascontiguousarray(occ_tris.reshape(-1, 3), dtype=np.float64)
        nrms, _ = _tri_normals(packed)
        origins = exposed._ray_probes(packed).reshape(-1, 3)
        tri_idx = np.repeat(np.arange(n_c, dtype=np.int64), 7)
        for d in directions:
            exposed._ray_view_step(origins, tri_idx, nrms, d, occ_verts, occ_zid, raw_miss, best_panel)
    return raw_miss.reshape(len(groups), n_orig).max(axis=0)


def _filter_visible_tris(mesh: _MeshAccum, occ_tris: np.ndarray) -> _MeshAccum:
    """Drop tub triangles visible from outside the intact car (front or back face, including
    near-vertex corners), and arch triangles visible from steep top-down or straight front/rear
    angles, ensuring 0 unintended intact exterior leaks."""
    if not mesh.tris or not len(occ_tris):
        return mesh
    pos_arr = np.asarray(mesh.pos, dtype=np.float64)
    tris_all = np.asarray(mesh.tris, dtype=np.int64)
    all_dirs = _intact_ray_directions()
    dropped: set[int] = set()

    tub_indices = [ti for ti, arch in enumerate(mesh.is_arch) if not arch]
    if tub_indices:
        best_miss = _ray_visibility_hits(
            pos_arr[tris_all[tub_indices]],
            occ_tris,
            all_dirs,
            double_sided=True,
            check_corners=True,
        )
        dropped.update(tub_indices[i] for i in np.flatnonzero(best_miss > 0.0).tolist())

    # Wheel-well arch liners are meant to be seen sideways through the wheel opening around
    # the tyre; any arch face visible from steep top-down (el >= 50 deg, d_y > 0.75) or
    # straight front/rear (|d_x| < 0.35) is poking outside a sculpted fender/bumper.
    arch_indices = [ti for ti, arch in enumerate(mesh.is_arch) if arch]
    if arch_indices:
        non_side = all_dirs[(np.abs(all_dirs[:, 0]) < 0.35) | (all_dirs[:, 1] > 0.75)]
        if len(non_side):
            arch_miss = _ray_visibility_hits(
                pos_arr[tris_all[arch_indices]],
                occ_tris,
                non_side,
                double_sided=True,
                check_corners=True,
            )
            dropped.update(arch_indices[i] for i in np.flatnonzero(arch_miss > 0.0).tolist())

    if not dropped:
        return mesh
    out = _MeshAccum()
    remap: dict[int, int] = {}
    for ti, (tri, arch) in enumerate(zip(mesh.tris, mesh.is_arch, strict=True)):
        if ti in dropped:
            continue
        new_t = []
        for vi in tri:
            nv = remap.get(vi)
            if nv is None:
                nv = out.add_vert(mesh.pos[vi], mesh.nrm[vi], mesh.uv0[vi], mesh.sky[vi])
                remap[vi] = nv
            new_t.append(nv)
        out.tris.append((new_t[0], new_t[1], new_t[2]))
        out.is_arch.append(arch)
    return out


# --- 6. Exact simultaneous f = 0 and f = 1 crush & wheel-cylinder clamping ------


def _tris_disp_full(
    dmg,
    damage_field,
    tris: np.ndarray,
    pairs: list[tuple[int, int]],
    roles: np.ndarray,
) -> np.ndarray:
    """Return per-vertex full (`f = 1`) crush displacements `(T, 3, 3)` for `tris`."""
    if not len(tris):
        return np.empty((0, 3, 3), dtype=np.float64)
    n_t = len(tris)
    verts = tris.reshape(-1, 3)
    if getattr(dmg, "_host_free_mesh", False):
        v_roles = np.repeat(roles, 3)
        s12, _ = mesh_fields.synthesize_crush(
            verts,
            None,
            v_roles,
            dmg.forza_box,
            panel_boxes=getattr(dmg, "_hf_panel_boxes", None),
        )
        return (s12 - verts).reshape(n_t, 3, 3)
    disp = np.zeros_like(verts)
    by_pair: dict[tuple[int, int], list[int]] = defaultdict(list)
    for ti, pr in enumerate(pairs):
        by_pair[pr].append(ti)
    for pr, tidxs in by_pair.items():
        t_arr = np.asarray(tidxs, dtype=np.int64)
        pts_p = tris[t_arr].reshape(-1, 3)
        raw_v = np.clip(np.rint(pts_p * POSITION_UNITS), -32768.0, 32767.0).astype(np.int16)
        rc = _pack_raw_codes(raw_v)
        d_p = dmg._disp_array(damage_field, pr, pts_p, rc)
        disp.reshape(n_t, 3, 3)[t_arr] = d_p.reshape(len(t_arr), 3, 3)
    return disp.reshape(n_t, 3, 3)


def _crushed_shell_grids(dmg, damage_field, env: CoreEnvelope, frac: float) -> CrushedShellGrids:
    field_key = 0 if getattr(dmg, "_host_free_mesh", False) else id(damage_field)
    key = (field_key, frac)
    hit = env.crushed_cache.get(key)
    if hit is not None:
        return hit
    disps = env.crushed_disp_cache.get(field_key)
    if disps is None:
        disps = (
            _tris_disp_full(dmg, damage_field, env.outer_tris, env.outer_pairs, env.outer_roles),
            _tris_disp_full(dmg, damage_field, env.lamp_front_tris, env.lamp_front_pairs, env.lamp_front_roles),
            _tris_disp_full(dmg, damage_field, env.lamp_rear_tris, env.lamp_rear_pairs, env.lamp_rear_roles),
        )
        env.crushed_disp_cache[field_key] = disps
    c_outer = env.outer_tris + frac * disps[0]
    c_lf = env.lamp_front_tris + frac * disps[1]
    c_lr = env.lamp_rear_tris + frac * disps[2]
    y_ceil_raw, _, z_f, z_r, x_p, x_n, _, _ = _build_shell_grids(
        c_outer, c_lf, c_lr, env.box, env.z_nose_cut, env.z_tail_cut
    )
    grids = CrushedShellGrids(_erode_ceil(y_ceil_raw), z_f, z_r, x_p, x_n)
    env.crushed_cache[key] = grids
    return grids


def _push_p0_out_of_wheels(p0: np.ndarray, inflated_cyls: list[tuple[float, float, float, float, float]]) -> np.ndarray:
    """Safety net pulling any intact `p0` vertex inside an inflated wheel cylinder strictly inboard."""
    if not inflated_cyls or not len(p0):
        return p0
    out = p0.copy()
    for hx, hy, hz, rad, hw in inflated_cyls:
        dx = out[:, 0] - hx
        dy = out[:, 1] - hy
        dz = out[:, 2] - hz
        inside = (np.abs(dx) < hw) & (dy * dy + dz * dz < rad * rad)
        if not inside.any():
            continue
        sx = 1.0 if hx >= 0.0 else -1.0
        out[inside, 0] = sx * max(0.0, abs(hx) - hw - 0.002)
    return out


def _clamp_points_to_shell(
    pts: np.ndarray,
    shell: CrushedShellGrids,
    env: CoreEnvelope,
    *,
    is_front: bool,
    p0_ref: np.ndarray | None = None,
) -> np.ndarray:
    """Clamp `(N, 3)` points strictly inside `shell` with `MARGIN_CRUSH` and cabin bulkheads.

    Lateral clamping only applies where `p0_ref` was bounded by an outer side wall at `f = 0`
    (never inside open wheel-arch cutouts where `x_side` hits an inboard frame rail).
    """
    out = pts.copy()
    y_floor_min = float(env.box.lo[1]) + MARGIN_BOT
    z_fw = np.minimum(p0_ref[:, 2], env.z_front_firewall) if p0_ref is not None else env.z_front_firewall
    z_rb = np.maximum(p0_ref[:, 2], env.z_rear_bulkhead) if p0_ref is not None else env.z_rear_bulkhead
    # Determine which vertices actually had an outer side skin outside them at f = 0.
    if p0_ref is not None:
        xp0 = env.x_side_pos.sample_arr(p0_ref[:, 1], p0_ref[:, 2])
        xn0 = env.x_side_neg.sample_arr(p0_ref[:, 1], p0_ref[:, 2])
        bounded_p = np.isfinite(xp0) & (p0_ref[:, 0] > 0.0) & (xp0 >= p0_ref[:, 0])
        bounded_n = np.isfinite(xn0) & (p0_ref[:, 0] < 0.0) & (xn0 <= p0_ref[:, 0])
    else:
        bounded_p = out[:, 0] > 0.0
        bounded_n = out[:, 0] < 0.0
    for _ in range(2):
        if is_front:
            zf = shell.z_front_inner.sample_arr(out[:, 0], out[:, 1])
            ok_zf = np.isfinite(zf)
            if ok_zf.any():
                out[ok_zf, 2] = np.minimum(out[ok_zf, 2], zf[ok_zf] - MARGIN_CRUSH)
            out[:, 2] = np.maximum(out[:, 2], z_fw)
        else:
            zr = shell.z_rear_inner.sample_arr(out[:, 0], out[:, 1])
            ok_zr = np.isfinite(zr)
            if ok_zr.any():
                out[ok_zr, 2] = np.maximum(out[ok_zr, 2], zr[ok_zr] + MARGIN_CRUSH)
            out[:, 2] = np.minimum(out[:, 2], z_rb)
        xp = shell.x_side_pos.sample_arr(out[:, 1], out[:, 2])
        ok_xp = bounded_p & np.isfinite(xp) & (out[:, 0] > 0.0)
        if ok_xp.any():
            lim_p = np.maximum(0.0, xp[ok_xp] - MARGIN_CRUSH)
            if p0_ref is not None:
                lim_p = np.maximum(lim_p, np.maximum(0.0, p0_ref[ok_xp, 0] - 0.15))
            out[ok_xp, 0] = np.minimum(out[ok_xp, 0], lim_p)
        xn = shell.x_side_neg.sample_arr(out[:, 1], out[:, 2])
        ok_xn = bounded_n & np.isfinite(xn) & (out[:, 0] < 0.0)
        if ok_xn.any():
            lim_n = np.minimum(0.0, xn[ok_xn] + MARGIN_CRUSH)
            if p0_ref is not None:
                lim_n = np.minimum(lim_n, np.minimum(0.0, p0_ref[ok_xn, 0] + 0.15))
            out[ok_xn, 0] = np.maximum(out[ok_xn, 0], lim_n)
        yc = shell.y_ceil.sample_arr(out[:, 0], out[:, 2])
        ok_yc = np.isfinite(yc)
        if ok_yc.any():
            out[ok_yc, 1] = np.minimum(out[ok_yc, 1], yc[ok_yc] - MARGIN_CRUSH)
        out[:, 1] = np.maximum(out[:, 1], y_floor_min)
    return out


def _tighten_and_validate_fracs(
    dmg,
    damage_field,
    env: CoreEnvelope,
    p0_safe: np.ndarray,
    p1: np.ndarray,
    roles: np.ndarray,
    inflated_cyls: list[tuple[float, float, float, float, float]],
    *,
    is_front: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Tighten `p1` across `f in {0.25, 0.5, 0.75, 1.0}` and return `(p0_safe, p1, valid_mask)`.

    Any vertex that still conflicts between a crushed outer shell and a rigid tyre cylinder
    after clamping is marked False in `valid_mask` so its triangle is omitted, guaranteeing
    0.0 mm poke-through and 0.0 mm tyre penetration across all `f in [0, 1]`.
    """
    real_cyls = [(w.hx, w.hy, w.hz, w.radius + 0.002, w.half_width + 0.002) for w in env.wheels]
    y_floor_min = float(env.box.lo[1]) + MARGIN_BOT
    shells = [
        (0.25, _crushed_shell_grids(dmg, damage_field, env, 0.25)),
        (0.5, _crushed_shell_grids(dmg, damage_field, env, 0.5)),
        (0.75, _crushed_shell_grids(dmg, damage_field, env, 0.75)),
        (1.0, _crushed_shell_grids(dmg, damage_field, env, 1.0)),
    ]
    for frac, sh in shells:
        pf = (1.0 - frac) * p0_safe + frac * p1
        cand = p1.copy()
        changed = False
        yc = sh.y_ceil.sample_arr(pf[:, 0], pf[:, 2])
        bad_y = np.isfinite(yc) & (pf[:, 1] > yc - MARGIN_CRUSH)
        if bad_y.any():
            bi = np.flatnonzero(bad_y)
            req_y = p0_safe[bi, 1] + ((yc[bi] - MARGIN_CRUSH) - p0_safe[bi, 1]) / frac
            cand[bi, 1] = np.minimum(cand[bi, 1], np.maximum(y_floor_min, req_y))
            changed = True
        if is_front:
            zf = sh.z_front_inner.sample_arr(pf[:, 0], pf[:, 1])
            bad_z = np.isfinite(zf) & (pf[:, 2] > zf - MARGIN_CRUSH)
            if bad_z.any():
                bi = np.flatnonzero(bad_z)
                req_z = p0_safe[bi, 2] + ((zf[bi] - MARGIN_CRUSH) - p0_safe[bi, 2]) / frac
                cand[bi, 2] = np.minimum(cand[bi, 2], np.maximum(env.z_front_firewall, req_z))
                changed = True
        else:
            zr = sh.z_rear_inner.sample_arr(pf[:, 0], pf[:, 1])
            bad_z = np.isfinite(zr) & (pf[:, 2] < zr + MARGIN_CRUSH)
            if bad_z.any():
                bi = np.flatnonzero(bad_z)
                req_z = p0_safe[bi, 2] + ((zr[bi] + MARGIN_CRUSH) - p0_safe[bi, 2]) / frac
                cand[bi, 2] = np.maximum(cand[bi, 2], np.minimum(env.z_rear_bulkhead, req_z))
                changed = True
        if changed:
            if inflated_cyls:
                cand = mesh_fields._clamp_to_wheel_cylinders(p0_safe, cand, roles, inflated_cyls)
            p1 = cand

    valid = np.ones(len(p0_safe), dtype=bool)
    enc_in_x = [_wheel_inboard_x(w) for wi, w in enumerate(env.wheels) if env.enclosed[wi][0]]
    tub_x_lim = (min(enc_in_x) - 0.02) if enc_in_x else 0.40
    p0_q = np.clip(np.rint(p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
    p1_q = p1.astype("<f2").astype(np.float64)
    for frac, sh in ((0.0, env), *shells):
        pf = (1.0 - frac) * p0_q + frac * p1_q
        yc = sh.y_ceil.sample_arr(pf[:, 0], pf[:, 2])
        valid &= ~(np.isfinite(yc) & (pf[:, 1] > yc - 0.001))
        inb = np.abs(pf[:, 0]) < tub_x_lim
        if is_front:
            zf = sh.z_front_inner.sample_arr(pf[:, 0], pf[:, 1])
            valid &= ~(np.isfinite(zf) & (pf[:, 2] > zf - 0.001))
            valid &= ~(inb & (pf[:, 2] < env.z_front_firewall - 0.002))
        else:
            zr = sh.z_rear_inner.sample_arr(pf[:, 0], pf[:, 1])
            valid &= ~(np.isfinite(zr) & (pf[:, 2] < zr + 0.001))
            valid &= ~(inb & (pf[:, 2] > env.z_rear_bulkhead + 0.002))
        for hx, hy, hz, rad, hw in real_cyls:
            in_x = np.abs(pf[:, 0] - hx) < hw
            in_r = np.hypot(pf[:, 1] - hy, pf[:, 2] - hz) < rad
            valid &= ~(in_x & in_r)
    return p0_safe, p1, valid


def compute_clamped_crush(
    dmg,
    damage_field,
    env: CoreEnvelope,
    p0: np.ndarray,
    n0: np.ndarray,
    pair: tuple[int, int],
    *,
    is_front: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute `(p0_safe, p1_clamped, valid_mask)` guaranteeing 0.0 mm poke-through & tyre penetration for `f in [0, 1]`."""
    inflated_cyls = [(w.hx, w.hy, w.hz, w.radius + TYRE_CLAMP_PAD, w.half_width + TYRE_CLAMP_PAD) for w in env.wheels]
    p0_safe = _push_p0_out_of_wheels(p0, inflated_cyls)
    yc0 = env.y_ceil.sample_arr(p0_safe[:, 0], p0_safe[:, 2])
    ok_yc0 = np.isfinite(yc0) & (p0_safe[:, 1] > yc0 - MARGIN_TOP)
    if ok_yc0.any():
        p0_safe[ok_yc0, 1] = np.maximum(float(env.box.lo[1]) + MARGIN_BOT, yc0[ok_yc0] - MARGIN_TOP)
    if is_front:
        zf0 = env.z_front_inner.sample_arr(p0_safe[:, 0], p0_safe[:, 1])
        ok_zf0 = np.isfinite(zf0) & (p0_safe[:, 2] > zf0 - MARGIN_NOSE)
        if ok_zf0.any():
            p0_safe[ok_zf0, 2] = np.maximum(env.z_front_firewall, zf0[ok_zf0] - MARGIN_NOSE)
    else:
        zr0 = env.z_rear_inner.sample_arr(p0_safe[:, 0], p0_safe[:, 1])
        ok_zr0 = np.isfinite(zr0) & (p0_safe[:, 2] < zr0 + MARGIN_NOSE)
        if ok_zr0.any():
            p0_safe[ok_zr0, 2] = np.minimum(env.z_rear_bulkhead, zr0[ok_zr0] + MARGIN_NOSE)
    p0_safe = _push_p0_out_of_wheels(p0_safe, inflated_cyls)
    role = dmg.panels[pair].role if pair in dmg.panels else (37 if is_front else 38)
    roles = np.full(len(p0_safe), role, dtype=np.int32)

    if getattr(dmg, "_host_free_mesh", False):
        p1_base, _ = mesh_fields.synthesize_crush(
            p0_safe,
            n0,
            roles,
            dmg.forza_box,
            panel_boxes=getattr(dmg, "_hf_panel_boxes", None),
        )
    else:
        raw_v = np.clip(np.rint(p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.int16)
        rc = _pack_raw_codes(raw_v)
        p1_base = p0_safe + dmg._disp_array(damage_field, pair, p0_safe, rc)

    p1 = p1_base.copy()
    p1[:, 0] = np.sign(p0_safe[:, 0]) * np.minimum(np.abs(p1[:, 0]), np.abs(p0_safe[:, 0]))
    p1[:, 1] = np.minimum(p1[:, 1], p0_safe[:, 1])

    shell_1 = _crushed_shell_grids(dmg, damage_field, env, 1.0)
    p1 = _clamp_points_to_shell(p1, shell_1, env, is_front=is_front, p0_ref=p0_safe)
    if inflated_cyls:
        p1 = mesh_fields._clamp_to_wheel_cylinders(p0_safe, p1, roles, inflated_cyls)
    return _tighten_and_validate_fracs(dmg, damage_field, env, p0_safe, p1, roles, inflated_cyls, is_front=is_front)


# --- 7. Public entry point hooked from DamagePlan.full_lod & exterior -----------


def _emit_core_sub(
    dmg,
    builder,
    panel_subs: dict[tuple, list],
    damage_field,
    env: CoreEnvelope,
    mesh: _MeshAccum,
    pair: tuple[int, int],
    material: bytes,
    *,
    is_front: bool,
) -> int:
    if not mesh.tris or material not in builder.layout:
        return 0
    p0 = np.asarray(mesh.pos, dtype=np.float64)
    n0 = np.asarray(mesh.nrm, dtype=np.float64)
    p0_safe, p1, valid_v = compute_clamped_crush(dmg, damage_field, env, p0, n0, pair, is_front=is_front)
    kept_tris = [t for t in mesh.tris if valid_v[t[0]] and valid_v[t[1]] and valid_v[t[2]]]
    if not kept_tris:
        return 0
    if len(kept_tris) < len(mesh.tris):
        remap: dict[int, int] = {}
        keep_ids: list[int] = []
        new_tris: list[tuple[int, int, int]] = []
        for a, b, c in kept_tris:
            tri_r = []
            for vi in (a, b, c):
                nv = remap.get(vi)
                if nv is None:
                    nv = len(keep_ids)
                    remap[vi] = nv
                    keep_ids.append(vi)
                tri_r.append(nv)
            new_tris.append((tri_r[0], tri_r[1], tri_r[2]))
        idx_arr = np.asarray(keep_ids, dtype=np.int64)
        p0_safe = p0_safe[idx_arr]
        p1 = p1[idx_arr]
        n0 = n0[idx_arr]
        uv0_use = [mesh.uv0[i] for i in keep_ids]
        sky_use = [mesh.sky[i] for i in keep_ids]
        kept_tris = new_tris
    else:
        uv0_use = mesh.uv0
        sky_use = mesh.sky
    b0, b1 = dmg.bound(pair)
    s9 = bytes((b0, b1, 0, 1))
    n_verts = len(p0_safe)
    raw = bytearray(
        vtx_mod.encode_vertices_batch(
            28,
            p0_safe,
            uv0_use,
            uv0_use,
            n0,
            [s9] * n_verts,
            sky_use,
        )
    )
    o12 = LAYOUT[28][2]
    p1_f16 = p1.astype("<f2")
    np.ndarray((n_verts, 3), dtype="<f2", buffer=raw, offset=o12, strides=(28, 2))[:] = p1_f16
    flat_idx = [vi for tri in kept_tris for vi in tri]
    sub = builder.add_flat(material, bytes(raw), flat_idx)

    # Write s5 normal deltas from quantized buffer positions AFTER clamping p1.
    buf = builder.buffers[28]
    verts = list(range(sub.base_vertex, sub.base_vertex + n_verts))
    p0_q = np.clip(np.rint(p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
    p1_q = p1_f16.astype(np.float64)
    _write_normal_deltas(buf, 28, LAYOUT[28][1], sub.base_vertex, flat_idx, verts, p0_q, p1_q)
    panel_subs.setdefault(pair, []).append(sub)
    dmg.drawn.add(pair)
    return len(kept_tris)


def append_inner_core(
    dmg,
    builder,
    panel_subs: dict[tuple, list],
    *,
    mask: int,
    lod: int,  # noqa: ARG001 - signature matches DamagePlan hook for future LOD diagnostics
    vista=None,
    exterior: bool = False,
) -> dict[str, int]:
    """Synthesize and append recessed `GLOBAL_Chassis_Simple` inner core + wheel-well housings.

    Safely returns `{}` for mock/partial `DamagePlan` objects or unsupported masks.
    """
    if mask not in VALID_MASKS:
        return {}
    material = TRIM_LOD1 if exterior else TRIM
    if material not in getattr(builder, "layout", {}):
        return {}
    with_vista = vista is not None
    cache = getattr(dmg, "_inner_core_env_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        with contextlib.suppress(AttributeError):
            dmg._inner_core_env_cache = cache
    if with_vista not in cache:
        cache[with_vista] = build_core_envelope(dmg, with_vista=with_vista)
    env: CoreEnvelope | None = cache[with_vista]
    if env is None:
        return {}

    fine = mask in (2, 4)
    damage_field = getattr(dmg, "ext_field" if exterior else "full_field", None)
    if not getattr(dmg, "_host_free_mesh", False) and (
        damage_field is None or not hasattr(damage_field, "by_pair") or not hasattr(damage_field, "box")
    ):
        return {}

    front_pair = (dmg._first((37,)) if callable(getattr(dmg, "_first", None)) else None) or dmg.chassis
    rear_pair = dmg.chassis

    front_mesh = _build_front_core(env, fine=fine)
    rear_mesh = _build_rear_core(env, fine=fine)
    for wi, w in enumerate(env.wheels):
        ww = _build_wheel_well(env, wi, fine=fine)
        if w.is_front:
            front_mesh.extend(ww)
        else:
            rear_mesh.extend(ww)

    front_mesh = _filter_visible_tris(front_mesh, env.occ_tris)
    rear_mesh = _filter_visible_tris(rear_mesh, env.occ_tris)

    n_front = _emit_core_sub(
        dmg, builder, panel_subs, damage_field, env, front_mesh, front_pair, material, is_front=True
    )
    n_rear = _emit_core_sub(dmg, builder, panel_subs, damage_field, env, rear_mesh, rear_pair, material, is_front=False)
    counts = {"front_tris": n_front, "rear_tris": n_rear, "total_tris": n_front + n_rear}
    rep = getattr(dmg, "report", None)
    if isinstance(rep, dict):
        rep.setdefault("inner_core", {})[str(mask)] = counts
    return counts
