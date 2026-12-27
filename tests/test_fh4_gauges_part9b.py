"""FH4 Tach geometry, endpoint painting and v3 wipe ABI (#935 Part 9B)."""

from __future__ import annotations

import struct
import unittest

import numpy as np
from tests import test_fh4_gauges_part9a1 as fixtures
from tests import test_fh4_gauges_part9a2 as atlas

from dsfforza.convert import dash_tracks
from dsfforza.convert import fh4_gauges as gauges
from dsfforza.convert.cockpit import CockpitFit
from dsfforza.convert.cockpit.visibility import cull_sections
from dsfforza.convert.fh4_gauges import wipe

_GROUP = "(UIElement.RenderTransform).(TransformGroup.Children)"
_SCALE = _GROUP + "[0].(ScaleTransform.ScaleX)"
_SHIFT = _GROUP + "[1].(TranslateTransform.X)"
_QUADRA = ((0, 1), (0.5, 36.223), (1, 69.217))
_F40_SCALE = ((0, 0), (0.1, 0.082), (0.2, 0.135), (0.3, 0.185), (0.5, 0.43), (0.7, 0.663), (0.8, 0.791), (1, 1))
_F40_WIDTH = ((0.2, 585), (0.3, 580), (0.7, 589.39571428571423), (0.8, 585), (0.9, 595), (1, 593.154))


def _track(prop, keys, name="Bar"):
    frames = "".join(f'<EasingDoubleKeyFrame KeyTime="{t}" Value="{v}"/>' for t, v in keys)
    return (
        f'<DoubleAnimationUsingKeyFrames Storyboard.TargetProperty="{prop}" Storyboard.TargetName="{name}">'
        f"{frames}</DoubleAnimationUsingKeyFrames>"
    )


def _page(tracks=None, *, width=5.334, origin="0,0.5", extra="", resources="", rpm=8000):
    if tracks is None:
        tracks = _track(_SCALE, _QUADRA)
    return fixtures._page(
        '<f:StoryboardController SeekPct="{Binding Tach}" Target="{StaticResource Tach}"/>'
        '<Canvas Canvas.Left="90" Canvas.Top="40">'
        f'{extra}<Rectangle x:Name="Bar" Canvas.Left="10" Canvas.Top="8.25" Height="26" Width="{width}" '
        f'Fill="#FFF41457" RenderTransformOrigin="{origin}">'
        "<Rectangle.RenderTransform><TransformGroup><ScaleTransform/><TranslateTransform/>"
        "</TransformGroup></Rectangle.RenderTransform></Rectangle></Canvas>",
        resources=f'<Storyboard x:Key="Tach">{tracks}</Storyboard>{resources}',
        max_rpm=rpm,
    )


def _panel(page, right=480):
    xy = np.array([[95, 42], [right, 42], [right, 82], [95, 82]], float)
    ix = np.array([[0, 1, 2], [0, 2, 3]])
    sec, sub, uv, _ = fixtures._make_section(xy, ix)
    return fixtures._find(page, sub, uv, ix, fonts={}), sec


