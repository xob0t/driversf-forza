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


def _slab(y: float = 1.0, thickness: float = 0.05) -> np.ndarray:
    """Horizontal solid slab spanning `[y, y + thickness]` (front face down at `y`, back face up at `y + thickness`)."""
    return np.concatenate((_quad(y, face_down=True), _quad(y + thickness, face_down=False)))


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


def test_solid_entry_before_exit_and_ground_plane():
    """Real solids ([F, B] with t_F < t_B) block sky; lone front/back sheets, [B, F], and ground behave geometrically."""
    pts = [[0.0, 0.0, 0.0]]
    nrm = [[0.0, 1.0, 0.0]]
    # Real overhead solid slab (downward underside at y=0.5, upward topside at y=0.55): blocks sky.
    (blocked,) = v.body_sky(pts, nrm, _slab(0.5))
    assert blocked < 0.25
    # Lone downward-facing sheet (no exit face behind it, e.g. poking underside liner): does not block.
    (lone_front,) = v.body_sky(pts, nrm, _quad(0.5, face_down=True))
    assert lone_front == 1.0
    # Lone upward-facing sheet (back-face only, e.g. floating outward decal): does not block.
    (lone_back,) = v.body_sky(pts, nrm, _quad(0.5, face_down=False))
    assert lone_back == 1.0
    # Reversed [B, F] pair (exit face at y=0.5 before entry face at y=0.55): does not block.
    reversed_bf = np.concatenate((_quad(0.5, face_down=False), _quad(0.55, face_down=True)))
    (rev_open,) = v.body_sky(pts, nrm, reversed_bf)
    assert rev_open == 1.0
    # Solid slab below the vertex cannot occlude upward sky rays.
    (below,) = v.body_sky(pts, nrm, _slab(-0.5))
    assert below == 1.0
    # Downward-facing normal hits the infinite ground plane -> 0 regardless of occluders.
    (under,) = v.body_sky(pts, [[0.0, -1.0, 0.0]], [])
    assert under == 0.0


def test_poking_underside_liner_on_curved_panel_does_not_crush_ao():
    """#895: a coarse inward-facing underside liner bulging 0.5 mm outside a curved outer skin
    must not crush outer-skin sky visibility, while a real solid occluder above still blocks."""
    # Curved outer hood vertex at y=0.0 facing +y; coarse underside liner bulges to y=+0.0005 facing -y.
    pts = [[0.0, 0.0, 0.0]]
    nrm = [[0.0, 1.0, 0.0]]
    outer_skin = _quad(0.0, face_down=False)
    poking_liner = _quad(0.0005, face_down=True)
    # Without any real solid above: outer skin sees full open sky despite the poking underside liner.
    (open_with_liner,) = v.body_sky(pts, nrm, np.concatenate((outer_skin, poking_liner)))
    assert open_with_liner == 1.0
    # Even if a grazing outward sheet sits at y=0.0002 below the poking liner ([B, F]), still open.
    grazing_outer = _quad(0.0002, face_down=False)
    (open_bf,) = v.body_sky(pts, nrm, np.concatenate((grazing_outer, poking_liner)))
    assert open_bf == 1.0
    # With a real overhead solid slab above the poking liner ([F_liner, F_solid, B_solid]): still blocked.
    (blocked_with_solid,) = v.body_sky(pts, nrm, np.concatenate((outer_skin, poking_liner, _slab(0.3))))
    assert blocked_with_solid < 0.15
    # Verify exact native vs Python parity on all three scenes.
    if _accel.load() is not None:
        for tris in (
            np.concatenate((outer_skin, poking_liner)),
            np.concatenate((grazing_outer, poking_liner)),
            np.concatenate((outer_skin, poking_liner, _slab(0.3))),
        ):
            with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
                py_res = v.body_sky(pts, nrm, tris)
            assert v.body_sky(pts, nrm, tris) == py_res


