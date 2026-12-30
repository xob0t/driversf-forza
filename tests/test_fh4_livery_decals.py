"""Unit tests for FH4 livery decals, windshield banners, ManufacturerColors seq=0 refs, and mip-step atlas packing."""

import io
import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import numpy as np
from tests.test_fh4_emblems import badge_metal_mat, bc7

from dsfforza.convert import decals, fh4, fh4_paint, paint
from dsfforza.convert import fh4_badge_bake as bake
from dsfforza.convert import fh4_emblems as em
from dsfforza.convert import fh4_ext_badges as ext
from dsfforza.formats import dds

REAL_LIVERY = (
    r"Game:\Media\cars\for_14_fiestagrc_17\textures\livery\swatches\for_14_fiestagrc_17_livery_001_diff_0.swatchbin"
)
MFR_LIVERY = r"Game:\Media\cars\dod_viperacr_16\textures\livery\swatches\dod_viperacr_16_livery_001_diff_0.swatchbin"
DEFAULT_CH1 = r"Game:\Media\_library\textures\swatches\defaultch1_diff_9fe16d5d-c41d-4be6-a49d-4b93d63527b9.swatchbin"
DEFAULT_SHADER = (
    r"Game:\Media\_library\textures\swatches\defaultshaderb_diff_c595a526-f754-40c4-95ae-493d5d4aa351.swatchbin"
)
DEFAULT_NORMAO = r"Game:\Media\_library\textures\carpacktypes\swatches\ch1_normao_diffopac_diff_9fe16d5d-c41d-4be6-a49d-4b93d63527b9.swatchbin"


def _dds(fmt: int, payload: bytes, *, w: int = 8, h: int = 4) -> bytes:
    return dds.dds_header(w, h, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0) + payload


def _rgba_dds(rgba: np.ndarray, *, fmt: int = 28) -> bytes:
    h, w = rgba.shape[:2]
    return _dds(fmt, np.ascontiguousarray(rgba, np.uint8).tobytes(), w=w, h=h)


def _ink(r_fh4) -> tuple[int, int, int]:
    bias = decals.spec("wheel_emblem", {}).gloss[2]
    r = np.broadcast_to(np.asarray(r_fh4, dtype=float), (3,))
    return tuple(round(255 * paint.linear_to_srgb(float(np.clip((x - bias) / (1.0 - bias), 0.0, 1.0)))) for x in r)


def _mfr_bin(layers: list[tuple[int, tuple[float, float, float], str]]) -> bytes:
    body = bytearray([1, len(layers)])
    for group, (r, g, b), ref in layers:
        raw = ref.encode("ascii")
        body += struct.pack("<I3fB", group, r, g, b, len(raw)) + raw
    size = len(body)
    pad = (-size) & 3
    header = bytearray(44)
    header[0:6] = b"burG\x01\x01"
    header[20:26] = b"LCNM\x01\x01"
    struct.pack_into("<III", header, 32, 44, size, size)
    return bytes(header) + bytes(body) + bytes(pad)


def _keys():
    return Obj(
        DiffuseColorAColorParam=1,
        ColorColorParam=1472405926,
        ColorGroupColorParam=2,
        DiffuseColorGroupColorParam=3,
        DiffuseColorColorParam=4,
        UniqueBaseColorColorParam=3933310910,
        PaintColorGroupColorParam=1352962,
        PaintColorColorParam=3234539552,
        UniqueBaseColorSwitchBool=3789039613,
        CH1DiffuseTextureSwitchBool=1902750849,
        ColorGroupSwitchBool=2013285020,
    )


def _carpaint_livery_mat(
    *,
    shader: str = bake.CARPAINT,
    name: str = "carPaint_livery",
    t17: str | None = REAL_LIVERY,
    ch1d: bool = True,
    alpha_on: bool = True,
    use_diff_alpha: bool = False,
    unique_on: bool = False,
    metal_map: bool = False,
    diffuse_scale: float = 1.0,
    w_m: float = 0.0,
    f0_m: tuple[float, float, float, float] | None = (0.913, 0.921, 0.925, 1.0),
    paint_col: tuple[float, float, float, float] = (0.1, 0.2, 0.3, 1.0),
    unique_col: tuple[float, float, float, float] = (0.26225, 0.01161, 0.00121, 1.0),  # unused red (140, 28, 4)
    group_col: tuple[float, float, float, float] = (0.0, 1.0, 0.0, 1.0),
):
    params = {
        bake.PAINT_DIFFUSE_TEX_SWITCH: Obj(value=ch1d),
        bake.PAINT_UNIQUE_COL_SWITCH: Obj(value=unique_on),
        bake.PAINT_METALLIC_MAP_SWITCH: Obj(value=metal_map),
        bake.PAINT_ALPHA_SWITCH: Obj(value=alpha_on),
        em.PAINT_USE_DIFFUSE_ALPHA: Obj(value=use_diff_alpha),
        em.PAINT_OPACITY_MAP: Obj(path="unused_t16_opac"),
        bake.PAINT_DIFFUSE_SCALE: Obj(value=diffuse_scale),
        bake.PAINT_METALLIC_WEIGHT: Obj(value=w_m),
        bake.PAINT_BASE_COLOUR: Obj(value=paint_col),
        3933310910: Obj(value=unique_col),
        1352962: Obj(value=group_col),
        2013285020: Obj(value=False),
    }
    if t17 is not None:
        params[bake.PAINT_DIFFUSE_TEX] = Obj(path=t17)
    if f0_m is not None:
        params[bake.PAINT_METALLIC_F0] = Obj(value=f0_m)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=params))


