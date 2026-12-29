"""FH4 digital dash Part 9E (Rank 3) unit tests (#935).

Covers:
1. Strictly proven no-op constant Canvas.Top / Canvas.Left storyboard tracks (retaining animated sx/sy).
2. Paint-inert IsEnabled tracks on plain unstyled <Rectangle> (with Visibility intact).
3. Out-of-bounds UV wrap guard (FH4 digitalgauge S1[1] is g_samplerLinearWrap, not Clamp).
4. Isolated composite v3 wipe alongside Gear/Speed cutouts and standalone shift-light LEDs.
5. PR #1374 review cleanup: singular skew guard (>= 89.999) and finite slope guard in _speed_geometry.
"""

from __future__ import annotations

import math
import struct
import unittest

import numpy as np
from tests import test_fh4_gauges_part8b as t_8b
from tests import test_fh4_gauges_part9a1 as fixtures
from tests import test_fh4_gauges_part9a2 as atlas
from tests import test_fh4_gauges_part9d as t_9d

from dsfforza.convert import dash_tracks
from dsfforza.convert.cockpit import CockpitFit
from dsfforza.convert.cockpit.visibility import cull_sections
from dsfforza.convert.fh4_gauges import canvas, resources, storyboards

_GROUP = "(UIElement.RenderTransform).(TransformGroup.Children)"
_SCALE_X = _GROUP + "[0].(ScaleTransform.ScaleX)"
_SCALE_Y = _GROUP + "[0].(ScaleTransform.ScaleY)"


def _dg4_font():
    header, page = t_8b._pack_vfont("DG4_PF_Ronda_Seven", t_8b._horizon_a_glyphs(), ascent=0.875)
    return resources.read_vfont(header, page)


def _island_mesh(x0: float, y0: float, x1: float, y1: float):
    xy = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=float)
    ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
    sec, sub, uv, _ = fixtures._make_section(xy, ix)
    return sec, sub, uv, ix


def _vis_track(target: str, t_on: str = "0:0:0.5") -> str:
    return (
        f'<ObjectAnimationUsingKeyFrames Storyboard.TargetName="{target}" '
        'Storyboard.TargetProperty="(UIElement.Visibility)">'
        '<DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>'
        f'<DiscreteObjectKeyFrame KeyTime="{t_on}" Value="{{x:Static Visibility.Visible}}"/>'
        "</ObjectAnimationUsingKeyFrames>"
    )


def _is_enabled_track(target: str) -> str:
    return (
        f'<BooleanAnimationUsingKeyFrames Storyboard.TargetName="{target}" '
        'Storyboard.TargetProperty="(UIElement.IsEnabled)">'
        '<DiscreteBooleanKeyFrame KeyTime="0" Value="True"/>'
        '<DiscreteBooleanKeyFrame KeyTime="0:0:0.25" Value="False"/>'
        "</BooleanAnimationUsingKeyFrames>"
    )


