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

    def test_inactive_mask(self):
        m = material("LBK_standardCH1_001", "lighting_ch1normlite_ch1mask", 1, enabled=False)
        self.assertEqual(fh4.role("SecondaryLights", "taillightc", m), "dsf_trim_art")
        m.params.shader_name = "lighting_ch1simple"
        self.assertEqual(fh4.role("SecondaryLights", "taillightc", m), "reverse_light")

    def test_existing_function_wins(self):
        for name, role in [("reverse", "reverse_light"), ("turn", "indicator_right"), ("tail", "taillight2S")]:
            m = material(name, "lighting_ch1simple", 69)
            self.assertEqual(fh4.role("SecondaryLights", "taillightr", m), role)
