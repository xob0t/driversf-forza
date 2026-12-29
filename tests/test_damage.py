"""Regression tests for src/dsfforza/convert/damage/ panel binding, on synthetic data (no game
or Forza files).

    uv run python tests/test_damage.py     # or every test: uv run python -m tests damage
"""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from dsfforza.convert import damage, forza2dsf
from dsfforza.convert.dsf_common import SHARED_EXTERIOR
from dsfforza.formats import carbin, upvh


def _plan(host_points: dict, records: dict) -> damage.DamagePlan:
    """A DamagePlan with only what panel lookup needs: host panels (pair ->
    role), a full-entry field with the given points per pair (crush (0.01, 0,
    -0.02) each), and a Forza car the size of the host."""
    plan = object.__new__(damage.DamagePlan)
    plan.panels = {pair: damage.Panel(pair, [], None, role) for pair, role in records.items()}
    plan.chassis = (0, 0)
    plan.swinging = set()
    plan.drawn = set()
    points, disp, pairs = [], [], []
    for pair, pts in host_points.items():
        for p in pts:
            points.append(p)
            disp.append((0.01, 0.0, -0.02))
            pairs.append(pair)
    box = damage.Box((-1.0, -0.5, -2.0), (1.0, 0.5, 2.0))
    f = damage.HostField(points, disp, pairs, box)
    for pair in host_points:
        ns = [n for n, q in enumerate(pairs) if q == pair]
        f.by_pair[pair] = damage.Grid([f.normalise(points[n]) for n in ns], ns)
    f.all_grid = damage.Grid([f.normalise(p) for p in points], list(range(len(points))))
    plan.full_field = plan.ext_field = f
    plan.forza_box = box
    plan.opts = damage.DamageOptions()
    return plan


MIRROR_LEFT = [(-0.85, 0.25, 0.0), (-0.8, 0.3, 0.05), (-0.9, 0.28, -0.05)]


class PanelBinding(unittest.TestCase):
    def test_lens_must_not_resize_a_collision_volume_spanning_both_ends(self):
        data = bytearray(128)
        record = SimpleNamespace(role=51, collision=16)
        struct.pack_into("<f", data, 32 + 0x10 + record.collision + 8, 2.0)
        shared = damage.DamagePlan._shared_lamp_body
        self.assertTrue(shared(record, data, 32, (-0.2, 0.4, 0.07)))
        self.assertFalse(shared(record, data, 32, (-0.2, 0.4, 2.1)))
        record.collision = -1
        self.assertFalse(shared(record, data, 32, (0, 0, 0)))
        record.collision = 16
        record.role = 38
        self.assertFalse(shared(record, data, 32, (0, 0, 0)))

    def test_shared_lamp_keeps_its_stock_transform_and_inertia(self):
        plan, *_ = self._lamp_plan()
        data = bytearray(0xB0 + 32)
        header = SimpleNamespace(offsets={"bodies": 0}, pdl_offset=0xB0)
        record = SimpleNamespace(role=51, collision=0, body=0)
        struct.pack_into("<4f", data, 0x40, 9, 8, 7, 6)
        struct.pack_into("<f", data, header.pdl_offset + 0x18, 2.0)
        before = bytes(data)
        entry = {}
        resize = plan._move_body(record, data, header, plan.forza_box, plan.forza_box, (2, 2, 2), False, entry)
        self.assertFalse(resize)
        self.assertTrue(entry["kept_stock_body"])
        self.assertEqual(data, before)

    def _lamp_plan(self):
        head, bumper = (13, 16), (5, 9)
        plan = _plan({bumper: [(0, 0, -2)]}, {head: 50, bumper: 36, (0, 0): 38})
        plan._assign, plan._members, plan.report = {}, {}, {}
        plan._host_cache = plan.independent = None
        plan.place = SimpleNamespace(dy=0, dz=0)
        plan._side_panel = lambda _roles, _centroid: head
        plan._nearest_pairs = lambda points, allowed, *_: [bumper if bumper in allowed else head] * len(points)
        return plan, head, bumper

    def test_tail_faces_in_headlight_glass_vote_with_rear_lenses(self):
        from tests.test_lights import _quad

        plan, head, bumper = self._lamp_plan()
        # A single reverse draw spans both ends on the Express. Forza -z is front.
        glass = _quad("glassLHL", "lights_gls_reverse_light", -0.6, -2)
        tail = _quad("glassLTL", "lights_gls_taillight2S", -0.6, 2)
        glass.lod_vertices.extend(tail.lod_vertices)
        reverse = glass.subsections[0]
        reverse.indices.extend([4, 5, 6, 6, 5, 7])
        marker = tail.subsections[0]
        marker.indices = [4, 5, 6]
        glass.subsections.append(marker)
        sections = [glass]
        plan.car = SimpleNamespace(body=sections)
        assigned = plan.assignment(sections, 1)
        self.assertEqual([assigned[id(reverse), k] for k in range(4)], [head, head, bumper, bumper])
        self.assertEqual(assigned[id(marker), 0], bumper)
        self.assertEqual(set(plan._members[id(sections), 1]), {head, bumper})
        self.assertEqual(sorted(plan.report["sections"]["1"]["glassLHL"].values()), [2, 3])

    def test_head_in_tail_section_also_identifies_its_front_cover(self):
        from tests.test_lights import _quad

        plan, head, bumper = self._lamp_plan()
        lamp = _quad("taillightR", "xenonhead", 0.6, -2)
        cover = _quad("glassRTL", "glass", 0.6, -2)
        # Without a head technique, a reflector ahead of the origin does
        # not identify a headlamp assembly (911 Turbo '82).
        other = _quad("taillightL", "textured_reflector", -0.6, -1)
        cover.lod_vertices.extend(_quad("glassRTL", "glass", 0.6, 2).lod_vertices)
        cover.subsections[0].indices.extend([4, 5, 6, 0, 4, 5])
        sections = [lamp, cover, other]
        plan.car = SimpleNamespace(body=sections)
        assigned = plan.assignment(sections, 1)
        self.assertEqual(assigned[id(lamp.subsections[0]), 0], head)
        self.assertEqual(assigned[id(other.subsections[0]), 0], bumper)
        # The last triangle straddles the origin and stays with the rear.
        self.assertEqual([assigned[id(cover.subsections[0]), k] for k in range(4)], [head, head, bumper, bumper])

    def test_mixed_glass_follows_both_front_sides_and_rear_majority_across_lods(self):
        from tests.test_lights import _quad

        plan, left, bumper = self._lamp_plan()
        right = (12, 15)
        plan.panels[right] = damage.Panel(right, [], None, 51)
        plan._side_panel = lambda _roles, centre: left if centre[0] > 0 else right
        mixed = _quad("glassLHL", "lights_gls_taillight2S", -0.6, 2)
        coarse = _quad("glassLHL", "glass", -0.6, -2)
        coarse.lod_vertices.extend(_quad("glassLHL", "glass", 0.6, -2).lod_vertices)
        mixed.lod_vertices.extend(coarse.lod_vertices)
        sub = coarse.subsections[0]
        sub.lod = 2
        sub.indices = [0, 1, 2, 4, 5, 6, 8, 9, 10, 0, 4, 5]
        mixed.subsections.append(sub)
        tail = _quad("glassRTL", "glass", 0.6, 2)
        tail.subsections[0].lod = 2
        plan.car = SimpleNamespace(body=[mixed, tail])
        # No host triangle in reach for the mixed rear fragment. Alone
        # it falls back to chassis, with the two stock rear votes it loses.
        plan._nearest_pairs = lambda points, *_: [None if p[0] > 0 else bumper for p in points]
        alone = plan.assignment([mixed], 2)
        self.assertEqual(alone[id(sub), 0], plan.chassis)
        together = plan.assignment(plan.car.body, 2)
        self.assertEqual([together[id(sub), k] for k in range(4)], [bumper, left, right, left])

    def _mixed_mount_plan(self):
        left, right = (14, 17), (13, 16)
        mirror_l, mirror_r = (12, 14), (10, 12)
        wing_l, f_bumper, f_struct, r_bumper = (16, 19), (17, 20), (0, 15), (23, 27)
        records = {
            (0, 0): 38,
            f_struct: 37,
            left: 50,
            right: 51,
            mirror_l: 40,
            mirror_r: 41,
            wing_l: 33,
            f_bumper: 35,
            r_bumper: 36,
        }
        host_pts = {
            (0, 0): [(0.0, 1.0, 1.0)],
            f_struct: [(0.0, 0.5, 2.0)],
            wing_l: [(0.8, 0.5, 1.0)],
            f_bumper: [(0.0, 0.0, 2.0)],
            r_bumper: [(0.0, 0.0, -2.0)],
        }
        plan = _plan(host_pts, records)
        plan._assign, plan._members, plan.report = {}, {}, {}
        plan._host_cache = plan.independent = None
        plan.place = SimpleNamespace(dy=0.0, dz=0.0)

        def side_panel(roles, centre):
            if 50 in roles:
                return left if centre[0] >= 0 else right
            if 40 in roles:
                return mirror_l if centre[0] >= 0 else mirror_r
            return None

        plan._side_panel = side_panel
        return plan, SimpleNamespace(
            left=left,
            right=right,
            mirror_l=mirror_l,
            mirror_r=mirror_r,
            wing_l=wing_l,
            f_bumper=f_bumper,
            f_struct=f_struct,
            r_bumper=r_bumper,
        )

    @staticmethod
    def _box_quad(x0, x1, y0, y1, z0, z1):
        """A quad in Forza space (negated x and z in DSF)."""
        return [(-x0, y0, -z0), (-x1, y0, -z1), (-x1, y1, -z1), (-x0, y1, -z0)]

    def test_mixed_mirror_and_cab_markers_separate_from_headlights(self):
        plan, p = self._mixed_mount_plan()
        # Body surfaces: front structure around the headlamp, chassis roof and flank.
        body = _quad_section(
            "body",
            [
                ("body", self._box_quad(0.6, 1.0, 0.3, 0.7, 2.4, 2.7)),  # front structure
                ("body", self._box_quad(-0.3, 0.3, 1.0, 1.0, 1.4, 1.6)),  # cab roof (chassis)
                ("body", self._box_quad(1.2, 1.2, -0.2, 0.1, 0.8, 1.2)),  # flank (chassis)
            ],
        )
        mirror_l = _quad_section("mirrorL", [("plastic2", self._box_quad(1.25, 1.35, 0.95, 1.1, 0.95, 1.1))])
        # Mixed taillightR holding: headlamp, mirror marker, centre cab marker (straddling x=0),
        # side marker, and rear tail lamp; plus coarse LOD 2 where mirrorL is absent.
        lamps = _quad_section(
            "taillightR",
            [
                ("hidhead", self._box_quad(0.7, 0.9, 0.4, 0.6, 2.5, 2.65)),
                ("indicator_left", self._box_quad(1.26, 1.31, 0.98, 1.05, 1.0, 1.06)),
                ("slorange", self._box_quad(-0.05, 0.05, 1.0, 1.04, 1.48, 1.52)),
                ("slorange", self._box_quad(1.2, 1.21, -0.1, 0.0, 0.95, 1.05)),
                ("taillight2S", self._box_quad(0.7, 0.9, 0.4, 0.6, -2.5, -2.4)),
            ],
        )
        # LOD 2 coarse mirror marker (mirrorL has no LOD 2)
        coarse_sub = carbin.SubSection("indicator_left", 2, 4, (0.0, 1.0, 0.0, 1.0), list(lamps.subsections[1].indices))
        lamps.subsections.append(coarse_sub)

        def vote(points, allowed, *_):
            out = []
            for pt in points:
                if p.r_bumper in allowed:
                    out.append(p.r_bumper)
                elif pt[2] > 2.0 and p.f_struct in allowed:
                    out.append(p.f_struct)
                else:
                    out.append(plan.chassis)
            return out

        plan._nearest_pairs = vote
        plan.car = SimpleNamespace(body=[body, mirror_l, lamps])
        a1 = plan.assignment(plan.car.body, 1)
        head_sub, mir_sub, roof_sub, side_sub, tail_sub = lamps.subsections[:5]
        self.assertEqual(a1[id(head_sub), 0], p.left)
        self.assertEqual(a1[id(mir_sub), 0], p.mirror_l)
        # Centre roof marker straddles x = 0 and stays wholly on chassis (not split across 50/51).
        self.assertEqual([a1[id(roof_sub), k] for k in range(2)], [plan.chassis, plan.chassis])
        self.assertEqual(a1[id(side_sub), 0], plan.chassis)
        self.assertEqual(a1[id(tail_sub), 0], p.r_bumper)
        # Coarse LOD 2 still resolves mirror marker to mirrorL using finest-LOD mounts.
        a2 = plan.assignment(plan.car.body, 2)
        self.assertEqual(a2[id(coarse_sub), 0], p.mirror_l)

    def test_mixed_bumper_wing_and_headlamp_overlap_rules(self):
        plan, p = self._mixed_mount_plan()
        body = _quad_section(
            "body",
            [
                ("body", self._box_quad(0.5, 0.9, 0.3, 0.7, 1.9, 2.3)),  # front structure near headlamp + nose fog
                ("body", self._box_quad(0.84, 0.86, 0.0, 0.1, 0.9, 1.1)),  # wing front +x
            ],
        )
        # Coarse LOD 2 body where the wing triangle switches to chassis
        coarse_body = carbin.SubSection("body", 2, 4, (0.0, 1.0, 0.0, 1.0), list(body.subsections[1].indices))
        body.subsections.append(coarse_body)
        bumper = _quad_section("bumperFa", [("body", self._box_quad(0.5, 0.7, -0.45, -0.3, 2.05, 2.2))])
        lamps = _quad_section(
            "taillightR",
            [
                ("hidhead", self._box_quad(0.55, 0.85, 0.35, 0.6, 1.95, 2.25)),  # main headlamp
                ("slinlorange", self._box_quad(0.65, 0.75, 0.42, 0.52, 2.05, 2.15)),  # disconnected bulb INSIDE head
                ("fogwhite", self._box_quad(0.55, 0.65, -0.4, -0.32, 2.1, 2.15)),  # bumper fog on bumperFa
                ("indicator_left", self._box_quad(0.85, 0.86, 0.02, 0.06, 0.96, 1.04)),  # wing side repeater
                ("fogwhite", self._box_quad(0.55, 0.65, 0.62, 0.68, 2.05, 2.15)),  # separate pod on front structure
            ],
        )
        coarse_wing_ind = carbin.SubSection(
            "indicator_left", 2, 4, (0.0, 1.0, 0.0, 1.0), list(lamps.subsections[3].indices)
        )
        lamps.subsections.append(coarse_wing_ind)
        lod_seen = []

        def vote(points, allowed, *_):
            lod_seen.append(len(points))
            out = []
            for pt in points:
                if pt[2] > 1.5 and p.f_struct in allowed:
                    out.append(p.f_struct)
                elif len(lod_seen) == 1 and p.wing_l in allowed:
                    out.append(p.wing_l)
                else:
                    out.append(plan.chassis)
            return out

        plan._nearest_pairs = vote
        plan.car = SimpleNamespace(body=[body, bumper, lamps])
        a1 = plan.assignment(plan.car.body, 1)
        head_sub, inner_sub, bfog_sub, wing_sub, sfog_sub = lamps.subsections[:5]
        self.assertEqual(a1[id(head_sub), 0], p.left)
        self.assertEqual(a1[id(inner_sub), 0], p.left)  # overlapping bulb stays on headlight
        self.assertEqual(a1[id(bfog_sub), 0], p.f_bumper)  # bumper fog -> front bumper
        self.assertEqual(a1[id(wing_sub), 0], p.wing_l)  # wing repeater -> wing front +x
        self.assertEqual(a1[id(sfog_sub), 0], p.left)  # front structure pod stays on headlight
        # Coarse LOD 2 wing repeater keeps finest-LOD mount (wing front +x) despite coarse body voting chassis.
        a2 = plan.assignment(plan.car.body, 2)
        self.assertEqual(a2[id(coarse_wing_ind), 0], p.wing_l)

    def test_rigid_panels_use_the_chassis_transform(self):
        # Doors and wings swing on vanilla cars (forceOpenPanels, crashes); a
        # converted door is a patch of the one-piece Forza skin, so it keeps
        # its damage index but takes the chassis' transform slot.
        plan = _plan({}, {(0, 0): 38, (8, 9): 32, (14, 16): 34, (17, 19): 4, (9, 10): 41})
        self.assertEqual(plan.bound((8, 9)), (0, 9))
        self.assertEqual(plan.bound((14, 16)), (0, 16))
        self.assertEqual(plan.bound((17, 19)), (17, 19))  # bonnet: swings, as vanilla
        self.assertEqual(plan.bound((9, 10)), (9, 10))  # mirror: detaches, as vanilla
        # A door that is a Forza part (its border the Forza shut line) swings.
        plan.swinging = {(8, 9)}
        self.assertEqual(plan.bound((8, 9)), (8, 9))
        self.assertEqual(plan.bound((14, 16)), (0, 16))

    def test_doors_take_whole_forza_parts(self):
        # Two components (vertex keys never shared between them): a door skin
        # (triangles 0-3) the host vote mostly calls door D, and the quarter
        # panel (4-7) the vote calls chassis C except one triangle at the
        # border it called D. The door keeps exactly its component.
        D, C = (8, 9), (0, 0)
        keys = [
            [("a", 0), ("a", 1), ("a", 2)],
            [("a", 1), ("a", 2), ("a", 3)],
            [("a", 2), ("a", 3), ("a", 4)],
            [("a", 3), ("a", 4), ("a", 5)],
            [("b", 0), ("b", 1), ("b", 2)],
            [("b", 1), ("b", 2), ("b", 3)],
            [("b", 2), ("b", 3), ("b", 4)],
            [("b", 3), ("b", 4), ("b", 5)],
        ]
        comps = damage.part_components(keys)
        self.assertEqual(len(set(comps)), 2)
        labels = [D, D, D, C, C, C, C, D]
        areas = [1.0] * 8
        clean, total = damage.part_stats(labels, areas, comps, {D})
        self.assertEqual(clean[D], 4.0)
        self.assertEqual(total[D], 4.0)
        self.assertEqual(damage.part_relabel(labels, areas, comps, {D}, C), [D, D, D, D, C, C, C, C])

    def test_side_part_never_takes_the_other_sides_record(self):
        # Host 278: a +x mirror record but no +x mirror vertices in its full
        # entry. The S2000's left mirror went onto the -x record with the right
        # one, and the pair came off as one body centred between them.
        plan = _plan({(0, 0): [(0.0, 0.0, 0.0)], (8, 10): MIRROR_LEFT}, {(0, 0): 38, (8, 10): 41, (11, 13): 40})
        self.assertEqual(plan._side_panel((40, 41), (0.85, 0.27, 0.0)), (11, 13))
        self.assertEqual(plan._side_panel((40, 41), (-0.85, 0.27, 0.0)), (8, 10))
        box = plan._host_box((11, 13))
        self.assertAlmostEqual(box.lo[0], 0.8)
        self.assertAlmostEqual(box.hi[0], 0.9)
        # No record on that side at all: None (the caller uses the chassis).
        plan = _plan({(0, 0): [(0.0, 0.0, 0.0)], (8, 10): MIRROR_LEFT}, {(0, 0): 38, (8, 10): 41})
        self.assertIsNone(plan._side_panel((40, 41), (0.85, 0.27, 0.0)))

    def test_centred_record_takes_both_sides(self):
        # A host twin exhaust spanning both sides (vanilla 278) keeps both.
        pipes = [(-0.45, -0.4, -1.9), (0.45, -0.4, -1.9), (0.0, -0.4, -1.9)]
        plan = _plan({(0, 0): [(0.0, 0.0, 0.0)], (2, 3): pipes}, {(0, 0): 38, (2, 3): 15})
        self.assertEqual(plan._side_panel((136, 15), (-0.45, -0.4, -1.9)), (2, 3))

    def test_borrowed_crush_is_mirrored(self):
        plan = _plan({(0, 0): [(0.0, 0.0, 0.0)], (8, 10): MIRROR_LEFT}, {(0, 0): 38, (8, 10): 41, (11, 13): 40})
        left = plan._disp(plan.full_field, (8, 10), (-0.85, 0.27, 0.0))
        right = plan._disp(plan.full_field, (11, 13), (0.85, 0.27, 0.0))
        self.assertAlmostEqual(left[0], 0.01)
        self.assertAlmostEqual(right[0], -0.01)
        self.assertAlmostEqual(right[2], left[2])


