"""Tests for #1243 Bucket 4 PR 1 & PR 2: masked passive lenses, B2 pattern glass, B3 lit glass."""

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

    def test_unorm_mask_size_rejects_zero_dimensions(self):
        for w, h in ((0, 32), (32, 0), (0, 0)):
            with self.subTest(w=w, h=h):
                sheets = _sheets_for({"mask.swatchbin": _dds_bc7_stub_header(w, h, 80)})
                self.assertIsNone(sheets.unorm_mask_size("mask.swatchbin"))


def _dds_bc4_snorm(signed_val: int, w: int, h: int) -> bytes:
    """Build a uniform DX10 BC4_SNORM (81) DDS with signed byte endpoint signed_val in [-127, 127]."""
    hdr = bytearray(148)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    struct.pack_into("<I", hdr, 8, 0x1007)
    struct.pack_into("<II", hdr, 12, h, w)
    struct.pack_into("<I", hdr, 76, 32)
    struct.pack_into("<I", hdr, 80, 4)
    hdr[84:88] = b"DX10"
    struct.pack_into("<I", hdr, 108, 0x1000)
    struct.pack_into("<IIIII", hdr, 128, 81, 3, 0, 1, 0)
    ep = signed_val & 0xFF
    block = bytes([ep, ep, 0, 0, 0, 0, 0, 0])
    return bytes(hdr) + block * (((w + 3) // 4) * ((h + 3) // 4))


def _b2_mat(
    name: str = "gls_pattern",
    *,
    shader: str = "gls_ch1normmaskglossch2norm",
    c0=(1.0, 0.0, 0.0, 1.0),
    c1=(0.0, 0.0, 1.0, 1.0),
    pm: bool = True,
    mask_path: str = "mask.swatchbin",
    em: bool = False,
    offset: int = 70,
    gains=(1.0, 1.0),
    ce0=(1.0, 0.2, 0.0, 1.0),
    ce1=(1.0, 0.2, 0.0, 1.0),
    opacity: float = 0.02,
    opacity2: float = 0.02,
    opacity_lerp: bool = False,
    extra: dict | None = None,
):
    fields = {
        materials.PATTERN_TINT: Obj(value=c0),
        materials.PATTERN_TINT_2: Obj(value=c1),
        materials.PATTERN_MASK: Obj(path=mask_path),
        materials.GLASS_OPACITY: Obj(value=opacity),
        materials.PATTERN_OPACITY_2: Obj(value=opacity2),
        materials.PATTERN_OPACITY_LERP: Obj(value=opacity_lerp),
        fh4_lamps.EMISSIVE_ENABLED: Obj(value=em),
        fh4_lamps.PATTERN_EMISSIVE_OFFSET: Obj(type=4, value=offset),
        fh4_lamps.GLASS_EMISSION_GAINS[0]: Obj(value=gains[0]),
        fh4_lamps.GLASS_EMISSION_GAINS[1]: Obj(value=gains[1]),
        fh4_lamps.PATTERN_EMISSION_COLOURS[0]: Obj(value=ce0),
        fh4_lamps.PATTERN_EMISSION_COLOURS[1]: Obj(value=ce1),
    }
    if shader == materials.PATTERN_GLASS:
        fields[materials.PATTERN_MASK_ENABLED] = Obj(value=pm)
    if extra:
        fields.update(extra)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


def _b3_mat(
    name: str = "gls_lit",
    *,
    shader: str = "lighting_gls_ch2norm_ch1patternmask",
    tint=(1.0, 0.012983032502233982, 0.0030352699104696512, 1.0),
    diffuse_path: str = "diff.swatchbin",
    emit_path: str = "emit.swatchbin",
    mask_tint_enabled: bool = False,
    offset: int = 70,
    gains=(1.0, 1.0),
    rgb_map: bool = False,
    emit_colour=(1.0, 0.5, 0.0, 1.0),
    opacity: float = 0.05,
    emit_tiling=(1.0, 1.0),
):
    fields = {
        materials.RIDGED_OPACITY: Obj(value=opacity),
        fh4_lamps.EMISSIVE_OFFSET: Obj(type=4, value=offset),
        fh4_lamps.GLASS_EMISSION_GAINS[0]: Obj(value=gains[0]),
        fh4_lamps.GLASS_EMISSION_GAINS[1]: Obj(value=gains[1]),
        fh4_lamps.GLASS_EMISSION_RGB_MAP: Obj(value=rgb_map),
        fh4_lamps.GLASS_EMISSION_COLOUR: Obj(value=emit_colour),
        1156339763: Obj(path=emit_path),
        763429556: Obj(value=emit_tiling),
    }
    if shader == "lighting_gls_ch2norm_ch1patternmask":
        fields[materials.RIDGED_TINT] = Obj(value=tint)
    elif shader in materials.DIFFUSE_GLASS_SHADERS:
        fields[materials.DIFFUSE_GLASS_TINT] = Obj(path=diffuse_path)
    elif shader == materials.MASK_TINT_GLASS:
        fields[materials.MASK_TINT_ENABLED] = Obj(value=mask_tint_enabled)
        fields[materials.RIDGED_TINT] = Obj(value=tint)
        fields[materials.MASK_TINT_MAP] = Obj(path=diffuse_path)
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


def _quad_model_uvs(mats, mesh_specs, *, uv1=None, uv2=None):
    """Build a quad model with optional TEXCOORD1 and TEXCOORD2 channels."""
    model = _quad_model(mats, mesh_specs)
    n = len(model.uvs[0])
    if uv1 is not None or uv2 is not None:
        model.uvs.append(list(model.uvs[0]) if uv1 is None else list(uv1)[:n])
    if uv2 is not None:
        model.uvs.append(list(uv2)[:n])
    return model


class B2PatternGlassTests(unittest.TestCase):
    def test_bind_unpacks_pattern_emissive_offset_for_type_4_only(self):
        class _Stream(bytes):
            def __new__(cls, data: bytes):
                obj = super().__new__(cls, data)
                obj._pos = 0
                return obj

            def tell(self):
                return self._pos

        class _Param:
            def __init__(self, ptype: int, phash: int):
                self.type = ptype
                self.hash = phash
                self.value = None

            def deserialize(self, stream):
                stream._pos = len(stream)

        ns = {"ShaderParameter": _Param}
        fh4_lamps.bind(ns)

        p4 = _Param(4, fh4_lamps.PATTERN_EMISSIVE_OFFSET)
        p4.deserialize(_Stream(b"\x00\x00" + struct.pack("<I", 69)))
        self.assertEqual(p4.value, 69)

        p2 = _Param(2, fh4_lamps.PATTERN_EMISSIVE_OFFSET)
        p2.deserialize(_Stream(b"\x00\x00" + struct.pack("<I", 69)))
        self.assertIsNone(p2.value)

    def test_passive_unmasked_and_equal_endpoints_route_to_solid_swatch(self):
        mat_unmasked = _b2_mat(c0=(1.0, 0.25, 0.0, 1.0), c1=(0.0, 0.0, 1.0, 1.0), pm=False, em=False)
        mat_equal = _b2_mat(c0=(0.5, 0.5, 0.5, 1.0), c1=(0.5, 0.5, 0.5, 1.0), pm=True, em=True, offset=70)
        mesh = Obj(render_pass=0x3C)

        for mat, want_tint in ((mat_unmasked, (1.0, 0.25, 0.0)), (mat_equal, (0.5, 0.5, 0.5))):
            tech, _, _ = materials._mesh_role("PrimaryLights", "glasslhl", mesh, mat, [1], False, set(), None)
            self.assertEqual(tech, "detail_glass_fh4")
            self.assertEqual(materials.lens_tint(mat)[:3], want_tint)

    def test_passive_masked_constant_with_bc4_snorm_and_black_emission_colours(self):
        # HON_NSXR_92 gls_sealedbeam_014unlit: em=True, eo=13, c_e0=c_e1=(0,0,0), T28 is BC4_SNORM (81) = +1.0.
        dds_snorm = _dds_bc4_snorm(127, 8, 8)
        self.assertIsNone(fh4_sheets._decode_lens_mask_bytes(dds_snorm))
        decoded = fh4_sheets._decode_pattern_mask_bytes(dds_snorm)
        self.assertIsNotNone(decoded)
        np.testing.assert_allclose(decoded, 1.0, atol=1e-6)

        mat = _b2_mat(
            "gls_sealedbeam_014unlit",
            c0=(0.0, 0.0, 0.0, 1.0),
            c1=(1.0, 1.0, 1.0, 1.0),
            pm=True,
            em=True,
            offset=13,
            ce0=(0.0, 0.0, 0.0, 1.0),
            ce1=(0.0, 0.0, 0.0, 1.0),
        )
        self.assertTrue(fh4_lamps.pattern_emission_zero(mat.params.parameters))
        self.assertFalse(fh4_lamps._pattern_emissive_active(mat.params.parameters))

        model = _quad_model([mat], [("glasslhl_a", 0, (0.1, 0.1, 0.9, 0.9))])
        sheets = _sheets_for({"mask.swatchbin": dds_snorm})
        sheets.plan([("PrimaryLights", model, 2)], {})

        draw_id = (id(model), id(model.meshes[0]))
        self.assertIn(draw_id, sheets.passive_lens_solids)
        self.assertEqual(sheets.passive_lens_solids[draw_id], (255, 255, 255))
        self.assertNotIn(draw_id, sheets.passive_lens_cells)
        tech, _, _ = materials._mesh_role(
            "PrimaryLights", "glasslhl", model.meshes[0], mat, [1], False, set(), sheets, model=model
        )
        self.assertEqual(tech, "detail_glass_fh4")

    def test_passive_masked_varying_bakes_lerp_into_lights_cell(self):
        # Black border (mask=0 -> c0=(0,0,0)) + red center (mask=1 -> c1=(1,0,0)).
        rgba = np.zeros((16, 16, 4), dtype=np.uint8)
        rgba[4:12, 4:12, 0] = 255
        mat = _b2_mat(c0=(0.0, 0.0, 0.0, 1.0), c1=(1.0, 0.0, 0.0, 1.0), pm=True, em=False)
        model = _quad_model([mat], [("glassltl_a", 0, (0.05, 0.05, 0.95, 0.95))])
        sheets = _sheets_for({"mask.swatchbin": _dds_rgba8(rgba, 28)})
        sheets.plan([("SecondaryLights", model, 2)], {})

        draw_id = (id(model), id(model.meshes[0]))
        self.assertIn(draw_id, sheets.passive_lens_cells)
        self.assertFalse(sheets.backings)
        win, pos, _ = sheets.passive_lens_cells[draw_id]
        im = np.asarray(sheets.lamp_images[pos])
        px_border = tuple(int(np.floor(v)) for v in win.pixels(np.array([[0.1, 0.1]]))[0])
        px_center = tuple(int(np.floor(v)) for v in win.pixels(np.array([[0.5, 0.5]]))[0])
        self.assertEqual(tuple(int(v) for v in im[px_border[1], px_border[0]]), (0, 0, 0, 255))
        self.assertEqual(tuple(int(v) for v in im[px_center[1], px_center[0]]), (255, 0, 0, 255))

        tech, _, _ = materials._mesh_role(
            "SecondaryLights", "glassltl", model.meshes[0], mat, [1], False, set(), sheets, model=model
        )
        self.assertEqual(tech, "detail_glass_fh4")

    def test_active_b2_emitting_lens_bakes_tint_and_spatial_alpha(self):
        # Mask: left half 0 (c0=red, T24=255), right half 1 (c1=white, T25=0 on 2ch2maps when 2432376131=False).
        t_mask = np.zeros((16, 16, 4), dtype=np.uint8)
        t_mask[:, 8:, 0] = 255
        t24 = np.full((16, 16, 4), 255, dtype=np.uint8)
        t25 = np.full((16, 16, 4), 255, dtype=np.uint8)
        t26 = np.zeros((16, 16, 4), dtype=np.uint8)
        t26[8:, :, 0] = 255  # bottom half lit, top half masked out by T16[26]

        # 1) lighting_gls_2ch2maps_ch1lerp with 2432376131=False -> m1=0 on right half.
        mat_2ch = _b2_mat(
            "gls_2ch",
            shader="lighting_gls_2ch2maps_ch1lerp",
            c0=(1.0, 0.0, 0.0, 1.0),
            c1=(1.0, 1.0, 1.0, 1.0),
            em=True,
            offset=69,
            extra={
                2784679285: Obj(path="t24.swatchbin"),
                2625104304: Obj(path="t25.swatchbin"),
                2432376131: Obj(value=False),
            },
        )
        model_2ch = _quad_model_uvs([mat_2ch], [("glassltl_a", 0, (0.05, 0.05, 0.95, 0.95))], uv1=None)
        model_2ch.uvs.append(list(model_2ch.uvs[0]))
        sheets_2ch = _sheets_for(
            {
                "mask.swatchbin": _dds_rgba8(t_mask, 28),
                "t24.swatchbin": _dds_rgba8(t24, 28),
                "t25.swatchbin": _dds_rgba8(t25, 28),
            }
        )
        sheets_2ch.plan([("SecondaryLights", model_2ch, 2)], {})
        tech, _, _ = materials._mesh_role(
            "SecondaryLights", "glassltl", model_2ch.meshes[0], mat_2ch, [1], False, set(), sheets_2ch, model=model_2ch
        )
        self.assertEqual(tech, "detail_glass_fh4_taillight2S")
        win, pos, _ = sheets_2ch.lamp_cells[id(mat_2ch)]
        im = np.asarray(sheets_2ch.lamp_images[pos])
        px_l = tuple(int(np.floor(v)) for v in win.pixels(np.array([[0.25, 0.5]]))[0])
        px_r = tuple(int(np.floor(v)) for v in win.pixels(np.array([[0.75, 0.5]]))[0])
        self.assertEqual(tuple(int(v) for v in im[px_l[1], px_l[0]]), (255, 0, 0, 255))
        self.assertEqual(tuple(int(v) for v in im[px_r[1], px_r[0]]), (255, 255, 255, 0))

        # 2) gls_ch1normmaskglossch2norm with 71343150=True and T16[26] (uv2 == uv0).
        mat_nm = _b2_mat(
            "gls_nm",
            shader="gls_ch1normmaskglossch2norm",
            c0=(1.0, 0.0, 0.0, 1.0),
            c1=(1.0, 0.0, 0.0, 1.0),
            pm=True,
            em=True,
            offset=0,
            extra={
                2784679285: Obj(path="t24.swatchbin"),
                2625104304: Obj(path="t25.swatchbin"),
                71343150: Obj(value=True),
                1494378059: Obj(path="t26.swatchbin"),
            },
        )
        base_model = _quad_model([mat_nm], [("glassltl_a", 0, (0.05, 0.05, 0.95, 0.95))])
        base_model.uvs.append(list(base_model.uvs[0]))
        base_model.uvs.append(list(base_model.uvs[0]))
        sheets_nm = _sheets_for(
            {
                "mask.swatchbin": _dds_rgba8(t_mask, 28),
                "t24.swatchbin": _dds_rgba8(t24, 28),
                "t25.swatchbin": _dds_rgba8(t25, 28),
                "t26.swatchbin": _dds_rgba8(t26, 28),
            }
        )
        sheets_nm.plan([("SecondaryLights", base_model, 2)], {})
        tech_nm, _, _ = materials._mesh_role(
            "SecondaryLights",
            "glassltl",
            base_model.meshes[0],
            mat_nm,
            [1],
            False,
            set(),
            sheets_nm,
            model=base_model,
        )
        self.assertEqual(tech_nm, "detail_glass_fh4_tail_light")
        win2, pos2, _ = sheets_nm.lamp_cells[id(mat_nm)]
        im2 = np.asarray(sheets_nm.lamp_images[pos2])
        # Unflipped v=0.25 -> importer uv_y=0.75 (top, t26=0); unflipped v=0.75 -> uv_y=0.25 (bottom, t26=255).
        px_top = tuple(int(np.floor(v)) for v in win2.pixels(np.array([[0.5, 0.75]]))[0])
        px_bot = tuple(int(np.floor(v)) for v in win2.pixels(np.array([[0.5, 0.25]]))[0])
        self.assertEqual(int(im2[px_top[1], px_top[0], 3]), 0)
        self.assertEqual(int(im2[px_bot[1], px_bot[0], 3]), 255)


class B3LitGlassTests(unittest.TestCase):
    def test_decode_lens_rgb_dxgi_srgb_linear_bc4_and_rejects_bad(self):
        rgba = np.zeros((4, 4, 4), dtype=np.uint8)
        rgba[:, :, :3] = (128, 64, 255)
        rgba[:, :, 3] = 255

        lin_28 = fh4_sheets._decode_lens_rgb_bytes(_dds_rgba8(rgba, 28))
        lin_29 = fh4_sheets._decode_lens_rgb_bytes(_dds_rgba8(rgba, 29))
        lin_80 = fh4_sheets._decode_lens_rgb_bytes(_dds_bc4(128, 4, 4, fmt=80))
        self.assertIsNotNone(lin_28)
        self.assertIsNotNone(lin_29)
        self.assertIsNotNone(lin_80)
        np.testing.assert_allclose(lin_28[0, 0], (128 / 255.0, 64 / 255.0, 1.0), atol=1e-6)
        np.testing.assert_allclose(
            lin_29[0, 0],
            (paint.srgb_to_linear(128 / 255.0), paint.srgb_to_linear(64 / 255.0), 1.0),
            atol=1e-6,
        )
        np.testing.assert_allclose(lin_80[0, 0], (128 / 255.0, 0.0, 0.0), atol=1e-6)
        self.assertIsNone(fh4_sheets._decode_lens_rgb_bytes(_dds_bc4(200, 4, 4, fmt=95)))
        self.assertIsNone(fh4_sheets._decode_lens_rgb_bytes(_dds_bc4_snorm(100, 4, 4)))

    def test_lighting_gls_ch2norm_ch1patternmask_passive_and_inner_active(self):
        emit = np.full((16, 16, 4), 255, dtype=np.uint8)
        mat_pass = _b3_mat("gls_pass", offset=70, tint=(1.0, 0.012983032502233982, 0.0030352699104696512, 1.0))
        mat_act = _b3_mat("gls_inner_tail", offset=69, tint=(1.0, 0.012983032502233982, 0.0030352699104696512, 1.0))
        model = _quad_model(
            [mat_pass, mat_act],
            [
                ("glassltl_a", 0, (0.1, 0.1, 0.9, 0.9)),
                ("taillightc_a", 1, (0.1, 0.1, 0.9, 0.9)),
            ],
        )
        sheets = _sheets_for({"emit.swatchbin": _dds_rgba8(emit, 28)})
        sheets.plan([("SecondaryLights", model, 2)], {})

        tech_p, _, _ = materials._mesh_role(
            "SecondaryLights", "glassltl", model.meshes[0], mat_pass, [1], False, set(), sheets, model=model
        )
        tech_a, _, _ = materials._mesh_role(
            "SecondaryLights", "taillightc", model.meshes[1], mat_act, [1], False, set(), sheets, model=model
        )
        self.assertEqual(tech_p, "detail_glass_fh4")
        self.assertEqual(tech_a, "detail_glass_fh4_taillight2S")
        self.assertIn(id(mat_act), sheets.lamp_cells)

    def test_lighting_gls_ch1diffuse_passive_and_active_preserve_srgb_and_linear_rgb(self):
        # Left half dark red, right half bright white; DXGI 29 sRGB should round-trip byte-exact.
        diff = np.zeros((16, 16, 4), dtype=np.uint8)
        diff[:, :8, :3] = (180, 20, 10)
        diff[:, 8:, :3] = (255, 255, 255)
        diff[:, :, 3] = 255
        # Split-half BC4_UNORM emission mask (16x16 = 4x4 blocks): left 2 block columns = 0, right 2 = 255.
        hdr = bytearray(148)
        hdr[0:4] = b"DDS "
        struct.pack_into("<I", hdr, 4, 124)
        struct.pack_into("<I", hdr, 8, 0x1007)
        struct.pack_into("<II", hdr, 12, 16, 16)
        struct.pack_into("<I", hdr, 76, 32)
        struct.pack_into("<I", hdr, 80, 4)
        hdr[84:88] = b"DX10"
        struct.pack_into("<I", hdr, 108, 0x1000)
        struct.pack_into("<IIIII", hdr, 128, 80, 3, 0, 1, 0)
        blk_zero = bytes([0, 0, 0, 0, 0, 0, 0, 0])
        blk_full = bytes([255, 255, 0, 0, 0, 0, 0, 0])
        emit_dds = bytes(hdr) + (blk_zero * 2 + blk_full * 2) * 4

        for shader in ("lighting_gls_ch1diffuse_ch2norm", "lighting_gls_ch1diffuse_ch1norm"):
            with self.subTest(shader=shader):
                mat_p = _b3_mat("gls_diff_p", shader=shader, offset=70)
                mat_a = _b3_mat("gls_diff_a", shader=shader, offset=1)
                model = _quad_model(
                    [mat_p, mat_a],
                    [
                        ("glassltl_a", 0, (0.05, 0.05, 0.95, 0.95)),
                        ("glassrtl_a", 1, (0.05, 0.05, 0.95, 0.95)),
                    ],
                )
                sheets = _sheets_for(
                    {
                        "diff.swatchbin": _dds_rgba8(diff, 29),
                        "emit.swatchbin": emit_dds,
                    }
                )
                sheets.plan([("SecondaryLights", model, 2)], {})

                tech_p, _, _ = materials._mesh_role(
                    "SecondaryLights", "glassltl", model.meshes[0], mat_p, [1], False, set(), sheets, model=model
                )
                tech_a, _, _ = materials._mesh_role(
                    "SecondaryLights", "glassrtl", model.meshes[1], mat_a, [1], False, set(), sheets, model=model
                )
                self.assertEqual(tech_p, "detail_glass_fh4")
                self.assertEqual(tech_a, "detail_glass_fh4_reverse_light")

                id_p = (id(model), id(model.meshes[0]))
                self.assertIn(id_p, sheets.passive_lens_cells)
                win_p, pos_p, _ = sheets.passive_lens_cells[id_p]
                im_p = np.asarray(sheets.lamp_images[pos_p])
                px_l = tuple(int(np.floor(v)) for v in win_p.pixels(np.array([[0.25, 0.5]]))[0])
                px_r = tuple(int(np.floor(v)) for v in win_p.pixels(np.array([[0.75, 0.5]]))[0])
                self.assertEqual(tuple(int(v) for v in im_p[px_l[1], px_l[0]]), (180, 20, 10, 255))
                self.assertEqual(tuple(int(v) for v in im_p[px_r[1], px_r[0]]), (255, 255, 255, 255))

                win_a, pos_a, _ = sheets.lamp_cells[id(mat_a)]
                im_a = np.asarray(sheets.lamp_images[pos_a])
                px_al = tuple(int(np.floor(v)) for v in win_a.pixels(np.array([[0.25, 0.5]]))[0])
                px_ar = tuple(int(np.floor(v)) for v in win_a.pixels(np.array([[0.75, 0.5]]))[0])
                self.assertEqual(tuple(int(v) for v in im_a[px_al[1], px_al[0]]), (180, 20, 10, 0))
                self.assertEqual(tuple(int(v) for v in im_a[px_ar[1], px_ar[0]]), (255, 255, 255, 255))

    def test_gls_litch2bump_ch1masktint_constant_vs_textured_and_active(self):
        diff = np.zeros((16, 16, 4), dtype=np.uint8)
        diff[:, :8, :3] = (200, 0, 0)
        diff[:, 8:, :3] = (20, 20, 20)
        emit = np.full((16, 16, 4), 255, dtype=np.uint8)

        mat_const_p = _b3_mat(
            "gls_corv", shader=materials.MASK_TINT_GLASS, mask_tint_enabled=False, offset=70, tint=(0.5, 0.0, 0.0, 1.0)
        )
        mat_const_a = _b3_mat(
            "gls_sentra", shader=materials.MASK_TINT_GLASS, mask_tint_enabled=False, offset=0, tint=(1.0, 0.0, 0.0, 1.0)
        )
        mat_tex_p = _b3_mat("gls_gt350", shader=materials.MASK_TINT_GLASS, mask_tint_enabled=True, offset=70)
        model = _quad_model(
            [mat_const_p, mat_const_a, mat_tex_p],
            [
                ("glassltl_a", 0, (0.1, 0.1, 0.9, 0.9)),
                ("glassrtl_a", 1, (0.1, 0.1, 0.9, 0.9)),
                ("taillightl_a", 2, (0.05, 0.05, 0.95, 0.95)),
            ],
        )
        sheets = _sheets_for({"diff.swatchbin": _dds_rgba8(diff, 29), "emit.swatchbin": _dds_rgba8(emit, 28)})
        sheets.plan([("SecondaryLights", model, 2)], {})

        t0, _, _ = materials._mesh_role(
            "SecondaryLights", "glassltl", model.meshes[0], mat_const_p, [1], False, set(), sheets, model=model
        )
        t1, _, _ = materials._mesh_role(
            "SecondaryLights", "glassrtl", model.meshes[1], mat_const_a, [1], False, set(), sheets, model=model
        )
        t2, _, _ = materials._mesh_role(
            "SecondaryLights", "taillightl", model.meshes[2], mat_tex_p, [1], False, set(), sheets, model=model
        )
        self.assertEqual(t0, "detail_glass_fh4")
        self.assertEqual(t1, "detail_glass_fh4_tail_light")
        self.assertEqual(t2, "detail_glass_fh4")
        self.assertIn((id(model), id(model.meshes[2])), sheets.passive_lens_cells)


class B2B3FailClosedNegativeTests(unittest.TestCase):
    def test_eo72_damage_windows_and_non_lamp_assemblies_stay_excluded(self):
        diff = np.full((8, 8, 4), 200, dtype=np.uint8)
        emit = np.full((8, 8, 4), 255, dtype=np.uint8)
        sheets = _sheets_for(
            {
                "mask.swatchbin": _dds_rgba8(diff, 28),
                "diff.swatchbin": _dds_rgba8(diff, 29),
                "emit.swatchbin": _dds_rgba8(emit, 28),
            }
        )
        mesh = Obj(render_pass=0x3C)

        # eo==72 (Offset_MarkerLight) stays untouched on both B2 and B3.
        b2_72 = _b2_mat(pm=False, em=True, offset=72)
        b3_72 = _b3_mat(offset=72)
        for mat in (b2_72, b3_72):
            tech, _, _ = materials._mesh_role("PrimaryLights", "glasslhl", mesh, mat, [1], False, set(), sheets)
            self.assertEqual(tech, "dsf_trim_art")

        # damage*, Windows, and non-lamp assemblies stay excluded.
        b2_ok = _b2_mat(pm=False, em=False)
        b3_ok = _b3_mat(offset=70)
        for mat in (b2_ok, b3_ok):
            for kind, part in (
                ("PrimaryLights", "damageglasslhl"),
                ("Windows", "glasslf"),
                ("Platform", "bodycustom"),
                ("BumperR", "bumperr"),
                ("BumperF", "grille"),
                ("Trunk", "trunk"),
            ):
                tech, _, _ = materials._mesh_role(kind, part, mesh, mat, [1], False, set(), sheets)
                self.assertNotEqual(tech, "detail_glass_fh4")
                self.assertFalse((tech or "").startswith(fh4_lamps.EMITTING_LENS))

    def test_opacity_and_malformed_params_fail_closed(self):
        mesh = Obj(render_pass=0x3C)
        # B2 opacity >= 1.0 or opacity2 >= 1.0 when opacity_lerp=True fails closed.
        for kwargs in (
            {"opacity": 1.0},
            {"opacity": float("nan")},
            {"opacity": 0.2, "opacity2": 1.0, "opacity_lerp": True},
            {"c0": (float("nan"), 0.0, 0.0, 1.0)},
            {"c0": (-0.1, 0.0, 0.0, 1.0)},
        ):
            mat = _b2_mat(pm=False, em=False, **kwargs)
            tech, _, _ = materials._mesh_role("PrimaryLights", "glasslhl", mesh, mat, [1], False, set(), None)
            self.assertEqual(tech, "dsf_trim_art")
        # opacity2 >= 1.0 when opacity_lerp=False is unused by shader -> allowed.
        mat_ok = _b2_mat(pm=False, em=False, opacity=0.2, opacity2=1.0, opacity_lerp=False)
        self.assertEqual(
            materials._mesh_role("PrimaryLights", "glasslhl", mesh, mat_ok, [1], False, set(), None)[0],
            "detail_glass_fh4",
        )
        # B3 RIDGED_OPACITY >= 1.0 fails closed for both passive and active.
        for offset in (70, 69):
            mat_b3 = _b3_mat(offset=offset, opacity=1.0)
            tech, _, _ = materials._mesh_role("SecondaryLights", "glassltl", mesh, mat_b3, [1], False, set(), None)
            self.assertEqual(tech, "dsf_trim_art")
        # Non-positive gains or bool tint fail closed for active emission.
        mat_neg_gain = _b2_mat(pm=False, em=True, offset=69, gains=(1.0, 0.0))
        self.assertIsNone(fh4_lamps.cover_function("SecondaryLights", "glassltl", mat_neg_gain.params))
        self.assertTrue(fh4_lamps.pattern_emission_zero(mat_neg_gain.params.parameters))

        mat_bad_switch = _b3_mat(shader=materials.MASK_TINT_GLASS, offset=70)
        del mat_bad_switch.params.parameters[materials.MASK_TINT_ENABLED]
        self.assertEqual(
            materials._mesh_role("SecondaryLights", "glassltl", mesh, mat_bad_switch, [1], False, set(), None)[0],
            "dsf_trim_art",
        )

    def test_passive_pattern_lens_rejects_eo72_even_when_emissive_disabled(self):
        mesh = Obj(render_pass=0x3C)
        mat = _b2_mat(pm=False, em=False, offset=72)
        self.assertFalse(materials.passive_pattern_lens("PrimaryLights", "glasslhl", mat))
        tech, _, _ = materials._mesh_role("PrimaryLights", "glasslhl", mesh, mat, [1], False, set(), None)
        self.assertEqual(tech, "dsf_trim_art")

    def test_mip_plane_exact_2x2_jacobian_and_degenerate_triangles(self):
        # 64x64 plane mapped onto an axis-aligned 16x16 pixel quad with 2.0 U repeats and 1.0 V repeat:
        # exact du/dx = 2/16 (rho_u = 8 -> 3 halvings -> width 8), dv/dy = 1/16 (rho_v = 4 -> 2 halvings -> height 16).
        plane = np.linspace(0.0, 1.0, 64 * 64, dtype=np.float64).reshape(64, 64)
        pos = np.array(
            [
                [0.0, 0.0, 0.0],
                [16.0, 0.0, 0.0],
                [16.0, 16.0, 0.0],
                [0.0, 16.0, 0.0],
                # Degenerate collinear triangle with long edges (dp = 100, det = 0).
                [0.0, 0.0, 0.0],
                [50.0, 0.0, 0.0],
                [100.0, 0.0, 0.0],
            ]
        )
        samples = np.array(
            [
                [0.0, 0.0],
                [2.0, 0.0],
                [2.0, 1.0],
                [0.0, 1.0],
                [0.0, 0.0],
                [0.0, 0.0],
                [0.0, 0.0],
            ]
        )
        tris = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6]], dtype=np.int32)
        mip = fh4_sheets._mip_plane_for_samples(plane, pos, samples, tris)
        self.assertEqual(mip.shape, (16, 8))
        # All-degenerate input returns plane unchanged.
        mip_deg = fh4_sheets._mip_plane_for_samples(plane, pos, samples, np.array([[4, 5, 6]], dtype=np.int32))
        self.assertEqual(mip_deg.shape, (64, 64))

    def test_b2_emission_alpha_and_project_uv_plane_fail_closed_on_malformed_inputs(self):
        from dsfforza.convert.fh4_dials import GaugeWindow

        rgba = np.full((8, 8, 4), 255, dtype=np.uint8)
        dds_ok = _dds_rgba8(rgba, 28)
        win = GaugeWindow((8.0, 8.0), (0, 0), (8, 8))

        # Malformed _tile values (non-numeric, None, NaN, bool, bool ndarray) must not raise.
        for bad_tile in (("bad", "x"), (None, 1.0), (float("nan"), 1.0), (True, 1.0), np.array([True, False])):
            with self.subTest(bad_tile=bad_tile):
                mat = _b2_mat(
                    pm=True,
                    em=True,
                    offset=69,
                    extra={
                        2784679285: Obj(path="t24.swatchbin"),
                        898915583: Obj(value=bad_tile),
                        2625104304: Obj(path="t25.swatchbin"),
                        3139132188: Obj(value=bad_tile),
                    },
                )
                model = _quad_model([mat], [("glassltl_a", 0, (0.05, 0.05, 0.95, 0.95))])
                model.uvs.append(list(model.uvs[0]))
                sheets = _sheets_for({"mask.swatchbin": dds_ok, "t24.swatchbin": dds_ok, "t25.swatchbin": dds_ok})
                mask_lin = fh4_sheets._decode_pattern_mask_bytes(dds_ok)
                alpha = fh4_sheets._b2_emission_alpha(
                    win,
                    [(model, model.meshes[0])],
                    sheets.ns,
                    mat.params.shader_name,
                    mat.params.parameters,
                    mask_lin,
                    {},
                )
                self.assertEqual(alpha.shape, (8, 8))
                self.assertTrue(np.isfinite(alpha).all())

        # Non-finite uv1 and short uv1 channel fail closed cleanly in _project_uv_plane & _b2_ch2_equal_uv0.
        mat = _b2_mat(pm=True, em=True, offset=69)
        plane = np.ones((8, 8), dtype=np.float64)
        model_nan = _quad_model([mat], [("glassltl_a", 0, (0.05, 0.05, 0.95, 0.95))])
        model_nan.uvs.append([(float("nan"), 0.5)] * 4)
        out_nan = fh4_sheets._project_uv_plane(win, [(model_nan, model_nan.meshes[0])], plane, (1.0, 1.0), channel=1)
        self.assertEqual(out_nan.shape, (8, 8))
        self.assertEqual(float(out_nan.max()), 0.0)
        self.assertFalse(fh4_sheets._b2_ch2_equal_uv0([(model_nan, model_nan.meshes[0])], 1))

        model_short = _quad_model([mat], [("glassltl_a", 0, (0.05, 0.05, 0.95, 0.95))])
        model_short.uvs.append([(0.5, 0.5)])  # shorter than len(xyz) == 4
        out_short = fh4_sheets._project_uv_plane(
            win, [(model_short, model_short.meshes[0])], plane, (1.0, 1.0), channel=1
        )
        self.assertEqual(float(out_short.max()), 0.0)
        self.assertFalse(fh4_sheets._b2_ch2_equal_uv0([(model_short, model_short.meshes[0])], 1))

    def test_uv_window_guards_empty_or_short_model_uvs(self):
        mat = _b2_mat(pm=False, em=False)
        for bad_uvs in ([], None, [[]]):
            with self.subTest(bad_uvs=bad_uvs):
                model = _quad_model([mat], [("glasslhl_a", 0, (0.05, 0.05, 0.95, 0.95))])
                model.uvs = bad_uvs
                self.assertIsNone(fh4_sheets._uv_window([(model, model.meshes[0])], (64, 64), (1, 1), (128, 128)))

    def test_lamp_lens_uv_falls_back_when_solid_table_full(self):
        mat = _b2_mat(c0=(1.0, 0.5, 0.25, 1.0), pm=False, em=False)
        sheets = _sheets_for({})
        for i in range(128):
            sheets.solid((i, i, i), 1)
        uvs = sheets.uv(mat, None, 0, 4, lamp_lens=True)
        self.assertEqual(len(uvs), 4)


if __name__ == "__main__":
    unittest.main()