def _liverylerp_mat(
    *,
    name: str = "carPaint",
    t17: str | None = REAL_LIVERY,
    ch1d: bool = True,
    alpha_on: bool = True,
    diffuse_scale: float = 1.0,
    w_m: float = 0.0,
    f0_m: tuple[float, float, float, float] | None = (0.913, 0.921, 0.925, 1.0),
    paint_col: tuple[float, float, float, float] = (0.005, 0.02, 0.08, 1.0),
    group_col: tuple[float, float, float, float] = (0.0, 1.0, 0.0, 1.0),
):
    params = {
        bake.PAINT_DIFFUSE_TEX_SWITCH: Obj(value=ch1d),
        bake.PAINT_ALPHA_SWITCH: Obj(value=alpha_on),
        bake.PAINT_DIFFUSE_SCALE: Obj(value=diffuse_scale),
        bake.PAINT_METALLIC_WEIGHT: Obj(value=w_m),
        bake.PAINT_BASE_COLOUR: Obj(value=paint_col),
        1352962: Obj(value=group_col),
    }
    if t17 is not None:
        params[bake.PAINT_DIFFUSE_TEX] = Obj(path=t17)
    if f0_m is not None:
        params[bake.PAINT_METALLIC_F0] = Obj(value=f0_m)
    return Obj(name=name, params=Obj(shader_name=bake.CARPAINT_LIVERYLERP, parameters=params))


def _banner_mat(
    *,
    shader: str = bake.BANNER,
    name: str = "carPaint_livery_001",
    use_tex: bool = True,
    alpha_on: bool = True,
    t17: str | None = REAL_LIVERY,
    solid_col: tuple[float, float, float, float] = (0.2, 0.4, 0.6, 1.0),
    f0: tuple[float, float, float, float] = (0.04, 0.04, 0.04, 1.0),
):
    params = {
        bake.BANNER_DIFFUSE_SWITCH: Obj(value=use_tex),
        bake.PAINT_ALPHA_SWITCH: Obj(value=alpha_on),
        bake.BANNER_DIFFUSE_COLOUR: Obj(value=solid_col),
        bake.BANNER_F0: Obj(value=f0),
    }
    if t17 is not None:
        params[bake.PAINT_DIFFUSE_TEX] = Obj(path=t17)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=params))


def _draw(mat, uv=((0, 1), (1, 1), (0, 0)), tris=((0, 1, 2),), *, kind="Doors", part="doorlflivery"):
    uv_arr = np.asarray(uv, dtype=float)
    model = Obj(uvs=[uv_arr])
    model.process_mesh = lambda _: (None, list(tris), np.zeros((len(uv_arr), 3)), np.ones((len(uv_arr), 3)), 0, None)
    return ext.BadgeDraw(kind, part, model, object(), mat)


