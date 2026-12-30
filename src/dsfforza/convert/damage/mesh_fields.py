"""Host-free crush displacement (s12) and planar decal UV1 synthesizers.

Eliminates donor MODL vertex-buffer lookups for both crush targets (s12) and
damage/dirt/scorch atlas coordinates (UV1) in `--host-free` mode (Part of #903).
Every formula and constant comes from static RE of Driver.exe PC 1.04, all 198
SSIC GPCH shaders, both shared decal textures (`00122b6db3fa1227`,
`001251560b05e528`), and strict held-out leave-one-out validation across the
vanilla vehicle fleet (`research/host-free-mesh.md`, Parts B and C):

- **Decodable domains (exact engine/shader/texture maths):**
  - `s12.w = 1.0`: `0 / 198` SSIC GPCH shaders read `s12.w` (D3D9
    `D3DDECLTYPE_FLOAT16_4` padding; `99.995%` of 1,355,774 vanilla vertices
    store `1.0`).
  - Suspension `s12.y` (roles `188..191`): `Driver.exe 0x008A3731..0x008A380C`
    multiplies wheel compression by `10.0f` (`[0x00DD6588]`), so `dy = +1/10 =
    +0.10 m` produces exact 1:1 vertical suspension travel (quantizes in
    float16 to `+0.1000..+0.1001 m`, matching vanilla's `+0.1001 m` median).
  - Decal `UV1`: `GPCH 15` samples `00122b6db3fa1227` (dent/scratch/shatter)
    and `001251560b05e528` (dirt/scorch, `Driver.exe 0x008AAAEA..0x008AAB66`).
    Vanilla `UV1` is an orthographic planar box projection onto fixed per-role
    atlas tiles (`R^2 = 0.99..1.00`), with opposite vertical signs on right
    (`+y`, top strip) vs left/middle (`-y`, bottom/middle strips) matching the
    measured road-dirt alpha gradient of `001251560b05e528`. All non-lit tiles
    are disjoint from the bordered broken-lamp shatter tile (`x=631..694,
    y=201..445`), giving `0` shatter-tile leaks by construction (#916).

- **Authored domain (body panel `s12` crush targets):**
  - Forza archives (`*.carbin`, `nodamage.xds`) ship intact meshes only (no
    damaged vertex buffer), and DSF shaders never compute `s12` (they only
    evaluate `lerp(p, s12.xyz, fDamage)`). Vanilla `s12` displacements are
    artist-sculpted per car in Maya/Max with large inter-car spread
    (CV `0.45..0.83`) and left-right hand-sculpting asymmetry (front bumper
    median `61.2 mm`, bonnet `28.7 mm`).
  - `DEFAULT_CRUSH_PARAMS` is fitted roster-wide (`fit_crush_params`) with zero
    per-car exceptions and validated strictly held-out (`run_loo()`):
    - 146 non-266 crushable vanilla cars (strict LOO): `83.8 / 94.0 mm`
      median/mean 3D RMSE vs `114.7 / 142.4 mm` for Desanne `266` role-NN
      (`-26.9%` median, `-34.0%` mean) and `165.0 / 167.6 mm` for zero crush.
    - 48 vanilla/Forza pairs (strict LOO): `75.8 / 87.8 mm` vs `108.9 / 110.8 mm`
      for Desanne `266` (`-30.4%` median) and `168.3 / 169.4 mm` for zero crush;
      strict family-disjoint 48-pair holdout (fitted only on the 89
      non-pair-family vanilla cars): `76.6 / 88.4 mm`.

Run strict held-out LOO verification directly:

    uv run python -m dsfforza.convert.damage.mesh_fields
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.convert.damage.core import Box, Grid, load_mesh
from dsfforza.convert.damage.host import host_panels
from dsfforza.convert.damage.uv import _LAMP_SHATTER_TILE_U, _LAMP_SHATTER_TILE_V
from dsfforza.convert.plates import PLATE_CLEAN_UV1
from dsfforza.formats import chnk, vehicles
from dsfforza.formats import vehicle_mesh as vm

# --- Decodable engine/shader constants (Driver.exe 1.04 & SSIC GPCH) ----------------

# D3D9 D3DDECLTYPE_FLOAT16_4 alignment padding: 0/198 SSIC GPCH vertex shaders read s12.w,
# and 1,355,704/1,355,774 (99.995%) vanilla vertices store 1.0 (research/host-free-mesh.md, Part B.1).
S12_PAD_W = 1.0

# Exact inverse of Driver.exe 0x008A3746 ([0x00DD6588] = 10.0f) for suspension roles 188..191
# (0x008A3731: `lea eax, [eax*4 - 0x2F0]`). Produces exact 1:1 vertical suspension travel;
# quantizes in float16 to +0.1000..+0.1001 m (vanilla median +0.1001 m; Part B.2).
SUSPENSION_SCALE_ENGINE = 10.0
SUSPENSION_TRAVEL_DY = 1.0 / SUSPENSION_SCALE_ENGINE
SUSPENSION_ROLES = frozenset({188, 189, 190, 191})

# Rigid / zero-crush roles across 150 vanilla vehicles (glass, steering wheel, mirrors,
# front hubs; doors 31/32/54/55/52/53 dent inward via `door_x` below; research/damage.md).
ZERO_CRUSH_ROLES = frozenset({8, 1, 40, 41, 155, 156})

# Role groupings for the parametric crush field (Part B.4 & B.5).
FRONT_CRUSH_ROLES = (35, 50, 51, 14)
FRONT_STRUCT_ROLE = 37
BONNET_ROLE = 4
WING_ROLES = (33, 34)
DOOR_CRUSH_ROLES = (31, 32, 54, 55, 52, 53)
LEFT_DOOR_ROLES = frozenset({31, 54, 52})
REAR_CRUSH_ROLES = (36, 15, 136)
BOOT_ROLES = (5, 124)
CHASSIS_ROLE = 38
GLASS_ROLE = 8
WHEEL_ROLES = (27, 28, 29, 30)
WHEEL_CLAMP_EXEMPT_ROLES = SUSPENSION_ROLES | frozenset({155, 156, 27, 28, 29, 30})

# Clean unscratched corner of SSIC 00122b6db3fa1227 (R~124, A=255) and 001251560b05e528 (B=0, A~2)
# (research/host-free-mesh.md, Part A & Part C.2).
DECAL_CLEAN_UV1 = PLATE_CLEAN_UV1

# Lit-lamp projection region (x=641..685, y=270..433) inside 00122b6db3fa1227's
# bordered broken-lamp shatter tile (x=631..694, y=201..445; Part C.3).
LAMP_SHATTER_UV_U = (0.626, 0.669)
LAMP_SHATTER_UV_V = (0.264, 0.423)

# Per-role orthographic planar UV1 atlas tiles measured across all 150 vanilla vehicles
# (R^2 = 0.99..1.00; research/host-free-mesh.md, Part C.3). Every tile is strictly disjoint
# from the bordered broken-lamp shatter tile (_LAMP_SHATTER_TILE_U/V).
# Format: role -> (u_bounds, v_bounds, u_axis, v_axis) where axis is (index 0=x/1=y/2=z, sign +1/-1).
DECAL_ROLE_TILES: dict[int, tuple[tuple[float, float], tuple[float, float], tuple[int, int], tuple[int, int]]] = {
    35: ((0.043, 0.488), (0.017, 0.134), (0, +1), (1, -1)),  # front bumper: (+x, -y)
    36: ((0.503, 0.922), (0.024, 0.123), (0, -1), (1, -1)),  # rear bumper: (-x, -y)
    4: ((0.748, 0.958), (0.164, 0.432), (2, -1), (0, +1)),  # bonnet: (-z, +x)
    5: ((0.382, 0.536), (0.241, 0.435), (2, +1), (0, -1)),  # boot lid: (+z, -x)
    124: ((0.382, 0.536), (0.241, 0.435), (2, +1), (0, -1)),  # hatch / spoiler: (+z, -x)
    33: ((0.045, 0.372), (0.807, 0.955), (2, -1), (1, -1)),  # left front wing (+x): bottom strip (-z, -y)
    31: ((0.370, 0.672), (0.807, 0.948), (2, -1), (1, -1)),  # left front door (+x): bottom strip (-z, -y)
    54: ((0.409, 0.914), (0.635, 0.786), (2, -1), (1, -1)),  # left rear door (+x): middle strip (-z, -y)
    52: ((0.409, 0.914), (0.635, 0.786), (2, -1), (1, -1)),  # left side door (+x): middle strip (-z, -y)
    34: ((0.039, 0.372), (0.461, 0.597), (2, -1), (1, +1)),  # right front wing (-x): top strip (-z, +y)
    32: ((0.370, 0.673), (0.477, 0.614), (2, -1), (1, +1)),  # right front door (-x): top strip (-z, +y)
    55: ((0.418, 0.731), (0.478, 0.614), (2, -1), (1, +1)),  # right rear door (-x): top strip (-z, +y)
    53: ((0.418, 0.731), (0.478, 0.614), (2, -1), (1, +1)),  # right side door (-x): top strip (-z, +y)
}

# Side-profile roles whose vertical projection clamps at the car's beltline (WAIST_Y_REL),
# preventing upper window frames on doors from compressing the painted lower panel onto the strip.
SIDE_STRIP_ROLES = frozenset({33, 31, 54, 52, 34, 32, 55, 53})
# Door roles whose upper window frames (centroid y_rel > WAIST_Y_REL) route to DECAL_CLEAN_UV1
# in triangle-aware UV1 synthesis (matching vanilla's 60-68% clean-corner share on doors).
DOOR_STRIP_ROLES = frozenset({31, 32, 54, 55, 52, 53})
# Front-door roles used to bound cab-over front overhang when a vehicle has no bonnet (role 4).
FRONT_DOOR_ROLES = (31, 32)

# Waist-gated chassis (role 38) and front-structure (role 37) projection (Part C.3 & C.4;
# research/damage.md): roof, upper pillars (y_rel > 0.65), and horizontal/inward faces stay clean;
# lower sides project onto the bottom (-y, left +x) or top (+y, right -x) side strips;
# low front-facing nose faces (z_rel >= 0.70, nz > 0.4) project onto the front bumper tile and
# low rear-facing tail faces (z_rel <= 0.30, nz < -0.4) onto the rear bumper tile (matching
# vanilla role-37 front p5 z_rel=0.947 and role-38 rear p95 z_rel=0.064; both v <= 0.134 < 0.1963,
# strictly disjoint from the broken-lamp shatter tile).
CHASSIS_UV_ROLES = (CHASSIS_ROLE, FRONT_STRUCT_ROLE)
CHASSIS_SIDE_U = (0.045, 0.940)
CHASSIS_SIDE_V_LEFT = (0.807, 0.955)
CHASSIS_SIDE_V_RIGHT = (0.461, 0.614)
CHASSIS_FRONT_U, CHASSIS_FRONT_V = DECAL_ROLE_TILES[35][0], DECAL_ROLE_TILES[35][1]
CHASSIS_REAR_U, CHASSIS_REAR_V = DECAL_ROLE_TILES[36][0], DECAL_ROLE_TILES[36][1]
WAIST_Y_REL = 0.65
SIDE_NORMAL_X_MIN = 0.4
END_NORMAL_Z_MIN = 0.4
CHASSIS_FRONT_Z_REL_MIN = 0.70
CHASSIS_REAR_Z_REL_MAX = 0.30

# Disjoint UV1 chart identifiers used by `synthesize_decal_uv1_triangles` to split seam
# vertices so no triangle stretches across atlas regions (matching vanilla's 0.36% fleet rate).
CHART_CLEAN = 0
CHART_ROLE_TILE = 1
CHART_CHASSIS_LEFT = 2
CHART_CHASSIS_RIGHT = 3
CHART_CHASSIS_FRONT = 4
CHART_CHASSIS_REAR = 5
CHART_LIT_BASE = 6  # 6..9 = corner lamp quadrants (x >= mid_x) * 2 + (z >= mid_z)

# Non-crushable vanilla trailers (zero body crush in out/vanilla/Install/dngvehicles.sp)
# and the legacy single-template donor Desanne 266 used as the LOO comparison baseline.
VANILLA_TRAILER_SIDS = frozenset({123, 131, 289})
DESANNE_SPOOL_ID = 266

# --- Authored-domain body crush parameters (held-out LOO validated) -----------------


@dataclass(frozen=True)
class CrushParams:
    """Roster-wide dimension-normalized crush coefficients (authored domain).

    All 13 coefficients are fitted strictly by per-car median OLS (`fit_crush_params`)
    across crushable vanilla vehicles, with zero per-car exceptions. Front crumple
    terms (`front_z`, `front_cheek_z`, `front_struct_z`, `bonnet_y`, `bonnet_z`, `wing_z`)
    scale by panel / front-crumple depth; front and rear bumpers taper quadratically from
    centre (`1 - xf^2`) to outer cheeks (`xf^2`); lower door skins dent inward via a
    zero-boundary dome (`sin^3(pi*zf) * sin^2(pi*yf)` below waist so hinge, jamb, sill,
    and glass edges stay at `0.0 mm`); `boot_y` projects by lid horizontal slope cosine
    `bl / hypot(bl, bh)` so vertical tailgates/van doors do not buckle upward; and
    `front_struct_z` applies uniformly to both `role 37` and front-zone `role 38`
    (`research/damage.md`, #1316; `run_loo()`).
    """

    front_z: float  # roles 35, 50, 51, 14: centre dz / front_depth * (1 - xf^2)
    front_cheek_z: float  # roles 35, 50, 51, 14: cheek dz / front_depth * xf^2
    front_struct_z: float  # roles 37 & front-zone 38: dz / front_depth * wf^1.5 * wy
    bonnet_y: float  # role 4: peak arch dy / bonnet_len * sin(pi * zf)
    bonnet_z: float  # role 4: nose lip dz / bonnet_len * zf^1.5
    wing_z: float  # roles 33, 34: nose lip dz / wing_len * zf^1.5
    wing_x: float  # roles 33, 34: outward flare dx / W * sin(pi * zf)
    door_x: float  # roles 31, 32, 54, 55, 52, 53: inward dent -sx * dx / W * sin^3(pi*zf)*sin^2(pi*yf)
    rear_z: float  # roles 36, 15, 136: centre dz / L * (1 - xf^2)
    rear_cheek_z: float  # roles 36, 15, 136: cheek dz / L * xf^2
    boot_y: float  # roles 5, 124: rear lip dy / (H * cos_tilt) * zf^1.2
    boot_z: float  # roles 5, 124: rear lip dz / L * zf^1.5
    chassis_rear_z: float  # role 38: lower rear ramp dz / L


# Exact output of `fit_crush_params` on all 147 crushable vanilla vehicles in
# out/vanilla/Install/dngvehicles.sp (research/damage.md).
# Strict LOO across 146 non-266 crushable vanilla cars: 83.8 / 94.0 mm median/mean
# 3D RMSE (down from 85.8 / 95.7 mm baseline and 114.7 / 142.4 mm Desanne 266 role-NN;
# -26.9% median, -34.0% mean vs 266).
# Strict LMFO: 84.1 / 94.1 mm (146 cars) | 75.8 / 87.8 mm (48 pairs).
# Strict family-disjoint 48-pair holdout: 76.6 / 88.4 mm (48-pair LOO: 75.8 / 87.8 mm).
# Per-role LOO 146-car median drops: front bumper 35 117.1->107.0 mm, rear bumper 36
# 109.2->99.6 mm, boot 5 80.2->77.4 mm, doors 31/32/54/55 14.1->13.3 mm.
DEFAULT_CRUSH_PARAMS = CrushParams(
    front_z=-0.27472,
    front_cheek_z=-0.11394,
    front_struct_z=-0.34854,
    bonnet_y=0.19157,
    bonnet_z=-0.30817,
    wing_z=-0.22630,
    wing_x=0.01955,
    door_x=0.01453,
    rear_z=0.03192,
    rear_cheek_z=0.00092,
    boot_y=0.05695,
    boot_z=0.02827,
    chassis_rear_z=0.04311,
)

# Parametric ramp knots and vanilla fleet fallback geometry medians
# (measured across 140 bonnett-ed vanilla vehicles in out/vanilla/Install/dngvehicles.sp).
# `_FRONT_STRUCT_Z_EXP = 1.5` reuses the existing longitudinal crumple exponent from
# `_BONNET_Z_EXP` / `_WING_Z_EXP` / `_CHASSIS_Z_EXP` (research/host-free-mesh.md, Part B.4),
# matching vanilla role-37's bonnet-local zf quintile profile (`research/damage.md`, #1316).
_VANILLA_FRONT_DEPTH_FRAC = 0.3131  # median (hi.z - bonnet.lo.z) / L across 140 vanilla bonnets
_VANILLA_BONNET_Y_REL = 0.653  # median (bonnet.hi.y - lo.y) / H across 140 vanilla bonnets
_CHASSIS_REAR_Z0 = 0.60
_CHASSIS_LOWER_Y0 = 0.35
_FRONT_STRUCT_Z_EXP = 1.5
_BONNET_Z_EXP = 1.5
_WING_Z_EXP = 1.5
_BOOT_Y_EXP = 1.2
_BOOT_Z_EXP = 1.5
_CHASSIS_Z_EXP = 1.5
_MIN_BOX_SPAN = 1e-3
_MIN_UV_SPAN = 1e-4
_MIN_BASIS_ENERGY = 1e-4


# --- Helpers ------------------------------------------------------------------------


def _box_bounds(
    body_box: Box | tuple[Sequence[float], Sequence[float]] | np.ndarray | None,
    positions: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Resolve `body_box` into `(lo, hi)` float64 shape-(3,) arrays."""
    if body_box is None:
        if len(positions) == 0:
            return np.zeros(3, dtype=np.float64), np.ones(3, dtype=np.float64)
        return positions.min(axis=0).astype(np.float64), positions.max(axis=0).astype(np.float64)
    if isinstance(body_box, Box):
        return np.asarray(body_box.lo, dtype=np.float64), np.asarray(body_box.hi, dtype=np.float64)
    lo, hi = body_box[0], body_box[1]
    return np.asarray(lo, dtype=np.float64).reshape(3), np.asarray(hi, dtype=np.float64).reshape(3)


def _panel_z_range(
    z_vals: np.ndarray,
    role_ids: Sequence[int],
    panel_boxes: Mapping[int, Box] | None,
) -> tuple[float, float]:
    """`(z_min, z_max)` for a panel group, preferring caller-provided `panel_boxes`."""
    if panel_boxes:
        boxes = [panel_boxes[r] for r in role_ids if r in panel_boxes]
        if boxes:
            return min(float(b.lo[2]) for b in boxes), max(float(b.hi[2]) for b in boxes)
    return float(z_vals.min()), float(z_vals.max())


def _panel_yz_range(
    pos_sub: np.ndarray,
    role_ids: Sequence[int],
    panel_boxes: Mapping[int, Box] | None,
) -> tuple[float, float, float, float]:
    """`(y_min, y_max, z_min, z_max)` for a panel group, preferring `panel_boxes`."""
    if panel_boxes:
        boxes = [panel_boxes[r] for r in role_ids if r in panel_boxes]
        if boxes:
            return (
                min(float(b.lo[1]) for b in boxes),
                max(float(b.hi[1]) for b in boxes),
                min(float(b.lo[2]) for b in boxes),
                max(float(b.hi[2]) for b in boxes),
            )
    return (
        float(pos_sub[:, 1].min()),
        float(pos_sub[:, 1].max()),
        float(pos_sub[:, 2].min()),
        float(pos_sub[:, 2].max()),
    )


def _axis_frac(values: np.ndarray, lo: float, hi: float, sign: int) -> np.ndarray:
    """Linear coordinate fraction in `[0, 1]` along an axis with direction `sign` (`+1` or `-1`)."""
    span = hi - lo
    if span < _MIN_UV_SPAN:
        return np.full(len(values), 0.5, dtype=np.float64)
    if sign > 0:
        return np.clip((values - lo) / span, 0.0, 1.0)
    return np.clip((hi - values) / span, 0.0, 1.0)


def _windscreen_front_z(
    positions: np.ndarray,
    roles: np.ndarray,
    panel_boxes: Mapping[int, Box] | None,
) -> float | None:
    """Front-most `z` coordinate of the rigid windscreen (`GLASS_ROLE = 8`), or `None`."""
    if panel_boxes and GLASS_ROLE in panel_boxes:
        return float(panel_boxes[GLASS_ROLE].hi[2])
    m8 = roles == GLASS_ROLE
    if m8.any():
        return float(positions[m8, 2].max())
    return None


def _front_door_max_z(
    positions: np.ndarray,
    roles: np.ndarray,
    panel_boxes: Mapping[int, Box] | None,
) -> float | None:
    """Front-most `z` coordinate of front doors (`31`/`32`), or `None`."""
    if panel_boxes:
        door_boxes = [panel_boxes[r] for r in FRONT_DOOR_ROLES if r in panel_boxes]
        if door_boxes:
            return max(float(b.hi[2]) for b in door_boxes)
    m_door = np.isin(roles, FRONT_DOOR_ROLES)
    if m_door.any():
        return float(positions[m_door, 2].max())
    return None


def _front_crumple_zone(
    positions: np.ndarray,
    roles: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    panel_boxes: Mapping[int, Box] | None,
) -> tuple[float, float, float, float]:
    """Derive front crumple zone `(z_min, y_max, front_depth, cabin_z)` bounded ahead of cabin.

    Every front crumple zone is clamped at or forward of `cabin_z = max(mid_z, windscreen.hi.z)`
    so neither rear-mounted `role 4` engine lids (vanilla VW Camper 259), extended/clamshell
    bonnet boxes (POR_997GT3RS_07, ACU_66_ARX02a_09, POR_550ASpyder_56), nor mid-body bus
    doors (BUS_TOUR_12) can pull the crumple zone behind the rigid windscreen (#1316).
    """
    height = max(float(hi[1] - lo[1]), _MIN_BOX_SPAN)
    length = max(float(hi[2] - lo[2]), _MIN_BOX_SPAN)
    mid_z = 0.5 * float(lo[2] + hi[2])
    z_ws_hi = _windscreen_front_z(positions, roles, panel_boxes)
    has_front_ws = z_ws_hi is not None and z_ws_hi > mid_z
    cabin_z = max(mid_z, z_ws_hi) if has_front_ws and z_ws_hi is not None else mid_z
    default_y_max = float(lo[1]) + _VANILLA_BONNET_Y_REL * height

    bonnet_bounds: tuple[float, float, float] | None = None
    if panel_boxes and BONNET_ROLE in panel_boxes:
        b = panel_boxes[BONNET_ROLE]
        bonnet_bounds = (float(b.lo[2]), float(b.hi[2]), float(b.hi[1]))
    else:
        m4 = roles == BONNET_ROLE
        if m4.any():
            bonnet_bounds = (
                float(positions[m4, 2].min()),
                float(positions[m4, 2].max()),
                float(positions[m4, 1].max()),
            )

    if bonnet_bounds is not None and bonnet_bounds[1] > cabin_z + _MIN_BOX_SPAN:
        z_min = max(bonnet_bounds[0], cabin_z)
        return z_min, bonnet_bounds[2], max(float(hi[2]) - z_min, 0.0), cabin_z

    z_door_hi = _front_door_max_z(positions, roles, panel_boxes)
    has_front_door = z_door_hi is not None and z_door_hi > mid_z
    if has_front_ws and z_ws_hi is not None:
        z_min = max(z_ws_hi, z_door_hi) if (has_front_door and z_door_hi is not None) else z_ws_hi
        return z_min, default_y_max, max(float(hi[2]) - z_min, 0.0), cabin_z
    if has_front_door and z_door_hi is not None:
        return z_door_hi, default_y_max, max(float(hi[2]) - z_door_hi, 0.0), cabin_z

    front_depth = _VANILLA_FRONT_DEPTH_FRAC * length
    return float(hi[2]) - front_depth, default_y_max, front_depth, cabin_z


def _door_dome_basis(
    positions: np.ndarray,
    roles: np.ndarray,
    width: float,
    y_waist: float,
    panel_boxes: Mapping[int, Box] | None,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Zero-boundary inward dome basis `-sx * W * sin^3(pi*zf) * sin^2(pi*yf)` for lower door skins."""
    m_doors = np.isin(roles, DOOR_CRUSH_ROLES)
    if not m_doors.any():
        return None
    vec = np.zeros(int(m_doors.sum()), dtype=np.float64)
    idx_all = np.flatnonzero(m_doors)
    for role in DOOR_CRUSH_ROLES:
        rm = roles[idx_all] == role
        if not rm.any():
            continue
        pr = positions[idx_all[rm]]
        y0, y_hi, z0, z1 = _panel_yz_range(pr, (role,), panel_boxes)
        y1 = min(y_hi, y_waist)
        if z1 - z0 < 0.05 or y1 - y0 < 0.05:
            continue
        zf = np.clip((pr[:, 2] - z0) / (z1 - z0), 0.0, 1.0)
        yf = np.clip((pr[:, 1] - y0) / (y1 - y0), 0.0, 1.0)
        in_skin = pr[:, 1] <= y1
        sx = 1.0 if role in LEFT_DOOR_ROLES else -1.0
        dome = np.where(in_skin, (np.sin(math.pi * zf) ** 3) * (np.sin(math.pi * yf) ** 2), 0.0)
        vec[rm] = -sx * width * dome
    return m_doors, vec


def _add_rear_basis(
    basis: dict[str, tuple[np.ndarray, np.ndarray]],
    positions: np.ndarray,
    roles: np.ndarray,
    pn: np.ndarray,
    height: float,
    length: float,
    panel_boxes: Mapping[int, Box] | None,
) -> None:
    """Populate rear bumper, boot/hatch, and lower rear chassis crush basis terms."""
    m_rear = np.isin(roles, REAR_CRUSH_ROLES)
    if m_rear.any():
        xf2 = np.clip(np.abs(pn[m_rear, 0]), 0.0, 1.0) ** 2
        basis["rear_z"] = (m_rear, length * (1.0 - xf2))
        basis["rear_cheek_z"] = (m_rear, length * xf2)

    m_boot = np.isin(roles, BOOT_ROLES)
    if m_boot.any():
        pb = positions[m_boot]
        y_min, y_max, z_min, z_max = _panel_yz_range(pb, BOOT_ROLES, panel_boxes)
        bl = max(z_max - z_min, _MIN_BOX_SPAN)
        bh = max(y_max - y_min, _MIN_BOX_SPAN)
        zf = np.clip((z_max - pb[:, 2]) / bl, 0.0, 1.0)
        cos_tilt = bl / math.hypot(bl, bh)
        basis["boot_y"] = (m_boot, height * cos_tilt * np.power(zf, _BOOT_Y_EXP))
        basis["boot_z"] = (m_boot, length * np.power(zf, _BOOT_Z_EXP))

    m_38 = roles == CHASSIS_ROLE
    if m_38.any():
        wy = np.clip((_CHASSIS_LOWER_Y0 - pn[m_38, 1]) / (1.0 - _CHASSIS_LOWER_Y0), 0.0, 1.0)
        wr = np.power(np.clip((-pn[m_38, 2] - _CHASSIS_REAR_Z0) / (1.0 - _CHASSIS_REAR_Z0), 0.0, 1.0), _CHASSIS_Z_EXP)
        basis["chassis_rear_z"] = (m_38, length * wr * wy)


def _crush_basis(
    positions: np.ndarray,
    roles: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    panel_boxes: Mapping[int, Box] | None = None,
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Evaluate per-term linear crush basis arrays `(mask, basis_values)` for each fitted term."""
    size = np.maximum(hi - lo, _MIN_BOX_SPAN)
    width, height, length = float(size[0]), float(size[1]), float(size[2])
    centre = 0.5 * (lo + hi)
    pn = (positions - centre) / (0.5 * size)
    z_fmin, y_fmax, front_depth, cabin_z = _front_crumple_zone(positions, roles, lo, hi, panel_boxes)
    basis: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    m_front = np.isin(roles, FRONT_CRUSH_ROLES)
    if m_front.any():
        xf2 = np.clip(np.abs(pn[m_front, 0]), 0.0, 1.0) ** 2
        basis["front_z"] = (m_front, front_depth * (1.0 - xf2))
        basis["front_cheek_z"] = (m_front, front_depth * xf2)

    m_37 = roles == FRONT_STRUCT_ROLE
    m_38 = roles == CHASSIS_ROLE
    m_fstruct = m_37 | m_38
    if m_fstruct.any() and front_depth > _MIN_BOX_SPAN:
        pf = positions[m_fstruct]
        wf = np.power(np.clip((pf[:, 2] - z_fmin) / front_depth, 0.0, 1.0), _FRONT_STRUCT_Z_EXP)
        wy_front = np.clip((float(hi[1]) - pf[:, 1]) / max(float(hi[1]) - y_fmax, _MIN_BOX_SPAN), 0.0, 1.0)
        basis["front_struct_z"] = (m_fstruct, front_depth * wf * wy_front)

    m_4 = roles == BONNET_ROLE
    if m_4.any():
        z4 = positions[m_4, 2]
        z_min, z_max = _panel_z_range(z4, (BONNET_ROLE,), panel_boxes)
        if z_max > cabin_z + _MIN_BOX_SPAN:
            z_eff_min = max(z_min, cabin_z)
            bonnet_len = max(z_max - z_eff_min, _MIN_BOX_SPAN)
            zf = np.clip((z4 - z_eff_min) / bonnet_len, 0.0, 1.0)
            basis["bonnet_y"] = (m_4, bonnet_len * np.sin(math.pi * zf))
            basis["bonnet_z"] = (m_4, bonnet_len * np.power(zf, _BONNET_Z_EXP))

    m_wing = np.isin(roles, WING_ROLES)
    if m_wing.any():
        zw = positions[m_wing, 2]
        z_min, z_max = _panel_z_range(zw, WING_ROLES, panel_boxes)
        wing_len = max(z_max - z_min, _MIN_BOX_SPAN)
        zf = np.clip((zw - z_min) / wing_len, 0.0, 1.0)
        sx = np.where(roles[m_wing] == 33, 1.0, -1.0)
        basis["wing_z"] = (m_wing, wing_len * np.power(zf, _WING_Z_EXP))
        basis["wing_x"] = (m_wing, sx * width * np.sin(math.pi * zf))

    door_entry = _door_dome_basis(positions, roles, width, float(lo[1]) + WAIST_Y_REL * height, panel_boxes)
    if door_entry is not None:
        basis["door_x"] = door_entry

    _add_rear_basis(basis, positions, roles, pn, height, length, panel_boxes)
    return basis


# Maps each CrushParams field name to the displacement coordinate axis (0=x, 1=y, 2=z).
_CRUSH_TERM_AXIS: tuple[tuple[str, int], ...] = (
    ("front_z", 2),
    ("front_cheek_z", 2),
    ("front_struct_z", 2),
    ("bonnet_y", 1),
    ("bonnet_z", 2),
    ("wing_z", 2),
    ("wing_x", 0),
    ("door_x", 0),
    ("rear_z", 2),
    ("rear_cheek_z", 2),
    ("boot_y", 1),
    ("boot_z", 2),
    ("chassis_rear_z", 2),
)


def _extract_wheel_cylinders(
    panel_boxes: Mapping[int, Box] | None,
) -> list[tuple[float, float, float, float, float]]:
    """Extract rigid tyre cylinders `(hx, hy, hz, radius, half_width)` from `panel_boxes[27..30]`."""
    if not panel_boxes:
        return []
    cyls: list[tuple[float, float, float, float, float]] = []
    for w_role in WHEEL_ROLES:
        box = panel_boxes.get(w_role)
        if box is None:
            continue
        hx, hy, hz = box.centre
        hw = 0.5 * float(box.size[0])
        rad = 0.5 * max(float(box.size[1]), float(box.size[2]))
        if hw > _MIN_BOX_SPAN and rad > _MIN_BOX_SPAN:
            cyls.append((float(hx), float(hy), float(hz), rad, hw))
    return cyls


def _clamp_to_wheel_cylinders(
    pos: np.ndarray,
    s12_pos: np.ndarray,
    roles: np.ndarray,
    wheel_cylinders: Sequence[tuple[float, float, float, float, float]],
) -> np.ndarray:
    """Clamp deformed bodywork `s12_pos` so the shader segment `p0 + f*(s12 - p0)` (`f in [0, 1]`)
    never enters any rigid tyre cylinder `(hx, hy, hz, radius, half_width)`.

    Exact decodable geometry: intact vertices (`disp == 0` or already inside a cylinder at `p0`)
    and suspension/hub/wheel roles are untouched. Stopping at the exact first entry fraction
    `t_enter in [0, 1]` guarantees `0.0 mm` tyre penetration at every shader `fDamage in [0, 1]`
    and under any seam-pinning scale `w in [0, 1]`.
    """
    if not wheel_cylinders or not len(pos):
        return s12_pos
    disp = s12_pos - pos
    moving = (~np.isin(roles, tuple(WHEEL_CLAMP_EXEMPT_ROLES))) & ((disp * disp).sum(axis=1) > 1e-12)
    if not moving.any():
        return s12_pos
    idx = np.flatnonzero(moving)
    p0_i = pos[idx]
    d_i = disp[idx]
    t_max = np.ones(len(idx), dtype=np.float64)
    dx, dy, dz = d_i[:, 0], d_i[:, 1], d_i[:, 2]
    nz_x = np.abs(dx) > 1e-12
    a_yz = dy * dy + dz * dz
    nz_r = a_yz > 1e-12

    for hx, hy, hz, rad, hw in wheel_cylinders:
        if hw <= _MIN_BOX_SPAN or rad <= _MIN_BOX_SPAN:
            continue
        x0, y0, z0 = p0_i[:, 0] - hx, p0_i[:, 1] - hy, p0_i[:, 2] - hz
        c_yz = y0 * y0 + z0 * z0 - rad * rad
        in0 = (np.abs(x0) < hw) & (c_yz < 0.0)

        # X-slab interval [tx0, tx1] where |x0 + t*dx| <= hw
        tx0 = np.zeros(len(idx), dtype=np.float64)
        tx1 = np.ones(len(idx), dtype=np.float64)
        miss = in0 | ((~nz_x) & (np.abs(x0) >= hw))
        if nz_x.any():
            ta = (-hw - x0[nz_x]) / dx[nz_x]
            tb = (hw - x0[nz_x]) / dx[nz_x]
            tx0[nz_x] = np.maximum(0.0, np.minimum(ta, tb))
            tx1[nz_x] = np.minimum(1.0, np.maximum(ta, tb))
        miss |= tx0 >= tx1

        # YZ-disk interval [tr0, tr1] where (y0 + t*dy)^2 + (z0 + t*dz)^2 <= rad^2
        tr0 = np.zeros(len(idx), dtype=np.float64)
        tr1 = np.ones(len(idx), dtype=np.float64)
        miss |= (~nz_r) & (c_yz >= 0.0)
        if nz_r.any():
            b_yz = 2.0 * (y0[nz_r] * dy[nz_r] + z0[nz_r] * dz[nz_r])
            disc = b_yz * b_yz - 4.0 * a_yz[nz_r] * c_yz[nz_r]
            sdisc = np.sqrt(np.maximum(disc, 0.0))
            inv_2a = 0.5 / a_yz[nz_r]
            r_lo = np.maximum(0.0, (-b_yz - sdisc) * inv_2a)
            r_hi = np.minimum(1.0, (-b_yz + sdisc) * inv_2a)
            tr0[nz_r] = r_lo
            tr1[nz_r] = r_hi
            miss[nz_r] |= (disc <= 0.0) | (r_lo >= r_hi)

        t_enter = np.maximum(tx0, tr0)
        t_exit = np.minimum(tx1, tr1)
        hit = (~miss) & (t_enter < t_exit) & (t_enter < 1.0)
        if hit.any():
            t_max[hit] = np.minimum(t_max[hit], np.maximum(0.0, t_enter[hit]))

    if (t_max >= 1.0).all():
        return s12_pos
    out = s12_pos.copy()
    out[idx] = p0_i + d_i * t_max[:, None]
    return out


# --- Public synthesizers ------------------------------------------------------------


def synthesize_crush(
    positions: np.ndarray,
    normals: np.ndarray | None,
    roles: np.ndarray,
    body_box: Box | tuple[Sequence[float], Sequence[float]] | np.ndarray | None = None,
    *,
    params: CrushParams = DEFAULT_CRUSH_PARAMS,
    panel_boxes: Mapping[int, Box] | None = None,
    wheel_cylinders: Sequence[tuple[float, float, float, float, float]] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Synthesize host-free crush target positions `(s12_pos, s12_w)` in car-space metres.

    Args:
        positions: `(N, 3)` intact vertex positions in DSF car space (`+x` left, `+y` up, `+z` forward).
        normals: Optional `(N, 3)` outward vertex normals (validated for matching length if provided).
        roles: `(N,)` integer UPVH panel role per vertex.
        body_box: Car body AABB (`Box` or `(lo, hi)`), or `None` to derive from `positions`.
        params: Roster-wide `CrushParams` (defaults to `DEFAULT_CRUSH_PARAMS`).
        panel_boxes: Optional per-role `Box` map for cross-LOD longitudinal consistency
            (keys `27..30` supply wheel cylinder AABBs when `wheel_cylinders` is omitted).
        wheel_cylinders: Optional sequence of rigid tyre cylinders `(hx, hy, hz, radius, half_width)`.

    Returns:
        `(s12_pos, s12_w)` where `s12_pos` has shape `(N, 3)` (`float64`, finite crushed
        positions `positions + delta`) and `s12_w` has shape `(N,)` (`float64`, `S12_PAD_W = 1.0`).
    """
    pos = np.asarray(positions, dtype=np.float64)
    if pos.ndim != 2 or pos.shape[1] != 3:
        raise ValueError(f"positions must have shape (N, 3), got {pos.shape}")
    n = len(pos)
    rol = np.asarray(roles, dtype=np.int32).reshape(-1)
    if len(rol) != n:
        raise ValueError(f"roles length {len(rol)} does not match positions length {n}")
    if normals is not None:
        nrm = np.asarray(normals, dtype=np.float64)
        if nrm.shape != (n, 3):
            raise ValueError(f"normals must have shape ({n}, 3), got {nrm.shape}")

    s12_w = np.full(n, S12_PAD_W, dtype=np.float64)
    if n == 0:
        return np.empty((0, 3), dtype=np.float64), s12_w

    lo, hi = _box_bounds(body_box, pos)
    basis = _crush_basis(pos, rol, lo, hi, panel_boxes=panel_boxes)
    delta = np.zeros((n, 3), dtype=np.float64)

    for term, axis in _CRUSH_TERM_AXIS:
        entry = basis.get(term)
        if entry is not None:
            mask, vec = entry
            delta[mask, axis] += getattr(params, term) * vec

    # Decodable suspension morph travel: dy = +1 / 10.0 cancels Driver.exe 0x008A3746's 10.0f.
    m_susp = np.isin(rol, tuple(SUSPENSION_ROLES))
    if m_susp.any():
        delta[m_susp, 1] = SUSPENSION_TRAVEL_DY

    s12_pos = pos + delta
    cyls = _extract_wheel_cylinders(panel_boxes) if wheel_cylinders is None else list(wheel_cylinders)
    if cyls:
        s12_pos = _clamp_to_wheel_cylinders(pos, s12_pos, rol, cyls)
    return s12_pos, s12_w


def in_lamp_shatter_tile(uv1: np.ndarray) -> np.ndarray:
    """Boolean mask of vertices whose `UV1` lies inside 00122b6db3fa1227's broken-lamp shatter tile."""
    uv = np.asarray(uv1, dtype=np.float64)
    if uv.ndim != 2 or uv.shape[1] != 2:
        raise ValueError(f"uv1 must have shape (N, 2), got {uv.shape}")
    return (
        (uv[:, 0] >= _LAMP_SHATTER_TILE_U[0])
        & (uv[:, 0] <= _LAMP_SHATTER_TILE_U[1])
        & (uv[:, 1] >= _LAMP_SHATTER_TILE_V[0])
        & (uv[:, 1] <= _LAMP_SHATTER_TILE_V[1])
    )


def _project_role_tile(
    pos: np.ndarray,
    uv: np.ndarray,
    mask: np.ndarray,
    role: int,
    lo_y: float,
    waist_y: float,
    panel_boxes: Mapping[int, Box] | None,
) -> None:
    """Orthographically project vertices of one role onto its `DECAL_ROLE_TILES` rectangle."""
    (u0, u1), (v0, v1), (iu, su), (iv, sv) = DECAL_ROLE_TILES[role]
    p = pos[mask]
    pbox = panel_boxes.get(role) if panel_boxes else None
    u_lo = float(pbox.lo[iu]) if pbox is not None else float(p[:, iu].min())
    u_hi = float(pbox.hi[iu]) if pbox is not None else float(p[:, iu].max())
    v_lo = float(pbox.lo[iv]) if pbox is not None else float(p[:, iv].min())
    v_hi = float(pbox.hi[iv]) if pbox is not None else float(p[:, iv].max())
    if iv == 1 and role in SIDE_STRIP_ROLES:
        # Keep lower door/wing skin filling the strip height even when a door includes upper window frames.
        v_lo = max(v_lo, lo_y)
        v_hi = min(v_hi, waist_y) if waist_y > v_lo + _MIN_UV_SPAN else v_hi
    fu = _axis_frac(p[:, iu], u_lo, u_hi, su)
    fv = _axis_frac(p[:, iv], v_lo, v_hi, sv)
    uv[mask, 0] = u0 + fu * (u1 - u0)
    uv[mask, 1] = v0 + fv * (v1 - v0)


def _project_chassis_uv1(
    pos: np.ndarray,
    nrm: np.ndarray,
    uv: np.ndarray,
    mask: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    size: np.ndarray,
) -> None:
    """Project lower side, front-nose, and rear-tail chassis/front-structure vertices."""
    idx_all = np.flatnonzero(mask)
    p = pos[idx_all]
    n = nrm[idx_all]
    y_rel = (p[:, 1] - float(lo[1])) / float(size[1])
    z_rel = (p[:, 2] - float(lo[2])) / float(size[2])
    low = y_rel <= WAIST_Y_REL

    side = low & (np.abs(n[:, 0]) > SIDE_NORMAL_X_MIN)
    if side.any():
        idx_s = idx_all[side]
        zr = np.clip((float(hi[2]) - pos[idx_s, 2]) / float(size[2]), 0.0, 1.0)
        yr = np.clip(y_rel[side] / WAIST_Y_REL, 0.0, 1.0)
        uv[idx_s, 0] = CHASSIS_SIDE_U[0] + zr * (CHASSIS_SIDE_U[1] - CHASSIS_SIDE_U[0])
        v_left = CHASSIS_SIDE_V_LEFT[0] + (1.0 - yr) * (CHASSIS_SIDE_V_LEFT[1] - CHASSIS_SIDE_V_LEFT[0])
        v_right = CHASSIS_SIDE_V_RIGHT[0] + yr * (CHASSIS_SIDE_V_RIGHT[1] - CHASSIS_SIDE_V_RIGHT[0])
        uv[idx_s, 1] = np.where(n[side, 0] > 0.0, v_left, v_right)

    not_side = low & (~side)
    front = not_side & (n[:, 2] > END_NORMAL_Z_MIN) & (z_rel >= CHASSIS_FRONT_Z_REL_MIN)
    if front.any():
        idx_f = idx_all[front]
        fx = np.clip((pos[idx_f, 0] - float(lo[0])) / float(size[0]), 0.0, 1.0)
        fy = np.clip(1.0 - y_rel[front] / WAIST_Y_REL, 0.0, 1.0)
        uv[idx_f, 0] = CHASSIS_FRONT_U[0] + fx * (CHASSIS_FRONT_U[1] - CHASSIS_FRONT_U[0])
        uv[idx_f, 1] = CHASSIS_FRONT_V[0] + fy * (CHASSIS_FRONT_V[1] - CHASSIS_FRONT_V[0])

    rear = not_side & (n[:, 2] < -END_NORMAL_Z_MIN) & (z_rel <= CHASSIS_REAR_Z_REL_MAX)
    if rear.any():
        idx_r = idx_all[rear]
        fx = np.clip((float(hi[0]) - pos[idx_r, 0]) / float(size[0]), 0.0, 1.0)
        fy = np.clip(1.0 - y_rel[rear] / WAIST_Y_REL, 0.0, 1.0)
        uv[idx_r, 0] = CHASSIS_REAR_U[0] + fx * (CHASSIS_REAR_U[1] - CHASSIS_REAR_U[0])
        uv[idx_r, 1] = CHASSIS_REAR_V[0] + fy * (CHASSIS_REAR_V[1] - CHASSIS_REAR_V[0])


def _project_lit_lamps(
    pos: np.ndarray,
    uv: np.ndarray,
    eligible_lit: np.ndarray,
    mid_x: float,
    mid_z: float,
) -> None:
    """Project each corner lamp quadrant `(x >= mid_x, z >= mid_z)` across `LAMP_SHATTER_UV_U/V`."""
    lit_idx = np.flatnonzero(eligible_lit)
    p_all = pos[lit_idx]
    quad = (p_all[:, 0] >= mid_x).astype(np.int8) * 2 + (p_all[:, 2] >= mid_z).astype(np.int8)
    for q in range(4):
        sel = lit_idx[quad == q]
        if not len(sel):
            continue
        p = pos[sel]
        fu = _axis_frac(p[:, 0], float(p[:, 0].min()), float(p[:, 0].max()), +1)
        fv = _axis_frac(p[:, 1], float(p[:, 1].min()), float(p[:, 1].max()), -1)
        uv[sel, 0] = LAMP_SHATTER_UV_U[0] + fu * (LAMP_SHATTER_UV_U[1] - LAMP_SHATTER_UV_U[0])
        uv[sel, 1] = LAMP_SHATTER_UV_V[0] + fv * (LAMP_SHATTER_UV_V[1] - LAMP_SHATTER_UV_V[0])


def synthesize_decal_uv1(
    positions: np.ndarray,
    normals: np.ndarray | None,
    roles: np.ndarray,
    body_box: Box | tuple[Sequence[float], Sequence[float]] | np.ndarray | None = None,
    *,
    is_lit_lamp: np.ndarray | None = None,
    is_plate: np.ndarray | None = None,
    panel_boxes: Mapping[int, Box] | None = None,
) -> np.ndarray:
    """Synthesize host-free orthographic planar decal `UV1` coordinates `(N, 2)` in `[0, 1]^2`.

    Args:
        positions: `(N, 3)` car-space vertex positions.
        normals: Optional `(N, 3)` outward vertex normals (used to gate role-38 lower sides).
        roles: `(N,)` integer UPVH panel role per vertex.
        body_box: Car body AABB (`Box` or `(lo, hi)`), or `None` to derive from `positions`.
        is_lit_lamp: Optional `(N,)` boolean mask of lit-lamp vertices (`s9.byte2 > 0`).
        is_plate: Optional `(N,)` boolean mask of licence-plate vertices (always clean corner).
        panel_boxes: Optional per-role `Box` map for cross-LOD projection consistency.

    Returns:
        `(N, 2)` `float64` UV1 array with finite values in `[0.0, 1.0]` and guaranteed `0`
        broken-lamp shatter-tile leaks on non-lit vertices (#916).
    """
    pos = np.asarray(positions, dtype=np.float64)
    if pos.ndim != 2 or pos.shape[1] != 3:
        raise ValueError(f"positions must have shape (N, 3), got {pos.shape}")
    n = len(pos)
    rol = np.asarray(roles, dtype=np.int32).reshape(-1)
    if len(rol) != n:
        raise ValueError(f"roles length {len(rol)} does not match positions length {n}")
    if normals is None:
        nrm = np.zeros((n, 3), dtype=np.float64)
    else:
        nrm = np.asarray(normals, dtype=np.float64)
        if nrm.shape != (n, 3):
            raise ValueError(f"normals must have shape ({n}, 3), got {nrm.shape}")

    plate_mask = np.zeros(n, dtype=bool) if is_plate is None else np.asarray(is_plate, dtype=bool).reshape(-1)
    lit_mask = np.zeros(n, dtype=bool) if is_lit_lamp is None else np.asarray(is_lit_lamp, dtype=bool).reshape(-1)
    if len(plate_mask) != n or len(lit_mask) != n:
        raise ValueError("is_plate and is_lit_lamp masks must match positions length")

    uv = np.empty((n, 2), dtype=np.float64)
    if n == 0:
        return uv
    uv[:, 0] = DECAL_CLEAN_UV1[0]
    uv[:, 1] = DECAL_CLEAN_UV1[1]

    # Glass (role 8) uses stride-28 without UV1 in DSF; if passed here, keep it on clean corner.
    eligible_lit = lit_mask & (~plate_mask) & (rol != GLASS_ROLE)
    unlit_body = (~plate_mask) & (~eligible_lit)

    lo, hi = _box_bounds(body_box, pos)
    size = np.maximum(hi - lo, _MIN_BOX_SPAN)
    waist_y = float(lo[1]) + WAIST_Y_REL * float(size[1])

    for role in DECAL_ROLE_TILES:
        m = unlit_body & (rol == role)
        if m.any():
            _project_role_tile(pos, uv, m, role, float(lo[1]), waist_y, panel_boxes)

    # Chassis (role 38) and front structure (role 37): roof, pillars, upper cabin, and
    # horizontal/inward surfaces stay clean; lower sides project onto the side strips;
    # low front-facing nose and rear-facing tail surfaces project onto the front/rear
    # bumper scratch tiles (disjoint from the broken-lamp shatter tile).
    m_body = unlit_body & np.isin(rol, CHASSIS_UV_ROLES)
    if m_body.any():
        _project_chassis_uv1(pos, nrm, uv, m_body, lo, hi, size)

    # Lit lamps map per corner quadrant onto the broken-lamp shatter tile (+x, -y) so each
    # corner lamp spans the shatter-blob region rather than compressing into an edge sliver.
    if eligible_lit.any():
        mid_x = 0.5 * float(lo[0] + hi[0])
        mid_z = 0.5 * float(lo[2] + hi[2])
        _project_lit_lamps(pos, uv, eligible_lit, mid_x, mid_z)

    return np.clip(uv, 0.0, 1.0)


@dataclass(frozen=True)
class DecalUv1Mesh:
    """Triangle-aware host-free decal `UV1` result with seam-split vertex records.

    - `uv1`: `(N, 2)` float64 `UV1` for the original `N` vertices in their primary chart.
    - `split_src`: `(K,)` int64 indices into `0..N-1` of seam vertices to duplicate.
    - `split_uv1`: `(K, 2)` float64 `UV1` for each duplicated vertex (`N..N+K-1`).
    - `tris`: `(T, 3)` int64 updated triangle indices into `0..N+K-1` where every triangle's
      three corners lie strictly inside the same `UV1` chart.
    """

    uv1: np.ndarray
    split_src: np.ndarray
    split_uv1: np.ndarray
    tris: np.ndarray


def _classify_tri_charts(
    pos: np.ndarray,
    nrm: np.ndarray,
    rol: np.ndarray,
    tri: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    size: np.ndarray,
    eligible_lit: np.ndarray,
    plate_mask: np.ndarray,
) -> np.ndarray:
    """Assign each triangle `(T, 3)` to one disjoint UV1 chart (`CHART_*`)."""
    t_count = len(tri)
    tri_chart = np.full(t_count, CHART_CLEAN, dtype=np.int32)
    if t_count == 0:
        return tri_chart

    p = pos[tri]  # (T, 3, 3)
    fn = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    fn_len = np.linalg.norm(fn, axis=1)
    degen = fn_len <= 1e-12
    fn_unit = np.divide(fn, np.where(degen, 1.0, fn_len)[:, None])
    if degen.any():
        avg_n = nrm[tri[degen]].mean(axis=1)
        avg_l = np.linalg.norm(avg_n, axis=1)
        fn_unit[degen] = np.divide(avg_n, np.where(avg_l > 1e-12, avg_l, 1.0)[:, None])

    cent_y_rel = (p[:, :, 1].mean(axis=1) - float(lo[1])) / float(size[1])
    cent_z_rel = (p[:, :, 2].mean(axis=1) - float(lo[2])) / float(size[2])
    tri_plate = plate_mask[tri].any(axis=1)
    # Only all-lit triangles enter the shatter tile so non-lit vertices never leak (#916).
    tri_lit = eligible_lit[tri].all(axis=1) & (~tri_plate)
    unlit = (~tri_plate) & (~tri_lit)

    if tri_lit.any():
        mid_x = 0.5 * float(lo[0] + hi[0])
        mid_z = 0.5 * float(lo[2] + hi[2])
        cent = p[tri_lit].mean(axis=1)
        quad = (cent[:, 0] >= mid_x).astype(np.int32) * 2 + (cent[:, 2] >= mid_z).astype(np.int32)
        tri_chart[tri_lit] = CHART_LIT_BASE + quad

    tri_role = rol[tri[:, 0]]
    is_tile_role = unlit & np.isin(tri_role, tuple(DECAL_ROLE_TILES))
    if is_tile_role.any():
        is_door = np.isin(tri_role, tuple(DOOR_STRIP_ROLES))
        keep_tile = is_tile_role & ((~is_door) | (cent_y_rel <= WAIST_Y_REL))
        tri_chart[keep_tile] = CHART_ROLE_TILE

    is_body = unlit & np.isin(tri_role, CHASSIS_UV_ROLES) & (cent_y_rel <= WAIST_Y_REL)
    if is_body.any():
        tri_chart[is_body & (fn_unit[:, 0] > SIDE_NORMAL_X_MIN)] = CHART_CHASSIS_LEFT
        tri_chart[is_body & (fn_unit[:, 0] < -SIDE_NORMAL_X_MIN)] = CHART_CHASSIS_RIGHT
        end_ok = is_body & (np.abs(fn_unit[:, 0]) <= SIDE_NORMAL_X_MIN)
        tri_chart[end_ok & (fn_unit[:, 2] > END_NORMAL_Z_MIN) & (cent_z_rel >= CHASSIS_FRONT_Z_REL_MIN)] = (
            CHART_CHASSIS_FRONT
        )
        tri_chart[end_ok & (fn_unit[:, 2] < -END_NORMAL_Z_MIN) & (cent_z_rel <= CHASSIS_REAR_Z_REL_MAX)] = (
            CHART_CHASSIS_REAR
        )

    return tri_chart


def _project_chart_vertices(
    pos: np.ndarray,
    rol: np.ndarray,
    v_idx: np.ndarray,
    chart_ids: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    size: np.ndarray,
    panel_boxes: Mapping[int, Box] | None,
) -> np.ndarray:
    """Evaluate planar decal `UV1` for `(v_idx, chart_ids)` pairs of length `M`."""
    m_count = len(v_idx)
    out = np.empty((m_count, 2), dtype=np.float64)
    out[:, 0] = DECAL_CLEAN_UV1[0]
    out[:, 1] = DECAL_CLEAN_UV1[1]
    waist_y = float(lo[1]) + WAIST_Y_REL * float(size[1])

    m_tile = chart_ids == CHART_ROLE_TILE
    if m_tile.any():
        tile_pos = pos[v_idx[m_tile]]
        tile_roles = rol[v_idx[m_tile]]
        tile_uv = np.empty((int(m_tile.sum()), 2), dtype=np.float64)
        tile_uv[:, 0] = DECAL_CLEAN_UV1[0]
        tile_uv[:, 1] = DECAL_CLEAN_UV1[1]
        for role in DECAL_ROLE_TILES:
            rm = tile_roles == role
            if rm.any():
                # Use full role vertex bounds (or panel_boxes) for consistent tile scale.
                role_box = panel_boxes
                if role_box is None or role not in role_box:
                    all_r = pos[rol == role]
                    if len(all_r):
                        role_box = {role: Box(tuple(all_r.min(axis=0).tolist()), tuple(all_r.max(axis=0).tolist()))}
                _project_role_tile(tile_pos, tile_uv, rm, role, float(lo[1]), waist_y, role_box)
        out[m_tile] = tile_uv

    for chart_id, v_bounds, invert_y in (
        (CHART_CHASSIS_LEFT, CHASSIS_SIDE_V_LEFT, True),
        (CHART_CHASSIS_RIGHT, CHASSIS_SIDE_V_RIGHT, False),
    ):
        mc = chart_ids == chart_id
        if mc.any():
            p = pos[v_idx[mc]]
            zr = np.clip((float(hi[2]) - p[:, 2]) / float(size[2]), 0.0, 1.0)
            yr = np.clip(((p[:, 1] - float(lo[1])) / float(size[1])) / WAIST_Y_REL, 0.0, 1.0)
            out[mc, 0] = CHASSIS_SIDE_U[0] + zr * (CHASSIS_SIDE_U[1] - CHASSIS_SIDE_U[0])
            frac_y = (1.0 - yr) if invert_y else yr
            out[mc, 1] = v_bounds[0] + frac_y * (v_bounds[1] - v_bounds[0])

    for chart_id, u_bounds, v_bounds, invert_x in (
        (CHART_CHASSIS_FRONT, CHASSIS_FRONT_U, CHASSIS_FRONT_V, False),
        (CHART_CHASSIS_REAR, CHASSIS_REAR_U, CHASSIS_REAR_V, True),
    ):
        mc = chart_ids == chart_id
        if mc.any():
            p = pos[v_idx[mc]]
            xr = np.clip(
                ((float(hi[0]) - p[:, 0]) if invert_x else (p[:, 0] - float(lo[0]))) / float(size[0]), 0.0, 1.0
            )
            yr = np.clip(1.0 - ((p[:, 1] - float(lo[1])) / float(size[1])) / WAIST_Y_REL, 0.0, 1.0)
            out[mc, 0] = u_bounds[0] + xr * (u_bounds[1] - u_bounds[0])
            out[mc, 1] = v_bounds[0] + yr * (v_bounds[1] - v_bounds[0])

    for q in range(4):
        mq = chart_ids == (CHART_LIT_BASE + q)
        if mq.any():
            p = pos[v_idx[mq]]
            fu = _axis_frac(p[:, 0], float(p[:, 0].min()), float(p[:, 0].max()), +1)
            fv = _axis_frac(p[:, 1], float(p[:, 1].min()), float(p[:, 1].max()), -1)
            out[mq, 0] = LAMP_SHATTER_UV_U[0] + fu * (LAMP_SHATTER_UV_U[1] - LAMP_SHATTER_UV_U[0])
            out[mq, 1] = LAMP_SHATTER_UV_V[0] + fv * (LAMP_SHATTER_UV_V[1] - LAMP_SHATTER_UV_V[0])

    return np.clip(out, 0.0, 1.0)


def synthesize_decal_uv1_triangles(
    positions: np.ndarray,
    normals: np.ndarray | None,
    roles: np.ndarray,
    tris: np.ndarray,
    body_box: Box | tuple[Sequence[float], Sequence[float]] | np.ndarray | None = None,
    *,
    is_lit_lamp: np.ndarray | None = None,
    is_plate: np.ndarray | None = None,
    panel_boxes: Mapping[int, Box] | None = None,
) -> DecalUv1Mesh:
    """Synthesize seam-free per-triangle host-free `UV1` coordinates and vertex splits (#1317).

    Classifies each triangle into one disjoint `UV1` chart by geometric face normal and
    centroid `y_rel`, matching vanilla DSF's split-seam UV islands (`0.36%` fleet `span > 0.20`).
    Vertices shared across different charts are duplicated so no triangle stretches between
    the side strips and `DECAL_CLEAN_UV1`. Non-lit vertices never enter the shatter tile (#916).
    """
    pos = np.asarray(positions, dtype=np.float64)
    if pos.ndim != 2 or pos.shape[1] != 3:
        raise ValueError(f"positions must have shape (N, 3), got {pos.shape}")
    n = len(pos)
    rol = np.asarray(roles, dtype=np.int32).reshape(-1)
    if len(rol) != n:
        raise ValueError(f"roles length {len(rol)} does not match positions length {n}")
    nrm = np.zeros((n, 3), dtype=np.float64) if normals is None else np.asarray(normals, dtype=np.float64)
    if nrm.shape != (n, 3):
        raise ValueError(f"normals must have shape ({n}, 3), got {nrm.shape}")
    tri = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    if len(tri) and (int(tri.min()) < 0 or int(tri.max()) >= n):
        raise ValueError(f"tris indices out of range [0, {n})")

    plate_mask = np.zeros(n, dtype=bool) if is_plate is None else np.asarray(is_plate, dtype=bool).reshape(-1)
    lit_mask = np.zeros(n, dtype=bool) if is_lit_lamp is None else np.asarray(is_lit_lamp, dtype=bool).reshape(-1)
    if len(plate_mask) != n or len(lit_mask) != n:
        raise ValueError("is_plate and is_lit_lamp masks must match positions length")

    empty_src = np.empty(0, dtype=np.int64)
    empty_uv = np.empty((0, 2), dtype=np.float64)
    if n == 0 or len(tri) == 0:
        uv0 = synthesize_decal_uv1(
            pos, nrm, rol, body_box, is_lit_lamp=lit_mask, is_plate=plate_mask, panel_boxes=panel_boxes
        )
        return DecalUv1Mesh(uv0, empty_src, empty_uv, tri.copy())

    eligible_lit = lit_mask & (~plate_mask) & (rol != GLASS_ROLE)
    lo, hi = _box_bounds(body_box, pos)
    size = np.maximum(hi - lo, _MIN_BOX_SPAN)
    tri_chart = _classify_tri_charts(pos, nrm, rol, tri, lo, hi, size, eligible_lit, plate_mask)

    # Deduplicate (vertex, chart) pairs; majority chart stays on the original vertex, secondary
    # charts receive duplicated vertices appended after N (4 bits hold charts 0..15).
    flat_v = tri.ravel()
    flat_c = np.repeat(tri_chart, 3)
    keys = (flat_v << np.int64(4)) | flat_c.astype(np.int64)
    uniq_keys, inv, counts = np.unique(keys, return_inverse=True, return_counts=True)
    uk_v = uniq_keys >> np.int64(4)
    uk_c = (uniq_keys & np.int64(15)).astype(np.int32)

    # Since uniq_keys is sorted by (v, chart), each vertex's entries form a contiguous run.
    run_starts = np.flatnonzero(np.concatenate([[True], uk_v[1:] != uk_v[:-1]]))
    run_ends = np.concatenate([run_starts[1:], [len(uk_v)]])
    is_primary = np.zeros(len(uk_v), dtype=bool)
    for rs, re in zip(run_starts.tolist(), run_ends.tolist(), strict=True):
        if re - rs == 1:
            is_primary[rs] = True
        else:
            best = rs + int(np.argmax(counts[rs:re]))
            is_primary[best] = True

    pair_uv = _project_chart_vertices(pos, rol, uk_v, uk_c, lo, hi, size, panel_boxes)

    # Initialize base_uv with fallback for any unreferenced vertices, then fill primary charts.
    base_uv = np.empty((n, 2), dtype=np.float64)
    base_uv[:, 0] = DECAL_CLEAN_UV1[0]
    base_uv[:, 1] = DECAL_CLEAN_UV1[1]
    prim_idx = np.flatnonzero(is_primary)
    base_uv[uk_v[prim_idx]] = pair_uv[prim_idx]

    sec_idx = np.flatnonzero(~is_primary)
    if not len(sec_idx):
        return DecalUv1Mesh(base_uv, empty_src, empty_uv, tri.copy())

    slot_of_uniq = np.empty(len(uk_v), dtype=np.int64)
    slot_of_uniq[prim_idx] = uk_v[prim_idx]
    slot_of_uniq[sec_idx] = n + np.arange(len(sec_idx), dtype=np.int64)
    new_tris = slot_of_uniq[inv].reshape(-1, 3)
    return DecalUv1Mesh(base_uv, uk_v[sec_idx].copy(), pair_uv[sec_idx].copy(), new_tris)


# --- Fitting & strict held-out LOO validation ---------------------------------------


@dataclass
class VanillaCarSample:
    """Decoded part-0 mask-4 vertex fields of one vanilla vehicle for fitting / LOO."""

    spool_id: int
    model: str
    positions: np.ndarray  # (N, 3) float64
    disp: np.ndarray  # (N, 3) float64 (s12.xyz - pos)
    roles: np.ndarray  # (N,) int32
    normals: np.ndarray  # (N, 3) float64
    uv1: np.ndarray  # (N, 2) float64 (NaN on stride-28 buffers)
    is_lit_lamp: np.ndarray  # (N,) bool
    box: Box


@dataclass
class LooReport:
    """Strict held-out leave-one-out validation metrics for `synthesize_crush` and `synthesize_decal_uv1`."""

    n_crushable: int
    n_eval: int
    n_pairs: int
    full_params: CrushParams
    fold_param_ranges: dict[str, tuple[float, float]]
    # (median_mm, mean_mm) 3D RMSE
    zero_146: tuple[float, float]
    zero_48: tuple[float, float]
    loo_146: tuple[float, float]
    loo_48: tuple[float, float]
    lmfo_146: tuple[float, float]
    lmfo_48: tuple[float, float]
    holdout_48: tuple[float, float]
    desanne_146: tuple[float, float] | None
    desanne_48: tuple[float, float] | None
    beats_desanne_146: tuple[int, int] | None
    beats_desanne_48: tuple[int, int] | None
    per_role_loo_48: dict[str, tuple[float, float | None]]  # role label -> (loo_mm, desanne_mm)
    uv1_shatter_leaks: int
    uv1_total_nonlit: int
    uv1_role_mae_146: dict[int, tuple[float, float]]
    uv1_role_mae_48: dict[int, tuple[float, float]]


def _sample_basis_slopes(sample: VanillaCarSample) -> dict[str, float]:
    """Per-car closed-form OLS slopes (joint OLS for overlapping terms on one axis)."""
    lo, hi = _box_bounds(sample.box, sample.positions)
    basis = _crush_basis(sample.positions, sample.roles, lo, hi)
    n = len(sample.positions)
    by_axis: dict[int, list[str]] = defaultdict(list)
    nz_support: dict[str, np.ndarray] = {}
    for term, axis in _CRUSH_TERM_AXIS:
        entry = basis.get(term)
        if entry is None:
            continue
        mask, vec = entry
        sup = np.zeros(n, dtype=bool)
        sup[mask] = vec != 0.0
        if sup.any():
            by_axis[axis].append(term)
            nz_support[term] = sup

    slopes: dict[str, float] = {}
    for axis, tlist in by_axis.items():
        used: set[str] = set()
        for t0 in tlist:
            if t0 in used:
                continue
            comp = [t0]
            used.add(t0)
            m_union = nz_support[t0].copy()
            changed = True
            while changed:
                changed = False
                for t1 in tlist:
                    if t1 not in used and (m_union & nz_support[t1]).any():
                        comp.append(t1)
                        used.add(t1)
                        m_union |= nz_support[t1]
                        changed = True
            if len(comp) == 1:
                mask, vec = basis[comp[0]]
                energy = float(np.dot(vec, vec))
                if energy > _MIN_BASIS_ENERGY:
                    slopes[comp[0]] = float(np.dot(vec, sample.disp[mask, axis])) / energy
            else:
                idx = np.flatnonzero(m_union)
                pos_map = np.full(n, -1, dtype=np.int64)
                pos_map[idx] = np.arange(len(idx))
                x_mat = np.zeros((len(idx), len(comp)), dtype=np.float64)
                for j, tk in enumerate(comp):
                    mask, vec = basis[tk]
                    loc = pos_map[np.flatnonzero(mask)]
                    ok = loc >= 0
                    x_mat[loc[ok], j] = vec[ok]
                xtx = x_mat.T @ x_mat
                if np.all(np.diag(xtx) > _MIN_BASIS_ENERGY) and float(np.linalg.cond(xtx)) < 1e6:
                    coef = np.linalg.solve(xtx, x_mat.T @ sample.disp[idx, axis])
                    for j, tk in enumerate(comp):
                        slopes[tk] = float(coef[j])
    return slopes


def fit_crush_params(
    samples: Sequence[VanillaCarSample],
    *,
    _precomputed: Mapping[int, dict[str, float]] | None = None,
) -> CrushParams:
    """Fit `CrushParams` strictly from `samples` via per-car median OLS slopes.

    Each vehicle contributes at most one slope per present panel role so large trucks,
    high-poly meshes, or outlier hand-sculpted cars cannot bias the fleet estimate.
    """
    by_term: dict[str, list[float]] = defaultdict(list)
    for sample in samples:
        slopes = _precomputed[sample.spool_id] if _precomputed is not None else _sample_basis_slopes(sample)
        for term, val in slopes.items():
            by_term[term].append(val)
    fitted = {term: (float(np.median(by_term[term])) if by_term[term] else 0.0) for term, _ in _CRUSH_TERM_AXIS}
    return CrushParams(**fitted)


def _decode_vanilla_car(stream, variant: vehicles.Variant) -> VanillaCarSample | None:
    """Decode unique MODL part-0 mask-4 vertices with `s12` from one vanilla VEHC."""
    vehc = chnk.parse_entry(stream, variant.vehc)
    by_tag = {e.tag: e for _, e in chnk.walk(vehc.children)}
    panels = host_panels(vm.payload(stream, by_tag["UPVH"]), vm.payload(stream, by_tag["MODL"]))
    pair_to_role = {pair: p.role for pair, p in panels.items()}
    mesh = load_mesh(stream, vehc)

    pts_l, disp_l, role_l, nrm_l, uv1_l, lit_l = [], [], [], [], [], []
    seen: dict[bytes, np.ndarray] = {}
    for lod in mesh.parts[0].lods:
        if lod.mask != 4:
            continue
        for sub_i in lod.submodels:
            sub = mesh.submodels[sub_i]
            vb = mesh.vertex_buffers[sub.vertex_buffer]
            e12 = vb.element(12)
            if e12 is None:
                continue
            tris = vm.submodel_tris(mesh, sub)
            if not len(tris):
                continue
            sm = seen.setdefault(vb.uid, np.zeros(vb.count, dtype=bool))
            uniq = np.unique(tris.ravel())
            fresh = uniq[~sm[uniq]]
            if not len(fresh):
                continue
            sm[fresh] = True

            pos = vm.element_array(vb, vb.elements[0])[fresh, :3].astype(np.float64) * vm.POSITION_SCALE
            s12 = vm.element_array(vb, e12)[fresh, :3].astype(np.float64)
            e9 = vb.element(9)
            if e9 is not None:
                s9 = vm.element_array(vb, e9)[fresh]
                roles = np.array([pair_to_role.get((int(r[0]), int(r[1])), CHASSIS_ROLE) for r in s9], dtype=np.int32)
                lit = s9[:, 2] > 0
            else:
                roles = np.full(len(fresh), CHASSIS_ROLE, dtype=np.int32)
                lit = np.zeros(len(fresh), dtype=bool)
            e5 = vb.element(5)
            if e5 is not None:
                s5 = vm.element_array(vb, e5)[fresh]
                phi = s5[:, 0].astype(np.float64) * (2.0 * math.pi / 255.0) - math.pi
                theta = s5[:, 1].astype(np.float64) * (2.0 * math.pi / 255.0) - math.pi
                sp = np.sin(phi)
                nrm = np.stack([sp * np.sin(theta), np.cos(phi), sp * np.cos(theta)], axis=1)
            else:
                nrm = np.zeros((len(fresh), 3), dtype=np.float64)
            e8 = vb.element(8)
            if e8 is not None and e8.components == 4:
                uv1 = vm.element_array(vb, e8)[fresh, 2:4].astype(np.float64)
            else:
                uv1 = np.full((len(fresh), 2), np.nan, dtype=np.float64)

            pts_l.append(pos)
            disp_l.append(s12 - pos)
            role_l.append(roles)
            nrm_l.append(nrm)
            uv1_l.append(uv1)
            lit_l.append(lit)

    if not pts_l:
        return None
    pos = np.concatenate(pts_l, axis=0)
    lo, hi = pos.min(axis=0), pos.max(axis=0)
    return VanillaCarSample(
        spool_id=variant.spool_id,
        model=variant.model,
        positions=pos,
        disp=np.concatenate(disp_l, axis=0),
        roles=np.concatenate(role_l, axis=0),
        normals=np.concatenate(nrm_l, axis=0),
        uv1=np.concatenate(uv1_l, axis=0),
        is_lit_lamp=np.concatenate(lit_l, axis=0),
        box=Box(tuple(lo.tolist()), tuple(hi.tolist())),
    )


def load_vanilla_samples(archive: Path | None = None) -> list[VanillaCarSample]:
    """Load all full (`kind == 0`) vanilla vehicles from `dngvehicles.sp`."""
    path = archive if archive is not None else REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
    variants, _ = vehicles.load(path)
    full = [v for v in variants if v.kind == 0]
    out: list[VanillaCarSample] = []
    with path.open("rb") as stream:
        for v in full:
            sample = _decode_vanilla_car(stream, v)
            if sample is not None:
                out.append(sample)
    return out


def _desanne_role_nn(donor: VanillaCarSample, target: VanillaCarSample) -> np.ndarray:
    """Role-matched k-NN crush transfer from `donor` (Desanne 266) to `target`."""
    d_lo, d_hi = _box_bounds(donor.box, donor.positions)
    d_size = np.maximum(d_hi - d_lo, _MIN_BOX_SPAN)
    d_pn = (donor.positions - 0.5 * (d_lo + d_hi)) / (0.5 * d_size)

    t_lo, t_hi = _box_bounds(target.box, target.positions)
    t_size = np.maximum(t_hi - t_lo, _MIN_BOX_SPAN)
    t_pn = (target.positions - 0.5 * (t_lo + t_hi)) / (0.5 * t_size)
    scale = t_size / d_size

    out = np.zeros_like(target.positions)
    all_grid = Grid(d_pn.tolist(), list(range(len(d_pn))))
    by_role: dict[int, Grid] = {}
    for r in np.unique(donor.roles):
        idx = np.flatnonzero(donor.roles == r)
        by_role[int(r)] = Grid(d_pn[idx].tolist(), idx.tolist())

    for r in np.unique(target.roles):
        t_idx = np.flatnonzero(target.roles == r)
        g = by_role.get(int(r), all_grid)
        dists, nbrs, counts = g.nearest_arrays(t_pn[t_idx].tolist(), 6)
        k = int(counts[0])
        dists = dists.reshape(len(t_idx), k)
        nbrs = nbrs.reshape(len(t_idx), k)
        vals = np.array(g.values, dtype=np.intp)[nbrs]
        w = 1.0 / np.maximum(dists, 1e-4)
        w /= w.sum(axis=1, keepdims=True)
        out[t_idx] = (donor.disp[vals] * w[:, :, None]).sum(axis=1) * scale
    return out


def _rmse_3d_mm(pred_disp: np.ndarray, truth_disp: np.ndarray, mask: np.ndarray | None = None) -> float:
    """3D displacement RMSE in millimetres."""
    p = pred_disp if mask is None else pred_disp[mask]
    t = truth_disp if mask is None else truth_disp[mask]
    diff = p - t
    return float(np.sqrt(np.mean(np.sum(diff * diff, axis=1)))) * 1000.0


def _med_mean(values: Sequence[float]) -> tuple[float, float]:
    return (float(np.median(values)), float(np.mean(values))) if values else (0.0, 0.0)


_LOO_ROLE_GROUPS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("35 front bumper", (35,)),
    ("36 rear bumper", (36,)),
    ("4 bonnet", (4,)),
    ("5 boot", (5,)),
    ("124 hatch/spoiler", (124,)),
    ("33/34 front wings", (33, 34)),
    ("50/51 headlights", (50, 51)),
    ("37 front structure", (37,)),
    ("38 chassis", (38,)),
    ("31/32/54/55 doors", (31, 32, 54, 55)),
    ("40/41 mirrors", (40, 41)),
    ("8 glass", (8,)),
)
_UV1_EVAL_ROLES = (4, 35, 36, 5, 33, 34, 31, 32, 54, 55)


def _eval_uv1_sample(
    sample: VanillaCarSample,
    err_146: dict[int, list[tuple[float, float]]],
    err_48: dict[int, list[tuple[float, float]]],
    *,
    is_pair: bool,
) -> tuple[int, int]:
    """Evaluate `synthesize_decal_uv1` on one vanilla car; return `(shatter_leaks, n_nonlit)`."""
    has_uv = np.isfinite(sample.uv1[:, 0]) & np.isfinite(sample.uv1[:, 1])
    if not has_uv.any():
        return 0, 0
    pred = synthesize_decal_uv1(
        sample.positions[has_uv],
        sample.normals[has_uv],
        sample.roles[has_uv],
        sample.box,
        is_lit_lamp=sample.is_lit_lamp[has_uv],
    )
    lit = sample.is_lit_lamp[has_uv]
    nonlit = ~lit
    leaks = int(in_lamp_shatter_tile(pred[nonlit]).sum()) if nonlit.any() else 0
    truth = sample.uv1[has_uv]
    roles = sample.roles[has_uv]
    in_unit = (truth[:, 0] >= -0.01) & (truth[:, 0] <= 1.01) & (truth[:, 1] >= -0.01) & (truth[:, 1] <= 1.01)
    not_clean = ~((truth[:, 0] > 0.95) & (truth[:, 1] < 0.05))
    for role in _UV1_EVAL_ROLES:
        m = (roles == role) & nonlit & in_unit & not_clean
        if m.sum() >= 10:
            pair_mae = (
                float(np.mean(np.abs(pred[m, 0] - truth[m, 0]))),
                float(np.mean(np.abs(pred[m, 1] - truth[m, 1]))),
            )
            err_146[role].append(pair_mae)
            if is_pair:
                err_48[role].append(pair_mae)
    return leaks, int(nonlit.sum())


def run_loo(
    archive: Path | None = None,
    *,
    include_desanne_nn: bool = True,
    samples: Sequence[VanillaCarSample] | None = None,
) -> LooReport:
    """Run strict held-out LOO validation of `synthesize_crush` and `synthesize_decal_uv1`.

    For every held-out car `i`, `fit_crush_params` fits strictly on the remaining
    `N - 1` crushable vehicles (and in LMFO mode, excluding all variants with the
    same model name) with zero leakage from `i`. Also evaluates a strict
    family-disjoint 48-pair holdout trained exclusively on the 89 crushable
    vanilla cars outside every pair's model family.
    """
    from dsfforza.build.handling_dsf import PAIRS

    all_cars = list(samples) if samples is not None else load_vanilla_samples(archive)
    crushable = [c for c in all_cars if c.spool_id not in VANILLA_TRAILER_SIDS]
    eval_cars = [c for c in crushable if c.spool_id != DESANNE_SPOOL_ID]
    pair_sids = set(PAIRS)
    donor_266 = next((c for c in all_cars if c.spool_id == DESANNE_SPOOL_ID), None)
    use_nn = include_desanne_nn and donor_266 is not None

    slopes = {c.spool_id: _sample_basis_slopes(c) for c in crushable}
    full_params = fit_crush_params(crushable, _precomputed=slopes)
    pair_models = {c.model for c in crushable if c.spool_id in pair_sids}
    nonpair_params = fit_crush_params(
        [c for c in crushable if c.spool_id not in pair_sids and c.model not in pair_models],
        _precomputed=slopes,
    )

    fold_vals: dict[str, list[float]] = defaultdict(list)
    zero_146, zero_48, loo_146, loo_48, lmfo_146, lmfo_48, hold_48 = [], [], [], [], [], [], []
    nn_146: list[float] = []
    nn_48: list[float] = []
    role_loo_48: dict[str, list[float]] = defaultdict(list)
    role_nn_48: dict[str, list[float]] = defaultdict(list)
    uv_err_146: dict[int, list[tuple[float, float]]] = defaultdict(list)
    uv_err_48: dict[int, list[tuple[float, float]]] = defaultdict(list)
    uv_leaks = 0
    uv_nonlit = 0

    for car in eval_cars:
        is_pair = car.spool_id in pair_sids
        p_loo = fit_crush_params([o for o in crushable if o.spool_id != car.spool_id], _precomputed=slopes)
        for term, _ in _CRUSH_TERM_AXIS:
            fold_vals[term].append(getattr(p_loo, term))

        s12_loo, _ = synthesize_crush(car.positions, car.normals, car.roles, car.box, params=p_loo)
        d_loo = s12_loo - car.positions
        e_loo = _rmse_3d_mm(d_loo, car.disp)
        e_zero = _rmse_3d_mm(np.zeros_like(car.disp), car.disp)

        p_lmfo = fit_crush_params([o for o in crushable if o.model != car.model], _precomputed=slopes)
        s12_lmfo, _ = synthesize_crush(car.positions, car.normals, car.roles, car.box, params=p_lmfo)
        e_lmfo = _rmse_3d_mm(s12_lmfo - car.positions, car.disp)

        zero_146.append(e_zero)
        loo_146.append(e_loo)
        lmfo_146.append(e_lmfo)

        d_nn = _desanne_role_nn(donor_266, car) if use_nn and donor_266 is not None else None
        if d_nn is not None:
            e_nn = _rmse_3d_mm(d_nn, car.disp)
            nn_146.append(e_nn)
            if is_pair:
                nn_48.append(e_nn)

        if is_pair:
            zero_48.append(e_zero)
            loo_48.append(e_loo)
            lmfo_48.append(e_lmfo)
            s12_hold, _ = synthesize_crush(car.positions, car.normals, car.roles, car.box, params=nonpair_params)
            hold_48.append(_rmse_3d_mm(s12_hold - car.positions, car.disp))
            for label, rset in _LOO_ROLE_GROUPS:
                m = np.isin(car.roles, rset)
                if m.sum() >= 5:
                    role_loo_48[label].append(_rmse_3d_mm(d_loo, car.disp, m))
                    if d_nn is not None:
                        role_nn_48[label].append(_rmse_3d_mm(d_nn, car.disp, m))

        leaks, nonlit = _eval_uv1_sample(car, uv_err_146, uv_err_48, is_pair=is_pair)
        uv_leaks += leaks
        uv_nonlit += nonlit

    def _uv_summary(bucket: dict[int, list[tuple[float, float]]]) -> dict[int, tuple[float, float]]:
        return {
            r: (float(np.median([x[0] for x in vals])), float(np.median([x[1] for x in vals])))
            for r, vals in bucket.items()
            if vals
        }

    return LooReport(
        n_crushable=len(crushable),
        n_eval=len(eval_cars),
        n_pairs=len(loo_48),
        full_params=full_params,
        fold_param_ranges={k: (min(v), max(v)) for k, v in fold_vals.items()},
        zero_146=_med_mean(zero_146),
        zero_48=_med_mean(zero_48),
        loo_146=_med_mean(loo_146),
        loo_48=_med_mean(loo_48),
        lmfo_146=_med_mean(lmfo_146),
        lmfo_48=_med_mean(lmfo_48),
        holdout_48=_med_mean(hold_48),
        desanne_146=_med_mean(nn_146) if nn_146 else None,
        desanne_48=_med_mean(nn_48) if nn_48 else None,
        beats_desanne_146=(sum(a < b for a, b in zip(loo_146, nn_146)), len(nn_146)) if nn_146 else None,
        beats_desanne_48=(sum(a < b for a, b in zip(loo_48, nn_48)), len(nn_48)) if nn_48 else None,
        per_role_loo_48={
            label: (
                float(np.median(role_loo_48[label])),
                float(np.median(role_nn_48[label])) if role_nn_48[label] else None,
            )
            for label, _ in _LOO_ROLE_GROUPS
            if role_loo_48[label]
        },
        uv1_shatter_leaks=uv_leaks,
        uv1_total_nonlit=uv_nonlit,
        uv1_role_mae_146=_uv_summary(uv_err_146),
        uv1_role_mae_48=_uv_summary(uv_err_48),
    )


def format_loo_report(report: LooReport) -> str:
    """Format a human-readable summary of `LooReport`."""
    lines = [
        f"Strict LOO crush validation ({report.n_eval} non-266 crushable vanilla cars, {report.n_pairs} vanilla/Forza pairs):",
        f"  Zero crush:       146 med/mean = {report.zero_146[0]:.1f} / {report.zero_146[1]:.1f} mm | "
        f"48 med/mean = {report.zero_48[0]:.1f} / {report.zero_48[1]:.1f} mm",
    ]
    if report.desanne_146 and report.desanne_48:
        lines.append(
            f"  Desanne 266 NN:   146 med/mean = {report.desanne_146[0]:.1f} / {report.desanne_146[1]:.1f} mm | "
            f"48 med/mean = {report.desanne_48[0]:.1f} / {report.desanne_48[1]:.1f} mm"
        )
    b146 = (
        f" (beats 266: {report.beats_desanne_146[0]}/{report.beats_desanne_146[1]})" if report.beats_desanne_146 else ""
    )
    b48 = f" (beats 266: {report.beats_desanne_48[0]}/{report.beats_desanne_48[1]})" if report.beats_desanne_48 else ""
    lines.extend(
        [
            f"  Strict LOO:       146 med/mean = {report.loo_146[0]:.1f} / {report.loo_146[1]:.1f} mm{b146} | "
            f"48 med/mean = {report.loo_48[0]:.1f} / {report.loo_48[1]:.1f} mm{b48}",
            f"  Strict LMFO:      146 med/mean = {report.lmfo_146[0]:.1f} / {report.lmfo_146[1]:.1f} mm | "
            f"48 med/mean = {report.lmfo_48[0]:.1f} / {report.lmfo_48[1]:.1f} mm",
            f"  48-pair holdout:  48  med/mean = {report.holdout_48[0]:.1f} / {report.holdout_48[1]:.1f} mm",
            f"Planar UV1 non-lit shatter-tile leaks: {report.uv1_shatter_leaks} / {report.uv1_total_nonlit}",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    report = run_loo()
    print(format_loo_report(report))


if __name__ == "__main__":
    main()
