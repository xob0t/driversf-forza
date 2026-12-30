"""Synthetic coverage, paint, depth and package checks for exterior Forza artwork."""

from __future__ import annotations

import io
import re
import struct
import unittest
from dataclasses import replace
from unittest import mock

import numpy as np
from tests.test_dsfcar import vehc
from tests.test_lamp_shaders import _container, _leaf

from dsfforza.build import dsfcar
from dsfforza.convert import decal_shaders as fx
from dsfforza.convert import decals
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import lamp_shaders as ls
from dsfforza.formats import chnk, dds, upvh
from dsfforza.game import car_render as cr


def _template():
    passes = ls.COLOUR_PASSES | {fx.CLEAN_DEPTH, fx.DAMAGED_DEPTH}
    marcs = [
        _container("MARC", [_leaf("MARH", struct.pack("<I36x", p)), _leaf("MARP", ls.marp_float("dummy", 0))])
        for p in sorted(passes)
    ]
    return _container("MACO", [_leaf("MAHE", bytes(16)), _leaf("MATX", b"Lights.matxml\0"), *marcs])


class DecalTests(unittest.TestCase):
    def test_factory_livery_requires_race_flag_and_one_supported_atlas(self):
        import sqlite3
        from contextlib import closing
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as temp:
            path = Path(temp) / "gamedb.slt"
            self.assertFalse(fm.has_factory_livery(path, "stock"))
            self.assertFalse(path.exists())
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    CREATE TABLE Data_Car (Id, MediaName, HasRaceLivery, HasLivery);
                    CREATE TABLE Combo_Colors (Ordinal, BaseTexture);
                    INSERT INTO Data_Car VALUES (1,'stock',1,1), (2,'empty',0,1),
                        (3,'variants',1,1), (4,'missing',1,1), (5,'other',1,1);
                    INSERT INTO Combo_Colors VALUES (1,'NoDamage.tga'), (1,'nodamage.tga'),
                        (2,'nodamage.tga'), (3,'nodamage.tga'), (3,'nodamage_red.tga'),
                        (5,'nodamage_gold.tga');
                """)
            self.assertTrue(fm.has_factory_livery(path, "STOCK"))
            for name in ("empty", "variants", "missing", "other", "unknown"):
                self.assertFalse(fm.has_factory_livery(path, name), name)

    def test_factory_livery_uses_straight_ink_on_exterior_panels_only(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from dsfforza.formats import carbin

        zero = (0.0,) * 3
        verts = [carbin.Vertex(zero, uv, (0, 0), zero) for uv in ((0, 0), (1, 0), (0, 1))]
        sub = carbin.SubSection("liveryBadge", 1, 4, (0.25, 0.5, 0.0, 0.5) + (0.0,) * 4, [0, 1, 2])
        hood = carbin.Section("hooda", zero, zero, zero, verts, verts, [sub, replace(sub, lod=0)])
        cabin = replace(hood, name="interior", subsections=[replace(sub, lod=0)])
        with TemporaryDirectory() as temp, mock.patch.object(fm.AtlasCache, "get", return_value=(8, 8, b"\xff" * 256)):
            folder = Path(temp)
            for enabled in (False, True):
                body = decals.plan(folder, [hood], {1}, ([], set()), factory_livery=enabled, encode=False)
                cockpit = decals.plan_cockpit(
                    folder,
                    [hood, cabin],
                    atlases=fm.AtlasCache(folder, lod0=True),
                    classifier=fm.classify_cockpit,
                    outside=lambda s: fm.is_cockpit_exterior(s.name),
                    settings={},
                    factory_livery=enabled,
                    encode=False,
                )
                self.assertEqual(set(body.routes), {id(sub)} if enabled else set())
                self.assertEqual(set(cockpit.routes), {id(hood.subsections[1])} if enabled else set())
            np.testing.assert_equal(body.routes[id(sub)].uv, [[[0.25, 0], [0.75, 0], [0.25, 0.5]]])
            self.assertEqual(body.materials, cockpit.materials)
            family, spec = body.materials["liverybadge"]
            self.assertEqual(family, fm.NODAMAGE)
            self.assertEqual(spec.clip, 0.5)
            self.assertEqual(spec.mode, (1, 1, 0, 0))
            np.testing.assert_allclose(spec.gloss, (0, 128, (0.55 / 2.55) ** 2, 0.3))
            custom = decals.spec("liverybadge", {"liverybadge": {"PristinePaintScale": 0.7, "PaintScale": 0.2}})
            self.assertEqual(custom.mode, (0.7, 0.2, 0, 0))

    def test_stock_body_keeps_zero_alpha_rgb_beside_clipped_ink(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from dsfforza.formats import carbin

        zero = (0.0,) * 3
        verts = [carbin.Vertex(zero, uv, (0, 0), zero) for uv in ((0.25, 0.25), (0.75, 0.25), (0.25, 0.75))]
        xf = (0.0, 1.0, 0.0, 1.0) + (0.0,) * 4
        paint = carbin.SubSection("body", 1, 4, xf, [0, 1, 2])
        hood = replace(paint, lod=0)
        ink = replace(hood, material="liveryBadge")
        sec = carbin.Section("hooda", zero, zero, zero, verts, verts, [paint, hood, ink])
        raw = bytes((210, 30, 55, 0)) * 64
        with TemporaryDirectory() as temp, mock.patch.object(fm.AtlasCache, "get", return_value=(8, 8, raw)):
            folder = Path(temp)
            self.assertFalse(decals.plan(folder, [sec], {1}, ([], set()), encode=False).routes)
            body = decals.plan(folder, [sec], {1}, ([], set()), factory_livery=True, encode=False)
            self.assertTrue(body.routes[id(paint)].selected.all())
            cockpit = decals.plan_cockpit(
                folder,
                [sec],
                atlases=fm.AtlasCache(folder, lod0=True),
                classifier=fm.classify_cockpit,
                outside=lambda s: fm.is_cockpit_exterior(s.name),
                settings={},
                factory_livery=True,
                encode=False,
            )
            self.assertEqual(cockpit.empty_subs, {id(ink)})
            self.assertTrue(cockpit.routes[id(hood)].selected.all())
            layout = decals.CockpitAtlasLayout((8, 8), (8, 8), None, np.zeros((9, 9)), np.zeros((8, 8), bool))
            cockpit.layouts[fm.NODAMAGE] = layout
            uv = cockpit.routes[id(hood)].uv
            self.assertFalse(layout.map_batch(uv, xf)[0].any())
            solid = cockpit.layout_for(cockpit.sub_info[id(hood)])
            np.testing.assert_equal(solid.map_batch(uv, xf)[1], uv)
            np.testing.assert_equal(solid.map_single(uv[0], xf)[0], uv[0])
        for tech in decals.STOCK_RGB:
            material = decals.spec(tech, {}, factory_livery=True)
            self.assertEqual(material.mode[2], 0, tech)
            self.assertEqual(material.mode[3], tech in decals.STOCK_PAINT | {"stripe_badge"}, tech)
            self.assertEqual(material.clip >= 0, tech in {"liverybadge", "stripe_badge"}, tech)
        for tech in ("dullplastic", "badge2", "emblem"):
            self.assertEqual(decals.spec(tech, {}, factory_livery=True), decals.spec(tech, {}))

    def test_cockpit_stock_shell_uses_main_uv_and_alpha_in_both_geometry_paths(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from dsfforza.convert import forza2dsf
        from dsfforza.convert.cockpit import interior as ci
        from dsfforza.formats import carbin

        zero = (0.0,) * 3
        verts = [carbin.Vertex((u, v, 0), (u, v), (0, 0), (0, 0, 1)) for u, v in ((0, 0), (1, 0), (0, 1))]
        xf = (0.125, 0.25, 0.125, 0.25) + (0.0,) * 4
        paint = carbin.SubSection("body", 1, 4, xf, [0, 1, 2])
        trim = replace(paint, material="weatherstrip")
        empty = replace(paint, material="liveryBadge")
        ink = replace(empty, uv_transform=(0.625, *xf[1:]))
        shell = carbin.Section("body", zero, zero, zero, verts, [], [paint, trim, empty, ink, replace(ink, lod=2)])
        hood = carbin.Section("hooda", zero, zero, zero, [], verts, [replace(empty, lod=0)])
        # Opposite cutout coverage on the two sheets. Body and trim still sample the transparent half.
        main = np.full((16, 16, 4), (255, 0, 0, 0), np.uint8)
        main[:, 8:, 3] = 255
        cockpit = np.full_like(main, (0, 255, 0, 0))
        cockpit[:, :8, 3] = 255
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            atlases = ci._CockpitAtlasCache(folder)
            atlases._cache[fm.NODAMAGE] = (16, 16, cockpit.tobytes())
            atlases._main._cache[fm.NODAMAGE] = (16, 16, main.tobytes())
            for enabled in (False, True):
                plan = decals.plan_cockpit(
                    folder,
                    [hood],
                    shell=[shell],
                    shell_lod=1,
                    atlases=atlases,
                    classifier=fm.classify_cockpit,
                    outside=lambda _: True,
                    settings={},
                    factory_livery=enabled,
                )
                if not enabled:
                    self.assertFalse(plan.routes or plan.empty_subs)
            self.assertEqual(plan.routed_keys, {("hooda", "liverybadge")})
            self.assertEqual(plan.empty_subs, {id(empty)})
            self.assertEqual(plan.sub_info[id(hood.subsections[0])], ("liverybadge", fm.NODAMAGE))
            self.assertEqual(plan.sub_info[id(ink)], ("main_liverybadge", ci.MAIN_NODAMAGE))
            self.assertEqual(plan.routes[id(ink)].lod, 1)
            self.assertEqual(len(plan.routes), 4)
            self.assertEqual(set(plan.textures), {fm.NODAMAGE, ci.MAIN_NODAMAGE})
            with mock.patch.object(fm, "texture_path") as path:
                decals._cockpit_source_path(folder, ci.MAIN_NODAMAGE, lod0=True)
                path.assert_called_once_with(folder, fm.NODAMAGE, lod0=False)

        uids = {name: bytes([i]) * 8 for i, name in enumerate(plan.materials, 1)}
        binding = ci.CockpitBinding(None, None, (0, 0), shell_ids={id(shell)}, decal_plan=plan, decal_materials=uids)
        self.assertIsNone(binding.material(shell, empty, {}))
        for keep in (None, lambda *_: True):
            builder = forza2dsf.Builder(b"test", layout=dict.fromkeys(uids.values(), (32, 5)))
            forza2dsf.add_geometry(
                builder, [shell], 1, forza2dsf.Placement(0.0, 0.0), wheel=False, textures=binding, keep=keep
            )
            self.assertEqual(len(builder.subs), 3)
            for draw, sub in zip(builder.subs, (paint, trim, ink), strict=True):
                self.assertEqual(draw.material, uids[plan.sub_info[id(sub)][0]])
                self.assertEqual(draw.index_count, 3)
                uv = np.frombuffer(builder.buffers[32], "<f2", count=2, offset=32 * draw.base_vertex + 8)
                np.testing.assert_equal(uv, (sub.uv_transform[0], 0.125))

    def test_reference_stock_rgb_respects_cockpit_remap_and_cache(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from dsfforza.formats import carbin
        from dsfforza.harness import forza_render

        zero = (0.0,) * 3
        verts = [carbin.Vertex(zero, uv, (0, 0), zero) for uv in ((0, 0), (1, 0), (0, 1))]
        sub = carbin.SubSection("body_2", 0, 4, (0, 1, 0, 1) * 2, [0, 1, 2])
        cabin = carbin.Section("interior", zero, zero, zero, [], verts, [sub])
        with TemporaryDirectory() as temp:
            mats = forza_render._Materials(
                Path(temp), None, lod0=True, classifier=fm.classify_cockpit, paint_trims=False, factory_livery=True
            )
            with mock.patch.object(mats, "_make") as make:
                mats.get(cabin, sub)
                self.assertFalse(make.call_args.kwargs["direct"])
                mats.get(replace(cabin, name="hooda"), sub)
                self.assertTrue(make.call_args.kwargs["direct"])
                for tech in ("body", "cockpit_body"):
                    mats.get(cabin, replace(sub, material=tech))
                    self.assertTrue(make.call_args.kwargs["direct"])

    def test_uv0_scale_offset_and_bilinear_support(self):
        section, sub = mock.Mock(), mock.Mock()
        sub.uv_transform = (0.5, 0.25, 0.25, 0.5, 2, 3, 4, 5)
        raw = np.array([[0, 0], [1, 0], [0, 1]])
        with (
            mock.patch.object(decals.carbin, "pool_arrays", return_value=(None, None, raw)),
            mock.patch.object(decals.carbin, "sub_tri_array", return_value=np.array([[0, 1, 2]])),
        ):
            uv = decals.source_uv(section, sub)
        np.testing.assert_equal(uv, [[[0.5, 0.25], [0.75, 0.25], [0.5, 0.75]]])
        alpha = np.zeros((8, 8), int)
        alpha[3, 3] = 1
        summed = np.pad(alpha, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        # A single nonzero texel adjacent to the triangle is in bilinear support.
        masks = decals.paint_mask(np.concatenate((uv, uv + [0.125, 0], uv - 1)), summed)
        np.testing.assert_equal(masks, [True, False, True])

    def test_paint_mask_excludes_aabb_false_positive_and_keeps_edge_bilinear(self):
        alpha = np.zeros((32, 32), int)
        # Single nonzero texel at (24, 6), centre (24.5, 6.5): well inside the
        # AABB of the diagonal triangle below, but far from the triangle itself.
        alpha[6, 24] = 1
        summed = np.pad(alpha, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        # Triangle along the bottom-left corner: (4, 4), (4, 28), (28, 28)
        tri_miss = np.array([[[4 / 32, 4 / 32], [4 / 32, 28 / 32], [28 / 32, 28 / 32]]])
        # Move the diagonal hypotenuse to pass within 0.5 texels of (24.5, 6.5):
        # edge from (4, 4) to (28, 8) passes through (24.5, 7.417) -> |dy| = 0.917 < 1.0.
        tri_edge = np.array([[[4 / 32, 4 / 32], [4 / 32, 28 / 32], [28 / 32, 8 / 32]]])
        masks = decals.paint_mask(np.concatenate((tri_miss, tri_edge)), summed)
        np.testing.assert_equal(masks, [False, True])

    def test_wrapped_layout_packs_seam_straddling_and_tile_shifted_uvs(self):
        image = np.zeros((128, 128, 4), np.uint8)
        image[32:64, 120:128] = [40, 80, 120, 200]
        image[32:64, 0:16] = [40, 80, 120, 210]
        native = dds.dds_file(image.tobytes(), 128, 128)
        # One triangle straddles u = 0 (like caliper UVs at -0.0001..0.08),
        # another sits shifted by +2 tiles in v.
        uv = np.array(
            [
                [[-0.01, 0.25], [0.08, 0.25], [0.08, 0.45]],
                [[0.02, 2.25], [0.08, 2.25], [0.08, 2.45]],
            ]
        )
        route = decals.Route("caliper", uv.copy(), np.ones(2, bool))
        with mock.patch.object(decals.xds, "untile", return_value=(native[128 : 128 + 128**2], 128, 128, b"DXT5")):
            data = decals.pack(mock.Mock(), image, [route])
        h, w = struct.unpack_from("<II", data, 12)
        self.assertLess(w * h, 128**2)
        # Both triangles keep exact 1:1 UV derivatives and distinct vertex-key offsets.
        np.testing.assert_allclose(np.diff(route.uv, axis=1) * (w, h), np.diff(uv, axis=1) * 128)
        self.assertIsNotNone(route.regions)
        self.assertFalse(np.array_equal(route.regions[0], route.regions[1]))
        # Alpha block copied across the wrap seam preserves byte 200 at x = -4 % 128 = 124.
        u_neg, v_neg = route.uv[0, 0] * (w, h)
        blk = 128 + int(v_neg) // 4 * w * 4 + int(u_neg) // 4 * 16
        self.assertEqual(data[blk], 200)
        # A triangle spanning >= 1 full period cannot be reduced.
        wide = np.array([[[0.0, 0.1], [1.05, 0.1], [0.5, 0.2]]])
        self.assertIsNone(decals._layout(wide, 128, 128))

    def test_layout_splits_strip_exceeding_target_dimension(self):
        # Two orthogonal strips of small triangles: one horizontal > 64 wide,
        # one vertical > 64 tall. Together their area fits in 64x128 once the
        # horizontal strip splits along X.
        horiz = np.array([[[i * 0.1, 0.05], [(i + 1) * 0.1, 0.05], [i * 0.1 + 0.05, 0.12]] for i in range(6)])
        vert = np.array([[[0.8, 0.1 + i * 0.1], [0.85, 0.1 + i * 0.1], [0.8, 0.1 + (i + 1) * 0.1]] for i in range(6)])
        uv = np.concatenate((horiz, vert))
        lay = decals._layout(uv, 128, 128)
        self.assertIsNotNone(lay)
        self.assertLess(lay[0] * lay[1], 128 * 128)

    def test_transparent_body_only_returns_to_vanilla_at_identity_scale(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace

        sub = SimpleNamespace(material="body_3", lod=1)
        section = SimpleNamespace(subsections=[sub])
        uv = np.full((1, 3, 2), 0.5)
        with (
            TemporaryDirectory() as temp,
            mock.patch.object(decals, "source_uv", return_value=uv),
            mock.patch.object(decals.carbin, "sub_tri_array", return_value=np.array([[0, 1, 2]])),
            mock.patch.object(fm.AtlasCache, "get", return_value=(8, 8, bytes(8 * 8 * 4))),
        ):
            folder = Path(temp)
            args = folder, [section], {1}, ([], {1})
            self.assertFalse(decals.plan(*args, encode=False).routes)
            (folder / "ShaderSettings.xml").write_text(
                '<ShaderSettings><body_3><PaintScale value="0.4"/></body_3></ShaderSettings>'
            )
            plan = decals.plan(*args, encode=False)
            self.assertTrue(plan.routes[id(sub)].selected.all())
            self.assertEqual(plan.materials["body_3"][1].mode[1], 0.4)

    def test_live_paint_is_only_under_ink(self):
        t = np.array([[1, 1, 1, 0], [1, 1, 1, 0.25], [1, 1, 1, 1]], np.float32)
        for paint in (np.array([0.0, 0.0, 0.2]), np.array([0.7, 0.0, 0.0])):
            s = decals.spec("body", {})
            m = cr.Material("textured", None, paint)
            info = {
                "vec4s": {"g_v4DecalMode": s.mode, "g_v4DecalTint": s.tint, "g_v4DecalGloss": s.gloss},
                "floats": {"g_fAlphaClip": s.clip},
                "path": "FORZA_Decal_body",
            }
            cr._configure_vehicle_material(m, bytes(8), info, "body", None, None, physical=True)
            self.assertFalse(m.alpha_test)
            self.assertTrue(m.shading.paint)
            np.testing.assert_allclose(
                cr._decal_base(m, t, paint, np.ones(3)), [paint, paint * 0.75 + 0.25, np.ones(3)]
            )
        m.pwl = True
        t[2, :3] = 16 / 255
        np.testing.assert_allclose(cr._decal_base(m, t, paint, np.ones(3))[2], 16 / 1023)

    def test_palette_stripe_replaces_body_ink_only_and_keeps_coverage(self):
        p = cr.Paint.entry(
            {
                "g_vec3TintColour2": (0, 0.1, 0),
                "g_vec3TintColour3": (0, 0.1, 0),
                "g_vec4TintColour1_Alpha": (0, 0, 0, -1.25),
            }
        )
        t = np.array([[1, 0, 0, a] for a in (0, 0.5, 1)], np.float32)
        ndv = np.ones(3)
        m = cr.Material("textured", None, (0, 0, 0), paint=p, program="paint", paint_blend=True, decal=True)
        for m.alpha_test in (False, True):
            m.decal_coat = (0, 0)
            np.testing.assert_allclose(
                cr._decal_base(m, t, p.at(ndv), ndv), [[0, 0.1, 0], [0, 0.05, 0.125], [0, 0, 0.25]]
            )
        m.program = "decal"
        np.testing.assert_allclose(cr._decal_base(m, t, p.at(ndv), ndv)[2], [1, 0, 0])

    def test_body_ink_transmission_at_each_coverage(self):
        # Xenos replay, FH1 and FM4, 1977 Trans Am gold. Unit ambient,
        # no direct or reflected light, dark linear pigment (0.01).
        p = cr.Paint((0.01,) * 3, (0.001,) * 3, 5.0, (0.55 / 2.55) ** 2, reflection=1.0)
        m = cr.Material("textured", None, (0, 0, 0), paint=p, program="paint", paint_blend=True, decal=True)
        m.pwl = True
        t = np.array([[222 / 255, 194 / 255, 139 / 255, a] for a in (0, 0.5, 1)], np.float32)
        bare = cr._decal_rgb(m, t)
        np.testing.assert_allclose(bare[2], (0.73998, 0.52004, 0.29423), atol=1e-5)
        # paint-re.md section 9, maximum Y601=1.947989 and Y709=1.917579
        # for this linear gold. Preserve the Xenos ratios on that DSF base.
        bounded = bare * 0.63004984
        for x, ratio in ((1, 0.95813149), (0.3, 0.81390533), (0.1, 0.45141343)):
            ndv = np.full(3, x)
            expected = (bounded * t[:, 3:] + 0.01 * (1 - t[:, 3:])) * ratio
            np.testing.assert_allclose(cr._decal_base(m, t, p.at(ndv), ndv), expected, atol=1e-6)
        for reflection in (0, 0.5):
            m.paint = replace(p, reflection=reflection)
            expected = bounded[2] * (1 - reflection * (1 - 0.45141343))
            np.testing.assert_allclose(cr._decal_base(m, t, m.paint.at(ndv), ndv)[2], expected, atol=1e-6)
        for m.alpha_test, m.program, power in [(False, "decal", 5), (False, "paint", 10)]:
            m.paint = replace(p, power=power)
            np.testing.assert_allclose(cr._decal_base(m, t, m.paint.at(ndv), ndv)[2], bare[2])

    def test_stripe_badge_clearcoat_transmission_and_overrides(self):
        # Xenos replay of stripe_badge (FH1 0xDDABC, FM4 0x3F4F4), opaque
        # (222, 194, 139) and fractional coverage, default CTAB (1.65, 1.0)
        # vs FresnelScalar=0 (Raptor override).
        f0 = (0.65 / 2.65) ** 2
        s_def = decals.spec("stripe_badge", {})
        self.assertEqual(s_def.clip, 0.5)
        self.assertEqual(s_def.mode, (1.0, 1.0, 1.0, 1.0))
        self.assertAlmostEqual(s_def.gloss[2], f0)
        self.assertEqual((s_def.gloss[0], s_def.gloss[1], s_def.gloss[3]), (0.0, 1.0, 1.0))

        raptor_ss = {"stripe_badge": {"PaintScale": 0.1, "FresnelIndex": 1.0, "FresnelScalar": 0.0}}
        s_raptor = decals.spec("stripe_badge", raptor_ss)
        self.assertEqual(s_raptor.mode, (1.0, 0.1, 1.0, 1.0))
        self.assertEqual(s_raptor.gloss, (0.0, 1.0, 0.0, 0.0))

        p = cr.Paint((0.01,) * 3, (0.001,) * 3, 5.0, (0.55 / 2.55) ** 2, reflection=1.0)

        def _mat(spec_val, paint_val):
            m = cr.Material("textured", None, (0, 0, 0))
            info = {
                "vec4s": {
                    "g_v4DecalMode": spec_val.mode,
                    "g_v4DecalTint": spec_val.tint,
                    "g_v4DecalGloss": spec_val.gloss,
                },
                "floats": {"g_fAlphaClip": spec_val.clip},
                "path": "FORZA_Decal_stripe_badge",
            }
            cr._configure_vehicle_material(m, bytes(8), info, "stripe_badge", None, paint_val, physical=True)
            m.pwl = True
            return m

        m_def = _mat(s_def, p)
        self.assertTrue(m_def.alpha_test)
        self.assertEqual(m_def.program, "paint")
        self.assertFalse(m_def.shading.paint)
        self.assertAlmostEqual(m_def.shading.f0, f0)
        self.assertEqual(m_def.shading.reflect, 1.0)
        self.assertEqual(m_def.shading.highlight, 0.0)

        m_zero = _mat(decals.spec("stripe_badge", {"stripe_badge": {"FresnelScalar": 0.0}}), p)
        t = np.array([[222 / 255, 194 / 255, 139 / 255, a] for a in (0.5, 0.75, 1.0)], np.float32)
        bare = cr._decal_rgb(m_def, t)
        bounded = bare * 0.63004984
        for x, ratio in ((1.0, 0.93983624), (0.3, 0.78187826), (0.1, 0.38487211)):
            ndv = np.full(3, x, np.float32)
            expected = (bounded * t[:, 3:] + 0.01 * (1 - t[:, 3:])) * ratio
            got_def = cr._decal_base(m_def, t, p.at(ndv), ndv)
            got_zero = cr._decal_base(m_zero, t, p.at(ndv), ndv)
            np.testing.assert_allclose(got_def, expected, atol=1e-6)
            np.testing.assert_allclose(got_def / got_zero, ratio, atol=1e-6)
            # Separate from the underlying live body palette's reflection/power.
            for refl in (0.0, 0.5, 1.0):
                m_def.paint = replace(p, reflection=refl)
                np.testing.assert_allclose(cr._decal_base(m_def, t, m_def.paint.at(ndv), ndv), expected, atol=1e-6)
            m_def.paint = replace(p, c3=p.c2, power=10.0, reflection=0.0)
            np.testing.assert_allclose(cr._decal_base(m_def, t, m_def.paint.at(ndv), ndv), expected, atol=1e-6)
            m_def.paint = p

        # Verify _shade_physical applies (1 - F) once (no double transmission) and
        # reflects via stripe_badge's own F (zero on matte Raptor over glossy body).
        tex = np.full((2, 2, 4), [222 / 255, 194 / 255, 139 / 255, 1.0], np.float32)
        m_def.texture = tex
        m_raptor = _mat(s_raptor, p)
        m_raptor.texture = tex
        from types import SimpleNamespace

        view = SimpleNamespace(eye_dir=np.array([0.0, 0.0, -1.0]))
        light = np.array([0.0, 0.0, 1.0], np.float32)
        nn = np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0], [0.0, 0.0, 1.0]], np.float32)
        rr = np.array(
            [[0.0, 0.0, -1.0], [np.sqrt(1 - 0.3**2), 0.0, -0.3], [np.sqrt(1 - 0.1**2), 0.0, -0.1]], np.float32
        )
        uv = np.full((3, 2), 0.5, np.float32)
        occ = np.ones(3, np.float32)
        # Diffuse-only lighting (no env): ratio between default and matte matches (1 - F) once.
        diff_only = cr.Lighting(ambient=1.0, key=0.0, env=0.0)
        out_def, _ = cr._shade_physical(m_def, view, light, nn, uv, occ, rr, diff_only)
        out_rap, _ = cr._shade_physical(m_raptor, view, light, nn, uv, occ, rr, diff_only)
        np.testing.assert_allclose(
            out_def / out_rap, [[r] * 3 for r in (0.93983624, 0.78187826, 0.38487211)], atol=1e-6
        )
        # Env-only lighting: matte Raptor reflects 0 despite glossy body paint; default reflects F > 0.
        env_only = cr.Lighting(ambient=0.0, key=0.0, env=1.0)
        env_def, _ = cr._shade_physical(m_def, view, light, nn, uv, occ, rr, env_only)
        env_rap, _ = cr._shade_physical(m_raptor, view, light, nn, uv, occ, rr, env_only)
        np.testing.assert_allclose(env_rap, 0.0, atol=1e-7)
        self.assertTrue(np.all(env_def > 0.0))

    def test_body_shader_and_palette_share_diffuse_budget(self):
        from dsfforza.convert import paint

        # Replay the ClearDay constants from the emitted HLSL on a grid,
        # including ink above 1 after material scaling. See paint-re §9.
        code = fx._DECAL_PS.split("float4 mainPS", 1)[0]
        sky, hemi, direct, axis, y601, y709 = (
            np.fromstring(v, sep=",") for v in re.findall(r"float3\(([-0-9., ]+)\)", code)
        )
        axis /= np.linalg.norm(axis)
        self.assertIn("onset = 0.2 + 0.5, gain = 0.1*6*6, white = 5/1.625", code)
        onset, gain, white = 0.2 + 0.5, 0.1 * 6 * 6, 5 / 1.625
        grid = np.linspace(0, 1.5, 11)
        ink = np.stack(np.meshgrid(grid, grid, grid), axis=-1)

        def peak(w):
            lit = (w @ direct)[..., None] * axis + (w @ hemi)[..., None] * axis * (1, 1, -1)
            return w @ sky + np.linalg.norm(lit, axis=-1)

        p, q = peak(ink * y601), peak(ink * y709)
        scale = np.ones_like(p)
        active = p > onset
        bound = (white / q[active] + gain * onset / p[active]) / (1 + gain)
        scale[active] = np.minimum(1, np.minimum((1 + onset) / p[active], bound))
        np.testing.assert_allclose(scale, paint.diffuse_scales(ink), atol=1e-12, rtol=0)

    def test_body_shader_recovers_palette_scalar(self):
        from dsfforza.convert import paint

        self.assertIn("0.9*g_hCustomReflectionAmount*f", fx._DECAL_PS)
        for scalar in (0, 0.45, 0.9, 1):
            colour = paint.ForzaColour(1, (222, 194, 139), False, "Gold", {"FresnelScalar": scalar})
            params = paint.shade(colour)
            self.assertEqual(params["g_fresnelpower"], 5)
            self.assertAlmostEqual(0.9 * params["g_hCustomReflectionAmount"], scalar)
            c2 = np.asarray(params["g_vec3TintColour2"][:3])
            np.testing.assert_allclose(params["g_vec3TintColour3"][:3], c2 * (1 - scalar))

    def test_body_ink_uses_filtered_linear_colour(self):
        p = cr.Paint((0.0,) * 3, (0.0,) * 3, power=5, reflection=0.0)
        m = cr.Material("textured", None, (0, 0, 0), paint=p, program="paint", paint_blend=True, decal=True)
        t = np.array([[0, 0, 0, 1], [0.1, 0.1, 0.1, 1], [1, 1, 1, 1], [1, 1, 1, 0.5]])
        ndv = np.ones(4)
        rgb = cr._decal_base(m, t, p.at(ndv), ndv)
        np.testing.assert_allclose(rgb[:2], cr._decal_rgb(m, t)[:2])
        # White-point limit on neutral ink, then coverage over black.
        np.testing.assert_allclose(rgb[2], 0.35077441, atol=1e-7)
        np.testing.assert_allclose(rgb[3], rgb[2] / 2)

    def test_scales_and_overrides(self):
        self.assertEqual(decals.spec("badge", {}).mode, (0.5, 1, 0, 0))
        s = decals.spec("emblem", {})
        self.assertEqual(s.mode, (0.13, 0.13**2, 1, 0))
        self.assertEqual(s.tint[3], 0.8)
        self.assertEqual(s.gloss[0], 0)
        own = {"emblem": {"CubeScale": 0.2, "PaintScale": 0.4}, "wheel_emblem": {"TintColor.g": 0.3}}
        self.assertEqual(decals.spec("emblem", own).mode[:2], (0.4, 0.4**2))
        self.assertEqual(decals.spec("emblem", own).tint[3], 0.2)
        self.assertEqual(decals.spec("wheel_emblem", own).tint, (1, 0.3, 1, 0))
        self.assertNotIn("badge_chrome", fm.ALPHA_TESTED)
        self.assertEqual(fm.classify("badge_chrome")[0], fm.CHROME)

    def test_badge2_wrap_survives_non_aligned_source(self):
        self.assertEqual(fm.classify("badge2"), (fm.TEXTURED, fm.BADGE2))
        self.assertEqual(decals.spec("badge2", {}).mode, (1, 1, 1, 0))
        image = np.full((249, 512, 4), 255, np.uint8)
        uv = np.array([[[-0.04, 0.1], [0.6, 1.05], [1.04, 0.4]]])
        route = decals.Route("badge2", uv.copy(), np.ones(1, bool))
        with mock.patch.object(decals.xds, "untile", return_value=(b"", 512, 249, b"DXT1")):
            data = decals.pack(mock.Mock(), image, [route])
        np.testing.assert_array_equal(route.uv, uv)
        self.assertEqual(struct.unpack_from("<II", data, 12), (256, 512))

    def test_both_lods_match_depth_and_colour_coverage(self):
        uids = set(fx.UIDS.values())
        for kind in (0, 2):
            for name in ("badge", "body", "emblem", "badge2", "stripe_badge", "wheel_emblem"):
                with self.subTest(kind=kind, name=name):
                    maco = decals._maco(
                        io.BytesIO(), _template(), bytes(8), name, b"T" * 8, decals.spec(name, {}), kind == 2
                    )
                    check = upvh._check_decal_maco
                    self.assertEqual(check(None, kind, decals.PREFIX + name, maco, uids, uids), ([], []))
                    depth = [
                        chnk.child(m, "MARH").payload[16:24]
                        for m in maco.children
                        if m.tag == "MARC"
                        and struct.unpack_from("<I", chnk.child(m, "MARH").payload)[0]
                        in (fx.CLEAN_DEPTH, fx.DAMAGED_DEPTH)
                    ]
                    self.assertEqual(depth, [bytes(8) if name == "body" else fx.UIDS[fx.DEPTH]] * 2)
                    maco.children.remove(
                        next(
                            m
                            for m in maco.children
                            if m.tag == "MARC"
                            and struct.unpack_from("<I", chnk.child(m, "MARH").payload)[0] in ls.COLOUR_PASSES
                        )
                    )
                    self.assertTrue(check(None, kind, decals.PREFIX + name, maco, uids, uids)[1])

    def test_depth_reference_requires_runtime_independently_of_lamps(self):
        full = vehc(1)
        header = struct.pack("<I12x8s16x", fx.CLEAN_DEPTH, fx.UIDS[fx.DEPTH])
        maco = _container("MACO", [_container("MARC", [_leaf("MARH", header)])])
        full.children.append(_container("MDXN", [_container("DRSP", [maco])]))
        stream = io.BytesIO()
        chnk.write_chunk(stream, None, [full, vehc(None), vehc(None)])
        data = stream.getvalue()
        self.assertEqual(dsfcar.shader_requirements(data), [fx.CAPABILITY])
        self.assertTrue(dsfcar._shader_problems(data, ["archive.lamp_shaders_v4"]))
        self.assertFalse(dsfcar._shader_problems(data, [fx.CAPABILITY]))

    def test_packing_keeps_uv_scale_bc3_alpha_and_srgb_across_spool_retry(self):
        image = np.zeros((128, 128, 4), np.uint8)
        image[32:64, 32:64] = [16, 20, 60, 125]
        native = dds.dds_file(image.tobytes(), 128, 128)
        uv = np.array([[[0.25, 0.25], [0.5, 0.25], [0.5, 0.5]]])
        route = decals.Route("badge", uv.copy(), np.ones(1, bool))
        with mock.patch.object(decals.xds, "untile", return_value=(native[128 : 128 + 128**2], 128, 128, b"DXT5")):
            data = decals.pack(mock.Mock(), image, [route])
        h, w = struct.unpack_from("<II", data, 12)
        self.assertLess(w * h, 128**2)
        np.testing.assert_allclose(np.diff(route.uv, axis=1) * (w, h), np.diff(uv, axis=1) * 128)
        x, y = (route.uv[0, 0] * (w, h)).astype(int)
        offset = 128 + y // 4 * w * 4 + x // 4 * 16
        self.assertEqual(data[offset : offset + 8], native[128 + 8 * 128 * 4 + 8 * 16 : 136 + 8 * 128 * 4 + 8 * 16])
        self.assertEqual(data[offset], 125)
        tex = _leaf("DXTC", data)
        drsp = _container("DRSP", [_container("TEXC", [_leaf("UIDC", bytes(8)), tex])])
        full = _container("VEHC", [_container("MDXN", [drsp])])
        report = {"uids": {"nodamage": bytes(8).hex()}, "bytes": {}}
        decals.fit(full, report, lambda _: ["VEHC read size exceeded"] if tex.payload == data else [], lambda _: None)
        self.assertEqual(tex.payload[128:], data[128 + w * h :])
        self.assertTrue(struct.unpack_from("<I", tex.payload, 108)[0] & 0x8000)
        self.assertEqual(report["mips_skipped"], {"nodamage": 1})

    def test_grille_alpha_blended_render_states_and_order(self):
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import trims

        uids = set(fx.UIDS.values()) | set(fx.TRIM_UIDS.values())
        s = trims.Surface(0.5, (1.0, 0.0, 0.0, 0.0), (0.6, 0.6, 0.6, 0.0), (0.0, 0.0, 0.0, 1.0), (0.0,) * 4, 0.0, 1.0)
        for kind in (0, 2):
            for name in ("grille1_alpha", "grille2_alpha"):
                maco = decals._maco(io.BytesIO(), _template(), bytes(8), name, b"T" * 8, s, kind == 2)
                self.assertEqual(upvh._check_decal_maco(None, kind, decals.PREFIX + name, maco, uids, uids), ([], []))
                for marc in maco.children:
                    if marc.tag != "MARC":
                        continue
                    pass_id = struct.unpack_from("<I", chnk.child(marc, "MARH").payload)[0]
                    params = {
                        p.name: p.value for e in marc.children if e.tag == "MARP" for p in (dm.parse_marp(e.payload),)
                    }
                    if pass_id in ls.COLOUR_PASSES:
                        self.assertEqual(struct.unpack_from("<f", params["g_fAlphaClip"])[0], 0.0)
                        rs = {
                            k: struct.unpack_from("<II", v)[1]
                            for k, v in params.items()
                            if k.startswith("rs_") or k == "SortMode"
                        }
                        self.assertEqual(
                            rs,
                            {
                                "rs_alphablendenable": 1,
                                "rs_srcblend": ls.RS_BLEND_SRCALPHA,
                                "rs_destblend": ls.RS_BLEND_INVSRCALPHA,
                                "rs_blendfunction": ls.RS_BLENDOP_ADD,
                                "rs_srcblendalpha": ls.RS_BLEND_ZERO,
                                "rs_destblendalpha": ls.RS_BLEND_ONE,
                                "rs_blendfunctionalpha": ls.RS_BLENDOP_ADD,
                                "rs_cullmode": ls.RS_CULL_CW,
                                "rs_zwriteenable": 0,
                                "SortMode": 1,
                            },
                        )
                    elif pass_id in (fx.CLEAN_DEPTH, fx.DAMAGED_DEPTH):
                        self.assertEqual(struct.unpack_from("<f", params["g_fAlphaClip"])[0], 0.5)
                        self.assertFalse(any(k.startswith("rs_") for k in params))
        self.assertEqual(upvh._optics_role("FORZA_Decal_grille1_alpha", ls), "grille_alpha")
        self.assertEqual(upvh._optics_role("FORZA_Decal_grille2_alpha", ls), "grille_alpha")
        self.assertEqual(upvh._optics_role("FORZA_Decal_grille1", ls), "decal")
        self.assertTrue(upvh._valid_transparent_role_order(["grille_alpha", "mul", "refl", "cover", "glass"]))
        self.assertTrue(upvh._valid_transparent_role_order(["grille_alpha", "lamp_glass", "glass"]))
        self.assertFalse(upvh._valid_transparent_role_order(["mul", "grille_alpha", "refl"]))
        self.assertFalse(upvh._valid_transparent_role_order(["glass", "grille_alpha"]))

    def test_grille_alpha_fractional_blend_and_single_sided_cull_in_car_render(self):
        from dsfforza.convert import trims

        # Blended grille (g_fAlphaClip == 0.0) vs legacy binary-clipped grille (g_fAlphaClip == 0.5).
        s = trims.Surface(0.0, (1.0, 0.0, 0.0, 0.0), (1.0, 1.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0), (0.0,) * 4, 0.0, 1.0)
        m_blend = cr.Material("textured", np.full((2, 2, 4), [1.0, 1.0, 1.0, 0.25], np.float32), np.zeros(3))
        info = {
            "vec4s": {
                "g_v4TrimMode": s.mode,
                "g_v4TrimTint": s.tint,
                "g_v4TrimGloss": s.gloss,
                "g_v4TrimThread": s.thread,
            },
            "floats": {"g_fAlphaClip": 0.0, "g_fTrimReflection": 0.0},
            "path": "FORZA_Decal_grille2_alpha",
        }
        cr._configure_vehicle_material(m_blend, bytes(8), info, "grille2_alpha", None, None, physical=True)
        self.assertEqual(m_blend.kind, "trim_alpha")
        self.assertFalse(m_blend.alpha_test)

        m_legacy = cr.Material("textured", m_blend.texture, np.zeros(3))
        info_legacy = {**info, "floats": {"g_fAlphaClip": 0.5, "g_fTrimReflection": 0.0}}
        cr._configure_vehicle_material(m_legacy, bytes(8), info_legacy, "grille2_alpha", None, None, physical=True)
        self.assertEqual(m_legacy.kind, "textured")
        self.assertTrue(m_legacy.alpha_test)

        # Render a front-facing and a back-facing grille quad in front of a dark opaque quad.
        # Back-facing grille must be culled (D3DCULL_CW); front-facing grille blends at a=0.25.
        m_bg = cr.Material("textured", None, np.array([0.0, 0.0, 0.0], np.float32))
        m_bg.shading = cr.Shading(1.0, 0.0, 0.0, 1.0, 0.0, 1.0, True)
        cam = cr.Camera(0.0, 0.0, 1.0, eye=(0.0, 0.0, 2.0), look=(0.0, 0.0, -1.0), fov=60.0)
        bg_pos = np.array([[[-1.0, -1.0, -1.0], [1.0, -1.0, -1.0], [1.0, 1.0, -1.0]]], np.float32)
        # CCW in camera view (looking -Z): front-facing in DSF / D3DCULL_CW.
        fg_front = np.array([[[-0.5, -0.5, 0.0], [0.5, -0.5, 0.0], [0.5, 0.5, 0.0]]], np.float32)
        # CW in camera view: back-facing -> culled.
        fg_back = fg_front[:, ::-1, :].copy()
        nrm = np.broadcast_to(np.array([0.0, 0.0, 1.0], np.float32), (1, 3, 3)).copy()
        uv = np.full((1, 3, 2), 0.5, np.float32)
        ao = np.ones((1, 3), np.float32)

        def render_fg(fg_pos):
            scene = cr.Scene(
                np.concatenate([bg_pos, fg_pos]),
                np.concatenate([nrm, nrm]),
                np.concatenate([uv, uv]),
                np.concatenate([ao, ao]),
                np.array([0, 1], np.int32),
                [m_bg, m_blend],
                trans_order=np.array([-1, 0], np.int32),
            )
            view = cr._View(scene, cam, 32, 32)
            frame = cr.rasterize(scene, view)
            col, _ = cr.shade(scene, frame, cr.Lighting(ambient=1.0, key=0.0, env=0.0), shadow=False)
            return col.reshape(32, 32, 3)[16, 16]

        px_front = render_fg(fg_front)
        px_back = render_fg(fg_back)
        self.assertGreater(float(px_front.mean()), 0.05)
        np.testing.assert_allclose(px_back, 0.0, atol=1e-6)

    def test_add_geometry_slow_path_preserves_uv1_for_decal_regions(self):
        """Native decals/RGB trims with route.regions must preserve p_uv1 (for wear()) across
        fused C++, vectorized Python, and slow add_geometry paths, while non-decal atlas
        subsections continue setting uv1 = uv0 (issue #1054)."""
        from types import SimpleNamespace

        from dsfforza import _accel
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert.forza2dsf import geometry as f2d_geom
        from dsfforza.convert.forza2dsf.builder import Builder
        from dsfforza.convert.forza2dsf.vertices import Placement
        from dsfforza.formats import carbin

        mat_uid = bytes((0xAA, 0x12, 0, 0, 0, 0, 0x28, 0x2D))
        verts = [
            carbin.Vertex((0.0, 0.0, 0.0), (0.1, 0.1), (0.8, 0.9), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.2, 0.0, 0.0), (0.2, 0.1), (0.8, 0.9), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.2, 0.0), (0.1, 0.2), (0.8, 0.9), (0.0, 1.0, 0.0)),
        ]
        xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        place = Placement(0.0, 0.0)

        for wheel_mode, tech in ((False, "misc"), (True, "wheel_emblem")):
            with self.subTest(wheel=wheel_mode, tech=tech):
                sub = carbin.SubSection(tech, 1, 4, xform, [0, 1, 2])
                sec = carbin.Section("body", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, verts, [], [sub])
                route = decals.Route(
                    tech,
                    np.array([[[0.25, 0.25], [0.25, 0.25], [0.25, 0.25]]], dtype=np.float64),
                    np.ones(1, dtype=bool),
                    lod=1,
                    regions=np.array([[10, 20]], dtype=np.int32),
                )
                installed = dm.Installed({decals.PREFIX + tech: mat_uid}, b"T" * 8, {mat_uid: (32, 5)})
                texturing = SimpleNamespace(optics_cov_dual_end={}, optics_sub_lb_map={}, paint_uv=(0.0, 0.0))
                binding = dm.Binding(texturing, installed, decals={id(sub): route})

                def run(*, use_accel: bool, keep=None, _sec=sec, _binding=binding, _wheel=wheel_mode):
                    b = Builder(b"test", layout={mat_uid: (32, 5)})
                    ctx = (
                        mock.patch.object(_accel, "load", return_value=None)
                        if not use_accel
                        else mock.patch.object(_accel, "load", wraps=_accel.load)
                    )
                    with ctx:
                        f2d_geom.add_geometry(b, [_sec], 1, place, wheel=_wheel, textures=_binding, keep=keep)
                    return bytes(b.buffers[32])

                raw_slow = run(use_accel=False, keep=lambda *_: True)
                raw_py_fast = run(use_accel=False, keep=None)
                self.assertEqual(raw_slow, raw_py_fast)
                if _accel.load() is not None:
                    raw_c_fast = run(use_accel=True, keep=None)
                    self.assertEqual(raw_slow, raw_c_fast)
                # Stride 32 layout: UV0 at +8 (2xf16), UV1 at +12 (2xf16).
                uv0 = np.frombuffer(raw_slow, "<f2", count=2, offset=8)
                uv1 = np.frombuffer(raw_slow, "<f2", count=2, offset=12)
                np.testing.assert_allclose(uv0, [0.25, 0.25], atol=1e-3)
                np.testing.assert_allclose(uv1, [0.8, 0.9], atol=1e-3)

        # Control: non-decal (route is None) atlas-textured subsection with integer region tag
        # still copies UV0 into UV1 on both fast and slow paths.
        sub_lit = carbin.SubSection("tail_light", 1, 4, xform, [0, 1, 2])
        sec_lit = carbin.Section("body", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, verts, [], [sub_lit])

        class _AtlasTex:
            def __init__(self):
                self.optics_cov_dual_end = {}
                self.optics_sub_lb_map = {}
                self.paint_uv = (0.0, 0.0)

            def material(self, *_args):
                return "lights"

            def sub_uv_fn(self, *_args):
                return lambda _k, _raw: ([(0.25, 0.25)] * 3, 0)

            def sub_uv_batch(self, _s, _u, k_arr, _raw):
                return None, np.full((len(k_arr), 3, 2), 0.25, dtype=np.float64), None, (0,)

        installed_lit = dm.Installed({"lights": mat_uid}, b"T" * 8, {mat_uid: (32, 5)})
        binding_lit = dm.Binding(_AtlasTex(), installed_lit, decals={})
        b_fast = Builder(b"test", layout={mat_uid: (32, 5)})
        b_slow = Builder(b"test", layout={mat_uid: (32, 5)})
        f2d_geom.add_geometry(b_fast, [sec_lit], 1, place, wheel=False, textures=binding_lit)
        f2d_geom.add_geometry(b_slow, [sec_lit], 1, place, wheel=False, textures=binding_lit, keep=lambda *_: True)
        self.assertEqual(bytes(b_fast.buffers[32]), bytes(b_slow.buffers[32]))
        uv1_lit = np.frombuffer(bytes(b_slow.buffers[32]), "<f2", count=2, offset=12)
        np.testing.assert_allclose(uv1_lit, [0.25, 0.25], atol=1e-3)

    def test_cockpit_badge_ignores_xml_phong(self):
        from dsfforza.convert import forza_materials as fm

        settings = fm.parse_shader_settings(
            '<ShaderSettings><cockpit_badge><SpecularAmount value="0.2"/><SpecularPower value="24"/>'
            "</cockpit_badge></ShaderSettings>"
        )
        self.assertEqual(settings["cockpit_badge"], {"SpecularAmount": 0.2, "SpecularPower": 24.0})
        no_gloss = (0.0, 1.0, 0.0, 0.0)
        self.assertEqual(decals.spec("cockpit_badge", settings).gloss, no_gloss)
        for tech in ("badge", "cockpit_badge"):
            self.assertEqual(decals.cockpit_spec(tech, settings, outside=False).gloss, no_gloss)
        self.assertEqual(decals.cockpit_spec("badge", settings, outside=True), decals.spec("badge", settings))

    def test_cockpit_spec_outside_cabin_and_fh4_cutout(self):
        from dsfforza.convert.dsf_materials import GLOSS_SPECULAR_SCALE

        # Outside cutout techniques delegate to exterior spec() (live paint & coat preserved).
        settings = {
            "emblem": {"PaintScale": 0.2},
            "cockpit_badge": {"PaintScale": 0.6, "SpecularAmount": 0.2, "SpecularPower": 24.0},
            "cockpit_gauge_emissive_alpha": {
                "CockpitPlasticPaintScale": 0.9,
                "CockpitSpecularAmount2": 0.15,
                "CockpitSpecularPower2": 40.0,
            },
        }
        self.assertEqual(decals.cockpit_spec("emblem", settings, outside=True), decals.spec("emblem", settings))
        self.assertEqual(
            decals.cockpit_spec("stripe_badge", settings, outside=True), decals.spec("stripe_badge", settings)
        )
        # Cabin badge scales relative to _Interior's CABIN_BASE_PAINT_SCALE (0.50).
        cb = decals.cockpit_spec("badge", settings, outside=False)
        self.assertEqual(cb.clip, 0.5)
        self.assertAlmostEqual(cb.mode[0], 1.2)
        self.assertEqual(cb.mode[2:], (0.0, 0.0))
        self.assertEqual(cb.gloss, (0.0, 1.0, 0.0, 0.0))
        fallback = decals.cockpit_spec("badge", settings, outside=False, xbox_lod0=False)
        self.assertEqual(fallback.gloss, (0.2 * GLOSS_SPECULAR_SCALE, 24.0, 0.0, 0.0))
        # Default cabin badge & FH4 rear-window cockpit_badge (outside=True) still clip at 0.5 with ink=1.0.
        fh4_heater = decals.cockpit_spec("cockpit_badge", {}, outside=True, xbox_lod0=False)
        self.assertEqual(fh4_heater.clip, 0.5)
        self.assertEqual(fh4_heater.mode, (1.0, 1.0, 0.0, 0.0))
        # z_gauge_emissive_alpha reads cockpit_gauge_emissive_alpha settings.
        zg = decals.cockpit_spec("z_gauge_emissive_alpha", settings, outside=False)
        self.assertEqual(zg.clip, 0.5)
        self.assertAlmostEqual(zg.mode[0], 0.9)
        self.assertAlmostEqual(zg.gloss[0], 0.15 * GLOSS_SPECULAR_SCALE)
        self.assertEqual(zg.gloss[1], 40.0)

    def test_plan_cockpit_packs_pwl_and_fh4_srgb_and_filters_empty(self):
        import tempfile
        from pathlib import Path

        from dsfforza.convert import forza_materials as fm
        from dsfforza.convert.dsf_materials import GLOSS_SPECULAR_SCALE
        from dsfforza.formats import carbin, dds

        xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        # 64x64 atlas: opaque badge patch in [8..24, 8..24] with RGB=(100,100,100), A=255;
        # empty patch in [40..56, 40..56] with A=0.
        img = np.zeros((64, 64, 4), dtype=np.uint8)
        img[8:24, 8:24] = (128, 128, 128, 255)
        raw_bytes = img.tobytes()

        class _FakeAtlases:
            def get(self, _fam):
                return 64, 64, raw_bytes

        v_vis = [
            carbin.Vertex((0.0, 0.0, 0.0), (10 / 64, 10 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.1, 0.0, 0.0), (22 / 64, 10 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.1, 0.0), (10 / 64, 22 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
        ]
        v_empty = [
            carbin.Vertex((0.0, 0.0, 0.0), (42 / 64, 42 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.1, 0.0, 0.0), (54 / 64, 42 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.1, 0.0), (42 / 64, 54 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
        ]
        sub_cabin = carbin.SubSection("badge", 0, 4, xform, [0, 1, 2])
        sub_empty = carbin.SubSection("stripe_badge", 0, 4, xform, [0, 1, 2])
        sub_heater = carbin.SubSection("cockpit_badge", 0, 4, xform, [0, 1, 2])
        sec_int = carbin.Section("interior", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], v_vis, [sub_cabin])
        sec_hood = carbin.Section("hooda", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], v_empty, [sub_empty])
        sec_glassr = carbin.Section("glassR", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], v_vis, [sub_heater])

        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            # 1. FM4/FH1 PWL path: converts PWL->sRGB (100 -> LUT[100] > 120) and drops empty stripe_badge.
            plan_pwl = decals.plan_cockpit(
                folder,
                [sec_int, sec_hood],
                atlases=_FakeAtlases(),
                classifier=fm.classify_cockpit,
                outside=lambda s: s.name != "interior",
                settings={},
                lod0=True,
            )
            self.assertIn("cabin_badge", plan_pwl.materials)
            self.assertEqual(plan_pwl.materials["cabin_badge"][1].gloss, (0.0, 1.0, 0.0, 0.0))
            self.assertIn(id(sub_empty), plan_pwl.empty_subs)
            self.assertIn(("hooda", "stripe_badge"), plan_pwl.routed_keys)
            blob_pwl = plan_pwl.textures[fm.INTERIOR]
            self.assertEqual(blob_pwl[84:88], b"DXT5")
            self.assertTrue(struct.unpack_from("<I", blob_pwl, 108)[0] & 0x8000)
            pwl_dec = np.frombuffer(dds.decode_dds(blob_pwl)[2], np.uint8).reshape(*dds.decode_dds(blob_pwl)[1::-1], 4)
            # Map a vertex UV and verify the decoded texel is PWL-converted (> 120) and opaque.
            raw_u = np.array([[[16 / 64, 16 / 64], [16 / 64, 16 / 64], [16 / 64, 16 / 64]]], dtype=np.float64)
            lay = plan_pwl.layouts[fm.INTERIOR]
            keep, mapped, _, _ = lay.map_batch(raw_u, xform)
            self.assertIsNone(keep)
            single = lay.map_single(raw_u[0].tolist(), xform)
            self.assertIsNotNone(single)
            np.testing.assert_allclose(single[0], mapped[0], atol=1e-12)
            dw, dh = lay.dst_size
            px = pwl_dec[int(mapped[0, 0, 1] * dh), int(mapped[0, 0, 0] * dw)]
            expected_pwl = int(ls.PWL_TO_SRGB_LUT[128])
            self.assertLessEqual(abs(int(px[0]) - expected_pwl), 4)
            self.assertGreater(expected_pwl - 128, 5)
            self.assertGreaterEqual(int(px[3]), 250)

            # 2. FH4 scene_atlas path: preserves sRGB (~128) without double-PWL and separates glassR vs interior.
            with fm.scene_atlas(folder, 64, 64, raw_bytes):
                plan_fh4 = decals.plan_cockpit(
                    folder,
                    [sec_int, sec_glassr],
                    atlases=_FakeAtlases(),
                    classifier=fm.classify_cockpit,
                    outside=lambda s: s.name != "interior",
                    settings={},
                    lod0=True,
                )
            self.assertIn("cabin_badge", plan_fh4.materials)
            self.assertIn("ext_cockpit_badge", plan_fh4.materials)
            fh4_gloss = (0.17 * GLOSS_SPECULAR_SCALE, 20.0, 0.0, 0.0)
            for name in ("cabin_badge", "ext_cockpit_badge"):
                self.assertEqual(plan_fh4.materials[name][1].gloss, fh4_gloss)
            self.assertEqual(plan_fh4.materials["cabin_badge"][0], fm.INTERIOR)
            self.assertEqual(plan_fh4.materials["ext_cockpit_badge"][0], fm.NODAMAGE)
            blob_fh4 = plan_fh4.textures[fm.INTERIOR]
            fh4_w, fh4_h, fh4_raw = dds.decode_dds(blob_fh4)
            fh4_dec = np.frombuffer(fh4_raw, np.uint8).reshape(fh4_h, fh4_w, 4)
            _, mapped2, _, _ = plan_fh4.layouts[fm.INTERIOR].map_batch(raw_u, xform)
            px2 = fh4_dec[int(mapped2[0, 0, 1] * fh4_h), int(mapped2[0, 0, 0] * fh4_w)]
            self.assertLessEqual(abs(int(px2[0]) - 128), 4)

    def test_install_cockpit_and_fit_cockpit_sheds_mips_before_decimation(self):
        from dsfforza.formats import dds

        tpl = _template()
        tex_tpl = chnk.Entry(
            "TEXC",
            0,
            0,
            0,
            0,
            None,
            [
                chnk.Entry("UIDC", 0, 0, 0, 0, None, None, b"H" * 16),
                chnk.Entry("DXTC", 0, 0, 0, 0, None, None, b"\x00" * 16),
            ],
        )
        drsp = chnk.Entry("DRSP", 0, 0, 0, 0, None, [tex_tpl])
        big_dds = dds.dds_file(bytes([200, 100, 50, 255] * (64 * 64)), 64, 64, mips=4, fourcc=b"DXT5")
        data = decals.CockpitDecalPlan(
            textures={"interior": big_dds},
            min_bytes={"interior": decals._dds_sizes(64, 64, opaque=False)[1]},
            materials={"cabin_badge": ("interior", decals.cockpit_spec("badge", {}, outside=False))},
        )
        mat_uids, tex_uids, mat_layout = decals.install_cockpit(io.BytesIO(), drsp, tpl, data, b"\x11\x22\x33\x44")
        self.assertEqual(mat_layout[mat_uids["cabin_badge"]], (32, 5))
        # Shed 1 mip when texture > 4 KiB, then stop and keep remaining mips.
        dxtc = next(
            chnk.child(e, "DXTC")
            for e in drsp.children
            if e.tag == "TEXC" and chnk.child(e, "UIDC").payload == tex_uids["interior"]
        )
        orig_len = len(dxtc.payload)
        skipped, final_bytes = decals.fit_cockpit(
            drsp, tex_uids, lambda: len(dxtc.payload) > orig_len - 100, lambda _: None
        )
        self.assertEqual(skipped, {"interior": 1})
        self.assertLess(final_bytes["interior"], orig_len)
        self.assertEqual(struct.unpack_from("<II", dxtc.payload, 12), (32, 32))

    def test_cockpit_layout_drop_multi_rect_seam_and_wrap_consistency(self):
        """Regression tests for PR #1162 review fixes:
        1. map_single returns (None, 'drop') on alpha-0 triangles (never None).
        2. Multi-rect CockpitAtlasLayout returns per-rect offset tags on single-triangle calls
           so slow-path add_geometry splits shared pool vertices across rect seams.
        3. wrapped=True shifts degenerate triangles at lo==hi==1.0 consistently with _find_wrapped_regions.
        """
        from dsfforza.convert import forza2dsf
        from dsfforza.formats import carbin

        # Two opaque 16x16 patches at opposite corners of a 128x128 atlas -> packs into 2 rects.
        img = np.zeros((128, 128, 4), dtype=np.uint8)
        img[8:24, 8:24] = (200, 150, 100, 255)
        img[104:120, 104:120] = (100, 150, 200, 255)
        a128 = img[:, :, 3] >= 128
        s128 = np.pad(a128, ((1, 0), (1, 0))).cumsum(0, dtype=np.int32).cumsum(1, dtype=np.int32)
        rects = [
            (np.array([4, 4]), np.array([24, 24]), (0, 0)),
            (np.array([100, 100]), np.array([24, 24]), (32, 0)),
        ]
        lay = decals.CockpitAtlasLayout((128, 128), (64, 32), rects, summed_128=s128, alpha_128=a128)
        xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)

        # 1. Dropped alpha-0 triangle returns (None, "drop") instead of None.
        uvs_drop, tag_drop = lay.map_single([(0.5, 0.5), (0.52, 0.5), (0.5, 0.52)], xform)
        self.assertIsNone(uvs_drop)
        self.assertEqual(tag_drop, "drop")

        # 2. Single-triangle calls in distinct rects return distinct offset tuples (never collapsed to "decal"),
        # and add_geometry slow path splits a shared pool vertex across rect seams identically to the fast path.
        _, tag0 = lay.map_single([(12 / 128, 12 / 128), (20 / 128, 12 / 128), (12 / 128, 20 / 128)], xform)
        _, tag1 = lay.map_single([(108 / 128, 108 / 128), (116 / 128, 108 / 128), (108 / 128, 116 / 128)], xform)
        self.assertIsInstance(tag0, tuple)
        self.assertIsInstance(tag1, tuple)
        self.assertNotEqual(tag0, tag1)
        # Synthetic two-rect seam sharing pool vertex 0 (same pool & uv0 on a boundary, routed to two rects):
        # verify slow-path remap key separates the two rect tags instead of welding vertex 0.
        mat_uid = b"D" * 8
        seam_lay = decals.CockpitAtlasLayout(
            (128, 128),
            (64, 32),
            [
                (np.array([0, 0]), np.array([32, 32]), (0, 0)),
                (np.array([16, 0]), np.array([32, 32]), (32, 0)),
            ],
        )
        verts = [
            carbin.Vertex((0.0, 0.0, 0.0), (20 / 128, 12 / 128), (0.8, 0.9), (0.0, 1.0, 0.0)),  # shared v0
            carbin.Vertex((0.1, 0.0, 0.0), (8 / 128, 12 / 128), (0.8, 0.9), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.1, 0.0), (8 / 128, 20 / 128), (0.8, 0.9), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.2, 0.0, 0.0), (40 / 128, 12 / 128), (0.8, 0.9), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.2, 0.1, 0.0), (40 / 128, 20 / 128), (0.8, 0.9), (0.0, 1.0, 0.0)),
        ]
        sub = carbin.SubSection("badge", 0, 4, xform, [0, 1, 2, 0, 3, 4])
        sec = carbin.Section("interior", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], verts, [sub])
        route = decals.Route("cabin_badge", np.zeros((2, 3, 2)), np.ones(2, bool), lod=0)

        class _SeamBinding:
            paint_uv = (0.0, 0.0)

            def __init__(self):
                self.decals = {id(sub): route}

            def material(self, *_a):
                return mat_uid

            def sub_uv_batch(self, _s, u, _k, raw):
                return seam_lay.map_batch(raw, u.uv_transform)

            def sub_uv_fn(self, _s, u):
                return lambda _k, raw: seam_lay.map_single(raw, u.uv_transform)

        b_fast = forza2dsf.Builder(b"fast", layout={mat_uid: (32, 5)})
        b_slow = forza2dsf.Builder(b"slow", layout={mat_uid: (32, 5)})
        forza2dsf.add_geometry(b_fast, [sec], 0, forza2dsf.Placement(0.0, 0.0), wheel=False, textures=_SeamBinding())
        forza2dsf.add_geometry(
            b_slow, [sec], 0, forza2dsf.Placement(0.0, 0.0), wheel=False, textures=_SeamBinding(), keep=lambda *_: True
        )
        self.assertEqual(bytes(b_fast.buffers[32]), bytes(b_slow.buffers[32]))
        self.assertEqual(list(b_fast.indices), list(b_slow.indices))
        # Shared vertex 0 must be split across the two rects -> 6 unique vertices (not 5!).
        self.assertEqual(len(b_slow.buffers[32]) // 32, 6)

        # 3. Wrapped family shifts a degenerate triangle at u=v=1.0 to 0.0 matching _find_wrapped_regions.
        wrap_uv = np.array(
            [
                [[1.0, 1.0], [1.0, 1.0], [1.0, 1.0]],
                [[1.05, 0.05], [1.10, 0.05], [1.05, 0.10]],
            ],
            dtype=np.float64,
        )
        found = decals._find_wrapped_regions(wrap_uv, 64, 64)
        self.assertIsNotNone(found)
        w_lay_data = decals._layout(wrap_uv, 64, 64)
        self.assertIsNotNone(w_lay_data)
        dw, dh, expected_mapped, w_rects = w_lay_data
        w_layout = decals.CockpitAtlasLayout((64, 64), (dw, dh), w_rects, wrapped=True)
        _, got_mapped, _, _ = w_layout.map_batch(wrap_uv[:1], xform)
        np.testing.assert_allclose(got_mapped[0], expected_mapped[0], atol=1e-12)
        single_uv, _ = w_layout.map_single(wrap_uv[0].tolist(), xform)
        np.testing.assert_allclose(single_uv, expected_mapped[0], atol=1e-12)

    def test_reference_decal_matches_vehicle_material_for_body_and_stripe_badge(self):
        """Issue #1067: forza_render._reference_decal sets program='paint' and stripe_badge coat optics."""
        from types import SimpleNamespace

        from dsfforza.harness import forza_render as fr

        p = cr.Paint((0.01,) * 3, (0.001,) * 3, 5.0, (0.55 / 2.55) ** 2, reflection=1.0)
        tex = np.full((2, 2, 4), [222 / 255, 194 / 255, 139 / 255, 1.0], np.float32)
        view = SimpleNamespace(eye_dir=np.array([0.0, 0.0, -1.0]))
        light = np.array([0.0, 0.0, 1.0], np.float32)
        nn = np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0], [0.0, 0.0, 1.0]], np.float32)
        rr = np.array(
            [[0.0, 0.0, -1.0], [np.sqrt(1 - 0.3**2), 0.0, -0.3], [np.sqrt(1 - 0.1**2), 0.0, -0.1]], np.float32
        )
        uv = np.full((3, 2), 0.5, np.float32)
        occ = np.ones(3, np.float32)
        lighting = cr.Lighting(ambient=1.0, key=1.0, env=1.0)

        for tech, settings in (
            ("body", {}),
            ("body_2", {}),
            ("body_3", {"body_3": {"PaintScale": 0.4}}),
            ("stripe_badge", {}),
            ("stripe_badge", {"stripe_badge": {"PaintScale": 0.1, "FresnelIndex": 1.0, "FresnelScalar": 0.0}}),
        ):
            s = decals.spec(tech, settings)
            built = cr.Material("textured", tex, (0, 0, 0))
            info = {
                "vec4s": {"g_v4DecalMode": s.mode, "g_v4DecalTint": s.tint, "g_v4DecalGloss": s.gloss},
                "floats": {"g_fAlphaClip": s.clip},
                "path": f"FORZA_Decal_{tech}",
            }
            cr._configure_vehicle_material(built, bytes(8), info, tech, None, p, physical=True)
            built.pwl = True

            ref = cr.Material(
                "textured", tex, (0, 0, 0), program="forza_paint" if tech != "stripe_badge" else "forza_textured"
            )
            fr._reference_decal(ref, tech, settings.get(tech, {}), fm.gloss_params(settings, tech), p, wheel=False)

            self.assertEqual(ref.program, "paint", tech)
            self.assertEqual(ref.alpha_test, built.alpha_test, tech)
            self.assertEqual(ref.decal_coat, built.decal_coat, tech)
            self.assertEqual(ref.shading, built.shading, tech)

            out_built, f_built = cr._shade_physical(built, view, light, nn, uv, occ, rr, lighting)
            out_ref, f_ref = cr._shade_physical(ref, view, light, nn, uv, occ, rr, lighting)
            np.testing.assert_allclose(out_ref, out_built, atol=1e-6, err_msg=tech)
            np.testing.assert_allclose(f_ref, f_built, atol=1e-6, err_msg=tech)

    def test_plan_cockpit_dial_alpha_sheet_wrapped_layout_and_fail_closed(self):
        import tempfile
        from pathlib import Path

        from dsfforza.convert import fh4_dials
        from dsfforza.convert import forza_materials as fm
        from dsfforza.formats import carbin, dds

        xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        # 64x64 already-sRGB dial overlay: opaque patch wrapping across v=1.0 -> [0..8] and [56..64].
        img = np.zeros((64, 64, 4), dtype=np.uint8)
        img[:8, 8:24] = (128, 64, 200, 255)
        img[56:, 8:24] = (128, 64, 200, 255)
        sheet = fh4_dials.DialAlphaSheet("shared_dial.swatchbin", img)

        # Triangle straddling v=1.0 (0.94..1.06) on interior + another triangle on steering_wheel,
        # plus an all-transparent triangle and a malformed DialAlphaSheet (fail closed).
        v_wrap = [
            carbin.Vertex((0.0, 0.0, 0.0), (12 / 64, 60 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.1, 0.0, 0.0), (20 / 64, 60 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.1, 0.0), (16 / 64, 68 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
        ]
        v_empty = [
            carbin.Vertex((0.0, 0.0, 0.0), (36 / 64, 30 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.1, 0.0, 0.0), (44 / 64, 30 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.1, 0.0), (40 / 64, 38 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
        ]
        sub_int = carbin.SubSection("z_gauge_emissive_alpha", 0, 4, xform, [0, 1, 2])
        sub_int.dial_alpha = sheet
        sub_sw = carbin.SubSection("z_gauge_emissive_alpha", 0, 4, xform, [0, 1, 2])
        sub_sw.dial_alpha = sheet
        sub_empty = carbin.SubSection("z_gauge_emissive_alpha", 0, 4, xform, [0, 1, 2])
        sub_empty.dial_alpha = sheet

        sec_int = carbin.Section("interior", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], v_wrap, [sub_int])
        sec_sw = carbin.Section("steering_wheel", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], v_wrap, [sub_sw])
        sec_emp = carbin.Section("interior_2", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], v_empty, [sub_empty])

        class _NoAtlases:
            def get(self, _fam):
                raise AssertionError("dial_alpha should not read fm.INTERIOR atlas")

        with tempfile.TemporaryDirectory() as td:
            plan = decals.plan_cockpit(
                Path(td),
                [sec_int, sec_sw, sec_emp],
                atlases=_NoAtlases(),
                classifier=fm.classify_cockpit,
                outside=lambda _s: False,
                settings={},
                lod0=True,
            )
            # Both valid subsections share ONE dial_alpha_0 DXT5 family & material.
            self.assertEqual(list(plan.textures), ["dial_alpha_0"])
            self.assertEqual(list(plan.materials), ["cabin_z_gauge_emissive_alpha_0"])
            self.assertEqual(plan.materials["cabin_z_gauge_emissive_alpha_0"][1].clip, 0.5)
            self.assertIn(id(sub_int), plan.sub_info)
            self.assertIn(id(sub_sw), plan.sub_info)
            self.assertIn(id(sub_empty), plan.empty_subs)
            self.assertIn(("interior", "z_gauge_emissive_alpha"), plan.routed_keys)
            self.assertIn(("steering_wheel", "z_gauge_emissive_alpha"), plan.routed_keys)
            blob = plan.textures["dial_alpha_0"]
            self.assertEqual(blob[84:88], b"DXT5")
            self.assertTrue(struct.unpack_from("<I", blob, 108)[0] & 0x8000)
            w, h, raw = dds.decode_dds(blob)
            dec = np.frombuffer(raw, np.uint8).reshape(h, w, 4)
            lay = plan.layouts["dial_alpha_0"]
            self.assertTrue(lay.wrapped)
            # Verify wrapped triangle maps onto the sRGB (128, 64, 200, 255) patch with NO PWL distortion.
            raw_u = np.array([[[12 / 64, 60 / 64], [20 / 64, 60 / 64], [16 / 64, 68 / 64]]], dtype=np.float64)
            _, mapped, _, _ = lay.map_batch(raw_u, xform)
            for corner in mapped[0]:
                cx, cy = int(corner[0] * w), int(corner[1] * h)
                self.assertTrue(0 <= cx < w and 0 <= cy < h)
                px = dec[cy, cx]
                self.assertLessEqual(abs(int(px[0]) - 128), 4)
                self.assertLessEqual(abs(int(px[1]) - 64), 4)
                self.assertGreaterEqual(int(px[3]), 250)

            # Two-stage encode via cockpit.body_art.plan_cockpit_decals (encode=False -> _encode_cockpit_plan)
            # must preserve inline_images and never fall through to atlases.get("dial_alpha_0").
            from dsfforza.convert.cockpit import body_art

            plan2 = body_art.plan_cockpit_decals(
                Path(td),
                [sec_int, sec_sw, sec_emp],
                atlases=_NoAtlases(),
                classifier=fm.classify_cockpit,
                outside=lambda _s: False,
                settings={},
                lod0=True,
            )
            self.assertEqual(plan2.textures["dial_alpha_0"], blob)
            self.assertIsNone(decals._cockpit_family_image(_NoAtlases(), {}, "dial_alpha_99"))

    def test_plan_cockpit_dial_alpha_fail_closed_into_empty_subs(self):
        import tempfile
        from pathlib import Path

        from dsfforza.convert import fh4_dials
        from dsfforza.convert import forza_materials as fm
        from dsfforza.formats import carbin

        xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        ok_verts = [
            carbin.Vertex((0.0, 0.0, 0.0), (0.1, 0.1), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.1, 0.0, 0.0), (0.5, 0.1), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.1, 0.0), (0.3, 0.5), (0.0, 0.0), (0.0, 1.0, 0.0)),
        ]
        nan_verts = [
            carbin.Vertex((0.0, 0.0, 0.0), (float("nan"), 0.5), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.1, 0.0, 0.0), (0.5, 0.5), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.1, 0.0), (0.5, 0.6), (0.0, 0.0), (0.0, 1.0, 0.0)),
        ]
        sub_bad = carbin.SubSection("z_gauge_emissive_alpha", 0, 4, xform, [0, 1, 2])
        sub_bad.dial_alpha = fh4_dials.DialAlphaSheet("bad", np.zeros((4, 4, 3), dtype=np.uint8))
        sub_bad_dtype = carbin.SubSection("z_gauge_emissive_alpha", 0, 4, xform, [0, 1, 2])
        sub_bad_dtype.dial_alpha = fh4_dials.DialAlphaSheet("bad_dtype", np.zeros((4, 4, 4), dtype=np.float32))
        sub_bad_small = carbin.SubSection("z_gauge_emissive_alpha", 0, 4, xform, [0, 1, 2])
        sub_bad_small.dial_alpha = fh4_dials.DialAlphaSheet("bad_small", np.zeros((2, 4, 4), dtype=np.uint8))
        sub_bad_uv = carbin.SubSection("z_gauge_emissive_alpha", 0, 4, xform, [0, 1, 2])
        sub_bad_uv.dial_alpha = fh4_dials.DialAlphaSheet("ok", np.full((8, 8, 4), 255, dtype=np.uint8))

        sec_bad = carbin.Section(
            "interior", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], ok_verts, [sub_bad, sub_bad_dtype, sub_bad_small]
        )
        sec_nan = carbin.Section("interior_nan", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], nan_verts, [sub_bad_uv])

        class _NoAtlases:
            def get(self, _fam):
                raise AssertionError("rejected dial_alpha must not fall back to scene_atlas")

        with tempfile.TemporaryDirectory() as td:
            plan = decals.plan_cockpit(
                Path(td),
                [sec_bad, sec_nan],
                atlases=_NoAtlases(),
                classifier=fm.classify_cockpit,
                outside=lambda _s: False,
                settings={},
                lod0=True,
            )
            self.assertEqual(plan.textures, {})
            for rejected in (sub_bad, sub_bad_dtype, sub_bad_small, sub_bad_uv):
                self.assertNotIn(id(rejected), plan.sub_info)
                self.assertIn(id(rejected), plan.empty_subs)

    def test_plan_and_install_cockpit_banner_forza_trim_lod1_and_fail_closed(self):
        import tempfile
        from pathlib import Path

        from dsfforza.convert import decal_shaders as fx
        from dsfforza.convert import forza_materials as fm
        from dsfforza.convert.fh4.sheets import BannerSheet
        from dsfforza.formats import carbin, dds

        xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        # 16x16 banner with fractional alpha < 128 (must NOT be culled by summed_128!) and wrapped UVs.
        img = np.zeros((16, 16, 4), dtype=np.uint8)
        img[:, :, :3] = (40, 80, 200)
        img[:, :, 3] = 64  # < 128, would be dropped if summed_128 culling ran!
        sheet = BannerSheet(("banner_diff", None, False, True, (0.0, 0.0, 0.0), 0.25), img)

        v_wrap = [
            carbin.Vertex((0.0, 0.0, 0.0), (-0.05, 0.1), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.1, 0.0, 0.0), (1.10, 0.1), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.1, 0.0), (0.50, 0.9), (0.0, 0.0), (0.0, 1.0, 0.0)),
        ]
        v_nan = [
            carbin.Vertex((0.0, 0.0, 0.0), (float("nan"), 0.5), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.1, 0.0, 0.0), (0.5, 0.5), (0.0, 0.0), (0.0, 1.0, 0.0)),
            carbin.Vertex((0.0, 0.1, 0.0), (0.5, 0.6), (0.0, 0.0), (0.0, 1.0, 0.0)),
        ]
        sub_ok = carbin.SubSection("interior_banner.fh4", 0, 4, xform, [0, 1, 2])
        sub_ok.banner_sheet = sheet
        sub_bad = carbin.SubSection("interior_banner.fh4", 0, 4, xform, [0, 1, 2])
        sub_bad.banner_sheet = BannerSheet(("bad",), np.zeros((2, 4, 4), dtype=np.uint8))
        sub_nan = carbin.SubSection("interior_banner.fh4", 0, 4, xform, [0, 1, 2])
        sub_nan.banner_sheet = sheet

        sec_ok = carbin.Section("window_trim", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], v_wrap, [sub_ok, sub_bad])
        sec_nan = carbin.Section("interior", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], v_nan, [sub_nan])

        class _NoAtlases:
            def get(self, _fam):
                raise AssertionError("banner_sheet should not read scene_atlas")

        with tempfile.TemporaryDirectory() as td:
            plan = decals.plan_cockpit(
                Path(td),
                [sec_ok, sec_nan],
                atlases=_NoAtlases(),
                classifier=fm.classify_cockpit,
                outside=lambda s: s.name == "window_trim",
                settings={},
                lod0=True,
            )
            self.assertEqual(list(plan.textures), ["banner_0"])
            self.assertEqual(list(plan.materials), ["cabin_interior_banner_0"])
            self.assertEqual(plan.materials["cabin_interior_banner_0"][1].clip, 0.0)
            self.assertIn(id(sub_ok), plan.sub_info)
            self.assertIn(id(sub_bad), plan.empty_subs)
            self.assertIn(id(sub_nan), plan.empty_subs)
            # Fractional alpha < 128 must NOT be culled by CockpitAtlasLayout.
            lay = plan.layout_for(plan.sub_info[id(sub_ok)])
            self.assertIsNone(lay.summed_128)
            raw_u = np.array([[[-0.05, 0.1], [1.10, 0.1], [0.50, 0.9]]], dtype=np.float64)
            keep, mapped, _, _ = lay.map_batch(raw_u, xform)
            self.assertIsNone(keep)
            np.testing.assert_allclose(mapped, raw_u)

            # Verify install_cockpit emits FORZA_Trim_LOD1, flag 7, optics_order = -3, and blend states.
            tpl = _template()
            tex_tpl = chnk.Entry(
                "TEXC",
                0,
                0,
                0,
                4,
                b"",
                children=[
                    chnk.Entry("UIDC", 0, 0, 8, 0, b"", payload=bytes(8)),
                    chnk.Entry("DXTC", 0, 0, 128, 4, b"", payload=dds.dds_header(4, 4, 1)),
                ],
            )
            drsp = chnk.Entry("DRSP", 0, 0, 0, 4, b"", children=[tex_tpl])
            optics_order: dict[bytes, int] = {}
            mat_uids, _, mat_layout = decals.install_cockpit(
                io.BytesIO(), drsp, tpl, plan, b"\x11\x22\x33\x44", optics_order=optics_order
            )
            m_uid = mat_uids["cabin_interior_banner_0"]
            self.assertEqual(mat_layout[m_uid], (32, 7))
            self.assertEqual(optics_order[m_uid], -3)
            maco = next(e for e in drsp.children if e.tag == "MACO" and chnk.child(e, "MAHE").payload[:8] == m_uid)
            colour_marc = next(
                m
                for m in maco.children
                if m.tag == "MARC"
                and struct.unpack_from("<I", chnk.child(m, "MARH").payload)[0] not in (fx.DAMAGED_DEPTH, fx.CLEAN_DEPTH)
            )
            gpch_uid = chnk.child(colour_marc, "MARH").payload[16:24]
            self.assertEqual(gpch_uid, fx.TRIM_UIDS[fx.TRIM_EXTERIOR])
            from dsfforza.convert import dsf_materials as dm

            marps = {
                p.name: p.value for e in colour_marc.children if e.tag == "MARP" for p in (dm.parse_marp(e.payload),)
            }
            self.assertEqual(struct.unpack_from("<f", marps["g_fAlphaClip"])[0], 0.0)
            self.assertEqual(struct.unpack_from("<II", marps["rs_alphablendenable"])[1], 1)
            self.assertEqual(struct.unpack_from("<II", marps["rs_zwriteenable"])[1], 0)
            self.assertEqual(struct.unpack_from("<II", marps["SortMode"])[1], 1)
