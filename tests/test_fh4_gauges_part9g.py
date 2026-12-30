"""FH4 digital dash Part 9G (Rank 5 Batches 5A + 5B + 5C) unit & fail-closed tests (#935).

Covers:
1. Batch 5A-2: Untargeted static Visibility="Hidden"/"Collapsed" leaves (Volt & tach paths),
   failing closed on active storyboard targets, bindings, or page Trigger/ControlTemplate/unkeyed Style.
2. Batch 5A-3: Strictly unreferenced keyed <Storyboard x:Key> exclusion (BMW_M3E92_08 pattern),
   failing closed on referenced, inline, or unrecognized controller storyboards.
3. Batch 5A-4: Dual-frame interval-bisection SAT for pure-rotation animated transforms
   (POR_CaymanGTS_15 pattern), failing closed on mid-arc intrusion and non-pure-rotation anims.
4. Batch 5A-5: Off-crop static bounded polygonal <Path> culling (MCL_MP412C_11 pattern),
   failing closed on curves/unsupported commands, Stretch="None", on-crop/miter intrusions, and targets.
5. Batch 5A-6: #AARRGGBB alpha folding & #RRGGBB brush color parsing (HON_CivicTypeR_15 #E1FFFFFF -> 225),
   failing closed on zero-alpha Foreground and malformed hex literals.
6. Batch 5B: Coexisting {Binding Gear} + {Binding AnalogGear} across all 7 gear states
   (LAM_GallardoLP570_11 pattern), zero BC3 overlaps, failing closed on duplicate Gear or overflow.
7. Batch 5C: Verified ForzaHorizon4.exe DigitalGaugeViewModel bindings (TachText, GAccelText,
   CurPlace, LapMax, MaxPlaces), proven _BINDING_SPECS bounds (FuelText, *LapTime, LapMin),
   confirmed unresolved typos (Odomenter, Tripmeter), and AUD_R8Plus_13 512x512 non-escalation.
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
from dsfforza.convert.fh4_gauges import geometry, resources, storyboards, tach

_GROUP = "(UIElement.RenderTransform).(TransformGroup.Children)"
_ROT = _GROUP + "[2].(RotateTransform.Angle)"
_TX = _GROUP + "[3].(TranslateTransform.X)"


class StaticHiddenLeavesTests(unittest.TestCase):
    def setUp(self):
        ha = t_9f._font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}

    def test_untargeted_hidden_and_collapsed_leaves_skipped_volt_and_tach(self):
        _, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 620.0, 400.0)
        hidden_leaves = (
            '<Rectangle x:Name="HidRect" Fill="Red" Canvas.Left="510" Canvas.Top="290" Width="80" Height="80" Visibility="Hidden"/>'
            '<Image x:Name="HidImg" Source="game:/media/cars/TEST/UI/missing.png" Canvas.Left="510" Canvas.Top="290" Width="80" Height="80" Visibility="Collapsed"/>'
            '<Path x:Name="HidPath" Data="M0,0 C10,20 30,40 50,0" Fill="Blue" Canvas.Left="510" Canvas.Top="290" Width="50" Height="50" Visibility="Hidden"/>'
            '<f:FastTextBlock x:Name="HidTxt" Text="{Binding UnknownField}" FontFamily="Horizon_A" Foreground="White" '
            'Canvas.Left="510" Canvas.Top="290" Width="80" FontSize="32" Visibility="Collapsed"/>'
        )
        gear = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="520" Canvas.Top="300" Width="80" FontSize="56"/>'
        )
        panel = fixtures._find(fixtures._page(hidden_leaves + gear), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(panel.gear.font, "Horizon_A")
        atlas._assert_zero_atlas_overlap(self, panel)

        # Also verify on FORZA_Dashboard tach path.
        sb = f'<Storyboard x:Key="Tach">{t_9e._vis_track("Led")}</Storyboard>'
        tach_body = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle x:Name="Led" Fill="#FF00FF00" Canvas.Left="520" Canvas.Top="310" Width="40" Height="40" Visibility="Hidden"/>'
            + hidden_leaves
        )
        panel_t = fixtures._find(fixtures._page(tach_body, resources=sb, max_rpm=8000), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel_t)
        self.assertIsNotNone(panel_t.tach)
        atlas._assert_zero_atlas_overlap(self, panel_t)

    def test_targeted_bound_or_trigger_page_hidden_leaf_fails_closed(self):
        _, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 620.0, 400.0)
        gear = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="520" Canvas.Top="300" Width="80" FontSize="56"/>'
        )
        # 1. Active storyboard targeting the hidden leaf -> rejected.
        sb = f'<Storyboard x:Key="Fuel">{t_9e._vis_track("HidRect")}</Storyboard>'
        body_sb = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel}"/>'
            '<Rectangle x:Name="HidRect" Fill="Red" Canvas.Left="510" Canvas.Top="290" Width="80" Height="80" Visibility="Hidden"/>'
            + gear
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_sb, resources=sb), sub, uv, ix, fonts=self.fonts))

        # 2. Bound Visibility attribute -> rejected.
        body_bind = (
            '<Rectangle x:Name="BindRect" Fill="Red" Canvas.Left="510" Canvas.Top="290" Width="80" Height="80" '
            'Visibility="{Binding FuelVis}"/>' + gear
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_bind), sub, uv, ix, fonts=self.fonts))

        # 3. Page with a Trigger / DataTrigger / unkeyed Style -> blocks static hidden skip -> rejected.
        for bad_res in (
            '<Style TargetType="Rectangle"><Setter Property="Visibility" Value="Visible"/></Style>',
            '<Style x:Key="S" TargetType="Rectangle"><Style.Triggers>'
            '<DataTrigger Binding="{Binding X}" Value="1"><Setter Property="Visibility" Value="Visible"/></DataTrigger>'
            "</Style.Triggers></Style>",
        ):
            with self.subTest(bad_res=bad_res):
                body = (
                    '<Rectangle x:Name="HidRect" Fill="Red" Canvas.Left="510" Canvas.Top="290" Width="80" Height="80" '
                    'Visibility="Hidden"/>' + gear
                )
                self.assertIsNone(
                    fixtures._find(fixtures._page(body, resources=bad_res), sub, uv, ix, fonts=self.fonts)
                )


class UnreferencedStoryboardTests(unittest.TestCase):
    def setUp(self):
        ha = t_9f._font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}

    def test_unreferenced_keyed_storyboards_excluded_and_referenced_still_rejected(self):
        # Mirrors BMW_M3E92_08: unreferenced Shift Lights Progress + Flash targeting Opacity="0" rects on-crop.
        _, sub, uv, ix = t_9e._island_mesh(520.0, 440.0, 720.0, 560.0)
        sb_unref = (
            '<Storyboard x:Key="Shift Lights Progress">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="One_Fill">'
            '<EasingDoubleKeyFrame KeyTime="0:0:0.2" Value="0"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:0.3" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
            '<Storyboard x:Key="Shift Lights Flash" RepeatBehavior="Forever">'
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="One_Fill">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="1"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:0.2" Value="0"/>'
            "</DoubleAnimationUsingKeyFrames></Storyboard>"
        )
        body = (
            '<Rectangle x:Name="One_Fill" Fill="#FFEB3F24" Canvas.Left="600" Canvas.Top="480" Width="10" Height="20" Opacity="0"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="540" Canvas.Top="450" Width="80" FontSize="56"/>'
        )
        panel = fixtures._find(fixtures._page(body, resources=sb_unref), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(panel.gear.font, "Horizon_A")
        atlas._assert_zero_atlas_overlap(self, panel)

        # Referencing via StoryboardController makes it active -> must fail closed!
        ctrl = '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Shift Lights Progress}"/>'
        self.assertIsNone(
            fixtures._find(fixtures._page(body + ctrl, resources=sb_unref), sub, uv, ix, fonts=self.fonts)
        )

        # Referencing via BeginStoryboard makes it active -> must fail closed!
        page_trig = fixtures._page(body, resources=sb_unref)
        page_trig.insert(
            1,
            ET.fromstring(
                '<Page.Triggers xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation">'
                '<EventTrigger RoutedEvent="FrameworkElement.Loaded">'
                '<BeginStoryboard Storyboard="{StaticResource Shift Lights Flash}"/>'
                "</EventTrigger></Page.Triggers>"
            ),
        )
        self.assertIsNone(fixtures._find(page_trig, sub, uv, ix, fonts=self.fonts))

        # Inline unkeyed Storyboard inside BeginStoryboard is NEVER excluded -> fails closed!
        page_inline = fixtures._page(body)
        page_inline.insert(
            1,
            ET.fromstring(
                '<Page.Triggers xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation">'
                '<EventTrigger RoutedEvent="FrameworkElement.Loaded"><BeginStoryboard>'
                '<Storyboard RepeatBehavior="Forever">'
                '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="One_Fill">'
                '<EasingDoubleKeyFrame KeyTime="0" Value="1"/></DoubleAnimationUsingKeyFrames>'
                "</Storyboard></BeginStoryboard></EventTrigger></Page.Triggers>"
            ),
        )
        self.assertIsNone(fixtures._find(page_inline, sub, uv, ix, fonts=self.fonts))

        # Unrecognized StoryboardController Target syntax disables unreferenced exclusion -> fails closed!
        bad_ctrl = '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{Binding DynSb}"/>'
        self.assertIsNone(
            fixtures._find(fixtures._page(body + bad_ctrl, resources=sb_unref), sub, uv, ix, fonts=self.fonts)
        )


class DualFrameRotationSatTests(unittest.TestCase):
    def test_pure_rotation_aabb_overlap_but_exact_disjoint_accepted_and_mid_arc_hit_rejected(self):
        # Mirrors POR_CaymanGTS_15: 188x188 Fuel_Fill_White at (827.5, 184.5), rto=(1, 1) (pivot (1015.5, 372.5)),
        # rotating [-18.485, +25.374]. Its global swept AABB extends down-left to x=755, y=452, overlapping
        # speed island [436, 420, 796, 528], yet at every angle the rotated square misses [436, 420, 796, 528]!
        box_n = (436, 420, 796, 528)
        tg = (1.0, 1.0, 0.0, 0.0, -18.485)
        rto = (1.0, 1.0)
        anim = {"rot": (-18.485, 25.374)}
        aabb = geometry._animated_box_aabb(827.5, 184.5, 188.0, 188.0, tg, rto, anim)
        assert aabb is not None
        # Confirm naive AABB DOES overlap box_n (proving dual-frame SAT is doing the work!).
        self.assertLess(aabb[0], box_n[2])
        self.assertGreater(aabb[3], box_n[1])
        self.assertTrue(geometry._animated_outside(827.5, 184.5, 188.0, 188.0, tg, rto, anim, box_n))

        # Mid-arc intrusion: bar at pivot (200, 200) of length 100 rotating [-45, +45] misses box at both
        # endpoints (-45 deg -> y<=130, +45 deg -> y>=270), yet crosses box (270, 190, 310, 210) at 0 deg -> False!
        bar_tg = (1.0, 1.0, 0.0, 0.0, -45.0)
        bar_anim = {"rot": (-45.0, 45.0)}
        self.assertFalse(
            geometry._animated_outside(200.0, 196.0, 100.0, 8.0, bar_tg, (0.0, 0.5), bar_anim, (270, 190, 310, 210))
        )

        # Non-pure-rotation anim (rot + tx) must NOT invoke pure-rotation SAT -> rejected when AABB overlaps!
        mixed_anim = {"rot": (-18.485, 25.374), "tx": (0.0, 0.0)}
        self.assertFalse(geometry._animated_outside(827.5, 184.5, 188.0, 188.0, tg, rto, mixed_anim, box_n))

        # With invertible parent_m (translated parent canvas), dual-frame SAT still proves disjointness!
        parent_m = geometry._trans_2d(830.0, 168.0)
        self.assertTrue(geometry._animated_outside(-2.5, 16.5, 188.0, 188.0, tg, rto, anim, box_n, parent_m=parent_m))


class StaticBoundedPathCullingTests(unittest.TestCase):
    def setUp(self):
        ha = t_9f._font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}

    def test_mcl_mp412c_bounded_off_crop_path_culled_and_hazards_fail_closed(self):
        # Island x=[456, 552], y=[232, 336]; MCL_MP412C_11 Line1 at x=[67..255], y=[439..442].
        _, sub, uv, ix = t_9e._island_mesh(456.0, 232.0, 552.0, 336.0)
        gear = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="464" Canvas.Top="250" Width="80" FontSize="56"/>'
        )
        ok_path = (
            '<Path x:Name="Line1" Data="M67.498155,438 L252.17152,438" Height="3" Canvas.Left="67" '
            'Stretch="Fill" Canvas.Top="439" Width="188" StrokeThickness="3" Stroke="#FFCEC2EA"/>'
        )
        panel = fixtures._find(fixtures._page(ok_path + gear), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(panel.gear.font, "Horizon_A")
        atlas._assert_zero_atlas_overlap(self, panel)

        # Stretch="Uniform" off-crop also passes.
        uniform_path = ok_path.replace('Stretch="Fill"', 'Stretch="Uniform"')
        self.assertIsNotNone(fixtures._find(fixtures._page(uniform_path + gear), sub, uv, ix, fonts=self.fonts))

        # Fail-closed negative controls:
        bad_paths = (
            # Stretch="None" or omitted Stretch or UniformToFill
            ok_path.replace('Stretch="Fill"', 'Stretch="None"'),
            ok_path.replace('Stretch="Fill"', ""),
            ok_path.replace('Stretch="Fill"', 'Stretch="UniformToFill"'),
            # Curve commands (C / Q / A) or malformed Data
            ok_path.replace("M67.498155,438 L252.17152,438", "M0,0 C10,20 30,40 50,0"),
            ok_path.replace("M67.498155,438 L252.17152,438", "M0,0 Q10,20 30,0"),
            ok_path.replace("M67.498155,438 L252.17152,438", "M0,0 L10"),
            # On-crop Path
            '<Path Data="M0,0 L40,0" Height="4" Canvas.Left="460" Canvas.Top="260" Width="40" Stretch="Fill" Stroke="White" StrokeThickness="2"/>',
            # StrokeThickness/2 overhang enters crop (x1=454 + 4/2 = 456 > 452 crop ox)
            '<Path Data="M0,0 L40,0" Height="4" Canvas.Left="414" Canvas.Top="260" Width="40" Stretch="Fill" Stroke="White" StrokeThickness="8"/>',
            # Closed polyline with Miter join (10x miter pad = 20 px reaches crop from x1=445)
            '<Path Data="M0,0 L40,0 L20,20 Z" Height="20" Canvas.Left="405" Canvas.Top="260" Width="40" Stretch="Fill" Stroke="White" StrokeThickness="4"/>',
            # Unsupported StrokeDashArray attribute
            ok_path.replace('StrokeThickness="3"', 'StrokeThickness="3" StrokeDashArray="2 2"'),
        )
        for idx, bad in enumerate(bad_paths):
            with self.subTest(case=idx):
                self.assertIsNone(fixtures._find(fixtures._page(bad + gear), sub, uv, ix, fonts=self.fonts))

        # Storyboard-targeted off-crop Path must fail closed!
        sb_path = (
            '<Storyboard x:Key="MovePath"><DoubleAnimation Storyboard.TargetName="Line1" '
            'Storyboard.TargetProperty="(UIElement.Opacity)" To="0"/></Storyboard>'
        )
        ctrl = '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource MovePath}"/>'
        self.assertIsNone(
            fixtures._find(fixtures._page(ok_path + gear + ctrl, resources=sb_path), sub, uv, ix, fonts=self.fonts)
        )


class BrushAlphaColorTests(unittest.TestCase):
    def setUp(self):
        ha = t_9f._font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}

    def test_aarrggbb_and_rrggbb_parsing_and_civic_e1ffffff_blending(self):
        self.assertEqual(resources._xaml_colour_alpha("#E1FFFFFF"), ((255, 255, 255), 0xE1 / 255.0))
        self.assertEqual(resources._xaml_colour_alpha("#b0d400"), ((0xB0, 0xD4, 0x00), 1.0))
        self.assertEqual(resources._xaml_colour("#b0d400"), (0xB0, 0xD4, 0x00))
        self.assertIsNone(resources._xaml_colour("#E1FFFFFF"))
        for bad in ("#12345", "#GGGGGG", "#123456789", "Red", None, ""):
            self.assertIsNone(resources._xaml_colour_alpha(bad), bad)

        # HON_CivicTypeR_15 pattern: Foreground="#E1FFFFFF" over black -> peak RGB == 225.
        _, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 620.0, 400.0)
        body = (
            '<Rectangle Fill="#80FF0000" Canvas.Left="500" Canvas.Top="280" Width="120" Height="120"/>'
            '<Rectangle Fill="#000000" Canvas.Left="500" Canvas.Top="280" Width="120" Height="120"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="#E1FFFFFF" '
            'TextAlignment="Center" Canvas.Left="520" Canvas.Top="300" Width="80" FontSize="56"/>'
        )
        panel = fixtures._find(fixtures._page(body), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(int(panel.gear.tiles[1][..., 0].max()), 225)
        atlas._assert_zero_atlas_overlap(self, panel)

        # Translucent Rectangle Fill (#80FF0000) over black -> 128 on interior background corner!
        body_rect = (
            '<Rectangle Fill="#80FF0000" Canvas.Left="500" Canvas.Top="280" Width="120" Height="120"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="520" Canvas.Top="300" Width="80" FontSize="56"/>'
        )
        panel_r = fixtures._find(fixtures._page(body_rect), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel_r)
        self.assertEqual(tuple(panel_r.gear.tiles[0][5, 5]), (128, 0, 0))

        # Zero-alpha Foreground (#00FFFFFF) must fail closed (never claim invisible live channel).
        body_zero = body.replace('Foreground="#E1FFFFFF"', 'Foreground="#00FFFFFF"')
        self.assertIsNone(fixtures._find(fixtures._page(body_zero), sub, uv, ix, fonts=self.fonts))


class CoexistingGearAnalogGearTests(unittest.TestCase):
    def setUp(self):
        ha = t_9f._font_with_metrics("Horizon_A", 1799, 463, 2048)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha}

    def test_gallardo_coexisting_gear_and_analog_gear_composite_and_3d_bind(self):
        # Mirrors LAM_GallardoLP570_11: 215x302 island containing ExternalTemp (y=415),
        # Text_Gear (y=486, Horizon_A), and Gear_Analog (y=558..616, Gear1..Gear6).
        sec, sub, uv, ix = t_9e._island_mesh(530.0, 315.0, 745.0, 616.0)
        sb_tracks = []
        rects = []
        for idx, g_num in enumerate((1, 2, 3, 4, 5, 6)):
            t_on = idx * 0.2
            kfs = []
            if idx > 0:
                kfs.append(f'<EasingDoubleKeyFrame KeyTime="0:0:{max(0.0, t_on - 0.2):.1f}" Value="0"/>')
            kfs.append(f'<EasingDoubleKeyFrame KeyTime="0:0:{t_on:.1f}" Value="1"/>')
            if g_num < 6:
                kfs.append(f'<EasingDoubleKeyFrame KeyTime="0:0:{t_on + 0.2:.1f}" Value="0"/>')
            sb_tracks.append(
                f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Gear{g_num}">'
                + "".join(kfs)
                + "</DoubleAnimationUsingKeyFrames>"
            )
            op_attr = 'Opacity="0"' if g_num > 1 else ""
            rects.append(
                f'<Rectangle x:Name="Gear{g_num}" Fill="#FFEE091E" Canvas.Left="{550 + idx * 30}" Canvas.Top="560" '
                f'Width="20" Height="40" {op_attr}/>'
            )
        sb = f'<Storyboard x:Key="Gear Analog">{"".join(sb_tracks)}</Storyboard>'
        body = (
            '<f:StoryboardController SeekPct="{Binding AnalogGear}" Target="{StaticResource Gear Analog}"/>'
            '<f:FastTextBlock Text="{Binding ExternalTemp}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Right" Canvas.Left="540" Canvas.Top="400" Width="120" FontSize="32"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="700" Canvas.Top="486" Width="36" FontSize="28"/>' + "".join(rects)
        )
        page = fixtures._page(body, resources=sb, min_gear=1, max_gear=6)
        panel = fixtures._find(page, sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (1024, 1024))
        self.assertEqual(len(panel.composites), 1)
        comp = panel.composites[0]
        self.assertIsNotNone(comp.gear)
        self.assertEqual(comp.gear.font, "Horizon_A")
        self.assertEqual(comp.gear.scale, 1.0)
        # All 7 gear states (R, 1..6) must be distinct (R vs 1 differ via Text_Gear even though SeekPct clamps at 0!).
        self.assertEqual(len({t.tobytes() for t in comp.gear.tiles}), 7)
        # Verify AnalogGear highlight moves across gears 1..6 AND Text_Gear updates at y=486..514.
        self.assertGreater(int(comp.gear.tiles[1][565 - comp.gear.oy, 560 - comp.gear.ox, 0]), 200)
        self.assertEqual(int(comp.gear.tiles[6][565 - comp.gear.oy, 560 - comp.gear.ox, 0]), 0)
        self.assertGreater(int(comp.gear.tiles[6][565 - comp.gear.oy, 710 - comp.gear.ox, 0]), 200)
        atlas._assert_zero_atlas_overlap(self, panel)

        fit = CockpitFit(None, {}, (0.0, 0.0, 1.5), (), "", {}, {}, {})
        bound = panel.bind(fit, cull_sections([sec], {(0, 0): {0, 1}}))
        self.assertIsNotNone(bound.digital_plan)
        self.assertGreater(bound.digital, 0)

        # Fail closed when a non-DSF text overlaps the combined Gear + AnalogGear cutout!
        bad_body = body.replace('Canvas.Top="400"', 'Canvas.Top="500"')
        self.assertIsNone(
            fixtures._find(
                fixtures._page(bad_body, resources=sb, min_gear=1, max_gear=6), sub, uv, ix, fonts=self.fonts
            )
        )


class Batch5CBindingsAndR8DeferTests(unittest.TestCase):
    def setUp(self):
        ha = t_9f._font_with_metrics("Horizon_A", 1799, 463, 2048)
        dg4 = t_9f._font_with_metrics("DG4_PF_Ronda_Seven", 1375, 253, 1000, ascent_f=1.375)
        self.fonts = {"Horizon_A": ha, "DG1_Arial": ha, "DG4_PF_Ronda_Seven": dg4}

    def test_verified_5c_bindings_skip_disjoint_and_reject_overlap(self):
        _, sub, uv, ix = t_9e._island_mesh(400.0, 200.0, 860.0, 500.0)
        gear = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="430" Canvas.Top="240" Width="80" FontSize="56"/>'
        )
        # Disjoint verified 5C bindings on the same island all pass cleanly.
        disjoint = (
            '<f:FastTextBlock Text="{Binding TachText}" FontFamily="Horizon_A" Foreground="White" TextAlignment="Right" Canvas.Left="680" Canvas.Top="240" Width="120" FontSize="28"/>'
            '<f:FastTextBlock Text="{Binding GAccelText}" FontFamily="Horizon_A" Foreground="White" TextAlignment="Right" Canvas.Left="680" Canvas.Top="280" Width="120" FontSize="28"/>'
            '<f:FastTextBlock Text="{Binding CurPlace}" FontFamily="Horizon_A" Foreground="White" TextAlignment="Right" Canvas.Left="680" Canvas.Top="320" Width="60" FontSize="28"/>'
            '<f:FastTextBlock Text="{Binding MaxPlaces}" FontFamily="Horizon_A" Foreground="White" TextAlignment="Left" Canvas.Left="760" Canvas.Top="320" Width="60" FontSize="28"/>'
            '<f:FastTextBlock Text="{Binding LapMin}" FontFamily="Horizon_A" Foreground="White" TextAlignment="Right" Canvas.Left="680" Canvas.Top="360" Width="60" FontSize="28"/>'
            '<f:FastTextBlock Text="{Binding LapMax}" FontFamily="Horizon_A" Foreground="White" TextAlignment="Left" Canvas.Left="760" Canvas.Top="360" Width="60" FontSize="28"/>'
            '<f:FastTextBlock Text="{Binding FuelText}" FontFamily="Horizon_A" Foreground="White" TextAlignment="Right" Canvas.Left="680" Canvas.Top="400" Width="120" FontSize="28"/>'
            '<f:FastTextBlock Text="{Binding CurLapTime}" FontFamily="Horizon_A" Foreground="White" TextAlignment="Right" Canvas.Left="640" Canvas.Top="440" Width="200" FontSize="28"/>'
        )
        panel = fixtures._find(fixtures._page(gear + disjoint), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        atlas._assert_zero_atlas_overlap(self, panel)

        # Overlapping FuelText / TachText / CurLapTime / GAccelText into the Gear BC3 box must fail closed!
        for bname in ("{Binding FuelText}", "{Binding TachText}", "{Binding CurLapTime}", "{Binding GAccelText}"):
            with self.subTest(binding=bname):
                overlap = (
                    f'<f:FastTextBlock Text="{bname}" FontFamily="Horizon_A" Foreground="White" '
                    'TextAlignment="Right" Canvas.Left="400" Canvas.Top="250" Width="100" FontSize="28"/>'
                )
                self.assertIsNone(fixtures._find(fixtures._page(gear + overlap), sub, uv, ix, fonts=self.fonts))

    def test_confirmed_unresolved_typos_blank_and_targeted_typo_rejected(self):
        # Mirrors BEN_ContinentalSS_17: {Binding Odomenter} and {Binding Tripmeter} paint zero pixels.
        _, sub, uv, ix = t_9e._island_mesh(480.0, 260.0, 660.0, 440.0)
        gear = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="520" Canvas.Top="300" Width="80" FontSize="56"/>'
        )
        typos = (
            '<f:FastTextBlock x:Name="BadOdo" Text="{Binding Odomenter}" FontFamily="Horizon_A" Foreground="White" '
            'Canvas.Left="500" Canvas.Top="310" Width="120" FontSize="28"/>'
            '<f:FastTextBlock x:Name="BadTrip" Text="{Binding Tripmeter}" FontFamily="Horizon_A" Foreground="White" '
            'Canvas.Left="500" Canvas.Top="350" Width="120" FontSize="28"/>'
        )
        panel = fixtures._find(fixtures._page(gear + typos), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        atlas._assert_zero_atlas_overlap(self, panel)

        # Storyboard-targeted typo must still fail closed!
        sb = (
            '<Storyboard x:Key="Anim"><DoubleAnimation Storyboard.TargetName="BadOdo" '
            'Storyboard.TargetProperty="(UIElement.Opacity)" To="0.5"/></Storyboard>'
        )
        ctrl = '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Anim}"/>'
        self.assertIsNone(
            fixtures._find(fixtures._page(gear + typos + ctrl, resources=sb), sub, uv, ix, fonts=self.fonts)
        )

    def test_r8_tall_gear_island_stays_512x512_at_native_scale(self):
        # Mirrors AUD_R8Plus_13: 144x214 island with BestLapTime + compact DG4_PF_Ronda_Seven gear.
        # Because 214 > 1024/7, 512x512 defers whole-island 0.30x gear and tight-slices at 1.0x on 512x512.
        _, sub, uv, ix = t_9e._island_mesh(568.0, 333.0, 711.0, 546.0)
        body = (
            '<f:FastTextBlock Text="{Binding BestLapTime}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Right" Canvas.Left="538" Canvas.Top="450" Width="160" FontSize="21.333"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="DG4_PF_Ronda_Seven" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="620" Canvas.Top="508" Width="40" FontSize="21.333"/>'
        )
        panel = fixtures._find(fixtures._page(body), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (512, 512))
        self.assertEqual(len(panel.composites), 1)
        self.assertEqual(panel.composites[0].comp_scale, 1.0)
        self.assertEqual(panel.composites[0].gear.scale, 1.0)
        atlas._assert_zero_atlas_overlap(self, panel)

    def test_line_height_and_static_fuel_remain_deferred(self):
        # Verify LineHeight (NO-GO) and animated {Binding Fuel} on-crop (Part 9H / 5D) remain blocked.
        _, sub, uv, ix = t_9e._island_mesh(500.0, 280.0, 620.0, 400.0)
        lh = (
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="520" Canvas.Top="300" Width="80" FontSize="56" LineHeight="40"/>'
        )
        self.assertIsNone(fixtures._find(fixtures._page(lh), sub, uv, ix, fonts=self.fonts))

        sb_fuel = f'<Storyboard x:Key="Fuel">{t_9e._vis_track("FuelBar")}</Storyboard>'
        body_fuel = (
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource Fuel}"/>'
            '<Rectangle x:Name="FuelBar" Fill="White" Canvas.Left="510" Canvas.Top="360" Width="40" Height="20" Visibility="Hidden"/>'
            '<f:FastTextBlock Text="{Binding Gear}" FontFamily="Horizon_A" Foreground="White" '
            'TextAlignment="Center" Canvas.Left="520" Canvas.Top="290" Width="80" FontSize="48"/>'
        )
        self.assertIsNone(fixtures._find(fixtures._page(body_fuel, resources=sb_fuel), sub, uv, ix, fonts=self.fonts))

    def test_transformed_tach_root_canvas_partial_bg_emits_9tuple_and_renders(self):
        # Regression: _paint_tach_root_bg must emit a 9-tuple stroked_rect matching _apply_static_op_srgb
        # and _static_op_edram_rgba when a transformed root Canvas partially covers a tach island crop.
        _, sub, uv, ix = t_9e._island_mesh(600.0, 280.0, 700.0, 400.0)
        sb = f'<Storyboard x:Key="Tach">{t_9e._vis_track("Led0")}</Storyboard>'
        xml = (
            f"<Page {fixtures._NS}>"
            f'<Page.Resources><local:DigitalGaugeConfig x:Key="Cfg" MaxRpm="8000" UseMPH="True"/>{sb}</Page.Resources>'
            '<Canvas x:Name="LayoutRoot" Background="#402010" Width="1280" Height="720">'
            '<Canvas.RenderTransform><ScaleTransform ScaleX="0.5" ScaleY="1"/></Canvas.RenderTransform>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
            '<Rectangle x:Name="Led0" Fill="#00FF00" Canvas.Left="1220" Canvas.Top="300" Width="40" Height="30" Visibility="Hidden"/>'
            "</Canvas></Page>"
        )
        panel = fixtures._find(ET.fromstring(xml), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        base = panel.tach.bases[0].pixels
        self.assertEqual(tuple(base[10, 10]), (64, 32, 16))
        self.assertEqual(tuple(base[10, -10]), (0, 0, 0))
        atlas._assert_zero_atlas_overlap(self, panel)

        # Also exercise _apply_static_op_srgb and _static_op_edram_rgba directly on the 9-tuple payload.
        op_data = ("stroked_rect", (64, 32, 16), None, 0.0, np.eye(3, dtype=np.float64), 40.0, 40.0, 1.0, 0.0)
        buf = np.zeros((32, 32, 3), dtype=np.uint8)
        self.assertTrue(tach._apply_static_op_srgb(buf, op_data, (0, 0, 32, 32), (0, 0, 32, 32), 1.0))
        self.assertEqual(tuple(buf[5, 5]), (64, 32, 16))
        edram = tach._static_op_edram_rgba(op_data, (0, 0, 32, 32), 1.0)
        self.assertIsNotNone(edram)
        self.assertAlmostEqual(float(edram[1][5, 5]), 1.0, places=5)

    def test_unreferenced_sb_and_rot_sat_hardening_guards(self):
        # ResourceKey= syntax inside {StaticResource ...} must be recognized as referenced.
        sb = f'<Storyboard x:Key="Keep">{t_9e._vis_track("X")}</Storyboard>'
        xml_rk = (
            '<Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
            'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" '
            'xmlns:f="clr-namespace:Forza.UI;assembly=Forza">'
            f"<Page.Resources>{sb}</Page.Resources>"
            '<Canvas Width="1280" Height="720">'
            '<f:StoryboardController SeekPct="{Binding Fuel}" Target="{StaticResource ResourceKey=Keep}"/>'
            "</Canvas></Page>"
        )
        self.assertEqual(storyboards._unreferenced_storyboard_ids(ET.fromstring(xml_rk)), set())

        # Element-syntax <StaticResource/> or property-element *.Storyboard must bail out fail-closed.
        for extra in (
            '<StaticResource ResourceKey="Keep"/>',
            "<BeginStoryboard><BeginStoryboard.Storyboard><Storyboard/></BeginStoryboard.Storyboard></BeginStoryboard>",
        ):
            xml_bail = (
                '<Page xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
                'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">'
                f'<Page.Resources>{sb}<Storyboard x:Key="Orphan">{t_9e._vis_track("Y")}</Storyboard></Page.Resources>'
                f'<Canvas Width="1280" Height="720">{extra}</Canvas></Page>'
            )
            self.assertEqual(storyboards._unreferenced_storyboard_ids(ET.fromstring(xml_bail)), set())

        # Overflowing inverse matrix (det=1e-10 > 1e-12, inv[0,2]=-inf) must hit non-finite guard and return None.
        huge = np.array([[1e-5, 0.0, 1e308], [0.0, 1e-5, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        self.assertIsNone(geometry._rot_sat_box_rel((0, 0, 10, 10), 0.0, 0.0, huge))


if __name__ == "__main__":
    unittest.main()
