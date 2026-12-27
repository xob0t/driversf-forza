"""Synthetic parent frames and gauge groups. No game data needed."""

import io
import struct
import unittest
import zipfile
from unittest.mock import patch

import numpy as np

from dsfforza.convert import fh4, fh4_needles
from dsfforza.formats import carbin
from dsfforza.formats import fh4_skeleton as scene
from dsfforza.formats import forza_gr2 as gr

_BASIS = np.diag([1.0, 1.0, -1.0, 1.0])
_IDENTITY = np.eye(4)


class _Clip(gr._Data):
    """Already decoded group metadata, with layout as in fh4.motion."""

    def __init__(self, bone):
        self.data = bytearray(1024)
        struct.pack_into("<f", self.data, 24, 1)
        self.names = {200: "other", 400: "root", 600: bone}
        self.groups = {200: [], 400: [600]}
        struct.pack_into("<16f", self.data, 460, 0, 0, 0, 0, 0, 0, 1, *np.eye(3).flat)

    def basis(self):
        return _BASIS

    def refs(self, field):
        return {120: [16], 36: list(self.groups)}[field]

    def array(self, field, stride):
        if stride != 60:
            raise ValueError("wrong track size")
        return self.groups[field - 20]

    def name(self, field):
        return self.names[field]


def _track(sign):
    # Offset first key, then a signed 240-degree turn through three controls.
    h = np.radians([40, 160, 280]) * sign / 2
    zeros = np.zeros(3)
    return gr.Track(
        gr.Curve(8, np.array([0.0, 0.5, 1.0]), np.column_stack([zeros, zeros, np.sin(h), np.cos(h)])),
        gr.Curve(2, np.zeros(1), np.zeros((1, 3))),
        gr.Curve(2, np.zeros(1), np.eye(3).reshape(1, 9)),
    )


def _bone(parent, world):
    return scene.Bone(parent, world, np.eye(4), np.linalg.inv(world))


