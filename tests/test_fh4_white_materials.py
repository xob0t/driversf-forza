"""Offline unit tests for confirmed-static FH4 white-material fixes (2A ART[OPACITY], 2D lod1interior)."""

from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace as Obj

import numpy as np
from tests.test_fh4_dials import texture_blocks

from dsfforza.convert import fh4, fh4_emblems, fh4_forzavista, paint
from dsfforza.convert.fh4 import materials, sheets
from dsfforza.formats import dds


def _rgba8_dds(rgba: np.ndarray, *, fmt: int = 28) -> bytes:
    h, w, _ = rgba.shape
    header = dds.dds_header(w, h, 1, fourcc=b"DX10", linear_size=w * h * 4)
    return header + struct.pack("<5I", fmt, 3, 0, 1, 0) + rgba.astype(np.uint8).tobytes()


def _bc4_const_dds(value_u8: int, w: int = 4, h: int = 4) -> bytes:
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

    return {"Texture": _Texture}


def _mat(shader: str, values: dict, paths: dict | None = None, name: str = "trim") -> Obj:
    fields = {k: Obj(value=v) for k, v in values.items()}
    fields.update({k: Obj(path=p) for k, p in (paths or {}).items()})
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


def _mesh_model(mat: Obj, *, part_name: str = "dashPad", render_pass: int = 0x38, lod: int = 2):
    mesh = Obj(
        name=f"{part_name}_a_LODS0",
        material_id=0,
        levels_of_detail=lod,
        render_pass=render_pass,
        vertex_layout_id=0,
        bone_index=0,
        skinning_elements_count=0,
        morph_weights_count=0,
        uv_transforms=[((0.0, 1.0), (0.0, 1.0))],
    )
    model = Obj(
        materials=[mat],
        meshes=[mesh],
        draw_groups=fh4.EXTERIOR | fh4.COCKPIT,
        uvs=[[(0.1, 0.9), (0.9, 0.9), (0.5, 0.1)]],
        vertex_layouts=[Obj(elements={"TEXCOORD0": Obj(format=35)})],
        skeleton=Obj(bones=[Obj(name="root", transform=np.eye(4))]),
    )
    return model, mesh


