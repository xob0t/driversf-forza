"""Tests for #1243 Bucket B4: gls_ch1norm_alphaknockout(_updated) lamp covers."""

from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace as Obj
from unittest import mock

import numpy as np

from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import fh4, fh4_lamps, paint
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import lamp_shaders as ls
from dsfforza.convert.fh4 import materials
from dsfforza.formats import carbin
from dsfforza.game import car_render as cr


def _dds_rgba8(rgba: np.ndarray, fmt: int) -> bytes:
    """Build a minimal valid DX10 DDS payload for DXGI 28 (UNORM) or 29 (UNORM_SRGB)."""
    h, w, _ = rgba.shape
    hdr = bytearray(148)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    struct.pack_into("<II", hdr, 12, h, w)
    hdr[84:88] = b"DX10"
    struct.pack_into("<I", hdr, 128, fmt)
    return bytes(hdr) + np.ascontiguousarray(rgba, dtype=np.uint8).tobytes()


def _dds_bc4(blocks_byte: int, w: int, h: int, *, fmt: int = 80) -> bytes:
    hdr = bytearray(148)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    struct.pack_into("<I", hdr, 8, 0x1007)
    struct.pack_into("<II", hdr, 12, h, w)
    struct.pack_into("<I", hdr, 76, 32)
    struct.pack_into("<I", hdr, 80, 4)
    hdr[84:88] = b"DX10"
    struct.pack_into("<I", hdr, 108, 0x1000)
    struct.pack_into("<IIIII", hdr, 128, fmt, 3, 0, 1, 0)
    block = bytes([blocks_byte, blocks_byte, 0, 0, 0, 0, 0, 0])
    return bytes(hdr) + block * (((w + 3) // 4) * ((h + 3) // 4))


def _knockout_mat(
    name: str = "gls_clear_custom_line",
    *,
    shader: str = "gls_ch1norm_alphaknockout",
    tint=(1.0, 1.0, 1.0, 1.0),
    opacity: float = 0.3152,
    cov_path: str = "cov.swatchbin",
    cov_tiling=(1.0, 1.0),
    op_map_enabled: bool | None = None,
    op_path: str | None = None,
    op_tiling=(1.0, 1.0),
    extra_fields: dict | None = None,
):
    fields = {
        materials.GLASS_TINT: Obj(value=tint),
        materials.ALPHA_KNOCKOUT_OPACITY: Obj(value=opacity),
        materials.ALPHA_KNOCKOUT_COV_TILING: Obj(value=cov_tiling),
        materials.ALPHA_KNOCKOUT_COV_MAP: Obj(path=cov_path),
    }
    if shader == materials.ALPHA_KNOCKOUT_UPDATED:
        fields[materials.ALPHA_KNOCKOUT_OP_MAP_ENABLED] = Obj(value=False if op_map_enabled is None else op_map_enabled)
        if op_path is not None:
            fields[materials.ALPHA_KNOCKOUT_OP_MAP] = Obj(path=op_path)
            fields[materials.ALPHA_KNOCKOUT_OP_TILING] = Obj(value=op_tiling)
    if extra_fields:
        fields.update(extra_fields)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


def _quad_model(mats, mesh_specs, *, draw_groups: int = materials.EXTERIOR):
    all_uvs = []
    meshes = []
    faces_by_mesh = {}
    pts_by_mesh = {}
    starts_by_mesh = {}
    for spec in mesh_specs:
        m_name, mat_id, (u0, v0, u1, v1) = spec[:3]
        rp = spec[3] if len(spec) > 3 else 0x3C
        start = len(all_uvs)
        quad_uv = [(u0, 1.0 - v0), (u1, 1.0 - v0), (u1, 1.0 - v1), (u0, 1.0 - v1)]
        all_uvs.extend(quad_uv)
        pts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)]
        faces = [(0, 1, 2), (0, 2, 3)]
        mesh = Obj(
            name=m_name,
            material_id=mat_id,
            levels_of_detail=2,
            render_pass=rp,
            vertex_layout_id=0,
            uv_transforms=[((u0, u1 - u0), (v0, v1 - v0))],
        )
        meshes.append(mesh)
        faces_by_mesh[id(mesh)] = faces
        pts_by_mesh[id(mesh)] = pts
        starts_by_mesh[id(mesh)] = start
    layout = Obj(elements={"TEXCOORD0": Obj(format=35)})

    def process_mesh(mesh):
        pts = pts_by_mesh[id(mesh)]
        return None, faces_by_mesh[id(mesh)], pts, [(0.0, 0.0, 1.0)] * len(pts), starts_by_mesh[id(mesh)], None

    return Obj(
        meshes=meshes,
        materials=list(mats),
        vertex_layouts=[layout],
        uvs=[all_uvs],
        draw_groups=draw_groups,
        process_mesh=process_mesh,
    )


