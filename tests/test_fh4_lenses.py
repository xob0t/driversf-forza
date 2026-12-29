"""FH4 stock lamp materials through the DSF native optics and swatch paths."""

import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np
from PIL import Image
from tests import test_fh4_gauge_pods as pods

from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import fh4, fh4_lamps, lamp_shaders, lights
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import glass as dsf_glass
from dsfforza.convert.fh4 import materials
from dsfforza.convert.forza2dsf.vertices import glass_link


def glass(name, shader="glm_ch1bumpglass"):
    # The red RX-7 lens tint, stored as a linear float4 in the FH4 material.
    tint = Obj(value=(1.0, 0.012983032502233982, 0.0030352699104696512, 1.0))
    return Obj(name=name, params=Obj(shader_name=shader, parameters={fh4.GLASS_TINT: tint}))


def patterned_glass():
    # RSX glassRTL, gls_amber. The second colour is white.
    fields = {
        1833211687: Obj(value=(1.0, 0.3613068163394928, 0.0, 1.0)),
        4104581414: Obj(value=(1.0, 1.0, 1.0, 1.0)),
        1037986871: Obj(value=False),
        fh4_lamps.EMISSIVE_ENABLED: Obj(value=False),
    }
    return Obj(name="gls_amber", params=Obj(shader_name="gls_ch1normmaskglossch2norm", parameters=fields))


def black_emission_glass():
    mat = glass("gls_ML_CH1_Custom", "glm_ch1_illuminatingglass_ch1mask")
    mat.params.parameters.update(
        {
            200487307: Obj(value=True),
            1227912096: Obj(type=4, value=21),  # Active index isolates the scalar colour test.
            4285001346: Obj(value=False),
            2614023278: Obj(value=(0.0, 0.0, 0.0, 1.0)),
            3570293091: Obj(value=False),
        }
    )
    return mat


def variable_glass(path="turn.swatchbin", minimum=0.34666669):
    mat = black_emission_glass()
    mat.params.parameters.update(
        {
            3570293091: Obj(value=True),
            3243737750: Obj(path=path),
            4148941383: Obj(value=minimum),
            4083908582: Obj(value=(1.0, 1.0)),
        }
    )
    return mat


def planned_sheet(*materials, fmt=80, width=32, uv_format=35, offsets=None):
    dds = bytearray(132)
    dds[84:88] = b"DX10"
    dds[128] = fmt
    dds[12] = 32
    dds[16:20] = width.to_bytes(4, "little")
    sheets = fh4.Sheets({"Texture": Obj(from_path=lambda _: Obj(buffer=dds))})
    meshes = []
    for i, offset in enumerate(offsets or [0.5 / 32] * len(materials)):
        transform = ((offset, 31 / 32), (31.5 / 32, -31 / 32))
        meshes.append(
            Obj(
                material_id=i,
                name="glassRTL_a",
                levels_of_detail=2,
                render_pass=60,
                vertex_layout_id=0,
                uv_transforms=[None] * 5 if offset is None else [transform],
            )
        )
    layout = Obj(elements={"TEXCOORD0": Obj(format=uv_format)})
    model = Obj(meshes=meshes, materials=materials, vertex_layouts=[layout])
    sheets.plan([("SecondaryLights", model, 2)], {})
    return sheets


class InstrumentCovers(unittest.TestCase):
    def setUp(self):
        # Capri Dash. The clock face and both glass draws share this mesh name.
        self.dash = pods.cover("Dash")
        self.model = self.dash[1]
        self.mesh = self.model.meshes[0]
        self.mesh.name = "dashStructureBezels_a_LODS0"
        self.mat = self.model.materials[0]
        self.mat.name = "gls_clear_Radio|dashstructurebezels_a"
        self.mat.params.parameters = {
            421910975: Obj(value=(1.0, 1.0, 1.0, 1.0)),
            1087173465: Obj(value=0.25),
            3255745165: Obj(value=0.019999999552965164),
            3179414405: Obj(value=1.0),
        }

    def binding(self, *, render_pass=0x1C, tech="interior", kind="Dash", part="dashstructurebezels"):
        return fh4.driver_binding(
            kind, part, self.mat, "interior", tech, render_pass=render_pass, source=(self.model, self.mesh)
        )

    def test_clear_clock_cover_is_driver_only_and_chassis_linked(self):
        self.assertEqual(pods.read(self.dash), ["interior", "glass"])
        section, material = self.binding()
        self.assertEqual(material, "glass")
        self.assertEqual(fm.classify_cockpit(material, section)[0], fm.GLASS)
        self.assertIn("/lamp/", dsf_glass.slot_for(section, (1, 0, 1), (0, 0, 1), material)[1])
        self.assertEqual(glass_link({"front": b"wind"}, section, [(1, 0, 1)], [(0, 0, 1)], b"body"), b"body")
        self.mat.name = "unrelated_slot"
        self.assertEqual(self.binding(), (section, material))

    def test_fixed_instruments_only(self):
        for kind, part in (
            ("CenterStack", "centerstackbezels"),
            ("CenterConsole", "centerconsolestructure"),
            ("Gauges", "gaugecluster"),
            ("Dash", "gaugepod"),
        ):
            self.assertEqual(self.binding(kind=kind, part=part)[1], "glass")
        self.assertEqual(self.binding(kind="Windows", part="glasslf"), ("glassLF", "window"))
        for kind in ("Doors", "Pillar", "Floor", "PrimaryLights"):
            self.assertEqual(self.binding(kind=kind), ("interior", "interior"))
        for field, value in (
            ("skinning_elements_count", 2),
            ("morph_weights_count", 1),
            ("bone_index", -1),
            ("bone_index", 1),
        ):
            with patch.object(self.mesh, field, value):
                self.assertEqual(self.binding(), ("interior", "interior"))
        with patch.object(self.model.skeleton.bones[0], "name", "boneSteeringWheelSpindle"):
            self.assertEqual(self.binding(), ("interior", "interior"))

    def test_two_channel_bezel_needs_its_own_pass_and_clear_constants(self):
        # MGA dashStructureBezels, despite the slot name.
        self.mat.name = "plastic123"
        self.mat.params.shader_name = "gls_ch2glossopacityemissive"
        self.mat.params.parameters = {k: Obj(value=v) for k, v in fh4.CLEAR_GAUGE_GLASS_CH2.items()}
        self.assertEqual(self.binding(render_pass=0x3C)[1], "glass")
        self.assertEqual(self.binding(), ("interior", "interior"))
        del self.mat.params.parameters[4193360806]
        self.assertEqual(self.binding(render_pass=0x3C), ("interior", "interior"))

    def test_bezel_requires_the_clear_pass_and_opaque_fallback(self):
        for render_pass in (None, 0x11, 0x38, 0x3C):
            self.assertEqual(self.binding(render_pass=render_pass), ("interior", "interior"))
        for key in self.mat.params.parameters:
            with patch.dict(self.mat.params.parameters, {key: Obj(value=0)}):
                self.assertEqual(self.binding(), ("interior", "interior"))
        for tech in ("gauge_emissive", "chrome", "detail_glass_clear"):
            self.assertEqual(self.binding(tech=tech), ("interior", tech))
        self.mat.name = "gls_clear"
        self.assertEqual(pods.read(self.dash), [])
        for shader in ("int_gls_ch1glossopacityemissive", "int_gauges", "digitalgauge", "digitalgauge_clearcoat"):
            with patch.object(self.mat.params, "shader_name", shader):
                self.assertEqual(self.binding(), ("interior", "interior"))


