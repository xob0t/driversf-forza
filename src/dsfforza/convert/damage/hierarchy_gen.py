"""Host-free UPVH hierarchy generator against a single well-understood template (266 Desanne).

Builds a complete AWHF hierarchy from a Forza car's detected panels and geometry using
``upvh_writer.make_header``, ``make_record``, ``Node``, and ``Tree.encode(derive_flags=True)``
with zero blind-copied header or record template bytes.

Physical panel properties (pure-X tilted OBBs / car-aligned AABBs, 20 kg/m^3 mass with
5 kg floor, exact solid-cuboid / cylinder inertia, and confirmed-static hinge defaults)
are derived directly via ``damage.tree`` (PR #1110), and the compound root collision
hull is derived directly from Forza's structural exterior shell via ``damage.hull``
(#903 Item 4c). ``ROLE_TEMPLATES_266`` holds only the per-role structural schema.

See ``research/host-free.md``, ``research/hierarchy.md``, ``research/upvh.md``,
``research/marker-roles.md``, and ``research/pdl.md``.
"""

from __future__ import annotations

import itertools
import math
import struct
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from dsfforza.build.clone_vehicle import vanilla_like_uid
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.cockpit.geometry import quat_from_to
from dsfforza.convert.cockpit.hierarchy import (
    GAUGE_ROLES,
    roof_drop,
    seat_for_marker,
)
from dsfforza.convert.damage.core import MOUNT_REACH, MOUNT_TOUCH, NOT_MOVED, Box
from dsfforza.convert.damage.exposed import engine_placement
from dsfforza.convert.damage.hull import (
    RootHullSpec,
    build_root_hull,
    build_root_hull_from_box,
    build_root_hull_from_shell,
    extract_structural_shell,
    pack_root_hull_pdl,
    replace_root_hull_in_upvh,
    y_ground_from_upvh,
)
from dsfforza.convert.damage.markers import (
    FRONT_BUMPER_ROLE,
    _glass_pose,
    engine_marker_target,
    tail_trail_targets,
)
from dsfforza.convert.damage.parts import part_components_arrays
from dsfforza.convert.damage.tree import (
    BODY_MIN_MASS,
    PDL_SHAPE_BOX,
    PDL_SHAPE_CYLINDER,
    TILTED_PANEL_ROLES,
    hinge_defaults,
    panel_body_mass,
    panel_box_from_points,
    panel_box_inertia,
    rebuild_pdl_bounds,
    robust_box,
)
from dsfforza.formats import upvh
from dsfforza.formats.carbin import pool_arrays
from dsfforza.formats.upvh_writer import Node, Tree, make_header, make_record

Vec3 = tuple[float, float, float]
Quat4 = tuple[float, float, float, float]

_IDENT_3X4: tuple[float, ...] = (
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
)
_IDENT_4X4: tuple[float, ...] = (
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
)
# PDL cylinder local Y axis -> car X axle (90 deg about Z, verified on 266 Desanne).
_CYL_X_MAT4: tuple[float, ...] = (
    0.0,
    -1.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
)
_IDENT_QUAT: Quat4 = (0.0, 0.0, 0.0, 1.0)
_LEFT_WHEEL_QUAT: Quat4 = (0.0, 1.0, 0.0, 0.0)  # -x wheels (roles 28, 30)

# Unread donor marker roles proven to have zero static readers in Driver.exe 1.04
# (research/marker-roles.md). Never emitted by the host-free generator.
UNREAD_MARKER_ROLES = frozenset({69, 70, 71, 72, 73, 74, 75, 76, 92})

# Engine limits (research/host-free.md, research/damage.md, research/lights-re.md).
MAX_SLOTS = 32
MAX_MODELS = 64
MAX_LIGHTS = 31
MAX_EXHAUSTS = 4

# Vanilla 266 (Saloon 15 / Desanne) attachment+0x18..+0x1F trailer for role 85
# (ETrailType=0, 290/296 vanilla role-85 rows).
_ROLE85_ATTACH_TAIL = b"\x00" + b"\xff" * 7

# Default vanilla 266 Desanne gauge sweeps (degrees per 80 mph / 5000 rpm) and steering column.
_DEFAULT_GAUGE_SWEEP = {2: 95, 1: 137}
_DEFAULT_STEERING_AXIS: Vec3 = (0.0, 0.4134, -0.9105)
# Exact suspension pivot Y above wheel hub on vanilla 266 Desanne:
# front (rec 31 role 188 hinge Y -0.265066 minus rec 35 role 27 hub Y -0.398422)
# rear  (rec 63 role 190 hinge Y -0.278320 minus rec 65 role 29 hub Y -0.398422)
_FRONT_SUSP_DY_266 = 0.133355
_REAR_SUSP_DY_266 = 0.120102
_MIN_HALF_EXTENT = 0.01  # m: non-degenerate box half-extent fallback for degenerate/synthetic boxes


# --- per-role structural schema (266 Desanne + vanilla fleet modes) -------------------


@dataclass(frozen=True)
class RoleTemplate:
    """Per-role structural schema for a generated UPVH record.

    Physical panel properties (pure-X tilted OBBs / car-aligned AABBs, 20 kg/m^3 mass
    with 5 kg floor, exact solid-cuboid / cylinder inertia, and confirmed-static hinge
    limits/stiffness) are derived directly via ``damage.tree`` (PR #1110).
    """

    role: int
    record_type: int = 1
    slotted: bool = True
    can_detach: bool = False
    has_mirror: bool = False
    has_hinge: bool = False
    hinge_axis: Vec3 = (0.0, 0.0, 0.0)
    has_body: bool = False
    has_collision: bool = False
    pdl_shape: int = PDL_SHAPE_BOX
    has_lod_link: bool = False
    lod_link_interior: bool = False


def _role_templates_266() -> dict[int, RoleTemplate]:
    """Per-role structural schema matching vanilla 266 (Saloon 15 / Desanne),
    plus vanilla fleet modes for roles absent on 266 (124 spoiler/hatch, 52/53 van side doors)."""
    rows = [
        # Chassis shell & front structure (266 recs 2, 44).
        RoleTemplate(38, slotted=True, has_body=True, has_collision=True),
        RoleTemplate(37, slotted=False, has_body=True, has_collision=True),
        # Steering wheel (266 rec 11) and gauge cluster (266 rec 26).
        RoleTemplate(1, slotted=True, has_hinge=True, hinge_axis=_DEFAULT_STEERING_AXIS),
        RoleTemplate(
            185,
            slotted=True,
            has_hinge=True,
            hinge_axis=(-1.0, 0.0, 0.0),
            has_lod_link=True,
            lod_link_interior=True,
        ),
        # Suspension & steering knuckles (266 recs 31, 32, 34, 63).
        RoleTemplate(
            188,
            slotted=True,
            has_hinge=True,
            hinge_axis=(-1.0, 0.0, 0.0),
            has_lod_link=True,
            lod_link_interior=True,
        ),
        RoleTemplate(
            190,
            slotted=True,
            has_hinge=True,
            hinge_axis=(-1.0, 0.0, 0.0),
            has_lod_link=True,
            lod_link_interior=True,
        ),
        RoleTemplate(156, slotted=True, has_hinge=True, hinge_axis=(-1.0, 0.0, 0.0)),
        RoleTemplate(155, slotted=True, has_hinge=True, hinge_axis=(-1.0, 0.0, 0.0)),
        # Glass panels (266 rec 29 windscreen / rec 61 rear window; slotless).
        RoleTemplate(8, slotted=False, has_body=True, has_collision=True),
        # Front doors (266 recs 36, 40) and rear doors (266 recs 66, 70).
        RoleTemplate(
            32, can_detach=True, has_hinge=True, hinge_axis=(0.0, 1.0, 0.0), has_body=True, has_collision=True
        ),
        RoleTemplate(
            31, can_detach=True, has_hinge=True, hinge_axis=(0.0, -1.0, 0.0), has_body=True, has_collision=True
        ),
        RoleTemplate(
            55, can_detach=True, has_hinge=True, hinge_axis=(0.0, 1.0, 0.0), has_body=True, has_collision=True
        ),
        RoleTemplate(
            54, can_detach=True, has_hinge=True, hinge_axis=(0.0, -1.0, 0.0), has_body=True, has_collision=True
        ),
        # Van/utility side doors (not on 266; vanilla dngvehicles.sp fleet mode: spool 186).
        RoleTemplate(
            53, can_detach=True, has_hinge=True, hinge_axis=(0.0, 0.0, -1.0), has_body=True, has_collision=True
        ),
        RoleTemplate(
            52, can_detach=True, has_hinge=True, hinge_axis=(0.0, 0.0, 1.0), has_body=True, has_collision=True
        ),
        # Mirrors (266 recs 37, 42).
        RoleTemplate(41, can_detach=True, has_mirror=True, has_body=True, has_collision=True),
        RoleTemplate(40, can_detach=True, has_mirror=True, has_body=True, has_collision=True),
        # Headlights (266 recs 45, 50).
        RoleTemplate(51, can_detach=True, has_body=True, has_collision=True),
        RoleTemplate(50, can_detach=True, has_body=True, has_collision=True),
        # Front wings (266 recs 55, 56).
        RoleTemplate(
            34, can_detach=True, has_hinge=True, hinge_axis=(0.0, -1.0, 0.0), has_body=True, has_collision=True
        ),
        RoleTemplate(
            33, can_detach=True, has_hinge=True, hinge_axis=(0.0, 1.0, 0.0), has_body=True, has_collision=True
        ),
        # Bumpers (266 recs 57, 72).
        RoleTemplate(
            35, can_detach=True, has_hinge=True, hinge_axis=(0.0, 0.0, 1.0), has_body=True, has_collision=True
        ),
        RoleTemplate(
            36, can_detach=True, has_hinge=True, hinge_axis=(0.0, 0.0, 1.0), has_body=True, has_collision=True
        ),
        # Bonnet (266 rec 59) and boot (266 rec 68).
        RoleTemplate(
            4, can_detach=True, has_hinge=True, hinge_axis=(-1.0, 0.0, 0.0), has_body=True, has_collision=True
        ),
        RoleTemplate(5, can_detach=True, has_hinge=True, hinge_axis=(1.0, 0.0, 0.0), has_body=True, has_collision=True),
        # Spoiler / hatch (not on 266; vanilla dngvehicles.sp 43/49 unhinged detachable).
        RoleTemplate(124, can_detach=True, has_body=True, has_collision=True),
        # Exhaust parts (266 recs 14, 24).
        RoleTemplate(136, can_detach=True, has_body=True, has_collision=True),
        RoleTemplate(15, can_detach=True, has_body=True, has_collision=True),
        # Wheels (type 2; 266 recs 33, 35, 64, 65; runtime flags match 148/150 vanilla wheels).
        *(
            RoleTemplate(
                w_role,
                record_type=2,
                slotted=False,
                can_detach=False,
                has_hinge=True,
                hinge_axis=(1.0, 0.0, 0.0),
                has_body=True,
                has_collision=True,
                pdl_shape=PDL_SHAPE_CYLINDER,
                has_lod_link=True,
                lod_link_interior=False,
            )
            for w_role in (27, 28, 29, 30)
        ),
    ]
    return {rt.role: rt for rt in rows}


ROLE_TEMPLATES_266: dict[int, RoleTemplate] = _role_templates_266()


def load_role_templates_from_upvh(data: bytes) -> dict[int, RoleTemplate]:
    """Extract per-role ``RoleTemplate`` structural rows directly from a vanilla UPVH
    (e.g. 266 Desanne). Preserves the first occurrence of each ``(type, role)`` pair."""
    h = upvh.parse(data)
    hinges = h.table("hinges")
    links = h.lod_links()
    out: dict[int, RoleTemplate] = {}
    for r in h.records:
        if r.type not in (1, 2) or r.role in out:
            continue
        fl = upvh.read_record_flags(r.raw)
        h_axis: Vec3 = struct.unpack_from("<3f", hinges[r.hinge], 0x10) if r.hinge >= 0 else (0.0, 0.0, 0.0)
        pdl_shape = data[h.pdl_offset + 0x10 + r.collision + 0x10 + 0x44] if r.collision >= 0 else PDL_SHAPE_BOX
        has_ll = r.lod_link >= 0
        ll_int = has_ll and links[r.lod_link][0] is not None
        out[r.role] = RoleTemplate(
            role=r.role,
            record_type=r.type,
            slotted=r.type == 1 and r.slot >= 0,
            can_detach=bool(fl & upvh.FLAG_CAN_DETACH) if r.type == 1 else False,
            has_mirror=r.mirror >= 0,
            has_hinge=r.hinge >= 0,
            hinge_axis=h_axis,
            has_body=r.body >= 0,
            has_collision=r.collision >= 0,
            pdl_shape=pdl_shape,
            has_lod_link=has_ll,
            lod_link_interior=ll_int,
        )
    return out


# --- pluggable specs & detected Forza layout ------------------------------------------


@dataclass(frozen=True)
class PanelOverride:
    """Optional per-role physical override (e.g. from #903 Item 4b derived PDL/hinge/mass)."""

    pdl_model: bytes | None = None
    mass: float | None = None
    body_rot: tuple[float, ...] | None = None
    hinge_pivot: Vec3 | None = None
    hinge_axis: Vec3 | None = None
    hinge_limit: float | None = None
    hinge_param: float | None = None


@dataclass(frozen=True)
class LightSpec:
    """One type-17 light entry to place directly under its resolved parent role."""

    parent_role: int
    position: Vec3
    direction: Vec3
    light_id: int
    flags: int


@dataclass(frozen=True)
class ExhaustSpec:
    """One role-77 exhaust marker leaf (max 4 per vehicle)."""

    position: Vec3
    quaternion: Quat4
    side: int | None = None  # +1 for role 15 (+x), -1 for role 136 (-x), None for chassis (38)


@dataclass(frozen=True)
class GaugeSpec:
    """One type-18 dashboard needle record under role 185 (2=speedo, 1=tach)."""

    gauge_id: int
    pivot: Vec3
    quaternion: Quat4 = _IDENT_QUAT
    sweep: int = 95
    hide: int = 0


@dataclass
class CarLayout:
    """Detected physical layout of a Forza car in DSF model space (zero donor UPVH)."""

    body_box: Box
    body_class: str
    doors: int
    open_top: bool
    wheel_hubs: dict[int, Vec3]  # roles 27, 28, 29, 30 -> (x, y, z)
    front_tyre: tuple[float, float]  # (radius, width)
    rear_tyre: tuple[float, float]  # (radius, width)
    split_rear_wheel: bool = False
    panels: dict[int, Box] = field(default_factory=dict)
    mirror_parents: dict[int, int] = field(default_factory=dict)  # 40/41 -> parent role
    windscreen: tuple[Box, Vec3, Quat4] | None = None
    rear_glass: tuple[Box, Vec3, Quat4] | None = None
    door_glass_markers: dict[int, Vec3] = field(default_factory=dict)  # 65 (+x) / 67 (-x)
    steering_pivot: Vec3 = (0.42, 0.16, 0.45)
    steering_axis: Vec3 = _DEFAULT_STEERING_AXIS
    driver_seat: Vec3 = (0.42, -0.31, 0.02)
    passenger_seat: Vec3 = (-0.42, -0.31, 0.02)
    seat_quat: Quat4 = _IDENT_QUAT
    cluster_pivot: Vec3 = (0.42, 0.22, 0.72)
    gauges: list[GaugeSpec] = field(default_factory=list)
    exhausts: list[ExhaustSpec] = field(default_factory=list)
    engine_pos: Vec3 = (0.0, 0.07, 1.5)
    tail_trails: tuple[Vec3, Vec3] = ((-0.6, 0.1, -2.0), (0.6, 0.1, -2.0))  # (-x, +x)
    lights: list[LightSpec] = field(default_factory=list)
    has_side_doors: bool = False
    panel_points: dict[int, np.ndarray] = field(default_factory=dict)
    panel_tris: dict[int, np.ndarray] = field(default_factory=dict)
    panel_tris_paint: dict[int, np.ndarray] = field(default_factory=dict)
    windscreen_points: np.ndarray | None = None
    rear_glass_points: np.ndarray | None = None
    root_hull: RootHullSpec | None = None
    panel_hinges: dict[int, tuple[Vec3, Vec3]] = field(default_factory=dict)
    spoiler_on_chassis: bool = False
    axle_mid_z: float | None = None


@dataclass
class GeneratedHierarchy:
    """Result of host-free UPVH generation."""

    upvh: bytes
    tree: Tree
    full_part_uids: list[bytes]
    interior_part_uids: list[bytes]
    exterior_part_uids: list[bytes]
    role_to_part: dict[int, int]
    role_to_pair: dict[int, tuple[int, int]]
    layout: CarLayout
    report: dict


# --- PDL & table entry builders -------------------------------------------------------


def pack_pdl_primitive(
    mat4: tuple[float, ...],
    shape: int,
    extents: Vec3,
    *,
    active: bool = True,
    flags: int = 0,
) -> bytes:
    """Pack one 96-byte PDL collision primitive (Driver.exe 00BD1E00 / 00BD4340)."""
    # +0x40: u32 stride (0x60)
    # +0x44: u8 shape (0 box, 1 cylinder, 2 sphere)
    # +0x45: u8 0x09 on active primitives, 0x00 on compound aggregate prim 0 (266 Desanne)
    # +0x46: u16 flags (0x0000 normal)
    # +0x48..+0x4F: 8 zero bytes
    # +0x50..+0x5F: vec4 (e0, e1, e2, 0.0)
    return struct.pack(
        "<16fIBBH8x4f",
        *mat4,
        0x60,
        shape,
        0x09 if active else 0x00,
        flags,
        extents[0],
        extents[1],
        extents[2],
        0.0,
    )


