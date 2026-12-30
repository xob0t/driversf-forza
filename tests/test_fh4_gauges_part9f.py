"""FH4 digital dash Part 9F (Rank 4A + 4B + 4C) adversarial unit tests (#935).

Covers:
1. Rank 4A-1: Animated nested <Canvas> movement bounds (G-accel Vertical->Horizontal and
   Tach slider canvases) with strict fail-closed rejection on crop entry, easing overshoot
   (BackEase / ElasticEase / non-monotonic KeySpline), and unbounded/unknown transforms.
2. Rank 4A-2: Half-plane Left/Right check for sy != 1.0 off-crop unbounded text, with
   strict rejection on horizontal overlap and skew projection into the crop.
3. Rank 4B: Capture-proven Horizon_A (DG1_Arial) auto_height_em = (1799 + 463) / 2048
   while keeping LineHeight and proportional DG4_PF_Ronda_Seven Speed blocked.
4. Rank 4C: Wrap-aware OOB UV sampling modulo (1280, 720) matching g_samplerLinearWrap,
   verifying exact wrapped pixel compositing, fail-closed rejection of any live/animated
   or unsupported op in wrapped strips, and FER_F12 invariance.
"""

from __future__ import annotations

import struct
import unittest
from xml.etree import ElementTree as ET

import numpy as np
from tests import test_fh4_gauges_part8b as t_8b
from tests import test_fh4_gauges_part9a1 as fixtures
from tests import test_fh4_gauges_part9a2 as atlas
from tests import test_fh4_gauges_part9e as t_9e

from dsfforza.convert.cockpit import CockpitFit
from dsfforza.convert.cockpit.visibility import cull_sections
from dsfforza.convert.fh4_gauges import canvas, resources, storyboards

_GROUP = "(UIElement.RenderTransform).(TransformGroup.Children)"
_TX = _GROUP + "[3].(TranslateTransform.X)"
_TY = _GROUP + "[3].(TranslateTransform.Y)"
_ROT = _GROUP + "[2].(RotateTransform.Angle)"
_SKEW_X = _GROUP + "[1].(SkewTransform.AngleX)"


def _font_with_metrics(family: str, ascent_i: int, descent_i: int, units: int, *, ascent_f: float | None = None):
    header, page = t_8b._pack_vfont(
        family, t_8b._horizon_a_glyphs(), ascent=ascent_f if ascent_f is not None else ascent_i / units
    )
    buf = bytearray(header)
    struct.pack_into("<iii", buf, 152, ascent_i, descent_i, 94)
    struct.pack_into("<i", buf, 188, units)
    return resources.read_vfont(bytes(buf), page)


