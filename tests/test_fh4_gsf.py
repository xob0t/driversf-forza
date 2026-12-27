"""Exercise the optional FH4 gauge state graph with synthetic Granny records."""

import io
import math
import struct
import unittest
import zipfile
import zlib
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from dsfforza.convert import fh4
from dsfforza.formats import fh4_gsf


class Graph:
    """Build only the typed fields followed by the GSF gauge reader."""

    def __init__(self, width):
        self.width = width
        self.data = bytearray()
        self.types = bytearray()
        self.links = {0: [], 6: []}
        self.stride = 16 + 3 * width

    def reserve(self, n):
        start = len(self.data)
        self.data.extend(bytes(n))
        return start

    def text(self, field, value, section=0):
        self.links[section].append((field, 0, len(self.data)))
        self.data.extend(value.encode("ascii") + b"\0")

    def ref(self, field, dest):
        self.links[0].append((field, 0, dest))

    def number(self, field, value):
        struct.pack_into("<I", self.data, field, value)

    def array(self, field, count, stride):
        self.number(field, count)
        start = self.reserve(count * stride)
        self.ref(field + 4, start)
        return start

    def node(self, kind, name, *, inputs=(), outputs=()):
        p = self.width
        schema = len(self.types)
        self.types.extend(struct.pack("<I", 20) + bytes(12 + 4 * p))
        self.text(schema + 4, "ContextUID_" + kind, 6)
        if kind == "linear_remap":
            stride = 20 + 3 * p
            self.types.extend(bytes(9 * stride - (16 + 4 * p)))
            for row, code, field in ((2, 2, "linear_remapToken"), (4, 3, "RemapPoints"), (6, 16, "x"), (7, 16, "y")):
                at = schema + row * stride
                struct.pack_into("<I", self.types, at, code)
                self.text(at + 4, field, 6)
                if row in (2, 4):
                    self.links[6].append((at + 4 + p, 6, at + 2 * stride))
        variant = self.reserve(2 * p)
        self.links[0].append((variant, 6, schema))
        token = self.reserve(4 + 2 * p)
        self.ref(variant + p, token)
        header = self.reserve(3 * p + 20)
        self.ref(token + 4, header)
        self.text(header, name)
        if inputs:
            start = self.array(header + p + 12, len(inputs), self.stride)
            for i, (edge, dest, index) in enumerate(inputs):
                at = start + i * self.stride
                self.text(at, edge)
                if dest is not None:
                    self.ref(at + 12 + 2 * p, dest)
                self.number(at + 12 + 3 * p, index)
        if outputs:
            start = self.array(header + 2 * p + 16, len(outputs), self.stride)
            for i, edge in enumerate(outputs):
                self.text(start + i * self.stride, edge)
        payload = self.reserve(4 + p)
        self.ref(token + 4 + p, payload)
        return token, payload

    def gauge(self, family, maximum, *, slope=None, bias=0, relative=1, kind="linear_equation", slot=None, points=None):
        parameter, data = self.node("parameters", "gauges", outputs=("fuel", family))
        rows = self.array(data, 2, 36)
        struct.pack_into("<f", self.data, rows + 36 + 8, maximum)
        state, _ = self.node("state_machine", "LODSelect", inputs=(("alias", parameter, 1),))
        blend, _ = self.node("blend_graph", "InRace_Focus", inputs=(("val", state, 0),))
        if points is not None:
            kind = "linear_remap"
        equation, payload = self.node(kind, "Linear Eq.", inputs=(("Input", blend, 0),), outputs=("Output",))
        if points is None:
            struct.pack_into("<ff", self.data, payload, 1 / maximum if slope is None else slope, bias)
        else:
            start = self.array(payload, len(points), 4)
            for i, pair in enumerate(points):
                struct.pack_into("<HH", self.data, start + 4 * i, *pair)
        source, data = self.node("anim_source", "source")
        clip = self.reserve(self.width)
        self.ref(data, clip)
        self.text(clip, slot or family + "ometer")
        _, data = self.node("timeselect", "Time select", inputs=(("Pose", source, 0), ("Time", equation, 0)))
        self.number(data, relative)
        return payload

    def blob(self):
        buf = bytearray(456)
        buf[:16] = next(k for k, v in fh4_gsf._POINTER.items() if v == self.width)
        for idx, block in [(0, self.data), (6, self.types)]:
            off = len(buf)
            buf.extend(block)
            struct.pack_into(
                "<9I", buf, 104 + 44 * idx, 0, off, len(block), len(block), 4, 0, 0, len(buf), len(self.links[idx])
            )
            for rec in self.links[idx]:
                buf.extend(struct.pack("<III", *rec))
        struct.pack_into("<10I", buf, 32, 7, len(buf), zlib.crc32(buf[104:]), 72, 8, 6, 0, 0, 0, 0x806574E2)
        return bytes(buf)


