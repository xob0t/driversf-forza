"""Unit tests for Car-Damage P0 #2B: lid/door bone parent-walks, mirror child splits,
RootLidTracker expansion, multi-component Fenders wings, and role-124 fixed rear wings."""

from __future__ import annotations

import struct
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from tests.test_damage import _plan

from dsfforza.convert import fh4, fh4_doors, fh4_glass
from dsfforza.convert.damage import hierarchy_gen as hg
from dsfforza.convert.damage.core import Box
from dsfforza.convert.dsf_common import Placement
from dsfforza.convert.fh4.lids import FixedWingSection, RootLidTracker, _lid_bind
from dsfforza.convert.fh4.parts import FenderSection, _is_fender_draw, _mesh_bone_chain
from dsfforza.convert.forza2dsf.car import SceneInputs
from dsfforza.formats import carbin, fh4_skeleton, upvh

CHASSIS = (0, 0)
HOOD = (4, 4)
BOOT = (5, 5)
DOOR_LF = (10, 11)
DOOR_RF = (12, 13)
WING_L = (14, 15)
WING_R = (16, 17)
MIRROR_L = (18, 19)
MIRROR_R = (20, 21)
SPOILER = (22, 23)


def _bone(name: str, *, parent_index: int = -1, transform=None):
    return SimpleNamespace(
        name=name,
        parent_index=parent_index,
        transform=np.eye(4) if transform is None else np.asarray(transform, dtype=float),
    )


def _skeleton_from_edges(edges: dict[str, str | None]) -> fh4_skeleton.Skeleton:
    bones = {name: fh4_skeleton.Bone(parent, np.eye(4), np.eye(4), np.eye(4)) for name, parent in edges.items()}
    return fh4_skeleton.Skeleton("GrannyRootBone", np.diag([1.0, 1.0, -1.0, 1.0]), np.eye(4), bones)


def _quad(x0: float, x1: float, y: float, z0: float, z1: float):
    pts = [(x0, y, z0), (x0, y, z1), (x1, y, z1), (x1, y, z0)]
    return pts, np.array([0, 1, 2, 0, 2, 3], dtype=np.int64)


def _box_section(name: str, lo: tuple[float, float, float], hi: tuple[float, float, float], *, material: str):
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    corners = [
        (x0, y0, z0),
        (x1, y0, z0),
        (x1, y1, z0),
        (x0, y1, z0),
        (x0, y0, z1),
        (x1, y0, z1),
        (x1, y1, z1),
        (x0, y1, z1),
    ]
    tris = [
        0,
        1,
        2,
        0,
        2,
        3,
        4,
        6,
        5,
        4,
        7,
        6,
        0,
        4,
        5,
        0,
        5,
        1,
        2,
        6,
        7,
        2,
        7,
        3,
        0,
        3,
        7,
        0,
        7,
        4,
        1,
        5,
        6,
        1,
        6,
        2,
    ]
    verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in corners]
    sub = carbin.SubSection(material, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, tris)
    return carbin.Section(
        name, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), lod_vertices=verts, subsections=[sub]
    )


def _add_quad(sections, name, lod, pts, idx, *, tech="chrome", **kwargs):
    verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in pts]
    fh4.add(sections, name, lod, tech, verts, idx, **kwargs)
    return sections[name].subsections[-1]


def _make_skinned_model(bones, bone_weights: list[tuple[float, int]], *, attachment="Trunk/wing_a.modelbin"):
    ib = SimpleNamespace(stride=2, length=3, stream=struct.pack("<3H", 0, 1, 2))
    n = max(1, len(bone_weights))
    stride = 4 * n
    data = bytearray(struct.pack("<IIH2xI", 3, 3 * stride, stride, 34))
    row = bytearray()
    for w, bi in bone_weights:
        row.extend(struct.pack("<2e", w, bi))
    for _ in range(3):
        data.extend(row)
    mesh = SimpleNamespace(
        name="part_a_LODS0",
        bone_index=0,
        skinning_elements_count=n,
        skinning_data_buffer_id=1,
        start_index_location=0,
        index_count=3,
        base_vertex_location=0,
        levels_of_detail=2,
        render_pass=0x1C,
    )
    model = SimpleNamespace(
        attachment=(0, attachment),
        skeleton=SimpleNamespace(bones=bones),
        index_buffer=ib,
        skin_buffers={1: bytes(data)},
        meshes=[mesh],
    )
    return model, mesh


