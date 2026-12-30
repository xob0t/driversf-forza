"""Unit tests for FH4 sparetire/tiretread swatches, carpaint_standard_interior, and ch1 cutout baking."""

import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import MagicMock

import numpy as np

from dsfforza.convert import decals, fh4, fh4_forzavista, fh4_paint, paint
from dsfforza.convert import fh4_badge_bake as bake
from dsfforza.convert import fh4_emblems as em
from dsfforza.convert import fh4_ext_badges as ext
from dsfforza.convert.fh4 import materials as mat_mod
from dsfforza.formats import dds


def _dds(fmt: int, blocks: bytes, *, w: int = 8, h: int = 4) -> bytes:
    return dds.dds_header(w, h, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0) + blocks


def _bc4_half(left: int = 0, right: int = 255) -> bytes:
    return _dds(em.BC4, bytes([left]) * 8 + bytes([right]) * 8)


def _rgba_dds(rgb: tuple[int, int, int], *, a: int = 255, fmt: int = 28, w: int = 8, h: int = 4) -> bytes:
    px = bytes((*rgb, a)) * (w * h)
    return _dds(fmt, px, w=w, h=h)


def _ink(d, f) -> tuple[int, int, int]:
    bias = decals.spec("wheel_emblem", {}).gloss[2]
    r = np.broadcast_to(np.asarray(d, dtype=float) * (1.0 - np.asarray(f, dtype=float)) + np.asarray(f, dtype=float), 3)
    return tuple(round(255 * paint.linear_to_srgb(float(np.clip((x - bias) / (1.0 - bias), 0.0, 1.0)))) for x in r)


def _carpaint_keys():
    return Obj(
        DiffuseColorAColorParam="diff_a",
        ColorColorParam="col",
        ColorGroupColorParam="col_g",
        DiffuseColorGroupColorParam="diff_g",
        DiffuseColorColorParam="diff",
        UniqueBaseColorColorParam="unique_col",
        PaintColorGroupColorParam="group_col",
        PaintColorColorParam="paint_col",
        UniqueBaseColorSwitchBool="unique_on",
        CH1DiffuseTextureSwitchBool="diff_tex_on",
        ColorGroupSwitchBool="group_on",
    )


def _carpaint_mat(shader="carpaint_standard_interior", name="carPaint_interior", **overrides):
    defaults = {
        "unique_on": False,
        "diff_tex_on": False,
        "group_on": False,
        "unique_col": (0.095, 0.0, 0.036, 1.0),  # crimson (87, 0, 54)
        "group_col": (0.008, 0.008, 0.008, 1.0),
        "paint_col": (0.768, 0.863, 1.0, 1.0),
    }
    fields = {k: Obj(value=v) for k, v in (defaults | overrides).items()}
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


def _ch1_mat(
    *,
    opac_path=r"Game:\Media\cars\for_svtraptor_12\textures\livery\swatches\for_livery_053_opac_0.swatchbin",
    emission_path=r"Game:\Media\cars\_library\textures\globaltextures\swatches\flatcolor_maskonechnblack_0.swatchbin",
    use_opacity=True,
    overlay=False,
    diff_map=False,
    base_map=False,
    lerp=False,
    tiling=(1.0, 1.0),
    diff_tiling=(1.0, 1.0),
    gloss_tiling=(1.0, 1.0),
    base_col=(0.006995, 0.006995, 0.006995, 1.0),
    diff_mult=(0.5, 0.5, 0.5, 1.0),
    col=(1.0, 1.0, 1.0, 1.0),
    mult=(0.04, 0.04, 0.04, 1.0),
    first=(0.55, 0.56, 0.55, 1.0),
):
    params = {
        em.USE_OPACITY: Obj(value=use_opacity),
        em.OVERLAY: Obj(value=overlay),
        em.DIFFUSE_MAP: Obj(value=diff_map),
        em.BASE_MAP: Obj(value=base_map),
        em.LERP: Obj(value=lerp),
        em.OPACITY: Obj(path=opac_path),
        em.EMISSION_MAP: Obj(path=emission_path),
        em.TILING: Obj(value=tiling),
        em.BADGE_DIFFUSE_MAP: Obj(path="diff_map"),
        em.BADGE_DIFFUSE_TILING: Obj(value=diff_tiling),
        em.GLOSS: Obj(path="gloss_map"),
        em.BADGE_GLOSS_TILING: Obj(value=gloss_tiling),
        em.BASE_COLOUR: Obj(value=base_col),
        bake.DIFF_CH1_MULT: Obj(value=diff_mult),
        em.COLOUR: Obj(value=col),
        em.MULTIPLIER: Obj(value=mult),
        em.FIRST: Obj(value=first),
    }
    return Obj(name="carpaint_SideLivery", params=Obj(shader_name=bake.DIFF_CH1_EMISSIVE, parameters=params))


