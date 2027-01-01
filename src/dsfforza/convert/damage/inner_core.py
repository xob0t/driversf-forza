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
import os
import struct
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from dsfforza import REPO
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
class _DenseCrushedGrids:
    """Stacked `(101, n0, n1)` crushed outer-shell grids across `f = 0.00, 0.01, ..., 1.00`.

    Every cell bounded at `f = 0` stays bounded across `f in [0, 1]` (vacated cells carry
    `f = 0` forward), and each intermediate fraction is conservatively intersected between the
    actual `f`-crushed outer shell and linear interpolation between `f = 0` and `f = 1`.
    """

    ox: float
    nx: int
    oy: float
    ny: int
    oz: float
    nz: int
    y_ceil: np.ndarray
    z_front_inner: np.ndarray
    z_rear_inner: np.ndarray
    x_side_pos: np.ndarray
    x_side_neg: np.ndarray


@dataclass
class CoreBaseEnvelope:
    """Vista-independent conformal outer-shell, wheel-enclosure, and cabin bulkhead data.

    Built once per car and shared across `with_vista=True` (`mask in {2, 4}`) and
    `with_vista=False` (`mask in {8, 16}`), along with the crushed shell caches.
    """

    box: Box
    mid_z: float
    min_outer_y: float
    engine: str | None
    wheels: tuple[WheelCyl, ...]
    enclosed: dict[int, tuple[bool, float]]
    ox: float
    nx: int
    oz: float
    nz: int
    finest_lod: int
    y_ceil: Grid2D
    y_ceil_raw: Grid2D
    y_floor: Grid2D
    y_canopy: Grid2D
    z_front_inner: Grid2D
    z_rear_inner: Grid2D
    x_side_pos: Grid2D
    x_side_neg: Grid2D
    interior_front_z: float
    z_front_firewall: float
    z_front_firewall_cowl: float
    ws_lo_y: float | None
    seat_rear_z: float
    z_rear_bulkhead: float
    bumper_r_hi_y: float | None
    exhaust_boxes: tuple[Box, ...]
    occ_tris: np.ndarray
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
    base_bay_tris: np.ndarray
    trunk_opaque_tris: np.ndarray
    glass_pts: np.ndarray
    lod_occ_tris: dict[int, np.ndarray] = field(default_factory=dict)
    lod_y_ceil: dict[int, Grid2D] = field(default_factory=dict)
    crushed_cache: dict[tuple[int, float], CrushedShellGrids] = field(default_factory=dict)
    crushed_disp_cache: dict[int, tuple] = field(default_factory=dict)
    dense_crushed_cache: dict[int, _DenseCrushedGrids] = field(default_factory=dict)
    crush_ez_samples: tuple[np.ndarray, np.ndarray, np.ndarray, list[tuple[int, int]]] | None = None


@dataclass
class CoreEnvelope:
    """Conformal outer-shell, exclusion, wheel-enclosure, and cabin bulkhead envelope."""

    with_vista: bool
    box: Box
    mid_z: float
    min_outer_y: float
    engine: str | None
    wheels: tuple[WheelCyl, ...]
    enclosed: dict[int, tuple[bool, float]]  # wheel index -> (is_enclosed, y_crown)
    finest_lod: int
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
    z_front_firewall_cowl: float
    ws_lo_y: float | None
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
    lod_occ_tris: dict[int, np.ndarray] = field(default_factory=dict)
    lod_y_ceil: dict[int, Grid2D] = field(default_factory=dict)
    crushed_cache: dict[tuple[int, float], CrushedShellGrids] = field(default_factory=dict)
    crushed_disp_cache: dict[int, tuple] = field(default_factory=dict)
    dense_crushed_cache: dict[int, _DenseCrushedGrids] = field(default_factory=dict)
    crush_ez_samples: tuple[np.ndarray, np.ndarray, np.ndarray, list[tuple[int, int]]] | None = None


class _MeshAccum:
    """Flat-attribute mesh accumulator enforcing exact right-hand outward winding."""

    def __init__(self) -> None:
        self.pos: list[tuple[float, float, float]] = []
        self.nrm: list[tuple[float, float, float]] = []
        self.uv0: list[tuple[float, float]] = []
        self.sky: list[float] = []
        self.tris: list[tuple[int, int, int]] = []
        self.is_arch: list[bool] = []
        self.is_outward_wall: list[bool] = []
        self.fallback_of: dict[int, tuple[int, ...]] = {}
        self.underbody_of: dict[int, tuple[int, ...]] = {}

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
        is_outward_wall: bool = False,
    ) -> int | None:
        p0, p1, p2 = self.pos[i0], self.pos[i1], self.pos[i2]
        e1x, e1y, e1z = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        e2x, e2y, e2z = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        cx = e1y * e2z - e1z * e2y
        cy = e1z * e2x - e1x * e2z
        cz = e1x * e2y - e1y * e2x
        area2 = cx * cx + cy * cy + cz * cz
        if area2 <= 1e-12:
            return None
        if cx * target_nrm[0] + cy * target_nrm[1] + cz * target_nrm[2] < 0.0:
            i1, i2 = i2, i1
        ti = len(self.tris)
        self.tris.append((i0, i1, i2))
        self.is_arch.append(is_arch)
        self.is_outward_wall.append(is_outward_wall)
        return ti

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
        is_outward_wall: bool = False,
        uv_coords: tuple[tuple[float, float], ...] | None = None,
    ) -> tuple[int, ...]:
        """Append a quad (p00, p10, p11, p01) with explicit verified UV0 rect & outward winding."""
        p00, p10, p11, p01 = pts
        e1x, e1y, e1z = p11[0] - p00[0], p11[1] - p00[1], p11[2] - p00[2]
        e2x, e2y, e2z = p01[0] - p10[0], p01[1] - p10[1], p01[2] - p10[2]
        nx = e1y * e2z - e1z * e2y
        ny = e1z * e2x - e1x * e2z
        nz = e1x * e2y - e1y * e2x
        nl = math.sqrt(nx * nx + ny * ny + nz * nz)
        if nl <= 1e-9:
            return ()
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
        t0 = self.add_tri(v00, v10, v11, unit_n, is_arch=is_arch, is_outward_wall=is_outward_wall)
        t1 = self.add_tri(v00, v11, v01, unit_n, is_arch=is_arch, is_outward_wall=is_outward_wall)
        return tuple(t for t in (t0, t1) if t is not None)

    def extend(self, other: _MeshAccum) -> None:
        if not other.tris:
            return
        off = len(self.pos)
        tri_off = len(self.tris)
        self.pos.extend(other.pos)
        self.nrm.extend(other.nrm)
        self.uv0.extend(other.uv0)
        self.sky.extend(other.sky)
        self.tris.extend((a + off, b + off, c + off) for a, b, c in other.tris)
        self.is_arch.extend(other.is_arch)
        self.is_outward_wall.extend(other.is_outward_wall)
        for fi, pi in other.fallback_of.items():
            self.fallback_of[fi + tri_off] = pi + tri_off
        for ui, parents in other.underbody_of.items():
            self.underbody_of[ui + tri_off] = tuple(p + tri_off for p in parents)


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


_FH4_DB_CACHE: dict[tuple[str, str], tuple | None] = {}


def _fh4_host_hub_y(dmg) -> float | None:
    """Read only the donor host's scalar reference `hub_y` used by `conversion.py` for `place.dy`."""
    raw = getattr(dmg, "upvh", None)
    if not isinstance(raw, (bytes, bytearray, memoryview)) or len(raw) < upvh_mod.HEADER_SIZE:
        return None
    try:
        h = upvh_mod.parse(bytes(raw))
    except ValueError:
        return None
    hubs = h.vec4s("wheels")
    if not hubs:
        return None
    return float(sum(w[1] for w in hubs) / len(hubs))


def _fh4_axle_tyres(car) -> tuple[float, float, float, float]:
    """Return `(f_rad, f_wid, r_rad, r_wid)` in metres for an FH4 `ForzaCar`."""
    scene = getattr(car, "scene", None)
    scene_tyres = getattr(scene, "tyres", None)
    f_rad, f_wid = 0.34, 0.24
    if getattr(car, "wheel", None):
        with contextlib.suppress(ValueError, IndexError, TypeError, AttributeError):
            from dsfforza.convert.forza2dsf.car import tyre_size

            f_rad, f_wid = tyre_size(car.wheel)
    r_rad, r_wid = f_rad, f_wid
    rear_wheel = getattr(scene, "rear_wheel", None)
    if rear_wheel:
        with contextlib.suppress(ValueError, IndexError, TypeError, AttributeError):
            from dsfforza.convert.forza2dsf.car import tyre_size

            r_rad, r_wid = tyre_size(rear_wheel)
    if isinstance(scene_tyres, dict):
        ft = scene_tyres.get("front")
        if isinstance(ft, (tuple, list)) and len(ft) == 2 and _is_finite_num(ft[0]) and _is_finite_num(ft[1]):
            f_rad, f_wid = float(ft[0]) * 0.5, float(ft[1])
        rt = scene_tyres.get("rear")
        if isinstance(rt, (tuple, list)) and len(rt) == 2 and _is_finite_num(rt[0]) and _is_finite_num(rt[1]):
            r_rad, r_wid = float(rt[0]) * 0.5, float(rt[1])
    return float(f_rad), float(f_wid), float(r_rad), float(r_wid)


def _wheels_from_dims(
    dims,
    place,
    f_rad: float,
    f_wid: float,
    r_rad: float,
    r_wid: float,
    *,
    hub_y_override: float | None = None,
) -> list[WheelCyl]:
    """Build 4-wheel or 6-wheel (`middle_axle`) `WheelCyl`s from `CarDims` + `Placement`."""
    p_dz = getattr(place, "dz", None)
    p_dy = getattr(place, "dy", None)
    d_mid_z = getattr(dims, "mid_z", None)
    d_wb = getattr(dims, "wheelbase", None)
    d_to = getattr(dims, "track_outer", None)
    d_rh = getattr(dims, "ride_height", None)
    if not all(_is_finite_num(v) for v in (p_dz, d_mid_z, d_wb, d_to)):
        return []
    if hub_y_override is None and not (_is_finite_num(p_dy) and _is_finite_num(d_rh)):
        return []
    axle_mid = float(p_dz) - float(d_mid_z)
    fz = axle_mid + float(d_wb) * 0.5
    rz = axle_mid - float(d_wb) * 0.5
    fy = float(hub_y_override) if hub_y_override is not None else (float(p_dy) - float(d_rh) + f_rad)
    ry = fy + r_rad - f_rad
    f_anc_raw = getattr(dims, "anchor_front_width", None)
    r_anc_raw = getattr(dims, "anchor_rear_width", None)
    f_anchor = float(f_anc_raw) if _is_finite_num(f_anc_raw) and float(f_anc_raw) > 0.0 else f_wid
    r_anchor = float(r_anc_raw) if _is_finite_num(r_anc_raw) and float(r_anc_raw) > 0.0 else r_wid
    f_ht = max(0.0, (float(d_to) - f_anchor) * 0.5)
    r_outer_raw = getattr(dims, "rear_track_outer", None)
    r_outer = float(r_outer_raw) if _is_finite_num(r_outer_raw) and float(r_outer_raw) > 0.0 else float(d_to)
    r_ht = max(0.0, (r_outer - r_anchor) * 0.5)
    out: list[WheelCyl] = []
    if f_ht > 1e-4:
        out.append(WheelCyl(27, +f_ht, fy, fz, f_rad, f_wid * 0.5, True))
        out.append(WheelCyl(28, -f_ht, fy, fz, f_rad, f_wid * 0.5, True))
    else:
        out.append(WheelCyl(27, 0.0, fy, fz, f_rad, f_wid * 0.5, True))
    if r_ht > 1e-4:
        out.append(WheelCyl(29, +r_ht, ry, rz, r_rad, r_wid * 0.5, False))
        out.append(WheelCyl(30, -r_ht, ry, rz, r_rad, r_wid * 0.5, False))
    else:
        out.append(WheelCyl(29, 0.0, ry, rz, r_rad, r_wid * 0.5, False))
    middle = getattr(dims, "middle_axle", None)
    if (
        isinstance(middle, (tuple, list))
        and len(middle) == 2
        and _is_finite_num(middle[0])
        and _is_finite_num(middle[1])
    ):
        m_outer, m_model_z = float(middle[0]), float(middle[1])
        m_ht = max(0.0, (m_outer - r_anchor) * 0.5)
        mz = float(p_dz) - m_model_z
        if m_ht > 1e-4:
            out.append(WheelCyl(29, +m_ht, ry, mz, r_rad, r_wid * 0.5, False))
            out.append(WheelCyl(30, -m_ht, ry, mz, r_rad, r_wid * 0.5, False))
        else:
            out.append(WheelCyl(29, 0.0, ry, mz, r_rad, r_wid * 0.5, False))
    return out


def _fh4_db_candidates(dmg, car) -> list[Path]:
    cands: list[Path] = []
    raw_dbs = getattr(getattr(dmg, "opts", None), "gamedbs", ())
    if isinstance(raw_dbs, (list, tuple)):
        for g in raw_dbs:
            if isinstance(g, (str, os.PathLike)) and str(g):
                cands.append(Path(g))
    env_db = os.environ.get("DSFF_FH4_DB")
    if env_db:
        cands.append(Path(env_db))
    folder = getattr(car, "folder", None)
    if isinstance(folder, (str, os.PathLike)):
        cands.append(Path(folder).parent / "fh4_gamedb.slt")
    cands.append(REPO / "out" / "db" / "fh4_gamedb.slt")
    seen: set[str] = set()
    out: list[Path] = []
    for p in cands:
        key = str(p)
        if key not in seen and p.is_file():
            seen.add(key)
            out.append(p)
    return out


def _fh4_db_layout(dmg, car):
    """Query cached FH4 stock `AxleLayout` + `(front_tyre, rear_tyre)` by `car.name`, or None."""
    media = getattr(car, "name", None)
    if not isinstance(media, str) or not media:
        return None
    from dsfforza.formats import fh4_db

    for path in _fh4_db_candidates(dmg, car):
        key = (str(path.resolve()), media.lower())
        if key in _FH4_DB_CACHE:
            hit = _FH4_DB_CACHE[key]
            if hit is not None:
                return hit
            continue
        try:
            with fh4_db.connect(path) as con:
                row = con.execute("SELECT * FROM Data_Car WHERE MediaName=? COLLATE NOCASE", (media,)).fetchone()
                if row is None:
                    _FH4_DB_CACHE[key] = None
                    continue
                _, front_t, rear_t, _ = fh4_db.dimensions(con, row)
                layout = fh4_db.axle_layout(con, int(row["Id"]))
                hit = (layout, front_t, rear_t)
                _FH4_DB_CACHE[key] = hit
                return hit
        except (ValueError, OSError, KeyError, TypeError):
            _FH4_DB_CACHE[key] = None
    return None


def _extract_wheels_fh4_scene(dmg) -> list[WheelCyl]:
    """Derive exact 4-wheel or 6-wheel cylinders for FH4 `--legacy-host` without donor UPVH hubs."""
    car = getattr(dmg, "car", None)
    place = getattr(dmg, "place", None)
    scene = getattr(car, "scene", None) if car is not None else None
    if car is None or place is None or scene is None:
        return []
    if not (_is_finite_num(getattr(place, "dy", None)) and _is_finite_num(getattr(place, "dz", None))):
        return []
    f_rad, f_wid, r_rad, r_wid = _fh4_axle_tyres(car)
    dims = getattr(scene, "dims", None) or getattr(dmg, "dims", None)
    if dims is not None:
        built = _wheels_from_dims(dims, place, f_rad, f_wid, r_rad, r_wid)
        if built:
            return built

    spindles = getattr(scene, "spindles", None)
    if isinstance(spindles, dict) and spindles:
        role_map = {
            "spindleLF": (27, True),
            "spindleRF": (28, True),
            "spindleLR": (29, False),
            "spindleRR": (30, False),
            "spindleLM": (29, False),
            "spindleRM": (30, False),
        }
        out: list[WheelCyl] = []
        dy, dz = float(place.dy), float(place.dz)
        for name, (role, is_front) in role_map.items():
            pt = spindles.get(name)
            if not (isinstance(pt, (tuple, list)) and len(pt) >= 3 and all(_is_finite_num(v) for v in pt[:3])):
                continue
            rad, wid = (f_rad, f_wid) if is_front else (r_rad, r_wid)
            out.append(WheelCyl(role, -float(pt[0]), float(pt[1]) + dy, -float(pt[2]) + dz, rad, wid * 0.5, is_front))
        if out:
            return out

    db_hit = _fh4_db_layout(dmg, car)
    if db_hit is None:
        return []
    layout, front_t, rear_t = db_hit
    if layout is None:
        return []
    from dsfforza.convert.fh4.wheels import _nominal_tyre, _pitch_point, _rake_pose

    w_f, r_f = _nominal_tyre(front_t)
    w_r, r_r = _nominal_tyre(rear_t)
    wheelbase = float(layout.wheelbase)
    middle_z = layout.middle_z
    rake = _rake_pose(layout, r_f, r_r)
    ride_height = None
    if rake is not None:
        y_pivot, _, theta, wheelbase = rake
        y_hub_f = y_pivot + 0.5 * (r_f - r_r)
        ride_height = f_rad - y_hub_f
        if middle_z is not None and abs(theta) > 1e-6:
            y_m = layout.mid_y + r_r - layout.rear_ride_height
            _, _, middle_z = _pitch_point((0.0, y_m, middle_z), y_pivot, layout.mid_z, math.cos(theta), math.sin(theta))
    hub_y_override = None if ride_height is not None else _fh4_host_hub_y(dmg)
    middle = (float(layout.rear_outer), float(middle_z)) if middle_z is not None else None
    synth_dims = type(
        "_FH4Dims",
        (),
        {
            "wheelbase": wheelbase,
            "mid_z": float(layout.mid_z),
            "track_outer": float(layout.front_outer),
            "rear_track_outer": float(layout.rear_outer),
            "ride_height": float(ride_height) if ride_height is not None else 0.0,
            "middle_axle": middle,
            "anchor_front_width": w_f,
            "anchor_rear_width": w_r,
        },
    )()
    return _wheels_from_dims(synth_dims, place, f_rad, f_wid, r_rad, r_wid, hub_y_override=hub_y_override)


def extract_wheels(dmg) -> tuple[WheelCyl, ...]:
    """Extract wheel cylinders in DSF space for both `--host-free` and `--legacy-host`."""
    wheels = _extract_wheels_host_free(dmg)
    if not wheels:
        if getattr(getattr(dmg, "car", None), "scene", None) is not None:
            wheels = _extract_wheels_fh4_scene(dmg)
        else:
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
    grid = np.full(n0 * n1, -np.inf, dtype=np.float64)
    if len(pts):
        i0 = np.floor((pts[:, a0] - o0) / GRID_CELL).astype(np.int64)
        i1 = np.floor((pts[:, a1] - o1) / GRID_CELL).astype(np.int64)
        ok = (i0 >= 0) & (i0 < n0) & (i1 >= 0) & (i1 < n1)
        if ok.any():
            np.maximum.at(grid, i0[ok] * n1 + i1[ok], pts[ok, val_ax])
    return Grid2D(o0, o1, GRID_CELL, n0, n1, grid.reshape(n0, n1))


def _rasterize_min(pts: np.ndarray, a0: int, a1: int, val_ax: int, o0: float, n0: int, o1: float, n1: int) -> Grid2D:
    grid = np.full(n0 * n1, np.inf, dtype=np.float64)
    if len(pts):
        i0 = np.floor((pts[:, a0] - o0) / GRID_CELL).astype(np.int64)
        i1 = np.floor((pts[:, a1] - o1) / GRID_CELL).astype(np.int64)
        ok = (i0 >= 0) & (i0 < n0) & (i1 >= 0) & (i1 < n1)
        if ok.any():
            np.minimum.at(grid, i0[ok] * n1 + i1[ok], pts[ok, val_ax])
    return Grid2D(o0, o1, GRID_CELL, n0, n1, grid.reshape(n0, n1))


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


def _sample_tri_tier(tris: np.ndarray, tier: int, step: float) -> tuple[np.ndarray, int | np.ndarray]:
    """Return `(pts, count_per_tri)` for one size tier of `_fast_sample_tris`."""
    if tier == 1:
        return tris.mean(axis=1), 1
    if tier == 4:
        cent = tris.mean(axis=1, keepdims=True)
        return np.concatenate((tris, cent), axis=1).reshape(-1, 3), 4
    if tier == 7:
        m01 = 0.5 * (tris[:, 0:1] + tris[:, 1:2])
        m12 = 0.5 * (tris[:, 1:2] + tris[:, 2:3])
        m20 = 0.5 * (tris[:, 2:3] + tris[:, 0:1])
        cent = tris.mean(axis=1, keepdims=True)
        return np.concatenate((tris, m01, m12, m20, cent), axis=1).reshape(-1, 3), 7
    return exposed._samples_of(tris, step)


def _fast_sample_tris(
    tris: np.ndarray,
    step: float,
    nrms: np.ndarray | None = None,
    *,
    return_tidx: bool = False,
):
    """Fast vectorized 4-tier triangle point sampling for 0.05 m grid rasterization.

    For dense meshes (`>= 4,000` tris):
    - `longest <= step`: 1 centroid
    - `step < longest <= 2*step`: 3 corners + centroid (4 pts)
    - `2*step < longest <= 3*step`: 3 corners + 3 edge midpoints + centroid (7 pts)
    - `longest > 3*step`: exact `exposed._samples_of`
    Sparse meshes always emit corners + centroid for small tris.
    """
    if not len(tris):
        empty = np.empty((0, 3), dtype=np.float64)
        e_idx = np.empty(0, dtype=np.int64)
        if return_tidx:
            return (empty, empty, e_idx) if nrms is not None else (empty, e_idx)
        return (empty, empty) if nrms is not None else empty
    e01 = tris[:, 1] - tris[:, 0]
    e12 = tris[:, 2] - tris[:, 1]
    e20 = tris[:, 0] - tris[:, 2]
    longest2 = np.maximum(
        np.maximum((e01 * e01).sum(axis=1), (e12 * e12).sum(axis=1)),
        (e20 * e20).sum(axis=1),
    )
    huge_m = longest2 > (step * 3.0) ** 2
    large_m = (~huge_m) & (longest2 > (step * 2.0) ** 2)
    tiny_m = (longest2 <= step * step) if len(tris) >= 4000 else np.zeros(len(tris), dtype=bool)
    med_m = (~huge_m) & (~large_m) & (~tiny_m)
    pts_parts: list[np.ndarray] = []
    nrm_parts: list[np.ndarray] = []
    idx_parts: list[np.ndarray] = []
    for mask, tier in ((tiny_m, 1), (med_m, 4), (large_m, 7), (huge_m, 0)):
        if not mask.any():
            continue
        ti = np.flatnonzero(mask)
        b_pts, b_cnt = _sample_tri_tier(tris[ti], tier, step)
        if not len(b_pts):
            continue
        pts_parts.append(b_pts)
        if nrms is not None:
            nrm_parts.append(nrms[ti] if tier == 1 else np.repeat(nrms[ti], b_cnt, axis=0))
        if return_tidx:
            idx_parts.append(ti if tier == 1 else np.repeat(ti, b_cnt))
    pts = pts_parts[0] if len(pts_parts) == 1 else np.concatenate(pts_parts, axis=0)
    tidx = (idx_parts[0] if len(idx_parts) == 1 else np.concatenate(idx_parts, axis=0)) if return_tidx else None
    if nrms is None:
        return (pts, tidx) if return_tidx else pts
    pnrm = nrm_parts[0] if len(nrm_parts) == 1 else np.concatenate(nrm_parts, axis=0)
    return (pts, pnrm, tidx) if return_tidx else (pts, pnrm)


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
    # Translucent lamp lenses/covers (`detail_glass_*`, `lights_gls_*`) classify as
    # `(TEXTURED, LIGHTS)` rather than `GLASS`, but render see-through in DSF and Forza.
    if low.startswith(("detail_glass", "lights_gls")) or src.startswith(("detail_glass", "lights_gls")):
        return False
    return "black_glass" not in low


def _sub_roles_and_pairs(
    assign,
    sid: int,
    n_t: int,
    default_pair: tuple[int, int],
    role_of: dict[tuple[int, int], int],
    *,
    need_pairs: bool,
) -> tuple[np.ndarray, list[tuple[int, int]]]:
    if isinstance(assign, _AssignMap):
        ks_map = assign.sub_pairs_ks(sid, n_t)
        if len(ks_map) == 1:
            only_pair, only_ks = next(iter(ks_map.items()))
            if len(only_ks) == n_t:
                roles = np.full(n_t, role_of.get(only_pair, 38), dtype=np.int32)
                return roles, ([only_pair] * n_t if need_pairs else [])
        roles = np.full(n_t, role_of.get(default_pair, 38), dtype=np.int32)
        pairs = [default_pair] * n_t if need_pairs else []
        for pr, ks in ks_map.items():
            roles[ks] = role_of.get(pr, 38)
            if need_pairs:
                for k in ks.tolist():
                    pairs[k] = pr
        return roles, pairs
    pairs_all = [assign.get((sid, k), default_pair) for k in range(n_t)]
    roles = np.fromiter((role_of.get(pr, 38) for pr in pairs_all), dtype=np.int32, count=n_t)
    return roles, (pairs_all if need_pairs else [])


@dataclass
class _PartitionedBody:
    outer_tris: list[np.ndarray] = field(default_factory=list)
    outer_pairs: list[tuple[int, int]] = field(default_factory=list)
    outer_roles: list[np.ndarray] = field(default_factory=list)
    front_struct_tris: list[np.ndarray] = field(default_factory=list)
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


def _collect_forzavista_bay_tris(dmg, dy: float, dz: float) -> list[np.ndarray]:
    scene = getattr(dmg.car, "scene", None)
    items = getattr(scene, "forzavista", None) if scene is not None else None
    if not items:
        return []
    out: list[np.ndarray] = []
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
        out.append(dsf[idx_arr])
    return out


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
        if pairs:
            parts.lamp_front_pairs.extend(pairs)
        parts.lamp_front_roles.append(roles)
        return True
    if sname.startswith("taillight") or gname.startswith(("glassltl", "glassrtl")):
        parts.lamp_rear_tris.append(tris)
        if pairs:
            parts.lamp_rear_pairs.extend(pairs)
        parts.lamp_rear_roles.append(roles)
        return True
    m_lf = (roles == 50) | (roles == 51)
    if m_lf.any():
        lf_i = np.flatnonzero(m_lf)
        parts.lamp_front_tris.append(tris[lf_i])
        if pairs:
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
    if sname == "front_struct_fh4":
        # Flat FH4 underbody trays / stationary arch tubs contribute to y_floor,
        # never to has_bay (3D engine / Forzavista bay carving).
        parts.front_struct_tris.append(tris)
        return True
    if sname.startswith("engine"):
        parts.bay_tris.append(tris)
        return True
    return sname.startswith("mirror") or bool(((roles == 40) | (roles == 41)).all())


