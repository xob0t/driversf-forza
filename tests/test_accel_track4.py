"""Parity and regression tests for Track 4 native C++ kernels and desktop/web fast paths."""

from __future__ import annotations

import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from dsfforza import _accel
from dsfforza.build import car_compression, port_batch
from dsfforza.convert import glass
from dsfforza.formats import chnk, forza_strings, upvh
from dsfforza.game import car_render, gui_assets


class TestAccelTrack4(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if os.environ.get("DSFFORZA_NO_ACCEL") == "1" or _accel.load() is None:
            raise unittest.SkipTest("dsff_accel native library not active")

    def test_image_resize_parity_and_edge_cases(self) -> None:
        rng = np.random.default_rng(2026)
        for (in_h, in_w), (out_h, out_w) in (
            ((64, 128), (32, 64)),
            ((60, 100), (23, 37)),
            ((12, 16), (27, 35)),
            ((1, 1), (1, 1)),
            ((17, 19), (5, 7)),
        ):
            src = rng.integers(0, 256, size=(in_h, in_w, 4), dtype=np.uint8)
            src[::3, ::4, 3] = 0
            im = gui_assets.Image.from_array(src)
            fast = im.resize(out_w, out_h).array()
            with mock.patch.object(_accel, "image_resize", return_value=None):
                ref = im.resize(out_w, out_h).array()
            diff = np.abs(fast.astype(np.int16) - ref.astype(np.int16))
            self.assertLessEqual(int(diff.max()), 1, f"resize {(in_h, in_w)} -> {(out_h, out_w)} diff > 1")
            # At least 99.9% exact pixels (any 1/255 diff is strictly OpenBLAS FMA vs IEEE-754 non-FMA at .5)
            exact_ratio = float((diff == 0).all(axis=-1).mean())
            self.assertGreaterEqual(exact_ratio, 0.99)

        # All-zero alpha stays zero RGB and zero alpha.
        zero = np.zeros((16, 16, 4), dtype=np.uint8)
        zero[..., :3] = 200
        out = _accel.image_resize(zero, 7, 5)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertEqual(int(out.max()), 0)

        # Invalid arguments return None cleanly.
        self.assertIsNone(_accel.image_resize(zero, 0, 5))
        self.assertIsNone(_accel.image_resize(zero, 5, -1))
        self.assertIsNone(_accel.image_resize(np.zeros((8, 8, 3), dtype=np.uint8), 4, 4))

    def test_car_render_to_rgba_bit_exact(self) -> None:
        rng = np.random.default_rng(77)
        w, h = 128, 64
        col = (rng.random((w * h, 3), dtype=np.float32) * 1.8) - 0.1
        alp = (rng.random(w * h, dtype=np.float32) * 1.2) - 0.1
        col[::5] = 0.0
        alp[::7] = 0.0
        active = np.flatnonzero(rng.random(w * h) > 0.35).astype(np.int64)

        for lt in (car_render.GARAGE_STUDIO, car_render.DAY):
            for act in (None, active, np.empty(0, dtype=np.int64)):
                fast = car_render.to_rgba(col, alp, w, h, lt, active=act)
                with mock.patch.object(_accel, "car_render_to_rgba", return_value=None):
                    ref = car_render.to_rgba(col, alp, w, h, lt, active=act)
                np.testing.assert_array_equal(fast, ref)

    def test_car_render_coverage_and_opaque_parity(self) -> None:
        rng = np.random.default_rng(99)
        pos = rng.uniform(-1.5, 1.5, size=(60, 3, 3)).astype(np.float32)
        lo = pos.reshape(-1, 3).min(axis=0).astype(np.float64)
        hi = pos.reshape(-1, 3).max(axis=0).astype(np.float64)
        cam = car_render.Camera(35.0, 12.0, 1.4)
        view = car_render._View(None, cam, 140, 94, box=(lo, hi))

        # Coverage parity against pure-Python fallback.
        fast_cov = _accel.car_render_coverage(pos, view.eye, view.fwd, view.right, view.up, 140, 94, view.focal)
        self.assertIsNotNone(fast_cov)
        assert fast_cov is not None
        sx, sy, sz = view.project(pos.astype(np.float64))
        ok_tri = (sz > 1e-3).all(axis=1)
        sx, sy, sw = sx[ok_tri], sy[ok_tri], 1.0 / sz[ok_tri]
        ref_cov = np.zeros((94, 140), dtype=bool)
        for k, _w, _t in car_render._iter_fragments(sx, sy, sw, 140, 94):
            ref_cov.ravel()[k] = True
        np.testing.assert_array_equal(fast_cov, ref_cov)

        # Opaque rasterizer (no-bias SSE2 fast path) parity against _iter_fragments.
        n = len(sx)
        tri_ids = np.arange(n, dtype=np.int64)
        back = np.zeros(n, dtype=np.uint8)
        depth_fast = np.zeros(140 * 94, dtype=np.float32)
        tri_fast = np.full(140 * 94, -1, dtype=np.int64)
        ok = _accel.car_render_opaque(sx, sy, sw, tri_ids, back, 140, 94, 0.0, depth_fast, tri_fast)
        self.assertTrue(ok)
        depth_ref = np.zeros(140 * 94, dtype=np.float32)
        tri_ref = np.full(140 * 94, -1, dtype=np.int64)
        for k, w_val, t_idx in car_render._iter_fragments(sx, sy, sw, 140, 94):
            for px_i, wv, ti in zip(k.tolist(), w_val.tolist(), t_idx.tolist(), strict=True):
                if wv > depth_ref[px_i]:
                    depth_ref[px_i] = wv
                    tri_ref[px_i] = ti
        np.testing.assert_array_equal(tri_fast, tri_ref)
        np.testing.assert_array_equal(depth_fast, depth_ref)

    def test_fit_vanilla_silhouette_bit_exact(self) -> None:
        # Build a clean 3D box mesh so silhouette projection is non-trivial and fast.
        verts = np.array(
            [
                [-0.9, 0.0, -2.1],
                [0.9, 0.0, -2.1],
                [0.9, 1.3, -2.1],
                [-0.9, 1.3, -2.1],
                [-0.9, 0.0, 2.1],
                [0.9, 0.0, 2.1],
                [0.9, 1.3, 2.1],
                [-0.9, 1.3, 2.1],
            ],
            dtype=np.float32,
        )
        faces = [
            (0, 1, 2),
            (0, 2, 3),
            (4, 6, 5),
            (4, 7, 6),
            (0, 4, 5),
            (0, 5, 1),
            (2, 6, 7),
            (2, 7, 3),
            (0, 3, 7),
            (0, 7, 4),
            (1, 5, 6),
            (1, 6, 2),
        ]
        pos = verts[np.array(faces, dtype=np.intp)]

        class _BoxScene:
            def bounds(self):
                return verts.min(axis=0).astype(np.float64), verts.max(axis=0).astype(np.float64)

            def _pos_f32(self):
                return pos

            @property
            def pos(self):
                return pos.astype(np.float64)

        scene = _BoxScene()
        cov = car_render.coverage(scene, car_render.Camera(36.0, 12.0, 1.35), 360, 240)
        obs_car = gui_assets._place_coverage(cov, 445, 228, 122, (256, 512))
        obs_valid = np.ones((256, 512), dtype=bool)
        obs_valid[:30, :60] = False

        fast_iou, fast_placed = gui_assets._fit_vanilla_silhouette(scene, obs_car, obs_valid)
        with mock.patch.object(_accel, "fit_vanilla_silhouette", return_value=None):
            ref_iou, ref_placed = gui_assets._fit_vanilla_silhouette(scene, obs_car, obs_valid)

        self.assertAlmostEqual(fast_iou, ref_iou, places=12)
        np.testing.assert_array_equal(fast_placed, ref_placed)
        self.assertGreater(fast_iou, 0.95)

    def test_glass_pieces_and_donor_pieces_parity(self) -> None:
        step = glass.PIECE_STEP
        tris = [
            ((0.0, 0.0, 0.0), (0.1, 0.0, 0.0), (0.0, 0.1, 0.0)),
            ((0.1 + step * 0.9, 0.0, 0.0), (0.2, 0.0, 0.0), (0.1, 0.1, 0.0)),  # 1 step away -> joined
            ((0.5, 0.5, -0.2), (0.6, 0.5, -0.2), (0.5, 0.6, -0.2)),  # separate piece
            ((0.5 + 3 * step, 0.5, -0.2), (0.7, 0.5, -0.2), (0.6, 0.6, -0.2)),  # 3 steps -> separate
            ((-0.3, -0.2, 0.4), (-0.2, -0.2, 0.4), (-0.3, -0.1, 0.4)),
            ((-0.2, -0.2 + step, 0.4), (-0.1, -0.2, 0.4), (-0.2, -0.1, 0.4)),  # joined to previous
        ]
        fast_pcs = glass._pieces(tris, step)
        with mock.patch.object(_accel, "load", return_value=None):
            ref_pcs = glass._pieces(tris, step)
        self.assertEqual(fast_pcs, ref_pcs)
        self.assertEqual(glass._pieces([], step), [])

        a_axis = (1.0, 0.0, 0.0)
        b_axis = (0.0, 0.8, 0.6)
        fast_stats = _accel.glass_donor_pieces(np.array(tris, dtype=np.float64), a_axis, b_axis, step)
        self.assertIsNotNone(fast_stats)
        assert fast_stats is not None
        self.assertEqual(len(fast_stats), len(ref_pcs))
        for (gs, gt, n_c, r2), pc in zip(fast_stats, ref_pcs, strict=True):
            corners = [(glass._dot(p, a_axis), glass._dot(p, b_axis)) for idx in pc for p in tris[idx]]
            r_gs = sum(x for x, _ in corners) / len(corners)
            r_gt = sum(y for _, y in corners) / len(corners)
            r_r2 = sum((x - r_gs) ** 2 + (y - r_gt) ** 2 for x, y in corners) / len(corners)
            self.assertEqual(n_c, len(corners))
            self.assertAlmostEqual(gs, r_gs, places=15)
            self.assertAlmostEqual(gt, r_gt, places=15)
            self.assertAlmostEqual(r2, r_r2, places=15)

    def test_glass_bin_pane_and_window_rim_parity(self) -> None:
        pts_3d = [
            ((0.0, 0.0, 0.0), (0.6, 0.0, 0.0), (0.6, 0.4, 0.1)),
            ((0.0, 0.0, 0.0), (0.6, 0.4, 0.1), (0.0, 0.4, 0.1)),
            ((0.1, 0.1, 0.02), (0.5, 0.1, 0.02), (0.3, 0.35, 0.08)),
            ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),  # degenerate -> skipped
        ]
        a_axis = (1.0, 0.0, 0.0)
        b_axis = (0.0, 0.9701425001453319, 0.24253562503633297)
        outward = (0.0, -0.24253562503633297, 0.9701425001453319)
        items = [(p, (outward,) * 3, (0.5,) * 3, b"") for p in pts_3d]

        pane_fast = glass._Pane(items, a_axis, b_axis, outward)
        with mock.patch.object(_accel, "glass_bin_pane", return_value=None):
            pane_ref = glass._Pane(items, a_axis, b_axis, outward)
        self.assertEqual(pane_fast.span, pane_ref.span)
        self.assertEqual(pane_fast._gw, pane_ref._gw)
        self.assertEqual(pane_fast._gh, pane_ref._gh)
        np.testing.assert_array_equal(pane_fast._t_starts, pane_ref._t_starts)
        np.testing.assert_array_equal(pane_fast._t_ends, pane_ref._t_ends)
        np.testing.assert_array_equal(pane_fast._t_tris, pane_ref._t_tris)
        np.testing.assert_array_equal(pane_fast._t_flat, pane_ref._t_flat)
        np.testing.assert_array_equal(pane_fast._c_starts, pane_ref._c_starts)
        np.testing.assert_array_equal(pane_fast._c_ends, pane_ref._c_ends)
        np.testing.assert_array_equal(pane_fast._c_tris, pane_ref._c_tris)
        np.testing.assert_array_equal(pane_fast._c_flat, pane_ref._c_flat)

        fast_rim = _accel.glass_window_rim(
            np.array(pts_3d, dtype=np.float64), a_axis, b_axis, glass.CELL, glass.RIM_BINS
        )
        self.assertIsNotNone(fast_rim)
        assert fast_rim is not None
        has_rim, centre, half, reach = fast_rim
        ref_rim = glass._Rim(pane_ref)
        self.assertTrue(has_rim)
        self.assertEqual(centre, ref_rim.centre)
        self.assertEqual(half, ref_rim.half)
        self.assertEqual(reach, ref_rim.reach)

        # Empty / degenerate window returns has_rim = False.
        empty_rim = _accel.glass_window_rim(np.zeros((0, 3, 3), dtype=np.float64), a_axis, b_axis, glass.CELL, 180)
        self.assertEqual(empty_rim, (False, (0.0, 0.0), (0.0, 0.0), []))


