"""FH4 int_ch1_normdiffuseopacity textured interior labels (#1223)."""

from __future__ import annotations

import struct
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np
from tests.test_fh4_dials import part, planned, texture_blocks

from dsfforza.convert import decals, fh4, fh4_badge_bake, paint
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4 import selection as S
from dsfforza.convert.fh4 import sheets as fh4_sheets
from dsfforza.formats import carbin, dds

LABEL_PATH = r"Game:\Media\cars\ats_gt_18\textures\symbols\swatches\ats_gt_18_symbols_diff.swatchbin"
OPAQUE_PATH = r"Game:\Media\cars\_library\textures\fabric\swatches\ptn_weave_072_diff.swatchbin"
SHIFT_PATH = r"Game:\Media\cars\_library\Textures\ShiftPatterns\Swatches\label.swatchbin"
T16_PATH = r"Game:\Media\cars\cad_escalade_12\textures\symbols\swatches\defaultch1_opac.swatchbin"

CUTOUT_SRGB = texture_blocks([(20, 40, 60, 0), (200, 100, 40, 254)], fmt=99)
CUTOUT_LINEAR = texture_blocks([(0, 0, 0, 0), (128, 0, 64, 254)], fmt=98)
OPAQUE_SRGB = texture_blocks([(80, 120, 160, 254), (160, 120, 80, 254)], fmt=99)
# Valid 8x4 BC4_UNORM (format 80) single-channel opacity map for t16 tests (left=255, right=0).
T16_BC4 = (
    dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", 80, 3, 0, 1, 0) + bytes([255]) * 8 + bytes([0]) * 8
)


def _label_draw(
    kind="Dash",
    part_name="dashpad",
    *,
    slot="label_slot",
    path=LABEL_PATH,
    tiling=(1.0, 1.0),
    groups=fh4.EXTERIOR | fh4.COCKPIT,
    uv=((0.25, 1.0), (0.75, 1.0), (0.5, 0.0)),
    uv_transform=((0.25, 0.5), (0.0, 1.0)),
    t16_path=T16_PATH,
    colour=(0.0, 1.0, 0.0, 1.0),
):
    kind, model, mask = part(kind, shader="int_ch1_normdiffuseopacity")
    model.draw_groups = groups
    model.attachment = (0, kind.lower() + "_a.modelbin")
    model.skeleton = Obj(bones=[Obj(name="root", transform=np.eye(4))])
    mesh = model.meshes[0]
    mesh.name = part_name + "_a_LODS0"
    mesh.bone_index = 0
    mesh.skinning_elements_count = 0
    mesh.morph_weights_count = 0
    mesh.uv_transforms = [uv_transform]
    model.uvs = [np.asarray(uv, dtype=float)]
    mat = model.materials[0]
    mat.name = slot
    mat.params.parameters = {
        S.SHIFT_DIFFUSE: Obj(path=path),
        fh4.OPACITY: Obj(path=t16_path),
        S.HEATER_COLOUR: Obj(value=colour),
        S.HEATER_USE_DIFFUSE: Obj(value=True),
        S.HEATER_ZERO_DIFFUSE: Obj(value=False),
        S.HEATER_USE_OPACITY: Obj(value=True),
        S.SHIFT_TILING: Obj(value=tiling),
    }
    return kind, model, mask


def _read_with(parts_list, data_map):
    scene = Obj(part_wheels=Obj(models=[]))
    models = [(*p, 0, False) for p in parts_list]
    sheets = planned(data=data_map)
    body, cabin = {}, {}
    tri = np.eye(3), -np.eye(3), 0, np.arange(3)
    with (
        patch.object(fh4.parts, "models", return_value=models),
        patch.object(fh4.parts, "_window_panels", return_value=({}, set(), {})),
        patch.object(fh4.parts, "detached_dash", return_value=False),
        patch.object(fh4.mesh, "decode", return_value=tri),
        patch.object(fh4.sheets, "swatch", return_value=(0, 255, 0)),
    ):
        fh4.read_parts(
            Obj(resolve=str.lower),
            scene,
            (None, 1),
            None,
            sheets,
            body,
            cabin,
            {},
            has_clips=False,
            hidden=(),
            inputs={},
        )
    sheets.finish()
    return body, cabin, sheets