def make_box_pdl(
    half_extents: Vec3,
    *,
    body_rot: np.ndarray | None = None,
    centre: Vec3 = (0.0, 0.0, 0.0),
    allow_flat: bool = False,
) -> bytes:
    """Build a single-box PDL model (112 bytes) with exact 00BD5200 bounding radius."""
    raw = (float(half_extents[0]), float(half_extents[1]), float(half_extents[2]))
    if allow_flat and all(v >= 0.0 for v in raw) and sum(v > 0.0 for v in raw) >= 2:
        ex, ey, ez = raw
    else:
        ex = max(_MIN_HALF_EXTENT, raw[0])
        ey = max(_MIN_HALF_EXTENT, raw[1])
        ez = max(_MIN_HALF_EXTENT, raw[2])
    mat = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, centre[0], centre[1], centre[2], 1.0)
    prim = pack_pdl_primitive(mat, PDL_SHAPE_BOX, (ex, ey, ez), active=True)
    buf = bytearray(struct.pack("<IIfI", 0x10 + 0x60, 0x60, 0.0, 1) + prim)
    rebuild_pdl_bounds(buf, 0, body_rot=body_rot)
    return bytes(buf)


def make_cylinder_pdl(radius: float, width: float) -> bytes:
    """Build a single-cylinder wheel PDL model (112 bytes, local Y mapped onto car X axle)
    with exact 00BD5200 bounding radius sqrt((w/2)^2 + 2 * r^2)."""
    hw = max(_MIN_HALF_EXTENT, float(width) * 0.5)
    rad = max(_MIN_HALF_EXTENT, float(radius))
    prim = pack_pdl_primitive(_CYL_X_MAT4, PDL_SHAPE_CYLINDER, (hw, rad, 0.0), active=True)
    buf = bytearray(struct.pack("<IIfI", 0x10 + 0x60, 0x60, 0.0, 1) + prim)
    rebuild_pdl_bounds(buf, 0)
    return bytes(buf)


def make_root_hull_pdl(source: CarLayout | RootHullSpec | Box, *, y_ground: float | None = None) -> bytes:
    """Build a host-free compound root collision hull PDL via ``damage.hull`` with
    exact ``Driver.exe 00BD5200`` aggregate ``prim 0`` and bounding radius."""
    if isinstance(source, RootHullSpec):
        return pack_root_hull_pdl(source)
    if isinstance(source, CarLayout):
        if source.root_hull is not None:
            return pack_root_hull_pdl(source.root_hull)
        yg = y_ground
        if yg is None and source.wheel_hubs:
            yg = min(
                source.wheel_hubs[27][1] - source.front_tyre[0],
                source.wheel_hubs[29][1] - source.rear_tyre[0],
            )
        return pack_root_hull_pdl(build_root_hull_from_box(source.body_box, y_ground=yg))
    return pack_root_hull_pdl(build_root_hull_from_box(source, y_ground=y_ground))


def pack_hinge(pivot: Vec3, axis: Vec3, limit: float, param: float) -> bytes:
    """Pack one 48-byte UPVH hinge entry (pivot w=1, axis w=0, +0x28..+0x2F zero)."""
    ax_len = math.sqrt(axis[0] ** 2 + axis[1] ** 2 + axis[2] ** 2)
    unit = (axis[0] / ax_len, axis[1] / ax_len, axis[2] / ax_len) if ax_len > 1e-9 else (1.0, 0.0, 0.0)
    return struct.pack("<4f4f2f8x", pivot[0], pivot[1], pivot[2], 1.0, unit[0], unit[1], unit[2], 0.0, limit, param)


def pack_body(centre: Vec3, inertia: Vec3, mass: float, body_rot: tuple[float, ...] = _IDENT_3X4) -> bytes:
    """Pack one 176-byte (0xB0) UPVH rigid-body entry.

    Body +0x30 stores ``-(R_body^T @ centre)`` with ``w = 1.0`` (matching Driver.exe and
    ``DamagePlan._move_body``); +0x50 is 4x4 identity and +0x90..+0xAF are 32 zero bytes.
    """
    rows = (body_rot[0:3], body_rot[4:7], body_rot[8:11])
    pos = tuple(-sum(rows[k][a] * centre[k] for k in range(3)) for a in range(3))
    return struct.pack(
        "<12f4f4f16f32x",
        *body_rot,
        pos[0],
        pos[1],
        pos[2],
        1.0,
        inertia[0],
        inertia[1],
        inertia[2],
        mass,
        *_IDENT_4X4,
    )


def pack_marker(position: Vec3, quaternion: Quat4 = _IDENT_QUAT) -> bytes:
    """Pack one 32-byte UPVH marker entry (position w=1)."""
    return struct.pack("<4f4f", position[0], position[1], position[2], 1.0, *quaternion)


def pack_seat(gauge: GaugeSpec) -> bytes:
    """Pack one 48-byte UPVH gauge ('seat') entry (+0x29..+0x2F zero)."""
    p = gauge.pivot
    return struct.pack("<4f4fIIB7x", p[0], p[1], p[2], 1.0, *gauge.quaternion, gauge.gauge_id, gauge.sweep, gauge.hide)


def pack_mirror(position: Vec3) -> bytes:
    """Pack one 16-byte UPVH mirror entry (w=1)."""
    return struct.pack("<4f", position[0], position[1], position[2], 1.0)


def pack_wheel(hub: Vec3) -> bytes:
    """Pack one 32-byte UPVH wheel entry (quat (0,1,0,0) at -x, identity at +x)."""
    quat = _LEFT_WHEEL_QUAT if hub[0] < 0.0 else _IDENT_QUAT
    return struct.pack("<4f4f", hub[0], hub[1], hub[2], 1.0, *quat)


def pack_lod_link(interior_uid: bytes | None, exterior_uid: bytes | None) -> bytes:
    """Pack one 16-byte UPVH LOD-link entry (32-bit halves swapped, -1 = none)."""
    lo = upvh.NONE_UID if interior_uid is None else upvh.swap_uid(interior_uid)
    hi = upvh.NONE_UID if exterior_uid is None else upvh.swap_uid(exterior_uid)
    return lo + hi


def pack_attachment(position: Vec3, exterior_part_uid: bytes, tail: bytes = _ROLE85_ATTACH_TAIL) -> bytes:
    """Pack one 32-byte UPVH attachment entry (w=1, swapped exterior part UID, 8-byte tail)."""
    return struct.pack("<4f", position[0], position[1], position[2], 1.0) + upvh.swap_uid(exterior_part_uid) + tail


def pack_light(light: LightSpec) -> bytes:
    """Pack one 64-byte UPVH light entry (w=(1,0), pi, pi, id, flags, 16-byte zero tail)."""
    p, d = light.position, light.direction
    return struct.pack(
        "<4f4f2f2I16x",
        p[0],
        p[1],
        p[2],
        1.0,
        d[0],
        d[1],
        d[2],
        0.0,
        math.pi,
        math.pi,
        light.light_id,
        light.flags,
    )


def wheel_cylinder_inertia(mass: float, radius: float, width: float) -> Vec3:
    """Exact solid-cylinder principal inertia (Ix = m*r^2/2, Iy = Iz = m*(3*r^2 + w^2)/12)
    about the wheel spin axis X (matches vanilla 266 Desanne to 5 decimal places)."""
    ix = 0.5 * mass * radius * radius
    iyz = mass * (3.0 * radius * radius + width * width) / 12.0
    return (ix, iyz, iyz)


# --- Forza layout detection (host-free) -----------------------------------------------


def _placed_section_tris(section, place, *, skip_hidden: bool = True) -> np.ndarray:
    """Placed finest-LOD triangles (T, 3, 3) in DSF model space for one Forza section."""
    lods = [
        sub.lod
        for sub in section.subsections
        if sub.lod > 0 and (not skip_hidden or fm.classify(sub.material)[0] != fm.SKIP)
    ]
    if not lods:
        return np.zeros((0, 3, 3), dtype=np.float64)
    finest = min(lods)
    dy, dz = place.dy, place.dz
    chunks = []
    for sub in section.subsections:
        if sub.lod != finest:
            continue
        if skip_hidden and fm.classify(sub.material)[0] == fm.SKIP:
            continue
        t_arr = sub.tri_array()
        if not len(t_arr):
            continue
        pos = pool_arrays(section.vertices_for(sub))[0]
        placed = np.column_stack((-pos[:, 0], pos[:, 1] + dy, -pos[:, 2] + dz))
        chunks.append(placed[t_arr])
    if not chunks:
        return np.zeros((0, 3, 3), dtype=np.float64)
    return chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)


def _box_from_tris(tris: np.ndarray) -> Box | None:
    if not len(tris):
        return None
    pts = tris.reshape(-1, 3)
    lo = pts.min(axis=0)
    hi = pts.max(axis=0)
    return Box((float(lo[0]), float(lo[1]), float(lo[2])), (float(hi[0]), float(hi[1]), float(hi[2])))


def _merge_boxes(boxes: list[Box]) -> Box | None:
    if not boxes:
        return None
    return Box(
        tuple(min(b.lo[a] for b in boxes) for a in range(3)),
        tuple(max(b.hi[a] for b in boxes) for a in range(3)),
    )


def _section_tris_by_name(car, place, *, exclude_sections: frozenset[str] = frozenset()) -> dict[str, np.ndarray]:
    """Finest-LOD placed triangles keyed by lowercase ``glass_name(section.name)``."""
    groups: dict[str, list[np.ndarray]] = defaultdict(list)
    for section in car.body:
        if section.name in exclude_sections:
            continue
        tris = _placed_section_tris(section, place)
        if len(tris):
            groups[fm.glass_name(section.name)].append(tris)
    return {k: (v[0] if len(v) == 1 else np.concatenate(v, axis=0)) for k, v in groups.items()}


# Xbox carbin internal structural shader techniques (forza_materials.py TRIM table)
# representing underbody, frame rails, engine-bay panels, roll cages, or black
# wheel-well liners rather than exterior painted/carbon/matte/plastic bodywork.
_INTERNAL_STRUCTURAL_MATS = frozenset(
    {"black", "frame", "bottom", "bottom_2", "undercarriage", "engine", "cage", "bumper_frame"}
)


@dataclass(frozen=True, slots=True)
class _BodyComponent:
    """One vertex-index connected component of Forza's ``body`` section."""

    pts: np.ndarray
    tri_paint: np.ndarray
    box: Box
    area: float
    paint_area: float
    door_role: int | None = None
    internal_only: bool = False
    yz_pos_area: float = 0.0
    yz_neg_area: float = 0.0
    xz_area: float = 0.0
    is_fender: bool = False

    def is_side_facing(self, side_sign: float) -> bool:
        """True when outward lateral (YZ-projected) area exceeds horizontal (XZ-projected)
        area (pure 45-degree side-vs-horizontal check: rejects horizontal sills/rockers,
        undertrays, window ledges, and roofs while keeping vertical/tumblehome doors)."""
        yz = self.yz_pos_area if side_sign > 0.0 else self.yz_neg_area
        return yz > self.xz_area


def _collect_body_mesh(
    car, place
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]:
    """Collect finest-LOD placed vertices, triangle indices, per-triangle paint flags,
    proved FH4 ``DoorSection`` roles, internal-structural material flags, and ``FenderSection``
    flags across all ``body`` sections (excluding ``FixedWingSection`` draws)."""
    from dsfforza.convert import fh4_doors, fh4_glass
    from dsfforza.convert.fh4.lids import FixedWingSection
    from dsfforza.convert.fh4.parts import FenderSection

    door_bone_role = dict(fh4_doors.ALL_DOOR_ROLES)
    dy, dz = place.dy, place.dz
    pool_off: dict[int, int] = {}
    pts_chunks: list[np.ndarray] = []
    tri_chunks: list[np.ndarray] = []
    paint_chunks: list[np.ndarray] = []
    door_chunks: list[np.ndarray] = []
    internal_chunks: list[np.ndarray] = []
    fender_chunks: list[np.ndarray] = []
    nv = 0
    for s in car.body:
        if s.name.lower() != "body":
            continue
        lods = [sub.lod for sub in s.subsections if sub.lod > 0 and fm.classify(sub.material)[0] != fm.SKIP]
        if not lods:
            continue
        finest = min(lods)
        for sub in s.subsections:
            if sub.lod != finest or fm.classify(sub.material)[0] == fm.SKIP or isinstance(sub, FixedWingSection):
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pool = s.vertices_for(sub)
            pid = id(pool)
            if pid not in pool_off:
                p = pool_arrays(pool)[0]
                placed = np.column_stack((-p[:, 0], p[:, 1] + dy, -p[:, 2] + dz))
                pool_off[pid] = nv
                pts_chunks.append(placed)
                nv += len(placed)
            tri_chunks.append(t_arr + pool_off[pid])
            paint_chunks.append(np.full(len(t_arr), fm.classify(sub.material)[0] == fm.PAINT, dtype=bool))
            d_role = door_bone_role.get(sub.origin.bone, 0) if isinstance(sub, fh4_glass.DoorSection) else 0
            door_chunks.append(np.full(len(t_arr), d_role, dtype=np.int16))
            internal_chunks.append(np.full(len(t_arr), sub.material.lower() in _INTERNAL_STRUCTURAL_MATS, dtype=bool))
            fender_chunks.append(np.full(len(t_arr), isinstance(sub, FenderSection), dtype=bool))
    if not tri_chunks:
        empty_b = np.empty(0, dtype=bool)
        return (
            np.empty((0, 3), dtype=np.float64),
            np.empty((0, 3), dtype=np.int64),
            empty_b,
            np.empty(0, dtype=np.int16),
            empty_b,
            empty_b,
            0,
        )
    all_pts = pts_chunks[0] if len(pts_chunks) == 1 else np.concatenate(pts_chunks, axis=0)
    all_tris = tri_chunks[0] if len(tri_chunks) == 1 else np.concatenate(tri_chunks, axis=0)
    all_paint = paint_chunks[0] if len(paint_chunks) == 1 else np.concatenate(paint_chunks, axis=0)
    all_door = door_chunks[0] if len(door_chunks) == 1 else np.concatenate(door_chunks, axis=0)
    all_internal = internal_chunks[0] if len(internal_chunks) == 1 else np.concatenate(internal_chunks, axis=0)
    all_fender = fender_chunks[0] if len(fender_chunks) == 1 else np.concatenate(fender_chunks, axis=0)
    return all_pts, all_tris, all_paint, all_door, all_internal, all_fender, nv


def _body_shutline_components(car, place) -> tuple[list[_BodyComponent], list[int]]:
    """Connected exterior components of Forza's ``body`` mesh along real carbin shut lines
    (shared vertex indices within each vertex pool, matching ``damage/parts.py``).

    Returns ``(components, all_tri_comp_ids)`` with per-triangle paint flags, painted area,
    proved FH4 ``fh4_glass.DoorSection`` roles (``31``/``32``/``54``/``55``), internal-material
    flags, and FH4 ``FenderSection`` flags.
    """
    all_pts, all_tris, all_paint, all_door, all_internal, all_fender, nv = _collect_body_mesh(car, place)
    if not len(all_tris):
        return [], []
    comps = part_components_arrays(all_tris, nv)
    tri_pts = all_pts[all_tris]
    cross = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    yz_pos = np.maximum(0.0, 0.5 * cross[:, 0])
    yz_neg = np.maximum(0.0, -0.5 * cross[:, 0])
    xz_abs = np.abs(0.5 * cross[:, 1])
    by_comp: dict[int, list[int]] = defaultdict(list)
    for ti, cid in enumerate(comps):
        by_comp[cid].append(ti)
    out: list[_BodyComponent] = []
    for idxs in by_comp.values():
        c_areas = areas[idxs]
        area = float(c_areas.sum())
        c_door = all_door[idxs]
        d0 = int(c_door[0])
        door_role = d0 if (d0 and bool((c_door == d0).all())) else None
        is_fender = bool(all_fender[idxs].all())
        if area < 0.05 and door_role is None and not is_fender:
            continue
        c_paint = all_paint[idxs]
        paint_area = float(c_areas[c_paint].sum()) if c_paint.any() else 0.0
        yz_pos_area = float(yz_pos[idxs].sum())
        yz_neg_area = float(yz_neg[idxs].sum())
        xz_area = float(xz_abs[idxs].sum())
        internal_only = bool(all_internal[idxs].all())
        pts = tri_pts[idxs].reshape(-1, 3)
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        box = Box((float(lo[0]), float(lo[1]), float(lo[2])), (float(hi[0]), float(hi[1]), float(hi[2])))
        out.append(
            _BodyComponent(
                pts,
                c_paint,
                box,
                area,
                paint_area,
                door_role,
                internal_only,
                yz_pos_area,
                yz_neg_area,
                xz_area,
                is_fender,
            )
        )
    return out, comps


def _under_box(inner: Box, outer: Box, margin: float = MOUNT_TOUCH) -> bool:
    """True when ``inner`` lies horizontally within ``outer`` (up to ``MOUNT_TOUCH``) and
    below ``outer.hi[1] + margin`` (e.g. an under-hood liner or clamshell inner arch)."""
    return (
        inner.lo[0] >= outer.lo[0] - margin
        and inner.hi[0] <= outer.hi[0] + margin
        and inner.lo[2] >= outer.lo[2] - margin
        and inner.hi[2] <= outer.hi[2] + margin
        and inner.hi[1] <= outer.hi[1] + margin
    )


