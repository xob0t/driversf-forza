"""Regression tests for the exterior textures: rim textures from the car's wheel.xds, the
alpha test of decal triangles and their cut-out geometry, and the wheel's baked sky term,
on synthetic data (no game or Forza files).

    uv run python tests/test_exterior_textures.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import copy
import dataclasses
import itertools
import math
import struct
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from dsfforza.build import port_car
from dsfforza.build.forza_roster import Source
from dsfforza.convert import cutout, forza2dsf, trim_art
from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.forza2dsf import wheels as f2d_wheels
from dsfforza.formats import carbin


def _atlas(size, opaque):
    """RGBA atlas, alpha 255 where opaque(x, y), else 0."""
    data = bytearray()
    for y in range(size):
        for x in range(size):
            data += bytes((40, 40, 40, 255 if opaque(x, y) else 0))
    return size, size, data


class AlphaCut(unittest.TestCase):
    """The alpha test looks at the texels inside the UV triangle. The bounding box
    kept long decal triangles whose box reached opaque artwork next to them: the
    F-150 Raptor's hidden stripe_badge mud splash (alpha 0 under every triangle in
    its nodamage atlas) came out as black patches on the bed and rear doors."""

    def setUp(self):
        self.atlas = _atlas(64, lambda x, y: x < 16 and y < 16)  # opaque artwork in the top-left corner

    def test_triangle_beside_opaque_art_is_cut(self):
        tri = [(0.0, 0.9), (0.9, 0.9), (0.9, 0.0)]  # its box covers the artwork, the triangle doesn't
        self.assertGreaterEqual(fm.triangle_max_alpha(self.atlas, tri), 128)
        self.assertTrue(fm.triangle_alpha_cut(self.atlas, tri))

    def test_triangle_on_opaque_art_stays(self):
        self.assertFalse(fm.triangle_alpha_cut(self.atlas, [(0.02, 0.02), (0.2, 0.02), (0.02, 0.2)]))

    def test_partly_opaque_triangle_stays(self):
        # a letter quad's triangle a third over the artwork
        self.assertFalse(fm.triangle_alpha_cut(self.atlas, [(0.0, 0.0), (0.6, 0.0), (0.0, 0.6)]))

    def test_tiny_triangles_use_their_corners(self):
        tiny = 0.001
        self.assertFalse(fm.triangle_alpha_cut(self.atlas, [(0.1, 0.1), (0.1 + tiny, 0.1), (0.1, 0.1 + tiny)]))
        self.assertTrue(fm.triangle_alpha_cut(self.atlas, [(0.6, 0.6), (0.6 + tiny, 0.6), (0.6, 0.6 + tiny)]))


class ClassifyWheel(unittest.TestCase):
    def test_roles(self):
        for name in ("rim", "chrome_rim", "inner_rim", "outer_rim", "wheel_black", "wheel_emblem", "rim_bump_metal2"):
            self.assertEqual(fm.classify_wheel(name), (fm.TEXTURED, fm.WHEEL), name)
        for name in ("tire", "tire_V2", "tyre"):
            self.assertEqual(fm.classify_wheel(name)[0], fm.TYRE, name)
        for name in ("blur_rim", "blur_lip", "chrome_blur_lip", "chrome_blur_rim"):
            self.assertEqual(fm.classify_wheel(name)[0], fm.SKIP, name)


class BodyWheelBlurFallback(unittest.TestCase):
    """Confirmed-static (FH1 0x82da0c58 / FM4 0x828fa3b0): CCarBodyModel replaces wheel-blur
    techniques (blur_lip, blur_rim, chrome_blur_*, *_V2) with `missing` (FH1 ps 0xf5490 /
    FM4 ps 0x1c9cc, opaque flat dark trim), while CTireModel keeps skipping them (#431)."""

    def test_body_vs_wheel_classification(self):
        for name in (
            "blur_lip",
            "blur_lip_V2",
            "BLUR_LIP",
            "blur_rim",
            "blur_rim_V2",
            "chrome_blur_lip",
            "chrome_blur_lip_V2",
            "chrome_blur_rim",
            "chrome_blur_rim_V2",
            "missing",
        ):
            self.assertEqual(fm.classify(name), (fm.TRIM, None), name)
            self.assertEqual(forza2dsf.materials.material_for(name), forza2dsf.TRIM, name)
            if name != "missing":
                self.assertEqual(fm.classify_wheel(name), (fm.SKIP, None), name)
                self.assertIsNone(forza2dsf.wheel_role(name), name)
        # Non-wheel-blur skip techniques remain skipped on body models.
        for name in ("blur", "ghostRim", "dropShadowRim", "geoShadow"):
            self.assertEqual(fm.classify(name), (fm.SKIP, None), name)

    def test_resolve_all_distinguishes_wheel_and_body_sections(self):
        verts = [
            carbin.Vertex((0.0, 0.0, 0.0), (0.25, 0.25), (0.0, 0.0), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))),
            carbin.Vertex((0.1, 0.0, 0.0), (0.35, 0.25), (0.0, 0.0), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))),
            carbin.Vertex((0.1, 0.1, 0.0), (0.35, 0.35), (0.0, 0.0), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))),
        ]
        tr = (0.0, 1.0, 0.0, 1.0)
        steering = carbin.Section(
            "steering_wheel",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            verts,
            [],
            [carbin.SubSection("blur_lip", 1, 4, tr, [0, 1, 2])],
        )
        wheel = carbin.Section(
            "wheel", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], [carbin.SubSection("blur_lip", 1, 4, tr, [0, 1, 2])]
        )
        resolved = {sec.name: mat for sec, _, mat in fm.resolve_all([steering, wheel], lod=1)}
        self.assertEqual((resolved["steering_wheel"].role, resolved["steering_wheel"].family), (fm.TRIM, None))
        self.assertEqual((resolved["wheel"].role, resolved["wheel"].family), (fm.SKIP, None))

    def test_blur_lip_steering_wheel_drawn_and_skinned(self):
        verts = [
            carbin.Vertex((-0.15, 0.0, 0.0), (0.25, 0.25), (0.0, 0.0), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))),
            carbin.Vertex((0.15, 0.0, 0.0), (0.35, 0.25), (0.0, 0.0), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))),
            carbin.Vertex((0.0, 0.15, 0.0), (0.30, 0.35), (0.0, 0.0), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))),
        ]
        tr = (0.0, 1.0, 0.0, 1.0)
        steering = carbin.Section(
            "steering_wheel",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            verts,
            [],
            [carbin.SubSection("blur_lip", 1, 4, tr, [0, 1, 2])],
        )
        wheel_skin = bytes((1, 1, 0, 1))
        place = forza2dsf.Placement(0.0, 0.0)
        # Untextured body conversion (full and exterior shared maps)
        for shared, want_mat in (
            (forza2dsf.SHARED, forza2dsf.TRIM),
            (forza2dsf.SHARED_EXTERIOR, forza2dsf.TRIM_LOD1),
        ):
            builder = forza2dsf.Builder(b"\x01\x02\x03\x04")
            added = forza2dsf.add_geometry(
                builder, [steering], 1, place, wheel=False, shared=shared, skin={"steering_wheel": wheel_skin}
            )
            self.assertEqual([s.material for s in added], [want_mat])
            buf = builder.buffers[added[0].stride]
            for v in range(3):
                # stride 28: pos (8) + uv0 (4) + s9 (4) at offset 12
                self.assertEqual(buf[v * 28 + 12 : v * 28 + 16], wheel_skin)
        # Textured body conversion via Texturing + Binding (no atlas family needed for blur_lip)
        t = dm.Texturing(Path(), families=())
        t.plan([steering], {1})
        self.assertEqual(t.material(steering, steering.subsections[0]), fm.TRIM)
        binding = dm.Binding(t, dm.Installed({dm.CHASSIS: b"C" * 8}, b"T" * 8, {}))
        builder = forza2dsf.Builder(b"\x01\x02\x03\x04")
        added = forza2dsf.add_geometry(
            builder,
            [steering],
            1,
            place,
            wheel=False,
            textures=binding,
            shared=forza2dsf.SHARED_EXTERIOR,
            skin={"steering_wheel": wheel_skin},
        )
        self.assertEqual([s.material for s in added], [forza2dsf.TRIM_LOD1])
        buf = builder.buffers[added[0].stride]
        for v in range(3):
            self.assertEqual(buf[v * 28 + 12 : v * 28 + 16], wheel_skin)

    def test_promote_lod_and_cockpit_consistency(self):
        from dsfforza.convert.cockpit.geometry import derived_flat_colour, promote_lod

        verts = [
            carbin.Vertex((0.0, 0.0, 0.0), (0.25, 0.25), (0.0, 0.0), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))),
            carbin.Vertex((0.1, 0.0, 0.0), (0.35, 0.25), (0.0, 0.0), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))),
            carbin.Vertex((0.1, 0.1, 0.0), (0.35, 0.35), (0.0, 0.0), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))),
        ]
        tr = (0.0, 1.0, 0.0, 1.0)
        steering = carbin.Section(
            "steering_wheel",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            verts,
            [],
            [carbin.SubSection("blur_lip", 1, 4, tr, [0, 1, 2])],
        )
        promoted = promote_lod(steering)
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.subsections[0].material, "blur_lip")
        self.assertEqual(fm.classify_cockpit("blur_lip", "steering_wheel"), (fm.TRIM, None))
        # Forza `missing` CTAB BlackColor = (0.001, 0.001, 0.001) linear -> sRGB 3.
        self.assertEqual(derived_flat_colour(promoted, promoted.subsections[0]), (3, 3, 3, 255))