class AnimatedNestedCanvasTests(unittest.TestCase):
    def setUp(self):
        ha = _font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}
        self.marker = np.full((22, 22, 4), (255, 64, 64, 255), dtype=np.uint8)

    def _gaccel_page(self, *, v_kfs: str, h_kfs: str, extra_v_attrs: str = "", extra_child: str = "", bg: str = ""):
        sb = (
            '<Storyboard x:Key="GAccelY">'
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Vertical" Storyboard.TargetProperty="{_TY}">'
            f"{v_kfs}</DoubleAnimationUsingKeyFrames></Storyboard>"
            '<Storyboard x:Key="GAccelX">'
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Horizontal" Storyboard.TargetProperty="{_TX}">'
            f"{h_kfs}</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        body = (
            '<f:StoryboardController SeekPct="{Binding GAccelY}" Target="{StaticResource GAccelY}"/>'
            '<f:StoryboardController SeekPct="{Binding GAccelX}" Target="{StaticResource GAccelX}"/>'
            '<Canvas Canvas.Left="100" Canvas.Top="250">'
            f'<Canvas x:Name="Vertical" Canvas.Left="0" Canvas.Top="0" Width="22" Height="22" '
            f'RenderTransformOrigin="0.5,0.5" {bg} {extra_v_attrs}>'
            "<Canvas.RenderTransform><TransformGroup>"
            "<ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/>"
            "</TransformGroup></Canvas.RenderTransform>"
            '<Canvas x:Name="Horizontal" Canvas.Left="0" Canvas.Top="0" Width="22" Height="22" RenderTransformOrigin="0.5,0.5">'
            "<Canvas.RenderTransform><TransformGroup>"
            "<ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/>"
            "</TransformGroup></Canvas.RenderTransform>"
            '<Image x:Name="Marker" Canvas.Left="0" Canvas.Top="0" Width="22" Height="22" '
            'Source="game:/media/cars/TEST/UI/marker.png" Stretch="Fill"/>'
            f"{extra_child}"
            "</Canvas></Canvas></Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="500" Canvas.Top="300" Width="80" FontSize="56"/>'
        )
        return fixtures._page(body, resources=sb)

    def test_nested_animated_canvas_strictly_off_crop_accepted(self):
        # Swept envelope: x in [100, 100 + 22 + 123] = [100, 245], y in [250 - 121, 250 + 22] = [129, 272].
        # Island starts at x = 480 -> strictly disjoint.
        _, sub, uv, ix = t_9e._island_mesh(480.0, 280.0, 600.0, 400.0)
        page = self._gaccel_page(
            v_kfs='<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="-121"/>',
            h_kfs='<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="123"/>',
        )
        panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"marker": self.marker})
        self.assertIsNotNone(panel)
        self.assertEqual(panel.gear.font, "Horizon_A")
        atlas._assert_zero_atlas_overlap(self, panel)

    def test_nested_animated_canvas_entering_crop_rejected(self):
        # Horizontal tx reaches +370 -> max x = 100 + 22 + 370 = 492 > 480 (enters crop!).
        # Vertical ty reaches +50 -> max y = 250 + 22 + 50 = 322 > 280 (overlaps Y too!).
        _, sub, uv, ix = t_9e._island_mesh(480.0, 280.0, 600.0, 400.0)
        page = self._gaccel_page(
            v_kfs='<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="50"/>',
            h_kfs='<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="370"/>',
        )
        self.assertIsNone(fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"marker": self.marker}))

    def test_animated_canvas_in_tach_path_off_crop_accepted_and_on_crop_rejected(self):
        # Mirrors KTM_Xbow_13: animated Tach_Slider_Body <Canvas> off-crop from RPM shift LED.
        _, sub, uv, ix = t_9e._island_mesh(400.0, 300.0, 480.0, 360.0)

        def make_page(tx_end: float, ty_top: float):
            sb = (
                '<Storyboard x:Key="Tach">'
                f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Tach_Slider_Body" Storyboard.TargetProperty="{_TX}">'
                f'<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="{tx_end}"/>'
                "</DoubleAnimationUsingKeyFrames>"
                f"{t_9e._vis_track('ShiftLed')}"
                "</Storyboard>"
            )
            body = (
                '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
                f'<Canvas x:Name="Tach_Slider_Body" Canvas.Left="100" Canvas.Top="{ty_top}" Width="300" Height="80" RenderTransformOrigin="0.5,0.5">'
                "<Canvas.RenderTransform><TransformGroup>"
                "<ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/>"
                "</TransformGroup></Canvas.RenderTransform>"
                '<Rectangle Fill="#FFFB642B" Canvas.Left="0" Canvas.Top="0" Width="250" Height="80"/>'
                "</Canvas>"
                '<Rectangle x:Name="ShiftLed" Fill="#FFFF0000" Canvas.Left="420" Canvas.Top="320" Width="24" Height="24" Visibility="Hidden"/>'
            )
            return fixtures._page(body, resources=sb, max_rpm=8000)

        # Off-crop (y in [60, 140], strictly above y=300).
        panel = fixtures._find(make_page(500.0, 60.0), sub, uv, ix, fonts={})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        atlas._assert_zero_atlas_overlap(self, panel)

        # Enters crop (y in [260, 340], x in [100, 850]).
        self.assertIsNone(fixtures._find(make_page(500.0, 260.0), sub, uv, ix, fonts={}))

    def test_easing_overshoot_and_non_monotonic_spline_rejected(self):
        _, sub, uv, ix = t_9e._island_mesh(480.0, 280.0, 600.0, 400.0)
        v_ok = '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="-100"/>'
        overshoot_cases = (
            # BackEase child on EasingDoubleKeyFrame
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="100">'
            "<EasingDoubleKeyFrame.EasingFunction><BackEase/></EasingDoubleKeyFrame.EasingFunction>"
            "</EasingDoubleKeyFrame>",
            # ElasticEase child on EasingDoubleKeyFrame
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="100">'
            "<EasingDoubleKeyFrame.EasingFunction><ElasticEase/></EasingDoubleKeyFrame.EasingFunction>"
            "</EasingDoubleKeyFrame>",
            # EasingFunction attribute reference
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="100" EasingFunction="{StaticResource BackEase}"/>',
            # Non-monotonic SplineDoubleKeyFrame (overshoots above 1.0 / below 0.0)
            '<SplineDoubleKeyFrame KeyTime="0" Value="0"/>'
            '<SplineDoubleKeyFrame KeyTime="0:0:1" Value="100" KeySpline="0.5,-0.5 0.5,1.5"/>',
            # SplineDoubleKeyFrame even without KeySpline attribute
            '<SplineDoubleKeyFrame KeyTime="0" Value="0"/><SplineDoubleKeyFrame KeyTime="0:0:1" Value="100"/>',
        )
        for idx, h_kfs in enumerate(overshoot_cases):
            with self.subTest(case=idx):
                page = self._gaccel_page(v_kfs=v_ok, h_kfs=h_kfs)
                self.assertIsNone(fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"marker": self.marker}))

        # DoubleAnimation with ElasticEase child or attribute must also fail closed.
        for anim_xml in (
            f'<DoubleAnimation Storyboard.TargetName="Horizontal" Storyboard.TargetProperty="{_TX}" '
            'From="0" To="100" EasingFunction="{StaticResource ElasticEase}"/>',
            f'<DoubleAnimation Storyboard.TargetName="Horizontal" Storyboard.TargetProperty="{_TX}" From="0" To="100">'
            "<DoubleAnimation.EasingFunction><ElasticEase/></DoubleAnimation.EasingFunction></DoubleAnimation>",
            f'<DoubleAnimation Storyboard.TargetName="Horizontal" Storyboard.TargetProperty="{_TX}" '
            'From="0" To="100" IsAdditive="True"/>',
        ):
            with self.subTest(anim=anim_xml):
                sb = f'<Storyboard x:Key="GAccelX">{anim_xml}</Storyboard>'
                body = (
                    '<f:StoryboardController SeekPct="{Binding GAccelX}" Target="{StaticResource GAccelX}"/>'
                    '<Canvas x:Name="Horizontal" Canvas.Left="100" Canvas.Top="250" Width="22" Height="22">'
                    "<Canvas.RenderTransform><TransformGroup>"
                    "<ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/>"
                    "</TransformGroup></Canvas.RenderTransform>"
                    '<Rectangle Fill="Red" Width="22" Height="22"/></Canvas>'
                    '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
                    'TextAlignment="Center" Canvas.Left="500" Canvas.Top="300" Width="80" FontSize="56"/>'
                )
                self.assertIsNone(fixtures._find(fixtures._page(body, resources=sb), sub, uv, ix, fonts=self.fonts))

    def test_unbounded_or_unknown_transform_and_children_rejected(self):
        _, sub, uv, ix = t_9e._island_mesh(480.0, 280.0, 600.0, 400.0)
        v_ok = '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="-50"/>'
        h_ok = '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="50"/>'

        # 1. Animated SkewTransform.AngleX on Canvas -> unknown geom anim ("other") -> rejected.
        sb_skew = (
            '<Storyboard x:Key="Skew">'
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Mover" Storyboard.TargetProperty="{_SKEW_X}">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="20"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        body_skew = (
            '<f:StoryboardController SeekPct="{Binding GAccelX}" Target="{StaticResource Skew}"/>'
            '<Canvas x:Name="Mover" Canvas.Left="100" Canvas.Top="100" Width="20" Height="20">'
            "<Canvas.RenderTransform><TransformGroup>"
            "<ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/>"
            "</TransformGroup></Canvas.RenderTransform>"
            '<Rectangle Fill="Red" Width="20" Height="20"/></Canvas>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="500" Canvas.Top="300" Width="80" FontSize="56"/>'
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_skew, resources=sb_skew), sub, uv, ix, fonts=self.fonts))

        # 2. Animated Canvas with omitted Width/Height + RenderTransformOrigin="0.5,0.5" + RotateTransform -> rejected.
        sb_rot = (
            '<Storyboard x:Key="Rot">'
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Mover" Storyboard.TargetProperty="{_ROT}">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="90"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        body_rot = (
            '<f:StoryboardController SeekPct="{Binding GAccelX}" Target="{StaticResource Rot}"/>'
            '<Canvas x:Name="Mover" Canvas.Left="100" Canvas.Top="100" RenderTransformOrigin="0.5,0.5">'
            "<Canvas.RenderTransform><TransformGroup>"
            "<ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/>"
            "</TransformGroup></Canvas.RenderTransform>"
            '<Rectangle Fill="Red" Width="20" Height="20"/></Canvas>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="500" Canvas.Top="300" Width="80" FontSize="56"/>'
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_rot, resources=sb_rot), sub, uv, ix, fonts=self.fonts))

        # 3. Unbounded child inside animated nested Canvas (unknown binding or unstretched Path) -> rejected.
        for bad_child in (
            '<f:FastTextBlock Text="{Binding UnknownReading}" FontFamily="Horizon_A" Foreground="White" '
            'Canvas.Left="0" Canvas.Top="0" Width="40" FontSize="20"/>',
            '<Path Data="M0,0 L10,10" Fill="White" Width="10" Height="10"/>',
        ):
            with self.subTest(child=bad_child):
                page = self._gaccel_page(v_kfs=v_ok, h_kfs=h_ok, extra_child=bad_child)
                self.assertIsNone(fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"marker": self.marker}))

        # 4. ClipToBounds="True" on animated Canvas -> rejected.
        page_clip = self._gaccel_page(v_kfs=v_ok, h_kfs=h_ok, extra_v_attrs='ClipToBounds="True"')
        self.assertIsNone(fixtures._find(page_clip, sub, uv, ix, fonts=self.fonts, images={"marker": self.marker}))

    def test_animated_canvas_auto_height_text_bounds_and_line_height_rejected(self):
        # 1. Auto-height FastTextBlock (DG4 has auto_height_em=None) with sy != 1.0 / skew_x != 0
        # inside an animated <Canvas> must floor h_max at sz * _DG_MAX_BOT_EM so its swept
        # envelope cannot under-bound vertical pivot shift or horizontal skew shear into the crop.
        dg4 = _font_with_metrics("DG4_PF_Ronda_Seven", 1375, 253, 1000, ascent_f=1.375)
        fonts = {**self.fonts, "DG4_PF_Ronda_Seven": dg4}
        _, sub, uv, ix = t_9e._island_mesh(480.0, 280.0, 600.0, 400.0)
        # Child text at Canvas.Left=100 + tx=250 -> left=350, w=80 (bx1=430), sz=40, sy=1.5, AngleX=45.
        # Floor h_max = 1.63 * 40 = 65.2 -> vert_extent = 1.5 * 65.2 = 97.8 -> skew shear pushes x1 > 520 > 480!
        sb = (
            '<Storyboard x:Key="Move">'
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Mover" Storyboard.TargetProperty="{_TX}">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="250"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        text_skew = (
            '<f:FastTextBlock Text="1" FontFamily="DG4_PF_Ronda_Seven" Foreground="White" '
            'TextAlignment="Right" RenderTransformOrigin="0.5,0.5" '
            'Canvas.Left="0" Canvas.Top="0" Width="80" FontSize="40">'
            "<f:FastTextBlock.RenderTransform><TransformGroup>"
            '<ScaleTransform ScaleX="1" ScaleY="1.5"/><SkewTransform AngleX="45"/>'
            "</TransformGroup></f:FastTextBlock.RenderTransform></f:FastTextBlock>"
        )
        body_skew = (
            '<f:StoryboardController SeekPct="{Binding GAccelX}" Target="{StaticResource Move}"/>'
            '<Canvas x:Name="Mover" Canvas.Left="100" Canvas.Top="300" Width="80" Height="40">'
            "<Canvas.RenderTransform><TransformGroup>"
            "<ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/>"
            "</TransformGroup></Canvas.RenderTransform>"
            f"{text_skew}</Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="500" Canvas.Top="300" Width="80" FontSize="56"/>'
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_skew, resources=sb), sub, uv, ix, fonts=fonts))

        # 2. Off-crop FastTextBlock with LineHeight and sy != 1.0 or skew_x != 0 must fail closed
        # in both _text_node_outside_crop and _text_node_bounds (even when placed far from crop).
        st = canvas._make_eval_state(
            (480, 280, 600, 400),
            (480, 280, 600, 400),
            1.0,
            fonts,
            fonts,
            storyboards._page_context(ET.Element("Page")),
            None,
        )
        for tf in (
            '<ScaleTransform ScaleX="1" ScaleY="1.2"/>',
            '<SkewTransform AngleX="15"/>',
        ):
            with self.subTest(tf=tf):
                node = ET.fromstring(
                    '<f:FastTextBlock xmlns:f="clr-namespace:ForzaUI" '
                    'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
                    'Text="1" FontFamily="Horizon_A" Foreground="White" TextAlignment="Right" '
                    'RenderTransformOrigin="0.5,0.5" Canvas.Left="10" Canvas.Top="10" Width="60" '
                    'FontSize="32" LineHeight="24">'
                    f"<f:FastTextBlock.RenderTransform><TransformGroup>{tf}</TransformGroup>"
                    "</f:FastTextBlock.RenderTransform></f:FastTextBlock>"
                )
                self.assertIsNone(canvas._text_node_bounds(node, 0.0, 0.0, st))
                self.assertFalse(canvas._text_node_outside_crop(node, 0.0, 0.0, st))


