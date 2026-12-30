"""Literal gauge-layer controls with synthetic premultiplied swatches."""

import math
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
from dsfforza.convert.fh4_gauges.geometry import _hull_for_params
from dsfforza.formats import carbin

_IMAGE = '<Image x:Name="Art" Source="art" Stretch="Fill" Width="2" Height="1" />'
_FUEL_FILL = """
    <ColorAnimationUsingKeyFrames Storyboard.TargetName="Fuel"
            Storyboard.TargetProperty="(Shape.Fill).(SolidColorBrush.Color)">
        <EasingColorKeyFrame KeyTime="0" Value="#FFFF0000"/>
    </ColorAnimationUsingKeyFrames>
"""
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


class SweptBoundsTests(unittest.TestCase):
    def test_exact_quarter_turn_and_interior_extremum(self):
        # The (3, 4) corner crosses +Y strictly inside the sweep.
        args = (0, 0, 3, 4, (0, 0), 1, 1)
        self.assertEqual(_hull_for_params(*args, angles=(0, 90)), (-4, 0, 3, 5))
        self.assertEqual(_hull_for_params(*args, angles=(-90, -90)), (0, -3, 4, 0))
        self.assertEqual(_hull_for_params(*args, angles=(180, -180)), (-5, -5, 5, 5))

    def test_scaled_padded_corners_over_continuous_sweeps(self):
        rng = np.random.default_rng(935)
        sweeps = [(350, 380), (270, 450), (-180, 180), (415, -30), (90, -90), (-230, -303), (17, 17)]
        for lo, hi in [*sweeps, *rng.uniform(-360, 360, (20, 2))]:
            with self.subTest(lo=lo, hi=hi):
                origin = rng.uniform(-0.5, 1.5, 2)
                scale = rng.uniform(-2, 2, 2)
                bounds = np.array(_hull_for_params(15, 9, 40, 20, origin, *scale, angles=(lo, hi), pad=2))
                pivot = (15, 9) + origin * (40, 20)
                corners = (np.array([[13, 7], [57, 7], [57, 31], [13, 31]]) - pivot) * scale
                theta = np.deg2rad(np.linspace(lo, hi, math.ceil(abs(hi - lo) * 10) + 1))
                c, s = np.cos(theta), np.sin(theta)
                points = (pivot + corners @ np.array([[c, s], [-s, c]]).transpose(2, 0, 1)).reshape(-1, 2)
                sampled = np.r_[points.min(axis=0), points.max(axis=0)]
                # An interior extremum lies within half a sample interval of a sample.
                gap = np.linalg.norm(corners, axis=1).max() * (1 - math.cos(math.radians(0.05)))
                excess = (sampled - bounds) * [1, 1, -1, -1]
                self.assertGreaterEqual(excess.min(), -1e-12)
                self.assertLessEqual(excess.max(), gap + 1e-12)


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


def _dg2_synthetic_font():
    """Minimal DG2_LCD font with distinct linear-positive glyph squares for R,1-6 and 8."""
    glyphs = {}
    for idx, ch in enumerate("R1234568"):
        # Distinct horizontal band per character so all 7 gear cells produce unique pixels.
        x0 = 0.55 + 0.05 * idx
        x1 = x0 + 0.15
        y0 = 0.1 + 0.06 * idx
        y1 = y0 + 0.25
        # Two linear positive triangles (u=0, x>0) with v>0 inside the rectangle.
        tri_a = np.array([[x0, y0, 0.0, 1.0], [x1, y0, 0.0, 1.0], [x1, y1, 0.0, 1.0]])
        tri_b = np.array([[x0, y0, 0.0, 1.0], [x1, y1, 0.0, 1.0], [x0, y1, 0.0, 1.0]])
        glyphs[ch] = gauges._Glyph(0.525, np.stack([tri_a, tri_b]))
    return gauges._Font("DG2_LCD", 0.851, glyphs, set())


def _fake_vo3d(gears: int | None, rev: float = -3.5) -> bytes:
    from dsfforza.build.handling import VO3D

    params = {}
    if rev is not None:
        params[275] = rev
    if gears is not None:
        params[282] = float(gears)
        for i in range(max(0, min(gears, 6))):
            params[276 + i] = 3.0 - 0.3 * i
    return VO3D(1, params).build()


class LiveGearIslandTests(unittest.TestCase):
    def setUp(self):
        self.font = _dg2_synthetic_font()
        # Two disjoint islands on the same subsection: left static markings + right gear island.
        self.art = np.full((2, 2, 4), (220, 80, 40, 255), np.uint8)
        self.capture = np.full((360, 640, 1), 28, np.uint8)
        self.capture[12, 8] = 220
        self.xy = np.array(
            [
                # Left static island: x in [14, 22], y in [22, 30]
                [14, 22],
                [22, 22],
                [22, 30],
                [14, 30],
                # Right gear island: x in [798, 914], y in [382, 492] (116x110 -> half-scale 7-cell fit)
                [798, 382],
                [914, 382],
                [914, 492],
                [798, 492],
            ],
            dtype=float,
        )
        self.ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]])
        zero = (0, 0, 0)
        self.section = carbin.Section("dash", zero, zero, zero)
        self.section.lod0_vertices = [carbin.Vertex((i, 0, 0), (), (), zero) for i in range(10)]
        self.sub = carbin.SubSection("interior", 0, 4, (), (self.ix + 1).ravel().tolist())
        self.section.subsections.append(self.sub)
        self.fit = CockpitFit(None, {}, (), (), "", {}, {}, {})

    def _build_xaml(
        self,
        *,
        include_static=True,
        include_startup=True,
        extra_text="",
        font_family="DG2_LCD",
        ctrl_startup=False,
        rto="0.5,0.5",
        target_canvas=False,
        style_ref="{StaticResource TextBlockStyle}",
        visibility=None,
        startup_end_opacity="0",
    ):
        static_img = (
            '<Image x:Name="Mark" Stretch="Fill" Width="2" Height="2" Canvas.Left="16" Canvas.Top="24" '
            'Source="game:/media/cars/TEST/UI/Art.png"/>'
            if include_static
            else ""
        )
        startup = (
            '<Rectangle x:Name="Start_Up_Mask" Fill="Black" Width="1280" Height="720" Opacity="0"/>'
            if include_startup
            else ""
        )
        ctrl = (
            '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding WaterTemp}" '
            'Target="{StaticResource Start Up Animation}"/>'
            if ctrl_startup
            else ""
        )
        startup_trig = (
            ""
            if ctrl_startup
            else '<f:EventFire.FzTriggers xmlns:f="clr-namespace:ForzaUI">'
            '<f:EventFireTrigger Event="StartUp" Storyboard="{StaticResource Start Up Animation}"/>'
            "</f:EventFire.FzTriggers>"
        )
        canvas_ctrl = (
            '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding WaterTemp}" '
            'Target="{StaticResource Canvas Fade}"/>'
            if target_canvas
            else ""
        )
        canvas_anim = (
            """
            <Storyboard x:Key="Canvas Fade">
                <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Text">
                    <EasingDoubleKeyFrame KeyTime="0" Value="1"/>
                </DoubleAnimationUsingKeyFrames>
            </Storyboard>
            """
            if target_canvas
            else ""
        )
        resources = f"""
            <Style x:Key="TextBlockStyle" TargetType="{{x:Type f:FastTextBlock}}" xmlns:f="clr-namespace:ForzaUI">
                <Setter Property="FontFamily" Value="DG2_LCD"/>
                <Setter Property="Foreground" Value="White"/>
            </Style>
            <Storyboard x:Key="Start Up Animation">
                <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Start_Up_Mask">
                    <EasingDoubleKeyFrame KeyTime="0" Value="1"/>
                    <EasingDoubleKeyFrame KeyTime="0:0:1" Value="{startup_end_opacity}"/>
                </DoubleAnimationUsingKeyFrames>
            </Storyboard>
            {canvas_anim}
        """
        rto_attr = f'RenderTransformOrigin="{rto}"' if rto is not None else ""
        vis_attr = f'Visibility="{visibility}"' if visibility is not None else ""
        children = f"""
            {static_img}
            <Canvas x:Name="Text" Canvas.Left="640" Canvas.Top="177" Width="512" Height="311">
                <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Gear" TextAlignment="Center"
                    Text="{{Binding Gear}}" Width="100" FontSize="64" Style="{style_ref}" {rto_attr} {vis_attr}
                    FontFamily="{font_family}" Canvas.Left="149" Canvas.Top="215" Foreground="White">
                    <f:FastTextBlock.RenderTransform>
                        <TransformGroup><ScaleTransform ScaleX="1.2"/></TransformGroup>
                    </f:FastTextBlock.RenderTransform>
                </f:FastTextBlock>
                {extra_text}
            </Canvas>
            {startup}
            {ctrl}
            {canvas_ctrl}
        """
        page = _page(children, resources=resources, background="#FF1C1C1C")
        if startup_trig:
            page.insert(1, ElementTree.fromstring(startup_trig))
        root = page.find("{*}Canvas")
        root.set("Width", "1280")
        root.set("Height", "720")
        return page

    def _find(self, page, *, with_capture=True):
        uv = (self.xy - (0, 720)) / (1280, -720)
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            archive.writestr("UI/art.swatchbin", b"art")
            data = {(b"art", 13): self.art}
            if with_capture:
                archive.writestr("Textures/Gauges/DigitalGaugeCapture.swatchbin", b"capture")
                data[(b"capture", 19)] = self.capture
            with patch.object(gauges, "_swatch", side_effect=lambda _, blob, fmt: data[blob, fmt]):
                return gauges.find({}, archive, "Test", [("dash", self.sub, uv, self.ix)], font=self.font)

    def test_combined_static_and_live_gear_bc3_isolation(self):
        from PIL import Image

        page = self._build_xaml()
        panel = self._find(page)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.static)
        self.assertIsNotNone(panel.gear)
        self.assertEqual(panel.image, "Mark")

        sections = cull_sections([self.section], {(0, 0): {0, 1, 2, 3}})
        fit = panel.bind(self.fit, sections, vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit.digital, 4)
        self.assertEqual(sections[0].subsections, [])
        self.assertEqual(fit.digital_displays["gear"], 1)
        self.assertEqual(fit.digital_displays["image"], "Mark")
        plan = fit.digital_plan
        self.assertEqual(len(plan.quads), 2)
        self.assertEqual([q.slot for q in plan.quads], [digital_dash.STATIC, digital_dash.GEAR])

        # Verify 7 distinct BC3-decoded gear cells and zero cross-cell bleed when mutating unused rows.
        aw, ah = plan.width, plan.height
        rgba1 = np.frombuffer(plan.rgba, np.uint8).reshape(ah, aw, 4).copy()
        dds1 = digital_dash.dxt5_dds(aw, ah, bytearray(rgba1.tobytes()))
        dec1 = np.asarray(Image.open(BytesIO(dds1)).convert("RGB"))

        g = panel.gear
        rgba2 = rgba1.copy()
        occupied = np.zeros(ah, bool)
        for _, b0, b1 in g.cells:
            occupied[b0:b1] = True
        rgba2[~occupied, g.col_x : g.col_x + g.col_w, :3] = (255, 0, 255)
        dds2 = digital_dash.dxt5_dds(aw, ah, bytearray(rgba2.tobytes()))
        dec2 = np.asarray(Image.open(BytesIO(dds2)).convert("RGB"))

        uv16 = g.uv.astype(np.float16).astype(float)
        u0 = int(np.floor(uv16[:, 0].min() * aw)) - 1
        u1 = int(np.ceil(uv16[:, 0].max() * aw)) + 1
        vmin, vmax = uv16[:, 1].min() * ah, uv16[:, 1].max() * ah
        seen = set()
        for i in range(7):
            dv = float(np.float32(i) * np.float32(1.0 / 7.0)) * ah
            r0, r1 = int(np.floor(vmin + dv)) - 1, int(np.ceil(vmax + dv)) + 1
            np.testing.assert_array_equal(dec1[r0:r1, u0:u1], dec2[r0:r1, u0:u1])
            seen.add(dec1[r0:r1, u0:u1].tobytes())
        self.assertEqual(len(seen), 7)

    def test_vo3d_gearbox_validation_rejects_invalid_counts(self):
        from dsfforza.build.handling import VO3D

        page = self._build_xaml()
        panel = self._find(page)
        zero_ratio = VO3D(1, {275: -3.5, 282: 2.0, 276: 2.0, 277: 0.0}).build()
        for bad_vo3d in (_fake_vo3d(0), _fake_vo3d(7), _fake_vo3d(6, rev=0.0), zero_ratio, b"bad"):
            sections = cull_sections([self.section], {(0, 0): {0, 1, 2, 3}})
            fit = panel.bind(self.fit, sections, vo3d_data=bad_vo3d)
            # Static island still binds; live gear island is dropped and left in cabin.
            self.assertEqual(fit.digital, 2)
            self.assertNotIn("gear", fit.digital_displays)
            self.assertEqual(len(sections[0].subsections[0].indices), 6)

    def test_rejects_controlled_mask_and_non_dg2_font(self):
        self.assertIsNone(self._find(self._build_xaml(include_static=False, ctrl_startup=True), with_capture=False))
        self.assertIsNone(self._find(self._build_xaml(include_static=False, font_family="Moire"), with_capture=False))

    def test_literal_ghost_digit_overlay_supported(self):
        ghost = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Ghost" TextAlignment="Center" '
            'Text="8" Width="100" FontSize="64" Style="{StaticResource TextBlockStyle}" '
            'Canvas.Left="149" Canvas.Top="215" Foreground="#FFEE091E" Opacity="0.3"/>'
        )
        panel = self._find(self._build_xaml(include_static=False, extra_text=ghost), with_capture=False)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.gear)
        # Background pixel inside glyph '8' should be tinted above flat backing (28) even on gear 'R'.
        self.assertGreater(int(panel.gear.tiles[0][:, :, 0].max()), 28)

    def test_blit_gear_column_clamps_strictly_to_bc3_block_bounds(self):
        # Construct cells where row_i < b0 (cell 1) and row_i + th > b1 (cell 0) on adjacent BC3 blocks.
        rgba = np.full((512, 512, 4), (11, 22, 33, 255), np.uint8)
        tile_a = np.full((12, 6, 3), (200, 10, 20), np.uint8)
        tile_b = np.full((12, 6, 3), (30, 210, 40), np.uint8)
        gear = gauges._GearIsland(
            "dash",
            self.sub,
            np.array([True]),
            np.zeros((1, 2)),
            col_x=504,
            col_w=8,
            scale=1.0,
            cells=[(0, 0, 8), (7, 8, 16)],
            tiles=[tile_a, tile_b],
        )
        gauges._blit_gear_column(rgba, gear)
        # Cell 0 must occupy strictly [0, 8) without spilling into row 8; cell 1 strictly [8, 16) without touching row 7.
        self.assertTrue((rgba[0:8, 504:512, :3] == (200, 10, 20)).all())
        self.assertTrue((rgba[8:16, 504:512, :3] == (30, 210, 40)).all())
        # Rows >= 16 and columns < 504 remain untouched.
        self.assertTrue((rgba[16:, 504:512, :3] == (11, 22, 33)).all())
        self.assertTrue((rgba[:, :504, :3] == (11, 22, 33)).all())

    def test_gear_island_exception_does_not_drop_valid_static_island(self):
        # Add an unresolvable image overlapping only the right gear island (x=800..900) so _gear_island raises KeyError.
        bad_img = (
            '<Image x:Name="Missing" Stretch="Fill" Width="20" Height="20" Canvas.Left="800" Canvas.Top="400" '
            'Source="game:/media/cars/TEST/UI/DoesNotExist.png"/>'
        )
        page = self._build_xaml(extra_text="")
        root = page.find("{*}Canvas")
        root.append(
            ElementTree.fromstring(
                bad_img.replace("x:Name", 'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" x:Name')
            )
        )
        panel = self._find(page)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.static)
        self.assertEqual(panel.image, "Mark")
        self.assertIsNone(panel.gear)

    def test_read_vfont_valid_and_malformed(self):
        import struct

        def make_vfont(
            *, count=1, pairs=0, pages=1, chunks=1, ascent=0.85, advance=0.5, offset=0, idx=(0, 1, 2), trailer=None
        ):
            verts = np.array([[0.5, 0.0, 0.0, 1.0], [0.9, 0.0, 0.0, 1.0], [0.7, 0.8, 0.0, 1.0]], dtype="<f2").tobytes()
            idxs = struct.pack("<3H", *idx)
            page = struct.pack("<III", ord("1"), 3, 3) + verts + idxs
            hdr = bytearray(196 + count * 28 + 12 * (pairs + 1))
            hdr[:7] = b"DG2_LCD"
            struct.pack_into("<4H", hdr, 128, count, pairs, pages, chunks)
            struct.pack_into("<f", hdr, 144, ascent)
            if count:
                struct.pack_into("<IfHHI", hdr, 196, ord("1"), advance, 3, 3, offset)
            tr = (count, len(page), count) if trailer is None else trailer
            struct.pack_into("<III", hdr, len(hdr) - 12, *tr)
            return bytes(hdr), page

        hdr, page = make_vfont()
        font = gauges.read_vfont(hdr, page)
        self.assertEqual(font.family, "DG2_LCD")
        self.assertIn("1", font.glyphs)
        self.assertEqual(font.glyphs["1"].triangles.shape, (1, 3, 4))

        for bad_hdr, bad_page in [
            (b"short", b""),
            make_vfont(pages=2),
            make_vfont(ascent=0.0),
            make_vfont(offset=4),
            make_vfont(idx=(0, 1, 9)),
            make_vfont(trailer=(1, 999, 1)),
        ]:
            with self.assertRaises(ValueError):
                gauges.read_vfont(bad_hdr, bad_page)

    def test_gear_origin_storyboard_canvas_missing_style_visibility_and_fadein(self):
        # Storyboard targeting ancestor Canvas
        self.assertIsNone(self._find(self._build_xaml(include_static=False, target_canvas=True), with_capture=False))
        # Default origin is (0,0). At ScaleX=1.2, moving the pivot from 50 to 0
        # moves the glyph right by (1.2 - 1) * 50 = 10 Canvas pixels.
        centred, default, zero = (
            self._find(self._build_xaml(include_static=False, rto=rto), with_capture=False).gear
            for rto in ("0.5,0.5", None, "0,0")
        )
        np.testing.assert_array_equal(default.tiles[0], zero.tiles[0])

        def first_ink(gear):
            return np.nonzero(gear.tiles[0][..., 0] > 28)[1].min()

        self.assertEqual(first_ink(default) - first_ink(centred), 10 * centred.scale)
        # Missing StaticResource style key
        self.assertIsNone(
            self._find(
                self._build_xaml(include_static=False, style_ref="{StaticResource MissingStyle}"), with_capture=False
            )
        )
        # Non-Visible Visibility attribute
        self.assertIsNone(
            self._find(self._build_xaml(include_static=False, visibility="Collapsed"), with_capture=False)
        )
        # Startup storyboard ending at non-zero opacity on Opacity="0" mask
        self.assertIsNone(
            self._find(self._build_xaml(include_static=False, startup_end_opacity="1"), with_capture=False)
        )

    def test_rejects_off_crop_transformed_or_storyboard_animated_elements(self):
        # #1063: _eval_rect, _eval_image, and _eval_text must not trust static outside-crop
        # bounds when an element has a RenderTransform or geometry Storyboard that can move it
        # into the gear crop (x=798..914, y=382..492), while keeping safe off-crop needles and
        # strictly axis-separated bars (MX-5 Needle_Fuel, F430/MC12 Fuel_Fill).
        def with_extra(node_xml, sb_xml=""):
            page = self._build_xaml(include_static=False)
            root = page.find("{*}Canvas")
            if sb_xml:
                res = page.find("{*}Page.Resources")
                sb_el = ElementTree.fromstring(
                    sb_xml.replace(
                        "<Storyboard",
                        '<Storyboard xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
                        'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"',
                    )
                )
                res.append(sb_el)
                sb_key = sb_el.get("{http://schemas.microsoft.com/winfx/2006/xaml}Key")
                if sb_key:
                    root.append(
                        ElementTree.fromstring(
                            '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Fuel}" '
                            f'Target="{{StaticResource {sb_key}}}"/>'
                        )
                    )
            root.append(
                ElementTree.fromstring(
                    node_xml.replace(
                        "<",
                        "<",
                        1,
                    )
                )
            )
            return page

        ns_attrs = (
            'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" '
            'xmlns:f="clr-namespace:ForzaUI"'
        )
        # 1. Rectangle translated into the gear crop by RenderTransform -> rejected.
        rect_xform = (
            f'<Rectangle {ns_attrs} x:Name="MovedRect" Fill="Red" Canvas.Left="0" Canvas.Top="400" Width="50" Height="50">'
            '<Rectangle.RenderTransform><TranslateTransform X="820"/></Rectangle.RenderTransform></Rectangle>'
        )
        self.assertIsNone(self._find(with_extra(rect_xform), with_capture=False))

        # 2. Rectangle with rest box outside crop targeted by Canvas.Left Storyboard -> rejected.
        rect_anim = f'<Rectangle {ns_attrs} x:Name="AnimRect" Fill="Red" Canvas.Left="0" Canvas.Top="400" Width="50" Height="50"/>'
        sb_rect = (
            '<Storyboard x:Key="MoveRect"><DoubleAnimation Storyboard.TargetName="AnimRect" '
            'Storyboard.TargetProperty="(Canvas.Left)" To="820"/></Storyboard>'
        )
        self.assertIsNone(self._find(with_extra(rect_anim, sb_rect), with_capture=False))

        # 3. Image with RenderTransform targeted by TranslateTransform.X Storyboard -> rejected.
        img_xform_anim = (
            f'<Image {ns_attrs} x:Name="SlideNeedle" Source="game:/media/cars/TEST/UI/Art.png" Stretch="Fill" '
            'Canvas.Left="10" Canvas.Top="400" Width="10" Height="10" RenderTransformOrigin="0.5,0.5">'
            '<Image.RenderTransform><TransformGroup><RotateTransform Angle="10"/><TranslateTransform/></TransformGroup>'
            "</Image.RenderTransform></Image>"
        )
        sb_img_slide = (
            '<Storyboard x:Key="Slide"><DoubleAnimation Storyboard.TargetName="SlideNeedle" '
            'Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[1].(TranslateTransform.X)" To="820"/></Storyboard>'
        )
        self.assertIsNone(self._find(with_extra(img_xform_anim, sb_img_slide), with_capture=False))

        # 4. Untransformed Image targeted by Canvas.Left Storyboard -> rejected.
        img_anim = (
            f'<Image {ns_attrs} x:Name="AnimImg" Source="game:/media/cars/TEST/UI/Art.png" Stretch="Fill" '
            'Canvas.Left="10" Canvas.Top="400" Width="10" Height="10"/>'
        )
        sb_img_left = (
            '<Storyboard x:Key="MoveImg"><DoubleAnimation Storyboard.TargetName="AnimImg" '
            'Storyboard.TargetProperty="(Canvas.Left)" To="820"/></Storyboard>'
        )
        self.assertIsNone(self._find(with_extra(img_anim, sb_img_left), with_capture=False))

        # 5. Off-crop FastTextBlock targeted by Canvas.Left Storyboard -> rejected.
        txt_anim = (
            f'<f:FastTextBlock {ns_attrs} x:Name="AnimText" Text="0" Canvas.Left="10" Canvas.Top="10" '
            'Width="40" FontSize="20" FontFamily="DG2_LCD" Foreground="White"/>'
        )
        sb_txt = (
            '<Storyboard x:Key="MoveTxt"><DoubleAnimation Storyboard.TargetName="AnimText" '
            'Storyboard.TargetProperty="(Canvas.Left)" To="820"/></Storyboard>'
        )
        self.assertIsNone(self._find(with_extra(txt_anim, sb_txt), with_capture=False))

        # 6. Positive controls: pure RotateTransform.Angle needle proven outside crop for all
        # angles (MX-5 Needle_Fuel) and Y-separated X-only bar (F430/MC12 Fuel_Fill) stay accepted.
        sb_img_rot = (
            '<Storyboard x:Key="Rot"><DoubleAnimation Storyboard.TargetName="SlideNeedle" '
            'Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[0].(RotateTransform.Angle)" To="180"/></Storyboard>'
        )
        self.assertIsNotNone(self._find(with_extra(img_xform_anim, sb_img_rot), with_capture=False))

        fuel_bar = (
            f'<Rectangle {ns_attrs} x:Name="Fuel_Fill" Fill="#FF8AC90D" Canvas.Left="22" Canvas.Top="600" '
            'Width="20" Height="50" RenderTransformOrigin="0.5,0.5">'
            "<Rectangle.RenderTransform><TransformGroup><ScaleTransform/><TranslateTransform/></TransformGroup>"
            "</Rectangle.RenderTransform></Rectangle>"
        )
        sb_fuel = (
            '<Storyboard x:Key="Fuel"><DoubleAnimation Storyboard.TargetName="Fuel_Fill" '
            'Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[0].(ScaleTransform.ScaleX)" To="5"/>'
            '<DoubleAnimation Storyboard.TargetName="Fuel_Fill" '
            'Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[1].(TranslateTransform.X)" To="50"/></Storyboard>'
        )
        self.assertIsNotNone(self._find(with_extra(fuel_bar, sb_fuel), with_capture=False))

    def _make_font(self, family: str, *, curved: bool = False):
        glyphs = {}
        for idx, ch in enumerate("R1234568KM/H"):
            x0 = 0.55 + 0.03 * idx
            x1 = x0 + 0.25
            y0 = 0.08 + 0.04 * idx
            y1 = y0 + 0.35
            if curved:
                # Negative x encodes sign=-1 in VS 0x5b0fbc0; interior is d = (v - u^2) * (-1) = u^2 - v > 0.
                # Vertex (x1, y0) has (u=1, v=0) -> d=+1; (x0, y0) has (u=0, v=0); (x0, y1) has (u=0, v=1) -> d=-1.
                tri_a = np.array([[-x0, y0, 0.0, 0.0], [-x1, y0, 1.0, 0.0], [-x1, y1, 1.0, 0.5]])
                tri_b = np.array([[-x0, y0, 0.0, 0.0], [-x1, y1, 1.0, 0.5], [-x0, y1, 0.0, 1.0]])
            else:
                tri_a = np.array([[x0, y0, 0.0, 1.0], [x1, y0, 0.0, 1.0], [x1, y1, 0.0, 1.0]])
                tri_b = np.array([[x0, y0, 0.0, 1.0], [x1, y1, 0.0, 1.0], [x0, y1, 0.0, 1.0]])
            glyphs[ch] = gauges._Glyph(0.55, np.stack([tri_a, tri_b]))
        return gauges._Font(family, 0.851, glyphs, set())

    def _find_with_fonts(self, page, all_fonts):
        uv = (self.xy - (0, 720)) / (1280, -720)
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            archive.writestr("UI/art.swatchbin", b"art")
            data = {(b"art", 13): self.art}
            with patch.object(gauges, "_swatch", side_effect=lambda _, blob, fmt: data[blob, fmt]):
                return gauges.find({}, archive, "Test", [("dash", self.sub, uv, self.ix)], font=all_fonts)

    def test_loop_blinn_curved_vfont_and_multi_font_dispatch(self):
        # Direct Loop-Blinn evaluation on a single concave curved triangle (sign=-1, d = u^2 - v).
        moire = self._make_font("Moire", curved=True)
        cov = gauges._vfont_coverage(
            moire,
            "1",
            (800, 400, 880, 480),
            left=789,
            top=392,
            width=100,
            size=64,
            align="Center",
            scale_x=1.0,
            opacity=1.0,
            scale=1.0,
        )
        # Curved triangle splits into strictly lit (u^2 > v) and strictly dark (u^2 < v) regions with smooth AA edge.
        self.assertTrue((cov > 0.99).any())
        self.assertTrue(((cov > 0.05) & (cov < 0.95)).any())

        dg4 = self._make_font("DG4_PF_Ronda_Seven")
        dg5 = self._make_font("DG5_QuartzMS")
        dg1 = self._make_font("DG1_Arial")
        renderable = {"DG2_LCD": self.font, "Moire": moire, "DG4_PF_Ronda_Seven": dg4, "DG5_QuartzMS": dg5}
        all_fonts = {**renderable, "DG1_Arial": dg1}

        for family in ("Moire", "DG4_PF_Ronda_Seven", "DG5_QuartzMS"):
            page = self._build_xaml(include_static=False, font_family=family)
            panel = self._find_with_fonts(page, all_fonts)
            self.assertIsNotNone(panel, family)
            self.assertEqual(panel.gear.font, family)
            sections = cull_sections([self.section], {(0, 0): {2, 3}})
            fit = panel.bind(self.fit, sections, vo3d_data=_fake_vo3d(6))
            self.assertEqual(fit.digital_displays["source"], f"FH4 {family} live gear")
            self.assertEqual(fit.digital_displays["gear_island"]["font"], family)
            self.assertEqual(len({t.tobytes() for t in panel.gear.tiles}), 7)

        # DG1_Arial remains excluded on-crop even when loaded for off-crop bounds.
        dg1_page = self._build_xaml(include_static=False, font_family="DG1_Arial")
        self.assertIsNone(self._find_with_fonts(dg1_page, all_fonts))

    def test_panel_zindex_ordering_and_non_integer_rejection(self):
        # Put an opaque backing Rectangle AFTER Text_Gear in document order, but with lower Panel.ZIndex.
        page = self._build_xaml(include_static=False)
        text_canvas = page.find(".//{*}Canvas[@{http://schemas.microsoft.com/winfx/2006/xaml}Name='Text']")
        gear_tb = text_canvas.find("{*}FastTextBlock")
        gear_tb.set("Panel.ZIndex", "2")
        bg_rect = ElementTree.fromstring(
            '<Rectangle xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'Fill="#FF081020" Canvas.Left="0" Canvas.Top="0" Width="512" Height="311" Panel.ZIndex="1"/>'
        )
        text_canvas.append(bg_rect)
        panel = self._find(page, with_capture=False)
        self.assertIsNotNone(panel)
        self.assertEqual(len({t.tobytes() for t in panel.gear.tiles}), 7)
        # Corner pixel reflects the ZIndex=1 backing colour (8, 16, 32), while glyph is drawn on top.
        np.testing.assert_array_equal(panel.gear.tiles[0][0, 0], [8, 16, 32])

        # Non-integer ZIndex must be rejected.
        bg_rect.set("Panel.ZIndex", "1.5")
        self.assertIsNone(self._find(page, with_capture=False))

    def test_scaled_rectangle_backing_noop_fill_and_empty_path(self):
        page = self._build_xaml(include_static=False)
        root = page.find("{*}Canvas")
        # Insert scaled backing Rectangle (covers crop via ScaleX=2, ScaleY=2 about 0.5,0.5) before Text.
        scaled_bg = ElementTree.fromstring(
            '<Rectangle xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'Fill="#FF103050" Canvas.Left="820" Canvas.Top="400" Width="80" Height="80" RenderTransformOrigin="0.5,0.5">'
            '<Rectangle.RenderTransform><TransformGroup><ScaleTransform ScaleX="2" ScaleY="2"/></TransformGroup>'
            "</Rectangle.RenderTransform></Rectangle>"
        )
        # Identical-colour fractional-edge Rectangle over that uniform buffer is a clean no-op.
        noop_rect = ElementTree.fromstring(
            '<Rectangle xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'Fill="#FF103050" Canvas.Left="810.3" Canvas.Top="410.7" Width="40.2" Height="40.4"/>'
        )
        # Zero-size unstroked Blend Path artefact (Stretch="Fill") is ignored.
        empty_path = ElementTree.fromstring(
            '<Path xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'Data="M-32,608" Stretch="Fill" Fill="White" Canvas.Left="-32" Canvas.Top="608" Width="0" Height="0"/>'
        )
        root.insert(0, scaled_bg)
        root.insert(1, noop_rect)
        root.insert(2, empty_path)
        panel = self._find(page, with_capture=False)
        self.assertIsNotNone(panel)
        np.testing.assert_array_equal(panel.gear.tiles[0][0, 0], [16, 48, 80])

        # Filled Path without Stretch="Fill" (default Stretch="None") can render outside 0x0 -> rejected.
        del empty_path.attrib["Stretch"]
        self.assertIsNone(self._find(page, with_capture=False))
        empty_path.set("Stretch", "None")
        self.assertIsNone(self._find(page, with_capture=False))

        # On-crop stroked Path must be rejected even with Stretch="Fill" and 0x0 size.
        empty_path.set("Stretch", "Fill")
        empty_path.set("Stroke", "White")
        empty_path.set("Canvas.Left", "820")
        empty_path.set("Canvas.Top", "420")
        self.assertIsNone(self._find(page, with_capture=False))

    def test_animated_off_crop_bounds_and_in_crop_rejection(self):
        page = self._build_xaml(include_static=False)
        root = page.find("{*}Canvas")
        res = page.find("{*}Page.Resources")
        bar = ElementTree.fromstring(
            '<Rectangle xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" '
            'x:Name="Fuel_Bar" Fill="White" Canvas.Left="100" Canvas.Top="400" Width="40" Height="20"/>'
        )
        root.append(bar)
        root.append(
            ElementTree.fromstring(
                '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Fuel}" '
                'Target="{StaticResource Fuel Anim}"/>'
            )
        )
        sb = ElementTree.fromstring(
            '<Storyboard xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" x:Key="Fuel Anim">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Fuel_Bar" '
            'Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[3].(TranslateTransform.X)">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="200"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        res.append(sb)
        # Keyframes x in [100..340] stay well outside gear crop [796..916].
        self.assertIsNotNone(self._find(page, with_capture=False))

        # Moving second keyframe to X=720 pushes Fuel_Bar into the gear crop -> rejected.
        sb.findall(".//{*}EasingDoubleKeyFrame")[-1].set("Value", "720")
        self.assertIsNone(self._find(page, with_capture=False))

        # Unknown animated property on an off-crop target -> rejected.
        sb.findall(".//{*}EasingDoubleKeyFrame")[-1].set("Value", "200")
        sb.find(".//{*}DoubleAnimationUsingKeyFrames").set("Storyboard.TargetProperty", "(UIElement.Clip)")
        self.assertIsNone(self._find(page, with_capture=False))

    def test_fill_color_keyframes_only_exempt_from_off_crop_bounds(self):
        page = self._build_xaml(include_static=False)
        sample = _page(
            '<Rectangle x:Name="Fuel" Fill="White" Canvas.Left="750" Canvas.Top="400" Width="20" Height="20"/>',
            resources=f'<Storyboard x:Key="Fuel">{_FUEL_FILL}</Storyboard>',
        )
        bar = sample.find(".//{*}Rectangle")
        sb = sample.find(".//{*}Storyboard")
        page.find("{*}Canvas").append(bar)
        page.find("{*}Canvas").append(
            ElementTree.fromstring(
                '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Fuel}" '
                'Target="{StaticResource Fuel}"/>'
            )
        )
        page.find("{*}Page.Resources").append(sb)
        color = sb[0]
        fill = color.get("Storyboard.TargetProperty")
        self.assertIsNotNone(self._find(page, with_capture=False))

        # The gear crop starts at x=796. An intersecting fill still needs a colour evaluator.
        bar.set("Canvas.Left", "780")
        self.assertIsNone(self._find(page, with_capture=False))
        bar.set("Canvas.Left", "750")
        width = ElementTree.SubElement(
            sb, gauges._UI + "DoubleAnimation", {"Storyboard.TargetName": "Fuel", "Storyboard.TargetProperty": "Width"}
        )
        for order in ((color, width), (width, color)):
            sb[:] = order
            width.set("To", "40")
            self.assertIsNotNone(self._find(page, with_capture=False))
            width.set("To", "50")
            self.assertIsNone(self._find(page, with_capture=False))
            width.set("Storyboard.TargetProperty", "(UIElement.Clip)")
            self.assertIsNone(self._find(page, with_capture=False))
            width.set("Storyboard.TargetProperty", "Width")

        sb.remove(width)
        color.set("Storyboard.TargetProperty", "(UIElement.Effect).(local:TintEffect.Tint)")
        self.assertIsNone(self._find(page, with_capture=False))
        color.set("Storyboard.TargetProperty", fill)
        color.tag = gauges._UI + "DoubleAnimationUsingKeyFrames"
        self.assertIsNone(self._find(page, with_capture=False))

    def test_hardening_unsized_image_opacity_repeat_and_text_checks(self):
        # 1. Unsized off-crop Image (Width=0) must be rejected.
        page = self._build_xaml(include_static=False)
        root = page.find("{*}Canvas")
        root.append(
            ElementTree.fromstring(
                '<Image xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
                'Canvas.Left="10" Canvas.Top="10" Width="0" Height="20" Source="art"/>'
            )
        )
        self.assertIsNone(self._find(page, with_capture=False))

        # 2. Unparenthesized "Opacity" fade-in, AutoReverse="True", and RepeatBehavior="Forever" reject Opacity="0" mask.
        for kind in ("unparen", "autoreverse", "repeat"):
            p = self._build_xaml(include_static=False)
            sb = p.find(".//{*}Storyboard")
            tr = sb.find("{*}DoubleAnimationUsingKeyFrames")
            if kind == "unparen":
                tr.set("Storyboard.TargetProperty", "Opacity")
                tr.findall("{*}EasingDoubleKeyFrame")[-1].set("Value", "1")
            elif kind == "autoreverse":
                sb.set("AutoReverse", "True")
            else:
                tr.set("RepeatBehavior", "Forever")
            self.assertIsNone(self._find(p, with_capture=False))

        # 3. Off-crop text with non-DG FontFamily rejected.
        bad_font = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" '
            'FontFamily="Arial" Canvas.Left="10" Canvas.Top="10" Width="80" FontSize="24"/>'
        )
        self.assertIsNone(self._find(self._build_xaml(include_static=False, extra_text=bad_font), with_capture=False))

        # 4. Off-crop text with SkewTransform before ScaleTransform rejected.
        bad_order = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" '
            'FontFamily="DG2_LCD" Canvas.Left="10" Canvas.Top="10" Width="80" FontSize="24" RenderTransformOrigin="0.5,0.5">'
            "<f:FastTextBlock.RenderTransform><TransformGroup>"
            '<SkewTransform AngleX="-10"/><ScaleTransform ScaleX="1.1"/>'
            "</TransformGroup></f:FastTextBlock.RenderTransform></f:FastTextBlock>"
        )
        self.assertIsNone(self._find(self._build_xaml(include_static=False, extra_text=bad_order), with_capture=False))

        # 5. Off-crop centered literal text uses exact .vfont advance bounds: short label passes, long label overlapping crop fails.
        dg2_ext = self._make_font("DG2_LCD")
        short_lit = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="KM/H" TextAlignment="Center" '
            'FontFamily="DG2_LCD" Canvas.Left="0" Canvas.Top="215" Width="100" FontSize="20"/>'
        )
        self.assertIsNotNone(
            self._find_with_fonts(self._build_xaml(include_static=False, extra_text=short_lit), {"DG2_LCD": dg2_ext})
        )
        long_lit = short_lit.replace('Text="KM/H"', 'Text="KM/HKM/HKM/HKM/HKM/H"')
        self.assertIsNone(
            self._find_with_fonts(self._build_xaml(include_static=False, extra_text=long_lit), {"DG2_LCD": dg2_ext})
        )

        # 6. Off-crop text with ScaleY > 1 uses exact Height envelope: tall Height reaching crop is rejected.
        sy_safe = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" '
            'FontFamily="DG2_LCD" Canvas.Left="149" Canvas.Top="50" Width="80" Height="20" FontSize="20" RenderTransformOrigin="0.5,0.5">'
            '<f:FastTextBlock.RenderTransform><TransformGroup><ScaleTransform ScaleY="1.5"/></TransformGroup>'
            "</f:FastTextBlock.RenderTransform></f:FastTextBlock>"
        )
        self.assertIsNotNone(self._find(self._build_xaml(include_static=False, extra_text=sy_safe), with_capture=False))
        sy_hit = sy_safe.replace('Canvas.Top="50"', 'Canvas.Top="180"').replace('Height="20"', 'Height="60"')
        self.assertIsNone(self._find(self._build_xaml(include_static=False, extra_text=sy_hit), with_capture=False))

    def test_rejects_by_additive_cumulative_easing_and_keyspline_animations(self):
        ns = 'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"'
        prop = "(UIElement.RenderTransform).(TransformGroup.Children)[3].(TranslateTransform.X)"
        bad_tracks = [
            f'<DoubleAnimation Storyboard.TargetName="Fuel_Bar" Storyboard.TargetProperty="{prop}" By="50"/>',
            f'<DoubleAnimation Storyboard.TargetName="Fuel_Bar" Storyboard.TargetProperty="{prop}" To="50" IsAdditive="True"/>',
            f'<DoubleAnimation Storyboard.TargetName="Fuel_Bar" Storyboard.TargetProperty="{prop}" To="50" IsCumulative="True"/>',
            f'<DoubleAnimation Storyboard.TargetName="Fuel_Bar" Storyboard.TargetProperty="{prop}" To="50">'
            "<DoubleAnimation.EasingFunction><BackEase/></DoubleAnimation.EasingFunction></DoubleAnimation>",
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Fuel_Bar" Storyboard.TargetProperty="{prop}">'
            '<SplineDoubleKeyFrame KeyTime="0:0:1" Value="50" KeySpline="0,2 1,2"/></DoubleAnimationUsingKeyFrames>',
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Fuel_Bar" Storyboard.TargetProperty="{prop}">'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="50"><EasingDoubleKeyFrame.EasingFunction>'
            "<BackEase/></EasingDoubleKeyFrame.EasingFunction></EasingDoubleKeyFrame></DoubleAnimationUsingKeyFrames>",
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Fuel_Bar" Storyboard.TargetProperty="{prop}">'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="50" EasingFunction="{StaticResource Ease}"/>'
            "</DoubleAnimationUsingKeyFrames>",
        ]
        for track in bad_tracks:
            page = self._build_xaml(include_static=False)
            page.find("{*}Canvas").append(
                ElementTree.fromstring(
                    f'<Rectangle {ns} x:Name="Fuel_Bar" Fill="White" Canvas.Left="100" Canvas.Top="400" Width="40" Height="20"/>'
                )
            )
            page.find("{*}Canvas").append(
                ElementTree.fromstring(
                    '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Fuel}" '
                    'Target="{StaticResource Bad}"/>'
                )
            )
            page.find("{*}Page.Resources").append(
                ElementTree.fromstring(f'<Storyboard {ns} x:Key="Bad">{track}</Storyboard>')
            )
            self.assertIsNone(self._find(page, with_capture=False), track)

    def test_nested_rotating_bar_clears_or_crosses_gear_crop(self):
        # Two Canvas offsets plus translation put the pivot at (730, 420).
        # The scaled 100-pixel bar reaches x=796 only on the rightward sweep,
        # even though the endpoints of both sweeps miss the gear crop.
        def find(start, end, base, *, direct=False):
            page = self._build_xaml(
                include_static=False,
                extra_text=f"""
                <Canvas Canvas.Left="60" Canvas.Top="243">
                  <Rectangle x:Name="Bar" Width="50" Height="4" Fill="White">
                    <Rectangle.RenderTransform><TransformGroup>
                      <ScaleTransform ScaleX="2"/>
                      <RotateTransform Angle="{base}"/>
                      <TranslateTransform X="30"/>
                    </TransformGroup></Rectangle.RenderTransform>
                  </Rectangle>
                </Canvas>""",
            )
            resources = _page(
                "",
                resources=f"""
                <Storyboard x:Key="Sweep">
                  <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Bar"
                      Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[1].(RotateTransform.Angle)">
                    <LinearDoubleKeyFrame KeyTime="0" Value="{start}"/>
                    <LinearDoubleKeyFrame KeyTime="0:0:1" Value="{end}"/>
                  </DoubleAnimationUsingKeyFrames>
                </Storyboard>""",
            )
            if direct:
                page.find(".//{*}RotateTransform").set(gauges._X + "Name", "Pivot")
                track = resources.find(".//{*}DoubleAnimationUsingKeyFrames")
                track.set("Storyboard.TargetName", "Pivot")
                track.set("Storyboard.TargetProperty", "Angle")
            page.find("{*}Page.Resources").extend(resources.find("{*}Page.Resources"))
            page.find("{*}Canvas").append(
                ElementTree.fromstring(
                    '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding WaterTemp}" '
                    'Target="{StaticResource Sweep}"/>'
                )
            )
            return self._find(page, with_capture=False)

        self.assertIsNotNone(find(90, 270, 90))
        self.assertIsNone(find(90, -90, 90))
        self.assertIsNone(find(90, 270, 0))  # Base pose intersects.
        self.assertIsNone(find(90, -90, 90, direct=True))

    def test_rejects_unsupported_transform_groups(self):
        ns = 'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"'
        # Animated elements still require the strict Blend Scale->Skew->Rotate->Translate TransformGroup.
        bad_groups = [
            "<TransformGroup><TranslateTransform/><ScaleTransform/></TransformGroup>",
            "<TransformGroup><RotateTransform/><ScaleTransform/></TransformGroup>",
            '<TransformGroup><TranslateTransform X="10"/><TranslateTransform X="20"/></TransformGroup>',
            '<TransformGroup><ScaleTransform ScaleX="1"/><ScaleTransform ScaleX="1"/></TransformGroup>',
            '<TransformGroup><RotateTransform/><MatrixTransform Matrix="1,0,0,1,720,0"/></TransformGroup>',
            "<TransformGroup><TransformGroup><RotateTransform/></TransformGroup></TransformGroup>",
        ]
        for group in bad_groups:
            page = self._build_xaml(include_static=False)
            page.find("{*}Canvas").append(
                ElementTree.fromstring(
                    f'<Rectangle {ns} x:Name="Bar" Fill="White" Canvas.Left="100" Canvas.Top="400" Width="40" Height="20">'
                    f"<Rectangle.RenderTransform>{group}</Rectangle.RenderTransform></Rectangle>"
                )
            )
            page.find("{*}Canvas").append(
                ElementTree.fromstring(
                    '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Fuel}" '
                    'Target="{StaticResource AnimBar}"/>'
                )
            )
            page.find("{*}Page.Resources").append(
                ElementTree.fromstring(
                    f'<Storyboard {ns} x:Key="AnimBar"><DoubleAnimation Storyboard.TargetName="Bar" '
                    'Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[0].(RotateTransform.Angle)" '
                    'To="45"/></Storyboard>'
                )
            )
            self.assertIsNone(self._find(page, with_capture=False), group)

    def test_stroked_rectangle_off_crop_animated_width_and_on_crop_inset(self):
        ns = 'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"'
        # WPF Rectangle.Stroke is strictly inset inside [0, W] x [0, H] (no outward stroke overhang).
        # Gear crop x starts at 797 at native 1.0x (796 at 0.5x). Off-crop stroked Rectangle at Left=760
        # with StrokeThickness=10: Width=34 -> 794 <= 796 (safe), Width=38 -> 798 > 797 (rejected).
        for anim_w, expected_ok in ((34, True), (38, False)):
            page = self._build_xaml(include_static=False)
            page.find("{*}Canvas").append(
                ElementTree.fromstring(
                    f'<Rectangle {ns} x:Name="Bar" Fill="White" Stroke="White" StrokeThickness="10" '
                    'Canvas.Left="760" Canvas.Top="400" Width="20" Height="20"/>'
                )
            )
            page.find("{*}Canvas").append(
                ElementTree.fromstring(
                    '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Fuel}" '
                    'Target="{StaticResource Grow}"/>'
                )
            )
            page.find("{*}Page.Resources").append(
                ElementTree.fromstring(
                    f'<Storyboard {ns} x:Key="Grow"><DoubleAnimation Storyboard.TargetName="Bar" '
                    f'Storyboard.TargetProperty="Width" To="{anim_w}"/></Storyboard>'
                )
            )
            res = self._find(page, with_capture=False)
            if expected_ok:
                self.assertIsNotNone(res)
            else:
                self.assertIsNone(res)

        # On-crop Rectangle with mismatched Fill and inset Stroke is now supported (Part 9C) and
        # renders the interior fill (#FF103050) away from the 1-px inset border.
        page = self._build_xaml(include_static=False)
        page.find("{*}Canvas").insert(
            0,
            ElementTree.fromstring(
                f'<Rectangle {ns} Fill="#FF103050" Stroke="White" Canvas.Left="780" Canvas.Top="370" Width="150" Height="150"/>'
            ),
        )
        res_stroked = self._find(page, with_capture=False)
        self.assertIsNotNone(res_stroked)
        self.assertEqual(tuple(res_stroked.gear.tiles[0][0, 0]), (0x10, 0x30, 0x50))

        # Unsupported stroke properties (e.g. StrokeDashArray) still fail closed.
        page = self._build_xaml(include_static=False)
        page.find("{*}Canvas").insert(
            0,
            ElementTree.fromstring(
                f'<Rectangle {ns} Fill="#FF103050" Stroke="White" StrokeDashArray="2 2" '
                'Canvas.Left="780" Canvas.Top="370" Width="150" Height="150"/>'
            ),
        )
        self.assertIsNone(self._find(page, with_capture=False))

        # Negative Width / Height rectangles must be rejected.
        for dims in ('Width="-10" Height="20"', 'Width="20" Height="-10"'):
            page = self._build_xaml(include_static=False)
            page.find("{*}Canvas").append(
                ElementTree.fromstring(f'<Rectangle {ns} Fill="White" Canvas.Left="10" Canvas.Top="400" {dims}/>')
            )
            self.assertIsNone(self._find(page, with_capture=False), dims)

    def test_rejects_radius_and_unsupported_wpf_attributes(self):
        ns = 'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"'
        # Rounded on-crop Rectangle over different backing is rejected.
        page = self._build_xaml(include_static=False)
        page.find("{*}Canvas").insert(
            0,
            ElementTree.fromstring(
                f'<Rectangle {ns} Fill="#FF103050" RadiusX="8" Canvas.Left="780" Canvas.Top="370" Width="150" Height="150"/>'
            ),
        )
        self.assertIsNone(self._find(page, with_capture=False))

        # Attribute-form RenderTransform, LayoutTransform, Clip, Margin, Canvas.Right, Canvas.Bottom, Style rejected.
        bad_attrs = [
            'RenderTransform="1,0,0,1,800,0"',
            'LayoutTransform="1,0,0,1,0,0"',
            'Clip="M0,0 L10,10"',
            'Margin="800,0,0,0"',
            'Canvas.Right="10"',
            'Canvas.Bottom="10"',
            'Style="{StaticResource TextBlockStyle}"',
        ]
        for attr in bad_attrs:
            # Off-crop Rectangle
            p1 = self._build_xaml(include_static=False)
            p1.find("{*}Canvas").append(
                ElementTree.fromstring(
                    f'<Rectangle {ns} Fill="White" Canvas.Left="10" Canvas.Top="400" Width="20" Height="20" {attr}/>'
                )
            )
            self.assertIsNone(self._find(p1, with_capture=False), f"Rectangle {attr}")

            # Off-crop Image
            p2 = self._build_xaml(include_static=False)
            p2.find("{*}Canvas").append(
                ElementTree.fromstring(
                    f'<Image {ns} Stretch="Fill" Source="art" Canvas.Left="10" Canvas.Top="400" Width="20" Height="20" {attr}/>'
                )
            )
            self.assertIsNone(self._find(p2, with_capture=False), f"Image {attr}")

            # Ancestor Canvas
            p3 = self._build_xaml(include_static=False)
            p3.find("{*}Canvas").append(ElementTree.fromstring(f'<Canvas {ns} Width="20" Height="20" {attr}/>'))
            self.assertIsNone(self._find(p3, with_capture=False), f"Canvas {attr}")

        # Unsupported attributes on FastTextBlock (excluding Style which is supported).
        for attr in bad_attrs[:-1]:
            extra = (
                f'<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{{Binding Speed}}" FontFamily="DG2_LCD" '
                f'Canvas.Left="10" Canvas.Top="10" Width="40" FontSize="20" {attr}/>'
            )
            self.assertIsNone(
                self._find(self._build_xaml(include_static=False, extra_text=extra), with_capture=False),
                f"FastTextBlock {attr}",
            )

    def test_mixed_sign_loop_blinn_gradient_and_text_skew_align_children(self):
        # 1. Mixed-sign triangle (x>0 and x<0 on same triangle, u=0, v=1 -> d = sign) evaluates analytic grad(s) smoothly.
        tri = np.array([[0.55, 0.0, 0.0, 1.0], [-0.96, 0.0, 0.0, 1.0], [0.55, 0.8, 0.0, 1.0]])
        mixed_font = gauges._Font("Moire", 0.851, {"1": gauges._Glyph(0.5, tri[None, ...])}, set())
        cov = gauges._vfont_coverage(
            mixed_font,
            "1",
            (800, 400, 880, 480),
            left=789,
            top=392,
            width=100,
            size=64,
            align="Center",
            scale_x=1.0,
            opacity=1.0,
            scale=1.0,
        )
        self.assertTrue(((cov > 0.05) & (cov < 0.95)).any())

        # 2. Tall skewed off-crop FastTextBlock reaching crop via Height * tan(AngleX) is rejected.
        skew_hit = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" TextAlignment="Right" '
            'FontFamily="DG2_LCD" Canvas.Left="0" Canvas.Top="215" Width="100" Height="300" FontSize="20" '
            'RenderTransformOrigin="0.5,0.5"><f:FastTextBlock.RenderTransform><TransformGroup>'
            '<SkewTransform AngleX="35"/></TransformGroup></f:FastTextBlock.RenderTransform></f:FastTextBlock>'
        )
        self.assertIsNone(self._find(self._build_xaml(include_static=False, extra_text=skew_hit), with_capture=False))

        # 3. Off-crop literal FastTextBlock with unknown TextAlignment="Justify" is rejected.
        dg2_ext = self._make_font("DG2_LCD")
        justify_lit = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="KM/H" TextAlignment="Justify" '
            'FontFamily="DG2_LCD" Canvas.Left="0" Canvas.Top="215" Width="100" FontSize="20"/>'
        )
        self.assertIsNone(
            self._find_with_fonts(self._build_xaml(include_static=False, extra_text=justify_lit), {"DG2_LCD": dg2_ext})
        )

        # 4. Unexpected child element on FastTextBlock is rejected.
        bad_child = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" FontFamily="DG2_LCD" '
            'Canvas.Left="10" Canvas.Top="10" Width="40" FontSize="20"><f:FastTextBlock.Effect/></f:FastTextBlock>'
        )
        self.assertIsNone(self._find(self._build_xaml(include_static=False, extra_text=bad_child), with_capture=False))


