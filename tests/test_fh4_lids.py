"""FH4 exterior lid companions and final damage votes (#1161, #1218)."""

import struct
import unittest
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
from tests.test_damage import _plan

from dsfforza.convert import fh4, fh4_forzavista, fh4_glass, lights
from dsfforza.convert.damage.plan import _AssignMap
from dsfforza.convert.fh4.lids import LidSection, RootLidTracker, _root_accessory_tokens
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

    def test_passive_covers_follow_their_rigid_lid(self):
        for kind, section, role in (("Hood", "hooda", 4), ("Trunk", "trunk", 5)):
            bone = "bone" + kind
            sections = {}
            _draw(sections, section, _bind(kind, section, bone))
            cover = _draw(sections, "body", _bind(kind, bone=bone, tech="detail_glass_fh4"))
            body = list(sections.values())
            self.assertEqual(list(fh4.lid_accessories(body, body, 3)), [(cover, role)])
            self.assertIsNone(_bind(kind, bone="root", tech="detail_glass_fh4"))

    def test_covered_tach_needle_uses_the_covers_parent_transform(self):
        hood = SimpleNamespace(name="boneHood", transform=np.eye(4))
        tach = SimpleNamespace(name="boneTach", parent_index=0)
        mesh = SimpleNamespace(bone_index=1, skinning_elements_count=0, levels_of_detail=2)
        cover = SimpleNamespace(
            name="glassTachCluster_a_LODS0",
            bone_index=0,
            skinning_elements_count=0,
            levels_of_detail=2,
            material_id=0,
            render_pass=0x1C,
        )
        fields = {k: SimpleNamespace(value=v) for k, v in fh4.CLEAR_GAUGE_GLASS.items()}
        mat = SimpleNamespace(name="gls", params=SimpleNamespace(shader_name="int_simpleglass", parameters=fields))
        model = SimpleNamespace(skeleton=SimpleNamespace(bones=[hood, tach]), meshes=[mesh, cover], materials=[mat])

        def bind():
            return fh4._lid_bind("Hood", "body", "dsf_trim_art", model, mesh, part="tach")

        self.assertEqual(bind(), _bind("Hood", bone="boneHood"))
        cover.render_pass = 0x11
        self.assertIsNone(bind())
        cover.render_pass = 0x1C
        mat.name = "gls_clear"
        self.assertIsNone(bind())
        mat.name = "gls"
        tach.parent_index = -1
        self.assertIsNone(bind())

    def test_special_draws_keep_their_own_routes(self):
        for kind in ("PrimaryLights", "SecondaryLights", "Plate", "Doors", "BumperF", "Platform"):
            self.assertIsNone(_bind(kind))
        for name in ("wing_fh4_boneTrunk", "glassR", "mirrorL", "mirrorR", "headlightL", "interior"):
            self.assertIsNone(_bind(section=name))
        for tech in (lights.TECHNIQUE_FUNCTION.keys() - {"detail_glass_fh4"}) | {"lights_body"}:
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


def _root_model(bone="root", *, index=0, skin=0):
    bones = [SimpleNamespace(name=bone, transform=np.eye(4))]
    model = SimpleNamespace(skeleton=SimpleNamespace(bones=bones))
    mesh = SimpleNamespace(bone_index=index, skinning_elements_count=skin, name="")
    return model, mesh


def _quad(x0, x1, y, z0, z1):
    return [(x0, y, z0), (x0, y, z1), (x1, y, z1), (x1, y, z0)], np.array([0, 1, 2, 0, 2, 3])


def _add_poly(sections, name, lod, points, indices, *, tech="chrome", **kwargs):
    vertices = [carbin.Vertex(p, (0, 0), (0, 0), (0, 1, 0)) for p in points]
    fh4.add(sections, name, lod, tech, vertices, indices, **kwargs)
    return sections[name].subsections[-1]