def _valid_wing_component(
    comp: _BodyComponent,
    side_sign: float,
    front_hub: Vec3,
    hood_box: Box | None,
) -> bool:
    """Verify a front-wing candidate is a genuine exterior fender rather than an inner
    wheel-well liner, under-hood arch/liner, suspension spring/arm, or structural frame.

    Uses pure 3D geometry and Forza material classification (zero fitted thresholds):
    1. Area-weighted mean normal points into the exterior outward/upward half-space
       ``(side_sign, +1, 0) > 0`` (rejects inward walls, downward undertrays, and
       suspension coil springs/wishbones).
    2. For unpainted components (``paint_area <= 0``):
       - not exclusively internal Xbox structural techniques (``_INTERNAL_STRUCTURAL_MATS``);
       - not tucked underneath ``hood`` within ``MOUNT_TOUCH`` (under-hood liners and
         flip-front clamshell inner arches);
       - area-weighted mean normal faces away from the front wheel hub
         ``(n · (centroid - hub) > 0)`` (rejects concave wheel-well liners facing the wheel).
    """
    unpainted = comp.paint_area <= 0.0
    if unpainted and (comp.internal_only or (hood_box is not None and _under_box(comp.box, hood_box))):
        return False
    tri_pts = comp.pts.reshape(-1, 3, 3)
    cr = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
    clen = np.linalg.norm(cr, axis=1)
    valid = clen > 1e-12
    if not valid.any():
        return False
    areas = 0.5 * clen[valid]
    nrms = cr[valid] / clen[valid, None]
    if float(((nrms[:, 0] * side_sign + nrms[:, 1]) * areas).sum()) <= 0.0:
        return False
    if not unpainted:
        return True
    cents = tri_pts[valid].mean(axis=1)
    hub = np.array([abs(front_hub[0]) * side_sign, front_hub[1], front_hub[2]], dtype=np.float64)
    rel = cents - hub
    rlen = np.maximum(np.linalg.norm(rel, axis=1, keepdims=True), 1e-6)
    return float((((nrms * (rel / rlen)).sum(axis=1)) * areas).sum()) > 0.0


def _side_candidates(
    components: list[_BodyComponent],
    side_sign: float,
    z_window: tuple[float, float],
    body_box: Box,
    used: set[int],
    *,
    z_bounds: tuple[float | None, float | None] = (None, None),
    require_paint: bool = False,
    cand_ok=None,
) -> list[tuple[int, _BodyComponent]]:
    """Collect unclaimed side-skin shut-line components on ``side_sign`` (+1/-1)
    whose z-centre lies in ``z_window`` and sits near the outer side of ``body_box``."""
    half_w = max(abs(body_box.lo[0]), abs(body_box.hi[0]))
    z_lo, z_hi = z_window
    min_z_lo, max_z_hi = z_bounds
    out: list[tuple[int, _BodyComponent]] = []
    for idx, comp in enumerate(components):
        if idx in used or comp.area < 0.05:
            continue
        box = comp.box
        cx, _, cz = box.centre
        if cx * side_sign <= 0.35 * half_w:
            continue
        if not (z_lo <= cz <= z_hi) or box.size[2] > 0.65 * body_box.size[2]:
            continue
        if (min_z_lo is not None and box.lo[2] < min_z_lo) or (max_z_hi is not None and box.hi[2] > max_z_hi):
            continue
        if require_paint and comp.paint_area <= 0.0:
            continue
        if cand_ok is not None and not cand_ok(comp, side_sign):
            continue
        out.append((idx, comp))
    return out


def _comp_score(comp: _BodyComponent, *, rank_by_area: bool) -> tuple[float, float]:
    return (comp.area, comp.paint_area) if rank_by_area else (comp.paint_area, comp.area)


def _z_iou_if_y_overlap(a: Box, b: Box) -> float:
    """Longitudinal Z intersection-over-union of two side panels when their vertical Y spans
    overlap (returns 0.0 for longitudinally or vertically disjoint panels)."""
    if min(a.hi[1], b.hi[1]) <= max(a.lo[1], b.lo[1]):
        return 0.0
    inter_z = min(a.hi[2], b.hi[2]) - max(a.lo[2], b.lo[2])
    if inter_z <= 0.0:
        return 0.0
    union_z = max(a.hi[2], b.hi[2]) - min(a.lo[2], b.lo[2])
    return inter_z / union_z if union_z > 1e-6 else 0.0


def _pick_side_component(
    components: list[_BodyComponent],
    side_sign: float,
    z_window: tuple[float, float],
    body_box: Box,
    used: set[int],
    *,
    z_bounds: tuple[float | None, float | None] = (None, None),
    require_paint: bool = False,
    cand_ok=None,
    rank_by_area: bool = False,
) -> tuple[int, _BodyComponent] | None:
    """Pick the best unclaimed side-skin shut-line component on ``side_sign`` (+1/-1)
    whose z-centre lies in ``z_window`` and sits near the outer side of ``body_box``.

    When ``rank_by_area=True`` (front wings, after ``cand_ok`` filters out invalid
    liners/under-hood/structural geometry), candidates rank by ``(area, paint_area)``
    so a small painted speck never overrides a large valid unpainted/carbon fender.
    Otherwise candidates must be side-facing (``is_side_facing``) and rank by
    ``(paint_area, area)``.
    """
    cands = _side_candidates(
        components,
        side_sign,
        z_window,
        body_box,
        used,
        z_bounds=z_bounds,
        require_paint=require_paint,
        cand_ok=cand_ok,
    )
    if not cands:
        return None
    return max(cands, key=lambda item: _comp_score(item[1], rank_by_area=rank_by_area))


def _pick_aligned_pair(
    cands_a: list[tuple[int, _BodyComponent]],
    cands_b: list[tuple[int, _BodyComponent]],
    *,
    rank_by_area: bool = False,
) -> tuple[tuple[int, _BodyComponent] | None, tuple[int, _BodyComponent] | None]:
    """Select the best longitudinally-aligned (+x, -x) door pair by Z-IoU-weighted area
    among vertically-overlapping candidates, falling back to independent per-side picks
    only when no candidate pair overlaps."""
    if not cands_a and not cands_b:
        return None, None
    if not cands_a:
        return None, max(cands_b, key=lambda item: _comp_score(item[1], rank_by_area=rank_by_area))
    if not cands_b:
        return max(cands_a, key=lambda item: _comp_score(item[1], rank_by_area=rank_by_area)), None
    best: tuple[tuple[float, float, float, float], tuple[int, _BodyComponent], tuple[int, _BodyComponent]] | None = None
    for item_a in cands_a:
        pa, sa = _comp_score(item_a[1], rank_by_area=rank_by_area)
        for item_b in cands_b:
            z_iou = _z_iou_if_y_overlap(item_a[1].box, item_b[1].box)
            if z_iou <= 0.0:
                continue
            pb, sb = _comp_score(item_b[1], rank_by_area=rank_by_area)
            score = ((pa + pb) * z_iou, (sa + sb) * z_iou, pa + pb, sa + sb)
            if best is None or score > best[0]:
                best = (score, item_a, item_b)
    if best is not None:
        return best[1], best[2]
    return (
        max(cands_a, key=lambda item: _comp_score(item[1], rank_by_area=rank_by_area)),
        max(cands_b, key=lambda item: _comp_score(item[1], rank_by_area=rank_by_area)),
    )


def _pick_aligned_partner(
    cands: list[tuple[int, _BodyComponent]],
    ref_box: Box,
    *,
    rank_by_area: bool = False,
) -> tuple[int, _BodyComponent] | None:
    """Pick the best unproved opposite-side door overlapping a proved door ``ref_box`` in Z and Y."""
    best: tuple[tuple[float, float, float, float], tuple[int, _BodyComponent]] | None = None
    for item in cands:
        z_iou = _z_iou_if_y_overlap(item[1].box, ref_box)
        if z_iou <= 0.0:
            continue
        p, s = _comp_score(item[1], rank_by_area=rank_by_area)
        score = (p * z_iou, s * z_iou, p, s)
        if best is None or score > best[0]:
            best = (score, item)
    return best[1] if best is not None else None


def _claim_proved_door(
    components: list[_BodyComponent],
    role: int,
    used: set[int],
) -> tuple[np.ndarray, np.ndarray, Box] | None:
    """Claim all proved FH4 ``DoorSection`` components belonging to door ``role`` (31/32/54/55)."""
    hits = [(idx, comp) for idx, comp in enumerate(components) if idx not in used and comp.door_role == role]
    if not hits:
        return None
    for idx, _ in hits:
        used.add(idx)
    pts = hits[0][1].pts if len(hits) == 1 else np.concatenate([c.pts for _, c in hits], axis=0)
    paint = hits[0][1].tri_paint if len(hits) == 1 else np.concatenate([c.tri_paint for _, c in hits], axis=0)
    box = _merge_boxes([c.box for _, c in hits])
    assert box is not None
    return pts, paint, box


def _store_side_hit(
    role: int,
    sign: float,
    hit: tuple[int, _BodyComponent] | None,
    used: set[int],
    panels: dict[int, Box],
    panel_pts: dict[int, np.ndarray],
    panel_tris_paint: dict[int, np.ndarray] | None,
    half_w: float,
    fallback: tuple[float, float, float, float, float] | None,
) -> None:
    if hit is not None:
        used.add(hit[0])
        panel_pts[role], panels[role] = hit[1].pts, hit[1].box
        if panel_tris_paint is not None:
            panel_tris_paint[role] = hit[1].tri_paint
    elif fallback is not None:
        x_frac, y_lo, y_hi, fb_z_lo, fb_z_hi = fallback
        x0, x1 = (half_w * x_frac, half_w) if sign > 0 else (-half_w, -half_w * x_frac)
        panels[role] = Box((x0, y_lo, fb_z_lo), (x1, y_hi, fb_z_hi))


def _assign_side_pair(
    comps: list[_BodyComponent],
    role_pair: tuple[tuple[int, float], tuple[int, float]],
    z_window: tuple[float, float],
    body_box: Box,
    used: set[int],
    panels: dict[int, Box],
    panel_pts: dict[int, np.ndarray],
    panel_tris_paint: dict[int, np.ndarray] | None,
    *,
    fallback: tuple[float, float, float, float, float] | None = None,
    z_bounds: tuple[float | None, float | None] = (None, None),
    require_paint: bool = False,
    cand_ok=None,
    rank_by_area: bool = False,
    claim_proved: bool = False,
    align_pair: bool = False,
    omit_unproved_partner: bool = False,
) -> None:
    """Resolve a symmetric +x/-x panel pair from shut-line components (or synthetic fallback box).

    When ``align_pair=True`` (front/rear doors), unproved left/right components are selected
    jointly by Z-IoU-weighted area among vertically-overlapping pairs so split skins or
    asymmetric side panels never select opposite ends of the vehicle (#1354).
    """
    half_w = max(abs(body_box.lo[0]), abs(body_box.hi[0]))
    proved_boxes: dict[int, Box] = {}
    if claim_proved:
        for role, _ in role_pair:
            proved = _claim_proved_door(comps, role, used)
            if proved is not None:
                panel_pts[role], tri_paint, panels[role] = proved
                proved_boxes[role] = panels[role]
                if panel_tris_paint is not None:
                    panel_tris_paint[role] = tri_paint

    if align_pair and len(proved_boxes) < len(role_pair):
        (role_a, sign_a), (role_b, sign_b) = role_pair
        cands_a = (
            []
            if role_a in proved_boxes
            else _side_candidates(
                comps,
                sign_a,
                z_window,
                body_box,
                used,
                z_bounds=z_bounds,
                require_paint=require_paint,
                cand_ok=cand_ok,
            )
        )
        cands_b = (
            []
            if role_b in proved_boxes
            else _side_candidates(
                comps,
                sign_b,
                z_window,
                body_box,
                used,
                z_bounds=z_bounds,
                require_paint=require_paint,
                cand_ok=cand_ok,
            )
        )
        if role_a in proved_boxes:
            hit_b = _pick_aligned_partner(cands_b, proved_boxes[role_a], rank_by_area=rank_by_area)
            _store_side_hit(role_b, sign_b, hit_b, used, panels, panel_pts, panel_tris_paint, half_w, None)
        elif role_b in proved_boxes:
            hit_a = _pick_aligned_partner(cands_a, proved_boxes[role_b], rank_by_area=rank_by_area)
            _store_side_hit(role_a, sign_a, hit_a, used, panels, panel_pts, panel_tris_paint, half_w, None)
        else:
            hit_a, hit_b = _pick_aligned_pair(cands_a, cands_b, rank_by_area=rank_by_area)
            # On Xbox (no FH4 DoorSection bones: omit_unproved_partner=True), when exactly
            # one side has a real shut-line door (e.g. single-door MER_300SLR_55), omit the
            # absent partner rather than fabricating a synthetic box so DamagePlan._partner()
            # does not suppress the real door. On FH4 cars with zero proved door bones, a
            # one-sided unproved hit is an asymmetric welded body seam (RJ_37_Pro2Truck_16)
            # rather than a genuine single-door car, so keep the fallback partner.
            pair_fb = None if (omit_unproved_partner and (hit_a is not None or hit_b is not None)) else fallback
            _store_side_hit(role_a, sign_a, hit_a, used, panels, panel_pts, panel_tris_paint, half_w, pair_fb)
            _store_side_hit(role_b, sign_b, hit_b, used, panels, panel_pts, panel_tris_paint, half_w, pair_fb)
        return

    for role, sign in role_pair:
        if role in proved_boxes:
            continue
        hit = _pick_side_component(
            comps,
            sign,
            z_window,
            body_box,
            used,
            z_bounds=z_bounds,
            require_paint=require_paint,
            cand_ok=cand_ok,
            rank_by_area=rank_by_area,
        )
        _store_side_hit(role, sign, hit, used, panels, panel_pts, panel_tris_paint, half_w, fallback)


def fender_wing_role(box: Box, mid_z: float) -> int | None:
    """Return DSF wing role 33 (+x left) or 34 (-x right) for a strictly single-sided
    front-half FH4 FenderSection component (DSF +Z forward), else None (chassis 38).

    Bounds (research/hierarchy.md, P0 #2B): non-straddling (`not lo_x < 0 < hi_x`),
    `|cx| >= 0.02 m` (excludes centerline nose trim/emblems), and `cz >= mid_z - 0.1 m`
    (retains front fenders overhanging the A-pillar while keeping rear quarter flares
    on chassis 38).
    """
    if box.lo[0] < 0.0 < box.hi[0]:
        return None
    cx, _, cz = box.centre
    if abs(cx) < 0.02 or cz < mid_z - 0.1:
        return None
    return 33 if cx > 0.0 else 34


def _claim_fender_wings(
    comps: list[_BodyComponent],
    mid_z: float,
    used: set[int],
    panels: dict[int, Box],
    panel_pts: dict[int, np.ndarray],
    panel_tris_paint: dict[int, np.ndarray] | None,
) -> set[int]:
    """Claim all single-sided front-half FH4 FenderSection components into roles 33/34,
    leaving centerline nose bridges and rear-half fenders on chassis 38."""
    by_role: dict[int, list[tuple[int, _BodyComponent]]] = {33: [], 34: []}
    for idx, comp in enumerate(comps):
        if idx in used or not comp.is_fender:
            continue
        f_role = fender_wing_role(comp.box, mid_z)
        if f_role is not None:
            by_role[f_role].append((idx, comp))
    claimed: set[int] = set()
    for role, hits in by_role.items():
        if sum(c.area for _, c in hits) < 0.05:
            continue
        for idx, _ in hits:
            used.add(idx)
        panel_pts[role] = hits[0][1].pts if len(hits) == 1 else np.concatenate([c.pts for _, c in hits], axis=0)
        box = _merge_boxes([c.box for _, c in hits])
        assert box is not None
        panels[role] = box
        if panel_tris_paint is not None:
            panel_tris_paint[role] = (
                hits[0][1].tri_paint if len(hits) == 1 else np.concatenate([c.tri_paint for _, c in hits], axis=0)
            )
        claimed.add(role)
    return claimed


