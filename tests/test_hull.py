"""Tests for host-free compound root collision hull generation (damage/hull.py)."""

from __future__ import annotations

import dataclasses
import math
import struct
import unittest

import numpy as np

from dsfforza import REPO
from dsfforza.convert.damage import hierarchy_gen as hg
from dsfforza.convert.damage import hull as hull_mod
from dsfforza.convert.damage.tree import PDL_CAR_BOX_FLAGS, PDL_SHAPE_BOX, PDL_SHAPE_CYLINDER
from dsfforza.formats import upvh
from dsfforza.formats.upvh_writer import Tree


def _box_tris(lo: tuple[float, float, float], hi: tuple[float, float, float]) -> np.ndarray:
    """12 triangles covering the 6 faces of an axis-aligned box [lo, hi]."""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    v = np.array(
        [
            [x0, y0, z0],
            [x1, y0, z0],
            [x1, y1, z0],
            [x0, y1, z0],
            [x0, y0, z1],
            [x1, y0, z1],
            [x1, y1, z1],
            [x0, y1, z1],
        ],
        dtype=np.float64,
    )
    faces = [
        (0, 1, 2),
        (0, 2, 3),
        (4, 6, 5),
        (4, 7, 6),
        (0, 4, 5),
        (0, 5, 1),
        (2, 6, 7),
        (2, 7, 3),
        (0, 3, 7),
        (0, 7, 4),
        (1, 5, 6),
        (1, 6, 2),
    ]
    return v[np.array(faces, dtype=np.int64)]


def _slope_tris(x_half: float, z0: float, y0: float, z1: float, y1: float) -> np.ndarray:
    """2 triangles forming a sloped plane from (z0, y0) to (z1, y1) across [-x_half, +x_half]."""
    p00 = [-x_half, y0, z0]
    p10 = [x_half, y0, z0]
    p11 = [x_half, y1, z1]
    p01 = [-x_half, y1, z1]
    return np.array([[p00, p10, p11], [p00, p11, p01]], dtype=np.float64)