class ArtOpacityAndNdopTests(unittest.TestCase):
    def _ndop_params(
        self,
        *,
        diffuse=(0.0703601, 0.0703601, 0.0703601, 0.0),
        metal_base=(0.449585, 0.456114, 0.454256, 1.0),
        metal_mult=(1.0, 1.0, 1.0, 1.0),
        diel_f0=(0.04, 0.04, 0.04, 1.0),
        use_diff=False,
        is_metal=False,
        use_opacity=True,
        tiling=(1.0, 1.0),
    ):
        return {
            materials.RAD_DIFFNORM_DIFFUSE: diffuse,
            materials.NDOP_METAL_BASE: metal_base,
            materials.NDOP_METAL_MULT: metal_mult,
            materials.RAD_DIFFNORM_DIELECTRIC_F0: diel_f0,
            materials.RAD_DIFFNORM_USE_MAP: use_diff,
            materials.LIGHTING_IS_METAL: is_metal,
            fh4_emblems.USE_OPACITY: use_opacity,
            materials.NDOP_OPACITY_TILING: tiling,
        }

    def test_ndop_dielectric_and_metal_exact_dxbc_reflectance(self):
        diel = _mat("int_ch1_normdiffuseopacity", self._ndop_params())
        self.assertEqual(
            fh4.swatch(_ns(), diel),
            fh4_forzavista.reflectance((0.0703601, 0.0703601, 0.0703601), (0.04, 0.04, 0.04)),
        )
        # IS_METAL=True overrides diffuse with D=0, F0=CB0[0][1]*CB0[0][2], even when USE_DIFFUSE_NORM=True.
        metal = _mat(
            "int_ch1_normdiffuseopacity",
            self._ndop_params(
                is_metal=True, use_diff=True, metal_base=(0.8, 0.6, 0.4, 1.0), metal_mult=(0.5, 1.0, 0.5, 1.0)
            ),
        )
        self.assertEqual(
            fh4.swatch(_ns(), metal),
            fh4_forzavista.reflectance((0.0, 0.0, 0.0), (0.4, 0.6, 0.2)),
        )
        # w_int_ch1_normdiffuseopacity binds CB0[0][1] at hash 2475239088.
        w_params = self._ndop_params(is_metal=True)
        w_params[materials.LIGHTING_METAL_F0] = (0.5, 0.5, 0.5, 1.0)
        w_params[materials.NDOP_METAL_MULT] = (1.0, 0.5, 0.0, 1.0)
        del w_params[materials.NDOP_METAL_BASE]
        w_metal = _mat("w_int_ch1_normdiffuseopacity", w_params)
        self.assertEqual(
            fh4.swatch(_ns(), w_metal),
            fh4_forzavista.reflectance((0.0, 0.0, 0.0), (0.5, 0.25, 0.0)),
        )
        # Dielectric USE_DIFFUSE_NORM=True averages linear T6[17] and fails closed when missing.
        rgba = np.full((4, 4, 4), (128, 0, 255, 255), dtype=np.uint8)
        ns = _ns({"diff.swatchbin": _rgba8_dds(rgba, fmt=29)})
        tex_mat = _mat(
            "int_ch1_normdiffuseopacity",
            self._ndop_params(use_diff=True),
            {materials.CARPAINT_DIFFUSE_TEX: "diff.swatchbin"},
        )
        lin_r = paint.srgb_to_linear(128 / 255.0)
        self.assertEqual(
            fh4.swatch(ns, tex_mat),
            fh4_forzavista.reflectance((lin_r, 0.0, 1.0), (0.04, 0.04, 0.04)),
        )
        self.assertIsNone(fh4.swatch(_ns(), tex_mat))

    def test_use_opacity_false_and_zero_tiling_routing(self):
        ns = _ns({"op_white.swatchbin": _bc4_const_dds(255), "op_black.swatchbin": _bc4_const_dds(0)})
        atlas = sheets.Sheets(ns)

        # USE_OPACITY=False falls through to opaque interior and skips ART cell allocation.
        off = _mat(
            "int_ch1_normdiffuseopacity",
            self._ndop_params(use_opacity=False),
            {fh4.OPACITY: "op_white.swatchbin"},
            name="leather_embossedch1_001",
        )
        self.assertEqual(materials.art_opacity_state(off, atlas), "opaque")
        self.assertEqual(fh4.role("Dash", "dashpad", off, sheets=atlas), "interior")

        # OPACITY_TILING=(0, 0) with texel (0,0)==255 routes to opaque interior (AUD_S1_15 dashPad).
        t0_opaque = _mat(
            "int_ch1_normdiffuseopacity",
            self._ndop_params(use_opacity=True, tiling=(0.0, 0.0)),
            {fh4.OPACITY: "op_white.swatchbin"},
            name="leather_embossedch1_001",
        )
        self.assertEqual(materials.art_opacity_state(t0_opaque, atlas), "opaque")
        self.assertEqual(fh4.role("Dash", "dashpad", t0_opaque, sheets=atlas), "interior")

        # OPACITY_TILING=(0, 0) with texel (0,0)==0 suppresses the draw (returns None).
        t0_clear = _mat(
            "int_ch1_normdiffuseopacity",
            self._ndop_params(use_opacity=True, tiling=(0.0, 0.0)),
            {fh4.OPACITY: "op_black.swatchbin"},
            name="leather_embossedch1_001",
        )
        self.assertEqual(materials.art_opacity_state(t0_clear, atlas), "transparent")
        self.assertIsNone(fh4.role("Dash", "dashpad", t0_clear, sheets=atlas))

        # USE_DIFFUSE_NORM=True skips T5[16] in PS L112-118; OPACITY_TILING=(0, 0) must not classify it as opaque/transparent.
        use_diff_t0 = _mat(
            "int_ch1_normdiffuseopacity",
            self._ndop_params(use_diff=True, use_opacity=True, tiling=(0.0, 0.0)),
            {fh4.OPACITY: "op_black.swatchbin"},
            name="leather_embossedch1_001",
        )
        self.assertEqual(materials.art_opacity_state(use_diff_t0, atlas), "cutout")
        self.assertEqual(fh4.role("Dash", "dashpad", use_diff_t0, sheets=atlas), "cockpit_badge")

        # Active opacity cutout stays on cockpit_badge.
        active = _mat(
            "int_ch1_normdiffuseopacity",
            self._ndop_params(use_opacity=True, tiling=(1.0, 1.0)),
            {fh4.OPACITY: "op_white.swatchbin"},
            name="leather_embossedch1_001",
        )
        self.assertEqual(materials.art_opacity_state(active, atlas), "cutout")
        self.assertEqual(fh4.role("Dash", "dashpad", active, sheets=atlas), "cockpit_badge")

        # Sheets.plan skips ART allocation for opaque/zero-tiled draws and uses solid swatch in uv().
        m_off, _ = _mesh_model(off)
        m_t0, _ = _mesh_model(t0_opaque)
        atlas.plan([("Dash", m_off, 2), ("Dash", m_t0, 2)], set())
        self.assertNotIn("leather_embossedch1_001", atlas.counts)
        expected_rgb = fh4.swatch(ns, t0_opaque)
        self.assertEqual(atlas.uv(t0_opaque, m_t0, 0, 3), atlas.solid(expected_rgb, 3))

    def test_art_opacity_uses_swatch_and_separates_shared_opacity_textures_by_colour(self):
        ns = _ns({"shared_opac.swatchbin": _bc4_const_dds(255)})
        light = _mat(
            "int_ch1_normdiffuseopacity",
            self._ndop_params(diffuse=(0.5775805, 0.5775805, 0.5775805, 0.0)),
            {fh4.OPACITY: "shared_opac.swatchbin"},
            name="symbols_embossed",
        )
        dark = _mat(
            "int_ch1_normdiffuseopacity",
            self._ndop_params(diffuse=(0.0015176, 0.0015176, 0.0015176, 1.0)),
            {fh4.OPACITY: "shared_opac.swatchbin"},
            name="symbols_embossed",
        )
        m_light, _ = _mesh_model(light)
        m_dark, _ = _mesh_model(dark)
        atlas = sheets.Sheets(ns)
        atlas.plan([("Dash", m_light, 2), ("Dash", m_dark, 2)], set())
        self.assertEqual(atlas.counts["symbols_embossed"], 2)

        uv_light = atlas.uv(light, m_light, 0, 3)
        uv_dark = atlas.uv(dark, m_dark, 0, 3)
        self.assertNotEqual(uv_light, uv_dark)

        _, ax, ay, aw, _ah = fh4.ART["symbols_embossed"]
        sub_w = aw // 2
        rgb_light = fh4.swatch(ns, light)
        rgb_dark = fh4.swatch(ns, dark)
        self.assertNotEqual(rgb_light, rgb_dark)
        self.assertNotEqual(rgb_light, (255, 255, 255))
        self.assertEqual(atlas.images[ax, ay].getpixel((0, 0)), (*rgb_light, 255))
        self.assertEqual(atlas.images[ax + sub_w, ay].getpixel((0, 0)), (*rgb_dark, 255))

    def test_art_opacity_falls_back_to_white_only_when_swatch_is_none(self):
        ns = _ns({"op.swatchbin": _bc4_const_dds(255)})
        unresolved = _mat("unknown_shader", {}, {fh4.OPACITY: "op.swatchbin"}, name="symbols_embossed")
        model, _ = _mesh_model(unresolved)
        atlas = sheets.Sheets(ns)
        atlas.plan([("Dash", model, 2)], set())
        atlas.uv(unresolved, model, 0, 3)
        _, ax, ay, _, _ = fh4.ART["symbols_embossed"]
        self.assertEqual(atlas.images[ax, ay].getpixel((0, 0)), (255, 255, 255, 255))


