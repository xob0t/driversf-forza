"""Live paint palettes, grade limits and Forza clearcoat (research/paint-re.md)."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import math
import os
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from dsfforza import REPO
from dsfforza.build import port_car
from dsfforza.build.forza_roster import Source
from dsfforza.convert import paint
from dsfforza.formats.chnk import Entry

F50_RED = paint.ForzaColour(1, (0xC0, 0x00, 0x00), False, "Red")  # FER_F50GT_96, the F40
BLUE = paint.ForzaColour(1, (0x03, 0x6B, 0xE3), True, "Blue")  # NIS_370Z_10
GREY = paint.ForzaColour(1, (0x99, 0x99, 0x99), False, "Gray")
WHITE = paint.ForzaColour(1, (0xFC, 0xFC, 0xFC), True, "White")
BLACK = paint.ForzaColour(1, (0x06, 0x06, 0x06), False, "Black")


class Albedo(unittest.TestCase):
    def test_precoat_swatches_at_reference_light(self):
        # The inverse targets the panel before transmission. ClearDay also
        # lifts the red swatch's green and blue channels (section 7).
        def panel(colour):
            return 255 * paint.screen(paint.LIGHT_REF * np.array(paint.swatch_albedo(colour.rgb)))

        np.testing.assert_allclose(panel(GREY), GREY.rgb, atol=1)
        red = panel(F50_RED)
        self.assertAlmostEqual(red[0], 0xC0, delta=6)
        self.assertLess(max(red[1:]), 100)
        a = paint.swatch_albedo(F50_RED.rgb)
        self.assertLess(max(a[1:]), 0.005)

    def test_black_point_keeps_source_differences(self):
        # With a known linear forward transfer, check the target independently
        # from the game's cross-channel grade and gamut limits.
        black = np.array([4, 5, 7]) / 255
        with mock.patch.object(paint, "screen", side_effect=lambda h, _la: paint.encode_srgb(black + h)):
            for colour in ((0, 35, 0), (0, 11, 31), (35, 2, 2), (6, 6, 6), (128, 128, 128)):
                swatch = np.array([paint.srgb_to_linear(c / 255) for c in colour])
                base = paint._solve(swatch, 1, paint.LA_REF, 60, black)
                expected = swatch - np.minimum(swatch.min(), black)
                np.testing.assert_allclose(base, expected, atol=1.01e-4)

    def test_dark_hues_above_grade_black(self):
        # Check signed colour differences after the real forward transfer.
        # Pure chroma magnitude cannot distinguish green from magenta.
        for rgb, metallic in (((0, 35, 0), False), ((0, 11, 31), True), ((35, 2, 2), True), ((15, 12, 38), False)):
            with self.subTest(rgb=rgb):
                q = paint.shade(paint.ForzaColour(1, rgb, metallic, ""))
                hdr = paint.LIGHT_REF * np.array(paint.apparent(q))
                signal = paint.grade3d(paint.tonemap(hdr, paint.exposure(paint.LA_REF))) - paint.grade_lut()[0, 0, 0]
                source = np.array([paint.srgb_to_linear(c / 255) for c in rgb])
                self.assertEqual(signal.argmax(), source.argmax())
                self.assertGreater((signal - signal.mean()) @ (source - source.mean()), 0)

    def test_capped_at_the_knee(self):
        # The brightest panel still fits the grade, even after rounding the palette.
        for colour in (BLUE, WHITE):
            a = np.array(paint.swatch_albedo(colour.rgb))
            coords = paint.tonemap(paint.LIGHT_SUN * a, paint.exposure(paint.LA_REF))
            self.assertLessEqual(coords.max(), 1 + 5e-5)
        blue = paint.swatch_albedo(BLUE.rgb)
        self.assertGreater(blue[2], blue[1])
        self.assertGreater(blue[1], blue[0])
        self.assertLess(blue[0], 0.01)

    def test_solver_clamp_is_not_a_white_solution(self):
        # At the channel ceiling the solve can return (1,1,1) even when the grade
        # needs a cooler albedo. Still search for the brightest neutral it can show.
        a = paint.albedo_for(np.ones(3))
        self.assertLess(a.max(), 1)
        self.assertLessEqual(a.max(), paint.knee(a))
        np.testing.assert_allclose(np.ptp(paint.screen(paint.LIGHT_REF * a)), 0, atol=1 / 255)

    def test_black_is_black(self):
        self.assertLess(max(paint.swatch_albedo(BLACK.rgb)), 0.003)

    def test_knee_depends_on_luminance_at_the_same_saturation(self):
        blue, red, green = [paint.knee(hue) for hue in np.eye(3)[[2, 0, 1]]]
        self.assertLess(blue, red)
        self.assertLess(red, green)
        self.assertEqual(paint.knee([0, 0, 0]), 1.0)

    def test_knee_is_independent_of_input_scale(self):
        hue = np.array([1.0, 0.65, 0.1])
        self.assertAlmostEqual(paint.knee(hue), paint.knee(0.01 * hue))


class ClearCoat(unittest.TestCase):
    def test_zero_pigment_has_no_broad_lobe_limit(self):
        black = (0.0, 0.0, 0.0)
        base, edge, _, _, cap = paint._transmitted_finish(black, paint.FORZA_BODY, (0, 0, 0))
        self.assertEqual((base, edge), (black, black))
        self.assertEqual(cap, math.inf)

    def test_diffuse_scales_match_scalar_budget_and_preserve_shape(self):
        colours = [BLACK, GREY, BLUE, WHITE]
        base = np.array([paint.swatch_albedo(c.rgb) for c in colours])
        expected = [paint._diffuse_scale(a, paint.diffuse_peak(a)) for a in base]
        scales = paint.diffuse_scales(base)
        self.assertEqual(scales.shape, (len(colours),))
        np.testing.assert_allclose(scales, expected, rtol=1e-14)
        image = base.astype(np.float32).reshape(2, 2, 3)
        np.testing.assert_allclose(paint.diffuse_scales(image), scales.reshape(2, 2))
        with np.errstate(all="raise"):
            np.testing.assert_array_equal(paint.diffuse_scales(np.zeros((2, 3))), [1.0, 1.0])
            self.assertEqual(paint.diffuse_scales(np.empty((0, 3))).shape, (0,))
        with self.assertRaises(ValueError):
            paint.diffuse_scales(np.zeros((3, 4)))

    def test_controls_share_the_clearcoat_at_every_brightness(self):
        for colour in (BLACK, GREY, BLUE, paint.ForzaColour(7, (222,) * 3, False, "White")):
            q = paint.shade(colour)
            original = paint.swatch_albedo(colour.rgb)
            if colour.rgb == (222,) * 3:
                # Above bright-pass onset, highlights map inside the uniform-field
                # Reinhard headroom [Y_onset, W_ref] rather than hard-clamping at
                # pure white (#810). Preserve the neutral grade target.
                self.assertLess(paint.diffuse_peak(original), 1 + paint.LA_REF + paint.BLOOM_THRESHOLD)
                bounded = np.array(q["g_vec3TintColour2"][:3])
                self.assertLess(bounded.max(), max(original))
                self.assertLess(np.ptp(paint.screen(paint.LIGHT_REF * bounded)), 1 / 255)
                self.assertLess(bounded.max(), paint.knee(bounded, bloom=True))
            else:
                self.assertEqual(q["g_vec3TintColour2"][:3], original)
            np.testing.assert_allclose(q["g_vec3TintColour3"][:3], np.array(q["g_vec3TintColour2"][:3]) * 0.1)
            self.assertEqual(q["g_fresnelpower"], 5)
            self.assertAlmostEqual(q["g_fresnelbias"], (0.55 / 2.55) ** 2)

    def test_clipped_pastels_solve_hue_through_the_grade(self):
        # FER_360_99 pale blue and cream, MG_MGA_58 pastel green.
        # A post-solve scale would move these off the swatch ray through
        # the grade's shoulder. Compare in linear light before the coat.
        # Both the real ClearDay grade and the monotone neutral-diagonal
        # fallback must reproduce all three targets without floor collapse (#811)
        # while staying strictly below the pure-white bloom ceiling (#810).
        for rgb in ((220, 231, 237), (226, 220, 207), (163, 237, 189)):
            with self.subTest(rgb=rgb):
                entry = paint.shade(paint.ForzaColour(1, rgb, False, ""))
                a = np.array(entry["g_vec3TintColour2"][:3])
                target = np.array([paint.srgb_to_linear(c / 255) for c in rgb])
                shown = paint.grade3d(paint.tonemap(paint.LIGHT_REF * a, paint.exposure(paint.LA_REF)))
                self.assertLess(shown.max(), target.max())
                self.assertLess(a.max(), paint.knee(a, bloom=True))
                self.assertGreater(a.min(), 0.1)
                np.testing.assert_allclose(shown / shown.max(), target / target.max(), atol=1 / 255)

    def test_fallback_grade_is_monotone_and_preserves_mga_pastel_green(self):
        # Offline fallback without DSF SfxMisc.fchunk (#811): the neutral diagonal
        # of paint_grade.json is monotonised and applied separably so unsampled
        # octants (green/cyan/magenta) never collapse toward grey.
        lut = paint.fallback_grade_lut()
        self.assertEqual(lut.shape, (16, 16, 16, 3))
        for axis in range(3):
            self.assertGreaterEqual(float(np.diff(lut, axis=axis)[..., axis].min()), 0.0)
        # Pure green corner keeps green dominant instead of diffusing to grey.
        self.assertGreater(lut[0, 15, 0, 1] - lut[0, 15, 0, 0], 0.7)
        self.assertGreater(lut[0, 15, 0, 1] - lut[0, 15, 0, 2], 0.7)

        rgb = (163, 237, 189)
        target = np.array([paint.srgb_to_linear(c / 255) for c in rgb])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DSF_GAME_DIR", None)
            self.assertEqual(paint.grade_source(), "fallback")
            a_pre = np.array(paint.swatch_albedo(rgb))
            self.assertGreater(a_pre.min(), 0.2)
            q = paint.shade(paint.ForzaColour(2, rgb, False, ""))
            a = np.array(q["g_vec3TintColour2"][:3])
            self.assertGreater(a.min(), 0.15)
            shown = paint.grade3d(paint.tonemap(paint.LIGHT_REF * a, paint.exposure(paint.LA_REF)))
            np.testing.assert_allclose(shown / shown.max(), target / target.max(), atol=1 / 255)

    def test_grade_switches_dynamically_and_reads_sfxmisc_from_stream_folder(self):
        # Build a synthetic SfxMisc.fchunk with a distinct ClearDay 16^3 LUT (blue-tinted)
        # so we can verify DSF_GAME_DIR changes, case-insensitive Media/ lookup, backup-parent
        # lookup, and paint.install(stream, ...) discovery without depending on installed files.
        axis = np.linspace(0, 255, 16).round().astype(np.uint8)
        r_g, g_g, b_g = np.meshgrid(axis, axis, axis, indexing="ij")
        # Stored as [b, g, r, BGRA]: swap R and B slightly via distinct black point (12, 8, 4).
        vol = np.zeros((16, 16, 16, 4), dtype=np.uint8)
        vol[..., 2] = np.maximum(r_g.transpose(2, 1, 0), 12)  # R
        vol[..., 1] = np.maximum(g_g.transpose(2, 1, 0), 8)  # G
        vol[..., 0] = np.maximum(b_g.transpose(2, 1, 0), 4)  # B
        vol[..., 3] = 255
        sfx_bytes = b"HEAD" + paint.GRADE_UID + b"\x00" * 8 + b"DDS " + b"\x00" * 124 + vol.tobytes()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            media = root / "Media"
            media.mkdir()
            (media / "sfxmisc.fchunk").write_bytes(sfx_bytes)
            (root / "Install").mkdir()
            sp = root / "Install" / "dngvehicles.sp"
            sp.write_bytes(b"")
            backup_inst = root / "dsfcars-backup" / "Install"
            backup_inst.mkdir(parents=True)
            backup_sp = backup_inst / "dngvehicles.sp"
            backup_sp.write_bytes(b"")

            self.assertEqual(paint.find_grade_file(root), media / "sfxmisc.fchunk")
            self.assertEqual(paint.find_grade_file(sp), media / "sfxmisc.fchunk")
            self.assertEqual(paint.find_grade_file(root / "dsfcars-backup"), media / "sfxmisc.fchunk")
            self.assertEqual(paint.find_grade_file(backup_sp), media / "sfxmisc.fchunk")

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("DSF_GAME_DIR", None)
                self.assertEqual(paint.grade_source(), "fallback")
                a_fb = paint.swatch_albedo((153, 153, 153))

                # Changing DSF_GAME_DIR in-process switches immediately with no stale cache.
                os.environ["DSF_GAME_DIR"] = str(root)
                self.assertEqual(paint.grade_source(), "game")
                np.testing.assert_allclose(paint.grade_lut()[0, 0, 0], [12 / 255, 8 / 255, 4 / 255])
                a_game = paint.swatch_albedo((153, 153, 153))
                self.assertNotEqual(a_fb, a_game)

                # Unsetting DSF_GAME_DIR again reverts cleanly to fallback; install(stream)
                # still discovers media/SfxMisc.fchunk from stream.name!
                os.environ.pop("DSF_GAME_DIR", None)
                self.assertEqual(paint.grade_source(), "fallback")
                self.assertEqual(paint.swatch_albedo((153, 153, 153)), a_fb)

                def chunk(tag, *children):
                    return Entry(tag, 0, 0, 0, 2, None, children=list(children))

                tint = struct.pack("<32s4fI", b"g_vec3TintColour2", 0, 0, 0, 1, 3)
                template = chunk("SPSP", Entry("MARP", 0, len(tint), 0, 2, None, payload=tint))
                full = chunk("VEHC", chunk("NONR", chunk("SPSR", chunk("SPSS", template))))
                with sp.open("rb") as stream:
                    report = paint.install(stream, full, [GREY])
                self.assertEqual(report["grade"], "game")
                installed_c2 = paint.marp_value(
                    full.children[0].children[0].children[0].children[0].children[0].payload
                )
                np.testing.assert_allclose(installed_c2[:3], a_game, atol=1e-5)
                # After install(), outside the stream context, source returns to fallback.
                self.assertEqual(paint.grade_source(), "fallback")

    def test_green_with_known_nonlinear_grade(self):
        # Exercise the full green target even on CI without the game's LUT.
        # Bypass the palette caches while using a synthetic transfer.
        axis = np.linspace(0, 1, 5) ** 2
        lut = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), axis=-1)
        rgb = (163, 237, 189)
        target = np.array([paint.srgb_to_linear(c / 255) for c in rgb])
        with mock.patch.object(paint, "grade_lut", return_value=lut):
            a = paint.albedo_for(np.array(rgb) / 255, bloom=True)
        shown = paint.grade3d(paint.tonemap(paint.LIGHT_REF * a, paint.exposure(paint.LA_REF)), lut)
        self.assertLess(shown.max(), target.max())
        self.assertLess(a.max(), paint.knee(a, bloom=True))
        np.testing.assert_allclose(shown / shown.max(), target / target.max(), atol=1 / 255)

    def test_transmission_uses_finish_parameters(self):
        body = {"FresnelIndex": 1.2, "FresnelScalar": 0.1}
        entry = paint.shade(paint.ForzaColour(1, (255,) * 3, True, "White", body))
        self.assertAlmostEqual(entry["g_fresnelbias"], (0.2 / 2.2) ** 2)
        self.assertEqual(entry["g_fresnelpower"], 5)
        np.testing.assert_allclose(entry["g_vec3TintColour3"][:3], np.array(entry["g_vec3TintColour2"][:3]) * 0.9)

    def test_extra_colour_layer_keeps_the_existing_mapping(self):
        # Saturating FresnelScalar (> 1) and nonpositive FresnelIndex cannot be expressed
        # by the Schlick transmission rule (Tint3 == Tint2), while bright finishes still
        # receive ClearDay's bloom highlight bound (#810).
        for body in ({"FresnelScalar": 1.1}, {"FresnelIndex": 0.0}):
            q = paint.shade(paint.ForzaColour(1, WHITE.rgb, True, "White", body))
            expected = tuple(map(float, paint.albedo_for(np.array(WHITE.rgb) / 255, relative=False, bloom=True)))
            self.assertEqual(q["g_vec3TintColour2"][:3], expected)
            self.assertEqual(q["g_vec3TintColour3"], q["g_vec3TintColour2"])
            q_mid = paint.shade(paint.ForzaColour(1, GREY.rgb, True, "Gray", body))
            self.assertEqual(q_mid["g_vec3TintColour2"][:3], paint.swatch_albedo(GREY.rgb, relative=False))
            self.assertEqual(q_mid["g_vec3TintColour3"], q_mid["g_vec3TintColour2"])

    def test_metal_scale_without_two_tone_receives_schlick_transmission(self):
        # Forza 0x7a3e8 applies (1 - fr) after MetalColor blending, and paint.py does not
        # use Tint3 for MetalColor when TwoToneScale == 0 (#733).
        for rgb, body in (
            ((0xFF, 0xFF, 0xF5), {"MetalScale": 0.03}),  # TOY_RAV4Sport_04 [0]
            ((0xFA, 0xFA, 0xFA), {"MetalScale": 0.03}),  # TOY_RAV4Sport_04 [1]
            (GREY.rgb, {"MetalScale": 0.5}),
            ((0x10, 0x40, 0x93), {"MetalScale": 0.7, "FresnelIndex": 1.4, "FresnelScalar": 0.8}),
        ):
            with self.subTest(rgb=rgb, body=body):
                q = paint.shade(paint.ForzaColour(1, rgb, True, "", body))
                full = paint.FORZA_BODY | paint.FORZA_METALLIC_BODY | body
                f0 = ((full["FresnelIndex"] - 1.0) / (full["FresnelIndex"] + 1.0)) ** 2
                self.assertEqual(q["g_fresnelpower"], 5.0)
                self.assertAlmostEqual(q["g_fresnelbias"], f0)
                np.testing.assert_allclose(
                    q["g_vec3TintColour3"][:3],
                    np.array(q["g_vec3TintColour2"][:3]) * (1.0 - full["FresnelScalar"]),
                )
        # Active TwoToneScale with MetalScale still keeps the two-tone flip branch.
        sagaris = paint.ForzaColour(
            1, (0x00, 0x4C, 0x4F), True, "Blue", paint.parse_body(SAGARIS) | {"MetalScale": 0.5}
        )
        q_tt = paint.shade(sagaris)
        self.assertLess(q_tt["g_fresnelpower"], 0.5)
        self.assertEqual(q_tt["g_fresnelbias"], 0.0)

    def test_custom_fresnel_power_derived_and_monotonic(self):
        # Exact N.E-weighted L2 projection of GPCH 26 reflection onto Forza's Schlick curve (#733).
        p155 = paint.custom_fresnel_power(1.55)
        self.assertAlmostEqual(p155, 1.4348, places=3)
        self.assertEqual(paint.clear_coat(paint.FORZA_BODY)["g_hCustomFresnelPower"], 1.435)

        # Verify against dense numerical quadrature and confirm RMSE halves vs cfp = 1.0.
        mu = (np.arange(4096) + 0.5) / 4096
        f0 = (0.55 / 2.55) ** 2
        forza = 0.9 * (f0 + (1.0 - f0) * (1.0 - mu) ** 5)

        def rmse(p: float) -> float:
            dsf = paint._DSF_REFL_SCALE * np.maximum(paint._DSF_REFL_MIN, (1.0 - mu) ** p + paint._DSF_REFL_BIAS)
            return math.sqrt(float(np.mean(mu * (dsf - forza) ** 2)) / 0.5)

        self.assertLess(rmse(p155), 0.028)
        self.assertGreater(rmse(1.0), 0.058)
        self.assertLess(rmse(p155), rmse(p155 - 0.02))
        self.assertLess(rmse(p155), rmse(p155 + 0.02))

        # Monotonically non-increasing for FresnelIndex >= 1.0 within the numeric search bracket [0.02, 4.0].
        indices = (1.0, 1.145, 1.2, 1.33, 1.5, 1.55, 1.65, 2.0, 2.5, 3.0, 4.0, 7.0)
        powers = [paint.custom_fresnel_power(n) for n in indices]
        for lo_n, hi_n, p_lo, p_hi in zip(indices, indices[1:], powers, powers[1:]):
            self.assertGreaterEqual(p_lo, p_hi, f"expected cfp({lo_n}) >= cfp({hi_n})")
        self.assertTrue(all(0.02 <= p <= 4.0 for p in powers))
        # High-index FM4 finish (BEN_PMContinental_11, n = 7.0) reaches its unconstrained L2 optimum ~0.112.
        p7 = paint.custom_fresnel_power(7.0)
        self.assertAlmostEqual(p7, 0.112, places=3)
        self.assertLess(p7, 0.5)
        f0_7 = (6.0 / 8.0) ** 2
        forza_7 = 0.9 * (f0_7 + (1.0 - f0_7) * (1.0 - mu) ** 5)

        def rmse_7(p: float) -> float:
            dsf = paint._DSF_REFL_SCALE * np.maximum(paint._DSF_REFL_MIN, (1.0 - mu) ** p + paint._DSF_REFL_BIAS)
            return math.sqrt(float(np.mean(mu * (dsf - forza_7) ** 2)) / 0.5)

        self.assertLess(rmse_7(p7), rmse_7(0.5))
        self.assertLess(rmse_7(p7), rmse_7(p7 - 0.01))
        self.assertLess(rmse_7(p7), rmse_7(p7 + 0.01))
        self.assertEqual(paint.custom_fresnel_power(0.0), 1.0)
        self.assertEqual(paint.custom_fresnel_power(-1.0), 1.0)
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                paint.custom_fresnel_power(bad)

    def test_pure_whites_stay_below_reinhard_white_across_grazing_angles(self):
        # Under ClearDay uniform_panel with unit environment reflection at La = 0.2,
        # derived custom_fresnel_power + Schlick transmission keep #ffffff, #fcfcfc, and
        # RAV4 MetalScale whites strictly below Reinhard white W = 5.0 for all N.E in [0, 1] (#733).
        spec = importlib.util.spec_from_file_location("paint_model", REPO / "tools" / "re" / "paint_model.py")
        pm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pm)

        light = pm.CLEAR_DAY
        ndv = np.linspace(0.0, 1.0, 201)
        exp_ref = paint.exposure(paint.LA_REF)
        cases = (
            paint.ForzaColour(1, (255, 255, 255), False, "White"),
            paint.ForzaColour(1, (255, 255, 255), True, "White"),
            WHITE,
            paint.ForzaColour(1, (252, 252, 252), False, "White"),
            paint.ForzaColour(1, (255, 255, 245), True, "White", {"MetalScale": 0.03}),
            paint.ForzaColour(2, (250, 250, 250), False, "White", {"MetalScale": 0.03}),
        )
        for colour in cases:
            with self.subTest(rgb=colour.rgb, metallic=colour.metallic, body=colour.body):
                entry = paint.shade(colour)
                base = np.array(entry["g_vec3TintColour2"][:3])
                weights = base * paint.REC601
                normal = pm.unit(
                    -(weights @ light["sun"]) * pm.unit(light["sun_dir"])
                    - (weights @ light["amb_lower"]) * pm.unit(light["amb_dir"])
                )
                tangent = pm.unit(np.cross(normal, [0, 1, 0]))
                eye = ndv[:, None] * normal + np.sqrt(np.maximum(0.0, 1.0 - ndv**2))[:, None] * tangent
                _, parts = pm.shade(entry, normal, eye, env=np.ones(3), parts=True)
                panel = pm.uniform_panel(parts["ambient"] + parts["sun"] + parts["refl"], paint.LA_REF)
                exposed_y709 = exp_ref * (panel @ paint.REC709)
                self.assertLess(float(exposed_y709.max()), paint.WHITE)

    def test_conflicting_paint_colour_is_not_a_dark_pigment_source(self):
        colour = paint.ForzaColour(1, (0, 35, 0), False, "", {"PaintColor": (0.4, 0.3, 0.2)})
        q = paint.shade(colour)
        self.assertEqual(q, paint.shade(paint.ForzaColour(1, colour.rgb, False, "")))

    def test_reflection_is_forzas_clear_coat(self):
        # FresnelScalar 0.9 (Normal.xml) -> 1.0; a satin colour (FresnelScalar 0) none.
        self.assertEqual(paint.shade(F50_RED)["g_hCustomReflectionAmount"], 1.0)
        satin = paint.clear_coat(paint.FORZA_BODY | {"FresnelScalar": 0.0})
        self.assertEqual(satin["g_hCustomReflectionAmount"], 0.0)

    def test_sheen_from_the_metallic_lobes(self):
        solid, metallic = paint.shade(F50_RED), paint.shade(BLUE)
        self.assertEqual(solid["g_hSecondSpecularIntensity"], 0.0)
        self.assertAlmostEqual(metallic["g_hSecondSpecularIntensity"], 0.4815, places=3)
        self.assertAlmostEqual(metallic["g_hSecondSpecularPower"], 4.614, places=2)
        # 370Z silver (SpecularAmount2 1, SpecularAmount3 6): lower sun lobe, broader power.
        silver = paint.clear_coat(
            paint.FORZA_BODY | paint.FORZA_METALLIC_BODY | {"SpecularAmount2": 1.0, "PaintScale": 0.7}
        )
        self.assertAlmostEqual(silver["g_hSecondSpecularIntensity"], 0.106, places=2)
        self.assertLess(silver["g_hSecondSpecularPower"], metallic["g_hSecondSpecularPower"])

    def test_sheen_is_independent_of_paint_scale(self):
        # PaintScale multiplies diffuse (D + H) and both broad lobes (B2 + B3) equally.
        base = paint.clear_coat(paint.FORZA_BODY | paint.FORZA_METALLIC_BODY | {"PaintScale": 0.5})
        for ps in (0.3, 0.65, 1.3):
            other = paint.clear_coat(paint.FORZA_BODY | paint.FORZA_METALLIC_BODY | {"PaintScale": ps})
            self.assertEqual(other["g_hSecondSpecularIntensity"], base["g_hSecondSpecularIntensity"])
            self.assertEqual(other["g_hSecondSpecularPower"], base["g_hSecondSpecularPower"])

    def test_sheen_scales_linearly_with_both_amounts(self):
        one = paint.broad_lobe(7.0, 6.0, 6.0, 4.0)
        two = paint.broad_lobe(14.0, 6.0, 12.0, 4.0)
        self.assertAlmostEqual(two[0], 2.0 * one[0], places=6)
        self.assertEqual(two[1], one[1])

    def test_sun_lobe_only_and_sky_lobe_only(self):
        b2_only = paint.broad_lobe(7.0, 6.0, 0.0, 4.0)
        both = paint.broad_lobe(7.0, 6.0, 6.0, 4.0)
        b3_only = paint.broad_lobe(0.0, 6.0, 6.0, 4.0)
        self.assertGreater(b2_only[0], 0.0)
        self.assertLess(b2_only[0], both[0])
        self.assertGreater(b2_only[1], 6.0)  # N.L_sun narrows B2 relative to (R.L)^p2 alone
        self.assertGreater(b3_only[0], 0.0)
        self.assertLess(b3_only[1], 1.5)

    def test_both_lobes_disabled_by_colour_file(self):
        body = {"SpecularAmount2": 0.0, "SpecularAmount3": 0.0}
        colour = paint.ForzaColour(1, BLUE.rgb, True, "Blue", body)
        self.assertEqual(paint.shade(colour)["g_hSecondSpecularIntensity"], 0.0)

    def test_bright_metallic_sheen_bounded_by_bright_pass(self):
        # BMW_M5_12 [5] Silverstone II Metallic (#d6d6d4): unconstrained broad_lobe (0.4815)
        # would exceed the remaining budget after diffuse. Cap it at the 0CFF7616
        # bright-pass saturation (1 + LA_REF + BLOOM_THRESHOLD = 1.70) while keeping sheen > 0.
        silver = paint.ForzaColour(6, (0xD6, 0xD6, 0xD4), True, "Silver")
        q_silver = paint.shade(silver)
        a_orig = np.array(paint.swatch_albedo(silver.rgb))
        a_silver = np.array(q_silver["g_vec3TintColour2"][:3])
        s2i_silver = q_silver["g_hSecondSpecularIntensity"]
        self.assertGreater(s2i_silver, 0)
        self.assertLess(s2i_silver, 0.12)
        # Sheen cap is budgeted on the original pre-bloom pigment so highlight
        # compression never buys back extra broad specular.
        y_orig = paint.diffuse_peak(a_orig) + float((s2i_silver * paint._DSF_SPEC_RGB * a_orig) @ paint.REC601)
        self.assertAlmostEqual(y_orig, 1.0 + paint.LA_REF + paint.BLOOM_THRESHOLD, delta=2e-3)
        y_peak = paint.diffuse_peak(a_silver) + float((s2i_silver * paint._DSF_SPEC_RGB * a_silver) @ paint.REC601)
        self.assertLessEqual(y_peak, 1.0 + paint.LA_REF + paint.BLOOM_THRESHOLD + 2e-3)

        # Pearl white already spent its broad-lobe budget before the bloom
        # correction. Reducing the pigment must not buy back extra sheen.
        q_white = paint.shade(WHITE)
        self.assertEqual(q_white["g_hSecondSpecularIntensity"], 0.0)
        self.assertEqual(q_white["g_hCustomReflectionAmount"], 1.0)

        # Dark and mid metallics stay below 1.70 and keep full unconstrained broad_lobe sheen.
        dark_blue = paint.ForzaColour(1, (0x17, 0x4F, 0x82), True, "Blue")
        self.assertAlmostEqual(paint.shade(dark_blue)["g_hSecondSpecularIntensity"], 0.4815, places=3)
        self.assertAlmostEqual(paint.shade(BLUE)["g_hSecondSpecularIntensity"], 0.4815, places=3)

        # Zero albedo returns inf; sheen_knee decreases monotonically with neutral luminance.
        self.assertTrue(math.isinf(paint.sheen_knee([0.0, 0.0, 0.0])))
        self.assertGreater(paint.sheen_knee([0.1, 0.1, 0.1]), paint.sheen_knee([0.3, 0.3, 0.3]))
        self.assertEqual(paint.sheen_knee([0.6, 0.6, 0.6]), 0.0)

    def test_two_tone_sheen_bounded_by_brighter_endpoint(self):
        # A dark swatch with a bright facing two-tone colour must still stay under the bright pass.
        body = {
            "TwoToneColor": (0.95, 0.95, 0.95),
            "TwoToneScale": 1.0,
            "TwoTonePower": 4.0,
            "TwoToneBias": 0.0,
        }
        colour = paint.ForzaColour(1, (0x10, 0x10, 0x10), True, "Black", body)
        q = paint.shade(colour)
        self.assertLessEqual(q["g_hSecondSpecularIntensity"], paint.sheen_knee(q["g_vec3TintColour2"][:3]) + 1e-4)
        self.assertEqual(q["g_hSecondSpecularIntensity"], 0.0)

    def test_sky_lobe_alone_still_has_sheen(self):
        body = paint.FORZA_BODY | {"SpecularAmount3": 6.0}
        self.assertGreater(paint.clear_coat(body)["g_hSecondSpecularIntensity"], 0.0)

    def test_broad_lobe_rejects_non_finite(self):
        for bad in (
            (float("nan"), 6.0, 0.0, 4.0),
            (7.0, float("inf"), 6.0, 4.0),
            (7.0, 6.0, float("inf"), 4.0),
            (0.0, 6.0, 6.0, float("-inf")),
        ):
            with self.assertRaises(ValueError):
                paint.broad_lobe(*bad)

    def test_metallic_flag_kept(self):
        self.assertTrue(paint.is_metallic(paint.shade(BLUE)))
        self.assertFalse(paint.is_metallic(paint.shade(F50_RED)))

    def test_every_palette_parameter_set(self):
        q = paint.shade(F50_RED)
        for name in (
            "g_vec4TintColour1_Alpha",
            "g_vec3TintColour2",
            "g_vec3TintColour3",
            "g_fresnelpower",
            "g_fresnelbias",
            "g_hCustomFresnelPower",
            "g_hCustomReflectionAmount",
            "g_hSecondSpecularIntensity",
            "g_hSecondSpecularPower",
        ):
            self.assertIn(name, q)


class HighlightSeparation(unittest.TestCase):
    @staticmethod
    def _panel_srgb(colour: paint.ForzaColour, la: float = paint.LA_REF) -> np.ndarray:
        q = paint.shade(colour)
        hdr = paint.LIGHT_REF * np.array(paint.apparent(q))
        y601 = max(float(hdr @ paint.REC601), 1e-4)
        alpha = min(1.0, max(0.0, y601 - (la + paint.BLOOM_THRESHOLD))) / y601
        return np.round(255 * paint.screen(hdr * (1.0 + paint.BLOOM_GAIN * alpha), la)).astype(int)

    def test_veyron_light_finishes_stay_distinct(self):
        # BUG_Veyron_09 sequences 4 (245, 242, 236) and 6 (215, 211, 204) (#810).
        seq4 = paint.ForzaColour(4, (245, 242, 236), True, "White")
        seq6 = paint.ForzaColour(6, (215, 211, 204), True, "White")
        for use_fallback in (False, True):
            ctx = mock.patch.dict(os.environ, {}, clear=False) if use_fallback else contextlib.nullcontext()
            with ctx:
                if use_fallback:
                    os.environ.pop("DSF_GAME_DIR", None)
                for la in (0.116, paint.LA_REF, 0.37):
                    s4 = self._panel_srgb(seq4, la)
                    s6 = self._panel_srgb(seq6, la)
                    self.assertGreaterEqual(int(np.abs(s4 - s6).max()), 14)
                    self.assertGreater(paint._lab(s4)[0] - paint._lab(s6)[0], 4.0)

    def test_upper_neutral_ramp_is_strictly_monotonic(self):
        # Neutral 170..255 must rise monotonically without flattening at ~215 (#810),
        # and pure white (255, 255, 255) must still sit at ClearDay's bloom ceiling.
        prev_l = -1.0
        for v in range(170, 256):
            q = paint.shade(paint.ForzaColour(1, (v, v, v), False, "White"))
            app = np.array(paint.apparent(q))
            lstar = float(paint._lab(255 * paint.screen(paint.LIGHT_REF * app))[0])
            self.assertGreaterEqual(lstar, prev_l - 1e-4)
            prev_l = lstar
        # Separation across the old flat zone (215..255) must be substantial.
        s215 = self._panel_srgb(paint.ForzaColour(1, (215, 215, 215), False, "White"))
        s255 = self._panel_srgb(paint.ForzaColour(1, (255, 255, 255), False, "White"))
        self.assertGreaterEqual(int(s255.min() - s215.max()), 20)
        # Pure white hits the exact ClearDay uniform-field bloom knee.
        t2_white = np.array(paint.shade(paint.ForzaColour(1, (255, 255, 255), False, "White"))["g_vec3TintColour2"][:3])
        self.assertAlmostEqual(t2_white.max(), paint.knee(t2_white, bloom=True), places=5)

    def test_issue_810_pairs_preserve_lightness_order(self):
        # All 5 CIE L* pairs and both Rec.709 pairs newly reversed in #809 must preserve order.
        pairs = (
            (paint.ForzaColour(7, (227, 214, 186), False, ""), paint.ForzaColour(9, (253, 230, 153), False, "")),
            (paint.ForzaColour(5, (227, 217, 142), False, ""), paint.ForzaColour(6, (166, 230, 207), False, "")),
            (paint.ForzaColour(6, (237, 219, 145), False, ""), paint.ForzaColour(10, (216, 217, 212), False, "")),
            (paint.ForzaColour(9, (211, 222, 27), True, ""), paint.ForzaColour(10, (243, 255, 127), True, "")),
            (
                paint.ForzaColour(7, (186, 228, 244), True, "", {"MetalScale": 0.03}),
                paint.ForzaColour(11, (240, 240, 240), True, ""),
            ),
            (paint.ForzaColour(3, (243, 199, 98), True, ""), paint.ForzaColour(14, (138, 255, 102), True, "")),
        )
        for c1, c2 in pairs:
            with self.subTest(c1=c1.rgb, c2=c2.rgb):
                s1, s2 = self._panel_srgb(c1), self._panel_srgb(c2)
                self.assertGreater(
                    (paint._lab(c1.rgb)[0] - paint._lab(c2.rgb)[0]) * (paint._lab(s1)[0] - paint._lab(s2)[0]), 0
                )
                y1_src, y2_src = float(np.array(c1.rgb) @ paint.REC709), float(np.array(c2.rgb) @ paint.REC709)
                y1_out, y2_out = float(s1 @ paint.REC709), float(s2 @ paint.REC709)
                if abs(y1_src - y2_src) > 3.0:
                    self.assertGreater((y1_src - y2_src) * (y1_out - y2_out), 0)

    def test_pure_white_and_layered_white_stay_within_bloom_ceiling(self):
        # No #733 bloom regression on 370Z [3], Evo VI [0], or RAV4 MetalScale white.
        for colour in (
            paint.ForzaColour(1, (255, 255, 255), False, "White"),
            WHITE,
            paint.ForzaColour(1, (255, 255, 245), True, "White", {"MetalScale": 0.03}),
        ):
            q = paint.shade(colour)
            t2 = np.array(q["g_vec3TintColour2"][:3])
            self.assertLessEqual(t2.max(), paint.knee(t2, bloom=True) + 1e-6)
            self.assertEqual(q["g_hSecondSpecularIntensity"], 0.0)


class Palette(unittest.TestCase):
    def test_install_keeps_prefix_under_both_limits(self):
        def chunk(tag, *children):
            return Entry(tag, 0, 0, 0, 2, None, children=list(children))

        tint = struct.pack("<32s4fI", b"g_vec3TintColour2", 0, 0, 0, 1, 3)
        template = chunk("SPSP", Entry("MARP", 0, len(tint), 0, 2, None, payload=tint))
        palette = chunk("SPSS", template)
        full = chunk("VEHC", chunk("NONR", chunk("SPSR", palette)))
        colours = [paint.ForzaColour(i, (i, 0, 0), False, "Red") for i in range(1, 21)]
        colours[0].ordinal = 1397
        colours[0].base_texture = "nodamage_darkgrey.tga"
        colours[0].has_race_livery = True
        report = paint.install(None, full, colours)
        self.assertEqual(len(palette.children), 16)
        default = report["colours"][0]
        self.assertEqual((default["ordinal"], default["sequence"]), (1397, 1))
        self.assertEqual(default["base_texture"], "nodamage_darkgrey.tga")
        self.assertTrue(default["atlas_matches"] and default["has_race_livery"])
        smaller = paint.install(None, full, colours, nonr_limit=report["nonr"] - 1)
        self.assertEqual([c["sequence"] for c in smaller["colours"]], list(range(1, 16)))

    @staticmethod
    def _make_combo_db(path: Path, rows: list[tuple[int, int, int]]) -> None:
        db = sqlite3.connect(path)
        try:
            db.executescript("""
                CREATE TABLE Data_Car(Id, MediaName);
                INSERT INTO Data_Car VALUES(1, 'car');
                CREATE TABLE List_ColorClass(ColorClassId, ColorClass);
                CREATE TABLE Combo_Colors(Ordinal, Sequence, RGB, Metallic, ColorClassId);
            """)
            db.executemany("INSERT INTO Combo_Colors VALUES(1, ?, ?, ?, NULL)", rows)
            db.commit()
        finally:
            db.close()

    def test_stripe_overrides_follow_atlas_and_sequence_before_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "gamedb.slt")
            self._make_combo_db(path, [(i, 0x112233, 0) for i in range(1, 6)])
            with sqlite3.connect(path) as db:
                db.executescript("""
                    ALTER TABLE Data_Car ADD COLUMN HasRaceLivery DEFAULT 0;
                    ALTER TABLE Combo_Colors ADD COLUMN BaseTexture DEFAULT 'NoDamage.tga';
                    UPDATE Combo_Colors SET BaseTexture='nodamage_b.tga' WHERE Sequence=4;
                    CREATE TABLE StripeColors(Ordinal, Sequence, ColorStripe, MetallicAmount);
                    INSERT INTO StripeColors VALUES (1, 2, 0, 0), (1, 3, 0xC89F50, 0),
                        (1, 4, 0xFF0000, 0), (1, 5, 0, 0), (2, 1, 0xFFFFFF, 1);
                """)
            db.close()
            colours = paint.forza_colours(path, "car", Path(tmp))
            self.assertEqual([c.sequence for c in colours], [1, 2, 3, 4])
            self.assertEqual(colours[3].source_stripe, (255, 0, 0))
            self.assertIsNone(colours[3].stripe)
            self.assertEqual(
                [(c.sequence, c.stripe) for c in paint.pick_colours(colours)],
                [
                    (1, None),
                    (2, (0, 0, 0)),
                    (3, (200, 159, 80)),
                ],
            )
            Path(tmp, "source.json").write_text('{"variants":{"nodamage.xds":"nodamage_b.xds"}}', encoding="utf-8")
            variant = paint.pick_colours(paint.forza_colours(path, "car", Path(tmp)))
            self.assertEqual([(c.sequence, c.stripe) for c in variant], [(4, (255, 0, 0))])
            Path(tmp, "source.json").write_text("{", encoding="utf-8")
            broken = paint.forza_colours(path, "car", Path(tmp))
            self.assertEqual([c.stripe for c in paint.pick_colours(broken)], [None])
            Path(tmp, "source.json").unlink()

            with sqlite3.connect(path) as db:
                db.execute("UPDATE Data_Car SET HasRaceLivery=1")
            db.close()
            stock = paint.forza_colours(path, "car", Path(tmp))
            self.assertEqual([c.sequence for c in stock], [1, 4])
            self.assertTrue(all(c.has_race_livery and c.stripe is None for c in stock))
            self.assertEqual([c.stripe for c in paint.pick_colours(stock)], [None])

    def test_factory_artwork_and_finish_are_keyed_by_ordinal_and_sequence(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "game.slt"
            self._make_combo_db(path, [(i, 0x112233, 1) for i in (5, 3, 1, 4, 2)])
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    ALTER TABLE Data_Car ADD COLUMN HasRaceLivery DEFAULT 0;
                    INSERT INTO Data_Car VALUES(2, 'other', 1);
                    ALTER TABLE Combo_Colors ADD COLUMN BaseTexture DEFAULT 'NoDamage.tga';
                    UPDATE Combo_Colors SET BaseTexture='NoDamage_DarkGrey.tga' WHERE Sequence IN (1, 4);
                    INSERT INTO Combo_Colors VALUES(2, 1, 0xFFFFFF, 0, NULL, 'other.tga');
                    CREATE TABLE StripeColors(Ordinal, Sequence, ColorStripe);
                    INSERT INTO StripeColors VALUES (2, 1, 0xFF0000), (1, 1, 0), (1, 4, 0), (1, 5, 0xFFFF00);
                """)
            (folder / "source.json").write_text('{"variants":{"nodamage.xds":"nodamage_darkgrey.xds"}}')
            (folder / "ColorShaderSettings3.xml").write_text('<body><FresnelScalar value="0"/></body>')
            colours = paint.forza_colours(path, "CAR", folder)
            self.assertEqual([c.sequence for c in colours], [1, 2, 3, 5])
            self.assertTrue(all(c.ordinal == 1 and not c.has_race_livery for c in colours))
            self.assertEqual(colours[0].base_texture, "nodamage_darkgrey.tga")
            self.assertEqual(colours[0].stripe, (0, 0, 0))
            self.assertEqual(colours[1].base_texture, "nodamage.tga")
            self.assertEqual(colours[2].body, {"FresnelScalar": 0.0})
            self.assertEqual(colours[3].source_stripe, (255, 255, 0))
            self.assertIsNone(colours[3].stripe)
            self.assertEqual([c.sequence for c in paint.pick_colours(colours)], [1, 3])

    def test_race_livery_variants_survive_without_stripe_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "game.slt")
            self._make_combo_db(path, [(7, 0x123456, 0), (1, 0x123456, 0), (2, 0x654321, 1)])
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    ALTER TABLE Data_Car ADD COLUMN HasRaceLivery DEFAULT 1;
                    ALTER TABLE Combo_Colors ADD COLUMN BaseTexture DEFAULT 'NoDamage.tga';
                    UPDATE Combo_Colors SET BaseTexture='NoDamage_DarkGrey.tga' WHERE Sequence=1;
                """)
            Path(tmp, "source.json").write_text('{"variants":{"nodamage.xds":"NODAMAGE_DARKGREY.xds"}}')
            finishes = paint.forza_colours(path, "car", Path(tmp))
            self.assertEqual([c.sequence for c in finishes], [1, 2, 7])
            self.assertTrue(all(c.has_race_livery for c in finishes))
            self.assertEqual([c.atlas_matches for c in finishes], [True, False, False])
            self.assertEqual([c.sequence for c in paint.pick_colours(finishes)], [1, 2])
            self.assertEqual(paint.forza_colours(path, "car"), finishes)

    def test_stripe_palette_roundtrip_including_black_and_legacy_entries(self):
        for stripe in (None, (0, 0, 0), (200, 159, 80)):
            for metallic in (False, True):
                q = paint.shade(paint.ForzaColour(2, (229, 49, 50), metallic, "", stripe=stripe))
                self.assertEqual(paint.is_metallic(q), metallic)
                if stripe is None:
                    self.assertIsNone(paint.stripe_colour(q))
                else:
                    np.testing.assert_allclose(paint.stripe_colour(q), [paint.srgb_to_linear(x / 255) for x in stripe])
        self.assertIsNone(paint.stripe_colour({"g_vec4TintColour1_Alpha": (1, 1, 1, 1)}))
        self.assertIsNone(paint.stripe_colour({}))

    def test_sequence_before_limit_with_repeated_liveries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "gamedb.slt")
            self._make_combo_db(path, [(i, i, 0) for i in range(19, 3, -1)] + [(3, 1, 1), (2, 1, 0), (1, 1, 0)])
            colours = paint.forza_colours(path, "car")
        self.assertEqual(len(colours), 18)
        self.assertEqual([c.sequence for c in paint.pick_colours(colours)], [1, *range(3, 18)])
        self.assertEqual(paint.pick_colours(colours, 2), colours[:2])
        self.assertEqual(paint.pick_colours(colours, 0), [])

    def test_distinct_groups_preserve_factory_order_across_the_palette_limit(self):
        # Two groups of nine with distinct DSF clearcoat settings stay ordered across the 16-slot limit,
        # while MetalScale-only overrides resolve identically and deduplicate cleanly (#733).
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "gamedb.slt"
            rgb = [0xFFFFF5, 0xFAFAFA, 0xBEC8D7, 0x37373A, 0xC3BDAF, 0x731933, 0xAAB8B9, 0x004D7D, 0x0C080C]
            self._make_combo_db(db, [(i, c, int(c not in (0xFAFAFA, 0x0C080C))) for i, c in enumerate(rgb * 2, 1)])
            for i in range(1, 10):
                (folder / f"ColorShaderSettings{i}.xml").write_text(
                    '<ShaderSettings><body><MetalScale value="0.03"/></body></ShaderSettings>', encoding="utf-8"
                )
            deduped = paint.forza_colours(db, "car", folder)
            self.assertEqual([c.sequence for c in deduped], list(range(1, 10)))

            for i in range(1, 10):
                (folder / f"ColorShaderSettings{i}.xml").write_text(
                    '<ShaderSettings><body><FresnelScalar value="0.4"/></body></ShaderSettings>', encoding="utf-8"
                )
            colours = paint.forza_colours(db, "car", folder)
        self.assertEqual([c.sequence for c in colours], list(range(1, 19)))
        self.assertEqual([c.sequence for c in paint.pick_colours(colours)], list(range(1, 17)))
        self.assertEqual({c.rgb for c in colours}, {c.rgb for c in paint.pick_colours(colours)})

    def test_distinct_shader_settings_with_same_rgb_and_metallic_kept_in_order(self):
        # MAS_GranTurismoS_10 sequences 11 (matte/satin) and 12 (glossy default):
        # identical (RGB, metallic) with distinct per-sequence ShaderSettings (#685).
        matte = (
            "<ShaderSettings><body>"
            '<PaintScale value="0.3"/>'
            '<SpecularAmount2 value="8.0"/><SpecularPower2 value="12.0"/>'
            '<SpecularAmount3 value="40.0"/><SpecularPower3 value="2.0"/>'
            '<FresnelScalar value="0.0"/>'
            "</body></ShaderSettings>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db_path = folder / "gamedb.slt"
            self._make_combo_db(
                db_path,
                [
                    (10, 0x313131, 1),
                    (11, 0x4A4A4A, 1),
                    (12, 0x4A4A4A, 1),
                    (13, 0x4A4A4A, 1),  # third row repeating sequence 11's matte finish
                    (14, 0x004C4F, 1),
                    (15, 0x004C4F, 1),  # two-tone flip sharing base (RGB, metallic) with flat finish
                ],
            )
            (folder / "ColorShaderSettings11.xml").write_text(matte, encoding="utf-8")
            (folder / "ColorShaderSettings13.xml").write_text(matte, encoding="utf-8")
            (folder / "ColorShaderSettings15.xml").write_text(SAGARIS, encoding="utf-8")
            colours = paint.forza_colours(db_path, "car", folder)
        self.assertEqual([c.sequence for c in colours], [10, 11, 12, 14, 15])
        s11, s12 = paint.shade(colours[1]), paint.shade(colours[2])
        self.assertEqual(s11["g_hCustomReflectionAmount"], 0.0)
        self.assertEqual(s12["g_hCustomReflectionAmount"], 1.0)
        self.assertNotEqual(s11["g_hSecondSpecularIntensity"], s12["g_hSecondSpecularIntensity"])
        s14, s15 = paint.shade(colours[3]), paint.shade(colours[4])
        self.assertEqual(s14["g_fresnelpower"], 5)
        self.assertNotEqual(s14["g_fresnelbias"], s15["g_fresnelbias"])
        self.assertNotEqual(s15["g_vec3TintColour2"], s15["g_vec3TintColour3"])

    def test_identical_resolved_finishes_still_deduplicate(self):
        # Overrides that only touch unmapped Forza fields (PaintColor, Metal*), repeat defaults,
        # differ only in FresnelIndex when FresnelScalar == 0, or differ only in SpecularPower2
        # when s2i == 0 resolve to the same DSF finish and drop.
        unmapped_only = (
            "<ShaderSettings><body>"
            '<PaintColor r="0.5" g="0.5" b="0.5" a="1.0"/>'
            '<MetalScale value="0.03"/>'
            "</body></ShaderSettings>"
        )
        metallic_defaults = (
            "<ShaderSettings><body>"
            '<PaintScale value="0.5"/>'
            '<SpecularAmount2 value="7.0"/><SpecularPower2 value="6.0"/>'
            '<SpecularAmount3 value="6.0"/><SpecularPower3 value="4.0"/>'
            "</body></ShaderSettings>"
        )
        zero_lobe_alt_power = (
            "<ShaderSettings><body>"
            '<SpecularAmount2 value="0.0"/><SpecularPower2 value="12.0"/>'
            '<SpecularAmount3 value="0.0"/>'
            "</body></ShaderSettings>"
        )
        satin_a = (
            '<ShaderSettings><body><FresnelScalar value="0.0"/><FresnelIndex value="1.2"/></body></ShaderSettings>'
        )
        satin_b = (
            '<ShaderSettings><body><FresnelScalar value="0.0"/><FresnelIndex value="2.0"/></body></ShaderSettings>'
        )
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db_path = folder / "gamedb.slt"
            self._make_combo_db(
                db_path,
                [
                    (1, 0x37373A, 1),
                    (2, 0x37373A, 1),  # no XML: same DSF finish as sequence 1 (unmapped_only)
                    (3, 0x37373A, 1),  # explicit Metallic.xml defaults: same DSF finish
                    (4, 0xFAFAFA, 0),
                    (5, 0xFAFAFA, 0),  # zero-lobe with different SpecularPower2: same DSF finish
                    (6, 0x002300, 0),  # Verde and black stay separate
                    (7, 0x050505, 0),
                    (8, 0x808080, 0),  # satin with FresnelIndex 1.2
                    (9, 0x808080, 0),  # satin with FresnelIndex 2.0: same DSF finish (refl == 0)
                ],
            )
            (folder / "ColorShaderSettings1.xml").write_text(unmapped_only, encoding="utf-8")
            (folder / "ColorShaderSettings3.xml").write_text(metallic_defaults, encoding="utf-8")
            (folder / "ColorShaderSettings5.xml").write_text(zero_lobe_alt_power, encoding="utf-8")
            (folder / "ColorShaderSettings8.xml").write_text(satin_a, encoding="utf-8")
            (folder / "ColorShaderSettings9.xml").write_text(satin_b, encoding="utf-8")
            colours = paint.forza_colours(db_path, "car", folder)
        self.assertEqual([c.sequence for c in colours], [1, 4, 6, 7, 8])


class Apparent(unittest.TestCase):
    def test_low_power_shows_colour_3(self):
        # The fresnel term taken literally: power 0.05 with bias 0.75 shows colour 3.
        q = {
            "g_vec3TintColour2": (1.0, 0.0, 0.0),
            "g_vec3TintColour3": (0.007, 0.006, 0.006),
            "g_fresnelpower": 0.05,
            "g_fresnelbias": 0.75,
        }
        self.assertLess(paint.apparent(q)[0], 0.05)


class Survey(unittest.TestCase):
    def test_entry_measures(self):
        row = paint.survey_entry(GREY, paint.shade(GREY))
        ref = paint.shows(paint.shade(GREY))
        swatch, panel = paint._lab([GREY.rgb, ref])
        self.assertAlmostEqual(row["dE"], np.linalg.norm(panel - swatch), delta=0.005)
        self.assertLess(row["dL"], 0)  # transmission reduces the pre-coat reference
        self.assertGreater(row["sun_gain"], 5)  # a grey keeps its shading
        self.assertEqual(row["group"], "grey")
        self.assertEqual(paint.colour_group(F50_RED.rgb), "red")
        self.assertEqual(paint.colour_group(BLUE.rgb), "blue")


# A per-colour file as the FH1 TVR Sagaris has them (ColorShaderSettings1.xml, trimmed).
SAGARIS = """<ShaderSettings><!-- colour 1 -->
  <body>
    <PaintColor r="0.0" g="0.298" b="0.31" a="1.0"/>
    <PaintScale value="0.65"/>
    <SpecularAmount2 value="7.0"/>
    <SpecularAmount3 value="6.0"/>
    <TwoToneColor r="0.28" g="0.15" b="0.0" a="1.0"/>
    <TwoTonePower value="28.000002"/>
    <TwoToneBias value="0.01"/>
    <TwoToneScale value="0.5"/>
  </body>
  <misc><PaintScale value="2.0"/></misc>
