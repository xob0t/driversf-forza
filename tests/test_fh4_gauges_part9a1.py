"""Unit tests for #935 Part 9A-1 FH4 digital gauge derived rules.

Covers:
1. Tight-sliced `{Binding Gear}` and `AnalogGear` UV cutouts on tall islands (> 64 px)
   with untouched complement on `STATIC (5, 0)` and zero T-junctions / BC3 overlap.
2. Composite multi-feature single UV islands:
   - `Gear` + `Speed` and `AnalogGear` + `Speed` sharing one backing crop;
   - `Speed` + `AnalogSpeed` 2D needle Z-order and hollow-center annulus rules;
   - `AnalogGear` + `TachOp` (both live `FORZA_Dashboard` layers and corner-invisible ops);
   - `{Binding Tach}` 2D needle composition and shift-light LED preservation.
3. Per-triangle 5D barycentric UV slicing on curved 3D meshes (`Speed` and composite cutouts).
4. Swept-disk local needle planarity (`_needle_plane` scoped to swept-disk triangles).
5. Border-clamped BC3 crop edge-padding (`FER_488Pista_19` pattern).
6. `.with_suffix(".swatchbin")` image resolution for `.jpg` XAML sources (`CAD_ATSV_16`).
"""

from __future__ import annotations

import io
import unittest
from pathlib import PurePosixPath
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import numpy as np
from tests import test_fh4_gauge_layers as t_layers
from tests import test_fh4_gauges_part8b as t_8b

from dsfforza.convert import fh4_gauges as gauges
from dsfforza.convert.cockpit import CockpitFit
from dsfforza.convert.cockpit.visibility import cull_sections
from dsfforza.convert.fh4_gauges import geometry as fh4_geom
from dsfforza.convert.fh4_gauges import needle as fh4_needle
from dsfforza.formats import carbin

_NS = (
    'xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" '
    'xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" '
    'xmlns:f="clr-namespace:ForzaUI" '
    'xmlns:local="clr-namespace:ForzaUI"'
)


def _page(
    children: str,
    *,
    resources: str = "",
    background: str | None = "Black",
    use_mph: bool | None = None,
    max_rpm: int | None = None,
    min_gear: int | None = None,
    max_gear: int | None = None,
    max_speed: int | None = None,
) -> ET.Element:
    cfg_attrs = []
    if use_mph is not None:
        cfg_attrs.append(f'UseMPH="{"True" if use_mph else "False"}"')
    if max_rpm is not None:
        cfg_attrs.append(f'MaxRpm="{max_rpm}"')
    if min_gear is not None:
        cfg_attrs.append(f'MinGear="{min_gear}"')
    if max_gear is not None:
        cfg_attrs.append(f'MaxGear="{max_gear}"')
    if max_speed is not None:
        cfg_attrs.append(f'MaxSpeed="{max_speed}"')
    cfg = f'<local:DigitalGaugeConfig x:Key="Cfg" {" ".join(cfg_attrs)}/>' if cfg_attrs else ""
    bg_attr = f' Background="{background}"' if background is not None else ""
    return ET.fromstring(
        f"<Page {_NS}>"
        f"<Page.Resources>{cfg}{resources}</Page.Resources>"
        f'<Canvas x:Name="LayoutRoot" Width="1280" Height="720"{bg_attr}>{children}</Canvas>'
        f"</Page>"
    )


def _make_section(
    xy: np.ndarray,
    ix: np.ndarray,
    *,
    pos3: np.ndarray | None = None,
) -> tuple[carbin.Section, carbin.SubSection, np.ndarray, np.ndarray]:
    n = len(xy)
    uv = ((xy - np.array([0.0, 720.0])) / np.array([1280.0, -720.0])).astype(np.float64)
    if pos3 is None:
        pos3_arr = np.column_stack([xy[:, 0] * 0.0005, -xy[:, 1] * 0.0005, np.zeros(n)]).astype(np.float32)
    else:
        pos3_arr = np.asarray(pos3, dtype=np.float32)
    zero = (0.0, 0.0, 0.0)
    sec = carbin.Section("dash", zero, zero, zero)
    sec.lod0_vertices = [carbin.Vertex(tuple(p.tolist()), (), (), zero) for p in pos3_arr]
    sub = carbin.SubSection(
        material="interior",
        lod=0,
        index_type=4,
        uv_transform=(),
        indices=ix.reshape(-1).tolist(),
    )
    sec.subsections.append(sub)
    return sec, sub, uv, pos3_arr


def _make_solid_rgba(w: int, h: int, rgba: tuple[int, int, int, int]) -> np.ndarray:
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :] = rgba
    return arr


def _make_needle_rgba(w: int, h: int, tip_y0: int, tip_y1: int, x0: int, x1: int) -> np.ndarray:
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[tip_y0:tip_y1, x0:x1] = (240, 40, 30, 255)
    return arr


def _find(
    page: ET.Element,
    sub: carbin.SubSection,
    uv: np.ndarray,
    ix: np.ndarray,
    *,
    fonts: dict[str, gauges._Font],
    images: dict[str, np.ndarray] | None = None,
) -> gauges.Panel | None:
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.writestr("UI/Test.xaml", ET.tostring(page))
        data: dict[bytes, np.ndarray] = {}
        for name, arr in (images or {}).items():
            swatch_rel = str(PurePosixPath(name).with_suffix(".swatchbin"))
            blob = swatch_rel.encode("ascii")
            archive.writestr(f"UI/{swatch_rel}", blob)
            data[blob] = arr
    buf.seek(0)
    with (
        ZipFile(buf, "r") as archive,
        patch.object(gauges, "_swatch", side_effect=lambda _, blob, _fmt: data[blob]),
    ):
        return gauges.find({}, archive, "Test", [("dash", sub, uv, ix)], font=fonts)


def _triangle_area_3d(pts: np.ndarray) -> float:
    e1 = pts[:, 1] - pts[:, 0]
    e2 = pts[:, 2] - pts[:, 0]
    return float(0.5 * np.linalg.norm(np.cross(e1, e2), axis=1).sum())


def _quad_area_3d(q) -> float:
    tris = np.asarray(q.triangles(), dtype=int)
    return _triangle_area_3d(np.asarray(q.corners, dtype=float)[tris])


