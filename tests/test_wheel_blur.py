"""Regression tests for the wheel speed blur (research/wheels.md, "Speed blur"): the disc
forza2dsf.wheel_blur_section puts over the rim face, its vertex semantic 9 and material,
the blur disc's texels and tint (dsf_materials.rim_rotational_mean, wheel_blur_ramp) and the wheel blur
colour (paint.set_wheel_blur_colour), on synthetic data (no game or Forza files).

    uv run python tests/test_wheel_blur.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import math
import struct
import unittest
from pathlib import Path
from unittest import mock

from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import forza2dsf, paint
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.forza2dsf import wheels as f2d_wheels
from dsfforza.formats import carbin
from dsfforza.formats.chnk import Entry

IDENTITY_UV = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)


def _e(tag, payload=None, children=None) -> Entry:
    return Entry(tag, 0, len(payload or b""), 0, 0, None, children=children, payload=payload)


def _ring(radius: float, x: float, count: int = 12):
    return [
        (x, radius * math.sin(2 * math.pi * k / count), radius * math.cos(2 * math.pi * k / count))
        for k in range(count)
    ]


def _wheel(lods=(1, 5), rim_at=(1,)):
    """A Forza wheel model (rim face at -x): spokes from a hub at x -0.06 to a lip at x -0.10,
    r 0.2; a tyre r 0.21..0.30; Forza's blur_rim disc at x -0.05, r 0..0.15, mapped onto its
    picture like Forza's (picture radius 0.5 = 0.2 m). `rim_at`: the LODs with a sharp rim."""
    verts, subs = [], []

    def add(points, uv=None):
        base = len(verts)
        for p in points:
            u = (0.5 + p[2] / 0.4, 0.5 - p[1] / 0.4) if uv is None else uv
            verts.append(carbin.Vertex(p, u, (0.0, 0.0), (-1.0, 0.0, 0.0)))
        return base

    for lod in lods:
        hub = add([(-0.06, 0.0, 0.0)])
        lip = add(_ring(0.2, -0.10))
        spokes = [i for k in range(0, 12, 3) for i in (hub, lip + k, lip + k + 1)]
        if lod in rim_at:
            subs.append(carbin.SubSection("rim", lod, 4, IDENTITY_UV, spokes))
        inner, outer = add(_ring(0.21, -0.11)), add(_ring(0.30, -0.10))
        tyre = []
        for k in range(12):
            a, b, c, d = inner + k, inner + (k + 1) % 12, outer + k, outer + (k + 1) % 12
            tyre += [a, c, d, a, d, b]
        subs.append(carbin.SubSection("tire", lod, 4, IDENTITY_UV, tyre))
        centre, ring = add([(-0.05, 0.0, 0.0)]), add(_ring(0.15, -0.05))
        blur = [i for k in range(12) for i in (centre, ring + k, ring + (k + 1) % 12)]
        subs.append(carbin.SubSection("blur_rim", lod, 4, IDENTITY_UV, blur))
    return carbin.Section("wheel", (0.0, 0.0, 0.0), (-0.1, -0.3, -0.3), (0.1, 0.3, 0.3), verts, [], subs, 3)