class SpareTireSwatchTests(unittest.TestCase):
    def test_sparetire_and_sparetirech1_reflectance(self):
        for shader in ("sparetire", "sparetirech1"):
            mat = Obj(
                name="tiretread",
                params=Obj(shader_name=shader, parameters={em.MULTIPLIER: Obj(value=(0.04, 0.04, 0.04, 1.0))}),
            )
            self.assertEqual(fh4.swatch({}, mat), (60, 60, 61))
            self.assertEqual(fh4_forzavista.swatch({}, mat), (60, 60, 61))

    def test_sparetire_fails_closed_on_invalid_or_mock_f0(self):
        for bad in (None, (1.5, 0.04, 0.04), (-0.01, 0.04, 0.04), (float("nan"), 0.04, 0.04), (True, 0, 0)):
            params = {} if bad is None else {em.MULTIPLIER: Obj(value=bad)}
            mat = Obj(name="sidewall02", params=Obj(shader_name="sparetire", parameters=params))
            self.assertIsNone(fh4.swatch({}, mat))
        mock_mat = Obj(name="sidewall02", params=Obj(shader_name="sparetire", parameters=MagicMock()))
        self.assertIsNone(fh4.swatch({}, mock_mat))

    def test_tiretread_clean_and_fail_closed_switches(self):
        good = Obj(
            name="tiretread",
            params=Obj(
                shader_name="tiretread",
                parameters={
                    mat_mod.TIRETREAD_LETTERS_SWITCH: Obj(value=False),
                    mat_mod.TIRETREAD_F0_LERP_SWITCH: Obj(value=False),
                },
            ),
        )
        self.assertEqual(fh4.swatch({}, good), (58, 57, 58))
        self.assertEqual(fh4_forzavista.swatch({}, good), (58, 57, 58))
        for sw1, sw2 in ((True, False), (False, True), (None, False), (False, MagicMock())):
            params = {}
            if sw1 is not None:
                params[mat_mod.TIRETREAD_LETTERS_SWITCH] = Obj(value=sw1)
            if sw2 is not None:
                params[mat_mod.TIRETREAD_F0_LERP_SWITCH] = Obj(value=sw2)
            mat = Obj(name="tiretread", params=Obj(shader_name="tiretread", parameters=params))
            self.assertIsNone(fh4.swatch({}, mat))

    def test_tiretread_whitewall_reflectance_and_fail_closed(self):
        # CHE_BelAir_57 SLOD whitewall linear diffuse ~0.663, F0=0.04 -> sRGB (215, 215, 215)
        mat = Obj(
            name="whitewall",
            params=Obj(
                shader_name="tiretread_whitewall",
                parameters={
                    mat_mod.TIRETREAD_WHITEWALL_DIFFUSE: Obj(value=(0.665, 0.665, 0.665, 1.0)),
                    em.MULTIPLIER: Obj(value=(0.04, 0.04, 0.04, 1.0)),
                },
            ),
        )
        self.assertEqual(fh4.swatch({}, mat), (215, 215, 215))
        del mat.params.parameters[mat_mod.TIRETREAD_WHITEWALL_DIFFUSE]
        self.assertIsNone(fh4.swatch({}, mat))


