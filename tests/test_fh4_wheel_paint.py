"""Offline unit tests for FH4 carpaint_standard wheel metallic/diffuse/gloss decoder (#1240 PR 5)."""

from __future__ import annotations

import math
import struct
import unittest
from types import SimpleNamespace as Obj

from dsfforza.convert import fh4, fh4_emblems, paint
from dsfforza.convert.fh4 import materials, wheels
from dsfforza.formats import dds


def _keys():
    return Obj(
        DiffuseColorAColorParam=0xEF5CCE09,
        ColorColorParam=0x57C321A6,
        ColorGroupColorParam=0x73A9E2DF,
        DiffuseColorGroupColorParam=0xF51639BE,
        DiffuseColorColorParam=0x63040D89,
        UniqueBaseColorColorParam=materials.CARPAINT_UNIQUE_COLOUR,
        PaintColorGroupColorParam=materials.CARPAINT_GROUP_COLOUR,
        PaintColorColorParam=materials.CARPAINT_BASE_COLOUR,
        UniqueBaseColorSwitchBool=materials.CARPAINT_UNIQUE_COL_SWITCH,
        ColorGroupSwitchBool=materials.CARPAINT_GROUP_SWITCH,
        CH1DiffuseTextureSwitchBool=materials.CARPAINT_DIFFUSE_TEX_SWITCH,
    )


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

    return {"ShaderParameterName": _keys(), "Texture": _Texture}


def _carpaint_params(overrides: dict | None = None) -> dict:
    base = {
        materials.CARPAINT_UNIQUE_COLOUR: (0.262251, 0.011612, 0.001214, 1.0),
        materials.CARPAINT_GROUP_COLOUR: (0.0, 1.0, 0.0, 1.0),
        materials.CARPAINT_BASE_COLOUR: (0.871367, 0.871367, 0.871367, 1.0),
        materials.CARPAINT_METALLIC_F0: (0.913183, 0.921494, 0.924524, 1.0),
        materials.CARPAINT_CLEARCOAT_GLOSS: (1.0, 1.0, 1.0, 0.0),
        materials.CARPAINT_DIFFUSE_SCALE: 0.0,
        materials.CARPAINT_FLAKE_GLOSS: 0.559,
        materials.CARPAINT_METALLIC_WEIGHT: 0.8,
        materials.CARPAINT_CLEARCOAT_SCALE: 1.0,
        materials.CARPAINT_UNIQUE_TEX_SWITCH: False,
        materials.CARPAINT_GROUP_SWITCH: False,
        materials.CARPAINT_DIFFUSE_TEX_SWITCH: False,
        materials.CARPAINT_UNIQUE_COL_SWITCH: False,
        materials.CARPAINT_METALLIC_MAP_SWITCH: False,
    }
    if overrides:
        base.update(overrides)
    return base


def _mat(values: dict, paths: dict | None = None, *, shader: str = "carpaint_standard", name: str = "rim") -> Obj:
    fields = {k: Obj(value=v) for k, v in values.items()}
    fields.update({k: Obj(path=p) for k, p in (paths or {}).items()})
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


def _srgb(rgb):
    return tuple(round(paint.linear_to_srgb(x) * 255) for x in rgb)


class BindWheelPaintTests(unittest.TestCase):
    def test_bind_retains_type0_metallic_f0_idempotently(self):
        class FakeStream:
            def __init__(self, payload: bytes):
                self._buf = payload
                self._pos = 0

            def tell(self):
                return self._pos

            def seek(self, n):
                self._pos += n

            def __getitem__(self, item):
                return self._buf[item]

        class FakeParam:
            def __init__(self, h: int, kind: int):
                self.hash = h
                self.type = kind

            def deserialize(self, stream):
                if self.type == 0:
                    stream.seek(16)

        ns = {"ShaderParameter": FakeParam}
        materials.bind_wheel_paint(ns)
        first_fn = FakeParam.deserialize
        materials.bind_wheel_paint(ns)
        self.assertIs(FakeParam.deserialize, first_fn)

        gold = (1.0, 0.766, 0.336, 1.0)
        p_gold = FakeParam(materials.CARPAINT_METALLIC_F0, 0)
        p_gold.deserialize(FakeStream(struct.pack("<4f", *gold)))
        self.assertEqual(tuple(round(x, 3) for x in p_gold.value), gold)

        p_other = FakeParam(123456, 0)
        p_other.deserialize(FakeStream(struct.pack("<4f", *gold)))
        self.assertFalse(hasattr(p_other, "value"))
        p_color = FakeParam(materials.CARPAINT_METALLIC_F0, 1)
        p_color.deserialize(FakeStream(b""))
        self.assertFalse(hasattr(p_color, "value"))