class Disc(unittest.TestCase):
    def setUp(self):
        self.wheel = _wheel()
        self.disc = forza2dsf.wheel_blur_section([self.wheel], {1, 5})
        self.by_lod = {sub.lod: sub for sub in self.disc.subsections}

    def points(self, lod):
        return [self.disc.lod_vertices[i] for t in self.by_lod[lod].triangles() for i in t]

    def test_one_disc_per_lod(self):
        self.assertEqual(self.disc.name, forza2dsf.WHEEL_BLUR_SECTION)
        self.assertEqual(sorted(self.by_lod), [1, 5])
        for sub in self.disc.subsections:
            self.assertEqual(sub.material, fm.WHEEL_BLUR_TECHNIQUE)
            self.assertTrue(forza2dsf.is_blur_disc(sub))

    def test_fades_in_over_a_rim_and_stays_without_one(self):
        """Forza's LOD 5 (503 roster cars) has no sharp rim, only its blur disc: the disc is the
        rim there and is always drawn."""
        self.assertFalse(self.by_lod[1].always)
        self.assertTrue(self.by_lod[5].always)
        self.assertTrue(forza2dsf.wheel_has_rim([self.wheel], 1))
        self.assertFalse(forza2dsf.wheel_has_rim([self.wheel], 5))

    def test_in_front_of_the_rim_out_to_its_edge(self):
        pts = self.points(1)
        radii = [math.hypot(v.position[1], v.position[2]) for v in pts]
        self.assertAlmostEqual(max(radii), 0.2, places=3)  # the lip, inside the tyre (0.21)
        hub = min(pts, key=lambda v: math.hypot(v.position[1], v.position[2]))
        edge = max(pts, key=lambda v: math.hypot(v.position[1], v.position[2]))
        # the outermost rim point near each ring (the lip at -0.10 reaches the outer rings),
        # WHEEL_BLUR_LIFT in front; the face is at -x in Forza's wheel frame
        self.assertLess(hub.position[0], -0.06)
        self.assertAlmostEqual(edge.position[0], -0.10 - forza2dsf.WHEEL_BLUR_LIFT, places=4)
        for v in pts:
            self.assertEqual(v.normal, (-1.0, 0.0, 0.0))

    def test_flat_face_takes_one_ring(self):
        """LOD 5: the blur_rim and tyre only, a flat face: the centre fan alone."""
        self.assertEqual(len(self.by_lod[5].triangles()), forza2dsf.WHEEL_BLUR_SEGMENTS)

    def test_uvs(self):
        """UV0: the vanilla disc map over the largest edge of the LODs (0.2 m: LOD 1's lip; one
        map for the slot they share), never clamped; UV1: the vanilla disc map over each LOD's
        own edge (picture radius 0.5 there), for the shared SpokeDisc texture."""
        for lod, edge in ((1, 0.2), (5, 0.15)):  # LOD 5's face is Forza's blur_rim, r 0.15
            for v in self.points(lod):
                _, y, z = v.position
                self.assertAlmostEqual(v.uv0[0], 0.5 + z / 0.4, places=4)
                self.assertAlmostEqual(v.uv0[1], 0.5 - y / 0.4, places=4)
                self.assertAlmostEqual(v.uv1[0], 0.5 + z / (2 * edge), places=4)
                self.assertAlmostEqual(v.uv1[1], 0.5 - y / (2 * edge), places=4)

    def test_no_rim_geometry_no_disc(self):
        tyre_only = carbin.Section("wheel", (0, 0, 0), (0, 0, 0), (0, 0, 0), self.wheel.lod_vertices, [], [])
        tyre_only.subsections = [s for s in self.wheel.subsections if s.material == "tire"]
        self.assertIsNone(forza2dsf.wheel_blur_section([tyre_only], {1}))

    def test_rim_drawn_as_emblem(self):
        """DOD_StealthTurbo_96 draws its whole rim with wheel_emblem (from the wheel texture):
        a sharp rim, so the disc fades in; a lone centre cap is no rim."""
        for sub in self.wheel.subsections:
            if sub.material == "rim":
                sub.material = "wheel_emblem"
        self.assertTrue(forza2dsf.wheel_has_rim([self.wheel], 1))
        cap = carbin.Section("cap", (0, 0, 0), (0, 0, 0), (0, 0, 0), [], [], [])
        cap.lod_vertices = [carbin.Vertex(p, (0, 0), (0, 0), (-1, 0, 0)) for p in [(-0.1, 0, 0), *_ring(0.03, -0.1)]]
        cap.subsections = [carbin.SubSection("rim", 5, 4, IDENTITY_UV, [0, 1, 2, 0, 2, 3])]
        self.assertFalse(forza2dsf.wheel_has_rim([self.wheel, cap], 5))

    def test_tyre_closing_the_wheel(self):
        """DOD_ViperSRT10_03's tyre mesh also closes the wheel at r 0: the disc still ends at
        the tyre's inner radius, not at the axle."""
        verts = self.wheel.lod_vertices
        base = len(verts)
        verts.append(carbin.Vertex((0.1, 0.0, 0.0), (0, 0), (0, 0), (1, 0, 0)))
        tyre = next(s for s in self.wheel.subsections if s.material == "tire" and s.lod == 1)
        tyre.indices += [base, base - 1, base - 2]  # a fan triangle from the axle (inboard)
        disc = forza2dsf.wheel_blur_section([self.wheel], {1})
        radii = [math.hypot(v.position[1], v.position[2]) for v in disc.lod_vertices]
        self.assertAlmostEqual(max(radii), 0.2, places=3)

    def test_left_out_of_the_wheels_sky(self):
        """The disc must not shade the rim it covers (wheel_skies' voxel march)."""
        with mock.patch.object(f2d_wheels, "wheel_sky", side_effect=lambda pts, _nrm, tris: [len(tris)] * len(pts)):
            f2d_wheels._wheel_sky_cache.clear()
            with_disc = forza2dsf.wheel_skies([self.wheel, self.disc], 1)
            f2d_wheels._wheel_sky_cache.clear()
            alone = forza2dsf.wheel_skies([self.wheel], 1)
        self.assertEqual(with_disc, alone)


