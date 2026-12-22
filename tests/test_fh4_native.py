"""Synthetic fixtures for the FH4 RX-7 probe. No game files or Blender needed."""

import math
import struct
import unittest
import zlib
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np
from tools.re import fh4_native as probe


def colours():
    header = bytearray(32)
    header[:6] = b"burG\x01\x01"
    header[20:26] = b"LCNM\x01\x01"
    struct.pack_into("<I", header, 28, len(header))
    ref = b"metallic.materialbin"
    return header + struct.pack("<BBI3fB", 1, 1, 29, 1, 0.5, 0, len(ref)) + ref


def clip(codec=0, src=0):
    data = bytearray(484)
    data[:16] = bytes.fromhex("e59b495e6f631f141e13eba990beedc4")
    struct.pack_into("<9I", data, 104, codec, 456, 16, 16, 0, 0, 0, 472, 1)
    struct.pack_into("<III", data, 472, src, 0, 8)
    struct.pack_into("<10I", data, 32, 7, len(data), zlib.crc32(data[104:]), 72, 8, 0, 0, 0, 0, 0x80000039)
    return data


class Native(unittest.TestCase):
    def test_stock_requires_stock_parent_and_keeps_wheels(self):
        upgrades = {i: Obj(id=i, is_stock=i != 2, parent_is_stock=i != 3) for i in (1, 2, 3)}
        models = [Obj(upgrade_ids=ids, model=i) for i, ids in enumerate([[1, 2], [2], [3], [1]])]
        scene = Obj(upgradable_parts=[Obj(upgrades=upgrades, models=models)], part_wheels=Obj(models=["wheel"]))
        self.assertEqual(list(probe.stock(scene)), [0, 3, "wheel"])

    def test_palette(self):
        (colour,) = probe.palette(colours())
        self.assertEqual(colour.rgb, (255, 128, 0))
        self.assertTrue(colour.metallic)
        for bad in [b"", colours()[:32], colours()[:-1], colours() + b"x"]:
            with self.assertRaises(ValueError):
                probe.palette(bad)

    def test_raw_granny(self):
        self.assertEqual(probe.ClipData(clip()).ptr(0), 8)
        corrupt = clip()
        corrupt[-1] ^= 1
        for bad in [b"", corrupt, clip(codec=2), clip(src=9)]:
            with self.assertRaises(ValueError):
                probe.ClipData(bad)

    def test_geometry(self):
        points = [(1.0, 2.0, 3.0), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)]
        faces = [(0, 2, 1)]
        model = Obj(process_mesh=lambda _: (None, faces, points, points, 5, None))
        mesh = Obj(name="test")
        xyz, normals, start, indices = probe.decode(model, mesh, 0.5)
        self.assertEqual(start, 5)
        self.assertEqual(xyz[0].tolist(), [-0.5, 3, 2])
        self.assertEqual(normals[0].tolist(), [-1, 3, 2])
        self.assertEqual(indices.tolist(), [0, 2, 1])
        for bad in [(0, 2, 3), (-1, 1, 2), (0, 1)]:
            faces[0] = bad
            with self.assertRaises(ValueError):
                probe.decode(model, mesh)

    def test_headlamp_glass_stays_with_cover(self):
        self.assertEqual(probe.section_name("PrimaryLights", "glasslhl"), "headlightL")
        self.assertEqual(probe.section_name("PrimaryLights", "headlightr"), "headlightR")
        self.assertEqual(probe.section_name("BumperR", "trunkbay"), "body")

    def test_gauges_keep_long_arc(self):
        angle = math.radians(250) / 2
        q = np.array([[0, 0, 0, 1], [0, 0, -math.sin(angle), math.cos(angle)]])
        track = Obj(orientation=Obj(controls=q))
        pivots = dict.fromkeys(["tach", "speed"], (0, 0, 0))
        with patch.object(probe, "motion", return_value=(1, track, None)):
            result = dict(probe.gauges(None, pivots, {"speed_min": None, "tach_min": None}))
        for gauge, _ in result.values():
            self.assertAlmostEqual(gauge.sweep_deg, 250)