class ChromeTrim(unittest.TestCase):
    """Forza's chrome techniques go to DSF's shared chrome materials (vanilla: GLOBAL_LOD_Chrome
    in full entries, GLOBAL_Chassis_Chrome in clean exteriors), not the flat dark trim: the
    Mustang Boss 429's bumpers and window frames came out black (out/testdrive11)."""

    def setUp(self):
        quad = [((0.0, 0.0, 0.0), (0.2, 0.2)), ((1.0, 0.0, 0.0), (0.4, 0.2)), ((1.0, 0.2, 0.0), (0.4, 0.3))]
        verts = [carbin.Vertex(p, uv, (0.7, 0.1), (0.0, 0.0, 1.0), bytes((90, 0, 0, 0))) for p, uv in quad]
        transform = (0.0, 1.0, 0.0, 1.0)
        self.subs = {
            name: carbin.SubSection(name, 1, 4, transform, [0, 1, 2])
            for name in ("chrome", "chrome_2", "black", "matte_colors", "body")
        }
        self.section = carbin.Section("bumperFa", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], list(self.subs.values()))

    def test_roles(self):
        for name in ("chrome", "chrome_2", "chrome_3", "chrome_bump", "chrome_4", "badge_chrome"):
            self.assertEqual(fm.classify(name)[0], fm.CHROME, name)
        self.assertEqual(fm.classify("lights_chrome"), (fm.CHROME, fm.LIGHTS))
        for name in ("chrome_rim", "chrome_blur_lip", "black", "matte_colors"):
            self.assertNotEqual(fm.classify(name)[0], fm.CHROME, name)
        # The interior entry draws chrome from the atlas like its other trims.
        self.assertEqual(fm.classify_cockpit("chrome", "a_pillar"), (fm.TEXTURED, fm.NODAMAGE))
        self.assertEqual(fm.classify_cockpit("chrome", "interior"), (fm.TEXTURED, fm.INTERIOR))
        self.assertEqual(fm.classify_cockpit("chrome")[0], fm.TEXTURED)

    def _materials(self, shared):
        builder = forza2dsf.Builder(b"\x01\x02\x03\x04")
        place = forza2dsf.Placement(0.0, 0.0)
        added = forza2dsf.add_geometry(builder, [self.section], 1, place, wheel=False, shared=shared)
        out = {}
        for sub in added:
            buf = builder.buffers[sub.stride]
            v = builder.indices[sub.first_index] + sub.base_vertex
            out[sub.material] = struct.unpack_from("<2e", buf, v * sub.stride + 8)
        return out

    def test_exterior_and_full_entry_materials(self):
        for shared, chrome, trim in (
            (forza2dsf.SHARED_EXTERIOR, forza2dsf.CHROME_LOD1, forza2dsf.TRIM_LOD1),
            (forza2dsf.SHARED, forza2dsf.CHROME, forza2dsf.TRIM),
        ):
            mats = self._materials(shared)
            self.assertIn(chrome, mats)
            self.assertIn(trim, mats)  # black and matte_colors stay flat trim
            self.assertAlmostEqual(mats[chrome][0], forza2dsf.CHROME_UV[0], places=3)
            self.assertAlmostEqual(mats[chrome][1], forza2dsf.CHROME_UV[1], places=3)
            self.assertEqual(forza2dsf.MATERIAL_LAYOUT[chrome], (32, 5))

    def test_metal_greys(self):
        """Bare metal draws on the shared chrome's texel nearest its Forza grey (#154), as
        vanilla chrome picks its grey per part; Forza's chrome keeps CHROME_UV. Two greys on
        one vertex pool keep their own UV0."""

        self.assertEqual(forza2dsf.chrome_grey(177), 135)  # the Veyron's scoops: the lightest one
        self.assertEqual(forza2dsf.chrome_grey(240), 135)
        self.assertNotIn(156, forza2dsf.CHROME_GREYS)  # G 198: large panels bloomed (#302)
        self.assertEqual(forza2dsf.chrome_grey(100), 98)
        self.assertEqual(forza2dsf.chrome_grey(20), 45)
        self.assertEqual(fm.technique_grey("dsf_trim_metal#74"), 74)
        self.assertIsNone(fm.technique_grey("dsf_trim_metal"))
        self.assertEqual(fm.technique_scale("dsf_trim_metal#74"), ("dsf_trim_metal", 1.0))
        transform = (0.0, 1.0, 0.0, 1.0)
        subs = [carbin.SubSection(fm.with_grey("dsf_trim_metal", g), 1, 4, transform, [0, 1, 2]) for g in (135, 74)] + [
            carbin.SubSection("chrome", 1, 4, transform, [0, 1, 2])
        ]
        section = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), self.section.lod_vertices, [], subs)
        t = dm.Texturing(Path())
        for sub in subs:
            t.resolved[(id(section), id(sub))] = fm.resolve(section, sub)
        binding = dm.Binding(t, dm.Installed({dm.CHASSIS: b"C" * 8, dm.LIGHTS_MAT: b"L" * 8}, b"T" * 8, {}))
        builder = forza2dsf.Builder(bytes((1, 2, 3, 4)))
        (added,) = forza2dsf.add_geometry(
            builder,
            [section],
            1,
            forza2dsf.Placement(0.0, 0.0),
            wheel=False,
            textures=binding,
            shared=forza2dsf.SHARED_EXTERIOR,
            merge=True,
        )
        self.assertEqual(added.material, forza2dsf.CHROME_LOD1)
        buf = builder.buffers[added.stride]
        uvs = []
        for n in range(0, 9, 3):
            v = builder.indices[added.first_index + n] + added.base_vertex
            uvs.append(struct.unpack_from("<2e", buf, v * added.stride + 8))
        for uv, want in zip(uvs, (forza2dsf.CHROME_GREYS[135], forza2dsf.CHROME_GREYS[74], forza2dsf.CHROME_UV)):
            self.assertAlmostEqual(uv[0], want[0], places=3)
            self.assertAlmostEqual(uv[1], want[1], places=3)

    def test_textured_binding_keeps_chrome_shared(self):
        t = dm.Texturing(Path())
        sub = self.subs["chrome"]
        t.resolved[(id(self.section), id(sub))] = fm.resolve(self.section, sub)
        self.assertEqual(t.material(self.section, sub), fm.CHROME)
        binding = dm.Binding(t, dm.Installed({dm.CHASSIS: b"C" * 8, dm.LIGHTS_MAT: b"L" * 8}, b"T" * 8, {}))
        self.assertEqual(binding.material(self.section, sub, forza2dsf.SHARED_EXTERIOR), forza2dsf.CHROME_LOD1)


class _Vertex:
    def __init__(self, position, uv0):
        self.position, self.uv0, self.uv1, self.normal = position, uv0, (0.0, 0.0), (1.0, 0.0, 0.0)
        self.extra = bytes((90, 0, 0, 0))


class _Sub:
    def __init__(self, material, tris, uv_transform=(0.0, 1.0, 0.0, 1.0), lod=1):
        self.material, self.lod, self.uv_transform, self._tris = material, lod, uv_transform, tris

    def triangles(self):
        return self._tris


class _Section:
    def __init__(self, name, vertices, subsections):
        self.name, self.vertices, self.subsections = name, vertices, subsections

    def vertices_for(self, _sub):
        return self.vertices


