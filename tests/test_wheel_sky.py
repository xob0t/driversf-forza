"""The wheel sky integral, independent of any game files (issue #525)."""

import math
import os
import unittest
from unittest import mock

import numpy as np

from dsfforza import _accel
from dsfforza.convert.dsf_common import Placement
from dsfforza.convert.forza2dsf import wheels as w
from dsfforza.formats import carbin


def _roof(height=1.0):
    corners = np.array([[-1, height, -1], [1, height, -1], [1, height, 1], [-1, height, 1]])
    return corners[[[0, 1, 2], [0, 2, 3]]]


def test_cosine_hemisphere_sky():
    # Project the actual cosine sampler onto the world-up axis for several inclinations.
    rays = w._hemisphere(1 << 16)
    for up in np.linspace(-1, 1, 9):
        y = up * rays[:, 2] + math.sqrt(1 - up**2) * rays[:, 0]
        assert abs(np.mean(y > 0) - (1 + up) / 2) < 0.001
    assert w.wheel_sky([[0, 0, 0]], [[1, 0, 0]], [], arches=(np.empty((0, 3, 3)),)) == [0.5]


def test_exact_turn_and_overlapping_triangles():
    # From the hub, |z| <= 1 at y = 1 spans exactly +/-45 degrees.
    # The reversed duplicate must not count twice. The lower sheet cannot shade the sky.
    rays = np.array([[0, 0, 0, 0, 1.0], [2, 0, 0, 0, 1.0]])
    body = np.concatenate((_roof(), _roof()[:, ::-1], _roof(-1)))
    np.testing.assert_allclose(w._blocked_turn(rays, body), [math.pi / 2, 0], atol=1e-14)
    # A very narrow opening between two halves tests continuous angles.
    gap = 1e-5
    half = _roof()
    half[:, :, 2] = np.where(half[:, :, 2] < 0, gap, 1)
    halves = np.concatenate((half, half * [1, 1, -1]))
    np.testing.assert_allclose(w._blocked_turn(rays, halves), [math.pi / 2 - 2 * math.atan(gap), 0], atol=1e-14, rtol=0)


def test_shared_part_averages_each_hub():
    pts = [[0, 0.2, 0], [0.1, 0, 0.05]]
    nrm = [[0, 1, 0], [1, 0, 0]]
    open_sky = np.array(w.wheel_sky(pts, nrm, []))
    front = np.array(w.wheel_sky(pts, nrm, [], arches=(_roof(0.25), _roof(0.4))))
    assert np.all((front > 0) & (front < open_sky))
    both = w.wheel_sky(pts, nrm, [], arches=(_roof(0.25), _roof(0.4), _roof(-1), _roof(-1)))
    np.testing.assert_allclose(both, (front + open_sky) / 2, atol=1e-4)
    arches = w.wheel_arches([], Placement(1, 2), (0.8, 1.5, 3), (0.75, 1.25, 0))
    assert arches["front"].hubs == (((-0.8, 0.5, -1), -1), ((0.8, 0.5, -1), 1))
    assert arches["rear"].hubs == (((-0.75, 0.25, 2), -1), ((0.75, 0.25, 2), 1))
    assert arches["both"].hubs == arches["front"].hubs + arches["rear"].hubs


def test_rotating_origin_against_direct_intersections():
    # Independent dense midpoint quadrature. Intersect each rotated ray with
    # the horizontal plane, then test the finite rectangle at the hit point.
    theta = np.pi * ((np.arange(65536) + 0.5) / 65536 - 0.5)
    c, s = np.cos(theta), np.sin(theta)
    rng = np.random.default_rng(525)
    rays = rng.uniform(-0.6, 0.6, (24, 5))
    rays[:, 3:] = np.abs(rays[:, 3:])
    sampled = []
    for x, y, z, dx, dy in rays:
        t = (0.35 - y * c + z * s) / (dy * c)
        hit = (t >= 0) & (np.abs(x + t * dx) <= 1) & (np.abs((y + t * dy) * s + z * c) <= 1)
        sampled.append(np.pi * hit.mean())
    with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
        np.testing.assert_allclose(w._blocked_turn(rays, _roof(0.35)), sampled, atol=3 * np.pi / len(theta))


