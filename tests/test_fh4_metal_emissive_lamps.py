"""Offline unit tests for (int_)m_ch{1,2}normglossalphaemissive metallic IBL & masks (#1244 PR D)."""

from __future__ import annotations

import math
import struct
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import numpy as np

from dsfforza.convert import fh4, fh4_emblems, fh4_lamps, paint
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


def _metal_mat(
    shader: str,
    *,
    em_en: object = True,
    mapped: object = False,
    lerp: object = False,
    glerp: object = False,
    rgb_sw: object = False,
    c1: object = (1.0, 1.0, 1.0, 1.0),
    c2: object = (0.549585, 0.556114, 0.554256, 1.0),
    gloss: object = 0.948,
    em_col: object = (0.624, 0.178, 0.0, 1.0),
    em_tex: str | None = None,
    tiling: tuple[object, object] = (1.0, 1.0),
    eo: int = 13,
    name: str = "LBK_smoothChrome_custom_Turn",
) -> Obj:
    ch1 = shader in materials.METAL_EMISSIVE_CH1_SHADERS
    fields = {
        fh4_lamps.EMISSIVE_ENABLED: Obj(type=3, value=em_en),
        fh4_lamps.EMISSIVE_OFFSET: Obj(type=4, value=eo),
        fh4_lamps.EMISSION_GAIN: Obj(type=2, value=1.0),
        fh4_lamps.GLASS_EMISSION_GAINS[1]: Obj(type=2, value=16.0),
        (fh4_emblems.DIFFUSE_MAP if ch1 else fh4_emblems.CH2_DIFFUSE): Obj(type=3, value=mapped),
        (fh4_emblems.LERP if ch1 else fh4_emblems.CH2_LERP): Obj(type=3, value=lerp),
        (materials.METAL_CH1_GLOSS_LERP if ch1 else materials.METAL_CH2_GLOSS_LERP): Obj(type=3, value=glerp),
        fh4_emblems.COLOUR: Obj(type=1, value=c1),
        fh4_emblems.MULTIPLIER: Obj(type=0, value=c2),
        materials.RAD_DIFFNORM_GLOSS: Obj(type=2, value=gloss),
        (materials.METAL_EMISSION_COLOUR if ch1 else materials.EMISSION_COLOUR): Obj(type=1, value=em_col),
    }
    if ch1:
        fields[materials.EMIT_RGB_MAP] = Obj(type=3, value=rgb_sw)
        fields[763429556] = Obj(type=11, value=tiling)
    else:
        fields[fh4_emblems.CH2_TILING[0]] = Obj(type=2, value=tiling[0])
        fields[fh4_emblems.CH2_TILING[1]] = Obj(type=2, value=tiling[1])
    if em_tex is not None:
        fields[1156339763] = Obj(type=6, path=em_tex)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


