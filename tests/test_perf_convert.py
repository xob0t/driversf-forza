"""Offline unit and bit-exact parity tests for Wave 3 Track B conversion fast paths.

No game files or Forza ISOs required (CI-safe): every test checks an optimized
vectorized / cached path against its exact scalar or uncached reference on
synthetic deterministic inputs.
"""

from __future__ import annotations

import math
import struct

import numpy as np

from dsfforza.convert import dash_scene, digital_dash, dsf_common, dsf_materials, forza_materials
from dsfforza.convert.damage import exposed, parts
from dsfforza.convert.damage import plan as dmg_plan
from dsfforza.convert.forza2dsf import geometry as f2d_geom
from dsfforza.convert.forza2dsf import wheels as f2d_wheels
from dsfforza.formats import chnk


def test_chnk_layout_size_matches_layout():
    leaf_a = chnk.Entry("AAAA", 0, 13, version=1, align_log2=2, name="a", payload=b"x" * 13)
    leaf_b = chnk.Entry("BBBB", 0, 64, version=2, align_log2=4, name=None, payload=b"y" * 64)
    inner = chnk.Entry("INNR", 0, 0, version=1, align_log2=4, name="in", children=[leaf_a, leaf_b])
    outer = chnk.Entry(
        "OUTR",
        0,
        0,
        version=3,
        align_log2=4,
        name=None,
        children=[inner, chnk.Entry("CCCC", 0, 7, version=1, align_log2=2, name="c", payload=b"z" * 7)],
    )
    assert chnk._layout_size([outer]) == chnk.layout([outer])[0]


def test_placement_points_array_matches_point():
    place = dsf_common.Placement(dy=0.37, dz=-0.12)
    rng = np.random.default_rng(1)
    pts = rng.uniform(-2.0, 2.0, size=(64, 3))
    got = place.points_array(pts)
    want = np.array([place.point(tuple(p)) for p in pts.tolist()], dtype=np.float64)
    assert np.array_equal(got, want)


def test_forza_materials_uv_array_and_decoded_scaled():
    sub_mat = forza_materials.SubMaterial(
        "badge",
        forza_materials.TEXTURED,
        forza_materials.NODAMAGE,
        "textured",
        (0.125, 0.5, -0.25, 0.75),
        (0.0, 0.0, 1.0, 1.0),
    )
    rng = np.random.default_rng(2)
    raw = rng.uniform(-1.0, 2.0, size=(50, 2))
    got = sub_mat.uv_array(raw)
    want = np.array([sub_mat.uv(tuple(r)) for r in raw.tolist()], dtype=np.float64)
    assert np.allclose(got, want, atol=0.0, rtol=0.0)

    import tempfile
    from pathlib import Path
    from unittest import mock

    rgba_arr = rng.integers(0, 256, size=(17, 4), dtype=np.uint8)
    scale = 0.67
    want_arr = rgba_arr.copy()
    want_arr[:, :3] = forza_materials.scale_texels(rgba_arr[:, :3], scale).astype(np.uint8)
    with tempfile.TemporaryDirectory() as td:
        fake = Path(td) / "atlas.xds"
        fake.write_bytes(b"fake")
        with mock.patch.object(forza_materials, "_decoded", return_value=(17, 1, rgba_arr.tobytes())):
            got_bytes = forza_materials._decoded_scaled(fake, scale)[2]
    assert got_bytes == want_arr.tobytes()


def test_find_regions_arr_matches_find_regions():
    rng = np.random.default_rng(3)
    uv = rng.uniform(0.0, 1.0, size=(120, 3, 2))
    tris = [[(float(u), float(v)) for u, v in tri] for tri in uv.tolist()]
    rects_ref, own_ref = dsf_materials.find_regions(tris, (1024, 1024))
    rects_fast, own_fast = dsf_materials._find_regions_arr(uv, (1024, 1024))
    assert rects_fast == rects_ref
    assert own_fast.tolist() == own_ref


def test_first_seen_unique_matches_order():
    rng = np.random.default_rng(4)
    for n_bound in (64, 100_000, None):
        arr = rng.integers(0, 50, size=300, dtype=np.int64)
        u_fast, idx_fast = f2d_geom._first_seen_unique(arr, n_bound)
        u_ref, idx_ref = np.unique(arr, return_index=True)
        order = np.argsort(idx_ref)
        assert np.array_equal(u_fast, u_ref[order])
        assert np.array_equal(idx_fast, idx_ref[order])
    empty_u, empty_i = f2d_geom._first_seen_unique(np.empty(0, dtype=np.int64), 32)
    assert len(empty_u) == 0
    assert len(empty_i) == 0


