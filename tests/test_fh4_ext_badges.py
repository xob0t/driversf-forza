"""Synthetic CarLightScenario inputs. No installed media or reader required."""

import struct
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np
from tests.test_fh4_emblems import badge_diffuse_mat, badge_metal_mat, bc7, clc_badge, constant_badge, rgba8_dds

from dsfforza.convert import decals, fh4, paint
from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import fh4_badge_bake as b
from dsfforza.convert import fh4_emblems as em
from dsfforza.convert import fh4_ext_badges as ext
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4.lids import LidSection
from dsfforza.convert.forza2dsf import vertices
from dsfforza.formats import carbin, dds


def _dds(fmt, blocks):
    return dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0) + blocks


def _mask(left=0, right=255):
    return _dds(em.BC4, bytes([left]) * 8 + bytes([right]) * 8)


def _ink(d, f):
    bias = decals.spec("wheel_emblem", {}).gloss[2]
    r = np.broadcast_to(np.array(d) * (1 - np.array(f)) + f, (3,))
    return tuple(round(255 * paint.linear_to_srgb(np.clip((x - bias) / (1 - bias), 0, 1))) for x in r)


def _load(path):
    return rgba8_dds() if "_nrml" in path else _mask()


class BadgePixels(unittest.TestCase):
    def test_honda_separate_mask_and_clc_ramp(self):
        mat = clc_badge()

        def load(path):
            return rgba8_dds(alphas=np.array([0, 76, 77, 127, 128, 178, 179, 255])) if "_nrml" in path else _mask()

        tile = b.bake_badge(mat, load)
        self.assertTrue(tile.is_cutout)
        np.testing.assert_array_equal(tile.rgba[0, :, 3], [0, 0, 1, 126, 129, 254, 255, 255])
        self.assertEqual(tuple(tile.rgba[0, 0, :3]), _ink(0, (0.55, 0.56, 0.55)))
        self.assertEqual(tuple(tile.rgba[0, 7, :3]), _ink((0.5776, 0, 0), 0.04))

    def test_clc_mapped_alpha_and_disabled_lerp(self):
        mat = clc_badge()
        f = mat.params.parameters
        f[em.CLC_DIFFUSE_MAP].value = True
        f[em.BADGE_DIFFUSE_MAP] = Obj(path="diff")
        f[em.CLC_OPACITY].value = False
        del f[em.CLC_MASK], f[em.BADGE_NORMAL_MAP]
        for enabled in (True, False):
            f[em.CLC_LERP].value = enabled
            tile = b.bake_badge(mat, lambda _: bc7(alphas=(0, 254)))
            self.assertFalse(tile.is_cutout)
            expected = _ink(0, (0.55, 0.56, 0.55)) if enabled else _ink((0.75, 0, 0), 0.04)
            self.assertEqual(tuple(tile.rgba[0, 0]), (*expected, 255))

    def test_two_metals_mapped_diffuse_does_not_supply_weight(self):
        mat = clc_badge()
        mat.params.shader_name = b.TWO
        f = mat.params.parameters
        del f[em.CLC_LERP]
        f[em.CLC_DIFFUSE_MAP].value = True
        f[em.BADGE_DIFFUSE_MAP] = Obj(path="diff")
        f[b.SECOND] = Obj(path="second")
        f[b.SECOND_SCALE] = Obj(value=(1, 1))
        f[b.METAL] = Obj(value=(0.3, 0.2, 0.1, 1))
        maps = {"second": _mask(), "diff": bc7(alphas=(0, 0))}
        tile = b.bake_badge(mat, lambda path: maps.get(path) or _load(path))
        self.assertEqual(tuple(tile.rgba[0, 0]), (*_ink(0, (0.3, 0.2, 0.1)), 0))
        self.assertEqual(tuple(tile.rgba[0, 7]), (*_ink((0.75, 0.02, 0.02), 0.04), 255))

    def test_ch1_transfer_function_and_independent_coverage(self):
        for shader in (b.NORMAL, b.DNU, b.GLOSS):
            mat = badge_diffuse_mat()
            mat.params.shader_name = shader
            f = mat.params.parameters
            if shader == b.GLOSS:
                f[em.OPACITY] = Obj(path="opacity")
                f[em.TILING] = Obj(value=(1, 1))
            for fmt in (98, 99):
                data = bc7(fmt, rgb=(128, 254, 0), alphas=(0, 0))
                tile = b.bake_badge(
                    mat, lambda p, data=data, f=f: data if p == f[em.BADGE_DIFFUSE_MAP].path else _load(p)
                )
                red = 128 / 255 if fmt == 98 else paint.srgb_to_linear(128 / 255)
                self.assertEqual(tuple(tile.rgba[0, -1]), (*_ink((red, 0.75, 0.02), 0.5), 255))
                self.assertEqual(tile.rgba[0, 0, 3], 0)

    def test_rtint_constant_branch_tints_low_endpoint_and_weights_diffuse(self):
        mat = constant_badge()
        mat.params.shader_name = b.RTINT
        mat.params.parameters[em.COLOUR].value = (0.5, 0.25, 1, 1)
        tile = b.bake_badge(mat, _load)
        self.assertEqual(tuple(tile.rgba[0, 0, :3]), _ink(0, (0.25, 0.125, 0.5)))
        self.assertEqual(tuple(tile.rgba[0, 7, :3]), _ink((0.007, 0.25, 0.9), 0.04))

    def test_rtint_without_lerp_needs_neither_tint_map_nor_constant(self):
        mat = constant_badge()
        mat.params.shader_name = b.RTINT
        fields = mat.params.parameters
        fields[em.LERP].value = False
        fields[em.DIFFUSE_MAP].value = True
        del fields[em.COLOUR]
        tile = b.bake_badge(mat, _load)
        self.assertEqual(tuple(tile.rgba[0, 0, :3]), _ink(0, 0.04))
        self.assertEqual(tuple(tile.rgba[0, 7, :3]), _ink((0.007, 0.25, 0.9), 0.04))

    def test_pony_and_tint_alpha(self):
        mat = constant_badge()
        mat.params.shader_name = b.LOCAL
        f = mat.params.parameters
        f[em.LERP].value = False
        f[em.MULTIPLIER].value = (0.913183, 0.921494, 0.924524, 1)
        self.assertEqual(tuple(b.bake_badge(mat, _load).rgba[0, 7]), (244, 245, 246, 255))
        f[em.LERP].value = True
        f[em.DIFFUSE_MAP].value = True
        f[b.TINT] = Obj(path="tint")
        f[b.TINT_SCALE] = Obj(value=(1, 1))
        del f[em.GLOSS]
        tile = b.bake_badge(mat, lambda p: bc7(98, alphas=(0, 0)) if p == "tint" else _load(p))
        self.assertEqual(tuple(tile.rgba[0, 7]), (*_ink(0, 0.5), 255))

    def test_simplemetal_and_bc5_missing_alpha(self):
        for metal in (True, False):
            tile = b.bake_badge(badge_metal_mat(metal=metal), lambda _: _dds(em.BC5, bytes(32)))
            self.assertFalse(tile.is_cutout)
            expected = _ink(0, (0.5, 0.25, 0)) if metal else _ink((0.25, 0.5, 0), 0.04)
            self.assertEqual(tuple(tile.rgba[0, 0]), (*expected, 255))

    def test_srgb_rgba_and_bc1_tints(self):
        for data, red in (
            (_dds(29, bytes([128, 0, 0, 255]) * 32), paint.srgb_to_linear(128 / 255)),
            (_dds(72, struct.pack("<HHI", 0xF800, 0, 0) * 2), 1),
        ):
            mat = badge_diffuse_mat(lerp=False, cutout=False)
            tile = b.bake_badge(mat, lambda _, data=data: data)
            self.assertEqual(tuple(tile.rgba[0, 0]), (*_ink((min(0.75, red), 0.02, 0.02), 0.04), 255))

    def test_signed_gloss_preserves_negative_red_and_default_channels(self):
        # BC4_SNORM endpoints -128 and +127, index zero throughout each block.
        data = _dds(81, bytes([128, 127]) + bytes(6) + bytes([127, 128]) + bytes(6))
        rgba, _ = b._decode(data)
        np.testing.assert_array_equal(rgba[0, [0, 7]], [(-1, 0, 0, 1), (1, 0, 0, 1)])
        mat = constant_badge()
        mat.params.shader_name = b.LOCAL
        tile = b.bake_badge(mat, lambda p: data if p == mat.params.parameters[em.GLOSS].path else _load(p))
        self.assertEqual(tuple(tile.rgba[0, -1, :3]), _ink(0, 0.04))

    def test_invalid_active_inputs_fail_closed(self):
        mat = badge_diffuse_mat()
        for data in (None, b"", bc7(77), bc7()[:-1]):
            with self.assertRaises(b.UnsupportedBadgeError):
                b.bake_badge(mat, lambda _, data=data: data)
        f = mat.params.parameters
        for scale in ((0, 1), (np.nan, 1), (1, 2)):
            f[em.BADGE_NORMAL_TILING].value = scale
            with self.assertRaises(b.UnsupportedBadgeError):
                b.bake_badge(mat, lambda _: bc7())
        del f[em.LERP]
        with self.assertRaises(b.UnsupportedBadgeError):
            b.bake_badge(mat, lambda _: bc7())

    def test_mixed_resolution_taps_in_linear_space(self):
        mat = clc_badge()
        f = mat.params.parameters
        f[em.CLC_DIFFUSE_MAP].value = True
        f[em.BADGE_DIFFUSE_MAP] = Obj(path="diff")
        # Four coverage texels and eight diffuse texels. The first and
        # last coverage samples clamp. The two centre taps straddle the step.
        tile = b.bake_badge(mat, lambda p: bc7() if p == "diff" else rgba8_dds(w=4))
        np.testing.assert_array_equal(tile.rgba[0, :, 3], [0, 0, 0, 0, 255, 255, 255, 255])
        mat = badge_diffuse_mat(lerp=False)
        tile = b.bake_badge(mat, lambda p: rgba8_dds(w=4) if "_nrml" in p else bc7())
        np.testing.assert_array_equal(tile.rgba[0, :, 3], [64, 0, 0, 64, 191, 255, 255, 191])

    def test_opaque_constant_requires_no_maps(self):
        mat = constant_badge()
        f = mat.params.parameters
        f[em.LERP].value = f[em.USE_OPACITY].value = False
        tile = b.bake_badge(mat, self.fail)
        self.assertEqual(tile.rgba.shape, (1, 1, 4))
        self.assertFalse(tile.is_cutout)
        self.assertEqual(tuple(tile.rgba[0, 0]), (*_ink((0.007, 0.25, 0.9), 0.04), 255))

    def test_zero_bias_and_active_paths(self):
        mat = clc_badge()
        default_tile = b.bake_badge(mat, _load)
        zero_tile = b.bake_badge(mat, _load, bias=0.0)
        self.assertEqual(
            tuple(zero_tile.rgba[0, 0, :3]),
            tuple(round(255 * paint.linear_to_srgb(c)) for c in (0.55, 0.56, 0.55)),
        )
        self.assertEqual(tuple(default_tile.rgba[0, 0, :3]), _ink(0, (0.55, 0.56, 0.55)))
        np.testing.assert_array_equal(zero_tile.rgba[..., 3], default_tile.rgba[..., 3])
        self.assertEqual(
            set(b.active_paths(mat)),
            {mat.params.parameters[em.CLC_MASK].path, mat.params.parameters[em.BADGE_NORMAL_MAP].path},
        )
        mat.params.parameters[em.CLC_OPACITY].value = False
        self.assertEqual(b.active_paths(mat), (mat.params.parameters[em.CLC_MASK].path,))