class LexanGlass(unittest.TestCase):
    def test_lexan_sections_follow_their_glass_names(self):
        # Race cars name their glazing lexan<suffix> (Joss JT1: lexanF, lexanR, lexanLF,
        # lexanLHL, ...). As body sections the JT1's windscreen was split between the
        # chassis and the crushing front structure, and lost a triangle (#411).
        rule = damage.host.section_rule
        for suffix in ("F", "R", "LF", "RF", "LR", "RR", "LM", "RM", "T", "LHL", "RHL", "LTL", "RTL"):
            self.assertEqual(rule("lexan" + suffix), rule("glass" + suffix), suffix)
        self.assertEqual(rule("lexanF"), ("glass", ("front",)))
        self.assertEqual(rule("glassT"), ("fixed", (38,)))
        self.assertEqual(rule("lexanT"), ("fixed", (38,)))
        for suffix in ("LF", "RF", "LM", "RM", "LR", "RR"):
            self.assertEqual(rule("glass" + suffix), ("majority", damage.host.DOORS + (38,)), suffix)
        self.assertEqual(damage.glass_name("lexanLF"), "glasslf")
        self.assertEqual(damage.glass_name("body"), "body")


def _quad_section(name: str, quads: list) -> carbin.Section:
    """A section with one subsection per (technique, four corners) quad (LOD 1)."""
    verts, subs = [], []
    for technique, corners in quads:
        base = len(verts)
        verts += [carbin.Vertex(p, (0.5, 0.5), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in corners]
        idx = [base, base + 1, base + 2, base, base + 2, base + 3]
        subs.append(carbin.SubSection(technique, 1, 4, (0.0, 1.0, 0.0, 1.0), idx))
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], subs)


class FenderStrips(unittest.TestCase):
    wing = (13, 15)
    chassis = (0, 0)

    def _fixture(self, *, split=False, gap=0.0, reverse=True, side=-1.0):
        import numpy as np

        from dsfforza.convert import fh4_backing
        from dsfforza.convert.damage.assign_map import _AssignMap
        from dsfforza.convert.dsf_common import Placement

        # Separate indices on the shared B-C edge, as at an FH4 UV split.
        a, b, c, d = [(-1, 0, 0), (-1, 0, 1), (-1, 1, 1), (-1, 1, 0)]
        e, f = (side, 0, 2), (side, 1, 2)
        strip = [(-1, 0, 1 + gap), e, f, (-1, 1, 1 + gap)]
        if not reverse:
            strip.reverse()
        body = _quad_section("body", [("body_fh4", [a, b, c, d]), ("body_fh4", strip)])
        paint, other = body.subsections
        paint.lod = other.lod = 3
        if not split:
            paint.indices.extend(other.indices)
            body.subsections.pop()
        body.subsections.append(carbin.SubSection("body_fh4", 1, 4, (), [0, 1, 2]))
        points = np.array([a, b, e, (-0.9, 0, 1)])
        piece = fh4_backing.Backing(
            3,
            points,
            points,
            np.array([[1, 0, 3], [2, 1, 3]]),
            (0, 0, 0),
            [(paint, 0), (other, 0) if split else (paint, 2)],
        )
        plan = _plan({}, {self.chassis: 38, self.wing: 33})
        plan.car = SimpleNamespace(scene=SimpleNamespace(exterior_backing=[piece]))
        plan._host_free_mesh = True
        plan._host_cache = None
        plan.place = Placement(0, 0)
        plan.swinging = {self.wing}
        out = _AssignMap()
        out.set_sub_labels(id(paint), [self.wing] * 2 + [self.chassis] * 2, 0, 2 if split else 4)
        if split:
            out.set_sub_uniform(id(other), self.chassis, 2)
        return plan, body, piece, out

    def _finish(self, plan, body, piece, out):
        self.assertIsNone(piece.owner(out))
        members = out.members_by_owner({id(sub): id(body) for sub in body.subsections})
        rep = {"body": {plan.label(self.wing): 2, plan.label(self.chassis): len(out) - 2}}
        plan._assign_cache_put([body], 3, out, members, rep)
        counts = {p: sum(v == p for v in out.values()) for p in set(out.values())}
        self.assertEqual(rep["body"], {plan.label(p): n for p, n in counts.items()})
        self.assertEqual(dict(members), {p: {id(body)} for p in counts})
        return piece.owner(out)

    def test_reversed_edge_moves_the_whole_strip(self):
        plan, body, piece, out = self._fixture()
        self.assertEqual(self._finish(plan, body, piece, out), self.wing)
        votes = out.box_votes[id(body.subsections[0])]
        self.assertEqual(votes[self.chassis].tolist(), [2, 3])
        self.assertEqual(votes[self.wing].tolist(), [0, 1])

    def test_shut_lines_and_ambiguous_skins_stay_split(self):
        for kwargs in ({"split": True}, {"gap": 1e-6}, {"reverse": False}, {"side": 1.0}):
            with self.subTest(**kwargs):
                self.assertIsNone(self._finish(*self._fixture(**kwargs)))
        plan, body, piece, out = self._fixture()
        plan.swinging.clear()
        self.assertIsNone(self._finish(plan, body, piece, out))

    def test_free_return_edge_at_fixed_trim_vetoes_reassignment(self):
        plan, body, piece, out = self._fixture()
        # A different draw spans E to the free corner of the lining.
        body.lod_vertices.append(carbin.Vertex((-0.9, 0, 1), (0, 0), (0, 0), (0, 1, 0)))
        trim = carbin.SubSection("dsf_trim_art", 3, 4, (), [5, 8, 3])
        body.subsections.append(trim)
        out.set_sub_uniform(id(trim), self.chassis, 1)
        self.assertIsNone(self._finish(plan, body, piece, out))