class LidParentWalkAndCrossKind(unittest.TestCase):
    def test_unskinned_multilevel_descendant_and_aero_exclusion(self):
        # MER_SLSAMG_11 pattern: boneWing -> bone_wing_strut_001 -> boneTrunk.
        xf = np.eye(4)
        xf[3, 1:3] = (0.95, 1.60)
        bones = [
            _bone("root", parent_index=-1),
            _bone("boneTrunk", parent_index=0, transform=xf),
            _bone("bone_wing_strut_001", parent_index=1),
            _bone("boneWing", parent_index=2),
        ]
        model = SimpleNamespace(skeleton=SimpleNamespace(bones=bones))
        mesh = SimpleNamespace(bone_index=3, skinning_elements_count=0)
        bind = _lid_bind("Trunk", "body", "body_fh4", model, mesh, part="wing")
        self.assertEqual(bind, ("trunk", "bonetrunk", tuple(map(tuple, xf))))
        # Active aero bone excludes the draw from rigid lid binding.
        aero = SimpleNamespace(affected_bones=frozenset({"boneWing"}))
        self.assertIsNone(_lid_bind("Trunk", "body", "body_fh4", model, mesh, part="wing", aero=aero))

    def test_skeleton_gr2_fallback_matches_unique_lid_owner(self):
        # Local modelbin omits boneHood completely, while _skeleton.gr2 parents boneHoodLinerL -> boneHood.
        xf = np.eye(4)
        xf[3, 1:3] = (0.85, -1.20)
        local_bones = [_bone("root", parent_index=-1), _bone("boneHoodLinerL", parent_index=0)]
        skel = _skeleton_from_edges(
            {"GrannyRootBone": None, "root": "GrannyRootBone", "boneHood": "root", "boneHoodLinerL": "boneHood"}
        )
        model_acc = SimpleNamespace(skeleton=SimpleNamespace(bones=local_bones))
        mesh_acc = SimpleNamespace(bone_index=1, skinning_elements_count=0)
        bind_acc = _lid_bind("Hood", "body", "body_fh4", model_acc, mesh_acc, part="hoodlinerl", skeleton=skel)
        self.assertEqual(bind_acc, ("hood", "bonehood", None))

        model_hood = SimpleNamespace(skeleton=SimpleNamespace(bones=[_bone("boneHood", transform=xf)]))
        bind_hood = _lid_bind(
            "Hood", "hooda", "body_fh4", model_hood, SimpleNamespace(bone_index=0, skinning_elements_count=0)
        )
        sections = {}
        _add_quad(sections, "hooda", 1, *_quad(-0.5, 0.5, 0.8, -1.5, -0.5), lid_bind=bind_hood)
        sub_acc = _add_quad(sections, "body", 1, *_quad(-0.4, 0.4, 0.81, -1.4, -0.6), lid_bind=bind_acc)
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [(sub_acc, 4)])

    def test_cross_kind_lid_bones_and_skinned_non_wing_lid_draws(self):
        xf_h = np.eye(4)
        xf_t = np.eye(4)
        xf_t[3, 2] = 1.8
        bones = [
            _bone("root", parent_index=-1),
            _bone("boneHood", parent_index=0, transform=xf_h),
            _bone("boneTrunk", parent_index=0, transform=xf_t),
            _bone("boneHoodChild", parent_index=1),
        ]
        m_hood = SimpleNamespace(skeleton=SimpleNamespace(bones=bones))
        # Fenders/fendersBadge on boneHood (FOR_SVTRaptor_12), Doors/wingCustomLivery on boneTrunk (FOR_FiestaSTRX43_15).
        b_fend = _lid_bind(
            "Fenders",
            "body",
            "chrome",
            m_hood,
            SimpleNamespace(bone_index=1, skinning_elements_count=0),
            part="fendersbadge",
        )
        b_door = _lid_bind(
            "Doors",
            "body",
            "dsf_trim_art",
            m_hood,
            SimpleNamespace(bone_index=2, skinning_elements_count=0),
            part="wingcustomlivery",
        )
        b_plat = _lid_bind(
            "Platform",
            "body",
            "chrome",
            m_hood,
            SimpleNamespace(bone_index=2, skinning_elements_count=0),
            part="bodyemblem",
        )
        b_skirt = _lid_bind(
            "SideSkirts",
            "body",
            "chrome",
            m_hood,
            SimpleNamespace(bone_index=1, skinning_elements_count=0),
            part="skirtlcustom",
        )
        # Non-body sections keep their dedicated routes.
        self.assertIsNone(
            _lid_bind("Doors", "mirrorL", "body_fh4", m_hood, SimpleNamespace(bone_index=1, skinning_elements_count=0))
        )
        self.assertIsNone(
            _lid_bind(
                "PrimaryLights",
                "headlightL",
                "detail_glass_fh4",
                m_hood,
                SimpleNamespace(bone_index=1, skinning_elements_count=0),
            )
        )

        # Skinned non-wing draw uniquely descending from boneHood (HON_CRXMugen_84 hoodCustom).
        sk_model, sk_mesh = _make_skinned_model(bones, [(1.0, 3)], attachment="Hood/hood_a.modelbin")
        b_sk = _lid_bind("Hood", "body", "body_fh4", sk_model, sk_mesh, part="hoodcustom")
        self.assertEqual(b_sk, ("hood", "bonehood", tuple(map(tuple, xf_h))))

        sections = {}
        _add_quad(
            sections,
            "hooda",
            1,
            *_quad(-0.5, 0.5, 0.8, -1.5, -0.5),
            lid_bind=("hood", "bonehood", tuple(map(tuple, xf_h))),
        )
        _add_quad(
            sections,
            "trunk",
            1,
            *_quad(-0.5, 0.5, 0.8, 0.5, 1.5),
            lid_bind=("trunk", "bonetrunk", tuple(map(tuple, xf_t))),
        )
        s_fend = _add_quad(sections, "body", 1, *_quad(-0.2, 0.2, 0.82, -1.0, -0.8), lid_bind=b_fend)
        s_door = _add_quad(sections, "body", 1, *_quad(-0.2, 0.2, 0.82, 0.8, 1.0), lid_bind=b_door)
        s_plat = _add_quad(sections, "body", 1, *_quad(-0.2, 0.2, 0.82, 0.8, 1.0), lid_bind=b_plat)
        s_skirt = _add_quad(sections, "body", 1, *_quad(-0.2, 0.2, 0.82, -1.0, -0.8), lid_bind=b_skirt)
        s_sk = _add_quad(sections, "body", 1, *_quad(-0.2, 0.2, 0.82, -1.0, -0.8), lid_bind=b_sk)
        body = list(sections.values())
        self.assertEqual(
            list(fh4.lid_accessories(body, body, 1)),
            [(s_fend, 4), (s_door, 5), (s_plat, 5), (s_skirt, 4), (s_sk, 4)],
        )

    def test_coarse_lod_carry_forward_and_mock_safety(self):
        # Coarse LOD2 collapsed to root inherits unambiguous LOD1 lid_bind even when emitted before LOD1.
        xf = np.eye(4)
        bones = [_bone("root", parent_index=-1), _bone("boneTrunk", parent_index=0, transform=xf)]
        model = SimpleNamespace(attachment=(0, "Trunk/wing_a.modelbin"), skeleton=SimpleNamespace(bones=bones))
        m_l2 = SimpleNamespace(name="wing_a_LOD2", bone_index=0, skinning_elements_count=0)
        m_l1 = SimpleNamespace(name="wing_a_LODS0", bone_index=1, skinning_elements_count=0)
        sections = {}
        tracker = RootLidTracker()
        bind_t = ("trunk", "bonetrunk", tuple(map(tuple, xf)))
        _add_quad(sections, "trunk", 1, *_quad(-0.5, 0.5, 0.0, 1.0, 2.0), lid_bind=bind_t)
        s_l2 = _add_quad(sections, "body", 2, *_quad(-0.4, 0.4, 0.2, 1.2, 1.8))
        tracker.record("Trunk", "body", "body_fh4", model, m_l2, "wing", None, [s_l2], mat_name="carpaint")
        s_l1 = _add_quad(sections, "body", 1, *_quad(-0.4, 0.4, 0.2, 1.2, 1.8), lid_bind=bind_t)
        tracker.record("Trunk", "body", "body_fh4", model, m_l1, "wing", bind_t, [s_l1], mat_name="carpaint")
        tracker.bind(sections)
        body = list(sections.values())
        self.assertEqual(len(list(fh4.lid_accessories(body, body, 2))), 1)
        self.assertEqual(next(iter(fh4.lid_accessories(body, body, 2)))[1], 5)

        # Mock safety checks across helpers.
        self.assertIsNone(_lid_bind("Trunk", "body", "chrome", Mock(), Mock(), part="wing"))
        self.assertIsInstance(_is_fender_draw("Fenders", "body", Mock(), Mock(), "fenders", Mock()), bool)
        self.assertEqual(_mesh_bone_chain(Mock(), Mock()), ("root",))