def _draw(mat, uv=((0, 1), (1, 1), (0, 0)), tris=((0, 1, 2),)):
    uv_arr = np.asarray(uv, dtype=float)
    model = Obj(uvs=[uv_arr])
    model.process_mesh = lambda _: (None, list(tris), np.zeros((len(uv_arr), 3)), np.ones((len(uv_arr), 3)), 0, None)
    return ext.BadgeDraw("Trunk", "trunkbadge", model, object(), mat)


def _plan(*draws, loader=_load):
    return ext.plan_exterior_badges(
        draws, Obj(resolve=str.lower), {"Texture": Obj(from_path=lambda path: Obj(buffer=loader(path)))}
    )


def _big_rgba_dds(w, h, rgba):
    return (
        dds.dds_header(w, h, 1, fourcc=b"DX10")
        + struct.pack("<5I", 28, 3, 0, 1, 0)
        + np.ascontiguousarray(rgba, np.uint8).tobytes()
    )


class BadgeAtlas(unittest.TestCase):
    def test_selector(self):
        mat = clc_badge()
        for kind, part in (
            ("Dash", "dash"),
            ("Doors", "doorcardlf"),
            ("Wheels", "rim"),
            ("Brakes", "caliper"),
            ("InteriorWindows", "glass"),
        ):
            self.assertFalse(ext.is_exterior_badge(kind, part, mat))
        self.assertTrue(ext.is_exterior_badge("Doors", "doorlfbadge", mat))
        mat.primary_paint = True
        self.assertFalse(ext.is_exterior_badge("Doors", "doorlfbadge", mat))
        mat.primary_paint = False
        mat.params.shader_name = "badge_unverified"
        self.assertFalse(ext.is_exterior_badge("Trunk", "trunkbadge", mat))

    def test_uv_orientation_padding_sharing_and_isolation(self):
        a, c = _draw(clc_badge()), _draw(clc_badge())
        original = a.model.uvs[0].copy()
        plan = _plan(a, c)
        self.assertEqual(len(plan.cells), 1)
        self.assertEqual(plan.rgba.shape, (64, 64, 4))
        route = plan.routes[id(a.mesh)]
        self.assertTrue(route.is_cutout)
        self.assertIs(route.cell, plan.routes[id(c.mesh)].cell)
        uv = route.uv * 2048
        np.testing.assert_array_equal(uv - uv[0], [(0, 0), (8, 0), (0, 4)])
        x, y = uv[0].astype(int)
        # CLC wraps chromatic samples and clamps normal alpha at the same edge.
        self.assertEqual(tuple(plan.rgba[y, x - 1]), (*plan.rgba[y, x + 7, :3], 0))
        self.assertEqual(plan.rgba[y, x + 8, 3], 255)
        np.testing.assert_array_equal(a.model.uvs[0], original)
        self.assertIsNone(_plan().rgba)
        self.assertEqual(_plan().routes, {})

    def test_nonfinite_and_oversized_uv_bounds(self):
        mat = badge_metal_mat()
        mat.params.parameters[em.BADGE_NORMAL_TILING].value = (2, 1)
        draws = [_draw(mat, [(0, 0), (u, 0), (0, 1)]) for u in (0.5, 0.500001, -1e-12, 1.000001, np.inf, np.nan)]
        plan = _plan(*draws)
        self.assertEqual(set(plan.routes), {id(d.mesh) for d in draws[:4]})
        self.assertEqual(set(plan.rejected), {id(draws[4].mesh), id(draws[5].mesh)})
        self.assertEqual(plan.rejected[id(draws[4].mesh)], "nonfinite UV")

    def test_pure_wrap_shifted_single_and_multi_island(self):
        # badge_ch1difnormglossao is pure LinearWrap (clamp_alpha=False).
        mat = badge_diffuse_mat(lerp=False)
        # Single island shifted by (+3, -2) in VS UV space (V is flipped by decoder: 1 - v).
        # VS UVs: (3.125, -1.75), (3.875, -1.75), (3.125, -1.25) -> shift (3, -2) -> (0.125, 0.25) .. (0.875, 0.75)
        single = _draw(mat, [(3.125, 1 - (-1.75)), (3.875, 1 - (-1.75)), (3.125, 1 - (-1.25))])
        # Two disconnected islands shifted by (+2, 0) and (-4, +5) in VS UV space.
        multi_uv = [
            (2.25, 1 - 0.25),
            (2.75, 1 - 0.25),
            (2.25, 1 - 0.75),
            (-3.75, 1 - 5.25),
            (-3.25, 1 - 5.25),
            (-3.75, 1 - 5.75),
        ]
        multi = _draw(mat, multi_uv, tris=[(0, 1, 2), (3, 4, 5)])
        plan = _plan(single, multi)
        self.assertEqual(len(plan.cells), 1)
        self.assertEqual(plan.rejected, {})
        # Zero vertex count change; islands align to identical fractional texels.
        r_single = plan.routes[id(single.mesh)]
        r_multi = plan.routes[id(multi.mesh)]
        self.assertEqual(len(r_single.uv), 3)
        self.assertEqual(len(r_multi.uv), 6)
        uv_s = r_single.uv * ext.SIZE
        uv_m = r_multi.uv * ext.SIZE
        # Island 0 and island 1 both map to VS UV (0.25, 0.25), (0.75, 0.25), (0.25, 0.75).
        np.testing.assert_allclose(uv_m[:3], uv_m[3:])
        np.testing.assert_allclose(uv_m[0] - uv_s[0], (1.0, 0.0))  # (0.25 - 0.125) * 8 = 1.0 texel

    def test_pure_wrap_seam_crossing_and_margin_overshoot(self):
        # 512x128 tile like Civic TypeR_004 with distinct RGB and alpha per edge.
        w, h = 512, 128
        rgba = np.zeros((h, w, 4), np.uint8)
        rgba[:, :, 0] = np.arange(w, dtype=np.uint16) % 251
        rgba[:, :, 1] = (np.arange(h, dtype=np.uint16)[:, None] * 2) % 251
        rgba[:, :, 2] = 77
        rgba[:, :, 3] = np.where((np.arange(h)[:, None] + np.arange(w)) % 2 == 0, 255, 0)
        tex = _big_rgba_dds(w, h, rgba)
        mat = badge_diffuse_mat(lerp=False)
        # Seam-crossing VS V in [-0.0844, 1.0062] (span ~1.0906) and U in [0.0, 1.0019].
        vs_uv = np.array([(0.0, -0.0844), (1.0019, -0.0844), (0.0, 1.0062), (1.0019, 1.0062)])
        blender_uv = np.column_stack((vs_uv[:, 0], 1.0 - vs_uv[:, 1]))
        draw = _draw(mat, blender_uv, tris=[(0, 1, 2), (1, 3, 2)])
        plan = _plan(draw, loader=lambda _: tex)
        self.assertEqual(len(plan.cells), 1)
        cell = plan.cells[0]
        self.assertEqual(cell.width % 32, 0)
        self.assertEqual(cell.height % 32, 0)
        # Wrapped RGB and alpha texels match modulo (W, H) at negative V and U >= W.
        route = plan.routes[id(draw.mesh)]
        px = route.uv * ext.SIZE
        # Verify binary16 UV rounding error <= 0.5 texel on the packed DDS dimensions.
        aw, ah = plan.rgba.shape[1], plan.rgba.shape[0]
        dds_uv = px / (aw, ah)
        f16_err = np.abs(dds_uv.astype(np.float16).astype(float) - dds_uv) * (aw, ah)
        self.assertLessEqual(float(f16_err.max()), 0.5)
        # Check wrapped texel sample at v = -1 (maps to h - 1) and u = w (maps to 0).
        origin = np.rint(px[0] - vs_uv[0] * (w, h)).astype(int)
        np.testing.assert_array_equal(plan.rgba[origin[1] - 1, origin[0]], plan.rgba[origin[1] + h - 1, origin[0]])
        np.testing.assert_array_equal(plan.rgba[origin[1], origin[0] + w], plan.rgba[origin[1], origin[0]])

    def test_hybrid_clamp_alpha_no_shift_and_disjoint_split(self):
        # CLC cutout has clamp_alpha=True and is_cutout=True: UVs must NOT shift,
        # alpha clamps to [0, H-1]/[0, W-1] while RGB wraps, and far-disjoint draws
        # split into separate cells without bloating sibling [0, 1] cells.
        mat = clc_badge()
        base = _draw(mat, [(0, 1), (1, 1), (0, 0)])
        far_a = _draw(mat, [(20.0, 1), (21.0, 1), (20.0, 0)])
        far_b = _draw(mat, [(20.0, 1), (21.0, 1), (20.0, 0)])
        plan = _plan(base, far_a, far_b)
        self.assertEqual(len(plan.cells), 2)
        r_base = plan.routes[id(base.mesh)]
        r_far_a = plan.routes[id(far_a.mesh)]
        r_far_b = plan.routes[id(far_b.mesh)]
        self.assertIsNot(r_base.cell, r_far_a.cell)
        self.assertIs(r_far_a.cell, r_far_b.cell)
        self.assertEqual((r_base.cell.width, r_base.cell.height), (64, 64))
        self.assertEqual((r_far_a.cell.width, r_far_a.cell.height), (64, 64))
        # On the far cell (u in [160, 168]), every column > 7 clamps alpha to source[:, 7, 3] = 255
        # while RGB still wraps modulo 8.
        fx, fy = (r_far_a.uv[0] * ext.SIZE).astype(int)
        bx, by = (r_base.uv[0] * ext.SIZE).astype(int)
        self.assertEqual(plan.rgba[fy, fx, 3], 255)
        self.assertEqual(plan.rgba[by, bx, 3], 0)
        np.testing.assert_array_equal(plan.rgba[fy, fx, :3], plan.rgba[by, bx, :3])
        # Opaque CLC (is_cutout=False) has constant alpha=255 so it DOES wrap-shift and share one cell.
        opaque = clc_badge()
        opaque.params.parameters[em.CLC_OPACITY].value = False
        o_base = _draw(opaque, [(0, 1), (1, 1), (0, 0)])
        o_far = _draw(opaque, [(20.0, 1), (21.0, 1), (20.0, 0)])
        o_plan = _plan(o_base, o_far)
        self.assertEqual(len(o_plan.cells), 1)

    def test_oversized_tiled_draw_rejected_without_poisoning_sibling(self):
        mat = badge_diffuse_mat(lerp=False)
        # One huge tiled draw (u spans 0..3000, exceeding SIZE=2048 even at 1x1) and one normal [0, 1] sibling.
        huge = _draw(mat, [(0.0, 1.0), (3000.0, 1.0), (0.0, 0.0)])
        good = _draw(mat, [(0.0, 1.0), (1.0, 1.0), (0.0, 0.0)])
        plan = _plan(huge, good)
        self.assertEqual(list(plan.routes), [id(good.mesh)])
        self.assertEqual(plan.rejected, {id(huge.mesh): "cell exceeds atlas"})

    def test_minimal_po2_packing_prefers_1024x512_over_2048x512(self):
        # Four cells of sizes (640, 320), (640, 192), (384, 320), (384, 192):
        # Packing directly into 2048x2048 lays all four along y=0 (2048x512 cropped);
        # minimal-Po2 packing stacks them into 1024x512 (half the area).
        cell_specs = [(576, 256, 10), (576, 128, 20), (320, 256, 30), (320, 128, 40)]
        textures = {}
        draws = []
        for idx, (w, h, shade) in enumerate(cell_specs):
            path = f"tile_{idx}"
            rgba = np.full((h, w, 4), (shade, shade + 10, shade + 20, 255), np.uint8)
            textures[path] = _big_rgba_dds(w, h, rgba)
            mat = badge_diffuse_mat(lerp=False, cutout=False)
            mat.params.parameters[em.BADGE_DIFFUSE_MAP] = Obj(path=path)
            draws.append(_draw(mat))
        plan = _plan(*draws, loader=textures.__getitem__)
        self.assertEqual(len(plan.cells), 4)
        self.assertEqual(
            sorted((c.width, c.height) for c in plan.cells), [(384, 192), (384, 320), (640, 192), (640, 320)]
        )
        self.assertEqual(plan.rgba.shape, (512, 1024, 4))
        blob = plan.texture()
        h, w = struct.unpack_from("<II", blob, 12)
        self.assertEqual((w, h), (1024, 512))
        self.assertTrue(struct.unpack_from("<I", blob, 108)[0] & 0x8000)

    def test_capacity_rejects_whole_cell(self):
        a, c = _draw(clc_badge()), _draw(badge_metal_mat())
        with patch.object(ext, "SIZE", 64):
            plan = _plan(a, c)
        self.assertEqual(len(plan.routes), 1)
        self.assertEqual(plan.rejected, {id(c.mesh): "atlas capacity"})
        self.assertEqual(plan.rgba.shape, (64, 64, 4))

    def test_missing_input_only_rejects_its_draw(self):
        a, c = _draw(clc_badge()), _draw(badge_metal_mat())
        del a.mat.params.parameters[em.CLC_MASK]
        plan = _plan(a, c)
        self.assertEqual(list(plan.routes), [id(c.mesh)])
        self.assertEqual(list(plan.rejected), [id(a.mesh)])


