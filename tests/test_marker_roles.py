"""Tests for derived active UPVH marker and light-trail attachment placement (#394)."""

from __future__ import annotations

import math
import struct
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.markers import (
    engine_marker_target,
    glass_normal_quat,
    patch_markers,
    tail_trail_targets,
)
from dsfforza.formats import upvh as upvh_mod
from dsfforza.formats.upvh_writer import Node, Tree, make_header, make_record


def _make_record(rec_type: int, role: int, *, marker: int = -1, attachment: int = -1, subtree: int = 1) -> bytes:
    raw = bytearray(0x50)
    struct.pack_into("<q", raw, 0x00, -1)
    struct.pack_into("<HH", raw, 0x08, rec_type, role)
    struct.pack_into("<H", raw, 0x0C, 1 if rec_type in (4, 1) else 0)
    struct.pack_into("<H", raw, 0x14, subtree)
    struct.pack_into("<h", raw, 0x1A, marker)
    struct.pack_into("<h", raw, 0x1C, -1)
    struct.pack_into("<h", raw, 0x1E, -1)
    struct.pack_into("<i", raw, 0x20, -1)
    struct.pack_into("<bb", raw, 0x26, -1, -1)
    struct.pack_into("<bB", raw, 0x28, -1, 0)
    struct.pack_into("<h", raw, 0x2A, -1)
    struct.pack_into("<h", raw, 0x30, -1)
    struct.pack_into("<h", raw, 0x34, -1)
    struct.pack_into("<hhh", raw, 0x3E, -1, attachment, -1)
    return bytes(raw)


def _build_synthetic_upvh(
    marker_specs: list[tuple[int, tuple[float, float, float], tuple[float, float, float, float], int | None]],
    lights: list[tuple[tuple[float, float, float], int]],
) -> bytes:
    """Build a minimal valid UPVH with root + marker records, lights, and attachments."""
    recs = [_make_record(4, 0, subtree=1 + len(marker_specs))]
    markers_blob = bytearray()
    attachments_blob = bytearray()
    att_idx = 0
    for m_idx, (role, pos, quat, att_kind) in enumerate(marker_specs):
        a = -1
        if att_kind is not None:
            a = att_idx
            att_idx += 1
            row = bytearray(0x20)
            struct.pack_into("<4f", row, 0x00, pos[0], pos[1], pos[2], 1.0)
            struct.pack_into("<Q", row, 0x10, 0x2D123456789ABCDE)
            row[0x18] = att_kind
            attachments_blob.extend(row)
        recs.append(_make_record(3, role, marker=m_idx, attachment=a))
        markers_blob.extend(struct.pack("<4f4f", pos[0], pos[1], pos[2], 1.0, *quat))

    lights_blob = bytearray()
    for l_idx, (pos, type_byte) in enumerate(lights):
        row = bytearray(0x40)
        struct.pack_into("<4f", row, 0x00, pos[0], pos[1], pos[2], 1.0)
        struct.pack_into("<4f", row, 0x10, 0.0, 0.0, -1.0, 0.0)
        struct.pack_into("<2f2I", row, 0x20, math.pi, math.pi, l_idx, (type_byte << 24) | (6 << 16))
        lights_blob.extend(row)

    header = bytearray(0x60)
    header[0:4] = b"AWHF"
    struct.pack_into("<I", header, 0x0C, 26)
    struct.pack_into("<I", header, 0x10, len(recs))
    struct.pack_into("<I", header, 0x14, 266)
    struct.pack_into("<H", header, 0x28, len(marker_specs))
    struct.pack_into("<H", header, 0x32, len(lights))
    struct.pack_into("<H", header, 0x50, att_idx)
    return bytes(header) + b"".join(recs) + bytes(markers_blob) + bytes(lights_blob) + bytes(attachments_blob)


def _fake_section(name: str, tris_dsf: list[list[tuple[float, float, float]]], *, material: str = "glass"):
    """Build a minimal CarSection-like stub whose vertices are stored in Forza coords (-x, y, -z)."""
    pts_forza = []
    idx_rows = []
    for tri in tris_dsf:
        base = len(pts_forza)
        for x, y, z in tri:
            pts_forza.append([-x, y, -z])
        idx_rows.append([base, base + 1, base + 2])
    pos_arr = np.array(pts_forza, dtype=np.float32)
    tri_arr = np.array(idx_rows, dtype=np.int32)
    pool = SimpleNamespace(arrays=(pos_arr,))
    sub = SimpleNamespace(lod=1, material=material, tri_array=lambda: tri_arr)
    return SimpleNamespace(name=name, subsections=[sub], vertices_for=lambda _s: pool)


def _quat_row2(q: tuple[float, float, float, float]) -> tuple[float, float, float]:
    """Row 2 of Driver.exe 00420490's row-vector rotation matrix."""
    x, y, z, w = q
    return (2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y))


def test_glass_normal_quat_matches_vanilla_windscreen_and_rear_window() -> None:
    # Desanne (266) windscreen outward normal ~(0, 0.87, 0.49) -> q ~(0.864, 0, 0, 0.504)
    ny, nz = 0.87, 0.49
    norm = math.hypot(ny, nz)
    q = glass_normal_quat(ny / norm, nz / norm)
    r2 = _quat_row2(q)
    assert math.isclose(-r2[0], 0.0, abs_tol=1e-6)
    assert math.isclose(-r2[1], ny / norm, abs_tol=1e-6)
    assert math.isclose(-r2[2], nz / norm, abs_tol=1e-6)
    assert math.isclose(q[0], 0.864, abs_tol=0.01)
    assert math.isclose(q[3], 0.504, abs_tol=0.01)

    # Rear window tilted 60 deg from horizontal: outward normal (0, 0.866, -0.5) -> q = (0.5, 0, 0, 0.866)
    q_rear = glass_normal_quat(math.sqrt(3) / 2, -0.5)
    assert math.isclose(q_rear[0], 0.5, abs_tol=1e-6)
    assert math.isclose(q_rear[3], math.sqrt(3) / 2, abs_tol=1e-6)
    r2_rear = _quat_row2(q_rear)
    assert math.isclose(-r2_rear[1], math.sqrt(3) / 2, abs_tol=1e-6)
    assert math.isclose(-r2_rear[2], -0.5, abs_tol=1e-6)