class ExposedVisible(unittest.TestCase):
    """split_exposed's zones say only that a trim lies under a cover or inward of a
    bumper skin. FER_355Challenge_95's black tail panel lies under the rear edge of
    its engine cover and drew the bay pictures between the tail lamps; a zone trim
    seen from outside the intact car keeps its trim."""

    def setUp(self):
        # A closed box under a bonnet (Forza space, +y up): side walls, a low rear wall,
        # a black panel closing the rest of the rear just inside the bonnet's edge, and
        # a frame inside the box.
        self.body = [
            _quad_section("hooda", [("body", [(-1, 1, -1), (1, 1, -1), (1, 1, 1), (-1, 1, 1)])]),
            _quad_section(
                "body",
                [
                    ("body", [(-1, 0, -1), (-1, 1, -1), (-1, 1, 1), (-1, 0, 1)]),
                    ("body", [(1, 0, -1), (1, 0, 1), (1, 1, 1), (1, 1, -1)]),
                    ("body", [(-1, 0, -1), (1, 0, -1), (1, 1, -1), (-1, 1, -1)]),
                    ("body", [(-1, 0, 1), (-1, 0.5, 1), (1, 0.5, 1), (1, 0, 1)]),
                    ("black", [(-1, 0.5, 0.98), (1, 0.5, 0.98), (1, 0.99, 0.98), (-1, 0.99, 0.98)]),
                    ("frame", [(-0.5, 0.3, -0.5), (-0.5, 0.3, 0.5), (0.5, 0.3, 0.5), (0.5, 0.3, -0.5)]),
                ],
            ),
        ]
        self.place = forza2dsf.Placement(dy=0.0, dz=0.0)

    @staticmethod
    def tags(body):
        return {sub.material: getattr(sub, "exposed", None) for s in body if s.name == "body" for sub in s.subsections}

    def test_seen_trim_keeps_its_trim(self):
        before = self.tags(damage.split_exposed(self.body, self.place, visible=False)[0])
        self.assertTrue(before["black"].startswith("bay"))
        self.assertTrue(before["frame"].startswith("bay"))
        body, report = damage.split_exposed(self.body, self.place)
        after = self.tags(body)
        self.assertIsNone(after["black"])  # the tail panel: seen from behind
        self.assertEqual(after["frame"], before["frame"])  # inside the box: still the bay's
        self.assertEqual(report["seen bay lod 1"], 2)

    def test_slatted_grille_backing_keeps_its_trim(self):
        # Like FM4:FER_512TR_91: a rear grille backing (z = 2.087, normal +z) behind 9 mm
        # horizontal slats spaced 29 mm apart (z = 2.09..2.18) under an overhanging trunk
        # (y = 0.57, z = 0.8..2.18). seen_from_outside's 2 cm depth buffer aliases the slats
        # into a wall; exact ray visibility sees through the 20 mm gaps while keeping the
        # genuine engine bay floor under the closed trunk.
        slats = []
        for k in range(7):
            y0 = 0.38 + k * 0.029
            y1 = y0 + 0.009
            slats.append(("matte_colors", [(-0.6, y0, 2.18), (0.6, y0, 2.18), (0.6, y1, 2.18), (-0.6, y1, 2.18)]))
            slats.append(("matte_colors", [(-0.6, y0, 2.09), (0.6, y0, 2.09), (0.6, y0, 2.18), (-0.6, y0, 2.18)]))
        body = [
            _quad_section(
                "trunk", [("body", [(-0.7, 0.57, 0.8), (0.7, 0.57, 0.8), (0.7, 0.57, 2.18), (-0.7, 0.57, 2.18)])]
            ),
            _quad_section(
                "body",
                [
                    # Side walls + front bulkhead enclosing the engine bay
                    ("body", [(-0.7, 0.2, 0.8), (-0.7, 0.57, 0.8), (-0.7, 0.57, 2.18), (-0.7, 0.2, 2.18)]),
                    ("body", [(0.7, 0.2, 0.8), (0.7, 0.2, 2.18), (0.7, 0.57, 2.18), (0.7, 0.57, 0.8)]),
                    ("body", [(-0.7, 0.2, 0.8), (0.7, 0.2, 0.8), (0.7, 0.57, 0.8), (-0.7, 0.57, 0.8)]),
                    # Grille backing: faces straight rear (+z in Forza) behind the slats
                    ("frame", [(-0.5, 0.38, 2.087), (0.5, 0.38, 2.087), (0.5, 0.567, 2.087), (-0.5, 0.567, 2.087)]),
                    # Genuine engine bay floor: faces straight up (+y) inside the closed bay
                    ("black", [(-0.5, 0.35, 1.0), (-0.5, 0.35, 1.8), (0.5, 0.35, 1.8), (0.5, 0.35, 1.0)]),
                    *slats,
                ],
            ),
        ]
        before = self.tags(damage.split_exposed(body, self.place, engine="mid", visible=False)[0])
        self.assertEqual(before["frame"], "bay-z")
        self.assertEqual(before["black"], "bay+y")
        after_body, _ = damage.split_exposed(body, self.place, engine="mid")
        after = self.tags(after_body)
        self.assertIsNone(after["frame"])  # visible through the open grille slats
        self.assertEqual(after["black"], "bay+y")  # hidden by trunk: keeps its bay tag

    def test_shared_trim_keeps_source_chart_across_damage_zones(self):
        from dsfforza.convert import decals

        floor = [(-0.5, 0.3, -0.5), (-0.5, 0.3, 0.5), (0.5, 0.3, 0.5), (0.5, 0.3, -0.5)]
        section = _quad_section("body", [("UnderCarriage", floor), ("black", floor), ("carbon_fiber", floor)])
        body = [self.body[0], section]
        # A synthetic vertex list lacks the quaternions the carbon shader needs.
        native = {"undercarriage", "black", "carbon_fiber"}
        ids = decals.shared_trim_ids(body, {1}, native)
        self.assertEqual(ids, {id(section.subsections[0])})
        self.assertFalse(decals.shared_trim_ids(body, {3}, native))
        self.assertFalse(decals.shared_trim_ids(body, {1}, set()))
        for engine, zone in (("front", "bay"), ("mid", "boot")):
            with self.subTest(engine=engine):
                before, _ = damage.split_exposed(body, self.place, engine=engine, visible=False)
                self.assertTrue(self.tags(before)["UnderCarriage"].startswith(zone))
                after, _ = damage.split_exposed(body, self.place, engine=engine, visible=False, shared_trim_ids=ids)
                self.assertIs(after[1].subsections[0], section.subsections[0])
                self.assertIsNone(self.tags(after)["UnderCarriage"])
                for tech in ("black", "carbon_fiber"):
                    self.assertTrue(self.tags(after)[tech].startswith(zone))

    def test_shared_trim_preserves_panel_reverse_and_rejects_bad_uv(self):
        from dsfforza.convert import decals

        panel = [(-1, 1, -1), (1, 1, -1), (1, 1, 1), (-1, 1, 1)]
        hood = _quad_section("hooda", [("body", panel), ("grille1_alpha", [panel[i] for i in (0, 3, 2, 1)])])
        original = hood.subsections[1]
        native = {"grille1_alpha"}
        ids = decals.shared_trim_ids([hood], {1}, native)
        fallback, _ = damage.split_exposed([hood], self.place)
        self.assertEqual(fallback[0].subsections[1].material, "dsf_inner")
        preserved, _ = damage.split_exposed([hood], self.place, shared_trim_ids=ids)
        self.assertIs(preserved[0].subsections[1], original)
        original.uv_transform = (float("nan"), 1.0, 0.0, 1.0)
        self.assertFalse(decals.shared_trim_ids([hood], {1}, native))

    def test_intact_floor_keeps_black_but_a_covered_face_keeps_projection(self):
        # Same downward-facing trim below a bonnet with and without a lower skin.
        def face(y):
            return [(-0.5, y, -0.5), (0.5, y, -0.5), (0.5, y, 0.5), (-0.5, y, 0.5)]

        walls = self.body[1]
        walls.subsections = walls.subsections[:-1]  # retain all five walls, remove the internal frame
        body = [*self.body, _quad_section("body", [("black", face(0.3))])]
        before, _ = damage.split_exposed(body, self.place)
        self.assertEqual(self.tags(before)["black"], "bay-y")
        visible, _ = damage.split_exposed(body, self.place, native_floor={"black"})
        self.assertIsNone(self.tags(visible)["black"])
        body.append(_quad_section("floor", [("body", face(0.0))]))
        hidden, _ = damage.split_exposed(body, self.place, native_floor={"black"})
        self.assertEqual(self.tags(hidden)["black"], "bay-y")

    def test_bumper_and_exhaust_excluded_from_bay(self):
        body = [
            _quad_section("hooda", [("body", [(-1, 1, -1), (1, 1, -1), (1, 1, 1), (-1, 1, 1)])]),
            _quad_section(
                "bumperFa", [("frame", [(-0.5, 0.3, -0.5), (-0.5, 0.3, 0.5), (0.5, 0.3, 0.5), (0.5, 0.3, -0.5)])]
            ),
            _quad_section(
                "exhaustLa", [("bottom", [(-0.5, 0.3, -0.5), (-0.5, 0.3, 0.5), (0.5, 0.3, 0.5), (0.5, 0.3, -0.5)])]
            ),
        ]
        out, _ = damage.split_exposed(body, self.place, visible=False)
        for sec in out:
            if sec.name in ("bumperFa", "exhaustLa"):
                for sub in sec.subsections:
                    self.assertIsNone(getattr(sub, "exposed", None))

    def test_unoccluded_panel_and_behind_bumper_reassignment(self):
        # Under trunk: (a) a trim behind a fixed body grille sheet (not occluded by trunk or
        # bumperR) keeps its trim; (b) a lower rear wall occluded only by bumperRa (not trunk)
        # reassigns from bay to rear instead of drawing engine-bay textures.
        body = [
            _quad_section("trunk", [("body", [(-0.8, 0.8, 0.8), (0.8, 0.8, 0.8), (0.8, 0.8, 2.2), (-0.8, 0.8, 2.2)])]),
            _quad_section(
                "bumperRa",
                [
                    ("body", [(-0.8, 0.1, 2.2), (0.8, 0.1, 2.2), (0.8, 0.4, 2.2), (-0.8, 0.4, 2.2)]),
                    ("body", [(-0.8, 0.4, 2.04), (-0.8, 0.4, 2.2), (0.8, 0.4, 2.2), (0.8, 0.4, 2.04)]),
                ],
            ),
            _quad_section(
                "body",
                [
                    # Side walls + front wall
                    ("body", [(-0.8, 0.1, 0.8), (-0.8, 0.8, 0.8), (-0.8, 0.8, 2.2), (-0.8, 0.1, 2.2)]),
                    ("body", [(0.8, 0.1, 0.8), (0.8, 0.1, 2.2), (0.8, 0.8, 2.2), (0.8, 0.8, 0.8)]),
                    ("body", [(-0.8, 0.1, 0.8), (0.8, 0.1, 0.8), (0.8, 0.8, 0.8), (-0.8, 0.8, 0.8)]),
                    # Fixed grille sheet covering y = 0.4..0.78 at z = 2.15, sealed at the top
                    ("grille1", [(-0.8, 0.4, 2.15), (0.8, 0.4, 2.15), (0.8, 0.78, 2.15), (-0.8, 0.78, 2.15)]),
                    ("body", [(-0.8, 0.78, 2.04), (-0.8, 0.78, 2.16), (0.8, 0.78, 2.16), (0.8, 0.78, 2.04)]),
                    # Backing behind the fixed grille sheet (z = 2.05, y = 0.45..0.75, facing +z)
                    ("black", [(-0.6, 0.45, 2.05), (0.6, 0.45, 2.05), (0.6, 0.75, 2.05), (-0.6, 0.75, 2.05)]),
                    # Lower rear panel behind bumperRa (z = 2.05, y = 0.15..0.35, facing +z)
                    ("frame", [(-0.6, 0.15, 2.05), (0.6, 0.15, 2.05), (0.6, 0.35, 2.05), (-0.6, 0.35, 2.05)]),
                ],
            ),
        ]
        out, _ = damage.split_exposed(body, self.place, engine="mid")
        tags = self.tags(out)
        self.assertIsNone(tags["black"])  # blocked only by fixed grille1, not trunk or bumperRa
        self.assertEqual(tags["frame"], "rear-z")  # hidden by bumperRa, reassigned from bay to rear

    def test_native_bay_not_retagged_to_bay_by_ray_occlusion(self):
        # Issue #1061: a native_bay trim triangle that initially wins a non-bay zone
        # (front bumper) in zone_votes, but whose true ray occluder is the hood (bay),
        # must drop its zone tag rather than being retagged to "bay" and losing UV0.
        body = [
            # Hood covers z = -1.8..-0.6 at y = 0.8 (Forza -z is front -> DSF +z = +0.6..+1.8).
            _quad_section(
                "hooda", [("body", [(-0.8, 0.8, -1.8), (-0.8, 0.8, -0.6), (0.8, 0.8, -0.6), (0.8, 0.8, -1.8)])]
            ),
            # Front bumper spans z = -2.2..-1.9 at y = 0.1..0.78 (front face at z = -2.2, DSF z = +2.2).
            _quad_section(
                "bumperFa", [("body", [(-0.8, 0.1, -2.2), (0.8, 0.1, -2.2), (0.8, 0.78, -2.2), (-0.8, 0.78, -2.2)])]
            ),
            _quad_section(
                "body",
                [
                    # Side walls, rear wall, front inner wall (z = -2.10), and nose header (z = -2.2..-1.8).
                    ("body", [(-0.8, 0.1, -2.2), (-0.8, 0.8, -2.2), (-0.8, 0.8, -0.6), (-0.8, 0.1, -0.6)]),
                    ("body", [(0.8, 0.1, -2.2), (0.8, 0.1, -0.6), (0.8, 0.8, -0.6), (0.8, 0.8, -2.2)]),
                    ("body", [(-0.8, 0.1, -0.6), (0.8, 0.1, -0.6), (0.8, 0.8, -0.6), (-0.8, 0.8, -0.6)]),
                    ("body", [(-0.8, 0.1, -2.10), (0.8, 0.1, -2.10), (0.8, 0.8, -2.10), (-0.8, 0.8, -2.10)]),
                    ("body", [(-0.8, 0.8, -2.2), (-0.8, 0.8, -1.8), (0.8, 0.8, -1.8), (0.8, 0.8, -2.2)]),
                    # Upward-facing engine-bay frame shelf spanning z = -2.05..-1.65 at y = 0.5:
                    # - in zone_votes: z in [-2.05, -1.8) is only under front bumper (behind z = -2.2),
                    #   while z in [-1.8, -1.65] is under BOTH hood (priority 0 -> bay) and front bumper,
                    #   so "front" gets > 50% of sample votes and wins initial zone_votes;
                    # - in ray occlusion: facing straight +y, rays hit hooda ("bay"), NOT bumperFa.
                    ("frame", [(-0.5, 0.5, -2.05), (-0.5, 0.5, -1.65), (0.5, 0.5, -1.65), (0.5, 0.5, -2.05)]),
                ],
            ),
        ]
        # Without native_bay, the triangle is retagged from "front" to "bay+y" by ray occlusion.
        no_native, _ = damage.split_exposed(body, self.place, engine="front", native_bay=())
        self.assertEqual(self.tags(no_native)["frame"], "bay+y")
        # With native_bay containing "frame" (case-insensitively), it must keep its native UV0.
        for nb in ({"frame"}, {"Frame"}):
            with_native, _ = damage.split_exposed(body, self.place, engine="front", native_bay=nb)
            self.assertIsNone(self.tags(with_native)["frame"])

    def test_retag_or_drop_by_rays_equal_dot_straddling_face(self):
        from collections import defaultdict

        import numpy as np

        from dsfforza.convert.damage import exposed

        zones = exposed.EXPOSED_ZONES
        tri = [(0.0, 0.5, 0.0), (0.0, 0.5, 0.2), (0.2, 0.5, 0.2)]
        items = [
            ((0, 0), 0, tri, "bay+y"),  # equal dot on voted zone: must drop
            ((0, 0), 1, tri, "bay+y"),  # strictly smaller miss_d on voted zone: must keep
            ((0, 0), 2, tri, "front+y"),  # equal dot on another covering zone (bay): must drop
        ]
        best_miss = np.array([0.8, 0.79, 0.8], dtype=np.float64)
        best_panel = np.array(
            [
                [0.8, 0.0, 0.0, 0.0],
                [0.8, 0.0, 0.0, 0.0],
                [0.8, 0.0, 0.0, 0.0],
            ],
            dtype=np.float64,
        )
        # Provide a zone map covering tri under "bay" so item 2 would retag if <= were used.
        maps = {(1, "bay"): {(kx, kz): -1.0 for kx in range(-4, 4) for kz in range(-4, 4)}}
        out: dict = defaultdict(set)
        retagged: dict = defaultdict(dict)
        exposed._retag_or_drop_by_rays(
            items, [0, 1, 2], best_miss, best_panel, 1, zones, maps, self.place, out, retagged
        )
        self.assertEqual(out[(0, 0)], {0, 2})
        self.assertEqual(dict(retagged), {})

    def test_black_glass_frit_excluded_from_zone_tagging(self):
        # Glass ceramic frit (`black_glass*`) under a bonnet/boot overhang is glazing,
        # not inner chassis structure, and must not receive zone subframe projection.
        body = [
            _quad_section("hooda", [("body", [(-1, 1, -1), (1, 1, -1), (1, 1, 1), (-1, 1, 1)])]),
            _quad_section(
                "body",
                [
                    ("black_glass", [(-0.5, 0.3, -0.5), (0.5, 0.3, -0.5), (0.5, 0.3, 0.5), (-0.5, 0.3, 0.5)]),
                    (
                        "black_glass_breakable",
                        [(-0.5, 0.4, -0.5), (0.5, 0.4, -0.5), (0.5, 0.4, 0.5), (-0.5, 0.4, 0.5)],
                    ),
                    ("frame", [(-0.5, 0.2, -0.5), (-0.5, 0.2, 0.5), (0.5, 0.2, 0.5), (0.5, 0.2, -0.5)]),
                ],
            ),
        ]
        out, _ = damage.split_exposed(body, self.place, visible=False)
        tags = self.tags(out)
        self.assertIsNone(tags["black_glass"])
        self.assertIsNone(tags["black_glass_breakable"])
        self.assertEqual(tags["frame"], "bay+y")


def _record(
    type_: int, role: int, subtree: int, slot: int = -1, model: int = -1, flags: int = 0, hinge: int = -1, pops=(0, 0)
) -> bytes:
    rec = bytearray(upvh.RECORD_SIZE)
    rec[:8] = upvh.NONE_UID
    struct.pack_into("<HHH", rec, 0x08, type_, role, flags)
    struct.pack_into("<H", rec, 0x14, subtree)
    struct.pack_into("<HH", rec, 0x16, *pops)
    struct.pack_into("<hhh", rec, 0x1A, -1, hinge, -1)
    struct.pack_into("<h", rec, 0x2A, model)
    struct.pack_into("<h", rec, 0x34, slot)
    return bytes(rec)


TAIL = struct.pack("<4f", 1.0, 2.0, 3.0, 4.0)  # a table after the records, to check it stays


def _hierarchy() -> bytes:
    """Like host 182's front: root, chassis part (slot 0), the -x door (slot 6) with its
    mirror (slot 7, with a marker) and a door marker, then the bonnet (slot 8). +0x0C
    as host 182's: bit 0 on the records with part children."""
    records = [
        _record(4, 0, 7, flags=23),
        _record(1, 38, 6, 0, 0, 7),
        _record(1, 32, 4, 6, 7, 5),
        _record(1, 41, 2, 7, 8, 4),
        _record(3, 73, 1),
        _record(3, 67, 1),
        _record(1, 4, 1, 8, 9, 0),
    ]
    head = bytearray(upvh.HEADER_SIZE)
    head[:4] = b"AWHF"
    struct.pack_into("<6I", head, 4, 0, 0, 26, len(records), 1, 0)
    head[0x2D] = 1  # mirrors
    return bytes(head) + b"".join(records) + TAIL


def _flags(data: bytes) -> list:
    return [struct.unpack_from("<H", r.raw, 0x0C)[0] for r in upvh.parse(data).records]


def _tree(data: bytes) -> list:
    h = upvh.parse(data)
    par = damage._parents(h)
    return [(r.role, h.records[par[r.index]].role if par[r.index] is not None else None) for r in h.records]


class SpoilerAnimation(unittest.TestCase):
    def setUp(self):
        # Like the MP4-12C, two other parts share the table with the spoiler.
        head = bytearray(upvh.HEADER_SIZE)
        head[:4] = b"AWHF"
        struct.pack_into("<6I", head, 4, 0, 0, 26, 3, 1, 0)
        struct.pack_into("<H", head, 0x26, 24)
        struct.pack_into("<H", head, 0x2E, 6)
        records = bytearray()
        for i, role in enumerate((0, 0, 124)):
            rec = bytearray(_record(1, role, 1, i, i, hinge=i))
            rec[0x28:0x2A] = bytes((2 * i, 2))
            records.extend(rec)
        self.data = bytes(head + records) + TAIL * 30
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "carattribs.xml"
        self.plan = _plan({}, {})
        self.plan.car = SimpleNamespace(folder=self.path.parent)
        self.plan.boxes = {}
        self.plan.report = {}

    def test_fixed_lid_keeps_damage_and_other_tracks(self):
        self.path.write_text(
            '<CarAttributes><Animations><Animation triggerName="openwing" rootbone="wing"/>'
            '<animation rootbone="headlight" inrace="1"/></Animations></CarAttributes>'
        )
        out, _ = self.plan.patch_upvh(self.data)
        expected = bytearray(self.data)
        at = upvh.HEADER_SIZE + 2 * upvh.RECORD_SIZE + 0x28
        expected[at : at + 2] = b"\xff\x00"
        self.assertEqual(out, expected)
        self.assertEqual(self.plan.patch_upvh(out)[0], out)

    def test_fm4_without_animations_element_is_fixed(self):
        self.path.write_text("<CarAttributes><General/></CarAttributes>")
        out, _ = self.plan.patch_upvh(self.data)
        self.assertEqual(upvh.parse(out).records[-1].raw[0x28:0x2A], b"\xff\x00")

    def test_in_race_wing_keeps_donor_motion(self):
        for tag, bone, enabled in (("animation", "root_winga_LOD0", "1"), ("Animation", "wing", "true")):
            with self.subTest(bone=bone):
                self.path.write_text(
                    f'<CarAttributes><Animations><{tag} rootbone="{bone}" inrace="{enabled}" '
                    'triggerName="Off_to_Downforce1"/></Animations></CarAttributes>'
                )
                self.assertEqual(self.plan.patch_upvh(self.data)[0], self.data)

    def test_unknown_articulation_keeps_donor_motion(self):
        self.assertEqual(self.plan.patch_upvh(self.data)[0], self.data)
        self.path.write_text("<CarAttributes>")
        self.assertEqual(self.plan.patch_upvh(self.data)[0], self.data)


