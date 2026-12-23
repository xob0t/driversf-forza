"""Literal gauge-layer controls with synthetic premultiplied swatches."""

import unittest
from xml.etree import ElementTree

import numpy as np
from tools.re.fh4_gauge_layers import native_crop

_IMAGE = '<Image x:Name="Art" Source="art" Stretch="Fill" Width="2" Height="1" />'
_PIXELS = np.array([[[128, 32, 0, 128], [12, 20, 60, 255]]], np.uint8)


def _page(children, resources="", background="#FF204060"):
    return ElementTree.fromstring(f"""
        <Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
              xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">
          <Page.Resources>{resources}</Page.Resources>
          <Canvas Width="4" Height="3" Background="{background}" x:Name="Root">
            {children}
          </Canvas>
        </Page>""")


class GaugeLayerTests(unittest.TestCase):
    def test_premultiplied_then_mask(self):
        page = _page(_IMAGE + '<Rectangle Fill="Black" Width="1" Height="1" Opacity="0.5"/>')
        result = native_crop(page, (0, 0, 3, 1), {"art": _PIXELS}.__getitem__)
        self.assertIsNone(result.stopped_at)
        self.assertEqual(result.layers, ["Root", "Art", "Rectangle"])
        # (128,32,0) + (32,64,96) * 127/255, then the black mask.
        np.testing.assert_array_equal(result.rgb, [[[72, 32, 24], [12, 20, 60], [32, 64, 96]]])

    def test_offset_parent_and_partial_crop(self):
        image = _IMAGE.replace("/>", 'Canvas.Left="-2" Opacity="0.5"/>')
        page = _page(f'<Canvas Canvas.Left="3" Canvas.Top="1" Width="1" Height="1">{image}</Canvas>')
        result = native_crop(page, (2, 1, 4, 2), {"art": _PIXELS}.__getitem__)
        np.testing.assert_array_equal(result.rgb, [[[22, 42, 78], [32, 64, 96]]])

    def test_interior_of_fractional_fill_only(self):
        page = _page(
            '<Rectangle Fill="#FF010203" Canvas.Left="0.25" Width="2.5" Height="2"/>', background="Transparent"
        )
        inside = native_crop(page, (1, 0, 2, 1), {}.__getitem__)
        np.testing.assert_array_equal(inside.rgb, [[[1, 2, 3]]])
        edge = native_crop(page, (0, 0, 2, 1), {}.__getitem__)
        self.assertIsNone(edge.rgb)
        self.assertEqual(edge.stopped_at, "Rectangle")

    def test_only_count_intersecting_layers(self):
        result = native_crop(_page(_IMAGE), (2, 0, 3, 1), {}.__getitem__)
        self.assertIsNone(result.stopped_at)
        self.assertEqual(result.layers, ["Root"])
        np.testing.assert_array_equal(result.rgb, [[[32, 64, 96]]])

    def test_stop_before_target_and_following_siblings(self):
        page = _page(f"<Canvas>{_IMAGE}</Canvas><Image/>", '<Storyboard Storyboard.TargetName="Art"/>')
        result = native_crop(page, (0, 0, 1, 1), {"art": _PIXELS}.__getitem__)
        self.assertEqual(result.stopped_at, "Art")
        self.assertEqual(result.layers, ["Root"])
        np.testing.assert_array_equal(result.rgb, [[[32, 64, 96]]])

    def test_no_silent_fallback(self):
        for node, pixels in [
            (_IMAGE, {}),
            (_IMAGE, {"art": _PIXELS[:, :1]}),
            (_IMAGE, {"art": _PIXELS.astype(float)}),
            (_IMAGE, {"art": np.array([[[255, 0, 0, 1], [0, 0, 0, 0]]], np.uint8)}),
            (_IMAGE.replace("/>", 'Canvas.Left="0.5"/>'), {"art": _PIXELS}),
            (_IMAGE.replace("/>", 'Opacity="2"/>'), {"art": _PIXELS}),
            (_IMAGE.replace("/>", 'Visibility="Hidden"/>'), {"art": _PIXELS}),
            (_IMAGE.replace("/>", "><Image.RenderTransform/></Image>"), {"art": _PIXELS}),
            ('<FastTextBlock x:Name="Art"/>', {}),
        ]:
            result = native_crop(_page(node + _IMAGE), (0, 0, 2, 1), pixels.__getitem__)
            self.assertEqual(result.stopped_at, "Art")
            self.assertEqual(result.layers, ["Root"])

    def test_parent_properties(self):
        for prop in [
            "<Canvas.Clip/>",
            "<VisualStateManager.VisualStateGroups><Storyboard/></VisualStateManager.VisualStateGroups>",
        ]:
            result = native_crop(_page(_IMAGE + prop), (0, 0, 1, 1), {"art": _PIXELS}.__getitem__)
            self.assertEqual(result.stopped_at, "Root")
            self.assertNotIn("Art", result.layers)
        with self.assertRaises(ValueError):
            native_crop(_page(_IMAGE + '<Image Canvas.ZIndex="1"/>'), (0, 0, 1, 1), {}.__getitem__)
