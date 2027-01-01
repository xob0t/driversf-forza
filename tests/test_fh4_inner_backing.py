"""Unit tests for Wave 2 FH4 stationary inner backing on FRONT_STRUCTURE (role 37):
topology-verified Fenders undercarriage* tubs and BumperF recessed radiators/intercoolers."""

from __future__ import annotations

import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

import numpy as np
from tests.test_damage import _plan

from dsfforza.convert import fh4
from dsfforza.convert import fh4_backing as ff
from dsfforza.convert.damage.host import section_rule
from dsfforza.convert.fh4.parts import BumperRadiatorSection, _emit_exterior_lods
from dsfforza.convert.forza2dsf.car import SceneInputs
from dsfforza.formats import carbin

CHASSIS = (0, 0)
FRONT_STRUCT = (0, 12)
BUMPER_F = (15, 18)


def _quad_pts(x0: float, x1: float, y0: float, y1: float, z: float) -> tuple[np.ndarray, np.ndarray]:
    pts = np.array([(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)], dtype=float)
    idx = np.array([0, 1, 2, 0, 2, 3], dtype=np.int64)
    return pts, idx


def _make_mesh(
    name: str,
    mat_id: int,
    *,
    lod_mask: int = 2,
    render_pass: int = 0x11,
    bone_index: int = 0,
    skinning: int = 0,
):
    return Obj(
        name=name,
        material_id=mat_id,
        bone_index=bone_index,
        skinning_elements_count=skinning,
        render_pass=render_pass,
        levels_of_detail=lod_mask,
    )


def _make_mat(name: str, shader: str = "simplediffuse"):
    params = Obj(
        shader_name=shader,
        parameters={ff.DIFFUSE: Obj(type=1, value=(0.0047769537,) * 3 + (0.0,))},
    )
    return Obj(name=name, params=params)


def _make_model(
    mesh_specs: list[tuple[str, str, int, int, int, int]],
    *,
    attachment: str,
    bones: tuple[str, ...] = ("root",),
    draw_groups: int = fh4.EXTERIOR,
    backing_flags: dict | None = None,
):
    meshes, materials = [], []
    for i, (mname, mat_name, lod_mask, rpass, bidx, skin) in enumerate(mesh_specs):
        meshes.append(_make_mesh(mname, i, lod_mask=lod_mask, render_pass=rpass, bone_index=bidx, skinning=skin))
        materials.append(_make_mat(mat_name))
    model = Obj(
        draw_groups=draw_groups,
        attachment=(0, attachment),
        skeleton=Obj(bones=[Obj(name=b) for b in bones]),
        meshes=meshes,
        materials=materials,
    )
    if backing_flags is not None:
        model.backing_flags = backing_flags
    return model