def _slanted_mono_font(
    family: str = "DG2_LCD",
    *,
    slant: float = 0.18,
    advance: float = 0.525,
    narrow_one: bool = False,
    pairs: set[str] | None = None,
):
    """Synthetic monospace font with optional italic slant m (x = u + m*y) and distinct 0..9 + R1..6 glyphs."""
    glyphs = {}
    for idx, ch in enumerate("0123456789R"):
        adv = advance * 0.5 if (narrow_one and ch == "1") else advance
        # Narrow slanted bar inside u in [0.02, 0.42] (span 0.40 < 0.525 -> +0.125 gap along slant,
        # while at m=0.18, y in [0.0, 0.8] shifts x by +0.144 -> axis-aligned span 0.544 > 0.525!).
        u_lo = 0.02 + 0.015 * (idx % 5)
        u_hi = 0.42 - 0.015 * (idx // 5)
        y0 = 0.02 + 0.03 * (idx % 3)
        y1 = 0.78 - 0.02 * (idx // 4)
        # Convert (u, y) -> (x_vfont = 0.5 + u + slant*y, y)
        p00 = [0.5 + u_lo + slant * y0, y0, 0.0, 1.0]
        p10 = [0.5 + u_hi + slant * y0, y0, 0.0, 1.0]
        p11 = [0.5 + u_hi + slant * y1, y1, 0.0, 1.0]
        p01 = [0.5 + u_lo + slant * y1, y1, 0.0, 1.0]
        tris = np.array([[p00, p10, p11], [p00, p11, p01]], dtype=float)
        glyphs[ch] = gauges._Glyph(adv, tris)
    return gauges._Font(family, 0.851, glyphs, set(pairs or ()))


class LiveSpeedIslandTests(unittest.TestCase):
    def setUp(self):
        self.font = _slanted_mono_font("DG2_LCD", slant=0.18, advance=0.525)
        # Planar 2-triangle speed display matching TOY_GT86_13 scale: x in [493, 772], y in [95, 281].
        self.xy = np.array([[493.0, 95.0], [772.0, 95.0], [772.0, 281.0], [493.0, 281.0]], dtype=float)
        self.ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        # 3D planar quad at z = 0.5 (x, y linear in Canvas coords).
        self.pos3 = np.array(
            [[0.0, 0.2, 0.5], [0.14, 0.2, 0.5], [0.14, 0.11, 0.5], [0.0, 0.11, 0.5]],
            dtype=float,
        )
        self.mph_img = np.zeros((16, 32, 4), np.uint8)
        self.mph_img[4:12, 6:26] = (254, 50, 50, 255)
        self.fit = CockpitFit(None, {}, (), (), "", {}, {}, {})

    def _make_section(self, pos3=None, offset=2):
        pts = self.pos3 if pos3 is None else pos3
        zero = (0.0, 0.0, 0.0)
        sec = carbin.Section("dash", zero, zero, zero)
        sec.lod0_vertices = [carbin.Vertex(zero, (), (), zero) for _ in range(offset)] + [
            carbin.Vertex(tuple(p.tolist()), (), (), zero) for p in pts
        ]
        sub = carbin.SubSection("interior", 0, 4, (), (self.ix + offset).ravel().tolist())
        sec.subsections.append(sub)
        return sec, sub

    def _build_xaml(
        self,
        *,
        use_mph: str | None = "True",
        align: str = "Right",
        font_family: str = "DG2_LCD",
        font_size: float = 106.667,
        img_pos: tuple[float, float] = (500.0, 232.0),
        extra_config: str = "",
        extra_children: str = "",
    ):
        cfg = (
            f'<f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Config" UseMPH="{use_mph}"/>'
            if use_mph is not None
            else ""
        )
        resources = f"""
            <Style x:Key="TextBlockStyle" TargetType="{{x:Type f:FastTextBlock}}" xmlns:f="clr-namespace:ForzaUI">
                <Setter Property="FontFamily" Value="{font_family}"/>
                <Setter Property="Foreground" Value="#FFFE3232"/>
                <Setter Property="TextAlignment" Value="{align}"/>
            </Style>
            {cfg}
            {extra_config}
        """
        children = f"""
            <Rectangle x:Name="Background_Speedo" Fill="Black" Canvas.Left="480" Canvas.Top="90" Width="304" Height="196"/>
            <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Speed" Canvas.Left="455" Canvas.Top="119.893"
                Text="{{Binding Speed}}" Width="300" FontSize="{font_size}" Style="{{StaticResource TextBlockStyle}}"/>
            <Image x:Name="Text_mph" Stretch="Fill" Width="32" Height="16"
                Canvas.Left="{img_pos[0]}" Canvas.Top="{img_pos[1]}" Source="game:/media/cars/TEST/UI/mph.png"/>
            {extra_children}
        """
        page = _page(children, resources=resources, background="#FF3B3B3B")
        root = page.find("{*}Canvas")
        root.set("Width", "1280")
        root.set("Height", "720")
        return page

    def _find(self, page, sub, *, font=None, extra_meshes=(), extra_imgs=None):
        uv = (self.xy - (0, 720)) / (1280, -720)
        meshes = [("dash", sub, uv, self.ix), *extra_meshes]
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            archive.writestr("UI/mph.swatchbin", b"mph")
            data = {(b"mph", 13): self.mph_img}
            for fname, blob, arr in extra_imgs or ():
                archive.writestr(fname, blob)
                data[(blob, 13)] = arr
            with patch.object(gauges, "_swatch", side_effect=lambda _, blob, fmt: data[blob, fmt]):
                return gauges.find({}, archive, "Test", meshes, font=self.font if font is None else font)

    def test_slanted_planar_slicing_bc3_isolation_and_coplanar_area(self):
        from PIL import Image

        sec, sub = self._make_section()
        page = self._build_xaml(use_mph="True", img_pos=(500.5, 232.25))  # also exercises fractional image placement
        panel = self._find(page, sub)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.speed)
        self.assertTrue(panel.speed.use_mph)
        self.assertGreater(panel.speed.slant_em, 0.15)  # derived directly from slanted glyph vertices
        self.assertEqual(panel.provides({"dash": sec}), ("speed",))

        sections = cull_sections([sec], {(0, 0): {0, 1}})
        fit = panel.bind(self.fit, sections)
        self.assertEqual(sections[0].subsections, [])
        self.assertEqual(fit.digital_displays["speed"], 3)
        self.assertEqual(fit.digital_displays["provides"], ["speed"])
        self.assertEqual(fit.digital_displays["speed_island"]["units"], "mph")

        plan = fit.digital_plan
        self.assertEqual([q.slot for q in plan.quads], [digital_dash.STATIC, *digital_dash.SPEED_DIGITS[:3]])
        # Every sliced 3D vertex must stay strictly coplanar at z == 0.5 (lift = 0) and conserve total 3D area.
        total_area = 0.0
        for q in plan.quads:
            pts = np.asarray(q.corners, dtype=float)
            np.testing.assert_allclose(pts[:, 2], 0.5, atol=1e-9)
            for a, b, c in q.triangles():
                total_area += 0.5 * float(np.linalg.norm(np.cross(pts[b] - pts[a], pts[c] - pts[a])))
        orig_area = 0.14 * 0.09
        self.assertAlmostEqual(total_area, orig_area, places=6)

        # Verify BC3-decoded states and zero cross-cell bleed on all 3 digit columns:
        # units (slot 0) puts '0' in both cell 0 (Driver.exe 0 mph writes 0.0f) and cell 1 (10/20/.. mph),
        # while tens/hundreds (slots 1, 2) keep cell 0 blank (11 distinct states: blank, 0..9).
        aw, ah = plan.width, plan.height
        rgba1 = np.frombuffer(plan.rgba, np.uint8).reshape(ah, aw, 4).copy()
        dds1 = digital_dash.dxt5_dds(aw, ah, bytearray(rgba1.tobytes()))
        dec1 = np.asarray(Image.open(BytesIO(dds1)).convert("RGB"))
        for slot_idx, col in enumerate(panel.speed.columns):
            self.assertEqual(len(col.cells), 11)
            rgba2 = rgba1.copy()
            occ = np.zeros(ah, bool)
            for _, b0, b1 in col.cells:
                occ[b0:b1] = True
            rgba2[~occ, col.col_x : col.col_x + col.col_w, :3] = (0, 255, 255)
            dds2 = digital_dash.dxt5_dds(aw, ah, bytearray(rgba2.tobytes()))
            dec2 = np.asarray(Image.open(BytesIO(dds2)).convert("RGB"))
            seen_digits = set()
            u0, u1 = col.col_x, col.col_x + col.col_w
            for idx, (row_i, b0, b1) in enumerate(col.cells):
                np.testing.assert_array_equal(dec1[b0:b1, u0:u1], dec2[b0:b1, u0:u1])
                if idx > 0:
                    seen_digits.add(dec1[row_i : row_i + col.tiles[idx].shape[0], u0:u1].tobytes())
            self.assertEqual(len(seen_digits), 10)
            if slot_idx == 0:
                np.testing.assert_array_equal(col.tiles[0], col.tiles[1])
                self.assertGreater(int((col.tiles[0] != col.tiles[0][0, 0]).sum()), 0)
            else:
                self.assertEqual(int((col.tiles[0] != col.tiles[0][0, 0]).sum()), 0)

    def test_use_mph_false_routes_kmh_and_rejects_missing_or_ambiguous(self):
        sec, sub = self._make_section()
        # Case-insensitive "False" -> KMH_DIGITS (3, 0..2)
        panel_kmh = self._find(self._build_xaml(use_mph="False"), sub)
        self.assertIsNotNone(panel_kmh)
        self.assertFalse(panel_kmh.speed.use_mph)
        fit = panel_kmh.bind(self.fit, cull_sections([sec], {(0, 0): {0, 1}}))
        self.assertEqual([q.slot for q in fit.digital_plan.quads], [digital_dash.STATIC, *digital_dash.KMH_DIGITS[:3]])
        self.assertEqual(fit.digital_displays["speed_island"]["units"], "kmh")

        # Case-insensitive "TRue" (seen on 5 Porsche FH4 pages) -> SPEED_DIGITS (2, 0..2)
        panel_true = self._find(self._build_xaml(use_mph="TRue"), sub)
        self.assertIsNotNone(panel_true)
        self.assertTrue(panel_true.speed.use_mph)

        # Missing, invalid, or duplicate DigitalGaugeConfig rejected.
        self.assertIsNone(self._find(self._build_xaml(use_mph=None), sub))
        self.assertIsNone(self._find(self._build_xaml(use_mph="Maybe"), sub))
        dup = '<f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Config2" UseMPH="True"/>'
        self.assertIsNone(self._find(self._build_xaml(use_mph="True", extra_config=dup), sub))

    def test_rejects_non_monospace_kerning_center_and_non_planar_mesh(self):
        _sec, sub = self._make_section()
        # Non-monospace font ('1' narrower than '0') rejected automatically from .vfont data.
        non_mono = _slanted_mono_font("DG4_PF_Ronda_Seven", slant=0.0, narrow_one=True)
        self.assertIsNone(self._find(self._build_xaml(font_family="DG4_PF_Ronda_Seven"), sub, font=non_mono))

        # Font with digit-digit kerning pair rejected.
        kerned = _slanted_mono_font("DG2_LCD", slant=0.18, pairs={"11"})
        self.assertIsNone(self._find(self._build_xaml(), sub, font=kerned))

        # Center and Left alignments rejected.
        for bad_align in ("Center", "Left"):
            self.assertIsNone(self._find(self._build_xaml(align=bad_align), sub))

        # Curved / non-planar 3D mesh (1 mm out-of-plane bend along diagonal):
        # Part 9A-1 clips each 3D triangle individually in 5D barycentric (u, v, X, Y, Z)
        # coordinates, so curved panels slice cleanly with exact 3D surface interpolation.
        bent = self.pos3.copy()
        bent[2, 2] += 0.001
        bent_sec, bent_sub = self._make_section(pos3=bent)
        panel = self._find(self._build_xaml(), bent_sub)
        self.assertIsNotNone(panel)
        self.assertEqual(panel.provides({"dash": bent_sec}), ("speed",))
        sections = cull_sections([bent_sec], {(0, 0): {0, 1}})
        fit = panel.bind(self.fit, sections)
        self.assertIsNot(fit, self.fit)
        self.assertEqual(sections[0].subsections, [])
        self.assertEqual({q.slot for q in fit.digital_plan.quads}, {(5, 0), (2, 0), (2, 1), (2, 2)})

    def test_vo3d_p605_plumbing_digital_only_vs_analog_speedo(self):
        from types import SimpleNamespace

        from dsfforza.convert import cockpit

        sec, sub = self._make_section()
        panel = self._find(self._build_xaml(), sub)
        prov = panel.provides({"dash": sec})
        self.assertEqual(prov, ("speed",))

        # Digital-only speedo (no analog speed calibration) receives VO3D p605=255, p606=0 before patch_vo3d.
        self.assertEqual(cockpit.gauge_params(self.fit, provides=prov), {605: 255.0, 606: 0.0})
        # Without provides (FM4/FH1 or non-speed panel): unchanged empty dict.
        self.assertEqual(cockpit.gauge_params(self.fit), {})
        # Analog speedo calibration keeps its own dial_max.
        cal = SimpleNamespace(dial_max=180.0)
        fit_analog = CockpitFit(None, {}, (), (), "", {}, {}, {}, calibration={"speed": cal})
        self.assertEqual(cockpit.gauge_params(fit_analog, provides=prov), {605: 180.0, 606: 0.0})

    def test_combined_static_gear_and_speed_packing_on_single_atlas(self):
        # Pack static markings (left), live gear (right col), and live speed (complement + 3 digit cols) on one 512x512 atlas.
        art = np.full((2, 2, 4), (220, 80, 40, 255), np.uint8)
        capture = np.full((360, 640, 1), 59, np.uint8)
        capture[12, 8] = 220
        # Three disjoint islands on one subsection: static (14..22, 22..30), gear (800..900, 390..490), speed (493..772, 95..281).
        xy_all = np.array(
            [
                # Static island (0..3)
                [14.0, 22.0],
                [22.0, 22.0],
                [22.0, 30.0],
                [14.0, 30.0],
                # Gear island (4..7)
                [800.0, 390.0],
                [900.0, 390.0],
                [900.0, 490.0],
                [800.0, 490.0],
                # Speed island (8..11)
                [493.0, 95.0],
                [772.0, 95.0],
                [772.0, 281.0],
                [493.0, 281.0],
            ],
            dtype=float,
        )
        ix_all = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7], [8, 9, 10], [8, 10, 11]], dtype=int)
        zero = (0.0, 0.0, 0.0)
        pos_all = [
            (0.0, 0.0, 0.0),
            (0.02, 0.0, 0.0),
            (0.02, 0.02, 0.0),
            (0.0, 0.02, 0.0),
            (0.2, 0.0, 0.0),
            (0.25, 0.0, 0.0),
            (0.25, 0.05, 0.0),
            (0.2, 0.05, 0.0),
            (0.0, 0.2, 0.5),
            (0.14, 0.2, 0.5),
            (0.14, 0.11, 0.5),
            (0.0, 0.11, 0.5),
        ]
        sec = carbin.Section("dash", zero, zero, zero)
        sec.lod0_vertices = [carbin.Vertex(p, (), (), zero) for p in pos_all]
        sub = carbin.SubSection("interior", 0, 4, (), ix_all.ravel().tolist())
        sec.subsections.append(sub)

        # Put Mark before the bound FastTextBlocks so static native_crop sees Mark then stops at Text_Speed.
        page = self._build_xaml(font_size=64.0, extra_children="")
        root = page.find("{*}Canvas")
        ns_x = 'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" xmlns:f="clr-namespace:ForzaUI"'
        root.insert(
            0,
            ElementTree.fromstring(
                f'<Image {ns_x} x:Name="Mark" Stretch="Fill" Width="2" Height="2" Canvas.Left="16" Canvas.Top="24" '
                'Source="game:/media/cars/TEST/UI/Art.png"/>'
            ),
        )
        root.append(
            ElementTree.fromstring(
                f'<f:FastTextBlock {ns_x} x:Name="Text_Gear" TextAlignment="Center" '
                'Text="{Binding Gear}" Width="80" FontSize="48" Style="{StaticResource TextBlockStyle}" '
                'Canvas.Left="810" Canvas.Top="405" Foreground="White"/>'
            )
        )
        uv_all = (xy_all - (0, 720)) / (1280, -720)
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            archive.writestr("UI/mph.swatchbin", b"mph")
            archive.writestr("UI/art.swatchbin", b"art")
            archive.writestr("Textures/Gauges/DigitalGaugeCapture.swatchbin", b"cap")
            data = {(b"mph", 13): self.mph_img, (b"art", 13): art, (b"cap", 19): capture}
            with patch.object(gauges, "_swatch", side_effect=lambda _, blob, fmt: data[blob, fmt]):
                panel = gauges.find({}, archive, "Test", [("dash", sub, uv_all, ix_all)], font=self.font)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.static)
        self.assertIsNotNone(panel.gear)
        self.assertIsNotNone(panel.speed)
        # Verify strictly disjoint atlas rectangles across static, speed complement, gear column, and 3 speed columns.
        used = np.zeros((512, 512), int)
        sh, sw = panel.static.pixels.shape[:2]
        used[:sh, :sw] += 1
        ch, cw = panel.speed.comp_pixels.shape[:2]
        dx, dy = panel.speed.comp_dst_x, panel.speed.comp_dst_y
        used[dy : dy + ch, dx : dx + cw] += 1
        used[:, panel.gear.col_x : panel.gear.col_x + panel.gear.col_w] += 1
        for col in panel.speed.columns:
            used[:, col.col_x : col.col_x + col.col_w] += 1
        self.assertEqual(int(used.max()), 1)

        fit = panel.bind(self.fit, cull_sections([sec], {(0, 0): {0, 1, 2, 3, 4, 5}}), vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit.digital_displays["gear"], 1)
        self.assertEqual(fit.digital_displays["speed"], 3)
        self.assertEqual(fit.digital_displays["provides"], ["speed"])
        self.assertEqual(fit.digital_displays["image"], "Mark")

    def test_clip_poly_halfplane_near_boundary_and_complementary_partition(self):
        # Vertex within 1e-9 of split line (0 < vi <= 1e-9 < vj) must never extrapolate outside bounds.
        tri = np.array(
            [
                [10.0 + 5e-10, 0.0, 0.0, 0.0, 0.5],
                [20.0, 0.0, 1.0, 0.0, 0.5],
                [5.0, 10.0, -0.5, 1.0, 0.5],
            ],
            dtype=float,
        )
        left = gauges._clip_poly_halfplane(tri, 1.0, 0.0, 10.0)
        right = gauges._clip_poly_halfplane(tri, -1.0, 0.0, -10.0)
        self.assertGreaterEqual(len(left), 3)
        self.assertGreaterEqual(len(right), 3)
        for poly in (left, right):
            self.assertGreaterEqual(float(poly[:, 0].min()), 5.0 - 1e-12)
            self.assertLessEqual(float(poly[:, 0].max()), 20.0 + 1e-12)
            self.assertGreaterEqual(float(poly[:, 1].min()), -1e-12)
            self.assertLessEqual(float(poly[:, 1].max()), 10.0 + 1e-12)
        self.assertAlmostEqual(
            gauges._poly_area_2d(left) + gauges._poly_area_2d(right), gauges._poly_area_2d(tri), places=9
        )

        # Vertex sitting exactly on boundary (vi == 0.0) must not emit duplicate vertices.
        on_line = np.array([[0.0, 0.0], [10.0, 0.0], [20.0, 10.0]], dtype=float)
        clipped = gauges._clip_poly_halfplane(on_line, 1.0, 0.0, 10.0)
        self.assertEqual(len(clipped), 3)
        for i in range(len(clipped)):
            nxt = clipped[(i + 1) % len(clipped)]
            self.assertGreater(float(np.linalg.norm(clipped[i] - nxt)), 1e-9)

    def test_pack_speed_comp_rejects_static_overlap_and_negative_right_x(self):
        static = gauges._StaticIsland(
            section="dash",
            subsection=carbin.SubSection("interior", 0, 4, (), [0, 1, 2]),
            selected=np.array([True]),
            uv=np.zeros((3, 2), float),
            pixels=np.zeros((200, 264, 3), np.uint8),
            image="Mark",
        )
        # Speed columns start at right_x = 240 < static.width (264): must reject before packing below static.
        self.assertIsNone(gauges._pack_speed_comp(100, 100, 240, static))
        self.assertIsNone(gauges._pack_speed_comp(100, 100, -4, None))
        self.assertIsNone(gauges._pack_speed_comp(100, 100, -4, static))
        # Exact fit right_x == 264 succeeds below static at (0, 200).
        self.assertEqual(gauges._pack_speed_comp(100, 100, 264, static), (0, 200))

    def test_glyph_contour_xy_convex_loop_blinn_bulge_and_quadratic_edge_root(self):
        # Convex Loop-Blinn triangle (sign = +1): P0=(0,0) uv=(0,0), P1=(0.4,0.5) uv=(0.5,0), P2=(0,1) uv=(1,1).
        # Curve P(s) = (1-s)^2 P0 + 2s(1-s) P1 + s^2 P2 bulges outward to max_gx = 0.20 at s = 0.5.
        convex_tri = np.array(
            [[[0.5, 0.0, 0.0, 0.0], [0.9, 0.5, 0.5, 0.0], [0.5, 1.0, 1.0, 1.0]]],
            dtype=np.float32,
        )
        contour = gauges._glyph_contour_xy(convex_tri)
        self.assertIsNotNone(contour)
        gx, gy = contour
        self.assertAlmostEqual(float(gx.max()), 0.20, places=6)
        self.assertAlmostEqual(float(gx.min()), 0.0, places=6)
        self.assertAlmostEqual(float(gy.min()), 0.0, places=6)
        self.assertAlmostEqual(float(gy.max()), 1.0, places=6)

        # Curved edge with u in [0, 1], v = 0.25 -> d(t) = 0.25 - t^2 = 0 at exact t = 0.5 (not linear 0.25).
        edge_tri = np.array(
            [[[0.5, 0.0, 0.0, 0.25], [1.5, 0.0, 1.0, 0.25], [0.5, 1.0, 0.0, 0.25]]],
            dtype=np.float32,
        )
        edge_contour = gauges._glyph_contour_xy(edge_tri)
        self.assertIsNotNone(edge_contour)
        self.assertAlmostEqual(float(edge_contour[0].max()), 0.5, places=6)

    def test_slice_speed_island_post_culling_partial_occlusion(self):
        # Split the planar speed rectangle into a 2x2 grid (8 tris) so culling one corner reduces one slot's area.
        xs = np.linspace(450.0, 770.0, 3)
        ys = np.linspace(110.0, 270.0, 3)
        xy_grid = np.array([[x, y] for y in ys for x in xs], dtype=float)
        pos_grid = [((x - 450.0) / 320.0 * 0.14, (270.0 - y) / 160.0 * 0.09, 0.5) for x, y in xy_grid]
        tris = []
        for r in range(2):
            for c in range(2):
                v00, v01 = r * 3 + c, r * 3 + c + 1
                v10, v11 = (r + 1) * 3 + c, (r + 1) * 3 + c + 1
                tris.append([v00, v01, v11])
                tris.append([v00, v11, v10])
        ix_grid = np.asarray(tris, dtype=np.int32)
        zero = (0.0, 0.0, 0.0)
        sec = carbin.Section("dash", zero, zero, zero)
        sec.lod0_vertices = [carbin.Vertex(p, (), (), zero) for p in pos_grid]
        sub = carbin.SubSection("interior", 0, 4, (), ix_grid.ravel().tolist())
        sec.subsections.append(sub)

        page = self._build_xaml(use_mph="True")
        uv_grid = (xy_grid - (0, 720)) / (1280, -720)
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            archive.writestr("UI/mph.swatchbin", b"mph")
            data = {(b"mph", 13): self.mph_img}
            with patch.object(gauges, "_swatch", side_effect=lambda _, blob, fmt: data[blob, fmt]):
                panel = gauges.find({}, archive, "Test", [("dash", sub, uv_grid, ix_grid)], font=self.font)
        self.assertIsNotNone(panel)
        self.assertEqual(panel.provides({"dash": sec}), ("speed",))

        # Post-culling drops one corner triangle (simulating wheel-rim occlusion): must still emit surviving quads.
        partial = ix_grid[1:]
        sliced_partial = gauges._slice_speed_island(sec, panel.speed, visible_tris=partial)
        self.assertIsNotNone(sliced_partial)
        quads, n_tris = sliced_partial
        self.assertGreater(n_tris, 0)
        self.assertGreaterEqual(len(quads), 3)

        # Duplicate overlapping triangles in visible_tris (area > expected) must still be rejected.
        doubled = np.vstack((ix_grid, ix_grid))
        self.assertIsNone(gauges._slice_speed_island(sec, panel.speed, visible_tris=doubled))


