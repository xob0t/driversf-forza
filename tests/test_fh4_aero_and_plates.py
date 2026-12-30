"""Unit tests for Car-Damage P0 #2A: FH4 active-aero bone ancestry, plate locator bone priority, and plate_panel triangle distance."""

from __future__ import annotations

import io
import unittest
import zipfile
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from tests.test_fh4_aero import _const_curve, _section
from tests.test_independent_panels import _fixture
from tests.test_plates import SIZE, _forza_plate_slab, rear_quad
from tests.test_upvh_writer import _model

from dsfforza.convert import fh4_aero
from dsfforza.convert import plates as P
from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.geometry import _GeometryMixin, _point_to_tris_d2
from dsfforza.convert.damage.host import HostField, Panel
from dsfforza.convert.damage.plan_fields import _ArrayTris
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import fh4_gsf, fh4_skeleton
from dsfforza.formats import forza_gr2 as gr


def _structural_donor(*, with_boot: bool = True) -> bytes:
    """Donor UPVH with no native spoiler record, chassis (38), and optional boot (5)."""
    tree, _ = _fixture()
    chassis = tree.root.children[0]
    chassis.entries["bodies"] = bytes(176)
    chassis.collision = _model(0)
    boot_assigned = False
    for child in chassis.children:
        if child.record.role == 124:
            if with_boot and not boot_assigned:
                child.record = replace(child.record, role=5)
                child.entries["hinges"] = bytes(48)
                boot_assigned = True
            else:
                child.record = replace(child.record, role=36)
        elif not with_boot and child.record.role == 5:
            child.record = replace(child.record, role=36)
    return tree.encode()


def _make_aero_plan(
    *,
    wing_parent: str,
    trunk_bone_name: str | None = "boneTrunk",
    has_trunk_clip: bool = False,
) -> fh4_aero.Fh4AeroPlan:
    basis = np.diag([1.0, 1.0, -1.0, 1.0])
    ident = np.eye(4)
    l_wing = np.eye(4)
    l_wing[:3, 3] = (0.0, 0.7, -1.9)  # Forza z = +1.9 (rear)
    bones: dict[str, fh4_skeleton.Bone] = {
        "GrannyRootBone": fh4_skeleton.Bone(None, ident, ident, ident),
        "root": fh4_skeleton.Bone("GrannyRootBone", ident, ident, ident),
    }
    if trunk_bone_name is not None:
        bones["root_boneTrunk"] = fh4_skeleton.Bone("root", ident, ident, ident)
        bones[trunk_bone_name] = fh4_skeleton.Bone("root_boneTrunk", ident, ident, ident)
    bones["root_boneWing"] = fh4_skeleton.Bone(wing_parent, ident, ident, ident)
    bones["boneWing"] = fh4_skeleton.Bone("root_boneWing", ident, l_wing, np.linalg.inv(l_wing))
    skel = fh4_skeleton.Skeleton("GrannyRootBone", basis, ident, bones)
    ident_q = [0.0, 0.0, 0.0, 1.0]
    eye_s = _const_curve(np.eye(3).ravel())
    pos = gr.Curve(1, np.array([0.0, 1.0]), np.array([[0.0, 0.7, -1.9], [0.0, 0.85, -1.9]]))
    tracks = {"boneWing": gr.Track(_const_curve(ident_q), pos, eye_s)}
    stage = fh4_aero._StageClip(1, "wing_open", 1.0, tracks, basis, np.linalg.inv(basis))
    origins = {"boneWing": np.array([0.0, 0.7, 1.9], dtype=float)}
    plan = fh4_aero.Fh4AeroPlan(
        (stage,), skel, frozenset({"boneWing"}), origins, drawn_bones={"boneWing"}, has_trunk_clip=has_trunk_clip
    )
    return plan