def _skip_occ_section(sname: str) -> bool:
    return sname == "steering_wheel" or sname.startswith(("mirror", "exhaust"))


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
    if not _skip_occ_section(sname) and not gname.startswith(("glass", "window")) and _is_occluder_mat(material):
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
        if pairs:
            parts.outer_pairs.extend(pairs)
        parts.outer_roles.append(roles)
    else:
        oi = np.flatnonzero(m_outer)
        parts.outer_tris.append(tris[oi])
        if pairs:
            parts.outer_pairs.extend(pairs[i] for i in oi.tolist())
        parts.outer_roles.append(roles[oi])
    m_trunk = roles == 5
    if m_trunk.any():
        parts.trunk_opaque_tris.append(tris[m_trunk])
    m_br = roles == 36
    if m_br.any():
        parts.bumper_r_pts.append(tris[m_br].reshape(-1, 3))


def _placed_pool(sec, sub, dy: float, dz: float, pool_cache: dict[int, np.ndarray]) -> np.ndarray:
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
    return placed


def _collect_occ_tris_for_lod(dmg, lod: int) -> np.ndarray:
    """Collect placed DSF opaque non-glass occluder triangles at exact body `lod`."""
    car = getattr(dmg, "car", None)
    body = getattr(car, "body", None)
    place = getattr(dmg, "place", None)
    if not isinstance(body, (list, tuple)) or place is None:
        return np.empty((0, 3, 3), dtype=np.float64)
    dy, dz = float(place.dy), float(place.dz)
    pool_cache: dict[int, np.ndarray] = {}
    chunks: list[np.ndarray] = []
    for sec in body:
        sname = sec.name.lower()
        if _skip_occ_section(sname):
            continue
        gname = fm.glass_name(sec.name)
        if gname.startswith(("glass", "window")):
            continue
        for sub in sec.subsections:
            if sub.lod != lod or not _is_occluder_mat(sub.material):
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            tris = _placed_pool(sec, sub, dy, dz, pool_cache)[t_arr]
            _, ok = _tri_normals(tris)
            if ok.any():
                chunks.append(tris if ok.all() else tris[ok])
    return _concat_tris(chunks)


def _lod_occ_tris(dmg, env: CoreEnvelope, lod: int) -> tuple[int, np.ndarray]:
    """Return `(resolved_lod, occ_tris)` for `lod`, falling back to `env.finest_lod` if absent."""
    if lod == env.finest_lod:
        return env.finest_lod, env.occ_tris
    cached = env.lod_occ_tris.get(lod)
    if cached is not None:
        return (lod, cached) if len(cached) else (env.finest_lod, env.occ_tris)
    occ = _collect_occ_tris_for_lod(dmg, lod)
    env.lod_occ_tris[lod] = occ
    if len(occ):
        return lod, occ
    return env.finest_lod, env.occ_tris


def _lod_y_ceil(env: CoreEnvelope, occ_lod: int, occ_tris: np.ndarray) -> Grid2D:
    """Return upper-shell ceiling tightened to upward-facing `occ_lod` body triangles."""
    if occ_lod == env.finest_lod or not len(occ_tris):
        return env.y_ceil
    hit = env.lod_y_ceil.get(occ_lod)
    if hit is not None:
        return hit
    yc0 = env.y_ceil
    nrm, ok = _tri_normals(occ_tris)
    up_occ = occ_tris[ok & (nrm[:, 1] > 0.25)]
    if not len(up_occ):
        env.lod_y_ceil[occ_lod] = yc0
        return yc0
    pts = _fast_sample_tris(up_occ, GRID_CELL)
    raw = _rasterize_max(pts, 0, 2, 1, yc0.o0, yc0.n0, yc0.o1, yc0.n1)
    tight = Grid2D(yc0.o0, yc0.o1, yc0.cell, yc0.n0, yc0.n1, _tighter_upper(yc0.data, raw.data))
    env.lod_y_ceil[occ_lod] = tight
    return tight


def _partition_body(dmg, finest: int, assign) -> _PartitionedBody:
    parts = _PartitionedBody()
    dy, dz = float(dmg.place.dy), float(dmg.place.dz)
    panels = dmg.panels
    chassis = getattr(dmg, "chassis", (0, 0))
    need_pairs = not (isinstance(getattr(dmg, "_host_free_mesh", False), bool) and dmg._host_free_mesh)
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
            tris = _placed_pool(sec, sub, dy, dz, pool_cache)[t_arr]
            _, ok = _tri_normals(tris)
            if not ok.any():
                continue
            roles, pairs_all = _sub_roles_and_pairs(
                assign, id(sub), len(t_arr), chassis, role_of, need_pairs=need_pairs
            )
            if not ok.all():
                keep = np.flatnonzero(ok)
                tris = tris[keep]
                roles = roles[keep]
                if pairs_all:
                    pairs_all = [pairs_all[i] for i in keep.tolist()]
            _partition_sub(sname, gname, sub.material, tris, pairs_all, roles, parts)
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
) -> tuple[float, float, float, float | None, float, float]:
    half_w = 0.5 * max(float(box.hi[0] - box.lo[0]), 0.1)
    int_pts = np.concatenate(parts.interior_pts, axis=0) if parts.interior_pts else np.empty((0, 3), dtype=np.float64)
    if len(int_pts):
        center_m = np.abs(int_pts[:, 0]) < 0.65 * half_w
        src = int_pts[center_m] if center_m.any() else int_pts
        interior_front_z = float(np.percentile(src[:, 2], 98.0))
    else:
        interior_front_z = mid_z
    ws_hi_z: float | None = None
    ws_lo_y: float | None = None
    hf_boxes = getattr(dmg, "_hf_panel_boxes", None)
    hf_ws = hf_boxes.get(8) if isinstance(hf_boxes, dict) and isinstance(hf_boxes.get(8), Box) else None
    if parts.windscreen_pts:
        ws_all = np.concatenate(parts.windscreen_pts, axis=0)
        ws_hi_z = float(ws_all[:, 2].max())
        ws_lo_y = float(ws_all[:, 1].min())
        if hf_ws is not None:
            ws_hi_z = max(ws_hi_z, float(hf_ws.hi[2]))
    elif hf_ws is not None:
        ws_hi_z = float(hf_ws.hi[2])
        ws_lo_y = float(hf_ws.lo[1])
    if ws_hi_z is not None and ws_hi_z > mid_z:
        ws_bound = ws_hi_z
    else:
        ws_bound = mid_z
        ws_lo_y = None
    if len(int_pts):
        lo_int_m = (int_pts[:, 1] < ws_lo_y - MARGIN_TOP) if ws_lo_y is not None else np.ones(len(int_pts), dtype=bool)
        footwell_front_z = float(int_pts[lo_int_m, 2].max()) if lo_int_m.any() else interior_front_z
    else:
        footwell_front_z = interior_front_z
    z_low_int = max(interior_front_z, footwell_front_z) + MARGIN_FIREWALL
    z_firewall_cowl = max(ws_bound, z_low_int)
    z_front_firewall = z_low_int if (ws_lo_y is not None and len(int_pts)) else z_firewall_cowl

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
    return interior_front_z, z_front_firewall, z_firewall_cowl, ws_lo_y, seat_rear_z, z_rear_bulkhead


def _front_firewall_z_arr(env: CoreEnvelope, py: np.ndarray) -> np.ndarray | float:
    """Height-split front firewall Z: `z_front_firewall_cowl` at/above windscreen bottom,
    `z_front_firewall` (`interior_front_z + MARGIN_FIREWALL`) strictly below windscreen."""
    if env.ws_lo_y is None or env.z_front_firewall_cowl <= env.z_front_firewall:
        return env.z_front_firewall
    return np.where(py >= env.ws_lo_y - MARGIN_TOP, env.z_front_firewall_cowl, env.z_front_firewall)


def _inboard_wheelwell_side_mask(
    pts: np.ndarray,
    roles: np.ndarray,
    wheels: tuple[WheelCyl, ...],
    enclosed: dict[int, tuple[bool, float]],
    sx: float,
) -> np.ndarray:
    """True for inboard chassis/frame-rail samples (`role in {37, 38}`) strictly inboard of an
    enclosed wheel's tyre inner face inside its circular wheel-arch opening (never exterior body,
    fender, hood, trunk, or bumper panels)."""
    mask = np.zeros(len(pts), dtype=bool)
    if not len(pts):
        return mask
    is_struct = (roles == 37) | (roles == 38)
    if not is_struct.any():
        return mask
    for wi, w in enumerate(wheels):
        enc, y_crown = enclosed.get(wi, (False, 0.0))
        if not enc or (sx > 0.0) != (w.hx >= 0.0):
            continue
        r_lim = _wheel_arch_radius(w, y_crown) + GRID_CELL
        inboard_lim = abs(w.hx) - w.half_width
        dy = pts[:, 1] - w.hy
        dz = pts[:, 2] - w.hz
        mask |= (
            is_struct & (sx * pts[:, 0] < inboard_lim) & (pts[:, 1] <= y_crown) & (dy * dy + dz * dz <= r_lim * r_lim)
        )
    return mask


def _build_floor_grid(
    o_pts: np.ndarray,
    o_pnrm: np.ndarray,
    front_struct_tris: np.ndarray | None,
    y_ceil_raw: Grid2D,
    hub_y: float,
    ox: float,
    nx: int,
    oz: float,
    nz: int,
) -> tuple[Grid2D, float]:
    """Rasterize `y_floor` from `outer_tris U front_struct_fh4` restricted to lower/underbody samples."""
    if front_struct_tris is not None and len(front_struct_tris):
        fs_nrm, _ = _tri_normals(front_struct_tris)
        fs_pts, fs_pnrm = _sample_tris_with_normals(front_struct_tris, fs_nrm, GRID_CELL * 0.75)
        fl_pts = np.concatenate((o_pts, fs_pts), axis=0) if len(o_pts) else fs_pts
        fl_pnrm = np.concatenate((o_pnrm, fs_pnrm), axis=0) if len(o_pnrm) else fs_pnrm
    else:
        fl_pts, fl_pnrm = o_pts, o_pnrm
    if not len(fl_pts):
        empty = Grid2D(ox, oz, GRID_CELL, nx, nz, np.full((nx, nz), np.inf, dtype=np.float64))
        return empty, math.nan
    min_y = float(fl_pts[:, 1].min())
    yc_at = y_ceil_raw.sample_arr(fl_pts[:, 0], fl_pts[:, 2])
    has_yc = np.isfinite(yc_at)
    # Exclude upper hood/deck skins (and their undersides within 5 cm of y_ceil) so hollow
    # frunks/bays fall back cleanly to the underbody floor rather than colliding with y_ceil.
    below_ceil = has_yc & (fl_pts[:, 1] < yc_at - 0.15)
    low_under = (
        (fl_pts[:, 1] < hub_y + 0.15)
        & ((~has_yc) | (fl_pts[:, 1] < yc_at - 0.05))
        & ((fl_pnrm[:, 1] < -0.15) | (fl_pts[:, 1] < hub_y))
    )
    m_floor = below_ceil | low_under
    return _rasterize_min(fl_pts[m_floor], 0, 2, 1, ox, nx, oz, nz), min_y


def _build_shell_grids(
    outer_tris: np.ndarray,
    lamp_front_tris: np.ndarray,
    lamp_rear_tris: np.ndarray,
    box: Box,
    z_nose_cut: float,
    z_tail_cut: float,
    *,
    front_struct_tris: np.ndarray | None = None,
    hub_y: float = 0.34,
    compute_floor: bool = True,
    return_tidx: bool = False,
):
    """Rasterize the 3 orthogonal 0.05 m grids from `outer_tris` and lamp buckets."""
    (ox, nx), (oy, ny), (oz, nz) = _make_grid_bounds(box)
    o_nrm, _ = _tri_normals(outer_tris)
    sample_step = GRID_CELL
    if return_tidx:
        o_pts, o_pnrm, o_tidx = _fast_sample_tris(outer_tris, sample_step, o_nrm, return_tidx=True)
    else:
        o_pts, o_pnrm = _sample_tris_with_normals(outer_tris, o_nrm, sample_step)
        o_tidx = None

    y_ceil_raw = _rasterize_max(o_pts, 0, 2, 1, ox, nx, oz, nz)
    if compute_floor:
        y_floor, _ = _build_floor_grid(o_pts, o_pnrm, front_struct_tris, y_ceil_raw, hub_y, ox, nx, oz, nz)
    else:
        y_floor = Grid2D(ox, oz, GRID_CELL, nx, nz, np.full((nx, nz), np.inf, dtype=np.float64))

    # Front nose inner Z (outward-facing n_z > 0.25 ahead of wheel arch, clamped behind front lamps).
    m_zf = (o_pts[:, 2] >= z_nose_cut) & (o_pnrm[:, 2] > 0.25) if len(o_pts) else np.zeros(0, dtype=bool)
    z_front_inner = _rasterize_min(o_pts[m_zf], 0, 1, 2, ox, nx, oy, ny)
    if len(lamp_front_tris):
        lf_pts = _fast_sample_tris(lamp_front_tris, sample_step)
        lf_grid = _rasterize_min(lf_pts, 0, 1, 2, ox, nx, oy, ny)
        lf_ok = np.isfinite(lf_grid.data)
        z_front_inner.data[lf_ok] = np.minimum(z_front_inner.data[lf_ok], lf_grid.data[lf_ok] - MARGIN_LAMP)

    # Rear tail inner Z (outward-facing n_z < -0.25 behind wheel arch, clamped ahead of rear lamps).
    m_zr = (o_pts[:, 2] <= z_tail_cut) & (o_pnrm[:, 2] < -0.25) if len(o_pts) else np.zeros(0, dtype=bool)
    z_rear_inner = _rasterize_max(o_pts[m_zr], 0, 1, 2, ox, nx, oy, ny)
    if len(lamp_rear_tris):
        lr_pts = _fast_sample_tris(lamp_rear_tris, sample_step)
        lr_grid = _rasterize_max(lr_pts, 0, 1, 2, ox, nx, oy, ny)
        lr_ok = np.isfinite(lr_grid.data)
        z_rear_inner.data[lr_ok] = np.maximum(z_rear_inner.data[lr_ok], lr_grid.data[lr_ok] + MARGIN_LAMP)

    # Lateral outward skin X on +X and -X sides (|n_x| > 0.25 outward).
    m_xp = (o_pts[:, 0] > 0.0) & (o_pnrm[:, 0] > 0.25) if len(o_pts) else np.zeros(0, dtype=bool)
    m_xn = (o_pts[:, 0] < 0.0) & (o_pnrm[:, 0] < -0.25) if len(o_pts) else np.zeros(0, dtype=bool)
    x_side_pos = _rasterize_max(o_pts[m_xp], 1, 2, 0, oy, ny, oz, nz)
    x_side_neg = _rasterize_min(o_pts[m_xn], 1, 2, 0, oy, ny, oz, nz)
    if return_tidx:
        return y_ceil_raw, y_floor, z_front_inner, z_rear_inner, x_side_pos, x_side_neg, o_pts, o_pnrm, o_tidx, o_nrm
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
    outer_cent: np.ndarray | None = None,
    outer_areas: np.ndarray | None = None,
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
        cent = outer_cent if outer_cent is not None else outer_tris.mean(axis=1)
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
        areas = (
            outer_areas[t_idx]
            if outer_areas is not None
            else 0.5
            * np.linalg.norm(
                np.cross(outer_tris[t_idx, 1] - outer_tris[t_idx, 0], outer_tris[t_idx, 2] - outer_tris[t_idx, 0]),
                axis=1,
            )
        )
        area_fore = float(areas[(tz >= hz + 1.05 * r) & (tz <= hz + 2.5 * r)].sum())
        area_aft = float(areas[(tz <= hz - 1.05 * r) & (tz >= hz - 2.5 * r)].sum())
        if area_fore < FENDER_WRAP_AREA_MIN or area_aft < FENDER_WRAP_AREA_MIN:
            return False, y_crown
    return True, y_crown


def _dedup_end_zone_crush_samples(
    o_pts: np.ndarray,
    o_pnrm: np.ndarray,
    o_tidx: np.ndarray,
    outer_roles: np.ndarray,
    outer_pairs: list[tuple[int, int]],
    z_front_firewall: float,
    z_rear_bulkhead: float,
    wheels: tuple[WheelCyl, ...],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[tuple[int, int]]]:
    """Deduplicate end-zone outer-shell sample points into `GRID_CELL` (5 cm) x panel x normal-octant voxels.

    Preserves every panel's 3D outer envelope at grid-cell precision (`0.05 m`) while
    reducing 150k-300k redundant surface samples to ~8k-14k unique crush evaluation points.
    """
    if not len(o_pts):
        return o_pts, o_pnrm, np.empty(0, dtype=np.int32), []
    front_z_cut = min((z_front_firewall, *(w.hz - w.radius - 0.15 for w in wheels if w.is_front))) - 0.50
    rear_z_cut = max((z_rear_bulkhead, *(w.hz + w.radius + 0.15 for w in wheels if not w.is_front))) + 0.50
    if front_z_cut > rear_z_cut:
        ez_m = (o_pts[:, 2] >= front_z_cut) | (o_pts[:, 2] <= rear_z_cut)
        pts = o_pts[ez_m]
        nrms = o_pnrm[ez_m]
        tidx = o_tidx[ez_m]
    else:
        pts, nrms, tidx = o_pts, o_pnrm, o_tidx
    if not len(pts):
        return pts, nrms, np.empty(0, dtype=np.int32), []
    roles = outer_roles[tidx]
    if outer_pairs:
        p_arr = np.asarray(outer_pairs, dtype=np.int64)
        panel_key = ((p_arr[tidx, 0] & 0xF) << 4) | (p_arr[tidx, 1] & 0xF)
    else:
        panel_key = roles.astype(np.int64) & 0xFF
    vox = GRID_CELL
    ix = np.floor((pts[:, 0] + 16.0) / vox).astype(np.int64)
    iy = np.floor((pts[:, 1] + 16.0) / vox).astype(np.int64)
    iz = np.floor((pts[:, 2] + 16.0) / vox).astype(np.int64)
    nflag = (
        (nrms[:, 0] > 0.25).astype(np.int64)
        | ((nrms[:, 0] < -0.25).astype(np.int64) << 1)
        | ((nrms[:, 2] > 0.25).astype(np.int64) << 2)
        | ((nrms[:, 2] < -0.25).astype(np.int64) << 3)
    )
    key = (((((ix << 12) | (iy & 0xFFF)) << 12) | (iz & 0xFFF)) << 12) | (panel_key << 4) | nflag
    _, first_i = np.unique(key, return_index=True)
    pairs_out = [outer_pairs[int(tidx[i])] for i in first_i.tolist()] if outer_pairs else []
    return pts[first_i], nrms[first_i], roles[first_i], pairs_out


def _resolve_env_assign(dmg, body) -> tuple[int, _AssignMap | dict] | None:
    """Resolve `(finest, assign)` for `build_base_envelope`, or None if unavailable."""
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
    assign_fn = getattr(dmg, "assignment", None)
    assign = assign_map.get((id(body), finest)) if isinstance(assign_map, dict) else None
    if assign is None and callable(assign_fn):
        assign = assign_fn(body, finest)
    if not isinstance(assign, (_AssignMap, dict)):
        return None
    return finest, assign


def build_base_envelope(dmg) -> CoreBaseEnvelope | None:
    """Build the vista-independent `CoreBaseEnvelope` once per car (or return None for mock plans)."""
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
    resolved = _resolve_env_assign(dmg, body)
    if resolved is None:
        return None
    finest, assign = resolved

    wheels = extract_wheels(dmg)
    front_w = [w for w in wheels if w.is_front]
    rear_w = [w for w in wheels if not w.is_front]
    if front_w and rear_w:
        mid_z = 0.5 * (max(w.hz for w in front_w) + min(w.hz for w in rear_w))
    else:
        hf_mid = getattr(dmg, "_hf_mid_z", None)
        mid_z = float(hf_mid) if _is_finite_num(hf_mid) else float(box.centre[2])

    parts = _partition_body(dmg, finest, assign)
    outer_tris = _concat_tris(parts.outer_tris)
    if not len(outer_tris):
        return None
    outer_roles = np.concatenate(parts.outer_roles) if parts.outer_roles else np.empty(0, dtype=np.int32)
    front_struct_tris = _concat_tris(parts.front_struct_tris)
    lamp_front_tris = _concat_tris(parts.lamp_front_tris)
    lamp_front_roles = np.concatenate(parts.lamp_front_roles) if parts.lamp_front_roles else np.empty(0, dtype=np.int32)
    lamp_rear_tris = _concat_tris(parts.lamp_rear_tris)
    lamp_rear_roles = np.concatenate(parts.lamp_rear_roles) if parts.lamp_rear_roles else np.empty(0, dtype=np.int32)
    occ_tris = _concat_tris(parts.occ_tris)

    (
        interior_front_z,
        z_front_firewall,
        z_front_firewall_cowl,
        ws_lo_y,
        seat_rear_z,
        z_rear_bulkhead,
    ) = _compute_cabin_bulkheads(dmg, parts, box, mid_z, wheels)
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

    hub_y = float(np.mean([w.hy for w in wheels])) if wheels else float(box.lo[1]) + 0.30
    (
        y_ceil_raw,
        y_floor,
        z_front_inner,
        z_rear_inner,
        x_side_pos,
        x_side_neg,
        o_pts,
        o_pnrm,
        o_tidx,
        outer_tri_nrms,
    ) = _build_shell_grids(
        outer_tris,
        lamp_front_tris,
        lamp_rear_tris,
        box,
        z_nose_cut,
        z_tail_cut,
        front_struct_tris=front_struct_tris,
        hub_y=hub_y,
        return_tidx=True,
    )
    y_ceil = _erode_ceil(y_ceil_raw)
    min_outer_y = float(o_pts[:, 1].min()) if len(o_pts) else float(box.lo[1])
    if len(front_struct_tris):
        min_outer_y = min(min_outer_y, float(front_struct_tris[:, :, 1].min()))

    (ox, nx), _, (oz, nz) = _make_grid_bounds(box)
    glass_tris = _concat_tris(parts.glass_tris)
    glass_pts = _fast_sample_tris(glass_tris, GRID_CELL) if len(glass_tris) else np.empty((0, 3))
    if len(glass_pts):
        y_glass = _rasterize_max(glass_pts, 0, 2, 1, ox, nx, oz, nz)
        y_canopy_raw = Grid2D(ox, oz, GRID_CELL, nx, nz, np.maximum(y_ceil_raw.data, y_glass.data))
    else:
        y_canopy_raw = y_ceil_raw
    y_canopy = _close_seam_1cell(y_canopy_raw)

    outer_cent = outer_tris.mean(axis=1)
    outer_areas = 0.5 * np.linalg.norm(
        np.cross(outer_tris[:, 1] - outer_tris[:, 0], outer_tris[:, 2] - outer_tris[:, 0]), axis=1
    )
    enclosed = {
        wi: is_wheel_enclosed(
            w,
            o_pts,
            o_pnrm,
            y_canopy,
            interior_front_z,
            outer_tris=outer_tris,
            outer_tri_nrms=outer_tri_nrms,
            outer_cent=outer_cent,
            outer_areas=outer_areas,
        )
        for wi, w in enumerate(wheels)
    }
    if len(o_pts) and any(enc for enc, _ in enclosed.values()):
        _, (oy, ny), _ = _make_grid_bounds(box)
        o_roles_pts = outer_roles[o_tidx]
        m_xp = (
            (o_pts[:, 0] > 0.0)
            & (o_pnrm[:, 0] > 0.25)
            & ~_inboard_wheelwell_side_mask(o_pts, o_roles_pts, wheels, enclosed, +1.0)
        )
        m_xn = (
            (o_pts[:, 0] < 0.0)
            & (o_pnrm[:, 0] < -0.25)
            & ~_inboard_wheelwell_side_mask(o_pts, o_roles_pts, wheels, enclosed, -1.0)
        )
        x_side_pos = _rasterize_max(o_pts[m_xp], 1, 2, 0, oy, ny, oz, nz)
        x_side_neg = _rasterize_min(o_pts[m_xn], 1, 2, 0, oy, ny, oz, nz)
    bumper_r_hi_y = float(np.concatenate(parts.bumper_r_pts, axis=0)[:, 1].max()) if parts.bumper_r_pts else None
    crush_ez = _dedup_end_zone_crush_samples(
        o_pts, o_pnrm, o_tidx, outer_roles, parts.outer_pairs, z_front_firewall, z_rear_bulkhead, wheels
    )

    return CoreBaseEnvelope(
        box=box,
        mid_z=mid_z,
        min_outer_y=min_outer_y,
        engine=getattr(dmg, "engine", None),
        wheels=wheels,
        enclosed=enclosed,
        ox=ox,
        nx=nx,
        oz=oz,
        nz=nz,
        finest_lod=finest,
        y_ceil=y_ceil,
        y_ceil_raw=y_ceil_raw,
        y_floor=y_floor,
        y_canopy=y_canopy,
        z_front_inner=z_front_inner,
        z_rear_inner=z_rear_inner,
        x_side_pos=x_side_pos,
        x_side_neg=x_side_neg,
        interior_front_z=interior_front_z,
        z_front_firewall=z_front_firewall,
        z_front_firewall_cowl=z_front_firewall_cowl,
        ws_lo_y=ws_lo_y,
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
        base_bay_tris=_concat_tris(parts.bay_tris),
        trunk_opaque_tris=_concat_tris(parts.trunk_opaque_tris),
        glass_pts=glass_pts,
        lod_occ_tris={finest: occ_tris},
        lod_y_ceil={finest: y_ceil},
        crush_ez_samples=crush_ez,
    )


def _get_base_envelope(dmg) -> CoreBaseEnvelope | None:
    cached = getattr(dmg, "_inner_core_base_env", None)
    if isinstance(cached, CoreBaseEnvelope):
        return cached
    base = build_base_envelope(dmg)
    if base is not None:
        with contextlib.suppress(AttributeError):
            dmg._inner_core_base_env = base
    return base


