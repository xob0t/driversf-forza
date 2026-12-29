"""Unit tests for FH4 Category 1 normal-only embossed cockpit logos (#1313)."""

from __future__ import annotations

import io
import struct
import unittest
from types import SimpleNamespace as Obj
from unittest import mock

import numpy as np
from tests.test_decals import _template as _maco_template
from tests.test_dsfcar import vehc
from tests.test_fh4_emblems import bc7
from tests.test_lamp_shaders import _container, _leaf

from dsfforza import _accel
from dsfforza.build import dsfcar
from dsfforza.convert import decal_shaders as fx
from dsfforza.convert import decals, fh4, paint
from dsfforza.convert import fh4_emboss as emb
from dsfforza.convert.cockpit import geometry as cp_geom
from dsfforza.convert.cockpit import visibility as cp_vis
from dsfforza.convert.forza2dsf import builder as dsf_builder
from dsfforza.convert.forza2dsf import geometry as dsf_geom
from dsfforza.convert.forza2dsf import vertices as dsf_verts
from dsfforza.formats import carbin, chnk, dds

_MFR_NRML = "Game:\\Media\\cars\\_library\\textures\\mfr\\swatches\\for_badge_011_nrml.swatchbin"
_OPAC_PATH = "Game:\\Media\\cars\\_library\\textures\\mfr\\swatches\\for_badge_011_opac.swatchbin"
_AO_PATH = "Game:\\Media\\cars\\_library\\textures\\mfr\\swatches\\for_badge_011_ao.swatchbin"
_GLOSS_PATH = "Game:\\Media\\cars\\_library\\textures\\mfr\\swatches\\for_badge_011_glos.swatchbin"
_TINT_PATH = "Game:\\Media\\cars\\_library\\textures\\mfr\\swatches\\for_badge_011_tint.swatchbin"


def _dx10_dds(fmt: int, blocks: bytes, w: int = 8, h: int = 4) -> bytes:
    return dds.dds_header(w, h, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0) + blocks


def _rgba8_normal_dds(nx_u8: int = 200, ny_u8: int = 60, ao_u8: int = 128, *, w: int = 8, h: int = 4) -> bytes:
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[..., 0] = nx_u8
    arr[..., 1] = ny_u8
    arr[..., 2] = 255
    arr[..., 3] = ao_u8
    return _dx10_dds(28, arr.tobytes(), w=w, h=h)


def _bc4_unorm_dds(left: int = 0, right: int = 255) -> bytes:
    return _dx10_dds(80, bytes([left, left]) + bytes(6) + bytes([right, right]) + bytes(6))


def _bc5_unorm_dds(r_val: int = 200, g_val: int = 60) -> bytes:
    block = bytes([r_val, r_val]) + bytes(6) + bytes([g_val, g_val]) + bytes(6)
    return _dx10_dds(83, block * 2)


def _bc5_snorm_dds(r_s8: int = 100, g_s8: int = 30) -> bytes:
    # Endpoints (a, a) with 0 selector bytes decode every texel to a / 127.0.
    rb = struct.pack("<bb", r_s8, r_s8) + bytes(6)
    gb = struct.pack("<bb", g_s8, g_s8) + bytes(6)
    return _dx10_dds(84, (rb + gb) * 2)


def _pack_r10g10b10a2(tx: float, ty: float, tz: float, a2: int) -> int:
    qx = max(0, min(1023, round((tx * 0.5 + 0.5) * 1023.0)))
    qy = max(0, min(1023, round((ty * 0.5 + 0.5) * 1023.0)))
    qz = max(0, min(1023, round((tz * 0.5 + 0.5) * 1023.0)))
    return qx | (qy << 10) | (qz << 20) | ((a2 & 3) << 30)


def _norm_opacity_mat(
    *,
    shader: str = emb.NORM_OPACITY,
    nrm_path: str = _MFR_NRML,
    diffuse: tuple[float, float, float] = (0.0015, 0.0015, 0.0015),
    f0: tuple[float, float, float] = (0.04, 0.04, 0.04),
    metal: bool = False,
    metal_a: tuple[float, float, float] = (0.9, 0.85, 0.8),
    metal_mult: tuple[float, float, float] = (1.0, 1.0, 1.0),
    use_diffuse: bool = False,
    use_normal: bool = True,
    use_ao: bool = False,
    use_opacity: bool = False,
    normal_scale: float = 2.0,
    tiling: tuple[float, float] = (1.0, 1.0),
    name: str = "plastic_embossed_alpha",
) -> Obj:
    metal_key = emb.W_METAL_COLOUR_A if shader == emb.W_NORM_OPACITY else emb.METAL_COLOUR_A
    params = {
        emb.DIFFUSE_COLOR: Obj(value=(*diffuse, 1.0)),
        metal_key: Obj(value=(*metal_a, 1.0)),
        emb.METAL_MULTIPLIER: Obj(value=(*metal_mult, 1.0)),
        emb.DIELECTRIC_F0: Obj(value=(*f0, 1.0)),
        emb.OPACITY_TILING: Obj(value=tiling),
        emb.NORMAL_TILING: Obj(value=tiling),
        emb.NORMAL_SCALE: Obj(value=normal_scale),
        emb.USE_DIFFUSE_NORM: Obj(value=use_diffuse),
        emb.IS_METAL: Obj(value=metal),
        emb.USE_NORMAL_MAP: Obj(value=use_normal),
        emb.USE_LOCAL_AO: Obj(value=use_ao),
        emb.USE_OPACITY: Obj(value=use_opacity),
        emb.NORMAL_MAP: Obj(path=nrm_path),
        emb.OPACITY_MAP: Obj(path=_OPAC_PATH),
    }
    return Obj(name=name, params=Obj(shader_name=shader, parameters=params))


