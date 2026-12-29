"""#935 Part 9D. Single-line FastTextBlock layout, coverage and atlas cutouts."""

from __future__ import annotations

import math
import struct
import unittest
from dataclasses import replace
from xml.etree import ElementTree as ET

import numpy as np
from tests import test_fh4_gauges_part8b as fixtures

from dsfforza.convert.fh4_gauges import canvas, digits, resources, storyboards, tach


def _font(family="DG5_QuartzMS", metrics=(1900, 283, 2048)):
    header, page = fixtures._pack_vfont(family, fixtures._horizon_a_glyphs(), ascent=0.875)
    header = bytearray(header)
    ascent, descent, units = metrics
    struct.pack_into("<iii", header, 152, ascent, descent, 281)
    struct.pack_into("<i", header, 188, units)
    return resources.read_vfont(bytes(header), page)


def _block(text="12.94", transforms="", **attrs):
    node = ET.Element(
        resources._LOCAL + "FastTextBlock",
        {
            "FontFamily": "DG5_QuartzMS",
            "Foreground": "White",
            "Text": text,
            "Canvas.Left": "30",
            "Canvas.Top": "40",
            "Width": "110",
            "FontSize": "32",
            "TextAlignment": "Right",
            "RenderTransformOrigin": "0.5,0.5",
            **attrs,
        },
    )
    if transforms:
        rt = ET.SubElement(node, resources._LOCAL + "FastTextBlock.RenderTransform")
        rt.append(ET.fromstring(f"<TransformGroup>{transforms}</TransformGroup>"))
    return node


_CROP = (0, 0, 200, 100)
_TRANSFORMS = (
    '<ScaleTransform ScaleX="1.2" ScaleY="1.3"/><SkewTransform AngleX="-10"/><TranslateTransform X="4" Y="-3"/>'
)


def _state(font, **kwargs):
    fonts = {font.family: font}
    st = canvas._make_eval_state(
        _CROP, _CROP, 1, fonts, fonts, storyboards._page_context(ET.Element("Page")), None, **kwargs
    )
    st.rgb = np.zeros((100, 200, 3), np.uint8)
    return st


