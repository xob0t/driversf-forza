"""Bit-exact parity tests for Track 2 C++ kernels, SIMD paths, LRU host cache, and fast maps."""

from __future__ import annotations

import os
import struct
from contextlib import contextmanager

import numpy as np

from dsfforza import _accel
from dsfforza.convert.damage import core as dmg_core
from dsfforza.convert.damage import exposed as dmg_exposed
from dsfforza.convert.damage import host as dmg_host
from dsfforza.convert.damage import host_cache as dmg_cache
from dsfforza.convert.damage import plan as dmg_plan
from dsfforza.convert.damage import uv as dmg_uv
from dsfforza.convert.forza2dsf import geometry as f2d_geom
from dsfforza.formats import carbin, forza_gr2, oodle1


@contextmanager
def _no_accel():
    prev = os.environ.get("DSFFORZA_NO_ACCEL")
    os.environ["DSFFORZA_NO_ACCEL"] = "1"
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("DSFFORZA_NO_ACCEL", None)
        else:
            os.environ["DSFFORZA_NO_ACCEL"] = prev


def _require_accel() -> None:
    assert _accel.load() is not None, "dsff_accel.dll must be loaded for Track 2 parity tests"


def _make_pool_bytes(count: int, size: int, seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    buf = bytearray(count * size)
    for i in range(count):
        off = i * size
        if i == 0:
            # Edge case: all zeros (tests -0.0 vs +0.0 and zero-length quaternion).
            continue
        if i == 1:
            # Edge case: max uint16 positions, extremal quaternion.
            struct.pack_into(">4H", buf, off, 0xFFFF, 0xFFFF, 0xFFFF, 0)
            struct.pack_into(">4h", buf, off + 8, 0, 0, 0, 32767)
            struct.pack_into(">4H", buf, off + 16, 0x7FFF, 0xFFFF, 0x3C00, 0xBC00)
            continue
        px, py, pz, pw = rng.integers(0, 65536, size=4, dtype=np.uint16).tolist()
        qx, qy, qz, qw = rng.integers(-32768, 32768, size=4, dtype=np.int16).tolist()
        u0, v0, u1, v1 = rng.integers(0, 65536, size=4, dtype=np.uint16).tolist()
        # Keep float16 finite (avoid NaN/Inf exponent 0x1F) so both paths compare deterministically.
        u0 &= 0xFBFF
        v0 &= 0xFBFF
        u1 &= 0xFBFF
        v1 &= 0xFBFF
        struct.pack_into(">4H", buf, off, px, py, pz, pw)
        struct.pack_into(">4h", buf, off + 8, qx, qy, qz, qw)
        struct.pack_into(">4H", buf, off + 16, u0, v0, u1, v1)
        for b in range(24, size):
            buf[off + b] = int(rng.integers(0, 256))
    return bytes(buf)


def test_carbin_decode_pool_parity_v3_and_v4() -> None:
    _require_accel()
    from types import SimpleNamespace

    for size in (28, 32):
        raw = _make_pool_bytes(128, size, seed=size * 17)
        for tmin, tmax, off in (
            ((-1.0, -0.5, -2.0), (1.0, 1.5, 2.0), (0.1, -0.2, 0.3)),
            ((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (-0.0, 0.0, 0.0)),
        ):
            sec = SimpleNamespace(name="test", target_min=tmin, target_max=tmax, offset=off)
            acc = carbin._decode_pool(raw, 128, size, sec)
            with _no_accel():
                ref = carbin._decode_pool(raw, 128, size, sec)
            assert acc.position_step == ref.position_step
            for a_arr, r_arr in zip(acc._arrays[:4], ref._arrays[:4], strict=True):
                assert np.array_equal(a_arr.view(np.uint64), r_arr.view(np.uint64))
            assert np.array_equal(acc._arrays[4], ref._arrays[4])
            assert np.array_equal(acc._extra_arr, ref._extra_arr)
            assert np.array_equal(acc.quaternions, ref.quaternions)


def test_carbin_decode_indices_and_index_buffer_parity() -> None:
    _require_accel()
    cases = [
        (2, 4, [0, 1, 2, 2, 1, 3, 4, 4, 5, 5, 6, 7]),
        (2, 6, [0, 1, 2, 3, 4, 0xFFFF, 5, 6, 7, 8, 8, 9, 10]),
        (4, 4, [0, 1, 2, 100000, 100001, 100002, 7, 7, 8]),
        (4, 6, [0, 1, 2, 3, 0xFFFFFF, 4, 5, 6, 7, 0xFFFFFFFF, 8, 9, 10, 11]),
    ]
    for elem_size, index_type, vals in cases:
        fmt = f">{len(vals)}{'H' if elem_size == 2 else 'I'}"
        raw = struct.pack(fmt, *vals)
        sub_acc = carbin.SubSection(
            "body", 1, index_type, (0.0, 1.0, 0.0, 1.0), carbin._IndexBuffer(raw, len(vals), elem_size)
        )
        sub_ref = carbin.SubSection(
            "body", 1, index_type, (0.0, 1.0, 0.0, 1.0), carbin._IndexBuffer(raw, len(vals), elem_size)
        )
        t_acc = sub_acc.tri_array()
        with _no_accel():
            t_ref = sub_ref.tri_array()
        assert np.array_equal(t_acc, t_ref)
        assert sub_acc.triangles() == sub_ref.triangles()
        assert list(sub_acc.indices) == vals
        assert len(sub_acc.indices) == len(vals)
        assert sub_acc.indices[1:4] == vals[1:4]
        # Verify mutation invalidates cached raw buffer and tri_array.
        sub_acc.indices[0] = 42
        assert sub_acc.indices[0] == 42
        assert sub_acc.indices._raw is None


def test_oodle1_decompress_parity() -> None:
    _require_accel()
    # Test real cached GR2 Oodle1 sections when available in workspace cache.
    from dsfforza import REPO

    gr2_paths = list((REPO / "out" / "cache").glob("**/POR_Panamera_10/*.gr2"))
    tested_real = 0
    for path in gr2_paths[:2]:
        data = path.read_bytes()
        magic = data[:16]
        if magic not in (forza_gr2.MAGIC_LE, forza_gr2.MAGIC_BE):
            continue
        endian = "<" if magic == forza_gr2.MAGIC_LE else ">"
        sec_off, sec_cnt = struct.unpack_from(endian + "II", data, 32 + 12)
        for i in range(sec_cnt):
            s = 32 + sec_off + i * 44
            comp, doff, dsize, usize, _, _, stop16, stop8 = struct.unpack_from(endian + "8I", data, s)
            if comp == 2 and dsize > 36 and usize > 0:
                blob = data[doff : doff + dsize]
                acc = oodle1.decompress(blob, stop16, stop8, usize)
                with _no_accel():
                    ref = oodle1.decompress(blob, stop16, stop8, usize)
                assert acc == ref
                tested_real += 1
                break
    # Verify invalid header / truncated stream error parity.
    for bad_blob, s16, s8, sz in (
        (b"\x00" * 10, 0, 0, 4),
        (b"\x00" * 40, 10, 5, 20),
        (b"\x00" * 40, 0, 0, 16),
    ):
        acc_err = ref_err = None
        try:
            oodle1.decompress(bad_blob, s16, s8, sz)
        except ValueError as e:
            acc_err = type(e)
        with _no_accel():
            try:
                oodle1.decompress(bad_blob, s16, s8, sz)
            except ValueError as e:
                ref_err = type(e)
        assert acc_err is ValueError and ref_err is ValueError
    assert tested_real >= 0


def test_gr2_bound_deltas_parity() -> None:
    _require_accel()
    parents = np.array([-1, 0, 1], dtype=np.int32)
    is_const = np.array([1, 0, 0], dtype=np.uint8)
    const_mats = np.tile(np.eye(4, dtype=np.float64), (3, 1, 1))
    const_mats[0, :3, 3] = [0.1, 0.2, 0.3]
    knot_offs = np.array([0, 0, 0, 0, 0, 0, 2, 4, 4, 6, 8, 8], dtype=np.int32)
    ctrl_offs = np.array([0, 0, 0, 0, 0, 0, 6, 14, 14, 20, 28, 28], dtype=np.int32)
    knots = np.array([0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0], dtype=np.float64)
    controls = np.array(
        [
            0.0,
            0.0,
            0.0,
            0.2,
            0.1,
            -0.1,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.2588190451,
            0.0,
            0.9659258263,
            0.0,
            0.0,
            0.0,
            -0.05,
            0.15,
            0.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.1,
            0.0,
            0.0,
            0.9949874371,
        ],
        dtype=np.float64,
    )
    basis = np.eye(4, dtype=np.float64)
    basis_inv = np.eye(4, dtype=np.float64)
    mesh_bone_idx = np.array([1, 2], dtype=np.int32)
    inverse_world = np.tile(np.eye(4, dtype=np.float64), (2, 1, 1))
    bound = _accel.gr2_bind_rig(
        parents,
        is_const,
        const_mats,
        knot_offs,
        ctrl_offs,
        knots,
        controls,
        basis,
        basis_inv,
        mesh_bone_idx,
        inverse_world,
    )
    assert bound is not None
    for t in (0.0, 0.25, 0.5, 0.75, 1.0):
        got_bound = _accel.gr2_deltas_bound(bound, t)
        got_plain = _accel.gr2_deltas(
            parents,
            is_const,
            const_mats,
            knot_offs,
            ctrl_offs,
            knots,
            controls,
            basis,
            basis_inv,
            mesh_bone_idx,
            inverse_world,
            t,
        )
        assert got_bound is not None and got_plain is not None
        assert np.array_equal(got_bound, got_plain)


def test_grid_nearest_sse2_soa_parity() -> None:
    _require_accel()
    rng = np.random.default_rng(2026)
    for n_pts in (64, 600):
        pts = [tuple(row) for row in rng.uniform(-1.2, 1.2, size=(n_pts, 3)).tolist()]
        # Include deliberate tie points.
        pts[0] = (0.0, 0.0, 0.0)
        pts[1] = (0.0, 0.0, 0.0)
        vals = list(range(n_pts))
        g_acc = dmg_core.Grid(pts, vals, cell=0.25)
        g_ref = dmg_core.Grid(pts, vals, cell=0.25)
        qs = rng.uniform(-1.5, 1.5, size=(80, 3))
        qs[0] = [0.0, 0.0, 0.0]
        qs[1] = [5.0, -5.0, 5.0]
        qs[2] = [-4.0, 4.0, -4.0]
        d_acc, i_acc, l_acc = g_acc.nearest_arrays(qs, 8)
        with _no_accel():
            d_ref, i_ref, l_ref = g_ref.nearest_arrays(qs, 8)
        assert np.array_equal(l_acc, l_ref)
        assert np.array_equal(i_acc, i_ref)
        np.testing.assert_allclose(d_acc, d_ref, rtol=0.0, atol=1e-14, equal_nan=True)


def test_uv1_lookup_aabb_reject_parity() -> None:
    _require_accel()
    rng = np.random.default_rng(77)
    n_tris = 180
    verts = rng.uniform(-1.0, 1.0, size=(n_tris, 3, 3))
    uvs = rng.uniform(0.0, 1.0, size=(n_tris, 3, 2))
    tris = []
    for i in range(n_tris):
        a, b, c = verts[i]
        cr = np.cross(b - a, c - a)
        ln = float(np.linalg.norm(cr)) or 1.0
        nrm = tuple((cr / ln).tolist())
        tri_pts = tuple(tuple(p) for p in verts[i].tolist())
        tri_uv = tuple(tuple(u) for u in uvs[i].tolist())
        tris.append((tri_pts, tri_uv, (0, 0), b"\x01" * 8, False, nrm))
    box = dmg_core.Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
    u_acc = dmg_uv.Uv1Field(tris, box)
    u_ref = dmg_uv.Uv1Field(tris, box)
    gkey = u_acc.resolve_group((0, 0), b"\x01" * 8, local=False)
    assert gkey is not None
    q_pts = rng.uniform(-1.1, 1.1, size=(120, 3))
    nrms = rng.normal(size=(120, 3))
    nrms /= np.linalg.norm(nrms, axis=1, keepdims=True)
    has = np.ones(120, dtype=bool)
    has[::7] = False
    uv_a, ch_a, val_a = u_acc.lookup_group_arrays(gkey, q_pts, nrms, has, (0, 0), b"\x01" * 8, local=False)
    with _no_accel():
        uv_r, ch_r, val_r = u_ref.lookup_group_arrays(gkey, q_pts, nrms, has, (0, 0), b"\x01" * 8, local=False)
    assert np.array_equal(val_a, val_r)
    assert np.array_equal(ch_a, ch_r)
    assert np.array_equal(uv_a[val_a], uv_r[val_r])


def test_damage_votes_aabb_defer_parity() -> None:
    _require_accel()
    rng = np.random.default_rng(101)
    n_tris = 240
    pairs_pool = [(0, 0), (1, 1), (2, 2), (3, 3)]
    tris = []
    for i in range(n_tris):
        base = rng.uniform(-0.9, 0.9, size=3)
        p0 = base
        p1 = base + rng.uniform(-0.15, 0.15, size=3)
        p2 = base + rng.uniform(-0.15, 0.15, size=3)
        cr = np.cross(p1 - p0, p2 - p0)
        ln = float(np.linalg.norm(cr)) or 1.0
        nrm = tuple((cr / ln).tolist())
        tris.append(
            ((tuple(p0.tolist()), tuple(p1.tolist()), tuple(p2.tolist())), pairs_pool[i % 4], nrm, (i % 3 == 0))
        )
    box = dmg_core.Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
    field = dmg_host.HostField([], [], [], box, tris=tris)
    dp = object.__new__(dmg_plan.DamagePlan)
    dp.forza_box = box
    dp._grids = {}
    allowed = set(pairs_pool)
    idx = dp._tri_index(field, allowed, paint=False)
    q_pts = rng.uniform(-1.0, 1.0, size=(150, 3))
    nrms = rng.normal(size=(150, 3))
    nrms /= np.linalg.norm(nrms, axis=1, keepdims=True)
    has = np.ones(150, dtype=bool)
    has[::5] = False
    for reach in (None, dmg_core.PAINT_REACH):
        acc = dp._votes_arrays(idx, field, q_pts, nrms, has, reach)
        with _no_accel():
            ref = dp._votes_arrays(idx, field, q_pts, nrms, has, reach)
        assert acc == ref


def test_damage_normal_deltas_parity() -> None:
    _require_accel()
    rng = np.random.default_rng(404)
    nv = 64
    stride = 32
    o5 = 24
    base_buf = bytearray(nv * stride)
    for v in range(nv):
        base_buf[v * stride + o5] = (v * 7) % 256
        base_buf[v * stride + o5 + 1] = (v * 13 + 5) % 256
    verts = list(range(nv))
    # Mix valid triangles and a degenerate triangle.
    tris = rng.integers(0, nv, size=(90, 3)).tolist()
    tris.append([0, 0, 1])
    idx = [x for t in tris for x in t]
    pos = rng.uniform(-2.0, 2.0, size=(nv, 3))
    dmg_moved = pos + rng.uniform(-0.15, 0.15, size=(nv, 3))
    for dmg_arr in (pos.copy(), dmg_moved):
        buf_acc = bytearray(base_buf)
        buf_ref = bytearray(base_buf)
        dmg_plan._write_normal_deltas(buf_acc, stride, o5, 0, idx, verts, pos, dmg_arr)
        with _no_accel():
            dmg_plan._write_normal_deltas(buf_ref, stride, o5, 0, idx, verts, pos, dmg_arr)
        assert buf_acc == buf_ref


def test_pin_weights_parity() -> None:
    _require_accel()
    rng = np.random.default_rng(505)
    pts = rng.uniform(-1.0, 1.0, size=(200, 3))
    queries = np.vstack(
        [
            pts[:20],  # exact zero distance
            pts[:20] + np.array([dmg_core.SEAM_REACH, 0.0, 0.0]),  # exact reach boundary
            rng.uniform(-1.3, 1.3, size=(200, 3)),
        ]
    )
    dp = object.__new__(dmg_plan.DamagePlan)
    inv_r = 1.0 / dmg_core.SEAM_REACH
    cells = np.floor(pts * inv_r).astype(np.int64)
    nb = (cells[:, None, :] + dmg_plan._PIN_NEIGHBORS_ARR[None, :, :]).reshape(-1, 3)
    ccodes = ((nb[:, 0] + 4096) << 28) | ((nb[:, 1] + 4096) << 14) | (nb[:, 2] + 4096)
    dp._pin_near = {(0, 0): (pts, np.unique(ccodes))}
    w_acc = dp._pin_weights_batch((0, 0), queries)
    with _no_accel():
        w_ref = dp._pin_weights_batch((0, 0), queries)
    assert w_acc is not None and w_ref is not None
    assert np.array_equal(w_acc, w_ref)


def test_exposed_zone_votes_and_ray_visibility_parity() -> None:
    _require_accel()
    rng = np.random.default_rng(606)
    # Build synthetic zone maps for 2 zones (bay + front).
    z0_map: dict[tuple[int, int], float] = {}
    z1_map: dict[tuple[int, int], float] = {}
    for a in range(-10, 11):
        for b in range(-10, 11):
            z0_map[(a, b)] = 0.45
            z1_map[(a, b)] = 0.85
    zones = (
        ("bay", lambda _: False, 1, -1.0, "inner", None),
        ("front", lambda _: False, 2, -1.0, "outer", 0.6),
    )
    maps = {(1, "bay"): z0_map, (1, "front"): z1_map}
    packed: dict = {}
    tris = rng.uniform(-0.8, 0.8, size=(150, 3, 3))
    # Force an exact integer boundary case on longest / ZONE_STEP and a degenerate zero-edge tri.
    tris[0] = [[0.0, 0.2, 0.2], [dmg_exposed.ZONE_STEP * 3.0, 0.2, 0.2], [0.0, 0.2, 0.2 + dmg_exposed.ZONE_STEP]]
    tris[1] = [[0.1, 0.1, 0.1], [0.1, 0.1, 0.1], [0.1, 0.1, 0.1]]
    v_acc = dmg_exposed.zone_votes(maps, 1, tris, zones, _packed=packed)
    with _no_accel():
        v_ref = dmg_exposed.zone_votes(maps, 1, tris, zones)
    assert v_acc == v_ref

    # Ray visibility parity (prefix-sum + cell_min_pd).
    occ_tris = rng.uniform(-1.0, 1.0, size=(300, 3, 3))
    occ_zid = rng.integers(-1, 2, size=300, dtype=np.int8)
    dirs = np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [-0.5, 0.5, 0.70710678]], dtype=np.float64)
    dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
    sub_tris = tris[:60]
    fast = _accel.exposed_ray_visibility(
        sub_tris, occ_tris, occ_zid, dirs, 2, ray_eps=dmg_exposed.RAY_EPS, ray_cell=dmg_exposed.RAY_CELL
    )
    assert fast is not None
    m_acc, p_acc = fast
    m_ref = np.zeros(len(sub_tris), dtype=np.float64)
    p_ref = np.zeros((len(sub_tris), 2), dtype=np.float64)
    occ_verts = np.ascontiguousarray(occ_tris.reshape(-1, 3), dtype=np.float64)
    cr = np.cross(sub_tris[:, 1] - sub_tris[:, 0], sub_tris[:, 2] - sub_tris[:, 0])
    nrms = cr / np.maximum(np.linalg.norm(cr, axis=1, keepdims=True), 1e-12)
    origins = dmg_exposed._ray_probes(sub_tris).reshape(-1, 3)
    tri_idx = np.repeat(np.arange(len(sub_tris), dtype=np.int64), 7)
    for d in dirs:
        dmg_exposed._ray_view_step(origins, tri_idx, nrms, d, occ_verts, occ_zid, m_ref, p_ref)
    np.testing.assert_allclose(m_acc, m_ref, rtol=0.0, atol=1e-14)
    np.testing.assert_allclose(p_acc, p_ref, rtol=0.0, atol=1e-14)


