"""Offline unit tests for FH4 rad_ch1_diffnorm & rad_ch2_diffnorm PBR (#1244 PR B)."""

from __future__ import annotations

import math
import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import numpy as np

from dsfforza.convert import fh4, fh4_lamps, paint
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


def _bc4_dds(value_u8: int, *, fmt: int = 80, w: int = 4, h: int = 4) -> bytes:
    """Build a minimal DX10 BC4 (80 UNORM or 81 SNORM) DDS payload."""
    block = bytes([value_u8, value_u8, 0, 0, 0, 0, 0, 0])
    nblocks = (w // 4) * (h // 4)
    header = dds.dds_header(w, h, 1, fourcc=b"DX10", linear_size=nblocks * 8)
    return header + struct.pack("<5I", fmt, 3, 0, 1, 0) + block * nblocks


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


def _rad_mat(
    shader: str,
    *,
    is_metal: object = True,
    use_map: object = False,
    f0_base: object = (0.549585, 0.556114, 0.554256, 1.0),
    f0_tint: object = (1.0, 1.0, 1.0, 1.0),
    diffuse: object = (0.001518, 0.001518, 0.001518, 1.0),
    diel_f0: object = (0.04, 0.04, 0.04, 1.0),
    gloss: object = 0.948,
    tiling: object = (1.0, 1.0),
    tex_path: str | None = None,
    name: str = "chrome_housing",
) -> Obj:
    tint_key = materials.RAD_DIFFNORM_TINTS[shader]
    tex_key, tiling_key, _ = materials.RAD_DIFFNORM_MAPS[shader]
    fields = {
        materials.LIGHTING_IS_METAL: Obj(value=is_metal),
        materials.RAD_DIFFNORM_USE_MAP: Obj(value=use_map),
        materials.LIGHTING_METAL_F0: Obj(value=f0_base),
        tint_key: Obj(value=f0_tint),
        materials.RAD_DIFFNORM_DIFFUSE: Obj(value=diffuse),
        materials.RAD_DIFFNORM_DIELECTRIC_F0: Obj(value=diel_f0),
        materials.RAD_DIFFNORM_GLOSS: Obj(value=gloss),
        tiling_key: Obj(value=tiling),
    }
    if tex_path is not None:
        fields[tex_key] = Obj(path=tex_path)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


class RadDiffnormTests(unittest.TestCase):
    def test_metallic_f0_and_tint_product_for_ch1_and_ch2(self):
        for shader in ("rad_ch1_diffnorm", "rad_ch2_diffnorm"):
            with self.subTest(shader=shader):
                mat = _rad_mat(
                    shader,
                    is_metal=True,
                    f0_base=(0.549585, 0.556114, 0.554256, 1.0),
                    f0_tint=(1.0, 1.0, 1.0, 1.0),
                    diffuse=(0.001518, 0.001518, 0.001518, 1.0),
                    gloss=0.948,
                )
                self.assertEqual(materials.backing_pbr(mat.params), (True, 0.948))
                self.assertEqual(materials.reflector_f0(shader, mat.params.parameters), (0.549585, 0.556114, 0.554256))
                self.assertEqual(fh4.swatch(_ns(), mat), (196, 197, 196))
                self.assertEqual(fh4.swatch({}, mat), (196, 197, 196))

                # Non-unit metallic tint (CB0[0][2]: 2946951298 for CH1, 3222774398 for CH2)
                tinted = _rad_mat(
                    shader,
                    is_metal=True,
                    f0_base=(0.913183, 0.921494, 0.924524, 1.0),
                    f0_tint=(0.5, 0.25, 0.0, 1.0),
                    gloss=0.82,
                )
                expected_f0 = (0.913183 * 0.5, 0.921494 * 0.25, 0.0)
                expected_rgb = tuple(round(paint.linear_to_srgb(c) * 255) for c in expected_f0)
                self.assertEqual(materials.reflector_f0(shader, tinted.params.parameters), expected_f0)
                self.assertEqual(fh4.swatch(_ns(), tinted), expected_rgb)
                self.assertEqual(materials.backing_pbr(tinted.params), (True, 0.82))

                # DXBC L118 unconditionally zeroes r4 when IsMetal=True, even if 94634471=True.
                tinted.params.parameters[materials.RAD_DIFFNORM_USE_MAP].value = True
                self.assertEqual(materials.backing_pbr(tinted.params), (True, 0.82))
                self.assertEqual(fh4.swatch({}, tinted), expected_rgb)

    def test_dielectric_constant_branch_routes_to_fh4_reflector_with_raw_diffuse(self):
        for shader in ("rad_ch1_diffnorm", "rad_ch2_diffnorm"):
            with self.subTest(shader=shader):
                mat = _rad_mat(
                    shader,
                    is_metal=False,
                    use_map=False,
                    diffuse=(0.090842, 0.04, 0.004777, 1.0),
                    diel_f0=(0.04, 0.04, 0.04, 1.0),
                    gloss=0.55,
                    name="plastic_bezel",
                )
                expected_rgb = tuple(round(paint.linear_to_srgb(c) * 255) for c in (0.090842, 0.04, 0.004777))
                self.assertIsNone(materials.reflector_f0(shader, mat.params.parameters))
                self.assertEqual(materials.backing_pbr(mat.params), (False, 0.55))
                self.assertEqual(fh4.swatch(_ns(), mat), expected_rgb)
                self.assertEqual(fh4.swatch({}, mat), expected_rgb)
                tech = fh4.role("PrimaryLights", "headlightl", mat, sheets=Mock())
                self.assertEqual(tech, "dsf_trim_art")
                self.assertEqual(materials.backing_technique(tech, mat.params), "fh4_reflector")

    def test_backing_technique_promotes_trim_and_chrome_and_preserves_other_roles(self):
        for shader in ("rad_ch1_diffnorm", "rad_ch2_diffnorm"):
            mat = _rad_mat(shader, is_metal=True, gloss=0.9)
            self.assertEqual(materials.backing_technique("dsf_trim_art", mat.params), "fh4_reflector")
            self.assertEqual(materials.backing_technique("chrome", mat.params), "fh4_reflector")
            for preserved in ("drlwhite", "indicator_right", "oldhead", "black_glass", "glass", "window", "mirrorLeft"):
                self.assertEqual(materials.backing_technique(preserved, mat.params), preserved)
            self.assertIsNone(materials.backing_technique(None, mat.params))

    def test_sheets_plan_allocates_lights_cells_and_backings_for_metallic_and_dielectric(self):
        m_met = _rad_mat("rad_ch1_diffnorm", is_metal=True, f0_base=(0.913183, 0.921494, 0.924524, 1.0), gloss=0.95)
        m_diel = _rad_mat("rad_ch2_diffnorm", is_metal=False, diffuse=(0.004777,) * 3 + (1.0,), gloss=0.45)
        m_act = _rad_mat(
            "rad_ch2_diffnorm",
            is_metal=True,
            f0_base=(0.549585, 0.556114, 0.554256, 1.0),
            gloss=0.88,
            name="hl",
        )
        m_blk = _rad_mat("rad_ch1_diffnorm", is_metal=True, gloss=0.9, name="blackGlass")
        meshes = [Obj(name="headlightL_a_LOD0", material_id=i, levels_of_detail=2, render_pass=0x11) for i in range(4)]
        model = Obj(materials=[m_met, m_diel, m_act, m_blk], meshes=meshes, draw_groups=1)
        sheets = fh4.Sheets({})
        sheets.plan([("PrimaryLights", model, 2)], set())
        self.assertIn(id(m_met), sheets.lamp_cells)
        self.assertIn(id(m_diel), sheets.lamp_cells)
        self.assertIn(id(m_act), sheets.lamp_cells)
        self.assertNotIn(id(m_blk), sheets.lamp_cells)
        self.assertEqual(len(sheets.backings), 3)
        pbrs = {entry[4] for entry in sheets.backings}
        self.assertEqual(pbrs, {(True, 0.95), (False, 0.45), (True, 0.88)})
        px_met = sheets.lamp_images[sheets.lamp_cells[id(m_met)][1]].getpixel((0, 0))
        px_diel = sheets.lamp_images[sheets.lamp_cells[id(m_diel)][1]].getpixel((0, 0))
        px_act = sheets.lamp_images[sheets.lamp_cells[id(m_act)][1]].getpixel((0, 0))
        self.assertEqual(px_met, (245, 246, 246, 255))
        self.assertEqual(px_diel, (15, 15, 15, 255))
        self.assertEqual(px_act, (196, 197, 196, 255))

    def test_textured_dielectric_dxgi_srgb_unorm_and_bc4_semantics(self):
        # 50% byte value (128): linear UNORM -> 128/255 = 0.502; sRGB -> 0.2159.
        # Combined with dielectric F0 = 0.04: R = D * 0.96 + 0.04.
        rgba = np.full((4, 4, 4), [128, 64, 0, 255], dtype=np.uint8)
        ns = _ns(
            {
                "unorm_tex": _rgba8_dds(rgba, fmt=28),
                "srgb_tex": _rgba8_dds(rgba, fmt=29),
                "bc4_tex": _bc4_dds(128, fmt=80),
            }
        )
        for shader in ("rad_ch1_diffnorm", "rad_ch2_diffnorm"):
            with self.subTest(shader=shader):
                m_lin = _rad_mat(shader, is_metal=False, use_map=True, tex_path="unorm_tex")
                m_srgb = _rad_mat(shader, is_metal=False, use_map=True, tex_path="srgb_tex")
                m_bc4 = _rad_mat(shader, is_metal=False, use_map=True, tex_path="bc4_tex")
                # Textured dielectric fails closed in backing_pbr (cannot validate texture/UV there).
                self.assertIsNone(materials.backing_pbr(m_lin.params))
                self.assertIsNone(materials.backing_pbr(m_srgb.params))
                exp_lin = tuple(round(paint.linear_to_srgb((c / 255.0) * 0.96 + 0.04) * 255) for c in (128, 64, 0))
                exp_srgb = tuple(
                    round(paint.linear_to_srgb(paint.srgb_to_linear(c / 255.0) * 0.96 + 0.04) * 255)
                    for c in (128, 64, 0)
                )
                # BC4_UNORM samples (R/255, 0, 0), never greyscale (R, R, R).
                exp_bc4 = (
                    round(paint.linear_to_srgb((128 / 255.0) * 0.96 + 0.04) * 255),
                    round(paint.linear_to_srgb(0.04) * 255),
                    round(paint.linear_to_srgb(0.04) * 255),
                )
                self.assertEqual(fh4.swatch(ns, m_lin), exp_lin)
                self.assertEqual(fh4.swatch(ns, m_srgb), exp_srgb)
                self.assertNotEqual(exp_lin, exp_srgb)
                self.assertEqual(fh4.swatch(ns, m_bc4), exp_bc4)

    def test_custom_dielectric_f0_fails_closed_for_backing_pbr_but_decodes_swatch(self):
        mat = _rad_mat(
            "rad_ch1_diffnorm",
            is_metal=False,
            use_map=False,
            diffuse=(0.2, 0.1, 0.0, 1.0),
            diel_f0=(0.08, 0.08, 0.08, 1.0),
            gloss=0.7,
        )
        self.assertIsNone(materials.backing_pbr(mat.params))
        expected = tuple(round(paint.linear_to_srgb(d * 0.92 + 0.08) * 255) for d in (0.2, 0.1, 0.0))
        self.assertEqual(fh4.swatch(_ns(), mat), expected)

    def test_fail_closed_negative_cases(self):
        # 1. Wrong tint hash across CH1/CH2
        for shader, other_tint in (("rad_ch1_diffnorm", 3222774398), ("rad_ch2_diffnorm", 2946951298)):
            mat = _rad_mat(shader, is_metal=True)
            del mat.params.parameters[materials.RAD_DIFFNORM_TINTS[shader]]
            mat.params.parameters[other_tint] = Obj(value=(1.0, 1.0, 1.0, 1.0))
            self.assertIsNone(materials.backing_pbr(mat.params))
            self.assertIsNone(materials.reflector_f0(shader, mat.params.parameters))
            self.assertIsNone(fh4.swatch(_ns(), mat))

        # 2. Invalid / non-bool / missing IsMetal
        for bad_metal in (1, 0, "true", None):
            mat = _rad_mat("rad_ch1_diffnorm", is_metal=bad_metal)
            self.assertIsNone(materials.backing_pbr(mat.params))
            self.assertIsNone(fh4.swatch(_ns(), mat))
        mat = _rad_mat("rad_ch1_diffnorm", is_metal=True)
        del mat.params.parameters[materials.LIGHTING_IS_METAL]
        self.assertIsNone(materials.backing_pbr(mat.params))
        self.assertIsNone(fh4.swatch(_ns(), mat))

        # 3. Non-finite, negative, bool, or out-of-range gloss
        for bad_gloss in (math.nan, math.inf, -0.01, 1.01, True, False, None):
            mat = _rad_mat("rad_ch1_diffnorm", is_metal=True, gloss=bad_gloss)
            self.assertIsNone(materials.backing_pbr(mat.params))

        # 4. Non-finite, negative, bool, or wrong-length F0 / tint / diffuse / diel_f0
        for bad_vec in (
            (math.nan, 0.5, 0.5, 1.0),
            (math.inf, 0.5, 0.5, 1.0),
            (-0.1, 0.5, 0.5, 1.0),
            (True, 0.5, 0.5, 1.0),
            (0.5, 0.5),
            None,
        ):
            m_f0 = _rad_mat("rad_ch1_diffnorm", is_metal=True, f0_base=bad_vec)
            self.assertIsNone(materials.backing_pbr(m_f0.params))
            self.assertIsNone(fh4.swatch(_ns(), m_f0))
            m_tint = _rad_mat("rad_ch2_diffnorm", is_metal=True, f0_tint=bad_vec)
            self.assertIsNone(materials.backing_pbr(m_tint.params))
            self.assertIsNone(fh4.swatch(_ns(), m_tint))
            m_diff = _rad_mat("rad_ch1_diffnorm", is_metal=False, diffuse=bad_vec)
            self.assertIsNone(materials.backing_pbr(m_diff.params))
            self.assertIsNone(fh4.swatch(_ns(), m_diff))
            m_df0 = _rad_mat("rad_ch2_diffnorm", is_metal=False, diel_f0=bad_vec)
            self.assertIsNone(materials.backing_pbr(m_df0.params))
            self.assertIsNone(fh4.swatch(_ns(), m_df0))

        # 5. Missing / malformed / signed / float textures & bad tiling on textured dielectric
        bad_ns = _ns(
            {
                "corrupt": b"not a dds",
                "trunc": _rgba8_dds(np.zeros((4, 4, 4), np.uint8), fmt=28)[:-4],
                "snorm": _bc4_dds(128, fmt=81),
                "bc6h": dds.dds_header(4, 4, 1, fourcc=b"DX10", linear_size=16)
                + struct.pack("<5I", 95, 3, 0, 1, 0)
                + b"\x00" * 16,
            }
        )
        for path in ("missing", "corrupt", "trunc", "snorm", "bc6h"):
            mat = _rad_mat("rad_ch1_diffnorm", is_metal=False, use_map=True, tex_path=path)
            self.assertIsNone(fh4.swatch(bad_ns, mat))
        for bad_tiling in ((math.nan, 1.0), (1.0, math.inf), (True, 1.0), (1.0,), None):
            mat = _rad_mat("rad_ch2_diffnorm", is_metal=False, use_map=True, tex_path="good", tiling=bad_tiling)
            good_ns = _ns({"good": _rgba8_dds(np.full((4, 4, 4), 128, np.uint8), fmt=28)})
            self.assertIsNone(fh4.swatch(good_ns, mat))

        # 6. Offset_MarkerLight (72) remains excluded from backing_pbr
        m_marker = _rad_mat("rad_ch1_diffnorm", is_metal=True)
        m_marker.params.parameters[fh4_lamps.LIGHT_OFFSET] = Obj(value=72)
        self.assertIsNone(materials.backing_pbr(m_marker.params))


if __name__ == "__main__":
    unittest.main()
