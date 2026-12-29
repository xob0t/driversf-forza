"""FH4 digital dash Part 9C (Next-Wave Rank 1) unit tests (#935).

Covers the four zero-fit, zero-HLSL WPF/XAML features:
1. Un-targeted Visibility="Hidden"/"Collapsed" <Canvas> subtree skip (with targeted non-skip guard).
2. Confirmed-static inset Rectangle.Stroke (exact pixel bounds, Fill+Stroke, Stroke-only, opacity, t=0).
3. Static Canvas.RenderTransform (nested composition, RenderTransformOrigin, all 6 WPF transforms).
4. Static rotated / affine <Image> (rotation, skew, reflection, MatrixTransform, post-needle guard).
"""

from __future__ import annotations

import unittest
from xml.etree import ElementTree as ET

import numpy as np
from tests import test_fh4_gauges_part8b as t_8b
from tests import test_fh4_gauges_part9a1 as fixtures
from tests import test_fh4_gauges_part9a2 as atlas

from dsfforza.convert.fh4_gauges.resources import _composite_dx11_affine_image, _composite_dx11_stroked_rect


def _test_fonts():
    ha = t_8b._horizon_a_font()
    return {"Horizon_A": ha, "DG1_Arial": ha}


def _gear_island_mesh(x0=200.0, y0=120.0, x1=260.0, y1=180.0):
    xy = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=float)
    ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
    sec, sub, uv, _ = fixtures._make_section(xy, ix)
    return sec, sub, uv, ix


def _tach_led_track(target: str, prop: str = "(UIElement.Visibility)") -> str:
    if "Visibility" in prop:
        return (
            f'<ObjectAnimationUsingKeyFrames Storyboard.TargetName="{target}" Storyboard.TargetProperty="{prop}">'
            '<DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>'
            '<DiscreteObjectKeyFrame KeyTime="0:0:0.5" Value="{x:Static Visibility.Visible}"/>'
            "</ObjectAnimationUsingKeyFrames>"
        )
    return (
        f'<DoubleAnimationUsingKeyFrames Storyboard.TargetName="{target}" Storyboard.TargetProperty="{prop}">'
        '<LinearDoubleKeyFrame KeyTime="0" Value="0"/>'
        '<LinearDoubleKeyFrame KeyTime="0:0:0.5" Value="1"/>'
        "</DoubleAnimationUsingKeyFrames>"
    )


