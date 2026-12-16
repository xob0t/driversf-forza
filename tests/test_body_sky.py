"""Body sky visibility bake, independent of any game files (issue #597)."""

from __future__ import annotations

import math
import os
import unittest
from unittest import mock

import numpy as np

from dsfforza import _accel
from dsfforza.convert.forza2dsf import vertices as v
from dsfforza.formats import carbin


def _quad(y: float = 1.0, *, face_down: bool = True) -> np.ndarray:
    """Horizontal 2x2 square at height `y` (CCW when viewed from below if `face_down`)."""
    c = np.array([[-1.0, y, -1.0], [1.0, y, -1.0], [1.0, y, 1.0], [-1.0, y, 1.0]])
    if face_down:
        return c[[[0, 1, 2], [0, 2, 3]]]
    return c[[[0, 2, 1], [0, 3, 2]]]


def test_open_cosine_hemisphere_matches_analytic_sky():
    """With no occluders, cosine-weighted sky visibility reproduces (1 + n_y) / 2."""
    hemi = v._body_hemisphere(1 << 16)
    for ny in np.linspace(-1.0, 1.0, 9):
        nx = math.sqrt(max(0.0, 1.0 - ny * ny))
        y = ny * hemi[:, 2] + nx * hemi[:, 0]
        assert abs(float(np.mean(y > 0.0)) - (1.0 + ny) / 2.0) < 0.001

    pts = [[0.0, 0.0, 0.0]] * 3
    nrm = [[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, -1.0, 0.0]]
    up, side, down = v.body_sky(pts, nrm, [])
    assert up == 1.0
    assert abs(side - 0.5) <= 1.0 / v.BODY_SKY_RAYS
    assert down == 0.0


def test_single_sided_occlusion_and_ground_plane():
    """Front-facing overhead geometry blocks sky; backfaces and sub-horizon geometry do not."""
    pts = [[0.0, 0.0, 0.0]]
    nrm = [[0.0, 1.0, 0.0]]
    # Overhead roof facing down (-y): front-face hits rays travelling +y.
    (blocked,) = v.body_sky(pts, nrm, _quad(0.5, face_down=True))
    assert blocked < 0.25
    # Same roof facing up (+y): back-face does not block rays from below.
    (backface,) = v.body_sky(pts, nrm, _quad(0.5, face_down=False))
    assert backface == 1.0
    # Sheet below the vertex cannot occlude upward sky rays.
    (below,) = v.body_sky(pts, nrm, _quad(-0.5, face_down=True))
    assert below == 1.0
    # Downward-facing normal hits the infinite ground plane -> 0 regardless of occluders.
    (under,) = v.body_sky(pts, [[0.0, -1.0, 0.0]], [])
    assert under == 0.0


def test_body_sky_native_parity():
    """Native dsff_body_sky matches pure-NumPy _body_sky_py bit-for-bit."""
    if not hasattr(_accel.load(), "dsff_body_sky"):
        raise unittest.SkipTest("body sky accelerator not built")
    rng = np.random.default_rng(597)
    pts = rng.uniform(-1.0, 1.0, (96, 3))
    nrm = rng.normal(size=pts.shape)
    tris = rng.uniform(-1.2, 1.2, (80, 3, 3))
    with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
        ref = v.body_sky(pts, nrm, tris)
    assert v.body_sky(pts, nrm, tris) == ref


