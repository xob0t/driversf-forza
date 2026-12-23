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


def _constant_dg2(crop, *, v=1, sign=1):
    tri = np.array([[0.5, 0, 0, v], [1.5, 0, 0, v], [0.5, 1, 0, v]])
    tri[:, 0] *= sign
    font = gauge.Font("DG2_LCD", 1, {"1": gauge.Glyph(1, tri[None])}, set())
    return gauge.dg2_coverage(font, "1", crop, left=0, top=0, width=8, size=8)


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

    def test_dg2_local_pen_and_fractional_baseline(self):
        # Local pen 2.625 rounds to 3. After scaling about 3.625 and
        # adding 1.625, the triangle starts at capture x=2, baseline y=3.625.
        tri = np.array([[0.5, 0, 0, 0.25], [1.5, 0, 0, 0.25], [0.5, 1, 0, -0.75]])
        font = gauge.Font("DG2_LCD", 0.75, {"1": gauge.Glyph(0.25, tri[None])}, set())
        layout = {"left": 1.625, "top": 1.25, "width": 7.25, "size": 8, "scale_x": 2}
        # The v=0 line is y=2.625. Row 2 centres are 0.125 above it.
        a = gauge.dg2_coverage(font, "1", (1, 1, 4, 5), **layout)
        np.testing.assert_array_equal(a, [[0, 0, 0], [0, 0.375, 0.375], [0, 1, 1], [0, 0, 0]])
        # Horizontal gradient, zero at x=2.75. Two overlapping draws
        # with opacity 1/2 apply 1/8 coverage twice at x=2.5.
        tri[:, 3] = [-0.09375, 0.90625, -0.09375]
        font = gauge.Font("DG2_LCD", 0.75, {"1": gauge.Glyph(0.25, np.stack([tri, tri]))}, set())
        b = gauge.dg2_coverage(font, "1", (2, 3, 4, 4), opacity=0.5, **layout)
        np.testing.assert_array_equal(b, [[1 - (7 / 8) ** 2, 0.75]])

    def test_dg2_rejects_curved_glyph(self):
        fixture = gauge.read_font(*_fixture())
        font = gauge.Font("DG2_LCD", fixture.ascent, fixture.glyphs, set())
        with self.assertRaisesRegex(ValueError, "linear"):
            gauge.dg2_coverage(font, "1", (0, 0, 8, 8), left=0, top=0, width=8, size=8)

    def test_dg2_integer_crop(self):
        # Mixing signed and unsigned 64-bit NumPy bounds would promote the difference to float.
        bounds = (np.int64(1), np.uint64(2), np.uint64(640), np.int64(360))
        np.testing.assert_array_equal(_constant_dg2(bounds), _constant_dg2((1, 2, 640, 360)))

    def test_dg2_invalid_crop(self):
        for crop in (
            None,
            (0, 0, 1),
            (0, 0, 1, 1, 1),
            (False, 0, 1, 1),
            (0, 0, np.bool_(True), 1),
            (0, 0, np.timedelta64(1, "D"), 1),
            (0, 0.0, 1, 1),
            (0, 0, 1, np.float32(1.5)),
            (0, 0, "1", 1),
            (-1, 0, 1, 1),
            (0, 0, 641, 1),
            (0, 0, 1, 361),
            (1, 0, 1, 1),
            (0, 2, 1, 1),
        ):
            with self.subTest(crop=crop), self.assertRaisesRegex(ValueError, "Invalid half-size crop"):
                _constant_dg2(crop)

    def test_dg2_constant_distance(self):
        # The crop lies strictly inside the triangle. At zero gradient only positive v is ink.
        for v in (-1, 0, 1):
            with self.subTest(v=v), np.errstate(divide="raise", invalid="raise"):
                np.testing.assert_array_equal(_constant_dg2((0, 2, 2, 4), v=v), np.full((2, 2), v > 0))

    def test_dg2_rejects_negative_sign(self):
        with self.assertRaisesRegex(ValueError, "positive"):
            _constant_dg2((0, 0, 4, 4), sign=-1)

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