def test_arch_wheel_gap_matches_near_points_gap():
    from dsfforza.convert import wheel_clearance

    rng = np.random.default_rng(5)
    body = rng.uniform(-1.0, 1.0, size=(80, 3, 3))
    centre = np.array([0.7, 0.3, 1.1], dtype=np.float64)
    pts = f2d_wheels.near_points(body, centre, 0.5)
    wheel = wheel_clearance.Wheel("FL", centre, True, 0.32, 0.22, np.zeros(3))
    want = wheel_clearance.gap(pts, wheel)
    got = f2d_wheels._arch_wheel_gap(body, centre, 0.32, 0.22, 1.0, 0.5)
    assert got == want


def test_damage_parts_array_parity():
    rng = np.random.default_rng(6)
    n_verts = 40
    tri_vids = rng.integers(0, n_verts, size=(60, 3), dtype=np.int64)
    q2000 = rng.integers(-5000, 5000, size=(n_verts, 3), dtype=np.int64)
    keys_comp = [tuple(row) for row in tri_vids.tolist()]
    assert parts.part_components_arrays(tri_vids, n_verts) == parts.part_components(keys_comp)

    q_tuples = [tuple(row) for row in q2000.tolist()]
    keys_edges = [(tuple(row), tuple(q_tuples[i] for i in row)) for row in tri_vids.tolist()]
    ref_edges = parts.surface_edges(keys_edges)
    t0_l, t1_l, d_l = parts.surface_edges_arrays(tri_vids, q2000)
    assert len(t0_l) == len(ref_edges)
    ref_set = sorted((t, u, round(math.dist(pa, pb) / 2000.0, 9)) for t, u, pa, pb in ref_edges)
    got_set = sorted((t, u, round(d, 9)) for t, u, d in zip(t0_l, t1_l, d_l, strict=True))
    assert got_set == ref_set


def test_damage_exposed_smooth_labels_and_zone_map_parity():
    rng = np.random.default_rng(7)
    n_verts = 30
    q = rng.integers(-200, 200, size=(n_verts, 3), dtype=np.int64)
    tri_idx = rng.integers(0, n_verts, size=(45, 3), dtype=np.int64)
    q_tuples = [tuple(row) for row in q.tolist()]
    corners = [[q_tuples[i] for i in row] for row in tri_idx.tolist()]
    codes = ((q[:, 0] + 32768) << 32) | ((q[:, 1] + 32768) << 16) | (q[:, 2] + 32768)
    tri_codes = codes[tri_idx]
    labels = [int(x) for x in rng.integers(0, 3, size=45)]
    areas = [float(x) for x in rng.uniform(0.001, 0.05, size=45)]
    ref_lab, ref_m = exposed.smooth_labels(labels, areas, corners, passes=2)
    got_lab, got_m = exposed.smooth_labels_arrays(labels, areas, tri_codes, passes=2)
    assert got_lab == ref_lab
    assert got_m == ref_m

    pts = rng.uniform(-2.0, 2.0, size=(500, 3))
    for which in ("inner", "outer"):
        got_map = exposed._zone_map_from_points(pts, [0, 2], 1, 1.0, which)
        kx = np.floor(pts[:, 0] / exposed.BAY_CELL).astype(np.int64)
        ky = np.floor(pts[:, 2] / exposed.BAY_CELL).astype(np.int64)
        d = pts[:, 1]
        o = np.lexsort((np.arange(len(d)), -d if which == "inner" else d, ky, kx))
        code = exposed._cell_codes(kx[o], ky[o])
        first = o[np.flatnonzero(np.r_[True, code[1:] != code[:-1]])]
        ref_map = dict(zip(zip(kx[first].tolist(), ky[first].tolist(), strict=True), d[first].tolist(), strict=True))
        assert got_map == ref_map