def test_tail_trail_targets_outermost_and_symmetric_mirror() -> None:
    # Case 1: four rear tail lights (2 per side) + centre 3rd brake light -> outermost pair
    raw = _build_synthetic_upvh(
        [(85, (-0.5, 0.0, -2.0), (0, 0, 0, 1), 0), (85, (0.5, 0.0, -2.0), (0, 0, 0, 1), 0)],
        [
            ((-0.45, 0.2, -2.1), 24),
            ((-0.72, 0.22, -2.08), 24),
            ((0.45, 0.2, -2.1), 24),
            ((0.72, 0.22, -2.08), 24),
            ((0.0, 0.85, -1.6), 2),
        ],
    )
    t = tail_trail_targets(upvh_mod.parse(raw))
    assert t is not None
    pn, pp = t
    assert math.isclose(pn[0], -0.72, abs_tol=1e-5)
    assert math.isclose(pp[0], 0.72, abs_tol=1e-5)

    # Case 2: shared light ID leaves only +x side tail lamp + tiny -0.0005 centre lamp -> mirrors +x
    raw_single = _build_synthetic_upvh(
        [(85, (-0.5, 0.0, -2.0), (0, 0, 0, 1), 0), (85, (0.5, 0.0, -2.0), (0, 0, 0, 1), 0)],
        [((-0.0005, 0.8, -1.5), 24), ((0.64, 0.25, -2.05), 24)],
    )
    t2 = tail_trail_targets(upvh_mod.parse(raw_single))
    assert t2 is not None
    pn2, pp2 = t2
    assert math.isclose(pn2[0], -0.64, abs_tol=1e-5)
    assert math.isclose(pp2[0], 0.64, abs_tol=1e-5)
    assert math.isclose(pn2[1], pp2[1], abs_tol=1e-5)
    assert math.isclose(pn2[2], pp2[2], abs_tol=1e-5)

    # Case 3: single-side wider rear fog lamp must not break symmetric tail pair (Focus ST / Punto Evo)
    raw_fog = _build_synthetic_upvh(
        [(85, (-0.5, 0.0, -2.0), (0, 0, 0, 1), 0), (85, (0.5, 0.0, -2.0), (0, 0, 0, 1), 0)],
        [
            ((-0.667, 0.819, -1.712), 24),
            ((0.667, 0.819, -1.712), 24),
            ((-0.669, 0.056, -2.019), 24),
        ],
    )
    t3 = tail_trail_targets(upvh_mod.parse(raw_fog))
    assert t3 is not None
    pn3, pp3 = t3
    assert math.isclose(pn3[0], -0.667, abs_tol=1e-5)
    assert math.isclose(pn3[1], 0.819, abs_tol=1e-5)
    assert math.isclose(pp3[0], 0.667, abs_tol=1e-5)
    assert math.isclose(pp3[1], 0.819, abs_tol=1e-5)

    # Case 4: LampPlan picks largest-area L/R rear tail lamps, ignoring side markers, fog and centre brake
    fake_lamps = SimpleNamespace(
        lamps={
            ("tail", "L", False, 0): SimpleNamespace(
                front=False, side="L", function="tail", area=0.05, position=(0.543, 0.555, -2.296)
            ),
            ("tail", "L", False, 1): SimpleNamespace(
                front=False, side="L", function="tail", area=0.006, position=(0.877, 0.196, -1.902)
            ),
            ("tail", "R", False, 0): SimpleNamespace(
                front=False, side="R", function="tail", area=0.05, position=(-0.543, 0.555, -2.296)
            ),
            ("tail", "R", False, 1): SimpleNamespace(
                front=False, side="R", function="tail", area=0.006, position=(-0.877, 0.196, -1.902)
            ),
            ("brake", "C", False, 0): SimpleNamespace(
                front=False, side="C", function="brake", area=0.02, position=(0.0, 0.711, -2.308)
            ),
        }
    )
    t4 = tail_trail_targets(upvh_mod.parse(raw_fog), lamps=fake_lamps)
    assert t4 is not None
    pn4, pp4 = t4
    assert math.isclose(pn4[0], -0.543, abs_tol=1e-5)
    assert math.isclose(pn4[2], -2.296, abs_tol=1e-5)
    assert math.isclose(pp4[0], 0.543, abs_tol=1e-5)
    assert math.isclose(pp4[2], -2.296, abs_tol=1e-5)


