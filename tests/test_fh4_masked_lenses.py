"""Tests for #1243 Bucket 4 PR 1: masked passive ILLUMINATING_GLASS, B5 blackGlass, B6 BumperF/R covers."""

from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace as Obj

import numpy as np

from dsfforza.convert import fh4, fh4_lamps, paint
from dsfforza.convert.fh4 import materials
from dsfforza.convert.fh4 import mesh as fh4_mesh
from dsfforza.convert.fh4 import sheets as fh4_sheets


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
    """Build a uniform DX10 BC4_UNORM (80) DDS where every texel decodes to blocks_byte."""
    hdr = bytearray(148)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)  # dwSize
    struct.pack_into("<I", hdr, 8, 0x1007)  # CAPS | HEIGHT | WIDTH | PIXELFORMAT
    struct.pack_into("<II", hdr, 12, h, w)
    struct.pack_into("<I", hdr, 76, 32)  # ddspf.dwSize
    struct.pack_into("<I", hdr, 80, 4)  # DDPF_FOURCC
    hdr[84:88] = b"DX10"
    struct.pack_into("<I", hdr, 108, 0x1000)  # DDSCAPS_TEXTURE
    struct.pack_into("<IIIII", hdr, 128, fmt, 3, 0, 1, 0)  # dxgiFormat, 2D, misc, arraySize=1
    # BC4 block: ep0=blocks_byte, ep1=blocks_byte, all 16 3-bit indices = 0 -> ep0 everywhere.
    block = bytes([blocks_byte, blocks_byte, 0, 0, 0, 0, 0, 0])
    return bytes(hdr) + block * (((w + 3) // 4) * ((h + 3) // 4))


def _dds_bc7_stub_header(w: int, h: int, fmt: int) -> bytes:
    """Header-only 132-byte stub (matches existing constant_transmission unit tests)."""
    buf = bytearray(132)
    buf[84:88] = b"DX10"
    struct.pack_into("<II", buf, 12, h, w)
    struct.pack_into("<I", buf, 128, fmt)
    return bytes(buf)


def _illuminating_mat(
    name: str = "gls_red",
    *,
    shader: str = "glm_ch1_illuminatingglass_ch1mask",
    tint=(1.0, 0.012983032502233982, 0.0030352699104696512, 1.0),
    mask_path: str = "mask.swatchbin",
    lmin: float = 0.5,
    tiling=(1.0, 1.0),
    offset: int = 70,
    opacity: float = 0.02,
    mask_enabled: bool = True,
):
    fields = {
        materials.GLASS_TINT: Obj(value=tint),
        materials.GLASS_OPACITY: Obj(value=opacity),
        fh4_lamps.EMISSIVE_ENABLED: Obj(value=True),
        fh4_lamps.EMISSIVE_OFFSET: Obj(type=4, value=offset),
        fh4_lamps.GLASS_EMISSION_RGB_MAP: Obj(value=False),
        fh4_lamps.GLASS_EMISSION_COLOUR: Obj(value=(1.0, 0.5, 0.0, 1.0)),
        materials.LENS_MASK_ENABLED: Obj(value=mask_enabled),
        materials.LENS_MASK: Obj(path=mask_path),
        materials.LENS_MIN: Obj(value=lmin),
        materials.LENS_TILING: Obj(value=tiling),
    }
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


def _quad_model(
    mats,
    mesh_specs,
    *,
    draw_groups: int = materials.EXTERIOR,
):
    """Build a lightweight Modelbin-like object with real decoded UVs and uv_transforms.

    mesh_specs: list of (name, mat_id, uv_rect=(u0, v0, u1, v1), render_pass=0x3C)
    where uv_rect is in unflipped shader coordinates (v=0 top, v=1 bottom).
    """
    all_uvs = []
    meshes = []
    faces_by_mesh = {}
    pts_by_mesh = {}
    starts_by_mesh = {}
    for spec in mesh_specs:
        m_name, mat_id, (u0, v0, u1, v1) = spec[:3]
        rp = spec[3] if len(spec) > 3 else 0x3C
        start = len(all_uvs)
        # Importer stores (u, 1 - v).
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


class MaskLinearisationAndFormats(unittest.TestCase):
    def test_dxgi_srgb_vs_linear_red_decode(self):
        rgba = np.zeros((4, 4, 4), dtype=np.uint8)
        rgba[:, :, 0] = 128
        rgba[:, :, 1] = 255  # Green must be ignored; shader samples T.r only.
        rgba[:, :, 3] = 255

        lin_28 = fh4_sheets._decode_lens_mask_bytes(_dds_rgba8(rgba, 28))
        lin_29 = fh4_sheets._decode_lens_mask_bytes(_dds_rgba8(rgba, 29))
        lin_80 = fh4_sheets._decode_lens_mask_bytes(_dds_bc4(128, 4, 4, fmt=80))

        self.assertIsNotNone(lin_28)
        self.assertIsNotNone(lin_29)
        self.assertIsNotNone(lin_80)
        np.testing.assert_allclose(lin_28, 128 / 255.0, atol=1e-6)
        np.testing.assert_allclose(lin_80, 128 / 255.0, atol=1e-6)
        np.testing.assert_allclose(lin_29, paint.srgb_to_linear(128 / 255.0), atol=1e-6)
        self.assertLess(float(lin_29.mean()), float(lin_28.mean()))

    def test_rejects_float_signed_and_corrupt_dds(self):
        rgba = np.full((4, 4, 4), 200, dtype=np.uint8)
        # Float BC6H_UF16 (95), signed BC4_SNORM (81), truncated, wrong magic.
        self.assertIsNone(fh4_sheets._decode_lens_mask_bytes(_dds_bc4(200, 4, 4, fmt=95)))
        self.assertIsNone(fh4_sheets._decode_lens_mask_bytes(_dds_bc4(200, 4, 4, fmt=81)))
        self.assertIsNone(fh4_sheets._decode_lens_mask_bytes(_dds_rgba8(rgba, 29)[:-1]))
        self.assertIsNone(fh4_sheets._decode_lens_mask_bytes(b"NOPE" + _dds_rgba8(rgba, 29)[4:]))
        self.assertIsNone(fh4_sheets._decode_lens_mask_bytes(None))
        self.assertIsNone(fh4_sheets._decode_lens_mask_bytes(b""))

    def test_non_bc4_unorm_with_lmin_1_is_constant_transmission(self):
        for fmt in (28, 29, 80, 98, 99):
            with self.subTest(fmt=fmt):
                mat = _illuminating_mat(lmin=1.0)
                sheets = _sheets_for({"mask.swatchbin": _dds_bc7_stub_header(32, 32, fmt)})
                self.assertTrue(materials.constant_transmission(mat.params.parameters, sheets))
                self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat, sheets=sheets), "detail_glass_fh4")
        # Float BC6H_UF16 (95) can exceed 1.0 -> must stay rejected.
        mat = _illuminating_mat(lmin=1.0)
        sheets = _sheets_for({"mask.swatchbin": _dds_bc7_stub_header(32, 32, 95)})
        self.assertFalse(materials.constant_transmission(mat.params.parameters, sheets))
        self.assertEqual(fh4.role("SecondaryLights", "glassrtl", mat, sheets=sheets), "dsf_trim_art")