class MirrorMount(unittest.TestCase):
    def test_move_subtree_keeps_the_slot_order(self):
        data = _hierarchy()
        out = damage.move_subtree(data, 3, 1)  # the mirror under the chassis
        self.assertEqual(_tree(out), [(0, None), (38, 0), (32, 38), (67, 32), (41, 38), (73, 41), (4, 38)])
        h = upvh.parse(out)
        self.assertEqual([r.subtree for r in h.records], [7, 6, 2, 1, 2, 1, 1])
        self.assertEqual([r.slot for r in h.records if r.type == 1], [0, 6, 7, 8])
        self.assertTrue(out.endswith(TAIL) and len(out) == len(data))
        self.assertEqual(_flags(out), [23, 7, 4, 0, 4, 0, 0])  # the door has no part child left
        # Under the bonnet (slot 8, after the mirror's 7) the slots can't stay in record order.
        self.assertIsNone(damage.move_subtree(data, 3, 6))
        with self.assertRaises(ValueError):
            damage.move_subtree(data, 2, 3)  # into its own subtree

    def test_mirror_follows_what_it_is_mounted_on(self):
        records = {(0, 0): 38, (6, 7): 32, (7, 8): 41, (8, 9): 4}
        plan = _plan({}, records)
        door = [(-0.9, y / 10, z / 10) for y in range(-3, 4) for z in range(-8, 5)]
        sail = [(-0.75, 0.3, 0.12), (-0.75, 0.35, 0.15)]  # the A-pillar: the chassis
        mirror = [(-0.76, 0.3, 0.12), (-0.91, 0.31, 0.1), (-1.0, 0.3, 0.08)]
        plan.boxes = {(0, 0): sail, (6, 7): door, (7, 8): mirror, (8, 9): [(0.0, 0.2, 1.2)]}
        self.assertEqual(plan._mirror_mount((7, 8)), (0, 0))
        out, report = plan._remount_mirrors(_hierarchy())
        self.assertEqual(_tree(out)[3:5], [(67, 32), (41, 38)])
        self.assertEqual(
            report["7,8 mirror -x"],
            {"mount": "0,0 chassis", "from": "door front -x", "to": "chassis"},
        )
        # On a door that swings (a Forza part) it stays under the door, as vanilla.
        plan.boxes[(0, 0)] = [(0.0, 0.0, 0.0)]
        plan.swinging = {(6, 7)}
        self.assertEqual(plan._mirror_mount((7, 8)), (6, 7))
        self.assertEqual(plan._remount_mirrors(_hierarchy()), (_hierarchy(), {}))
        # On a door held shut (drawn through the chassis' slot) it goes under the chassis.
        plan.swinging = set()
        self.assertEqual(_tree(plan._remount_mirrors(_hierarchy())[0])[4], (41, 38))
        # On the bonnet, which can't take it in slot order: under the chassis, not the door.
        plan.boxes[(8, 9)] = [(-0.92, 0.31, 0.1)]
        self.assertEqual(plan._mirror_mount((7, 8)), (8, 9))
        out, report = plan._remount_mirrors(_hierarchy())
        self.assertEqual(_tree(out)[4], (41, 38))
        self.assertEqual(report["7,8 mirror -x"]["to"], "chassis")

    def test_mirrors_leave_a_shared_parent_in_turn(self):
        # As on the DBR9's host: both mirrors under the bonnet (slot 5); each is on the body.
        records = [
            _record(4, 0, 6, flags=23),
            _record(1, 38, 5, 0, 0, 7),
            _record(1, 4, 3, 5, 5, 1),
            _record(1, 41, 1, 6, 6, 4),
            _record(1, 40, 1, 7, 7, 4),
            _record(1, 36, 1, 8, 8, 0),
        ]
        head = bytearray(upvh.HEADER_SIZE)
        head[:4] = b"AWHF"
        struct.pack_into("<6I", head, 4, 0, 0, 26, len(records), 1, 0)
        head[0x2D] = 1  # mirrors
        data = bytes(head) + b"".join(records) + TAIL
        self.assertIsNone(damage.move_subtree(data, 3, 1))  # -x first: +x is still in the way
        plan = _plan({}, {(0, 0): 38, (5, 5): 4, (6, 6): 41, (7, 7): 40, (8, 8): 36})
        plan.boxes = {
            (0, 0): [(-0.8, 0.3, 0.1), (0.8, 0.3, 0.1)],
            (5, 5): [(0.0, 0.2, 1.2)],
            (6, 6): [(-0.81, 0.3, 0.1)],
            (7, 7): [(0.81, 0.3, 0.1)],
            (8, 8): [(0.0, 0.0, -2.0)],
        }
        out, report = plan._remount_mirrors(data)
        self.assertEqual(_tree(out), [(0, None), (38, 0), (4, 38), (41, 38), (40, 38), (36, 38)])
        self.assertEqual(_flags(out), [23, 7, 0, 4, 4, 0])
        self.assertEqual(sorted(report), ["6,6 mirror -x", "7,7 mirror +x"])

    @staticmethod
    def _door_with_glass(glass_slot: int) -> bytes:
        """As on the DB9's host 133: the -x door holds its mirror (with a marker), a door
        marker and the door glass (no slot of its own there); then the +x door."""
        door, mirror = (8, 9) if glass_slot < 0 else (7, 8)
        records = [
            _record(4, 0, 8, flags=23),
            _record(1, 38, 7, 0, 0, 7),
            _record(1, 32, 5, door, 10, 5),
            _record(1, 41, 2, mirror, 11, 4),
            _record(3, 73, 1),
            _record(3, 67, 1),
            _record(1, 8, 1, glass_slot, 12, 0),
            _record(1, 31, 1, 10, 13, 0),
        ]
        head = bytearray(upvh.HEADER_SIZE)
        head[:4] = b"AWHF"
        struct.pack_into("<6I", head, 4, 0, 0, 26, len(records), 1, 0)
        head[0x2D] = 1  # mirrors
        return bytes(head) + b"".join(records) + TAIL

    def test_door_glass_after_the_mirror_leaves_first(self):
        # Door slot 8 / index 10, mirror 9 / 11, glass index 12, +x door 10 / 13: alone, the
        # mirror has no place under the chassis that keeps both orders (issue #193).
        data = self._door_with_glass(-1)
        self.assertIsNone(damage.move_subtree(data, 3, 1))
        plan = _plan({}, {(0, 0): 38, (8, 10): 32, (9, 11): 41, (0, 12): 8, (10, 13): 31})
        plan.boxes = {(0, 0): [(-0.75, 0.3, 0.12)], (8, 10): [(-0.9, 0.0, 0.0)], (9, 11): [(-0.76, 0.3, 0.12)]}
        out, report = plan._remount_mirrors(data)
        # The glass, then the mirror between the door and it; the door marker stays.
        self.assertEqual(_tree(out), [(0, None), (38, 0), (32, 38), (67, 32), (41, 38), (73, 41), (8, 38), (31, 38)])
        h = upvh.parse(out)
        self.assertEqual(
            [(r.slot, r.model) for r in h.records if r.type == 1][1:], [(8, 10), (9, 11), (-1, 12), (10, 13)]
        )
        self.assertEqual(_flags(out)[2], 4)  # the door has no part child left
        fields = damage._tree_fields([r.raw for r in h.records])
        self.assertEqual([damage._read_tree_fields(r.raw) for r in h.records], fields)
        self.assertEqual(report["9,11 mirror -x"]["with"], ["0,12 glass"])

    def test_door_glass_drawn_through_its_slot_stays(self):
        # Glass with a slot of its own (9) that draws a panel stays on the door, and so
        # does the mirror; with nothing drawn through it, both leave as above.
        data = self._door_with_glass(9)
        plan = _plan({}, {(0, 0): 38, (7, 10): 32, (8, 11): 41, (9, 12): 8, (10, 13): 31})
        plan.boxes = {(0, 0): [(-0.75, 0.3, 0.12)], (8, 11): [(-0.76, 0.3, 0.12)]}
        plan.drawn = {(9, 12)}
        out, report = plan._remount_mirrors(data)
        self.assertEqual(out, data)
        self.assertEqual(report["8,11 mirror -x"], {"mount": "0,0 chassis", "kept": "host parent"})
        plan.drawn = set()
        out, report = plan._remount_mirrors(data)
        self.assertEqual(_tree(out)[4:7], [(41, 38), (73, 41), (8, 38)])
        self.assertEqual(report["8,11 mirror -x"]["with"], ["9,12 glass"])

    def test_moved_records_get_vanilla_pop_counts(self):
        # Host 182's +x door: door (hinge), its marker, then its mirror and the mirror's
        # marker, which ends the door's subtree and so pops the door's hinge (+0x16/+0x18
        # = 1, 1). Moved under the chassis, the door's marker ends it instead (as on 197).
        records = [
            _record(4, 0, 7, flags=23),
            _record(1, 38, 6, 0, 0, 7),
            _record(1, 31, 4, 8, 9, 5, hinge=8, pops=(0, 1)),
            _record(3, 65, 1),
            _record(1, 40, 2, 9, 10, 4, pops=(0, 1)),
            _record(3, 74, 1, pops=(1, 1)),
            _record(3, 86, 1),
        ]
        head = bytearray(upvh.HEADER_SIZE)
        head[:4] = b"AWHF"
        struct.pack_into("<6I", head, 4, 0, 0, 26, len(records), 1, 0)
        head[0x2D] = 1  # mirrors
        data = bytes(head) + b"".join(records) + TAIL
        out = damage.move_subtree(data, 4, 1)
        h = upvh.parse(out)
        self.assertEqual(_tree(out), [(0, None), (38, 0), (31, 38), (65, 31), (40, 38), (74, 40), (86, 38)])
        self.assertEqual(
            [struct.unpack_from("<HH", r.raw, 0x16) for r in h.records][2:6], [(0, 1), (1, 1), (0, 0), (0, 0)]
        )
        self.assertEqual(_flags(out)[2], 4)
        fields = damage._tree_fields([r.raw for r in h.records])
        self.assertEqual([damage._read_tree_fields(r.raw) for r in h.records], fields)

    def test_move_subtree_skips_leading_lights_and_gauges(self):
        # Issue #1059: like Van 02 rec 44 -> rec 40 and Truck 01 rec 45 -> rec 40, moving a
        # type-1 subtree under a parent with leading type-17 lights (or type-18 gauges)
        # must insert after them so upvh_writer.Tree.decode stays valid.
        from dsfforza.formats.upvh_writer import Tree

        root = _w_node(4, 0, collision_tag=100)
        chassis = _w_node(1, 38, 0, 0, collision_tag=1, bodies=_body_bytes(1))
        hl = _w_node(1, 51, 1, 1, collision_tag=2, bodies=_body_bytes(2))
        hl.children.append(_w_node(17, 0, lights=struct.pack("<10II5I", *([0] * 16))))
        mirror = _w_node(1, 40, 2, 2, collision_tag=3, bodies=_body_bytes(3), mirrors=_mirror_bytes(0.8))
        gauge_cluster = _w_node(1, 185, 3, 3, hinges=_hinge_bytes(1))
        gauge_cluster.children.append(_w_node(18, 0, seats=bytes(48)))
        extra = _w_node(1, 0, 4, 4, collision_tag=4, bodies=_body_bytes(4))
        chassis.children = [hl, mirror, gauge_cluster, extra]
        root.children = [chassis]
        data = Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root).encode()
        h0 = upvh.parse(data)
        hl_idx = next(r.index for r in h0.records if r.role == 51)
        light_idx = next(r.index for r in h0.records if r.type == 17)
        mirror_idx = next(r.index for r in h0.records if r.role == 40)
        cluster_idx = next(r.index for r in h0.records if r.role == 185)
        extra_idx = next(r.index for r in h0.records if r.role == 0 and r.type == 1)

        out = damage.move_subtree(data, mirror_idx, hl_idx)
        self.assertIsNotNone(out)
        Tree.decode(out)
        h1 = upvh.parse(out)
        self.assertEqual([r.type for r in h1.records[hl_idx : hl_idx + 3]], [1, 17, 1])

        out2 = damage.move_subtree(data, extra_idx, cluster_idx)
        self.assertIsNotNone(out2)
        Tree.decode(out2)
        h2 = upvh.parse(out2)
        self.assertEqual([r.type for r in h2.records[cluster_idx : cluster_idx + 3]], [1, 18, 1])

        # Moving under a type-17 light leaf is invalid.
        self.assertIsNone(damage.move_subtree(data, mirror_idx, light_idx))

    def test_move_subtree_preserves_pdl_order_across_wheels(self):
        # Issue #1059: wheel (type 2) records carry PDL collision models. Moving a part
        # with a collision model must not cross a wheel and invert reverse-record PDL order.
        from dsfforza.formats.upvh_writer import Tree

        root = _w_node(4, 0, collision_tag=100)
        chassis = _w_node(1, 38, 0, 0, collision_tag=1, bodies=_body_bytes(1))
        mirror = _w_node(1, 41, 1, 1, collision_tag=2, bodies=_body_bytes(2), mirrors=_mirror_bytes(-0.8))
        hub = _w_node(1, 155, 2, 2, hinges=_hinge_bytes(1))
        wheel = _w_node(2, 27, 0, 0, collision_tag=3, bodies=_body_bytes(3), hinges=_hinge_bytes(2), wheels=bytes(32))
        hub.children = [wheel]
        door = _w_node(1, 32, 3, 3, collision_tag=4, bodies=_body_bytes(4))
        chassis.children = [mirror, hub, door]
        root.children = [chassis]
        data = Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root).encode()
        h0 = upvh.parse(data)
        mirror_idx = next(r.index for r in h0.records if r.role == 41)
        hub_idx = next(r.index for r in h0.records if r.role == 155)
        wheel_idx = next(r.index for r in h0.records if r.type == 2)
        door_idx = next(r.index for r in h0.records if r.role == 32)

        # Moving door (after wheel) under hub inserts it AFTER wheel, keeping PDL order intact.
        out = damage.move_subtree(data, door_idx, hub_idx)
        self.assertIsNotNone(out)
        Tree.decode(out)
        h1 = upvh.parse(out)
        self.assertEqual([r.type for r in h1.records[hub_idx : hub_idx + 3]], [1, 2, 1])

        # Moving mirror (before wheel) under wheel would cross the wheel's PDL model -> None.
        self.assertIsNone(damage.move_subtree(data, mirror_idx, wheel_idx))


def _w_node(kind: int, role: int, slot: int = -1, model: int = -1, *, collision_tag: int | None = None, **entries):
    from dsfforza.formats.upvh_writer import Node

    header = bytearray(upvh.HEADER_SIZE)
    struct.pack_into("<4s8xII", header, 0, b"AWHF", 26, 1)
    raw = bytearray(b"\xff" * upvh.RECORD_SIZE)
    raw[12:20] = bytes(8)
    raw[68:] = bytes(range(12))
    struct.pack_into("<HH", raw, 8, kind, role)
    struct.pack_into("<bBh", raw, 40, -1, 0, model)
    struct.pack_into("<h", raw, 52, slot)
    if kind in (1, 2):
        raw[:8] = struct.pack("<Q", 0x2D00000000120001 + role * 0x100 + max(model, 0))
    node = Node(upvh.parse(bytes(header + raw)).records[0], entries)
    if collision_tag is not None:
        pdl = bytearray(16 + 96)
        struct.pack_into("<IIfI", pdl, 0, 16 + 96, 96, float(collision_tag), 1)
        node.collision = bytes(pdl)
    return node


def _body_bytes(tag: int) -> bytes:
    return struct.pack("<I", tag) + bytes(0xB0 - 4)


def _mirror_bytes(x: float) -> bytes:
    return struct.pack("<4f", x, 0.3, 0.5, 1.0)


def _hinge_bytes(tag: int) -> bytes:
    return struct.pack("<I", tag) + bytes(0x30 - 4)


def _marker_bytes(tag: int) -> bytes:
    return struct.pack("<I", tag) + bytes(0x20 - 4)