class InteriorLabelBinding(unittest.TestCase):
    def test_accepts_valid_bindings_and_excludes_legacy_shift_patterns(self):
        _, model, _ = _label_draw()
        mesh, mat = model.meshes[0], model.materials[0]
        self.assertEqual(S.interior_label_binding(mesh, mat), (LABEL_PATH, (1.0, 1.0)))

        mat.params.parameters[S.SHIFT_TILING].value = (7.0, 3.5)
        self.assertEqual(S.interior_label_binding(mesh, mat), (LABEL_PATH, (7.0, 3.5)))

        # Legacy shiftpatterns/swatches/ with (1, 1) stays on shift_pattern_path.
        mat.params.parameters[S.SHIFT_DIFFUSE].path = SHIFT_PATH
        mat.params.parameters[S.SHIFT_TILING].value = (1, 1)
        self.assertEqual(S.shift_pattern_path(mesh, mat), SHIFT_PATH)
        self.assertIsNone(S.interior_label_binding(mesh, mat))

        # Non-unit tiling under shiftpatterns/swatches/ is not claimed by shift_pattern_path.
        mat.params.parameters[S.SHIFT_TILING].value = (2.0, 1.0)
        self.assertIsNone(S.shift_pattern_path(mesh, mat))
        self.assertEqual(S.interior_label_binding(mesh, mat), (SHIFT_PATH, (2.0, 1.0)))

    def test_fail_closed_on_malformed_bool_and_missing_parameters(self):
        _, model, _ = _label_draw()
        mesh, mat = model.meshes[0], model.materials[0]
        fields = mat.params.parameters

        for key, bad in (
            (S.HEATER_USE_DIFFUSE, False),
            (S.HEATER_USE_DIFFUSE, 1),
            (S.HEATER_USE_DIFFUSE, None),
            (S.HEATER_ZERO_DIFFUSE, True),
            (S.HEATER_ZERO_DIFFUSE, 0),
            (S.HEATER_ZERO_DIFFUSE, None),
            (S.HEATER_USE_OPACITY, False),
            (S.HEATER_USE_OPACITY, 1),
            (S.HEATER_USE_OPACITY, None),
            (S.SHIFT_TILING, (0.0, 1.0)),
            (S.SHIFT_TILING, (-1.0, 1.0)),
            (S.SHIFT_TILING, (float("nan"), 1.0)),
            (S.SHIFT_TILING, (float("inf"), 1.0)),
            (S.SHIFT_TILING, (True, 1.0)),
            (S.SHIFT_TILING, (1.0, False)),
            (S.SHIFT_TILING, np.array([True, True])),
            (S.SHIFT_TILING, (1.0,)),
            (S.SHIFT_TILING, (1.0, 1.0, 1.0)),
            (S.SHIFT_TILING, "1,1"),
        ):
            with self.subTest(key=key, bad=bad), patch.dict(fields, {key: Obj(value=bad)}):
                self.assertIsNone(S.interior_label_binding(mesh, mat))

        for key in (
            S.HEATER_USE_DIFFUSE,
            S.HEATER_ZERO_DIFFUSE,
            S.HEATER_USE_OPACITY,
            S.SHIFT_DIFFUSE,
            S.SHIFT_TILING,
        ):
            with self.subTest(missing=key), patch.dict(fields):
                del fields[key]
                self.assertIsNone(S.interior_label_binding(mesh, mat))

        for bad_path in ("", None, 123):
            with patch.dict(fields, {S.SHIFT_DIFFUSE: Obj(path=bad_path)}):
                self.assertIsNone(S.interior_label_binding(mesh, mat))

        for rp in (0x11, 0x1C, True, None):
            with patch.object(mesh, "render_pass", rp):
                self.assertIsNone(S.interior_label_binding(mesh, mat))

        with patch.object(mat.params, "shader_name", "w_int_ch1_normdiffuseopacity"):
            self.assertIsNone(S.interior_label_binding(mesh, mat))

        mat.primary_paint = True
        self.assertIsNone(S.interior_label_binding(mesh, mat))