class Geometry(unittest.TestCase):
    """add_geometry writes the disc like vanilla discs: stride 20, MODL flag 7, semantic 9
    byte 3 = 2 (fades in) or 1 (always), and the rim's sky ring by ring (wheel_blur_skies)."""

    def build(self, textures=None, shared=None):
        wheel = _wheel()
        disc = forza2dsf.wheel_blur_section([wheel], {1, 5})
        out = {}
        for lod in (1, 5):
            builder = forza2dsf.Builder(b"\x01\x02\x03\x04")
            subs = forza2dsf.add_geometry(
                builder, [wheel, disc], lod, forza2dsf.Placement(0.0, 0.0), wheel=True, textures=textures, shared=shared
            )
            out[lod] = (builder, subs)
        self.wheel, self.disc = wheel, disc
        return out

    def disc_vertices(self, builder, subs, material):
        (sub,) = [s for s in subs if s.material == material]
        self.assertEqual((sub.stride, sub.flag), (20, 7))
        data = builder.buffers[20]
        first = min(builder.indices[sub.first_index : sub.first_index + sub.index_count])
        last = max(builder.indices[sub.first_index : sub.first_index + sub.index_count])
        return [data[(sub.base_vertex + i) * 20 : (sub.base_vertex + i + 1) * 20] for i in range(first, last + 1)]

    def test_shared_disc_without_textures(self):
        built = self.build()
        skies = forza2dsf.wheel_skies([self.wheel], 1)
        for lod, byte3 in ((1, 2), (5, 1)):
            builder, subs = built[lod]
            verts = self.disc_vertices(builder, subs, forza2dsf.SPOKE_DISC)
            # LOD 5 has no sharp rim: its disc takes LOD 1's rim's sky, as its texels do
            want = forza2dsf.wheel_blur_skies(
                [self.wheel, self.disc], lod, lambda at: skies if at == 1 else {}, lambda _s, _u: True
            )
            self.assertTrue(want)
            levels = {round(w * 4096) for w in want.values()}
            for v in verts:
                x, _, _, w = struct.unpack_from("<4h", v)
                self.assertEqual(v[12:16], bytes((0, 0, 0, byte3)))  # semantic 9 after position and UV
                self.assertIn(w, levels)
                self.assertTrue(0 < w <= round(forza2dsf.WHEEL_SKY_OPEN * 4096))  # the rim face's sky
                self.assertGreater(x, 0)  # turned to face +x, like vanilla discs

    def test_exterior_uses_the_lod1_disc(self):
        built = self.build(shared=forza2dsf.SHARED_EXTERIOR)
        builder, subs = built[1]
        self.assertTrue(self.disc_vertices(builder, subs, forza2dsf.SPOKE_DISC_LOD1))
        self.assertEqual(forza2dsf.MATERIAL_LAYOUT[forza2dsf.SPOKE_DISC_LOD1], (20, 7))


def _annulus(r0, r1, x, a0=0.0, a1=2 * math.pi, n=72):
    """Triangles (3 positions each) of a flat annulus facing the axle, at x."""
    tris = []
    for k in range(n):
        t0, t1 = a0 + (a1 - a0) * k / n, a0 + (a1 - a0) * (k + 1) / n
        p = [(x, r * math.cos(t), r * math.sin(t)) for r in (r0, r1) for t in (t0, t1)]
        tris += [[p[0], p[1], p[2]], [p[1], p[3], p[2]]]
    return tris


