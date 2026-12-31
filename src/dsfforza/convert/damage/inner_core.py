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
from dataclasses import dataclass, field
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
    crushed_cache: dict[tuple[int, float], CrushedShellGrids] = field(default_factory=dict)
    crushed_disp_cache: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = field(default_factory=dict)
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
        self.fallback_of: dict[int, int] = {}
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
        if "front" in scene_tyres:
            diam_f, wid_f = scene_tyres["front"]
            f_rad, f_wid = float(diam_f) * 0.5, float(wid_f)
        if "rear" in scene_tyres:
            diam_r, wid_r = scene_tyres["rear"]
            r_rad, r_wid = float(diam_r) * 0.5, float(wid_r)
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
    axle_mid = float(place.dz) - float(dims.mid_z)
    fz = axle_mid + float(dims.wheelbase) * 0.5
    rz = axle_mid - float(dims.wheelbase) * 0.5
    fy = float(hub_y_override) if hub_y_override is not None else (float(place.dy) - float(dims.ride_height) + f_rad)
    ry = fy + r_rad - f_rad
    f_anchor = getattr(dims, "anchor_front_width", None) or f_wid
    r_anchor = getattr(dims, "anchor_rear_width", None) or r_wid
    f_ht = max(0.0, (float(dims.track_outer) - float(f_anchor)) * 0.5)
    r_outer = getattr(dims, "rear_track_outer", None) or dims.track_outer
    r_ht = max(0.0, (float(r_outer) - float(r_anchor)) * 0.5)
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
    if middle is not None:
        m_outer, m_model_z = middle
        m_ht = max(0.0, (float(m_outer) - float(r_anchor)) * 0.5)
        mz = float(place.dz) - float(m_model_z)
        if m_ht > 1e-4:
            out.append(WheelCyl(29, +m_ht, ry, mz, r_rad, r_wid * 0.5, False))
            out.append(WheelCyl(30, -m_ht, ry, mz, r_rad, r_wid * 0.5, False))
        else:
            out.append(WheelCyl(29, 0.0, ry, mz, r_rad, r_wid * 0.5, False))
    return out


def _fh4_db_candidates(dmg, car) -> list[Path]:
    cands: list[Path] = []
    for g in getattr(getattr(dmg, "opts", None), "gamedbs", ()) or ():
        if g:
            cands.append(Path(g))
    env_db = os.environ.get("DSFF_FH4_DB")
    if env_db:
        cands.append(Path(env_db))
    folder = getattr(car, "folder", None)
    if folder is not None:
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
    f_rad, f_wid, r_rad, r_wid = _fh4_axle_tyres(car)
    dims = getattr(scene, "dims", None) or getattr(dmg, "dims", None)
    if dims is not None:
        return _wheels_from_dims(dims, place, f_rad, f_wid, r_rad, r_wid)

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
            if pt is None:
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


def _use_lod2_occ_section(sname: str) -> bool:
    return sname in ("interior", "cagerace") or sname.startswith(("seat", "headlight", "frontlight", "taillight"))


def _partition_sub(
    sname: str,
    gname: str,
    material: str,
    tris: np.ndarray,
    pairs: list[tuple[int, int]],
    roles: np.ndarray,
    parts: _PartitionedBody,
    *,
    add_occ: bool = True,
) -> None:
    mat_role = fm.classify(material)[0]
    if mat_role == fm.SKIP:
        return
    if (
        add_occ
        and not _skip_occ_section(sname)
        and not gname.startswith(("glass", "window"))
        and _is_occluder_mat(material)
    ):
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


def _partition_body(dmg, finest: int, assign) -> _PartitionedBody:
    parts = _PartitionedBody()
    dy, dz = float(dmg.place.dy), float(dmg.place.dz)
    panels = dmg.panels
    chassis = getattr(dmg, "chassis", (0, 0))
    need_pairs = not getattr(dmg, "_host_free_mesh", False)
    role_of = {pr: p.role for pr, p in panels.items()}
    pool_cache: dict[int, np.ndarray] = {}
    for sec in dmg.car.body:
        sname = sec.name.lower()
        gname = fm.glass_name(sec.name)
        has_lod2_occ = (
            finest == 1
            and _use_lod2_occ_section(sname)
            and any(sub.lod == 2 and len(sub.tri_array()) > 0 for sub in sec.subsections)
        )
        for sub in sec.subsections:
            if sub.lod == 2 and has_lod2_occ:
                if _is_occluder_mat(sub.material):
                    t_arr = sub.tri_array()
                    if len(t_arr):
                        tris = _placed_pool(sec, sub, dy, dz, pool_cache)[t_arr]
                        _, ok = _tri_normals(tris)
                        if ok.any():
                            parts.occ_tris.append(tris if ok.all() else tris[ok])
                continue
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
            _partition_sub(sname, gname, sub.material, tris, pairs_all, roles, parts, add_occ=not has_lod2_occ)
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
        crush_ez_samples=crush_ez,
    )