def test_body_sky_native_parity():
    """Native dsff_body_sky matches pure-NumPy _body_sky_py bit-for-bit, including on exact edges."""
    lib = _accel.load()
    if lib is None or not hasattr(lib, "dsff_body_sky"):
        if os.environ.get("DSFFORZA_REQUIRE_ACCEL") == "1":
            raise AssertionError("DSFFORZA_REQUIRE_ACCEL=1 but dsff_body_sky is unavailable")
        raise unittest.SkipTest("body sky accelerator not built")
    rng = np.random.default_rng(597)
    pts = rng.uniform(-1.0, 1.0, (96, 3))
    nrm = rng.normal(size=pts.shape)
    tris = rng.uniform(-1.2, 1.2, (80, 3, 3))
    with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
        ref = v.body_sky(pts, nrm, tris)
    assert v.body_sky(pts, nrm, tris) == ref

    # Exact triangle-boundary regression point (must agree bit-for-bit between C++ and NumPy).
    edge_pt = [[0.011650405297665346, -0.10221567416492217, -0.004529686126005999]]
    edge_nrm = [[0.0, 1.0, 0.0]]
    edge_tri = np.concatenate((_quad(0.0, face_down=True)[:1], _quad(0.05, face_down=False)))
    with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
        edge_py = v.body_sky(edge_pt, edge_nrm, edge_tri)
    assert v.body_sky(edge_pt, edge_nrm, edge_tri) == edge_py

    # BVH slab-boundary regression point (distant triangles trigger a native BVH split; both
    # paths must agree bit-for-bit and match the unsplit result).
    bvh_pt = [[0.9990420222238586, -0.009862812094883317, 0.0019415917646145918]]
    bvh_nrm = [[0.0, 1.0, 0.0]]
    bvh_tris = np.concatenate(
        (
            _quad(0.0, face_down=True)[:1],
            _quad(0.05, face_down=False),
            _slab(0.0) + [3, 0, 0],
            _slab(0.0) + [3, 0, 2],
        )
    )
    with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
        bvh_py = v.body_sky(bvh_pt, bvh_nrm, bvh_tris)
    assert v.body_sky(bvh_pt, bvh_nrm, bvh_tris) == bvh_py
    assert v.body_sky(bvh_pt, bvh_nrm, bvh_tris[:3]) == bvh_py


def test_body_sky_axis_parallel_boundary_parity():
    """Axis-parallel rays on a zero-coordinate BVH node boundary match across exact, Python,
    AVX2, and SSE2 (`0.5078125`)."""
    import subprocess
    import sys

    tri = np.concatenate([_slab(0.2 * i, 0.1) for i in range(3)])
    tri[:, :, 0] = (tri[:, :, 0] - 1.0) / 2.0
    u, w, z = v._body_hemisphere(256)[0]
    n = np.array([[-u, z, w]], dtype=np.float64)
    n /= np.linalg.norm(n)
    p = np.array([[0.0, -0.003, 0.0]], dtype=np.float64) - v.BODY_SKY_EPS * n

    # Exact unsplit reference (flat single-leaf BVH cannot suffer node slab pruning).
    want = [0.5078125]
    with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
        got_py = v.body_sky(p, n, tri)
    assert got_py == want, got_py
    if hasattr(_accel.load(), "dsff_body_sky"):
        got_avx2 = v.body_sky(p, n, tri)
        assert got_avx2 == want, got_avx2
        code = (
            "import json, numpy as np\n"
            "from tests.test_body_sky import _slab, v\n"
            "tri = np.concatenate([_slab(0.2 * i, 0.1) for i in range(3)])\n"
            "tri[:, :, 0] = (tri[:, :, 0] - 1.0) / 2.0\n"
            "u, w, z = v._body_hemisphere(256)[0]\n"
            "n = np.array([[-u, z, w]], dtype=np.float64)\n"
            "n /= np.linalg.norm(n)\n"
            "p = np.array([[0.0, -0.003, 0.0]], dtype=np.float64) - v.BODY_SKY_EPS * n\n"
            "print(json.dumps(v.body_sky(p, n, tri)))\n"
        )
        import json

        env = dict(os.environ)
        env["DSFF_ACCEL_NO_AVX2"] = "1"
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
        assert json.loads(proc.stdout.strip()) == want


def test_car_render_sky_occlusion_preserves_near_downward_normals():
    """car_render._sky_occlusion keeps positive hem > 0 (e.g. DSF normal bytes 253..254)
    instead of cutting off at 1e-3, while clamping singular ny = -1.0 to the 0.15 floor."""
    from dsfforza.game import car_render as cr

    # Representable near-downward unit normals (bytes 253, 254 -> hem ~ 0.0039, 0.00025) + exact -1.0
    ny = np.array([-1.0, -0.9999, -0.9995, -0.99607843, -0.99215686, 0.0, 1.0], dtype=np.float32)
    hem = (1.0 + ny.astype(np.float64)) * 0.5
    ao = hem.astype(np.float32)
    occ = cr._sky_occlusion(ao, ny)
    assert abs(float(occ[0]) - 0.15) < 1e-6  # singular ny == -1.0 keeps floor
    for idx in range(1, len(ny)):
        assert abs(float(occ[idx]) - 1.0) < 1e-4, (idx, ny[idx], occ[idx])


def test_close_separate_occluder_2mm_not_skipped():
    """A distinct solid occluder 2 mm above the receiver blocks sky (BODY_SKY_EPS = 0.1 mm)."""
    assert v.BODY_SKY_EPS == 1e-4
    (blocked,) = v.body_sky([[0.0, 0.0, 0.0]], [[0.0, 1.0, 0.0]], _slab(0.002, thickness=0.002))
    assert blocked < 0.05


