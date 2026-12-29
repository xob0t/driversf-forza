"""Offline fixtures for the FH4 controller index and emitter precedence."""

import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

from PIL import Image

from dsfforza.build import fh4 as build
from dsfforza.convert import fh4
from dsfforza.convert import fh4_lamps as lamps
from dsfforza.convert.fh4 import materials


def material(
    name, shader, offset, *, enabled=True, colour=(1.0, 0.6653873, 0.4178851, 1.0), rgb_map=False, gains=(1.0, 16.0)
):
    key = lamps.LIGHT_OFFSET if shader in lamps.LIGHTING else lamps.EMISSIVE_OFFSET
    params = {key: Obj(type=4, value=offset), lamps.EMISSIVE_ENABLED: Obj(type=3, value=enabled)}
    params[lamps.LIGHT_MASK_ENABLED] = Obj(type=3, value=enabled)
    if shader in lamps.GLASS_EMISSIVE_SHADERS:
        params[lamps.GLASS_EMISSION_RGB_MAP] = Obj(type=3, value=rgb_map)
        params[lamps.GLASS_EMISSION_COLOUR] = Obj(type=1, value=colour)
        params[lamps.GLASS_EMISSION_GAINS[0]] = Obj(type=0, value=gains[0])
        params[lamps.GLASS_EMISSION_GAINS[1]] = Obj(type=0, value=gains[1])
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


class ReflectorCells(unittest.TestCase):
    def test_ch3_bucket_selects_metal_or_dielectric_without_assigning_a_lamp(self):
        mat = material("chrome_polished", "ch3_nonmetallightbuckets", 70)
        fields = mat.params.parameters
        fields[1472405926] = Obj(value=(0.004777,) * 3 + (1,))
        fields[2475239088] = Obj(value=(0.549585, 0.556114, 0.554256, 1))
        fields[1391041955] = Obj(value=0.948)
        ns = {"ShaderParameterName": Mock(ColorColorParam=1472405926)}
        for metal, rgb in [(True, (196, 197, 196)), (False, (15, 15, 15))]:
            fields[2560295535] = Obj(value=metal)
            tech = fh4.role("SecondaryLights", "taillightc", mat)
            self.assertEqual(tech, "dsf_trim_art")
            self.assertEqual(materials.backing_technique(tech, mat.params), "fh4_reflector")
            self.assertEqual(materials.backing_technique("taillightst", mat.params), "taillightst")
            self.assertEqual(materials.backing_pbr(mat.params), (metal, 0.948))
            self.assertEqual(fh4.swatch(ns, mat), rgb)

    def test_textured_reflector_uses_constant_f0_only_when_the_map_cannot_be_baked(self):
        model = Obj(vertex_layouts=[Obj(elements={"TEXCOORD0": Obj(format=35)})])
        for shader, fallback, mapped in (
            ("lighting_ch1normlitertint", (188, 255, 0), (0, 0, 255)),
            ("lbk_ch1normal_ch1illumination", (137, 188, 0), (0, 0, 188)),
            ("lbk_ch1normal_ch3illumination", (99, 137, 0), (0, 0, 137)),
        ):
            mat = material("lights_smooth_CH1_custom_off", shader, 70)
            fields = mat.params.parameters
            fields[259058124] = Obj(value=True)
            fields[237580586] = Obj(value=(0.5, 1, 0, 1))
            fields[2475239088] = Obj(value=(0.5,) * 4)
            fields[530277512] = Obj(value=(0.25,) * 4)
            fields[3272132913] = Obj(value=(0, 0, 0, 1))
            fields[1284940182] = Obj(path="reflectance")
            for missing, repeats, expected in [(True, 1, fallback), (False, 4096, fallback), (False, 1, mapped)]:
                with self.subTest(shader=shader, missing=missing, repeats=repeats):
                    mesh = Obj(vertex_layout_id=0, uv_transforms=[((0, repeats), (0, 1))])
                    sheets = fh4.Sheets({})
                    with patch.object(sheets, "texture", return_value=Image.new("RGB", (2, 2), "blue")) as texture:
                        if missing:
                            texture.side_effect = FileNotFoundError
                        sheets.plan_lamps({id(mat): [(model, mesh, mat, False)]})
                    self.assertEqual(sheets.lamp_images[0, 0].getpixel((0, 0)), (*expected, 255))

    def test_missing_rtint_colour_map_keeps_the_emission_mask(self):
        mat = material("lights", "lighting_ch1normlitertint", 13)
        fields = mat.params.parameters
        fields[259058124] = Obj(value=True)
        fields[237580586] = Obj(value=(0.5, 1, 0, 1))
        fields[1156339763] = Obj(path="emission")
        model = Obj(vertex_layouts=[Obj(elements={"TEXCOORD0": Obj(format=35)})])
        mesh = Obj(vertex_layout_id=0, uv_transforms=[((0, 1), (0, 1))])
        sheets = fh4.Sheets({})
        with patch.object(sheets, "texture", return_value=Image.new("L", (2, 2), 64)):
            sheets.plan_lamps({id(mat): [(model, mesh, mat, False)]})
        self.assertEqual(sheets.lamp_images[0, 0].getpixel((0, 0)), (188, 255, 0, 64))

    def test_flashing_lights_use_their_own_gloss_binding(self):
        mat = material("flashing", "lighting_flashinglights_001", 70)
        mat.params.parameters[2982486073] = Obj(value=0.625)
        self.assertEqual(materials.backing_pbr(mat.params), (True, 0.625))


