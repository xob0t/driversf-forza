"""Bit-exact parity tests for Track 1 native kernels (body_sky, calipers, wheels, trim_art, visibility)."""

from __future__ import annotations

import os
import unittest
from contextlib import contextmanager

import numpy as np

from dsfforza import _accel
from dsfforza.convert.forza2dsf import vertices
from dsfforza.formats import carbin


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


class Track1AccelParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if _accel.load() is None:
            raise unittest.SkipTest("dsff_accel native library not available")

    def test_dedup_pos_nrm_parity(self):
        rng = np.random.default_rng(1001)
        base_p = rng.uniform(-2.0, 2.0, (40, 3))
        base_n = rng.uniform(-1.0, 1.0, (40, 3))
        # Include exact zeros, -0.0 vs +0.0, and repeated rows.
        base_p[0] = [0.0, -0.0, 1.0]
        base_n[0] = [-0.0, 1.0, 0.0]
        idx = rng.integers(0, 40, 250)
        pts = base_p[idx].copy()
        nrm = base_n[idx].copy()
        pts[1] = [-0.0, 0.0, 1.0]
        nrm[1] = [0.0, 1.0, -0.0]
        pts[2] = [0.0, -0.0, 1.0]
        nrm[2] = [-0.0, 1.0, 0.0]

        up_a, un_a, inv_a = vertices._dedup_pos_nrm(pts, nrm)
        with _no_accel():
            up_p, un_p, inv_p = vertices._dedup_pos_nrm(pts, nrm)
        self.assertEqual(len(up_a), len(up_p))
        # Exact reconstruction of canonicalized rows (order of unique rows may differ).
        self.assertTrue(np.array_equal(up_a[inv_a] + 0.0, pts + 0.0))
        self.assertTrue(np.array_equal(un_a[inv_a] + 0.0, nrm + 0.0))
        self.assertTrue(np.array_equal(up_a[inv_a] + 0.0, up_p[inv_p] + 0.0))
        self.assertTrue(np.array_equal(un_a[inv_a] + 0.0, un_p[inv_p] + 0.0))

        # Empty input
        ep, en, einv = vertices._dedup_pos_nrm(np.empty((0, 3)), np.empty((0, 3)))
        self.assertEqual((len(ep), len(en), len(einv)), (0, 0, 0))

    def test_body_sky_bvh_union_and_edge_cases_parity(self):
        rng = np.random.default_rng(1002)
        # Double-sided shells + thin grazing triangles + far/large-coord cases.
        centers = rng.uniform(-1.5, 1.5, (220, 3))
        base_tris = centers[:, None, :] + rng.uniform(-0.25, 0.25, (220, 3, 3))
        # Add explicit front+back solid slab above origin and a back-before-front pair.
        slab = np.array(
            [
                [[-0.5, 0.5, -0.5], [0.5, 0.5, -0.5], [0.0, 0.5, 0.5]],  # back from below or front
                [[-0.5, 0.55, -0.5], [0.0, 0.55, 0.5], [0.5, 0.55, -0.5]],  # opposite winding
            ],
            dtype=np.float64,
        )
        base_tris = np.concatenate((base_tris, slab), axis=0)
        extra_tris = rng.uniform(-0.8, 0.8, (35, 3, 3))

        pts = rng.uniform(-1.4, 1.4, (180, 3))
        pts[0] = [0.0, 0.0, 0.0]
        pts[1] = [2e4, 0.0, 0.0]  # > 1e4 triggers exact double fallback
        nrm = rng.uniform(-1.0, 1.0, (180, 3))
        nrm[0] = [0.0, 1.0, 0.0]
        nrm[2] = [0.0, 0.0, 0.0]  # zero normal
        hemi = vertices._body_hemisphere(32)

        bvh_base = _accel.body_sky_bvh_create(base_tris)
        bvh_extra = _accel.body_sky_bvh_create(extra_tris)
        self.assertIsNotNone(bvh_base)
        self.assertIsNotNone(bvh_extra)
        try:
            union_res = _accel.body_sky_bvh_query_union(bvh_base, bvh_extra, pts, nrm, hemi, vertices.BODY_SKY_EPS)
            self.assertIsNotNone(union_res)
            # Single-thread vs multi-thread on combined BVH
            all_tris = np.concatenate((base_tris, extra_tris), axis=0)
            bvh_all = _accel.body_sky_bvh_create(all_tris)
            try:
                all_1 = _accel.body_sky_bvh_query(bvh_all, pts, nrm, hemi, vertices.BODY_SKY_EPS, threads=1)
                all_4 = _accel.body_sky_bvh_query(bvh_all, pts, nrm, hemi, vertices.BODY_SKY_EPS, threads=4)
            finally:
                bvh_all.close()
        finally:
            bvh_base.close()
            bvh_extra.close()

        with _no_accel():
            py_res = vertices._body_sky_py(pts, nrm, all_tris, hemi, vertices.BODY_SKY_EPS)

        self.assertTrue(np.array_equal(union_res, py_res))
        self.assertTrue(np.array_equal(all_1, py_res))
        self.assertTrue(np.array_equal(all_4, py_res))

    def test_body_skies_refine_union_parity(self):
        rng = np.random.default_rng(1003)
        base_tris = rng.uniform(-1.2, 1.2, (160, 3, 3))
        extra_tris = rng.uniform(-0.5, 0.6, (24, 3, 3))
        extra_tris[:, :, 1] += 0.4

        def _sec(name, tris):
            verts = [
                carbin.Vertex(tuple(p.tolist()), (0.0, 0.0), (0.0, 0.0), tuple(n.tolist()))
                for p, n in zip(tris.reshape(-1, 3), rng.uniform(-1.0, 1.0, (len(tris) * 3, 3)), strict=True)
            ]
            sub = carbin.SubSection(
                material="body_paint",
                lod=0,
                index_type=4,
                uv_transform=(0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0),
                indices=list(range(len(verts))),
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

        sb = _sec("base", base_tris)
        se = _sec("extra", extra_tris)
        vertices._body_sky_cache.clear()
        base_sky = vertices.body_skies([sb], 0, occluders=[sb])
        ref_sky = vertices.body_skies_refine([sb], 0, base_sky=base_sky, base_occluders=[sb], extra_occluders=[se])
        vertices._body_sky_cache.clear()
        with _no_accel():
            py_sky = vertices.body_skies([sb], 0, occluders=[sb, se])
        self.assertTrue(np.array_equal(ref_sky[id(sb.lod0_vertices)], py_sky[id(sb.lod0_vertices)]))

    def test_ray_hits_bvh_transformed_parity(self):
        rng = np.random.default_rng(1004)
        body_tris = rng.uniform(-1.5, 1.5, (250, 3, 3))
        orig = rng.uniform(-0.4, 0.4, (300, 3))
        dirs = rng.uniform(-1.0, 1.0, (300, 3))
        dirs /= np.maximum(np.linalg.norm(dirs, axis=1, keepdims=True), 1e-12)
        hub = (0.75, -0.25, 1.15)

        bvh_body = _accel.body_sky_bvh_create(body_tris)
        self.assertIsNotNone(bvh_body)
        try:
            for side in (1.0, -1.0):
                hub_tris = (body_tris - np.array(hub)) * np.array((side, 1.0, side))
                bvh_hub = _accel.body_sky_bvh_create(hub_tris)
                try:
                    for two_sided in (False, True):
                        for comp_dot in (False, True):
                            for inc_max in (True, False):
                                for t_max in (None, 1.25, rng.uniform(0.2, 2.0, len(orig))):
                                    got = _accel.ray_hits_bvh_transformed(
                                        bvh_body,
                                        orig,
                                        dirs,
                                        hub,
                                        side,
                                        t_min=1e-6,
                                        t_max=t_max,
                                        two_sided=two_sided,
                                        compensated_dot=comp_dot,
                                        inclusive_max=inc_max,
                                    )
                                    ref = _accel.ray_hits_bvh(
                                        bvh_hub,
                                        orig,
                                        dirs,
                                        t_min=1e-6,
                                        t_max=t_max,
                                        two_sided=two_sided,
                                        compensated_dot=comp_dot,
                                        inclusive_max=inc_max,
                                    )
                                    self.assertIsNotNone(got)
                                    self.assertIsNotNone(ref)
                                    self.assertTrue(
                                        np.array_equal(got, ref),
                                        f"mismatch side={side} two_sided={two_sided} comp={comp_dot} inc={inc_max}",
                                    )
                finally:
                    bvh_hub.close()
        finally:
            bvh_body.close()

    def test_body_sky_degenerate_and_sliver_parity(self):
        rng = np.random.default_rng(1010)
        tris = rng.uniform(-1.0, 1.0, (120, 3, 3)).astype(np.float64)
        # Add zero-area degenerate triangles and ultra-thin slivers.
        degen = np.array(
            [
                [[0.0, 0.4, 0.0], [0.0, 0.4, 0.0], [0.2, 0.4, 0.0]],
                [[0.1, 0.5, 0.1], [0.2, 0.5, 0.1], [0.3, 0.5, 0.1]],
                [[-0.3, 0.3, 0.0], [0.3, 0.3, 0.0], [0.0, 0.3, 1e-7]],
            ],
            dtype=np.float64,
        )
        tris = np.concatenate((tris, degen), axis=0)
        pts = rng.uniform(-0.8, 0.8, (150, 3)).astype(np.float64)
        nrm = rng.uniform(-1.0, 1.0, (150, 3)).astype(np.float64)
        hemi = vertices._body_hemisphere(32)
        bvh = _accel.body_sky_bvh_create(tris)
        self.assertIsNotNone(bvh)
        try:
            got = _accel.body_sky_bvh_query(bvh, pts, nrm, hemi, vertices.BODY_SKY_EPS, threads=1)
        finally:
            bvh.close()
        with _no_accel():
            ref = vertices._body_sky_py(pts, nrm, tris, hemi, vertices.BODY_SKY_EPS)
        self.assertTrue(np.array_equal(got, ref))


if __name__ == "__main__":
    unittest.main()
