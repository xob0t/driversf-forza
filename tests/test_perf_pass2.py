"""Regression tests for PR #658 performance and memory optimizations."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from dsfforza.build import forza_roster, port_batch
from dsfforza.convert import dash_scene, vehicle_cameras
from dsfforza.formats import chnk


def _build_nested_chunk() -> bytes:
    leaf = chnk.Entry("LEAF", 0, 4, version=1, align_log2=2, name="orig", name_raw=b"orig", payload=b"abcd")
    inner = chnk.Entry("INNR", 0, 0, version=2, align_log2=4, name=None, children=[leaf], chunk_version=3)
    buf = io.BytesIO()
    chnk.write_chunk(buf, None, [inner], version=3)
    return buf.getvalue()


class TestPerfPass2Regressions(unittest.TestCase):
    def test_chnk_raw_copy_preserves_nested_metadata_edits(self) -> None:
        raw = _build_nested_chunk()
        src = io.BytesIO(raw)
        root = chnk.read_chunk(src, 0)
        inner = root.entries[0]
        leaf = inner.children[0]
        leaf.name = "edit"
        leaf.name_raw = b"edit"
        leaf.version = 9
        inner.chunk_version = 7

        out = io.BytesIO()
        chnk.write_chunk(out, src, root.entries, version=3)
        reread = chnk.read_chunk(io.BytesIO(out.getvalue()), 0)
        re_inner = reread.entries[0]
        re_leaf = re_inner.children[0]
        self.assertEqual(re_inner.chunk_version, 7)
        self.assertEqual(re_leaf.version, 9)
        self.assertEqual(re_leaf.name_raw, b"edit")
        self.assertEqual(re_leaf.name, "edit")

    def test_chnk_raw_copy_preserves_leaf_only_metadata_edit(self) -> None:
        raw = _build_nested_chunk()
        src = io.BytesIO(raw)
        root = chnk.read_chunk(src, 0)
        leaf = root.entries[0].children[0]
        leaf.name = "leaf"
        leaf.name_raw = b"leaf"
        leaf.version = 5

        out = io.BytesIO()
        chnk.write_chunk(out, src, root.entries, version=3)
        re_leaf = chnk.read_chunk(io.BytesIO(out.getvalue()), 0).entries[0].children[0]
        self.assertEqual(re_leaf.version, 5)
        self.assertEqual(re_leaf.name_raw, b"leaf")

    def test_chnk_raw_copy_preserves_reordered_zero_length_siblings(self) -> None:
        a = chnk.Entry("AAAA", 0, 0, version=1, align_log2=2, name=None, payload=b"")
        b = chnk.Entry("BBBB", 0, 0, version=1, align_log2=2, name=None, payload=b"")
        inner = chnk.Entry("INNR", 0, 0, version=1, align_log2=4, name=None, children=[a, b], chunk_version=3)
        buf = io.BytesIO()
        chnk.write_chunk(buf, None, [inner], version=3)

        src = io.BytesIO(buf.getvalue())
        root = chnk.read_chunk(src, 0)
        root.entries[0].children.reverse()

        out = io.BytesIO()
        chnk.write_chunk(out, src, root.entries, version=3)
        tags = [c.tag for c in chnk.read_chunk(io.BytesIO(out.getvalue()), 0).entries[0].children]
        self.assertEqual(tags, ["BBBB", "AAAA"])

    def test_forza_roster_does_not_cache_transient_oserror(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            fake_iso = tmp / "disc.iso"
            fake_iso.write_bytes(b"0" * 64)
            cache_dir = tmp / "out" / "cache"
            cache_dir.mkdir(parents=True)

            locked = forza_roster.Disc(fake_iso, error="can't read it: Permission denied")
            good = forza_roster.Disc(fake_iso, error="not an Xbox 360 disc image")
            with (
                mock.patch.object(forza_roster, "REPO", tmp),
                mock.patch.object(forza_roster, "identify_all", side_effect=[[locked], [good]]),
            ):
                _, notes1 = forza_roster.roster([fake_iso])
                self.assertFalse((cache_dir / "forza-roster.json").exists())
                self.assertIn("Permission denied", notes1[0])

                _, notes2 = forza_roster.roster([fake_iso])
                self.assertTrue((cache_dir / "forza-roster.json").exists())
                self.assertIn("not an Xbox 360 disc image", notes2[0])

    def test_dash_scene_cropped_alpha_does_not_retain_backing_buffer(self) -> None:
        cv = dash_scene.Canvas(100, ss=1)
        tex = np.zeros((100, 100, 4), dtype=np.float32)
        tex[40:50, :, 0] = 1.0
        tex[40:50, :, 3] = 1.0  # full-width band: slice is already C-contiguous
        m = np.eye(4, dtype=np.float64)
        m[0, 0] = dash_scene.PRES_W / 100.0
        m[1, 1] = dash_scene.PRES_H / 100.0
        layer = cv._quad_layer(m, (1.0, 1.0, 1.0, 1.0), 1.0, tex)
        self.assertNotEqual(layer[0], "empty")
        _, _, rgb, alpha = layer
        self.assertIsNone(alpha.base)
        self.assertLess(alpha.nbytes, cv.W * cv.H * 4)
        self.assertIsNone(rgb.base)

    def test_vehicle_cameras_first_hit_accepts_tuple_of_arrays_ndarray_and_generator(self) -> None:
        tri = np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [0.0, 1.0, 1.0]], dtype=np.float64)
        miss = np.array([[5.0, 5.0, 1.0], [6.0, 5.0, 1.0], [5.0, 6.0, 1.0]], dtype=np.float64)
        origin = (0.1, 0.1, 0.0)
        direction = (0.0, 0.0, 1.0)

        # 3-tuple of numpy triangles must not be mistaken for _PreparedTris
        self.assertAlmostEqual(vehicle_cameras.first_hit((miss, tri, miss), origin, direction), 1.0)
        # (N, 3, 3) numpy array
        arr = np.stack([miss, tri, miss], axis=0)
        self.assertAlmostEqual(vehicle_cameras.first_hit(arr, origin, direction), 1.0)
        self.assertIsNone(vehicle_cameras.first_hit(np.zeros((0, 3, 3)), origin, direction))
        # generator
        self.assertAlmostEqual(vehicle_cameras.first_hit((t for t in (miss, tri)), origin, direction), 1.0)

    def test_worker_recycle_thresholds(self) -> None:
        pw = object.__new__(port_batch._PoolWorker)
        pw.jobs_done = 0
        pw.last_private_bytes = 0
        self.assertFalse(pw.should_recycle())
        pw.jobs_done = port_batch.WORKER_RECYCLE_JOBS
        self.assertTrue(pw.should_recycle())
        pw.jobs_done = 1
        pw.last_private_bytes = port_batch.WORKER_RECYCLE_BYTES + 1
        self.assertTrue(pw.should_recycle())


if __name__ == "__main__":
    unittest.main()