class HiddenCanvasSkipTests(unittest.TestCase):
    def setUp(self):
        self.fonts = _test_fonts()

    def test_untargeted_hidden_and_collapsed_canvas_skips_entire_subtree_even_with_visible_children(self):
        _sec, sub, uv, ix = _gear_island_mesh()
        for vis in ("Hidden", "Collapsed"):
            # Child inside hidden Canvas has explicit Visibility="Visible" and even a storyboard target:
            # in WPF, hiding an ancestor Canvas hides its entire subtree unconditionally.
            body = (
                '<Rectangle Fill="#FF102030" Canvas.Left="190" Canvas.Top="110" Width="80" Height="80"/>'
                f'<Canvas x:Name="DebugOverlay" Canvas.Left="190" Canvas.Top="110" Width="80" Height="80" Visibility="{vis}">'
                '<Rectangle x:Name="ChildRed" Fill="#FFFF0000" Visibility="Visible" Canvas.Left="0" Canvas.Top="0" Width="80" Height="80"/>'
                '<Path Data="M0,0 C10,20 30,40 50,60" Fill="#FF00FF00" Width="50" Height="60"/>'
                "</Canvas>"
                '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
                'TextAlignment="Center" Canvas.Left="205" Canvas.Top="130" Width="50" FontSize="36"/>'
            )
            res = f'<Storyboard x:Key="ChildSb">{_tach_led_track("ChildRed", "(UIElement.Opacity)")}</Storyboard>'
            page = fixtures._page(body, resources=res)
            panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts)
            self.assertIsNotNone(panel, vis)
            self.assertEqual(len(panel.gears), 1)
            # Red child inside the hidden Canvas must never paint over the dark blue backing.
            self.assertEqual(tuple(panel.gears[0].tiles[0][0, 0]), (0x10, 0x20, 0x30))

    def test_untargeted_hidden_canvas_skipped_on_tach_island(self):
        _sec, sub, uv, ix = _gear_island_mesh(500.0, 100.0, 560.0, 160.0)
        body = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource TachSb}"/>'
            '<Rectangle x:Name="Led" Fill="#FF20FF40" Canvas.Left="510" Canvas.Top="110" Width="40" Height="40" Visibility="Hidden"/>'
            '<Canvas x:Name="FLASHING" Canvas.Left="500" Canvas.Top="100" Width="60" Height="60" Visibility="Hidden">'
            '<Rectangle Fill="#FFFF0000" Canvas.Left="0" Canvas.Top="0" Width="60" Height="60"/>'
            "</Canvas>"
        )
        res = f'<Storyboard x:Key="TachSb">{_tach_led_track("Led")}</Storyboard>'
        page = fixtures._page(body, resources=res, max_rpm=8000)
        panel = fixtures._find(page, sub, uv, ix, fonts={})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.tach.layers), 1)
        atlas._assert_zero_atlas_overlap(self, panel)

    def test_targeted_hidden_canvas_is_not_skipped(self):
        _sec, sub, uv, ix = _gear_island_mesh()
        body = (
            '<Rectangle Fill="#FF102030" Canvas.Left="190" Canvas.Top="110" Width="80" Height="80"/>'
            '<Canvas x:Name="AnimVisCanvas" Canvas.Left="190" Canvas.Top="110" Width="80" Height="80" Visibility="Hidden">'
            '<Rectangle Fill="#FFFF0000" Canvas.Left="0" Canvas.Top="0" Width="80" Height="80"/>'
            "</Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="205" Canvas.Top="130" Width="50" FontSize="36"/>'
        )
        # Targeted by an animated Visibility storyboard -> must NOT be skipped as static hidden!
        res = (
            f'<Storyboard x:Key="ShowOverlay">{_tach_led_track("AnimVisCanvas")}</Storyboard>'
            '<f:StoryboardController SeekPct="{Binding BoostAnim}" Target="{StaticResource ShowOverlay}"/>'
        )
        page = fixtures._page(body, resources=res)
        self.assertIsNone(fixtures._find(page, sub, uv, ix, fonts=self.fonts))

    def test_bound_visibility_canvas_is_not_skipped(self):
        _sec, sub, uv, ix = _gear_island_mesh()
        body = (
            '<Canvas x:Name="BoundCanvas" Canvas.Left="190" Canvas.Top="110" Width="80" Height="80" Visibility="{Binding ShowMode}">'
            '<Rectangle Fill="#FFFF0000" Canvas.Left="0" Canvas.Top="0" Width="80" Height="80"/>'
            "</Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="205" Canvas.Top="130" Width="50" FontSize="36"/>'
        )
        self.assertIsNone(fixtures._find(fixtures._page(body), sub, uv, ix, fonts=self.fonts))