def test_patch_markers_relocates_glass_coupling_and_trails_leaving_unread_intact() -> None:
    import dsfforza.convert.damage.markers as markers_mod

    # Build a UPVH containing active (63, 64, 65, 67, 46, 85x2) + unread (69, 92) + attachment kind 1 (86)
    raw = _build_synthetic_upvh(
        [
            (63, (0.0, 0.5, 0.7), (0.86, 0.0, 0.0, 0.51), None),
            (64, (0.0, 0.5, -1.5), (0.5, 0.0, 0.0, 0.866), None),
            (65, (0.8, 0.3, 0.2), (0.0, 0.0, 0.0, 1.0), None),
            (67, (-0.8, 0.3, 0.2), (0.0, 0.0, 0.0, 1.0), None),
            (46, (0.0, -0.4, 2.0), (0.0, 0.0, 0.0, 1.0), None),
            (85, (-0.55, 0.1, -2.3), (0.0, 0.0, 0.0, 1.0), 0),
            (85, (0.55, 0.1, -2.3), (0.0, 0.0, 0.0, 1.0), 0),
            (86, (-0.6, 0.7, -0.8), (0.0, 0.0, 0.0, 1.0), 1),
            (69, (-0.6, 0.0, 1.8), (0.0, 1.0, 0.0, 0.0), None),
            (92, (0.0, 0.8, -0.2), (0.0, 0.0, 0.0, 1.0), None),
        ],
        [
            ((-0.78, 0.33, -1.92), 24),
            ((0.78, 0.33, -1.92), 24),
        ],
    )

    # Glass quads in DSF coords (before place dy=+0.1, dz=-0.1)
    # Windscreen sloped at 45 deg (outward normal (0, 1/sqrt2, 1/sqrt2))
    glass_f = _fake_section(
        "glassF",
        [
            [(-0.6, 0.4, 0.8), (0.6, 0.4, 0.8), (0.6, 0.8, 0.4)],
            [(-0.6, 0.4, 0.8), (0.6, 0.8, 0.4), (-0.6, 0.8, 0.4)],
        ],
    )
    # Rear window vertical-ish sloped at 45 deg rear (outward normal (0, 1/sqrt2, -1/sqrt2))
    glass_r = _fake_section(
        "lexanR",
        [
            [(-0.5, 0.8, -0.8), (0.5, 0.8, -0.8), (0.5, 0.4, -1.2)],
            [(-0.5, 0.8, -0.8), (0.5, 0.4, -1.2), (-0.5, 0.4, -1.2)],
        ],
    )
    glass_lf = _fake_section("glassLF", [[(0.7, 0.2, 0.1), (0.7, 0.5, 0.1), (0.7, 0.5, -0.5)]])
    glass_rf = _fake_section("glassRF", [[(-0.7, 0.2, 0.1), (-0.7, 0.5, 0.1), (-0.7, 0.5, -0.5)]])

    car = SimpleNamespace(body=[glass_f, glass_r, glass_lf, glass_rf])
    place = SimpleNamespace(dy=0.1, dz=-0.1)
    hb = Box((-0.9, -0.4, 1.8), (0.9, 0.1, 2.2))
    fb = Box((-0.85, -0.3, 1.5), (0.85, 0.2, 1.9))

    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        patched, rep = patch_markers(raw, car, place, bumper_boxes=(hb, fb))
    h = upvh_mod.parse(patched)
    poses = h.table("markers")
    atts = h.table("attachments")
    by_role = {r.role: [] for r in h.records if r.type == 3}
    for r in h.records:
        if r.type == 3:
            by_role[r.role].append((r, struct.unpack("<8f", poses[r.marker])))

    # Role 63 windscreen: centroid y=(0.6+0.1)=0.7, z=(0.6-0.1)=0.5; outward normal (0, 1/sqrt2, 1/sqrt2)
    _, p63 = by_role[63][0]
    assert math.isclose(p63[0], 0.0, abs_tol=1e-5)
    assert math.isclose(p63[1], 0.7, abs_tol=1e-5)
    assert math.isclose(p63[2], 0.5, abs_tol=1e-5)
    r2_63 = _quat_row2(p63[4:8])
    assert math.isclose(-r2_63[1], math.sqrt(0.5), abs_tol=1e-5)
    assert math.isclose(-r2_63[2], math.sqrt(0.5), abs_tol=1e-5)

    # Role 64 rear window (via lexanR normalization): centroid y=(0.6+0.1)=0.7, z=(-1.0-0.1)=-1.1
    _, p64 = by_role[64][0]
    assert math.isclose(p64[0], 0.0, abs_tol=1e-5)
    assert math.isclose(p64[1], 0.7, abs_tol=1e-5)
    assert math.isclose(p64[2], -1.1, abs_tol=1e-5)
    r2_64 = _quat_row2(p64[4:8])
    assert math.isclose(-r2_64[1], math.sqrt(0.5), abs_tol=1e-5)
    assert math.isclose(-r2_64[2], -math.sqrt(0.5), abs_tol=1e-5)

    # Role 65 (+x) and 67 (-x) front door windows
    _, p65 = by_role[65][0]
    _, p67 = by_role[67][0]
    assert math.isclose(p65[0], 0.7, abs_tol=1e-5)
    assert math.isclose(p67[0], -0.7, abs_tol=1e-5)
    assert math.isclose(p65[1], 0.5, abs_tol=1e-5)

    # Role 46 front bumper box-mapped: old (0, -0.4, 2.0) -> (0, -0.3, 1.7)
    _, p46 = by_role[46][0]
    assert math.isclose(p46[0], 0.0, abs_tol=1e-5)
    assert math.isclose(p46[1], -0.3, abs_tol=1e-5)
    assert math.isclose(p46[2], 1.7, abs_tol=1e-5)

    # Role 85: BOTH marker and attachment updated identically, UID and kind byte +0x18 preserved!
    for r, m_pose in by_role[85]:
        att_row = atts[r.attachment]
        ax, ay, az, aw = struct.unpack_from("<4f", att_row, 0)
        assert (ax, ay, az) == m_pose[:3]
        assert abs(abs(ax) - 0.78) < 1e-5
        assert math.isclose(ay, 0.33, abs_tol=1e-5)
        assert math.isclose(az, -1.92, abs_tol=1e-5)
        assert aw == 1.0
        assert struct.unpack_from("<Q", att_row, 0x10)[0] == 0x2D123456789ABCDE
        assert att_row[0x18] == 0

    # Role 86, 69, 92 completely untouched (byte-for-byte)
    orig_h = upvh_mod.parse(raw)
    orig_poses = orig_h.table("markers")
    orig_atts = orig_h.table("attachments")
    r86, _ = by_role[86][0]
    assert poses[r86.marker] == orig_poses[r86.marker]
    assert atts[r86.attachment] == orig_atts[r86.attachment]
    assert atts[r86.attachment][0x18] == 1
    assert poses[by_role[69][0][0].marker] == orig_poses[by_role[69][0][0].marker]
    assert poses[by_role[92][0][0].marker] == orig_poses[by_role[92][0][0].marker]
    assert len(rep) == 7


def _wheel_body_bytes(x: float, y: float, z: float) -> bytes:
    """Identity-rotation UPVH body row (0xB0 bytes) centred at car-space (x, y, z)."""
    raw = bytearray(0xB0)
    struct.pack_into("<16f", raw, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -x, -y, -z, 1)
    return bytes(raw)


