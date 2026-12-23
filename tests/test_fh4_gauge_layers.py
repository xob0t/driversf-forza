"""Literal gauge-layer controls with synthetic premultiplied swatches."""

import unittest
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np

from dsfforza.convert import digital_dash
from dsfforza.convert import fh4_gauges as gauges
from dsfforza.convert.cockpit.geometry import CockpitFit
from dsfforza.convert.cockpit.visibility import cull_sections
from dsfforza.convert.fh4_gauge_layers import native_crop
from dsfforza.formats import carbin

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
        self.assertEqual(result.images, ["Art"])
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
        self.assertEqual(result.images, [])
        np.testing.assert_array_equal(result.rgb, [[[32, 64, 96]]])

    def test_unnamed_image_and_rectangle_named_image(self):
        unnamed = _IMAGE.replace('x:Name="Art"', "")
        page = _page('<Rectangle x:Name="Image" Fill="Black" Width="2" Height="1"/>' + unnamed)
        result = native_crop(page, (0, 0, 2, 1), {"art": _PIXELS}.__getitem__)
        self.assertIsNone(result.stopped_at)
        self.assertEqual(result.layers, ["Root", "Image", "Image"])
        self.assertEqual(result.images, [None])
        np.testing.assert_array_equal(result.rgb, _PIXELS[:, :, :3])

    def test_unpainted_transparent_root(self):
        result = native_crop(_page(_IMAGE, background="Transparent"), (0, 0, 1, 1), {"art": _PIXELS}.__getitem__)
        self.assertEqual(result.reason, "missing opaque base")
        self.assertIsNone(result.rgb)
        self.assertEqual(result.images, [])

    def test_empty_visual_states(self):
        group = """<VisualStateManager.VisualStateGroups>
            <VisualStateGroup x:Name="NightDaySplit">
                <VisualState x:Name="Day"/><VisualState x:Name="Night"/>
            </VisualStateGroup>
        </VisualStateManager.VisualStateGroups>"""
        for states in ("<VisualStateManager.VisualStateGroups/>", group):
            result = native_crop(_page(states + _IMAGE), (0, 0, 1, 1), {"art": _PIXELS}.__getitem__)
            self.assertIsNone(result.stopped_at)
            self.assertEqual(result.images, ["Art"])

    def test_decimal_canvas_offsets(self):
        page = _page(f'<Canvas Canvas.Left="2.0" Canvas.Top="1.000">{_IMAGE}</Canvas>')
        result = native_crop(page, (3, 1, 4, 2), {"art": _PIXELS}.__getitem__)
        self.assertIsNone(result.stopped_at)
        np.testing.assert_array_equal(result.rgb, _PIXELS[:, 1:, :3])
        for attr, value in [("Left", "1.5"), ("Top", "-0.2"), ("Top", "NaN"), ("Left", "inf")]:
            page = _page(f'<Canvas x:Name="Child" Canvas.{attr}="{value}">{_IMAGE}</Canvas>')
            result = native_crop(page, (0, 0, 2, 1), {"art": _PIXELS}.__getitem__)
            self.assertEqual(result.stopped_at, "Child")
            self.assertEqual(result.reason, "expected finite integer canvas offset")
            self.assertEqual(result.images, [])

    def test_nested_canvas_properties_block_children_and_siblings(self):
        for attrs, prop in [('ClipToBounds="True"', ""), ("", "<Canvas.RenderTransform/>")]:
            page = _page(f'<Canvas x:Name="Child" {attrs}>{_IMAGE}{prop}</Canvas>{_IMAGE}')
            result = native_crop(page, (0, 0, 2, 1), {"art": _PIXELS}.__getitem__)
            self.assertEqual(result.stopped_at, "Child")
            self.assertEqual(result.layers, ["Root"])

    def test_invalid_off_crop_opacity(self):
        for value in ("-0.1", "1.1", "NaN", "inf"):
            page = _page(_IMAGE.replace("/>", f'Opacity="{value}"/>'))
            result = native_crop(page, (2, 0, 3, 1), {}.__getitem__)
            self.assertEqual(result.reason, "invalid opacity")
            self.assertEqual(result.stopped_at, "Art")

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