class InsetRectangleStrokeTests(unittest.TestCase):
    def setUp(self):
        self.fonts = _test_fonts()

    def test_inset_stroke_exact_pixel_bounds_at_native_and_half_scale(self):
        # Rectangle [10, 20) x [10, 18) with Fill=(78,78,78), Stroke=(0,0,0), StrokeThickness=2 at 1.0x:
        # - strictly 0 pixels modified outside [10, 20) x [10, 18)
        # - 2-px inset border [10..12), [18..20), [10..12), [16..18) is pure Stroke (0,0,0)
        # - interior [12..18) x [12..16) is pure Fill (78,78,78)
        dst = np.full((30, 30, 3), 200, dtype=np.uint8)
        m = np.array(((1.0, 0.0, 10.0), (0.0, 1.0, 10.0), (0.0, 0.0, 1.0)))
        mask = _composite_dx11_stroked_rect(dst, (78, 78, 78), (0, 0, 0), 2.0, m, 10.0, 8.0, (0, 0, 30, 30), 1.0, 1.0)
        self.assertIsNotNone(mask)
        # Outside [10, 20) x [10, 18) untouched (proves strictly inset, zero outward bleed).
        outside = np.ones((30, 30), dtype=bool)
        outside[10:18, 10:20] = False
        self.assertTrue((dst[outside] == 200).all())
        # Interior [12, 18) x [12, 16) is pure Fill.
        self.assertTrue((dst[12:16, 12:18] == 78).all())
        # Border ring inside [10, 20) x [10, 18) \ [12, 18) x [12, 16) is pure Stroke.
        ring = np.zeros((30, 30), dtype=bool)
        ring[10:18, 10:20] = True
        ring[12:16, 12:18] = False
        self.assertTrue((dst[ring] == 0).all())

        # Half-scale check matching VW_GolfR_14 capture (0..1280 x 0..720, Fill=78, Stroke=0, t=1 -> 29/30 at edge).
        dst_half = np.zeros((8, 8, 3), dtype=np.uint8)
        _composite_dx11_stroked_rect(
            dst_half, (78, 78, 78), (0, 0, 0), 1.0, np.eye(3), 1280.0, 720.0, (0, 0, 8, 8), 0.5, 1.0
        )
        self.assertEqual(int(dst_half[0, 0, 0]), 29)
        self.assertEqual(int(dst_half[0, 1, 0]), 29)
        self.assertEqual(int(dst_half[1, 0, 0]), 29)
        self.assertEqual(int(dst_half[1, 1, 0]), 78)

        # Stroke-only (no Fill, MER_SLSAMG_11 pattern): interior remains untouched.
        dst_only = np.full((24, 24, 3), 40, dtype=np.uint8)
        m2 = np.array(((1.0, 0.0, 4.0), (0.0, 1.0, 4.0), (0.0, 0.0, 1.0)))
        _composite_dx11_stroked_rect(dst_only, None, (255, 255, 255), 2.0, m2, 16.0, 16.0, (0, 0, 24, 24), 1.0, 1.0)
        self.assertTrue((dst_only[6:18, 6:18] == 40).all())
        self.assertTrue((dst_only[4:6, 4:20] == 255).all())
        self.assertTrue((dst_only[:4, :] == 40).all())

    def test_stroked_rectangle_in_gear_and_tach_xaml(self):
        # 1. Gear island with visible inset-stroked rectangle (Fill=#FF204060, Stroke=White, StrokeThickness=3)
        #    and a StrokeThickness="0" background (PAG_ZondaCinque_09 pattern).
        _sec, sub, uv, ix = _gear_island_mesh(200.0, 120.0, 260.0, 180.0)
        body = (
            '<Rectangle Fill="#FF5E5D5D" Stroke="Black" StrokeThickness="0" Canvas.Left="0" Canvas.Top="0" Width="1280" Height="720"/>'
            '<Rectangle Fill="#FF204060" Stroke="White" StrokeThickness="3" Canvas.Left="204" Canvas.Top="124" Width="52" Height="52"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="205" Canvas.Top="130" Width="50" FontSize="36"/>'
        )
        panel = fixtures._find(fixtures._page(body), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        tile = panel.gears[0].tiles[0]
        # Tile origin at 1.0x is (199, 119): (200,120) is outer grey (#5E5D5D), (205,125) is white border, (210,130) is blue fill.
        self.assertEqual(tuple(tile[1, 1]), (0x5E, 0x5D, 0x5D))
        self.assertEqual(tuple(tile[6, 6]), (255, 255, 255))
        self.assertEqual(tuple(tile[10, 10]), (0x20, 0x40, 0x60))

        # 2. Tach island with Stroke != Fill background and foreground stroked frame (EDRAM fold).
        _sec2, sub2, uv2, ix2 = _gear_island_mesh(500.0, 100.0, 560.0, 160.0)
        tbody = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource TachSb}"/>'
            '<Rectangle Fill="#FF4E4E4E" Stroke="Black" Canvas.Left="0" Canvas.Top="0" Width="1280" Height="720"/>'
            '<Rectangle x:Name="Led" Fill="#FF20FF40" Canvas.Left="510" Canvas.Top="110" Width="40" Height="40" Visibility="Hidden"/>'
            '<Rectangle Stroke="White" StrokeThickness="2" Canvas.Left="508" Canvas.Top="108" Width="44" Height="44"/>'
        )
        tres = f'<Storyboard x:Key="TachSb">{_tach_led_track("Led")}</Storyboard>'
        tpanel = fixtures._find(fixtures._page(tbody, resources=tres, max_rpm=8000), sub2, uv2, ix2, fonts={})
        self.assertIsNotNone(tpanel)
        self.assertIsNotNone(tpanel.tach)
        atlas._assert_zero_atlas_overlap(self, tpanel)