class SyntheticRootHullTests(unittest.TestCase):
    def test_template_266_root_hull_constants_removed(self):
        self.assertFalse(hasattr(hg, "ROOT_HULL_266_PRIMS"))
        self.assertFalse(hasattr(hg, "ROOT_HULL_266_BOX"))

    def test_sedan_4box_silhouette_and_00bd5200_bounds(self):
        tub = _box_tris((-0.90, 0.16, -2.20), (0.90, 0.85, 2.25))
        roof = _box_tris((-0.65, 0.85, -0.70), (0.65, 1.35, 0.35))
        front = _slope_tris(0.65, 0.35, 1.35, 0.95, 0.85)
        rear = _slope_tris(0.65, -1.45, 0.85, -0.70, 1.35)
        tris = np.concatenate([tub, roof, front, rear], axis=0)
        roles = {"glassf": front.reshape(-1, 3), "hooda": _box_tris((-0.7, 0.6, 0.95), (0.7, 0.85, 2.1)).reshape(-1, 3)}

        spec = hull_mod.build_root_hull_from_shell(tris, roles, y_ground=0.0, ride_height=0.16)
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(len(spec.boxes), 4)
        self.assertAlmostEqual(spec.y_floor, 0.16, places=3)
        self.assertAlmostEqual(spec.y_belt, 0.85, places=3)
        self.assertAlmostEqual(spec.y_roof, 1.35, places=3)
        # Box 0 is the lower tub: largest half-diagonal, longest axis Z (008905C3).
        diags = [b.half_diagonal() for b in spec.boxes]
        self.assertEqual(int(np.argmax(diags)), 0)
        ex, ey, ez = spec.boxes[0].half_extents
        self.assertGreater(ez, max(ex, ey))
        # Packed PDL passes exact 00BD5200 prim 0 aggregate + radius check.
        pdl = hull_mod.pack_root_hull_pdl(spec)
        self.assertEqual(pdl[12], 5)
        self.assertEqual(len(pdl), 0x10 + 5 * 0x60)
        c0 = struct.unpack_from("<3f", pdl, 0x10 + 0x30)
        e0 = struct.unpack_from("<3f", pdl, 0x10 + 0x50)
        rad = struct.unpack_from("<f", pdl, 8)[0]
        self.assertAlmostEqual(rad, math.dist((0.0, 0.0, 0.0), e0), places=5)
        self.assertAlmostEqual(c0[1] - e0[1], 0.16, places=2)
        self.assertAlmostEqual(c0[1] + e0[1], 1.35, places=2)

    def test_pickup_auto_3box_vertical_cab_back(self):
        # Lower body + bed up to y=1.35, cab roof from z=-0.50 to +0.55 at y=1.90,
        # vertical cab back at z=-0.50, sloped windscreen to z=+1.25.
        tub = _box_tris((-1.00, 0.35, -2.80), (1.00, 1.35, 2.60))
        cab = _box_tris((-0.85, 1.35, -0.50), (0.85, 1.90, 0.55))
        ws = _slope_tris(0.85, 0.55, 1.90, 1.25, 1.35)
        tris = np.concatenate([tub, cab, ws], axis=0)
        roles = {"glassf": ws.reshape(-1, 3), "hooda": _box_tris((-0.8, 1.0, 1.25), (0.8, 1.35, 2.5)).reshape(-1, 3)}

        spec = hull_mod.build_root_hull_from_shell(tris, roles, y_ground=0.0, ride_height=0.35)
        assert spec is not None
        self.assertEqual(len(spec.boxes), 3)
        pitches = [round(math.degrees(b.pitch), 1) for b in spec.boxes]
        self.assertEqual(pitches[0], 0.0)
        self.assertEqual(pitches[1], 0.0)
        self.assertGreater(pitches[2], 20.0)

    def test_low_supercar_enforces_solid_119_3mm_ground_clearance(self):
        tub = _box_tris((-0.98, 0.05, -2.20), (0.98, 0.75, 2.30))
        roof = _box_tris((-0.65, 0.75, -0.40), (0.65, 1.12, 0.30))
        ws = _slope_tris(0.65, 0.30, 1.12, 1.05, 0.75)
        rear = _slope_tris(0.65, -1.90, 0.75, -0.40, 1.12)
        tris = np.concatenate([tub, roof, ws, rear], axis=0)
        roles = {"glassf": ws.reshape(-1, 3)}

        spec = hull_mod.build_root_hull_from_shell(tris, roles, y_ground=-0.70, ride_height=0.06)
        assert spec is not None
        self.assertGreaterEqual(spec.clearance, hull_mod.SOLID_MIN_CLEARANCE - 1e-6)
        self.assertGreaterEqual(spec.y_floor, -0.70 + hull_mod.SOLID_MIN_CLEARANCE - 1e-6)
        # No tilted box corner may dip below y_floor.
        for b in spec.boxes:
            lo, _ = b.aabb()
            self.assertGreaterEqual(lo[1], spec.y_floor - 1e-4)

    def test_open_top_roadster_bridges_windscreen_to_rollbar(self):
        tub = _box_tris((-0.85, 0.14, -2.00), (0.85, 0.84, 1.85))
        ws = _slope_tris(0.65, -0.20, 1.15, 0.10, 0.84)
        rollbar = _box_tris((-0.30, 0.84, -1.05), (0.30, 1.18, -0.90))
        tris = np.concatenate([tub, ws, rollbar], axis=0)
        roles = {"glassf": ws.reshape(-1, 3), "hooda": _box_tris((-0.5, 0.6, 0.2), (0.5, 0.84, 1.5)).reshape(-1, 3)}

        spec = hull_mod.build_root_hull_from_shell(tris, roles, y_ground=0.0, ride_height=0.14)
        assert spec is not None
        # Bridges open cockpit from rollbar (~-1.0) to windscreen (~-0.2) with positive front pitch.
        self.assertGreaterEqual(len(spec.boxes), 3)
        roof_candidates = [b for b in spec.boxes[1:] if abs(b.pitch) < 1e-3]
        self.assertTrue(roof_candidates)
        lo_r, hi_r = roof_candidates[0].aabb()
        self.assertLess(lo_r[2], -0.75)
        self.assertGreater(hi_r[2], -0.35)

    def test_welded_mirror_rejected_by_flank_z_span(self):
        # Solid lower flank at |x| = 0.88, plus narrow welded mirror stub protruding to |x| = 1.05
        # over only 0.12 m in Z (< MIN_FLANK_Z_SPAN = 0.35 m).
        tub = _box_tris((-0.88, 0.18, -2.10), (0.88, 0.92, 2.10))
        mirror_l = _box_tris((0.88, 0.82, 0.35), (1.05, 0.91, 0.47))
        mirror_r = _box_tris((-1.05, 0.82, 0.35), (-0.88, 0.91, 0.47))
        roof = _box_tris((-0.65, 0.92, -0.70), (0.65, 1.42, 0.30))
        tris = np.concatenate([tub, mirror_l, mirror_r, roof], axis=0)
        spec = hull_mod.build_root_hull_from_shell(tris, {}, y_ground=0.0, ride_height=0.18)
        assert spec is not None
        self.assertLess(spec.boxes[0].half_extents[0], 0.92)

    def test_replace_root_hull_handles_size_change_and_trailing_alt_collision(self):
        # Build a valid 4-box hierarchy via hierarchy_gen, then replace its 5-prim root
        # with a 4-prim (3-box) root and verify exact Tree round-trip + invariants.
        from tests.test_hierarchy_gen import _synthetic_layout

        layout = _synthetic_layout()
        gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=b"hull")
        h0 = upvh.parse(gen.upvh)
        old_len = struct.unpack_from("<I", gen.upvh, h0.pdl_offset + 0x10 + h0.records[0].collision)[0]
        self.assertEqual(old_len, 0x10 + 5 * 0x60)

        spec_3 = hull_mod.RootHullSpec(
            boxes=(
                hull_mod.HullBox(0.0, (0.0, 0.0, 0.0), (0.95, 0.45, 2.40)),
                hull_mod.HullBox(0.0, (0.0, 0.70, -0.10), (0.80, 0.25, 0.55)),
                hull_mod.HullBox(0.5, (0.0, 0.65, 0.75), (0.80, 0.18, 0.45)),
            ),
            y_floor=-0.45,
            y_belt=0.45,
            y_roof=0.95,
            body_box=layout.body_box,
            clearance=0.25,
        )
        pdl_3 = hull_mod.pack_root_hull_pdl(spec_3)
        self.assertEqual(len(pdl_3), 0x10 + 4 * 0x60)

        # Also attach a synthetic trailing model referenced by record +0x38 (like vanilla 273).
        tree0 = Tree.decode(gen.upvh)
        trailing = hg.make_box_pdl((0.1, 0.1, 0.1))
        tree0.trailing_models = (trailing,)
        trail_off = h0.records[0].collision + old_len
        rec_raw = bytearray(tree0.root.children[1].record.raw)
        struct.pack_into("<i", rec_raw, 0x38, trail_off)
        tree0.root.children[1].record = dataclasses.replace(tree0.root.children[1].record, raw=bytes(rec_raw))
        with_trail = tree0.encode(preserve_indices=True)

        replaced = hull_mod.replace_root_hull_in_upvh(with_trail, pdl_3)
        h1 = upvh.parse(replaced)
        self.assertEqual(h1.pdl_size, upvh.parse(with_trail).pdl_size - 0x60)
        self.assertEqual(upvh.read_alt_collision(h1.records[2].raw), trail_off - 0x60)
        self.assertEqual(Tree.decode(replaced).encode(preserve_indices=True), replaced)

    def test_can_replace_root_hull_guards_special_donor_roots(self):
        from tests.test_hierarchy_gen import _synthetic_layout

        gen = hg.generate_hierarchy(_synthetic_layout(), spool_id=304, uid_prefix=b"grd1")
        h = upvh.parse(gen.upvh)
        self.assertTrue(hull_mod.can_replace_root_hull(h, gen.upvh))

        # Flag bit 1 (trailer ramp) -> must NOT replace.
        ramp = bytearray(gen.upvh)
        at = h.pdl_offset + 0x10 + h.records[0].collision
        struct.pack_into("<I", ramp, at + 0x10 + 0x60 + 0x44, PDL_CAR_BOX_FLAGS | 0x20000)
        self.assertFalse(hull_mod.can_replace_root_hull(upvh.parse(bytes(ramp)), bytes(ramp)))

        # Cylinder root primitive (open-wheel) -> must NOT replace.
        cyl = bytearray(gen.upvh)
        cyl[at + 0x10 + 0x60 + 0x44] = PDL_SHAPE_CYLINDER
        self.assertFalse(hull_mod.can_replace_root_hull(upvh.parse(bytes(cyl)), bytes(cyl)))

        # Record +0x36 root-hull primitive link -> must NOT replace.
        linked = bytearray(gen.upvh)
        rec_off = upvh.HEADER_SIZE + 2 * upvh.RECORD_SIZE
        struct.pack_into("<h", linked, rec_off + 0x36, 0x60)
        struct.pack_into("<H", linked, rec_off + 0x3C, 1)
        self.assertFalse(hull_mod.can_replace_root_hull(upvh.parse(bytes(linked)), bytes(linked)))

    def test_y_ground_from_upvh_reads_wheel_cylinder_bottoms(self):
        from tests.test_hierarchy_gen import _synthetic_layout

        layout = _synthetic_layout()
        gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=b"ygrd")
        yg = hull_mod.y_ground_from_upvh(gen.upvh)
        self.assertIsNotNone(yg)
        assert yg is not None
        self.assertAlmostEqual(yg, -0.36 - 0.33, places=5)

    def test_thin_shell_between_10cm_and_20cm_above_floor_emits_single_box(self):
        # Shell spanning 0.15 m vertically above y_floor (0.10 < y_roof - y_floor < 0.20)
        # must emit a single non-degenerate tub with y_belt <= y_roof (never dy_cab < 0).
        tris = _box_tris((-0.90, 0.20, -2.00), (0.90, 0.35, 2.00))
        spec = hull_mod.build_root_hull_from_shell(tris, {}, y_ground=0.0, ride_height=0.20)
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(len(spec.boxes), 1)
        self.assertLessEqual(spec.y_belt, spec.y_roof)
        self.assertGreater(spec.boxes[0].half_extents[1], 0.0)
        pdl = hull_mod.pack_root_hull_pdl(spec)
        self.assertEqual(pdl[12], 1)

    def test_damage_plan_patch_upvh_replaces_root_hull_and_falls_back_on_ramps(self):
        from types import SimpleNamespace
        from unittest import mock

        from tests.test_hierarchy_gen import _synthetic_layout

        from dsfforza.convert.damage import DamageOptions, DamagePlan
        from dsfforza.convert.damage.core import Box

        # Build a 4-box (5-prim) donor UPVH via hierarchy_gen.
        layout = _synthetic_layout()
        gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=b"dpln")
        y_g = hull_mod.y_ground_from_upvh(gen.upvh)
        assert y_g is not None

        # Synthetic pickup car geometry (3-box) + an excluded tall dummy section to verify
        # exclude_box_sections forwarding through DamagePlan._patch_root_hull.
        def _fake_section(name: str, tris: np.ndarray, material: str = "carbody"):
            pts = tris.reshape(-1, 3)
            # Invert placed (-x, y+dy, -z+dz) -> raw (-x, y-dy, -z+dz) with dy=0, dz=0.
            raw = np.column_stack((-pts[:, 0], pts[:, 1], -pts[:, 2]))
            idx = np.arange(len(raw), dtype=np.int64).reshape(-1, 3)
            pool = SimpleNamespace(_raw=raw)
            sub = SimpleNamespace(lod=1, material=material, tri_array=lambda _i=idx: _i)
            return SimpleNamespace(name=name, subsections=[sub], vertices_for=lambda _s, _p=pool: _p)

        tub_t = _box_tris((-1.00, y_g + 0.35, -2.80), (1.00, y_g + 1.35, 2.60))
        cab_t = _box_tris((-0.85, y_g + 1.35, -0.50), (0.85, y_g + 1.90, 0.55))
        ws_t = _slope_tris(0.85, 0.55, y_g + 1.90, 1.25, y_g + 1.35)
        excluded_t = _box_tris((-0.50, y_g + 1.90, -0.40), (0.50, y_g + 3.50, 0.40))
        fake_car = SimpleNamespace(
            body=[
                _fake_section("body", np.concatenate([tub_t, cab_t], axis=0)),
                _fake_section("glassF", ws_t, material="carwindow"),
                _fake_section("extra_rack", excluded_t),
            ],
            folder=REPO,
        )
        fake_place = SimpleNamespace(dy=y_g + 0.35, dz=0.0)

        plan = object.__new__(DamagePlan)
        plan.opts = DamageOptions(hull=True)
        plan.car = fake_car
        plan.place = fake_place
        plan.boxes = {}
        plan.panels = {}
        plan.independent = None
        plan.report = {}
        plan._exclude_box_sections = frozenset({"extra_rack"})
        plan.full_field = SimpleNamespace(points=[(-1.0, -0.5, -2.2), (1.0, 0.7, 2.2)])
        plan.forza_hull_box = Box((-1.0, y_g + 0.35, -2.80), (1.0, y_g + 1.90, 2.60))

        with (
            mock.patch.object(hull_mod.carbin, "pool_arrays", side_effect=lambda pool: (pool._raw,)),
            mock.patch.object(DamagePlan, "_patch_markers", side_effect=lambda d, _r: d),
        ):
            # 1) Standard 0x900 4-box root -> replaced with 3-box pickup silhouette (size change).
            out, rep = plan.patch_upvh(gen.upvh)
            self.assertEqual(rep["hull"]["source"], "forza_silhouette")
            self.assertEqual(rep["hull"]["boxes"], 3)
            self.assertLess(rep["hull"]["y_roof"], y_g + 2.00)  # excluded rack ignored
            h_out = upvh.parse(out)
            root_at = h_out.pdl_offset + 0x10 + h_out.records[0].collision
            self.assertEqual(out[root_at + 12], 4)  # prim 0 + 3 active boxes
            self.assertEqual(Tree.decode(out).encode(preserve_indices=True), out)

            # 2) Special bit-1 trailer ramp root -> can_replace_root_hull is False -> donor_map fallback.
            ramp = bytearray(gen.upvh)
            h0 = upvh.parse(gen.upvh)
            at0 = h0.pdl_offset + 0x10 + h0.records[0].collision
            struct.pack_into("<I", ramp, at0 + 0x10 + 0x60 + 0x44, PDL_CAR_BOX_FLAGS | 0x20000)
            out_fb, rep_fb = plan.patch_upvh(bytes(ramp))
            self.assertEqual(rep_fb["hull"]["source"], "donor_map")
            h_fb = upvh.parse(out_fb)
            self.assertEqual(out_fb[h_fb.pdl_offset + 0x10 + h_fb.records[0].collision + 12], 5)