def test_exact_deduplication_is_order_independent():
    """Close distinct vertices (< 0.1 mm apart) are not merged by rounded deduplication."""
    y_quad = v.BODY_SKY_EPS + 2e-5
    pts = [[0.0, 0.0, 0.0], [0.0, 4e-5, 0.0]]
    nrm = [[0.0, 1.0, 0.0], [0.0, 1.0, 0.0]]
    tri = _slab(y_quad, thickness=0.01)
    fwd = v.body_sky(pts, nrm, tri)
    rev = v.body_sky(pts[::-1], nrm[::-1], tri)
    # y=0 starts at eps < y_quad (enters bottom at y_quad, exits top -> blocked);
    # y=4e-5 starts at eps+4e-5 > y_quad (inside slab, hits only top back face -> open = 1.0).
    assert fwd[0] < 0.1 and fwd[1] == 1.0
    assert rev == fwd[::-1]


def test_invalid_ray_count_raises_value_error():
    """rays <= 0 raises ValueError in both native and NumPy paths (even on empty points)."""
    for bad in (0, -1):
        for env in ({}, {"DSFFORZA_NO_ACCEL": "1"}):
            with mock.patch.dict(os.environ, env):
                try:
                    v.body_sky([], [], [], rays=bad)
                except ValueError:
                    pass
                else:
                    raise AssertionError(f"body_sky accepted rays={bad} with env={env}")
    try:
        _accel.body_sky(np.zeros((1, 3)), np.ones((1, 3)), np.empty((0, 3, 3)), np.empty((0, 3)), 1e-4)
    except ValueError:
        pass
    else:
        raise AssertionError("_accel.body_sky accepted empty hemi")


def test_uncropped_occluders_invariant_to_culling():
    """Passing complete uncropped occluders keeps sky identical after section culling."""

    def make_sec(name: str, pts, nrm, idx=None) -> carbin.Section:
        verts = [
            carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), tuple(n), b"\x69\x00\x00\x00")
            for p, n in zip(pts, nrm, strict=True)
        ]
        sub = carbin.SubSection("body", 0, 4, (0.0,) * 8, idx if idx is not None else [0, 1, 2, 0, 2, 3])
        z = (0.0, 0.0, 0.0)
        return carbin.Section(name, z, z, z, [], verts, [sub])

    floor = make_sec("dash", [(-0.5, 0.0, -0.5), (0.5, 0.0, 0.5), (0.5, 0.0, -0.5), (-0.5, 0.0, 0.5)], [(0, 1, 0)] * 4)
    roof = make_sec(
        "roof",
        [
            (-1.0, 0.4, -1.0),
            (1.0, 0.4, -1.0),
            (1.0, 0.4, 1.0),
            (-1.0, 0.4, 1.0),
            (-1.0, 0.45, -1.0),
            (1.0, 0.45, -1.0),
            (1.0, 0.45, 1.0),
            (-1.0, 0.45, 1.0),
        ],
        [(0, -1, 0)] * 4 + [(0, 1, 0)] * 4,
        [0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6],
    )
    v._body_sky_cache.clear()
    sk_full = v.body_skies([floor, roof], 0, occluders=(floor, roof))
    sk_culled = v.body_skies([floor], 0, occluders=(floor, roof))
    np.testing.assert_array_equal(sk_culled[id(floor.lod0_vertices)], sk_full[id(floor.lod0_vertices)])