class B1aConstantMaskedLenses(unittest.TestCase):
    def test_tiling_zero_samples_wrapped_corner_to_solid_swatch(self):
        # 4x4 RGBA8_SRGB where the 4 wrapped corners average to linear(128/255) and interior is 0.
        rgba = np.zeros((4, 4, 4), dtype=np.uint8)
        for y in (0, 3):
            for x in (0, 3):
                rgba[y, x, 0] = 180
        mat = _illuminating_mat(tint=(1.0, 1.0, 1.0, 1.0), lmin=0.0, tiling=(0.0, 0.0))
        model = _quad_model([mat], [("glasslhl_a", 0, (0.0, 0.0, 1.0, 1.0))])
        sheets = _sheets_for({"mask.swatchbin": _dds_rgba8(rgba, 29)})
        sheets.plan([("PrimaryLights", model, 2)], {})

        draw_id = (id(model), id(model.meshes[0]))
        self.assertIn(draw_id, sheets.passive_lens_solids)
        self.assertNotIn(draw_id, sheets.passive_lens_cells)
        self.assertFalse(sheets.lamp_images)
        self.assertEqual(sheets.passive_lens_solids[draw_id], (180, 180, 180))
        tech, _, _ = materials._mesh_role(
            "PrimaryLights", "glasslhl", model.meshes[0], mat, [1], False, set(), sheets, model=model
        )
        self.assertEqual(tech, "detail_glass_fh4")

    def test_uniform_triangle_region_routes_to_solid_while_interior_frit_routes_to_lamps(self):
        # 16x16 linear RGBA8: left half is uniform 200, right half has a dark frit (0) inside.
        rgba = np.full((16, 16, 4), 200, dtype=np.uint8)
        rgba[6:10, 10:14, 0] = 0
        # Two meshes sharing the EXACT same material object: mesh 0 samples only the uniform left
        # half (B1a solid), mesh 1 spans the right half with the interior frit (B1b+c Lights cell).
        mat = _illuminating_mat(tint=(1.0, 1.0, 1.0, 1.0), lmin=0.0, tiling=(1.0, 1.0))
        model = _quad_model(
            [mat],
            [
                ("glassltl_a", 0, (0.1, 0.1, 0.35, 0.9)),
                ("glassrtl_a", 0, (0.5, 0.05, 0.95, 0.95)),
            ],
        )
        sheets = _sheets_for({"mask.swatchbin": _dds_rgba8(rgba, 28)})
        sheets.plan([("SecondaryLights", model, 2)], {})

        id_const = (id(model), id(model.meshes[0]))
        id_var = (id(model), id(model.meshes[1]))
        self.assertIn(id_const, sheets.passive_lens_solids)
        self.assertNotIn(id_const, sheets.passive_lens_cells)
        self.assertIn(id_var, sheets.passive_lens_cells)
        self.assertNotIn(id_var, sheets.passive_lens_solids)
        # Verify mesh_data produces solid UV for mesh 0 and Lights-cell UV for mesh 1 without splitting.
        _, verts_c, idx_c, _ = fh4_mesh.mesh_data(model, model.meshes[0], mat, "glassltl", 0, sheets, lamp_lens=True)
        _, verts_v, idx_v, _ = fh4_mesh.mesh_data(model, model.meshes[1], mat, "glassrtl", 0, sheets, lamp_lens=True)
        self.assertEqual(len(idx_c), 6)
        self.assertEqual(len(idx_v), 6)
        # Mesh 0 lands in solid strip (v >= 56/64); mesh 1 lands in Lights top rect (v < 0.5).
        self.assertGreaterEqual(verts_c[0].uv0[1], 56 / 64)
        self.assertLess(verts_v[0].uv0[1], 0.5)