def _part(kind, slot, *, opaque=False, outside=False, groups=fh4.EXTERIOR):
    mat = clc_badge()
    mat.name = slot
    mat.params.parameters[em.CLC_OPACITY].value = not opaque
    model = _draw(mat).model
    if outside:
        model.uvs[0][0, 0] = np.nan
    model.draw_groups = groups
    model.materials = [mat]
    model.skeleton = Obj(bones=[Obj(name="bone" + kind, transform=np.eye(4))])
    model.attachment = (0, kind + "_a.modelbin")
    model.meshes = [
        Obj(
            name=kind + "Badge_a",
            material_id=0,
            render_pass=0x11,
            levels_of_detail=2 | 8,  # LODS0 and LOD2
            skinning_elements_count=0,
            bone_index=0,
        )
    ]
    return kind, model, 2 | 8, 0, False


def _read(*models):
    scene = Obj(part_wheels=Obj(models=[]))
    sheets = fh4.Sheets({"Texture": Obj(from_path=lambda path: Obj(buffer=_load(path)))})
    sections, cabin = {}, {}
    with (
        patch.object(fh4.parts, "models", return_value=models),
        patch.object(fh4.sheets, "swatch", return_value=(10, 20, 30)),
    ):
        fh4.read_parts(
            Obj(resolve=str.lower),
            scene,
            (None, 1),
            None,
            sheets,
            sections,
            cabin,
            {},
            has_clips=False,
            hidden=(),
            inputs={},
        )
    sheets.finish()
    return sections, cabin, sheets.raw