class LiveryBakeTests(unittest.TestCase):
    def test_livery_and_banner_shaders_stay_outside_cabin_shaders(self):
        for sh in bake.LIVERY_SHADERS:
            self.assertNotIn(sh, bake.SHADERS)

    def test_carpaint_standard_ignores_t16_and_applies_ramp(self):
        # PS L160-163 overwrites r1.w with T8[17].a even when UseDiffuseAlphaBool=False.
        mat = _carpaint_livery_mat(use_diff_alpha=False, alpha_on=True, diffuse_scale=1.0, w_m=0.0)
        alphas = np.array([0, 76, 77, 127, 128, 178, 179, 255], dtype=np.uint8)
        rgba = np.zeros((4, 8, 4), dtype=np.uint8)
        rgba[:, :, 0] = 200
        rgba[:, :, 1] = 100
        rgba[:, :, 2] = 50
        rgba[:, :, 3] = alphas[None, :]
        tex = _rgba_dds(rgba, fmt=28)

        def load(path):
            self.assertEqual(path, REAL_LIVERY)
            return tex

        tile = bake.bake_badge(mat, load)
        self.assertTrue(tile.is_cutout)
        self.assertFalse(tile.clamp_alpha)
        self.assertEqual(tile.tiling, (1, 1))
        np.testing.assert_array_equal(tile.rgba[0, :, 3], [0, 0, 1, 126, 129, 254, 255, 255])
        d = np.clip(np.array([200, 100, 50]) / 255.0, 0.0, 0.75)
        self.assertEqual(tuple(tile.rgba[0, 7, :3]), _ink(d * 0.96 + 0.04))

        # CH1AlphaSwitchBool=False -> opaque (alpha 255, is_cutout=False).
        mat_op = _carpaint_livery_mat(alpha_on=False)
        tile_op = bake.bake_badge(mat_op, load)
        self.assertFalse(tile_op.is_cutout)
        self.assertTrue(np.all(tile_op.rgba[..., 3] == 255))

    def test_carpaint_flakeglossmask_ramp_and_metallic_flake(self):
        # FOR_88_MustangRTRFD_18 style: w_m=1.0, DiffuseScale=0.2, F0_m=(0.913, 0.921, 0.925).
        f0_m = (0.913, 0.921, 0.925, 1.0)
        mat = _carpaint_livery_mat(shader=bake.CARPAINT_FLAKE, diffuse_scale=0.2, w_m=1.0, f0_m=f0_m, alpha_on=True)
        alphas = np.array([0, 51, 52, 68, 85, 86, 128, 255], dtype=np.uint8)
        rgba = np.zeros((4, 8, 4), dtype=np.uint8)
        rgba[:, :, :3] = (128, 64, 255)
        rgba[:, :, 3] = alphas[None, :]
        tile = bake.bake_badge(mat, lambda _: _rgba_dds(rgba, fmt=28))
        expected_a = np.rint(255 * np.clip((alphas / 255.0 - 0.2) * 7.501876, 0.0, 1.0)).astype(np.uint8)
        np.testing.assert_array_equal(tile.rgba[0, :, 3], expected_a)
        r7 = np.array([128, 64, 255]) / 255.0
        r_base = r7 * np.array(f0_m[:3])
        self.assertEqual(tuple(tile.rgba[0, 7, :3]), _ink(r_base * 0.96 + 0.04))

        # Missing F0_m with w_m > 0 fails closed to dielectric D.
        mat_no_f0 = _carpaint_livery_mat(shader=bake.CARPAINT_FLAKE, diffuse_scale=0.2, w_m=1.0, f0_m=None)
        tile_no_f0 = bake.bake_badge(mat_no_f0, lambda _: _rgba_dds(rgba, fmt=28))
        d_only = np.clip(r7 * 0.2, 0.0, 0.75)
        self.assertEqual(tuple(tile_no_f0.rgba[0, 7, :3]), _ink(d_only * 0.96 + 0.04))

    def test_carpaint_liverylerp_blend_metallic_and_straight_alpha(self):
        paint_col = (0.1, 0.2, 0.4, 1.0)
        f0_m = (0.9, 0.8, 0.7, 1.0)
        mat = _liverylerp_mat(paint_col=paint_col, diffuse_scale=0.5, w_m=0.6, f0_m=f0_m, alpha_on=True)
        rgba = np.zeros((4, 8, 4), dtype=np.uint8)
        rgba[:, :4] = (200, 100, 50, 64)
        rgba[:, 4:] = (200, 100, 50, 200)
        tile = bake.bake_badge(mat, lambda _: _rgba_dds(rgba, fmt=28))
        self.assertTrue(tile.is_cutout)
        # Straight-through alpha (no (a - 0.3) * 2.5 ramp).
        self.assertEqual(tile.rgba[0, 0, 3], 64)
        self.assertEqual(tile.rgba[0, 7, 3], 200)
        for col_idx, a_u8 in ((0, 64), (7, 200)):
            a = a_u8 / 255.0
            base = np.array(paint_col[:3]) * 0.5
            r6 = np.array([200, 100, 50]) / 255.0
            d = np.clip(base * (1.0 - a) + r6 * a, 0.0, 0.75)
            w_eff = 0.6 * (1.0 - a)
            r_base = (1.0 - w_eff) * d + w_eff * (np.array(paint_col[:3]) * np.array(f0_m[:3]))
            self.assertEqual(tuple(tile.rgba[0, col_idx, :3]), _ink(r_base * 0.96 + 0.04))

        # Opaque mode (CH1AlphaSwitchBool=False).
        mat_op = _liverylerp_mat(alpha_on=False)
        tile_op = bake.bake_badge(mat_op, lambda _: _rgba_dds(rgba, fmt=28))
        self.assertFalse(tile_op.is_cutout)
        self.assertTrue(np.all(tile_op.rgba[..., 3] == 255))

    def test_windshield_banner_textured_solid_and_placeholder_rejection(self):
        rgba = np.zeros((4, 8, 4), dtype=np.uint8)
        rgba[:, :4] = (255, 128, 0, 64)
        rgba[:, 4:] = (0, 255, 128, 255)
        tex = _rgba_dds(rgba, fmt=28)

        for shader in (bake.BANNER, bake.BANNER_LIVERY):
            # Textured + straight-through alpha cutout.
            mat = _banner_mat(shader=shader, use_tex=True, alpha_on=True)
            tile = bake.bake_badge(mat, lambda _: tex)
            self.assertTrue(tile.is_cutout)
            self.assertEqual(tile.rgba[0, 0, 3], 64)
            self.assertEqual(tile.rgba[0, 7, 3], 255)
            self.assertEqual(tuple(tile.rgba[0, 0, :3]), _ink(np.array([1.0, 128 / 255.0, 0.0]) * 0.96 + 0.04))

            # Solid opaque (use_tex=False, alpha_on=False) does not require t17.
            solid = _banner_mat(shader=shader, use_tex=False, alpha_on=False, t17=DEFAULT_NORMAO)
            tile_s = bake.bake_badge(solid, self.fail)
            self.assertFalse(tile_s.is_cutout)
            self.assertEqual(tile_s.rgba.shape, (1, 1, 4))
            self.assertEqual(tuple(tile_s.rgba[0, 0, :3]), _ink(np.array([0.2, 0.4, 0.6]) * 0.96 + 0.04))

            # Solid colour + t17.a cutout (use_tex=False, alpha_on=True).
            solid_cut = _banner_mat(shader=shader, use_tex=False, alpha_on=True, t17=REAL_LIVERY)
            tile_sc = bake.bake_badge(solid_cut, lambda _: tex)
            self.assertTrue(tile_sc.is_cutout)
            self.assertEqual(tile_sc.rgba[0, 0, 3], 64)
            self.assertEqual(tuple(tile_sc.rgba[0, 0, :3]), _ink(np.array([0.2, 0.4, 0.6]) * 0.96 + 0.04))

            # Placeholder t17 rejected whenever use_tex=True or alpha_on=True.
            for ph in (DEFAULT_CH1, DEFAULT_SHADER, DEFAULT_NORMAO, "", None):
                bad = _banner_mat(shader=shader, use_tex=True, alpha_on=False, t17=ph)
                self.assertFalse(ext.is_exterior_badge("Windows", "glassflivery", bad))
                with self.assertRaises(bake.UnsupportedBadgeError):
                    bake.bake_badge(bad, lambda _: tex)

    def test_dxgi_71_bc1_unorm_linear_decode(self):
        # BC1 block: color0 = 0x8410 (~132, 130, 132 in RGB565), all indices 0.
        c0 = 0x8410
        bc1_block = struct.pack("<HHI", c0, 0, 0) * 2
        lin_dds = _dds(71, bc1_block, w=8, h=4)
        srgb_dds = _dds(72, bc1_block, w=8, h=4)
        mat = _carpaint_livery_mat(alpha_on=False, diffuse_scale=1.0, w_m=0.0)
        tile_lin = bake.bake_badge(mat, lambda _: lin_dds)
        tile_srgb = bake.bake_badge(mat, lambda _: srgb_dds)
        # Linear BC1 (~0.52) is significantly brighter than sRGB-decoded (~0.23).
        self.assertGreater(int(tile_lin.rgba[0, 0, 0]), int(tile_srgb.rgba[0, 0, 0]) + 40)