class CarpaintWheelDecodeTests(unittest.TestCase):
    def test_gold_bronze_gunmetal_and_aluminum_metallic_rims(self):
        # SUB_Impreza22b_98 / ARI_Atom_13 gold rim: DS=0, wm=1.0, F0=(1.0, 0.766, 0.336).
        gold_mat = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_BASE_COLOUR: (0.745404, 0.768151, 0.745404, 1.0),
                    materials.CARPAINT_METALLIC_F0: (1.0, 0.766, 0.336, 1.0),
                    materials.CARPAINT_DIFFUSE_SCALE: 0.0,
                    materials.CARPAINT_METALLIC_WEIGHT: 1.0,
                    materials.CARPAINT_FLAKE_GLOSS: 0.65,
                }
            )
        )
        wp = materials.decode_carpaint_wheel(_ns(), gold_mat)
        self.assertIsNotNone(wp)
        self.assertEqual(_srgb(wp.base_reflectance), (224, 202, 137))
        self.assertEqual(wp.diffuse, (0.0, 0.0, 0.0))
        self.assertEqual(wp.metallic_f0, (1.0, 0.766, 0.336))
        self.assertEqual(wp.flake_gloss, 0.65)
        self.assertEqual(wp.clearcoat_gloss, 1.0)

        # Bronze: DS=0, wm=1.0, F0=(0.625, 0.425, 0.21), paint=(0.871, 0.871, 0.871).
        bronze_mat = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_METALLIC_F0: (0.625, 0.425, 0.21, 1.0),
                    materials.CARPAINT_DIFFUSE_SCALE: 0.0,
                    materials.CARPAINT_METALLIC_WEIGHT: 1.0,
                }
            )
        )
        wp_bronze = materials.decode_carpaint_wheel(_ns(), bronze_mat)
        self.assertIsNotNone(wp_bronze)
        self.assertEqual(_srgb(wp_bronze.base_reflectance), (195, 164, 119))

        # FOR_BroncoBJ_75 dark titanium: DS=0, wm=0.8, F0=(0.55, 0.556, 0.554).
        ti_mat = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_METALLIC_F0: (0.55, 0.556, 0.554, 1.0),
                    materials.CARPAINT_DIFFUSE_SCALE: 0.0,
                    materials.CARPAINT_METALLIC_WEIGHT: 0.8,
                }
            )
        )
        wp_ti = materials.decode_carpaint_wheel(_ns(), ti_mat)
        self.assertIsNotNone(wp_ti)
        self.assertEqual(_srgb(wp_ti.base_reflectance), (166, 167, 167))

        # AST_DBS_09 bright aluminum: DS=0, wm=0.8, F0=(0.913, 0.921, 0.925).
        al_mat = _mat(_carpaint_params())
        wp_al = materials.decode_carpaint_wheel(_ns(), al_mat)
        self.assertIsNotNone(wp_al)
        self.assertEqual(_srgb(wp_al.base_reflectance), (209, 210, 210))

    def test_diffuse_clamp_075_on_white_painted_wheels(self):
        # HON_NSXR_92 Championship White: paint=0.871367, DS=1.0 -> D clamped to 0.75, wm=0.5.
        mat = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_DIFFUSE_SCALE: 1.0,
                    materials.CARPAINT_METALLIC_WEIGHT: 0.5,
                    materials.CARPAINT_FLAKE_GLOSS: 0.0,
                }
            )
        )
        wp = materials.decode_carpaint_wheel(_ns(), mat)
        self.assertIsNotNone(wp)
        self.assertEqual(wp.diffuse, (0.75, 0.75, 0.75))
        expected = tuple(0.5 * 0.75 + 0.5 * 0.871367 * f for f in (0.913183, 0.921494, 0.924524))
        self.assertEqual(_srgb(wp.base_reflectance), _srgb(expected))

    def test_gloss_and_matte_black_wheels_are_not_lifted_by_clearcoat(self):
        # BMW_M4_14 gloss black (r7=0.007, DS=0.9, wm=0.5) & POR_911GT3RS_16 matte black hub (r7=0.0176, DS=1, wm=0.25).
        gloss_blk = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_BASE_COLOUR: (0.007, 0.007, 0.007, 1.0),
                    materials.CARPAINT_DIFFUSE_SCALE: 0.9,
                    materials.CARPAINT_METALLIC_WEIGHT: 0.5,
                }
            )
        )
        matte_blk = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_BASE_COLOUR: (0.017642, 0.017642, 0.017642, 1.0),
                    materials.CARPAINT_DIFFUSE_SCALE: 1.0,
                    materials.CARPAINT_METALLIC_WEIGHT: 0.25,
                    materials.CARPAINT_CLEARCOAT_GLOSS: (0.521, 0.521, 0.521, 0.0),
                }
            )
        )
        wp_g = materials.decode_carpaint_wheel(_ns(), gloss_blk)
        wp_m = materials.decode_carpaint_wheel(_ns(), matte_blk)
        self.assertIsNotNone(wp_g)
        self.assertIsNotNone(wp_m)
        self.assertEqual(_srgb(wp_g.base_reflectance), (19, 19, 19))
        self.assertEqual(_srgb(wp_m.base_reflectance), (36, 36, 36))
        self.assertAlmostEqual(wp_m.clearcoat_gloss, 0.521, places=4)

    def test_color_group_switch_and_unique_base_color_switch(self):
        # FOR_MustangGT_18 ColorGroupSwitchBool=True: uses [1] PaintColorGroup with DS=0.3, wm=0.7.
        grp_mat = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_GROUP_SWITCH: True,
                    materials.CARPAINT_GROUP_COLOUR: (0.038204, 0.045186, 0.045186, 1.0),
                    materials.CARPAINT_BASE_COLOUR: (1.0, 0.0, 0.0, 1.0),
                    materials.CARPAINT_DIFFUSE_SCALE: 0.3,
                    materials.CARPAINT_METALLIC_WEIGHT: 0.7,
                }
            )
        )
        wp_grp = materials.decode_carpaint_wheel(_ns(), grp_mat)
        self.assertIsNotNone(wp_grp)
        self.assertEqual(_srgb(wp_grp.base_reflectance), (46, 51, 51))

        # FOR_EscortRS_86 UniqueBaseColorSwitchBool=True: r6 = [0] UniqueBaseColor, metallic = [2] * [3].
        uniq_mat = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_UNIQUE_COL_SWITCH: True,
                    materials.CARPAINT_UNIQUE_COLOUR: (0.412543, 0.407240, 0.401978, 1.0),
                    materials.CARPAINT_BASE_COLOUR: (0.964686, 0.964686, 0.973445, 1.0),
                    materials.CARPAINT_METALLIC_F0: (0.55, 0.556, 0.554, 1.0),
                    materials.CARPAINT_DIFFUSE_SCALE: 0.247826,
                    materials.CARPAINT_METALLIC_WEIGHT: 0.510870,
                    materials.CARPAINT_CLEARCOAT_GLOSS: (0.913099, 0.0, 0.0, 0.0),
                    materials.CARPAINT_CLEARCOAT_SCALE: 0.794,
                }
            )
        )
        wp_uniq = materials.decode_carpaint_wheel(_ns(), uniq_mat)
        self.assertIsNotNone(wp_uniq)
        self.assertEqual(_srgb(wp_uniq.base_reflectance), (183, 183, 183))
        self.assertAlmostEqual(wp_uniq.clearcoat_gloss, 0.913099 * 0.794, places=5)

    def test_metallic_weight_map_switch_reads_t22_red(self):
        # [15].w = True -> w_m from T22[31].r (hash 729748373), ignoring [10].y.
        ns = _ns({"met.swatchbin": _bc4_const_dds(128)})
        mat = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_METALLIC_MAP_SWITCH: True,
                    materials.CARPAINT_METALLIC_WEIGHT: 0.0,
                    materials.CARPAINT_DIFFUSE_SCALE: 0.0,
                    materials.CARPAINT_BASE_COLOUR: (1.0, 1.0, 1.0, 1.0),
                    materials.CARPAINT_METALLIC_F0: (1.0, 0.5, 0.0, 1.0),
                }
            ),
            {materials.CARPAINT_METALLIC_MAP: "met.swatchbin"},
        )
        wp = materials.decode_carpaint_wheel(ns, mat)
        self.assertIsNotNone(wp)
        w = 128 / 255.0
        self.assertAlmostEqual(wp.metallic_weight, w, places=6)
        self.assertEqual(_srgb(wp.base_reflectance), _srgb((w, 0.5 * w, 0.0)))

    def test_fail_closed_on_missing_bool_nan_inf_and_malformed_fields(self):
        ns = _ns({"bad": b"not-a-dds"})
        bad_cases = [
            _mat(_carpaint_params(), shader="ext_simplemetal"),
            Obj(name="rim", params=Obj(shader_name="carpaint_standard", parameters=None)),
            # Non-bool or missing switches
            _mat({k: v for k, v in _carpaint_params().items() if k != materials.CARPAINT_GROUP_SWITCH}),
            _mat(_carpaint_params({materials.CARPAINT_GROUP_SWITCH: 0})),
            _mat(_carpaint_params({materials.CARPAINT_UNIQUE_COL_SWITCH: 1})),
            _mat(_carpaint_params({materials.CARPAINT_UNIQUE_TEX_SWITCH: None})),
            _mat(_carpaint_params({materials.CARPAINT_DIFFUSE_TEX_SWITCH: "false"})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_MAP_SWITCH: 0})),
            # Textured diffuse switches excluded from solid decoder
            _mat(_carpaint_params({materials.CARPAINT_UNIQUE_TEX_SWITCH: True})),
            _mat(_carpaint_params({materials.CARPAINT_DIFFUSE_TEX_SWITCH: True})),
            # Missing or malformed metallic F0 (2752865311)
            _mat({k: v for k, v in _carpaint_params().items() if k != materials.CARPAINT_METALLIC_F0}),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_F0: None})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_F0: (True, 0.5, 0.5, 1.0)})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_F0: (math.nan, 0.5, 0.5, 1.0)})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_F0: (math.inf, 0.5, 0.5, 1.0)})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_F0: (-0.1, 0.5, 0.5, 1.0)})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_F0: (1.2, 0.5, 0.5, 1.0)})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_F0: (0.5, 0.5)})),
            # Malformed numeric scalars (bools, NaN, Inf, out-of-range)
            _mat(_carpaint_params({materials.CARPAINT_DIFFUSE_SCALE: True})),
            _mat(_carpaint_params({materials.CARPAINT_DIFFUSE_SCALE: math.nan})),
            _mat(_carpaint_params({materials.CARPAINT_DIFFUSE_SCALE: -0.01})),
            _mat(_carpaint_params({materials.CARPAINT_DIFFUSE_SCALE: 1.5})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_WEIGHT: False})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_WEIGHT: math.inf})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_WEIGHT: -0.1})),
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_WEIGHT: 1.1})),
            _mat(_carpaint_params({materials.CARPAINT_FLAKE_GLOSS: True})),
            _mat(_carpaint_params({materials.CARPAINT_CLEARCOAT_SCALE: math.nan})),
            _mat(_carpaint_params({materials.CARPAINT_CLEARCOAT_GLOSS: (True, 0.0, 0.0, 0.0)})),
            _mat(_carpaint_params({materials.CARPAINT_CLEARCOAT_GLOSS: ()})),
            _mat(_carpaint_params({materials.CARPAINT_CLEARCOAT_GLOSS: "1.0"})),
            # Missing/corrupt metallic map when [15].w=True
            _mat(_carpaint_params({materials.CARPAINT_METALLIC_MAP_SWITCH: True})),
            _mat(
                _carpaint_params({materials.CARPAINT_METALLIC_MAP_SWITCH: True}),
                {materials.CARPAINT_METALLIC_MAP: "bad"},
            ),
            # Malformed UniqueBaseColor or DiffuseScale when [15].x=True
            _mat(
                _carpaint_params(
                    {
                        materials.CARPAINT_UNIQUE_COL_SWITCH: True,
                        materials.CARPAINT_UNIQUE_COLOUR: (math.nan, 0.0, 0.0, 1.0),
                    }
                )
            ),
            _mat(
                _carpaint_params(
                    {
                        materials.CARPAINT_UNIQUE_COL_SWITCH: True,
                        materials.CARPAINT_DIFFUSE_SCALE: True,
                    }
                )
            ),
        ]
        for mat in bad_cases:
            with self.subTest(mat=mat):
                self.assertIsNone(materials.decode_carpaint_wheel(ns, mat))