class WheelAtlas(unittest.TestCase):
    """Rims sample the car's wheel.xds through the atlas on the Chassis material
    (they were all one silver swatch of DSF's tyre texture); the tyre stays on the
    shared tyre material, blur discs are left out."""

    def setUp(self):
        wheel = bytearray()
        for _y in range(32):
            for _x in range(32):
                wheel += bytes((200, 60, 10, 0))  # orange rim artwork (alpha: gloss mask, not a cut-out)
        atlases = {
            fm.WHEEL: (32, 32, wheel),
            fm.NODAMAGE: (16, 16, bytearray(16 * 16 * 4)),
            fm.LIGHTS: (16, 16, bytearray(16 * 16 * 4)),
        }

        class FakeAtlases:
            def __init__(self, car_dir, lod0=False):
                pass

            def get(self, family):
                return atlases[family]

        self.patches = [
            mock.patch.object(fm, "AtlasCache", FakeAtlases),
            mock.patch.object(dm.Texturing, "wheel_texture", lambda _self: True),
        ]
        for p in self.patches:
            p.start()
        corners = [
            _Vertex((-0.1, 0.0, 0.0), (0.1, 0.1)),
            _Vertex((-0.1, 0.2, 0.0), (0.9, 0.1)),
            _Vertex((-0.1, 0.2, 0.2), (0.9, 0.9)),
            _Vertex((-0.1, 0.0, 0.2), (0.1, 0.9)),
        ]
        self.rim = _Sub("rim", [(0, 1, 2), (0, 2, 3)])
        self.tire = _Sub("tire", [(0, 1, 2)], uv_transform=(0.0, 31.0, 0.0, 1.0))
        self.blur = _Sub("blur_rim", [(0, 1, 2)])
        self.wheel = _Section("wheel", corners, [self.rim, self.tire, self.blur])

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_rims_on_the_atlas(self):
        t = dm.Texturing(Path())
        t.plan([], {1}, wheels=([self.wheel], {1}))
        self.assertIn(fm.WHEEL, t.families)
        # Forza's rim reflection: a gloss copy of the Lights material (tests/test_gloss.py)
        self.assertTrue(t.material(self.wheel, self.rim).startswith(dm.GLOSS_PREFIX))
        self.assertEqual(t.material(self.wheel, self.tire), fm.TYRE)
        self.assertEqual(t.material(self.wheel, self.blur), fm.SKIP)
        uvs, key = t.triangle_uvs(self.wheel, self.rim, 0, [self.wheel.vertices[i].uv0 for i in (0, 1, 2)])
        self.assertEqual(key, (fm.WHEEL, 0))
        rgba = t.render()
        x, y = (int(c * n) for c, n in zip(uvs[2], t.size))
        # times the rim's race PaintScale in linear light, Tire/Normal.xml's rim_V2 0.65 (fm.WHEEL_PAINT_SCALE)
        self.assertEqual(tuple(rgba[(y * t.size[0] + x) * 4 : (y * t.size[0] + x) * 4 + 3]), (165, 48, 6))

    def test_paint_scale_per_technique(self):
        """Forza's rim shaders scale the linear texel by PaintScale, a race's from Tire/Normal.xml's
        `_V2` sections: rim 0.65, inner_rim 0.4 (#424); texels no triangle covers take the
        scale covering the most texels (the rim's)."""
        rim = _Sub("rim", [(0, 1, 2), (0, 2, 3)], uv_transform=(0.0, 0.5, 0.0, 0.5))  # u, v 0.05..0.45
        inner = _Sub("inner_rim", [(0, 1, 2)], uv_transform=(0.5, 0.5, 0.5, 0.5))  # u, v 0.55..0.95
        wheel = _Section("wheel", self.wheel.vertices, [rim, inner, self.tire])
        t = dm.Texturing(Path(__file__).parent)
        t.plan([], {1}, wheels=([wheel], {1}))
        self.assertEqual(t.wheel_paint, {"rim": 0.65, "inner_rim": 0.4})
        _, _, rgba = t.atlases.get(fm.WHEEL)

        def texel(x, y):
            return tuple(rgba[(y * 32 + x) * 4 : (y * 32 + x) * 4 + 3])

        self.assertEqual(texel(8, 8), (165, 48, 6))  # rim (linear * 0.65 -> sRGB)
        self.assertEqual(texel(28, 20), (132, 37, 4))  # inner_rim (linear * 0.40 -> sRGB)
        self.assertEqual(texel(31, 0), (165, 48, 6))  # no triangle: the rim's scale

    def test_scene_solid_scales_per_draw_before_deduplication(self):
        # FH4 Sheets.solid points rim, hub and rim2 at one shared RGB.
        uv = (0.25, 0, 0.25, 0)
        rim = _Sub("rim", [(0, 1, 2)] * 2, uv)
        hub = _Sub("hub", [(0, 1, 2)], uv)
        inner = _Sub("inner_rim", [(0, 1, 2)], uv)
        rim2 = _Sub("rim2", [(0, 1, 2)], uv)
        front = _Section("wheel", self.wheel.vertices, [rim, hub])
        rear = _Section("rear_wheel", self.wheel.vertices, [rim, inner, rim2])
        raw = bytes((200, 60, 10, 123)) * (32 * 32)
        with fm.scene_atlas(Path(), 32, 32, raw):
            t = dm.Texturing(Path())
            t.plan([], {1}, wheels=([front, rear], {1}), shared_rim=[front])
        self.assertEqual(t.submaterial(front, rim).colour, (165, 48, 6, 123))
        self.assertEqual(t.submaterial(rear, rim).colour, (165, 48, 6, 123))
        self.assertEqual(t.submaterial(rear, inner).colour, (132, 37, 4, 123))
        self.assertEqual(t.submaterial(front, hub).colour, (200, 60, 10, 123))
        self.assertEqual(t.submaterial(rear, rim2).colour, (200, 60, 10, 123))
        self.assertEqual(t.wheel_paint, {"rim": 0.65, "hub": 1, "inner_rim": 0.4, "rim2": 1})

    def test_disc_texture_keeps_every_texel_and_alpha_outside_the_scene_path(self):
        t = dm.Texturing(Path())
        t.plan([], {1}, wheels=([self.wheel], {1}))
        self.assertEqual(t.atlases.get(fm.WHEEL)[2], bytes((165, 48, 6, 0)) * (32 * 32))

    def test_shared_rim_with_front_rotor_keeps_its_paint_scale(self):
        # An overlapping swatch takes the less frequent technique. Counting
        # the same two rim faces again would outvote the three rotor faces.
        rotor = _Sub("inner_rim", [(0, 1, 2)] * 3)
        front = _Section("wheel", self.wheel.vertices, [self.rim, self.tire, rotor])
        t = dm.Texturing(Path())
        t.plan([], {1}, wheels=([front, self.wheel], {1}), shared_rim=[front])
        self.assertEqual(t.wheel_ids, {id(front), id(self.wheel)})
        _, _, pixels = t.atlases.get(fm.WHEEL)
        start = (8 * 32 + 24) * 4
        self.assertEqual(tuple(pixels[start : start + 3]), (165, 48, 6))

    def test_shared_rim_rear_rotor_only_paints_unclaimed_texels(self):
        # The common rim owns the first swatch even when the rear rotor
        # also samples it. Only the second needs the inner_rim scale.
        from dsfforza import _accel

        for technique, expected, has_front_rotor in (
            ("rim", (165, 48, 6), False),
            ("wheel_emblem", (200, 60, 10), False),
            ("rim", (165, 48, 6), True),
        ):
            common = _Sub(technique, [(0, 1, 2)], (0.25, 0, 0.25, 0))
            rear_only = _Sub("inner_rim", [(0, 1, 2)], (0.75, 0, 0.75, 0))
            overlap = _Sub("inner_rim", [(0, 1, 2)], common.uv_transform)
            front = _Section("wheel", self.wheel.vertices, [common, self.tire])
            if has_front_rotor:
                # A tie for coverage on LF goes to the rim. Adding LR to
                # the vote would change the fallback for unused texels.
                front.subsections.append(_Sub("inner_rim", [(0, 1, 2)], (0.5, 0, 0.5, 0)))
            rear = _Section("wheel", self.wheel.vertices, [common, self.tire, overlap, rear_only])
            for apply in (_accel.wheel_paint_scale_apply, lambda *_: False):
                with (
                    self.subTest(technique=technique, front_rotor=has_front_rotor, apply=apply),
                    mock.patch.object(_accel, "wheel_paint_scale_apply", apply),
                ):
                    t = dm.Texturing(Path())
                    pixels = fm.AtlasCache(Path()).get(fm.WHEEL)[2]
                    pixels[:] = bytes((200, 60, 10, 123)) * (32 * 32)
                    t.plan([], {1}, wheels=([front, rear], {1}), shared_rim=[front])
                    self.assertEqual(t.wheel_paint["inner_rim"], 0.4)
                    self.assertEqual(self.pixel(pixels, 8, 8), (*expected, 123))
                    if has_front_rotor:
                        self.assertEqual(self.pixel(pixels, 16, 16), (132, 37, 4, 123))
                    self.assertEqual(self.pixel(pixels, 24, 24), (132, 37, 4, 123))
                    self.assertEqual(self.pixel(pixels, 0, 0), (*expected, 123))

    @staticmethod
    def pixel(pixels, x, y):
        start = (32 * y + x) * 4
        return tuple(pixels[start : start + 4])

    def test_paint_scale_from_the_wheel_archive(self):
        """A wheel takes its settings from Tire/Normal.xml and the wheel archive's own
        ShaderSettings.xml, its race (`_V2`) sections (#424): the archive's rim_V2 0.5 is
        used, its plain rim (a showroom's) and the car's own ShaderSettings.xml (the Focus
        RS500's rim 7.5) are not; techniques without the parameter (wheel_emblem) stay at 1."""
        import tempfile

        wheel_xml = '<ShaderSettings>\n  <rim>\n    <PaintScale value="2.0" />\n  </rim>\n'
        wheel_xml += '  <rim_V2>\n    <PaintScale value="0.500000" />\n'
        wheel_xml += '    <SpecularColor r="1" g="1" b="1" a="0"/>\n  </rim_V2>\n</ShaderSettings>\n'
        car_xml = '<ShaderSettings>\n  <rim>\n    <PaintScale value="7.5" />\n  </rim>\n</ShaderSettings>\n'
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "ShaderSettings.xml").write_text(car_xml)
            (Path(tmp) / fm.WHEEL_SETTINGS_FILE).write_text(wheel_xml)
            settings = fm.wheel_shader_settings(Path(tmp))
            race = {"PaintScale": 0.5, "SpecularColor": 1.0}
            self.assertEqual(settings, {"rim": race, "rim_v2": race})
            self.assertEqual(fm.wheel_paint_scale("rim", settings), 0.5)
            self.assertEqual(fm.wheel_paint_scale("inner_rim", settings), 0.4)
            self.assertEqual(fm.wheel_paint_scale("wheel_emblem", {"wheel_emblem": {"PaintScale": 3.0}}), 1.0)
            t = dm.Texturing(Path(tmp))
            t.plan([], {1}, wheels=([self.wheel], {1}))
        _, _, rgba = t.atlases.get(fm.WHEEL)
        self.assertEqual(tuple(rgba[:3]), (146, 41, 5))

    def test_wheel_material(self):
        t = dm.Texturing(Path())
        t.plan([], {1}, wheels=([self.wheel], {1}))
        chassis, lights, gloss = b"C" * 8, b"L" * 8, b"G" * 8
        kind = t.material(self.wheel, self.rim)
        materials = {dm.CHASSIS: chassis, dm.LIGHTS_MAT: lights, kind: gloss}
        binding = dm.Binding(t, dm.Installed(materials, b"T" * 8, {}))
        shared = forza2dsf.SHARED_EXTERIOR
        self.assertEqual(forza2dsf.wheel_material(binding, self.wheel, self.rim, shared), gloss)
        self.assertEqual(forza2dsf.wheel_material(binding, self.wheel, self.tire, shared), forza2dsf.TYRE_LOD1)
        self.assertIsNone(forza2dsf.wheel_material(binding, self.wheel, self.blur, shared))
        # no textures: everything but the blur on the shared tyre (swatches)
        self.assertEqual(forza2dsf.wheel_material(None, self.wheel, self.rim, shared), forza2dsf.TYRE_LOD1)
        self.assertIsNone(forza2dsf.wheel_material(None, self.wheel, self.blur, shared))