class CachedForzaRootHullTests(unittest.TestCase):
    def test_cached_archetypes_antennas_mirrors_pickups_and_roadsters(self):
        cache = REPO / "out" / "cache"
        if not cache.is_dir():
            self.skipTest("no cached Forza cars present")
        from dsfforza.convert.forza2dsf import Placement, car_dims, load_car

        # Columns: game, media name, allowed active box count range, max roof Y, max tub half-width.
        cases = [
            ("fh1", "FOR_GT_05", (4, 4), 1.15, 1.00),
            ("fh1", "FOR_F350SuperDuty_08", (3, 3), 2.06, 1.05),
            ("fm4", "DOD_RamSRT10_06", (3, 3), 1.92, 1.05),
            ("fm4", "PON_SolsticeGXP_09", (4, 4), 1.32, 0.94),
            ("fm4", "CHE_Spark_11", (3, 4), 1.60, 0.82),
            ("fm4", "CHE_BelAir_57", (4, 4), 1.56, 0.97),
            ("fh1", "FOR_FocusZX4_05", (4, 4), 1.52, 0.93),
            ("fm4", "SHE_Cobra427_65", (4, 4), 1.22, 0.90),
            ("fm4", "MER_300SLR_55", (3, 4), 1.15, 0.88),
            ("fm4", "AUD_2_R15TDI_09", (2, 4), 1.12, 1.02),
            ("fh1", "CHE_Express2500Cargo_05", (3, 4), 2.15, 1.05),
        ]
        for game, name, (min_b, max_b), max_roof, max_ex in cases:
            folder = cache / game / name
            if not folder.is_dir():
                continue
            with self.subTest(car=f"{game}/{name}"):
                car = load_car(folder, name)
                dims = car_dims(car, fit_arches=False)
                place = Placement(dy=dims.ride_height, dz=dims.mid_z)
                spec = hull_mod.build_root_hull(car, place, y_ground=0.0, ride_height=dims.ride_height)
                self.assertIsNotNone(spec)
                assert spec is not None
                self.assertGreaterEqual(len(spec.boxes), min_b)
                self.assertLessEqual(len(spec.boxes), max_b)
                self.assertLessEqual(spec.y_roof, max_roof)
                self.assertLessEqual(spec.boxes[0].half_extents[0], max_ex)
                self.assertGreaterEqual(spec.clearance, hull_mod.SOLID_MIN_CLEARANCE - 1e-6)
                # Box 0 strictly largest half-diagonal & longest axis Z.
                diags = [b.half_diagonal() for b in spec.boxes]
                self.assertEqual(int(np.argmax(diags)), 0)
                ex, ey, ez = spec.boxes[0].half_extents
                self.assertGreater(ez, max(ex, ey))
                # Packed PDL round-trips cleanly.
                pdl = hull_mod.pack_root_hull_pdl(spec)
                self.assertEqual(pdl[12], len(spec.boxes) + 1 if len(spec.boxes) > 1 else 1)
                self.assertEqual(pdl[0x10 + 0x44], PDL_SHAPE_BOX)


if __name__ == "__main__":
    unittest.main()