class Lod1InteriorSwatchTests(unittest.TestCase):
    def test_exact_dxbc_decode_srgb_and_linear_with_per_texel_correlation(self):
        # Left half: RGB=(200, 100, 50) sRGB, A=0 (F0 clamps to 0.005, D=0.6*rgb).
        # Right half: RGB=(255, 255, 255) sRGB, A=255 (1-a=0 -> D=0, F0 clamps to (0.549585, 0.556114, 0.554256)).
        rgba = np.zeros((4, 4, 4), dtype=np.uint8)
        rgba[:, :2] = (200, 100, 50, 0)
        rgba[:, 2:] = (255, 255, 255, 255)
        ns = _ns(
            {
                "lod1.swatchbin": _rgba8_dds(rgba, fmt=29),
                "lod1_bc7.swatchbin": texture_blocks([(200, 100, 50, 0), (254, 254, 254, 254)], fmt=99),
            }
        )
        mat = _mat("lod1interior", {}, {fh4.DIFFUSE: "lod1.swatchbin"}, name="interior_lod1")

        rgb_l = np.array([paint.srgb_to_linear(c / 255.0) for c in (200, 100, 50)])
        r_left = 0.6 * rgb_l * (1.0 - 0.005) + 0.005
        r_right = np.array(materials._LOD1_INTERIOR_F0_MAX)
        expected = materials.srgb_tint_rgb(tuple(0.5 * (r_left + r_right)))
        self.assertEqual(fh4.swatch(ns, mat), expected)

        # BC7_UNORM_SRGB (DXGI 99) also decodes cleanly.
        bc7_mat = _mat("lod1interior", {}, {fh4.DIFFUSE: "lod1_bc7.swatchbin"}, name="interior_lod1")
        self.assertIsNotNone(fh4.swatch(ns, bc7_mat))

    def test_fails_closed_on_missing_or_corrupt_texture(self):
        missing = _mat("lod1interior", {}, {fh4.DIFFUSE: "absent.swatchbin"}, name="interior_lod1")
        self.assertIsNone(fh4.swatch(_ns(), missing))
        no_path = _mat("lod1interior", {}, {}, name="interior_lod1")
        self.assertIsNone(fh4.swatch(_ns(), no_path))
        bad_dds = _mat("lod1interior", {}, {fh4.DIFFUSE: "bad.swatchbin"}, name="interior_lod1")
        self.assertIsNone(fh4.swatch(_ns({"bad.swatchbin": b"not-a-dds"}), bad_dds))


if __name__ == "__main__":
    unittest.main()