def _detect_doors_and_wings(
    car,
    place,
    body_box: Box,
    front_z: float,
    rear_z: float,
    doors: int,
    *,
    has_side_doors: bool = False,
    front_rad: float = 0.0,
    rear_rad: float = 0.0,
    front_hub: Vec3 | None = None,
    hood_box: Box | None = None,
    panel_tris_paint: dict[int, np.ndarray] | None = None,
    cabin_z: tuple[float, float] | None = None,
    steer_y: float | None = None,
) -> tuple[dict[int, Box], dict[int, np.ndarray], np.ndarray]:
    """Derive door (31/32, 54/55, optional 52/53) and front-wing (33/34) boxes and point
    clouds from Forza's ``body`` shut-line components, returning ``(panels, panel_pts,
    remaining_chassis_pts)`` so chassis points never shadow door/wing mirror mounts."""
    comps, _ = _body_shutline_components(car, place)
    wb = max(front_z - rear_z, 1.0)
    mid_z = 0.5 * (front_z + rear_z)
    half_w = max(abs(body_box.lo[0]), abs(body_box.hi[0]))
    proved_rear_roles = {c.door_role for c in comps if c.door_role in (54, 55)}
    claimed_door_roles = ({31, 32} if doors >= 2 else set()) | ({54, 55} if doors >= 4 else proved_rear_roles)
    has_body_paint = any(c.paint_area > 0.0 for c in comps if c.area >= 0.05 or c.door_role in claimed_door_roles)
    # Partition door and front-wing z-zones before selecting unproved doors so front fenders
    # centered in the front-wing zone [fw_z_lo, fw_z_hi] are never claimed as doors on
    # doorless cars (proved FH4 DoorSection bones bypass via claim_proved=True).
    fw_z_lo = min(front_z - 0.22 * wb, front_z - front_rad)
    fw_z_hi = min(body_box.hi[2], front_z + 0.28 * wb)
    panels: dict[int, Box] = {}
    panel_pts: dict[int, np.ndarray] = {}
    used: set[int] = set()
    y_lo = body_box.lo[1] + 0.08 * body_box.size[1]
    y_mid_hi = body_box.lo[1] + 0.68 * body_box.size[1]
    y_door_hi = body_box.lo[1] + 0.85 * body_box.size[1]

    def _not_low_sill(comp: _BodyComponent, sign: float) -> bool:
        # Reject horizontal-dominated (yz_out <= xz_abs) low sills/undertrays sitting
        # strictly below the steering wheel (e.g. DOD_2_ViperCC_08 sills), while keeping
        # curved canopy/gullwing doors wrapping at or above steering-wheel height
        # (MAZ_55_787B_91, MAZ_Furai_08, GUM_ApolloS_10) and vertical lower doors.
        return comp.is_side_facing(sign) or (steer_y is not None and comp.box.hi[1] >= steer_y)

    if doors >= 2:
        fd_z_lo = mid_z - 0.10 * wb if (doors == 4 or has_side_doors) else rear_z + 0.15 * wb
        fd_z_hi = front_z - 0.18 * wb
        fd_w_hi = min(fd_z_hi + 0.15, fw_z_lo)
        if cabin_z is not None:
            fd_w_hi = max(fd_w_hi, cabin_z[1])

        def fd_cand_ok(comp: _BodyComponent, sign: float) -> bool:
            if not _not_low_sill(comp, sign):
                return False
            return cabin_z is None or (comp.box.lo[2] <= cabin_z[1] and comp.box.hi[2] >= cabin_z[0])

        _assign_side_pair(
            comps,
            ((31, 1.0), (32, -1.0)),
            (fd_z_lo - 0.15, fd_w_hi),
            body_box,
            used,
            panels,
            panel_pts,
            panel_tris_paint,
            fallback=(0.72, y_lo, y_door_hi, fd_z_lo, fd_z_hi),
            z_bounds=(rear_z, front_z),
            require_paint=has_body_paint,
            cand_ok=fd_cand_ok,
            claim_proved=True,
            align_pair=True,
            omit_unproved_partner=getattr(car, "scene", None) is None,
        )

    if doors >= 4 or proved_rear_roles:
        rd_z_lo = rear_z - 0.05 * wb
        rd_z_hi = mid_z - 0.05 * wb
        _assign_side_pair(
            comps,
            ((54, 1.0), (55, -1.0)),
            (rd_z_lo - 0.15, rd_z_hi + 0.15),
            body_box,
            used,
            panels,
            panel_pts,
            panel_tris_paint,
            fallback=(0.72, y_lo, y_door_hi, rd_z_lo, rd_z_hi) if doors >= 4 else None,
            z_bounds=(rear_z - rear_rad, front_z),
            require_paint=has_body_paint,
            cand_ok=_not_low_sill,
            claim_proved=True,
            align_pair=True,
        )

    if has_side_doors and doors < 4 and not proved_rear_roles:
        sd_z_lo = rear_z + 0.05 * wb
        sd_z_hi = mid_z + 0.05 * wb
        fd_real = [panels[r] for r in (31, 32) if r in panel_pts]
        if fd_real:
            fd_y_lo = min(b.lo[1] for b in fd_real)
            fd_y_hi = max(b.hi[1] for b in fd_real)
            sd_max_z = min(front_z, min(b.lo[2] for b in fd_real) + MOUNT_TOUCH)

            def sd_cand_ok(comp: _BodyComponent, sign: float) -> bool:
                return _not_low_sill(comp, sign) and comp.box.lo[1] < fd_y_hi and comp.box.hi[1] > fd_y_lo
        else:
            sd_max_z = front_z
            sd_cand_ok = _not_low_sill
        _assign_side_pair(
            comps,
            ((52, 1.0), (53, -1.0)),
            (sd_z_lo - 0.15, sd_z_hi + 0.15),
            body_box,
            used,
            panels,
            panel_pts,
            panel_tris_paint,
            z_bounds=(rear_z - rear_rad, sd_max_z),
            require_paint=has_body_paint,
            cand_ok=sd_cand_ok,
        )

    hub = front_hub if front_hub is not None else (0.75 * half_w, body_box.lo[1] + front_rad, front_z)
    claimed_wings = _claim_fender_wings(comps, mid_z, used, panels, panel_pts, panel_tris_paint)
    rem_wing_roles = tuple((r, s) for r, s in ((33, 1.0), (34, -1.0)) if r not in claimed_wings)
    if rem_wing_roles:
        wing_fb = (0.78, y_lo, y_mid_hi, fw_z_lo, fw_z_hi)
        for role, sign in rem_wing_roles:
            hit = _pick_side_component(
                comps,
                sign,
                (fw_z_lo, fw_z_hi),
                body_box,
                used,
                cand_ok=lambda comp, s: _valid_wing_component(comp, s, hub, hood_box),
                rank_by_area=True,
            )
            _store_side_hit(role, sign, hit, used, panels, panel_pts, panel_tris_paint, half_w, wing_fb)

    # Drop unclaimed <0.05 m^2 proved-door pieces (e.g. front-door bones on doors<2 cars)
    # that were only retained in `comps` for `_claim_proved_door`.
    rem = [comp for idx, comp in enumerate(comps) if idx not in used and comp.area >= 0.05]
    chassis_pts = np.concatenate([c.pts for c in rem], axis=0) if rem else np.zeros((0, 3), dtype=np.float64)
    if panel_tris_paint is not None and rem:
        panel_tris_paint[38] = rem[0].tri_paint if len(rem) == 1 else np.concatenate([c.tri_paint for c in rem], axis=0)
    return panels, panel_pts, chassis_pts


def _detect_mirror_parent(
    mirror_pts: np.ndarray,
    side_sign: float,
    panel_pts: dict[int, np.ndarray],
    panels: dict[int, Box],
) -> int:
    """Resolve the physical mount parent role (door 31/32, wing 33/34, bonnet 4, or chassis 38)
    for one mirror directly from Forza geometry using the same MOUNT_TOUCH / MOUNT_REACH rule
    as ``DamagePlan._mirror_mount`` — eliminating the need for post-hoc ``_remount_mirrors``."""
    door_role = 31 if side_sign > 0 else 32
    wing_role = 33 if side_sign > 0 else 34
    candidates = [r for r in (door_role, wing_role, 4, 38) if r in panels]
    if not len(mirror_pts):
        return door_role if door_role in panels else 38
    pts = np.unique(np.rint(mirror_pts * 500.0), axis=0) / 500.0
    lo, hi = pts.min(axis=0) - MOUNT_REACH, pts.max(axis=0) + MOUNT_REACH
    best: tuple[tuple[int, float], int] | None = None
    for role in candidates:
        q = panel_pts.get(role)
        if q is None or not len(q):
            continue
        q_near = q[((q >= lo) & (q <= hi)).all(axis=1)]
        if not len(q_near):
            continue
        d = np.full(len(pts), np.inf)
        for k in range(0, len(q_near), 2048):
            chunk = q_near[k : k + 2048]
            d = np.minimum(d, np.sqrt(((pts[:, None, :] - chunk[None, :, :]) ** 2).sum(axis=-1)).min(axis=1))
        dmin = float(d.min())
        if dmin > MOUNT_REACH:
            continue
        score = (int((d <= MOUNT_TOUCH).sum()), -dmin)
        if best is None or score > best[0]:
            best = (score, role)
    if best is not None:
        return best[1]
    # No candidate points within MOUNT_REACH (e.g. unsplit shell): fall back to door if the
    # mirror sits within the front door's z-span, else chassis (38).
    m_box = Box(tuple(float(c) for c in mirror_pts.min(axis=0)), tuple(float(c) for c in mirror_pts.max(axis=0)))
    if door_role in panels:
        db = panels[door_role]
        if db.lo[2] - MOUNT_REACH <= m_box.centre[2] <= db.hi[2] + MOUNT_REACH:
            return door_role
    return 38


def _detect_steering(car, place, body_box: Box, cockpit_fit) -> tuple[Vec3, Vec3, Vec3, list[GaugeSpec]]:
    """Determine steering pivot/axis, cluster pivot, and gauges from ``cockpit_fit`` or
    the car's ``steering_wheel`` section."""
    if cockpit_fit is not None and getattr(cockpit_fit, "wheel", None) is not None:
        centre = place.point(cockpit_fit.wheel.centre)
        ax = place.normal(cockpit_fit.wheel.axis)
        ax_len = math.sqrt(ax[0] ** 2 + ax[1] ** 2 + ax[2] ** 2) or 1.0
        axis: Vec3 = (ax[0] / ax_len, ax[1] / ax_len, ax[2] / ax_len)
        if axis[2] > 0.0:
            axis = (-axis[0], -axis[1], -axis[2])
        gauges: list[GaugeSpec] = []
        for family, gid in (("speed", 2), ("tach", 1)):
            g = cockpit_fit.gauges.get(family) if hasattr(cockpit_fit, "gauges") else None
            if g is None:
                continue
            gp = place.point(g.pivot)
            gn = place.normal(g.normal)
            cal = cockpit_fit.calibration.get(family) if hasattr(cockpit_fit, "calibration") else None
            if cal is not None and cal.reverse:
                gn = (-gn[0], -gn[1], -gn[2])
            sweep = cal.sweep if cal is not None else _DEFAULT_GAUGE_SWEEP[gid]
            gauges.append(GaugeSpec(gid, gp, quat_from_to((0.0, 0.0, 1.0), gn), sweep))
        if not gauges:
            c_piv = (centre[0], centre[1] + 0.06, centre[2] + 0.28)
            gauges = [
                GaugeSpec(2, c_piv, _IDENT_QUAT, _DEFAULT_GAUGE_SWEEP[2]),
                GaugeSpec(1, c_piv, _IDENT_QUAT, _DEFAULT_GAUGE_SWEEP[1]),
            ]
        cluster = tuple(sum(g.pivot[a] for g in gauges) / len(gauges) for a in range(3))
        return centre, axis, cluster, gauges

    sw_tris = [
        _placed_section_tris(s, place, skip_hidden=False) for s in car.body if s.name.lower() == "steering_wheel"
    ]
    sw_tris = [t for t in sw_tris if len(t)]
    if sw_tris:
        arr = np.concatenate(sw_tris, axis=0).reshape(-1, 3)
        c = arr.mean(axis=0)
        pivot: Vec3 = (float(c[0]), float(c[1]), float(c[2]))
    else:
        pivot = (0.38 * body_box.hi[0], body_box.centre[1] + 0.05, body_box.centre[2] + 0.25)
    cluster = (pivot[0], pivot[1] + 0.06, pivot[2] + 0.28)
    gauges = [
        GaugeSpec(2, cluster, _IDENT_QUAT, _DEFAULT_GAUGE_SWEEP[2]),
        GaugeSpec(1, cluster, _IDENT_QUAT, _DEFAULT_GAUGE_SWEEP[1]),
    ]
    return pivot, _DEFAULT_STEERING_AXIS, cluster, gauges


def _detect_exhausts(car, place, panels: dict[int, Box], exhaust_tips) -> list[ExhaustSpec]:
    """Resolve up to 4 role-77 exhaust tips from Forza geometry."""
    from dsfforza.convert import exhaust as exh_mod

    if exhaust_tips is None:
        try:
            exhaust_tips = exh_mod.find_tips(car.body, place)
        except (ValueError, IndexError):
            exhaust_tips = []
    out: list[ExhaustSpec] = []
    for tip in list(exhaust_tips)[:MAX_EXHAUSTS]:
        q = exh_mod.quaternion(tip.direction)
        side = None
        if tip.centre[0] > 0.05 and 15 in panels:
            side = 1
        elif tip.centre[0] < -0.05 and 136 in panels:
            side = -1
        out.append(ExhaustSpec(tuple(float(c) for c in tip.centre), tuple(float(c) for c in q), side))
    return out


def _detect_tail_trails(sec_tris: dict[str, np.ndarray], body_box: Box, lamps) -> tuple[Vec3, Vec3]:
    """Resolve (-x, +x) rear tail-lamp trail pair from ``LampPlan``, else Forza ``taillight*``
    sections, else rear corners of ``body_box``."""
    if lamps is not None:
        hit = tail_trail_targets(None, lamps=lamps)  # type: ignore[arg-type]
        if hit is not None:
            return hit
    neg_pts, pos_pts = [], []
    for name, tris in sec_tris.items():
        if name.startswith("taillight") or name in ("glassltl", "glassrtl"):
            pts = tris.reshape(-1, 3)
            neg = pts[pts[:, 0] < 0.0]
            pos = pts[pts[:, 0] >= 0.0]
            if len(neg):
                neg_pts.append(neg)
            if len(pos):
                pos_pts.append(pos)
    if neg_pts and pos_pts:
        pn = np.concatenate(neg_pts, axis=0).mean(axis=0)
        pp = np.concatenate(pos_pts, axis=0).mean(axis=0)
        return (float(pn[0]), float(pn[1]), float(pn[2])), (float(pp[0]), float(pp[1]), float(pp[2]))
    if pos_pts:
        pp = np.concatenate(pos_pts, axis=0).mean(axis=0)
        return (-float(pp[0]), float(pp[1]), float(pp[2])), (float(pp[0]), float(pp[1]), float(pp[2]))
    if neg_pts:
        pn = np.concatenate(neg_pts, axis=0).mean(axis=0)
        return (float(pn[0]), float(pn[1]), float(pn[2])), (-float(pn[0]), float(pn[1]), float(pn[2]))
    x = 0.65 * max(abs(body_box.lo[0]), abs(body_box.hi[0]))
    y = body_box.lo[1] + 0.50 * body_box.size[1]
    z = body_box.lo[2] + 0.05
    return (-x, y, z), (x, y, z)


def _collect_headlights(
    tris: np.ndarray,
    body_box: Box,
    role_chunks: dict[int, list[np.ndarray]],
) -> None:
    """Route headlight/glassHL triangles to role 50 (+x) / 51 (-x), splitting merged
    both-sides/front+rear sections and rejecting FH1 origin-dummy placeholder cubes.

    Measured across all 721 cached FH1+FM4 cars:
    - 3 cars (CHE_Express2500Cargo_05, BUS_TOUR_12, DOD_Durango_99) merge left+right
      and front+rear lenses into one ``glassLHL`` section; filtering to forward
      triangles (``tri_cz > body_box.centre[2]``) and splitting by ``tri_cx`` recovers
      both front headlights cleanly.
    - All 32 origin-dummy sections (13 FH1 traffic/utility cars) have
      ``|cx| / half_w <= 0.061`` and ``(cz - body_cz) / half_l <= 0.259``; the closest
      real headlights (``fm4/AH_Sprite_58``) sit at ``|cx| / half_w >= 0.466`` and
      ``z_frac >= 0.942`` (all real headlights have ``z_frac >= 0.4``).
    """
    centres = tris.mean(axis=1)
    fwd = tris[centres[:, 2] > body_box.centre[2]]
    if not len(fwd):
        return
    fwd_c = fwd.mean(axis=1)
    half_w = max(abs(body_box.lo[0]), abs(body_box.hi[0]), 1e-6)
    half_l = max(body_box.size[2] * 0.5, 1e-6)
    for role, sub in ((50, fwd[fwd_c[:, 0] >= 0.0]), (51, fwd[fwd_c[:, 0] < 0.0])):
        if not len(sub):
            continue
        box = _box_from_tris(sub)
        if box is None:
            continue
        if abs(box.centre[0]) < 0.20 * half_w or (box.centre[2] - body_box.centre[2]) < 0.35 * half_l:
            continue
        role_chunks[role].append(sub)


def _detect_fixed_wing(car, place) -> tuple[Box, np.ndarray] | None:
    """Collect finest-LOD placed triangles for FH4 chassis-mounted fixed rear wings (role 124)."""
    from dsfforza.convert.fh4.lids import FixedWingSection

    if any(s.name.startswith("wing_fh4_") for s in car.body):
        return None
    dy, dz = place.dy, place.dz
    chunks: list[np.ndarray] = []
    for section in car.body:
        lods = [
            sub.lod
            for sub in section.subsections
            if sub.lod > 0 and isinstance(sub, FixedWingSection) and fm.classify(sub.material)[0] != fm.SKIP
        ]
        if not lods:
            continue
        finest = min(lods)
        for sub in section.subsections:
            if sub.lod != finest or not isinstance(sub, FixedWingSection) or fm.classify(sub.material)[0] == fm.SKIP:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pos = pool_arrays(section.vertices_for(sub))[0]
            placed = np.column_stack((-pos[:, 0], pos[:, 1] + dy, -pos[:, 2] + dz))
            chunks.append(placed[t_arr])
    if not chunks:
        return None
    arr = chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)
    box = _box_from_tris(arr)
    return (box, arr.reshape(-1, 3)) if box is not None else None


def _detect_exterior_panels(
    sec_tris: dict[str, np.ndarray],
    car_folder: Path,
    body_box: Box,
) -> tuple[dict[int, Box], dict[int, np.ndarray]]:
    """Detect explicit Forza exterior panel sections (bonnet, boot, spoiler, bumpers,
    headlights, mirrors, exhausts) and their placed point clouds."""
    from dsfforza.convert.damage.host import wing_articulated

    role_chunks: dict[int, list[np.ndarray]] = defaultdict(list)
    for name, tris in sec_tris.items():
        if name.startswith("hood"):
            role_chunks[4].append(tris)
        elif name.startswith("trunk"):
            role_chunks[5].append(tris)
        elif name.startswith(("bumperf", "bumperframef")):
            role_chunks[35].append(tris)
        elif name.startswith(("bumperr", "bumperframer")):
            role_chunks[36].append(tris)
        elif name.startswith("headlight") or name in ("glasslhl", "glassrhl"):
            _collect_headlights(tris, body_box, role_chunks)
        elif name.startswith("mirror"):
            pts = tris.reshape(-1, 3)
            # Across all 721 cached cars, mirror sections straddling x = 0
            # (lo_x < 0 < hi_x) are centreline interior rearview / cowl mirrors
            # (MAZ_MX5SL_10, MAS_300S_57, AST_DBR1_58), not exterior wing mirrors.
            if float(pts[:, 0].min()) < 0.0 < float(pts[:, 0].max()):
                continue
            cx = float(pts[:, 0].mean())
            role_chunks[40 if cx >= 0.0 else 41].append(tris)
        elif name.startswith("exhaust"):
            pts = tris.reshape(-1, 3)
            cx = float(pts[:, 0].mean())
            if abs(cx) > 0.05:
                role_chunks[15 if cx > 0.0 else 136].append(tris)
        elif name.startswith(("wing", "spoiler")) and wing_articulated(car_folder) is True:
            role_chunks[124].append(tris)
    panels: dict[int, Box] = {}
    panel_pts: dict[int, np.ndarray] = {}
    for role, chunks in role_chunks.items():
        arr = chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)
        box = _box_from_tris(arr)
        if box is not None:
            panels[role] = box
            panel_pts[role] = arr.reshape(-1, 3)
    return panels, panel_pts