def build_core_envelope(dmg, *, with_vista: bool, base: CoreBaseEnvelope | None = None) -> CoreEnvelope | None:
    """Build (or return None for mock/empty plans) the conformal `CoreEnvelope` for `dmg`."""
    if base is None:
        base = _get_base_envelope(dmg)
    if base is None:
        return None
    bay_chunks = [base.base_bay_tris] if len(base.base_bay_tris) else []
    if with_vista:
        bay_chunks.extend(_collect_forzavista_bay_tris(dmg, float(dmg.place.dy), float(dmg.place.dz)))
    bay_tris = _concat_tris(bay_chunks)
    bay_pts = _fast_sample_tris(bay_tris, GRID_CELL) if len(bay_tris) else np.empty((0, 3))
    y_bay_min = _rasterize_min(bay_pts, 0, 2, 1, base.ox, base.nx, base.oz, base.nz)
    has_bay = Grid2D(base.ox, base.oz, GRID_CELL, base.nx, base.nz, np.isfinite(y_bay_min.data))
    has_trunk_cover, trunk_y_ceil = _build_trunk_cover_grids(
        base.trunk_opaque_tris, base.glass_pts, has_bay, base.ox, base.nx, base.oz, base.nz
    )
    return CoreEnvelope(
        with_vista=with_vista,
        box=base.box,
        mid_z=base.mid_z,
        min_outer_y=base.min_outer_y,
        engine=base.engine,
        wheels=base.wheels,
        enclosed=base.enclosed,
        finest_lod=base.finest_lod,
        y_ceil=base.y_ceil,
        y_ceil_raw=base.y_ceil_raw,
        y_floor=base.y_floor,
        y_canopy=base.y_canopy,
        y_bay_min=y_bay_min,
        has_bay=has_bay,
        has_trunk_cover=has_trunk_cover,
        trunk_y_ceil=trunk_y_ceil,
        z_front_inner=base.z_front_inner,
        z_rear_inner=base.z_rear_inner,
        x_side_pos=base.x_side_pos,
        x_side_neg=base.x_side_neg,
        interior_front_z=base.interior_front_z,
        z_front_firewall=base.z_front_firewall,
        z_front_firewall_cowl=base.z_front_firewall_cowl,
        ws_lo_y=base.ws_lo_y,
        seat_rear_z=base.seat_rear_z,
        z_rear_bulkhead=base.z_rear_bulkhead,
        bumper_r_hi_y=base.bumper_r_hi_y,
        exhaust_boxes=base.exhaust_boxes,
        occ_tris=base.occ_tris,
        outer_tris=base.outer_tris,
        outer_pairs=base.outer_pairs,
        outer_roles=base.outer_roles,
        lamp_front_tris=base.lamp_front_tris,
        lamp_front_pairs=base.lamp_front_pairs,
        lamp_front_roles=base.lamp_front_roles,
        lamp_rear_tris=base.lamp_rear_tris,
        lamp_rear_pairs=base.lamp_rear_pairs,
        lamp_rear_roles=base.lamp_rear_roles,
        z_nose_cut=base.z_nose_cut,
        z_tail_cut=base.z_tail_cut,
        lod_occ_tris=base.lod_occ_tris,
        lod_y_ceil=base.lod_y_ceil,
        crushed_cache=base.crushed_cache,
        crushed_disp_cache=base.crushed_disp_cache,
        dense_crushed_cache=base.dense_crushed_cache,
        crush_ez_samples=base.crush_ez_samples,
    )


# --- 4. Parametric builders (Front Core, Wheel-Well Drums, Rear Core) -----------


def _wheel_inboard_x(w: WheelCyl) -> float:
    """Inboard wheel-house wall `|x|` placed `MARGIN_SIDE` inside the tyre cylinder's inner face."""
    return max(0.0, abs(w.hx) - w.half_width - MARGIN_SIDE)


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
            lim = _wheel_inboard_x(w) if enc else max(0.0, abs(w.hx) - w.half_width - TYRE_CLAMP_PAD)
            if w.hx >= 0.0:
                xp = min(xp, lim)
            else:
                xn = min(xn, lim)
    return max(0.0, xn), max(0.0, xp)


def _front_column_params(env: CoreEnvelope) -> tuple[float, float, float]:
    """Return `(z_back, z_front_max, x_well_abs)` derived strictly from car geometry."""
    z_back = env.z_front_firewall
    z_front_max = float(env.box.hi[2]) - MARGIN_NOSE
    enc_front = [w for wi, w in enumerate(env.wheels) if w.is_front and env.enclosed[wi][0]]
    if enc_front:
        # Physical front wheel-well inboard wall directly defines the lateral bay-well boundary.
        x_well = min(_wheel_inboard_x(w) for w in enc_front)
    else:
        front_ws = [w for w in env.wheels if w.is_front]
        if front_ws:
            x_well = max(0.0, min(abs(w.hx) - w.half_width - TYRE_CLAMP_PAD for w in front_ws))
        else:
            x_well = max(0.0, 0.5 * float(env.box.size[0]) - MARGIN_SIDE)
    return z_back, z_front_max, x_well


def _front_axle_hub_y(env: CoreEnvelope) -> float | None:
    """Mean front axle hub Y in DSF car space (physical frame-rail / frunk floor datum)."""
    front_ws = [w for w in env.wheels if w.is_front]
    return (sum(w.hy for w in front_ws) / len(front_ws)) if front_ws else None


def _car_floor_lo(env: CoreEnvelope) -> float:
    return max(float(env.box.lo[1]), env.min_outer_y) + MARGIN_BOT


def _bay_min_in_rect(env: CoreEnvelope, x_lo: float, x_hi: float, z_lo: float, z_hi: float) -> float | None:
    """Return minimum `y_bay_min` across all `has_bay` cells overlapping `[x_lo, x_hi] x [z_lo, z_hi]`."""
    hb = env.has_bay
    if not bool(hb.data.any()):
        return None
    pad = 0.02
    ix0 = max(0, int(math.floor((x_lo - pad - hb.o0) / hb.cell)))
    ix1 = min(hb.n0 - 1, int(math.floor((x_hi + pad - hb.o0) / hb.cell)))
    iz0 = max(0, int(math.floor((z_lo - pad - hb.o1) / hb.cell)))
    iz1 = min(hb.n1 - 1, int(math.floor((z_hi + pad - hb.o1) / hb.cell)))
    if ix0 > ix1 or iz0 > iz1:
        return None
    mask = hb.data[ix0 : ix1 + 1, iz0 : iz1 + 1]
    if not bool(mask.any()):
        return None
    vals = env.y_bay_min.data[ix0 : ix1 + 1, iz0 : iz1 + 1][mask]
    fin = np.isfinite(vals)
    return float(vals[fin].min()) if fin.any() else None


def _sample_front_deck(
    env: CoreEnvelope,
    x: float,
    z: float,
    x_well: float,
    x_outer_abs: float | None = None,
) -> tuple[float, float, float, bool] | None:
    """Return `(y_bot, y_top, y_deck, is_bay_carved)` at `(x, z)` or None if outside eroded shell."""
    yc = env.y_ceil.get(x, z)
    if not math.isfinite(yc):
        return None
    y_top = yc - MARGIN_TOP
    if env.ws_lo_y is not None and z < env.z_front_firewall_cowl - 1e-6:
        y_top = min(y_top, env.ws_lo_y - MARGIN_TOP)
    yf = env.y_floor.get(x, z)
    car_lo = _car_floor_lo(env)
    y_bot = max(car_lo, yf + MARGIN_BOT) if math.isfinite(yf) else car_lo
    if y_top <= y_bot + 0.02:
        return None
    has_b = bool(env.has_bay.get(x, z) > 0.5) if math.isfinite(env.has_bay.get(x, z)) else False
    if has_b:
        y_bm = env.y_bay_min.get(x, z)
        y_deck = _clamp(y_bm - MARGIN_BAY_FLOOR, y_bot, y_top) if math.isfinite(y_bm) else y_bot
        return y_bot, y_top, y_deck, True
    ax = abs(x)
    # Physical front chassis datum: car's own front axle hub Y clamped to [y_bot, y_top]
    # (falls back to y_bot when no front wheels exist); outboard of the front wheel-well
    # inboard wall `x_well`, the apron rises across the car's own outboard fender width to `y_top`.
    hub_y = _front_axle_hub_y(env)
    well_floor = _clamp(hub_y, y_bot, y_top) if hub_y is not None else y_bot
    if ax <= x_well + 1e-6:
        y_deck = well_floor
    elif x_outer_abs is None or x_outer_abs <= x_well + 1e-6 or ax >= x_outer_abs - 1e-6:
        y_deck = y_top
    else:
        t = (ax - x_well) / (x_outer_abs - x_well)
        y_deck = well_floor + t * (y_top - well_floor)
    return y_bot, y_top, y_deck, False


def _front_x_knots(xn: float, xp: float, x_well: float, *, fine: bool) -> list[float]:  # noqa: ARG001
    wl = min(xp, x_well)
    wr = min(xn, x_well)
    mid_l = 0.5 * (wl + xp)
    mid_r = 0.5 * (wr + xn)
    return [-xn, -mid_r, -wr, -0.5 * wr, 0.0, 0.5 * wl, wl, mid_l, xp]


def _front_z_knots(
    env: CoreEnvelope, z_back: float, z_front_max: float, nz_segs: int
) -> tuple[list[float], int | None]:
    z_cowl = env.z_front_firewall_cowl
    if env.ws_lo_y is not None and z_back + 0.02 < z_cowl < z_front_max - 0.02:
        frac_low = (z_cowl - z_back) / (z_front_max - z_back)
        n_low = max(1, min(3, round(nz_segs * frac_low)))
        n_hi = max(2, nz_segs - n_low)
        zs = [z_back + (z_cowl - z_back) * (k / n_low) for k in range(n_low)] + [
            z_cowl + (z_front_max - z_cowl) * (k / n_hi) for k in range(n_hi + 1)
        ]
        return zs, n_low
    return [z_back + (z_front_max - z_back) * (k / nz_segs) for k in range(nz_segs + 1)], None


def _sample_front_grid_rows(
    env: CoreEnvelope,
    z_back: float,
    z_front_max: float,
    x_well: float,
    nz_segs: int,
    *,
    fine: bool,
) -> tuple[list[list[tuple[float, float, float, float, float, bool] | None]], int | None]:
    half_w = 0.5 * float(env.box.size[0])
    y_mid_ref = float(env.box.lo[1]) + 0.35 * float(env.box.size[1])
    zs, iz_cowl = _front_z_knots(env, z_back, z_front_max, nz_segs)
    grid_rows: list[list[tuple[float, float, float, float, float, bool] | None]] = []
    for k, z_nom in enumerate(zs):
        xn, xp = _row_x_bounds(env, z_nom, y_mid_ref, front=True, half_w=half_w)
        row: list[tuple[float, float, float, float, float, bool] | None] = []
        for x in _front_x_knots(xn, xp, x_well, fine=fine):
            x_out = xp if x >= 0.0 else xn
            z_lim = _front_z_limit(env, x, y_mid_ref, z_front_max)
            z_pt = min(z_nom, z_lim) if k == nz_segs else min(z_nom, z_lim - 0.01)
            sample = _sample_front_deck(env, x, z_pt, x_well, x_out) if z_pt >= z_back else None
            x_use = x
            if sample is not None:
                z_lim2 = _front_z_limit(env, x_use, sample[2], z_front_max)
                if z_pt > z_lim2:
                    z_pt = z_lim2
                    sample = _sample_front_deck(env, x_use, z_pt, x_well, x_out) if z_pt >= z_back else None
            if sample is not None and abs(x_use) > 0.02:
                # Conform upper outer edge to tapered fenders / aerobridges (e.g. FER_F12_13).
                sx = 1.0 if x_use > 0.0 else -1.0
                top_lim = _side_x_limit(env, sample[1], z_pt, sx, abs(x_use))
                if top_lim < abs(x_use):
                    x_use = sx * max(0.02, top_lim)
                    sample = (
                        _sample_front_deck(env, x_use, z_pt, x_well, min(x_out, top_lim)) if z_pt >= z_back else None
                    )
            row.append((x_use, sample[0], sample[1], sample[2], z_pt, sample[3]) if sample is not None else None)
        grid_rows.append(row)
    return grid_rows, iz_cowl


def _emit_underbody_quad(
    mesh: _MeshAccum,
    c00: tuple,
    c10: tuple,
    c11: tuple,
    c01: tuple,
    deck_tris: tuple[int, ...],
) -> None:
    if not deck_tris:
        return
    # Use identical diagonal ordering `(c00, c10, c11, c01)` as the parent `+Y` deck quad
    # (`add_tri` flips winding to match `-Y`) so each underbody triangle pairs 1-to-1 with
    # its matching `(x, z)` parent deck triangle(s).
    u_tris = mesh.add_quad(
        (
            (c00[0], c00[1], c00[4]),
            (c10[0], c10[1], c10[4]),
            (c11[0], c11[1], c11[4]),
            (c01[0], c01[1], c01[4]),
        ),
        UV_SUBFRAME,
        SKY_UNDERBODY,
        (0.0, -1.0, 0.0),
    )
    if len(u_tris) == 2 and len(deck_tris) >= 2 and len(deck_tris) % 2 == 0:
        mesh.underbody_of[u_tris[0]] = deck_tris[0::2]
        mesh.underbody_of[u_tris[1]] = deck_tris[1::2]
    else:
        for ui in u_tris:
            mesh.underbody_of[ui] = deck_tris


def _emit_upper_tray_fallback(
    mesh: _MeshAccum,
    c00: tuple,
    c10: tuple,
    c11: tuple,
    c01: tuple,
    p_tris: tuple[int, ...],
) -> tuple[int, ...]:
    """Emit conformal upper hood-frame tray fallback at `y_top` (`y_ceil - MARGIN_TOP`) for
    non-bay cells whose front-axle-height floor is exposed through an open front grille."""
    if not p_tris:
        return ()
    corners = (c00, c10, c11, c01)
    if max(c[2] - c[3] for c in corners) <= MARGIN_BOT:
        return ()
    f_tris = mesh.add_quad(
        tuple((c[0], max(c[3], c[2]), c[4]) for c in corners),
        UV_TUB,
        SKY_TUB,
        (0.0, 1.0, 0.0),
    )
    if len(f_tris) == len(p_tris):
        for fi, pi in zip(f_tris, p_tris, strict=True):
            mesh.fallback_of[fi] = (pi,)
    else:
        for fi in f_tris:
            mesh.fallback_of[fi] = p_tris
    return f_tris