def clip(bend=0):
    def sample(t):
        a = math.radians(270 * t + bend * math.sin(2 * math.pi * t)) / 2
        return np.array([0, 0, math.sin(a), math.cos(a)])

    orientation = SimpleNamespace(controls=np.array([sample(0), sample(1)]), sample=sample)
    return 1, SimpleNamespace(orientation=orientation), np.eye(4)


def automatic(graph, motion):
    with (
        zipfile.ZipFile(io.BytesIO(), "w") as z,
        patch.object(fh4, "motion", return_value=motion) as read,
        patch.object(fh4.clips, "motion", read),
    ):
        z.writestr("Animations/car.gsf", graph.blob())
        return fh4.dial_inputs(z, None, None)


class GaugeGraph(unittest.TestCase):
    def test_identity_requires_matching_motion_and_both_branches(self):
        for width in (4, 8):
            g = Graph(width)
            for _ in range(2):
                g.gauge("speed", 100, points=[(0, 0), (6553, 6553), (65535, 65535)])
                g.gauge("tach", 5, points=[(0, 0), (65535, 65535)])
            self.assertEqual(fh4_gsf.read_scales(g.blob()), {})
            inputs = automatic(g, clip())
            self.assertAlmostEqual(inputs["speed"][1], 270)
            self.assertEqual(inputs["speed"][2], 100)
            self.assertEqual(inputs["tach"][2], 5000)
            # The endpoints and midpoint still agree. The quarter-turns do not.
            self.assertEqual(automatic(g, clip(12)), {})
            with zipfile.ZipFile(io.BytesIO(), "w") as z:
                z.writestr("Animations/car.gsf", g.blob())
                self.assertEqual(fh4_gsf.read_archive(z), {})

    def test_remap_rejections_leave_the_equation_on_the_other_dial(self):
        start, mid, end = (0, 0), (1234, 1234), (65535, 65535)
        good = [start, mid, end]
        for points in (
            [],
            [start],
            [mid, end],
            [start, mid],
            [start, (1234, 1235), end],
            [start, mid, mid, end],
            [start, mid, (1, 1), end],
        ):
            with self.subTest(points=points):
                g = Graph(4)
                g.gauge("tach", 8)
                for _ in range(2):
                    g.gauge("speed", 120, points=points)
                self.assertEqual(set(automatic(g, clip())), {"tach"})
        for other in (
            None,
            {},
            {"points": [start, end]},
            {"points": good, "relative": 0},
            {"points": good, "maximum": 100},
            {"points": good, "truncate": True},
        ):
            with self.subTest(other=other):
                g = Graph(8)
                g.gauge("speed", 120, points=good)
                if other is not None:
                    options = dict(other)
                    truncate = options.pop("truncate", False)
                    payload = g.gauge("speed", options.pop("maximum", 120), **options)
                    if truncate:
                        g.number(payload, 0xFFFFFFFF)
                g.gauge("tach", 8)
                self.assertEqual(set(automatic(g, clip())), {"tach"})

    def test_early_mark_must_agree_even_within_full_scale_rounding(self):
        g = Graph(4)
        for _ in range(2):
            g.gauge("speed", 80, points=[(0, 0), (16384, 16384), (65535, 65535)])
        # A quarter degree is smaller than half a word at full scale,
        # but requires a different integer sweep at the quarter mark.
        self.assertIn("speed", automatic(g, clip(0.1)))
        self.assertEqual(automatic(g, clip(0.25)), {})

    def test_unknown_point_type_does_not_decode_as_u16(self):
        g = Graph(8)
        for _ in range(2):
            g.gauge("tach", 5, points=[(0, 0), (65535, 65535)])
        for field, section, offset in g.links[6]:
            if section == 0 and g.data.startswith(b"y\0", offset):
                struct.pack_into("<I", g.types, field - 4, 10)
        self.assertEqual(automatic(g, clip()), {})

    def test_linear_displays_use_slot_and_connected_parameter(self):
        for width in (4, 8):
            g = Graph(width)
            g.gauge("speed", 150)
            g.gauge("tach", 8)
            scales = fh4_gsf.read_scales(g.blob())
            self.assertEqual(set(scales), {"speed", "tach"})
            self.assertEqual(fh4_gsf.dial_limit(scales["speed"], "speed", 268.29), 150)
            self.assertEqual(fh4_gsf.dial_limit(scales["tach"], "tach", 260.87), 8000)

    def test_unresolved_tracks_and_remaps_stay_static(self):
        for options in (
            {"relative": 0},
            {"kind": "linear_remap"},
            {"bias": 0.5},
            {"slope": -1},
            {"slope": math.nan},
            {"slot": "tachometer"},
        ):
            with self.subTest(options=options):
                g = Graph(8)
                g.gauge("speed", 120, **options)
                self.assertEqual(fh4_gsf.read_scales(g.blob()), {})

    def test_differing_branches_invalidate_only_the_affected_slot(self):
        for conflict in ({"slope": 1 / 130}, {"kind": "linear_remap"}):
            g = Graph(4)
            g.gauge("speed", 120)
            g.gauge("speed", 120, **conflict)
            g.gauge("tach", 9)
            self.assertEqual(set(fh4_gsf.read_scales(g.blob())), {"tach"})

    def test_unconnected_selectors_do_not_disable_other_dials(self):
        for width in (4, 8):
            g = Graph(width)
            g.gauge("speed", 120)
            g.gauge("tach", 9)
            g.node("timeselect", "unused", inputs=(("Pose", None, 0), ("Time", None, 0)))
            self.assertEqual(set(fh4_gsf.read_scales(g.blob())), {"speed", "tach"})
            source, data = g.node("anim_source", "source")
            clip = g.reserve(width)
            g.ref(data, clip)
            g.text(clip, "speedometer")
            _, selector = g.node("timeselect", "disconnected", inputs=(("Pose", source, 0), ("Time", None, 0)))
            g.number(selector, 1)
            self.assertEqual(set(fh4_gsf.read_scales(g.blob())), {"tach"})

    def test_same_encoded_top_and_sweep_required(self):
        self.assertIsNone(fh4_gsf.dial_limit((220, 1 / 200), "speed", 254.1))
        self.assertIsNone(fh4_gsf.dial_limit((9.99996, 1 / 10.00004), "speed", 250.0625))
        self.assertIsNone(fh4_gsf.dial_limit((10, 0), "speed", 250))
        self.assertEqual(fh4_gsf.dial_limit((112, 0.008928571827709675), "speed", 266.122), 112)

    def test_archive_identity_crc_and_truncation(self):
        g = Graph(8)
        g.gauge("speed", 120)
        blob = g.blob()
        for data in (blob[:40], blob[:-1], blob[:-1] + b"X", b"?" + blob[1:]):
            self.assertEqual(fh4_gsf.read_scales(data), {})
        with zipfile.ZipFile(io.BytesIO(), "w") as z:
            z.writestr("other/ignored.gsf", blob)
            self.assertEqual(fh4_gsf.read_archive(z), {})
            z.writestr("Animations/CAR.GSF", blob)
            self.assertIn("speed", fh4_gsf.read_archive(z))
            z.writestr("Animations/OTHER.GSF", blob)
            self.assertEqual(fh4_gsf.read_archive(z), {})