def _uv_area(tris) -> float:
    return sum(abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2 for a, b, c in tris)


class MaskTriangles(unittest.TestCase):
    """Outlines of a mask (texel centres) triangulated: holes stay open, the area is the mask's."""

    def test_square_with_hole(self):
        mask = [[0] * 12 for _ in range(12)]
        for y in range(1, 11):
            for x in range(1, 11):
                mask[y][x] = 1
        for y in range(4, 8):
            for x in range(4, 8):
                mask[y][x] = 0
        tris, fallback = cutout.mask_triangles(mask)
        self.assertFalse(fallback)
        self.assertAlmostEqual(_uv_area(tris), 100 - 16, delta=6)  # corners rounded by half a texel
        hole_centre = (6.0, 6.0)
        for t in tris:
            self.assertFalse(
                cutout._point_in_tri(hole_centre, *t) or cutout._point_in_tri(hole_centre, t[0], t[2], t[1])
            )

    def test_letters(self):
        # an "O" and an "L" side by side, with a diagonal stroke through the O
        mask = [[0] * 40 for _ in range(24)]
        for y in range(24):
            for x in range(40):
                r = ((x - 10) ** 2 + (y - 12) ** 2) ** 0.5
                if 5 <= r <= 9 and abs(x - y - 0) > 1:
                    mask[y][x] = 1
                if (24 <= x <= 27 and 3 <= y <= 20) or (24 <= x <= 36 and 17 <= y <= 20):
                    mask[y][x] = 1
        tris, fallback = cutout.mask_triangles(mask)
        self.assertFalse(fallback)
        self.assertAlmostEqual(_uv_area(tris), sum(map(sum, mask)), delta=0.08 * sum(map(sum, mask)))


class CutAlphaTested(unittest.TestCase):
    """A badge quad whose RGB is one flat colour and whose alpha holds the lettering
    (the 205 T16's "205 turbo 16") drew as a solid bar: DSF's Chassis material has no
    alpha test. Its triangles are replaced by pieces over the passing texels."""

    SIZE = 64

    def setUp(self):
        size = self.SIZE

        def opaque(x, y):  # two bars ("letters") inside the badge area x 8..56, y 8..24
            return 8 <= y < 24 and (12 <= x < 20 or 30 <= x < 50)

        self.atlas = _atlas(size, opaque)

        test = self

        class FakeAtlases:
            def get(self, _family):
                return test.atlas

        self.atlases = FakeAtlases()
        corners = [
            ((0.0, 0.0, 0.0), (8, 8)),
            ((1.0, 0.0, 0.0), (56, 8)),
            ((1.0, 0.25, 0.0), (56, 24)),
            ((0.0, 0.25, 0.0), (8, 24)),
        ]
        verts = [
            carbin.Vertex(p, (u / size, v / size), (0.5, 0.5), (0.0, 0.0, 1.0), bytes((100, 1, 2, 3)))
            for p, (u, v) in corners
        ]
        transform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        self.badge = carbin.SubSection("badge", 1, 4, transform, [0, 1, 2, 0, 2, 3])
        self.paint = carbin.SubSection("body", 1, 4, transform, [0, 1, 2])
        self.section = carbin.Section("trunk", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], [self.badge, self.paint])

    def test_quad_cut_to_letters(self):
        (out,), report = cutout.cut_alpha_tested([self.section], self.atlases)
        badge = out.subsections[0]
        self.assertIs(out.subsections[1], self.paint)  # other techniques untouched
        self.assertEqual(report["trunk/badge"]["cut"], 2)
        pool = out.vertices_for(badge)
        tris = badge.triangles()
        uv = [[(pool[i].uv0[0] * self.SIZE, pool[i].uv0[1] * self.SIZE) for i in t] for t in tris]
        self.assertAlmostEqual(_uv_area(uv), 16 * 8 + 16 * 20, delta=25)  # the letters, not the 48 x 16 quad (768)
        _, _, rgba = self.atlas
        for t in uv:
            cx, cy = (sum(p[0] for p in t) / 3, sum(p[1] for p in t) / 3)
            self.assertEqual(rgba[(int(cy) * self.SIZE + int(cx)) * 4 + 3], 255)
        for t in tris:  # same winding as the source: normals keep facing +z
            a, b, c = (pool[i].position for i in t)
            self.assertGreater((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]), 0)
            for i in t:  # positions follow the UVs (x = (u - 8) / 48)
                self.assertAlmostEqual(pool[i].position[0], (pool[i].uv0[0] * self.SIZE - 8) / 48, places=4)
                self.assertEqual(pool[i].extra[0], 100)

    def test_opaque_badge_untouched(self):
        self.atlas = _atlas(self.SIZE, lambda _x, _y: True)
        (out,), report = cutout.cut_alpha_tested([self.section], self.atlases)
        self.assertIs(out, self.section)
        self.assertEqual(report, {})