class RootVoronoiLids(unittest.TestCase):
    def _record_quad(
        self,
        tracker,
        sections,
        *,
        kind,
        ext_name,
        mesh_name,
        part,
        lods,
        pts,
        idx,
        bone="root",
        tech="chrome",
        skin=0,
        lid_bind=None,
        **add_kwargs,
    ):
        model, mesh = _root_model(bone, skin=skin)
        mesh.name = mesh_name
        subs = [
            _add_poly(sections, ext_name, lod, pts, idx, tech=tech, lid_bind=lid_bind, **add_kwargs) for lod in lods
        ]
        tracker.record(kind, ext_name, tech, model, mesh, part, lid_bind, subs)
        return subs

    def test_token_filter_accepts_joined_lid_accessories_and_rejects_others(self):
        for kind, name in (
            ("hood", "hoodBadge_a_LODS0"),
            ("hood", "hoodBadge_a_LODS0|hood_a_LODS0"),
            ("hood", "hoodVent_a_LOD2|hoodTrim_a_LOD2"),
            ("trunk", "trunkBadge_a_LODS0|trunkEmblem_a_LODS0|trunk_a_LODS0"),
            ("trunk", "trunkHandle_a_LODS0"),
            ("hood", "hoodHoneycomb_a_LODS0"),
            ("trunk", "trunkDiamond_a_LODS0"),
        ):
            self.assertTrue(_root_accessory_tokens(name, kind), (kind, name))
        for kind, name in (
            ("hood", "hood_a_LODS0"),
            ("trunk", "trunk_a_LODS0"),
            ("hood", "trunkBadge_a_LODS0"),
            ("trunk", "hoodBadge_a_LODS0"),
            ("hood", "grille_a_LODS0|hoodHoneycomb_a_LODS0"),
            ("hood", "hoodLatchLowerLF_LODS0|hoodLatchLowerRF_LODS0"),
            ("trunk", "wing_a_LODS0"),
            ("trunk", "trunkCustom_a_LODS0|trunk_a_LODS0"),
            ("hood", "hoodLivery_a_LODS0"),
        ):
            self.assertFalse(_root_accessory_tokens(name, kind), (kind, name))

    def test_unanimous_voronoi_acceptance_stacked_accessories_and_wheel_ignored(self):
        sections = {}
        tracker = RootLidTracker()
        # Bonnet skin at y=0, z in [-2, -1], x in [-0.6, 0.6]; competing chassis at z in [-1, 1].
        hood_pts, hood_idx = _quad(-0.6, 0.6, 0.0, -2.0, -1.0)
        body_pts, body_idx = _quad(-0.6, 0.6, 0.0, -1.0, 1.0)
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="hooda",
            mesh_name="hood_a_LODS0",
            part="hood",
            lods=(1, 2),
            pts=hood_pts,
            idx=hood_idx,
        )
        _add_poly(sections, "body", 1, body_pts, body_idx)
        _add_poly(sections, "body", 2, body_pts, body_idx)
        # Wheel section sits at the origin (including near z=-1.5 if oversized) and must never compete.
        wheel_pts, wheel_idx = _quad(-0.2, 0.2, 0.005, -1.7, -1.3)
        _add_poly(sections, "wheel", 1, wheel_pts, wheel_idx)
        _add_poly(sections, "wheel", 2, wheel_pts, wheel_idx)
        # Two stacked accessories on the bonnet (trim at y=0.01, badge at y=0.02 right on top of trim).
        trim_pts, trim_idx = _quad(-0.1, 0.1, 0.01, -1.6, -1.4)
        badge_pts, badge_idx = _quad(-0.05, 0.05, 0.02, -1.55, -1.45)
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="hoodTrim_a_LODS0",
            part="hoodtrim",
            lods=(1, 2),
            pts=trim_pts,
            idx=trim_idx,
            assembly="hoodliner",
        )
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="hoodBadge_a_LODS0|hood_a_LODS0",
            part="hoodbadge",
            lods=(1, 2),
            pts=badge_pts,
            idx=badge_idx,
        )
        tracker.bind(sections)
        body = [sec for name, sec in sections.items() if name != "wheel"]
        for lod in (1, 2):
            bound = list(fh4.lid_accessories(body, body, lod))
            self.assertEqual(len(bound), 2)
            self.assertEqual({role for _, role in bound}, {4})
            self.assertEqual(sum(1 for sub, _ in bound if sub.assembly == "hoodliner"), 1)
            for sub, _ in bound:
                self.assertIsInstance(sub, LidSection)
                self.assertEqual(replace(sub).lid_bind, sub.lid_bind)

    def test_single_vertex_overhang_and_equidistant_tie_rejected(self):
        for z_tip in (-0.99, -1.0):
            with self.subTest(z_tip=z_tip):
                sections = {}
                tracker = RootLidTracker()
                hood_pts, hood_idx = _quad(-0.5, 0.5, 0.0, -2.0, -1.0)
                body_pts, body_idx = _quad(-0.5, 0.5, 0.0, -1.0, 0.0)
                self._record_quad(
                    tracker,
                    sections,
                    kind="Hood",
                    ext_name="hooda",
                    mesh_name="hood_a_LODS0",
                    part="hood",
                    lods=(1,),
                    pts=hood_pts,
                    idx=hood_idx,
                )
                _add_poly(sections, "body", 1, body_pts, body_idx)
                # Two vertices strictly over the bonnet; one vertex reaches the seam (tie) or overhangs.
                pts = [(-0.05, 0.01, -1.4), (0.05, 0.01, -1.4), (0.0, 0.01, z_tip)]
                self._record_quad(
                    tracker,
                    sections,
                    kind="Hood",
                    ext_name="body",
                    mesh_name="hoodBadge_a_LODS0",
                    part="hoodbadge",
                    lods=(1,),
                    pts=pts,
                    idx=np.array([0, 1, 2]),
                )
                tracker.bind(sections)
                body = list(sections.values())
                self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [])

    def test_triangle_centroid_rejection_even_when_all_vertices_closer_to_lid(self):
        sections = {}
        tracker = RootLidTracker()
        # Two bonnet strips at x=-0.5 and x=+0.5; a competing body post rises at x=0 between them.
        left_pts, left_idx = _quad(-0.6, -0.4, 0.0, -1.6, -1.4)
        right_pts, right_idx = _quad(0.4, 0.6, 0.0, -1.6, -1.4)
        post_pts, post_idx = _quad(-0.05, 0.05, 0.05, -1.55, -1.45)
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="hooda",
            mesh_name="hood_a_LODS0",
            part="hood",
            lods=(1,),
            pts=left_pts,
            idx=left_idx,
        )
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="hooda",
            mesh_name="hood_a_LODS0",
            part="hood",
            lods=(1,),
            pts=right_pts,
            idx=right_idx,
        )
        _add_poly(sections, "body", 1, post_pts, post_idx)
        # All 3 vertices sit right over the bonnet strips (d_lid=0.01 << d_comp>=0.35),
        # while the centroid (0.0, 0.01, -1.5) sits right under the body post (d_comp=0.04 << d_lid=0.40)!
        tri_pts = [(-0.5, 0.01, -1.55), (-0.5, 0.01, -1.45), (0.5, 0.01, -1.50)]
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="hoodTrim_a_LODS0",
            part="hoodtrim",
            lods=(1,),
            pts=tri_pts,
            idx=np.array([0, 1, 2]),
        )
        tracker.bind(sections)
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [])

    def test_fixed_point_rejects_candidate_stacked_on_stationary_candidate(self):
        sections = {}
        tracker = RootLidTracker()
        # Trunk skin at z in [1.0, 2.0]; body panel at z in [0.0, 1.0].
        trunk_pts, trunk_idx = _quad(-0.5, 0.5, 0.0, 1.0, 2.0)
        body_pts, body_idx = _quad(-0.5, 0.5, 0.0, 0.0, 1.0)
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lods=(1,),
            pts=trunk_pts,
            idx=trunk_idx,
        )
        _add_poly(sections, "body", 1, body_pts, body_idx)
        # trunkTrim spans across the seam into stationary body -> fails pass 1 and returns to competing set.
        trim_pts, trim_idx = _quad(-0.2, 0.2, 0.05, 0.8, 1.4)
        # trunkBadge sits on top of trunkTrim at y=0.06, z in [1.1, 1.3] (d_lid=0.06, d_trim=0.01) -> fails pass 2!
        badge_pts, badge_idx = _quad(-0.05, 0.05, 0.06, 1.15, 1.25)
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkTrim_a_LODS0",
            part="trunktrim",
            lods=(1,),
            pts=trim_pts,
            idx=trim_idx,
        )
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkBadge_a_LODS0",
            part="trunkbadge",
            lods=(1,),
            pts=badge_pts,
            idx=badge_idx,
        )
        tracker.bind(sections)
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [])

    def test_animated_and_boned_lids_never_overridden(self):
        hood_pts, hood_idx = _quad(-0.5, 0.5, 0.0, -2.0, -1.0)
        trunk_pts, trunk_idx = _quad(-0.5, 0.5, 0.0, 1.0, 2.0)
        hbadge_pts, hbadge_idx = _quad(-0.05, 0.05, 0.01, -1.6, -1.4)
        tbadge_pts, tbadge_idx = _quad(-0.05, 0.05, 0.01, 1.4, 1.6)

        # Hood animated via GR2 clip -> hood excluded, trunk still eligible.
        archive = SimpleNamespace(namelist=lambda: ["Animations/hood_open.gr2"])
        sections = {}
        tracker = RootLidTracker(archive)
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="hooda",
            mesh_name="hood_a_LODS0",
            part="hood",
            lods=(1,),
            pts=hood_pts,
            idx=hood_idx,
        )
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lods=(1,),
            pts=trunk_pts,
            idx=trunk_idx,
        )
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="hoodBadge_a_LODS0",
            part="hoodbadge",
            lods=(1,),
            pts=hbadge_pts,
            idx=hbadge_idx,
        )
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkBadge_a_LODS0",
            part="trunkbadge",
            lods=(1,),
            pts=tbadge_pts,
            idx=tbadge_idx,
        )
        tracker.bind(sections)
        body = list(sections.values())
        self.assertEqual([role for _, role in fh4.lid_accessories(body, body, 1)], [5])

        # Boned trunk skin (even with a root liner) -> trunk excluded.
        sections = {}
        tracker = RootLidTracker()
        boned = _bind("Trunk", "trunk", "boneTrunk")
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lods=(1,),
            pts=trunk_pts,
            idx=trunk_idx,
            bone="boneTrunk",
            lid_bind=boned,
        )
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkBadge_a_LODS0",
            part="trunkbadge",
            lods=(1,),
            pts=tbadge_pts,
            idx=tbadge_idx,
        )
        tracker.bind(sections)
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [])

    def test_multi_lod_consistency_rejects_all_lods_when_one_lod_fails_or_lacks_lid(self):
        # LOD1 stationary on body, LOD2 accidentally closer to trunk -> both LODs rejected.
        sections = {}
        tracker = RootLidTracker()
        trunk_pts, trunk_idx = _quad(-0.5, 0.5, 0.0, 1.0, 2.0)
        body_pts, body_idx = _quad(-0.5, 0.5, 0.0, 0.0, 1.0)
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lods=(1, 2),
            pts=trunk_pts,
            idx=trunk_idx,
        )
        _add_poly(sections, "body", 1, body_pts, body_idx)
        _add_poly(sections, "body", 2, body_pts, body_idx)
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkBadge_a_LODS0",
            part="trunkbadge",
            lods=(1,),
            pts=_quad(-0.05, 0.05, 0.01, 0.4, 0.6)[0],
            idx=trunk_idx,
        )
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkBadge_a_LOD2",
            part="trunkbadge",
            lods=(2,),
            pts=_quad(-0.05, 0.05, 0.01, 1.4, 1.6)[0],
            idx=trunk_idx,
        )
        tracker.bind(sections)
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [])
        self.assertEqual(list(fh4.lid_accessories(body, body, 2)), [])

        # Missing lid skin at LOD2 -> both LOD1 and LOD2 rejected.
        sections = {}
        tracker = RootLidTracker()
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lods=(1,),
            pts=trunk_pts,
            idx=trunk_idx,
        )
        self._record_quad(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkBadge_a_LODS0",
            part="trunkbadge",
            lods=(1, 2),
            pts=_quad(-0.05, 0.05, 0.01, 1.4, 1.6)[0],
            idx=trunk_idx,
        )
        tracker.bind(sections)
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [])
        self.assertEqual(list(fh4.lid_accessories(body, body, 2)), [])

    def test_non_matching_tokens_lights_and_special_sections_untouched(self):
        sections = {}
        tracker = RootLidTracker()
        hood_pts, hood_idx = _quad(-0.5, 0.5, 0.0, -2.0, -1.0)
        badge_pts, badge_idx = _quad(-0.05, 0.05, 0.01, -1.6, -1.4)
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="hooda",
            mesh_name="hood_a_LODS0",
            part="hood",
            lods=(1,),
            pts=hood_pts,
            idx=hood_idx,
        )
        # Non-matching token, light technique, and DoorSection all stay unbound.
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="wing_a_LODS0",
            part="wing",
            lods=(1,),
            pts=badge_pts,
            idx=badge_idx,
        )
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="hoodBadge_a_LODS0",
            part="hoodbadge",
            lods=(1,),
            pts=badge_pts,
            idx=badge_idx,
            tech="lights_body",
        )
        door = self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="hoodTrim_a_LODS0",
            part="hoodtrim",
            lods=(1,),
            pts=badge_pts,
            idx=badge_idx,
            origin=object(),
        )[0]
        tracker.bind(sections)
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [])
        self.assertIsInstance(door, fh4_glass.DoorSection)
        self.assertIsNot(fh4_forzavista.DrivingSection, LidSection)

    def test_rejected_joined_draw_vetoes_standalone_coarser_lod_token_and_dummy_archive(self):
        # Dummy archive without namelist() (as passed by tests/test_fh4_glass.py) must not fail.
        sections = {}
        tracker = RootLidTracker(object())
        hood_pts, hood_idx = _quad(-0.6, 0.6, 0.0, -2.0, -1.0)
        body_pts, body_idx = _quad(-0.6, 0.6, 0.0, -1.0, 1.0)
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="hooda",
            mesh_name="hood_a_LODS0",
            part="hood",
            lods=(1, 2, 3),
            pts=hood_pts,
            idx=hood_idx,
        )
        for lod in (1, 2, 3):
            _add_poly(sections, "body", lod, body_pts, body_idx)
        hc_pts, hc_idx = _quad(-0.1, 0.1, 0.01, -1.6, -1.4)
        # LOD 1 joins hoodHoneycomb with non-accessory grille (like BMW_E46M3_05).
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="grille_a_LODS0|hoodHoneycomb_a_LODS0",
            part="grille",
            lods=(1,),
            pts=hc_pts,
            idx=hc_idx,
        )
        # Standalone coarse LOD draws of hoodHoneycomb sit cleanly over the hood,
        # but must be vetoed so ownership never splits across LODs.
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="hoodHoneycomb_a_LOD2",
            part="hoodhoneycomb",
            lods=(2, 3),
            pts=hc_pts,
            idx=hc_idx,
        )
        # An unrelated standalone badge on the same hood still moves cleanly across all LODs.
        badge_pts, badge_idx = _quad(-0.04, 0.04, 0.01, -1.85, -1.75)
        self._record_quad(
            tracker,
            sections,
            kind="Hood",
            ext_name="body",
            mesh_name="hoodBadge_a_LODS0",
            part="hoodbadge",
            lods=(1, 2, 3),
            pts=badge_pts,
            idx=badge_idx,
        )
        tracker.bind(sections)
        body = list(sections.values())
        for lod in (1, 2, 3):
            bound = list(fh4.lid_accessories(body, body, lod))
            self.assertEqual(len(bound), 1, lod)
            self.assertEqual(bound[0][1], 4)
