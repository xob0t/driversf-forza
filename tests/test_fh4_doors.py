"""FH4 rigid front/rear door ownership, two-way assignment, and 3D source hinges."""

import math
import struct
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from dsfforza.convert import fh4, fh4_doors, fh4_glass
from dsfforza.convert.forza2dsf import conversion
from dsfforza.convert.forza2dsf.car import SceneInputs
from dsfforza.formats import carbin, fh4_skeleton, upvh


def _material(name, shader):
    return SimpleNamespace(name=name, params=SimpleNamespace(shader_name=shader, parameters={}))


def _part(kind, name, shader, *, bone="boneDoorLF", mask=10, transform=None, skinned=0):
    if transform is None:
        mat = np.eye(4)
        if bone in ("boneDoorLF", "boneDoorLR"):
            mat[3, 0] = -0.8
        elif bone in ("boneDoorRF", "boneDoorRR"):
            mat[3, 0] = 0.8
    else:
        mat = np.array(transform, dtype=float)
    rig = SimpleNamespace(bones=[SimpleNamespace(name=bone, transform=mat)])
    mesh = SimpleNamespace(
        name=name + "_a",
        render_pass=28,
        levels_of_detail=mask,
        material_id=0,
        bone_index=0,
        skinning_elements_count=skinned,
    )
    model = SimpleNamespace(
        attachment=(0, f"{kind}_{name}.modelbin"),
        draw_groups=3,
        meshes=[mesh],
        materials=[_material("slot", shader)],
        skeleton=rig,
    )
    return kind, model, mask


def _rodrigues(axis, angle_deg):
    u = np.asarray(axis, dtype=float)
    u = u / np.linalg.norm(u)
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    ux, uy, uz = u
    k = np.array([[0.0, -uz, uy], [uz, 0.0, -ux], [-uy, ux, 0.0]])
    return c * np.eye(3) + s * k + (1.0 - c) * np.outer(u, u)


def _make_track(duration, axis_art, angle_deg, pivot_local=(0.0, 0.0, 0.0), *, disp_vec=(0.0, 0.0, 0.0), drift_deg=0.0):
    def matrix(t):
        frac = 0.0 if duration <= 0 else t / duration
        ax = np.asarray(axis_art, dtype=float)
        ax = ax / np.linalg.norm(ax)
        if drift_deg:
            # Tilt the rotation axis over time to simulate multi-axis kinematics.
            ortho = np.cross(ax, [1.0, 0.0, 0.0])
            if np.linalg.norm(ortho) < 1e-6:
                ortho = np.cross(ax, [0.0, 0.0, 1.0])
            ortho /= np.linalg.norm(ortho)
            ax = _rodrigues(ortho, drift_deg * frac) @ ax
        m = np.eye(4)
        m[:3, :3] = _rodrigues(ax, angle_deg * frac)
        m[:3, 3] = np.asarray(pivot_local, dtype=float) + np.asarray(disp_vec, dtype=float) * frac
        return m

    return SimpleNamespace(matrix=matrix)


def _make_skeleton(bone_name, parent_world=None, local=None, parent="root"):
    pw = np.eye(4) if parent_world is None else np.asarray(parent_world, dtype=float)
    loc = np.eye(4) if local is None else np.asarray(local, dtype=float)
    inv_w = np.linalg.inv(pw @ loc)
    bones = {
        "GrannyRootBone": fh4_skeleton.Bone(None, np.eye(4), np.eye(4), np.eye(4)),
        "root": fh4_skeleton.Bone("GrannyRootBone", np.eye(4), np.eye(4), np.eye(4)),
        bone_name: fh4_skeleton.Bone(parent, pw, loc, inv_w),
    }
    if parent not in bones:
        bones[parent] = fh4_skeleton.Bone("root", np.eye(4), np.eye(4), np.eye(4))
    return fh4_skeleton.Skeleton("GrannyRootBone", np.diag([1.0, 1.0, -1.0, 1.0]), np.eye(4), bones)


class FakeArchive:
    def __init__(self, names=()):
        self._names = list(names)

    def namelist(self):
        return list(self._names)

    def read(self, name):
        return name.encode("ascii")


class DoorBindingsAndOrigin(unittest.TestCase):
    def setUp(self):
        self.track = Mock()
        self.track.orientation.sample.side_effect = lambda t: np.array([0, 1, 0, 0]) if t else np.array([0, 0, 0, 1])
        self.motion = self.enterContext(patch.object(fh4, "motion", return_value=(1.0, self.track, None)))

    def test_proves_door_bones_without_panes_and_tags_companion_kinds(self):
        # Loadstar/Bronco/F50 have no ordinary door_panes, yet have rigid Doors + Details/Hood companions.
        door = _part("Doors", "doorlf", "carpaint_standard", bone="boneDoorLF")
        speaker = _part("Details", "speakerdoorlf", "int_simplediffuse", bone="boneDoorLF")
        mirror_base = _part("Hood", "mirrorbaself", "ext_simpleplastic", bone="boneDoorLF")
        child_mirror = _part("Doors", "wingmirrorl", "ext_simpleplastic", bone="boneMirrorL")
        skinned = _part("Doors", "doorhandlelf", "ext_simplemetal", bone="boneDoorLF", skinned=1)
        wrong_xf = _part("Doors", "doorhandlelf", "ext_simplemetal", bone="boneDoorLF", transform=np.diag([1, 1, 1, 1]))
        wrong_xf[1].skeleton.bones[0].transform[0, 3] = 0.25

        bindings = fh4_doors.door_bindings([door, speaker, mirror_base, child_mirror], set(), object())
        self.assertEqual(set(bindings), {"boneDoorLF"})
        for kind, model, _ in (door, speaker, mirror_base):
            mesh = model.meshes[0]
            part = mesh.name.split("_")[0].lower()
            orig = fh4_doors.door_origin(bindings, kind, model, mesh, part, model.materials[0])
            self.assertIsNotNone(orig)
            self.assertEqual(orig.bone, "boneDoorLF")
        for kind, model, _ in (child_mirror, skinned, wrong_xf):
            mesh = model.meshes[0]
            part = mesh.name.split("_")[0].lower()
            self.assertIsNone(fh4_doors.door_origin(bindings, kind, model, mesh, part, model.materials[0]))

    def test_rear_origins_reach_all_rigid_door_companions(self):
        door = _part("Doors", "doorlr", "carpaint_standard", bone="boneDoorLR")
        speaker = _part("Details", "speakerdoorlr", "int_simplediffuse", bone="boneDoorLR")
        ext_pane = _part("Windows", "glasslm", "car_window", bone="boneDoorLR")
        in_pane = _part("InteriorWindows", "glasslmint", "car_window_interior", bone="boneDoorLR")
        child = _part("Doors", "handlelr", "ext_simplemetal", bone="boneHandleLR")
        bindings = fh4_doors.door_bindings([door], set(), object())
        self.assertEqual(set(bindings), {"boneDoorLR"})

        def origin(row):
            kind, model, _ = row
            mesh = model.meshes[0]
            return fh4_doors.door_origin(bindings, kind, model, mesh, mesh.name.split("_")[0], model.materials[0])

        for row in (door, speaker, ext_pane, in_pane):
            self.assertEqual(origin(row).bone, "boneDoorLR")
        self.assertIsNone(origin(child))
        in_pane[1].meshes[0].skinning_elements_count = 1
        self.assertIsNone(origin(in_pane))
        in_pane[1].meshes[0].skinning_elements_count = 0
        in_pane[1].skeleton.bones[0].transform[0, 3] = 0.25
        self.assertIsNone(origin(in_pane))
        self.motion.side_effect = ValueError("missing clip")
        self.assertEqual(fh4_doors.door_bindings([door], set(), object()), {})


class CabinDoorGlass(unittest.TestCase):
    def setUp(self):
        self.panels = {
            role: SimpleNamespace(pair=pair, part=1, record=SimpleNamespace(hinge=0))
            for role, pair in ((31, (8, 9)), (32, (6, 7)), (54, (22, 25)), (55, (20, 23)))
        }
        self.damage = SimpleNamespace(
            panels_with=lambda roles: [self.panels[r] for r in roles if r in self.panels],
            swinging={p.pair for p in self.panels.values()},
            assignment=lambda *_: {},
        )
        bones = frozenset("boneDoor" + side for side in ("LF", "RF", "LR", "RR"))
        self.car = SimpleNamespace(body=[], scene=SceneInputs([], {}, [], door_bones=bones))

    @staticmethod
    def pane(name, part, side, *, exterior=False):
        kind, shader = ("Windows", "car_window") if exterior else ("InteriorWindows", "car_window_interior")
        draw = fh4_glass.DoorDraw(0, "window.modelbin", 0, kind, part, shader, "boneDoor" + side, ())
        sub = fh4_glass.DoorSection("window", int(exterior), 4, (0, 1, 0, 1) * 2, [0, 1, 2], draw)
        return SimpleNamespace(name=name, subsections=[sub])

    def bindings(self):
        opts = conversion.ConvertOptions(damage=True, host_free_hierarchy=True)
        return conversion._interior_glass_bindings(self.damage, self.car, opts, None)

    def test_small_exterior_aliases_in_body_without_ordinary_door_panes(self):
        for side in ("LF", "RF"):
            self.car.body.append(self.pane("body", f"glass{side.lower()}small", side, exterior=True))
            self.car.scene.cockpit.append(self.pane("glass" + side, f"glass{side.lower()}int", side))
        self.assertEqual(self.bindings(), ({"glassLF": bytes((8, 9, 0, 1)), "glassRF": bytes((6, 7, 0, 1))}, None))
        self.car.body.clear()
        self.assertEqual(self.bindings(), ({}, None))

    def test_rear_mid_and_quarter_glass_follow_bones_and_swinging_doors(self):
        self.car.scene.cockpit = [
            self.pane("glassLM", "glasslmint", "LR"),
            self.pane("glassLR", "glasslrint", "LR"),
            self.pane("window_glassrmsmall", "glassrmsmallint", "RR"),
            self.pane("glassRR", "glassrrint", "RR"),
        ]
        left, right = bytes((22, 25, 0, 1)), bytes((20, 23, 0, 1))
        self.assertEqual(
            self.bindings(), ({"glassLM": left, "glassLR": left, "window_glassrmsmall": right, "glassRR": right}, None)
        )
        self.assertEqual(
            set(fh4_doors.swinging_doors(self.damage, self.car.scene.door_bones)),
            {"boneDoorLF", "boneDoorRF", "boneDoorLR", "boneDoorRR"},
        )
        self.assertEqual(
            set(fh4_doors.swinging_doors(self.damage, self.car.scene.door_bones, roles=fh4_doors.DOOR_ROLES)),
            {"boneDoorLF", "boneDoorRF"},
        )

    def test_missing_held_and_incomplete_rear_panels_keep_fallback(self):
        self.car.scene.cockpit = [self.pane("glassLR", "glasslrint", "LR"), self.pane("glassRR", "glassrrint", "RR")]
        self.panels[54].record.hinge = -1
        self.panels[55].part = None
        self.assertEqual(self.bindings(), ({}, None))
        del self.panels[54]
        self.panels[55].part = 1
        self.damage.swinging.clear()
        self.assertEqual(self.bindings(), ({}, None))

    def test_preserve_existing_links_fixed_quarters_and_non_door_glass(self):
        mixed = self.pane("glassLM", "glasslmint", "LR")
        mixed.subsections.append(carbin.SubSection("window", 0, 4, (0, 1, 0, 1) * 2, [3, 4, 5]))
        self.car.scene.cockpit = [
            mixed,
            self.pane("glassF", "glassfint", "LR"),
            self.pane("glassR", "glassrint", "RR"),
            self.pane("glassT", "glasstint", "LR"),
            self.pane("glassRR", "glassrrint", "RR"),
        ]
        skin = {"glassRR": bytes((0, 17, 0, 1))}
        fh4_doors.cabin_door_glass(self.damage, self.car, skin)
        self.assertEqual(skin, {"glassRR": bytes((0, 17, 0, 1))})