def _lmr_like_upvh() -> bytes:
    """Host 232-like tree: bonnet holds mirror -x then mirror +x,
    followed by rear suspension and boot."""
    from dsfforza.formats.upvh_writer import Tree

    root = _w_node(4, 0, collision_tag=100)
    chassis = _w_node(1, 38, 0, 0, collision_tag=1, bodies=_body_bytes(1))
    steer = _w_node(1, 1, 1, 1, hinges=_hinge_bytes(1))
    front = _w_node(1, 37, -1, 2, collision_tag=2, bodies=_body_bytes(2))
    bonnet = _w_node(1, 4, 2, 3, collision_tag=3, bodies=_body_bytes(3), hinges=_hinge_bytes(2))
    m_neg = _w_node(1, 41, 3, 4, collision_tag=4, bodies=_body_bytes(4), mirrors=_mirror_bytes(-0.8))
    m_neg.children.append(_w_node(3, 73, markers=_marker_bytes(1)))
    m_pos = _w_node(1, 40, 4, 5, collision_tag=5, bodies=_body_bytes(5), mirrors=_mirror_bytes(0.8))
    m_pos.children.append(_w_node(3, 74, markers=_marker_bytes(2)))
    bonnet.children = [m_neg, m_pos]
    front.children = [bonnet]
    seat_m = _w_node(3, 10, markers=_marker_bytes(3))
    rear_susp = _w_node(1, 190, 5, 6, hinges=_hinge_bytes(3))
    rear_susp.children.append(
        _w_node(2, 30, 0, 0, collision_tag=6, bodies=_body_bytes(6), hinges=_hinge_bytes(4), wheels=bytes(32))
    )
    boot = _w_node(1, 5, 6, 7, collision_tag=7, bodies=_body_bytes(7), hinges=_hinge_bytes(5))
    chassis.children = [steer, front, seat_m, rear_susp, boot]
    root.children = [chassis]
    return Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root).encode()


def _radical_like_upvh() -> bytes:
    """Host 248-like tree: front structure holds mirror -x, headlight -x, mirror +x,
    headlight +x, slotless glass, front suspension + hubs + wheels, front bumper, bonnet."""
    from dsfforza.formats.upvh_writer import Tree

    root = _w_node(4, 0, collision_tag=200)
    chassis = _w_node(1, 38, 0, 0, collision_tag=1, bodies=_body_bytes(1))
    steer = _w_node(1, 1, 1, 1, hinges=_hinge_bytes(1))
    front = _w_node(1, 37, -1, 2, collision_tag=2, bodies=_body_bytes(2))
    m_neg = _w_node(1, 41, 2, 3, collision_tag=3, bodies=_body_bytes(3), mirrors=_mirror_bytes(-0.8))
    m_neg.children.append(_w_node(3, 73, markers=_marker_bytes(1)))
    hl_neg = _w_node(1, 51, 3, 4, collision_tag=4, bodies=_body_bytes(4))
    m_pos = _w_node(1, 40, 4, 5, collision_tag=5, bodies=_body_bytes(5), mirrors=_mirror_bytes(0.8))
    m_pos.children.append(_w_node(3, 74, markers=_marker_bytes(2)))
    hl_pos = _w_node(1, 50, 5, 6, collision_tag=6, bodies=_body_bytes(6))
    glass = _w_node(1, 8, -1, 7, collision_tag=7, bodies=_body_bytes(7))
    fsusp = _w_node(1, 188, 6, 8, hinges=_hinge_bytes(2))
    hub_neg = _w_node(1, 156, 7, 9, hinges=_hinge_bytes(3))
    hub_neg.children.append(
        _w_node(2, 28, 0, 0, collision_tag=8, bodies=_body_bytes(8), hinges=_hinge_bytes(4), wheels=bytes(32))
    )
    hub_pos = _w_node(1, 155, 8, 10, hinges=_hinge_bytes(5))
    hub_pos.children.append(
        _w_node(2, 27, 0, 0, collision_tag=9, bodies=_body_bytes(9), hinges=_hinge_bytes(6), wheels=bytes(32))
    )
    fsusp.children = [hub_neg, hub_pos]
    bumper = _w_node(1, 35, 9, 11, collision_tag=10, bodies=_body_bytes(10))
    bumper.children.append(_w_node(3, 46, markers=_marker_bytes(3)))
    bonnet = _w_node(1, 4, 10, 12, collision_tag=11, bodies=_body_bytes(11), hinges=_hinge_bytes(7))
    front.children = [m_neg, hl_neg, m_pos, hl_pos, glass, fsusp, bumper, bonnet]
    chassis.children = [steer, front]
    root.children = [chassis]
    return Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root).encode()


class MirrorRenumber(unittest.TestCase):
    def test_move_subtrees_renumber_swaps_mirrors_and_keeps_tables_ordered(self):
        from dsfforza.formats.upvh_writer import Tree

        data = _lmr_like_upvh()
        h0 = upvh.parse(data)
        m_neg_idx = next(r.index for r in h0.records if r.role == 41)
        chassis_idx = next(r.index for r in h0.records if r.role == 38)
        res = damage.move_subtrees_renumber(data, [(m_neg_idx, chassis_idx)])
        self.assertIsNotNone(res)
        out, moved = res
        Tree.decode(out)  # asserts PDL reverse order, preorder slot/model, valid tree fields
        h = upvh.parse(out)
        par = damage._parents(h)
        # mirror +x stays under bonnet taking (3, 4); mirror -x moves under chassis taking (4, 5).
        m_pos = next(r for r in h.records if r.role == 40)
        m_neg = next(r for r in h.records if r.role == 41)
        self.assertEqual(h.records[par[m_pos.index]].role, 4)
        self.assertEqual(h.records[par[m_neg.index]].role, 38)
        self.assertEqual((m_pos.slot, m_pos.model), (3, 4))
        self.assertEqual((m_neg.slot, m_neg.model), (4, 5))
        self.assertEqual((int(moved[0, 3]), int(moved[1, 4])), (4, 5))
        self.assertEqual((int(moved[0, 4]), int(moved[1, 5])), (3, 4))
        # Later records (rear suspension, boot) and hinges/markers keep their original numbers.
        self.assertEqual((int(moved[0, 5]), int(moved[1, 6])), (5, 6))
        self.assertEqual((int(moved[0, 6]), int(moved[1, 7])), (6, 7))
        self.assertEqual(h.table("hinges"), h0.table("hinges"))
        self.assertEqual(h.table("markers"), h0.table("markers"))
        # Bodies and mirrors tables are permuted in strict preorder and carry their owner's payload.
        for attr in ("slot", "model", "body", "mirror", "hinge"):
            vals = [
                getattr(r, attr)
                for r in h.records
                if getattr(r, attr) >= 0 and (attr not in ("slot", "model") or r.type == 1)
            ]
            self.assertEqual(vals, sorted(vals), attr)
        self.assertEqual(h.table("bodies")[m_pos.body], _body_bytes(5))
        self.assertEqual(h.table("bodies")[m_neg.body], _body_bytes(4))
        self.assertEqual(h.table("mirrors")[m_pos.mirror], _mirror_bytes(0.8))
        self.assertEqual(h.table("mirrors")[m_neg.mirror], _mirror_bytes(-0.8))

    def test_move_subtrees_renumber_both_mirrors_across_hubs_and_wheels(self):
        from dsfforza.formats.upvh_writer import Tree

        data = _radical_like_upvh()
        h0 = upvh.parse(data)
        m_neg_idx = next(r.index for r in h0.records if r.role == 41)
        m_pos_idx = next(r.index for r in h0.records if r.role == 40)
        bumper_idx = next(r.index for r in h0.records if r.role == 35)
        res = damage.move_subtrees_renumber(data, [(m_neg_idx, bumper_idx), (m_pos_idx, bumper_idx)])
        self.assertIsNotNone(res)
        out, moved = res
        Tree.decode(out)
        h = upvh.parse(out)
        par = damage._parents(h)
        bumper = next(r for r in h.records if r.role == 35)
        m_neg = next(r for r in h.records if r.role == 41)
        m_pos = next(r for r in h.records if r.role == 40)
        hub_neg = next(r for r in h.records if r.role == 156)
        hub_pos = next(r for r in h.records if r.role == 155)
        glass = next(r for r in h.records if r.role == 8)
        bonnet = next(r for r in h.records if r.role == 4)
        self.assertEqual(h.records[par[m_neg.index]].role, 35)
        self.assertEqual(h.records[par[m_pos.index]].role, 35)
        self.assertEqual(bumper.raw[0x0C] & 1, 1)  # bumper now has part children
        # Front hubs shifted down by 2; glass stayed slotless and shifted model down by 2; bonnet untouched.
        self.assertEqual((hub_neg.slot, hub_neg.model), (5, 7))
        self.assertEqual((hub_pos.slot, hub_pos.model), (6, 8))
        self.assertEqual((int(moved[0, 7]), int(moved[1, 9])), (5, 7))
        self.assertEqual((int(moved[0, 8]), int(moved[1, 10])), (6, 8))
        self.assertEqual((glass.slot, glass.model), (-1, 5))
        self.assertEqual(int(moved[1, 7]), 5)
        self.assertEqual((bumper.slot, bumper.model), (7, 9))
        self.assertEqual((m_neg.slot, m_neg.model), (8, 10))
        self.assertEqual((m_pos.slot, m_pos.model), (9, 11))
        self.assertEqual((bonnet.slot, bonnet.model), (10, 12))
        self.assertEqual(h.table("hinges"), h0.table("hinges"))
        for attr in ("slot", "model", "body", "mirror", "hinge"):
            vals = [
                getattr(r, attr)
                for r in h.records
                if getattr(r, attr) >= 0 and (attr not in ("slot", "model") or r.type == 1)
            ]
            self.assertEqual(vals, sorted(vals), attr)
        self.assertEqual(h.table("bodies")[bumper.body], _body_bytes(10))
        self.assertEqual(h.table("bodies")[m_neg.body], _body_bytes(3))
        self.assertEqual(h.table("bodies")[m_pos.body], _body_bytes(5))

    def test_move_subtrees_renumber_rejects_invalid_and_wheel_subtrees(self):
        data = _radical_like_upvh()
        h = upvh.parse(data)
        chassis_idx = next(r.index for r in h.records if r.role == 38)
        fsusp_idx = next(r.index for r in h.records if r.role == 188)
        bonnet_idx = next(r.index for r in h.records if r.role == 4)
        self.assertIsNone(damage.move_subtrees_renumber(data, [(0, chassis_idx)]))  # root
        self.assertIsNone(damage.move_subtrees_renumber(data, [(chassis_idx, bonnet_idx)]))  # into own subtree
        self.assertIsNone(damage.move_subtrees_renumber(data, [(fsusp_idx, bonnet_idx)]))  # contains wheels

    def test_remap_panel_bindings_updates_calipers_and_skins(self):
        import numpy as np

        from dsfforza.convert.forza2dsf.calipers import Brakes
        from dsfforza.convert.forza2dsf.conversion import _remap_panel_bindings
        from dsfforza.convert.forza2dsf.hubs import Hub

        moved = np.tile(np.arange(256, dtype=np.uint8), (2, 1))
        moved[0, 12], moved[1, 17] = 10, 15
        moved[0, 13], moved[1, 18] = 11, 16
        brakes = Brakes(
            sections={},
            mounts={"RF": Hub(0, 12, 17, 13, 6), "LF": Hub(1, 13, 18, 11, 7)},
            centres={"RF": (-0.8, 0.0, 1.2), "LF": (0.8, 0.0, 1.2)},
            tyre_x=0.0,
            rgb=None,
        )
        host_cp = SimpleNamespace(wheel_skin=bytes((1, 1, 0, 1)))
        skin = {"steering_wheel": bytes((1, 1, 0, 1)), "front_part": bytes((12, 17, 0, 1))}
        report: dict = {}
        _remap_panel_bindings(moved, brakes, host_cp, skin, report)
        self.assertEqual((brakes.mounts["RF"].slot, brakes.mounts["RF"].model), (10, 15))
        self.assertEqual((brakes.mounts["LF"].slot, brakes.mounts["LF"].model), (11, 16))
        self.assertEqual(report["brake_calipers"]["RF"]["slot"], 10)
        self.assertEqual(report["brake_calipers"]["RF"]["model"], 15)
        self.assertEqual(skin["front_part"], bytes((10, 15, 0, 1)))
        self.assertEqual(host_cp.wheel_skin, bytes((1, 1, 0, 1)))

    def test_move_subtrees_renumber_rejects_splitting_shared_model(self):
        from dsfforza.formats.upvh_writer import Tree

        root = _w_node(4, 0, collision_tag=100)
        chassis = _w_node(1, 38, 0, 0, collision_tag=1, bodies=_body_bytes(1))
        m_neg = _w_node(1, 41, 1, 1, collision_tag=2, bodies=_body_bytes(2), mirrors=_mirror_bytes(-0.8))
        # Two sibling records sharing model index 2 under bonnet: cannot be split apart.
        bonnet = _w_node(1, 4, 2, 2, collision_tag=3, bodies=_body_bytes(3), hinges=_hinge_bytes(1))
        extra = _w_node(1, 0, 3, 2, collision_tag=4, bodies=_body_bytes(4))
        bonnet.children = [extra]
        chassis.children = [m_neg, bonnet]
        root.children = [chassis]
        data = Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root).encode()
        # Moving m_neg under bonnet: inserting at k=0 (before extra) would split bonnet(2) & extra(2),
        # so _best_insert_index must choose k=1 (after extra), keeping both model-2 records contiguous.
        res = damage.move_subtrees_renumber(data, [(2, 3)])
        self.assertIsNotNone(res)
        out, _ = res
        h = upvh.parse(out)
        models = [r.model for r in h.records if r.type == 1]
        self.assertEqual(models, [0, 1, 1, 2])

    def test_move_subtrees_renumber_accepts_32_slot_hierarchy(self):
        # Issue #1060: g_PanelTransforms[32] supports slots 0..31 (32 slots total).
        from dsfforza.formats.upvh_writer import Tree

        root = _w_node(4, 0, collision_tag=100)
        chassis = _w_node(1, 38, 0, 0, collision_tag=1, bodies=_body_bytes(1))
        bonnet = _w_node(1, 4, 1, 1, collision_tag=2, bodies=_body_bytes(2), hinges=_hinge_bytes(1))
        m_neg = _w_node(1, 41, 2, 2, collision_tag=3, bodies=_body_bytes(3), mirrors=_mirror_bytes(-0.8))
        m_pos = _w_node(1, 40, 3, 3, collision_tag=4, bodies=_body_bytes(4), mirrors=_mirror_bytes(0.8))
        bonnet.children = [m_neg, m_pos]
        chassis.children = [bonnet]
        for s in range(4, 32):
            chassis.children.append(_w_node(1, 0, s, s, collision_tag=s + 1, bodies=_body_bytes(s + 1)))
        root.children = [chassis]
        data = Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root).encode()
        h0 = upvh.parse(data)
        self.assertEqual(max(r.slot for r in h0.records if r.type == 1), 31)
        m_neg_idx = next(r.index for r in h0.records if r.role == 41)
        chassis_idx = next(r.index for r in h0.records if r.role == 38)
        res = damage.move_subtrees_renumber(data, [(m_neg_idx, chassis_idx)])
        self.assertIsNotNone(res)
        out, _ = res
        Tree.decode(out)
        h1 = upvh.parse(out)
        self.assertEqual([r.slot for r in h1.records if r.type == 1], list(range(32)))

    def test_plan_mirrors_remounts_and_renumbers_blocked_mirror(self):
        import io
        from unittest.mock import patch

        import numpy as np

        from dsfforza.formats.chnk import Entry

        data = _lmr_like_upvh()
        h0 = upvh.parse(data)
        # Minimal MODL matching every part UID in h0.
        part_uids = [r.uid for r in h0.records if r.uid is not None]
        modl = bytearray(0x10 + len(part_uids) * 0x60)
        struct.pack_into("<I", modl, 0, len(part_uids))
        for i, uid in enumerate(part_uids):
            modl[0x10 + i * 0x60 + 0x40 : 0x10 + i * 0x60 + 0x48] = uid

        upvh_entry = Entry("UPVH", 0, len(data), 0, 0, None, payload=data)
        modl_entry = Entry("MODL", 0, len(modl), 0, 0, None, payload=bytes(modl))
        nonr = Entry("NONR", 0, 0, 0, 0, None, children=[upvh_entry, modl_entry])
        full = Entry("VEHC", 0, 0, 0, 0, None, children=[nonr])

        plan = object.__new__(damage.DamagePlan)
        plan._entries = (io.BytesIO(), full, None, None)
        plan.upvh = data
        plan.panels = damage.host.host_panels(data, bytes(modl))
        plan.chassis = (0, 0)
        plan.swinging = set()
        plan.independent = None
        plan._host_cache = None
        plan._assign = {}
        plan._members = {}
        plan._motion = {}
        plan._grids = {}
        plan._disp_cache = {}
        plan._uv1_cache = {}
        plan.report = {"panels": {}}
        plan._mirror_plan_report = {}
        plan.boxes = {}
        plan.drawn = set()

        # mirror -x (3, 4) sits on chassis (0, 0); mirror +x (4, 5) sits on bonnet (2, 3) (already its parent).
        fake_pts = {
            (0, 0): np.array([[-0.75, 0.3, 0.1]]),
            (2, 3): np.array([[0.75, 0.3, 0.5]]),
            (3, 4): np.array([[-0.76, 0.3, 0.1]]),
            (4, 5): np.array([[0.76, 0.3, 0.5]]),
        }
        dummy_field = damage.HostField([], [], [], damage.Box((0, 0, 0), (1, 1, 1)))
        with (
            patch.object(plan, "_finest_panel_points", return_value=fake_pts),
            patch("dsfforza.convert.damage.independent.rebind_fields", return_value=(dummy_field, dummy_field, None)),
        ):
            moved = plan.plan_mirrors()
        self.assertIsNotNone(moved)
        self.assertEqual((int(moved[0, 3]), int(moved[1, 4])), (4, 5))
        self.assertEqual((int(moved[0, 4]), int(moved[1, 5])), (3, 4))
        self.assertIn("4,5 mirror -x", plan._mirror_plan_report)
        entry = plan._mirror_plan_report["4,5 mirror -x"]
        self.assertEqual(entry["from"], "bonnet")
        self.assertEqual(entry["to"], "chassis")
        self.assertEqual(entry["mount"], "0,0 chassis")
        self.assertEqual(entry["renumbered"], {"from": [3, 4], "to": [4, 5], "records": 2})
        # Second call on the already-remounted hierarchy is a no-op.
        fake_pts_after = {
            (0, 0): np.array([[-0.75, 0.3, 0.1]]),
            (2, 3): np.array([[0.75, 0.3, 0.5]]),
            (4, 5): np.array([[-0.76, 0.3, 0.1]]),
            (3, 4): np.array([[0.76, 0.3, 0.5]]),
        }
        with patch.object(plan, "_finest_panel_points", return_value=fake_pts_after):
            self.assertIsNone(plan.plan_mirrors())