class CabinBadges(unittest.TestCase):
    def test_driver_only_spindle_badge_uses_own_texture_and_keeps_exterior_chrome(self):
        item = _part("Dash", "chrome", groups=fh4.EXTERIOR | fh4.COCKPIT)
        model = item[1]
        model.meshes[0].name = "steeringWheelBadge_a_LODS0"
        model.attachment = (0, "steeringColumn_a.modelbin")
        model.skeleton.bones[0].name = "boneSteeringWheelSpindle"
        with patch.object(fh4.parts, "detached_dash", return_value=False):
            body, cabin, sheets = _read(item)
            model.draw_groups = fh4.EXTERIOR
            exterior, _, original = _read(item)
        self.assertEqual(sheets.rgba, original)
        self.assertEqual(sheets.lights, original)
        self.assertEqual(body.keys(), exterior.keys())
        wheel = body["steering_wheel"]
        self.assertEqual([sub.material for sub in wheel.subsections], ["chrome", "chrome"])
        for a, b0 in zip(
            carbin.pool_arrays(wheel.lod_vertices), carbin.pool_arrays(exterior[wheel.name].lod_vertices), strict=True
        ):
            np.testing.assert_array_equal(a, b0)
        self.assertEqual(set(cabin), {"steering_wheel"})
        (sub,) = cabin[wheel.name].subsections
        self.assertEqual((sub.lod, sub.material), (0, fm.CABIN_BADGES))
        folder = Path("synthetic")
        with fm.scene_atlas(folder, fh4.SIZE, fh4.SIZE, sheets):
            plan = decals.plan_cockpit(
                folder,
                cabin.values(),
                atlases=fm.AtlasCache(folder),
                classifier=fm.classify_cockpit,
                outside=lambda section: fm.is_cockpit_exterior(section.name),
                settings={},
            )
        self.assertIn(id(sub), plan.routes)
        self.assertEqual(set(plan.textures), {fm.CABIN_BADGES})
        self.assertTrue(struct.unpack_from("<I", plan.textures[fm.CABIN_BADGES], 108)[0] & 0x8000)

    def test_restored_spindle_overlay_rotates_without_adding_wheel_fit_points(self):
        from dsfforza.convert.cockpit import geometry

        hub = _part("Dash", "gls_clear", groups=fh4.EXTERIOR | fh4.COCKPIT)
        rim = _part("Dash", "interior", groups=fh4.EXTERIOR | fh4.COCKPIT)
        rim[1].materials[0].params.shader_name = "int_simple"
        for _, model, *_ in (hub, rim):
            model.meshes[0].name = "steeringWheel_a_LODS0"
        with patch.object(fh4.parts, "detached_dash", return_value=False):
            body, cabin, _ = _read(hub, rim)
        wheel = cabin["steering_wheel"]
        self.assertEqual([sub.material for sub in wheel.subsections], [fm.CABIN_BADGES, "interior"])
        self.assertEqual(len(body["steering_wheel"].subsections), 2)
        self.assertEqual(len(geometry.section_points(wheel)), 6)
        self.assertEqual(len(geometry.section_points(wheel, wheel_fit=True)), 3)

    def test_door_card_wraps_rgb_and_clamps_coverage_with_zero_bias(self):
        item = _part("Doors", "gls_clear", groups=fh4.EXTERIOR | fh4.COCKPIT)
        model = item[1]
        model.meshes[0].name = "doorCardLF_a_LODS0"
        model.uvs[0][:] = [(-1 / 16, 0.875), (17 / 16, 0.875), (1 / 16, 0.125)]
        body, cabin, sheets = _read(item)
        self.assertFalse(body)
        (sub,) = cabin["interior"].subsections
        w, h, data = sheets.cabin_badges
        xy = (decals.source_uv(cabin["interior"], sub)[0] * (w, h)).astype(int)
        rgba = np.frombuffer(data, np.uint8).reshape(h, w, 4)[xy[:, 1], xy[:, 0]]
        tile = b.bake_badge(model.materials[0], _load, bias=0.0)
        np.testing.assert_array_equal(rgba[:, :3], tile.rgba[0, [7, 0, 0], :3])
        np.testing.assert_array_equal(rgba[:, 3], [0, 255, 0])

    def test_wrap_translation_is_constant_per_triangle_even_at_a_shared_vertex(self):
        draw = _draw(constant_badge(), uv=((0.95, 1), (1.25, 1), (1.1, 0), (0.1, 0)), tris=((0, 1, 2), (0, 2, 3)))
        tile = b.bake_badge(draw.mat, _load)
        uv = fh4.sheets._badge_uv(draw.model, draw.mesh, tile)
        np.testing.assert_allclose(uv[:, 0], [-0.05, 0.25, 0.1, 0.95, 1.1, 0.1])
        np.testing.assert_array_equal(uv[:, 1], [0, 0, 1, 0, 1, 1])

    def test_oversized_stitch_uses_next_mip_without_shrinking_hub(self):
        stitch, hub = object(), object()
        tile = b.bake_badge(clc_badge(), _load)
        uv = np.array([(0, 0), (1, 0), (0, 1)])
        # 300 periods at 8 pixels each exceed the 2048-wide sheet.
        (w, h, _), routes = fh4.sheets._pack_badges([(stitch, tile, uv * (300, 1)), (hub, tile, uv)])
        for mesh, span in ((stitch, (1200, 2)), (hub, (8, 4))):
            xy = routes[id(mesh)] * (w, h)
            np.testing.assert_allclose(xy - xy[0], uv * span)

    def test_invalid_badge_retains_original_swatch(self):
        item = _part("Seats", "seat", outside=True, groups=fh4.EXTERIOR | fh4.COCKPIT)
        _, cabin, raw = _read(item)
        self.assertIsInstance(raw, bytes)
        self.assertEqual(cabin["interior"].subsections[0].material, "interior")


