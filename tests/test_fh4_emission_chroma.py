"""Offline unit tests for FH4 scale-invariant emission chromaticity & RGB maps (#1244 PR C)."""

from __future__ import annotations

import math
import struct
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import numpy as np

from dsfforza.convert import fh4, fh4_lamps, lights
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import lamp_shaders as ls
from dsfforza.convert.dsf_materials import Texturing
from dsfforza.convert.fh4 import materials
from dsfforza.convert.fh4 import mesh as fh4_mesh
from dsfforza.convert.fh4 import sheets as sh
from dsfforza.formats import dds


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


def _quad_model(
    uv0: list[tuple[float, float]] | None = None,
    uv1: list[tuple[float, float]] | None = None,
    uv2: list[tuple[float, float]] | None = None,
    *,
    mat=None,
    part_name: str = "headlightl",
):
    """Build a minimal 2-triangle quad model compatible with decode() and plan_lamps()."""
    u0 = uv0 or [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    uvs = [u0]
    if uv1 is not None or uv2 is not None:
        uvs.append(uv1 or u0)
    if uv2 is not None:
        uvs.append(uv2)
    xyz = np.asarray(
        [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)],
        dtype=np.float32,
    )
    nrm = np.asarray([(0.0, 0.0, 1.0)] * 4, dtype=np.float32)
    faces = np.asarray([(0, 1, 2), (0, 2, 3)], dtype=np.int32)
    mesh = Obj(
        name=part_name,
        material_id=0,
        levels_of_detail=2,
        render_pass=0x3C,
        vertex_layout_id=0,
        uv_transforms=[((0.0, 1.0), (0.0, 1.0))] * len(uvs),
        base_vertex_location=0,
        start_index_location=0,
        index_count=6,
    )
    model = Obj(
        materials=[mat] if mat is not None else [],
        meshes=[mesh],
        vertex_layouts=[Obj(elements={"TEXCOORD0": Obj(format=35)})],
        uvs=uvs,
        process_mesh=lambda _mesh: (None, faces, xyz, nrm, 0, None),
    )
    return model, mesh


def _lighting_mat(shader: str, fields: dict, *, name: str = "hl") -> Obj:
    base = {
        materials.LIGHTING_IS_METAL: Obj(value=False),
        1610174055: Obj(value=0.7),
        1391041955: Obj(value=0.7),
        1472405926: Obj(value=(0.2, 0.2, 0.2, 1.0)),
        2475239088: Obj(value=(0.5, 0.5, 0.5, 1.0)),
        fh4_lamps.LIGHT_OFFSET: Obj(type=4, value=13),
        fh4_lamps.EMISSIVE_ENABLED: Obj(type=3, value=True),
    }
    base.update(fields)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=base))


def _gls_mat(fields: dict, *, name: str = "bulb", shader: str = "gls_ch1glossopacityemissive") -> Obj:
    base = {
        materials.GLASS_TINT: Obj(value=(1.0, 1.0, 1.0, 1.0)),
        fh4_lamps.EMISSIVE_ENABLED: Obj(type=3, value=True),
        fh4_lamps.EMISSIVE_OFFSET: Obj(type=4, value=13),
        fh4_lamps.GLASS_EMISSION_GAINS[0]: Obj(type=0, value=1.0),
        fh4_lamps.GLASS_EMISSION_GAINS[1]: Obj(type=0, value=16.0),
        fh4_lamps.GLASS_EMISSION_RGB_MAP: Obj(type=3, value=False),
        fh4_lamps.GLASS_EMISSION_COLOUR: Obj(type=1, value=(0.74, 0.82, 1.0, 1.0)),
    }
    base.update(fields)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=base))