class CarpaintInteriorAndGuardTests(unittest.TestCase):
    def setUp(self):
        self.keys = _carpaint_keys()
        self.ns = {
            "ShaderParameterName": self.keys,
            "manufacturer_groups": {
                29: (210 / 255.0, 14 / 255.0, 26 / 255.0),
                3840: (38 / 255.0, 38 / 255.0, 41 / 255.0),
                61440: (8 / 255.0, 8 / 255.0, 8 / 255.0),
            },
        }

    def _apply(self, mat, flags, *, wheel=False, ns=None):
        lib = Obj(ns=self.ns if ns is None else ns, read=lambda p: p, model=lambda _: Obj(materials=[mat]))
        return fh4_paint.apply(lib, Obj(path="m", paint_flags=flags), wheel=wheel).materials[0]

    def test_carpaint_standard_interior_promotes_primary_masks_only(self):
        for flag in (1, 4, 8, 16):
            mat = self._apply(_carpaint_mat(), {"carPaint_interior": flag})
            self.assertTrue(getattr(mat, "primary_paint", False))
            self.assertEqual(fh4.role("Platform", "doorsill", mat), "body_fh4")
        for flag in (0, 2, 256, 512, 4096, 65536):
            mat = self._apply(_carpaint_mat(), {"carPaint_interior": flag})
            self.assertFalse(getattr(mat, "primary_paint", False))
            self.assertEqual(fh4.role("Platform", "doorsill", mat), "dsf_trim_art")
        # Override bundle (absent from paint_flags) is never promoted.
        overridden = self._apply(_carpaint_mat(), {})
        self.assertFalse(getattr(overridden, "primary_paint", False))

    def test_mfr_paint_stamps_cabin_primary_and_secondary_masks_without_promoting(self):
        # Cabin door card (MER_SLSAMG_11): role is interior, swatch takes seq=0 group 29.
        door_card = self._apply(_carpaint_mat(), {"carPaint_interior": 1})
        self.assertEqual(fh4.role("Doors", "doorcardlf", door_card), "interior")
        self.assertEqual(fh4.swatch(self.ns, door_card), (210, 14, 26))

        # Secondary masks (DOD_Demon_18 mask=256/512, DOD_Dart_68 mask=4096): not primary, takes mfr swatch.
        sec = self._apply(
            _carpaint_mat(shader="carpaint_standard", name="carPaint_secondary"), {"carPaint_secondary": 256}
        )
        self.assertFalse(getattr(sec, "primary_paint", False))
        self.assertEqual(fh4.swatch(self.ns, sec), (38, 38, 41))
        tert = self._apply(_carpaint_mat(name="metalpainted"), {"metalpainted": 4096})
        self.assertFalse(getattr(tert, "primary_paint", False))
        self.assertEqual(fh4.swatch(self.ns, tert), (8, 8, 8))

        # ColorGroupSwitchBool=True (JEE_Wrangler_12 wrangler/rubicon_badge): keeps PaintColorGroupColorParam.
        cg = self._apply(
            _carpaint_mat(shader="carpaint_standard", name="wrangler", group_on=True),
            {"wrangler": 2},
            ns={**self.ns, "manufacturer_groups": {2: (1.0, 0.0, 0.0)}},
        )
        self.assertFalse(hasattr(cg, "mfr_paint"))
        self.assertEqual(fh4.swatch(self.ns, cg), (22, 22, 22))

    def test_unique_base_switch_guard_never_falls_through_to_disabled_crimson(self):
        for shader in ("carpaint_standard", "carpaint_standard_interior"):
            # UniqueBaseColorSwitchBool=False, ColorGroupSwitchBool=False -> PaintColorColorParam
            mat = _carpaint_mat(shader=shader, paint_col=(0.0, 1.0, 0.0, 1.0))
            self.assertEqual(fh4.swatch(self.ns, mat), (0, 255, 0))
            # UniqueBaseColorSwitchBool=False, ColorGroupSwitchBool=True -> PaintColorGroupColorParam
            mat_g = _carpaint_mat(shader=shader, group_on=True, group_col=(0.0, 0.0, 1.0, 1.0))
            self.assertEqual(fh4.swatch(self.ns, mat_g), (0, 0, 255))
            # Missing PaintColorColorParam with UniqueBaseColorSwitchBool=False -> None (never crimson!)
            mat_missing = _carpaint_mat(shader=shader)
            del mat_missing.params.parameters["paint_col"]
            self.assertIsNone(fh4.swatch(self.ns, mat_missing))
            # UniqueBaseColorSwitchBool=True -> UniqueBaseColorColorParam IS active and returned
            mat_u = _carpaint_mat(shader=shader, unique_on=True, unique_col=(1.0, 0.0, 0.0, 1.0))
            self.assertEqual(fh4.swatch(self.ns, mat_u), (255, 0, 0))

    def test_mock_mfr_paint_and_partial_keys_do_not_crash(self):
        mat = _carpaint_mat()
        mat.mfr_paint = MagicMock()
        self.assertEqual(fh4.swatch(self.ns, mat), (227, 239, 255))
        partial_keys = Obj(
            DiffuseColorAColorParam="diff_a",
            ColorColorParam="col",
            ColorGroupColorParam="col_g",
            DiffuseColorGroupColorParam="diff_g",
            DiffuseColorColorParam="diff",
            UniqueBaseColorColorParam="unique_col",
            PaintColorGroupColorParam="group_col",
            PaintColorColorParam="paint_col",
        )
        partial_ns = {"ShaderParameterName": partial_keys}
        # Partial stub lacks switch keys: does not raise AttributeError.
        self.assertIsNotNone(fh4.swatch(partial_ns, mat))

    def test_mfr_finish_rgb_rejects_malformed_channels(self):
        for bad in (
            (float("nan"), 0.5, 0.5),
            (float("inf"), 0.5, 0.5),
            (-0.1, 0.5, 0.5),
            (1.1, 0.5, 0.5),
            (True, 0.5, 0.5),
            (MagicMock(), 0.5, 0.5),
            ("0.5", 0.5, 0.5),
            (0.5, 0.5),
        ):
            self.assertIsNone(fh4_paint._mfr_finish_rgb(256, {3840: bad}))
            mat = self._apply(
                _carpaint_mat(shader="carpaint_standard", name="carPaint_secondary"),
                {"carPaint_secondary": 256},
                ns={**self.ns, "manufacturer_groups": {3840: bad}},
            )
            self.assertFalse(hasattr(mat, "mfr_paint"))