class B1bcVaryingAndCollisionGuards(unittest.TestCase):
    def test_shared_key_outlier_does_not_veto_or_downscale_inset_draws(self):
        # Carrera GT pattern: inset gls_red and wide-repeat gls_ridgesch1_003 share the same mask.
        rgba = np.zeros((128, 128, 4), dtype=np.uint8)
        rgba[:, :64, 0] = 64
        rgba[:, 64:, 0] = 255
        mat_red = _illuminating_mat("gls_red", tint=(1.0, 0.013, 0.003, 1.0), lmin=0.5)
        mat_ridge = _illuminating_mat("gls_ridgesch1_003", tint=(1.0, 0.013, 0.003, 1.0), lmin=0.5)
        model = _quad_model(
            [mat_red, mat_ridge],
            [
                ("glassltl_a", 0, (0.05, 0.05, 0.95, 0.95)),
                ("glassrtl_a", 1, (-10.0, 0.05, 11.0, 0.95)),
            ],
        )
        sheets = _sheets_for({"mask.swatchbin": _dds_rgba8(rgba, 28)})
        sheets.plan([("SecondaryLights", model, 2)], {})

        id_red = (id(model), id(model.meshes[0]))
        id_ridge = (id(model), id(model.meshes[1]))
        self.assertIn(id_red, sheets.passive_lens_cells)
        self.assertIn(id_ridge, sheets.passive_lens_cells)
        win_red, pos_red, _ = sheets.passive_lens_cells[id_red]
        win_ridge, pos_ridge, _ = sheets.passive_lens_cells[id_ridge]
        # Distinct cells; inset gls_red keeps full 128x128 native resolution while outlier downscales.
        self.assertNotEqual(pos_red, pos_ridge)
        self.assertEqual(tuple(win_red.source_size), (128.0, 128.0))
        self.assertLess(win_ridge.source_size[0], 128.0)
        # Neither passive lens registers as an opaque backing.
        self.assertFalse(sheets.backings)

    def test_periodic_linear_wrap_baking_without_clamping(self):
        # 8x8 mask with a bright stripe at x=0 and black at x=4..7; draw spans u in [-0.25, 1.25].
        rgba = np.zeros((8, 8, 4), dtype=np.uint8)
        rgba[:, 0:4, 0] = 255
        mat = _illuminating_mat("gls_frit", tint=(1.0, 1.0, 1.0, 1.0), lmin=0.0, tiling=(1.0, 1.0))
        model = _quad_model([mat], [("glasslhl_a", 0, (-0.25, 0.0, 1.25, 1.0))])
        sheets = _sheets_for({"mask.swatchbin": _dds_rgba8(rgba, 28)})
        sheets.plan([("PrimaryLights", model, 2)], {})

        draw_id = (id(model), id(model.meshes[0]))
        self.assertIn(draw_id, sheets.passive_lens_cells)
        win, pos, _ = sheets.passive_lens_cells[draw_id]
        im = np.asarray(sheets.lamp_images[pos])
        # Sample u=-0.25 (wraps to u=+0.75 -> black) and u=+1.125 (wraps to u=+0.125 -> white).
        px_neg = int(np.floor(win.pixels(np.array([[-0.25, 0.5]]))[0, 0]))
        px_pos = int(np.floor(win.pixels(np.array([[1.125, 0.5]]))[0, 0]))
        py_mid = int(np.floor(win.pixels(np.array([[0.5, 0.5]]))[0, 1]))
        self.assertEqual(int(im[py_mid, px_neg, 0]), 0)
        self.assertEqual(int(im[py_mid, px_pos, 0]), 255)
        self.assertEqual(int(im[py_mid, px_pos, 3]), 255)

    def test_gls_clear_cover_and_dark_frit_promote_while_controls_stay_excluded(self):
        rgba = np.zeros((16, 16, 4), dtype=np.uint8)
        rgba[4:12, 4:12, 0] = 255  # Dark frit border (0) + clear center (255).
        mat_clear = _illuminating_mat("gls_clear", tint=(1.0, 1.0, 1.0, 1.0), lmin=0.0)
        mat_eo72 = _illuminating_mat("gls_red", tint=(1.0, 1.0, 1.0, 1.0), lmin=0.0, offset=72)
        mat_active = _illuminating_mat("gls_red", tint=(1.0, 1.0, 1.0, 1.0), lmin=0.0, offset=32)
        model = _quad_model(
            [mat_clear, mat_eo72, mat_active],
            [
                ("glasslfl_a", 0, (0.05, 0.05, 0.95, 0.95)),
                ("glassrfl_a", 1, (0.05, 0.05, 0.95, 0.95)),
                ("glassltl_a", 2, (0.05, 0.05, 0.95, 0.95)),
                ("damageglasslfl_a", 0, (0.05, 0.05, 0.95, 0.95)),
            ],
        )
        sheets = _sheets_for({"mask.swatchbin": _dds_rgba8(rgba, 28)})
        sheets.plan([("PrimaryLights", model, 2)], {})

        # gls_clear passive cover promotes (por_944turbo_89 dark-frit case).
        tech_ok, _, _ = materials._mesh_role(
            "PrimaryLights", "glasslfl", model.meshes[0], mat_clear, [1], False, set(), sheets, model=model
        )
        self.assertEqual(tech_ok, "detail_glass_fh4")
        # eo==72 stays excluded.
        tech_72, _, _ = materials._mesh_role(
            "PrimaryLights", "glassrfl", model.meshes[1], mat_eo72, [1], False, set(), sheets, model=model
        )
        self.assertEqual(tech_72, "dsf_trim_art")
        # Active non-70 emitter stays off passive route.
        tech_act, _, _ = materials._mesh_role(
            "PrimaryLights", "glassltl", model.meshes[2], mat_active, [1], False, set(), sheets, model=model
        )
        self.assertNotEqual(tech_act, "detail_glass_fh4")
        # damage* stays excluded.
        tech_dmg, _, _ = materials._mesh_role(
            "PrimaryLights", "damageglasslfl", model.meshes[3], mat_clear, [1], False, set(), sheets, model=model
        )
        self.assertIsNone(tech_dmg)