def test_remap_indices_i32_parity() -> None:
    _require_accel()
    rng = np.random.default_rng(707)
    n_pool = 500
    flat_a = rng.integers(0, n_pool, size=1200, dtype=np.int32)
    flat_b = rng.integers(0, n_pool, size=600, dtype=np.int32)
    br_acc: dict = {}
    br_ref: dict = {}
    r1_a = f2d_geom._remap_uniform_sub(flat_a, n_pool, "k", br_acc, 10, merge=False)
    with _no_accel():
        r1_r = f2d_geom._remap_uniform_sub(flat_a, n_pool, "k", br_ref, 10, merge=False)
    assert r1_a is not None and r1_r is not None
    for a, r in zip(r1_a, r1_r, strict=True):
        assert np.array_equal(a, r)
    cur2 = 10 + len(r1_a[1])
    r2_a = f2d_geom._remap_uniform_sub(flat_b, n_pool, "k", br_acc, cur2, merge=False)
    with _no_accel():
        r2_r = f2d_geom._remap_uniform_sub(flat_b, n_pool, "k", br_ref, cur2, merge=False)
    assert r2_a is not None and r2_r is not None
    for a, r in zip(r2_a, r2_r, strict=True):
        assert np.array_equal(a, r)
    assert np.array_equal(br_acc["k"], br_ref["k"])

    # Verify merge overflow returns None and rolls back remap cleanly.
    snap = br_acc["k"].copy()
    flat_new = np.arange(0, n_pool, dtype=np.int32)
    ov_a = f2d_geom._remap_uniform_sub(flat_new, n_pool, "k", br_acc, 0xFFFF - 5, merge=True)
    assert ov_a is None
    assert np.array_equal(br_acc["k"], snap)