class RootLidTrackerWingsAndCompanions(unittest.TestCase):
    @staticmethod
    def _rec(
        tracker,
        sections,
        *,
        kind,
        ext_name,
        mesh_name,
        part,
        lod,
        pts,
        idx,
        bone="root",
        skin=0,
        lid_bind=None,
        att=None,
    ):
        bones = [_bone("root", parent_index=-1), _bone(bone, parent_index=0)] if bone != "root" else [_bone("root")]
        bidx = 1 if bone != "root" else 0
        model = SimpleNamespace(
            attachment=(0, att or f"{kind}/{part}_a.modelbin"),
            skeleton=SimpleNamespace(bones=bones),
        )
        mesh = SimpleNamespace(name=mesh_name, bone_index=bidx, skinning_elements_count=skin)
        sub = _add_quad(sections, ext_name, lod, pts, idx, lid_bind=lid_bind)
        tracker.record(kind, ext_name, "body_fh4", model, mesh, part, lid_bind, [sub], mat_name="carpaint")
        return sub

    def test_unboned_trunk_wing_mount_touch_and_companion_inheritance(self):
        # Un-boned trunk at z in [1.0, 2.0]; body at z in [0.0, 1.0].
        # Wing pedestal sits at y=0.01 over trunk (within 0.04 m -> trunk-mounted -> role 5).
        # Wing livery sits 0.25 m above trunk on the wing blade -> inherits role 5 from sibling wing!
        sections = {}
        tracker = RootLidTracker()
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lod=1,
            pts=_quad(-0.6, 0.6, 0.0, 1.0, 2.0)[0],
            idx=_quad(-0.6, 0.6, 0.0, 1.0, 2.0)[1],
        )
        _add_quad(sections, "body", 1, *_quad(-0.6, 0.6, 0.0, 0.0, 1.0))
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="wing_a_LODS0",
            part="wing",
            lod=1,
            pts=_quad(-0.4, 0.4, 0.002, 1.5, 1.9)[0],
            idx=_quad(-0.4, 0.4, 0.002, 1.5, 1.9)[1],
        )
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="wingLivery_a_LODS0",
            part="winglivery",
            lod=1,
            pts=_quad(-0.4, 0.4, 0.25, 1.6, 1.9)[0],
            idx=_quad(-0.4, 0.4, 0.25, 1.6, 1.9)[1],
        )
        tracker.bind(sections)
        body = list(sections.values())
        bound = list(fh4.lid_accessories(body, body, 1))
        self.assertEqual(len(bound), 2)
        self.assertEqual({r for _, r in bound}, {5})
        self.assertEqual(sum(isinstance(s, FixedWingSection) for s in sections["body"].subsections), 0)

    def test_trunk_wing_with_embedded_taillight_chmsl_binds_to_trunk(self):
        # Trunk-mounted spoiler sitting 2 mm above trunk with an embedded taillight CHMSL at d=0.0
        # (NIS_GTR_12 / SUB_Impreza22b_98 / FOR_FiestaST_14): non-structural lamp sections must not
        # out-vote the trunk mount and misclassify the spoiler as FixedWingSection (role 124).
        sections = {}
        tracker = RootLidTracker()
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lod=1,
            pts=_quad(-0.6, 0.6, 0.0, 1.0, 2.0)[0],
            idx=_quad(-0.6, 0.6, 0.0, 1.0, 2.0)[1],
        )
        _add_quad(sections, "body", 1, *_quad(-0.6, 0.6, 0.0, 0.0, 1.0))
        # Embedded CHMSL lamp mesh directly flush (d = 0.0) with the spoiler geometry.
        _add_quad(sections, "taillight", 1, *_quad(-0.4, 0.4, 0.002, 1.5, 1.9), tech="lights_body")
        _add_quad(sections, "taillight_body", 1, *_quad(-0.4, 0.4, 0.002, 1.5, 1.9), tech="lights_body")
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="wing_a_LODS0",
            part="wing",
            lod=1,
            pts=_quad(-0.4, 0.4, 0.002, 1.5, 1.9)[0],
            idx=_quad(-0.4, 0.4, 0.002, 1.5, 1.9)[1],
        )
        tracker.bind(sections)
        body = list(sections.values())
        bound = list(fh4.lid_accessories(body, body, 1))
        self.assertEqual(len(bound), 1)
        self.assertEqual(bound[0][1], 5)
        self.assertEqual(sum(isinstance(s, FixedWingSection) for s in sections["body"].subsections), 0)

    def test_coarse_lod_fender_section_carries_forward_lid_bind(self):
        # Coarse LOD2 FenderSection (e.g. FOR_SVTRaptor_12 fendersBadge collapsed to root at LOD2)
        # inherits its unambiguous LOD1 boneHood LidSection bind.
        xf = np.eye(4)
        bones = [_bone("root", parent_index=-1), _bone("boneHood", parent_index=0, transform=xf)]
        model = SimpleNamespace(
            attachment=(0, "Fenders/fendersbadge_a.modelbin"), skeleton=SimpleNamespace(bones=bones)
        )
        m_l1 = SimpleNamespace(name="fendersBadge_a_LODS0", bone_index=1, skinning_elements_count=0)
        m_l2 = SimpleNamespace(name="fendersBadge_a_LOD2", bone_index=0, skinning_elements_count=0)
        bind_h = ("fenders", "bonehood", tuple(map(tuple, xf)))
        sections = {}
        tracker = RootLidTracker()
        _add_quad(
            sections,
            "hooda",
            1,
            *_quad(-0.5, 0.5, 0.0, -2.0, -1.0),
            lid_bind=("hood", "bonehood", tuple(map(tuple, xf))),
        )
        s_l1 = _add_quad(sections, "body", 1, *_quad(-0.2, 0.2, 0.05, -1.5, -1.3), lid_bind=bind_h)
        tracker.record("Fenders", "body", "chrome", model, m_l1, "fendersbadge", bind_h, [s_l1], mat_name="chrome")
        s_l2 = _add_quad(sections, "body", 2, *_quad(-0.2, 0.2, 0.05, -1.5, -1.3), fender=True)
        self.assertIsInstance(s_l2, FenderSection)
        tracker.record("Fenders", "body", "chrome", model, m_l2, "fendersbadge", None, [s_l2], mat_name="chrome")
        tracker.bind(sections)
        body = list(sections.values())
        self.assertEqual([r for _, r in fh4.lid_accessories(body, body, 2)], [4])

    def test_chassis_mounted_wing_and_companion_become_fixed_wing_section(self):
        # Boned trunk + root wing + root wingCustom -> both become FixedWingSection (role 124).
        sections = {}
        tracker = RootLidTracker()
        bt = ("trunk", "bonetrunk", tuple(map(tuple, np.eye(4))))
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lod=1,
            pts=_quad(-0.6, 0.6, 0.0, 1.0, 2.0)[0],
            idx=_quad(-0.6, 0.6, 0.0, 1.0, 2.0)[1],
            bone="boneTrunk",
            lid_bind=bt,
        )
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="wing_a_LODS0",
            part="wing",
            lod=1,
            pts=_quad(-0.5, 0.5, 0.3, 1.6, 2.0)[0],
            idx=_quad(-0.5, 0.5, 0.3, 1.6, 2.0)[1],
        )
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="wingCustom_a_LODS0",
            part="wingcustom",
            lod=1,
            pts=_quad(-0.5, 0.5, 0.32, 1.6, 2.0)[0],
            idx=_quad(-0.5, 0.5, 0.32, 1.6, 2.0)[1],
        )
        tracker.bind(sections)
        self.assertEqual(sum(isinstance(s, FixedWingSection) for s in sections["body"].subsections), 2)
        self.assertEqual(list(fh4.lid_accessories(list(sections.values()), list(sections.values()), 1)), [])

    def test_livery_decal_survives_rejected_vent_bezel_and_lid_surface_includes_glass(self):
        # Un-boned trunk at y=0, z in [1.0, 2.0]; body at y=0, z in [0.0, 1.0].
        # trunkLivery sits 0.5 mm above trunk; trunkVent fails Voronoi (extends over body at z=0.5)
        # while its rim crosses the trunkLivery plane at y=0.0005. trunkLivery must still bind to role 5.
        sections = {}
        tracker = RootLidTracker()
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lod=1,
            pts=_quad(-0.6, 0.6, 0.0, 1.0, 2.0)[0],
            idx=_quad(-0.6, 0.6, 0.0, 1.0, 2.0)[1],
        )
        _add_quad(sections, "body", 1, *_quad(-0.6, 0.6, 0.0, 0.0, 1.0))
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkLivery_a_LODS0",
            part="trunklivery",
            lod=1,
            pts=_quad(-0.4, 0.4, 0.0005, 1.2, 1.8)[0],
            idx=_quad(-0.4, 0.4, 0.0005, 1.2, 1.8)[1],
        )
        self._rec(
            tracker,
            sections,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkVent_a_LODS0",
            part="trunkvent",
            lod=1,
            pts=_quad(-0.4, 0.4, 0.0004, 0.5, 1.5)[0],
            idx=_quad(-0.4, 0.4, 0.0004, 0.5, 1.5)[1],
        )
        tracker.bind(sections)
        body = list(sections.values())
        bound = list(fh4.lid_accessories(body, body, 1))
        self.assertEqual(len(bound), 1)
        self.assertEqual(bound[0][1], 5)

        # Boned trunk with boneTrunk-bound glassR: root accessory sitting on glassR binds to role 5.
        sec2 = {}
        tr2 = RootLidTracker()
        bt = ("trunk", "bonetrunk", tuple(map(tuple, np.eye(4))))
        self._rec(
            tr2,
            sec2,
            kind="Trunk",
            ext_name="trunk",
            mesh_name="trunk_a_LODS0",
            part="trunk",
            lod=1,
            pts=_quad(-0.6, 0.6, 0.0, 1.5, 2.0)[0],
            idx=_quad(-0.6, 0.6, 0.0, 1.5, 2.0)[1],
            bone="boneTrunk",
            lid_bind=bt,
        )
        _add_quad(
            sec2,
            "glassR",
            1,
            *_quad(-0.5, 0.5, 0.0, 1.0, 1.5),
            lid_bind=("window", "bonetrunk", tuple(map(tuple, np.eye(4)))),
        )
        _add_quad(sec2, "body", 1, *_quad(-0.6, 0.6, 0.0, 0.0, 0.8))
        self._rec(
            tr2,
            sec2,
            kind="Trunk",
            ext_name="body",
            mesh_name="trunkBadge_a_LODS0",
            part="trunkbadge",
            lod=1,
            pts=_quad(-0.1, 0.1, 0.005, 1.2, 1.3)[0],
            idx=_quad(-0.1, 0.1, 0.005, 1.2, 1.3)[1],
        )
        tr2.bind(sec2)
        b2 = list(sec2.values())
        self.assertEqual(len(list(fh4.lid_accessories(b2, b2, 1))), 2)  # glassR + trunkBadge