def test_write_normal_deltas_exact_including_same_pos_b0_wrap():
    """Verify _write_normal_deltas preserves arccos wrap when dmg == pos and b0 < 128."""
    stride, o5 = 32, 20
    pos = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
    idx = [0, 1, 2]
    verts = [0, 1, 2]
    buf = bytearray(stride * 3)
    # Include b0 < 128 (polar < 0) where arccos(cos(a0)) == -a0 != a0.
    stored_bytes = [(40, 90), (128, 128), (200, 15)]
    for v, (b0, b1) in enumerate(stored_bytes):
        buf[v * stride + o5] = b0
        buf[v * stride + o5 + 1] = b1
    dmg_plan._write_normal_deltas(buf, stride, o5, 0, idx, verts, pos, pos.copy())
    # Vertex 0 had b0=40 < 128: delta must reflect the arccos(cos(a0)) reflection, not 128.
    two_pi = 2.0 * math.pi
    for v, (b0, b1) in enumerate(stored_bytes):
        a0 = b0 / 255.0 * two_pi - math.pi
        a1 = b1 / 255.0 * two_pi - math.pi
        vnx = math.sin(a0) * math.sin(a1)
        vny = math.cos(a0)
        vnz = math.sin(a0) * math.cos(a1)
        dp = ((math.acos(max(-1.0, min(1.0, vny))) - a0) + math.pi) % two_pi - math.pi
        da = ((math.atan2(vnx, vnz) - a1) + math.pi) % two_pi - math.pi
        want_d0 = int(max(0, min(255, round((dp + math.pi) / two_pi * 255.0))))
        want_d1 = int(max(0, min(255, round((da + math.pi) / two_pi * 255.0))))
        assert buf[v * stride + o5 + 2] == want_d0
        assert buf[v * stride + o5 + 3] == want_d1


def test_group_seam_cells_packed_matches_unpacked():
    rng = np.random.default_rng(8)
    raw = rng.integers(-50, 50, size=(80, 3), dtype=np.int64)
    raw = np.unique(raw, axis=0)
    masks = rng.integers(1, 5, size=len(raw), dtype=np.int64)
    users = {tuple(r): {int(m)} for r, m in zip(raw.tolist(), masks.tolist(), strict=True)}
    codes = dmg_plan._pack_raw_codes(raw)
    ref_p = dmg_plan._group_seam_cells(users, 12.0)
    got_idx_p = dmg_plan._group_seam_cells_packed(codes, masks, 12.0)
    got_p = {tuple(raw[k].tolist()): tuple(raw[v].tolist()) for k, v in got_idx_p.items()}
    assert got_p == ref_p


def test_digital_dash_blur_roi_and_vertices_stride16_and_tjunctions():
    rng = np.random.default_rng(9)
    a = rng.uniform(0.0, 1.0, size=(32, 40, 3)).astype(np.float32)
    w = (rng.uniform(0.0, 1.0, size=(32, 40)) > 0.3).astype(np.float32)
    full = digital_dash._blur(a, w, 2.0)
    roi = (6, 22, 8, 30)
    part = digital_dash._blur(a, w, 2.0, roi=roi)
    assert np.allclose(part[roi[0] : roi[1], roi[2] : roi[3]], full[roi[0] : roi[1], roi[2] : roi[3]], atol=1e-6)

    q1 = digital_dash.Quad(
        corners=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)],
        uvs=[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
        slot=(1, 2),
    )
    q2 = digital_dash.Quad(
        corners=[(0.0, 0.0, 0.0), (0.5, 0.0, 0.0), (0.5, 0.5, 0.0), (0.0, 0.5, 0.0)],
        uvs=[(0.1, 0.2, 0.3, 0.4), (0.5, 0.6, 0.7, 0.8), (0.2, 0.3, 0.4, 0.5), (0.0, 0.1, 0.2, 0.3)],
        slot=(-5, 0),
        single_sided=True,
    )
    plan = digital_dash.DigitalPlan(width=16, height=16, rgba=b"", quads=[q1, q2], layers=[])
    place = dsf_common.Placement(dy=0.1, dz=0.2)
    verts_fast, tris_fast = digital_dash._vertices_stride16(plan, place)
    # q1 is double-sided (4 tris), q2 is single-sided (2 tris) -> 6 tris total.
    assert len(tris_fast) == 6
    p0 = place.point(q1.corners[0])
    want_v0 = struct.pack(
        "<4h4e",
        round(p0[0] * 4096),
        round(p0[1] * 4096),
        round(p0[2] * 4096),
        4096,
        0.0,
        0.0,
        1.0,
        2.0,
    )
    assert verts_fast[0] == want_v0

    # T-junction y_index parity with x-only scan.
    pts = [(0.0, 0.0), (0.5, 0.0), (1.0, 0.0), (0.25, 0.0), (0.5, 0.5), (0.5, 1.0)]
    ix = sorted(((x, y, i) for i, (x, y) in enumerate(pts)), key=lambda it: (it[0], it[1]))
    iy = sorted(((y, x, i) for i, (x, y) in enumerate(pts)), key=lambda it: (it[0], it[1]))
    xs, ys, oids = [it[0] for it in ix], [it[1] for it in ix], [it[2] for it in ix]
    y_index = ([it[0] for it in iy], [it[1] for it in iy], [it[2] for it in iy])
    for ax, ay, bx, by in [(0.0, 0.0, 1.0, 0.0), (0.5, 0.0, 0.5, 1.0), (0.0, 0.0, 1.0, 1.0)]:
        assert digital_dash._edge_tjunction_hits(ax, ay, bx, by, xs, ys, oids, y_index) == (
            digital_dash._edge_tjunction_hits(ax, ay, bx, by, xs, ys, oids, None)
        )