def test_nonfinite_triangles_and_normals_handled_consistently():
    """Non-finite occluder triangles are ignored and degenerate normals yield 0 in both paths."""
    valid = _slab(0.25)
    bad = valid[:2].copy()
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

    def make_section(name: str, material: str, pts, nrm, extra: bytes, idx=None) -> carbin.Section:
        verts = [
            carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), tuple(n), extra) for p, n in zip(pts, nrm, strict=True)
        ]
        sub = carbin.SubSection(material, 1, 4, (0.0,) * 8, idx if idx is not None else [0, 1, 2, 0, 2, 3])
        z = (0.0, 0.0, 0.0)
        return carbin.Section(name, z, z, z, verts, [], [sub])

    floor_pts = [(-0.5, 0.0, -0.5), (0.5, 0.0, 0.5), (0.5, 0.0, -0.5), (-0.5, 0.0, 0.5)]
    floor_nrm = [(0.0, 1.0, 0.0)] * 4
    # Solid roof slab above floor: bottom facing down (-y) at y=0.4, top facing up (+y) at y=0.45.
    roof_pts = [
        (-1.0, 0.4, -1.0),
        (1.0, 0.4, -1.0),
        (1.0, 0.4, 1.0),
        (-1.0, 0.4, 1.0),
        (-1.0, 0.45, -1.0),
        (1.0, 0.45, -1.0),
        (1.0, 0.45, 1.0),
        (-1.0, 0.45, 1.0),
    ]
    roof_nrm = [(0.0, -1.0, 0.0)] * 4 + [(0.0, 1.0, 0.0)] * 4
    roof_idx = [0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6]

    floor_zero_ao = make_section("floor", "body", floor_pts, floor_nrm, b"\x00\x00\x00\x00")
    floor_ff_ao = make_section("floor", "body", floor_pts, floor_nrm, b"\xff\xff\xff\xff")
    glass_roof = make_section("glassT", "window", roof_pts, roof_nrm, b"\x00\x00\x00\x00", roof_idx)
    lens_roof = make_section("headlightL", "detail_glass_clear", roof_pts, roof_nrm, b"\x00\x00\x00\x00", roof_idx)
    opaque_roof = make_section("body", "body", roof_pts, roof_nrm, b"\x69\x00\x00\x00", roof_idx)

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
    # Translucent FH4 windscreen banners are excluded as sky occluders (#937).
    assert not v._is_sky_occluder_material("interior_banner.fh4")
    assert not v._is_sky_occluder_material("cockpit_interior_banner.fh4")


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


def test_body_sky_cache_invalidates_on_pool_append_and_index_rewrite():
    """#786: mutating a vertex pool (append) or subsection indices invalidates `_body_sky_cache`."""
    from dsfforza.convert.forza2dsf.geometry import _lookup_sky

    verts = [
        carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), b"\x00\x00\x00\x00"),
        carbin.Vertex((1.0, 0.0, 0.0), (1.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), b"\x00\x00\x00\x00"),
        carbin.Vertex((0.0, 0.0, 1.0), (0.0, 1.0), (0.0, 0.0), (0.0, 1.0, 0.0), b"\x00\x00\x00\x00"),
    ]
    pool = carbin._VertexPool(items=verts)
    sub = carbin.SubSection("lights_glass", 5, 4, (0.0,) * 8, [0, 1, 2])
    z = (0.0, 0.0, 0.0)
    sec = carbin.Section("glassLTL", z, z, z, pool, [], [sub])

    v._body_sky_cache.clear()
    sk1 = v.body_skies([sec], 5)
    assert len(sk1[id(pool)]) == 3

    # Simulate _split_straddling_rear_covers appending an interpolated vertex and rewriting indices.
    pool.append(carbin.Vertex((0.5, 0.0, 0.5), (0.5, 0.5), (0.0, 0.0), (1.0, 0.0, 0.0), b"\x00\x00\x00\x00"))
    sub.indices = [0, 1, 3, 0, 3, 2]

    sk2 = v.body_skies([sec], 5)
    assert len(sk2[id(pool)]) == 4
    sky_new = _lookup_sky(sk2, None, id(pool), 3, pool, (1.0, 0.0, 0.0))
    assert abs(sky_new - 0.5) <= 1.0 / v.BODY_SKY_RAYS

    # body_skies_refine must also recover cleanly when passed a stale shorter base_sky.
    roof_verts = [
        carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (0.0, -1.0, 0.0), b"\x69\x00\x00\x00")
        for p in [(-1.0, 0.4, -1.0), (1.0, 0.4, -1.0), (1.0, 0.4, 1.0), (-1.0, 0.4, 1.0)]
    ] + [
        carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), b"\x69\x00\x00\x00")
        for p in [(-1.0, 0.45, -1.0), (1.0, 0.45, -1.0), (1.0, 0.45, 1.0), (-1.0, 0.45, 1.0)]
    ]
    roof_idx = [0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6]
    roof = carbin.Section("body", z, z, z, roof_verts, [], [carbin.SubSection("body", 1, 4, (0.0,) * 8, roof_idx)])
    refined = v.body_skies_refine([sec], 5, base_sky=sk1, base_occluders=[sec], extra_occluders=[roof])
    assert len(refined[id(pool)]) == 4
    assert refined[id(pool)][0] < 0.7

    # Mutating an occluder section's geometry must also invalidate `_body_sky_cache`.
    v._body_sky_cache.clear()
    occ_verts = [
        carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (0.0, -1.0, 0.0), b"\x69\x00\x00\x00")
        for p in [(-1.0, -0.5, -1.0), (1.0, -0.5, -1.0), (1.0, -0.5, 1.0)]
    ]
    occ_sub = carbin.SubSection("body", 1, 4, (0.0,) * 8, [0, 1, 2])
    occ_sec = carbin.Section("roof", z, z, z, occ_verts, [], [occ_sub])
    sk_open = v.body_skies([sec], 5, occluders=[occ_sec])
    assert float(sk_open[id(pool)][0]) == 1.0
    occ_verts.extend(roof_verts)
    occ_sub.indices = [i + 3 for i in roof_idx]
    sk_blocked = v.body_skies([sec], 5, occluders=[occ_sec])
    assert float(sk_blocked[id(pool)][0]) < 0.7


