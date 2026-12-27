"""FH4 exterior rigid lid companions and final damage votes (#1161)."""

import unittest
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
from tests.test_damage import _plan

from dsfforza.convert import fh4, fh4_glass, lights
from dsfforza.convert.damage.plan import _AssignMap
from dsfforza.convert.forza2dsf.car import SceneInputs
from dsfforza.formats import carbin

CHASSIS, HOOD, BOOT = (0, 0), (18, 21), (19, 22)


def _bind(kind="Trunk", section="body", bone="boneTrunk", tech="chrome", *, transform=None, index=0, skin=0):
    bone = SimpleNamespace(name=bone, transform=np.eye(4) if transform is None else transform)
    model = SimpleNamespace(skeleton=SimpleNamespace(bones=[bone]))
    mesh = SimpleNamespace(bone_index=index, skinning_elements_count=skin)
    return fh4._lid_bind(kind, section, tech, model, mesh)


def _draw(sections, section, bind, *, lod=3, **kwargs):
    points = [(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)]
    vertices = [carbin.Vertex(p, (0, 0), (0, 0), (0, 0, 1)) for p in points]
    fh4.add(sections, section, lod, "chrome", vertices, np.array([0, 1, 2, 0, 2, 3]), lid_bind=bind, **kwargs)
    return sections[section].subsections[-1]


class SourceLids(unittest.TestCase):
    def test_exact_bind_to_emitted_skin_or_liner_across_lods(self):
        sections = {}
        # LP670-4 SV reverses the ordinary bone names. Source order is irrelevant.
        accessory = _draw(sections, "body", _bind("Hood", bone="BONETRUNK"))
        _draw(sections, "body", _bind("Trunk", bone="boneTrunk"))
        _draw(sections, "body", _bind("Hood", bone="boneHood"))
        matrix = np.eye(4)
        matrix[0, 1] = np.nextafter(0.0, 1.0)
        _draw(sections, "body", _bind("Hood", transform=matrix))
        _draw(sections, "body", _bind("Hood"), lod=5)
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 3)), [])
        skin = _bind("Hood", "hooda", "boneTrunk")
        liner = _draw(sections, "hooda", skin, lod=1, assembly="hoodliner")
        _draw(sections, "hooda", skin, lod=2)
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 3)), [(accessory, 4)])
        self.assertEqual(replace(liner).assembly, "hoodliner")
        self.assertEqual(replace(accessory).lid_bind, accessory.lid_bind)
        _draw(sections, "trunk", _bind(section="trunk"))
        self.assertEqual(list(fh4.lid_accessories(list(sections.values()), body, 3)), [])

    def test_no_skinning_roots_descendants_or_invalid_indices(self):
        for bone in ("root", "<root>", "boneTrunkSpindle", "boneMirrorLF", "boneDoorLF"):
            self.assertIsNone(_bind(bone=bone))
        for index in (-1, 1):
            self.assertIsNone(_bind(index=index))
        self.assertIsNone(_bind(skin=1))

    def test_special_draws_keep_their_own_routes(self):
        for kind in ("PrimaryLights", "SecondaryLights", "Plate", "Doors", "BumperF", "Platform"):
            self.assertIsNone(_bind(kind))
        for name in ("wing_fh4_boneTrunk", "glassR", "mirrorL", "mirrorR", "headlightL", "interior"):
            self.assertIsNone(_bind(section=name))
        for tech in (*lights.TECHNIQUE_FUNCTION, "detail_glass_fh4", "lights_body"):
            self.assertIsNone(_bind(tech=tech), tech)
        door = _draw({}, "body", _bind(), origin=object())
        self.assertIsInstance(door, fh4_glass.DoorSection)


def _assignment(*, fast=False, missing=False, scene=True):
    sections = {}
    vent = _draw(sections, "body", _bind())
    _draw(sections, "trunk", _bind(section="trunk"), lod=1)
    fields = {CHASSIS: [(0, 0, 0)], HOOD: [(0, 0, 1)]}
    if not missing:
        fields[BOOT] = [(0, 0, -1)]
    plan = _plan(fields, {CHASSIS: 38, HOOD: 4, BOOT: 5})
    plan.car = SimpleNamespace(body=list(sections.values()), scene=SceneInputs([], {}, []) if scene else None)
    plan.place = SimpleNamespace(dy=0.0, dz=0.0)
    plan._assign, plan._members, plan.report, plan._host_cache, plan._grids = {}, {}, {}, {}, {}
    if fast:
        plan._nearest_pairs_arrays = lambda points, *_: [CHASSIS] * len(points)
    else:
        plan._nearest_pairs = lambda points, *_: [CHASSIS] * len(points)
    return plan, vent


class DamageLids(unittest.TestCase):
    def test_moving_draw_does_not_enlarge_lid_box_or_change_mirror_inputs(self):
        plan, vent = _assignment(fast=True)
        plan.independent = None
        # The skin is present only at LOD1. The LOD3 draw attaches to it,
        # but its vertices must not become the hinge or collision envelope.
        body = plan.car.body
        votes = plan.assignment(body, 3)
        self.assertEqual(votes.sub_pairs(id(vent)), {BOOT})
        plan.boxes = {BOOT: [(0, 1, 0)], HOOD: [(1, 2, 3)]}
        plan._restore_lid_boxes(votes, 3)
        self.assertEqual(set(plan.boxes), {CHASSIS, HOOD})
        self.assertEqual(len(plan.boxes[CHASSIS]), 4)
        self.assertEqual(plan.boxes[HOOD], [(1, 2, 3)])

    def test_uniform_and_individual_votes_membership_and_warm_cache(self):
        for fast in (True, False):
            with self.subTest(fast=fast):
                plan, vent = _assignment(fast=fast)
                body = plan.car.body
                result = plan.assignment(body, 3)
                self.assertEqual(len(result), 2)
                self.assertEqual(result._extra, {})
                self.assertEqual(result._uniform[id(vent)], (BOOT, 2))
                self.assertEqual(plan._members[id(body), 3], {BOOT: {id(body[0])}})
                self.assertEqual(plan.report["sections"]["3"]["body"], {plan.label(BOOT): 2})
                plan._assign.clear()
                plan._members.clear()
                plan.report.clear()
                self.assertIs(plan.assignment(body, 3), result)
                self.assertEqual(plan._members[id(body), 3], {BOOT: {id(body[0])}})
                self.assertEqual(plan.report["sections"]["3"]["body"], {plan.label(BOOT): 2})

    def test_no_field_no_host_panel_or_no_scene_keeps_original_vote(self):
        for missing, scene in ((True, True), (False, False)):
            plan, vent = _assignment(missing=missing, scene=scene)
            if missing:
                plan.panels.pop(BOOT)
            labels = plan.assignment(plan.car.body, 3)
            self.assertEqual(labels.sub_pairs(id(vent)), {CHASSIS})
        plan, vent = _assignment(missing=True)
        self.assertEqual(plan.assignment(plan.car.body, 3).sub_pairs(id(vent)), {CHASSIS})

    def test_mixed_array_replaced_without_losing_unrelated_counts(self):
        votes = _AssignMap()
        sub = _draw({}, "body", _bind())
        other = (1, 2)
        votes.set_sub_array(id(sub), np.array([0, 1]), [CHASSIS, other])
        counts = Counter({CHASSIS: 3, other: 1})
        votes.reassign_sub(sub, BOOT, counts)
        self.assertEqual(votes.sub_pairs(id(sub)), {BOOT})
        self.assertEqual(len(votes), 2)
        self.assertEqual(dict(counts), {CHASSIS: 2, BOOT: 2})