class ManufacturerColorsRefTests(unittest.TestCase):
    def setUp(self):
        self.keys = _keys()
        self.refs: dict[str, Obj] = {
            "game:/media/cars/_library/materials/specificuse/nodraw.materialbin": Obj(
                shader_name="nodraw", parameters={}
            ),
            "game:/media/cars/_library/materials/carcolors/alpinewhite.materialbin": Obj(
                shader_name="carpaint_standard",
                parameters={1902750849: Obj(value=False), 3165326196: Obj(path=DEFAULT_SHADER)},
            ),
            "game:/media/cars/_library/materials/carcolors/pbc_blue.materialbin": Obj(
                shader_name="carpaint_pbc",
                parameters={},
            ),
            "game:/media/cars/_library/materials/carcolors/viper_livery.materialbin": Obj(
                shader_name="carpaint_standard",
                parameters={
                    1902750849: Obj(value=True),
                    3789039613: Obj(value=False),
                    4030612271: Obj(value=False),
                    3780761211: Obj(value=False),
                    1948413061: Obj(value=1.0),
                    2263846833: Obj(value=0.0),
                    3165326196: Obj(path=MFR_LIVERY),
                },
            ),
            "game:/media/cars/_library/materials/carcolors/gto_livery.materialbin": Obj(
                shader_name="carpaint_standard",
                parameters={
                    1902750849: Obj(value=True),
                    3789039613: Obj(value=False),
                    4030612271: Obj(value=False),
                    3780761211: Obj(value=True),
                    1948413061: Obj(value=1.0),
                    2263846833: Obj(value=0.0),
                    3165326196: Obj(path=MFR_LIVERY),
                },
            ),
            "game:/media/cars/_library/materials/carcolors/cj5_livery.materialbin": Obj(
                shader_name="carpaint_standard",
                parameters={
                    1902750849: Obj(value=True),
                    3789039613: Obj(value=False),
                    4030612271: Obj(value=False),
                    3780761211: Obj(value=False),
                    1948413061: Obj(value=0.2),
                    2263846833: Obj(value=0.5),
                    2752865311: Obj(value=(0.9, 0.9, 0.9, 1.0)),
                    3165326196: Obj(path=MFR_LIVERY),
                },
            ),
            "game:/media/cars/_library/materials/carcolors/viper_red.materialbin": Obj(
                shader_name="carpaint_standard",
                parameters={
                    1902750849: Obj(value=False),
                    3789039613: Obj(value=False),
                    2013285020: Obj(value=False),
                    3234539552: Obj(
                        value=(
                            paint.srgb_to_linear(232 / 255),
                            paint.srgb_to_linear(30 / 255),
                            paint.srgb_to_linear(25 / 255),
                            1.0,
                        )
                    ),
                },
            ),
            "game:/media/cars/_library/materials/carcolors/coupe_cream.materialbin": Obj(
                shader_name="carpaint_standard",
                parameters={
                    1902750849: Obj(value=False),
                    3789039613: Obj(value=False),
                    2013285020: Obj(value=False),
                    3234539552: Obj(
                        value=(
                            paint.srgb_to_linear(233 / 255),
                            paint.srgb_to_linear(224 / 255),
                            paint.srgb_to_linear(181 / 255),
                            1.0,
                        )
                    ),
                },
            ),
        }

    def _lib(self, mfr_data: bytes):
        refs = self.refs

        class FakeMatObj:
            def deserialize(self, stream):
                obj = refs[stream]
                self.shader_name = obj.shader_name
                self.parameters = obj.parameters

        ns = {
            "ShaderParameterName": self.keys,
            "manufacturer_groups": {},
            "manufacturer_materials": fh4_paint.parse_manufacturer_materials(mfr_data),
            "MaterialSystemObject": FakeMatObj,
            "BinaryStream": lambda raw: raw,
        }

        def read_fn(path):
            key = path.replace("\\", "/").casefold()
            if key in refs:
                return key
            raise KeyError(path)

        return Obj(ns=ns, read=read_fn, model=lambda x: x), ns

    def test_parse_manufacturer_materials_and_invalid_inputs(self):
        ref = r"Game:\Media\cars\_library\materials\specificuse\nodraw.materialbin"
        data = _mfr_bin([(29, (0.5, 0.25, 0.0), ref), (2, (1.0, 1.0, 1.0), ref)])
        parsed = fh4_paint.parse_manufacturer_materials(data)
        self.assertEqual(set(parsed), {29, 2})
        self.assertEqual(parsed[2][1], ref)
        self.assertEqual(fh4_paint.parse_manufacturer_materials(b"bad"), {})
        self.assertEqual(fh4_paint.parse_manufacturer_materials(data[:-8]), {})

    def test_nodraw_suppression_in_exterior_and_drivereye(self):
        mfr = _mfr_bin([(2, (0.68, 0.21, 0.0), r"Game:\Media\cars\_library\materials\specificuse\nodraw.materialbin")])
        lib, _ = self._lib(mfr)
        mat = _carpaint_livery_mat(name="carPaintLivery_red", t17=None)
        lib.model = lambda _: Obj(materials=[mat])
        lib.read_orig = lib.read
        lib.read = lambda p: "model" if p == "m" else lib.read_orig(p)
        applied = fh4_paint.apply(lib, Obj(path="m", paint_flags={"carPaintLivery_red": 2})).materials[0]
        self.assertTrue(getattr(applied, "mfr_nodraw", False))
        self.assertEqual(applied.paint_mask, 2)
        self.assertIsNone(fh4.role("Platform", "bodylivery", applied))
        self.assertIsNone(fh4.role("InteriorWindows", "glassf", applied))
        self.assertFalse(ext.is_exterior_badge("Platform", "bodylivery", applied))
        # Direct shader == "nodraw" is also suppressed.
        direct = Obj(name="carPaint_livery", params=Obj(shader_name="nodraw", parameters={}))
        self.assertIsNone(fh4.role("Doors", "wingmirrorl", direct))

    def test_defaultch1_solid_override_vs_mfr_tex_vs_real_mati_kept(self):
        mfr = _mfr_bin(
            [
                (2, (0.89, 0.886, 0.886), r"Game:\Media\cars\_library\materials\carcolors\alpinewhite.materialbin"),
                (1048576, (0.0, 0.2, 0.8), r"Game:\Media\cars\_library\materials\carcolors\pbc_blue.materialbin"),
                (2048, (1.0, 0.0, 0.0), r"Game:\Media\cars\_library\materials\carcolors\viper_livery.materialbin"),
            ]
        )
        lib, ns = self._lib(mfr)
        orig_read = lib.read
        solid_mat = _carpaint_livery_mat(name="stripe_a", t17=DEFAULT_CH1)
        pbc_mat = _carpaint_livery_mat(name="stripe_b", t17=DEFAULT_CH1)
        mfr_tex_mat = _carpaint_livery_mat(name="viper_stripe", t17=DEFAULT_CH1)
        real_mati = _carpaint_livery_mat(name="sandman_decal", t17=REAL_LIVERY)
        lib.model = lambda _: Obj(materials=[solid_mat, pbc_mat, mfr_tex_mat, real_mati])
        lib.read = lambda p: "model" if p == "m" else orig_read(p)
        flags = {"stripe_a": 2, "stripe_b": 1048576, "viper_stripe": 2048, "sandman_decal": 2}
        fh4_paint.apply(lib, Obj(path="m", paint_flags=flags))

        # defaultch1_diff + MFR_SOLID -> stock solid colour, never baked as defaultch1_diff.
        self.assertTrue(getattr(solid_mat, "mfr_solid_override", False))
        self.assertEqual(fh4.swatch(ns, solid_mat), (227, 226, 226))
        self.assertFalse(ext.is_exterior_badge("Platform", "bodylivery", solid_mat))
        self.assertTrue(getattr(pbc_mat, "mfr_solid_override", False))
        self.assertEqual(fh4.swatch(ns, pbc_mat), (0, 51, 204))

        # defaultch1_diff + MFR_TEX -> mfr_livery_t17 populated and admitted.
        self.assertEqual(getattr(mfr_tex_mat, "mfr_livery_t17", None), MFR_LIVERY)
        self.assertTrue(ext.is_exterior_badge("Trunk", "wing", mfr_tex_mat))
        self.assertEqual(bake.active_paths(mfr_tex_mat), (MFR_LIVERY,))

        # Real modelbin t17 kept over MFR_SOLID (HOL_SandmanHQ_74).
        self.assertFalse(getattr(real_mati, "mfr_solid_override", False))
        self.assertFalse(hasattr(real_mati, "mfr_livery_t17"))
        self.assertTrue(ext.is_exterior_badge("Doors", "doorlflivery", real_mati))

    def test_mfr_tex_ref_binds_ref_alpha_switch_and_metallic_scalars(self):
        mfr = _mfr_bin(
            [
                (2, (1.0, 0.0, 0.0), r"Game:\Media\cars\_library\materials\carcolors\viper_livery.materialbin"),
                (64, (0.1, 0.1, 0.1), r"Game:\Media\cars\_library\materials\carcolors\gto_livery.materialbin"),
                (1048576, (0.8, 0.0, 0.0), r"Game:\Media\cars\_library\materials\carcolors\cj5_livery.materialbin"),
            ]
        )
        lib, _ = self._lib(mfr)
        orig_read = lib.read
        # DOD_ViperACR_16: modelbin placeholder has CH1AlphaSwitchBool=True, ref has False -> opaque!
        viper = _carpaint_livery_mat(name="carPaint", t17=DEFAULT_CH1, alpha_on=True)
        # PON_GTOJudge_69: modelbin has CH1AlphaSwitchBool=False, ref has True -> cutout!
        gto = _carpaint_livery_mat(name="gto_stripe", t17=DEFAULT_CH1, alpha_on=False)
        # jee_cj5renegade_76: modelbin has alpha_on=True, w_m=0.0; ref has alpha_on=False, w_m=0.5, F0_m=0.9.
        cj5 = _carpaint_livery_mat(name="cj5_stripe", t17=DEFAULT_CH1, alpha_on=True, diffuse_scale=1.0, w_m=0.0)
        lib.model = lambda _: Obj(materials=[viper, gto, cj5])
        lib.read = lambda p: "model" if p == "m" else orig_read(p)
        fh4_paint.apply(lib, Obj(path="m", paint_flags={"carPaint": 2, "gto_stripe": 64, "cj5_stripe": 1048576}))

        # Texture with alpha=0 on left half (would be 100% clipped if modelbin's alpha_on=True were used).
        rgba = np.zeros((4, 8, 4), dtype=np.uint8)
        rgba[:, :4] = (200, 40, 40, 0)
        rgba[:, 4:] = (200, 40, 40, 255)
        tex = _rgba_dds(rgba, fmt=28)

        tile_v = bake.bake_badge(viper, lambda _: tex)
        self.assertFalse(tile_v.is_cutout)
        self.assertTrue(np.all(tile_v.rgba[..., 3] == 255))

        tile_g = bake.bake_badge(gto, lambda _: tex)
        self.assertTrue(tile_g.is_cutout)
        self.assertEqual(tile_g.rgba[0, 0, 3], 0)
        self.assertEqual(tile_g.rgba[0, 7, 3], 255)

        tile_c = bake.bake_badge(cj5, lambda _: tex)
        self.assertFalse(tile_c.is_cutout)
        r7 = np.array([200, 40, 40]) / 255.0
        d = np.clip(r7 * 0.2, 0.0, 0.75)
        r_base = 0.5 * d + 0.5 * (r7 * 0.9)
        self.assertEqual(tuple(tile_c.rgba[0, 0, :3]), _ink(r_base * 0.96 + 0.04))

    def test_mfr_solid_override_prefers_ref_paint_color_for_carpaint_standard(self):
        # DOD_ViperSRT10ACR_08: mfr_rgb=(0,0,0), ref PaintColorColorParam=Viper Red (232,30,25).
        # FOR_Coupe_32: mfr_rgb=(2,29,56), ref PaintColorColorParam=Cream (233,224,181).
        # fer_fxxk_16: carpaint_pbc ref has no linear solid PaintColor -> keeps mfr_rgb.
        mfr = _mfr_bin(
            [
                (2, (0.0, 0.0, 0.0), r"Game:\Media\cars\_library\materials\carcolors\viper_red.materialbin"),
                (
                    4,
                    (2 / 255, 29 / 255, 56 / 255),
                    r"Game:\Media\cars\_library\materials\carcolors\coupe_cream.materialbin",
                ),
                (
                    1048576,
                    (198 / 255, 193 / 255, 181 / 255),
                    r"Game:\Media\cars\_library\materials\carcolors\pbc_blue.materialbin",
                ),
            ]
        )
        lib, ns = self._lib(mfr)
        orig_read = lib.read
        viper_s = _carpaint_livery_mat(name="viper_s", t17=DEFAULT_CH1)
        coupe_s = _carpaint_livery_mat(name="coupe_s", t17=DEFAULT_CH1)
        fxxk_s = _carpaint_livery_mat(name="fxxk_s", t17=DEFAULT_CH1)
        lib.model = lambda _: Obj(materials=[viper_s, coupe_s, fxxk_s])
        lib.read = lambda p: "model" if p == "m" else orig_read(p)
        fh4_paint.apply(lib, Obj(path="m", paint_flags={"viper_s": 2, "coupe_s": 4, "fxxk_s": 1048576}))

        self.assertEqual(fh4.swatch(ns, viper_s), (232, 30, 25))
        self.assertEqual(fh4.swatch(ns, coupe_s), (233, 224, 181))
        self.assertEqual(fh4.swatch(ns, fxxk_s), (198, 193, 181))

    def test_raw_paint_mask_blocks_overridden_primary_body_carpaint(self):
        # FOR_FiestaSTRX43_15 / FOR_FocusRSRXG10_16: overridden bare carPaint has paint_flags={}
        # but raw_paint_flags={"carPaint": 4}; must stay on body_fh4 and never enter ext_badges.
        # FOR_2_GT40_66 / EXO_ExocetOffRoad_18: overridden bare carPaint with raw_mask=2 IS admitted.
        lib = Obj(ns={"ShaderParameterName": self.keys}, read=lambda p: p)
        hood = _carpaint_livery_mat(name="carPaint", t17=REAL_LIVERY)
        overlay = _carpaint_livery_mat(name="carPaint|bodylivery_a", t17=REAL_LIVERY)
        lib.model = lambda _: Obj(materials=[hood, overlay])
        fh4_paint.apply(
            lib,
            Obj(path="m", paint_flags={}, raw_paint_flags={"carPaint": 4, "carPaint|bodylivery_a": 2}),
        )
        self.assertEqual(getattr(hood, "raw_paint_mask", None), 4)
        self.assertFalse(hasattr(hood, "paint_mask"))
        self.assertFalse(ext.is_exterior_badge("Hood", "hood", hood))
        self.assertEqual(fh4.role("Hood", "hood", hood), "body_fh4")

        self.assertEqual(getattr(overlay, "raw_paint_mask", None), 2)
        self.assertTrue(ext.is_exterior_badge("Platform", "bodylivery", overlay))

        # Verify _read_material_flags captures both filtered and raw masks from a v16 stream.
        def counted(text):
            return struct.pack("<I", len(text)) + text.encode()

        data = counted("hood") + bytes(66) + counted("<root>") + bytes(7)
        data += struct.pack("<I", 1) + counted("carPaint") + counted("override_blob")
        data += struct.pack("<I", 2) + counted("carPaint") + struct.pack("<I", 4)
        data += counted("carPaint_livery") + struct.pack("<I", 2)

        class Stream(io.BytesIO):
            def read_u32(self):
                return struct.unpack("<I", self.read(4))[0]

            def read_string(self):
                return self.read(self.read_u32()).decode()

        filtered, raw = fh4_paint._read_material_flags(Stream(data))
        self.assertEqual(filtered, {"carPaint_livery": 2})
        self.assertEqual(raw, {"carPaint": 4, "carPaint_livery": 2})

    def test_bind_retains_metallic_f0_type0(self):
        class Param:
            def deserialize(self, stream):
                self.type = 0
                self.hash = fh4_paint.CARPAINT_METALLIC_F0
                stream.read(16)

        class Model:
            def deserialize(self, _stream):
                self.version = 15

        class SliceStream(io.BytesIO):
            def __getitem__(self, key):
                return self.getvalue()[key]

        ns = {"CarRenderModel11": Model, "ShaderParameter": Param}
        fh4_paint.bind(ns)
        p = Param()
        p.deserialize(SliceStream(struct.pack("<4f", 0.9, 0.8, 0.7, 1.0)))
        self.assertAlmostEqual(p.value[0], 0.9, places=5)
        self.assertAlmostEqual(p.value[2], 0.7, places=5)