class Reflectors(unittest.TestCase):
    def test_metal_uses_f0_on_both_backing_and_trim(self):
        for shader in materials.METAL_LIGHTING | {"lighting_flashinglights_001"}:
            with self.subTest(shader=shader):
                mat = glass("lights", shader)
                fields = mat.params.parameters
                fields[2475239088] = Obj(value=(0.5, 0.25, 0.0, 1.0))
                fields[1472405926] = Obj(value=(0.0, 0.0, 0.0, 1.0))
                if shader != "lighting_flashinglights_001":
                    fields[2560295535] = Obj(value=True)
                fields[fh4_lamps.LIGHT_MASK_ENABLED] = Obj(value=True)
                for offset, tech in ((32, "taillightst"), (70, "dsf_trim_art")):
                    fields[fh4_lamps.LIGHT_OFFSET] = Obj(type=4, value=offset)
                    if shader in fh4_lamps.LIGHTING:
                        self.assertEqual(fh4.role("SecondaryLights", "taillightl", mat), tech)
                    self.assertEqual(fh4.swatch({}, mat), (188, 137, 0))
                if shader != "lighting_flashinglights_001":
                    fields[2560295535].value = False
                    self.assertIsNone(materials.reflector_f0(shader, fields))
                    del fields[2560295535]
                    self.assertIsNone(materials.reflector_f0(shader, fields))

    def test_rtint_and_lbk_multiply_in_linear_space(self):
        for shader, expected in (
            ("lighting_ch1normlitertint", (188, 255, 0)),
            ("lbk_ch1normal_ch1illumination", (137, 188, 0)),
            ("lbk_ch1normal_ch3illumination", (99, 137, 0)),
        ):
            with self.subTest(shader=shader):
                mat = glass("lbk", shader)
                fields = mat.params.parameters = {
                    259058124: Obj(value=False),
                    237580586: Obj(value=(0.5, 1.0, 0.0, 1.0)),
                    2475239088: Obj(value=(0.5,) * 4),
                    530277512: Obj(value=(0.25,) * 4),
                    3272132913: Obj(value=(1.0, 0.0, 0.0, 1.0)),
                }
                self.assertEqual(fh4.swatch({}, mat), expected)
                for key in (237580586, materials.LBK_SCALES.get(shader)):
                    if key is not None:
                        with patch.dict(fields, {key: Obj()}):
                            self.assertIsNone(materials.reflector_f0(shader, fields))
                fields[259058124].value = True
                self.assertIsNone(materials.reflector_f0(shader, fields))
                del fields[259058124]
                self.assertIsNone(materials.reflector_f0(shader, fields))

    def test_pc_and_disc_backing_and_glass_transfer(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for family, atlas in (
                (fm.LIGHTS_FH4, fm.scene_atlas(folder, 1, 1, bytes((188, 30, 10, 255)))),
                (fm.LIGHTS_RAW, nullcontext()),
            ):
                tex = dm.Texturing(folder)
                sec = Obj(name="taillight", subsections=[Obj(material=t) for t in ("taillightst", "reflector")])
                for sub in sec.subsections:
                    tex.resolved[id(sec), id(sub)] = fm.SubMaterial(
                        sub.material, fm.TEXTURED, fm.LIGHTS, "swatch", (0, 1, 0, 1), (0, 0, 0, 0)
                    )
                settings = {"reflector": {"glassmaxopacity": 0.5}}
                with atlas, patch.object(lamp_shaders, "parse_lamp_settings", return_value=settings):
                    tex._collect_native_optics([sec])
                self.assertIn(id(sec.subsections[0]), tex.optics_backing_subs)
                self.assertIn(id(sec.subsections[1]), tex.optics_glass_subs)
                self.assertEqual({m.family for m in tex.resolved.values()}, {family})


class PassiveLampCovers(unittest.TestCase):
    @staticmethod
    def draw(mat, kind="SecondaryLights", part="taillightl", *, render_pass=0x3C, exterior=True, sheets=None):
        mesh = Obj(render_pass=render_pass)
        return materials._mesh_role(kind, part, mesh, mat, [1] if exterior else [], True, set(), sheets)[0]

    @staticmethod
    def ridge(name="gls_ridgesCH2_002"):
        mat = glass(name, "glm_ch2bumpch1mask")
        mat.params.parameters = {
            31643094: Obj(value=(0.0, 0.0, 0.0, 1.0)),
            1661209993: Obj(value=(1.0, 1.0, 1.0, 1.0)),
            3655031411: Obj(value=False),
            3570293091: Obj(value=False),
            3745540453: Obj(value=True),  # Pattern affects opacity, independently of tint.
        }
        return mat

    def test_fiesta_inner_slots_share_one_red_filter(self):
        sheet = fh4.Sheets(None)
        for name, shader in (
            ("gls_colored_pattern", "glm_ch1bumpglass"),
            ("gls_colored", "gls_ch2glossopacityemissive"),
        ):
            mat = glass(name, shader)
            for part in ("taillightl", "taillightr"):
                self.assertEqual(self.draw(mat, part=part), "detail_glass_fh4")
            sheet.uv(mat, None, 0, 3, lamp_lens=True)
            del mat.params.parameters[421910975]
            self.assertEqual(self.draw(mat), "dsf_trim_art")
        self.assertEqual(list(sheet.cells), [(255, 30, 10)])
        self.assertFalse(sheet.lens_cells)

    def test_lancer_ridges_bind_second_tint_with_pattern_enabled(self):
        sheet = fh4.Sheets(None)
        for name in ("gls_ridgesCH2_001", "gls_ridgesCH2_002"):
            mat = self.ridge(name)
            for part in ("glasslhl", "glassrhl"):
                self.assertEqual(self.draw(mat, "PrimaryLights", part), "detail_glass_fh4")
            sheet.uv(mat, None, 0, 3, lamp_lens=True)
        self.assertEqual(list(sheet.cells), [(255, 255, 255)])
        self.assertFalse(sheet.lens_cells)

    def test_ridges_require_explicit_switches_and_second_float4(self):
        for key in (3655031411, 3570293091, 1661209993):
            mat = self.ridge()
            fields = mat.params.parameters
            fields[421910975] = fields[31643094]  # Neither alternate colour can stand in.
            for value in (True, 0, None):
                fields[key].value = value
                self.assertEqual(self.draw(mat, "PrimaryLights", "glasslhl"), "dsf_trim_art")
            del fields[key]
            self.assertEqual(self.draw(mat, "PrimaryLights", "glasslhl"), "dsf_trim_art")

    def test_only_selected_exterior_lamp_assemblies(self):
        mat = glass("gls_sidemarker")
        for kind, part in (
            ("Fenders", "sidemarkerl"),
            ("Doors", "glasswingmirrorsidemakerr"),
            ("BumperR", "glassbumperrsidemakersr"),
            ("Hood", "hoodsidemarkerl"),
            ("Roof", "glassroofsidemarkerl"),
            ("Trunk", "glasstrunksidemarkers"),
            ("BumperF", "foglightl"),
        ):
            self.assertEqual(self.draw(mat, kind, part), "detail_glass_fh4")
        for kind, part in (
            ("Fenders", "fenders"),
            ("Windows", "glasslf"),
            ("SecondaryLights", "damage"),  # VUH_05_17 damage_taillightR_a_LODS0|taillightR_a_LODS0
            ("PrimaryLights", "damageheadlightl"),
        ):
            self.assertEqual(self.draw(mat, kind, part), "dsf_trim_art")
        for render_pass in (0x1C, 0x38):
            self.assertEqual(self.draw(mat, render_pass=render_pass), "dsf_trim_art")
        self.assertEqual(self.draw(mat, exterior=False), "dsf_trim_art")

    def test_other_shaders_and_controllers_stay_on_their_routes(self):
        for shader in ("gls_ch1_alphatest", "gls_ch1glossopacityemissive", "lighting_gls_rainlightch1"):
            self.assertEqual(self.draw(glass("gls_colored", shader)), "dsf_trim_art")
        for key in (fh4_lamps.EMISSIVE_OFFSET, fh4_lamps.EMISSIVE_OFFSET_ALT, fh4_lamps.LIGHT_OFFSET):
            mat = glass("gls_colored")
            mat.params.parameters[key] = Obj(type=4, value=72)
            self.assertEqual(self.draw(mat), "dsf_trim_art")
        for slot, expected in (
            ("reverse", "reverse_light"),
            ("brakelights", "tail_light"),
            ("gls_ridgesch1_003", "glass"),
            ("gls_window", "window"),
            ("gls_clear", None),
        ):
            self.assertEqual(self.draw(glass(slot)), expected)
        active = black_emission_glass()
        fields = active.params.parameters
        fields[1227912096].value = 1
        fields[2614023278].value = (1.0, 1.0, 1.0, 1.0)
        for key in fh4_lamps.GLASS_EMISSION_GAINS:
            fields[key] = Obj(value=1.0)
        self.assertEqual(self.draw(active, part="glassrtl"), "detail_glass_fh4_reverse_light")

    def test_passive_emissive_glass_inner_and_sidemarker_covers(self):
        # gls_ch1glossopacityemissive and ILLUMINATING_GLASS with proven zero emission
        # and constant transmission route to detail_glass_fh4 on inner light-group parts
        # and dedicated exterior side-marker assemblies.
        dds = bytearray(132)
        dds[84:88] = b"DX10"
        dds[128] = 80  # DXGI_FORMAT_BC4_UNORM
        dds[12] = dds[16] = 32
        sheets = fh4.Sheets({"Texture": Obj(from_path=lambda _: Obj(buffer=dds))})

        for shader in (*fh4_lamps.ILLUMINATING_GLASS, "gls_ch1glossopacityemissive"):
            with self.subTest(shader=shader):
                mat = glass("gls_lightbulb", shader)
                mat.params.parameters.update(
                    {
                        fh4_lamps.EMISSIVE_OFFSET: Obj(type=4, value=70),
                        fh4_lamps.EMISSIVE_ENABLED: Obj(value=True),
                        fh4_lamps.GLASS_EMISSION_RGB_MAP: Obj(value=False),
                        fh4_lamps.GLASS_EMISSION_COLOUR: Obj(value=(1.0, 0.5, 0.0, 1.0)),
                        fh4.LENS_MASK_ENABLED: Obj(value=False),
                    }
                )
                for kind, part in (
                    ("SecondaryLights", "taillightlbulbs"),
                    ("PrimaryLights", "headlightr"),
                    ("BumperF", "glassbumperfsidemarkerl"),
                    ("Fenders", "fenderssidemarkerr"),
                    ("Platform", "glassbodysidemarkerl"),
                ):
                    self.assertEqual(self.draw(mat, kind, part, sheets=sheets), "detail_glass_fh4")
                sheets.uv(mat, None, 0, 3, lamp_lens=True)
                self.assertFalse(sheets.lens_cells)

                # Offset_MarkerLight (72) and active non-70 controllers fail closed.
                mat.params.parameters[fh4_lamps.EMISSIVE_OFFSET].value = 72
                self.assertEqual(self.draw(mat, "SecondaryLights", "taillightl", sheets=sheets), "dsf_trim_art")
                mat.params.parameters[fh4_lamps.EMISSIVE_OFFSET].value = 13
                self.assertEqual(self.draw(mat, "SecondaryLights", "taillightl", sheets=sheets), "dsf_trim_art")
                # Explicit disable or black scalar emission proves zero emission even at live offset.
                mat.params.parameters[fh4_lamps.EMISSIVE_ENABLED].value = False
                self.assertEqual(self.draw(mat, "SecondaryLights", "taillightl", sheets=sheets), "detail_glass_fh4")
                mat.params.parameters[fh4_lamps.EMISSIVE_ENABLED].value = True
                mat.params.parameters[fh4_lamps.GLASS_EMISSION_COLOUR].value = (0.0, 0.0, 0.0, 1.0)
                self.assertEqual(self.draw(mat, "SecondaryLights", "taillightl", sheets=sheets), "detail_glass_fh4")

                # Constant BC4 mask (LENS_MIN == 1.0) qualifies only for ILLUMINATING_GLASS;
                # gls_ch1glossopacityemissive keeps masked_lens()=True so it stays unmasked-only.
                mat.params.parameters[fh4.LENS_MASK_ENABLED].value = True
                mat.params.parameters[fh4.LENS_MASK] = Obj(path="mask.swatchbin")
                mat.params.parameters[fh4.LENS_MIN] = Obj(value=1.0)
                expected_bc4 = "dsf_trim_art" if shader == "gls_ch1glossopacityemissive" else "detail_glass_fh4"
                self.assertEqual(self.draw(mat, "SecondaryLights", "taillightl", sheets=sheets), expected_bc4)
                # Variable transmission (< 1.0) stays off this solid-swatch path.
                mat.params.parameters[fh4.LENS_MIN].value = 0.5
                self.assertEqual(self.draw(mat, "SecondaryLights", "taillightl", sheets=sheets), "dsf_trim_art")

        self.assertEqual(list(sheets.cells), [(255, 30, 10)])

    def test_radiosity_bumpglass_and_ridged_ch1mask_covers(self):
        sheet = fh4.Sheets(None)
        for shader in ("rad_gls_ch2bumpglass", "rad_glm_ch1bumpglass"):
            mat = glass("gls_colored", shader)
            self.assertEqual(self.draw(mat, "PrimaryLights", "headlightl"), "detail_glass_fh4")
            self.assertEqual(self.draw(mat, "SecondaryLights", "taillightr"), "detail_glass_fh4")
            self.assertEqual(self.draw(mat, "Fenders", "fenders"), "dsf_trim_art")
            sheet.uv(mat, None, 0, 3, lamp_lens=True)

        # rad_glm_ch2bump_ch1mask binds RIDGED_TINT at CB0[0][1].rgb and RIDGED_TINT_SELECTOR
        # at CB0[0][16].x without a LENS_MASK_ENABLED parameter (AUD_R8Plus_13, POR_356CEmory_64).
        rad_ridged = glass("reflector_002", "rad_glm_ch2bump_ch1mask")
        rad_ridged.params.parameters = {
            31643094: Obj(value=(0.0, 0.0, 0.0, 1.0)),
            1661209993: Obj(value=(1.0, 0.3613068163394928, 0.0, 1.0)),
            3655031411: Obj(value=False),
            3745540453: Obj(value=True),
        }
        self.assertEqual(self.draw(rad_ridged, "SecondaryLights", "taillightl"), "detail_glass_fh4")
        self.assertEqual(self.draw(rad_ridged, "PrimaryLights", "glasslhl"), "detail_glass_fh4")
        sheet.uv(rad_ridged, None, 0, 3, lamp_lens=True)
        self.assertEqual(list(sheet.cells), [(255, 30, 10), (255, 162, 0)])
        self.assertFalse(sheet.lens_cells)

        rad_ridged.params.parameters[3655031411].value = True
        self.assertEqual(self.draw(rad_ridged, "SecondaryLights", "taillightl"), "dsf_trim_art")
        del rad_ridged.params.parameters[3655031411]
        self.assertEqual(self.draw(rad_ridged, "SecondaryLights", "taillightl"), "dsf_trim_art")

    def test_opaque_scalar_opacity_keeps_all_seven_shaders_out_of_glass(self):
        # DXBC multiplies transmission by (1 - opacity); opacity >= 1.0 leaves
        # zero clean transmission and must stay on opaque dsf_trim_art.
        def build_mat(shader):
            if shader == "rad_glm_ch2bump_ch1mask":
                m = glass("reflector_002", shader)
                m.params.parameters = {
                    31643094: Obj(value=(0.0, 0.0, 0.0, 1.0)),
                    1661209993: Obj(value=(1.0, 0.3613068163394928, 0.0, 1.0)),
                    3655031411: Obj(value=False),
                    3745540453: Obj(value=True),
                }
                return m, materials.RIDGED_OPACITY
            m = glass("gls_colored", shader)
            if shader in materials.PASSIVE_EMISSIVE_GLASS:
                m.params.parameters.update(
                    {
                        fh4_lamps.EMISSIVE_OFFSET: Obj(type=4, value=70),
                        fh4_lamps.EMISSIVE_ENABLED: Obj(value=True),
                        fh4_lamps.GLASS_EMISSION_RGB_MAP: Obj(value=False),
                        fh4_lamps.GLASS_EMISSION_COLOUR: Obj(value=(1.0, 0.5, 0.0, 1.0)),
                        fh4.LENS_MASK_ENABLED: Obj(value=False),
                    }
                )
            return m, materials.GLASS_OPACITY

        for shader in (
            "gls_ch1glossopacityemissive",
            "glm_ch1_illuminatingglass",
            "glm_ch1_illuminatingglass_ch1mask",
            "glm_ch2_illuminatingglass_ch1mask",
            "rad_gls_ch2bumpglass",
            "rad_glm_ch1bumpglass",
            "rad_glm_ch2bump_ch1mask",
        ):
            with self.subTest(shader=shader):
                mat, opac_key = build_mat(shader)
                mat.params.parameters[opac_key] = Obj(value=0.9)
                self.assertEqual(self.draw(mat, "SecondaryLights", "taillightl"), "detail_glass_fh4")
                for opaque in (1.0, 1.25, float("nan"), None, True):
                    mat.params.parameters[opac_key] = Obj(value=opaque)
                    self.assertEqual(self.draw(mat, "SecondaryLights", "taillightl"), "dsf_trim_art")
                mat.params.parameters[opac_key] = Obj()
                self.assertEqual(self.draw(mat, "SecondaryLights", "taillightl"), "dsf_trim_art")


class LampLenses(unittest.TestCase):
    def test_light_cell_clips_linear_colour_before_srgb_power(self):
        from dsfforza.convert.fh4.sheets import _lamp_image
        from dsfforza.convert.fh4_dials import GaugeWindow

        window = GaugeWindow((1, 1), (0, 0), (1, 1))
        colour = (Image.new("RGB", (1, 1), "white"), (1, 1), (-0.1, 0.5, 1.1), None)
        with np.errstate(invalid="raise"):
            cell = _lamp_image(window, (0, 0, 0), [], colour, [])
        self.assertEqual(cell.getpixel((0, 0)), (0, 188, 255, 255))

    def test_light_cell_keeps_transmission_independent_of_emission(self):
        from dsfforza.convert.fh4.sheets import _emission_maps, _lamp_image
        from dsfforza.convert.fh4_dials import GaugeWindow

        window = GaugeWindow((2, 1), (-2, 0), (4, 1))
        lite = Image.fromarray(np.array([[128, 255]], dtype=np.uint8))
        mask = Image.fromarray(np.array([[128, 0]], dtype=np.uint8))
        tint = (mask, (1, 1), (1.0, 0.0, 0.0), 0.25)
        cell = _lamp_image(window, (0, 0, 0), [(lite, (1, 1), 0), (mask, (1, 1), 0)], tint, [])
        self.assertEqual(np.asarray(cell)[0, :, 3].tolist(), [64, 0, 64, 0])
        self.assertEqual(np.asarray(cell)[0, :, 0].tolist(), [188, 137, 188, 137])
        self.assertEqual(cell.getchannel("B").getextrema(), (0, 0))
        self.assertEqual(
            list(_emission_maps("glm_ch2_illuminatingglass_ch1mask", {3589082118: Obj(value=True)})),
            [(1156339763, 763429556, 1), (3714532035, 2949269687, 0)],
        )
        self.assertEqual(
            list(
                _emission_maps(
                    "lighting_ch1normlite_ch1mask",
                    {2088924629: Obj(value=True), fh4_lamps.LIGHT_MASK_ENABLED: Obj(value=True)},
                )
            ),
            [(2408123936, 694459652, 0), (70589296, 734603102, 0)],
        )

    def test_ch2_maps_project_through_the_same_triangles_as_ch1(self):
        from dsfforza.convert.fh4.sheets import _project_ch2
        from dsfforza.convert.fh4_dials import GaugeWindow

        window = GaugeWindow((2, 2), (0, 0), (2, 2))
        uv = np.array([[0, 0], [0, 1], [1, 1], [1, 0]], dtype=float)
        model = Obj(uvs=[uv, 1 - uv])
        lite = Image.fromarray(np.array([[0, 255], [64, 128]], dtype=np.uint8))
        decoded = np.zeros((4, 3)), None, 0, np.array([0, 1, 2, 0, 2, 3])
        with patch("dsfforza.convert.fh4.mesh.decode", return_value=decoded):
            values = _project_ch2(window, [(model, Obj())], lite, (1, 1))
        np.testing.assert_allclose(values, np.array([[128, 64], [255, 0]]) / 255)

    def test_black_emission_precedes_slot_names_but_not_emitters(self):
        mat = black_emission_glass()
        self.assertEqual(fh4.role("SecondaryLights", "lensrtl", mat), "detail_glass_fh4")
        self.assertEqual(fh4.role("PrimaryLights", "glasslhl", mat), "detail_glass_fh4")
        self.assertEqual(fh4.role("SecondaryLights", "taillightrbulbs", mat), "dsf_trim_art")
        self.assertEqual(fh4.role("Platform", "lensrtl", mat), "dsf_trim_art")
        sheet = fh4.Sheets(None)
        sheet.uv(mat, None, 0, 3, lamp_lens=True)
        self.assertEqual(list(sheet.cells), [(255, 30, 10)])
        for name, expected in (
            ("gls_clear", "detail_glass_fh4"),
            ("reverse", "reverse_light"),
            ("gls_patternch1_003", "detail_glass_fh4"),
        ):
            mat.name = name
            self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat), expected)

    def test_black_emission_requires_explicit_scalar_colour_and_switches(self):
        for key in (4285001346, 2614023278, 3570293091, fh4.GLASS_TINT):
            with self.subTest(key=key):
                mat = black_emission_glass()
                del mat.params.parameters[key]
                self.assertEqual(fh4.role("PrimaryLights", "glassrhl", mat), "dsf_trim_art")
        for key, value in (
            (4285001346, True),
            (2614023278, (0.6239604, 0.1778884, 0.0, 1.0)),  # Ascari turn cover at the same index
            (2614023278, (0.0, 0.0, 1e-8, 1.0)),
        ):
            with self.subTest(key=key, value=value):
                mat = black_emission_glass()
                mat.params.parameters[key].value = value
                self.assertEqual(fh4.role("PrimaryLights", "glassrhl", mat), "dsf_trim_art")

    def test_independent_zero_terms_and_marker_guard(self):
        mat = black_emission_glass()
        fields = mat.params.parameters
        fields[2614023278].value = (1.0,) * 4
        fields[4285001346].value = True
        for key, value in ((200487307, False), (1866843633, 0.0), (325377669, -1.0)):
            with self.subTest(key=key), patch.dict(fields, {key: Obj(value=value)}):
                self.assertTrue(fh4.zero_emission_cover("SecondaryLights", "glassctl", mat))
        self.assertFalse(fh4.zero_emission_cover("SecondaryLights", "glassctl", mat))
        fields[1227912096].value = 72
        fields[200487307].value = False
        self.assertFalse(fh4.zero_emission_cover("SecondaryLights", "glassctl", mat))

    def test_null_cover_respects_same_guid_turn_and_transmission(self):
        mat = variable_glass()
        mat.name = "gls_clear"
        fields = mat.params.parameters
        fields[2614023278].value = (1.0,) * 4
        fields[1227912096] = Obj(type=4, value=70, guid=bytes(16))
        for turn in (20, 21):
            fields[2019041490] = Obj(type=4, value=turn, guid=bytes(16))
            self.assertFalse(fh4.zero_emission_cover("SecondaryLights", "glassctl", mat))
        fields[2019041490].guid = b"x" * 16
        self.assertIsNone(fh4.role("SecondaryLights", "glassctl", mat))
        self.assertEqual(fh4.role("SecondaryLights", "glassctl", mat, sheets=planned_sheet(mat)), "detail_glass_fh4")
        self.assertIsNone(fh4.role("SecondaryLights", "glassctl", mat, sheets=planned_sheet(mat, width=512)))
        fields[3570293091].value = False
        self.assertEqual(fh4.role("SecondaryLights", "glassctl", mat), "detail_glass_fh4")
        del fields[fh4.GLASS_TINT]
        self.assertIsNone(fh4.role("SecondaryLights", "glassctl", mat))

    def test_null_inset_cannot_displace_a_periodic_filter(self):
        periodic, inset = variable_glass(), variable_glass("new")
        inset.params.parameters[1227912096].value = 70
        inset.params.parameters[2614023278].value = (1.0,) * 4
        sheet = planned_sheet(periodic, inset, offsets=[0, 0.5 / 32])
        self.assertEqual(sheet.wrapped_lenses, {fh4.lens_key(periodic.params.parameters)})
        self.assertEqual(sheet.variable_lenses, sheet.wrapped_lenses)

    def test_named_variable_covers_validate_every_draw_sharing_a_filter(self):
        for name in ("gls_patternch1_003", "clear_glass"):
            with self.subTest(name=name):
                named, inset = variable_glass(), variable_glass()
                named.name = name
                solo = planned_sheet(named)
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", named, sheets=solo), "detail_glass_fh4")
                shared = planned_sheet(inset, named, offsets=[0.5 / 32, -1.0])
                self.assertFalse(shared.variable_lenses)
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", named, sheets=shared), fh4.ROLES[name])
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", inset, sheets=shared), "dsf_trim_art")

    def test_named_masks_preserve_trim_filters_when_the_strip_cannot_fit_both(self):
        named = variable_glass("named")
        named.name = "gls_windsheild"
        trim = [variable_glass(path) for path in ("a", "b", "c")]
        for mat in [named, *trim]:
            mat.params.parameters[1227912096].value = 70
            mat.params.parameters[2614023278].value = (1.0,) * 4
        # Diablo GTR has periodic trim and an inset window slot. The Tiger
        # already uses the entire strip for inset trim.
        for offset in (0, 0.5 / 32):
            with self.subTest(offset=offset):
                sheet = planned_sheet(named, *trim, offsets=[0.5 / 32, offset, offset, offset])
                self.assertEqual(sheet.variable_lenses, {fh4.lens_key(mat.params.parameters) for mat in trim})
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", named, sheets=sheet), "window")

    def test_backfacing_and_emitter_draws_do_not_participate_in_mask_planning(self):
        back = black_emission_glass()
        back.name = "backfacingGeo|inside"
        self.assertIsNone(fh4.role("SecondaryLights", "glassrtl", back))
        for name, expected in (("backfacingGeo", None), ("reverse", "reverse_light")):
            with self.subTest(name=name):
                ignored, inset = variable_glass(), variable_glass()
                ignored.name = name
                self.assertFalse(planned_sheet(ignored).variable_lenses)
                shared = planned_sheet(inset, ignored, offsets=[0.5 / 32, -1.0])
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", inset, sheets=shared), "detail_glass_fh4")
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", ignored, sheets=shared), expected)

    def test_unplanned_black_emission_mask_must_be_constant(self):
        mat = black_emission_glass()
        fields = mat.params.parameters
        fields[3570293091].value = True
        fields[3243737750] = Obj(path="glass.swatchbin")
        dds = bytearray(132)
        dds[12] = dds[16] = 32
        dds[84:88] = b"DX10"
        dds[128] = 80  # DXGI_FORMAT_BC4_UNORM
        sheets = fh4.Sheets({"Texture": Obj(from_path=lambda _: Obj(buffer=dds))})

        def role():
            return fh4.role("SecondaryLights", "glassrtl", mat, sheets=sheets)

        self.assertEqual(role(), "dsf_trim_art")
        fields[4148941383] = Obj(value=0.34666669)  # Karmann Ghia, variable transmission
        self.assertEqual(role(), "dsf_trim_art")
        fields[4148941383].value = 1.0
        self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat), "dsf_trim_art")
        self.assertEqual(role(), "detail_glass_fh4")
        with patch.object(sheets.ns["Texture"], "from_path", side_effect=KeyError):
            self.assertEqual(role(), "dsf_trim_art")
        dds[128] = 95  # BC6H_UF16 can exceed one
        self.assertEqual(role(), "dsf_trim_art")
        del fields[3243737750]
        self.assertEqual(role(), "dsf_trim_art")

    def test_variable_plateau_and_importer_v_flip(self):
        mat = variable_glass()
        sheet = planned_sheet(mat)
        self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat, sheets=sheet), "detail_glass_fh4")
        points = [(0, 2, 0), (0, 2, 1), (1, 2, 0)]
        lo, hi = 0.5 / 32, 31.5 / 32
        model = Obj(
            process_mesh=lambda _: (None, [(0, 1, 2)], points, points, 0, None), uvs=[[(lo, hi), (hi, lo), (lo, lo)]]
        )
        src = Image.new("L", (32, 32))
        src.putpixel((31, 31), 255)
        with patch.object(sheet, "texture", return_value=src):
            _, verts, _, _ = fh4.mesh_data(model, Obj(name="glassrtl"), mat, "glassrtl", 0, sheet, lamp_lens=True)
        self.assertEqual(len(sheet.lens_cells), 1)
        image = sheet.images[1280, 1536]
        self.assertEqual(image.getpixel((0, 0)), (159, 14, 3, 255))
        self.assertEqual(image.getpixel((31, 31)), (255, 30, 10, 255))
        self.assertEqual(verts[0].uv0, (1280.5 / 2048, 1536.5 / 2048))
        self.assertEqual(verts[1].uv0, (1311.5 / 2048, 1567.5 / 2048))

    def test_variable_mask_rejects_unknown_bindings_and_emission(self):
        mat = variable_glass()
        for sheet in (planned_sheet(mat, fmt=99), planned_sheet(mat, width=512), planned_sheet(mat, width=0)):
            self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat, sheets=sheet), "dsf_trim_art")
        for key, value in ((4083908582, (0.0, 0.0)), (4285001346, True), (2614023278, (1.0, 0.0, 0.0, 1.0))):
            other = variable_glass()
            other.params.parameters[key].value = value
            sheet = planned_sheet(mat, other)
            self.assertEqual(fh4.role("SecondaryLights", "glassrtl", other, sheets=sheet), "dsf_trim_art")

    def test_variable_mask_needs_the_whole_filter_footprint_on_every_draw(self):
        mat = variable_glass()
        self.assertFalse(planned_sheet(mat, uv_format=37).variable_lenses)
        for offset in (None, -1.0, 1.1):
            sheet = planned_sheet(mat, mat, offsets=[0.5 / 32, offset])
            self.assertFalse(sheet.variable_lenses)
        self.assertFalse(planned_sheet(mat, width=256, offsets=[0.0]).variable_lenses)

    def test_periodic_mask_preserves_interpolation_and_wraps_both_axes(self):
        mat = variable_glass(minimum=0.0)
        sheet = planned_sheet(mat, offsets=[-0.01])
        self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat, sheets=sheet), "detail_glass_fh4")
        points = [(0, 2, 0), (0, 2, 1), (1, 2, 0)]
        uvs = [(-0.01, 1.0), (0.0, 1.0), (0.75, 0.25)]
        model = Obj(process_mesh=lambda _: (None, [(0, 1, 2)], points, points, 0, None), uvs=[uvs])
        src = Image.new("L", (32, 32))
        src.putpixel((31, 31), 255)
        with patch.object(sheet, "texture", return_value=src):
            _, verts, idx, _ = fh4.mesh_data(model, Obj(name="glassrtl"), mat, "glassrtl", 0, sheet, lamp_lens=True)
        np.testing.assert_array_equal(idx, [0, 1, 2])
        image = sheet.images[1280, 1536]
        self.assertEqual(image.size, (96, 96))
        # At (0, 0) a quarter of the footprint comes from the far corner.
        red = np.asarray(image)[:, :, 0]
        self.assertEqual(red[31:33, 31:33].mean(), 255 / 4)
        self.assertEqual(red[63:65, 63:65].mean(), 255 / 4)
        pixels = np.array([v.uv0 for v in verts]) * 2048 - (1280, 1536)
        np.testing.assert_allclose(pixels, [(31.68, 32), (32, 32), (56, 56)])

    def test_periodic_filters_do_not_displace_inset_cells(self):
        inset = variable_glass()
        first, second, third, fourth = [variable_glass(path) for path in ("a", "b", "c", "d")]
        for pair, offsets in (((first, inset), [0, 0.5 / 32]), ((inset, first), [0.5 / 32, 0])):
            sheet = planned_sheet(*pair, offsets=offsets)
            self.assertFalse(sheet.wrapped_lenses)
            self.assertEqual(sheet.variable_lenses, {fh4.lens_key(inset.params.parameters)})
        inset.params.shader_name = "gls_ch1glossopacityemissive"
        self.assertFalse(planned_sheet(first, inset, offsets=[0, 0]).wrapped_lenses)
        self.assertEqual(len(planned_sheet(first, second, third, offsets=[0] * 3).wrapped_lenses), 3)
        self.assertFalse(planned_sheet(first, second, third, fourth, offsets=[0] * 4).variable_lenses)

    def test_capacity_counts_unique_bindings_and_preserves_existing_masks(self):
        first = variable_glass()
        duplicate = variable_glass("TURN.swatchbin")
        second = variable_glass(minimum=0.5)
        third = variable_glass()
        third.params.parameters[fh4.GLASS_TINT].value = (1.0, 1.0, 1.0, 1.0)
        existing = variable_glass("old.swatchbin")
        existing.params.shader_name = "gls_ch1glossopacityemissive"
        sheets = planned_sheet(first, duplicate, second, third)
        self.assertEqual(len(sheets.variable_lenses), 3)
        for order in ((existing, first, second, third), (third, second, first, existing)):
            sheets = planned_sheet(*order)
            self.assertFalse(sheets.variable_lenses)
            self.assertEqual(fh4.role("SecondaryLights", "glassrtl", first, sheets=sheets), "dsf_trim_art")
            self.assertEqual(fh4.role("SecondaryLights", "glassrtl", existing, sheets=sheets), "detail_glass_fh4")

    def test_passive_pattern_uses_first_colour_on_lamp_covers_only(self):
        mat = patterned_glass()
        self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat), "detail_glass_fh4")
        mat.name = "unlabelled"
        self.assertEqual(fh4.role("PrimaryLights", "lenslhl", mat), "detail_glass_fh4")
        # R4b: passive patterned sidemarker glass covers (BMW_M5E39_03, MCL_720S_18, etc.).
        for kind, part in (
            ("Fenders", "glassfenderssidemarkerl"),
            ("BumperF", "glassbumperfsidemarkerl"),
            ("BumperR", "glassbumperrsidemarkerl"),
            ("Platform", "glassbodysidemarkerl"),
        ):
            self.assertEqual(fh4.role(kind, part, mat), "detail_glass_fh4")
        self.assertEqual(fh4.role("PrimaryLights", "headlightlbulbs", mat), "dsf_trim_art")
        self.assertEqual(fh4.role("Platform", "glassrtl", mat), "dsf_trim_art")
        # Masked or emitting patterned sidemarker covers stay excluded.
        masked = patterned_glass()
        masked.params.parameters[1037986871].value = True
        self.assertEqual(fh4.role("Fenders", "glassfenderssidemarkerl", masked), "dsf_trim_art")
        emitting = patterned_glass()
        emitting.params.parameters[fh4_lamps.EMISSIVE_ENABLED].value = True
        self.assertEqual(fh4.role("Fenders", "glassfenderssidemarkerl", emitting), "dsf_trim_art")
        sheet = fh4.Sheets(None)
        sheet.uv(mat, None, 0, 3, lamp_lens=True)
        self.assertEqual(list(sheet.cells), [(255, 162, 0)])
        mat.name = "reverse"
        self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat), "reverse_light")
        mat.name = "gls_patternch1_003"
        self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat), "glass")
        mat.name = "gls_ridgesch1_003"
        self.assertEqual(fh4.role("Platform", "glassbodysidemarkerl", mat), "glass")

    def test_pattern_requires_both_switches_off_and_a_tint(self):
        for key in (1037986871, fh4_lamps.EMISSIVE_ENABLED, 1833211687):
            with self.subTest(key=key):
                mat = patterned_glass()
                if key != 1833211687:
                    mat.params.parameters[key].value = True
                    self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat), "dsf_trim_art")
                del mat.params.parameters[key]
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat), "dsf_trim_art")
        ascari = glass("gls_colored_turn_00", "glm_ch1_illuminatingglass_ch1mask")
        ascari.params.parameters[fh4_lamps.EMISSIVE_ENABLED] = Obj(value=True)
        self.assertEqual(fh4.role("PrimaryLights", "glassrhl", ascari), "dsf_trim_art")

    def test_only_lamp_glass_with_a_bound_tint(self):
        for shader in fh4.LENS_SHADERS:
            with self.subTest(shader=shader):
                mat = glass("gls_clear", shader)
                self.assertEqual(fh4.role("primary_lights", "glasslhl", mat), "detail_glass_fh4")
                self.assertEqual(fh4.role("SecondaryLights", "lensrtl", mat), "detail_glass_fh4")
                self.assertEqual(fh4.role("BumperR", "glassbumperrsidemarkerr", mat), "detail_glass_fh4")
                self.assertEqual(fh4.role("Doors", "glasswingmirrorsidemarkerl", mat), "detail_glass_fh4")
                self.assertIsNone(fh4.role("Platform", "glassf", mat))
                self.assertIsNone(fh4.role("PrimaryLights", "headlightlbulbs", mat))
                mat.params.parameters.clear()
                self.assertIsNone(fh4.role("PrimaryLights", "glasslhl", mat))
        # Masked sidemarkers and black-emission sidemarkers stay out of Sheets.plan
        # so they never displace PrimaryLights/SecondaryLights wrapped filters.
        masked = glass("gls_clear", "gls_ch1glossopacityemissive")
        masked.params.parameters[fh4.LENS_MASK_ENABLED] = Obj(value=True)
        self.assertIsNone(fh4.role("BumperR", "glassbumperrsidemarkerr", masked))
        self.assertEqual(fh4.role("BumperF", "glassbumperfsidemarkerl", black_emission_glass()), "dsf_trim_art")

    def test_black_emission_covers_all_three_illuminating_glass_shaders(self):
        for shader in (
            "glm_ch1_illuminatingglass",
            "glm_ch1_illuminatingglass_ch1mask",
            "glm_ch2_illuminatingglass_ch1mask",
        ):
            with self.subTest(shader=shader):
                mat = black_emission_glass()
                mat.params.shader_name = shader
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat), "detail_glass_fh4")
                mat.params.parameters[2614023278].value = (0.5, 0.0, 0.0, 1.0)
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat), "dsf_trim_art")

    def test_existing_lamp_functions_win(self):
        self.assertEqual(fh4.role("SecondaryLights", "glassrtl", glass("reverse")), "reverse_light")
        self.assertEqual(fh4.role("PrimaryLights", "glasslhl", glass("gls_sealedbeam_014")), "oldhead")
        lego = glass("gls_clear", "gls_ch1glossopacityemissive_lego")
        self.assertEqual(fh4.role("PrimaryLights", "glasslhl", lego), "oldhead")
        emitting = glass("gls_red", "glm_ch1_illuminatingglass")
        self.assertEqual(fh4.role("SecondaryLights", "glassrtl", emitting), "dsf_trim_art")

    def test_native_lens_uses_tint_once_and_never_emits(self):
        mat = glass("red_glass", "int_gls_ch1glossopacityemissive")
        tech = fh4.role("SecondaryLights", "glassltl", mat)
        self.assertEqual(lights.TECHNIQUE_FUNCTION[tech], (lights.LENS, None))
        sheet = fh4.Sheets(None)
        points = [(0, 2, 0), (0, 2, 1), (1, 2, 0)]
        model = Obj(process_mesh=lambda _: (None, [(0, 1, 2)], points, points, 0, None))
        _, verts, indices, _ = fh4.mesh_data(model, Obj(name="glassltl"), mat, "glassltl", 0, sheet, lamp_lens=True)
        sections = {}
        fh4.add(sections, "taillight", 1, tech, verts, indices)
        sec = sections["taillight"]
        sub = sec.subsections[0]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(fh4, "SIZE", 128),
            patch.object(fh4.sheets, "SIZE", fh4.SIZE),
        ):
            sheet.finish()
            tex = dm.Texturing(Path(tmp))
            tex.resolved[id(sec), id(sub)] = fm.resolve(sec, sub)
            tex._collect_native_optics([sec])
            spec = tex.optics_mul_specs[tex.optics_mul_map[id(sub)]]
            self.assertEqual(spec.scale, (1, 1, 1))
            self.assertEqual(spec.bias, (0, 0, 0))
            m = tex.resolved[id(sec), id(sub)]
            self.assertEqual((m.family, m.kind), (fm.LIGHTS_FH4, "swatch"))
            with fm.scene_atlas(Path(tmp), fh4.SIZE, fh4.SIZE, sheet.raw):
                tex.atlases = fm.AtlasCache(Path(tmp))
                tex._finish_layout_swatches([(sub, m)], None, pack=False)
            self.assertEqual(tex.material(sec, sub), dm.OPTICS_MUL_PREFIX + "0")
            _, key = tex.sub_uv_fn(sec, sub)(0, np.zeros((3, 2)))
            self.assertEqual(tex.solid_colours[key], (255, 30, 10, 255))
            # Xbox Lights swatches still use the Xenos transfer.
            m.family = fm.LIGHTS_RAW
            rgb = tuple(lamp_shaders.PWL_TO_SRGB_LUT[[255, 30, 10]])
            self.assertEqual(tex._convert_texel(m.family, *m.colour), (*rgb, 255))

    def test_mask_linear_red_and_minimum_before_srgb(self):
        # The two extreme values of the RX-7 tail mask. The other channels
        # differ so an accidental luminance conversion cannot pass.
        src = Image.new("RGBA", (2, 1))
        src.putdata([(0, 255, 0, 0), (220, 0, 0, 255)])
        out = fh4.lens_filter(src, (0.12743768,) * 3, 0.25)
        self.assertEqual(out.getpixel((0, 0)), (50, 50, 50, 255))
        self.assertEqual(out.getpixel((1, 0)), (93, 93, 93, 255))
        src.info["gamma"] = 1 / 2.2  # Pillow flag for BC7_UNORM_SRGB
        out = fh4.lens_filter(src, (1, 1, 1), 0)
        self.assertEqual(out.getpixel((1, 0)), (220, 220, 220, 255))
        tex = dm.Texturing(Path("test"))
        pixels = np.asarray(out)
        np.testing.assert_array_equal(tex._convert_texels_batch(fm.LIGHTS_FH4, pixels), pixels)

    def test_mask_tiles_and_separates_material_parameters(self):
        mat = glass("clear_glass", "gls_ch1glossopacityemissive")
        p = mat.params.parameters
        p[fh4.LENS_MASK_ENABLED] = Obj(value=True)
        p[fh4.LENS_MASK] = Obj(path="glass.swatchbin")
        p[fh4.LENS_MIN] = Obj(value=0.25)
        p[fh4.LENS_TILING] = Obj(value=(2, 1))
        sheet = fh4.Sheets(None)
        points = [(0, 2, 0), (0, 2, 1), (1, 2, 0)]
        model = Obj(process_mesh=lambda _: (None, [(0, 1, 2)], points, points, 0, None), uvs=[[(0, 0), (0, 1), (1, 0)]])
        with patch.object(sheet, "texture", return_value=Image.new("L", (32, 32))) as read:
            _, _, idx, _ = fh4.mesh_data(model, Obj(name="glassrtl"), mat, "glassrtl", 0, sheet, lamp_lens=True)
            self.assertGreater(len(idx), 3)
            coords = np.array([[0, 0], [1, 1]])
            first = sheet.lens_uv(p, coords)
            read.assert_called_once()
            p[fh4.LENS_MIN].value = 0.5
            second = sheet.lens_uv(p, coords)
            self.assertLess(first[-1][0], second[0][0])
            self.assertEqual(len(sheet.images), 2)
            p[fh4.LENS_MASK_ENABLED].value = False
            self.assertFalse(fh4.masked_lens(mat))
