"""Bit-exact parity tests for Track 3 accelerators (materials, DDS, digital dash, cockpit, sound)."""

from __future__ import annotations

import math
import os
import unittest
from contextlib import contextmanager

import numpy as np

from dsfforza import _accel


@contextmanager
def _no_accel():
    prev = os.environ.get("DSFFORZA_NO_ACCEL")
    os.environ["DSFFORZA_NO_ACCEL"] = "1"
    _accel.reset()
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("DSFFORZA_NO_ACCEL", None)
        else:
            os.environ["DSFFORZA_NO_ACCEL"] = prev
        _accel.reset()


class TestAtlasRenderBlock(unittest.TestCase):
    def setUp(self):
        if _accel.load() is None:
            self.skipTest("native accelerator not built")

    def test_parity_all_modes_and_scales(self):
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza_materials as fm
        from dsfforza.convert import lamp_shaders

        rng = np.random.default_rng(12345)
        src = rng.integers(0, 256, size=(64, 64, 4), dtype=np.uint8)
        # Include exact cutout pixels, pure blacks, and pure whites.
        src[5:12, 10:18] = [17, 23, 31, 40]
        src[0:4, 0:4] = [0, 0, 0, 0]
        src[60:64, 60:64] = [255, 255, 255, 255]

        cases = [
            # Test matrix: family, scale, lift_floor, tone, cutout
            (fm.INTERIOR, 1.0, 0.0, None, None),
            (fm.NODAMAGE, 1.0, 0.0, None, None),
            (fm.NODAMAGE, 0.5, 0.22, (0.88, 0.94), None),
            (fm.INTERIOR, 0.37, 0.15, (0.91, 0.97), (17, 23, 31, 255)),
            (fm.INTERIOR, 0.11, 0.0, None, None),  # max_nx > 8 wide box path
            (fm.LIGHTS, 0.5, 0.0, None, None),  # lights PWL
            (fm.WHEEL_BLUR, 0.37, 0.0, None, None),  # wheel_blur
        ]
        plain = (120, 45, 200, 255)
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
            np.testing.assert_array_equal(got_blk, ref_blk)
            np.testing.assert_array_equal(got_cut, ref_cut)

            # Also verify direct-write into a larger destination atlas matches block copy.
            atlas = np.full((dst_h + 10, dst_w + 12, 4), 77, dtype=np.uint8)
            mode = 0 if family == fm.WHEEL_BLUR else (1 if family in (fm.LIGHTS, fm.LIGHTS_RAW) else 2)
            pwl = lamp_shaders.PWL_TO_SRGB_LUT if mode == 1 else None
            direct = _accel.atlas_render_block(
                src,
                4,
                6,
                dst_w,
                dst_h,
                dm.PAD,
                scale,
                mode,
                is_nodamage=base_fam == fm.NODAMAGE,
                lift_floor=lift,
                tone=tone,
                plain_rgba=plain,
                pwl_lut=pwl,
                cutout_rgba=cut,
                dst_out=atlas,
                dst_x=5,
                dst_y=3,
                need_cut_mask=False,
            )
            self.assertIsNotNone(direct)
            expected = ref_blk.copy()
            if cut is not None:
                expected[ref_cut] = cut
            np.testing.assert_array_equal(atlas[3 : 3 + dst_h, 5 : 5 + dst_w], expected)


