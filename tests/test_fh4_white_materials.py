"""Offline unit tests for FH4 white-material fixes (2A ART[OPACITY], 2B cabin chrome, 2C cabin glass, 2D lod1interior)."""

from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace as Obj

import numpy as np
from tests.test_fh4_dials import texture_blocks

from dsfforza.convert import fh4, fh4_emblems, fh4_forzavista, fh4_lamps, glass, paint
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4 import materials, sheets
from dsfforza.formats import carbin, dds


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


class CabinPureMetalChromeTests(unittest.TestCase):
    def _metal(
        self,
        shader="int_m_ch1normglossalphaemissive",
        *,
        f0=(0.913183, 0.921494, 0.924524),
        gloss=0.85,
        emission=False,
        use_opacity=False,
        mapped=False,
        lerp=False,
    ):
        if shader == "ext_simplemetal":
            return _mat(
                shader,
                {
                    fh4_emblems.COLOUR: (1.0, 1.0, 1.0, 0.0),
                    materials.LIGHTING_METAL_F0: (*f0, 1.0),
                    materials.CH2_GLOSS_SCALAR: gloss,
                },
                name="aluminum_trim",
            )
        ch1 = shader in materials.METAL_EMISSIVE_CH1_SHADERS
        return _mat(
            shader,
            {
                fh4_emblems.EMISSION: emission,
                (fh4_emblems.USE_OPACITY if ch1 else materials._CH2_USE_OPACITY): use_opacity,
                (fh4_emblems.DIFFUSE_MAP if ch1 else fh4_emblems.CH2_DIFFUSE): mapped,
                (fh4_emblems.LERP if ch1 else fh4_emblems.CH2_LERP): lerp,
                fh4_emblems.COLOUR: (1.0, 1.0, 1.0, 0.0),
                fh4_emblems.MULTIPLIER: (*f0, 1.0),
                materials.RAD_DIFFNORM_GLOSS: gloss,
            },
            name="aluminum_alpha_gloss",
        )

    def test_bright_neutral_glossy_cabin_pure_metals_route_to_chrome_and_tiling_uv(self):
        for shader in (
            "int_m_ch1normglossalphaemissive",
            "int_m_ch2normglossalphaemissive",
            "m_ch1normglossalphaemissive",
            "m_ch2normglossalphaemissive",
            "ext_simplemetal",
        ):
            with self.subTest(shader=shader):
                mat = self._metal(shader)
                self.assertTrue(materials.cabin_pure_metal_chrome(mat))
                self.assertEqual(fh4.role("Dash", "dashstructurebezels", mat), "chrome")
                self.assertEqual(fh4.role("Dash", "steeringwheel", mat), "chrome")
                # Exterior trim stays dsf_trim_art (not silently changed by cabin rule).
                self.assertEqual(fh4.role("BumperF", "bumperf", mat), "dsf_trim_art")

                model, mesh = _mesh_model(mat, render_pass=0x11)
                atlas = sheets.Sheets(_ns())
                atlas.plan([("Dash", model, 2)], set())
                uv = atlas.uv(mat, model, 0, 3, mesh=mesh)
                self.assertEqual(uv, [(2.0, 2.0)] * 3)
                # Verify fm.resolve sees m.kind == "tiling" so CockpitBinding routes to GLOBAL_LOD_Chrome.
                verts = [carbin.Vertex((0.0, 0.0, 0.0), u, u, (0.0, 1.0, 0.0)) for u in uv]
                sub = carbin.SubSection("chrome", 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2])
                sec = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), [], verts, [sub])
                self.assertEqual(fm.resolve(sec, sub, fm.classify_cockpit).kind, "tiling")
                self.assertEqual(atlas.cells, {})

    def test_dark_matte_coloured_emissive_opacity_or_mapped_metals_stay_interior(self):
        cases = {
            "dark_anodized": self._metal(f0=(0.15, 0.15, 0.15)),
            "satin_below_conductor": self._metal(f0=(0.45, 0.456, 0.454)),
            "gold": self._metal(f0=(1.0, 0.766, 0.336)),
            "copper": self._metal(f0=(0.955, 0.637, 0.538)),
            "matte": self._metal(gloss=0.35),
            "emissive": self._metal(emission=True),
            "opacity_cutout": self._metal(use_opacity=True),
            "mapped_tint": self._metal(mapped=True),
            "lerped_f0": self._metal(lerp=True),
        }
        for label, mat in cases.items():
            with self.subTest(case=label):
                self.assertFalse(materials.cabin_pure_metal_chrome(mat))
                self.assertEqual(fh4.role("Dash", "dashstructurebezels", mat), "interior")