def test_body_skies_refine_cross_set_entry_exit_parity():
    """#895: body_skies_refine matches full union even when base holds only the entry face
    and extra holds only the exit face (each alone leaves rays open, union blocks)."""
    z = (0.0, 0.0, 0.0)
    floor_v = [
        carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), b"\x69\x00\x00\x00")
        for p in [(-0.2, 0.0, -0.2), (0.2, 0.0, 0.2), (0.2, 0.0, -0.2), (-0.2, 0.0, 0.2)]
    ]
    floor = carbin.Section(
        "floor", z, z, z, floor_v, [], [carbin.SubSection("body", 1, 4, (0.0,) * 8, [0, 1, 2, 0, 2, 3])]
    )
    front_v = [
        carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, -1.0, 0.0), b"\x69\x00\x00\x00")
        for p in [(-1.0, 0.4, -1.0), (1.0, 0.4, -1.0), (1.0, 0.4, 1.0), (-1.0, 0.4, 1.0)]
    ]
    front_sec = carbin.Section(
        "front", z, z, z, front_v, [], [carbin.SubSection("body", 1, 4, (0.0,) * 8, [0, 1, 2, 0, 2, 3])]
    )
    back_v = [
        carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), b"\x69\x00\x00\x00")
        for p in [(-1.0, 0.45, -1.0), (1.0, 0.45, -1.0), (1.0, 0.45, 1.0), (-1.0, 0.45, 1.0)]
    ]
    back_sec = carbin.Section(
        "back", z, z, z, back_v, [], [carbin.SubSection("body", 1, 4, (0.0,) * 8, [0, 2, 1, 0, 3, 2])]
    )

    for env in ({}, {"DSFFORZA_NO_ACCEL": "1"}):
        with mock.patch.dict(os.environ, env):
            v._body_sky_cache.clear()
            base_sky = v.body_skies([floor], 1, occluders=[floor, front_sec])
            # Lone front face leaves floor completely open (1.0).
            np.testing.assert_allclose(base_sky[id(floor.lod_vertices)], 1.0)
            refined = v.body_skies_refine(
                [floor], 1, base_sky=base_sky, base_occluders=[floor, front_sec], extra_occluders=[back_sec]
            )
            v._body_sky_cache.clear()
            full = v.body_skies([floor], 1, occluders=[floor, front_sec, back_sec])
            np.testing.assert_array_equal(refined[id(floor.lod_vertices)], full[id(floor.lod_vertices)])
            assert float(np.mean(refined[id(floor.lod_vertices)])) < 0.25


def test_pool_has_ao_invalidates_on_pool_append():
    """`_ao_valid` invalidates when vertices are appended to a pool."""
    v._ao_valid.clear()
    pool = [
        carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), bytes([10, 0, 0, 0])),
        carbin.Vertex((1.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), bytes([50, 0, 0, 0])),
    ]
    assert not v._pool_has_ao(pool)
    pool.append(carbin.Vertex((0.0, 0.0, 1.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), bytes([90, 0, 0, 0])))
    assert v._pool_has_ao(pool)