class TestFh4AeroBoneAncestry(unittest.TestCase):
    def setUp(self) -> None:
        self.place = Placement(-0.4, 0.15)
        self.wing_sec = _section("wing_fh4_boneWing", [(0.0, 0.7, 1.9), (0.3, 0.7, 1.9), (0.0, 0.75, 1.95)])
        self.near_pts = [(0.0, 0.71, 1.9), (0.3, 0.71, 1.9), (0.0, 0.76, 1.95)]
        self.far_pts = [(0.0, 0.1, 0.0), (0.3, 0.1, 0.0), (0.0, 0.15, 0.05)]

    def test_bone_trunk_descendant_overrides_mount_touch_to_boot_role_5(self) -> None:
        donor = _structural_donor(with_boot=True)
        # Body touches wing while trunk is far away: MOUNT_TOUCH would wrongly choose 38,
        # but boneTrunk ancestry + trunk section must choose boot (role 5).
        body = [self.wing_sec, _section("body", self.near_pts), _section("trunk", self.far_pts)]
        for trunk_name in ("boneTrunk", "bonetrunk"):
            with self.subTest(trunk_name=trunk_name):
                plan = _make_aero_plan(wing_parent=trunk_name, trunk_bone_name=trunk_name)
                grps = fh4_aero.groups(plan, None, body, self.place, donor)
                self.assertEqual(len(grps), 1)
                self.assertEqual(grps[0].owner_role, 5)
                self.assertFalse(grps[0].reuse_owner)

    def test_bone_trunk_descendant_without_trunk_section_or_boot_role_uses_chassis_38(self) -> None:
        # Trunkless car (like MCL_P1_13) with boneTrunk in skeleton -> role 38.
        plan = _make_aero_plan(wing_parent="boneTrunk", trunk_bone_name="boneTrunk")
        body_no_trunk = [self.wing_sec, _section("body", self.near_pts)]
        grps = fh4_aero.groups(plan, None, body_no_trunk, self.place, _structural_donor(with_boot=True))
        self.assertEqual(len(grps), 1)
        self.assertEqual(grps[0].owner_role, 38)

        # Donor lacking boot role 5 -> falls back cleanly to chassis role 38.
        body_with_trunk = [self.wing_sec, _section("body", self.far_pts), _section("trunk", self.near_pts)]
        grps_no5 = fh4_aero.groups(plan, None, body_with_trunk, self.place, _structural_donor(with_boot=False))
        self.assertEqual(len(grps_no5), 1)
        self.assertEqual(grps_no5[0].owner_role, 38)

    def test_root_rigged_wing_on_boned_or_animated_trunk_forces_chassis_38(self) -> None:
        donor = _structural_donor(with_boot=True)
        # Trunk touches wing while body is far away: MOUNT_TOUCH would wrongly choose 5,
        # but root-rigged wing on a boned or animated trunk car must choose chassis (38).
        body = [self.wing_sec, _section("trunk", self.near_pts), _section("body", self.far_pts)]
        for label, trunk_bone, has_clip in (
            ("boned_trunk", "boneTrunk", False),
            ("animated_trunk_only", None, True),
            ("boned_and_animated", "boneTrunk", True),
        ):
            with self.subTest(label=label):
                plan = _make_aero_plan(wing_parent="root", trunk_bone_name=trunk_bone, has_trunk_clip=has_clip)
                grps = fh4_aero.groups(plan, None, body, self.place, donor)
                self.assertEqual(len(grps), 1)
                self.assertEqual(grps[0].owner_role, 38)

    def test_unboned_unanimated_trunk_falls_back_to_mount_touch(self) -> None:
        donor = _structural_donor(with_boot=True)
        plan = _make_aero_plan(wing_parent="root", trunk_bone_name=None, has_trunk_clip=False)
        body_boot = [self.wing_sec, _section("trunk", self.near_pts), _section("body", self.far_pts)]
        body_chassis = [self.wing_sec, _section("trunk", self.far_pts), _section("body", self.near_pts)]
        self.assertEqual(fh4_aero.groups(plan, None, body_boot, self.place, donor)[0].owner_role, 5)
        self.assertEqual(fh4_aero.groups(plan, None, body_chassis, self.place, donor)[0].owner_role, 38)

    def test_prepare_records_has_trunk_clip_from_archive(self) -> None:
        plan_tmpl = _make_aero_plan(wing_parent="root", trunk_bone_name=None)
        for has_clip in (False, True):
            with self.subTest(has_clip=has_clip), zipfile.ZipFile(io.BytesIO(), "w") as z:
                z.writestr("scene/car_skeleton.gr2", b"skel")
                if has_clip:
                    z.writestr("Animations/trunk_open.gr2", b"clip")
                with (
                    patch.object(fh4_gsf, "read_aero_stages", return_value=(fh4_gsf.AeroStage(1, "wing_open"),)),
                    patch.object(fh4_skeleton, "read_skeleton", return_value=plan_tmpl.skeleton),
                    patch.object(fh4_aero, "_read_clip", return_value=plan_tmpl.stages[0]),
                ):
                    got = fh4_aero.prepare(z)
                    self.assertIsNotNone(got)
                    assert got is not None
                    self.assertEqual(got.has_trunk_clip, has_clip)