class CabinTransmissiveGlassTests(unittest.TestCase):
    def test_cabin_edge_and_passive_glass_route_to_lamp_safe_glass(self):
        cases = [
            (
                "CenterStack",
                "centerstackbezels",
                "int_gls_ch1glossopacityemissive",
                0x1C,
                {fh4_lamps.EMISSIVE_ENABLED: False, materials.GLASS_OPACITY: 0.6},
            ),
            ("Pillar", "overheadconsole", "int_simpleglass", 0x1C, {materials.GLASS_OPACITY: 0.02}),
            ("Pillar", "overheadconsole", "w_int_simpleglass", 0x1C, {materials.GLASS_OPACITY: 0.02}),
            (
                "CenterStack",
                "centerstackbezels",
                "int_gls_ch2glossopacityemissive",
                0x1C,
                {materials.GLASS_OPACITY: 0.9},
            ),
            ("Dash", "dashstructurebezels", "glm_ch2bumpch1mask", 0x3C, {materials.RIDGED_OPACITY: 0.3}),
            ("Pillar", "overheadconsole", "glm_ch1bumpglass", 0x3C, {materials.GLASS_OPACITY: 0.3}),
        ]
        for kind, part_name, shader, rp, params in cases:
            with self.subTest(shader=shader, rp=hex(rp)):
                mat = _mat(shader, params, name="gls_custom")
                model, mesh = _mesh_model(mat, part_name=part_name, render_pass=rp)
                tech, _, _ = materials._mesh_role(kind, part_name, mesh, mat, [1], True, set(), None, model=model)
                self.assertEqual(tech, "glass")
                # Confirm glass.slot_for classifies cabin "glass" under /lamp/ so InteriorGlass
                # never attaches windscreen/door crack/shard donor overlays.
                self.assertIn("/lamp/", glass.slot_for("interior", (0.0, 1.0, 0.5), (0.0, 0.0, 1.0), tech)[1])

    def test_preserves_gauge_covers_emissive_opaque_and_non_transmissive_passes(self):
        # Gauge cluster and pod covers stay "interior" in _mesh_role for driver_binding deduplication.
        for kind, part_name in (("Gauges", "glassgaugecluster"), ("Dash", "glassgaugepod")):
            mat = _mat("int_simpleglass", {materials.GLASS_OPACITY: 0.02}, name="id13_gls_clear")
            model, mesh = _mesh_model(mat, part_name=part_name, render_pass=0x1C)
            tech, _, _ = materials._mesh_role(kind, part_name, mesh, mat, [1], True, set(), None, model=model)
            self.assertEqual(tech, "interior")

        # CLEAR_GAUGE_GLASS on Dash/CenterStack stays "interior" for driver_binding's glass_<part>_fh4 route.
        clear_mat = _mat("int_simpleglass", dict(materials.CLEAR_GAUGE_GLASS), name="id13_gls_clear")
        model, mesh = _mesh_model(clear_mat, part_name="dashstructure", render_pass=0x1C)
        tech, _, _ = materials._mesh_role("Dash", "dashstructure", mesh, clear_mat, [1], True, set(), None, model=model)
        self.assertEqual(tech, "interior")

        # Emissive, opacity>=1.0, and opaque pass 0x11 stay "interior".
        for shader, rp, params in (
            (
                "int_gls_ch1glossopacityemissive",
                0x1C,
                {fh4_lamps.EMISSIVE_ENABLED: True, materials.GLASS_OPACITY: 0.02},
            ),
            ("int_simpleglass", 0x1C, {materials.GLASS_OPACITY: 1.0}),
            ("int_simpleglass", 0x11, {materials.GLASS_OPACITY: 0.02}),
            ("glm_ch2bumpch1mask", 0x3C, {materials.RIDGED_OPACITY: 1.0}),
            ("glm_ch1bumpglass", 0x3C, {fh4_lamps.LIGHT_OFFSET: 1, materials.GLASS_OPACITY: 0.2}),
        ):
            with self.subTest(shader=shader, rp=hex(rp), params=params):
                mat = _mat(shader, params, name="gls_custom")
                model, mesh = _mesh_model(mat, part_name="overheadconsole", render_pass=rp)
                tech, _, _ = materials._mesh_role(
                    "Pillar", "overheadconsole", mesh, mat, [1], True, set(), None, model=model
                )
                self.assertEqual(tech, "interior")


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