def _emit_front_deck_and_underbody(
    env: CoreEnvelope,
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
            xs = (c00[0], c10[0], c11[0], c01[0])
            zs = (c00[4], c10[4], c11[4], c01[4])
            if env.ws_lo_y is not None and min(zs) < env.z_front_firewall_cowl - 1e-6:
                y_cap_ws = env.ws_lo_y - MARGIN_TOP
                c00, c10, c11, c01 = (
                    (c[0], c[1], min(c[2], y_cap_ws), min(c[3], y_cap_ws), c[4], c[5]) for c in (c00, c10, c11, c01)
                )
            bay_y = _bay_min_in_rect(env, min(xs), max(xs), min(zs), max(zs))
            any_bay = c00[5] or c10[5] or c11[5] or c01[5] or (bay_y is not None)
            x_mid = 0.25 * sum(xs)
            if any_bay:
                rect, sky = UV_TUB, SKY_TUB
            elif abs(x_mid) <= x_well + 0.01:
                rect, sky = floor_uv, floor_sky
            else:
                rect, sky = UV_INNER_WING, SKY_INNER_WING
            deck_tris: tuple[int, ...] = ()
            if bay_y is not None:
                # Keep all 4 corners strictly below the lowest Forzavista/engine triangle in this
                # quad's footprint so no sloped transition quad ever occludes the engine from +Y.
                cap_y = bay_y - MARGIN_BAY_FLOOR
                if max(c00[1], c10[1], c11[1], c01[1]) <= cap_y + 1e-4:
                    c_cap = tuple(
                        (c[0], c[1], max(c[1], min(c[2], cap_y)), max(c[1], min(c[3], cap_y)), c[4], c[5])
                        for c in (c00, c10, c11, c01)
                    )
                    p_tris = mesh.add_quad(
                        tuple((c[0], c[3], c[4]) for c in c_cap),
                        rect,
                        sky,
                        (0.0, 1.0, 0.0),
                    )
                    deck_tris = p_tris + _emit_upper_tray_fallback(mesh, *c_cap, p_tris)
            else:
                p_tris = mesh.add_quad(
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
                deck_tris = p_tris + _emit_upper_tray_fallback(mesh, c00, c10, c11, c01, p_tris)
            _emit_underbody_quad(mesh, c00, c10, c11, c01, deck_tris)


def _emit_front_radiator_col(
    env: CoreEnvelope,
    mesh: _MeshAccum,
    ca: tuple,
    cb: tuple,
    z_back: float,
    n_v: int,
) -> None:
    """Emit full-height (`y_bot..y_top`) forward (+Z) and inward bay (-Z) radiator bulkhead strips."""
    ya_hi, yb_hi = ca[2], cb[2]
    za_hi = _front_z_limit(env, ca[0], ya_hi, ca[4])
    zb_hi = _front_z_limit(env, cb[0], yb_hi, cb[4])
    yca_hi = env.y_ceil.get(ca[0], za_hi)
    ycb_hi = env.y_ceil.get(cb[0], zb_hi)
    if math.isfinite(yca_hi):
        ya_hi = min(ya_hi, yca_hi - MARGIN_TOP)
    if math.isfinite(ycb_hi):
        yb_hi = min(yb_hi, ycb_hi - MARGIN_TOP)
    bay_y = _bay_min_in_rect(env, min(ca[0], cb[0]), max(ca[0], cb[0]), min(za_hi, zb_hi), max(ca[4], cb[4]))
    if bay_y is not None:
        cap = bay_y - MARGIN_BAY_FLOOR
        ya_hi = min(ya_hi, cap)
        yb_hi = min(yb_hi, cap)
    if ya_hi <= ca[1] + 0.02 or yb_hi <= cb[1] + 0.02:
        return
    for iv in range(n_v):
        t0, t1 = iv / n_v, (iv + 1) / n_v
        ya0, ya1 = ca[1] + t0 * (ya_hi - ca[1]), ca[1] + t1 * (ya_hi - ca[1])
        yb0, yb1 = cb[1] + t0 * (yb_hi - cb[1]), cb[1] + t1 * (yb_hi - cb[1])
        za0, za1 = _front_z_limit(env, ca[0], ya0, ca[4]), _front_z_limit(env, ca[0], ya1, ca[4])
        zb0, zb1 = _front_z_limit(env, cb[0], yb0, cb[4]), _front_z_limit(env, cb[0], yb1, cb[4])
        if min(za0, za1, zb0, zb1) < z_back:
            continue
        pts_fwd = ((ca[0], ya0, za0), (cb[0], yb0, zb0), (cb[0], yb1, zb1), (ca[0], ya1, za1))
        mesh.add_quad(pts_fwd, UV_RADIATOR, SKY_RADIATOR, (0.0, 0.0, 1.0), is_outward_wall=True)
        # Explicit inward-facing (-Z) rear face of the radiator bulkhead for open-bonnet views
        # (GLOBAL_Chassis_Simple is D3DCULL_CW single-sided).
        pts_in = ((ca[0], ya0, za0), (ca[0], ya1, za1), (cb[0], yb1, zb1), (cb[0], yb0, zb0))
        mesh.add_quad(pts_in, UV_RADIATOR, SKY_RADIATOR, (0.0, 0.0, -1.0))


def _floor_y_at_well(env: CoreEnvelope, xin: float, z: float, hub_y: float, car_lo: float) -> float:
    """Resolve wheel-well floor Y at `(xin, z)`: trust finite local `y_floor(xin, z)`;
    only when `y_floor(xin, z)` is missing (`inf`), fall back to the real inboard floor at `z`."""
    yf = env.y_floor.get(xin, z)
    if math.isfinite(yf):
        return max(car_lo, yf + MARGIN_BOT)
    ix0, iz = env.y_floor.idx(0.0, z)
    ix1, _ = env.y_floor.idx(xin, z)
    lo_i, hi_i = (ix0, ix1) if ix0 <= ix1 else (ix1, ix0)
    sl = env.y_floor.data[lo_i : hi_i + 1, iz]
    fin = sl[np.isfinite(sl)]
    if len(fin):
        return max(car_lo, float(fin.min()) + MARGIN_BOT)
    return max(car_lo, hub_y)


def _enclosed_front_wheel_on_side(env: CoreEnvelope, side_sx: float) -> tuple[WheelCyl, float] | None:
    for wi, w in enumerate(env.wheels):
        enc, y_crown = env.enclosed.get(wi, (False, 0.0))
        if w.is_front and enc and (side_sx > 0.0) == (w.hx >= 0.0):
            return w, _wheel_arch_radius(w, y_crown)
    return None


def _emit_front_side_apron_col(
    env: CoreEnvelope,
    mesh: _MeshAccum,
    ca: tuple,
    cb: tuple,
    side_sx: float,
    n_v: int,
    car_lo: float,
    w_info: tuple[WheelCyl, float] | None,
) -> None:
    """Emit vertical `±X` side aprons in `n_v` height strips without the horizontal `bay_y` cap."""
    ya_hi, yb_hi = ca[2], cb[2]
    if env.ws_lo_y is not None and min(ca[4], cb[4]) < env.z_front_firewall_cowl - 1e-6:
        y_cowl = env.ws_lo_y - MARGIN_TOP
        ya_hi = min(ya_hi, y_cowl)
        yb_hi = min(yb_hi, y_cowl)
    ya_lo, yb_lo = ca[1], cb[1]
    if w_info is not None:
        w_side, r_well = w_info
        z_span = r_well + GRID_CELL
        if abs(ca[4] - w_side.hz) <= z_span:
            ya_lo = min(ya_lo, _floor_y_at_well(env, ca[0], ca[4], w_side.hy, car_lo))
        if abs(cb[4] - w_side.hz) <= z_span:
            yb_lo = min(yb_lo, _floor_y_at_well(env, cb[0], cb[4], w_side.hy, car_lo))
    if ya_hi <= ya_lo + 0.02 or yb_hi <= yb_lo + 0.02:
        return
    ax_a, ax_b = abs(ca[0]), abs(cb[0])
    for iv in range(n_v):
        t0, t1 = iv / n_v, (iv + 1) / n_v
        ya0, ya1 = ya_lo + t0 * (ya_hi - ya_lo), ya_lo + t1 * (ya_hi - ya_lo)
        yb0, yb1 = yb_lo + t0 * (yb_hi - yb_lo), yb_lo + t1 * (yb_hi - yb_lo)
        xa0 = side_sx * max(0.02, min(ax_a, _side_x_limit(env, ya0, ca[4], side_sx, ax_a)))
        xa1 = side_sx * max(0.02, min(ax_a, _side_x_limit(env, ya1, ca[4], side_sx, ax_a)))
        xb0 = side_sx * max(0.02, min(ax_b, _side_x_limit(env, yb0, cb[4], side_sx, ax_b)))
        xb1 = side_sx * max(0.02, min(ax_b, _side_x_limit(env, yb1, cb[4], side_sx, ax_b)))
        pts_out = ((xa0, ya0, ca[4]), (xb0, yb0, cb[4]), (xb1, yb1, cb[4]), (xa1, ya1, ca[4]))
        out_tris = mesh.add_quad(pts_out, UV_INNER_WING, SKY_INNER_WING, (side_sx, 0.0, 0.0), is_outward_wall=True)
        # Explicit inward-facing bay apron wall for open-bonnet views (D3DCULL_CW single-sided),
        # coupled to its outward twin so an inward face never floats after its outward wall is culled.
        pts_in = ((xa0, ya0, ca[4]), (xa1, ya1, ca[4]), (xb1, yb1, cb[4]), (xb0, yb0, cb[4]))
        in_tris = mesh.add_quad(pts_in, UV_INNER_WING, SKY_INNER_WING, (-side_sx, 0.0, 0.0))
        if out_tris:
            for ti in in_tris:
                mesh.underbody_of[ti] = out_tris


def _emit_front_walls(
    env: CoreEnvelope,
    mesh: _MeshAccum,
    grid_rows: list,
    z_back: float,
    nz_segs: int,
    n_cols: int,
    *,
    fine: bool,
    iz_cowl: int | None = None,
) -> None:
    n_v = 3 if fine else 2
    car_lo = _car_floor_lo(env)
    w_pos = _enclosed_front_wheel_on_side(env, +1.0)
    w_neg = _enclosed_front_wheel_on_side(env, -1.0)
    y_cowl_step = (env.ws_lo_y - MARGIN_TOP) if (env.ws_lo_y is not None and iz_cowl is not None) else None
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
            _emit_front_radiator_col(env, mesh, grid_rows[front_iz][ix], grid_rows[front_iz][ix + 1], z_back, n_v)
        fa, fb = grid_rows[0][ix], grid_rows[0][ix + 1]
        if fa is not None and fb is not None:
            mesh.add_quad(
                ((fa[0], fa[1], z_back), (fb[0], fb[1], z_back), (fb[0], fb[2], z_back), (fa[0], fa[2], z_back)),
                UV_FIREWALL,
                SKY_FIREWALL,
                (0.0, 0.0, 1.0),
            )
        if iz_cowl is not None and y_cowl_step is not None:
            ca_w, cb_w = grid_rows[iz_cowl][ix], grid_rows[iz_cowl][ix + 1]
            if ca_w is not None and cb_w is not None:
                z_ca, z_cb = ca_w[4], cb_w[4]
                y0_a, y0_b = max(ca_w[1], y_cowl_step), max(cb_w[1], y_cowl_step)
                y1_a, y1_b = ca_w[2], cb_w[2]
                yca_raw = env.y_ceil_raw.get(ca_w[0], z_ca)
                ycb_raw = env.y_ceil_raw.get(cb_w[0], z_cb)
                if math.isfinite(yca_raw):
                    y1_a = min(y1_a, yca_raw - MARGIN_TOP)
                if math.isfinite(ycb_raw):
                    y1_b = min(y1_b, ycb_raw - MARGIN_TOP)
                if y1_a > y0_a + 0.02 and y1_b > y0_b + 0.02:
                    mesh.add_quad(
                        ((ca_w[0], y0_a, z_ca), (cb_w[0], y0_b, z_cb), (cb_w[0], y1_b, z_cb), (ca_w[0], y1_a, z_ca)),
                        UV_FIREWALL,
                        SKY_FIREWALL,
                        (0.0, 0.0, 1.0),
                    )
    for iz in range(nz_segs):
        r0, r1 = grid_rows[iz], grid_rows[iz + 1]
        valid_cols = [ix for ix in range(n_cols) if r0[ix] is not None and r1[ix] is not None]
        if not valid_cols:
            continue
        valid_set = set(valid_cols)
        # Anchor vertical side aprons on the continuous longitudinal wheel-well/bay wall
        # (`ix = 2` at `-wr`, `ix = 6` at `+wl`) rather than flaring outboard into tapered
        # bumper/fender corners where crush clamping or lifted bumpers expose/kill upper strips.
        col_neg = 2 if 2 in valid_set else valid_cols[0]
        col_pos = 6 if 6 in valid_set else valid_cols[-1]
        for side_sx, col, w_info in ((-1.0, col_neg, w_neg), (+1.0, col_pos, w_pos)):
            _emit_front_side_apron_col(env, mesh, r0[col], r1[col], side_sx, n_v, car_lo, w_info)


def _build_front_core(env: CoreEnvelope, *, fine: bool) -> _MeshAccum:
    mesh = _MeshAccum()
    z_back, z_front_max, x_well = _front_column_params(env)
    if z_front_max - z_back < 0.12:
        return mesh
    nz_segs = 10 if fine else 8
    n_cols = 9
    grid_rows, iz_cowl = _sample_front_grid_rows(env, z_back, z_front_max, x_well, nz_segs, fine=fine)
    _emit_front_deck_and_underbody(env, mesh, grid_rows, x_well, env.engine, nz_segs, n_cols)
    _emit_front_walls(env, mesh, grid_rows, z_back, nz_segs, n_cols, fine=fine, iz_cowl=iz_cowl)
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
    y_floor_min = _car_floor_lo(env)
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
        if w.is_front and env.ws_lo_y is not None and z < env.z_front_firewall_cowl - 1e-6:
            y = min(y, env.ws_lo_y - MARGIN_TOP)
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
            cap_y0, cap_y1 = y0 + off_y, y1 + off_y
            cap_z0, cap_z1 = z0 + off_z, z1 + off_z
            if env.ws_lo_y is not None:
                y_ws_cap = env.ws_lo_y - MARGIN_TOP
                if cap_z0 < env.z_front_firewall_cowl - 1e-6:
                    cap_y0 = min(cap_y0, y_ws_cap)
                if cap_z1 < env.z_front_firewall_cowl - 1e-6:
                    cap_y1 = min(cap_y1, y_ws_cap)
            yc_cap = env.y_ceil.get(0.5 * (xin0 + xout0), 0.5 * (z0 + z1))
            if (
                math.isfinite(yc_cap)
                and max(cap_y0, cap_y1) <= yc_cap - MARGIN_TOP
                and min(math.hypot(cap_y0 - w.hy, cap_z0 - w.hz), math.hypot(cap_y1 - w.hy, cap_z1 - w.hz))
                >= tyre_min_r
            ):
                mesh.add_quad(
                    (
                        (xin0, cap_y0, cap_z0),
                        (xin1, cap_y1, cap_z1),
                        (xout1, cap_y1, cap_z1),
                        (xout0, cap_y0, cap_z0),
                    ),
                    UV_INNER_WING,
                    SKY_INNER_WING,
                    (0.0, math.sin(th_m), math.cos(th_m)),
                    is_arch=False,
                    uv_coords=((u0, 0.0), (u1, 0.0), (u1, 1.0), (u0, 1.0)),
                )
    hub_y_c = max(_car_floor_lo(env), w.hy)
    hub_z_c = _clamp(w.hz, float(env.box.lo[2]) + MARGIN_NOSE, float(env.box.hi[2]) - MARGIN_NOSE)
    wall_nrm = (sx, 0.0, 0.0)
    # Dark wheel-house UV_SUBFRAME + SKY_ARCH_LINER (0.18) matching Forza's dark wheel well.
    u0, u1, v0, v1 = _inset_rect(UV_SUBFRAME)
    c_idx = mesh.add_vert(
        (sx * x_in_abs, hub_y_c, hub_z_c), wall_nrm, (0.5 * (u0 + u1), 0.5 * (v0 + v1)), SKY_ARCH_LINER
    )
    ring_idx = [
        mesh.add_vert(
            (xin, y, z),
            wall_nrm,
            (
                u0 + _clamp(0.5 + 0.5 * math.cos(th), 0.0, 1.0) * (u1 - u0),
                v0 + _clamp(0.5 + 0.5 * math.sin(th), 0.0, 1.0) * (v1 - v0),
            ),
            SKY_ARCH_LINER,
        )
        for th, z, y, xin, _ in arc
    ]
    for k in range(n_seg):
        mesh.add_tri(c_idx, ring_idx[k], ring_idx[k + 1], wall_nrm, is_arch=True, is_outward_wall=True)
    # Extend the flat inboard wheel-house backing wall down to y_floor + MARGIN_BOT so the lower
    # wheel opening below hub height is closed from the side without peeking below the sill.
    car_lo = _car_floor_lo(env)
    xin = sx * x_in_abs
    z_f, y_f = arc[0][1], arc[0][2]
    z_r, y_r = arc[-1][1], arc[-1][2]
    y_lo_f = min(y_f, _floor_y_at_well(env, xin, z_f, hub_y_c, car_lo))
    y_lo_m = min(hub_y_c, _floor_y_at_well(env, xin, hub_z_c, hub_y_c, car_lo))
    y_lo_r = min(y_r, _floor_y_at_well(env, xin, z_r, hub_y_c, car_lo))
    z_f_lo = min(z_f, _front_z_limit(env, xin, y_lo_f, z_f)) if w.is_front else z_f
    z_r_lo = max(z_r, _rear_z_limit(env, xin, y_lo_r, z_r)) if not w.is_front else z_r
    if max(hub_y_c - y_lo_m, y_f - y_lo_f) > 0.015 and z_f_lo > hub_z_c + 0.02:
        mesh.add_quad(
            ((xin, y_lo_m, hub_z_c), (xin, y_lo_f, z_f_lo), (xin, y_f, z_f), (xin, hub_y_c, hub_z_c)),
            UV_SUBFRAME,
            SKY_ARCH_LINER,
            wall_nrm,
            is_arch=True,
            is_outward_wall=True,
        )
    if max(hub_y_c - y_lo_m, y_r - y_lo_r) > 0.015 and z_r_lo < hub_z_c - 0.02:
        mesh.add_quad(
            ((xin, y_lo_r, z_r_lo), (xin, y_lo_m, hub_z_c), (xin, hub_y_c, hub_z_c), (xin, y_r, z_r)),
            UV_SUBFRAME,
            SKY_ARCH_LINER,
            wall_nrm,
            is_arch=True,
            is_outward_wall=True,
        )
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
            is_outward_wall=True,
        )
        if has_tc:
            # Explicit inward (+Z) rear wall inside an enclosed trunk cavity (D3DCULL_CW).
            mesh.add_quad(
                ((xa, y_bot, z_a), (xb, y_bot, z_b), (xb, y_cap, z_b_top), (xa, y_cap, z_a_top)),
                UV_TUB,
                SKY_REAR_WALL,
                (0.0, 0.0, 1.0),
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
        pts_w: list[tuple[float, float, float, float, bool] | None] = []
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
            has_tc = math.isfinite(tc_v) and tc_v > 0.5
            if not has_tc and env.bumper_r_hi_y is not None:
                y_cap = min(y_cap, env.bumper_r_hi_y - MARGIN_TOP)
            yf = env.y_floor.get(xk, z_use)
            yb = _exhaust_y_clearance(env, xk, z_use, max(y_lo_car, yf + MARGIN_BOT) if math.isfinite(yf) else y_lo_car)
            pts_w.append((xk, yb, y_cap, z_use, has_tc) if y_cap > yb + 0.03 else None)
        for k in range(nz_w):
            ca, cb = pts_w[k], pts_w[k + 1]
            if ca is not None and cb is not None:
                mesh.add_quad(
                    ((ca[0], ca[1], ca[3]), (cb[0], cb[1], cb[3]), (cb[0], cb[2], cb[3]), (ca[0], ca[2], ca[3])),
                    UV_INNER_WING,
                    SKY_REAR_WALL,
                    (side_sx, 0.0, 0.0),
                    is_outward_wall=True,
                )
                if ca[4] or cb[4]:
                    mesh.add_quad(
                        ((ca[0], ca[1], ca[3]), (ca[0], ca[2], ca[3]), (cb[0], cb[2], cb[3]), (cb[0], cb[1], cb[3])),
                        UV_TUB,
                        SKY_REAR_WALL,
                        (-side_sx, 0.0, 0.0),
                    )


def _build_rear_core(env: CoreEnvelope, *, fine: bool) -> _MeshAccum:
    mesh = _MeshAccum()
    z_front = env.z_rear_bulkhead
    z_rear_min = float(env.box.lo[2]) + MARGIN_NOSE
    if z_front - z_rear_min < 0.12:
        return mesh
    half_w = 0.5 * float(env.box.size[0])
    y_lo_car = _car_floor_lo(env)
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
            y_floor_boot = y_bot
            row.append((x, y_bot, y_top, y_floor_boot, z_use))
        rows.append(row)

    for iz in range(nz_b):
        r0, r1 = rows[iz], rows[iz + 1]
        for ix in range(nx_b):
            c00, c10, c11, c01 = r0[ix], r0[ix + 1], r1[ix + 1], r1[ix]
            if c00 is None or c10 is None or c11 is None or c01 is None:
                continue
            b_deck = mesh.add_quad(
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
            _emit_underbody_quad(mesh, c00, c10, c11, c01, b_deck)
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
    """31-direction upper-hemisphere + dual low-elevation horizon camera dome.

    Covers every intact viewing elevation (`render_compare` + DSF chase/overhead cameras):
    - `el = 2 deg` x 8 azimuths (0, 45, ..., 315 deg — lower grilles, diffusers, splitters)
    - `el = 8 deg` x 8 azimuths (0, 45, ..., 315 deg — front/rear/side/3q cameras)
    - `el = 20 deg` x 6 azimuths (interleaved 30 deg offset)
    - `el = 45 deg` x 4 azimuths (0, 90, 180, 270 deg)
    - `el = 70 deg` x 4 azimuths (0, 90, 180, 270 deg — steep top-down / open-cockpit views)
    - `el = 90 deg` x 1 (zenith)
    """
    dirs: list[tuple[float, float, float]] = []
    for el_deg, count, phase_deg in ((2.0, 8, 0.0), (8.0, 8, 0.0), (20.0, 6, 30.0), (45.0, 4, 0.0), (70.0, 4, 0.0)):
        el = math.radians(el_deg)
        ce, se = math.cos(el), math.sin(el)
        for k in range(count):
            az = math.radians(phase_deg) + 2.0 * math.pi * k / count
            dirs.append((ce * math.cos(az), se, ce * math.sin(az)))
    dirs.append((0.0, 1.0, 0.0))
    return np.asarray(dirs, dtype=np.float64)


def _ray_view_step_single_sided(
    origins: np.ndarray,
    tri_idx: np.ndarray,
    nrms: np.ndarray,
    d: np.ndarray,
    occ_verts: np.ndarray,
    best_miss: np.ndarray,
) -> None:
    """Exact 2D-grid-accelerated single-sided (`D3DCULL_CW`) ray occlusion along one direction `d`.

    In the right-handed orthonormal basis `[u, d x u, d]`, `det = e1u * e2v - e1v * e2u` equals
    `dot(cross(e1, e2), d) = dot(n_occ, d)`. Requiring `det > 1e-12` matches DSF `D3DCULL_CW`:
    an occluder triangle blocks a viewing ray from `+d` only when its front face faces `+d`.
    """
    dots = nrms @ d
    p_ids = np.flatnonzero((dots > 1e-3)[tri_idx])
    if not len(p_ids):
        return
    ref = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.99 else np.array([0.0, 0.0, 1.0])
    u = np.cross(ref, d)
    u /= np.linalg.norm(u)
    basis = np.column_stack((u, np.cross(d, u), d))
    pp = origins[p_ids] @ basis
    pu, pv, pd = pp[:, 0], pp[:, 1], pp[:, 2]
    tp = (occ_verts @ basis).reshape(-1, 3, 3)
    tu, tv, td = tp[:, :, 0], tp[:, :, 1], tp[:, :, 2]
    tu_min, tu_max = tu.min(1), tu.max(1)
    tv_min, tv_max = tv.min(1), tv.max(1)
    om = (
        (tu_max >= pu.min())
        & (tu_min <= pu.max())
        & (tv_max >= pv.min())
        & (tv_min <= pv.max())
        & (td.max(1) > pd.min() + exposed.RAY_EPS)
    )
    oidx = np.flatnonzero(om)
    if not len(oidx):
        t_ids = tri_idx[p_ids]
        np.maximum.at(best_miss, t_ids, dots[t_ids])
        return
    tu, tv, td = tu[oidx], tv[oidx], td[oidx]
    e1u, e1v = tu[:, 1] - tu[:, 0], tv[:, 1] - tv[:, 0]
    e2u, e2v = tu[:, 2] - tu[:, 0], tv[:, 2] - tv[:, 0]
    det = e1u * e2v - e1v * e2u
    # Strictly front-facing occluders only (D3DCULL_CW: dot(n_occ, d) > 0).
    valid = det > 1e-12
    if not valid.any():
        t_ids = tri_idx[p_ids]
        np.maximum.at(best_miss, t_ids, dots[t_ids])
        return
    inv_det = np.where(valid, 1.0 / np.where(valid, det, 1.0), 0.0)
    p_cell, cell_tris = exposed._ray_cell_grid(pu, pv, tu_min[oidx], tu_max[oidx], tv_min[oidx], tv_max[oidx], valid)
    for ck, loc_list in p_cell.items():
        lp = np.array(loc_list, dtype=np.int64)
        t_ids = tri_idx[p_ids[lp]]
        tlist = cell_tris.get(ck)
        if not tlist:
            np.maximum.at(best_miss, t_ids, dots[t_ids])
            continue
        tarr = np.array(tlist, dtype=np.int64)
        ru = pu[lp][:, None] - tu[tarr, 0][None, :]
        rv = pv[lp][:, None] - tv[tarr, 0][None, :]
        b1 = (ru * e2v[tarr][None, :] - rv * e2u[tarr][None, :]) * inv_det[tarr][None, :]
        b2 = (e1u[tarr][None, :] * rv - e1v[tarr][None, :] * ru) * inv_det[tarr][None, :]
        inside = (b1 >= -1e-6) & (b2 >= -1e-6) & (b1 + b2 <= 1.0 + 1e-6)
        hit_d = (
            td[tarr, 0][None, :] + b1 * (td[tarr, 1] - td[tarr, 0])[None, :] + b2 * (td[tarr, 2] - td[tarr, 0])[None, :]
        )
        blocked = (inside & (hit_d > pd[lp][:, None] + exposed.RAY_EPS)).any(axis=1)
        if (~blocked).any():
            mt = t_ids[~blocked]
            np.maximum.at(best_miss, mt, dots[mt])


_DENSE_PROBES_W = np.array(
    [
        [1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0],
        [0.50, 0.50, 0.00],
        [0.00, 0.50, 0.50],
        [0.50, 0.00, 0.50],
        [0.94, 0.03, 0.03],
        [0.03, 0.94, 0.03],
        [0.03, 0.03, 0.94],
        [0.60, 0.20, 0.20],
        [0.20, 0.60, 0.20],
        [0.20, 0.20, 0.60],
    ],
    dtype=np.float64,
)


def _dense_tri_probes(tris: np.ndarray) -> np.ndarray:
    """10 barycentric interior, edge-midpoint, and near-vertex probes per triangle `(T, 10, 3)`."""
    return np.einsum("pj,tjk->tpk", _DENSE_PROBES_W, tris)


def _ray_hits_bvh_single_sided(
    packed: np.ndarray,
    directions: np.ndarray,
    bvh_occ,
    extra_occ: np.ndarray | None,
    *,
    dense_probes: bool = False,
) -> np.ndarray | None:
    """Query single-sided (`D3DCULL_CW`) occluder hits via native `BodySkyBvh`."""
    from dsfforza import _accel

    n_c = len(packed)
    raw_miss = np.zeros(n_c, dtype=np.float64)
    nrms, ok = _tri_normals(packed)
    dots = nrms @ directions.T
    front_ti, front_di = np.nonzero((dots > 1e-3) & ok[:, None])
    if not len(front_ti):
        return raw_miss
    probes = _dense_tri_probes(packed) if dense_probes else exposed._ray_probes(packed)
    n_p = probes.shape[1]
    ray_orig = probes[front_ti].reshape(-1, 3)
    ray_dir = np.repeat(directions[front_di], n_p, axis=0)
    hits = bvh_occ.ray_hits(ray_orig, ray_dir, t_min=exposed.RAY_EPS, two_sided=False)
    if hits is None:
        return None
    if extra_occ is not None and len(extra_occ) and (~hits).any():
        miss_idx = np.flatnonzero(~hits)
        bvh_ex = _accel.body_sky_bvh_create(extra_occ[:, [0, 2, 1]])
        if bvh_ex is None:
            return None
        try:
            ex_hits = bvh_ex.ray_hits(ray_orig[miss_idx], ray_dir[miss_idx], t_min=exposed.RAY_EPS, two_sided=False)
        finally:
            bvh_ex.close()
        if ex_hits is None:
            return None
        hits[miss_idx] = ex_hits
    any_miss = (~hits.reshape(-1, n_p)).any(axis=1)
    if any_miss.any():
        m_ti = front_ti[any_miss]
        m_di = front_di[any_miss]
        np.maximum.at(raw_miss, m_ti, dots[m_ti, m_di])
    return raw_miss


def _pack_ray_candidates(
    cand_tris: np.ndarray, *, double_sided: bool, check_corners: bool
) -> tuple[np.ndarray, np.ndarray]:
    n_orig = len(cand_tris)
    chunks = [cand_tris]
    owner = [np.arange(n_orig, dtype=np.int64)]
    if check_corners:
        e01 = cand_tris[:, 1] - cand_tris[:, 0]
        e12 = cand_tris[:, 2] - cand_tris[:, 1]
        e20 = cand_tris[:, 0] - cand_tris[:, 2]
        l2 = np.maximum(np.maximum((e01 * e01).sum(axis=1), (e12 * e12).sum(axis=1)), (e20 * e20).sum(axis=1))
        long_idx = np.flatnonzero(l2 > 0.14 * 0.14)
        if len(long_idx):
            lt = cand_tris[long_idx]
            v0, v1, v2 = lt[:, 0], lt[:, 1], lt[:, 2]
            chunks.append(np.stack((v0, 0.92 * v0 + 0.08 * v1, 0.92 * v0 + 0.08 * v2), axis=1))
            chunks.append(np.stack((v1, 0.92 * v1 + 0.08 * v2, 0.92 * v1 + 0.08 * v0), axis=1))
            chunks.append(np.stack((v2, 0.92 * v2 + 0.08 * v0, 0.92 * v2 + 0.08 * v1), axis=1))
            owner.extend((long_idx, long_idx, long_idx))
    if double_sided:
        chunks = chunks + [c[:, [0, 2, 1]] for c in chunks]
        owner = owner + list(owner)
    packed = chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)
    owner_idx = owner[0] if len(owner) == 1 else np.concatenate(owner, axis=0)
    return packed, owner_idx


def _ray_visibility_hits(
    cand_tris: np.ndarray,
    occ_tris: np.ndarray,
    directions: np.ndarray,
    *,
    double_sided: bool = False,
    check_corners: bool = False,
    bvh_occ=None,
    extra_occ: np.ndarray | None = None,
    dense_probes: bool = False,
) -> np.ndarray:
    """Return per-triangle `best_miss` (> 0 iff any ray in `directions` sees the triangle unoccluded).

    Both candidates and occluders follow DSF's `D3DCULL_CW` single-sided culling: an occluder
    triangle blocks a viewing ray from `+d` only when its front face faces `+d` (`dot(n_occ, d) > 0`).
    """
    n_orig = len(cand_tris)
    if not n_orig:
        return np.zeros(0, dtype=np.float64)
    packed, owner_idx = _pack_ray_candidates(cand_tris, double_sided=double_sided, check_corners=check_corners)

    raw_miss: np.ndarray | None = None
    if bvh_occ is not None:
        raw_miss = _ray_hits_bvh_single_sided(packed, directions, bvh_occ, extra_occ, dense_probes=dense_probes)
    else:
        from dsfforza import _accel

        # Reversing winding flips n_bvh = -n_occ so BodySkyBvh's two_sided=False
        # condition det = -dot(d, n_bvh) > 1e-12 tests dot(d, n_occ) > 1e-12.
        bvh_tmp = _accel.body_sky_bvh_create(occ_tris[:, [0, 2, 1]]) if len(occ_tris) else None
        if bvh_tmp is not None:
            try:
                raw_miss = _ray_hits_bvh_single_sided(packed, directions, bvh_tmp, extra_occ, dense_probes=dense_probes)
            finally:
                bvh_tmp.close()

    if raw_miss is None:
        n_c = len(packed)
        raw_miss = np.zeros(n_c, dtype=np.float64)
        occ_all = (
            np.concatenate((occ_tris, extra_occ), axis=0) if (extra_occ is not None and len(extra_occ)) else occ_tris
        )
        occ_verts = np.ascontiguousarray(occ_all.reshape(-1, 3), dtype=np.float64)
        nrms, _ = _tri_normals(packed)
        probes = _dense_tri_probes(packed) if dense_probes else exposed._ray_probes(packed)
        n_p = probes.shape[1]
        origins = probes.reshape(-1, 3)
        tri_idx = np.repeat(np.arange(n_c, dtype=np.int64), n_p)
        for d in directions:
            _ray_view_step_single_sided(origins, tri_idx, nrms, d, occ_verts, raw_miss)

    out = np.zeros(n_orig, dtype=np.float64)
    np.maximum.at(out, owner_idx, raw_miss)
    return out


def _compact_mesh(mesh: _MeshAccum, dropped: set[int]) -> _MeshAccum:
    if not dropped:
        return mesh
    drop_set = set(dropped)
    for ui, parents in mesh.underbody_of.items():
        if all(pi in drop_set for pi in parents):
            drop_set.add(ui)
    out = _MeshAccum()
    v_remap: dict[int, int] = {}
    t_remap: dict[int, int] = {}
    for ti, (tri, arch, ow) in enumerate(zip(mesh.tris, mesh.is_arch, mesh.is_outward_wall, strict=True)):
        if ti in drop_set:
            continue
        new_t = []
        for vi in tri:
            nv = v_remap.get(vi)
            if nv is None:
                nv = out.add_vert(mesh.pos[vi], mesh.nrm[vi], mesh.uv0[vi], mesh.sky[vi])
                v_remap[vi] = nv
            new_t.append(nv)
        t_remap[ti] = len(out.tris)
        out.tris.append((new_t[0], new_t[1], new_t[2]))
        out.is_arch.append(arch)
        out.is_outward_wall.append(ow)
    for old_ui, old_parents in mesh.underbody_of.items():
        new_ui = t_remap.get(old_ui)
        if new_ui is None:
            continue
        new_parents = tuple(t_remap[p] for p in old_parents if p in t_remap)
        if new_parents:
            out.underbody_of[new_ui] = new_parents
    return out


def _mesh_tri_groups(meshes: list[_MeshAccum]):
    """Split each mesh's tris into Step-1 `is_arch` faces and Step-2 non-arch faces."""
    arch_chunks, arch_own = [], []
    nonarch_chunks, nonarch_own = [], []
    pos_cache: list[np.ndarray | None] = []
    tri_cache: list[np.ndarray | None] = []
    for mi, m in enumerate(meshes):
        if not m.tris:
            pos_cache.append(None)
            tri_cache.append(None)
            continue
        pos_arr = np.asarray(m.pos, dtype=np.float64)
        tris_arr = np.asarray(m.tris, dtype=np.int64)
        pos_cache.append(pos_arr)
        tri_cache.append(tris_arr)
        a_i = [ti for ti, arch in enumerate(m.is_arch) if arch]
        na_i = [ti for ti, arch in enumerate(m.is_arch) if not arch]
        if a_i:
            arch_chunks.append(pos_arr[tris_arr[a_i]])
            arch_own.extend((mi, ti) for ti in a_i)
        if na_i:
            nonarch_chunks.append(pos_arr[tris_arr[na_i]])
            nonarch_own.extend((mi, ti) for ti in na_i)
    return arch_chunks, arch_own, nonarch_chunks, nonarch_own, pos_cache, tri_cache


def _collect_surviving_arches(
    meshes: list[_MeshAccum],
    pos_c: list[np.ndarray | None],
    tri_c: list[np.ndarray | None],
    dropped_by_mesh: list[set[int]],
) -> np.ndarray | None:
    parts: list[np.ndarray] = []
    for mi, m in enumerate(meshes):
        pos_m, tri_m = pos_c[mi], tri_c[mi]
        if pos_m is None or tri_m is None:
            continue
        drop_m = dropped_by_mesh[mi]
        keep_a = [ti for ti, arch in enumerate(m.is_arch) if arch and ti not in drop_m]
        if keep_a:
            parts.append(pos_m[tri_m[keep_a]])
    return _concat_tris(parts) if parts else None


def _batch_filter_meshes(meshes: list[_MeshAccum], occ_tris: np.ndarray, *, bvh_occ=None) -> list[_MeshAccum]:
    """Filter single-LOD `_MeshAccum`s in two single-sided (`D3DCULL_CW`) ray passes.

    Step 1 filters wheel-well arch liners & inboard wheel-house walls (`is_arch`) against
    `occ_tris` on straight front/rear & steep overhead rays (`|d_x| < 0.15`).
    Step 2 filters all remaining non-arch walls, firewall, physical floor, and upper-tray
    fallback triangles against `occ_tris U keep_arch` (only surviving arches from this LOD)
    across all 31 intact directions, then keeps each fallback triangle only if its primary
    floor triangle was culled, and drops any underbody triangle whose parent(s) were culled.
    """
    if not len(occ_tris) or not any(m.tris for m in meshes):
        return meshes
    from dsfforza import _accel

    all_dirs = _intact_ray_directions()
    non_side_dirs = all_dirs[(np.abs(all_dirs[:, 0]) < 0.15) | (all_dirs[:, 1] > 0.85)]
    arch_chunks, arch_own, na_chunks, na_own, pos_c, tri_c = _mesh_tri_groups(meshes)
    dropped_by_mesh: list[set[int]] = [set() for _ in meshes]

    owns_bvh = bvh_occ is None
    if owns_bvh:
        bvh_occ = _accel.body_sky_bvh_create(occ_tris[:, [0, 2, 1]])
    try:
        if arch_chunks and len(non_side_dirs):
            packed_a = arch_chunks[0] if len(arch_chunks) == 1 else np.concatenate(arch_chunks, axis=0)
            hits_a = _ray_visibility_hits(
                packed_a,
                occ_tris,
                non_side_dirs,
                double_sided=False,
                check_corners=True,
                bvh_occ=bvh_occ,
                dense_probes=True,
            )
            for idx in np.flatnonzero(hits_a > 0.0).tolist():
                mi, ti = arch_own[idx]
                dropped_by_mesh[mi].add(ti)

        if na_chunks:
            extra_occ = _collect_surviving_arches(meshes, pos_c, tri_c, dropped_by_mesh)
            packed_na = na_chunks[0] if len(na_chunks) == 1 else np.concatenate(na_chunks, axis=0)
            hits_na = _ray_visibility_hits(
                packed_na,
                occ_tris,
                all_dirs,
                double_sided=False,
                check_corners=True,
                bvh_occ=bvh_occ,
                extra_occ=extra_occ,
                dense_probes=True,
            )
            for idx in np.flatnonzero(hits_na > 0.0).tolist():
                mi, ti = na_own[idx]
                dropped_by_mesh[mi].add(ti)
    finally:
        if owns_bvh and bvh_occ is not None:
            bvh_occ.close()

    for m, drop_m in zip(meshes, dropped_by_mesh, strict=True):
        for fi, priors in m.fallback_of.items():
            if any(pi not in drop_m for pi in priors):
                drop_m.add(fi)
        for ui, parents in m.underbody_of.items():
            if all(pi in drop_m for pi in parents):
                drop_m.add(ui)
    return [_compact_mesh(m, d) for m, d in zip(meshes, dropped_by_mesh, strict=True)]


def _filter_visible_tris(mesh: _MeshAccum, occ_tris: np.ndarray) -> _MeshAccum:
    """Drop single-sided (`D3DCULL_CW`) tub triangles visible from outside the intact car
    (including near-vertex corners), and arch triangles visible from steep top-down or
    straight front/rear angles, ensuring 0 unintended intact exterior leaks."""
    return _batch_filter_meshes([mesh], occ_tris)[0]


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
        _, first_i, inv = np.unique(rc, return_index=True, return_inverse=True)
        d_u = dmg._disp_array(damage_field, pr, pts_p[first_i], rc[first_i])
        disp.reshape(n_t, 3, 3)[t_arr] = d_u[inv].reshape(len(t_arr), 3, 3)
    return disp.reshape(n_t, 3, 3)


_DENSE_N = 101
_DENSE_FRACS = np.linspace(0.0, 1.0, _DENSE_N, dtype=np.float64)
_DENSE_POS_FRACS = _DENSE_FRACS[1:]
# 201 evaluation fractions = all 101 integer slices (0.00..1.00) + all 100 half-step midpoints
# (0.005, 0.015, ..., 0.995), queried against bracket-tightened adjacent slices [floor, ceil].
_DENSE_EVAL_N = 2 * _DENSE_N - 1
_DENSE_EVAL_FRACS = np.linspace(0.0, 1.0, _DENSE_EVAL_N, dtype=np.float64)
_DENSE_EVAL_POS_FRACS = _DENSE_EVAL_FRACS[1:]
_DENSE_EVAL_LO = np.arange(_DENSE_EVAL_N, dtype=np.int64) // 2
_DENSE_EVAL_HI = (np.arange(_DENSE_EVAL_N, dtype=np.int64) + 1) // 2


def _interp_grid(g0: Grid2D, g1: Grid2D, frac: float) -> Grid2D:
    """Linearly interpolate finite cells between `f=0` and `f=1` grids (crush is linear in `f`)."""
    fin0 = np.isfinite(g0.data)
    fin1 = np.isfinite(g1.data)
    data = np.where(fin0 & fin1, (1.0 - frac) * g0.data + frac * g1.data, np.where(fin1, g1.data, g0.data))
    return Grid2D(g0.o0, g0.o1, g0.cell, g0.n0, g0.n1, data)


def _fill_vacated_arr(g0: np.ndarray, g1: np.ndarray) -> np.ndarray:
    """Carry finite `f = 0` bounds forward into cells vacated (`±inf`) at `f > 0`."""
    return np.where(np.isfinite(g1), g1, g0)


def _tighter_upper(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Cell-wise tighter upper bound (`min` where both finite, else whichever is finite)."""
    fa, fb = np.isfinite(a), np.isfinite(b)
    return np.where(fa & fb, np.minimum(a, b), np.where(fa, a, b))


def _tighter_lower(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Cell-wise tighter lower bound (`max` where both finite, else whichever is finite)."""
    fa, fb = np.isfinite(a), np.isfinite(b)
    return np.where(fa & fb, np.maximum(a, b), np.where(fa, a, b))


def _sample_lamp_points_and_disp(tris: np.ndarray, disp_tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pre-sample lamp triangles and their linearly interpolated `f = 1` displacements once."""
    if not len(tris):
        empty = np.empty((0, 3), dtype=np.float64)
        return empty, empty
    p0 = _fast_sample_tris(tris, GRID_CELL)
    p1 = _fast_sample_tris(tris + disp_tris, GRID_CELL)
    if len(p0) == len(p1):
        return p0, p1 - p0
    # Fallback when crushed edge lengths cross a sampling tier boundary: sample vertices + centroids.
    c0 = tris.mean(axis=1, keepdims=True)
    c1 = (tris + disp_tris).mean(axis=1, keepdims=True)
    s0 = np.concatenate((tris, c0), axis=1).reshape(-1, 3)
    s1 = np.concatenate((tris + disp_tris, c1), axis=1).reshape(-1, 3)
    return s0, s1 - s0


def _rasterize_crushed_frame(
    c_pts: np.ndarray,
    m_zf0: np.ndarray,
    m_zr0: np.ndarray,
    m_xp0: np.ndarray,
    m_xn0: np.ndarray,
    lf_pts: np.ndarray,
    lr_pts: np.ndarray,
    env: CoreEnvelope,
    bounds: tuple[tuple[float, int], tuple[float, int], tuple[float, int]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Rasterize one crushed fraction into raw `(y_ceil, z_front, z_rear, x_pos, x_neg)` arrays."""
    (ox, nx), (oy, ny), (oz, nz) = bounds
    y_ceil = _erode_ceil(_rasterize_max(c_pts, 0, 2, 1, ox, nx, oz, nz)).data
    z_f = _rasterize_min(c_pts[(c_pts[:, 2] >= env.z_nose_cut) & m_zf0], 0, 1, 2, ox, nx, oy, ny).data
    if len(lf_pts):
        lf_g = _rasterize_min(lf_pts, 0, 1, 2, ox, nx, oy, ny).data
        lf_ok = np.isfinite(lf_g)
        z_f[lf_ok] = np.minimum(z_f[lf_ok], lf_g[lf_ok] - MARGIN_LAMP)
    z_r = _rasterize_max(c_pts[(c_pts[:, 2] <= env.z_tail_cut) & m_zr0], 0, 1, 2, ox, nx, oy, ny).data
    if len(lr_pts):
        lr_g = _rasterize_max(lr_pts, 0, 1, 2, ox, nx, oy, ny).data
        lr_ok = np.isfinite(lr_g)
        z_r[lr_ok] = np.maximum(z_r[lr_ok], lr_g[lr_ok] + MARGIN_LAMP)
    x_p = _rasterize_max(c_pts[(c_pts[:, 0] > 0.0) & m_xp0], 1, 2, 0, oy, ny, oz, nz).data
    x_n = _rasterize_min(c_pts[(c_pts[:, 0] < 0.0) & m_xn0], 1, 2, 0, oy, ny, oz, nz).data
    return y_ceil, z_f, z_r, x_p, x_n


def _end_zone_outer_slice(env: CoreEnvelope):
    """Return `(outer_tris, outer_pairs, outer_roles)` restricted to front/rear crush end zones."""
    o_tris = env.outer_tris
    if not len(o_tris):
        return o_tris, env.outer_pairs, env.outer_roles
    front_z_cut = min((env.z_front_firewall, *(w.hz - w.radius - 0.15 for w in env.wheels if w.is_front))) - 0.50
    rear_z_cut = max((env.z_rear_bulkhead, *(w.hz + w.radius + 0.15 for w in env.wheels if not w.is_front))) + 0.50
    if front_z_cut <= rear_z_cut:
        return o_tris, env.outer_pairs, env.outer_roles
    m_end = (o_tris[:, :, 2].max(axis=1) >= front_z_cut) | (o_tris[:, :, 2].min(axis=1) <= rear_z_cut)
    if m_end.all():
        return o_tris, env.outer_pairs, env.outer_roles
    idx = np.flatnonzero(m_end)
    pairs = [env.outer_pairs[i] for i in idx.tolist()] if env.outer_pairs else []
    return o_tris[idx], pairs, env.outer_roles[idx]


def _pts_disp_full(
    dmg,
    damage_field,
    pts: np.ndarray,
    pairs: list[tuple[int, int]],
    roles: np.ndarray,
) -> np.ndarray:
    """Return full (`f = 1`) crush displacements `(N, 3)` for deduplicated sample points."""
    if not len(pts):
        return np.empty((0, 3), dtype=np.float64)
    if getattr(dmg, "_host_free_mesh", False):
        s12, _ = mesh_fields.synthesize_crush(
            pts,
            None,
            roles,
            dmg.forza_box,
            panel_boxes=getattr(dmg, "_hf_panel_boxes", None),
        )
        return s12 - pts
    disp = np.zeros_like(pts)
    by_pair: dict[tuple[int, int], list[int]] = defaultdict(list)
    for pi, pr in enumerate(pairs):
        by_pair[pr].append(pi)
    for pr, pidxs in by_pair.items():
        p_arr = np.asarray(pidxs, dtype=np.int64)
        pts_p = pts[p_arr]
        raw_v = np.clip(np.rint(pts_p * POSITION_UNITS), -32768.0, 32767.0).astype(np.int16)
        rc = _pack_raw_codes(raw_v)
        disp[p_arr] = dmg._disp_array(damage_field, pr, pts_p, rc)
    return disp


def _get_crushed_samples_and_disps(dmg, damage_field, env: CoreEnvelope):
    """Return cached `(pts0, nrm0, roles0, d_pts, lf_pts0, d_lf, lr_pts0, d_lr)` for `damage_field`."""
    is_hf = isinstance(getattr(dmg, "_host_free_mesh", False), bool) and dmg._host_free_mesh
    field_key = 0 if is_hf else id(damage_field)
    hit = env.crushed_disp_cache.get(field_key)
    if hit is not None:
        return hit
    ez = env.crush_ez_samples
    if ez is not None:
        pts0, nrm0, roles0, pairs0 = ez
        d_pts = _pts_disp_full(dmg, damage_field, pts0, pairs0, roles0)
    else:
        end_tris, end_pairs, end_roles = _end_zone_outer_slice(env)
        o_nrm, _ = _tri_normals(end_tris)
        pts0, nrm0, tidx = _fast_sample_tris(end_tris, GRID_CELL, o_nrm, return_tidx=True)
        roles0 = end_roles[tidx] if len(tidx) else np.empty(0, dtype=np.int32)
        pairs0 = [end_pairs[int(i)] for i in tidx.tolist()] if end_pairs else []
        d_pts = _pts_disp_full(dmg, damage_field, pts0, pairs0, roles0)
    d_lf_t = _tris_disp_full(dmg, damage_field, env.lamp_front_tris, env.lamp_front_pairs, env.lamp_front_roles)
    d_lr_t = _tris_disp_full(dmg, damage_field, env.lamp_rear_tris, env.lamp_rear_pairs, env.lamp_rear_roles)
    lf_pts0, d_lf = _sample_lamp_points_and_disp(env.lamp_front_tris, d_lf_t)
    lr_pts0, d_lr = _sample_lamp_points_and_disp(env.lamp_rear_tris, d_lr_t)
    out = (pts0, nrm0, roles0, d_pts, lf_pts0, d_lf, lr_pts0, d_lr)
    env.crushed_disp_cache[field_key] = out
    return out


def _dense_crushed_shells(dmg, damage_field, env: CoreEnvelope) -> _DenseCrushedGrids:
    """Build and cache 101-fraction conservative crushed outer-shell stacks (`f = 0.00..1.00`)."""
    is_hf = isinstance(getattr(dmg, "_host_free_mesh", False), bool) and dmg._host_free_mesh
    field_key = 0 if is_hf else id(damage_field)
    hit = env.dense_crushed_cache.get(field_key)
    if hit is not None:
        return hit
    pts0, nrm0, roles0, d_pts, lf0, d_lf, lr0, d_lr = _get_crushed_samples_and_disps(dmg, damage_field, env)
    bounds = _make_grid_bounds(env.box)
    (ox, nx), (oy, ny), (oz, nz) = bounds
    yc_s = np.empty((_DENSE_N, nx, nz), dtype=np.float64)
    zf_s = np.empty((_DENSE_N, nx, ny), dtype=np.float64)
    zr_s = np.empty((_DENSE_N, nx, ny), dtype=np.float64)
    xp_s = np.empty((_DENSE_N, ny, nz), dtype=np.float64)
    xn_s = np.empty((_DENSE_N, ny, nz), dtype=np.float64)
    yc0, zf0, zr0, xp0, xn0 = (
        env.y_ceil.data,
        env.z_front_inner.data,
        env.z_rear_inner.data,
        env.x_side_pos.data,
        env.x_side_neg.data,
    )
    yc_s[0], zf_s[0], zr_s[0], xp_s[0], xn_s[0] = yc0, zf0, zr0, xp0, xn0
    m_zf0 = (nrm0[:, 2] > 0.25) if len(nrm0) else np.zeros(0, dtype=bool)
    m_zr0 = (nrm0[:, 2] < -0.25) if len(nrm0) else np.zeros(0, dtype=bool)
    m_xp0 = (
        (nrm0[:, 0] > 0.25) & ~_inboard_wheelwell_side_mask(pts0, roles0, env.wheels, env.enclosed, +1.0)
        if len(nrm0)
        else np.zeros(0, dtype=bool)
    )
    m_xn0 = (
        (nrm0[:, 0] < -0.25) & ~_inboard_wheelwell_side_mask(pts0, roles0, env.wheels, env.enclosed, -1.0)
        if len(nrm0)
        else np.zeros(0, dtype=bool)
    )

    # First compute f = 1.0 with vacated cells carried forward from f = 0 (zero inf holes).
    r1 = _rasterize_crushed_frame(pts0 + d_pts, m_zf0, m_zr0, m_xp0, m_xn0, lf0 + d_lf, lr0 + d_lr, env, bounds)
    yc1 = _fill_vacated_arr(yc0, r1[0])
    zf1 = _fill_vacated_arr(zf0, r1[1])
    zr1 = _fill_vacated_arr(zr0, r1[2])
    xp1 = _fill_vacated_arr(xp0, r1[3])
    xn1 = _fill_vacated_arr(xn0, r1[4])
    yc_s[-1], zf_s[-1], zr_s[-1], xp_s[-1], xn_s[-1] = yc1, zf1, zr1, xp1, xn1

    f0_yc, f1_yc = np.isfinite(yc0), np.isfinite(yc1)
    f0_zf, f1_zf = np.isfinite(zf0), np.isfinite(zf1)
    f0_zr, f1_zr = np.isfinite(zr0), np.isfinite(zr1)
    f0_xp, f1_xp = np.isfinite(xp0), np.isfinite(xp1)
    f0_xn, f1_xn = np.isfinite(xn0), np.isfinite(xn1)
    for k in range(1, _DENSE_N - 1):
        frac = k / (_DENSE_N - 1)
        one_m = 1.0 - frac
        rk = _rasterize_crushed_frame(
            pts0 + frac * d_pts, m_zf0, m_zr0, m_xp0, m_xn0, lf0 + frac * d_lf, lr0 + frac * d_lr, env, bounds
        )
        i_yc = np.where(f0_yc & f1_yc, one_m * yc0 + frac * yc1, np.where(f1_yc, yc1, yc0))
        i_zf = np.where(f0_zf & f1_zf, one_m * zf0 + frac * zf1, np.where(f1_zf, zf1, zf0))
        i_zr = np.where(f0_zr & f1_zr, one_m * zr0 + frac * zr1, np.where(f1_zr, zr1, zr0))
        i_xp = np.where(f0_xp & f1_xp, one_m * xp0 + frac * xp1, np.where(f1_xp, xp1, xp0))
        i_xn = np.where(f0_xn & f1_xn, one_m * xn0 + frac * xn1, np.where(f1_xn, xn1, xn0))
        yc_s[k] = _tighter_upper(_fill_vacated_arr(yc0, rk[0]), i_yc)
        zf_s[k] = _tighter_upper(_fill_vacated_arr(zf0, rk[1]), i_zf)
        zr_s[k] = _tighter_lower(_fill_vacated_arr(zr0, rk[2]), i_zr)
        xp_s[k] = _tighter_upper(_fill_vacated_arr(xp0, rk[3]), i_xp)
        xn_s[k] = _tighter_lower(_fill_vacated_arr(xn0, rk[4]), i_xn)

    dense = _DenseCrushedGrids(ox, nx, oy, ny, oz, nz, yc_s, zf_s, zr_s, xp_s, xn_s)
    env.dense_crushed_cache[field_key] = dense
    return dense


def _dense_slice_to_grids(dense: _DenseCrushedGrids, k: int) -> CrushedShellGrids:
    return CrushedShellGrids(
        Grid2D(dense.ox, dense.oz, GRID_CELL, dense.nx, dense.nz, dense.y_ceil[k]),
        Grid2D(dense.ox, dense.oy, GRID_CELL, dense.nx, dense.ny, dense.z_front_inner[k]),
        Grid2D(dense.ox, dense.oy, GRID_CELL, dense.nx, dense.ny, dense.z_rear_inner[k]),
        Grid2D(dense.oy, dense.oz, GRID_CELL, dense.ny, dense.nz, dense.x_side_pos[k]),
        Grid2D(dense.oy, dense.oz, GRID_CELL, dense.ny, dense.nz, dense.x_side_neg[k]),
    )


def _crushed_shell_grids(dmg, damage_field, env: CoreEnvelope, frac: float) -> CrushedShellGrids:
    """Return conservative crushed outer-shell grids at `frac in [0, 1]` without `inf` holes."""
    is_hf = isinstance(getattr(dmg, "_host_free_mesh", False), bool) and dmg._host_free_mesh
    field_key = 0 if is_hf else id(damage_field)
    key = (field_key, frac)
    hit = env.crushed_cache.get(key)
    if hit is not None:
        return hit
    dense = _dense_crushed_shells(dmg, damage_field, env)
    idx_f = frac * (_DENSE_N - 1)
    k_round = int(round(idx_f))
    if 0 <= k_round < _DENSE_N and abs(idx_f - k_round) <= 1e-6:
        grids = _dense_slice_to_grids(dense, k_round)
    else:
        lo_k = max(0, min(_DENSE_N - 2, int(math.floor(idx_f))))
        hi_k = lo_k + 1
        a, b = _dense_slice_to_grids(dense, lo_k), _dense_slice_to_grids(dense, hi_k)
        grids = CrushedShellGrids(
            Grid2D(dense.ox, dense.oz, GRID_CELL, dense.nx, dense.nz, _tighter_upper(a.y_ceil.data, b.y_ceil.data)),
            Grid2D(
                dense.ox,
                dense.oy,
                GRID_CELL,
                dense.nx,
                dense.ny,
                _tighter_upper(a.z_front_inner.data, b.z_front_inner.data),
            ),
            Grid2D(
                dense.ox,
                dense.oy,
                GRID_CELL,
                dense.nx,
                dense.ny,
                _tighter_lower(a.z_rear_inner.data, b.z_rear_inner.data),
            ),
            Grid2D(
                dense.oy,
                dense.oz,
                GRID_CELL,
                dense.ny,
                dense.nz,
                _tighter_upper(a.x_side_pos.data, b.x_side_pos.data),
            ),
            Grid2D(
                dense.oy,
                dense.oz,
                GRID_CELL,
                dense.ny,
                dense.nz,
                _tighter_lower(a.x_side_neg.data, b.x_side_neg.data),
            ),
        )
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
    y_floor_min = _car_floor_lo(env)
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
            py_eff = np.maximum(p0_ref[:, 1], out[:, 1]) if p0_ref is not None else out[:, 1]
            z_fw_ref = _front_firewall_z_arr(env, py_eff)
            z_fw = np.minimum(p0_ref[:, 2], z_fw_ref) if p0_ref is not None else z_fw_ref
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


def _side_bounded_masks(env: CoreEnvelope, p0_safe: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    xp0 = env.x_side_pos.sample_arr(p0_safe[:, 1], p0_safe[:, 2])
    xn0 = env.x_side_neg.sample_arr(p0_safe[:, 1], p0_safe[:, 2])
    bounded_p = np.isfinite(xp0) & (p0_safe[:, 0] > 0.0) & (xp0 >= p0_safe[:, 0])
    bounded_n = np.isfinite(xn0) & (p0_safe[:, 0] < 0.0) & (xn0 <= p0_safe[:, 0])
    return bounded_p, bounded_n


def _validate_quantized_verts(
    env: CoreEnvelope,
    shells: list[tuple[float, CrushedShellGrids]],
    p0_q: np.ndarray,
    p1_q: np.ndarray,
    bounded_p: np.ndarray,
    bounded_n: np.ndarray,
    real_cyls: list[tuple[float, float, float, float, float]],
    tub_x_lim: float,
    *,
    is_front: bool,
) -> np.ndarray:
    """Validate quantized `(p0_q, p1_q)` against ceiling, front/rear Z, lateral X, bulkheads, and tyres."""
    valid = np.ones(len(p0_q), dtype=bool)
    for frac, sh in ((0.0, env), *shells):
        pf = (1.0 - frac) * p0_q + frac * p1_q
        yc = sh.y_ceil.sample_arr(pf[:, 0], pf[:, 2])
        valid &= ~(np.isfinite(yc) & (pf[:, 1] > yc - 0.001))
        xp = sh.x_side_pos.sample_arr(pf[:, 1], pf[:, 2])
        valid &= ~(bounded_p & np.isfinite(xp) & (pf[:, 0] > xp - 0.001))
        xn = sh.x_side_neg.sample_arr(pf[:, 1], pf[:, 2])
        valid &= ~(bounded_n & np.isfinite(xn) & (pf[:, 0] < xn + 0.001))
        inb = np.abs(pf[:, 0]) < tub_x_lim
        if is_front:
            zf = sh.z_front_inner.sample_arr(pf[:, 0], pf[:, 1])
            valid &= ~(np.isfinite(zf) & (pf[:, 2] > zf - 0.001))
            z_fw_lim = np.minimum(p0_q[:, 2], _front_firewall_z_arr(env, pf[:, 1]))
            valid &= ~(inb & (pf[:, 2] < z_fw_lim - 0.002))
        else:
            zr = sh.z_rear_inner.sample_arr(pf[:, 0], pf[:, 1])
            valid &= ~(np.isfinite(zr) & (pf[:, 2] < zr + 0.001))
            valid &= ~(inb & (pf[:, 2] > env.z_rear_bulkhead + 0.002))
        for hx, hy, hz, rad, hw in real_cyls:
            in_x = np.abs(pf[:, 0] - hx) < hw
            in_r = np.hypot(pf[:, 1] - hy, pf[:, 2] - hz) < rad
            valid &= ~(in_x & in_r)
    return valid


def _sample_dense_grid(
    stack: np.ndarray,
    o0: float,
    n0: int,
    o1: float,
    n1: int,
    f_idx: np.ndarray,
    a0: np.ndarray,
    a1: np.ndarray,
) -> np.ndarray:
    """Vectorized lookup of `(F, N)` coordinates into stacked `(F_all, n0, n1)` grid."""
    i0 = np.floor((a0 - o0) / GRID_CELL).astype(np.int64)
    i1 = np.floor((a1 - o1) / GRID_CELL).astype(np.int64)
    ok = (i0 >= 0) & (i0 < n0) & (i1 >= 0) & (i1 < n1)
    out = np.full(a0.shape, np.nan, dtype=np.float64)
    if ok.any():
        fi = np.broadcast_to(f_idx[:, None], a0.shape)
        out[ok] = stack[fi[ok], i0[ok], i1[ok]]
    return out


def _sample_dense_bracket(
    stack: np.ndarray,
    o0: float,
    n0: int,
    o1: float,
    n1: int,
    f_lo: np.ndarray,
    f_hi: np.ndarray,
    a0: np.ndarray,
    a1: np.ndarray,
    *,
    upper: bool,
) -> np.ndarray:
    """Bracket-conservative lookup into `(101, n0, n1)` matching `_crushed_shell_grids` at half-steps."""
    v_lo = _sample_dense_grid(stack, o0, n0, o1, n1, f_lo, a0, a1)
    v_hi = _sample_dense_grid(stack, o0, n0, o1, n1, f_hi, a0, a1)
    return _tighter_upper(v_lo, v_hi) if upper else _tighter_lower(v_lo, v_hi)


def _validate_quantized_verts_dense(
    env: CoreEnvelope,
    dense: _DenseCrushedGrids,
    p0_q: np.ndarray,
    p1_q: np.ndarray,
    bounded_p: np.ndarray,
    bounded_n: np.ndarray,
    real_cyls: list[tuple[float, float, float, float, float]],
    tub_x_lim: float,
    *,
    is_front: bool,
    lod_y_ceil: Grid2D | None = None,
) -> np.ndarray:
    """Validate quantized `(p0_q, p1_q)` across all 201 fractions (`0.000, 0.005, ..., 1.000`)."""
    if not len(p0_q):
        return np.ones(0, dtype=bool)
    f_col = _DENSE_EVAL_FRACS[:, None, None]
    pf = (1.0 - f_col) * p0_q[None, :, :] + f_col * p1_q[None, :, :]
    px, py, pz = pf[:, :, 0], pf[:, :, 1], pf[:, :, 2]

    yc = _sample_dense_bracket(
        dense.y_ceil, dense.ox, dense.nx, dense.oz, dense.nz, _DENSE_EVAL_LO, _DENSE_EVAL_HI, px, pz, upper=True
    )
    ok = ~(np.isfinite(yc) & (py > yc - 0.001))
    if lod_y_ceil is not None:
        yc_l = lod_y_ceil.sample_arr(p0_q[:, 0], p0_q[:, 2])
        ok[0] &= ~(np.isfinite(yc_l) & (p0_q[:, 1] > yc_l - 0.001))
    xp = _sample_dense_bracket(
        dense.x_side_pos, dense.oy, dense.ny, dense.oz, dense.nz, _DENSE_EVAL_LO, _DENSE_EVAL_HI, py, pz, upper=True
    )
    ok &= ~(bounded_p[None, :] & np.isfinite(xp) & (px > xp - 0.001))
    xn = _sample_dense_bracket(
        dense.x_side_neg, dense.oy, dense.ny, dense.oz, dense.nz, _DENSE_EVAL_LO, _DENSE_EVAL_HI, py, pz, upper=False
    )
    ok &= ~(bounded_n[None, :] & np.isfinite(xn) & (px < xn + 0.001))
    inb = np.abs(px) < tub_x_lim
    if is_front:
        zf = _sample_dense_bracket(
            dense.z_front_inner,
            dense.ox,
            dense.nx,
            dense.oy,
            dense.ny,
            _DENSE_EVAL_LO,
            _DENSE_EVAL_HI,
            px,
            py,
            upper=True,
        )
        ok &= ~(np.isfinite(zf) & (pz > zf - 0.001))
        z_fw_lim = np.minimum(p0_q[None, :, 2], _front_firewall_z_arr(env, py))
        ok &= ~(inb & (pz < z_fw_lim - 0.002))
    else:
        zr = _sample_dense_bracket(
            dense.z_rear_inner,
            dense.ox,
            dense.nx,
            dense.oy,
            dense.ny,
            _DENSE_EVAL_LO,
            _DENSE_EVAL_HI,
            px,
            py,
            upper=False,
        )
        ok &= ~(np.isfinite(zr) & (pz < zr + 0.001))
        ok &= ~(inb & (pz > env.z_rear_bulkhead + 0.002))
    for hx, hy, hz, rad, hw in real_cyls:
        in_x = np.abs(px - hx) < hw
        in_r = (py - hy) ** 2 + (pz - hz) ** 2 < rad * rad
        ok &= ~(in_x & in_r)
    return ok.all(axis=0)


def _tighten_p1_once_dense(
    env: CoreEnvelope,
    dense: _DenseCrushedGrids,
    p0_safe: np.ndarray,
    p1: np.ndarray,
    bounded_p: np.ndarray,
    bounded_n: np.ndarray,
    y_floor_min: float,
    *,
    is_front: bool,
) -> tuple[np.ndarray, bool]:
    """One simultaneous tightening pass over all 200 positive fractions (`0.005..1.000`)."""
    f_lo = _DENSE_EVAL_LO[1:]
    f_hi = _DENSE_EVAL_HI[1:]
    f_col = _DENSE_EVAL_POS_FRACS[:, None]
    pf = (1.0 - f_col[:, :, None]) * p0_safe[None, :, :] + f_col[:, :, None] * p1[None, :, :]
    px, py, pz = pf[:, :, 0], pf[:, :, 1], pf[:, :, 2]
    cand = p1.copy()
    changed = False

    yc = _sample_dense_bracket(dense.y_ceil, dense.ox, dense.nx, dense.oz, dense.nz, f_lo, f_hi, px, pz, upper=True)
    bad_y = np.isfinite(yc) & (py > yc - MARGIN_CRUSH)
    if bad_y.any():
        req_y = np.where(bad_y, p0_safe[None, :, 1] + ((yc - MARGIN_CRUSH) - p0_safe[None, :, 1]) / f_col, np.inf)
        min_y = req_y.min(axis=0)
        upd = np.isfinite(min_y)
        cand[upd, 1] = np.minimum(cand[upd, 1], np.maximum(y_floor_min, min_y[upd]))
        changed = True

    xp = _sample_dense_bracket(dense.x_side_pos, dense.oy, dense.ny, dense.oz, dense.nz, f_lo, f_hi, py, pz, upper=True)
    bad_xp = bounded_p[None, :] & np.isfinite(xp) & (px > xp - MARGIN_CRUSH)
    if bad_xp.any():
        req_xp = np.where(bad_xp, p0_safe[None, :, 0] + ((xp - MARGIN_CRUSH) - p0_safe[None, :, 0]) / f_col, np.inf)
        min_xp = req_xp.min(axis=0)
        upd = np.isfinite(min_xp)
        cand[upd, 0] = np.minimum(cand[upd, 0], np.maximum(0.0, min_xp[upd]))
        changed = True

    xn = _sample_dense_bracket(
        dense.x_side_neg, dense.oy, dense.ny, dense.oz, dense.nz, f_lo, f_hi, py, pz, upper=False
    )
    bad_xn = bounded_n[None, :] & np.isfinite(xn) & (px < xn + MARGIN_CRUSH)
    if bad_xn.any():
        req_xn = np.where(bad_xn, p0_safe[None, :, 0] + ((xn + MARGIN_CRUSH) - p0_safe[None, :, 0]) / f_col, -np.inf)
        max_xn = req_xn.max(axis=0)
        upd = np.isfinite(max_xn)
        cand[upd, 0] = np.maximum(cand[upd, 0], np.minimum(0.0, max_xn[upd]))
        changed = True

    if is_front:
        zf = _sample_dense_bracket(
            dense.z_front_inner, dense.ox, dense.nx, dense.oy, dense.ny, f_lo, f_hi, px, py, upper=True
        )
        bad_z = np.isfinite(zf) & (pz > zf - MARGIN_CRUSH)
        if bad_z.any():
            req_z = np.where(bad_z, p0_safe[None, :, 2] + ((zf - MARGIN_CRUSH) - p0_safe[None, :, 2]) / f_col, np.inf)
            min_z = req_z.min(axis=0)
            upd = np.isfinite(min_z)
            z_fw_lim = np.minimum(p0_safe[:, 2], _front_firewall_z_arr(env, np.maximum(p0_safe[:, 1], cand[:, 1])))
            cand[upd, 2] = np.minimum(cand[upd, 2], np.maximum(z_fw_lim[upd], min_z[upd]))
            changed = True
    else:
        zr = _sample_dense_bracket(
            dense.z_rear_inner, dense.ox, dense.nx, dense.oy, dense.ny, f_lo, f_hi, px, py, upper=False
        )
        bad_z = np.isfinite(zr) & (pz < zr + MARGIN_CRUSH)
        if bad_z.any():
            req_z = np.where(bad_z, p0_safe[None, :, 2] + ((zr + MARGIN_CRUSH) - p0_safe[None, :, 2]) / f_col, -np.inf)
            max_z = req_z.max(axis=0)
            upd = np.isfinite(max_z)
            cand[upd, 2] = np.maximum(cand[upd, 2], np.minimum(env.z_rear_bulkhead, max_z[upd]))
            changed = True
    return cand, changed


def _real_wheel_cyls(env: CoreEnvelope) -> list[tuple[float, float, float, float, float]]:
    # Guard margin above each real tyre cylinder (4 mm radial / 3 mm axial), enforced by the
    # 101-fraction full-triangle (surface + edges + vertices) cylinder clearance test.
    return [(w.hx, w.hy, w.hz, w.radius + 0.004, w.half_width + 0.003) for w in env.wheels]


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
    """Tighten `p1` and validate quantized `(p0_q, p1_q)` across all 201 fractions `0.000, 0.005, ..., 1.000`.

    Checks ceiling `y_ceil`, front/rear Z, lateral `x_side_pos/neg`, cabin bulkheads, and rigid
    tyre cylinders across all 101 integer slices and 100 half-step midpoints without `inf` holes,
    guaranteeing 0.00 mm vertex poke-through and 0.00 mm tyre penetration.
    """
    real_cyls = _real_wheel_cyls(env)
    y_floor_min = _car_floor_lo(env)
    p0_q = np.clip(np.rint(p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
    bp_s, bn_s = _side_bounded_masks(env, p0_safe)
    bp_q, bn_q = _side_bounded_masks(env, p0_q)
    bounded_p = bp_s | bp_q
    bounded_n = bn_s | bn_q
    dense = _dense_crushed_shells(dmg, damage_field, env)
    # Populate canonical f=0.5 / f=1.0 slices in crushed_cache for diagnostics and tests.
    _crushed_shell_grids(dmg, damage_field, env, 1.0)
    _crushed_shell_grids(dmg, damage_field, env, 0.5)

    for _ in range(3):
        cand, changed = _tighten_p1_once_dense(
            env, dense, p0_safe, p1, bounded_p, bounded_n, y_floor_min, is_front=is_front
        )
        if not changed:
            break
        if inflated_cyls:
            cand = mesh_fields._clamp_to_wheel_cylinders(p0_safe, cand, roles, inflated_cyls)
        p1 = cand

    enc_in_x = [_wheel_inboard_x(w) for wi, w in enumerate(env.wheels) if env.enclosed[wi][0]]
    tub_x_lim = (min(enc_in_x) - 0.02) if enc_in_x else 0.40
    p1_q = p1.astype("<f2").astype(np.float64)
    valid = _validate_quantized_verts_dense(
        env, dense, p0_q, p1_q, bounded_p, bounded_n, real_cyls, tub_x_lim, is_front=is_front
    )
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
    y_floor_min = _car_floor_lo(env)
    p0_safe = _push_p0_out_of_wheels(p0, inflated_cyls)
    bounded_p, bounded_n = _side_bounded_masks(env, p0_safe)
    yc0 = env.y_ceil.sample_arr(p0_safe[:, 0], p0_safe[:, 2])
    ok_yc0 = np.isfinite(yc0) & (p0_safe[:, 1] > yc0 - MARGIN_TOP)
    if ok_yc0.any():
        p0_safe[ok_yc0, 1] = np.maximum(y_floor_min, yc0[ok_yc0] - MARGIN_TOP)
    xp0 = env.x_side_pos.sample_arr(p0_safe[:, 1], p0_safe[:, 2])
    ok_xp0 = bounded_p & np.isfinite(xp0) & (p0_safe[:, 0] > xp0 - MARGIN_SIDE)
    if ok_xp0.any():
        p0_safe[ok_xp0, 0] = np.maximum(0.0, xp0[ok_xp0] - MARGIN_SIDE)
    xn0 = env.x_side_neg.sample_arr(p0_safe[:, 1], p0_safe[:, 2])
    ok_xn0 = bounded_n & np.isfinite(xn0) & (p0_safe[:, 0] < xn0 + MARGIN_SIDE)
    if ok_xn0.any():
        p0_safe[ok_xn0, 0] = np.minimum(0.0, xn0[ok_xn0] + MARGIN_SIDE)
    if is_front:
        zf0 = env.z_front_inner.sample_arr(p0_safe[:, 0], p0_safe[:, 1])
        ok_zf0 = np.isfinite(zf0) & (p0_safe[:, 2] > zf0 - MARGIN_NOSE)
        if ok_zf0.any():
            z_fw_p0 = np.minimum(p0_safe[:, 2], _front_firewall_z_arr(env, p0_safe[:, 1]))
            p0_safe[ok_zf0, 2] = np.maximum(z_fw_p0[ok_zf0], zf0[ok_zf0] - MARGIN_NOSE)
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


# --- 7. Full triangle-vs-tyre clearance, quantized cleanup & public entry point -


def _clip_poly_x(
    poly: list[tuple[float, float, float]], bound: float, *, keep_ge: bool
) -> list[tuple[float, float, float]]:
    if not poly:
        return []
    out: list[tuple[float, float, float]] = []
    prev = poly[-1]
    prev_in = (prev[0] >= bound) if keep_ge else (prev[0] <= bound)
    for cur in poly:
        cur_in = (cur[0] >= bound) if keep_ge else (cur[0] <= bound)
        if cur_in != prev_in:
            dx = cur[0] - prev[0]
            t = (bound - prev[0]) / dx if abs(dx) > 1e-18 else 0.0
            out.append((bound, prev[1] + t * (cur[1] - prev[1]), prev[2] + t * (cur[2] - prev[2])))
        if cur_in:
            out.append(cur)
        prev, prev_in = cur, cur_in
    return out


def _tri_x_slab_yz_d2(
    v0: tuple[float, float, float],
    v1: tuple[float, float, float],
    v2: tuple[float, float, float],
    x_lo: float,
    x_hi: float,
    hy: float,
    hz: float,
) -> float:
    """Exact minimum squared `(y, z)` distance from `(hy, hz)` to `tri(v0, v1, v2) ∩ {x_lo <= x <= x_hi}`.

    Returns `math.inf` if the triangle does not intersect the cylinder's X-slab. Tests the full
    clipped triangle surface (interior + edges + vertices) with zero sampling error.
    """
    if max(v0[0], v1[0], v2[0]) < x_lo or min(v0[0], v1[0], v2[0]) > x_hi:
        return math.inf
    poly = _clip_poly_x(_clip_poly_x([v0, v1, v2], x_lo, keep_ge=True), x_hi, keep_ge=False)
    m = len(poly)
    if m == 0:
        return math.inf
    qs = [(p[1] - hy, p[2] - hz) for p in poly]
    if m == 1:
        return qs[0][0] * qs[0][0] + qs[0][1] * qs[0][1]
    if m >= 3:
        pos_s = False
        neg_s = False
        any_nz = False
        for i in range(m):
            qa, qb = qs[i], qs[(i + 1) % m]
            cr = qa[0] * qb[1] - qa[1] * qb[0]
            if cr > 1e-15:
                pos_s = True
                any_nz = True
            elif cr < -1e-15:
                neg_s = True
                any_nz = True
        if any_nz and not (pos_s and neg_s):
            return 0.0
    d2 = math.inf
    for i in range(m):
        qa, qb = qs[i], qs[(i + 1) % m]
        dy, dz = qb[0] - qa[0], qb[1] - qa[1]
        l2 = dy * dy + dz * dz
        t = _clamp(-(qa[0] * dy + qa[1] * dz) / l2, 0.0, 1.0) if l2 > 1e-24 else 0.0
        py, pz = qa[0] + t * dy, qa[1] + t * dz
        d2 = min(d2, py * py + pz * pz)
    return d2


def _tri_hits_cyls_at(
    v0: tuple[float, float, float],
    v1: tuple[float, float, float],
    v2: tuple[float, float, float],
    cyls: list[tuple[float, float, float, float, float]],
) -> bool:
    return any(_tri_x_slab_yz_d2(v0, v1, v2, hx - hw, hx + hw, hy, hz) < rad * rad for hx, hy, hz, rad, hw in cyls)


def _tri_hits_cyls_motion(
    p0_q: np.ndarray,
    p1_q: np.ndarray,
    vs: tuple[int, int, int],
    cyls: list[tuple[float, float, float, float, float]],
) -> bool:
    """Return True iff the full triangle surface/edges enter any cylinder at any `f in {0.00..1.00}`."""
    if not cyls:
        return False
    a, b, c = vs
    a0, b0, c0 = p0_q[a], p0_q[b], p0_q[c]
    a1, b1, c1 = p1_q[a], p1_q[b], p1_q[c]
    lo_x = min(a0[0], b0[0], c0[0], a1[0], b1[0], c1[0])
    hi_x = max(a0[0], b0[0], c0[0], a1[0], b1[0], c1[0])
    lo_y = min(a0[1], b0[1], c0[1], a1[1], b1[1], c1[1])
    hi_y = max(a0[1], b0[1], c0[1], a1[1], b1[1], c1[1])
    lo_z = min(a0[2], b0[2], c0[2], a1[2], b1[2], c1[2])
    hi_z = max(a0[2], b0[2], c0[2], a1[2], b1[2], c1[2])
    near = [
        cyl
        for cyl in cyls
        if hi_x >= cyl[0] - cyl[4]
        and lo_x <= cyl[0] + cyl[4]
        and hi_y >= cyl[1] - cyl[3]
        and lo_y <= cyl[1] + cyl[3]
        and hi_z >= cyl[2] - cyl[3]
        and lo_z <= cyl[2] + cyl[3]
    ]
    if not near:
        return False
    # Fast check at endpoints and midpoint before dense 101-fraction sweep.
    for frac in (0.0, 1.0, 0.5):
        om = 1.0 - frac
        v0 = (float(om * a0[0] + frac * a1[0]), float(om * a0[1] + frac * a1[1]), float(om * a0[2] + frac * a1[2]))
        v1 = (float(om * b0[0] + frac * b1[0]), float(om * b0[1] + frac * b1[1]), float(om * b0[2] + frac * b1[2]))
        v2 = (float(om * c0[0] + frac * c1[0]), float(om * c0[1] + frac * c1[1]), float(om * c0[2] + frac * c1[2]))
        if _tri_hits_cyls_at(v0, v1, v2, near):
            return True
    da, db, dc = a1 - a0, b1 - b0, c1 - c0
    if float(np.max(np.abs((da, db, dc)))) <= 1e-9:
        return False
    for k in range(1, _DENSE_N - 1):
        if k == 50:
            continue
        frac = k / (_DENSE_N - 1)
        v0 = (float(a0[0] + frac * da[0]), float(a0[1] + frac * da[1]), float(a0[2] + frac * da[2]))
        v1 = (float(b0[0] + frac * db[0]), float(b0[1] + frac * db[1]), float(b0[2] + frac * db[2]))
        v2 = (float(c0[0] + frac * dc[0]), float(c0[1] + frac * dc[1]), float(c0[2] + frac * dc[2]))
        if _tri_hits_cyls_at(v0, v1, v2, near):
            return True
    return False


def _tri_cross(pts: np.ndarray, a: int, b: int, c: int) -> np.ndarray:
    return np.cross(pts[b] - pts[a], pts[c] - pts[a])


def _tri_winding_ok_continuous(
    p0_q: np.ndarray,
    p1_q: np.ndarray,
    vs: tuple[int, int, int],
    cr0: np.ndarray,
) -> bool:
    """Exact closed-form quadratic test proving `dot(c(f), c0) > 0` and `||c(f)|| > 0` for all real `f in [0, 1]`."""
    a, b, c = vs
    a0 = p0_q[b] - p0_q[a]
    b0 = p0_q[c] - p0_q[a]
    a1 = p1_q[b] - p1_q[a]
    b1 = p1_q[c] - p1_q[a]
    cr1 = np.cross(a1, b1)
    if 0.5 * float(np.linalg.norm(cr1)) <= 1e-10:
        return False
    da = a1 - a0
    db = b1 - b0
    c1 = np.cross(a0, db) + np.cross(da, b0)
    c2 = np.cross(da, db)
    q_c = float(np.dot(cr0, cr0))
    if q_c <= 4e-20:
        return False
    q_b = float(np.dot(c1, cr0))
    q_a = float(np.dot(c2, cr0))
    q_min = min(q_c, q_a + q_b + q_c)
    if q_a > 1e-24:
        f_star = -q_b / (2.0 * q_a)
        if 0.0 < f_star < 1.0:
            q_min = min(q_min, q_a * f_star * f_star + q_b * f_star + q_c)
    return q_min > 1e-6 * q_c


def _tris_winding_bad_continuous(
    p0_q: np.ndarray,
    p1_q: np.ndarray,
    t_surv: np.ndarray,
    cr0_arr: np.ndarray,
) -> np.ndarray:
    """Vectorized analytic check: True for any triangle collapsing or flipping at any real `f in [0, 1]`."""
    a0 = p0_q[t_surv[:, 1]] - p0_q[t_surv[:, 0]]
    b0 = p0_q[t_surv[:, 2]] - p0_q[t_surv[:, 0]]
    a1 = p1_q[t_surv[:, 1]] - p1_q[t_surv[:, 0]]
    b1 = p1_q[t_surv[:, 2]] - p1_q[t_surv[:, 0]]
    cr1 = np.cross(a1, b1)
    ln1 = np.sqrt((cr1 * cr1).sum(axis=1))
    da = a1 - a0
    db = b1 - b0
    c1 = np.cross(a0, db) + np.cross(da, b0)
    c2 = np.cross(da, db)
    q_c = (cr0_arr * cr0_arr).sum(axis=1)
    q_b = (c1 * cr0_arr).sum(axis=1)
    q_a = (c2 * cr0_arr).sum(axis=1)
    q_min = np.minimum(q_c, q_a + q_b + q_c)
    has_int = q_a > 1e-24
    f_star = np.where(has_int, -q_b / np.where(has_int, 2.0 * q_a, 1.0), -1.0)
    in_int = has_int & (f_star > 0.0) & (f_star < 1.0)
    q_star = q_a * f_star * f_star + q_b * f_star + q_c
    q_min = np.where(in_int, np.minimum(q_min, q_star), q_min)
    return (0.5 * ln1 <= 1e-10) | (q_c <= 4e-20) | (q_min <= 1e-6 * q_c)


def _try_pull_tri_p1(
    vs: tuple[int, int, int],
    inc: set[int],
    surv: list[tuple[int, int, int]],
    cr0_list: list[np.ndarray],
    p0_safe: np.ndarray,
    p0_q: np.ndarray,
    p1_out: np.ndarray,
    p1_q: np.ndarray,
    check_verts_fn,
    real_cyls: list[tuple[float, float, float, float, float]],
) -> bool:
    """Try pulling `p1` toward `p0_safe` on `vs` so every incident tri stays unflipped, valid, and tyre-clear."""
    v_list = list(vs)
    v_arr = np.asarray(vs, dtype=np.int64)
    for alpha in (0.5, 0.25, 0.0):
        cand_raw = p0_safe[v_arr] + alpha * (p1_out[v_arr] - p0_safe[v_arr])
        cand_q = cand_raw.astype("<f2").astype(np.float64)
        if check_verts_fn is not None and not bool(check_verts_fn(v_arr, cand_q).all()):
            continue
        saved_q = p1_q[v_list].copy()
        p1_q[v_list] = cand_q
        ok_inc = all(
            _tri_winding_ok_continuous(p0_q, p1_q, surv[nti], cr0_list[nti])
            and not _tri_hits_cyls_motion(p0_q, p1_q, surv[nti], real_cyls)
            for nti in inc
        )
        if ok_inc:
            p1_out[v_list] = cand_raw
            return True
        p1_q[v_list] = saved_q
    return False


def _clip_poly_2d_xz(
    tri_c: np.ndarray,
    tri_o: np.ndarray,
) -> list[tuple[float, float]]:
    """Exact 2D convex polygon intersection of `tri_c` and `tri_o` projected onto `(x, z)`."""
    ox0, oz0 = float(tri_o[0, 0]), float(tri_o[0, 2])
    ox1, oz1 = float(tri_o[1, 0]), float(tri_o[1, 2])
    ox2, oz2 = float(tri_o[2, 0]), float(tri_o[2, 2])
    area2 = (ox1 - ox0) * (oz2 - oz0) - (oz1 - oz0) * (ox2 - ox0)
    if abs(area2) < 1e-14:
        return []
    sign = 1.0 if area2 > 0.0 else -1.0
    poly = [
        (float(tri_c[0, 0]), float(tri_c[0, 2])),
        (float(tri_c[1, 0]), float(tri_c[1, 2])),
        (float(tri_c[2, 0]), float(tri_c[2, 2])),
    ]
    edges = ((ox0, oz0, ox1, oz1), (ox1, oz1, ox2, oz2), (ox2, oz2, ox0, oz0))
    for ax, az, bx, bz in edges:
        if not poly:
            return []
        ex, ez = bx - ax, bz - az
        out: list[tuple[float, float]] = []
        px, pz = poly[-1]
        p_val = sign * (ex * (pz - az) - ez * (px - ax))
        for cx, cz in poly:
            c_val = sign * (ex * (cz - az) - ez * (cx - ax))
            if (c_val >= -1e-12) != (p_val >= -1e-12):
                denom = p_val - c_val
                t = p_val / denom if abs(denom) > 1e-18 else 0.0
                out.append((px + t * (cx - px), pz + t * (cz - pz)))
            if c_val >= -1e-12:
                out.append((cx, cz))
            px, pz, p_val = cx, cz, c_val
        poly = out
    return poly


def _plane_y_at_xz(v0: np.ndarray, nrm: np.ndarray, x: float, z: float) -> float:
    return float(v0[1] - (nrm[0] * (x - v0[0]) + nrm[2] * (z - v0[2])) / nrm[1])


def _plane_cross_seg(tri: np.ndarray, d_vals: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Return the two intersection points where a triangle's edges cross a zero-level plane."""
    pts: list[np.ndarray] = []
    for i in range(3):
        j = (i + 1) % 3
        di, dj = float(d_vals[i]), float(d_vals[j])
        if abs(di) <= 1e-12:
            pts.append(tri[i])
        elif (di > 0.0) != (dj > 0.0):
            t = di / (di - dj)
            pts.append(tri[i] + t * (tri[j] - tri[i]))
    if len(pts) < 2:
        return None
    if len(pts) > 2:
        # Pick the two most separated points along the intersection line.
        best_d2 = -1.0
        best_pair = (pts[0], pts[1])
        for a in range(len(pts)):
            for b in range(a + 1, len(pts)):
                diff = pts[b] - pts[a]
                d2 = float(diff[0] * diff[0] + diff[1] * diff[1] + diff[2] * diff[2])
                if d2 > best_d2:
                    best_d2 = d2
                    best_pair = (pts[a], pts[b])
        return best_pair
    return pts[0], pts[1]


def _tri_tri_pierce_seg(
    tri_c: np.ndarray,
    tri_o: np.ndarray,
    n_c: np.ndarray,
    n_o: np.ndarray,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Return 3D endpoints `(s0, s1)` of `tri_c ∩ tri_o` iff `tri_c` pierces `tri_o` onto its `+n_o` side."""
    dc = (tri_c - tri_o[0]) @ n_o
    if float(dc.max()) <= 1e-4 or float(dc.min()) >= -1e-4:
        return None
    do = (tri_o - tri_c[0]) @ n_c
    if float(do.max()) <= 1e-7 or float(do.min()) >= -1e-7:
        return None
    ldir = np.cross(n_c, n_o)
    l2 = float(ldir[0] * ldir[0] + ldir[1] * ldir[1] + ldir[2] * ldir[2])
    if l2 < 1e-18:
        return None
    seg_c = _plane_cross_seg(tri_c, dc)
    seg_o = _plane_cross_seg(tri_o, do)
    if seg_c is None or seg_o is None:
        return None
    ta, tb = float(np.dot(seg_c[0], ldir)), float(np.dot(seg_c[1], ldir))
    ua, ub = float(np.dot(seg_o[0], ldir)), float(np.dot(seg_o[1], ldir))
    c_lo, c_hi = (ta, tb) if ta <= tb else (tb, ta)
    o_lo, o_hi = (ua, ub) if ua <= ub else (ub, ua)
    lo, hi = max(c_lo, o_lo), min(c_hi, o_hi)
    if hi < lo - 1e-7 * math.sqrt(l2):
        return None
    denom = tb - ta
    if abs(denom) <= 1e-18:
        p_mid = 0.5 * (seg_c[0] + seg_c[1])
        return p_mid, p_mid
    a0 = _clamp((lo - ta) / denom, 0.0, 1.0)
    a1 = _clamp((hi - ta) / denom, 0.0, 1.0)
    span = seg_c[1] - seg_c[0]
    return seg_c[0] + a0 * span, seg_c[0] + a1 * span


def _ray_unoccluded_points(
    origins: np.ndarray,
    directions: np.ndarray,
    occ_tris: np.ndarray,
    bvh_occ=None,
) -> np.ndarray:
    """Return bool mask `(M,)` where True means the single-sided (`D3DCULL_CW`) ray misses `occ_tris`."""
    m = len(origins)
    if m == 0:
        return np.zeros(0, dtype=bool)
    if bvh_occ is not None:
        hits = bvh_occ.ray_hits(origins, directions, t_min=1e-4, two_sided=False)
        if hits is not None:
            return ~hits
    # Pure-Python fallback: exact Möller-Trumbore against front-facing occ_tris (dot(n_o, d) > 0).
    v0 = occ_tris[:, 0]
    e1 = occ_tris[:, 1] - v0
    e2 = occ_tris[:, 2] - v0
    n_raw = np.cross(e1, e2)
    o_min = occ_tris.min(axis=1)
    o_max = occ_tris.max(axis=1)
    unocc = np.ones(m, dtype=bool)
    for i in range(m):
        orig = origins[i]
        d = directions[i]
        front = (n_raw @ d) > 1e-12
        if not front.any():
            continue
        # Quick half-space prune along ray direction: at least one vertex must sit ahead of orig.
        ahead = ((occ_tris - orig) @ d).max(axis=1) > 1e-4
        cand = np.flatnonzero(front & ahead)
        if not len(cand):
            continue
        # Ray-AABB slab filter for remaining candidates (exact for zero-component axes).
        tmin = np.full(len(cand), 1e-4, dtype=np.float64)
        tmax = np.full(len(cand), np.inf, dtype=np.float64)
        slab_ok = np.ones(len(cand), dtype=bool)
        for ax in range(3):
            da = float(d[ax])
            lo_a = o_min[cand, ax] - float(orig[ax])
            hi_a = o_max[cand, ax] - float(orig[ax])
            if abs(da) <= 1e-12:
                slab_ok &= (lo_a <= 1e-7) & (hi_a >= -1e-7)
            else:
                inv_a = 1.0 / da
                t_a = lo_a * inv_a
                t_b = hi_a * inv_a
                tmin = np.maximum(tmin, np.minimum(t_a, t_b))
                tmax = np.minimum(tmax, np.maximum(t_a, t_b))
        cand = cand[slab_ok & (tmax >= tmin)]
        if not len(cand):
            continue
        hvec = np.cross(d, e2[cand])
        det = np.einsum("ij,ij->i", e1[cand], hvec)
        ok = np.abs(det) > 1e-12
        if not ok.any():
            continue
        cand, hvec, det = cand[ok], hvec[ok], det[ok]
        inv_det = 1.0 / det
        tvec = orig - v0[cand]
        u = np.einsum("ij,ij->i", tvec, hvec) * inv_det
        ok_u = (u >= -1e-6) & (u <= 1.0 + 1e-6)
        if not ok_u.any():
            continue
        cand, tvec, u, inv_det = cand[ok_u], tvec[ok_u], u[ok_u], inv_det[ok_u]
        qvec = np.cross(tvec, e1[cand])
        v = (qvec @ d) * inv_det
        ok_v = (v >= -1e-6) & (u + v <= 1.0 + 1e-6)
        if not ok_v.any():
            continue
        t_hit = np.einsum("ij,ij->i", e2[cand[ok_v]], qvec[ok_v]) * inv_det[ok_v]
        if (t_hit > 1e-4).any():
            unocc[i] = False
    return unocc


def _xz_positive_penetration_probes(
    tc: np.ndarray,
    to: np.ndarray,
    nc: np.ndarray,
    no: np.ndarray,
) -> list[tuple[float, float, float]]:
    """Clip `proj_xz(tc) ∩ proj_xz(to)` to the exact positive-penetration sub-polygon `P_+ = {y_c - y_o >= -1e-4}`
    and return multi-point overhead probes across all vertices, edge midpoints, centroid, and half-centroid
    interior points of `P_+`."""
    poly = _clip_poly_2d_xz(tc, to)
    if len(poly) < 3:
        return []
    vc0, vo0 = tc[0], to[0]
    tol = -1e-4
    dys = [_plane_y_at_xz(vc0, nc, vx, vz) - _plane_y_at_xz(vo0, no, vx, vz) for vx, vz in poly]
    if max(dys) < tol:
        return []
    # Exact affine half-plane clip of convex `poly` to `P_+ = {dy >= tol}`.
    pos_poly: list[tuple[float, float]] = []
    px, pz = poly[-1]
    pd = dys[-1]
    for (cx, cz), cd in zip(poly, dys, strict=True):
        if (cd >= tol) != (pd >= tol):
            denom = pd - cd
            t = (pd - tol) / denom if abs(denom) > 1e-18 else 0.0
            pos_poly.append((px + t * (cx - px), pz + t * (cz - pz)))
        if cd >= tol:
            pos_poly.append((cx, cz))
        px, pz, pd = cx, cz, cd
    m = len(pos_poly)
    if m == 0:
        return []
    cx_m = sum(p[0] for p in pos_poly) / m
    cz_m = sum(p[1] for p in pos_poly) / m
    pts_2d: list[tuple[float, float]] = [(cx_m, cz_m)]
    for i in range(m):
        ax, az = pos_poly[i]
        bx, bz = pos_poly[(i + 1) % m]
        pts_2d.append((ax, az))
        pts_2d.append((0.5 * (ax + bx), 0.5 * (az + bz)))
        pts_2d.append((0.5 * (ax + cx_m), 0.5 * (az + cz_m)))
    return [(vx, _plane_y_at_xz(vc0, nc, vx, vz) + 2e-4, vz) for vx, vz in pts_2d]


def _drop_exact_overhead_penetrations(
    p0_q: np.ndarray,
    surv: list[tuple[int, int, int]],
    alive: list[bool],
    occ_tris: np.ndarray,
    nrm_o: np.ndarray,
    ok_o: np.ndarray,
    bvh_occ=None,
) -> None:
    """Drop any upward-facing core triangle whose positive-penetration overlap `P_+` over an exterior roof/hood triangle is unoccluded."""
    c_idx = [i for i, keep in enumerate(alive) if keep]
    if not c_idx:
        return
    c_tris = p0_q[np.asarray([surv[i] for i in c_idx], dtype=np.int64)]
    c_nrm, c_ok = _tri_normals(c_tris)
    up_c = np.flatnonzero(c_ok & (c_nrm[:, 1] > 1e-4))
    if not len(up_c):
        return
    c_sub, cn_sub = c_tris[up_c], c_nrm[up_c]
    c_lo, c_hi = c_sub.min(axis=1), c_sub.max(axis=1)
    o_lo, o_hi = occ_tris.min(axis=1), occ_tris.max(axis=1)
    up_mask = (
        ok_o
        & (nrm_o[:, 1] > 0.25)
        & (o_hi[:, 0] >= float(c_lo[:, 0].min()))
        & (o_lo[:, 0] <= float(c_hi[:, 0].max()))
        & (o_hi[:, 2] >= float(c_lo[:, 2].min()))
        & (o_lo[:, 2] <= float(c_hi[:, 2].max()))
        & (o_lo[:, 1] <= float(c_hi[:, 1].max()) + 1e-4)
    )
    if not up_mask.any():
        return
    up_occ, up_nrm = occ_tris[up_mask], nrm_o[up_mask]
    uo_lo, uo_hi = o_lo[up_mask], o_hi[up_mask]
    ov = (
        (c_hi[:, None, 0] >= uo_lo[None, :, 0])
        & (c_lo[:, None, 0] <= uo_hi[None, :, 0])
        & (c_hi[:, None, 2] >= uo_lo[None, :, 2])
        & (c_lo[:, None, 2] <= uo_hi[None, :, 2])
        & (c_hi[:, None, 1] >= uo_lo[None, :, 1] - 1e-4)
    )
    pair_c, pair_o = np.nonzero(ov)
    if not len(pair_c):
        return
    used_o = np.unique(pair_o)
    w4 = np.array([[1 / 3, 1 / 3, 1 / 3], [0.8, 0.1, 0.1], [0.1, 0.8, 0.1], [0.1, 0.1, 0.8]], dtype=np.float64)
    o_probes = np.einsum("pj,tjk->tpk", w4, up_occ[used_o]).reshape(-1, 3) + np.array([0.0, 1e-3, 0.0])
    up_dir_all = np.tile(np.array([[0.0, 1.0, 0.0]]), (len(o_probes), 1))
    ext_used = _ray_unoccluded_points(o_probes, up_dir_all, occ_tris, bvh_occ).reshape(len(used_o), 4).any(axis=1)
    if not ext_used.any():
        return
    ext_flag = np.zeros(len(up_occ), dtype=bool)
    ext_flag[used_o[ext_used]] = True

    probe_owners: list[int] = []
    probe_pts: list[tuple[float, float, float]] = []
    for ci_l, oi in zip(pair_c.tolist(), pair_o.tolist(), strict=True):
        if not ext_flag[oi]:
            continue
        pts = _xz_positive_penetration_probes(c_sub[ci_l], up_occ[oi], cn_sub[ci_l], up_nrm[oi])
        if pts:
            owner = c_idx[int(up_c[ci_l])]
            probe_owners.extend([owner] * len(pts))
            probe_pts.extend(pts)
    if not probe_pts:
        return
    pts_arr = np.asarray(probe_pts, dtype=np.float64)
    unocc = _ray_unoccluded_points(pts_arr, np.tile(np.array([[0.0, 1.0, 0.0]]), (len(pts_arr), 1)), occ_tris, bvh_occ)
    for k in np.flatnonzero(unocc).tolist():
        alive[probe_owners[k]] = False


def _drop_exact_3d_piercings(
    p0_q: np.ndarray,
    surv: list[tuple[int, int, int]],
    surv_orig: list[int],
    alive: list[bool],
    is_arch: list[bool] | None,
    occ_tris: np.ndarray,
    nrm_o: np.ndarray,
    ok_o: np.ndarray,
    bvh_occ=None,
) -> None:
    """Drop any core triangle whose front-facing (`D3DCULL_CW`) side visibly pierces an exterior `occ_tris` triangle in 3D."""
    c_idx = [i for i, keep in enumerate(alive) if keep]
    if not c_idx or not ok_o.any():
        return
    c_tris = p0_q[np.asarray([surv[i] for i in c_idx], dtype=np.int64)]
    c_nrm, c_ok = _tri_normals(c_tris)
    c_lo = c_tris.min(axis=1) - 1e-4
    c_hi = c_tris.max(axis=1) + 1e-4
    g_lo = c_lo.min(axis=0)
    g_hi = c_hi.max(axis=0)

    o_lo_all = occ_tris.min(axis=1)
    o_hi_all = occ_tris.max(axis=1)
    o_mask = ok_o & (o_hi_all >= g_lo).all(axis=1) & (o_lo_all <= g_hi).all(axis=1)
    if not o_mask.any():
        return
    o_sub = occ_tris[o_mask]
    on_sub = nrm_o[o_mask]
    o_lo = o_lo_all[o_mask]
    o_hi = o_hi_all[o_mask]

    probe_owners: list[int] = []
    probe_pts: list[np.ndarray] = []
    probe_dirs: list[np.ndarray] = []
    for s in range(0, len(c_idx), 64):
        e = min(len(c_idx), s + 64)
        ov = (
            (c_hi[s:e, None, 0] >= o_lo[None, :, 0])
            & (c_lo[s:e, None, 0] <= o_hi[None, :, 0])
            & (c_hi[s:e, None, 1] >= o_lo[None, :, 1])
            & (c_lo[s:e, None, 1] <= o_hi[None, :, 1])
            & (c_hi[s:e, None, 2] >= o_lo[None, :, 2])
            & (c_lo[s:e, None, 2] <= o_hi[None, :, 2])
        )
        pc, po = np.nonzero(ov)
        if not len(pc):
            continue
        ci_all = s + pc
        ok_p = c_ok[ci_all]
        if not ok_p.any():
            continue
        ci_all, po = ci_all[ok_p], po[ok_p]
        # Vectorized plane-crossing filter eliminates >97% of AABB pairs before exact segment test.
        c_p = c_tris[ci_all]
        o_p = o_sub[po]
        nc_p = c_nrm[ci_all]
        no_p = on_sub[po]
        dc = np.einsum("kij,kj->ki", c_p - o_p[:, 0:1, :], no_p)
        do = np.einsum("kij,kj->ki", o_p - c_p[:, 0:1, :], nc_p)
        cross = (dc.max(axis=1) > 1e-4) & (dc.min(axis=1) < -1e-4) & (do.max(axis=1) > 1e-7) & (do.min(axis=1) < -1e-7)
        for k in np.flatnonzero(cross).tolist():
            ci_l = int(ci_all[k])
            oi = int(po[k])
            nc = c_nrm[ci_l]
            no = on_sub[oi]
            seg = _tri_tri_pierce_seg(c_tris[ci_l], o_sub[oi], nc, no)
            if seg is None:
                continue
            owner = c_idx[ci_l]
            arch = is_arch is not None and is_arch[surv_orig[owner]]
            # Only test front-facing (D3DCULL_CW) visibility of C from its protruding side.
            test_dir = no if float(np.dot(nc, no)) > 0.05 else nc
            if arch and abs(float(test_dir[0])) >= 0.15:
                continue
            s0, s1 = seg
            diff = s1 - s0
            off = 1e-3 * no
            ts = (0.05, 0.25, 0.50, 0.75, 0.95) if float(np.dot(diff, diff)) > 1e-10 else (0.5,)
            for t_s in ts:
                probe_owners.append(owner)
                probe_pts.append(s0 + t_s * diff + off)
                probe_dirs.append(test_dir)
    if not probe_pts:
        return
    unocc = _ray_unoccluded_points(
        np.asarray(probe_pts, dtype=np.float64),
        np.asarray(probe_dirs, dtype=np.float64),
        occ_tris,
        bvh_occ,
    )
    for k in np.flatnonzero(unocc).tolist():
        alive[probe_owners[k]] = False


def _drop_post_clamp_leaks(
    p0_q: np.ndarray,
    surv: list[tuple[int, int, int]],
    surv_orig: list[int],
    alive: list[bool],
    is_arch: list[bool] | None,
    occ_tris: np.ndarray | None,
    bvh_occ=None,
) -> None:
    """Drop any final quantized triangle exposed by `p0 -> p0_q` clamping or coarse-LOD chord sag.

    Combines 10-probe directional ray checks across all 31 directions with exact continuous
    `(x, z)` roof/hood polygon-overlap penetration and 3D triangle-triangle piercing tests
    against the actual mask LOD's single-sided occluders.
    """
    if occ_tris is None or not len(occ_tris):
        return
    all_dirs = _intact_ray_directions()
    non_side_dirs = all_dirs[(np.abs(all_dirs[:, 0]) < 0.15) | (all_dirs[:, 1] > 0.85)]
    arch_idx = [i for i, keep in enumerate(alive) if keep and is_arch is not None and is_arch[surv_orig[i]]]
    if arch_idx and len(non_side_dirs):
        a_tris = p0_q[np.asarray([surv[i] for i in arch_idx], dtype=np.int64)]
        hits_a = _ray_visibility_hits(
            a_tris,
            occ_tris,
            non_side_dirs,
            double_sided=False,
            check_corners=True,
            bvh_occ=bvh_occ,
            dense_probes=True,
        )
        for k in np.flatnonzero(hits_a > 0.0).tolist():
            alive[arch_idx[k]] = False
    na_idx = [i for i, keep in enumerate(alive) if keep and not (is_arch is not None and is_arch[surv_orig[i]])]
    if na_idx:
        keep_a_idx = [i for i in arch_idx if alive[i]]
        extra_occ = p0_q[np.asarray([surv[i] for i in keep_a_idx], dtype=np.int64)] if keep_a_idx else None
        na_tris = p0_q[np.asarray([surv[i] for i in na_idx], dtype=np.int64)]
        hits_na = _ray_visibility_hits(
            na_tris,
            occ_tris,
            all_dirs,
            double_sided=False,
            check_corners=True,
            bvh_occ=bvh_occ,
            extra_occ=extra_occ,
            dense_probes=True,
        )
        for k in np.flatnonzero(hits_na > 0.0).tolist():
            alive[na_idx[k]] = False
    nrm_o, ok_o = _tri_normals(occ_tris)
    _drop_exact_overhead_penetrations(p0_q, surv, alive, occ_tris, nrm_o, ok_o, bvh_occ)
    _drop_exact_3d_piercings(p0_q, surv, surv_orig, alive, is_arch, occ_tris, nrm_o, ok_o, bvh_occ)


def _drop_orphaned_underbody(
    surv_orig: list[int],
    alive: list[bool],
    underbody_of: dict[int, tuple[int, ...]] | None,
) -> None:
    if not underbody_of:
        return
    surv_set = {orig_i for orig_i, keep in zip(surv_orig, alive, strict=True) if keep}
    for idx_s, orig_i in enumerate(surv_orig):
        if alive[idx_s] and orig_i in underbody_of and not any(p in surv_set for p in underbody_of[orig_i]):
            alive[idx_s] = False


def _filter_p0_valid_tris(
    p0_q: np.ndarray,
    n0: np.ndarray,
    valid_v: np.ndarray,
    tris: list[tuple[int, int, int]],
    cyls: list[tuple[float, float, float, float, float]],
) -> tuple[list[tuple[int, int, int]], list[int], list[np.ndarray]]:
    """Keep triangles valid at quantized `p0_q` (non-degenerate, unflipped, and tyre-clear)."""
    t_arr = np.asarray(tris, dtype=np.int64)
    v_ok = valid_v[t_arr[:, 0]] & valid_v[t_arr[:, 1]] & valid_v[t_arr[:, 2]]
    cr0_all = np.cross(p0_q[t_arr[:, 1]] - p0_q[t_arr[:, 0]], p0_q[t_arr[:, 2]] - p0_q[t_arr[:, 0]])
    ln0_all = np.sqrt((cr0_all * cr0_all).sum(axis=1))
    safe_ln0 = np.where(ln0_all > 1e-12, ln0_all, 1.0)
    dot0_all = ((cr0_all / safe_ln0[:, None]) * n0[t_arr[:, 0]]).sum(axis=1)
    keep0 = np.flatnonzero(v_ok & (0.5 * ln0_all > 1e-10) & (dot0_all > 0.05))
    surv: list[tuple[int, int, int]] = []
    surv_orig: list[int] = []
    cr0_list: list[np.ndarray] = []
    for ki in keep0.tolist():
        vs = tris[ki]
        if cyls:
            v0, v1, v2 = p0_q[vs[0]], p0_q[vs[1]], p0_q[vs[2]]
            if _tri_hits_cyls_at(
                (float(v0[0]), float(v0[1]), float(v0[2])),
                (float(v1[0]), float(v1[1]), float(v1[2])),
                (float(v2[0]), float(v2[1]), float(v2[2])),
                cyls,
            ):
                continue
        surv.append(vs)
        surv_orig.append(ki)
        cr0_list.append(cr0_all[ki])
    return surv, surv_orig, cr0_list


def _clean_quantized_tris(
    p0_safe: np.ndarray,
    p1: np.ndarray,
    n0: np.ndarray,
    valid_v: np.ndarray,
    tris: list[tuple[int, int, int]],
    check_verts_fn=None,
    *,
    real_cyls: list[tuple[float, float, float, float, float]] | None = None,
    underbody_of: dict[int, tuple[int, ...]] | None = None,
    is_arch: list[bool] | None = None,
    occ_tris: np.ndarray | None = None,
    bvh_occ=None,
) -> tuple[np.ndarray, list[tuple[int, int, int]]]:
    """Eliminate degenerate, inverted, tyre-penetrating, leaking, or orphaned-underbody triangles at quantized precision."""
    p1_out = p1.copy()
    if not tris:
        return p1_out, []
    cyls = real_cyls or []
    p0_q = np.clip(np.rint(p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
    p1_q = p1_out.astype("<f2").astype(np.float64)

    surv, surv_orig, cr0_list = _filter_p0_valid_tris(p0_q, n0, valid_v, tris, cyls)
    if not surv:
        return p1_out, []

    t_surv = np.asarray(surv, dtype=np.int64)
    cr0_arr = np.asarray(cr0_list, dtype=np.float64)
    bad_idx = set(np.flatnonzero(_tris_winding_bad_continuous(p0_q, p1_q, t_surv, cr0_arr)).tolist())
    if cyls:
        for ti, vs in enumerate(surv):
            if ti not in bad_idx and _tri_hits_cyls_motion(p0_q, p1_q, vs, cyls):
                bad_idx.add(ti)

    alive = [True] * len(surv)
    if bad_idx:
        vert_tris: dict[int, list[int]] = defaultdict(list)
        for ti, (a, b, c) in enumerate(surv):
            vert_tris[a].append(ti)
            vert_tris[b].append(ti)
            vert_tris[c].append(ti)
        for ti in sorted(bad_idx):
            if not alive[ti]:
                continue
            vs = surv[ti]
            still_flip = not _tri_winding_ok_continuous(p0_q, p1_q, vs, cr0_list[ti])
            still_cyl = bool(cyls) and _tri_hits_cyls_motion(p0_q, p1_q, vs, cyls)
            if not still_flip and not still_cyl:
                continue
            inc = {nti for v in vs for nti in vert_tris[v] if alive[nti]}
            if not _try_pull_tri_p1(vs, inc, surv, cr0_list, p0_safe, p0_q, p1_out, p1_q, check_verts_fn, cyls):
                alive[ti] = False

    _drop_post_clamp_leaks(p0_q, surv, surv_orig, alive, is_arch, occ_tris, bvh_occ)
    _drop_orphaned_underbody(surv_orig, alive, underbody_of)
    return p1_out, [t for t, keep in zip(surv, alive, strict=True) if keep]


@dataclass(frozen=True)
class _PreparedCoreData:
    p0_safe: np.ndarray
    p1: np.ndarray
    n0: np.ndarray
    uv0: list[tuple[float, float]]
    sky: list[float]
    tris: list[tuple[int, int, int]]


def _prepare_core_data(
    dmg,
    damage_field,
    env: CoreEnvelope,
    mesh: _MeshAccum,
    pair: tuple[int, int],
    *,
    is_front: bool,
    occ_tris: np.ndarray | None = None,
    bvh_occ=None,
    lod_y_ceil: Grid2D | None = None,
) -> _PreparedCoreData | None:
    if not mesh.tris:
        return None
    p0 = np.asarray(mesh.pos, dtype=np.float64)
    n0 = np.asarray(mesh.nrm, dtype=np.float64)
    if lod_y_ceil is not None:
        yc_l = lod_y_ceil.sample_arr(p0[:, 0], p0[:, 2])
        ok_yc = np.isfinite(yc_l)
        if ok_yc.any():
            p0 = p0.copy()
            p0[ok_yc, 1] = np.minimum(p0[ok_yc, 1], yc_l[ok_yc] - MARGIN_TOP)
    p0_safe, p1, valid_v = compute_clamped_crush(dmg, damage_field, env, p0, n0, pair, is_front=is_front)

    real_cyls = _real_wheel_cyls(env)
    enc_in_x = [_wheel_inboard_x(w) for wi, w in enumerate(env.wheels) if env.enclosed[wi][0]]
    tub_x_lim = (min(enc_in_x) - 0.02) if enc_in_x else 0.40
    p0_q_all = np.clip(np.rint(p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
    if lod_y_ceil is not None:
        yc_q = lod_y_ceil.sample_arr(p0_q_all[:, 0], p0_q_all[:, 2])
        valid_v = valid_v & ~(np.isfinite(yc_q) & (p0_q_all[:, 1] > yc_q - 0.001))
    bp_s, bn_s = _side_bounded_masks(env, p0_safe)
    bp_q, bn_q = _side_bounded_masks(env, p0_q_all)
    bounded_p = bp_s | bp_q
    bounded_n = bn_s | bn_q
    dense = _dense_crushed_shells(dmg, damage_field, env)

    def _check_sub(v_idx: np.ndarray, p1_q_sub: np.ndarray) -> np.ndarray:
        return _validate_quantized_verts_dense(
            env,
            dense,
            p0_q_all[v_idx],
            p1_q_sub,
            bounded_p[v_idx],
            bounded_n[v_idx],
            real_cyls,
            tub_x_lim,
            is_front=is_front,
            lod_y_ceil=lod_y_ceil,
        )

    p1, kept_tris = _clean_quantized_tris(
        p0_safe,
        p1,
        n0,
        valid_v,
        mesh.tris,
        check_verts_fn=_check_sub,
        real_cyls=real_cyls,
        underbody_of=mesh.underbody_of,
        is_arch=mesh.is_arch,
        occ_tris=occ_tris,
        bvh_occ=bvh_occ,
    )
    if not kept_tris:
        return None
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
        return _PreparedCoreData(
            p0_safe[idx_arr],
            p1[idx_arr],
            n0[idx_arr],
            [mesh.uv0[i] for i in keep_ids],
            [mesh.sky[i] for i in keep_ids],
            new_tris,
        )
    return _PreparedCoreData(p0_safe, p1, n0, list(mesh.uv0), list(mesh.sky), kept_tris)


def _encode_prepared_sub(
    dmg,
    builder,
    panel_subs: dict[tuple, list],
    prepared: _PreparedCoreData | None,
    pair: tuple[int, int],
    material: bytes,
) -> int:
    layout = getattr(builder, "layout", None)
    if prepared is None or not prepared.tris or not isinstance(layout, dict) or material not in layout:
        return 0
    b0, b1 = dmg.bound(pair)
    s9 = bytes((b0, b1, 0, 1))
    n_verts = len(prepared.p0_safe)
    raw = bytearray(
        vtx_mod.encode_vertices_batch(
            28,
            prepared.p0_safe,
            prepared.uv0,
            prepared.uv0,
            prepared.n0,
            [s9] * n_verts,
            prepared.sky,
        )
    )
    o12 = LAYOUT[28][2]
    p1_f16 = prepared.p1.astype("<f2")
    np.ndarray((n_verts, 3), dtype="<f2", buffer=raw, offset=o12, strides=(28, 2))[:] = p1_f16
    flat_idx = [vi for tri in prepared.tris for vi in tri]
    sub = builder.add_flat(material, bytes(raw), flat_idx)

    # Write s5 normal deltas from quantized buffer positions AFTER clamping p1.
    buf = builder.buffers[28]
    verts = list(range(sub.base_vertex, sub.base_vertex + n_verts))
    p0_q = np.clip(np.rint(prepared.p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
    p1_q = p1_f16.astype(np.float64)
    _write_normal_deltas(buf, 28, LAYOUT[28][1], sub.base_vertex, flat_idx, verts, p0_q, p1_q)
    panel_subs.setdefault(pair, []).append(sub)
    dmg.drawn.add(pair)
    return len(prepared.tris)


def _get_env(dmg, *, with_vista: bool) -> CoreEnvelope | None:
    cache = getattr(dmg, "_inner_core_env_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        with contextlib.suppress(AttributeError):
            dmg._inner_core_env_cache = cache
    if with_vista not in cache:
        cache[with_vista] = build_core_envelope(dmg, with_vista=with_vista)
    return cache[with_vista]


def _build_unfiltered_pair(env: CoreEnvelope, *, fine: bool) -> tuple[_MeshAccum, _MeshAccum]:
    front_mesh = _build_front_core(env, fine=fine)
    rear_mesh = _build_rear_core(env, fine=fine)
    for wi, w in enumerate(env.wheels):
        ww = _build_wheel_well(env, wi, fine=fine)
        if w.is_front:
            front_mesh.extend(ww)
        else:
            rear_mesh.extend(ww)
    return front_mesh, rear_mesh


def _get_filtered_meshes(
    dmg, env: CoreEnvelope, *, with_vista: bool, fine: bool, lod: int, bvh_occ=None
) -> tuple[int, _MeshAccum, _MeshAccum]:
    """Build & filter `(front_mesh, rear_mesh)` independently against `lod`'s actual body occluders."""
    occ_lod, occ_tris = _lod_occ_tris(dmg, env, lod)
    mesh_cache = getattr(dmg, "_inner_core_mesh_cache", None)
    if not isinstance(mesh_cache, dict):
        mesh_cache = {}
        with contextlib.suppress(AttributeError):
            dmg._inner_core_mesh_cache = mesh_cache
    mkey = (with_vista, fine, occ_lod)
    hit = mesh_cache.get(mkey)
    if hit is not None:
        return occ_lod, hit[0], hit[1]
    lod_yc = _lod_y_ceil(env, occ_lod, occ_tris)
    env_build = replace(env, y_ceil=lod_yc) if lod_yc is not env.y_ceil else env
    f_m, r_m = _build_unfiltered_pair(env_build, fine=fine)
    ff, rf = _batch_filter_meshes([f_m, r_m], occ_tris, bvh_occ=bvh_occ)
    mesh_cache[mkey] = (ff, rf)
    return occ_lod, ff, rf


def append_inner_core(
    dmg,
    builder,
    panel_subs: dict[tuple, list],
    *,
    mask: int,
    lod: int,
    vista=None,
    exterior: bool = False,
) -> dict[str, int]:
    """Synthesize and append recessed `GLOBAL_Chassis_Simple` inner core + wheel-well housings.

    Safely returns `{}` for mock/partial `DamagePlan` objects or unsupported masks.
    """
    if mask not in VALID_MASKS:
        return {}
    material = TRIM_LOD1 if exterior else TRIM
    layout = getattr(builder, "layout", None)
    if not isinstance(layout, dict) or material not in layout:
        return {}
    with_vista = vista is not None
    env = _get_env(dmg, with_vista=with_vista)
    if env is None:
        return {}

    fine = mask in (2, 4)
    is_hf = isinstance(getattr(dmg, "_host_free_mesh", False), bool) and dmg._host_free_mesh
    damage_field = getattr(dmg, "ext_field" if exterior else "full_field", None)
    if not is_hf and (damage_field is None or not hasattr(damage_field, "by_pair") or not hasattr(damage_field, "box")):
        return {}

    front_pair = (dmg._first((37,)) if callable(getattr(dmg, "_first", None)) else None) or dmg.chassis
    rear_pair = dmg.chassis
    field_key = 0 if is_hf else id(damage_field)
    emit_cache = getattr(dmg, "_inner_core_emit_cache", None)
    if not isinstance(emit_cache, dict):
        emit_cache = {}
        with contextlib.suppress(AttributeError):
            dmg._inner_core_emit_cache = emit_cache

    occ_lod, occ_tris = _lod_occ_tris(dmg, env, lod)
    lod_yc = _lod_y_ceil(env, occ_lod, occ_tris)
    lod_yc_arg = lod_yc if lod_yc is not env.y_ceil else None
    ekey = (with_vista, fine, occ_lod, field_key, front_pair, rear_pair)
    prepared_pair = emit_cache.get(ekey)
    if prepared_pair is None:
        from dsfforza import _accel

        bvh_occ = _accel.body_sky_bvh_create(occ_tris[:, [0, 2, 1]]) if len(occ_tris) else None
        try:
            _, front_mesh, rear_mesh = _get_filtered_meshes(
                dmg, env, with_vista=with_vista, fine=fine, lod=lod, bvh_occ=bvh_occ
            )
            prep_f = _prepare_core_data(
                dmg,
                damage_field,
                env,
                front_mesh,
                front_pair,
                is_front=True,
                occ_tris=occ_tris,
                bvh_occ=bvh_occ,
                lod_y_ceil=lod_yc_arg,
            )
            prep_r = _prepare_core_data(
                dmg,
                damage_field,
                env,
                rear_mesh,
                rear_pair,
                is_front=False,
                occ_tris=occ_tris,
                bvh_occ=bvh_occ,
                lod_y_ceil=lod_yc_arg,
            )
        finally:
            if bvh_occ is not None:
                bvh_occ.close()
        prepared_pair = (prep_f, prep_r)
        emit_cache[ekey] = prepared_pair

    n_front = _encode_prepared_sub(dmg, builder, panel_subs, prepared_pair[0], front_pair, material)
    n_rear = _encode_prepared_sub(dmg, builder, panel_subs, prepared_pair[1], rear_pair, material)
    counts = {"front_tris": n_front, "rear_tris": n_rear, "total_tris": n_front + n_rear}
    rep = getattr(dmg, "report", None)
    if isinstance(rep, dict):
        rep.setdefault("inner_core", {})[str(mask)] = counts
    return counts


def _vista_shell_bounds_1(
    dmg,
    damage_field,
    env: CoreEnvelope,
    shell_1: CrushedShellGrids,
) -> tuple[Grid2D, Grid2D, Grid2D, float | None]:
    """Cached uneroded `(y_ceil_1, z_front_1, z_front_0, global_front_z1)` for Forzavista clamping."""
    is_hf = isinstance(getattr(dmg, "_host_free_mesh", False), bool) and dmg._host_free_mesh
    field_key = 0 if is_hf else id(damage_field)
    cache = getattr(env, "_vista_bounds_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        with contextlib.suppress(AttributeError):
            env._vista_bounds_cache = cache
    hit = cache.get(field_key)
    if hit is not None:
        return hit

    pts0, _, _, d_pts, _, _, _, _ = _get_crushed_samples_and_disps(dmg, damage_field, env)
    (ox, nx), (oy, ny), (oz, nz) = _make_grid_bounds(env.box)
    pts1 = pts0 + d_pts if len(pts0) else pts0
    yc1_raw = _rasterize_max(pts1, 0, 2, 1, ox, nx, oz, nz).data
    yc1_full = Grid2D(ox, oz, GRID_CELL, nx, nz, _fill_vacated_arr(env.y_ceil_raw.data, yc1_raw))

    f0_mask = (pts0[:, 2] > env.mid_z) if len(pts0) else np.zeros(0, dtype=bool)
    f1_mask = (pts1[:, 2] > env.mid_z) if len(pts1) else np.zeros(0, dtype=bool)
    zmax0 = _rasterize_max(pts0[f0_mask], 0, 1, 2, ox, nx, oy, ny).data if f0_mask.any() else np.full((nx, ny), -np.inf)
    zmax1 = _rasterize_max(pts1[f1_mask], 0, 1, 2, ox, nx, oy, ny).data if f1_mask.any() else np.full((nx, ny), -np.inf)
    zmax1_filled = _fill_vacated_arr(zmax0, zmax1)
    zf0_eff = Grid2D(ox, oy, GRID_CELL, nx, ny, _tighter_upper(env.z_front_inner.data, zmax0))
    zf1_eff = Grid2D(ox, oy, GRID_CELL, nx, ny, _tighter_upper(shell_1.z_front_inner.data, zmax1_filled))
    global_z1 = float(pts1[f1_mask, 2].max()) if f1_mask.any() else None

    out = (yc1_full, zf1_eff, zf0_eff, global_z1)
    cache[field_key] = out
    return out


def _clamp_vista_points_to_shell1(
    p0: np.ndarray,
    p1: np.ndarray,
    env: CoreEnvelope,
    shell_1: CrushedShellGrids,
    yc1_full: Grid2D,
    zf1_eff: Grid2D,
    global_z1: float | None,
    bounded_p: np.ndarray,
    bounded_n: np.ndarray,
) -> np.ndarray:
    """Retract Forzavista `p1` inside the `f = 1` crushed outer shell without modifying `p0`."""
    out = p1.copy()
    y_floor_min = _car_floor_lo(env)
    for _ in range(2):
        zf = zf1_eff.sample_arr(out[:, 0], out[:, 1])
        ok_zf = np.isfinite(zf)
        if ok_zf.any():
            lim_z = zf[ok_zf] - MARGIN_CRUSH
            out[ok_zf, 2] = np.minimum(out[ok_zf, 2], lim_z)
        if global_z1 is not None:
            no_zf = ~ok_zf
            if no_zf.any():
                out[no_zf, 2] = np.minimum(out[no_zf, 2], global_z1 - MARGIN_CRUSH)
        z_fw = np.minimum(p0[:, 2], _front_firewall_z_arr(env, np.maximum(p0[:, 1], out[:, 1])))
        out[:, 2] = np.maximum(out[:, 2], z_fw)

        xp = shell_1.x_side_pos.sample_arr(out[:, 1], out[:, 2])
        ok_xp = bounded_p & np.isfinite(xp) & (out[:, 0] > 0.0)
        if ok_xp.any():
            out[ok_xp, 0] = np.minimum(out[ok_xp, 0], np.maximum(0.0, xp[ok_xp] - MARGIN_CRUSH))

        xn = shell_1.x_side_neg.sample_arr(out[:, 1], out[:, 2])
        ok_xn = bounded_n & np.isfinite(xn) & (out[:, 0] < 0.0)
        if ok_xn.any():
            out[ok_xn, 0] = np.maximum(out[ok_xn, 0], np.minimum(0.0, xn[ok_xn] + MARGIN_CRUSH))

        yc = yc1_full.sample_arr(out[:, 0], out[:, 2])
        ok_yc = np.isfinite(yc)
        if ok_yc.any():
            out[ok_yc, 1] = np.minimum(out[ok_yc, 1], np.maximum(y_floor_min, yc[ok_yc] - MARGIN_CRUSH))
    return out


def _sample_dense_slice0(
    arr: np.ndarray,
    o0: float,
    n0: int,
    o1: float,
    n1: int,
    a0: np.ndarray,
    a1: np.ndarray,
) -> np.ndarray:
    """Sample intact slice `arr[0]` at the same `(a0, a1)` grid cells as `a0, a1`."""
    i0 = np.floor((a0 - o0) / GRID_CELL).astype(np.int64)
    i1 = np.floor((a1 - o1) / GRID_CELL).astype(np.int64)
    ok = (i0 >= 0) & (i0 < n0) & (i1 >= 0) & (i1 < n1)
    out = np.full(a0.shape, np.nan, dtype=np.float64)
    if ok.any():
        v = arr[0, np.clip(i0, 0, n0 - 1), np.clip(i1, 0, n1 - 1)]
        good = ok & np.isfinite(v)
        out[good] = v[good]
    return out


# Exact slice fractions 0.01..1.00 (matching dense's 101 slices without the 2x half-step
# over-pull of f=0.005 enforcing f=0.01).
_VISTA_SLICE_IDX = np.arange(1, 101, dtype=np.int64)
_VISTA_SLICE_FRACS = _VISTA_SLICE_IDX.astype(np.float64) / 100.0
# Back-off fractions toward `p0` if float16 quantization nudges a wheel-clamped vertex
# <= 1 ULP inside `inflated_cyls`.
_VISTA_TYRE_F16_BACKOFF = (0.995, 0.985, 0.96, 0.90, 0.75, 0.50, 0.0)


def _tighten_vista_subset(
    dense: _DenseCrushedGrids,
    p0: np.ndarray,
    cur: np.ndarray,
    bounded_p: np.ndarray,
    bounded_n: np.ndarray,
    z_fw: np.ndarray,
    y_floor_min: float,
    step: int,
    iters: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Run dense slice tightening on `(p0, cur)` at stride `step` over `f in {0.01..1.00}`.

    Compares each slice `dense[k]` against `dense[0]` evaluated at the **same** `(px(f), py(f), pz(f))`
    cell so stepping across a 5 cm raster boundary into a deeper neighbor cell (e.g. headlamp
    bucket) cannot trigger a `1/f` blowup, and clamps Z at `z_fw = min(p0.z, z_front_firewall)`.
    """
    f_idx = _VISTA_SLICE_IDX[step - 1 :: step]
    if f_idx[-1] != 100:
        f_idx = np.append(f_idx, 100)
    f_col = (f_idx.astype(np.float64) / 100.0)[:, None]
    om_col = 1.0 - f_col
    near = np.zeros(len(p0), dtype=bool)
    for _ in range(iters):
        pf = om_col[:, :, None] * p0[None, :, :] + f_col[:, :, None] * cur[None, :, :]
        px, py, pz = pf[:, :, 0], pf[:, :, 1], pf[:, :, 2]
        changed = False

        yc = _sample_dense_bracket(
            dense.y_ceil, dense.ox, dense.nx, dense.oz, dense.nz, f_idx, f_idx, px, pz, upper=True
        )
        yc0_loc = _sample_dense_slice0(dense.y_ceil, dense.ox, dense.nx, dense.oz, dense.nz, px, pz)
        ex_y = np.where(np.isfinite(yc0_loc), np.maximum(0.0, p0[None, :, 1] - yc0_loc), 0.0)
        lim_y = yc - f_col * MARGIN_CRUSH + om_col * ex_y
        if step > 1:
            near |= (np.isfinite(yc) & (py > lim_y - 0.04)).any(axis=0)
        bad_y = np.isfinite(yc) & (py > lim_y)
        if bad_y.any():
            req_y = np.where(bad_y, p0[None, :, 1] + (lim_y - p0[None, :, 1]) / f_col, np.inf).min(axis=0)
            upd = np.isfinite(req_y)
            cur[upd, 1] = np.minimum(cur[upd, 1], np.maximum(y_floor_min, req_y[upd]))
            changed = True

        zf = _sample_dense_bracket(
            dense.z_front_inner, dense.ox, dense.nx, dense.oy, dense.ny, f_idx, f_idx, px, py, upper=True
        )
        zf0_loc = _sample_dense_slice0(dense.z_front_inner, dense.ox, dense.nx, dense.oy, dense.ny, px, py)
        ex_z = np.where(np.isfinite(zf0_loc), np.maximum(0.0, p0[None, :, 2] - zf0_loc), 0.0)
        lim_z = zf - f_col * MARGIN_CRUSH + om_col * ex_z
        if step > 1:
            near |= (np.isfinite(zf) & (pz > lim_z - 0.04)).any(axis=0)
        bad_z = np.isfinite(zf) & (pz > lim_z)
        if bad_z.any():
            req_z = np.where(bad_z, p0[None, :, 2] + (lim_z - p0[None, :, 2]) / f_col, np.inf).min(axis=0)
            upd = np.isfinite(req_z)
            cur[upd, 2] = np.minimum(cur[upd, 2], np.maximum(z_fw[upd], req_z[upd]))
            changed = True

        xp = _sample_dense_bracket(
            dense.x_side_pos, dense.oy, dense.ny, dense.oz, dense.nz, f_idx, f_idx, py, pz, upper=True
        )
        xp0_loc = _sample_dense_slice0(dense.x_side_pos, dense.oy, dense.ny, dense.oz, dense.nz, py, pz)
        ex_xp = np.where(bounded_p[None, :] & np.isfinite(xp0_loc), np.maximum(0.0, p0[None, :, 0] - xp0_loc), 0.0)
        lim_xp = xp - f_col * MARGIN_CRUSH + om_col * ex_xp
        if step > 1:
            near |= (bounded_p[None, :] & np.isfinite(xp) & (px > lim_xp - 0.04)).any(axis=0)
        bad_xp = bounded_p[None, :] & np.isfinite(xp) & (px > lim_xp)
        if bad_xp.any():
            req_xp = np.where(bad_xp, p0[None, :, 0] + (lim_xp - p0[None, :, 0]) / f_col, np.inf).min(axis=0)
            upd = np.isfinite(req_xp)
            cur[upd, 0] = np.minimum(cur[upd, 0], np.maximum(0.0, req_xp[upd]))
            changed = True

        xn = _sample_dense_bracket(
            dense.x_side_neg, dense.oy, dense.ny, dense.oz, dense.nz, f_idx, f_idx, py, pz, upper=False
        )
        xn0_loc = _sample_dense_slice0(dense.x_side_neg, dense.oy, dense.ny, dense.oz, dense.nz, py, pz)
        ex_xn = np.where(bounded_n[None, :] & np.isfinite(xn0_loc), np.maximum(0.0, xn0_loc - p0[None, :, 0]), 0.0)
        lim_xn = xn + f_col * MARGIN_CRUSH - om_col * ex_xn
        if step > 1:
            near |= (bounded_n[None, :] & np.isfinite(xn) & (px < lim_xn + 0.04)).any(axis=0)
        bad_xn = bounded_n[None, :] & np.isfinite(xn) & (px < lim_xn)
        if bad_xn.any():
            req_xn = np.where(bad_xn, p0[None, :, 0] + (lim_xn - p0[None, :, 0]) / f_col, -np.inf).max(axis=0)
            upd = np.isfinite(req_xn)
            cur[upd, 0] = np.maximum(cur[upd, 0], np.minimum(0.0, req_xn[upd]))
            changed = True

        if not changed:
            break
    return cur, near


def _tighten_vista_p1_dense(
    env: CoreEnvelope,
    dense: _DenseCrushedGrids,
    p0: np.ndarray,
    p1: np.ndarray,
    bounded_p: np.ndarray,
    bounded_n: np.ndarray,
) -> np.ndarray:
    """Tighten `p1` across `f in {0.01..1.00}` with same-cell intact-excess cancellation and
    firewall Z floor (`min(p0.z, z_front_firewall)`), eliminating `1/f` cell-step blowups."""
    y_floor_min = _car_floor_lo(env)
    z_fw = np.minimum(p0[:, 2], _front_firewall_z_arr(env, np.maximum(p0[:, 1], p1[:, 1])))

    cur = p1.copy()
    # Stage 1: coarse 20-fraction sweep (step 5 -> 0.05..1.00) flags vertices within 40 mm of any bound.
    cur, near = _tighten_vista_subset(dense, p0, cur, bounded_p, bounded_n, z_fw, y_floor_min, step=5, iters=1)
    z_fw = np.minimum(p0[:, 2], _front_firewall_z_arr(env, np.maximum(p0[:, 1], cur[:, 1])))
    cand = np.flatnonzero(near | (np.abs(cur - p0).max(axis=1) > 0.15))
    if len(cand):
        # Stage 2: exact 100-slice refinement only on boundary-near / high-travel vertices.
        sub_cur, _ = _tighten_vista_subset(
            dense,
            p0[cand],
            cur[cand].copy(),
            bounded_p[cand],
            bounded_n[cand],
            z_fw[cand],
            y_floor_min,
            step=1,
            iters=2,
        )
        cur[cand] = sub_cur
    z_fw_final = np.minimum(p0[:, 2], _front_firewall_z_arr(env, np.maximum(p0[:, 1], cur[:, 1])))
    cur[:, 2] = np.maximum(cur[:, 2], z_fw_final)
    return cur


def _enforce_f16_wheel_clearance(
    p0: np.ndarray,
    p1: np.ndarray,
    cyls: list[tuple[float, float, float, float, float]],
) -> np.ndarray:
    """Pull back any vertex strictly outside a cylinder at `p0` whose float16-quantized `p1`
    rounded inside that same cylinder along `p1 -> p0` (preserving `z >= z_fw` by convexity)."""
    in0_per_cyl = [
        (np.abs(p0[:, 0] - hx) < hw) & ((p0[:, 1] - hy) ** 2 + (p0[:, 2] - hz) ** 2 < rad * rad)
        for hx, hy, hz, rad, hw in cyls
    ]

    def _newly_inside_f16(pts: np.ndarray, idx: np.ndarray) -> np.ndarray:
        q = pts.astype("<f2").astype(np.float64)
        bad = np.zeros(len(q), dtype=bool)
        for (hx, hy, hz, rad, hw), in0_c in zip(cyls, in0_per_cyl, strict=True):
            bad |= (~in0_c[idx]) & (np.abs(q[:, 0] - hx) < hw) & ((q[:, 1] - hy) ** 2 + (q[:, 2] - hz) ** 2 < rad * rad)
        return bad

    all_idx = np.arange(len(p0), dtype=np.int64)
    bad = _newly_inside_f16(p1, all_idx)
    if not bad.any():
        return p1
    out = p1.copy()
    rem = all_idx[bad]
    base_d = out[rem] - p0[rem]
    for frac in _VISTA_TYRE_F16_BACKOFF:
        trial = p0[rem] + base_d * frac
        still = _newly_inside_f16(trial, rem)
        fixed = ~still
        if fixed.any():
            out[rem[fixed]] = trial[fixed]
        if not still.any():
            break
        rem = rem[still]
        base_d = base_d[still]
    else:
        # Even frac == 0.0 (p0 itself) rounded inside f16: leave unmoved at p0.
        out[rem] = p0[rem]
    return out


def _retract_vista_out_of_wheels(
    p0: np.ndarray,
    p1: np.ndarray,
    roles: np.ndarray,
    env: CoreEnvelope,
    shell_1: CrushedShellGrids,
    yc1_full: Grid2D,
    zf1_eff: Grid2D,
    global_z1: float | None,
    bounded_p: np.ndarray,
    bounded_n: np.ndarray,
    inflated_cyls: list[tuple[float, float, float, float, float]],
) -> np.ndarray:
    """Enforce inflated wheel-cylinder clearance (including float16 rounding guard) without
    re-exposing vertices past `shell_1` or pushing behind the firewall."""
    if not inflated_cyls:
        return p1
    clamped = mesh_fields._clamp_to_wheel_cylinders(p0, p1, roles, inflated_cyls)
    # If wheel clamping stopped a vertex forward/above shell_1, tuck its p1 inboard of the
    # wheel cylinder and re-apply shell_1 + wheel clamp so both constraints hold simultaneously.
    zf = zf1_eff.sample_arr(clamped[:, 0], clamped[:, 1])
    yc = yc1_full.sample_arr(clamped[:, 0], clamped[:, 2])
    still_out = (np.isfinite(zf) & (clamped[:, 2] > zf - MARGIN_CRUSH + 1e-3)) | (
        np.isfinite(yc) & (clamped[:, 1] > yc - MARGIN_CRUSH + 1e-3)
    )
    if still_out.any():
        tucked = p1.copy()
        for hx, hy, hz, rad, hw in inflated_cyls:
            in_x = np.abs(tucked[:, 0] - hx) < hw
            in_r = (tucked[:, 1] - hy) ** 2 + (tucked[:, 2] - hz) ** 2 < rad * rad
            hit = still_out & in_x & in_r
            if hit.any():
                sx = 1.0 if hx >= 0.0 else -1.0
                tucked[hit, 0] = sx * max(0.0, abs(hx) - hw - 0.004)
        tucked = _clamp_vista_points_to_shell1(
            p0, tucked, env, shell_1, yc1_full, zf1_eff, global_z1, bounded_p, bounded_n
        )
        out = clamped.copy()
        out[still_out] = mesh_fields._clamp_to_wheel_cylinders(
            p0[still_out], tucked[still_out], roles[still_out], inflated_cyls
        )
    else:
        out = clamped
    z_fw = np.minimum(p0[:, 2], _front_firewall_z_arr(env, np.maximum(p0[:, 1], out[:, 1])))
    out[:, 2] = np.maximum(out[:, 2], z_fw)
    return _enforce_f16_wheel_clearance(p0, out, inflated_cyls)


def _vista_sub_cache_key(field_key: int, raw_p0: np.ndarray) -> tuple[int, int, bytes]:
    import hashlib

    h = hashlib.blake2b(digest_size=16)
    h.update(np.ascontiguousarray(raw_p0).tobytes())
    return (field_key, len(raw_p0), h.digest())


def _clamp_vista_vertices(
    p0: np.ndarray,
    p1_orig_f16: np.ndarray,
    dmg,
    damage_field,
    env: CoreEnvelope,
    state: dict,
) -> np.ndarray:
    """Clamp a vertex slice `(p0, p1_orig_f16)` to the crushed outer shell + wheel cylinders."""
    if "dense" not in state:
        state["dense"] = _dense_crushed_shells(dmg, damage_field, env)
        state["shell_1"] = _crushed_shell_grids(dmg, damage_field, env, 1.0)
        yc1, zf1, _, gz1 = _vista_shell_bounds_1(dmg, damage_field, env, state["shell_1"])
        state["bounds"] = (yc1, zf1, gz1)
        # Include BOTH raw and inflated wheel cylinders so vertices sitting in the TYRE_CLAMP_PAD
        # halo around a tyre at p0 still stop outside the raw tyre cylinder (0.00 mm raw + inf).
        state["cyls"] = [
            (w.hx, w.hy, w.hz, w.radius + pad, w.half_width + pad) for pad in (0.0, TYRE_CLAMP_PAD) for w in env.wheels
        ]
    yc1_full, zf1_eff, global_z1 = state["bounds"]
    p1 = p1_orig_f16.astype(np.float64)
    bounded_p, bounded_n = _side_bounded_masks(env, p0)
    roles = np.full(len(p0), 37, dtype=np.int32)
    p1_clamped = _clamp_vista_points_to_shell1(
        p0, p1, env, state["shell_1"], yc1_full, zf1_eff, global_z1, bounded_p, bounded_n
    )
    p1_clamped = _tighten_vista_p1_dense(env, state["dense"], p0, p1_clamped, bounded_p, bounded_n)
    p1_clamped = _retract_vista_out_of_wheels(
        p0,
        p1_clamped,
        roles,
        env,
        state["shell_1"],
        yc1_full,
        zf1_eff,
        global_z1,
        bounded_p,
        bounded_n,
        state["cyls"],
    )
    return p1_clamped.astype("<f2")


def _clamp_vista_one_sub(
    sub,
    buffers: dict,
    indices_all,
    dmg,
    damage_field,
    env: CoreEnvelope,
    field_key: int,
    clamp_cache: dict,
    state: dict,
) -> tuple[int, int]:
    """Clamp one `role 37` Forzavista submodel's `s12`; return `(verts_total, verts_clamped)`."""
    stride = sub.stride
    buf = buffers[stride]
    _, o5, o12 = LAYOUT[stride]
    idx = indices_all[sub.first_index : sub.first_index + sub.index_count]
    if not idx:
        return 0, 0
    v_arr = np.unique(np.asarray(idx, dtype=np.int64) + sub.base_vertex)
    if not len(v_arr):
        return 0, 0
    n_buf_v = len(buf) // stride
    raw_p0 = np.ndarray((n_buf_v, 3), dtype="<i2", buffer=buf, offset=0, strides=(stride, 2))[v_arr]
    p0 = raw_p0.astype(np.float64) / POSITION_UNITS
    p1_view = np.ndarray((n_buf_v, 3), dtype="<f2", buffer=buf, offset=o12, strides=(stride, 2))
    p1_orig_f16 = p1_view[v_arr].copy()

    ckey = _vista_sub_cache_key(field_key, raw_p0)
    cached = clamp_cache.get(ckey)
    if cached is None:
        p1_new_f16 = _clamp_vista_vertices(p0, p1_orig_f16, dmg, damage_field, env, state)
        clamp_cache[ckey] = (p1_orig_f16, p1_new_f16)
    else:
        cached_orig, cached_new = cached
        diff = np.any(p1_orig_f16 != cached_orig, axis=1)
        if not diff.any():
            p1_new_f16 = cached_new
        else:
            p1_new_f16 = cached_new.copy()
            p1_new_f16[diff] = _clamp_vista_vertices(p0[diff], p1_orig_f16[diff], dmg, damage_field, env, state)

    changed_v = int(np.any(p1_new_f16 != p1_orig_f16, axis=1).sum())
    if changed_v == 0:
        return len(v_arr), 0
    p1_view[v_arr] = p1_new_f16
    del p1_view
    _write_normal_deltas(buf, stride, o5, sub.base_vertex, idx, v_arr.tolist(), p0, p1_new_f16.astype(np.float64))
    return len(v_arr), changed_v


def clamp_forzavista_crush(
    dmg,
    builder,
    added_subs: list[tuple[tuple[int, int], object]],
    *,
    mask: int,
    exterior: bool = False,
) -> dict[str, int]:
    """Clamp `role 37` Forzavista bay submodels' `s12` inside the crushed outer shell and
    inflated wheel cylinders across `f in [0, 1]`, leaving intact `p0` byte-identical and
    recomputing `s5` damage normal deltas via `_write_normal_deltas`.

    Reuses the cached `CoreBaseEnvelope` / `CoreEnvelope`, crushed outer-shell grids, and
    per-submodel clamped `s12` results on `dmg` so `mask 2` reuses `mask 4` without repeating
    dense tightening. Safely returns `{}` for mock or partial `DamagePlan` objects.
    """
    if mask not in (2, 4) or not added_subs:
        return {}
    panels = getattr(dmg, "panels", None)
    buffers = getattr(builder, "buffers", None)
    indices_all = getattr(builder, "indices", None)
    if not isinstance(panels, dict) or not isinstance(buffers, dict) or indices_all is None:
        return {}

    front_subs = [
        (pair, sub)
        for pair, sub in added_subs
        if pair in panels
        and getattr(panels[pair], "role", None) == 37
        and getattr(sub, "stride", None) in LAYOUT
        and getattr(sub, "stride", None) in buffers
        and getattr(sub, "index_count", 0) >= 3
    ]
    if not front_subs:
        return {}

    env = _get_env(dmg, with_vista=True)
    if env is None:
        return {}

    is_hf = isinstance(getattr(dmg, "_host_free_mesh", False), bool) and dmg._host_free_mesh
    damage_field = getattr(dmg, "ext_field" if exterior else "full_field", None)
    if not is_hf and (damage_field is None or not hasattr(damage_field, "by_pair") or not hasattr(damage_field, "box")):
        return {}

    field_key = 0 if is_hf else id(damage_field)
    clamp_cache = getattr(dmg, "_vista_clamp_cache", None)
    if not isinstance(clamp_cache, dict):
        clamp_cache = {}
        with contextlib.suppress(AttributeError):
            dmg._vista_clamp_cache = clamp_cache

    state: dict = {}
    verts_total = verts_clamped = subs_clamped = 0
    for _, sub in front_subs:
        vt, vc = _clamp_vista_one_sub(sub, buffers, indices_all, dmg, damage_field, env, field_key, clamp_cache, state)
        verts_total += vt
        if vc > 0:
            verts_clamped += vc
            subs_clamped += 1

    counts = {
        "subs": subs_clamped,
        "verts_total": verts_total,
        "verts_clamped": verts_clamped,
    }
    rep = getattr(dmg, "report", None)
    if isinstance(rep, dict):
        rep.setdefault("forzavista_crush_clamp", {})[str(mask)] = counts
    return counts
