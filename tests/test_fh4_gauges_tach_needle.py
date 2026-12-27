"""Unit tests for #935 Part 8C: single-track linear 2D rotating `{Binding Tach}` needles."""

from __future__ import annotations

import math
import unittest
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import numpy as np

from dsfforza.convert import cockpit, digital_dash
from dsfforza.convert import fh4_gauges as gauges
from dsfforza.convert.cockpit.geometry import GAUGE_IDS, GAUGE_UNITS, CockpitFit
from dsfforza.convert.cockpit.visibility import cull_sections
from dsfforza.convert.fh4_gauges.needle import _TACH_NEEDLE_SOURCE
from dsfforza.formats import carbin

_NS = (
    'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
    'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" '
    'xmlns:f="clr-namespace:ForzaUI"'
)


def _make_needle_sprite(*, width: int = 24, height: int = 120) -> np.ndarray:
    """Premultiplied sRGB needle sprite: opaque hub near bottom, red pointer toward top."""
    spr = np.zeros((height, width, 4), dtype=np.uint8)
    cx = width // 2
    for y in range(10, height - 10):
        half_w = 2 if y < height // 2 else 4
        spr[y, cx - half_w : cx + half_w] = (230, 35, 25, 255)
    yy, xx = np.mgrid[0:height, 0:width]
    r2 = (xx - (cx - 0.5)) ** 2 + (yy - (height - 24.0)) ** 2
    spr[r2 <= 8**2] = (40, 40, 45, 255)
    return spr


def _make_planar_mesh(xy: np.ndarray, ix: np.ndarray, *, z_bump: float = 0.0, mirror_x: bool = False):
    """Build a 3D planar (or bumped) carbin.Section matching 1280x720 Canvas `xy`."""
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


