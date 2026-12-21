"""Synthetic checks for the two disposable pop-up headlamp probes."""

import math
import struct
import unittest
from types import SimpleNamespace

import numpy as np
from tools.re import popup_playback, popup_poses, popup_sources, popup_variants

from dsfforza.formats import carbin, forza_animation, forza_gr2, panel_animation, upvh


def test_alternatives_are_per_lod_and_case_insensitive():
    origin = (0.0, 0.0, 0.0)
    sections = [carbin.Section(n, origin, origin, origin) for n in ("headlightLDown", "headlightLUp", "headlightRup")]
    sections[0].subsections.append(carbin.SubSection("paint", 1, 4, (), [0, 1, 2]))
    sections[1].subsections.append(carbin.SubSection("lens", 5, 4, (), [0, 1, 2, 3, 4, 5]))
    ((a, b),) = popup_sources.pairs(sections)
    assert popup_sources.counts(a) == {1: 1}
    assert popup_sources.counts(b) == {5: 2}


def test_variant_mask_permutation():
    data = bytearray(upvh.HEADER_SIZE + 7 * upvh.RECORD_SIZE)
    struct.pack_into("<4s12xI", data, 0, b"AWHF", 7)

    def offset(i):
        return upvh.HEADER_SIZE + i * upvh.RECORD_SIZE

    for i in range(4):
        struct.pack_into("<2H", data, offset(i) + 8, 5, 0x100 + i)
    for i, kind in enumerate((1, 7, 17), 4):
        struct.pack_into("<H", data, offset(i) + 8, kind)
        struct.pack_into("<H", data, offset(i) + 0x32, 0xFFF9)
    swapped = popup_variants.swap_variants(bytes(data))
    records = upvh.parse(swapped).records
    assert [r.role for r in records[:4]] == [0x101, 0x100, 0x103, 0x102]
    assert [struct.unpack_from("<H", r.raw, 0x32)[0] for r in records[4:]] == [0xFFF6, 0xFFF6, 0xFFF9]
    assert popup_variants.swap_variants(swapped) == data


def test_exclusive_transform_required_across_lods():
    sections = {"1": {"a": {"1,3 lamp": 2}, "b": {"2,4 lamp": 5}}}
    assert popup_playback.owners(sections, ["a", "b"]) == {"a": (1, 3), "b": (2, 4)}
    assert not popup_playback.owners(sections, ["a", "a"])
    sections["5"] = {"glass": {"2,6 glass": 1}}
    assert not popup_playback.owners(sections, ["a", "b"])
    sections["5"] = {"a": {"3,8 other": 4}}
    assert not popup_playback.owners(sections, ["a", "b"])


class PlaybackTest(unittest.TestCase):
    def test_renderer_only_recognizes_a_complete_probe_pair(self):
        data = bytearray(upvh.HEADER_SIZE + 2 * upvh.RECORD_SIZE)
        struct.pack_into("<4s8x2I", data, 0, b"AWHF", 26, 2)
        keys = (panel_animation.Key(0, 0, 0, 0), panel_animation.Key(1, 0, 0, 1))
        track = panel_animation.Track(1, keys, keys, b"opaque")
        pair = panel_animation.Animation((track, track), {0: range(1), 1: range(1, 2)})
        raw = bytearray(panel_animation.write(bytes(data), pair))
        at = upvh.parse(raw).offsets["anim_descriptors"]
        self.assertIsNone(popup_poses.read_fixture(raw))
        raw[at : at + 2] = b"HL"
        self.assertIsNone(popup_poses.read_fixture(raw))
        raw[at + 16 : at + 18] = b"HL"
        self.assertEqual(popup_poses.read_fixture(raw)[1], pair)
        self.assertEqual(
            [t.kind for t in panel_animation.read(raw).tracks],
            [panel_animation.POPUP_HEADLAMP, panel_animation.POPUP_HEADLAMP],
        )

    def test_trigger_is_bound_to_headlights(self):
        events = forza_animation.read_events(b"""
        <CarAnimationEvents><Part DefaultState="Closed"><State Name="Closed">
        <Trigger AnimationName="lightsdown_to_lightsup"><Condition InputType="Headlight"/></Trigger>
        </State></Part></CarAnimationEvents>""")
        clip = forza_animation.Clip("lightsdown_to_lightsup", "headlight", 0, 1, True)
        src = SimpleNamespace(clips=[clip], events=events, animation=SimpleNamespace(duration=1))
        self.assertEqual(popup_playback.opening(src), clip)
        events[0].children[0].children[0].children[0].attributes["inputtype"] = "SpeedMPH"
        with self.assertRaises(ValueError):
            popup_playback.opening(src)

    def test_rotated_pivot_and_translation(self):
        axis = np.array([1.0, 2.0, 3.0]) / math.sqrt(14)
        pivot = np.array([0.3, 0.4, -1.2])
        matrix = forza_gr2.transform([0.1, -0.2, 0.3], [*(axis * math.sin(0.6)), math.cos(0.6)], np.eye(3))
        template = panel_animation.Track(1, (), (), b"opaque")
        track = popup_playback.motion(matrix, pivot, template)
        flip = np.diag([-1, 1, -1])
        shift, rot = track.pose(1 / 120)
        np.testing.assert_allclose(popup_poses.matrix(np.array(rot)), flip @ matrix[:3, :3] @ flip)
        np.testing.assert_array_equal(popup_poses.matrix(np.zeros(3)), np.eye(3))
        np.testing.assert_allclose(rot, 1.2 * flip @ axis)
        np.testing.assert_allclose(shift, flip @ (matrix[:3, :3] @ pivot + matrix[:3, 3] - pivot))
        self.assertEqual(track.pose(0), ((0, 0, 0), (0, 0, 0)))
        with self.assertRaises(ValueError):
            popup_playback.rotation_vector(np.diag([1, -1, -1]))