def _section(name, parts):
    """A carbin section of (material, lod, triangles) parts, each its own vertices."""
    verts, subs = [], []
    for material, lod, tris in parts:
        base = len(verts)
        for t in tris:
            verts += [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (-1.0, 0.0, 0.0)) for p in t]
        subs.append(carbin.SubSection(material, lod, 4, IDENTITY_UV, list(range(base, len(verts)))))
    return carbin.Section(name, (0.0, 0.0, 0.0), (-0.1, -0.3, -0.3), (0.1, 0.3, 0.3), verts, [], subs, 3)


def _dish(radii, lods=(1,), always=()):
    """A blur disc (wheel_blur_section's layout) with rings at `radii` (the first 0)."""
    verts, subs = [], []
    count = forza2dsf.WHEEL_BLUR_SEGMENTS
    for lod in lods:
        base = len(verts)
        verts.append(carbin.Vertex((-0.11, 0.0, 0.0), (0.5, 0.5), (0.5, 0.5), (-1.0, 0.0, 0.0)))
        for r in radii[1:]:
            for j in range(count):
                a = 2 * math.pi * j / count
                verts.append(carbin.Vertex((-0.11, r * math.sin(a), r * math.cos(a)), (0, 0), (0, 0), (-1, 0, 0)))
        idx = [i for j in range(count) for i in (base, base + 1 + j, base + 1 + (j + 1) % count)]
        for k in range(1, len(radii) - 1):
            inner, outer = base + 1 + (k - 1) * count, base + 1 + k * count
            for j in range(count):
                a, b, c, d = inner + j, inner + (j + 1) % count, outer + j, outer + (j + 1) % count
                idx += [a, c, d, a, d, b]
        sub = carbin.SubSection(fm.WHEEL_BLUR_TECHNIQUE, lod, 4, IDENTITY_UV, idx)
        sub.always = lod in always
        subs.append(sub)
    return carbin.Section(forza2dsf.WHEEL_BLUR_SECTION, (0, 0, 0), (0, 0, 0), (0, 0, 0), verts, [], subs, 3)


# DiscSky's rim: its parts' baked skies and albedos
_SKY = {"bright": 0.4, "dark": 0.1, "hidden": 0.9}
_ALBEDO = {"bright": 1.0, "dark": 0.0, "hidden": 1.0}