class DoorHingesAndRake(unittest.TestCase):
    def _extract(self, track, skeleton, clip_tracks=("boneDoorLF",), basis=None):
        archive = FakeArchive(["scene/car_skeleton.gr2"])
        b = np.diag([1.0, 1.0, -1.0, 1.0]) if basis is None else basis
        with (
            patch.object(fh4_skeleton, "read_skeleton", return_value=skeleton),
            patch.object(fh4_doors, "_clip_track_names", return_value=set(clip_tracks)),
            patch.object(fh4, "motion", return_value=(1.0, track, b)),
        ):
            return fh4_doors.door_hinges(archive, {"boneDoorLF"})

    def test_pure_single_axis_hinges_across_conventional_tilted_butterfly_and_near_180(self):
        # Art-space axis -> Forza-space axis via basis B = diag(1, 1, -1) (det = -1):
        # B R_art B^-1 has right-handed axis det(B) * B * u_art = (-ux, -uy, +uz).
        cases = [
            ("conventional_lf", (0.0, 1.0, 0.0), 60.0, (0.0, -1.0, 0.0)),
            ("tilted_ah", (0.046, 0.986, 0.164), 60.0, (-0.046, -0.986, 0.164)),
            ("butterfly", (-0.528, 0.382, 0.758), 65.0, (0.528, -0.382, 0.758)),
            ("near_180", (0.0, 0.0, -1.0), 176.1, (0.0, 0.0, -1.0)),
        ]
        for label, axis_art, angle, expected_forza in cases:
            with self.subTest(label=label):
                pivot_art = (-0.75, 0.45, 0.80)
                loc = np.eye(4)
                loc[:3, 3] = pivot_art
                sk = _make_skeleton("boneDoorLF", local=loc)
                track = _make_track(1.0, axis_art, angle, pivot_local=pivot_art)
                hinges = self._extract(track, sk)
                self.assertIn(31, hinges)
                h = hinges[31]
                np.testing.assert_allclose(h.pivot, (-0.75, 0.45, -0.80), atol=1e-6)
                exp_u = np.asarray(expected_forza) / np.linalg.norm(expected_forza)
                np.testing.assert_allclose(h.axis, exp_u, atol=1e-3)

    def test_finite_screw_projects_multilink_drifting_and_animated_ancestor_and_rejects_sliding(self):
        loc = np.eye(4)
        loc[:3, 3] = (-0.75, 0.45, 0.80)
        sk = _make_skeleton("boneDoorLF", local=loc)
        # Translating scissor door (30.8 mm like BUG_EB110SS_92) -> exact finite screw pivot & axis.
        t_disp = _make_track(1.0, (1.0, 0.0, 0.0), 76.0, pivot_local=loc[:3, 3], disp_vec=(0.0, 0.0308, 0.0))
        h_disp = self._extract(t_disp, sk)
        self.assertIn(31, h_disp)
        np.testing.assert_allclose(h_disp[31].axis, (-1.0, 0.0, 0.0), atol=1e-5)
        # Rotating p0 by 76 deg around h_disp[31] reproduces p_end = p0 + (0, 0.0308, 0) exactly.
        p0_f = np.array([-0.75, 0.45, -0.80])
        p_end_f = p0_f + np.array([0.0, 0.0308, 0.0])
        piv = np.asarray(h_disp[31].pivot)
        np.testing.assert_allclose(piv + _rodrigues(h_disp[31].axis, 76.0) @ (p0_f - piv), p_end_f, atol=1e-6)

        # Multi-axis butterfly rotation (17.5 deg drift like MCL_600LT_19) -> exact endpoint screw axis.
        t_drift = _make_track(1.0, (0.5, 0.5, 0.7), 70.0, pivot_local=loc[:3, 3], drift_deg=17.5)
        h_drift = self._extract(t_drift, sk)
        self.assertIn(31, h_drift)
        self.assertAlmostEqual(float(np.linalg.norm(h_drift[31].axis)), 1.0, places=6)

        # Pure translation teleport (0 deg rotation like VW_94_IDR_18) -> excluded.
        t_tele = _make_track(1.0, (0.0, 1.0, 0.0), 0.0, pivot_local=loc[:3, 3], disp_vec=(0.0, 102.3, 0.0))
        self.assertEqual(self._extract(t_tele, sk), {})

        # Sliding door with tiny rotation (1.1 deg like GMC_Vandura_83 RR) -> excluded (< MIN_SCREW_SWING_DEG).
        t_slide = _make_track(1.0, (0.0, 1.0, 0.0), 1.1, pivot_local=loc[:3, 3], disp_vec=(0.0, 0.0, 1.23))
        self.assertEqual(self._extract(t_slide, sk), {})

        # Animated ancestor bone (like KOE_Agera_11 hinge_doorarmLF) -> composes full world chain W(t).
        sk_koen = _make_skeleton("boneDoorLF", local=loc, parent="hinge_doorarmLF")
        t_arm = _make_track(1.0, (0.0, 1.0, 0.0), 20.0, pivot_local=(0.0, 0.0, 0.0), disp_vec=(-0.25, 0.0, 0.0))
        t_door = _make_track(1.0, (1.0, 0.0, 0.0), 90.0, pivot_local=loc[:3, 3])
        archive = FakeArchive(["scene/car_skeleton.gr2"])
        b = np.diag([1.0, 1.0, -1.0, 1.0])
        track_map = {"hinge_doorarmLF": t_arm, "boneDoorLF": t_door}
        with (
            patch.object(fh4_skeleton, "read_skeleton", return_value=sk_koen),
            patch.object(fh4_doors, "_clip_track_names", return_value=set(track_map)),
            patch.object(fh4, "motion", side_effect=lambda _a, _c, bn: (1.0, track_map[bn], b)),
        ):
            h_koen = fh4_doors.door_hinges(archive, {"boneDoorLF"})
        self.assertIn(31, h_koen)
        self.assertLess(h_koen[31].axis[0], -0.8)  # Forza -X -> DSF +X upward dihedral axis

    def test_curve_error_falls_back_cleanly(self):
        archive = FakeArchive(["scene/car_skeleton.gr2"])
        sk = _make_skeleton("boneDoorLF")
        with (
            patch.object(fh4_skeleton, "read_skeleton", return_value=sk),
            patch.object(fh4_doors, "_clip_track_names", return_value={"boneDoorLF"}),
            patch.object(fh4, "motion", side_effect=ValueError("unsupported packed GR2 curve 10")),
        ):
            self.assertEqual(fh4_doors.door_hinges(archive, {"boneDoorLF"}), {})

    def test_rear_door_hinges_conventional_and_suicide(self):
        # Conventional LR (54) and suicide/rear-hinged LR (54) + RR (55) like AUS_FX4_64.
        archive = FakeArchive(["scene/car_skeleton.gr2"])
        b = np.diag([1.0, 1.0, -1.0, 1.0])
        piv_lr = (-0.83, 0.47, 0.89)
        piv_rr = (0.83, 0.47, 0.89)
        loc_lr, loc_rr = np.eye(4), np.eye(4)
        loc_lr[:3, 3], loc_rr[:3, 3] = piv_lr, piv_rr
        bones = {
            "GrannyRootBone": fh4_skeleton.Bone(None, np.eye(4), np.eye(4), np.eye(4)),
            "root": fh4_skeleton.Bone("GrannyRootBone", np.eye(4), np.eye(4), np.eye(4)),
            "boneDoorLR": fh4_skeleton.Bone("root", np.eye(4), loc_lr, np.linalg.inv(loc_lr)),
            "boneDoorRR": fh4_skeleton.Bone("root", np.eye(4), loc_rr, np.linalg.inv(loc_rr)),
        }
        sk = fh4_skeleton.Skeleton("GrannyRootBone", b, np.eye(4), bones)
        tracks = {
            "boneDoorLR": _make_track(1.0, (0.0, -1.0, 0.0), 65.0, pivot_local=piv_lr),  # suicide -> Forza +y
            "boneDoorRR": _make_track(1.0, (0.0, 1.0, 0.0), 65.0, pivot_local=piv_rr),  # suicide -> Forza -y
        }
        with (
            patch.object(fh4_skeleton, "read_skeleton", return_value=sk),
            patch.object(fh4_doors, "_clip_track_names", side_effect=lambda _a, c: {"boneDoor" + c[4:6]}),
            patch.object(fh4, "motion", side_effect=lambda _a, _c, bn: (1.0, tracks[bn], b)),
        ):
            hinges = fh4_doors.door_hinges(archive, {"boneDoorLR", "boneDoorRR"})
        self.assertEqual(set(hinges), {54, 55})
        np.testing.assert_allclose(hinges[54].pivot, (-0.83, 0.47, -0.89), atol=1e-6)
        np.testing.assert_allclose(hinges[54].axis, (0.0, 1.0, 0.0), atol=1e-3)
        np.testing.assert_allclose(hinges[55].pivot, (0.83, 0.47, -0.89), atol=1e-6)
        np.testing.assert_allclose(hinges[55].axis, (0.0, -1.0, 0.0), atol=1e-3)

    def test_rake_pitch_preserves_exact_door_motion_for_raked_car(self):
        # Start with a tilted door hinge and a door vertex in Forza space; pitch both by +4 deg rake.
        hinge = fh4_doors.DoorHinge((-0.80, 0.50, -0.60), (-0.046, -0.986, 0.164))
        hinge = replace(hinge, axis=tuple((np.asarray(hinge.axis) / np.linalg.norm(hinge.axis)).tolist()))
        door_pt = (-0.82, 0.65, 0.25)
        # Rotate door_pt by 60 deg about the unpitched hinge, then pitch the open point.
        r_open = _rodrigues(hinge.axis, 60.0)
        open_before = np.asarray(hinge.pivot) + r_open @ (np.asarray(door_pt) - np.asarray(hinge.pivot))

        y_pivot, mid_z, theta = 0.30, 0.10, math.radians(4.0)
        sec = carbin.Section(
            "body",
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            lod_vertices=[carbin.Vertex(door_pt, (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0))],
            subsections=[],
        )
        door_hinges = {31: hinge}
        fh4._apply_rake_pitch([sec], [], [], {}, {}, y_pivot, mid_z, theta, door_hinges=door_hinges)

        pitched_pt = np.asarray(sec.lod_vertices[0].position)
        pitched_hinge = door_hinges[31]
        self.assertAlmostEqual(float(np.linalg.norm(pitched_hinge.axis)), 1.0, places=12)
        open_after = np.asarray(pitched_hinge.pivot) + _rodrigues(pitched_hinge.axis, 60.0) @ (
            pitched_pt - np.asarray(pitched_hinge.pivot)
        )
        c, s = math.cos(theta), math.sin(theta)
        expected_open = np.asarray(fh4._pitch_point(tuple(open_before.tolist()), y_pivot, mid_z, c, s))
        np.testing.assert_allclose(open_after, expected_open, atol=1e-12)