class TrimArt(unittest.TestCase):
    """Trim triangles on light opaque artwork that can be seen from outside go to the atlas:
    the Alfa GTA's quadrifoglio badges are `misc` (trim) triangles on white and green texels,
    and the shared trim drew them as black triangles (out/final-gui2)."""

    SIZE = 64

    def setUp(self):
        size = self.SIZE
        data = bytearray()
        for y in range(size):
            for x in range(size):
                if y >= 32:
                    data += bytes((250, 250, 250, 0))  # paint-through filler: white, alpha 0
                elif x < 32 and 8 <= x < 16 and 8 <= y < 16:
                    data += bytes((20, 150, 40, 255))  # the badge's green cloverleaf
                elif x < 32:
                    data += bytes((240, 240, 240, 255))  # white badge artwork
                else:
                    data += bytes((24, 24, 24, 255))  # dark trim swatch: the shared trim's colour
        atlas = (size, size, data)

        class FakeAtlases:
            def get(self, _family):
                return atlas

        self.atlases = FakeAtlases()
        self.verts = []
        self.transform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)

    def quad(self, corners, uv_box, normal=(0.0, 1.0, 0.0)):
        """Two triangles over four corners, UVs over uv_box (u0, v0, u1, v1) in texels."""
        u0, v0, u1, v1 = (c / self.SIZE for c in uv_box)
        base = len(self.verts)
        for p, uv in zip(corners, ((u0, v0), (u1, v0), (u1, v1), (u0, v1))):
            self.verts.append(carbin.Vertex(p, uv, (0.5, 0.5), normal, bytes((100, 0, 0, 0))))
        return [base, base + 1, base + 2, base, base + 2, base + 3]

    def box(self, half):
        """A closed cube of paint around the origin (12 triangles)."""
        h = half
        c = [(x, y, z) for x in (-h, h) for y in (-h, h) for z in (-h, h)]
        faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        out = []
        for f in faces:
            out += self.quad([c[i] for i in f], (0, 0, 1, 1))
        return out

    def top(self, y, x0, x1, uv_box):
        return self.quad([(x0, y, -0.1), (x1, y, -0.1), (x1, y, 0.1), (x0, y, 0.1)], uv_box)

    def test_roles(self):
        self.assertEqual(fm.classify(trim_art.ART_TECHNIQUE[fm.NODAMAGE]), (fm.TEXTURED, fm.NODAMAGE))
        self.assertEqual(fm.classify(trim_art.ART_TECHNIQUE[fm.LIGHTS]), (fm.TEXTURED, fm.LIGHTS))
        for name in ("black", "black_glass", "undercarriage", "numberplate", "numplate", "mirrorLeft"):
            self.assertTrue(trim_art.keeps_trim(name), name)
        for name in ("misc", "frame", "matte_colors", "plastic2"):
            self.assertFalse(trim_art.keeps_trim(name), name)

    def test_visible_artwork_moves(self):
        paint = carbin.SubSection("body", 1, 4, self.transform, self.box(0.5))
        white = self.top(0.52, -0.3, -0.1, (4, 4, 28, 28))  # on the roof: a white badge with a cloverleaf
        dark = self.top(0.52, 0.1, 0.3, (36, 4, 60, 28))  # on the roof: dark trim
        filler = self.top(0.52, 0.32, 0.45, (4, 36, 28, 60))  # white but alpha 0
        hidden = self.top(0.0, -0.3, 0.3, (4, 4, 28, 28))  # white, inside the box
        # dark: flat near black (24, drawn at 11 by misc's PaintScale 0.25), darker than the
        # shared trim: a colour cell of its own
        misc = carbin.SubSection("misc", 1, 4, self.transform, white + dark + filler + hidden)
        black = carbin.SubSection("black", 1, 4, self.transform, list(white))
        lod3 = carbin.SubSection("misc", 3, 4, self.transform, list(white))
        handle = self.top(0.52, -0.45, -0.35, (4, 4, 28, 28))  # on the roof, but drawn from the cockpit atlas
        metal = carbin.SubSection("smooth_metal", 1, 4, self.transform, handle)
        light = self.top(0.52, 0.47, 0.49, (18, 18, 28, 28))  # on the roof: flat white frame
        frame = carbin.SubSection("frame", 1, 4, self.transform, light)
        section = carbin.Section(
            "body", (0, 0, 0), (0, 0, 0), (1, 1, 1), self.verts, [], [paint, misc, black, lod3, metal, frame]
        )
        (out,), report = trim_art.split_trim_art([section], self.atlases, lods={1})
        self.assertEqual(
            report,
            {
                "body/misc": {
                    "triangles": 6,
                    "metal": 0,
                    "detail": 0,
                    "grey": 4,
                    "gloss": 0,
                    "area": unittest.mock.ANY,
                },
                "body/frame": {
                    "triangles": 2,
                    "metal": 0,
                    "detail": 0,
                    "grey": 2,
                    "gloss": 0,
                    "area": unittest.mock.ANY,
                },
            },
        )
        self.assertAlmostEqual(report["body/misc"]["area"], (2 * 0.2 + 0.13) * 0.2, places=6)
        names = [s.material for s in out.subsections]
        # misc scales its texels by PaintScale (Normal.xml's 0.25), frame by PristinePaintScale (1)
        art = fm.with_source(fm.with_scale(trim_art.ART_TECHNIQUE[fm.NODAMAGE], 0.25), "misc")
        cell = fm.with_source(fm.with_scale(trim_art.GREY_TECHNIQUE, 0.25), "misc")
        grey = fm.with_source(trim_art.GREY_TECHNIQUE, "frame")
        self.assertEqual(names, ["body", "misc", art, cell, cell, "black", "misc", "smooth_metal", grey])
        self.assertIs(out.subsections[0], paint)
        self.assertIs(out.subsections[5], black)  # black* stays trim
        self.assertIs(out.subsections[6], lod3)  # not a requested LOD
        self.assertIs(out.subsections[7], metal)  # smooth_metal doesn't draw the nodamage atlas
        self.assertEqual(out.subsections[1].indices, hidden)
        self.assertEqual(out.subsections[2].indices, white)
        self.assertEqual(out.subsections[2].uv_transform, self.transform)
        self.assertEqual(out.subsections[3].indices, dark)
        self.assertEqual(out.subsections[4].indices, filler)  # misc samples RGB even at zero alpha
        self.assertEqual(out.subsections[8].indices, light)

    def test_nothing_to_move(self):
        dark = self.top(0.0, 0.1, 0.3, (36, 4, 60, 28))
        section = carbin.Section(
            "body",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            self.verts,
            [],
            # frame: no specular or reflection in Forza, so flat black stays on the shared trim
            [carbin.SubSection("frame", 1, 4, self.transform, dark)],
        )
        (out,), report = trim_art.split_trim_art([section], self.atlases, settings={})
        self.assertIs(out, section)
        self.assertEqual(report, {})

    def _plan(self, art_box):
        """A 48 x 48 atlas for an emblem over texels (36, 4)-(60, 28) and trim artwork over art_box."""
        emblem = carbin.SubSection("emblem", 1, 4, self.transform, self.top(0.5, 0.0, 0.2, (36, 4, 60, 28)))
        art = carbin.SubSection(
            trim_art.ART_TECHNIQUE[fm.NODAMAGE], 1, 4, self.transform, self.top(0.5, -0.3, -0.1, art_box)
        )
        section = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), self.verts, [], [emblem, art])
        with mock.patch.object(fm, "AtlasCache", lambda *_a, **_k: self.atlases):
            t = dm.Texturing(Path(), size=(48, 48)).plan([section], {1})
        return t, section, art

    def test_artwork_in_the_atlas(self):
        t, section, art = self._plan((40, 8, 44, 12))  # inside the emblem's region: free
        self.assertEqual(t.material(section, art), dm.CHASSIS)
        self.assertEqual(t.art_flat, set())
        _uvs, tag = t.triangle_uvs(section, art, 0, [section.lod_vertices[i].uv0 for i in art.indices[:3]])
        self.assertEqual(tag[0], fm.NODAMAGE)  # a region, not a solid cell

    def test_costly_artwork_drawn_flat(self):
        # its own 24 x 24 region would take the atlas scale from 1 to about 0.6
        t, section, art = self._plan((4, 4, 28, 28))
        self.assertEqual(t.art_flat, {id(art)})
        self.assertEqual(t.pack_scale, 1.0)
        self.assertEqual(t.material(section, art), dm.CHASSIS)
        uvs, tag = t.triangle_uvs(section, art, 0, [section.lod_vertices[i].uv0 for i in art.indices[:3]])
        self.assertEqual(tag[0], "swatch")
        self.assertEqual(tag[1:4], (214, 229, 216))  # the artwork's mean colour: white with the green cloverleaf
        self.assertEqual(len(set(uvs)), 1)

    def test_flat_artwork_cells_in_carbin_order(self):
        # Two costly artworks drawn flat take a solid cell each, in the carbin's order. They
        # went in the order of a set of id()s, which changes from run to run: AST_DB9_05
        # converted to other bytes each time (issue #84). Here the id()s sort against the
        # carbin's order, as they may in a run.
        white = carbin.SubSection(
            trim_art.ART_TECHNIQUE[fm.NODAMAGE], 1, 4, self.transform, self.top(0.5, -0.3, -0.1, (4, 4, 28, 28))
        )
        dark = carbin.SubSection(
            trim_art.ART_TECHNIQUE[fm.NODAMAGE], 1, 4, self.transform, self.top(0.5, 0.1, 0.3, (36, 4, 60, 28))
        )
        section = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), self.verts, [], [white, dark])
        fake = {id(white): 2, id(dark): 1}

        def stand_in_id(obj, real=id):
            return fake.get(real(obj), real(obj))

        with (
            mock.patch.object(fm, "AtlasCache", lambda *_a, **_k: self.atlases),
            mock.patch.object(dm.texturing, "id", stand_in_id, create=True),
            mock.patch.object(dm.optics, "id", stand_in_id, create=True),
            mock.patch.object(dm.layout, "id", stand_in_id, create=True),
            mock.patch.object(dm.gloss, "id", stand_in_id, create=True),
            mock.patch.object(dm.routing, "id", stand_in_id, create=True),
        ):
            t = dm.Texturing(Path(), size=(48, 48)).plan([section], {1})
            self.assertEqual(t.art_flat, {2, 1})
            cells = [key[1:] for key in t.solid_colours if key[0] == "swatch"]
            colours = [
                t.triangle_uvs(section, sub, 0, [section.lod_vertices[i].uv0 for i in sub.indices[:3]])[1][1:]
                for sub in (white, dark)
            ]
        self.assertEqual(cells, colours)
        self.assertGreater(colours[0][0], colours[1][0])  # white, then dark

    def test_new_section_keeps_the_lamp_plan(self):
        # The damage pass hands planned subsections in new section objects. Resolved again
        # there, a tiling lamp part sampled the Lights atlas after lenses.bake had written
        # into it: a colour without an atlas cell, so it drew as shared trim. The Mustang GT
        # 05's head lamp bowls did so in the exterior entry and never glowed (issue #158).
        tiling = self.top(0.5, 0.0, 0.2, (0, 0, 8, 8))
        for i in tiling:  # UVs well past 0..1, as the Mustang's bowls (-2.9..3.9)
            v = self.verts[i]
            self.verts[i] = dataclasses.replace(v, uv0=(v.uv0[0] * 40 - 2.9, v.uv0[1] * 40 - 2.9))
        bowl = carbin.SubSection("textured_reflector", 1, 4, self.transform, tiling)
        section = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), self.verts, [], [bowl])
        with mock.patch.object(fm, "AtlasCache", lambda *_a, **_k: self.atlases):
            t = dm.Texturing(Path(), size=(48, 48)).plan([section], {1})
        self.assertEqual(t.submaterial(section, bowl).kind, "swatch")
        self.assertEqual(t.material(section, bowl), dm.LIGHTS_MAT)
        _w, _h, data = self.atlases.get(fm.LIGHTS)
        data[:] = bytes(len(data))  # what the lens bake writes later
        again = copy.copy(section)
        self.assertEqual(t.material(again, bowl), dm.LIGHTS_MAT)

    def test_new_section_keeps_the_trim_plan(self):
        # Resolved again in a new section object, a swatch lost the colour plan() sampled into
        # it and flat artwork its flat colour: no atlas cell, so both drew as shared trim (and
        # never reached a gloss material) in the exterior entry on about 400 cars (issue #173).
        t, section, art = self._plan((4, 4, 28, 28))  # costly: drawn flat
        swatch = carbin.SubSection(
            "emblem", 1, 4, (0.25, 0.0, 0.25, 0.0) + self.transform[4:], self.top(0.5, 0.3, 0.4, (0, 0, 1, 1))
        )
        section.subsections.append(swatch)
        with mock.patch.object(fm, "AtlasCache", lambda *_a, **_k: self.atlases):
            t = dm.Texturing(Path(), size=(48, 48)).plan([section], {1})
        self.assertEqual(t.art_flat, {id(art)})
        again = copy.copy(section)
        self.assertEqual(t.material(section, art), dm.CHASSIS)
        self.assertTrue(t.material(section, swatch).startswith(dm.GLOSS_PREFIX))  # emblem: Forza's gloss
        for sub in (art, swatch):
            self.assertEqual(t.material(again, sub), t.material(section, sub))
            self.assertEqual(t.submaterial(again, sub), t.submaterial(section, sub))