</ShaderSettings>"""
SATIN = "<ShaderSettings><body><FresnelScalar value='0'/><SpecularAmount2 value=\"5.0\"/></body></ShaderSettings>"


class ColourSettings(unittest.TestCase):
    def test_body_colours_read_as_linear(self):
        # Forza converts float4 colours from sRGB to linear before the upload (#379).
        body = paint.parse_body(SAGARIS)
        self.assertAlmostEqual(body["TwoToneColor"][0], paint.srgb_to_linear(0.28), places=6)
        self.assertEqual(body["PaintScale"], 0.65)  # the body's, not misc's
        self.assertEqual(paint.parse_body("<ShaderSettings><misc/></ShaderSettings>"), {})

    def test_satin_has_no_reflection(self):
        q = paint.shade(paint.ForzaColour(5, (0xAD, 0xB5, 0xB8), True, "Gray", {"FresnelScalar": 0.0}))
        self.assertEqual(q["g_hCustomReflectionAmount"], 0.0)

    def test_two_tone_faces_the_camera(self):
        # Forza's two-tone weight is TwoToneScale x sat(N.E + bias)^power: the second colour
        # facing the camera. Colour 2 (DSF's facing colour) takes the mix, colour 3 the swatch.
        colour = paint.ForzaColour(1, (0x00, 0x4C, 0x4F), True, "Blue", paint.parse_body(SAGARIS))
        q = paint.shade(colour)
        self.assertEqual(q["g_vec3TintColour3"][:3], paint.swatch_albedo(colour.rgb, relative=False))
        self.assertGreater(q["g_vec3TintColour2"][0], q["g_vec3TintColour3"][0])  # browner facing
        self.assertLess(q["g_fresnelpower"], 0.5)  # Forza's weight drops off just past facing
        self.assertEqual(q["g_fresnelbias"], 0.0)
        # Sagaris has the Metallic.xml lobe amounts with PaintScale 0.65; PaintScale cancels.
        metallic = paint.shade(BLUE)
        self.assertEqual(q["g_hSecondSpecularIntensity"], metallic["g_hSecondSpecularIntensity"])
        self.assertEqual(q["g_hSecondSpecularPower"], metallic["g_hSecondSpecularPower"])

    def test_two_tone_power_follows_forzas_curve(self):
        self.assertAlmostEqual(paint.two_tone_power(2.0, 0.0), 0.58, delta=0.05)
        self.assertLess(paint.two_tone_power(28.0, 0.01), paint.two_tone_power(2.0, 0.0))

    def test_colours_take_their_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "ColorShaderSettings3.xml").write_text(SATIN)
            self.assertEqual(paint.colour_settings(Path(tmp), 3), {"FresnelScalar": 0.0, "SpecularAmount2": 5.0})
            self.assertEqual(paint.colour_settings(Path(tmp), 4), {})
        self.assertEqual(paint.colour_settings(None, 1), {})


class _Info:
    def __init__(self, filename):
        self.filename = filename

    def is_dir(self):
        return False


class _Zip:
    def __init__(self, files):
        self.files = files

    def entries(self):
        return [_Info(n) for n in self.files]

    def read(self, info):
        return self.files[info.filename]


class _Image:
    def close(self):
        pass


class Extraction(unittest.TestCase):
    def test_colour_settings_extracted_with_their_own_stamp(self):
        files = {
            "TVR_Sagaris_05/ColorShaderSettings1.xml": SAGARIS.encode(),
            "TVR_Sagaris_05/ShaderSettings.xml": b"<ShaderSettings/>",
            "TVR_Sagaris_05/sub/ColorShaderSettings2.xml": b"x",
        }
        source = Source("FH1", "FH1 disc", "media/cars/TVR_Sagaris_05.zip", 0, 3, "car", "x.iso")
        opened = []

        def fake_open(src):
            opened.append(src)
            return _Image(), _Zip(files), "tvr_sagaris_05/"

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(port_car, "open_car_zip", fake_open):
            got = port_car.extract_colour_settings(source, "TVR_Sagaris_05", Path(tmp), log=lambda *_: None)
            self.assertEqual(got, ["ColorShaderSettings1.xml"])
            folder = Path(tmp, "fh1", "TVR_Sagaris_05")
            self.assertEqual(paint.colour_settings(folder, 1)["TwoToneScale"], 0.5)
            stamp = json.loads((folder / port_car.COLOUR_SETTINGS_STAMP).read_text())
            self.assertEqual(stamp["files"], ["ColorShaderSettings1.xml"])
            # cached: the stamp answers, the zip isn't opened again
            port_car.extract_colour_settings(source, "TVR_Sagaris_05", Path(tmp), log=lambda *_: None)
            self.assertEqual(len(opened), 1)


if __name__ == "__main__":
    unittest.main()