class TwoWayAssignmentAndUpvh(unittest.TestCase):
    @staticmethod
    def _quad_sub(name, material, x, z, *, lod=3, origin=None, inward_normal=False):
        y0, y1 = 0.5, 0.9
        if inward_normal:
            verts = [
                carbin.Vertex((x, y0, z), (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)),
                carbin.Vertex((x, y1, z), (0.0, 1.0), (0.0, 1.0), (1.0, 0.0, 0.0)),
                carbin.Vertex((x, y1, z - 0.5), (1.0, 1.0), (1.0, 1.0), (1.0, 0.0, 0.0)),
                carbin.Vertex((x, y0, z - 0.5), (1.0, 0.0), (1.0, 0.0), (1.0, 0.0, 0.0)),
            ]
        else:
            verts = [
                carbin.Vertex((x, y0, z), (0.0, 0.0), (0.0, 0.0), (-1.0, 0.0, 0.0)),
                carbin.Vertex((x, y0, z - 0.5), (1.0, 0.0), (1.0, 0.0), (-1.0, 0.0, 0.0)),
                carbin.Vertex((x, y1, z - 0.5), (1.0, 1.0), (1.0, 1.0), (-1.0, 0.0, 0.0)),
                carbin.Vertex((x, y1, z), (0.0, 1.0), (0.0, 1.0), (-1.0, 0.0, 0.0)),
            ]
        indices = [0, 1, 2, 0, 2, 3]
        args = (material, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, indices)
        sub = fh4_glass.DoorSection(*args, origin) if origin is not None else carbin.SubSection(*args)
        return carbin.Section(
            name, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), lod_vertices=verts, subsections=[sub]
        )

    @staticmethod
    def _draw(kind, part, bone="boneDoorLF"):
        return fh4_glass.DoorDraw(0, f"{part}.modelbin", 0, kind, part, "carpaint_standard", bone, ())

    def test_two_way_body_interior_glass_and_mirror_preservation(self):
        from tests.test_damage import _plan

        chassis = (0, 0)
        door_lf = (10, 11)
        mirror_l = (12, 13)
        # Body: one proved DoorSection (doorlf) and one foreign root sub (sill) at same x/z.
        body = self._quad_sub("body", "body_fh4", -0.8, 0.2, lod=3, origin=self._draw("Doors", "doorlf"))
        foreign_sub = carbin.SubSection("body_fh4", 3, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3])
        body.subsections.append(foreign_sub)
        door_sub = body.subsections[0]

        # Interior: one proved DoorSection (doorcard) and one root interior sub inside geometric in_door_card slab.
        interior = self._quad_sub(
            "interior", "interior", -0.75, 0.2, lod=3, origin=self._draw("Doors", "doorcardlf"), inward_normal=True
        )
        root_card_sub = carbin.SubSection("interior", 3, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3])
        interior.subsections.append(root_card_sub)
        door_card_sub = interior.subsections[0]

        # GlassLF: both window and opaque black_glass trim on boneDoorLF.
        glass_lf = self._quad_sub("glassLF", "window", -0.78, 0.2, lod=3, origin=self._draw("Windows", "glasslf"))
        trim_sub = fh4_glass.DoorSection(
            "black_glass", 3, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3], self._draw("Windows", "glasslf")
        )
        glass_lf.subsections.append(trim_sub)
        pane_sub = glass_lf.subsections[0]

        # MirrorL: even if tagged DoorSection on boneDoorLF, mirrorL stays strictly on role 40.
        mirror = self._quad_sub("mirrorL", "body_fh4", -0.95, 0.3, lod=3, origin=self._draw("Doors", "wingmirrorl"))
        mirror_sub = mirror.subsections[0]

        plan = _plan(
            {chassis: [(0, 0, 0)], door_lf: [(0.8, 0.7, 0.0)], mirror_l: [(0.95, 0.8, -0.3)]},
            {chassis: 38, door_lf: 31, mirror_l: 40},
        )
        plan.panels[door_lf].part = 18
        plan.panels[door_lf].records = [SimpleNamespace(hinge=1, role=31)]
        plan.panels[mirror_l].part = 19
        plan.panels[mirror_l].records = [SimpleNamespace(hinge=2, role=40)]
        plan.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan.car = SimpleNamespace(
            body=[body, interior, glass_lf, mirror],
            scene=SceneInputs([], {}, [], door_panes=frozenset({"glassLF"}), door_bones=frozenset({"boneDoorLF"})),
        )
        # Nearest-surface voting tries to hand EVERYTHING to door_lf when allowed, else chassis.
        plan._nearest_pairs = lambda points, allowed, *_: [door_lf if door_lf in allowed else chassis] * len(points)
        plan._assign, plan._members, plan.report, plan.swinging, plan._host_cache = {}, {}, {}, set(), {}
        labels = plan.assignment(plan.car.body, 3)

        self.assertIn(door_lf, plan.swinging)
        self.assertEqual(labels[id(door_sub), 0], door_lf)
        self.assertEqual(labels[id(foreign_sub), 0], chassis)
        self.assertEqual(labels[id(door_card_sub), 0], door_lf)
        self.assertEqual(labels[id(root_card_sub), 0], chassis)
        self.assertEqual(labels[id(pane_sub), 0], door_lf)
        self.assertEqual(labels[id(trim_sub), 0], door_lf)
        self.assertEqual(labels[id(mirror_sub), 0], mirror_l)

        # Warm cache hit preserves exact assignment and membership.
        plan._assign.clear()
        plan._members.clear()
        plan.swinging.clear()
        self.assertIs(plan.assignment(plan.car.body, 3), labels)
        self.assertIn(door_lf, plan.swinging)

    def test_rear_two_way_assignment_moves_skin_from_chassis_and_evicts_foreign_sill(self):
        """Reproduce #1375 (JAG_IPACE_18): foreign doorSill wins nearest voting for role 54,
        putting role 54 into swinging while the real painted boneDoorLR skin sits on chassis.
        Two-way bone ownership must move the real rear door skin, interior door card, and
        rear glass onto role 54 across fine and coarse LODs, and evict foreign sill/cabin draws."""
        from tests.test_damage import _plan

        chassis = (0, 0)
        door_lr = (21, 24)
        # Body at LOD 1 (finest) and LOD 3 (coarse): real painted doorLR + foreign sill at x=-0.8.
        body = self._quad_sub(
            "body", "body_fh4", -0.85, -0.6, lod=1, origin=self._draw("Doors", "doorlr", "boneDoorLR")
        )
        sill_l1 = carbin.SubSection("body_fh4", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3])
        rear_l3 = fh4_glass.DoorSection(
            "body_fh4", 3, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3], self._draw("Doors", "doorlr", "boneDoorLR")
        )
        sill_l3 = carbin.SubSection("body_fh4", 3, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3])
        body.subsections.extend([sill_l1, rear_l3, sill_l3])
        rear_l1 = body.subsections[0]

        # Interior: proved boneDoorLR door card + foreign root sub inside in_door_card slab.
        interior = self._quad_sub(
            "interior",
            "interior",
            -0.78,
            -0.6,
            lod=1,
            origin=self._draw("Doors", "doorcardlr", "boneDoorLR"),
            inward_normal=True,
        )
        root_int = carbin.SubSection("interior", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3])
        interior.subsections.append(root_int)
        card_lr = interior.subsections[0]

        # Majority glass section on boneDoorLR.
        glass_lr = self._quad_sub(
            "glassLR", "window", -0.82, -0.6, lod=1, origin=self._draw("Windows", "glasslr", "boneDoorLR")
        )

        plan = _plan(
            {chassis: [(0, 0, 0)], door_lr: [(0.85, 0.7, 0.6)]},
            {chassis: 38, door_lr: 54},
        )
        plan.panels[door_lr].part = 24
        plan.panels[door_lr].records = [SimpleNamespace(hinge=2, role=54)]
        plan.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan.car = SimpleNamespace(
            body=[body, interior, glass_lr],
            scene=SceneInputs([], {}, [], door_bones=frozenset({"boneDoorLR"})),
        )
        # Pass-1 nearest voting hands everything to door_lr when allowed (causing door_lr to swing),
        # else chassis once door_lr is excluded in Pass 2.
        plan._nearest_pairs = lambda points, allowed, *_: [door_lr if door_lr in allowed else chassis] * len(points)
        plan._assign, plan._members, plan.report, plan.swinging, plan._host_cache = {}, {}, {}, set(), {}

        l1 = plan.assignment(plan.car.body, 1)
        self.assertIn(door_lr, plan.swinging)
        self.assertEqual(l1[id(rear_l1), 0], door_lr)
        self.assertEqual(l1[id(sill_l1), 0], chassis)
        self.assertEqual(l1[id(card_lr), 0], door_lr)
        self.assertEqual(l1[id(root_int), 0], chassis)
        self.assertEqual(l1[id(glass_lr.subsections[0]), 0], door_lr)

        l3 = plan.assignment(plan.car.body, 3)
        self.assertEqual(l3[id(rear_l3), 0], door_lr)
        self.assertEqual(l3[id(sill_l3), 0], chassis)

        # Held rear door (not in swinging) stays untouched on chassis.
        plan_held = _plan({chassis: [(0, 0, 0)], door_lr: [(0.85, 0.7, 0.6)]}, {chassis: 38, door_lr: 54})
        plan_held.panels[door_lr].part = 24
        plan_held.panels[door_lr].records = [SimpleNamespace(hinge=2, role=54)]
        plan_held.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan_held.car = plan.car
        plan_held._nearest_pairs = lambda points, *_: [chassis] * len(points)
        plan_held._assign, plan_held._members, plan_held.report, plan_held.swinging, plan_held._host_cache = (
            {},
            {},
            {},
            set(),
            None,
        )
        l1_held = plan_held.assignment(plan_held.car.body, 1)
        self.assertNotIn(door_lr, plan_held.swinging)
        self.assertEqual(l1_held[id(rear_l1), 0], chassis)

        # 2-door UPVH (no role 54/55) leaves rear-bone DoorSection on chassis with zero false rear assignment.
        door_lf = (10, 11)
        plan_2d = _plan({chassis: [(0, 0, 0)], door_lf: [(0.85, 0.7, -0.3)]}, {chassis: 38, door_lf: 31})
        plan_2d.panels[door_lf].part = 18
        plan_2d.panels[door_lf].records = [SimpleNamespace(hinge=1, role=31)]
        plan_2d.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan_2d.car = SimpleNamespace(body=[body], scene=SceneInputs([], {}, [], door_bones=frozenset({"boneDoorLR"})))
        plan_2d._nearest_pairs = lambda points, *_: [chassis] * len(points)
        plan_2d._assign, plan_2d._members, plan_2d.report, plan_2d.swinging, plan_2d._host_cache = (
            {},
            {},
            {},
            set(),
            None,
        )
        l1_2d = plan_2d.assignment(plan_2d.car.body, 1)
        self.assertEqual(l1_2d[id(rear_l1), 0], chassis)

    def test_held_door_and_non_fh4_stay_untouched(self):
        from tests.test_damage import _plan

        chassis = (0, 0)
        door_lf = (10, 11)
        body = self._quad_sub("body", "body_fh4", -0.8, 0.2, lod=3, origin=self._draw("Doors", "doorlf"))
        plan = _plan({chassis: [(0, 0, 0)], door_lf: [(0.8, 0.7, 0.0)]}, {chassis: 38, door_lf: 31})
        plan.panels[door_lf].part = 18
        plan.panels[door_lf].records = [SimpleNamespace(hinge=1, role=31)]
        plan.place = SimpleNamespace(dy=0.0, dz=0.0)
        # Nearest votes all chassis -> door_lf is held (like PEE_P50_62).
        plan.car = SimpleNamespace(body=[body], scene=SceneInputs([], {}, [], door_bones=frozenset({"boneDoorLF"})))
        plan._nearest_pairs = lambda points, *_: [chassis] * len(points)
        plan._assign, plan._members, plan.report, plan.swinging, plan._host_cache = {}, {}, {}, set(), None
        labels = plan.assignment(plan.car.body, 3)
        self.assertNotIn(door_lf, plan.swinging)
        self.assertEqual(labels[id(body.subsections[0]), 0], chassis)

        # Non-FH4 car (scene=None) keeps legacy nearest voting even if door_lf swings.
        plain_body = self._quad_sub("body", "body_fh4", -0.8, 0.2, lod=3)
        plan2 = _plan({chassis: [(0, 0, 0)], door_lf: [(0.8, 0.7, 0.0)]}, {chassis: 38, door_lf: 31})
        plan2.panels[door_lf].part = 18
        plan2.panels[door_lf].records = [SimpleNamespace(hinge=1, role=31)]
        plan2.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan2.car = SimpleNamespace(body=[plain_body], scene=None)
        plan2._nearest_pairs = lambda points, *_: [door_lf] * len(points)
        plan2._assign, plan2._members, plan2.report, plan2.swinging, plan2._host_cache = {}, {}, {}, set(), None
        labels2 = plan2.assignment(plan2.car.body, 3)
        self.assertIn(door_lf, plan2.swinging)
        self.assertEqual(labels2[id(plain_body.subsections[0]), 0], door_lf)

    def test_patch_upvh_writes_fh4_pivot_and_3d_axis_and_falls_back_when_absent_or_held(self):
        from tests.test_damage import _plan

        # Build a minimal valid UPVH with 2 records (root + LF door with 1 hinge).
        rec_root = bytearray(upvh.RECORD_SIZE)
        struct.pack_into("<I", rec_root, 0, 1)  # type 1
        rec_root[0x1D] = 38  # chassis
        struct.pack_into("<h", rec_root, 0x22, -1)  # hinge
        struct.pack_into("<h", rec_root, 0x24, -1)  # body
        struct.pack_into("<h", rec_root, 0x26, -1)  # collision
        struct.pack_into("<H", rec_root, 0x2A, 2)  # subtree=2

        rec_door = bytearray(upvh.RECORD_SIZE)
        struct.pack_into("<I", rec_door, 0, 1)
        rec_door[0x1D] = 31  # front door LF
        rec_door[0x1E] = 10  # slot
        rec_door[0x1F] = 11  # model
        struct.pack_into("<h", rec_door, 0x22, 0)  # hinge 0
        struct.pack_into("<h", rec_door, 0x24, -1)
        struct.pack_into("<h", rec_door, 0x26, -1)
        struct.pack_into("<H", rec_door, 0x2A, 1)

        hinge_buf = bytearray(0x30)
        struct.pack_into("<4f", hinge_buf, 0x00, 0.8, 0.5, 0.5, 1.0)
        struct.pack_into("<4f", hinge_buf, 0x10, 0.0, -1.0, 0.0, 0.0)
        struct.pack_into("<2f", hinge_buf, 0x20, 0.0, 0.0)

        header = bytearray(upvh.HEADER_SIZE)
        struct.pack_into("<I", header, 0x18, 2)  # n_records
        struct.pack_into("<I", header, 0x38, 1)  # n_hinges
        hinges_off = upvh.HEADER_SIZE + 2 * upvh.RECORD_SIZE
        # Populate UPVH table offsets matching upvh.parse.
        raw = bytes(header) + bytes(rec_root) + bytes(rec_door) + bytes(hinge_buf)

        fake_rec = SimpleNamespace(
            index=1, type=1, role=31, slot=10, model=11, hinge=0, body=-1, collision=-1, raw=bytes(rec_door)
        )
        fake_h = SimpleNamespace(
            records=[
                SimpleNamespace(index=0, type=1, role=38, hinge=-1, body=-1, collision=-1, raw=bytes(rec_root)),
                fake_rec,
            ],
            offsets={"hinges": hinges_off},
            pdl_offset=len(raw),
        )
        door_lf = (10, 11)
        plan = _plan({(0, 0): [(0, 0, 0)], door_lf: [(0.7, 0.4, 0.1), (0.9, 0.9, 0.8)]}, {(0, 0): 38, door_lf: 31})
        plan.panels[door_lf].records = [fake_rec]
        plan.boxes = {door_lf: [(0.7, 0.4, 0.1), (0.9, 0.9, 0.8)]}
        plan.place = SimpleNamespace(point=lambda p: (-p[0], p[1] + 0.1, -p[2] + 0.2), dy=0.1, dz=0.2)
        plan.swinging = {door_lf}
        plan.report = {}
        # Butterfly hinge > 350 mm from old host hinge (proving MAX_HINGE_MOVE is bypassed for derived hinges).
        raw_ax = np.array([-0.528, -0.382, -0.758], dtype=float)
        unit_ax = tuple(float(v) for v in raw_ax / np.linalg.norm(raw_ax))
        hinge = fh4_doors.DoorHinge((-0.85, 0.60, -1.10), unit_ax)
        plan.car = SimpleNamespace(scene=SceneInputs([], {}, [], door_hinges={31: hinge}))
        with (
            patch.object(upvh, "parse", return_value=fake_h),
            patch.object(plan, "_remount_mirrors", side_effect=lambda d: (d, {})),
            patch.object(plan, "_unbind_fixed_spoiler"),
            patch.object(plan, "_patch_markers", side_effect=lambda d, _r: d),
        ):
            patched, rep = plan.patch_upvh(raw)

        piv = struct.unpack_from("<4f", patched, hinges_off)
        ax = struct.unpack_from("<4f", patched, hinges_off + 0x10)
        lim = struct.unpack_from("<2f", patched, hinges_off + 0x20)
        np.testing.assert_allclose(piv, (0.85, 0.70, 1.30, 1.0), atol=1e-5)
        np.testing.assert_allclose(ax, (-unit_ax[0], unit_ax[1], -unit_ax[2], 0.0), atol=1e-5)
        self.assertEqual(lim, (0.0, 0.0))
        self.assertEqual(rep["record 1"]["hinge_source"], "fh4")

        # When door is held (not in swinging), source hinge is NOT applied and stock axis stays intact.
        plan.swinging = set()
        with (
            patch.object(upvh, "parse", return_value=fake_h),
            patch.object(plan, "_remount_mirrors", side_effect=lambda d: (d, {})),
            patch.object(plan, "_unbind_fixed_spoiler"),
            patch.object(plan, "_patch_markers", side_effect=lambda d, _r: d),
        ):
            patched_held, rep_held = plan.patch_upvh(raw)
        np.testing.assert_allclose(struct.unpack_from("<4f", patched_held, hinges_off + 0x10), (0.0, -1.0, 0.0, 0.0))
        self.assertNotIn("hinge_source", rep_held["record 1"])


