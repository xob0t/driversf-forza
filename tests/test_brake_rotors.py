"""Regression tests for the brake rotors in the wheel parts (research/wheels.md, "Brake
rotors"): forza2dsf.brake_rotor_section's placement at Forza's own size, its disc and hub
roles, the plain stand-in for heavy rotors, and the materials and swatches the rotor is
drawn with, on synthetic data (no game or Forza files).

    uv run python tests/test_brake_rotors.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dsfforza.convert import forza2dsf
from dsfforza.formats import carbin

IDENTITY_UV = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)


def _ring(radius: float, x: float, count: int):
    return [
        (x, radius * math.sin(2 * math.pi * k / count), radius * math.cos(2 * math.pi * k / count))
        for k in range(count)
    ]


def _annulus(verts, inner: float, outer: float, x: float, count: int, normal) -> list[int]:
    """Indices of a flat ring at x, wound counter-clockwise about `normal`."""
    a = len(verts)
    for p in _ring(inner, x, count) + _ring(outer, x, count):
        verts.append(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), normal))
    out = []
    for k in range(count):
        i0, i1, o0, o1 = a + k, a + (k + 1) % count, a + count + k, a + count + (k + 1) % count
        tris = [(i0, o0, o1), (i0, o1, i1)]
        for t in tris:
            p = [verts[i].position for i in t]
            u = [p[1][j] - p[0][j] for j in range(3)]
            v = [p[2][j] - p[0][j] for j in range(3)]
            cross_x = u[1] * v[2] - u[2] * v[1]
            out.extend(t if (cross_x > 0) == (normal[0] > 0) else (t[0], t[2], t[1]))
    return out


def _rotor(count: int = 16, material_disc: str = "rotor", material_hub: str = "hub"):
    """A Forza rotor carbin's section (hub frame, the hub face at -x): a friction ring at
    x +0.02, r 0.09..0.14, and a hub face at x -0.03, r 0.01..0.07."""
    verts: list[carbin.Vertex] = []
    disc = _annulus(verts, 0.09, 0.14, 0.02, count, (1.0, 0.0, 0.0))
    hub = _annulus(verts, 0.01, 0.07, -0.03, count, (-1.0, 0.0, 0.0))
    subs = [
        carbin.SubSection(material_disc, 0, 4, IDENTITY_UV, disc),
        carbin.SubSection(material_hub, 0, 4, IDENTITY_UV, hub),
    ]
    return [carbin.Section("rotorLF", (0.0, 0.0, 0.0), (-0.03, -0.14, -0.14), (0.02, 0.14, 0.14), [], verts, subs, 3)]


def _joined_rotor(material: str = "brake"):
    """The hub flares out to the disc's inner edge. The UV/normal split duplicates that edge."""
    rotor = _rotor(material_disc=material)
    verts = rotor[0].vertices_for(rotor[0].subsections[0])
    for i, p in enumerate(_ring(0.11, 0.02, 16)):
        verts[i].position = verts[48 + i].position = p
    return rotor