class B5BlackGlassAndB6BumperCovers(unittest.TestCase):
    @staticmethod
    def _passive_mat(name: str, shader: str = "gls_ch2glossopacityemissive", tint=(1.0, 1.0, 1.0, 1.0)):
        return Obj(
            name=name,
            params=Obj(
                shader_name=shader,
                parameters={materials.GLASS_TINT: Obj(value=tint), materials.GLASS_OPACITY: Obj(value=0.2)},
            ),
        )

    def test_b5_blackglass_only_inside_light_assemblies_on_passive_shaders(self):
        mesh = Obj(render_pass=0x3C)
        for shader in ("gls_ch2glossopacityemissive", "glm_ch1bumpglass", "rad_gls_ch2bumpglass"):
            mat = self._passive_mat("blackGlass", shader)
            for kind, part in (("PrimaryLights", "headlightl"), ("SecondaryLights", "taillightr")):
                tech, _, _ = materials._mesh_role(kind, part, mesh, mat, [1], False, set(), None)
                self.assertEqual(tech, "detail_glass_fh4")
            # Outside PrimaryLights/SecondaryLights, blackGlass must stay black_glass.
            for kind, part in (("Windows", "glasslf"), ("Fenders", "fenders"), ("BumperF", "bumperf")):
                tech, _, _ = materials._mesh_role(kind, part, mesh, mat, [1], False, set(), None)
                self.assertEqual(tech, "black_glass")
        # Non-passive shaders (car_limotintglass, int_simplediffuse) and wrong pass stay black_glass.
        for shader in ("car_limotintglass", "int_simplediffuse"):
            mat = self._passive_mat("blackGlass", shader)
            tech, _, _ = materials._mesh_role("PrimaryLights", "headlightl", mesh, mat, [1], False, set(), None)
            self.assertEqual(tech, "black_glass")
        limo = self._passive_mat("gls_limotint", "gls_ch2glossopacityemissive")
        tech, _, _ = materials._mesh_role("PrimaryLights", "headlightl", mesh, limo, [1], False, set(), None)
        self.assertEqual(tech, "black_glass")
        wrong_rp = Obj(render_pass=0x11)
        mat = self._passive_mat("blackGlass", "glm_ch1bumpglass")
        tech, _, _ = materials._mesh_role("PrimaryLights", "headlightl", wrong_rp, mat, [1], False, set(), None)
        self.assertEqual(tech, "black_glass")

    def test_b6_bumper_glass_and_lens_covers(self):
        mesh = Obj(render_pass=0x3C)
        mat = self._passive_mat("gls_patternch1_009", "glm_ch1bumpglass")
        for kind, part in (
            ("BumperR", "glass"),
            ("BumperF", "glass"),
            ("BumperF", "LensFogL"),
            ("BumperR", "GlassBumperRCustom"),
        ):
            tech, _, _ = materials._mesh_role(kind, part, mesh, mat, [1], False, set(), None)
            self.assertEqual(tech, "detail_glass_fh4")
        # Non-glass bumper parts and damage* stay opaque trim.
        for kind, part in (("BumperR", "bumperr"), ("BumperF", "grille"), ("BumperR", "damageglass")):
            tech, _, _ = materials._mesh_role(kind, part, mesh, mat, [1], False, set(), None)
            self.assertEqual(tech, "dsf_trim_art")