def test_tangent_basis_orthonormal_and_smooth_across_nx_09():
    """#975: _tangent_basis is right-handed orthonormal everywhere and smooth across |nx| == 0.9."""
    # Cover poles, near-pole singularity (1 + ny <= 1e-12), equator, and normals straddling |nx| = 0.9.
    raw = np.array(
        [
            [0.0, 1.0, 0.0],
            [0.0, -1.0, 0.0],
            [1e-7, -1.0 + 5e-15, 0.0],
            [1e-5, -1.0 + 5e-11, 0.0],
            [1.0, 0.0, 0.0],
            [-1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0],
            [0.0, 0.0, -1.0],
            [0.899, 0.1, math.sqrt(1.0 - 0.899**2 - 0.1**2)],
            [0.901, 0.1, math.sqrt(1.0 - 0.901**2 - 0.1**2)],
            [-0.899, -0.1, math.sqrt(1.0 - 0.899**2 - 0.1**2)],
            [-0.901, -0.1, math.sqrt(1.0 - 0.901**2 - 0.1**2)],
        ],
        dtype=np.float64,
    )
    nl = np.linalg.norm(raw, axis=1)
    nx, ny, nz, tx, ty, tz, btx, bty, btz = v._tangent_basis(raw, nl)
    n = np.column_stack((nx, ny, nz))
    t = np.column_stack((tx, ty, tz))
    b = np.column_stack((btx, bty, btz))
    assert np.all(np.isfinite(t)) and np.all(np.isfinite(b))
    np.testing.assert_allclose(np.linalg.norm(t, axis=1), 1.0, atol=1e-12)
    np.testing.assert_allclose(np.linalg.norm(b, axis=1), 1.0, atol=1e-12)
    np.testing.assert_allclose(np.sum(t * n, axis=1), 0.0, atol=1e-12)
    np.testing.assert_allclose(np.sum(b * n, axis=1), 0.0, atol=1e-12)
    np.testing.assert_allclose(np.sum(t * b, axis=1), 0.0, atol=1e-12)
    # Right-handed: (t x b) . n == +1
    np.testing.assert_allclose(np.sum(np.cross(t, b) * n, axis=1), 1.0, atol=1e-12)
    # Continuous across |nx| == 0.9 (old basis jumped by sqrt(2) ~= 1.414)
    assert float(np.linalg.norm(t[8] - t[9])) < 0.01
    assert float(np.linalg.norm(b[8] - b[9])) < 0.01
    assert float(np.linalg.norm(t[10] - t[11])) < 0.01
    assert float(np.linalg.norm(b[10] - b[11])) < 0.01


def test_low_visibility_interior_box_convergence_and_parity():
    """#975: closed-cabin sky visibility converges smoothly without false zeros or |nx|==0.9 jumps."""
    assert v.BODY_SKY_RAYS == 256

    def slab_box(x0, x1, y0, y1, z0, z1):
        """Outward-facing solid box spanning [x0, x1] x [y0, y1] x [z0, z1]."""
        c = np.array(
            [
                [x0, y0, z0],
                [x1, y0, z0],
                [x1, y1, z0],
                [x0, y1, z0],
                [x0, y0, z1],
                [x1, y0, z1],
                [x1, y1, z1],
                [x0, y1, z1],
            ],
            dtype=np.float64,
        )
        faces = [
            (0, 1, 5),
            (0, 5, 4),  # bottom (-y)
            (3, 7, 6),
            (3, 6, 2),  # top (+y)
            (0, 3, 2),
            (0, 2, 1),  # front (-z)
            (4, 5, 6),
            (4, 6, 7),  # back (+z)
            (0, 4, 7),
            (0, 7, 3),  # left (-x)
            (1, 2, 6),
            (1, 6, 5),  # right (+x)
        ]
        return c[faces]

    # Solid cabin roof + left/right walls + rear wall, leaving a narrow front windscreen opening.
    tris = np.concatenate(
        (
            slab_box(-1.0, 1.0, 0.50, 0.55, -0.45, 1.0),  # roof
            slab_box(-1.05, -1.0, -0.5, 0.55, -1.0, 1.0),  # left wall
            slab_box(1.0, 1.05, -0.5, 0.55, -1.0, 1.0),  # right wall
            slab_box(-1.0, 1.0, -0.5, 0.55, 0.95, 1.0),  # back wall
        )
    )
    # Curved steering-wheel-like points sweeping smoothly across |nx| == 0.9, plus near-pole -Y.
    angles = np.linspace(0.35, 1.50, 16)
    pts = np.zeros((len(angles) + 2, 3), dtype=np.float64)
    nrm = np.zeros_like(pts)
    for idx, ang in enumerate(angles):
        nrm[idx] = [math.sin(ang), 0.15, -math.cos(ang)]
    nrm[-2] = [1e-7, -1.0, 0.0]
    nrm[-1] = [0.0, -1.0, 0.0]

    got = np.array(v.body_sky(pts, nrm, tris))
    ref = np.array(v.body_sky(pts, nrm, tris, rays=2048))
    # Lit cabin normals match 2048-ray reference tightly with zero false zeros.
    assert np.all(got[:-2] > 0.0)
    assert float(np.max(np.abs(got[:-2] - ref[:-2]))) < 0.02
    # Downward poles return exact 0.0 without NaN.
    assert got[-2] == 0.0 and got[-1] == 0.0
    # Adjacent smooth steps across |nx| == 0.9 have no abrupt jump.
    assert float(np.max(np.abs(np.diff(got[:-2])))) < 0.06
    # Native C++ and pure-NumPy match bit-for-bit on all vertices including near-pole -Y.
    if _accel.load() is not None:
        with mock.patch.dict(os.environ, DSFFORZA_NO_ACCEL="1"):
            py = v.body_sky(pts, nrm, tris)
        assert got.tolist() == py