def _horizon_a_font() -> gauges._Font:
    glyphs: dict[str, gauges._Glyph] = {}
    for idx, ch in enumerate("0123456789R.,:-+ /DNP"):
        x0 = 0.54 + 0.02 * (idx % 5)
        y0 = 0.05 + 0.08 * (idx // 5)
        tri_a = np.array([[x0, y0, 0.0, 1.0], [x0 + 0.16, y0, 0.0, 1.0], [x0 + 0.16, y0 + 0.22, 0.0, 1.0]])
        tri_b = np.array([[x0, y0, 0.0, 1.0], [x0 + 0.16, y0 + 0.22, 0.0, 1.0], [x0, y0 + 0.22, 0.0, 1.0]])
        glyphs[ch] = gauges._Glyph(0.45, np.stack([tri_a, tri_b]))
    return gauges._Font("Horizon_A", 0.87841796875, glyphs, set())


def _fake_vo3d(gears: int = 6) -> bytes:
    from dsfforza.build.handling import VO3D

    params = {275: -3.5, 282: float(gears)}
    for i in range(gears):
        params[276 + i] = 3.0 - 0.3 * i
    return VO3D(1, params).build()


def _find_archive(
    page: ET.Element,
    sub: carbin.SubSection,
    uv: np.ndarray,
    ix: np.ndarray,
    images: dict[str, np.ndarray],
    *,
    fonts: gauges._Font | dict[str, gauges._Font] | None = None,
):
    with ZipFile(BytesIO(), "w") as z:
        z.writestr("UI/TEST.xaml", ET.tostring(page, encoding="utf-8"))
        for name in images:
            z.writestr(f"UI/{name}.swatchbin", name.encode())
        data = {name.encode(): rgba for name, rgba in images.items()}
        with patch.object(gauges, "_swatch", side_effect=lambda _, blob, _fmt: data[blob]):
            return gauges.find({}, z, "TEST", [("interior", sub, uv, ix.ravel())], font=fonts)


class TachNeedleParseTests(unittest.TestCase):
    """Storyboard parsing and strict fail-closed validation for `{Binding Tach}` rotating needles."""

    @staticmethod
    def _make_sb_page(
        *,
        max_rpm: str = 'MaxRpm="8000"',
        kfs: str = "",
        sb_attrs: str = "",
        tr_attrs: str = "",
        extra_tracks: str = "",
        extra_sbs: str = "",
        extra_ctrls: str = "",
        target_name: str = "Tach_Needle",
        prop: str = "(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)",
    ) -> ET.Element:
        if not kfs:
            kfs = '<EasingDoubleKeyFrame KeyTime="0" Value="-120.329"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="120.524"/>'
        return ET.fromstring(f"""
            <Page {_NS}>
              <Page.Resources>
                <f:DigitalGaugeConfig x:Key="Cfg" {max_rpm}/>
                <Storyboard x:Key="Tach" {sb_attrs}>
                  <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{prop}" Storyboard.TargetName="{target_name}" {tr_attrs}>
                    {kfs}
                  </DoubleAnimationUsingKeyFrames>
                  {extra_tracks}
                </Storyboard>
                {extra_sbs}
              </Page.Resources>
              <Canvas Width="1280" Height="720">
                <f:StoryboardController SeekPct="{{Binding Tach}}" Target="{{StaticResource Tach}}"/>
                {extra_ctrls}
              </Canvas>
            </Page>
        """)

    def test_parses_linear_two_key_three_key_wrapped_and_float_integer_max_rpm(self):
        # Standard 2-key linear (REN_AlpineA110_17).
        plan = gauges._parse_tach_needle(self._make_sb_page())
        self.assertIsNotNone(plan)
        self.assertEqual(plan.family, "tach")
        self.assertEqual(plan.target_name, "Tach_Needle")
        self.assertEqual(plan.max_rpm, 8000)
        self.assertEqual((plan.a0, plan.a1), (-120.329, 120.524))

        # Float-formatted integer MaxRpm="6000.0" (MER_ProjectEAT_17) + wrapped angles (aud_r8v10plus_16).
        wrapped_kfs = (
            '<EasingDoubleKeyFrame KeyTime="0" Value="-472.047"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="-247.99"/>'
        )
        plan_w = gauges._parse_tach_needle(self._make_sb_page(max_rpm='MaxRpm="6000.0"', kfs=wrapped_kfs))
        self.assertIsNotNone(plan_w)
        self.assertEqual(plan_w.max_rpm, 6000)
        self.assertEqual((plan_w.a0, plan_w.a1), (-472.047, -247.99))

        # Collinear 3-key linear.
        three_kfs = (
            '<LinearDoubleKeyFrame KeyTime="0" Value="-120"/>'
            '<LinearDoubleKeyFrame KeyTime="0:0:0.5" Value="0"/>'
            '<LinearDoubleKeyFrame KeyTime="0:0:1" Value="120"/>'
        )
        plan_3 = gauges._parse_tach_needle(self._make_sb_page(kfs=three_kfs))
        self.assertIsNotNone(plan_3)
        self.assertEqual((plan_3.a0, plan_3.a1), (-120.0, 120.0))

    def test_coexists_with_pure_vis_op_shift_lights_controller(self):
        shift_sb = """
            <Storyboard x:Key="Shift Lights Progress">
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="LED_1">
                <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.8" Value="{x:Static Visibility.Visible}"/>
              </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        shift_ctrl = (
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Shift Lights Progress}"/>'
        )
        plan = gauges._parse_tach_needle(self._make_sb_page(extra_sbs=shift_sb, extra_ctrls=shift_ctrl))
        self.assertIsNotNone(plan)
        self.assertEqual(plan.sb_key, "Tach")
        self.assertEqual(plan.target_name, "Tach_Needle")

        # If the second {Binding Tach} storyboard has a RotateTransform track (ATS_GT_18 style), fail closed.
        bad_shift_sb = """
            <Storyboard x:Key="Shift Lights Progress">
              <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)" Storyboard.TargetName="Tach_1">
                <EasingDoubleKeyFrame KeyTime="0" Value="0"/>
                <EasingDoubleKeyFrame KeyTime="0:0:1" Value="90"/>
              </DoubleAnimationUsingKeyFrames>
            </Storyboard>
        """
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(extra_sbs=bad_shift_sb, extra_ctrls=shift_ctrl)))

        # If Shift Lights Progress also touches Tach_Needle, fail closed.
        conflict_sb = shift_sb.replace('TargetName="LED_1"', 'TargetName="Tach_Needle"')
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(extra_sbs=conflict_sb, extra_ctrls=shift_ctrl)))

    def test_rejects_nonlinear_clamped_easing_spline_multitrack_and_invalid_max_rpm(self):
        # Clamped top hold (AST_DB11_17: 0 -> -120, 0.92 -> 120, 1.0 -> 120).
        clamped = (
            '<EasingDoubleKeyFrame KeyTime="0" Value="-120.209"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:0.92" Value="120.118"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="120.118"/>'
        )
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(kfs=clamped)))

        # Non-linear interior keyframe (REN_MeganeRS_18 style).
        nonlin = (
            '<EasingDoubleKeyFrame KeyTime="0" Value="-131.454"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:0.5" Value="2.5"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="132.214"/>'
        )
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(kfs=nonlin)))

        # Spline, Discrete, and EasingFunction child / attribute.
        spline = '<SplineDoubleKeyFrame KeyTime="0" Value="0"/><SplineDoubleKeyFrame KeyTime="0:0:1" Value="180" KeySpline="0.2,0,0.8,1"/>'
        discrete = (
            '<DiscreteDoubleKeyFrame KeyTime="0" Value="0"/><DiscreteDoubleKeyFrame KeyTime="0:0:1" Value="180"/>'
        )
        eased = (
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/>'
            '<EasingDoubleKeyFrame KeyTime="0:0:1" Value="180">'
            "<EasingDoubleKeyFrame.EasingFunction><CubicEase/></EasingDoubleKeyFrame.EasingFunction>"
            "</EasingDoubleKeyFrame>"
        )
        for bad_kfs in (spline, discrete, eased):
            self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(kfs=bad_kfs)))

        # Multi-track composite storyboard (DOD_ViperACR_16 / LAM_AventadorJ_12).
        extra_tr = (
            '<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Opacity)" Storyboard.TargetName="Redline_Glow">'
            '<EasingDoubleKeyFrame KeyTime="0" Value="0"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="1"/>'
            "</DoubleAnimationUsingKeyFrames>"
        )
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(extra_tracks=extra_tr)))

        # Invalid MaxRpm values.
        for bad_rpm in ("", 'MaxRpm="0"', 'MaxRpm="-8000"', 'MaxRpm="8000.5"', 'MaxRpm="70000"', 'MaxRpm="nan"'):
            self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(max_rpm=bad_rpm)), bad_rpm)

        # Zero sweep, wrong timing, non-single-play, conflicting storyboard.
        zero_sw = '<EasingDoubleKeyFrame KeyTime="0" Value="45"/><EasingDoubleKeyFrame KeyTime="0:0:1" Value="45"/>'
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(kfs=zero_sw)))
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(sb_attrs='RepeatBehavior="Forever"')))
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(sb_attrs='AutoReverse="True"')))
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(sb_attrs='Duration="0:0:2"')))
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(tr_attrs='IsAdditive="True"')))
        other_sb = (
            '<Storyboard x:Key="StartUp">'
            '<DoubleAnimation Storyboard.TargetName="Tach_Needle" Storyboard.TargetProperty="(UIElement.Opacity)" To="1"/>'
            "</Storyboard>"
        )
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(extra_sbs=other_sb)))

    def test_rejects_shared_storyboard_across_multiple_controllers(self):
        # AnalogSpeed + Tach sharing the same {StaticResource Tach} storyboard must fail closed on both parsers.
        shared_speed_ctrl = '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource Tach}"/>'
        page_sp_tach = self._make_sb_page(max_rpm='MaxRpm="8000" MaxSpeed="100"', extra_ctrls=shared_speed_ctrl)
        self.assertIsNone(gauges._parse_tach_needle(page_sp_tach))
        self.assertIsNone(gauges._parse_analog_speed(page_sp_tach))

        # Tach + AnalogGear sharing the same {StaticResource Tach} storyboard must fail closed.
        shared_gear_ctrl = '<f:StoryboardController SeekPct="{Binding AnalogGear}" Target="{StaticResource Tach}"/>'
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(extra_ctrls=shared_gear_ctrl)))

        # Duplicate {Binding Tach} controller pointing to the same {StaticResource Tach} must fail closed.
        dup_tach_ctrl = '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
        self.assertIsNone(gauges._parse_tach_needle(self._make_sb_page(extra_ctrls=dup_tach_ctrl)))

        # AnalogSpeed + AnalogGear sharing {StaticResource Speedo Analog} must fail closed on _parse_analog_speed.
        speed_page = ET.fromstring(f"""
            <Page {_NS}>
              <Page.Resources>
                <f:DigitalGaugeConfig x:Key="Cfg" MaxSpeed="100" MinGear="-1" MaxGear="6"/>
                <Storyboard x:Key="Speedo Analog">
                  <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)" Storyboard.TargetName="Speedo_Needle">
                    <EasingDoubleKeyFrame KeyTime="0" Value="-120"/>
                    <EasingDoubleKeyFrame KeyTime="0:0:1" Value="120"/>
                  </DoubleAnimationUsingKeyFrames>
                </Storyboard>
              </Page.Resources>
              <Canvas Width="1280" Height="720">
                <f:StoryboardController SeekPct="{{Binding AnalogSpeed}}" Target="{{StaticResource Speedo Analog}}"/>
                <f:StoryboardController SeekPct="{{Binding AnalogGear}}" Target="{{StaticResource Speedo Analog}}"/>
              </Canvas>
            </Page>
        """)
        self.assertIsNone(gauges._parse_analog_speed(speed_page))


class TachNeedleEndToEndTests(unittest.TestCase):
    """End-to-end 2D `{Binding Tach}` needle binding, coexistence, BC3 isolation, and guards."""

    def setUp(self):
        self.font = _horizon_a_font()
        self.fonts = {"Horizon_A": self.font, "DG1_Arial": self.font}

    @staticmethod
    def _make_tach_page(
        *,
        max_rpm: str = "8000",
        a0: float = -120.329,
        a1: float = 120.524,
        post_overlay: str = "",
        extra_children: str = "",
        extra_resources: str = "",
        needle_tag: str = "Image",
        needle_extra_child: str = "",
    ) -> ET.Element:
        if needle_tag == "Image":
            needle_xml = f"""
                <Image x:Name="Tach_Needle" Source="game:/media/cars/TEST/UI/tach_needle.png" Stretch="Fill"
                    Canvas.Left="188" Canvas.Top="100" Width="24" Height="120" RenderTransformOrigin="0.5,0.8">
                  <Image.RenderTransform>
                    <TransformGroup>
                      <ScaleTransform/>
                      <SkewTransform/>
                      <RotateTransform Angle="{a0}"/>
                      <TranslateTransform/>
                    </TransformGroup>
                  </Image.RenderTransform>
                  {needle_extra_child}
                </Image>
            """
        else:
            needle_xml = f"""
                <Canvas x:Name="Tach_Needle" Canvas.Left="195" Canvas.Top="195" Width="10" Height="10" RenderTransformOrigin="0.5,0.5">
                  <Canvas.RenderTransform>
                    <TransformGroup><RotateTransform Angle="{a0}"/></TransformGroup>
                  </Canvas.RenderTransform>
                  <Image Source="game:/media/cars/TEST/UI/tach_needle.png" Stretch="Fill" Canvas.Left="0" Canvas.Top="-80" Width="24" Height="120"/>
                </Canvas>
            """
        return ET.fromstring(f"""
            <Page {_NS}>
              <Page.Resources>
                <f:DigitalGaugeConfig x:Key="Cfg" MaxRpm="{max_rpm}" MaxSpeed="100"/>
                <Storyboard x:Key="Tach">
                  <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)" Storyboard.TargetName="Tach_Needle">
                    <EasingDoubleKeyFrame KeyTime="0" Value="{a0}"/>
                    <EasingDoubleKeyFrame KeyTime="0:0:1" Value="{a1}"/>
                  </DoubleAnimationUsingKeyFrames>
                </Storyboard>
                {extra_resources}
              </Page.Resources>
              <Canvas Width="1280" Height="720" Background="Black">
                <f:StoryboardController SeekPct="{{Binding Tach}}" Target="{{StaticResource Tach}}"/>
                <Canvas x:Name="Tach_Canvas" Canvas.Left="100" Canvas.Top="160" Width="400" Height="400">
                  <Image x:Name="Tach_Dial" Source="game:/media/cars/TEST/UI/tach_dial.png" Stretch="Fill"
                      Canvas.Left="0" Canvas.Top="0" Width="400" Height="400"/>
                  {needle_xml}
                  {post_overlay}
                </Canvas>
                {extra_children}
              </Canvas>
            </Page>
        """)

    def test_tach_needle_end_to_end_and_wrapped_angles(self):
        # Single planar tach dial island covering x=[120, 480], y=[180, 540] (360x360, fits 512 at scale=1.0).
        xy = np.array([[120.0, 180.0], [480.0, 180.0], [480.0, 540.0], [120.0, 540.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        dial_img = np.full((256, 256, 4), (20, 25, 35, 255), dtype=np.uint8)
        needle_spr = _make_needle_sprite()
        # Premultiplied semi-transparent texel to confirm straight-alpha un-premultiplication.
        needle_spr[0, 0] = (100, 50, 0, 100)

        sec, sub, uv = _make_planar_mesh(xy, ix)
        # Test aud_r8v10plus_16 wrapped angles (-472.047 -> -247.99, MaxRpm=10000).
        page = self._make_tach_page(max_rpm="10000", a0=-472.047, a1=-247.99)
        panel = _find_archive(page, sub, uv, ix, {"tach_dial": dial_img, "tach_needle": needle_spr}, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertIsNone(panel.speed_needle)
        self.assertIsNotNone(panel.tach_needle)
        self.assertEqual(panel.tach_needle.family, "tach")
        self.assertEqual(panel.tach_needle.max_rpm, 10000)
        self.assertEqual(panel.provides({"interior": sec}), ())

        expected_rgba = needle_spr.copy()
        expected_rgba[0, 0] = (255, 128, 0, 100)
        np.testing.assert_array_equal(panel.tach_needle.needle_rgba, expected_rgba)

        # Pivot = (100 + 188 + 0.5*24, 160 + 100 + 0.8*120) = (300.0, 356.0).
        self.assertAlmostEqual(panel.tach_needle.pivot_canvas[0], 300.0, places=5)
        self.assertAlmostEqual(panel.tach_needle.pivot_canvas[1], 356.0, places=5)

        fit = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit)
        self.assertIn("tach", fit.gauges)
        self.assertNotIn("tach", fit.needles)
        cal = fit.calibration["tach"]
        self.assertEqual(cal.gauge_id, GAUGE_IDS["tach"])
        self.assertEqual(cal.source, _TACH_NEEDLE_SOURCE)
        self.assertEqual(cal.dial_max, 10000.0)
        sweep_deg = -247.99 - (-472.047)
        self.assertEqual(cal.sweep, round(sweep_deg / 10000.0 * GAUGE_UNITS["tach"]))
        self.assertFalse(cal.reverse)
        # VO3D speed clamp p605 must not be emitted by a tach-only needle.
        self.assertEqual(cockpit.gauge_params(fit, provides=panel.provides(fit.static)), {})
        # All needle vertices lifted to z = 0.5 + NEEDLE_LIFT.
        for v in fit.gauges["tach"].rest.lod0_vertices:
            self.assertAlmostEqual(v.position[2], 0.5 + digital_dash.NEEDLE_LIFT, places=5)

        # Verify rest-pose corner matches wrapped angle -472.047 (= -112.047 deg).
        tl = panel.tach_needle.rt_corners[0]
        rad = math.radians(-472.047)
        lx, ly = -12.0, -96.0
        self.assertAlmostEqual(tl[0], 300.0 + lx * math.cos(rad) - ly * math.sin(rad), places=5)
        self.assertAlmostEqual(tl[1], 356.0 + lx * math.sin(rad) + ly * math.cos(rad), places=5)

        sections = cull_sections([sec], {(0, 0): {0, 1}})
        fit = panel.bind(fit, sections, vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit.digital, 2)
        self.assertEqual(fit.digital_displays["needles"], ["tach"])
        self.assertEqual(fit.digital_displays["provides"], ["tach"])
        self.assertEqual(fit.digital_displays["source"], "FH4 Tach live needle")
        self.assertEqual(
            fit.digital_displays["tach_needle_island"],
            {
                "target": "Tach_Needle",
                "scale": 1.0,
                "max_rpm": 10000,
                "sweep_deg": round(sweep_deg, 2),
                "triangles": 2,
            },
        )
        self.assertEqual(len(fit.digital_plan.needles), 1)
        self.assertEqual(fit.digital_plan.needles[0]["family"], "tach")
        # Dial face must NOT contain red needle pixels.
        self.assertFalse(np.any((panel.tach_needle.pixels[..., 0] > 200) & (panel.tach_needle.pixels[..., 1] < 80)))

    def test_dual_speed_and_tach_needles_plus_shift_lights_and_bc3_isolation(self):
        from PIL import Image

        # Three disjoint islands on one subsection:
        # 0: Tach dial (left, 200x200 at x=[200, 400], y=[260, 460])
        # 1: Speedo dial (right, 200x200 at x=[800, 1000], y=[260, 460])
        # 2: Shift light LED (top, 40x40 at x=[620, 660], y=[60, 100])
        xy = np.array(
            [
                [200.0, 260.0],
                [400.0, 260.0],
                [400.0, 460.0],
                [200.0, 460.0],
                [800.0, 260.0],
                [1000.0, 260.0],
                [1000.0, 460.0],
                [800.0, 460.0],
                [620.0, 60.0],
                [660.0, 60.0],
                [660.0, 100.0],
                [620.0, 100.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7], [8, 9, 10], [8, 10, 11]], dtype=int)
        extra_res = """
            <Storyboard x:Key="Speedo Analog">
              <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)" Storyboard.TargetName="Speedo_Needle">
                <EasingDoubleKeyFrame KeyTime="0" Value="-130"/>
                <EasingDoubleKeyFrame KeyTime="0:0:1" Value="130"/>
              </DoubleAnimationUsingKeyFrames>
            </Storyboard>
            <Storyboard x:Key="Shift Lights Progress">
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Shift_On">
                <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.85" Value="{x:Static Visibility.Visible}"/>
              </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        extra_ch = """
            <f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource Speedo Analog}"/>
            <f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Shift Lights Progress}"/>
            <Canvas x:Name="Speedo_Canvas" Canvas.Left="700" Canvas.Top="160" Width="400" Height="400">
              <Image x:Name="Speedo_Dial" Source="game:/media/cars/TEST/UI/speed_dial.png" Stretch="Fill"
                  Canvas.Left="0" Canvas.Top="0" Width="400" Height="400"/>
              <Image x:Name="Speedo_Needle" Source="game:/media/cars/TEST/UI/speed_needle.png" Stretch="Fill"
                  Canvas.Left="188" Canvas.Top="100" Width="24" Height="120" RenderTransformOrigin="0.5,0.8">
                <Image.RenderTransform>
                  <TransformGroup><ScaleTransform/><SkewTransform/><RotateTransform Angle="-130"/><TranslateTransform/></TransformGroup>
                </Image.RenderTransform>
              </Image>
            </Canvas>
            <Rectangle x:Name="Shift_Off" Fill="#FF202020" Canvas.Left="620" Canvas.Top="60" Width="40" Height="40"/>
            <Rectangle x:Name="Shift_On" Fill="#FFFF2020" Canvas.Left="625" Canvas.Top="65" Width="30" Height="30" Visibility="Hidden"/>
        """
        imgs = {
            "tach_dial": np.full((128, 128, 4), (15, 25, 45, 255), dtype=np.uint8),
            "tach_needle": _make_needle_sprite(),
            "speed_dial": np.full((128, 128, 4), (35, 30, 20, 255), dtype=np.uint8),
            "speed_needle": _make_needle_sprite(),
        }
        sec, sub, uv = _make_planar_mesh(xy, ix)
        page = self._make_tach_page(extra_resources=extra_res, extra_children=extra_ch)
        panel = _find_archive(page, sub, uv, ix, imgs, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.speed_needle)
        self.assertIsNotNone(panel.tach_needle)
        self.assertIsNotNone(panel.tach)

        fit = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit)
        self.assertEqual(set(fit.gauges), {"speed", "tach"})
        self.assertEqual(fit.calibration["speed"].gauge_id, 2)
        self.assertEqual(fit.calibration["tach"].gauge_id, 1)

        sections = cull_sections([sec], {(0, 0): {0, 1, 2, 3, 4, 5}})
        fit = panel.bind(fit, sections, vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit.digital, 6)
        self.assertEqual(sections[0].subsections, [])
        self.assertEqual(fit.digital_displays["needles"], ["speed", "tach"])
        self.assertEqual(fit.digital_displays["provides"], ["speed", "tach"])
        self.assertEqual(len(fit.digital_plan.needles), 2)
        self.assertEqual(len(fit.digital_plan.tracks), 1)
        self.assertEqual(len(fit.digital_plan.layers), 1)

        # Verify BC3 block disjointness between speed_needle and tach_needle static tiles.
        rgba1 = np.frombuffer(fit.digital_plan.rgba, np.uint8).reshape(512, 512, 4).copy()
        dec1 = np.asarray(
            Image.open(BytesIO(digital_dash.dxt5_dds(512, 512, bytearray(rgba1.tobytes())))).convert("RGBA")
        )
        sn, tn = panel.speed_needle, panel.tach_needle
        rgba2 = rgba1.copy()
        th, tw = tn.pixels.shape[:2]
        rgba2[tn.dst_y : tn.dst_y + th, tn.dst_x : tn.dst_x + tw, :3] = (0, 255, 0)
        dec2 = np.asarray(
            Image.open(BytesIO(digital_dash.dxt5_dds(512, 512, bytearray(rgba2.tobytes())))).convert("RGBA")
        )
        sh, sw = sn.pixels.shape[:2]
        np.testing.assert_array_equal(
            dec1[sn.dst_y : sn.dst_y + sh, sn.dst_x : sn.dst_x + sw, :3],
            dec2[sn.dst_y : sn.dst_y + sh, sn.dst_x : sn.dst_x + sw, :3],
        )

    def test_guards_winding_planarity_3d_precedence_unturned_overlays_and_composite(self):
        xy = np.array([[120.0, 180.0], [480.0, 180.0], [480.0, 540.0], [120.0, 540.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        imgs = {
            "tach_dial": np.full((128, 128, 4), (20, 25, 35, 255), dtype=np.uint8),
            "tach_needle": _make_needle_sprite(),
        }

        # 1. Mirrored X winding flips cal.reverse cleanly.
        sec, sub, uv = _make_planar_mesh(xy, ix)
        panel = _find_archive(self._make_tach_page(), sub, uv, ix, imgs, fonts=self.fonts)
        fit = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit)
        sec_m, sub_m, uv_m = _make_planar_mesh(xy, ix, mirror_x=True)
        panel_m = _find_archive(self._make_tach_page(), sub_m, uv_m, ix, imgs, fonts=self.fonts)
        fit_m = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec_m}, {})
        panel_m.bind_gauges(fit_m)
        self.assertFalse(fit.calibration["tach"].reverse)
        self.assertTrue(fit_m.calibration["tach"].reverse)

        # 2. Non-planar 3D island (> 0.1 mm bump) rejected by bind_gauges() and skipped by bind().
        sec_c, sub_c, uv_c = _make_planar_mesh(xy, ix, z_bump=0.001)
        panel_c = _find_archive(self._make_tach_page(), sub_c, uv_c, ix, imgs, fonts=self.fonts)
        self.assertIsNotNone(panel_c)
        fit_c = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec_c}, {})
        panel_c.bind_gauges(fit_c)
        self.assertNotIn("tach", fit_c.gauges)
        fit_c = panel_c.bind(fit_c, cull_sections([sec_c], {(0, 0): {0, 1}}), vo3d_data=_fake_vo3d(6))
        self.assertIsNone(fit_c.digital_plan)

        # 3. Existing 3D tach needle in fit.gauges takes precedence and 2D tach face stays untouched.
        sentinel = object()
        fit_3d = CockpitFit(None, {"tach": sentinel}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit_3d)
        self.assertIs(fit_3d.gauges["tach"], sentinel)
        fit_3d = panel.bind(fit_3d, cull_sections([sec], {(0, 0): {0, 1}}), vo3d_data=_fake_vo3d(6))
        self.assertIsNone(fit_3d.digital_plan)

        # 4. Host without tach gauge slot (drop_unturned) cleanly drops tach and leaves face in cabin.
        fit_ut = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit_ut)
        cockpit.drop_unturned(fit_ut, {})
        self.assertNotIn("tach", fit_ut.gauges)
        self.assertIn("tach", fit_ut.unturned)
        fit_ut = panel.bind(fit_ut, cull_sections([sec], {(0, 0): {0, 1}}), vo3d_data=_fake_vo3d(6))
        self.assertIsNone(fit_ut.digital_plan)

        # 5. Post-needle overlay inside swept disk is rejected.
        overlay = (
            '<Rectangle x:Name="HubCap" Fill="#FFFF0000" Canvas.Left="190" Canvas.Top="186" Width="20" Height="20"/>'
        )
        self.assertIsNone(
            _find_archive(self._make_tach_page(post_overlay=overlay), sub, uv, ix, imgs, fonts=self.fonts)
        )

        # 6. Canvas target (SAL_S1_18 Needle_Pivot_GRP style) is rejected.
        self.assertIsNone(_find_archive(self._make_tach_page(needle_tag="Canvas"), sub, uv, ix, imgs, fonts=self.fonts))

        # 7. Image.OpacityMask on needle is rejected.
        op_mask = '<Image.OpacityMask><SolidColorBrush Color="White"/></Image.OpacityMask>'
        self.assertIsNone(
            _find_archive(self._make_tach_page(needle_extra_child=op_mask), sub, uv, ix, imgs, fonts=self.fonts)
        )

        # 8. Composite island mixing Tach needle + on-crop {Binding Gear} or {Binding Speed} fails closed.
        on_crop_gear = (
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="260" Canvas.Top="410" Width="80" FontSize="40"/>'
        )
        self.assertIsNone(
            _find_archive(self._make_tach_page(extra_children=on_crop_gear), sub, uv, ix, imgs, fonts=self.fonts)
        )

        # 9. Non-DSF text outside needle swept disk is skipped cleanly; inside swept disk is rejected.
        outer_odo = (
            '<f:FastTextBlock x:Name="Odo" Text="{Binding Odometer}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="240" Canvas.Top="500" Width="120" FontSize="18"/>'
        )
        p_ok = _find_archive(self._make_tach_page(extra_children=outer_odo), sub, uv, ix, imgs, fonts=self.fonts)
        self.assertIsNotNone(p_ok)
        self.assertIsNotNone(p_ok.tach_needle)
        inner_hit_odo = outer_odo.replace('Canvas.Top="500"', 'Canvas.Top="340"')
        self.assertIsNone(
            _find_archive(self._make_tach_page(extra_children=inner_hit_odo), sub, uv, ix, imgs, fonts=self.fonts)
        )

    def _find_512(self, page, sub, uv, ix, imgs):
        return gauges._find_islands_at(
            page,
            lambda src: imgs[src.rsplit("/", 1)[-1].removesuffix(".png")],
            None,
            self.fonts,
            self.fonts,
            [("interior", sub, uv, ix)],
            atlas_w=512,
            atlas_h=512,
        )[0]

    def test_full_atlas_tach_needle_preserves_shift_lights_across_all_configurations(self):
        # Exact review repro: 504x504 tach island (48, 108)-(552, 612) claims all 512 rows at scale=1.0
        # alongside a separate 40x40 shift-light LED island at (620, 60)-(660, 100).
        xy_two = np.array(
            [
                [48.0, 108.0],
                [552.0, 108.0],
                [552.0, 612.0],
                [48.0, 612.0],
                [620.0, 60.0],
                [660.0, 60.0],
                [660.0, 100.0],
                [620.0, 100.0],
            ],
            dtype=float,
        )
        ix_two = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        shift_res = """
            <Storyboard x:Key="Shift Lights Progress">
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Shift_On">
                <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.85" Value="{x:Static Visibility.Visible}"/>
              </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        shift_ch = """
            <f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Shift Lights Progress}"/>
            <Rectangle x:Name="Shift_Off" Fill="#FF202020" Canvas.Left="620" Canvas.Top="60" Width="40" Height="40"/>
            <Rectangle x:Name="Shift_On" Fill="#FFFF2020" Canvas.Left="625" Canvas.Top="65" Width="30" Height="30" Visibility="Hidden"/>
        """
        imgs = {
            "tach_dial": np.full((128, 128, 4), (15, 25, 45, 255), dtype=np.uint8),
            "tach_needle": _make_needle_sprite(),
            "speed_dial": np.full((128, 128, 4), (35, 30, 20, 255), dtype=np.uint8),
            "speed_needle": _make_needle_sprite(),
        }
        sec, sub, uv = _make_planar_mesh(xy_two, ix_two)
        page = self._make_tach_page(extra_resources=shift_res, extra_children=shift_ch)
        panel = _find_archive(page, sub, uv, ix_two, imgs, fonts=self.fonts)
        self.assertIsNotNone(panel)

        # 1. Escalates to 2048x2048 FORZA_Dashboard2K so full-size 504x504 tach needle + LED fit at 1.0x.
        self.assertEqual((panel.atlas_w, panel.atlas_h, panel.tach_needle.scale), (2048, 2048, 1.0))
        self.assertIsNotNone(panel.tach)
        res_512 = self._find_512(page, sub, uv, ix_two, imgs)
        self.assertEqual(res_512[4].scale, 0.5)
        self.assertIsNotNone(res_512[5])
        fit = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit)
        fit_bound = panel.bind(fit, cull_sections([sec], {(0, 0): {0, 1, 2, 3}}), vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit_bound.digital_displays["needles"], ["tach"])
        self.assertEqual(fit_bound.digital_displays["tach_layers"], 1)
        self.assertEqual(len(fit_bound.digital_plan.needles), 1)
        self.assertEqual(len(fit_bound.digital_plan.layers), 1)

        # 2. Existing 3D tach needle + LED -> 2D tach needle skipped, live LEDs preserved.
        sentinel = object()
        fit_3d = CockpitFit(None, {"tach": sentinel}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit_3d)
        self.assertIs(fit_3d.gauges["tach"], sentinel)
        fit_3d = panel.bind(fit_3d, cull_sections([sec], {(0, 0): {0, 1, 2, 3}}), vo3d_data=_fake_vo3d(6))
        self.assertIsNotNone(fit_3d.digital_plan)
        self.assertEqual(fit_3d.digital_plan.needles, [])
        self.assertEqual(fit_3d.digital_displays["tach_layers"], 1)
        self.assertEqual(len(fit_3d.digital_plan.layers), 1)

        # 3. Unturned tach slot + LED -> 2D tach needle dropped, live LEDs preserved.
        fit_ut = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit_ut)
        cockpit.drop_unturned(fit_ut, {})
        fit_ut = panel.bind(fit_ut, cull_sections([sec], {(0, 0): {0, 1, 2, 3}}), vo3d_data=_fake_vo3d(6))
        self.assertIsNotNone(fit_ut.digital_plan)
        self.assertEqual(fit_ut.digital_plan.needles, [])
        self.assertEqual(fit_ut.digital_displays["tach_layers"], 1)
        self.assertEqual(len(fit_ut.digital_plan.layers), 1)

        # 4. Simultaneous packing failure (even half-scale tach needle leaves no atlas rows for LEDs):
        #    add a 500x248 AnalogSpeed island taking rows [0, 256) at scale=1.0 so half-scale tach
        #    needle takes rows [256, 512), leaving 0 rows for the LED -> drop tach needle, keep LEDs!
        xy_three = np.array(
            [
                [48.0, 108.0],
                [552.0, 108.0],
                [552.0, 612.0],
                [48.0, 612.0],
                [720.0, 240.0],
                [1220.0, 240.0],
                [1220.0, 488.0],
                [720.0, 488.0],
                [620.0, 60.0],
                [660.0, 60.0],
                [660.0, 100.0],
                [620.0, 100.0],
            ],
            dtype=float,
        )
        ix_three = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7], [8, 9, 10], [8, 10, 11]], dtype=int)
        speed_res = """
            <Storyboard x:Key="Speedo Analog">
              <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)" Storyboard.TargetName="Speedo_Needle">
                <EasingDoubleKeyFrame KeyTime="0" Value="-130"/>
                <EasingDoubleKeyFrame KeyTime="0:0:1" Value="130"/>
              </DoubleAnimationUsingKeyFrames>
            </Storyboard>
        """
        speed_ch = """
            <f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource Speedo Analog}"/>
            <Canvas x:Name="Speedo_Canvas" Canvas.Left="700" Canvas.Top="160" Width="540" Height="400">
              <Image x:Name="Speedo_Dial" Source="game:/media/cars/TEST/UI/speed_dial.png" Stretch="Fill"
                  Canvas.Left="0" Canvas.Top="0" Width="540" Height="400"/>
              <Image x:Name="Speedo_Needle" Source="game:/media/cars/TEST/UI/speed_needle.png" Stretch="Fill"
                  Canvas.Left="258" Canvas.Top="100" Width="24" Height="120" RenderTransformOrigin="0.5,0.8">
                <Image.RenderTransform>
                  <TransformGroup><ScaleTransform/><SkewTransform/><RotateTransform Angle="-130"/><TranslateTransform/></TransformGroup>
                </Image.RenderTransform>
              </Image>
            </Canvas>
        """
        sec3, sub3, uv3 = _make_planar_mesh(xy_three, ix_three)
        page3 = self._make_tach_page(extra_resources=shift_res + speed_res, extra_children=shift_ch + speed_ch)
        # Single-tier 512x512 still drops tach_needle when speed_needle + LED fill the atlas.
        res3_512 = self._find_512(page3, sub3, uv3, ix_three, imgs)
        self.assertTrue(res3_512[3] is not None and res3_512[4] is None and res3_512[5] is not None)
        # Full find() escalates to 2048x2048 FORZA_Dashboard2K so speed_needle, tach_needle and LED all fit at 1.0x.
        panel3 = _find_archive(page3, sub3, uv3, ix_three, imgs, fonts=self.fonts)
        self.assertEqual((panel3.atlas_w, panel3.atlas_h, panel3.tach_needle.scale), (2048, 2048, 1.0))
        self.assertTrue(panel3.speed_needle is not None and panel3.tach is not None)
        fit3 = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec3}, {})
        panel3.bind_gauges(fit3)
        fit3 = panel3.bind(fit3, cull_sections([sec3], {(0, 0): {0, 1, 2, 3, 4, 5}}), vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit3.digital_displays["needles"], ["speed", "tach"])
        self.assertEqual(fit3.digital_displays["tach_layers"], 1)

    def test_partial_shift_light_loss_retries_half_scale_and_preserves_all_leds(self):
        # Exact repro: 464x464 tach island (68, 128)-(532, 592) leaves 40 rows at scale=1.0, forcing
        # _find_tach_group down to scale=0.5 where the second LED at y=1.5 fails oy < 0 and drops
        # from 2 LEDs to 1 unless the needle retries at scale=0.5 (or yields to base_group).
        xy = np.array(
            [
                [68.0, 128.0],
                [532.0, 128.0],
                [532.0, 592.0],
                [68.0, 592.0],
                [620.0, 60.0],
                [660.0, 60.0],
                [660.0, 100.0],
                [620.0, 100.0],
                [740.0, 1.5],
                [780.0, 1.5],
                [780.0, 41.5],
                [740.0, 41.5],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7], [8, 9, 10], [8, 10, 11]], dtype=int)
        shift_res = """
            <Storyboard x:Key="Shift Lights Progress">
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Shift_On_1">
                <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.80" Value="{x:Static Visibility.Visible}"/>
              </ObjectAnimationUsingKeyFrames>
              <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Shift_On_2">
                <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
                <DiscreteObjectKeyFrame KeyTime="0:0:0.90" Value="{x:Static Visibility.Visible}"/>
              </ObjectAnimationUsingKeyFrames>
            </Storyboard>
        """
        shift_ch = """
            <f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Shift Lights Progress}"/>
            <Rectangle x:Name="Shift_Off_1" Fill="#FF202020" Canvas.Left="620" Canvas.Top="60" Width="40" Height="40"/>
            <Rectangle x:Name="Shift_On_1" Fill="#FFFF2020" Canvas.Left="625" Canvas.Top="65" Width="30" Height="30" Visibility="Hidden"/>
            <Rectangle x:Name="Shift_Off_2" Fill="#FF202020" Canvas.Left="740" Canvas.Top="1" Width="40" Height="41"/>
            <Rectangle x:Name="Shift_On_2" Fill="#FF20FF20" Canvas.Left="745" Canvas.Top="6" Width="30" Height="30" Visibility="Hidden"/>
        """
        imgs = {
            "tach_dial": np.full((128, 128, 4), (15, 25, 45, 255), dtype=np.uint8),
            "tach_needle": _make_needle_sprite(),
            "speed_dial": np.full((128, 128, 4), (35, 30, 20, 255), dtype=np.uint8),
            "speed_needle": _make_needle_sprite(),
        }
        sec, sub, uv = _make_planar_mesh(xy, ix)
        page = self._make_tach_page(extra_resources=shift_res, extra_children=shift_ch)
        panel = _find_archive(page, sub, uv, ix, imgs, fonts=self.fonts)
        self.assertIsNotNone(panel)

        # 1. Escalates to 2048x2048 FORZA_Dashboard2K so BOTH LEDs + needle pack at native 1.0x.
        self.assertEqual((panel.atlas_w, panel.atlas_h, panel.tach_needle.scale), (2048, 2048, 1.0))
        self.assertEqual(len(panel.tach.islands), 2)
        res_512 = self._find_512(page, sub, uv, ix, imgs)
        self.assertEqual((res_512[4].scale, len(res_512[5].islands)), (0.5, 2))
        fit = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit)
        fit_ok = panel.bind(fit, cull_sections([sec], {(0, 0): {0, 1, 2, 3, 4, 5}}), vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit_ok.digital_displays["needles"], ["tach"])
        self.assertEqual(fit_ok.digital_displays["tach_islands"]["islands"], 2)

        # 2. Existing 3D tach needle: 2D tach skipped, all 2 live LEDs preserved.
        sentinel = object()
        fit_3d = CockpitFit(None, {"tach": sentinel}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit_3d)
        fit_3d = panel.bind(fit_3d, cull_sections([sec], {(0, 0): {0, 1, 2, 3, 4, 5}}), vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit_3d.digital_plan.needles, [])
        self.assertEqual(fit_3d.digital_displays["tach_islands"]["islands"], 2)

        # 3. Unturned tach slot: 2D tach dropped, all 2 live LEDs preserved.
        fit_ut = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec}, {})
        panel.bind_gauges(fit_ut)
        cockpit.drop_unturned(fit_ut, {})
        fit_ut = panel.bind(fit_ut, cull_sections([sec], {(0, 0): {0, 1, 2, 3, 4, 5}}), vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit_ut.digital_plan.needles, [])
        self.assertEqual(fit_ut.digital_displays["tach_islands"]["islands"], 2)

        # 4. Simultaneous failure: a 500x240 AnalogSpeed island takes rows [0, 248) so half-scale
        #    tach needle takes [248, 484), leaving only 28 rows (forcing LEDs to 0.5 -> dropping y=1.5
        #    LED from 2 to 1). Must drop the tach needle and preserve all 2 LEDs at full scale!
        xy4 = np.vstack((xy, [[720.0, 240.0], [1220.0, 240.0], [1220.0, 480.0], [720.0, 480.0]]))
        ix4 = np.vstack((ix, [[12, 13, 14], [12, 14, 15]]))
        speed_res = """
            <Storyboard x:Key="Speedo Analog">
              <DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)" Storyboard.TargetName="Speedo_Needle">
                <EasingDoubleKeyFrame KeyTime="0" Value="-130"/>
                <EasingDoubleKeyFrame KeyTime="0:0:1" Value="130"/>
              </DoubleAnimationUsingKeyFrames>
            </Storyboard>
        """
        speed_ch = """
            <f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource Speedo Analog}"/>
            <Canvas x:Name="Speedo_Canvas" Canvas.Left="700" Canvas.Top="160" Width="540" Height="400">
              <Image x:Name="Speedo_Dial" Source="game:/media/cars/TEST/UI/speed_dial.png" Stretch="Fill"
                  Canvas.Left="0" Canvas.Top="0" Width="540" Height="400"/>
              <Image x:Name="Speedo_Needle" Source="game:/media/cars/TEST/UI/speed_needle.png" Stretch="Fill"
                  Canvas.Left="258" Canvas.Top="100" Width="24" Height="120" RenderTransformOrigin="0.5,0.8">
                <Image.RenderTransform>
                  <TransformGroup><ScaleTransform/><SkewTransform/><RotateTransform Angle="-130"/><TranslateTransform/></TransformGroup>
                </Image.RenderTransform>
              </Image>
            </Canvas>
        """
        sec4, sub4, uv4 = _make_planar_mesh(xy4, ix4)
        page4 = self._make_tach_page(extra_resources=shift_res + speed_res, extra_children=shift_ch + speed_ch)
        res4_512 = self._find_512(page4, sub4, uv4, ix4, imgs)
        self.assertTrue(res4_512[3] is not None and res4_512[4] is None and len(res4_512[5].islands) == 2)
        panel4 = _find_archive(page4, sub4, uv4, ix4, imgs, fonts=self.fonts)
        self.assertEqual((panel4.atlas_w, panel4.atlas_h, panel4.tach_needle.scale), (2048, 2048, 1.0))
        self.assertEqual(len(panel4.tach.islands), 2)
        fit4 = CockpitFit(None, {}, (0.0, 0.8, 1.5), (), "", {}, {"interior": sec4}, {})
        panel4.bind_gauges(fit4)
        fit4 = panel4.bind(fit4, cull_sections([sec4], {(0, 0): {0, 1, 2, 3, 4, 5, 6, 7}}), vo3d_data=_fake_vo3d(6))
        self.assertEqual(fit4.digital_displays["needles"], ["speed", "tach"])
        self.assertEqual(fit4.digital_displays["tach_islands"]["islands"], 2)


if __name__ == "__main__":
    unittest.main()