class RearSideDoorGating(unittest.TestCase):
    """Gate rear bones/hinges/donors to side doors ahead of the rear axle (#1394)."""

    @staticmethod
    def _upvh_with_hinges(hinge_pivots, wheel_zs=(1.2, 1.2, -1.2, -1.2)):
        """Build a minimal UPVH byte buffer + mock parse result with wheel hubs and hinge pivots."""
        hinge_buf = bytearray()
        for px, py, pz in hinge_pivots:
            entry = bytearray(0x30)
            struct.pack_into("<4f", entry, 0x00, px, py, pz, 1.0)
            struct.pack_into("<4f", entry, 0x10, 0.0, -1.0, 0.0, 0.0)
            hinge_buf.extend(entry)
        raw = bytes(hinge_buf)
        wheels = [(0.8, 0.0, z, 1.0) for z in wheel_zs]
        fake_h = SimpleNamespace(
            offsets={"hinges": 0},
            counts={"hinges": len(hinge_pivots)},
            vec4s=lambda name: wheels if name == "wheels" else [],
        )
        return raw, fake_h

    def test_door_bindings_rejects_behind_axle_tailgate_and_canopy_keeps_side_doors(self):
        track = Mock()
        track.orientation.sample.side_effect = lambda t: np.array([0, 1, 0, 0]) if t else np.array([0, 0, 0, 1])

        def part_at(name, bone, piv_x, piv_z_forza):
            # Modelbin row-vector transform stores (piv_x, piv_y, -piv_z_forza).
            xf = np.eye(4)
            xf[3, 0], xf[3, 1], xf[3, 2] = piv_x, 0.58, -piv_z_forza
            return _part("Doors", name, "carpaint_standard", bone=bone, transform=xf)

        # MIN_Traveller_65 pattern: front side doors ahead of axle + rear split cargo leaves behind axle (1.562 > 1.067).
        lf = part_at("doorlf", "boneDoorLF", -0.678, -0.690)
        rf = part_at("doorrf", "boneDoorRF", 0.678, -0.690)
        lr_tail = part_at("doorlr", "boneDoorLR", -0.512, 1.562)
        rr_tail = part_at("doorrr", "boneDoorRR", 0.512, 1.562)
        with (
            patch.object(fh4, "motion", return_value=(1.0, track, None)),
            patch.object(fh4_doors, "_rear_axle_z", return_value=1.067),
        ):
            bindings = fh4_doors.door_bindings(
                [lf, rf, lr_tail, rr_tail], set(), FakeArchive(["MIN_Traveller_65.carbin"])
            )
        self.assertEqual(set(bindings), {"boneDoorLF", "boneDoorRF"})

        # Side rear doors ahead of rear axle (JAG_IPACE_18 / VW_Type2_63 / AUD_RS7_13 pattern) stay bound.
        lr_side = part_at("doorlr", "boneDoorLR", -0.878, 0.212)
        rr_side = part_at("doorrr", "boneDoorRR", 0.817, 0.444)
        with (
            patch.object(fh4, "motion", return_value=(1.0, track, None)),
            patch.object(fh4_doors, "_rear_axle_z", return_value=1.201),
        ):
            bindings_side = fh4_doors.door_bindings([lr_side, rr_side], set(), FakeArchive(["car.carbin"]))
        self.assertEqual(set(bindings_side), {"boneDoorLR", "boneDoorRR"})

        # HOT_2JetZ_18 pattern: centred canopy ahead of axle whose mesh vertices straddle x = 0 -> rejected.
        canopy = part_at("doorlr", "boneDoorLR", -0.050, 0.413)
        canopy[1].vertex_layouts = []
        canopy[1].index_buffer = object()
        canopy[1].transform = np.eye(4)
        canopy_xyz = np.array([[-0.25, 0.9, 0.0], [0.25, 0.9, 0.0], [0.0, 1.0, 0.4]], dtype=float)
        with (
            patch.object(fh4, "motion", return_value=(1.0, track, None)),
            patch.object(fh4_doors, "_rear_axle_z", return_value=1.435),
            patch(
                "dsfforza.convert.fh4.mesh._decode_buffers",
                return_value=((canopy_xyz, np.zeros_like(canopy_xyz), 0, np.array([0, 1, 2])), [], None),
            ),
        ):
            self.assertEqual(fh4_doors.door_bindings([canopy], set(), FakeArchive(["HOT_2JetZ_18.carbin"])), {})

        # Wrong-side and x = 0 pivots are rejected even when rear_axle is None (no carbin).
        lr_wrong = part_at("doorlr", "boneDoorLR", 0.8, 0.2)
        lr_zero = part_at("doorlr", "boneDoorLR", 0.0, 0.2)
        rr_wrong = part_at("doorrr", "boneDoorRR", -0.8, 0.2)
        rr_zero = part_at("doorrr", "boneDoorRR", 0.0, 0.2)
        with patch.object(fh4, "motion", return_value=(1.0, track, None)):
            self.assertEqual(fh4_doors.door_bindings([lr_wrong, rr_wrong], set(), object()), {})
            self.assertEqual(fh4_doors.door_bindings([lr_zero, rr_zero], set(), object()), {})

    def test_rear_axle_z_handles_missing_part_wheels(self):
        archive = FakeArchive(["car.carbin"])
        fake_scene = SimpleNamespace(part_wheels=None)
        with (
            patch.object(fh4_doors, "_carscene_reader", return_value={}),
            patch.object(fh4, "scene_file", return_value=fake_scene),
        ):
            self.assertIsNone(fh4_doors._rear_axle_z(archive))

    def test_door_hinges_rejects_behind_rear_axle_and_wrong_side_pivots(self):
        archive = FakeArchive(["scene/car_skeleton.gr2", "MIN_Traveller_65.carbin"])
        b = np.diag([1.0, 1.0, -1.0, 1.0])
        # Traveller art-space pivots (Forza z = -art_z = +1.562 > rear_axle 1.067).
        piv_lr = (-0.512, 0.582, -1.562)
        piv_rr = (0.512, 0.582, -1.562)
        loc_lr, loc_rr = np.eye(4), np.eye(4)
        loc_lr[:3, 3], loc_rr[:3, 3] = piv_lr, piv_rr
        bones = {
            "GrannyRootBone": fh4_skeleton.Bone(None, np.eye(4), np.eye(4), np.eye(4)),
            "root": fh4_skeleton.Bone("GrannyRootBone", np.eye(4), np.eye(4), np.eye(4)),
            "boneDoorLR": fh4_skeleton.Bone("root", np.eye(4), loc_lr, np.linalg.inv(loc_lr)),
            "boneDoorRR": fh4_skeleton.Bone("root", np.eye(4), loc_rr, np.linalg.inv(loc_rr)),
        }
        sk = fh4_skeleton.Skeleton("GrannyRootBone", b, np.eye(4), bones)
        tracks = {
            "boneDoorLR": _make_track(1.0, (0.0, 1.0, 0.0), 90.0, pivot_local=piv_lr),
            "boneDoorRR": _make_track(1.0, (0.0, -1.0, 0.0), 90.0, pivot_local=piv_rr),
        }
        with (
            patch.object(fh4_skeleton, "read_skeleton", return_value=sk),
            patch.object(fh4_doors, "_clip_track_names", side_effect=lambda _a, c: {"boneDoor" + c[4:6]}),
            patch.object(fh4, "motion", side_effect=lambda _a, _c, bn: (1.0, tracks[bn], b)),
            patch.object(fh4_doors, "_rear_axle_z", return_value=1.067),
        ):
            self.assertEqual(fh4_doors.door_hinges(archive, {"boneDoorLR", "boneDoorRR"}), {})

        # Wrong-side and x = 0 pivots ahead of the rear axle (and even with rear_axle=None) -> rejected.
        for bone, piv in (
            ("boneDoorLR", (0.817, 0.5, -0.3)),
            ("boneDoorLR", (0.0, 0.5, -0.3)),
            ("boneDoorRR", (-0.817, 0.5, -0.3)),
            ("boneDoorRR", (0.0, 0.5, -0.3)),
        ):
            loc_bad = np.eye(4)
            loc_bad[:3, 3] = piv
            sk_bad = _make_skeleton(bone, local=loc_bad)
            tr_bad = _make_track(1.0, (0.0, 1.0, 0.0), 60.0, pivot_local=piv)
            with (
                patch.object(fh4_skeleton, "read_skeleton", return_value=sk_bad),
                patch.object(fh4_doors, "_clip_track_names", return_value={bone}),
                patch.object(fh4, "motion", return_value=(1.0, tr_bad, b)),
                patch.object(fh4_doors, "_rear_axle_z", return_value=None),
            ):
                self.assertEqual(fh4_doors.door_hinges(archive, {bone}), {})

        # Same archive with VW_Type2_63 right-side cargo door ahead of rear axle (Forza z = +0.444 < 1.201) -> accepted.
        piv_vw = (0.817, 0.757, -0.444)
        loc_vw = np.eye(4)
        loc_vw[:3, 3] = piv_vw
        sk_vw = _make_skeleton("boneDoorRR", local=loc_vw)
        tr_vw = _make_track(1.0, (0.0, 1.0, 0.0), 90.0, pivot_local=piv_vw)
        with (
            patch.object(fh4_skeleton, "read_skeleton", return_value=sk_vw),
            patch.object(fh4_doors, "_clip_track_names", return_value={"boneDoorRR"}),
            patch.object(fh4, "motion", return_value=(1.0, tr_vw, b)),
            patch.object(fh4_doors, "_rear_axle_z", return_value=1.201),
        ):
            hinges = fh4_doors.door_hinges(archive, {"boneDoorRR"})
        self.assertEqual(set(hinges), {55})
        np.testing.assert_allclose(hinges[55].pivot, (0.817, 0.757, 0.444), atol=1e-6)

    def test_swinging_doors_checks_donor_side_donor_rear_axle_and_side_sign(self):
        # Donor 259 (VW_Camper_1965) puts both role 54 and role 55 on the -x (right) side:
        # role 54 must reject boneDoorLR (+x left), while role 55 accepts boneDoorRR (-x right).
        raw_259, h_259 = self._upvh_with_hinges([(-0.836, 0.554, 0.768), (-0.836, 0.554, -0.451)])
        p54 = SimpleNamespace(pair=(17, 23), part=23, record=SimpleNamespace(hinge=0))
        p55 = SimpleNamespace(pair=(14, 19), part=19, record=SimpleNamespace(hinge=1))
        dmg_259 = SimpleNamespace(
            upvh=raw_259,
            panels_with=lambda roles: [p54] if 54 in roles else [p55] if 55 in roles else [],
            swinging={(17, 23), (14, 19)},
        )
        with patch.object(upvh, "parse", return_value=h_259):
            res_259 = fh4_doors.swinging_doors(dmg_259, {"boneDoorLR", "boneDoorRR"})
        self.assertEqual(res_259, {"boneDoorRR": (14, 19)})

        # Donor 198 (GMC_Savana_2005) puts rear barn doors behind the rear axle (z = -2.696 < -1.64):
        # neither role 54 nor role 55 accepts side rear bones.
        raw_198, h_198 = self._upvh_with_hinges(
            [(0.782, -0.018, -2.696), (-0.782, -0.018, -2.696)], wheel_zs=(1.79, 1.79, -1.64, -1.64)
        )
        dmg_198 = SimpleNamespace(
            upvh=raw_198,
            panels_with=lambda roles: [p54] if 54 in roles else [p55] if 55 in roles else [],
            swinging={(17, 23), (14, 19)},
        )
        with patch.object(upvh, "parse", return_value=h_198):
            self.assertEqual(fh4_doors.swinging_doors(dmg_198, {"boneDoorLR", "boneDoorRR"}), {})

        # Donor 266 (standard side doors ahead of rear axle) rejects rear DoorSection geometry
        # that touches/crosses x = 0 OR sits strictly on the wrong side (+x for boneDoorLR).
        raw_266, h_266 = self._upvh_with_hinges(
            [(0.922, -0.052, -0.108), (-0.922, -0.052, -0.108)], wheel_zs=(1.58, 1.58, -1.35, -1.35)
        )
        for xs_bad in ((-0.54, 0.01, 0.01), (0.65, 0.85, 0.85)):
            bad_verts = [
                carbin.Vertex((xs_bad[0], 0.2, 0.5), (0, 0), (0, 0), (0, 0, 1)),
                carbin.Vertex((xs_bad[1], 0.2, 0.5), (1, 0), (1, 0), (0, 0, 1)),
                carbin.Vertex((xs_bad[2], 0.9, 0.5), (1, 1), (1, 1), (0, 0, 1)),
            ]
            bad_sub = fh4_glass.DoorSection(
                "body_fh4",
                1,
                4,
                (0, 1, 0, 1) * 2,
                [0, 1, 2],
                fh4_glass.DoorDraw(0, "door.modelbin", 0, "Doors", "doorlr", "carpaint_standard", "boneDoorLR", ()),
            )
            bad_sec = carbin.Section(
                "body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=bad_verts, subsections=[bad_sub]
            )
            dmg_266 = SimpleNamespace(
                upvh=raw_266,
                car=SimpleNamespace(body=[bad_sec]),
                panels_with=lambda roles: [p54] if 54 in roles else [p55] if 55 in roles else [],
                swinging={(17, 23), (14, 19)},
            )
            with patch.object(upvh, "parse", return_value=h_266):
                res_266 = fh4_doors.swinging_doors(dmg_266, {"boneDoorLR", "boneDoorRR"})
            self.assertEqual(res_266, {"boneDoorRR": (14, 19)})

    def test_patch_upvh_gates_fh4_rear_hinges_on_wrong_side_and_behind_axle_donors(self):
        """Reproduce AUS_FX4_64 on donor 259 (wrong-side role 54) and donor 198 (behind-axle 54/55):
        _patch_hinge must not teleport donor hinges using rejected FH4 rear door_hinges."""
        from tests.test_damage import _plan

        def run_patch(piv_54, piv_55, wheel_zs, host_box_54, host_box_55, forza_box_54, forza_box_55):
            raw, base_h = self._upvh_with_hinges([piv_54, piv_55], wheel_zs=wheel_zs)
            rec_54 = SimpleNamespace(
                index=1, type=1, role=54, slot=17, model=23, hinge=0, body=-1, collision=-1, raw=bytes(upvh.RECORD_SIZE)
            )
            rec_55 = SimpleNamespace(
                index=2, type=1, role=55, slot=14, model=19, hinge=1, body=-1, collision=-1, raw=bytes(upvh.RECORD_SIZE)
            )
            fake_h = SimpleNamespace(
                records=[
                    SimpleNamespace(
                        index=0,
                        type=1,
                        role=38,
                        hinge=-1,
                        body=-1,
                        collision=-1,
                        raw=bytes(upvh.RECORD_SIZE),
                    ),
                    rec_54,
                    rec_55,
                ],
                offsets=base_h.offsets,
                counts=base_h.counts,
                vec4s=base_h.vec4s,
                pdl_offset=len(raw),
            )
            p54, p55 = (17, 23), (14, 19)
            plan = _plan({(0, 0): [(0, 0, 0)], p54: host_box_54, p55: host_box_55}, {(0, 0): 38, p54: 54, p55: 55})
            plan.upvh = raw
            plan.panels[p54].records = [rec_54]
            plan.panels[p55].records = [rec_55]
            plan.boxes = {p54: forza_box_54, p55: forza_box_55}
            plan.place = SimpleNamespace(point=lambda p: (-p[0], p[1], -p[2]), dy=0.0, dz=0.0)
            plan.swinging = {p54, p55}
            plan.report = {}
            plan.car = SimpleNamespace(
                body=[],
                scene=SceneInputs(
                    [],
                    {},
                    [],
                    door_bones=frozenset({"boneDoorLR", "boneDoorRR"}),
                    door_hinges={
                        54: fh4_doors.DoorHinge((-0.828, 0.433, 0.891), (0.0, 1.0, 0.0)),
                        55: fh4_doors.DoorHinge((0.828, 0.433, 0.891), (0.0, -1.0, 0.0)),
                    },
                ),
            )
            with (
                patch.object(upvh, "parse", return_value=fake_h),
                patch.object(plan, "_remount_mirrors", side_effect=lambda d: (d, {})),
                patch.object(plan, "_unbind_fixed_spoiler"),
                patch.object(plan, "_patch_markers", side_effect=lambda d, _r: d),
            ):
                return plan.patch_upvh(raw)

        # Donor 259 (VW_Camper_1965): role 54 sits on the right side (-x); role 55 sits on the right side (-x).
        # Role 54 must NOT receive FH4's +x left-rear hinge; role 55 DOES receive FH4's -x right-rear hinge.
        patched_259, rep_259 = run_patch(
            (-0.836, 0.554, 0.768),
            (-0.836, 0.554, -0.451),
            (1.20, 1.20, -1.20, -1.20),
            [(-0.86, 0.14, 0.17), (-0.67, 1.37, 0.79)],
            [(-0.86, 0.14, -0.48), (-0.67, 1.37, 0.16)],
            [(-0.75, 0.20, 0.15), (-0.60, 1.10, 0.70)],
            [(-0.85, 0.14, -0.45), (-0.68, 1.37, 0.18)],
        )
        self.assertNotIn("hinge_source", rep_259["record 1"])
        piv_54_out = struct.unpack_from("<3f", patched_259, 0)
        self.assertLess(piv_54_out[0], 0.0)  # stays on the right side matching its host box
        self.assertEqual(rep_259["record 2"]["hinge_source"], "fh4")
        np.testing.assert_allclose(struct.unpack_from("<3f", patched_259, 0x30), (-0.828, 0.433, -0.891), atol=1e-5)

        # Donor 198 (GMC_Savana_2005): both roles 54 and 55 sit behind the rear axle (-2.696 < -1.64).
        # Neither role may receive FH4's side-door hinges.
        patched_198, rep_198 = run_patch(
            (0.782, -0.018, -2.696),
            (-0.782, -0.018, -2.696),
            (1.79, 1.79, -1.64, -1.64),
            [(0.05, -0.1, -2.70), (0.78, 1.2, -2.50)],
            [(-0.78, -0.1, -2.70), (-0.05, 1.2, -2.50)],
            [(0.05, -0.1, -2.60), (0.75, 1.2, -2.40)],
            [(-0.75, -0.1, -2.60), (-0.05, 1.2, -2.40)],
        )
        self.assertNotIn("hinge_source", rep_198["record 1"])
        self.assertNotIn("hinge_source", rep_198["record 2"])
        np.testing.assert_allclose(struct.unpack_from("<3f", patched_198, 0)[2], -2.60, atol=0.15)
        np.testing.assert_allclose(struct.unpack_from("<3f", patched_198, 0x30)[2], -2.60, atol=0.15)

    def test_coarse_lod_bilateral_companion_keeps_rear_door_active_while_finest_lod_rejects(self):
        """Reproduce ALF_Giulia_16 / BMW_M5_09 / dod_chargersrthellcat_15 (#937):
        coarse LOD >= 2 bilateral meshes on boneDoorLR must not reject a rear door whose
        finest LOD (LOD 1 / LODS0) stays strictly on its side, while finest-LOD x=0 crossings
        still fail closed."""
        raw_266, h_266 = self._upvh_with_hinges(
            [(0.922, -0.052, -0.108), (-0.922, -0.052, -0.108)], wheel_zs=(1.58, 1.58, -1.35, -1.35)
        )
        p54 = SimpleNamespace(pair=(21, 24), part=24, record=SimpleNamespace(hinge=0, role=54))
        p55 = SimpleNamespace(pair=(19, 22), part=22, record=SimpleNamespace(hinge=1, role=55))
        verts = [
            carbin.Vertex((-0.85, 0.5, 0.4), (0, 0), (0, 0), (-1, 0, 0)),
            carbin.Vertex((-0.70, 0.5, 0.9), (1, 0), (1, 0), (-1, 0, 0)),
            carbin.Vertex((-0.70, 1.0, 0.9), (1, 1), (1, 1), (-1, 0, 0)),
            carbin.Vertex((0.75, 0.9, 1.0), (0, 0), (0, 0), (1, 0, 0)),
            carbin.Vertex((0.65, 1.0, 1.2), (1, 0), (1, 0), (1, 0, 0)),
            carbin.Vertex((0.72, 1.1, 1.2), (1, 1), (1, 1), (1, 0, 0)),
        ]
        # LOD 1 hero door stays strictly on -x; LOD 4 merged quarter glass spans -x and +x.
        lod1_lr = fh4_glass.DoorSection(
            "body_fh4",
            1,
            4,
            (0, 1, 0, 1) * 2,
            [0, 1, 2],
            fh4_glass.DoorDraw(0, "doorlr_a.modelbin", 0, "Doors", "doorlr", "carpaint_standard", "boneDoorLR", ()),
        )
        lod4_bilateral = fh4_glass.DoorSection(
            "window",
            4,
            4,
            (0, 1, 0, 1) * 2,
            [0, 1, 2, 3, 4, 5],
            fh4_glass.DoorDraw(0, "glasslr_a.modelbin", 8, "Windows", "glasslrsmall", "car_window", "boneDoorLR", ()),
        )
        body_sec = carbin.Section(
            "body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[lod1_lr, lod4_bilateral]
        )
        cockpit_lr = SimpleNamespace(
            name="glassLR",
            subsections=[
                fh4_glass.DoorSection(
                    "window",
                    0,
                    4,
                    (0, 1, 0, 1) * 2,
                    [0, 1, 2],
                    fh4_glass.DoorDraw(
                        0,
                        "glasslrint_a.modelbin",
                        0,
                        "InteriorWindows",
                        "glasslrint",
                        "car_window_interior",
                        "boneDoorLR",
                        (),
                    ),
                )
            ],
        )
        hinge_54 = fh4_doors.DoorHinge((-0.87, 0.47, 0.34), (0.0, -1.0, 0.0))
        car = SimpleNamespace(
            body=[body_sec],
            scene=SceneInputs(
                [cockpit_lr],
                {},
                [],
                door_bones=frozenset({"boneDoorLR", "boneDoorRR"}),
                door_hinges={54: hinge_54},
            ),
        )
        dmg = SimpleNamespace(
            upvh=raw_266,
            car=car,
            panels_with=lambda roles: [p54] if 54 in roles else [p55] if 55 in roles else [],
            swinging={(21, 24), (19, 22)},
        )
        with patch.object(upvh, "parse", return_value=h_266):
            self.assertEqual(
                fh4_doors.swinging_doors(dmg, car.scene.door_bones), {"boneDoorLR": (21, 24), "boneDoorRR": (19, 22)}
            )
            self.assertEqual(fh4_doors.active_door_hinge(dmg, p54.record, (21, 24)), hinge_54)
            skin = {}
            fh4_doors.cabin_door_glass(dmg, car, skin)
            self.assertEqual(skin, {"glassLR": bytes((21, 24, 0, 1))})

        # Without the LOD 1 hero mesh, LOD 4 is the finest present LOD and must still reject.
        body_sec.subsections = [lod4_bilateral]
        with patch.object(upvh, "parse", return_value=h_266):
            self.assertEqual(fh4_doors.swinging_doors(dmg, car.scene.door_bones), {"boneDoorRR": (19, 22)})
            self.assertIsNone(fh4_doors.active_door_hinge(dmg, p54.record, (21, 24)))
            skin_bad = {}
            fh4_doors.cabin_door_glass(dmg, car, skin_bad)
            self.assertEqual(skin_bad, {})

    def test_active_door_hinge_prefers_unpatched_donor_upvh_and_requires_unique_panel(self):
        # Unpatched donor 198 has rear hinge at z=-2.696 behind donor rear axle z=-1.64.
        # After patch_hubs rewrites wheel Zs in `raw` to -3.0, _donor_upvh_rear_info must
        # still consult unpatched `damage.upvh` (and fall back to `raw` when absent).
        donor_raw, donor_h = self._upvh_with_hinges([(0.782, -0.018, -2.696)], wheel_zs=(1.79, 1.79, -1.64, -1.64))
        patched_raw, patched_h = self._upvh_with_hinges([(0.782, -0.018, -2.696)], wheel_zs=(1.79, 1.79, -3.00, -3.00))
        rec_54 = SimpleNamespace(role=54, hinge=0)
        p54 = SimpleNamespace(pair=(21, 24), part=24, record=rec_54)
        hinge_54 = fh4_doors.DoorHinge((-0.83, 0.45, 0.30), (0.0, -1.0, 0.0))
        hinge_31 = fh4_doors.DoorHinge((-0.83, 0.45, -0.70), (0.0, -1.0, 0.0))
        car = SimpleNamespace(
            body=[],
            scene=SceneInputs(
                [],
                {},
                [],
                door_bones=frozenset({"boneDoorLF", "boneDoorLR"}),
                door_hinges={31: hinge_31, 54: hinge_54},
            ),
        )
        dmg = SimpleNamespace(
            upvh=donor_raw,
            car=car,
            panels_with=lambda roles: [p54] if 54 in roles else [],
            swinging={(21, 24)},
        )
        with patch.object(upvh, "parse", side_effect=lambda b: donor_h if b is donor_raw else patched_h):
            # Uses unpatched donor_raw (rear_axle=-1.64 -> -2.696 <= -1.64 -> rejected).
            self.assertIsNone(fh4_doors.active_door_hinge(dmg, rec_54, (21, 24), raw=patched_raw, hierarchy=patched_h))
            # Falls back to raw + hierarchy when damage.upvh is None or empty b"" (-2.696 > -3.00 -> accepted).
            for empty_upvh in (None, b""):
                dmg.upvh = empty_upvh
                self.assertEqual(
                    fh4_doors.active_door_hinge(dmg, rec_54, (21, 24), raw=patched_raw, hierarchy=patched_h), hinge_54
                )

        # Duplicate role records (e.g. bus host 167) or pair mismatch must return None,
        # matching swinging_doors()'s len(panels) == 1 check for both front and rear roles.
        good_raw, good_h = self._upvh_with_hinges([(0.92, -0.05, -0.10)], wheel_zs=(1.58, 1.58, -1.35, -1.35))
        rec_31 = SimpleNamespace(role=31, hinge=0)
        p31_a = SimpleNamespace(pair=(10, 11), part=11, record=rec_31)
        p31_b = SimpleNamespace(pair=(12, 13), part=13, record=rec_31)
        p54_b = SimpleNamespace(pair=(23, 26), part=26, record=rec_54)
        dmg_dup = SimpleNamespace(
            upvh=good_raw,
            car=car,
            panels_with=lambda roles: [p31_a, p31_b] if 31 in roles else [p54, p54_b] if 54 in roles else [],
            swinging={(10, 11), (12, 13), (21, 24), (23, 26)},
        )
        with patch.object(upvh, "parse", return_value=good_h):
            self.assertIsNone(fh4_doors.active_door_hinge(dmg_dup, rec_31, (10, 11)))
            self.assertIsNone(fh4_doors.active_door_hinge(dmg_dup, rec_54, (21, 24)))
            # Single panel for role 31, but queried with a different pair -> rejected.
            dmg_dup.panels_with = lambda roles: [p31_a] if 31 in roles else []
            self.assertIsNone(fh4_doors.active_door_hinge(dmg_dup, rec_31, (12, 13)))
            self.assertEqual(fh4_doors.active_door_hinge(dmg_dup, rec_31, (10, 11)), hinge_31)

    @staticmethod
    def _bilateral_rear_fixture():
        # Vertices in Forza space: 0..2 on left (-x, DSF +x), 3..5 on right (+x, DSF -x).
        # Area 0.5 * 0.8 * 0.6 = 0.24 m^2 >= PART_MIN_AREA (0.15 m^2) so doors swing.
        verts = [
            carbin.Vertex((-0.90, 0.40, 0.40), (0, 0), (0, 0), (-1, 0, 0)),
            carbin.Vertex((-0.85, 0.40, 1.20), (1, 0), (1, 0), (-1, 0, 0)),
            carbin.Vertex((-0.85, 1.00, 1.20), (1, 1), (1, 1), (-1, 0, 0)),
            carbin.Vertex((0.90, 0.40, 0.40), (0, 0), (0, 0), (1, 0, 0)),
            carbin.Vertex((0.85, 0.40, 1.20), (1, 0), (1, 0), (1, 0, 0)),
            carbin.Vertex((0.85, 1.00, 1.20), (1, 1), (1, 1), (1, 0, 0)),
        ]
        l1_lr = fh4_glass.DoorSection(
            "body_fh4",
            1,
            4,
            (0, 1, 0, 1) * 2,
            [0, 1, 2],
            fh4_glass.DoorDraw(0, "doorlr_a.modelbin", 0, "Doors", "doorlr", "carpaint_standard", "boneDoorLR", ()),
        )
        l1_rr = fh4_glass.DoorSection(
            "body_fh4",
            1,
            4,
            (0, 1, 0, 1) * 2,
            [3, 4, 5],
            fh4_glass.DoorDraw(0, "doorrr_a.modelbin", 1, "Doors", "doorrr", "carpaint_standard", "boneDoorRR", ()),
        )
        l3_bilat = fh4_glass.DoorSection(
            "body_fh4",
            3,
            4,
            (0, 1, 0, 1) * 2,
            [0, 1, 2, 3, 4, 5],
            fh4_glass.DoorDraw(
                0, "doorhandlelr_a.modelbin", 24, "Doors", "doorhandlelr", "carpaint_standard", "boneDoorLR", ()
            ),
        )
        l3_opp_only = fh4_glass.DoorSection(
            "body_fh4",
            3,
            4,
            (0, 1, 0, 1) * 2,
            [3, 4, 5],
            fh4_glass.DoorDraw(
                0, "doorhandlelr_a.modelbin", 25, "Doors", "doorhandlelr", "carpaint_standard", "boneDoorLR", ()
            ),
        )
        return verts, l1_lr, l1_rr, l3_bilat, l3_opp_only

    def test_coarse_lod_bilateral_rear_door_splits_per_side_without_opposite_leakage(self):
        """Reproduce BMW_M5_09 LOD 3 doorhandlelr / ALF_Giulia_16 LOD 4 glasslrsmall (#937):
        at coarse LODs, opposite-side triangles in a bilateral boneDoorLR DoorSection must
        move to boneDoorRR when active or fall back to chassis/nearest when inactive — never
        onto boneDoorLR."""
        from tests.test_damage import _plan

        chassis, door_lr, door_rr = (0, 0), (21, 24), (19, 22)
        verts, l1_lr, l1_rr, l3_bilat, l3_opp_only = self._bilateral_rear_fixture()
        body = carbin.Section(
            "body",
            (0, 0, 0),
            (0, 0, 0),
            (0, 0, 0),
            lod_vertices=verts,
            subsections=[l1_lr, l1_rr, l3_bilat, l3_opp_only],
        )
        raw_266, h_266 = self._upvh_with_hinges(
            [(0.922, -0.052, -0.108), (-0.922, -0.052, -0.108)], wheel_zs=(1.58, 1.58, -1.35, -1.35)
        )

        # Case 1: Both boneDoorLR and boneDoorRR active -> tri 0 stays on LR, tri 1 moves to RR.
        plan_both = _plan(
            {chassis: [(0, 0, 0)], door_lr: [(0.88, 0.7, -0.9)], door_rr: [(-0.88, 0.7, -0.9)]},
            {chassis: 38, door_lr: 54, door_rr: 55},
        )
        plan_both.upvh = raw_266
        plan_both.panels[door_lr].part = 24
        plan_both.panels[door_lr].records = [SimpleNamespace(hinge=0, role=54)]
        plan_both.panels[door_rr].part = 22
        plan_both.panels[door_rr].records = [SimpleNamespace(hinge=1, role=55)]
        plan_both.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan_both.car = SimpleNamespace(
            body=[body], scene=SceneInputs([], {}, [], door_bones=frozenset({"boneDoorLR", "boneDoorRR"}))
        )
        plan_both._nearest_pairs = lambda points, allowed, *_: [
            (door_lr if p[0] > 0 else door_rr) if (door_lr if p[0] > 0 else door_rr) in allowed else chassis
            for p in points
        ]
        plan_both._assign, plan_both._members, plan_both.report, plan_both.swinging, plan_both._host_cache = (
            {},
            {},
            {},
            set(),
            None,
        )
        with patch.object(upvh, "parse", return_value=h_266):
            plan_both.assignment(plan_both.car.body, 1)
            l3 = plan_both.assignment(plan_both.car.body, 3)
        self.assertEqual(plan_both.swinging, {door_lr, door_rr})
        self.assertEqual(l3[id(l3_bilat), 0], door_lr)
        self.assertEqual(l3[id(l3_bilat), 1], door_rr)
        self.assertEqual(l3[id(l3_opp_only), 0], door_rr)

        # Case 2: Only boneDoorLR active (no role 55) -> tri 0 stays on LR, opposite-side tris fall back to chassis.
        plan_lr_only = _plan({chassis: [(0, 0, 0)], door_lr: [(0.88, 0.7, -0.9)]}, {chassis: 38, door_lr: 54})
        plan_lr_only.upvh = raw_266
        plan_lr_only.panels[door_lr].part = 24
        plan_lr_only.panels[door_lr].records = [SimpleNamespace(hinge=0, role=54)]
        plan_lr_only.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan_lr_only.car = SimpleNamespace(
            body=[body], scene=SceneInputs([], {}, [], door_bones=frozenset({"boneDoorLR"}))
        )
        plan_lr_only._nearest_pairs = lambda points, allowed, *_: [
            door_lr if p[0] > 0 and door_lr in allowed else chassis for p in points
        ]
        (
            plan_lr_only._assign,
            plan_lr_only._members,
            plan_lr_only.report,
            plan_lr_only.swinging,
            plan_lr_only._host_cache,
        ) = ({}, {}, {}, set(), None)
        with patch.object(upvh, "parse", return_value=h_266):
            plan_lr_only.assignment(plan_lr_only.car.body, 1)
            l3_lr = plan_lr_only.assignment(plan_lr_only.car.body, 3)
        self.assertEqual(plan_lr_only.swinging, {door_lr})
        self.assertEqual(l3_lr[id(l3_bilat), 0], door_lr)
        self.assertEqual(l3_lr[id(l3_bilat), 1], chassis)
        self.assertEqual(l3_lr[id(l3_opp_only), 0], chassis)

    def test_bilateral_rear_door_interior_and_majority_helpers(self):
        from dsfforza.convert.damage.assign_map import _AssignMap

        chassis, door_lr, door_rr = (0, 0), (21, 24), (19, 22)
        verts, l1_lr, _l1_rr, l3_bilat, _l3_opp_only = self._bilateral_rear_fixture()
        int_sec = carbin.Section(
            "interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[l3_bilat]
        )

        out_both = _AssignMap()
        out_both.set_sub_uniform(id(l3_bilat), chassis, 2)
        per_sec = {}
        fh4_doors.assign_interior_doors([int_sec], 3, {"boneDoorLR": door_lr, "boneDoorRR": door_rr}, out_both, per_sec)
        self.assertEqual(out_both[id(l3_bilat), 0], door_lr)
        self.assertEqual(out_both[id(l3_bilat), 1], door_rr)
        self.assertEqual(per_sec["interior"], {door_lr: 1, door_rr: 1})

        out_lr = _AssignMap()
        out_lr.set_sub_uniform(id(l3_bilat), chassis, 2)
        per_sec_lr = {}
        fh4_doors.assign_interior_doors([int_sec], 3, {"boneDoorLR": door_lr}, out_lr, per_sec_lr)
        self.assertEqual(out_lr[id(l3_bilat), 0], door_lr)
        self.assertEqual(out_lr[id(l3_bilat), 1], chassis)
        self.assertEqual(per_sec_lr["interior"], {door_lr: 1, chassis: 1})

        glass_sec = carbin.Section(
            "glassLR", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[l1_lr, l3_bilat]
        )
        self.assertEqual(fh4_doors.majority_door_subs([glass_sec], 1, {"boneDoorLR": door_lr}), {id(l1_lr): door_lr})
        self.assertEqual(fh4_doors.majority_door_subs([glass_sec], 3, {"boneDoorLR": door_lr}), {})

    def test_door_bindings_and_origin_handle_coarse_lod_root_merged_doors(self):
        """Reproduce #1402 (AUD_RS7_13 / CHE_Chevelle396_67 / SUB_WRXSTi_11):
        finest-LOD rigid boneDoor* proves the door even when coarse LOD >= 2 collapses
        door skins onto root, while LODS0 root meshes still fail closed; door_origin
        recovers coarse-LOD root-bound door skin draws without touching LODS0 or non-skin tokens."""
        track = Mock()
        track.orientation.sample.side_effect = lambda t: np.array([0, 1, 0, 0]) if t else np.array([0, 0, 0, 1])

        def _make_part(mesh_name, bone, mask, *, kind="Doors", piv_x=-0.85, piv_z=-0.2):
            xf = np.eye(4)
            if bone != "root":
                xf[3, 0], xf[3, 1], xf[3, 2] = piv_x, 0.55, -piv_z
            rig = SimpleNamespace(bones=[SimpleNamespace(name=bone, transform=xf)])
            mesh = SimpleNamespace(
                name=mesh_name,
                render_pass=28,
                levels_of_detail=mask,
                material_id=0,
                bone_index=0,
                skinning_elements_count=0,
            )
            model = SimpleNamespace(
                attachment=(0, f"{kind}_{mesh_name}.modelbin"),
                draw_groups=3,
                meshes=[mesh],
                materials=[_material("slot", "carpaint_standard")],
                skeleton=rig,
            )
            return kind, model, mask

        # AUD_RS7_13 pattern: rigid LOD 1 (mask=2) on boneDoor{LF,RF,LR,RR} + coarse LOD 2..5
        # (mask=8|16|32|64) merged onto root under doorLF|doorRF and doorLR|doorRR.
        lf_l1 = _make_part("doorLF_a_LODS0", "boneDoorLF", 2, piv_x=-0.85, piv_z=-0.6)
        rf_l1 = _make_part("doorRF_a_LODS0", "boneDoorRF", 2, piv_x=0.85, piv_z=-0.6)
        lr_l1 = _make_part("doorLR_a_LODS0", "boneDoorLR", 2, piv_x=-0.85, piv_z=0.3)
        rr_l1 = _make_part("doorRR_a_LODS0", "boneDoorRR", 2, piv_x=0.85, piv_z=0.3)
        f_coarse = _make_part("doorLF_a_LOD2|doorRF_a_LOD2", "root", 8)
        r_coarse = _make_part("doorLR_a_LOD2|doorRR_a_LOD2", "root", 8)
        single_coarse = _make_part("doorLF_a_LOD3", "root", 16)
        jamb_coarse = _make_part("doorJambLF_a_LOD2|doorJambRF_a_LOD2", "root", 8)
        mixed_axle = _make_part("doorLF_a_LOD2|doorLR_a_LOD2", "root", 8)
        win_coarse = _make_part("doorLF_a_LOD2|doorRF_a_LOD2", "root", 8, kind="Windows")
        l1_root_merged = _make_part("doorLR_a_LODS0|doorRR_a_LODS0", "root", 2)

        with (
            patch.object(fh4, "motion", return_value=(1.0, track, None)),
            patch.object(fh4_doors, "_rear_axle_z", return_value=1.20),
        ):
            bindings = fh4_doors.door_bindings(
                [lf_l1, rf_l1, lr_l1, rr_l1, f_coarse, r_coarse, single_coarse], set(), FakeArchive(["car.carbin"])
            )
            self.assertEqual(set(bindings), {"boneDoorLF", "boneDoorRF", "boneDoorLR", "boneDoorRR"})

            # Fixed rear doors already on root at LOD 1 (SUB_WRXSTi_11) stay rejected.
            bindings_fixed = fh4_doors.door_bindings(
                [lf_l1, rf_l1, l1_root_merged, r_coarse], set(), FakeArchive(["car.carbin"])
            )
            self.assertEqual(set(bindings_fixed), {"boneDoorLF", "boneDoorRF"})

        def _orig(row, bmap=bindings):
            kind, model, _ = row
            m = model.meshes[0]
            return fh4_doors.door_origin(bmap, kind, model, m, m.name.split("_")[0].lower(), model.materials[0])

        # Coarse root-bound door skins resolve to their proved bone + LODS0 bind transform.
        orig_f = _orig(f_coarse)
        orig_r = _orig(r_coarse)
        orig_s = _orig(single_coarse)
        self.assertIsNotNone(orig_f)
        self.assertEqual(orig_f.bone, "boneDoorLF")
        self.assertEqual(orig_f.transform, bindings["boneDoorLF"])
        self.assertIsNotNone(orig_r)
        self.assertEqual(orig_r.bone, "boneDoorLR")
        self.assertEqual(orig_r.transform, bindings["boneDoorLR"])
        self.assertIsNotNone(orig_s)
        self.assertEqual(orig_s.bone, "boneDoorLF")
        # LODS0 root, non-skin tokens, mixed axles, and non-Doors stay untagged.
        self.assertIsNone(_orig(l1_root_merged))
        self.assertIsNone(_orig(jamb_coarse))
        self.assertIsNone(_orig(mixed_axle))
        self.assertIsNone(_orig(win_coarse))
        # Unproved rear bones do not claim coarse root rear skins.
        self.assertIsNone(_orig(r_coarse, bindings_fixed))

    def test_front_bilateral_split_and_mcl_p1_fallback(self):
        """Generalize bilateral coarse-LOD splitting to front doors (AUD_RS7_13 / for_gt_05 /
        BMW_Z4_19 / for_superdeluxewoody_46 / FOR_DuallyHotRod_49 / MCL_P1_13)."""
        from tests.test_damage import _plan

        from dsfforza.convert.damage.assign_map import _AssignMap

        chassis, door_lf, door_rf = (0, 0), (8, 9), (6, 7)
        verts = [
            carbin.Vertex((-0.90, 0.40, -0.40), (0, 0), (0, 0), (-1, 0, 0)),
            carbin.Vertex((-0.85, 0.40, 0.40), (1, 0), (1, 0), (-1, 0, 0)),
            carbin.Vertex((-0.85, 1.00, 0.40), (1, 1), (1, 1), (-1, 0, 0)),
            carbin.Vertex((0.90, 0.40, -0.40), (0, 0), (0, 0), (1, 0, 0)),
            carbin.Vertex((0.85, 0.40, 0.40), (1, 0), (1, 0), (1, 0, 0)),
            carbin.Vertex((0.85, 1.00, 0.40), (1, 1), (1, 1), (1, 0, 0)),
        ]
        l1_lf = fh4_glass.DoorSection(
            "body_fh4",
            1,
            4,
            (0, 1, 0, 1) * 2,
            [0, 1, 2],
            fh4_glass.DoorDraw(0, "doorlf_a.modelbin", 0, "Doors", "doorlf", "carpaint_standard", "boneDoorLF", ()),
        )
        l1_rf = fh4_glass.DoorSection(
            "body_fh4",
            1,
            4,
            (0, 1, 0, 1) * 2,
            [3, 4, 5],
            fh4_glass.DoorDraw(0, "doorrf_a.modelbin", 1, "Doors", "doorrf", "carpaint_standard", "boneDoorRF", ()),
        )
        l3_bilat = fh4_glass.DoorSection(
            "body_fh4",
            3,
            4,
            (0, 1, 0, 1) * 2,
            [0, 1, 2, 3, 4, 5],
            fh4_glass.DoorDraw(0, "doorlf_a.modelbin", 2, "Doors", "doorlf", "carpaint_standard", "boneDoorLF", ()),
        )
        l3_swapped_rf = fh4_glass.DoorSection(
            "body_fh4",
            3,
            4,
            (0, 1, 0, 1) * 2,
            [3, 4, 5],
            fh4_glass.DoorDraw(
                0, "doorrfcustom_a.modelbin", 3, "Doors", "doorrfcustom", "carpaint_standard", "boneDoorLF", ()
            ),
        )
        body = carbin.Section(
            "body",
            (0, 0, 0),
            (0, 0, 0),
            (0, 0, 0),
            lod_vertices=verts,
            subsections=[l1_lf, l1_rf, l3_bilat, l3_swapped_rf],
        )

        def _make_front_plan(door_bones):
            plan = _plan(
                {chassis: [(0, 0, 0)], door_lf: [(0.88, 0.7, 0.0)], door_rf: [(-0.88, 0.7, 0.0)]},
                {chassis: 38, door_lf: 31, door_rf: 32},
            )
            plan.panels[door_lf].part = 9
            plan.panels[door_lf].records = [SimpleNamespace(hinge=0, role=31)]
            plan.panels[door_rf].part = 7
            plan.panels[door_rf].records = [SimpleNamespace(hinge=1, role=32)]
            plan.place = SimpleNamespace(dy=0.0, dz=0.0)
            plan.car = SimpleNamespace(body=[body], scene=SceneInputs([], {}, [], door_bones=frozenset(door_bones)))
            plan._nearest_pairs = lambda points, allowed, *_: [
                (door_lf if p[0] > 0 else door_rf) if (door_lf if p[0] > 0 else door_rf) in allowed else chassis
                for p in points
            ]
            plan._assign, plan._members, plan.report, plan.swinging, plan._host_cache = {}, {}, {}, set(), None
            return plan

        # Paired front doors active -> bilateral + swapped-side tris route to LF (31) / RF (32).
        plan = _make_front_plan({"boneDoorLF", "boneDoorRF"})
        plan.assignment(plan.car.body, 1)
        l3 = plan.assignment(plan.car.body, 3)
        self.assertEqual(l3[id(l3_bilat), 0], door_lf)
        self.assertEqual(l3[id(l3_bilat), 1], door_rf)
        self.assertEqual(l3[id(l3_swapped_rf), 0], door_rf)

        # Unpaired front door (MCL_P1_13: boneDoorLF proved, boneDoorRF unproved, role 32 swinging) ->
        # bilateral doorLF|doorRF routes own side to 31 and opposite side to swinging role 32.
        plan_p1 = _make_front_plan({"boneDoorLF"})
        plan_p1.assignment(plan_p1.car.body, 1)
        l3_p1 = plan_p1.assignment(plan_p1.car.body, 3)
        self.assertEqual(l3_p1[id(l3_bilat), 0], door_lf)
        self.assertEqual(l3_p1[id(l3_bilat), 1], door_rf)

        # Front interior door card & majority glass bilateral split (FOR_DuallyHotRod_49 / CHE_HooniganNova_72).
        int_sec = carbin.Section(
            "interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[l3_bilat]
        )
        out_int = _AssignMap()
        out_int.set_sub_uniform(id(l3_bilat), chassis, 2)
        per_sec = {}
        fh4_doors.assign_interior_doors([int_sec], 3, {"boneDoorLF": door_lf, "boneDoorRF": door_rf}, out_int, per_sec)
        self.assertEqual(out_int[id(l3_bilat), 0], door_lf)
        self.assertEqual(out_int[id(l3_bilat), 1], door_rf)
        glass_sec = carbin.Section(
            "glassLF", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[l1_lf, l3_bilat]
        )
        self.assertEqual(
            fh4_doors.majority_door_subs([glass_sec], 1, {"boneDoorLF": door_lf, "boneDoorRF": door_rf}),
            {id(l1_lf): door_lf},
        )
        self.assertEqual(
            fh4_doors.majority_door_subs([glass_sec], 3, {"boneDoorLF": door_lf, "boneDoorRF": door_rf}), {}
        )

    def test_centred_nose_door_not_split(self):
        """Centred single-front-door cars (bmw_isetta_62: boneDoorLF spans x=0 at LOD 1,
        no boneDoorRF) must never split at LOD 1 or coarse LODs."""
        from tests.test_damage import _plan

        chassis, door_lf = (0, 0), (8, 9)
        nose_verts = [
            carbin.Vertex((-0.48, 0.40, -1.0), (0, 0), (0, 0), (0, 0, -1)),
            carbin.Vertex((0.48, 0.40, -1.0), (1, 0), (1, 0), (0, 0, -1)),
            carbin.Vertex((0.00, 1.00, -1.0), (0.5, 1), (0.5, 1), (0, 0, -1)),
            carbin.Vertex((0.42, 0.60, -1.0), (0, 0), (0, 0), (1, 0, 0)),
            carbin.Vertex((0.48, 0.60, -1.0), (1, 0), (1, 0), (1, 0, 0)),
            carbin.Vertex((0.45, 0.70, -1.0), (0.5, 1), (0.5, 1), (1, 0, 0)),
        ]
        nose_l1 = fh4_glass.DoorSection(
            "body_fh4",
            1,
            4,
            (0, 1, 0, 1) * 2,
            [0, 1, 2],
            fh4_glass.DoorDraw(0, "doorlf_a.modelbin", 0, "Doors", "doorlf", "carpaint_standard", "boneDoorLF", ()),
        )
        nose_l3_handle = fh4_glass.DoorSection(
            "body_fh4",
            3,
            4,
            (0, 1, 0, 1) * 2,
            [3, 4, 5],
            fh4_glass.DoorDraw(
                0, "doorhandlelf_a.modelbin", 1, "Doors", "doorhandlelf", "carpaint_standard", "boneDoorLF", ()
            ),
        )
        nose_body = carbin.Section(
            "body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=nose_verts, subsections=[nose_l1, nose_l3_handle]
        )
        self.assertFalse(fh4_doors.is_side_split_door([nose_body], "boneDoorLF", {"boneDoorLF": door_lf}))
        plan_isetta = _plan({chassis: [(0, 0, 0)], door_lf: [(0.0, 0.7, 1.0)]}, {chassis: 38, door_lf: 31})
        plan_isetta.panels[door_lf].part = 9
        plan_isetta.panels[door_lf].records = [SimpleNamespace(hinge=0, role=31)]
        plan_isetta.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan_isetta.car = SimpleNamespace(
            body=[nose_body], scene=SceneInputs([], {}, [], door_bones=frozenset({"boneDoorLF"}))
        )
        plan_isetta._nearest_pairs = lambda points, allowed, *_: (
            [door_lf if door_lf in allowed else chassis] * len(points)
        )
        (
            plan_isetta._assign,
            plan_isetta._members,
            plan_isetta.report,
            plan_isetta.swinging,
            plan_isetta._host_cache,
        ) = ({}, {}, {}, set(), None)
        plan_isetta.assignment(plan_isetta.car.body, 1)
        l3_isetta = plan_isetta.assignment(plan_isetta.car.body, 3)
        self.assertEqual(l3_isetta[id(nose_l3_handle), 0], door_lf)

    def test_fail_closed_guards_for_malformed_carbin_and_synthetic_upvh(self):
        """PR #1396 late review guards:
        1. _rear_axle_z returns None on empty/malformed .carbin or scene missing part_wheels.
        2. _donor_rear_side_hinge / swinging_doors / active_door_hinge fail closed on
           synthetic UPVH with zero wheels, out-of-range/negative hinge index, or corrupt bytes."""
        import io
        import zipfile

        # 1a. Empty and malformed .carbin in a real ZipFile archive -> None (no TypeError).
        for payload in (b"", b"NOTACARBIN12345", b"burG\x01\x01\x00\x00"):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("car.carbin", payload)
            buf.seek(0)
            with zipfile.ZipFile(buf, "r") as zf:
                self.assertIsNone(fh4_doors._rear_axle_z(zf))

        # 1b. Parsed scene missing part_wheels attribute entirely or None -> None (no AttributeError).
        archive = FakeArchive(["car.carbin"])
        for bad_scene in (SimpleNamespace(), None):
            with (
                patch.object(fh4_doors, "_carscene_reader", return_value={}),
                patch.object(fh4, "scene_file", return_value=bad_scene),
            ):
                self.assertIsNone(fh4_doors._rear_axle_z(archive))

        # 2. Synthetic UPVH fail-closed checks: zero wheels, out-of-range hinge, negative hinge, corrupt UPVH.
        hinge_54 = fh4_doors.DoorHinge((-0.83, 0.45, 0.30), (0.0, -1.0, 0.0))
        hinge_31 = fh4_doors.DoorHinge((-0.83, 0.45, -0.70), (0.0, -1.0, 0.0))
        car = SimpleNamespace(
            body=[],
            scene=SceneInputs(
                [],
                {},
                [],
                door_bones=frozenset({"boneDoorLF", "boneDoorLR"}),
                door_hinges={31: hinge_31, 54: hinge_54},
            ),
        )

        # 2a. Zero wheels in UPVH -> rear role 54 fails closed in swinging_doors and active_door_hinge.
        raw_nowheel, h_nowheel = self._upvh_with_hinges([(0.92, -0.05, -0.10)], wheel_zs=())
        rec_54 = SimpleNamespace(role=54, hinge=0)
        p54 = SimpleNamespace(pair=(21, 24), part=24, record=rec_54)
        dmg = SimpleNamespace(
            upvh=raw_nowheel,
            car=car,
            panels_with=lambda roles: [p54] if 54 in roles else [],
            swinging={(21, 24)},
        )
        with patch.object(upvh, "parse", return_value=h_nowheel):
            self.assertEqual(fh4_doors.swinging_doors(dmg, car.scene.door_bones), {})
            self.assertIsNone(fh4_doors.active_door_hinge(dmg, rec_54, (21, 24)))

        # 2b. Out-of-range hinge index (>= n_hinges and truncated buffer) and negative hinge -> fail closed.
        raw_1h, h_1h = self._upvh_with_hinges([(0.92, -0.05, -0.10)], wheel_zs=(1.5, 1.5, -1.3, -1.3))
        for bad_idx in (-1, 1, 99):
            rec_bad54 = SimpleNamespace(role=54, hinge=bad_idx)
            rec_bad31 = SimpleNamespace(role=31, hinge=bad_idx)
            p54_bad = SimpleNamespace(pair=(21, 24), part=24, record=rec_bad54)
            p31_bad = SimpleNamespace(pair=(8, 9), part=9, record=rec_bad31)
            dmg_bad = SimpleNamespace(
                upvh=raw_1h,
                car=car,
                panels_with=lambda roles, _p54=p54_bad, _p31=p31_bad: (
                    [_p54] if 54 in roles else [_p31] if 31 in roles else []
                ),
                swinging={(21, 24), (8, 9)},
            )
            with patch.object(upvh, "parse", return_value=h_1h):
                self.assertEqual(fh4_doors.swinging_doors(dmg_bad, {"boneDoorLR"}), {})
                self.assertIsNone(fh4_doors.active_door_hinge(dmg_bad, rec_bad54, (21, 24)))
                self.assertIsNone(fh4_doors.active_door_hinge(dmg_bad, rec_bad31, (8, 9)))

        # 2c. Corrupt/unparseable UPVH bytes -> fails closed instead of failing open.
        dmg_corrupt = SimpleNamespace(
            upvh=b"BADUPVH",
            car=car,
            panels_with=lambda roles: [p54] if 54 in roles else [],
            swinging={(21, 24)},
        )
        self.assertEqual(fh4_doors.swinging_doors(dmg_corrupt, {"boneDoorLR"}), {})
        self.assertIsNone(fh4_doors.active_door_hinge(dmg_corrupt, rec_54, (21, 24)))