def _diffnormgloss_mat(
    *,
    diffuse: tuple[float, float, float] = (0.01, 0.01, 0.01),
    f0_low: tuple[float, float, float] = (0.8, 0.8, 0.8),
    refl_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
    f0_mult: tuple[float, float, float] = (0.04, 0.04, 0.04),
    use_refl_map: bool = False,
    use_f0_lerp: bool = True,
    use_ao: bool = True,
    use_opacity: bool = True,
    normal_scale: float = 1.5,
) -> Obj:
    params = {
        emb.DIFFUSE_COLOR: Obj(value=(*diffuse, 1.0)),
        emb.GLOSS_F0_LOW: Obj(value=(*f0_low, 1.0)),
        emb.REFL_TINT: Obj(value=(*refl_tint, 1.0)),
        emb.GLOSS_F0_MULT: Obj(value=(*f0_mult, 1.0)),
        emb.NORMAL_TILING: Obj(value=(1.0, 1.0)),
        emb.REFL_TINT_TILING: Obj(value=(1.0, 1.0)),
        emb.GLOSS_MASK_TILING: Obj(value=(1.0, 1.0)),
        emb.LOCAL_AO_TILING: Obj(value=(1.0, 1.0)),
        emb.OPACITY_TILING: Obj(value=(1.0, 1.0)),
        emb.NORMAL_SCALE: Obj(value=normal_scale),
        emb.USE_DIFFUSE_ALT: Obj(value=False),
        emb.USE_NORMAL_MAP: Obj(value=True),
        emb.USE_REFL_TINT_MAP: Obj(value=use_refl_map),
        emb.USE_F0_LERP: Obj(value=use_f0_lerp),
        emb.USE_LOCAL_AO: Obj(value=use_ao),
        emb.USE_OPACITY: Obj(value=use_opacity),
        emb.NORMAL_MAP: Obj(path=_MFR_NRML),
        emb.OPACITY_MAP: Obj(path=_OPAC_PATH),
        emb.GLOSS_MASK_MAP: Obj(path=_GLOSS_PATH),
        emb.LOCAL_AO_MAP: Obj(path=_AO_PATH),
        emb.REFL_TINT_MAP: Obj(path=_TINT_PATH),
    }
    return Obj(name="metalpainted_alpha", params=Obj(shader_name=emb.DIFF_NORM_GLOSS, parameters=params))


def _dualsurface_mat(
    *,
    diff_a: tuple[float, float, float] = (0.2, 0.0, 0.0),
    diff_b: tuple[float, float, float] = (0.0, 0.0, 0.4),
    refl_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
    f0_mult: tuple[float, float, float] = (0.5, 0.5, 0.5),
    f0_high: tuple[float, float, float] = (0.04, 0.04, 0.04),
    use_refl_map: bool = False,
    use_f0_lerp: bool = True,
    use_ao: bool = True,
    use_opacity: bool = True,
    normal_scale: float = -2.0,
) -> Obj:
    params = {
        emb.DUAL_DIFFUSE_A: Obj(value=(*diff_a, 1.0)),
        emb.DUAL_DIFFUSE_B: Obj(value=(*diff_b, 1.0)),
        emb.REFL_TINT: Obj(value=(*refl_tint, 1.0)),
        emb.DUAL_F0_MULT: Obj(value=(*f0_mult, 1.0)),
        emb.DUAL_F0_HIGH: Obj(value=(*f0_high, 1.0)),
        emb.OPACITY_TILING: Obj(value=(1.0, 1.0)),
        emb.GLOSS_MASK_TILING: Obj(value=(1.0, 1.0)),
        emb.NORMAL_TILING: Obj(value=(1.0, 1.0)),
        emb.REFL_TINT_TILING: Obj(value=(1.0, 1.0)),
        emb.NORMAL_SCALE: Obj(value=normal_scale),
        emb.USE_DIFFUSE_ALT: Obj(value=False),
        emb.USE_NORMAL_MAP: Obj(value=True),
        emb.USE_REFL_TINT_MAP: Obj(value=use_refl_map),
        emb.USE_F0_LERP: Obj(value=use_f0_lerp),
        emb.USE_LOCAL_AO: Obj(value=use_ao),
        emb.USE_OPACITY: Obj(value=use_opacity),
        emb.NORMAL_MAP: Obj(path=_MFR_NRML),
        emb.OPACITY_MAP: Obj(path=_OPAC_PATH),
        emb.GLOSS_MASK_MAP: Obj(path=_GLOSS_PATH),
        emb.REFL_TINT_MAP: Obj(path=_TINT_PATH),
    }
    return Obj(name="chrome_alpha_diffusecolor", params=Obj(shader_name=emb.DUAL_SURFACE, parameters=params))