class Part4Dx11AndAnalogGearTests(unittest.TestCase):
    def setUp(self):
        self.font = _dg2_synthetic_font()
        self.fit = CockpitFit(None, {}, (), (), "", {}, {}, {})
        self.ns = (
            'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" '
            'xmlns:f="clr-namespace:ForzaUI"'
        )

    def _make_section_and_sub(self, xy: np.ndarray, ix: np.ndarray):
        zero = (0.0, 0.0, 0.0)
        sec = carbin.Section("dash", zero, zero, zero)
        sec.lod0_vertices = [carbin.Vertex((float(i), 0.0, 0.0), (), (), zero) for i in range(len(xy) + 2)]
        sub = carbin.SubSection("interior", 0, 4, (), (ix + 1).ravel().tolist())
        sec.subsections.append(sub)
        uv = (xy - (0, 720)) / (1280, -720)
        return sec, sub, uv

    def _find_archive(self, page: ElementTree.Element, sub, uv, ix, imgs: dict[str, np.ndarray], *, font=None):
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            data = {}
            for name, arr in imgs.items():
                blob = name.encode("ascii")
                archive.writestr(f"UI/{name}.swatchbin", blob)
                data[(blob, 13)] = arr
            with patch.object(gauges, "_swatch", side_effect=lambda _, blob, fmt: data[blob, fmt]):
                return gauges.find(
                    {}, archive, "Test", [("dash", sub, uv, ix)], font=self.font if font is None else font
                )

    def test_dx11_image_border_zero_vs_aa_and_stretch_validation(self):
        # 2x2 opaque red premultiplied swatch placed at fractional (10.5, 10.5) on black 6x6 crop [8..14).
        swatch = np.full((2, 2, 4), (200, 40, 20, 255), np.uint8)
        dst = np.zeros((6, 6, 3), np.uint8)
        ok = gauges._composite_dx11_image(dst, swatch, 10.5, 10.5, 2.0, 2.0, (8, 8, 14, 14), 1.0, 1.0)
        self.assertTrue(ok)
        # Pixel (10, 10) has centre (10.5, 10.5): VS_AA cov_x=0.5, cov_y=0.5 -> cov=0.25;
        # fx = 0 - 0.5 = -0.5 -> BORDER-0 bilinear samples 0.5*0 + 0.5*swatch = 0.25*swatch -> 0.25*0.25*200 = 12.5 -> 12.
        self.assertEqual(int(dst[2, 2, 0]), 12)
        # Pixel (11, 11) has centre (11.5, 11.5): fully inside quad (cov=1.0) and interior of swatch -> exact 200.
        np.testing.assert_array_equal(dst[3, 3], [200, 40, 20])
        # Pixel (9, 10) at centre (9.5, 10.5) is outside expanded rim (qx0 - 0.5 = 10.0) -> 0.
        np.testing.assert_array_equal(dst[2, 1], [0, 0, 0])

        # Non-premultiplied RGBA8 (RGB > A) and invalid dimensions/scale rejected.
        bad = np.array([[[255, 0, 0, 128]]], np.uint8)
        self.assertFalse(gauges._composite_dx11_image(dst, bad, 10.0, 10.0, 1.0, 1.0, (8, 8, 14, 14), 1.0, 1.0))
        self.assertFalse(gauges._composite_dx11_image(dst, swatch, 10.0, 10.0, 0.0, 2.0, (8, 8, 14, 14), 1.0, 1.0))
        self.assertFalse(gauges._composite_dx11_image(dst, swatch, 10.0, 10.0, 2.0, 2.0, (8, 8, 14, 14), 0.0, 1.0))

        # Stretch="Uniform" accepts matching aspect ratio and rejects mismatched aspect; Stretch="None" rejected.
        u_ok = ElementTree.fromstring('<Image Stretch="Uniform"/>')
        u_none = ElementTree.fromstring('<Image Stretch="None"/>')
        self.assertTrue(gauges._valid_image_stretch(u_ok, 40.0, 20.0, 80, 40))
        self.assertFalse(gauges._valid_image_stretch(u_ok, 40.0, 30.0, 80, 40))
        self.assertFalse(gauges._valid_image_stretch(u_none, 80.0, 40.0, 80, 40))

    def test_analog_gear_seven_state_visibility_and_dual_island_bc3_isolation(self):
        from PIL import Image

        # Two disjoint islands (like ARM_GurkhaFF_14): island 0 (6 states + blank in R = 7 distinct)
        # and island 1 (R vs M = 2 distinct), with a fractional-placed scaled background Image.
        xy = np.array(
            [
                # Island 0: x in [100, 180], y in [200, 250]
                [100.0, 200.0],
                [180.0, 200.0],
                [180.0, 250.0],
                [100.0, 250.0],
                # Island 1: x in [300, 380], y in [200, 250]
                [300.0, 200.0],
                [380.0, 200.0],
                [380.0, 250.0],
                [300.0, 250.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        sec, sub, uv = self._make_section_and_sub(xy, ix)

        # Build 7 swatches (bg + 6 distinct gear bars + R/M indicators)
        bg = np.full((25, 40, 4), (10, 10, 10, 255), np.uint8)
        imgs = {"bg": bg}
        gear_nodes = []
        vis_tracks = []
        for g_idx, g_num in enumerate((1, 2, 3, 4, 5, 6)):
            arr = np.zeros((20, 60, 4), np.uint8)
            arr[4:16, g_idx * 9 + 2 : g_idx * 9 + 8] = (240, 120, 20, 255)
            imgs[f"g{g_num}"] = arr
            gear_nodes.append(
                f'<Image x:Name="Gear_{g_num}" Source="game:/media/cars/TEST/UI/g{g_num}.png" Stretch="Fill" '
                'Canvas.Left="110.25" Canvas.Top="215.5" Width="60" Height="20" Visibility="Hidden"/>'
            )
            t_on = (g_num - 0.05 - (-1)) / 7.0
            kfs = ['<DiscreteObjectKeyFrame KeyTime="0" Value="Hidden"/>']
            kfs.append(f'<DiscreteObjectKeyFrame KeyTime="0:0:{t_on:.4f}" Value="Visible"/>')
            if g_num < 6:
                t_off = (g_num + 0.5 - (-1)) / 7.0
                kfs.append(f'<DiscreteObjectKeyFrame KeyTime="0:0:{t_off:.4f}" Value="Hidden"/>')
            vis_tracks.append(
                f'<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Gear_{g_num}">'
                + "".join(kfs)
                + "</ObjectAnimationUsingKeyFrames>"
            )

        r_arr = np.zeros((20, 20, 4), np.uint8)
        r_arr[2:18, 2:18] = (255, 40, 40, 255)
        m_arr = np.zeros((20, 20, 4), np.uint8)
        m_arr[2:18, 2:18] = (40, 220, 80, 255)
        imgs["ind_r"] = r_arr
        imgs["ind_m"] = m_arr
        # Exercise nested <DiscreteObjectKeyFrame.Value><Visibility>...</Visibility> syntax as well.
        vis_tracks.append(
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Ind_R">'
            '<DiscreteObjectKeyFrame KeyTime="0"><DiscreteObjectKeyFrame.Value><Visibility>Visible</Visibility></DiscreteObjectKeyFrame.Value></DiscreteObjectKeyFrame>'
            '<DiscreteObjectKeyFrame KeyTime="0:0:0.14" Value="{x:Static Visibility.Collapsed}"/>'
            "</ObjectAnimationUsingKeyFrames>"
        )
        vis_tracks.append(
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Ind_M">'
            '<DiscreteObjectKeyFrame KeyTime="0" Value="Collapsed"/>'
            '<DiscreteObjectKeyFrame KeyTime="0:0:0.25" Value="Visible"/>'
            "</ObjectAnimationUsingKeyFrames>"
        )

        resources = f"""
            <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" MinGear="-1" MaxGear="6" UseMPH="True"/>
            <Storyboard x:Key="Gear Analog">{"".join(vis_tracks)}</Storyboard>
            <Storyboard x:Key="Start Up">
                <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Ind_R">
                    <DiscreteObjectKeyFrame KeyTime="0" Value="Hidden"/>
                </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        children = f"""
            <Image x:Name="BG0" Source="game:/media/cars/TEST/UI/bg.png" Stretch="Uniform" Canvas.Left="100.5" Canvas.Top="200.5" Width="80" Height="50"/>
            {"".join(gear_nodes)}
            <Image x:Name="Ind_R" Source="game:/media/cars/TEST/UI/ind_r.png" Stretch="Fill" Canvas.Left="310" Canvas.Top="215" Width="20" Height="20"/>
            <Image x:Name="Ind_M" Source="game:/media/cars/TEST/UI/ind_m.png" Stretch="Fill" Canvas.Left="340" Canvas.Top="215" Width="20" Height="20"/>
            <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{{Binding AnalogGear}}" Target="{{StaticResource Gear Analog}}"/>
        """
        page = _page(children, resources=resources, background="Black")
        root = page.find("{*}Canvas")
        root.set("Width", "1280")
        root.set("Height", "720")

        panel = self._find_archive(page, sub, uv, ix, imgs)
        self.assertIsNotNone(panel)
        self.assertEqual(len(panel.gears), 2)
        self.assertEqual(panel.gears[0].font, "AnalogGear")
        self.assertEqual(len({t.tobytes() for t in panel.gears[0].tiles}), 7)
        self.assertEqual(len({t.tobytes() for t in panel.gears[1].tiles}), 2)

        sections = cull_sections([sec], {(0, 0): {0, 1, 2, 3}})
        fit = panel.bind(self.fit, sections, vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit.digital_displays["gear"], 2)
        self.assertEqual(len(fit.digital_displays["gear_islands"]), 2)
        self.assertEqual(fit.digital_displays["source"], "FH4 AnalogGear live gear")
        self.assertEqual([q.slot for q in fit.digital_plan.quads], [digital_dash.GEAR, digital_dash.GEAR])

        # Verify zero cross-cell BC3 bleed on both packed AnalogGear columns.
        rgba1 = np.frombuffer(fit.digital_plan.rgba, np.uint8).reshape(512, 512, 4).copy()
        dec1 = np.asarray(
            Image.open(BytesIO(digital_dash.dxt5_dds(512, 512, bytearray(rgba1.tobytes())))).convert("RGB")
        )
        for g_isl in panel.gears:
            rgba2 = rgba1.copy()
            occ = np.zeros(512, bool)
            for _, b0, b1 in g_isl.cells:
                occ[b0:b1] = True
            rgba2[~occ, g_isl.col_x : g_isl.col_x + g_isl.col_w, :3] = (0, 255, 255)
            dec2 = np.asarray(
                Image.open(BytesIO(digital_dash.dxt5_dds(512, 512, bytearray(rgba2.tobytes())))).convert("RGB")
            )
            for _, b0, b1 in g_isl.cells:
                np.testing.assert_array_equal(
                    dec1[b0:b1, g_isl.col_x : g_isl.col_x + g_isl.col_w],
                    dec2[b0:b1, g_isl.col_x : g_isl.col_x + g_isl.col_w],
                )

    def test_analog_gear_translate_opacity_and_canvas_vis(self):
        # Exercises TranslateTransform.X (like MER_A45AMG_13), Opacity track, and fractional DX11 Rectangle.
        xy = np.array([[100.0, 200.0], [220.0, 200.0], [220.0, 240.0], [100.0, 240.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_section_and_sub(xy, ix)
        resources = """
            <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" MinGear="-1" MaxGear="1"/>
            <Storyboard x:Key="Gear Analog">
                <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[0].(TranslateTransform.X)" Storyboard.TargetName="Box">
                    <LinearDoubleKeyFrame KeyTime="0" Value="0.5"/>
                    <LinearDoubleKeyFrame KeyTime="0:0:1" Value="60.5"/>
                </DoubleAnimationUsingKeyFrames>
                <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Box">
                    <DiscreteDoubleKeyFrame KeyTime="0" Value="0.5"/>
                    <DiscreteDoubleKeyFrame KeyTime="0:0:1" Value="1.0"/>
                </DoubleAnimationUsingKeyFrames>
                <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Group">
                    <DiscreteObjectKeyFrame KeyTime="0" Value="Visible"/>
                    <DiscreteObjectKeyFrame KeyTime="0:0:1" Value="Visible"/>
                </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        children = """
            <Canvas x:Name="Group" Canvas.Left="100" Canvas.Top="200" Width="120" Height="40">
                <Rectangle x:Name="Box" Fill="White" Canvas.Left="10" Canvas.Top="10" Width="20" Height="20">
                    <Rectangle.RenderTransform><TransformGroup><TranslateTransform X="0"/></TransformGroup></Rectangle.RenderTransform>
                </Rectangle>
            </Canvas>
            <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding AnalogGear}" Target="{StaticResource Gear Analog}"/>
        """
        page = _page(children, resources=resources, background="Black")
        root = page.find("{*}Canvas")
        root.set("Width", "1280")
        root.set("Height", "720")
        panel = self._find_archive(page, sub, uv, ix, {})
        self.assertIsNotNone(panel)
        # MinGear=-1, MaxGear=1 -> R (t=0) differs from D/1..6 (all clamped to t=1.0).
        self.assertEqual(len({t.tobytes() for t in panel.gears[0].tiles}), 2)
        np.testing.assert_array_equal(panel.gears[0].tiles[1], panel.gears[0].tiles[6])
        self.assertLess(int(panel.gears[0].tiles[0].max()), int(panel.gears[0].tiles[1].max()))

    def test_analog_gear_rejects_invalid_configs_conflicts_and_binding_overlap(self):
        xy = np.array([[100.0, 200.0], [180.0, 200.0], [180.0, 240.0], [100.0, 240.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_section_and_sub(xy, ix)

        def build_ag(cfg_attrs='MinGear="-1" MaxGear="1"', sb_attrs="", extra_sb="", track_extra="", extra_child=""):
            res = f"""
                <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" {cfg_attrs}/>
                <Storyboard x:Key="Gear Analog" {sb_attrs}>
                    <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Box" {track_extra}>
                        <DiscreteObjectKeyFrame KeyTime="0" Value="Visible"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:1" Value="Hidden"/>
                    </ObjectAnimationUsingKeyFrames>
                </Storyboard>
                {extra_sb}
            """
            ch = f"""
                <Rectangle x:Name="Box" Fill="White" Canvas.Left="110" Canvas.Top="210" Width="20" Height="20"/>
                {extra_child}
                <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{{Binding AnalogGear}}" Target="{{StaticResource Gear Analog}}"/>
            """
            p = _page(ch, resources=res, background="Black")
            p.find("{*}Canvas").set("Width", "1280")
            p.find("{*}Canvas").set("Height", "720")
            return p

        # Baseline valid AnalogGear works (including explicit default BeginTime/SpeedRatio/FillBehavior).
        self.assertIsNotNone(self._find_archive(build_ag(), sub, uv, ix, {}))
        self.assertIsNotNone(
            self._find_archive(
                build_ag(
                    sb_attrs='BeginTime="0:0:0" SpeedRatio="1" FillBehavior="HoldEnd"',
                    track_extra='BeginTime="0" SpeedRatio="1.0" FillBehavior="HoldEnd"',
                ),
                sub,
                uv,
                ix,
                {},
            )
        )
        # Invalid gear ranges: inverted, equal, non-integer, missing.
        for bad_cfg in ('MinGear="2" MaxGear="1"', 'MinGear="1" MaxGear="1"', 'MinGear="-1.5" MaxGear="1"', ""):
            self.assertIsNone(self._find_archive(build_ag(cfg_attrs=bad_cfg), sub, uv, ix, {}), bad_cfg)
        # Repeating / auto-reversing / Duration / non-default timing storyboards and tracks rejected.
        for bad_sb in (
            'AutoReverse="True"',
            'RepeatBehavior="Forever"',
            'Duration="0:0:2"',
            'BeginTime="0:0:0.2"',
            'SpeedRatio="2"',
            'FillBehavior="Stop"',
        ):
            self.assertIsNone(self._find_archive(build_ag(sb_attrs=bad_sb), sub, uv, ix, {}), bad_sb)
        for bad_tr in ('BeginTime="0.25"', 'SpeedRatio="0.5"', 'FillBehavior="Stop"'):
            self.assertIsNone(self._find_archive(build_ag(track_extra=bad_tr), sub, uv, ix, {}), bad_tr)
        # Non-RenderTransform TranslateTransform targets (e.g. LayoutTransform or Brush.Transform) rejected.
        for bad_prop in (
            "(FrameworkElement.LayoutTransform).(TransformGroup.Children)[0].(TranslateTransform.X)",
            "(Shape.Fill).(Brush.Transform).(TranslateTransform.Y)",
            "(TranslateTransform.X)",
        ):
            bad_res = f"""
                <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" MinGear="-1" MaxGear="1"/>
                <Storyboard x:Key="Gear Analog">
                    <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{bad_prop}" Storyboard.TargetName="Box">
                        <LinearDoubleKeyFrame KeyTime="0" Value="0"/>
                        <LinearDoubleKeyFrame KeyTime="0:0:1" Value="20"/>
                    </DoubleAnimationUsingKeyFrames>
                </Storyboard>
            """
            bad_ch = """
                <Rectangle x:Name="Box" Fill="White" Canvas.Left="110" Canvas.Top="210" Width="20" Height="20">
                    <Rectangle.RenderTransform><TransformGroup><TranslateTransform X="0"/></TransformGroup></Rectangle.RenderTransform>
                </Rectangle>
                <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding AnalogGear}" Target="{StaticResource Gear Analog}"/>
            """
            bad_p = _page(bad_ch, resources=bad_res, background="Black")
            bad_p.find("{*}Canvas").set("Width", "1280")
            bad_p.find("{*}Canvas").set("Height", "720")
            self.assertIsNone(self._find_archive(bad_p, sub, uv, ix, {}), bad_prop)
        # Conflicting second controlled storyboard targeting same Box rejected.
        conflict = """
            <Storyboard x:Key="Other">
                <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Box">
                    <DiscreteObjectKeyFrame KeyTime="0" Value="Hidden"/>
                </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        ctrl2 = '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Fuel}" Target="{StaticResource Other}"/>'
        self.assertIsNone(self._find_archive(build_ag(extra_sb=conflict, extra_child=ctrl2), sub, uv, ix, {}))
        # Coexisting FastTextBlock {Binding Gear} + AnalogGear on the same island renders all 7 gear
        # states (Batch 5B), while duplicate {Binding Gear} blocks on the same island fail closed.
        gear_tb = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Gear}" '
            'FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center" Canvas.Left="110" Canvas.Top="205" Width="60" FontSize="24"/>'
        )
        coexist_panel = self._find_archive(build_ag(extra_child=gear_tb), sub, uv, ix, {})
        self.assertIsNotNone(coexist_panel)
        self.assertEqual(len({t.tobytes() for t in coexist_panel.gear.tiles}), 7)
        self.assertIsNone(self._find_archive(build_ag(extra_child=gear_tb + gear_tb), sub, uv, ix, {}))

    def test_analytical_gear_scale_fallback_for_tall_island(self):
        # Tall island (height 145 px -> 145 * 0.5 = 72.5 > 64 -> falls back to 64 / 145 ~= 0.44138).
        xy = np.array([[500.0, 200.0], [600.0, 200.0], [600.0, 345.0], [500.0, 345.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_section_and_sub(xy, ix)
        children = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Gear" Text="{Binding Gear}" '
            'FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center" Canvas.Left="505" Canvas.Top="210" Width="90" FontSize="110"/>'
        )
        page = _page(children, background="Black")
        page.find("{*}Canvas").set("Width", "1280")
        page.find("{*}Canvas").set("Height", "720")
        panel = self._find_archive(page, sub, uv, ix, {})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.gear)
        # Multi-size escalation upgrades 145 px tall island to 1.0x native on 1024x1024 via tight-slicing.
        self.assertEqual((panel.atlas_w, panel.atlas_h), (1024, 1024))
        self.assertEqual(panel.gear.scale, 1.0)
        # Single-tier 512x512 still exercises exact analytical scale fallback (64 / 145).
        gdata_512 = gauges._gear_island(
            page, lambda _: None, {self.font.family: self.font}, {self.font.family: self.font}, xy, ix
        )
        self.assertIsNotNone(gdata_512)
        self.assertAlmostEqual(gdata_512[1], gauges._GEAR_MAX_CELL_PX / 145.0)
        self.assertEqual(len(panel.gear.cells), 7)
        self.assertEqual(len({t.tobytes() for t in panel.gear.tiles}), 7)
        # Verify all 7 BC3 block row ranges are strictly disjoint.
        occ = set()
        for _, b0, b1 in panel.gear.cells:
            rows = set(range(b0, b1))
            self.assertFalse(occ & rows)
            occ |= rows


class Part5aBoundedCullFracRectAndCoarseDerivTests(unittest.TestCase):
    def setUp(self):
        self.font = _dg2_synthetic_font()
        self.mono = _slanted_mono_font("DG5_QuartzMS", slant=0.0, advance=0.625)

    def _make_sub(self, xy: np.ndarray, ix: np.ndarray):
        zero = (0.0, 0.0, 0.0)
        sec = carbin.Section("dash", zero, zero, zero)
        sec.lod0_vertices = [carbin.Vertex((float(x) * 1e-3, float(y) * 1e-3, 0.5), (), (), zero) for x, y in xy]
        sub = carbin.SubSection("interior", 0, 4, (), ix.ravel().tolist())
        sec.subsections.append(sub)
        uv = (xy - (0, 720)) / (1280, -720)
        return sec, sub, uv

    def _find_gear_page(self, extra_children: str, *, fonts=None):
        xy = np.array([[590.0, 334.0], [690.0, 334.0], [690.0, 422.0], [590.0, 422.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_sub(xy, ix)
        children = f"""
            <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Gear" Text="{{Binding Gear}}"
                FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center"
                Canvas.Left="610" Canvas.Top="346" Width="60" FontSize="56"/>
            {extra_children}
        """
        page = _page(children, background="Black")
        page.find("{*}Canvas").set("Width", "1280")
        page.find("{*}Canvas").set("Height", "720")
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            return gauges.find({}, archive, "Test", [("dash", sub, uv, ix)], font=self.font if fonts is None else fonts)

    def test_bounded_off_crop_right_and_center_text_culling(self):
        # Crop x is roughly [588, 692], y is [332, 424].
        # 1. Right-aligned bounded bindings strictly to the RIGHT of the crop are safely culled:
        #    max_adv = 0.525, sz = 40, sx = 1.0 -> Speed (4 chars) span = 84, pad_x = 21.5 -> lo_x = 1000+100-84-21.5 = 994.5 >= 692.
        for binding in (
            "{Binding Speed}",
            "{Binding Time}",
            "{Binding BoostText}",
            "{Binding ExternalTemp}",
            "{Binding TripMeter}",
            "{Binding Odometer}",
            "{Binding Gear}",
        ):
            tb = (
                f'<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{binding}" FontFamily="DG2_LCD" '
                'TextAlignment="Right" Canvas.Left="1000" Canvas.Top="350" Width="100" FontSize="40"/>'
            )
            self.assertIsNotNone(self._find_gear_page(tb), binding)

        # 2. Center-aligned bounded binding strictly to the left or right of the crop is safely culled.
        for cx in (200, 1000):
            tb = (
                f'<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{{Binding Speed}}" FontFamily="DG2_LCD" '
                f'TextAlignment="Center" Canvas.Left="{cx}" Canvas.Top="350" Width="80" FontSize="40"/>'
            )
            self.assertIsNotNone(self._find_gear_page(tb), f"Center cx={cx}")

        # 3. Conservative non-cull: Right-aligned text with bx0 > nx1 (720 > 692) whose worst-case span
        #    overflows LEFT past Canvas.Left into the crop must NOT be culled!
        #    Odometer (11 chars) * 0.525 * 40 = 231; bx1 = 720 + 60 = 780 -> lo_x = 780 - 231 - 21.5 = 527.5 < 692.
        overflow_right = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Odometer}" FontFamily="DG2_LCD" '
            'TextAlignment="Right" Canvas.Left="720" Canvas.Top="350" Width="60" FontSize="40"/>'
        )
        self.assertIsNone(self._find_gear_page(overflow_right))

        # 4. Conservative non-cull: Center-aligned text whose worst-case half-span enters the crop must NOT be culled.
        #    mid_x = 730, Speed (4 chars) * 0.525 * 40 = 84 -> half=42, pad_x=21.5 -> lo_x = 730 - 63.5 = 666.5 < 692.
        center_overlap = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" FontFamily="DG2_LCD" '
            'TextAlignment="Center" Canvas.Left="700" Canvas.Top="350" Width="60" FontSize="40"/>'
        )
        self.assertIsNone(self._find_gear_page(center_overlap))

        # 5. Conservative non-cull: unknown/unbounded binding, unloaded font, or auto-width (w==0) near crop.
        unknown_binding = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding UnknownReading}" FontFamily="DG2_LCD" '
            'TextAlignment="Right" Canvas.Left="1000" Canvas.Top="350" Width="100" FontSize="40"/>'
        )
        self.assertIsNone(self._find_gear_page(unknown_binding))

        unloaded_font = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'TextAlignment="Right" Canvas.Left="1000" Canvas.Top="350" Width="100" FontSize="40"/>'
        )
        self.assertIsNone(self._find_gear_page(unloaded_font, fonts={"DG2_LCD": self.font}))

        # Auto-width (w==0): far Left=1000 stays outside via [left-(1+sx)*span-pad, left+(1+sx)*span+pad];
        # closer Left=800 (lo_x = 800 - 2*84 - 21.5 = 610.5 < 692) is conservatively NOT culled.
        far_no_width = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" FontFamily="DG2_LCD" '
            'TextAlignment="Right" Canvas.Left="1000" Canvas.Top="350" FontSize="40"/>'
        )
        self.assertIsNotNone(self._find_gear_page(far_no_width))
        near_no_width = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" FontFamily="DG2_LCD" '
            'TextAlignment="Right" Canvas.Left="800" Canvas.Top="350" FontSize="40"/>'
        )
        self.assertIsNone(self._find_gear_page(near_no_width))

        # 6. Positive kerning widens worst-case span and prevents false culling when it enters crop.
        #    Right-aligned Speed (4 chars) at Left=800, W=80 (bx1=880), sz=40:
        #    Without pos kern: span=84, pad_x=21.5 -> lo_x=774.5 >= 692 (culled).
        #    With max_pos_kern=1.0: span=(4*0.525 + 3*1.0)*40 = 204 -> lo_x=654.5 < 692 (NOT culled).
        kern_font = gauges._Font("DG2_LCD", self.font.ascent, self.font.glyphs, set(), max_pos_kern=1.0)
        near_right = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" Text="{Binding Speed}" FontFamily="DG2_LCD" '
            'TextAlignment="Right" Canvas.Left="800" Canvas.Top="350" Width="80" FontSize="40"/>'
        )
        self.assertIsNotNone(self._find_gear_page(near_right, fonts={"DG2_LCD": self.font}))
        self.assertIsNone(self._find_gear_page(near_right, fonts={"DG2_LCD": kern_font}))

    def test_fractional_rectangle_enabled_for_gear_and_speed_islands(self):
        # 1. {Binding Gear} island with fractional Rectangle top edge (like MCL_650S_15 y=236.667).
        #    Root bg is #FF2F2F2F (47); Black rect starts at Canvas.Top=335.667 -> at 0.5x scale y=167.8335.
        xy = np.array([[590.0, 334.0], [690.0, 334.0], [690.0, 422.0], [590.0, 422.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_sub(xy, ix)
        children = """
            <Rectangle x:Name="Gear_BG" Fill="Black" Canvas.Left="580" Canvas.Top="335.667" Width="120" Height="100"/>
            <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Gear" Text="{Binding Gear}"
                FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center"
                Canvas.Left="610" Canvas.Top="346" Width="60" FontSize="56"/>
        """
        page = _page(children, background="#FF2F2F2F")
        page.find("{*}Canvas").set("Width", "1280")
        page.find("{*}Canvas").set("Height", "720")
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            panel = gauges.find({}, archive, "Test", [("dash", sub, uv, ix)], font=self.font)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.gear)
        # Verify fractional AA blend on the top edge row (neither pure 47 nor pure 0).
        col0 = panel.gear.tiles[0][:, 0, 0]
        self.assertTrue(((col0 > 0) & (col0 < 47)).any())

        # 2. {Binding Speed} island with fractional Rectangle inside crop (like POR_CarreraGT_03).
        s_xy = np.array([[258.0, 486.0], [498.0, 486.0], [498.0, 558.0], [258.0, 558.0]], dtype=float)
        s_sec, s_sub, s_uv = self._make_sub(s_xy, ix)
        s_res = '<f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" UseMPH="False"/>'
        s_children = """
            <Rectangle x:Name="BG_Speed" Fill="Black" Canvas.Left="269.75" Canvas.Top="476.671" Width="215" Height="90"/>
            <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Speed" Text="{Binding Speed}"
                FontFamily="DG5_QuartzMS" Foreground="White" TextAlignment="Right"
                Canvas.Left="265" Canvas.Top="488" Width="210" FontSize="64"/>
        """
        s_page = _page(s_children, resources=s_res, background="#FF3B3B3B")
        s_page.find("{*}Canvas").set("Width", "1280")
        s_page.find("{*}Canvas").set("Height", "720")
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(s_page))
            s_panel = gauges.find({}, archive, "Test", [("dash", s_sub, s_uv, ix)], font=self.mono)
        self.assertIsNotNone(s_panel)
        self.assertIsNotNone(s_panel.speed)
        self.assertFalse(s_panel.speed.use_mph)
        self.assertEqual(s_panel.provides({"dash": s_sec}), ("speed",))
        # Left edge at x=269.75 produces fractional AA pixel between 0 and 59 on complement buffer.
        row_mid = s_panel.speed.comp_pixels[s_panel.speed.comp_pixels.shape[0] // 2, :, 0]
        self.assertTrue(((row_mid > 0) & (row_mid < 59)).any())

    def test_loop_blinn_coarse_2x2_pixel_quad_derivatives(self):
        # Curved Loop-Blinn triangle (u in [0, 1], v in [0, 1], sign = -1) where d = -(v - u^2) is quadratic.
        # On a quadratic field, DX11 deriv_rtx_coarse / deriv_rty_coarse (PS 0x56c9970 / 0x576a950)
        # evaluate 2x2 finite differences anchored at render-target (x_rt & ~1, y_rt & ~1),
        # differing from analytic point gradients and remaining invariant to crop origin (x0, y0).
        tri = np.array(
            [
                [-0.5, 0.0, 0.0, 0.0],
                [-1.5, 0.0, 1.0, 0.0],
                [-1.5, 1.0, 1.0, 1.0],
            ],
            dtype=float,
        )
        font = gauges._Font("Moire", 1.0, {"0": gauges._Glyph(1.0, tri[None, ...])}, set())
        cov_a = gauges._vfont_coverage(
            font,
            "0",
            (10, 10, 30, 30),
            left=10.0,
            top=10.0,
            width=20.0,
            size=16.0,
            align="Center",
            scale_x=1.0,
            opacity=1.0,
            scale=1.0,
        )
        # Shifted crop origin by an ODD offset (11, 11) must give bit-identical coverage on overlapping
        # render-target coordinates [12..28) x [12..28) because quads align to render-target (x_rt & ~1, y_rt & ~1).
        cov_b = gauges._vfont_coverage(
            font,
            "0",
            (11, 11, 29, 29),
            left=10.0,
            top=10.0,
            width=20.0,
            size=16.0,
            align="Center",
            scale_x=1.0,
            opacity=1.0,
            scale=1.0,
        )
        np.testing.assert_array_equal(cov_a[2:18, 2:18], cov_b[1:17, 1:17])

        # Verify exact match against manual 2x2 coarse finite differences on an interior partial pixel,
        # and confirm it differs from analytic point gradient on the quadratic curve.
        canvas_x, canvas_y, u, v, sign = gauges._vfont_glyph_xy(
            font, "0", left=10.0, top=10.0, width=20.0, size=16.0, align="Center", scale_x=1.0
        )
        xy = np.stack((canvas_x[0], canvas_y[0]), axis=-1)
        inv = np.linalg.inv(xy[:2] - xy[2])
        du, dv, ds = u[0, :2] - u[0, 2], v[0, :2] - v[0, 2], sign[0, :2] - sign[0, 2]

        def eval_d(x_rt: int, y_rt: int) -> float:
            w = (np.array([x_rt + 0.5, y_rt + 0.5]) - xy[2]) @ inv
            return float(((w @ dv + v[0, 2]) - (w @ du + u[0, 2]) ** 2) * (w @ ds + sign[0, 2]))

        found_diff_from_analytic = False
        for y_rt in range(12, 28):
            for x_rt in range(12, 28):
                val = cov_a[y_rt - 10, x_rt - 10]
                if not (0.05 < val < 0.95):
                    continue
                qx, qy = x_rt & ~1, y_rt & ~1
                d_cur = eval_d(x_rt, y_rt)
                ddx_c = eval_d(qx + 1, qy) - eval_d(qx, qy)
                ddy_c = eval_d(qx, qy + 1) - eval_d(qx, qy)
                expected = float(np.clip(0.5 + d_cur / math.hypot(ddx_c, ddy_c), 0.0, 1.0))
                self.assertAlmostEqual(val, expected, places=12)
                # Analytic gradient at (x_rt, y_rt)
                w = (np.array([x_rt + 0.5, y_rt + 0.5]) - xy[2]) @ inv
                uu = float(w @ du + u[0, 2])
                gu, gv = inv @ du, inv @ dv
                gd_ana = (gv - 2.0 * uu * gu) * (-1.0)
                ana = float(np.clip(0.5 + d_cur / float(np.linalg.norm(gd_ana)), 0.0, 1.0))
                if abs(val - ana) > 1e-3:
                    found_diff_from_analytic = True
        self.assertTrue(found_diff_from_analytic)

    def test_dual_binding_gear_islands_pack_into_disjoint_bc3_columns(self):
        # Two disjoint {Binding Gear} islands on the same page (like FOR_FiestaSTRX43_15)
        # must both be packed right-to-left into disjoint BC3 columns instead of dropping as ambiguous.
        xy = np.array(
            [
                # Island 0: x in [414, 488], y in [154, 246]
                [414.0, 154.0],
                [488.0, 154.0],
                [488.0, 246.0],
                [414.0, 246.0],
                # Island 1: x in [1146, 1210], y in [38, 128]
                [1146.0, 38.0],
                [1210.0, 38.0],
                [1210.0, 128.0],
                [1146.0, 128.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        sec, sub, uv = self._make_sub(xy, ix)
        children = """
            <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Gear" Text="{Binding Gear}"
                FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center"
                Canvas.Left="410" Canvas.Top="162" Width="80" FontSize="60"/>
            <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Gear_2" Text="{Binding Gear}"
                FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center"
                Canvas.Left="1140" Canvas.Top="46" Width="76" FontSize="60"/>
        """
        page = _page(children, background="Black")
        page.find("{*}Canvas").set("Width", "1280")
        page.find("{*}Canvas").set("Height", "720")
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            panel = gauges.find({}, archive, "Test", [("dash", sub, uv, ix)], font=self.font)
        self.assertIsNotNone(panel)
        self.assertEqual(len(panel.gears), 2)
        g0, g1 = panel.gears
        # Strictly disjoint atlas columns packed right-to-left.
        self.assertEqual(g0.col_x + g0.col_w, panel.atlas_w)
        self.assertEqual(g1.col_x + g1.col_w, g0.col_x)
        fit = panel.bind(
            CockpitFit(None, {}, (), (), "", {}, {}, {}),
            cull_sections([sec], {(0, 0): {0, 1, 2, 3}}),
            vo3d_data=_fake_vo3d(6),
        )
        self.assertEqual(fit.digital_displays["gear"], 2)
        self.assertEqual(len(fit.digital_displays["gear_islands"]), 2)
        self.assertEqual([q.slot for q in fit.digital_plan.quads], [digital_dash.GEAR, digital_dash.GEAR])


class Part5bLiveTachLedTests(unittest.TestCase):
    def setUp(self):
        self.font = _dg2_synthetic_font()

    def _make_sub(self, xy: np.ndarray, ix: np.ndarray):
        zero = (0.0, 0.0, 0.0)
        sec = carbin.Section("dash", zero, zero, zero)
        sec.lod0_vertices = [carbin.Vertex((float(x) * 1e-3, float(y) * 1e-3, 0.5), (), (), zero) for x, y in xy]
        sub = carbin.SubSection("interior", 0, 4, (), ix.ravel().tolist())
        sec.subsections.append(sub)
        uv = (xy - (0, 720)) / (1280, -720)
        return sec, sub, uv

    def _find_archive(self, page: ElementTree.Element, sub, uv, ix, swatches: dict[str, np.ndarray]):
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("UI/Test.xaml", ElementTree.tostring(page))
            for rel in swatches:
                archive.writestr(f"UI/{rel}.swatchbin", rel.encode())
            data = {rel.encode(): img for rel, img in swatches.items()}
            with patch.object(gauges, "_swatch", side_effect=lambda _, blob, _fmt: data[blob]):
                return gauges.find({}, archive, "Test", [("dash", sub, uv, ix)], font=self.font)

    @staticmethod
    def _eval_decoded_tach_op(dec_rgba: np.ndarray, layer_idx: int, rpm: float) -> float:
        """Evaluate FORZA_Dashboard opacity(track, address) directly from DXT5-decoded alpha bytes."""
        xx, yy = (layer_idx % 2) * 256, (layer_idx // 2) * 4

        def field(i: int) -> float:
            return float(dec_rgba[yy + 1, xx + 2 * i, 3]) / 255.0

        def word(i: int) -> float:
            return round(255.0 * (field(i) + 256.0 * field(i + 1)))

        tach_max = word(62)
        dur = word(0)
        t = min(1.0, max(0.0, rpm / max(1.0, tach_max))) * dur
        count = int(round(255.0 * field(2)))
        t0 = word(3)
        v0 = word(5) / 65535.0
        for idx in range(1, count):
            k = 3 + 8 * idx
            t1 = word(k)
            v1 = word(k + 2) / 65535.0
            if t <= t1:
                s = min(1.0, max(0.0, (t - t0) / (t1 - t0))) if t1 > t0 else (1.0 if t > t0 else 0.0)
                r = 1.0 - s
                h1 = word(k - 4) / 65535.0
                h2 = word(k - 2) / 65535.0
                return r * r * r * v0 + 3 * r * r * s * h1 + 3 * r * s * s * h2 + s * s * s * v1
            t0, v0 = t1, v1
        return v0

    def test_tach_visibility_opacity_and_dxt5_control_roundtrip(self):
        from PIL import Image

        xy = np.array([[100.0, 200.0], [220.0, 200.0], [220.0, 240.0], [100.0, 240.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        sec, sub, uv = self._make_sub(xy, ix)
        led_img = np.zeros((16, 16, 4), dtype=np.uint8)
        led_img[:, :, :] = (240, 40, 20, 255)
        resources = """
            <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" MaxRpm="8000"/>
            <Storyboard x:Key="Tach">
                <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Bar1">
                    <EasingDoubleKeyFrame KeyTime="0:0:0.5" Value="0"/>
                    <EasingDoubleKeyFrame KeyTime="0:0:0.6" Value="1"/>
                </DoubleAnimationUsingKeyFrames>
                <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Led2">
                    <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                    <DiscreteObjectKeyFrame KeyTime="0:0:0.75" Value="{x:Static Visibility.Visible}"/>
                </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        children = """
            <Rectangle x:Name="Bar1" Fill="#FF00FF40" Canvas.Left="110" Canvas.Top="210" Width="20" Height="20" Opacity="0"/>
            <Image x:Name="Led2" Source="game:/media/cars/TEST/UI/led.png" Stretch="Fill"
                Canvas.Left="150" Canvas.Top="210" Width="16" Height="16" Visibility="Hidden"/>
            <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>
        """
        page = _page(children, resources=resources, background="Black")
        page.find("{*}Canvas").set("Width", "1280")
        page.find("{*}Canvas").set("Height", "720")
        panel = self._find_archive(page, sub, uv, ix, {"led": led_img})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        self.assertEqual(panel.tach.max_rpm, 8000)
        self.assertEqual(len(panel.tach.layers), 2)

        fit = panel.bind(CockpitFit(None, {}, (), (), "", {}, {}, {}), cull_sections([sec], {(0, 0): {0, 1}}))
        self.assertEqual(fit.digital, 2)
        self.assertEqual(fit.digital_displays["source"], "FH4 live tach LEDs")
        self.assertEqual(fit.digital_displays["tach_layers"], 2)
        self.assertEqual(len(fit.digital_plan.tracks), 2)
        self.assertEqual(len(fit.digital_plan.layers), 2)
        # FORZA_Dashboard negative slot code = -(1 + first + 128 * last) = -(1 + 0 + 128 * 1) = -129
        self.assertEqual(fit.digital_plan.quads[0].slot, (-129, 0))

        # Encode to DXT5 and decode back: verify control bytes survive lossless and shader curves evaluate accurately.
        dds = digital_dash.dxt5_dds(512, 512, fit.digital_plan.rgba)
        dec = np.asarray(Image.open(BytesIO(dds)).convert("RGBA"), dtype=np.uint8)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec, 0, 0.0), 0.0, places=3)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec, 0, 4400.0), 0.5, places=2)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec, 0, 5000.0), 1.0, places=3)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec, 1, 5900.0), 0.0, places=3)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec, 1, 6100.0), 1.0, places=3)

    def test_tach_loaded_flash_merge_and_ungated_rejection(self):
        from PIL import Image

        xy = np.array([[100.0, 200.0], [200.0, 200.0], [200.0, 240.0], [100.0, 240.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        sec, sub, uv = self._make_sub(xy, ix)
        led_img = np.full((16, 16, 4), (0, 220, 40, 255), dtype=np.uint8)

        def build_page(*, gate_hidden_at_zero: bool) -> ElementTree.Element:
            v0 = "Hidden" if gate_hidden_at_zero else "Visible"
            return ElementTree.fromstring(f"""
                <Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
                      xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
                      xmlns:f="clr-namespace:ForzaUI">
                  <Page.Resources>
                    <f:DigitalGaugeConfig x:Key="Cfg" MaxRpm="8000"/>
                    <Storyboard x:Key="Shift Lights Progress">
                      <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="L1_On">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{{x:Static Visibility.Hidden}}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.65" Value="{{x:Static Visibility.Visible}}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.9" Value="{{x:Static Visibility.Hidden}}"/>
                      </ObjectAnimationUsingKeyFrames>
                      <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="FLASHING">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{{x:Static Visibility.{v0}}}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.9" Value="{{x:Static Visibility.Visible}}"/>
                      </ObjectAnimationUsingKeyFrames>
                    </Storyboard>
                    <Storyboard x:Key="Shift Lights Flash" RepeatBehavior="Forever">
                      <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="L1_Flashing">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{{x:Static Visibility.Visible}}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.25" Value="{{x:Static Visibility.Hidden}}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.5" Value="{{x:Static Visibility.Visible}}"/>
                      </ObjectAnimationUsingKeyFrames>
                    </Storyboard>
                  </Page.Resources>
                  <Page.Triggers>
                    <EventTrigger RoutedEvent="FrameworkElement.Loaded">
                      <BeginStoryboard Storyboard="{{StaticResource Shift Lights Flash}}"/>
                    </EventTrigger>
                  </Page.Triggers>
                  <Canvas Width="1280" Height="720" Background="Black">
                    <Image x:Name="L1_On" Source="game:/media/cars/TEST/UI/led.png" Stretch="Fill"
                        Canvas.Left="120" Canvas.Top="210" Width="16" Height="16" Visibility="Hidden"/>
                    <Canvas x:Name="FLASHING" Visibility="{v0}">
                      <Image x:Name="L1_Flashing" Source="game:/media/cars/TEST/UI/led.png" Stretch="Fill"
                          Canvas.Left="120" Canvas.Top="210" Width="16" Height="16"/>
                    </Canvas>
                    <f:StoryboardController SeekPct="{{Binding Tach}}" Target="{{StaticResource Shift Lights Progress}}"/>
                  </Canvas>
                </Page>
            """)

        # Properly gated FLASHING merges L1_On [0.65, 0.90) + L1_Flashing [0.90, 1.0] into 1 steady layer [0.65, 1.0].
        panel = self._find_archive(build_page(gate_hidden_at_zero=True), sub, uv, ix, {"led": led_img})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.tach.layers), 1)
        fit = panel.bind(CockpitFit(None, {}, (), (), "", {}, {}, {}), cull_sections([sec], {(0, 0): {0, 1}}))
        dec = np.asarray(Image.open(BytesIO(digital_dash.dxt5_dds(512, 512, fit.digital_plan.rgba))).convert("RGBA"))
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec, 0, 5000.0), 0.0, places=3)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec, 0, 5300.0), 1.0, places=3)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec, 0, 7900.0), 1.0, places=3)

        # Ungated (ancestor already Visible at t=0) is rejected.
        self.assertIsNone(self._find_archive(build_page(gate_hidden_at_zero=False), sub, uv, ix, {"led": led_img}))

    def test_tach_static_foreground_fold_exact_affine(self):
        from dsfforza.convert import forza_materials as fm

        xy = np.array([[100.0, 200.0], [160.0, 200.0], [160.0, 240.0], [100.0, 240.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_sub(xy, ix)
        resources = """
            <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" MaxRpm="8000"/>
            <Storyboard x:Key="Tach">
                <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Led">
                    <EasingDoubleKeyFrame KeyTime="0" Value="0"/>
                    <EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>
                </DoubleAnimationUsingKeyFrames>
            </Storyboard>
        """
        # Red LED beneath a 0.5-opacity blue static veil over a grey base.
        children = """
            <Rectangle x:Name="Led" Fill="#FFFF0000" Canvas.Left="110" Canvas.Top="210" Width="20" Height="20" Opacity="0"/>
            <Rectangle x:Name="Veil" Fill="#FF0000FF" Canvas.Left="100" Canvas.Top="200" Width="60" Height="40" Opacity="0.5"/>
            <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>
        """
        page = _page(children, resources=resources, background="#FF404040")
        page.find("{*}Canvas").set("Width", "1280")
        page.find("{*}Canvas").set("Height", "720")
        panel = self._find_archive(page, sub, uv, ix, {})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        tile = panel.tach.layers[0].tile
        # Interior pixel (10, 10) of folded tile: L=(1,0,0) a=1 under F=(0,0,1) f_a=0.5
        # => e_premul_folded = 1.0 * (0,0,0.5) + 0.5 * (1,0,0) = (0.5, 0, 0.5) in EDRAM.
        e_decoded = fm.srgb_to_linear(tile[10, 10, :3].astype(np.float32) / 255.0)
        np.testing.assert_allclose(e_decoded, [0.5, 0.0, 0.5], atol=0.01)
        self.assertEqual(int(tile[10, 10, 3]), 255)

    def test_tach_coexists_with_dual_live_gear_and_zero_bc3_bleed(self):
        from PIL import Image

        # Two disjoint {Binding Gear} islands + one {Binding Tach} LED island (like FOR_FiestaSTRX43_15).
        xy = np.array(
            [
                # Gear 0
                [414.0, 154.0],
                [488.0, 154.0],
                [488.0, 246.0],
                [414.0, 246.0],
                # Gear 1
                [1146.0, 38.0],
                [1210.0, 38.0],
                [1210.0, 128.0],
                [1146.0, 128.0],
                # Tach LED island
                [520.0, 150.0],
                [640.0, 150.0],
                [640.0, 210.0],
                [520.0, 210.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7], [8, 9, 10], [8, 10, 11]], dtype=int)
        sec, sub, uv = self._make_sub(xy, ix)
        resources = """
            <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" MaxRpm="8000"/>
            <Storyboard x:Key="Tach">
                <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Led1">
                    <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                    <DiscreteObjectKeyFrame KeyTime="0:0:0.7" Value="{x:Static Visibility.Visible}"/>
                </ObjectAnimationUsingKeyFrames>
                <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Led2">
                    <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                    <DiscreteObjectKeyFrame KeyTime="0:0:0.85" Value="{x:Static Visibility.Visible}"/>
                </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        children = """
            <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Gear" Text="{Binding Gear}"
                FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center"
                Canvas.Left="410" Canvas.Top="162" Width="80" FontSize="60"/>
            <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Gear_2" Text="{Binding Gear}"
                FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center"
                Canvas.Left="1140" Canvas.Top="46" Width="76" FontSize="60"/>
            <Rectangle x:Name="Led1" Fill="#FF00FF00" Canvas.Left="535" Canvas.Top="165" Width="24" Height="24" Visibility="Hidden"/>
            <Rectangle x:Name="Led2" Fill="#FFFF0000" Canvas.Left="590" Canvas.Top="165" Width="24" Height="24" Visibility="Hidden"/>
            <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>
        """
        page = _page(children, resources=resources, background="Black")
        page.find("{*}Canvas").set("Width", "1280")
        page.find("{*}Canvas").set("Height", "720")
        panel = self._find_archive(page, sub, uv, ix, {})
        self.assertIsNotNone(panel)
        self.assertEqual(len(panel.gears), 2)
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.tach.layers), 2)

        # Full bind: both gear columns and tach layers share 512x512 atlas with zero BC3 bleed.
        fit = panel.bind(
            CockpitFit(None, {}, (), (), "", {}, {}, {}),
            cull_sections([sec], {(0, 0): {0, 1, 2, 3, 4, 5}}),
            vo3d_data=_fake_vo3d(6),
        )
        self.assertEqual(fit.digital_displays["gear"], 2)
        self.assertEqual(fit.digital_displays["tach_layers"], 2)
        self.assertEqual(len(fit.digital_plan.tracks), 2)
        aw, ah = fit.digital_plan.width, fit.digital_plan.height
        rgba1 = np.frombuffer(fit.digital_plan.rgba, np.uint8).reshape(ah, aw, 4).copy()
        dec1 = np.asarray(
            Image.open(BytesIO(digital_dash.dxt5_dds(aw, ah, bytearray(rgba1.tobytes())))).convert("RGBA")
        )
        # Gear cells survive intact even with tach control bytes in alpha row 0..4!
        for g_isl in panel.gears:
            rgba2 = rgba1.copy()
            occ = np.zeros(ah, bool)
            for _, b0, b1 in g_isl.cells:
                occ[b0:b1] = True
            rgba2[~occ, g_isl.col_x : g_isl.col_x + g_isl.col_w, :3] = (0, 255, 255)
            dec2 = np.asarray(
                Image.open(BytesIO(digital_dash.dxt5_dds(aw, ah, bytearray(rgba2.tobytes())))).convert("RGBA")
            )
            for _, b0, b1 in g_isl.cells:
                np.testing.assert_array_equal(
                    dec1[b0:b1, g_isl.col_x : g_isl.col_x + g_isl.col_w, :3],
                    dec2[b0:b1, g_isl.col_x : g_isl.col_x + g_isl.col_w, :3],
                )
        # Control bytes decode accurately for both layers.
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec1, 0, 5000.0), 0.0, places=3)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec1, 0, 6000.0), 1.0, places=3)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec1, 1, 6000.0), 0.0, places=3)
        self.assertAlmostEqual(self._eval_decoded_tach_op(dec1, 1, 7200.0), 1.0, places=3)

        # If all tach faces are culled, tracks/layers stay empty (Volt shader remains untouched).
        fit_culled = panel.bind(
            CockpitFit(None, {}, (), (), "", {}, {}, {}),
            cull_sections([sec], {(0, 0): {0, 1, 2, 3}}),
            vo3d_data=_fake_vo3d(6),
        )
        self.assertEqual(fit_culled.digital_plan.tracks, [])
        self.assertEqual(fit_culled.digital_plan.layers, [])
        self.assertNotIn("tach_layers", fit_culled.digital_displays)

    def test_tach_rejects_invalid_config_conflicts_and_quadratic_chain(self):
        xy = np.array([[100.0, 200.0], [180.0, 200.0], [180.0, 240.0], [100.0, 240.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_sub(xy, ix)

        def build(max_rpm='MaxRpm="8000"', sb_extra="", extra_tracks="", extra_sb="", extra_child=""):
            res = f"""
                <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" {max_rpm}/>
                <Storyboard x:Key="Tach" {sb_extra}>
                    <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Led">
                        <EasingDoubleKeyFrame KeyTime="0:0:0.2" Value="0"/>
                        <EasingDoubleKeyFrame KeyTime="0:0:0.8" Value="1"/>
                    </DoubleAnimationUsingKeyFrames>
                    {extra_tracks}
                </Storyboard>
                {extra_sb}
            """
            ch = f"""
                <Canvas x:Name="Group">
                    <Rectangle x:Name="Led" Fill="White" Canvas.Left="110" Canvas.Top="210" Width="20" Height="20" Opacity="0"/>
                </Canvas>
                {extra_child}
                <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{{Binding Tach}}" Target="{{StaticResource Tach}}"/>
            """
            p = _page(ch, resources=res, background="Black")
            p.find("{*}Canvas").set("Width", "1280")
            p.find("{*}Canvas").set("Height", "720")
            return p

        # Baseline valid.
        self.assertIsNotNone(self._find_archive(build(), sub, uv, ix, {}))
        # A fuel fill can change off the LED island, but cannot be frozen over the LED.
        fuel = '<Rectangle x:Name="Fuel" Fill="White" Canvas.Top="210" Width="20" Height="20"/>'
        page = build(extra_tracks=_FUEL_FILL, extra_child=fuel)
        self.assertIsNotNone(self._find_archive(page, sub, uv, ix, {}).tach)
        page.find("{*}Canvas/{*}Rectangle").set("Canvas.Left", "110")
        self.assertIsNone(self._find_archive(page, sub, uv, ix, {}))
        # Invalid MaxRpm.
        for bad in ('MaxRpm="0"', 'MaxRpm="0.0"', 'MaxRpm="-1000"', 'MaxRpm="8000.5"', 'MaxRpm="70000"', ""):
            self.assertIsNone(self._find_archive(build(max_rpm=bad), sub, uv, ix, {}), bad)
        # Repeating / AutoReverse / Duration storyboard rejected.
        for bad_sb in ('RepeatBehavior="Forever"', 'AutoReverse="True"', 'Duration="0:0:2"'):
            self.assertIsNone(self._find_archive(build(sb_extra=bad_sb), sub, uv, ix, {}), bad_sb)
        # Simultaneous linear opacity ramps on ancestor Group + child Led produce quadratic opacity -> rejected.
        quad = """
            <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Group">
                <EasingDoubleKeyFrame KeyTime="0:0:0.2" Value="0"/>
                <EasingDoubleKeyFrame KeyTime="0:0:0.8" Value="1"/>
            </DoubleAnimationUsingKeyFrames>
        """
        self.assertIsNone(self._find_archive(build(extra_tracks=quad), sub, uv, ix, {}))
        # Conflicting controlled storyboard targeting Led -> rejected.
        conflict = """
            <Storyboard x:Key="Other">
                <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Led">
                    <EasingDoubleKeyFrame KeyTime="0" Value="1"/>
                </DoubleAnimationUsingKeyFrames>
            </Storyboard>
        """
        ctrl2 = '<f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{Binding Fuel}" Target="{StaticResource Other}"/>'
        self.assertIsNone(self._find_archive(build(extra_sb=conflict, extra_child=ctrl2), sub, uv, ix, {}))

    def test_tach_rejects_non_tach_target_inside_tach_canvas(self):
        # A Rectangle or Image targeted by an unrelated storyboard ({Binding Fuel}) inside a Canvas
        # targeted by {Binding Tach} must be rejected instead of silently frozen as a tach layer.
        xy = np.array([[100.0, 200.0], [200.0, 200.0], [200.0, 240.0], [100.0, 240.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_sub(xy, ix)
        img = np.full((16, 16, 4), (200, 100, 0, 255), dtype=np.uint8)
        for leaf_xml, leaf_name in (
            (
                '<Rectangle x:Name="FuelRect" Fill="White" Canvas.Left="110" Canvas.Top="210" Width="20" Height="20" Opacity="0"/>',
                "FuelRect",
            ),
            (
                '<Image x:Name="FuelImg" Source="game:/media/cars/TEST/UI/led.png" Stretch="Fill" '
                'Canvas.Left="110" Canvas.Top="210" Width="16" Height="16" Opacity="0"/>',
                "FuelImg",
            ),
        ):
            resources = f"""
                <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Cfg" MaxRpm="8000"/>
                <Storyboard x:Key="Tach">
                    <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="TachGroup">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{{x:Static Visibility.Hidden}}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.7" Value="{{x:Static Visibility.Visible}}"/>
                    </ObjectAnimationUsingKeyFrames>
                </Storyboard>
                <Storyboard x:Key="FuelAnim">
                    <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="{leaf_name}">
                        <EasingDoubleKeyFrame KeyTime="0" Value="0"/>
                        <EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>
                    </DoubleAnimationUsingKeyFrames>
                </Storyboard>
            """
            children = f"""
                <Canvas x:Name="TachGroup" Visibility="Hidden">
                    {leaf_xml}
                </Canvas>
                <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{{Binding Tach}}" Target="{{StaticResource Tach}}"/>
                <f:StoryboardController xmlns:f="clr-namespace:ForzaUI" SeekPct="{{Binding Fuel}}" Target="{{StaticResource FuelAnim}}"/>
            """
            page = _page(children, resources=resources, background="Black")
            page.find("{*}Canvas").set("Width", "1280")
            page.find("{*}Canvas").set("Height", "720")
            self.assertIsNone(self._find_archive(page, sub, uv, ix, {"led": img}), leaf_name)

    def test_tach_loaded_flash_strict_repeat_t0_and_conflict_checks(self):
        xy = np.array([[100.0, 200.0], [200.0, 200.0], [200.0, 240.0], [100.0, 240.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_sub(xy, ix)
        led_img = np.full((16, 16, 4), (0, 220, 40, 255), dtype=np.uint8)

        def make_flash_page(sb_xml: str, extra_triggers: str = "") -> ElementTree.Element:
            return ElementTree.fromstring(f"""
                <Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
                      xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
                      xmlns:f="clr-namespace:ForzaUI">
                  <Page.Resources>
                    <f:DigitalGaugeConfig x:Key="Cfg" MaxRpm="8000"/>
                    <Storyboard x:Key="Shift Lights Progress">
                      <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="FLASHING">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{{x:Static Visibility.Hidden}}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.9" Value="{{x:Static Visibility.Visible}}"/>
                      </ObjectAnimationUsingKeyFrames>
                    </Storyboard>
                    {sb_xml}
                  </Page.Resources>
                  <Page.Triggers>
                    <EventTrigger RoutedEvent="FrameworkElement.Loaded">
                      <BeginStoryboard Storyboard="{{StaticResource Shift Lights Flash}}"/>
                      {extra_triggers}
                    </EventTrigger>
                  </Page.Triggers>
                  <Canvas Width="1280" Height="720" Background="Black">
                    <Canvas x:Name="FLASHING" Visibility="Hidden">
                      <Image x:Name="L1_Flashing" Source="game:/media/cars/TEST/UI/led.png" Stretch="Fill"
                          Canvas.Left="120" Canvas.Top="210" Width="16" Height="16"/>
                    </Canvas>
                    <f:StoryboardController SeekPct="{{Binding Tach}}" Target="{{StaticResource Shift Lights Progress}}"/>
                  </Canvas>
                </Page>
            """)

        # (a) Single-play Loaded startup storyboard (RepeatBehavior omitted, like CAD_ATSV_16) must NOT enter flash_t0.
        single_play = """
            <Storyboard x:Key="Shift Lights Flash">
              <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="L1_Flashing">
                <EasingDoubleKeyFrame KeyTime="0" Value="1"/>
                <EasingDoubleKeyFrame KeyTime="0:0:1" Value="0"/>
              </DoubleAnimationUsingKeyFrames>
            </Storyboard>
        """
        p_single = make_flash_page(single_play)
        plan_single = gauges._parse_tach_plan(p_single)
        self.assertIsNotNone(plan_single)
        self.assertEqual(plan_single.flash_t0, {})
        self.assertIsNone(self._find_archive(p_single, sub, uv, ix, {"led": led_img}))

        # (b) Track-level RepeatBehavior="2x" rejected even when Storyboard has RepeatBehavior="Forever".
        bad_repeat = """
            <Storyboard x:Key="Shift Lights Flash" RepeatBehavior="Forever">
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="L1_Flashing" RepeatBehavior="2x">
                <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Visible}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.25" Value="{x:Static Visibility.Hidden}"/>
              </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        self.assertIsNone(self._find_archive(make_flash_page(bad_repeat), sub, uv, ix, {"led": led_img}))

        # (c) First keyframe kfs[0][0] > 0, or t=0 Hidden/Collapsed/Opacity=0 rejected (and not swallowed into flash_sbs).
        for bad_kfs in (
            """
            <Storyboard x:Key="Shift Lights Flash" RepeatBehavior="Forever">
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="L1_Flashing">
                <DiscreteObjectKeyFrame KeyTime="0:0:0.25" Value="{x:Static Visibility.Visible}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.5" Value="{x:Static Visibility.Hidden}"/>
              </ObjectAnimationUsingKeyFrames>
            </Storyboard>
            """,
            """
            <Storyboard x:Key="Shift Lights Flash" RepeatBehavior="Forever">
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="L1_Flashing">
                <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Collapsed}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.25" Value="{x:Static Visibility.Visible}"/>
              </ObjectAnimationUsingKeyFrames>
            </Storyboard>
            """,
            """
            <Storyboard x:Key="Shift Lights Flash" RepeatBehavior="Forever">
              <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="L1_Flashing">
                <EasingDoubleKeyFrame KeyTime="0" Value="0"/>
                <EasingDoubleKeyFrame KeyTime="0:0:0.25" Value="1"/>
              </DoubleAnimationUsingKeyFrames>
            </Storyboard>
            """,
        ):
            p_bad = make_flash_page(bad_kfs)
            plan_bad = gauges._parse_tach_plan(p_bad)
            self.assertIsNotNone(plan_bad)
            self.assertEqual(plan_bad.flash_sb_keys, frozenset())
            self.assertEqual(plan_bad.flash_t0, {})
            self.assertIsNone(self._find_archive(p_bad, sub, uv, ix, {"led": led_img}))

        # (d) Duplicate conflicting (target, prop) across two Loaded Forever storyboards rejected.
        dup_flash = """
            <Storyboard x:Key="Shift Lights Flash" RepeatBehavior="Forever">
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="L1_Flashing">
                <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Visible}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.25" Value="{x:Static Visibility.Hidden}"/>
              </ObjectAnimationUsingKeyFrames>
            </Storyboard>
            <Storyboard x:Key="Shift Lights Flash 2" RepeatBehavior="Forever">
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="L1_Flashing">
                <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Visible}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.5" Value="{x:Static Visibility.Hidden}"/>
              </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        p_dup = make_flash_page(dup_flash, '<BeginStoryboard Storyboard="{StaticResource Shift Lights Flash 2}"/>')
        plan_dup = gauges._parse_tach_plan(p_dup)
        self.assertIsNotNone(plan_dup)
        self.assertIn("L1_Flashing", plan_dup.unsupported)
        self.assertIsNone(self._find_archive(p_dup, sub, uv, ix, {"led": led_img}))

    def test_sum_curves_requires_disjoint_support(self):
        # Strictly disjoint steps [0.65, 0.90) + [0.90, 1.0] merge cleanly to [0.65, 1.0].
        ca = ((0.0, 0.0, 0.0), (0.65, 0.0, 1.0), (0.9, 1.0, 0.0), (1.0, 0.0, 0.0))
        cb = ((0.0, 0.0, 0.0), (0.9, 0.0, 1.0), (1.0, 1.0, 1.0))
        merged = gauges._sum_curves(ca, cb)
        self.assertEqual(merged, ((0.0, 0.0, 0.0), (0.65, 0.0, 1.0), (1.0, 1.0, 1.0)))

        # Overlapping constant 0.5 + 0.5 must NOT merge (exact source-over is 0.5 + 0.5 - 0.25*a != 1.0).
        half = ((0.0, 0.5, 0.5), (1.0, 0.5, 0.5))
        self.assertIsNone(gauges._sum_curves(half, half))

        # Crossing ramps on (0.4, 0.6): zero at endpoints of the other, but both positive on the open interior.
        ramp_down = ((0.0, 0.0, 0.0), (0.4, 0.0, 1.0), (0.6, 0.0, 0.0), (1.0, 0.0, 0.0))
        ramp_up = ((0.0, 0.0, 0.0), (0.4, 0.0, 0.0), (0.6, 1.0, 1.0), (1.0, 1.0, 1.0))
        self.assertIsNone(gauges._sum_curves(ramp_down, ramp_up))

    def test_tach_disjoint_commutation_identity_canvas_auto_image_and_scaled_offcrop(self):
        # Exercises all Part 5B follow-up derivations together:
        # 1. Identity <Canvas.RenderTransform> accepted on Shift_Lights (non-identity rejected);
        # 2. WPF Auto single-dimension <Image> (Width="64", omitted Height on 64x64 sprite);
        # 3. Static un-animated Visibility="Hidden" overlay skipped without blocking island;
        # 4. Time-disjoint Led_On + Led_Flash commutes past intervening Low_On into 1 layer (2 total);
        # 5. Exact .vfont overhang + ScaleY=1.2 + SkewTransform off-crop text culled safely;
        # 6. Coexistence with live {Binding Gear} on island 1 with 0 BC3 bleed & 0 control errors.
        xy = np.array(
            [
                [564.0, 172.0],
                [604.0, 172.0],
                [604.0, 196.0],
                [564.0, 196.0],
                [802.0, 386.0],
                [878.0, 386.0],
                [878.0, 462.0],
                [802.0, 462.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        sec, sub, uv = self._make_sub(xy, ix)
        on_img = np.zeros((64, 64, 4), np.uint8)
        on_img[:, :] = (40, 240, 60, 255)
        low_img = np.zeros((64, 64, 4), np.uint8)
        low_img[:, :] = (30, 80, 240, 255)

        def build_page(canvas_rt: str):
            res = """
                <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Config" MaxRpm="8500.0"/>
                <Storyboard x:Key="Shift_Progress">
                    <ObjectAnimationUsingKeyFrames Storyboard.TargetName="Led_On" Storyboard.TargetProperty="(UIElement.Visibility)">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.7" Value="{x:Static Visibility.Visible}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.87" Value="{x:Static Visibility.Hidden}"/>
                    </ObjectAnimationUsingKeyFrames>
                    <ObjectAnimationUsingKeyFrames Storyboard.TargetName="Low_On" Storyboard.TargetProperty="(UIElement.Visibility)">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Visible}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.5" Value="{x:Static Visibility.Hidden}"/>
                    </ObjectAnimationUsingKeyFrames>
                    <ObjectAnimationUsingKeyFrames Storyboard.TargetName="FLASHING" Storyboard.TargetProperty="(UIElement.Visibility)">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.9" Value="{x:Static Visibility.Visible}"/>
                    </ObjectAnimationUsingKeyFrames>
                </Storyboard>
                <Storyboard x:Key="Shift_Flash" RepeatBehavior="Forever">
                    <ObjectAnimationUsingKeyFrames Storyboard.TargetName="Led_Flash" Storyboard.TargetProperty="(UIElement.Visibility)">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Visible}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.1" Value="{x:Static Visibility.Hidden}"/>
                    </ObjectAnimationUsingKeyFrames>
                </Storyboard>
            """
            children = f"""
                <Canvas x:Name="Shift_Lights" Canvas.Left="552" Canvas.Top="152" Width="64" Height="64">
                    {canvas_rt}
                    <Rectangle x:Name="StaticHidden" Fill="#FFFF0000" Canvas.Left="0" Canvas.Top="0" Width="64" Height="64" Visibility="Hidden"/>
                    <Image x:Name="Led_On" Source="game:/media/cars/TEST/UI/On.png" Stretch="Fill" Width="64" Canvas.Left="0" Canvas.Top="0" Visibility="Hidden"/>
                    <Image x:Name="Low_On" Source="game:/media/cars/TEST/UI/Low.png" Stretch="Fill" Width="64" Height="64" Canvas.Left="0" Canvas.Top="0" Visibility="Visible"/>
                    <Canvas x:Name="FLASHING" Visibility="Hidden">
                        <Image x:Name="Led_Flash" Source="game:/media/cars/TEST/UI/On.png" Stretch="Fill" Width="64" Canvas.Left="0" Canvas.Top="0"/>
                    </Canvas>
                </Canvas>
                <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="Text_Gear" Text="{{Binding Gear}}"
                    FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center"
                    Canvas.Left="800" Canvas.Top="392" Width="80" FontSize="56"/>
                <f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="OffCropScaled" Text="{{Binding Speed}}"
                    FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center"
                    Canvas.Left="100" Canvas.Top="170" Width="80" Height="60" FontSize="40" RenderTransformOrigin="0.5,0.5">
                    <f:FastTextBlock.RenderTransform><TransformGroup><ScaleTransform ScaleY="1.2"/><SkewTransform AngleX="-5"/></TransformGroup></f:FastTextBlock.RenderTransform>
                </f:FastTextBlock>
            """
            return ElementTree.fromstring(
                '<Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
                'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" xmlns:f="clr-namespace:ForzaUI">'
                f"<Page.Resources>{res}</Page.Resources>"
                '<Page.Triggers><EventTrigger RoutedEvent="FrameworkElement.Loaded">'
                '<BeginStoryboard Storyboard="{StaticResource Shift_Flash}"/></EventTrigger></Page.Triggers>'
                '<f:StoryboardController Target="{StaticResource Shift_Progress}" SeekPct="{Binding Tach}"/>'
                f'<Canvas Width="1280" Height="720" Background="Black">{children}</Canvas></Page>'
            )

        id_rt = "<Canvas.RenderTransform><TransformGroup><ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/></TransformGroup></Canvas.RenderTransform>"
        panel = self._find_archive(build_page(id_rt), sub, uv, ix, {"on": on_img, "low": low_img})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.gears), 1)
        # Led_On + Led_Flash commute past time-disjoint Low_On into 1 layer -> 2 layers total.
        self.assertEqual(len(panel.tach.layers), 2)
        fit = panel.bind(
            CockpitFit(None, {}, (), (), "", {}, {}, {}),
            cull_sections([sec], {(0, 0): {0, 1, 2, 3}}),
            vo3d_data=_fake_vo3d(6),
        )
        self.assertEqual(fit.digital_displays["tach_layers"], 2)
        self.assertEqual(fit.digital_displays["gear"], 1)

        # Static TranslateTransform on Canvas.RenderTransform is now supported (Part 9C) and shifts children.
        shifted_rt = '<Canvas.RenderTransform><TransformGroup><TranslateTransform X="12"/></TransformGroup></Canvas.RenderTransform>'
        shifted = self._find_archive(build_page(shifted_rt), sub, uv, ix, {"on": on_img, "low": low_img})
        self.assertIsNotNone(shifted)
        self.assertIsNotNone(shifted.tach)
        # Shift_Lights starts at x=552; +12 moves Led_On's left edge from 552 (clamped at 560) to 564.
        self.assertEqual(shifted.tach.layers[0].box[0], 564)
        # Singular MatrixTransform on Canvas.RenderTransform must still be rejected.
        singular_rt = '<Canvas.RenderTransform><MatrixTransform Matrix="0,0,0,0,0,0"/></Canvas.RenderTransform>'
        self.assertIsNone(self._find_archive(build_page(singular_rt), sub, uv, ix, {"on": on_img, "low": low_img}))

    def test_review_hardening_visibility_binding_stretch_none_skew_overhang_and_named_transform(self):
        xy = np.array([[564.0, 172.0], [604.0, 172.0], [604.0, 196.0], [564.0, 196.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_sub(xy, ix)
        on_img = np.full((64, 64, 4), (40, 240, 60, 255), np.uint8)

        def tach_page(extra_res: str = "", extra_children: str = "", canvas_rt: str = ""):
            res = f"""
                <f:DigitalGaugeConfig xmlns:f="clr-namespace:ForzaUI" x:Key="Config" MaxRpm="8000.0"/>
                <Storyboard x:Key="Shift_Progress">
                    <ObjectAnimationUsingKeyFrames Storyboard.TargetName="Led_On" Storyboard.TargetProperty="(UIElement.Visibility)">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{{x:Static Visibility.Hidden}}"/>
                        <DiscreteObjectKeyFrame KeyTime="0:0:0.7" Value="{{x:Static Visibility.Visible}}"/>
                    </ObjectAnimationUsingKeyFrames>
                </Storyboard>
                {extra_res}
            """
            return ElementTree.fromstring(
                '<Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
                'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" xmlns:f="clr-namespace:ForzaUI">'
                f"<Page.Resources>{res}</Page.Resources>"
                '<f:StoryboardController Target="{StaticResource Shift_Progress}" SeekPct="{Binding Tach}"/>'
                '<Canvas Width="1280" Height="720" Background="Black">'
                f'<Canvas x:Name="Shift_Lights" Canvas.Left="552" Canvas.Top="152" Width="64" Height="64">{canvas_rt}'
                '<Image x:Name="Led_On" Source="game:/media/cars/TEST/UI/On.png" Stretch="Fill" Width="64" Height="64" Canvas.Left="0" Canvas.Top="0" Visibility="Hidden"/>'
                f"</Canvas>{extra_children}</Canvas></Page>"
            )

        # Positive control passes.
        self.assertIsNotNone(self._find_archive(tach_page(), sub, uv, ix, {"on": on_img}))

        # 1. Visibility="{Binding ShowTCS}" inside crop must be rejected, not silently skipped as hidden.
        vis_bind = (
            '<Image x:Name="TCS_On" Source="game:/media/cars/TEST/UI/On.png" Stretch="Fill" '
            'Width="64" Height="64" Canvas.Left="552" Canvas.Top="152" Visibility="{Binding ShowTCS}"/>'
        )
        self.assertIsNone(self._find_archive(tach_page(extra_children=vis_bind), sub, uv, ix, {"on": on_img}))

        # 2a. Stretch="None" with omitted Height must be rejected (both in-crop and off-crop Auto probe).
        stretch_none_in = (
            '<Image x:Name="BadStretchIn" Source="game:/media/cars/TEST/UI/On.png" Stretch="None" '
            'Width="32" Canvas.Left="560" Canvas.Top="168"/>'
        )
        stretch_none_out = (
            '<Image x:Name="BadStretchOut" Source="game:/media/cars/TEST/UI/On.png" Stretch="None" '
            'Width="32" Canvas.Left="100" Canvas.Top="168"/>'
        )
        self.assertIsNone(self._find_archive(tach_page(extra_children=stretch_none_in), sub, uv, ix, {"on": on_img}))
        self.assertIsNone(self._find_archive(tach_page(extra_children=stretch_none_out), sub, uv, ix, {"on": on_img}))
        self.assertIsNone(
            gauges._image_resolved_dims(ElementTree.fromstring('<Image Stretch="None" Width="32"/>'), 64, 64)
        )
        self.assertIsNone(
            gauges._image_resolved_dims(ElementTree.fromstring('<Image Stretch="Uniform" Width="32"/>'), 0, 64)
        )
        # Non-RGBA8 resolved texture must be rejected safely without indexing errors.
        rgb_only = np.full((64, 64, 3), 255, np.uint8)
        self.assertIsNone(
            self._find_archive(
                tach_page(
                    extra_children='<Image x:Name="RgbAuto" Source="game:/media/cars/TEST/UI/Rgb.png" Width="32" Canvas.Left="100" Canvas.Top="168"/>'
                ),
                sub,
                uv,
                ix,
                {"on": on_img, "rgb": rgb_only},
            )
        )

        # 2b. Explicit Width & Height off-crop Image with missing Source culls cleanly without KeyError.
        off_missing_src = '<Image x:Name="OffNoSrc" Width="10" Height="10" Canvas.Left="10" Canvas.Top="10"/>'
        self.assertIsNotNone(self._find_archive(tach_page(extra_children=off_missing_src), sub, uv, ix, {"on": on_img}))

        # 3. ScaleY > 1 + SkewX != 0 with large Height="400" must not be falsely culled when skew enters crop.
        #    Crop x is [560, 608], y is [168, 200]. Text at Left=120, W=80 (mid_x=160), Height=400, ScaleY=1.2, SkewX=-45:
        #    sy * h_max = 480 -> tan(45)*480 = 480 -> hi_x > 160 + 480 = 640 > 560 (overlaps crop -> must reject!).
        tall_skew = (
            '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" x:Name="TallSkew" Text="{Binding Gear}" '
            'FontFamily="DG2_LCD" Foreground="White" TextAlignment="Center" '
            'Canvas.Left="120" Canvas.Top="100" Width="80" Height="400" FontSize="40" RenderTransformOrigin="0.5,0.5">'
            '<f:FastTextBlock.RenderTransform><TransformGroup><ScaleTransform ScaleY="1.2"/><SkewTransform AngleX="-45"/></TransformGroup></f:FastTextBlock.RenderTransform>'
            "</f:FastTextBlock>"
        )
        self.assertIsNone(self._find_archive(tach_page(extra_children=tall_skew), sub, uv, ix, {"on": on_img}))

        # 4. _font_overhang_em does not clamp downward below true overhang when a font exceeds 0.5 em.
        wide_tri = np.array([[0.5, 0.0, 0.0, 1.0], [1.8, 0.0, 0.0, 1.0], [1.8, 0.5, 0.0, 1.0]], dtype=float)
        wide_font = gauges._Font("Wide", 0.85, {"0": gauges._Glyph(0.5, wide_tri[None, ...])}, set())
        self.assertAlmostEqual(gauges._font_overhang_em(wide_font), 0.8, places=6)

        # 5. Identity <Canvas.RenderTransform> with a storyboard-targeted named child transform must be rejected.
        named_rt = '<Canvas.RenderTransform><TransformGroup><TranslateTransform x:Name="ShiftX"/></TransformGroup></Canvas.RenderTransform>'
        named_sb = (
            '<Storyboard x:Key="MoveNamed"><DoubleAnimation Storyboard.TargetName="ShiftX" '
            'Storyboard.TargetProperty="X" To="40"/></Storyboard>'
        )
        self.assertIsNone(
            self._find_archive(tach_page(extra_res=named_sb, canvas_rt=named_rt), sub, uv, ix, {"on": on_img})
        )


class Fh4AnalogSpeedNeedleTests(unittest.TestCase):
    """Part 5C: triggered startup steady-state mask skip + live 2D AnalogSpeed needles."""

    def setUp(self):
        self.font = _dg2_synthetic_font()

    @staticmethod
    def _make_needle_sprite() -> np.ndarray:
        """Build a 32x128 synthetic Ferrari-style needle sprite (dark hub, silver rim, red spear)."""
        spr = np.zeros((128, 32, 4), dtype=np.uint8)
        for y in range(16, 121):
            half_w = 5 if y < 60 else max(1, round(5 - (y - 60) * 4 / 60))
            spr[y, 16 - half_w : 16 + half_w, :3] = (210, 210, 210)
            spr[y, 16 - half_w : 16 + half_w, 3] = 255
            if y >= 50:
                spr[y, 15:17, :3] = (230, 30, 20)
        yy, xx = np.mgrid[0:128, 0:32]
        r2 = (xx - 15.5) ** 2 + (yy - 35.0) ** 2
        spr[r2 <= 13**2] = (150, 150, 155, 255)
        spr[r2 <= 10**2] = (25, 25, 28, 255)
        return spr

    @staticmethod
    def _make_planar_mesh(xy: np.ndarray, ix: np.ndarray, *, z_bump: float = 0.0, mirror_x: bool = False):
        """Build a 3D planar (or bumped) carbin.Section matching canvas `xy` (1280x720)."""
        uv = np.column_stack((xy[:, 0] / 1280.0, 1.0 - xy[:, 1] / 720.0))
        verts = []
        for idx_v, (cx, cy) in enumerate(xy):
            x3 = (-0.0005 if mirror_x else 0.0005) * (cx - 640.0)
            y3 = 0.8 - 0.0005 * (cy - 360.0)
            z3 = 0.5 + (z_bump if idx_v == len(xy) - 1 else 0.0)
            verts.append(carbin.Vertex((x3, y3, z3), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0), bytes(8)))
        sub = carbin.SubSection("interior", 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, ix.ravel().tolist())
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts, verts, [sub], 1)
        return sec, sub, uv

    def _find_archive(self, page: ElementTree.Element, sub, uv, ix, images: dict[str, np.ndarray]):
        with ZipFile(BytesIO(), "w") as z:
            z.writestr("UI/TEST.xaml", ElementTree.tostring(page, encoding="utf-8"))
            for name in images:
                z.writestr(f"UI/{name}.swatchbin", name.encode())
            data = {name.encode(): rgba for name, rgba in images.items()}
            with patch.object(gauges, "_swatch", side_effect=lambda _, blob, _fmt: data[blob]):
                return gauges.find({}, z, "TEST", [("interior", sub, uv, ix.ravel())], font=self.font)

    def test_startup_steady_state_mask_skip_and_negative_controls(self):
        xy = np.array([[520.0, 300.0], [680.0, 300.0], [680.0, 440.0], [520.0, 440.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv = self._make_planar_mesh(xy, ix)

        def make_page(
            *,
            trigger_kind: str = "startup",
            sb_extra: str = "",
            mask_kfs: str = '<EasingDoubleKeyFrame KeyTime="0" Value="1"/><EasingDoubleKeyFrame KeyTime="0:0:2" Value="0"/>',
            mask_prop: str = "(UIElement.Opacity)",
            mask_anim: str = "DoubleAnimationUsingKeyFrames",
            extra_sb: str = "",
            extra_ctrl: str = "",
            canvas_vis: str = "Hidden",
        ) -> ElementTree.Element:
            trig_xml = ""
            if trigger_kind == "startup":
                trig_xml = (
                    "<f:EventFire.FzTriggers>"
                    '<f:EventFireTrigger Event="StartUp" Storyboard="{StaticResource StartUp}"/>'
                    "</f:EventFire.FzTriggers>"
                )
            elif trigger_kind == "loaded":
                trig_xml = (
                    '<Page.Triggers><EventTrigger RoutedEvent="FrameworkElement.Loaded">'
                    '<BeginStoryboard Storyboard="{StaticResource StartUp}"/>'
                    "</EventTrigger></Page.Triggers>"
                )
            return ElementTree.fromstring(f"""
                <Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
                      xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
                      xmlns:f="clr-namespace:ForzaUI">
                  <Page.Resources>
                    <Storyboard x:Key="StartUp" {sb_extra}>
                      <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Start_Up_Graphics">
                        <DiscreteObjectKeyFrame KeyTime="0" Value="{{x:Static Visibility.Visible}}"/>
                      </ObjectAnimationUsingKeyFrames>
                      <{mask_anim} Storyboard.TargetProperty="{mask_prop}" Storyboard.TargetName="Mask_Gear">
                        {mask_kfs}
                      </{mask_anim}>
                    </Storyboard>
                    {extra_sb}
                  </Page.Resources>
                  {trig_xml}
                  <Canvas Width="1280" Height="720" Background="Black">
                    <f:FastTextBlock x:Name="Text_Gear" Text="{{Binding Gear}}" FontFamily="DG2_LCD"
                        Foreground="White" TextAlignment="Center" Canvas.Left="560" Canvas.Top="320" Width="72" FontSize="72"/>
                    <Canvas x:Name="Start_Up_Graphics" Width="1280" Height="720" Visibility="{canvas_vis}">
                      <Rectangle x:Name="Mask_Gear" Fill="Black" Canvas.Left="500" Canvas.Top="290" Width="200" Height="180"/>
                    </Canvas>
                    {extra_ctrl}
                  </Canvas>
                </Page>
            """)

        # Triggered via EventFireTrigger StartUp -> Opacity ends 0 -> skipped -> gear unlocks!
        p_ok = self._find_archive(make_page(trigger_kind="startup"), sub, uv, ix, {})
        self.assertIsNotNone(p_ok)
        self.assertEqual(len(p_ok.gears), 1)

        # Triggered via FrameworkElement.Loaded -> Visibility ends Hidden -> skipped!
        vis_kfs = (
            '<DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Visible}"/>'
            '<DiscreteObjectKeyFrame KeyTime="0:0:2" Value="{x:Static Visibility.Hidden}"/>'
        )
        p_vis = self._find_archive(
            make_page(
                trigger_kind="loaded",
                mask_prop="(UIElement.Visibility)",
                mask_anim="ObjectAnimationUsingKeyFrames",
                mask_kfs=vis_kfs,
            ),
            sub,
            uv,
            ix,
            {},
        )
        self.assertIsNotNone(p_vis)
        self.assertEqual(len(p_vis.gears), 1)

        # Negative controls: untriggered orphan SB over visible mask, RepeatBehavior="Forever", AutoReverse="True",
        # FillBehavior="Stop", non-zero final opacity (0.5), or conflicting controlled SB MUST NOT skip!
        self.assertIsNone(self._find_archive(make_page(trigger_kind="none", canvas_vis="Visible"), sub, uv, ix, {}))
        self.assertIsNone(self._find_archive(make_page(sb_extra='RepeatBehavior="Forever"'), sub, uv, ix, {}))
        self.assertIsNone(self._find_archive(make_page(sb_extra='AutoReverse="True"'), sub, uv, ix, {}))
        self.assertIsNone(self._find_archive(make_page(sb_extra='FillBehavior="Stop"'), sub, uv, ix, {}))
        self.assertIsNone(
            self._find_archive(
                make_page(
                    mask_kfs='<EasingDoubleKeyFrame KeyTime="0" Value="1"/><EasingDoubleKeyFrame KeyTime="0:0:2" Value="0.5"/>'
                ),
                sub,
                uv,
                ix,
                {},
            )
        )
        extra_sb = (
            '<Storyboard x:Key="Other">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Mask_Gear">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        extra_ctrl = '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Other}"/>'
        self.assertIsNone(self._find_archive(make_page(extra_sb=extra_sb, extra_ctrl=extra_ctrl), sub, uv, ix, {}))

    def test_analog_speed_parse_linearity_and_invalid_configs(self):
        def make_sb(max_speed: str = 'MaxSpeed="100"', kfs: str = "", extra_track: str = "") -> ElementTree.Element:
            if not kfs:
                kfs = (
                    '<EasingDoubleKeyFrame KeyTime="0" Value="-136"/>'
                    '<EasingDoubleKeyFrame KeyTime="0:0:0.5" Value="-0.5"/>'
                    '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="135"/>'
                )
            return ElementTree.fromstring(f"""
                <Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
                      xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
                      xmlns:f="clr-namespace:ForzaUI">
                  <Page.Resources>
                    <f:DigitalGaugeConfig x:Key="Cfg" {max_speed}/>
                    <Storyboard x:Key="Speedo Analog">
                      <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)" Storyboard.TargetName="Speedo_Needle">
                        {kfs}
                      </DoubleAnimationUsingKeyFrames>
                      {extra_track}
                    </Storyboard>
                  </Page.Resources>
                  <Canvas Width="1280" Height="720">
                    <f:StoryboardController SeekPct="{{Binding AnalogSpeed}}" Target="{{StaticResource Speedo Analog}}"/>
                  </Canvas>
                </Page>
            """)

        # Valid collinear 3-keyframe linear sweep (-136 -> -0.5 -> +135).
        plan = gauges._parse_analog_speed(make_sb())
        self.assertIsNotNone(plan)
        self.assertEqual(plan.target_name, "Speedo_Needle")
        self.assertEqual(plan.max_speed_ms, 100.0)
        self.assertEqual((plan.a0, plan.a1), (-136.0, 135.0))

        # Non-linear intermediate keyframe (+10 deg off line) rejected.
        nonlin = (
            '<EasingDoubleKeyFrame KeyTime="0" Value="-136"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:0.5" Value="10"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="135"/>'
        )
        self.assertIsNone(gauges._parse_analog_speed(make_sb(kfs=nonlin)))
        # Invalid / missing MaxSpeed rejected.
        for bad_ms in ("", 'MaxSpeed="0"', 'MaxSpeed="-10"', 'MaxSpeed="nan"'):
            self.assertIsNone(gauges._parse_analog_speed(make_sb(max_speed=bad_ms)), bad_ms)
        # Zero sweep rejected.
        zero_sw = '<EasingDoubleKeyFrame KeyTime="0" Value="10"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="10"/>'
        self.assertIsNone(gauges._parse_analog_speed(make_sb(kfs=zero_sw)))
        # Extra track on same storyboard rejected.
        extra = (
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Speedo_Needle">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="1"/></DoubleAnimationUsingKeyFrames>'
        )
        self.assertIsNone(gauges._parse_analog_speed(make_sb(extra_track=extra)))

    @staticmethod
    def _make_ferrari_page(
        *, post_overlay: str = "", auto_clock_x: float = 74.2, boost_sx: float = 1.2, boost_sy: float = 0.95
    ):
        return ElementTree.fromstring(f"""
            <Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
                  xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
                  xmlns:f="clr-namespace:ForzaUI">
              <Page.Resources>
                <f:DigitalGaugeConfig x:Key="Cfg" MaxSpeed="100"/>
                <Style x:Key="TextBlockStyle" TargetType="TextBlock">
                  <Setter Property="FontFamily" Value="DG2_LCD"/>
                  <Setter Property="Foreground" Value="White"/>
                  <Setter Property="TextAlignment" Value="Right"/>
                </Style>
                <Storyboard x:Key="Speedo Analog">
                  <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)" Storyboard.TargetName="Speedo_Needle">
                    <EasingDoubleKeyFrame KeyTime="0" Value="-136"/>
                    <EasingDoubleKeyFrame KeyTime="0:0:1" Value="135"/>
                  </DoubleAnimationUsingKeyFrames>
                </Storyboard>
                <Storyboard x:Key="StartUp">
                  <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Mask_Speedo">
                    <EasingDoubleKeyFrame KeyTime="0" Value="1"/>
                    <EasingDoubleKeyFrame KeyTime="0:0:2" Value="0"/>
                  </DoubleAnimationUsingKeyFrames>
                </Storyboard>
              </Page.Resources>
              <f:EventFire.FzTriggers>
                <f:EventFireTrigger Event="StartUp" Storyboard="{{StaticResource StartUp}}"/>
              </f:EventFire.FzTriggers>
              <Canvas Width="1280" Height="720" Background="Black">
                <f:StoryboardController SeekPct="{{Binding AnalogSpeed}}" Target="{{StaticResource Speedo Analog}}"/>
                <Canvas x:Name="Speedo_Canvas" Canvas.Left="804" Canvas.Top="140" Width="384" Height="384">
                  <Image x:Name="Speedo_Dial" Source="game:/media/cars/TEST/UI/dial.png" Stretch="Fill"
                      Canvas.Left="0" Canvas.Top="0" Width="384" Height="384"/>
                  <Image x:Name="Speedo_Needle" Source="game:/media/cars/TEST/UI/needle.png" Stretch="Fill"
                      Canvas.Left="168" Canvas.Top="168" Width="48" Height="192" RenderTransformOrigin="0.484,0.276">
                    <Image.RenderTransform>
                      <TransformGroup>
                        <ScaleTransform ScaleX="-1" ScaleY="-1"/>
                        <SkewTransform/>
                        <RotateTransform/>
                        <TranslateTransform/>
                      </TransformGroup>
                    </Image.RenderTransform>
                  </Image>
                  {post_overlay}
                </Canvas>
                <Canvas x:Name="Text" Canvas.Left="12" Width="1280" Height="720">
                  <f:FastTextBlock x:Name="Text_Gear" Text="{{Binding Gear}}" FontFamily="DG2_LCD"
                      Foreground="#FFFE912A" TextAlignment="Center" Canvas.Left="559" Canvas.Top="318" Width="72" FontSize="72"/>
                  <f:FastTextBlock x:Name="Text_Clock" Text="{{Binding Time}}" Style="{{StaticResource TextBlockStyle}}"
                      Canvas.Left="{auto_clock_x}" Canvas.Top="226" FontSize="29.333" RenderTransformOrigin="0.5,0.5">
                    <f:FastTextBlock.RenderTransform>
                      <TransformGroup><ScaleTransform ScaleX="1.1"/><SkewTransform/><RotateTransform/><TranslateTransform/></TransformGroup>
                    </f:FastTextBlock.RenderTransform>
                  </f:FastTextBlock>
                  <f:FastTextBlock x:Name="Text_Boost" Text="{{Binding BoostText}}" Style="{{StaticResource TextBlockStyle}}"
                      FontFamily="DG2_LCD" TextAlignment="Center" Canvas.Left="166.667" Canvas.Top="338.893" Width="120" FontSize="37.333" RenderTransformOrigin="0.5,0.5">
                    <f:FastTextBlock.RenderTransform>
                      <TransformGroup><ScaleTransform ScaleX="{boost_sx}" ScaleY="{boost_sy}"/><SkewTransform/><RotateTransform/><TranslateTransform/></TransformGroup>
                    </f:FastTextBlock.RenderTransform>
                  </f:FastTextBlock>
                </Canvas>
                <Rectangle x:Name="Mask_Speedo" Fill="Black" Canvas.Left="740" Canvas.Top="170" Width="530" Height="380"/>
              </Canvas>
            </Page>
        """)

    def test_analog_speed_needle_end_to_end_coexistence_and_bc3(self):
        from PIL import Image

        from dsfforza.convert import cockpit

        xy = np.array(
            [
                [520.0, 300.0],
                [680.0, 300.0],
                [680.0, 440.0],
                [520.0, 440.0],
                [770.0, 185.0],
                [1230.0, 185.0],
                [1230.0, 539.0],
                [770.0, 539.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        dial_img = np.full((256, 256, 4), (30, 40, 50, 255), dtype=np.uint8)
        dial_img[10:20, :, :3] = (240, 240, 240)
        needle_spr = self._make_needle_sprite()
        needle_spr[0, 0] = (100, 50, 0, 100)
        sec, sub, uv = self._make_planar_mesh(xy, ix)
        panel = self._find_archive(self._make_ferrari_page(), sub, uv, ix, {"dial": dial_img, "needle": needle_spr})
        self.assertIsNotNone(panel)
        self.assertEqual(len(panel.gears), 1)
        self.assertIsNotNone(panel.speed_needle)
        # Panel.provides() is only for digital {Binding Speed} digits; AnalogSpeed sets fit.calibration["speed"].
        self.assertEqual(panel.provides({"interior": sec}), ())
        # The whole premultiplied WPF sprite survives as straight RGBA.
        expected = needle_spr.copy()
        expected[0, 0] = (255, 128, 0, 100)
        np.testing.assert_array_equal(panel.speed_needle.needle_rgba, expected)

        fit = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit)
        self.assertIn("speed", fit.gauges)
        self.assertNotIn("speed", fit.needles)
        cal = fit.calibration["speed"]
        self.assertAlmostEqual(cal.dial_max, round(100.0 * 3.6 / digital_dash.KMH_PER_MPH, 1), places=1)
        self.assertEqual(cal.sweep, round(271.0 / (100.0 * 3.6 / digital_dash.KMH_PER_MPH) * 80))
        self.assertFalse(cal.reverse)
        self.assertEqual(cockpit.gauge_params(fit, provides=panel.provides(fit.static)), {605: cal.dial_max, 606: 0.0})
        needle_sec = fit.gauges["speed"].rest
        self.assertEqual(len(needle_sec.subsections), 1)
        self.assertIs(needle_sec.subsections[0].needle_image, panel.speed_needle.needle_rgba)
        xy = np.array([v.uv0 for v in needle_sec.lod0_vertices]) * (32, 128)
        y, x = np.nonzero(needle_spr[..., 3] >= 128)
        np.testing.assert_allclose(xy.min(axis=0), (x.min(), y.min()))
        np.testing.assert_allclose(xy.max(axis=0), (x.max() + 1, y.max() + 1))
        for v in needle_sec.lod0_vertices:
            self.assertAlmostEqual(v.position[2], 0.5 + digital_dash.NEEDLE_LIFT, places=5)

        sections = cull_sections([sec], {(0, 0): {0, 1, 2, 3}})
        fit = panel.bind(fit, sections, vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit.digital_displays["gear"], 1)
        self.assertIs(fit.digital_plan.needles[0]["rgba"], panel.speed_needle.needle_rgba)
        self.assertEqual(fit.digital_displays["speed_needle_island"]["target"], "Speedo_Needle")
        self.assertEqual(fit.digital_displays["needles"], ["speed"])
        self.assertIn("speed", fit.digital_displays["provides"])
        self.assertEqual([q.slot for q in fit.digital_plan.quads], [digital_dash.GEAR, digital_dash.STATIC])
        self.assertFalse(np.any((panel.speed_needle.pixels[..., 0] > 200) & (panel.speed_needle.pixels[..., 1] < 80)))

        aw, ah = fit.digital_plan.width, fit.digital_plan.height
        rgba1 = np.frombuffer(fit.digital_plan.rgba, np.uint8).reshape(ah, aw, 4).copy()
        dec1 = np.asarray(
            Image.open(BytesIO(digital_dash.dxt5_dds(aw, ah, bytearray(rgba1.tobytes())))).convert("RGBA")
        )
        sn = panel.speed_needle
        nh, nw = sn.pixels.shape[:2]
        rgba2 = rgba1.copy()
        rgba2[sn.dst_y : sn.dst_y + nh, sn.dst_x : sn.dst_x + nw, :3] = (0, 255, 0)
        dec2 = np.asarray(
            Image.open(BytesIO(digital_dash.dxt5_dds(aw, ah, bytearray(rgba2.tobytes())))).convert("RGBA")
        )
        g_isl = panel.gears[0]
        for _, b0, b1 in g_isl.cells:
            np.testing.assert_array_equal(
                dec1[b0:b1, g_isl.col_x : g_isl.col_x + g_isl.col_w, :3],
                dec2[b0:b1, g_isl.col_x : g_isl.col_x + g_isl.col_w, :3],
            )

    def test_analog_speed_needle_guards_planarity_winding_and_overlays(self):
        xy = np.array(
            [
                [520.0, 300.0],
                [680.0, 300.0],
                [680.0, 440.0],
                [520.0, 440.0],
                [770.0, 185.0],
                [1230.0, 185.0],
                [1230.0, 539.0],
                [770.0, 539.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        dial_img = np.full((256, 256, 4), (30, 40, 50, 255), dtype=np.uint8)
        needle_spr = self._make_needle_sprite()
        imgs = {"dial": dial_img, "needle": needle_spr}

        # Mirrored X winding flips Gauge.reverse cleanly.
        sec, sub, uv = self._make_planar_mesh(xy, ix)
        panel = self._find_archive(self._make_ferrari_page(), sub, uv, ix, imgs)
        fit = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit)
        sec_m, sub_m, uv_m = self._make_planar_mesh(xy, ix, mirror_x=True)
        panel_m = self._find_archive(self._make_ferrari_page(), sub_m, uv_m, ix, imgs)
        fit_m = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec_m}, {})
        panel_m.bind_gauges(fit_m)
        # Mirrored X winding flips cal.reverse cleanly (normal=False CW vs mirrored=True CCW).
        self.assertFalse(fit.calibration["speed"].reverse)
        self.assertTrue(fit_m.calibration["speed"].reverse)

        # Non-planar 3D speedo island (> 0.1 mm bump) is rejected by provides() and bind_gauges().
        sec_curved, sub_c, uv_c = self._make_planar_mesh(xy, ix, z_bump=0.001)
        panel_c = self._find_archive(self._make_ferrari_page(), sub_c, uv_c, ix, imgs)
        self.assertIsNotNone(panel_c)
        self.assertEqual(panel_c.provides({"interior": sec_curved}), ())
        fit_c = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec_curved}, {})
        panel_c.bind_gauges(fit_c)
        self.assertNotIn("speed", fit_c.gauges)

        # Existing 3D speedo needle in fit.gauges is preserved untouched and 2D speedo face is skipped.
        sentinel = object()
        fit_3d = CockpitFit(None, {"speed": sentinel}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit_3d)
        self.assertIs(fit_3d.gauges["speed"], sentinel)
        fit_3d = panel.bind(fit_3d, cull_sections([sec], {(0, 0): {0, 1, 2, 3}}), vo3d_data=_fake_vo3d(6))
        self.assertNotIn("speed_needle_island", fit_3d.digital_displays)

        # If host drops speed into unturned, dial face is skipped cleanly.
        fit_unturned = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {}, unturned=["speed"])
        fit_unturned = panel.bind(fit_unturned, cull_sections([sec], {(0, 0): {0, 1, 2, 3}}), vo3d_data=_fake_vo3d(6))
        self.assertNotIn("speed_needle_island", fit_unturned.digital_displays)

        # Post-needle overlay inside swept disk is rejected.
        overlay = '<Rectangle x:Name="Cap" Fill="#FFFF0000" Canvas.Left="180" Canvas.Top="180" Width="20" Height="20"/>'
        panel_ov = self._find_archive(self._make_ferrari_page(post_overlay=overlay), sub, uv, ix, imgs)
        self.assertIsNotNone(panel_ov)
        self.assertIsNone(panel_ov.speed_needle)

        # Auto-width Text_Clock placed near the speedo island (x=720) must NOT be falsely culled -> rejects speedo.
        panel_clk = self._find_archive(self._make_ferrari_page(auto_clock_x=720.0), sub, uv, ix, imgs)
        self.assertIsNotNone(panel_clk)
        self.assertIsNone(panel_clk.speed_needle)

    def test_analog_speed_needle_drop_unturned_and_opacity_mask(self):
        from dsfforza.convert import cockpit

        xy = np.array(
            [
                [520.0, 300.0],
                [680.0, 300.0],
                [680.0, 440.0],
                [520.0, 440.0],
                [770.0, 185.0],
                [1230.0, 185.0],
                [1230.0, 539.0],
                [770.0, 539.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        imgs = {
            "dial": np.full((256, 256, 4), (30, 40, 50, 255), dtype=np.uint8),
            "needle": self._make_needle_sprite(),
        }
        sec, sub, uv = self._make_planar_mesh(xy, ix)
        panel = self._find_archive(self._make_ferrari_page(), sub, uv, ix, imgs)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.speed_needle)

        # On a host without a speed gauge slot (e.g. vanilla 250 Volt), drop_unturned removes
        # speed from fit.gauges/calibration; gauge_params must NOT emit spurious {605: 255.0}.
        fit = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit)
        cockpit.drop_unturned(fit, {})
        self.assertEqual(cockpit.gauge_params(fit, provides=panel.provides(fit.static)), {})
        fit = panel.bind(fit, cull_sections([sec], {(0, 0): {0, 1, 2, 3}}), vo3d_data=_fake_vo3d(6))
        self.assertNotIn("speed_needle_island", fit.digital_displays)

        # Image.OpacityMask child on Speedo_Needle must be rejected defensively.
        page_mask = self._make_ferrari_page()
        needle_el = next(el for el in page_mask.iter() if el.get(f"{gauges._X}Name") == "Speedo_Needle")
        mask_el = ElementTree.Element(f"{gauges._UI}Image.OpacityMask")
        ElementTree.SubElement(mask_el, f"{gauges._UI}SolidColorBrush", Color="White")
        needle_el.append(mask_el)
        panel_mask = self._find_archive(page_mask, sub, uv, ix, imgs)
        self.assertIsNotNone(panel_mask)
        self.assertIsNone(panel_mask.speed_needle)


class TestBackingSubtraction(unittest.TestCase):
    """Exact 5-plane eye-frustum backing subtraction behind FH4 digital displays (#1140)."""

    @staticmethod
    def _make_rect_quad(
        x0: float, x1: float, y0: float, y1: float, z: float, *, tilt_y: float = 0.0
    ) -> digital_dash.Quad:
        corners = [
            (x0, y0, z),
            (x1, y0, z),
            (x1, y1, z + tilt_y),
            (x0, y1, z + tilt_y),
        ]
        uv = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=float)
        return digital_dash.Quad(corners, uv, digital_dash.GEAR, [[0, 1, 2], [0, 2, 3]], single_sided=True)

    @staticmethod
    def _surface_area(sec: carbin.Section, z_surface: float, mat: str | None = None) -> float:
        pos = gauges._pool_positions(sec.lod0_vertices)
        total = 0.0
        for sub in sec.subsections:
            if mat is not None and sub.material != mat:
                continue
            tris = sub.tri_array()
            if not len(tris):
                continue
            p = pos[tris]
            on_surf = np.all(np.abs(p[:, :, 2] - z_surface) < 1e-6, axis=1)
            if not on_surf.any():
                continue
            ps = p[on_surf]
            total += 0.5 * float(np.linalg.norm(np.cross(ps[:, 1] - ps[:, 0], ps[:, 2] - ps[:, 0]), axis=1).sum())
        return total

    @staticmethod
    def _unmatched_interior_edges(sec: carbin.Section, outer_bounds: tuple[float, float, float, float]) -> list:
        """Return any directed edge (u, v) whose reverse (v, u) is missing and which is not on the outer square."""
        pos = gauges._pool_positions(sec.lod0_vertices)
        x0, x1, y0, y1 = outer_bounds
        directed: set[tuple[int, int]] = set()
        for sub in sec.subsections:
            for a, b, c in sub.tri_array().tolist():
                directed.update(((a, b), (b, c), (c, a)))
        bad = []
        for u, v in directed:
            if (v, u) in directed:
                continue
            pu, pv = pos[u], pos[v]
            on_outer = (
                (abs(pu[0] - x0) < 1e-6 and abs(pv[0] - x0) < 1e-6)
                or (abs(pu[0] - x1) < 1e-6 and abs(pv[0] - x1) < 1e-6)
                or (abs(pu[1] - y0) < 1e-6 and abs(pv[1] - y0) < 1e-6)
                or (abs(pu[1] - y1) < 1e-6 and abs(pv[1] - y1) < 1e-6)
            )
            if not on_outer:
                bad.append((u, v))
        return bad

    def test_partial_behind_backing_recesses_watertight_pocket_and_interpolates_attrs(self):
        # Digital display 20x20 mm at z = 0.0; eye at (0, 0, 0.5) (distance 500 mm).
        # Backing plane at z = -0.0005 (0.5 mm behind, like FER_812Superfast_18's -0.477 mm yellow dial).
        eye = (0.0, 0.0, 0.5)
        quad = self._make_rect_quad(-0.01, 0.01, -0.01, 0.01, 0.0)
        z_back = -0.0005
        # Large 100x100 mm backing square (2 tris) spanning [-0.05, 0.05]^2 with linear UVs and vertex AO.
        verts = [
            carbin.Vertex((-0.05, -0.05, z_back), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0), bytes([100, 1, 2, 3])),
            carbin.Vertex((0.05, -0.05, z_back), (1.0, 0.0), (2.0, 0.0), (0.0, 0.0, 1.0), bytes([200, 1, 2, 3])),
            carbin.Vertex((0.05, 0.05, z_back), (1.0, 1.0), (2.0, 2.0), (0.0, 0.0, 1.0), bytes([200, 1, 2, 3])),
            carbin.Vertex((-0.05, 0.05, z_back), (0.0, 1.0), (0.0, 2.0), (0.0, 0.0, 1.0), bytes([100, 1, 2, 3])),
        ]
        sub = carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 2, 3])
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = list(verts)
        sec.subsections = [sub]
        sections = [sec]

        gauges._clip_backing_faces(sections, [quad], eye)
        # Original section object and its vertices/subsections must remain unmutated.
        self.assertIsNot(sections[0], sec)
        self.assertEqual(len(sec.lod0_vertices), 4)
        self.assertEqual(len(sec.subsections[0].indices), 6)

        clipped = sections[0]
        # Perspective shadow on z = -0.0005 scales by (0.5 - z_back)/0.5, expanded outward by q_side_pad.
        # At the 2 diagonal 45-deg corners, acute bevels trim tiny right-isosceles corner nibs; the
        # two 90-deg corners stay square (bevel only activates on acute < 90-deg corners).
        scale = (0.5 - z_back) / 0.5
        eye_dist = math.sqrt(0.5**2 + (0.01 / 3.0) ** 2 + (0.01 / 3.0) ** 2)
        q_pad = gauges._DSF_QUANT_PAIR * (1.0 + gauges._BACKING_SLAB_DEPTH / (2.0 * eye_dist))
        pad_xy = q_pad * math.sqrt(1.0 + (0.01 / 0.5) ** 2)
        expected_cut = (0.02 * scale + 2.0 * pad_xy) ** 2
        expected_rem = 0.10 * 0.10 - expected_cut
        self.assertAlmostEqual(self._surface_area(clipped, z_back, "gauge_emissive"), expected_rem, places=6)

        # Zero unmatched interior edges on the DSF int16 lattice: watertight conforming skirt!
        self.assertEqual(self._unmatched_quantized_interior_edges(clipped, (-0.05, 0.05, -0.05, 0.05)), [])

        # Every surface triangle preserves +Z winding and linearly interpolates UV0/UV1/AO;
        # every recessed floor triangle sits strictly past -SHEET_SAFE_DEPTH from the display.
        pos = carbin.pool_arrays(clipped.lod0_vertices)[0]
        out_tris = clipped.subsections[0].tri_array()
        self.assertGreater(len(out_tris), 2)
        n_recess = 0
        for tri in out_tris:
            p = pos[tri]
            if np.all(np.abs(p[:, 2] - z_back) < 1e-6):
                self.assertGreater(float(np.cross(p[1] - p[0], p[2] - p[0])[2]), 0.0)
            elif np.all(p[:, 2] < z_back - digital_dash.SHEET_SAFE_DEPTH + 1e-4):
                n_recess += 1
                self.assertGreater(float(np.cross(p[1] - p[0], p[2] - p[0])[2]), 0.0)
        self.assertGreater(n_recess, 0)
        for v in clipped.lod0_vertices[4:]:
            x, y, z = v.position
            if abs(z - z_back) < 1e-6:
                u_exp = (x + 0.05) / 0.10
                v_exp = (y + 0.05) / 0.10
                self.assertAlmostEqual(v.uv0[0], u_exp, places=7)
                self.assertAlmostEqual(v.uv0[1], v_exp, places=7)
                self.assertAlmostEqual(v.uv1[0], 2.0 * u_exp, places=7)
                self.assertAlmostEqual(v.uv1[1], 2.0 * v_exp, places=7)
                self.assertAlmostEqual(v.normal[2], 1.0, places=7)
                self.assertLessEqual(abs(v.extra[0] - round(100.0 + 100.0 * u_exp)), 1)
                self.assertEqual(v.extra[1:], bytes([1, 2, 3]))
        # Original untouched corners 0..3 are reused directly (no duplicate corner vertices).
        self.assertTrue({0, 1, 2, 3}.issubset(set(out_tris.ravel().tolist())))

        # Re-running is a no-op (zero remaining overlap behind the display within SHEET_SAFE_DEPTH).
        before_sec = sections[0]
        gauges._clip_backing_faces(sections, [quad], eye)
        self.assertIs(sections[0], before_sec)

    def test_coplanar_both_windings_recessed_while_front_walls_far_and_glass_untouched(self):
        eye = (0.0, 0.0, 0.5)
        quad = self._make_rect_quad(-0.02, 0.02, -0.02, 0.02, 0.0)
        z0 = 0.0
        # 1) Exact coplanar front-facing AND back-facing backing (MAZ_RX7_97 case, rs_cullmode = 0).
        # 2) Strictly front bezel at +0.05 mm (+5e-5 m > COPLANAR_EPS = 1e-6 m).
        # 3) Perpendicular recess wall (cos = 0 < sqrt(0.5)) extending behind z = 0.
        # 4) Far backing at -4.0 mm (> SHEET_SAFE_DEPTH = 3.5 mm).
        # 5) Glass subsection at -0.5 mm (fm.GLASS -> skipped).
        verts = [
            # 0..3: coplanar 10x10 mm inside the 40x40 mm display (front & back winding)
            carbin.Vertex((-0.005, -0.005, z0), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.005, -0.005, z0), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.005, 0.005, z0), (1.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.005, 0.005, z0), (0.0, 1.0), (), (0.0, 0.0, 1.0)),
            # 4..6: strictly front bezel at +0.05 mm
            carbin.Vertex((-0.01, -0.01, 5e-5), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.01, -0.01, 5e-5), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.01, 5e-5), (0.5, 1.0), (), (0.0, 0.0, 1.0)),
            # 7..9: perpendicular wall (normal +X, cos = 0) at x = 0, z in [-0.002, 0]
            carbin.Vertex((0.0, -0.01, 0.0), (0.0, 0.0), (), (1.0, 0.0, 0.0)),
            carbin.Vertex((0.0, 0.01, 0.0), (1.0, 0.0), (), (1.0, 0.0, 0.0)),
            carbin.Vertex((0.0, 0.0, -0.002), (0.5, 1.0), (), (1.0, 0.0, 0.0)),
            # 10..12: far backing at -4.0 mm (> 3.5 mm SHEET_SAFE_DEPTH)
            carbin.Vertex((-0.01, -0.01, -0.004), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.01, -0.01, -0.004), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.01, -0.004), (0.5, 1.0), (), (0.0, 0.0, 1.0)),
            # 13..15: glass at -0.5 mm
            carbin.Vertex((-0.01, -0.01, -0.0005), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.01, -0.01, -0.0005), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.01, -0.0005), (0.5, 1.0), (), (0.0, 0.0, 1.0)),
        ]
        sub_copl = carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 3, 2])  # one front, one back-facing
        sub_front = carbin.SubSection("interior", 0, 4, (), [4, 5, 6])
        sub_wall = carbin.SubSection("interior", 0, 4, (), [7, 8, 9])
        sub_far = carbin.SubSection("interior", 0, 4, (), [10, 11, 12])
        sub_glass = carbin.SubSection("gls_window_interior", 0, 4, (), [13, 14, 15])
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = [sub_copl, sub_front, sub_wall, sub_far, sub_glass]
        sections = [sec]

        gauges._clip_backing_faces(sections, [quad], eye)
        kept_subs = sections[0].subsections
        # Coplanar subsection recessed past -SHEET_SAFE_DEPTH (both windings); all 4 protected subsections untouched.
        self.assertEqual(len(kept_subs), 5)
        pos = gauges._pool_positions(sections[0].lod0_vertices)
        copl_z = pos[kept_subs[0].tri_array()][:, :, 2]
        self.assertLessEqual(float(copl_z.max()), -digital_dash.SHEET_SAFE_DEPTH)
        self.assertIs(kept_subs[1], sub_front)
        self.assertIs(kept_subs[2], sub_wall)
        self.assertIs(kept_subs[3], sub_far)
        self.assertIs(kept_subs[4], sub_glass)

        # Re-running is a no-op now that both coplanar windings sit past -SHEET_SAFE_DEPTH.
        prev = sections[0]
        gauges._clip_backing_faces(sections, [quad], eye)
        self.assertIs(sections[0], prev)

        # Missing/empty eye cleanly skips without mutating anything.
        sections2 = [sec]
        gauges._clip_backing_faces(sections2, [quad], ())
        self.assertIs(sections2[0], sec)

    def test_straddling_bezel_preserves_front_portion_and_recesses_hidden_tail(self):
        # Straddling trim triangle (like REN_Clio197_07 / FER_812Superfast_18 right pod):
        # tilts from z = -0.5 mm (behind) to z = +1.5 mm (in front), angle ~5.7 deg (cos ~ 0.995).
        eye = (0.0, 0.0, 0.5)
        quad = self._make_rect_quad(-0.02, 0.02, -0.02, 0.02, 0.0)
        verts = [
            carbin.Vertex((-0.01, -0.005, -0.0005), (0.0, 0.0), (), (0.0, -0.1, 0.995)),
            carbin.Vertex((0.01, -0.005, -0.0005), (1.0, 0.0), (), (0.0, -0.1, 0.995)),
            carbin.Vertex((0.0, 0.015, 0.0015), (0.5, 1.0), (), (0.0, -0.1, 0.995)),
        ]
        sub = carbin.SubSection("interior", 0, 4, (), [0, 1, 2])
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = [sub]
        sections = [sec]

        gauges._clip_backing_faces(sections, [quad], eye)
        pos = gauges._pool_positions(sections[0].lod0_vertices)
        tris = sections[0].subsections[0].tri_array()
        # Front apex at z = +1.5 mm is intact; no parallel face remains in [-SHEET_SAFE_DEPTH, 0).
        all_z = pos[tris][:, :, 2]
        self.assertAlmostEqual(float(all_z.max()), 0.0015, places=7)
        self.assertLessEqual(float(all_z.min()), -digital_dash.SHEET_SAFE_DEPTH)
        # Re-running is a no-op (zero remaining Z-fighting behind the display).
        prev = sections[0]
        gauges._clip_backing_faces(sections, [quad], eye)
        self.assertIs(sections[0], prev)

    def test_oblique_display_frustum_aligns_with_eye_silhouette_zero_crack(self):
        # Display tilted ~39 deg around X (like POR_918Spyder_14): eye-frustum projection shifts the
        # cutout along Y on the backing plane; rays from eye inside the display hit only the recessed
        # floor (past -SHEET_SAFE_DEPTH), while rays just outside hit the original backing cleanly.
        eye = np.array((0.0, 0.4, 0.5), dtype=float)  # ~39 deg above center
        quad = self._make_rect_quad(-0.01, 0.01, -0.01, 0.01, 0.0)
        z_back = -0.001  # 1.0 mm behind
        verts = [
            carbin.Vertex((-0.05, -0.05, z_back), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.05, -0.05, z_back), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.05, 0.05, z_back), (1.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.05, 0.05, z_back), (0.0, 1.0), (), (0.0, 0.0, 1.0)),
        ]
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = [carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 2, 3])]
        sections = [sec]

        gauges._clip_backing_faces(sections, [quad], tuple(eye))
        self.assertEqual(self._unmatched_quantized_interior_edges(sections[0], (-0.05, 0.05, -0.05, 0.05)), [])
        t_ray = (z_back - eye[2]) / (0.0 - eye[2])
        p_hi = eye + t_ray * (np.array((0.0, 0.01, 0.0)) - eye)
        p_lo = eye + t_ray * (np.array((0.0, -0.01, 0.0)) - eye)
        pos = gauges._pool_positions(sections[0].lod0_vertices)
        tris = sections[0].subsections[0].tri_array()

        def hit_surface_backing(pt_xy: tuple[float, float]) -> bool:
            px, py = pt_xy
            for tri in tris:
                p = pos[tri]
                if not np.all(np.abs(p[:, 2] - z_back) < 1e-6):
                    continue
                a, b, c = p[:, :2]
                v0, v1, v2 = b - a, c - a, np.array((px, py)) - a
                d00, d01, d11 = v0 @ v0, v0 @ v1, v1 @ v1
                d20, d21 = v2 @ v0, v2 @ v1
                denom = d00 * d11 - d01 * d01
                if abs(denom) < 1e-18:
                    continue
                u = (d11 * d20 - d01 * d21) / denom
                v = (d00 * d21 - d01 * d20) / denom
                if u >= -1e-7 and v >= -1e-7 and u + v <= 1.0 + 1e-7:
                    return True
            return False

        # Just inside the shifted eye shadow (and inside the quantization margin) -> recessed.
        self.assertFalse(hit_surface_backing((0.0, float(p_hi[1]) - 0.0002)))
        self.assertFalse(hit_surface_backing((0.0, float(p_lo[1]) + 0.0002)))
        # Outside the shifted eye shadow + quantization margin -> intact surface backing at z_back.
        self.assertTrue(hit_surface_backing((0.0, float(p_hi[1]) + 0.001)))
        self.assertTrue(hit_surface_backing((0.0, float(p_lo[1]) - 0.001)))

    def test_lazy_vertex_pool_preserves_quaternions_and_arrays(self):
        eye = (0.0, 0.0, 0.5)
        quad = self._make_rect_quad(-0.01, 0.01, -0.01, 0.01, 0.0)
        z_back = -0.0004
        pos_a = np.array(
            [[-0.05, -0.05, z_back], [0.05, -0.05, z_back], [0.05, 0.05, z_back], [-0.05, 0.05, z_back]],
            dtype=np.float64,
        )
        nrm_a = np.tile(np.array([[0.0, 0.0, 1.0]], dtype=np.float64), (4, 1))
        uv0_a = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float64)
        uv1_a = uv0_a * 2.0
        ao_a = np.array([100, 200, 200, 100], dtype=np.uint8)
        extra_a = np.column_stack((ao_a, np.full((4, 3), 7, dtype=np.uint8)))
        # Antipodal quaternion on vertex 1 (sign-flipped) tests hemisphere alignment during interpolation.
        quats = np.array(
            [[0, 0, 0, 32767], [0, 0, 0, -32767], [0, 0, 0, 32767], [0, 0, 0, 32767]],
            dtype=np.int16,
        )
        pool = carbin._VertexPool(
            None,
            (pos_a, nrm_a, uv0_a, uv1_a, ao_a),
            extra_arr=extra_a,
            position_step=(1e-5, 1e-5, 1e-5),
            quaternions=quats,
        )
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = pool
        sec.subsections = [carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 2, 3])]
        sections = [sec]

        gauges._clip_backing_faces(sections, [quad], eye)
        out_pool = sections[0].lod0_vertices
        self.assertIsInstance(out_pool, carbin._VertexPool)
        self.assertIsNone(out_pool._items)  # stays lazy (never materialized!)
        self.assertEqual(out_pool.position_step, (1e-5, 1e-5, 1e-5))
        self.assertIsNotNone(out_pool.quaternions)
        self.assertEqual(out_pool.quaternions.dtype, np.int16)
        self.assertEqual(len(out_pool.quaternions), len(out_pool))
        # Interpolated quaternions stayed unit-length (|w| == 32767) despite antipodal vertex 1!
        self.assertTrue(np.all(np.abs(out_pool.quaternions[4:, 3]) == 32767))
        # Original pool untouched.
        self.assertEqual(len(pool), 4)
        self.assertEqual(len(pool.quaternions), 4)

    def test_panel_bind_recesses_backing_without_moving_digital_vertices(self):
        # End-to-end Panel.bind: digital gear quad stays at z = 0.0 (preserving front needle clearance),
        # while a behind-plane gauge_emissive backing face at z = -0.477 mm gets a watertight recessed pocket.
        eye = (0.0, 0.0, 0.6)
        z_back = -0.000477
        # Vertices 0..3: digital gear quad at z = 0.0; 4..7: large backing dial at z = -0.477 mm.
        verts = [
            carbin.Vertex((-0.01, -0.01, 0.0), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.01, -0.01, 0.0), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.01, 0.01, 0.0), (1.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.01, 0.01, 0.0), (0.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.04, -0.04, z_back), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.04, -0.04, z_back), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.04, 0.04, z_back), (1.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.04, 0.04, z_back), (0.0, 1.0), (), (0.0, 0.0, 1.0)),
        ]
        sub_dig = carbin.SubSection("digitalgauge", 0, 4, (), [0, 1, 2, 0, 2, 3])
        sub_back = carbin.SubSection("gauge_emissive", 0, 4, (), [4, 5, 6, 4, 6, 7])
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = [sub_dig, sub_back]

        static = gauges._StaticIsland(
            section="interior",
            subsection=sub_dig,
            selected=np.array([True, True]),
            uv=np.array([[0.0, 0.0], [0.1, 0.0], [0.1, 0.1], [0.0, 0.1]], dtype=float),
            pixels=np.full((8, 8, 3), 200, dtype=np.uint8),
            image="Test",
        )
        panel = gauges.Panel(static=static)
        fit = CockpitFit(None, {}, eye, (), "", {}, {"interior": sec}, {})
        sections = cull_sections([sec], {(0, 0): {0, 1}, (0, 1): {0, 1}})

        bound = panel.bind(fit, sections)
        self.assertIsNotNone(bound.digital_plan)
        # Digital vertices did NOT shift along Z (preserves front needle clearance!).
        dig_pts = np.asarray(bound.digital_plan.quads[0].corners, dtype=float)
        np.testing.assert_allclose(dig_pts[:, 2], 0.0, atol=1e-12)
        # Digital subsection stripped; backing subsection has exact surface area and zero quantized cracks.
        self.assertEqual([s.material for s in sections[0].subsections], ["gauge_emissive"])
        scale = (0.6 - z_back) / 0.6
        eye_dist = math.sqrt(0.6**2 + (0.01 / 3.0) ** 2 + (0.01 / 3.0) ** 2)
        q_pad = gauges._DSF_QUANT_PAIR * (1.0 + gauges._BACKING_SLAB_DEPTH / (2.0 * eye_dist))
        pad_xy = q_pad * math.sqrt(1.0 + (0.01 / 0.6) ** 2)
        expected_rem = 0.08 * 0.08 - (0.02 * scale + 2.0 * pad_xy) ** 2
        self.assertAlmostEqual(self._surface_area(sections[0], z_back, "gauge_emissive"), expected_rem, places=6)
        self.assertEqual(self._unmatched_quantized_interior_edges(sections[0], (-0.04, 0.04, -0.04, 0.04)), [])
        # Original cf.static section is completely untouched (chase cabin & sky AO safe).
        self.assertEqual(len(sec.subsections), 2)
        self.assertEqual(len(sec.subsections[1].indices), 6)

    @staticmethod
    def _unmatched_quantized_interior_edges(sec: carbin.Section, bounds: tuple[float, float, float, float]) -> list:
        from collections import Counter

        from dsfforza.convert.forza2dsf.materials import POSITION_SCALE

        x0, x1, y0, y1 = (round(b * POSITION_SCALE) for b in bounds)
        pos = gauges._pool_positions(sec.lod0_vertices)
        qpos = np.rint(pos * POSITION_SCALE).astype(np.int64)
        directed: Counter[tuple[tuple[int, int, int], tuple[int, int, int]]] = Counter()
        for sub in sec.subsections:
            for a, b, c in sub.tri_array().tolist():
                for u, v in ((a, b), (b, c), (c, a)):
                    qu, qv = tuple(int(k) for k in qpos[u]), tuple(int(k) for k in qpos[v])
                    if qu == qv:
                        continue
                    dx, dy, dz = qv[0] - qu[0], qv[1] - qu[1], qv[2] - qu[2]
                    g = math.gcd(abs(dx), abs(dy), abs(dz))
                    sx, sy, sz = dx // g, dy // g, dz // g
                    cur = qu
                    for _ in range(g):
                        nxt = (cur[0] + sx, cur[1] + sy, cur[2] + sz)
                        directed[(cur, nxt)] += 1
                        cur = nxt
        unmatched = []
        for (qu, qv), cnt in directed.items():
            if directed.get((qv, qu), 0) != cnt:
                on_border = (
                    (qu[0] == x0 and qv[0] == x0)
                    or (qu[0] == x1 and qv[0] == x1)
                    or (qu[1] == y0 and qv[1] == y0)
                    or (qu[1] == y1 and qv[1] == y1)
                )
                if not on_border:
                    unmatched.append((qu, qv))
        return unmatched

    def test_split_tjunctions_single_pass_handles_more_than_16_collinear_points(self):
        # Single-pass sorted-parameter edge splitting handles arbitrary k (> 16!) collinear cut points
        # on one edge (and nearby points on all 3 edges) with exactly 1 + k triangles and 0 pass-limit drops.
        verts = [
            carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.10, 0.0, 0.0), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.05, 0.10, 0.0), (0.5, 1.0), (), (0.0, 0.0, 1.0)),
        ]
        geom = gauges._GeomPointRegistry()
        sp = gauges._BackingSectionPool(verts, geom)
        cut_gids = [geom.intern(np.array((0.10 * i / 20.0, 0.0, 0.0))) for i in range(1, 20)]  # 19 interior cuts
        cut_pts = np.array([geom.pos[g] for g in cut_gids], dtype=np.float64)
        out = gauges._split_tjunctions_single_pass([(0, 1, 2)], cut_gids, cut_pts, sp)
        self.assertEqual(len(out), 20)  # exactly 1 + 19 non-degenerate triangles in one pass
        all_pos = sp.all_positions()
        for a, b, c in out:
            self.assertGreater(float(np.cross(all_pos[b] - all_pos[a], all_pos[c] - all_pos[a])[2]), 0.0)

    def test_attribute_seam_preserved_for_ao_uv1_normal_and_quaternion(self):
        # Two adjacent triangles sharing exact (pos, uv0) along x = 0 but distinct AO (200 vs 100),
        # UV1 (0.784314 vs 0.392157), normal ((0, 0.6, 0.8) vs (0, 0, 1)), and quaternion:
        # cutting across x = 0 must preserve both sides' attributes without cross-welding while keeping
        # bit-for-bit identical 3D positions along the seam.
        eye = (0.0, 0.0, 0.5)
        quad = self._make_rect_quad(-0.01, 0.01, -0.01, 0.01, 0.0)
        z_back = -0.0005
        n_a = (0.0, 0.6, 0.8)
        n_b = (0.0, 0.0, 1.0)
        verts = [
            # Left half (x in [-0.04, 0.0]): AO=200, uv1=(0.784314, 0.784314), normal=n_a
            carbin.Vertex((-0.04, -0.04, z_back), (0.0, 0.0), (0.784314, 0.784314), n_a, bytes([200, 9, 0, 0])),
            carbin.Vertex((0.0, -0.04, z_back), (0.5, 0.0), (0.784314, 0.784314), n_a, bytes([200, 9, 0, 0])),
            carbin.Vertex((0.0, 0.04, z_back), (0.5, 1.0), (0.784314, 0.784314), n_a, bytes([200, 9, 0, 0])),
            carbin.Vertex((-0.04, 0.04, z_back), (0.0, 1.0), (0.784314, 0.784314), n_a, bytes([200, 9, 0, 0])),
            # Right half (x in [0.0, 0.04]): same (pos, uv0) along x=0, AO=100, uv1=(0.392157, 0.392157), normal=n_b
            carbin.Vertex((0.0, -0.04, z_back), (0.5, 0.0), (0.392157, 0.392157), n_b, bytes([100, 9, 0, 0])),
            carbin.Vertex((0.04, -0.04, z_back), (1.0, 0.0), (0.392157, 0.392157), n_b, bytes([100, 9, 0, 0])),
            carbin.Vertex((0.04, 0.04, z_back), (1.0, 1.0), (0.392157, 0.392157), n_b, bytes([100, 9, 0, 0])),
            carbin.Vertex((0.0, 0.04, z_back), (0.5, 1.0), (0.392157, 0.392157), n_b, bytes([100, 9, 0, 0])),
        ]
        quats = np.array(
            [[0, 0, 0, 32767]] * 4 + [[0, 0, 32767, 0]] * 4,
            dtype=np.int16,
        )
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = carbin._VertexPool(verts, quaternions=quats)
        sec.subsections = [
            carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7]),
        ]
        sections = [sec]
        gauges._clip_backing_faces(sections, [quad], eye)
        out_pool = sections[0].lod0_vertices
        out_tris = sections[0].subsections[0].tri_array()
        # Every triangle must stay strictly pure-A or pure-B (never mixing AO=200 and AO=100 across x=0!).
        for a, b, c in out_tris.tolist():
            aos = {out_pool[v].extra[0] for v in (a, b, c)}
            self.assertEqual(len(aos), 1, f"Triangle {(a, b, c)} mixed AO seam: {aos}")
            uv1s = {round(out_pool[v].uv1[0], 5) for v in (a, b, c)}
            self.assertEqual(len(uv1s), 1, f"Triangle {(a, b, c)} mixed UV1 seam: {uv1s}")
            nrms = {tuple(round(c, 3) for c in out_pool[v].normal) for v in (a, b, c)}
            self.assertEqual(len(nrms), 1, f"Triangle {(a, b, c)} mixed normal seam: {nrms}")
            qs = {tuple(int(k) for k in out_pool.quaternions[v]) for v in (a, b, c)}
            self.assertEqual(len(qs), 1, f"Triangle {(a, b, c)} mixed quaternion seam: {qs}")
        self.assertEqual(self._unmatched_quantized_interior_edges(sections[0], (-0.04, 0.04, -0.04, 0.04)), [])

    def test_cross_subsection_boundary_emits_watertight_skirt(self):
        # Identical backing geometry split across two subsections (interior + gauge_emissive) meeting at
        # x = 0: when the display covers x < 0 right up to the shared edge, subsection 0 must emit a
        # sealing skirt against subsection 1's adjacent untouched surface edge at x = 0 (with 0 unmatched edges).
        eye = (0.0, 0.0, 0.5)
        z_back = -0.0005
        # Compute exact x_right so the expanded slab's right side plane passes through x = 0 on z = z_back.
        probe = self._make_rect_quad(-0.015, -0.000425, -0.015, 0.015, 0.0)
        slabs = gauges._quad_backing_slabs([probe], np.asarray(eye, dtype=np.float64))
        # Rightmost plane has normal[0] < -0.9; shift x_right by its exact x-intercept on z_back.
        r_sn = next(s.normals[i] for s in slabs for i in range(3) if s.normals[i][0] < -0.9)
        r_o = next(s.origins[i] for s in slabs for i in range(3) if s.normals[i][0] < -0.9)
        x_hit = float(r_o[0] - r_sn[2] / r_sn[0] * (z_back - r_o[2]))
        quad = self._make_rect_quad(-0.015, -0.000425 - x_hit, -0.015, 0.015, 0.0)
        verts = [
            carbin.Vertex((-0.04, -0.04, z_back), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, -0.04, z_back), (0.5, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.04, z_back), (0.5, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.04, 0.04, z_back), (0.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, -0.04, z_back), (0.5, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.04, -0.04, z_back), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.04, 0.04, z_back), (1.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.04, z_back), (0.5, 1.0), (), (0.0, 0.0, 1.0)),
        ]
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = [
            carbin.SubSection("interior", 0, 4, (), [0, 1, 2, 0, 2, 3]),
            carbin.SubSection("gauge_emissive", 0, 4, (), [4, 5, 6, 4, 6, 7]),
        ]
        sections = [sec]
        gauges._clip_backing_faces(sections, [quad], eye)
        # Watertight across the combined two subsections (zero unmatched quantized interior edges along x = 0!).
        self.assertEqual(self._unmatched_quantized_interior_edges(sections[0], (-0.04, 0.04, -0.04, 0.04)), [])
        # Subsection 0 emitted skirt triangles along x = 0 connecting z_back to the recessed floor.
        pos = gauges._pool_positions(sections[0].lod0_vertices)
        sub0_tris = sections[0].subsections[0].tri_array()
        skirt_at_x0 = [
            t
            for t in sub0_tris
            if np.all(np.abs(pos[t, 0]) < 1e-4)
            and float(pos[t, 2].max()) > z_back - 1e-4
            and float(pos[t, 2].min()) < z_back - digital_dash.SHEET_SAFE_DEPTH
        ]
        self.assertGreaterEqual(len(skirt_at_x0), 2)

    def test_cockpit_cutouts_and_needles_excluded_from_backing_recession(self):
        from dsfforza.convert import decals

        eye = (0.0, 0.0, 0.5)
        quad = self._make_rect_quad(-0.02, 0.02, -0.02, 0.02, 0.0)
        z_back = -0.0005
        verts = [
            carbin.Vertex((-0.01, -0.01, z_back), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.01, -0.01, z_back), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.01, z_back), (0.5, 1.0), (), (0.0, 0.0, 1.0)),
        ]
        protected = [*sorted(decals.COCKPIT_CUTOUT), "gauge_needle", "dsf_needle"]
        subs = [carbin.SubSection(tech, 0, 4, (), [0, 1, 2]) for tech in protected]
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = subs
        sections = [sec]
        gauges._clip_backing_faces(sections, [quad], eye)
        # None of the 7 COCKPIT_CUTOUT techniques or needle techniques may be touched.
        self.assertIs(sections[0], sec)

    def test_quantized_zero_overlap_under_int16_and_vo3d_camera_motion_and_no_zero_area_tris(self):
        # Tilted small LED (like POR_918Spyder_14) with VO3D speed advance p542=0.15 m and right look p583=0.175 m:
        # after DSF int16 quantization (1/4096 m), ZERO non-recessed backing overlaps the display frustum from
        # rest, p542, or p583, every recessed floor triangle sits >= SHEET_SAFE_DEPTH behind the quantized display,
        # and ZERO emitted triangles have zero quantized area.
        from dsfforza.build.handling import VO3D
        from dsfforza.convert.forza2dsf.materials import POSITION_SCALE

        eye = np.array((0.0, 0.25, 0.70), dtype=np.float64)
        vo3d = VO3D(1, {542: 0.15, 583: 0.175}).build()
        # Small 4x2 mm tilted LED at z = 0, backing at z = -0.0009 (0.9 mm behind, matching 918 Spyder).
        quad = self._make_rect_quad(-0.002, 0.002, -0.001, 0.001, 0.0)
        z_back = -0.0009
        verts = [
            carbin.Vertex((-0.05, -0.05, z_back), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.05, -0.05, z_back), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.05, 0.05, z_back), (1.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.05, 0.05, z_back), (0.0, 1.0), (), (0.0, 0.0, 1.0)),
        ]
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = [carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 2, 3])]
        sections = [sec]
        gauges._clip_backing_faces(sections, [quad], eye, vo3d_data=vo3d)

        # Quantize BOTH the display and the resulting backing mesh onto DSF's 1/4096 m int16 lattice.
        q_dig = np.rint(np.asarray(quad.corners, dtype=np.float64) * POSITION_SCALE) / POSITION_SCALE
        q_pos = np.rint(gauges._pool_positions(sections[0].lod0_vertices) * POSITION_SCALE) / POSITION_SCALE
        tris = sections[0].subsections[0].tri_array()
        tri_pts = q_pos[tris]
        cross = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
        areas = 0.5 * np.linalg.norm(cross, axis=1)
        # Zero degenerate quantized triangles emitted!
        self.assertTrue(np.all(areas > 0.0), f"Emitted {(areas <= 0.0).sum()} quantized zero-area triangles")
        c_n = cross / (2.0 * areas[:, None])
        # Check exact unexpanded quantized frustum from rest, p542, AND p583 against SHEET_SAFE_DEPTH:
        # zero non-skirt (|n.nd| >= sqrt(0.5)) overlap must remain!
        unit_tri = [np.array((1.0, 0.0, 0.0)), np.array((0.0, 1.0, 0.0)), np.array((0.0, 0.0, 1.0))]
        for e_test in (eye, eye + np.array((0.0, 0.0, -0.15)), eye + np.array((0.0, 0.0, -0.175))):
            for ti, tj, tk in quad.triangles():
                d0, d1, d2 = q_dig[ti], q_dig[tj], q_dig[tk]
                dn = np.array((0.0, 0.0, 1.0))
                sn_list = []
                for va, vb, opp in ((d0, d1, d2), (d1, d2, d0), (d2, d0, d1)):
                    sn = np.cross(vb - e_test, va - e_test)
                    if float(np.dot(sn, opp - e_test)) < 0.0:
                        sn = -sn
                    sn_list.append(sn / float(np.linalg.norm(sn)))
                cos_v = float(
                    np.dot(dn, (e_test - (d0 + d1 + d2) / 3.0) / np.linalg.norm(e_test - (d0 + d1 + d2) / 3.0))
                )
                origins = np.array((*((e_test,) * 3), d0 + 1e-6 * dn, d0 - digital_dash.SHEET_SAFE_DEPTH * cos_v * dn))
                normals = np.array((*sn_list, -dn, dn))
                par = np.abs(c_n @ dn) >= math.sqrt(0.5)
                dists = np.einsum("kvc,pc->kvp", tri_pts[par], normals) - (origins * normals).sum(axis=1)
                for li in np.flatnonzero((dists.max(axis=1) >= 0.0).all(axis=1)):
                    _, in_p = gauges._split_bary_poly(unit_tri, dists[li].T)
                    if in_p is not None:
                        ov = gauges._bary_poly_area(in_p, float(areas[par][li]))
                        self.assertLess(ov, 1e-10, f"Residual quantized overlap {ov * 1e6:.4f} mm2 from eye {e_test}")

    def test_acute_sliver_display_triangle_has_no_miter_spike(self):
        # Acute 4.2-deg sliver digital triangle (6.6 mm x 0.49 mm, matching POR_911TurboS_14 dig=2):
        # corner bevel planes must clamp the recessed pocket strictly within ~0.5 mm of the display
        # vertices rather than shooting a ~12-25 mm miter spike across the surrounding dial face.
        eye = (0.0, 0.0, 0.75)
        sliver = digital_dash.Quad(
            [(-0.0033, 0.0, 0.0), (0.0033, 0.0, 0.0), (-0.0033, 0.00049, 0.0)],
            [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
            digital_dash.GEAR,
            [[0, 1, 2]],
            single_sided=True,
        )
        z_back = -0.00025
        verts = [
            carbin.Vertex((-0.05, -0.05, z_back), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.05, -0.05, z_back), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.05, 0.05, z_back), (1.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.05, 0.05, z_back), (0.0, 1.0), (), (0.0, 0.0, 1.0)),
        ]
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = [carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 2, 3])]
        sections = [sec]
        gauges._clip_backing_faces(sections, [sliver], eye)
        pos = gauges._pool_positions(sections[0].lod0_vertices)
        recess_pts = pos[pos[:, 2] < z_back - digital_dash.SHEET_SAFE_DEPTH]
        self.assertGreater(len(recess_pts), 0)
        # All recessed points must stay strictly within 1 mm of the 6.6 mm sliver (x in [-0.0033, +0.0033]).
        self.assertLessEqual(float(recess_pts[:, 0].max()), 0.0043)
        self.assertGreaterEqual(float(recess_pts[:, 0].min()), -0.0043)

    def test_multi_quad_unwelded_grid_avoids_fragmentation_blowup(self):
        # Unwelded multi-quad display (like MAZ_RX8R3_11: 80+ triangles across 4 touching quads
        # with duplicate corner vertices per cell) must detect shared internal edges geometrically
        # across quads and prune zero-area fragments between slabs so clipping stays bounded and
        # leaves zero non-recessed backing behind the display.
        eye = (0.0, 0.0, 0.75)
        quads = []
        # 4 touching quads, each a 4x3 grid of 12 unwelded 2-triangle cells (96 tris total, 384 corners).
        for q_col in range(4):
            corners = []
            uvs = []
            tris = []
            for row in range(3):
                for col in range(4):
                    x0 = -0.04 + (q_col * 4 + col) * 0.005
                    x1 = x0 + 0.005
                    y0 = -0.0075 + row * 0.005
                    y1 = y0 + 0.005
                    base = len(corners)
                    corners.extend([(x0, y0, 0.0), (x1, y0, 0.0), (x1, y1, 0.0), (x0, y1, 0.0)])
                    uvs.extend([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)])
                    tris.extend([[base, base + 1, base + 2], [base, base + 2, base + 3]])
            quads.append(digital_dash.Quad(corners, uvs, digital_dash.STATIC, tris, single_sided=True))

        z_back = -0.00025
        verts = [
            carbin.Vertex((-0.08, -0.05, z_back), (0.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.08, -0.05, z_back), (1.0, 0.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.08, 0.05, z_back), (1.0, 1.0), (), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.08, 0.05, z_back), (0.0, 1.0), (), (0.0, 0.0, 1.0)),
        ]
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = [carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 2, 3])]
        sections = [sec]
        gauges._clip_backing_faces(sections, quads, eye)

        tris_out = sections[0].subsections[0].tri_array()
        pos_out = gauges._pool_positions(sections[0].lod0_vertices)
        # No exponential blowup (well under a few thousand triangles for 96 display tris).
        self.assertLess(len(tris_out), 1500)
        # All interior display area is recessed beyond SHEET_SAFE_DEPTH (no surface tri overlaps [-0.04, 0.04] x [-0.0075, 0.0075]).
        surf = pos_out[tris_out][:, :, 2].mean(axis=1) > z_back - 0.001
        centers = pos_out[tris_out[surf]].mean(axis=1)
        inside_box = (
            (centers[:, 0] > -0.039) & (centers[:, 0] < 0.039) & (centers[:, 1] > -0.0065) & (centers[:, 1] < 0.0065)
        )
        self.assertFalse(bool(inside_box.any()))

    def test_tilted_coplanar_display_clears_quantized_ray_depth_across_camera_envelope(self):
        # Exact tilted coplanar counterexample (dn = (1, 1, 1)/sqrt(3), 54.7 deg tilt, offset 0.12 mm
        # near half-lattice 0.5/4096 so display and backing can round oppositely by _DSF_QUANT_PAIR):
        # after int16 packing, every eye in {rest, p542=150 mm, p583=175 mm} must see 0.0000 mm^2
        # unsafe overlap and quantized ray depth >= SHEET_SAFE_DEPTH (3.5 mm).
        from dsfforza.build.handling import VO3D
        from dsfforza.convert.forza2dsf.materials import POSITION_SCALE

        eye = np.array([0.045, 0.295, 0.745], dtype=np.float64)
        vo3d = VO3D(1, {542: 0.150, 583: 0.175}).build()
        corners = 0.00012 + np.array([[-5, 1, 4], [1, -5, 4], [5, -1, -4], [-1, 5, -4]], dtype=np.float64) / 4096.0
        quad = digital_dash.Quad(
            [tuple(c) for c in corners],
            [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
            digital_dash.GEAR,
            [[0, 1, 2], [0, 2, 3]],
            single_sided=True,
        )
        # Coplanar backing sheet extending beyond the tilted display in the same plane dn = (1,1,1)/sqrt(3).
        u_ax = np.array([1.0, -1.0, 0.0]) / math.sqrt(2.0)
        v_ax = np.array([1.0, 1.0, -2.0]) / math.sqrt(6.0)
        dn = np.array([1.0, 1.0, 1.0]) / math.sqrt(3.0)
        c0 = corners.mean(axis=0)
        b_pts = [c0 + s * 0.03 * u_ax + t * 0.03 * v_ax for s, t in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        verts = [carbin.Vertex(tuple(p), (0.0, 0.0), (), tuple(dn)) for p in b_pts]
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = verts
        sec.subsections = [carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 2, 3])]
        sections = [sec]
        gauges._clip_backing_faces(sections, [quad], eye, vo3d_data=vo3d)

        q_dig = np.rint(corners * POSITION_SCALE) / POSITION_SCALE
        q_pos = np.rint(gauges._pool_positions(sections[0].lod0_vertices) * POSITION_SCALE) / POSITION_SCALE
        tris = sections[0].subsections[0].tri_array()
        tri_pts = q_pos[tris]
        cross = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
        areas = 0.5 * np.linalg.norm(cross, axis=1)
        self.assertTrue(np.all(areas > 0.0))
        c_n = cross / (2.0 * areas[:, None])
        unit_tri = [np.array((1.0, 0.0, 0.0)), np.array((0.0, 1.0, 0.0)), np.array((0.0, 0.0, 1.0))]
        for e_test in (eye, eye + np.array([0.0, 0.0, -0.150]), eye + np.array([0.0, 0.0, -0.175])):
            for ti, tj, tk in quad.triangles():
                d0, d1, d2 = q_dig[ti], q_dig[tj], q_dig[tk]
                qdn = np.cross(d1 - d0, d2 - d0)
                qdn /= float(np.linalg.norm(qdn))
                to_e = e_test - (d0 + d1 + d2) / 3.0
                cv = float(np.dot(qdn, to_e / np.linalg.norm(to_e)))
                if cv < 0.0:
                    qdn, cv, d1, d2 = -qdn, -cv, d2, d1
                sn_list = []
                for va, vb, opp in ((d0, d1, d2), (d1, d2, d0), (d2, d0, d1)):
                    sn = np.cross(vb - e_test, va - e_test)
                    if float(np.dot(sn, opp - e_test)) < 0.0:
                        sn = -sn
                    sn_list.append(sn / float(np.linalg.norm(sn)))
                origins = np.array(
                    (*((e_test,) * 3), d0 + 1e-6 * cv * qdn, d0 - digital_dash.SHEET_SAFE_DEPTH * cv * qdn)
                )
                normals = np.array((*sn_list, -qdn, qdn))
                par = np.abs(c_n @ qdn) >= math.sqrt(0.5)
                dists = np.einsum("kvc,pc->kvp", tri_pts[par], normals) - (origins * normals).sum(axis=1)
                for li in np.flatnonzero((dists.max(axis=1) >= 0.0).all(axis=1)):
                    _, in_p = gauges._split_bary_poly(unit_tri, dists[li].T)
                    if in_p is not None:
                        ov = gauges._bary_poly_area(in_p, float(areas[par][li]))
                        self.assertLess(ov, 1e-10, f"Tilted floor overlap {ov * 1e6:.4f} mm2 at eye {e_test}")

    def test_host_free_backing_camera_vo3d_uses_synthesized_advances(self):
        # Host-free builds must synthesize the car's final p542/p583 (e.g. donor 286's 275 mm)
        # instead of template 266's 200 mm / 175 mm, cache across retries, and skip non-host-free
        # or non-FH4-panel cars.
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock

        from dsfforza.build import handling, port_car
        from dsfforza.convert import forza2dsf

        fake_car = SimpleNamespace(name="TST_Car_20", scene=SimpleNamespace(digital_panel=object()))
        no_panel_car = SimpleNamespace(name="TST_Car_20", scene=None)
        fake_db = Path("fake_fh4.slt")
        synth_params = {542: 0.275, 583: 0.210}
        with mock.patch("dsfforza.build.handling_dsf.synthesize_vo3d", return_value=(synth_params, {})) as m_synth:
            cache: dict = {}
            raw1 = port_car._backing_camera_vo3d(
                fake_car, fake_db, host_free=True, handling_mode="fh4", no_handling=False, retry_cache=cache
            )
            raw2 = port_car._backing_camera_vo3d(
                fake_car, fake_db, host_free=True, handling_mode="fh4", no_handling=False, retry_cache=cache
            )
            self.assertIsNotNone(raw1)
            self.assertEqual(raw1, raw2)
            self.assertEqual(m_synth.call_count, 1)
            self.assertTrue(m_synth.call_args.kwargs["fh4"])
            parsed = handling.VO3D.parse(raw1)
            self.assertAlmostEqual(float(parsed.get(542)), 0.275, places=6)
            self.assertAlmostEqual(float(parsed.get(583)), 0.210, places=6)
            # Legacy host, --no-handling, and non-FH4-panel cars must return None (use host VO3D).
            self.assertIsNone(
                port_car._backing_camera_vo3d(
                    fake_car, fake_db, host_free=False, handling_mode="fh4", no_handling=False, retry_cache=cache
                )
            )
            self.assertIsNone(
                port_car._backing_camera_vo3d(
                    fake_car, fake_db, host_free=True, handling_mode="fh4", no_handling=True, retry_cache=cache
                )
            )
            self.assertIsNone(
                port_car._backing_camera_vo3d(
                    no_panel_car, fake_db, host_free=True, handling_mode="fh4", no_handling=False, retry_cache=cache
                )
            )
        # Verify _backing_camera_eyes extracts the synthesized 275 mm / 210 mm advances along Forza -Z
        # and forza2dsf.ConvertOptions carries backing_camera_vo3d distinct from template 266's VO3D.
        opts = forza2dsf.ConvertOptions(backing_camera_vo3d=raw1)
        self.assertEqual(opts.backing_camera_vo3d, raw1)
        eye = np.array([0.0, 0.8, 0.4], dtype=np.float64)
        base_eye, extras = gauges._backing_camera_eyes(eye, opts.backing_camera_vo3d)
        np.testing.assert_allclose(base_eye, eye)
        self.assertEqual(len(extras), 2)
        np.testing.assert_allclose(extras[0], [0.0, 0.8, 0.4 - 0.275], atol=1e-6)
        np.testing.assert_allclose(extras[1], [0.0, 0.8, 0.4 - 0.210], atol=1e-6)

    def test_nearly_edge_on_display_skips_safely_without_empty_front_eyes_crash(self):
        # Display plane lying within _BACKING_F32_TOL of eye (x = 0.0449995 vs eye x = 0.045):
        # front_eyes is empty and _tri_backing_slab must return None cleanly rather than raising ValueError.
        eye = np.array([0.045, 0.295, 0.745], dtype=np.float64)
        x = 0.0449995
        quad = digital_dash.Quad(
            [(x, 0.29, 0.0), (x, 0.30, 0.0), (x, 0.30, 0.01), (x, 0.29, 0.01)],
            [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
            digital_dash.GEAR,
            [[0, 1, 2], [0, 2, 3]],
            single_sided=True,
        )
        self.assertEqual(gauges._quad_backing_slabs([quad], eye), [])

    def test_steep_81_5_deg_tilted_coplanar_display_aabb_and_quantized_clearance(self):
        # Exact 81.52-deg tilted coplanar display counterexample: slab AABB must cover all
        # expanded side/bevel/back-plane vertices so deep_vertex and _backing_sub_changes never
        # reject steep-angle cut vertices, leaving 0.0000 mm^2 overlap across rest, p542, and p583.
        from dsfforza.build.handling import VO3D
        from dsfforza.convert.forza2dsf.materials import POSITION_SCALE

        eye = np.array([0.045, 0.295, 0.745], dtype=np.float64)
        vo3d = VO3D(1, {542: 0.150, 583: 0.175}).build()
        u = np.array([2.0, 9.0, 0.0], dtype=np.float64)
        v = np.array([-1.0, 1.0, 8.0], dtype=np.float64)
        corners = 0.00012 + np.array([-u - v, u - v, u + v, -u + v], dtype=np.float64) / 4096.0
        quad = digital_dash.Quad(
            [tuple(c) for c in corners],
            [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
            digital_dash.GEAR,
            [[0, 1, 2], [0, 2, 3]],
            single_sided=True,
        )
        dn = np.cross(u, v)
        dn /= float(np.linalg.norm(dn))
        if float(np.dot(dn, eye - corners.mean(axis=0))) < 0.0:
            dn = -dn
        u_hat = u / float(np.linalg.norm(u))
        v_hat = np.cross(dn, u_hat)
        c0 = corners.mean(axis=0)
        b_pts = [c0 + s * 0.03 * u_hat + t * 0.03 * v_hat for s, t in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        sec = carbin.Section("interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod0_vertices = [carbin.Vertex(tuple(p), (0.0, 0.0), (), tuple(dn)) for p in b_pts]
        sec.subsections = [carbin.SubSection("gauge_emissive", 0, 4, (), [0, 1, 2, 0, 2, 3])]
        sections = [sec]
        gauges._clip_backing_faces(sections, [quad], eye, vo3d_data=vo3d)

        q_dig = np.rint(corners * POSITION_SCALE) / POSITION_SCALE
        q_pos = np.rint(gauges._pool_positions(sections[0].lod0_vertices) * POSITION_SCALE) / POSITION_SCALE
        tris = sections[0].subsections[0].tri_array()
        tri_pts = q_pos[tris]
        cross = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
        areas = 0.5 * np.linalg.norm(cross, axis=1)
        self.assertTrue(np.all(areas > 0.0))
        c_n = cross / (2.0 * areas[:, None])
        unit_tri = [np.array((1.0, 0.0, 0.0)), np.array((0.0, 1.0, 0.0)), np.array((0.0, 0.0, 1.0))]
        for e_test in (eye, eye + np.array([0.0, 0.0, -0.150]), eye + np.array([0.0, 0.0, -0.175])):
            for ti, tj, tk in quad.triangles():
                d0, d1, d2 = q_dig[ti], q_dig[tj], q_dig[tk]
                qdn = np.cross(d1 - d0, d2 - d0)
                qdn /= float(np.linalg.norm(qdn))
                to_e = e_test - (d0 + d1 + d2) / 3.0
                cv = float(np.dot(qdn, to_e / np.linalg.norm(to_e)))
                if cv < 0.0:
                    qdn, cv, d1, d2 = -qdn, -cv, d2, d1
                sn_list = []
                for va, vb, opp in ((d0, d1, d2), (d1, d2, d0), (d2, d0, d1)):
                    sn = np.cross(vb - e_test, va - e_test)
                    if float(np.dot(sn, opp - e_test)) < 0.0:
                        sn = -sn
                    sn_list.append(sn / float(np.linalg.norm(sn)))
                origins = np.array(
                    (*((e_test,) * 3), d0 + 1e-6 * cv * qdn, d0 - digital_dash.SHEET_SAFE_DEPTH * cv * qdn)
                )
                normals = np.array((*sn_list, -qdn, qdn))
                par = np.abs(c_n @ qdn) >= math.sqrt(0.5)
                dists = np.einsum("kvc,pc->kvp", tri_pts[par], normals) - (origins * normals).sum(axis=1)
                for li in np.flatnonzero((dists.max(axis=1) >= 0.0).all(axis=1)):
                    _, in_p = gauges._split_bary_poly(unit_tri, dists[li].T)
                    if in_p is not None:
                        ov = gauges._bary_poly_area(in_p, float(areas[par][li]))
                        self.assertLess(ov, 1e-10, f"81.52-deg overlap {ov * 1e6:.4f} mm2 at eye {e_test}")
