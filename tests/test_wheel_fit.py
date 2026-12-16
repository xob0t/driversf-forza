"""Regression tests for dsff wheel_fit (src/dsfforza/convert/wheel_fit.py): how a wheel sits in
its arch, on synthetic geometry (a fender plate with a round arch cut out of it, a wheel-well
liner deeper inside, a tyre at a known place).

    uv run python tests/test_wheel_fit.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import math
import unittest
from itertools import pairwise

import numpy as np

from dsfforza.convert import wheel_clearance as wc
from dsfforza.convert import wheel_fit as wf

CELL = 0.02  # m: the synthetic surfaces' grid


def plate(x: float, zs, ys, keep) -> list:
    """Triangles of a plate at constant x over the grid zs x ys, the cells whose centre passes
    keep(z, y)."""
    out = []
    for z0, z1 in pairwise(zs):
        for y0, y1 in pairwise(ys):
            if keep((z0 + z1) / 2, (y0 + y1) / 2):
                a, b, c, d = (x, y0, z0), (x, y0, z1), (x, y1, z1), (x, y1, z0)
                out += [(a, b, c), (a, c, d)]
    return out


def body(arch_z: float, arch_y: float, arch_r: float, fender_x: float, liner_x: float) -> np.ndarray:
    """A fender at x = fender_x with a round opening (centre (arch_z, arch_y), radius arch_r)
    reaching down to y = 0, and behind the opening a liner at x = liner_x."""
    zs = np.arange(arch_z - 1.0, arch_z + 1.0 + 1e-9, CELL)
    ys = np.arange(0.0, 1.4 + 1e-9, CELL)

    def outside(z, y):
        return math.hypot(z - arch_z, y - arch_y) > arch_r

    def inside(z, y):
        return not outside(z, y)

    return np.array(plate(fender_x, zs, ys, outside) + plate(liner_x, zs, ys, inside), dtype=np.float64)


class Measures(unittest.TestCase):
    def test_wheel_in_its_arch(self):
        """A tyre 30 mm behind the arch's centre, 50 mm under its top and 20 mm inboard of the
        fender reads fore/aft +30, top gap 50 and lateral -20 (within a depth cell)."""
        radius, width = 0.32, 0.22
        arch_r = radius + 0.05
        centre = np.array([0.70, 0.34, -0.03])  # x: the tyre's centre plane; z 30 mm behind the arch
        fender = centre[0] + width / 2 + 0.02
        tris = body(0.0, centre[1], arch_r, fender, centre[0] - 0.05)
        fore, _, arch_radius, top, lateral, rms, n = wf.measure_wheel(tris, centre, radius, width, 1.0)
        tol = 2 * wf.ARCH_CELL
        self.assertAlmostEqual(fore, 0.03, delta=tol)
        self.assertAlmostEqual(top, 0.05, delta=tol)
        self.assertAlmostEqual(lateral, -0.02, delta=1e-6)
        self.assertAlmostEqual(arch_radius, arch_r, delta=tol)
        self.assertLess(rms, tol)
        self.assertGreaterEqual(n, wf.ARCH_MIN_LIPS)

    def test_mirrored_side(self):
        """A wheel on the -x side measures the same as its mirror image."""
        radius, width = 0.32, 0.22
        centre = np.array([0.70, 0.34, 0.0])
        tris = body(0.02, centre[1], radius + 0.04, centre[0] + width / 2, centre[0] - 0.05)
        left = wf.measure_wheel(tris, centre, radius, width, 1.0)
        mirrored = tris * [-1.0, 1.0, 1.0]
        right = wf.measure_wheel(mirrored, centre * [-1.0, 1.0, 1.0], radius, width, -1.0)
        for a, b in zip(left[:6], right[:6]):
            self.assertAlmostEqual(a, b, places=6)

    def test_liner_behind_the_tyre_is_hidden(self):
        """Body parts inside the tyre's outline and inboard of its outer face (the well's liner,
        suspension) are hidden by the tyre: a deep panel there doesn't move the arch's edge."""
        radius, width = 0.32, 0.22
        centre = np.array([0.70, 0.34, 0.0])
        tris = body(0.0, centre[1], radius + 0.05, centre[0] + width / 2 + 0.02, centre[0] - 0.05)
        clean = wf.measure_wheel(tris, centre, radius, width, 1.0)
        zs = np.arange(-0.2, 0.2 + 1e-9, CELL)
        ys = np.arange(centre[1] + 0.1, centre[1] + radius - 0.02, CELL)
        panel = np.array(plate(centre[0] + 0.05, zs, ys, lambda _z, _y: True))  # inboard of the face (0.81)
        cluttered = wf.measure_wheel(np.concatenate([tris, panel]), centre, radius, width, 1.0)
        self.assertAlmostEqual(cluttered[3], clean[3], places=6)  # top gap
        self.assertAlmostEqual(cluttered[0], clean[0], places=6)  # fore/aft

    def test_rest_pose(self):
        """measure() puts the wheel at rest: the hub moved by wheel_clearance.rest_offsets."""
        radius, width = 0.32, 0.22
        params = {0: 1200.0, 1: 2000.0, 3: 0.3, 4: 0.0, 25: 0.0, 32: 0.0, 505: 1.0, 507: 0.0}
        hubs = [(0.75, 0.30, 1.3), (-0.75, 0.30, 1.3), (0.75, 0.30, -1.3), (-0.75, 0.30, -1.3)]
        up = wc.rest_offsets(params, 1.3, -1.3)
        tris = []
        for hx, _, hz in hubs:
            side = math.copysign(1.0, hx)
            t = body(
                hz, 0.30 + up["front" if hz > 0 else "rear"], radius + 0.05, abs(hx) + width / 2 + 0.02, abs(hx) - 0.05
            )
            tris.append(t * [side, 1.0, 1.0])
        wheels = [
            wc.Wheel(
                ("F" if hz > 0 else "R") + ("L" if hx > 0 else "R"),
                np.array((hx, hy, hz)),
                hz > 0,
                radius,
                width,
                np.zeros(3),
            )
            for hx, hy, hz in hubs
        ]
        car = wc.Car(1, np.concatenate(tris), wheels, params)
        rows = wf.measure(car, "X")
        self.assertEqual([r.wheel for r in rows], ["FL", "FR", "RL", "RR"])
        for r in rows:
            self.assertAlmostEqual(r.rest_up_mm, 1000 * up["front" if r.wheel[0] == "F" else "rear"], places=6)
            self.assertAlmostEqual(r.top_gap_mm, 50.0, delta=2000 * wf.ARCH_CELL)
            self.assertAlmostEqual(r.fore_aft_mm, 0.0, delta=2000 * wf.ARCH_CELL)
            self.assertAlmostEqual(r.lateral_mm, -20.0, delta=1e-3)
        self.assertEqual(len(rows[0].cells()), len(wf.HEADER))


class PhysicalArchFit(unittest.TestCase):
    def test_arch_vertical_offset_concentric_and_shifted(self):
        """arch_vertical_offset returns ~0 for a concentric arch and recovers a vertical shift."""
        # Exact circle of radius 0.37 m shifted +0.05 m above wheel centre
        angles = np.radians(np.arange(-wf.ARCH_LIP_DEG, wf.ARCH_LIP_DEG + 1e-9, wf.ARCH_BIN_DEG))
        r_arch, shift = 0.37, 0.05
        d_exact = shift * np.cos(angles) + np.sqrt(r_arch**2 - (shift * np.sin(angles)) ** 2)
        edge = np.column_stack(
            [d_exact * np.sin(angles), d_exact * np.cos(angles), np.ones_like(angles), np.ones_like(angles)]
        )
        dy_exact = wf.arch_vertical_offset(edge, np.zeros(2))
        self.assertIsNotNone(dy_exact)
        self.assertAlmostEqual(dy_exact, shift, delta=0.006)

        radius, width = 0.32, 0.22
        arch_r = radius + 0.05
        centre = np.array([0.70, 0.34, 0.0])
        fender = centre[0] + width / 2 + 0.02

        # Concentric wheel: arch centre at wheel centre y
        tris_c = body(0.0, centre[1], arch_r, fender, centre[0] - 0.05)
        gap_c, lat_c, dy_c = wf.arch_fit_wheel(tris_c, centre, radius, width, 1.0)
        self.assertGreater(gap_c, 0.015)
        self.assertAlmostEqual(lat_c, -0.02, delta=1e-6)
        self.assertIsNotNone(dy_c)
        self.assertAlmostEqual(dy_c, 0.0, delta=2 * wf.ARCH_CELL)

        # Body raised 50 mm above wheel: arch centre 50 mm above tyre centre (plate grid CELL=20mm)
        tris_hi = body(0.0, centre[1] + 0.05, arch_r, fender, centre[0] - 0.05)
        gap_hi, lat_hi, dy_hi = wf.arch_fit_wheel(tris_hi, centre, radius, width, 1.0)
        self.assertGreater(gap_hi, 0.015)
        self.assertAlmostEqual(lat_hi, -0.02, delta=1e-6)
        self.assertIsNotNone(dy_hi)
        self.assertAlmostEqual(dy_hi, 0.05, delta=CELL + wf.ARCH_CELL)
        self.assertGreater(abs(dy_hi), abs(dy_c) + 0.03)

    def test_arch_vertical_offset_sparse_and_clustered_returns_none(self):
        """Fewer than ARCH_MIN_LIPS points or narrowly clustered top rays return None."""
        edge = np.array([[0.0, 0.7, 0.8, 0.8], [0.05, 0.69, 0.8, 0.8]])
        self.assertIsNone(wf.arch_vertical_offset(edge, np.array([0.0, 0.3])))
        # 8 rays clustered in [0, 14 deg]: cos span ~0.03 < ARCH_MIN_COS_SPAN (0.25) -> None
        ang = np.radians(np.linspace(0.0, 14.0, 8))
        r = np.linspace(0.32, 0.33, 8)
        clustered = np.column_stack([r * np.sin(ang), r * np.cos(ang), np.ones(8), np.ones(8)])
        self.assertIsNone(wf.arch_vertical_offset(clustered, np.zeros(2)))

    def test_arch_fit_wheel_detects_clip_and_protrusion(self):
        """A wheel intersecting an arch ceiling reads negative gap; a wheel outside the fender
        reads positive lateral."""
        radius, width = 0.32, 0.22
        arch_r = radius + 0.05
        centre = np.array([0.70, 0.34, 0.0])
        fender = centre[0] + width / 2 + 0.02
        tris = body(0.0, centre[1], arch_r, fender, centre[0] - 0.05)
        # Add an arch-lip ceiling flange above the tyre (at y = centre[1] + arch_r, spanning x)
        flange = np.array(
            [
                [
                    (centre[0], centre[1] + arch_r, -0.1),
                    (fender, centre[1] + arch_r, -0.1),
                    (fender, centre[1] + arch_r, 0.1),
                ],
                [
                    (centre[0], centre[1] + arch_r, -0.1),
                    (fender, centre[1] + arch_r, 0.1),
                    (centre[0], centre[1] + arch_r, 0.1),
                ],
            ],
            dtype=np.float64,
        )
        tris_with_lip = np.concatenate([tris, flange])

        # Wheel lifted 80 mm into arch ceiling (50 mm gap -> 30 mm penetration)
        gap_clip, _, _ = wf.arch_fit_wheel(tris_with_lip, centre + [0.0, 0.08, 0.0], radius, width, 1.0)
        self.assertLess(gap_clip, -0.02)

        # Wheel shifted 50 mm outboard (30 mm past fender)
        _, lat_out, _ = wf.arch_fit_wheel(tris, centre + [0.05, 0.0, 0.0], radius, width, 1.0)
        self.assertAlmostEqual(lat_out, 0.03, delta=1e-6)

    def test_better_arch_fit_ordering(self):
        """Violation difference > ARCH_CELL decides first; within one cell, alignment decides;
        exact ties, boundary 5 mm, and non-finite inputs behave consistently."""
        from dsfforza.convert.forza2dsf.car import better_arch_fit, compare_arch_wheel_fits

        # Clearer source wins even if tucked further from fender (e.g. PEU_205T16_84)
        self.assertTrue(better_arch_fit((0.0, 0.47), (0.048, 0.39)))
        self.assertFalse(better_arch_fit((0.048, 0.39), (0.0, 0.47)))

        # Both clear (0 == 0): closer alignment wins (e.g. CHR_JeepGCSRT8_12, CIT_C1_11)
        self.assertTrue(better_arch_fit((0.0, 0.13), (0.0, 0.37)))
        self.assertFalse(better_arch_fit((0.0, 0.37), (0.0, 0.13)))

        # Violation difference within one depth cell (ARCH_CELL = 5 mm) falls through to alignment
        self.assertFalse(better_arch_fit((0.043, 0.18), (0.044, 0.06)))
        self.assertTrue(better_arch_fit((0.004, 0.05), (0.0, 0.23)))
        # Exact 5 mm boundary (including float subtraction 0.045 - 0.040) consistently uses alignment
        self.assertTrue(better_arch_fit((0.045, 0.05), (0.040, 0.20)))
        self.assertTrue(better_arch_fit((0.005, 0.05), (0.0, 0.20)))

        # Exact tie and non-finite inputs keep here (MAXData.xml)
        self.assertFalse(better_arch_fit((0.0, 0.15), (0.0, 0.15)))
        self.assertFalse(better_arch_fit((float("nan"), 0.01), (0.0, 0.20)))
        self.assertFalse(better_arch_fit((0.0, 0.01), (float("nan"), 0.20)))

        # Asymmetric missing coverage cannot beat a candidate that stays under its arches
        here_full = ((0.05, -0.02, 0.01),) * 4
        there_missing = ((0.05, None, None),) * 4
        pick, _, _ = compare_arch_wheel_fits(there_missing, here_full)
        self.assertFalse(pick)
        # Conversely, a candidate that finds all 4 arches beats one that missed them
        pick_rev, _, _ = compare_arch_wheel_fits(here_full, there_missing)
        self.assertTrue(pick_rev)

    def test_arch_fit_cache_separates_empty_and_loaded_body(self):
        """An empty-body arch_fit call must not poison a subsequent call with the loaded body."""
        from pathlib import Path
        from types import SimpleNamespace

        from dsfforza.convert.forza2dsf import car as fcar
        from dsfforza.formats import carbin

        fcar._FIT_CACHE.clear()
        empty = SimpleNamespace(folder=Path(), name="CACHE_TEST", body=[])
        got_empty = fcar.arch_fit(empty, None, 0.0, 2.6, (1.7, 1.7), 0.15, 0.32, 0.22)
        self.assertEqual(got_empty, (0.0, 0.0))

        # Now provide a real body mesh containing an arch around the wheel -> non-zero reading
        tris = body(1.3, 0.17, 0.37, 0.87, 0.65)
        verts = [carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)) for t in tris for p in t]
        sub = carbin.SubSection("body", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, list(range(len(verts))))
        sec = carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])
        loaded = SimpleNamespace(folder=Path(), name="CACHE_TEST", body=[sec])
        got_loaded = fcar.arch_fit(loaded, None, 0.0, 2.6, (1.7, 1.7), 0.15, 0.32, 0.22)
        self.assertNotEqual(got_loaded, (0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