class ScaleYOffCropTextHalfPlaneTests(unittest.TestCase):
    def setUp(self):
        self.dg2 = _font_with_metrics("DG2_LCD", 851, 51, 1000)
        self.fonts = {"DG2_LCD": self.dg2}

    def _state(self, box_n: tuple[int, int, int, int]):
        return canvas._make_eval_state(
            box_n, box_n, 1.0, self.fonts, self.fonts, storyboards._page_context(ET.Element("Page")), None
        )

    def _text_node(
        self, *, text: str, left: float, top: float, w: float, sz: float, align: str, sy: float, skew_x: float = 0.0
    ):
        node = ET.Element(
            resources._LOCAL + "FastTextBlock",
            {
                "FontFamily": "DG2_LCD",
                "Foreground": "White",
                "Text": text,
                "Canvas.Left": str(left),
                "Canvas.Top": str(top),
                "Width": str(w),
                "FontSize": str(sz),
                "TextAlignment": align,
                "RenderTransformOrigin": "0.5,0.5",
            },
        )
        rt = ET.SubElement(node, resources._LOCAL + "FastTextBlock.RenderTransform")
        tg = ET.SubElement(rt, resources._UI + "TransformGroup")
        ET.SubElement(tg, resources._UI + "ScaleTransform", {"ScaleX": "1", "ScaleY": str(sy)})
        if skew_x != 0.0:
            ET.SubElement(tg, resources._UI + "SkewTransform", {"AngleX": str(skew_x)})
        return node

    def test_sy_unbounded_text_strictly_left_or_right_of_crop_accepted(self):
        # Mirrors VW_34_BeetleGRC_17 / min_xraidcountryman_13: Right-aligned unbounded LapTime
        # with sy=1.1 at Left=738.3, Width=210 (bx1=948.3) strictly left of crop x0=1036.
        st = self._state((1036, 100, 1200, 260))
        node_r = self._text_node(
            text="{Binding LastLapTime}", left=738.3, top=140.0, w=210.0, sz=32.0, align="Right", sy=1.1
        )
        self.assertTrue(canvas._text_node_outside_crop(node_r, 0.0, 0.0, st))

        # Symmetric: Left-aligned unbounded CurLapTime with sy=0.8 strictly right of crop x1=400.
        st_l = self._state((200, 100, 400, 260))
        node_l = self._text_node(
            text="{Binding CurLapTime}", left=430.0, top=140.0, w=200.0, sz=32.0, align="Left", sy=0.8
        )
        self.assertTrue(canvas._text_node_outside_crop(node_l, 0.0, 0.0, st_l))

    def test_sy_unbounded_text_overlapping_or_skew_projecting_into_crop_rejected(self):
        st = self._state((1000, 100, 1200, 260))
        # Horizontally overlapping: Right-aligned bx1 = 995, pad_x = 0.5 * 32 = 16 -> 1011 > 1000 -> rejected!
        node_ov = self._text_node(
            text="{Binding UnknownReading}", left=795.0, top=140.0, w=200.0, sz=32.0, align="Right", sy=1.1
        )
        self.assertFalse(canvas._text_node_outside_crop(node_ov, 0.0, 0.0, st))

        # Center-aligned unbounded text cannot use half-plane exclusion -> rejected!
        node_c = self._text_node(
            text="{Binding UnknownReading}", left=700.0, top=140.0, w=200.0, sz=32.0, align="Center", sy=1.1
        )
        self.assertFalse(canvas._text_node_outside_crop(node_c, 0.0, 0.0, st))

        # Skewed sy=1.5 text: without skew bx1 + overhang = 950 + 16 = 966 <= 1000 (would pass),
        # but AngleX=45 adds tan(45) * 1.5 * (1.63 * 32) = 78.24 px shear -> 1044.24 > 1000 -> rejected!
        node_skew = self._text_node(
            text="{Binding UnknownReading}", left=750.0, top=140.0, w=200.0, sz=32.0, align="Right", sy=1.5, skew_x=45.0
        )
        self.assertFalse(canvas._text_node_outside_crop(node_skew, 0.0, 0.0, st))

        # Moving the same skewed text far enough left (bx1 = 880 -> 880 + 16 + 78.24 = 974.24 <= 1000) passes!
        node_skew_far = self._text_node(
            text="{Binding UnknownReading}", left=680.0, top=140.0, w=200.0, sz=32.0, align="Right", sy=1.5, skew_x=45.0
        )
        self.assertTrue(canvas._text_node_outside_crop(node_skew_far, 0.0, 0.0, st))