class ConstantCanvasPosTrackTests(unittest.TestCase):
    def setUp(self):
        self.fonts = {"DG4_PF_Ronda_Seven": _dg4_font()}
        self.img = np.full((35, 35, 4), (200, 200, 200, 255), dtype=np.uint8)

    def _aston_page(self, *, top_kfs: str, extra_elem_attrs: str = "", extra_body: str = "", left: str = "66.163"):
        sb = (
            '<Storyboard x:Key="Gear Analog">'
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="{_SCALE_X}">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0.8"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:0.5" Value="0.5"/>'
            "</DoubleAnimationUsingKeyFrames>"
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="{_SCALE_Y}">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="1"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:0.5" Value="0.65"/>'
            "</DoubleAnimationUsingKeyFrames>"
            f"{top_kfs}"
            "</Storyboard>"
        )
        body = (
            '<f:StoryboardController SeekPct="{Binding AnalogGear}" Target="{StaticResource Gear Analog}"/>'
            '<Canvas Canvas.Left="200" Canvas.Top="500">'
            f'<Image x:Name="Shift_R" Canvas.Left="{left}" Canvas.Top="8.167" Width="35" Height="35" '
            'Source="game:/media/cars/TEST/UI/shift_r.png" Stretch="Fill" RenderTransformOrigin="0.5,0.995" '
            f"{extra_elem_attrs}>"
            "<Image.RenderTransform><TransformGroup>"
            '<ScaleTransform ScaleX="0.5" ScaleY="0.65"/>'
            "</TransformGroup></Image.RenderTransform></Image>"
            "</Canvas>"
            f"{extra_body}"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG4_PF_Ronda_Seven" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="1080" Canvas.Top="560" Width="60" FontSize="48"/>'
        )
        return fixtures._page(body, resources=sb, min_gear=-1, max_gear=6)

    def test_noop_constant_canvas_top_and_left_unlocked_retaining_scale_envelope(self):
        _, sub, uv, ix = _island_mesh(1060.0, 540.0, 1170.0, 660.0)
        top_track = (
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="(Canvas.Top)">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="8.167"/>'
            "</DoubleAnimationUsingKeyFrames>"
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="(Canvas.Left)">'
            '<LinearDoubleKeyFrame KeyTime="0" Value="66.163"/>'
            '<LinearDoubleKeyFrame KeyTime="0:0:1" Value="66.163"/>'
            "</DoubleAnimationUsingKeyFrames>"
        )
        page = self._aston_page(top_kfs=top_track)
        _, all_targets, _, geom_targets, anim_map, _, _ = storyboards._page_context(page)
        self.assertIn("Shift_R", all_targets)
        self.assertIn("Shift_R", geom_targets)
        self.assertNotIn("other", anim_map["Shift_R"])
        self.assertEqual(anim_map["Shift_R"]["sx"], (0.5, 0.8))
        self.assertEqual(anim_map["Shift_R"]["sy"], (0.65, 1.0))

        panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"shift_r": self.img})
        self.assertIsNotNone(panel)
        self.assertEqual(panel.gear.font, "DG4_PF_Ronda_Seven")
        atlas._assert_zero_atlas_overlap(self, panel)

    def test_non_constant_canvas_top_and_bad_modifiers_fail_closed(self):
        _, sub, uv, ix = _island_mesh(1060.0, 540.0, 1170.0, 660.0)
        bad_tracks = (
            # Value differs from static Canvas.Top="8.167"
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="(Canvas.Top)">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="8.168"/>'
            "</DoubleAnimationUsingKeyFrames>",
            # Multi-keyframe with variation
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="(Canvas.Top)">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="8.167"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="12"/>'
            "</DoubleAnimationUsingKeyFrames>",
            # Additive modifier
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="(Canvas.Top)" IsAdditive="True">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="8.167"/>'
            "</DoubleAnimationUsingKeyFrames>",
            # KeySpline modifier
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="(Canvas.Top)">'
            '<SplineDoubleKeyFrame KeyTime="0" Value="8.167" KeySpline="0,0 1,1"/>'
            "</DoubleAnimationUsingKeyFrames>",
            # Empty track
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="(Canvas.Top)"/>',
        )
        for tr in bad_tracks:
            with self.subTest(track=tr):
                page = self._aston_page(top_kfs=tr)
                _, _, _, _, anim_map, _, _ = storyboards._page_context(page)
                self.assertIn("other", anim_map["Shift_R"])
                self.assertIsNone(fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"shift_r": self.img}))

    def test_on_crop_constant_canvas_top_and_scale_overlap_stay_blocked(self):
        # Shift_R placed inside the crop must still fail closed (stays in all_targets / animated scale envelope).
        _, sub, uv, ix = _island_mesh(250.0, 495.0, 340.0, 565.0)
        top_track = (
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="(Canvas.Top)">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="8.167"/>'
            "</DoubleAnimationUsingKeyFrames>"
        )
        extra_gear = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG4_PF_Ronda_Seven" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="270" Canvas.Top="505" Width="60" FontSize="40"/>'
        )
        page = self._aston_page(top_kfs=top_track, extra_body=extra_gear)
        self.assertIsNone(fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"shift_r": self.img}))

    def test_omitted_canvas_top_with_implicit_style_fails_closed(self):
        # Implicit <Style TargetType="Image"> sets Canvas.Top="60", while the storyboard moves it to 0 at t=1s.
        # Omitted Canvas.Top must never be assumed to be 0.0.
        _, sub, uv, ix = _island_mesh(1060.0, 540.0, 1170.0, 660.0)
        sb = (
            '<Style TargetType="Image"><Setter Property="Canvas.Top" Value="60"/></Style>'
            '<Storyboard x:Key="Gear Analog">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Shift_R" Storyboard.TargetProperty="(Canvas.Top)">'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="0"/>'
            "</DoubleAnimationUsingKeyFrames>"
            "</Storyboard>"
        )
        body = (
            '<f:StoryboardController SeekPct="{Binding AnalogGear}" Target="{StaticResource Gear Analog}"/>'
            '<Canvas Canvas.Left="200" Canvas.Top="500">'
            '<Image x:Name="Shift_R" Canvas.Left="66.163" Width="35" Height="35" '
            'Source="game:/media/cars/TEST/UI/shift_r.png" Stretch="Fill"/>'
            "</Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG4_PF_Ronda_Seven" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="1080" Canvas.Top="560" Width="60" FontSize="48"/>'
        )
        page = fixtures._page(body, resources=sb, min_gear=-1, max_gear=6)
        _, _, _, _, anim_map, _, _ = storyboards._page_context(page)
        self.assertIn("other", anim_map["Shift_R"])
        self.assertIsNone(fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"shift_r": self.img}))