class SwatchFailSafeAndGuardTests(unittest.TestCase):
    def setUp(self):
        self.ns = {"ShaderParameterName": _keys()}

    def test_carpaint_swatch_never_returns_unused_red_when_unique_switch_false(self):
        for shader in (bake.CARPAINT, "carpaint_standard_interior", bake.CARPAINT_FLAKE):
            # CH1DiffuseTextureSwitchBool=True, UniqueBaseColorSwitchBool=False, no texture loader -> PaintColorColorParam
            mat = _carpaint_livery_mat(shader=shader, ch1d=True, unique_on=False, paint_col=(0.0, 0.5, 1.0, 1.0))
            rgb = fh4.swatch(self.ns, mat)
            self.assertNotEqual(rgb, (140, 28, 4))
            self.assertEqual(rgb, (0, 188, 255))

            # Even without PaintColorColorParam, returns None — NEVER unused crimson!
            del mat.params.parameters[bake.PAINT_BASE_COLOUR]
            self.assertIsNone(fh4.swatch(self.ns, mat))

            # With texture loader in ns, returns visible-texel linear mean of t17.
            rgba = np.zeros((4, 8, 4), dtype=np.uint8)
            rgba[:, :4] = (255, 0, 0, 0)  # invisible
            rgba[:, 4:] = (0, 128, 255, 255)  # visible
            tex = _rgba_dds(rgba, fmt=28)
            ns_tex = {**self.ns, "Texture": Obj(from_path=lambda _, data=tex: Obj(buffer=data))}
            rgb_tex = fh4.swatch(ns_tex, mat)
            self.assertEqual(rgb_tex, (0, 188, 255))

    def test_liverylerp_swatch_never_returns_neon_green(self):
        mat = _liverylerp_mat(ch1d=True, paint_col=(0.005, 0.02, 0.08, 1.0), group_col=(0.0, 1.0, 0.0, 1.0))
        rgb = fh4.swatch(self.ns, mat)
        self.assertNotEqual(rgb, (0, 255, 0))
        self.assertEqual(rgb, (16, 39, 80))

        mat_off = _liverylerp_mat(ch1d=False, paint_col=(0.2, 0.2, 0.2, 1.0), group_col=(0.0, 1.0, 0.0, 1.0))
        self.assertEqual(fh4.swatch(self.ns, mat_off), (124, 124, 124))

    def test_primary_paint_masks_guard_keeps_body_carpaint_and_admits_overlays(self):
        # FOR_14_FiestaGRC_17 body_a/hood_a: mask in PRIMARY_PAINT_MASKS + slot == "carpaint" -> rejected.
        for mask in fh4_paint.PRIMARY_PAINT_MASKS:
            body_mat = _carpaint_livery_mat(name="carPaint")
            body_mat.paint_mask = mask
            self.assertFalse(ext.is_exterior_badge("Platform", "body", body_mat))

        # POR_23_917_71 doorlf/hood: mask in PRIMARY_PAINT_MASKS + slot == "carPaint_livery" -> admitted.
        por_mat = _carpaint_livery_mat(name="carPaint_livery")
        por_mat.paint_mask = 1
        self.assertTrue(ext.is_exterior_badge("Doors", "doorlf", por_mat))

        # 343_Warthog_15 bodylivery_a: mask == 2 + slot == "carPaint|bodylivery_a" -> admitted.
        warthog = _carpaint_livery_mat(name="carPaint|bodylivery_a")
        warthog.paint_mask = 2
        self.assertTrue(ext.is_exterior_badge("Platform", "bodylivery", warthog))

        # carpaint_liverylerp mask=2 -> admitted; mask=1 bare carPaint -> rejected.
        lerp_overlay = _liverylerp_mat(name="carPaint")
        lerp_overlay.paint_mask = 2
        self.assertTrue(ext.is_exterior_badge("Platform", "bodylivery", lerp_overlay))
        lerp_body = _liverylerp_mat(name="carPaint")
        lerp_body.paint_mask = 1
        self.assertFalse(ext.is_exterior_badge("Platform", "body", lerp_body))

    def test_mock_safety_on_mfr_flags(self):
        # unittest.mock.Mock attributes are truthy; strict `is True` / isinstance checks prevent false suppression.
        mat = Mock()
        mat.name = "carPaint_livery"
        mat.params = _carpaint_livery_mat(name="carPaint_livery").params
        self.assertTrue(ext.is_exterior_badge("Doors", "doorlflivery", mat))
        self.assertEqual(fh4.role("Doors", "doorlflivery", mat), "dsf_trim_art")

    def test_mfr_livery_ref_swatch_never_scans_placeholder_modelbin_params(self):
        # Placeholder modelbin carries unused red (140, 28, 4) in UniqueBaseColorColorParam.
        # Case 1: attached ref enables UniqueBaseColorSwitchBool=True with green (0, 1, 0) -> returns green, never red.
        keys = self.ns["ShaderParameterName"]
        mat_green = _carpaint_livery_mat(t17=DEFAULT_CH1)
        ref_green = Obj(
            shader_name="carpaint_standard",
            parameters={
                bake.PAINT_UNIQUE_COL_SWITCH: Obj(value=True),
                bake.PAINT_DIFFUSE_TEX_SWITCH: Obj(value=True),
                keys.UniqueBaseColorColorParam: Obj(value=(0.0, 1.0, 0.0, 1.0)),
                bake.PAINT_DIFFUSE_TEX: Obj(path=REAL_LIVERY),
            },
        )
        mat_green.mfr_livery_ref = ref_green
        mat_green.mfr_livery_t17 = REAL_LIVERY
        rgb_green = fh4.swatch(self.ns, mat_green)
        self.assertEqual(rgb_green, (0, 255, 0))
        self.assertNotEqual(rgb_green, (140, 28, 4))

        # Case 2: attached ref uses an unsupported shader with no colour params -> returns None, never red.
        mat_unsup = _carpaint_livery_mat(t17=DEFAULT_CH1)
        mat_unsup.mfr_livery_ref = Obj(shader_name="unsupported_ref_shader", parameters={})
        mat_unsup.mfr_livery_t17 = REAL_LIVERY
        rgb_unsup = fh4.swatch(self.ns, mat_unsup)
        self.assertIsNone(rgb_unsup)
        self.assertNotEqual(rgb_unsup, (140, 28, 4))


