"""FH4 digital dash Part 9H (Rank 5 Batch 5D: static full-tank `{Binding Fuel}`) unit & fail-closed tests (#935).

Covers:
1. Tier 1 (`Visibility`, `Opacity`) static `SeekPct = 1.0` evaluation on Volt & FORZA_Dashboard tach paths:
   - `ALF_8C_08` / `CAN_Maverick_18` stepped cells (`Visibility="Hidden"` -> `Visible`, including `KeyTime="0:0:1"`),
   - `RAM_PowerWagon_17` `Low_Fuel` warning icon (`Visible` at `t=0` -> `Hidden` at `t=1.0`, skipped on-crop),
   - `Opacity` `0 -> 1.0`, `0 -> 0.5` (exact half-blend), and `1.0 -> 0.0` (skipped on-crop, incl. `<Path>`),
   - `FastTextBlock` Style `Visibility="Hidden"` overridden to `Visible`, duplicate Fuel controllers (`LAM_Urus_19`),
   - Frozen `fuel_t1` override mapping in `_page_context` (immutable).
2. Tier 2 (`TransformGroup`: `ScaleX`, `ScaleY`, `Angle`, `TranslateX`, `TranslateY`) static `SeekPct = 1.0` evaluation:
   - `JAG_FTypeCoupe_15` (`ScaleY` `0 -> 1` with `RenderTransformOrigin="0.5,1"`),
   - `FER_Enzo_02` (`Image` `TranslateX` `0 -> 149` shifted onto crop, and on-crop -> off-crop culling),
   - `QUA_Regalia_23` / `FOR_F150Raptor_17` (`RotateTransform.Angle` with `RenderTransformOrigin="1,0"`),
   - `GTA_Spano_16` (combined `Visibility` + `ScaleX` + `Angle` + `TranslateX` + `TranslateY` on one Rectangle),
   - Static `SkewTransform` preserved alongside Fuel `ScaleY`, `<Canvas>` Fuel transform, and 3D `Panel.bind()`.
3. Strict fail-closed negative tests (every guard exercised directly via `_page_context` AND `find()`):
   - Shared target with non-Fuel storyboard (`LEX_LFA_10` `Start Up Animation`, `Tach`, `AnalogGear`, `Loaded` flash),
   - Ancestor/descendant target sharing with a non-Fuel storyboard,
   - Shared storyboard key (another `StoryboardController`, `EventFireTrigger`, or `BeginStoryboard`),
   - `KeyTime > 1.0` (`BMW_M5_12` `KeyTime="0:0:1.2"` — rejects entire Fuel storyboard),
   - Non-monotonic / duplicate / negative / unparseable `KeyTime`,
   - Unsupported timing & modifiers (`RepeatBehavior`, `AutoReverse`, `BeginTime`, `SpeedRatio`, `FillBehavior="Stop"`,
     `Duration`, `By`, `IsAdditive`, `IsCumulative`, `AccelerationRatio`, `DecelerationRatio`, `KeySpline`,
     `EasingFunction`, non-keyframe `DoubleAnimation`),
   - Unsupported Tier 3 properties (`Width`, `Height`, `Canvas.Left`, `Canvas.Top`, `ColorAnimationUsingKeyFrames`),
   - `TransformGroup` mismatches (wrong index, missing `RenderTransform`, duplicate child transform tag, named child,
     transform on `<Path>`, singular `ScaleY="0"` on-crop),
   - Duplicate target name, duplicate `(target, prop)` track, unparseable `Target`, and page triggers/unkeyed Styles.
"""

from __future__ import annotations

import unittest
from xml.etree import ElementTree as ET

import numpy as np
from tests import test_fh4_gauges_part9a1 as fixtures
from tests import test_fh4_gauges_part9a2 as atlas
from tests import test_fh4_gauges_part9e as t_9e
from tests import test_fh4_gauges_part9f as t_9f

from dsfforza.convert.cockpit import CockpitFit
from dsfforza.convert.cockpit.visibility import cull_sections
from dsfforza.convert.fh4_gauges import storyboards

_GROUP = "(UIElement.RenderTransform).(TransformGroup.Children)"
_SX = _GROUP + "[0].(ScaleTransform.ScaleX)"
_SY = _GROUP + "[0].(ScaleTransform.ScaleY)"
_ROT = _GROUP + "[2].(RotateTransform.Angle)"
_TX = _GROUP + "[3].(TranslateTransform.X)"
_TY = _GROUP + "[3].(TranslateTransform.Y)"
_STD_TG = "<TransformGroup><ScaleTransform/><SkewTransform/><RotateTransform/><TranslateTransform/></TransformGroup>"


def _fuel_t1(page: ET.Element):
    return storyboards._page_context(page)[-1]