class Section(unittest.TestCase):
    def test_forza_size_whatever_the_fit(self):
        """The wheel part's fit scales the wheel model, not the rotor: through wheel_point the
        rotor comes out at its own size, turned like the wheel, about the tyre's centre."""
        fit = (1.25, 0.9, 0.01, 0.0, 0.0)
        section = forza2dsf.brake_rotor_section(_rotor(), 1, fit)
        pts = [forza2dsf.wheel_point(v.position, fit) for v in section.lod_vertices]
        radius = max(math.hypot(p[1], p[2]) for p in pts)
        self.assertAlmostEqual(radius, 0.14, places=6)
        xs = sorted({round(p[0], 6) for p in pts})
        self.assertEqual(xs, [round(-(0.02 - 0.01), 6), round(-(-0.03 - 0.01), 6)])  # the hub face outboard (+x)

    def test_roles_by_radius_not_name(self):
        """The friction ring is the disc whatever Forza called it (201 rotors are all `hub`)."""
        section = forza2dsf.brake_rotor_section(_rotor(material_disc="hub"), 1)
        subs = {sub.material: sub for sub in section.subsections}
        self.assertEqual(set(subs), {forza2dsf.ROTOR_DISC, forza2dsf.ROTOR_HUB})
        for role, (lo, hi) in ((forza2dsf.ROTOR_DISC, (0.09, 0.14)), (forza2dsf.ROTOR_HUB, (0.01, 0.07))):
            r = [math.hypot(*section.lod_vertices[i].position[1:]) for i in subs[role].indices]
            self.assertGreaterEqual(min(r), lo - 1e-6)
            self.assertLessEqual(max(r), hi + 1e-6)
        self.assertTrue(all(sub.lod == 1 for sub in section.subsections))
        self.assertFalse(section.plain)

    def test_joined_hub_keeps_its_outer_triangles(self):
        for material in ("brake", "rotor"):
            with self.subTest(material=material):
                rotor = _joined_rotor(material)
                section = forza2dsf.brake_rotor_section(rotor, 1)
                parts = {sub.material: sub for sub in section.subsections}
                for role, source in zip((forza2dsf.ROTOR_DISC, forza2dsf.ROTOR_HUB), rotor[0].subsections, strict=True):
                    self.assertEqual(
                        [section.lod_vertices[i].position for i in parts[role].indices],
                        [rotor[0].vertices_for(source)[i].position for i in source.indices],
                    )

    def test_back_cap_can_reach_the_axis_only_behind_the_hub(self):
        from dsfforza.convert.forza2dsf import wheels

        for x, expected in ((0.03, 0.11), (-0.01, None)):
            rotor = _joined_rotor()
            disc = rotor[0].subsections[0]
            verts = rotor[0].vertices_for(disc)
            disc.indices.extend([16, 17, len(verts)])
            verts.append(carbin.Vertex((x, 0, 0), (0, 0), (0, 0), (1, 0, 0)))
            joint = wheels._rotor_joint(*wheels._rotor_triangles(rotor))
            self.assertAlmostEqual(joint, expected)

    def test_partial_arc_and_overlapping_parts_keep_the_fallback(self):
        from dsfforza.convert.forza2dsf import wheels

        for overlap in (False, True):
            rotor = _joined_rotor()
            verts = rotor[0].vertices_for(rotor[0].subsections[0])
            if overlap:
                verts[32].position = (-0.03, 0, 0.13)
            else:
                for i in range(8):
                    verts[48 + i].position = (-0.01, *verts[i].position[1:])
            self.assertIsNone(wheels._rotor_joint(*wheels._rotor_triangles(rotor)))

    def test_plain_hat_meets_the_disc_at_the_source_joint(self):
        from dsfforza.convert.forza2dsf import wheels

        section = forza2dsf.brake_rotor_section(_joined_rotor(), 1, plain=True)
        self.assertTrue(section.plain)
        parts = {sub.material: {section.lod_vertices[i].position for i in sub.indices} for sub in section.subsections}
        hub, disc = parts[forza2dsf.ROTOR_HUB], parts[forza2dsf.ROTOR_DISC]
        self.assertAlmostEqual(max(math.hypot(y, z) for _, y, z in hub), 0.11)
        self.assertAlmostEqual(min(math.hypot(y, z) for _, y, z in disc), 0.11)
        self.assertGreaterEqual(len(hub & disc), wheels.PLAIN_ROTOR_SEGMENTS)

    def test_heavy_rotor_kept_by_default_and_simplified_when_plain(self):
        rotor = _rotor(count=600)  # 2,400 triangles: kept unless an entry hits DSF limits
        full = forza2dsf.brake_rotor_section(rotor, 1)
        self.assertFalse(full.plain)
        self.assertEqual(sum(len(sub.triangles()) for sub in full.subsections), 2400)

        section = forza2dsf.brake_rotor_section(rotor, 1, plain=True)
        self.assertTrue(section.plain)
        tris = sum(len(sub.triangles()) for sub in section.subsections)
        self.assertLessEqual(tris, forza2dsf.PLAIN_ROTOR_MAX_TRIANGLES)
        pts = [v.position for v in section.lod_vertices]
        self.assertAlmostEqual(max(math.hypot(p[1], p[2]) for p in pts), 0.14, places=3)
        self.assertAlmostEqual(min(p[0] for p in pts), -0.03, places=6)
        self.assertAlmostEqual(max(p[0] for p in pts), 0.02, places=6)
        # hat and disc meet cleanly at r0 even without a closed mesh joint (no 0.85 * r0 gap)
        parts = {sub.material: {section.lod_vertices[i].position for i in sub.indices} for sub in section.subsections}
        hub_r = max(math.hypot(y, z) for _, y, z in parts[forza2dsf.ROTOR_HUB])
        disc_r = min(math.hypot(y, z) for _, y, z in parts[forza2dsf.ROTOR_DISC])
        self.assertAlmostEqual(hub_r, disc_r, places=6)
        # wound like the carbin: every triangle counter-clockwise about its normal (_rotor's)
        for sub in section.subsections:
            pool = section.vertices_for(sub)
            for t in sub.triangles():
                self.assertTrue(forza2dsf._winding([([pool[i].position for i in t], [pool[i].normal for i in t])]))

    def test_nothing_drawn(self):
        empty = [carbin.Section("rotorLF", (0.0,) * 3, (0.0,) * 3, (0.0,) * 3, [], [], [], 3)]
        self.assertIsNone(forza2dsf.brake_rotor_section(empty, 1))

    def test_shadows_left_out(self):
        rotor = _rotor()
        rotor[0].subsections.append(carbin.SubSection("shadow", 0, 4, IDENTITY_UV, rotor[0].subsections[0].indices))
        section = forza2dsf.brake_rotor_section(rotor, 1)
        self.assertEqual(sum(len(sub.triangles()) for sub in section.subsections), 4 * 16)