def _flipped(model, p) -> bytearray:
    """One primitive of a PDL model upside down (y negated), so its top is a bottom."""
    out = bytearray(model[p : p + 0x60])
    m = list(struct.unpack_from("<16f", out, 0))
    for k in (1, 5, 9, 13):
        m[k] = -m[k]
    struct.pack_into("<16f", out, 0, *m)
    return out


class Hull(unittest.TestCase):
    def test_stray_points_dont_stretch_the_box(self):
        # The Spark's 8 vertices 0.4 m above its roof made its hull that tall (#210).
        body = [(x / 10, y / 10, z / 10) for x in range(-9, 10) for y in range(13) for z in range(-17, 20)]
        box = damage.trimmed_box(body + [(0.0, 1.67, -0.14)] * 8)
        self.assertAlmostEqual(box.hi[1], 1.2)
        self.assertAlmostEqual(box.lo[2], -1.7)
        self.assertAlmostEqual(box.hi[2], 1.9)

    def test_root_hull_maps_onto_the_forza_box(self):
        # One box primitive the size of the host box, mapped onto a longer and narrower body.
        import math

        model = bytearray(0x10 + 0x60)
        struct.pack_into("<IIfI", model, 0, 0x70, 0x60, 2.5, 1)
        struct.pack_into("<16f", model, 0x10, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0.0, 0.1, 0.0, 1)
        struct.pack_into("<II", model, 0x10 + 0x40, 0x60, 0x900)
        struct.pack_into("<3f", model, 0x10 + 0x50, 1.0, 0.6, 2.2)
        host = damage.Box((-1.0, -0.5, -2.2), (1.0, 0.7, 2.2))
        forza = damage.Box((-0.9, -0.5, -2.8), (0.9, 0.7, 2.6))
        damage._map_collision(model, 0, host, forza)
        centre = struct.unpack_from("<3f", model, 0x10 + 0x30)
        extent = struct.unpack_from("<3f", model, 0x10 + 0x50)
        radius = struct.unpack_from("<f", model, 8)[0]
        for got, want in zip(centre, (0.0, 0.1, -0.1), strict=True):
            self.assertAlmostEqual(got, want, places=5)
        for got, want in zip(extent, (0.9, 0.6, 2.7), strict=True):
            self.assertAlmostEqual(got, want, places=5)
        self.assertAlmostEqual(radius, math.sqrt(0.9**2 + 0.6**2 + 2.7**2), places=5)

    def test_mapped_hull_ends_no_lower_than_the_host_hull(self):
        # Compound root: prim 0 aggregate (flags 0) + lower-body box + deck box tilted 0.3 rad about x.
        # The Forza body reaches lower, so the mapped children would too: their bottoms stop at
        # the host hull's, tops kept, and prim 0 + radius match the final child union (00BD5200).
        import math

        c, s = math.cos(0.3), math.sin(0.3)
        model = bytearray(0x10 + 3 * 0x60)
        struct.pack_into("<IIfI", model, 0, len(model), 3 * 0x60, 9.9, 3)
        struct.pack_into("<II", model, 0x10 + 0x40, 0x60, 0)
        struct.pack_into("<16f", model, 0x70, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0.0, -0.1, 0.0, 1)
        struct.pack_into("<II", model, 0x70 + 0x40, 0x60, 0x900)
        struct.pack_into("<3f", model, 0x70 + 0x50, 1.0, 0.4, 2.2)
        struct.pack_into("<16f", model, 0xD0, 1, 0, 0, 0, 0, c, -s, 0, 0, s, c, 0, 0.0, 0.3, -1.7, 1)
        struct.pack_into("<II", model, 0xD0 + 0x40, 0x60, 0x900)
        struct.pack_into("<3f", model, 0xD0 + 0x50, 0.8, 0.4, 0.6)
        damage.rebuild_pdl_bounds(model, 0)
        floor = damage._collision_bottom(model, 0)
        self.assertAlmostEqual(floor, -0.5, places=5)
        host = damage.Box((-1.0, -0.5, -2.2), (1.0, 0.7, 2.2))
        forza = damage.Box((-1.0, -0.9, -2.2), (1.0, 0.7, 2.2))
        damage._map_collision(model, 0, host, forza)
        tops = [damage._primitive_bottom(model, p)[0] for p in (0x70, 0xD0)]
        self.assertLess(min(tops), floor)
        top_before = [-damage._primitive_bottom(_flipped(model, p), 0)[0] for p in (0x70, 0xD0)]
        raised = damage._floor_collision(model, 0, floor)
        self.assertGreater(raised, 0.0)
        for p, top in zip((0x70, 0xD0), top_before, strict=True):
            self.assertGreaterEqual(damage._primitive_bottom(model, p)[0], floor - 1e-5)
            self.assertAlmostEqual(-damage._primitive_bottom(_flipped(model, p), 0)[0], top, places=5)
        # Prim 0 aggregate and radius agree with the lifted child union to float32 rounding.
        c0 = struct.unpack_from("<3f", model, 0x10 + 0x30)
        e0 = struct.unpack_from("<3f", model, 0x10 + 0x50)
        self.assertAlmostEqual(c0[1] - e0[1], floor, places=5)
        self.assertAlmostEqual(struct.unpack_from("<f", model, 8)[0], math.dist((0, 0, 0), e0), places=5)

    def test_rebuild_pdl_bounds_handles_rotated_body_and_cylinders(self):
        # Cylinder along local Y rotated 90 deg about Z (axle along X): AABB half-extents are (h, r, r).
        import math

        import numpy as np

        model = bytearray(0x10 + 0x60)
        struct.pack_into("<IIfI", model, 0, len(model), 0x60, 0.0, 1)
        struct.pack_into("<16f", model, 0x10, 0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        struct.pack_into("<II", model, 0x10 + 0x40, 0x60, 0x901)
        struct.pack_into("<3f", model, 0x10 + 0x50, 0.15, 0.35, 0.0)
        damage.rebuild_pdl_bounds(model, 0)
        self.assertAlmostEqual(struct.unpack_from("<f", model, 8)[0], math.sqrt(0.15**2 + 2 * 0.35**2), places=5)
        self.assertAlmostEqual(damage._collision_bottom(model, 0), -0.35, places=5)

        # Rotated single-box panel body: radius is car-space AABB half-diagonal and inertia is m/3*(ej^2+ek^2).
        c, s = math.cos(0.4), math.sin(0.4)
        body_rot = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]])
        panel = bytearray(0x10 + 0x60)
        struct.pack_into("<IIfI", panel, 0, len(panel), 0x60, 99.0, 1)
        struct.pack_into("<16f", panel, 0x10, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        struct.pack_into("<II", panel, 0x10 + 0x40, 0x60, 0x900)
        struct.pack_into("<3f", panel, 0x10 + 0x50, 0.7, 0.1, 0.8)
        damage.rebuild_pdl_bounds(panel, 0, body_rot=body_rot)
        hy = 0.1 * abs(c) + 0.8 * abs(s)
        hz = 0.1 * abs(s) + 0.8 * abs(c)
        self.assertAlmostEqual(struct.unpack_from("<f", panel, 8)[0], math.sqrt(0.7**2 + hy**2 + hz**2), places=5)
        ix, iy, iz = damage.panel_box_inertia(panel, 0, 15.0)
        self.assertAlmostEqual(ix, 5.0 * (0.1**2 + 0.8**2), places=5)
        self.assertAlmostEqual(iy, 5.0 * (0.7**2 + 0.8**2), places=5)
        self.assertAlmostEqual(iz, 5.0 * (0.7**2 + 0.1**2), places=5)

    def test_floor_collision_ignores_flag_bit1_ramps(self):
        # Prim 2 has +0x46 bit 1 (PDL_FLAG_NO_STATIC = 0x20000, trailer ramp/floor): ignored by floor check.
        model = bytearray(0x10 + 3 * 0x60)
        struct.pack_into("<IIfI", model, 0, len(model), 3 * 0x60, 0.0, 3)
        struct.pack_into("<II", model, 0x10 + 0x40, 0x60, 0)
        struct.pack_into("<16f", model, 0x70, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0.0, 0.2, 0.0, 1)
        struct.pack_into("<II", model, 0x70 + 0x40, 0x60, 0x900)
        struct.pack_into("<3f", model, 0x70 + 0x50, 1.0, 0.5, 2.0)
        struct.pack_into("<16f", model, 0xD0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0.0, -0.7, -3.0, 1)
        struct.pack_into("<II", model, 0xD0 + 0x40, 0x60, 0x20900)
        struct.pack_into("<3f", model, 0xD0 + 0x50, 1.0, 0.2, 1.0)
        self.assertAlmostEqual(damage._collision_bottom(model, 0), -0.3, places=5)
        self.assertEqual(damage._floor_collision(model, 0, -0.3), 0.0)
        self.assertAlmostEqual(struct.unpack_from("<f", model, 0xD0 + 0x34)[0], -0.7, places=5)

    def test_panel_box_inertia_non_identity_r_prim_and_flat_glass(self):
        import math

        import numpy as np

        from dsfforza.convert.damage import tree

        # Non-identity R_prim (30 deg rotation about X): I_body = diag(R_prim^T * I_local * R_prim).
        theta = math.radians(30.0)
        c, s = math.cos(theta), math.sin(theta)
        r_prim = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]])
        ex, ey, ez, mass = 0.6, 0.1, 0.8, 12.0
        panel = bytearray(0x10 + 0x60)
        struct.pack_into("<IIfI", panel, 0, len(panel), 0x60, 0.0, 1)
        struct.pack_into(
            "<16f",
            panel,
            0x10,
            1.0,
            0.0,
            0.0,
            0.0,
            0.0,
            c,
            s,
            0.0,
            0.0,
            -s,
            c,
            0.0,
            0.0,
            0.0,
            0.0,
            1.0,
        )
        struct.pack_into("<II", panel, 0x10 + 0x40, 0x60, 0x900)
        struct.pack_into("<3f", panel, 0x10 + 0x50, ex, ey, ez)
        ix_l = (mass / 3.0) * (ey**2 + ez**2)
        iy_l = (mass / 3.0) * (ex**2 + ez**2)
        iz_l = (mass / 3.0) * (ex**2 + ey**2)
        want = np.diag(r_prim.T @ np.diag([ix_l, iy_l, iz_l]) @ r_prim)
        got = tree.panel_box_inertia(panel, 0, mass)
        self.assertIsNotNone(got)
        for a, b in zip(got, want.tolist(), strict=True):
            self.assertAlmostEqual(a, b, places=5)
        self.assertNotAlmostEqual(got[1], iy_l, places=3)  # confirms R_prim actually rotated inertia

        # Flat glass pane (one extent == 0.0, matching vanilla sid=118/185/186): still positive inertia.
        flat = bytearray(0x10 + 0x60)
        struct.pack_into("<IIfI", flat, 0, len(flat), 0x60, 0.0, 1)
        struct.pack_into("<16f", flat, 0x10, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        struct.pack_into("<II", flat, 0x10 + 0x40, 0x60, 0x900)
        struct.pack_into("<3f", flat, 0x10 + 0x50, 0.0, 0.085542, 1.189892)
        flat_i = tree.panel_box_inertia(flat, 0, 5.0)
        self.assertIsNotNone(flat_i)
        self.assertAlmostEqual(flat_i[0], 2.37193, places=4)
        self.assertAlmostEqual(flat_i[1], 2.35974, places=4)
        self.assertAlmostEqual(flat_i[2], 0.01219, places=4)

    def test_panel_body_mass_and_hinge_defaults(self):
        import math

        from dsfforza.convert.damage import tree

        # Small box (vol < 0.25 m^3) floors at 5.0 kg; large box uses 20.0 * 8*ex*ey*ez.
        small = bytearray(0x10 + 0x60)
        struct.pack_into("<IIfI", small, 0, len(small), 0x60, 0.0, 1)
        struct.pack_into("<II", small, 0x10 + 0x40, 0x60, 0x900)
        struct.pack_into("<3f", small, 0x10 + 0x50, 0.1, 0.1, 0.2)
        self.assertEqual(tree.panel_body_mass(small, 0), 5.0)

        large = bytearray(small)
        struct.pack_into("<3f", large, 0x10 + 0x50, 0.5, 0.25, 0.5)  # vol = 8 * 0.0625 = 0.5 m^3 -> 10.0 kg
        self.assertAlmostEqual(tree.panel_body_mass(large, 0), 10.0, places=5)

        # Wheel cylinder: 2 * pi * r^2 * h * 20.0
        wheel = bytearray(0x10 + 0x60)
        struct.pack_into("<IIfI", wheel, 0, len(wheel), 0x60, 0.0, 1)
        struct.pack_into("<II", wheel, 0x10 + 0x40, 0x60, 0x901)
        struct.pack_into("<3f", wheel, 0x10 + 0x50, 0.2, 0.4, 0.0)  # vol = 2*pi*0.16*0.2 = 0.201 -> 5.0
        self.assertEqual(tree.panel_body_mass(wheel, 0), 5.0)
        struct.pack_into("<3f", wheel, 0x10 + 0x50, 0.25, 0.5, 0.0)  # vol = 2*pi*0.25*0.25 = 0.3927 -> 7.854 kg
        self.assertAlmostEqual(tree.panel_body_mass(wheel, 0), 20.0 * 2.0 * math.pi * 0.25 * 0.25, places=4)

        # Confirmed-static Driver.exe 0089AAE0/0089A8E0 hinge defaults.
        self.assertEqual(tree.hinge_defaults(31), (0.0, 0.0))
        self.assertEqual(tree.hinge_defaults(33), (0.0, 0.0))
        self.assertAlmostEqual(tree.hinge_defaults(4)[0], 0.18 * math.pi, places=5)
        self.assertEqual(tree.hinge_defaults(4)[1], 24.0)
        self.assertEqual(tree.hinge_defaults(5)[1], 15.0)
        self.assertAlmostEqual(tree.hinge_defaults(35)[0], 0.04 * math.pi, places=5)
        self.assertEqual(tree.hinge_defaults(35)[1], 4000.0)
        self.assertEqual(tree.hinge_defaults(27, record_type=2), (0.0, 0.0))

    def test_pure_x_obb_recovers_sloped_bonnet(self):
        import math

        import numpy as np

        from dsfforza.convert.damage import tree

        # Sloped bonnet slab tilted -18 deg around X: pure_x_obb recovers exact slope & tight thickness.
        pitch = math.radians(-18.0)
        c, s = math.cos(pitch), math.sin(pitch)
        r_true = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]])
        ctr_true = np.array([0.0, 0.45, 1.3])
        ext_true = np.array([0.75, 0.04, 0.65])
        corners_local = np.array(
            [
                [sx * ext_true[0], sy * ext_true[1], sz * ext_true[2]]
                for sx in (-1, 1)
                for sy in (-1, 1)
                for sz in (-1, 1)
            ]
        )
        pts_car = corners_local @ r_true.T + ctr_true
        r_got, c_got, e_got = tree.pure_x_obb(pts_car)
        self.assertAlmostEqual(math.atan2(r_got[1, 2], r_got[1, 1]), pitch, places=4)
        for a, b in zip(c_got, ctr_true, strict=True):
            self.assertAlmostEqual(a, b, places=5)
        for a, b in zip(e_got, ext_true, strict=True):
            self.assertAlmostEqual(a, b, places=5)

    def test_pure_x_obb_handles_planar_tilted_glass_and_steep_slabs(self):
        import math

        import numpy as np

        from dsfforza.convert.damage import tree

        # Perfectly planar 35 deg windscreen quad -> len(hull) == 2 in YZ.
        pitch = math.radians(35.0)
        c, s = math.cos(pitch), math.sin(pitch)
        r_true = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]])
        ctr = np.array([0.0, 0.72, 0.55])
        quad_local = np.array([[-0.7, 0.0, -0.4], [0.7, 0.0, -0.4], [-0.7, 0.0, 0.4], [0.7, 0.0, 0.4]])
        r_got, c_got, e_got = tree.pure_x_obb(quad_local @ r_true.T + ctr)
        self.assertAlmostEqual(math.atan2(r_got[1, 2], r_got[1, 1]), pitch, places=5)
        for a, b in zip(c_got, ctr, strict=True):
            self.assertAlmostEqual(a, b, places=5)
        for a, b in zip(e_got, (0.7, 0.0, 0.4), strict=True):
            self.assertAlmostEqual(a, b, places=5)

        # Steep 60 deg slab: |pitch| <= 45 deg selects -30 deg (swapping local Y/Z) with exact volume/tightness.
        steep = math.radians(60.0)
        cs, ss = math.cos(steep), math.sin(steep)
        r_steep = np.array([[1.0, 0.0, 0.0], [0.0, cs, ss], [0.0, -ss, cs]])
        ext_steep = np.array([0.7, 0.04, 0.4])
        slab = (
            np.array(
                [
                    [sx * ext_steep[0], sy * ext_steep[1], sz * ext_steep[2]]
                    for sx in (-1, 1)
                    for sy in (-1, 1)
                    for sz in (-1, 1)
                ]
            )
            @ r_steep.T
            + ctr
        )
        rs_got, cs_got, es_got = tree.pure_x_obb(slab)
        self.assertAlmostEqual(math.atan2(rs_got[1, 2], rs_got[1, 1]), math.radians(-30.0), places=5)
        for a, b in zip(cs_got, ctr, strict=True):
            self.assertAlmostEqual(a, b, places=5)
        for a, b in zip(es_got, (0.7, 0.4, 0.04), strict=True):
            self.assertAlmostEqual(a, b, places=5)

    def test_single_box_rejects_degenerate_and_f32_underflow_without_mutating_buffer(self):
        import math

        import numpy as np

        from dsfforza.convert.damage import tree

        # Helper: sentinel buffer holding body (0xB0) + single-box PDL (0x70).
        def _sentinel_buf() -> bytearray:
            buf = bytearray(0xB0 + 0x70)
            struct.pack_into("<4f", buf, 0x40, 1.25, 2.5, 3.75, 12.0)
            struct.pack_into("<IIfI", buf, 0xB0, 0x70, 0x60, 7.5, 1)
            struct.pack_into("<16f", buf, 0xC0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0.1, 0.2, 0.3, 1)
            struct.pack_into("<II", buf, 0xC0 + 0x40, 0x60, 0x900)
            struct.pack_into("<3f", buf, 0xC0 + 0x50, 0.5, 0.4, 0.3)
            return buf

        # Float32 inertia underflow & subnormal reciprocal overflow (00BD1B70 unchecked divss).
        for bad_ext in ((1e-23, 0.5, 0.0), (1e-20, 0.5, 0.0), (-0.1, 0.5, 0.3), (math.nan, 0.5, 0.3)):
            pdl = bytearray(0x70)
            struct.pack_into("<IIfI", pdl, 0, 0x70, 0x60, 1.0, 1)
            struct.pack_into("<16f", pdl, 0x10, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
            struct.pack_into("<II", pdl, 0x10 + 0x40, 0x60, 0x900)
            struct.pack_into("<3f", pdl, 0x10 + 0x50, *bad_ext)
            self.assertIsNone(tree.panel_box_inertia(pdl, 0, 5.0), bad_ext)

            buf = _sentinel_buf()
            before = bytes(buf)
            self.assertIsNone(
                tree.write_single_box_panel(buf, 0, 0xB0, (np.eye(3), np.zeros(3), np.array(bad_ext))),
                bad_ext,
            )
            self.assertEqual(bytes(buf), before, bad_ext)

        # Degenerate 1-point and rotated 1D YZ line (must clamp rotation noise -> 0, leave buffer untouched).
        pitch = math.radians(35.0)
        c, s = math.cos(pitch), math.sin(pitch)
        r35 = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]])
        line_pts = np.array([[0.2, 0.0, -0.5], [0.2, 0.0, 0.0], [0.2, 0.0, 0.5]]) @ r35.T
        for pts in ([[0.1, 0.2, 0.3]], line_pts):
            box = tree.pure_x_obb(pts)
            buf = _sentinel_buf()
            before = bytes(buf)
            self.assertIsNone(tree.write_single_box_panel(buf, 0, 0xB0, box))
            self.assertEqual(bytes(buf), before)

    def test_host_free_panel_patch_upvh_replaces_donor_boxes(self):
        import math

        import numpy as np

        from dsfforza.formats.upvh_writer import Tree

        # Donor has wildly wrong bonnet box (huge, wrong tilt, wrong mass, stale radius) and
        # host-128-like giant headlight box. Both are rebuilt directly from Forza vertices.
        pitch = math.radians(-18.0)
        c, s = math.cos(pitch), math.sin(pitch)
        r_true = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]])
        ctr_true, ext_true = np.array([0.0, 0.45, 1.3]), np.array([0.75, 0.04, 0.65])
        pts_car = (
            np.array(
                [
                    [sx * ext_true[0], sy * ext_true[1], sz * ext_true[2]]
                    for sx in (-1, 1)
                    for sy in (-1, 1)
                    for sz in (-1, 1)
                ]
            )
            @ r_true.T
            + ctr_true
        )

        root = _w_node(4, 0, collision_tag=100)
        chassis = _w_node(1, 38, 0, 0, collision_tag=1, bodies=_body_bytes(1))
        bonnet = _w_node(1, 4, 1, 1, collision_tag=2, bodies=_body_bytes(2))
        headlight = _w_node(1, 51, 2, 2, collision_tag=3, bodies=_body_bytes(3))
        for n, ext in ((bonnet, (2.0, 0.5, 2.0)), (headlight, (0.5, 0.2, 2.0))):
            pdl = bytearray(0x10 + 0x60)
            struct.pack_into("<IIfI", pdl, 0, 0x70, 0x60, 99.0, 1)
            struct.pack_into("<16f", pdl, 0x10, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0.2, 0.3, 0.4, 1)
            struct.pack_into("<II", pdl, 0x10 + 0x40, 0x60, 0x900)
            struct.pack_into("<3f", pdl, 0x10 + 0x50, *ext)
            n.collision = bytes(pdl)
            body = bytearray(0xB0)
            struct.pack_into("<16f", body, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
            struct.pack_into("<4f", body, 0x40, 9.0, 9.0, 9.0, 50.0)
            n.entries["bodies"] = bytes(body)
        chassis.children = [bonnet, headlight]
        root.children = [chassis]
        data = Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root).encode()

        h0 = upvh.parse(data)
        hl_pts = [
            (-0.6 + sx * 0.12, 0.4 + sy * 0.08, 1.9 + sz * 0.15) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)
        ]
        plan = _plan({}, {(0, 0): 38, (1, 1): 4, (2, 2): 51})
        for r in h0.records:
            if r.type == 1:
                plan.panels[(r.slot, r.model)].records = [r]
        plan.boxes = {(1, 1): pts_car.tolist(), (2, 2): hl_pts}
        plan.report = {}
        plan.independent = None
        plan.opts = damage.DamageOptions(hull=False)
        out, rep = plan.patch_upvh(data)

        h1 = upvh.parse(out)
        b_rec = next(r for r in h1.records if r.role == 4)
        hl_rec = next(r for r in h1.records if r.role == 51)
        self.assertEqual(rep[f"record {b_rec.index}"]["collision_source"], "forza_box")
        self.assertEqual(rep[f"record {hl_rec.index}"]["collision_source"], "forza_box")

        bb = h1.table("bodies")[b_rec.body]
        b_mat = np.array(struct.unpack_from("<16f", bb, 0)).reshape(4, 4)
        self.assertAlmostEqual(math.atan2(b_mat[1, 2], b_mat[1, 1]), pitch, places=4)
        for a, b in zip(-b_mat[3, :3] @ b_mat[:3, :3].T, ctr_true, strict=True):
            self.assertAlmostEqual(a, b, places=4)
        b_coll = h1.pdl_offset + 0x10 + b_rec.collision
        self.assertEqual(struct.unpack_from("<3f", out, b_coll + 0x10 + 0x30), (0.0, 0.0, 0.0))
        for a, b in zip(struct.unpack_from("<3f", out, b_coll + 0x10 + 0x50), ext_true, strict=True):
            self.assertAlmostEqual(a, b, places=4)
        ix, iy, iz, mass = struct.unpack_from("<4f", bb, 0x40)
        self.assertAlmostEqual(mass, 5.0, places=5)
        self.assertAlmostEqual(ix, (5.0 / 3.0) * (0.04**2 + 0.65**2), places=4)
        self.assertAlmostEqual(iy, (5.0 / 3.0) * (0.75**2 + 0.65**2), places=4)
        self.assertAlmostEqual(iz, (5.0 / 3.0) * (0.75**2 + 0.04**2), places=4)

        hb = h1.table("bodies")[hl_rec.body]
        h_mat = np.array(struct.unpack_from("<16f", hb, 0)).reshape(4, 4)
        for a, b in zip(-h_mat[3, :3] @ h_mat[:3, :3].T, (-0.6, 0.4, 1.9), strict=True):
            self.assertAlmostEqual(a, b, places=4)
        hl_coll = h1.pdl_offset + 0x10 + hl_rec.collision
        for a, b in zip(struct.unpack_from("<3f", out, hl_coll + 0x10 + 0x50), (0.12, 0.08, 0.15), strict=True):
            self.assertAlmostEqual(a, b, places=4)
        self.assertAlmostEqual(
            struct.unpack_from("<f", out, hl_coll + 8)[0], math.sqrt(0.12**2 + 0.08**2 + 0.15**2), places=5
        )


