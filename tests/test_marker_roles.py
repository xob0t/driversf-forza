"""Tests for derived active UPVH marker and light-trail attachment placement (#394)."""

from __future__ import annotations

import math
import struct
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.markers import (
    glass_normal_quat,
    patch_markers,
    tail_trail_targets,
)
from dsfforza.formats import upvh as upvh_mod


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
