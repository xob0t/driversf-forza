"""Exterior race trims, using synthetic settings and texture blocks."""

from __future__ import annotations

import io
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

import numpy as np
from tests.test_cutout import _make_atlas, _make_badge_section
from tests.test_decals import _template
from tests.test_dsfcar import vehc
from tests.test_lamp_shaders import _container, _leaf

from dsfforza.build import dsfcar, port_car
from dsfforza.convert import cutout, decals, lamp_shaders, trims
from dsfforza.convert import decal_shaders as fx
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.forza2dsf import geometry
from dsfforza.formats import carbin, chnk, dds, upvh, xds
from dsfforza.game import car_render as cr


class TrimTests(unittest.TestCase):
    def test_partial_cache_and_car_overrides(self):
        with TemporaryDirectory() as temp:
            cache = Path(temp)
            car = cache / "fh1" / "car"
            car.mkdir(parents=True)
            self.assertIsNone(port_car.extract_trim_media([], "FH1", cache))
            self.assertFalse(trims.settings(car))
            base = car.parent / trims.FOLDER
            path = base / trims.DEFAULTS
            path.parent.mkdir(parents=True)
            path.write_text(
                '<ShaderSettings><grille2_alpha><GrilleScale value="1"/><GrilleColor r="1" g="0" b="0"/></grille2_alpha></ShaderSettings>'
            )
            (car / "ShaderSettings.xml").write_text(
                '<ShaderSettings><grille2_alpha><GrilleScale value="-0.68"/><GrilleColor g="0.5"/></grille2_alpha></ShaderSettings>'
            )
            self.assertNotIn("grille2_alpha", trims.settings(car))
            for name in trims.INPUTS - {trims.DEFAULTS}:
                (base / name).touch()
            self.assertEqual(port_car.extract_trim_media([], "FH1", cache), base)
            s = trims.surface("grille2_alpha", trims.settings(car)["grille2_alpha"])
            np.testing.assert_allclose(s.tint[:3], fm.srgb_to_linear([1, 0.5, 0]))
            self.assertEqual(s.scale, -0.68)
            self.assertEqual(s.clip, 0.5)
            uv = np.array([[[3.0, -2.0], [9.0, 7.0], [1.0, 1.0]]])
            expected = uv * s.scale
            offset = trims.transform(uv, "grille2_alpha.xds", s.scale)
            np.testing.assert_allclose(uv + offset, expected)
            np.testing.assert_equal(np.rint(offset), offset)

    def test_partial_media_keeps_legacy_grille_cut(self):
        # In-range UVs can resolve to nodamage. Keep the exact legacy
        # geometry cut for the missing grille even if its sibling is native.
        atlas = _make_atlas(64, lambda x, _y: x < 16)
        for tech in trims.CLIPPED:
            section = _make_badge_section([(8, 8), (24, 8), (8, 24)])
            section.subsections[0].material = tech
            car = SimpleNamespace(folder=Path("car"), body=[section])
            _, legacy = cutout.cut_alpha_tested(car.body, atlas, lods={1}, native=decals.CUTOUT)
            self.assertTrue(legacy)
            with (
                mock.patch.object(fm, "AtlasCache", return_value=atlas),
                mock.patch.object(trims, "settings", return_value=dict.fromkeys(trims.CLIPPED - {tech})),
            ):
                self.assertEqual(decals.prepare_body(car, {1})[1], legacy)
            with (
                mock.patch.object(fm, "AtlasCache", return_value=atlas),
                mock.patch.object(trims, "settings", return_value={tech: {}}),
            ):
                body, cut, _ = decals.prepare_body(car, {1})
                self.assertFalse(cut)
                self.assertIs(body[0], section)

    def test_crushed_fibre_uses_normal_angles_before_decal_scale(self):
        for name in fx.TRIM_UIDS:
            src = lamp_shaders.HLSL_SOURCES[name]
            transform = src.split("float3 transform(", 1)[1].split("}", 1)[0]
            self.assertEqual(transform.count("float2 a = angles.xy + damage.x * angles.zw;"), 1)
            self.assertIn("float3 n = float3(sin(a.y)*sin(a.x)", transform)
            self.assertIn("float3 polar = float3(sin(a.y)*cos(a.x)", transform)
            self.assertIn("float3 azimuth = float3(cos(a.y), 0, -sin(a.y))", transform)
            self.assertIn("axis = float3(dot(x.xyz,fibre)", transform)
            self.assertLess(
                src.index("transform(v,wn,o.damage, o.fibre)"), src.index("o.damage.x *= g_hDecalDamageScale")
            )
            self.assertNotIn("o.damage.x*", src)

        base = np.array([1.1, -0.2])
        delta = np.array([0.74, 0.47])
        damage = 0.8
        u, v = base + damage * delta
        normal = [np.sin(v) * np.sin(u), np.cos(u), np.cos(v) * np.sin(u)]

        def tangent(amount):
            a, b = base + amount * delta
            polar = np.array([np.sin(b) * np.cos(a), -np.sin(a), np.cos(b) * np.cos(a)])
            azimuth = np.array([np.cos(b), 0, -np.sin(b)])
            return polar * np.cos(0.6) + azimuth * np.sin(0.6)

        self.assertAlmostEqual(np.dot(normal, tangent(damage)), 0)
        for scale in (0.0, 0.25):
            self.assertNotAlmostEqual(np.dot(normal, tangent(damage * scale)), 0)

    def test_dxn_axes_and_linear_caps(self):
        blocks = bytes([80, 0]) + bytes(6) + bytes([171, 0]) + bytes(6)
        with mock.patch.object(xds, "untile", return_value=(blocks, 4, 4, b"ATI2")):
            path = mock.Mock()
            pixels = trims.normal_image(path)
            np.testing.assert_equal(pixels[:, :, 3], 80)
            np.testing.assert_equal(pixels[:, :, 1], 171)
            data = trims.normal_map(path)
        self.assertEqual(data[128:136], blocks[:8])
        self.assertFalse(struct.unpack_from("<I", data, 108)[0] & 0x8000)
        self.assertEqual(data[84:88], b"DXT5")

    def test_tangent_angle_in_last_half(self):
        q = np.array([[0, 0, 0, 1], [1, 2, 3, 4]], np.int16)
        rotation = np.stack([cr._quat_matrix(row) for row in q])
        normals = rotation[:, :, 0]
        pool = SimpleNamespace(quaternions=q)
        with mock.patch.object(carbin, "pool_arrays", return_value=(None, normals)):
            angles = trims.angles(pool, slice(None))
        buf = geometry._store_angles(bytes(64), [angles])
        self.assertEqual(buf[:30] + buf[32:62], bytes(60))
        a = np.ndarray((2, 1), "<f2", buf, 30, strides=(32, 2)).astype(float)
        n = normals * [-1, 1, -1]
        phi = np.arctan2(n[:, 0], n[:, 2])
        axis = np.column_stack((np.cos(phi), np.zeros(2), -np.sin(phi)))
        t = np.cross(axis, n) * np.cos(a) + axis * np.sin(a)
        np.testing.assert_allclose(t, rotation[:, :, 2] * [-1, 1, -1], atol=0.001)
        np.testing.assert_allclose(np.cross(t, n), rotation[:, :, 1] * [-1, 1, -1], atol=0.001)

    def test_both_lods_share_grille_coverage_and_distinct_weave(self):
        uids = set(fx.UIDS.values()) | set(fx.TRIM_UIDS.values())
        for kind in (0, 2):
            for name in ("grille2_alpha", "grille1", "carbon_fiber2", "black"):
                with self.subTest(kind=kind, name=name):
                    clip = 0.5 if name == "grille2_alpha" else -1.0
                    surface = trims.Surface(clip, *[(0.0,) * 4] * 4, 0.0, 1.0)

                    def check(normal, name=name, surface=surface, kind=kind):
                        maco = decals._maco(
                            io.BytesIO(), _template(), bytes(8), name, b"T" * 8, surface, kind == 2, normal
                        )
                        return upvh._check_decal_maco(None, kind, decals.PREFIX + name, maco, uids, uids)

                    self.assertEqual(check(b"N" * 8), ([], []))
                    if name in trims.CARBON:
                        self.assertTrue(check(b"T" * 8)[1])

    def test_trim_requirement_independent_of_earlier_effects(self):
        full = vehc(1)
        header = struct.pack("<I12x8s16x", 0, fx.TRIM_UIDS[fx.TRIM_FULL])
        maco = _container("MACO", [_container("MARC", [_leaf("MARH", header)])])
        full.children.append(_container("MDXN", [_container("DRSP", [maco])]))
        stream = io.BytesIO()
        chnk.write_chunk(stream, None, [full, vehc(None), vehc(None)])
        data = stream.getvalue()
        self.assertEqual(dsfcar.shader_requirements(data), [fx.TRIM_CAPABILITY])
        self.assertTrue(dsfcar._shader_problems(data, [fx.CAPABILITY]))
        self.assertFalse(dsfcar._shader_problems(data, [fx.TRIM_CAPABILITY]))

    def test_thread_selection_and_opaque_vs_frame(self):
        # Same unit-light inputs as the independent Xenos experiment in the notes.
        texture = np.array([[[1, 1, 1, 0], [1, 1, 1, 1]]], float)
        m = cr.Material("textured", texture, np.zeros(3))
        m.weave = np.full_like(texture, 0.5)
        uv = np.array([[0.0, 0.0], [0.5, 0.0]])
        n = np.array([[1.0, 0.0, 0.0]] * 2)
        t = np.array([[0.0, 1.0, 0.0]] * 2)
        eye = np.array([[0.8, 0.6, 0.0]] * 2)
        view = SimpleNamespace(eye_dir=-eye[0])

        def shade(mode, axis=None):
            m.trim = trims.Surface(-1.0, mode, (0.1, 0.1, 0.1, 0), (0, 0, 0, 12), (0.5, 0.5, 0.5, 0), 0.0, 1.0)
            c, _ = cr._shade_trim(m, view, n[0], n, uv, np.ones(2), -eye, cr.Lighting(ambient=0, env=0), axis)
            return c[:, 0] / cr.KEY_POWER

        np.testing.assert_allclose(shade((0, 0, 0, 1), t), [0.30, 0.42])
        np.testing.assert_allclose(shade((0, 0, 0, 1), -t), [0.30, 0.18])
        np.testing.assert_allclose(shade((1, 0, 0, 0)), [0.1, 0.1])
        np.testing.assert_allclose(shade((1, 1, 0, 0)), [0, 0.1])
        np.testing.assert_allclose(shade((0, 0, 1, 0)), [0, 0])

    def test_plate_features_stay_on_planning_copy_only(self):
        body = [
            SimpleNamespace(
                subsections=[
                    SimpleNamespace(material="misc", lod=1),
                    SimpleNamespace(material="badge", lod=1),
                    SimpleNamespace(material="frame", lod=3),
                ]
            )
        ]
        car = SimpleNamespace(body=body, folder=Path("car"))
        tagged = [object()]
        with (
            mock.patch.object(trims, "settings", return_value={"misc": {}, "frame": {}}),
            mock.patch("dsfforza.convert.cutout.cut_alpha_tested", return_value=(body, {})),
            mock.patch(
                "dsfforza.convert.trim_art.split_trim_art", side_effect=[(body, {}), (body, {}), (tagged, {})]
            ) as split,
        ):
            self.assertIs(decals.prepare_body(car, {1, 3})[0], body)
            self.assertIs(decals.prepare_body(car, {1, 3}, for_plates=True)[0], tagged)
            self.assertEqual(split.call_args.kwargs, {"native": {"badge"}, "lods": {1}})
            self.assertIs(decals.plate_body(body, car.folder, {3}), body)
            self.assertEqual(split.call_count, 3)

    def test_per_entry_trim_uids_keep_aliases_and_shadow(self):
        surface = trims.Surface(-1.0, *[(0.0,) * 4] * 4, 0.0, 1.0)
        plan = decals.Plan()
        for i, (name, lod) in enumerate(
            [("frame", 1), ("frame.coarse", 3), ("bottom", 4), ("misc", 1), ("misc", 3), ("wheel_emblem", 2)]
        ):
            plan.routes[i] = decals.Route(name, np.empty(0), np.empty(0), lod=lod)
            plan.materials[name] = ("same_map", None if name == "wheel_emblem" else surface)
        for lods, expected, routes in [
            ({1}, [0, 3, 4], {0, 3, 4, 5}),
            ({3, 4}, [1, 2, 3, 4], {1, 2, 3, 4, 5}),
            ({1, 3, 4}, list(range(5)), set(range(6))),
        ]:
            selected, materials = plan.for_lods(lods)
            self.assertEqual(set(selected), routes)
            self.assertEqual([i for i, *_ in materials], expected)

    def test_coarse_wrapping_cannot_shrink_engine_chart(self):
        # One distant vent crosses the whole atlas. Keep the close UV derivatives
        # exactly, preserving the original frame alpha separately from RGB trim.
        near = np.array([[[0.25, 0.25], [0.25, 0.375], [0.375, 0.375]]])
        far = near * 16 - 3
        mask = np.ones(1, bool)
        frame = decals.Route("frame", near.copy(), mask, lod=1)
        vent = decals.Route("frame", far.copy(), mask, lod=3)
        engine = decals.Route("frame", near.copy(), mask, lod=3)
        misc = decals.Route("misc", near.copy(), mask, lod=1)
        image = np.full((128, 128, 4), 127, np.uint8)
        data = dds.dds_file(image.tobytes(), 128, 128)
        result = decals.Plan(materials={"frame": ("nodamage", None), "misc": ("nodamage", None)})
        with (
            mock.patch.object(fm, "texture_path", return_value=mock.Mock()),
            mock.patch.object(xds, "untile", return_value=(data[128 : 128 + 128**2], 128, 128, b"DXT5")),
        ):
            decals._pack_body(result, Path(), image, [frame, vent, engine, misc])
        self.assertEqual(engine.name, "frame")
        np.testing.assert_array_equal(engine.uv, frame.uv)
        self.assertEqual(vent.name, "frame.coarse")
        self.assertEqual(result.materials[vent.name][0], "nodamage")
        np.testing.assert_equal(vent.uv, far)
        for r, fmt in ((frame, b"DXT5"), (misc, b"DXT1")):
            blob = result.textures[result.materials[r.name][0]]
            self.assertEqual(blob[84:88], fmt)
            h, w = struct.unpack_from("<II", blob, 12)
            self.assertLess(w * h, 128**2)
            np.testing.assert_allclose((r.uv * (w, h) - r.regions[:, None, :]), near * 128)
            child = decals._next_mip(blob)
            self.assertEqual(child[84:88], fmt)
            self.assertEqual(child[128:], blob[128 + struct.unpack_from("<I", blob, 20)[0] :])

    def test_global_tiles_give_room_to_near_art_then_reclaim_spare(self):
        blobs = [dds.dds_file(bytes(w * w * 4), w, w, fourcc=b"DXT1") for w in (64, 32)]
        textures = [_leaf("DXTC", b) for b in blobs]
        names = ["trim_frame", "undercarriage.xds"]
        uids = [bytes([i]) * 8 for i in range(2)]
        drsp = _container("DRSP", [_container("TEXC", [_leaf("UIDC", uid), tex]) for uid, tex in zip(uids, textures)])
        full = _container("VEHC", [_container("MDXN", [drsp])])
        report = {"uids": {name: uid.hex() for name, uid in zip(names, uids)}, "bytes": {}}
        limit = len(blobs[0]) + len(decals._next_mip(blobs[1]))

        def check(_):
            return ["MDXN overflow"] if sum(len(t.payload) for t in textures) > limit else []

        decals.fit(full, report, check, lambda _: None)
        self.assertFalse(check(full))
        self.assertEqual(textures[0].payload, blobs[0])
        self.assertEqual(report["mips_skipped"], {"undercarriage.xds": 1})

    def test_triangle_level_coarse_split_and_overhead_gate(self):
        from dsfforza.convert import dsf_materials as dm

        # Mixed far-LOD subsection: 1 triangle fits in the near frame footprint,
        # 1 triangle spans > 1 tile. Only the outlier triangle routes to .coarse.
        near_tri = np.array([[[0.25, 0.25], [0.25, 0.375], [0.375, 0.375]]])
        wrap_tri = near_tri * 16 - 3
        mixed_uv = np.concatenate((near_tri, wrap_tri))
        r_near = decals.Route("frame", near_tri.copy(), np.ones(1, bool), lod=1)
        r_mix = decals.Route("frame", mixed_uv.copy(), np.ones(2, bool), lod=3)
        image = np.full((128, 128, 4), 127, np.uint8)
        data = dds.dds_file(image.tobytes(), 128, 128)
        result = decals.Plan(
            routes={1: r_near, 2: r_mix},
            materials={"frame": ("nodamage", trims.Surface(-1.0, *[(0.0,) * 4] * 4, 0.0, 1.0))},
        )
        with (
            mock.patch.object(fm, "texture_path", return_value=mock.Mock()),
            mock.patch.object(xds, "untile", return_value=(data[128 : 128 + 128**2], 128, 128, b"DXT5")),
        ):
            decals._pack_body(result, Path(), image, [r_near, r_mix])
        self.assertEqual(r_mix.name, "frame")
        self.assertIsNotNone(r_mix.coarse)
        np.testing.assert_array_equal(r_mix.coarse, [False, True])
        np.testing.assert_array_equal(r_mix.uv[0], r_near.uv[0])
        np.testing.assert_equal(r_mix.uv[1], wrap_tri[0])
        self.assertEqual(result.report()["triangles"], {"frame": 2, "frame.coarse": 1})
        # for_lods activates both frame and frame.coarse at LOD 3, only frame at LOD 1.
        _, mats_ext = result.for_lods({1})
        _, mats_full = result.for_lods({3})
        self.assertEqual([name for _, name, _, _ in mats_ext], ["frame"])
        self.assertEqual([name for _, name, _, _ in mats_full], ["frame", "frame.coarse"])
        # Binding.sub_tri_materials splits the mixed subsection without slicing geometry.
        sub = SimpleNamespace()
        installed = dm.Installed(
            {decals.PREFIX + "frame": b"N" * 8, decals.PREFIX + "frame.coarse": b"C" * 8}, b"T" * 8, {}
        )
        binding = dm.Binding(SimpleNamespace(), installed, decals={id(sub): r_mix})
        routed = binding.sub_tri_materials(None, sub, b"N" * 8, None)
        self.assertEqual(list(routed.keys()), [b"N" * 8, b"C" * 8])
        np.testing.assert_array_equal(routed[b"N" * 8], [0])
        np.testing.assert_array_equal(routed[b"C" * 8], [1])
        # sub_uv_fn preserves region vertex-key tags for detachable panels.
        uv_fn = binding.sub_uv_fn(None, sub)
        self.assertEqual(uv_fn(0, None)[1], tuple(r_mix.regions[0].tolist()))

        # Overhead gate: tiny split (16x16 + 16x16 vs 16x32) cannot free a 4 KiB
        # spool read sector after overhead, so it stays unified.
        tiny1 = np.array([[[0.05, 0.05], [0.05, 0.08], [0.08, 0.08]]])
        tiny2 = np.array([[[0.25, 0.05], [0.25, 0.08], [0.28, 0.08]]])
        t1 = decals.Route("misc", tiny1.copy(), np.ones(1, bool), lod=1)
        t2 = decals.Route("misc", tiny2.copy(), np.ones(1, bool), lod=3)
        maps = list(decals._trim_maps([t1, t2], 128, 128, opaque=True))
        self.assertEqual([s for s, _, _ in maps], [""])

    def test_restore_mips_prioritizes_primary_artwork_over_secondary(self):
        # Primary nodamage (64x64 DXT5) vs two smaller secondary tiles (32x32 DXT1).
        # Spare budget fits nodamage's top mip only if the smaller secondaries do
        # not reclaim it first.
        nodamage = dds.dds_file(bytes(64 * 64 * 4), 64, 64, fourcc=b"DXT5")
        tile_a = dds.dds_file(bytes(32 * 32 * 4), 32, 32, fourcc=b"DXT1")
        tile_b = dds.dds_file(bytes(32 * 32 * 4), 32, 32, fourcc=b"DXT1")
        nd_drop = decals._next_mip(nodamage)
        a_min = decals._next_mip(decals._next_mip(decals._next_mip(tile_a)))
        b_min = decals._next_mip(decals._next_mip(decals._next_mip(tile_b)))
        names = ["nodamage", "bumper_frame.xds", "trim_misc.coarse"]
        textures = [_leaf("DXTC", p) for p in (nd_drop, a_min, b_min)]
        stacks = {
            "nodamage": [nodamage],
            "bumper_frame.xds": [tile_a],
            "trim_misc.coarse": [tile_b],
        }
        limit = len(nodamage) + len(a_min) + len(b_min)
        tex_map = dict(zip(names, textures))
        decals._restore_mips(tex_map, stacks, lambda: sum(len(t.payload) for t in textures) > limit)
        self.assertEqual(textures[0].payload, nodamage)
        self.assertEqual(textures[1].payload, a_min)
        self.assertEqual(textures[2].payload, b_min)
