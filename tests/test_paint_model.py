"""tools/re/paint_model.py against the values read back in game (research/paint-re.md)."""

import importlib.util
import unittest

import numpy as np

from dsfforza import REPO

_spec = importlib.util.spec_from_file_location("paint_model", REPO / "tools" / "re" / "paint_model.py")
pm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pm)

# Vanilla 126's palette entry 0 as GPCH 26 received it (paintprobe, run vm1-20261030-152849).
RED = {
    "g_vec3TintColour2": (0.111, 0.003, 0.003),
    "g_vec3TintColour3": (0.494, 0.117, 0.117),
    "g_fresnelpower": 15.0,
    "g_fresnelbias": 0.01,
    "g_hCustomFresnelPower": 1.0,
    "g_hCustomReflectionAmount": 0.5,
    "g_hSecondSpecularIntensity": 0.1,
    "g_hSecondSpecularPower": 5.0,
}


class Albedo(unittest.TestCase):
    def test_texel_leaves_the_palette_colour(self):
        # The atlas paint block is (255, 198, 255), sRGB-read: red and blue 1, so A = paint.
        np.testing.assert_allclose(pm.TEXEL, (1.0, 0.5647, 1.0), atol=1e-3)
        np.testing.assert_allclose(
            pm.albedo(RED, 1.0), (0.111 + 0.01 * 0.383, 0.003 + 0.01 * 0.114, 0.003 + 0.01 * 0.114), atol=1e-6
        )

    def test_fresnel_as_stored(self):
        # The power is used as stored: power 15 keeps colour 2 until grazing angles.
        self.assertLess(pm.fresnel(RED, 0.5), 0.011)
        self.assertGreater(pm.fresnel(RED, 0.02), 0.7)

    def test_dark_pigment_and_live_transmission(self):
        # Unit ambient, no sun or environment. The two body programs export
        # sqrt(linear pigment * transmission), paint-re.md section 8.
        ndv = np.array([1.0, 0.7, 0.3, 0.2, 0.1, 0.01])
        transmission = np.array([0.95813149, 0.95604623, 0.81390533, 0.67693896, 0.45141343, 0.14205698])
        for rgb, metallic in (((0, 35, 0), False), ((0, 11, 31), True), ((35, 2, 2), True), ((128,) * 3, False)):
            with self.subTest(rgb=rgb):
                entry = pm.paint.shade(pm.paint.ForzaColour(1, rgb, metallic, ""))
                base = np.array(entry["g_vec3TintColour2"][:3])
                np.testing.assert_allclose(pm.albedo(entry, ndv), transmission[:, None] * base, atol=1e-8)

    def test_adjacent_swatches_at_facing_and_grazing(self):
        # Exercise the low-end inverse and diffuse ceiling, including the old
        # switches at green 45/46 and grey 225/226. Include a unit environment,
        # the native broad and narrow lobes, and ClearDay post.
        normal = -pm.unit(pm.CLEAR_DAY["sun_dir"])
        tangent = pm.unit(np.cross(normal, [0, 1, 0]))
        ndv = np.array([1.0, 0.5, 0.2, 0.1])
        eye = ndv[:, None] * normal + np.sqrt(1 - ndv**2)[:, None] * tangent

        def panel(rgb, metallic):
            entry = pm.paint.shade(pm.paint.ForzaColour(1, rgb, metallic, ""))
            return 255 * pm.paint.screen(pm.shade(entry, normal, eye, env=np.ones(3)))

        for metallic in (False, True):
            for pair in (((0, 45, 0), (0, 46, 0)), ((225,) * 3, (226,) * 3), ((225, 225, 228), (226, 226, 229))):
                with self.subTest(pair=pair, metallic=metallic):
                    a, b = (panel(rgb, metallic) for rgb in pair)
                    # The offline grade differs in secondary channels. Check
                    # the changing channel plus all channels at grazing.
                    channel = 1 if pair[0][0] == 0 else 0
                    np.testing.assert_allclose(a[:, channel], b[:, channel], atol=3)
                    np.testing.assert_allclose(a[-2:], b[-2:], atol=2)

    def test_white_diffuse_bound_and_live_reflection(self):
        # The unoccluded maximum is not directly along the sun. Compare the
        # analytic bound with GPCH 26 at the maximizing normal, including c11.
        light = pm.CLEAR_DAY
        for byte, metallic in ((252, True), (255, False)):
            entry = pm.paint.shade(pm.paint.ForzaColour(1, (byte,) * 3, metallic, ""))
            base = np.array(entry["g_vec3TintColour2"][:3])
            weights = base * pm.paint.REC601
            normal = pm.unit(
                -(weights @ light["sun"]) * pm.unit(light["sun_dir"])
                - (weights @ light["amb_lower"]) * pm.unit(light["amb_dir"])
            )
            tangent = pm.unit(np.cross(normal, [0, 1, 0]))
            ndv = np.array([1.0, 0.2, 0.1])
            eye = ndv[:, None] * normal + np.sqrt(1 - ndv**2)[:, None] * tangent
            hdr, parts = pm.shade(entry, normal, eye, env=np.ones(3), parts=True)
            diffuse = (parts["ambient"] + parts["sun"]) @ pm.paint.REC601
            np.testing.assert_allclose(diffuse, 1.70 * np.array([0.95813149, 0.67693896, 0.45141343]))
            np.testing.assert_allclose(parts["refl"][:, 0], pm.TEXEL[1] * 3 * np.array([0.025, 0.3, 0.4]))

            # Combined result at the same view, including reflection and glint.
            np.testing.assert_allclose(hdr @ pm.paint.REC601, [1.67121, 1.65904, 1.44506], atol=1e-5)