def _sheets_for(textures: dict[str, bytes]) -> fh4.Sheets:
    by_low = {k.replace("\\", "/").casefold(): v for k, v in textures.items()}

    def from_path(path):
        key = path.replace("\\", "/").casefold()
        if key not in by_low:
            raise KeyError(path)
        return Obj(buffer=by_low[key])

    return fh4.Sheets({"Texture": Obj(from_path=from_path)})


class B4ConstantAndVaryingKnockout(unittest.TestCase):
    def test_constant_solid_levante_routes_to_solid_swatch(self):
        # MAS_LevanteS_17: cov=1.0 everywhere, tint=(1,1,1), op=0.15 -> o1=(0.85,0.85,0.85) -> sRGB (237,237,237).
        mat = _knockout_mat("gls_CH1Norm_AlphaCutOut", tint=(1.0, 1.0, 1.0, 1.0), opacity=0.15)
        model = _quad_model([mat], [("glasslhl_a", 0, (0.1, 0.1, 0.9, 0.9))])
        sheets = _sheets_for({"cov.swatchbin": _dds_bc4(255, 32, 32)})
        sheets.plan([("PrimaryLights", model, 2)], {})

        draw_id = (id(model), id(model.meshes[0]))
        expected_rgb = materials.srgb_tint_rgb((1.0, 1.0, 1.0), 0.85)
        self.assertEqual(expected_rgb, (237, 237, 237))
        self.assertEqual(sheets.passive_lens_solids.get(draw_id), expected_rgb)
        self.assertNotIn(draw_id, sheets.passive_lens_cells)
        self.assertFalse(sheets.lamp_images)
        tech, _, _ = materials._mesh_role(
            "PrimaryLights", "glasslhl", model.meshes[0], mat, [1], False, set(), sheets, model=model
        )
        self.assertEqual(tech, "detail_glass_fh4")

    def test_straddling_knockout_bakes_lerp_o1_rgb_and_cov_alpha(self):
        # Left half cov=0 (invisible: o1=(1,1,1), a=0), right half cov=1 (o1=(1-op)*tint, a=255).
        cov = np.zeros((16, 16, 4), dtype=np.uint8)
        cov[:, 8:, 0] = 255
        tint = (1.0, 0.0129830325, 0.0030352699, 1.0)
        op = 0.15
        mat = _knockout_mat("gls_ML_CH1_Circular_001", tint=tint, opacity=op)
        model = _quad_model([mat], [("glassltl_a", 0, (0.05, 0.05, 0.95, 0.95))])
        sheets = _sheets_for({"cov.swatchbin": _dds_rgba8(cov, 28)})
        sheets.plan([("SecondaryLights", model, 2)], {})

        draw_id = (id(model), id(model.meshes[0]))
        self.assertIn(draw_id, sheets.passive_lens_cells)
        self.assertNotIn(draw_id, sheets.passive_lens_solids)
        win, pos, _ = sheets.passive_lens_cells[draw_id]
        im = np.asarray(sheets.lamp_images[pos])
        px_zero = int(np.floor(win.pixels(np.array([[0.2, 0.5]]))[0, 0]))
        px_one = int(np.floor(win.pixels(np.array([[0.8, 0.5]]))[0, 0]))
        py_mid = int(np.floor(win.pixels(np.array([[0.5, 0.5]]))[0, 1]))
        # cov == 0 -> RGB (255, 255, 255), alpha 0.
        self.assertEqual(tuple(im[py_mid, px_zero].tolist()), (255, 255, 255, 0))
        # cov == 1 -> RGB srgb((1-op)*tint), alpha 255.
        want_rgb = materials.srgb_tint_rgb(tint[:3], 1.0 - op)
        self.assertEqual(tuple(im[py_mid, px_one].tolist()), (*want_rgb, 255))
        tech, _, _ = materials._mesh_role(
            "SecondaryLights", "glassltl", model.meshes[0], mat, [1], False, set(), sheets, model=model
        )
        self.assertEqual(tech, "detail_glass_fh4")
        # Never registers as an opaque backing or emission override.
        self.assertFalse(sheets.backings)
        self.assertFalse(sheets.emissions)

    def test_high_repeat_overflow_falls_back_to_1x1_linear_mip_knockout_cell(self):
        # MER_E63SAMG_18 pattern: 500x repeats exceed cell width -> 1x1 mip (o1_mean, cov_mean).
        cov = np.zeros((16, 16, 4), dtype=np.uint8)
        cov[:, 8:, 0] = 255  # mean_cov = 0.5
        mat = _knockout_mat("gls_ML_CH1_Custom", tint=(1.0, 1.0, 1.0, 1.0), opacity=0.1)
        model = _quad_model([mat], [("glassltl_a", 0, (-250.0, 0.0, 250.0, 1.0))])
        sheets = _sheets_for({"cov.swatchbin": _dds_rgba8(cov, 28)})
        # Pack with small cell capacity so even 1 px/repeat overflows (simulating 85-cell Lights sheet).
        with mock.patch.dict(materials.ART, {"gayge_001": (materials.ART["gayge_001"][0], 0, 0, 128, 128)}):
            sheets.plan([("SecondaryLights", model, 2)], {})
        draw_id = (id(model), id(model.meshes[0]))
        self.assertIn(draw_id, sheets.passive_lens_cells)
        win, pos, _ = sheets.passive_lens_cells[draw_id]
        self.assertIsNone(win)
        px = tuple(np.asarray(sheets.lamp_images[pos])[0, 0].tolist())
        # o1 = 1 + 0.5 * (0.9 - 1) = 0.95 -> sRGB 249; alpha = round(0.5 * 255) = 128.
        self.assertEqual(px, (*materials.srgb_tint_rgb((0.95, 0.95, 0.95)), 128))
        # Verify single-point-UV 1x1 fallback (fm.resolve -> kind="swatch", colour=None,
        # BEFORE fm.sample_colours runs) routes alpha < 255 into knockout_lenses (w = -1)
        # and keeps alpha == 255 on regular optics_mul_map (FORZA_LensReflect).
        raw = np.full((16, 16, 4), 255, dtype=np.uint8)
        raw[0, 0] = list(px)  # (249, 249, 249, 128): 1x1 mip knockout cell (alpha < 255)
        raw[0, 1] = [237, 237, 237, 255]  # constant-solid swatch (alpha == 255)
        uv_ko = (0.5 / 16.0, 0.5 / 16.0)
        uv_ok = (1.5 / 16.0, 0.5 / 16.0)
        verts = [
            carbin.Vertex((0, 0, 0), uv_ko, (0, 0), (0, 1, 0)),
            carbin.Vertex((1, 0, 0), uv_ko, (0, 0), (0, 1, 0)),
            carbin.Vertex((0, 1, 0), uv_ko, (0, 0), (0, 1, 0)),
            carbin.Vertex((0, 0, 0), uv_ok, (0, 0), (0, 1, 0)),
            carbin.Vertex((1, 0, 0), uv_ok, (0, 0), (0, 1, 0)),
            carbin.Vertex((0, 1, 0), uv_ok, (0, 0), (0, 1, 0)),
        ]
        sub_ko = carbin.SubSection("detail_glass_fh4", 1, 4, (0, 1, 0, 1) * 2, [0, 1, 2])
        sub_ok = carbin.SubSection("detail_glass_fh4", 1, 4, (0, 1, 0, 1) * 2, [3, 4, 5])
        sec = carbin.Section("glassLTL", (0, 0, 0), (0, 0, 0), (0, 0, 0), verts, [])
        sec.subsections = [sub_ko, sub_ok]
        m_ko = fm.resolve(sec, sub_ko)
        m_ok = fm.resolve(sec, sub_ok)
        self.assertEqual(m_ko.kind, "swatch")
        self.assertIsNone(m_ko.colour)
        self.assertEqual(m_ok.kind, "swatch")
        self.assertIsNone(m_ok.colour)

        atlases = Obj(
            get=lambda fam: (16, 16, raw.tobytes()) if fam == fm.LIGHTS_FH4 else (_ for _ in ()).throw(KeyError(fam))
        )
        tex = dm.Texturing(car_dir=fm.Path("."))
        tex.atlases = atlases
        tex.resolved[(id(sec), id(sub_ko))] = m_ko
        tex.resolved[(id(sec), id(sub_ok))] = m_ok
        with (
            mock.patch.object(ls, "parse_lamp_settings", return_value={}),
            mock.patch.object(fm, "decoded_atlas", return_value=raw.tobytes()),
            mock.patch.object(fm, "scene_sheets", return_value=None),
        ):
            tex._collect_native_optics([sec])

        self.assertIn(id(sub_ko), tex.knockout_lenses)
        self.assertIn(id(sub_ko), tex.emitting_lenses)
        self.assertNotIn(id(sub_ko), tex.optics_mul_map)
        self.assertIn(id(sub_ok), tex.optics_mul_map)
        self.assertNotIn(id(sub_ok), tex.knockout_lenses)

        with mock.patch.object(ls, "parse_lamp_settings", return_value={}):
            b_specs, _, b_map, _, _ = tex.plan_backing_specs([sec], lamps=None)
        self.assertEqual(len(b_specs), 1)
        self.assertEqual(b_specs[0], ls.knockout_lens_spec())
        self.assertEqual(b_specs[0].inv_slot_scale, -1.0)
        self.assertEqual(b_map[id(sub_ko)], 0)
        self.assertNotIn(id(sub_ok), b_map)

    def test_updated_shader_samples_srgb_opacity_map_when_enabled(self):
        # WM_LykanHyperSport_16 pattern: gls_ch1norm_alphaknockout_updated with 699291321=True
        # and DXGI 99 / 29 (sRGB) opacity map T6[18] (10058461).
        cov = np.zeros((16, 16, 4), dtype=np.uint8)
        cov[:, 4:, 0] = 255
        op_rgba = np.zeros((16, 16, 4), dtype=np.uint8)
        op_rgba[:, :8, 0] = 0  # op = 0.0 -> trans = 1.0
        op_rgba[:, 8:, 0] = 186  # DXGI 29 sRGB decode -> linear(186/255) ~= 0.491
        mat = _knockout_mat(
            "gls_ML_CH1_Circular_001",
            shader=materials.ALPHA_KNOCKOUT_UPDATED,
            tint=(1.0, 1.0, 1.0, 1.0),
            opacity=0.3152,  # ignored when op_map_enabled=True
            op_map_enabled=True,
            op_path="op.swatchbin",
            op_tiling=(1.0, 1.0),
        )
        model = _quad_model([mat], [("headlightl_a", 0, (0.05, 0.05, 0.95, 0.95))])
        sheets = _sheets_for(
            {
                "cov.swatchbin": _dds_rgba8(cov, 28),
                "op.swatchbin": _dds_rgba8(op_rgba, 29),
            }
        )
        sheets.plan([("PrimaryLights", model, 2)], {})

        draw_id = (id(model), id(model.meshes[0]))
        self.assertIn(draw_id, sheets.passive_lens_cells)
        win, pos, _ = sheets.passive_lens_cells[draw_id]
        im = np.asarray(sheets.lamp_images[pos])
        py = int(np.floor(win.pixels(np.array([[0.5, 0.5]]))[0, 1]))
        px_hole = int(np.floor(win.pixels(np.array([[0.12, 0.5]]))[0, 0]))
        px_clear = int(np.floor(win.pixels(np.array([[0.37, 0.5]]))[0, 0]))
        px_frost = int(np.floor(win.pixels(np.array([[0.75, 0.5]]))[0, 0]))
        # Hole (cov=0): RGB=255, alpha=0.
        self.assertEqual(tuple(im[py, px_hole].tolist()), (255, 255, 255, 0))
        # Clear (cov=1, op=0): RGB=255, alpha=255.
        self.assertEqual(tuple(im[py, px_clear].tolist()), (255, 255, 255, 255))
        # Frosted (cov=1, op=srgb_to_linear(186/255)): RGB=srgb(1 - op_lin), alpha=255.
        op_lin = paint.srgb_to_linear(186 / 255.0)
        want = materials.srgb_tint_rgb((1.0, 1.0, 1.0), 1.0 - op_lin)
        self.assertEqual(tuple(im[py, px_frost].tolist()), (*want, 255))

    def test_optics_routes_knockout_alpha_cell_to_emissive_refl_with_neg_inv_scale(self):
        # Verify dsf_materials/optics.py + emission.py route textured detail_glass_fh4 with
        # alpha < 255 to knockout_lens_spec() (inv_slot_scale=-1.0), while opaque alpha==255
        # detail_glass_fh4 stays on regular FORZA_LensReflect (optics_mul_map).
        raw = np.full((16, 16, 4), 255, dtype=np.uint8)
        raw[0:8, 0:8, 3] = 0  # Left-top cell has cov == 0 (alpha-knockout).
        raw[0:8, 8:16, :] = [255, 30, 10, 255]  # Right-top cell is opaque passive glass.
        atlases = Obj(
            get=lambda fam: (16, 16, raw.tobytes()) if fam == fm.LIGHTS_FH4 else (_ for _ in ()).throw(KeyError(fam))
        )

        sub_ko = carbin.SubSection("detail_glass_fh4", 1, 4, (0, 1, 0, 1) * 2, [0, 1, 2])
        sub_std = carbin.SubSection("detail_glass_fh4", 1, 4, (0, 1, 0, 1) * 2, [0, 1, 2])
        sec = carbin.Section("headlightL", (0, 0, 0), (0, 0, 0), (0, 0, 0), [], [])
        sec.subsections = [sub_ko, sub_std]

        tex = dm.Texturing(car_dir=fm.Path(".") if hasattr(fm, "Path") else None)
        tex.atlases = atlases
        tex.resolved[(id(sec), id(sub_ko))] = fm.SubMaterial(
            "detail_glass_fh4", fm.TEXTURED, fm.LIGHTS, "textured", (0, 1, 0, 1), (0.05, 0.05, 0.45, 0.45)
        )
        tex.resolved[(id(sec), id(sub_std))] = fm.SubMaterial(
            "detail_glass_fh4", fm.TEXTURED, fm.LIGHTS, "textured", (0, 1, 0, 1), (0.55, 0.05, 0.95, 0.45)
        )
        with (
            mock.patch.object(ls, "parse_lamp_settings", return_value={}),
            mock.patch.object(fm, "decoded_atlas", return_value=raw.tobytes()),
            mock.patch.object(fm, "scene_sheets", return_value=None),
        ):
            tex._collect_native_optics([sec])

        self.assertIn(id(sub_ko), tex.knockout_lenses)
        self.assertIn(id(sub_ko), tex.emitting_lenses)
        self.assertNotIn(id(sub_ko), tex.optics_mul_map)
        self.assertIn(id(sub_std), tex.optics_mul_map)
        self.assertNotIn(id(sub_std), tex.knockout_lenses)

        with mock.patch.object(ls, "parse_lamp_settings", return_value={}):
            b_specs, _, b_map, _, _ = tex.plan_backing_specs([sec], lamps=None)
        self.assertEqual(len(b_specs), 1)
        self.assertEqual(b_specs[0], ls.knockout_lens_spec())
        self.assertEqual(b_specs[0].inv_slot_scale, -1.0)
        self.assertTrue(b_specs[0].emitting_lens)
        self.assertEqual(b_map[id(sub_ko)], 0)

    def test_shared_material_id_between_ps_and_non_ps_does_not_hijack_non_ps(self):
        cov = np.zeros((16, 16, 4), dtype=np.uint8)
        cov[:, 8:, 0] = 255
        shared_mat = _knockout_mat("gls_clear_custom_line", opacity=0.3152)
        m_ps = _quad_model([shared_mat], [("glasslhl_a", 0, (0.05, 0.05, 0.95, 0.95))])
        m_win = _quad_model([shared_mat], [("glassf_a", 0, (0.05, 0.05, 0.95, 0.95))])
        sheets = _sheets_for({"cov.swatchbin": _dds_rgba8(cov, 28)})
        sheets.plan([("PrimaryLights", m_ps, 2), ("Windows", m_win, 2)], {})

        t_ps, _, _ = materials._mesh_role(
            "PrimaryLights", "glasslhl", m_ps.meshes[0], shared_mat, [1], False, set(), sheets, model=m_ps
        )
        t_win, _, _ = materials._mesh_role(
            "Windows", "glassf", m_win.meshes[0], shared_mat, [1], False, set(), sheets, model=m_win
        )
        self.assertEqual(t_ps, "detail_glass_fh4")
        self.assertEqual(t_win, "dsf_trim_art")
        self.assertNotIn((id(m_win), id(m_win.meshes[0])), sheets.passive_lens_cells)