def _detect_glass(
    sec_tris: dict[str, np.ndarray],
) -> tuple[tuple[Box, Vec3, Quat4] | None, tuple[Box, Vec3, Quat4] | None, dict[int, Vec3]]:
    """Detect windscreen (role 8 + marker 63), rear window (role 8 + marker 64), and
    front door glass markers (65 at +x, 67 at -x) from Forza glass/lexan sections."""
    windscreen = None
    if "glassf" in sec_tris:
        box = _box_from_tris(sec_tris["glassf"])
        pose = _glass_pose(sec_tris["glassf"], centreline=True, outward_z_sign=1.0)
        if box is not None and pose is not None:
            windscreen = (box, pose[0], pose[1] or _IDENT_QUAT)
    rear_glass = None
    if "glassr" in sec_tris:
        box = _box_from_tris(sec_tris["glassr"])
        pose = _glass_pose(sec_tris["glassr"], centreline=True, outward_z_sign=-1.0)
        if box is not None and pose is not None:
            rear_glass = (box, pose[0], pose[1] or _IDENT_QUAT)
    door_glass: dict[int, Vec3] = {}
    for name in ("glasslf", "glassrf"):
        if name not in sec_tris:
            continue
        pose = _glass_pose(sec_tris[name], centreline=False, outward_z_sign=None)
        if pose is not None:
            door_glass.setdefault(65 if pose[0][0] >= 0.0 else 67, pose[0])
    return windscreen, rear_glass, door_glass


def _detect_wheel_geometry(
    car,
    dims,
    place,
    db: Path | None,
    *,
    split_rear_wheel: bool | None = None,
    tyres: dict | None = None,
):
    """Compute placed wheel hubs (27..30), axle tyre sizes, and split_rear_wheel flag."""
    from dsfforza.convert.forza2dsf.entry import REAR_PART_RADIUS, REAR_PART_WIDTH
    from dsfforza.convert.forza2dsf.wheels import axle_fits, axle_tyres

    tyre_info = tyres if tyres is not None else axle_tyres(car.name, [db] if db is not None else [])
    fits = axle_fits(dims.radius, dims.tyre_width, tyre_info)
    f_rad, f_wid = dims.radius * fits["front"][1], dims.tyre_width * fits["front"][0]
    r_rad, r_wid = dims.radius * fits["rear"][1], dims.tyre_width * fits["rear"][0]
    if split_rear_wheel is None:
        split_rear = abs(r_rad - f_rad) > REAR_PART_RADIUS or abs(r_wid - f_wid) > REAR_PART_WIDTH
    else:
        split_rear = bool(split_rear_wheel)
    # When front and rear share one wheel MODL part (not split_rear), both axles use
    # the front wheel geometry for hub height, track offset, cylinder PDL, and inertia.
    r_rad_eff, r_wid_eff = (r_rad, r_wid) if split_rear else (f_rad, f_wid)
    f_ht = (dims.track_outer - (getattr(dims, "anchor_front_width", None) or f_wid)) * 0.5
    r_ht = ((dims.rear_track_outer or dims.track_outer) - (getattr(dims, "anchor_rear_width", None) or r_wid_eff)) * 0.5
    hub_y_f = place.dy - dims.ride_height + f_rad
    hub_y_r = place.dy - dims.ride_height + r_rad_eff
    front_z = -(dims.mid_z - dims.wheelbase * 0.5) + place.dz
    rear_z = -(dims.mid_z + dims.wheelbase * 0.5) + place.dz
    wheel_hubs: dict[int, Vec3] = {
        27: (f_ht, hub_y_f, front_z),
        28: (-f_ht, hub_y_f, front_z),
        29: (r_ht, hub_y_r, rear_z),
        30: (-r_ht, hub_y_r, rear_z),
    }
    return wheel_hubs, (f_rad, f_wid), (r_rad_eff, r_wid_eff), split_rear, front_z, rear_z


def detect_layout(
    car,
    dims,
    place,
    *,
    gamedb: Path | None = None,
    engine: str | None = None,
    info=None,
    cockpit_fit=None,
    lamps=None,
    exhaust_tips=None,
    occupant_rig=None,
    split_rear_wheel: bool | None = None,
    tyres: dict | None = None,
    exclude_sections: frozenset[str] = frozenset(),
) -> CarLayout:
    """Detect a Forza car's complete physical layout (panels, doors, mirror mounts,
    active markers, hubs, cockpit, exhausts) without reading any donor UPVH."""
    from dsfforza.build import host_select
    from dsfforza.convert.forza2dsf.car import cached_gamedb

    db = gamedb if gamedb is not None else cached_gamedb(car.folder)
    if info is None:
        dbs = {car.game: db} if db is not None else None
        info = host_select.forza_info(car.name, gamedbs=dbs, game=car.game, folder=car.folder, car=car, dims=dims)

    sec_tris = _section_tris_by_name(car, place, exclude_sections=exclude_sections)
    exterior_chunks = [
        tris
        for name, tris in sec_tris.items()
        if name not in ("interior", "steering_wheel", "cagerace") and not name.startswith(("seat", "undercarriage"))
    ]
    if not exterior_chunks:
        raise ValueError(f"{car.name}: no exterior body geometry found")
    ext_tris = exterior_chunks[0] if len(exterior_chunks) == 1 else np.concatenate(exterior_chunks, axis=0)
    wheel_hubs, front_tyre, rear_tyre, split_rear, front_z, rear_z = _detect_wheel_geometry(
        car, dims, place, db, split_rear_wheel=split_rear_wheel, tyres=tyres
    )
    y_ground = min(wheel_hubs[27][1] - front_tyre[0], wheel_hubs[29][1] - rear_tyre[0])
    shell_tris, shell_roles = extract_structural_shell(car, place, exclude_sections=exclude_sections)
    root_hull = build_root_hull_from_shell(shell_tris, shell_roles, y_ground=y_ground, ride_height=dims.ride_height)
    body_box = root_hull.body_box if root_hull is not None else _box_from_tris(ext_tris)
    assert body_box is not None
    body_class = info.body or "coupe"
    doors = info.doors if info.doors is not None else (4 if body_class in ("sedan", "suv", "wagon") else 2)
    has_side_doors = body_class == "van"

    steer_piv, steer_ax, cluster_piv, gauges = _detect_steering(car, place, body_box, cockpit_fit)
    drv_seat = seat_for_marker(steer_piv, _IDENT_QUAT)
    cabin_z = (min(drv_seat[2], steer_piv[2]), max(drv_seat[2], steer_piv[2]))

    panels, panel_pts = _detect_exterior_panels(sec_tris, car.folder, body_box)
    spoiler_on_chassis = False
    if 124 not in panels:
        fixed_wing = _detect_fixed_wing(car, place)
        if fixed_wing is not None:
            panels[124], panel_pts[124] = fixed_wing
            spoiler_on_chassis = True
    dw_paint: dict[int, np.ndarray] = {}
    dw_panels, dw_pts, chassis_pts = _detect_doors_and_wings(
        car,
        place,
        body_box,
        front_z,
        rear_z,
        doors,
        has_side_doors=has_side_doors,
        front_rad=front_tyre[0],
        rear_rad=rear_tyre[0],
        front_hub=wheel_hubs[27],
        hood_box=panels.get(4),
        panel_tris_paint=dw_paint,
        cabin_z=cabin_z,
        steer_y=steer_piv[1],
    )
    panels.update(dw_panels)
    panel_pts.update(dw_pts)
    panels[38] = body_box
    if len(chassis_pts):
        panel_pts[38] = chassis_pts
    front_boxes = [panels[r] for r in (4, 33, 34, 35, 50, 51) if r in panels]
    panels[37] = _merge_boxes(front_boxes) or Box(
        (body_box.lo[0], body_box.lo[1], max(body_box.centre[2], front_z - 0.5)),
        body_box.hi,
    )
    front_pts = [panel_pts[r] for r in (4, 33, 34, 35, 50, 51) if r in panel_pts and len(panel_pts[r])]
    if front_pts:
        panel_pts[37] = front_pts[0] if len(front_pts) == 1 else np.concatenate(front_pts, axis=0)

    mirror_parents = {
        m_role: _detect_mirror_parent(panel_pts.get(m_role, np.zeros((0, 3))), sign, panel_pts, panels)
        for m_role, sign in ((40, 1.0), (41, -1.0))
        if m_role in panels
    }
    panel_tris = {
        role: pts.reshape(-1, 3, 3) for role, pts in panel_pts.items() if role != 37 and len(pts) and len(pts) % 3 == 0
    }
    panel_tris_paint = {
        role: mask for role, mask in dw_paint.items() if role in panel_tris and len(mask) == len(panel_tris[role])
    }
    windscreen, rear_glass, door_glass = _detect_glass(sec_tris)
    door_glass = {k: v for k, v in door_glass.items() if (31 if k == 65 else 32) in panels}
    # Chassis rigid-body box uses the clean structural exterior shell when available
    # (antenna/mirror-free; panel_pts[38] kept chassis-only above so mirror mounting
    # could distinguish chassis from door/wing shut-line skins).
    panel_pts[38] = shell_tris.reshape(-1, 3) if len(shell_tris) else ext_tris.reshape(-1, 3)

    drop, clearance = roof_drop(drv_seat, _IDENT_QUAT, ext_tris, rig=occupant_rig)
    open_top = (clearance is None) or (body_class == "convertible" and rear_glass is None)
    if drop > 0.0:
        drv_seat = (drv_seat[0], drv_seat[1] - drop, drv_seat[2])

    resolved_engine = (
        engine_placement(car.name, [db] if db is not None else (), car.folder) if engine is None else engine
    )
    engine_pos = engine_marker_target(car, place, None, resolved_engine or "front", axles=(rear_z, front_z))
    if engine_pos is None:
        engine_pos = (0.0, body_box.centre[1], front_z)
    panel_hinges = _detect_fh4_panel_hinges(car, place, panels)
    return CarLayout(
        body_box=body_box,
        body_class=body_class,
        doors=doors,
        open_top=open_top,
        wheel_hubs=wheel_hubs,
        front_tyre=front_tyre,
        rear_tyre=rear_tyre,
        split_rear_wheel=split_rear,
        panels=panels,
        mirror_parents=mirror_parents,
        windscreen=windscreen,
        rear_glass=rear_glass,
        door_glass_markers=door_glass,
        steering_pivot=steer_piv,
        steering_axis=steer_ax,
        driver_seat=drv_seat,
        passenger_seat=(-drv_seat[0], drv_seat[1], drv_seat[2]),
        seat_quat=_IDENT_QUAT,
        cluster_pivot=cluster_piv,
        gauges=gauges,
        exhausts=_detect_exhausts(car, place, panels, exhaust_tips),
        engine_pos=engine_pos,
        tail_trails=_detect_tail_trails(sec_tris, body_box, lamps),
        has_side_doors=has_side_doors,
        panel_points=panel_pts,
        panel_tris=panel_tris,
        panel_tris_paint=panel_tris_paint,
        windscreen_points=sec_tris["glassf"].reshape(-1, 3)
        if windscreen is not None and "glassf" in sec_tris
        else None,
        rear_glass_points=sec_tris["glassr"].reshape(-1, 3)
        if rear_glass is not None and "glassr" in sec_tris
        else None,
        root_hull=root_hull,
        panel_hinges=panel_hinges,
        spoiler_on_chassis=spoiler_on_chassis,
        axle_mid_z=0.5 * (front_z + rear_z),
    )


def _detect_fh4_panel_hinges(car, place, panels: dict[int, Box]) -> dict[int, tuple[Vec3, Vec3]]:
    """Convert validated FH4 3D panel hinges (doors 31/32/54/55 and lids 4/5) to DSF space."""
    from dsfforza.convert import fh4_doors

    scene = getattr(car, "scene", None)
    raw_hinges = getattr(scene, "door_hinges", None)
    if not isinstance(raw_hinges, dict) or not raw_hinges:
        return {}
    out: dict[int, tuple[Vec3, Vec3]] = {}
    for role, hinge in raw_hinges.items():
        box = panels.get(role)
        if box is None:
            continue
        piv = place.point(hinge.pivot)
        ax_raw = (-hinge.axis[0], hinge.axis[1], -hinge.axis[2])
        ax_len = math.sqrt(ax_raw[0] ** 2 + ax_raw[1] ** 2 + ax_raw[2] ** 2)
        if ax_len < 1e-6:
            continue
        ax = (ax_raw[0] / ax_len, ax_raw[1] / ax_len, ax_raw[2] / ax_len)
        if fh4_doors.hinge_opens_outward(role, piv, ax, box):
            out[role] = (piv, ax)
    return out


# --- hinge pivot derivation from Forza panel boxes ------------------------------------


def _panel_hinge_pose(role: int, box: Box, tmpl: RoleTemplate) -> tuple[Vec3, Vec3]:
    """Derive hinge (pivot, axis) in DSF model space from a Forza panel's ``Box``."""
    cx, cy, cz = box.centre
    if role in (31, 54, 52):  # +x doors: front shut line, template hinge axis
        return (box.hi[0], cy, box.hi[2]), tmpl.hinge_axis
    if role in (32, 55, 53):  # -x doors: front shut line, template hinge axis
        return (box.lo[0], cy, box.hi[2]), tmpl.hinge_axis
    if role == 33:  # +x front wing: rear shut line, vertical +Y axis
        return (box.hi[0], cy, box.lo[2]), tmpl.hinge_axis
    if role == 34:  # -x front wing: rear shut line, vertical -Y axis
        return (box.lo[0], cy, box.lo[2]), tmpl.hinge_axis
    if role == 4:  # bonnet: rear edge (or front edge if rear-mounted)
        if cz >= 0.0:
            return (0.0, box.hi[1], box.lo[2]), (-1.0, 0.0, 0.0)
        return (0.0, box.hi[1], box.hi[2]), (1.0, 0.0, 0.0)
    if role == 5:  # boot: front edge (towards cabin), +X axis
        return (0.0, box.hi[1], box.hi[2]), (1.0, 0.0, 0.0)
    if role in (35, 36):  # front/rear bumpers: centre line, +Z axis
        return (0.0, cy, cz), tmpl.hinge_axis
    return (cx, cy, cz), tmpl.hinge_axis


# --- UPVH tree assembly (zero donor template bytes) -----------------------------------


class _UidAlloc:
    """Deterministic vanilla-shaped UID generator (byte 1 = 0x12, byte 7 = 0x2D)."""

    def __init__(self, prefix: bytes, start: int = 1):
        if len(prefix) != 4:
            raise ValueError("uid_prefix must be 4 bytes")
        self._prefix = prefix
        self._next = start

    def next_uid(self) -> bytes:
        uid = vanilla_like_uid(self._prefix, self._next)
        self._next += 1
        return uid


def _rot3x3_to_3x4(r_mat: np.ndarray) -> tuple[float, ...]:
    return (
        float(r_mat[0, 0]),
        float(r_mat[0, 1]),
        float(r_mat[0, 2]),
        0.0,
        float(r_mat[1, 0]),
        float(r_mat[1, 1]),
        float(r_mat[1, 2]),
        0.0,
        float(r_mat[2, 0]),
        float(r_mat[2, 1]),
        float(r_mat[2, 2]),
        0.0,
    )


def _derive_panel_collision(
    role: int,
    box: Box,
    points: np.ndarray | None,
    ov: PanelOverride | None,
) -> tuple[tuple[float, ...], Vec3, bytes]:
    """Derive host-free single-box `(body_rot_3x4, centre_car, pdl_bytes)` via PR #1110's
    ``tree.panel_box_from_points`` (pure-X tilted OBB for roles 4/5/8, AABB otherwise)."""
    if ov is not None and ov.pdl_model is not None:
        return (ov.body_rot if ov.body_rot is not None else _IDENT_3X4), box.centre, ov.pdl_model
    derived = (
        panel_box_from_points(points, tilted=role in TILTED_PANEL_ROLES)
        if (points is not None and len(points))
        else None
    )
    if derived is not None:
        r_mat, c_arr, e_arr = derived
        e32 = np.asarray(e_arr, dtype=np.float32)
        if (
            np.all(np.isfinite(r_mat))
            and np.all(np.isfinite(c_arr))
            and np.all(np.isfinite(e32))
            and (e32 >= 0.0).all()
            and int((e32 > 0.0).sum()) >= 2
        ):
            body_rot_t = ov.body_rot if (ov is not None and ov.body_rot is not None) else _rot3x3_to_3x4(r_mat)
            rot_mat = np.array(body_rot_t, dtype=float).reshape(3, 4)[:, :3]
            pdl = make_box_pdl((float(e32[0]), float(e32[1]), float(e32[2])), body_rot=rot_mat, allow_flat=True)
            mass_probe = panel_body_mass(pdl, 0)
            if mass_probe is not None and panel_box_inertia(pdl, 0, mass_probe) is not None:
                return body_rot_t, (float(c_arr[0]), float(c_arr[1]), float(c_arr[2])), pdl
    body_rot_t = ov.body_rot if (ov is not None and ov.body_rot is not None) else _IDENT_3X4
    rot_mat = np.array(body_rot_t, dtype=float).reshape(3, 4)[:, :3]
    half = (box.size[0] * 0.5, box.size[1] * 0.5, box.size[2] * 0.5)
    return body_rot_t, box.centre, make_box_pdl(half, body_rot=rot_mat)


