"""Bit-exact parity tests between native `dsff_accel.dll` kernels and Python/NumPy fallbacks."""

from __future__ import annotations

import os
import unittest
from contextlib import contextmanager

import numpy as np

from dsfforza import _accel
from dsfforza.convert import _geom, cutout, dash_scene, digital_dash, glass, lights, plates, trim_art
from dsfforza.convert.cockpit import visibility
from dsfforza.convert.forza2dsf import wheels
from dsfforza.formats import carbin, dds, lzx, wwise_bank
from dsfforza.game import car_render, gui_assets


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


class _LzxBitWriter:
    def __init__(self):
        self.out, self.word, self.n = bytearray(), 0, 0

    def write(self, value: int, bits: int) -> None:
        import struct

        for i in range(bits - 1, -1, -1):
            self.word = (self.word << 1) | ((value >> i) & 1)
            self.n += 1
            if self.n == 16:
                self.out += struct.pack("<H", self.word)
                self.word, self.n = 0, 0

    def align_uncompressed(self) -> None:
        if self.n == 0:
            self.out += b"\x00\x00"
        else:
            self.write(0, 16 - self.n)

    def finish(self) -> bytes:
        if self.n:
            self.write(0, 16 - self.n)
        return bytes(self.out)


def _lzx_write_uniform_lengths(w: _LzxBitWriter, count: int, z: int) -> None:
    for sym in range(lzx.PRETREE_SYMBOLS):
        w.write(1 if sym == z else 0, 4)
    for _ in range(count):
        w.write(0, 1)


def _lzx_write_offset_bits(w: _LzxBitWriter, block_type: int, slot: int, rem: int) -> None:
    extra = lzx.EXTRA_BITS[slot]
    if block_type == lzx.VERBATIM:
        if slot != 3 and extra:
            w.write(rem, extra)
    elif extra > 3:
        w.write(rem >> 3, extra - 3)
        w.write(rem & 7, 3)
    elif extra == 3:
        w.write(rem, 3)
    elif extra > 0:
        w.write(rem, extra)


def _lzx_build_block(
    w: _LzxBitWriter,
    block_type: int,
    tokens: list,
    total: int,
    window_bits: int = 17,
    *,
    with_lengths: bool = False,
) -> None:
    w.write(block_type, 3)
    w.write(total >> 8, 16)
    w.write(total & 0xFF, 8)
    if block_type == lzx.ALIGNED:
        for _ in range(lzx.ALIGNED_SYMBOLS):
            w.write(3, 3)
    main_elements = lzx.NUM_CHARS + (lzx.POSITION_SLOTS[window_bits] << 3)
    _lzx_write_uniform_lengths(w, 256, 7)
    _lzx_write_uniform_lengths(w, main_elements - 256, 7)
    _lzx_write_uniform_lengths(w, 249, 9 if with_lengths else 0)
    for tok in tokens:
        if isinstance(tok, int):
            w.write(tok, 10)
            continue
        kind, arg, length = tok
        len_hdr = 7 if length >= 9 else (length - 2)
        if kind == "r":
            w.write(lzx.NUM_CHARS + (arg << 3) + len_hdr, 10)
            if len_hdr == 7:
                w.write(length - 9, 8)
            continue
        formatted = arg + 2
        slot = max(s for s in range(3, lzx.POSITION_SLOTS[window_bits]) if lzx.POSITION_BASE[s] <= formatted)
        w.write(lzx.NUM_CHARS + (slot << 3) + len_hdr, 10)
        if len_hdr == 7:
            w.write(length - 9, 8)
        _lzx_write_offset_bits(w, block_type, slot, formatted - lzx.POSITION_BASE[slot])


def _lzx_xmem(chunks: list[tuple[int, bytes]]) -> bytes:
    import struct

    return b"".join(b"\xff" + struct.pack(">HH", frame, len(data)) + data for frame, data in chunks)