class DiscSky(unittest.TestCase):
    """The disc's baked sky (wheel_blur_skies, forza-lamps-blur-re.md 2.4): the rim's sky weighted
    by the luminance the rim is drawn with, so that the affine light function times the disc's mean
    albedo gives the spinning rim's light back; linear between the disc's rings, a fit of it."""

    def setUp(self):
        # A bright half and a dark half to r 0.2; behind them (x -0.05) a surface they hide; a
        # tyre outside.
        self.rim = _section(
            "wheel",
            [
                ("bright", 1, _annulus(0.0, 0.2, -0.10, 0.0, math.pi)),
                ("dark", 1, _annulus(0.0, 0.2, -0.10, math.pi, 2 * math.pi)),
                ("hidden", 1, _annulus(0.0, 0.2, -0.05)),
                ("tire", 1, _annulus(0.21, 0.3, -0.10)),
            ],
        )
        self.skies = {}
        for sub in self.rim.subsections:
            for i in sub.indices:
                self.skies[(id(self.rim.lod_vertices), i)] = _SKY.get(sub.material, 0.0)

    def rings(self, disc, lod=1, albedo=None, skies_at=None):
        out = forza2dsf.wheel_blur_skies(
            [self.rim, disc], lod, skies_at or (lambda _at: self.skies), lambda _s, _u: True, albedo=albedo
        )
        pool = disc.lod_vertices
        by_r = {}
        for (pid, i), w in out.items():
            self.assertEqual(pid, id(pool))
            by_r.setdefault(round(math.hypot(*pool[i].position[1:]), 4), set()).add(w)
        for values in by_r.values():
            self.assertEqual(len(values), 1)  # one sky per ring
        return {r: values.pop() for r, values in by_r.items()}

    def albedo(self, _section, sub):
        grey = _ALBEDO[sub.material]
        return lambda _k, w: [[grey] * 3] * len(w)

    def test_weighted_by_the_drawn_luminance(self):
        rings = self.rings(_dish([0.0, 0.05, 0.15]), albedo=self.albedo)
        for r in (0.0, 0.05, 0.15):
            self.assertAlmostEqual(rings[r], 0.4, places=3)  # the dark half draws nothing to light

    def test_covered_samples_alike_without_albedo(self):
        rings = self.rings(_dish([0.0, 0.05, 0.15]))
        for r in (0.0, 0.05, 0.15):
            self.assertAlmostEqual(rings[r], 0.25, places=3)  # half bright, half dark; not what they hide

    def test_fit_keeps_the_rims_light(self):
        """A step the disc's rings can't follow: the fit still gives the disc the rim's light
        summed over its area (sky x mean against lit), within the rim's own skies."""
        import numpy as np

        knots = np.array([0.0, 0.05, 0.15])
        rr = (np.arange(64) + 0.5) / 64 * 0.15
        mean = np.where(rr < 0.1, 0.5, 0.25)
        lit = np.where(rr < 0.1, 0.5 * 0.3, 0.25 * 0.4)
        values = f2d_wheels._knot_skies(knots, rr, mean, lit, (0.0, 1.0))
        sky = np.interp(rr, knots, values)
        self.assertAlmostEqual(float((sky * mean * rr).sum()), float((lit * rr).sum()), places=6)
        values = f2d_wheels._knot_skies(knots, rr, mean, lit, (0.3, 0.4))  # the rim's skies bound it
        self.assertTrue(((values >= 0.3) & (values <= 0.4)).all())
        np.testing.assert_allclose(f2d_wheels._knot_skies(knots, rr, None, None, None), 0.0)  # no rim: black

    def test_lod_without_a_rim_takes_the_finest_rims(self):
        disc = _dish([0.0, 0.05, 0.15], lods=(1, 5), always=(5,))
        asked = []

        def skies_at(at):
            asked.append(at)
            return self.skies

        rings = self.rings(disc, lod=5, albedo=self.albedo, skies_at=skies_at)
        self.assertEqual(set(asked), {1})
        self.assertAlmostEqual(rings[0.15], 0.4, places=3)

    def test_always_disc_includes_source_lod_rotor_behind_dark_spokes(self):
        """A lower-LOD always-visible disc omits the rotor from its drawn sections, but its sky
        must still see the source LOD's axle rotor behind dark spokes (matching the shared ramp)."""
        # LOD 1 dark spokes cover half the disc at high sky (0.8) with very low albedo (0.01);
        # the rotor sits behind them at low sky (0.1) with bright albedo (0.5).
        spokes = _section("wheel", [("dark_spoke", 1, _annulus(0.0, 0.2, -0.10, 0.0, math.pi))])
        rotor = _section("brake_rotor", [("rotor_disc", 1, _annulus(0.0, 0.2, -0.02))])
        disc = _dish([0.0, 0.05, 0.15], lods=(1, 5), always=(5,))
        skies = {}
        for i in spokes.subsections[0].indices:
            skies[(id(spokes.lod_vertices), i)] = 0.8
        for i in rotor.subsections[0].indices:
            skies[(id(rotor.lod_vertices), i)] = 0.1
        alb = {"dark_spoke": 0.01, "rotor_disc": 0.5}

        def albedo(_s, sub):
            return lambda _k, w, v=alb[sub.material]: [[v] * 3] * len(w)

        # Without sections_at (old bug): rotor missing at LOD 5 -> disc takes spokes' sky 0.8 (~7x too bright).
        without = forza2dsf.wheel_blur_skies([spokes, disc], 5, lambda _at: skies, lambda _s, _u: True, albedo=albedo)
        # With sections_at(1) supplying [spokes, rotor]: rotor dominates luminance -> sky near (0.01*0.8 + 0.5*0.1)/(0.01 + 0.5) = 0.1137.
        with_rotor = forza2dsf.wheel_blur_skies(
            [spokes, disc],
            5,
            lambda _at: skies,
            lambda _s, _u: True,
            albedo=albedo,
            sections_at=lambda at: [spokes, rotor] if at == 1 else [spokes],
        )
        expected = (0.01 * 0.8 + 0.5 * 0.1) / (0.01 + 0.5)
        self.assertGreater(min(without.values()), 0.75)
        for v in with_rotor.values():
            self.assertAlmostEqual(v, expected, places=2)

    def test_past_the_face_and_nothing_at_all(self):
        rings = self.rings(_dish([0.0, 0.05, 0.15, 0.25]), albedo=self.albedo)
        self.assertAlmostEqual(rings[0.25], 0.4, places=3)  # lit only from inside, by the fit
        empty = _section("wheel", [("tire", 1, _annulus(0.21, 0.3, -0.10))])
        out = forza2dsf.wheel_blur_skies([empty, _dish([0.0, 0.1])], 1, lambda _at: {}, lambda _s, _u: True)
        self.assertEqual(set(out.values()), {0.0})

    def test_non_finite_sky_left_out(self):
        for sub in self.rim.subsections:
            if sub.material == "dark":
                for i in sub.indices:
                    self.skies[(id(self.rim.lod_vertices), i)] = float("nan")
        rings = self.rings(_dish([0.0, 0.05, 0.15]))
        self.assertAlmostEqual(rings[0.15], 0.4, places=3)

    def test_face_raster(self):
        """The front-most triangle along the axle; edge-on and non-finite ones cover nothing."""
        import numpy as np

        front = [[(-0.2, -1.0, -1.0), (-0.2, 1.0, -1.0), (-0.2, 0.0, 1.0)]]
        back = [[(0.0, -1.0, -1.0), (0.0, 1.0, -1.0), (0.0, 0.0, 1.0)]]
        edge_on = [[(-0.5, 0.0, -1.0), (0.5, 0.0, -1.0), (-0.5, 0.0, 1.0)]]
        broken = [[(-0.9, -1.0, -1.0), (-0.9, 1.0, -1.0), (-0.9, float("nan"), 1.0)]]
        index, w = forza2dsf.face_raster(back + edge_on + broken + front, (0.0, 0.0), [0.0, 0.1, 5.0], 8)
        np.testing.assert_array_equal(index[:2], 3)
        np.testing.assert_array_equal(index[2], -1)  # outside every triangle
        np.testing.assert_allclose(w[:2].sum(-1), 1.0)