def _with_vanilla_marker_trailer(rec: upvh_mod.Record, trailer: bytes) -> upvh_mod.Record:
    """Stamp vanilla marker exporter fields (+0x2C = 3, +0x44:0x50 = trailer) onto a record."""
    from dataclasses import replace

    raw = bytearray(rec.raw)
    struct.pack_into("<H", raw, 0x2C, 3)
    raw[0x44:] = trailer
    return replace(rec, raw=bytes(raw))


def _build_tree_upvh(
    *,
    with_role81: bool = True,
    with_markers: bool = True,
    marker_trailer: bytes = b"\x01\x00\x00\x00\x04\x00\x00\x00\x10\xd8\x18\x00",
    role81_pos: tuple[float, float, float] = (0.0, 0.4, 1.5),
    front_z: float = 1.3,
    rear_z: float = -1.3,
) -> bytes:
    """Build a valid Tree-decodable UPVH with wheels before chassis (matching vanilla
    161/185/186/242/244 where chassis is root's last child) and optional role 81."""
    root = Node(make_record(4, 0))
    for role, (wx, wz) in ((27, (0.8, front_z)), (28, (-0.8, front_z)), (29, (0.8, rear_z)), (30, (-0.8, rear_z))):
        w = Node(make_record(2, role, uid=bytes([role]) * 8), {"bodies": _wheel_body_bytes(wx, 0.0, wz)})
        root.children.append(w)
    chassis = Node(make_record(1, 38, uid=b"\x01" * 8, slot=0, model=0), {"bodies": _wheel_body_bytes(0, 0, 0)})
    if with_markers:
        seat = Node(
            _with_vanilla_marker_trailer(make_record(3, 10), marker_trailer),
            {"markers": struct.pack("<8f", 0.35, 0.3, -0.2, 1.0, 0.0, 0.0, 0.0, 1.0)},
        )
        steer = Node(
            _with_vanilla_marker_trailer(make_record(3, 47), marker_trailer),
            {"markers": struct.pack("<8f", 0.35, 0.5, 0.2, 1.0, 0.0, 0.0, 0.0, 1.0)},
        )
        chassis.children.extend([seat, steer])
    if with_role81:
        eng = Node(
            _with_vanilla_marker_trailer(make_record(3, 81), marker_trailer),
            {"markers": struct.pack("<8f", *role81_pos, 1.0, 0.0, 0.0, 0.0, 1.0)},
        )
        chassis.children.append(eng)
    root.children.append(chassis)
    return Tree(make_header(b"\x02" * 8), root).encode(derive_flags=True)


def test_engine_marker_front_mid_rear_and_fallbacks() -> None:
    import dsfforza.convert.damage.markers as markers_mod

    raw_mid_donor = _build_tree_upvh(with_role81=True, role81_pos=(0.0, 0.3, -1.2), front_z=1.35, rear_z=-1.35)
    raw_front_donor = _build_tree_upvh(with_role81=True, role81_pos=(0.0, 0.3, 1.5), front_z=1.30, rear_z=-1.30)
    place = SimpleNamespace(dy=0.1, dz=-0.05)

    # 1. Front-engine with hood* on mid-engine donor -> hood box centre (x=0, y=0.6+0.1, z=1.5-0.05)
    hood = _fake_section("hooda", [[(-0.7, 0.5, 0.9), (0.7, 0.5, 0.9), (0.0, 0.7, 2.1)]], material="body")
    body = _fake_section("body", [[(-0.9, 0.0, -2.1), (0.9, 0.0, -2.1), (0.0, 1.1, 2.2)]], material="body")
    car_front = SimpleNamespace(body=[body, hood])
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        patched, rep = patch_markers(raw_mid_donor, car_front, place, engine="front")
    h = upvh_mod.parse(patched)
    r81 = next(r for r in h.records if r.type == 3 and r.role == 81)
    p81 = struct.unpack_from("<3f", h.table("markers")[r81.marker], 0)
    assert math.isclose(p81[0], 0.0, abs_tol=1e-5)
    assert math.isclose(p81[1], 0.7, abs_tol=1e-5)
    assert math.isclose(p81[2], 1.45, abs_tol=1e-5)
    assert rep[f"role 81 (rec {r81.index})"]["engine"] == "front"

    # 2. Front-engine WITHOUT hood* -> midpoint(glassF.hi.z, body.hi.z) at glassF.lo.y
    glass_f = _fake_section("glassF", [[(-0.6, 0.8, 0.4), (0.6, 0.8, 1.0), (0.0, 1.2, 0.4)]], material="glass")
    car_no_hood = SimpleNamespace(body=[body, glass_f])
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        t_no_hood = engine_marker_target(car_no_hood, place, upvh_mod.parse(raw_mid_donor), "front")
    assert t_no_hood is not None
    # glassF.lo.y = 0.8 + 0.1 = 0.9; glassF.hi.z = 1.0 - 0.05 = 0.95; body.hi.z = 2.2 - 0.05 = 2.15 -> mid = 1.55
    assert math.isclose(t_no_hood[1], 0.9, abs_tol=1e-5)
    assert math.isclose(t_no_hood[2], 1.55, abs_tol=1e-5)

    # 3. Mid-engine with engine-cover trunk* reaching ahead of rear axle on front-engine donor
    trunk_eng = _fake_section("trunk", [[(-0.6, 0.6, -1.7), (0.6, 0.6, -1.7), (0.0, 0.8, -0.5)]], material="body")
    car_mid = SimpleNamespace(body=[body, trunk_eng])
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        patched_mid, _ = patch_markers(raw_front_donor, car_mid, place, engine="mid")
    h_mid = upvh_mod.parse(patched_mid)
    r81_mid = next(r for r in h_mid.records if r.type == 3 and r.role == 81)
    p81_mid = struct.unpack_from("<3f", h_mid.table("markers")[r81_mid.marker], 0)
    assert math.isclose(p81_mid[0], 0.0, abs_tol=1e-5)
    assert math.isclose(p81_mid[1], 0.8, abs_tol=1e-5)
    assert math.isclose(p81_mid[2], -1.15, abs_tol=1e-5)

    # 4. Mid-engine whose trunk* is a rear luggage boot strictly behind rear axle (z=-1.30) -> falls back to rear_z
    trunk_boot = _fake_section("trunk", [[(-0.5, 0.5, -2.0), (0.5, 0.5, -2.0), (0.0, 0.7, -1.5)]], material="body")
    car_miura = SimpleNamespace(body=[body, glass_f, trunk_boot])
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        t_miura = engine_marker_target(car_miura, place, upvh_mod.parse(raw_front_donor), "mid")
    assert t_miura is not None
    assert math.isclose(t_miura[1], 0.9, abs_tol=1e-5)
    assert math.isclose(t_miura[2], -1.30, abs_tol=1e-5)

    # 5. Rear-engine WITHOUT trunk* (911/RUF) -> midpoint(rear_z, body.lo.z) ignoring winga
    wing = _fake_section("winga", [[(-0.8, 1.5, -2.6), (0.8, 1.5, -2.6), (0.0, 1.6, -2.4)]], material="body")
    car_rear_911 = SimpleNamespace(body=[body, glass_f, wing])
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        t_rear = engine_marker_target(car_rear_911, place, upvh_mod.parse(raw_front_donor), "rear")
    assert t_rear is not None
    # rear_z = -1.30, body.lo.z = -2.1 - 0.05 = -2.15 -> mid = -1.725 (wing at -2.6 ignored!)
    assert math.isclose(t_rear[1], 0.9, abs_tol=1e-5)
    assert math.isclose(t_rear[2], -1.725, abs_tol=1e-5)

    # 6. engine=None leaves role 81 untouched
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        untouched, rep_none = patch_markers(raw_front_donor, car_mid, place, engine=None)
    assert untouched == raw_front_donor
    assert not any(k.startswith("role 81") for k in rep_none)