class TestPlateLocatorBonePriority(unittest.TestCase):
    def setUp(self) -> None:
        self.place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
        self.host_rear = P.HostPlate("rear", (0.0, 0.45, -2.0), SIZE, (0, 0), 2)
        self.host_front = P.HostPlate("front", (0.0, 0.35, 2.0), SIZE, (0, 0), 2)

    def test_bone_section_treats_root_prefixed_anchors_as_body(self) -> None:
        self.assertEqual(P._bone_section("root"), "body")
        self.assertEqual(P._bone_section("root_boneTrunk"), "body")
        self.assertEqual(P._bone_section("boneTrunk"), "trunk")
        self.assertEqual(P._bone_section("boneTrunkCustom"), "trunk")
        self.assertEqual(P._bone_section("trunkSlaveTop"), "trunk")
        self.assertEqual(P._bone_section("boneBumperR_license"), "bumperRa")
        self.assertEqual(P._bone_section("boneBumperF_license"), "bumperFa")

    def test_explicit_bone_preserved_over_body_hit_when_panel_exists(self) -> None:
        # Depth map directly behind plate hits a "body" bezel at z = -2.000,
        # while the car also has a "trunk" section elsewhere on the rear.
        body_bezel = rear_quad(-0.6, 0.6, 0.1, 0.8, -2.000, cls=1, name="body")
        trunk_elsewhere = rear_quad(-0.6, 0.6, 0.9, 1.3, -1.900, cls=1, name="trunk")
        tris = body_bezel + trunk_elsewhere
        for bone in ("boneTrunk", "boneTrunkCustom", "trunkSlaveTop"):
            with self.subTest(bone=bone):
                loc = _forza_plate_slab(width=0.305, height=0.152, z_forza=2.015, y_centre=0.35, bone=bone)
                sl = P._scene_locator([loc], "rear", self.place, z_mid=0.0)
                plate = P.plan_end(tris, "rear", self.host_rear, 0.45, 0.0, 0.9, scene_locator=sl)
                self.assertEqual(plate.surface, "trunk")
                # Depth still snaps cleanly to the body bezel at -2.000 - PROUD.
                self.assertAlmostEqual(plate.depth, -2.000 - P.PROUD, delta=0.002)

    def test_explicit_bone_not_used_when_section_absent_in_car(self) -> None:
        # Like FOR_BroncoBJ_75: bone is boneTrunk but car has no "trunk" section -> stays "body".
        body_only = rear_quad(-0.6, 0.6, 0.1, 0.8, -2.000, cls=1, name="body")
        loc = _forza_plate_slab(width=0.305, height=0.152, z_forza=2.015, y_centre=0.35, bone="boneTrunk")
        sl = P._scene_locator([loc], "rear", self.place, z_mid=0.0)
        plate = P.plan_end(body_only, "rear", self.host_rear, 0.45, 0.0, 0.9, scene_locator=sl)
        self.assertEqual(plate.surface, "body")

    def test_explicit_bone_does_not_overwrite_specific_non_body_panel(self) -> None:
        # Like ALF_4C_14 (root_boneTrunk) / ROS_Q1_10 (boneTrunk on bumperRa clamshell):
        # depth map hits bumperRa directly -> bumperRa is preserved.
        bumper = rear_quad(-0.6, 0.6, 0.1, 0.8, -2.000, cls=1, name="bumperRa")
        trunk = rear_quad(-0.6, 0.6, 0.9, 1.3, -1.900, cls=1, name="trunk")
        for bone in ("boneTrunk", "root_boneTrunk"):
            with self.subTest(bone=bone):
                loc = _forza_plate_slab(width=0.305, height=0.152, z_forza=2.015, y_centre=0.35, bone=bone)
                sl = P._scene_locator([loc], "rear", self.place, z_mid=0.0)
                plate = P.plan_end(bumper + trunk, "rear", self.host_rear, 0.45, 0.0, 0.9, scene_locator=sl)
                self.assertEqual(plate.surface, "bumperRa")

    def test_explicit_bumper_bones_preserved_over_body_hit(self) -> None:
        body_bezel = rear_quad(-0.6, 0.6, 0.1, 0.8, -2.000, cls=1, name="body")
        bumper_r = rear_quad(-0.6, 0.6, 0.0, 0.09, -1.950, cls=1, name="bumperRa")
        loc = _forza_plate_slab(width=0.305, height=0.152, z_forza=2.015, y_centre=0.35, bone="boneBumperR_license")
        sl = P._scene_locator([loc], "rear", self.place, z_mid=0.0)
        plate = P.plan_end(body_bezel + bumper_r, "rear", self.host_rear, 0.45, 0.0, 0.9, scene_locator=sl)
        self.assertEqual(plate.surface, "bumperRa")