class Picture(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(fm.classify_wheel(fm.WHEEL_BLUR_TECHNIQUE), (fm.TEXTURED, fm.WHEEL_BLUR))
        self.assertEqual(fm.classify_wheel("blur_rim")[0], fm.SKIP)  # Forza's own discs stay out
        self.assertTrue(dm.is_atlas_kind(dm.WHEEL_BLUR_MAT))

    def test_swatch_albedo(self):
        """What a wheel part draws with off the wheel atlas: GLOBAL_Tyre's swatch at its
        wheel_role (a rim without the wheel texture or whose UVs tile; the brake rotor);
        nothing for what isn't drawn."""
        import numpy as np

        t = dm.Texturing(Path())
        wheel = _wheel()
        by = {sub.material: sub for sub in wheel.subsections if sub.lod == 1}
        w = np.array([[1.0, 0.0, 0.0]])
        rim = t.wheel_albedo(wheel, by["rim"])(0, w)
        np.testing.assert_allclose(rim, dm._srgb_decode(np.full((1, 3), 131 / 255)))
        self.assertIsNone(t.wheel_albedo(wheel, by["blur_rim"]))
        rotor = carbin.SubSection(forza2dsf.ROTOR_DISC, 1, 4, IDENTITY_UV, [0, 1, 2])
        np.testing.assert_allclose(t.wheel_albedo(wheel, rotor)(0, w), dm._srgb_decode(np.full((1, 3), 106 / 255)))

    def test_rotational_mean(self):
        """M(r) (forza-lamps-blur-re.md 2.4): a ring wholly covered by one colour has that colour;
        one covered on half its angles, half of it (the gaps draw nothing); the front-most surface
        (smallest x) is the one seen."""
        import numpy as np

        def annulus(r0, r1, x, a0=0.0, a1=2 * np.pi, n=72):
            tris = []
            for k in range(n):
                t0, t1 = a0 + (a1 - a0) * k / n, a0 + (a1 - a0) * (k + 1) / n
                p = [(x, r * np.cos(t), r * np.sin(t)) for r in (r0, r1) for t in (t0, t1)]
                tris += [[p[0], p[1], p[2]], [p[1], p[3], p[2]]]
            return tris

        grey = np.array([0.5, 0.5, 0.5])
        front = annulus(0.0, 0.1, -0.10)  # a full disc to r 0.1, in front
        half = annulus(0.1, 0.2, -0.10, 0.0, np.pi)  # half the angles from 0.1 to 0.2
        behind = annulus(0.0, 0.2, -0.05)  # hidden behind both, except where half leaves gaps
        tris = front + half + behind
        cols = [grey] * len(front) + [grey] * len(half) + [np.array([1.0, 0.0, 0.0])] * len(behind)
        rr, mean = dm.rim_rotational_mean(tris, lambda t, w: np.tile(cols[t], (len(w), 1)), (0.0, 0.0), 0.2, 20, 360)
        inner, outer = mean[rr < 0.095], mean[rr > 0.105]
        np.testing.assert_allclose(inner, np.tile(grey, (len(inner), 1)), atol=1e-6)
        np.testing.assert_allclose(outer, np.tile([0.75, 0.25, 0.25], (len(outer), 1)), atol=0.02)
        rr, mean = dm.rim_rotational_mean(
            front + half, lambda _t, w: np.tile(grey, (len(w), 1)), (0.0, 0.0), 0.2, 20, 360
        )
        np.testing.assert_allclose(mean[rr > 0.105], np.tile(grey / 2, (len(mean[rr > 0.105]), 1)), atol=0.02)

    def test_ramp(self):
        """The disc's texels: red encode_sRGB(lum(M(r)) / lum(C)), C the area-weighted mean of M
        with its largest channel 1, so red x C gives each ring's colour back; opaque."""
        import numpy as np

        rr = np.array([0.05, 0.15])
        orange = np.array([0.8, 0.2, 0.0])
        mean = np.stack([orange * 0.5, orange])
        radius = np.array([[0.05, 0.15, np.nan]])
        out, tint = dm.wheel_blur_ramp(radius, rr, mean)
        self.assertAlmostEqual(tint[0], 1.0)
        self.assertAlmostEqual(tint[1], 0.25, places=6)
        lum_c = 0.2126 * tint[0] + 0.7152 * tint[1] + 0.0722 * tint[2]
        lum = mean @ np.array([0.2126, 0.7152, 0.0722])
        red = [round(255 * float(dm._srgb_encode(np.array(v / lum_c)))) for v in lum]
        self.assertEqual([out[0], out[4]], red)
        self.assertEqual(out[8], red[1])  # off the disc: the outermost ring
        self.assertEqual(list(out[1:4]), [round(red[0] * dm.WHEEL_BLUR_GLOSS), 255, 255])


class Atlas(unittest.TestCase):
    """With the shared SpokeDisc materials at hand, the disc samples the picture through the
    atlas on its copy of the SpokeDisc (WHEEL_BLUR_MAT); without the picture, the shared disc."""

    def setUp(self):
        picture = bytearray(bytes((120, 120, 120, 255)) * (64 * 64))
        wheel = bytearray(bytes((200, 200, 200, 0)) * (32 * 32))
        self.atlases = {
            fm.WHEEL: (32, 32, wheel),
            fm.WHEEL_BLUR: (64, 64, picture),
            fm.NODAMAGE: (16, 16, bytearray(16 * 16 * 4)),
            fm.LIGHTS: (16, 16, bytearray(16 * 16 * 4)),
        }
        atlases = self.atlases

        class FakeAtlases:
            def __init__(self, car_dir, lod0=False):
                pass

            def get(self, family):
                return atlases[family]

        self.patches = [mock.patch.object(fm, "AtlasCache", FakeAtlases)]
        for p in self.patches:
            p.start()
        self.wheel = _wheel()
        self.disc = forza2dsf.wheel_blur_section([self.wheel], {1, 5})

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def plan(self, has):
        with mock.patch.object(dm.Texturing, "_has", lambda _self, family: family in has):
            t = dm.Texturing(Path())
            t.plan([], {1}, wheels=([self.wheel, self.disc], {1, 5}), wheel_blur=True)
        return t

    def test_on_the_atlas(self):
        t = self.plan({fm.WHEEL, fm.WHEEL_BLUR})
        self.assertIn(fm.WHEEL_BLUR, t.families)
        sub = self.disc.subsections[0]
        self.assertEqual(t.material(self.disc, sub), dm.WHEEL_BLUR_MAT)
        self.assertEqual(t.wheel_blur_tint, (1.0, 1.0, 1.0))
        self.assertLessEqual(t.scale[fm.WHEEL_BLUR], dm.WHEEL_BLUR_TEXELS / 64)
        binding = dm.Binding(t, dm.Installed({dm.WHEEL_BLUR_MAT: b"B" * 8}, b"T" * 8, {}))
        self.assertEqual(forza2dsf.wheel_material(binding, self.disc, sub, forza2dsf.SHARED), b"B" * 8)
        uvs, key = t.triangle_uvs(self.disc, sub, 0, [self.disc.lod_vertices[i].uv0 for i in sub.triangles()[0]])
        self.assertEqual(key, (fm.WHEEL_BLUR, 0))
        rgba = t.render()
        x, y = (int(c * n) for c, n in zip(uvs[0], t.size))
        o = (y * t.size[0] + x) * 4
        # The disc is the converted rim spinning: the rim texels (200 x the rim's PaintScale) over
        # the spokes and nothing between them, so a ring is darker than the rim texel and not black.
        rim = round(200 * fm.WHEEL_PAINT_SCALE["rim"])
        red, green, blue, alpha = rgba[o : o + 4]
        self.assertTrue(0 < red < rim, (red, rim))
        self.assertEqual((green, blue, alpha), (round(red * dm.WHEEL_BLUR_GLOSS), 255, 255))

    def test_without_the_picture(self):
        t = self.plan({fm.WHEEL})
        self.assertNotIn(fm.WHEEL_BLUR, t.families)
        self.assertIsNone(t.wheel_blur_tint)
        sub = self.disc.subsections[0]
        binding = dm.Binding(t, dm.Installed({}, b"T" * 8, {}))
        self.assertEqual(forza2dsf.wheel_material(binding, self.disc, sub, forza2dsf.SHARED), forza2dsf.SPOKE_DISC)


class Material(unittest.TestCase):
    def test_copy_samples_the_atlas(self):
        """The disc's material: the shared SpokeDisc MACO with the atlas texture and its own UID."""

        def marp(name, value, kind):
            return _e("MARP", payload=name.encode().ljust(32, b"\0") + value.ljust(16, b"\0") + struct.pack("<I", kind))

        source = _e(
            "MACO",
            children=[
                _e("MAHE", payload=dm.SPOKE_DISC_MATERIALS[0] + bytes(8)),
                _e("MATX", payload=b"x.matxml\0"),
                _e("MARC", children=[marp("g_texDiffuseMap", dm.SPOKE_DISC_TEXTURE, 9), marp("SortMode", b"\1", 10)]),
            ],
        )
        drsp = _e("DRSP", children=[_e("TEXC", children=[]), _e("SBMC", children=[])])
        uid = dm.blur_disc_material(None, drsp, source, b"T" * 8, b"U" * 8)
        self.assertEqual(uid, b"U" * 8)
        self.assertEqual([e.tag for e in drsp.children], ["TEXC", "MACO", "SBMC"])
        info = dm.material_info(None, drsp.children[1])
        self.assertEqual((info["uid"], info["textures"]), (b"U" * 8, {b"T" * 8}))
        installed = dm._with_blur(None, drsp, dm.Installed({}, b"T" * 8, {}), (source, b"V" * 8))
        self.assertEqual(installed.materials[dm.WHEEL_BLUR_MAT], b"V" * 8)
        self.assertEqual(installed.layout[b"V" * 8], dm.WHEEL_BLUR_LAYOUT)


class Colour(unittest.TestCase):
    def test_set_wheel_blur_colour(self):
        def marp(name, values):
            return _e(
                "MARP", payload=name.encode().ljust(32, b"\0") + struct.pack("<4f", *values) + struct.pack("<I", 3)
            )

        blur = marp("g_vec4WheelBlurColour", (0.5, 0.5, 0.5, 1.0))
        spsr = _e(
            "SPSR",
            children=[
                _e("SPID", payload=bytes(4)),
                _e("SPSS", children=[_e("SPSP", children=[marp("g_vec3TintColour2", (1, 0, 0, 0))])]),
                _e("SPSS", children=[_e("SPSP", children=[blur])]),
            ],
        )
        full = _e("VEHC", children=[_e("NONR", children=[spsr])])
        self.assertTrue(paint.set_wheel_blur_colour(None, full, (1.0, 0.25, 0.0)))
        self.assertEqual(paint.marp_value(blur.payload), (1.0, 0.25, 0.0, 1.0))
        empty = _e("VEHC", children=[_e("NONR", children=[])])
        self.assertFalse(paint.set_wheel_blur_colour(None, empty, (1.0, 1.0, 1.0)))


if __name__ == "__main__":
    unittest.main()