class Materials(unittest.TestCase):
    def setUp(self):
        self.section = forza2dsf.brake_rotor_section(_rotor(), 1)

    def test_tyre_material_and_swatches(self):
        textures = mock.Mock()  # never consulted for the rotor
        for sub in self.section.subsections:
            self.assertTrue(forza2dsf.is_rotor(sub))
            self.assertEqual(forza2dsf.wheel_material(textures, self.section, sub, {}), forza2dsf.TYRE)
            self.assertIn(forza2dsf.wheel_role(sub.material), forza2dsf.WHEEL_UV)
        textures.texturing.material.assert_not_called()

    def test_drawn_on_the_tyre_material(self):
        builder = forza2dsf.Builder(bytes(4))
        subs = forza2dsf.add_geometry(builder, [self.section], 1, forza2dsf.Placement(0.0, 0.0), wheel=True)
        self.assertEqual({s.material for s in subs}, {forza2dsf.TYRE})
        self.assertEqual(sum(s.index_count for s in subs) // 3, 4 * 16)


class Loading(unittest.TestCase):
    def test_no_rotor_files(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(forza2dsf.load_rotors(Path(folder)), {})

    def test_unreadable_rotor_left_out(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / forza2dsf.ROTOR_CARBINS["front"]).write_bytes(b"not a carbin")
            self.assertEqual(forza2dsf.load_rotors(Path(folder)), {})


class BlurRamp(unittest.TestCase):
    """The wheel blur ramp's rotor (dsf_materials.Texturing._front_rotor) is the one the build
    draws: brake_rotor_section with the wheel part's fit, in the unscaled wheel model's frame
    (#596)."""

    @staticmethod
    def _ramp_rotor(rotors: dict, rotor_fits: dict | None):
        from dsfforza.convert import dsf_materials as dm

        t = dm.Texturing(Path(), rotor_fits=rotor_fits or {})  # as prepare(rotor_fits=...) makes it
        with mock.patch("dsfforza.convert.forza2dsf.car.load_rotors", return_value=rotors):
            return t._front_rotor(1)

    def test_front_rotor_takes_the_front_fit(self):
        front = (1.0, 0.865, 0.0, 0.0, 0.0)  # FER_F151_11's front part: radial fit 0.865
        rear = (1.1, 1.2, 0.0, 0.0, 0.0)
        section = self._ramp_rotor({"front": _rotor(), "rear": _rotor()}, {"front": front, "rear": rear})
        built = forza2dsf.brake_rotor_section(_rotor(), 1, front)
        self.assertEqual([v.position for v in section.lod_vertices], [v.position for v in built.lod_vertices])
        # Against the unscaled rim the rotor is 1 / 0.865 of its own 0.14 m, so that the wheel
        # model scaled by 0.865 draws it at 0.14 m.
        outer = max(math.hypot(v.position[1], v.position[2]) for v in section.lod_vertices)
        self.assertAlmostEqual(outer, 0.14 / 0.865, places=6)

    def test_rear_rotor_takes_the_rear_fit(self):
        rear = (1.0, 1.2, 0.0, 0.0, 0.0)
        section = self._ramp_rotor({"rear": _rotor()}, {"front": (1.0, 0.9), "rear": rear})
        outer = max(math.hypot(v.position[1], v.position[2]) for v in section.lod_vertices)
        self.assertAlmostEqual(outer, 0.14 / 1.2, places=6)

    def test_without_fits_the_wheel_model_size(self):
        section = self._ramp_rotor({"front": _rotor()}, None)
        outer = max(math.hypot(v.position[1], v.position[2]) for v in section.lod_vertices)
        self.assertAlmostEqual(outer, 0.14, places=6)
        self.assertIsNone(self._ramp_rotor({}, {"front": (1.0, 0.9)}))

    def test_front_rotor_follows_brake_rotor_mode(self):
        from dsfforza.convert import dsf_materials as dm

        heavy = {"front": _rotor(count=200)}  # 800 tris > PLAIN_ROTOR_MAX_TRIANGLES
        with mock.patch("dsfforza.convert.forza2dsf.car.load_rotors", return_value=heavy):
            full = dm.Texturing(Path(), brake_rotors=True)._front_rotor(1)
            plain = dm.Texturing(Path(), brake_rotors="plain")._front_rotor(1)
            off = dm.Texturing(Path(), brake_rotors=False)._front_rotor(1)
        self.assertFalse(full.plain)
        self.assertTrue(plain.plain)
        self.assertIsNone(off)

    def test_prepare_cache_key_separates_brake_rotor_modes(self):
        from dsfforza.convert import dsf_materials as dm

        class _DummyTex:
            def __init__(self, mode):
                self.mode = mode
                self.families = {}
                self.gloss_materials = []
                self.gloss_report = {}

            def plan(self, *_args, **_kwargs):
                pass

            def dds(self, **_kwargs):
                return b""

            def summary(self):
                return ""

        cache: dict = {}
        installed = mock.Mock(texture=b"\x00" * 8)
        with (
            mock.patch.object(dm.pipeline, "child", return_value=None),
            mock.patch.object(dm.pipeline, "host_texture", return_value=None),
            mock.patch.object(dm.pipeline, "install_full", return_value=installed),
            mock.patch.object(dm.pipeline, "Texturing", side_effect=lambda *_a, **kw: _DummyTex(kw["brake_rotors"])),
        ):
            full, _ = dm.prepare(
                None, None, None, Path(), [], {1}, log=lambda _s: None, brake_rotors=True, retry_cache=cache
            )
            plain, _ = dm.prepare(
                None, None, None, Path(), [], {1}, log=lambda _s: None, brake_rotors="plain", retry_cache=cache
            )
            full_again, _ = dm.prepare(
                None, None, None, Path(), [], {1}, log=lambda _s: None, brake_rotors=True, retry_cache=cache
            )
        self.assertIsNot(full.texturing, plain.texturing)
        self.assertIs(full.texturing, full_again.texturing)
        self.assertEqual(full.texturing.mode, True)
        self.assertEqual(plain.texturing.mode, "plain")


class TextureDerivedSwatches(unittest.TestCase):
    """Swatches and radial splits derived from Forza's nodamage_LOD0.xds and `rotor` shader (#524)."""

    @staticmethod
    def _textured_rotor(version: int = 3, *, single_material: bool = False):
        """A rotor with UV0s inside [0.05..0.15]: outer disc in left half (u=0.06), inner hub in
        right half (u=0.14) of a synthetic 64x64 nodamage_LOD0 image (split at x=6, u=0.09375)."""
        verts: list[carbin.Vertex] = []
        disc = _annulus(verts, 0.09, 0.14, 0.02, 16, (1.0, 0.0, 0.0))
        for v in verts:
            v.uv0 = (0.06, 0.07)
        hub_start = len(verts)
        hub = _annulus(verts, 0.01, 0.07, -0.03, 16, (-1.0, 0.0, 0.0))
        for v in verts[hub_start:]:
            v.uv0 = (0.14, 0.07)
        if single_material:
            # Weld both 3D position and UV0 along the shared boundary (u=0.095 so disc tri samples
            # stay < 0.09375 in the left half and hub tri samples stay >= 0.09375 in the right half)
            # so `_uv_charts` returns 1 single chart and exercises the radial luminance split.
            for i in range(16):
                verts[i].uv0 = (0.095, 0.07)
                verts[hub_start + 16 + i].position = verts[i].position
                verts[hub_start + 16 + i].uv0 = verts[i].uv0
            subs = [carbin.SubSection("rotor", 0, 4, IDENTITY_UV, disc + hub)]
        else:
            subs = [
                carbin.SubSection("rotor", 0, 4, IDENTITY_UV, disc),
                carbin.SubSection("hub", 0, 4, IDENTITY_UV, hub),
            ]
        return [
            carbin.Section("rotorLF", (0.0,) * 3, (-0.03, -0.14, -0.14), (0.02, 0.14, 0.14), [], verts, subs, version)
        ]

    @staticmethod
    def _mock_atlas(left_rgb: int, right_rgb: int) -> tuple[int, int, bytes]:
        import numpy as np

        img = np.zeros((64, 64, 4), dtype=np.uint8)
        img[:, :6, :3] = left_rgb  # u < 0.09375 -> left_rgb (u=0.07 hits x=4)
        img[:, 6:, :3] = right_rgb  # u >= 0.09375 -> right_rgb (u=0.13 hits x=8)
        img[:, :, 3] = 255
        return 64, 64, img.tobytes()

    def test_paint_scale_fh1_vs_fm4_and_swatches_in_tyre_table(self):
        from dsfforza.convert import dsf_materials as dm

        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "nodamage_LOD0.xds").write_bytes(b"placeholder")
            with mock.patch("dsfforza.convert.forza_materials._decoded", return_value=self._mock_atlas(130, 30)):
                fh1 = forza2dsf.brake_rotor_section(self._textured_rotor(version=3), 1, car_dir=d)
                fm4 = forza2dsf.brake_rotor_section(self._textured_rotor(version=2), 1, car_dir=d)
        fh1_reds = sorted(dm.TYRE_SWATCH_RED[sub.material] for sub in fh1.subsections)
        fm4_reds = sorted(dm.TYRE_SWATCH_RED[sub.material] for sub in fm4.subsections)
        # FM4 PaintScale 1.0 draws brighter than FH1 PaintScale 0.6 for identical nodamage_LOD0 texels
        self.assertGreater(fm4_reds[-1], fh1_reds[-1])
        self.assertGreater(fh1_reds[-1], fh1_reds[0])
        for sec in (fh1, fm4):
            for sub in sec.subsections:
                self.assertTrue(forza2dsf.is_rotor(sub))
                self.assertIn(sub.material, forza2dsf.WHEEL_UV)
                self.assertIn(sub.material, dm.TYRE_SWATCH_RED)
                self.assertIn(sub.material, dm.TYRE_SWATCH_GREEN)

    def test_welded_single_subsection_splits_by_radial_luminance_and_uniform_drum_stays_uniform(self):
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert.forza2dsf import wheels

        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "nodamage_LOD0.xds").write_bytes(b"placeholder")
            rotor = self._textured_rotor(version=2, single_material=True)
            tris, _, uvs = wheels._rotor_triangles_and_uvs(rotor)
            self.assertEqual(len(wheels._uv_charts([ps for ps, _ in tris], uvs)), 1)
            with mock.patch("dsfforza.convert.forza_materials._decoded", return_value=self._mock_atlas(140, 20)):
                split_sec = forza2dsf.brake_rotor_section(rotor, 1, car_dir=d)
                plain_disc = forza2dsf.brake_rotor_section(rotor, 1, car_dir=d, plain=True)
            with mock.patch("dsfforza.convert.forza_materials._decoded", return_value=self._mock_atlas(25, 25)):
                drum_sec = forza2dsf.brake_rotor_section(rotor, 1, car_dir=d)
                plain_drum = forza2dsf.brake_rotor_section(rotor, 1, car_dir=d, plain=True)
        self.assertEqual(len(split_sec.subsections), 2)
        self.assertEqual(len(plain_disc.subsections), 2)
        self.assertEqual(len(drum_sec.subsections), 1)
        self.assertEqual(len(plain_drum.subsections), 1)
        # Under Xenos PWL gamma, byte 25 -> 25/1023 = 0.02444 linear -> DSF sRGB R 43 (lin 0.02416)
        self.assertEqual(dm.TYRE_SWATCH_RED[drum_sec.subsections[0].material], 43)

    def test_unmapped_full_atlas_uv_falls_back_to_default_swatches(self):
        rotor = _rotor()
        verts = rotor[0].vertices_for(rotor[0].subsections[0])
        # Give the first triangle UV area 0.5 (like the 12 FH1 traffic placeholder boxes)
        t0 = rotor[0].subsections[0].triangles()[0]
        verts[t0[0]].uv0, verts[t0[1]].uv0, verts[t0[2]].uv0 = (0.0, 0.0), (1.0, 0.0), (0.0, 1.0)
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "nodamage_LOD0.xds").write_bytes(b"placeholder")
            with mock.patch("dsfforza.convert.forza_materials._decoded") as dec:
                sec = forza2dsf.brake_rotor_section(rotor, 1, car_dir=d)
        dec.assert_not_called()
        self.assertEqual({sub.material for sub in sec.subsections}, {forza2dsf.ROTOR_DISC, forza2dsf.ROTOR_HUB})

    def test_non_welded_two_piece_rotor_keeps_stepped_hat_even_when_same_swatch(self):
        """A floating two-piece rotor (hub strictly inside disc, no shared vertices, e.g.
        HOL_HSVGTS_11) keeps its exact hub radius and axial step in plain_rotor even when hub
        and disc map to the same GLOBAL_Tyre swatch; a hub reaching the outer rim is rejected."""
        from dsfforza.convert.forza2dsf import wheels

        rotor = self._textured_rotor(version=2, single_material=False)
        self.assertIsNone(wheels._rotor_joint(*wheels._rotor_triangles(rotor)))
        self.assertAlmostEqual(wheels._rotor_hub_boundary(*wheels._rotor_triangles(rotor)), 0.07, places=6)
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "nodamage_LOD0.xds").write_bytes(b"placeholder")
            with mock.patch("dsfforza.convert.forza_materials._decoded", return_value=self._mock_atlas(100, 100)):
                plain = forza2dsf.brake_rotor_section(rotor, 1, car_dir=d, plain=True)
        # Outer ring (r > 0.07) stays at disc's x=+0.02; inner hat steps out to x=-0.03
        outer_x = {round(v.position[0], 6) for v in plain.lod_vertices if math.hypot(*v.position[1:]) > 0.075}
        inner_x = {round(v.position[0], 6) for v in plain.lod_vertices if math.hypot(*v.position[1:]) <= 0.075}
        self.assertEqual(outer_x, {0.02})
        self.assertEqual(min(inner_x), -0.03)
        # Reject if hub reaches the outer disc radius within one int16 quantisation step (LOT_Elise111S_05)
        bad_rotor = self._textured_rotor(version=2, single_material=False)
        q_rad = wheels._rotor_radial_quantisation(bad_rotor)
        verts = bad_rotor[0].vertices_for(bad_rotor[0].subsections[1])
        verts[-1].position = (-0.03, 0.14 - 0.5 * q_rad, 0.0)
        self.assertIsNone(wheels._rotor_hub_boundary(*wheels._rotor_triangles(bad_rotor), q_rad))

    def test_pwl_gamma_decode_matches_xenos_segments(self):
        import numpy as np

        from dsfforza.convert.forza2dsf import wheels

        # Reference xenia PWLGammaToLinear values at segment boundaries
        vals = wheels._pwl_gamma_to_linear(np.array([0, 63, 64, 95, 96, 128, 191, 192, 255], dtype=np.uint8))
        expected = [0.0, 63 / 1023, 64 / 1023, 126 / 1023, 128 / 1023, 257 / 1023, 509 / 1023, 516 / 1023, 1.0]
        np.testing.assert_allclose(vals, expected, atol=1e-12)

    def test_unclamped_paint_scale_linearised_specular_and_race_technique_for_hub(self):
        """<rotor> PaintScale > 4.0 (e.g. TOY_Aygo_11 = 5.0) is unclamped; SpecularColor is
        CPU-linearised per channel; race `hub` uses `rotor` gloss rather than showroom `hub`."""
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert.forza2dsf import wheels

        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "nodamage_LOD0.xds").write_bytes(b"placeholder")
            # PaintScale 5.0 vs 4.0 on dim texel (PWL(50)=50/1023=0.04888; *4=0.1955 -> R131, *5=0.2444 -> R131;
            # pick texel 68 -> PWL(68)=72/1023=0.07038: *4=0.2815 -> R131, *5=0.3519 -> R161!)
            (d / "ShaderSettings.xml").write_text(
                '<root><rotor><PaintScale value="5.0"/><SpecularColor r="0.8" g="0.8" b="0.8"/></rotor></root>',
                encoding="utf-8",
            )
            ps, sa, sp, scol = wheels._rotor_shader_params(d, is_fm4=True)
            self.assertEqual(ps, 5.0)
            self.assertEqual(sa, 0.9)
            self.assertEqual(sp, 10.0)
            self.assertAlmostEqual(scol, wheels._srgb_scalar_to_linear(0.8), places=6)
            with mock.patch("dsfforza.convert.forza_materials._decoded", return_value=self._mock_atlas(68, 20)):
                sec5 = forza2dsf.brake_rotor_section(self._textured_rotor(version=2), 1, car_dir=d)
            # 68 * 5.0 -> lin 0.3519 -> R161 (would be R131 if clamped at 4.0)
            self.assertIn(161, {dm.TYRE_SWATCH_RED[sub.material] for sub in sec5.subsections})
            # At R=29 (lin=0.01229 -> PWL(13)=13/1023=0.01271 at PaintScale=1.0), race `hub` gets
            # `rotor` specular target (~0.28) and picks G=10 over G=1/2/4/5 (no showroom `hub` gloss).
            (d / "ShaderSettings.xml").write_text("<root><rotor/></root>", encoding="utf-8")
            with mock.patch("dsfforza.convert.forza_materials._decoded", return_value=self._mock_atlas(13, 13)):
                sec_hub = forza2dsf.brake_rotor_section(self._textured_rotor(version=2), 1, car_dir=d)
            self.assertEqual({dm.TYRE_SWATCH_GREEN[sub.material] for sub in sec_hub.subsections}, {10})

    def test_fm4_vs_fh1_untextured_fallback_swatches(self):
        from dsfforza.convert import dsf_materials as dm

        fh1 = forza2dsf.brake_rotor_section(_rotor(), 1)  # version 3 = FH1
        fm4_rot = _rotor()
        fm4_rot[0].version = 2
        fm4 = forza2dsf.brake_rotor_section(fm4_rot, 1)
        self.assertEqual({sub.material for sub in fh1.subsections}, {forza2dsf.ROTOR_DISC, forza2dsf.ROTOR_HUB})
        self.assertEqual({dm.TYRE_SWATCH_RED[sub.material] for sub in fh1.subsections}, {128, 21})
        self.assertEqual({dm.TYRE_SWATCH_RED[sub.material] for sub in fm4.subsections}, {161, 28})

    def test_recessed_hat_plain_rotor_has_no_overlapping_walls(self):
        """A recessed hat (hx inside rx, e.g. SAL_S5SRaptor_10) must not emit an outward-facing
        cylinder wall at r0 overlapping the disc's inward-facing inner bore wall."""
        from dsfforza.convert.forza2dsf import wheels

        verts: list[carbin.Vertex] = []
        disc_f = _annulus(verts, 0.12, 0.19, -0.016, 16, (-1.0, 0.0, 0.0))
        disc_b = _annulus(verts, 0.12, 0.19, 0.016, 16, (1.0, 0.0, 0.0))
        hub_f = _annulus(verts, 0.01, 0.10, -0.010, 16, (-1.0, 0.0, 0.0))
        hub_b = _annulus(verts, 0.01, 0.10, -0.008, 16, (1.0, 0.0, 0.0))
        subs = [
            carbin.SubSection("brake", 0, 4, IDENTITY_UV, disc_f + disc_b),
            carbin.SubSection("hub", 0, 4, IDENTITY_UV, hub_f + hub_b),
        ]
        rotor = [carbin.Section("rotorLF", (0.0,) * 3, (-0.016, -0.19, -0.19), (0.016, 0.19, 0.19), [], verts, subs, 2)]
        plain = forza2dsf.brake_rotor_section(rotor, 1, plain=True)
        self.assertTrue(plain.plain)
        self.assertLessEqual(sum(len(s.triangles()) for s in plain.subsections), wheels.PLAIN_ROTOR_MAX_TRIANGLES)
        # Check every triangle with all vertices near r = 0.10 and radial normal (|nx| < 0.5):
        # every such wall triangle must face INWARD (dot(pos_yz, n_yz) < 0), never outward!
        for sub in plain.subsections:
            pool = plain.vertices_for(sub)
            for a, b, c in sub.triangles():
                ps = [pool[i].position for i in (a, b, c)]
                ns = [pool[i].normal for i in (a, b, c)]
                if abs(ns[0][0]) < 0.5 and all(abs(math.hypot(p[1], p[2]) - 0.10) < 1e-4 for p in ps):
                    # In hub frame, wheel_point flips x; y/z stay aligned so p.y*n.y + p.z*n.z < 0 is inward
                    cx = sum(p[1] for p in ps) / 3.0
                    cz = sum(p[2] for p in ps) / 3.0
                    self.assertLess(cx * ns[0][1] + cz * ns[0][2], 0.0)

    def test_two_sided_protruding_hat_preserves_both_sides_without_overlap(self):
        """A hat protruding past both disc faces (e.g. AST_Rapide_10, BMW_M5_12) emits outboard
        and inboard cylinder walls strictly outside [rx[0], rx[1]] with zero bore overlap."""
        from dsfforza.convert.forza2dsf import wheels

        verts: list[carbin.Vertex] = []
        disc_f = _annulus(verts, 0.11, 0.19, -0.015, 16, (-1.0, 0.0, 0.0))
        disc_b = _annulus(verts, 0.11, 0.19, 0.015, 16, (1.0, 0.0, 0.0))
        hub_f = _annulus(verts, 0.01, 0.10, -0.045, 16, (-1.0, 0.0, 0.0))
        hub_b = _annulus(verts, 0.01, 0.10, 0.025, 16, (1.0, 0.0, 0.0))
        subs = [
            carbin.SubSection("brake", 0, 4, IDENTITY_UV, disc_f + disc_b),
            carbin.SubSection("hub", 0, 4, IDENTITY_UV, hub_f + hub_b),
        ]
        rotor = [carbin.Section("rotorLF", (0.0,) * 3, (-0.045, -0.19, -0.19), (0.025, 0.19, 0.19), [], verts, subs, 2)]
        plain = forza2dsf.brake_rotor_section(rotor, 1, plain=True)
        self.assertEqual(sum(len(s.triangles()) for s in plain.subsections), wheels.PLAIN_ROTOR_MAX_TRIANGLES)
        xs = [round(v.position[0], 6) for v in plain.lod_vertices]
        self.assertEqual(min(xs), -0.045)
        self.assertEqual(max(xs), 0.025)
        # Every radial wall triangle inside the disc bore (-0.015..+0.015) must face inward;
        # every radial wall triangle outside (-0.045..-0.015 or +0.015..+0.025) must face outward.
        for sub in plain.subsections:
            pool = plain.vertices_for(sub)
            for a, b, c in sub.triangles():
                ps = [pool[i].position for i in (a, b, c)]
                ns = [pool[i].normal for i in (a, b, c)]
                if abs(ns[0][0]) < 0.5 and all(abs(math.hypot(p[1], p[2]) - 0.10) < 1e-4 for p in ps):
                    x_mid = sum(p[0] for p in ps) / 3.0
                    dot = (sum(p[1] for p in ps) / 3.0) * ns[0][1] + (sum(p[2] for p in ps) / 3.0) * ns[0][2]
                    if -0.015 < x_mid < 0.015:
                        self.assertLess(dot, 0.0)
                    else:
                        self.assertGreater(dot, 0.0)

    def test_inboard_only_and_outboard_only_thick_hats_emit_both_caps(self):
        """A hat protruding inboard only (e.g. VIP_91_Viper_13, VIP_93_Viper_13) must still emit
        its outboard centre cap (-x), and a thick outboard-only hat must emit both caps (#1053)."""
        from dsfforza.convert.forza2dsf import wheels

        cases = [
            # Inboard-only protruding hat: flush outboard at -0.026, protrudes inboard to +0.030.
            ((-0.026, 0.026), (-0.026, 0.030)),
            # Outboard-only thick protruding hat: protrudes outboard to -0.040, recessed inboard at +0.010.
            ((-0.015, 0.015), (-0.040, 0.010)),
        ]
        for (rx0, rx1), (hx0, hx1) in cases:
            with self.subTest(rx=(rx0, rx1), hx=(hx0, hx1)):
                verts: list[carbin.Vertex] = []
                disc_f = _annulus(verts, 0.11, 0.19, rx0, 16, (-1.0, 0.0, 0.0))
                disc_b = _annulus(verts, 0.11, 0.19, rx1, 16, (1.0, 0.0, 0.0))
                hub_f = _annulus(verts, 0.01, 0.10, hx0, 16, (-1.0, 0.0, 0.0))
                hub_b = _annulus(verts, 0.01, 0.10, hx1, 16, (1.0, 0.0, 0.0))
                subs = [
                    carbin.SubSection("brake", 0, 4, IDENTITY_UV, disc_f + disc_b),
                    carbin.SubSection("hub", 0, 4, IDENTITY_UV, hub_f + hub_b),
                ]
                rotor = [
                    carbin.Section(
                        "rotorLF",
                        (0.0,) * 3,
                        (min(rx0, hx0), -0.19, -0.19),
                        (max(rx1, hx1), 0.19, 0.19),
                        [],
                        verts,
                        subs,
                        2,
                    )
                ]
                plain = forza2dsf.brake_rotor_section(rotor, 1, plain=True)
                self.assertLessEqual(
                    sum(len(s.triangles()) for s in plain.subsections), wheels.PLAIN_ROTOR_MAX_TRIANGLES
                )
                out_caps = in_caps = 0
                for sub in plain.subsections:
                    pool = plain.vertices_for(sub)
                    for a, b, c in sub.triangles():
                        ps = [pool[i].position for i in (a, b, c)]
                        ns = [pool[i].normal for i in (a, b, c)]
                        self.assertTrue(forza2dsf._winding([(ps, ns)]))
                        # Centre-cap fan triangles touch the spin axis (r == 0).
                        if any(math.hypot(p[1], p[2]) < 1e-6 for p in ps):
                            if ns[0][0] < -0.5:
                                self.assertAlmostEqual(ps[0][0], hx0, places=6)
                                out_caps += 1
                            elif ns[0][0] > 0.5:
                                self.assertAlmostEqual(ps[0][0], hx1, places=6)
                                in_caps += 1
                self.assertEqual(out_caps, wheels.PLAIN_ROTOR_SEGMENTS)
                self.assertEqual(in_caps, wheels.PLAIN_ROTOR_SEGMENTS)

    def test_radial_quantisation_uses_encoded_pool_position_step(self):
        """_rotor_radial_quantisation uses the decoded _VertexPool.position_step (reflecting
        carbin per-vertex scale & pool extrema) when present, overriding target_max - target_min."""
        from dsfforza.convert.forza2dsf import wheels

        rotor = self._textured_rotor(version=2, single_material=False)
        pool = carbin._VertexPool(rotor[0].lod_vertices, position_step=(4e-6, 4.6884e-6, 4.6884e-6))
        rotor[0].lod_vertices = pool
        self.assertAlmostEqual(wheels._rotor_radial_quantisation(rotor), math.hypot(4.6884e-6, 4.6884e-6), places=12)

    def test_traffic_8tri_placeholder_pyramid_is_omitted(self):
        """Turn 10's 8-triangle exporter placeholder pyramid spanning [0, 1]^2 UV space (12 FH1
        traffic cars) returns None in both textured and untextured builds."""
        verts = [
            carbin.Vertex((0.1, -0.1, 0.1), (1.0, 1.0), (0.0, 0.0), (0.0, 0.447, 0.894)),
            carbin.Vertex((0.0, 0.1, 0.0), (0.5, 0.0), (0.0, 0.0), (0.0, 0.447, 0.894)),
            carbin.Vertex((-0.1, -0.1, 0.1), (0.0, 1.0), (0.0, 0.0), (0.0, 0.447, 0.894)),
            carbin.Vertex((0.1, -0.1, -0.1), (1.0, 1.0), (0.0, 0.0), (0.894, 0.447, 0.0)),
            carbin.Vertex((-0.1, -0.1, -0.1), (0.0, 1.0), (0.0, 0.0), (0.0, 0.447, -0.894)),
            carbin.Vertex((0.0, -0.1, 0.0), (0.5, 0.5), (0.0, 0.0), (0.0, -1.0, 0.0)),
            carbin.Vertex((0.1, -0.1, 0.1), (1.0, 0.0), (0.0, 0.0), (0.0, -1.0, 0.0)),
            carbin.Vertex((-0.1, -0.1, 0.1), (0.0, 0.0), (0.0, 0.0), (0.0, -1.0, 0.0)),
            carbin.Vertex((-0.1, -0.1, -0.1), (0.0, 1.0), (0.0, 0.0), (0.0, -1.0, 0.0)),
            carbin.Vertex((0.1, -0.1, -0.1), (1.0, 1.0), (0.0, 0.0), (0.0, -1.0, 0.0)),
        ]
        # 4 pyramid side faces + 4 base faces (8 tris total, UV area 0.5 per side tri)
        idx = [0, 1, 2, 3, 1, 0, 4, 1, 3, 2, 1, 4, 6, 7, 5, 5, 7, 8, 5, 8, 9, 5, 9, 6]
        subs = [carbin.SubSection("rotorLF_LOD0", 0, 4, IDENTITY_UV, idx)]
        pyramid = [carbin.Section("rotorLF", (0.0,) * 3, (-0.1,) * 3, (0.1,) * 3, [], verts, subs, 3)]
        self.assertIsNone(forza2dsf.brake_rotor_section(pyramid, 1))
        self.assertIsNone(forza2dsf.brake_rotor_section(pyramid, 1, plain=True))
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "nodamage_LOD0.xds").write_bytes(b"placeholder")
            with mock.patch("dsfforza.convert.forza_materials._decoded") as dec:
                self.assertIsNone(forza2dsf.brake_rotor_section(pyramid, 1, car_dir=d))
            dec.assert_not_called()

    def test_untextured_drum_and_rotor0_ratio_fallback(self):
        """Untextured `drum` stays uniform hub swatch; untextured single-material non-drum uses
        Shared.zip/rotor0.xds steel hub-to-ring ratio (~0.656 FH1 / ~0.654 FM4, not 0.6)."""
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert.forza2dsf import wheels

        drum = _rotor(material_disc="drum", material_hub="drum")
        drum_sec = forza2dsf.brake_rotor_section(drum, 1)
        drum_plain = forza2dsf.brake_rotor_section(drum, 1, plain=True)
        self.assertEqual({sub.material for sub in drum_sec.subsections}, {forza2dsf.ROTOR_HUB})
        self.assertEqual({sub.material for sub in drum_plain.subsections}, {forza2dsf.ROTOR_HUB})
        drum[0].version = 2
        fm4_drum = forza2dsf.brake_rotor_section(drum, 1)
        self.assertEqual({dm.TYRE_SWATCH_RED[sub.material] for sub in fm4_drum.subsections}, {28})

        # Single-material non-drum with an intermediate ring at r = 0.62 * R (between 0.60 and 0.654)
        verts: list[carbin.Vertex] = []
        outer_ring = _annulus(verts, 0.14, 0.20, 0.01, 16, (-1.0, 0.0, 0.0))  # centroid r ~ 0.17 = 0.85 R
        mid_ring = _annulus(verts, 0.12, 0.128, -0.02, 16, (-1.0, 0.0, 0.0))  # centroid r ~ 0.124 = 0.62 R
        subs = [carbin.SubSection("rotor", 0, 4, IDENTITY_UV, outer_ring + mid_ring)]
        sec_in = [carbin.Section("rotorLF", (0.0,) * 3, (-0.02, -0.20, -0.20), (0.01, 0.20, 0.20), [], verts, subs, 3)]
        built = forza2dsf.brake_rotor_section(sec_in, 1)
        parts = {sub.material: sub for sub in built.subsections}
        self.assertEqual(set(parts), {forza2dsf.ROTOR_DISC, forza2dsf.ROTOR_HUB})
        hub_rs = [math.hypot(*built.lod_vertices[i].position[1:]) for i in parts[forza2dsf.ROTOR_HUB].indices]
        self.assertGreater(max(hub_rs), 0.60 * 0.20)
        self.assertLess(max(hub_rs), wheels._ROTOR0_HUB_RATIO_FH1 * 0.20)

    def test_radial_split_uses_disc_plane_projected_area_ignoring_outer_rim_wall(self):
        """A cylindrical outer rim wall at r = R has zero projected disc-plane area (Area_yz = 0)
        and must not hijack `_radial_two_level_split` away from the hub-to-ring boundary."""
        import numpy as np

        verts: list[carbin.Vertex] = []
        # Flat hub (r 0.01..0.10, dark u=0.14) + flat friction ring (r 0.10..0.16, mid u=0.06)
        # + tall cylindrical rim wall at r = 0.16 (x=-0.08..+0.08, super bright u=0.01)
        n = 16
        hub_idx = _annulus(verts, 0.01, 0.10, -0.02, n, (-1.0, 0.0, 0.0))
        for v in verts:
            v.uv0 = (0.14, 0.07)
        ring_start = len(verts)
        ring_idx = _annulus(verts, 0.10, 0.16, 0.0, n, (-1.0, 0.0, 0.0))
        for v in verts[ring_start:]:
            v.uv0 = (0.06, 0.07)
        # Weld hub outer edge to ring inner edge so all triangles form 1 single UV chart
        for i in range(n):
            verts[n + i].position = verts[ring_start + i].position
            verts[n + i].uv0 = verts[ring_start + i].uv0 = (0.095, 0.07)
        wall_start = len(verts)
        for p in _ring(0.16, -0.08, n) + _ring(0.16, 0.08, n):
            verts.append(carbin.Vertex(p, (0.01, 0.07), (0.0, 0.0), (0.0, p[1] / 0.16, p[2] / 0.16)))
        wall_idx = []
        for k in range(n):
            a, b = wall_start + k, wall_start + (k + 1) % n
            c, d = wall_start + n + k, wall_start + n + (k + 1) % n
            wall_idx.extend([a, c, d, a, d, b])
        # Weld wall to ring outer edge
        for i in range(n):
            verts[wall_start + i].position = verts[ring_start + n + i].position
            verts[wall_start + i].uv0 = verts[ring_start + n + i].uv0
        subs = [carbin.SubSection("rotor", 0, 4, IDENTITY_UV, hub_idx + ring_idx + wall_idx)]
        rotor = [carbin.Section("rotorLF", (0.0,) * 3, (-0.08, -0.16, -0.16), (0.08, 0.16, 0.16), [], verts, subs, 2)]
        img = np.zeros((64, 64, 4), dtype=np.uint8)
        img[:, :3, :3] = 250  # u < 0.047 -> bright rim wall
        img[:, 3:6, :3] = 110  # 0.047 <= u < 0.094 -> mid friction ring
        img[:, 6:, :3] = 20  # u >= 0.094 -> dark hub
        img[:, :, 3] = 255
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "nodamage_LOD0.xds").write_bytes(b"placeholder")
            with mock.patch("dsfforza.convert.forza_materials._decoded", return_value=(64, 64, img.tobytes())):
                plain = forza2dsf.brake_rotor_section(rotor, 1, car_dir=d, plain=True)
        # Hub boundary must land near r = 0.10 (the hub-to-ring edge), NOT near r = 0.16 (rim wall)
        roles = sorted(
            plain.subsections, key=lambda s: max(math.hypot(*plain.lod_vertices[i].position[1:]) for i in s.indices)
        )
        self.assertEqual(len(roles), 2)
        hub_r = max(math.hypot(*plain.lod_vertices[i].position[1:]) for i in roles[0].indices)
        self.assertAlmostEqual(hub_r, 0.10, delta=0.025)
        self.assertLess(hub_r, 0.13)

    def test_hub_boundary_accepts_badge_noocclude_and_trailing_underscore(self):
        """_rotor_hub_boundary accepts hub + inner badge + brake/rotor, _noocclude, and trailing '_'."""
        from dsfforza.convert.forza2dsf import wheels

        for disc_m, hub_m in (("brake_noocclude", "hub"), ("rotor_", "hub_")):
            rotor = _rotor(material_disc=disc_m, material_hub=hub_m)
            self.assertAlmostEqual(wheels._rotor_hub_boundary(*wheels._rotor_triangles(rotor)), 0.07, places=6)

        # Add a badge inside the hub (r = 0.03..0.05 <= 0.07): accepted
        rotor = _rotor(material_disc="brake", material_hub="hub")
        verts = rotor[0].vertices_for(rotor[0].subsections[0])
        badge = _annulus(verts, 0.03, 0.05, -0.031, 8, (-1.0, 0.0, 0.0))
        rotor[0].subsections.append(carbin.SubSection("badge", 0, 4, IDENTITY_UV, badge))
        self.assertAlmostEqual(wheels._rotor_hub_boundary(*wheels._rotor_triangles(rotor)), 0.07, places=6)

        # Badge outside the hub (r = 0.09..0.11 > 0.07): rejected
        rotor_bad = _rotor(material_disc="brake", material_hub="hub")
        verts_bad = rotor_bad[0].vertices_for(rotor_bad[0].subsections[0])
        badge_bad = _annulus(verts_bad, 0.09, 0.11, 0.02, 8, (-1.0, 0.0, 0.0))
        rotor_bad[0].subsections.append(carbin.SubSection("badge", 0, 4, IDENTITY_UV, badge_bad))
        self.assertIsNone(wheels._rotor_hub_boundary(*wheels._rotor_triangles(rotor_bad)))


if __name__ == "__main__":
    unittest.main()