class StationaryInnerBackingInvariantTests(unittest.TestCase):
    def _run_fenders(
        self,
        *,
        cand_mat: str = "undercarriage_001",
        cand_x: tuple[float, float] = (-0.5, 0.5),
        cand_z: float = -1.6,
        shared_skin_vert: bool = False,
        pierce_skin: bool = False,
        pierce_pass: int = 0x11,
        pierce_mat: str = "carpaint",
        bone_index: int = 0,
        skinning: int = 0,
        render_pass: int = 0x11,
        extra_comp: tuple[np.ndarray, np.ndarray] | None = None,
    ):
        # Opaque fender shell: left and right outer panels at x in [-0.9, -0.7] and [0.7, 0.9], z in [-2.0, -1.0].
        skin_pts = np.array(
            [
                (-0.9, 0.0, -2.0),
                (-0.7, 0.0, -2.0),
                (-0.7, 0.8, -1.0),
                (-0.9, 0.8, -1.0),
                (0.7, 0.0, -2.0),
                (0.9, 0.0, -2.0),
                (0.9, 0.8, -1.0),
                (0.7, 0.8, -1.0),
            ],
            dtype=float,
        )
        skin_idx = np.array([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7], dtype=np.int64)
        c_pts, c_idx = _quad_pts(cand_x[0], cand_x[1], 0.1, 0.6, cand_z)
        if shared_skin_vert:
            # Weld one candidate vertex onto the skin at (-0.7, 0.0, -2.0).
            c_pts[0] = skin_pts[1]
        if extra_comp is not None:
            e_pts, e_idx = extra_comp
            c_idx = np.concatenate([c_idx, e_idx + len(c_pts)])
            c_pts = np.vstack([c_pts, e_pts])

        specs = [
            ("fenders_a_LODS0", "carpaint", 2, 0x11, 0, 0),
            ("fenders_a_LODS0", cand_mat, 2, render_pass, bone_index, skinning),
        ]
        draws = [(skin_pts, skin_idx), (c_pts, c_idx)]
        if pierce_skin:
            p_pts = np.array([(-0.3, 0.3, cand_z - 0.1), (0.3, 0.3, cand_z - 0.1), (0.0, 0.3, cand_z + 0.1)], float)
            specs.append(("fenders_a_LODS0", pierce_mat, 2, pierce_pass, 0, 0))
            draws.append((p_pts, np.array([0, 1, 2], dtype=np.int64)))

        model = _make_model(specs, attachment="Fenders/fenders_a.modelbin", bones=("root", "boneHood"))

        def fake_decode(m, mesh, _shift=0):
            pts, idx = draws[m.meshes.index(mesh)]
            return pts, np.tile([0.0, 0.0, -1.0], (len(pts), 1)), 0, idx

        with patch.object(fh4, "decode", fake_decode):
            plan = ff.plan_stationary_inner_backing([("Fenders", model, 2, 0, False)], set())
        return model, plan

    def test_fenders_accepts_topology_verified_tub_and_enforces_all_four_invariants(self):
        # Clean centreline-straddling inboard non-touching non-intersecting tub passes.
        for mat_name in ("undercarriage", "undercarriage_001", "Undercarriage|fenders_a"):
            with self.subTest(mat_name=mat_name):
                model, plan = self._run_fenders(cand_mat=mat_name)
                mask = plan.get((id(model), id(model.meshes[1]), 1))
                self.assertIsNotNone(mask)
                self.assertTrue(mask.all())

        # Invariant 1: single-sided component (does not straddle x=0) is rejected.
        for bad_x in ((0.05, 0.6), (-0.6, -0.05), (0.0, 0.5)):
            with self.subTest(single_sided=bad_x):
                _, plan = self._run_fenders(cand_x=bad_x)
                self.assertEqual(plan, {})

        # Invariant 2: shared vertex with opaque non-frame skin is rejected.
        _, plan_shared = self._run_fenders(shared_skin_vert=True)
        self.assertEqual(plan_shared, {})

        # Invariant 3: outboard in X beyond skin_lo.x / skin_hi.x is rejected.
        for bad_x in ((-0.95, 0.5), (-0.5, 0.95)):
            with self.subTest(outboard_x=bad_x):
                _, plan = self._run_fenders(cand_x=bad_x)
                self.assertEqual(plan, {})

        # Invariant 4: strict 3D triangle intersection against opaque non-frame skin is rejected.
        _, plan_inter = self._run_fenders(pierce_skin=True)
        self.assertEqual(plan_inter, {})
        # Frame and non-opaque (0x38) draws are excluded from the skin shell.
        _, plan_frame = self._run_fenders(pierce_skin=True, pierce_mat="frame")
        self.assertEqual(len(plan_frame), 1)
        _, plan_alpha = self._run_fenders(pierce_skin=True, pierce_pass=0x38)
        self.assertEqual(len(plan_alpha), 1)

        # Draw eligibility gates: root bone, unskinned, render_pass == 0x11, undercarriage* material.
        self.assertEqual(self._run_fenders(bone_index=1)[1], {})
        self.assertEqual(self._run_fenders(skinning=1)[1], {})
        self.assertEqual(self._run_fenders(render_pass=0x38)[1], {})
        self.assertEqual(self._run_fenders(cand_mat="frame")[1], {})

    def test_fenders_position_welded_split_routes_only_passing_component(self):
        # Component 0: valid centreline tub (2 tris). Component 1: one-sided outer piece (2 tris).
        side_pts, side_idx = _quad_pts(0.2, 0.6, 0.1, 0.5, -1.5)
        model, plan = self._run_fenders(extra_comp=(side_pts, side_idx))
        mask = plan[(id(model), id(model.meshes[1]), 1)]
        self.assertEqual(mask.tolist(), [True, True, False, False])

    def _run_bumperf(
        self,
        *,
        rad_mat: str = "grillBackground_acRadiator_001",
        rad_x: tuple[float, float] = (-0.4, 0.4),
        rad_z: float = -1.85,
        nose_z: float = -2.0,
        shared_skin_vert: bool = False,
        pierce_sibling: bool = False,
        sibling_grille: bool = False,
        attachment: str = "BumperF/bumperf_a.modelbin",
        mesh_name: str = "bumperF_a_LODS0",
    ):
        # Bumper skin in Forza coordinates: vertical front fascia at z = nose_z (-2.0).
        skin_pts = np.array(
            [
                (-0.85, 0.0, nose_z),
                (0.85, 0.0, nose_z),
                (0.85, 0.5, nose_z),
                (-0.85, 0.5, nose_z),
            ],
            dtype=float,
        )
        skin_idx = np.array([0, 1, 2, 0, 2, 3], dtype=np.int64)
        rad_pts, rad_idx = _quad_pts(rad_x[0], rad_x[1], 0.05, 0.4, rad_z)
        if shared_skin_vert:
            rad_pts[0] = skin_pts[0]

        if sibling_grille:
            # Skin in bumperf_a.modelbin, radiator in separate bumperfcustom_a.modelbin (MCL_P1Owen_13).
            m_skin = _make_model(
                [("bumperF_a_LODS0", "carpaint", 2, 0x11, 0, 0)], attachment="BumperF/bumperf_a.modelbin"
            )
            m_rad = _make_model([(mesh_name, rad_mat, 2, 0x11, 0, 0)], attachment="BumperF/bumperfcustom_a.modelbin")
            parts = [("BumperF", m_skin, 2, 0, False), ("BumperF", m_rad, 2, 0, False)]
            draws = {id(m_skin.meshes[0]): (skin_pts, skin_idx), id(m_rad.meshes[0]): (rad_pts, rad_idx)}
            if pierce_sibling:
                g_pts = np.array([(-0.2, 0.2, rad_z - 0.1), (0.2, 0.2, rad_z - 0.1), (0.0, 0.2, rad_z + 0.1)], float)
                m_gr = _make_model(
                    [("grille_a_LODS0", "blkplastic_lgl", 2, 0x11, 0, 0)], attachment="BumperF/grille_a.modelbin"
                )
                parts.append(("BumperF", m_gr, 2, 0, False))
                draws[id(m_gr.meshes[0])] = (g_pts, np.array([0, 1, 2], dtype=np.int64))
            target_model, target_mesh = m_rad, m_rad.meshes[0]
        else:
            specs = [
                ("bumperF_a_LODS0", "carpaint", 2, 0x11, 0, 0),
                (mesh_name, rad_mat, 2, 0x11, 0, 0),
            ]
            m = _make_model(specs, attachment=attachment)
            parts = [("BumperF", m, 2, 0, False)]
            draws = {id(m.meshes[0]): (skin_pts, skin_idx), id(m.meshes[1]): (rad_pts, rad_idx)}
            target_model, target_mesh = m, m.meshes[1]

        def fake_decode(_m, mesh, _shift=0):
            pts, idx = draws[id(mesh)]
            return pts, np.tile([0.0, 0.0, -1.0], (len(pts), 1)), 0, idx

        with patch.object(fh4, "decode", fake_decode):
            plan = ff.plan_stationary_inner_backing(parts, set())
        return target_model, target_mesh, plan

    def test_bumperf_radiator_invariants_nose_recess_and_cross_attachment_skin(self):
        # All three radiator/intercooler material keywords accepted when recessed behind Forza -Z nose.
        for mat_name in ("bumperFrame_radiator", "grillBackground_innercooler_001", "intercooler_core|bumperf_a"):
            with self.subTest(mat_name=mat_name):
                m, mesh, plan = self._run_bumperf(rad_mat=mat_name, rad_z=-1.85, nose_z=-2.0)
                self.assertIn((id(m), id(mesh), 1), plan)
                self.assertTrue(plan[(id(m), id(mesh), 1)].all())

        # Flush with or protruding ahead of the front bumper nose (Forza -Z forward: rad_z <= nose_z) is rejected!
        for bad_z in (-2.0, -2.05):
            with self.subTest(rad_z=bad_z):
                _, _, plan = self._run_bumperf(rad_z=bad_z, nose_z=-2.0)
                self.assertEqual(plan, {})

        # Single-sided, shared-vertex, outboard-X, and stationary bay (trunkBay -> body) are rejected.
        self.assertEqual(self._run_bumperf(rad_x=(0.05, 0.4))[2], {})
        self.assertEqual(self._run_bumperf(shared_skin_vert=True)[2], {})
        self.assertEqual(self._run_bumperf(rad_x=(-0.9, 0.4))[2], {})
        self.assertEqual(
            self._run_bumperf(attachment="BumperF/trunkbay_a.modelbin", mesh_name="trunkBay_a_LOD0")[2],
            {},
        )

        # Cross-attachment BumperF skin: sibling custom radiator passes against bumperf_a skin,
        # and is rejected when intersecting a sibling grille_a skin (PAG_Huayra_12 / VAU_CorsaVXR_16).
        m_rad, mesh_rad, plan_ok = self._run_bumperf(sibling_grille=True, pierce_sibling=False)
        self.assertIn((id(m_rad), id(mesh_rad), 1), plan_ok)
        _, _, plan_pierce = self._run_bumperf(sibling_grille=True, pierce_sibling=True)
        self.assertEqual(plan_pierce, {})

    def test_per_lod_invariants_carry_across_lods_and_reject_coarse_weld(self):
        # LOD1 (bit 2): clean disconnected tub; LOD3 (bit 16): coarse tub shares a vertex with skin.
        skin_pts = np.array(
            [
                (-0.9, 0.0, -2.0),
                (-0.7, 0.0, -2.0),
                (-0.7, 0.8, -1.0),
                (-0.9, 0.8, -1.0),
                (0.7, 0.0, -2.0),
                (0.9, 0.0, -2.0),
                (0.9, 0.8, -1.0),
                (0.7, 0.8, -1.0),
            ],
            dtype=float,
        )
        skin_idx = np.array([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7], dtype=np.int64)
        tub_clean, tub_idx = _quad_pts(-0.5, 0.5, 0.1, 0.6, -1.6)
        tub_welded = tub_clean.copy()
        tub_welded[0] = skin_pts[1]

        specs = [
            ("fenders_a_LODS0", "carpaint", 2 | 16, 0x11, 0, 0),
            ("fenders_a_LODS0", "undercarriage", 2, 0x11, 0, 0),
            ("fenders_a_LOD3", "undercarriage", 16, 0x11, 0, 0),
        ]
        model = _make_model(specs, attachment="Fenders/fenders_a.modelbin")
        draws = [(skin_pts, skin_idx), (tub_clean, tub_idx), (tub_welded, tub_idx)]

        def fake_decode(m, mesh, _shift=0):
            pts, idx = draws[m.meshes.index(mesh)]
            return pts, np.tile([0.0, 0.0, -1.0], (len(pts), 1)), 0, idx

        with patch.object(fh4, "decode", fake_decode):
            plan = ff.plan_stationary_inner_backing([("Fenders", model, 2 | 16, 0, False)], set())
        self.assertIn((id(model), id(model.meshes[1]), 1), plan)
        self.assertNotIn((id(model), id(model.meshes[2]), 3), plan)

    def test_mock_safety(self):
        self.assertFalse(ff._is_root_unskinned(Mock(), Mock()))
        self.assertFalse(ff._is_inner_backing_candidate("Fenders", Mock(), Mock(), Mock()))
        self.assertEqual(ff.plan_stationary_inner_backing([("Fenders", Mock(), 2, 0, False)], set()), {})
        self.assertEqual(ff.plan_stationary_inner_backing([("BumperF", Mock(), 2, 0, False)], set()), {})


