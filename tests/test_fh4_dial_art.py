"""The optional FH4 printed face must leave a usable baseline on every refusal."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image
from tests.test_fh4_dials import part, planned

from dsfforza.build import clone_vehicle
from dsfforza.build import fh4_dial_art as art
from dsfforza.convert import fh4, fh4_dials
from dsfforza.convert.forza2dsf.builder import Builder, NewSub
from dsfforza.formats.chnk import Entry, child


def node(tag, *children, data=None):
    return Entry(tag, 0, 0, 4, 0, None, list(children), payload=data)


def batch(indices=(0, 1, 2, 3, 4, 5, 6, 7, 8)):
    header = b"S" * 8 + b"M" * 8 + b"V" * 8 + bytes(8) + struct.pack("<I", 12) + bytes(12)
    header += b"I" * 8 + struct.pack("<II", 0, len(indices)) + bytes(8)
    ix = node(
        "IXCK",
        node("IXHD", data=b"I" * 8 + struct.pack("<II", len(indices), 2)),
        node("IXDT", data=np.asarray(indices, "<u2").tobytes()),
    )
    return node("DRSP", ix, node("SBMC", node("SBBH", data=header)))


class PrivateFace(unittest.TestCase):
    def test_exterior_compact_and_rebase(self):
        builder = Builder(b"abcd")
        first = NewSub(b"a", b"m", 20, 12, 0, 6, 5)
        second = NewSub(b"b", b"m", 20, 4, 6, 3, 5)
        merged = NewSub(b"c", b"m", 20, 4, 21, 9, 5)
        builder.dial_trace = [(3, np.arange(3), np.zeros((1, 3, 2)))]
        builder.rebase_dial([(merged, [second, first])])
        (trace,) = builder.dial_trace
        self.assertEqual(trace[0], 27)
        np.testing.assert_array_equal(trace[1], [8, 9, 10])
        builder.rebase_dial([(merged, [second])])
        self.assertEqual(builder.dial_trace, [])

    def test_donor_owner_sampler_and_mip_checks(self):
        mat, tex = b"M" * 8, b"T" * 8
        passes = [
            node(
                "MARC",
                node("MARH", data=bytes(16) + bytes.fromhex(p)),
                node("MARP", data=struct.pack("<32s16sI", b"g_texDiffuseMap", tex, 9)),
            )
            for p in art._PROGRAMS[1].split()
        ]
        mac = node("MACO", node("MAHE", data=mat), node("MATX", data=b"Car_Interior.matxml"), *passes)
        dds = bytearray(128)
        dds[:4] = b"DDS "
        dds[84:88] = b"DXT1"
        dds[109] = 128
        struct.pack_into("<II8xI", dds, 12, 2048, 2048, 10)
        texture = node("TEXC", node("DXTC", data=dds))
        resources = {mat: (1, mac), tex: (1, texture)}
        self.assertEqual(art._donor(None, resources, 1, mat)[-1], 9)
        for uid in (mat, tex):
            with self.assertRaises(ValueError):
                art._donor(None, {**resources, uid: (0, resources[uid][1])}, 1, mat)
        for value in (4, 0):
            dds[28] = value
            with self.assertRaises(ValueError):
                art._donor(None, resources, 1, mat)
        dds[28] = 10
        passes[0].children.append(node("MARP", data=struct.pack("<32s16sI", b"ss_addressu", b"", 1)))
        with self.assertRaises(ValueError):
            art._donor(None, resources, 1, mat)

    def test_budget_failure_discards_both_views(self):
        winner = [node("VEHC", data=b"unchanged") for _ in range(3)]
        report = {"exterior": {"_dial": [1]}, "cockpit": {"interior": {"_dial": [1]}}, "sizes": {"0": {}}}
        face = SimpleNamespace(image=Image.new("RGBA", (1, 1)))

        def attach(_stream, trial, *_args):
            trial[0].payload = b"changed"

        with (
            patch.object(art, "_resources", return_value={}),
            patch.object(clone_vehicle, "part_uids", return_value=[]),
            patch.object(art, "_attach", side_effect=attach) as add,
            patch.object(art, "_links"),
            patch.object(art.port_car, "check_entry", side_effect=[({}, []), ({}, []), ({}, ["VEHC read"])]),
        ):
            result = art.install(None, winner, report, face, None, ({}, {}), 10)
        self.assertEqual(add.call_count, 2)
        self.assertIs(result, winner)
        self.assertEqual(result[0].payload, b"unchanged")
        self.assertEqual(report["sizes"], {"0": {}})
        self.assertEqual(report["printed_gauge"]["skipped"], "VEHC read")

    def test_only_overflow_and_exact_source(self):
        draw = part()
        model = draw[1]
        mesh = model.meshes[0]
        mesh.uv_transforms[0] = ((0, 1), (0, 1))
        with patch.object(fh4, "gauge_face", return_value=Image.new("RGBA", (1024, 1024))):
            sheets = planned(draw)
            self.assertFalse(sheets.images)
            self.assertFalse(sheets.counts.get("gayge_001"))
            self.assertIsNone(sheets.printed_gauge)
            self.assertIs(sheets.private_gauge.mesh, mesh)
            self.assertIsNone(planned(draw, part()).private_gauge)
            self.assertIsNone(planned(part("Dash")).private_gauge)
            mesh.render_pass = 0x18
            self.assertIsNone(planned(draw).private_gauge)

    def test_retained_indices_in_actual_emission_order(self):
        mesh = object()
        face = fh4_dials.PrivateGauge(mesh, Image.new("RGBA", (1024, 1024)))
        reader = np.array([[0, 1], [0.25, 0.5], [0.5, 1], [0.75, 1]])
        indices = np.array([0, 1, 2, 1, 3, 2])
        uv = face.vertex_uv(mesh, reader, indices)
        self.assertIsNone(face.vertex_uv(object(), reader, indices))
        sections = {}
        fh4.add(sections, "interior", 0, "interior", [None] * 3, np.arange(3))
        fh4.add(sections, "interior", 0, "interior", [object() for _ in range(4)], indices, dial=uv)
        pool = sections["interior"].lod0_vertices
        sub = sections["interior"].subsections[-1]
        trace = sub.dial_trace([*pool, object()], 3, [6, 5, 4], [3, 4, 5])
        run = art._run(batch(), [trace])
        np.testing.assert_array_equal(run.vertices, [15, 16, 17])
        np.testing.assert_array_equal(run.uv, uv[[3, 2, 1]])
        for bad in (
            sub.dial_trace(list(reversed(pool)), 3, [6, 5, 4], [3, 4, 5]),
            sub.dial_trace(pool, 3, [2, 5, 4], [3, 4, 5]),
            sub.dial_trace(pool, 3, [6, 5, 4], [4, 3, 5]),
        ):
            with self.assertRaises(ValueError):
                art._run(batch(), [bad])

    def test_refuse_other_consumers(self):
        trace = [(3, np.array([3, 4, 5]), np.zeros((1, 3, 2)))]
        with self.assertRaisesRegex(ValueError, "shared"):
            art._run(batch((1, 2, 5, 3, 4, 5, 6, 7, 8)), trace)
        d = batch()
        h = child(child(d, "SBMC"), "SBBH").payload
        d.children.append(node("SBMC", node("SBBH", data=b"T" * 8 + h[8:])))
        self.assertEqual(len(art._run(d, trace).headers), 2)
        child(d.children[-1], "SBBH").payload = b"T" * 16 + h[16:]
        with self.assertRaisesRegex(ValueError, "shared"):
            art._run(d, trace)

    def test_uid_limit_includes_last_buffer(self):
        prefix = b"abcd"
        used = {clone_vehicle.vanilla_like_uid(prefix, 4094)}
        ids = art._allocate(prefix, used)
        self.assertEqual(next(ids), clone_vehicle.vanilla_like_uid(prefix, 4095))
        with self.assertRaises(ValueError):
            next(ids)

    def test_missing_trace_keeps_winner(self):
        report = {"exterior": {"_dial": [object()]}}
        winner = [object()]
        self.assertIs(art.install(None, winner, report, object(), None, None, None), winner)
        self.assertEqual(report["exterior"], {})
        self.assertIn("skipped", report["printed_gauge"])
