"""Offline unit tests for FH4 rotor / ambakes_rotor brake-disc shader decoding (#1240 PR 2)."""

from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace as Obj

import numpy as np

from dsfforza.convert import fh4, fh4_emblems, paint
from dsfforza.convert.fh4 import materials
from dsfforza.formats import dds


def _rgba8_dds(rgba: np.ndarray, *, fmt: int = 28) -> bytes:
    """Build a minimal DX10 RGBA8 (28 UNORM or 29 UNORM_SRGB) DDS payload."""
    h, w, _ = rgba.shape
    header = dds.dds_header(w, h, 1, fourcc=b"DX10", linear_size=w * h * 4)
    return header + struct.pack("<5I", fmt, 3, 0, 1, 0) + rgba.astype(np.uint8).tobytes()


def _bc4_const_dds(value_u8: int, w: int = 4, h: int = 4) -> bytes:
    """Build a minimal DX10 BC4_UNORM (80) DDS filled with a constant byte."""
    block = bytes([value_u8, value_u8, 0, 0, 0, 0, 0, 0])
    nblocks = (w // 4) * (h // 4)
    header = dds.dds_header(w, h, 1, fourcc=b"DX10", linear_size=nblocks * 8)
    return header + struct.pack("<5I", 80, 3, 0, 1, 0) + block * nblocks


def _bc5_const_dds(r_u8: int, g_u8: int, w: int = 4, h: int = 4) -> bytes:
    """Build a minimal DX10 BC5_UNORM (83) DDS filled with constant R and G."""
    block = bytes([r_u8, r_u8, 0, 0, 0, 0, 0, 0, g_u8, g_u8, 0, 0, 0, 0, 0, 0])
    nblocks = (w // 4) * (h // 4)
    header = dds.dds_header(w, h, 1, fourcc=b"DX10", linear_size=nblocks * 16)
    return header + struct.pack("<5I", 83, 3, 0, 1, 0) + block * nblocks


def _const_alpha_dds(alpha_u8: int, *, fmt: int = 28, w: int = 4, h: int = 4) -> bytes:
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[:, :, 0] = 128
    rgba[:, :, 1] = 128
    rgba[:, :, 2] = 255
    rgba[:, :, 3] = alpha_u8
    return _rgba8_dds(rgba, fmt=fmt)


def _ns(textures: dict[str, bytes] | None = None) -> dict:
    store = {k.casefold(): v for k, v in (textures or {}).items()}

    class _Texture:
        @staticmethod
        def from_path(path: str):
            key = path.casefold()
            if key not in store:
                raise KeyError(path)
            return Obj(buffer=store[key])

    return {"ShaderParameterName": Obj(), "Texture": _Texture}


def _rotor_mat(
    *,
    shader: str = "rotor",
    name: str = "rotor_drilled_001",
    c0=(0.0, 0.0, 0.0, 1.0),
    c1=(0.0, 0.0, 0.0, 1.0),
    c2=(0.1, 0.1, 0.1, 1.0),
    c3=(0.549585, 0.556114, 0.554256, 1.0),
    c4=(18.0, 1.5),
    diff_lerp: bool = False,
    grain_blend: bool = True,
    t18: str | None = "t18",
    t17: str | None = "t17",
    t19: str | None = "t19",
    extra_values: dict | None = None,
) -> Obj:
    values = {
        materials.ROTOR_DIFFUSE_A: c0,
        materials.ROTOR_DIFFUSE_B: c1,
        fh4_emblems.FIRST: c2,
        fh4_emblems.MULTIPLIER: c3,
        materials.ROTOR_DISC_TILING: c4,
        materials.ROTOR_DIFFUSE_LERP: diff_lerp,
        materials.ROTOR_GRAIN_BLEND: grain_blend,
    }
    if extra_values:
        values.update(extra_values)
    fields = {k: Obj(value=v) for k, v in values.items() if v is not None}
    for k, p in (
        (materials.ROTOR_DISC_MAP, t18),
        (materials.ROTOR_GRAIN_MAP, t17),
        (materials.ROTOR_BLEND_MAP, t19),
    ):
        if p is not None:
            fields[k] = Obj(path=p)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


class RotorSwatchTests(unittest.TestCase):
    def test_brushed_iron_rotor_blends_t18_and_t17_by_t19(self):
        # ACU_IntegraR_01 / NIS_GTR_17 iron disc: C0=C1=0, C2=0.1, C3=(0.549585,0.556114,0.554256).
        a18, a17, m19 = 212 / 255.0, 195 / 255.0, 153 / 255.0
        ns = _ns(
            {
                "t18": _const_alpha_dds(212),
                "t17": _const_alpha_dds(195),
                "t19": _bc4_const_dds(153),
            }
        )
        mat = _rotor_mat(name="metal_rgh", diff_lerp=False, grain_blend=True)
        w = a18 + m19 * (a17 - a18)
        expected = tuple(round(paint.linear_to_srgb(0.1 + w * (c - 0.1)) * 255) for c in (0.549585, 0.556114, 0.554256))
        self.assertEqual(fh4.swatch(ns, mat), expected)

    def test_ambakes_rotor_matches_rotor_equations(self):
        ns = _ns(
            {
                "t18": _const_alpha_dds(200),
                "t17": _const_alpha_dds(180),
                "t19": _bc4_const_dds(128),
            }
        )
        r_std = _rotor_mat(shader="rotor")
        r_amb = _rotor_mat(shader="ambakes_rotor")
        self.assertEqual(fh4.swatch(ns, r_amb), fh4.swatch(ns, r_std))

    def test_drilled_unblended_rotor_ignores_missing_t17_and_t19(self):
        # AUD_R8Plus_13 / POR_911GT3RS_16: C7.z=False -> w = T18.a directly; T17/T19 unread.
        ns = _ns({"t18": _const_alpha_dds(126)})
        mat = _rotor_mat(
            c2=(0.04, 0.04, 0.04, 1.0),
            c3=(0.449585, 0.456114, 0.454256, 1.0),
            diff_lerp=False,
            grain_blend=False,
            t17="missing_t17",
            t19="missing_t19",
        )
        w = 126 / 255.0
        expected = tuple(
            round(paint.linear_to_srgb(0.04 + w * (c - 0.04)) * 255) for c in (0.449585, 0.456114, 0.454256)
        )
        self.assertEqual(fh4.swatch(ns, mat), expected)

    def test_carbon_ceramic_dielectric_diffuse_lerp(self):
        # BMW_M4GTS_16 rotor_drilled_027: C7.x=True, C0/C1 warm/cool grey, C2=C3=0.04.
        c0 = (0.08866, 0.08228, 0.07819, 1.0)
        c1 = (0.18116, 0.18782, 0.19462, 1.0)
        ns = _ns({"t18": _const_alpha_dds(126)})
        mat = _rotor_mat(
            c0=c0,
            c1=c1,
            c2=(0.04, 0.04, 0.04, 1.0),
            c3=(0.04, 0.04, 0.04, 1.0),
            diff_lerp=True,
            grain_blend=False,
            t17=None,
            t19=None,
        )
        a18 = 126 / 255.0
        expected = tuple(
            round(paint.linear_to_srgb((a + a18 * (b - a)) * 0.96 + 0.04) * 255)
            for a, b in zip(c0[:3], c1[:3], strict=True)
        )
        self.assertEqual(fh4.swatch(ns, mat), expected)

    def test_constant_endpoints_skip_texture_loading(self):
        # BMW_M4GTS_16 rotor_edge_001: C0=C1=0, C2=C3=0.1 -> sRGB (89, 89, 89) without textures.
        mat = _rotor_mat(
            c0=(0.0, 0.0, 0.0, 1.0),
            c2=(0.1, 0.1, 0.1, 1.0),
            c3=(0.1, 0.1, 0.1, 1.0),
            diff_lerp=False,
            grain_blend=True,
            t18="missing_t18",
            t17="missing_t17",
            t19="missing_t19",
        )
        self.assertEqual(fh4.swatch(_ns(), mat), (89, 89, 89))

    def test_d3d11_alpha_never_srgb_decoded_and_bc5_defaults_alpha_to_one(self):
        # Alpha on RGBA8_UNORM_SRGB (DXGI 29) stays linear 128/255 (not srgb_to_linear(128/255)).
        ns = _ns(
            {
                "t18_srgb": _const_alpha_dds(128, fmt=29),
                "t18_bc5": _bc5_const_dds(10, 20),
                "t19_srgb": _rgba8_dds(np.full((4, 4, 4), (128, 0, 0, 255), dtype=np.uint8), fmt=29),
                "t17_zero": _const_alpha_dds(0),
            }
        )
        mat_srgb_a = _rotor_mat(
            c2=(0.0, 0.0, 0.0, 1.0),
            c3=(1.0, 1.0, 1.0, 1.0),
            grain_blend=False,
            t18="t18_srgb",
        )
        self.assertEqual(fh4.swatch(ns, mat_srgb_a), (round(paint.linear_to_srgb(128 / 255.0) * 255),) * 3)
        # BC5_UNORM (MER_AMGHammer_87 rotor_drilled_040_nrml) has no alpha -> hardware returns 1.0.
        mat_bc5 = _rotor_mat(
            c2=(0.1, 0.1, 0.1, 1.0),
            c3=(0.5, 0.5, 0.5, 1.0),
            grain_blend=False,
            t18="t18_bc5",
        )
        self.assertEqual(fh4.swatch(ns, mat_bc5), (round(paint.linear_to_srgb(0.5) * 255),) * 3)
        # T19.r on DXGI 29 sRGB-decodes red=128 -> linear ~0.21586 (blending T18=1.0 toward T17=0.0).
        mat_t19_srgb = _rotor_mat(
            c2=(0.0, 0.0, 0.0, 1.0),
            c3=(1.0, 1.0, 1.0, 1.0),
            grain_blend=True,
            t18="t18_bc5",
            t17="t17_zero",
            t19="t19_srgb",
        )
        lin_m19 = paint.srgb_to_linear(128 / 255.0)
        self.assertEqual(fh4.swatch(ns, mat_t19_srgb), (round(paint.linear_to_srgb(1.0 - lin_m19) * 255),) * 3)

    def test_uv3_sampling_tiling_v_unflip_and_per_sample_correlation(self):
        # Two-band vertical T18 (top half alpha=0, bottom half alpha=255) and T19 (left=0, right=255).
        t18 = np.zeros((4, 4, 4), dtype=np.uint8)
        t18[2:, :, 3] = 255  # v in [0.5, 1.0) -> alpha=1.0; v in [0.0, 0.5) -> alpha=0.0
        t17 = np.zeros((4, 4, 4), dtype=np.uint8)
        t17[:, :, 3] = 255
        t19 = np.zeros((4, 4, 4), dtype=np.uint8)
        t19[:, 2:, 0] = 255  # u in [0.5, 1.0) -> m19=1.0; u in [0.0, 0.5) -> m19=0.0
        ns = _ns({"t18": _rgba8_dds(t18), "t17": _rgba8_dds(t17), "t19": _rgba8_dds(t19)})
        # C4.xy = (1, 1), C7.x=True, C0=(0,0,0), C1=(1,0,0), C2=(0,0,0), C3=(0,0,1), C7.z=False.
        # On bottom half (a18=1): D=(1,0,0), F0=(0,0,1) -> R = D*(1-F0)+F0 = (1, 0, 1).
        # On top half (a18=0): D=(0,0,0), F0=(0,0,0) -> R = (0, 0, 0).
        # Equal-area average: R_bar = (0.5, 0, 0.5). (Uncorrelated E[D]*(1-E[F0])+E[F0] would be (0.5, 0, 0.5),
        # so test same-channel correlation: C1=(1,0,0), C3=(1,0,0) -> R=1 on bottom, 0 on top -> mean 0.5,
        # whereas E[D]*(1-E[F0])+E[F0] = 0.5*(1-0.5)+0.5 = 0.75!)
        mat_corr = _rotor_mat(
            c0=(0.0, 0.0, 0.0, 1.0),
            c1=(1.0, 0.0, 0.0, 1.0),
            c2=(0.0, 0.0, 0.0, 1.0),
            c3=(1.0, 0.0, 0.0, 1.0),
            c4=(1.0, 1.0),
            diff_lerp=True,
            grain_blend=False,
        )
        tri_top = np.array([[[0.25, 0.125], [0.25, 0.125], [0.25, 0.125]]])
        tri_bot = np.array([[[0.25, 0.875], [0.25, 0.875], [0.25, 0.875]]])
        uv3_both = np.concatenate([tri_top, tri_bot], axis=0)
        # Equal area -> exact linear 0.5 -> sRGB 188 (not uncorrelated 0.75 -> sRGB 225).
        self.assertEqual(
            materials.rotor_swatch(ns, mat_corr, uv3_tris=uv3_both, areas=np.array([1.0, 1.0])),
            (round(paint.linear_to_srgb(0.5) * 255), 0, 0),
        )
        # Area weighting: top triangle 3x larger -> mean R = 0.25 -> sRGB 137.
        self.assertEqual(
            materials.rotor_swatch(ns, mat_corr, uv3_tris=uv3_both, areas=np.array([3.0, 1.0])),
            (round(paint.linear_to_srgb(0.25) * 255), 0, 0),
        )
        # T19 blend at constant UV3: left (u=0.125, v=0.125) has m19=0 -> w=a18=0; right (u=0.875, v=0.125) has m19=1 -> w=a17=1.
        mat_blend = _rotor_mat(
            c0=(0.0, 0.0, 0.0, 1.0),
            c2=(0.0, 0.0, 0.0, 1.0),
            c3=(1.0, 1.0, 1.0, 1.0),
            c4=(1.0, 1.0),
            diff_lerp=False,
            grain_blend=True,
        )
        uv3_left = np.array([[[0.125, 0.125], [0.125, 0.125], [0.125, 0.125]]])
        uv3_right = np.array([[[0.875, 0.125], [0.875, 0.125], [0.875, 0.125]]])
        self.assertEqual(materials.rotor_swatch(ns, mat_blend, uv3_tris=uv3_left), (0, 0, 0))
        self.assertEqual(materials.rotor_swatch(ns, mat_blend, uv3_tris=uv3_right), (255, 255, 255))

    def test_sheets_plan_rotors_unflips_v_and_separates_shared_start_count_meshes(self):
        # Top half (unflipped v in [0, 0.5)) -> alpha=0; bottom half (unflipped v in [0.5, 1.0)) -> alpha=255.
        # In model.uvs[3], Blender V-flip stores (1 - v): so stored v=0.875 -> unflipped v=0.125 (black),
        # and stored v=0.125 -> unflipped v=0.875 (white).
        t18 = np.zeros((4, 4, 4), dtype=np.uint8)
        t18[2:, :, 3] = 255
        ns = _ns({"t18": _rgba8_dds(t18)})
        mat = _rotor_mat(
            c0=(0.0, 0.0, 0.0, 1.0),
            c2=(0.0, 0.0, 0.0, 1.0),
            c3=(1.0, 1.0, 1.0, 1.0),
            c4=(1.0, 1.0),
            diff_lerp=False,
            grain_blend=False,
            t17=None,
            t19=None,
        )
        pts = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
        nrm = np.array([[1.0, 0.0, 0.0]] * 3)
        faces = np.array([[0, 1, 2]])
        uv3_by_mesh = {}
        uv_tr = [((0.0, 1.0), (0.0, 1.0))] * 4

        class _FakeModel:
            def __init__(self):
                self.materials = [mat]
                self.draw_groups = 1
                self.uvs = []
                self.meshes = [
                    Obj(
                        name="rotor_a",
                        material_id=0,
                        render_pass=0x11,
                        levels_of_detail=2,
                        vertex_layout_id=0,
                        uv_transforms=uv_tr,
                    ),
                    Obj(
                        name="rotor_b",
                        material_id=0,
                        render_pass=0x11,
                        levels_of_detail=8,
                        vertex_layout_id=0,
                        uv_transforms=uv_tr,
                    ),
                ]
                self.vertex_layouts = [Obj(elements={"TEXCOORD3": Obj(format=35)})]

            def process_mesh(self, mesh):
                self.uvs = [
                    [(0.0, 0.0)] * 3,
                    [(0.0, 0.0)] * 3,
                    [(0.0, 0.0)] * 3,
                    uv3_by_mesh[id(mesh)],
                ]
                return None, faces, pts, nrm, 0, None

        model = _FakeModel()
        # Same (model, mat, start=0, count=3), different UV3 (FOR_FocusRS_17 scenario).
        uv3_by_mesh[id(model.meshes[0])] = [(0.25, 0.875)] * 3  # unflipped v=0.125 -> alpha=0 -> (0,0,0)
        uv3_by_mesh[id(model.meshes[1])] = [(0.25, 0.125)] * 3  # unflipped v=0.875 -> alpha=1 -> (255,255,255)
        atlas = fh4.Sheets(ns)
        atlas.plan([("Brakes", model, 10, 0, False)], set())

        model.process_mesh(model.meshes[0])
        uv_a = atlas.uv(mat, model, 0, 3, mesh=model.meshes[0])
        model.process_mesh(model.meshes[1])
        uv_b = atlas.uv(mat, model, 0, 3, mesh=model.meshes[1])

        self.assertEqual(uv_a, atlas.solid((0, 0, 0), 3))
        self.assertEqual(uv_b, atlas.solid((255, 255, 255), 3))
        self.assertEqual(atlas.unresolved, set())

    def test_sheets_plan_rotors_no_collision_on_identical_endpoints_or_shared_uv3_buffer(self):
        # Top half (unflipped v in [0, 0.5)) -> alpha=0; bottom half (unflipped v in [0.5, 1.0)) -> alpha=255.
        t18 = np.zeros((4, 4, 4), dtype=np.uint8)
        t18[2:, :, 3] = 255
        ns = _ns({"t18": _rgba8_dds(t18)})
        mat = _rotor_mat(
            c0=(0.0, 0.0, 0.0, 1.0),
            c2=(0.0, 0.0, 0.0, 1.0),
            c3=(1.0, 1.0, 1.0, 1.0),
            c4=(1.0, 1.0),
            diff_lerp=False,
            grain_blend=False,
            t17=None,
            t19=None,
        )
        # 5 vertices so endpoints [0] and [-1] are identical, while interior vertices [1..3] form the active triangle.
        pts = np.array(
            [
                [0.0, 0.0, 0.0],
                [0.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [0.0, 1.0, 0.0],
                [1.0, 1.0, 0.0],
            ]
        )
        nrm = np.array([[1.0, 0.0, 0.0]] * 5)
        uv_tr = [((0.0, 1.0), (0.0, 1.0))] * 4

        # Case 1: identical vertex range (0, 5) and identical UV endpoints [0] & [-1], different interior UV3.
        uv3_dark = [(0.25, 0.875), (0.25, 0.875), (0.25, 0.875), (0.25, 0.875), (0.25, 0.875)]
        uv3_bright = [(0.25, 0.875), (0.25, 0.125), (0.25, 0.125), (0.25, 0.125), (0.25, 0.875)]
        faces_interior = np.array([[1, 2, 3]])

        class _InteriorModel:
            def __init__(self):
                self.materials = [mat]
                self.draw_groups = 1
                self.uvs = []
                self.meshes = [
                    Obj(
                        name="rotor_dark",
                        material_id=0,
                        render_pass=0x11,
                        levels_of_detail=2,
                        vertex_layout_id=0,
                        uv_transforms=uv_tr,
                    ),
                    Obj(
                        name="rotor_bright",
                        material_id=0,
                        render_pass=0x11,
                        levels_of_detail=8,
                        vertex_layout_id=0,
                        uv_transforms=uv_tr,
                    ),
                ]
                self.vertex_layouts = [Obj(elements={"TEXCOORD3": Obj(format=35)})]
                self._uvs = {id(self.meshes[0]): uv3_dark, id(self.meshes[1]): uv3_bright}

            def process_mesh(self, mesh):
                self.uvs = [[(0.0, 0.0)] * 5] * 3 + [self._uvs[id(mesh)]]
                return None, faces_interior, pts, nrm, 0, None

        m1 = _InteriorModel()
        atlas1 = fh4.Sheets(ns)
        atlas1.plan([("Brakes", m1, 10, 0, False)], set())
        _, v_dark, _, _ = fh4.mesh_data(m1, m1.meshes[0], mat, "rotor_dark", 0, atlas1)
        _, v_bright, _, _ = fh4.mesh_data(m1, m1.meshes[1], mat, "rotor_bright", 0, atlas1)
        np.testing.assert_allclose(v_dark._arrays[2], atlas1.solid((0, 0, 0), 5))
        np.testing.assert_allclose(v_bright._arrays[2], atlas1.solid((255, 255, 255), 5))
        # Direct Sheets.uv(..., mesh=None) also distinguishes differing interior UV3 bytes.
        m1.process_mesh(m1.meshes[0])
        self.assertEqual(atlas1.uv(mat, m1, 0, 5), atlas1.solid((0, 0, 0), 5))
        m1.process_mesh(m1.meshes[1])
        self.assertEqual(atlas1.uv(mat, m1, 0, 5), atlas1.solid((255, 255, 255), 5))

        # Case 2: identical vertex range AND identical full UV3 buffer, different triangle indices (JAG_XFRS_15 LOD pair).
        shared_uv3 = [(0.25, 0.875), (0.25, 0.875), (0.25, 0.875), (0.25, 0.125), (0.25, 0.125), (0.25, 0.125)]
        pts6 = np.array(
            [
                [0.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [0.0, 1.0, 0.0],
                [0.0, 0.0, 1.0],
                [1.0, 0.0, 1.0],
                [0.0, 1.0, 1.0],
            ]
        )
        nrm6 = np.array([[1.0, 0.0, 0.0]] * 6)

        class _SharedBufferModel:
            def __init__(self):
                self.materials = [mat]
                self.draw_groups = 1
                self.uvs = []
                self.meshes = [
                    Obj(
                        name="rotor_lod1",
                        material_id=0,
                        render_pass=0x11,
                        levels_of_detail=2,
                        vertex_layout_id=0,
                        uv_transforms=uv_tr,
                    ),
                    Obj(
                        name="rotor_lod2",
                        material_id=0,
                        render_pass=0x11,
                        levels_of_detail=8,
                        vertex_layout_id=0,
                        uv_transforms=uv_tr,
                    ),
                ]
                self.vertex_layouts = [Obj(elements={"TEXCOORD3": Obj(format=35)})]
                self._faces = {id(self.meshes[0]): np.array([[0, 1, 2]]), id(self.meshes[1]): np.array([[3, 4, 5]])}

            def process_mesh(self, mesh):
                self.uvs = [[(0.0, 0.0)] * 6] * 3 + [shared_uv3]
                return None, self._faces[id(mesh)], pts6, nrm6, 0, None

        m2 = _SharedBufferModel()
        atlas2 = fh4.Sheets(ns)
        atlas2.plan([("Brakes", m2, 10, 0, False)], set())
        _, v_lod1, _, _ = fh4.mesh_data(m2, m2.meshes[0], mat, "rotor_lod1", 0, atlas2)
        _, v_lod2, _, _ = fh4.mesh_data(m2, m2.meshes[1], mat, "rotor_lod2", 0, atlas2)
        np.testing.assert_allclose(v_lod1._arrays[2], atlas2.solid((0, 0, 0), 6))
        np.testing.assert_allclose(v_lod2._arrays[2], atlas2.solid((255, 255, 255), 6))

    def test_zero_area_degenerate_triangles_fail_closed_and_mixed_skips_zero_area(self):
        t18 = np.zeros((4, 4, 4), dtype=np.uint8)
        t18[2:, :, 3] = 255
        ns = _ns({"t18": _rgba8_dds(t18)})
        mat = _rotor_mat(
            c0=(0.0, 0.0, 0.0, 1.0),
            c2=(0.0, 0.0, 0.0, 1.0),
            c3=(1.0, 1.0, 1.0, 1.0),
            c4=(1.0, 1.0),
            diff_lerp=False,
            grain_blend=False,
            t17=None,
            t19=None,
        )
        tri_dark = np.array([[[0.25, 0.125], [0.25, 0.125], [0.25, 0.125]]])
        tri_bright = np.array([[[0.25, 0.875], [0.25, 0.875], [0.25, 0.875]]])
        uv3_both = np.concatenate([tri_dark, tri_bright], axis=0)
        # All-zero-area triangles must fail closed (None), not fall back to uniform weights.
        self.assertIsNone(materials.rotor_swatch(ns, mat, uv3_tris=uv3_both, areas=np.array([0.0, 0.0])))
        # Constant-endpoint rotor with all-zero-area triangles also fails closed.
        const_mat = _rotor_mat(
            c0=(0.0, 0.0, 0.0, 1.0),
            c2=(0.1, 0.1, 0.1, 1.0),
            c3=(0.1, 0.1, 0.1, 1.0),
            diff_lerp=False,
            grain_blend=False,
            t18=None,
            t17=None,
            t19=None,
        )
        self.assertIsNone(materials.rotor_swatch(ns, const_mat, uv3_tris=uv3_both, areas=np.array([0.0, 0.0])))
        # Mixed zero-area + positive-area skips the degenerate bright triangle cleanly -> (0, 0, 0).
        self.assertEqual(materials.rotor_swatch(ns, mat, uv3_tris=uv3_both, areas=np.array([2.0, 0.0])), (0, 0, 0))
        # Negative, NaN, mismatched, and boolean areas all fail closed.
        for bad_areas in (
            np.array([-1.0, 2.0]),
            np.array([float("nan"), 1.0]),
            np.array([1.0]),
            [True, 1.0],
            np.array([True, False]),
            ["bad", 1.0],
        ):
            with self.subTest(bad_areas=bad_areas):
                self.assertIsNone(materials.rotor_swatch(ns, mat, uv3_tris=uv3_both, areas=bad_areas))

    def test_plan_rotors_missing_or_invalid_uv_transforms_and_degenerate_mesh_fail_closed(self):
        t18 = _const_alpha_dds(200)
        ns = _ns({"t18": t18})
        mat = _rotor_mat(
            c0=(0.0, 0.0, 0.0, 1.0),
            c2=(0.0, 0.0, 0.0, 1.0),
            c3=(1.0, 1.0, 1.0, 1.0),
            c4=(1.0, 1.0),
            diff_lerp=False,
            grain_blend=False,
            t17=None,
            t19=None,
        )
        good_tr = ((0.0, 1.0), (0.0, 1.0))
        good_pts = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
        degen_pts = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0]])  # collinear -> area 0
        nrm = np.array([[1.0, 0.0, 0.0]] * 3)
        faces = np.array([[0, 1, 2]])

        bad_cases = [
            ("missing_uv_transforms", None, good_pts),
            ("short_uv_transforms", [good_tr, good_tr, good_tr], good_pts),
            ("none_uv_transform_3", [good_tr, good_tr, good_tr, None], good_pts),
            ("bool_uv_transform_3", [good_tr, good_tr, good_tr, ((True, 1.0), (0.0, 1.0))], good_pts),
            ("nan_uv_transform_3", [good_tr, good_tr, good_tr, ((float("nan"), 1.0), (0.0, 1.0))], good_pts),
            ("degenerate_zero_area_mesh", [good_tr] * 4, degen_pts),
        ]
        for label, uv_tr, pts in bad_cases:
            with self.subTest(case=label):
                mesh = Obj(
                    name="rotor_bad",
                    material_id=0,
                    render_pass=0x11,
                    levels_of_detail=2,
                    vertex_layout_id=0,
                )
                if uv_tr is not None:
                    mesh.uv_transforms = uv_tr

                class _BadModel:
                    def __init__(self, m=mesh, p=pts):
                        self.materials = [mat]
                        self.draw_groups = 1
                        self.uvs = [[(0.0, 0.0)] * 3] * 4
                        self.meshes = [m]
                        self.vertex_layouts = [Obj(elements={"TEXCOORD3": Obj(format=35)})]
                        self._pts = p

                    def process_mesh(self, _mesh):
                        return None, faces, self._pts, nrm, 0, None

                model = _BadModel()
                atlas = fh4.Sheets(ns)
                atlas.plan([("Brakes", model, 2, 0, False)], set())
                self.assertIn((id(model), id(mesh)), atlas.rotors)
                self.assertIsNone(atlas.rotors[id(model), id(mesh)])
                uv = atlas.uv(mat, model, 0, 3, mesh=mesh)
                self.assertEqual(uv, atlas.solid((255, 255, 255), 3))
                self.assertIn("rotor_drilled_001", atlas.unresolved)

    def test_fail_closed_on_missing_or_invalid_parameters_and_textures(self):
        ns = _ns({"t18": _const_alpha_dds(200), "t17": _const_alpha_dds(180), "t19": _bc4_const_dds(128)})
        cases = [
            ("missing_c0", _rotor_mat(c0=None)),
            ("missing_c2", _rotor_mat(c2=None)),
            ("missing_c3", _rotor_mat(c3=None)),
            ("missing_c1_when_diff_lerp", _rotor_mat(c1=None, diff_lerp=True)),
            ("missing_c4", _rotor_mat(c4=None)),
            ("nonfinite_c4", _rotor_mat(c4=(float("nan"), 1.0))),
            ("missing_t18", _rotor_mat(t18="absent")),
            ("missing_t17_when_blend", _rotor_mat(grain_blend=True, t17="absent")),
            ("missing_t19_when_blend", _rotor_mat(grain_blend=True, t19="absent")),
            ("out_of_range_c3", _rotor_mat(c3=(1.5, 0.5, 0.5, 1.0))),
            ("negative_c2", _rotor_mat(c2=(-0.1, 0.1, 0.1, 1.0))),
            ("non_bool_switch", _rotor_mat(diff_lerp=None)),
            # Malformed numeric / non-sequence types must return None (never raise TypeError/ValueError).
            ("scalar_c0", _rotor_mat(c0=5)),
            ("string_c0", _rotor_mat(c0="abc")),
            ("string_elems_c0", _rotor_mat(c0=("a", "b", "c"))),
            ("dict_c2", _rotor_mat(c2={0: 0.1, 1: 0.1, 2: 0.1})),
            ("none_elem_c2", _rotor_mat(c2=(0.1, 0.1, None, 1.0))),
            ("string_c4", _rotor_mat(c4=("bad", 1.0))),
            ("none_c4", _rotor_mat(c4=(None, 1.0))),
            ("scalar_c4", _rotor_mat(c4=18.0)),
            ("non_str_t18_path", _rotor_mat(t18=123)),
            # Booleans inside vector/tiling params must not be coerced to 1.0 / 0.0.
            ("bool_in_c0", _rotor_mat(c0=(True, False, 0.5, 1.0))),
            ("bool_in_c2", _rotor_mat(c2=(False, False, False, 1.0))),
            ("bool_in_c3", _rotor_mat(c3=(True, True, True, 1.0))),
            ("bool_ndarray_c3", _rotor_mat(c3=np.array([True, False, True]))),
            ("bool_in_c4_u", _rotor_mat(c4=(True, 1.0))),
            ("bool_in_c4_v", _rotor_mat(c4=(1.0, False))),
        ]
        for label, mat in cases:
            with self.subTest(case=label):
                self.assertIsNone(fh4.swatch(ns, mat))


if __name__ == "__main__":
    unittest.main()