def _srgb_u8(val: float) -> int:
    return round(255.0 * paint.linear_to_srgb(max(0.0, min(1.0, val))))


def _synthetic_model(
    mat: Obj,
    *,
    mesh_name: str = "steeringWheel_label_a_LODS0",
    bone_name: str = "boneSteeringWheelSpindle",
    tangent: tuple[float, float, float, int] | None = (1.0, 0.0, 0.0, 3),
    tangent_fmt: int = 24,
    uv: tuple[tuple[float, float], ...] = ((0.0, 1.0), (1.0, 1.0), (0.0, 0.0)),
    local: np.ndarray | None = None,
    bone: np.ndarray | None = None,
    draw_groups: int = fh4.COCKPIT,
    morph_weights_count: int = 0,
    weights: tuple[float, ...] = (),
):
    pts = np.array([[0.0, 0.6, 0.2], [0.1, 0.6, 0.2], [0.0, 0.7, 0.2]], dtype=np.float64)
    nrms = np.array([[0.0, 0.0, 1.0]] * 3, dtype=np.float64)
    uv_arr = np.asarray(uv, dtype=np.float64)
    elements = {"POSITION0": Obj(input_slot=0, format=6), "TEXCOORD0": Obj(input_slot=0, format=35)}
    stride = 16
    if tangent is not None:
        elements["TANGENT0"] = Obj(input_slot=0, format=tangent_fmt)
        stride += 4
    stream = bytearray()
    tx, ty, tz, a2 = tangent if tangent is not None else (0.0, 0.0, 0.0, 3)
    t_word = _pack_r10g10b10a2(tx, ty, tz, a2)
    for i in range(len(pts)):
        stream += struct.pack("<3fHH", *pts[i], 0, 0)
        if tangent is not None:
            stream += struct.pack("<I", t_word)
    mesh = Obj(
        name=mesh_name,
        material_id=0,
        render_pass=0x38,
        levels_of_detail=fh4.LOD0,
        bone_index=0,
        skinning_elements_count=0,
        morph_weights_count=morph_weights_count,
        vertex_layout_id=0,
        base_vertex_location=0,
        vertex_buffer_indices_length=1,
        vertex_buffer_indices=[Obj(id=0, offset=0)],
    )
    model = Obj(
        meshes=[mesh],
        materials=[mat],
        draw_groups=draw_groups,
        attachment=(0, "steeringWheel_a.modelbin"),
        uvs=[uv_arr],
        vertex_layouts=[Obj(elements=elements)],
        vertex_buffers={0: Obj(stride=stride, stream=bytes(stream))},
        transform=np.eye(4) if local is None else local,
        skeleton=Obj(bones=[Obj(name=bone_name, transform=np.eye(4) if bone is None else bone)]),
        weights=weights,
    )
    # _reference_decode reads process_mesh -> (None, faces, points, normals, start, None)
    model.process_mesh = lambda _m: (
        None,
        [(0, 1, 2)],
        pts[:, [0, 2, 1]] * (-1, 1, 1),
        nrms[:, [0, 2, 1]] * (-1, 1, 1),
        0,
        None,
    )
    return model, mesh


class EmbossCandidateFilterTests(unittest.TestCase):
    def test_emblem_folders_and_exclusions(self) -> None:
        for path in (
            _MFR_NRML,
            "Game:\\Media\\cars\\_library\\textures\\mfr_model\\swatches\\cobra_004_nrml.swatchbin",
            "Game:\\Media\\cars\\_library\\textures\\mfr_trimlevel\\swatches\\svt_001_nrml.swatchbin",
            "Game:\\Media\\cars\\_library\\textures\\mfr_partsbrands\\swatches\\momo_056_nrml.swatchbin",
            "Game:\\Media\\cars\\_library\\textures\\amw_badges\\swatches\\momo_006_nrml.swatchbin",
            "Game:\\Media\\cars\\_library\\textures\\mfr_emblems\\swatches\\for_badge_001_nrml.swatchbin",
            "Game:\\Media\\cars\\jag_xj220_93\\textures\\mfr\\swatches\\jag_emblem_016_nrml.swatchbin",
        ):
            self.assertTrue(emb.is_emblem_path(path), path)
            self.assertTrue(emb.is_candidate(_norm_opacity_mat(nrm_path=path)), path)

        for rejected in (
            None,
            "",
            "Game:\\Media\\cars\\_library\\textures\\mfr\\swatches\\bmw_stitch_001_nrml.swatchbin",
            "Game:\\Media\\cars\\_library\\textures\\leatherplasticgrain\\swatches\\grain_01_nrml.swatchbin",
            "Game:\\Media\\cars\\_library\\textures\\stitches\\swatches\\stitch_005_nrml.swatchbin",
            "Game:\\Media\\cars\\for_fiestast_14\\textures\\symbols\\swatches\\sym_001_nrml.swatchbin",
            "Game:\\Media\\cars\\_library\\textures\\screws\\swatches\\screw_015_nrml.swatchbin",
        ):
            self.assertFalse(emb.is_emblem_path(rejected), str(rejected))
            self.assertFalse(emb.is_candidate(_norm_opacity_mat(nrm_path=rejected or "")), str(rejected))

    def test_diffuse_map_enabled_and_primary_paint_excluded(self) -> None:
        self.assertFalse(emb.is_candidate(_norm_opacity_mat(use_diffuse=True)))
        mat = _norm_opacity_mat()
        mat.primary_paint = True
        self.assertFalse(emb.is_candidate(mat))
        mat.primary_paint = False
        mat.params.shader_name = "int_ch1_normopacity"
        self.assertFalse(emb.is_candidate(mat))