class NeedleAxes(unittest.TestCase):
    def setUp(self):
        self.archive = self.enterContext(zipfile.ZipFile(io.BytesIO(), "w"))
        self.archive.writestr("Scene/example_Skeleton.GR2", b"rig")
        self.parent = gr.transform((4, 5, 6), [np.sqrt(3), 0, 0, 1], np.eye(3))
        self.rig = scene.Skeleton(
            "root",
            _BASIS,
            _IDENTITY,
            {
                "root": _bone(None, _IDENTITY),
                "spindle": _bone("root", _IDENTITY),
                "boneSpeed": _bone("spindle", self.parent),
                "boneTach": _bone("root", _IDENTITY),
            },
        )
        self.read = self.enterContext(patch.object(scene, "read_skeleton", return_value=self.rig))
        self.clips = {}
        self.inputs = {}
        self.pivots = {"speed": (2, 3, 4), "tach": (-2, 3, 4)}
        for f, sign in (("speed", 1), ("tach", -1)):
            bone = "bone" + f.title()
            t = _track(sign)
            self.clips[bone] = (_Clip(bone), t)
            axis, sweep = fh4.needle_arc(*t.orientation.controls[[0, -1]], _BASIS)
            self.inputs[f] = axis, sweep, 160 if f == "speed" else 8000, "test"

    def resolve(self, speed=None, tach=None):
        return fh4_needles.corrected_inputs(
            self.archive, self.inputs, self.pivots, self.clips, speed_kmh=speed, tach_rpm=tach
        )

    def test_capture_reuses_clip_and_only_changes_bound_gauge_normal(self):
        self.archive.writestr("Animations/speedometer.gr2", b"clip")
        clip, track = self.clips["boneSpeed"]
        clips = {}
        with (
            patch.object(fh4.clips, "ClipData", return_value=clip) as decode,
            patch.object(clip, "ptr", side_effect=lambda field: field),
            patch.object(gr, "_curve", side_effect=[track.orientation, track.position, track.scale]),
            patch.object(fh4.fh4_gsf, "read_archive", return_value={"speed": (160, 1 / 160)}),
        ):
            inputs = fh4.dial_inputs(self.archive, None, None, clips=clips)
        decode.assert_called_once_with(b"clip")
        self.assertIs(clips["boneSpeed"][0], clip)
        self.assertIs(clips["boneSpeed"][1].orientation, track.orientation)
        corrected = fh4_needles.corrected_inputs(
            self.archive, inputs, self.pivots, clips, speed_kmh=None, tach_rpm=None
        )
        cabin = {"speed_min": None}
        old, before = dict(fh4.gauges(inputs, self.pivots, cabin))["speed"]
        new, after = dict(fh4.gauges(corrected, self.pivots, cabin))["speed"]
        self.assertEqual(old.pivot, new.pivot)
        self.assertNotEqual(old.normal, new.normal)
        self.assertEqual(before, after)
        self.assertEqual(after.sweep, 120)
        self.assertEqual(after.rest_deg, 0)

    def fallback(self, reason):
        with self.assertLogs(fh4_needles.__name__, level="WARNING") as logs:
            self.assertEqual(self.resolve(), self.inputs)
        self.assertIn(reason, " ".join(logs.output))

    def test_oblique_parent_corrects_tilt_and_preserves_signed_long_arc(self):
        before = self.inputs.copy()
        result = self.resolve()
        self.read.assert_called_once_with(b"rig")
        self.assertEqual(self.inputs, before)
        self.assertEqual(self.pivots["speed"], (2, 3, 4))
        self.assertIs(result["tach"], before["tach"])  # legitimate opposite sweep
        self.assertEqual(result["speed"][1:], before["speed"][1:])
        axis, sweep, *_ = result["speed"]
        self.assertAlmostEqual(sweep, 240)
        np.testing.assert_allclose(axis, [0, np.sqrt(3) / 2, -0.5], atol=1e-14)
        # Compare the actual relative track motion on a point through the parent.
        track = self.clips["boneSpeed"][1]
        H = _BASIS @ self.parent
        delta = H @ track.matrix(1) @ np.linalg.inv(H @ track.matrix(0))
        pivot = H[:3, 3]
        point = pivot + [1, 0, 0]
        np.testing.assert_allclose(
            fh4_needles.geometry.rotate_about(point, pivot, axis, sweep), (delta @ [*point, 1])[:3]
        )

    def test_positive_dot_keeps_tilt_and_ccw_controls_identical(self):
        self.rig.bones["boneSpeed"].parent_world = gr.transform((0, 0, 0), [1, 0, 0, 2], np.eye(3))
        result = self.resolve()
        for f in self.inputs:
            self.assertIs(result[f], self.inputs[f])

    def test_opposing_tach_can_also_turn_counterclockwise(self):
        self.rig.bones["boneTach"].parent_world = self.parent
        result = self.resolve()
        np.testing.assert_allclose(result["tach"][0], [0, -np.sqrt(3) / 2, 0.5], atol=1e-14)
        self.assertEqual(result["tach"][1:], self.inputs["tach"][1:])
        self.read.assert_called_once()

    def test_manual_or_unbound_skips_skeleton_and_mixed_preserves_override(self):
        self.assertIs(self.resolve(180, 9000), self.inputs)
        del self.pivots["tach"]
        self.assertIs(self.resolve(180), self.inputs)
        self.read.assert_not_called()
        self.pivots["tach"] = (1, 2, 3)
        self.assertIs(self.resolve(180)["speed"], self.inputs["speed"])
        self.assertNotEqual(self.resolve(tach=9000)["speed"], self.inputs["speed"])

    def test_bad_skeleton_is_reported_once_for_both_hands(self):
        self.read.side_effect = ValueError("failed CRC")
        self.fallback("failed CRC")
        self.read.assert_called_once()
        self.archive.writestr("scene/other_skeleton.gr2", b"second")
        self.fallback("expected one scene skeleton")
        self.read.assert_called_once()

    def test_bad_clip_does_not_disable_the_other_hand(self):
        del self.clips["boneTach"]
        with self.assertLogs(fh4_needles.__name__, level="WARNING"):
            result = self.resolve()
        self.assertIs(result["tach"], self.inputs["tach"])
        self.assertNotEqual(result["speed"], self.inputs["speed"])

    def test_group_ambiguity_placement_and_ancestors(self):
        clip = self.clips["boneSpeed"][0]
        struct.pack_into("<f", clip.data, 24, float("nan"))
        self.fallback("clip duration")
        struct.pack_into("<f", clip.data, 24, 1)
        clip.groups[200] = [600]
        self.fallback("one hand track")
        clip.groups[200] = []
        clip.names[200] = "root"
        self.fallback("mismatched track group")
        clip.names[200] = "other"
        clip.groups[400].append(700)
        for ancestor in ("root", "spindle"):
            clip.names[700] = ancestor
            self.fallback("animated ancestor")
        clip.names[700] = "unrelated"
        struct.pack_into("<f", clip.data, 460, 1)
        self.fallback("unsupported group placement")
        struct.pack_into("<f", clip.data, 460, 0)
        struct.pack_into("<I", clip.data, 608, 1)
        self.fallback("track flags")

    def test_basis_and_parent_guards(self):
        hand = self.rig.bones["boneSpeed"]
        for bad in (_BASIS, np.diag([1.0, 2.0, 1.0, 1.0])):
            hand.parent_world = bad
            self.fallback("non-rigid")
        hand.parent_world = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], float)
        self.fallback("indeterminate")
        self.rig.basis = _IDENTITY
        self.fallback("basis")

    def test_control_reversal_bad_knots_translation_and_scale(self):
        t = self.clips["boneSpeed"][1]
        h = np.radians([40, 110, 90, 200, 280]) / 2
        zeros = np.zeros(5)
        t.orientation = gr.Curve(8, np.linspace(0, 1, 5), np.column_stack([zeros, zeros, np.sin(h), np.cos(h)]))
        self.fallback("ambiguous hand travel")
        t.orientation = _track(1).orientation
        t.orientation.knots[1] = 0
        self.fallback("knot")
        t.orientation = _track(1).orientation
        t.position.controls = np.array([[0, 0, 0], [1, 2, 3]])
        self.fallback("moving pivot")
        t.position = _track(1).position
        t.scale.controls[0, 0] = 2
        self.fallback("scaled hand")


