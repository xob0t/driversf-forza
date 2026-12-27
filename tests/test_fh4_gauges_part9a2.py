"""Unit tests for #935 Part 9A-2 parameterized multi-size atlas packing (`fh4_gauges/`).

Covers:
1. `512x512` native `1.0x` byte-identity preservation (both Volt and `FORZA_Dashboard`).
2. Non-square `1024x512` Volt escalation (horizontal overflow with `512` height sufficient),
   normalized `(u / 1024, v / 512)`, single-mip DXT5 DDS round-trip, and zero BC3 overlap/bleed.
3. Square `1024x1024` Volt escalation (tall gear/speed pitch `146 px` / `92 px`, plus wide
   `> 512 px` composite with tall speed digits whose exterior `d < 0` AA skirt exceeds 2 px).
4. `2048x2048` `FORZA_Dashboard2K` escalation (`tracks` non-empty, square-only shader),
   top-right packing beside `[0, 512) x [0, ctrl_h)` control rows, LED preservation,
   BC3 control-row decode & `pos.w == 4096` / negative layer-code vertex packing.
5. `2048x2048` Volt escalation (`> 136 px` gear / `> 87 px` speed digits with no tracks).
6. Direct `_pack_rects_2d` obstacle-aware BC3 shelf packing and failure-closed checks.
"""

from __future__ import annotations

import struct
import unittest
from io import BytesIO

import numpy as np
from PIL import Image
from tests import test_fh4_gauges_part8b as t_8b
from tests import test_fh4_gauges_part9a1 as t_9a1

from dsfforza.convert import dash_shader, dash_tracks, digital_dash
from dsfforza.convert import fh4_gauges as gauges
from dsfforza.convert.cockpit import CockpitFit
from dsfforza.convert.cockpit.visibility import cull_sections
from dsfforza.convert.fh4_gauges import resources as fh4_res
from dsfforza.convert.fh4_gauges import tach as fh4_tach


class _IdentityPlace:
    def point(self, p):
        return p

    def points_array(self, pts):
        return np.asarray(pts, dtype=np.float64)


def _decode_dxt5_rgba(w: int, h: int, rgba: bytes | bytearray) -> np.ndarray:
    dds = digital_dash.dxt5_dds(w, h, bytearray(rgba))
    return np.asarray(Image.open(BytesIO(dds)).convert("RGBA"))