def test_nonfinite_triangles_and_normals_handled_consistently():
    """Non-finite occluder triangles are ignored and degenerate normals yield 0 in both paths."""
    valid = _quad(0.25, face_down=True)
    bad = valid.copy()
    bad[0, 0, 1] = float("nan")
    mixed = np.concatenate((valid, bad))
    pts = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [float("nan"), 0.0, 0.0]]
    nrm = [[0.0, 1.0, 0.0], [0.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
        ref = v.body_sky(pts, nrm, valid)
        got_py = v.body_sky(pts, nrm, mixed)
    assert got_py == ref
    assert got_py[0] < 0.2 and got_py[1] == 0.0 and got_py[2] == 0.0
    if hasattr(_accel.load(), "dsff_body_sky"):
        assert v.body_sky(pts, nrm, mixed) == ref


def test_body_skies_excludes_glass_occluders_and_ignores_garbage_ao():
    """Glass does not occlude the body, and pools with constant 0/255 AO bake identically."""

    def make_section(name: str, material: str, pts, nrm, extra: bytes) -> carbin.Section:
        verts = [
            carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), tuple(n), extra) for p, n in zip(pts, nrm, strict=True)
        ]
        sub = carbin.SubSection(material, 1, 4, (0.0,) * 8, [0, 1, 2, 0, 2, 3])
        z = (0.0, 0.0, 0.0)
        return carbin.Section(name, z, z, z, verts, [], [sub])

    floor_pts = [(-0.5, 0.0, -0.5), (0.5, 0.0, 0.5), (0.5, 0.0, -0.5), (-0.5, 0.0, 0.5)]
    floor_nrm = [(0.0, 1.0, 0.0)] * 4
    # Roof above floor, facing down (-y): CCW from below is (-1,-1)->(1,-1)->(1,1)->(-1,1)
    roof_pts = [(-1.0, 0.4, -1.0), (1.0, 0.4, -1.0), (1.0, 0.4, 1.0), (-1.0, 0.4, 1.0)]
    roof_nrm = [(0.0, -1.0, 0.0)] * 4

    floor_zero_ao = make_section("floor", "body", floor_pts, floor_nrm, b"\x00\x00\x00\x00")
    floor_ff_ao = make_section("floor", "body", floor_pts, floor_nrm, b"\xff\xff\xff\xff")
    glass_roof = make_section("glassT", "window", roof_pts, roof_nrm, b"\x00\x00\x00\x00")
    lens_roof = make_section("headlightL", "detail_glass_clear", roof_pts, roof_nrm, b"\x00\x00\x00\x00")
    opaque_roof = make_section("body", "body", roof_pts, roof_nrm, b"\x69\x00\x00\x00")

    v._body_sky_cache.clear()
    sk_glass_0 = v.body_skies([floor_zero_ao, glass_roof], 1)
    sk_glass_ff = v.body_skies([floor_ff_ao, glass_roof], 1)
    sk_lens = v.body_skies([floor_zero_ao, lens_roof], 1)
    sk_opaque = v.body_skies([floor_zero_ao, opaque_roof], 1)

    # Glass and transparent lamp lenses cast no occlusion: floor vertices see full sky (1.0).
    np.testing.assert_allclose(sk_glass_0[id(floor_zero_ao.lod_vertices)], 1.0)
    np.testing.assert_allclose(sk_glass_ff[id(floor_ff_ao.lod_vertices)], 1.0)
    np.testing.assert_allclose(sk_lens[id(floor_zero_ao.lod_vertices)], 1.0)
    # Opaque roof blocks overhead sky on the floor.
    assert float(np.mean(sk_opaque[id(floor_zero_ao.lod_vertices)])) < 0.7


def test_vertex_sky_fallback_uses_derived_scale():
    """Standalone vertex_sky fallback uses open scale 1 ((1 + n_y)/2) and default AO 1.0."""
    # Pool with constant 0 AO (like FM4 glass) -> DEFAULT_AO = 1.0 -> (1 + n_y) / 2.
    pool = [
        carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), b"\x00\x00\x00\x00") for _ in range(4)
    ]
    assert v.SKY_FLOOR == 0.0 and v.SKY_RANGE == 1.0 and v.DEFAULT_AO == 1.0
    assert v.vertex_sky(pool[0], pool, (0.0, 1.0, 0.0)) == 1.0
    assert v.vertex_sky(pool[0], pool, (1.0, 0.0, 0.0)) == 0.5
    assert v.vertex_sky(pool[0], pool, (0.0, -1.0, 0.0)) == 0.0