class LabelDecoding(unittest.TestCase):
    def test_dxgi_99_keeps_srgb_and_dxgi_98_encodes_linear_rgb_only(self):
        srgb = fh4_sheets._decode_label_t17(CUTOUT_SRGB)
        self.assertIsNotNone(srgb)
        self.assertEqual(tuple(srgb[0, 0]), (20, 40, 60, 0))
        self.assertEqual(tuple(srgb[0, 7]), (200, 100, 40, 254))

        lin = fh4_sheets._decode_label_t17(CUTOUT_LINEAR)
        self.assertIsNotNone(lin)
        expected_rgb = tuple(round(255 * paint.linear_to_srgb(v / 255.0)) for v in (128, 0, 64))
        self.assertEqual(tuple(lin[0, 0]), (0, 0, 0, 0))
        # Alpha stays linear (254), while RGB is linear-to-sRGB encoded.
        self.assertEqual(tuple(lin[0, 7]), (*expected_rgb, 254))

    def test_decode_fails_closed_on_invalid_dds(self):
        for bad in (
            None,
            b"",
            b"DDS " + bytes(100),
            CUTOUT_SRGB[:-1],
            texture_blocks([(10, 20, 30, 255)], fmt=80),
            texture_blocks([(10, 20, 30, 255)], fmt=28),
        ):
            self.assertIsNone(fh4_sheets._decode_label_t17(bad))
        # Zero width fails closed.
        bad_dims = bytearray(CUTOUT_SRGB)
        struct.pack_into("<II", bad_dims, 12, 4, 0)
        self.assertIsNone(fh4_sheets._decode_label_t17(bytes(bad_dims)))