def _collect_nontach_boxes(panel: gauges.Panel) -> list[tuple[str, int, int, int, int]]:
    h = panel.atlas_h
    boxes: list[tuple[str, int, int, int, int]] = []
    if panel.static is not None:
        sh, sw = panel.static.pixels.shape[:2]
        boxes.append(("static", 0, 0, ((sw + 3) // 4) * 4, ((sh + 3) // 4) * 4))
    for i, g in enumerate(panel.gears):
        boxes.append((f"gear{i}", g.col_x, 0, g.col_x + g.col_w, h))
    if panel.speed is not None:
        ch, cw = panel.speed.comp_pixels.shape[:2]
        boxes.append(
            (
                "speed_comp",
                panel.speed.comp_dst_x,
                panel.speed.comp_dst_y,
                panel.speed.comp_dst_x + ((cw + 3) // 4) * 4,
                panel.speed.comp_dst_y + ((ch + 3) // 4) * 4,
            )
        )
        boxes.extend(
            (f"speed_col{k}", col.col_x, 0, col.col_x + col.col_w, h) for k, col in enumerate(panel.speed.columns)
        )
    for nm, nhit in (("sn", panel.speed_needle), ("tn", panel.tach_needle)):
        if nhit is not None and not nhit.shared_island:
            nh, nw = nhit.pixels.shape[:2]
            boxes.append(
                (nm, nhit.dst_x, nhit.dst_y, nhit.dst_x + ((nw + 3) // 4) * 4, nhit.dst_y + ((nh + 3) // 4) * 4)
            )
    for ci, comp in enumerate(panel.composites):
        if comp.tach_range is None:
            ch, cw = comp.comp_pixels.shape[:2]
            boxes.append(
                (
                    f"comp{ci}",
                    comp.comp_dst_x,
                    comp.comp_dst_y,
                    comp.comp_dst_x + ((cw + 3) // 4) * 4,
                    comp.comp_dst_y + ((ch + 3) // 4) * 4,
                )
            )
        if comp.gear is not None:
            boxes.append((f"comp{ci}_gear", comp.gear.col_x, 0, comp.gear.col_x + comp.gear.col_w, h))
        if comp.speed is not None:
            boxes.extend(
                (f"comp{ci}_sp{k}", col.col_x, 0, col.col_x + col.col_w, h) for k, col in enumerate(comp.speed.columns)
            )
    return boxes


def _collect_tach_boxes(panel: gauges.Panel) -> tuple[list[tuple[str, int, int, int, int]], int]:
    if panel.tach is None:
        return [], 0
    ctrl_h = dash_tracks.BLOCK * ((len(panel.tach.layers) + 1) // 2)
    boxes: list[tuple[str, int, int, int, int]] = []
    for bi, b in enumerate(panel.tach.bases):
        bh, bw = b.pixels.shape[:2]
        cw, ch = ((bw + 5) // 4) * 4, ((bh + 5) // 4) * 4
        boxes.append((f"tbase{bi}", b.dst_x - 1, b.dst_y - 1, b.dst_x - 1 + cw, b.dst_y - 1 + ch))
    for li, rec in enumerate(panel.tach.layers):
        a, b, c, d = rec.uv_rect
        cw, ch = ((b - a + 5) // 4) * 4, ((d - c + 5) // 4) * 4
        boxes.append((f"tlay{li}", a - 1, c - 1, a - 1 + cw, c - 1 + ch))
    return boxes, ctrl_h


def _assert_zero_atlas_overlap(tc: unittest.TestCase, panel: gauges.Panel) -> None:
    w, h = panel.atlas_w, panel.atlas_h
    tach_boxes, ctrl_h = _collect_tach_boxes(panel)
    for nm, x0, y0, x1, y1 in tach_boxes:
        tc.assertTrue(
            x1 <= 0 or x0 >= 512 or y1 <= 0 or y0 >= ctrl_h,
            f"{nm} {(x0, y0, x1, y1)} overlaps control rows (0, 0, 512, {ctrl_h})",
        )
    rgb_boxes = [*_collect_nontach_boxes(panel), *tach_boxes]
    for nm, x0, y0, x1, y1 in rgb_boxes:
        tc.assertGreaterEqual(x0, 0, nm)
        tc.assertGreaterEqual(y0, 0, nm)
        tc.assertLessEqual(x1, w, nm)
        tc.assertLessEqual(y1, h, nm)
        tc.assertEqual((x0 % 4, y0 % 4, x1 % 4, y1 % 4), (0, 0, 0, 0), nm)
    for i, (n1, a0, a1, a2, a3) in enumerate(rgb_boxes):
        for n2, b0, b1, b2, b3 in rgb_boxes[i + 1 :]:
            tc.assertTrue(
                a2 <= b0 or a0 >= b2 or a3 <= b1 or a1 >= b3,
                f"Atlas overlap: {n1} {(a0, a1, a2, a3)} vs {n2} {(b0, b1, b2, b3)}",
            )


def _assert_zero_column_bleed(
    plan: digital_dash.DigitalPlan,
    col_x: int,
    col_w: int,
    cells: list[tuple[int, int, int]],
) -> None:
    w, h = plan.width, plan.height
    rgba1 = np.frombuffer(plan.rgba, np.uint8).reshape(h, w, 4).copy()
    dec1 = _decode_dxt5_rgba(w, h, rgba1.tobytes())
    occ = np.zeros(h, bool)
    for _, b0, b1 in cells:
        occ[b0:b1] = True
    rgba2 = rgba1.copy()
    rgba2[~occ, col_x : col_x + col_w, :3] = (255, 0, 255)
    dec2 = _decode_dxt5_rgba(w, h, rgba2.tobytes())
    for _, b0, b1 in cells:
        np.testing.assert_array_equal(dec1[b0:b1, col_x : col_x + col_w, :3], dec2[b0:b1, col_x : col_x + col_w, :3])


class MultiSizeAtlasPackerTests(unittest.TestCase):
    def setUp(self):
        self.ha = t_8b._horizon_a_font()
        self.fonts = {"Horizon_A": self.ha, "DG1_Arial": self.ha}
        self.fit = CockpitFit(None, {}, (0.0, 0.0, 1.5), (), "", {}, {}, {})

    def test_derived_cell_height_limits_match_dsf_pitches(self):
        self.assertEqual(fh4_res._gear_max_cell_px(512), 64.0)
        self.assertEqual(fh4_res._gear_max_cell_px(1024), 136.0)
        self.assertEqual(fh4_res._gear_max_cell_px(2048), 284.0)
        self.assertEqual(fh4_res._speed_max_ink_px(512), 39.0)
        self.assertEqual(fh4_res._speed_max_ink_px(1024), 87.0)
        self.assertEqual(fh4_res._speed_max_ink_px(2048), 179.0)

    def test_512_native_volt_and_tach_stay_byte_identical(self):
        # Small 56x50 gear island + 40x40 shift LED -> fits 512x512 at 1.0x without escalating.
        xy = np.array(
            [
                [200.0, 100.0],
                [256.0, 100.0],
                [256.0, 150.0],
                [200.0, 150.0],
                [400.0, 100.0],
                [440.0, 100.0],
                [440.0, 140.0],
                [400.0, 140.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        sec, sub, uv, _ = t_9a1._make_section(xy, ix)
        sb = """
        <Storyboard x:Key="ShiftSB">
          <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Led_On">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.85" Value="{x:Static Visibility.Visible}"/>
          </ObjectAnimationUsingKeyFrames>
        </Storyboard>
        """
        xml_volt = (
            '<Rectangle Canvas.Left="200" Canvas.Top="100" Width="56" Height="50" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="208" Canvas.Top="104" Width="40" FontSize="36"/>'
        )
        page_volt = t_9a1._page(xml_volt)
        panel_volt = t_9a1._find(page_volt, sub, uv, ix[:2], fonts=self.fonts)
        self.assertIsNotNone(panel_volt)
        self.assertEqual((panel_volt.atlas_w, panel_volt.atlas_h), (512, 512))
        res_512, _ = gauges._find_islands_at(
            page_volt,
            lambda _: None,
            None,
            self.fonts,
            self.fonts,
            [("dash", sub, uv, ix[:2])],
            atlas_w=512,
            atlas_h=512,
        )
        np.testing.assert_array_equal(panel_volt.gears[0].uv, res_512[1][0].uv)
        for a, b in zip(panel_volt.gears[0].tiles, res_512[1][0].tiles, strict=True):
            np.testing.assert_array_equal(a, b)

        xml_tach = (
            xml_volt
            + '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource ShiftSB}"/>'
            + '<Rectangle x:Name="Led_Off" Fill="#FF202020" Canvas.Left="400" Canvas.Top="100" Width="40" Height="40"/>'
            + '<Rectangle x:Name="Led_On" Fill="#FFFF2020" Canvas.Left="405" Canvas.Top="105" Width="30" Height="30" Visibility="Hidden"/>'
        )
        page_tach = t_9a1._page(xml_tach, resources=sb, max_rpm=8000)
        panel_tach = t_9a1._find(page_tach, sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel_tach)
        self.assertEqual((panel_tach.atlas_w, panel_tach.atlas_h), (512, 512))
        self.assertIsNotNone(panel_tach.tach)
        fit_t = panel_tach.bind(self.fit, cull_sections([sec], {(0, 0): {0, 1, 2, 3}}))
        self.assertEqual((fit_t.digital_plan.width, fit_t.digital_plan.height), (512, 512))
        self.assertEqual(len(fit_t.digital_plan.tracks), 1)
        _assert_zero_atlas_overlap(self, panel_tach)

    def test_nonsquare_1024x512_volt_escalation_and_bc3_roundtrip(self):
        # Wide 640x320 composite (Gear + compact 32px Speed) -> exceeds 512 width at 1.0x,
        # fits cleanly at 1.0x native in non-square 1024x512 Volt (512 KiB, tracks empty).
        xy = np.array([[100.0, 100.0], [740.0, 100.0], [740.0, 420.0], [100.0, 420.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        sec, sub, uv, _ = t_9a1._make_section(xy, ix)
        xml = (
            '<Rectangle Canvas.Left="100" Canvas.Top="100" Width="640" Height="320" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="160" Canvas.Top="140" Width="40" FontSize="36"/>'
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="420" Canvas.Top="180" Width="120" FontSize="32"/>'
        )
        panel = t_9a1._find(t_9a1._page(xml, use_mph=True), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (1024, 512))
        self.assertIsNone(panel.tach)
        self.assertEqual(len(panel.composites), 1)
        comp = panel.composites[0]
        self.assertEqual(comp.comp_scale, 1.0)
        self.assertEqual(comp.gear.scale, 1.0)
        self.assertEqual(comp.speed.digit_scale, 1.0)
        _assert_zero_atlas_overlap(self, panel)

        fit = panel.bind(self.fit, cull_sections([sec], {(0, 0): {0, 1}}))
        plan = fit.digital_plan
        self.assertEqual((plan.width, plan.height), (1024, 512))
        self.assertEqual(plan.tracks, [])
        # Verify normalized non-square UVs stay strictly inside [0, 1] and DXT5 1024x512 has 0 cross-cell bleed.
        for q in plan.quads:
            uvs = np.asarray(q.uvs, dtype=float)
            self.assertTrue((uvs[:, 0] >= 0.0).all() and (uvs[:, 0] <= 1.0).all())
            self.assertTrue((uvs[:, 1] >= 0.0).all() and (uvs[:, 1] <= 1.0).all())
        _assert_zero_column_bleed(plan, comp.gear.col_x, comp.gear.col_w, comp.gear.cells)
        for col in comp.speed.columns:
            _assert_zero_column_bleed(plan, col.col_x, col.col_w, col.cells)

    def test_1024x1024_volt_escalation_for_tall_speed_digits_and_wide_composite(self):
        # RAM_RebelTRX_17 / ben_bentayga_16 pattern: 640x360 composite island with tall speed
        # digits (> 39 px at 512, <= 87 px at 1024 -> escalates to 1024x1024 Volt all 1.0x).
        xy = np.array([[100.0, 100.0], [740.0, 100.0], [740.0, 460.0], [100.0, 460.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        sec, sub, uv, _ = t_9a1._make_section(xy, ix)
        xml = (
            '<Rectangle Canvas.Left="100" Canvas.Top="100" Width="640" Height="360" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="150" Canvas.Top="160" Width="40" FontSize="36"/>'
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="280" Canvas.Top="160" Width="380" FontSize="140"/>'
        )
        panel = t_9a1._find(t_9a1._page(xml, use_mph=False), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (1024, 1024))
        self.assertIsNone(panel.tach)
        comp = panel.composites[0]
        self.assertEqual(comp.comp_scale, 1.0)
        self.assertEqual(comp.gear.scale, 1.0)
        self.assertEqual(comp.speed.digit_scale, 1.0)
        _assert_zero_atlas_overlap(self, panel)

        fit = panel.bind(self.fit, cull_sections([sec], {(0, 0): {0, 1}}))
        plan = fit.digital_plan
        self.assertEqual((plan.width, plan.height), (1024, 1024))
        self.assertEqual(plan.tracks, [])
        _assert_zero_column_bleed(plan, comp.gear.col_x, comp.gear.col_w, comp.gear.cells)
        for col in comp.speed.columns:
            _assert_zero_column_bleed(plan, col.col_x, col.col_w, col.cells)

    def test_2048x2048_forza_dashboard2k_with_control_rows_leds_and_wide_composite(self):
        # FER_F12_13 / MER_E63AMG_13 pattern: shift-light LEDs + wide 760x300 composite (Gear + Speed).
        # Must escalate straight to square 2048x2048 (FORZA_Dashboard2K), place tach tiles clear of
        # [0, 512) x [0, ctrl_h) (using x >= 512 beside control rows), preserve all LEDs, and encode
        # valid FORZA_Dashboard2K control rows + pos.w == 4096 non-tach / negative tach vertex markers.
        xy = np.array(
            [
                [100.0, 200.0],
                [860.0, 200.0],
                [860.0, 500.0],
                [100.0, 500.0],
                [920.0, 60.0],
                [1000.0, 60.0],
                [1000.0, 120.0],
                [920.0, 120.0],
                [1040.0, 60.0],
                [1120.0, 60.0],
                [1120.0, 120.0],
                [1040.0, 120.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7], [8, 9, 10], [8, 10, 11]], dtype=int)
        sec, sub, uv, _ = t_9a1._make_section(xy, ix)
        sb = """
        <Storyboard x:Key="ShiftSB">
          <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Led1">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.75" Value="{x:Static Visibility.Visible}"/>
          </ObjectAnimationUsingKeyFrames>
          <ObjectAnimationUsingKeyFrames Storyboard.TargetProperty="(UIElement.Visibility)" Storyboard.TargetName="Led2">
            <DiscreteObjectKeyFrame KeyTime="0" Value="{x:Static Visibility.Hidden}"/>
            <DiscreteObjectKeyFrame KeyTime="0:0:0.90" Value="{x:Static Visibility.Visible}"/>
          </ObjectAnimationUsingKeyFrames>
        </Storyboard>
        """
        xml = (
            '<Rectangle Canvas.Left="100" Canvas.Top="200" Width="760" Height="300" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Gear" Text="{Binding Gear}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Center" Canvas.Left="160" Canvas.Top="250" Width="40" FontSize="36"/>'
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="460" Canvas.Top="280" Width="220" FontSize="80"/>'
            '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource ShiftSB}"/>'
            '<Rectangle x:Name="Off1" Fill="#FF202020" Canvas.Left="920" Canvas.Top="60" Width="80" Height="60"/>'
            '<Rectangle x:Name="Led1" Fill="#FF20FF20" Canvas.Left="930" Canvas.Top="70" Width="60" Height="40" Visibility="Hidden"/>'
            '<Rectangle x:Name="Off2" Fill="#FF202020" Canvas.Left="1040" Canvas.Top="60" Width="80" Height="60"/>'
            '<Rectangle x:Name="Led2" Fill="#FFFF2020" Canvas.Left="1050" Canvas.Top="70" Width="60" Height="40" Visibility="Hidden"/>'
        )
        panel = t_9a1._find(t_9a1._page(xml, resources=sb, use_mph=False, max_rpm=8000), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (dash_shader.HD_SIZE, dash_shader.HD_SIZE))
        self.assertIsNotNone(panel.tach)
        self.assertEqual(len(panel.tach.islands), 2)
        self.assertEqual(len(panel.tach.layers), 2)
        self.assertEqual(len(panel.composites), 1)
        comp = panel.composites[0]
        self.assertEqual(comp.comp_scale, 1.0)
        self.assertEqual(comp.gear.scale, 1.0)
        self.assertEqual(comp.speed.digit_scale, 1.0)
        # Verify at least one tach tile packed cleanly into x >= 512 at y == 0 beside control rows.
        self.assertTrue(any(b.dst_x >= 512 and b.dst_y - 1 == 0 for b in panel.tach.bases))
        _assert_zero_atlas_overlap(self, panel)

        fit = panel.bind(self.fit, cull_sections([sec], {(0, 0): {0, 1, 2, 3, 4, 5}}))
        plan = fit.digital_plan
        self.assertEqual((plan.width, plan.height), (2048, 2048))
        self.assertEqual(len(plan.tracks), 2)
        self.assertEqual(len(plan.layers), 2)
        self.assertEqual(plan.filter_cells, {})

        # Verify stride-16 vertex packing: non-tach quads keep pos.w == 4096 (bypassing Dashboard2K 4x4 clamp),
        # tach quads carry negative layer-range codes.
        verts, tris = digital_dash.vertices(plan, _IdentityPlace(), digital_dash.VANILLA_STRIDE)
        self.assertTrue(verts and tris)
        ws = {struct.unpack_from("<4h", v, 0)[3] for v in verts}
        self.assertIn(4096, ws)
        self.assertTrue(any(w < 0 for w in ws))

        # Verify DXT5 2048x2048 control rows decode accurately and gear/speed columns have zero bleed.
        dec = _decode_dxt5_rgba(2048, 2048, plan.rgba)
        for li, rec in enumerate(panel.tach.layers):
            xx, yy = (li % 2) * 256, (li // 2) * dash_tracks.BLOCK
            ctrl_bytes = bytes(int(dec[yy + 1, xx + 2 * k, 3]) for k in range(128))
            self.assertEqual(struct.unpack_from("<4H", ctrl_bytes, 52), rec.box)
            self.assertEqual(struct.unpack_from("<4H", ctrl_bytes, dash_tracks.HALF + 52), rec.uv_rect)
            self.assertEqual(ctrl_bytes[60], 0)
            self.assertEqual(struct.unpack_from("<H", ctrl_bytes, 62)[0], 8000)
        _assert_zero_column_bleed(plan, comp.gear.col_x, comp.gear.col_w, comp.gear.cells)
        for col in comp.speed.columns:
            _assert_zero_column_bleed(plan, col.col_x, col.col_w, col.cells)

    def test_2048x2048_volt_escalation_for_tall_speed_digits(self):
        # SUB_BRZ_13 pattern: trackless speed island with > 87 px ink height (FontSize=300 -> > 90 px)
        # escalates to 2048x2048 Volt (184 px pitch, 179 px max ink) at 1.0x native scale.
        xy = np.array([[60.0, 60.0], [780.0, 60.0], [780.0, 520.0], [60.0, 520.0]], dtype=float)
        ix = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
        sec, sub, uv, _ = t_9a1._make_section(xy, ix)
        xml = (
            '<Rectangle Canvas.Left="60" Canvas.Top="60" Width="720" Height="460" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Speed" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="100" Canvas.Top="100" Width="640" FontSize="300"/>'
        )
        panel = t_9a1._find(t_9a1._page(xml, use_mph=True), sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (2048, 2048))
        self.assertIsNone(panel.tach)
        self.assertIsNotNone(panel.speed)
        self.assertEqual(panel.speed.comp_scale, 1.0)
        self.assertEqual(panel.speed.digit_scale, 1.0)
        _assert_zero_atlas_overlap(self, panel)
        fit = panel.bind(self.fit, cull_sections([sec], {(0, 0): {0, 1}}))
        self.assertEqual((fit.digital_plan.width, fit.digital_plan.height), (2048, 2048))
        self.assertEqual(fit.digital_plan.tracks, [])

    def test_pack_rects_2d_avoids_control_rows_and_obstacles_without_overlap(self):
        obstacles = [(0, 0, 512, 128), (0, 128, 360, 400)]
        rects = [
            (0, 600, 200),
            (1, 500, 200),
            (2, 400, 160),
            (3, 300, 120),
            (4, 152, 80),
        ]
        placed = fh4_tach._pack_rects_2d(rects, 1800, 2048, obstacles)
        self.assertIsNotNone(placed)
        # First rect must pack beside control rows at x == 512, y == 0.
        self.assertEqual(placed[0], (512, 0))
        all_boxes = list(obstacles)
        for idx, cw, ch in rects:
            px, py = placed[idx]
            self.assertEqual((px % 4, py % 4), (0, 0))
            self.assertGreaterEqual(px, 0)
            self.assertGreaterEqual(py, 0)
            self.assertLessEqual(px + cw, 1800)
            self.assertLessEqual(py + ch, 2048)
            all_boxes.append((px, py, px + cw, py + ch))
        for i in range(len(all_boxes)):
            a = all_boxes[i]
            for j in range(i + 1, len(all_boxes)):
                b = all_boxes[j]
                self.assertTrue(a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])
        # Oversized rect fails closed.
        self.assertIsNone(fh4_tach._pack_rects_2d([(0, 1804, 100)], 1800, 2048, obstacles))

    def test_tier_escalation_preserves_existing_readout_physical_island(self):
        # Two disconnected rectangular speed islands (passenger triangles first, driver second):
        # 512x512 selects Driver ([False, False, True, True]); 2048x2048 single-tier would pick
        # Passenger ([True, True, False, False]) first. Escalation must never move an existing
        # live readout onto a different disconnected physical island.
        xy = np.array(
            [
                [40.0, 40.0],
                [1240.0, 40.0],
                [1240.0, 350.0],
                [40.0, 350.0],
                [450.0, 400.0],
                [830.0, 400.0],
                [830.0, 690.0],
                [450.0, 690.0],
            ],
            dtype=float,
        )
        ix = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        _sec, sub, uv, _ = t_9a1._make_section(xy, ix)
        xml = (
            '<Rectangle Canvas.Left="40" Canvas.Top="40" Width="1200" Height="310" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Speed_Pass" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="100" Canvas.Top="70" Width="400" FontSize="160"/>'
            '<Rectangle Canvas.Left="450" Canvas.Top="400" Width="380" Height="290" Fill="#FF101820"/>'
            '<f:FastTextBlock x:Name="Text_Speed_Drv" Text="{Binding Speed}" FontFamily="DG1_Arial" '
            'Foreground="White" TextAlignment="Right" Canvas.Left="470" Canvas.Top="420" Width="320" FontSize="160"/>'
        )
        page = t_9a1._page(xml, use_mph=True)
        meshes = [("gauges", sub, uv, ix.reshape(-1))]
        res_512, _ = gauges._find_islands_at(
            page, lambda _: None, None, self.fonts, self.fonts, meshes, atlas_w=512, atlas_h=512
        )
        self.assertIsNotNone(res_512[2])
        self.assertEqual(res_512[2].selected.tolist(), [False, False, True, True])
        res_2k, _ = gauges._find_islands_at(
            page, lambda _: None, None, self.fonts, self.fonts, meshes, atlas_w=2048, atlas_h=2048
        )
        speed_2k = [res_2k[2]] if res_2k[2] is not None else [c for c in res_2k[6] if c.speed is not None]
        self.assertEqual(len(speed_2k), 1)
        self.assertEqual(speed_2k[0].selected.tolist(), [True, True, False, False])
        self.assertFalse(gauges._result_strictly_better(res_2k, res_512))

        panel = t_9a1._find(page, sub, uv, ix, fonts=self.fonts)
        self.assertIsNotNone(panel)
        self.assertIsNotNone(panel.speed)
        self.assertEqual(panel.speed.selected.tolist(), [False, False, True, True])

    def test_tach_group_preserves_rejects_duplicated_led_layer(self):
        sel = np.array([True, True], dtype=bool)
        sub = object()
        trk0 = dash_tracks.Track(dash_tracks.Slide(1000, ((0, 0, 0, 0, 0, 0), (750, 100, 0, 0, 0, 0))), None, 8000)
        trk1 = dash_tracks.Track(dash_tracks.Slide(1000, ((0, 0, 0, 0, 0, 0), (900, 100, 0, 0, 0, 0))), None, 8000)
        tile = np.zeros((4, 4, 4), dtype=np.uint8)
        rec0 = fh4_tach._TachLayerRecord((100, 140, 200, 240), trk0, tile, (0, 4, 0, 4))
        rec1 = fh4_tach._TachLayerRecord((200, 240, 200, 240), trk1, tile, (4, 8, 0, 4))
        isl = fh4_tach._TachIsland("gauges", sub, sel, np.zeros((4, 4)), 0, 1, 0.5)
        base = fh4_tach._TachGroup(8000, (), (rec0, rec1), (isl,))

        # Adversarial candidate replacing LED 0 with a duplicate of LED 1 (different tracks).
        dup_diff = fh4_tach._TachGroup(8000, (), (rec1, rec1), (isl,))
        self.assertFalse(gauges._tach_group_preserves(dup_diff, base))

        # Adversarial candidate with identical track curves at disjoint LED positions (LED 0 replaced by LED 1).
        rec0_same = fh4_tach._TachLayerRecord((100, 140, 200, 240), trk1, tile, (0, 4, 0, 4))
        base_same = fh4_tach._TachGroup(8000, (), (rec0_same, rec1), (isl,))
        self.assertFalse(gauges._tach_group_preserves(dup_diff, base_same))

        # Legitimate 0.5x -> 1.0x upgrade: BC3-tightened overlapping Canvas boxes with matching tracks pass.
        rec0_hi = fh4_tach._TachLayerRecord((102, 138, 202, 238), trk0, tile, (0, 8, 0, 8))
        rec1_hi = fh4_tach._TachLayerRecord((202, 238, 202, 238), trk1, tile, (8, 16, 0, 8))
        isl_hi = fh4_tach._TachIsland("gauges", sub, sel, np.zeros((4, 4)), 0, 1, 1.0)
        cand_hi = fh4_tach._TachGroup(8000, (), (rec0_hi, rec1_hi), (isl_hi,))
        self.assertTrue(gauges._tach_group_preserves(cand_hi, base))


if __name__ == "__main__":
    unittest.main()