class FailClosedGuards(unittest.TestCase):
    def test_malformed_parameters_and_exhausted_cells_fail_closed(self):
        rgba = np.zeros((16, 16, 4), dtype=np.uint8)
        rgba[:, 8:, 0] = 255
        dds_bytes = _dds_rgba8(rgba, 28)

        bad_cases = [
            {"tint": (float("nan"), 1.0, 1.0, 1.0)},
            {"tint": (-0.5, 1.0, 1.0, 1.0)},
            {"tint": (True, 1.0, 1.0, 1.0)},
            {"lmin": float("nan")},
            {"lmin": -0.1},
            {"lmin": True},
            {"tiling": (float("inf"), 1.0)},
            {"tiling": (True, 1.0)},
            {"opacity": 1.0},
            {"opacity": float("nan")},
            {"mask_path": ""},
        ]
        for kwargs in bad_cases:
            with self.subTest(kwargs=kwargs):
                mat = _illuminating_mat(**kwargs)
                model = _quad_model([mat], [("glasslhl_a", 0, (0.05, 0.05, 0.95, 0.95))])
                sheets = _sheets_for({"mask.swatchbin": dds_bytes})
                sheets.plan([("PrimaryLights", model, 2)], {})
                self.assertFalse(sheets.passive_lens_solids)
                self.assertFalse(sheets.passive_lens_cells)

        # Tiny cell capacity (< border=19 px) fails closed cleanly without raising.
        mat = _illuminating_mat(tint=(1.0, 1.0, 1.0, 1.0), lmin=0.0)
        model = _quad_model([mat], [("glasslhl_a", 0, (0.05, 0.05, 0.95, 0.95))])
        sheets = _sheets_for({"mask.swatchbin": dds_bytes})
        red_lin = fh4_sheets._decode_lens_mask_bytes(dds_bytes)
        sheets._fit_passive_group(
            [(model, model.meshes[0])], red_lin, (1.0, 1.0), (1.0, 1.0, 1.0), 0.0, (0, 0), (12, 12)
        )
        self.assertFalse(sheets.passive_lens_cells)
        self.assertFalse(sheets.lamp_images)


if __name__ == "__main__":
    unittest.main()