class Ch1CutoutBakeAndAtlasTests(unittest.TestCase):
    def test_ch1_not_in_cabin_forzavista_shaders(self):
        self.assertNotIn(bake.DIFF_CH1_EMISSIVE, bake.SHADERS)

    def test_bake_constant_diffuse_with_and_without_f0_lerp(self):
        mat = _ch1_mat(base_map=False, lerp=False)
        tile = bake.bake_badge(mat, lambda _: _bc4_half())
        self.assertTrue(tile.is_cutout)
        self.assertFalse(tile.clamp_alpha)
        self.assertEqual(tile.tiling, (1.0, 1.0))
        expected = _ink((0.006995, 0.006995, 0.006995), (0.04, 0.04, 0.04))
        self.assertEqual(tuple(tile.rgba[0, 0]), (*expected, 0))
        self.assertEqual(tuple(tile.rgba[0, 7]), (*expected, 255))

        # FOR_SVTRaptor_12 style: LERP=True blends FIRST (0.55..0.56) -> COLOUR*MULTIPLIER (0.04) via GLOSS.r
        mat_lerp = _ch1_mat(base_map=False, lerp=True)
        tile_l = bake.bake_badge(mat_lerp, lambda p: _bc4_half(0, 255) if p == "gloss_map" else _bc4_half(255, 255))
        self.assertEqual(tuple(tile_l.rgba[0, 0, :3]), _ink((0.006995, 0.006995, 0.006995), (0.55, 0.56, 0.55)))
        self.assertEqual(tuple(tile_l.rgba[0, 7, :3]), _ink((0.006995, 0.006995, 0.006995), (0.04, 0.04, 0.04)))

    def test_bake_mapped_diffuse_clamps_before_multiplier(self):
        # t17 = (0, 255, 128) linear UNORM -> clamp [0.02, 0.75] = (0.02, 0.75, 128/255) * (0.5, 0.5, 0.5)
        mat = _ch1_mat(base_map=True, lerp=False, diff_mult=(0.5, 0.5, 0.5, 1.0))
        diff_dds = _rgba_dds((0, 255, 128), fmt=28)
        tile = bake.bake_badge(mat, lambda p: diff_dds if p == "diff_map" else _bc4_half())
        d = (0.02 * 0.5, 0.75 * 0.5, (128 / 255.0) * 0.5)
        self.assertEqual(tuple(tile.rgba[0, 7]), (*_ink(d, (0.04, 0.04, 0.04)), 255))
        self.assertEqual(tile.rgba[0, 0, 3], 0)

    def test_ch1_fail_closed_guards(self):
        cases = [
            _ch1_mat(use_opacity=False),
            _ch1_mat(overlay=True),
            _ch1_mat(diff_map=True),
            _ch1_mat(emission_path=r"Game:\Media\cars\foo\textures\emissive_0.swatchbin"),
            _ch1_mat(base_map=True, tiling=(1.0, 1.0), diff_tiling=(2.0, 1.0)),
            _ch1_mat(lerp=True, tiling=(1.0, 1.0), gloss_tiling=(1.0, 2.0)),
        ]
        for mat in cases:
            with self.assertRaises(bake.UnsupportedBadgeError):
                bake.bake_badge(mat, lambda _: _bc4_half())

    def test_is_exterior_badge_selector_and_raptor_wrapped_uv_packing(self):
        mat = _ch1_mat()
        self.assertTrue(ext.is_exterior_badge("Doors", "doorlr", mat))
        self.assertTrue(ext.is_exterior_badge("Platform", "bodylivery", mat))
        self.assertFalse(ext.is_exterior_badge("Dash", "dash", mat))
        self.assertFalse(ext.is_exterior_badge("Doors", "doorcardlf", mat))
        self.assertFalse(ext.is_exterior_badge("Wheels", "rim", mat))
        # Non-art opacity path (screws) is rejected
        screw = _ch1_mat(opac_path=r"Game:\Media\cars\_library\textures\screws\swatches\screw_015_opac_0.swatchbin")
        self.assertFalse(ext.is_exterior_badge("Doors", "doorjamblf", screw))
        # USE_OPACITY=False rejected
        self.assertFalse(ext.is_exterior_badge("Doors", "doorlr", _ch1_mat(use_opacity=False)))
        # primary_paint=True rejected
        mat.primary_paint = True
        self.assertFalse(ext.is_exterior_badge("Doors", "doorlr", mat))
        mat.primary_paint = False
        # Mock parameters rejected safely
        self.assertFalse(
            ext.is_exterior_badge(
                "Doors", "doorlr", Obj(params=Obj(shader_name=bake.DIFF_CH1_EMISSIVE, parameters=MagicMock()))
            )
        )

        # FOR_SVTRaptor_12 bodyLivery_a_LOD3-style wrapped multi-island UVs (shifted by -28, -8)
        uvs = np.array(
            [
                (0.125, 1.0 - 0.25),
                (0.625, 1.0 - 0.25),
                (0.125, 1.0 - 0.75),
                (-27.875, 1.0 - (-7.75)),
                (-27.375, 1.0 - (-7.75)),
                (-27.875, 1.0 - (-7.25)),
            ],
            dtype=float,
        )
        model = Obj(uvs=[uvs])
        model.process_mesh = lambda _: (None, [(0, 1, 2), (3, 4, 5)], np.zeros((6, 3)), np.ones((6, 3)), 0, None)
        draw = ext.BadgeDraw("Platform", "bodylivery", model, object(), mat)
        plan = ext.plan_exterior_badges(
            [draw],
            Obj(resolve=str.lower),
            {"Texture": Obj(from_path=lambda _: Obj(buffer=_bc4_half()))},
        )
        self.assertEqual(plan.rejected, {})
        self.assertEqual(len(plan.cells), 1)
        route = plan.routes[id(draw.mesh)]
        self.assertEqual(route.material, ext.CUTOUT)
        np.testing.assert_allclose(route.uv[:3], route.uv[3:])


if __name__ == "__main__":
    unittest.main()