class ViewSeparatedRouting(unittest.TestCase):
    def test_alpha_cutout_routes_drivereye_to_cabin_badges_and_keeps_exterior_flat_non_green(self):
        draw = _label_draw()
        body, cabin, sheets = _read_with([draw], {LABEL_PATH: CUTOUT_SRGB})

        # Exterior stays on interior (0 exterior cockpit_badge geometric cutouts)
        # and uses t17's opaque linear mean RGB instead of dead-param green (0, 255, 0).
        (ext_sub,) = body["interior"].subsections
        self.assertEqual((ext_sub.material, ext_sub.lod), ("interior", 1))
        self.assertNotIn((0, 255, 0), sheets.cells)
        self.assertIn((200, 100, 40), sheets.cells)

        # DriverEye routes to CABIN_BADGES with exact t17 RGBA in cabin_art.
        (drv_sub,) = cabin["interior"].subsections
        self.assertEqual((drv_sub.material, drv_sub.lod), (fm.CABIN_BADGES, 0))
        self.assertIsNotNone(sheets.cabin_art)
        w, h, raw = sheets.cabin_art
        px = np.floor(decals.source_uv(cabin["interior"], drv_sub)[0] * (w, h)).astype(int)
        rgba = np.frombuffer(raw, np.uint8).reshape(h, w, 4)[px[:, 1], px[:, 0]]
        # Vertex 0 at u=0.25 (col 2, transparent left block), vertex 1 at u=0.75 (col 6, opaque right block).
        self.assertEqual(tuple(rgba[0]), (20, 40, 60, 0))
        self.assertEqual(tuple(rgba[1]), (200, 100, 40, 254))

        # Decals cockpit plan emits FORZA_Decal_LOD1 with sRGB dwCaps 0x8000.
        folder = Path("synthetic")
        with fm.scene_atlas(folder, fh4.SIZE, fh4.SIZE, sheets.raw):
            plan = decals.plan_cockpit(
                folder,
                cabin.values(),
                atlases=fm.AtlasCache(folder),
                classifier=fm.classify_cockpit,
                outside=lambda section: fm.is_cockpit_exterior(section.name),
                settings={},
            )
        self.assertIn(id(drv_sub), plan.routes)
        self.assertIn(fm.CABIN_BADGES, plan.textures)
        self.assertTrue(struct.unpack_from("<I", plan.textures[fm.CABIN_BADGES], 108)[0] & 0x8000)

    def test_dxgi_98_linear_label_encodes_srgb_in_both_views(self):
        draw = _label_draw()
        _body, cabin, sheets = _read_with([draw], {LABEL_PATH: CUTOUT_LINEAR})
        expected = tuple(round(255 * paint.linear_to_srgb(v / 255.0)) for v in (128, 0, 64))
        self.assertIn(expected, sheets.cells)
        self.assertNotIn((0, 255, 0), sheets.cells)
        (drv_sub,) = cabin["interior"].subsections
        self.assertEqual(drv_sub.material, fm.CABIN_BADGES)
        w, h, raw = sheets.cabin_art
        px = np.floor(decals.source_uv(cabin["interior"], drv_sub)[0] * (w, h)).astype(int)
        rgba = np.frombuffer(raw, np.uint8).reshape(h, w, 4)[px[:, 1], px[:, 0]]
        self.assertEqual(tuple(rgba[1]), (*expected, 254))

    def test_dsf_trim_art_label_separates_drivereye_and_exterior(self):
        draw = _label_draw(kind="Platform", part_name="doorsill", slot="sill_label")
        body, cabin, sheets = _read_with([draw], {LABEL_PATH: CUTOUT_SRGB})
        (ext_sub,) = body["body"].subsections
        (drv_sub,) = cabin["body"].subsections
        self.assertEqual(ext_sub.material, "dsf_trim_art")
        self.assertEqual(drv_sub.material, fm.CABIN_BADGES)
        self.assertNotIn((0, 255, 0), sheets.cells)
        self.assertIn((200, 100, 40), sheets.cells)

    def test_opaque_label_stays_on_interior_in_both_views_with_t17_artwork(self):
        draw = _label_draw(
            kind="Doors",
            part_name="doorcardlf",
            path=OPAQUE_PATH,
            tiling=(2.0, 2.0),
            uv=((0.0, 1.0), (0.5, 1.0), (0.25, 0.5)),
            uv_transform=((0.0, 0.5), (0.0, 0.5)),
        )
        body, cabin, sheets = _read_with([draw], {OPAQUE_PATH: OPAQUE_SRGB})
        (ext_sub,) = body["interior"].subsections
        (drv_sub,) = cabin["interior"].subsections
        self.assertEqual(ext_sub.material, "interior")
        self.assertEqual(drv_sub.material, "interior")
        self.assertIsNone(sheets.cabin_art)
        self.assertNotIn((0, 255, 0), sheets.cells)
        mat = draw[1].materials[0]
        self.assertIn(id(mat), sheets.surfaces)
        _, pos = sheets.surfaces[id(mat)]
        # Forced alpha=255 prevents NODAMAGE _paint_through on opaque interior art.
        self.assertEqual(sheets.images[pos].getextrema()[3], (255, 255))

    def test_opaque_label_falls_back_to_linear_mean_when_no_cell_fits(self):
        draw = _label_draw(
            path=OPAQUE_PATH,
            tiling=(1.0, 1.0),
            uv_transform=((0.0, 5000.0), (0.0, 5000.0)),
        )
        body, cabin, sheets = _read_with([draw], {OPAQUE_PATH: OPAQUE_SRGB})
        self.assertEqual(body["interior"].subsections[0].material, "interior")
        self.assertEqual(cabin["interior"].subsections[0].material, "interior")
        self.assertNotIn((0, 255, 0), sheets.cells)
        expected = fh4_sheets._label_mean_rgb(fh4_sheets._decode_label_t17(OPAQUE_SRGB), cutout=False)
        self.assertIn(expected, sheets.cells)

    def test_symbols_embossed_uses_active_t17_not_inactive_t16_and_coexists_with_t16_sibling(self):
        active = _label_draw(slot="symbols_embossed", path=LABEL_PATH, t16_path=T16_PATH)
        sibling = _label_draw(slot="symbols_embossed", path=LABEL_PATH, t16_path=T16_PATH)
        sibling[1].materials[0].params.parameters[S.HEATER_USE_DIFFUSE].value = False

        body, cabin, sheets = _read_with([active, sibling], {LABEL_PATH: CUTOUT_SRGB, T16_PATH: T16_BC4})

        # Active draw uses t17 in DriverEye (CABIN_BADGES) and t17 in exterior ART sub-cell.
        self.assertEqual([s.material for s in body["interior"].subsections], ["cockpit_badge", "cockpit_badge"])
        self.assertEqual([s.material for s in cabin["interior"].subsections], [fm.CABIN_BADGES, "cockpit_badge"])
        self.assertEqual(sheets.counts["symbols_embossed"], 2)
        # Exterior ART sub-cell for active draw carries colored t17 (200, 100, 40), not white t16.
        _, ax, ay, aw, _ah = fh4.ART["symbols_embossed"]
        sub_w = aw // 2
        active_im = sheets.images[ax, ay]
        sibling_im = sheets.images[ax + sub_w, ay]
        # Exterior ART sub-cell for active draw carries colored t17 (~200, 100, 40), not white t16.
        r, g, b, a = active_im.getpixel((sub_w - 1, 0))
        self.assertLessEqual(abs(r - 200), 1)
        self.assertEqual((g, b, a), (100, 40, 254))
        # Sibling (HEATER_USE_DIFFUSE=False) keeps its legacy white t16 opacity mask.
        self.assertEqual(sibling_im.getpixel((0, 0)), (255, 255, 255, 255))
        self.assertEqual(sibling_im.getpixel((sub_w - 1, 0))[3], 0)

    def test_symbols_embossed_fails_closed_to_t16_when_t17_missing(self):
        draw = _label_draw(slot="symbols_embossed", path=LABEL_PATH, t16_path=T16_PATH)
        body, cabin, sheets = _read_with([draw], {T16_PATH: T16_BC4})
        self.assertEqual(body["interior"].subsections[0].material, "cockpit_badge")
        self.assertEqual(cabin["interior"].subsections[0].material, "cockpit_badge")
        self.assertIsNone(sheets.cabin_art)
        self.assertEqual(sheets.counts["symbols_embossed"], 1)

    def test_shared_t17_label_draws_merge_into_one_cabin_cell_and_skip_unused_exterior_swatch(self):
        first = _label_draw(groups=fh4.COCKPIT, uv=((0.0, 1.0), (0.5, 1.0), (0.0, 0.5)))
        second = _label_draw(groups=fh4.COCKPIT, uv=((0.5, 1.0), (1.0, 1.0), (0.5, 0.5)))
        body, cabin, sheets = _read_with([first, second], {LABEL_PATH: CUTOUT_SRGB})
        self.assertFalse(body)
        self.assertEqual(len(cabin["interior"].subsections), 2)
        self.assertEqual(sheets.cells, {})  # Driver-only labels allocate zero unused solid swatches.
        w, h, _ = sheets.cabin_art
        self.assertEqual((w, h), (64, 64))  # Both draws merged into one 64x64 cell.
        # Verify steering wheel draw keeps original vertex positions for fit_wheel.
        sw = _label_draw(part_name="steeringwheel", groups=fh4.EXTERIOR | fh4.COCKPIT)
        sw[1].meshes[0].name = "steeringWheel_a_LODS0"
        sw[1].skeleton.bones[0].name = "boneSteeringWheelSpindle"
        _, sw_cabin, _ = _read_with([sw], {LABEL_PATH: CUTOUT_SRGB})
        (sub,) = sw_cabin["steering_wheel"].subsections
        self.assertEqual(sub.material, fm.CABIN_BADGES)
        self.assertFalse(getattr(sub, "driver_only_overlay", False))
        # Ensure pool arrays remain valid.
        self.assertEqual(len(carbin.pool_arrays(sw_cabin["steering_wheel"].lod0_vertices)[0]), 3)

    def test_grouped_packing_with_mixed_tile_shapes_uses_identity_not_array_equality(self):
        # Regression: mixing an unshared Cat 2 tile of a different shape with two
        # shared label draws must never compare _Group dataclass numpy arrays.
        cat2_mesh, lbl_a, lbl_b = object(), object(), object()
        cat2_tile = fh4_badge_bake.BadgeBake(np.full((8, 16, 4), 255, np.uint8), (1.0, 1.0), True, False)
        lbl_tile = fh4_badge_bake.BadgeBake(np.full((4, 8, 4), 200, np.uint8), (1.0, 1.0), True, False)
        uv_a = np.array([(0.0, 0.0), (0.5, 0.0), (0.0, 0.5)])
        uv_b = np.array([(0.5, 0.0), (1.0, 0.0), (0.5, 0.5)])
        art, routes = fh4_sheets._pack_badges(
            [(cat2_mesh, cat2_tile, uv_a), (lbl_a, lbl_tile, uv_a), (lbl_b, lbl_tile, uv_b)],
            shared={id(lbl_a): "lbl", id(lbl_b): "lbl"},
        )
        self.assertIsNotNone(art)
        self.assertEqual(set(routes), {id(cat2_mesh), id(lbl_a), id(lbl_b)})

    def test_symbols_slot_without_diffuse_key_does_not_claim_art_slot(self):
        # VOL_242Turbo_83 doorjamblf uses slot="symbols" on int_ch1_normdiffuseopacity
        # without DIFFUSE (2165207588): must not split ART["symbols"] owned by int_symbols.
        draw = _label_draw(kind="Doors", part_name="doorjamblf", slot="symbols")
        body, cabin, sheets = _read_with([draw], {LABEL_PATH: CUTOUT_SRGB})
        self.assertEqual(body["body"].subsections[0].material, "dsf_trim_art")
        self.assertEqual(cabin["body"].subsections[0].material, fm.CABIN_BADGES)
        self.assertNotIn("symbols", sheets.counts)
        self.assertFalse(sheets.label_art)
        self.assertNotIn((0, 255, 0), sheets.cells)
        self.assertIn((200, 100, 40), sheets.cells)


if __name__ == "__main__":
    unittest.main()
