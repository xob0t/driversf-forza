"""Exercise the optional FH4 gauge state graph with synthetic Granny records."""

import io
import math
import struct
import unittest
import zipfile
import zlib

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

    def gauge(self, family, maximum, *, slope=None, bias=0, relative=1, kind="linear_equation", slot=None):
        parameter, data = self.node("parameters", "gauges", outputs=("fuel", family))
        rows = self.array(data, 2, 36)
        struct.pack_into("<f", self.data, rows + 36 + 8, maximum)
        state, _ = self.node("state_machine", "LODSelect", inputs=(("alias", parameter, 1),))
        blend, _ = self.node("blend_graph", "InRace_Focus", inputs=(("val", state, 0),))
        equation, data = self.node(kind, "Linear Eq.", inputs=(("Input", blend, 0),))
        struct.pack_into("<ff", self.data, data, 1 / maximum if slope is None else slope, bias)
        source, data = self.node("anim_source", "source")
        clip = self.reserve(self.width)
        self.ref(data, clip)
        self.text(clip, slot or family + "ometer")
        _, data = self.node("timeselect", "Time select", inputs=(("Pose", source, 0), ("Time", equation, 0)))
        self.number(data, relative)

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


class GaugeGraph(unittest.TestCase):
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
