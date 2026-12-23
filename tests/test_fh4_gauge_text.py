"""Synthetic single-page fonts. No car or font archive required."""

import struct
import unittest

import numpy as np
from tools.re import fh4_gauge_text as gauge


def _fixture():
    header = bytearray(196)
    header[:4] = b"Test"
    struct.pack_into("<4H", header, 128, 2, 1, 1, 1)
    struct.pack_into("<f", header, 144, 0.75)
    page = bytearray()
    for code, advance, sign in [(ord("1"), 0.25, 1), (ord("0"), 0.5, -1)]:
        header.extend(struct.pack("<IfHHI12x", code, advance, 3, 3, len(page)))
        page.extend(struct.pack("<III", code, 3, 3))
        page.extend(struct.pack("<4e", sign * 0.5, 0, 0, 0))
        page.extend(struct.pack("<4e", sign * 0.75, 0, 1, 1))
        page.extend(struct.pack("<4e", sign * 0.5, 0.5, 0.5, 0))
        page.extend(struct.pack("<3H", 2, 0, 1))
    header.extend(struct.pack("<IIf", ord("1"), ord("1"), -0.125))
    header.extend(struct.pack("<III", 2, len(page), 2))
    return header, page


class GaugeTextTests(unittest.TestCase):
    def test_positions_and_curve_attributes(self):
        font = gauge.read_font(*_fixture())
        self.assertEqual(font.family, "Test")
        self.assertEqual(font.ascent, 0.75)
        # The run occupies 6 of 20 pixels. Before scaling it starts at 14,
        # and the second pen is 16. Scale about 10, then add the canvas offset.
        tris = gauge.position(font, "10", left=100, width=20, size=8, alignment="Right", baseline=30, scale_x=2)
        self.assertEqual(tris.shape, (2, 3, 5))
        np.testing.assert_array_equal(tris[:, :, 0], [[118, 118, 122], [122, 122, 126]])
        np.testing.assert_array_equal(tris[1], [[122, 26, 0.5, 0, -1], [122, 30, 0, 0, -1], [126, 30, 1, 1, -1]])
        np.testing.assert_array_equal(tris[0, :, 4], [1, 1, 1])

    def test_centre_and_left(self):
        font = gauge.read_font(*_fixture())
        for alignment, x in [("Left", 6), ("Center", 14)]:
            tris = gauge.position(font, "0", left=6, width=20, size=8, alignment=alignment, baseline=3)
            self.assertEqual(tris[0, 0, 0], x)
            self.assertEqual(tris[0, 0, 1], -1)  # Leave clipping to the mesh.

    def test_missing_and_kerned_text(self):
        font = gauge.read_font(*_fixture())
        for text in ("", "R", "11"):
            with self.assertRaises(ValueError):
                gauge.position(font, text, left=0, width=20, size=8, alignment="Center", baseline=10)

    def test_bad_directory_or_geometry(self):
        for buf, pos, fmt, value in [
            (0, 132, "H", 2),
            (0, 196 + 4, "f", float("nan")),
            (0, 196 + 28 + 12, "I", 0),
            (1, 0, "I", ord("0")),
            (1, 12, "e", float("inf")),
            (1, 36, "H", 3),
        ]:
            data = _fixture()
            struct.pack_into("<" + fmt, data[buf], pos, value)
            with self.subTest(buf=buf, pos=pos), self.assertRaises(ValueError):
                gauge.read_font(*data)
        header, page = _fixture()
        with self.assertRaises(ValueError):
            gauge.read_font(header, page[:-1])