def _panel_rgb_at(panel, x: int, y: int, *, mesh_lo: tuple[float, float] = (500.0, 280.0)) -> tuple[int, int, int]:
    """Read Canvas pixel `(x, y)` from either a tight-sliced composite base or whole-island gear tile."""
    if panel.composites:
        comp = panel.composites[0]
        px = int(round(x * comp.comp_scale - comp.comp_ox))
        py = int(round(y * comp.comp_scale - comp.comp_oy))
        return tuple(int(v) for v in comp.comp_pixels[py, px])
    g = panel.gears[0]
    u0 = float(g.uv[:, 0].min()) * panel.atlas_w - g.col_x
    v0 = float(g.uv[:, 1].min()) * panel.atlas_h - g.cells[0][0]
    ox = round(mesh_lo[0] * g.scale - u0)
    oy = round(mesh_lo[1] * g.scale - v0)
    px = int(round(x * g.scale - ox))
    py = int(round(y * g.scale - oy))
    return tuple(int(v) for v in g.tiles[1][py, px])


class StaticFuelTier1Tests(unittest.TestCase):
    def setUp(self):
        ha = t_9f._font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}

    def test_stepped_cells_and_keytime_1_lit_and_frozen_map(self):
        # Mirrors ALF_8C_08 + CAN_Maverick_18: Hidden cells turn Visible up to KeyTime="0:0:1".
        sec, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 680.0, 420.0)
        sb = (
            '<Storyboard x:Key="Fuel Gauge">'
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Cell_1">'
            '<DiscreteObjectKeyFrame KeyTime="0:0:0.168" Value="{x:Static Visibility.Visible}"/>'
            "</ObjectAnimationUsingKeyFrames>"
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Cell_6">'
            '<DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>'
            '<DiscreteObjectKeyFrame KeyTime="0:0:1" Value="{x:Static Visibility.Visible}"/>'
            "</ObjectAnimationUsingKeyFrames>"
            "</Storyboard>"
        )
        body = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
            '<Rectangle x:Name="Cell_1" Fill="#FFFF8000" Canvas.Left="510" Canvas.Top="360" Width="20" Height="30" Visibility="Hidden"/>'
            '<Rectangle x:Name="Cell_6" Fill="#FF00C8FF" Canvas.Left="540" Canvas.Top="360" Width="20" Height="30" Visibility="Hidden"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="580" Canvas.Top="290" Width="70" FontSize="56"/>'
        )
        page = fixtures._page(body, resources=sb)
        # Standard Blend/AVUI FrameworkElement.Loaded BeginStoryboard clock initializer is allowed!
        page.insert(
            1,
            ET.fromstring(
                '<Page.Triggers xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation">'
                '<EventTrigger RoutedEvent="FrameworkElement.Loaded">'
                '<BeginStoryboard Storyboard="{StaticResource Fuel Gauge}"/>'
                "</EventTrigger></Page.Triggers>"
            ),
        )
        ft1 = _fuel_t1(page)
        self.assertEqual(dict(ft1["Cell_1"]), {"vis": "Visible"})
        self.assertEqual(dict(ft1["Cell_6"]), {"vis": "Visible"})
        # Frozen mapping invariant: mutation raises TypeError.
        with self.assertRaises(TypeError):
            ft1["Cell_1"] = {}  # type: ignore[index]
        with self.assertRaises(TypeError):
            ft1["Cell_1"]["vis"] = "Hidden"  # type: ignore[index]

        panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        # Verify both Cell_1 (orange) and Cell_6 (cyan, KeyTime="0:0:1") are painted onto the tile!
        self.assertEqual(_panel_rgb_at(panel, 520, 375), (255, 128, 0))
        self.assertEqual(_panel_rgb_at(panel, 550, 375), (0, 200, 255))
        atlas._assert_zero_atlas_overlap(self, panel)

        fit = CockpitFit(None, {}, (0.0, 0.0, 1.5), (), "", {}, {}, {})
        bound = panel.bind(fit, cull_sections([sec], {(0, 0): {0, 1}}))
        self.assertIsNotNone(bound.digital_plan)
        self.assertGreater(bound.digital, 0)

    def test_low_fuel_hidden_and_zero_opacity_and_half_opacity_and_tach_path(self):
        # Mirrors RAM_PowerWagon_17: Low_Fuel visible at t=0, Hidden at t=1.0 -> skipped even on-crop.
        _, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 680.0, 420.0)
        sb = (
            '<Storyboard x:Key="Fuel Gauge">'
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Low_Fuel">'
            '<DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Visible}"/>'
            '<DiscreteObjectKeyFrame KeyTime="0:0:0.1" Value="{x:Static Visibility.Hidden}"/>'
            '<DiscreteObjectKeyFrame KeyTime="0:0:1" Value="{x:Static Visibility.Hidden}"/>'
            "</ObjectAnimationUsingKeyFrames>"
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="FadeOut">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="1"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="0"/>'
            "</DoubleAnimationUsingKeyFrames>"
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="HalfBar">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="0.5"/>'
            "</DoubleAnimationUsingKeyFrames>"
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="PathZero">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="1"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="0"/>'
            "</DoubleAnimationUsingKeyFrames>"
            "</Storyboard>"
        )
        # Duplicate identical Fuel controller (LAM_Urus_19 pattern) also deduplicates cleanly.
        fuel_ctrls = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
        )
        leaves = (
            '<Image x:Name="Low_Fuel" Source="game:/media/cars/TEST/UI/missing_low_fuel.png" '
            'Canvas.Left="510" Canvas.Top="290" Width="25" Height="25"/>'
            '<Rectangle x:Name="FadeOut" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="330" Width="30" Height="20"/>'
            '<Rectangle x:Name="HalfBar" Fill="#FFFFFFFF" Canvas.Left="510" Canvas.Top="370" Width="30" Height="20" Opacity="0"/>'
            '<Path x:Name="PathZero" Data="M0,0 C10,20 30,40 50,0" Fill="#FF00FF00" Canvas.Left="510" Canvas.Top="290" Width="40" Height="40"/>'
        )
        gear = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="580" Canvas.Top="290" Width="70" FontSize="56"/>'
        )
        panel = fixtures._find(fixtures._page(fuel_ctrls + leaves + gear, resources=sb), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(_panel_rgb_at(panel, 520, 340), (0, 0, 0))  # FadeOut skipped
        self.assertEqual(_panel_rgb_at(panel, 520, 380), (128, 128, 128))  # HalfBar blended at 0.5
        atlas._assert_zero_atlas_overlap(self, panel)

        # Verify the same static Fuel elements work cleanly on the FORZA_Dashboard tach path!
        sb_tach = f'<Storyboard x:Key="Tach">{t_9e._vis_track("Led0")}</Storyboard>'
        tach_body = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle x:Name="Led0" Fill="#FF00FF00" Canvas.Left="600" Canvas.Top="300" Width="30" Height="30" Visibility="Hidden"/>'
        )
        panel_t = fixtures._find(
            fixtures._page(fuel_ctrls + leaves + tach_body, resources=sb + sb_tach, max_rpm=8000),
            sub,
            uv,
            ix,
            fonts=self.fonts,
        )
        self.assertIsNotNone(panel_t)
        self.assertIsNotNone(panel_t.tach)
        base = panel_t.tach.bases[0].pixels
        # Base crop is 4px-aligned around [500..680, 280..420] -> ox=496, oy=276.
        self.assertEqual(tuple(base[340 - 276, 520 - 496]), (0, 0, 0))
        self.assertEqual(tuple(base[380 - 276, 520 - 496]), (128, 128, 128))
        atlas._assert_zero_atlas_overlap(self, panel_t)

    def test_fuel_visibility_overrides_hidden_text_style(self):
        _, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 680.0, 420.0)
        res = (
            '<Style x:Key="HidStyle" TargetType="{x:Type f:FastTextBlock}">'
            '<Setter Property="Visibility" Value="Hidden"/>'
            "</Style>"
            '<Storyboard x:Key="Fuel Gauge">'
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="FuelLabel">'
            '<DiscreteObjectKeyFrame KeyTime="0:0:1" Value="{x:Static Visibility.Visible}"/>'
            "</ObjectAnimationUsingKeyFrames></Storyboard>"
        )
        body = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
            '<f:FastTextBlock x:Name="FuelLabel" Text="F" Style="{StaticResource HidStyle}" '
            'FontFamily="Horizon_A" Foreground="#FFFFCC00" Canvas.Left="510" Canvas.Top="360" Width="40" FontSize="36"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="580" Canvas.Top="290" Width="70" FontSize="56"/>'
        )
        panel = fixtures._find(fixtures._page(body, resources=res), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        # FuelLabel "F" rendered yellow inside [510..550, 360..400].
        samples = [_panel_rgb_at(panel, x, y) for x in range(510, 550, 2) for y in range(360, 405, 2)]
        self.assertGreater(max(rgb[0] for rgb in samples), 200)
        self.assertEqual(max(rgb[2] for rgb in samples), 0)

    def test_pure_tach_unqualified_name_and_tag_name_collision_regression(self):
        _, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 680.0, 420.0)
        # 1. Pure tach page with unqualified Name="FuelBar" (Opacity: 1 -> 0.5) must apply Fuel override -> (128, 128, 128).
        sb_fuel = (
            '<Storyboard x:Key="Fuel Gauge">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="FuelBar">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="1"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="0.5"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        sb_tach = f'<Storyboard x:Key="Tach">{t_9e._vis_track("Led0")}</Storyboard>'
        tach_body = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle Name="FuelBar" Fill="#FFFFFFFF" Canvas.Left="510" Canvas.Top="360" Width="30" Height="20" Opacity="1"/>'
            '<Rectangle x:Name="Led0" Fill="#FF00FF00" Canvas.Left="600" Canvas.Top="300" Width="30" Height="30" Visibility="Hidden"/>'
        )
        panel_t = fixtures._find(
            fixtures._page(tach_body, resources=sb_fuel + sb_tach, max_rpm=8000), sub, uv, ix, fonts=self.fonts
        )
        self.assertIsNotNone(panel_t)
        self.assertIsNotNone(panel_t.tach)
        base = panel_t.tach.bases[0].pixels
        # Base crop is 4px-aligned around [500..680, 280..420] -> ox=496, oy=276.
        self.assertEqual(tuple(base[370 - 276, 520 - 496]), (128, 128, 128))
        atlas._assert_zero_atlas_overlap(self, panel_t)

        # 2. Fuel target named "Rectangle" (Opacity: 1 -> 0) must NOT collide with an unrelated unnamed <Rectangle>.
        sb_tag = (
            '<Storyboard x:Key="Fuel Gauge">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Rectangle">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="1"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="0"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        tag_body = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
            '<Rectangle x:Name="Rectangle" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="320" Width="30" Height="20" Opacity="1"/>'
            '<Rectangle Fill="#FF00FF00" Canvas.Left="510" Canvas.Top="360" Width="30" Height="20"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="580" Canvas.Top="290" Width="70" FontSize="56"/>'
        )
        panel_g = fixtures._find(fixtures._page(tag_body, resources=sb_tag), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel_g)
        self.assertEqual(_panel_rgb_at(panel_g, 520, 330), (0, 0, 0))  # x:Name="Rectangle" hidden at t=1
        self.assertEqual(_panel_rgb_at(panel_g, 520, 370), (0, 255, 0))  # unnamed <Rectangle> unaffected!
        atlas._assert_zero_atlas_overlap(self, panel_g)


