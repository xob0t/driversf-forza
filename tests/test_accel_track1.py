"""Bit-exact parity tests for Track 1 native kernels (body_sky, calipers, wheels, trim_art, visibility)."""

from __future__ import annotations

import os
import unittest
from contextlib import contextmanager

import numpy as np

from dsfforza import _accel
from dsfforza.convert import trim_art
from dsfforza.convert.cockpit import visibility
from dsfforza.convert.forza2dsf import vertices, wheels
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

    def test_wheel_turn_bvh_and_rays_parity(self):
        rng = np.random.default_rng(1005)
        # Exercise both small and large triangle sets (SAH cx/cr/hi_x splits, dx==0, tiny dx, large coords).
        for n_tris in (40, 260):
            tris = rng.uniform(-0.8, 0.8, (n_tris, 3, 3)).astype(np.float64)
            # Push half of triangles inboard (hi_x < -0.15) like real car bodies.
            tris[: n_tris // 2, :, 0] -= 0.7
            tree = wheels._arch_tree(tris)
            bounds, faces = tree

            rays = np.column_stack(
                (
                    rng.uniform(-0.2, 0.2, 160),
                    rng.uniform(-0.35, 0.35, 160),
                    rng.uniform(-0.35, 0.35, 160),
                    rng.uniform(0.0, 1.0, 160),
                    rng.uniform(0.05, 1.0, 160),
                )
            )
            rays[0, 3] = 0.0  # exact dx == 0
            rays[1, 3] = 1e-4  # nearly radial
            rays[2, 0] = 2e4  # > 1e4 exact fallback

            bvh = _accel.wheel_turn_bvh_create(bounds, faces)
            self.assertIsNotNone(bvh)
            try:
                got_bvh = bvh.query(rays)
            finally:
                bvh.close()
            got_direct = _accel.wheel_turn(rays, bounds, faces)
            with _no_accel():
                ref_py = wheels._blocked_turn(rays, tree)
            self.assertTrue(np.array_equal(got_bvh, ref_py), f"WheelTurnBvh mismatch n={n_tris}")
            self.assertTrue(np.array_equal(got_direct, ref_py), f"wheel_turn mismatch n={n_tris}")

        # Wheel rays voxelizer + 4x4x4 brick marcher parity
        w_tris = rng.uniform(-0.32, 0.32, (140, 3, 3)).astype(np.float64)
        w_pts = rng.uniform(-0.30, 0.30, (90, 3)).astype(np.float64)
        w_nrm = rng.uniform(-1.0, 1.0, (90, 3)).astype(np.float64)
        w_nrm /= np.maximum(np.linalg.norm(w_nrm, axis=1, keepdims=True), 1e-12)
        hemi = wheels._hemisphere(wheels.WHEEL_AO_RAYS)
        got_rays = _accel.wheel_rays(
            w_pts, w_nrm, w_tris, hemi, wheels.WHEEL_AO_VOXEL, wheels.WHEEL_AO_SKIP, wheels.WHEEL_AO_BLOCK, 1.0
        )
        ref_rays = wheels._wheel_rays_py(w_pts, w_nrm, w_tris, wheels.WHEEL_AO_VOXEL, 1.0)
        self.assertTrue(np.array_equal(got_rays, ref_rays))

    def test_trim_art_per_view_hiz_and_extra_parity(self):
        rng = np.random.default_rng(1006)
        # >= 256 occluders exercises the per-view 64-bin front-to-back Hi-Z path.
        centers = rng.uniform(-1.0, 1.0, (320, 3))
        occ = centers[:, None, :] + rng.uniform(-0.18, 0.18, (320, 3, 3))
        # Add some tiny sub-pixel triangles too.
        tiny = centers[:30, None, :] + rng.uniform(-0.002, 0.002, (30, 3, 3))
        occ = np.concatenate((occ, tiny), axis=0)
        cand = rng.uniform(-0.9, 0.9, (90, 3, 3))
        extra_in = rng.uniform(-0.4, 0.4, (24, 3, 3))
        extra_out = rng.uniform(-1.5, 1.5, (18, 3, 3))

        for name, extra in (("none", None), ("inside", extra_in), ("outside", extra_out)):
            trim_art._OCCLUDER_CACHE.clear()
            got = trim_art.seen_from_outside(occ, cand, extra_occluders=extra)
            trim_art._OCCLUDER_CACHE.clear()
            with _no_accel():
                ref = trim_art.seen_from_outside(occ, cand, extra_occluders=extra)
            self.assertTrue(np.array_equal(got, ref), f"trim_art parity mismatch for extra={name}")

        # Pre-populated depth buffer passed into trim_fill_views (mixed finite and +inf tiles).
        ordered = trim_art._ordered_views()[:4]
        axis_vecs, view_axes = trim_art._unique_signed_axes(ordered)
        inv_px = 1.0 / trim_art.VIEW_PIXEL
        w, h = 48, 48
        buf_a = [np.full(w * h, np.inf, dtype=np.float64) for _ in ordered]
        buf_p = [np.full(w * h, np.inf, dtype=np.float64) for _ in ordered]
        for b_a, b_p in zip(buf_a, buf_p, strict=True):
            b_a[: w * 12] = -0.2
            b_p[: w * 12] = -0.2
        specs_a = [
            (buf_a[i], -1.2, 1.2, -1.2, 1.2, w, h, di, sd, ri, sr, ui, su)
            for i, ((di, sd), (ri, sr), (ui, su)) in enumerate(view_axes)
        ]
        ok = _accel.trim_fill_views(occ, trim_art.VIEW_PIXEL * 0.7, inv_px, axis_vecs, specs_a)
        self.assertTrue(ok)
        pts = trim_art._surface_points(occ, trim_art.VIEW_PIXEL * 0.7)
        pcols = (pts[:, 0], pts[:, 1], pts[:, 2])
        for i, ((di, sd), (ri, sr), (ui, su)) in enumerate(view_axes):
            rx = trim_art._project_axis(pts, pcols, axis_vecs[ri])
            uy = trim_art._project_axis(pts, pcols, axis_vecs[ui])
            dz = trim_art._project_axis(pts, pcols, axis_vecs[di])
            ix = np.clip(((sr * rx + 1.2) * inv_px).astype(np.int32), 0, w - 1)
            iy = np.clip(((su * uy + 1.2) * inv_px).astype(np.int32), 0, h - 1)
            np.minimum.at(buf_p[i], iy * np.int32(w) + ix, -sd * dz)
            self.assertTrue(np.array_equal(buf_a[i], buf_p[i]), f"pre-populated trim_fill_views mismatch view {i}")

    def test_visible_triangles_eyes_front_to_back_and_ties_parity(self):
        rng = np.random.default_rng(1007)
        # Mix near/mid/far triangles, near-plane clips, glass, tiny triangles, and exact coplanar depth ties.
        centers = rng.uniform(-1.5, 1.5, (380, 3))
        tris = centers[:, None, :] + rng.uniform(-0.25, 0.25, (380, 3, 3))
        # Exact coplanar duplicates to verify tri_idx tie-breaking under front-to-back bucket sort.
        coplanar = np.array(
            [
                [[-0.3, -0.3, 0.6], [0.3, -0.3, 0.6], [0.0, 0.3, 0.6]],
                [[-0.3, -0.3, 0.6], [0.3, -0.3, 0.6], [0.0, 0.3, 0.6]],
            ],
            dtype=np.float64,
        )
        # Tiny sub-pixel triangle just in front of coplanar wall to test tiny_slack.
        tiny = np.array([[[-0.001, -0.001, 0.59], [0.001, -0.001, 0.59], [0.0, 0.001, 0.59]]], dtype=np.float64)
        # Near-plane clipping triangle.
        clipped = np.array([[[-0.4, -0.4, -0.1], [0.4, -0.4, 0.3], [0.0, 0.4, 0.2]]], dtype=np.float64)
        tris = np.concatenate((tris, coplanar, tiny, clipped), axis=0)
        glass = rng.random(len(tris)) < 0.08
        glass[-4:] = False
        eyes = [
            (0.0, 0.0, 0.0),
            (0.15, 0.05, -0.05),
            (-0.1, 0.1, 0.1),
            (0.05, -0.08, 0.12),
        ]
        # Build carbin.Section with opaque + glass subsections to test full visible_triangles() pipeline.
        verts = [carbin.Vertex(tuple(p.tolist()), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in tris.reshape(-1, 3)]
        opaque_idx = [int(i * 3 + k) for i in range(len(tris)) if not glass[i] for k in range(3)]
        glass_idx = [int(i * 3 + k) for i in range(len(tris)) if glass[i] for k in range(3)]
        subs = [
            carbin.SubSection(
                material="interior_dash",
                lod=0,
                index_type=4,
                uv_transform=(0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0),
                indices=opaque_idx,
            ),
            carbin.SubSection(
                material="glass",
                lod=0,
                index_type=4,
                uv_transform=(0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0),
                indices=glass_idx,
            ),
        ]
        sec = carbin.Section(
            name="cockpit",
            offset=(0.0, 0.0, 0.0),
            target_min=(-2.0, -2.0, -2.0),
            target_max=(2.0, 2.0, 2.0),
            lod_vertices=verts,
            lod0_vertices=verts,
            subsections=subs,
        )
        got = visibility.visible_triangles([sec], eyes, resolution=64)
        with _no_accel():
            ref = visibility.visible_triangles([sec], eyes, resolution=64)
        self.assertEqual(got, ref)

        # Also test _accel.visible_triangles_eyes directly against per-eye fallback.
        seen_eyes = glass.copy()
        ok = _accel.visible_triangles_eyes(tris, glass, eyes, 64, visibility.NEAR_PLANE, 0.25**2, 0.03, seen_eyes)
        self.assertTrue(ok)
        seen_per = glass.copy()
        for eye in eyes:
            rx = np.ascontiguousarray(tris[..., 0] - eye[0])
            ry = np.ascontiguousarray(tris[..., 1] - eye[1])
            rz = np.ascontiguousarray(tris[..., 2] - eye[2])
            seen_per[(rx * rx + ry * ry + rz * rz).min(axis=1) < 0.25**2] = True
            self.assertTrue(_accel.visible_triangles_eye(rx, ry, rz, glass, 64, visibility.NEAR_PLANE, 0.03, seen_per))
        self.assertTrue(np.array_equal(seen_eyes, seen_per))

    def test_trim_fill_views_sparse_neginf_and_classify_charts_parity(self):
        rng = np.random.default_rng(1008)
        centers = rng.uniform(-1.0, 1.0, (420, 3))
        occ = centers[:, None, :] + rng.uniform(-0.22, 0.22, (420, 3, 3))
        ordered = trim_art._ordered_views()[:6]
        axis_vecs, view_axes = trim_art._unique_signed_axes(ordered)
        inv_px = 1.0 / trim_art.VIEW_PIXEL
        w, h = 64, 64
        need = np.zeros((h, w), dtype=bool)
        need[8:14, 10:18] = True
        need[44:48, 36:42] = True
        need_flat = need.ravel()

        bufs_a = []
        bufs_full = []
        bufs_p = []
        for _ in ordered:
            ba = np.full(w * h, -np.inf, dtype=np.float64)
            ba[need_flat] = np.inf
            bufs_a.append(ba)
            bufs_full.append(np.full(w * h, np.inf, dtype=np.float64))
            bufs_p.append(ba.copy())
        specs = [
            (bufs_a[i], -1.3, 1.3, -1.3, 1.3, w, h, di, sd, ri, sr, ui, su)
            for i, ((di, sd), (ri, sr), (ui, su)) in enumerate(view_axes)
        ]
        specs_full = [
            (bufs_full[i], -1.3, 1.3, -1.3, 1.3, w, h, di, sd, ri, sr, ui, su)
            for i, ((di, sd), (ri, sr), (ui, su)) in enumerate(view_axes)
        ]
        self.assertTrue(_accel.trim_fill_views(occ, trim_art.VIEW_PIXEL * 0.7, inv_px, axis_vecs, specs))
        self.assertTrue(_accel.trim_fill_views(occ, trim_art.VIEW_PIXEL * 0.7, inv_px, axis_vecs, specs_full))
        pts = trim_art._surface_points(occ, trim_art.VIEW_PIXEL * 0.7)

        def _dot_non_fma(p, v):
            return (p[:, 0] * v[0] + p[:, 1] * v[1]) + p[:, 2] * v[2]

        for i, ((di, sd), (ri, sr), (ui, su)) in enumerate(view_axes):
            self.assertTrue(np.array_equal(bufs_a[i][need_flat], bufs_full[i][need_flat]), f"sparse vs full view {i}")
            self.assertTrue(np.all(bufs_a[i][~need_flat] == -np.inf), f"sparse -inf clobbered view {i}")
            rx = _dot_non_fma(pts, axis_vecs[ri])
            uy = _dot_non_fma(pts, axis_vecs[ui])
            dz = _dot_non_fma(pts, axis_vecs[di])
            ix = np.clip(((sr * rx + 1.3) * inv_px).astype(np.int32), 0, w - 1)
            iy = np.clip(((su * uy + 1.3) * inv_px).astype(np.int32), 0, h - 1)
            np.minimum.at(bufs_p[i], iy * np.int32(w) + ix, -sd * dz)
            self.assertTrue(np.array_equal(bufs_a[i], bufs_p[i]), f"sparse -inf view {i} mismatch")

        # classify_charts integer reduceat path vs direct classify_texels reference.
        every = rng.integers(0, 256, (180, 4), dtype=np.int16)
        every[10:25, 3] = 200  # opaque
        every[25:40, 3] = 40  # transparent
        offsets = np.array([0, 10, 25, 40, 65, 95, 130, 180], dtype=np.int64)
        charts = [[0, 1, 2], [3, 4], [5, 6]]
        for flat in (False, True):
            for glossy in (False, True):
                got = trim_art.classify_charts(charts, every, offsets, 0.8, flat=flat, glossy=glossy)
                self.assertEqual(len(got), len(offsets) - 1)
                # Verify each opaque chart matches direct classify_texels on concatenated samples.
                lut = trim_art.fm.scale_texels(np.arange(256), float(trim_art.fm.scale_key(0.8)))
                for chart in charts:
                    keep = []
                    for k in chart:
                        sl = every[offsets[k] : offsets[k + 1]]
                        if len(sl) and int((sl[:, 3] >= trim_art.ALPHA_OPAQUE).sum()) >= trim_art.ART_MIN_OPAQUE * len(
                            sl
                        ):
                            keep.append(k)
                    if not keep:
                        for k in chart:
                            self.assertIsNone(got[k])
                        continue
                    rgb = np.concatenate(
                        [
                            lut[
                                every[offsets[k] : offsets[k + 1]][
                                    every[offsets[k] : offsets[k + 1], 3] >= trim_art.ALPHA_OPAQUE, :3
                                ]
                            ]
                            for k in keep
                        ]
                    )
                    kind, cell = trim_art.classify_texels(rgb, flat=flat)
                    if kind is None and glossy:
                        kind = trim_art.GLOSS
                    want = None if kind is None else (kind, cell)
                    for k in keep:
                        self.assertEqual(got[k], want)

    def test_wheel_turn_hi_y_and_min_x_parity(self):
        rng = np.random.default_rng(1009)
        # Span triangles across negative y (below axle) and positive y (arch above axle), plus x slabs.
        tris = rng.uniform(-0.9, 0.9, (320, 3, 3)).astype(np.float64)
        tris[:100, :, 1] -= 0.7  # strictly below axle
        tris[100:200, :, 1] += 0.5  # upper wheel arch
        tree_full = wheels._arch_tree(tris)
        min_x = -0.15
        tris_filt = tris[tris[:, :, 0].max(1) >= min_x]
        tree_filt = wheels._arch_tree(tris_filt)

        rays = np.column_stack(
            (
                rng.uniform(-0.14, 0.22, 220),
                rng.uniform(-0.35, 0.35, 220),
                rng.uniform(-0.35, 0.35, 220),
                rng.uniform(0.0, 1.0, 220),
                rng.uniform(0.05, 1.0, 220),
            )
        )
        rays[0] = [0.0, 0.30, 0.0, 0.2, 0.98]  # y > 0, z == 0 -> py_min == 0
        rays[1] = [0.0, -0.20, 0.15, 0.1, 0.99]  # y < 0 -> py_min == -hypot(y, z)

        bvh_full = _accel.wheel_turn_bvh_create(*tree_full)
        bvh_filt = _accel.wheel_turn_bvh_create(*tree_filt)
        self.assertIsNotNone(bvh_full)
        self.assertIsNotNone(bvh_filt)
        try:
            got_full = bvh_full.query(rays)
            got_filt = bvh_filt.query(rays)
        finally:
            bvh_full.close()
            bvh_filt.close()
        with _no_accel():
            ref_py = wheels._blocked_turn(rays, tree_full)
        self.assertTrue(np.array_equal(got_full, ref_py))
        self.assertTrue(np.array_equal(got_filt, ref_py))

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

    def test_visible_triangles_eyes_already_seen_unseen_cull_parity(self):
        rng = np.random.default_rng(1011)
        # Inner shell (close to eyes -> seen on eye 0) + far occluded shell + few unseen triangles on one face.
        inner = rng.uniform(-0.8, 0.8, (220, 3))[:, None, :] + rng.uniform(-0.2, 0.2, (220, 3, 3))
        outer = rng.uniform(-1.8, 1.8, (260, 3))[:, None, :] + rng.uniform(-0.3, 0.3, (260, 3, 3))
        tris = np.concatenate((inner, outer), axis=0)
        glass = np.zeros(len(tris), dtype=bool)
        eyes = [
            (0.0, 0.0, 0.0),
            (0.08, 0.02, -0.04),
            (-0.08, -0.03, 0.06),
            (0.04, 0.06, 0.08),
            (-0.05, 0.04, -0.07),
            (0.0, -0.05, 0.0),
        ]
        seen_a = glass.copy()
        self.assertTrue(
            _accel.visible_triangles_eyes(tris, glass, eyes, 64, visibility.NEAR_PLANE, 0.12**2, 0.03, seen_a)
        )
        verts = [carbin.Vertex(tuple(p.tolist()), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in tris.reshape(-1, 3)]
        sub = carbin.SubSection(
            material="interior_dash",
            lod=0,
            index_type=4,
            uv_transform=(0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0),
            indices=list(range(len(verts))),
        )
        sec = carbin.Section(
            name="cockpit",
            offset=(0.0, 0.0, 0.0),
            target_min=(-2.0, -2.0, -2.0),
            target_max=(2.0, 2.0, 2.0),
            lod_vertices=verts,
            lod0_vertices=verts,
            subsections=[sub],
        )
        got = visibility.visible_triangles([sec], eyes, resolution=64)
        with _no_accel():
            ref = visibility.visible_triangles([sec], eyes, resolution=64)
        self.assertEqual(got, ref)


if __name__ == "__main__":
    unittest.main()