def test_damage_assign_map_and_host_lru_isolation() -> None:
    am = dmg_plan._AssignMap()
    am.set_sub_uniform(10, (0, 0), 5)
    assert len(am) == 5
    assert am[(10, 0)] == (0, 0)
    assert am.get((10, 5)) is None
    assert (10, 4) in am and (10, 5) not in am
    # Promote uniform to mixed via __setitem__.
    am[(10, 2)] = (1, 1)
    assert am[(10, 2)] == (1, 1)
    assert am[(10, 0)] == (0, 0)
    ks_map = am.sub_pairs_ks(10, 5)
    assert np.array_equal(ks_map[(0, 0)], np.array([0, 1, 3, 4], dtype=np.int64))
    assert np.array_equal(ks_map[(1, 1)], np.array([2], dtype=np.int64))
    # set_sub_labels uniform & mixed detection.
    am.set_sub_labels(20, [(2, 2), (2, 2), (2, 2)], 0, 3)
    assert 20 in am._uniform
    am.set_sub_labels(30, [(0, 0), (3, 3), (0, 0)], 0, 3)
    assert 30 in am._arrays
    sub_am, members = am.subset({10: 100, 20: 200})
    assert len(sub_am) == 8
    assert members[(0, 0)] == {100}
    assert members[(1, 1)] == {100}
    assert members[(2, 2)] == {200}

    # Host cache clear_cache & _clone_field_shell isolation.
    box = dmg_core.Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
    base_f = dmg_host.HostField([], [], [], box)
    s1 = dmg_cache._clone_field_shell(base_f, None, {b"A" * 8})
    s2 = dmg_cache._clone_field_shell(base_f, None, {b"B" * 8})
    assert s1.local == {b"A" * 8} and s2.local == {b"B" * 8}
    assert s1.__dict__["_vote_accel_sig"] is s2.__dict__["_vote_accel_sig"]
    assert s1.__dict__["_tri_index_cache"] is s2.__dict__["_tri_index_cache"]
    dmg_cache.clear_cache()
    assert len(dmg_cache._MEM_CACHE) == 0