class BackingCollectAndDamageRoutingTests(unittest.TestCase):
    def test_host_section_rule_for_front_struct_fh4(self):
        self.assertEqual(section_rule("front_struct_fh4"), ("fixed", (37, 38)))

    def test_fenders_closed_return_preserves_contact_after_undercarriage_moves_to_front_struct(self):
        # BackfacingGeo return bridging carpaint (body) + frame (body) + undercarriage (front_struct_fh4).
        xyz = np.array([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 1, 0), (1, 0, 0), (1, 1, 0), (0, 0, 1)], dtype=float)
        normals = np.tile([0.0, 0.0, 1.0], (len(xyz), 1))
        normals[4] = (1.0, 0.0, 0.0)
        draws = [
            [0, 1, 2, 3, 4, 5],  # backfacingGeo
            [1, 0, 6, 0, 2, 6],  # carpaint -> body
            [5, 4, 6],  # frame -> body
            [3, 5, 6],  # undercarriage -> front_struct_fh4!
        ]
        mats = ["backfacingGeo", "carpaint", "frame", "undercarriage_001"]
        specs = [("fenders_a_LODS0", m, 2, 0x11, 0, 0) for m in mats]
        model = _make_model(
            specs,
            attachment="Fenders/fenders_a.modelbin",
            backing_flags={"backfacingGeo": 0},
        )
        sections = {}
        verts = [carbin.Vertex(tuple(p), (0, 0), (0, 0), (0, 0, 1)) for p in xyz]
        fh4.add(sections, "body", 1, "body_fh4", verts, np.array(draws[1]))
        fh4.add(sections, "body", 1, "dsf_trim_art", verts, np.array(draws[2]))
        fh4.add(sections, ff.INNER_BACKING_SECTION, 1, "dsf_trim_art", verts, np.array(draws[3]))

        def fake_decode(m, mesh, _shift=0):
            return xyz, normals, 0, np.array(draws[m.meshes.index(mesh)])

        with patch.object(fh4, "decode", fake_decode):
            without_extra = list(ff.collect("Fenders", model, 2, sections["body"], 0))
            with_extra = list(
                ff.collect("Fenders", model, 2, sections["body"], 0, extra=((sections[ff.INNER_BACKING_SECTION], 0),))
            )
        # Without extra, only the paint-only piece survives; with extra, the closed role-37 return is preserved!
        self.assertEqual(len(without_extra), 1)
        self.assertEqual(len(with_extra), 2)
        paint_b, ret_b = with_extra
        self.assertIsNone(paint_b.required_role)
        self.assertEqual(ret_b.required_role, ff.FRONT_STRUCTURE)
        self.assertEqual(len(ret_b.contacts), 4)
        self.assertIn(sections[ff.INNER_BACKING_SECTION].subsections[0], [sub for sub, _ in ret_b.contacts])

    def test_emit_exterior_lods_splits_and_tags_bumper_radiator(self):
        # Mixed BumperF mesh: component 0 routed to front_struct_fh4 (BumperRadiatorSection), component 1 stays on bumperFa.
        pts0, idx0 = _quad_pts(-0.4, 0.4, 0.1, 0.4, -1.8)
        pts1, idx1 = _quad_pts(0.5, 0.8, 0.1, 0.4, -1.9)
        pts = np.vstack([pts0, pts1])
        idx = np.concatenate([idx0, idx1 + len(pts0)])
        verts = [carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)) for p in pts]
        model = _make_model(
            [("bumperF_a_LODS0", "bumperFrame_radiator", 2, 0x11, 0, 0)], attachment="BumperF/bumperf_a.modelbin"
        )
        mesh = model.meshes[0]
        mat = model.materials[0]
        inner_backing = {(id(model), id(mesh), 1): np.array([True, True, False, False], dtype=bool)}
        sections = {}
        root_lids = Mock()
        light_panels = Mock()
        _emit_exterior_lods(
            sections,
            root_lids,
            light_panels,
            kind="BumperF",
            ext_name="bumperFa",
            tech="dsf_trim_art",
            vertices=verts,
            indices=idx,
            lods=[1],
            model=model,
            mesh=mesh,
            part="bumperf",
            mat=mat,
            spec=Obj(media="test_car"),
            route=None,
            aero=None,
            assembly=None,
            origin=None,
            dial=None,
            inner_backing=inner_backing,
        )
        self.assertIn(ff.INNER_BACKING_SECTION, sections)
        self.assertIn("bumperFa", sections)
        fs_sub = sections[ff.INNER_BACKING_SECTION].subsections[0]
        bf_sub = sections["bumperFa"].subsections[0]
        self.assertIsInstance(fs_sub, BumperRadiatorSection)
        self.assertNotIsInstance(bf_sub, BumperRadiatorSection)
        self.assertEqual(len(fs_sub.tri_array()), 2)
        self.assertEqual(len(bf_sub.tri_array()), 2)

    def test_damage_plan_binds_front_struct_fh4_to_role_37_and_legacy_fallback(self):
        pts, idx = _quad_pts(-0.4, 0.4, 0.2, 0.5, -1.7)
        verts = [carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)) for p in pts]
        sections = {}
        fh4.add(sections, "body", 1, "body_fh4", verts, idx)
        fh4.add(sections, ff.INNER_BACKING_SECTION, 1, "dsf_trim_art", verts, idx)
        fh4.add(sections, ff.INNER_BACKING_SECTION, 1, "dsf_trim_art", verts, idx, bumper_radiator=True)
        tub_sub, rad_sub = sections[ff.INNER_BACKING_SECTION].subsections
        self.assertNotIsInstance(tub_sub, BumperRadiatorSection)
        self.assertIsInstance(rad_sub, BumperRadiatorSection)
        car = Obj(body=list(sections.values()), scene=SceneInputs([], {}, []))

        def run_assign(panel_pts, panel_roles):
            plan = _plan(panel_pts, panel_roles)
            plan.car = car
            plan.place = Obj(dy=0.0, dz=0.0)
            plan._assign, plan._members, plan.report, plan.swinging, plan._host_cache = {}, {}, {}, set(), None
            plan._nearest_pairs = lambda points, *_: [CHASSIS] * len(points)
            return plan.assignment(car.body, 1)

        # Case 1: role 37 exists (all host-free cars and standard vanilla donors) -> both bind to role 37.
        labels_37 = run_assign(
            {CHASSIS: [(0, 0, 0)], FRONT_STRUCT: [(0, 0.3, 1.7)], BUMPER_F: [(0, 0.3, 2.0)]},
            {CHASSIS: 38, FRONT_STRUCT: 37, BUMPER_F: 35},
        )
        self.assertEqual(labels_37.sub_pairs(id(tub_sub)), {FRONT_STRUCT})
        self.assertEqual(labels_37.sub_pairs(id(rad_sub)), {FRONT_STRUCT})

        # Case 2: legacy host lacking role 37 (has 35 + 38) -> tub goes to 38, BumperF radiator stays on 35!
        labels_no37 = run_assign(
            {CHASSIS: [(0, 0, 0)], BUMPER_F: [(0, 0.3, 2.0)]},
            {CHASSIS: 38, BUMPER_F: 35},
        )
        self.assertEqual(labels_no37.sub_pairs(id(tub_sub)), {CHASSIS})
        self.assertEqual(labels_no37.sub_pairs(id(rad_sub)), {BUMPER_F})

        # Case 3: legacy host lacking both 37 and 35 -> both fall back cleanly to chassis (38).
        labels_only38 = run_assign({CHASSIS: [(0, 0, 0)]}, {CHASSIS: 38})
        self.assertEqual(labels_only38.sub_pairs(id(tub_sub)), {CHASSIS})
        self.assertEqual(labels_only38.sub_pairs(id(rad_sub)), {CHASSIS})

    def test_host_free_layout_restores_fenders_tub_tris_without_radiators(self):
        from dataclasses import dataclass

        from dsfforza.convert.damage.plan import DamagePlan

        @dataclass
        class _FakeLayout:
            panel_tris: dict
            panel_tris_paint: dict

        pts_tub, idx_tub = _quad_pts(-0.4, 0.4, 0.2, 0.5, -1.7)
        pts_rad, idx_rad = _quad_pts(-0.3, 0.3, 0.1, 0.4, -1.9)
        verts_tub = [carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)) for p in pts_tub]
        verts_rad = [carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)) for p in pts_rad]
        sections = {}
        fh4.add(sections, "body", 1, "body_fh4", verts_tub, idx_tub)
        fh4.add(sections, ff.INNER_BACKING_SECTION, 1, "dsf_trim_art", verts_tub, idx_tub)
        fh4.add(sections, ff.INNER_BACKING_SECTION, 1, "dsf_trim_art", verts_rad, idx_rad, bumper_radiator=True)

        plan = object.__new__(DamagePlan)
        plan.car = Obj(body=list(sections.values()))
        plan.place = Obj(dy=0.1, dz=0.2)
        base_tris = np.zeros((3, 3, 3), dtype=np.float64)
        base_paint = np.ones(3, dtype=bool)
        layout = _FakeLayout(panel_tris={38: base_tris}, panel_tris_paint={38: base_paint})

        updated = plan._host_free_layout_with_front_struct(layout)
        # Only the 2 Fenders tub triangles are appended (not the 2 BumperF radiator triangles),
        # with paint=False and placed into DSF coords (-x, y+dy, -z+dz).
        self.assertEqual(len(updated.panel_tris[38]), 5)
        self.assertEqual(updated.panel_tris_paint[38].tolist(), [True, True, True, False, False])
        np.testing.assert_allclose(updated.panel_tris[38][3, 0], [0.4, 0.3, 1.9])
        # Original layout dict is not mutated in place.
        self.assertEqual(len(layout.panel_tris[38]), 3)

    def test_id_prefix_normalization_for_inner_backing_and_returns(self):
        # 1. _strip_id_prefix and _mat_base strip leading ID##_ (case-insensitive) cleanly.
        self.assertEqual(ff._strip_id_prefix("ID09_undercarriage"), "undercarriage")
        self.assertEqual(ff._strip_id_prefix("id14_backfacingGeo"), "backfacingGeo")
        self.assertEqual(ff._strip_id_prefix("ID13_frame"), "frame")
        self.assertEqual(ff._strip_id_prefix("carpaint"), "carpaint")
        self.assertEqual(ff._mat_base(_make_mat("ID09_undercarriage|fenders_a")), "undercarriage")

        # 2. Fenders ID09_undercarriage tub passes when ID13_frame / ID14_backfacingGeo pierce it
        # (both frame and backfacingGeo are excluded from the skin shell after ID##_ normalization).
        skin_pts = np.array(
            [
                (-0.9, 0.0, -2.0),
                (-0.7, 0.0, -2.0),
                (-0.7, 0.8, -1.0),
                (-0.9, 0.8, -1.0),
                (0.7, 0.0, -2.0),
                (0.9, 0.0, -2.0),
                (0.9, 0.8, -1.0),
                (0.7, 0.8, -1.0),
            ],
            dtype=float,
        )
        skin_idx = np.array([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7], dtype=np.int64)
        tub_pts, tub_idx = _quad_pts(-0.5, 0.5, 0.1, 0.6, -1.6)
        pierce_pts = np.array([(-0.3, 0.3, -1.7), (0.3, 0.3, -1.7), (0.0, 0.3, -1.5)], dtype=float)
        pierce_idx = np.array([0, 1, 2], dtype=np.int64)
        specs = [
            ("fenders_a_LODS0", "carpaint", 2, 0x11, 0, 0),
            ("fenders_a_LODS0", "ID09_undercarriage", 2, 0x11, 0, 0),
            ("fenders_a_LODS0", "ID13_frame", 2, 0x11, 0, 0),
            ("fenders_a_LODS0", "ID14_backfacingGeo", 2, 0x11, 0, 0),
        ]
        draws = [(skin_pts, skin_idx), (tub_pts, tub_idx), (pierce_pts, pierce_idx), (pierce_pts, pierce_idx)]
        model = _make_model(specs, attachment="Fenders/fenders_a.modelbin")

        def fake_decode_f(m, mesh, _shift=0):
            pts, idx = draws[m.meshes.index(mesh)]
            return pts, np.tile([0.0, 0.0, -1.0], (len(pts), 1)), 0, idx

        with patch.object(fh4, "decode", fake_decode_f):
            plan_f = ff.plan_stationary_inner_backing([("Fenders", model, 2, 0, False)], set())
        self.assertIn((id(model), id(model.meshes[1]), 1), plan_f)
        self.assertTrue(plan_f[(id(model), id(model.meshes[1]), 1)].all())

        # 3. BumperF ID##_*radiator* core passes after ID##_ normalization.
        bf_skin_pts = np.array([(-0.85, 0.0, -2.0), (0.85, 0.0, -2.0), (0.85, 0.5, -2.0), (-0.85, 0.5, -2.0)], float)
        bf_skin_idx = np.array([0, 1, 2, 0, 2, 3], dtype=np.int64)
        rad_pts, rad_idx = _quad_pts(-0.4, 0.4, 0.05, 0.4, -1.85)
        m_bf = _make_model(
            [
                ("bumperF_a_LODS0", "carpaint", 2, 0x11, 0, 0),
                ("bumperF_a_LODS0", "ID12_bumperFrame_radiator", 2, 0x11, 0, 0),
            ],
            attachment="BumperF/bumperf_a.modelbin",
        )
        bf_draws = [(bf_skin_pts, bf_skin_idx), (rad_pts, rad_idx)]
        with patch.object(
            fh4,
            "decode",
            lambda m, mesh, _s=0: (
                bf_draws[m.meshes.index(mesh)][0],
                np.tile([0.0, 0.0, -1.0], (len(bf_draws[m.meshes.index(mesh)][0]), 1)),
                0,
                bf_draws[m.meshes.index(mesh)][1],
            ),
        ):
            plan_bf = ff.plan_stationary_inner_backing([("BumperF", m_bf, 2, 0, False)], set())
        self.assertIn((id(m_bf), id(m_bf.meshes[1]), 1), plan_bf)

        # 4. collect() recovers ID14_backfacingGeo returns bridged to ID13_frame + ID09_undercarriage
        # when fh4.role omits ID14_backfacingGeo (None), and skips when already emitted (non-None).
        xyz = np.array([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 1, 0), (1, 0, 0), (1, 1, 0), (0, 0, 1)], dtype=float)
        normals = np.tile([0.0, 0.0, 1.0], (len(xyz), 1))
        normals[4] = (1.0, 0.0, 0.0)
        r_draws = [
            [0, 1, 2, 3, 4, 5],  # ID14_backfacingGeo
            [1, 0, 6, 0, 2, 6],  # carpaint -> body
            [5, 4, 6],  # ID13_frame -> body
            [3, 5, 6],  # ID09_undercarriage -> front_struct_fh4
        ]
        r_mats = ["ID14_backfacingGeo", "carpaint", "ID13_frame", "ID09_undercarriage"]
        r_model = _make_model(
            [("fenders_a_LODS0", m, 2, 0x11, 0, 0) for m in r_mats],
            attachment="Fenders/fenders_a.modelbin",
            backing_flags={"ID14_backfacingGeo": 0},
        )
        sections = {}
        verts = [carbin.Vertex(tuple(p), (0, 0), (0, 0), (0, 0, 1)) for p in xyz]
        fh4.add(sections, "body", 1, "body_fh4", verts, np.array(r_draws[1]))
        fh4.add(sections, "body", 1, "dsf_trim_art", verts, np.array(r_draws[2]))
        fh4.add(sections, ff.INNER_BACKING_SECTION, 1, "dsf_trim_art", verts, np.array(r_draws[3]))

        def fake_role(_kind, _part, mat):
            base = ff._strip_id_prefix(mat.name).casefold()
            if base == "backfacinggeo":
                return None
            return "body_fh4" if base == "carpaint" else "dsf_trim_art"

        with (
            patch.object(
                fh4, "decode", lambda m, mesh, _s=0: (xyz, normals, 0, np.array(r_draws[m.meshes.index(mesh)]))
            ),
            patch.object(fh4, "role", fake_role),
        ):
            recovered = list(
                ff.collect("Fenders", r_model, 2, sections["body"], 0, extra=((sections[ff.INNER_BACKING_SECTION], 0),))
            )
        self.assertEqual(len(recovered), 2)
        self.assertEqual(recovered[1].required_role, ff.FRONT_STRUCTURE)

        # When fh4.role does NOT omit ID14_backfacingGeo (returns non-None), collect() must not double-draw.
        with (
            patch.object(
                fh4, "decode", lambda m, mesh, _s=0: (xyz, normals, 0, np.array(r_draws[m.meshes.index(mesh)]))
            ),
            patch.object(fh4, "role", lambda _k, _p, _m: "dsf_trim_art"),
        ):
            skipped = list(
                ff.collect("Fenders", r_model, 2, sections["body"], 0, extra=((sections[ff.INNER_BACKING_SECTION], 0),))
            )
        self.assertEqual(skipped, [])


if __name__ == "__main__":
    unittest.main()