class Shade(unittest.TestCase):
    def test_no_broad_lobes_retains_the_glint(self):
        n = -pm.unit(pm.CLEAR_DAY["spec_dir"])
        solid = RED | pm.paint.clear_coat(pm.paint.FORZA_BODY)
        _, parts = pm.shade(solid, n, n, parts=True)
        np.testing.assert_allclose(parts["spec"], pm.TEXEL[1] * pm.CLEAR_DAY["spec"])

    def test_reflection_floor_on_facing_panels(self):
        n = np.array([0.0, 1.0, 0.0])
        e = np.array([0.0, 1.0, 0.0])
        _, parts = pm.shade(RED, n, e, env=np.ones(3), parts=True)
        # 0.565 x 0.025 x 0.5 x (0.638 + 0.112 + 0.25) x 3 = 0.021 of the environment
        np.testing.assert_allclose(parts["refl"], 0.0212, atol=5e-4)

    def test_sun_and_ambient_on_a_roof(self):
        # A roof facing up in ClearDay: sun N.L 0.76 x (3, 2.92, 2.55), ambient (0.454 +
        # 0.147 x 0.76) and so on: the light on it over its albedo.
        n = np.array([0.0, 1.0, 0.0])
        e = np.array([0.0, 1.0, 0.0])
        _, parts = pm.shade(RED, n, e, env=np.zeros(3), parts=True)
        light = (parts["sun"] + parts["ambient"]) / parts["albedo"]
        np.testing.assert_allclose(
            light,
            (0.76 * 3 + 0.454 + 0.147 * 0.76, 0.76 * 2.923 + 0.517 + 0.17 * 0.76, 0.76 * 2.554 + 0.6 + 0.2 * 0.76),
            rtol=0.01,
        )


class Target(unittest.TestCase):
    def test_bright_pass_clips_first_on_light_neutrals(self):
        for la in (0.07, pm.LA_REF, 0.32):
            for hue in (np.ones(3), np.array([0.8, 0.95, 1])):
                hdr = pm.LIGHT_SUN * pm.knee(hue, la) * hue
                # Bright pass 0CFF7616, before exposure. ClearDay threshold 0.5.
                self.assertAlmostEqual(hdr @ [0.299, 0.587, 0.114] - (la + 0.5), 1)
                e = pm.lm.exposure(la, pm.CLEAR_DAY["LC"], pm.CLEAR_DAY["MG"])
                self.assertLess(pm.lm.tonemap(hdr, e, pm.CLEAR_DAY["W"]).max(), 1)

    def test_knee_reaches_first_grade_face(self):
        for la in (0.07, pm.LA_REF, 0.32):
            e = pm.lm.exposure(la, pm.CLEAR_DAY["LC"], pm.CLEAR_DAY["MG"])
            for hue in np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 0.65, 0], [0, 0.15, 1]]):
                hdr = pm.LIGHT_SUN * pm.knee(hue, la) * hue
                coords = pm.lm.tonemap(hdr, e, pm.CLEAR_DAY["W"])
                self.assertAlmostEqual(coords.max(), 1.0)

    def test_pure_red_plateaus_at_knee(self):
        red = np.array([1, 0, 0])
        hdr = pm.LIGHT_SUN * pm.knee(red) * red
        top = pm.screen(hdr, la=pm.LA_REF)
        np.testing.assert_allclose(pm.screen(hdr * 2, la=pm.LA_REF), top)
        self.assertLess(pm.screen(hdr * 0.5, la=pm.LA_REF)[0], top[0])

    def test_round_trip(self):
        # A mid grey comes back as itself through the chain it was solved with.
        swatch = np.array([153, 153, 153]) / 255
        a = pm.albedo_for(swatch)
        shown = pm.screen(pm.LIGHT_REF * a, la=pm.LA_REF)
        np.testing.assert_allclose(shown, swatch, atol=3 / 255)


if __name__ == "__main__":
    unittest.main()