def _quad_tris(x0: float, x1: float, y0: float, y1: float, z: float, *, repeat: int = 1) -> np.ndarray:
    """Create `2 * repeat` triangles covering rectangle [x0,x1] x [y0,y1] at constant z."""
    tris = []
    xs = np.linspace(x0, x1, repeat + 1)
    for i in range(repeat):
        a, b = float(xs[i]), float(xs[i + 1])
        tris.append(((a, y0, z), (b, y0, z), (b, y1, z)))
        tris.append(((a, y0, z), (b, y1, z), (a, y1, z)))
    return np.asarray(tris, dtype=np.float64)


class _DummyDamage(_GeometryMixin):
    """Minimal DamagePlan stub exercising `_GeometryMixin.plate_panel`."""

    def __init__(self, panels: dict[tuple[int, int], Panel], boxes: dict[tuple[int, int], Box], field) -> None:
        self.panels = panels
        self._boxes = boxes
        self.full_field = field
        self.chassis = (0, 0)
        self.independent = None

    def panels_with(self, roles) -> list[Panel]:
        return [p for p in self.panels.values() if p.role in roles]

    def _first(self, roles) -> tuple[int, int] | None:
        for r in roles:
            for p in self.panels.values():
                if p.role == r:
                    return p.pair
        return None

    def _host_box(self, pair) -> Box | None:
        return self._boxes.get(pair)

    def _source(self, _f, pair):
        return pair, False