class B4FailClosedNegativeTests(unittest.TestCase):
    def test_missing_or_corrupt_or_signed_float_cov_texture_fails_closed(self):
        # Baseline valid draw succeeds first (proves each mutation actually trips its intended guard).
        good_cov = _dds_rgba8(np.full((8, 8, 4), [128, 0, 0, 255], dtype=np.uint8), 28)
        mat = _knockout_mat()
        model = _quad_model([mat], [("glasslhl_a", 0, (0.1, 0.1, 0.9, 0.9))])
        ok_sheets = _sheets_for({"cov.swatchbin": good_cov})
        ok_sheets.plan([("PrimaryLights", model, 2)], {})
        self.assertTrue(ok_sheets.has_passive_lens(model, model.meshes[0]))

        for label, payload in (
            ("missing", {}),
            ("truncated", {"cov.swatchbin": good_cov[:-1]}),
            ("signed_bc4_snorm", {"cov.swatchbin": _dds_bc4(128, 8, 8, fmt=81)}),
            ("float_bc6h", {"cov.swatchbin": _dds_bc4(128, 8, 8, fmt=95)}),
        ):
            with self.subTest(case=label):
                sheets = _sheets_for(payload)
                sheets.plan([("PrimaryLights", model, 2)], {})
                self.assertFalse(sheets.has_passive_lens(model, model.meshes[0]))
                tech, _, _ = materials._mesh_role(
                    "PrimaryLights", "glasslhl", model.meshes[0], mat, [1], False, set(), sheets, model=model
                )
                self.assertEqual(tech, "dsf_trim_art")

    def test_invalid_scalar_parameters_and_forbidden_controllers_fail_closed(self):
        good_cov = _dds_rgba8(np.full((8, 8, 4), [128, 0, 0, 255], dtype=np.uint8), 28)
        bad_mats = {
            "nan_opacity": _knockout_mat(opacity=float("nan")),
            "neg_opacity": _knockout_mat(opacity=-0.1),
            "gt1_opacity": _knockout_mat(opacity=1.1),
            "bool_opacity": _knockout_mat(opacity=True),
            "nan_tint": _knockout_mat(tint=(float("nan"), 1.0, 1.0, 1.0)),
            "neg_tint": _knockout_mat(tint=(-0.1, 1.0, 1.0, 1.0)),
            "bool_tiling": _knockout_mat(cov_tiling=(True, 1.0)),
            "nan_tiling": _knockout_mat(cov_tiling=(float("inf"), 1.0)),
            "forbidden_emissive_offset": _knockout_mat(extra_fields={fh4_lamps.EMISSIVE_OFFSET: Obj(type=4, value=72)}),
            "forbidden_light_offset": _knockout_mat(extra_fields={fh4_lamps.LIGHT_OFFSET: Obj(type=4, value=13)}),
            "updated_nonbool_op_en": _knockout_mat(shader=materials.ALPHA_KNOCKOUT_UPDATED, op_map_enabled=1),
            "updated_missing_op_map": _knockout_mat(
                shader=materials.ALPHA_KNOCKOUT_UPDATED, op_map_enabled=True, op_path=None
            ),
        }
        for label, mat in bad_mats.items():
            with self.subTest(case=label):
                model = _quad_model([mat], [("glasslhl_a", 0, (0.1, 0.1, 0.9, 0.9))])
                sheets = _sheets_for({"cov.swatchbin": good_cov})
                sheets.plan([("PrimaryLights", model, 2)], {})
                self.assertFalse(sheets.has_passive_lens(model, model.meshes[0]))
                tech, _, _ = materials._mesh_role(
                    "PrimaryLights", "glasslhl", model.meshes[0], mat, [1], False, set(), sheets, model=model
                )
                self.assertEqual(tech, "dsf_trim_art")

    def test_solid_cov_with_opacity_one_fails_closed(self):
        # Solid sheet (cov=1 everywhere) with op=1.0 has zero transmission -> must stay opaque trim.
        mat = _knockout_mat(opacity=1.0)
        model = _quad_model([mat], [("glasslhl_a", 0, (0.1, 0.1, 0.9, 0.9))])
        sheets = _sheets_for({"cov.swatchbin": _dds_bc4(255, 8, 8)})
        sheets.plan([("PrimaryLights", model, 2)], {})
        self.assertFalse(sheets.has_passive_lens(model, model.meshes[0]))
        tech, _, _ = materials._mesh_role(
            "PrimaryLights", "glasslhl", model.meshes[0], mat, [1], False, set(), sheets, model=model
        )
        self.assertEqual(tech, "dsf_trim_art")

    def test_non_ps_damage_gls_clear_and_non_3c_pass_excluded(self):
        cov = np.zeros((16, 16, 4), dtype=np.uint8)
        cov[:, 8:, 0] = 255
        dds_bytes = _dds_rgba8(cov, 28)

        # Non-PS assemblies (Windows, Doors, BumperR, Trunk, Platform) never enter B4.
        mat = _knockout_mat()
        for kind, part in (
            ("Windows", "glassf"),
            ("Doors", "doorl"),
            ("BumperR", "glassbumperr"),
            ("Trunk", "trunk"),
            ("Platform", "body"),
        ):
            with self.subTest(kind=kind):
                model = _quad_model([mat], [(f"{part}_a", 0, (0.1, 0.1, 0.9, 0.9))])
                sheets = _sheets_for({"cov.swatchbin": dds_bytes})
                sheets.plan([(kind, model, 2)], {})
                self.assertFalse(sheets.has_passive_lens(model, model.meshes[0]))

        # damage* part inside PrimaryLights stays excluded.
        m_dmg = _quad_model([mat], [("damage_headlightl_a", 0, (0.1, 0.1, 0.9, 0.9))])
        sh_dmg = _sheets_for({"cov.swatchbin": dds_bytes})
        sh_dmg.plan([("PrimaryLights", m_dmg, 2)], {})
        self.assertFalse(sh_dmg.has_passive_lens(m_dmg, m_dmg.meshes[0]))

        # gls_clear slot (FER_599XXEvolution_12) keeps omitted None role.
        mat_clear = _knockout_mat("gls_clear")
        m_clear = _quad_model([mat_clear], [("headlightl_a", 0, (0.1, 0.1, 0.9, 0.9))])
        sh_clear = _sheets_for({"cov.swatchbin": dds_bytes})
        sh_clear.plan([("PrimaryLights", m_clear, 2)], {})
        tech, _, _ = materials._mesh_role(
            "PrimaryLights", "headlightl", m_clear.meshes[0], mat_clear, [1], False, set(), sh_clear, model=m_clear
        )
        self.assertIsNone(tech)

        # Render pass != 0x3C stays excluded.
        m_pass = _quad_model([mat], [("glasslhl_a", 0, (0.1, 0.1, 0.9, 0.9), 0x11)])
        sh_pass = _sheets_for({"cov.swatchbin": dds_bytes})
        sh_pass.plan([("PrimaryLights", m_pass, 2)], {})
        self.assertFalse(sh_pass.has_passive_lens(m_pass, m_pass.meshes[0]))

    def test_missing_uvs_and_mock_sheets_fail_closed(self):
        cov = np.zeros((16, 16, 4), dtype=np.uint8)
        cov[:, 8:, 0] = 255
        mat = _knockout_mat()
        model = _quad_model([mat], [("glasslhl_a", 0, (0.1, 0.1, 0.9, 0.9))])
        model.uvs = []  # Missing UV0 channel -> _draw_hit_mask returns None -> fail closed.
        sheets = _sheets_for({"cov.swatchbin": _dds_rgba8(cov, 28)})
        sheets.plan([("PrimaryLights", model, 2)], {})
        self.assertFalse(sheets.has_passive_lens(model, model.meshes[0]))

        # Mock() sheets compatibility: passive_lamp_lens returns False when has_passive_lens is False.
        m_sheets = mock.Mock()
        m_sheets.has_passive_lens.return_value = False
        self.assertFalse(
            materials.passive_lamp_lens(
                "PrimaryLights", "glasslhl", mat, sheets=m_sheets, source=(model, model.meshes[0])
            )
        )
        # _has_knockout_alpha fails closed cleanly on Mock() atlases.
        tex = dm.Texturing(car_dir=fm.Path("."))
        tex.atlases = mock.Mock()
        tex.atlases.get.side_effect = KeyError("missing")
        m_sub = fm.SubMaterial(
            "detail_glass_fh4", fm.TEXTURED, fm.LIGHTS, "textured", (0, 1, 0, 1), (0.1, 0.1, 0.5, 0.5)
        )
        self.assertFalse(tex._has_knockout_alpha(m_sub))

    def test_car_render_zero_cov_is_100_percent_invisible_in_mul_and_refl(self):
        # 2x1 texture: pixel 0 has cov=0 (RGB=255, A=0), pixel 1 has cov=1 (RGB=(237,237,237), A=255).
        tex = np.array([[[255, 255, 255, 0], [237, 237, 237, 255]]], dtype=np.uint8)
        m_mul = cr.Material("optics_mul", tex, np.ones(3, np.float32), optics=cr.Optics("mul"))
        m_refl = cr.Material(
            "optics_refl",
            tex,
            np.ones(3, np.float32),
            optics=cr.Optics("refl", inv_slot_scale=-1.0, glow_color=(0.0, 0.0, 0.0)),
        )
        uv = np.array([[0.25, 0.5], [0.75, 0.5]], dtype=np.float32)
        flt = cr._shade_optics_mul(m_mul, uv)
        np.testing.assert_allclose(flt[0], [1.0, 1.0, 1.0], atol=1e-5)
        self.assertTrue(np.all(flt[1] < 0.9))

        n = np.array([[0.0, 1.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32)
        ray = np.array([[0.0, -1.0, 0.0], [0.0, -1.0, 0.0]], dtype=np.float32)
        refl = cr._shade_optics_refl(
            m_refl,
            n,
            ray,
            np.ones(2, np.float32),
            cr.DAY_LIT,
            uv=uv,
            lamp=np.array([0, 0], dtype=np.int32),
            lamp_rgb=np.array([[10.0, 10.0, 10.0]], dtype=np.float32),
        )
        # cov == 0 produces exact zero reflection and zero glow even with a bright lamp behind it.
        np.testing.assert_array_equal(refl[0], [0.0, 0.0, 0.0])
        # cov == 1 preserves full glass clearcoat reflection (nonzero under DAY_LIT) with zero glow.
        self.assertTrue(np.all(refl[1] > 0.0))


if __name__ == "__main__":
    unittest.main()