class GaugeIslandTests(unittest.TestCase):
    def setUp(self):
        # A four-texel mark on the first of two disjoint displays. The
        # second has only a reading. Use a non-zero section vertex offset.
        self.art = np.full((2, 2, 4), (220, 80, 40, 255), np.uint8)
        self.capture = np.zeros((360, 640, 1), np.uint8)
        self.capture[12, 8] = 220
        self.capture[13, 8] = 123  # a reading in the capture, absent from the source art
        self.image = """<Image x:Name="Mark" Stretch="Fill" Width="2" Height="2"
            Canvas.Left="16" Canvas.Top="24" Source="game:/media/cars/TEST/UI/Art.png"/>"""
        self.reading = '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Gear}"/>'
        self.xy = np.array([[14, 22], [22, 22], [22, 30], [14, 30], [40, 40], [60, 40], [60, 60]])
        self.ix = np.array([[0, 1, 2], [4, 5, 6], [0, 2, 3]])
        zero = (0, 0, 0)
        self.section = carbin.Section("dash", zero, zero, zero)
        self.section.lod0_vertices = [carbin.Vertex((i, 0, 0), (), (), zero) for i in range(9)]
        self.sub = carbin.SubSection("interior", 0, 4, (), (self.ix + 2).ravel().tolist())
        self.section.subsections.append(self.sub)
        self.fit = CockpitFit(None, {}, (), (), "", {}, {}, {})

    def find(self, reading=None, width=1280):
        page = _page(self.image + (self.reading if reading is None else reading), background="Black")
        root = page.find("{*}Canvas")
        root.set("Width", str(width))
        root.set("Height", "720")
        uv = (self.xy - (0, 720)) / (1280, -720)
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            archive.writestr("UI/art.swatchbin", b"art")
            archive.writestr("Textures/Gauges/DigitalGaugeCapture.swatchbin", b"capture")
            data = {(b"art", 13): self.art, (b"capture", 19): self.capture}
            with patch.object(gauges, "_swatch", side_effect=lambda _, blob, fmt: data[blob, fmt]):
                return gauges.find({}, archive, "Test", [("dash", self.sub, uv, self.ix)])

    def test_visible_faces_only_preserve_source_and_chase(self):
        panel = self.find()
        sections = cull_sections([self.section], {(0, 0): {1, 2}})
        fit = panel.bind(self.fit, sections)
        self.assertEqual(fit.digital, 1)
        self.assertEqual(fit.digital_displays["provides"], [])
        self.assertEqual(sections[0].subsections[0].indices, [6, 7, 8])
        self.assertEqual(len(self.sub.indices), 9)
        plan = fit.digital_plan
        self.assertEqual((plan.width, plan.height), (512, 512))
        (quad,) = plan.quads
        self.assertEqual(quad.slot, digital_dash.STATIC)
        self.assertEqual(quad.corners, [(2, 0, 0), (4, 0, 0), (5, 0, 0)])
        np.testing.assert_allclose(np.asarray(quad.uvs) * 512, [[2, 2], [10, 10], [2, 10]])
        pixels = np.frombuffer(plan.rgba, np.uint8).reshape(512, 512, 4)
        np.testing.assert_array_equal(pixels[4:6, 4:6], self.art)
        np.testing.assert_array_equal(pixels[6, 4], [0, 0, 0, 255])
        hidden = cull_sections([self.section], {(0, 0): {1}})
        self.assertIs(panel.bind(self.fit, hidden), self.fit)
        self.assertEqual(hidden[0].subsections[0].indices, [6, 7, 8])

    def test_no_capture_evidence_or_wrong_registration(self):
        self.assertIsNone(self.find(width=640))
        self.capture[12, 8] -= 1
        self.assertIsNone(self.find())
        self.capture[12, 8] = 220
        self.xy[:, 1] = 720 - self.xy[:, 1]
        self.assertIsNone(self.find())

    def test_reject_ambiguous_art_or_layer(self):
        for layer in ("", self.reading.replace("{Binding Gear}", "8"), "<Grid/>", self.image + self.reading):
            self.assertIsNone(self.find(layer))
        self.art[0, 0, :3] = [0, 220, 0]
        self.assertIsNone(self.find())

    def test_pointer_layer_never_baked(self):
        pointer = """<Image RenderTransformOrigin="0.5,0.5"><Image.RenderTransform>
            <TransformGroup><RotateTransform Angle="90"/></TransformGroup></Image.RenderTransform></Image>"""
        self.assertIsNone(self.find(pointer.replace('Angle="90"', "")))
        self.assertEqual(self.find(pointer).image, "Mark")

    def test_capture_witness_must_be_inside_mesh(self):
        # The mark is still inside the crop but wholly outside this triangle.
        self.ix = np.array([[1, 2, 3]])
        self.assertIsNone(self.find())