class StartPose(unittest.TestCase):
    def setUp(self):
        self.archive = self.enterContext(zipfile.ZipFile(io.BytesIO(), "w"))
        self.archive.writestr("Scene/example_Skeleton.GR2", b"rig")
        self.parent = gr.transform((1.0, 2.0, 3.0), (0.0, 0.0, 0.0, 1.0), np.eye(3))
        self.speed_local = gr.transform((0.1, 0.2, 0.3), (0.0, 0.0, 0.0, 1.0), np.eye(3))
        self.tach_local = gr.transform((-0.1, 0.2, 0.3), (0.0, 0.0, 0.0, 1.0), np.eye(3))
        self.rig = scene.Skeleton(
            "root",
            _BASIS,
            _IDENTITY,
            {
                "root": _bone(None, _IDENTITY),
                "gauges": _bone("root", _IDENTITY),
                "boneSpeed": scene.Bone(
                    "gauges",
                    self.parent,
                    self.speed_local,
                    np.linalg.inv(self.parent @ self.speed_local),
                ),
                "boneTach": scene.Bone(
                    "gauges",
                    self.parent,
                    self.tach_local,
                    np.linalg.inv(self.parent @ self.tach_local),
                ),
            },
        )
        self.read = self.enterContext(patch.object(scene, "read_skeleton", return_value=self.rig))
        # Speed: first key rotated +134 deg about Z, same local position as bind.
        # Tach: first key shifted by (0.01, -0.015, 0.005) m, same orientation as bind.
        hs = np.radians([134.0, 268.0, 402.0]) / 2
        ht = np.radians([0.0, 120.0, 240.0]) / 2
        z3 = np.zeros(3)
        speed_track = gr.Track(
            gr.Curve(8, np.array([0.0, 0.5, 1.0]), np.column_stack([z3, z3, np.sin(hs), np.cos(hs)])),
            gr.Curve(4, np.zeros(1), np.array([[0.1, 0.2, 0.3]])),
            gr.Curve(2, np.zeros(1), np.eye(3).reshape(1, 9)),
        )
        tach_track = gr.Track(
            gr.Curve(8, np.array([0.0, 0.5, 1.0]), np.column_stack([z3, z3, np.sin(ht), np.cos(ht)])),
            gr.Curve(4, np.zeros(1), np.array([[-0.09, 0.185, 0.305]])),
            gr.Curve(2, np.zeros(1), np.eye(3).reshape(1, 9)),
        )
        self.clips = {
            "boneSpeed": (_Clip("boneSpeed"), speed_track),
            "boneTach": (_Clip("boneTach"), tach_track),
        }
        self.inputs = {}
        for fam, lim in (("speed", 160), ("tach", 8000)):
            tr = self.clips["bone" + fam.title()][1]
            axis, sweep = fh4.needle_arc(*tr.orientation.controls[[0, -1]], _BASIS)
            self.inputs[fam] = axis, sweep, lim, "test"
        self.pivots = {
            "speed": tuple((_BASIS @ self.parent @ self.speed_local)[:3, 3].tolist()),
            "tach": tuple((_BASIS @ self.parent @ self.tach_local)[:3, 3].tolist()),
        }
        self.cabin = {}
        for fam in ("speed", "tach"):
            p = self.pivots[fam]
            verts = [
                carbin.Vertex((p[0] + 0.05, p[1], p[2]), (0.5, 0.5), (0.5, 0.5), (1.0, 0.0, 0.0)),
                carbin.Vertex((p[0], p[1] + 0.01, p[2]), (0.25, 0.75), (0.25, 0.75), (0.0, 0.0, 0.0)),
            ]
            sec = carbin.Section(fam + "_min", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts)
            self.cabin[fam + "_min"] = sec

    def resolve(self, speed=None, tach=None):
        return fh4_needles.corrected_dials(
            self.archive, self.inputs, self.pivots, self.cabin, self.clips, speed_kmh=speed, tach_rpm=tach
        )

    def test_rotation_and_pivot_offset_match_gr2_hierarchy_across_sweep(self):
        orig_speed = self.cabin["speed_min"].lod0_vertices[0].position
        orig_tach = self.cabin["tach_min"].lod0_vertices[0].position
        inputs, pivots, cabin = self.resolve()
        # Inputs and original sections are not mutated.
        self.assertEqual(self.cabin["speed_min"].lod0_vertices[0].position, orig_speed)
        self.assertEqual(self.cabin["tach_min"].lod0_vertices[0].position, orig_tach)
        self.assertEqual(self.pivots["tach"], tuple((_BASIS @ self.parent @ self.tach_local)[:3, 3].tolist()))

        for fam, t in (("speed", 0.0), ("speed", 1.0), ("tach", 0.0), ("tach", 1.0)):
            bone_name = "bone" + fam.title()
            hand = self.rig.bones[bone_name]
            tr = self.clips[bone_name][1]
            expected_mat = _BASIS @ hand.parent_world @ tr.matrix(t) @ hand.inverse_world @ _BASIS
            axis, sweep, *_ = inputs[fam]
            v0 = cabin[fam + "_min"].lod0_vertices[0]
            orig_v = self.cabin[fam + "_min"].lod0_vertices[0]
            actual = fh4_needles.geometry.rotate_about(v0.position, pivots[fam], axis, sweep * t)
            expected = (expected_mat @ [*orig_v.position, 1.0])[:3]
            np.testing.assert_allclose(actual, expected, atol=1e-12)
            expected_nrm = expected_mat[:3, :3] @ orig_v.normal
            if t == 0.0:
                np.testing.assert_allclose(v0.normal, expected_nrm, atol=1e-12)
                self.assertEqual(v0.uv0, orig_v.uv0)
                # Degenerate zero normal stays zero without NaN.
                self.assertEqual(cabin[fam + "_min"].lod0_vertices[1].normal, (0.0, 0.0, 0.0))

    def test_opposing_parent_combines_axis_transport_and_start_pose(self):
        oblique = gr.transform((1.0, 2.0, 3.0), [np.sqrt(3), 0.0, 0.0, 1.0], np.eye(3))
        hand = self.rig.bones["boneSpeed"]
        hand.parent_world = oblique
        hand.inverse_world = np.linalg.inv(oblique @ hand.local)
        self.pivots["speed"] = tuple((_BASIS @ oblique @ hand.local)[:3, 3].tolist())
        p = self.pivots["speed"]
        self.cabin["speed_min"].lod0_vertices[0] = carbin.Vertex(
            (p[0] + 0.05, p[1], p[2]), (0.5, 0.5), (0.5, 0.5), (1.0, 0.0, 0.0)
        )
        inputs, pivots, cabin = self.resolve()
        axis, sweep, *_ = inputs["speed"]
        self.assertNotEqual(axis, self.inputs["speed"][0])
        tr = self.clips["boneSpeed"][1]
        v0 = cabin["speed_min"].lod0_vertices[0]
        orig_v = self.cabin["speed_min"].lod0_vertices[0]
        for t in (0.0, 1.0):
            expected = (_BASIS @ oblique @ tr.matrix(t) @ hand.inverse_world @ _BASIS @ [*orig_v.position, 1.0])[:3]
            actual = fh4_needles.geometry.rotate_about(v0.position, pivots["speed"], axis, sweep * t)
            np.testing.assert_allclose(actual, expected, atol=1e-12)

    def test_identity_start_pose_keeps_section_unchanged(self):
        # Set tach track position equal to local bind so D0 == I exactly.
        self.clips["boneTach"][1].position.controls = np.array([[-0.1, 0.2, 0.3]])
        _, pivots, cabin = self.resolve()
        self.assertIs(cabin["tach_min"], self.cabin["tach_min"])
        np.testing.assert_allclose(pivots["tach"], self.pivots["tach"], atol=1e-14)

    def test_start_pose_guards_isolate_bad_hand(self):
        # Mismatched Dash pivot vs scene bind rejects only speed, keeps tach start pose.
        self.pivots["speed"] = (9.0, 9.0, 9.0)
        with self.assertLogs(fh4_needles.__name__, level="WARNING") as logs:
            _, pivots, cabin = self.resolve()
        self.assertIn("hand pivot disagrees with scene bind", " ".join(logs.output))
        self.assertIs(cabin["speed_min"], self.cabin["speed_min"])
        self.assertEqual(pivots["speed"], (9.0, 9.0, 9.0))
        self.assertIsNot(cabin["tach_min"], self.cabin["tach_min"])

        # Corrupted inverse_world rejects only speed.
        self.pivots["speed"] = tuple((_BASIS @ self.parent @ self.speed_local)[:3, 3].tolist())
        self.rig.bones["boneSpeed"].inverse_world = np.eye(4)
        with self.assertLogs(fh4_needles.__name__, level="WARNING") as logs:
            _, _, cabin = self.resolve()
        self.assertIn("inconsistent scene inverse bind", " ".join(logs.output))
        self.assertIs(cabin["speed_min"], self.cabin["speed_min"])
        self.assertIsNot(cabin["tach_min"], self.cabin["tach_min"])

        # Non-rigid bone local scale rejects only speed.
        scaled = np.diag([2.0, 1.0, 1.0, 1.0])
        self.rig.bones["boneSpeed"].local = scaled
        self.rig.bones["boneSpeed"].inverse_world = np.linalg.inv(self.parent @ scaled)
        self.pivots["speed"] = tuple((_BASIS @ self.parent @ scaled)[:3, 3].tolist())
        with self.assertLogs(fh4_needles.__name__, level="WARNING") as logs:
            _, _, cabin = self.resolve()
        self.assertIn("non-rigid hand start pose", " ".join(logs.output))
        self.assertIs(cabin["speed_min"], self.cabin["speed_min"])

        # Moving pivot rejects only tach.
        self.clips["boneTach"][1].position = gr.Curve(
            1, np.array([0.0, 1.0]), np.array([[-0.09, 0.185, 0.305], [0.0, 0.0, 0.0]])
        )
        with self.assertLogs(fh4_needles.__name__, level="WARNING") as logs:
            _, _, cabin = self.resolve()
        self.assertIn("moving pivot or scaled hand", " ".join(logs.output))
        self.assertIs(cabin["tach_min"], self.cabin["tach_min"])

    def test_manual_override_preserves_hand_vertices_and_pivot(self):
        _, pivots, cabin = self.resolve(speed=260)
        self.assertIs(cabin["speed_min"], self.cabin["speed_min"])
        self.assertEqual(pivots["speed"], self.pivots["speed"])
        self.assertIsNot(cabin["tach_min"], self.cabin["tach_min"])