def test_engine_marker_inserts_on_anchorless_host_preserving_indices() -> None:
    import dsfforza.convert.damage.markers as markers_mod
    from dsfforza.convert import exhaust_mounts

    trailer = b"\x01\x00\x00\x00\x04\x00\x00\x00\x10\xd8\x18\x00"
    raw = _build_tree_upvh(with_role81=False, marker_trailer=trailer, front_z=1.25, rear_z=-1.25)
    h0 = upvh_mod.parse(raw)

    trunk = _fake_section("trunk", [[(-0.5, 0.5, -2.0), (0.5, 0.5, -2.0), (0.0, 0.7, -1.5)]], material="body")
    body = _fake_section("body", [[(-0.8, 0.0, -2.1), (0.8, 0.0, -2.1), (0.0, 1.1, 2.0)]], material="body")
    car = SimpleNamespace(body=[body, trunk])
    place = SimpleNamespace(dy=0.0, dz=0.0)

    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        patched, rep = patch_markers(raw, car, place, engine="rear")

    # Roundtrips cleanly through Tree.decode, preserves EVERY existing record & table
    # index (wheels + chassis + markers), and keeps the uniform vanilla marker trailer
    # so exhaust_mounts._template(tree) still succeeds on anchorless hosts 161/185/186.
    tree1 = Tree.decode(patched)
    assert exhaust_mounts._template(tree1) is not None
    h1 = upvh_mod.parse(patched)
    assert len(h1.records) == len(h0.records) + 1
    for r0, r1 in zip(h0.records, h1.records[:-1], strict=True):
        assert (r1.index, r1.type, r1.role, r1.marker, r1.body, r1.hinge, r1.slot, r1.model) == (
            r0.index,
            r0.type,
            r0.role,
            r0.marker,
            r0.body,
            r0.hinge,
            r0.slot,
            r0.model,
        )

    r81s = [r for r in h1.records if r.type == 3 and r.role == 81]
    assert len(r81s) == 1
    r81 = r81s[0]
    assert r81.marker == h0.counts["markers"]
    assert struct.unpack_from("<H", r81.raw, 0x2C)[0] == 3
    assert r81.raw[0x44:] == trailer
    px, py, pz, pw, qx, qy, qz, qw = struct.unpack("<8f", h1.table("markers")[r81.marker])
    assert math.isclose(px, 0.0, abs_tol=1e-5)
    assert math.isclose(py, 0.6, abs_tol=1e-5)
    assert math.isclose(pz, -1.75, abs_tol=1e-5)
    assert pw == 1.0
    assert (qx, qy, qz, qw) == (0.0, 0.0, 0.0, 1.0)
    assert rep[f"role 81 (rec {r81.index})"]["inserted"] is True
    assert rep[f"role 81 (rec {r81.index})"]["engine"] == "rear"


def test_engine_marker_sets_marker_subtree_bit_on_markerless_chassis() -> None:
    import dsfforza.convert.damage.markers as markers_mod

    raw = _build_tree_upvh(with_role81=False, with_markers=False, front_z=1.25, rear_z=-1.25)
    h0 = upvh_mod.parse(raw)
    chassis0 = next(r for r in h0.records if r.type == 1 and r.role == 38)
    assert struct.unpack_from("<I", chassis0.raw, 0x0C)[0] == 0

    hood = _fake_section("hooda", [[(-0.7, 0.5, 0.9), (0.7, 0.5, 0.9), (0.0, 0.7, 2.1)]], material="body")
    body = _fake_section("body", [[(-0.8, 0.0, -2.1), (0.8, 0.0, -2.1), (0.0, 1.1, 2.2)]], material="body")
    car = SimpleNamespace(body=[body, hood])
    place = SimpleNamespace(dy=0.0, dz=0.0)

    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        patched, _ = patch_markers(raw, car, place, engine="front")

    h1 = upvh_mod.parse(patched)
    root1 = h1.records[0]
    chassis1 = next(r for r in h1.records if r.type == 1 and r.role == 38)
    r81 = next(r for r in h1.records if r.type == 3 and r.role == 81)
    assert struct.unpack_from("<I", chassis1.raw, 0x0C)[0] & 0x04
    assert struct.unpack_from("<I", root1.raw, 0x0C)[0] & 0x04
    # Verify 0088EFB4 preorder walk reaches the inserted role-81 leaf.
    reached: set[int] = set()
    i = 0
    while i < len(h1.records):
        reached.add(i)
        r = h1.records[i]
        i += 1 if any(r.raw[12:16]) else r.subtree
    assert r81.index in reached