class HorizonAAutoHeightTests(unittest.TestCase):
    def test_horizon_a_auto_height_admitted_and_line_height_still_rejected(self):
        ha = _font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.assertAlmostEqual(ha.auto_height_em, (1799 + 463) / 2048.0, places=12)

        # Render Horizon_A {Binding Gear} with sy=0.9 and omitted Height (MAS_LevanteS_17 / AUD_RS6_09 pattern).
        _, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 620.0, 400.0)
        body = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG1_Arial" Foreground="White" '
            'TextAlignment="Center" RenderTransformOrigin="0.5,0.5" '
            'Canvas.Left="520" Canvas.Top="300" Width="80" FontSize="58.667">'
            "<f:FastTextBlock.RenderTransform><TransformGroup>"
            '<ScaleTransform ScaleX="1" ScaleY="0.9"/>'
            "</TransformGroup></f:FastTextBlock.RenderTransform></f:FastTextBlock>"
        )
        fonts = {"Horizon_A": ha, "DG1_Arial": ha}
        panel = fixtures._find(fixtures._page(body), sub, uv, ix, fonts=fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(panel.gear.font, "Horizon_A")
        atlas._assert_zero_atlas_overlap(self, panel)

        # LineHeight override must STILL be rejected (even with explicit Height).
        body_lh = body.replace('FontSize="58.667"', 'FontSize="58.667" Height="64" LineHeight="40"')
        self.assertIsNone(fixtures._find(fixtures._page(body_lh), sub, uv, ix, fonts=fonts))


class WrapAwareOOBTests(unittest.TestCase):
    def setUp(self):
        ha = _font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}

    def test_oob_wraps_static_strip_modulo_page_not_clamp(self):
        # Island spans x in [-60, 400], y in [200, 420] -> wraps x in [-60, 0) to [1220, 1280) (k=(-1, 0)).
        # Put a green static Rectangle at x=[1220, 1280], y=[200, 420] and a blue static Rectangle at x=[0, 20]
        # so CLAMP would copy blue while true WRAP (g_samplerLinearWrap) copies green!
        _, sub, uv, ix = t_9e._island_mesh(-60.0, 200.0, 400.0, 420.0)
        body = (
            '<Rectangle Fill="#FF0000FF" Canvas.Left="0" Canvas.Top="200" Width="20" Height="220"/>'
            '<Rectangle Fill="#FF00C800" Canvas.Left="1220" Canvas.Top="200" Width="60" Height="220"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="120" Canvas.Top="260" Width="80" FontSize="56"/>'
        )
        page = fixtures._page(body)
        panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(len(panel.composites), 1)
        comp = panel.composites[0]
        self.assertIsNotNone(comp.gear)
        atlas._assert_zero_atlas_overlap(self, panel)

        # Verify wrapped negative-X pixel x=-30 (index -30 - comp_ox) is GREEN (0, 200, 0), NOT blue!
        # And primary pixel x=+10 (index 10 - comp_ox) is BLUE (0, 0, 255).
        px_wrap = comp.comp_pixels[int(300 * comp.comp_scale) - comp.comp_oy, int(-30 * comp.comp_scale) - comp.comp_ox]
        px_prim = comp.comp_pixels[int(300 * comp.comp_scale) - comp.comp_oy, int(10 * comp.comp_scale) - comp.comp_ox]
        np.testing.assert_array_equal(px_wrap, np.array([0, 200, 0], dtype=np.uint8))
        np.testing.assert_array_equal(px_prim, np.array([0, 0, 255], dtype=np.uint8))

    def test_oob_tach_composite_with_static_wrapped_bottom_binds_3d(self):
        # Mirrors FER_812Superfast_18: y in [532, 724] with tach LED + gear in primary [532, 720)
        # and static red strip at y in [0, 8] wrapped to y in [720, 728).
        sec, sub, uv, ix = t_9e._island_mesh(10.0, 532.0, 600.0, 724.0)
        sb = f'<Storyboard x:Key="Tach">{t_9e._vis_track("Led")}</Storyboard>'
        body = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle Fill="#FFAA2211" Canvas.Left="0" Canvas.Top="0" Width="1280" Height="8"/>'
            '<Rectangle x:Name="Led" Fill="#FFBCDFFE" Canvas.Left="150" Canvas.Top="580" Width="34" Height="40" Visibility="Hidden"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="30" Canvas.Top="564" Width="72" FontSize="56"/>'
        )
        page = fixtures._page(body, resources=sb, max_rpm=9000, use_mph=False)
        panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (2048, 2048))
        self.assertEqual(len(panel.composites), 1)
        comp = panel.composites[0]
        self.assertIsNotNone(comp.tach_range)
        self.assertIsNotNone(comp.gear)
        # Wrapped row y=722 must carry the wrapped top-strip colour (170, 34, 17).
        np.testing.assert_array_equal(
            comp.comp_pixels[722 - comp.comp_oy, 200 - comp.comp_ox], np.array([170, 34, 17], dtype=np.uint8)
        )
        atlas._assert_zero_atlas_overlap(self, panel)

        fit = CockpitFit(None, {}, (0.0, 0.0, 1.5), (), "", {}, {}, {})
        bound = panel.bind(fit, cull_sections([sec], {(0, 0): {0, 1}}))
        self.assertIsNotNone(bound.digital_plan)
        self.assertGreater(bound.digital, 0)

    def test_oob_live_or_unsupported_op_in_wrapped_strip_rejected(self):
        # Island spans x in [-60, 400], y in [200, 420] -> wraps [-60, 0) to [1220, 1280).
        _, sub, uv, ix = t_9e._island_mesh(-60.0, 200.0, 400.0, 420.0)
        base_gear = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="120" Canvas.Top="260" Width="80" FontSize="56"/>'
        )
        # 1. Live tach LED inside wrapped strip x=[1230, 1260], y=[260, 300] -> rejected!
        sb_tach = f'<Storyboard x:Key="Tach">{t_9e._vis_track("WrapLed")}</Storyboard>'
        body_tach = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle x:Name="WrapLed" Fill="#FFFF0000" Canvas.Left="1230" Canvas.Top="260" Width="30" Height="40" Visibility="Hidden"/>'
            + base_gear
        )
        self.assertIsNone(
            fixtures._find(fixtures._page(body_tach, resources=sb_tach, max_rpm=9000), sub, uv, ix, fonts=self.fonts)
        )

        # 2. Live {Binding Speed} inside wrapped strip -> rejected!
        body_speed = (
            '<f:FastTextBlock Text="{Binding Speed}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Right" Canvas.Left="1220" Canvas.Top="260" Width="56" FontSize="32"/>' + base_gear
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_speed, use_mph=False), sub, uv, ix, fonts=self.fonts))

        # 3. Live {Binding Gear} inside wrapped strip -> rejected!
        body_gear2 = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="1225" Canvas.Top="260" Width="50" FontSize="32"/>' + base_gear
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_gear2), sub, uv, ix, fonts=self.fonts))

        # 4. Unsupported element (non-empty Path) in wrapped strip -> rejected!
        body_path = (
            '<Path Data="M0,0 L40,40" Fill="White" Canvas.Left="1230" Canvas.Top="260" Width="40" Height="40"/>'
            + base_gear
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_path), sub, uv, ix, fonts=self.fonts))

        # 5. Live AnalogGear changing pixels inside wrapped strip -> rejected!
        body_ag = (
            '<f:StoryboardController SeekPct="{Binding AnalogGear}" Target="{StaticResource GearA}"/>'
            '<Rectangle x:Name="PrimAG" Fill="White" Canvas.Left="140" Canvas.Top="260" Width="30" Height="30"/>'
            '<Rectangle x:Name="WrapAG" Fill="Red" Canvas.Left="1230" Canvas.Top="260" Width="30" Height="30" Visibility="Hidden"/>'
        )
        sb_ag = f'<Storyboard x:Key="GearA">{t_9e._vis_track("PrimAG", "0:0:0.5")}{t_9e._vis_track("WrapAG", "0:0:0.5")}</Storyboard>'
        self.assertIsNone(
            fixtures._find(
                fixtures._page(body_ag, resources=sb_ag, min_gear=-1, max_gear=6), sub, uv, ix, fonts=self.fonts
            )
        )

        # 6. Live rotating AnalogSpeed needle inside wrapped strip -> rejected!
        needle_img = np.full((12, 40, 4), (255, 255, 255, 255), dtype=np.uint8)
        sb_needle = (
            '<Storyboard x:Key="Speedo Analog">'
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="WrapNeedle" Storyboard.TargetProperty="{_ROT}">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="240"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        body_needle = (
            '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource Speedo Analog}"/>'
            '<Image x:Name="WrapNeedle" Canvas.Left="1230" Canvas.Top="260" Width="12" Height="40" '
            'RenderTransformOrigin="0.5,0.5" Source="game:/media/cars/TEST/UI/needle.png" Stretch="Fill">'
            "<Image.RenderTransform><TransformGroup>"
            "<ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/>"
            "</TransformGroup></Image.RenderTransform></Image>" + base_gear
        )
        self.assertIsNone(
            fixtures._find(
                fixtures._page(body_needle, resources=sb_needle, max_speed=80.0),
                sub,
                uv,
                ix,
                fonts=self.fonts,
                images={"needle": needle_img},
            )
        )

    def test_fer_f12_inert_oob_wings_stay_invariant(self):
        # Mirrors FER_F12_13: one in-bounds live gear island + one inert OOB wing (0 live ops).
        # The inert OOB wing must remain unclaimed so existing panels stay byte-identical.
        xy_base = np.array(
            [[520.0, 300.0], [640.0, 300.0], [640.0, 420.0], [520.0, 420.0]],
            dtype=float,
        )
        ix_base = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _, sub_base, uv_base, _ = fixtures._make_section(xy_base, ix_base)
        xy_both = np.vstack(
            (xy_base, np.array([[948.0, 8.0], [1296.0, 8.0], [1296.0, 128.0], [948.0, 128.0]], dtype=float))
        )
        ix_both = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        _, sub_both, uv_both, _ = fixtures._make_section(xy_both, ix_both)
        body = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="540" Canvas.Top="320" Width="80" FontSize="56"/>'
        )
        page = fixtures._page(body)
        panel_base = fixtures._find(page, sub_base, uv_base, ix_base, fonts=self.fonts)
        panel_both = fixtures._find(page, sub_both, uv_both, ix_both, fonts=self.fonts)
        self.assertIsNotNone(panel_base)
        self.assertIsNotNone(panel_both)
        self.assertEqual((panel_both.atlas_w, panel_both.atlas_h), (panel_base.atlas_w, panel_base.atlas_h))
        self.assertEqual(len(panel_both.gears), len(panel_base.gears))
        self.assertEqual(len(panel_both.composites), 0)
        for tb, tw in zip(panel_base.gears[0].tiles, panel_both.gears[0].tiles, strict=True):
            np.testing.assert_array_equal(tb, tw)
        atlas._assert_zero_atlas_overlap(self, panel_both)

    def test_oob_needle_swept_disk_crossing_page_boundary_rejected(self):
        # OOB island spans x in [-60, 400], y in [200, 420].
        # A live AnalogSpeed needle pivoted at (20, 300) with swept radius ~50 crosses x = 0
        # into the wrapped strip [-40, 0), where a post-needle static Rectangle wraps from [1240, 1280).
        # Because the swept disk + 1/scale margin leaves [0, 1280] x [0, 720], it must fail closed!
        _, sub, uv, ix = t_9e._island_mesh(-60.0, 200.0, 400.0, 420.0)
        needle_img = np.full((100, 12, 4), (255, 255, 255, 255), dtype=np.uint8)
        sb = (
            '<Storyboard x:Key="Speedo Analog">'
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Speedo_Needle" Storyboard.TargetProperty="{_ROT}">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="240"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        # Pivot at (20, 300): Canvas.Left=14, Canvas.Top=250, Width=12, Height=100, rto=(0.5, 0.5) => r ~ 50.36.
        # Post-needle static rectangle at x=[1240, 1280] wraps into x=[-40, 0) inside the needle's swept disk.
        body = (
            '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource Speedo Analog}"/>'
            '<Image x:Name="Speedo_Needle" Canvas.Left="14" Canvas.Top="250" Width="12" Height="100" '
            'RenderTransformOrigin="0.5,0.5" Source="game:/media/cars/TEST/UI/needle.png" Stretch="Fill">'
            "<Image.RenderTransform><TransformGroup>"
            "<ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/>"
            "</TransformGroup></Image.RenderTransform></Image>"
            '<Rectangle Fill="#FF333333" Canvas.Left="1240" Canvas.Top="240" Width="40" Height="120"/>'
        )
        page = fixtures._page(body, resources=sb, max_speed=80.0)
        self.assertIsNone(fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"needle": needle_img}))

        # Control: moving the same needle inward to pivot (100, 300) keeps swept disk strictly in [0, 1280] -> accepted.
        body_ok = body.replace('Canvas.Left="14"', 'Canvas.Left="94"')
        panel_ok = fixtures._find(
            fixtures._page(body_ok, resources=sb, max_speed=80.0),
            sub,
            uv,
            ix,
            fonts=self.fonts,
            images={"needle": needle_img},
        )
        self.assertIsNotNone(panel_ok)
        self.assertIsNotNone(panel_ok.speed_needle)
        atlas._assert_zero_atlas_overlap(self, panel_ok)


if __name__ == "__main__":
    unittest.main()