class EmbossShaderBakingTests(unittest.TestCase):
    def test_normdiffuseopacity_dielectric_metal_and_local_ao(self) -> None:
        def load(path: str) -> bytes | None:
            return _rgba8_normal_dds(nx_u8=210, ny_u8=45, ao_u8=128) if path == _MFR_NRML else _bc4_unorm_dds()

        # Dielectric opaque without local AO (Cobra R pattern): R = D*(1-F0) + F0, AO ignored.
        mat = _norm_opacity_mat(
            diffuse=(0.0015, 0.0015, 0.0015), f0=(0.04, 0.04, 0.04), use_ao=False, use_opacity=False
        )
        tile = emb.bake_emboss(mat, load)
        self.assertFalse(tile.is_cutout)
        self.assertEqual(tile.spec.clip, -1.0)
        self.assertEqual(tile.spec.normal_scale, 2.0)
        want = _srgb_u8(0.0015 * 0.96 + 0.04)
        self.assertEqual(tuple(tile.diff_rgba[0, 0]), (want, want, want, 255))
        # DXT5_NM packs nx in A (ch 3), ny in G (ch 1), R=B=0.
        self.assertEqual(tuple(tile.nrm_nm[0, 0]), (0, 45, 0, 210))

        # Local AO enabled (3900104140=True) multiplies reflectance by T7[18].a (~128/255).
        mat_ao = _norm_opacity_mat(
            diffuse=(0.0015, 0.0015, 0.0015), f0=(0.04, 0.04, 0.04), use_ao=True, use_opacity=True
        )
        tile_ao = emb.bake_emboss(mat_ao, load)
        self.assertTrue(tile_ao.is_cutout)
        self.assertEqual(tile_ao.spec.clip, 0.5)
        want_ao = _srgb_u8((0.0015 * 0.96 + 0.04) * (128 / 255.0))
        self.assertEqual(tuple(tile_ao.diff_rgba[0, 0]), (want_ao, want_ao, want_ao, 0))
        self.assertEqual(tuple(tile_ao.diff_rgba[0, 7]), (want_ao, want_ao, want_ao, 255))

        # Metallic branch on both int_ch1_normdiffuseopacity and w_int_ch1_normdiffuseopacity.
        for shader in (emb.NORM_OPACITY, emb.W_NORM_OPACITY):
            m_mat = _norm_opacity_mat(shader=shader, metal=True, metal_a=(0.8, 0.4, 0.2), metal_mult=(0.5, 1.0, 1.0))
            m_tile = emb.bake_emboss(m_mat, load)
            self.assertEqual(tuple(m_tile.diff_rgba[0, 0, :3]), (_srgb_u8(0.4), _srgb_u8(0.4), _srgb_u8(0.2)))

    def test_diffnormglossalpha_separate_ao_and_f0_lerp(self) -> None:
        maps = {
            _MFR_NRML: _bc5_unorm_dds(r_val=190, g_val=70),
            _OPAC_PATH: _bc4_unorm_dds(left=0, right=255),
            _GLOSS_PATH: _bc4_unorm_dds(left=0, right=255),
            _AO_PATH: _bc4_unorm_dds(left=64, right=255),
        }
        mat = _diffnormgloss_mat(diffuse=(0.01, 0.01, 0.01), f0_low=(0.8, 0.8, 0.8), f0_mult=(0.04, 0.04, 0.04))
        tile = emb.bake_emboss(mat, maps.get)
        self.assertTrue(tile.is_cutout)
        self.assertEqual(tile.spec.normal_scale, 1.5)
        # Left: w=0 -> F0=0.8, AO=64/255, alpha=0. Right: w=1 -> F0=0.04, AO=1, alpha=255.
        w_left = _srgb_u8((0.01 * 0.2 + 0.8) * (64 / 255.0))
        w_right = _srgb_u8(0.01 * 0.96 + 0.04)
        self.assertEqual(tuple(tile.diff_rgba[0, 0]), (w_left, w_left, w_left, 0))
        self.assertEqual(tuple(tile.diff_rgba[0, 7]), (w_right, w_right, w_right, 255))
        self.assertEqual(tuple(tile.nrm_nm[0, 0]), (0, 70, 0, 190))

    def test_dualsurface_diffuse_and_negative_scale(self) -> None:
        maps = {
            _MFR_NRML: _rgba8_normal_dds(nx_u8=220, ny_u8=50, ao_u8=255),
            _OPAC_PATH: _bc4_unorm_dds(left=255, right=255),
            _GLOSS_PATH: _bc4_unorm_dds(left=0, right=255),
        }
        mat = _dualsurface_mat(
            diff_a=(0.4, 0.0, 0.0),
            diff_b=(0.0, 0.0, 0.6),
            f0_mult=(0.5, 0.5, 0.5),
            f0_high=(0.04, 0.04, 0.04),
            normal_scale=-3.5,
        )
        tile = emb.bake_emboss(mat, maps.get)
        # Opacity mask is all 255 -> not a cutout.
        self.assertFalse(tile.is_cutout)
        self.assertEqual(tile.spec.clip, -1.0)
        self.assertEqual(tile.spec.normal_scale, -3.5)
        # Left (w=0): D=(0.4,0,0), F0=0.5 -> R=(0.7, 0.5, 0.5).
        self.assertEqual(tuple(tile.diff_rgba[0, 0, :3]), (_srgb_u8(0.7), _srgb_u8(0.5), _srgb_u8(0.5)))
        # Right (w=1): D=(0,0,0.6), F0=0.04 -> R=(0.04, 0.04, 0.616).
        self.assertEqual(tuple(tile.diff_rgba[0, 7, :3]), (_srgb_u8(0.04), _srgb_u8(0.04), _srgb_u8(0.616)))

    def test_dxgi_normal_formats_bc5_snorm_bc4_unorm_bc7_srgb(self) -> None:
        # DXGI 84 BC5_SNORM: FH4 stores [0, 1] normals in [0, +127]; median 0.5 -> flat.
        mat = _norm_opacity_mat(use_ao=False, use_opacity=False)
        tile_snorm = emb.bake_emboss(mat, lambda _: _bc5_snorm_dds(r_s8=100, g_s8=30))
        self.assertEqual(tile_snorm.nrm_nm[0, 0, 3], round(100 / 127.0 * 255.0))
        self.assertEqual(tile_snorm.nrm_nm[0, 0, 1], round(30 / 127.0 * 255.0))

        # DXGI 80 BC4_UNORM: D3D11 supplies (R, 0, 0, 1).
        tile_bc4 = emb.bake_emboss(mat, lambda _: _bc4_unorm_dds(left=0, right=255))
        self.assertEqual(tuple(tile_bc4.nrm_nm[0, 0]), (0, 0, 0, 0))
        self.assertEqual(tuple(tile_bc4.nrm_nm[0, 7]), (0, 0, 0, 255))

        # DXGI 99 BC7_SRGB (FOR_FiestaST_14 st_002_diff): hardware decodes sRGB R/G to linear.
        bc7_srgb = bc7(99, rgb=(169, 0, 0), alphas=(255, 255))
        tile_bc7 = emb.bake_emboss(mat, lambda _: bc7_srgb)
        want_nx = round(paint.srgb_to_linear(169 / 255.0) * 255.0)
        self.assertAlmostEqual(int(tile_bc7.nrm_nm[0, 0, 3]), want_nx, delta=1)
        self.assertEqual(int(tile_bc7.nrm_nm[0, 0, 1]), 0)

    def test_fail_closed_cases(self) -> None:
        # Missing texture fails closed.
        with self.assertRaises(emb.UnsupportedEmbossError):
            emb.bake_emboss(_norm_opacity_mat(), lambda _: None)
        # Flat normal map (128, 128) fails closed.
        with self.assertRaises(emb.UnsupportedEmbossError):
            emb.bake_emboss(_norm_opacity_mat(), lambda _: _rgba8_normal_dds(nx_u8=128, ny_u8=128))
        # No relief, no opacity, no AO (nscale=0, op=False, ao=False) fails closed.
        with self.assertRaises(emb.UnsupportedEmbossError):
            emb.bake_emboss(
                _norm_opacity_mat(normal_scale=0.0, use_opacity=False, use_ao=False), lambda _: _rgba8_normal_dds()
            )
        # Mismatched tilings fail closed.
        bad_tile = _norm_opacity_mat(use_opacity=True)
        bad_tile.params.parameters[emb.OPACITY_TILING].value = (2.0, 2.0)
        with self.assertRaises(emb.UnsupportedEmbossError):
            emb.bake_emboss(bad_tile, lambda p: _rgba8_normal_dds() if p == _MFR_NRML else _bc4_unorm_dds())
        # use_normal=False with active opacity cutout succeeds with normal_scale=0.0 and flat normal.
        mat_cutout = _norm_opacity_mat(use_normal=False, use_opacity=True, normal_scale=8.0)
        tile = emb.bake_emboss(mat_cutout, lambda _: _bc4_unorm_dds())
        self.assertEqual(tile.spec.normal_scale, 0.0)
        self.assertTrue(tile.is_cutout)
        self.assertEqual(tuple(tile.nrm_nm[0, 0]), (0, 128, 0, 128))