class LidHingesAndOutwardGuard(unittest.TestCase):
    def test_case_insensitive_bone_binding_and_descendant_door_hinge(self):
        # Lowercase 'bonedoorRF' (MCL_MP412C_11) proves canonical 'boneDoorRF' and tags DoorOrigin.
        door_rf = _part("Doors", "doorrf", "carpaint_standard", bone="bonedoorRF")
        door_rf[1].skeleton.bones[0].transform[3, 0] = 0.8
        track_mock = Mock()
        track_mock.orientation.sample.side_effect = lambda t: np.array([0, 1, 0, 0]) if t else np.array([0, 0, 0, 1])
        with patch.object(fh4, "motion", return_value=(1.0, track_mock, None)):
            bindings = fh4_doors.door_bindings([door_rf], set(), object())
        self.assertEqual(set(bindings), {"boneDoorRF"})
        mesh = door_rf[1].meshes[0]
        orig = fh4_doors.door_origin(bindings, "Doors", door_rf[1], mesh, "doorrf", door_rf[1].materials[0])
        self.assertIsNotNone(orig)
        self.assertEqual(orig.bone, "boneDoorRF")

        # Descendant door-skin bone (KOE_CC8_02 boneDoorRatationLF / MCL_P1_13 boneStrutLowerRF)
        # evaluates the descendant's full world chain even when boneDoorRF isn't in door_bones.
        b = np.diag([1.0, 1.0, -1.0, 1.0])
        loc_base = np.eye(4)
        loc_base[:3, 3] = (0.75, 0.50, 0.80)
        loc_child = np.eye(4)
        loc_child[:3, 3] = (0.05, 0.0, -0.10)
        bones = {
            "GrannyRootBone": fh4_skeleton.Bone(None, np.eye(4), np.eye(4), np.eye(4)),
            "root": fh4_skeleton.Bone("GrannyRootBone", np.eye(4), np.eye(4), np.eye(4)),
            "boneDoorRF": fh4_skeleton.Bone("root", np.eye(4), loc_base, np.linalg.inv(loc_base)),
            "boneStrutLowerRF": fh4_skeleton.Bone(
                "boneDoorRF", loc_base, loc_child, np.linalg.inv(loc_base @ loc_child)
            ),
        }
        sk = fh4_skeleton.Skeleton("GrannyRootBone", b, np.eye(4), bones)
        t_rf = _make_track(1.0, (1.0, 0.0, 0.0), 90.0, pivot_local=loc_base[:3, 3])
        archive = FakeArchive(["scene/car_skeleton.gr2"])
        with (
            patch.object(fh4_skeleton, "read_skeleton", return_value=sk),
            patch.object(fh4_doors, "_clip_track_names", return_value={"boneDoorRF"}),
            patch.object(fh4, "motion", return_value=(1.0, t_rf, b)),
        ):
            hinges = fh4_doors.door_hinges(archive, set(), door_skin_bones={"RF": "boneStrutLowerRF"})
        self.assertIn(32, hinges)
        np.testing.assert_allclose(hinges[32].axis, (-1.0, 0.0, 0.0), atol=1e-5)

    def test_lid_hinges_front_hood_rear_clamshell_tailgate_swapped_and_x_centered(self):
        # Art-space -> Forza-space via B = diag(1, 1, -1):
        # Forza +X = art -X (rear-hinged hood / rear clamshell / drop-down tailgate -> DSF -X).
        # Forza -X = art +X (front-hinged hood / front-hinged boot -> DSF +X).
        # Forza +Y = art -Y (side-swinging tailgate hinged on car right -> DSF +Y).
        b = np.diag([1.0, 1.0, -1.0, 1.0])
        loc_hood = np.eye(4)
        loc_hood[:3, 3] = (1.76, 0.49, 2.02)  # off-centre artist X origin -> centered onto x=0
        loc_trunk = np.eye(4)
        loc_trunk[:3, 3] = (0.54, 0.55, -1.89)
        bones = {
            "GrannyRootBone": fh4_skeleton.Bone(None, np.eye(4), np.eye(4), np.eye(4)),
            "root": fh4_skeleton.Bone("GrannyRootBone", np.eye(4), np.eye(4), np.eye(4)),
            "boneHood": fh4_skeleton.Bone("root", np.eye(4), loc_hood, np.linalg.inv(loc_hood)),
            "boneTrunk": fh4_skeleton.Bone("root", np.eye(4), loc_trunk, np.linalg.inv(loc_trunk)),
        }
        sk = fh4_skeleton.Skeleton("GrannyRootBone", b, np.eye(4), bones)
        # Front-hinged hood (art +X -> Forza -X -> DSF +X) and side-swinging tailgate (art -Y -> Forza +Y -> DSF +Y).
        t_hood = _make_track(1.0, (1.0, 0.0, 0.0), 45.0, pivot_local=loc_hood[:3, 3])
        t_trunk = _make_track(1.0, (0.0, -1.0, 0.0), 90.0, pivot_local=loc_trunk[:3, 3])
        archive = FakeArchive(["scene/car_skeleton.gr2"])

        def clip_names(_a, clip):
            return {"boneHood"} if clip == "hood_open" else {"boneTrunk"}

        def motion(_a, clip, _bn):
            return (1.0, t_hood if clip == "hood_open" else t_trunk, b)

        with (
            patch.object(fh4_skeleton, "read_skeleton", return_value=sk),
            patch.object(fh4_doors, "_clip_track_names", side_effect=clip_names),
            patch.object(fh4, "motion", side_effect=motion),
        ):
            lids = fh4_doors.lid_hinges(archive)
        self.assertEqual(set(lids), {4, 5})
        # Hood pivot centered onto x=0 while preserving y, z and Forza -X axis (DSF +X front-hinged).
        np.testing.assert_allclose(lids[4].pivot, (0.0, 0.49, -2.02), atol=1e-6)
        np.testing.assert_allclose(lids[4].axis, (-1.0, 0.0, 0.0), atol=1e-5)
        # Side-swinging trunk keeps off-centre hinge pivot X (+0.54 Forza -> -0.54 DSF) and +Y axis.
        np.testing.assert_allclose(lids[5].pivot, (0.54, 0.55, 1.89), atol=1e-6)
        np.testing.assert_allclose(lids[5].axis, (0.0, 1.0, 0.0), atol=1e-5)

        # Swapped lid bones (LAM_LP6704SV_10: Hood skin -> boneTrunk, Trunk skin -> boneHood)
        # and rejected split bonnet (lid_bones[4] = None).
        with (
            patch.object(fh4_skeleton, "read_skeleton", return_value=sk),
            patch.object(fh4_doors, "_clip_track_names", side_effect=clip_names),
            patch.object(fh4, "motion", side_effect=motion),
        ):
            swapped = fh4_doors.lid_hinges(archive, lid_bones={4: "boneTrunk", 5: "boneHood"})
            split_rej = fh4_doors.lid_hinges(archive, lid_bones={4: None, 5: "boneTrunk"})
        np.testing.assert_allclose(swapped[4].axis, (0.0, 1.0, 0.0), atol=1e-5)
        np.testing.assert_allclose(swapped[5].axis, (-1.0, 0.0, 0.0), atol=1e-5)
        self.assertEqual(set(split_rej), {5})

    def test_hinge_opens_outward_rejects_inward_and_bisecting_lids(self):
        from dsfforza.convert.damage.core import Box

        hood_box = Box((-0.75, 0.30, 0.90), (0.75, 0.60, 2.00))
        # Rear-hinged hood (-X at z=0.90) and front-hinged hood (+X at z=2.00) both lift upward.
        self.assertTrue(fh4_doors.hinge_opens_outward(4, (0.0, 0.60, 0.90), (-1.0, 0.0, 0.0), hood_box))
        self.assertTrue(fh4_doors.hinge_opens_outward(4, (0.0, 0.45, 2.00), (1.0, 0.0, 0.0), hood_box))
        # Inverted axis on front-hinged hood pushes it down into the engine -> rejected.
        self.assertFalse(fh4_doors.hinge_opens_outward(4, (0.0, 0.45, 2.00), (-1.0, 0.0, 0.0), hood_box))
        # Longitudinal +Z axis down centreline of symmetric 2-half hood -> rejected.
        self.assertFalse(fh4_doors.hinge_opens_outward(4, (0.0, 0.60, 1.45), (0.0, 0.0, 1.0), hood_box))

        trunk_box = Box((-0.70, 0.35, -2.10), (0.70, 0.70, -1.30))
        # Front-hinged boot (+X at z=-1.30), rear clamshell (-X at z=-2.10), drop-down tailgate (-X at y=0.35),
        # and side-swinging SUV tailgate (+Y at x=-0.70) all open upward or rearward.
        self.assertTrue(fh4_doors.hinge_opens_outward(5, (0.0, 0.70, -1.30), (1.0, 0.0, 0.0), trunk_box))
        self.assertTrue(fh4_doors.hinge_opens_outward(5, (0.0, 0.60, -2.10), (-1.0, 0.0, 0.0), trunk_box))
        tailgate_box = Box((-0.80, 0.35, -2.75), (0.80, 0.95, -2.65))
        self.assertTrue(fh4_doors.hinge_opens_outward(5, (0.0, 0.35, -2.70), (-1.0, 0.0, 0.0), tailgate_box))
        self.assertTrue(fh4_doors.hinge_opens_outward(5, (-0.70, 0.65, -2.70), (0.0, 1.0, 0.0), tailgate_box))
        # Inverted axis on front-hinged boot pushes down into bed -> rejected.
        self.assertFalse(fh4_doors.hinge_opens_outward(5, (0.0, 0.70, -1.30), (-1.0, 0.0, 0.0), trunk_box))

        door_lf = Box((0.75, 0.0, -0.35), (0.92, 0.65, 0.75))
        # Outward conventional, gullwing (+Z), and scissor (+X) LF doors pass; inward (+Y) rejected.
        self.assertTrue(fh4_doors.hinge_opens_outward(31, (0.90, 0.30, 0.75), (0.0, -1.0, 0.0), door_lf))
        self.assertTrue(fh4_doors.hinge_opens_outward(31, (0.20, 1.10, 0.20), (0.0, 0.0, 1.0), door_lf))
        self.assertTrue(fh4_doors.hinge_opens_outward(31, (0.85, 0.45, 0.75), (1.0, 0.0, 0.0), door_lf))
        self.assertFalse(fh4_doors.hinge_opens_outward(31, (0.90, 0.30, 0.75), (0.0, 1.0, 0.0), door_lf))

    def test_active_door_hinge_supports_lids_without_swinging_set_and_enforces_outward_guard(self):
        from dsfforza.convert.damage.core import Box

        hood_hinge = fh4_doors.DoorHinge((0.0, 0.49, -2.02), (-1.0, 0.0, 0.0))  # DSF +X front-hinged
        bad_hood = fh4_doors.DoorHinge((0.0, 0.49, -2.02), (1.0, 0.0, 0.0))  # DSF -X pushes down
        rec4 = SimpleNamespace(role=4, hinge=0)
        p4 = SimpleNamespace(pair=(5, 6), part=6, record=rec4)
        place = SimpleNamespace(point=lambda p: (-p[0], p[1], -p[2]))
        hood_box = Box((-0.75, 0.30, 0.90), (0.75, 0.60, 2.02))
        dmg = SimpleNamespace(
            upvh=None,
            place=place,
            car=SimpleNamespace(scene=SceneInputs([], {}, [], door_hinges={4: hood_hinge})),
            panels_with=lambda roles: [p4] if 4 in roles else [],
            swinging=set(),  # role 4 is not in SWINGS
        )
        self.assertEqual(fh4_doors.active_door_hinge(dmg, rec4, (5, 6), box=hood_box), hood_hinge)
        dmg.car.scene.door_hinges = {4: bad_hood}
        self.assertIsNone(fh4_doors.active_door_hinge(dmg, rec4, (5, 6), box=hood_box))

    def test_active_door_hinge_and_zero_norm_quat_fail_closed(self):
        from unittest.mock import Mock

        # Mock() car/scene whose attributes are truthy non-dict Mock objects -> fail closed cleanly.
        rec4 = SimpleNamespace(role=4, hinge=0)
        self.assertIsNone(fh4_doors.active_door_hinge(Mock(), rec4, (5, 6)))
        dmg_mock_scene = SimpleNamespace(car=SimpleNamespace(scene=Mock()), swinging={(10, 11)})
        self.assertIsNone(fh4_doors.active_door_hinge(dmg_mock_scene, SimpleNamespace(role=31, hinge=0), (10, 11)))

        # Zero-norm quaternion in a GR2 track raises ValueError/ZeroDivisionError during matrix(t)
        # -> _world_screw_hinge must return None instead of crashing.
        b = np.diag([1.0, 1.0, -1.0, 1.0])
        sk = _make_skeleton("boneDoorLF")
        bad_track = SimpleNamespace(matrix=lambda _t: (_ for _ in ()).throw(ZeroDivisionError("zero-norm quaternion")))
        archive = FakeArchive(["scene/car_skeleton.gr2"])
        with (
            patch.object(fh4_doors, "_clip_track_names", return_value={"boneDoorLF"}),
            patch.object(fh4, "motion", return_value=(1.0, bad_track, b)),
        ):
            self.assertIsNone(fh4_doors._world_screw_hinge(archive, sk, "doorLF_open", "boneDoorLF"))


if __name__ == "__main__":
    unittest.main()