class InertRectIsEnabledTests(unittest.TestCase):
    def _page_with_enabled(
        self,
        *,
        target_xml: str = '<Rectangle x:Name="Hatch_6" Fill="#FFF4F4F5" Canvas.Left="104" Canvas.Top="133" Width="20" Height="20" Visibility="Hidden"/>',
        extra_resources: str = "",
        extra_body: str = "",
    ):
        sb = f'<Storyboard x:Key="Tach">{_vis_track("Hatch_6")}{_is_enabled_track("Hatch_6")}</Storyboard>'
        body = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            f"{target_xml}{extra_body}"
        )
        return fixtures._page(body, resources=sb + extra_resources, max_rpm=10000)

    def test_plain_rectangle_inert_is_enabled_keeps_visibility_track(self):
        _, sub, uv, ix = _island_mesh(96.0, 124.0, 136.0, 164.0)
        page = self._page_with_enabled()
        plan = storyboards._parse_tach_plan(page)
        self.assertIsNotNone(plan)
        self.assertIn("Hatch_6", plan.tracks)
        self.assertIn("vis", plan.tracks["Hatch_6"])
        self.assertNotIn("Hatch_6", plan.unsupported)

        panel = fixtures._find(page, sub, uv, ix, fonts={})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.tach.layers), 1)
        self.assertEqual(panel.tach.max_rpm, 10000)
        atlas._assert_zero_atlas_overlap(self, panel)

    def test_is_enabled_on_non_rectangle_styled_or_triggered_fails_closed(self):
        _, sub, uv, ix = _island_mesh(96.0, 124.0, 136.0, 164.0)
        img = np.full((20, 20, 4), (240, 240, 240, 255), dtype=np.uint8)
        cases = (
            # Non-Rectangle target (<Image>)
            {
                "target_xml": '<Image x:Name="Hatch_6" Source="game:/media/cars/TEST/UI/led.png" Stretch="Fill" '
                'Canvas.Left="104" Canvas.Top="133" Width="20" Height="20" Visibility="Hidden"/>',
            },
            # Non-Rectangle target (<Canvas>)
            {
                "target_xml": '<Canvas x:Name="Hatch_6" Canvas.Left="104" Canvas.Top="133" Width="20" Height="20" Visibility="Hidden">'
                '<Rectangle Fill="White" Width="20" Height="20"/></Canvas>',
            },
            # Explicit Style attribute on Rectangle
            {
                "target_xml": '<Rectangle x:Name="Hatch_6" Style="{StaticResource RectStyle}" Fill="#FFF4F4F5" '
                'Canvas.Left="104" Canvas.Top="133" Width="20" Height="20" Visibility="Hidden"/>',
                "extra_resources": '<Style x:Key="RectStyle" TargetType="{x:Type Rectangle}"/>',
            },
            # Implicit Style targeting Rectangle
            {
                "extra_resources": '<Style TargetType="{x:Type Rectangle}"><Setter Property="Opacity" Value="0.5"/></Style>',
            },
            # Page contains a Trigger referencing IsEnabled
            {
                "extra_resources": '<Style x:Key="TextStyle" TargetType="{x:Type local:FastTextBlock}">'
                '<Style.Triggers><Trigger Property="IsEnabled" Value="False">'
                '<Setter Property="Opacity" Value="0.2"/></Trigger></Style.Triggers></Style>',
            },
            # Non-empty VisualState (e.g. Disabled state with Storyboard)
            {
                "extra_body": '<VisualStateManager.VisualStateGroups><VisualStateGroup x:Name="CommonStates">'
                '<VisualState x:Name="Disabled"><Storyboard/></VisualState>'
                "</VisualStateGroup></VisualStateManager.VisualStateGroups>",
            },
            # Another element binds ElementName=Hatch_6 via markup extension
            {
                "extra_body": '<Rectangle Fill="White" Opacity="{Binding IsEnabled, ElementName=Hatch_6}" '
                'Canvas.Left="500" Canvas.Top="500" Width="10" Height="10"/>',
            },
            # Element-form <Binding ElementName="Hatch_6"><Binding.Path>IsEnabled</Binding.Path></Binding>
            {
                "extra_body": '<Rectangle Fill="White" Canvas.Left="500" Canvas.Top="500" Width="10" Height="10">'
                '<Rectangle.Opacity><Binding ElementName="Hatch_6"><Binding.Path>IsEnabled</Binding.Path></Binding>'
                "</Rectangle.Opacity></Rectangle>",
            },
            # Element-form <Binding> with child <Binding.ElementName>
            {
                "extra_body": '<Rectangle Fill="White" Canvas.Left="500" Canvas.Top="500" Width="10" Height="10">'
                "<Rectangle.Opacity><Binding><Binding.ElementName>Hatch_6</Binding.ElementName></Binding>"
                "</Rectangle.Opacity></Rectangle>",
            },
            # Element-form <Binding> inside a referenced brush resource
            {
                "extra_resources": '<SolidColorBrush x:Key="BoundBrush" Color="White">'
                '<SolidColorBrush.Opacity><Binding ElementName="Hatch_6"><Binding.Path>IsEnabled</Binding.Path>'
                "</Binding></SolidColorBrush.Opacity></SolidColorBrush>",
            },
            # Static OpacityMask attribute on Hatch_6
            {
                "target_xml": '<Rectangle x:Name="Hatch_6" Fill="#FFF4F4F5" OpacityMask="#00000000" '
                'Canvas.Left="104" Canvas.Top="133" Width="20" Height="20" Visibility="Hidden"/>',
            },
            # Static <Rectangle.OpacityMask> property-element child on Hatch_6
            {
                "target_xml": '<Rectangle x:Name="Hatch_6" Fill="#FFF4F4F5" '
                'Canvas.Left="104" Canvas.Top="133" Width="20" Height="20" Visibility="Hidden">'
                '<Rectangle.OpacityMask><SolidColorBrush Color="#00000000"/></Rectangle.OpacityMask></Rectangle>',
            },
            # Bound <Rectangle.OpacityMask> on Hatch_6
            {
                "target_xml": '<Rectangle x:Name="Hatch_6" Fill="#FFF4F4F5" '
                'Canvas.Left="104" Canvas.Top="133" Width="20" Height="20" Visibility="Hidden">'
                '<Rectangle.OpacityMask><SolidColorBrush Color="White">'
                '<SolidColorBrush.Opacity><Binding RelativeSource="{RelativeSource Self}" Path="IsEnabled"/>'
                "</SolidColorBrush.Opacity></SolidColorBrush></Rectangle.OpacityMask></Rectangle>",
            },
        )
        for idx, kw in enumerate(cases):
            with self.subTest(case=idx):
                page = self._page_with_enabled(**kw)
                self.assertIsNone(storyboards._parse_tach_plan(page))
                self.assertIsNone(fixtures._find(page, sub, uv, ix, fonts={}, images={"led": img}))