class DoorParentWalkAndMirrorSplit(unittest.TestCase):
    def test_door_child_bones_skinned_doors_and_mirror_split(self):
        xf_lf = np.eye(4)
        xf_lf[3, 0] = -0.8
        bones = [
            _bone("root", parent_index=-1),
            _bone("boneDoorLF", parent_index=0, transform=xf_lf),
            _bone("boneHandleLF", parent_index=1),
            _bone("boneMirrorL_001", parent_index=1),
            _bone("boneMirrorL_marker", parent_index=3),
        ]
        bindings = {"boneDoorLF": tuple(map(tuple, xf_lf))}
        mat = SimpleNamespace(params=SimpleNamespace(shader_name="ext_simpleplastic"))

        def make_model(bidx, part_name):
            mesh = SimpleNamespace(
                name=part_name + "_a_LODS0", bone_index=bidx, skinning_elements_count=0, levels_of_detail=2
            )
            model = SimpleNamespace(
                attachment=(0, f"Doors/{part_name}_a.modelbin"), skeleton=SimpleNamespace(bones=bones), meshes=[mesh]
            )
            return model, mesh

        # Child handle below boneDoorLF -> boneDoorLF.
        m_h, mesh_h = make_model(2, "doorhandlelf")
        orig_h = fh4_doors.door_origin(bindings, "Doors", m_h, mesh_h, "doorhandlelf", mat)
        self.assertIsNotNone(orig_h)
        self.assertEqual(orig_h.bone, "boneDoorLF")

        # Mirror child bone (and grandchild) below boneDoorLF -> boneMirrorL!
        for bidx, part_name in ((3, "wingmirrorllivery"), (4, "glasswingmirrorsidemarkerl")):
            m_m, mesh_m = make_model(bidx, part_name)
            orig_m = fh4_doors.door_origin(bindings, "Doors", m_m, mesh_m, part_name, mat)
            self.assertIsNotNone(orig_m)
            self.assertEqual(orig_m.bone, "boneMirrorL")

        # Skinned door draw -> boneDoorLF; skinned mirror draw -> boneMirrorL.
        sk_d, sk_dm = _make_skinned_model(bones, [(1.0, 2)], attachment="Doors/doorhandlelf_a.modelbin")
        self.assertEqual(fh4_doors.door_origin(bindings, "Doors", sk_d, sk_dm, "doorhandlelf", mat).bone, "boneDoorLF")
        sk_m, sk_mm = _make_skinned_model(bones, [(1.0, 3)], attachment="Doors/wingmirrorsidemarkerl_a.modelbin")
        self.assertEqual(
            fh4_doors.door_origin(bindings, "Doors", sk_m, sk_mm, "wingmirrorsidemarkerl", mat).bone, "boneMirrorL"
        )

        # _skeleton.gr2 fallback when local modelbin drops parent link.
        skel = _skeleton_from_edges(
            {
                "GrannyRootBone": None,
                "root": "GrannyRootBone",
                "boneDoorLF": "root",
                "boneMirrorL_001": "boneDoorLF",
            }
        )
        flat_bones = [_bone("root", parent_index=-1), _bone("boneMirrorL_001", parent_index=0)]
        fm_mesh = SimpleNamespace(
            name="wingMirrorSideMarkerL_a_LODS0", bone_index=1, skinning_elements_count=0, levels_of_detail=2
        )
        fm_model = SimpleNamespace(
            attachment=(0, "Doors/wingmirrorl_a.modelbin"), skeleton=SimpleNamespace(bones=flat_bones), meshes=[fm_mesh]
        )
        orig_sk = fh4_doors.door_origin(
            bindings, "Doors", fm_model, fm_mesh, "wingmirrorsidemarkerl", mat, skeleton=skel
        )
        self.assertIsNotNone(orig_sk)
        self.assertEqual(orig_sk.bone, "boneMirrorL")

    def test_mirror_child_bone_assigns_to_mirror_and_falls_back_to_door_then_chassis(self):
        draw_m = fh4_glass.DoorDraw(
            0, "wingmirrorl.modelbin", 0, "Doors", "wingmirrorsidemarkerl", "ext", "boneMirrorL", ()
        )
        pts, idx = _quad(-0.95, -0.85, 0.85, -0.3, -0.2)
        verts = [carbin.Vertex(p, (0, 0), (0, 0), (-1, 0, 0)) for p in pts]
        sub_m = fh4_glass.DoorSection("chrome", 1, 4, (0, 1, 0, 1) * 2, idx.tolist(), draw_m)
        body = carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub_m])

        # With mirror role 40 present -> assigns to MIRROR_L (40).
        plan = _plan(
            {CHASSIS: [(0, 0, 0)], DOOR_LF: [(0.8, 0.7, 0.0)], MIRROR_L: [(0.9, 0.85, 0.25)]},
            {CHASSIS: 38, DOOR_LF: 31, MIRROR_L: 40},
        )
        plan.panels[DOOR_LF].part = 10
        plan.panels[DOOR_LF].records = [SimpleNamespace(hinge=1, role=31)]
        plan.car = SimpleNamespace(body=[body], scene=SceneInputs([], {}, [], door_bones=frozenset({"boneDoorLF"})))
        plan.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan._assign, plan._members, plan.report, plan.swinging, plan._host_cache = {}, {}, {}, {DOOR_LF}, None
        plan._nearest_pairs = lambda points, *_: [CHASSIS] * len(points)
        labels = plan.assignment(plan.car.body, 1)
        self.assertEqual(labels.sub_pairs(id(sub_m)), {MIRROR_L})

        # Without mirror role 40 -> falls back cleanly to swinging DOOR_LF (31).
        plan_no_m = _plan({CHASSIS: [(0, 0, 0)], DOOR_LF: [(0.8, 0.7, 0.0)]}, {CHASSIS: 38, DOOR_LF: 31})
        plan_no_m.panels[DOOR_LF].part = 10
        plan_no_m.panels[DOOR_LF].records = [SimpleNamespace(hinge=1, role=31)]
        plan_no_m.car = plan.car
        plan_no_m.place = plan.place
        plan_no_m._assign, plan_no_m._members, plan_no_m.report, plan_no_m.swinging, plan_no_m._host_cache = (
            {},
            {},
            {},
            {DOOR_LF},
            None,
        )
        plan_no_m._nearest_pairs = lambda points, *_: [DOOR_LF] * len(points)
        labels_fb = plan_no_m.assignment(plan_no_m.car.body, 1)
        self.assertEqual(labels_fb.sub_pairs(id(sub_m)), {DOOR_LF})

        # Without mirror role 40 AND door held (not swinging) -> stays on CHASSIS (38).
        plan_held = _plan({CHASSIS: [(0, 0, 0)], DOOR_LF: [(0.8, 0.7, 0.0)]}, {CHASSIS: 38, DOOR_LF: 31})
        plan_held.panels[DOOR_LF].part = 10
        plan_held.panels[DOOR_LF].records = [SimpleNamespace(hinge=1, role=31)]
        plan_held.car = plan.car
        plan_held.place = plan.place
        plan_held._assign, plan_held._members, plan_held.report, plan_held.swinging, plan_held._host_cache = (
            {},
            {},
            {},
            set(),
            None,
        )
        plan_held._nearest_pairs = lambda points, *_: [CHASSIS] * len(points)
        labels_ch = plan_held.assignment(plan_held.car.body, 1)
        self.assertEqual(labels_ch.sub_pairs(id(sub_m)), {CHASSIS})