class StaticCanvasRenderTransformTests(unittest.TestCase):
    def setUp(self):
        self.fonts = _test_fonts()

    def test_nested_canvas_render_transform_composition_with_origin(self):
        # Outer Canvas at (100, 100) W=100 H=100 RTO=(0.5,0.5) rotated -90 deg about (150, 150) + Translate(200, 50)
        # -> center moves to (350, 200).
        # Inner Canvas at local (30, 30) W=40 H=40 RTO=(0.5,0.5) scaled 2x -> occupies local [10, 90] x [10, 90]
        # -> after -90 deg rotation + translate, occupies root [310, 390] x [160, 240]!
        _sec, sub, uv, ix = _gear_island_mesh(320.0, 170.0, 380.0, 230.0)
        body = (
            '<Canvas x:Name="Outer" Canvas.Left="100" Canvas.Top="100" Width="100" Height="100" RenderTransformOrigin="0.5,0.5">'
            "<Canvas.RenderTransform><TransformGroup>"
            '<RotateTransform Angle="-90"/><TranslateTransform X="200" Y="50"/>'
            "</TransformGroup></Canvas.RenderTransform>"
            '<Canvas x:Name="Inner" Canvas.Left="30" Canvas.Top="30" Width="40" Height="40" RenderTransformOrigin="0.5,0.5">'
            '<Canvas.RenderTransform><ScaleTransform ScaleX="2" ScaleY="2"/></Canvas.RenderTransform>'
            '<Rectangle Fill="#FF336699" Canvas.Left="0" Canvas.Top="0" Width="40" Height="40"/>'
            "</Canvas></Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="325" Canvas.Top="180" Width="50" FontSize="36"/>'
        )
        panel = fixtures._find(fixtures._page(body), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(tuple(panel.gears[0].tiles[0][0, 0]), (0x33, 0x66, 0x99))

    def test_rotated_canvas_tach_leds_and_offcrop_animated_culling(self):
        # Mirrors HON_TrophyTruck_15: -90 deg rotated Shift_Lights Canvas + -90 deg rotated off-crop animated Tach Canvas.
        # Shift_Lights: L=500, T=200, W=200, H=80, RTO=(0.5,0.5), Angle=-90 -> pivot=(600, 240).
        # Child Led at local (80, 20) W=40 H=40 -> local center (100, 40) == pivot -> root [580, 620] x [220, 260].
        # Off-crop animated Bar inside a -90 deg Canvas at (0, 0) W=100 H=100 stays around x in [0, 100] (far from 580).
        _sec, sub, uv, ix = _gear_island_mesh(576.0, 216.0, 624.0, 264.0)
        led_img = np.full((40, 40, 4), (40, 240, 60, 255), dtype=np.uint8)
        body = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource TachSb}"/>'
            '<Canvas x:Name="OffCropRot" Canvas.Left="0" Canvas.Top="0" Width="100" Height="100" RenderTransformOrigin="0.5,0.5">'
            '<Canvas.RenderTransform><RotateTransform Angle="-90"/></Canvas.RenderTransform>'
            '<Rectangle x:Name="AnimBar" Fill="White" Canvas.Left="10" Canvas.Top="10" Width="20" Height="20"/>'
            '<f:FastTextBlock Text="{Binding Odometer}" FontFamily="Horizon_A" Foreground="White" '
            'Canvas.Left="0" Canvas.Top="10" Width="80" FontSize="16"/>'
            "</Canvas>"
            '<Canvas x:Name="Shift_Lights" Canvas.Left="500" Canvas.Top="200" Width="200" Height="80" RenderTransformOrigin="0.5,0.5">'
            '<Canvas.RenderTransform><TransformGroup><RotateTransform Angle="-90"/></TransformGroup></Canvas.RenderTransform>'
            '<Image x:Name="Led" Source="game:/media/cars/TEST/UI/led.png" Stretch="Fill" '
            'Canvas.Left="80" Canvas.Top="20" Width="40" Height="40" Visibility="Hidden"/>'
            "</Canvas>"
        )
        res = (
            f'<Storyboard x:Key="TachSb">{_tach_led_track("Led")}</Storyboard>'
            '<Storyboard x:Key="OtherSb"><DoubleAnimation Storyboard.TargetName="AnimBar" '
            'Storyboard.TargetProperty="Width" To="40"/></Storyboard>'
        )
        page = fixtures._page(body, resources=res, max_rpm=8000)
        panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts, images={"led": led_img})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.tach.layers), 1)
        self.assertEqual(panel.tach.layers[0].box, (580, 620, 220, 260))

    def test_canvas_render_transform_guards_reject_missing_dims_and_targeted_canvas(self):
        _sec, sub, uv, ix = _gear_island_mesh()
        # Non-zero RenderTransformOrigin with omitted Width/Height on rotated Canvas must fail closed.
        body_no_dims = (
            '<Canvas Canvas.Left="200" Canvas.Top="120" RenderTransformOrigin="0.5,0.5">'
            '<Canvas.RenderTransform><RotateTransform Angle="90"/></Canvas.RenderTransform>'
            '<Rectangle Fill="#FF102030" Width="40" Height="40"/>'
            "</Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="205" Canvas.Top="130" Width="50" FontSize="36"/>'
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_no_dims), sub, uv, ix, fonts=self.fonts))

        # MatrixTransform with invalid matrix string must fail closed.
        body_bad_mat = (
            '<Canvas Canvas.Left="0" Canvas.Top="0" Width="1280" Height="720">'
            '<Canvas.RenderTransform><MatrixTransform Matrix="1,2,3"/></Canvas.RenderTransform>'
            "</Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="205" Canvas.Top="130" Width="50" FontSize="36"/>'
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_bad_mat), sub, uv, ix, fonts=self.fonts))