def test_wheel_turn_native_parity():
    if not hasattr(_accel.load(), "dsff_wheel_turn"):
        raise unittest.SkipTest("wheel turn accelerator not built")
    rng = np.random.default_rng(525)
    pts = rng.uniform(-0.15, 0.15, (128, 3))
    normals = rng.normal(size=pts.shape)
    body = rng.uniform(-0.4, 0.4, (31, 3, 3))
    wheel = pts[:30].reshape(-1, 3, 3)
    with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
        reference = w.wheel_sky(pts, normals, wheel, arches=(body,))
    assert w.wheel_sky(pts, normals, wheel, arches=(body,)) == reference


def test_equal_fits_do_not_share_different_arch_bakes():
    def section(material, points):
        zero = (0.0, 0.0, 0.0)
        verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (-1.0, 0.0, 0.0)) for p in points]
        sub = carbin.SubSection(material, 1, 4, (0.0,) * 8, [0, 1, 2])
        return carbin.Section(material, zero, zero, zero, verts, [], [sub])

    # One overhanging fender, only at the +x DSF front wheel.
    rim = section("rim", [(0, 0, 0), (0, 0.1, 0), (0, 0, 0.1)])
    body = section("body", [(-0.8, 0.2, -1), (-1.2, 0.2, -1), (-0.8, 0.2, -1.4)])
    hubs = (Placement(0, 0), (0.8, 0, 1), (0.8, 0, -1))
    arches = w.wheel_arches([body], *hubs)
    left, right = arches["front"].frames()
    np.testing.assert_allclose(left[0, 2], [0, 0.2, 0.4])
    np.testing.assert_allclose(right[0, 2], [-1.6, 0.2, -0.4])
    front = w.wheel_skies([rim], 1, arches=arches["front"])
    rear = w.wheel_skies([rim], 1, arches=arches["rear"])
    assert min(front.values()) < min(rear.values()) == 0.5
    assert w.wheel_skies([rim], 1, arches=w.wheel_arches([body], *hubs)["front"]) is front
    assert w.wheel_skies([rim], 1, arches=w.wheel_arches([], *hubs)["front"]) == rear


def test_tangency_double_root_does_not_block_interval():
    """A single grazing tangency at an interval midpoint must block 0 radians, not pi,
    in both pure-NumPy and native _accel paths."""
    import contextlib

    s = 1.0 / math.sqrt(2.0)
    rays = np.array([[0.0, 0.0, 0.0, s, s]])
    tri = np.array([[[1.0, 1.0, -2.0], [1.0, 1.0, 2.0], [1.0, 2.0, 0.0]]])
    hemi = w._hemisphere(w.WHEEL_AO_RAYS)
    r_max = float(np.max(np.hypot(hemi[:, 0], hemi[:, 1]) / hemi[:, 2]))
    tri_tangent = np.array([[[1.0, r_max, -2.0], [1.0, r_max, 2.0], [1.0, r_max + 1.0, 0.0]]])
    backends = [False, True] if hasattr(_accel.load(), "dsff_wheel_turn") else [False]
    for use_accel in backends:
        ctx = contextlib.nullcontext() if use_accel else mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1")
        with ctx:
            np.testing.assert_allclose(w._blocked_turn(rays, tri), [0.0], atol=1e-14)
            assert w.wheel_sky([[0.0, 0.0, 0.0]], [[1.0, 0.0, 0.0]], [], arches=(tri_tangent,)) == [0.5]


def test_nonfinite_body_triangles_filtered_consistently():
    """Malformed body triangles with NaN coordinates must be dropped before building the
    arch bounds tree so Python and native paths agree and sibling geometry stays active."""
    valid = _roof(0.25)
    bad = valid.copy()
    bad[0, 0, 1] = float("nan")
    mixed = np.concatenate((valid, bad))
    with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
        ref = w.wheel_sky([[0.0, 0.0, 0.0]], [[1.0, 0.0, 0.0]], [], arches=(valid,))
        got_py = w.wheel_sky([[0.0, 0.0, 0.0]], [[1.0, 0.0, 0.0]], [], arches=(mixed,))
    assert got_py == ref and got_py[0] < 0.5
    if hasattr(_accel.load(), "dsff_wheel_turn"):
        assert w.wheel_sky([[0.0, 0.0, 0.0]], [[1.0, 0.0, 0.0]], [], arches=(mixed,)) == ref