class OutOfBoundsWrapGuardTests(unittest.TestCase):
    def test_oob_y_past_720_wraps_static_strip_and_blocks_live_wrapped_op(self):
        # FH4 digitalgauge/digitalgauge_clearcoat samples DigitalGaugeTexture (T4[12]) with S1[1]
        # (g_samplerLinearWrap), not Clamp. An island extending to y=723.758 wraps rows 720..724
        # to y=0..4: accepted when y=0..4 is static (Part 9F Rank 4C), rejected when a live op
        # intersects the wrapped strip.
        fonts = {"Horizon_A": t_8b._horizon_a_font()}
        _, sub, uv, ix = _island_mesh(10.0, 532.0, 600.0, 723.758)
        sb = f'<Storyboard x:Key="Tach">{_vis_track("Led")}</Storyboard>'
        body = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle x:Name="Led" Fill="#FFBCDFFE" Canvas.Left="150" Canvas.Top="580" Width="34" Height="40" Visibility="Hidden"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="30" Canvas.Top="564" Width="72" FontSize="56"/>'
        )
        page = fixtures._page(body, resources=sb, max_rpm=9000, use_mph=False)
        panel = fixtures._find(page, sub, uv, ix, fonts=fonts)
        self.assertIsNotNone(panel)
        atlas._assert_zero_atlas_overlap(self, panel)

        # Placing a live tach LED on the wrapped strip y=0..4 must fail closed.
        sb_live_wrap = f'<Storyboard x:Key="Tach">{_vis_track("Led")}{_vis_track("WrapLed")}</Storyboard>'
        body_live_wrap = (
            body
            + '<Rectangle x:Name="WrapLed" Fill="#FFFF0000" Canvas.Left="100" Canvas.Top="0" Width="40" Height="8" Visibility="Hidden"/>'
        )
        page_live_wrap = fixtures._page(body_live_wrap, resources=sb_live_wrap, max_rpm=9000, use_mph=False)
        self.assertIsNone(fixtures._find(page_live_wrap, sub, uv, ix, fonts=fonts))