def test_engine_marker_tier1_engine_box_sign_guard_and_identity_quat() -> None:
    import dsfforza.convert.damage.markers as markers_mod

    # Build a donor whose role-81 quaternion is non-identity (like vanilla 62/119/172/300).
    raw = _build_synthetic_upvh(
        [(81, (0.0, 0.2, 1.6), (0.0, 1.0, 0.0, 0.0), None)],
        [],
    )
    body = _fake_section("body", [[(-0.9, 0.0, -2.1), (0.9, 0.0, -2.1), (0.0, 1.1, 2.2)]], material="body")
    hood = _fake_section("hooda", [[(-0.7, 0.5, 0.9), (0.7, 0.5, 0.9), (0.0, 0.7, 2.1)]], material="body")
    # Misplaced front trunk (cz > 0) on a rear-engine car must be ignored by Tier 2 sign guard.
    frunk = _fake_section("trunk", [[(-0.5, 0.4, 1.1), (0.5, 0.4, 1.1), (0.0, 0.6, 1.8)]], material="body")
    glass_f = _fake_section("glassF", [[(-0.6, 0.8, 0.4), (0.6, 0.8, 1.0), (0.0, 1.2, 0.4)]], material="glass")
    car = SimpleNamespace(body=[body, hood, frunk, glass_f])
    place = SimpleNamespace(dy=0.0, dz=0.0)

    # 1. Valid Tier 1 engine_box takes precedence over Tier 2 cover and normalises quat to identity.
    good_mid_box = Box((-0.4, 0.2, -1.3), (0.4, 0.7, -0.7))
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        patched, rep = patch_markers(raw, car, place, engine="mid", engine_box=good_mid_box)
    h1 = upvh_mod.parse(patched)
    r81 = next(r for r in h1.records if r.type == 3 and r.role == 81)
    pose = struct.unpack("<8f", h1.table("markers")[r81.marker])
    assert math.isclose(pose[0], 0.0, abs_tol=1e-5)
    assert math.isclose(pose[1], 0.45, abs_tol=1e-5)
    assert math.isclose(pose[2], -1.0, abs_tol=1e-5)
    assert pose[4:8] == (0.0, 0.0, 0.0, 1.0)
    assert rep[f"role 81 (rec {r81.index})"]["engine"] == "mid"

    # 2. Wrong-sign Tier 1 engine_box (cz < 0 for front) is rejected and falls back to Tier 2 hood*.
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        t_front = engine_marker_target(car, place, None, "front", axles=(-1.3, 1.3), engine_box=good_mid_box)
    assert t_front is not None
    assert math.isclose(t_front[1], 0.6, abs_tol=1e-5)
    assert math.isclose(t_front[2], 1.5, abs_tol=1e-5)

    # 3. Wrong-sign Tier 2 trunk* (cz > 0) on a rear-engined car is rejected -> Tier 3 rear overhang.
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        t_rear = engine_marker_target(car, place, None, "rear", axles=(-1.3, 1.3))
    assert t_rear is not None
    # rear_z=-1.3, body.lo.z=-2.1 -> midpoint -1.7 at glassF.lo.y=0.8
    assert math.isclose(t_rear[1], 0.8, abs_tol=1e-5)
    assert math.isclose(t_rear[2], -1.7, abs_tol=1e-5)


def test_hierarchy_gen_engine_pos_matches_engine_marker_target() -> None:
    import dsfforza.convert.damage.hierarchy_gen as hg
    import dsfforza.convert.damage.markers as markers_mod
    import dsfforza.formats.carbin as carbin_mod

    body = _fake_section("body", [[(-0.9, 0.0, -2.1), (0.9, 0.0, -2.1), (0.0, 1.1, 2.2)]], material="body")
    glass_f = _fake_section("glassF", [[(-0.6, 0.8, 0.4), (0.6, 0.8, 1.0), (0.0, 1.2, 0.4)]], material="glass")
    hood = _fake_section("hooda", [[(-0.7, 0.5, 0.9), (0.7, 0.5, 0.9), (0.0, 0.7, 2.1)]], material="body")
    # Rear luggage boot behind rear axle (-1.3) for mid-engine parity check, and no trunk for 911 check.
    rear_boot = _fake_section("trunk", [[(-0.5, 0.5, -2.0), (0.5, 0.5, -2.0), (0.0, 0.7, -1.5)]], material="body")

    dims = SimpleNamespace(
        radius=0.33,
        tyre_width=0.24,
        track_outer=1.7,
        rear_track_outer=1.7,
        ride_height=0.15,
        mid_z=0.0,
        wheelbase=2.6,
    )
    place = SimpleNamespace(dy=0.0, dz=0.0)
    info = SimpleNamespace(body="coupe", doors=2)

    cases = [
        ("front", [body, glass_f, hood], (0.0, 0.6, 1.5)),
        ("mid", [body, glass_f, rear_boot], (0.0, 0.8, -1.3)),
        ("rear", [body, glass_f], (0.0, 0.8, -1.7)),
    ]
    for placement, sections, expected in cases:
        car = SimpleNamespace(name="TEST_CAR_01", game="FM4", folder=".", body=sections)
        with (
            patch.object(carbin_mod, "pool_arrays", lambda pool: pool.arrays),
            patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays),
            patch.object(hg, "pool_arrays", lambda pool: pool.arrays),
            patch.object(hg, "engine_placement", return_value=placement),
            patch.object(hg, "_detect_doors_and_wings", return_value=({}, {}, np.zeros((0, 3)))),
            patch.object(hg, "_detect_exhausts", return_value=[]),
            patch.object(hg, "_detect_tail_trails", return_value=[]),
            patch.object(hg, "roof_drop", return_value=(0.0, 0.2)),
            patch.object(
                hg,
                "_detect_wheel_geometry",
                return_value=(
                    {27: (0.8, 0.0, 1.3), 28: (-0.8, 0.0, 1.3), 29: (0.8, 0.0, -1.3), 30: (-0.8, 0.0, -1.3)},
                    (0.33, 0.24),
                    (0.33, 0.24),
                    False,
                    1.3,
                    -1.3,
                ),
            ),
        ):
            layout = hg.detect_layout(car, dims, place, gamedb=None, info=info)
            direct = engine_marker_target(car, place, None, placement, axles=(-1.3, 1.3))
        assert layout.engine_pos == direct
        for got, exp in zip(layout.engine_pos, expected, strict=True):
            assert math.isclose(got, exp, abs_tol=1e-5)