class Controller(unittest.TestCase):
    def test_backfacing_geometry_cannot_become_an_emitting_cover(self):
        mat = emitting_glass(1)
        mat.name = "backfacingGeo|reverse"
        mat.params.parameters[fh4.GLASS_TINT] = Obj(value=(1, 1, 1, 1))
        self.assertIsNone(fh4.role("SecondaryLights", "glassctl", mat))
        self.assertIsNone(fh4.role("SecondaryLights", "reverselightglass", mat))

    def test_driver_view_keeps_emitting_lenses_transparent(self):
        mat = emitting_glass(69)
        mat.params.parameters[fh4.GLASS_TINT] = Obj(value=(1, 0, 0, 1))
        tech = fh4.role("SecondaryLights", "glassltl", mat)
        self.assertEqual(tech, lamps.EMITTING_LENS + "taillight2S")
        for section, expected in (("body", "light_cover"), ("taillightL", "taillightL")):
            binding = fh4.driver_binding("SecondaryLights", "glassltl", mat, section, tech)
            self.assertEqual(binding, (expected, "glass"))

    def test_shared_cover_and_diffuser_use_distinct_sheet_cells_in_either_order(self):
        mat = emitting_glass(1)
        mat.params.parameters[fh4.GLASS_TINT] = Obj(value=(1, 1, 1, 1))
        mat.params.parameters[1391041955] = Obj(value=0.8)
        for names in (("glassctl", "taillightc"), ("taillightc", "glassctl")):
            meshes = [Obj(name=name, material_id=0, levels_of_detail=2, render_pass=0x3C) for name in names]
            model = Obj(materials=[mat], meshes=meshes)
            sheets = fh4.Sheets(None)
            with patch("dsfforza.convert.fh4.sheets.swatch", return_value=(255, 255, 255)):
                sheets.plan([("SecondaryLights", model, 2)], set())
            draws = fh4.selected_meshes("SecondaryLights", model, 2, set())
            uv = {part: sheets.uv(binding, model, 0, 1)[0] for _, part, binding, _, _ in draws}
            self.assertNotEqual(uv["glassctl"], uv["taillightc"])
            ((x, y, right, bottom, pbr),) = sheets.backings
            self.assertEqual(pbr, (False, 0.8))
            for name, (u, v) in uv.items():
                self.assertEqual(x <= u < right and y <= v < bottom, name == "taillightc")

    def test_active_covers_require_both_controller_and_emission(self):
        from dsfforza.convert import lenses
        from dsfforza.convert.fh4.materials import GLASS_TINT

        for shader in (*lamps.ILLUMINATING_GLASS, "gls_ch1glossopacityemissive"):
            for part, offset, expected in [
                ("glassctl", 1, "reverse_light"),
                ("reverselightglass", 1, "reverse_light"),
                ("glassltl", 69, "taillight2S"),
                ("glassrtl", 69, "taillight2S"),
            ]:
                mat = material("cover", shader, offset)
                mat.params.parameters[GLASS_TINT] = Obj(value=(1, 0, 0, 1))
                tech = fh4.role("SecondaryLights", part, mat)
                self.assertEqual(tech, lamps.EMITTING_LENS + expected)
                self.assertTrue(lenses.is_glass_technique(tech))
            for offset, gain in [(70, 1), (72, 1), (1, 0), (13, 1)]:
                mat = material("cover", shader, offset, gains=(gain, 1))
                self.assertIsNone(lamps.cover_function("SecondaryLights", "glassctl", mat.params))

    def test_marker_housing_keeps_its_original_material(self):
        from dsfforza.convert.fh4.materials import LIGHTING_IS_METAL, backing_technique

        mat = material("housing", "lighting_ch1normlite_ch1mask", 72)
        mat.params.parameters.update({LIGHTING_IS_METAL: Obj(value=True), 1610174055: Obj(value=0.5)})
        self.assertEqual(backing_technique("chrome", mat.params), "chrome")
        mat.params.parameters[lamps.LIGHT_OFFSET].value = 70
        self.assertEqual(backing_technique("chrome", mat.params), "fh4_reflector")

    def test_combination_indicator_report(self):
        lamps = [{"function": f} for f in ("head", "tail", "reverse")]
        self.assertEqual(build.missing_lamp_functions(lamps), ["indicator"])
        for function in ("indicator", "drl_ind", "brake_ind"):
            combined = [{"function": function}]
            self.assertEqual(build.missing_lamp_functions(lamps + combined), [])
            self.assertEqual(build.missing_lamp_functions(combined), ["head", "reverse", "tail"])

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
            (lamps.EMISSIVE_OFFSET_ALT, 4, 21),
            (lamps.EMISSIVE_OFFSET, 3, None),
            (lamps.EMISSIVE_OFFSET_ALT, 3, None),
            (42, 4, None),
        ]:
            probe = Parameter()
            probe.deserialize(Stream(struct.pack("<IBI", key, kind, expected or 69)))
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

    def test_passive_lighting_requires_the_shader_index(self):
        for shader, key, other in [
            ("lighting_ch1normlitertint", lamps.EMISSIVE_OFFSET, lamps.LIGHT_OFFSET),
            ("lighting_ch1simple", lamps.LIGHT_OFFSET, lamps.EMISSIVE_OFFSET),
            ("lighting_ch1normlite_ch1mask", lamps.LIGHT_OFFSET, lamps.EMISSIVE_OFFSET),
            ("lighting_ch1normlite_ch1mask_ch1opacity", lamps.LIGHT_OFFSET, lamps.EMISSIVE_OFFSET),
            ("lighting_ch2normlite_ch1mask", lamps.LIGHT_OFFSET, lamps.EMISSIVE_OFFSET),
            ("lighting_nomaps", lamps.LIGHT_OFFSET, lamps.EMISSIVE_OFFSET),
        ]:
            with self.subTest(shader=shader):
                fields = {other: Obj(type=4, value=70)}
                self.assertFalse(lamps.passive_lighting(shader, None))
                self.assertFalse(lamps.passive_lighting(shader, fields))
                for kind, value in [(3, 70), (4, 13), (4, 72)]:
                    fields[key] = Obj(type=kind, value=value)
                    self.assertFalse(lamps.passive_lighting(shader, fields))
                fields[key] = Obj(type=4, value=70)
                fields[other].value = 13
                self.assertTrue(lamps.passive_lighting(shader, fields))

    def test_null_bucket_keeps_its_reflector_without_a_headlight(self):
        from dsfforza.convert.fh4.materials import LIGHTING_IS_METAL, backing_technique

        for shader, gloss in [("lighting_ch1normlitertint", 1391041955), ("lighting_ch1simple", 1610174055)]:
            mat = material("LBK_standardCH1_003", shader, 70)
            mat.params.parameters.update({gloss: Obj(value=0.8), LIGHTING_IS_METAL: Obj(value=False)})
            role = fh4.role("PrimaryLights", "headlightl", mat)
            self.assertEqual(role, "dsf_trim_art")
            self.assertEqual(backing_technique(role, mat.params), "fh4_reflector")
            for name in ("hl", "LBK_custom_001(headlight)", "highhead"):
                mat.name = name
                self.assertEqual(fh4.role("PrimaryLights", "headlightl", mat), "oldhead")
            for offset, expected in [(13, "oldhead"), (15, "drlwhite"), (18, "fogwhite")]:
                live = material("LBK_standardCH1_003", shader, offset)
                self.assertEqual(fh4.role("PrimaryLights", "headlightl", live), expected)

    def test_centre_stop_fallback_excludes_only_proven_passive_housings(self):
        from dsfforza.convert.fh4.materials import LIGHTING_IS_METAL, backing_technique

        for shader in (
            "lighting_ch1simple",
            "lighting_ch1normlite_ch1mask",
            "lighting_ch2normlite_ch1mask",
            "lighting_ch1normlite_ch1mask_ch1opacity",
        ):
            with self.subTest(shader=shader):
                mat = material("metal_satin", shader, 70)
                mat.params.parameters.update({LIGHTING_IS_METAL: Obj(value=True), 1610174055: Obj(value=0.8)})
                role = fh4.role("SecondaryLights", "taillightchmsl", mat)
                self.assertEqual(role, "dsf_trim_art")
                self.assertEqual(backing_technique(role, mat.params), "fh4_reflector")
                mat.name = "brake"
                self.assertEqual(fh4.role("SecondaryLights", "taillightchmsl", mat), "tail_light")
                live = material("unlit", shader, 0)
                self.assertEqual(fh4.role("SecondaryLights", "taillightchmsl", live), "tail_light")

    def test_null_index_alone_cannot_rule_out_radiosity_or_unknown_shaders(self):
        for shader in (
            "lighting_ch1normlite_ch1mask_wrad",
            "lighting_ch2normlite_ch1mask_wrad",
            "lighting_ch1simple_wrad",
            "lighting_unknown",
        ):
            mat = material("metal_satin_A", shader, 70)
            mat.params.parameters[lamps.LIGHT_OFFSET] = Obj(type=4, value=70)
            self.assertFalse(lamps.passive_lighting(shader, mat.params.parameters))
            self.assertEqual(fh4.role("PrimaryLights", "headlightl", mat), "oldhead")
            self.assertEqual(fh4.role("SecondaryLights", "taillightchmsl", mat), "tail_light")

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
            self.assertEqual(fh4.role("PrimaryLights", part + "bulbs", turn), "dsf_trim_art")
            self.assertEqual(fh4.role("SecondaryLights", "taillightchmsl", turn), "dsf_trim_art")

    def test_sided_turn_precedes_unsided_material_default(self):
        for name in ("turnsignal", "turn_signal"):
            m = material(name, "gls_ch1glossopacityemissive", 70)
            self.assertEqual(fh4.role("SecondaryLights", "taillightlbulbs", m), "indicator_left")
            self.assertEqual(fh4.role("SecondaryLights", "taillightrbulbs", m), "indicator_right")
        m = material("turnsignal", "m_ch2normglossalphaemissive", 70)
        self.assertEqual(fh4.role("SecondaryLights", "taillightr", m), "indicator_right")

    def test_explicit_null_turn_tokens(self):
        # lol_6_t70_69 rightsignal would otherwise become a headlight. The
        # Civic and Ghibli reuse a left-named material on the right assembly.
        for name in (
            "rightsignal",
            "LBK_LeftSignal",
            "leftturnsignal",
            "rightturnsignal",
            "turnsignal_left",
            "turnsignal_right",
            "leftturnsignalbulb",
            "rightturnbulb",
            "LBK_smoothchrome_turnl",
            "hl_turnr",
            "turn_gls_lightbulb",
            "gls_lightbulb_turn_null",
            "LBK_custom_002_B_IndicatorL",
            "bulb_signal",
            "signal_l",
            "signal_r",
            "lbk_standardch1_026_custom_h+turn",
            "lbk_standardch1_003_turnlightl",
            "lturn",
            "rturn",
            "gls_lightbulb_lturn",
            "gls_lightbulb_custom_headturn",
            "gls_lightbulb_custom_headturnl",
            "turn2",
            "glasssignal",
            "glasssignalr",
            "bulbturn",
            "glsturnsignal",
            "glsturnsignalbulb",
            "gls_ch1_custom_indi",
            "lights_smooth_ch1_indi_plain",
            "gls_lightbulb_indi",
        ):
            with self.subTest(name=name):
                mat = material(name, "lighting_ch1simple", 70)
                self.assertEqual(fh4.role("PrimaryLights", "headlightr", mat), "indicator_right")
        bulb = material("turn_bulb", "gls_ch1glossopacityemissive", 70)
        self.assertEqual(fh4.role("SecondaryLights", "taillightl", bulb), "indicator_left")
        for name in (
            "return",
            "turnandbrake",
            "signalman",
            "turn_off",
            "turn_off_l",
            "off_signal_off",
            "custom_h_off+turn",
            "gls_turn_off+head",
            "gls_turn+off",
            "gls_window",
            "gls_windsheild",
            "indigo",
            "lights_flashinglights",
            "amber",
            "brake",
            "reverse",
            "tail",
            "marker",
        ):
            self.assertIsNone(lamps.TURN.search(name), name)
        off = material("lights_smooth_CH1_turn_off", "lbk_ch1normal_ch1illumination", 70)
        self.assertEqual(fh4.role("SecondaryLights", "taillightl", off), "dsf_trim_art")

    def test_exterior_null_turn_assemblies(self):
        for kind, part, name, side in (
            ("Hood", "hoodsidemarkerlbulbs", "gls_lightbulb_turnl", "left"),
            ("BumperF", "bumperfsidemarkerl", "turnleft", "left"),
            ("BumperR", "bumperrsidemarkerl", "gls_lightbulb_custom_turnl", "left"),
            ("BumperR", "bumperrsidemarkerr", "lbk_smoothchrome_custom_turnl", "right"),
            ("Fenders", "sidemarkerr", "LBK_smoothchrome_turn", "right"),
            ("Fenders", "fenderssidemarkerbulbsl", "gls_lightbulb_turn", "left"),
            ("Fenders", "fenderssidemarkerlbulbs", "gls_lightbulb_custom_headturnl", "left"),
            ("Doors", "wingmirrorr", "LBK_sidesignal", "right"),
            ("Platform", "bodysidemarkerl", "gls_lightbulb_custom_turnl", "left"),
            ("Platform", "bodysidemarkerl", "gls_lightbulb_lturn", "left"),
        ):
            with self.subTest(part=part, name=name):
                mat = material(name, "gls_ch1glossopacityemissive", 70)
                self.assertEqual(fh4.role(kind, part, mat), "indicator_" + side)
        for name, offset, enabled in (("signal", 70, False), ("signal", 13, True), ("amber", 70, True)):
            mat = material(name, "gls_ch1glossopacityemissive", offset, enabled=enabled)
            self.assertIsNone(lamps.emitter("Doors", "wingmirrorr", name, mat.params))

    def test_explicit_null_turn_outer_covers(self):
        from dsfforza.convert import lenses
        from dsfforza.convert.fh4.materials import GLASS_TINT

        # Active eo == 70 outer covers with explicit TURN labels on sided cover parts
        # route to the native v5 emitting lens path (MER_AMGGTR_17, TVR_Sagaris_05,
        # VW_Type2_63, REN_AlpineA110_73, TOY_HiluxArctic_14).
        for kind, part, name, shader, expected in (
            ("SecondaryLights", "lensltl", "gls_leftsignal", "gls_ch1glossopacityemissive", "indicator_left"),
            ("SecondaryLights", "lensrtl", "gls_rightsignal", "gls_ch1glossopacityemissive", "indicator_right"),
            ("PrimaryLights", "glasslhl", "gls_sealedbeam_010_turn", "glm_ch1_illuminatingglass", "indicator_left"),
            ("PrimaryLights", "glassrhl", "reflector_seambeam_turn", "glm_ch1_illuminatingglass", "indicator_right"),
            (
                "SecondaryLights",
                "glassltl",
                "gls_maskededge_002_turn",
                "glm_ch1_illuminatingglass_ch1mask",
                "indicator_left",
            ),
            (
                "SecondaryLights",
                "glassrtl",
                "gls_maskededge_002_turn",
                "glm_ch1_illuminatingglass_ch1mask",
                "indicator_right",
            ),
            ("SecondaryLights", "glassltl", "lturn", "gls_ch1glossopacityemissive", "indicator_left"),
            ("SecondaryLights", "glassrtl", "rturn", "gls_ch1glossopacityemissive", "indicator_right"),
            ("SecondaryLights", "glassltl", "gls_ch1_custom_indi", "gls_ch1glossopacityemissive", "indicator_left"),
        ):
            with self.subTest(kind=kind, part=part, name=name):
                mat = material(name, shader, 70)
                mat.params.parameters[GLASS_TINT] = Obj(value=(1.0, 0.361, 0.0, 1.0))
                tech = fh4.role(kind, part, mat)
                self.assertEqual(tech, lamps.EMITTING_LENS + expected)
                self.assertTrue(lenses.is_glass_technique(tech))

        # Unlabelled, centre, _off, non-turn (windsheild), and inactive eo == 70 covers stay non-emitting.
        for kind, part, name, kwargs in (
            ("SecondaryLights", "glassltl", "gls_colored", {}),
            ("SecondaryLights", "glassctl", "gls_turn", {}),
            ("SecondaryLights", "glasschmsl", "gls_turn", {}),
            ("SecondaryLights", "glassltl", "gls_turn_off", {}),
            ("SecondaryLights", "glassltl", "custom_h_off+turn", {}),
            ("SecondaryLights", "glassltl", "gls_turn_off+head", {}),
            ("SecondaryLights", "glassltl", "gls_windsheild", {}),
            ("SecondaryLights", "glassltl", "gls_turn", {"enabled": False}),
            ("SecondaryLights", "glassltl", "gls_turn", {"colour": (0.0, 0.0, 0.0, 1.0)}),
            ("SecondaryLights", "glassltl", "gls_turn", {"gains": (0.0, 1.0)}),
        ):
            with self.subTest(kind=kind, part=part, name=name, kwargs=kwargs):
                mat = material(name, "glm_ch1_illuminatingglass_ch1mask", 70, **kwargs)
                self.assertIsNone(lamps.cover_function(kind, part, mat.params, name))

    def test_int_ch2_scalar_turn(self):
        # MER_AMGGT_15 uses LBK_LeftSignal on both mirrors. This shader
        # has one gain and no second glass multiplier.
        for key, inactive in (
            (200487307, False),
            (2614023278, (0, 0, 0, 1)),
            (1866843633, 0.0),
            (1227912096, 13),
        ):
            with self.subTest(key=key):
                mat = material("LBK_LeftSignal", "int_m_ch2normglossalphaemissive", 70)
                fields = mat.params.parameters
                fields[2614023278] = Obj(value=(0.6239604, 0.1778884, 0, 1))
                fields[1866843633] = Obj(value=2.0)
                self.assertEqual(fh4.role("Doors", "wingmirrorsidemarkerr", mat), "indicator_right")
                fields[key].value = inactive
                self.assertEqual(fh4.role("Doors", "wingmirrorsidemarkerr", mat), "dsf_trim_art")
                del fields[key]
                self.assertEqual(fh4.role("Doors", "wingmirrorsidemarkerr", mat), "dsf_trim_art")

    def test_glass_turn_needs_a_matching_rear_controller(self):
        for part, index, side in (("glassltl", 21, "left"), ("glassrtl", 20, "right")):
            mat = emitting_glass(index)
            self.assertEqual(fh4.role("SecondaryLights", part, mat), "indicator_" + side)
            for other in (0, 1, 13, 69, 70, 20 if index == 21 else 21):
                self.assertIsNone(lamps.emitter("SecondaryLights", part, "turn", emitting_glass(other).params))
            for other in ("taillightchmsl", "platelightus", "damage", "lensrtl"):
                self.assertIsNone(lamps.emitter("SecondaryLights", other, "turn", mat.params))
            self.assertIsNone(lamps.emitter("PrimaryLights", part, "turn", mat.params))
            mat.params.shader_name = "glm_ch2_illuminatingglass_ch1mask"
            self.assertIsNone(lamps.emitter("SecondaryLights", part, "turn", mat.params))

    def test_inner_glass_diffusers_need_active_controllers(self):
        for shader in fh4.ILLUMINATING_GLASS:
            with self.subTest(shader=shader):
                for part, index, expected in (
                    ("taillightl", 32, "taillightst"),
                    ("taillightr", 69, "taillight2S"),
                    ("taillightchmsl", 32, "taillightst"),
                    ("taillightr", 20, "indicator_right"),
                ):
                    mat = material("diffuser", shader, index)
                    self.assertEqual(fh4.role("SecondaryLights", part, mat), expected)
                    for cover in ("glassctl", "lenschmsl", "reverselightglass", "lightcovers", "damage"):
                        self.assertIsNone(lamps.emitter("SecondaryLights", cover, "diffuser", mat.params))
                # Active eo == 70 non-cover ILLUMINATING_GLASS diffusers with explicit TURN
                # labels bind sided indicators (AST_One77_10, AUD_RS7_13, KOE_Agera*, BUG_Chiron_17).
                self.assertEqual(
                    fh4.role("PrimaryLights", "headlightl", material("turn", shader, 70)),
                    "indicator_left",
                )
                self.assertEqual(
                    fh4.role("SecondaryLights", "taillightr", material("led_turn", shader, 70)),
                    "indicator_right",
                )
                # Centre parts and outer covers stay excluded from emitter().
                self.assertEqual(
                    fh4.role("SecondaryLights", "taillightc", material("turn", shader, 70)),
                    "dsf_trim_art",
                )
                self.assertIsNone(
                    lamps.emitter("SecondaryLights", "glassrtl", "turn", material("turn", shader, 70).params)
                )
                for mat in (
                    material("diffuser", shader, 32, enabled=False),
                    material("diffuser", shader, 32, gains=(0.0, 1.0)),
                    material("diffuser", shader, 32, colour=(0.0,) * 4),
                    material("diffuser", shader, 70),
                    material("turn", shader, 70, enabled=False),
                    material("turn", shader, 70, gains=(0.0, 1.0)),
                    material("turn", shader, 70, colour=(0.0,) * 4),
                    material("diffuser", shader, 72),
                ):
                    self.assertEqual(fh4.role("SecondaryLights", "taillightr", mat), "dsf_trim_art")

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
                self.assertEqual(fh4.role("SecondaryLights", part, material(name, shader, 13)), "dsf_trim_art~numplate")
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
        # Reverse and brake retain their own functions. Offset_Null lights neither the plate nor the stop.
        self.assertEqual(centre(material("light", shader, 1)), "reverse_light")
        self.assertEqual(centre(material("light", shader, 0)), "tail_light")
        self.assertEqual(centre(material("light", shader, 70)), "dsf_trim_art")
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

    def test_secondary_lights_spelling_typos_and_additional_controllers(self):
        # Stock CarScene typos on LOT_ExigeS_12 and FER_F40Competizione_89.
        tail = material("lbk_standardch1_004", "lighting_ch1normlite_ch1mask", 69)
        rev = material("lbk_standardch1_005", "lighting_ch1normlite_ch1mask", 1)
        for typo in ("SecondayLights", "Secondaryights"):
            self.assertEqual(fh4.part_type(typo), "SecondaryLights")
            self.assertEqual(fh4.role(typo, "taillightl", tail), "taillight2S")
            self.assertEqual(fh4.role(typo, "taillightr", rev), "reverse_light")
        # FogLightAmount (18) in SecondaryLights shares Fog input with 48.
        fog = material("lbk_smoothchrome_custom_fog", "lighting_ch1normlite_ch1mask", 18)
        self.assertEqual(fh4.role("SecondaryLights", "taillightc", fog), "fogred")
        # HighBeamSepAmount (37) and DayTimeRLAmountDay (38) in PrimaryLights.
        self.assertEqual(
            fh4.role("PrimaryLights", "headlightl", material("lbk", "lighting_ch1normlite_ch1mask", 37)),
            "oldhead",
        )
        self.assertEqual(
            fh4.role("PrimaryLights", "headlightl", material("lbk", "lbk_ch1normal_ch1illumination", 38)),
            "drlwhite",
        )
        # Singular 'bulb' parts on gls_ch1glossopacityemissive and SIDED (2002 Turbo, ZR1).
        self.assertEqual(
            fh4.role(
                "PrimaryLights", "headlightllightbulb", material("incandescent_1", "gls_ch1glossopacityemissive", 71)
            ),
            "oldhead",
        )
        self.assertEqual(
            fh4.role("PrimaryLights", "foglightbulbl", material("solid_glass", "gls_ch1glossopacityemissive", 18)),
            "fogwhite",
        )
        self.assertEqual(
            fh4.role("SecondaryLights", "taillightlbulb", material("gls_lightbulb", "gls_ch1glossopacityemissive", 21)),
            "indicator_left",
        )
        self.assertEqual(
            fh4.role("SecondaryLights", "taillightrbulb", material("gls_lightbulb", "gls_ch1glossopacityemissive", 20)),
            "indicator_right",
        )

    def test_exterior_turn_and_reverse_controllers(self):
        # Explicit turn controllers on non-light exterior attachments require matching L/R suffix.
        for kind, part_l, part_r in (
            ("BumperF", "bumperfsidemarkerl", "bumperfsidemarkerr"),
            ("Fenders", "fenderssidemarkerl", "fenderssidemarkerr"),
            ("Doors", "wingmirrorl", "wingmirrorr"),
            ("Platform", "bodysidemarkerl", "bodysidemarkerr"),
        ):
            m_l = material("lbk_custom", "lighting_ch1normlitertint", 21)
            m_r = material("lbk_custom", "lighting_ch1normlitertint", 20)
            self.assertEqual(fh4.role(kind, part_l, m_l), "indicator_left")
            self.assertEqual(fh4.role(kind, part_r, m_r), "indicator_right")
            # Swapped side/controller (e.g. DOD_ChargerRT_69 fenders) is rejected.
            self.assertEqual(fh4.role(kind, part_l, m_r), "dsf_trim_art")
            self.assertEqual(fh4.role(kind, part_r, m_l), "dsf_trim_art")
        # SidelightIndicatorLeft/Right (67/68) map to DRL + indicator.
        m_sl = material("lbk_projector_001", "lighting_ch1normlitertint", 67)
        m_sr = material("lbk_projector_001", "lighting_ch1normlitertint", 68)
        self.assertEqual(fh4.role("BumperF", "sidemarkerl", m_sl), "slinlorange")
        self.assertEqual(fh4.role("BumperF", "sidemarkerr", m_sr), "slinrorange")
        # Unsided nouns ending in 'r' or 'l' must not match EXTERIOR_SIDE.
        for kind, unsided in (
            ("BumperF", "sidemarker"),
            ("Fenders", "fender"),
            ("Doors", "door"),
            ("Doors", "wingmirror"),
            ("BumperF", "signal"),
            ("Platform", "tail"),
        ):
            for offset in (20, 21, 67, 68):
                self.assertEqual(
                    fh4.role(kind, unsided, material("lbk_custom", "lighting_ch1normlitertint", offset)),
                    "dsf_trim_art",
                )
        # Cabin Dash turn arrows stay interior.
        self.assertEqual(fh4.role("Dash", "dashl", material("arrow", "lighting_ch1simple", 21)), "interior")
        # Platform active turn glass on glm_ch1_illuminatingglass (1953 Corvette).
        for part, offset, expected in (
            ("glassbodysidemarkerl", 21, "indicator_left"),
            ("glassbodysidemarkerr", 20, "indicator_right"),
        ):
            glass_turn = emitting_glass(offset)
            glass_turn.params.shader_name = "glm_ch1_illuminatingglass"
            self.assertEqual(fh4.role("Platform", part, glass_turn), expected)
        # Exterior rear reverse controllers on BumperR and Platform.
        rev_lit = material("chrome_ridges", "lighting_ch1normlite_ch1mask", 1)
        rev_bulb = material("reverslight", "gls_ch1glossopacityemissive", 1)
        self.assertEqual(fh4.role("BumperR", "bumperrsidemarkerr", rev_lit), "reverse_light")
        self.assertEqual(fh4.role("BumperR", "bumperrsidemarkerrbulbs", rev_bulb), "reverse_light")
        self.assertEqual(fh4.role("Platform", "bodysidemarkerr", rev_lit), "reverse_light")
        # Front bumper does not bind ReverseLightAmount.
        self.assertEqual(fh4.role("BumperF", "bumperfsidemarkerr", rev_lit), "dsf_trim_art")

    def test_controller_precedence_over_generic_fallbacks(self):
        # R1a: DRL (15/38) and Fog (18) override generic headlight* / headlight*bulbs fallbacks.
        for offset, expected in ((15, "drlwhite"), (38, "drlwhite"), (18, "fogwhite")):
            m = material("lights_bump_ch1", "lighting_ch1normlite_ch1mask", offset)
            self.assertEqual(fh4.role("PrimaryLights", "headlightl", m), expected)
            self.assertEqual(fh4.role("PrimaryLights", "headlightlbulbs", m), expected)
        # Explicit headlight, turn, and EMITTERS labels stay intact over DRL/fog controllers.
        for part, name, shader, offset, expected in (
            ("headlightl", "lights_smooth_CH1_HIGHhead", "lighting_ch1normlite_ch1mask_wrad", 15, "oldhead"),
            ("headlightl", "lights_smooth_CH1_custom_headhigh", "lbk_ch1normal_ch1illumination", 15, "oldhead"),
            ("headlightlliveryemmisive", "headlightLivery_Emmisive", "lighting_ch1simple", 15, "oldhead"),
            ("headlightl", "gls_sealedbeam_014", "gls_ch1glossopacityemissive", 15, "oldhead"),
            ("headlightl", "lbk_smoothchrome_turn", "lighting_ch1normlite_ch1mask", 15, "indicator_left"),
            ("foglightl", "drl", "lighting_ch1normlite_ch1mask", 18, "drlwhite"),
        ):
            with self.subTest(part=part, name=name, offset=offset):
                self.assertEqual(fh4.role("PrimaryLights", part, material(name, shader, offset)), expected)
        # R1b: Reverse (1) and rear fog (18/48) override generic taillightchmsl and "tail" fallbacks.
        for offset, expected in ((1, "reverse_light"), (18, "fogred"), (48, "fogred")):
            m = material("lights_smooth_CH1", "lighting_ch1normlite_ch1mask", offset)
            self.assertEqual(fh4.role("SecondaryLights", "taillightchmsl", m), expected)
            tail_m = material("tail_signal_lbk", "lighting_ch1normlite_ch1mask", offset)
            self.assertEqual(fh4.role("SecondaryLights", "taillightl", tail_m), expected)
        # Explicit rear brake, reverse, and turn labels stay intact.
        for part, name, offset, expected in (
            ("taillightl", "lights_smooth_ch1_turn", 1, "indicator_left"),
            ("taillightr", "lbk_standardch1_026_custom_reverse", 18, "reverse_light"),
            ("taillightl", "hl_brake", 48, "tail_light"),
            ("taillightr", "lights_smooth_ch1_brake", 1, "tail_light"),
        ):
            with self.subTest(part=part, name=name, offset=offset):
                m = material(name, "lighting_ch1normlite_ch1mask", offset)
                self.assertEqual(fh4.role("SecondaryLights", part, m), expected)

    def test_non_bulb_glass_emissive_and_positive_emission_proof(self):
        # R2: Non-bulb gls_ch1glossopacityemissive emitters (ALF_GTA_65, POR_718CaymanGTS_18, AST_Vanquish_13).
        brake = material("brake_bulb", "gls_ch1glossopacityemissive", 69, colour=(0.578, 0.002, 0.002, 1.0))
        self.assertEqual(fh4.role("SecondaryLights", "taillightl", brake), "taillight2S")
        inc = material("incandescent_1", "gls_ch1glossopacityemissive", 71)
        self.assertEqual(fh4.role("PrimaryLights", "incandescentl", inc), "oldhead")
        # POR_718CaymanGTS_18: active emitter takes precedence over ROLES["gls_windsheild"] / ROLES["blackglass"].
        rev = material("gls_windsheild", "gls_ch1glossopacityemissive", 1, colour=(0.716, 0.791, 0.965, 1.0))
        self.assertEqual(fh4.role("SecondaryLights", "taillightr", rev), "reverse_light")
        blk = material("blackGlass", "gls_ch1glossopacityemissive", 0, colour=(1.0, 0.009, 0.001, 1.0))
        self.assertEqual(fh4.role("SecondaryLights", "taillightr", blk), "tail_light")
        # Sided turn on non-bulb gls_ch1glossopacityemissive (AST_Vanquish_13).
        turn = material("turn", "gls_ch1glossopacityemissive", 70, colour=(0.624, 0.178, 0.0, 1.0))
        self.assertEqual(fh4.role("SecondaryLights", "taillightr", turn), "indicator_right")
        # RGB emission map branch (4285001346=True) does not multiply by CB0[0][1].rgb.
        rgb_map_mat = material(
            "gls_projector", "gls_ch1glossopacityemissive", 13, colour=(0.0, 0.0, 0.0, 1.0), rgb_map=True
        )
        self.assertEqual(fh4.role("PrimaryLights", "headlightl", rgb_map_mat), "oldhead")
        # Passive glass/lens/damage/*glass/*covers parts remain excluded.
        for excluded in ("glasslhl", "lenslhl", "damage", "headlightlglass", "headlightcovers"):
            with self.subTest(excluded=excluded):
                self.assertIsNone(lamps.emitter("PrimaryLights", excluded, "gls_clear", inc.params))
        # Black scalar emission colour or non-positive gains emit zero in CarLightScenario.pc.pso.
        for part in ("taillightl", "taillightlbulbs"):
            for kwargs in (
                {"colour": (0.0, 0.0, 0.0, 1.0)},
                {"gains": (0.0, 16.0)},
                {"gains": (1.0, 0.0)},
                {"enabled": False},
            ):
                with self.subTest(part=part, kwargs=kwargs):
                    m = material("gls_lightbulb", "gls_ch1glossopacityemissive", 69, **kwargs)
                    self.assertIsNone(lamps.emitter("SecondaryLights", part, "gls_lightbulb", m.params))
        # Missing RGB_MAP switch or gains fail closed.
        for missing_key in (lamps.GLASS_EMISSION_RGB_MAP, lamps.GLASS_EMISSION_COLOUR, *lamps.GLASS_EMISSION_GAINS):
            with self.subTest(missing_key=missing_key):
                m = material("gls_colored", "gls_ch1glossopacityemissive", 69)
                del m.params.parameters[missing_key]
                self.assertIsNone(lamps.emitter("SecondaryLights", "taillightl", "gls_colored", m.params))

    def test_lego_gloss_opacity_emissive_controller(self):
        # R3: LEG_Senna_19 SecondaryLights/taillightl binds controller 69 on gls_ch1glossopacityemissive_lego.
        lego_tail = material(
            "gls_colored",
            "gls_ch1glossopacityemissive_lego",
            69,
            colour=(1.0, 0.009, 0.001, 1.0),
            gains=(1.0, 1.0),
        )
        self.assertEqual(fh4.role("SecondaryLights", "taillightl", lego_tail), "taillight2S")
        # Black scalar emission or zero gain is rejected.
        black = material("gls_colored", "gls_ch1glossopacityemissive_lego", 69, colour=(0.0, 0.0, 0.0, 1.0))
        self.assertEqual(fh4.role("SecondaryLights", "taillightl", black), "dsf_trim_art")
        # Outer LEGO glass covers keep their existing labelled_lamp path rather than controller overrides.
        lego_glass = material("gls_outer", "gls_ch1glossopacityemissive_lego", 69, colour=(1.0, 0.009, 0.001, 1.0))
        self.assertIsNone(lamps.emitter("SecondaryLights", "glassltl", "gls_outer", lego_glass.params))
        self.assertEqual(fh4.role("SecondaryLights", "glassltl", lego_glass), "drlred")

    def test_same_guid_alt_turn_controller_and_guards(self):
        # R4a: EMISSIVE_OFFSET_ALT (2019041490) shares the exact 16-byte CBMP GUID of
        # EMISSIVE_OFFSET (1227912096) when live EMISSIVE_OFFSET is 70 (Offset_Null).
        guid_m2 = bytes.fromhex("3516e70c236a71439a087080b12fae74")
        guid_gls = bytes.fromhex("099da0c6c12e1b46986179f5815ad1ec")
        guid_glm = bytes.fromhex("f6ea70beeed40a48aca877c0da5f4f10")

        def alt_mat(
            name,
            shader,
            alt_offset,
            guid,
            *,
            live_offset=70,
            alt_guid=...,
            enabled=True,
            colour=(0.6239604, 0.1778884, 0.0, 1.0),
            gains=(1.0, 1.0),
            rgb_map=False,
        ):
            m = material(name, shader, live_offset, enabled=enabled, colour=colour, rgb_map=rgb_map, gains=gains)
            ps = m.params.parameters
            ps[lamps.EMISSIVE_OFFSET].guid = guid
            ps[lamps.EMISSIVE_OFFSET_ALT] = Obj(type=4, value=alt_offset, guid=guid if alt_guid is ... else alt_guid)
            ps[lamps.GLASS_EMISSION_COLOUR] = Obj(type=1, value=colour)
            ps[lamps.GLASS_EMISSION_GAINS[0]] = Obj(type=0, value=gains[0])
            ps[lamps.GLASS_EMISSION_GAINS[1]] = Obj(type=0, value=gains[1])
            if shader in lamps.GLASS_TURN_SHADERS:
                ps[lamps.GLASS_EMISSION_RGB_MAP] = Obj(type=3, value=rgb_map)
            return m

        # BMW_M5E39_03 Fenders/fenderssidemarkerl/r (m_ch2normglossalphaemissive).
        self.assertEqual(
            fh4.role(
                "Fenders",
                "fenderssidemarkerl",
                alt_mat("LBK_smoothChrome_L", "m_ch2normglossalphaemissive", 21, guid_m2),
            ),
            "indicator_left",
        )
        self.assertEqual(
            fh4.role(
                "Fenders",
                "fenderssidemarkerr",
                alt_mat("LBK_smoothChrome_R", "m_ch2normglossalphaemissive", 20, guid_m2),
            ),
            "indicator_right",
        )
        # HON_CivicTypeR_07 & CAD_XTSLimo_13 Doors/wingmirrorsidemarkerl/r.
        for shader, guid in (("m_ch2normglossalphaemissive", guid_m2), ("gls_ch1glossopacityemissive", guid_gls)):
            self.assertEqual(
                fh4.role("Doors", "wingmirrorsidemarkerl", alt_mat("turn_l", shader, 21, guid)),
                "indicator_left",
            )
            self.assertEqual(
                fh4.role("Doors", "wingmirrorsidemarkerr", alt_mat("turn_r", shader, 20, guid)),
                "indicator_right",
            )
        # BMW_850CSi_96 Fenders/glassbumperfsidemarkerl/r and TOY_2000GT_69 Platform/glassbodysidemarkerl/r.
        for kind, part_l, part_r in (
            ("Fenders", "glassbumperfsidemarkerl", "glassbumperfsidemarkerr"),
            ("Platform", "glassbodysidemarkerl", "glassbodysidemarkerr"),
        ):
            self.assertEqual(
                fh4.role(kind, part_l, alt_mat("gls_l", "glm_ch1_illuminatingglass", 21, guid_glm)),
                "indicator_left",
            )
            self.assertEqual(
                fh4.role(kind, part_r, alt_mat("gls_r", "glm_ch1_illuminatingglass", 20, guid_glm)),
                "indicator_right",
            )
        # Strict side-suffix agreement rejects swapped sides (BMW_MCoupe_02 bumperfsidemarkerlbulbs=20).
        self.assertEqual(
            fh4.role(
                "Fenders", "bumperfsidemarkerlbulbs", alt_mat("amber1", "gls_ch1glossopacityemissive", 20, guid_gls)
            ),
            "dsf_trim_art",
        )
        self.assertEqual(
            fh4.role("Fenders", "glassbumperfsidemarkerl", alt_mat("gls_l", "glm_ch1_illuminatingglass", 20, guid_glm)),
            "dsf_trim_art",
        )
        # Disabled EMISSIVE_ENABLED (BEN_ContinentalSS_17 wingmirrorl/r) and black/zero-gain emission fail closed.
        self.assertEqual(
            fh4.role(
                "Doors",
                "wingmirrorl",
                alt_mat("lbksmoothchrome", "m_ch2normglossalphaemissive", 21, guid_m2, enabled=False),
            ),
            "dsf_trim_art",
        )
        for bad in (
            {"colour": (0.0, 0.0, 0.0, 1.0)},
            {"gains": (0.0, 1.0)},
            {"gains": (1.0, 0.0)},
            {"alt_guid": b"\x00" * 16},
            {"alt_guid": None},
            {"live_offset": 13},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(
                    fh4.role(
                        "Fenders",
                        "fenderssidemarkerl",
                        alt_mat("LBK", "m_ch2normglossalphaemissive", 21, guid_m2, **bad),
                    ),
                    "dsf_trim_art",
                )
        # HON_CivicTypeR_07 BumperR alt-20/21 draws have black colour or disabled emission and fail closed.
        self.assertEqual(
            fh4.role(
                "BumperR",
                "bumperrsidemarkerl",
                alt_mat(
                    "gls_lightbulbs_custom_01", "gls_ch1glossopacityemissive", 21, guid_gls, colour=(0.0, 0.0, 0.0, 1.0)
                ),
            ),
            "dsf_trim_art",
        )
        self.assertEqual(
            fh4.role(
                "BumperR",
                "bumperrsidemarkerl",
                alt_mat("lbk_smoothchrome_custom_01", "m_ch2normglossalphaemissive", 21, guid_m2, enabled=False),
            ),
            "dsf_trim_art",
        )
        # Non-turn alt values (e.g. 13/15/69) never override Offset_Null (70).
        self.assertEqual(
            fh4.role("Fenders", "fenderssidemarkerl", alt_mat("LBK", "m_ch2normglossalphaemissive", 67, guid_m2)),
            "dsf_trim_art",
        )
        # VW_GTIVR6_98 BumperF/glassbumperfsidemarkerl on gls_ch1glossopacityemissive stays passive detail_glass_fh4.
        vw_glass = alt_mat("gls_lightbulb_L", "gls_ch1glossopacityemissive", 21, guid_gls)
        vw_glass.params.parameters[fh4.GLASS_TINT] = Obj(value=(1.0, 0.361, 0.0, 1.0))
        self.assertEqual(fh4.role("BumperF", "glassbumperfsidemarkerl", vw_glass), "detail_glass_fh4")
