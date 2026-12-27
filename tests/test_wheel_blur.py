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
        with mock.patch.object(
            f2d_wheels._sky, "wheel_sky", side_effect=lambda pts, _nrm, tris: [len(tris)] * len(pts)
        ):
            f2d_wheels._wheel_sky_cache.clear()
            with_disc = forza2dsf.wheel_skies([self.wheel, self.disc], 1)
            f2d_wheels._wheel_sky_cache.clear()
            alone = forza2dsf.wheel_skies([self.wheel], 1)
        self.assertEqual(with_disc, alone)

    def _curved_wheel(self) -> carbin.Section:
        """A synthetic wheel with a flat face (x = -0.10) but domed hub (n_rad +0.6 at r 0.10)
        and concave outer lip (n_rad -0.6 over r 0.12..0.20), plus a back-facing inner cap at
        x = -0.11 that must be culled, and a flat LOD 5 blur_rim without a sharp rim."""
        verts: list[carbin.Vertex] = []
        subs: list[carbin.SubSection] = []
        nseg = 24

        def add_ring(r: float, x: float, n_ax: float, n_rad: float) -> int:
            base = len(verts)
            for j in range(nseg):
                a = 2 * math.pi * j / nseg
                sin_a, cos_a = math.sin(a), math.cos(a)
                verts.append(
                    carbin.Vertex(
                        (x, r * sin_a, r * cos_a),
                        (0.5, 0.5),
                        (0.0, 0.0),
                        (n_ax, n_rad * sin_a, n_rad * cos_a),
                    )
                )
            return base

        hub = len(verts)
        verts.append(carbin.Vertex((-0.10, 0.0, 0.0), (0.5, 0.5), (0.0, 0.0), (-1.0, 0.0, 0.0)))
        r1 = add_ring(0.10, -0.10, -0.8, 0.6)
        r2 = add_ring(0.12, -0.10, -0.8, -0.6)
        r3 = add_ring(0.20, -0.10, -0.8, -0.6)
        rim_idx = []
        for j in range(nseg):
            jn = (j + 1) % nseg
            rim_idx += [hub, r1 + j, r1 + jn]
            for inner, outer in ((r1, r2), (r2, r3)):
                rim_idx += [inner + j, outer + j, outer + jn, inner + j, outer + jn, inner + jn]
        subs.append(carbin.SubSection("rim", 1, 4, IDENTITY_UV, rim_idx))
        back_c = len(verts)
        verts.append(carbin.Vertex((-0.11, 0.0, 0.0), (0.5, 0.5), (0.0, 0.0), (1.0, 0.0, 0.0)))
        back_r = add_ring(0.20, -0.11, 1.0, 0.0)
        back_idx = [i for j in range(nseg) for i in (back_c, back_r + (j + 1) % nseg, back_r + j)]
        subs.append(carbin.SubSection("inner_rim", 1, 4, IDENTITY_UV, back_idx))
        b_c = len(verts)
        verts.append(carbin.Vertex((-0.10, 0.0, 0.0), (0.5, 0.5), (0.0, 0.0), (-1.0, 0.0, 0.0)))
        b_r = add_ring(0.20, -0.10, -1.0, 0.0)
        b_idx = [i for j in range(nseg) for i in (b_c, b_r + j, b_r + (j + 1) % nseg)]
        subs.append(carbin.SubSection("blur_rim", 5, 4, IDENTITY_UV, b_idx))
        return carbin.Section("wheel", (0.0, 0.0, 0.0), (-0.11, -0.2, -0.2), (0.0, 0.2, 0.2), verts, [], subs, 3)

    def test_rotational_mean_normals_dome_and_concave_lip(self):
        """Curved rims transfer their rotational-mean (n_ax, n_rad) profile onto the blur disc:
        domed inner hubcap (n_rad > 0), concave outer lip (n_rad < 0), exact (-1, 0, 0) at the
        centre, zero tangential component, back-facing triangles culled, and LOD 5 inherits
        LOD 1's curved normal profile."""
        sec = self._curved_wheel()
        disc = forza2dsf.wheel_blur_section([sec], {1, 5})
        self.assertIsNotNone(disc)
        by_lod = {sub.lod: sub for sub in disc.subsections}
        for lod in (1, 5):
            # Normal curvature retains interior rings even though x is constant (-0.10).
            self.assertGreater(len(by_lod[lod].triangles()), forza2dsf.WHEEL_BLUR_SEGMENTS)
            pts = [disc.lod_vertices[i] for i in sorted(set(by_lod[lod].indices))]
            by_r: dict[float, list[carbin.Vertex]] = {}
            for v in pts:
                by_r.setdefault(round(math.hypot(v.position[1], v.position[2]), 4), []).append(v)
            self.assertEqual(by_r[0.0][0].normal, (-1.0, 0.0, 0.0))
            inner_rads, outer_rads = [], []
            for r, rverts in by_r.items():
                if r == 0.0:
                    continue
                for v in rverts:
                    nx, ny, nz = v.normal
                    self.assertAlmostEqual(math.sqrt(nx * nx + ny * ny + nz * nz), 1.0, places=5)
                    self.assertLess(nx, 0.0)
                    ey, ez = v.position[1] / r, v.position[2] / r
                    self.assertAlmostEqual(-ny * ez + nz * ey, 0.0, places=5)
                    n_rad = ny * ey + nz * ez
                    if 0.06 <= r <= 0.10:
                        inner_rads.append(n_rad)
                    elif r >= 0.14:
                        outer_rads.append(n_rad)
            self.assertTrue(inner_rads and min(inner_rads) > 0.35)
            self.assertTrue(outer_rads and max(outer_rads) < -0.35)

    def test_rotational_mean_normals_dsf_encoding(self):
        """Round-trip through add_geometry (DSF wheel frame +x face, stride-20 spherical s5
        normals): concave outer lip tilts upward at the bottom (ny > 0.35) and downward at the
        top (ny < -0.35), while the domed inner hub tilts upward at the top (ny > 0.35)."""
        sec = self._curved_wheel()
        disc = forza2dsf.wheel_blur_section([sec], {1})
        builder = forza2dsf.Builder(b"\x01\x02\x03\x04")
        built_subs = forza2dsf.add_geometry(builder, [sec, disc], 1, forza2dsf.Placement(0.0, 0.0), wheel=True)
        (dsub,) = [s for s in built_subs if s.material == forza2dsf.SPOKE_DISC]
        buf = builder.buffers[20]
        outer_bottom_ny, outer_top_ny, inner_top_ny = [], [], []
        for idx in sorted(set(builder.indices[dsub.first_index : dsub.first_index + dsub.index_count])):
            raw = buf[(dsub.base_vertex + idx) * 20 : (dsub.base_vertex + idx + 1) * 20]
            _px, py, pz, _ = struct.unpack_from("<4h", raw)
            # DSF stride-20 s5 spherical normal (vertices.spherical): (b_pol, b_azi, 128, 128)
            polar = (raw[16] - 128) / 127.0 * math.pi
            azimuth = (raw[17] - 128) / 128.0 * math.pi
            nx = math.sin(polar) * math.sin(azimuth)
            ny = math.cos(polar)
            self.assertGreater(nx, 0.0)
            r = math.hypot(py, pz) / 4096.0
            y = py / 4096.0
            if r > 0.18 and y < -0.9 * r:
                outer_bottom_ny.append(ny)
            elif r > 0.18 and y > 0.9 * r:
                outer_top_ny.append(ny)
            elif 0.06 <= r <= 0.102 and y > 0.9 * r:
                inner_top_ny.append(ny)
        self.assertTrue(outer_bottom_ny and min(outer_bottom_ny) > 0.35)
        self.assertTrue(outer_top_ny and max(outer_top_ny) < -0.35)
        self.assertTrue(inner_top_ny and min(inner_top_ny) > 0.35)

    def test_deep_dish_domed_and_spinner_profiles_sit_flush(self):
        """Deep-dish lip, domed hubcap trough, and knock-off spinner profiles hug the sharp rim
        within WHEEL_BLUR_LIFT + WHEEL_BLUR_FLAT (no +/-step outward inflation), exclude Forza's
        blur_rim when a sharp rim exists, and stay in front of a brake rotor behind the spokes."""
        nseg = 36

        def ring_verts(verts, r, x):
            base = len(verts)
            for j in range(nseg):
                a = 2 * math.pi * j / nseg
                verts.append(carbin.Vertex((x, r * math.sin(a), r * math.cos(a)), (0.5, 0.5), (0, 0), (-1, 0, 0)))
            return base

        def band(r_a, r_b):
            out = []
            for j in range(nseg):
                jn = (j + 1) % nseg
                out += [r_a + j, r_b + j, r_b + jn, r_a + j, r_b + jn, r_a + jn]
            return out

        # 1. Deep-dish + protruding center spinner (FER_250GT_60 / RUF_Yellowbird_87 archetype):
        #    spinner r 0..0.05 at x=-0.12, deep dish r 0.05..0.18 at x=-0.04, outer lip r 0.19..0.22 at x=-0.11;
        #    Forza's own blur_rim sits proud at x=-0.16 and must be ignored when sharp rim exists;
        #    brake rotor sits behind the spokes at x=-0.02 (r 0..0.15).
        verts: list[carbin.Vertex] = []
        hub = len(verts)
        verts.append(carbin.Vertex((-0.12, 0.0, 0.0), (0.5, 0.5), (0, 0), (-1, 0, 0)))
        r_spin = ring_verts(verts, 0.05, -0.12)
        r_d0 = ring_verts(verts, 0.052, -0.04)
        r_d1 = ring_verts(verts, 0.18, -0.04)
        r_lip0 = ring_verts(verts, 0.19, -0.11)
        r_lip1 = ring_verts(verts, 0.22, -0.11)
        rim_idx = [i for j in range(nseg) for i in (hub, r_spin + j, r_spin + (j + 1) % nseg)]
        rim_idx += band(r_spin, r_d0) + band(r_d0, r_d1) + band(r_d1, r_lip0) + band(r_lip0, r_lip1)
        # Proud Forza blur_rim that must be ignored when sharp rim is present
        b_c = len(verts)
        verts.append(carbin.Vertex((-0.16, 0.0, 0.0), (0.5, 0.5), (0, 0), (-1, 0, 0)))
        b_r = ring_verts(verts, 0.20, -0.16)
        blur_idx = [i for j in range(nseg) for i in (b_c, b_r + j, b_r + (j + 1) % nseg)]
        # Tyre: outboard bead at r=0.22 (x=-0.11), SMALLER inboard bead at r=0.19 (x=+0.11)
        t_out_in = ring_verts(verts, 0.22, -0.11)
        t_out_hi = ring_verts(verts, 0.32, -0.11)
        t_in_in = ring_verts(verts, 0.19, 0.11)
        t_in_hi = ring_verts(verts, 0.32, 0.11)
        tyre_idx = band(t_out_in, t_out_hi) + band(t_in_in, t_in_hi)
        subs = [
            carbin.SubSection("rim", 1, 4, IDENTITY_UV, rim_idx),
            carbin.SubSection("blur_rim", 1, 4, IDENTITY_UV, blur_idx),
            carbin.SubSection("tire", 1, 4, IDENTITY_UV, tyre_idx),
        ]
        sec = carbin.Section("wheel", (0, 0, 0), (-0.16, -0.32, -0.32), (0.11, 0.32, 0.32), verts, [], subs, 3)
        disc = forza2dsf.wheel_blur_section([sec], {1}, (0.0, 0.0, 0.0))
        self.assertIsNotNone(disc)
        dsub = disc.subsections[0]
        pts = [disc.lod_vertices[i].position for i in sorted(set(dsub.indices))]
        # Radial fit uses outboard tyre bead (0.22), NOT the smaller inboard bead (0.19)
        max_r = max(math.hypot(p[1], p[2]) for p in pts)
        self.assertAlmostEqual(max_r, 0.22, places=3)
        # Check axial profile at spinner (r=0), deep dish interior (r=0.08..0.16), and outer lip (r=0.22)
        by_r = sorted({(round(math.hypot(p[1], p[2]), 4), p[0]) for p in pts})
        import numpy as np

        kr = np.array([r for r, _ in by_r])
        kx = np.array([x for _, x in by_r])
        lift = forza2dsf.WHEEL_BLUR_LIFT
        # Spinner tip at r=0 is NOT pulled out to Forza's blur_rim (-0.16)
        self.assertAlmostEqual(float(np.interp(0.0, kr, kx)), -0.12 - lift, delta=0.0015)
        # Deep dish interior hugs -0.04 (not inflated to -0.11/-0.12) and stays in front of rotor (-0.02)
        for probe_r in (0.08, 0.12, 0.16):
            x_at = float(np.interp(probe_r, kr, kx))
            self.assertAlmostEqual(x_at, -0.04 - lift, delta=0.0015)
            self.assertLess(x_at, -0.02)
        # Outer lip sits flush at -0.11 - lift
        self.assertAlmostEqual(float(np.interp(0.22, kr, kx)), -0.11 - lift, delta=0.0015)

    def test_select_blur_knots_terminates_on_mismatched_profile_edge(self):
        """_select_blur_knots must strictly grow `keep` and terminate even when a rimless LOD's
        edge differs by sub-micrometre rounding from the source LOD's normal profile."""
        import numpy as np

        r_grid = np.linspace(0.0, 0.2063601, 66)
        x_env = np.full_like(r_grid, -0.05)
        rr = (np.arange(64) + 0.5) / 64 * 0.2063604
        u_rad = np.where(rr < 0.10, 0.6, -0.6)
        u_ax = -np.sqrt(1.0 - u_rad**2)
        keep = f2d_wheels._select_blur_knots(r_grid, x_env, (rr, u_ax, u_rad, rr))
        self.assertEqual(keep, sorted(set(keep)))
        self.assertLessEqual(len(keep), len(r_grid))

    def test_edge_on_barrel_rim_falls_back_to_blur_rim(self):
        """When a far LOD's `rim` is purely an edge-on barrel cylinder with zero face-raster
        coverage (MER_35_SLSAMG_11 LOD 5), fall back to that LOD's `blur_rim` with always=True."""
        verts: list[carbin.Vertex] = []
        nseg = 12
        # Edge-on barrel at r = 0.20, x = -0.05..+0.05
        b0 = len(verts)
        for j in range(nseg):
            a = 2 * math.pi * j / nseg
            verts.append(carbin.Vertex((-0.05, 0.2 * math.sin(a), 0.2 * math.cos(a)), (0.5, 0.5), (0, 0), (0, 1, 0)))
        b1 = len(verts)
        for j in range(nseg):
            a = 2 * math.pi * j / nseg
            verts.append(carbin.Vertex((0.05, 0.2 * math.sin(a), 0.2 * math.cos(a)), (0.5, 0.5), (0, 0), (0, 1, 0)))
        barrel_idx = []
        for j in range(nseg):
            jn = (j + 1) % nseg
            barrel_idx += [b0 + j, b1 + j, b1 + jn, b0 + j, b1 + jn, b0 + jn]
        # Flat blur_rim cap at x = -0.10, r = 0..0.20
        bc = len(verts)
        verts.append(carbin.Vertex((-0.10, 0.0, 0.0), (0.5, 0.5), (0, 0), (-1, 0, 0)))
        br = len(verts)
        for j in range(nseg):
            a = 2 * math.pi * j / nseg
            verts.append(carbin.Vertex((-0.10, 0.2 * math.sin(a), 0.2 * math.cos(a)), (0.5, 0.5), (0, 0), (-1, 0, 0)))
        blur_idx = [i for j in range(nseg) for i in (bc, br + j, br + (j + 1) % nseg)]
        subs = [
            carbin.SubSection("rim", 5, 4, IDENTITY_UV, barrel_idx),
            carbin.SubSection("blur_rim", 5, 4, IDENTITY_UV, blur_idx),
        ]
        sec = carbin.Section("wheel", (0, 0, 0), (-0.1, -0.2, -0.2), (0.05, 0.2, 0.2), verts, [], subs, 3)
        disc = forza2dsf.wheel_blur_section([sec], {5})
        self.assertIsNotNone(disc)
        self.assertEqual(len(disc.subsections), 1)
        self.assertTrue(disc.subsections[0].always)
        self.assertAlmostEqual(disc.lod_vertices[0].position[0], -0.10 - forza2dsf.WHEEL_BLUR_LIFT, places=4)

    def test_knot_skies_and_normals_ignore_rank_deficient_edge_rounding(self):
        """A knot at rr[-1] with np.round(radius, 9) perturbation produces ~1e-10 basis weight on
        the outer knot; both _knot_skies and _knot_normals must ignore that rank-deficient column
        and extrapolate smoothly from the neighbouring knot instead of collapsing to sky_range[0]
        or snapping to (-1, 0)."""
        import numpy as np

        edge = 0.247654321
        rr = (np.arange(64) + 0.5) / 64 * edge
        # Simulate np.round(radius, 9) putting knots[-2] slightly below rr[-1] by ~5e-10
        knots = np.round(np.array([0.0, 0.10, rr[-1] - 4e-10, edge]), 9)
        skies = f2d_wheels._knot_skies(knots, rr, np.ones(64), np.full(64, 0.5), (0.1, 0.9))
        np.testing.assert_allclose(skies, 0.5, atol=1e-6)
        profile = (rr, np.full(64, -0.8), np.full(64, 0.6), rr)
        ax_k, rad_k = f2d_wheels._knot_normals(knots, profile)
        self.assertAlmostEqual(float(ax_k[-1]), -0.8, places=3)
        self.assertAlmostEqual(float(rad_k[-1]), 0.6, places=3)

    def test_select_blur_knots_rechecks_depth_after_normal_refinement(self):
        """When normal refinement inserts a knot that raises x_env chord error on a split
        sub-interval above WHEEL_BLUR_FLAT (1 mm), _select_blur_knots must re-run depth
        refinement so both depth and normal bounds hold simultaneously on exit."""
        import numpy as np

        edge = 0.20
        rr = (np.arange(64) + 0.5) / 64 * edge
        r_grid = np.concatenate(([0.0], rr, [edge]))
        # Piecewise profile within 0.85 mm of the [0, edge] line initially, so pass 1 keeps [0, 65]:
        # dips -0.85 mm across indices 17..22 (spanning the normal jump at r_grid[20]) and bumps
        # +0.85 mm at index 45. Inserting a normal knot in 17..22 makes the split chord miss index
        # 45 by > 1.3 mm > WHEEL_BLUR_FLAT, forcing depth re-refinement to insert index 45.
        x_env = np.full_like(r_grid, -0.10)
        x_env[17:23] = -0.10085
        x_env[45] = -0.09915
        u_rad = np.where(rr < r_grid[20], 0.6, -0.6)
        u_ax = -np.sqrt(1.0 - u_rad**2)
        keep = f2d_wheels._select_blur_knots(r_grid, x_env, (rr, u_ax, u_rad, rr))
        max_err = float(np.abs(x_env - np.interp(r_grid, r_grid[keep], x_env[keep])).max())
        self.assertLessEqual(max_err, f2d_wheels.WHEEL_BLUR_FLAT + 1e-12)
        self.assertIn(45, keep)

    def test_hollow_barrel_and_partial_rim_lod5_fall_back_to_blur(self):
        """LOD 5 wheels whose sharp rim is only a grazing tapered outer barrel (0/32 inner rings)
        or a partial hubcap + missing outer band (LOT_Cortina_66) fall back to the LOD's blur_*
        geometry with always=True instead of clamping 40-200 mm inboard."""
        nseg = 24

        def ring_verts(verts, r, x):
            base = len(verts)
            for j in range(nseg):
                a = 2 * math.pi * j / nseg
                verts.append(carbin.Vertex((x, r * math.sin(a), r * math.cos(a)), (0.5, 0.5), (0, 0), (-1, 0, 0)))
            return base

        def band(ra, rb):
            return [
                i
                for j in range(nseg)
                for i in (ra + j, rb + j, rb + (j + 1) % nseg, ra + j, rb + (j + 1) % nseg, ra + (j + 1) % nseg)
            ]

        # Case A: tapered hollow outer barrel (r 0.18..0.20 at x=+0.05) + full blur_rim at x=-0.10
        v1: list[carbin.Vertex] = []
        r_a, r_b = ring_verts(v1, 0.18, 0.05), ring_verts(v1, 0.20, 0.05)
        bc = len(v1)
        v1.append(carbin.Vertex((-0.10, 0.0, 0.0), (0.5, 0.5), (0, 0), (-1, 0, 0)))
        br = ring_verts(v1, 0.20, -0.10)
        sec1 = carbin.Section(
            "wheel",
            (0, 0, 0),
            (-0.1, -0.2, -0.2),
            (0.05, 0.2, 0.2),
            v1,
            [],
            [
                carbin.SubSection("rim", 5, 4, IDENTITY_UV, band(r_a, r_b)),
                carbin.SubSection(
                    "blur_rim", 5, 4, IDENTITY_UV, [i for j in range(nseg) for i in (bc, br + j, br + (j + 1) % nseg)]
                ),
            ],
            3,
        )
        d1 = forza2dsf.wheel_blur_section([sec1], {5})
        self.assertIsNotNone(d1)
        self.assertTrue(d1.subsections[0].always)
        self.assertAlmostEqual(d1.lod_vertices[0].position[0], -0.10 - forza2dsf.WHEEL_BLUR_LIFT, places=4)

        # Case B: partial chrome_rim hubcap (r 0..0.11 at x=-0.08) + outer blur_lip (r 0.11..0.18 -> -0.11)
        v2: list[carbin.Vertex] = []
        hc = len(v2)
        v2.append(carbin.Vertex((-0.08, 0.0, 0.0), (0.5, 0.5), (0, 0), (-1, 0, 0)))
        hr = ring_verts(v2, 0.11, -0.08)
        lr = ring_verts(v2, 0.18, -0.11)
        sec2 = carbin.Section(
            "wheel",
            (0, 0, 0),
            (-0.11, -0.18, -0.18),
            (0.0, 0.18, 0.18),
            v2,
            [],
            [
                carbin.SubSection(
                    "chrome_rim", 5, 4, IDENTITY_UV, [i for j in range(nseg) for i in (hc, hr + j, hr + (j + 1) % nseg)]
                ),
                carbin.SubSection("blur_lip", 5, 4, IDENTITY_UV, band(hr, lr)),
            ],
            3,
        )
        d2 = forza2dsf.wheel_blur_section([sec2], {5})
        self.assertIsNotNone(d2)
        self.assertTrue(d2.subsections[0].always)
        pts2 = [d2.lod_vertices[i].position for i in sorted(set(d2.subsections[0].indices))]
        outer_x = min(p[0] for p in pts2 if math.hypot(p[1], p[2]) > 0.17)
        self.assertAlmostEqual(outer_x, -0.11 - forza2dsf.WHEEL_BLUR_LIFT, places=3)

    def test_pooled_tyre_midpoint_splits_outboard_bead(self):
        """Axially offset tyre (wholly at x > 0 while centre[0] = 0, split across two subsections)
        still selects the outboard sidewall bead via the pooled tyre's own axial midpoint."""
        nseg = 24
        verts: list[carbin.Vertex] = []

        def ring_verts(r, x):
            base = len(verts)
            for j in range(nseg):
                a = 2 * math.pi * j / nseg
                verts.append(carbin.Vertex((x, r * math.sin(a), r * math.cos(a)), (0.5, 0.5), (0, 0), (-1, 0, 0)))
            return base

        def band(ra, rb):
            return [
                i
                for j in range(nseg)
                for i in (ra + j, rb + j, rb + (j + 1) % nseg, ra + j, rb + (j + 1) % nseg, ra + (j + 1) % nseg)
            ]

        hc = len(verts)
        verts.append(carbin.Vertex((0.05, 0.0, 0.0), (0.5, 0.5), (0, 0), (-1, 0, 0)))
        hr = ring_verts(0.22, 0.05)
        # Tyre wholly at x in [0.05, 0.25] (both > centre[0] = 0.0): outboard at x=0.05 (r=0.22),
        # inboard at x=0.25 (smaller r=0.19), split across two separate tire subsections.
        to0, to1 = ring_verts(0.22, 0.05), ring_verts(0.32, 0.05)
        ti0, ti1 = ring_verts(0.19, 0.25), ring_verts(0.32, 0.25)
        sec = carbin.Section(
            "wheel",
            (0, 0, 0),
            (0.05, -0.32, -0.32),
            (0.25, 0.32, 0.32),
            verts,
            [],
            [
                carbin.SubSection(
                    "rim", 1, 4, IDENTITY_UV, [i for j in range(nseg) for i in (hc, hr + j, hr + (j + 1) % nseg)]
                ),
                carbin.SubSection("tire", 1, 4, IDENTITY_UV, band(to0, to1)),
                carbin.SubSection("tire", 1, 4, IDENTITY_UV, band(ti0, ti1)),
            ],
            3,
        )
        disc = forza2dsf.wheel_blur_section([sec], {1}, (0.0, 0.0, 0.0))
        self.assertIsNotNone(disc)
        max_r = max(math.hypot(v.position[1], v.position[2]) for v in disc.lod_vertices)
        self.assertAlmostEqual(max_r, 0.22, places=3)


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

    def test_always_disc_excludes_brake_rotor_and_uses_source_lod_rim_only(self):
        """With a transparent blur disc (#974 Part B), real 3D brake rotors draw behind the disc
        and are excluded from `_rim_rings` so the disc's sky matches the spinning rim alone;
        non-rotor rim parts from `sections_at(source)` still supply the rimless `always` disc."""
        spokes = _section("wheel", [("dark_spoke", 1, _annulus(0.0, 0.2, -0.10, 0.0, math.pi))])
        inner_rim = _section("wheel_extra", [("inner_rim", 1, _annulus(0.0, 0.2, -0.05))])
        rotor = _section("brake_rotor", [(forza2dsf.ROTOR_DISC, 1, _annulus(0.0, 0.2, -0.02))])
        disc = _dish([0.0, 0.05, 0.15], lods=(1, 5), always=(5,))
        skies = {}
        for i in spokes.subsections[0].indices:
            skies[(id(spokes.lod_vertices), i)] = 0.8
        for i in inner_rim.subsections[0].indices:
            skies[(id(inner_rim.lod_vertices), i)] = 0.2
        for i in rotor.subsections[0].indices:
            skies[(id(rotor.lod_vertices), i)] = 0.1
        alb = {"dark_spoke": 0.01, "inner_rim": 0.5, forza2dsf.ROTOR_DISC: 0.9}

        def albedo(_s, sub):
            return lambda _k, w, v=alb[sub.material]: [[v] * 3] * len(w)

        # Rotor alone behind spokes: excluded by is_rotor(sub) -> sky stays at spokes' 0.8
        with_rotor_only = forza2dsf.wheel_blur_skies(
            [spokes, disc],
            5,
            lambda _at: skies,
            lambda _s, _u: True,
            albedo=albedo,
            sections_at=lambda at: [spokes, rotor] if at == 1 else [spokes],
        )
        for v in with_rotor_only.values():
            self.assertAlmostEqual(v, 0.8, places=2)

        # Non-rotor rim geometry from sections_at(1) IS included (rotor still excluded)
        with_extra_rim = forza2dsf.wheel_blur_skies(
            [spokes, disc],
            5,
            lambda _at: skies,
            lambda _s, _u: True,
            albedo=albedo,
            sections_at=lambda at: [spokes, inner_rim, rotor] if at == 1 else [spokes],
        )
        expected = (0.01 * 0.8 + 0.5 * 0.2) / (0.01 + 0.5)
        for v in with_extra_rim.values():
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
        np.testing.assert_allclose(
            t.wheel_albedo(wheel, rotor)(0, w),
            dm._srgb_decode(np.full((1, 3), dm.TYRE_SWATCH_RED[forza2dsf.ROTOR_DISC] / 255)),
        )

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
        with its largest channel 1, so red x C gives each ring's colour back; green encode_sRGB
        of the derived per-ring linear gloss (0 without one); opaque."""
        import numpy as np

        rr = np.array([0.05, 0.15])
        orange = np.array([0.8, 0.2, 0.0])
        mean = np.stack([orange * 0.5, orange])
        green_lin = np.array([0.05, 0.2])
        radius = np.array([[0.05, 0.15, np.nan]])
        out, tint = dm.wheel_blur_ramp(radius, rr, mean, green_lin)
        self.assertAlmostEqual(tint[0], 1.0)
        self.assertAlmostEqual(tint[1], 0.25, places=6)
        lum_c = 0.2126 * tint[0] + 0.7152 * tint[1] + 0.0722 * tint[2]
        lum = mean @ np.array([0.2126, 0.7152, 0.0722])
        red = [round(255 * float(dm._srgb_encode(np.array(v / lum_c)))) for v in lum]
        green = [round(255 * float(dm._srgb_encode(np.array(v)))) for v in green_lin]
        self.assertEqual([out[0], out[4]], red)
        self.assertEqual(out[8], red[1])  # off the disc: the outermost ring
        self.assertEqual([out[1], out[5], out[9]], [green[0], green[1], green[1]])
        self.assertEqual(list(out[2:4]), [255, 255])
        no_gloss, _ = dm.wheel_blur_ramp(radius, rr, mean)
        self.assertEqual([no_gloss[1], no_gloss[5], no_gloss[9]], [0, 0, 0])

    def test_fit_disc_fresnel(self):
        """_fit_disc_fresnel recovers GLOBAL_Tyre's linear Fresnel exactly, flat Fresnel for
        chrome, and a close piecewise-linear match to Schlick."""
        import numpy as np

        mu = dm._BLUR_MU
        # Linear (GLOBAL_Tyre): 0.4 * max(0.2, 1 - mu)
        a, f_min, bias = dm._fit_disc_fresnel(0.4 * np.maximum(0.2, 1.0 - mu))
        self.assertAlmostEqual(a, 0.4, places=3)
        self.assertAlmostEqual(f_min, 0.2, places=3)
        self.assertAlmostEqual(bias, 0.0, places=3)
        # Flat (chrome): constant 0.025
        a, f_min, bias = dm._fit_disc_fresnel(np.full_like(mu, 0.025))
        self.assertAlmostEqual(a, 0.025, places=6)
        self.assertAlmostEqual(f_min, 1.0, places=6)
        self.assertAlmostEqual(bias, -1.0, places=6)
        # Schlick (GlossMaterial rim): 0.05 * max(0.2, (1 - mu)^5 + 0.119)
        target = 0.05 * np.maximum(0.2, (1.0 - mu) ** 5 + 0.119)
        a, f_min, bias = dm._fit_disc_fresnel(target)
        fitted = a * np.maximum(f_min, 1.0 - mu + bias)
        rel_rmse = float(np.sqrt(((fitted - target) ** 2) @ dm._BLUR_W_MU) / (target @ dm._BLUR_W_MU))
        self.assertLess(rel_rmse, 0.10)
        # Zero reflection
        self.assertEqual(dm._fit_disc_fresnel(np.zeros_like(mu)), (0.0, dm.TYRE_FRESNEL_MIN, 0.0))

    def test_wheel_blur_gloss_materials(self):
        """wheel_blur_gloss recovers exact GPCH 120 params and green for GLOBAL_Tyre, Chassis,
        GlossMaterial, mixed powers, and pure-reflection chrome rims."""
        import numpy as np

        rr = np.linspace(0.02, 0.20, 32)
        area = rr * (rr[1] - rr[0])
        w_r = area / area.sum()
        mu, w_mu = dm._BLUR_MU, dm._BLUR_W_MU

        # 1. Pure GLOBAL_Tyre rim (half-covered spokes): exact match to power 30, amount 0.5, Fmin 0.2, bias 0
        g_swatch = float(dm._srgb_decode(np.array(dm.TYRE_SWATCH_GREEN["rim"] / 255.0)))
        cover = np.where(rr < 0.10, 0.8, 0.4)
        spec_i = g_swatch * cover
        spec_e = spec_i / (dm.TYRE_SPECULAR_POWER + 1.0)
        fres_tyre = np.maximum(dm.TYRE_FRESNEL_MIN, 1.0 - mu)
        refl_mu = (spec_i * dm.TYRE_REFLECTION_AMOUNT)[:, None] * fres_tyre[None, :]
        refl_amt_w = (refl_mu @ w_mu) * dm.TYRE_REFLECTION_AMOUNT
        green, params = dm.wheel_blur_gloss(rr, spec_i, spec_e, refl_mu, refl_amt_w)
        np.testing.assert_allclose(green, spec_i, atol=1e-6)
        g_t_q = dm._srgb_decode(np.rint(dm._srgb_encode(green) * 255.0) / 255.0)
        self.assertAlmostEqual(params["g_hSpecularPower"], 30.0, places=0)
        self.assertAlmostEqual(float(g_t_q @ w_r) / (params["g_hSpecularPower"] + 1.0), float(spec_e @ w_r), places=6)
        self.assertAlmostEqual(params["g_hReflectionAmount"], 0.5, places=2)
        self.assertAlmostEqual(params["g_fCubemapFresnelMin"], 0.2, places=3)
        self.assertAlmostEqual(params["g_hReflectionFresnelBias"], 0.0, places=3)

        # 2. Pure Chassis rim: power ~24, reflection 0, green = 0.03 * alpha * cover, exact specular flux
        spec_i_c = 0.03 * 0.5 * cover
        green_c, params_c = dm.wheel_blur_gloss(
            rr, spec_i_c, spec_i_c / 25.0, np.zeros((len(rr), len(mu))), np.zeros(len(rr))
        )
        np.testing.assert_allclose(green_c, spec_i_c, atol=1e-6)
        g_c_q = dm._srgb_decode(np.rint(dm._srgb_encode(green_c) * 255.0) / 255.0)
        self.assertAlmostEqual(params_c["g_hSpecularPower"], 24.0, places=0)
        self.assertAlmostEqual(
            float(g_c_q @ w_r) / (params_c["g_hSpecularPower"] + 1.0), float((spec_i_c / 25.0) @ w_r), places=6
        )
        self.assertEqual(params_c["g_hReflectionAmount"], 0.0)

        # 3. Mixed-power GlossMaterial (p=5.66) + rotor (p=30): conserves total specular flux and reflection
        s_rim = 0.0625 * np.where(rr >= 0.08, 0.6, 0.0)
        s_rot = 0.0423 * np.where(rr < 0.14, 0.4, 0.0)
        spec_i_m = s_rim + s_rot
        spec_e_m = s_rim / 6.66 + s_rot / 31.0
        fres_g = np.maximum(0.2, (1.0 - mu) ** 5 + 0.119)
        refl_m = (0.04 * np.where(rr >= 0.08, 0.6, 0.0))[:, None] * fres_g[None, :]
        green_m, params_m = dm.wheel_blur_gloss(rr, spec_i_m, spec_e_m, refl_m, (refl_m @ w_mu) * 0.25)
        g_q = dm._srgb_decode(np.rint(dm._srgb_encode(green_m) * 255.0) / 255.0)
        expected_p = float(g_q @ w_r) / float(spec_e_m @ w_r) - 1.0
        self.assertAlmostEqual(params_m["g_hSpecularPower"], expected_p, places=5)
        self.assertAlmostEqual(float(g_q @ w_r) / (params_m["g_hSpecularPower"] + 1.0), float(spec_e_m @ w_r), places=6)
        disc_fres = np.maximum(params_m["g_fCubemapFresnelMin"], 1.0 - mu + params_m["g_hReflectionFresnelBias"])
        disc_refl_tot = float((g_q @ w_r) * params_m["g_hReflectionAmount"] * (disc_fres @ w_mu))
        rim_refl_tot = float((refl_m @ w_mu) @ w_r)
        self.assertAlmostEqual(disc_refl_tot, rim_refl_tot, places=5)

        # 4. Pure-reflection chrome rim (S_tot = 0, like VW_BEETLE_68 / GMC_Vandura_83): stays above DXT5 LSB,
        # flat Fresnel, conserves reflection, uses VANILLA_MAX_SPECULAR_POWER to keep residual spec tiny.
        refl_ch = (0.025 * cover)[:, None] * np.ones((1, len(mu)))
        green_ch, params_ch = dm.wheel_blur_gloss(
            rr, np.zeros(len(rr)), np.zeros(len(rr)), refl_ch, (refl_ch @ w_mu) * 4.0
        )
        self.assertEqual(params_ch["g_hSpecularPower"], dm.VANILLA_MAX_SPECULAR_POWER)
        self.assertAlmostEqual(params_ch["g_fCubemapFresnelMin"], 1.0, places=5)
        self.assertAlmostEqual(params_ch["g_hReflectionFresnelBias"], -1.0, places=5)
        g_ch_q = dm._srgb_decode(np.rint(dm._srgb_encode(green_ch) * 255.0) / 255.0)
        self.assertGreater(float(g_ch_q @ w_r), dm._DXT5_GREEN_LSB)
        self.assertAlmostEqual(
            float((g_ch_q @ w_r) * params_ch["g_hReflectionAmount"]), float((refl_ch @ w_mu) @ w_r), places=5
        )
        # Residual ClearDay specular flux stays well below 2% of reflection flux
        resid_spec = dm._BLUR_SPEC_FLUX * float(g_ch_q @ w_r) / (params_ch["g_hSpecularPower"] + 1.0)
        refl_flux = dm._BLUR_REFL_FLUX * float((refl_ch @ w_mu) @ w_r)
        self.assertLess(resid_spec / refl_flux, 0.02)

    def test_wheel_blur_gloss_near_zero_spec_chrome(self):
        """Near-zero-specular chrome rims (FOR_F350SuperDuty_08 / VW_Beetle_66): the DXT5-LSB
        fallback raises tex.g without clipping 1.0 and solves g_hSpecularPower against the final
        quantized green so hemispherical specular flux AND total reflection are both conserved."""
        import numpy as np

        rr = np.linspace(0.02, 0.20, 64)
        area = rr * (rr[1] - rr[0])
        w_r = area / area.sum()
        mu, w_mu = dm._BLUR_MU, dm._BLUR_W_MU
        # Tiny centre cap with specular (power 128) + strongly peaked chrome reflection profile
        spec_i = np.where(rr < 0.04, 0.0312, 0.0)
        spec_e = spec_i / 129.0
        self.assertLess(float(spec_i @ w_r), dm._DXT5_GREEN_LSB)
        # Sharp radial reflection spike (previously clipped raw_g > 2.5 on VW_Beetle_66)
        peak = np.where((rr > 0.08) & (rr < 0.10), 0.35, 0.015)
        fres_ch = np.maximum(0.2, (1.0 - mu) ** 16 + 1.0)
        refl_mu = peak[:, None] * fres_ch[None, :]
        green, params = dm.wheel_blur_gloss(rr, spec_i, spec_e, refl_mu, (refl_mu @ w_mu) * 4.0)
        # Never clips 1.0 and preserves the peak/trough radial ratio
        self.assertLessEqual(float(green.max()), 1.0)
        self.assertAlmostEqual(float(green.max() / green.min()), float(peak.max() / peak.min()), places=3)
        g_q = dm._srgb_decode(np.rint(dm._srgb_encode(green) * 255.0) / 255.0)
        g_tot = float(g_q @ w_r)
        self.assertGreaterEqual(g_tot, dm._DXT5_GREEN_LSB)
        # Specular flux conserved (not amplified 50-80x!) and reflection conserved
        disc_spec_e = g_tot / (params["g_hSpecularPower"] + 1.0)
        self.assertAlmostEqual(disc_spec_e / float(spec_e @ w_r), 1.0, places=1)
        self.assertLessEqual(params["g_hSpecularPower"], dm.VANILLA_MAX_SPECULAR_POWER)
        disc_fres = np.maximum(params["g_fCubemapFresnelMin"], 1.0 - mu + params["g_hReflectionFresnelBias"])
        disc_refl = g_tot * params["g_hReflectionAmount"] * float(disc_fres @ w_mu)
        self.assertAlmostEqual(disc_refl, float((refl_mu @ w_mu) @ w_r), places=5)

    def test_wheel_blur_gloss_low_spec_only_and_nonfinite(self):
        """A low representable specular-only rim (0.0009 < _DXT5_GREEN_LSB, zero reflection) is
        preserved rather than zeroed; non-finite inputs never produce NaN or infinite params."""
        import numpy as np

        rr = np.linspace(0.02, 0.20, 16)
        area = rr * (rr[1] - rr[0])
        w_r = area / area.sum()
        mu = dm._BLUR_MU
        spec_i = np.full(len(rr), 0.0009)
        spec_e = spec_i / 25.0
        zeros_mu = np.zeros((len(rr), len(mu)))
        green, params = dm.wheel_blur_gloss(rr, spec_i, spec_e, zeros_mu, np.zeros(len(rr)))
        np.testing.assert_allclose(green, spec_i, atol=1e-6)
        g_q = dm._srgb_decode(np.rint(dm._srgb_encode(green) * 255.0) / 255.0)
        self.assertGreater(float(g_q @ w_r), 0.0)
        self.assertAlmostEqual(float(g_q @ w_r) / (params["g_hSpecularPower"] + 1.0), float(spec_e @ w_r), places=6)
        self.assertEqual(params["g_hReflectionAmount"], 0.0)

        # Non-finite inputs (NaN, +inf, -inf) must yield finite non-negative outputs
        bad_spec = np.array([float("nan"), float("inf"), float("-inf"), 0.05] * 4)
        bad_refl = np.full((len(rr), len(mu)), float("nan"))
        bad_refl[3] = 0.02
        bad_amt = np.array([float("inf"), float("nan"), -1.0, 0.02] * 4)
        g_bad, p_bad = dm.wheel_blur_gloss(rr, bad_spec, bad_spec / 10.0, bad_refl, bad_amt)
        self.assertTrue(np.isfinite(g_bad).all())
        self.assertTrue((g_bad >= 0.0).all() and (g_bad <= 1.0).all())
        for k, v in p_bad.items():
            self.assertTrue(math.isfinite(v), (k, v))
        self.assertGreaterEqual(p_bad["g_hSpecularPower"], 1.0)
        self.assertGreaterEqual(p_bad["g_hReflectionAmount"], 0.0)
        self.assertGreaterEqual(p_bad["g_fCubemapFresnelMin"], 0.0)
        # _fit_disc_fresnel directly on NaN/inf
        a, f_min, bias = dm._fit_disc_fresnel(np.array([float("nan"), float("inf"), -1.0] + [0.02] * (len(mu) - 3)))
        self.assertTrue(all(math.isfinite(x) for x in (a, f_min, bias)))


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
        # Rim-conditioned blur disc (#974 Part B): red encodes the rim's own linear-scaled
        # brightness (NOT diluted by spoke gaps), blue encodes sRGB spoke coverage cov(r) (1/3
        # of the circle here -> sRGB ~156), green encodes normalized radial reflection (255 on a
        # uniform rim), and alpha encodes linear radial specular (255 on a uniform rim).
        import numpy as np

        rim_srgb = round(
            255 * float(dm._srgb_encode(dm._srgb_decode(np.array(200 / 255.0)) * fm.WHEEL_PAINT_SCALE["rim"]))
        )
        cov_srgb = round(255 * float(dm._srgb_encode(np.array(1.0 / 3.0))))
        red, green, blue, alpha = rgba[o : o + 4]
        self.assertAlmostEqual(red, rim_srgb, delta=3)
        self.assertEqual(green, 255)
        self.assertAlmostEqual(blue, cov_srgb, delta=6)
        self.assertEqual(alpha, 255)
        self.assertIsNotNone(t.wheel_blur_params)
        self.assertAlmostEqual(t.wheel_blur_params["g_hSpecularPower"], 5.66, delta=0.2)
        self.assertGreater(t.wheel_blur_params["g_hSpecularIntensity"], 0.0)
        self.assertGreater(t.wheel_blur_params["g_hReflectionAmount"], 0.0)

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
                _e(
                    "MARC",
                    children=[
                        marp("g_texDiffuseMap", dm.SPOKE_DISC_TEXTURE, 9),
                        marp("g_hSpecularPower", struct.pack("<f", 30.0), 1),
                        marp("g_hReflectionAmount", struct.pack("<f", 1.0), 1),
                        marp("g_fCubemapFresnelMin", struct.pack("<f", 0.2), 1),
                        marp("g_hReflectionFresnelBias", struct.pack("<f", 0.0), 1),
                        marp("SortMode", b"\1", 10),
                    ],
                ),
            ],
        )
        drsp = _e("DRSP", children=[_e("TEXC", children=[]), _e("SBMC", children=[])])
        params = {
            "g_hSpecularPower": 6.5,
            "g_hReflectionAmount": 1.75,
            "g_fCubemapFresnelMin": 0.09,
            "g_hReflectionFresnelBias": -0.59,
        }
        uid = dm.blur_disc_material(None, drsp, source, b"T" * 8, b"U" * 8, params=params)
        self.assertEqual(uid, b"U" * 8)
        self.assertEqual([e.tag for e in drsp.children], ["TEXC", "MACO", "SBMC"])
        info = dm.material_info(None, drsp.children[1])
        self.assertEqual((info["uid"], info["textures"]), (b"U" * 8, {b"T" * 8}))
        got = dm.material_params(None, drsp.children[1])
        for k, v in params.items():
            self.assertAlmostEqual(got[k], v, places=5)
        installed = dm._with_blur(None, drsp, dm.Installed({}, b"T" * 8, {}), (source, b"V" * 8, params))
        self.assertEqual(installed.materials[dm.WHEEL_BLUR_MAT], b"V" * 8)
        self.assertEqual(installed.layout[b"V" * 8], dm.WHEEL_BLUR_LAYOUT)
        got2 = dm.material_params(None, drsp.children[2])
        for k, v in params.items():
            self.assertAlmostEqual(got2[k], v, places=5)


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