class StaticAffineImageTests(unittest.TestCase):
    def setUp(self):
        self.fonts = _test_fonts()

    def test_rotated_180_and_skewed_affine_image_pixel_exactness(self):
        # 4x4 asymmetric premultiplied RGBA8 sprite: top-left quadrant red, bottom-right quadrant blue.
        img = np.zeros((4, 4, 4), dtype=np.uint8)
        img[:2, :2] = (240, 0, 0, 255)
        img[2:, 2:] = (0, 0, 240, 255)
        # Rotate -180 deg around center (2, 2) placed at (10, 10): red moves to bottom-right, blue to top-left.
        m180 = np.array(((-1.0, 0.0, 14.0), (0.0, -1.0, 14.0), (0.0, 0.0, 1.0)))
        dst = np.zeros((20, 20, 3), dtype=np.uint8)
        ok, mask = _composite_dx11_affine_image(dst, img, m180, 4.0, 4.0, (0, 0, 20, 20), 1.0, 1.0)
        self.assertTrue(ok)
        self.assertIsNotNone(mask)
        self.assertEqual(tuple(dst[10, 10]), (0, 0, 240))
        self.assertEqual(tuple(dst[13, 13]), (240, 0, 0))
        self.assertEqual(tuple(dst[9, 10]), (0, 0, 0))

        # SkewTransform (AngleX=45 -> x' = x + y): verify horizontal shear shifts bottom row right by +3 px.
        solid = np.full((4, 4, 4), (0, 200, 0, 255), dtype=np.uint8)
        m_skew = np.array(((1.0, 1.0, 4.0), (0.0, 1.0, 4.0), (0.0, 0.0, 1.0)))
        dst_sk = np.zeros((16, 16, 3), dtype=np.uint8)
        ok2, _ = _composite_dx11_affine_image(dst_sk, solid, m_skew, 4.0, 4.0, (0, 0, 16, 16), 1.0, 1.0)
        self.assertTrue(ok2)
        self.assertEqual(tuple(dst_sk[4, 5]), (0, 200, 0))
        self.assertEqual(tuple(dst_sk[7, 9]), (0, 200, 0))
        self.assertEqual(tuple(dst_sk[7, 4]), (0, 0, 0))

    def test_static_rotated_image_on_gear_and_composite_needle_guard(self):
        # 1. Static -180 deg rotated Image + SkewTransform + MatrixTransform element on a live gear island.
        _sec, sub, uv, ix = _gear_island_mesh(200.0, 120.0, 260.0, 180.0)
        marker = np.zeros((16, 16, 4), dtype=np.uint8)
        marker[:8, :] = (220, 40, 20, 255)  # top half red, bottom half transparent
        body = (
            '<Image Source="game:/media/cars/TEST/UI/mark.png" Stretch="Fill" '
            'Canvas.Left="200" Canvas.Top="120" Width="16" Height="16" RenderTransformOrigin="0.5,0.5">'
            '<Image.RenderTransform><TransformGroup><RotateTransform Angle="-180"/></TransformGroup></Image.RenderTransform>'
            "</Image>"
            '<Image Source="game:/media/cars/TEST/UI/mark.png" Stretch="Fill" '
            'Canvas.Left="244" Canvas.Top="120" Width="16" Height="16" RenderTransformOrigin="0.5,0.5">'
            "<Image.RenderTransform><MatrixTransform><MatrixTransform.Matrix>"
            '<Matrix M11="-1" M12="0" M21="0" M22="1" OffsetX="0" OffsetY="0"/>'
            "</MatrixTransform.Matrix></MatrixTransform></Image.RenderTransform></Image>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="205" Canvas.Top="130" Width="50" FontSize="36"/>'
        )
        panel = fixtures._find(fixtures._page(body), sub, uv, ix, fonts=self.fonts, images={"mark": marker})
        self.assertIsNotNone(panel)
        tile = panel.gears[0].tiles[0]
        # Tile origin is (199, 119): -180 deg flips red top half to bottom half y in [128..136) -> tile rows [9..17).
        self.assertEqual(tuple(tile[2, 3]), (0, 0, 0))
        self.assertEqual(tuple(tile[12, 3]), (220, 40, 20))

        # 2. Composite live AnalogSpeed needle + static rotated oil/water needle (FOR_FocusRSRX_16 pattern):
        #    passes when static rotated needle clears live needle's swept disk, rejects when painted AFTER over disk!
        _sec2, sub2, uv2, ix2 = _gear_island_mesh(100.0, 100.0, 340.0, 260.0)
        needle_img = np.zeros((40, 10, 4), dtype=np.uint8)
        needle_img[4:36, 3:7] = (255, 60, 20, 255)
        oil_img = np.full((24, 8, 4), (240, 240, 240, 255), dtype=np.uint8)
        sb = (
            '<Storyboard x:Key="SpdSb">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Needle_Speed" '
            'Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)">'
            '<LinearDoubleKeyFrame KeyTime="0" Value="-120"/>'
            '<LinearDoubleKeyFrame KeyTime="0:0:1" Value="120"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )

        def make_needle_page(oil_left: float, oil_top: float):
            return fixtures._page(
                '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpdSb}"/>'
                '<Image x:Name="Needle_Speed" Source="game:/media/cars/TEST/UI/needle.png" Stretch="Fill" '
                'Canvas.Left="155" Canvas.Top="160" Width="10" Height="40" RenderTransformOrigin="0.5,0.5">'
                "<Image.RenderTransform><TransformGroup><ScaleTransform/><SkewTransform/>"
                '<RotateTransform Angle="-120"/><TranslateTransform/></TransformGroup></Image.RenderTransform></Image>'
                f'<Image x:Name="Needle_Oil" Source="game:/media/cars/TEST/UI/oil.png" Stretch="Fill" '
                f'Canvas.Left="{oil_left}" Canvas.Top="{oil_top}" Width="8" Height="24" RenderTransformOrigin="0.5,0.5">'
                '<Image.RenderTransform><TransformGroup><RotateTransform Angle="110.113"/></TransformGroup>'
                "</Image.RenderTransform></Image>",
                resources=sb,
                max_speed=80.0,
            )

        # Clear of swept disk (pivot at (160, 180), radius ~18 px; oil at (290, 170) is 130 px away) -> accepted!
        ok_panel = fixtures._find(
            make_needle_page(290.0, 170.0), sub2, uv2, ix2, fonts={}, images={"needle": needle_img, "oil": oil_img}
        )
        self.assertIsNotNone(ok_panel)
        self.assertIsNotNone(ok_panel.speed_needle)

        # Overlapping swept disk painted AFTER the live needle -> rejected by post_needle_painted guard!
        bad_panel = fixtures._find(
            make_needle_page(156.0, 168.0), sub2, uv2, ix2, fonts={}, images={"needle": needle_img, "oil": oil_img}
        )
        self.assertIsNone(bad_panel)

    def test_tach_stroked_rect_rejects_linear_opacity_ramp_accepts_discrete_step(self):
        # Overlapping Fill + Stroke cannot be scaled by a continuous 0->1 opacity ramp on one layer;
        # _curve_is_binary must reject LinearDoubleKeyFrame 0->1 ramps while accepting DiscreteDoubleKeyFrame steps.
        _sec, sub, uv, ix = _gear_island_mesh(200.0, 120.0, 260.0, 180.0)

        def make_tach_page(kf_tag: str):
            sb = (
                '<Storyboard x:Key="TachSb">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Led" '
                'Storyboard.TargetProperty="(UIElement.Opacity)">'
                f'<{kf_tag} KeyTime="0" Value="0"/>'
                f'<{kf_tag} KeyTime="0:0:0.5" Value="1"/>'
                f'<{kf_tag} KeyTime="0:0:1" Value="1"/>'
                "</DoubleAnimationUsingKeyFrames></Storyboard>"
            )
            body = (
                '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource TachSb}"/>'
                '<Rectangle x:Name="Led" Fill="#FFFF0000" Stroke="#FF0000FF" StrokeThickness="4" '
                'Canvas.Left="210" Canvas.Top="130" Width="30" Height="30" Opacity="0"/>'
            )
            return fixtures._page(body, resources=sb, max_rpm=8000)

        self.assertIsNone(fixtures._find(make_tach_page("LinearDoubleKeyFrame"), sub, uv, ix, fonts={}))
        ok_panel = fixtures._find(make_tach_page("DiscreteDoubleKeyFrame"), sub, uv, ix, fonts={})
        self.assertIsNotNone(ok_panel)
        self.assertIsNotNone(ok_panel.tach)
        self.assertEqual(len(ok_panel.tach.layers), 1)

    def test_transformed_root_canvas_background_clips_to_root_bounds(self):
        # Root <Canvas Background="#FFFF0000"> shifted right by TranslateTransform X=230 over an island at x=200..260:
        # pixels left of x=230 must stay cleared black (0, 0, 0) instead of leaking red, while x>=230 is red.
        _sec, sub, uv, ix = _gear_island_mesh(200.0, 120.0, 260.0, 180.0)
        root_rt = '<Canvas.RenderTransform><TranslateTransform X="230"/></Canvas.RenderTransform>'

        # 1. Gear (canvas.py) path
        gear_xml = (
            '<Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" xmlns:f="clr-namespace:ForzaUI">'
            '<Canvas x:Name="LayoutRoot" Background="#FFFF0000" Width="1280" Height="720">'
            f"{root_rt}"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="-25" Canvas.Top="130" Width="50" FontSize="36"/>'
            "</Canvas></Page>"
        )
        gear_panel = fixtures._find(ET.fromstring(gear_xml), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(gear_panel)
        tile = gear_panel.gears[0].tiles[0]
        # Tile origin is (199, 119): x=200 -> col 1 (outside transformed root -> black),
        # x=255 -> col 56 (inside transformed root -> red; row 2 is above gear glyph).
        self.assertEqual(tuple(tile[2, 1]), (0, 0, 0))
        self.assertEqual(tuple(tile[2, 56]), (255, 0, 0))

        # 2. Live tach (tach.py) path
        tach_xml = (
            '<Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" xmlns:f="clr-namespace:ForzaUI">'
            "<Page.Resources>"
            '<f:DigitalGaugeConfig MaxRpm="8000"/>'
            '<Storyboard x:Key="TachSb">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetName="Led" '
            'Storyboard.TargetProperty="(UIElement.Opacity)">'
            '<DiscreteDoubleKeyFrame KeyTime="0" Value="0"/>'
            '<DiscreteDoubleKeyFrame KeyTime="0:0:0.5" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
            "</Page.Resources>"
            '<Canvas x:Name="LayoutRoot" Background="#FFFF0000" Width="1280" Height="720">'
            f"{root_rt}"
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource TachSb}"/>'
            '<Rectangle x:Name="Led" Fill="#FF00FF00" Canvas.Left="10" Canvas.Top="140" Width="10" Height="10" Opacity="0"/>'
            "</Canvas></Page>"
        )
        tach_panel = fixtures._find(ET.fromstring(tach_xml), sub, uv, ix, fonts={})
        self.assertIsNotNone(tach_panel)
        self.assertIsNotNone(tach_panel.tach)
        base_rgb = tach_panel.tach.bases[0].pixels
        # Crop origin is (199, 119): col 1 (x=200) is black, col 56 (x=255) is red.
        self.assertEqual(tuple(base_rgb[2, 1]), (0, 0, 0))
        self.assertEqual(tuple(base_rgb[2, 56]), (255, 0, 0))

        # 3. Rotated root Canvas (next_m is not None): top edge rotates downward at y = x * tan(20 deg) ~ 73.2 at x=201,
        #    so an island at x=200..260, y=20..80 has (201, 21) outside (black) and (201, 79) inside (red).
        _sec3, sub3, uv3, ix3 = _gear_island_mesh(200.0, 20.0, 260.0, 80.0)
        rot_xml = (
            '<Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" xmlns:f="clr-namespace:ForzaUI">'
            '<Canvas x:Name="LayoutRoot" Background="#FFFF0000" Width="1280" Height="720">'
            '<Canvas.RenderTransform><RotateTransform Angle="20"/></Canvas.RenderTransform>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="205" Canvas.Top="-45" Width="50" FontSize="36"/>'
            "</Canvas></Page>"
        )
        rot_panel = fixtures._find(ET.fromstring(rot_xml), sub3, uv3, ix3, fonts=self.fonts)
        self.assertIsNotNone(rot_panel)
        rot_tile = rot_panel.gears[0].tiles[0]
        # Crop origin is (199, 19): (x=201, y=21) -> row 2, col 2 is outside rotated root -> black;
        # (x=201, y=79) -> row 60, col 2 is inside rotated root -> red.
        self.assertEqual(tuple(rot_tile[2, 2]), (0, 0, 0))
        self.assertEqual(tuple(rot_tile[60, 2]), (255, 0, 0))


if __name__ == "__main__":
    unittest.main()