def _get_base_envelope(dmg) -> CoreBaseEnvelope | None:
    sentinel = object()
    cached = getattr(dmg, "_inner_core_base_env", sentinel)
    if cached is not sentinel and cached is not None:
        return cached
    base = build_base_envelope(dmg)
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
        crushed_cache=base.crushed_cache,
        crushed_disp_cache=base.crushed_disp_cache,
        crush_ez_samples=base.crush_ez_samples,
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
) -> tuple[float, float, float, bool] | None:
    """Return `(y_bot, y_top, y_deck, is_bay_carved)` at `(x, z)` or None if outside eroded shell."""
    yc = env.y_ceil.get(x, z)
    if not math.isfinite(yc):
        return None
    y_top = yc - MARGIN_TOP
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


def _front_x_knots(xn: float, xp: float, x_well: float, *, fine: bool) -> list[float]:  # noqa: ARG001
    apron_l = min(xp, x_well + 0.08)
    apron_r = min(xn, x_well + 0.08)
    wl = min(xp * 0.9, x_well)
    wr = min(xn * 0.9, x_well)
    return [-xn, -apron_r, -wr, -0.5 * wr, 0.0, 0.5 * wl, wl, apron_l, xp]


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
    u_tris = mesh.add_quad(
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
    for ui in u_tris:
        mesh.underbody_of[ui] = deck_tris


def _emit_shallow_fallback(
    mesh: _MeshAccum,
    c00: tuple,
    c10: tuple,
    c11: tuple,
    c01: tuple,
    p_tris: tuple[int, ...],
) -> tuple[int, ...]:
    """Emit shallow upper-tray fallback (8 cm below hood skin) for recessed non-bay cells."""
    if not p_tris:
        return ()
    ys00 = min(c00[2] - 0.005, max(c00[1] + 0.02, c00[2] - 0.08))
    ys10 = min(c10[2] - 0.005, max(c10[1] + 0.02, c10[2] - 0.08))
    ys11 = min(c11[2] - 0.005, max(c11[1] + 0.02, c11[2] - 0.08))
    ys01 = min(c01[2] - 0.005, max(c01[1] + 0.02, c01[2] - 0.08))
    if max(ys00 - c00[3], ys10 - c10[3], ys11 - c11[3], ys01 - c01[3]) <= 0.03:
        return ()
    f_tris = mesh.add_quad(
        (
            (c00[0], max(c00[3], ys00), c00[4]),
            (c10[0], max(c10[3], ys10), c10[4]),
            (c11[0], max(c11[3], ys11), c11[4]),
            (c01[0], max(c01[3], ys01), c01[4]),
        ),
        UV_TUB,
        SKY_TUB,
        (0.0, 1.0, 0.0),
    )
    if len(f_tris) == len(p_tris):
        for fi, pi in zip(f_tris, p_tris, strict=True):
            mesh.fallback_of[fi] = pi
    else:
        for fi in f_tris:
            mesh.fallback_of[fi] = p_tris[0]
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
                    y00 = max(c00[1], min(c00[3], cap_y))
                    y10 = max(c10[1], min(c10[3], cap_y))
                    y11 = max(c11[1], min(c11[3], cap_y))
                    y01 = max(c01[1], min(c01[3], cap_y))
                    deck_tris = mesh.add_quad(
                        ((c00[0], y00, c00[4]), (c10[0], y10, c10[4]), (c11[0], y11, c11[4]), (c01[0], y01, c01[4])),
                        rect,
                        sky,
                        (0.0, 1.0, 0.0),
                    )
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
                deck_tris = p_tris + _emit_shallow_fallback(mesh, c00, c10, c11, c01, p_tris)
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
    n_v = 3 if fine else 2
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
    for iz in range(nz_segs):
        r0, r1 = grid_rows[iz], grid_rows[iz + 1]
        valid_cols = [ix for ix in range(n_cols) if r0[ix] is not None and r1[ix] is not None]
        if not valid_cols:
            continue
        for side_sx, col in ((-1.0, valid_cols[0]), (+1.0, valid_cols[-1])):
            ca, cb = r0[col], r1[col]
            ya_hi, yb_hi = ca[2], cb[2]
            bay_y = _bay_min_in_rect(env, min(ca[0], cb[0]), max(ca[0], cb[0]), min(ca[4], cb[4]), max(ca[4], cb[4]))
            if bay_y is not None:
                cap = bay_y - MARGIN_BAY_FLOOR
                ya_hi = min(ya_hi, cap)
                yb_hi = min(yb_hi, cap)
            if ya_hi <= ca[1] + 0.02 or yb_hi <= cb[1] + 0.02:
                continue
            pts_out = ((ca[0], ca[1], ca[4]), (cb[0], cb[1], cb[4]), (cb[0], yb_hi, cb[4]), (ca[0], ya_hi, ca[4]))
            mesh.add_quad(pts_out, UV_INNER_WING, SKY_INNER_WING, (side_sx, 0.0, 0.0), is_outward_wall=True)
            # Explicit inward-facing bay apron wall for open-bonnet views (D3DCULL_CW single-sided).
            pts_in = ((ca[0], ca[1], ca[4]), (ca[0], ya_hi, ca[4]), (cb[0], yb_hi, cb[4]), (cb[0], cb[1], cb[4]))
            mesh.add_quad(pts_in, UV_INNER_WING, SKY_INNER_WING, (-side_sx, 0.0, 0.0))


def _build_front_core(env: CoreEnvelope, *, fine: bool) -> _MeshAccum:
    mesh = _MeshAccum()
    z_back, z_front_max, x_well = _front_column_params(env)
    if z_front_max - z_back < 0.12:
        return mesh
    nz_segs = 10 if fine else 8
    n_cols = 9
    grid_rows = _sample_front_grid_rows(env, z_back, z_front_max, x_well, nz_segs, fine=fine)
    _emit_front_deck_and_underbody(env, mesh, grid_rows, x_well, env.engine, nz_segs, n_cols)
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
    yf_f = env.y_floor.get(xin, z_f)
    yf_m = env.y_floor.get(xin, hub_z_c)
    yf_r = env.y_floor.get(xin, z_r)
    y_lo_f = min(y_f, max(car_lo, yf_f + MARGIN_BOT) if math.isfinite(yf_f) else car_lo)
    y_lo_m = min(hub_y_c, max(car_lo, yf_m + MARGIN_BOT) if math.isfinite(yf_m) else car_lo)
    y_lo_r = min(y_r, max(car_lo, yf_r + MARGIN_BOT) if math.isfinite(yf_r) else car_lo)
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
            y_floor_boot = y_bot + 0.25 * (y_top - y_bot)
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


def _ray_visibility_hits(
    cand_tris: np.ndarray,
    occ_tris: np.ndarray,
    directions: np.ndarray,
    *,
    double_sided: bool = False,
    check_corners: bool = False,
) -> np.ndarray:
    """Return per-triangle `best_miss` (> 0 iff any ray in `directions` sees the triangle unoccluded).

    `GLOBAL_Chassis_Simple` (`TRIM` / `TRIM_LOD1`) uses `D3DCULL_CW` single-sided culling, so
    callers pass `double_sided=False` to test only the rendered front face. When `check_corners=True`,
    adds compact corner micro-triangles (within 8% of each vertex) for long triangles (`longest
    edge > 0.15 m`) whose corners could poke past concave fenders or spoiler gaps even though
    `exposed._ray_probes` insets vertices by 25%.
    """
    n_orig = len(cand_tris)
    if not n_orig:
        return np.zeros(0, dtype=np.float64)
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
    out = np.zeros(n_orig, dtype=np.float64)
    np.maximum.at(out, owner_idx, raw_miss)
    return out


def _compact_mesh(mesh: _MeshAccum, dropped: set[int]) -> _MeshAccum:
    if not dropped:
        return mesh
    out = _MeshAccum()
    remap: dict[int, int] = {}
    for ti, (tri, arch, ow) in enumerate(zip(mesh.tris, mesh.is_arch, mesh.is_outward_wall, strict=True)):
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
        out.is_outward_wall.append(ow)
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


def _batch_filter_meshes(meshes: list[_MeshAccum], occ_tris: np.ndarray) -> list[_MeshAccum]:
    """Filter multiple `_MeshAccum`s in two single-sided (`D3DCULL_CW`) ray passes.

    Step 1 filters wheel-well arch liners & inboard wheel-house walls (`is_arch`) against
    `occ_tris` on straight front/rear & steep overhead rays (`|d_x| < 0.15 | d_y > 0.75`).
    Step 2 filters all remaining non-arch walls, firewall, deep deck, and shallow fallback
    deck triangles against `occ_tris U keep_arch` across all 31 intact directions, then keeps
    each shallow fallback triangle only if its primary deep triangle was culled.
    """
    if not len(occ_tris) or not any(m.tris for m in meshes):
        return meshes
    all_dirs = _intact_ray_directions()
    # Strict straight-front / straight-rear / zenith rays (|d_x| < 0.15) so wheel-well arches
    # peeking out the nose/tail/top are culled without side-angled rays deleting the vertical
    # inboard wheel-house backing wall inside an enclosed wheel arch.
    non_side_m = np.abs(all_dirs[:, 0]) < 0.15
    non_side_dirs = all_dirs[non_side_m]

    arch_chunks, arch_own, na_chunks, na_own, pos_c, tri_c = _mesh_tri_groups(meshes)
    dropped_by_mesh: list[set[int]] = [set() for _ in meshes]
    if arch_chunks and len(non_side_dirs):
        packed_a = arch_chunks[0] if len(arch_chunks) == 1 else np.concatenate(arch_chunks, axis=0)
        hits_a = _ray_visibility_hits(packed_a, occ_tris, non_side_dirs, double_sided=False, check_corners=True)
        for idx in np.flatnonzero(hits_a > 0.0).tolist():
            mi, ti = arch_own[idx]
            dropped_by_mesh[mi].add(ti)

    if na_chunks:
        # When batching [fine_f, fine_r, coarse_f, coarse_r], use the coarse arch (indices 2, 3)
        # as the conservative self-occluder so anything occluded by it is occluded in both LODs.
        arch_src = range(2, len(meshes)) if len(meshes) == 4 else range(len(meshes))
        self_occ: list[np.ndarray] = [occ_tris]
        for mi in arch_src:
            if pos_c[mi] is None or tri_c[mi] is None:
                continue
            drop_m = dropped_by_mesh[mi]
            keep_a = [ti for ti, arch in enumerate(meshes[mi].is_arch) if arch and ti not in drop_m]
            if keep_a:
                self_occ.append(pos_c[mi][tri_c[mi][keep_a]])
        occ_step2 = self_occ[0] if len(self_occ) == 1 else np.concatenate(self_occ, axis=0)
        packed_na = na_chunks[0] if len(na_chunks) == 1 else np.concatenate(na_chunks, axis=0)
        hits_na = _ray_visibility_hits(packed_na, occ_step2, all_dirs, double_sided=False, check_corners=True)
        for idx in np.flatnonzero(hits_na > 0.0).tolist():
            mi, ti = na_own[idx]
            dropped_by_mesh[mi].add(ti)

    for m, drop_m in zip(meshes, dropped_by_mesh, strict=True):
        for fi, pi in m.fallback_of.items():
            if pi not in drop_m:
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


def _interp_grid(g0: Grid2D, g1: Grid2D, frac: float) -> Grid2D:
    """Linearly interpolate finite cells between `f=0` and `f=1` grids (crush is linear in `f`)."""
    fin0 = np.isfinite(g0.data)
    fin1 = np.isfinite(g1.data)
    data = np.where(fin0 & fin1, (1.0 - frac) * g0.data + frac * g1.data, np.where(fin1, g1.data, g0.data))
    return Grid2D(g0.o0, g0.o1, g0.cell, g0.n0, g0.n1, data)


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


def _rasterize_crushed_samples(
    c_pts: np.ndarray,
    pnrm: np.ndarray,
    c_lf: np.ndarray,
    c_lr: np.ndarray,
    env: CoreEnvelope,
) -> CrushedShellGrids:
    """Rasterize pre-sampled crushed end-zone points + crushed lamps into `CrushedShellGrids`."""
    (ox, nx), (oy, ny), (oz, nz) = _make_grid_bounds(env.box)
    y_ceil_raw = _rasterize_max(c_pts, 0, 2, 1, ox, nx, oz, nz)
    m_zf = (c_pts[:, 2] >= env.z_nose_cut) & (pnrm[:, 2] > 0.25) if len(c_pts) else np.zeros(0, dtype=bool)
    z_front_inner = _rasterize_min(c_pts[m_zf], 0, 1, 2, ox, nx, oy, ny)
    if len(c_lf):
        lf_pts = _fast_sample_tris(c_lf, GRID_CELL)
        lf_grid = _rasterize_min(lf_pts, 0, 1, 2, ox, nx, oy, ny)
        lf_ok = np.isfinite(lf_grid.data)
        z_front_inner.data[lf_ok] = np.minimum(z_front_inner.data[lf_ok], lf_grid.data[lf_ok] - MARGIN_LAMP)
    m_zr = (c_pts[:, 2] <= env.z_tail_cut) & (pnrm[:, 2] < -0.25) if len(c_pts) else np.zeros(0, dtype=bool)
    z_rear_inner = _rasterize_max(c_pts[m_zr], 0, 1, 2, ox, nx, oy, ny)
    if len(c_lr):
        lr_pts = _fast_sample_tris(c_lr, GRID_CELL)
        lr_grid = _rasterize_max(lr_pts, 0, 1, 2, ox, nx, oy, ny)
        lr_ok = np.isfinite(lr_grid.data)
        z_rear_inner.data[lr_ok] = np.maximum(z_rear_inner.data[lr_ok], lr_grid.data[lr_ok] + MARGIN_LAMP)
    m_xp = (c_pts[:, 0] > 0.0) & (pnrm[:, 0] > 0.25) if len(c_pts) else np.zeros(0, dtype=bool)
    m_xn = (c_pts[:, 0] < 0.0) & (pnrm[:, 0] < -0.25) if len(c_pts) else np.zeros(0, dtype=bool)
    x_side_pos = _rasterize_max(c_pts[m_xp], 1, 2, 0, oy, ny, oz, nz)
    x_side_neg = _rasterize_min(c_pts[m_xn], 1, 2, 0, oy, ny, oz, nz)
    return CrushedShellGrids(_erode_ceil(y_ceil_raw), z_front_inner, z_rear_inner, x_side_pos, x_side_neg)


def _crushed_shell_grids(dmg, damage_field, env: CoreEnvelope, frac: float) -> CrushedShellGrids:
    """Return crushed outer-shell grids at `frac`.

    Rasterizes the `f = 1.0` crushed end-zone outer shell once per car (using `GRID_CELL`
    voxel-deduplicated end-zone samples cached on `CoreBaseEnvelope`), and derives intermediate
    `0 < frac < 1` grids by linearly interpolating `f = 0` and `f = 1` bounds since DSF crush
    displacement is linear in `f`.
    """
    field_key = 0 if getattr(dmg, "_host_free_mesh", False) else id(damage_field)
    key = (field_key, frac)
    hit = env.crushed_cache.get(key)
    if hit is not None:
        return hit
    if 0.0 < frac < 1.0:
        sh1 = _crushed_shell_grids(dmg, damage_field, env, 1.0)
        grids = CrushedShellGrids(
            _interp_grid(env.y_ceil, sh1.y_ceil, frac),
            _interp_grid(env.z_front_inner, sh1.z_front_inner, frac),
            _interp_grid(env.z_rear_inner, sh1.z_rear_inner, frac),
            _interp_grid(env.x_side_pos, sh1.x_side_pos, frac),
            _interp_grid(env.x_side_neg, sh1.x_side_neg, frac),
        )
        env.crushed_cache[key] = grids
        return grids
    ez = env.crush_ez_samples
    if ez is not None:
        ez_pts, ez_nrm, ez_roles, ez_pairs = ez
        disps = env.crushed_disp_cache.get(field_key)
        if disps is None:
            disps = (
                _pts_disp_full(dmg, damage_field, ez_pts, ez_pairs, ez_roles),
                _tris_disp_full(dmg, damage_field, env.lamp_front_tris, env.lamp_front_pairs, env.lamp_front_roles),
                _tris_disp_full(dmg, damage_field, env.lamp_rear_tris, env.lamp_rear_pairs, env.lamp_rear_roles),
            )
            env.crushed_disp_cache[field_key] = disps
        grids = _rasterize_crushed_samples(
            ez_pts + frac * disps[0],
            ez_nrm,
            env.lamp_front_tris + frac * disps[1],
            env.lamp_rear_tris + frac * disps[2],
            env,
        )
        env.crushed_cache[key] = grids
        return grids
    end_tris, end_pairs, end_roles = _end_zone_outer_slice(env)
    disps = env.crushed_disp_cache.get(field_key)
    if disps is None:
        disps = (
            _tris_disp_full(dmg, damage_field, end_tris, end_pairs, end_roles),
            _tris_disp_full(dmg, damage_field, env.lamp_front_tris, env.lamp_front_pairs, env.lamp_front_roles),
            _tris_disp_full(dmg, damage_field, env.lamp_rear_tris, env.lamp_rear_pairs, env.lamp_rear_roles),
        )
        env.crushed_disp_cache[field_key] = disps
    c_outer = end_tris + frac * disps[0]
    c_lf = env.lamp_front_tris + frac * disps[1]
    c_lr = env.lamp_rear_tris + frac * disps[2]
    y_ceil_raw, _, z_f, z_r, x_p, x_n, _, _ = _build_shell_grids(
        c_outer, c_lf, c_lr, env.box, env.z_nose_cut, env.z_tail_cut, compute_floor=False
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
    y_floor_min = _car_floor_lo(env)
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
            valid &= ~(inb & (pf[:, 2] < env.z_front_firewall - 0.002))
        else:
            zr = sh.z_rear_inner.sample_arr(pf[:, 0], pf[:, 1])
            valid &= ~(np.isfinite(zr) & (pf[:, 2] < zr + 0.001))
            valid &= ~(inb & (pf[:, 2] > env.z_rear_bulkhead + 0.002))
        for hx, hy, hz, rad, hw in real_cyls:
            in_x = np.abs(pf[:, 0] - hx) < hw
            in_r = np.hypot(pf[:, 1] - hy, pf[:, 2] - hz) < rad
            valid &= ~(in_x & in_r)
    return valid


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

    Checks ceiling `y_ceil`, front/rear Z, lateral `x_side_pos/neg`, cabin bulkheads, and rigid
    tyre cylinders across `f in {0.0, 0.25, 0.5, 0.75, 1.0}`, guaranteeing 0.0 mm poke-through
    and 0.0 mm tyre penetration.
    """
    real_cyls = [(w.hx, w.hy, w.hz, w.radius + 0.002, w.half_width + 0.002) for w in env.wheels]
    y_floor_min = _car_floor_lo(env)
    p0_q = np.clip(np.rint(p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
    bp_s, bn_s = _side_bounded_masks(env, p0_safe)
    bp_q, bn_q = _side_bounded_masks(env, p0_q)
    bounded_p = bp_s | bp_q
    bounded_n = bn_s | bn_q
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
        xp = sh.x_side_pos.sample_arr(pf[:, 1], pf[:, 2])
        bad_xp = bounded_p & np.isfinite(xp) & (pf[:, 0] > xp - MARGIN_CRUSH)
        if bad_xp.any():
            bi = np.flatnonzero(bad_xp)
            req_x = p0_safe[bi, 0] + ((xp[bi] - MARGIN_CRUSH) - p0_safe[bi, 0]) / frac
            cand[bi, 0] = np.minimum(cand[bi, 0], np.maximum(0.0, req_x))
            changed = True
        xn = sh.x_side_neg.sample_arr(pf[:, 1], pf[:, 2])
        bad_xn = bounded_n & np.isfinite(xn) & (pf[:, 0] < xn + MARGIN_CRUSH)
        if bad_xn.any():
            bi = np.flatnonzero(bad_xn)
            req_x = p0_safe[bi, 0] + ((xn[bi] + MARGIN_CRUSH) - p0_safe[bi, 0]) / frac
            cand[bi, 0] = np.maximum(cand[bi, 0], np.minimum(0.0, req_x))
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

    enc_in_x = [_wheel_inboard_x(w) for wi, w in enumerate(env.wheels) if env.enclosed[wi][0]]
    tub_x_lim = (min(enc_in_x) - 0.02) if enc_in_x else 0.40
    p1_q = p1.astype("<f2").astype(np.float64)
    valid = _validate_quantized_verts(
        env, shells, p0_q, p1_q, bounded_p, bounded_n, real_cyls, tub_x_lim, is_front=is_front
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


# --- 7. Post-quantization winding/degenerate cleanup & public entry point -------


def _tri_cross(pts: np.ndarray, a: int, b: int, c: int) -> np.ndarray:
    return np.cross(pts[b] - pts[a], pts[c] - pts[a])


def _try_pull_flipping_tri(
    vs: tuple[int, int, int],
    inc: set[int],
    surv: list[tuple[int, int, int]],
    cr0_list: list[np.ndarray],
    p0_safe: np.ndarray,
    p1_out: np.ndarray,
    p1_q: np.ndarray,
    check_verts_fn,
) -> bool:
    """Try pulling `p1` toward `p0_safe` on `vs` so every incident tri stays unflipped and valid."""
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
            0.5 * float(np.linalg.norm(ncr1)) > 1e-10 and float(np.dot(ncr1, cr0_list[nti])) > 0.0
            for nti in inc
            for ncr1 in (_tri_cross(p1_q, *surv[nti]),)
        )
        if ok_inc:
            p1_out[v_list] = cand_raw
            return True
        p1_q[v_list] = saved_q
    return False


def _clean_quantized_tris(
    p0_safe: np.ndarray,
    p1: np.ndarray,
    n0: np.ndarray,
    valid_v: np.ndarray,
    tris: list[tuple[int, int, int]],
    check_verts_fn=None,
) -> tuple[np.ndarray, list[tuple[int, int, int]]]:
    """Eliminate degenerate or inverted triangles at quantized `(p0_q, p1_q)` precision.

    1. Drops any triangle with an invalid vertex, quantized `p0_q` area `<= 1e-10`, or flipped
       winding relative to `n0` (`dot(unit_cr0, n0) <= 0.05` so 8-bit normal encoding never flips).
    2. For any triangle that flips or collapses between `p0_q` and `p1_q`, pulls `p1` toward
       `p0_safe` on its vertices (`alpha in {0.5, 0.25, 0.0}`) if all incident triangles stay
       unflipped and `check_verts_fn` remains valid; otherwise drops the flipping triangle.
    """
    p1_out = p1.copy()
    if not tris:
        return p1_out, []
    p0_q = np.clip(np.rint(p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
    p1_q = p1_out.astype("<f2").astype(np.float64)

    t_arr = np.asarray(tris, dtype=np.int64)
    v_ok = valid_v[t_arr[:, 0]] & valid_v[t_arr[:, 1]] & valid_v[t_arr[:, 2]]
    cr0_all = np.cross(p0_q[t_arr[:, 1]] - p0_q[t_arr[:, 0]], p0_q[t_arr[:, 2]] - p0_q[t_arr[:, 0]])
    ln0_all = np.sqrt((cr0_all * cr0_all).sum(axis=1))
    safe_ln0 = np.where(ln0_all > 1e-12, ln0_all, 1.0)
    dot0_all = ((cr0_all / safe_ln0[:, None]) * n0[t_arr[:, 0]]).sum(axis=1)
    keep0 = np.flatnonzero(v_ok & (0.5 * ln0_all > 1e-10) & (dot0_all > 0.05))
    if not len(keep0):
        return p1_out, []

    surv = [tris[i] for i in keep0.tolist()]
    cr0_arr = cr0_all[keep0]
    t_surv = t_arr[keep0]
    cr1_arr = np.cross(p1_q[t_surv[:, 1]] - p1_q[t_surv[:, 0]], p1_q[t_surv[:, 2]] - p1_q[t_surv[:, 0]])
    ln1_arr = np.sqrt((cr1_arr * cr1_arr).sum(axis=1))
    bad1 = np.flatnonzero((0.5 * ln1_arr <= 1e-10) | ((cr1_arr * cr0_arr).sum(axis=1) <= 0.0))
    if not len(bad1):
        return p1_out, surv

    vert_tris: dict[int, list[int]] = defaultdict(list)
    for ti, (a, b, c) in enumerate(surv):
        vert_tris[a].append(ti)
        vert_tris[b].append(ti)
        vert_tris[c].append(ti)
    cr0_list = [cr0_arr[i] for i in range(len(surv))]
    alive = [True] * len(surv)
    for ti in bad1.tolist():
        if not alive[ti]:
            continue
        vs = surv[ti]
        cr1 = _tri_cross(p1_q, *vs)
        if 0.5 * float(np.linalg.norm(cr1)) > 1e-10 and float(np.dot(cr1, cr0_list[ti])) > 0.0:
            continue
        inc = {nti for v in vs for nti in vert_tris[v] if alive[nti]}
        if not _try_pull_flipping_tri(vs, inc, surv, cr0_list, p0_safe, p1_out, p1_q, check_verts_fn):
            alive[ti] = False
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
) -> _PreparedCoreData | None:
    if not mesh.tris:
        return None
    p0 = np.asarray(mesh.pos, dtype=np.float64)
    n0 = np.asarray(mesh.nrm, dtype=np.float64)
    p0_safe, p1, valid_v = compute_clamped_crush(dmg, damage_field, env, p0, n0, pair, is_front=is_front)

    real_cyls = [(w.hx, w.hy, w.hz, w.radius + 0.002, w.half_width + 0.002) for w in env.wheels]
    enc_in_x = [_wheel_inboard_x(w) for wi, w in enumerate(env.wheels) if env.enclosed[wi][0]]
    tub_x_lim = (min(enc_in_x) - 0.02) if enc_in_x else 0.40
    p0_q_all = np.clip(np.rint(p0_safe * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
    bp_s, bn_s = _side_bounded_masks(env, p0_safe)
    bp_q, bn_q = _side_bounded_masks(env, p0_q_all)
    bounded_p = bp_s | bp_q
    bounded_n = bn_s | bn_q
    shells = [
        (0.25, _crushed_shell_grids(dmg, damage_field, env, 0.25)),
        (0.5, _crushed_shell_grids(dmg, damage_field, env, 0.5)),
        (0.75, _crushed_shell_grids(dmg, damage_field, env, 0.75)),
        (1.0, _crushed_shell_grids(dmg, damage_field, env, 1.0)),
    ]

    def _check_sub(v_idx: np.ndarray, p1_q_sub: np.ndarray) -> np.ndarray:
        return _validate_quantized_verts(
            env,
            shells,
            p0_q_all[v_idx],
            p1_q_sub,
            bounded_p[v_idx],
            bounded_n[v_idx],
            real_cyls,
            tub_x_lim,
            is_front=is_front,
        )

    p1, kept_tris = _clean_quantized_tris(p0_safe, p1, n0, valid_v, mesh.tris, check_verts_fn=_check_sub)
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
    if prepared is None or not prepared.tris or material not in builder.layout:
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


def _get_filtered_meshes(dmg, env: CoreEnvelope, *, with_vista: bool, fine: bool) -> tuple[_MeshAccum, _MeshAccum]:
    mesh_cache = getattr(dmg, "_inner_core_mesh_cache", None)
    if not isinstance(mesh_cache, dict):
        mesh_cache = {}
        with contextlib.suppress(AttributeError):
            dmg._inner_core_mesh_cache = mesh_cache
    mkey = (with_vista, fine)
    hit = mesh_cache.get(mkey)
    if hit is not None:
        return hit
    # On the first fine pass (mask=4), pre-batch the coarse vista-free pair (mask=8/16) in
    # the exact same single 31-direction ray pass so occ_tris is projected once per car.
    if fine and (False, False) not in mesh_cache:
        f_fine, r_fine = _build_unfiltered_pair(env, fine=True)
        env_coarse = env if not with_vista else _get_env(dmg, with_vista=False)
        if env_coarse is not None:
            f_coarse, r_coarse = _build_unfiltered_pair(env_coarse, fine=False)
            ff, rf, fc, rc = _batch_filter_meshes([f_fine, r_fine, f_coarse, r_coarse], env.occ_tris)
            mesh_cache[mkey] = (ff, rf)
            mesh_cache[(False, False)] = (fc, rc)
            return ff, rf
    f_m, r_m = _build_unfiltered_pair(env, fine=fine)
    ff, rf = _batch_filter_meshes([f_m, r_m], env.occ_tris)
    mesh_cache[mkey] = (ff, rf)
    return ff, rf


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
    env = _get_env(dmg, with_vista=with_vista)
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
    field_key = 0 if getattr(dmg, "_host_free_mesh", False) else id(damage_field)
    emit_cache = getattr(dmg, "_inner_core_emit_cache", None)
    if not isinstance(emit_cache, dict):
        emit_cache = {}
        with contextlib.suppress(AttributeError):
            dmg._inner_core_emit_cache = emit_cache

    ekey = (with_vista, fine, field_key, front_pair, rear_pair)
    prepared_pair = emit_cache.get(ekey)
    if prepared_pair is None:
        front_mesh, rear_mesh = _get_filtered_meshes(dmg, env, with_vista=with_vista, fine=fine)
        prep_f = _prepare_core_data(dmg, damage_field, env, front_mesh, front_pair, is_front=True)
        prep_r = _prepare_core_data(dmg, damage_field, env, rear_mesh, rear_pair, is_front=False)
        prepared_pair = (prep_f, prep_r)
        emit_cache[ekey] = prepared_pair

    n_front = _encode_prepared_sub(dmg, builder, panel_subs, prepared_pair[0], front_pair, material)
    n_rear = _encode_prepared_sub(dmg, builder, panel_subs, prepared_pair[1], rear_pair, material)
    counts = {"front_tris": n_front, "rear_tris": n_rear, "total_tris": n_front + n_rear}
    rep = getattr(dmg, "report", None)
    if isinstance(rep, dict):
        rep.setdefault("inner_core", {})[str(mask)] = counts
    return counts