def _make_slab_section(name: str, material: str, *, lod: int = 1, y: float = 0.4, thickness: float = 0.05):
    """Build a solid horizontal slab section spanning `[y, y + thickness]` at `lod`."""
    z = (0.0, 0.0, 0.0)
    verts = [
        carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (0.0, -1.0, 0.0), b"\x69\x00\x00\x00")
        for p in [(-1.0, y, -1.0), (1.0, y, -1.0), (1.0, y, 1.0), (-1.0, y, 1.0)]
    ] + [
        carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), b"\x69\x00\x00\x00")
        for p in [
            (-1.0, y + thickness, -1.0),
            (1.0, y + thickness, -1.0),
            (1.0, y + thickness, 1.0),
            (-1.0, y + thickness, 1.0),
        ]
    ]
    idx = [0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6]
    sub = carbin.SubSection(material, lod, 4, (0.0,) * 8, idx)
    if lod == 0:
        return carbin.Section(name, z, z, z, [], verts, [sub])
    return carbin.Section(name, z, z, z, verts, [], [sub])


def _make_floor_section(name: str, material: str = "body", *, lod: int = 1, y: float = 0.0):
    z = (0.0, 0.0, 0.0)
    pts = [(-0.2, y, -0.2), (0.2, y, 0.2), (0.2, y, -0.2), (-0.2, y, 0.2)]
    verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0), b"\x69\x00\x00\x00") for p in pts]
    sub = carbin.SubSection(material, lod, 4, (0.0,) * 8, [0, 1, 2, 0, 2, 3])
    if lod == 0:
        return carbin.Section(name, z, z, z, [], verts, [sub])
    return carbin.Section(name, z, z, z, verts, [], [sub])


def test_body_occluders_exclude_black_glass_and_trim_art_renamed():
    """#1026: glass ceramic frit (`black_glass*`) casts no sky occlusion raw or trim_art-renamed,
    while structural `solid` / `cockpit_solid` / `dsf_trim_gloss~misc` remain occluders."""
    floor = _make_floor_section("dash", "body", lod=1)
    excluded = (
        "black_glass",
        "black_glass_breakable",
        "cockpit_black_glass",
        "dsf_trim_gloss~black_glass",
        "dsf_trim_grey~black_glass",
        "dsf_trim_detail@0.2~black_glass_breakable",
    )
    for mat in excluded:
        slab = _make_slab_section("glassF", mat, lod=1)
        assert len(v.body_occluder_triangles([slab])) == 0, mat
        v._body_sky_cache.clear()
        sk = v.body_skies([floor, slab], 1)
        np.testing.assert_allclose(sk[id(floor.lod_vertices)], 1.0, err_msg=mat)

    for mat in ("solid", "cockpit_solid", "dsf_trim_gloss~misc", "black", "body"):
        slab = _make_slab_section("body", mat, lod=1)
        assert len(v.body_occluder_triangles([slab])) == 4, mat
        v._body_sky_cache.clear()
        sk = v.body_skies([floor, slab], 1)
        assert float(np.mean(sk[id(floor.lod_vertices)])) < 0.25, mat


def test_livery_badges_receive_sky_even_with_no_generic_material():
    for lod in (0, 1):
        panel = _make_floor_section("hooda", "liveryBadge", lod=lod)
        pool = panel.vertices_for(panel.subsections[0])
        np.testing.assert_allclose(v.body_skies([panel], lod)[id(pool)], 1.0)


def test_body_occluders_exclude_alpha_tested_and_floating_badges():
    """#1026: alpha-tested overlays and Forza's floating badge/decal group do not occlude paint."""
    floor = _make_floor_section("trunka", "body", lod=1)
    excluded = (
        "emblem",
        "badge",
        "badge2",
        "stripe_badge",
        "liveryBadge",
        "cockpit_badge",
        "brake_badge",
        "wheel_emblem",
        "wheel_emblem_V2",
        "grille1_alpha",
        "grille2_alpha",
        "z_gauge_emissive_alpha",
        "cockpit_z_gauge_emissive_alpha",
        "cockpit_gauge_emissive_alpha",
        "badge_chrome",
        "defrost_lines",
        "scaling_text",
        "interior_banner",
        "dsf_trim_art@0.5~defrost_lines",
        "dsf_trim_metal#156~badge_chrome",
    )
    for mat in excluded:
        slab = _make_slab_section("body", mat, lod=1, y=0.002, thickness=0.002)
        assert len(v.body_occluder_triangles([slab])) == 0, mat
        v._body_sky_cache.clear()
        sk = v.body_skies([floor, slab], 1)
        np.testing.assert_allclose(sk[id(floor.lod_vertices)], 1.0, err_msg=mat)


