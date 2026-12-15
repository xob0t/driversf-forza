"""Bit-exact parity tests between native `dsff_accel.dll` kernels and Python/NumPy fallbacks."""

from __future__ import annotations

import os
import unittest
from contextlib import contextmanager

import numpy as np

from dsfforza import _accel
from dsfforza.convert import _geom, lenses
from dsfforza.convert.cockpit import visibility
from dsfforza.convert.forza2dsf import wheels
from dsfforza.formats import dds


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


class AccelParityTest(unittest.TestCase):
    def setUp(self):
        if _accel.load() is None:
            if os.environ.get("DSFFORZA_REQUIRE_ACCEL") == "1" and os.environ.get("DSFFORZA_NO_ACCEL") != "1":
                self.fail("DSFFORZA_REQUIRE_ACCEL=1 but dsff_accel.dll failed to load")
            self.skipTest("dsff_accel.dll not built")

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

    def test_geom_triangles_cells_and_texels_many_parity(self):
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

        uv_fin = rng.uniform(-10.0, 80.0, (80, 3, 2))
        uv_fin[0] = [[5.2, 5.2], [5.21, 5.2], [5.2, 5.21]]
        ix_a, iy_a, b_a, o_a = _geom.texels_many(uv_fin)
        with _no_accel():
            ix_p, iy_p, b_p, o_p = _geom.texels_many(uv_fin)
        self.assertTrue(np.array_equal(ix_a, ix_p))
        self.assertTrue(np.array_equal(iy_a, iy_p))
        self.assertTrue(np.array_equal(b_a, b_p))
        self.assertTrue(np.array_equal(o_a, o_p))

    def test_lenses_intersect_parity(self):
        rng = np.random.default_rng(103)
        origins = rng.uniform(-0.5, 0.5, (90, 3))
        dirs = rng.normal(size=(90, 3))
        dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
        v0 = rng.uniform(-0.6, 0.6, (200, 3))
        e1 = rng.uniform(-0.2, 0.2, (200, 3))
        e2 = rng.uniform(-0.2, 0.2, (200, 3))
        tris = (v0, e1, e2)

        acc = lenses._intersect_sparse(origins, dirs, tris)
        with _no_accel():
            py = lenses._intersect_sparse(origins, dirs, tris)
        for a, b in zip(acc, py, strict=True):
            self.assertTrue(np.array_equal(a, b))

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

    def test_wheel_sky_parity(self):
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


class AccelLoaderTest(unittest.TestCase):
    def test_no_accel_env_disables_load(self):
        with _no_accel():
            self.assertIsNone(_accel.load())


if __name__ == "__main__":
    unittest.main()