class WheelPipelineIntegrationTests(unittest.TestCase):
    def test_decode_wheel_paints_only_zero_mask_solid_non_emblem(self):
        ns = _ns()
        gold_rim = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_BASE_COLOUR: (0.745404, 0.768151, 0.745404, 1.0),
                    materials.CARPAINT_METALLIC_F0: (1.0, 0.766, 0.336, 1.0),
                    materials.CARPAINT_DIFFUSE_SCALE: 0.0,
                    materials.CARPAINT_METALLIC_WEIGHT: 1.0,
                }
            ),
            name="rim",
        )
        # Non-zero paint mask (e.g. body-linked mask=1 or finish group 262144) stays untouched.
        body_linked = _mat(_carpaint_params(), name="rim2")
        # Emblem-routed slot stays untouched.
        emblem_slot = _mat(_carpaint_params(), name="wheel_badge")
        emblem_slot.wheel_emblem = fh4_emblems.PaintCutout((220, 0, 0), b"")
        # Textured CH1 diffuse decal stays untouched.
        tex_decal = _mat(_carpaint_params({materials.CARPAINT_DIFFUSE_TEX_SWITCH: True}), name="detail")
        # Malformed zero-mask wheel paint fails closed without falling back to legacy wheel_paint or UniqueBaseColor.
        malformed = _mat(
            {k: v for k, v in _carpaint_params().items() if k != materials.CARPAINT_METALLIC_F0}, name="hub"
        )
        malformed.wheel_paint = (0.871, 0.871, 0.871, 1.0)

        model = Obj(materials=[gold_rim, body_linked, emblem_slot, tex_decal, malformed])
        att = Obj(paint_flags={"rim": 0, "rim2": 1, "wheel_badge": 0, "detail": 0, "hub": 0})
        wheels._decode_wheel_paints(ns, model, att)

        self.assertTrue(gold_rim.wheel_carpaint)
        self.assertIsInstance(gold_rim.wheel_paint_pbr, materials.WheelPaint)
        self.assertEqual(fh4.swatch(ns, gold_rim), (224, 202, 137))

        self.assertFalse(getattr(body_linked, "wheel_carpaint", False))
        self.assertFalse(getattr(emblem_slot, "wheel_carpaint", False))
        self.assertFalse(getattr(tex_decal, "wheel_carpaint", False))

        self.assertTrue(malformed.wheel_carpaint)
        self.assertFalse(hasattr(malformed, "wheel_paint"))
        self.assertIsNone(fh4.swatch(ns, malformed))

    def test_non_wheel_carpaint_standard_is_completely_unchanged(self):
        # Non-wheel carpaint_standard (without wheel_carpaint marker) keeps its existing swatch() path.
        ns = _ns()
        body_trim = _mat(
            _carpaint_params(
                {
                    materials.CARPAINT_GROUP_SWITCH: True,
                    materials.CARPAINT_GROUP_COLOUR: (0.5, 0.25, 0.1, 1.0),
                    materials.CARPAINT_DIFFUSE_SCALE: 0.0,
                    materials.CARPAINT_METALLIC_WEIGHT: 0.5,
                }
            ),
            name="spoiler_trim",
        )
        self.assertEqual(fh4.swatch(ns, body_trim), _srgb((0.5, 0.25, 0.1)))

    def test_wheel_plan_preserves_distinct_per_slot_paint_scale_on_shared_rgb(self):
        # Verify dsf_materials/wheel_plan.py _scene_wheel_solids isolates rim (0.65) vs rim2 (1.0)
        # even when both share the same decoded gold swatch RGB on Sheets.
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza_materials as fm

        atlas_rgba = bytearray(4 * 4 * 4)
        for i in range(0, len(atlas_rgba), 4):
            atlas_rgba[i : i + 4] = (224, 202, 137, 255)
        atlas = (4, 4, bytes(atlas_rgba))
        m_rim = fm.SubMaterial("rim", fm.TEXTURED, fm.WHEEL, "swatch", (0.0, 1.0, 0.0, 1.0), (0.5, 0.5, 0.5, 0.5))
        m_rim2 = fm.SubMaterial("rim2", fm.TEXTURED, fm.WHEEL, "swatch", (0.0, 1.0, 0.0, 1.0), (0.5, 0.5, 0.5, 0.5))
        sub_rim = Obj(lod=1, material="rim")
        sub_rim2 = Obj(lod=1, material="rim2")
        sec = Obj(subsections=[sub_rim, sub_rim2])

        class _Harness(dm.wheel_plan._WheelPlanMixin):
            def __init__(self):
                self._map = {id(sub_rim): m_rim, id(sub_rim2): m_rim2}

            def submaterial(self, _sec, sub):
                return self._map[id(sub)]

        scales: dict[str, float] = {}
        ok = _Harness()._scene_wheel_solids([sec], {1}, {}, atlas, scales)
        self.assertTrue(ok)
        self.assertEqual(scales, {"rim": 0.65, "rim2": 1.0})
        self.assertEqual(m_rim.colour, (185, 167, 112, 255))
        self.assertEqual(m_rim2.colour, (224, 202, 137, 255))


if __name__ == "__main__":
    unittest.main()