def test_engine_marker_shifted_host_midpoint_guard() -> None:
    import dsfforza.convert.damage.markers as markers_mod

    # Shifted host like vanilla 276 (axle_mid = +0.938 m): axles=(-0.4, +2.2) -> mid_z = +0.9.
    axles = (-0.4, 2.2)
    body = _fake_section("body", [[(-0.9, 0.0, -1.2), (0.9, 0.0, -1.2), (0.0, 1.1, 3.0)]], material="body")
    glass_f = _fake_section("glassF", [[(-0.6, 0.8, 1.3), (0.6, 0.8, 1.9), (0.0, 1.2, 1.3)]], material="glass")
    # Mid-engine cover centred at z=+0.2 (behind mid_z=+0.9 even though z > 0.0), reaching ahead of rear_z=-0.4.
    mid_trunk = _fake_section("trunk", [[(-0.5, 0.5, -0.3), (0.5, 0.5, -0.3), (0.0, 0.7, 0.7)]], material="body")
    # Misplaced hood behind mid_z=+0.9 (centre z=+0.4, even though z > 0.0) must be rejected for front-engine.
    bad_hood = _fake_section("hooda", [[(-0.5, 0.5, 0.2), (0.5, 0.5, 0.2), (0.0, 0.7, 0.6)]], material="body")
    place = SimpleNamespace(dy=0.0, dz=0.0)

    car_mid = SimpleNamespace(body=[body, glass_f, mid_trunk])
    mid_box = Box((-0.4, 0.2, -0.1), (0.4, 0.6, 0.5))  # centre z = +0.2 < mid_z (+0.9)
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        # 1. Tier 1 mid engine_box at z=+0.2 (< mid_z=+0.9) is accepted despite z > 0.0.
        t_tier1 = engine_marker_target(car_mid, place, None, "mid", axles=axles, engine_box=mid_box)
        # 2. Tier 2 mid trunk at z=+0.2 (< mid_z=+0.9) is accepted despite z > 0.0.
        t_tier2 = engine_marker_target(car_mid, place, None, "mid", axles=axles)
        # 3. Without axles or UPVH, body_box.centre[2] == +0.9 is used as mid_z.
        t_no_axles = engine_marker_target(car_mid, place, None, "mid", engine_box=mid_box)

    assert t_tier1 is not None and math.isclose(t_tier1[2], 0.2, abs_tol=1e-5)
    assert t_tier2 is not None and math.isclose(t_tier2[2], 0.2, abs_tol=1e-5)
    assert t_no_axles is not None and math.isclose(t_no_axles[2], 0.2, abs_tol=1e-5)

    # 4. Front-engine hood and engine_box behind mid_z=+0.9 (z=+0.4 > 0.0) are both rejected -> Tier 3 fallback.
    car_bad_front = SimpleNamespace(body=[body, glass_f, bad_hood])
    bad_front_box = Box((-0.4, 0.2, 0.2), (0.4, 0.6, 0.6))  # centre z = +0.4 < mid_z (+0.9)
    with patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays):
        t_front = engine_marker_target(car_bad_front, place, None, "front", axles=axles, engine_box=bad_front_box)
    assert t_front is not None
    # Tier 3 front fallback: 0.5 * (glassF.hi.z=1.9 + body.hi.z=3.0) = 2.45 at glassF.lo.y=0.8
    assert math.isclose(t_front[1], 0.8, abs_tol=1e-5)
    assert math.isclose(t_front[2], 2.45, abs_tol=1e-5)


def test_hierarchy_gen_detect_layout_explicit_engine_without_gamedb() -> None:
    import dsfforza.convert.damage.hierarchy_gen as hg
    import dsfforza.convert.damage.markers as markers_mod
    import dsfforza.convert.forza2dsf.car as f2d_car
    import dsfforza.formats.carbin as carbin_mod

    body = _fake_section("body", [[(-0.9, 0.0, -2.1), (0.9, 0.0, -2.1), (0.0, 1.1, 2.2)]], material="body")
    glass_f = _fake_section("glassF", [[(-0.6, 0.8, 0.4), (0.6, 0.8, 1.0), (0.0, 1.2, 0.4)]], material="glass")
    car = SimpleNamespace(name="POR_911GT3RS_16", game="FH4", folder=".", body=[body, glass_f])
    dims = SimpleNamespace(
        radius=0.33,
        tyre_width=0.24,
        track_outer=1.7,
        rear_track_outer=1.7,
        ride_height=0.15,
        mid_z=0.0,
        wheelbase=2.6,
    )
    place = SimpleNamespace(dy=0.0, dz=0.0)
    info = SimpleNamespace(body="coupe", doors=2)

    with (
        patch.object(carbin_mod, "pool_arrays", lambda pool: pool.arrays),
        patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays),
        patch.object(hg, "pool_arrays", lambda pool: pool.arrays),
        patch.object(f2d_car, "cached_gamedb", return_value=None),
        patch.object(hg, "_detect_doors_and_wings", return_value=({}, {}, np.zeros((0, 3)))),
        patch.object(hg, "_detect_exhausts", return_value=[]),
        patch.object(hg, "_detect_tail_trails", return_value=[]),
        patch.object(hg, "roof_drop", return_value=(0.0, 0.2)),
        patch.object(
            hg,
            "_detect_wheel_geometry",
            return_value=(
                {27: (0.8, 0.0, 1.3), 28: (-0.8, 0.0, 1.3), 29: (0.8, 0.0, -1.3), 30: (-0.8, 0.0, -1.3)},
                (0.33, 0.24),
                (0.33, 0.24),
                False,
                1.3,
                -1.3,
            ),
        ),
    ):
        # FH4 --host-free-hierarchy --no-damage path: gamedb=None and no cached gamedb,
        # yet explicit engine="rear" places engine_pos at the rear overhang.
        layout = hg.detect_layout(car, dims, place, gamedb=None, engine="rear", info=info)
        direct = engine_marker_target(car, place, None, "rear", axles=(-1.3, 1.3))
    assert layout.engine_pos == direct
    assert math.isclose(layout.engine_pos[1], 0.8, abs_tol=1e-5)
    assert math.isclose(layout.engine_pos[2], -1.7, abs_tol=1e-5)


