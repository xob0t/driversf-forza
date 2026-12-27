"""FH4 exterior lid companions and final damage votes (#1161, #1218)."""

import struct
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

    def test_no_unresolved_skinning_roots_descendants_or_invalid_indices(self):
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


class SkinnedLids(unittest.TestCase):
    def setUp(self):
        self.transform = np.eye(4)
        self.transform[3, 2] = 1.5
        self.bones = [
            SimpleNamespace(name="<root>", parent_index=-1),
            SimpleNamespace(name="boneTrunk", parent_index=0, transform=self.transform),
            SimpleNamespace(name="boneWingLF", parent_index=1),
            SimpleNamespace(name="boneWingRF", parent_index=4),
            SimpleNamespace(name="boneWing", parent_index=1),
        ]
        # Signed base, index-buffer subrange and a hole. Vertex 1 belongs to another draw.
        ib = SimpleNamespace(stride=2, length=4, stream=struct.pack("<4H", 0, 5, 7, 8))
        self.mesh = SimpleNamespace(
            bone_index=0,
            skinning_elements_count=2,
            skinning_data_buffer_id=7,
            start_index_location=1,
            index_count=3,
            base_vertex_location=-5,
        )
        self.data = bytearray(struct.pack("<IIH2xI", 4, 32, 8, 34))
        self.data.extend(struct.pack("<4e", 0.1, 2, 0.9, 3))
        self.data.extend(struct.pack("<4e", 1, 0, 0, 0))
        self.data.extend(struct.pack("<4e", 1, 2, 0, float("nan")))
        self.data.extend(struct.pack("<4e", 1, 3, 0, 0))
        self.model = SimpleNamespace(
            skeleton=SimpleNamespace(bones=self.bones), index_buffer=ib, skin_buffers={0: b"", 7: self.data}
        )

    def bind(self, *, kind="Trunk", part="wing", tech="chrome", aero=None):
        return fh4._lid_bind(kind, "body", tech, self.model, self.mesh, part=part, aero=aero)

    def test_half_weights_padding_and_exact_emitted_owner(self):
        left, _, right, _ = struct.unpack_from("<4e", self.data, 16)
        self.assertNotEqual(left + right, 1)
        bind = self.bind()
        self.assertEqual(bind, _bind(transform=self.transform))
        sections = {}
        wing = _draw(sections, "body", bind)
        _draw(sections, "trunk", _bind(section="trunk"))
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 3)), [])
        _draw(sections, "trunk", _bind(section="trunk", transform=self.transform), lod=1)
        self.assertEqual(list(fh4.lid_accessories(body, body, 3)), [(wing, 5)])
        self.assertIsNone(self.bind(kind="Hood"))
        self.bones[1].name = "BONEHOOD"
        self.assertEqual(self.bind(kind="Hood"), _bind("Hood", bone="boneHood", transform=self.transform))

    def test_mixed_root_cycle_and_distinct_lids(self):
        for parent in (0, 3, 9, -1):
            self.bones[4].parent_index = parent
            self.assertIsNone(self.bind())
        self.bones[2].parent_index = 0
        self.bones[4].parent_index = 0
        self.assertIsNone(self.bind())
        self.bones[2].parent_index = 1
        for name in ("boneHood", "boneTrunk"):
            self.bones[4].name = name
            self.assertIsNone(self.bind())

    def test_active_bone_or_parent_and_other_routes(self):
        for name in ("boneWingRF", "boneWing", "boneTrunk"):
            self.assertIsNone(self.bind(aero=SimpleNamespace(affected_bones={name})))
        self.assertIsNotNone(self.bind(aero=SimpleNamespace(affected_bones={"other"})))
        self.assertIsNone(self.bind(part="vent"))
        self.assertIsNone(self.bind(tech="lights_body"))
        self.assertIsNone(self.bind(kind="Doors"))

    def test_invalid_weights_and_bones_in_last_referenced_vertex(self):
        for w in (0, -1, float("nan"), float("inf")):
            struct.pack_into("<2e", self.data, 40, w, 3)
            self.assertIsNone(self.bind())
        for index in (0, -1, 5, 2.5, float("nan"), float("inf")):
            struct.pack_into("<2e", self.data, 40, 1, index)
            self.assertIsNone(self.bind())

    def test_bad_layout_and_buffer_bounds(self):
        self.model.index_buffer.stream = self.model.index_buffer.stream[:-1]
        self.assertIsNone(self.bind())
        self.model.index_buffer.stride = 4
        self.model.index_buffer.stream = struct.pack("<4I", 0, 5, 7, 8)
        self.assertIsNotNone(self.bind())
        for field, value in (
            ("base_vertex_location", -6),
            ("base_vertex_location", -4),
            ("start_index_location", 2),
            ("index_count", 0),
            ("skinning_data_buffer_id", 8),
        ):
            old = getattr(self.mesh, field)
            setattr(self.mesh, field, value)
            self.assertIsNone(self.bind(), field)
            setattr(self.mesh, field, old)
        for pos, value in ((12, 35), (8, 4), (4, 31), (0, 3)):
            bad = self.data.copy()
            struct.pack_into("<I", bad, pos, value)
            self.model.skin_buffers[7] = bad
            self.assertIsNone(self.bind(), pos)
        for data in (None, self.data[:15], self.data[:-1]):
            self.model.skin_buffers[7] = data
            self.assertIsNone(self.bind())
        del self.mesh.skinning_data_buffer_id
        self.assertIsNone(self.bind())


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
