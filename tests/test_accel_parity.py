"""Bit-exact parity tests for AVX2 dispatch and damage_votes_query C++ optimizations."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np

from dsfforza import _accel
from dsfforza.convert import trim_art
from dsfforza.convert.damage.core import PANEL_FACING, Box
from dsfforza.convert.damage.plan import DamagePlan
from dsfforza.convert.forza2dsf import vertices as f2d_vert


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


def _make_vote_scene(rng: np.random.Generator, n_tris: int, spread: float, tri_size: float, n_pairs: int = 6):
    centers = rng.uniform(-spread, spread, (n_tris, 3))
    corners = centers[:, None, :] + rng.uniform(-tri_size, tri_size, (n_tris, 3, 3))
    cr = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    clen = np.linalg.norm(cr, axis=1, keepdims=True)
    tnormals = np.where(clen > 1e-12, cr / np.where(clen > 1e-12, clen, 1.0), 0.0)
    pair_list = [(0, int(v)) for v in rng.integers(0, n_pairs, n_tris).tolist()]
    host_tris = [
        (tuple(tuple(corners[t, c].tolist()) for c in range(3)), pair_list[t], tuple(tnormals[t].tolist()), False)
        for t in range(n_tris)
    ]
    f_mock = SimpleNamespace(tris=host_tris)
    plan = DamagePlan.__new__(DamagePlan)
    plan._grids = {}
    plan.forza_box = Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
    allowed = {(0, p) for p in range(n_pairs)}
    index = plan._tri_index(f_mock, allowed)
    return plan, f_mock, index


class AccelParityPerf3aTest(unittest.TestCase):
    def setUp(self):
        if _accel.load() is None:
            lib_name = _accel._default_lib_name()
            if os.environ.get("DSFFORZA_REQUIRE_ACCEL") == "1" and os.environ.get("DSFFORZA_NO_ACCEL") != "1":
                self.fail(f"DSFFORZA_REQUIRE_ACCEL=1 but {lib_name} failed to load ({_accel.status().detail})")
            self.skipTest(f"{lib_name} not built")

    def test_damage_votes_dense_sparse_and_stop_r_completion_parity(self):
        """Dense, sparse (stop_r < 0 completed in C++), tie-breaking, and non-unit normal parity."""
        rng = np.random.default_rng(3101)
        configs = [
            # Dense scene (hits stop_r = 0..2, heavy cell-AABB & top-3 pruning)
            (250, 0.9, 0.12, 140),
            # Sparse scene (many queries have <3 candidates <= 7*cell -> stop_r < 0 completed in C++)
            (18, 1.0, 0.05, 160),
            # Large multi-cell triangles (high dhi - dlo multiplicity)
            (40, 0.9, 0.45, 120),
        ]
        for n_tris, spread, tri_size, n_q in configs:
            plan, f_mock, index = _make_vote_scene(rng, n_tris, spread, tri_size)
            q_pts = [tuple(p) for p in rng.uniform(-1.1, 1.1, (n_q, 3)).tolist()]
            nrm_raw = rng.normal(size=(n_q, 3))
            nrm_raw /= np.linalg.norm(nrm_raw, axis=1, keepdims=True)
            # Include unit normals, None normals, and scaled non-unit normals (negative pen check).
            q_nrms = []
            for i in range(n_q):
                if i % 5 == 0:
                    q_nrms.append(None)
                elif i % 11 == 0:
                    q_nrms.append(tuple((nrm_raw[i] * 2.5).tolist()))
                else:
                    q_nrms.append(tuple(nrm_raw[i].tolist()))

            # Verify finite sparse queries complete entirely in C++ (zero out_slow fallback).
            q_arr = np.asarray(q_pts, dtype=np.float64)
            has_arr = np.array([n is not None for n in q_nrms], dtype=bool)
            nrm_arr = np.array([n if n is not None else (0.0, 0.0, 0.0) for n in q_nrms], dtype=np.float64)
            _, _, handle = plan._get_vote_accel_entry(index, f_mock)
            for reach in (None, 0.25, 0.05):
                _, out_slow = _accel.damage_votes_query(handle, q_arr, has_arr, nrm_arr, index[0], PANEL_FACING, reach)
                self.assertFalse(
                    out_slow.any(),
                    f"expected zero Python slow fallback for finite queries (n_tris={n_tris}, reach={reach})",
                )
                va = plan._votes(index, f_mock, q_pts, q_nrms, reach)
                with _no_accel():
                    vp = plan._votes(index, f_mock, q_pts, q_nrms, reach)
                self.assertEqual(va, vp, f"damage_votes mismatch (n_tris={n_tris}, reach={reach})")
                # Also verify direct _vote oracle matches on every query.
                v_oracle = [plan._vote(index, f_mock, p, n, reach) for p, n in zip(q_pts, q_nrms, strict=True)]
                self.assertEqual(va, v_oracle, f"damage_votes oracle mismatch (n_tris={n_tris}, reach={reach})")

    def test_damage_votes_exact_ties_and_nonfinite_parity(self):
        """Exact score ties break by rank, equal weights preserve order, and NaN falls back cleanly."""
        tri_a = ((0.0, 0.0, 0.0), (0.04, 0.0, 0.0), (0.0, 0.04, 0.0))
        tri_b = ((0.35, 0.0, 0.0), (0.39, 0.0, 0.0), (0.35, 0.04, 0.0))
        up = (0.0, 0.0, 1.0)
        # Identical triangles with different pairs test exact tie breaking; tri_b is > 4 cells away.
        host_tris = [
            (tri_a, (0, 3), up, False),
            (tri_a, (0, 1), up, False),
            (tri_a, (0, 2), up, False),
            (tri_b, (0, 4), up, False),
            (tri_b, (0, 5), up, False),
        ]
        f_mock = SimpleNamespace(tris=host_tris)
        plan = DamagePlan.__new__(DamagePlan)
        plan._grids = {}
        plan.forza_box = Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
        index = plan._tri_index(f_mock, {(0, 1), (0, 2), (0, 3), (0, 4), (0, 5)})
        q_pts = [
            (0.01, 0.01, 0.0),
            (0.01, 0.01, 0.02),
            (0.36, 0.01, 0.55),  # sparse: only 2 tris within 7 cells, both > 7*cell if facing inverted
            (0.85, 0.85, 0.85),  # empty neighborhood (>7 cells from all tris)
            (0.01, 0.01, 0.01),  # non-finite normal -> bad=true -> out_slow=1 fallback parity
        ]
        q_nrms = [up, (0.0, 0.0, -1.0), (0.0, 0.0, -1.0), None, (float("nan"), 0.0, 0.0)]
        for reach in (None, 0.3):
            va = plan._votes(index, f_mock, q_pts, q_nrms, reach)
            with _no_accel():
                vp = plan._votes(index, f_mock, q_pts, q_nrms, reach)
            self.assertEqual(va, vp, f"tie/nonfinite mismatch for reach={reach}")
        # Non-finite query coordinates signal out_slow=1 cleanly without crashing.
        _, _, handle = plan._get_vote_accel_entry(index, f_mock)
        out_p, out_s = _accel.damage_votes_query(
            handle,
            np.array([[np.nan, 0.0, 0.0]], dtype=np.float64),
            np.array([False], dtype=bool),
            np.zeros((1, 3), dtype=np.float64),
            index[0],
            PANEL_FACING,
            None,
        )
        self.assertEqual(int(out_p[0]), -1)
        self.assertEqual(int(out_s[0]), 1)

    def test_avx2_vs_sse2_and_python_parity(self):
        """AVX2 dispatch (when supported on x64) matches SSE2 (DSFF_ACCEL_NO_AVX2=1) and Python bit-for-bit."""
        rng = np.random.default_rng(3102)
        tris = rng.uniform(-1.0, 1.0, (120, 3, 3))
        pts = rng.uniform(-0.8, 0.8, (50, 3))
        nrm = rng.normal(size=(50, 3))
        nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)
        sky_avx2 = f2d_vert.body_sky(pts, nrm, tris)
        with _no_accel():
            sky_py = f2d_vert.body_sky(pts, nrm, tris)
        self.assertTrue(np.array_equal(sky_avx2, sky_py))

        axes = np.eye(3, dtype=np.float64)
        inv_px = 1.0 / trim_art.VIEW_PIXEL
        v_axes = [((2, 1.0), (0, 1.0), (1, 1.0)), ((0, -1.0), (2, 1.0), (1, 1.0))]
        entry_a = {"occ": tris, "views": {}}
        entry_p = {"occ": tris, "views": {}}
        trim_art._fill_occ_views(entry_a, [0, 1], v_axes, axes, inv_px)
        with _no_accel():
            trim_art._fill_occ_views(entry_p, [0, 1], v_axes, axes, inv_px)
        for vi in (0, 1):
            self.assertTrue(np.array_equal(entry_a["views"][vi][0], entry_p["views"][vi][0]))

        # Subprocess with DSFF_ACCEL_NO_AVX2=1 exercises the SSE2 fallback directly and checks bit-exact parity.
        code = (
            "import hashlib, numpy as np\n"
            "from dsfforza.convert import trim_art\n"
            "from dsfforza.convert.forza2dsf import vertices as f2d_vert\n"
            "rng = np.random.default_rng(3102)\n"
            "tris = rng.uniform(-1.0, 1.0, (120, 3, 3))\n"
            "pts = rng.uniform(-0.8, 0.8, (50, 3))\n"
            "nrm = rng.normal(size=(50, 3))\n"
            "nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)\n"
            "sky = f2d_vert.body_sky(pts, nrm, tris)\n"
            "axes = np.eye(3, dtype=np.float64)\n"
            "v_axes = [((2, 1.0), (0, 1.0), (1, 1.0)), ((0, -1.0), (2, 1.0), (1, 1.0))]\n"
            "entry = {'occ': tris, 'views': {}}\n"
            "trim_art._fill_occ_views(entry, [0, 1], v_axes, axes, 1.0 / trim_art.VIEW_PIXEL)\n"
            "h = hashlib.sha256(np.asarray(sky, dtype=np.float64).tobytes() + entry['views'][0][0].tobytes() + entry['views'][1][0].tobytes())\n"
            "print(h.hexdigest())\n"
        )
        import hashlib

        want = hashlib.sha256(
            np.asarray(sky_avx2, dtype=np.float64).tobytes()
            + entry_a["views"][0][0].tobytes()
            + entry_a["views"][1][0].tobytes()
        ).hexdigest()
        env = dict(os.environ)
        env["DSFF_ACCEL_NO_AVX2"] = "1"
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), want)

    def test_body_sky_bvh_union_empty_operand_parity(self):
        """AVX2/SSE2 body_sky union queries handle empty BVHs in either operand order cleanly."""
        rng = np.random.default_rng(3103)
        tris = rng.uniform(-1.0, 1.0, (96, 3, 3))
        pts = rng.uniform(-0.8, 0.8, (40, 3))
        nrm = rng.normal(size=(40, 3))
        nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)
        hemi = f2d_vert._body_hemisphere(f2d_vert.BODY_SKY_RAYS)
        eps = f2d_vert.BODY_SKY_EPS

        with _no_accel():
            want_full = np.asarray(f2d_vert.body_sky(pts, nrm, tris), dtype=np.float64)
            want_empty = np.asarray(
                f2d_vert.body_sky(pts, nrm, np.empty((0, 3, 3), dtype=np.float64)), dtype=np.float64
            )

        with (
            _accel.body_sky_bvh_create(np.empty((0, 3, 3), dtype=np.float64)) as empty_bvh,
            _accel.body_sky_bvh_create(np.full((2, 3, 3), np.nan, dtype=np.float64)) as nan_empty_bvh,
            _accel.body_sky_bvh_create(tris) as full_bvh,
        ):
            self.assertIsNotNone(empty_bvh)
            self.assertIsNotNone(nan_empty_bvh)
            self.assertIsNotNone(full_bvh)
            for b_a, b_b in (
                (empty_bvh, full_bvh),
                (full_bvh, empty_bvh),
                (nan_empty_bvh, full_bvh),
                (full_bvh, nan_empty_bvh),
            ):
                got = _accel.body_sky_bvh_query_union(b_a, b_b, pts, nrm, hemi, eps)
                self.assertIsNotNone(got)
                self.assertTrue(np.array_equal(got, want_full))
            got_both_empty = _accel.body_sky_bvh_query_union(empty_bvh, nan_empty_bvh, pts, nrm, hemi, eps)
            self.assertIsNotNone(got_both_empty)
            self.assertTrue(np.array_equal(got_both_empty, want_empty))


if __name__ == "__main__":
    unittest.main()