class DrivingBadges(unittest.TestCase):
    def test_shared_draw_preserves_driver_role_and_original_panel_binding(self):
        body, cabin, sheets = _read(
            _part("Trunk", "carpaint", groups=fh4.EXTERIOR | fh4.COCKPIT),
            _part("BumperF", "backfacingGeo", groups=fh4.EXTERIOR | fh4.COCKPIT),
            _part("BumperR", "gls_clear", outside=True),
            _part("Hood", "blackGlass", opaque=True),
        )
        self.assertEqual(set(body), {"body", "bumperFa"})
        self.assertEqual(set(cabin), {"body"})
        self.assertEqual([(s.material, s.lod) for s in cabin["body"].subsections], [("body_fh4", 0)])
        uv0, uv1 = carbin.pool_arrays(cabin["body"].lod0_vertices)[2:4]
        np.testing.assert_array_equal(uv0, uv1)
        self.assertFalse(np.all(uv0 == 0.5))
        self.assertIsInstance(sheets, ext.BadgeSheets)
        self.assertIs(sheets.rgba, sheets.lights)
        self.assertEqual(
            [(s.material, s.lod) for s in body["bumperFa"].subsections], [(ext.CUTOUT, 1), (ext.CUTOUT, 2)]
        )
        self.assertEqual(
            [(s.lid_bind[0], s.material, s.lod) for s in body["body"].subsections if isinstance(s, LidSection)],
            [("trunk", ext.CUTOUT, 1), ("trunk", ext.CUTOUT, 2), ("hood", ext.OPAQUE, 1), ("hood", ext.OPAQUE, 2)],
        )

    def test_cropped_shared_dds_and_final_indices(self):
        body, _, sheets = _read(_part("BumperF", "chrome"), _part("BumperR", "carpaint", opaque=True))
        front = body["bumperFa"]
        original = front.subsections[0]
        front.subsections[0] = split = replace(original, indices=[2, 0, 1])
        plan = decals.Plan()
        folder = Path("synthetic")
        with fm.scene_atlas(folder, fh4.SIZE, fh4.SIZE, sheets):
            ext.bind(plan, body.values(), {1}, fm.scene_sheets(folder))
        self.assertEqual(set(plan.textures), {ext.FAMILY})
        self.assertTrue(struct.unpack_from("<I", plan.textures[ext.FAMILY], 108)[0] & 0x8000)
        h, w = struct.unpack_from("<II", sheets.badges, 12)
        self.assertLess(w * h, fh4.SIZE**2)
        self.assertEqual(len(sheets.badges), dds.dds_size(w, h, dds.DEFAULT_MIPS))
        self.assertEqual(set(plan.routes), {id(split), id(body["bumperRa"].subsections[0])})
        uv = plan.routes[id(split)].uv[0] * (w, h)
        np.testing.assert_array_equal(uv - uv[1], [(0, 4), (0, 0), (8, 0)])
        spec = decals.spec("wheel_emblem", {})
        self.assertEqual(plan.materials[ext.CUTOUT], (ext.FAMILY, spec))
        self.assertIn(ext.CUTOUT.split(".")[0], decals.CUTOUT)
        self.assertEqual(plan.materials[ext.OPAQUE], (ext.FAMILY, replace(spec, clip=-1)))
        unused = decals.Plan()
        ext.bind(unused, body.values(), {3}, sheets)
        self.assertEqual(unused, decals.Plan())

    def test_exterior_only_badges_skip_both_swatch_allocators(self):
        with patch.object(fh4.Sheets, "uv", side_effect=AssertionError("unused exterior swatch")):
            body, cabin, sheets = _read(_part("BumperF", "backfacingGeo"), _part("Hood", "gls_clear", opaque=True))
        self.assertFalse(cabin)
        folder = Path("synthetic")
        with fm.scene_atlas(folder, fh4.SIZE, fh4.SIZE, sheets):
            native = dm.Texturing(folder, native_decals=True).plan(body.values(), {1})
            fallback = dm.Texturing(folder).plan(body.values(), {1})
        self.assertEqual(set(native.solids), {("paint",)})
        self.assertTrue(any(key[0] == "swatch" for key in fallback.solids))

    def test_only_opaque_badges_occlude_sky(self):
        body, _, _ = _read(_part("BumperF", "chrome"), _part("Hood", "chrome", opaque=True))
        self.assertEqual(len(vertices.body_occluder_triangles([body["bumperFa"]])), 0)
        self.assertEqual(len(vertices.body_occluder_triangles([body["body"]])), 1)

    def test_misses_do_not_allocate_texture_or_restore_hidden_draws(self):
        body, _, raw = _read(_part("BumperF", "chrome", outside=True), _part("BumperR", "backfacingGeo", outside=True))
        self.assertIsInstance(raw, bytes)
        self.assertEqual(list(body), ["bumperFa"])
        self.assertEqual([s.material for s in body["bumperFa"].subsections], ["chrome", "chrome"])