class CompositeWipeTests(unittest.TestCase):
    def setUp(self):
        ha = t_8b._horizon_a_font()
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}

    def _wipe_track(self, name: str = "Yellow_Fill") -> str:
        return (
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="{name}" Storyboard.TargetProperty="{_SCALE_X}">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames>"
        )

    def test_isolated_composite_wipe_with_gear_speed_and_shift_leds(self):
        # Mirrors FOR_HooniganFiestaWRC_17: shift LED island + composite MFD with isolated horizontal v3 wipe,
        # Horizon_A Gear, Horizon_A km/h Speed, and static literal readouts.
        xy = np.array(
            [
                [356.0, 68.0],
                [388.0, 68.0],
                [388.0, 100.0],
                [356.0, 100.0],
                [370.0, 210.0],
                [900.0, 210.0],
                [900.0, 508.0],
                [370.0, 508.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        sec, sub, uv, _ = fixtures._make_section(xy, ix)
        sb = (
            f'<Storyboard x:Key="Tach">{self._wipe_track("Yellow_Fill")}</Storyboard>'
            f'<Storyboard x:Key="Shift">{_vis_track("Led_1", "0:0:0.75")}</Storyboard>'
        )
        body = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Shift}"/>'
            '<Rectangle x:Name="Led_1" Fill="#FF00FF00" Canvas.Left="360" Canvas.Top="72" Width="24" Height="24" Visibility="Hidden"/>'
            '<Canvas Canvas.Left="232" Canvas.Top="80" Width="816" Height="528">'
            '<Rectangle x:Name="Yellow_Fill" Fill="#FFFDFF00" Canvas.Left="146" Canvas.Top="154" Width="500" Height="20" '
            'RenderTransformOrigin="0,0.5">'
            '<Rectangle.RenderTransform><TransformGroup><ScaleTransform ScaleX="0"/></TransformGroup></Rectangle.RenderTransform>'
            "</Rectangle></Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG1_Arial" Foreground="White" TextAlignment="Center" '
            'Canvas.Left="430" Canvas.Top="280" Width="100" FontSize="72"/>'
            '<f:FastTextBlock Text="{Binding Speed}" FontFamily="DG1_Arial" Foreground="White" TextAlignment="Right" '
            'Canvas.Left="580" Canvas.Top="290" Width="200" FontSize="64"/>'
            '<f:FastTextBlock Text="12.87" FontFamily="DG1_Arial" Foreground="White" TextAlignment="Right" '
            'Canvas.Left="380" Canvas.Top="430" Width="120" FontSize="28"/>'
        )
        page = fixtures._page(body, resources=sb, max_rpm=9000, use_mph=False)
        panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (2048, 2048))
        self.assertIsNotNone(panel.tach)
        self.assertEqual(panel.tach.max_rpm, 9000)
        self.assertEqual(len(panel.tach.islands), 1)
        self.assertEqual(len(panel.tach.layers), 2)
        self.assertEqual(sum(1 for rec in panel.tach.layers if rec.track.wipe), 1)
        self.assertEqual(len(panel.composites), 1)
        comp = panel.composites[0]
        self.assertIsNotNone(comp.gear)
        self.assertIsNotNone(comp.speed)
        self.assertFalse(comp.speed.use_mph)
        self.assertIsNotNone(comp.tach_range)
        atlas._assert_zero_atlas_overlap(self, panel)

        # Bind 3D mesh and verify v3 wipe ABI byte 61 == 128 on the composite wipe layer.
        fit = CockpitFit(None, {}, (0.0, 0.0, 1.5), (), "", {}, {}, {})
        bound = panel.bind(fit, cull_sections([sec], {(0, 0): {0, 1, 2, 3}}))
        self.assertIsNotNone(bound.digital_plan)
        self.assertTrue(any(t.wipe for t in bound.digital_plan.tracks))
        decoded = atlas._decode_dxt5_rgba(2048, 2048, bound.digital_plan.rgba)
        wipe_idx = next(i for i, rec in enumerate(panel.tach.layers) if rec.track.wipe)
        xx = (wipe_idx % 2) * 256
        yy = (wipe_idx // 2) * dash_tracks.BLOCK
        ctrl = decoded[yy + 1, xx : xx + 256 : 2, 3].tobytes()
        self.assertEqual(ctrl[60:64], struct.pack("<BBH", 0, 128, 9000))

    def test_non_isolated_or_overlapping_or_unbounded_fuel_composite_wipe_fails_closed(self):
        _, sub, uv, ix = _island_mesh(370.0, 210.0, 900.0, 508.0)

        # 1. Non-isolated: wipe bar + opacity LED on the same composite island must fail closed.
        sb_mixed = f'<Storyboard x:Key="Tach">{self._wipe_track("Yellow_Fill")}{_vis_track("ExtraLed")}</Storyboard>'
        body_mixed = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle x:Name="Yellow_Fill" Fill="#FFFDFF00" Canvas.Left="378" Canvas.Top="234" Width="400" Height="20" '
            'RenderTransformOrigin="0,0.5"><Rectangle.RenderTransform><TransformGroup><ScaleTransform ScaleX="0"/></TransformGroup></Rectangle.RenderTransform></Rectangle>'
            '<Rectangle x:Name="ExtraLed" Fill="#FFFF0000" Canvas.Left="800" Canvas.Top="234" Width="20" Height="20" Visibility="Hidden"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG1_Arial" Foreground="White" TextAlignment="Center" '
            'Canvas.Left="430" Canvas.Top="300" Width="100" FontSize="72"/>'
        )
        self.assertIsNone(
            fixtures._find(fixtures._page(body_mixed, resources=sb_mixed, max_rpm=9000), sub, uv, ix, fonts=self.fonts)
        )

        # 2. Wipe bar overlapping the Gear cutout must fail closed.
        sb_ov = f'<Storyboard x:Key="Tach">{self._wipe_track("Yellow_Fill")}</Storyboard>'
        body_ov = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle x:Name="Yellow_Fill" Fill="#FFFDFF00" Canvas.Left="378" Canvas.Top="310" Width="400" Height="30" '
            'RenderTransformOrigin="0,0.5"><Rectangle.RenderTransform><TransformGroup><ScaleTransform ScaleX="0"/></TransformGroup></Rectangle.RenderTransform></Rectangle>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG1_Arial" Foreground="White" TextAlignment="Center" '
            'Canvas.Left="430" Canvas.Top="300" Width="100" FontSize="72"/>'
        )
        self.assertIsNone(
            fixtures._find(fixtures._page(body_ov, resources=sb_ov, max_rpm=9000), sub, uv, ix, fonts=self.fonts)
        )

        # 3. Unbounded FuelText on same row as Gear (KTM_XBowGT4_18 pattern) fails BC3 clearance.
        body_fuel = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle x:Name="Yellow_Fill" Fill="#FFFDFF00" Canvas.Left="378" Canvas.Top="234" Width="400" Height="20" '
            'RenderTransformOrigin="0,0.5"><Rectangle.RenderTransform><TransformGroup><ScaleTransform ScaleX="0"/></TransformGroup></Rectangle.RenderTransform></Rectangle>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG1_Arial" Foreground="White" TextAlignment="Center" '
            'Canvas.Left="430" Canvas.Top="320" Width="100" FontSize="72"/>'
            '<f:FastTextBlock Text="{Binding FuelText}" FontFamily="DG1_Arial" Foreground="White" TextAlignment="Right" '
            'Canvas.Left="760" Canvas.Top="340" Width="100" FontSize="32"/>'
        )
        self.assertIsNone(
            fixtures._find(fixtures._page(body_fuel, resources=sb_ov, max_rpm=9000), sub, uv, ix, fonts=self.fonts)
        )

    def test_dual_composite_speed_and_wipe_islands_pack_without_overlap(self):
        # Mirrors FOR_HooniganFiestaWRC_17 having both driver dash and center-console MFDs mapping the same
        # Gear + Speed + isolated v3 wipe region: both islands must bind live with zero BC3 atlas overlap.
        xy = np.array(
            [
                [356.0, 68.0],
                [388.0, 68.0],
                [388.0, 100.0],
                [356.0, 100.0],
                [370.0, 210.0],
                [900.0, 210.0],
                [900.0, 508.0],
                [370.0, 508.0],
                [374.0, 208.0],
                [904.0, 208.0],
                [904.0, 504.0],
                [374.0, 504.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7], [8, 9, 10], [8, 10, 11]], dtype=int)
        _sec, sub, uv, _ = fixtures._make_section(xy, ix)
        sb = (
            f'<Storyboard x:Key="Tach">{self._wipe_track("Yellow_Fill")}</Storyboard>'
            f'<Storyboard x:Key="Shift">{_vis_track("Led_1", "0:0:0.75")}</Storyboard>'
        )
        body = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Shift}"/>'
            '<Rectangle x:Name="Led_1" Fill="#FF00FF00" Canvas.Left="360" Canvas.Top="72" Width="24" Height="24" Visibility="Hidden"/>'
            '<Canvas Canvas.Left="232" Canvas.Top="80" Width="816" Height="528">'
            '<Rectangle x:Name="Yellow_Fill" Fill="#FFFDFF00" Canvas.Left="146" Canvas.Top="154" Width="500" Height="20" '
            'RenderTransformOrigin="0,0.5">'
            '<Rectangle.RenderTransform><TransformGroup><ScaleTransform ScaleX="0"/></TransformGroup></Rectangle.RenderTransform>'
            "</Rectangle></Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG1_Arial" Foreground="White" TextAlignment="Center" '
            'Canvas.Left="430" Canvas.Top="280" Width="100" FontSize="72"/>'
            '<f:FastTextBlock Text="{Binding Speed}" FontFamily="DG1_Arial" Foreground="White" TextAlignment="Right" '
            'Canvas.Left="580" Canvas.Top="290" Width="200" FontSize="64"/>'
        )
        page = fixtures._page(body, resources=sb, max_rpm=9000, use_mph=False)
        panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (2048, 2048))
        self.assertEqual(len(panel.composites), 2)
        self.assertTrue(
            all(c.gear is not None and c.speed is not None and c.tach_range is not None for c in panel.composites)
        )
        atlas._assert_zero_atlas_overlap(self, panel)