class Uv1DecalProtection(unittest.TestCase):
    """Issue #916: non-lamp paint/decal surfaces must stay off the broken-lamp shatter tile."""

    def test_material_group_beats_nearer_shared_chrome_on_synthetic_panel(self):
        # Synthetic pop-up panel (19, 22) has no host triangles of its own. Host paint
        # (shared exterior paint) lies further back on bonnet (1, 1); host chrome lies
        # right at the headlamp position on (12, 15). Paint queries must pick ("m", paint)
        # over ("c", False) so paint never inherits chrome's UV1.
        paint = SHARED_EXTERIOR["paint"]
        chrome = b"\x00\x12\x83\x38\xd7\xfd\x10\x27"
        up = (0.0, 1.0, 0.0)
        chrome_tri = (
            ((0.5, 0.4, 1.7), (0.7, 0.4, 1.7), (0.6, 0.5, 1.8)),
            ((0.64, 0.30), (0.65, 0.30), (0.64, 0.31)),
            (12, 15),
            chrome,
            False,
            up,
        )
        paint_tri = (
            ((0.5, 0.4, 1.0), (0.7, 0.4, 1.0), (0.6, 0.5, 1.1)),
            ((0.97, 0.02), (0.98, 0.02), (0.97, 0.03)),
            (1, 1),
            paint,
            False,
            up,
        )
        field = damage.Uv1Field([chrome_tri, paint_tri], damage.Box((-1, -1, -2), (1, 1, 2)))
        hit = field.lookup((0.6, 0.45, 1.75), (19, 22), paint, False, normal=up)
        self.assertIsNotNone(hit)
        self.assertGreater(hit[0][0], 0.9)

    def test_shatter_tile_charts_excluded_for_non_lamps_and_kept_for_lamps(self):
        import numpy as np

        paint = SHARED_EXTERIOR["paint"]
        up = (0.0, 1.0, 0.0)
        # Synthetic 64x64 decal atlas: clean (255) everywhere except a shatter blob
        # (B=20, A=20) inside _LAMP_SHATTER_TILE_U / _LAMP_SHATTER_TILE_V.
        blue = np.full((64, 64), 255, dtype=np.uint8)
        alpha = np.full((64, 64), 255, dtype=np.uint8)
        blue[15:25, 40:43] = 20
        alpha[15:25, 40:43] = 20

        # A host paint triangle (like fixed headlamp housing on 19 vanilla hosts) on the
        # shatter blob right next to the query, plus clean bonnet paint slightly further.
        shatter_paint = (
            ((0.5, 0.4, 1.7), (0.7, 0.4, 1.7), (0.6, 0.5, 1.8)),
            ((0.64, 0.30), (0.65, 0.30), (0.64, 0.31)),
            (12, 15),
            paint,
            False,
            up,
        )
        clean_paint = (
            ((0.5, 0.4, 1.0), (0.7, 0.4, 1.0), (0.6, 0.5, 1.1)),
            ((0.97, 0.02), (0.98, 0.02), (0.97, 0.03)),
            (1, 1),
            paint,
            False,
            up,
        )
        field = damage.Uv1Field(
            [shatter_paint, clean_paint],
            damage.Box((-1, -1, -2), (1, 1, 2)),
            lamp_tris={0},
            decal_alpha=alpha,
            decal_blue=blue,
        )
        # Non-lamp paint query on (12, 15) must skip the shatter-blob chart and land on clean paint.
        paint_hit = field.lookup((0.6, 0.45, 1.75), (12, 15), paint, False, normal=up, lamp=False)
        self.assertIsNotNone(paint_hit)
        self.assertGreater(paint_hit[0][0], 0.9)
        # Lit-lamp query still gets the shatter-blob chart so broken lamps show cracks.
        lamp_hit = field.lookup((0.6, 0.45, 1.75), (12, 15), paint, False, normal=up, lamp=True)
        self.assertIsNotNone(lamp_hit)
        self.assertAlmostEqual(lamp_hit[0][0], 0.643, delta=0.01)

    def test_paint_mat_prefers_shared_exterior_paint_when_present(self):
        plan = object.__new__(damage.DamagePlan)
        plan.f2d = forza2dsf
        ext_paint = SHARED_EXTERIOR["paint"]
        ext_field = SimpleNamespace(uv1=SimpleNamespace(groups={("m", ext_paint): object()}))
        full_field = SimpleNamespace(uv1=SimpleNamespace(groups={("m", plan.f2d.PAINT): object()}))
        self.assertEqual(plan._paint_mat(ext_field), ext_paint)
        self.assertEqual(plan._paint_mat(full_field), plan.f2d.PAINT)