def _quad_model(
    *,
    uv0: list[tuple[float, float]] | None = None,
    uv1: list[tuple[float, float]] | None = None,
    has_uv0: bool = True,
    has_uv1: bool = False,
    tr0: tuple[tuple[float, float], tuple[float, float]] | None = ((0.0, 1.0), (0.0, 1.0)),
    tr1: tuple[tuple[float, float], tuple[float, float]] | None = ((0.0, 1.0), (0.0, 1.0)),
    mat=None,
    part_name: str = "headlightl",
):
    u0 = uv0 if uv0 is not None else [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    u1 = uv1 if uv1 is not None else [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    uvs = [u0 if has_uv0 else [(0.0, 0.0)] * 4]
    if has_uv1 or uv1 is not None:
        uvs.append(u1)
    elements = {}
    if has_uv0:
        elements["TEXCOORD0"] = Obj(format=35)
    if has_uv1:
        elements["TEXCOORD1"] = Obj(format=35)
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
        render_pass=0x11,
        vertex_layout_id=0,
        uv_transforms=[tr0 if has_uv0 else None, tr1 if has_uv1 else None],
        base_vertex_location=0,
        start_index_location=0,
        index_count=6,
    )
    model = Obj(
        materials=[mat] if mat is not None else [],
        meshes=[mesh],
        vertex_layouts=[Obj(elements=elements)],
        uvs=uvs,
        draw_groups=1,
        process_mesh=lambda _mesh: (None, faces, xyz, nrm, 0, None),
    )
    return model, mesh


class MetalEmissivePbrTests(unittest.TestCase):
    def test_all_four_shaders_decode_metallic_f0_and_gloss_and_preserve_non_lamp_swatch(self):
        for shader in sorted(materials.METAL_EMISSIVE_SHADERS):
            with self.subTest(shader=shader):
                mat = _metal_mat(
                    shader,
                    c1=(0.9, 0.8, 0.5, 1.0),
                    c2=(0.5, 0.5, 0.5, 1.0),
                    gloss=0.875,
                    em_col=(0.624, 0.178, 0.0, 1.0),
                )
                expected_f0 = (0.45, 0.4, 0.25)
                expected_rgb = materials.srgb_tint_rgb(expected_f0)
                self.assertEqual(materials.backing_pbr(mat.params), (True, 0.875))
                self.assertEqual(materials.reflector_f0(shader, mat.params.parameters), expected_f0)
                # Active lamp swatch encodes metallic F0, never emission colour 3272132913.
                self.assertEqual(fh4.swatch(_ns(), mat, lamp=True), expected_rgb)
                self.assertEqual(fh4.swatch({}, mat, lamp=True), expected_rgb)
                # Non-lamp CH1 swatch preserves existing behaviour (does not hijack non-LIGHTS draws).
                if shader in materials.METAL_EMISSIVE_CH1_SHADERS:
                    em_srgb = materials.srgb_tint_rgb((0.624, 0.178, 0.0))
                    self.assertEqual(fh4.swatch(_ns(), mat), em_srgb)

    def test_emissive_enabled_false_gate_exterior_vs_interior(self):
        # Positive twins succeed first
        for shader in sorted(materials.METAL_EMISSIVE_SHADERS):
            ok = _metal_mat(shader, em_en=True, em_tex="mask.dds")
            self.assertEqual(materials.backing_pbr(ok.params), (True, 0.948))
            self.assertEqual(len(list(sh._emission_maps(shader, ok.params.parameters))), 1)
            self.assertIsNotNone(materials.emission_mode(shader, ok.params.parameters))

        # Exterior m_ch{1,2} with EMISSIVE_ENABLED=False enter unsupported 3-channel T17[27] branch -> fail closed
        for shader in sorted(materials.METAL_EMISSIVE_EXTERIOR_SHADERS):
            with self.subTest(exterior_off=shader):
                off = _metal_mat(shader, em_en=False, em_tex="mask.dds")
                self.assertIsNone(materials.backing_pbr(off.params))
                self.assertIsNone(materials.reflector_f0(shader, off.params.parameters))
                self.assertIsNone(fh4.swatch(_ns(), off, lamp=True))
                self.assertEqual(list(sh._emission_maps(shader, off.params.parameters)), [])
                self.assertIsNone(materials.emission_mode(shader, off.params.parameters))

        # Interior int_m_ch{1,2} with EMISSIVE_ENABLED=False evaluate zero emission (unlit metal IBL),
        # baking alpha=0 in plan_lamps() so FORZA_FH4LampBacking suppresses default slot glow while
        # _emission_maps and emission_mode strictly fail closed (never bake unused mask).
        bc4 = _bc4_dds(200, fmt=80)
        for shader in ("int_m_ch1normglossalphaemissive", "int_m_ch2normglossalphaemissive"):
            with self.subTest(interior_off=shader):
                off = _metal_mat(shader, em_en=False, em_tex="mask.dds", gloss=0.9875)
                self.assertEqual(materials.backing_pbr(off.params), (True, 0.9875))
                self.assertIsNotNone(materials.reflector_f0(shader, off.params.parameters))
                self.assertEqual(fh4.swatch(_ns(), off, lamp=True), (196, 197, 196))
                self.assertEqual(list(sh._emission_maps(shader, off.params.parameters)), [])
                self.assertIsNone(materials.emission_mode(shader, off.params.parameters))
                is_ch2 = shader in materials.METAL_EMISSIVE_CH2_SHADERS
                model, mesh = _quad_model(has_uv0=not is_ch2, has_uv1=is_ch2, mat=off)
                sheets = fh4.Sheets(_ns({"mask.dds": bc4}))
                sheets.plan_lamps({id(off): [(model, mesh, off, False, True)]})
                self.assertEqual(len(sheets.backings), 1)
                self.assertEqual(sheets.backings[0][4], (True, 0.9875))
                self.assertEqual(len(sheets.emissions), 0)
                win, pos, _ = sheets.lamp_cells[id(off)]
                self.assertIsNone(win)
                cell_img = sheets.lamp_images[pos]
                self.assertEqual(cell_img.getpixel((0, 0)), (196, 197, 196, 0))

        # Missing or non-bool EMISSIVE_ENABLED fails closed on all four shaders
        for shader in sorted(materials.METAL_EMISSIVE_SHADERS):
            for bad in (1, 0, "true", None):
                m = _metal_mat(shader, em_en=bad)
                self.assertIsNone(materials.backing_pbr(m.params))
                self.assertIsNone(materials.reflector_f0(shader, m.params.parameters))
                self.assertEqual(list(sh._emission_maps(shader, m.params.parameters)), [])
            m_missing = _metal_mat(shader)
            del m_missing.params.parameters[fh4_lamps.EMISSIVE_ENABLED]
            self.assertIsNone(materials.backing_pbr(m_missing.params))
            self.assertIsNone(materials.reflector_f0(shader, m_missing.params.parameters))

    def test_backing_technique_never_promotes_non_lights_metal_emissive(self):
        for shader in sorted(materials.METAL_EMISSIVE_SHADERS):
            with self.subTest(shader=shader):
                mat = _metal_mat(shader, em_en=True, name="chassis_metal")
                self.assertEqual(materials.backing_pbr(mat.params), (True, 0.948))
                for non_lamp in ("dsf_trim_art", "chrome", "interior", "black_glass", None):
                    self.assertEqual(materials.backing_technique(non_lamp, mat.params), non_lamp)
                for lamp_role in ("oldhead", "indicator_left", "drlwhite", "taillight2S", "reverse_light", "fogred"):
                    self.assertEqual(materials.backing_technique(lamp_role, mat.params), lamp_role)

    def test_fail_closed_negative_switches_gloss_vectors_and_marker_offset(self):
        for shader in sorted(materials.METAL_EMISSIVE_SHADERS):
            with self.subTest(shader=shader):
                # Positive twin passes first
                ok = _metal_mat(shader)
                self.assertEqual(materials.backing_pbr(ok.params), (True, 0.948))

                # 1. Mapped / lerp / glerp True or non-bool or missing
                for bad_sw in (True, 0, 1, None):
                    self.assertIsNone(materials.backing_pbr(_metal_mat(shader, mapped=bad_sw).params))
                    self.assertIsNone(materials.backing_pbr(_metal_mat(shader, lerp=bad_sw).params))
                    self.assertIsNone(materials.backing_pbr(_metal_mat(shader, glerp=bad_sw).params))
                ch1 = shader in materials.METAL_EMISSIVE_CH1_SHADERS
                for key in (
                    fh4_emblems.DIFFUSE_MAP if ch1 else fh4_emblems.CH2_DIFFUSE,
                    fh4_emblems.LERP if ch1 else fh4_emblems.CH2_LERP,
                    materials.METAL_CH1_GLOSS_LERP if ch1 else materials.METAL_CH2_GLOSS_LERP,
                ):
                    m = _metal_mat(shader)
                    del m.params.parameters[key]
                    self.assertIsNone(materials.backing_pbr(m.params))

                # 2. Invalid gloss (NaN, inf, negative, >1, bool, missing)
                for bad_gloss in (math.nan, math.inf, -0.01, 1.01, True, False, None):
                    self.assertIsNone(materials.backing_pbr(_metal_mat(shader, gloss=bad_gloss).params))

                # 3. Invalid C1 / C2 vectors
                for bad_vec in (
                    (-0.1, 0.5, 0.5, 1.0),
                    (math.nan, 0.5, 0.5, 1.0),
                    (math.inf, 0.5, 0.5, 1.0),
                    (True, 0.5, 0.5, 1.0),
                    (0.5, 0.5),
                    None,
                ):
                    self.assertIsNone(materials.backing_pbr(_metal_mat(shader, c1=bad_vec).params))
                    self.assertIsNone(materials.backing_pbr(_metal_mat(shader, c2=bad_vec).params))
                    self.assertIsNone(fh4.swatch(_ns(), _metal_mat(shader, c1=bad_vec), lamp=True))

                # 4. Offset_MarkerLight (72) remains excluded
                self.assertIsNone(materials.backing_pbr(_metal_mat(shader, eo=72).params))


class MetalEmissivePlanLampsAndUvChannelTests(unittest.TestCase):
    def test_ch1_uv0_emission_mask_srgb_unorm_and_rgb_map_composition(self):
        # Left half bright (200), right half dark (0) in DXGI 29 (SRGB)
        img = np.zeros((16, 16, 4), dtype=np.uint8)
        img[:, :8, :] = [64, 128, 255, 255]
        srgb_dds = _rgba8_dds(img, fmt=29)
        unorm_dds = _rgba8_dds(img, fmt=28)

        # Scalar mode (128760095=False): samples hardware-linear R channel
        m_sc = _metal_mat(
            "m_ch1normglossalphaemissive",
            rgb_sw=False,
            em_tex="mask_srgb.dds",
            tiling=(2.0, 1.0),
            em_col=(1.0, 0.25, 0.0, 1.0),
            gloss=0.88,
        )
        model, mesh = _quad_model(has_uv0=True, has_uv1=False, mat=m_sc)
        sheets = fh4.Sheets(_ns({"mask_srgb.dds": srgb_dds}))
        sheets.plan_lamps({id(m_sc): [(model, mesh, m_sc, False, True)]})
        self.assertEqual(len(sheets.backings), 1)
        self.assertEqual(sheets.backings[0][4], (True, 0.88))
        self.assertEqual(sheets.emissions[0][4], (1.0, 0.25, 0.0))
        self.assertNotIn(id(m_sc), sheets.lamp_uv_channels)
        win, pos, _ = sheets.lamp_cells[id(m_sc)]
        self.assertIsNotNone(win)
        cell_img = sheets.lamp_images[pos]
        # RGB carries metallic F0 (196, 197, 196), NOT orange emission colour!
        self.assertEqual(cell_img.getpixel((0, 0))[:3], (196, 197, 196))
        alpha = np.asarray(cell_img.getchannel("A"), dtype=np.float64) / 255.0
        r_lin = paint.srgb_to_linear(64.0 / 255.0)
        self.assertAlmostEqual(alpha.max(), r_lin, delta=0.02)
        self.assertAlmostEqual(alpha.min(), 0.0, delta=0.01)

        # RGB-map mode on int_m_ch1 (128760095=True, e.g. MAZ_MX5_05): alpha = max(T_lin.rgb) = 1.0 on bright half
        m_rgb = _metal_mat(
            "int_m_ch1normglossalphaemissive",
            rgb_sw=True,
            em_tex="mask_unorm.dds",
            tiling=(1.0, 1.0),
            gloss=0.95,
        )
        model2, mesh2 = _quad_model(has_uv0=True, has_uv1=False, mat=m_rgb)
        sheets2 = fh4.Sheets(_ns({"mask_unorm.dds": unorm_dds}))
        sheets2.plan_lamps({id(m_rgb): [(model2, mesh2, m_rgb, False, True)]})
        self.assertEqual(sheets2.backings[0][4], (True, 0.95))
        c = sheets2.emissions[0][4]
        self.assertAlmostEqual(c[0], 64.0 / 255.0, places=3)
        self.assertAlmostEqual(c[1], 128.0 / 255.0, places=3)
        self.assertAlmostEqual(c[2], 1.0, places=3)
        pos2 = sheets2.lamp_cells[id(m_rgb)][1]
        self.assertEqual(sheets2.lamp_images[pos2].getpixel((0, 0))[:3], (196, 197, 196))
        alpha2 = np.asarray(sheets2.lamp_images[pos2].getchannel("A"), dtype=np.float64) / 255.0
        self.assertGreater(alpha2.max(), 0.99)
        self.assertAlmostEqual(alpha2.mean(), 0.5, delta=0.08)

    def test_ch2_absent_uv0_samples_uv1_with_split_tiling_and_mesh_data_maps_uv1(self):
        # Pattern: left half red=255, right half red=0 (DXGI 28 UNORM)
        img = np.zeros((16, 16, 4), dtype=np.uint8)
        img[:, :8, :] = [255, 0, 0, 255]
        dds_bytes = _rgba8_dds(img, fmt=28)

        for shader in sorted(materials.METAL_EMISSIVE_CH2_SHADERS):
            with self.subTest(shader=shader):
                mat = _metal_mat(
                    shader,
                    em_en=True,
                    em_tex="ch2_mask.dds",
                    tiling=(2.0, 3.0),
                    gloss=0.9875,
                    em_col=(0.624, 0.178, 0.0, 1.0),
                )
                # TEXCOORD0 is completely absent; only TEXCOORD1 exists (100% of stock CH2 draws!)
                uv1 = [(0.05, 0.1), (0.45, 0.1), (0.45, 0.9), (0.05, 0.9)]
                model, mesh = _quad_model(
                    has_uv0=False,
                    has_uv1=True,
                    uv1=uv1,
                    tr1=((0.05, 0.40), (0.10, 0.80)),
                    mat=mat,
                )
                sheets = fh4.Sheets(_ns({"ch2_mask.dds": dds_bytes}))
                sheets.plan_lamps({id(mat): [(model, mesh, mat, False, True)]})
                self.assertEqual(len(sheets.backings), 1)
                self.assertEqual(sheets.backings[0][4], (True, 0.9875))
                self.assertEqual(len(sheets.emissions), 1)
                self.assertEqual(sheets.lamp_uv_channels.get(id(mat)), 1)
                win, pos, _ = sheets.lamp_cells[id(mat)]
                self.assertIsNotNone(win)
                cell_img = sheets.lamp_images[pos]
                self.assertEqual(cell_img.getpixel((0, 0))[:3], (196, 197, 196))
                alpha = np.asarray(cell_img.getchannel("A"), dtype=np.uint8)
                self.assertEqual(int(alpha.max()), 255)
                self.assertEqual(int(alpha.min()), 0)

                # mesh_data with lamp=True maps vertices using UV1 (varying), NOT zeroed UV0!
                _, verts, _, _ = fh4_mesh.mesh_data(model, mesh, mat, "headlightl", 0.0, sheets, lamp=True)
                uv_out = np.asarray(verts._arrays[2])
                self.assertGreater(float(uv_out[:, 0].max() - uv_out[:, 0].min()), 1e-4)
                self.assertGreater(float(uv_out[:, 1].max() - uv_out[:, 1].min()), 1e-4)
                # All mapped UVs lie strictly inside the allocated lamp cell
                x0, y0 = pos[0] / materials.SIZE, pos[1] / materials.SIZE
                x1, y1 = (pos[0] + cell_img.width) / materials.SIZE, (pos[1] + cell_img.height) / materials.SIZE
                self.assertTrue(((uv_out[:, 0] >= x0) & (uv_out[:, 0] <= x1)).all())
                self.assertTrue(((uv_out[:, 1] >= y0) & (uv_out[:, 1] <= y1)).all())

    def test_ch2_uv_window_fallback_without_uv_transforms_and_overflow_mean_alpha(self):
        # 1. Without uv_transforms[1], _uv_window(..., channel=1) still fits UV1
        bc4 = _bc4_dds(128, fmt=80, w=8, h=8)
        mat = _metal_mat("m_ch2normglossalphaemissive", em_tex="m.dds", tiling=(1.0, 1.0))
        model, mesh = _quad_model(
            has_uv0=False,
            has_uv1=True,
            uv1=[(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)],
            tr1=None,
            mat=mat,
        )
        sheets = fh4.Sheets(_ns({"m.dds": bc4}))
        sheets.plan_lamps({id(mat): [(model, mesh, mat, False, True)]})
        win, pos, size = sheets.lamp_cells[id(mat)]
        self.assertIsNotNone(win)
        self.assertEqual(sheets.lamp_images[pos].getpixel((0, 0))[3], 128)
        # Fitted (win is not None) CH2 cell falls back to cell centre on empty, missing-ch1, None, or short uv1
        expected_centre = [tuple((np.asarray(size) / 2 + pos) / materials.SIZE)] * 4
        u0 = [(0.0, 0.0)] * 4
        for bad_model, start in (
            (Obj(uvs=[]), 0),
            (Obj(uvs=[u0]), 0),
            (Obj(uvs=[u0, None]), 0),
            (Obj(uvs=[u0, [(0.1, 0.1), (0.9, 0.9)]]), 0),
            (Obj(uvs=[u0, [(0.1, 0.1)] * 4]), -1),
        ):
            uvs = sheets.lamp_uv(mat, bad_model, start, 4)
            self.assertEqual(len(uvs), 4)
            self.assertEqual(uvs, expected_centre)
        # _uv_window and _draw_hit_mask also guard None uv1 cleanly without TypeError
        bad_ch1_model = Obj(
            uvs=[u0, None],
            process_mesh=model.process_mesh,
        )
        self.assertIsNone(sh._uv_window([(bad_ch1_model, mesh)], (8, 8), (1.0, 1.0), (128, 128), channel=1))
        self.assertIsNone(sh._draw_hit_mask(bad_ch1_model, mesh, 8, 8, (1.0, 1.0), channel=1))

        # 2. Extreme UV1 span (overflowing 2048x1024 even at 1 px/unit) falls back cleanly to mean alpha
        mat_big = _metal_mat("m_ch2normglossalphaemissive", em_tex="m.dds", tiling=(1.0, 1.0))
        model2, mesh2 = _quad_model(
            has_uv0=False,
            has_uv1=True,
            uv1=[(0.0, 0.0), (3000.0, 0.0), (3000.0, 3000.0), (0.0, 3000.0)],
            tr1=((0.0, 3000.0), (0.0, 3000.0)),
            mat=mat_big,
        )
        sheets2 = fh4.Sheets(_ns({"m.dds": bc4}))
        sheets2.plan_lamps({id(mat_big): [(model2, mesh2, mat_big, False, True)]})
        win2, pos2, _ = sheets2.lamp_cells[id(mat_big)]
        self.assertIsNone(win2)
        self.assertEqual(sheets2.lamp_images[pos2].getpixel((0, 0)), (196, 197, 196, 128))

    def test_fail_closed_bad_emission_textures_and_bad_ch2_tiling(self):
        good_dds = _bc4_dds(100, fmt=80)
        model, mesh = _quad_model(has_uv0=False, has_uv1=True)

        # Positive twin produces alpha=100
        m_ok = _metal_mat("m_ch2normglossalphaemissive", em_tex="ok.dds", tiling=(1.0, 1.0))
        s_ok = fh4.Sheets(_ns({"ok.dds": good_dds}))
        s_ok.plan_lamps({id(m_ok): [(model, mesh, m_ok, False, True)]})
        self.assertEqual(s_ok.lamp_images[s_ok.lamp_cells[id(m_ok)][1]].getpixel((0, 0))[3], 100)

        # Negative cases: missing texture, BC4_SNORM (81), BC6H_UF16 (95), corrupt bytes, bad CH2 tiling
        for label, tex_map, tiling in (
            ("missing", {}, (1.0, 1.0)),
            ("signed_bc4", {"ok.dds": _bc4_dds(100, fmt=81)}, (1.0, 1.0)),
            ("float_bc6h", {"ok.dds": _rgba8_dds(np.zeros((4, 4, 4), np.uint8), fmt=95)}, (1.0, 1.0)),
            ("corrupt", {"ok.dds": b"DDS bad"}, (1.0, 1.0)),
            ("nan_u", {"ok.dds": good_dds}, (math.nan, 1.0)),
            ("bool_v", {"ok.dds": good_dds}, (1.0, True)),
            ("none_u", {"ok.dds": good_dds}, (None, 1.0)),
        ):
            with self.subTest(case=label):
                m = _metal_mat("m_ch2normglossalphaemissive", em_tex="ok.dds", tiling=tiling)
                s = fh4.Sheets(_ns(tex_map))
                s.plan_lamps({id(m): [(model, mesh, m, False, True)]})
                # Fails closed cleanly: keeps metallic F0 + IBL, skips invalid mask (uniform alpha=255)
                self.assertEqual(len(s.backings), 1)
                self.assertEqual(s.lamp_images[s.lamp_cells[id(m)][1]].getpixel((0, 0)), (196, 197, 196, 255))

        # Missing one CH2 split tiling key fails closed
        m_half = _metal_mat("m_ch2normglossalphaemissive", em_tex="ok.dds", tiling=(1.0, 1.0))
        del m_half.params.parameters[fh4_emblems.CH2_TILING[1]]
        s_half = fh4.Sheets(_ns({"ok.dds": good_dds}))
        s_half.plan_lamps({id(m_half): [(model, mesh, m_half, False, True)]})
        self.assertEqual(s_half.lamp_images[s_half.lamp_cells[id(m_half)][1]].getpixel((0, 0))[3], 255)

    def test_shared_mat_safety_and_mock_sheets_compatibility(self):
        # Shared id(mat) between an active LIGHTS draw (lamp=True) and a dsf_trim_art draw (lamp=False):
        # LIGHTS draw uses lamp_cells (F0 + mask, y < 0.5); dsf_trim_art stays in swatch strip (y >= 0.75).
        bc4 = _bc4_dds(180, fmt=80)
        mat = _metal_mat("m_ch1normglossalphaemissive", em_tex="m.dds", em_col=(0.624, 0.178, 0.0, 1.0))
        m_l, mesh_l = _quad_model(has_uv0=True, mat=mat, part_name="headlightl")
        m_t, mesh_t = _quad_model(has_uv0=True, mat=mat, part_name="chassis")
        sheets = fh4.Sheets(_ns({"m.dds": bc4}))
        lamps = defaultdict(list)
        sh._collect_lamp(lamps, "PrimaryLights", "headlightl", mat, m_l, mesh_l, sheets)
        sh._collect_lamp(lamps, "Chassis", "chassis", mat, m_t, mesh_t, sheets)
        self.assertEqual(len(lamps[id(mat)]), 1)
        sheets.plan_lamps(lamps)
        self.assertIn(id(mat), sheets.lamp_cells)

        _, verts_l, _, _ = fh4_mesh.mesh_data(m_l, mesh_l, mat, "headlightl", 0.0, sheets, lamp=True)
        _, verts_t, _, _ = fh4_mesh.mesh_data(m_t, mesh_t, mat, "chassis", 0.0, sheets, lamp=False)
        uv_l = np.asarray(verts_l._arrays[2])
        uv_t = np.asarray(verts_t._arrays[2])
        self.assertTrue((uv_l[:, 1] < 0.5).all(), f"LIGHTS UV expected in lamp_cells, got {uv_l}")
        self.assertTrue((uv_t[:, 1] >= 0.75).all(), f"dsf_trim_art UV expected in swatch strip, got {uv_t}")

        # Mock() sheets compatibility
        self.assertEqual(fh4.role("PrimaryLights", "headlightl", mat, sheets=Mock()), "oldhead")
        tex = Texturing(Path("__nonexistent_fh4_dir__"), native_optics=True)
        tex._reset_native_optics_state()
        sub = Obj(lod=0, material="oldhead", triangles=lambda: [(0, 1, 2)])
        tex._collect_backing(id(sub), Obj(technique="oldhead", bounds=(0.05, 0.05, 0.2, 0.2)), {}, Mock())
        self.assertEqual(tex.fh4_emissions, {})


if __name__ == "__main__":
    unittest.main()