class TextGuardCleanupTests(unittest.TestCase):
    def test_text_layout_rejects_near_singular_skew_angles(self):
        f = t_9d._font()
        st = t_9d._state(f)
        for bad_angle in ("89.999", "-89.999", "89.9995", "90", "269.9995"):
            node = t_9d._block("1", f'<SkewTransform AngleX="{bad_angle}"/>')
            self.assertIsNone(canvas._text_layout(node, 0, 0, st, {}, None), bad_angle)
        ok_node = t_9d._block("1", '<SkewTransform AngleX="89.0"/>')
        self.assertIsNotNone(canvas._text_layout(ok_node, 0, 0, st, {}, None))
        overflow_node = t_9d._block("1", '<ScaleTransform ScaleY="1e308"/>')
        self.assertIsNone(canvas._text_layout(overflow_node, 0, 0, st, {}, None))

    def test_speed_geometry_rejects_singular_or_nonfinite_slope(self):
        f = t_9d._font()
        metrics = resources._speed_font_metrics(f)
        self.assertIsNotNone(metrics)
        for bad_m in (
            np.array(((1.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0))),
            np.array(((1.0, math.inf, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))),
            np.array(((1.0, math.nan, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))),
            np.array(((1.0, 1e200, 0.0), (0.0, 1e-200, 0.0), (0.0, 0.0, 1.0))),
            np.array(((1.0, 0.0, 0.0), (0.0, 1e308, 0.0), (0.0, 0.0, 1.0))),
        ):
            block = (f, 30.0, 40.0, 110.0, 32.0, 1.0, bad_m)
            with self.assertRaises(ValueError):
                canvas._speed_geometry(block, metrics)
            self.assertIsNone(canvas._speed_block_box(block))


if __name__ == "__main__":
    unittest.main()