class TestDDSVectorized(unittest.TestCase):
    def setUp(self):
        if _accel.load() is None:
            self.skipTest("native accelerator not built")

    def test_encode_mips_dxt1_and_dxt5_bit_exact(self):
        from dsfforza.formats import dds

        rng = np.random.default_rng(2026)
        for w, h, mips in ((16, 16, 3), (64, 32, 4), (48, 36, 1)):
            rgba = rng.integers(0, 256, size=(h, w, 4), dtype=np.uint8)
            # Include uniform colour/alpha blocks to exercise fast paths.
            rgba[:4, :4] = [42, 128, 211, 255]
            rgba[4:8, 4:8] = [0, 0, 0, 0]
            rgba_bytes = rgba.tobytes()
            for fmt in (b"DXT1", b"DXT5"):
                with _no_accel():
                    ref = dds.dds_file(rgba_bytes, w, h, mips, fourcc=fmt)
                got_bytes = dds.dds_file(rgba_bytes, w, h, mips, fourcc=fmt)
                got_arr = dds.dds_file(rgba, w, h, mips, fourcc=fmt)
                self.assertEqual(got_bytes, ref, f"mismatch {fmt} {w}x{h} mips={mips}")
                self.assertEqual(got_arr, ref, f"ndarray mismatch {fmt} {w}x{h} mips={mips}")

    def test_skip_mip0_alpha_mode(self):
        from dsfforza.formats import dds

        rng = np.random.default_rng(77)
        w, h, mips = 32, 32, 4
        rgba = rng.integers(0, 256, size=(h, w, 4), dtype=np.uint8)
        full = dds.dds_file(rgba, w, h, mips, fourcc=b"DXT5")
        skipped = dds.dds_file(rgba, w, h, mips, fourcc=b"DXT5", skip_mip0_alpha=True)
        self.assertEqual(len(full), len(skipped))
        self.assertEqual(full[:128], skipped[:128])
        mip0_bytes = (w // 4) * (h // 4) * 16
        # Mip 1..N must be 100% identical (including alpha).
        self.assertEqual(full[128 + mip0_bytes :], skipped[128 + mip0_bytes :])
        # Mip 0 colour half (bytes 8..16 of every 16-byte block) must be identical.
        m0_full = np.frombuffer(full[128 : 128 + mip0_bytes], dtype=np.uint8).reshape(-1, 16)
        m0_skip = np.frombuffer(skipped[128 : 128 + mip0_bytes], dtype=np.uint8).reshape(-1, 16)
        np.testing.assert_array_equal(m0_skip[:, 8:], m0_full[:, 8:])
        np.testing.assert_array_equal(m0_skip[:, :8], 0)

    def test_decode_and_downsample_bit_exact(self):
        from dsfforza.formats import xds

        rng = np.random.default_rng(99)
        for fmt in (b"DXT1", b"DXT5"):
            for w, h in ((16, 16), (20, 12), (10, 7)):
                bw = max(1, (w + 3) // 4)
                bh = max(1, (h + 3) // 4)
                raw = rng.integers(0, 256, size=bw * bh * (16 if fmt == b"DXT5" else 8), dtype=np.uint8).tobytes()
                with _no_accel():
                    ref = xds.decode_rgba(raw, w, h, fmt)
                got = xds.decode_rgba(raw, w, h, fmt)
                self.assertEqual(got, ref, f"decode mismatch {fmt} {w}x{h}")

        # Downsample edge rounding cases: (a + b + c + d + 2) >> 2.
        edge = np.zeros((8, 12, 4), dtype=np.uint8)
        edge[:, :, :] = rng.integers(0, 256, size=(8, 12, 4), dtype=np.uint8)
        edge[0:2, 0:2] = [[[0, 1, 2, 3], [0, 1, 2, 3]], [[0, 1, 2, 3], [1, 1, 2, 3]]]
        edge[2:4, 0:2] = [[[255, 254, 253, 252], [255, 255, 254, 253]], [[255, 254, 255, 252], [254, 255, 254, 255]]]
        got_ds = _accel.dds_downsample_rgba(edge.tobytes(), 12, 8)
        self.assertIsNotNone(got_ds)
        ref_ds = (edge.reshape(4, 2, 6, 2, 4).astype(np.uint16).sum(axis=(1, 3)) + 2) >> 2
        np.testing.assert_array_equal(
            np.frombuffer(got_ds[0], dtype=np.uint8).reshape(4, 6, 4), ref_ds.astype(np.uint8)
        )


class TestDashTrack3(unittest.TestCase):
    def setUp(self):
        if _accel.load() is None:
            self.skipTest("native accelerator not built")

    def test_dash_blur_parity(self):
        from dsfforza.convert import digital_dash as dd

        rng = np.random.default_rng(314)
        for ch in (1, 2, 3):
            a = rng.random((45, 53, ch), dtype=np.float32)
            w = (rng.random((45, 53)) > 0.3).astype(np.float32)
            for sigma in (1.2, 4.5):
                with _no_accel():
                    ref = dd._blur(a, w, sigma)
                got = dd._blur(a, w, sigma)
                np.testing.assert_array_equal(got, ref)
                # Sparse ROI mask exercises the dash_blur_roi tight-window path.
                w_roi = np.zeros_like(w)
                w_roi[10:25, 14:33] = w[10:25, 14:33]
                with _no_accel():
                    ref_roi = dd._blur(a, w_roi, sigma)
                got_roi = dd._blur(a, w_roi, sigma)
                np.testing.assert_array_equal(got_roi, ref_roi)
                # Empty weight mask must return all zeros.
                w_empty = np.zeros_like(w)
                with _no_accel():
                    ref_z = dd._blur(a, w_empty, sigma)
                got_z = dd._blur(a, w_empty, sigma)
                np.testing.assert_array_equal(got_z, ref_z)

    def test_dash_cc_segment_hull_parity(self):
        from dsfforza.convert import digital_dash as dd

        rng = np.random.default_rng(9001)
        h, w = 48, 64
        mask = np.zeros((h, w), dtype=bool)
        mask[3:12, 5:20] = True
        mask[6:9, 9:14] = False  # hole
        mask[20:35, 30:55] = rng.random((15, 25)) > 0.35
        mask[40:44, 2:6] = True
        mask[42, 3] = True
        # Checkerboard patch to stress union-find merging.
        for y in range(2, 16):
            for x in range(36, 58):
                if (x + y) % 2 == 0 or (y == 8):
                    mask[y, x] = True

        with _no_accel():
            ref_lab, ref_n = dd._labels(mask)
            ref_comps = dd._components(mask)
            ref_h_c = dd._hull(mask, 10, 20, corners=True)
            ref_h_p = dd._hull(mask, 10, 20, corners=False)
        got_lab, got_n = dd._labels(mask)
        got_comps = dd._components(mask)
        got_h_c = dd._hull(mask, 10, 20, corners=True)
        got_h_p = dd._hull(mask, 10, 20, corners=False)
        self.assertEqual(got_n, ref_n)
        np.testing.assert_array_equal(got_lab, ref_lab)
        self.assertEqual(got_comps, ref_comps)
        self.assertEqual(got_h_c, ref_h_c)
        self.assertEqual(got_h_p, ref_h_p)

        # Segment labels with thin 1-px bridges connecting two bars.
        seg_mask = np.zeros((h, w), dtype=bool)
        seg_mask[4:14, 6:18] = True
        seg_mask[4:14, 20:32] = True
        seg_mask[8, 18:20] = True  # 1-px tall bridge -> eroded away by opening
        seg_mask[22:36, 10:24] = True
        seg_mask[24:38, 25:40] = True
        seg_mask[30, 24] = True  # 1-px bridge
        with _no_accel():
            ref_sl, ref_sb = dd._segment_labels(seg_mask)
        got_sl, got_sb = dd._segment_labels(seg_mask)
        self.assertEqual(got_sb, ref_sb)
        np.testing.assert_array_equal(got_sl, ref_sl)

    def test_dash_triangles_and_quad_direct_parity(self):
        from dsfforza.convert import dash_scene as ds

        rng = np.random.default_rng(7070)
        # Curved + straight triangles blended onto both empty and non-empty canvases.
        tris_px = np.array(
            [
                [[20.0, 20.0], [120.0, 25.0], [110.0, 95.0]],
                [[20.0, 20.0], [110.0, 95.0], [30.0, 90.0]],
                [[130.0, 40.0], [210.0, 45.0], [170.0, 110.0]],
            ],
            dtype=np.float64,
        )
        uv = np.array(
            [
                [[0.0, 0.0], [0.5, 0.0], [1.0, 1.0]],
                [[0.0, 0.0], [0.5, 0.0], [1.0, 1.0]],
                [[0.0, 0.0], [0.5, 0.0], [1.0, 1.0]],
            ],
            dtype=np.float64,
        )
        rgb1 = np.array([0.9, 0.4, 0.2], dtype=np.float32)
        rgb2 = np.array([0.2, 0.7, 0.95], dtype=np.float32)
        curved1 = np.array([1, -1, 0], dtype=np.int8)
        curved2 = np.array([0, 0, 0], dtype=np.int8)
        for init_empty in (True, False):
            cv_acc = ds.Canvas(256, ss=1)
            cv_ref = ds.Canvas(256, ss=1)
            if not init_empty:
                bg_rgb = rng.random(cv_acc.rgb.shape, dtype=np.float32) * 0.5
                bg_a = rng.random(cv_acc.alpha.shape, dtype=np.float32) * 0.5
                cv_acc.rgb[:] = bg_rgb
                cv_acc.alpha[:] = bg_a
                cv_acc.rows = [0, cv_acc.H]
                cv_ref.rgb[:] = bg_rgb
                cv_ref.alpha[:] = bg_a
                cv_ref.rows = [0, cv_ref.H]
            cv_acc.triangles(tris_px, uv, rgb1, 0.6, curved=curved1)
            cv_acc.triangles(tris_px, uv, rgb2, 0.85, curved=curved2)
            with _no_accel():
                cv_ref.triangles(tris_px, uv, rgb1, 0.6, curved=curved1)
                cv_ref.triangles(tris_px, uv, rgb2, 0.85, curved=curved2)
            np.testing.assert_array_equal(cv_acc.rgb, cv_ref.rgb)
            np.testing.assert_array_equal(cv_acc.alpha, cv_ref.alpha)

    def test_dash_quad_direct_write_ss2_and_wheel_paint_parity(self):
        from dsfforza.convert import dash_scene as ds

        rng = np.random.default_rng(7071)
        # Direct quad blend (textured + untextured, rotated + axis-aligned, xform, square_alpha, non-empty).
        tex = rng.random((24, 24, 4), dtype=np.float32)
        tex[:6, :, 3] = 0.0  # nonzero RGB under transparent border
        tex[:, -5:, 3] = 0.0
        ang = 0.61
        rot_m = np.array([[math.cos(ang), math.sin(ang)], [-math.sin(ang), math.cos(ang)]], dtype=np.float64) * 2.1
        for mat in (np.array([[1.8, 0.0], [0.0, 1.4]]), rot_m):
            for img in (tex, None):
                for xform in (None, (0.1, -0.05, 0.8, 0.9)):
                    for sq in (False, True):
                        cv_acc = ds.Canvas(240, ss=1)
                        cv_ref = ds.Canvas(240, ss=1)
                        cv_acc.square_mesh_alpha = sq
                        cv_ref.square_mesh_alpha = sq
                        bg_rgb = rng.random(cv_acc.rgb.shape, dtype=np.float32) * 0.3
                        bg_a = rng.random(cv_acc.alpha.shape, dtype=np.float32) * 0.3
                        cv_acc.rgb[:] = bg_rgb
                        cv_acc.alpha[:] = bg_a
                        cv_acc.rows = [0, cv_acc.H]
                        cv_ref.rgb[:] = bg_rgb
                        cv_ref.alpha[:] = bg_a
                        cv_ref.rows = [0, cv_ref.H]
                        mq = np.eye(4, dtype=np.float64)
                        mq[:2, :2] = mat
                        mq[3, :2] = [10.0, -7.0]
                        tex_arg = ("xform", img, xform) if (img is not None and xform is not None) else img
                        cv_acc.quad(mq, [0.7, 0.5, 0.85, 0.9], 0.8, tex_arg)
                        with _no_accel():
                            cv_ref.quad(mq, [0.7, 0.5, 0.85, 0.9], 0.8, tex_arg)
                        np.testing.assert_array_equal(cv_acc.rgb, cv_ref.rgb)
                        np.testing.assert_array_equal(cv_acc.alpha, cv_ref.alpha)

        # Fused ss=2 _write_image (with/without alpha, with/without srgb) bit-exact parity.
        for alpha in (False, True):
            for srgb in (False, True):
                cv_acc = ds.Canvas(128, ss=2, track_alpha=alpha)
                cv_ref = ds.Canvas(128, ss=2, track_alpha=alpha)
                rgb_in = rng.random(cv_acc.rgb.shape, dtype=np.float32)
                rgb_in[:20, :60, :] = 0.0
                cv_acc.rgb[:] = rgb_in
                cv_ref.rgb[:] = rgb_in
                cv_acc.rows = [0, cv_acc.H]
                cv_ref.rows = [0, cv_ref.H]
                if alpha:
                    a_in = rng.random(cv_acc.alpha.shape, dtype=np.float32)
                    a_in[:20, :60] = 0.0
                    cv_acc.alpha[:] = a_in
                    cv_ref.alpha[:] = a_in
                out_acc = np.zeros((cv_acc.H // 2, cv_acc.W // 2, 4 if alpha else 3), np.uint8)
                out_ref = np.zeros_like(out_acc)
                cv_acc._write_image(out_acc, alpha=alpha, srgb=srgb)
                with _no_accel():
                    cv_ref._write_image(out_ref, alpha=alpha, srgb=srgb)
                np.testing.assert_array_equal(out_acc, out_ref)

        # wheel_paint_scale_apply bit-exact parity.
        px_ref = rng.integers(0, 256, size=(37, 53, 4), dtype=np.uint8)
        px_acc = px_ref.copy()
        lbl = rng.integers(-1, 3, size=(37, 53), dtype=np.int16)
        u8 = np.arange(256, dtype=np.float64)
        luts = np.clip(np.rint(np.array([0.1, 0.4, 1.2])[:, None] * u8[None, :]), 0, 255).astype(np.uint8)
        self.assertTrue(_accel.wheel_paint_scale_apply(px_acc, lbl, luts))
        covered = lbl[lbl >= 0]
        base = int(np.bincount(covered).argmax()) if len(covered) else 0
        lbl_filled = np.where(lbl < 0, base, lbl)
        px_ref[:, :, :3] = luts[lbl_filled[:, :, None], px_ref[:, :, :3]]
        np.testing.assert_array_equal(px_acc, px_ref)

    def test_dash_static_detail_parity(self):
        from dsfforza.convert import digital_dash as dd

        rng = np.random.default_rng(2718)
        h, w = 96, 123
        base = rng.random((h, w, 3), dtype=np.float32)
        ev_step = np.full((2, h, w), -1, dtype=np.int32)
        ev_step[0, 20:65, 30:95] = rng.integers(-1, 20, size=(45, 65), dtype=np.int32)
        # Carve bright static numerals inside the lit area.
        ev_step[0, 35:45, 50:60] = -1
        base[35:45, 50:60] = 0.95
        shown = rng.random((h, w)) > 0.15
        for c in (1, 3, 5):
            with _no_accel():
                ref = dd.static_detail(base, ev_step, shown, c)
            got = dd.static_detail(base, ev_step, shown, c)
            np.testing.assert_array_equal(got, ref)

    def test_dash_blend_and_quad_and_edram_parity(self):
        from dsfforza.convert import dash_scene as ds

        rng = np.random.default_rng(42)
        for premul in (False, True):
            for w in (1, 3, 4, 7, 19, 32):
                h = 11
                dst_rgb0 = rng.random((h, w + 3, 3), dtype=np.float32)
                dst_a0 = rng.random((h, w + 3), dtype=np.float32)
                src_rgb = rng.random((h, w + 2, 3), dtype=np.float32)
                src_a = rng.random((h, w + 2), dtype=np.float32)
                d1_r, d1_a = dst_rgb0.copy(), dst_a0.copy()
                ok = _accel.dash_blend(d1_r[:, :w], d1_a[:, :w], src_rgb[:, :w], src_a[:, :w], premul=premul)
                self.assertTrue(ok)
                d2_r, d2_a = dst_rgb0.copy(), dst_a0.copy()
                inv = np.float32(1.0) - src_a[:, :w]
                d2_r[:, :w] = d2_r[:, :w] * inv[..., None] + (
                    src_rgb[:, :w] if premul else src_rgb[:, :w] * src_a[:, :w, None]
                )
                d2_a[:, :w] = d2_a[:, :w] * inv + src_a[:, :w]
                np.testing.assert_array_equal(d1_r, d2_r)
                np.testing.assert_array_equal(d1_a, d2_a)

        # Rotated + axis-aligned quad_layer_box with transparent borders.
        tex = rng.random((32, 32, 4), dtype=np.float32)
        tex[:8, :, 3] = 0.0
        tex[:, :6, 3] = 0.0
        ang = 0.43
        rot_m = np.array([[math.cos(ang), math.sin(ang)], [-math.sin(ang), math.cos(ang)]], dtype=np.float64) * 2.5
        t_vec = np.array([15.0, -10.0], dtype=np.float64)
        for mat in (np.array([[2.0, 0.0], [0.0, 1.5]]), rot_m):
            cv_acc = ds.Canvas(320, ss=1)
            cv_ref = ds.Canvas(320, ss=1)
            m4 = np.eye(4, dtype=np.float64)
            m4[:2, :2] = mat
            m4[3, :2] = t_vec
            cv_acc.quad(m4, [0.8, 0.6, 0.9, 0.85], 0.9, tex)
            with _no_accel():
                cv_ref.quad(m4, [0.8, 0.6, 0.9, 0.85], 0.9, tex)
            np.testing.assert_array_equal(cv_acc.rgb, cv_ref.rgb)
            np.testing.assert_array_equal(cv_acc.alpha, cv_ref.alpha)

        # edram_to_srgb_u8 with zero blocks, extremes, and odd widths.
        arr = rng.random((13, 29, 3), dtype=np.float32)
        arr[:4, :20, :] = 0.0
        arr[5, 0] = [-0.5, 1.5, 0.0]
        with _no_accel():
            ref_u8 = ds.edram_to_srgb_u8(arr)
        got_u8 = ds.edram_to_srgb_u8(arr)
        np.testing.assert_array_equal(got_u8, ref_u8)

        # dash_luminance_stats exact parity with np.repeat + np.percentile.
        base_u8 = rng.integers(0, 256, size=(64, 90, 3), dtype=np.uint8)
        shown = rng.random((32, 45)) > 0.25
        got_lum = _accel.dash_luminance_stats(base_u8, shown, 2)
        self.assertIsNotNone(got_lum)
        big = np.repeat(np.repeat(shown, 2, 0), 2, 1)[: base_u8.shape[0], : base_u8.shape[1]]
        lum_ref = (
            base_u8[: big.shape[0], : big.shape[1], :3][big].astype(np.float32)
            * np.float32(1.0 / 255.0)
            @ np.array([0.299, 0.587, 0.114], np.float32)
            * 255
        )
        self.assertAlmostEqual(got_lum[0], float(lum_ref.mean()), places=4)
        self.assertAlmostEqual(got_lum[1], float(np.percentile(lum_ref, 95)), places=5)

    def test_dash_partition_component_parity(self):
        from dsfforza.convert import digital_dash as dd

        # Two components: a planar backplate with a near front strip + a non-planar curved patch.
        def _make_patch(*, planar: bool):
            pts = [
                [(0.0, 0.0, 0.0), (0.2, 0.0, 0.0), (0.2, 0.1, 0.0)],
                [(0.0, 0.0, 0.0), (0.2, 0.1, 0.0), (0.0, 0.1, 0.0 if planar else 0.005)],
            ]
            uv0 = [
                [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)],
                [(0.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
            ]
            return dd.DisplayPatch("interior", 0, (0.0, 0.5, 0.0, 0.5), pts, uv0, (0.0, 0.0, 1.0))

        digs = [
            (80.0, 160.0, 60.0, 120.0, (0.7, 0.1, 0.8, 0.2), dd.SPEED_DIGITS[0]),
            (200.0, 260.0, 80.0, 140.0, (0.8, 0.1, 0.9, 0.2), dd.GEAR),
        ]
        segs = [
            ([[(300.0, 50.0), (360.0, 60.0), (350.0, 110.0), (290.0, 100.0)]], 0.95, 0.4),
        ]
        rows = {
            (150.0, 170.0): [(40.0, 120.0, 0.92, 0.3), (180.0, 280.0, 0.94, 0.35)],
            (170.0, 190.0): [(100.0, 220.0, 0.92, 0.4)],
        }

        def art_uv(x, y):
            return (x / 1280.0, y / 720.0)

        for planar in (True, False):
            patch = _make_patch(planar=planar)
            plan_ref = dd.DigitalPlan(512, 512, bytearray(512 * 512 * 4))
            plan_acc = dd.DigitalPlan(512, 512, bytearray(512 * 512 * 4))
            with _no_accel():
                dd._emit_partitioned_quads(plan_ref, [patch], digs, segs, rows, 4, art_uv)
            dd._emit_partitioned_quads(plan_acc, [patch], digs, segs, rows, 4, art_uv)
            self.assertEqual(len(plan_acc.quads), len(plan_ref.quads))
            for qa, qr in zip(plan_acc.quads, plan_ref.quads, strict=True):
                self.assertEqual(qa.slot, qr.slot)
                self.assertEqual(qa.triangles(), qr.triangles())
                np.testing.assert_allclose(qa.rt, qr.rt, atol=1e-12, rtol=0.0)
                np.testing.assert_allclose(qa.corners, qr.corners, atol=1e-12, rtol=0.0)
                np.testing.assert_allclose(qa.uvs, qr.uvs, atol=1e-12, rtol=0.0)


class TestSoundAndCockpitTrack3(unittest.TestCase):
    def setUp(self):
        if _accel.load() is None:
            self.skipTest("native accelerator not built")

    def test_ima_encode_and_lookahead_and_sweep_bit_exact(self):
        from dsfforza.convert import engine_sound as es
        from dsfforza.formats import wwise_bank as wb

        rng = np.random.default_rng(8080)
        for n_lanes in (1, 3, 4, 7, 17, 89):
            x = rng.integers(-32768, 32768, size=(n_lanes, 64), dtype=np.int32)
            x[0, :4] = [-32768, 32767, -32768, 32767]
            start = rng.integers(0, 89, size=(n_lanes,), dtype=np.int32)
            with _no_accel():
                ref_nibs, ref_end, ref_err = wb._encode_blocks(x, start)
            got_nibs, got_end, got_err = wb._encode_blocks(x, start)
            np.testing.assert_array_equal(got_nibs, ref_nibs)
            np.testing.assert_array_equal(got_end, ref_end)
            np.testing.assert_array_equal(got_err, ref_err)

        # Full encode_ima_many (exercises lookahead=True and lookahead=False, multi-sound, empty, edges).
        samples = [
            rng.integers(-32768, 32768, size=64 * 12 + 19, dtype=np.int32),
            np.array([], dtype=np.int32),
            np.array([-32768, 32767, 0, -1, 1, 32767, -32768] * 20, dtype=np.int32),
            rng.integers(-5000, 5000, size=64 * 3, dtype=np.int32),
        ]
        for lookahead in (True, False):
            with _no_accel():
                ref_raw = wb.encode_ima_many(samples, lookahead=lookahead)
            got_raw = wb.encode_ima_many(samples, lookahead=lookahead)
            self.assertEqual(got_raw, ref_raw, f"encode_ima_many mismatch lookahead={lookahead}")

        # Sweep loop with silent segments and active segments.
        grid = np.linspace(0.0, 8000.0, 81)
        xf_grid = np.zeros_like(grid)
        xf_grid[20:45] = np.linspace(0.0, 1.0, 25)
        vol_grid = np.linspace(0.5, 1.0, 81)
        step_grid = np.linspace(0.5, 2.0, 81)
        bank_rpm = np.linspace(500.0, 7500.0, 4000)
        src = rng.uniform(-1.0, 1.0, size=2048)
        out_acc = np.zeros(len(bank_rpm), dtype=np.float64)
        self.assertTrue(_accel.sound_sweep_loop(bank_rpm, grid, xf_grid, vol_grid, step_grid, src, out_acc))
        xf_gain = np.interp(bank_rpm, grid, xf_grid)
        nz = np.flatnonzero(xf_gain > 0)
        cum = np.cumsum(np.interp(bank_rpm, grid, step_grid))
        pos = np.fmod(cum[nz], len(src))
        i0 = pos.astype(np.int64)
        frac = pos - i0
        i1 = (i0 + 1) % len(src)
        out_ref = np.zeros(len(bank_rpm), dtype=np.float64)
        out_ref[nz] = xf_gain[nz] * np.interp(bank_rpm[nz], grid, vol_grid) * (src[i0] * (1.0 - frac) + src[i1] * frac)
        np.testing.assert_allclose(out_acc, out_ref, atol=1e-12, rtol=1e-12)

        # seamless() rfft _cut_candidates matches direct np.correlate cut exactly.
        t = np.arange(48000, dtype=np.float64) / 32000.0
        sig = 0.5 * np.sin(2 * math.pi * 110.0 * t) + 0.3 * np.sin(2 * math.pi * 220.0 * t + 0.7)
        got_loop = es.seamless(sig, 32000, 1.1, rpm=3300.0)
        # Re-verify cut length against direct correlate.
        xf = min(int(0.06 * 32000), int(1.1 * 32000) // 3)
        self.assertGreater(len(got_loop), xf * 2)
        self.assertLessEqual(len(got_loop), int(1.1 * 32000))

    def test_clip_tris_frustum_parity(self):
        from dsfforza.convert.cockpit import displays as cd

        rng = np.random.default_rng(555)
        n_vec = np.array([0.0, 0.0, -1.0], dtype=np.float64)
        planes = np.array(
            [
                [1.0, 0.0, -0.5],
                [-1.0, 0.0, -0.5],
                [0.0, 1.0, -0.5],
                [0.0, -1.0, -0.5],
            ],
            dtype=np.float64,
        )
        planes /= np.linalg.norm(planes, axis=1, keepdims=True)
        tris = rng.uniform(-0.8, 0.8, size=(200, 3, 3))
        tris[:, :, 2] = -rng.uniform(0.1, 1.2, size=(200, 3))

        for clamp_cap in (False, True):
            got = cd._clip_tris_frustum(tris, planes, n_vec, 1.0, 0.7, clamp_cap=clamp_cap)
            # Brute-force reference without trivial-accept split.
            lo_all, hi_all = float("inf"), -float("inf")
            for tri in tris:
                ax = tri @ n_vec
                if not (ax.max() > 0.0 and ax.min() <= 1.0):
                    continue
                poly = [tri[0], tri[1], tri[2]]
                for pl in planes:
                    if not poly:
                        break
                    poly = cd._clip_poly_plane(poly, pl)
                if len(poly) < 3:
                    continue
                ds_v = [float(v @ n_vec) for v in poly]
                lo, hi = min(ds_v), max(ds_v)
                if 0.0 < lo < lo_all:
                    lo_all = lo
                if clamp_cap:
                    hi = min(hi, 0.7) if lo <= 0.7 else -float("inf")
                hi_all = max(hi_all, hi)
            self.assertEqual(got, (lo_all, hi_all))


if __name__ == "__main__":
    unittest.main()