def test_dash_scene_rotated_quad_pixels_matches_bruteforce():
    wx = np.linspace(-80.0, 80.0, 95, dtype=np.float64)
    wy = np.linspace(-60.0, 60.0, 70, dtype=np.float64)
    theta = 0.63
    c, s = math.cos(theta), math.sin(theta)
    i00, i01 = c * 1.4, -s * 1.4
    i10, i11 = s * 1.8, c * 1.8
    got = dash_scene.Canvas._quad_layer_rotated_pixels(wx, wy, i00, i01, i10, i11)
    assert got is not None
    ly, lx, u_in, v_in = got
    u_full = ((wx[None, :] * i00 + wy[:, None] * i10) + 50.0) / 100.0
    v_full = ((wx[None, :] * i01 + wy[:, None] * i11) + 50.0) / 100.0
    inside = (u_full >= 0.0) & (u_full <= 1.0) & (v_full >= 0.0) & (v_full <= 1.0)
    ref_ly, ref_lx = np.nonzero(inside)
    assert np.array_equal(ly, ref_ly)
    assert np.array_equal(lx, ref_lx)
    assert np.array_equal(u_in, u_full[ref_ly, ref_lx])
    assert np.array_equal(v_in, v_full[ref_ly, ref_lx])


def test_car_dims_cache_key_includes_external_wheel_carbin_stat():
    import tempfile
    from pathlib import Path

    from dsfforza.convert.forza2dsf import car as f2c

    f2c._DIMS_CACHE.clear()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        c1 = f2c.ForzaCar("TEST_CAR", tmp_path, [], [], [object()], {})
        c1._carbin_stat = (str(tmp_path / "TEST_CAR.carbin"), 100, 1)
        c1._wheel_carbin_stat = (str(tmp_path / "wheel.carbin"), 50, 10)
        hit1, inst1, mod1 = f2c._lookup_dims_cache(c1, None, fit_arches=False)
        assert hit1 is None and mod1 is not None
        sentinel = object()
        f2c._store_dims_cache(c1, inst1, mod1, sentinel)

        # Same external wheel stamp hits the module cache across car instances.
        c2 = f2c.ForzaCar("TEST_CAR", tmp_path, [], [], [object()], {})
        c2._carbin_stat = c1._carbin_stat
        c2._wheel_carbin_stat = c1._wheel_carbin_stat
        hit2, _, _ = f2c._lookup_dims_cache(c2, None, fit_arches=False)
        assert hit2 is sentinel

        # Replacing external wheel.carbin with a new mtime/size misses the cache even with same section count.
        c3 = f2c.ForzaCar("TEST_CAR", tmp_path, [], [], [object()], {})
        c3._carbin_stat = c1._carbin_stat
        c3._wheel_carbin_stat = (str(tmp_path / "wheel.carbin"), 50, 20)
        hit3, _, mod3 = f2c._lookup_dims_cache(c3, None, fit_arches=False)
        assert hit3 is None and mod3 != mod1
    f2c._DIMS_CACHE.clear()