class TightSlicedGearTests(unittest.TestCase):
    def setUp(self):
        self.ha = t_8b._horizon_a_font()
        self.fonts = {"Horizon_A": self.ha, "DG1_Arial": self.ha}
        self.fit = CockpitFit(None, {}, (), (), "", {}, {}, {})

    def test_tall_island_tight_sliced_gear_emits_gear_and_static_complement(self):
        # 240 x 620 tall island (whole-island scale = 64/620 = 0.103 fails whole-island Gear;
        # Part 9A-1 tight-slices the Gear cutout at scale = 1.0 + complement on STATIC (5, 0)).
        xy = np.array([[200.0, 50.0], [440.0, 50.0], [440.0, 670.0], [200.0, 670.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        sec, sub, uv, pos3 = _make_section(xy, ix)
        xml = (
            '<Rectangle Canvas.Left="200" Canvas.Top="50" Width="240" Height="620" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="300" Canvas.Top="300" Width="40" FontSize="36"/>'
        )
        panel = _find(_page(xml), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(len(panel.composites), 1)
        comp = panel.composites[0]
        self.assertIsNotNone(comp.gear)
        self.assertEqual(comp.gear.scale, 1.0)
        self.assertEqual(len({t.tobytes() for t in comp.gear.tiles}), 7)
        self.assertIs(panel.gear, comp.gear)

        sections = cull_sections([sec], {(0, 0): {0, 1}})
        fit = panel.bind(self.fit, sections)
        self.assertEqual(sections[0].subsections, [])
        slots = {q.slot for q in fit.digital_plan.quads}
        self.assertEqual(slots, {(5, 0), (6, 0)})
        # Area of emitted triangles matches original quad area exactly (no gaps, no overlap).
        orig_area = _triangle_area_3d(pos3[ix])
        emitted_area = sum(_quad_area_3d(q) for q in fit.digital_plan.quads)
        self.assertAlmostEqual(emitted_area, orig_area, places=6)

    def test_tall_island_tight_sliced_analog_gear_and_distant_non_dsf_text(self):
        # 300 x 640 tall island (BEN_TurboR_92 / MER_C63AMG_12 pattern) with AnalogGear icons +
        # a distant non-DSF Clock text strictly outside the tight AnalogGear cutout box.
        xy = np.array([[200.0, 40.0], [500.0, 40.0], [500.0, 680.0], [200.0, 680.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv, _ = _make_section(xy, ix)
        imgs = {f"g{i}.png": _make_solid_rgba(24, 24, (40 + 30 * i, 200, 80, 255)) for i in range(3)}
        sb = """
        <Storyboard x:Key="GearSB">
          <ObjectAnimationUsingKeyFrames Storyboard.TargetName="G_R" Storyboard.TargetProperty="(UIElement.Visibility)">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Visible}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.2" Value="{x:Static Visibility.Hidden}"/>
          </ObjectAnimationUsingKeyFrames>
          <ObjectAnimationUsingKeyFrames Storyboard.TargetName="G_1" Storyboard.TargetProperty="(UIElement.Visibility)">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.2" Value="{x:Static Visibility.Visible}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.6" Value="{x:Static Visibility.Hidden}"/>
          </ObjectAnimationUsingKeyFrames>
          <ObjectAnimationUsingKeyFrames Storyboard.TargetName="G_2" Storyboard.TargetProperty="(UIElement.Visibility)">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.6" Value="{x:Static Visibility.Visible}"/>
          </ObjectAnimationUsingKeyFrames>
        </Storyboard>
        """
        children = (
            '<Rectangle Canvas.Left="200" Canvas.Top="40" Width="300" Height="640" Fill="#FF080808"/>'
            '<Image x:Name="G_R" Source="g0.png" Canvas.Left="260" Canvas.Top="180" Width="24" Height="24"/>'
            '<Image x:Name="G_1" Source="g1.png" Canvas.Left="290" Canvas.Top="180" Width="24" Height="24"/>'
            '<Image x:Name="G_2" Source="g2.png" Canvas.Left="320" Canvas.Top="180" Width="24" Height="24"/>'
            '<f:FastTextBlock x:Name="Text_Clock" Text="{Binding Time}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="240" Canvas.Top="224" Width="160" FontSize="24"/>'
            '<f:StoryboardController SeekPct="{Binding AnalogGear}" Target="{StaticResource GearSB}"/>'
        )
        page = _page(children, resources=sb, min_gear=-1, max_gear=6)
        panel = _find(page, sub, uv, ix, fonts=self.fonts, images=imgs)
        self.assertIsNotNone(panel)
        self.assertEqual(len(panel.composites), 1)
        self.assertEqual(panel.composites[0].gear.font, "AnalogGear")

        # Moving Text_Clock onto the AnalogGear cutout must fail closed.
        bad_page = _page(
            children.replace('Canvas.Top="224"', 'Canvas.Top="180"'),
            resources=sb,
            min_gear=-1,
            max_gear=6,
        )
        self.assertIsNone(_find(bad_page, sub, uv, ix, fonts=self.fonts, images=imgs))


class CompositeMultiFeatureTests(unittest.TestCase):
    def setUp(self):
        self.ha = t_8b._horizon_a_font()
        self.dg2 = t_layers._slanted_mono_font("DG2_LCD", slant=0.14)
        self.fonts = {"Horizon_A": self.ha, "DG1_Arial": self.ha, "DG2_LCD": self.dg2}
        self.fit = CockpitFit(None, {}, (), (), "", {}, {}, {})

    def test_composite_gear_and_speed_on_single_island(self):
        # Single 220 x 180 island hosting both Gear and right-aligned km/h Speed (MER_SL65AMG_09 pattern).
        xy = np.array([[200.0, 120.0], [420.0, 120.0], [420.0, 300.0], [200.0, 300.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        sec, sub, uv, pos3 = _make_section(xy, ix)
        xml = (
            '<Rectangle Canvas.Left="200" Canvas.Top="120" Width="220" Height="180" Fill="#FF101014"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="230" Canvas.Top="150" Width="40" FontSize="36"/>'
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="260" Canvas.Top="220" Width="120" FontSize="40"/>'
        )
        panel = _find(_page(xml, use_mph=False), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(len(panel.composites), 1)
        comp = panel.composites[0]
        self.assertIsNotNone(comp.gear)
        self.assertIsNotNone(comp.speed)
        self.assertEqual(panel.provides({"dash": sec}), ("speed",))

        sections = cull_sections([sec], {(0, 0): {0, 1}})
        fit = panel.bind(self.fit, sections)
        self.assertEqual(sections[0].subsections, [])
        slots = {q.slot for q in fit.digital_plan.quads}
        self.assertEqual(slots, {(5, 0), (6, 0), (3, 0), (3, 1), (3, 2)})
        orig_area = _triangle_area_3d(pos3[ix])
        emitted_area = sum(_quad_area_3d(q) for q in fit.digital_plan.quads)
        self.assertAlmostEqual(emitted_area, orig_area, places=6)

        # Overlapping Gear and Speed on the same island must reject.
        overlap_xml = xml.replace('Canvas.Top="220"', 'Canvas.Top="150"').replace(
            'Canvas.Left="260"', 'Canvas.Left="160"'
        )
        self.assertIsNone(_find(_page(overlap_xml, use_mph=False), sub, uv, ix, fonts=self.fonts))

    def test_composite_speed_and_analog_speed_needle_z_order_and_hollow_ring(self):
        # 240 x 240 dial island with Speedo_Needle (hollow center: alpha only at outer radius 60..100).
        xy = np.array([[200.0, 100.0], [440.0, 100.0], [440.0, 340.0], [200.0, 340.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        sec, sub, uv, _ = _make_section(xy, ix)
        # Needle image 20 x 200 centered at (320, 220), tip painted only in outer band y in [0..40] (r in [60..100]).
        needle_img = _make_needle_rgba(20, 200, 0, 40, 6, 14)
        sb = """
        <Storyboard x:Key="SpeedSB">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Speedo_Needle"
            Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)">
            <LinearDoubleKeyFrame KeyTime="0" Value="-120"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="120"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        needle_xml = (
            '<Image x:Name="Speedo_Needle" Source="needle.png" Canvas.Left="310" Canvas.Top="120" '
            'Width="20" Height="200" RenderTransformOrigin="0.5,0.5">'
            "<Image.RenderTransform><TransformGroup>"
            '<ScaleTransform/><SkewTransform/><RotateTransform Angle="-120"/><TranslateTransform/>'
            "</TransformGroup></Image.RenderTransform></Image>"
        )
        # Speed placed overlapping outer swept annulus (y=135..165, r ~ 70..85):
        speed_in_annulus = (
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="280" Canvas.Top="135" Width="80" FontSize="28"/>'
        )
        # 1. Speed painted BEFORE needle (FER_F142_10 pattern): needle sweeps cleanly in front -> ACCEPTED!
        xml_before = (
            '<Rectangle Canvas.Left="200" Canvas.Top="100" Width="240" Height="240" Fill="#FF101010"/>'
            + speed_in_annulus
            + needle_xml
            + '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpeedSB}"/>'
        )
        p_before = _find(
            _page(xml_before, resources=sb, use_mph=True, max_speed=200),
            sub,
            uv,
            ix,
            fonts=self.fonts,
            images={"needle.png": needle_img},
        )
        self.assertIsNotNone(p_before)
        self.assertEqual(len(p_before.composites), 1)
        self.assertIsNotNone(p_before.composites[0].speed)
        self.assertEqual(len(p_before.composites[0].needles), 1)
        self.assertEqual(p_before.provides({"dash": sec}), ("speed",))

        # 2. Speed painted AFTER needle inside the swept annulus -> MUST REJECT!
        xml_after_overlap = (
            '<Rectangle Canvas.Left="200" Canvas.Top="100" Width="240" Height="240" Fill="#FF101010"/>'
            + needle_xml
            + speed_in_annulus
            + '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpeedSB}"/>'
        )
        self.assertIsNone(
            _find(
                _page(xml_after_overlap, resources=sb, use_mph=True, max_speed=200),
                sub,
                uv,
                ix,
                fonts=self.fonts,
                images={"needle.png": needle_img},
            )
        )

        # 3. Speed painted AFTER needle inside the hollow center ring (r < 60 around pivot (320, 220)) -> ACCEPTED!
        speed_in_center = (
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="290" Canvas.Top="205" Width="60" FontSize="22"/>'
        )
        xml_after_center = (
            '<Rectangle Canvas.Left="200" Canvas.Top="100" Width="240" Height="240" Fill="#FF101010"/>'
            + needle_xml
            + speed_in_center
            + '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpeedSB}"/>'
        )
        p_center = _find(
            _page(xml_after_center, resources=sb, use_mph=True, max_speed=200),
            sub,
            uv,
            ix,
            fonts=self.fonts,
            images={"needle.png": needle_img},
        )
        self.assertIsNotNone(p_center)
        self.assertIsNotNone(p_center.composites[0].speed)
        self.assertEqual(len(p_center.composites[0].needles), 1)

    def test_composite_analog_gear_and_tach_op_live_and_corner_invisible(self):
        # Circular-like polygon island: live AnalogGear in center + live TachOp LED on upper-left complement
        # AND a second TachOp outside the polygon (MER_E63AMG_13 pattern).
        xy = np.array([[220.0, 100.0], [380.0, 100.0], [400.0, 280.0], [200.0, 280.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        sec, sub, uv, _ = _make_section(xy, ix)
        imgs = {
            "g0.png": _make_solid_rgba(20, 20, (255, 80, 40, 255)),
            "g1.png": _make_solid_rgba(20, 20, (40, 255, 80, 255)),
            "led.png": _make_solid_rgba(20, 20, (255, 30, 30, 255)),
        }
        sb = """
        <Storyboard x:Key="GearSB">
          <ObjectAnimationUsingKeyFrames Storyboard.TargetName="G0" Storyboard.TargetProperty="(UIElement.Visibility)">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Visible}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.5" Value="{x:Static Visibility.Hidden}"/>
          </ObjectAnimationUsingKeyFrames>
          <ObjectAnimationUsingKeyFrames Storyboard.TargetName="G1" Storyboard.TargetProperty="(UIElement.Visibility)">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.5" Value="{x:Static Visibility.Visible}"/>
          </ObjectAnimationUsingKeyFrames>
        </Storyboard>
        <Storyboard x:Key="TachSB">
          <ObjectAnimationUsingKeyFrames Storyboard.TargetName="LED1" Storyboard.TargetProperty="(UIElement.Visibility)">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.8" Value="{x:Static Visibility.Visible}"/>
          </ObjectAnimationUsingKeyFrames>
        </Storyboard>
        """
        # Case A: live LED1 sits inside the polygon complement -> emits FORZA_Dashboard tach + GEAR + STATIC.
        children_live = (
            '<Rectangle Canvas.Left="200" Canvas.Top="100" Width="200" Height="180" Fill="#FF101010"/>'
            '<Image x:Name="G0" Source="g0.png" Canvas.Left="290" Canvas.Top="190" Width="20" Height="20"/>'
            '<Image x:Name="G1" Source="g1.png" Canvas.Left="290" Canvas.Top="190" Width="20" Height="20"/>'
            '<Image x:Name="LED1" Source="led.png" Canvas.Left="240" Canvas.Top="120" Width="20" Height="20"/>'
            '<f:StoryboardController SeekPct="{Binding AnalogGear}" Target="{StaticResource GearSB}"/>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource TachSB}"/>'
        )
        p_live = _find(
            _page(children_live, resources=sb, min_gear=-1, max_gear=6, max_rpm=8000),
            sub,
            uv,
            ix,
            fonts=self.fonts,
            images=imgs,
        )
        self.assertIsNotNone(p_live)
        self.assertIsNotNone(p_live.tach)
        self.assertEqual(len(p_live.composites), 1)
        self.assertIsNotNone(p_live.composites[0].tach_range)
        self.assertIsNotNone(p_live.composites[0].gear)

        sections = cull_sections([sec], {(0, 0): {0, 1}})
        fit = p_live.bind(self.fit, sections)
        self.assertEqual(sections[0].subsections, [])
        self.assertGreater(len(fit.digital_plan.layers), 0)
        self.assertIn((6, 0), {q.slot for q in fit.digital_plan.quads})

        # Case B: LED1 enters the bounding box corner (200, 100) outside the trapezoid triangle mask
        # (MER_E63AMG_13 pattern) -> cleanly emits STATIC + GEAR without wasting FORZA_Dashboard layers!
        children_corner = children_live.replace(
            'Canvas.Left="240" Canvas.Top="120"', 'Canvas.Left="198" Canvas.Top="100"'
        )
        p_corner = _find(
            _page(children_corner, resources=sb, min_gear=-1, max_gear=6, max_rpm=8000),
            sub,
            uv,
            ix,
            fonts=self.fonts,
            images=imgs,
        )
        self.assertIsNotNone(p_corner)
        self.assertIsNone(p_corner.tach)
        self.assertEqual(len(p_corner.composites), 1)
        self.assertIsNone(p_corner.composites[0].tach_range)
        self.assertIsNotNone(p_corner.composites[0].gear)

    def test_composite_tach_needle_and_gear_preserves_shift_light_leds(self):
        # Island 0: standalone shift-light LED; Island 1: Tach 2D needle + Gear.
        # _resolve_tach_features must keep BOTH the shift-light LED island AND the composite Tach needle + Gear!
        xy0 = np.array([[100.0, 100.0], [160.0, 100.0], [160.0, 140.0], [100.0, 140.0]], dtype=float)
        xy1 = np.array([[220.0, 100.0], [420.0, 100.0], [420.0, 300.0], [220.0, 300.0]], dtype=float)
        xy = np.vstack([xy0, xy1])
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        _sec, sub, uv, _ = _make_section(xy, ix)
        imgs = {
            "led.png": _make_solid_rgba(24, 24, (255, 20, 20, 255)),
            "needle.png": _make_needle_rgba(16, 160, 0, 35, 5, 11),
        }
        sb = """
        <Storyboard x:Key="ShiftSB">
          <ObjectAnimationUsingKeyFrames Storyboard.TargetName="LED_Shift" Storyboard.TargetProperty="(UIElement.Visibility)">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.85" Value="{x:Static Visibility.Visible}"/>
          </ObjectAnimationUsingKeyFrames>
        </Storyboard>
        <Storyboard x:Key="TachNeedleSB">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Tach_Needle"
            Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)">
            <LinearDoubleKeyFrame KeyTime="0" Value="-120"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="120"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        children = (
            '<Rectangle Canvas.Left="100" Canvas.Top="100" Width="60" Height="40" Fill="#FF101010"/>'
            '<Image x:Name="LED_Shift" Source="led.png" Canvas.Left="118" Canvas.Top="108" Width="24" Height="24"/>'
            '<Rectangle Canvas.Left="220" Canvas.Top="100" Width="200" Height="200" Fill="#FF101010"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="300" Canvas.Top="180" Width="40" FontSize="30"/>'
            '<Image x:Name="Tach_Needle" Source="needle.png" Canvas.Left="312" Canvas.Top="120" '
            'Width="16" Height="160" RenderTransformOrigin="0.5,0.5">'
            "<Image.RenderTransform><TransformGroup>"
            '<ScaleTransform/><SkewTransform/><RotateTransform Angle="-120"/><TranslateTransform/>'
            "</TransformGroup></Image.RenderTransform></Image>"
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource ShiftSB}"/>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource TachNeedleSB}"/>'
        )
        panel = _find(
            _page(children, resources=sb, max_rpm=8000),
            sub,
            uv,
            ix,
            fonts=self.fonts,
            images=imgs,
        )
        self.assertIsNotNone(panel)
        # Shift-light LED on island 0 MUST be preserved!
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.tach.islands), 1)
        # Composite island 1 hosts BOTH Gear and Tach 2D needle!
        self.assertEqual(len(panel.composites), 1)
        self.assertIsNotNone(panel.composites[0].gear)
        self.assertEqual(len(panel.composites[0].needles), 1)
        self.assertEqual(panel.composites[0].needles[0].family, "tach")


class CurvedMeshAndLocalPlanarityTests(unittest.TestCase):
    def setUp(self):
        self.ha = t_8b._horizon_a_font()
        self.dg2 = t_layers._slanted_mono_font("DG2_LCD", slant=0.14)
        self.fonts = {"Horizon_A": self.ha, "DG1_Arial": self.ha, "DG2_LCD": self.dg2}
        self.fit = CockpitFit(None, {}, (), (), "", {}, {}, {})

    def test_curved_mesh_5d_barycentric_slicing_zero_t_junctions_and_surface_fidelity(self):
        # 4-panel curved cylindrical strip (5 mm Z curve) with both slanted DG2_LCD Speed and Gear cutouts.
        xs = np.linspace(200.0, 440.0, 5)
        ys = np.array([120.0, 300.0])
        pts_xy = []
        pts_3d = []
        for y in ys:
            for x in xs:
                t = (x - 320.0) / 120.0
                pts_xy.append([x, y])
                pts_3d.append([x * 0.0005, -y * 0.0005, 0.005 * (t * t)])
        xy = np.array(pts_xy, dtype=float)
        pos3 = np.array(pts_3d, dtype=np.float32)
        ix = []
        for c in range(4):
            a, b, d, e = c, c + 1, c + 5, c + 6
            ix.append([a, b, e])
            ix.append([a, e, d])
        ix_arr = np.array(ix, dtype=int)
        sec, sub, uv, pos3_arr = _make_section(xy, ix_arr, pos3=pos3)
        xml = (
            '<Rectangle Canvas.Left="200" Canvas.Top="120" Width="240" Height="180" Fill="#FF080C10"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG2_LCD" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="230" Canvas.Top="145" Width="44" FontSize="36"/>'
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG2_LCD" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="280" Canvas.Top="205" Width="130" FontSize="40"/>'
        )
        panel = _find(_page(xml, use_mph=True), sub, uv, ix_arr, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual(panel.provides({"dash": sec}), ("speed",))
        sections = cull_sections([sec], {(0, 0): set(range(len(ix_arr)))})
        fit = panel.bind(self.fit, sections)
        self.assertEqual(sections[0].subsections, [])
        self.assertEqual({q.slot for q in fit.digital_plan.quads}, {(5, 0), (6, 0), (2, 0), (2, 1), (2, 2)})

        # Verify exact 3D area conservation on the curved surface.
        orig_area = _triangle_area_3d(pos3_arr[ix_arr])
        emitted_area = sum(_quad_area_3d(q) for q in fit.digital_plan.quads)
        self.assertAlmostEqual(emitted_area, orig_area, places=6)

        # Verify every emitted vertex's Z satisfies the exact piecewise-linear curved surface (<= 1e-5 m).
        for q in fit.digital_plan.quads:
            for p in q.corners:
                xc = float(p[0]) / 0.0005
                seg = min(3, max(0, int((xc - 200.0) / 60.0)))
                x0, x1 = xs[seg], xs[seg + 1]
                z0 = 0.005 * (((x0 - 320.0) / 120.0) ** 2)
                z1 = 0.005 * (((x1 - 320.0) / 120.0) ** 2)
                u = (xc - x0) / (x1 - x0)
                z_expected = (1.0 - u) * z0 + u * z1
                self.assertAlmostEqual(float(p[2]), z_expected, places=5)

    def test_swept_disk_local_needle_planarity(self):
        # 2x2 grid + bent outer bezel strip: center [200..400, 100..300] is flat (z = 0),
        # outer rim strip [400..500] bends 6 mm out of plane (POR_992_19 pattern).
        xy = np.array(
            [
                [200.0, 100.0],
                [400.0, 100.0],
                [500.0, 100.0],
                [200.0, 300.0],
                [400.0, 300.0],
                [500.0, 300.0],
            ],
            dtype=float,
        )
        pos3 = np.array(
            [
                [0.10, -0.05, 0.0],
                [0.20, -0.05, 0.0],
                [0.25, -0.05, 0.006],
                [0.10, -0.15, 0.0],
                [0.20, -0.15, 0.0],
                [0.25, -0.15, 0.006],
            ],
            dtype=np.float32,
        )
        ix = np.array([[0, 1, 4], [0, 4, 3], [1, 2, 5], [1, 5, 4]], dtype=int)
        sec, sub, uv, _ = _make_section(xy, ix, pos3=pos3)
        # Needle pivoted at (300, 200) with radius 70 -> swept disk [230..370, 130..270] stays
        # strictly inside the flat triangles (0, 1), never touching the bent rim triangles (2, 3)!
        needle_img = _make_needle_rgba(16, 140, 0, 50, 5, 11)
        sb = """
        <Storyboard x:Key="SpeedSB">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Needle"
            Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)">
            <LinearDoubleKeyFrame KeyTime="0" Value="-120"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="120"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        xml = (
            '<Rectangle Canvas.Left="200" Canvas.Top="100" Width="300" Height="200" Fill="#FF101010"/>'
            '<Image x:Name="Needle" Source="needle.png" Canvas.Left="292" Canvas.Top="130" '
            'Width="16" Height="140" RenderTransformOrigin="0.5,0.5">'
            "<Image.RenderTransform><TransformGroup>"
            '<ScaleTransform/><SkewTransform/><RotateTransform Angle="-120"/><TranslateTransform/>'
            "</TransformGroup></Image.RenderTransform></Image>"
            '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpeedSB}"/>'
        )
        panel = _find(
            _page(xml, resources=sb, use_mph=True, max_speed=200),
            sub,
            uv,
            ix,
            fonts=self.fonts,
            images={"needle.png": needle_img},
        )
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.speed_needle)
        # Local swept-disk planarity passes even though outer bezel is bent 6 mm!
        self.assertIsNotNone(fh4_needle._needle_plane(sec, panel.speed_needle))
        fit_ok = CockpitFit(None, {}, (0.15, -0.10, 0.5), (), "", {}, {"dash": sec}, {})
        panel.bind_gauges(fit_ok)
        self.assertIn("speed", fit_ok.gauges)

        # Bumping a vertex belonging to the swept-disk triangles by 1 mm MUST reject!
        bumped = pos3.copy()
        bumped[0, 2] += 0.001
        sec_bad, sub_bad, uv_bad, _ = _make_section(xy, ix, pos3=bumped)
        panel_bad = _find(
            _page(xml, resources=sb, use_mph=True, max_speed=200),
            sub_bad,
            uv_bad,
            ix,
            fonts=self.fonts,
            images={"needle.png": needle_img},
        )
        self.assertIsNotNone(panel_bad)
        self.assertIsNone(fh4_needle._needle_plane(sec_bad, panel_bad.speed_needle))
        fit_bad = CockpitFit(None, {}, (0.15, -0.10, 0.5), (), "", {}, {"dash": sec_bad}, {})
        panel_bad.bind_gauges(fit_bad)
        self.assertNotIn("speed", fit_bad.gauges)

    def test_border_clamped_bc3_crop_for_right_edge_needle_island(self):
        # Island ending at x = 1279.6 (FER_488Pista_19 pattern: un-clamped BC3 pad would overshoot 1280).
        xy = np.array([[1080.0, 200.0], [1279.6, 200.0], [1279.6, 400.0], [1080.0, 400.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv, _ = _make_section(xy, ix)
        needle_img = _make_needle_rgba(16, 140, 0, 50, 5, 11)
        sb = """
        <Storyboard x:Key="SpeedSB">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Needle"
            Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)">
            <LinearDoubleKeyFrame KeyTime="0" Value="-120"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="120"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        xml = (
            '<Rectangle Canvas.Left="1080" Canvas.Top="200" Width="200" Height="200" Fill="#FF182028"/>'
            '<Image x:Name="Needle" Source="needle.png" Canvas.Left="1172" Canvas.Top="230" '
            'Width="16" Height="140" RenderTransformOrigin="0.5,0.5">'
            "<Image.RenderTransform><TransformGroup>"
            '<ScaleTransform/><SkewTransform/><RotateTransform Angle="-120"/><TranslateTransform/>'
            "</TransformGroup></Image.RenderTransform></Image>"
            '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpeedSB}"/>'
        )
        panel = _find(
            _page(xml, resources=sb, use_mph=True, max_speed=200),
            sub,
            uv,
            ix,
            fonts=self.fonts,
            images={"needle.png": needle_img},
        )
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.speed_needle)
        # Verify _clamped_bc3_crop + _pad_clamped_rgb produce exact edge-padded BC3-aligned tile.
        crop_s, render_s, box_n = fh4_geom._clamped_bc3_crop(np.array([1080.0, 200.0]), np.array([1279.6, 400.0]), 0.5)
        self.assertEqual(render_s[2], 640)
        self.assertEqual(crop_s[2], 644)
        self.assertEqual(box_n[2], 1280)
        src = np.full((render_s[3] - render_s[1], render_s[2] - render_s[0], 3), 99, dtype=np.uint8)
        padded = fh4_geom._pad_clamped_rgb(src, crop_s, render_s)
        self.assertEqual(padded.shape, (crop_s[3] - crop_s[1], crop_s[2] - crop_s[0], 3))
        self.assertTrue(np.all(padded == 99))


class TextureSuffixResolveTests(unittest.TestCase):
    def test_jpg_xaml_image_resolves_to_swatchbin(self):
        # CAD_ATSV_16 references a .jpg XAML image whose shipped archive texture is .swatchbin.
        xy = np.array([[200.0, 100.0], [300.0, 100.0], [300.0, 150.0], [200.0, 150.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv, _ = _make_section(xy, ix)
        ha = t_8b._horizon_a_font()
        fonts = {"Horizon_A": ha, "DG1_Arial": ha}
        xml = (
            '<Image Source="Images/CAD_ATSV_16_DGResources.jpg" Canvas.Left="200" Canvas.Top="100" Width="100" Height="50"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="230" Canvas.Top="105" Width="40" FontSize="36"/>'
        )
        img = _make_solid_rgba(100, 50, (12, 34, 56, 255))
        panel = _find(
            _page(xml),
            sub,
            uv,
            ix,
            fonts=fonts,
            images={"Images/CAD_ATSV_16_DGResources.jpg": img},
        )
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.gear)


class ReviewRegressionTests(unittest.TestCase):
    def setUp(self):
        self.ha = t_8b._horizon_a_font()
        self.fonts = {"Horizon_A": self.ha, "DG1_Arial": self.ha}
        self.fit = CockpitFit(None, {}, (), (), "", {}, {}, {})

    def test_tight_gear_composite_retries_half_scale_and_preserves_all_shift_leds(self):
        # Exact repro: 464x464 tight-gear island (68, 128)-(532, 592) + two shift-light LEDs
        # including one at y=1.5 that drops from 2 LEDs to 1 if the composite stays at 1.0x.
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
        _sec, sub, uv, _ = _make_section(xy, ix)
        sb = """
        <Storyboard x:Key="ShiftSB">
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
        children = (
            '<Rectangle Canvas.Left="68" Canvas.Top="128" Width="464" Height="464" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="230" Canvas.Top="180" Width="40" FontSize="36"/>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource ShiftSB}"/>'
            '<Rectangle x:Name="Shift_Off_1" Fill="#FF202020" Canvas.Left="620" Canvas.Top="60" Width="40" Height="40"/>'
            '<Rectangle x:Name="Shift_On_1" Fill="#FFFF2020" Canvas.Left="625" Canvas.Top="65" Width="30" Height="30" Visibility="Hidden"/>'
            '<Rectangle x:Name="Shift_Off_2" Fill="#FF202020" Canvas.Left="740" Canvas.Top="1" Width="40" Height="41"/>'
            '<Rectangle x:Name="Shift_On_2" Fill="#FF20FF20" Canvas.Left="745" Canvas.Top="6" Width="30" Height="30" Visibility="Hidden"/>'
        )
        page_led = _page(children, resources=sb, max_rpm=8000)
        panel = _find(page_led, sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        # Both shift-light LED islands MUST be preserved!
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.tach.islands), 2)
        # Part 9A-2 escalates to 2048x2048 FORZA_Dashboard2K so composite fits at native 1.0x with both LEDs.
        self.assertEqual((panel.atlas_w, panel.atlas_h), (2048, 2048))
        self.assertEqual(len(panel.composites), 1)
        self.assertEqual(panel.composites[0].comp_scale, 1.0)
        self.assertIsNotNone(panel.composites[0].gear)
        # On a single 512x512 tier, tight-gear composite still retries at comp_scale=0.5 preserving both LEDs.
        res_512, _ = gauges._find_islands_at(
            page_led, lambda _: None, None, self.fonts, self.fonts, [("dash", sub, uv, ix)], atlas_w=512, atlas_h=512
        )
        self.assertIsNotNone(res_512[5])
        self.assertEqual(len(res_512[5].islands), 2)
        self.assertEqual(len(res_512[6]), 1)
        self.assertEqual(res_512[6][0].comp_scale, 0.5)

    def test_atlas_strip_columns_never_overwrite_occupied_backing_tiles(self):
        # Exact repro: gear island (68, 128)-(532, 592) + speed island (640, 120)-(1060, 300).
        # Speed backing occupies [0, 428) x [0, 188) and 3 speed columns take [440, 512), so a
        # 16 px gear column at [424, 440) would overlap [424, 428) of the speed backing -> must NOT overlap!
        xy = np.array(
            [
                [68.0, 128.0],
                [532.0, 128.0],
                [532.0, 592.0],
                [68.0, 592.0],
                [640.0, 120.0],
                [1060.0, 120.0],
                [1060.0, 300.0],
                [640.0, 300.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        _sec, sub, uv, _ = _make_section(xy, ix)
        children = (
            '<Rectangle Canvas.Left="68" Canvas.Top="128" Width="464" Height="464" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="230" Canvas.Top="180" Width="40" FontSize="36"/>'
            '<Rectangle Canvas.Left="640" Canvas.Top="120" Width="420" Height="180" Fill="#FF201010"/>'
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="760" Canvas.Top="170" Width="120" FontSize="40"/>'
        )
        panel = _find(_page(children, use_mph=False), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.speed)
        # Collect every 4px BC3-aligned atlas region (all backings + all strip columns) and verify zero overlap!
        boxes: list[tuple[int, int, int, int]] = []
        if panel.speed is not None:
            ch, cw = panel.speed.comp_pixels.shape[:2]
            boxes.append(
                (
                    panel.speed.comp_dst_x,
                    panel.speed.comp_dst_y,
                    panel.speed.comp_dst_x + ((cw + 3) // 4) * 4,
                    panel.speed.comp_dst_y + ((ch + 3) // 4) * 4,
                )
            )
            for col in panel.speed.columns:
                boxes.append((col.col_x, 0, col.col_x + col.col_w, panel.atlas_h))
        for comp in panel.composites:
            ch, cw = comp.comp_pixels.shape[:2]
            boxes.append(
                (
                    comp.comp_dst_x,
                    comp.comp_dst_y,
                    comp.comp_dst_x + ((cw + 3) // 4) * 4,
                    comp.comp_dst_y + ((ch + 3) // 4) * 4,
                )
            )
            if comp.gear is not None:
                boxes.append((comp.gear.col_x, 0, comp.gear.col_x + comp.gear.col_w, panel.atlas_h))
            if comp.speed is not None:
                for col in comp.speed.columns:
                    boxes.append((col.col_x, 0, col.col_x + col.col_w, panel.atlas_h))
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                self.assertTrue(
                    a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3],
                    f"Atlas regions overlap: {a} vs {b}",
                )

    def test_post_needle_same_colour_overlay_rejected_in_standalone_and_composite_modes(self):
        # Exact repro: opaque 16x12 rectangle at (312, 120) matching dial backing #FF101010 drawn AFTER
        # the needle covers the needle tip and MUST reject despite matching backing RGB.
        xy = np.array([[200.0, 100.0], [440.0, 100.0], [440.0, 340.0], [200.0, 340.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        _sec, sub, uv, _ = _make_section(xy, ix)
        needle_img = _make_needle_rgba(20, 200, 0, 40, 6, 14)
        sb = """
        <Storyboard x:Key="SpeedSB">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Speedo_Needle"
            Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)">
            <LinearDoubleKeyFrame KeyTime="0" Value="-120"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="120"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        needle_xml = (
            '<Image x:Name="Speedo_Needle" Source="needle.png" Canvas.Left="310" Canvas.Top="120" '
            'Width="20" Height="200" RenderTransformOrigin="0.5,0.5">'
            "<Image.RenderTransform><TransformGroup>"
            '<ScaleTransform/><SkewTransform/><RotateTransform Angle="-120"/><TranslateTransform/>'
            "</TransformGroup></Image.RenderTransform></Image>"
        )
        speed_xml = (
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="280" Canvas.Top="135" Width="80" FontSize="28"/>'
        )
        same_col_cover = '<Rectangle Canvas.Left="312" Canvas.Top="120" Width="16" Height="12" Fill="#FF101010"/>'
        same_col_clear = '<Rectangle Canvas.Left="202" Canvas.Top="102" Width="10" Height="10" Fill="#FF101010"/>'

        # 1. Composite (Speed + AnalogSpeed needle): same-colour cover over needle tip MUST reject.
        xml_comp_bad = (
            '<Rectangle Canvas.Left="200" Canvas.Top="100" Width="240" Height="240" Fill="#FF101010"/>'
            + speed_xml
            + needle_xml
            + same_col_cover
            + '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpeedSB}"/>'
        )
        self.assertIsNone(
            _find(
                _page(xml_comp_bad, resources=sb, use_mph=True, max_speed=200),
                sub,
                uv,
                ix,
                fonts=self.fonts,
                images={"needle.png": needle_img},
            )
        )
        # Same-colour rect outside the swept disk -> ACCEPTED.
        xml_comp_ok = xml_comp_bad.replace(same_col_cover, same_col_clear)
        self.assertIsNotNone(
            _find(
                _page(xml_comp_ok, resources=sb, use_mph=True, max_speed=200),
                sub,
                uv,
                ix,
                fonts=self.fonts,
                images={"needle.png": needle_img},
            )
        )

        # 2. Standalone AnalogSpeed needle: same-colour cover over needle tip MUST also reject!
        xml_std_bad = (
            '<Rectangle Canvas.Left="200" Canvas.Top="100" Width="240" Height="240" Fill="#FF101010"/>'
            + needle_xml
            + same_col_cover
            + '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpeedSB}"/>'
        )
        self.assertIsNone(
            _find(
                _page(xml_std_bad, resources=sb, use_mph=True, max_speed=200),
                sub,
                uv,
                ix,
                fonts=self.fonts,
                images={"needle.png": needle_img},
            )
        )

    def test_uv_degenerate_3d_face_rejects_cleanly_without_t_junctions(self):
        # Exact repro: tall-gear island (200, 50)-(440, 670) plus a 10 mm raised edge triangle
        # collapsed to degenerate UV (440, 360) sharing edge (1, 2) with the sliced dial.
        # Slicing rejects the island cleanly (preserving all 3 original triangles = 38,750 mm^2
        # with zero dropped area and zero T-junctions along the shared edge).
        xy = np.array(
            [
                [200.0, 50.0],
                [440.0, 50.0],
                [440.0, 670.0],
                [200.0, 670.0],
                [440.0, 360.0],
            ],
            dtype=float,
        )
        pos3 = np.array(
            [
                [0.100, -0.025, 0.0],
                [0.220, -0.025, 0.0],
                [0.220, -0.335, 0.0],
                [0.100, -0.335, 0.0],
                [0.220, -0.180, 0.010],
            ],
            dtype=np.float32,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [1, 2, 4]], dtype=int)
        sec, sub, uv, pos3_arr = _make_section(xy, ix, pos3=pos3)
        xml = (
            '<Rectangle Canvas.Left="200" Canvas.Top="50" Width="240" Height="620" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="300" Canvas.Top="300" Width="40" FontSize="36"/>'
        )
        panel = _find(_page(xml), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        sections = cull_sections([sec], {(0, 0): {0, 1, 2}})
        fit = panel.bind(self.fit, sections)
        # Cleanly rejected: all 3 original triangles remain untouched in the static mesh (38,750 mm^2, 0 T-junctions).
        self.assertIs(fit, self.fit)
        self.assertEqual(len(sections[0].subsections[0].indices), 9)
        self.assertAlmostEqual(_triangle_area_3d(pos3_arr[ix]), 0.03875, places=5)

    def test_standalone_speed_needle_retries_half_scale_and_preserves_all_shift_leds(self):
        # Exact repro: border-clamped 464x464 AnalogSpeed island at (0.5, 128)-(464.5, 592) with
        # Speedo_Needle at (222.5, 260) + two 40x40 shift-light LEDs (second at y=1.5).
        # Must retry standalone speed_needle at 0.5x so BOTH LEDs + 0.5x speed needle fit!
        xy = np.array(
            [
                [0.5, 128.0],
                [464.5, 128.0],
                [464.5, 592.0],
                [0.5, 592.0],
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
        _sec, sub, uv, _ = _make_section(xy, ix)
        needle_img = _make_needle_rgba(20, 200, 0, 40, 6, 14)
        sb = """
        <Storyboard x:Key="ShiftSB">
          <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Shift_On_1">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.80" Value="{x:Static Visibility.Visible}"/>
          </ObjectAnimationUsingKeyFrames>
          <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Shift_On_2">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.90" Value="{x:Static Visibility.Visible}"/>
          </ObjectAnimationUsingKeyFrames>
        </Storyboard>
        <Storyboard x:Key="SpeedSB">
          <DoubleAnimationUsingKeyFrames Storyboard.TargetName="Speedo_Needle"
            Storyboard.TargetProperty="(UIElement.RenderTransform).(TransformGroup.Children)[2].(RotateTransform.Angle)">
            <LinearDoubleKeyFrame KeyTime="0" Value="-120"/>
            <LinearDoubleKeyFrame KeyTime="0:0:1" Value="120"/>
          </DoubleAnimationUsingKeyFrames>
        </Storyboard>
        """
        children = (
            '<Rectangle Canvas.Left="0" Canvas.Top="128" Width="465" Height="464" Fill="#FF101820"/>'
            '<Image x:Name="Speedo_Needle" Source="needle.png" Canvas.Left="222.5" Canvas.Top="260" '
            'Width="20" Height="200" RenderTransformOrigin="0.5,0.5">'
            "<Image.RenderTransform><TransformGroup>"
            '<ScaleTransform/><SkewTransform/><RotateTransform Angle="-120"/><TranslateTransform/>'
            "</TransformGroup></Image.RenderTransform></Image>"
            '<f:StoryboardController SeekPct="{Binding AnalogSpeed}" Target="{StaticResource SpeedSB}"/>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource ShiftSB}"/>'
            '<Rectangle x:Name="Shift_Off_1" Fill="#FF202020" Canvas.Left="620" Canvas.Top="60" Width="40" Height="40"/>'
            '<Rectangle x:Name="Shift_On_1" Fill="#FFFF2020" Canvas.Left="625" Canvas.Top="65" Width="30" Height="30" Visibility="Hidden"/>'
            '<Rectangle x:Name="Shift_Off_2" Fill="#FF202020" Canvas.Left="740" Canvas.Top="1" Width="40" Height="41"/>'
            '<Rectangle x:Name="Shift_On_2" Fill="#FF20FF20" Canvas.Left="745" Canvas.Top="6" Width="30" Height="30" Visibility="Hidden"/>'
        )
        page1 = _page(children, resources=sb, use_mph=True, max_speed=200, max_rpm=8000)
        panel = _find(page1, sub, uv, ix, fonts=self.fonts, images={"needle.png": needle_img})
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.tach.islands), 2)
        self.assertIsNotNone(panel.speed_needle)
        # Escalates to 2048x2048 FORZA_Dashboard2K so speed needle fits at native 1.0x with both LEDs.
        self.assertEqual((panel.atlas_w, panel.atlas_h), (2048, 2048))
        self.assertEqual(panel.speed_needle.scale, 1.0)
        # On a single 512x512 tier, speed_needle still retries at 0.5x preserving both LEDs.
        res1_512, _ = gauges._find_islands_at(
            page1, lambda _: needle_img, None, self.fonts, self.fonts, [("dash", sub, uv, ix)], atlas_w=512, atlas_h=512
        )
        self.assertIsNotNone(res1_512[5])
        self.assertEqual(len(res1_512[5].islands), 2)
        self.assertIsNotNone(res1_512[3])
        self.assertEqual(res1_512[3].scale, 0.5)

        # If a Speed island consumes rows [0, 240) so 512x512 must drop optional speed_needle to keep
        # both LEDs, single-tier 512x512 still drops speed_needle while full find() escalates to 2048x2048.
        xy_tight = np.vstack(
            [
                xy,
                [[800.0, 260.0], [1220.0, 260.0], [1220.0, 496.0], [800.0, 496.0]],
            ]
        )
        ix_tight = np.vstack([ix, [[12, 13, 14], [12, 14, 15]]])
        _sec2, sub2, uv2, _ = _make_section(xy_tight, ix_tight)
        extra_speed = (
            '<Rectangle Canvas.Left="800" Canvas.Top="260" Width="420" Height="236" Fill="#FF101010"/>'
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="960" Canvas.Top="340" Width="120" FontSize="36"/>'
        )
        page2 = _page(children + extra_speed, resources=sb, use_mph=True, max_speed=200, max_rpm=8000)
        res2_512, _ = gauges._find_islands_at(
            page2,
            lambda _: needle_img,
            None,
            self.fonts,
            self.fonts,
            [("dash", sub2, uv2, ix_tight)],
            atlas_w=512,
            atlas_h=512,
        )
        self.assertIsNotNone(res2_512[5])
        self.assertEqual(len(res2_512[5].islands), 2)
        self.assertIsNone(res2_512[3])
        panel2 = _find(page2, sub2, uv2, ix_tight, fonts=self.fonts, images={"needle.png": needle_img})
        self.assertIsNotNone(panel2)
        self.assertEqual((panel2.atlas_w, panel2.atlas_h), (2048, 2048))
        self.assertIsNotNone(panel2.tach)
        self.assertEqual(len(panel2.tach.islands), 2)
        self.assertIsNotNone(panel2.speed_needle)
        self.assertEqual(panel2.speed_needle.scale, 1.0)


if __name__ == "__main__":
    unittest.main()