def test_cockpit_occluder_sets_deduplicates_lod1_body_sections():
    """#1026: LOD-1 `car.body` sections already present in `uncropped_sections` are omitted from
    all cockpit occluder tuples, while non-overlapping body sections remain and `a_pillar` drops `body`."""
    from dsfforza.convert.cockpit.interior import _cockpit_occluder_sets

    body_body = _make_slab_section("body", "body", lod=1)
    body_door = _make_slab_section("doorL", "body", lod=1)
    body_hood = _make_slab_section("hooda", "body", lod=1)
    body_mirror = _make_slab_section("mirrorL", "body", lod=1)
    body_interior = _make_slab_section("interior", "interior", lod=1)
    body_wheel = _make_slab_section("wheel", "tire", lod=1)
    body_down = _make_slab_section("headlightdown", "body", lod=1)

    cp_interior = _make_floor_section("interior", "leather", lod=0)
    cp_apillar = _make_floor_section("a_pillar", "body", lod=0)
    cp_hood = _make_floor_section("HoodA", "body", lod=0)  # case-insensitive match with body_hood
    cp_mirror = _make_floor_section("mirrorl", "body", lod=0)
    cp_up = _make_floor_section("headlightup", "body", lod=0)

    car_body = [body_body, body_door, body_hood, body_mirror, body_interior, body_wheel, body_down]
    uncropped = [cp_interior, cp_apillar, cp_hood, cp_mirror]

    occ, ap_occ, swap_occ, popup_occ = _cockpit_occluder_sets(
        car_body,
        uncropped,
        kept_swap_up={"headlightup"},
        swap_down_set=frozenset({"headlightdown"}),
        swap_up_raw=[cp_up],
        popup_open_mats={"mirrorl": np.eye(4)},
    )
    # Deduplicated: body_hood, body_mirror, body_interior (LOD1_CABIN), body_wheel excluded.
    assert body_body in occ and body_door in occ and body_down in occ
    assert body_hood not in occ and body_mirror not in occ and body_interior not in occ and body_wheel not in occ
    assert all(s in occ for s in uncropped)
    # apillar_occluders omits LOD-1 `body` but retains doorL and all uncropped cockpit sections.
    assert body_body not in ap_occ
    assert body_door in ap_occ and all(s in ap_occ for s in uncropped)
    # swap_up_occluders omits swap_down_set and duplicates, includes swap_up_raw.
    assert body_down not in swap_occ and body_hood not in swap_occ and body_mirror not in swap_occ
    assert cp_up in swap_occ and body_body in swap_occ
    # popup_open_occluders omits duplicates and keeps body_body + transformed mirrorl.
    assert body_hood not in popup_occ and body_mirror not in popup_occ and body_body in popup_occ


def test_apillar_traces_without_lod1_body_while_interior_keeps_roof():
    """#1026: `_trace_cockpit_skies` traces `a_pillar` without LOD-1 `body` so coarse LOD-1
    A-pillar chords cannot occlude LOD-0 `a_pillar`, while `interior` keeps LOD-1 `body` roof."""
    from dsfforza.convert.cockpit.interior import _cockpit_occluder_sets, _trace_cockpit_skies

    # LOD-1 `body` forms a solid slab at y=0.40..0.45 above both `interior` (y=0.0) and `a_pillar` (y=0.39).
    lod1_body = _make_slab_section("body", "body", lod=1, y=0.40, thickness=0.05)
    cp_interior = _make_floor_section("interior", "leather", lod=0, y=0.0)
    cp_apillar = _make_floor_section("a_pillar", "body", lod=0, y=0.39)

    occ, ap_occ, swap_occ, popup_occ = _cockpit_occluder_sets(
        [lod1_body],
        [cp_interior, cp_apillar],
        kept_swap_up=set(),
        swap_down_set=frozenset(),
        swap_up_raw=[],
        popup_open_mats={},
    )
    v._body_sky_cache.clear()
    cur_sky, shell_sky, chase_sky = _trace_cockpit_skies(
        [cp_interior, cp_apillar],
        [],
        5,
        [cp_interior],
        cockpit_occluders=occ,
        apillar_occluders=ap_occ,
        popup_open_mats={},
        popup_open_occluders=popup_occ,
        kept_swap_up=set(),
        swap_up_occluders=swap_occ,
        want_chase=True,
    )
    # `a_pillar` is unoccluded by LOD-1 `body` (full sky 1.0); `interior` and chase remain roof-occluded.
    np.testing.assert_allclose(cur_sky[id(cp_apillar.lod0_vertices)], 1.0)
    assert float(np.mean(cur_sky[id(cp_interior.lod0_vertices)])) < 0.25
    assert shell_sky == {}
    assert chase_sky is not None
    assert float(np.mean(chase_sky[id(cp_interior.lod0_vertices)])) < 0.25