class EmbossTangentAndPipelineTests(unittest.TestCase):
    def test_tangent_unpack_handedness_and_fail_closed(self) -> None:
        mat = _norm_opacity_mat()
        # Positive handedness in FH4 (a2=3 -> h_f=+1) becomes h_dsf=-1 under det(M)=-1.
        model_pos, mesh_pos = _synthetic_model(mat, tangent=(1.0, 0.0, 0.0, 3))
        t_pos = emb.decode_tangents(model_pos, mesh_pos, 0, 3, np.array([0, 1, 2]))
        self.assertIsNotNone(t_pos)
        np.testing.assert_allclose(t_pos[0], [1.0, 0.0, 0.0, -1.0], atol=2e-3)

        # Negative handedness in FH4 (a2=0 -> h_f=-1) becomes h_dsf=+1.
        model_neg, mesh_neg = _synthetic_model(mat, tangent=(0.0, 0.0, 1.0, 0))
        t_neg = emb.decode_tangents(model_neg, mesh_neg, 0, 3, np.array([0, 1, 2]))
        # M_1 flips Z into Forza carbin space: (0, 0, +1) -> (0, 0, -1).
        np.testing.assert_allclose(t_neg[0], [0.0, 0.0, -1.0, 1.0], atol=2e-3)

        # Missing TANGENT0 fails closed.
        model_none, mesh_none = _synthetic_model(mat, tangent=None)
        self.assertIsNone(emb.decode_tangents(model_none, mesh_none, 0, 3, np.array([0, 1, 2])))

        # Wrong DXGI format fails closed.
        model_badfmt, mesh_badfmt = _synthetic_model(mat, tangent=(1.0, 0.0, 0.0, 3), tangent_fmt=10)
        self.assertIsNone(emb.decode_tangents(model_badfmt, mesh_badfmt, 0, 3, np.array([0, 1, 2])))

        # Active vertex morphing fails closed.
        model_morph, mesh_morph = _synthetic_model(mat, morph_weights_count=1, weights=(0.5,))
        self.assertIsNone(emb.decode_tangents(model_morph, mesh_morph, 0, 3, np.array([0, 1, 2])))

    def test_steering_wheel_spindle_binding_and_s12_vertex_packing(self) -> None:
        mat = _norm_opacity_mat(use_opacity=False, normal_scale=2.0)
        model, mesh = _synthetic_model(mat, tangent=(0.0, 0.0, 1.0, 3))
        plan = emb.plan_cabin_emboss([(model, mesh, mat)], lambda _: _rgba8_normal_dds())
        self.assertIsNotNone(plan)
        # Verify sRGB flag on diffuse DDS and linear flag on normal DDS.
        self.assertTrue(struct.unpack_from("<I", plan.diff_dds, 108)[0] & 0x8000)
        self.assertFalse(struct.unpack_from("<I", plan.nrm_dds, 108)[0] & 0x8000)

        route = plan.routes[id(mesh)]
        # Build a steering_wheel section with an embossed subsection and verify attach_pool_tangents + add_geometry.
        xyz = np.array([[0.0, 0.6, -0.2], [0.1, 0.6, -0.2], [0.0, 0.7, -0.2]], dtype=np.float64)
        nrm = np.array([[0.0, 0.0, -1.0]] * 3, dtype=np.float64)
        pool = carbin._VertexPool(arrays=(xyz, nrm, route.uv, route.uv, None))
        sub = carbin.SubSection(emb.EMBOSS_OPAQUE, 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2])
        sub.emboss = emb.EmbossSubData(plan, route.spec, route.tangents, 0)
        sub.driver_only_overlay = True
        sec = carbin.Section("steering_wheel", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), [], pool, [sub])
        # driver_only_overlay does not affect fit_wheel points.
        self.assertEqual(cp_geom.section_points(sec, wheel_fit=True), [])

        # Attach tangents with zero rake and emit via add_geometry -> stride-32 s12 carries DSF-space (T_dsf, h_dsf).
        emb.attach_pool_tangents([sec], None)
        mat_uid = bytes.fromhex("1122334455667788")
        bld = dsf_builder.Builder(b"\x01\x02\x03\x04", layout={mat_uid: (32, 5)})
        place = dsf_verts.Placement(dy=0.0, dz=0.0)
        wheel_s9 = bytes((1, 1, 0, 1))

        class _StubBinding:
            def __init__(self) -> None:
                self.decals = {id(sub): decals.Route("emboss_0", route.uv[None, ...], np.array([True]), lod=0)}
                self.paint_uv = (0.5, 0.5)

            def material(self, _s, _u, _sh):
                return mat_uid

            def sub_uv_batch(self, _s, _u, _k, raw):
                return None, raw, None, ("decal",)

        # Verify both fused native path and pure-NumPy fallback pack identical s12 tangents.
        for patch_accel in (False, True):
            bld = dsf_builder.Builder(b"\x01\x02\x03\x04", layout={mat_uid: (32, 5)})
            ctx = mock.patch.object(_accel, "load", return_value=None) if patch_accel else mock.MagicMock()
            with ctx:
                subs = dsf_geom.add_geometry(
                    bld,
                    [sec],
                    0,
                    place,
                    wheel=False,
                    textures=_StubBinding(),
                    skin={"steering_wheel": wheel_s9},
                )
            self.assertEqual(len(subs), 1)
            vb = bytes(bld.buffers[32])
            self.assertEqual(len(vb), 3 * 32)
            # Source tangent was T_f=(0,0,1), a2=3 (h_f=+1) -> T_c=(0,0,-1), h_dsf=-1 -> T_dsf=(0,0,+1), h_dsf=-1.
            for v in range(3):
                self.assertEqual(vb[v * 32 + 16 : v * 32 + 20], wheel_s9)
                s12 = struct.unpack_from("<4e", vb, v * 32 + 24)
                np.testing.assert_allclose(s12, (0.0, 0.0, 1.0, -1.0), atol=2e-3)

    def test_rake_pitch_rotation_and_cull_preserve_emboss(self) -> None:
        mat = _norm_opacity_mat(use_opacity=False, normal_scale=2.0)
        model, mesh = _synthetic_model(mat, tangent=(0.0, 0.0, 1.0, 3))
        plan = emb.plan_cabin_emboss([(model, mesh, mat)], lambda _: _rgba8_normal_dds())
        route = plan.routes[id(mesh)]
        xyz = np.array([[0.0, 0.6, -0.2], [0.1, 0.6, -0.2], [0.0, 0.7, -0.2]], dtype=np.float64)
        nrm = np.array([[0.0, 0.0, -1.0]] * 3, dtype=np.float64)
        pool = carbin._VertexPool(arrays=(xyz, nrm, route.uv, route.uv, None))
        sub = carbin.SubSection(emb.EMBOSS_OPAQUE, 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2])
        sub.emboss = emb.EmbossSubData(plan, route.spec, route.tangents, 0)
        sec = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), [], pool, [sub])
        theta = float(np.radians(10.0))
        emb.attach_pool_tangents([sec], (0.0, 0.0, theta))
        # Source T_c=(0,0,-1) pitched by rot_forza=[[1,0,0],[0,c,s],[0,-s,c]] -> (0, -sin(theta), -cos(theta)).
        expected_tc = np.array([0.0, -np.sin(theta), -np.cos(theta), -1.0])
        np.testing.assert_allclose(sec.lod0_vertices.quaternions[0], expected_tc, atol=2e-3)
        # cull_sections and decimate_section preserve sub.emboss and lod0_vertices.quaternions.
        kept = cp_vis.cull_sections([sec], {(0, 0): {0}})
        self.assertIsNotNone(kept[0].subsections[0].emboss)
        self.assertIsNotNone(kept[0].lod0_vertices.quaternions)
        np.testing.assert_allclose(kept[0].lod0_vertices.quaternions[0], expected_tc, atol=2e-3)
        dec = cp_vis.decimate_section(kept[0], 0.01)
        self.assertIsNotNone(dec.lod0_vertices.quaternions)
        np.testing.assert_allclose(dec.lod0_vertices.quaternions[0], expected_tc, atol=2e-3)
        # transform_cockpit_wheel preserves _VertexPool and rotates emboss tangents by -rot_rad about +X.
        rot_rad = float(np.radians(15.0))
        tilted = cp_geom.transform_cockpit_wheel(sec, (0.0, 0.6, -0.2), (0.0, 0.01, 0.02), rot_rad)
        self.assertIsInstance(tilted.lod0_vertices, carbin._VertexPool)
        # Combined rotation about +X: +theta from rake (y'=yc+zs, z'=-ys+zc) + rot_rad from wheel (same sign!).
        total = theta + rot_rad
        np.testing.assert_allclose(
            tilted.lod0_vertices.quaternions[0], [0.0, -np.sin(total), -np.cos(total), -1.0], atol=2e-3
        )

    def test_install_cockpit_and_capability_gating(self) -> None:
        def _build_sp(cplan: decals.CockpitDecalPlan) -> bytes:
            tex_tpl = _container("TEXC", [_leaf("UIDC", bytes(8)), _leaf("DXTC", dds.dds_header(4, 4, 1))])
            drsp_node = _container("DRSP", [tex_tpl])
            decals.install_cockpit(io.BytesIO(), drsp_node, _maco_template(), cplan, b"\xaa\xbb\xcc\xdd")
            interior = vehc(1)
            interior.children.append(_container("MDXN", [drsp_node]))
            stream = io.BytesIO()
            chnk.write_chunk(stream, None, [vehc(None), interior, vehc(None)])
            return stream.getvalue()

        # Empty plan (no emboss) emits neither 0xF024A081 nor archive.cockpit_emboss_v1.
        empty_sp = _build_sp(decals.CockpitDecalPlan())
        self.assertEqual(dsfcar.shader_requirements(empty_sp), [])

        # Plan with an emboss draw emits FORZA_CockpitEmboss_LOD1 (0xF024A081) and gates archive.cockpit_emboss_v1.
        mat = _norm_opacity_mat(use_opacity=True, normal_scale=2.0)
        model, mesh = _synthetic_model(mat)
        plan = emb.plan_cabin_emboss(
            [(model, mesh, mat)], lambda p: _rgba8_normal_dds() if p == _MFR_NRML else _bc4_unorm_dds()
        )
        route = plan.routes[id(mesh)]
        xyz = np.array([[0.0, 0.6, -0.2], [0.1, 0.6, -0.2], [0.0, 0.7, -0.2]], dtype=np.float64)
        nrm = np.array([[0.0, 0.0, -1.0]] * 3, dtype=np.float64)
        pool = carbin._VertexPool(arrays=(xyz, nrm, route.uv, route.uv, None))
        sub = carbin.SubSection(emb.EMBOSS_CUTOUT, 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2])
        sub.emboss = emb.EmbossSubData(plan, route.spec, route.tangents, 0)
        sec = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), [], pool, [sub])
        cplan = decals.plan_cockpit(
            None,
            [sec],
            atlases=Obj(get=lambda _f: (_ for _ in ()).throw(FileNotFoundError)),
            classifier=lambda _n, _s=None: ("skip", None),
            outside=lambda _s: False,
            settings={},
            encode=True,
        )
        emboss_sp = _build_sp(cplan)
        self.assertEqual(dsfcar.shader_requirements(emboss_sp), [fx.EMBOSS_CAPABILITY])
        self.assertTrue(dsfcar._shader_problems(emboss_sp, [fx.CAPABILITY]))
        self.assertEqual(dsfcar._shader_problems(emboss_sp, [fx.EMBOSS_CAPABILITY]), [])

    def test_sky_occluder_and_decals_plan_cockpit_gating(self) -> None:
        mat_cut = _norm_opacity_mat(use_opacity=True)
        model, mesh = _synthetic_model(mat_cut)
        plan = emb.plan_cabin_emboss(
            [(model, mesh, mat_cut)], lambda p: _rgba8_normal_dds() if p == _MFR_NRML else _bc4_unorm_dds()
        )
        route = plan.routes[id(mesh)]
        xyz = np.array([[0.0, 0.6, -0.2], [0.1, 0.6, -0.2], [0.0, 0.7, -0.2]], dtype=np.float64)
        nrm = np.array([[0.0, 0.0, -1.0]] * 3, dtype=np.float64)
        pool = carbin._VertexPool(arrays=(xyz, nrm, route.uv, route.uv, None))
        sub_cut = carbin.SubSection(emb.EMBOSS_CUTOUT, 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2])
        sub_cut.emboss = emb.EmbossSubData(plan, route.spec, route.tangents, 0)
        sub_opq = carbin.SubSection(emb.EMBOSS_OPAQUE, 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2])
        sec_cut = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), [], pool, [sub_cut])
        sec_opq = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), [], pool, [sub_opq])

        # Cutout emboss does not occlude sky rays; opaque emboss does.
        self.assertEqual(len(dsf_verts.body_occluder_triangles([sec_cut], lod=0)), 0)
        self.assertEqual(len(dsf_verts.body_occluder_triangles([sec_opq], lod=0)), 1)

        # decals.plan_cockpit registers emboss textures + EmbossSpec when present, and nothing when absent.
        cplan = decals.plan_cockpit(
            None,
            [sec_cut],
            atlases=Obj(get=lambda _f: (_ for _ in ()).throw(FileNotFoundError)),
            classifier=lambda _n, _s=None: ("skip", None),
            outside=lambda _s: False,
            settings={},
            encode=False,
        )
        self.assertEqual(set(cplan.textures), {"emboss_diff", "emboss_nrm"})
        self.assertEqual(len(cplan.materials), 1)
        mat_name = next(iter(cplan.materials))
        fam, spec = cplan.materials[mat_name]
        self.assertEqual(fam, "emboss_diff")
        self.assertEqual(cplan.emboss_normals[mat_name], "emboss_nrm")
        self.assertIsInstance(spec, fx.EmbossSpec)
        self.assertEqual(spec.clip, 0.5)
        self.assertEqual(spec.normal_scale, 2.0)

        # Section with no emboss sub emits zero emboss textures or materials.
        empty_plan = decals.plan_cockpit(
            None,
            [carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), [], pool, [])],
            atlases=Obj(get=lambda _f: (_ for _ in ()).throw(FileNotFoundError)),
            classifier=lambda _n, _s=None: ("skip", None),
            outside=lambda _s: False,
            settings={},
            encode=False,
        )
        self.assertEqual(empty_plan.textures, {})
        self.assertEqual(empty_plan.materials, {})

    def test_identical_tiles_share_one_cell(self) -> None:
        mat = _norm_opacity_mat()
        m1, mesh1 = _synthetic_model(mat)
        m2, mesh2 = _synthetic_model(mat)
        plan = emb.plan_cabin_emboss([(m1, mesh1, mat), (m2, mesh2, mat)], lambda _: _rgba8_normal_dds())
        self.assertIsNotNone(plan)
        self.assertEqual(plan.size, (64, 64))
        np.testing.assert_allclose(plan.routes[id(mesh1)].uv, plan.routes[id(mesh2)].uv)


if __name__ == "__main__":
    unittest.main()