class MultiComponentFendersAndFixedWing124(unittest.TestCase):
    def test_is_fender_draw_filters_undercarriage_bays_wipers_rear_fenders_and_hood_bones(self):
        root_model = SimpleNamespace(
            attachment=(0, "Fenders/fenders_a.modelbin"), skeleton=SimpleNamespace(bones=[_bone("root")])
        )
        hood_model = SimpleNamespace(
            attachment=(0, "Fenders/fendersbadge_a.modelbin"), skeleton=SimpleNamespace(bones=[_bone("boneHood")])
        )
        ok_mat = SimpleNamespace(name="carpaint")
        uc_mat = SimpleNamespace(name="id09_undercarriage")
        mesh_ok = SimpleNamespace(name="fenders_a_LODS0", bone_index=0)
        self.assertTrue(_is_fender_draw("Fenders", "body", root_model, mesh_ok, "fenders", ok_mat))
        self.assertFalse(_is_fender_draw("Fenders", "body", root_model, mesh_ok, "fenders", uc_mat))
        self.assertFalse(
            _is_fender_draw(
                "Fenders",
                "body",
                hood_model,
                SimpleNamespace(name="fendersBadge_a", bone_index=0),
                "fendersbadge",
                ok_mat,
            )
        )
        for bad_part in ("trunkbay", "wiperbase", "fenderlr", "fendersrr", "wingmirrorl"):
            self.assertFalse(
                _is_fender_draw(
                    "Fenders", "body", root_model, SimpleNamespace(name=bad_part + "_a", bone_index=0), bad_part, ok_mat
                ),
                bad_part,
            )

    def test_fender_sections_merge_flares_and_keep_nose_bridge_and_rear_fender_on_chassis(self):
        # Forza coords: -x is left (DSF +x -> role 33), +x is right (DSF -x -> role 34),
        # -z is front (DSF +z -> front half).
        sections = {}
        # Left main fender + separate wheel-arch flare ribbon (both DSF +x, front z > mid_z - 0.1).
        l_main = _add_quad(sections, "body", 1, *_quad(-0.90, -0.70, 0.5, -1.8, -0.6), tech="body_fh4", fender=True)
        l_flare = _add_quad(sections, "body", 1, *_quad(-0.93, -0.88, 0.45, -1.5, -1.0), tech="chrome", fender=True)
        # Right main fender + separate emblem.
        r_main = _add_quad(sections, "body", 1, *_quad(0.70, 0.90, 0.5, -1.8, -0.6), tech="body_fh4", fender=True)
        r_badge = _add_quad(sections, "body", 1, *_quad(0.88, 0.92, 0.6, -1.0, -0.9), tech="chrome", fender=True)
        # Centerline nose bridge straddling x=0 -> must stay on chassis (38)!
        nose = _add_quad(sections, "body", 1, *_quad(-0.40, 0.40, 0.5, -2.0, -1.7), tech="body_fh4", fender=True)
        # Rear-half fender over rear wheel (Forza z=+1.3 -> DSF z=-1.3 < mid_z - 0.1) -> must stay on chassis (38)!
        rear_f = _add_quad(sections, "body", 1, *_quad(-0.90, -0.75, 0.5, 0.9, 1.6), tech="body_fh4", fender=True)

        body_sec = sections["body"]
        car = SimpleNamespace(body=[body_sec], scene=SceneInputs([], {}, []))
        place = Placement(0.0, 0.0)
        body_box = Box((-0.95, 0.0, -2.1), (0.95, 1.2, 2.1))
        dw_panels, _dw_pts, _chassis_pts = hg._detect_doors_and_wings(car, place, body_box, 1.3, -1.3, 2)
        self.assertIn(33, dw_panels)
        self.assertIn(34, dw_panels)
        # Role 33 includes both l_main and l_flare (hi_x reaches 0.93), and excludes nose (lo_x > 0) and rear_f (lo_z > 0).
        self.assertGreaterEqual(dw_panels[33].hi[0], 0.92)
        self.assertGreater(dw_panels[33].lo[0], 0.60)
        self.assertGreater(dw_panels[33].lo[2], 0.50)
        # Role 34 includes both r_main and r_badge (lo_x <= -0.92).
        self.assertLessEqual(dw_panels[34].lo[0], -0.91)
        self.assertLess(dw_panels[34].hi[0], -0.60)

        # DamagePlan.assignment routes l_main + l_flare -> 33, r_main + r_badge -> 34, nose + rear_f -> 38.
        plan = _plan(
            {CHASSIS: [(0, 0, 0)], WING_L: [(0.8, 0.5, 1.2)], WING_R: [(-0.8, 0.5, 1.2)]},
            {CHASSIS: 38, WING_L: 33, WING_R: 34},
        )
        plan._hf_mid_z = 0.0
        plan.car = car
        plan.place = place
        plan._assign, plan._members, plan.report, plan.swinging, plan._host_cache = {}, {}, {}, set(), None

        # Simulate Pass-1 nearest voting giving 33/34 only to large panels (putting 33/34 in swinging) and CHASSIS to small flares/badges.
        def fake_nearest(points, *_):
            return [
                WING_L if p[0] > 0.65 and p[2] > 0.5 else (WING_R if p[0] < -0.65 and p[2] > 0.5 else CHASSIS)
                for p in points
            ]

        plan._nearest_pairs = fake_nearest
        labels = plan.assignment(car.body, 1)
        self.assertIn(WING_L, plan.swinging)
        self.assertIn(WING_R, plan.swinging)
        self.assertEqual(labels.sub_pairs(id(l_main)), {WING_L})
        self.assertEqual(labels.sub_pairs(id(l_flare)), {WING_L})
        self.assertEqual(labels.sub_pairs(id(r_main)), {WING_R})
        self.assertEqual(labels.sub_pairs(id(r_badge)), {WING_R})
        self.assertEqual(labels.sub_pairs(id(nose)), {CHASSIS})
        self.assertEqual(labels.sub_pairs(id(rear_f)), {CHASSIS})

    def test_fixed_wing_role_124_emits_under_chassis_passes_lint_and_skips_when_aero_active(self):
        # Build minimal FH4 car with trunk (role 5) + FixedWingSection in body.
        body_sec = _box_section("body", (-0.85, 0.0, -2.0), (0.85, 1.1, 2.0), material="body_fh4")
        pts_w, idx_w = _quad(-0.70, 0.70, 1.05, 1.75, 2.05)
        verts_w = [carbin.Vertex(p, (0, 0), (0, 0), (0, 1, 0)) for p in pts_w]
        base = len(body_sec.lod_vertices)
        body_sec.lod_vertices.extend(verts_w)
        fw_sub = FixedWingSection("body_fh4", 1, 4, (0, 1, 0, 1) * 2, (idx_w + base).tolist())
        body_sec.subsections.append(fw_sub)
        trunk_sec = _box_section("trunk", (-0.65, 0.4, 1.3), (0.65, 0.85, 1.95), material="body_fh4")
        car = SimpleNamespace(
            name="CHE_CorvetteZR1_19",
            game="fh4",
            folder=Path(),
            body=[body_sec, trunk_sec],
            scene=SceneInputs([], {}, []),
        )
        dims = SimpleNamespace(
            radius=0.34,
            tyre_width=0.28,
            track_outer=1.80,
            rear_track_outer=1.84,
            ride_height=0.14,
            mid_z=0.0,
            wheelbase=2.70,
        )
        place = Placement(0.0, 0.0)
        info = SimpleNamespace(body="coupe", doors=2)
        layout = hg.detect_layout(car, dims, place, info=info, engine="front")
        self.assertIn(124, layout.panels)
        self.assertTrue(layout.spoiler_on_chassis)
        gen = hg.generate_hierarchy(layout, spool_id=328, uid_prefix=b"fw24")
        fm_b = hg.build_modl_skeleton(gen, kind=0)
        im_b = hg.build_modl_skeleton(gen, kind=1)
        em_b = hg.build_modl_skeleton(gen, kind=2)
        self.assertEqual(
            hg.validate_invariants(gen.upvh, full_modl=fm_b, int_modl=im_b, ext_modl=em_b, strict_modl=True), []
        )

        h = upvh.parse(gen.upvh)
        par = upvh.parents(h)
        r124 = next(r for r in h.records if r.type == 1 and r.role == 124)
        self.assertEqual(h.records[par[r124.index]].role, 38)  # child of chassis 38, NOT trunk 5
        self.assertEqual(r124.hinge, -1)
        self.assertTrue(bool(upvh.read_record_flags(r124.raw) & upvh.FLAG_CAN_DETACH))
        self.assertEqual(upvh.read_record_flags(r124.raw) & upvh.FLAG_HINGE_AXIS_MASK, 0)

        # When fh4_aero emits a wing_fh4_* section, _detect_fixed_wing yields None so aero owns role 124.
        aero_sec = _box_section("wing_fh4_boneWing", (-0.6, 0.9, 1.7), (0.6, 1.0, 1.95), material="body_fh4")
        car_aero = SimpleNamespace(
            name="MCL_720S_18", game="fh4", folder=None, body=[body_sec, trunk_sec, aero_sec], scene=car.scene
        )
        self.assertIsNone(hg._detect_fixed_wing(car_aero, place))

        # DamagePlan assigns FixedWingSection to role 124 in host-free mode without box_votes.
        plan = _plan({CHASSIS: [(0, 0, 0)], SPOILER: [(0.0, 1.05, -1.9)]}, {CHASSIS: 38, SPOILER: 124})
        plan._host_free_mesh = True
        plan.car = car
        plan.place = place
        plan._assign, plan._members, plan.report, plan.swinging, plan._host_cache = {}, {}, {}, set(), None
        plan._nearest_pairs = lambda points, *_: [CHASSIS] * len(points)
        labels = plan.assignment([body_sec], 1)
        self.assertEqual(labels.sub_pairs(id(fw_sub)), {SPOILER})
        self.assertNotIn(id(fw_sub), labels.box_votes)
        self.assertEqual(plan.bound(SPOILER), SPOILER)

    def test_legacy_host_role_124_guard(self):
        # Legacy host mode only binds FixedWingSection to role 124 when the donor's role-124 record
        # is unhinged (hinge < 0) AND parented directly under chassis (role 38).
        body_sec = _box_section("body", (-0.85, 0.0, -2.0), (0.85, 1.1, 2.0), material="body_fh4")
        pts_w, idx_w = _quad(-0.70, 0.70, 1.05, 1.75, 2.05)
        verts_w = [carbin.Vertex(p, (0, 0), (0, 0), (0, 1, 0)) for p in pts_w]
        base = len(body_sec.lod_vertices)
        body_sec.lod_vertices.extend(verts_w)
        fw_sub = FixedWingSection("body_fh4", 1, 4, (0, 1, 0, 1) * 2, (idx_w + base).tolist())
        body_sec.subsections.append(fw_sub)
        trunk_sec = _box_section("trunk", (-0.65, 0.4, 1.3), (0.65, 0.85, 1.95), material="body_fh4")
        car = SimpleNamespace(
            name="CHE_CorvetteZR1_19",
            game="fh4",
            folder=Path(),
            body=[body_sec, trunk_sec],
            scene=SceneInputs([], {}, []),
        )
        dims = SimpleNamespace(
            radius=0.34,
            tyre_width=0.28,
            track_outer=1.80,
            rear_track_outer=1.84,
            ride_height=0.14,
            mid_z=0.0,
            wheelbase=2.70,
        )
        place = Placement(0.0, 0.0)
        layout = hg.detect_layout(car, dims, place, info=SimpleNamespace(body="coupe", doors=2), engine="front")

        # Case 1: legacy donor with unhinged role 124 under chassis (38) -> binds to SPOILER.
        gen_chassis = hg.generate_hierarchy(layout, spool_id=328, uid_prefix=b"lg38")
        h_ch = upvh.parse(gen_chassis.upvh)
        r124_ch = next(r for r in h_ch.records if r.type == 1 and r.role == 124)

        # Case 2: legacy donor with role 124 parented under boot (role 5) -> must NOT bind.
        layout_boot = hg.detect_layout(car, dims, place, info=SimpleNamespace(body="coupe", doors=2), engine="front")
        layout_boot.spoiler_on_chassis = False
        gen_boot = hg.generate_hierarchy(layout_boot, spool_id=328, uid_prefix=b"lg05")
        h_bt = upvh.parse(gen_boot.upvh)
        r124_bt = next(r for r in h_bt.records if r.type == 1 and r.role == 124)
        self.assertEqual(h_bt.records[upvh.parents(h_bt)[r124_bt.index]].role, 5)

        # Case 3: legacy donor with role 124 under chassis (38) but hinged (hinge = 0) -> must NOT bind.
        hinged_upvh = bytearray(gen_chassis.upvh)
        at = upvh.HEADER_SIZE + r124_ch.index * upvh.RECORD_SIZE + 0x1C
        struct.pack_into("<h", hinged_upvh, at, 0)

        for label, raw_upvh, rec, expected_pair in (
            ("unhinged_under_38", gen_chassis.upvh, r124_ch, SPOILER),
            ("boot_mounted_under_5", gen_boot.upvh, r124_bt, CHASSIS),
            ("hinged_under_38", bytes(hinged_upvh), r124_ch, CHASSIS),
        ):
            with self.subTest(label=label):
                plan = _plan({CHASSIS: [(0, 0, 0)], SPOILER: [(0.0, 1.05, -1.9)]}, {CHASSIS: 38, SPOILER: 124})
                plan._host_free_mesh = False
                plan.upvh = raw_upvh
                plan.panels[SPOILER].records = [rec]
                plan.car = car
                plan.place = place
                plan._assign, plan._members, plan.report, plan.swinging, plan._host_cache = {}, {}, {}, set(), None
                plan._nearest_pairs = lambda points, *_: [CHASSIS] * len(points)
                labels = plan.assignment([body_sec], 1)
                self.assertEqual(labels.sub_pairs(id(fw_sub)), {expected_pair})


if __name__ == "__main__":
    unittest.main()
