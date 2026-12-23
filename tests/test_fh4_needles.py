"""Synthetic parent frames and gauge groups. No game data needed."""

import io
import struct
import unittest
import zipfile
from unittest.mock import patch

import numpy as np

from dsfforza.convert import fh4, fh4_needles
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
            patch.object(fh4, "ClipData", return_value=clip) as decode,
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
