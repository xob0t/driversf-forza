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

        cands = tris[:48]
        extra = rng.uniform(-1.0, 1.0, (16, 3, 3))
        trim_art._OCCLUDER_CACHE.clear()
        seen_avx2 = trim_art.seen_from_outside(tris, cands, extra_occluders=extra)
        with _no_accel():
            seen_py = trim_art.seen_from_outside(tris, cands, extra_occluders=extra)
        self.assertTrue(np.array_equal(seen_avx2, seen_py))
        trim_art._OCCLUDER_CACHE.clear()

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
            "extra = rng.uniform(-1.0, 1.0, (16, 3, 3))\n"
            "seen = trim_art.seen_from_outside(tris, tris[:48], extra_occluders=extra)\n"
            "h = hashlib.sha256(np.asarray(sky, dtype=np.float64).tobytes() + np.asarray(seen, dtype=bool).tobytes())\n"
            "print(h.hexdigest())\n"
        )
        import hashlib

        want = hashlib.sha256(
            np.asarray(sky_avx2, dtype=np.float64).tobytes() + np.asarray(seen_avx2, dtype=bool).tobytes()
        ).hexdigest()
        env = dict(os.environ)
        env["DSFF_ACCEL_NO_AVX2"] = "1"
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), want)

    def test_axis_parallel_boundary_bvh_slab_avx2_sse2_python_parity(self):
        """Cardinal ±X/±Y/±Z parallel rays on zero and nonzero BVH node boundaries match exact
        reference across AVX2, SSE2 (DSFF_ACCEL_NO_AVX2=1), and Python BVH."""
        from dsfforza.convert import _geom

        def plane(a, b, z):
            return [
                [[a, -1.0, z], [b, -1.0, z], [b, 1.0, z]],
                [[a, -1.0, z], [b, 1.0, z], [a, 1.0, z]],
            ]

        c = np.array([[[-0.125, -0.25, -0.003], [0.25, 0.0, -0.003], [-0.125, 0.25, -0.003]]], dtype=np.float64)
        e = np.array(plane(-1.0, -0.001, -0.001) + plane(0.001, 1.0, -0.001), dtype=np.float64)
        o3 = np.array([tri for i in range(3) for tri in plane(-1.0, 0.0, i * 0.1)], dtype=np.float64)
        o5 = np.array([tri for i in range(5) for tri in plane(-1.0, 0.0, i * 0.1)], dtype=np.float64)

        trim_art._OCCLUDER_CACHE.clear()
        for o in (o3, o5):
            got_avx2 = trim_art.seen_from_outside(o, c, e)
            with _no_accel():
                got_py = trim_art.seen_from_outside(o, c, e)
            self.assertEqual(got_avx2.tolist(), [False])
            self.assertEqual(got_py.tolist(), [False])
        trim_art._OCCLUDER_CACHE.clear()

        # Direct BodySkyBvh.ray_hits across all 6 cardinal directions (±X, ±Y, ±Z), both zero
        # and nonzero node boundaries, and degenerate flat AABBs (orig == lo == hi == 0.0).
        tris_direct = np.concatenate(
            [
                o5,
                o5 + np.array([2.5, -1.25, 0.75]),
                o5[..., [2, 1, 0]],
                o5[..., [0, 2, 1]],
            ],
            axis=0,
        )
        origins = np.array(
            [
                [0.0, 0.0, -0.003],
                [0.0, 0.0, 0.503],
                [2.5, -1.25, 0.747],
                [2.5, -1.25, 1.253],
                [-0.003, 0.0, 0.0],
                [0.503, 0.0, 0.0],
                [0.0, -0.003, 0.0],
                [0.0, 0.503, 0.0],
                [0.0, 0.0, 0.0],
            ],
            dtype=np.float64,
        )
        dirs = np.array(
            [
                [0.0, 0.0, 1.0],
                [0.0, 0.0, -1.0],
                [0.0, 0.0, 1.0],
                [0.0, 0.0, -1.0],
                [1.0, 0.0, 0.0],
                [-1.0, 0.0, 0.0],
                [0.0, 1.0, 0.0],
                [0.0, -1.0, 0.0],
                [-0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        occ_tris = [(tuple(t[0].tolist()), tuple(t[1].tolist()), tuple(t[2].tolist())) for t in tris_direct]
        want_direct = np.array(
            [
                any(
                    (dist := _geom.ray_hit(tuple(orig.tolist()), tuple(d.tolist()), tri)) is not None
                    and dist > trim_art.RAY_EPS
                    for tri in occ_tris
                )
                for orig, d in zip(origins, dirs, strict=True)
            ],
            dtype=bool,
        )
        with _accel.body_sky_bvh_create(tris_direct) as bvh:
            self.assertIsNotNone(bvh)
            got_direct_avx2 = bvh.ray_hits(origins, dirs, t_min=trim_art.RAY_EPS, two_sided=True)
        self.assertTrue(np.array_equal(got_direct_avx2, want_direct))

        # Check body_sky on a centreline point (x = 0) with upward axis-parallel hemi rays too.
        pts_sky = np.array([[0.0, -0.003, 0.0], [2.5, -1.25, 0.747]], dtype=np.float64)
        nrm_sky = np.array([[0.0, 1.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
        sky_avx2 = f2d_vert.body_sky(pts_sky, nrm_sky, tris_direct)
        with _no_accel():
            sky_py = f2d_vert.body_sky(pts_sky, nrm_sky, tris_direct)
        self.assertTrue(np.array_equal(sky_avx2, sky_py))

        code = (
            "import json, numpy as np\n"
            "from dsfforza import _accel\n"
            "from dsfforza.convert import trim_art\n"
            "from dsfforza.convert.forza2dsf import vertices as f2d_vert\n"
            "def plane(a, b, z):\n"
            "    return [[[a,-1.,z],[b,-1.,z],[b,1.,z]],[[a,-1.,z],[b,1.,z],[a,1.,z]]]\n"
            "c = np.array([[[-.125,-.25,-.003],[.25,0,-.003],[-.125,.25,-.003]]], dtype=np.float64)\n"
            "e = np.array(plane(-1.,-.001,-.001) + plane(.001,1.,-.001), dtype=np.float64)\n"
            "o3 = np.array(sum([plane(-1.,0.,i*.1) for i in range(3)], []), dtype=np.float64)\n"
            "o5 = np.array(sum([plane(-1.,0.,i*.1) for i in range(5)], []), dtype=np.float64)\n"
            "s3 = trim_art.seen_from_outside(o3, c, e).tolist()\n"
            "s5 = trim_art.seen_from_outside(o5, c, e).tolist()\n"
            "tris = np.concatenate([o5, o5 + np.array([2.5,-1.25,0.75]), o5[...,[2,1,0]], o5[...,[0,2,1]]], axis=0)\n"
            "origins = np.array([[0,0,-.003],[0,0,.503],[2.5,-1.25,.747],[2.5,-1.25,1.253],"
            "[-.003,0,0],[.503,0,0],[0,-.003,0],[0,.503,0],[0,0,0]], dtype=np.float64)\n"
            "dirs = np.array([[0,0,1],[0,0,-1],[0,0,1],[0,0,-1],[1,0,0],[-1,0,0],[0,1,0],[0,-1,0],[-0.,0,1]], dtype=np.float64)\n"
            "with _accel.body_sky_bvh_create(tris) as bvh:\n"
            "    dh = bvh.ray_hits(origins, dirs, t_min=trim_art.RAY_EPS, two_sided=True).tolist()\n"
            "sky = list(f2d_vert.body_sky(np.array([[0.,-.003,0.],[2.5,-1.25,.747]]), np.array([[0.,1.,0.],[0.,1.,0.]]), tris))\n"
            "print(json.dumps([s3, s5, dh, sky]))\n"
        )
        import json

        env = dict(os.environ)
        env["DSFF_ACCEL_NO_AVX2"] = "1"
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
        got_sse2 = json.loads(proc.stdout.strip())
        self.assertEqual(got_sse2, [[False], [False], want_direct.tolist(), list(sky_avx2)])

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

    def test_body_sky_octant_frustum_edge_cases_parity(self):
        """World-space octant ordering + 6-plane frustum cull match Python and SSE2 bit-for-bit
        across vertical/horizontal panels, quadrant seams, >256 rays, and large coordinates."""
        import hashlib

        from dsfforza.convert.forza2dsf import wheels as f2d_wheels

        rng = np.random.default_rng(4101)
        # Build 180 solid occluder triangles spanning all 4 XZ quadrants and multiple heights,
        # including triangles straddling x=0, z=0, and thin double-sided panels.
        centers = rng.uniform(-1.5, 1.5, (90, 3))
        offs = rng.uniform(-0.35, 0.35, (90, 3, 3))
        front = centers[:, None, :] + offs
        back = front[:, ::-1, :] + np.array([0.0, 0.015, 0.0])
        tris = np.concatenate([front, back], axis=0)

        # Include vertical, horizontal, tilted, near-horizon, and quadrant-seam receiver points.
        pts = np.vstack(
            [
                rng.uniform(-1.2, 1.2, (80, 3)),
                np.array(
                    [
                        [0.0, 0.0, 0.0],
                        [0.0, 0.25, 0.0],
                        [0.5, -0.1, 0.0],
                        [0.0, -0.1, 0.5],
                        [2e4, 0.0, 0.0],  # triggers !orig_ok_f32 fallback
                    ],
                    dtype=np.float64,
                ),
            ]
        )
        nrm_rand = rng.normal(size=(80, 3))
        nrm_rand /= np.linalg.norm(nrm_rand, axis=1, keepdims=True)
        nrm_special = np.array(
            [
                [1.0, 0.0, 0.0],
                [-1.0, 0.0, 0.0],
                [0.0, 0.0, 1.0],
                [0.0, 1.0, 0.0],
                [0.0, 0.02, -0.9998],
            ],
            dtype=np.float64,
        )
        nrm = np.vstack([nrm_rand, nrm_special])

        for n_rays in (64, 256, 300):
            sky_avx2 = f2d_vert.body_sky(pts, nrm, tris, rays=n_rays)
            with _no_accel():
                sky_py = f2d_vert.body_sky(pts, nrm, tris, rays=n_rays)
            self.assertEqual(sky_avx2, sky_py, f"body_sky mismatch for rays={n_rays}")

        # Union BVH parity (base + extra split across quadrants).
        hemi = f2d_vert._body_hemisphere(256)
        eps = f2d_vert.BODY_SKY_EPS
        with (
            _accel.body_sky_bvh_create(tris[:90]) as b_base,
            _accel.body_sky_bvh_create(tris[90:]) as b_extra,
        ):
            union_avx2 = _accel.body_sky_bvh_query_union(b_base, b_extra, pts, nrm, hemi, eps)
        with _no_accel():
            union_py = np.asarray(f2d_vert.body_sky(pts, nrm, tris, rays=256), dtype=np.float64)
        self.assertTrue(np.array_equal(union_avx2, union_py))

        # Verify SSE2 fallback (DSFF_ACCEL_NO_AVX2=1) matches AVX2 & Python bit-for-bit.
        code = (
            "import hashlib, numpy as np\n"
            "from dsfforza import _accel\n"
            "from dsfforza.convert.forza2dsf import vertices as v\n"
            "rng = np.random.default_rng(4101)\n"
            "centers = rng.uniform(-1.5, 1.5, (90, 3))\n"
            "offs = rng.uniform(-0.35, 0.35, (90, 3, 3))\n"
            "front = centers[:, None, :] + offs\n"
            "back = front[:, ::-1, :] + np.array([0.0, 0.015, 0.0])\n"
            "tris = np.concatenate([front, back], axis=0)\n"
            "pts = np.vstack([rng.uniform(-1.2, 1.2, (80, 3)), np.array([[0,0,0],[0,0.25,0],[0.5,-0.1,0],[0,-0.1,0.5],[2e4,0,0]], dtype=np.float64)])\n"
            "nr = rng.normal(size=(80, 3)); nr /= np.linalg.norm(nr, axis=1, keepdims=True)\n"
            "nrm = np.vstack([nr, np.array([[1,0,0],[-1,0,0],[0,0,1],[0,1,0],[0,0.02,-0.9998]], dtype=np.float64)])\n"
            "s256 = np.asarray(v.body_sky(pts, nrm, tris, rays=256), dtype=np.float64)\n"
            "s300 = np.asarray(v.body_sky(pts, nrm, tris, rays=300), dtype=np.float64)\n"
            "with _accel.body_sky_bvh_create(tris[:90]) as b0, _accel.body_sky_bvh_create(tris[90:]) as b1:\n"
            "    su = _accel.body_sky_bvh_query_union(b0, b1, pts, nrm, v._body_hemisphere(256), v.BODY_SKY_EPS)\n"
            "print(hashlib.sha256(s256.tobytes() + s300.tobytes() + su.tobytes()).hexdigest())\n"
        )
        want = hashlib.sha256(
            np.asarray(f2d_vert.body_sky(pts, nrm, tris, rays=256), dtype=np.float64).tobytes()
            + np.asarray(f2d_vert.body_sky(pts, nrm, tris, rays=300), dtype=np.float64).tobytes()
            + union_avx2.tobytes()
        ).hexdigest()
        env = dict(os.environ)
        env["DSFF_ACCEL_NO_AVX2"] = "1"
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), want)
        _ = f2d_wheels  # keep import check clean

    def test_wheel_turn_bvh_hi_y_and_sse2_filter_parity(self):
        """TurnBvh (n >= 32) GapList + 4D SAH + SSE2 rotated-arc cull match exact reference bit-for-bit."""
        from dsfforza.convert.forza2dsf import wheels as f2d_wheels

        rng = np.random.default_rng(4102)
        # 260 body arch triangles spanning below hub (y < -0.2), around hub, and above hub (y > 0.1).
        centers = np.column_stack(
            [
                rng.uniform(-0.3, 0.8, 260),
                np.concatenate([rng.uniform(-0.6, -0.15, 110), rng.uniform(-0.15, 0.65, 150)]),
                rng.uniform(-0.6, 0.6, 260),
            ]
        )
        body = centers[:, None, :] + rng.uniform(-0.12, 0.12, (260, 3, 3))
        # Add a triangle right on the grazing boundary and a huge-coordinate triangle.
        body[0] = [[0.1, 0.15, -0.3], [0.4, 0.15, 0.3], [0.25, 0.35, 0.0]]
        body[1] = [[1e7, 1e7, 0.0], [1e7 + 1.0, 1e7, 0.0], [1e7, 1e7 + 1.0, 1.0]]
        # Multi-triangle full-cover ring around a ray at (0.05, 0.15, 0.02) so GapList reaches n_gaps == 0
        # only via union of multiple partial triangles (never a single full-cover triangle).
        for j in range(12):
            a0 = -0.5 * np.pi + j * (np.pi / 12.0) - 0.05
            a1 = -0.5 * np.pi + (j + 1) * (np.pi / 12.0) + 0.05
            r = 0.25
            body[2 + j] = [
                [0.02, r * np.cos(a0), r * np.sin(a0)],
                [0.45, r * np.cos(a0), r * np.sin(a0)],
                [0.24, r * np.cos(a1), r * np.sin(a1)],
            ]

        # Rays covering y >= 0, y < 0, dx == 0, dx > 0, dx < 0, z == 0, and huge ray_mag fallback.
        rays = rng.uniform(-0.35, 0.35, (180, 5))
        rays[:, 4] = np.abs(rays[:, 4]) + 0.05  # dy > 0 as in _shade_escapes
        rays[0] = [0.0, 0.2, 0.0, 0.0, 1.0]
        rays[1] = [0.0, -0.2, 0.1, 0.0, 1.0]
        rays[2] = [0.05, 0.15, 0.02, 0.3, 0.9]
        rays[3] = [0.05, -0.15, -0.02, -0.3, 0.9]
        rays[4] = [2e4, 0.1, 0.1, 0.5, 0.5]  # triggers !(ray_mag < 1e4) fallback

        bounds, faces = f2d_wheels._arch_tree(body)
        got = f2d_wheels._blocked_turn(rays, (bounds, faces))
        with _no_accel():
            want = f2d_wheels._blocked_turn(rays, (bounds, faces))
        # NumPy 2.x SIMD arctan on Linux may differ by 1 ULP (~1.1e-16) from scalar std::atan.
        np.testing.assert_allclose(got, want, atol=1e-14, rtol=0.0)

        # Exact bit-for-bit C++ parity: TurnBvh (n=36) vs linear visit_turn (n=18 + 18 disjoint halves? No,
        # pad with 20 far-away degenerate/unhit triangles at x=-100 so n >= 32 uses TurnBvh while n=20 uses visit_turn!).
        body_20 = body[2:22].copy()
        far = np.zeros((20, 3, 3), dtype=np.float64)
        far[:, :, 0] = -100.0
        far[:, 1, 1] = 0.01
        far[:, 2, 2] = 0.01
        body_40 = np.concatenate([body_20, far], axis=0)
        b20, f20 = f2d_wheels._arch_tree(body_20)
        b40, f40 = f2d_wheels._arch_tree(body_40)
        got_linear = f2d_wheels._blocked_turn(rays[:60], (b20, f20))
        got_bvh = f2d_wheels._blocked_turn(rays[:60], (b40, f40))
        self.assertTrue(np.array_equal(got_bvh, got_linear))

        # GapList >64 disjoint-slit overflow fallback parity (72 thin radial strips across [-pi/2, +pi/2]).
        strips = np.zeros((72, 3, 3), dtype=np.float64)
        for j in range(72):
            ang = -0.48 * np.pi + j * (0.96 * np.pi / 72.0)
            da = 0.004
            r = 0.30
            strips[j] = [
                [0.05, r * np.cos(ang), r * np.sin(ang)],
                [0.40, r * np.cos(ang), r * np.sin(ang)],
                [0.22, r * np.cos(ang + da), r * np.sin(ang + da)],
            ]
        bs, fs = f2d_wheels._arch_tree(strips)
        slit_rays = np.array([[0.10, 0.25, 0.0, 0.2, 0.9], [0.10, 0.30, 0.0, 0.0, 1.0]], dtype=np.float64)
        got_slit = f2d_wheels._blocked_turn(slit_rays, (bs, fs))
        with _no_accel():
            want_slit = f2d_wheels._blocked_turn(slit_rays, (bs, fs))
        np.testing.assert_allclose(got_slit, want_slit, atol=1e-14, rtol=0.0)

        # Full wheel_sky end-to-end with n >= 32 arch triangles (triggers TurnBvh cache + traversal).
        pts = rng.uniform(-0.22, 0.22, (160, 3))
        normals = rng.normal(size=pts.shape)
        wheel_tris = pts[:60].reshape(-1, 3, 3)
        sky_acc = f2d_wheels.wheel_sky(pts, normals, wheel_tris, arches=(body,))
        with _no_accel():
            sky_py = f2d_wheels.wheel_sky(pts, normals, wheel_tris, arches=(body,))
        self.assertEqual(sky_acc, sky_py)

        # Synthetic shifted plane point (violates A == tri[21..23]): recover_tri_yz must fall back to [-1e30, +1e30].
        bad_faces = faces.copy()
        bad_faces[:, 3, 3:] += 5.0  # shift plane reference point away from vertex A without changing c0..c2
        got_bad = f2d_wheels._blocked_turn(rays[:40], (bounds, bad_faces))
        with _no_accel():
            want_bad = f2d_wheels._blocked_turn(rays[:40], (bounds, bad_faces))
        np.testing.assert_allclose(got_bad, want_bad, atol=1e-14, rtol=0.0)


if __name__ == "__main__":
    unittest.main()
