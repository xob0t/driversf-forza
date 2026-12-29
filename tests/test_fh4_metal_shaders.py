"""Offline unit tests for FH4 exterior/trim/wheel/rotor metal shaders (#1240 PR 1)."""

from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace as Obj

import numpy as np

from dsfforza.convert import fh4, fh4_emblems, paint
from dsfforza.convert.fh4 import materials
from dsfforza.formats import dds


def _keys():
    return Obj(
        DiffuseColorAColorParam=0xEF5CCE09,
        ColorColorParam=0x57C321A6,
        ColorGroupColorParam=0x73A9E2DF,
        DiffuseColorGroupColorParam=0xF51639BE,
        DiffuseColorColorParam=0x63040D89,
        UniqueBaseColorColorParam=0xEA718FBE,
        PaintColorGroupColorParam=0x0014A502,
        PaintColorColorParam=0xC0CB2820,
        UniqueBaseColorSwitchBool=3789039613,
        ColorGroupSwitchBool=2013285020,
        CH1DiffuseTextureSwitchBool=1902750849,
    )


def _rgba8_dds(rgba: np.ndarray, *, fmt: int = 28) -> bytes:
    """Build a minimal DX10 RGBA8 (28 UNORM or 29 UNORM_SRGB) DDS payload."""
    h, w, _ = rgba.shape
    header = dds.dds_header(w, h, 1, fourcc=b"DX10", linear_size=w * h * 4)
    return header + struct.pack("<5I", fmt, 3, 0, 1, 0) + rgba.astype(np.uint8).tobytes()


