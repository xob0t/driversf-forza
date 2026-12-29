"""Offline unit tests for FH4 CH2 diffuse, fabric-diffuse, and CLC metal shaders (#1240 PR 3)."""

from __future__ import annotations

import math
import struct
import unittest
from types import SimpleNamespace as Obj

import numpy as np

from dsfforza.convert import fh4, fh4_emblems, fh4_forzavista, paint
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


def _solid_rgba8_dds(r: int, g: int, b: int, a: int = 255, *, fmt: int = 28) -> bytes:
    arr = np.full((4, 4, 4), (r, g, b, a), dtype=np.uint8)
    return _rgba8_dds(arr, fmt=fmt)


def _bc4_const_dds(value_u8: int, w: int = 4, h: int = 4) -> bytes:
    block = bytes([value_u8, value_u8, 0, 0, 0, 0, 0, 0])
    nblocks = (w // 4) * (h // 4)
    header = dds.dds_header(w, h, 1, fourcc=b"DX10", linear_size=nblocks * 8)
    return header + struct.pack("<5I", 80, 3, 0, 1, 0) + block * nblocks


def _bc5_const_dds(r_u8: int, g_u8: int, w: int = 4, h: int = 4) -> bytes:
    block = bytes([r_u8, r_u8, 0, 0, 0, 0, 0, 0, g_u8, g_u8, 0, 0, 0, 0, 0, 0])
    nblocks = (w // 4) * (h // 4)
    header = dds.dds_header(w, h, 1, fourcc=b"DX10", linear_size=nblocks * 16)
    return header + struct.pack("<5I", 83, 3, 0, 1, 0) + block * nblocks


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


def _srgb_reflectance(d_rgb, f0_rgb):
    return tuple(round(paint.linear_to_srgb(d * (1.0 - f) + f) * 255) for d, f in zip(d_rgb, f0_rgb, strict=True))


class Ch2NormDiffuseTests(unittest.TestCase):
    def test_unscaled_f0_and_srgb_vs_linear_decode(self):
        # sRGB (128, 64, 32) vs linear (128, 64, 32) with 1243282170=False -> F0 = 0.04.
        ns = _ns(
            {
                "wood_srgb": _solid_rgba8_dds(128, 64, 32, fmt=29),
                "wood_lin": _solid_rgba8_dds(128, 64, 32, fmt=28),
            }
        )
        for shader in ("int_ch2_norm_diffuse", "w_int_ch2_norm_diffuse"):
            with self.subTest(shader=shader):
                mat_srgb = _mat(
                    shader,
                    {materials.CH2_F0_SCALE_SWITCH: False},
                    {materials.CH2_DIFFUSE_MAP: "wood_srgb"},
                    name="wood_001",
                )
                d_srgb = tuple(paint.srgb_to_linear(c / 255.0) for c in (128, 64, 32))
                exp_srgb = _srgb_reflectance(d_srgb, (0.04, 0.04, 0.04))
                self.assertEqual(fh4.swatch(ns, mat_srgb), exp_srgb)
                self.assertEqual(fh4_forzavista.swatch(ns, mat_srgb), exp_srgb)

                mat_lin = _mat(
                    shader,
                    {materials.CH2_F0_SCALE_SWITCH: False},
                    {materials.CH2_DIFFUSE_MAP: "wood_lin"},
                )
                d_lin = tuple(c / 255.0 for c in (128, 64, 32))
                self.assertEqual(fh4.swatch(ns, mat_lin), _srgb_reflectance(d_lin, (0.04, 0.04, 0.04)))

    def test_scaled_f0_multiplies_dielectric_floor_by_gloss(self):
        ns = _ns({"dark": _solid_rgba8_dds(0, 0, 0, fmt=28)})
        for shader in ("int_ch2_norm_diffuse", "w_int_ch2_norm_diffuse"):
            for gloss in (0.0, 0.5, 1.0):
                with self.subTest(shader=shader, gloss=gloss):
                    mat = _mat(
                        shader,
                        {materials.CH2_F0_SCALE_SWITCH: True, materials.CH2_GLOSS_SCALAR: gloss},
                        {materials.CH2_DIFFUSE_MAP: "dark"},
                    )
                    f0 = 0.04 * gloss
                    self.assertEqual(fh4.swatch(ns, mat), _srgb_reflectance((0.0, 0.0, 0.0), (f0, f0, f0)))

    def test_fail_closed_on_missing_or_malformed_fields(self):
        ns = _ns({"ok": _solid_rgba8_dds(100, 50, 25, fmt=29), "bad": b"not-a-dds"})
        bad_cases = [
            ({}, {materials.CH2_DIFFUSE_MAP: "ok"}),
            ({materials.CH2_F0_SCALE_SWITCH: None}, {materials.CH2_DIFFUSE_MAP: "ok"}),
            ({materials.CH2_F0_SCALE_SWITCH: 0}, {materials.CH2_DIFFUSE_MAP: "ok"}),
            ({materials.CH2_F0_SCALE_SWITCH: 1}, {materials.CH2_DIFFUSE_MAP: "ok"}),
            ({materials.CH2_F0_SCALE_SWITCH: True}, {materials.CH2_DIFFUSE_MAP: "ok"}),
            (
                {materials.CH2_F0_SCALE_SWITCH: True, materials.CH2_GLOSS_SCALAR: True},
                {materials.CH2_DIFFUSE_MAP: "ok"},
            ),
            (
                {materials.CH2_F0_SCALE_SWITCH: True, materials.CH2_GLOSS_SCALAR: math.nan},
                {materials.CH2_DIFFUSE_MAP: "ok"},
            ),
            (
                {materials.CH2_F0_SCALE_SWITCH: True, materials.CH2_GLOSS_SCALAR: math.inf},
                {materials.CH2_DIFFUSE_MAP: "ok"},
            ),
            (
                {materials.CH2_F0_SCALE_SWITCH: True, materials.CH2_GLOSS_SCALAR: -0.1},
                {materials.CH2_DIFFUSE_MAP: "ok"},
            ),
            ({materials.CH2_F0_SCALE_SWITCH: True, materials.CH2_GLOSS_SCALAR: 1.1}, {materials.CH2_DIFFUSE_MAP: "ok"}),
            ({materials.CH2_F0_SCALE_SWITCH: False}, {}),
            ({materials.CH2_F0_SCALE_SWITCH: False}, {materials.CH2_DIFFUSE_MAP: ""}),
            ({materials.CH2_F0_SCALE_SWITCH: False}, {materials.CH2_DIFFUSE_MAP: 123}),
            ({materials.CH2_F0_SCALE_SWITCH: False}, {materials.CH2_DIFFUSE_MAP: "missing"}),
            ({materials.CH2_F0_SCALE_SWITCH: False}, {materials.CH2_DIFFUSE_MAP: "bad"}),
        ]
        for shader in ("int_ch2_norm_diffuse", "w_int_ch2_norm_diffuse"):
            for values, paths in bad_cases:
                with self.subTest(shader=shader, values=values, paths=paths):
                    self.assertIsNone(fh4.swatch(ns, _mat(shader, values, paths)))
            malformed = Obj(name="x", params=Obj(shader_name=shader, parameters=None))
            self.assertIsNone(fh4.swatch(ns, malformed))


class FabricDiffuseTests(unittest.TestCase):
    def test_fabric_diffusetexture_height_lift_and_variation_mask(self):
        # T5 sRGB (128, 100, 80), T6 alpha 153/255 = 0.6, T7 BC5 red 172/255 (~0.6745).
        ns = _ns(
            {
                "t5": _solid_rgba8_dds(128, 100, 80, fmt=29),
                "t6_rgba": _solid_rgba8_dds(128, 128, 255, 153, fmt=28),
                "t6_srgb": _solid_rgba8_dds(128, 128, 255, 153, fmt=29),
                "t6_bc5": _bc5_const_dds(128, 128),
                "t7": _bc5_const_dds(172, 200),
            }
        )
        d5 = np.array([paint.srgb_to_linear(c / 255.0) for c in (128, 100, 80)])
        t7_r = 172 / 255.0
        for t6_key, t6_a in (("t6_rgba", 153 / 255.0), ("t6_srgb", 153 / 255.0), ("t6_bc5", 1.0)):
            for raw_k in (1.0, 0.6, 0.0, -0.5, 2.0):
                with self.subTest(t6_key=t6_key, raw_k=raw_k):
                    k = min(max(raw_k, 0.0), 1.0)
                    paths = {
                        materials.FABRIC_DIFFUSE_MAP: "t5",
                        materials.FABRIC_NORMAL_MAP: t6_key,
                        materials.FABRIC_VARIATION_MAP: "missing" if k == 0.0 else "t7",
                    }
                    mat = _mat("fabric_diffusetexture", {materials.FABRIC_MASK_WEIGHT: raw_k}, paths)
                    d = (d5 + 0.035 * t6_a) * (1.0 - k + k * t7_r)
                    expected = _srgb_reflectance(d, (0.04, 0.04, 0.04))
                    self.assertEqual(fh4.swatch(ns, mat), expected)
                    self.assertEqual(fh4_forzavista.swatch(ns, mat), expected)

    def test_fabric_bc4_diffuse_uses_d3d11_red_channel_only(self):
        # BEN_ContinentalSS_17 binds BC4_UNORM to T5 -> (R, 0, 0), not greyscale.
        ns = _ns(
            {
                "t5_bc4": _bc4_const_dds(200),
                "t6": _solid_rgba8_dds(128, 128, 255, 0, fmt=28),
                "t7": _bc5_const_dds(255, 0),
            }
        )
        mat = _mat(
            "fabric_diffusetexture",
            {materials.FABRIC_MASK_WEIGHT: 1.0},
            {
                materials.FABRIC_DIFFUSE_MAP: "t5_bc4",
                materials.FABRIC_NORMAL_MAP: "t6",
                materials.FABRIC_VARIATION_MAP: "t7",
            },
        )
        expected = _srgb_reflectance((200 / 255.0, 0.0, 0.0), (0.04, 0.04, 0.04))
        self.assertEqual(fh4.swatch(ns, mat), expected)

    def test_w_fabric_diffusetexture_uses_t5_directly_without_height_or_t7(self):
        ns = _ns({"t5": _solid_rgba8_dds(90, 70, 50, fmt=29)})
        mat = _mat(
            "w_fabric_diffusetexture",
            {},
            {materials.FABRIC_DIFFUSE_MAP: "t5"},
        )
        d = tuple(paint.srgb_to_linear(c / 255.0) for c in (90, 70, 50))
        expected = _srgb_reflectance(d, (0.04, 0.04, 0.04))
        self.assertEqual(fh4.swatch(ns, mat), expected)
        self.assertEqual(fh4_forzavista.swatch(ns, mat), expected)

    def test_fabric_fail_closed(self):
        ns = _ns(
            {
                "t5": _solid_rgba8_dds(80, 80, 80, fmt=29),
                "t6": _solid_rgba8_dds(128, 128, 255, 128, fmt=28),
                "t7": _bc5_const_dds(172, 0),
                "bad": b"corrupt",
            }
        )
        base_paths = {
            materials.FABRIC_DIFFUSE_MAP: "t5",
            materials.FABRIC_NORMAL_MAP: "t6",
            materials.FABRIC_VARIATION_MAP: "t7",
        }
        bad_cases = [
            ({}, base_paths),
            ({materials.FABRIC_MASK_WEIGHT: None}, base_paths),
            ({materials.FABRIC_MASK_WEIGHT: True}, base_paths),
            ({materials.FABRIC_MASK_WEIGHT: False}, base_paths),
            ({materials.FABRIC_MASK_WEIGHT: math.nan}, base_paths),
            ({materials.FABRIC_MASK_WEIGHT: math.inf}, base_paths),
            ({materials.FABRIC_MASK_WEIGHT: 1.0}, {**base_paths, materials.FABRIC_DIFFUSE_MAP: "missing"}),
            ({materials.FABRIC_MASK_WEIGHT: 1.0}, {**base_paths, materials.FABRIC_NORMAL_MAP: "missing"}),
            ({materials.FABRIC_MASK_WEIGHT: 1.0}, {**base_paths, materials.FABRIC_VARIATION_MAP: "missing"}),
            ({materials.FABRIC_MASK_WEIGHT: 1.0}, {**base_paths, materials.FABRIC_NORMAL_MAP: "bad"}),
            ({materials.FABRIC_MASK_WEIGHT: 1.0}, {**base_paths, materials.FABRIC_DIFFUSE_MAP: 42}),
        ]
        for values, paths in bad_cases:
            with self.subTest(values=values, paths=paths):
                self.assertIsNone(fh4.swatch(ns, _mat("fabric_diffusetexture", values, paths)))
        self.assertIsNone(fh4.swatch(ns, _mat("w_fabric_diffusetexture", {}, {})))
        self.assertIsNone(fh4.swatch(ns, _mat("w_fabric_diffusetexture", {}, {materials.FABRIC_DIFFUSE_MAP: "bad"})))


class ClcMetalTests(unittest.TestCase):
    def test_clc_ch2norm_ch1knockoutmask_replaces_white_fallback(self):
        # AMC_Rebel_70 aluminum_clearcoat_rough: C0=(0.449585,0.456114,0.454256), C1=(1,1,1), C2.x=0.57758.
        c0 = (0.449585, 0.456114, 0.454256, 1.0)
        c1 = (1.0, 1.0, 1.0, 0.0)
        c2 = (0.57758, 0.955973, 1.0, 0.0)
        mat = _mat(
            "clc_ch2norm_ch1knockoutmask",
            {
                materials.CLC_NORMAL_ALPHA_F0: False,
                materials.LIGHTING_METAL_F0: c0,
                materials.CLC_SPECULAR_TINT: c1,
                materials.CLC_CLEARCOAT_PARAMS: c2,
            },
            name="aluminum_clearcoat_rough",
        )
        f_cc = 0.57758 * 0.045
        expected = _srgb_reflectance(c0[:3], (f_cc, f_cc, f_cc))
        self.assertNotEqual(expected, (255, 255, 255))
        self.assertEqual(fh4.swatch(_ns(), mat), expected)
        self.assertEqual(fh4_forzavista.swatch(_ns(), mat), expected)

    def test_clc_ch2norm_ch1knockoutmask_coloured_tint_and_zero_clearcoat(self):
        c0 = (0.913183, 0.921494, 0.924524, 1.0)
        c1 = (0.577581, 0.001518, 0.0, 1.0)
        mat = _mat(
            "clc_ch2norm_ch1knockoutmask",
            {
                materials.CLC_NORMAL_ALPHA_F0: False,
                materials.LIGHTING_METAL_F0: c0,
                materials.CLC_SPECULAR_TINT: c1,
                materials.CLC_CLEARCOAT_PARAMS: (0.0, 0.5, 1.0, 0.0),
            },
        )
        base = tuple(a * b for a, b in zip(c0[:3], c1[:3], strict=True))
        self.assertEqual(fh4.swatch(_ns(), mat), _srgb_reflectance(base, (0.0, 0.0, 0.0)))

    def test_int_clc_metalch2normalch1mask_constant_and_mapped_tint(self):
        c0 = (0.913183, 0.921494, 0.924524, 1.0)
        c2 = (0.57758, 0.955973, 1.0, 0.0)
        f_cc = 0.57758 * 0.045
        # Constant tint (1312426078=False)
        mat_const = _mat(
            "int_clc_metalch2normalch1mask",
            {
                fh4_emblems.EMISSION: False,
                materials.CLC_NORMAL_ALPHA_F0: False,
                materials.INT_CLC_TINT_MAP_SWITCH: False,
                materials.LIGHTING_METAL_F0: c0,
                materials.CLC_SPECULAR_TINT: (0.456411, 0.456411, 0.456411, 0.0),
                materials.CLC_CLEARCOAT_PARAMS: c2,
                materials.METAL_EMISSION_COLOUR: (1.0, 1.0, 1.0, 1.0),
            },
        )
        base_const = tuple(a * 0.456411 for a in c0[:3])
        exp_const = _srgb_reflectance(base_const, (f_cc, f_cc, f_cc))
        self.assertEqual(fh4.swatch(_ns(), mat_const), exp_const)
        self.assertEqual(fh4_forzavista.swatch(_ns(), mat_const), exp_const)

        # Mapped tint (1312426078=True, sRGB DXGI 29 decoded to linear)
        ns = _ns({"cf": _solid_rgba8_dds(60, 60, 60, fmt=29)})
        mat_map = _mat(
            "int_clc_metalch2normalch1mask",
            {
                fh4_emblems.EMISSION: False,
                materials.CLC_NORMAL_ALPHA_F0: False,
                materials.INT_CLC_TINT_MAP_SWITCH: True,
                materials.LIGHTING_METAL_F0: (0.04, 0.04, 0.04, 1.0),
                materials.CLC_SPECULAR_TINT: (1.0, 1.0, 1.0, 0.0),
                materials.CLC_CLEARCOAT_PARAMS: (1.0, 1.0, 1.0, 0.0),
                materials.METAL_EMISSION_COLOUR: (1.0, 1.0, 1.0, 1.0),
            },
            {materials.INT_CLC_TINT_MAP: "cf"},
        )
        cf_lin = paint.srgb_to_linear(60 / 255.0)
        exp_map = _srgb_reflectance((0.04 * cf_lin,) * 3, (0.045, 0.045, 0.045))
        self.assertEqual(fh4.swatch(ns, mat_map), exp_map)

    def test_clc_fail_closed_never_falls_through_to_white_color_param(self):
        base_clc = {
            materials.CLC_NORMAL_ALPHA_F0: False,
            materials.LIGHTING_METAL_F0: (0.45, 0.45, 0.45, 1.0),
            materials.CLC_SPECULAR_TINT: (1.0, 1.0, 1.0, 0.0),
            materials.CLC_CLEARCOAT_PARAMS: (0.5, 0.9, 1.0, 0.0),
        }
        clc_bad = [
            {**base_clc, materials.CLC_NORMAL_ALPHA_F0: True},
            {**base_clc, materials.CLC_NORMAL_ALPHA_F0: 0},
            {k: v for k, v in base_clc.items() if k != materials.CLC_NORMAL_ALPHA_F0},
            {**base_clc, materials.LIGHTING_METAL_F0: (True, 0.5, 0.5, 1.0)},
            {**base_clc, materials.LIGHTING_METAL_F0: (math.nan, 0.5, 0.5, 1.0)},
            {**base_clc, materials.LIGHTING_METAL_F0: (0.5, 0.5)},
            {**base_clc, materials.CLC_SPECULAR_TINT: (-0.1, 0.5, 0.5, 1.0)},
            {**base_clc, materials.CLC_CLEARCOAT_PARAMS: (1.2, 0.5, 0.5, 0.0)},
            {**base_clc, materials.CLC_CLEARCOAT_PARAMS: (True, 0.5, 0.5, 0.0)},
            {**base_clc, materials.CLC_CLEARCOAT_PARAMS: ()},
            {**base_clc, materials.CLC_CLEARCOAT_PARAMS: "0.5"},
        ]
        ns = _ns()
        for vals in clc_bad:
            with self.subTest(vals=vals):
                self.assertIsNone(fh4.swatch(ns, _mat("clc_ch2norm_ch1knockoutmask", vals)))

        base_int = {
            **base_clc,
            fh4_emblems.EMISSION: False,
            materials.INT_CLC_TINT_MAP_SWITCH: False,
            materials.METAL_EMISSION_COLOUR: (1.0, 1.0, 1.0, 1.0),
        }
        int_bad = [
            ({**base_int, fh4_emblems.EMISSION: True}, {}),
            ({**base_int, fh4_emblems.EMISSION: None}, {}),
            ({**base_int, materials.INT_CLC_TINT_MAP_SWITCH: None}, {}),
            ({**base_int, materials.INT_CLC_TINT_MAP_SWITCH: 1}, {}),
            ({**base_int, materials.INT_CLC_TINT_MAP_SWITCH: True}, {materials.INT_CLC_TINT_MAP: "missing"}),
            ({**base_int, materials.CLC_NORMAL_ALPHA_F0: True}, {}),
        ]
        for vals, paths in int_bad:
            with self.subTest(int_vals=vals, paths=paths):
                self.assertIsNone(fh4.swatch(ns, _mat("int_clc_metalch2normalch1mask", vals, paths)))


if __name__ == "__main__":
    unittest.main()