class TestPlatePanelExactTriangleDistance(unittest.TestCase):
    def _build_field(
        self, box: Box, by_pair: dict[tuple[int, int], np.ndarray], *, array_backed: bool = True
    ) -> HostField:
        c = np.asarray(box.centre, dtype=np.float64)
        hs = np.maximum(np.asarray(box.size, dtype=np.float64) * 0.5, 1e-3)
        chunks = []
        pairs: list[tuple[int, int]] = []
        for pr, w_tris in by_pair.items():
            chunks.append((w_tris - c) / hs)
            pairs.extend([pr] * len(w_tris))
        norm = np.concatenate(chunks, axis=0) if chunks else np.empty((0, 3, 3), dtype=np.float64)
        normals = np.tile(np.array([[0.0, 0.0, -1.0]]), (len(norm), 1))
        paint = np.ones(len(norm), dtype=bool)
        if array_backed:
            tris = _ArrayTris(norm, normals, pairs, paint)
        else:
            tris = [
                (
                    (tuple(norm[i, 0].tolist()), tuple(norm[i, 1].tolist()), tuple(norm[i, 2].tolist())),
                    pairs[i],
                    (0.0, 0.0, -1.0),
                    True,
                )
                for i in range(len(norm))
            ]
        return HostField(points=[], disp=[], pairs=[], box=box, tris=tris)

    def test_exact_triangle_distance_breaks_chassis_aabb_tie_for_trunk_and_bumper(self) -> None:
        # Chassis (0, 0) box spans the whole car, so AABB _box_dist2(38) == 0.0 always ties
        # and beats trunk (5) and rear bumper (36). Exact triangle distance resolves all three!
        car_box = Box((-0.9, 0.0, -2.3), (0.9, 1.3, 2.3))
        panels = {
            (0, 0): Panel((0, 0), [], 0, 38),
            (5, 5): Panel((5, 5), [], 5, 5),
            (6, 6): Panel((6, 6), [], 6, 36),
        }
        boxes = {
            (0, 0): car_box,
            (5, 5): Box((-0.7, 0.65, -2.05), (0.7, 1.05, -1.50)),
            (6, 6): Box((-0.8, 0.15, -2.10), (0.8, 0.55, -1.60)),
        }
        # Repeat=12 -> 24 triangles per panel, exercising the >16 AABB prefilter branch too.
        chassis_tris = np.concatenate(
            [_quad_tris(-0.9, 0.9, 0.1, 1.2, -1.85, repeat=12), _quad_tris(-0.9, 0.9, 0.1, 1.2, 2.2, repeat=4)],
            axis=0,
        )
        trunk_tris = _quad_tris(-0.7, 0.7, 0.65, 1.05, -2.00, repeat=12)
        bumper_tris = _quad_tris(-0.8, 0.8, 0.15, 0.55, -2.02, repeat=12)

        for array_backed in (True, False):
            with self.subTest(array_backed=array_backed):
                field = self._build_field(
                    car_box,
                    {(0, 0): chassis_tris, (5, 5): trunk_tris, (6, 6): bumper_tris},
                    array_backed=array_backed,
                )
                dmg = _DummyDamage(panels, boxes, field)

                plate_on_trunk = P.Plate("rear", (0.0, 0.85), (0.26, 0.12), 0.0, -2.003, "forza-locator", "body")
                self.assertEqual(dmg.plate_panel(plate_on_trunk, 1), (5, 5))

                plate_on_bumper = P.Plate("rear", (0.0, 0.35), (0.26, 0.12), 0.0, -2.023, "forza-locator", "body")
                self.assertEqual(dmg.plate_panel(plate_on_bumper, 1), (6, 6))

                # Plate genuinely on chassis fascia (between trunk & bumper, z=-1.853) stays on chassis (38).
                plate_on_chassis = P.Plate("rear", (0.0, 0.60), (0.26, 0.10), 0.0, -1.853, "forza-locator", "body")
                self.assertEqual(dmg.plate_panel(plate_on_chassis, 1), (0, 0))

    def test_unnormalizes_anisotropic_box_to_true_euclidean_metres(self) -> None:
        # Car box is 3.5x longer in Z than Y (half-size Y=0.65 m vs Z=2.30 m).
        # Plate at (0, 0.50, -2.00):
        # - Trunk plane at y=0.52 (20 mm in Y; 0.0308 in normalized Y)
        # - Chassis plane at z=-1.96 (40 mm in Z; 0.0174 in normalized Z — would WRONGLY win if not un-normalized!)
        car_box = Box((-0.9, 0.0, -2.3), (0.9, 1.3, 2.3))
        panels = {
            (0, 0): Panel((0, 0), [], 0, 38),
            (5, 5): Panel((5, 5), [], 5, 5),
        }
        boxes = {(0, 0): car_box, (5, 5): Box((-0.5, 0.45, -2.1), (0.5, 0.60, -1.9))}
        # Horizontal trunk lip at y = 0.52 spanning z in [-2.05, -1.95]
        trunk_tris = np.asarray(
            [((-0.5, 0.52, -2.05), (0.5, 0.52, -2.05), (0.5, 0.52, -1.95))],
            dtype=np.float64,
        )
        chassis_tris = _quad_tris(-0.5, 0.5, 0.40, 0.60, -1.96, repeat=1)
        field = self._build_field(car_box, {(0, 0): chassis_tris, (5, 5): trunk_tris})
        dmg = _DummyDamage(panels, boxes, field)
        plate = P.Plate("rear", (0.0, 0.50), (0.04, 0.02), 0.0, -2.00, "forza-locator", "body")
        self.assertEqual(dmg.plate_panel(plate, 1), (5, 5))

    def test_mock_and_empty_field_fallback_to_box_dist2(self) -> None:
        panels = {
            (5, 5): Panel((5, 5), [], 5, 5),
            (6, 6): Panel((6, 6), [], 6, 36),
        }
        boxes = {
            (5, 5): Box((-0.7, 0.7, -2.0), (0.7, 1.1, -1.5)),
            (6, 6): Box((-0.8, 0.1, -2.1), (0.8, 0.5, -1.6)),
        }
        plate = P.Plate("rear", (0.0, 0.30), (0.26, 0.12), 0.0, -2.12, "forza-locator", "body")

        for field in (
            None,
            Mock(),
            SimpleNamespace(box=Mock(), tris=Mock()),
            HostField(points=[], disp=[], pairs=[], box=Box((-1, 0, -2), (1, 1, 2)), tris=[]),
        ):
            with self.subTest(field=type(field).__name__):
                dmg = _DummyDamage(panels, boxes, field)
                self.assertEqual(dmg.plate_panel(plate, 1), (6, 6))

        # Mock plate whose .corners() returns a Mock() still works cleanly with real triangles.
        car_box = Box((-0.9, 0.0, -2.3), (0.9, 1.3, 2.3))
        field = self._build_field(
            car_box,
            {(5, 5): _quad_tris(-0.5, 0.5, 0.7, 1.1, -2.0), (6, 6): _quad_tris(-0.5, 0.5, 0.1, 0.5, -2.1)},
        )
        dmg = _DummyDamage(panels, boxes, field)
        mock_plate = Mock(surface="body", end="rear")
        mock_plate.point.return_value = (0.0, 0.85, -2.01)
        self.assertEqual(dmg.plate_panel(mock_plate, 1), (5, 5))

        # Partial HostField.tris (missing a candidate panel, e.g. host-free field omitting
        # trunk role 5) must NOT compare exact triangle distance for 38 against AABB 0.0 for 5;
        # it falls back cleanly to _box_dist2 when self.car.body is absent.
        car_box = Box((-0.9, 0.0, -2.3), (0.9, 1.3, 2.3))
        partial_panels = {(0, 0): Panel((0, 0), [], 0, 38), (5, 5): Panel((5, 5), [], 5, 5)}
        partial_boxes = {(0, 0): car_box, (5, 5): Box((-0.7, 0.6, -2.05), (0.7, 1.1, -1.5))}
        only_38_field = self._build_field(car_box, {(0, 0): _quad_tris(-0.5, 0.5, 0.6, 1.1, -2.00)})
        dmg_partial = _DummyDamage(partial_panels, partial_boxes, only_38_field)
        self.assertEqual(
            dmg_partial.plate_panel(
                P.Plate("rear", (0.0, 0.85), (0.26, 0.12), 0.0, -2.003, "forza-locator", "body"), 1
            ),
            (0, 0),
        )

    def test_assigned_car_body_triangles_resolve_all_panels_when_field_omits_trunk_and_bumper(self) -> None:
        # Mirror real host-free DamagePlan: full_field.tris only has BODY role 38, while
        # car.body + assignment supply exact LOD-1 placed triangles for chassis (38),
        # trunk (5), and rear bumper (36).
        from dsfforza.convert.damage.assign_map import _AssignMap
        from dsfforza.formats import carbin

        def make_forza_sec(name: str, x0: float, x1: float, y0: float, y1: float, z_forza: float) -> carbin.Section:
            pts = [(-x1, y0, -z_forza), (-x0, y0, -z_forza), (-x0, y1, -z_forza), (-x1, y1, -z_forza)]
            verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)) for p in pts]
            sub = carbin.SubSection("body", 1, 4, (), [0, 1, 2, 0, 2, 3])
            return carbin.Section(name, (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, verts, verts, [sub], 3)

        # In DSF coords (place dy=0, dz=0 -> x=-fx, y=fy, z=-fz):
        # body at z=-1.90, trunk at z=-2.00 (y in 0.7..1.1), bumperRa at z=-2.02 (y in 0.15..0.55)
        body_sec = make_forza_sec("body", -0.8, 0.8, 0.1, 1.2, -1.90)
        trunk_sec = make_forza_sec("trunk", -0.6, 0.6, 0.7, 1.1, -2.00)
        bumper_sec = make_forza_sec("bumperRa", -0.7, 0.7, 0.15, 0.55, -2.02)
        body = [body_sec, trunk_sec, bumper_sec]

        assign = _AssignMap()
        assign.set_sub_uniform(id(body_sec.subsections[0]), (0, 0), 2)
        assign.set_sub_uniform(id(trunk_sec.subsections[0]), (5, 5), 2)
        assign.set_sub_uniform(id(bumper_sec.subsections[0]), (6, 6), 2)

        car_box = Box((-0.9, 0.0, -2.3), (0.9, 1.3, 2.3))
        panels = {
            (0, 0): Panel((0, 0), [], 0, 38),
            (5, 5): Panel((5, 5), [], 5, 5),
            (6, 6): Panel((6, 6), [], 6, 36),
        }
        boxes = {
            (0, 0): car_box,
            (5, 5): Box((-0.6, 0.7, -2.05), (0.6, 1.1, -1.5)),
            (6, 6): Box((-0.7, 0.15, -2.10), (0.7, 0.55, -1.6)),
        }
        # full_field.tris intentionally holds ONLY role 38 (matching _build_host_free_field).
        only_38_field = self._build_field(car_box, {(0, 0): _quad_tris(-0.8, 0.8, 0.1, 1.2, -1.90)})
        dmg = _DummyDamage(panels, boxes, only_38_field)
        dmg.car = SimpleNamespace(body=body)
        dmg.place = Placement(dy=0.0, dz=0.0)
        dmg._assign = {(id(body), 1): assign}

        # Plate at z=-2.003 on trunk -> (5, 5); at z=-2.023 on bumper -> (6, 6);
        # plate at z=-1.903 on body (60 mm from trunk/bumper, even inside trunk's AABB!) -> (0, 0)!
        self.assertEqual(
            dmg.plate_panel(P.Plate("rear", (0.0, 0.85), (0.26, 0.12), 0.0, -2.003, "forza-locator", "body"), 1),
            (5, 5),
        )
        self.assertEqual(
            dmg.plate_panel(P.Plate("rear", (0.0, 0.35), (0.26, 0.12), 0.0, -2.023, "forza-locator", "body"), 1),
            (6, 6),
        )
        self.assertEqual(
            dmg.plate_panel(P.Plate("rear", (0.0, 0.85), (0.26, 0.12), 0.0, -1.903, "forza-locator", "body"), 1),
            (0, 0),
        )

    def test_point_to_tris_d2_prefilter_matches_bruteforce(self) -> None:
        rng = np.random.default_rng(7)
        tris = rng.uniform(-1.0, 1.0, size=(200, 3, 3))
        pts = rng.uniform(-1.2, 1.2, size=(12, 3))
        fast = _point_to_tris_d2(pts, tris)
        from dsfforza.convert.damage.uv import closest_on_triangles

        brute = np.array([float(closest_on_triangles(p, tris)[0].min()) for p in pts])
        np.testing.assert_allclose(fast, brute, rtol=1e-12, atol=1e-14)


if __name__ == "__main__":
    unittest.main()