class _TreeBuilder:
    """Stateful builder turning a ``CarLayout`` into a host-free ``upvh_writer.Tree``."""

    def __init__(
        self,
        layout: CarLayout,
        *,
        uid_prefix: bytes,
        templates: dict[int, RoleTemplate],
        overrides: dict[int, PanelOverride],
    ):
        self.layout = layout
        self.uids = _UidAlloc(uid_prefix)
        self.templates = templates
        self.overrides = overrides
        self.full_uids: list[bytes] = []
        self.int_uids: list[bytes] = []
        self.ext_uids: list[bytes] = []
        self.role_to_part: dict[int, int] = {}
        self.role_to_pair: dict[int, tuple[int, int]] = {}
        self._slot = 0
        self._model = 0
        # Reserve wheel MODL part UIDs (shared across axles unless split_rear_wheel).
        self.wheel_full_f = self.uids.next_uid()
        self.wheel_ext_f = self.uids.next_uid()
        if layout.split_rear_wheel:
            self.wheel_full_r = self.uids.next_uid()
            self.wheel_ext_r = self.uids.next_uid()
        else:
            self.wheel_full_r = self.wheel_full_f
            self.wheel_ext_r = self.wheel_ext_f
        self._deferred_wheel_full: list[bytes] = (
            [self.wheel_full_f, self.wheel_full_r] if layout.split_rear_wheel else [self.wheel_full_f]
        )
        self._deferred_wheel_ext: list[bytes] = (
            [self.wheel_ext_f, self.wheel_ext_r] if layout.split_rear_wheel else [self.wheel_ext_f]
        )

    def _alloc_full(self, role: int | None = None) -> bytes:
        uid = self.uids.next_uid()
        idx = len(self.full_uids)
        self.full_uids.append(uid)
        if role is not None and role not in self.role_to_part:
            self.role_to_part[role] = idx
        return uid

    def _alloc_lod_link(self, *, interior: bool) -> bytes:
        int_uid = self.uids.next_uid() if interior else None
        ext_uid = self.uids.next_uid()
        if int_uid is not None:
            self.int_uids.append(int_uid)
        self.ext_uids.append(ext_uid)
        return pack_lod_link(int_uid, ext_uid)

    def _next_pair(self, *, slotted: bool) -> tuple[int, int]:
        model = self._model
        self._model += 1
        if slotted:
            slot = self._slot
            self._slot += 1
        else:
            slot = -1
        return slot, model

    def make_panel_node(
        self,
        role: int,
        box: Box,
        *,
        points: np.ndarray | None = None,
        mirror_pos: Vec3 | None = None,
        hinge_pivot: Vec3 | None = None,
        hinge_axis: Vec3 | None = None,
        record_role_map: bool = True,
    ) -> Node:
        tmpl = self.templates[role]
        ov = self.overrides.get(role)
        uid = self._alloc_full(role if record_role_map else None)
        slot, model = self._next_pair(slotted=tmpl.slotted)
        if record_role_map:
            self.role_to_pair[role] = (max(slot, 0), model)

        entries: dict[str, bytes] = {}
        collision: bytes | None = None
        h_axis_bits = 0

        if tmpl.has_hinge or (ov is not None and ov.hinge_axis is not None):
            dpiv, dax = self.layout.panel_hinges.get(role) or _panel_hinge_pose(role, box, tmpl)
            def_lim, def_par = hinge_defaults(role, record_type=tmpl.record_type)
            piv = (ov.hinge_pivot if ov and ov.hinge_pivot is not None else None) or hinge_pivot or dpiv
            ax = (ov.hinge_axis if ov and ov.hinge_axis is not None else None) or hinge_axis or dax
            lim = ov.hinge_limit if ov and ov.hinge_limit is not None else def_lim
            par = ov.hinge_param if ov and ov.hinge_param is not None else def_par
            entries["hinges"] = pack_hinge(piv, ax, lim, par)
            h_axis_bits = upvh.hinge_axis_bit(ax)

        has_custom_pdl = ov is not None and ov.pdl_model is not None
        body_rot_t = ov.body_rot if (ov is not None and ov.body_rot is not None) else _IDENT_3X4
        centre = box.centre
        if tmpl.has_collision or has_custom_pdl:
            body_rot_t, centre, collision = _derive_panel_collision(role, box, points, ov)

        if tmpl.has_body:
            derived_mass = panel_body_mass(collision, 0) if collision is not None else None
            mass = (
                ov.mass
                if (ov is not None and ov.mass is not None)
                else (derived_mass if derived_mass is not None else BODY_MIN_MASS)
            )
            inertia = panel_box_inertia(collision, 0, mass) if collision is not None else None
            if inertia is None:
                hx, hy, hz = (max(_MIN_HALF_EXTENT, box.size[a] * 0.5) for a in range(3))
                c = mass / 3.0
                inertia = (c * (hy * hy + hz * hz), c * (hx * hx + hz * hz), c * (hx * hx + hy * hy))
            entries["bodies"] = pack_body(centre, inertia, mass, body_rot=body_rot_t)

        if tmpl.has_mirror:
            mpos = mirror_pos if mirror_pos is not None else box.centre
            entries["mirrors"] = pack_mirror(mpos)

        if tmpl.has_lod_link:
            entries["lod_links"] = self._alloc_lod_link(interior=tmpl.lod_link_interior)

        rec = make_record(
            1,
            role,
            uid=uid,
            slot=slot,
            model=model,
            can_detach=tmpl.can_detach,
            has_mirror=tmpl.has_mirror,
            hinge_axis_bits=h_axis_bits,
        )
        return Node(rec, entries, collision)

    def make_wheel_node(self, role: int) -> Node:
        tmpl = self.templates[role]
        front = role in (27, 28)
        hub = self.layout.wheel_hubs[role]
        rad, wid = self.layout.front_tyre if (front or not self.layout.split_rear_wheel) else self.layout.rear_tyre
        full_uid = self.wheel_full_f if front else self.wheel_full_r
        ext_uid = self.wheel_ext_f if front else self.wheel_ext_r
        collision = make_cylinder_pdl(rad, wid)
        mass = panel_body_mass(collision, 0) or BODY_MIN_MASS
        inertia = wheel_cylinder_inertia(mass, rad, wid)
        def_lim, def_par = hinge_defaults(role, record_type=tmpl.record_type)
        entries = {
            "hinges": pack_hinge(hub, tmpl.hinge_axis, def_lim, def_par),
            "bodies": pack_body(hub, inertia, mass),
            "lod_links": pack_lod_link(None, ext_uid),
            "wheels": pack_wheel(hub),
        }
        # 148/150 vanilla wheel records use slot=0, model=0, can_detach=False, axis bit -X (0x10000).
        rec = make_record(
            2,
            role,
            uid=full_uid,
            slot=0,
            model=0,
            can_detach=False,
            hinge_axis_bits=upvh.HINGE_AXIS_BITS["-X"],
        )
        return Node(rec, entries, collision)

    def make_marker_node(
        self, role: int, pos: Vec3, quat: Quat4 = _IDENT_QUAT, *, attach_uid: bytes | None = None
    ) -> Node:
        entries = {"markers": pack_marker(pos, quat)}
        if attach_uid is not None:
            entries["attachments"] = pack_attachment(pos, attach_uid, _ROLE85_ATTACH_TAIL)
        return Node(make_record(3, role), entries)

    def finalize_part_uids(self) -> None:
        """Append shared wheel MODL part UIDs after body/panel parts (matching vanilla order)."""
        self.full_uids.extend(self._deferred_wheel_full)
        self.ext_uids.extend(self._deferred_wheel_ext)


def _attach_lights(role_nodes: dict[int, Node], lights: list[LightSpec]) -> None:
    """Insert type-17 light leaves FIRST under their parent part (matching vanilla 2,917/2,917)."""
    if not lights:
        return
    if len(lights) > MAX_LIGHTS:
        raise ValueError(f"too many lights: {len(lights)} > {MAX_LIGHTS}")
    # Group by parent while preserving caller order, then prepend to each parent's children.
    by_parent: dict[int, list[Node]] = defaultdict(list)
    for spec in lights:
        parent = role_nodes.get(spec.parent_role) or role_nodes[38]
        leaf = Node(make_record(17, 0), {"lights": pack_light(spec)})
        by_parent[id(parent)].append(leaf)
    seen: set[int] = set()
    for node in role_nodes.values():
        nid = id(node)
        if nid in by_parent and nid not in seen:
            seen.add(nid)
            node.children = by_parent[nid] + node.children


def _append_cockpit_and_exhaust(
    b: _TreeBuilder, layout: CarLayout, body_node: Node, role_nodes: dict[int, Node]
) -> None:
    """Append steering (1, 47), exhausts (136/15, 77), active cabin/trail markers, cluster (185), windscreen."""
    panels = layout.panels
    steer_box = Box(
        tuple(c - 0.17 for c in layout.steering_pivot),
        tuple(c + 0.17 for c in layout.steering_pivot),
    )
    steer_node = b.make_panel_node(1, steer_box, hinge_pivot=layout.steering_pivot, hinge_axis=layout.steering_axis)
    role_nodes[1] = steer_node
    body_node.children.append(steer_node)
    body_node.children.append(
        b.make_marker_node(47, layout.steering_pivot, quat_from_to((0.0, 0.0, -1.0), layout.steering_axis))
    )

    exh_by_side: dict[int | None, list[ExhaustSpec]] = defaultdict(list)
    for ex in layout.exhausts[:MAX_EXHAUSTS]:
        exh_by_side[ex.side].append(ex)
    for ex_role, side in ((136, -1), (15, 1)):
        if ex_role in panels:
            ex_node = b.make_panel_node(ex_role, panels[ex_role], points=layout.panel_points.get(ex_role))
            role_nodes[ex_role] = ex_node
            for ex in exh_by_side.pop(side, ()):
                ex_node.children.append(b.make_marker_node(77, ex.position, ex.quaternion))
            body_node.children.append(ex_node)
    for leftovers in exh_by_side.values():
        for ex in leftovers:
            body_node.children.append(b.make_marker_node(77, ex.position, ex.quaternion))

    # Active cabin, engine, and role-85 light-trail markers (unread roles 69-76 and 92 omitted).
    body_node.children.append(b.make_marker_node(11, layout.passenger_seat, layout.seat_quat))
    body_node.children.append(b.make_marker_node(81, layout.engine_pos))
    for trail_pos in layout.tail_trails:
        body_node.children.append(b.make_marker_node(85, trail_pos, attach_uid=b.wheel_ext_f))

    cluster_box = Box(
        tuple(c - 0.10 for c in layout.cluster_pivot),
        tuple(c + 0.10 for c in layout.cluster_pivot),
    )
    cluster_node = b.make_panel_node(185, cluster_box, hinge_pivot=layout.cluster_pivot)
    role_nodes[185] = cluster_node
    for gauge in sorted(layout.gauges, key=lambda g: g.gauge_id, reverse=True):
        cluster_node.children.append(
            Node(make_record(18, GAUGE_ROLES.get(gauge.gauge_id, 0)), {"seats": pack_seat(gauge)})
        )
    body_node.children.append(cluster_node)

    if layout.windscreen is not None:
        w_box, w_pos, w_quat = layout.windscreen
        ws_node = b.make_panel_node(8, w_box, points=layout.windscreen_points, record_role_map=True)
        ws_node.children.append(b.make_marker_node(63, w_pos, w_quat))
        body_node.children.append(ws_node)


def _append_front_assembly(
    b: _TreeBuilder,
    layout: CarLayout,
    body_node: Node,
    role_nodes: dict[int, Node],
    mirrors_to_mount: dict[int, list[int]],
) -> None:
    """Append front suspension/wheels, front doors, front structure (headlights, wings, bumper, bonnet), and mirrors."""
    panels = layout.panels
    pts = layout.panel_points

    def _add_mirrors(parent_role: int, parent_node: Node) -> None:
        for m_role in mirrors_to_mount.pop(parent_role, ()):
            m_node = b.make_panel_node(m_role, panels[m_role], points=pts.get(m_role), mirror_pos=panels[m_role].centre)
            role_nodes[m_role] = m_node
            parent_node.children.append(m_node)

    hub_rf, hub_lf = layout.wheel_hubs[28], layout.wheel_hubs[27]
    fsusp_piv = (0.0, 0.5 * (hub_rf[1] + hub_lf[1]) + _FRONT_SUSP_DY_266, 0.5 * (hub_rf[2] + hub_lf[2]))
    fsusp_node = b.make_panel_node(188, Box(fsusp_piv, fsusp_piv), hinge_pivot=fsusp_piv)
    for k_role, w_role, hub in ((156, 28, hub_rf), (155, 27, hub_lf)):
        k_node = b.make_panel_node(k_role, Box(hub, hub), hinge_pivot=hub)
        k_node.children.append(b.make_wheel_node(w_role))
        fsusp_node.children.append(k_node)
    role_nodes[188] = fsusp_node
    body_node.children.append(fsusp_node)

    for d_role, g_role in ((32, 67), (31, 65)):
        if d_role not in panels:
            continue
        d_node = b.make_panel_node(d_role, panels[d_role], points=pts.get(d_role))
        role_nodes[d_role] = d_node
        _add_mirrors(d_role, d_node)
        if g_role in layout.door_glass_markers:
            d_node.children.append(b.make_marker_node(g_role, layout.door_glass_markers[g_role]))
        body_node.children.append(d_node)

    fs_node = b.make_panel_node(37, panels[37], points=pts.get(37))
    role_nodes[37] = fs_node
    for h_role in (51, 50):
        if h_role in panels:
            role_nodes[h_role] = b.make_panel_node(h_role, panels[h_role], points=pts.get(h_role))
            fs_node.children.append(role_nodes[h_role])
    for w_role in (34, 33):
        if w_role in panels:
            w_node = b.make_panel_node(w_role, panels[w_role], points=pts.get(w_role))
            role_nodes[w_role] = w_node
            _add_mirrors(w_role, w_node)
            fs_node.children.append(w_node)
    if FRONT_BUMPER_ROLE in panels:
        fb_box = panels[FRONT_BUMPER_ROLE]
        fb_node = b.make_panel_node(FRONT_BUMPER_ROLE, fb_box, points=pts.get(FRONT_BUMPER_ROLE))
        role_nodes[FRONT_BUMPER_ROLE] = fb_node
        fb_node.children.append(b.make_marker_node(46, (0.0, fb_box.lo[1] + 0.02 * fb_box.size[1], fb_box.centre[2])))
        fs_node.children.append(fb_node)
    else:
        bb = layout.body_box
        fs_node.children.append(b.make_marker_node(46, (0.0, bb.lo[1] + 0.05, bb.hi[2] - 0.1)))
    if 4 in panels:
        bn_node = b.make_panel_node(4, panels[4], points=pts.get(4))
        role_nodes[4] = bn_node
        _add_mirrors(4, bn_node)
        fs_node.children.append(bn_node)
    body_node.children.append(fs_node)

    for remaining in list(mirrors_to_mount):
        _add_mirrors(remaining, body_node)


def _append_rear_assembly(b: _TreeBuilder, layout: CarLayout, body_node: Node, role_nodes: dict[int, Node]) -> None:
    """Append driver seat (10), rear glass (8, 64), rear suspension/wheels, rear doors, boot/spoiler, rear bumper."""
    panels = layout.panels
    pts = layout.panel_points
    body_node.children.append(b.make_marker_node(10, layout.driver_seat, layout.seat_quat))
    if layout.rear_glass is not None:
        r_box, r_pos, r_quat = layout.rear_glass
        rg_node = b.make_panel_node(8, r_box, points=layout.rear_glass_points, record_role_map=False)
        rg_node.children.append(b.make_marker_node(64, r_pos, r_quat))
        body_node.children.append(rg_node)

    hub_rr, hub_lr = layout.wheel_hubs[30], layout.wheel_hubs[29]
    rsusp_piv = (0.0, 0.5 * (hub_rr[1] + hub_lr[1]) + _REAR_SUSP_DY_266, 0.5 * (hub_rr[2] + hub_lr[2]))
    rsusp_node = b.make_panel_node(190, Box(rsusp_piv, rsusp_piv), hinge_pivot=rsusp_piv)
    for w_role in (30, 29):
        rsusp_node.children.append(b.make_wheel_node(w_role))
    role_nodes[190] = rsusp_node
    body_node.children.append(rsusp_node)

    for r_role in (55, 53):
        if r_role in panels:
            role_nodes[r_role] = b.make_panel_node(r_role, panels[r_role], points=pts.get(r_role))
            body_node.children.append(role_nodes[r_role])
    if 5 in panels:
        boot_node = b.make_panel_node(5, panels[5], points=pts.get(5))
        role_nodes[5] = boot_node
        if 124 in panels and not layout.spoiler_on_chassis:
            role_nodes[124] = b.make_panel_node(124, panels[124], points=pts.get(124))
            boot_node.children.append(role_nodes[124])
        body_node.children.append(boot_node)
    if 124 in panels and (5 not in panels or layout.spoiler_on_chassis):
        role_nodes[124] = b.make_panel_node(124, panels[124], points=pts.get(124))
        body_node.children.append(role_nodes[124])
    for r_role in (54, 52, 36):
        if r_role in panels:
            role_nodes[r_role] = b.make_panel_node(r_role, panels[r_role], points=pts.get(r_role))
            body_node.children.append(role_nodes[r_role])


def _build_body_children(b: _TreeBuilder, layout: CarLayout) -> tuple[Node, dict[int, Node]]:
    """Build the role-38 chassis node and all its children in canonical preorder."""
    body_node = b.make_panel_node(38, layout.panels[38], points=layout.panel_points.get(38))
    role_nodes: dict[int, Node] = {38: body_node}
    mirrors_to_mount: dict[int, list[int]] = defaultdict(list)
    for m_role in (41, 40):
        if m_role in layout.panels:
            mirrors_to_mount[layout.mirror_parents.get(m_role, 38)].append(m_role)
    _append_cockpit_and_exhaust(b, layout, body_node, role_nodes)
    _append_front_assembly(b, layout, body_node, role_nodes, mirrors_to_mount)
    _append_rear_assembly(b, layout, body_node, role_nodes)
    return body_node, role_nodes


