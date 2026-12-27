"""Synthetic CarLightScenario inputs. No installed media or reader required."""

import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np
from tests.test_fh4_emblems import badge_diffuse_mat, badge_metal_mat, bc7, clc_badge, constant_badge, rgba8_dds

from dsfforza.convert import decals, paint
from dsfforza.convert import fh4_badge_bake as b
from dsfforza.convert import fh4_emblems as em
from dsfforza.convert import fh4_ext_badges as ext
from dsfforza.formats import dds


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


def _draw(mat, uv=((0, 1), (1, 1), (0, 0))):
    model = Obj(uvs=[np.asarray(uv, dtype=float)])
    model.process_mesh = lambda _: (None, [(0, 1, 2)], np.zeros((3, 3)), np.ones((3, 3)), 0, None)
    return ext.BadgeDraw("Trunk", "trunkbadge", model, object(), mat)


def _plan(*draws):
    return ext.plan_exterior_badges(
        draws, Obj(resolve=str.lower), {"Texture": Obj(from_path=lambda path: Obj(buffer=_load(path)))}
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
        mat.params.shader_name = "badge_unverified"
        self.assertFalse(ext.is_exterior_badge("Trunk", "trunkbadge", mat))

    def test_uv_orientation_padding_sharing_and_isolation(self):
        a, c = _draw(clc_badge()), _draw(clc_badge())
        original = a.model.uvs[0].copy()
        plan = _plan(a, c)
        self.assertEqual(len(plan.cells), 1)
        self.assertEqual(plan.rgba.shape, (2048, 2048, 4))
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

    def test_strict_source_and_scaled_uv_bounds(self):
        mat = badge_metal_mat()
        mat.params.parameters[em.BADGE_NORMAL_TILING].value = (2, 1)
        draws = [_draw(mat, [(0, 0), (u, 0), (0, 1)]) for u in (0.5, 0.500001, -1e-12, 1.000001, np.inf, np.nan)]
        plan = _plan(*draws)
        self.assertEqual(list(plan.routes), [id(draws[0].mesh)])
        self.assertEqual(len(plan.rejected), 5)
        self.assertIn("tiled", plan.rejected[id(draws[1].mesh)])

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