class TrimTexels(unittest.TestCase):
    """Forza's trim shaders scale the texel (PaintScale / PristinePaintScale from the car's
    ShaderSettings.xml); dark trims with detail go to the atlas, flat mid-grey ones to a
    colour cell, flat near-black ones stay on the shared trim (the Cougar Eliminator's
    grille, research/forza-materials.md "Flat black grilles")."""

    def test_shader_settings(self):
        text = """<ShaderSettings>
          <misc>
            <SpecularAmount value="0.5" />
            <PaintScale value="0.2" />
            <SpecularColor r="1" g="1" b="1" a="1"/>
          </misc>
          <weatherstrip><PristinePaintScale value="0.05"/><PaintScale value="0.7"/></weatherstrip>
          <badge><FresnelIndex value="1"/></BADGE>
          <smooth_metal><PaintScale value="0.4"/></smooth_metal>
          <rubber><PaintScale value="nan"/></rubber>
          <frame><PristinePaintScale value="0.3"/></frame>
        </ShaderSettings>"""
        settings = fm.parse_shader_settings(text)
        # SpecularColor as its RGB mean (the gloss specular, #176)
        self.assertEqual(settings["misc"], {"SpecularAmount": 0.5, "PaintScale": 0.2, "SpecularColor": 1.0})
        self.assertEqual(settings["badge"], {"FresnelIndex": 1.0})  # mismatched close tag
        # misc's shader (0x86914) scales the texel by PaintScale and has no PaintColor
        self.assertEqual(fm.texel_scale(settings, "misc"), 0.2)
        self.assertEqual(fm.texel_scale(settings, "MISC"), 0.2)
        self.assertEqual(fm.texel_scale({}, "misc"), 0.25)  # Normal.xml's
        self.assertEqual(fm.texel_scale(settings, "weatherstrip"), 0.05)  # PristinePaintScale
        self.assertEqual(fm.texel_scale(settings, "smooth_metal"), 0.4)  # a texel-scaling shader
        self.assertEqual(fm.texel_scale(settings, "rubber"), 1.0)  # not a number: the default
        self.assertEqual(fm.texel_scale(settings, "frame"), 0.3)
        self.assertEqual(fm.texel_scale(settings, "plastic2"), 0.75)  # Normal.xml's PaintScale
        # the Volt's plastic2 PristinePaintScale 0.6: not a parameter of plastic2's shader
        self.assertEqual(fm.texel_scale({"plastic2": {"PristinePaintScale": 0.6}}, "plastic2"), 0.75)
        self.assertEqual(fm.texel_scale({"dullplastic": {"PristinePaintScale": 0.5}}, "dullplastic"), 1.0)

    def test_scaled_names(self):
        import numpy as np

        name = fm.with_scale(trim_art.DETAIL_TECHNIQUE, 0.2)
        self.assertEqual(fm.technique_scale(name), (trim_art.DETAIL_TECHNIQUE, 0.2))
        self.assertEqual(fm.classify(name), (fm.TEXTURED, fm.NODAMAGE))
        self.assertEqual(fm.with_scale("misc", 1.0), "misc")
        family = fm.scaled_family(fm.NODAMAGE, 0.2)
        self.assertEqual((fm.base_family(family), fm.family_scale(family)), (fm.NODAMAGE, 0.2))
        self.assertEqual(fm.scaled_family(fm.NODAMAGE, 1.0), fm.NODAMAGE)
        # 0.2 in linear light: sRGB 255 -> 124, 100 -> 47, 0 -> 0
        self.assertEqual(fm.scale_texels(np.array([255, 100, 0]), 0.2).tolist(), [124, 44, 0])

    def test_grey_and_detail_in_the_atlas(self):
        import numpy as np

        size = 48
        px = np.zeros((size, size, 4), np.uint8)
        px[..., 3] = 255
        px[:24, :24, :3] = 80  # flat mid-grey
        px[24:, :24, :3] = 10
        px[24:, :24:3, :3] = 62  # dark with light bars: drawn at the shared trim's 24 on average
        atlas = (size, size, bytearray(px.tobytes()))

        class FakeAtlases:
            car_dir = None

            def get(self, _family):
                return atlas

        atlases = FakeAtlases()
        verts, transform = [], (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)

        def quad(y, x0, x1, box):
            u0, v0, u1, v1 = (c / size for c in box)
            base = len(verts)
            for p, uv in zip(
                [(x0, y, -0.1), (x1, y, -0.1), (x1, y, 0.1), (x0, y, 0.1)], ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
            ):
                verts.append(carbin.Vertex(p, uv, (0.5, 0.5), (0.0, 1.0, 0.0), bytes((100, 0, 0, 0))))
            return [base, base + 1, base + 2, base, base + 2, base + 3]

        grey = quad(0.0, -0.3, -0.1, (2, 2, 22, 22))
        grille = quad(0.0, 0.1, 0.3, (2, 26, 22, 46))
        section = carbin.Section(
            "body",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            verts,
            [],
            [carbin.SubSection("misc", 1, 4, transform, grey + grille)],
        )
        (out,), report = trim_art.split_trim_art([section], atlases, settings={"misc": {"PaintScale": 0.8}})
        names = [s.material for s in out.subsections]
        self.assertEqual(
            names,
            [
                fm.with_source(fm.with_scale(trim_art.DETAIL_TECHNIQUE, 0.8), "misc"),
                fm.with_source(fm.with_scale(trim_art.GREY_TECHNIQUE, 0.8), "misc"),
            ],
        )
        self.assertEqual(report["body/misc"]["detail"], 2)
        self.assertEqual(report["body/misc"]["grey"], 2)
        detail, flat = out.subsections
        cache = fm.AtlasCache(Path())
        cache._cache[fm.NODAMAGE] = cache._cache[fm.LIGHTS] = atlas
        with mock.patch.object(fm, "AtlasCache", lambda *_a, **_k: cache):
            t = dm.Texturing(Path(), size=(64, 64)).plan([out], {1})
        family = t.submaterial(out, detail).family
        self.assertEqual(fm.base_family(family), fm.NODAMAGE)
        self.assertIn(family, t.families)
        self.assertTrue(t.material(out, detail).startswith(dm.GLOSS_PREFIX))  # misc's gloss
        _uvs, tag = t.triangle_uvs(out, detail, 0, [verts[i].uv0 for i in detail.indices[:3]])
        self.assertEqual(tag[0], family)  # a region of the scaled atlas
        _uvs, tag = t.triangle_uvs(out, flat, 0, [verts[i].uv0 for i in flat.indices[:3]])
        self.assertEqual(tag[0], "swatch")
        self.assertEqual(tag[1:4], (72, 72, 72))  # 80 at 0.8 in linear light
        # A grey subsection at a LOD the plan didn't lay out (the cockpit's shell) has no
        # colour cell: shared trim, not a KeyError in triangle_uvs.
        shell = carbin.SubSection(flat.material, 3, 4, transform, list(detail.indices))
        self.assertEqual(t.material(out, shell), fm.TRIM)


class WheelSky(unittest.TestCase):
    """Wheel vertices get a baked sky term like vanilla wheels (outward faces about
    0.64, the back of the disc and the barrel's inside dark), not a flat 0.42."""

    def disc(self, x, radius, _normal_x, segments=24):
        """Triangles of a flat disc at axial x (DSF wheel frame), and its centre vertex."""
        import math

        ring = [
            (x, radius * math.sin(2 * math.pi * k / segments), radius * math.cos(2 * math.pi * k / segments))
            for k in range(segments)
        ]
        return [[(x, 0.0, 0.0), ring[k], ring[(k + 1) % segments]] for k in range(segments)]

    def barrel(self, x0, x1, radius, segments=24):
        import math

        out = []
        for k in range(segments):
            a, b = 2 * math.pi * k / segments, 2 * math.pi * (k + 1) / segments
            p = [(x, radius * math.sin(t), radius * math.cos(t)) for x in (x0, x1) for t in (a, b)]
            out += [[p[0], p[1], p[3]], [p[0], p[3], p[2]]]
        return out

    def test_faces_and_barrel(self):
        tris = self.disc(0.1, 0.2, 1.0) + self.barrel(-0.1, 0.1, 0.2)
        points = [(0.1, 0.05, 0.0), (0.1, 0.05, 0.0), (0.0, 0.199, 0.0)]
        normals = [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, -1.0, 0.0)]
        face, back, inside = forza2dsf.wheel_sky(points, normals, tris)
        self.assertAlmostEqual(face, forza2dsf.WHEEL_SKY_OPEN, delta=0.03)  # open to the outboard side
        self.assertLess(back, 0.03)  # faces the car
        self.assertLess(inside, 0.1)  # closed barrel: the disc in front, the car behind

    def test_open_barrel_inside(self):
        # no disc: the barrel's inside sees out through the open outboard end
        tris = self.barrel(-0.1, 0.1, 0.2)
        (inside,) = forza2dsf.wheel_sky([(0.08, 0.199, 0.0)], [(0.0, -1.0, 0.0)], tris)
        self.assertGreater(inside, 0.1)
        self.assertLess(inside, forza2dsf.WHEEL_SKY_OPEN / 2)