def generate_hierarchy(
    layout: CarLayout,
    *,
    spool_id: int,
    uid_prefix: bytes,
    role_templates: dict[int, RoleTemplate] | None = None,
    overrides: dict[int, PanelOverride] | None = None,
    root_pdl: bytes | None = None,
) -> GeneratedHierarchy:
    """Generate a complete host-free AWHF UPVH from ``layout`` using ``make_header``,
    ``make_record``, ``Node``, and ``Tree.encode(derive_flags=True)``."""
    templates = role_templates if role_templates is not None else ROLE_TEMPLATES_266
    ov_map = overrides if overrides is not None else {}
    b = _TreeBuilder(layout, uid_prefix=uid_prefix, templates=templates, overrides=ov_map)

    # Record 0: root (type 4) with host-free compound root hull PDL.
    hull = root_pdl if root_pdl is not None else make_root_hull_pdl(layout)
    root = Node(make_record(4, 0), collision=hull)

    # Record 1: chassis (type 5, role 256) — MODL part 0 (model_uid) + LOD link to int/ext part 0.
    model_uid = b._alloc_full(256)
    chassis_ll = b._alloc_lod_link(interior=True)
    chassis = Node(make_record(5, 256, uid=model_uid), {"lod_links": chassis_ll})

    # Record 2+: role-38 body holding every panel, wheel, gauge, light and active marker.
    body_node, role_nodes = _build_body_children(b, layout)
    _attach_lights(role_nodes, layout.lights)
    root.children = [chassis, body_node]
    b.finalize_part_uids()

    if b._slot > MAX_SLOTS:
        raise ValueError(f"transform slots {b._slot} exceed engine limit {MAX_SLOTS}")
    if b._model > MAX_MODELS:
        raise ValueError(f"panel-data indices {b._model} exceed engine limit {MAX_MODELS}")

    header = make_header(model_uid, hierarchy_id=spool_id, header_type=26)
    tree = Tree(header, root)
    data = tree.encode(derive_flags=True)
    # Verify exact decode/encode round-trip immediately.
    rt = Tree.decode(data)
    if rt.encode(derive_flags=True) != data:
        raise RuntimeError("generated UPVH failed Tree.decode/encode round-trip")

    h = upvh.parse(data)
    report = {
        "spool_id": spool_id,
        "body_class": layout.body_class,
        "doors": layout.doors,
        "open_top": layout.open_top,
        "records": len(h.records),
        "slots": b._slot,
        "models": b._model,
        "counts": dict(h.counts),
        "mirror_parents": dict(layout.mirror_parents),
        "marker_roles": sorted({r.role for r in h.records if r.type == 3}),
        "full_parts": len(b.full_uids),
        "interior_parts": len(b.int_uids),
        "exterior_parts": len(b.ext_uids),
        "root_hull_boxes": len(layout.root_hull.boxes) if layout.root_hull is not None else max(1, hull[12] - 1),
    }
    return GeneratedHierarchy(
        upvh=data,
        tree=rt,
        full_part_uids=b.full_uids,
        interior_part_uids=b.int_uids,
        exterior_part_uids=b.ext_uids,
        role_to_part=b.role_to_part,
        role_to_pair=b.role_to_pair,
        layout=layout,
        report=report,
    )


# --- MODL skeleton builder (zero dead kind=0 shadow parts) ----------------------------


def build_modl_skeleton(
    gen: GeneratedHierarchy,
    *,
    kind: int,
    body_box: Box | None = None,
) -> bytes:
    """Build a valid empty MODL binary whose part records match ``gen``'s UIDs 1-to-1
    with zero unreachable shadow parts (for kind 0 full, 1 interior, or 2 exterior).

    Oriented boxes (+0x00..+0x3F) are finite and non-degenerate to satisfy ``006A52B0``
    (confirmed-static: unread at runtime on vehicles, ``research/vehicle-model.md``).
    """
    if kind == 0:
        uids = gen.full_part_uids
        masks = (4, 8, 16, 1)
    elif kind == 1:
        uids = gen.interior_part_uids
        masks = (0x40,)
    elif kind == 2:
        uids = gen.exterior_part_uids
        masks = (2,)
    else:
        raise ValueError(f"invalid VEHC kind {kind}")

    box = body_box if body_box is not None else gen.layout.body_box
    sx = max(_MIN_HALF_EXTENT * 2.0, box.size[0])
    sy = max(_MIN_HALF_EXTENT * 2.0, box.size[1])
    sz = max(_MIN_HALF_EXTENT * 2.0, box.size[2])
    box_bytes = struct.pack(
        "<16f",
        box.lo[0],
        box.lo[1],
        box.lo[2],
        1.0,
        0.0,
        0.0,
        sz,
        0.0,
        sx,
        0.0,
        0.0,
        0.0,
        0.0,
        sy,
        0.0,
        0.0,
    )
    part_count = len(uids)
    lod_count = part_count * len(masks)
    lod_offset = 0x10 + part_count * 0x60
    end_offset = lod_offset + lod_count * 16

    out = bytearray(struct.pack("<4I", part_count, lod_count, lod_offset, 0))
    for p, uid in enumerate(uids):
        part_lod_off = lod_offset + p * len(masks) * 16
        out += box_bytes + uid + struct.pack("<2I12xI", len(masks), part_lod_off, 5)
    for _ in range(part_count):
        for mask in masks:
            out += struct.pack("<4I", mask, 0, end_offset, end_offset)
    return bytes(out)


# --- vanilla fleet invariant checker (host_free.py rules + upvh.lint) -----------------


def _check_header_and_shape(upvh_data: bytes, h: upvh.Hierarchy, errors: list[str]) -> None:
    recs = h.records
    n = len(recs)
    if h.type != 26:
        errors.append(f"header type {h.type} != 26")
    if upvh_data[0x1C:0x26] != bytes(10) or upvh_data[0x29] != 0 or upvh_data[0x30:0x32] != bytes(2):
        errors.append("header optional counts non-zero")
    if upvh_data[0x38:0x50] != b"\xff" * 24:
        errors.append("header +0x38..+0x4F not 0xFF fill")
    if not recs or recs[0].type != 4 or recs[0].subtree != n or sum(r.type == 4 for r in recs) != 1:
        errors.append("root record invariant violated")
    kids0, c = [], 1
    while c < n:
        kids0.append(c)
        c += recs[c].subtree
    if not (
        len(kids0) >= 2
        and all(recs[k].type == 5 for k in kids0[:-1])
        and recs[kids0[-1]].type == 1
        and recs[kids0[-1]].role == 38
        and kids0[-1] + recs[kids0[-1]].subtree == n
    ):
        errors.append("root children must be chassis (type 5) followed by one role-38 part")
    if any(r.subtree != 1 for r in recs if r.type in (3, 5, 17, 18)):
        errors.append("non-leaf chassis, marker, light or gauge record")
    if any((r.uid is not None) != (r.type in (1, 2, 5)) for r in recs):
        errors.append("part UID presence does not match types 1, 2, 5")
    if any(r.uid is not None and (r.uid[7] & 0x80) for r in recs) or (h.model_uid[7] & 0x80):
        errors.append("part UID has bit 63 set")


def _check_indices_and_flags(
    h: upvh.Hierarchy,
    errors: list[str],
    *,
    allow_unread_markers: bool,
    strict_models: bool,
) -> None:
    recs = h.records
    for attr, table in (
        ("marker", "markers"),
        ("hinge", "hinges"),
        ("body", "bodies"),
        ("seat", "seats"),
        ("mirror", "mirrors"),
        ("light", "lights"),
        ("lod_link", "lod_links"),
        ("attachment", "attachments"),
        ("wheel", "wheels"),
    ):
        vals = [getattr(r, attr) for r in recs if getattr(r, attr) >= 0]
        if vals != list(range(h.counts[table])):
            errors.append(f"{attr} indices not 0..{h.counts[table] - 1} in record order")

    models = [r.model for r in recs if r.type == 1]
    bad_models = (
        (models != list(range(len(models))))
        if strict_models
        else (models[:1] not in ([], [0]) or any(b - a not in (0, 1) for a, b in itertools.pairwise(models)))
    )
    if bad_models or (models and models[-1] >= MAX_MODELS):
        errors.append(f"part +0x2A models invalid or >= {MAX_MODELS}")
    if any(r.model != 0 for r in recs if r.type == 2):
        errors.append("wheel record +0x2A model != 0")
    slots = [r.slot for r in recs if r.type == 1 and r.slot >= 0]
    if slots != list(range(len(slots))) or (slots and slots[-1] >= MAX_SLOTS):
        errors.append(f"part +0x34 slots invalid or >= {MAX_SLOTS}")
    if sum(1 for r in recs if r.type == 3 and r.role == 77) > MAX_EXHAUSTS:
        errors.append(f"more than {MAX_EXHAUSTS} exhaust markers")
    if not allow_unread_markers:
        unread = sorted({r.role for r in recs if r.type == 3 and r.role in UNREAD_MARKER_ROLES})
        if unread:
            errors.append(f"unread donor marker roles present: {unread}")

    raws = [r.raw for r in recs]
    for r, tf, sm in zip(recs, upvh.tree_fields(raws), upvh.subtree_masks(raws), strict=True):
        _check_record_words(r, tf, sm, errors)


def _check_record_words(r: upvh.Record, tf: tuple[int, int, int], sm: int, errors: list[str]) -> None:
    if upvh.read_tree_fields(r.raw) != tf:
        errors.append(f"record {r.index}: stale tree_fields")
    if upvh.read_subtree_mask(r.raw) != sm:
        errors.append(f"record {r.index}: +0x0C mask mismatch")
    fl = upvh.read_record_flags(r.raw)
    if bool(fl & upvh.FLAG_CAN_OPEN) != (r.type == 1):
        errors.append(f"record {r.index}: +0x10 bit 0 != (type == 1)")
    if bool(fl & upvh.FLAG_HAS_MIRROR) != (r.mirror >= 0):
        errors.append(f"record {r.index}: +0x10 bit 2 != (mirror >= 0)")
    if fl & (upvh.FLAG_FRONT_ZONE | upvh.FLAG_REAR_ZONE):
        errors.append(f"record {r.index}: load-time zone bits 22..23 non-zero")
    if struct.unpack_from("<h", r.raw, 0x24)[0] != -1 or struct.unpack_from("<h", r.raw, 0x2E)[0] != -1:
        errors.append(f"record {r.index}: optional table index != -1")
    if upvh.read_hull_primitives(r.raw) != (-1, 0) or upvh.read_alt_collision(r.raw) != -1:
        errors.append(f"record {r.index}: unexpected hull-prim or alt-collision field")


def _check_pdl_and_siblings(upvh_data: bytes, h: upvh.Hierarchy, errors: list[str]) -> None:
    recs = h.records
    cols = [(r.index, r.collision) for r in recs if r.collision >= 0]
    one, pdl_cnt, pdl_sz, sixteen = struct.unpack_from("<4I", upvh_data, h.pdl_offset)
    if (one, pdl_sz, sixteen) != (1, h.pdl_size - 0x10, 0x10) or pdl_cnt != len(cols):
        errors.append("PDL header mismatch")
    if cols and (
        cols[0][0] != 0
        or (len(cols) >= 2 and cols[-1][1] != 0)
        or not all(a[1] > b[1] for a, b in itertools.pairwise(cols[1:]))
    ):
        errors.append("PDL offsets not falling in record order with root last")

    for r in recs:
        kids, k = [], r.index + 1
        while k < r.index + r.subtree:
            kids.append(k)
            k += recs[k].subtree
        n_l = sum(recs[x].type == 17 for x in kids)
        if not all(recs[x].type == 17 for x in kids[:n_l]):
            errors.append(f"record {r.index}: light children not first")
        rest = kids[n_l:]
        n_s = sum(recs[x].type == 18 for x in rest)
        if n_s and (r.role != 185 or not all(recs[x].type == 18 for x in rest[:n_s])):
            errors.append(f"record {r.index}: gauge children invalid or out of order")


def _check_tables(h: upvh.Hierarchy, errors: list[str], *, strict_wheels: bool) -> None:
    par = upvh.parents(h)
    hinges = h.table("hinges")
    bodies = h.table("bodies")
    wheels = h.table("wheels")
    for i, e in enumerate(hinges):
        if (
            e[0x28:] != bytes(8)
            or struct.unpack_from("<f", e, 12)[0] != 1.0
            or struct.unpack_from("<f", e, 28)[0] != 0.0
        ):
            errors.append(f"hinge {i}: invalid w or tail")
    for i, e in enumerate(bodies):
        m4 = struct.unpack_from("<16f", e, 0x50)
        if not all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(m4, _IDENT_4X4, strict=True)) or e[0x90:] != bytes(
            0x20
        ):
            errors.append(f"body {i}: non-identity +0x50 or non-zero tail")
    for i, e in enumerate(h.table("seats")):
        if e[0x29:] != bytes(7) or struct.unpack_from("<I", e, 0x20)[0] not in (1, 2):
            errors.append(f"seat {i}: invalid gauge id or tail")
    for i, e in enumerate(wheels):
        x = struct.unpack_from("<f", e, 0)[0]
        want_q = _LEFT_WHEEL_QUAT if x < 0.0 else _IDENT_QUAT
        got_q = struct.unpack_from("<4f", e, 16)
        if not all(math.isclose(a, b, abs_tol=1e-4) for a, b in zip(got_q, want_q, strict=True)):
            errors.append(f"wheel {i}: invalid quaternion")
    if strict_wheels:
        for r in h.records:
            if r.type != 2:
                continue
            hp = struct.unpack_from("<3f", hinges[r.hinge], 0)
            wp = struct.unpack_from("<3f", wheels[r.wheel], 0)
            bp = struct.unpack_from("<3f", bodies[r.body], 0x30)
            if not all(math.isclose(a, b, abs_tol=1e-5) for a, b in zip(hp, wp, strict=True)):
                errors.append(f"wheel record {r.index}: hinge.pivot != wheel.hub")
            if not all(math.isclose(a, -b, abs_tol=1e-5) for a, b in zip(wp, bp, strict=True)):
                errors.append(f"wheel record {r.index}: wheel.hub != -body.pos")
    _check_lights_and_attachments(h, par, errors)


def _check_lights_and_attachments(h: upvh.Hierarchy, par: list[int | None], errors: list[str]) -> None:
    recs = h.records
    light_rows = h.table("lights")
    if light_rows:
        ids = [struct.unpack_from("<I", e, 0x28)[0] for e in light_rows]
        if len(ids) > MAX_LIGHTS or sorted(ids) != list(range(len(ids))):
            errors.append("light ids not 0..n-1")
        for i, e in enumerate(light_rows):
            a, b_ang = struct.unpack_from("<2f", e, 0x20)
            if not (math.isclose(a, math.pi, rel_tol=1e-6) and math.isclose(b_ang, math.pi, rel_tol=1e-6)):
                errors.append(f"light {i}: angles not pi, pi")
            if struct.unpack_from("<f", e, 12)[0] != 1.0 or struct.unpack_from("<f", e, 28)[0] != 0.0:
                errors.append(f"light {i}: invalid position/direction w")
            if e[0x30:] != light_rows[0][0x30:]:
                errors.append(f"light {i}: inconsistent +0x30 tail")
        for r in recs:
            if r.type == 17 and (par[r.index] is None or recs[par[r.index]].type != 1):
                errors.append(f"light record {r.index}: parent not type 1")
    atts = h.table("attachments")
    mkrs = h.table("markers")
    for r in recs:
        if r.attachment >= 0 and (r.type != 3 or r.role not in (85, 86)):
            errors.append(f"record {r.index}: attachment on invalid record")
        if r.attachment >= 0 and r.marker >= 0 and atts[r.attachment][:12] != mkrs[r.marker][:12]:
            errors.append(f"record {r.index}: attachment xyz != marker xyz")


def _check_modl_set(
    label: str,
    modl: bytes,
    refs: set[bytes],
    errors: list[str],
    *,
    strict_modl: bool,
) -> list[bytes]:
    parts = upvh.modl_part_uids(modl)
    pset = set(parts)
    missing = refs - pset
    if missing:
        errors.append(f"{label} MODL missing {len(missing)} referenced UID(s)")
    if strict_modl and pset != refs:
        errors.append(f"{label} MODL has {len(pset - refs)} unreferenced dead part(s)")
    return parts


def _check_modls(
    h: upvh.Hierarchy,
    full_modl: bytes | None,
    int_modl: bytes | None,
    ext_modl: bytes | None,
    errors: list[str],
    *,
    strict_modl: bool,
) -> None:
    if full_modl is not None:
        ref_full = {r.uid for r in h.records if r.uid is not None}
        f_parts = _check_modl_set("full", full_modl, ref_full, errors, strict_modl=strict_modl)
        if not f_parts or h.model_uid != f_parts[0]:
            errors.append("model_uid != full MODL part 0")
    if int_modl is not None:
        ref_int = {iu for iu, _ in h.lod_links() if iu is not None}
        _check_modl_set("interior", int_modl, ref_int, errors, strict_modl=strict_modl)
    if ext_modl is not None:
        ref_ext = {eu for _, eu in h.lod_links() if eu is not None} | {
            upvh.swap_uid(att[0x10:0x18]) for att in h.table("attachments")
        }
        _check_modl_set("exterior", ext_modl, ref_ext, errors, strict_modl=strict_modl)