def _dot_nofma(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return (a[:, 0] * b[0] + a[:, 1] * b[1]) + a[:, 2] * b[2]


def _exposed_ray_step_nofma(
    origins: np.ndarray,
    tri_idx: np.ndarray,
    nrms: np.ndarray,
    d: np.ndarray,
    occ_verts: np.ndarray,
    occ_zid: np.ndarray,
    best_miss: np.ndarray,
    best_panel: np.ndarray,
) -> None:
    from dsfforza.convert.damage import exposed

    dots = _dot_nofma(nrms, d)
    p_ids = np.flatnonzero((dots > 1e-3)[tri_idx])
    if not len(p_ids):
        return
    ref_v = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.99 else np.array([0.0, 0.0, 1.0])
    u_v = np.cross(ref_v, d)
    u_v /= np.sqrt((u_v[0] ** 2 + u_v[1] ** 2) + u_v[2] ** 2)
    v_v = np.cross(d, u_v)
    op = origins[p_ids]
    pu, pv, pd = _dot_nofma(op, u_v), _dot_nofma(op, v_v), _dot_nofma(op, d)
    tu = _dot_nofma(occ_verts, u_v).reshape(-1, 3)
    tv = _dot_nofma(occ_verts, v_v).reshape(-1, 3)
    td = _dot_nofma(occ_verts, d).reshape(-1, 3)
    tu_min, tu_max = tu.min(1), tu.max(1)
    tv_min, tv_max = tv.min(1), tv.max(1)
    om = (
        (tu_max >= pu.min())
        & (tu_min <= pu.max())
        & (tv_max >= pv.min())
        & (tv_min <= pv.max())
        & (td.max(1) > pd.min() + exposed.RAY_EPS)
    )
    oidx = np.flatnonzero(om)
    if not len(oidx):
        t_ids = tri_idx[p_ids]
        np.maximum.at(best_miss, t_ids, dots[t_ids])
        return
    tu, tv, td = tu[oidx], tv[oidx], td[oidx]
    oz = occ_zid[oidx]
    e1u, e1v = tu[:, 1] - tu[:, 0], tv[:, 1] - tv[:, 0]
    e2u, e2v = tu[:, 2] - tu[:, 0], tv[:, 2] - tv[:, 0]
    det = e1u * e2v - e1v * e2u
    valid = np.abs(det) > 1e-12
    inv_det = np.where(valid, 1.0 / np.where(valid, det, 1.0), 0.0)
    p_cell, cell_tris = exposed._ray_cell_grid(pu, pv, tu_min[oidx], tu_max[oidx], tv_min[oidx], tv_max[oidx], valid)
    for ck, loc_list in p_cell.items():
        lp = np.array(loc_list, dtype=np.int64)
        t_ids = tri_idx[p_ids[lp]]
        tlist = cell_tris.get(ck)
        if not tlist:
            np.maximum.at(best_miss, t_ids, dots[t_ids])
            continue
        tarr = np.array(tlist, dtype=np.int64)
        ru = pu[lp][:, None] - tu[tarr, 0][None, :]
        rv = pv[lp][:, None] - tv[tarr, 0][None, :]
        b1 = (ru * e2v[tarr][None, :] - rv * e2u[tarr][None, :]) * inv_det[tarr][None, :]
        b2 = (e1u[tarr][None, :] * rv - e1v[tarr][None, :] * ru) * inv_det[tarr][None, :]
        inside = (b1 >= -1e-6) & (b2 >= -1e-6) & (b1 + b2 <= 1.0 + 1e-6)
        hit_d = (
            td[tarr, 0][None, :] + b1 * (td[tarr, 1] - td[tarr, 0])[None, :] + b2 * (td[tarr, 2] - td[tarr, 0])[None, :]
        )
        dist = np.where(inside & (hit_d > pd[lp][:, None] + exposed.RAY_EPS), hit_d - pd[lp][:, None], np.inf)
        best_j = np.argmin(dist, axis=1)
        is_miss = np.isinf(dist[np.arange(len(lp)), best_j])
        if is_miss.any():
            mt = t_ids[is_miss]
            np.maximum.at(best_miss, mt, dots[mt])
        hit_z = np.where(is_miss, -1, oz[tarr[best_j]])
        hit_panel = hit_z >= 0
        if hit_panel.any():
            pt, pz = t_ids[hit_panel], hit_z[hit_panel]
            np.maximum.at(best_panel, (pt, pz), dots[pt])


def _exposed_ray_nofma_ref(tris: np.ndarray, occ_tris: np.ndarray, occ_zid: np.ndarray, dirs: np.ndarray, n_zones: int):
    from dsfforza.convert.damage import exposed

    n_tris = len(tris)
    ref_miss = np.zeros(n_tris, dtype=np.float64)
    ref_panel = np.zeros((n_tris, n_zones), dtype=np.float64)
    cr = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    clen = np.sqrt((cr[:, 0] ** 2 + cr[:, 1] ** 2) + cr[:, 2] ** 2)
    nrms = cr / np.maximum(clen, 1e-12)[:, None]
    origins = exposed._ray_probes(tris).reshape(-1, 3)
    tri_idx = np.repeat(np.arange(n_tris, dtype=np.int64), 7)
    occ_verts = occ_tris.reshape(-1, 3)
    for d in dirs:
        _exposed_ray_step_nofma(origins, tri_idx, nrms, d, occ_verts, occ_zid, ref_miss, ref_panel)
    return ref_miss, ref_panel, origins, tri_idx, nrms


class AccelParityTest(unittest.TestCase):
    def setUp(self):
        if _accel.load() is None:
            lib_name = _accel._default_lib_name()
            if os.environ.get("DSFFORZA_REQUIRE_ACCEL") == "1" and os.environ.get("DSFFORZA_NO_ACCEL") != "1":
                self.fail(f"DSFFORZA_REQUIRE_ACCEL=1 but {lib_name} failed to load ({_accel.status().detail})")
            self.skipTest(f"{lib_name} not built")

    def test_visibility_raster_parity(self):
        rng = np.random.default_rng(101)
        res = 64
        parts = np.empty((180, 3, 3), dtype=np.float64)
        parts[:, :, :2] = rng.uniform(-10.0, res + 10.0, (180, 3, 2))
        parts[:, :, 2] = rng.uniform(0.05, 5.0, (180, 3))
        # Add degenerate and tie-depth triangles.
        parts[5, 1] = parts[5, 0]
        parts[10] = parts[9]
        owner = np.arange(180, dtype=np.int64) * 3

        d_acc = np.zeros(res * res, dtype=np.float64)
        i_acc = np.full(res * res, -1, dtype=np.int64)
        cov_acc, box_acc = visibility._raster(parts, owner, res, d_acc, i_acc)

        d_py = np.zeros(res * res, dtype=np.float64)
        i_py = np.full(res * res, -1, dtype=np.int64)
        with _no_accel():
            cov_py, box_py = visibility._raster(parts, owner, res, d_py, i_py)

        self.assertTrue(np.array_equal(d_acc, d_py))
        self.assertTrue(np.array_equal(i_acc, i_py))
        self.assertTrue(np.array_equal(cov_acc, cov_py))
        self.assertTrue(np.array_equal(box_acc, box_py))

    def test_visible_triangles_eye_parity(self):
        rng = np.random.default_rng(106)
        n = 300
        centers = rng.uniform(-1.5, 1.5, (n, 3))
        offsets = rng.uniform(-0.25, 0.25, (n, 3, 3))
        tris = centers[:, None, :] + offsets
        # Include a near-plane-crossing triangle, a tiny sub-pixel triangle, and glass triangles.
        tris[0] = [[0.0, 0.0, 0.01], [0.2, 0.0, 0.4], [0.0, 0.2, 0.4]]
        tris[1] = [[0.01, 0.01, 1.0], [0.0102, 0.01, 1.0], [0.01, 0.0102, 1.0]]
        verts = [carbin.Vertex(tuple(p.tolist()), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in tris.reshape(-1, 3)]
        idx_opaque = [v for i in range(240) for v in (3 * i, 3 * i + 1, 3 * i + 2)]
        idx_glass = [v for i in range(240, n) for v in (3 * i, 3 * i + 1, 3 * i + 2)]
        uv_id = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        sub_opaque = carbin.SubSection(
            material="interior_plastic", lod=0, index_type=4, uv_transform=uv_id, indices=idx_opaque
        )
        sub_glass = carbin.SubSection(
            material="window_glass", lod=0, index_type=4, uv_transform=uv_id, indices=idx_glass
        )
        sec = carbin.Section(
            name="cockpit",
            offset=(0.0, 0.0, 0.0),
            target_min=(-2.0, -2.0, -2.0),
            target_max=(2.0, 2.0, 2.0),
            lod_vertices=verts,
            lod0_vertices=verts,
            subsections=[sub_opaque, sub_glass],
        )
        eyes = [(0.0, 0.0, 0.0), (0.05, 0.02, -0.03)]
        acc = visibility.visible_triangles([sec], eyes, resolution=64)
        with _no_accel():
            py = visibility.visible_triangles([sec], eyes, resolution=64)
        self.assertEqual(acc, py)

    def test_geom_triangles_cells_texels_and_single_link_parity(self):
        rng = np.random.default_rng(102)
        pts = rng.uniform(-5.0, 70.0, (120, 3, 2))
        pts[0] = [[10.1, 10.1], [10.15, 10.1], [10.1, 10.15]]  # sub-pixel -> corner fallback
        pts[1] = [[np.nan, 0.0], [1.0, 1.0], [2.0, 0.0]]  # non-finite -> empty
        pts[2] = [[0.0, 0.0], [50.0, 0.0], [0.0, 50.0]]  # large box

        r_acc, c_acc, off_acc = _geom.triangles_cells((64, 64), pts)
        with _no_accel():
            r_py, c_py, off_py = _geom.triangles_cells((64, 64), pts)
        self.assertTrue(np.array_equal(r_acc, r_py))
        self.assertTrue(np.array_equal(c_acc, c_py))
        self.assertTrue(np.array_equal(off_acc, off_py))

        img = rng.integers(0, 256, (64, 64, 4), dtype=np.uint8)
        ev_a, ov_a = trim_art.triangles_texels(img, pts)
        with _no_accel():
            ev_p, ov_p = trim_art.triangles_texels(img, pts)
        self.assertTrue(np.array_equal(ev_a, ev_p))
        self.assertTrue(np.array_equal(ov_a, ov_p))

        uv_fin = rng.uniform(-10.0, 80.0, (80, 3, 2))
        uv_fin[0] = [[5.2, 5.2], [5.21, 5.2], [5.2, 5.21]]
        ix_a, iy_a, b_a, o_a = _geom.texels_many(uv_fin)
        with _no_accel():
            ix_p, iy_p, b_p, o_p = _geom.texels_many(uv_fin)
        self.assertTrue(np.array_equal(ix_a, ix_p))
        self.assertTrue(np.array_equal(iy_a, iy_p))
        self.assertTrue(np.array_equal(b_a, b_p))
        self.assertTrue(np.array_equal(o_a, o_p))

        # single_link 3D clustering parity (including near-boundary gaps)
        lpts = rng.uniform(-1.0, 1.0, (150, 3))
        lpts[1] = lpts[0] + np.array([0.05, 0.0, 0.0])
        lpts[2] = lpts[0] + np.array([0.05 + 1e-12, 0.0, 0.0])
        g_acc = lights._single_link(lpts.tolist(), 0.08)
        with _no_accel():
            g_py = lights._single_link(lpts.tolist(), 0.08)
        self.assertEqual([sorted(g) for g in g_acc], [sorted(g) for g in g_py])

    def test_lenses_intersect_and_closing_parity(self):
        """ABI 10 dsff_lenses_intersect / dsff_lenses_closing kernels match exact NumPy references."""
        rng = np.random.default_rng(103)
        origins = rng.uniform(-0.5, 0.5, (90, 3))
        dirs = rng.normal(size=(90, 3))
        dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
        v0 = rng.uniform(-0.6, 0.6, (200, 3))
        e1 = rng.uniform(-0.2, 0.2, (200, 3))
        e2 = rng.uniform(-0.2, 0.2, (200, 3))
        corners = np.stack([v0, v0 + e1, v0 + e2])
        lo, hi = corners.min(0), corners.max(0)

        acc = _accel.lenses_intersect(origins, dirs, v0, e1, e2, lo, hi, 0.4, 0.001)
        self.assertIsNotNone(acc)
        # Pure-NumPy Möller-Trumbore reference.
        h_vec = np.cross(dirs[:, None, :], e2[None, :, :])
        det = (e1[None, :, :] * h_vec).sum(2)
        ok = np.abs(det) > 1e-12
        safe = np.where(ok, det, 1.0)
        s = origins[:, None, :] - v0[None, :, :]
        u = (s * h_vec).sum(2) / safe
        q = np.cross(s, e1[None, :, :])
        v = (dirs[:, None, :] * q).sum(2) / safe
        t = (e2[None, :, :] * q).sum(2) / safe
        hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0) & (t <= 0.4)
        ri, ti = np.nonzero(hit)
        self.assertTrue(np.array_equal(acc[0], ri))
        self.assertTrue(np.array_equal(acc[1], ti))
        self.assertTrue(np.allclose(acc[2], t[ri, ti], rtol=0, atol=1e-12))
        self.assertTrue(np.allclose(acc[3], u[ri, ti], rtol=0, atol=1e-12))
        self.assertTrue(np.allclose(acc[4], v[ri, ti], rtol=0, atol=1e-12))

        pos = rng.uniform(-0.4, 0.4, (220, 3))
        pos[7] = [np.nan, 0.0, 0.0]
        vals = rng.uniform(0.0, 1.0, 220)
        c_acc = _accel.lenses_closing(pos, vals, 0.12)
        self.assertIsNotNone(c_acc)
        with np.errstate(invalid="ignore"):
            near = np.linalg.norm(pos[:, None] - pos[None], axis=2) < 0.12
        dil = np.where(near, vals[None], -np.inf).max(1)
        c_ref = np.where(near, dil[None], np.inf).min(1)
        self.assertTrue(np.array_equal(c_acc, c_ref))

    def test_dds_encode_parity(self):
        rng = np.random.default_rng(104)
        rgba = rng.integers(0, 256, (64, 64, 4), dtype=np.uint8).tobytes()
        d1_acc = dds.encode_dxt1(rgba, 64, 64)
        d5_acc = dds.encode_dxt5(rgba, 64, 64)
        with _no_accel():
            d1_py = dds.encode_dxt1(rgba, 64, 64)
            d5_py = dds.encode_dxt5(rgba, 64, 64)
        self.assertEqual(d1_acc, d1_py)
        self.assertEqual(d5_acc, d5_py)

    def test_wheel_sky_and_side_depth_parity(self):
        rng = np.random.default_rng(105)
        pts = rng.uniform(-0.25, 0.25, (60, 3))
        nrm = rng.normal(size=(60, 3))
        nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)
        tri = rng.uniform(-0.3, 0.3, (80, 3, 3))
        acc = wheels.wheel_sky(pts, nrm, tri)
        with _no_accel():
            py = wheels.wheel_sky(pts, nrm, tri)
        self.assertEqual(acc, py)

        # Zero normal -> NaN tangent must match NumPy's `dir_x >= 0` exclusion (both 0.0, not 0.32).
        z_pts = np.array([[0.0, 0.0, 0.0]], dtype=np.float64)
        z_nrm = np.array([[0.0, 0.0, 0.0]], dtype=np.float64)
        z_tri = np.empty((0, 3, 3), dtype=np.float64)
        acc_z = wheels.wheel_sky(z_pts, z_nrm, z_tri)
        with _no_accel():
            py_z = wheels.wheel_sky(z_pts, z_nrm, z_tri)
        self.assertEqual(acc_z, py_z)

        # Side depth scatter (both needed_flat and full, all_in True and False)
        tc = rng.uniform(-0.35, 0.35, (140, 3, 3))
        b = rng.random((16, 3))
        w_vals = b / b.sum(axis=1, keepdims=True)
        n_grid = 48
        params = (n_grid, -0.3, -0.3, n_grid / 0.6, 0.0, 0.0, 0.25 * 0.25, -0.1, 1.0, (-0.3, -0.3, -0.3, 0.3, 0.3, 0.3))
        needed = rng.random(n_grid * n_grid) < 0.4
        for all_in in (False, True):
            da = np.full(n_grid * n_grid, -np.inf, dtype=np.float64)
            dp = np.full(n_grid * n_grid, -np.inf, dtype=np.float64)
            wheels._scatter_depth_needed(tc, w_vals, all_in=all_in, depth_flat=da, needed_flat=needed, params=params)
            with _no_accel():
                wheels._scatter_depth_needed(
                    tc, w_vals, all_in=all_in, depth_flat=dp, needed_flat=needed, params=params
                )
            self.assertTrue(np.array_equal(da, dp))

            da2 = np.full(n_grid * n_grid, -np.inf, dtype=np.float64)
            dp2 = np.full(n_grid * n_grid, -np.inf, dtype=np.float64)
            na = wheels._scatter_depth_full(tc, w_vals, all_in=all_in, depth_flat=da2, params=params)
            with _no_accel():
                np_ = wheels._scatter_depth_full(tc, w_vals, all_in=all_in, depth_flat=dp2, params=params)
            self.assertEqual(na, np_)
            self.assertTrue(np.array_equal(da2, dp2))

    def test_dash_scene_kernels_parity(self):
        rng = np.random.default_rng(107)

        # 1. Curves raster
        pts_c = rng.uniform(-4.0, 68.0, (40, 3, 2))
        uv_c = np.tile(np.array([[[-1.0, 1.0], [0.0, -1.0], [1.0, 1.0]]]), (40, 1, 1))
        cov_a = np.zeros((64, 64), dtype=np.float32)
        cov_p = np.zeros((64, 64), dtype=np.float32)
        dash_scene._rasterize_curves_batch(cov_a, pts_c, uv_c)
        with _no_accel():
            dash_scene._rasterize_curves_batch(cov_p, pts_c, uv_c)
        self.assertTrue(np.array_equal(cov_a, cov_p))

        # 2. Mesh dedup & shade_mesh (raw tex + xform tex)
        n_v = 80
        px = rng.uniform(-5.0, 70.0, n_v)
        py = rng.uniform(-5.0, 70.0, n_v)
        uv = rng.uniform(0.0, 1.0, (n_v, 2))
        tri_arr = rng.integers(0, n_v, (60, 3), dtype=np.intp)
        bounds = (0, 0, 64, 64)
        da = dash_scene._dedup_mesh_fragments(tri_arr, px, py, uv, bounds, need_uv=True)
        with _no_accel():
            dp = dash_scene._dedup_mesh_fragments(tri_arr, px, py, uv, bounds, need_uv=True)
        self.assertEqual(len(da), len(dp))
        for a, b in zip(da[:4], dp[:4], strict=True):
            self.assertTrue(np.array_equal(a, b))

        tex = rng.random((32, 32, 4), dtype=np.float32)
        tex[tex[:, :, 3] < 0.35, 3] = 0.0
        col3 = np.array([0.85, 0.4, 0.25], dtype=np.float32)
        for tspec in (tex, ("xform", tex, (0.12, -0.08, 1.5, 0.8))):
            sa = dash_scene._shade_mesh_fragments(*da, tspec, col3, np.float32(0.75))
            with _no_accel():
                sp = dash_scene._shade_mesh_fragments(*dp, tspec, col3, np.float32(0.75))
            self.assertEqual(sa[0], sp[0])
            for a, b in zip(sa[1:], sp[1:], strict=True):
                self.assertTrue(np.array_equal(a, b))

        # 3. sample_bilinear (f32 + f64) & _tex_sample_sep
        u64 = rng.uniform(-0.1, 1.1, 200)
        v64 = rng.uniform(-0.1, 1.1, 200)
        sb64_a = dash_scene.sample_bilinear(tex, u64, v64)
        sb32_a = dash_scene.sample_bilinear(tex, u64.astype(np.float32), v64.astype(np.float32))
        u1d = np.linspace(-0.05, 1.05, 45, dtype=np.float32)
        v1d = np.linspace(-0.05, 1.05, 35, dtype=np.float32)
        sep_a = dash_scene._tex_sample_sep(tex, u1d, v1d)
        with _no_accel():
            sb64_p = dash_scene.sample_bilinear(tex, u64, v64)
            sb32_p = dash_scene.sample_bilinear(tex, u64.astype(np.float32), v64.astype(np.float32))
            sep_p = dash_scene._tex_sample_sep(tex, u1d, v1d)
        self.assertTrue(np.array_equal(sb64_a, sb64_p))
        self.assertTrue(np.array_equal(sb32_a, sb32_p))
        self.assertTrue(np.array_equal(sep_a, sep_p))

    def test_digital_dash_and_canvas_kernels_parity(self):
        rng = np.random.default_rng(117)
        tex = rng.random((32, 32, 4), dtype=np.float32)
        tex[tex[:, :, 3] < 0.35, 3] = 0.0
        px = rng.uniform(-5.0, 70.0, 40)
        py = rng.uniform(-5.0, 70.0, 40)
        uv = rng.uniform(0.0, 1.0, (40, 2))
        tri_arr = rng.integers(0, 40, (30, 3), dtype=np.intp)
        dedup = dash_scene._dedup_mesh_fragments(tri_arr, px, py, uv, (0, 0, 64, 64), need_uv=True)
        sa = dash_scene._shade_mesh_fragments(*dedup, tex, np.array([0.85, 0.4, 0.25], np.float32), np.float32(0.75))

        # Canvas blend, _blend_sparse, _draw_quad_box (quad_blend_sep), _write_image (ss=1 & ss=2)
        mat = np.eye(4, dtype=np.float64)
        mat[0, 0] = 2.0
        mat[1, 1] = 2.0
        for ss in (1, 2):
            c_acc = dash_scene.Canvas(128, ss, track_alpha=True)
            c_py = dash_scene.Canvas(128, ss, track_alpha=True)
            # Pre-populate non-empty background via straight blend
            bg_rgb = rng.random((20, 30, 3), dtype=np.float32)
            bg_a = rng.uniform(0.1, 0.9, (20, 30)).astype(np.float32)
            c_acc.blend(10, 12, bg_rgb, bg_a, premul=False)
            c_acc._draw_quad_box(0, c_acc.W, 0, c_acc.H, mat[:2, :2], mat[3, :2], (0.9, 0.7, 0.5, 0.8), 0.9, tex)
            c_acc._blend_sparse(sa[1], sa[2], sa[3], sa[4])
            img_a = c_acc.image(alpha=False)
            with _no_accel():
                c_py.blend(10, 12, bg_rgb, bg_a, premul=False)
                c_py._draw_quad_box(0, c_py.W, 0, c_py.H, mat[:2, :2], mat[3, :2], (0.9, 0.7, 0.5, 0.8), 0.9, tex)
                c_py._blend_sparse(sa[1], sa[2], sa[3], sa[4])
                img_p = c_py.image(alpha=False)
            self.assertEqual(c_acc.rows, c_py.rows)
            self.assertTrue(np.array_equal(c_acc.rgb, c_py.rgb))
            self.assertTrue(np.array_equal(c_acc.alpha, c_py.alpha))
            self.assertTrue(np.array_equal(np.asarray(img_a), np.asarray(img_p)))

        # 5. digital_dash._blur & _accumulate_rpm_events (with overflow + flicker + unchanged frames)
        arr = rng.random((48, 64, 3), dtype=np.float32)
        wt = (rng.random((48, 64)) > 0.25).astype(np.float32)
        bl_a = digital_dash._blur(arr, wt, 2.3)
        with _no_accel():
            bl_p = digital_dash._blur(arr, wt, 2.3)
        self.assertTrue(np.array_equal(bl_a, bl_p))

        base_u8 = rng.integers(0, 60, (32, 40, 3), dtype=np.uint8)
        box = (4, 36, 4, 28)
        f1 = base_u8[4:28, 4:36].copy()
        f1[:10, :10] = [140, 20, 20]  # change 1
        f2 = f1.copy()
        f2[:10, :10] = [150, 25, 25]  # settle
        f2[:5, :5] = [20, 220, 20]  # change 2
        f3 = f2.copy()
        f3[:3, :3] = [20, 20, 240]  # overflow (cnt == CHANGES)
        f3[6:9, 6:9] = base_u8[10:13, 10:13]  # flicker back to rest
        # Repeat f3 by exact object identity to test overflow settlement on unchanged frame
        frames = [(box, f1), (box, f2), (box, f3), (box, f3)]
        es_a, ec_a, fl_a = digital_dash._accumulate_rpm_events(iter(frames), base_u8)
        with _no_accel():
            es_p, ec_p, fl_p = digital_dash._accumulate_rpm_events(iter(frames), base_u8)
        self.assertTrue(np.array_equal(es_a, es_p))
        self.assertTrue(np.array_equal(ec_a, ec_p))
        self.assertTrue(np.array_equal(fl_a, fl_p))

    def test_trim_art_and_plates_parity(self):
        rng = np.random.default_rng(108)
        # trim_fill_views and the RGBA samples used by the chart classifier
        tris = rng.uniform(-1.0, 1.0, (120, 3, 3))
        axes = np.eye(3, dtype=np.float64)
        inv_px = 1.0 / trim_art.VIEW_PIXEL
        v_axes = [((2, 1.0), (0, 1.0), (1, 1.0))]
        entry_a = {"occ": tris, "views": {}}
        entry_p = {"occ": tris, "views": {}}
        trim_art._fill_occ_views(entry_a, [0], v_axes, axes, inv_px)
        with _no_accel():
            trim_art._fill_occ_views(entry_p, [0], v_axes, axes, inv_px)
        self.assertTrue(np.array_equal(entry_a["views"][0][0], entry_p["views"][0][0]))

        image = rng.integers(0, 256, (32, 32, 4), dtype=np.uint8)
        points = rng.uniform(0, 32, (24, 3, 2))
        charts = [list(range(k, k + 3)) for k in range(0, len(points), 3)]
        ca = trim_art.classify_charts(charts, *trim_art.triangles_texels(image, points), 0.25)
        with _no_accel():
            cp = trim_art.classify_charts(charts, *trim_art.triangles_texels(image, points), 0.25)
        self.assertEqual(ca, cp)

        # plates depth_map & rest
        tri_list = []
        for idx in range(40):
            base = rng.uniform(-0.4, 0.4, 3)
            tri_list.append(
                (
                    (
                        tuple(base),
                        tuple(base + rng.uniform(-0.1, 0.1, 3)),
                        tuple(base + rng.uniform(-0.1, 0.1, 3)),
                    ),
                    int(idx % 3),
                    int(idx % 5),
                    int(idx % 2),
                )
            )
        dm_a = plates.depth_map(tri_list, "front", (-0.5, 0.5), (-0.5, 0.5))
        with _no_accel():
            dm_p = plates.depth_map(tri_list, "front", (-0.5, 0.5), (-0.5, 0.5))
        self.assertTrue(np.array_equal(dm_a.depth, dm_p.depth))
        self.assertTrue(np.array_equal(dm_a.cls, dm_p.cls))
        self.assertTrue(np.array_equal(dm_a.feat, dm_p.feat))
        self.assertTrue(np.array_equal(dm_a.sec, dm_p.sec))

        ok = np.isfinite(dm_a.depth)
        r_a = plates.rest(dm_a, slice(5, 45), slice(5, 45), (0.0, 0.0), ok[5:45, 5:45])
        with _no_accel():
            r_p = plates.rest(dm_p, slice(5, 45), slice(5, 45), (0.0, 0.0), ok[5:45, 5:45])
        self.assertEqual(type(r_a), type(r_p))
        if r_a is not None:
            for a, b in zip(r_a, r_p, strict=True):
                if isinstance(a, np.ndarray):
                    self.assertTrue(np.array_equal(a, b))
                else:
                    self.assertEqual(a, b)

    def test_sound_ima_and_sweep_parity(self):
        rng = np.random.default_rng(109)
        pcm = rng.integers(-32000, 32000, (10, 64), dtype=np.int64)
        start = rng.integers(0, 89, 10, dtype=np.int64)
        nibs_a, end_a, err_a = wwise_bank._encode_blocks(pcm, start)
        with _no_accel():
            nibs_p, end_p, err_p = wwise_bank._encode_blocks(pcm, start)
        self.assertTrue(np.array_equal(nibs_a, nibs_p))
        self.assertTrue(np.array_equal(end_a, end_p))
        self.assertTrue(np.array_equal(err_a, err_p))

        # Encode valid Wwise IMA blocks and test decode parity
        raw_bytes = b"".join(
            int(pcm[i, 0]).to_bytes(2, "little", signed=True)
            + bytes([int(start[i]), 0])
            + bytes(int(nibs_a[i, k]) | (int(nibs_a[i, k + 1]) << 4) for k in range(0, 64, 2))
            for i in range(len(pcm))
        )
        dec_a = wwise_bank.decode_ima_arrays(raw_bytes, channels=1)
        with _no_accel():
            dec_p = wwise_bank.decode_ima_arrays(raw_bytes, channels=1)
        self.assertTrue(np.array_equal(dec_a[0], dec_p[0]))

        # sound_sweep_loop parity against exact Python loop
        n_samp = 2000
        bank_rpm = np.linspace(1000.0, 7500.0, n_samp)
        grid = np.linspace(1000.0, 7500.0, 16)
        xf_grid = np.linspace(0.2, 1.0, 16)
        vol_grid = np.linspace(0.5, 1.2, 16)
        step_grid = np.linspace(0.6, 1.8, 16)
        src = np.sin(np.linspace(0.0, 20.0, 512))
        out_a = np.zeros(n_samp, dtype=np.float64)
        self.assertTrue(_accel.sound_sweep_loop(bank_rpm, grid, xf_grid, vol_grid, step_grid, src, out_a))
        out_p = np.zeros(n_samp, dtype=np.float64)
        n_src = len(src)
        xf_gain = np.interp(bank_rpm, grid, xf_grid)
        nz = np.flatnonzero(xf_gain > 0)
        cum = np.cumsum(np.interp(bank_rpm, grid, step_grid))
        pos = np.fmod(cum[nz], n_src)
        i0 = pos.astype(np.int64)
        frac = pos - i0
        i1 = i0 + 1
        i1[i1 == n_src] = 0
        vol_gain = np.interp(bank_rpm[nz], grid, vol_grid)
        out_p[nz] += xf_gain[nz] * vol_gain * (src[i0] * (1.0 - frac) + src[i1] * frac)
        self.assertTrue(np.array_equal(out_a, out_p))

    def test_cutout_and_glass_parity(self):
        rng = np.random.default_rng(110)
        # cutout_tri: shape with opaque ring + inner transparent hole
        alpha = np.zeros((64, 64), dtype=bool)
        alpha[12:52, 12:52] = True
        alpha[24:40, 24:40] = False  # hole
        pts = [(4.0, 4.0), (60.0, 8.0), (10.0, 58.0)]
        res_a = _accel.cutout_tri(alpha, pts, 0.5, cutout.CUT_MIN_HIDDEN, cutout.CUT_MIN_TEXELS, cutout.MASK_MARGIN)
        self.assertIsNotNone(res_a)
        ins_a, pas_a, fb_a, out_a = res_a
        # Compare against pure-Python cutout pipeline on same triangle
        mask, x0, y0, ins_p, pas_p = cutout._tri_mask(alpha, (64, 64), pts)
        pieces, fb_p = cutout.mask_triangles(mask, x0, y0, 0.5)
        (ax, ay), (bx, by), (qx, qy) = pts
        flip_src = (bx - ax) * (qy - ay) - (by - ay) * (qx - ax) < 0
        py_out = []
        for piece in pieces:
            poly = cutout.clip_to_triangle(piece, pts)
            for k in range(1, len(poly) - 1):
                tri = (poly[0], poly[k], poly[k + 1])
                (px_, py_), (rx_, ry_), (sx_, sy_) = tri
                if abs((rx_ - px_) * (sy_ - py_) - (ry_ - py_) * (sx_ - px_)) < 1e-9:
                    continue
                flip = (rx_ - px_) * (sy_ - py_) - (ry_ - py_) * (sx_ - px_) < 0
                py_out.append(tri if flip == flip_src else (tri[0], tri[2], tri[1]))
        self.assertEqual((ins_a, pas_a, bool(fb_a)), (ins_p, pas_p, bool(fb_p)))
        self.assertTrue(np.array_equal(out_a, np.asarray(py_out, dtype=np.float64)))

        # glass _Pane (filled_and_rim, past_many, lift_many) and _fin_heights
        items = []
        for i in range(6):
            for j in range(6):
                x0g, y0g = -0.3 + i * 0.1, -0.3 + j * 0.1
                x1g, y1g = x0g + 0.1, y0g + 0.1
                p0 = (x0g, y0g, 0.01 * (i + j))
                p1 = (x1g, y0g, 0.01 * (i + 1 + j))
                p2 = (x1g, y1g, 0.01 * (i + 1 + j + 1))
                p3 = (x0g, y1g, 0.01 * (i + j + 1))
                nrm = ((0.0, 0.0, 1.0), (0.0, 0.0, 1.0), (0.0, 0.0, 1.0))
                items.append(((p0, p1, p2), nrm, None, None))
                items.append(((p0, p2, p3), nrm, None, None))
        pane_a = glass._Pane(items, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        with _no_accel():
            pane_p = glass._Pane(items, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        self.assertEqual(pane_a.filled, pane_p.filled)
        self.assertEqual(pane_a.rim, pane_p.rim)

        qpts = [(float(s), float(t)) for s, t in rng.uniform(-0.4, 0.4, (40, 2))]
        past_a = pane_a.past_many(qpts)
        lift_a = pane_a.lift_many(qpts)
        with _no_accel():
            past_p = pane_p.past_many(qpts)
            lift_p = pane_p.lift_many(qpts)
        self.assertEqual(past_a, past_p)
        self.assertEqual(lift_a, lift_p)

        fin_tris = rng.uniform(-0.5, 0.5, (25, 3, 3)).tolist()
        fh_a = glass._fin_heights(fin_tris, (0.0, 1.0, 0.0))
        with _no_accel():
            fh_p = glass._fin_heights(fin_tris, (0.0, 1.0, 0.0))
        self.assertEqual(fh_a, fh_p)

    def test_car_render_full_pipeline_parity(self):
        rng = np.random.default_rng(111)
        # Synthetic scene with exterior opaque, interior opaque, glass, and lens triangles.
        n_tris = 80
        centers = rng.uniform(-0.8, 0.8, (n_tris, 3)).astype(np.float32)
        offsets = rng.uniform(-0.25, 0.25, (n_tris, 3, 3)).astype(np.float32)
        pos = centers[:, None, :] + offsets
        nrm = rng.normal(size=(n_tris, 3, 3)).astype(np.float32)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-6)
        uv = rng.uniform(0.0, 1.0, (n_tris, 3, 2)).astype(np.float32)
        ao = rng.uniform(0.3, 1.0, (n_tris, 3)).astype(np.float32)
        tex = rng.random((16, 16, 4), dtype=np.float32)
        mats = [
            car_render.Material("paint", tex, np.array([0.6, 0.1, 0.1], np.float32), packed=True),
            car_render.Material("interior", None, np.array([0.1, 0.1, 0.12], np.float32)),
            car_render.Material("glass", tex, np.array([0.2, 0.2, 0.2], np.float32)),
            car_render.Material("lens", tex, np.array([0.8, 0.1, 0.1], np.float32), lens=car_render.Lens(floor=0.2)),
        ]
        mat = np.zeros(n_tris, dtype=np.int32)
        mat[40:60] = 1
        mat[60:72] = 2
        mat[72:] = 3
        inside = np.zeros(n_tris, dtype=bool)
        inside[40:60] = True
        scene = car_render.Scene(pos=pos, nrm=nrm, uv=uv, ao=ao, mat=mat, materials=mats, inside=inside)

        view = car_render._View(scene, car_render.VANILLA_CAMERA, 96, 48)
        frame_a = car_render.rasterize(scene, view)
        with _no_accel():
            frame_p = car_render.rasterize(scene, view)
        self.assertTrue(np.array_equal(frame_a.sx, frame_p.sx))
        self.assertTrue(np.array_equal(frame_a.sy, frame_p.sy))
        self.assertTrue(np.array_equal(frame_a.sw, frame_p.sw))
        self.assertTrue(np.array_equal(frame_a.depth, frame_p.depth))
        self.assertTrue(np.array_equal(frame_a.tri, frame_p.tri))
        hit = np.flatnonzero(frame_a.tri >= 0)
        if len(hit):
            sa = car_render._surface(scene, view, frame_a.sx, frame_a.sy, frame_a.sw, hit, frame_a.tri[hit])
            with _no_accel():
                sp = car_render._surface(scene, view, frame_p.sx, frame_p.sy, frame_p.sw, hit, frame_p.tri[hit])
            for arr_a, arr_p in zip(sa, sp, strict=True):
                self.assertTrue(np.array_equal(arr_a, arr_p))

        img_a = car_render.render(scene, width=96, height=48)
        with _no_accel():
            img_p = car_render.render(scene, width=96, height=48)
        self.assertTrue(np.array_equal(img_a, img_p))

        # Projected winding must filter the same original triangle IDs before either
        # opaque kernel, even with unrelated normals and a second interior pass.
        mats[0].cull_backfaces = True
        culled = car_render.rasterize(scene, view)
        with _no_accel():
            reference = car_render.rasterize(scene, view)
        self.assertFalse(np.array_equal(culled.tri, frame_a.tri))
        self.assertTrue(np.array_equal(culled.tri, reference.tri))
        self.assertTrue(np.array_equal(culled.depth, reference.depth))

    def test_pr668_review_regressions(self):
        # 1. Exact 128 mean over 49 texels now produces one solid colour cell.
        texels = np.full((49, 4), [128, 128, 128, 255], dtype=np.int16)
        self.assertEqual(
            trim_art.classify_charts([[0]], texels, np.array([0, 49]), 1.0),
            [(trim_art.GREY, (16, 32, 16))],
        )

        # 2. single_link: exact Euclidean distance 0.2 boundary.
        pts_sl = [(0.0, 0.0, 0.0), (0.072, 0.16, 0.096)]
        ga = lights._single_link(pts_sl, 0.2)
        with _no_accel():
            gp = lights._single_link(pts_sl, 0.2)
        self.assertEqual([sorted(g) for g in ga], [sorted(g) for g in gp])

        # 3. glass_pane_lift_batch: half-step rounding near 0.00005 falls back cleanly to Python round().
        items = [(((0.0, 0.0, 0.0), (0.1, 0.0, 0.0), (0.0, 0.1, 0.0)), ((0, 0, 1), (0, 0, 1), (0, 0, 1)), None, None)]
        pane = glass._Pane(items, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        q_half = [(0.00005, 0.00005)]
        la = pane.lift_many(q_half)
        with _no_accel():
            lp = pane.lift_many(q_half)
        self.assertEqual(la, lp)

        # 4. lenses_closing: NaN in values triggers clean fallback (returns None).
        pos_l = np.array([[i * 0.05, 0.0, 0.0] for i in range(6)], dtype=np.float64)
        vals = np.array([0.1, np.nan, 0.3, 0.2, 0.4, 0.5], dtype=np.float64)
        self.assertIsNone(_accel.lenses_closing(pos_l, vals, 0.08))

        # 5. plates_rest: synthetic 100-cell near-tie falls back cleanly to exact NumPy winner.
        d = np.array([0.0] + [0.07] * 99, dtype=np.float64)
        y = np.array([0.0] * 99 + [0.01], dtype=np.float64)
        s = np.zeros(100, dtype=np.float64)
        fast_pr = _accel.plates_rest(
            d, y, s, plates._REST_T_VALS, plates._REST_ABS_T, plates._REST_B_VALS, plates.OPENING
        )
        self.assertTrue(fast_pr is None or fast_pr[0] >= 0)
        dm = plates.DepthMap(
            end="front",
            s0=0.0,
            y1=0.1,
            depth=d.reshape(10, 10),
            cls=np.zeros((10, 10), dtype=np.int8),
            sec=np.zeros((10, 10), dtype=np.int16),
            names=["body"],
            feat=np.zeros((10, 10), dtype=np.int8),
        )
        ok_dm = np.ones((10, 10), dtype=bool)
        ra = plates.rest(dm, slice(0, 10), slice(0, 10), (0.0, 0.0), ok_dm)
        with _no_accel():
            rp = plates.rest(dm, slice(0, 10), slice(0, 10), (0.0, 0.0), ok_dm)
        self.assertEqual(ra[:3], rp[:3])
        self.assertTrue(np.array_equal(ra[3], rp[3]))

        # 6. cutout_tri: extreme finite coords clamp safely without UB; non-finite coords return None.
        alpha = np.ones((16, 16), dtype=bool)
        res_big = _accel.cutout_tri(alpha, [(0.0, 0.0), (1e20, 0.0), (0.0, 1.0)], 0.5, 4, 8, 2)
        self.assertIsNotNone(res_big)
        self.assertEqual(res_big[:2], (0, 0))
        self.assertIsNone(_accel.cutout_tri(alpha, [(0.0, 0.0), (float("nan"), 0.0), (0.0, 1.0)], 0.5, 4, 8, 2))

        # 7. Boundary rejections: empty sound src, object/empty image texels, mismatched dash shapes, readonly dst.
        out_snd = np.zeros(8, dtype=np.float64)
        self.assertFalse(
            _accel.sound_sweep_loop(
                np.zeros(0, dtype=np.float64),
                np.ones(8),
                np.ones(8),
                np.ones(8),
                np.array([0.0, 1.0]),
                np.array([1.0, 1.0]),
                out_snd,
            )
        )
        obj_img = np.empty((4, 4, 1), dtype=object)
        pts3 = np.zeros((1, 3, 2), dtype=np.float64)
        self.assertIsNone(_accel.triangles_texels(obj_img, pts3))
        self.assertIsNone(_accel.triangles_texels(np.zeros((0, 4, 4), dtype=np.uint8), pts3))
        tex_f = np.zeros((4, 4, 4), dtype=np.float32)
        self.assertIsNone(_accel.dash_sample_bilinear(tex_f, np.zeros(10, np.float64), np.zeros(1, np.float64)))
        ro_rgb = np.zeros((4, 4, 3), dtype=np.float32)
        ro_a = np.zeros((4, 4), dtype=np.float32)
        ro_rgb.setflags(write=False)
        self.assertFalse(
            _accel.dash_blend(ro_rgb, ro_a, np.zeros((4, 4, 3), np.float32), np.zeros((4, 4), np.float32), premul=True)
        )
        self.assertFalse(
            _accel.dash_blend(
                np.zeros((2, 4, 3), np.float32),
                np.zeros((2, 4), np.float32),
                np.zeros((4, 4, 3), np.float32),
                np.zeros((4, 4), np.float32),
                premul=True,
            )
        )
        self.assertFalse(
            _accel.dash_blend_sparse(
                ro_rgb,
                ro_a,
                0,
                0,
                np.zeros(2, np.int32),
                np.zeros(2, np.int32),
                np.zeros((2, 3), np.float32),
                np.zeros(2, np.float32),
                empty=False,
            )
        )

    def test_boundary_validation_and_edge_cases(self):
        # NaN in visibility raster second/third vertex must not be discarded by std::min/max.
        parts = np.array([[[1.0, 1.0, 1.0], [np.nan, 2.0, 1.0], [3.0, 3.0, 1.0]]], dtype=np.float64)
        owner = np.array([0], dtype=np.int64)
        da = np.zeros(16 * 16, dtype=np.float64)
        dp = np.zeros(16 * 16, dtype=np.float64)
        cov_a, box_a = visibility._raster(parts, owner, 16, da, None)
        with _no_accel():
            cov_p, box_p = visibility._raster(parts, owner, 16, dp, None)
        self.assertTrue(np.array_equal(cov_a, cov_p))
        self.assertTrue(np.array_equal(box_a, box_p))

        # Extreme finite UVs route safely to fallback without UB int64 cast.
        big_uv = np.array([[[0.0, 0.0], [1e18, 0.0], [0.0, 1e18]]], dtype=np.float64)
        self.assertIsNone(_accel.texels_many(big_uv))

        # Malformed DDS dimensions / short buffers return None so Python raises ValueError cleanly.
        self.assertIsNone(_accel.dds_encode_dxt1(b"\x00" * 16, 3, 4))
        self.assertIsNone(_accel.dds_encode_dxt5(b"\x00" * 10, 4, 4))

        # Non-float64 lens inputs fall back to NumPy to preserve float32 arithmetic.
        f32 = np.zeros((2, 3), dtype=np.float32)
        self.assertIsNone(_accel.lenses_intersect(f32, f32, f32, f32, f32, f32, f32, 0.4, 0.001))

        # Undersized/readonly depth buffer rejected at boundary.
        ro = np.zeros(16 * 16, dtype=np.float64)
        ro.setflags(write=False)
        self.assertIsNone(_accel.visibility_raster(np.zeros((1, 3, 3)), np.zeros(1, np.int64), 16, ro))
        self.assertIsNone(_accel.visibility_raster(np.zeros((1, 3, 3)), np.zeros(1, np.int64), 16, np.zeros(10)))

    def test_dds_decode_rgba_parity(self):
        import struct

        from dsfforza.formats import xds

        rng = np.random.default_rng(901)
        for fourcc, bpb in (
            (b"DXT1", 8),
            (b"DXT5", 16),
        ):
            for w, h in ((4, 4), (16, 12), (10, 6)):
                bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
                raw = rng.integers(0, 256, bw * bh * bpb, dtype=np.uint8).tobytes()
                a = xds.decode_rgba(raw, w, h, fourcc)
                with _no_accel():
                    p = xds.decode_rgba(raw, w, h, fourcc)
                self.assertEqual(a, p, f"mismatch for {fourcc} {w}x{h}")

        # Explicit DXT1 1-bit alpha blocks (c0 <= c1, index 3 = transparent black)
        dxt1_1bit = struct.pack("<HHI", 0x001F, 0xF800, 0xFFFFFFE4) + struct.pack("<HHI", 0xFFFF, 0xFFFF, 0xFFFFFFFF)
        a1 = xds.decode_rgba(dxt1_1bit, 8, 4, b"DXT1")
        with _no_accel():
            p1 = xds.decode_rgba(dxt1_1bit, 8, 4, b"DXT1")
        self.assertEqual(a1, p1)
        self.assertEqual(tuple(a1[12:16]), (0, 0, 0, 0))
        self.assertEqual(tuple(a1[16:20]), (0, 0, 0, 0))

    def test_dash_curves_raster_signed_parity(self):
        rng = np.random.default_rng(902)
        pts_c = rng.uniform(2.0, 28.0, (40, 3, 2)).astype(np.float32)
        uv_c = np.tile(np.array([[[0.0, 0.0], [0.5, 0.0], [1.0, 1.0]]], dtype=np.float32), (40, 1, 1))
        for sign in (1, -1):
            w_a = np.zeros((32, 32), dtype=np.float32)
            w_p = np.zeros((32, 32), dtype=np.float32)
            dash_scene._rasterize_curves_batch(w_a, pts_c, uv_c, sign=sign)
            with _no_accel():
                dash_scene._rasterize_curves_batch(w_p, pts_c, uv_c, sign=sign)
            self.assertTrue(np.array_equal(w_a, w_p), f"sign={sign} mismatch")

    def test_wheel_face_raster_parity(self):
        rng = np.random.default_rng(903)
        tris = rng.uniform(-0.35, 0.35, (120, 3, 3)).astype(np.float64)
        # Include origin-straddling, degenerate, and NaN triangles.
        tris[0] = [[0.1, -0.1, -0.1], [0.1, 0.2, -0.05], [0.1, -0.05, 0.2]]
        tris[1] = [[0.05, 0.1, 0.1], [0.05, 0.1, 0.1], [0.05, 0.2, 0.1]]
        tris[2] = [[np.nan, 0.1, 0.1], [0.1, 0.2, 0.1], [0.1, 0.1, 0.2]]
        centre = (0.01, -0.02)
        radii = np.linspace(0.02, 0.32, 24)
        idx_a, w_a = wheels.face_raster(tris, centre, radii, 96)
        with _no_accel():
            idx_p, w_p = wheels.face_raster(tris, centre, radii, 96)
        self.assertTrue(np.array_equal(idx_a, idx_p))
        self.assertTrue(np.array_equal(w_a, w_p))

    def test_wheel_turn_2d_bvh_parity(self):
        rng = np.random.default_rng(904)
        # n >= 64 exercises the 2D (x, r) BVH inside dsff_wheel_turn.
        tri = rng.uniform(-0.8, 0.8, (180, 3, 3)).astype(np.float64)
        rays = np.column_stack(
            (
                rng.uniform(-0.2, 0.2, 120),
                rng.uniform(-0.3, 0.3, 120),
                rng.uniform(-0.3, 0.3, 120),
                rng.uniform(0.0, 1.0, 120),
                rng.uniform(0.05, 1.0, 120),
            )
        )
        ba = wheels._blocked_turn(rays, tri)
        with _no_accel():
            bp = wheels._blocked_turn(rays, tri)
        self.assertTrue(np.array_equal(ba, bp))

    def test_damage_grid_nearest_parity(self):
        from dsfforza.convert.damage.core import Grid

        rng = np.random.default_rng(905)
        for n_pts in (40, 420):
            pts = rng.uniform(-1.0, 1.0, (n_pts, 3))
            # Add exact duplicate vertices to test identical-position tie handling.
            pts[1] = pts[0]
            pts[2] = pts[0]
            g = Grid([tuple(p) for p in pts.tolist()], list(range(n_pts)), cell=0.25)
            q = rng.uniform(-1.4, 1.4, (90, 3))
            q[0] = pts[0]
            q[1] = [5.0, -5.0, 5.0]  # far query requiring ring expansion
            da, ia, la = g.nearest_arrays(q, 6)
            with _no_accel():
                dp, ip, lp = g.nearest_arrays(q, 6)
            self.assertTrue(np.array_equal(la, lp))
            self.assertTrue(np.array_equal(ia, ip))
            self.assertTrue(np.array_equal(da, dp))
            # Non-finite query routes to slow fallback and raises ValueError identically.
            with self.assertRaises(ValueError):
                g.nearest_arrays(np.array([[np.nan, 0.0, 0.0]]), 6)

    def test_damage_uv1_lookup_parity(self):
        from dsfforza.convert.damage.core import Box
        from dsfforza.convert.damage.uv import Uv1Field

        rng = np.random.default_rng(906)
        n_tris = 140
        centers = rng.uniform(-1.0, 1.0, (n_tris, 3))
        tris = []
        for i in range(n_tris):
            c = centers[i]
            pts = tuple(tuple((c + rng.uniform(-0.12, 0.12, 3)).tolist()) for _ in range(3))
            uvs = tuple(tuple(rng.uniform(0.0, 1.0, 2).tolist()) for _ in range(3))
            nrm = rng.uniform(-1.0, 1.0, 3)
            nrm /= np.linalg.norm(nrm)
            tris.append((pts, uvs, (0, i % 3), b"MAT0" if i % 2 == 0 else b"MAT1", i % 2 == 0, tuple(nrm.tolist())))
        field = Uv1Field(tris, Box((-1.2, -1.2, -1.2), (1.2, 1.2, 1.2)))
        qs = [
            (
                tuple(rng.uniform(-1.1, 1.1, 3).tolist()),
                (0, i % 3),
                b"MAT0" if i % 2 == 0 else b"MAT1",
                i % 2 == 0,
                i % 5 == 0,
                tuple(rng.uniform(-1.0, 1.0, 3).tolist()) if i % 3 != 0 else None,
                i % 4 if i % 7 == 0 else None,
                False,
            )
            for i in range(85)
        ]
        res_a = field.lookup_many(qs)
        with _no_accel():
            res_p = field.lookup_many(qs)
        self.assertEqual(res_a, res_p)

    def test_damage_votes_and_border_motion_parity(self):
        import math
        from types import SimpleNamespace

        from dsfforza.convert.damage.core import SEAM_BORDER, Box
        from dsfforza.convert.damage.plan import DamagePlan

        rng = np.random.default_rng(907)
        # 1. dsff_border_motion vs exact Python 27-neighbor search.
        n_pts = 240
        pts = rng.uniform(-0.8, 0.8, (n_pts, 3))
        pids = rng.integers(0, 6, n_pts, dtype=np.int32)
        fast = _accel.border_motion(pts, pids, SEAM_BORDER)
        self.assertIsNotNone(fast)
        cells: dict[tuple[int, int, int], list[int]] = {}
        for i, p in enumerate(pts.tolist()):
            ck = tuple(int(math.floor(c / SEAM_BORDER)) for c in p)
            cells.setdefault(ck, []).append(i)
        for i, p in enumerate(pts.tolist()):
            if int(fast[i]) == -2:
                continue
            ck = tuple(int(math.floor(c / SEAM_BORDER)) for c in p)
            best = None
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        for m in cells.get((ck[0] + dx, ck[1] + dy, ck[2] + dz), ()):
                            if pids[m] == pids[i]:
                                continue
                            d = math.dist(pts[m], p)
                            if d <= SEAM_BORDER and (best is None or d < best[0]):
                                best = (d, m)
            expected = -1 if best is None else best[1]
            self.assertEqual(int(fast[i]), expected, f"border_motion mismatch at i={i}")

        # 2. DamagePlan._votes: compare accel path against pure-NumPy/Python fallback directly.
        n_tris = 90
        centers = rng.uniform(-0.9, 0.9, (n_tris, 3))
        corners = centers[:, None, :] + rng.uniform(-0.15, 0.15, (n_tris, 3, 3))
        cr = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        clen = np.linalg.norm(cr, axis=1, keepdims=True)
        tnormals = np.where(clen > 1e-12, cr / np.where(clen > 1e-12, clen, 1.0), 0.0)
        pair_list = [(0, int(v)) for v in rng.integers(0, 5, n_tris).tolist()]
        host_tris = [
            (tuple(tuple(corners[t, c].tolist()) for c in range(3)), pair_list[t], tuple(tnormals[t].tolist()), False)
            for t in range(n_tris)
        ]
        f_mock = SimpleNamespace(tris=host_tris, _tri_index={})
        plan = DamagePlan.__new__(DamagePlan)
        plan._grids = {}
        plan.forza_box = Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
        allowed = {(0, p) for p in range(5)}
        index = plan._tri_index(f_mock, allowed)
        q_pts = [tuple(p) for p in rng.uniform(-1.0, 1.0, (70, 3)).tolist()]
        nrm_raw = rng.uniform(-1.0, 1.0, (70, 3))
        nrm_raw /= np.linalg.norm(nrm_raw, axis=1, keepdims=True)
        q_nrms = [tuple(nrm_raw[i].tolist()) if i % 2 == 0 else None for i in range(70)]
        for reach in (None, 0.25):
            va = plan._votes(index, f_mock, q_pts, q_nrms, reach)
            with _no_accel():
                vp = plan._votes(index, f_mock, q_pts, q_nrms, reach)
            self.assertEqual(va, vp, f"damage_votes mismatch for reach={reach}")

    def test_body_sky_bvh4_and_refine_parity(self):
        from dsfforza.convert.forza2dsf import vertices as f2d_vert

        rng = np.random.default_rng(908)
        n_tris = 80
        base_centers = rng.uniform(-1.0, 1.0, (n_tris, 3))
        base_tris = base_centers[:, None, :] + rng.uniform(-0.2, 0.2, (n_tris, 3, 3))
        extra_tris = np.array(
            [
                [[-0.3, 0.5, -0.3], [0.3, 0.5, -0.3], [0.0, 0.5, 0.3]],
                [[-0.2, 0.6, -0.2], [0.2, 0.6, -0.2], [0.0, 0.6, 0.2]],
            ],
            dtype=np.float64,
        )

        def make_sec(name, arr):
            verts = [
                carbin.Vertex(tuple(p.tolist()), (0.0, 0.0), (0.0, 0.0), tuple(n.tolist()))
                for p, n in zip(arr.reshape(-1, 3), rng.uniform(-1.0, 1.0, (len(arr) * 3, 3)), strict=True)
            ]
            idx = list(range(len(verts)))
            sub = carbin.SubSection(
                material="body_paint",
                lod=0,
                index_type=4,
                uv_transform=(0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0),
                indices=idx,
            )
            return carbin.Section(
                name=name,
                offset=(0.0, 0.0, 0.0),
                target_min=(-2.0, -2.0, -2.0),
                target_max=(2.0, 2.0, 2.0),
                lod_vertices=verts,
                lod0_vertices=verts,
                subsections=[sub],
            )

        s_base = make_sec("base", base_tris)
        s_extra = make_sec("extra", extra_tris)
        f2d_vert._body_sky_cache.clear()
        base_sky = f2d_vert.body_skies([s_base], 0, occluders=[s_base])
        ref_sky = f2d_vert.body_skies_refine(
            [s_base], 0, base_sky=base_sky, base_occluders=[s_base], extra_occluders=[s_extra]
        )
        f2d_vert._body_sky_cache.clear()
        with _no_accel():
            py_sky = f2d_vert.body_skies([s_base], 0, occluders=[s_base, s_extra])
        pid = id(s_base.lod0_vertices)
        self.assertTrue(np.array_equal(ref_sky[pid], py_sky[pid]))

    def test_lzx_verbatim_aligned_uncompressed_and_e8_parity(self):
        import struct

        # 1. Empty stream (size == 0) across all supported window sizes.
        for wb in lzx.POSITION_SLOTS:
            self.assertEqual(lzx.xmem_decompress(b"", 0, wb), b"")

        # 2. Verbatim block with literals, long match (length tree), R0/R1/R2 repeats, and E8 translation.
        w = _LzxBitWriter()
        w.write(1, 1)  # E8 enabled
        w.write(0, 16)
        w.write(4096, 16)  # intel_filesize = 4096
        lits = [0xE8, 200, 0, 0, 0, 0xE8, 0xFE, 0xFF, 0xFF, 0xFF, 0xE8, 0x0F, 0x27, 0, 0] + [
            ord("A"),
            ord("B"),
            ord("C"),
            ord("D"),
            ord("E"),
        ]
        tokens = lits + [("off", 5, 12), ("r", 0, 3), ("off", 3, 4), ("r", 1, 2), ("r", 2, 3)] + [ord("x")] * 12
        total = len(lits) + 12 + 3 + 4 + 2 + 3 + 12
        _lzx_build_block(w, lzx.VERBATIM, tokens, total, with_lengths=True)
        blob_verb = _lzx_xmem([(total, w.finish())])

        # 3. Aligned-offset block hitting extra > 3, extra == 3, 0 < extra < 3, extra == 0.
        w2 = _LzxBitWriter()
        w2.write(0, 1)
        seed = [i & 0xFF for i in range(40)]
        aligned_tokens = seed + [("off", 1, 3), ("off", 3, 4), ("off", 10, 5), ("off", 30, 6)]
        total2 = len(seed) + 3 + 4 + 5 + 6
        _lzx_build_block(w2, lzx.ALIGNED, aligned_tokens, total2)
        blob_aligned = _lzx_xmem([(total2, w2.finish())])

        # 4. Odd-length uncompressed block (alignment + odd pad byte + R0/R1/R2 carry) followed by verbatim block.
        w3 = _LzxBitWriter()
        w3.write(0, 1)
        w3.write(lzx.UNCOMPRESSED, 3)
        w3.write(0, 16)
        w3.write(5, 8)
        w3.align_uncompressed()
        raw_uncomp = w3.out + struct.pack("<3I", 3, 2, 1) + b"Hello" + b"\x00"
        w3b = _LzxBitWriter()
        _lzx_build_block(w3b, lzx.VERBATIM, [("r", 0, 6)], 6)
        blob_uncomp = _lzx_xmem([(11, bytes(raw_uncomp) + w3b.finish())])

        # 5. Match crossing chunk boundary across two frames (window_bits 15).
        w4 = _LzxBitWriter()
        w4.write(0, 1)
        _lzx_build_block(w4, lzx.VERBATIM, [ord("a"), ord("b"), ord("c"), ("off", 3, 5)], 8, window_bits=15)
        blob_cross = _lzx_xmem([(4, w4.finish()), (4, b"\x00\x00")])

        # 6. Odd-length uncompressed block ending at an XMemCompress chunk boundary (#1064).
        w5a = _LzxBitWriter()
        w5a.write(0, 1)
        w5a.write(lzx.UNCOMPRESSED, 3)
        w5a.write(0, 16)
        w5a.write(3, 8)
        w5a.align_uncompressed()
        chunk5a = bytes(w5a.out) + struct.pack("<3I", 1, 1, 1) + b"abc" + b"\x00"
        w5b = _LzxBitWriter()
        w5b.write(lzx.UNCOMPRESSED, 3)
        w5b.write(0, 16)
        w5b.write(4, 8)
        w5b.align_uncompressed()
        chunk5b = bytes(w5b.out) + struct.pack("<3I", 1, 1, 1) + b"DEFG"
        blob_odd_boundary = _lzx_xmem([(3, chunk5a), (4, chunk5b)])

        for name, blob, sz, wb in (
            ("verbatim+e8", blob_verb, total, 17),
            ("aligned", blob_aligned, total2, 17),
            ("uncomp+odd+verb", blob_uncomp, 11, 17),
            ("cross-frame-w15", blob_cross, 8, 15),
            ("odd-uncomp-boundary", blob_odd_boundary, 7, 17),
        ):
            acc = lzx.xmem_decompress(blob, sz, wb)
            with _no_accel():
                py = lzx.xmem_decompress(blob, sz, wb)
            self.assertEqual(acc, py, f"LZX parity mismatch on {name}")

    def test_lzx_error_handling_parity(self):
        import struct

        # Bad block type (0)
        bad_blk = b"\xff" + struct.pack(">HH", 8, 4) + b"\x00\x00\x00\x00"
        # Over-subscribed pretree (all 20 symbols length 1)
        bits_val = (0 << 27) | (1 << 24) | 8
        stream = bytearray()
        word, n = 0, 0
        for val, nb in [(bits_val, 28)] + [(1, 4)] * 20:
            for i in range(nb - 1, -1, -1):
                word = (word << 1) | ((val >> i) & 1)
                n += 1
                if n == 16:
                    stream += struct.pack("<H", word)
                    word, n = 0, 0
        if n:
            stream += struct.pack("<H", word << (16 - n))
        over = b"\xff" + struct.pack(">HH", 8, len(stream)) + bytes(stream)

        def check_errors():
            for bad_wb in (14, 22):
                with self.assertRaises(lzx.LzxError):
                    lzx.xmem_decompress(b"", 0, bad_wb)
            with self.assertRaises(lzx.LzxError):
                lzx.xmem_decompress(b"", -1)
            with self.assertRaises(lzx.LzxError):
                lzx.xmem_decompress(b"", 4)
            with self.assertRaises(lzx.LzxError):
                lzx.xmem_decompress(b"\xff\x00\x10", 16)
            with self.assertRaises(lzx.LzxError):
                lzx.xmem_decompress(b"\x01", 16)
            with self.assertRaises(lzx.LzxError):
                lzx.xmem_decompress(bad_blk, 8)
            with self.assertRaises(lzx.LzxError):
                lzx.xmem_decompress(over, 8)

        check_errors()
        with _no_accel():
            check_errors()

    def test_gui_harmonic_fill_median_and_match_glyph_parity(self):
        rng = np.random.default_rng(1001)

        # 1. _harmonic_fill: interior hole + holes touching all 4 panel edges + all-unknown row.
        h, w = 28, 36
        rgb = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
        known = np.ones((h, w), dtype=bool)
        known[6:18, 8:24] = False  # interior hole
        known[0:2, 2:6] = False  # top edge
        known[h - 2 : h, 10:15] = False  # bottom edge
        known[10:15, 0:2] = False  # left edge
        known[12:17, w - 2 : w] = False  # right edge
        known[22, :] = False  # entire unknown row (triggers fallback init)

        for max_iters in (10, 5000):
            acc_hf = gui_assets._harmonic_fill(rgb, known, max_iters=max_iters, tol=1e-3)
            with _no_accel():
                py_hf = gui_assets._harmonic_fill(rgb, known, max_iters=max_iters, tol=1e-3)
            self.assertTrue(np.array_equal(acc_hf, py_hf), f"harmonic_fill mismatch at max_iters={max_iters}")

        # 2. recover_backdrop_from_masks (dsff_backdrop_median): cov 0, 1, 2 (half-to-even ties), 3+, alpha < 250.
        n_pics = 12
        pics = rng.integers(0, 256, (n_pics, 20, 24, 4), dtype=np.uint8)
        pics[..., 3] = 255
        pics[0, 3:6, 3:6, 3] = 249  # ignored (< 250)
        masks = rng.random((n_pics, 20, 24)) < 0.35
        masks[:, 8:12, 10:14] = True  # cov == 0
        # Force exact even-count half-integer medians: (2, 3) -> 2.5 -> 2; (3, 4) -> 3.5 -> 4
        masks[:, 2, 2] = True
        masks[0:2, 2, 2] = False
        pics[0, 2, 2] = [2, 3, 254, 255]
        pics[1, 2, 2] = [3, 4, 255, 255]
        panel = (1, 1, 23, 19)
        for fill_unknown in (False, True):
            acc_img, acc_cov = gui_assets.recover_backdrop_from_masks(pics, masks, panel, fill_unknown=fill_unknown)
            with _no_accel():
                py_img, py_cov = gui_assets.recover_backdrop_from_masks(pics, masks, panel, fill_unknown=fill_unknown)
            self.assertEqual(acc_img.px, py_img.px)
            self.assertTrue(np.array_equal(acc_cov, py_cov))

        # 3. match_glyph: shifted match + transparent pixels + tie-breaking.
        pic = rng.integers(0, 256, (60, 80, 4), dtype=np.uint8)
        glyph = rng.integers(0, 256, (14, 18, 4), dtype=np.uint8)
        glyph[..., 3] = 255
        glyph[0:3, 0:5, 3] = 100  # below 200 -> ignored
        on = glyph[..., 3] > 200
        # Place two non-overlapping identical perfect matches to verify row-major tie-breaking.
        for ty, tx in ((15, 22), (35, 42)):
            pic[ty : ty + 14, tx : tx + 18, :3][on] = glyph[..., :3][on]
        region = (10, 8, 65, 55)
        acc_m = gui_assets.match_glyph(pic, glyph, region)
        with _no_accel():
            py_m = gui_assets.match_glyph(pic, glyph, region)
        self.assertEqual(acc_m[1:], py_m[1:])
        self.assertAlmostEqual(acc_m[0], py_m[0], places=5)
        self.assertEqual(acc_m[1:], (22, 15))

    def test_body_sky_bvh_handle_and_ray_hits_parity(self):
        rng = np.random.default_rng(1101)
        tris = rng.uniform(-1.5, 1.5, (140, 3, 3))
        pts = rng.uniform(-1.0, 1.0, (45, 3))
        nrm = rng.normal(size=(45, 3))
        nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)
        hemi = rng.normal(size=(32, 3))
        hemi[:, 2] = np.abs(hemi[:, 2]) + 0.05
        hemi /= np.linalg.norm(hemi, axis=1, keepdims=True)

        # Persistent BVH sky query matches one-shot body_sky bit-for-bit.
        ref_sky = _accel.body_sky(pts, nrm, tris, hemi, 1e-4)
        with _accel.body_sky_bvh_create(tris) as bvh:
            self.assertIsNotNone(bvh)
            got_sky = bvh.query(pts, nrm, hemi, 1e-4)
            self.assertTrue(np.array_equal(got_sky, ref_sky))

            # Batch ray_hits_bvh vs _geom.ray_hit and cockpit.visibility._ray_hit.
            origins = rng.uniform(-1.2, 1.2, (80, 3))
            dirs = rng.normal(size=(80, 3))
            dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
            # Add edge cases: zero dir, NaN origin, large coords (> 1e4).
            dirs[0] = [0.0, 0.0, 0.0]
            origins[1] = [np.nan, 0.0, 0.0]
            origins[2] = [2e4, 0.0, 0.0]
            dirs[2] = [-1.0, 0.0, 0.0]
            tmax_arr = rng.uniform(0.2, 3.0, 80)
            tri_list = tris.tolist()

            for comp_dot, fn in ((False, _geom.ray_hit), (True, visibility._ray_hit)):
                # Unbounded t_max=None
                got_unb = bvh.ray_hits(origins, dirs, compensated_dot=comp_dot)
                exp_unb = np.array(
                    [
                        any(fn(o, d, t) is not None for t in tri_list)
                        for o, d in zip(origins.tolist(), dirs.tolist(), strict=True)
                    ],
                    dtype=bool,
                )
                self.assertTrue(np.array_equal(got_unb, exp_unb), f"unbounded mismatch comp_dot={comp_dot}")

                # Scalar t_max
                reach = 1.15
                got_sc = bvh.ray_hits(origins, dirs, t_max=reach, compensated_dot=comp_dot)
                exp_sc = np.array(
                    [
                        any((h := fn(o, d, t)) is not None and h < reach for t in tri_list)
                        for o, d in zip(origins.tolist(), dirs.tolist(), strict=True)
                    ],
                    dtype=bool,
                )
                self.assertTrue(np.array_equal(got_sc, exp_sc), f"scalar t_max mismatch comp_dot={comp_dot}")

                # Per-ray t_max
                got_arr = bvh.ray_hits(origins, dirs, t_max=tmax_arr, compensated_dot=comp_dot)
                exp_arr = np.array(
                    [
                        any((h := fn(o, d, t)) is not None and h < lim for t in tri_list)
                        for o, d, lim in zip(origins.tolist(), dirs.tolist(), tmax_arr.tolist(), strict=True)
                    ],
                    dtype=bool,
                )
                self.assertTrue(np.array_equal(got_arr, exp_arr), f"array t_max mismatch comp_dot={comp_dot}")

        # Empty BVH handle works cleanly.
        with _accel.body_sky_bvh_create(np.empty((0, 3, 3), dtype=np.float64)) as empty_bvh:
            self.assertIsNotNone(empty_bvh)
            self.assertTrue(np.array_equal(empty_bvh.ray_hits(origins[:5], dirs[:5]), np.zeros(5, dtype=bool)))

    def test_grid_handle_parity(self):
        from dsfforza.convert.damage.core import NEAREST_SLACK, Grid

        rng = np.random.default_rng(1102)
        for n_pts in (48, 460):
            pts = rng.uniform(-1.0, 1.0, (n_pts, 3))
            pts[1] = pts[0]
            g = Grid([tuple(p) for p in pts.tolist()], list(range(n_pts)), cell=0.25)
            _, _, _, _, pts_arr, _, accel_meta = g._ensure_arrays()
            q = rng.uniform(-1.5, 1.5, (80, 3))
            q[0] = pts[0]
            q[1] = [4.0, -4.0, 4.0]
            q[2] = [np.nan, 0.0, 0.0]

            ref = _accel.grid_nearest(pts_arr, accel_meta, q, 6, g.cell, NEAREST_SLACK)
            self.assertIsNotNone(ref)
            with _accel.grid_create(pts_arr, accel_meta, g.cell) as gh:
                self.assertIsNotNone(gh)
                got1 = gh.nearest(q, 6, NEAREST_SLACK)
                got2 = _accel.grid_nearest_handle(gh, q, 6, NEAREST_SLACK)
                self.assertIsNotNone(got1)
                self.assertIsNotNone(got2)
                for got in (got1, got2):
                    self.assertTrue(np.array_equal(ref[2], got[2]))
                    self.assertTrue(np.array_equal(ref[3], got[3]))
                    ok = ref[3] == 0
                    self.assertTrue(np.array_equal(ref[0][ok], got[0][ok]))
                    self.assertTrue(np.array_equal(ref[1][ok], got[1][ok]))

    def test_car_render_top_left_alpha_coverage_and_iou_parity(self):
        rng = np.random.default_rng(1103)
        w, h = 64, 48
        # 1. Top-left fragments parity including shared edges right through pixel centers (x+0.5, y+0.5).
        sx = np.concatenate(
            [
                np.array(
                    [
                        [10.5, 30.5, 10.5],
                        [30.5, 30.5, 10.5],  # shares diagonal (30.5,10.5)-(10.5,30.5)
                        [10.5, 30.5, 20.5],  # horizontal edge at y=10.5
                        [10.5, 20.5, 30.5],  # reversed winding
                    ],
                    dtype=np.float64,
                ),
                rng.uniform(-4.0, w + 4.0, (40, 3)),
            ]
        )
        sy = np.concatenate(
            [
                np.array(
                    [
                        [10.5, 10.5, 30.5],
                        [10.5, 30.5, 30.5],
                        [10.5, 10.5, 20.5],
                        [20.5, 30.5, 20.5],
                    ],
                    dtype=np.float64,
                ),
                rng.uniform(-4.0, h + 4.0, (40, 3)),
            ]
        )
        sw = rng.uniform(0.1, 2.0, (len(sx), 3))
        for tl in (False, True):
            ka, wa, ta = _accel.car_render_fragments(sx, sy, sw, w, h, top_left=tl)
            with _no_accel():
                kp, wp, tp = car_render._fragments(sx, sy, sw, w, h, top_left=tl)
            # Compare multiset of (t, k, w) sorted by (t, k).
            oa = np.lexsort((ka, ta))
            op = np.lexsort((kp, tp))
            self.assertTrue(np.array_equal(ta[oa], tp[op]), f"top_left={tl} tri mismatch")
            self.assertTrue(np.array_equal(ka[oa], kp[op]), f"top_left={tl} pixel mismatch")
            self.assertTrue(np.array_equal(wa[oa], wp[op]), f"top_left={tl} depth mismatch")

        # 2. car_render_opaque_alpha vs car_render._raster_opaque with alpha_test=True and bias_ctx.
        n_tris = 70
        centers = rng.uniform(-0.7, 0.7, (n_tris, 3)).astype(np.float32)
        pos = centers[:, None, :] + rng.uniform(-0.3, 0.3, (n_tris, 3, 3)).astype(np.float32)
        nrm = rng.normal(size=(n_tris, 3, 3)).astype(np.float32)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-6)
        uv = rng.uniform(-0.5, 1.5, (n_tris, 3, 2)).astype(np.float32)
        uv[0] = [[-1e-17, 0.2], [0.5, -1e-17], [1.0, 1.0]]
        ao = np.ones((n_tris, 3), dtype=np.float32)
        tex_at = rng.random((16, 16, 4), dtype=np.float32)
        tex_at[:, :, 3] = (rng.random((16, 16)) > 0.45).astype(np.float32)
        tex_u8 = rng.integers(0, 256, size=(16, 16, 4), dtype=np.uint8)
        tex_u8[:, :, 3] = np.array([0, 64, 127, 128, 200, 255], dtype=np.uint8)[rng.integers(0, 6, size=(16, 16))]
        mats = [
            car_render.Material("paint", None, np.array([0.5, 0.2, 0.2], np.float32)),
            car_render.Material("textured", tex_at, np.array([1.0, 1.0, 1.0], np.float32), alpha_test=True),
            car_render.Material("textured_u8", tex_u8, np.array([1.0, 1.0, 1.0], np.float32), alpha_test=True),
        ]
        mat = (np.arange(n_tris) % 3).astype(np.int32)
        scene = car_render.Scene(pos=pos, nrm=nrm, uv=uv, ao=ao, mat=mat, materials=mats)
        view = car_render._View(scene, car_render.VANILLA_CAMERA, w, h)
        sx_s, sy_s, sw_s, ok_s, back_s = _accel.car_render_project(
            scene.pos, scene.nrm, view.eye, view.fwd, view.right, view.up, w, h, view.focal
        )
        tri_ids = np.flatnonzero(ok_s)
        bias_ctx = (
            rng.uniform(-1.0, 2.0, w * h).astype(np.float32),
            rng.uniform(-1.0, 2.0, w * h).astype(np.float32),
            rng.random(w * h) < 0.3,
        )
        for bctx in (None, bias_ctx):
            d_acc = np.full(w * h, -np.inf, dtype=np.float32)
            t_acc = np.full(w * h, -1, dtype=np.int64)
            alpha_tex = [m.texture if (m.alpha_test and m.texture is not None) else None for m in scene.materials]
            ok_call = _accel.car_render_opaque_alpha(
                sx_s,
                sy_s,
                sw_s,
                tri_ids,
                back_s,
                w,
                h,
                car_render.BACK_FACE_BIAS,
                d_acc,
                t_acc,
                scene.uv,
                scene.mat,
                alpha_tex,
                bias_ctx=bctx,
                int_bias=car_render.INTERIOR_BIAS,
                lens_bias=car_render.INTERIOR_LENS_BIAS,
            )
            self.assertTrue(ok_call)
            d_py = np.full(w * h, -np.inf, dtype=np.float32)
            t_py = np.full(w * h, -1, dtype=np.int64)
            with _no_accel():
                car_render._raster_opaque(
                    scene, view, sx_s, sy_s, sw_s, tri_ids, back_s, d_py, t_py, has_alpha_test=True, bias_ctx=bctx
                )
            self.assertTrue(np.array_equal(d_acc, d_py))
            self.assertTrue(np.array_equal(t_acc, t_py))

        # 3. car_render_coverage parity vs car_render.coverage
        cov_acc = _accel.car_render_coverage(scene.pos, view.eye, view.fwd, view.right, view.up, w, h, view.focal)
        with _no_accel():
            cov_py = car_render.coverage(scene, car_render.VANILLA_CAMERA, w, h)
        self.assertTrue(np.array_equal(cov_acc, cov_py))

        # 4. cov_iou_grid parity vs gui_assets._cov_iou_scorer
        obs_valid = rng.random((120, 180)) > 0.2
        obs_car = rng.random((120, 180)) > 0.5
        obs_car_valid = obs_car & obs_valid
        b_sum = int(obs_car_valid.sum())
        scorer = gui_assets._cov_iou_scorer(cov_py, obs_valid, obs_car_valid, b_sum)
        tx1s = np.array([50, 90, 120, 170, 220, -10, 120], dtype=np.int32)
        ty1s = np.array([60, 80, 100, 110, 130, 10, 100], dtype=np.int32)
        heights = np.array([40, 40, 65, 65, 95, 30, 0], dtype=np.int32)
        got_iou = _accel.cov_iou_grid(cov_py, obs_valid, obs_car_valid, b_sum, tx1s, ty1s, heights)
        exp_iou = np.array(
            [scorer(int(x), int(y), int(hh)) if hh > 0 else 0.0 for x, y, hh in zip(tx1s, ty1s, heights, strict=True)],
            dtype=np.float64,
        )
        self.assertTrue(np.array_equal(got_iou, exp_iou))
        # Empty coverage mask yields all zeros.
        empty_iou = _accel.cov_iou_grid(
            np.zeros((20, 30), dtype=bool), obs_valid, obs_car_valid, b_sum, tx1s, ty1s, heights
        )
        self.assertTrue(np.array_equal(empty_iou, np.zeros(len(tx1s), dtype=np.float64)))

    def test_dds_simd_uniform_inset_and_downsample_parity(self):
        rng = np.random.default_rng(1104)
        # Include uniform blocks, exact half-to-even inset steps (delta=8), and random blocks.
        rgba = rng.integers(0, 256, (64, 64, 4), dtype=np.uint8)
        rgba[0:4, 0:4] = [123, 45, 200, 180]  # uniform RGB + alpha
        rgba[0:4, 4:8] = [0, 0, 0, 0]
        rgba[0:4, 8:12] = [255, 255, 255, 255]
        # Half-to-even inset test block: values 10 and 18 (diff=8 -> inset=0.5) and 11 and 19.
        rgba[4:8, 0:4, :3] = 10
        rgba[4, 0, :3] = [18, 19, 26]
        rgba[4:8, 0:4, 3] = 20
        rgba[4, 0, 3] = 27
        raw = rgba.tobytes()

        d1_acc = dds.encode_dxt1(raw, 64, 64)
        d5_acc = dds.encode_dxt5(raw, 64, 64)
        with _no_accel():
            d1_py = dds.encode_dxt1(raw, 64, 64)
            d5_py = dds.encode_dxt5(raw, 64, 64)
        self.assertEqual(d1_acc, d1_py)
        self.assertEqual(d5_acc, d5_py)

        # Downsample parity across even, odd, small, and large dimensions.
        for w, h in ((2, 2), (3, 2), (6, 4), (15, 17), (33, 25), (64, 48)):
            img = rng.integers(0, 256, (h, w, 4), dtype=np.uint8).tobytes()
            got = _accel.dds_downsample_rgba(img, w, h)
            exp = dds.downsample(img, w, h)
            self.assertIsNotNone(got)
            self.assertEqual(got, exp, f"downsample mismatch for {w}x{h}")
        self.assertIsNone(_accel.dds_downsample_rgba(b"\x00" * 16, 1, 4))
        self.assertIsNone(_accel.dds_downsample_rgba(b"\x00" * 16, 4, 1))

    def test_ima_lookahead_blocks_parity(self):
        rng = np.random.default_rng(1105)
        # Mix smooth waves, steep step edges (triggering lookahead), and an empty sound length.
        s1 = np.zeros(64 * 6, dtype=np.int64)
        s1[100:140] = 28000
        s1[140:200] = -26000
        s1[240:300] = rng.integers(-30000, 30000, 60)
        s2 = rng.integers(-25000, 25000, 64 * 4, dtype=np.int64)
        lengths = [6, 0, 4]
        x = np.concatenate([s1, s2]).reshape(-1, 64)
        starts = rng.integers(0, 40, len(x), dtype=np.int64)
        blocks_acc = wwise_bank._pack_blocks(x, starts)
        blocks_py = blocks_acc.copy()

        self.assertTrue(_accel.ima_lookahead_blocks(x, blocks_acc, lengths))
        wwise_bank._lookahead_blocks(x, blocks_py, lengths)
        self.assertTrue(np.array_equal(blocks_acc, blocks_py))
        # Invalid start index (> 88) rejected cleanly without mutation.
        bad = blocks_acc.copy()
        bad[0, 2] = 99
        self.assertFalse(_accel.ima_lookahead_blocks(x, bad, lengths))

        # Verify sound_sweep_loop with xf_grid=None and NaN bank_rpm non-mutation guard.
        rpm = np.linspace(900.0, 8000.0, 500)
        grid = np.linspace(1000.0, 7500.0, 12)
        vol_grid = np.linspace(0.4, 1.1, 12)
        step_grid = np.linspace(0.5, 1.7, 12)
        src = np.cos(np.linspace(0.0, 15.0, 256))
        out_a = np.zeros(len(rpm), dtype=np.float64)
        self.assertTrue(_accel.sound_sweep_loop(rpm, grid, None, vol_grid, step_grid, src, out_a))
        cum = np.cumsum(np.interp(rpm, grid, step_grid))
        pos = np.fmod(cum, len(src))
        i0 = pos.astype(np.int64)
        frac = pos - i0
        i1 = np.where(i0 + 1 == len(src), 0, i0 + 1)
        out_p = np.interp(rpm, grid, vol_grid) * (src[i0] * (1.0 - frac) + src[i1] * frac)
        self.assertTrue(np.array_equal(out_a, out_p))
        bad_rpm = rpm.copy()
        bad_rpm[-1] = np.nan
        guard = np.full(len(rpm), 7.0, dtype=np.float64)
        self.assertFalse(_accel.sound_sweep_loop(bad_rpm, grid, None, vol_grid, step_grid, src, guard))
        self.assertTrue(np.array_equal(guard, np.full(len(rpm), 7.0, dtype=np.float64)))

    def test_xds_untile_parity(self):
        import struct

        from dsfforza.formats import xds

        rng = np.random.default_rng(1106)
        for fmt, (_, bsize) in sorted(xds.FORMATS.items()):
            for w, h in ((4, 4), (8, 8), (10, 6), (16, 12), (64, 32), (132, 76)):
                bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
                aw, ah = (bw + 31) & ~31, (bh + 31) & ~31
                payload = rng.integers(0, 256, aw * ah * bsize, dtype=np.uint8).tobytes()
                hdr = bytearray(xds.HEADER_SIZE)
                dword1 = fmt & 0x3F
                dword2 = ((w - 1) & 0x1FFF) | (((h - 1) & 0x1FFF) << 13)
                struct.pack_into(">II", hdr, 0x1C + 4, dword1, dword2)
                exp_blocks, exp_w, exp_h, _ = xds.untile(bytes(hdr) + payload)
                self.assertEqual((exp_w, exp_h), (w, h))
                got_blocks = _accel.xds_untile(payload, bw, bh, bsize)
                self.assertEqual(got_blocks, exp_blocks, f"xds_untile mismatch fmt={fmt} {w}x{h}")
        # Truncated payload parity
        short_pay = rng.integers(0, 256, 70, dtype=np.uint8).tobytes()
        hdr = bytearray(xds.HEADER_SIZE)
        struct.pack_into(">II", hdr, 0x1C + 4, 20, (31 & 0x1FFF) | ((31 & 0x1FFF) << 13))
        exp_short, _, _, _ = xds.untile(bytes(hdr) + short_pay)
        self.assertEqual(_accel.xds_untile(short_pay, 8, 8, 16), exp_short)

    def test_exposed_ray_visibility_parity(self):
        from dsfforza.convert.damage import exposed

        rng = np.random.default_rng(1107)
        n_tris = 45
        centers = rng.uniform(-0.8, 0.8, (n_tris, 3))
        tris = centers[:, None, :] + rng.uniform(-0.15, 0.15, (n_tris, 3, 3))
        n_occ = 120
        occ_c = rng.uniform(-1.0, 1.0, (n_occ, 3))
        occ_c[:, 1] += 0.35
        occ_tris = occ_c[:, None, :] + rng.uniform(-0.22, 0.22, (n_occ, 3, 3))
        occ_zid = rng.integers(-1, 4, n_occ, dtype=np.int8)
        dirs = np.stack(exposed._ray_directions(), axis=0)

        got_miss, got_panel = _accel.exposed_ray_visibility(
            tris, occ_tris, occ_zid, dirs, 4, ray_eps=exposed.RAY_EPS, ray_cell=exposed.RAY_CELL
        )
        ref_miss, ref_panel, origins, tri_idx, nrms = _exposed_ray_nofma_ref(tris, occ_tris, occ_zid, dirs, 4)
        self.assertTrue(np.array_equal(got_miss, ref_miss))
        self.assertTrue(np.array_equal(got_panel, ref_panel))

        # Agreement against exposed._ray_view_step directly (allowing <= 2 ULP BLAS FMA diff).
        py_miss = np.zeros(n_tris, dtype=np.float64)
        py_panel = np.zeros((n_tris, 4), dtype=np.float64)
        occ_verts = occ_tris.reshape(-1, 3)
        for d in dirs:
            exposed._ray_view_step(origins, tri_idx, nrms, d, occ_verts, occ_zid, py_miss, py_panel)
        self.assertTrue(np.allclose(got_miss, py_miss, rtol=0, atol=1e-14))
        self.assertTrue(np.allclose(got_panel, py_panel, rtol=0, atol=1e-14))

        # Empty occluders sets best_miss to 1.0 and best_panel to 0.0.
        em, ep = _accel.exposed_ray_visibility(
            tris[:4], np.zeros((0, 3, 3), dtype=np.float64), np.zeros(0, dtype=np.int8), dirs, 4
        )
        self.assertTrue(np.array_equal(em, np.ones(4, dtype=np.float64)))
        self.assertTrue(np.array_equal(ep, np.zeros((4, 4), dtype=np.float64)))

    def test_zbuffer_fragments_parity(self):
        from dsfforza.convert import dsf_materials

        rng = np.random.default_rng(1108)
        x0, y0 = -0.2, -0.2
        step_x, step_y = 0.01, 0.01
        w, h = 48, 40
        pos = rng.uniform(-0.25, 0.35, (60, 3, 3))
        # Include shared-edge triangles on exact grid centers and triangles straddling x < 0 (gx = -0.5 -> ix = 0).
        pos[0] = [[x0 - 0.012, y0 - 0.012, 0.5], [x0 + 0.05, y0 - 0.012, 0.6], [x0 - 0.012, y0 + 0.05, 0.7]]
        pos[1] = [[x0 + 0.105, y0 + 0.105, 0.3], [x0 + 0.205, y0 + 0.105, 0.4], [x0 + 0.105, y0 + 0.205, 0.5]]
        pos[2] = [[x0 + 0.205, y0 + 0.105, 0.4], [x0 + 0.205, y0 + 0.205, 0.6], [x0 + 0.105, y0 + 0.205, 0.5]]
        uvs = rng.uniform(0.0, 1.0, (60, 3, 2))

        for cull_sign in (-1, 0, 1):
            got = _accel.zbuffer_fragments(pos, uvs, x0, y0, w, h, cull_sign=cull_sign, step_x=step_x, step_y=step_y)
            exp = dsf_materials._zbuffer_fragments(
                pos, uvs, x0, y0, w, h, cull_sign=cull_sign, step_x=step_x, step_y=step_y
            )
            self.assertIsNotNone(got)
            for a, b in zip(got, exp, strict=True):
                self.assertTrue(np.array_equal(a, b), f"zbuffer_fragments mismatch cull_sign={cull_sign}")

        # Non-finite input returns None cleanly so Python raises ValueError.
        bad_pos = pos[:2].copy()
        bad_pos[0, 1, 0] = np.nan
        self.assertIsNone(_accel.zbuffer_fragments(bad_pos, uvs[:2], x0, y0, w, h, step_x=step_x, step_y=step_y))

    def test_refine_box_and_cov_iou_simd_parity(self):
        from dsfforza.game import gui_assets as ga

        rng = np.random.default_rng(1201)
        cov = np.zeros((94, 140), dtype=bool)
        cov[18:76, 15:125] = True
        cov[18:35, 15:40] = False  # sloped hood cutout
        cov[55:76, 30:48] = False  # wheel arch cutout

        obs_valid = rng.random((256, 512)) > 0.1
        obs_car = np.zeros((256, 512), dtype=bool)
        obs_car[75:205, 130:410] = True
        obs_car_valid = obs_car & obs_valid
        b_sum = int(obs_car_valid.sum())

        for box, sxy, sh, iters in (
            ((405, 208, 126), 4, 4, 8),
            ((415, 200, 134), 2, 2, 6),
            ((410, 205, 81), 1, 4, 6),  # clamps at ch=80
            ((410, 205, 254), 1, 4, 6),  # clamps at ch=255
            ((410, 205, 260), 1, 2, 4),  # fallback slot h > 255
            ((10, 10, 90), 2, 2, 4),  # partial off-screen clip
        ):
            ref = ga._refine_box(cov, box, obs_car, obs_valid, sxy, sh, iters, obs_car_valid=obs_car_valid, b_sum=b_sum)
            got = _accel.refine_box(cov, box, obs_valid, obs_car_valid, b_sum, sxy, sh, iters)
            self.assertIsNotNone(got)
            self.assertEqual(got[:3], ref[:3])
            self.assertEqual(got[3], ref[3])

        # Empty coverage mask returns initial box and 0.0.
        empty_cov = np.zeros((32, 48), dtype=bool)
        self.assertEqual(
            _accel.refine_box(empty_cov, (200, 150, 100), obs_valid, obs_car_valid, b_sum, 2, 2, 4),
            ga._refine_box(
                empty_cov, (200, 150, 100), obs_car, obs_valid, 2, 2, 4, obs_car_valid=obs_car_valid, b_sum=b_sum
            ),
        )

        # Non-0/1 uint8 masks & alternating heights exercise SSE2 != 0 handling and per-height cache.
        v_u8 = obs_valid.astype(np.uint8) * 173
        cv_u8 = obs_car_valid.astype(np.uint8) * 255
        cands = [(tx, 205, h) for tx in (406, 410, 414) for h in (110, 126, 142, 260)]
        scorer = ga._cov_iou_scorer(cov, obs_valid, obs_car_valid, b_sum)
        ref_scores = np.array([scorer(*c) for c in cands], dtype=np.float64)
        got_scores = _accel.cov_iou_grid(
            cov.astype(np.uint8) * 7,
            v_u8,
            cv_u8,
            b_sum,
            np.array([c[0] for c in cands], dtype=np.int32),
            np.array([c[1] for c in cands], dtype=np.int32),
            np.array([c[2] for c in cands], dtype=np.int32),
        )
        self.assertIsNotNone(got_scores)
        np.testing.assert_array_equal(got_scores, ref_scores)

    def test_body_sky_mt_parity(self):
        from dsfforza.convert.forza2dsf import vertices as f2v

        rng = np.random.default_rng(1202)
        tc = rng.uniform(-1.5, 1.5, (400, 1, 3))
        tris = np.ascontiguousarray(tc + rng.uniform(-0.18, 0.18, (400, 3, 3)), dtype=np.float64)
        # Add sliver and tiny triangles to stress tight LeafQuad tolerances.
        sliver = np.array([[[0.0, 0.5, 0.0], [0.2, 0.5, 0.0], [0.1, 0.5 + 1e-4, 1e-4]]], dtype=np.float64)
        tris = np.ascontiguousarray(np.concatenate((tris, sliver), axis=0))

        n_pts = 1200  # > 512 so multi-threaded path activates
        pts = np.ascontiguousarray(rng.uniform(-1.5, 1.5, (n_pts, 3)), dtype=np.float64)
        nrm = rng.normal(size=(n_pts, 3))
        nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)
        nrm[0] = [0.0, 0.0, 0.0]
        pts[1, 0] = np.nan
        hemi = f2v._body_hemisphere(16)

        ref = f2v._body_sky_py(pts, nrm, tris, hemi, 1e-4)
        with _accel.body_sky_bvh_create(tris) as bvh:
            self.assertIsNotNone(bvh)
            s1 = bvh.query(pts, nrm, hemi, 1e-4, threads=1)
            s2 = bvh.query(pts, nrm, hemi, 1e-4, threads=2)
            s4 = bvh.query(pts, nrm, hemi, 1e-4, threads=4)
            s8 = bvh.query(pts, nrm, hemi, 1e-4, threads=8)
            self.assertIsNotNone(s1)
            np.testing.assert_array_equal(s1, ref)
            np.testing.assert_array_equal(s2, ref)
            np.testing.assert_array_equal(s4, ref)
            np.testing.assert_array_equal(s8, ref)
        s_mt = _accel.body_sky(pts, nrm, tris, hemi, 1e-4, threads=4)
        self.assertIsNotNone(s_mt)
        np.testing.assert_array_equal(s_mt, ref)

    def test_dash_quad_layer_box_and_tjunction_parity(self):
        from dsfforza.convert import dash_scene as ds
        from dsfforza.convert import digital_dash as dd

        rng = np.random.default_rng(1203)
        cv = ds.Canvas(320, 2)
        img = rng.random((48, 64, 4), dtype=np.float32)
        img[:8, :, 3] = 0.0  # transparent margins to test tight alpha crop
        img[:, -6:, 3] = 0.0
        img_xf = ("tex", img, (0.067, -0.04, 1.8, 1.4))

        cases = [
            # Axis-aligned textured (op_a == 1.0 and < 1.0, plain & xform)
            (80, 260, 60, 200, np.array([[1.4, 0.0], [0.0, 0.9]]), (10.0, -5.0), (0.9, 0.5, 0.2, 1.0), 1.0, img),
            (80, 260, 60, 200, np.array([[1.4, 0.0], [0.0, 0.9]]), (10.0, -5.0), (0.9, 0.5, 0.2, 0.8), 0.75, img_xf),
            # Axis-aligned untextured
            (80, 260, 60, 200, np.array([[1.2, 0.0], [0.0, 0.7]]), (0.0, 0.0), (0.4, 0.8, 1.0, 0.6), 0.9, None),
            # Axis-aligned zero alpha & empty
            (80, 260, 60, 200, np.array([[1.2, 0.0], [0.0, 0.7]]), (0.0, 0.0), (0.4, 0.8, 1.0, 0.0), 1.0, img),
            (0, 10, 0, 10, np.array([[1.0, 0.0], [0.0, 1.0]]), (999.0, 999.0), (1.0, 1.0, 1.0, 1.0), 1.0, img),
            # Rotated textured (plain & xform) and untextured
            (60, 320, 40, 260, np.array([[1.2, -0.35], [0.55, 0.9]]), (5.0, -10.0), (1.0, 0.7, 0.3, 0.9), 0.8, img),
            (60, 320, 40, 260, np.array([[0.15, -1.8], [1.6, 0.2]]), (-4.0, 8.0), (0.8, 0.9, 0.4, 1.0), 1.0, img_xf),
            (60, 320, 40, 260, np.array([[0.8, 0.4], [-0.4, 0.8]]), (0.0, 0.0), (0.2, 0.6, 0.9, 0.5), 0.7, None),
        ]
        for x0, x1, y0, y1, mat, t, col, op, tex in cases:
            ref = cv._quad_layer_box(x0, x1, y0, y1, mat, t, col, op, tex)
            got = _accel.dash_quad_layer_box(x0, x1, y0, y1, mat, t, cv.ox, cv.oy, cv.scale, col, op, tex)
            self.assertIsNotNone(got)
            self.assertEqual(len(got), len(ref))
            if ref[0] == "empty":
                self.assertEqual(got, ("empty",))
            else:
                self.assertEqual(got[0], ref[0])
                self.assertEqual(got[1], ref[1])
                np.testing.assert_array_equal(got[2], ref[2])
                np.testing.assert_array_equal(got[3], ref[3])

        # Batch T-junction hits vs _edge_tjunction_hits (horizontal, vertical, diagonal, duplicates, degenerate).
        pts = [(float(x), float(y)) for x, y in rng.uniform(0.0, 20.0, (120, 2))]
        # Inject exact collinear interior points on horizontal, vertical, and diagonal edges + tie points.
        pts.extend([(5.0, 2.0), (10.0, 2.0), (10.0, 2.0), (2.0, 5.0), (2.0, 9.0), (4.0, 4.0), (6.0, 6.0)])
        ix = sorted(((x, y, i) for i, (x, y) in enumerate(pts)), key=lambda it: it[0])
        xs, ys, oid = [it[0] for it in ix], [it[1] for it in ix], [it[2] for it in ix]
        iy = sorted(((y, x, i) for i, (x, y) in enumerate(pts)), key=lambda it: it[0])
        yidx = ([it[0] for it in iy], [it[1] for it in iy], [it[2] for it in iy])
        edges = [
            (0.0, 2.0, 15.0, 2.0),
            (2.0, 0.0, 2.0, 15.0),
            (0.0, 0.0, 10.0, 10.0),
            (5.0, 5.0, 5.0, 5.0),  # degenerate
            *[(pts[i][0], pts[i][1], pts[(i + 7) % len(pts)][0], pts[(i + 7) % len(pts)][1]) for i in range(60)],
        ]
        for use_y in (True, False):
            got_tj = _accel.dash_tjunction_hits(
                np.array(edges, dtype=np.float64),
                np.array(xs, dtype=np.float64),
                np.array(ys, dtype=np.float64),
                np.array(oid, dtype=np.int32),
                (
                    np.array(yidx[0], dtype=np.float64),
                    np.array(yidx[1], dtype=np.float64),
                    np.array(yidx[2], dtype=np.int32),
                )
                if use_y
                else None,
            )
            self.assertIsNotNone(got_tj)
            offs, hx, hy = got_tj
            for ei, (ax, ay, bx, by) in enumerate(edges):
                ref_h = dd._edge_tjunction_hits(ax, ay, bx, by, xs, ys, oid, yidx if use_y else None)
                got_h = list(
                    zip(hx[offs[ei] : offs[ei + 1]].tolist(), hy[offs[ei] : offs[ei + 1]].tolist(), strict=True)
                )
                self.assertEqual(got_h, ref_h)

    def test_uv1_lookup_handle_and_damage_votes_handle_parity(self):
        from dsfforza.convert.damage import core as dcore

        rng = np.random.default_rng(1204)
        for n_tris in (80, 600):  # exercises both n_pts <= 256 direct and > 256 grid+dense paths
            centers = rng.uniform(-1.0, 1.0, (n_tris, 3))
            tri = centers[:, None, :] + rng.uniform(-0.07, 0.07, (n_tris, 3, 3))
            corners = np.ascontiguousarray(tri.reshape(n_tris, 9), dtype=np.float64)
            edges = np.ascontiguousarray(np.hstack((tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])), dtype=np.float64)
            tnrm = rng.normal(size=(n_tris, 3))
            tnrm /= np.linalg.norm(tnrm, axis=1, keepdims=True)
            tnrm = np.ascontiguousarray(tnrm, dtype=np.float64)
            tuvs = np.ascontiguousarray(rng.uniform(0.0, 1.0, (n_tris, 6)), dtype=np.float64)
            tri_pack = (corners, edges, tnrm, tuvs)

            grid = dcore.Grid([tuple(row) for row in centers.tolist()], list(range(n_tris)), 0.15)
            _, _, _, _, pts_arr, _, accel_meta = grid._ensure_arrays()
            vals = np.array(grid.values, dtype=np.int64)

            n_q = 120
            q_pts = np.ascontiguousarray(rng.uniform(-1.1, 1.1, (n_q, 3)), dtype=np.float64)
            has_nrm = rng.random(n_q) > 0.25
            nrm_pts = rng.normal(size=(n_q, 3))
            nrm_pts /= np.linalg.norm(nrm_pts, axis=1, keepdims=True)
            nrm_pts = np.ascontiguousarray(nrm_pts, dtype=np.float64)

            with _accel.grid_create(pts_arr, accel_meta, 0.15) as gh:
                self.assertIsNotNone(gh)
                got = _accel.uv1_lookup_handle(gh, vals, tri_pack, q_pts, has_nrm, nrm_pts, 16, 1e-9, 0.08)
                self.assertIsNotNone(got)
                gu, gv, gtri, gbad = got

                _, n_idx, lens = grid.nearest_arrays([tuple(r) for r in q_pts.tolist()], 16)
                ref = _accel.uv1_lookup(tri_pack, q_pts, has_nrm, nrm_pts, vals[n_idx], lens, 0.08)
                self.assertIsNotNone(ref)
                ru, rv, rtri, rbad = ref
                ok = ~gbad
                np.testing.assert_array_equal(gtri[ok], rtri[ok])
                np.testing.assert_array_equal(gu[ok], ru[ok])
                np.testing.assert_array_equal(gv[ok], rv[ok])
                self.assertFalse(rbad[ok].any())

        # Persistent DamageVotesHandle parity against stateless damage_votes across multiple queries and reach modes.
        n_vt = 800
        v_tri = rng.uniform(-1.0, 1.0, (n_vt, 1, 3)) + rng.uniform(-0.08, 0.08, (n_vt, 3, 3))
        v_corners = np.ascontiguousarray(v_tri.reshape(n_vt, 9), dtype=np.float64)
        v_edges = np.ascontiguousarray(
            np.hstack((v_tri[:, 1] - v_tri[:, 0], v_tri[:, 2] - v_tri[:, 0])), dtype=np.float64
        )
        v_nrm = rng.normal(size=(n_vt, 3))
        v_nrm /= np.linalg.norm(v_nrm, axis=1, keepdims=True)
        v_nrm = np.ascontiguousarray(v_nrm, dtype=np.float64)
        v_lo = np.ascontiguousarray(np.floor(v_tri.min(axis=1) / 0.1).astype(np.int64))
        v_hi = np.ascontiguousarray(np.floor(v_tri.max(axis=1) / 0.1).astype(np.int64))
        v_rank = np.arange(n_vt, dtype=np.int32)
        v_pid = rng.integers(0, 6, size=n_vt, dtype=np.int32)
        v_pack = (v_corners, v_edges, v_nrm, v_lo, v_hi, v_rank, v_pid)

        q_v = np.ascontiguousarray(rng.uniform(-1.0, 1.0, (250, 3)), dtype=np.float64)
        h_v = rng.random(250) > 0.2
        n_v = rng.normal(size=(250, 3))
        n_v /= np.linalg.norm(n_v, axis=1, keepdims=True)
        n_v = np.ascontiguousarray(n_v, dtype=np.float64)

        with _accel.damage_votes_create(v_pack) as vh:
            self.assertIsNotNone(vh)
            for reach in (None, 0.15):
                ref_p, ref_s = _accel.damage_votes(v_pack, q_v, h_v, n_v, 0.1, 0.08, reach)
                got_p, got_s = vh.query(q_v, h_v, n_v, 0.1, 0.08, reach)
                np.testing.assert_array_equal(got_p, ref_p)
                np.testing.assert_array_equal(got_s, ref_s)

    def test_exposed_smooth_labels_parity(self):
        from dsfforza.convert.damage import exposed as dexp

        corners = []
        labels = []
        areas = []
        for y in range(20):
            for x in range(20):
                c00, c10, c01, c11 = (x, y, 0), (x + 1, y, 0), (x, y + 1, 0), (x + 1, y + 1, 0)
                corners.append((c00, c10, c11))
                corners.append((c00, c11, c01))
                lbl = 0 if x < 10 else 1
                if (x, y) in ((3, 3), (4, 3), (15, 12)):
                    lbl = 2  # small island
                elif (x, y) == (12, 5):
                    lbl = 3  # single-cell island with equal-weight ties
                labels.extend([lbl, lbl])
                areas.extend([0.01, 0.01])
        # Add disconnected triangle, degenerate edge triangle, and 5-way non-manifold edge.
        corners.append(((99, 99, 0), (100, 99, 0), (99, 100, 0)))
        labels.append(4)
        areas.append(0.005)
        corners.append(((50, 50, 0), (50, 50, 0), (51, 50, 0)))
        labels.append(5)
        areas.append(0.005)
        for k in range(5):
            corners.append(((70, 70, 0), (71, 70, 0), (70, 71, k + 1)))
            labels.append(k % 2)
            areas.append(0.005)

        lbl_arr = np.array(labels, dtype=np.int32)
        area_arr = np.array(areas, dtype=np.float64)
        cor_arr = np.array(corners, dtype=np.int64)
        for passes in (0, 1, 2, 3):
            ref_lbl, ref_m = dexp.smooth_labels(labels, areas, corners, passes=passes)
            got = _accel.exposed_smooth_labels(lbl_arr, area_arr, cor_arr, passes=passes)
            self.assertIsNotNone(got)
            got_lbl, got_m = got
            self.assertEqual(got_m, ref_m)
            self.assertEqual(got_lbl.tolist(), ref_lbl)

    def test_encode_vertices_parity(self):
        from dsfforza.convert.forza2dsf import vertices as f2v

        rng = np.random.default_rng(1205)
        n = 512
        pos = np.ascontiguousarray(rng.uniform(-9.0, 9.0, (n, 3)), dtype=np.float64)
        uv0 = np.ascontiguousarray(rng.uniform(-2.0, 2.0, (n, 2)), dtype=np.float64)
        uv1 = np.ascontiguousarray(rng.uniform(-2.0, 2.0, (n, 2)), dtype=np.float64)
        nrm = np.ascontiguousarray(rng.normal(size=(n, 3)), dtype=np.float64)
        s9 = rng.integers(0, 256, size=(n, 4), dtype=np.uint8)
        sky = np.ascontiguousarray(rng.uniform(-0.2, 1.2, n), dtype=np.float64)

        # Edge cases: zero normal, poles, clamp extremes, float16 subnormals/midpoints/overflows/-0.0/Inf.
        nrm[0] = [0.0, 0.0, 0.0]
        nrm[1] = [0.0, 1.0, 0.0]
        nrm[2] = [0.0, -1.0, 0.0]
        nrm[3] = [-1.0, 0.0, -1e-12]
        pos[4] = [-20.0, 20.0, 0.0]
        sky[4] = -0.5
        sky[5] = 2.0
        f16_edges = [
            0.0,
            -0.0,
            2.0**-25,  # exact half of smallest subnormal -> rounds to 0 (even)
            2.0**-25 + 2.0**-40,  # slightly above -> rounds to smallest subnormal 2^-24
            2.0**-24,
            2.0**-15,
            2.0**-14 - 2.0**-25,  # rounds up to smallest normal 2^-14
            1.0 + 2.0**-11,  # exact tie -> rounds to even (1.0)
            1.0 + 2.0**-11 + 2.0**-35,  # > midpoint -> rounds up (double-rounding trap if via f32!)
            1.0 + 3.0 * 2.0**-11,  # exact tie with odd LSB -> rounds up
            65519.0,  # largest finite f16
            65520.0,  # overflows to +Inf
            -65520.0,  # overflows to -Inf
            float("inf"),
            float("-inf"),
        ]
        for idx_e, val in enumerate(f16_edges):
            uv0[idx_e, 0] = val
            uv0[idx_e, 1] = -val
            uv1[idx_e, 0] = val * 0.5
            pos[10 + idx_e, 0] = val if abs(val) < 1e4 else 1.5

        for stride in (32, 28, 20):
            ref = f2v.encode_vertices_batch(stride, pos, uv0, uv1 if stride == 32 else None, nrm, s9, sky)
            got = _accel.encode_vertices(stride, pos, uv0, uv1 if stride == 32 else None, nrm, s9, sky)
            self.assertIsNotNone(got)
            self.assertEqual(got, ref)
            # Also verify bytes and list[bytes] s9 input formats.
            s9_bytes = s9.tobytes()
            self.assertEqual(
                _accel.encode_vertices(
                    stride, pos[:16], uv0[:16], uv1[:16] if stride == 32 else None, nrm[:16], s9_bytes[:64], sky[:16]
                ),
                f2v.encode_vertices_batch(
                    stride, pos[:16], uv0[:16], uv1[:16] if stride == 32 else None, nrm[:16], s9_bytes[:64], sky[:16]
                ),
            )
            s9_list = [bytes(row) for row in s9[:16]]
            self.assertEqual(
                _accel.encode_vertices(
                    stride, pos[:16], uv0[:16], uv1[:16] if stride == 32 else None, nrm[:16], s9_list, sky[:16]
                ),
                f2v.encode_vertices_batch(
                    stride, pos[:16], uv0[:16], uv1[:16] if stride == 32 else None, nrm[:16], s9_list, sky[:16]
                ),
            )

        # Non-finite inputs (including signaling NaN 0x7ff0000000000001) fall back cleanly so
        # encode_vertices_batch preserves exact NumPy bit patterns without UB.
        import struct

        snan = struct.unpack("<d", struct.pack("<Q", 0x7FF0000000000001))[0]
        uv0_snan = uv0[:4].copy()
        uv0_snan[0, 0] = snan
        self.assertIsNone(_accel.encode_vertices(32, pos[:4], uv0_snan, uv1[:4], nrm[:4], s9[:4], sky[:4]))
        with _no_accel():
            ref_snan = f2v.encode_vertices_batch(32, pos[:4], uv0_snan, uv1[:4], nrm[:4], s9[:4], sky[:4])
        got_snan = f2v.encode_vertices_batch(32, pos[:4], uv0_snan, uv1[:4], nrm[:4], s9[:4], sky[:4])
        self.assertEqual(got_snan, ref_snan)

        for field_idx in range(3):
            bad_pos = pos[:4].copy()
            bad_pos[0, field_idx] = float("nan")
            self.assertIsNone(_accel.encode_vertices(32, bad_pos, uv0[:4], uv1[:4], nrm[:4], s9[:4], sky[:4]))
        bad_sky = sky[:4].copy()
        bad_sky[0] = float("nan")
        self.assertIsNone(_accel.encode_vertices(32, pos[:4], uv0[:4], uv1[:4], nrm[:4], s9[:4], bad_sky))
        bad_nrm = nrm[:4].copy()
        bad_nrm[0, 0] = float("inf")
        self.assertIsNone(_accel.encode_vertices(32, pos[:4], uv0[:4], uv1[:4], bad_nrm, s9[:4], sky[:4]))

    def test_native_handle_malformed_inputs_rejected(self):
        # grid_create rejects out-of-range corder and cell ranges without OOB reads.
        pts = np.array([[0.0, 0.0, 0.0]], dtype=np.float64)
        ck = np.array([[0, 0, 0]], dtype=np.int64)
        co = np.array([0], dtype=np.int64)
        cs = np.array([0], dtype=np.int64)
        cc = np.array([1], dtype=np.int64)
        bad_ord = np.array([1], dtype=np.int64)
        self.assertIsNone(_accel.grid_create(pts, ((0, 0, 0), (1, 1, 1), ck, co, cs, cc, bad_ord), 1.0))
        neg_ord = np.array([-1], dtype=np.int64)
        self.assertIsNone(_accel.grid_create(pts, ((0, 0, 0), (1, 1, 1), ck, co, cs, cc, neg_ord), 1.0))
        bad_cc = np.array([2], dtype=np.int64)
        self.assertIsNone(_accel.grid_create(pts, ((0, 0, 0), (1, 1, 1), ck, co, cs, bad_cc, np.array([0])), 1.0))

        # damage_votes_create normalizes dtypes safely and rejects shape mismatches.
        corners_f32 = np.zeros((2, 9), dtype=np.float32)
        edges_f32 = np.zeros((2, 6), dtype=np.float32)
        tnormals_f32 = np.zeros((2, 3), dtype=np.float32)
        lo_i32 = np.zeros((2, 3), dtype=np.int32)
        hi_i32 = np.zeros((2, 3), dtype=np.int32)
        rank_i64 = np.zeros((2,), dtype=np.int64)
        pair_i64 = np.zeros((2,), dtype=np.int64)
        h = _accel.damage_votes_create((corners_f32, edges_f32, tnormals_f32, lo_i32, hi_i32, rank_i64, pair_i64))
        self.assertIsNotNone(h)
        h.close()
        # Mismatched companion lengths / wrong shapes must return None safely.
        bad_edges = np.zeros((1, 6), dtype=np.float64)
        self.assertIsNone(
            _accel.damage_votes_create((corners_f32, bad_edges, tnormals_f32, lo_i32, hi_i32, rank_i64, pair_i64))
        )
        bad_corners = np.zeros((2, 5), dtype=np.float64)
        self.assertIsNone(
            _accel.damage_votes_create((bad_corners, edges_f32, tnormals_f32, lo_i32, hi_i32, rank_i64, pair_i64))
        )

    def test_plate_coverage_parity(self):
        from dsfforza.game import gui_assets

        # Bit-exact parity against Python _plate_coverage on real nameplate strings + edge cases.
        for text in ("M3", "SUPRA RZ", "911 GT3 RS 4.0", "RX-7", "CITROËN DS3"):
            with _no_accel():
                ref = gui_assets._text_plate(text, 76, 0.22)
            got = gui_assets._text_plate(text, 76, 0.22)
            self.assertEqual((got.w, got.h), (ref.w, ref.h), f"{text}: shape mismatch")
            self.assertEqual(bytes(got.px), bytes(ref.px), f"{text}: pixel mismatch")

        # Synthetic zero-length segment, exact threshold hits (including MSVC std::hypot vs Python math.hypot boundary),
        # and empty/malformed/overflow inputs.
        segs_list = [((10.0, 10.0), (10.0, 10.0)), ((5.0, 5.0), (20.0, 12.0)), ((2.5, 14.0), (18.0, 3.0))]
        segs = np.array([(a[0], a[1], b[0], b[1]) for a, b in segs_list], dtype=np.float64)
        c_acc, e_acc = gui_assets._plate_coverage(segs_list, 26, 20, 3, 2.5, 1.5, 5.0)
        with _no_accel():
            c_py, e_py = gui_assets._plate_coverage(segs_list, 26, 20, 3, 2.5, 1.5, 5.0)
        self.assertTrue(np.array_equal(c_acc, c_py))
        self.assertTrue(np.array_equal(e_acc, e_py))

        # Exact threshold boundary where MSVC std::hypot and Python math.hypot round differently.
        import math

        boundary_segs = [((0.9, 1.5), (0.9, 1.5))]
        boundary_stroke = math.hypot(0.5 - 0.9, 0.5 - 1.5)
        cb_acc, eb_acc = gui_assets._plate_coverage(boundary_segs, 1, 1, 1, boundary_stroke, 1.0, boundary_stroke + 2.0)
        with _no_accel():
            cb_py, eb_py = gui_assets._plate_coverage(
                boundary_segs, 1, 1, 1, boundary_stroke, 1.0, boundary_stroke + 2.0
            )
        self.assertTrue(np.array_equal(cb_acc, cb_py), (cb_acc, cb_py))
        self.assertTrue(np.array_equal(eb_acc, eb_py), (eb_acc, eb_py))
        self.assertEqual((int(cb_acc[0, 0]), int(eb_acc[0, 0])), (1, 0))

        # Exact outer-outline threshold boundary as well.
        outline_segs = [((0.9, 1.5), (0.9, 1.5))]
        outline_dist = math.hypot(0.5 - 0.9, 0.5 - 1.5)
        co_acc, eo_acc = gui_assets._plate_coverage(outline_segs, 1, 1, 1, 0.5, outline_dist - 0.5, outline_dist + 2.0)
        with _no_accel():
            co_py, eo_py = gui_assets._plate_coverage(
                outline_segs, 1, 1, 1, 0.5, outline_dist - 0.5, outline_dist + 2.0
            )
        self.assertTrue(np.array_equal(co_acc, co_py))
        self.assertTrue(np.array_equal(eo_acc, eo_py))

        # Empty segment list & invalid/overflowing/malformed parameters rejected safely.
        c0, e0, u0 = _accel.plate_coverage(np.zeros((0, 4), dtype=np.float64), 4, 4, 3, 1.0, 1.0, 2.0)
        self.assertTrue(np.all(c0 == 0) and np.all(e0 == 0) and len(u0) == 0)
        self.assertIsNone(_accel.plate_coverage(segs, 4, 4, 3, -1.0, 1.0, 2.0))
        self.assertIsNone(_accel.plate_coverage(segs, 4, 4, 0, 1.0, 1.0, 2.0))
        self.assertIsNone(_accel.plate_coverage(segs, 4, 4, 2**32 + 1, 1.0, 1.0, 2.0))
        self.assertIsNone(_accel.plate_coverage(segs, 2**32 + 1, 4, 3, 1.0, 1.0, 2.0))
        self.assertIsNone(_accel.plate_coverage(segs, -1, 4, 3, 1.0, 1.0, 2.0))
        self.assertIsNone(_accel.plate_coverage(np.zeros((5,), dtype=np.float64), 4, 4, 3, 1.0, 1.0, 2.0))
        self.assertIsNone(_accel.plate_coverage(np.zeros((2, 3), dtype=np.float64), 4, 4, 3, 1.0, 1.0, 2.0))
        self.assertIsNone(_accel.plate_coverage(np.array([[np.nan, 0.0, 1.0, 1.0]]), 4, 4, 3, 1.0, 1.0, 2.0))

    def test_emblem_cluster_and_rasterize_parity(self):
        from dsfforza.game import gui_assets

        rng = np.random.default_rng(1501)
        # Build 3 spatial clusters of triangles separated by > gap and connected within gap.
        c0 = rng.uniform(0.0, 0.04, (18, 1, 3)) + rng.uniform(-0.008, 0.008, (18, 3, 3))
        c1 = rng.uniform(0.50, 0.54, (12, 1, 3)) + rng.uniform(-0.008, 0.008, (12, 3, 3))
        c2 = rng.uniform(-0.54, -0.50, (10, 1, 3)) + rng.uniform(-0.008, 0.008, (10, 3, 3))
        tri_p = np.ascontiguousarray(np.concatenate([c0, c1, c2], axis=0), dtype=np.float64)
        got_clusters = gui_assets._cluster_triangles_3d(tri_p, 0.03)
        with _no_accel():
            ref_clusters = gui_assets._cluster_triangles_3d(tri_p, 0.03)
        self.assertEqual([sorted(g) for g in got_clusters], [sorted(g) for g in ref_clusters])
        self.assertEqual(len(_accel.emblem_cluster_3d(np.zeros((0, 3, 3), dtype=np.float64), 0.03)), 0)

        # Emblem rasterizer parity (chrome & textured, alpha cutoff, depth test).
        n_tris = 40
        w, h = 48, 36
        px_x = rng.uniform(-2.0, w + 2.0, (n_tris, 3))
        px_y = rng.uniform(-2.0, h + 2.0, (n_tris, 3))
        z2 = rng.uniform(-1.0, 1.0, (n_tris, 3))
        f_uv = rng.uniform(-0.2, 1.2, (n_tris, 3, 2))
        f_cn = rng.normal(size=(n_tris, 3))
        f_cn /= np.linalg.norm(f_cn, axis=1, keepdims=True)
        is_chrome = rng.random(n_tris) > 0.5
        f_meta = [(None, "badge_chrome" if c else "badge") for c in is_chrome]
        normal = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        tex = rng.integers(0, 256, size=(32, 32, 4), dtype=np.uint8)
        tex[:12, :, 3] = 0
        got_rgba, got_ndot = gui_assets._rasterize_emblem_cluster(px_x, px_y, z2, f_uv, f_cn, f_meta, normal, tex, w, h)
        with _no_accel():
            ref_rgba, ref_ndot = gui_assets._rasterize_emblem_cluster(
                px_x, px_y, z2, f_uv, f_cn, f_meta, normal, tex, w, h
            )
        np.testing.assert_array_equal(got_rgba, ref_rgba)
        np.testing.assert_array_equal(got_ndot, ref_ndot)

    def test_car_render_shade_studio_parity(self):
        rng = np.random.default_rng(1502)
        n = 256
        nn = rng.normal(size=(n, 3))
        nn /= np.linalg.norm(nn, axis=1, keepdims=True)
        rr = rng.normal(size=(n, 3))
        rr /= np.linalg.norm(rr, axis=1, keepdims=True)
        uv = rng.uniform(-0.5, 1.5, (n, 2))
        occ = rng.uniform(0.0, 1.0, n).astype(np.float32)
        ao = rng.uniform(0.2, 1.0, n)
        light = np.array([0.3, 0.85, 0.43], dtype=np.float64)
        light /= np.linalg.norm(light)
        tex_u8 = rng.integers(0, 256, size=(16, 16, 4), dtype=np.uint8)
        paint = car_render.Paint(
            c2=np.array([0.6, 0.1, 0.05], dtype=np.float32),
            c3=np.array([0.9, 0.4, 0.2], dtype=np.float32),
            power=2.2,
            bias=0.15,
        )
        mats = [
            car_render.Material("metallic", None, np.array([0.4, 0.1, 0.1], np.float32), paint=paint),
            car_render.Material("paint", None, np.array([0.3, 0.5, 0.2], np.float32)),
            car_render.Material("textured", tex_u8, np.array([0.9, 0.9, 0.9], np.float32)),
            car_render.Material("chrome", None, np.array([0.85, 0.85, 0.88], np.float32)),
        ]
        for mat in mats:
            for lighting in (car_render.GARAGE_STUDIO, car_render.DAY):
                for use_ao in (ao, None):
                    got_rgb, got_f = car_render._shade_studio(mat, light, nn, uv, occ, rr, lighting, use_ao)
                    with _no_accel():
                        ref_rgb, ref_f = car_render._shade_studio(mat, light, nn, uv, occ, rr, lighting, use_ao)
                    np.testing.assert_allclose(got_rgb, ref_rgb, rtol=0, atol=1e-6)
                    np.testing.assert_allclose(got_f, ref_f, rtol=0, atol=1e-6)

    def test_paint_solve_parity(self):
        from dsfforza.convert import paint

        rng = np.random.default_rng(1503)
        lut = paint.grade_lut()
        black = np.array([0.008, 0.009, 0.011], dtype=np.float64)
        for _ in range(12):
            t_lin = rng.uniform(0.001, 0.95, 3)
            light = float(rng.uniform(0.4, 2.5))
            la = float(rng.uniform(0.15, 0.9))
            got = paint._solve(t_lin, light, la, 12, black)
            with _no_accel():
                ref = paint._solve(t_lin, light, la, 12, black)
            np.testing.assert_allclose(got, ref, rtol=0, atol=1e-14)
        self.assertIsNone(_accel.paint_solve(np.zeros(2), 1.0, 0.5, 8, black, lut))

    def test_dash_edram_and_downsample_parity(self):
        from dsfforza.convert import dash_scene as ds

        rng = np.random.default_rng(1504)
        buf = rng.uniform(-0.2, 1.2, (40, 64, 3)).astype(np.float32)
        # Contiguous and strided slices + dst write-through.
        for view in (buf, buf[4:30, 8:52], buf[:, :25]):
            got = ds.edram_to_srgb_u8(view)
            with _no_accel():
                ref = ds.edram_to_srgb_u8(view)
            np.testing.assert_allclose(got, ref, rtol=0, atol=1e-14)
        dst_a = np.zeros((26, 44, 3), dtype=np.uint8)
        dst_p = np.zeros((26, 44, 3), dtype=np.uint8)
        ds.edram_to_srgb_u8(buf[4:30, 8:52], dst_a)
        with _no_accel():
            ds.edram_to_srgb_u8(buf[4:30, 8:52], dst_p)
        np.testing.assert_array_equal(dst_a, dst_p)

        # 2x2 downsample parity (3D RGB & 2D alpha, including strided row slices).
        for arr, rows, w in ((buf, 20, 32), (buf[:, :32], 20, 16), (buf[:, :, 0], 20, 32)):
            got_ds = ds._downsample_canvas(arr, rows, w, 2)
            with _no_accel():
                ref_ds = ds._downsample_canvas(arr, rows, w, 2)
            np.testing.assert_array_equal(got_ds, ref_ds)

    def test_gr2_deltas_parity(self):
        from dsfforza.formats import forza_gr2 as gr2

        rng = np.random.default_rng(1505)
        basis = np.eye(4, dtype=np.float64)
        basis[:3, :3] = rng.normal(size=(3, 3)) * 0.01
        basis[:3, 3] = rng.uniform(-0.5, 0.5, 3)

        bones = []
        tracks = {}
        knots = np.array([0.0, 0.25, 0.5, 0.75, 1.0], dtype=np.float64)
        for idx, parent in enumerate((-1, 0, 1, 1, 2)):
            name = f"bone_{idx}"
            local = gr2.transform(rng.uniform(-1, 1, 3), rng.normal(size=4), np.eye(3).ravel())
            iw = np.linalg.inv(local if parent == -1 else bones[parent].local @ local)
            bones.append(gr2.Bone(name, parent, local, iw))
            if idx % 2 == 0:
                tracks[name] = gr2.Track(
                    gr2.Curve(2, np.zeros(1), np.array([[0.0, 0.0, 0.0, 1.0]])),
                    gr2.Curve(2, np.zeros(1), rng.uniform(-0.5, 0.5, (1, 3))),
                    gr2.Curve(2, np.zeros(1), np.array([np.eye(3).ravel()])),
                )
            else:
                ori_ctrl = rng.normal(size=(len(knots), 4))
                ori_ctrl /= np.linalg.norm(ori_ctrl, axis=1, keepdims=True)
                pos_ctrl = rng.uniform(-1.0, 1.0, (len(knots), 3))
                scl_ctrl = np.repeat(np.eye(3).ravel()[None, :], len(knots), axis=0)
                tracks[name] = gr2.Track(
                    gr2.Curve(1, knots, ori_ctrl),
                    gr2.Curve(1, knots, pos_ctrl),
                    gr2.Curve(1, knots, scl_ctrl),
                )
        model = gr2.Model("test_rig", bones, {"bone_2": "m2", "bone_4": "m4"}, basis)
        for t in (-0.1, 0.0, 0.12, 0.25, 0.5, 0.63, 1.0, 1.5):
            got = model.deltas(tracks, t)
            with _no_accel():
                ref = model.deltas(tracks, t)
            self.assertEqual(set(got.keys()), set(ref.keys()))
            for k in ref:
                np.testing.assert_allclose(got[k], ref[k], rtol=0, atol=1e-13)

    def test_ray_hits_bvh_tmax_and_negative_tmin_regressions(self):
        # Issue #1075: inflated f_tmax must not be reused in certified interior-hit early-out,
        # and negative t_min / t_max bounds must round conservatively in both SSE2 and AVX2.
        import subprocess
        import sys

        def _check_cases():
            # Winding chosen so n = e1 x e2 = (0, 0, -4), making det = -dot(dir, n) = +4 > 0 (front-facing).
            tri_past = np.array([[[-1.0, -1.0, 1.0002], [0.0, 1.0, 1.0002], [1.0, -1.0, 1.0002]]], dtype=np.float64)
            tri_exact = np.array([[[-1.0, -1.0, 1.0], [0.0, 1.0, 1.0], [1.0, -1.0, 1.0]]], dtype=np.float64)
            tri_in = np.array([[[-1.0, -1.0, 0.9999], [0.0, 1.0, 0.9999], [1.0, -1.0, 0.9999]]], dtype=np.float64)
            orig = np.array([[0.0, 0.0, 0.0]], dtype=np.float64)
            direc = np.array([[0.0, 0.0, 1.0]], dtype=np.float64)

            for comp_dot in (False, True):
                for two_sided in (False, True):
                    with _accel.body_sky_bvh_create(tri_past) as bvh:
                        self.assertFalse(
                            bool(
                                bvh.ray_hits(
                                    orig,
                                    direc,
                                    t_min=0.0,
                                    t_max=1.0,
                                    two_sided=two_sided,
                                    compensated_dot=comp_dot,
                                    inclusive_max=False,
                                )[0]
                            )
                        )
                        self.assertFalse(
                            bool(
                                bvh.ray_hits(
                                    orig,
                                    direc,
                                    t_min=0.0,
                                    t_max=1.0,
                                    two_sided=two_sided,
                                    compensated_dot=comp_dot,
                                    inclusive_max=True,
                                )[0]
                            )
                        )
                    with _accel.body_sky_bvh_create(tri_exact) as bvh:
                        self.assertFalse(
                            bool(
                                bvh.ray_hits(
                                    orig,
                                    direc,
                                    t_min=0.0,
                                    t_max=1.0,
                                    two_sided=two_sided,
                                    compensated_dot=comp_dot,
                                    inclusive_max=False,
                                )[0]
                            )
                        )
                        self.assertTrue(
                            bool(
                                bvh.ray_hits(
                                    orig,
                                    direc,
                                    t_min=0.0,
                                    t_max=1.0,
                                    two_sided=two_sided,
                                    compensated_dot=comp_dot,
                                    inclusive_max=True,
                                )[0]
                            )
                        )
                    with _accel.body_sky_bvh_create(tri_in) as bvh:
                        self.assertTrue(
                            bool(
                                bvh.ray_hits(
                                    orig,
                                    direc,
                                    t_min=0.0,
                                    t_max=1.0,
                                    two_sided=two_sided,
                                    compensated_dot=comp_dot,
                                    inclusive_max=False,
                                )[0]
                            )
                        )

            # Negative t_min / t_max boundaries.
            tri_neg_out = np.array(
                [[[-1.0, -1.0, -1.0002], [1.0, -1.0, -1.0002], [0.0, 1.0, -1.0002]]], dtype=np.float64
            )
            tri_neg_in = np.array([[[-1.0, -1.0, -0.5], [1.0, -1.0, -0.5], [0.0, 1.0, -0.5]]], dtype=np.float64)
            tri_neg_past_max = np.array(
                [[[-1.0, -1.0, -0.2499], [1.0, -1.0, -0.2499], [0.0, 1.0, -0.2499]]], dtype=np.float64
            )
            with _accel.body_sky_bvh_create(tri_neg_out) as bvh:
                self.assertFalse(bool(bvh.ray_hits(orig, direc, t_min=-1.0, t_max=1.0, two_sided=True)[0]))
            with _accel.body_sky_bvh_create(tri_neg_in) as bvh:
                self.assertTrue(bool(bvh.ray_hits(orig, direc, t_min=-1.0, t_max=-0.25, two_sided=True)[0]))
            with _accel.body_sky_bvh_create(tri_neg_past_max) as bvh:
                self.assertFalse(bool(bvh.ray_hits(orig, direc, t_min=-1.0, t_max=-0.25, two_sided=True)[0]))
            # Extreme negative t_max / t_min (< -FLT_MAX) must not produce NaN in float32 bounds.
            with _accel.body_sky_bvh_create(tri_neg_in) as bvh:
                self.assertFalse(bool(bvh.ray_hits(orig, direc, t_min=-1e50, t_max=-1e40, two_sided=True)[0]))
                self.assertTrue(bool(bvh.ray_hits(orig, direc, t_min=-1e40, t_max=1.0, two_sided=True)[0]))

        _check_cases()

        # Also exercise the SSE2 QNode/LeafQuad path explicitly via DSFF_ACCEL_NO_AVX2
        # (including a >= 8-char value to cover GetEnvironmentVariableA buffer-overflow handling).
        sse2_script = (
            "import numpy as np; from dsfforza import _accel; "
            "orig = np.array([[0.0, 0.0, 0.0]], dtype=np.float64); "
            "d = np.array([[0.0, 0.0, 1.0]], dtype=np.float64); "
            "t_past = np.array([[[-1.0, -1.0, 1.0002], [1.0, -1.0, 1.0002], [0.0, 1.0, 1.0002]]], dtype=np.float64); "
            "t_neg_out = np.array([[[-1.0, -1.0, -1.0002], [1.0, -1.0, -1.0002], [0.0, 1.0, -1.0002]]], dtype=np.float64); "
            "t_neg_in = np.array([[[-1.0, -1.0, -0.5], [1.0, -1.0, -0.5], [0.0, 1.0, -0.5]]], dtype=np.float64); "
            "t_neg_hi = np.array([[[-1.0, -1.0, -0.2499], [1.0, -1.0, -0.2499], [0.0, 1.0, -0.2499]]], dtype=np.float64); "
            "assert not _accel.body_sky_bvh_create(t_past).ray_hits(orig, d, t_min=0.0, t_max=1.0, two_sided=True, compensated_dot=True, inclusive_max=False)[0]; "
            "assert not _accel.body_sky_bvh_create(t_neg_out).ray_hits(orig, d, t_min=-1.0, t_max=1.0, two_sided=True)[0]; "
            "assert _accel.body_sky_bvh_create(t_neg_in).ray_hits(orig, d, t_min=-1.0, t_max=-0.25, two_sided=True)[0]; "
            "assert not _accel.body_sky_bvh_create(t_neg_hi).ray_hits(orig, d, t_min=-1.0, t_max=-0.25, two_sided=True)[0]; "
            "assert not _accel.body_sky_bvh_create(t_neg_in).ray_hits(orig, d, t_min=-1e50, t_max=-1e40, two_sided=True)[0]; "
            "assert _accel.body_sky_bvh_create(t_neg_in).ray_hits(orig, d, t_min=-1e40, t_max=1.0, two_sided=True)[0]"
        )
        for env_val in ("1", "disable_avx2_long_value"):
            env = dict(os.environ, DSFF_ACCEL_NO_AVX2=env_val)
            proc = subprocess.run(
                [sys.executable, "-c", sse2_script], env=env, capture_output=True, text=True, check=False
            )
            self.assertEqual(proc.returncode, 0, f"SSE2 check ({env_val}) failed: {proc.stderr}")

    def test_body_sky_deep_onode_stack_regression(self):
        # Issue #1076: deep nested mesh whose greedy 8-way collapse exceeds 192/256 ONode stack entries.
        levels = 42
        per_level = 64
        tris = np.empty((levels * per_level, 3, 3), dtype=np.float64)
        idx = 0
        for d in range(levels):
            s = 1e6 * (0.78**d)
            for k in range(per_level):
                ang = (2.0 * np.pi * k) / per_level
                cx = s * np.cos(ang)
                cz = s * np.sin(ang)
                eps = s * 0.05
                tris[idx, 0] = [cx, 1.0 + d * 0.01, cz]
                tris[idx, 1] = [cx + eps, 1.0 + d * 0.01, cz]
                tris[idx, 2] = [cx, 1.0 + d * 0.01, cz + eps]
                idx += 1
        pts = np.array([[0.0, 0.0, 0.0], [1e-3, 0.5, 1e-3]], dtype=np.float64)
        nrm = np.array([[0.0, 1.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
        hemi = np.array(
            [[0.0, 1.0, 0.0], [0.1, 0.99, 0.0], [-0.1, 0.99, 0.0], [0.0, 0.99, 0.1]],
            dtype=np.float64,
        )
        hemi /= np.linalg.norm(hemi, axis=1, keepdims=True)
        with _accel.body_sky_bvh_create(tris) as bvh:
            self.assertIsNotNone(bvh)
            sky = bvh.query(pts, nrm, hemi, 1e-4)
            self.assertEqual(sky.shape, (2,))
            self.assertTrue(np.all(np.isfinite(sky)))
            hits = bvh.ray_hits(
                np.array([[0.0, 0.0, 0.0], [0.0, 100.0, 0.0]], dtype=np.float64),
                np.array([[0.0, 1.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64),
                two_sided=True,
            )
            self.assertEqual(hits.shape, (2,))

    def test_wheel_turn_bvh_large_ray_fallback_regression(self):
        # Issue #1077-1: TurnBvh::build must set leaf_bounds.len / leaf_tris.len for the ray_mag >= 1e4 fallback.
        blocker = np.array([[[20000.0, -2.0, -2.0], [20000.0, 2.0, -2.0], [20000.0, 0.0, 2.0]]], dtype=np.float64)
        far_dummies = np.tile(
            np.array([[[19990.0, 5.0, 5.0], [19991.0, 5.0, 5.0], [19990.0, 6.0, 5.0]]], dtype=np.float64),
            (31, 1, 1),
        )
        tris32 = np.concatenate([blocker, far_dummies], axis=0)
        rays = np.array([[19999.0, 0.0, 0.0, 1.0, 0.0]], dtype=np.float64)

        b1_a = wheels._blocked_turn(rays, blocker)
        b32_a = wheels._blocked_turn(rays, tris32)
        with _no_accel():
            b1_p = wheels._blocked_turn(rays, blocker)
            b32_p = wheels._blocked_turn(rays, tris32)
        np.testing.assert_allclose(b1_a, b1_p, rtol=0, atol=1e-12)
        np.testing.assert_allclose(b32_a, b32_p, rtol=0, atol=1e-12)
        self.assertGreater(float(b32_a[0]), 3.0)

    def test_glass_pane_lift_batch_r_floor_regression(self):
        # Issue #1077-2: check_row with di < r_floor must search both j + r_floor and j - r_floor unconditionally.
        # Row 0 has occupied cells cjs = [2, 11, 15] (degenerate at 11, valid at 2 with x=100, valid at 15 with x=200).
        # Query at (i=0, j=10): r < 4 visits 11 (degenerate) so r_floor advances to 4 and then 5;
        # cell 15 (dj=5) must win over cell 2 (dj=8).
        tri_q = np.array(
            [
                [[0.0, 2.0], [1.0, 2.0], [0.0, 3.0]],  # tri 0 (valid, cell 2)
                [[0.0, 11.0], [0.0, 11.0], [0.0, 11.0]],  # tri 1 (degenerate, cell 11)
                [[0.0, 15.0], [1.0, 15.0], [0.0, 16.0]],  # tri 2 (valid, cell 15)
            ],
            dtype=np.float64,
        )
        tri_pts = np.array(
            [
                [[100.0, 0.0, 0.0], [100.0, 1.0, 0.0], [100.0, 0.0, 1.0]],
                [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
                [[200.0, 0.0, 0.0], [200.0, 1.0, 0.0], [200.0, 0.0, 1.0]],
            ],
            dtype=np.float64,
        )
        tri_nrm = np.tile(np.array([[[0.0, 0.0, 1.0]]], dtype=np.float64), (3, 3, 1))
        outward = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        gw, gh = 1, 20
        c_starts = np.zeros(gw * gh, dtype=np.int32)
        c_ends = np.zeros(gw * gh, dtype=np.int32)
        c_tris = np.array([0, 1, 2], dtype=np.int32)
        for pos, cj in enumerate((2, 11, 15)):
            c_starts[cj] = pos
            c_ends[cj] = pos + 1
        c_ci = np.array([0, 0, 0], dtype=np.int32)
        c_cj = np.array([2, 11, 15], dtype=np.int32)
        c_flat = np.array([2, 11, 15], dtype=np.int32)
        qpts = np.array([[0.5, 10.5]], dtype=np.float64)
        res = _accel.glass_pane_lift_batch(
            tri_q,
            tri_pts,
            tri_nrm,
            outward,
            gw,
            gh,
            c_starts,
            c_ends,
            c_tris,
            c_ci,
            c_cj,
            c_flat,
            0.0,
            0.0,
            1.0,
            0.0,
            qpts,
        )
        self.assertIsNotNone(res)
        ok, pos_out, _ = res
        self.assertTrue(bool(ok[0]))
        self.assertAlmostEqual(float(pos_out[0, 0]), 200.0, places=9)

        # Symmetric case: cjs = [5, 9, 18], degenerate at 9, valid at 5 (x=200, dj=5) and 18 (x=100, dj=8).
        tri_q_sym = np.array(
            [
                [[0.0, 5.0], [1.0, 5.0], [0.0, 6.0]],
                [[0.0, 9.0], [0.0, 9.0], [0.0, 9.0]],
                [[0.0, 18.0], [1.0, 18.0], [0.0, 19.0]],
            ],
            dtype=np.float64,
        )
        tri_pts_sym = np.array(
            [
                [[200.0, 0.0, 0.0], [200.0, 1.0, 0.0], [200.0, 0.0, 1.0]],
                [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
                [[100.0, 0.0, 0.0], [100.0, 1.0, 0.0], [100.0, 0.0, 1.0]],
            ],
            dtype=np.float64,
        )
        c_starts2 = np.zeros(gw * gh, dtype=np.int32)
        c_ends2 = np.zeros(gw * gh, dtype=np.int32)
        for pos, cj in enumerate((5, 9, 18)):
            c_starts2[cj] = pos
            c_ends2[cj] = pos + 1
        res2 = _accel.glass_pane_lift_batch(
            tri_q_sym,
            tri_pts_sym,
            tri_nrm,
            outward,
            gw,
            gh,
            c_starts2,
            c_ends2,
            c_tris,
            c_ci,
            np.array([5, 9, 18], dtype=np.int32),
            np.array([5, 9, 18], dtype=np.int32),
            0.0,
            0.0,
            1.0,
            0.0,
            qpts,
        )
        self.assertIsNotNone(res2)
        self.assertTrue(bool(res2[0][0]))
        self.assertAlmostEqual(float(res2[1][0, 0]), 200.0, places=9)

        # First-row no-valid-cell case (row_best_r == INT32_MAX with min_r == INT32_MAX):
        # row 0 has only a degenerate cell at cj=11 (< r_floor=4), row 1 has a valid cell at cj=15 (x=300).
        gw3, gh3 = 2, 20
        tri_q3 = np.array(
            [
                [[0.0, 11.0], [0.0, 11.0], [0.0, 11.0]],  # degenerate at (0, 11)
                [[1.0, 15.0], [2.0, 15.0], [1.0, 16.0]],  # valid at (1, 15)
            ],
            dtype=np.float64,
        )
        tri_pts3 = np.array(
            [
                [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
                [[300.0, 0.0, 0.0], [300.0, 1.0, 0.0], [300.0, 0.0, 1.0]],
            ],
            dtype=np.float64,
        )
        tri_nrm3 = np.tile(np.array([[[0.0, 0.0, 1.0]]], dtype=np.float64), (2, 3, 1))
        c_starts3 = np.zeros(gw3 * gh3, dtype=np.int32)
        c_ends3 = np.zeros(gw3 * gh3, dtype=np.int32)
        c_starts3[11], c_ends3[11] = 0, 1
        c_starts3[gh3 + 15], c_ends3[gh3 + 15] = 1, 2
        res3 = _accel.glass_pane_lift_batch(
            tri_q3,
            tri_pts3,
            tri_nrm3,
            outward,
            gw3,
            gh3,
            c_starts3,
            c_ends3,
            np.array([0, 1], dtype=np.int32),
            np.array([0, 1], dtype=np.int32),
            np.array([11, 15], dtype=np.int32),
            np.array([11, gh3 + 15], dtype=np.int32),
            0.0,
            0.0,
            1.0,
            0.0,
            qpts,
        )
        self.assertIsNotNone(res3)
        self.assertTrue(bool(res3[0][0]))
        self.assertAlmostEqual(float(res3[1][0, 0]), 300.0, places=9)

    def test_issue_1078_edge_case_regressions(self):
        import ctypes

        from dsfforza.convert import dsf_materials

        # 1. dsff_zbuffer_fragments: 0-width / 0-height grids must emit 0 fragments (matching Python).
        pos = np.array([[[-1.0, -1.0, 0.5], [1.0, -1.0, 0.5], [0.0, 2.0, 0.5]]], dtype=np.float64)
        uvs = np.array([[[0.0, 0.0], [1.0, 0.0], [0.5, 1.0]]], dtype=np.float64)
        for w, h in ((0, 4), (4, 0), (0, 0)):
            got = _accel.zbuffer_fragments(pos, uvs, 0.0, 0.0, w, h, step_x=1.0, step_y=1.0)
            self.assertIsNotNone(got)
            self.assertEqual(len(got[0]), 0)
            with _no_accel():
                ref = dsf_materials._zbuffer_fragments(pos, uvs, 0.0, 0.0, w, h, step_x=1.0, step_y=1.0)
            for a, b in zip(got, ref, strict=True):
                self.assertTrue(np.array_equal(a, b))
        bad_pos = pos.copy()
        bad_pos[0, 0, 0] = np.nan
        self.assertIsNone(_accel.zbuffer_fragments(bad_pos, uvs, 0.0, 0.0, 0, 4, step_x=1.0, step_y=1.0))

        # 2. dsff_tyre_uvs: negative qu on tread triangles (px < x_min) without C++17 signed-shift UB.
        tread_tri = np.array([[[-2.0, 0.0, 1.0], [-1.5, 0.1, 1.0], [-1.8, -0.1, 1.0]]], dtype=np.float64)
        tyre_res = _accel.tyre_uvs(
            tread_tri,
            r_in=0.2,
            r_out=0.5,
            x_min=0.0,
            x_max=1.0,
            tread_edges=np.array([-180.0, 180.0], dtype=np.float64),
            side_edges=np.array([-180.0, 180.0], dtype=np.float64),
            tread_uv=(0.0, 1.0, 0.0, 1.0),
            ring_uv=(0.5, 0.5, 0.1, 0.4),
        )
        self.assertIsNotNone(tyre_res)
        uv_out, qkey_out = tyre_res
        self.assertTrue(np.all(uv_out[:, 0] < 0.0))
        self.assertEqual(len(np.unique(qkey_out)), 3)

        # 3. dsff_remap_indices_i32: max_verts = -1 means uncapped (matches geometry.py merge=False).
        remap = np.full(10, -1, dtype=np.int32)
        flat_i = np.array([3, 1, 3, 7, 1, 2], dtype=np.int32)
        remapped = _accel.remap_indices_i32(remap, flat_i, cur_verts=0xFFFF, max_verts=-1)
        self.assertIsNotNone(remapped)
        self.assertNotEqual(remapped, -3)
        out_idx, new_i, first_pos = remapped
        np.testing.assert_array_equal(new_i, np.array([3, 1, 7, 2], dtype=np.int32))
        np.testing.assert_array_equal(first_pos, np.array([0, 1, 3, 5], dtype=np.int32))
        np.testing.assert_array_equal(out_idx, np.array([65535, 65536, 65535, 65537, 65536, 65538], dtype=np.int32))

        # 4. dsff_emblem_rasterize: reject tw <= 0, th <= 0, or NULL tex_rgba cleanly.
        px_x = np.array([[0.0, 4.0, 0.0]], dtype=np.float64)
        px_y = np.array([[0.0, 0.0, 4.0]], dtype=np.float64)
        z2 = np.array([[1.0, 1.0, 1.0]], dtype=np.float64)
        f_uv = np.array([[[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]]], dtype=np.float64)
        f_cn = np.array([[0.0, 0.0, 1.0]], dtype=np.float64)
        is_chrome = np.array([0], dtype=np.uint8)
        normal = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        for bad_shape in ((0, 4, 4), (4, 0, 4), (0, 0, 4)):
            self.assertIsNone(
                _accel.emblem_rasterize(
                    px_x, px_y, z2, f_uv, f_cn, is_chrome, normal, np.empty(bad_shape, dtype=np.uint8), 8, 8, 128
                )
            )
        lib = _accel.load()
        self.assertIsNotNone(lib)
        out_rgba = np.empty((8, 8, 4), dtype=np.uint8)
        out_ndot = np.empty((8, 8), dtype=np.float32)
        rc_null = lib.dsff_emblem_rasterize(
            px_x.ctypes.data_as(_accel._C_DBL_P),
            px_y.ctypes.data_as(_accel._C_DBL_P),
            z2.ctypes.data_as(_accel._C_DBL_P),
            f_uv.ctypes.data_as(_accel._C_DBL_P),
            f_cn.ctypes.data_as(_accel._C_DBL_P),
            is_chrome.ctypes.data_as(_accel._C_U8_P),
            1,
            normal.ctypes.data_as(_accel._C_DBL_P),
            ctypes.cast(0, _accel._C_U8_P),
            4,
            4,
            8,
            8,
            128,
            out_rgba.ctypes.data_as(_accel._C_U8_P),
            out_ndot.ctypes.data_as(_accel._C_FLT_P),
        )
        self.assertEqual(rc_null, -2)

    def test_atlas_render_block_params_and_lights_fh4_regression(self):
        """Issue #1049: _render_block_params maps LIGHTS_FH4 to mode 0 and matches Python."""
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza_materials as fm
        from dsfforza.convert import lamp_shaders

        tex_p = dm.Texturing.__new__(dm.Texturing)
        tex_p.lift = {fm.NODAMAGE: 18, fm.INTERIOR: 12, fm.LIGHTS: 9, fm.WHEEL: 6, fm.BADGE2: 4}
        tex_p.tone = {
            fm.NODAMAGE: (0.88, 0.94),
            fm.INTERIOR: (0.91, 0.97),
            fm.LIGHTS: (0.85, 0.9),
            fm.WHEEL: (0.95, 0.92),
            fm.BADGE2: (0.9, 0.85),
        }
        expected_params = {
            fm.WHEEL_BLUR: (0, False, 0.0, None, None),
            fm.LIGHTS_FH4: (0, False, 0.0, None, None),
            fm.LIGHTS: (1, False, 0.0, None, lamp_shaders.PWL_TO_SRGB_LUT),
            fm.LIGHTS_RAW: (1, False, 0.0, None, lamp_shaders.PWL_TO_SRGB_LUT),
            fm.NODAMAGE: (2, True, 18.0, (0.88, 0.94), None),
            fm.scaled_family(fm.NODAMAGE, 0.25): (2, True, 18.0, (0.88, 0.94), None),
            fm.INTERIOR: (2, False, 12.0, (0.91, 0.97), None),
            fm.BADGE2: (2, False, 4.0, (0.9, 0.85), None),
            fm.WHEEL: (2, False, 6.0, (0.95, 0.92), None),
            fm.scaled_family(fm.LIGHTS, 0.5): (2, False, 9.0, (0.85, 0.9), None),
        }
        for family, (exp_mode, exp_nd, exp_lift, exp_tone, exp_lut) in expected_params.items():
            mode, is_nd, lift_f, tone, lut = tex_p._render_block_params(family)
            self.assertEqual((mode, is_nd, lift_f, tone), (exp_mode, exp_nd, exp_lift, exp_tone), family)
            if exp_lut is None:
                self.assertIsNone(lut, family)
            else:
                self.assertIs(lut, exp_lut, family)

        # Direct regression check from issue #1049: [200, 100, 50, 255] on LIGHTS_FH4
        # must preserve alpha=255 (not chassis-corrupted to 39) in both _render_block and _render_block_direct.
        repro_src = np.full((16, 16, 4), [200, 100, 50, 255], dtype=np.uint8)
        repro_src[:4, :4] = [200, 100, 50, 0]
        repro_src[4:8, 4:8] = [10, 20, 30, 180]
        repro_reg = dm.Region(fm.LIGHTS_FH4, (2, 2, 14, 14), (1, 1), (12, 12), 1.0)
        tex_r = dm.Texturing.__new__(dm.Texturing)
        tex_r.lift = {fm.LIGHTS: 15}
        tex_r.tone = {fm.LIGHTS: (0.8, 0.9)}
        tex_r.plain = dm.DEFAULT_PLAIN
        tex_r.cutout_colour = None
        blk_acc, cut_acc = tex_r._render_block(fm.LIGHTS_FH4, repro_reg, 1.0, repro_src)
        with _no_accel():
            blk_py, cut_py = tex_r._render_block(fm.LIGHTS_FH4, repro_reg, 1.0, repro_src)
        np.testing.assert_array_equal(blk_acc, blk_py)
        np.testing.assert_array_equal(cut_acc, cut_py)
        np.testing.assert_array_equal(blk_acc[11, 11], np.array([200, 100, 50, 255], dtype=np.uint8))

    def test_atlas_render_block_all_families_parity(self):
        """Bit-exact Python vs _accel parity across all Texturing families, scales, and render paths."""
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza_materials as fm

        rng = np.random.default_rng(1049)
        src = rng.integers(0, 256, size=(64, 64, 4), dtype=np.uint8)
        src[0:4, 0:4] = [200, 100, 50, 255]  # issue #1049 texel
        src[4:10, 4:10] = [240, 230, 220, 8]  # paint-through candidate (a < 16, min RGB > 200)
        src[10:16, 10:16] = [12, 34, 56, 60]  # cutout candidate (a < 128)
        src[16:20, 16:20] = [255, 255, 255, 255]
        src[20:24, 20:24] = [0, 0, 0, 0]

        cases = [
            (fm.LIGHTS_FH4, 1.0, 0.0, None, None),
            (fm.LIGHTS_FH4, 0.5, 15.0, (0.85, 0.92), None),
            (fm.LIGHTS_FH4, 0.11, 0.0, None, (9, 8, 7, 255)),
            (fm.WHEEL_BLUR, 1.0, 0.0, None, None),
            (fm.WHEEL_BLUR, 0.37, 0.0, None, (9, 8, 7, 255)),
            (fm.LIGHTS, 1.0, 0.0, None, None),
            (fm.LIGHTS, 0.5, 0.0, None, None),
            (fm.LIGHTS_RAW, 1.0, 0.0, None, None),
            (fm.LIGHTS_RAW, 0.37, 0.0, None, (9, 8, 7, 255)),
            (fm.NODAMAGE, 1.0, 0.0, None, None),
            (fm.NODAMAGE, 0.5, 18.0, (0.88, 0.94), (17, 23, 31, 255)),
            (fm.scaled_family(fm.NODAMAGE, 0.25), 0.37, 14.0, (0.9, 0.95), None),
            (fm.INTERIOR, 1.0, 0.0, None, None),
            (fm.INTERIOR, 0.11, 12.0, (0.91, 0.97), (17, 23, 31, 255)),
            (fm.BADGE2, 0.5, 10.0, (0.9, 0.85), (5, 6, 7, 255)),
            (fm.WHEEL, 0.5, 6.0, (0.95, 0.92), None),
            (fm.scaled_family(fm.LIGHTS, 0.5), 0.5, 9.0, (0.85, 0.9), None),
        ]
        plain = (120, 45, 200, 15)
        for family, scale, lift, tone, cut in cases:
            dst_w = max(8, int(round(48 * scale)))
            dst_h = max(8, int(round(44 * scale)))
            region = dm.Region(family, (4, 6, 52, 50), (5, 3), (dst_w, dst_h), scale)
            tex = dm.Texturing.__new__(dm.Texturing)
            base_fam = fm.base_family(family)
            tex.lift = {base_fam: lift} if lift else {}
            tex.tone = {base_fam: tone} if tone is not None else {}
            tex.plain = plain
            tex.cutout_colour = cut
            with _no_accel():
                ref_blk, ref_cut = tex._render_block(family, region, scale, src)
            got_blk, got_cut = tex._render_block(family, region, scale, src)
            np.testing.assert_array_equal(got_blk, ref_blk, f"_render_block mismatch {family} s={scale}")
            np.testing.assert_array_equal(got_cut, ref_cut, f"_render_block cut_mask mismatch {family} s={scale}")

            out_acc = np.full((dst_h + 10, dst_w + 12, 4), 77, dtype=np.uint8)
            self.assertTrue(tex._render_block_direct(family, region, scale, src, out_acc, cut=cut is not None))
            expected = ref_blk.copy()
            if cut is not None:
                expected[ref_cut] = cut
            np.testing.assert_array_equal(
                out_acc[3 : 3 + dst_h, 5 : 5 + dst_w],
                expected,
                f"_render_block_direct mismatch {family} s={scale}",
            )

    def test_atlas_render_end_to_end_lights_fh4_parity(self):
        """End-to-end Texturing.render() parity (direct, cached, and scalar paths) with LIGHTS_FH4."""
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza_materials as fm

        rng = np.random.default_rng(10490)
        src = rng.integers(0, 256, size=(64, 64, 4), dtype=np.uint8)
        src[0:4, 0:4] = [200, 100, 50, 255]
        src[4:10, 4:10] = [240, 230, 220, 8]
        plain = (120, 45, 200, 15)

        class _FakeAtlases:
            def __init__(self, data: bytes):
                self._data = data

            def get(self, _family: str):
                return 64, 64, self._data

        def _make_atlas_tex():
            t = dm.Texturing.__new__(dm.Texturing)
            t.size = (64, 64)
            t.families = (fm.LIGHTS_FH4, fm.LIGHTS_RAW, fm.WHEEL_BLUR, fm.NODAMAGE)
            t.regions = {
                fm.LIGHTS_FH4: [dm.Region(fm.LIGHTS_FH4, (0, 0, 16, 16), (0, 0), (16, 16), 1.0)],
                fm.LIGHTS_RAW: [dm.Region(fm.LIGHTS_RAW, (0, 0, 16, 16), (16, 0), (16, 16), 0.5)],
                fm.WHEEL_BLUR: [dm.Region(fm.WHEEL_BLUR, (0, 0, 16, 16), (32, 0), (16, 16), 1.0)],
                fm.NODAMAGE: [dm.Region(fm.NODAMAGE, (0, 0, 16, 16), (0, 16), (16, 16), 0.5)],
            }
            t.scale = dict.fromkeys(t.families, 1.0)
            t.solids = {("paint",): (48, 48)}
            t.solid_colours = {("paint",): plain}
            t.plain = plain
            t.lift = {fm.NODAMAGE: 10}
            t.tone = {fm.NODAMAGE: (0.9, 0.95)}
            t.cutout_colour = (1, 2, 3, 255)
            t.alpha_only = {(fm.NODAMAGE, 0)}
            t.atlases = _FakeAtlases(src.tobytes())
            return t

        t_acc = _make_atlas_tex()
        first_acc = t_acc.render()
        second_acc = t_acc.render()
        with _no_accel():
            t_py = _make_atlas_tex()
            first_py = t_py.render()
            second_py = t_py.render()
            scalar_py = t_py._render_texels()
        self.assertEqual(first_acc, first_py)
        self.assertEqual(second_acc, second_py)
        self.assertEqual(first_acc, scalar_py)

    def test_wheel_turn_gaplist_shared_vertex_exact_parity(self):
        """TurnBvh GapList must preserve exact unclipped quadratic partition at shared vertices
        and never prune coplanar 1-ULP grazing triangles retained by linear visit_turn/NumPy."""
        r = np.array([[0.0, 0.1, 0.0, 0.0, 1.0]], dtype=np.float64)
        t_shared = np.array(
            [
                [[0.0, 0.4, 0.4], [-1.0, -0.9, 0.7], [1.0, -0.6, 0.5]],
                [[0.0, 0.4, 0.4], [0.2, -1.0, 0.0], [0.4, -0.1, -0.7]],
            ],
            dtype=np.float64,
        )
        pad30 = np.tile(
            np.array([[[-1.0, 1.0, 0.0], [-1.0, 2.0, 0.0], [-1.0, 1.0, 1.0]]], dtype=np.float64), (30, 1, 1)
        )
        b_lin, f_lin = wheels._arch_tree(t_shared)
        b_bvh, f_bvh = wheels._arch_tree(np.concatenate([t_shared, pad30], axis=0))
        got_lin = _accel.wheel_turn(r, b_lin, f_lin)
        got_bvh = _accel.wheel_turn(r, b_bvh, f_bvh)
        self.assertIsNotNone(got_lin)
        self.assertIsNotNone(got_bvh)
        self.assertTrue(
            np.array_equal(got_bvh, got_lin),
            f"BVH {float(got_bvh[0]).hex()} != linear {float(got_lin[0]).hex()}",
        )
        with _no_accel():
            want_py = wheels._blocked_turn(r, (b_lin, f_lin))
        self.assertTrue(
            np.array_equal(got_bvh, want_py),
            f"BVH {float(got_bvh[0]).hex()} != python {float(want_py[0]).hex()}",
        )

        # Coplanar below-origin grazing triangle (retains 2^-52 sliver in linear & NumPy).
        t_graze = np.array([[[0.6, -0.2, -0.5], [-0.9, -0.4, -0.4], [-0.2, -0.4, -0.6]]], dtype=np.float64)
        pad31 = np.tile(
            np.array([[[-10.0, 1.0, 0.0], [-10.0, 2.0, 0.0], [-10.0, 1.0, 1.0]]], dtype=np.float64),
            (31, 1, 1),
        )
        bg_lin, fg_lin = wheels._arch_tree(t_graze)
        bg_bvh, fg_bvh = wheels._arch_tree(np.concatenate([t_graze, pad31], axis=0))
        got_g_lin = _accel.wheel_turn(r, bg_lin, fg_lin)
        got_g_bvh = _accel.wheel_turn(r, bg_bvh, fg_bvh)
        self.assertIsNotNone(got_g_lin)
        self.assertIsNotNone(got_g_bvh)
        self.assertTrue(
            np.array_equal(got_g_bvh, got_g_lin),
            f"BVH {float(got_g_bvh[0]).hex()} != linear {float(got_g_lin[0]).hex()}",
        )
        with _no_accel():
            want_g_py = wheels._blocked_turn(r, (bg_lin, fg_lin))
        self.assertTrue(
            np.array_equal(got_g_bvh, want_g_py),
            f"BVH {float(got_g_bvh[0]).hex()} != python {float(want_g_py[0]).hex()}",
        )


class AccelLoaderTest(unittest.TestCase):
    def tearDown(self):
        _accel.reset()

    def test_no_accel_env_disables_load(self):
        with _no_accel():
            self.assertIsNone(_accel.load())
            st = _accel.status()
            self.assertEqual(st.state, "disabled")
            self.assertFalse(st.active)
            self.assertIsNone(_accel.warning())
            self.assertIn("DSFFORZA_NO_ACCEL=1", _accel.describe())

    def test_status_and_warning_missing(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            missing = (Path(tmp) / "out" / "dsff_accel.dll", Path(tmp) / "plugin" / "dsff_accel.dll")
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "_dll_candidates", return_value=missing),
                mock.patch.object(_accel.runtime, "is_checkout", return_value=True),
                mock.patch.object(_accel.sys, "platform", "win32"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                self.assertIsNone(_accel.load())
                st = _accel.status()
                self.assertEqual(st.state, "missing")
                self.assertFalse(st.active)
                warn = _accel.warning()
                self.assertIsNotNone(warn)
                self.assertIn("WARNING:", warn)
                self.assertIn("dsff_accel.dll", warn)
                self.assertIn("build.ps1", warn)

    def test_status_and_warning_abi_mismatch(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        class FakeFn:
            def __call__(self):
                return _accel.ABI_VERSION - 1

        class FakeLib:
            dsff_accel_abi_version = FakeFn()

        with tempfile.TemporaryDirectory() as tmp:
            dll = Path(tmp) / "dsff_accel.dll"
            dll.write_bytes(b"MZ")
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "_dll_candidates", return_value=(dll,)),
                mock.patch.object(_accel.runtime, "is_checkout", return_value=True),
                mock.patch.object(_accel.ctypes, "CDLL", return_value=FakeLib()),
                mock.patch.object(_accel.sys, "platform", "win32"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                self.assertIsNone(_accel.load())
                st = _accel.status()
                self.assertEqual(st.state, "abi-mismatch")
                self.assertEqual(st.abi, _accel.ABI_VERSION - 1)
                self.assertEqual(st.expected_abi, _accel.ABI_VERSION)
                self.assertEqual(st.path, dll)
                warn = _accel.warning()
                self.assertIsNotNone(warn)
                self.assertIn(f"ABI version {_accel.ABI_VERSION - 1}", warn)
                self.assertIn("build.ps1", warn)

    def test_status_and_warning_load_error(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            dll = Path(tmp) / "dsff_accel.dll"
            dll.write_bytes(b"bad")
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "_dll_candidates", return_value=(dll,)),
                mock.patch.object(_accel.ctypes, "CDLL", side_effect=OSError("bad image")),
                mock.patch.object(_accel.sys, "platform", "win32"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                self.assertIsNone(_accel.load())
                st = _accel.status()
                self.assertEqual(st.state, "load-error")
                self.assertIn("bad image", st.detail)
                warn = _accel.warning()
                self.assertIsNotNone(warn)
                self.assertIn("failed to load", warn)
                self.assertIn("bad image", warn)

    def test_status_and_warning_wrong_arch(self):
        from unittest import mock

        _accel.reset()
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(_accel.sys, "platform", "darwin"),
            mock.patch.object(_accel.platform, "machine", return_value="arm64"),
            mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
        ):
            os.environ.pop("DSFFORZA_NO_ACCEL", None)
            self.assertIsNone(_accel.load())
            st = _accel.status()
            self.assertEqual(st.state, "wrong-arch")
            self.assertIn("64-bit Windows", st.detail)
            self.assertIn("64-bit Linux x86_64", st.detail)
            warn = _accel.warning()
            self.assertIsNotNone(warn)
            self.assertIn("WARNING:", warn)

        # Non-x86_64 Linux (e.g. aarch64) and 32-bit Linux are rejected as wrong-arch.
        for arch, ptr_size in (("aarch64", 8), ("x86_64", 4)):
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.sys, "platform", "linux"),
                mock.patch.object(_accel.platform, "machine", return_value=arch),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=ptr_size),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                self.assertIsNone(_accel.load())
                st = _accel.status()
                self.assertEqual(st.state, "wrong-arch")
                self.assertIn(arch, st.detail)
                warn = _accel.warning()
                self.assertIsNotNone(warn)
                self.assertIn("libdsff_accel.so", warn)

    def test_status_loaded_and_warn_if_unavailable(self):
        import io
        import tempfile
        from pathlib import Path
        from unittest import mock

        class FakeFn:
            def __call__(self):
                return _accel.ABI_VERSION

        class FakeLib:
            def __init__(self):
                for name in _accel._SIGNATURES:
                    setattr(self, name, FakeFn())

        with tempfile.TemporaryDirectory() as tmp:
            dll = Path(tmp) / "dsff_accel.dll"
            dll.write_bytes(b"MZ")
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "_dll_candidates", return_value=(dll,)),
                mock.patch.object(_accel.runtime, "is_checkout", return_value=True),
                mock.patch.object(_accel.ctypes, "CDLL", return_value=FakeLib()),
                mock.patch.object(_accel.sys, "platform", "win32"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                self.assertIsNotNone(_accel.load())
                st = _accel.status()
                self.assertTrue(st.active)
                self.assertEqual(st.state, "loaded")
                self.assertEqual(st.abi, _accel.ABI_VERSION)
                self.assertIsNone(_accel.warning())
                self.assertIn(f"ABI v{_accel.ABI_VERSION}", _accel.describe())
                buf = io.StringIO()
                self.assertIsNone(_accel.warn_if_unavailable(buf))
                self.assertEqual(buf.getvalue(), "")

            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "_dll_candidates", return_value=(Path(tmp) / "nope.dll",)),
                mock.patch.object(_accel.sys, "platform", "win32"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                buf = io.StringIO()
                msg = _accel.warn_if_unavailable(buf)
                self.assertIsNotNone(msg)
                self.assertIn("WARNING:", buf.getvalue())
                with _no_accel():
                    buf2 = io.StringIO()
                    self.assertIsNone(_accel.warn_if_unavailable(buf2))
                    self.assertEqual(buf2.getvalue(), "")

    def test_stale_stamp_and_release_warning_wording(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        class FakeFn:
            def __call__(self):
                return _accel.ABI_VERSION

        class FakeLib:
            def __init__(self):
                for name in _accel._SIGNATURES:
                    setattr(self, name, FakeFn())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Checkout with stale sources -> status is "stale" and warning mentions build.ps1.
            checkout = root / "checkout"
            (checkout / ".git").mkdir(parents=True)
            (checkout / "tools" / "accel" / "src").mkdir(parents=True)
            (checkout / "tools" / "accel" / "src" / "a.cpp").write_bytes(b"int a = 1;\n")
            (checkout / "tools" / "accel" / "src" / ".hidden.cpp").write_bytes(b"ignored\n")
            (checkout / "tools" / "accel" / "build.ps1").write_bytes(b"# b\n")
            d1 = _accel.sources_digest(checkout / "tools" / "accel")
            (checkout / "tools" / "accel" / "src" / ".hidden.cpp").write_bytes(b"still ignored\n")
            self.assertEqual(_accel.sources_digest(checkout / "tools" / "accel"), d1)

            dll = checkout / "out" / "accel" / "dsff_accel.dll"
            dll.parent.mkdir(parents=True)
            dll.write_bytes(b"MZ dll")
            _accel.stamp_path(dll).write_text(
                json.dumps({"sources": "old-digest", "sha256": _accel.sha256_file(dll), "abi": _accel.ABI_VERSION}),
                encoding="utf-8",
            )
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "REPO", checkout),
                mock.patch.object(_accel.runtime, "_dll_candidates", return_value=(dll,)),
                mock.patch.object(_accel.ctypes, "CDLL", return_value=FakeLib()),
                mock.patch.object(_accel.sys, "platform", "win32"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                self.assertIsNotNone(_accel.load())
                st = _accel.status()
                self.assertEqual(st.state, "stale")
                self.assertFalse(st.active)
                warn = _accel.warning()
                self.assertIsNotNone(warn)
                self.assertIn("stale", warn)
                self.assertIn("build.ps1", warn)

            # 2. Valid non-dict JSON ([]) in stamp -> handled cleanly as "invalid" (no AttributeError).
            _accel.stamp_path(dll).write_text("[]", encoding="utf-8")
            self.assertIsNone(_accel.read_stamp(dll))
            self.assertEqual(_accel.stamp_state(dll, d1), "invalid")

            # 3. Release copy (no .git): missing warning never mentions build.ps1; corrupted DLL hash detected.
            release = root / "release"
            release.mkdir()
            (release / "VERSION").write_text("v1.0.0 deadbeef\n", encoding="utf-8")
            missing_st = _accel.AccelStatus(state="missing", detail="not found at plugin\\dsff_accel.dll")
            with mock.patch.object(_accel.sys, "platform", "win32"):
                rel_warn = _accel.warning(missing_st, repo=release)
            self.assertIsNotNone(rel_warn)
            self.assertIn("quarantine", rel_warn)
            self.assertIn("plugin\\dsff_accel.dll", rel_warn)
            self.assertNotIn("build.ps1", rel_warn)

            rel_dll = release / "plugin" / "dsff_accel.dll"
            rel_dll.parent.mkdir(parents=True)
            rel_dll.write_bytes(b"MZ release")
            _accel.stamp_path(rel_dll).write_text(
                json.dumps({"sha256": "0" * 64, "abi": _accel.ABI_VERSION}),
                encoding="utf-8",
            )
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "REPO", release),
                mock.patch.object(_accel.runtime, "_dll_candidates", return_value=(rel_dll,)),
                mock.patch.object(_accel.ctypes, "CDLL", return_value=FakeLib()),
                mock.patch.object(_accel.sys, "platform", "win32"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                st_rel = _accel.status()
                self.assertEqual(st_rel.state, "stale")
                self.assertIn("SHA-256", st_rel.detail)
                warn_rel = _accel.warning()
                self.assertIsNotNone(warn_rel)
                self.assertIn("integrity check", warn_rel)
                self.assertIn("plugin\\dsff_accel.dll", warn_rel)
                self.assertNotIn("build.ps1", warn_rel)

    def test_emscripten_loader_candidates_stamps_and_warnings(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        class FakeFn:
            def __call__(self):
                return _accel.ABI_VERSION

        class FakeLib:
            def __init__(self):
                for name in _accel._SIGNATURES:
                    setattr(self, name, FakeFn())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkout = root / "checkout"
            (checkout / ".git").mkdir(parents=True)
            (checkout / "tools" / "accel" / "src").mkdir(parents=True)
            (checkout / "tools" / "accel" / "src" / "a.cpp").write_bytes(b"int a = 1;\n")
            (checkout / "tools" / "accel" / "build-wasm.ps1").write_bytes(b"# ps1\n")
            (checkout / "tools" / "accel" / "build-wasm.sh").write_bytes(b"# sh\n")
            wasm_digest = _accel.sources_digest(checkout / "tools" / "accel", wasm=True)

            so = checkout / "out" / "accel" / "dsff_accel.so"
            so.parent.mkdir(parents=True)
            so.write_bytes(b"\x00asm\x01\x00\x00\x00")
            self.assertEqual(_accel.stamp_path(so).name, "dsff_accel.wasm.build.json")

            # Current stamp loads cleanly under emscripten wasm32 (4-byte pointers).
            _accel.stamp_path(so).write_text(
                json.dumps(
                    {
                        "sources": wasm_digest,
                        "sha256": _accel.sha256_file(so),
                        "abi": _accel.ABI_VERSION,
                        "platform": "emscripten_5_0_3",
                    }
                ),
                encoding="utf-8",
            )
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "REPO", checkout),
                mock.patch.object(_accel.ctypes, "CDLL", return_value=FakeLib()),
                mock.patch.object(_accel.sys, "platform", "emscripten"),
                mock.patch.object(_accel.sysconfig, "get_platform", return_value="emscripten-5.0.3-wasm32"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=4),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                os.environ.pop("DSFFORZA_ACCEL_PATH", None)
                self.assertEqual(
                    _accel._dll_candidates(),
                    (checkout / "out" / "accel" / "dsff_accel.so", checkout / "plugin" / "dsff_accel.so"),
                )
                self.assertIsNotNone(_accel.load())
                st = _accel.status()
                self.assertEqual(st.state, "loaded")
                self.assertEqual(st.stamp, "current")
                self.assertTrue(st.active)
                self.assertIsNone(_accel.warning())

            # Platform mismatch in WASM stamp flags stale with build-wasm guidance.
            _accel.stamp_path(so).write_text(
                json.dumps(
                    {
                        "sources": wasm_digest,
                        "sha256": _accel.sha256_file(so),
                        "abi": _accel.ABI_VERSION,
                        "platform": "emscripten_4_0_0",
                    }
                ),
                encoding="utf-8",
            )
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "REPO", checkout),
                mock.patch.object(_accel.ctypes, "CDLL", return_value=FakeLib()),
                mock.patch.object(_accel.sys, "platform", "emscripten"),
                mock.patch.object(_accel.sysconfig, "get_platform", return_value="emscripten-5.0.3-wasm32"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=4),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                os.environ.pop("DSFFORZA_ACCEL_PATH", None)
                st_plat = _accel.status()
                self.assertEqual(st_plat.state, "stale")
                self.assertIn("platform", st_plat.detail)
                warn_plat = _accel.warning()
                self.assertIsNotNone(warn_plat)
                self.assertIn("build-wasm", warn_plat)

            # DSFFORZA_ACCEL_PATH overrides default candidates.
            custom = root / "custom" / "dsff_accel.so"
            with mock.patch.dict(os.environ, {"DSFFORZA_ACCEL_PATH": str(custom)}, clear=False):
                self.assertEqual(_accel._dll_candidates(), (custom,))

            # 64-bit pointer size on emscripten is rejected as wrong-arch.
            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.sys, "platform", "emscripten"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                self.assertIsNone(_accel.load())
                self.assertEqual(_accel.status().state, "wrong-arch")

    def test_linux_x86_64_loader_and_candidates(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        class FakeFn:
            def __call__(self):
                return _accel.ABI_VERSION

        class FakeLib:
            def __init__(self):
                for name in _accel._SIGNATURES:
                    setattr(self, name, FakeFn())

        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "checkout"
            (checkout / ".git").mkdir(parents=True)
            accel_dir = checkout / "tools" / "accel"
            (accel_dir / "src").mkdir(parents=True)
            (accel_dir / "src" / "a.cpp").write_bytes(b"int a = 1;\n")
            (accel_dir / "build.ps1").write_bytes(b"# win\n")
            (accel_dir / "build-wasm.sh").write_bytes(b"# wasm\n")
            (accel_dir / "build-linux.sh").write_bytes(b"#!/usr/bin/env sh\n")

            linux_digest = _accel.sources_digest(accel_dir, linux=True)
            self.assertNotEqual(linux_digest, _accel.sources_digest(accel_dir))
            self.assertNotEqual(linux_digest, _accel.sources_digest(accel_dir, wasm=True))
            with self.assertRaises(ValueError):
                _accel.sources_digest(accel_dir, wasm=True, linux=True)

            # LF normalization and script scoping: editing build.ps1 does not change linux digest.
            (accel_dir / "build.ps1").write_bytes(b"# win modified\n")
            self.assertEqual(_accel.sources_digest(accel_dir, linux=True), linux_digest)
            (accel_dir / "build-linux.sh").write_bytes(b"#!/usr/bin/env sh\r\n")
            self.assertEqual(_accel.sources_digest(accel_dir, linux=True), linux_digest)

            so = checkout / "out" / "accel" / "libdsff_accel.so"
            so.parent.mkdir(parents=True)
            so.write_bytes(b"\x7fELF\x02\x01\x01\x00")
            self.assertEqual(_accel.stamp_path(so).name, "libdsff_accel.build.json")
            self.assertEqual(_accel.stamp_path(so.with_name("dsff_accel.so")).name, "dsff_accel.wasm.build.json")
            self.assertEqual(_accel.stamp_path(so.with_name("dsff_accel.dll")).name, "dsff_accel.build.json")

            _accel.stamp_path(so).write_text(
                json.dumps(
                    {
                        "sources": linux_digest,
                        "sha256": _accel.sha256_file(so),
                        "abi": _accel.ABI_VERSION,
                        "platform": "linux_x86_64",
                    }
                ),
                encoding="utf-8",
            )
            for arch in ("x86_64", "amd64"):
                _accel.reset()
                with (
                    mock.patch.dict(os.environ, {}, clear=False),
                    mock.patch.object(_accel.runtime, "REPO", checkout),
                    mock.patch.object(_accel.ctypes, "CDLL", return_value=FakeLib()),
                    mock.patch.object(_accel.sys, "platform", "linux"),
                    mock.patch.object(_accel.platform, "machine", return_value=arch),
                    mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
                ):
                    os.environ.pop("DSFFORZA_NO_ACCEL", None)
                    os.environ.pop("DSFFORZA_ACCEL_PATH", None)
                    self.assertTrue(_accel._is_supported_platform())
                    self.assertEqual(_accel._default_lib_name(), "libdsff_accel.so")
                    self.assertEqual(
                        _accel._dll_candidates(),
                        (
                            checkout / "out" / "accel" / "libdsff_accel.so",
                            checkout / "plugin" / "libdsff_accel.so",
                        ),
                    )
                    self.assertIsNotNone(_accel.load())
                    st = _accel.status()
                    self.assertEqual(st.state, "loaded")
                    self.assertEqual(st.stamp, "current")
                    self.assertTrue(st.active)
                    self.assertIsNone(_accel.warning())

    def test_linux_x86_64_stamp_staleness_and_warnings(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        class FakeFn:
            def __call__(self):
                return _accel.ABI_VERSION

        class FakeLib:
            def __init__(self):
                for name in _accel._SIGNATURES:
                    setattr(self, name, FakeFn())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkout = root / "checkout"
            (checkout / ".git").mkdir(parents=True)
            accel_dir = checkout / "tools" / "accel"
            (accel_dir / "src").mkdir(parents=True)
            (accel_dir / "src" / "a.cpp").write_bytes(b"int a = 1;\n")
            (accel_dir / "build-linux.sh").write_bytes(b"#!/usr/bin/env sh\n")

            so = checkout / "out" / "accel" / "libdsff_accel.so"
            so.parent.mkdir(parents=True)
            so.write_bytes(b"\x7fELF\x02\x01\x01\x00")
            orig_digest = _accel.sources_digest(accel_dir, linux=True)
            _accel.stamp_path(so).write_text(
                json.dumps(
                    {
                        "sources": orig_digest,
                        "sha256": _accel.sha256_file(so),
                        "abi": _accel.ABI_VERSION,
                        "platform": "linux_x86_64",
                    }
                ),
                encoding="utf-8",
            )

            # Modifying build-linux.sh makes check_stamp auto-detect staleness with build-linux.sh guidance.
            (accel_dir / "build-linux.sh").write_bytes(b"#!/usr/bin/env sh\n# changed\n")
            st_kind, st_detail = _accel.check_stamp(so, repo=checkout, abi_ok=True)
            self.assertEqual(st_kind, "stale")
            self.assertIn("tools/accel sources", st_detail)

            _accel.reset()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.object(_accel.runtime, "REPO", checkout),
                mock.patch.object(_accel.ctypes, "CDLL", return_value=FakeLib()),
                mock.patch.object(_accel.sys, "platform", "linux"),
                mock.patch.object(_accel.platform, "machine", return_value="x86_64"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                os.environ.pop("DSFFORZA_ACCEL_PATH", None)
                self.assertEqual(_accel.status().state, "stale")
                warn_stale = _accel.warning()
                self.assertIsNotNone(warn_stale)
                self.assertIn("tools/accel/build-linux.sh", warn_stale)

            # Platform mismatch in Linux stamp flags stale.
            updated_digest = _accel.sources_digest(accel_dir, linux=True)
            _accel.stamp_path(so).write_text(
                json.dumps(
                    {
                        "sources": updated_digest,
                        "sha256": _accel.sha256_file(so),
                        "abi": _accel.ABI_VERSION,
                        "platform": "linux_aarch64",
                    }
                ),
                encoding="utf-8",
            )
            release = root / "release"
            release.mkdir()
            missing_st = _accel.AccelStatus(state="missing", detail="not found at out/accel/libdsff_accel.so")
            stale_st = _accel.AccelStatus(
                state="stale",
                path=release / "plugin" / "libdsff_accel.so",
                detail="shared library SHA-256 does not match libdsff_accel.build.json",
            )
            with (
                mock.patch.object(_accel.sys, "platform", "linux"),
                mock.patch.object(_accel.platform, "machine", return_value="x86_64"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                st_plat, det_plat = _accel.check_stamp(so, repo=checkout, abi_ok=True)
                self.assertEqual(st_plat, "stale")
                self.assertIn("platform", det_plat)

                chk_warn = _accel.warning(missing_st, repo=checkout)
                self.assertIsNotNone(chk_warn)
                self.assertIn("libdsff_accel.so", chk_warn)
                self.assertIn("tools/accel/build-linux.sh", chk_warn)

                rel_missing_warn = _accel.warning(missing_st, repo=release)
                self.assertIsNotNone(rel_missing_warn)
                self.assertIn("plugin/libdsff_accel.so", rel_missing_warn)
                self.assertNotIn("build-linux.sh", rel_missing_warn)

                rel_stale_warn = _accel.warning(stale_st, repo=release)
                self.assertIsNotNone(rel_stale_warn)
                self.assertIn("integrity check", rel_stale_warn)
                self.assertIn("plugin/libdsff_accel.build.json", rel_stale_warn)
                self.assertNotIn("build-linux.sh", rel_stale_warn)

    def test_linux_custom_accel_path_and_free_library(self):
        import json
        import sys as _sys
        import tempfile
        import types
        from pathlib import Path
        from unittest import mock

        class FakeFn:
            def __call__(self):
                return _accel.ABI_VERSION

        class FakeLib:
            def __init__(self, handle=0):
                self._handle = handle
                for name in _accel._SIGNATURES:
                    setattr(self, name, FakeFn())

        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "checkout"
            (checkout / ".git").mkdir(parents=True)
            accel_dir = checkout / "tools" / "accel"
            (accel_dir / "src").mkdir(parents=True)
            (accel_dir / "src" / "a.cpp").write_bytes(b"int a = 1;\n")
            (accel_dir / "build-linux.sh").write_bytes(b"#!/usr/bin/env sh\n")
            linux_digest = _accel.sources_digest(accel_dir, linux=True)

            custom_so = Path(tmp) / "custom" / "my_native_accel.so"
            custom_so.parent.mkdir(parents=True)
            custom_so.write_bytes(b"\x7fELF\x02\x01\x01\x00")
            (custom_so.parent / "libdsff_accel.build.json").write_text(
                json.dumps(
                    {
                        "sources": linux_digest,
                        "sha256": _accel.sha256_file(custom_so),
                        "abi": _accel.ABI_VERSION,
                        "platform": "linux_x86_64",
                    }
                ),
                encoding="utf-8",
            )

            _accel.reset()
            with (
                mock.patch.dict(os.environ, {"DSFFORZA_ACCEL_PATH": str(custom_so)}, clear=False),
                mock.patch.object(_accel.runtime, "REPO", checkout),
                mock.patch.object(_accel.ctypes, "CDLL", return_value=FakeLib(handle=0x1234)),
                mock.patch.object(_accel.sys, "platform", "linux"),
                mock.patch.object(_accel.platform, "machine", return_value="x86_64"),
                mock.patch.object(_accel.ctypes, "sizeof", return_value=8),
            ):
                os.environ.pop("DSFFORZA_NO_ACCEL", None)
                self.assertEqual(_accel.stamp_path(custom_so).name, "libdsff_accel.build.json")
                self.assertEqual(
                    _accel.stamp_path(custom_so.with_name("dsff_accel.so")).name,
                    "dsff_accel.wasm.build.json",
                )
                self.assertEqual(_accel.check_stamp(custom_so, repo=checkout, abi_ok=True), ("current", ""))
                self.assertIsNotNone(_accel.load())
                st = _accel.status()
                self.assertEqual(st.state, "loaded")
                self.assertEqual(st.stamp, "current")
                self.assertEqual(st.path, custom_so)
                self.assertIsNone(_accel.warning())

                # Verify _free_library invokes _ctypes.dlclose on Linux.
                closed: list[int] = []
                fake_ctypes = types.SimpleNamespace(dlclose=closed.append)
                with mock.patch.dict(_sys.modules, {"_ctypes": fake_ctypes}):
                    _accel._free_library(FakeLib(handle=0xBEEF))
                self.assertEqual(closed, [0xBEEF])

    def test_build_linux_script_line_endings_and_flags(self):
        script = _accel.REPO / "tools" / "accel" / "build-linux.sh"
        raw = script.read_bytes()
        self.assertNotIn(b"\r\n", raw, "build-linux.sh must use LF line endings")
        text = raw.decode("utf-8")
        self.assertTrue(text.startswith("#!/usr/bin/env sh\n"))
        for token in (
            "-std=c++17",
            "-fno-fast-math",
            "-ffp-contract=off",
            "-fPIC",
            "-fvisibility=hidden",
            "-fno-exceptions",
            "-fno-rtti",
            "-mavx2 -mfma",
            "-msse2",
            "-shared",
            "-lm",
            "libdsff_accel.so",
            "libdsff_accel.build.json",
            "linux_x86_64",
        ):
            self.assertIn(token, text)


if __name__ == "__main__":
    unittest.main()