def _bc4_const_dds(value_u8: int, w: int = 4, h: int = 4) -> bytes:
    """Build a minimal DX10 BC4_UNORM (80) DDS filled with a constant byte."""
    block = bytes([value_u8, value_u8, 0, 0, 0, 0, 0, 0])
    nblocks = (w // 4) * (h // 4)
    header = dds.dds_header(w, h, 1, fourcc=b"DX10", linear_size=nblocks * 8)
    return header + struct.pack("<5I", 80, 3, 0, 1, 0) + block * nblocks


def _ns(textures: dict[str, bytes] | None = None) -> dict:
    store = {k.casefold(): v for k, v in (textures or {}).items()}

    class _Texture:
        @staticmethod
        def from_path(path: str):
            key = path.casefold()
            if key not in store:
                raise KeyError(path)
            return Obj(buffer=store[key])

    return {"ShaderParameterName": _keys(), "Texture": _Texture}


def _mat(shader: str, values: dict, paths: dict | None = None, name: str = "trim") -> Obj:
    fields = {k: Obj(value=v) for k, v in values.items()}
    fields.update({k: Obj(path=p) for k, p in (paths or {}).items()})
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


class Ch1MetalSwatchTests(unittest.TestCase):
    def test_emission_disabled_ignores_white_emission_and_decodes_c1_times_c2(self):
        mat = _mat(
            "m_ch1normglossalphaemissive",
            {
                fh4_emblems.EMISSION: False,
                fh4_emblems.DIFFUSE_MAP: False,
                fh4_emblems.LERP: False,
                fh4_emblems.FIRST: (0.913183, 0.921494, 0.924524, 1.0),
                fh4_emblems.COLOUR: (1.0, 1.0, 1.0, 1.0),
                fh4_emblems.MULTIPLIER: (0.549585, 0.556114, 0.554256, 1.0),
                materials.METAL_EMISSION_COLOUR: (1.0, 1.0, 1.0, 1.0),
            },
        )
        self.assertEqual(fh4.swatch(_ns(), mat), (196, 197, 196))

    def test_emission_enabled_preserves_active_lamp_colour(self):
        mat = _mat(
            "m_ch1normglossalphaemissive",
            {
                fh4_emblems.EMISSION: True,
                fh4_emblems.DIFFUSE_MAP: False,
                fh4_emblems.LERP: False,
                fh4_emblems.COLOUR: (0.0, 0.0, 0.0, 1.0),
                fh4_emblems.MULTIPLIER: (0.0, 0.0, 0.0, 1.0),
                materials.METAL_EMISSION_COLOUR: (0.624, 0.178, 0.0, 1.0),
            },
        )
        expected = tuple(round(paint.linear_to_srgb(c) * 255) for c in (0.624, 0.178, 0.0))
        self.assertEqual(fh4.swatch(_ns(), mat), expected)

    def test_emission_disabled_never_falls_back_to_3272132913_when_texture_missing(self):
        for shader, sw_map, sw_lerp in (
            ("m_ch1normglossalphaemissive", fh4_emblems.DIFFUSE_MAP, fh4_emblems.LERP),
            ("m_ch1normglossalphaemissive_updated", fh4_emblems.DIFFUSE_MAP, fh4_emblems.LERP),
            ("int_m_ch1normglossalphaemissive", fh4_emblems.DIFFUSE_MAP, fh4_emblems.LERP),
            ("m_ch2normglossalphaemissive", fh4_emblems.CH2_DIFFUSE, fh4_emblems.CH2_LERP),
        ):
            with self.subTest(shader=shader):
                values = {
                    fh4_emblems.EMISSION: False,
                    sw_map: False,
                    sw_lerp: True,
                    fh4_emblems.FIRST: (0.04, 0.04, 0.04, 1.0),
                    fh4_emblems.COLOUR: (1.0, 1.0, 1.0, 1.0),
                    fh4_emblems.MULTIPLIER: (0.5, 0.5, 0.5, 1.0),
                    materials.METAL_EMISSION_COLOUR: (1.0, 1.0, 1.0, 1.0),
                }
                if shader == "m_ch1normglossalphaemissive_updated":
                    values[materials.METAL_UPDATED_DIELECTRIC] = False
                mat = _mat(shader, values, {fh4_emblems.GLOSS: "missing_gloss"})
                self.assertIsNone(fh4.swatch(_ns(), mat))

    def test_ch1_gloss_lerp_and_inverted_endpoints(self):
        # w = 128/255 ≈ 0.50196; C0 = (0.04, 0.5, 0.0), C1*C2 = (0.84, 0.1, 0.0)
        w = 128 / 255.0
        ns = _ns({"gloss.swatchbin": _bc4_const_dds(128)})
        mat = _mat(
            "m_ch1normglossalphaemissive",
            {
                fh4_emblems.EMISSION: False,
                fh4_emblems.DIFFUSE_MAP: False,
                fh4_emblems.LERP: True,
                fh4_emblems.FIRST: (0.04, 0.5, 0.0, 1.0),
                fh4_emblems.COLOUR: (1.0, 0.5, 0.0, 1.0),
                fh4_emblems.MULTIPLIER: (0.84, 0.2, 1.0, 1.0),
                materials.METAL_EMISSION_COLOUR: (1.0, 1.0, 1.0, 1.0),
            },
            {fh4_emblems.GLOSS: "gloss.swatchbin"},
        )
        expected = tuple(
            round(paint.linear_to_srgb(a + w * (b - a)) * 255) for a, b in ((0.04, 0.84), (0.5, 0.1), (0, 0))
        )
        self.assertEqual(fh4.swatch(ns, mat), expected)

    def test_ch1_mapped_tint_decodes_srgb_before_multiply(self):
        # sRGB 128 -> linear ~0.21586, * 0.5 -> ~0.10793 -> sRGB ~93 (not raw 128/255*0.5 -> 137).
        rgba = np.full((4, 4, 4), (128, 255, 0, 255), dtype=np.uint8)
        ns = _ns({"tint.swatchbin": _rgba8_dds(rgba, fmt=29)})
        mat = _mat(
            "m_ch1normglossalphaemissive",
            {
                fh4_emblems.EMISSION: False,
                fh4_emblems.DIFFUSE_MAP: True,
                fh4_emblems.LERP: False,
                fh4_emblems.COLOUR: (0.0, 0.0, 0.0, 1.0),
                fh4_emblems.MULTIPLIER: (0.5, 0.5, 1.0, 1.0),
                materials.METAL_EMISSION_COLOUR: (1.0, 1.0, 1.0, 1.0),
            },
            {materials.METAL_TINT_MAP: "tint.swatchbin"},
        )
        lin_r = paint.srgb_to_linear(128 / 255.0) * 0.5
        expected = (round(paint.linear_to_srgb(lin_r) * 255), round(paint.linear_to_srgb(0.5) * 255), 0)
        self.assertEqual(fh4.swatch(ns, mat), expected)

    def test_updated_shader_dielectric_override_and_metal_branch(self):
        base = {
            fh4_emblems.EMISSION: False,
            fh4_emblems.DIFFUSE_MAP: False,
            fh4_emblems.LERP: False,
            fh4_emblems.COLOUR: (1.0, 1.0, 1.0, 1.0),
            fh4_emblems.MULTIPLIER: (0.549585, 0.556114, 0.554256, 1.0),
            materials.METAL_UPDATED_DIFFUSE: (0.3185468, 0.9215819, 0.0318960, 1.0),
            materials.METAL_EMISSION_COLOUR: (1.0, 1.0, 1.0, 1.0),
        }
        # Dielectric override ON (PS 158-160): D = [0], F0 = 0.04, even if DIFFUSE_MAP=True with no texture.
        diel = _mat(
            "m_ch1normglossalphaemissive_updated",
            base | {materials.METAL_UPDATED_DIELECTRIC: True, fh4_emblems.DIFFUSE_MAP: True},
        )
        expected_diel = tuple(
            round(paint.linear_to_srgb(d * 0.96 + 0.04) * 255) for d in (0.3185468, 0.9215819, 0.0318960)
        )
        self.assertEqual(fh4.swatch(_ns(), diel), expected_diel)
        # Dielectric override OFF: metal path C1 * C2.
        metal = _mat("m_ch1normglossalphaemissive_updated", base | {materials.METAL_UPDATED_DIELECTRIC: False})
        self.assertEqual(fh4.swatch(_ns(), metal), (196, 197, 196))


class Ch2LerpSwatchTests(unittest.TestCase):
    def test_integra_steel_and_rotor_edge_exact_srgb(self):
        # ACU_IntegraR_01 Steel: C0=0.1, C1=0.006995411, C2=0.005, w=150/255 (~0.5882) -> (57, 57, 57).
        # ACU_IntegraR_01 rotor_edge: C0=(0.449585,0.456114,0.454256), C1=1, C2=0.1, w=18/255 (~0.0706) -> (174, 175, 175).
        ns = _ns({"coarse": _bc4_const_dds(150), "fine": _bc4_const_dds(18)})
        steel = _mat(
            "m_ch1norm_ch2gloss_sch1lerp",
            {
                fh4_emblems.CH2_DIFFUSE: False,
                fh4_emblems.FIRST: (0.1, 0.1, 0.1, 1.0),
                fh4_emblems.COLOUR: (0.006995411, 0.006995411, 0.006995411, 1.0),
                fh4_emblems.MULTIPLIER: (0.005, 0.005, 0.005, 1.0),
            },
            {fh4_emblems.GLOSS: "coarse"},
            name="Steel",
        )
        rotor = _mat(
            "m_ch1norm_ch2gloss_sch1lerp",
            {
                fh4_emblems.CH2_DIFFUSE: False,
                fh4_emblems.FIRST: (0.449585, 0.456114, 0.454256, 1.0),
                fh4_emblems.COLOUR: (1.0, 1.0, 1.0, 1.0),
                fh4_emblems.MULTIPLIER: (0.1, 0.1, 0.1, 1.0),
            },
            {fh4_emblems.GLOSS: "fine"},
            name="rotor_edge",
        )
        self.assertEqual(fh4.swatch(ns, steel), (57, 57, 57))
        self.assertEqual(fh4.swatch(ns, rotor), (174, 175, 175))

    def test_srgb_gloss_mask_decodes_to_linear_before_lerp(self):
        # DXGI 29 (RGBA8_UNORM_SRGB) red=128 -> linear ~0.21586, NOT 128/255 = 0.50196.
        rgba = np.full((4, 4, 4), (128, 0, 0, 255), dtype=np.uint8)
        ns = _ns({"srgb_gloss": _rgba8_dds(rgba, fmt=29)})
        mat = _mat(
            "m_ch1norm_ch2gloss_sch1lerp",
            {
                fh4_emblems.CH2_DIFFUSE: False,
                fh4_emblems.FIRST: (0.0, 0.0, 0.0, 1.0),
                fh4_emblems.COLOUR: (1.0, 1.0, 1.0, 1.0),
                fh4_emblems.MULTIPLIER: (1.0, 1.0, 1.0, 1.0),
            },
            {fh4_emblems.GLOSS: "srgb_gloss"},
        )
        # linear F0 = srgb_to_linear(128/255) -> re-encoded to sRGB == 128 (raw unlinearized would give 188).
        self.assertEqual(fh4.swatch(ns, mat), (128, 128, 128))

    def test_mapped_ch2_lerp_preserves_texel_correlation_and_bc4_zero_fill(self):
        # Left half: T17=1, T28=(1, 0, 0); right half: T17=0, T28=(0, 1, 0).
        # True per-texel mean of T17 * T28 is (0.5, 0, 0), whereas mean(T17)*mean(T28) would be (0.25, 0.25, 0).
        gloss = np.zeros((4, 4, 4), dtype=np.uint8)
        gloss[:, :2, 0] = 255
        tint = np.zeros((4, 4, 4), dtype=np.uint8)
        tint[:, :2, 0] = 255
        tint[:, 2:, 1] = 255
        ns = _ns({"g": _rgba8_dds(gloss, fmt=28), "t": _rgba8_dds(tint, fmt=28), "bc4": _bc4_const_dds(255)})
        mat = _mat(
            "m_ch1norm_ch2gloss_sch1lerp",
            {
                fh4_emblems.CH2_DIFFUSE: True,
                fh4_emblems.FIRST: (0.0, 0.0, 0.0, 1.0),
                fh4_emblems.MULTIPLIER: (1.0, 1.0, 1.0, 1.0),
            },
            {fh4_emblems.GLOSS: "g", materials.METAL_TINT_MAP: "t"},
        )
        self.assertEqual(fh4.swatch(ns, mat), (round(paint.linear_to_srgb(0.5) * 255), 0, 0))
        # BC4_UNORM bound to T28 fills G and B with 0 in D3D11 (not Pillow's greyscale (R, R, R)).
        bc4_mat = _mat(
            "m_ch1norm_ch2gloss_sch1lerp",
            {
                fh4_emblems.CH2_DIFFUSE: True,
                fh4_emblems.FIRST: (0.0, 0.0, 0.0, 1.0),
                fh4_emblems.MULTIPLIER: (1.0, 1.0, 1.0, 1.0),
            },
            {fh4_emblems.GLOSS: "bc4", materials.METAL_TINT_MAP: "bc4"},
        )
        self.assertEqual(fh4.swatch(ns, bc4_mat), (255, 0, 0))

    def test_equal_endpoints_and_missing_gloss_fallback(self):
        equal = _mat(
            "m_ch1norm_ch2gloss_sch1lerp",
            {
                fh4_emblems.CH2_DIFFUSE: False,
                fh4_emblems.FIRST: (0.25, 0.25, 0.25, 1.0),
                fh4_emblems.COLOUR: (0.5, 0.5, 0.5, 1.0),
                fh4_emblems.MULTIPLIER: (0.5, 0.5, 0.5, 1.0),
            },
            {fh4_emblems.GLOSS: "missing"},
        )
        self.assertEqual(fh4.swatch(_ns(), equal), (137, 137, 137))
        unequal = _mat(
            "m_ch1norm_ch2gloss_sch1lerp",
            {
                fh4_emblems.CH2_DIFFUSE: False,
                fh4_emblems.FIRST: (0.1, 0.1, 0.1, 1.0),
                fh4_emblems.COLOUR: (1.0, 1.0, 1.0, 1.0),
                fh4_emblems.MULTIPLIER: (0.5, 0.5, 0.5, 1.0),
            },
            {fh4_emblems.GLOSS: "missing"},
        )
        self.assertIsNone(fh4.swatch(_ns(), unequal))

    def test_sheets_allocates_solid_swatches_without_unresolved(self):
        ns = _ns({"coarse": _bc4_const_dds(150)})
        steel = _mat(
            "m_ch1norm_ch2gloss_sch1lerp",
            {
                fh4_emblems.CH2_DIFFUSE: False,
                fh4_emblems.FIRST: (0.1, 0.1, 0.1, 1.0),
                fh4_emblems.COLOUR: (0.006995411, 0.006995411, 0.006995411, 1.0),
                fh4_emblems.MULTIPLIER: (0.005, 0.005, 0.005, 1.0),
            },
            {fh4_emblems.GLOSS: "coarse"},
            name="Steel",
        )
        atlas = fh4.Sheets(ns)
        uv = atlas.uv(steel, Obj(uvs=[[(0.0, 0.0)] * 3]), 0, 3)
        self.assertEqual(uv, atlas.solid((57, 57, 57), 3))
        self.assertEqual(atlas.unresolved, set())


if __name__ == "__main__":
    unittest.main()