class MipStepPackingTests(unittest.TestCase):
    def test_2048_livery_downsamples_while_preserving_sibling_badge(self):
        # A 2048x2048 livery cell pads to 2112x2112 (> SIZE=2048) and must step down
        # to 1024x1024 (padded 1088x1088), keeping a native 8x4 badge at full resolution.
        big = np.full((2048, 2048, 4), (40, 120, 200, 255), dtype=np.uint8)
        big_dds = _rgba_dds(big, fmt=28)
        small_dds = bc7(98)

        livery = _carpaint_livery_mat(name="carPaint_livery", alpha_on=False)
        badge = badge_metal_mat(metal=False)
        d_liv_a = _draw(livery, [(0, 1), (1, 1), (0, 0)], kind="Doors", part="doorlflivery")
        d_liv_b = _draw(livery, [(0, 1), (1, 1), (0, 0)], kind="Hood", part="hoodlivery")
        d_badge = _draw(badge, [(0, 1), (1, 1), (0, 0)], kind="Trunk", part="trunkbadge")

        plan = ext.plan_exterior_badges(
            [d_liv_a, d_liv_b, d_badge],
            Obj(resolve=str.lower),
            {"Texture": Obj(from_path=lambda p: Obj(buffer=big_dds if p == REAL_LIVERY else small_dds))},
        )
        self.assertEqual(plan.rejected, {})
        self.assertEqual(len(plan.routes), 3)
        # Both livery draws share one downsampled 1088x1088 cell.
        r_a = plan.routes[id(d_liv_a.mesh)]
        r_b = plan.routes[id(d_liv_b.mesh)]
        self.assertIs(r_a.cell, r_b.cell)
        self.assertEqual((r_a.cell.width, r_a.cell.height), (1088, 1088))
        # Native badge keeps its exact 8x4 texel span inside its 64x64 cell.
        r_badge = plan.routes[id(d_badge.mesh)]
        uv_b = r_badge.uv * ext.SIZE
        np.testing.assert_allclose(uv_b - uv_b[0], [(0, 0), (8, 0), (0, 4)])

    def test_alpha_weighted_cutout_downsampling_avoids_dark_fringe_halo(self):
        # 1 opaque white texel beside 3 transparent black texels must keep pure white RGB (255,255,255)
        # with alpha 64 (mean of 255,0,0,0), rather than darkening RGB to (64,64,64).
        # All-zero alpha block falls back to unweighted RGB mean.
        rgba = np.zeros((2, 4, 4), dtype=np.uint8)
        rgba[0, 0] = (255, 255, 255, 255)
        rgba[0, 1] = (0, 0, 0, 0)
        rgba[1, 0] = (0, 0, 0, 0)
        rgba[1, 1] = (0, 0, 0, 0)
        rgba[:, 2:] = (80, 120, 160, 0)
        down = ext._downsample_cutout(rgba)
        self.assertEqual(down.shape, (1, 2, 4))
        self.assertEqual(tuple(down[0, 0]), (255, 255, 255, 64))
        self.assertEqual(tuple(down[0, 1]), (80, 120, 160, 0))

        # Verify _Group.downsample dispatches cutout tiles through _downsample_cutout.
        tile_cut = bake.BadgeBake(rgba=rgba.copy(), tiling=(1, 1), is_cutout=True, clamp_alpha=False)
        grp = ext._Group(tile_cut)
        grp.downsample()
        self.assertEqual(tuple(grp.tile.rgba[0, 0]), (255, 255, 255, 64))


if __name__ == "__main__":
    unittest.main()