class StaticFuelTier2TransformTests(unittest.TestCase):
    def setUp(self):
        ha = t_9f._font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}

    def test_scale_y_translate_x_rotate_and_combined_gta_spano_transforms(self):
        _, sub, uv, ix = t_9e._island_mesh(480.0, 260.0, 740.0, 440.0)
        img = np.full((20, 20, 4), (0, 255, 0, 255), dtype=np.uint8)
        sb = (
            '<Storyboard x:Key="Fuel Gauge">'
            # JAG_FTypeCoupe_15: ScaleY 0 -> 1 about (0.5, 1)
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_SY}" Storyboard.TargetName="JagBar">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames>"
            # FER_Enzo_02: Image TranslateX 0 -> 100 (moves from off-crop x=400 into x=500!)
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_TX}" Storyboard.TargetName="EnzoImg">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="100"/>'
            "</DoubleAnimationUsingKeyFrames>"
            # QUA_Regalia_23: RotateTransform.Angle -30 -> 90 about (0, 0)
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_ROT}" Storyboard.TargetName="RegaliaRot">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="-30"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="90"/>'
            "</DoubleAnimationUsingKeyFrames>"
            # GTA_Spano_16: Combined Visibility + ScaleX + Angle + TranslateX + TranslateY on one Rectangle
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="SpanoBar">'
            '<DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>'
            '<DiscreteObjectKeyFrame KeyTime="0:0:0.6" Value="{x:Static Visibility.Visible}"/>'
            "</ObjectAnimationUsingKeyFrames>"
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_SX}" Storyboard.TargetName="SpanoBar">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="1"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="2"/>'
            "</DoubleAnimationUsingKeyFrames>"
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_ROT}" Storyboard.TargetName="SpanoBar">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="-20"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="0"/>'
            "</DoubleAnimationUsingKeyFrames>"
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_TX}" Storyboard.TargetName="SpanoBar">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="20"/>'
            "</DoubleAnimationUsingKeyFrames>"
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_TY}" Storyboard.TargetName="SpanoBar">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="10"/>'
            "</DoubleAnimationUsingKeyFrames>"
            "</Storyboard>"
        )
        body = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
            f'<Rectangle x:Name="JagBar" Fill="#FFFF0000" Canvas.Left="500" Canvas.Top="280" Width="20" Height="40" RenderTransformOrigin="0.5,1">'
            f"<Rectangle.RenderTransform>{_STD_TG}</Rectangle.RenderTransform></Rectangle>"
            '<Image x:Name="EnzoImg" Source="game:/media/cars/TEST/UI/bar.png" Stretch="Fill" '
            'Canvas.Left="400" Canvas.Top="340" Width="20" Height="20" RenderTransformOrigin="0.5,0.5">'
            f"<Image.RenderTransform>{_STD_TG}</Image.RenderTransform></Image>"
            # RegaliaRot at (560, 280) size 40x10 rotated +90 deg about (0,0) occupies x=[550..560], y=[280..320]!
            '<Rectangle x:Name="RegaliaRot" Fill="#FF0000FF" Canvas.Left="560" Canvas.Top="280" Width="40" Height="10" RenderTransformOrigin="0,0">'
            f"<Rectangle.RenderTransform>{_STD_TG}</Rectangle.RenderTransform></Rectangle>"
            # SpanoBar at (560, 360) size 20x20, rto=(0,0), ScaleX=2 -> width 40, tx=+20, ty=+10 -> x=[580..620], y=[370..390]!
            '<Rectangle x:Name="SpanoBar" Fill="#FFFFFF00" Canvas.Left="560" Canvas.Top="360" Width="20" Height="20" RenderTransformOrigin="0,0" Visibility="Hidden">'
            f"<Rectangle.RenderTransform>{_STD_TG}</Rectangle.RenderTransform></Rectangle>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="650" Canvas.Top="290" Width="70" FontSize="56"/>'
        )
        panel = fixtures._find(fixtures._page(body, resources=sb), sub, uv, ix, fonts=self.fonts, images={"bar": img})
        self.assertIsNotNone(panel)
        # 1. JagBar full height red at (510, 290)
        self.assertEqual(_panel_rgb_at(panel, 510, 290), (255, 0, 0))
        # 2. EnzoImg shifted by +100 into [500..520, 340..360] -> green at (510, 350)
        self.assertEqual(_panel_rgb_at(panel, 510, 350), (0, 255, 0))
        # 3. RegaliaRot rotated +90 deg -> blue at (555, 300), black at unrotated (580, 285)
        self.assertEqual(_panel_rgb_at(panel, 555, 300), (0, 0, 255))
        self.assertEqual(_panel_rgb_at(panel, 580, 285), (0, 0, 0))
        # 4. SpanoBar visible, scaled 2x + shifted (+20, +10) -> yellow at (610, 380), black at (570, 370)
        self.assertEqual(_panel_rgb_at(panel, 610, 380), (255, 255, 0))
        self.assertEqual(_panel_rgb_at(panel, 570, 370), (0, 0, 0))
        atlas._assert_zero_atlas_overlap(self, panel)

    def test_skew_preserved_and_canvas_transform_and_shifted_off_crop_culled(self):
        _, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 680.0, 420.0)
        sb = (
            '<Storyboard x:Key="Fuel Gauge">'
            # SkewRect has static SkewTransform AngleX="-45" + Fuel ScaleY=1 -> preserves skew!
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_SY}" Storyboard.TargetName="SkewRect">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0.2"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames>"
            # OffCropShift starts inside crop (520, 300) at t=0, shifts +400 off-crop at t=1 -> culled!
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_TX}" Storyboard.TargetName="OffCropShift">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="400"/>'
            "</DoubleAnimationUsingKeyFrames>"
            # FuelCanvas shifts its child +30 in X
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_TX}" Storyboard.TargetName="FuelCanvas">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="30"/>'
            "</DoubleAnimationUsingKeyFrames>"
            "</Storyboard>"
        )
        body = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
            '<Rectangle x:Name="SkewRect" Fill="#FF00FFFF" Canvas.Left="540" Canvas.Top="300" Width="20" Height="20" RenderTransformOrigin="0,0">'
            "<Rectangle.RenderTransform><TransformGroup>"
            '<ScaleTransform ScaleY="0.2"/><SkewTransform AngleX="-45"/><RotateTransform/><TranslateTransform/>'
            "</TransformGroup></Rectangle.RenderTransform></Rectangle>"
            '<Rectangle x:Name="OffCropShift" Fill="#FFFF00FF" Canvas.Left="520" Canvas.Top="300" Width="20" Height="20" RenderTransformOrigin="0,0">'
            f"<Rectangle.RenderTransform>{_STD_TG}</Rectangle.RenderTransform></Rectangle>"
            '<Canvas x:Name="FuelCanvas" Canvas.Left="500" Canvas.Top="360" Width="60" Height="40">'
            f"<Canvas.RenderTransform>{_STD_TG}</Canvas.RenderTransform>"
            '<Rectangle Fill="#FF80FF00" Canvas.Left="0" Canvas.Top="0" Width="20" Height="20"/>'
            "</Canvas>"
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="600" Canvas.Top="290" Width="70" FontSize="56"/>'
        )
        panel = fixtures._find(fixtures._page(body, resources=sb), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        # SkewRect at y=315 (dy=15): AngleX=-45 shifts x by -15 -> occupies x=[525..545], NOT x=555!
        self.assertEqual(_panel_rgb_at(panel, 535, 315), (0, 255, 255))
        self.assertEqual(_panel_rgb_at(panel, 555, 315), (0, 0, 0))
        # FuelCanvas child shifted +30 -> lime green at (540, 370), black at unshifted (510, 370)
        self.assertEqual(_panel_rgb_at(panel, 540, 370), (128, 255, 0))
        self.assertEqual(_panel_rgb_at(panel, 510, 370), (0, 0, 0))


class StaticFuelFailClosedTests(unittest.TestCase):
    def setUp(self):
        ha = t_9f._font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}
        _, self.sub, self.uv, self.ix = t_9e._island_mesh(500.0, 280.0, 680.0, 420.0)
        self.gear = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="580" Canvas.Top="290" Width="70" FontSize="56"/>'
        )

    def _assert_rejected(self, page: ET.Element, label: str = ""):
        self.assertEqual(dict(_fuel_t1(page)), {}, f"fuel_t1 should fail closed: {label}")
        self.assertIsNone(fixtures._find(page, self.sub, self.uv, self.ix, fonts=self.fonts), label)

    def test_shared_target_or_hierarchy_or_shared_storyboard_fails_closed(self):
        bar = (
            '<Rectangle x:Name="Fill1" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="360" Width="30" Height="20">'
            f"<Rectangle.RenderTransform>{_STD_TG}</Rectangle.RenderTransform></Rectangle>"
        )
        fuel_sb = (
            '<Storyboard x:Key="Fuel Gauge">'
            f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_SY}" Storyboard.TargetName="Fill1">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        fuel_ctrl = '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'

        # 1. LEX_LFA_10 pattern: Fill1 shared with triggered Start Up Animation!
        startup_sb = (
            '<Storyboard x:Key="Start Up Animation">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Fill1">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        startup_trig = (
            '<f:EventFire.FzTriggers><f:EventFireTrigger Event="StartUp" '
            'Storyboard="{StaticResource Start Up Animation}"/></f:EventFire.FzTriggers>'
        )
        self._assert_rejected(
            fixtures._page(fuel_ctrl + startup_trig + bar + self.gear, resources=fuel_sb + startup_sb),
            "shared_with_startup",
        )

        # 2. Fill1 shared with another controlled storyboard (Tach / WaterTemp)!
        other_sb = (
            '<Storyboard x:Key="Other">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Fill1">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        other_ctrl = '<f:StoryboardController SeekPct="{Binding WaterTemp}" Target="{StaticResource Other}"/>'
        self._assert_rejected(
            fixtures._page(fuel_ctrl + other_ctrl + bar + self.gear, resources=fuel_sb + other_sb),
            "shared_with_watertemp",
        )

        # 3. Same Fuel storyboard also referenced by another StoryboardController!
        dup_ctrl = '<f:StoryboardController SeekPct="{Binding WaterTemp}" Target="{StaticResource Fuel Gauge}"/>'
        self._assert_rejected(
            fixtures._page(fuel_ctrl + dup_ctrl + bar + self.gear, resources=fuel_sb), "shared_storyboard_ctrl"
        )

        # 4. Same Fuel storyboard also referenced by EventFireTrigger!
        ev_trig = (
            '<f:EventFire.FzTriggers><f:EventFireTrigger Event="StartUp" '
            'Storyboard="{StaticResource Fuel Gauge}"/></f:EventFire.FzTriggers>'
        )
        self._assert_rejected(
            fixtures._page(fuel_ctrl + ev_trig + bar + self.gear, resources=fuel_sb), "shared_storyboard_trigger"
        )

        # 5. Fuel target inside a non-Fuel animated ancestor Canvas!
        anc_sb = (
            '<Storyboard x:Key="Anc">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="ParentC">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        anc_body = (
            fuel_ctrl
            + '<f:StoryboardController SeekPct="{Binding WaterTemp}" Target="{StaticResource Anc}"/>'
            + f'<Canvas x:Name="ParentC">{bar}</Canvas>'
            + self.gear
        )
        self._assert_rejected(fixtures._page(anc_body, resources=fuel_sb + anc_sb), "fuel_under_other_ancestor")

        # 6. Fuel-animated Canvas wrapping a non-Fuel animated descendant!
        wrap_sb = (
            '<Storyboard x:Key="FuelWrap">'
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="WrapC">'
            '<DiscreteObjectKeyFrame KeyTime="0:0:1" Value="{x:Static Visibility.Visible}"/>'
            "</ObjectAnimationUsingKeyFrames></Storyboard>"
            '<Storyboard x:Key="InnerSb">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="InnerR">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        wrap_body = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource FuelWrap}"/>'
            '<f:StoryboardController SeekPct="{Binding WaterTemp}" Target="{StaticResource InnerSb}"/>'
            '<Canvas x:Name="WrapC"><Rectangle x:Name="InnerR" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="360" Width="20" Height="20"/></Canvas>'
            + self.gear
        )
        self._assert_rejected(fixtures._page(wrap_body, resources=wrap_sb), "fuel_wrapping_other_descendant")

    def test_keytime_gt_1_and_non_monotonic_and_timing_and_easing_fail_closed(self):
        # BMW_M5_12 / BMW_M6_13 pattern: even one KeyTime=1.2 track rejects the ENTIRE Fuel storyboard!
        rects = (
            '<Rectangle x:Name="Cell_1" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="360" Width="15" Height="20" Visibility="Hidden"/>'
            '<Rectangle x:Name="Cell_2" Fill="#FFFF0000" Canvas.Left="530" Canvas.Top="360" Width="15" Height="20" Visibility="Hidden">'
            f"<Rectangle.RenderTransform>{_STD_TG}</Rectangle.RenderTransform></Rectangle>"
        )
        ctrl = '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
        good_track = (
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Cell_1">'
            '<DiscreteObjectKeyFrame KeyTime="0:0:0.5" Value="{x:Static Visibility.Visible}"/>'
            "</ObjectAnimationUsingKeyFrames>"
        )
        bad_sbs = {
            "keytime_1_2": (
                f'<Storyboard x:Key="Fuel Gauge">{good_track}'
                '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Cell_2">'
                '<DiscreteObjectKeyFrame KeyTime="0:0:1.2" Value="{x:Static Visibility.Visible}"/>'
                "</ObjectAnimationUsingKeyFrames></Storyboard>"
            ),
            "non_monotonic_eq": (
                '<Storyboard x:Key="Fuel Gauge">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Cell_2">'
                '<EasingDoubleKeyFrame KeyTime="0:0:0.5" Value="0"/>'
                '<EasingDoubleKeyFrame KeyTime="0:0:0.5" Value="1"/>'
                "</DoubleAnimationUsingKeyFrames></Storyboard>"
            ),
            "non_monotonic_dec": (
                '<Storyboard x:Key="Fuel Gauge">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Cell_2">'
                '<EasingDoubleKeyFrame KeyTime="0:0:0.8" Value="0"/>'
                '<EasingDoubleKeyFrame KeyTime="0:0:0.4" Value="1"/>'
                "</DoubleAnimationUsingKeyFrames></Storyboard>"
            ),
            "unparseable_kt": (
                '<Storyboard x:Key="Fuel Gauge">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Cell_2">'
                '<EasingDoubleKeyFrame KeyTime="Uniform" Value="1"/>'
                "</DoubleAnimationUsingKeyFrames></Storyboard>"
            ),
            "repeat_forever": (f'<Storyboard x:Key="Fuel Gauge" RepeatBehavior="Forever">{good_track}</Storyboard>'),
            "auto_reverse": (f'<Storyboard x:Key="Fuel Gauge" AutoReverse="True">{good_track}</Storyboard>'),
            "fill_stop": (f'<Storyboard x:Key="Fuel Gauge" FillBehavior="Stop">{good_track}</Storyboard>'),
            "begin_time_nonzero": (f'<Storyboard x:Key="Fuel Gauge" BeginTime="0:0:0.1">{good_track}</Storyboard>'),
            "speed_ratio": (f'<Storyboard x:Key="Fuel Gauge" SpeedRatio="2">{good_track}</Storyboard>'),
            "sb_duration": (f'<Storyboard x:Key="Fuel Gauge" Duration="0:0:1">{good_track}</Storyboard>'),
            "track_by": (
                '<Storyboard x:Key="Fuel Gauge">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Cell_2" By="1">'
                '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
                "</DoubleAnimationUsingKeyFrames></Storyboard>"
            ),
            "track_additive": (
                '<Storyboard x:Key="Fuel Gauge">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Cell_2" IsAdditive="True">'
                '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
                "</DoubleAnimationUsingKeyFrames></Storyboard>"
            ),
            "track_cumulative": (
                '<Storyboard x:Key="Fuel Gauge">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Cell_2" IsCumulative="True">'
                '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
                "</DoubleAnimationUsingKeyFrames></Storyboard>"
            ),
            "spline_kf": (
                '<Storyboard x:Key="Fuel Gauge">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Cell_2">'
                '<SplineDoubleKeyFrame KeyTime="0:0:1" Value="1" KeySpline="0,0 1,1"/>'
                "</DoubleAnimationUsingKeyFrames></Storyboard>"
            ),
            "easing_child": (
                '<Storyboard x:Key="Fuel Gauge">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Cell_2">'
                '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="1">'
                "<EasingDoubleKeyFrame.EasingFunction><BackEase/></EasingDoubleKeyFrame.EasingFunction>"
                "</EasingDoubleKeyFrame></DoubleAnimationUsingKeyFrames></Storyboard>"
            ),
            "non_kf_double_anim": (
                '<Storyboard x:Key="Fuel Gauge">'
                '<DoubleAnimation Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Cell_2" To="1"/>'
                "</Storyboard>"
            ),
            "dup_target_prop": (f'<Storyboard x:Key="Fuel Gauge">{good_track}{good_track}</Storyboard>'),
        }
        for label, sb_xml in bad_sbs.items():
            with self.subTest(case=label):
                self._assert_rejected(fixtures._page(ctrl + rects + self.gear, resources=sb_xml), label)

    def test_unsupported_tier3_props_and_tg_mismatches_and_singular_scale_fail_closed(self):
        ctrl = '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel Gauge}"/>'
        bar = (
            '<Rectangle x:Name="Bar" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="360" Width="30" Height="20" RenderTransformOrigin="0.5,0.5">'
            f"<Rectangle.RenderTransform>{_STD_TG}</Rectangle.RenderTransform></Rectangle>"
        )
        # Tier 3 properties (0 roster yield, omitted): Width, Height, Canvas.Left, Canvas.Top, Color.
        tier3_tracks = {
            "width": '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(FrameworkElement.Width)" Storyboard.TargetName="Bar"><EasingDoubleKeyFrame KeyTime="0:0:1" Value="40"/></DoubleAnimationUsingKeyFrames>',
            "height": '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="Height" Storyboard.TargetName="Bar"><EasingDoubleKeyFrame KeyTime="0:0:1" Value="40"/></DoubleAnimationUsingKeyFrames>',
            "left": '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(Canvas.Left)" Storyboard.TargetName="Bar"><EasingDoubleKeyFrame KeyTime="0:0:1" Value="520"/></DoubleAnimationUsingKeyFrames>',
            "top": '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(Canvas.Top)" Storyboard.TargetName="Bar"><EasingDoubleKeyFrame KeyTime="0:0:1" Value="350"/></DoubleAnimationUsingKeyFrames>',
            "color": '<ColorAnimationUsingKeyFrames Storyboard.TargetProperty="(Shape.Fill).(SolidColorBrush.Color)" Storyboard.TargetName="Bar"><EasingColorKeyFrame KeyTime="0:0:1" Value="#FF00FF00"/></ColorAnimationUsingKeyFrames>',
            # Wrong TransformGroup child index ([1] is SkewTransform, not ScaleTransform!)
            "wrong_tg_idx": f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_GROUP}[1].(ScaleTransform.ScaleX)" Storyboard.TargetName="Bar"><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/></DoubleAnimationUsingKeyFrames>',
        }
        for label, tr in tier3_tracks.items():
            with self.subTest(case=label):
                sb = f'<Storyboard x:Key="Fuel Gauge">{tr}</Storyboard>'
                self._assert_rejected(fixtures._page(ctrl + bar + self.gear, resources=sb), label)

        # Missing RenderTransform, duplicate ScaleTransform, named ScaleTransform, and Path RenderTransform!
        sb_sx = (
            f'<Storyboard x:Key="Fuel Gauge"><DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_SX}" Storyboard.TargetName="Bar">'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/></DoubleAnimationUsingKeyFrames></Storyboard>'
        )
        bad_nodes = {
            "missing_rt": '<Rectangle x:Name="Bar" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="360" Width="30" Height="20"/>',
            "dup_scale": (
                '<Rectangle x:Name="Bar" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="360" Width="30" Height="20">'
                "<Rectangle.RenderTransform><TransformGroup><ScaleTransform/><ScaleTransform/></TransformGroup></Rectangle.RenderTransform></Rectangle>"
            ),
            "named_tf": (
                '<Rectangle x:Name="Bar" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="360" Width="30" Height="20">'
                '<Rectangle.RenderTransform><TransformGroup><ScaleTransform x:Name="S"/></TransformGroup></Rectangle.RenderTransform></Rectangle>'
            ),
            "path_rt": (
                '<Path x:Name="Bar" Data="M0,0 L20,0 L20,20 Z" Stretch="Fill" Fill="#FFFF0000" Canvas.Left="510" Canvas.Top="360" Width="20" Height="20">'
                f"<Path.RenderTransform>{_STD_TG}</Path.RenderTransform></Path>"
            ),
            "dup_target_name": bar + bar,
        }
        for label, node_xml in bad_nodes.items():
            with self.subTest(case=label):
                self._assert_rejected(fixtures._page(ctrl + node_xml + self.gear, resources=sb_sx), label)

        # Singular ScaleY=0 on-crop fails closed during affine matrix evaluation!
        sb_zero_sy = (
            f'<Storyboard x:Key="Fuel Gauge"><DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{_SY}" Storyboard.TargetName="Bar">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="1"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="0"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        page_zero = fixtures._page(ctrl + bar + self.gear, resources=sb_zero_sy)
        self.assertEqual(dict(_fuel_t1(page_zero)["Bar"]), {"sy": 0.0})
        self.assertIsNone(fixtures._find(page_zero, self.sub, self.uv, self.ix, fonts=self.fonts))

        # Page with unkeyed Style (vis trigger sentinel) fails closed!
        unkeyed_style = '<Style TargetType="Rectangle"><Setter Property="Visibility" Value="Visible"/></Style>'
        sb_vis = (
            '<Storyboard x:Key="Fuel Gauge">'
            '<ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Bar">'
            '<DiscreteObjectKeyFrame KeyTime="0:0:1" Value="{x:Static Visibility.Visible}"/>'
            "</ObjectAnimationUsingKeyFrames></Storyboard>"
        )
        self._assert_rejected(
            fixtures._page(ctrl + bar + self.gear, resources=unkeyed_style + sb_vis), "page_unkeyed_style"
        )


if __name__ == "__main__":
    unittest.main()