class WheelSource(unittest.TestCase):
    def test_disc_and_pack(self):
        disc = Source("FH1", "FH1", "media/cars/FER_250GTO_64.zip", 0, 0, "car")
        self.assertEqual(port_car.wheel_source(disc, "FER_250GTO_64"), ("media/wheels/FER_250GTO_64.zip", ""))
        fm4 = Source("FM4", "FM4 disc 1", "Media/cars/ALF_Mito_09.zip", 0, 0, "car")
        self.assertEqual(port_car.wheel_source(fm4, "ALF_Mito_09"), ("Media/wheels/ALF_Mito_09.zip", ""))
        pack = Source(
            "FM4",
            "FM4 disc 2",
            "Media/DLCZips/0001_pri_65.zip::media/cars/dod_chargerdaytona_69/",
            0,
            0,
            "car",
            package="content/x",
        )
        self.assertEqual(
            port_car.wheel_source(pack, "DOD_ChargerDaytona_69"),
            ("Media/DLCZips/0001_pri_65.zip", "media/wheels/dod_chargerdaytona_69/"),
        )


if __name__ == "__main__":
    unittest.main()


class DensityFloor(unittest.TestCase):
    """A picture spread over a large surface outside the cabin keeps FLOOR_DENSITY texels per
    metre in the atlas (the F50's engine under its rear window, issue #299); badges, the
    cabin and the cockpit's atlas keep the uniform scale."""

    def setUp(self):
        size = 512
        nodamage = bytearray()
        for y in range(size):
            for x in range(size):
                nodamage += bytes(((x * 7 + y * 13) % 256, (x * 3) % 256, (y * 5) % 256, 255))  # artwork, not a swatch
        atlases = {fm.NODAMAGE: (size, size, nodamage), fm.LIGHTS: (size, size, bytearray(size * size * 4))}

        class FakeAtlases:
            def __init__(self, *_a, **_k):
                self.car_dir = None

            def get(self, family):
                return atlases[family]

        self.patches = [
            mock.patch.object(fm, "AtlasCache", FakeAtlases),
            mock.patch.object(fm, "shader_settings", lambda _car_dir: {}),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    @staticmethod
    def _section(name, size_m, uv0, uv1, technique="interior"):
        """A square of size_m metres (two triangles) mapped onto the UV square uv0..uv1."""
        (u0, v0), (u1, v1) = uv0, uv1
        corners = [((0.0, 0.0, 0.0), (u0, v0)), ((size_m, 0.0, 0.0), (u1, v0)), ((size_m, size_m, 0.0), (u1, v1))]
        corners.append(((0.0, size_m, 0.0), (u0, v1)))
        verts = [carbin.Vertex(p, uv, (0.0, 0.0), (0.0, 0.0, 1.0)) for p, uv in corners]
        sub = carbin.SubSection(technique, 1, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2, 0, 2, 3])
        return carbin.Section(name, (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], [sub])

    def _plan(self, picture_section="body", **kwargs):
        # 41 x 41 texels over 1 m2 (41 texels/m) and 384 x 384 texels over 4 cm2
        picture = self._section(picture_section, 1.0, (0.0, 0.0), (0.08, 0.08))
        badge = self._section("bumperFa", 0.02, (0.25, 0.25), (1.0, 1.0), "badge")
        t = dm.Texturing(Path(), size=(128, 128), gloss_enabled=False, **kwargs)
        t.plan([picture, badge], {1})
        regions = sorted(t.regions[fm.NODAMAGE], key=lambda r: r.src)
        return t, regions[0], regions[1]

    def test_picture_raised_badge_pays(self):
        t, picture, badge = self._plan()
        uniform = t.scale[fm.NODAMAGE]
        self.assertAlmostEqual(badge.scale, uniform)
        self.assertLess(uniform, 0.25)
        # 41 source texels per metre, under FLOOR_DENSITY: at its Forza resolution
        self.assertAlmostEqual(picture.floor, 1.0)
        self.assertGreater(picture.scale, uniform)
        self.assertLessEqual(picture.scale, 1.0)
        self.assertIn((fm.NODAMAGE, t.regions[fm.NODAMAGE].index(picture)), t.raised)
        self.assertIn("raised to", t.summary())
        # the picture's atlas UVs span its region at its own scale
        section = self._section("body", 1.0, (0.0, 0.0), (0.08, 0.08))
        t.plan([section, self._section("bumperFa", 0.02, (0.25, 0.25), (1.0, 1.0), "badge")], {1})
        uvs, _ = t.triangle_uvs(section, section.subsections[0], 0, [v.uv0 for v in section.lod_vertices[:3]])
        r = next(r for r in t.regions[fm.NODAMAGE] if r.src[0] <= 0)
        self.assertAlmostEqual((uvs[1][0] - uvs[0][0]) * 128, 0.08 * 512 * r.scale, places=3)

    def test_cabin_and_cockpit_keep_the_uniform_scale(self):
        t, picture, _ = self._plan(picture_section="interior")
        self.assertEqual(picture.floor, 0.0)
        self.assertAlmostEqual(picture.scale, t.scale[fm.NODAMAGE])
        t, picture, _ = self._plan(classifier=fm.classify)
        self.assertEqual(picture.floor, 0.0)
        self.assertEqual(t.raised, {})

    def test_floor_share_is_capped(self):
        with mock.patch.object(dm.layout, "FLOOR_MAX_SHARE", 0.05):
            _, picture, _ = self._plan()
        rect = (picture.src[2] - picture.src[0]) * (picture.src[3] - picture.src[1])
        self.assertLessEqual(rect * picture.floor**2, 0.05 * 128 * 128 + 1e-6)
        self.assertLess(picture.floor, 1.0)


# --- batched alpha-cut equivalence -------------------------------------------------------