class WipeTests(unittest.TestCase):
    def test_f40_combined_derivative_and_inverse(self):
        page = _page(
            _track(_SCALE, _F40_SCALE) + _track("(FrameworkElement.Width)", _F40_WIDTH), width=593.154, rpm=10000
        )
        plan = gauges._parse_tach_plan(page)
        self.assertEqual(plan.tracks, {})
        bar = plan.wipes["Bar"]
        self.assertAlmostEqual(bar.far.pos[1], 10 + 0.082 * (593.154 + 585) / 2)
        self.assertAlmostEqual(min((np.diff(bar.far.pos) - np.abs(bar.far.q)) / np.diff(bar.times)), 280.75)
        # Independent forward evaluation at the recovered crossing time.
        pixels = np.arange(100, 693)
        t = bar.thresholds(pixels, 90, 1)
        w = np.interp(t, *zip((0, 593.154), *_F40_WIDTH, strict=True))
        s = np.interp(t, *zip(*_F40_SCALE, strict=True))
        np.testing.assert_allclose(100 + w * s, pixels + 0.5, rtol=0, atol=1e-12)
        last = bar.thresholds(np.array([693]), 90, 1)[0]
        self.assertAlmostEqual(
            100 + np.interp(last, *zip(*_F40_WIDTH, strict=True)) * np.interp(last, *zip(*_F40_SCALE, strict=True)),
            693.077,
        )
        self._check_abi(page, 710, 2048, 10000)

    def _check_abi(self, page, right, size, rpm):
        panel, sec = _panel(page, right)
        self.assertEqual((panel.atlas_w, panel.atlas_h), (size, size))
        atlas._assert_zero_atlas_overlap(self, panel)
        fit = CockpitFit(None, {}, (0.0, 0.0, 1.5), (), "", {}, {}, {})
        plan = panel.bind(fit, cull_sections([sec], {(0, 0): {0, 1}})).digital_plan
        (rec,) = panel.tach.layers
        self.assertTrue(rec.track.wipe)
        a, b, c, d = rec.uv_rect
        h, w = rec.tile.shape[:2]
        self.assertEqual((w, h), (((b - a + 5) // 4) * 4, ((d - c + 5) // 4) * 4))
        raw = np.frombuffer(plan.rgba, np.uint8).reshape(size, size, 4)
        np.testing.assert_array_equal(raw[c - 1 : c - 1 + h, a - 1 : a - 1 + w], rec.tile)
        decoded = atlas._decode_dxt5_rgba(size, size, plan.rgba)
        ctrl = decoded[1, :256:2, 3].tobytes()
        self.assertEqual(ctrl[60:64], struct.pack("<BBH", 0, 128, rpm))
        self.assertEqual(struct.unpack_from("<4H", ctrl, 52), rec.box)
        self.assertEqual(struct.unpack_from("<4H", ctrl, dash_tracks.HALF + 52), rec.uv_rect)
        return panel

    def test_quadra_initial_fill_aa_and_foreground(self):
        # Declared before the bar but painted above it. Both absolute subpaths
        # use a nonzero data origin and stretch to twice their original width.
        path = (
            '<Path Panel.ZIndex="1" Canvas.Left="22" Canvas.Top="8.25" Width="12" Height="26" '
            'Stretch="Fill" Fill="#FF811837" Data="M1,2 L3,2 3,3 1,3 z M5,2 L7,2 7,3 5,3 z"/>'
        )
        page = _page(extra=path)
        bar = gauges._parse_tach_plan(page).wipes["Bar"]
        self.assertAlmostEqual(bar.thresholds(np.array([105]), 90, 1)[0], 0.333 / (5.334 * 35.223 * 2))
        panel = self._check_abi(page, 480, 512, 8000)
        (base,) = panel.tach.bases
        (rec,) = panel.tach.layers
        self.assertEqual(rec.box, (105, 470, 48, 75))
        # Derive the base crop's page origin from its UV and first vertex.
        uv = panel.tach.islands[0].uv4[0]
        x, y = np.rint(uv[2:] + [640, 360] - uv[:2] * 512 + [base.dst_x, base.dst_y]).astype(int)

        def initial(px, py):
            return tuple(base.pixels[py - y, px - x])

        def full(px, py):
            return tuple(rec.tile[py - 48 + 1, px - 105 + 1, :3])

        self.assertEqual(initial(100, 50), (244, 20, 87))
        self.assertEqual(initial(105, 50), (81, 7, 29))
        self.assertEqual(initial(106, 50), (0, 0, 0))
        self.assertEqual(full(106, 50), (244, 20, 87))
        self.assertEqual(full(106, 48), (183, 15, 65))
        for px in (112, 115, 120, 123):
            self.assertEqual(initial(px, 50), (129, 24, 55))
            self.assertEqual(full(px, 50), initial(px, 50))
        self.assertEqual(full(118, 50), (244, 20, 87))

    def test_path_culling_and_rectangles_only(self):
        path = (
            '<Path Width="10" Height="10" Canvas.Left="20" Canvas.Top="12" Stretch="Fill" Fill="White" '
            'Data="M0,0 C1,2 2,1 3,0 z"><Path.RenderTransform><TranslateTransform X="500"/>'
            "</Path.RenderTransform></Path>"
        )
        self.assertIsNotNone(_panel(_page(extra=path))[0])
        self.assertIsNone(_panel(_page(extra=path.replace('X="500"', 'X="0"')))[0])
        for data in ("M0,0 L1,1 1,0 0,1 z", "M0,0 L1,0 1,1 0,1", "M0,0 L1,0 1,1 0,1 z " * 2):
            self.assertIsNone(wipe.path_rects(data, (0, 0, 20, 20)))

    def test_no_returning_pixels_or_bad_timing(self):
        valid = _track(_SCALE, ((0, 1), (1, 3)))
        for tracks in (
            # Larger at t=1, but product (1+2t)(3-1.5t) returns after t=.75.
            valid + _track("Width", ((0, 3), (1, 1.5))),
            valid + _track(_SHIFT, ((0, 0), (1, 1))),
            valid + valid,
            _track(_SCALE, ((0, 0), (0.5, 2), (0.5, 3), (1, 4))),
            _track(_SCALE, ((0, 0), (1, "inf"))),
            valid.replace('Value="3"', 'Value="3" EasingFunction="ease"'),
            valid.replace('Value="3"/>', 'Value="3"><EasingDoubleKeyFrame.EasingFunction/></EasingDoubleKeyFrame>'),
            valid.replace("EasingDoubleKeyFrame", "DiscreteDoubleKeyFrame"),
            valid.replace("[0]", "[1]"),
        ):
            with self.subTest(tracks=tracks):
                self.assertIsNone(gauges._parse_tach_plan(_page(tracks)))

    def test_vertical_and_opposite_edge(self):
        tracks = _track(_SCALE.replace("ScaleX", "ScaleY"), ((0, 0), (1, 1))).replace("EasingDouble", "LinearDouble")
        bar = gauges._parse_tach_plan(_page(tracks, origin="0,1")).wipes["Bar"]
        self.assertEqual(bar.bounds((90, 40), 0), (100, 74.25, 105.334, 74.25))
        self.assertAlmostEqual(bar.thresholds(np.array([60]), 40, 1)[0], (74.25 - 60.5) / 26)

    def test_nested_translation_and_scale(self):
        # Scale about the centre while translating to the right. Left still
        # moves outward by 3 px and right by 7 px.
        tracks = _track(_SCALE, ((0, 1), (1, 2))) + _track(_SHIFT, ((0, 0), (1, 2)))
        bar = gauges._parse_tach_plan(_page(tracks, width=10, origin="0.5,0")).wipes["Bar"]
        np.testing.assert_allclose(bar.thresholds(np.array([98, 112]), 90, 1), [1.5 / 3, 2.5 / 7])

    def test_other_motion_colour_and_literal_readouts_fail_closed(self):
        marker = '<Rectangle x:Name="Mark" Canvas.Left="40" Canvas.Top="10" Width="10" Height="10" Fill="White"/>'
        colour = (
            '<ColorAnimationUsingKeyFrames Storyboard.TargetName="Mark" '
            'Storyboard.TargetProperty="(Shape.Fill).(SolidColorBrush.Color)"/>'
        )
        for other in (colour, _track(_SHIFT, ((0, 0), (1, 100)), "Mark")):
            self.assertIsNone(_panel(_page(_track(_SCALE, _QUADRA) + other, extra=marker))[0])
        boost = '<Storyboard x:Key="Boost">' + _track("Width", ((0, 1), (1, 60)), "Mark") + "</Storyboard>"
        controller = '<f:StoryboardController SeekPct="{Binding BoostAnim}" Target="{StaticResource Boost}"/>'
        self.assertIsNone(_panel(_page(extra=marker + controller, resources=boost))[0])
        self.assertIsNone(gauges._parse_tach_plan(_page(extra=controller.replace("Resource Boost", "Resource Tach"))))
        self.assertIsNone(_panel(_page(extra=marker.replace("Fill=", 'OpacityMask="mask" Fill=')))[0])
        text = '<f:FastTextBlock Text="123" Width="25" FontSize="14" Canvas.Left="40" Canvas.Top="10"/>'
        self.assertIsNone(_panel(_page(extra=text))[0])

    def test_existing_led_signatures_survive_an_unrelated_wipe(self):
        led = _track("Opacity", ((0, 0), (0.75, 1), (1, 1)), "Led")
        extra = '<Rectangle x:Name="Led" Canvas.Left="700" Width="10" Height="10" Fill="White"/>'
        old = gauges._parse_tach_plan(_page(led, extra=extra))
        plan = gauges._parse_tach_plan(_page(led + _track(_SCALE, _QUADRA), extra=extra))
        self.assertEqual(plan.tracks, old.tracks)
        panel, _ = _panel(_page(led + _track(_SCALE, _QUADRA), extra=extra))
        (rec,) = panel.tach.layers
        led_track = dash_tracks.Track(rec.track.progress, None, 8000)
        self.assertFalse(gauges._layers_preserve(((rec.track, rec.box),), ((led_track, rec.box),)))