class UnitChromaticityAndEmissionModeTests(unittest.TestCase):
    def test_unit_chromaticity_scale_invariance_and_fail_closed(self):
        c1 = materials.unit_chromaticity((0.1, 0.2, 0.4, 1.0))
        c2 = materials.unit_chromaticity((0.25, 0.5, 1.0))
        c3 = materials.unit_chromaticity(np.asarray([10.0, 20.0, 40.0], dtype=np.float32))
        for c in (c1, c2, c3):
            self.assertIsNotNone(c)
            for a, b in zip(c, (0.25, 0.5, 1.0), strict=True):
                self.assertAlmostEqual(a, b, places=6)
        # Fail-closed on zero, negative, non-finite, bool, wrong shape/type
        for bad in (
            (0.0, 0.0, 0.0, 1.0),
            (-0.1, 0.5, 1.0),
            (math.nan, 0.5, 1.0),
            (math.inf, 0.5, 1.0),
            (True, 0.5, 1.0),
            (1.0, 1.0),
            np.asarray([True, False, True], dtype=np.bool_),
            np.zeros((2, 3), dtype=np.float32),
            "white",
            None,
        ):
            with self.subTest(bad=repr(bad)):
                self.assertIsNone(materials.unit_chromaticity(bad))

    def test_lighting_ch1simple_and_rainlight_all_four_switch_combinations(self):
        for shader in ("lighting_ch1simple", "lighting_rainlightch1", "lighting_rainlightch1_nofade"):
            with self.subTest(shader=shader):
                col = (0.5, 0.25, 0.0, 1.0)
                # (use_tex=True, use_rgb=True) -> RGB map
                f_tt = {
                    materials.SIMPLE_RGB_MAP: Obj(value=True),
                    materials.EMIT_RGB_MAP: Obj(value=True),
                    materials.LIGHTING_EMISSION_COLOUR: Obj(value=col),
                }
                self.assertEqual(materials.emission_mode(shader, f_tt), ("rgb_map", 2408123936, 694459652, 0, None))
                # (use_tex=False, use_rgb=True) -> constant white (1, 1, 1), no texture
                f_ft = {
                    materials.SIMPLE_RGB_MAP: Obj(value=False),
                    materials.EMIT_RGB_MAP: Obj(value=True),
                    materials.LIGHTING_EMISSION_COLOUR: Obj(value=col),
                }
                self.assertEqual(materials.emission_mode(shader, f_ft), ("scalar", (1.0, 1.0, 1.0)))
                self.assertEqual(tuple(sh._emission_maps(shader, f_ft)), ())
                # (use_tex=True|False, use_rgb=False) -> scalar T5.r * 1149437674
                for use_tex in (True, False):
                    f_f = {
                        materials.SIMPLE_RGB_MAP: Obj(value=use_tex),
                        materials.EMIT_RGB_MAP: Obj(value=False),
                        materials.LIGHTING_EMISSION_COLOUR: Obj(value=col),
                    }
                    self.assertEqual(materials.emission_mode(shader, f_f), ("scalar", (1.0, 0.5, 0.0)))
                    self.assertEqual(tuple(sh._emission_maps(shader, f_f)), ((2408123936, 694459652, 0),))
                # Missing switch fails closed
                self.assertIsNone(materials.emission_mode(shader, {materials.LIGHTING_EMISSION_COLOUR: Obj(value=col)}))
                self.assertIsNone(materials.emission_mode(shader, {materials.EMIT_RGB_MAP: Obj(value=True)}))

    def test_lighting_ch1simple_wrad_modes_and_emission_map_gate(self):
        col = (0.4, 0.8, 1.0, 1.0)
        f_on = {
            materials.SIMPLE_RGB_MAP: Obj(value=True),
            materials.LIGHTING_EMISSION_COLOUR: Obj(value=col),
        }
        self.assertEqual(
            materials.emission_mode("lighting_ch1simple_wrad", f_on),
            ("rgb_map", 2408123936, 694459652, 0, (0.4, 0.8, 1.0)),
        )
        self.assertEqual(tuple(sh._emission_maps("lighting_ch1simple_wrad", f_on)), ((2408123936, 694459652, 0),))
        f_off = {
            materials.SIMPLE_RGB_MAP: Obj(value=False),
            materials.LIGHTING_EMISSION_COLOUR: Obj(value=col),
        }
        self.assertEqual(materials.emission_mode("lighting_ch1simple_wrad", f_off), ("scalar", (0.4, 0.8, 1.0)))
        self.assertEqual(tuple(sh._emission_maps("lighting_ch1simple_wrad", f_off)), ())
        # Missing switch or zero colour fails closed
        self.assertIsNone(
            materials.emission_mode("lighting_ch1simple_wrad", {materials.LIGHTING_EMISSION_COLOUR: Obj(value=col)})
        )
        self.assertIsNone(
            materials.emission_mode(
                "lighting_ch1simple_wrad",
                {
                    materials.SIMPLE_RGB_MAP: Obj(value=True),
                    materials.LIGHTING_EMISSION_COLOUR: Obj(value=(0, 0, 0, 1)),
                },
            )
        )

    def test_scalar_lighting_metal_and_lbk_modes(self):
        col = (0.2, 0.1, 0.0, 1.0)
        for shader in materials.SCALAR_LIGHTING_EMIT_SHADERS:
            self.assertEqual(
                materials.emission_mode(shader, {materials.LIGHTING_EMISSION_COLOUR: Obj(value=col)}),
                ("scalar", (1.0, 0.5, 0.0)),
            )
        en_on = {fh4_lamps.EMISSIVE_ENABLED: Obj(value=True)}
        en_off = {fh4_lamps.EMISSIVE_ENABLED: Obj(value=False)}
        for shader in materials.CH1_METAL_EMIT_SHADERS:
            f_sc = {**en_on, materials.EMIT_RGB_MAP: Obj(value=False), materials.METAL_EMISSION_COLOUR: Obj(value=col)}
            f_rgb = {**en_on, materials.EMIT_RGB_MAP: Obj(value=True)}
            self.assertEqual(materials.emission_mode(shader, f_sc), ("scalar", (1.0, 0.5, 0.0)))
            self.assertEqual(materials.emission_mode(shader, f_rgb), ("rgb_map", 1156339763, 763429556, 0, None))
            # Flip ONLY EMISSIVE_ENABLED to False or omit it -> fails closed (e.g. FOR_2_GT40_66, AST_DBR1_58)
            self.assertIsNone(materials.emission_mode(shader, {**f_sc, **en_off}))
            self.assertIsNone(materials.emission_mode(shader, {**f_rgb, **en_off}))
            self.assertIsNone(
                materials.emission_mode(
                    shader, {materials.EMIT_RGB_MAP: Obj(value=False), materials.METAL_EMISSION_COLOUR: Obj(value=col)}
                )
            )
            self.assertIsNone(materials.emission_mode(shader, {}))
        for shader in materials.CH2_METAL_EMIT_SHADERS:
            f_ch2 = {**en_on, materials.EMISSION_COLOUR: Obj(value=col)}
            self.assertEqual(materials.emission_mode(shader, f_ch2), ("scalar", (1.0, 0.5, 0.0)))
            self.assertIsNone(materials.emission_mode(shader, {**f_ch2, **en_off}))
            self.assertIsNone(materials.emission_mode(shader, {materials.EMISSION_COLOUR: Obj(value=col)}))
        for shader, ch in (("lbk_ch1normal_ch1illumination", 0), ("lbk_ch1normal_ch3illumination", 2)):
            f_lbk_sc = {
                **en_on,
                materials.EMIT_RGB_MAP: Obj(value=False),
                materials.METAL_EMISSION_COLOUR: Obj(value=col),
            }
            self.assertEqual(materials.emission_mode(shader, f_lbk_sc), ("scalar", (1.0, 0.5, 0.0)))
            self.assertIsNone(materials.emission_mode(shader, {**f_lbk_sc, **en_off}))
            for add_t4 in (False, True):
                f = {
                    **en_on,
                    materials.EMIT_RGB_MAP: Obj(value=True),
                    materials.LBK_ADD_EMIT_ENABLED: Obj(value=add_t4),
                }
                self.assertEqual(
                    materials.emission_mode(shader, f),
                    ("lbk_rgb", 1156339763, add_t4, materials.LBK_ADD_EMIT_MAP, materials.LBK_ADD_EMIT_TILING, ch),
                )
                self.assertIsNone(materials.emission_mode(shader, {**f, **en_off}))
            # Missing 1547525043 switch fails closed
            self.assertIsNone(materials.emission_mode(shader, {**en_on, materials.EMIT_RGB_MAP: Obj(value=True)}))
        # ch3_nonmetallightbuckets uses UV2 and has 0 active stock draws -> fails closed (None)
        self.assertIsNone(
            materials.emission_mode(
                "ch3_nonmetallightbuckets",
                {**en_on, materials.EMISSION_RGB_MAP: Obj(value=False), materials.EMISSION_COLOUR: Obj(value=col)},
            )
        )

    def test_glass_and_pattern_emission_modes_and_fail_closed_gates(self):
        # glm_ch2_illuminatingglass_ch1mask uses UV1 and rejects T8 switch != False
        base_glm = {
            fh4_lamps.EMISSIVE_ENABLED: Obj(value=True),
            materials.EMISSION_RGB_MAP: Obj(value=True),
            materials.GLASS_EMISSION_T8_SWITCH: Obj(value=False),
        }
        self.assertEqual(
            materials.emission_mode("glm_ch2_illuminatingglass_ch1mask", base_glm),
            ("rgb_map", 1156339763, 763429556, 1, None),
        )
        # Flip ONLY T8 switch to True -> fails closed
        bad_t8 = {**base_glm, materials.GLASS_EMISSION_T8_SWITCH: Obj(value=True)}
        self.assertIsNone(materials.emission_mode("glm_ch2_illuminatingglass_ch1mask", bad_t8))
        # Flip ONLY EMISSIVE_ENABLED to False -> fails closed on GLASS_EMISSIVE_SHADERS
        bad_en = {**base_glm, fh4_lamps.EMISSIVE_ENABLED: Obj(value=False)}
        self.assertIsNone(materials.emission_mode("glm_ch2_illuminatingglass_ch1mask", bad_en))
        # LIT_GLASS_SHADERS have no EMISSIVE_ENABLED gate (unconditional emission)
        self.assertEqual(
            materials.emission_mode(
                "lighting_gls_ch2norm_ch1patternmask",
                {
                    materials.EMISSION_RGB_MAP: Obj(value=False),
                    materials.EMISSION_COLOUR: Obj(value=(1.0, 0.5, 0.0, 1)),
                },
            ),
            ("scalar", (1.0, 0.5, 0.0)),
        )
        # PATTERN_GLASS_SHADERS: c0=(0,0,0) selects unit(c1); EMISSIVE_ENABLED=False fails closed
        pat_c1_only = {
            fh4_lamps.EMISSIVE_ENABLED: Obj(value=True),
            fh4_lamps.PATTERN_EMISSION_COLOURS[0]: Obj(value=(0.0, 0.0, 0.0, 1.0)),
            fh4_lamps.PATTERN_EMISSION_COLOURS[1]: Obj(value=(0.5, 0.25, 0.0, 1.0)),
        }
        self.assertEqual(
            materials.emission_mode("gls_ch1normmaskglossch2norm", pat_c1_only),
            ("scalar", (1.0, 0.5, 0.0)),
        )
        pat_disabled = {**pat_c1_only, fh4_lamps.EMISSIVE_ENABLED: Obj(value=False)}
        self.assertIsNone(materials.emission_mode("gls_ch1normmaskglossch2norm", pat_disabled))
        pat_two = {
            fh4_lamps.EMISSIVE_ENABLED: Obj(value=True),
            fh4_lamps.PATTERN_EMISSION_COLOURS[0]: Obj(value=(1.0, 0.0, 0.0, 1.0)),
            fh4_lamps.PATTERN_EMISSION_COLOURS[1]: Obj(value=(0.0, 0.0, 1.0, 1.0)),
        }
        self.assertEqual(
            materials.emission_mode("lighting_gls_2ch2maps_ch1lerp", pat_two),
            ("pattern_lerp", (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        )
        pat_zero = {
            fh4_lamps.EMISSIVE_ENABLED: Obj(value=True),
            fh4_lamps.PATTERN_EMISSION_COLOURS[0]: Obj(value=(0.0, 0.0, 0.0, 1.0)),
            fh4_lamps.PATTERN_EMISSION_COLOURS[1]: Obj(value=(0.0, 0.0, 0.0, 1.0)),
        }
        self.assertIsNone(materials.emission_mode("gls_ch1normmaskglossch2norm", pat_zero))


class DxgiLinearDecodeTests(unittest.TestCase):
    def test_unorm_vs_srgb_no_double_decode_and_bc4_zero_fill(self):
        # Raw byte 128 in RGBA8_UNORM (28) -> 128/255 linear; in RGBA8_UNORM_SRGB (29) -> sRGB^~2.2 (~0.2159)
        px = np.full((4, 4, 4), [128, 64, 255, 255], dtype=np.uint8)
        lin_unorm = sh._decode_lens_rgb_bytes(_rgba8_dds(px, fmt=28))
        lin_srgb = sh._decode_lens_rgb_bytes(_rgba8_dds(px, fmt=29))
        self.assertIsNotNone(lin_unorm)
        self.assertIsNotNone(lin_srgb)
        self.assertAlmostEqual(float(lin_unorm[0, 0, 0]), 128.0 / 255.0, places=6)
        self.assertAlmostEqual(float(lin_unorm[0, 0, 1]), 64.0 / 255.0, places=6)
        self.assertAlmostEqual(float(lin_unorm[0, 0, 2]), 1.0, places=6)
        self.assertAlmostEqual(float(lin_srgb[0, 0, 0]), ((128.0 / 255.0 + 0.055) / 1.055) ** 2.4, places=5)
        self.assertAlmostEqual(float(lin_srgb[0, 0, 1]), ((64.0 / 255.0 + 0.055) / 1.055) ** 2.4, places=5)
        self.assertAlmostEqual(float(lin_srgb[0, 0, 2]), 1.0, places=6)
        # BC4_UNORM (80): single red channel, G=0, B=0
        bc4 = sh._decode_lens_rgb_bytes(_bc4_dds(204, fmt=80))
        self.assertIsNotNone(bc4)
        self.assertAlmostEqual(float(bc4[0, 0, 0]), 204.0 / 255.0, places=6)
        self.assertEqual(float(bc4[0, 0, 1]), 0.0)
        self.assertEqual(float(bc4[0, 0, 2]), 0.0)

    def test_decode_lens_rgb_bytes_rejects_signed_float_truncated_and_bad_headers(self):
        # Verify positive twin succeeds before mutating to fail-closed cases
        good = _rgba8_dds(np.full((4, 4, 4), 200, dtype=np.uint8), fmt=28)
        self.assertIsNotNone(sh._decode_lens_rgb_bytes(good))
        self.assertIsNone(sh._decode_lens_rgb_bytes(_bc4_dds(128, fmt=81)))  # BC4_SNORM
        self.assertIsNone(sh._decode_lens_rgb_bytes(_rgba8_dds(np.zeros((4, 4, 4), np.uint8), fmt=95)))  # BC6H_UF16
        self.assertIsNone(sh._decode_lens_rgb_bytes(good[:-4]))  # truncated pixel data
        self.assertIsNone(sh._decode_lens_rgb_bytes(b"NOPE" + good[4:]))  # bad magic
        self.assertIsNone(sh._decode_lens_rgb_bytes(good[:84] + b"DXT5" + good[88:]))  # non-DX10
        self.assertIsNone(sh._decode_lens_rgb_bytes(None))


class PlanLampsAndChromaticityExtractionTests(unittest.TestCase):
    def test_xenon_rgb_map_preserves_blue_energy_and_s1_wrap_and_tiling(self):
        # Blue-white xenon gradient: R=64, G=128, B=255 in SRGB (DXGI 29) -> max_lin = 1.0 (not R_lin = 0.051!)
        # Left half bright blue-white, right half black; UV tiled 2x wraps via S1[1]
        img = np.zeros((4, 4, 4), dtype=np.uint8)
        img[:, :2, :] = [64, 128, 255, 255]
        dds_bytes = _rgba8_dds(img, fmt=29)
        mat = _lighting_mat(
            "lighting_ch1simple",
            {
                materials.SIMPLE_RGB_MAP: Obj(value=True),
                materials.EMIT_RGB_MAP: Obj(value=True),
                materials.LIGHTING_EMISSION_COLOUR: Obj(value=(1.0, 0.0, 0.0, 1.0)),  # ignored when use_rgb=True
                2408123936: Obj(path="xenon.dds"),
                694459652: Obj(value=(2.0, 1.0)),
            },
        )
        model, mesh = _quad_model(mat=mat)
        sheets = fh4.Sheets(_ns({"xenon.dds": dds_bytes}))
        sheets.plan_lamps({id(mat): [(model, mesh, mat, False, True)]})
        self.assertEqual(len(sheets.emissions), 1)
        _, _, _, _, chroma = sheets.emissions[0]
        r_lin = ((64.0 / 255.0 + 0.055) / 1.055) ** 2.4
        g_lin = ((128.0 / 255.0 + 0.055) / 1.055) ** 2.4
        self.assertAlmostEqual(chroma[0], r_lin, places=4)
        self.assertAlmostEqual(chroma[1], g_lin, places=4)
        self.assertAlmostEqual(chroma[2], 1.0, places=4)
        # Alpha channel carries max(T_lin.rgb) = 1.0 (255) on lit stripes, not red-only 0.051 (~13)!
        pos = sheets.lamp_cells[id(mat)][1]
        alpha = np.asarray(sheets.lamp_images[pos].getchannel("A"), dtype=np.float64) / 255.0
        self.assertGreater(alpha.max(), 0.99)
        self.assertAlmostEqual(alpha.mean(), 0.5, delta=0.06)

    def test_wrad_multiplies_rgb_map_by_emission_colour_and_skips_tex_when_switch_false(self):
        # White-cyan texture (128, 255, 255) UNORM * amber-tinted colour (1.0, 0.5, 0.0) -> (0.5, 0.5, 0.0) -> unit (1, 1, 0)
        img = np.full((4, 4, 4), [128, 255, 255, 255], dtype=np.uint8)
        mat = _lighting_mat(
            "lighting_ch1simple_wrad",
            {
                materials.SIMPLE_RGB_MAP: Obj(value=True),
                materials.LIGHTING_EMISSION_COLOUR: Obj(value=(1.0, 0.5, 0.0, 1.0)),
                2408123936: Obj(path="wrad.dds"),
                694459652: Obj(value=(1.0, 1.0)),
            },
        )
        model, mesh = _quad_model(mat=mat)
        sheets = fh4.Sheets(_ns({"wrad.dds": _rgba8_dds(img, fmt=28)}))
        sheets.plan_lamps({id(mat): [(model, mesh, mat, False, True)]})
        self.assertEqual(len(sheets.emissions), 1)
        chroma = sheets.emissions[0][4]
        self.assertAlmostEqual(chroma[0], 1.0, places=5)
        self.assertAlmostEqual(chroma[1], 127.5 / 128.0, places=5)
        self.assertAlmostEqual(chroma[2], 0.0, places=5)
        pos = sheets.lamp_cells[id(mat)][1]
        alpha = np.asarray(sheets.lamp_images[pos].getchannel("A"), dtype=np.float64) / 255.0
        # max(0.502*1.0, 1.0*0.5, 1.0*0.0) ~ 0.502
        self.assertAlmostEqual(alpha.mean(), 128.0 / 255.0, delta=0.02)

        # Flip ONLY 3755275132 to False -> T5[16] ignored, alpha stays 1.0, chroma = unit(1149437674) = (1, 0.5, 0)
        mat.params.parameters[materials.SIMPLE_RGB_MAP] = Obj(value=False)
        sheets2 = fh4.Sheets(_ns({"wrad.dds": _rgba8_dds(img, fmt=28)}))
        sheets2.plan_lamps({id(mat): [(model, mesh, mat, False, True)]})
        self.assertEqual(sheets2.emissions[0][4], (1.0, 0.5, 0.0))
        pos2 = sheets2.lamp_cells[id(mat)][1]
        alpha2 = np.asarray(sheets2.lamp_images[pos2].getchannel("A"), dtype=np.float64)
        self.assertEqual(int(alpha2.min()), 255)

    def test_lbk_rgb_combines_t6_and_t4_on_uv0_or_uv2_and_keeps_uniform_alpha(self):
        # T6 = pure blue (0, 0, 128) UNORM (~0, 0, 0.502); T4 = left-half green (0, 255, 0), right-half red (255, 0, 0)
        t6 = np.full((16, 16, 4), [0, 0, 128, 255], dtype=np.uint8)
        t4 = np.zeros((16, 16, 4), dtype=np.uint8)
        t4[:, :8, :] = [0, 255, 0, 255]
        t4[:, 8:, :] = [255, 0, 0, 255]
        # UV0 covers right half (red), UV2 covers left half (green), clear of the 1 px bilinear seam
        uv0 = [(0.6, 0.1), (0.9, 0.1), (0.9, 0.9), (0.6, 0.9)]
        uv2 = [(0.1, 0.1), (0.4, 0.1), (0.4, 0.9), (0.1, 0.9)]
        ns = _ns({"t6.dds": _rgba8_dds(t6, fmt=28), "t4.dds": _rgba8_dds(t4, fmt=28)})

        for shader, expect_r, expect_g in (
            ("lbk_ch1normal_ch1illumination", 1.0, 0.0),  # samples T4 at UV0 (red)
            ("lbk_ch1normal_ch3illumination", 0.0, 1.0),  # samples T4 at UV2 (green)
        ):
            with self.subTest(shader=shader):
                mat = _lighting_mat(
                    shader,
                    {
                        materials.EMIT_RGB_MAP: Obj(value=True),
                        materials.LBK_ADD_EMIT_ENABLED: Obj(value=True),
                        1156339763: Obj(path="t6.dds"),
                        materials.LBK_ADD_EMIT_MAP: Obj(path="t4.dds"),
                        materials.LBK_ADD_EMIT_TILING: Obj(value=(1.0, 1.0)),
                    },
                )
                model, mesh = _quad_model(uv0=uv0, uv2=uv2, mat=mat)
                sheets = fh4.Sheets(ns)
                sheets.plan_lamps({id(mat): [(model, mesh, mat, False, True)]})
                self.assertEqual(len(sheets.emissions), 1)
                c = sheets.emissions[0][4]
                self.assertAlmostEqual(c[0], expect_r, places=3)
                self.assertAlmostEqual(c[1], expect_g, places=3)
                self.assertAlmostEqual(c[2], 128.0 / 255.0, places=2)
                # LBK additive T6 keeps uniform alpha = 255
                pos = sheets.lamp_cells[id(mat)][1]
                alpha = np.asarray(sheets.lamp_images[pos].getchannel("A"), dtype=np.uint8)
                self.assertEqual(int(alpha.min()), 255)

        # With 1547525043=False, T4 is ignored -> pure blue (0, 0, 1)
        mat_no_t4 = _lighting_mat(
            "lbk_ch1normal_ch1illumination",
            {
                materials.EMIT_RGB_MAP: Obj(value=True),
                materials.LBK_ADD_EMIT_ENABLED: Obj(value=False),
                1156339763: Obj(path="t6.dds"),
                materials.LBK_ADD_EMIT_MAP: Obj(path="t4.dds"),
                materials.LBK_ADD_EMIT_TILING: Obj(value=(1.0, 1.0)),
            },
        )
        model, mesh = _quad_model(uv0=uv0, mat=mat_no_t4)
        sheets = fh4.Sheets(ns)
        sheets.plan_lamps({id(mat_no_t4): [(model, mesh, mat_no_t4, False, True)]})
        self.assertEqual(sheets.emissions[0][4], (0.0, 0.0, 1.0))

    def test_glm_ch2_uses_uv1_for_rgb_map_alpha_and_chromaticity(self):
        # Left half blue, right half red; UV0 covers right half (red), UV1 covers left half (blue)!
        img = np.zeros((16, 16, 4), dtype=np.uint8)
        img[:, :8, :] = [0, 0, 255, 255]
        img[:, 8:, :] = [255, 0, 0, 255]
        mat = _gls_mat(
            {
                materials.EMISSION_RGB_MAP: Obj(value=True),
                materials.GLASS_EMISSION_T8_SWITCH: Obj(value=False),
                1156339763: Obj(path="ch2.dds"),
                763429556: Obj(value=(1.0, 1.0)),
            },
            shader="glm_ch2_illuminatingglass_ch1mask",
        )
        uv0 = [(0.6, 0.1), (0.9, 0.1), (0.9, 0.9), (0.6, 0.9)]
        uv1 = [(0.1, 0.1), (0.4, 0.1), (0.4, 0.9), (0.1, 0.9)]
        model, mesh = _quad_model(uv0=uv0, uv1=uv1, mat=mat)
        sheets = fh4.Sheets(_ns({"ch2.dds": _rgba8_dds(img, fmt=28)}))
        sheets.plan_lamps({id(mat): [(model, mesh, mat, True, True)]})
        self.assertEqual(len(sheets.emissions), 1)
        c = sheets.emissions[0][4]
        self.assertAlmostEqual(c[0], 0.0, places=3)
        self.assertAlmostEqual(c[2], 1.0, places=3)

    def test_pattern_lerp_weights_colours_by_t_mask(self):
        # c0=(1,0,0), c1=(0,0,1), T_mask.r = 128/255 (~0.502) -> lerp ~ (0.498, 0, 0.502) -> unit ~ (0.992, 0, 1.0)
        mask_dds = _bc4_dds(128, fmt=80)
        mat = Obj(
            name="pat",
            params=Obj(
                shader_name="gls_ch1normmaskglossch2norm",
                parameters={
                    materials.PATTERN_TINT: Obj(value=(1.0, 1.0, 1.0, 1.0)),
                    materials.PATTERN_TINT_2: Obj(value=(1.0, 1.0, 1.0, 1.0)),
                    materials.PATTERN_MASK_ENABLED: Obj(value=False),
                    materials.PATTERN_MASK: Obj(path="mask.dds"),
                    fh4_lamps.EMISSIVE_ENABLED: Obj(value=True),
                    fh4_lamps.PATTERN_EMISSION_COLOURS[0]: Obj(value=(1.0, 0.0, 0.0, 1.0)),
                    fh4_lamps.PATTERN_EMISSION_COLOURS[1]: Obj(value=(0.0, 0.0, 1.0, 1.0)),
                },
            ),
        )
        model, mesh = _quad_model(mat=mat)
        sheets = fh4.Sheets(_ns({"mask.dds": mask_dds}))
        sheets.plan_lamps({id(mat): [(model, mesh, mat, True, True)]})
        self.assertEqual(len(sheets.emissions), 1)
        c = sheets.emissions[0][4]
        self.assertAlmostEqual(c[0], (1.0 - 128.0 / 255.0) / (128.0 / 255.0), places=2)
        self.assertAlmostEqual(c[1], 0.0, places=5)
        self.assertAlmostEqual(c[2], 1.0, places=5)

    def test_collect_lamp_admits_active_non_lens_gls_and_rejects_disabled_or_passive(self):
        # Active non-lens gls_ch1glossopacityemissive bulb enters plan_lamps, populates emissions, NOT backings
        bulb = _gls_mat({fh4_lamps.GLASS_EMISSION_COLOUR: Obj(value=(0.74, 0.82, 1.0, 1.0))}, name="gls_lightbulb")
        model, mesh = _quad_model(mat=bulb, part_name="headlightlbulbs")
        sheets = fh4.Sheets(_ns())
        lamps = defaultdict(list)
        sh._collect_lamp(lamps, "PrimaryLights", "headlightlbulbs", bulb, model, mesh, sheets)
        self.assertIn(id(bulb), lamps)
        sheets.plan_lamps(lamps)
        self.assertEqual(sheets.backings, [])
        self.assertEqual(len(sheets.emissions), 1)
        self.assertAlmostEqual(sheets.emissions[0][4][2], 1.0, places=5)

        # Disabled EMISSIVE_ENABLED=False on non-lens gls_ch1normmaskglossch2norm (e.g. BMW_M1_81) is NOT admitted
        pat_off = Obj(
            name="turnSignal",
            params=Obj(
                shader_name="gls_ch1normmaskglossch2norm",
                parameters={
                    materials.PATTERN_TINT: Obj(value=(1.0, 0.36, 0.0, 1.0)),
                    fh4_lamps.EMISSIVE_ENABLED: Obj(value=False),
                    fh4_lamps.PATTERN_EMISSION_COLOURS[0]: Obj(value=(1.0, 0.0, 0.0, 1.0)),
                    fh4_lamps.PATTERN_EMISSION_COLOURS[1]: Obj(value=(1.0, 1.0, 1.0, 1.0)),
                },
            ),
        )
        lamps_off = defaultdict(list)
        sh._collect_lamp(lamps_off, "SecondaryLights", "glassltl", pat_off, model, mesh, sheets)
        self.assertNotIn(id(pat_off), lamps_off)

        # Passive fh4_reflector (active=False) never appends to sheets.emissions
        refl = _lighting_mat(
            "lighting_ch1normlite_ch1mask",
            {
                fh4_lamps.LIGHT_OFFSET: Obj(type=4, value=70),
                materials.LIGHTING_EMISSION_COLOUR: Obj(value=(1.0, 0.5, 0.0, 1.0)),
            },
            name="housing",
        )
        sheets_refl = fh4.Sheets(_ns())
        sheets_refl.plan_lamps({id(refl): [(model, mesh, refl, False, False)]})
        self.assertEqual(len(sheets_refl.backings), 1)
        self.assertEqual(sheets_refl.emissions, [])

    def test_shared_mat_non_lights_draw_uses_swatch_not_lamp_cell(self):
        # Shared id(mat) between an active LIGHTS draw (lamp=True) and a non-LIGHTS dsf_trim_art
        # draw (lamp=False, e.g. part=damage on HUM_H1Alpha_06 / MAZ_MX5_16 / MCL_650S_15 / TOY_2000GT_69):
        # LIGHTS draw must sample lamp_cells while dsf_trim_art must stay in solid swatch cells.
        mat = _gls_mat(
            {
                materials.GLASS_TINT: Obj(value=(1.0, 0.013, 0.003, 1.0)),
                fh4_lamps.GLASS_EMISSION_COLOUR: Obj(value=(0.74, 0.82, 1.0, 1.0)),
            },
            name="gls_shared",
        )
        model_l, mesh_l = _quad_model(mat=mat, part_name="headlightlbulbs")
        model_d, mesh_d = _quad_model(mat=mat, part_name="damage")
        sheets = fh4.Sheets(_ns())
        sheets.plan_lamps({id(mat): [(model_l, mesh_l, mat, False, True)]})
        self.assertIn(id(mat), sheets.lamp_cells)

        # Through mesh_data (matching parts.py's lamp=fm.classify(tech) == (fm.TEXTURED, fm.LIGHTS)):
        _, verts_l, _, _ = fh4_mesh.mesh_data(model_l, mesh_l, mat, "headlightlbulbs", 0.0, sheets, lamp=True)
        _, verts_d, _, _ = fh4_mesh.mesh_data(model_d, mesh_d, mat, "damage", 0.0, sheets, lamp=False)
        uv_l = np.asarray(verts_l._arrays[2])
        uv_d = np.asarray(verts_d._arrays[2])

        # Lamp cell sits at top of Lights (y < 0.5); solid swatches sit in the bottom swatch strip (y >= 0.75)
        self.assertTrue((uv_l[:, 1] < 0.5).all(), f"LIGHTS UV expected in lamp_cells, got {uv_l}")
        self.assertTrue((uv_d[:, 1] >= 0.75).all(), f"dsf_trim_art UV expected in swatch strip, got {uv_d}")
        self.assertTrue(sheets.cells, "dsf_trim_art draw should allocate a solid swatch cell")

    def test_plan_lamps_mixed_lens_false_then_true_aggregates_lens_true(self):
        # Mixed [False, True] lens entries sharing id(mat) (e.g. BMW_M5_09 gls_ML_CH1_Custom L & R)
        # must aggregate lens=True so the cell keeps its lens colour map and never registers as a backing.
        mask_dds = _bc4_dds(200, fmt=80)
        mat = Obj(
            name="gls_ML_CH1_Custom",
            params=Obj(
                shader_name="glm_ch1_illuminatingglass_ch1mask",
                parameters={
                    materials.GLASS_TINT: Obj(value=(1.0, 0.0, 0.0, 1.0)),
                    materials.LENS_MASK_ENABLED: Obj(value=True),
                    materials.LENS_MASK: Obj(path="lmask.dds"),
                    materials.LENS_MIN: Obj(value=0.0),
                    materials.LENS_TILING: Obj(value=(1.0, 1.0)),
                    1391041955: Obj(value=0.8),
                    fh4_lamps.EMISSIVE_ENABLED: Obj(type=3, value=True),
                    fh4_lamps.EMISSIVE_OFFSET: Obj(type=4, value=13),
                    fh4_lamps.GLASS_EMISSION_RGB_MAP: Obj(type=3, value=False),
                    fh4_lamps.GLASS_EMISSION_COLOUR: Obj(type=1, value=(0.74, 0.82, 1.0, 1.0)),
                },
            ),
        )
        m0, mesh0 = _quad_model(mat=mat, part_name="headlightl")
        m1, mesh1 = _quad_model(mat=mat, part_name="glasslhl")
        sheets = fh4.Sheets(_ns({"lmask.dds": mask_dds}))
        sheets.plan_lamps({id(mat): [(m0, mesh0, mat, False, True), (m1, mesh1, mat, True, True)]})
        self.assertEqual(sheets.backings, [])
        self.assertEqual(len(sheets.emissions), 1)
        # Lens mask (200/255 * red tint) baked into cell RGB (rather than solid full red 255)
        pos = sheets.lamp_cells[id(mat)][1]
        r_mean = float(np.asarray(sheets.lamp_images[pos].getchannel("R"), dtype=np.float64).mean())
        self.assertLess(r_mean, 240.0)
        self.assertGreater(r_mean, 200.0)

    def test_fail_closed_rgb_map_missing_corrupt_signed_or_bad_tiling(self):
        good_dds = _rgba8_dds(np.full((4, 4, 4), [64, 128, 255, 255], dtype=np.uint8), fmt=28)
        base_fields = {
            materials.SIMPLE_RGB_MAP: Obj(value=True),
            materials.EMIT_RGB_MAP: Obj(value=True),
            2408123936: Obj(path="emit.dds"),
            694459652: Obj(value=(1.0, 1.0)),
        }
        model, mesh = _quad_model()
        # Positive twin confirms fixture works
        mat_ok = _lighting_mat("lighting_ch1simple", dict(base_fields))
        s_ok = fh4.Sheets(_ns({"emit.dds": good_dds}))
        s_ok.plan_lamps({id(mat_ok): [(model, mesh, mat_ok, False, True)]})
        self.assertEqual(len(s_ok.emissions), 1)

        # Negative cases: missing texture, BC4_SNORM (81), corrupt bytes, NaN tiling, bool tiling
        for label, tex_map, tiling in (
            ("missing", {}, (1.0, 1.0)),
            ("signed_bc4", {"emit.dds": _bc4_dds(128, fmt=81)}, (1.0, 1.0)),
            ("corrupt", {"emit.dds": b"DDS junk"}, (1.0, 1.0)),
            ("nan_tiling", {"emit.dds": good_dds}, (math.nan, 1.0)),
            ("bool_tiling", {"emit.dds": good_dds}, (True, 1.0)),
            ("bad_len_tiling", {"emit.dds": good_dds}, (1.0,)),
        ):
            with self.subTest(case=label):
                f = {**base_fields, 694459652: Obj(value=tiling)}
                mat = _lighting_mat("lighting_ch1simple", f)
                s = fh4.Sheets(_ns(tex_map))
                s.plan_lamps({id(mat): [(model, mesh, mat, False, True)]})
                self.assertEqual(s.emissions, [])


class ChromaticityPlumbingTests(unittest.TestCase):
    def test_apply_fh4_chromaticity_peak_preserving_and_fail_closed(self):
        # Two-state tail spec behind red lens: max(glow) = 1.5, max(run) = 0.4
        base = ls.backing_spec("taillight2S", {}, fm4=False, dsf_type=0x18, dsf_colour=lights.RED)
        self.assertEqual(base.glow_rgb_lin, (1.5, 0.0, 0.0))
        self.assertEqual(base.glow_run_rgb_lin, (0.4, 0.0, 0.0))
        warm = (1.0, 0.676, 0.424)
        scaled = ls.apply_fh4_chromaticity(base, warm)
        self.assertEqual(scaled.glow_rgb_lin, (1.5, round(1.5 * 0.676, 5), round(1.5 * 0.424, 5)))
        self.assertEqual(scaled.glow_run_rgb_lin, (0.4, round(0.4 * 0.676, 5), round(0.4 * 0.424, 5)))
        self.assertEqual(max(scaled.glow_rgb_lin), max(base.glow_rgb_lin))
        self.assertEqual(max(scaled.glow_run_rgb_lin), max(base.glow_run_rgb_lin))

        # Headlamp blue-white xenon preserves max(oldhead) = 10.0 on blue channel
        head = ls.backing_spec("oldhead", {}, fm4=False, dsf_type=0x01, dsf_colour=lights.WHITE)
        xenon = ls.apply_fh4_chromaticity(head, (0.742, 0.820, 1.0))
        self.assertEqual(xenon.glow_rgb_lin, (7.42, 8.2, 10.0))

        # Fail-closed on mask_mode == 3 (white_brake)
        wb = ls.backing_spec("white_brake", {}, fm4=False, dsf_type=0x02, dsf_colour=lights.RED)
        self.assertEqual(wb.mask_mode, 3)
        self.assertEqual(ls.apply_fh4_chromaticity(wb, (0.5, 0.8, 1.0)), wb)

        # Fail-closed on invalid chromaticity vectors
        for bad in ((0.0, 0.0, 0.0), (-0.1, 1.0, 1.0), (math.nan, 1.0, 1.0), (True, 1.0, 1.0), (1.0, 1.0), None):
            with self.subTest(bad=repr(bad)):
                self.assertEqual(ls.apply_fh4_chromaticity(head, bad), head)

    def test_scene_sheets_optics_emission_and_cover_cross_term_plumbing(self):
        # End-to-end: SceneSheets.emissions -> Texturing._collect_backing -> plan_backing_specs -> cover cross-term
        sheet = fm.SceneSheets(
            rgba=b"\0" * 16,
            lights=b"\0" * 16,
            backings=((0.0, 0.0, 0.25, 0.25, (True, 0.85)),),
            emissions=((0.0, 0.0, 0.25, 0.25, (0.74, 0.82, 1.0)),),
        )
        self.assertEqual(sheet.emission((0.05, 0.05, 0.2, 0.2)), (0.74, 0.82, 1.0))
        self.assertIsNone(sheet.emission((0.5, 0.5, 0.6, 0.6)))
        self.assertIsNone(sheet.emission((0.0, 0.0, 0.5, 0.5)))

        tex = Texturing(Path("__nonexistent_fh4_dir__"), native_optics=True)
        tex._reset_native_optics_state()
        sub = Obj(lod=0, material="oldhead", triangles=lambda: [(0, 1, 2)])
        section = Obj(name="body", subsections=[sub])
        mat_obj = Obj(technique="oldhead", bounds=(0.05, 0.05, 0.2, 0.2))
        tex._collect_backing(id(sub), mat_obj, {}, sheet)
        self.assertEqual(tex.fh4_emissions[id(sub)], (0.74, 0.82, 1.0))
        self.assertEqual(tex.fh4_backings[id(sub)], (True, 0.85))

        slot = Obj(type=0x01, colour=lights.WHITE)
        lamps = Obj(
            slots=[(0, 0, slot)],
            lamps={0: Obj(light_id=0, function="head", side="L", front=True)},
            emit_light_map=lambda _sub: {0: 1},
        )
        b_specs, _, b_map, _, _ = tex.plan_backing_specs([section], lamps)
        spec = b_specs[b_map[id(sub)]]
        self.assertEqual(spec.glow_rgb_lin, (7.4, 8.2, 10.0))
        self.assertEqual(spec.fh4_pbr, (True, 0.85))

        # Cover cross-term channel colour inherits scaled spec.glow_rgb_lin directly
        channels, _ = Texturing._resolve_v4_cover_channels({"head": [(1, "L", spec, 1.0)]}, {"head": 0})
        self.assertEqual(channels.col0, (7.4, 8.2, 10.0))

    def test_mock_sheets_compatibility_fails_closed(self):
        # Unit tests passing Mock() as sheets must never crash or corrupt specs
        tex = Texturing(Path("__nonexistent_fh4_dir__"), native_optics=True)
        tex._reset_native_optics_state()
        sub = Obj(lod=0, material="oldhead", triangles=lambda: [(0, 1, 2)])
        mat_obj = Obj(technique="oldhead", bounds=(0.05, 0.05, 0.2, 0.2))
        tex._collect_backing(id(sub), mat_obj, {}, Mock())
        self.assertEqual(tex.fh4_emissions, {})


if __name__ == "__main__":
    unittest.main()