def validate_invariants(
    upvh_data: bytes,
    *,
    full_modl: bytes | None = None,
    int_modl: bytes | None = None,
    ext_modl: bytes | None = None,
    allow_unread_markers: bool = False,
    strict_models: bool = True,
    strict_wheels: bool = True,
    strict_modl: bool = False,
) -> list[str]:
    """Check every runtime-meaningful vanilla fleet invariant from ``tools/re/host_free.py``
    and ``upvh.lint`` on a generated (or vanilla) UPVH. Returns a list of violations (empty = pass)."""
    errors: list[str] = []
    try:
        h = upvh.parse(upvh_data)
    except ValueError as exc:
        return [f"upvh.parse failed: {exc}"]
    try:
        rt = Tree.decode(upvh_data)
        if rt.encode(derive_flags=True) != upvh_data:
            errors.append("Tree.decode/encode(derive_flags=True) not byte-identical")
    except ValueError as exc:
        errors.append(f"Tree.decode failed: {exc}")

    _check_header_and_shape(upvh_data, h, errors)
    _check_indices_and_flags(h, errors, allow_unread_markers=allow_unread_markers, strict_models=strict_models)
    _check_pdl_and_siblings(upvh_data, h, errors)
    _check_tables(h, errors, strict_wheels=strict_wheels)
    _check_modls(h, full_modl, int_modl, ext_modl, errors, strict_modl=strict_modl)
    return errors


# --- end-to-end conversion pipeline integration (--host-free-hierarchy) ---------------

# Confirmed-static DSF light table flags (lights.py / Driver.exe 0x00A38F98):
# canonical seed set covering all functions so generated_lights.assign (mixed-parent,
# guard_front, or anim_descriptors) and --no-damage LampPlan.assign work without
# copying any donor light entries.
_SEED_HEAD_FLAGS = (0x01 << 24) | (8 << 16)
_SEED_FOG_F_FLAGS = (0x0C << 24) | (8 << 16)
_SEED_IND_L_FLAGS = (0x04 << 24) | (4 << 16) | 2
_SEED_IND_R_FLAGS = (0x05 << 24) | (4 << 16) | 2
_SEED_TAIL_FLAGS = (0x18 << 24) | (6 << 16)
_SEED_BRAKE_FLAGS = (0x02 << 24) | (6 << 16)
_SEED_BRAKE_C_FLAGS = (0x02 << 24) | (6 << 16) | 1
_SEED_REV_FLAGS = (0x08 << 24) | (8 << 16)
_SEED_FOG_R_FLAGS = (0x0C << 24) | (6 << 16)

# Fallback role mapping when a donor has a panel role absent from the generated car
# (e.g. 4-door donor -> 2-door coupe or van side doors -> rear doors -> chassis).
_DONOR_ROLE_FALLBACK: dict[int, tuple[int, ...]] = {
    54: (52, 38),
    55: (53, 38),
    52: (54, 38),
    53: (55, 38),
}
_NON_BODY_ROLES = frozenset({1, 155, 156, 157, 158, 185, 188, 190})


def default_seed_lights(layout: CarLayout) -> list[LightSpec]:
    """Build canonical host-free seed lights on ``layout``'s own panels (zero donor bytes).

    On clean cars ``generated_lights.rebuild`` replaces all seed lights with Forza's exact
    ``LampPlan`` entries; on mixed-parent cars, animated-panel cars, or ``--no-damage``
    builds, these seeds supply valid front/rear parent paths and DSF switch functions.
    """
    panels = layout.panels
    bb = layout.body_box
    x_f = 0.72 * max(abs(bb.lo[0]), abs(bb.hi[0]))
    y_f = bb.lo[1] + 0.48 * bb.size[1]
    z_f = bb.hi[2] - 0.05
    p50 = panels[50].centre if 50 in panels else (x_f, y_f, z_f)
    p51 = panels[51].centre if 51 in panels else (-x_f, y_f, z_f)
    r50 = 50 if 50 in panels else 37
    r51 = 51 if 51 in panels else 37
    r_fog = 35 if 35 in panels else 37
    y_fog = panels[35].centre[1] if 35 in panels else bb.lo[1] + 0.25 * bb.size[1]
    z_fog = (panels[35].hi[2] if 35 in panels else z_f) - 0.02

    tn, tp = layout.tail_trails
    r_rear = 38
    y_c = min(bb.hi[1] - 0.06, max(tn[1], tp[1]) + 0.18)
    z_r = bb.lo[2] + 0.04

    specs: list[tuple[int, Vec3, Vec3, int]] = [
        (r50, p50, (0.0, 0.0, 1.0), _SEED_HEAD_FLAGS),
        (r51, p51, (0.0, 0.0, 1.0), _SEED_HEAD_FLAGS),
        (r50, (p50[0] + 0.04, p50[1] - 0.02, p50[2] - 0.02), (0.0, 0.0, 1.0), _SEED_IND_L_FLAGS),
        (r51, (p51[0] - 0.04, p51[1] - 0.02, p51[2] - 0.02), (0.0, 0.0, 1.0), _SEED_IND_R_FLAGS),
        (r_fog, (0.65 * x_f, y_fog, z_fog), (0.0, 0.0, 1.0), _SEED_FOG_F_FLAGS),
        (r_fog, (-0.65 * x_f, y_fog, z_fog), (0.0, 0.0, 1.0), _SEED_FOG_F_FLAGS),
        (r_rear, tp, (0.0, 0.0, -1.0), _SEED_TAIL_FLAGS),
        (r_rear, tn, (0.0, 0.0, -1.0), _SEED_TAIL_FLAGS),
        (r_rear, (tp[0] - 0.05, tp[1], tp[2]), (0.0, 0.0, -1.0), _SEED_BRAKE_FLAGS),
        (r_rear, (tn[0] + 0.05, tn[1], tn[2]), (0.0, 0.0, -1.0), _SEED_BRAKE_FLAGS),
        (r_rear, (0.0, y_c, z_r), (0.0, 0.0, -1.0), _SEED_BRAKE_C_FLAGS),
        (r_rear, (tp[0] + 0.03, tp[1] - 0.03, tp[2]), (0.0, 0.0, -1.0), _SEED_IND_L_FLAGS),
        (r_rear, (tn[0] - 0.03, tn[1] - 0.03, tn[2]), (0.0, 0.0, -1.0), _SEED_IND_R_FLAGS),
        (r_rear, (tp[0] - 0.09, tp[1] - 0.03, tp[2]), (0.0, 0.0, -1.0), _SEED_REV_FLAGS),
        (r_rear, (tn[0] + 0.09, tn[1] - 0.03, tn[2]), (0.0, 0.0, -1.0), _SEED_REV_FLAGS),
        (r_rear, (tp[0] - 0.14, tp[1] - 0.05, tp[2]), (0.0, 0.0, -1.0), _SEED_FOG_R_FLAGS),
        (r_rear, (tn[0] + 0.14, tn[1] - 0.05, tn[2]), (0.0, 0.0, -1.0), _SEED_FOG_R_FLAGS),
    ]
    return [LightSpec(parent, pos, direction, i, flags) for i, (parent, pos, direction, flags) in enumerate(specs)]


def _donor_needle_part(stream, interior) -> int | None:
    """Return the donor interior MODL part index carrying ``_dials`` submodels, or None."""
    from dsfforza.convert.cockpit.interior import host_interior

    try:
        return host_interior(stream, interior).needle_part
    except (ValueError, KeyError, struct.error):
        return None


def _skeleton_with_donor_lods(
    gen: GeneratedHierarchy,
    donor_modl: bytes,
    *,
    kind: int,
    extra_parts: dict[int, int] | None = None,
) -> bytes:
    """Build a generated MODL skeleton whose part 0 (and optional ``extra_parts`` mapping
    ``gen_part -> donor_part``) temporarily carries the donor's LOD submodel lists so
    pre-rebuild readers (``plates.host_plates``, ``DamagePlan``, ``cockpit.host_interior``)
    read donor part-0/needle geometry cleanly before ``rebuild_modl`` replaces all LODs."""
    from dsfforza.convert.forza2dsf.entry import modl_part_lods

    skel = build_modl_skeleton(gen, kind=kind)
    part_count, _, lod_offset, _ = struct.unpack_from("<4I", skel)
    donor_parts = struct.unpack_from("<I", donor_modl)[0]
    copy_map = {
        0: 0,
        **(
            {dst: src for dst, src in extra_parts.items() if 0 <= dst < part_count and 0 <= src < donor_parts}
            if extra_parts
            else {}
        ),
    }

    out = bytearray(skel[:lod_offset])
    lods: list[tuple[int, list[tuple[bytes, int]]]] = []
    for p in range(part_count):
        skel_lods = modl_part_lods(skel, p)
        default_masks = [m for m, _ in skel_lods]
        if p in copy_map:
            donor_lods = modl_part_lods(donor_modl, copy_map[p])
            by_mask = dict(donor_lods)
            masks = list(dict.fromkeys([m for m, _ in donor_lods] + default_masks))
            part_entries = [(m, by_mask.get(m, [])) for m in masks]
        else:
            part_entries = skel_lods
        struct.pack_into("<II", out, 0x10 + p * 0x60 + 0x48, len(part_entries), lod_offset + len(lods) * 16)
        lods.extend(part_entries)

    struct.pack_into("<I", out, 4, len(lods))
    uid_list = lod_offset + len(lods) * 16
    extra_list = uid_list + sum(len(s) for _, s in lods) * 8
    entries_b, uid_b, extra_b = bytearray(), bytearray(), bytearray()
    for mask, subs in lods:
        entries_b += struct.pack("<4I", mask, len(subs), uid_list + len(uid_b), extra_list + len(extra_b))
        for uid, flag in subs:
            uid_b += uid
            extra_b += struct.pack("<I", flag)
    return bytes(out) + bytes(entries_b) + bytes(uid_b) + bytes(extra_b)


def _glass_side(h: upvh.Hierarchy, rec: upvh.Record) -> str:
    """Classify a role-8 glass record as ``'front'`` or ``'rear'`` from child markers (63/64)
    or its rigid-body centre Z."""
    for idx in range(rec.index + 1, rec.index + rec.subtree):
        kid = h.records[idx]
        if kid.type == 3 and kid.role == 63:
            return "front"
        if kid.type == 3 and kid.role == 64:
            return "rear"
    if rec.body >= 0:
        row = h.table("bodies")[rec.body]
        m = struct.unpack_from("<12f", row, 0)
        pos = struct.unpack_from("<3f", row, 0x30)
        cz = -(m[8] * pos[0] + m[9] * pos[1] + m[10] * pos[2])
        return "front" if cz >= 0.0 else "rear"
    return "front"


def install_host_free_hierarchy(
    stream,
    full,
    exterior,
    interior,
    car,
    dims,
    place,
    *,
    uid_prefix: bytes,
    gamedb: Path | None = None,
    engine: str | None = None,
    split_rear_wheel: bool | None = None,
    tyres: dict | None = None,
    occupant_rig: int | str | None = None,
    exclude_sections: frozenset[str] = frozenset(),
    retry_cache: dict | None = None,
    log=print,
) -> GeneratedHierarchy:
    """Replace the cloned donor's UPVH and full/exterior/interior MODL skeletons with a
    host-free generated hierarchy from Forza geometry + 266 Desanne structural schema.

    Full and exterior MODLs receive clean empty skeletons with zero donor LODs and zero
    donor vertex-buffer (`s9`/`s12`/`UV1`) reads; `DamagePlan(..., host_free_layout=...)`
    synthesizes crush (`s12`) and planar decal (`UV1`) directly from Forza geometry."""
    from dsfforza.formats.vehicle_mesh import child as vm_child
    from dsfforza.formats.vehicle_mesh import payload as vm_payload

    full_nonr = vm_child(full, "NONR")
    upvh_e = vm_child(full_nonr, "UPVH")
    full_modl_e = vm_child(full_nonr, "MODL")
    ext_modl_e = vm_child(vm_child(exterior, "NONR"), "MODL")
    donor_upvh = vm_payload(stream, upvh_e)
    spool_id = struct.unpack_from("<I", donor_upvh, 0x14)[0]

    cache_key = (
        "hf_gen",
        tuple(id(s) for s in car.body),
        round(place.dy, 6),
        round(place.dz, 6),
        bool(split_rear_wheel),
        spool_id,
        uid_prefix,
        exclude_sections,
        engine,
        occupant_rig,
    )
    gen = retry_cache.get(cache_key) if retry_cache is not None else None
    if gen is None:
        layout = detect_layout(
            car,
            dims,
            place,
            gamedb=gamedb,
            engine=engine,
            occupant_rig=occupant_rig,
            split_rear_wheel=split_rear_wheel,
            tyres=tyres,
            exclude_sections=exclude_sections,
        )
        layout.lights = default_seed_lights(layout)
        gen = generate_hierarchy(layout, spool_id=spool_id, uid_prefix=uid_prefix)
        if retry_cache is not None:
            retry_cache[cache_key] = gen

    upvh_e.payload = gen.upvh
    full_modl_e.payload = build_modl_skeleton(gen, kind=0)
    ext_modl_e.payload = build_modl_skeleton(gen, kind=2)
    if interior is not None:
        int_modl_e = vm_child(vm_child(interior, "NONR"), "MODL")
        donor_int_modl = vm_payload(stream, int_modl_e)
        needle_part = _donor_needle_part(stream, interior)
        extra = {1: needle_part} if needle_part is not None and needle_part > 0 else None
        int_modl_e.payload = _skeleton_with_donor_lods(gen, donor_int_modl, kind=1, extra_parts=extra)

    r = gen.report
    log(
        f"host-free hierarchy: {r['records']} records ({r['body_class']}, {r['doors']} doors, "
        f"slots {r['slots']}, models {r['models']}, full/int/ext parts "
        f"{r['full_parts']}/{r['interior_parts']}/{r['exterior_parts']})"
    )
    return gen


def finalize_host_free_upvh(upvh_data: bytes, dmg, gen: GeneratedHierarchy) -> bytes:
    """Restore direct Forza-space poses on a generated hierarchy after ``DamagePlan.patch_upvh``.

    ``DamagePlan.patch_upvh`` applies donor-to-Forza box mapping ``hb.to(fb, old)`` to
    panel hinges and the role-46 coupling marker (while ``_patch_root_hull`` already
    builds the root hull directly from Forza geometry on standard ``0x900`` roots).
    Recompute hinges, the role-46 marker, and the root hull directly from the final
    Forza geometry (leaving ``independent`` aero/pop-up pivots and FH4 door hinges
    untouched)."""
    from dsfforza.convert import fh4_doors

    h = upvh.parse(upvh_data)
    out = bytearray(upvh_data)
    ind_groups = dmg.independent.groups if dmg.independent is not None else {}

    # 1. Hinged panel pivots directly from final Forza panel boxes (no hb.to(fb) double-map).
    for r in h.records:
        if r.type != 1 or r.hinge < 0 or r.role in NOT_MOVED or r.role not in ROLE_TEMPLATES_266:
            continue
        pair = (max(r.slot, 0) & 0xFF, r.model & 0xFF)
        pts = dmg.boxes.get(pair)
        fb = (robust_box(pts) if pts is not None and len(pts) else None) or gen.layout.panels.get(r.role)
        if pair in ind_groups or fh4_doors.active_door_hinge(dmg, r, pair, box=fb) is not None:
            continue
        if fb is None:
            continue
        piv, ax = _panel_hinge_pose(r.role, fb, ROLE_TEMPLATES_266[r.role])
        hat = h.offsets["hinges"] + r.hinge * 0x30
        struct.pack_into("<3f", out, hat, *piv)
        struct.pack_into("<3f", out, hat + 0x10, *ax)
        rec_off = upvh.HEADER_SIZE + r.index * upvh.RECORD_SIZE
        if rec_off + 0x14 <= len(out):
            flags = struct.unpack_from("<I", out, rec_off + 0x10)[0]
            if flags & upvh.FLAG_HINGE_AXIS_MASK:
                flags = (flags & ~upvh.FLAG_HINGE_AXIS_MASK) | (upvh.hinge_axis_bit(ax) << 16)
                struct.pack_into("<I", out, rec_off + 0x10, flags)

    # 2. Root hull PDL directly from Forza geometry (handles any 3-box <-> 4-box count cleanly).
    if dmg.opts.hull and h.records and h.records[0].collision >= 0:
        y_g = y_ground_from_upvh(bytes(out))
        car = getattr(dmg, "car", None)
        place = getattr(dmg, "place", None)
        spec = (
            build_root_hull(
                car,
                place,
                y_ground=y_g,
                exclude_sections=getattr(dmg, "_exclude_box_sections", frozenset()),
            )
            if (car is not None and place is not None and y_g is not None)
            else None
        )
        if spec is not None:
            fresh_hull = pack_root_hull_pdl(spec)
        elif gen.layout.root_hull is not None:
            fresh_hull = pack_root_hull_pdl(gen.layout.root_hull)
        else:
            fresh_hull = make_root_hull_pdl(dmg.forza_hull_box or gen.layout.body_box, y_ground=y_g)
        out = bytearray(replace_root_hull_in_upvh(bytes(out), fresh_hull))

    # 3. Role-46 front coupling marker directly on final front bumper (or body front).
    fb_box = None
    for pair, pts in sorted(dmg.boxes.items()):
        panel = dmg.panels.get(pair)
        if panel is not None and panel.role == FRONT_BUMPER_ROLE and len(pts):
            fb_box = robust_box(pts)
            break
    if fb_box is None:
        fb_box = gen.layout.panels.get(FRONT_BUMPER_ROLE)
    bb = dmg.forza_hull_box or gen.layout.body_box
    r46_pos = (
        (0.0, fb_box.lo[1] + 0.02 * fb_box.size[1], fb_box.centre[2])
        if fb_box is not None
        else (0.0, bb.lo[1] + 0.05, bb.hi[2] - 0.1)
    )
    for r in h.records:
        if r.type == 3 and r.role == 46 and r.marker >= 0:
            struct.pack_into("<3f", out, h.offsets["markers"] + r.marker * 0x20, *r46_pos)

    return bytes(out)