class TextLayoutTests(unittest.TestCase):
    def test_auto_height_fields_and_family_gate(self):
        for family, metrics in (
            ("DG2_LCD", (851, 51, 1000)),
            ("DG5_QuartzMS", (1900, 283, 2048)),
            ("Moire", (1966, 512, 2048)),
            ("Horizon_A", (1799, 463, 2048)),
        ):
            font = _font(family, metrics)
            self.assertEqual(font.auto_height_em, (metrics[0] + metrics[1]) / metrics[2])
            self.assertEqual(font.ascent, 0.875)
        for font in (
            _font("DG4_PF_Ronda_Seven"),
            _font(metrics=(1900, 283, 0)),
            _font(metrics=(1900, -283, 2048)),
        ):
            self.assertIsNone(font.auto_height_em)
            node = _block("1", _TRANSFORMS, FontFamily=font.family)
            self.assertFalse(canvas._eval_text(node, 0, 0, 1, _state(font)))
            node.set("Height", "36.75")
            self.assertTrue(canvas._eval_text(node, 0, 0, 1, _state(font)))
            node.set("LineHeight", "24")
            self.assertFalse(canvas._eval_text(node, 0, 0, 1, _state(font)))

    def test_translation_needs_no_height_and_moves_crop(self):
        f = _font("Horizon_A")
        st = _state(f)
        node = _block("1", '<TranslateTransform X="300" Y="5"/>', FontFamily=f.family)
        self.assertTrue(canvas._text_node_outside_crop(node, 0, 0, st))
        node.set("Canvas.Left", "-270")
        self.assertTrue(canvas._eval_text(node, 0, 0, 1, st))
        plain = _state(f)
        self.assertTrue(canvas._eval_text(_block("1", FontFamily=f.family), 0, 5, 1, plain))
        self.assertTrue(st.rgb.any())
        np.testing.assert_array_equal(st.rgb, plain.rgb)

    def test_literal_fractional_advances_and_parent_matrix(self):
        f = _font()
        text = "12.94"
        for align in ("Left", "Center", "Right"):
            node = _block(text, _TRANSFORMS, TextAlignment=align, RenderTransformOrigin="0.25,0.75")
            parent = np.array(((0, -1, 160), (1, 0, 5), (0, 0, 1)), float)
            _, left, top, w, sz, _, sx, m, _ = canvas._text_layout(node, 0, 0, _state(f), {}, parent)
            x, y, *_ = resources._vfont_glyph_xy(
                f, text, left=left, top=top, width=w, size=sz, align=align, scale_x=sx, transform=m
            )
            remaining = w - sum(sz * f.glyphs[ch].advance for ch in text)
            pen = {"Left": 0, "Center": round(remaining / 2), "Right": round(remaining)}[align]
            pivot_y = 0.75 * sz * (1900 + 283) / 2048
            for i, ch in enumerate(text):
                g = f.glyphs[ch]
                u = pen + sz * (abs(g.triangles[..., 0]) - 0.5)
                v = sz * (0.875 - g.triangles[..., 1])
                dy = 1.3 * (v - pivot_y)
                local_x = 30 + 4 + 0.25 * w + 1.2 * (u - 0.25 * w) + math.tan(math.radians(-10)) * dy
                local_y = 40 - 3 + pivot_y + dy
                np.testing.assert_allclose(x[2 * i : 2 * i + 2], 160 - local_y)
                np.testing.assert_allclose(y[2 * i : 2 * i + 2], 5 + local_x)
                pen += sz * g.advance

    def test_fail_closed_runs_and_unsupported_transforms(self):
        font = replace(_font(), pairs={"12"})
        widthless = _block("1")
        del widthless.attrib["Width"]
        for node in (
            widthless,
            _block("1?"),
            _block("12"),
            _block("{Binding Unknown}"),
            _block("1", LineHeight="24"),
            _block("1", '<TranslateTransform X="1"/><ScaleTransform ScaleY="2"/>'),
            _block("1", '<SkewTransform AngleY="2"/>'),
            _block("1", '<TranslateTransform Y="nan"/>'),
            _block("{Binding Speed}", TextAlignment="Center"),
        ):
            st = _state(font, speed_slot=-1)
            self.assertFalse(canvas._eval_text(node, 0, 0, 1, st), node.attrib)
            self.assertFalse(st.rgb.any())
        st = _state(font)
        st.all_targets.add("Moving")
        self.assertFalse(canvas._eval_text(_block("89", '<TranslateTransform Name="Moving" X="1"/>'), 0, 0, 1, st))

    def test_tach_and_canvas_paint_identical_literal_and_reject_missing_glyph(self):
        f = _font()
        st = _state(f)
        plan = storyboards._TachPlan(8000, frozenset(), frozenset(), {}, {}, frozenset(), {})
        ts = tach._TachEvalState(_state(f), plan, [], has_base=True)
        node = _block("888", _TRANSFORMS)
        self.assertTrue(canvas._eval_text(node, 0, 0, 0.5, st))
        self.assertTrue(tach._eval_tach_text(node, 0, 0, "", "Visible", 0.5, (), ts))
        op = ts.ops[0].payload
        rgb = np.zeros_like(st.rgb)
        self.assertTrue(tach._apply_static_op_srgb(rgb, op, _CROP, _CROP, 1))
        self.assertTrue(rgb.any())
        np.testing.assert_array_equal(st.rgb, rgb)
        _, alpha = tach._static_op_edram_rgba(op, _CROP, 1)
        np.testing.assert_array_equal(np.rint(255 * alpha), rgb[..., 0])
        node.set("Text", "88?")
        self.assertFalse(tach._eval_tach_text(node, 0, 0, "", "Visible", 1, (), ts))
        self.assertEqual(len(ts.ops), 1)

    def test_gear_and_speed_fit_transformed_contours(self):
        f = _font()
        st = _state(f, gear_char="1")
        self.assertTrue(canvas._eval_text(_block("{Binding Gear}", _TRANSFORMS), 0, 0, 1, st))
        block = st.gear_blocks[0]
        x0, y0, x1, y1 = canvas._gear_block_box(block)
        mask = np.ones(st.rgb.shape[:2], bool)
        self.assertTrue(digits._all_gear_glyphs_fit(f, mask, _CROP, *block[1:7], 1, block[-1]))
        yy, xx = np.nonzero(st.rgb[..., 0])
        self.assertTrue(((xx + 0.5 >= x0) & (xx + 0.5 <= x1) & (yy + 0.5 >= y0) & (yy + 0.5 <= y1)).all())
        mask[yy, xx] = False
        self.assertFalse(digits._all_gear_glyphs_fit(f, mask, _CROP, *block[1:7], 1, block[-1]))
        st = _state(f, speed_slot=-1)
        self.assertTrue(canvas._eval_text(_block("{Binding Speed}", _TRANSFORMS), 0, 0, 1, st))
        block = st.speed_blocks[0]
        _, left, top, w, sz, sx, m = block
        metrics = resources._speed_font_metrics(f)
        yt, yb, slope, edges = canvas._speed_geometry(block, metrics)
        self.assertAlmostEqual(slope, 1.2 * metrics.slant_em / 1.3 - math.tan(math.radians(-10)))
        self.assertAlmostEqual(yb - yt, 1.3 * sz * (metrics.y_max - metrics.y_min))
        mask[:] = True
        for k in range(3):
            step = sz * metrics.advance
            self.assertTrue(
                digits._speed_slot_glyphs_fit(
                    f,
                    mask,
                    _CROP,
                    left=left,
                    top=top,
                    width=w,
                    size=sz,
                    scale_x=sx,
                    pen=round(w - step) - k * step,
                    scale=1,
                    y_top=yt - 1,
                    y_bot=yb + 1,
                    s_slope=slope,
                    s_lo=edges[2 - k],
                    s_hi=edges[3 - k],
                    transform=m,
                )
            )