class TestTrack4DesktopFastPaths(unittest.TestCase):
    def test_forza_strings_bulk_names_from_precedence(self) -> None:
        db1 = sqlite3.connect(":memory:")
        db2 = sqlite3.connect(":memory:")
        try:
            # db1 is a DLC merge db: overrides CAR_A, omits List_FamilyModel table entirely.
            db1.execute(
                "CREATE TABLE Data_Car (MediaName TEXT, DisplayName TEXT, ModelShort TEXT, Year INT, MakeID INT, FamilyModelID INT)"
            )
            db1.execute("CREATE TABLE List_CarMake (ID INT, DisplayName TEXT)")
            db1.execute("INSERT INTO Data_Car VALUES ('Car_A', 'DLC Car A', 'A-DLC', 2012, 10, 100)")
            db1.execute("INSERT INTO List_CarMake VALUES (10, 'Porsche')")

            db2.execute(
                "CREATE TABLE Data_Car (MediaName TEXT, DisplayName TEXT, ModelShort TEXT, Year INT, MakeID INT, FamilyModelID INT)"
            )
            db2.execute("CREATE TABLE List_CarMake (ID INT, DisplayName TEXT)")
            db2.execute("CREATE TABLE List_FamilyModel (Id INT, DisplayName TEXT)")
            db2.execute("INSERT INTO Data_Car VALUES ('car_a', 'Disc Car A', 'A-Disc', 2011, 10, 100)")
            db2.execute("INSERT INTO Data_Car VALUES ('Car_B', 'Disc Car B', 'B-Disc', 2004, 20, 200)")
            db2.execute("INSERT INTO List_CarMake VALUES (10, 'OldMake'), (20, 'VW')")
            db2.execute("INSERT INTO List_FamilyModel VALUES (100, '911'), (200, 'Beetle')")

            res = forza_strings.names_from([db1, db2], [], ["car_a", "CAR_B", "MISSING"])
            self.assertEqual(
                res,
                {
                    "car_a": {
                        "display": "DLC Car A",
                        "model_short": "A-DLC",
                        "year": 2012,
                        "make": "Porsche",
                        "family": "911",
                    },
                    "CAR_B": {
                        "display": "Disc Car B",
                        "model_short": "B-Disc",
                        "year": 2004,
                        "make": "VW",
                        "family": "Beetle",
                    },
                },
            )
            self.assertEqual(forza_strings.names_from([db1, db2], [], []), {})
        finally:
            db1.close()
            db2.close()

    def test_multistream_view_part_and_read_slice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "part1.bin"
            p2 = Path(tmp) / "part2.bin"
            p1.write_bytes(b"A" * 5000)
            p2.write_bytes(b"B" * 3000)
            ms = port_batch.MultiStream(p1)
            try:
                base2 = ms.add(p2)
                self.assertEqual(ms.read_slice(10, 5), b"AAAAA")
                self.assertEqual(ms.read_slice(base2 + 100, 4), b"BBBB")
                self.assertEqual(ms.read_slice(base2 - 2, 10), b"")
                # Cached view_part returns identical memoryview on repeated calls without churn.
                v1 = ms.view_part(10)
                v2 = ms.view_part(100)
                self.assertIsNotNone(v1)
                self.assertIsNotNone(v2)
                assert v1 is not None and v2 is not None
                self.assertIs(v1[0], v2[0])
                self.assertEqual(v1[1], 0)
            finally:
                ms.close()
            self.assertEqual(ms._mvs, [])
            self.assertEqual(ms._mmaps, [])

    @staticmethod
    def _chnk_bytes(entries: list[chnk.Entry]) -> bytes:
        buf = io.BytesIO()
        chnk.write_chunk(buf, None, entries)
        return buf.getvalue()

    def test_compress_car_sp_parallel_matches_sequential_bit_for_bit(self) -> None:
        # Build a realistic > 128 KiB synthetic plain car.sp so the parallel ThreadPoolExecutor path runs.
        vehc_blobs = []
        for k in range(3):
            nonr_leaf = chnk.Entry("TEST", 0, 128, 0, 2, None, payload=bytes((i + k) & 0xFF for i in range(128)))
            nonr = chnk.Entry("NONR", 0, 0, 0, 4, None, children=[nonr_leaf])
            big_leaf = chnk.Entry("DATA", 0, 80000, 0, 4, None, payload=(bytes([k + 1, 2, 3, 4]) * 20000))
            mdxn = chnk.Entry("MDXN", 0, 0, 0, 4, None, children=[big_leaf])
            vehc_blobs.append(self._chnk_bytes([nonr, mdxn]))
        vsct = bytes(car_compression.VSCT_SIZE)
        root_entries = [
            chnk.Entry("VEHC", 0, len(b), 0, 11, f"car_{i}", payload=b, name_raw=f"car_{i}".encode())
            for i, b in enumerate(vehc_blobs)
        ]
        root_entries.append(chnk.Entry("VSCT", 0, len(vsct), 0, 4, None, payload=vsct))
        plain = self._chnk_bytes(root_entries)

        from dsfforza.build import jobpool

        par = car_compression.compress_car_sp(plain, "deflate")
        with mock.patch.object(car_compression.sys, "platform", "emscripten"):
            seq = car_compression.compress_car_sp(plain, "deflate")
        with mock.patch.object(car_compression, "ThreadPoolExecutor", side_effect=AssertionError("must stay serial")):
            seq_flag = car_compression.compress_car_sp(plain, "deflate", parallel=False)
            with mock.patch.object(jobpool, "capacity", return_value=1):
                seq_cap1 = car_compression.compress_car_sp(plain, "deflate")
        self.assertEqual(par, seq)
        self.assertEqual(par, seq_flag)
        self.assertEqual(par, seq_cap1)
        self.assertEqual(car_compression.decompress_car_sp(par), plain)

        # Verify max_workers & jobpool.lease compliance: max_workers=2 with capacity=4 requests
        # want=2 via jobpool.lease and spawns at most len(slots) workers (releasing all slots).
        class _DummySlot:
            def __init__(self) -> None:
                self.released = False

            def release(self) -> None:
                self.released = True

        lease_wants: list[int] = []
        pool_max_workers: list[int] = []
        granted_slots = [_DummySlot(), _DummySlot()]
        real_tpe = car_compression.ThreadPoolExecutor

        def fake_lease(_label, want, _ram=0):
            lease_wants.append(want)
            return granted_slots[:want]

        def spy_tpe(*, max_workers):
            pool_max_workers.append(max_workers)
            return real_tpe(max_workers=max_workers)

        with (
            mock.patch.object(jobpool, "capacity", return_value=4),
            mock.patch.object(jobpool, "lease", side_effect=fake_lease),
            mock.patch.object(car_compression, "ThreadPoolExecutor", side_effect=spy_tpe),
        ):
            par2 = car_compression.compress_car_sp(plain, "deflate", max_workers=2)
        self.assertEqual(par2, par)
        self.assertEqual(lease_wants, [2])
        self.assertEqual(pool_max_workers, [2])
        self.assertTrue(all(s.released for s in granted_slots))

    def test_upvh_defined_by_mv_matches_fallback(self) -> None:
        # Build a minimal valid VEHC with NONR/MODL and MDXN/DRSP/SBMC/SBBH.
        part_uid = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        res_uid = b"\x11\x22\x33\x44\x55\x66\x77\x88"
        modl = bytearray(0x10 + 0x60)
        modl[0:4] = (1).to_bytes(4, "little")
        modl[0x10 + 0x40 : 0x10 + 0x48] = part_uid
        nonr = chnk.Entry(
            "NONR", 0, 0, 0, 4, None, children=[chnk.Entry("MODL", 0, len(modl), 0, 4, None, payload=bytes(modl))]
        )
        sbbh = chnk.Entry("SBBH", 0, 0x40, 0, 4, None, payload=res_uid + bytes(0x38))
        sbmc = chnk.Entry("SBMC", 0, 0, 0, 4, None, children=[sbbh])
        drsp = chnk.Entry("DRSP", 0, 0, 0, 4, None, children=[sbmc])
        mdxn = chnk.Entry("MDXN", 0, 0, 0, 4, None, children=[drsp])
        vehc_bytes = self._chnk_bytes([nonr, mdxn])
        root_bytes = self._chnk_bytes([chnk.Entry("VEHC", 0, len(vehc_bytes), 0, 11, None, payload=vehc_bytes)])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "test.sp"
            p.write_bytes(root_bytes)
            ms = port_batch.MultiStream(p)
            try:
                shallow_root = chnk.read_chunk(ms, 0, depth=0)
                r_fast, p_fast = upvh.defined_by(ms, shallow_root.entries[0])
                with mock.patch.object(ms, "view_part", return_value=None):
                    r_ref, p_ref = upvh.defined_by(ms, shallow_root.entries[0])
                self.assertEqual((r_fast, p_fast), (r_ref, p_ref))
                self.assertEqual(r_fast, {res_uid})
                self.assertEqual(p_fast, {part_uid})
            finally:
                ms.close()

    def test_glass_pane_past_and_lift_batch_parity(self) -> None:
        if os.environ.get("DSFFORZA_NO_ACCEL") == "1" or _accel.load() is None:
            self.skipTest("dsff_accel native library not active")
        rng = np.random.default_rng(1337)
        a_axis = (1.0, 0.0, 0.0)
        b_axis = (0.0, 0.9701425001453319, 0.24253562503633297)
        outward = (0.0, -0.24253562503633297, 0.9701425001453319)
        pts_3d = [
            ((0.0, 0.0, 0.0), (0.35, 0.0, 0.01), (0.35, 0.28, 0.06)),
            ((0.0, 0.0, 0.0), (0.35, 0.28, 0.06), (0.0, 0.28, 0.05)),
            ((0.1, 0.05, 0.02), (0.28, 0.05, 0.03), (0.2, 0.24, 0.06)),
            ((0.55, 0.35, 0.09), (0.85, 0.35, 0.11), (0.7, 0.62, 0.16)),
        ]
        items = [(p, (outward,) * 3, (0.5,) * 3, b"") for p in pts_3d]
        pane = glass._Pane(items, a_axis, b_axis, outward)
        # Cover interior, near-ring (<= 2 cells), and far-ring (> 3 cells) queries.
        qpts = [(float(x), float(y)) for x, y in rng.uniform(-0.4, 1.1, size=(120, 2))]
        qpts.extend([(0.15, 0.12), (0.7, 0.45), (-0.5, -0.5), (1.3, 1.2)])

        fast_past = pane.past_many(qpts)
        ref_past = [pane._past_uncached(p) for p in qpts]
        for fp, rp in zip(fast_past, ref_past, strict=True):
            self.assertAlmostEqual(fp, rp, places=12)

        fast_lift = pane.lift_many(qpts)
        ref_lift = [pane._lift_uncached(p) for p in qpts]
        for fl, rl in zip(fast_lift, ref_lift, strict=True):
            if rl is None:
                self.assertIsNone(fl)
            else:
                self.assertIsNotNone(fl)
                assert fl is not None
                for a, b in zip(fl[0], rl[0], strict=True):
                    self.assertAlmostEqual(a, b, places=12)
                for a, b in zip(fl[1], rl[1], strict=True):
                    self.assertAlmostEqual(a, b, places=12)

    def test_gui_untile32_matches_python_fallback(self) -> None:
        if os.environ.get("DSFFORZA_NO_ACCEL") == "1" or _accel.load() is None:
            self.skipTest("dsff_accel native library not active")
        from dsfforza.formats import xds

        rng = np.random.default_rng(4242)
        for w, h in ((64, 64), (128, 64), (256, 128)):
            body = rng.integers(0, 256, size=w * h * 4, dtype=np.uint8).tobytes()
            raw = bytes(xds.HEADER_SIZE) + body
            with mock.patch.object(xds, "parse_header", return_value=(6, w, h)):
                fast = gui_assets.untile32(raw)
                with mock.patch.object(_accel, "xds_untile", return_value=None):
                    ref = gui_assets.untile32(raw)
            self.assertEqual((fast[0], fast[1]), (w, h))
            self.assertEqual(bytes(fast[2]), bytes(ref[2]))

    def test_car_render_shade_bucketed_matches_unbucketed(self) -> None:
        rng = np.random.default_rng(5150)
        n = 400
        mats = rng.integers(0, 5, size=n, dtype=np.int32)
        nrm = rng.normal(size=(n, 3)).astype(np.float32)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-6)
        uv = rng.random((n, 2), dtype=np.float32)
        ao = rng.random(n, dtype=np.float32)
        ray = rng.normal(size=(n, 3)).astype(np.float32)
        ray /= np.maximum(np.linalg.norm(ray, axis=1, keepdims=True), 1e-6)
        light = np.array([0.4, 0.8, 0.4472136], dtype=np.float32)
        tex = rng.integers(0, 256, size=(16, 16, 4), dtype=np.uint8)
        materials = [
            car_render.Material(
                "paint", tex, np.array([0.8, 0.1, 0.1], np.float32), paint=car_render.Paint.flat((200, 30, 30))
            ),
            car_render.Material("trim", tex, np.ones(3, np.float32), packed=True),
            car_render.Material("chrome", tex, np.ones(3, np.float32), packed=True),
            car_render.Material("tyre", None, np.array([0.1, 0.1, 0.1], np.float32)),
            car_render.Material("textured", tex, np.ones(3, np.float32)),
        ]
        scene = car_render.Scene(
            np.zeros((1, 3, 3), np.float32),
            np.zeros((1, 3, 3), np.float32),
            np.zeros((1, 3, 2), np.float32),
            np.zeros((1, 3), np.float32),
            np.zeros(1, np.int32),
            materials,
        )
        view = car_render._View(None, car_render.Camera(35.0, 12.0, 1.3), 64, 64, box=(np.zeros(3), np.ones(3)))
        out_fast, fres_fast = car_render._shade(scene, view, light, nrm, uv, ao, ray, mats, car_render.GARAGE_STUDIO)
        # Compare pixel-by-pixel against single-material slices.
        for m in range(5):
            sel = np.flatnonzero(mats == m)
            o_ref, f_ref = car_render._shade(
                scene, view, light, nrm[sel], uv[sel], ao[sel], ray[sel], mats[sel], car_render.GARAGE_STUDIO
            )
            np.testing.assert_array_equal(out_fast[sel], o_ref)
            np.testing.assert_array_equal(fres_fast[sel], f_ref)

    def test_chnk_mapped_view_and_layout_size_roundtrip(self) -> None:
        leaf_a = chnk.Entry("AAAA", 0, 10, 1, 2, "alpha", payload=b"0123456789", name_raw=b"alpha\0")
        leaf_b = chnk.Entry("BBBB", 0, 5, 2, 4, None, payload=b"hello")
        sub = chnk.Entry("SUBC", 0, 0, 0, 4, None, children=[leaf_a, leaf_b])
        leaf_c = chnk.Entry("CCCC", 0, 17, 0, 3, None, payload=bytes(range(17)))
        root_entries = [sub, leaf_c]
        raw = self._chnk_bytes(root_entries)
        self.assertEqual(chnk._layout_size(root_entries), chnk.layout(root_entries)[0])
        self.assertEqual(len(raw), chnk._layout_size(root_entries))
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.chnk"
            p.write_bytes(raw)
            with p.open("rb") as f, chnk.mapped_view(f) as mf:
                parsed = chnk.read_chunk(mf, 0)
                buf = io.BytesIO()
                chnk.write_chunk(buf, mf, parsed.entries)
                self.assertEqual(buf.getvalue(), raw)
                # Mutate one nested leaf and ensure _raw_memo re-serializes cleanly.
                parsed.entries[0].children[1].payload = b"WORLD!"
                buf2 = io.BytesIO()
                chnk.write_chunk(buf2, mf, parsed.entries)
                reparsed = chnk.read_chunk(io.BytesIO(buf2.getvalue()), 0)
                self.assertEqual(
                    chnk.leaf_bytes(io.BytesIO(buf2.getvalue()), reparsed.entries[0].children[1]), b"WORLD!"
                )

    def test_mapped_stream_weakref_lazy_children_and_closed(self) -> None:
        """PR #934 #12: MappedStream supports weakref.ref (for >=1 MiB read_root lazy trees)
        and reports .closed = True after .close()."""
        import weakref

        inner_leaf = chnk.Entry("DATA", 0, 12, 0, 4, None, payload=b"hello-world!")
        mid = chnk.Entry("MDXN", 0, 0, 0, 4, None, children=[inner_leaf])
        big_pad = chnk.Entry("PADD", 0, (1 << 20) + 4096, 0, 4, None, payload=bytes((1 << 20) + 4096))
        vehc = chnk.Entry("VEHC", 0, 0, 0, 11, None, children=[mid, big_pad])
        raw = self._chnk_bytes([vehc])
        self.assertGreaterEqual(len(raw), 1 << 20)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "large.sp"
            p.write_bytes(raw)
            with p.open("rb") as f:
                ms = chnk.MappedStream(f)
                self.assertFalse(ms.closed)
                ref = weakref.ref(ms)
                self.assertIs(ref(), ms)
                root = chnk.read_root(ms)
                self.assertEqual(len(root.entries), 1)
                mdxn_entry = root.entries[0].children[0]
                self.assertIsInstance(mdxn_entry, chnk._LazyEntry)
                kids = mdxn_entry.children
                self.assertIsNotNone(kids)
                assert kids is not None
                self.assertEqual(kids[0].tag, "DATA")
                self.assertEqual(chnk.leaf_bytes(ms, kids[0]), b"hello-world!")
                ms.close()
                self.assertTrue(ms.closed)
                self.assertFalse(f.closed)
            chnk._ROOTS.clear()

    def test_run_lint_gui_packages_stages_and_cleans_up_on_error(self) -> None:
        """PR #934 #6: async packages stage into packages.new/ and only swap into packages/
        after both lint_merged and build_gui succeed; errors clean up packages.new/."""
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "build"
            out_dir.mkdir()
            existing = out_dir / "packages"
            existing.mkdir()
            (existing / "keep.dsfcar").write_bytes(b"old-pkg")

            args = argparse.Namespace(gui=True, packages=True, no_archive=True, jobs=2, car_compression="deflate")
            cars_out = [{"media": "CAR_A", "game": "FH1", "spool_id": 1}]
            timings: dict = {}

            def fake_pack_all(_out, _media, folder, _isos, **kwargs):
                folder.mkdir(parents=True, exist_ok=True)
                p = folder / "forza.fh1.CAR_A.dsfcar"
                p.write_bytes(b"staged-pkg")
                self.assertEqual(kwargs.get("image_cache"), {"logo": "in-mem"})
                return [p]

            def fake_build_gui(*_a, on_pictures_ready=None, **_kw):
                assert on_pictures_ready is not None
                on_pictures_ready({"logo": "in-mem"})

            # 1. When lint_merged raises, packages.new/ is cleaned up and existing packages/ is untouched.
            with (
                mock.patch.object(port_batch._finish, "write_manifest", return_value=out_dir / "dngvehicles.json"),
                mock.patch.object(port_batch._finish, "lint_merged", side_effect=RuntimeError("lint boom")),
                mock.patch.object(port_batch._finish, "build_gui", side_effect=fake_build_gui),
                mock.patch.object(port_batch.outputs, "pack_all", side_effect=fake_pack_all),
                self.assertRaisesRegex(RuntimeError, "lint boom"),
            ):
                port_batch._run_lint_gui_packages(
                    args,
                    out_dir / "vanilla.sp",
                    out_dir,
                    out_dir / "dngvehicles.sp",
                    cars_out,
                    [],
                    {},
                    None,
                    [],
                    None,
                    timings,
                    None,
                )
            self.assertFalse((out_dir / "packages.new").exists())
            self.assertTrue((existing / "keep.dsfcar").is_file())

            # 2. When build_gui records gui_error after on_pictures_ready, staged packages are aborted.
            def fake_build_gui_err(_args, _dsf, _out, _arch, _man, _cars, _merged, _pack, t_dict, *, on_pictures_ready):
                on_pictures_ready({"logo": "in-mem"})
                t_dict["gui_error"] = "RuntimeError: gui boom"

            timings_err: dict = {}
            with (
                mock.patch.object(port_batch._finish, "write_manifest", return_value=out_dir / "dngvehicles.json"),
                mock.patch.object(port_batch._finish, "lint_merged"),
                mock.patch.object(port_batch._finish, "report_lint"),
                mock.patch.object(port_batch._finish, "build_gui", side_effect=fake_build_gui_err),
                mock.patch.object(port_batch.outputs, "pack_all", side_effect=fake_pack_all),
            ):
                done = port_batch._run_lint_gui_packages(
                    args,
                    out_dir / "vanilla.sp",
                    out_dir,
                    out_dir / "dngvehicles.sp",
                    cars_out,
                    [],
                    {},
                    None,
                    [],
                    None,
                    timings_err,
                    None,
                )
            self.assertFalse(done)
            self.assertFalse((out_dir / "packages.new").exists())
            self.assertFalse(existing.exists())  # stale packages/ dropped on gui_error (#1073)

            # 3. When both succeed, packages.new/ commits atomically into packages/.
            existing.mkdir(parents=True, exist_ok=True)
            (existing / "keep.dsfcar").write_bytes(b"old-pkg")
            timings_ok: dict = {}
            with (
                mock.patch.object(port_batch._finish, "write_manifest", return_value=out_dir / "dngvehicles.json"),
                mock.patch.object(port_batch._finish, "lint_merged"),
                mock.patch.object(port_batch._finish, "report_lint"),
                mock.patch.object(port_batch._finish, "build_gui", side_effect=fake_build_gui),
                mock.patch.object(port_batch.outputs, "pack_all", side_effect=fake_pack_all),
            ):
                done = port_batch._run_lint_gui_packages(
                    args,
                    out_dir / "vanilla.sp",
                    out_dir,
                    out_dir / "dngvehicles.sp",
                    cars_out,
                    [],
                    {},
                    None,
                    [],
                    None,
                    timings_ok,
                    None,
                )
            self.assertTrue(done)
            self.assertFalse((out_dir / "packages.new").exists())
            self.assertEqual((existing / "forza.fh1.CAR_A.dsfcar").read_bytes(), b"staged-pkg")

    def test_finish_does_not_publish_packages_after_gui_error(self) -> None:
        """PR #934 Round 2 #4: full finish() must NOT fall back to synchronous write_packages()
        when build_gui fails with gui_error and aborts async staged packaging."""
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "build"
            out_dir.mkdir()
            existing = out_dir / "packages"
            existing.mkdir()
            (existing / "keep.dsfcar").write_bytes(b"old-pkg")

            args = argparse.Namespace(
                gui=True,
                packages=True,
                no_archive=True,
                jobs=2,
                car_compression="deflate",
                no_pack_reuse=True,
                pack_reuse=None,
            )
            cars_out = [{"media": "CAR_A", "game": "FH1", "spool_id": 1}]
            timings: dict = {}

            def fake_pack_all(_out, _media, folder, _isos, **_kwargs):
                folder.mkdir(parents=True, exist_ok=True)
                p = folder / "forza.fh1.CAR_A.dsfcar"
                p.write_bytes(b"staged-pkg")
                return [p]

            def fake_build_gui_err(_args, _dsf, _out, _arch, _man, _cars, _merged, _pack, t_dict, *, on_pictures_ready):
                on_pictures_ready({"logo": "in-mem"})
                t_dict["gui_error"] = "RuntimeError: gui boom"

            with (
                mock.patch.object(port_batch._finish, "merge_built", return_value=(cars_out, [])),
                mock.patch.object(port_batch._finish, "write_manifest", return_value=out_dir / "dngvehicles.json"),
                mock.patch.object(port_batch._finish, "lint_merged"),
                mock.patch.object(port_batch._finish, "report_lint"),
                mock.patch.object(port_batch._finish, "build_gui", side_effect=fake_build_gui_err),
                mock.patch.object(port_batch.outputs, "pack_all", side_effect=fake_pack_all),
                mock.patch.object(port_batch._finish, "write_report"),
                mock.patch.object(
                    port_batch._finish,
                    "write_packages",
                    side_effect=AssertionError("finish() must not retry write_packages after gui_error"),
                ),
            ):
                port_batch.finish(
                    args,
                    out_dir / "vanilla.sp",
                    out_dir,
                    out_dir / "work",
                    cars_out,
                    [],
                    None,
                    [],
                    timings,
                    0.0,
                    {},
                )
            self.assertEqual(timings.get("gui_error"), "RuntimeError: gui boom")
            self.assertFalse((out_dir / "packages.new").exists())
            self.assertFalse(existing.exists())

    def test_run_lint_gui_packages_awaits_pack_before_second_write_manifest_and_disables_gui_sp(self) -> None:
        """#1073: overlapped packaging finishes reading dngvehicles.json before the second
        write_manifest() replaces it, and disables gui.sp fallback while build_gui writes it."""
        import argparse
        import json
        import threading
        import time

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "build"
            out_dir.mkdir()
            args = argparse.Namespace(
                gui=True,
                packages=True,
                no_archive=True,
                jobs=2,
                car_compression="deflate",
                no_pack_reuse=True,
                pack_reuse=None,
            )
            cars_out = [{"media": "CAR_A", "game": "FH1", "spool_id": 1}]
            timings: dict = {}
            events: list[str] = []
            pack_allow_gui_sp: list[bool] = []
            pack_started = threading.Event()

            def fake_write_manifest(*_a, **_kw):
                events.append("write_manifest")
                p = out_dir / "dngvehicles.json"
                p.write_text(json.dumps({"cars": cars_out}), encoding="utf-8")
                return p

            def fake_pack_all(_out, _media, folder, _isos, **kwargs):
                pack_started.set()
                pack_allow_gui_sp.append(kwargs.get("allow_gui_sp", True))
                time.sleep(0.08)
                events.append("pack_done")
                folder.mkdir(parents=True, exist_ok=True)
                p = folder / "forza.fh1.CAR_A.dsfcar"
                p.write_bytes(b"pkg")
                return [p]

            def fake_build_gui(_args, _dsf, _out, _arch, _man, _cars, _merged, _pack, _timings, *, on_pictures_ready):
                on_pictures_ready({"logo": "in-mem"})
                assert pack_started.wait(timeout=5)

            with (
                mock.patch.object(port_batch._finish, "write_manifest", side_effect=fake_write_manifest),
                mock.patch.object(port_batch._finish, "lint_merged"),
                mock.patch.object(port_batch._finish, "report_lint"),
                mock.patch.object(port_batch._finish, "build_gui", side_effect=fake_build_gui),
                mock.patch.object(port_batch.outputs, "pack_all", side_effect=fake_pack_all),
            ):
                done = port_batch._run_lint_gui_packages(
                    args,
                    out_dir / "vanilla.sp",
                    out_dir,
                    out_dir / "dngvehicles.sp",
                    cars_out,
                    [],
                    {},
                    None,
                    [],
                    None,
                    timings,
                    None,
                )

            self.assertTrue(done)
            self.assertEqual(pack_allow_gui_sp, [False])
            self.assertEqual(events, ["write_manifest", "pack_done", "write_manifest"])

    def test_finish_drops_stale_packages_on_gui_error_without_pipelining(self) -> None:
        """#1073: even with --jobs 1 (no async pipelining), gui_error removes stale packages/."""
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "build"
            existing = out_dir / "packages"
            existing.mkdir(parents=True)
            (existing / "stale.dsfcar").write_bytes(b"old-pkg")
            args = argparse.Namespace(
                gui=True,
                packages=True,
                no_archive=True,
                jobs=1,
                car_compression="deflate",
                no_pack_reuse=True,
                pack_reuse=None,
            )
            cars_out = [{"media": "CAR_A", "game": "FH1", "spool_id": 1}]
            timings: dict = {}

            def fake_build_gui_err(_args, _dsf, _out, _arch, _man, _cars, _merged, _pack, t_dict, **_kw):
                t_dict["gui_error"] = "RuntimeError: gui boom"

            with (
                mock.patch.object(port_batch._finish, "merge_built", return_value=(cars_out, [])),
                mock.patch.object(port_batch._finish, "write_manifest", return_value=out_dir / "dngvehicles.json"),
                mock.patch.object(port_batch._finish, "lint_merged"),
                mock.patch.object(port_batch._finish, "report_lint"),
                mock.patch.object(port_batch._finish, "build_gui", side_effect=fake_build_gui_err),
                mock.patch.object(port_batch._finish, "write_report"),
            ):
                port_batch.finish(
                    args,
                    out_dir / "vanilla.sp",
                    out_dir,
                    out_dir / "work",
                    cars_out,
                    [],
                    None,
                    [],
                    timings,
                    0.0,
                    {},
                )
            self.assertFalse(existing.exists())


if __name__ == "__main__":
    unittest.main()
