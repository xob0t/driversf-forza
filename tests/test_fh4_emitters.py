"""Offline fixtures for the FH4 controller index and emitter precedence."""

import struct
import unittest
from types import SimpleNamespace as Obj

from dsfforza.convert import fh4
from dsfforza.convert import fh4_lamps as lamps


def material(name, shader, offset, *, enabled=True):
    key = lamps.LIGHT_OFFSET if shader in lamps.LIGHTING else lamps.EMISSIVE_OFFSET
    params = {key: Obj(type=4, value=offset), lamps.EMISSIVE_ENABLED: Obj(type=3, value=enabled)}
    params[lamps.LIGHT_MASK_ENABLED] = Obj(type=3, value=enabled)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=params))


def emitting_glass(offset):
    # Isetta glassLTL and glassRTL, including both scalar gain factors.
    mat = material("gls_ML_CH1_Custom", "glm_ch1_illuminatingglass_ch1mask", offset)
    mat.params.parameters.update(
        {
            4285001346: Obj(value=False),
            2614023278: Obj(value=(1.0, 0.6653873, 0.4178851, 1.0)),
            1866843633: Obj(value=0.035),
            325377669: Obj(value=0.03125),
        }
    )
    return mat


class Controller(unittest.TestCase):
    def test_integer_reader(self):
        class Stream:
            def __init__(self, data):
                self.data = data

            def tell(self):
                return len(self.data)

            def __getitem__(self, key):
                return self.data[key]

        class Parameter:
            def deserialize(self, stream):
                self.hash, self.type = struct.unpack("<IB", stream[:5])

        lamps.bind({"ShaderParameter": Parameter})
        for key, kind, expected in [
            (lamps.LIGHT_OFFSET, 4, 69),
            (lamps.EMISSIVE_OFFSET, 4, 69),
            (lamps.EMISSIVE_OFFSET, 3, None),
            (42, 4, None),
        ]:
            probe = Parameter()
            probe.deserialize(Stream(struct.pack("<IBI", key, kind, 69)))
            self.assertEqual(getattr(probe, "value", None), expected)

    def test_unlabelled_bucket(self):
        for offset, role in [(0, "tail_light"), (1, "reverse_light"), (32, "taillightst"), (69, "taillight2S")]:
            m = material("LBK_standardCH1_001", "lighting_ch1normlite_ch1mask", offset)
            self.assertEqual(fh4.role("SecondaryLights", "taillightc", m), role)
        for offset, role in [(13, "oldhead"), (15, "drlwhite"), (17, "oldhead"), (18, "fogwhite"), (71, "oldhead")]:
            m = material("LBK_standardCH1_001", "lbk_ch1normal_ch1illumination", offset)
            self.assertEqual(fh4.role("PrimaryLights", "headlightl", m), role)

    def test_turn_surface_on_sided_assembly(self):
        m = material("LBK_custom_001(turn)", "int_m_ch1normglossalphaemissive", 70)
        for part, role in [
            ("taillightl", "indicator_left"),
            ("taillightr", "indicator_right"),
            ("taillightc", "dsf_trim_art"),
            ("glassrtl", "dsf_trim_art"),
        ]:
            self.assertEqual(fh4.role("SecondaryLights", part, m), role)
        m.name = "LBK_custom_001"
        self.assertEqual(fh4.role("SecondaryLights", "taillightr", m), "dsf_trim_art")
        m.name = "return"
        self.assertEqual(fh4.role("SecondaryLights", "taillightr", m), "dsf_trim_art")

    def test_bulbs_and_separate_cover(self):
        for offset, role in [(1, "reverse_light"), (20, "indicator_right"), (70, "dsf_trim_art")]:
            m = material("gls_lightBulb", "gls_ch1glossopacityemissive", offset)
            self.assertEqual(fh4.role("SecondaryLights", "taillightrbulbs", m), role)
            self.assertEqual(fh4.role("SecondaryLights", "glassrtl", m), "dsf_trim_art")
        m = material("gls_lightBulb", "gls_ch1glossopacityemissive", 1, enabled=False)
        self.assertEqual(fh4.role("SecondaryLights", "taillightrbulbs", m), "dsf_trim_art")

    def test_front_turn_precedes_headlight_fallback(self):
        for part, shader, offset, side in [
            ("headlightl", "lighting_ch1simple", 21, "left"),
            ("headlightr", "lighting_ch1normlite_ch1mask_wrad", 20, "right"),
        ]:
            amber = material("LBK_custom_001_amber", shader, offset)
            self.assertEqual(fh4.role("PrimaryLights", part, amber), "indicator_" + side)
            turn = material("lights_smooth_CH1_turn", "lighting_ch1simple", 70)
            self.assertEqual(fh4.role("PrimaryLights", part + "bulbs", turn), "indicator_" + side)
            turn.name = "lights_smooth_CH1_NULL"
            self.assertEqual(fh4.role("PrimaryLights", part + "bulbs", turn), "oldhead")

    def test_sided_turn_precedes_unsided_material_default(self):
        for name in ("turnsignal", "turn_signal"):
            m = material(name, "gls_ch1glossopacityemissive", 70)
            self.assertEqual(fh4.role("SecondaryLights", "taillightlbulbs", m), "indicator_left")
            self.assertEqual(fh4.role("SecondaryLights", "taillightrbulbs", m), "indicator_right")
        m = material("turnsignal", "m_ch2normglossalphaemissive", 70)
        self.assertEqual(fh4.role("SecondaryLights", "taillightr", m), "indicator_right")

    def test_glass_turn_needs_a_matching_rear_controller(self):
        for part, index, side in (("glassltl", 21, "left"), ("glassrtl", 20, "right")):
            mat = emitting_glass(index)
            self.assertEqual(fh4.role("SecondaryLights", part, mat), "indicator_" + side)
            for other in (0, 1, 13, 69, 70, 20 if index == 21 else 21):
                self.assertIsNone(lamps.emitter("SecondaryLights", part, "turn", emitting_glass(other).params))
            for other in ("taillightchmsl", "platelightus", "damage", "lensrtl", "taillightr"):
                self.assertIsNone(lamps.emitter("SecondaryLights", other, "turn", mat.params))
            self.assertIsNone(lamps.emitter("PrimaryLights", part, "turn", mat.params))
            mat.params.shader_name = "glm_ch2_illuminatingglass_ch1mask"
            self.assertIsNone(lamps.emitter("SecondaryLights", part, "turn", mat.params))

    def test_black_turn_glass_keeps_passive_transmission(self):
        for part, index in (("glassltl", 21), ("glassrtl", 20)):
            with self.subTest(part=part):
                mat = emitting_glass(index)
                fields = mat.params.parameters
                fields[fh4.GLASS_TINT] = Obj(value=(0.8307699, 0.2704978, 0.0, 1.0))
                fields[fh4.LENS_MASK_ENABLED] = Obj(value=False)
                fields[lamps.GLASS_EMISSION_COLOUR].value = (0.0, 0.0, 0.0, 1.0)
                self.assertEqual(fh4.role("SecondaryLights", part, mat), "detail_glass_fh4")

    def test_glass_turn_requires_active_scalar_emission(self):
        for key, inactive in (
            (lamps.EMISSIVE_ENABLED, False),
            (lamps.GLASS_EMISSION_RGB_MAP, True),
            (lamps.GLASS_EMISSION_COLOUR, (0.0, 0.0, 0.0, 1.0)),
            (1866843633, 0.0),
            (325377669, 0.0),
        ):
            with self.subTest(key=key):
                mat = emitting_glass(20)
                mat.params.parameters[key].value = inactive
                self.assertIsNone(lamps.emitter("SecondaryLights", "glassrtl", "turn", mat.params))
                del mat.params.parameters[key]
                self.assertIsNone(lamps.emitter("SecondaryLights", "glassrtl", "turn", mat.params))
        mat = emitting_glass(20)
        mat.params.parameters[lamps.EMISSIVE_OFFSET].type = 1
        self.assertIsNone(lamps.emitter("SecondaryLights", "glassrtl", "turn", mat.params))
        del mat.params.parameters[lamps.EMISSIVE_OFFSET]
        self.assertIsNone(lamps.emitter("SecondaryLights", "glassrtl", "turn", mat.params))

    def test_inactive_mask(self):
        m = material("LBK_standardCH1_001", "lighting_ch1normlite_ch1mask", 1, enabled=False)
        self.assertEqual(fh4.role("SecondaryLights", "taillightc", m), "dsf_trim_art")
        m.params.shader_name = "lighting_ch1simple"
        self.assertEqual(fh4.role("SecondaryLights", "taillightc", m), "reverse_light")

    def test_plate_lights_share_stop_and_side_assemblies(self):
        shader = "lighting_ch1normlite_ch1mask"
        for part, name in (
            ("taillightchmsl", "Chrome_platelight"),
            ("taillightchmsl", "platelight"),
            ("taillightchmsl", "light"),
            ("taillightl", "Plate_light"),
            ("taillightr", "Plate_light"),
        ):
            with self.subTest(part=part, name=name):
                self.assertEqual(fh4.role("SecondaryLights", part, material(name, shader, 13)), "dsf_trim_art")
        for name in ("Chrome", "lights_smooth_CH1_custom_br"):
            self.assertEqual(fh4.role("SecondaryLights", "taillightchmsl", material(name, shader, 0)), "tail_light")
        side = material("sidemarkerbrake", shader, 13)
        self.assertEqual(fh4.role("SecondaryLights", "taillightr", side), "tail_light")
        self.assertEqual(fh4.role("PrimaryLights", "headlightl", material("light", shader, 13)), "oldhead")
        plate = material("Plate_Light", "gls_ch1glossopacityemissive", 0)
        self.assertEqual(fh4.role("SecondaryLights", "platelightus", plate), "white_brake")

    def test_plate_override_requires_verified_binding(self):
        def centre(mat):
            return fh4.role("SecondaryLights", "taillightchmsl", mat)

        shader = "lighting_ch1normlite_ch1mask"
        self.assertEqual(centre(material("light", shader, 13, enabled=False)), "tail_light")
        self.assertEqual(centre(material("light", "lighting_ch1simple", 13)), "tail_light")
        self.assertEqual(centre(material("light", shader, 1)), "tail_light")
        self.assertEqual(centre(material("brake", shader, 13)), "tail_light")
        for key in (lamps.LIGHT_MASK_ENABLED, lamps.LIGHT_OFFSET):
            m = material("light", shader, 13)
            del m.params.parameters[key]
            self.assertEqual(centre(m), "tail_light")
        m = material("light", shader, 13)
        m.params.parameters[lamps.LIGHT_OFFSET].type = 1
        self.assertEqual(centre(m), "tail_light")

    def test_existing_function_wins(self):
        for name, role in [("reverse", "reverse_light"), ("turn", "indicator_right"), ("tail", "taillight2S")]:
            m = material(name, "lighting_ch1simple", 69)
            self.assertEqual(fh4.role("SecondaryLights", "taillightr", m), role)