def test_triangles_alpha_cut_matches_one_by_one():
    rng = np.random.default_rng(12)
    cuts = 0
    for case in range(12):
        width, height = int(rng.choice([4, 64, 512])), int(rng.choice([4, 32, 256]))
        rgba = rng.integers(0, 256, (height, width, 4), dtype=np.uint8)
        rgba[..., 3] = np.where(rng.random((height, width)) < 0.7, 0, rgba[..., 3])  # mostly cut
        if case % 3 == 0:
            rgba[: height // 2, :, 3] = 255  # an opaque half
        atlas = (width, height, bytearray(rgba.tobytes()))
        n = int(rng.choice([0, 1, 300, 2000]))
        a = rng.uniform(-0.2, 1.2, (n, 1, 2))
        size = rng.choice([0.0005, 0.01, 0.2], (n, 1, 1))
        uvs = a + rng.normal(0, 1, (n, 3, 2)) * size
        if n:
            uvs[: n // 10, 2] = uvs[: n // 10, 0]  # degenerate
            uvs[n // 10 : n // 5] = np.round(uvs[n // 10 : n // 5] * (width, height)) / (width, height)
        tris = [[tuple(map(float, p)) for p in t] for t in uvs]
        want = [fm.triangle_alpha_cut(atlas, t) for t in tris]
        assert fm.triangles_alpha_cut(atlas, tris) == want, case
        cuts += sum(want)
    assert cuts > 100


def test_triangles_alpha_cut_non_finite_raises():
    atlas = (8, 8, bytearray(8 * 8 * 4))
    try:
        fm.triangles_alpha_cut(
            atlas, [[(0.1, 0.1), (0.5, 0.1), (0.1, 0.5)], [(float("nan"), 0.1), (0.5, 0.1), (0.1, 0.5)]]
        )
    except ValueError:
        return
    raise AssertionError("no error")


# --- DXT5 block encoder & DDS reuse equivalence ------------------------------------------


def _q565(r: int, g: int, b: int) -> int:
    return ((r * 31 + 127) // 255) << 11 | ((g * 63 + 127) // 255) << 5 | ((b * 31 + 127) // 255)


def _x565(c: int) -> tuple[int, int, int]:
    r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
    return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)


def _colour_block(px: list[tuple[int, int, int]]) -> bytes:
    lo = [min(p[c] for p in px) for c in range(3)]
    hi = [max(p[c] for p in px) for c in range(3)]
    axis = max(range(3), key=lambda c: hi[c] - lo[c])
    mean = [sum(p[c] for p in px) / 16 for c in range(3)]
    e0, e1 = list(hi), list(lo)
    for c in range(3):
        if c != axis and sum((p[axis] - mean[axis]) * (p[c] - mean[c]) for p in px) < 0:
            e0[c], e1[c] = lo[c], hi[c]
    inset = [(e0[c] - e1[c]) / 16 for c in range(3)]
    e0 = [max(0, min(255, round(e0[c] - inset[c]))) for c in range(3)]
    e1 = [max(0, min(255, round(e1[c] + inset[c]))) for c in range(3)]
    c0, c1 = _q565(*e0), _q565(*e1)
    if c0 < c1:
        c0, c1 = c1, c0
    if c0 == c1:
        return struct.pack("<HHI", c0, c1, 0)
    p0, p1 = _x565(c0), _x565(c1)
    pal = [p0, p1, tuple((2 * a + b) // 3 for a, b in zip(p0, p1)), tuple((a + 2 * b) // 3 for a, b in zip(p0, p1))]
    bits = 0
    for i, p in enumerate(px):
        best = min(range(4), key=lambda k: (p[0] - pal[k][0]) ** 2 + (p[1] - pal[k][1]) ** 2 + (p[2] - pal[k][2]) ** 2)
        bits |= best << (2 * i)
    return struct.pack("<HHI", c0, c1, bits)


def _alpha_block(alpha: list[int]) -> bytes:
    a0, a1 = max(alpha), min(alpha)
    if a0 == a1:
        return bytes((a0, a1)) + bytes(6)
    pal = [a0, a1] + [((7 - k) * a0 + k * a1) // 7 for k in range(1, 7)]
    bits = 0
    for i, a in enumerate(alpha):
        bits |= min(range(8), key=lambda k: abs(a - pal[k])) << (3 * i)
    return bytes((a0, a1)) + bits.to_bytes(6, "little")


def test_vectorised_blocks_match_the_reference():
    rng = np.random.default_rng(9)
    px = rng.integers(0, 256, (300, 16, 4), dtype=np.int64)
    px[:20] = px[:20, :1]  # flat blocks: one colour, one alpha
    px[20:40, :, :3] = rng.integers(100, 104, (20, 16, 3))  # nearly flat
    colour, alpha = dm._colour_blocks(px[:, :, :3]), dm._alpha_blocks(px[:, :, 3])
    for k, block in enumerate(px.tolist()):
        assert colour[k].tobytes() == _colour_block([tuple(t[:3]) for t in block]), k
        assert alpha[k].tobytes() == _alpha_block([t[3] for t in block]), k


def test_dds_reuse_matches_a_fresh_encoding():
    rng = np.random.default_rng(6)
    for fourcc in (b"DXT5", b"DXT1"):
        for width, height, mips in ((64, 32, 5), (256, 256, 9), (16, 16, 3)):
            image = rng.integers(0, 256, (height, width, 4), dtype=np.uint8)
            image[: height // 2, : width // 2] = (40, 80, 120, 200)  # flat blocks too
            reuse: dict = {}
            for step in range(4):
                if step == 1:
                    image[3:9, 5:7, 3] //= 3  # a few texels: their blocks and mips change
                elif step == 2:
                    pass  # nothing changed
                elif step == 3:
                    image[:, :, 0] = 255 - image[:, :, 0]  # every block
                rgba = bytearray(image.tobytes())
                want = dm.dds_file(rgba, width, height, mips, fourcc=fourcc)
                got = dm.dds_file(rgba, width, height, mips, fourcc=fourcc, reuse=reuse)
                assert got == want, (fourcc, width, height, step)


def test_render_again_matches_a_fresh_render():
    size = 32
    rng = np.random.default_rng(1)
    src = bytearray(rng.integers(0, 256, (size, size, 4), dtype=np.uint8).tobytes())

    class Atl:
        def get(self, _family):
            return size, size, src

    def texturing():
        t = dm.Texturing(Path(), size=(64, 32))
        t.families = (fm.LIGHTS_RAW, fm.NODAMAGE)
        t.atlases = Atl()
        t.regions = {
            fm.LIGHTS_RAW: [dm.Region(fm.LIGHTS_RAW, (8, 4, 16, 12), (0, 0), (8 + 2 * dm.PAD, 8 + 2 * dm.PAD))],
            fm.NODAMAGE: [dm.Region(fm.NODAMAGE, (0, 0, 20, 20), (24, 0), (10 + 2 * dm.PAD, 10 + 2 * dm.PAD))],
        }
        t.scale = {fm.LIGHTS_RAW: 1.0, fm.NODAMAGE: 0.5}
        return t

    again = texturing()
    first = bytes(again.render())
    assert bytes(again.render()) == first
    src[0:4] = bytes((255, 0, 0, 255))
    fresh = texturing()
    assert bytes(again.render()) == bytes(fresh.render()) != first


# --- wheel_sky ray-marching equivalence --------------------------------------------------


def _wheel_sky_reference(points, normals, triangles) -> list[float]:
    """The original: the voxels filled one (triangle count, sample) array at a
    time, the rays stepped one voxel at a time."""
    pts = np.asarray(points, float).reshape(-1, 3)
    if not len(pts):
        return []
    nrm = np.asarray(normals, float).reshape(-1, 3)
    nrm = nrm / np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    tri = np.asarray(triangles, float).reshape(-1, 3, 3)
    h = forza2dsf.WHEEL_AO_VOXEL
    corners = np.concatenate([tri.reshape(-1, 3), pts])
    lo = corners.min(0) - 2 * h
    dims = np.ceil((corners.max(0) + 2 * h - lo) / h).astype(int) + 1
    grid = np.zeros(dims, bool)
    if len(tri):  # each triangle sampled at half-voxel spacing
        a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
        longest = np.max(
            [np.linalg.norm(b - a, axis=1), np.linalg.norm(c - b, axis=1), np.linalg.norm(a - c, axis=1)], 0
        )
        steps = np.maximum(1, np.ceil(longest / (0.5 * h)).astype(int))
        for n in np.unique(steps):
            sel = steps == n
            i, j = np.mgrid[0 : n + 1, 0 : n + 1]
            keep = i + j <= n
            fu, fv = (i[keep] / n)[None, :, None], (j[keep] / n)[None, :, None]
            s = a[sel][:, None] + fu * (b[sel] - a[sel])[:, None] + fv * (c[sel] - a[sel])[:, None]
            q = np.floor((s.reshape(-1, 3) - lo) / h).astype(int)
            grid[q[:, 0], q[:, 1], q[:, 2]] = True
    hemi = forza2dsf._hemisphere(forza2dsf.WHEEL_AO_RAYS)
    helper = np.where(np.abs(nrm[:, :1]) < 0.9, [[1.0, 0.0, 0.0]], [[0.0, 1.0, 0.0]])
    t = np.cross(nrm, helper)
    t /= np.linalg.norm(t, axis=1, keepdims=True)
    bt = np.cross(nrm, t)
    dirs = (
        hemi[None, :, :1] * t[:, None] + hemi[None, :, 1:2] * bt[:, None] + hemi[None, :, 2:] * nrm[:, None]
    ).reshape(-1, 3)
    pos = np.repeat(pts + nrm * h, forza2dsf.WHEEL_AO_RAYS, 0)
    light = np.zeros(len(dirs))
    alive = dirs[:, 0] >= 0  # inboard: the car
    travelled, length = 0.0, float(np.linalg.norm(dims * h))
    while travelled < length and alive.any():
        idx = np.nonzero(alive)[0]
        q = np.floor((pos[idx] - lo) / h).astype(int)
        inside = np.all((q >= 0) & (q < dims), 1)
        gone = idx[~inside]
        light[gone] = np.where(q[~inside, 0] >= dims[0], 1.0, forza2dsf.WHEEL_SKY_SIDE)
        alive[gone] = False
        idx, q = idx[inside], q[inside]
        if travelled >= forza2dsf.WHEEL_AO_SKIP * h:
            alive[idx[grid[q[:, 0], q[:, 1], q[:, 2]]]] = False
        pos[idx] += dirs[idx] * h
        travelled += h
    vis = light.reshape(-1, forza2dsf.WHEEL_AO_RAYS).mean(1)
    return [round(float(forza2dsf.WHEEL_SKY_OPEN * v), 4) for v in vis]


def _wheel_mesh(rng: np.random.Generator, spokes: int, segments: int):
    radius, width = rng.uniform(0.25, 0.4), rng.uniform(0.15, 0.3)
    tris = []
    ring = [(math.cos(a), math.sin(a)) for a in np.linspace(0, 2 * math.pi, segments + 1)]
    for (c0, s0), (c1, s1) in itertools.pairwise(ring):
        a, b = (-width / 2, radius * c0, radius * s0), (width / 2, radius * c0, radius * s0)
        c, d = (-width / 2, radius * c1, radius * s1), (width / 2, radius * c1, radius * s1)
        tris += [(a, b, c), (b, d, c)]
    for k in range(spokes):
        t = 2 * math.pi * k / spokes
        hub = (width / 4, 0.0, 0.0)
        tris.append(
            (
                hub,
                (0.0, radius * math.cos(t), radius * math.sin(t)),
                (0.0, radius * math.cos(t + 0.2), radius * math.sin(t + 0.2)),
            )
        )
    tris = np.array(tris) + rng.normal(0, 0.002, (len(tris), 3, 3))
    pick = rng.integers(0, len(tris), 300)
    w = rng.dirichlet((1, 1, 1), 300)
    points = np.einsum("nk,nka->na", w, tris[pick])
    normals = rng.normal(size=(300, 3))
    if rng.random() < 0.3:
        points = np.round(points / forza2dsf.WHEEL_AO_VOXEL) * forza2dsf.WHEEL_AO_VOXEL
    return points.tolist(), normals.tolist(), tris.tolist()


def test_wheel_sky_matches_the_voxel_loop():
    rng = np.random.default_rng(3)
    block = f2d_wheels._sky.WHEEL_AO_BLOCK
    try:
        for case in range(8):
            f2d_wheels._sky.WHEEL_AO_BLOCK = (1, 5, 16, block)[case % 4]
            points, normals, tris = _wheel_mesh(rng, int(rng.integers(0, 9)), int(rng.integers(6, 40)))
            assert forza2dsf.wheel_sky(points, normals, tris) == _wheel_sky_reference(points, normals, tris)
        assert forza2dsf.wheel_sky([], [], []) == _wheel_sky_reference([], [], []) == []
        lone = ([(0.0, 0.0, 0.0)], [(1.0, 0.0, 0.0)], [])
        assert forza2dsf.wheel_sky(*lone) == _wheel_sky_reference(*lone)
    finally:
        f2d_wheels._sky.WHEEL_AO_BLOCK = block