class CoarsePartSpans(unittest.TestCase):
    """Issue #1389: coarse-LOD part_spans inherit finest-LOD physical spans and
    single-proved FH4 rear doors qualify via ALL_DOOR_ROLES."""

    def test_part_spans_ref_preserves_finest_span_against_backing_quad(self):
        import numpy as np

        from dsfforza.convert.damage.parts import part_spans, part_trim

        wing, absent, chassis = (13, 15), (14, 16), (0, 0)
        # Finest LOD: one continuous wing component spanning z in [0.8, 2.0] on +x.
        fine_tris = [(1, 0, (0.8, 0.0, 0.85)), (1, 1, (0.8, 0.0, 1.95))]
        fine_span = part_spans([(fine_tris, [0.25, 0.25], [0, 0], [wing, wing])], {wing})
        self.assertAlmostEqual(fine_span[wing][0], 0.85)
        self.assertAlmostEqual(fine_span[wing][1], 1.95)

        # Coarse LOD: 0.43 m2 backing quad at z in [0.2, 0.5] out-areas two split
        # painted wing pieces (0.24 m2 and 0.12 m2) at z in [0.85, 2.0].
        coarse_cents = np.array(
            [
                [0.72, -0.1, 0.20],
                [0.72, -0.1, 0.48],
                [0.80, 0.0, 0.95],
                [0.80, 0.0, 2.00],
                [0.78, 0.0, 0.85],
                [0.78, 0.0, 1.95],
            ]
        )
        coarse_arr = ("arr", [(2, 2), (3, 4)], coarse_cents)
        coarse_areas = [0.215, 0.215, 0.12, 0.12, 0.06, 0.06]
        coarse_comps = [0, 0, 1, 1, 2, 2]
        coarse_labels = [wing] * 6

        # Without ref: backing quad hijacks span and trims all 4 wing triangles to chassis.
        hijacked = part_spans([(coarse_arr, coarse_areas, coarse_comps, coarse_labels)], {wing, absent})
        self.assertAlmostEqual(hijacked[wing][1], 0.48)
        self.assertEqual(
            part_trim(coarse_arr, coarse_areas, coarse_comps, coarse_labels, hijacked, chassis),
            [wing, wing, chassis, chassis, chassis, chassis],
        )

        # With ref=fine_span: present wing inherits finest span (absent part omitted),
        # trimming the backing quad to chassis and keeping all 4 wing triangles.
        ref = {wing: fine_span[wing], absent: (-1.0, 0.0, -1.0, 0.7, -0.2, 0.2)}
        anchored = part_spans([(coarse_arr, coarse_areas, coarse_comps, coarse_labels)], {wing, absent}, ref=ref)
        self.assertEqual(anchored, {wing: fine_span[wing]})
        self.assertEqual(
            part_trim(coarse_arr, coarse_areas, coarse_comps, coarse_labels, anchored, chassis),
            [chassis, chassis, wing, wing, wing, wing],
        )

    @staticmethod
    def _side_quad(x, y0, y1, z0, z1):
        """A vertical quad in Forza space (x and z negated in DSF)."""
        return [(-x, y0, -z0), (-x, y0, -z1), (-x, y1, -z1), (-x, y1, -z0)]

    @staticmethod
    def _connected_strip_sub(verts: list, mat: str, lod: int, x, y0, y1, z0, z1) -> carbin.SubSection:
        """Append a single vertex-connected 3-segment strip spanning z0..z1."""
        zs = (z0, z0 + 0.05, z1 - 0.05, z1)
        base = len(verts)
        for z in zs:
            verts.append(carbin.Vertex((-x, y0, -z), (0.5, 0.5), (0.0, 0.0), (1.0, 0.0, 0.0)))
            verts.append(carbin.Vertex((-x, y1, -z), (0.5, 0.5), (0.0, 0.0), (1.0, 0.0, 0.0)))
        idx: list[int] = []
        for i in range(len(zs) - 1):
            a, b, c, d = base + 2 * i, base + 2 * i + 2, base + 2 * i + 3, base + 2 * i + 1
            idx.extend([a, b, c, a, c, d])
        return carbin.SubSection(mat, lod, 4, (0.0, 1.0, 0.0, 1.0), idx)

    def _coarse_wing_fixture(self):
        """HOL_CommodoreVK_85 pattern: intact L1 wings, split L2 paint + oversized backing quads."""
        wing_l, wing_r, chassis = (14, 16), (13, 15), (0, 0)
        verts: list[carbin.Vertex] = []
        subs = [
            self._connected_strip_sub(verts, "body_fh4", 1, 0.80, -0.20, 0.25, 0.80, 2.05),
            self._connected_strip_sub(verts, "body_fh4", 1, -0.80, -0.20, 0.25, 0.80, 2.05),
        ]
        l2_quads = [
            ("dsf_trim_art", self._side_quad(0.72, -0.45, 0.45, 0.15, 0.65)),  # +x backing (0.45 m2)
            ("dsf_trim_art", self._side_quad(-0.72, -0.45, 0.45, 0.15, 0.65)),  # -x backing (0.45 m2)
            ("body_fh4", self._side_quad(0.80, -0.20, 0.20, 1.35, 2.05)),  # +x front wing piece (0.28 m2)
            ("body_fh4", self._side_quad(0.80, -0.20, 0.10, 0.82, 1.32)),  # +x rear wing piece (0.15 m2)
            ("body_fh4", self._side_quad(-0.80, -0.20, 0.20, 1.35, 2.05)),  # -x front wing piece (0.28 m2)
            ("body_fh4", self._side_quad(-0.80, -0.20, 0.10, 0.82, 1.32)),  # -x rear wing piece (0.15 m2)
        ]
        l2_subs = []
        for mat, corners in l2_quads:
            base = len(verts)
            verts.extend(carbin.Vertex(p, (0.5, 0.5), (0.0, 0.0), (1.0, 0.0, 0.0)) for p in corners)
            sub = carbin.SubSection(
                mat, 2, 4, (0.0, 1.0, 0.0, 1.0), [base, base + 1, base + 2, base, base + 2, base + 3]
            )
            subs.append(sub)
            l2_subs.append(sub)
        body = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], subs)
        base_plan = _plan(
            {chassis: [(0.0, 0.0, -1.0)], wing_l: [(0.8, 0.0, 1.4)], wing_r: [(-0.8, 0.0, 1.4)]},
            {chassis: 38, wing_l: 33, wing_r: 34},
        )
        shared_field, shared_panels = base_plan.full_field, base_plan.panels

        def make_plan(host_cache, body_sections, vote_counts: list[int]):
            plan = object.__new__(damage.DamagePlan)
            plan.panels = shared_panels
            plan.chassis = chassis
            plan.swinging = set()
            plan.drawn = set()
            plan.full_field = plan.ext_field = shared_field
            plan.forza_box = shared_field.box
            plan.opts = damage.DamageOptions()
            plan._assign, plan._members, plan._finest_spans, plan.report = {}, {}, {}, {}
            plan._host_cache = host_cache
            plan.independent = None
            plan.place = SimpleNamespace(dy=0.0, dz=0.0)
            plan.car = SimpleNamespace(body=body_sections, scene=None)

            def _vote(pts, allowed, *_):
                vote_counts.append(len(pts))
                return [
                    (wing_l if pt[0] > 0 else wing_r) if (wing_l in allowed or wing_r in allowed) else chassis
                    for pt in pts
                ]

            plan._nearest_pairs = _vote
            return plan

        return body, l2_subs, make_plan, wing_l, wing_r, chassis

    def test_coarse_lod_assignment_inherits_finest_spans_and_cache(self):
        body, l2_subs, make_plan, wing_l, wing_r, chassis = self._coarse_wing_fixture()
        shared_cache: dict = {}
        calls1: list[int] = []
        plan1 = make_plan(shared_cache, [body], calls1)
        a1 = plan1.assignment([body], 1)
        self.assertEqual(plan1.swinging, {wing_l, wing_r})
        self.assertEqual(a1[id(body.subsections[0]), 0], wing_l)
        a2 = plan1.assignment([body], 2)
        self.assertEqual(calls1, [12, 12])  # LOD 1 (12 tris) + LOD 2 (12 tris)
        # Backing quads trimmed to chassis; all 4 painted wing pieces stay on 33/34.
        self.assertEqual([a2[id(l2_subs[0]), k] for k in range(2)], [chassis, chassis])
        self.assertEqual([a2[id(l2_subs[1]), k] for k in range(2)], [chassis, chassis])
        self.assertEqual([a2[id(l2_subs[2]), k] for k in range(2)], [wing_l, wing_l])
        self.assertEqual([a2[id(l2_subs[3]), k] for k in range(2)], [wing_l, wing_l])
        self.assertEqual([a2[id(l2_subs[4]), k] for k in range(2)], [wing_r, wing_r])
        self.assertEqual([a2[id(l2_subs[5]), k] for k in range(2)], [wing_r, wing_r])

        # Second DamagePlan reusing shared_field and shared_cache where only LOD 1 is cached
        # hits _assign_cache_get on LOD 1 (zero LOD-1 recomputation) and inherits the cached
        # finest spans on LOD 2, even with a fresh list container `[body]`.
        l2_keys = [k for k in list(shared_cache) if isinstance(k, tuple) and k[0] == "dmg_assign" and k[3] == 2]
        self.assertEqual(len(l2_keys), 1)
        del shared_cache[l2_keys[0]]
        calls2: list[int] = []
        plan2 = make_plan(shared_cache, [body], calls2)
        a2_cached = plan2.assignment([body], 2)
        self.assertEqual(calls2, [12])  # LOD 1 served from cache; only LOD 2 voted
        self.assertEqual([a2_cached[id(l2_subs[0]), k] for k in range(2)], [chassis, chassis])
        self.assertEqual([a2_cached[id(l2_subs[2]), k] for k in range(2)], [wing_l, wing_l])
        self.assertEqual([a2_cached[id(l2_subs[5]), k] for k in range(2)], [wing_r, wing_r])

    def test_budget_retry_subset_inherits_cached_finest_spans(self):
        # Retry plan hits _assign_cache_get on `car.body` LOD 1, then calls
        # `assignment(outside, 2)` via the fixed-section subset shortcut at LOD 1 and must
        # still inherit `car.body`'s cached finest spans at LOD 2.
        body, l2_subs, make_plan, wing_l, wing_r, chassis = self._coarse_wing_fixture()
        interior = _quad_section("interior", [("black", self._side_quad(0.40, -0.10, 0.20, -0.30, 0.30))])
        full_body = [body, interior]
        outside = [body]
        retry_cache: dict = {}
        calls_r1: list[int] = []
        r1 = make_plan(retry_cache, full_body, calls_r1)
        r1.assignment(full_body, 1)
        self.assertEqual(calls_r1, [12])

        calls_r2: list[int] = []
        r2 = make_plan(retry_cache, full_body, calls_r2)
        r2.assignment(full_body, 1)  # cache hit on full_body LOD 1
        self.assertEqual(calls_r2, [])
        a2_sub = r2.assignment(outside, 2)  # LOD 1 via subset shortcut, LOD 2 computed
        self.assertEqual(calls_r2, [12])
        self.assertEqual([a2_sub[id(l2_subs[0]), k] for k in range(2)], [chassis, chassis])
        self.assertEqual([a2_sub[id(l2_subs[1]), k] for k in range(2)], [chassis, chassis])
        self.assertEqual([a2_sub[id(l2_subs[2]), k] for k in range(2)], [wing_l, wing_l])
        self.assertEqual([a2_sub[id(l2_subs[3]), k] for k in range(2)], [wing_l, wing_l])
        self.assertEqual([a2_sub[id(l2_subs[4]), k] for k in range(2)], [wing_r, wing_r])
        self.assertEqual([a2_sub[id(l2_subs[5]), k] for k in range(2)], [wing_r, wing_r])

    def test_single_proved_fh4_rear_door_stays_swinging_without_partner(self):
        from dsfforza.convert import fh4_glass

        rear_l, rear_r, chassis = (10, 12), (9, 11), (0, 0)
        # Proved boneDoorLR (+x, role 54) has 0.54 m2 (> PART_MIN_AREA); unproved partner
        # role 55 is present in UPVH (_partner is not None) but has only 0.04 m2 (< PART_MIN_AREA).
        body = _quad_section(
            "body",
            [
                ("body_fh4", self._side_quad(0.85, -0.20, 0.40, -1.10, -0.20)),  # +x rear door (0.54 m2)
                ("body_fh4", self._side_quad(-0.85, -0.20, 0.00, -0.80, -0.60)),  # -x small patch (0.04 m2)
            ],
        )
        origin_lr = fh4_glass.DoorDraw(0, "p", 0, "Doors", "doorlr", "carpaint_standard", "boneDoorLR", ())
        s0 = body.subsections[0]
        body.subsections[0] = fh4_glass.DoorSection(
            s0.material, s0.lod, s0.index_type, s0.uv_transform, s0.indices, origin_lr
        )

        plan = _plan(
            {chassis: [(0.0, 0.0, 0.0)], rear_l: [(0.85, 0.1, -0.65)], rear_r: [(-0.85, -0.1, -0.70)]},
            {chassis: 38, rear_l: 54, rear_r: 55},
        )
        for p in plan.panels.values():
            p.part = 1
            p.records = [SimpleNamespace(hinge=0)]
        plan._host_free_mesh = True
        plan._assign, plan._members, plan._finest_spans, plan.report = {}, {}, {}, {}
        plan._host_cache = plan.independent = None
        plan.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan.car = SimpleNamespace(
            body=[body],
            scene=SimpleNamespace(door_bones=("boneDoorLR",), door_panes=(), exterior_backing=()),
        )
        plan._nearest_pairs = lambda pts, allowed, *_: [
            rear_l if (pt[0] > 0 and rear_l in allowed) else rear_r if (pt[0] < 0 and rear_r in allowed) else chassis
            for pt in pts
        ]
        plan.assignment([body], 1)
        self.assertIn(rear_l, plan.swinging)
        self.assertNotIn(rear_r, plan.swinging)

    def test_majority_side_glass_prefers_section_majority_door_in_overlap(self):
        # When rear door (54) and front door (31) spans overlap by PART_MARGIN at the B-pillar,
        # a glassLF triangle inside both stays on its section's majority door (31) even if 54
        # appears earlier in span order.
        front_l, rear_l, chassis = (8, 10), (10, 12), (0, 0)
        verts: list[carbin.Vertex] = []
        subs = [
            self._connected_strip_sub(verts, "body_fh4", 1, 0.85, -0.20, 0.30, -1.10, -0.12),  # rear 54 first
            self._connected_strip_sub(verts, "body_fh4", 1, 0.85, -0.20, 0.30, -0.10, 0.90),  # front 31 second
        ]
        body = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], subs)
        # glassLF has a main front pane (z in [0.10, 0.70]) and a B-pillar-edge pane
        # (z in [-0.11, -0.09]) inside BOTH rear_l [-1.13, -0.09] and front_l [-0.13, 0.93].
        glass_lf = _quad_section(
            "glassLF",
            [
                ("window", self._side_quad(0.80, 0.25, 0.55, 0.10, 0.70)),
                ("window", self._side_quad(0.80, 0.25, 0.55, -0.11, -0.09)),
            ],
        )
        plan = _plan(
            {chassis: [(0.0, 0.0, 0.0)], front_l: [(0.85, 0.0, 0.40)], rear_l: [(0.85, 0.0, -0.60)]},
            {chassis: 38, front_l: 31, rear_l: 54},
        )
        plan._assign, plan._members, plan._finest_spans, plan.report = {}, {}, {}, {}
        plan._host_cache = plan.independent = None
        plan.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan.car = SimpleNamespace(
            body=[body, glass_lf], scene=SimpleNamespace(door_bones=(), door_panes=(), exterior_backing=())
        )
        plan._nearest_pairs = lambda pts, allowed, *_: [
            front_l if (pt[2] >= -0.11 and front_l in allowed) else rear_l if rear_l in allowed else chassis
            for pt in pts
        ]
        assigned = plan.assignment([body, glass_lf], 1)
        self.assertEqual(plan.swinging, {front_l, rear_l})
        for sub in glass_lf.subsections:
            self.assertEqual([assigned[id(sub), k] for k in range(2)], [front_l, front_l])


if __name__ == "__main__":
    unittest.main()
