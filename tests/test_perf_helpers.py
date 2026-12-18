"""Unit tests for pure-Python/NumPy conversion performance helpers and fast paths."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from dsfforza.build import clone_vehicle
from dsfforza.convert import digital_dash
from dsfforza.convert.damage import parts as dmg_parts
from dsfforza.formats import carbin, chnk, forza_audio


class PerfHelpersTest(unittest.TestCase):
    def test_vertex_pool_lazy_getitem_matches_materialized(self):
        rng = np.random.default_rng(701)
        n = 300
        pos = rng.uniform(-2.0, 2.0, (n, 3))
        nrm = rng.uniform(-1.0, 1.0, (n, 3))
        uv0 = rng.uniform(0.0, 1.0, (n, 2))
        uv1 = rng.uniform(0.0, 1.0, (n, 2))
        extra = rng.integers(0, 256, (n, 4), dtype=np.uint8)
        pool = carbin._VertexPool(arrays=(pos, nrm, uv0, uv1, None), extra_arr=extra)
        # Single-item reads below threshold avoid materializing the full list.
        v0 = pool[0]
        v_last = pool[-1]
        self.assertIsNone(pool._items)
        # Reading past threshold materializes and matches bit-for-bit.
        all_v = list(pool)
        self.assertIsNotNone(pool._items)
        self.assertEqual(v0, all_v[0])
        self.assertEqual(v_last, all_v[-1])
        with self.assertRaises(IndexError):
            _ = pool[n]

    def test_check_no_old_parts_vectorized_aligned_and_unaligned(self):
        uid = bytes.fromhex("1122334455667788")
        swapped = uid[4:] + uid[:4]

        def make_vehc(payload: bytes) -> chnk.Entry:
            leaf = chnk.Entry(
                tag="MODL", offset=0, size=len(payload), version=1, align_log2=2, name=None, payload=payload
            )
            return chnk.Entry(
                tag="VEHC", offset=0, size=len(payload), version=1, align_log2=2, name=None, children=[leaf]
            )

        stream = io.BytesIO()
        # Clean buffer passes.
        clone_vehicle._check_no_old_parts(stream, [make_vehc(b"\x00" * 32)], {uid})
        # Unaligned occurrence (offset 1) must NOT raise.
        clone_vehicle._check_no_old_parts(stream, [make_vehc(b"\x00" + uid + b"\x00" * 16)], {uid})
        # 8-byte aligned occurrence (offset 8) raises.
        with self.assertRaises(ValueError):
            clone_vehicle._check_no_old_parts(stream, [make_vehc(b"\x00" * 8 + uid + b"\x00" * 8)], {uid})
        # 4-byte aligned (non-8-byte aligned, offset 4) swapped UID raises.
        with self.assertRaises(ValueError):
            clone_vehicle._check_no_old_parts(stream, [make_vehc(b"\x00" * 4 + swapped + b"\x00" * 8)], {uid})

    def test_surface_edges_and_tear_length(self):
        keys = [
            ([(1, 0), (1, 1), (1, 2)], [(0, 0, 0), (2000, 0, 0), (0, 2000, 0)]),
            ([(1, 1), (1, 2), (1, 3)], [(2000, 0, 0), (0, 2000, 0), (2000, 2000, 0)]),
            # Non-manifold 3rd triangle sharing edge (1,1)-(1,2) shouldn't be counted if added,
            # here it shares (1,0)-(1,2) with tri 0.
            ([(1, 0), (1, 2), (1, 4)], [(0, 0, 0), (0, 2000, 0), (-2000, 0, 0)]),
        ]
        labels = [(0, 1), (0, 2), (0, 1)]
        swings = {(0, 2)}
        edges = dmg_parts.surface_edges(keys)
        self.assertEqual(len(edges), 2)
        d1 = dmg_parts.tear_length(labels, keys, swings)
        d2 = dmg_parts.tear_length(labels, keys, swings, edges=edges)
        self.assertEqual(d1, d2)
        self.assertAlmostEqual(d1, 2.0**0.5, places=12)

    def test_insert_tjunctions_bisect(self):
        # Two adjacent rectangles where the right side is split into two halves (T-junction at (1, 0.5)).
        pieces = [
            ([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)], (0, digital_dash.STATIC, None)),
            ([(1.0, 0.0), (2.0, 0.0), (2.0, 0.5), (1.0, 0.5)], (1, digital_dash.RPM, (0.5, 0.5))),
            ([(1.0, 0.5), (2.0, 0.5), (2.0, 1.0), (1.0, 1.0)], (2, digital_dash.RPM, (0.5, 0.5))),
        ]
        out = digital_dash._insert_tjunctions(pieces)
        left_poly = out[0][0]
        self.assertEqual(len(left_poly), 5)
        self.assertIn((1.0, 0.5), left_poly)

    def test_decode_bank_batches_vgmstream_and_falls_back(self):
        from types import SimpleNamespace

        sub0 = SimpleNamespace(index=0, name="eng_lo")
        sub1 = SimpleNamespace(index=1, name="eng_hi")
        fake_fsb = SimpleNamespace(subsongs=[sub0, sub1])

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            fsb_path = tmp_p / "test.fsb"
            fsb_path.write_bytes(b"FSB4dummy")
            out_dir = tmp_p / "out"

            # 1. Batched call succeeds in a single subprocess invocation.
            calls = []

            def fake_run_ok(cmd, **_kw):
                calls.append(cmd)
                # Write ?s.wav outputs matching vgmstream -s 1 -S 0
                o_idx = cmd.index("-o") + 1
                pattern = Path(cmd[o_idx])
                (pattern.parent / "1.wav").write_bytes(b"RIFF0")
                (pattern.parent / "2.wav").write_bytes(b"RIFF1")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(forza_audio.subprocess, "run", side_effect=fake_run_ok):
                paths = forza_audio.decode_bank(fsb_path, fake_fsb, out_dir, vgmstream=Path("vgmstream-cli.exe"))
            self.assertEqual(len(calls), 1)
            self.assertEqual([p.name for p in paths], ["00_eng_lo.wav", "01_eng_hi.wav"])
            self.assertEqual(paths[0].read_bytes(), b"RIFF0")
            self.assertEqual(paths[1].read_bytes(), b"RIFF1")

            # 2. If batched call fails, falls back cleanly to per-subsong decoding.
            out_dir2 = tmp_p / "out2"
            calls2 = []

            def fake_run_fallback(cmd, **_kw):
                calls2.append(cmd)
                if "-S" in cmd:
                    return mock.Mock(returncode=1, stdout="", stderr="batch unsupported")
                o_idx = cmd.index("-o") + 1
                Path(cmd[o_idx]).write_bytes(b"RIFF_SINGLE")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(forza_audio.subprocess, "run", side_effect=fake_run_fallback):
                paths2 = forza_audio.decode_bank(fsb_path, fake_fsb, out_dir2, vgmstream=Path("vgmstream-cli.exe"))
            self.assertEqual(len(calls2), 3)  # 1 failed batch + 2 per-subsong
            self.assertEqual([p.read_bytes() for p in paths2], [b"RIFF_SINGLE", b"RIFF_SINGLE"])


if __name__ == "__main__":
    unittest.main()