def test_damage_options_engine_fallback_for_fh4_path() -> None:
    import sqlite3
    import tempfile
    from pathlib import Path

    import dsfforza.convert.damage.markers as markers_mod
    import dsfforza.convert.damage.plan as plan_mod
    from dsfforza.convert.damage.exposed import engine_placement
    from dsfforza.convert.damage.host_cache import DamageOptions
    from dsfforza.convert.damage.plan import DamagePlan

    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "fh4_gamedb.slt"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE List_EnginePlacement (ID INTEGER, EnginePlacement TEXT)")
        con.execute("CREATE TABLE Data_Car (MediaName TEXT, EnginePlacementID INTEGER)")
        con.executemany("INSERT INTO List_EnginePlacement VALUES (?, ?)", [(1, "Front"), (2, "Mid"), (3, "Rear")])
        con.executemany(
            "INSERT INTO Data_Car VALUES (?, ?)",
            [("MAZ_RX7_97", 1), ("FER_F142_10", 2), ("POR_911GT3RS_16", 3), ("JAG_IPACE_18", 1)],
        )
        con.commit()
        con.close()

        assert engine_placement("MAZ_RX7_97", (db,)) == "front"
        assert engine_placement("FER_F142_10", (db,)) == "mid"
        assert engine_placement("POR_911GT3RS_16", (db,)) == "rear"
        assert engine_placement("JAG_IPACE_18", (db,)) == "front"
        fh4_rear = engine_placement("POR_911GT3RS_16", (db,))

    raw_upvh = _build_tree_upvh(with_role81=True, role81_pos=(0.0, 0.3, 1.5), front_z=1.3, rear_z=-1.3)
    body = _fake_section("body", [[(-0.9, 0.0, -2.1), (0.9, 0.0, -2.1), (0.0, 1.1, 2.2)]], material="body")
    hood = _fake_section("hooda", [[(-0.7, 0.5, 0.9), (0.7, 0.5, 0.9), (0.0, 0.7, 2.1)]], material="body")
    trunk = _fake_section("trunk", [[(-0.5, 0.5, -2.0), (0.5, 0.5, -2.0), (0.0, 0.7, -1.5)]], material="body")
    car = SimpleNamespace(body=[body, hood, trunk])
    place = SimpleNamespace(dy=0.0, dz=0.0)
    seen_box_engines: list[str | None] = []

    def _fake_body_boxes(_body, _place, eng):
        seen_box_engines.append(eng)
        return Box((-0.9, 0.0, -2.1), (0.9, 1.1, 2.2)), None, {}

    def _fake_child(_entry, name):
        return name

    def _fake_payload(_stream, entry):
        return raw_upvh if entry == "UPVH" else b""

    with (
        patch.object(plan_mod, "child", side_effect=_fake_child),
        patch.object(plan_mod, "payload", side_effect=_fake_payload),
        patch.object(plan_mod, "host_panels", return_value={(0, 0): SimpleNamespace(role=38)}),
        patch.object(plan_mod, "host_setup", return_value=(None, None, None)),
        patch.object(plan_mod, "_body_boxes", side_effect=_fake_body_boxes),
        patch.object(markers_mod, "pool_arrays", lambda pool: pool.arrays),
    ):
        # 1. Fallback path (FH4): engine=None uses DamageOptions.engine for role-81 markers,
        # while _body_boxes continues receiving explicit engine=None.
        plan_fb = DamagePlan(
            None,
            "FULL",
            "EXT",
            car,
            place,
            opts=DamageOptions(hull=True, engine=fh4_rear),
            engine=None,
        )
        assert plan_fb.engine == "rear"
        rep_fb: dict = {}
        patched_fb = plan_fb._patch_markers(raw_upvh, rep_fb)

        # 2. Precedence path: explicit engine="front" wins over DamageOptions(engine="rear").
        plan_exp = DamagePlan(
            None,
            "FULL",
            "EXT",
            car,
            place,
            opts=DamageOptions(hull=True, engine=fh4_rear),
            engine="front",
        )
        assert plan_exp.engine == "front"
        rep_exp: dict = {}
        patched_exp = plan_exp._patch_markers(raw_upvh, rep_exp)

    assert seen_box_engines == [None, "front"]

    h_fb = upvh_mod.parse(patched_fb)
    r81_fb = next(r for r in h_fb.records if r.type == 3 and r.role == 81)
    p81_fb = struct.unpack_from("<3f", h_fb.table("markers")[r81_fb.marker], 0)
    assert math.isclose(p81_fb[2], -1.75, abs_tol=1e-5)
    assert rep_fb["markers"][f"role 81 (rec {r81_fb.index})"]["engine"] == "rear"

    h_exp = upvh_mod.parse(patched_exp)
    r81_exp = next(r for r in h_exp.records if r.type == 3 and r.role == 81)
    p81_exp = struct.unpack_from("<3f", h_exp.table("markers")[r81_exp.marker], 0)
    assert math.isclose(p81_exp[2], 1.5, abs_tol=1e-5)
    assert rep_exp["markers"][f"role 81 (rec {r81_exp.index})"]["engine"] == "front"
