"""Marker generation from synthetic meshes, including two bodies in one section."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from tests.test_exhaust import _body, _section, _tube
from tests.test_generated_lights import lamp, make_plan
from tests.test_upvh_writer import _model, _node, _tree

from dsfforza.convert import exhaust, exhaust_mounts, generated_lights, lights
from dsfforza.convert.forza2dsf import Placement
from dsfforza.formats import panel_animation, upvh
from dsfforza.formats.upvh_writer import Tree


def _blank():
    tree = _tree()
    body = tree.root.children[0]
    marker = body.children[-1]
    raw = bytearray(marker.record.raw)
    raw[44:46] = b"\x03\0"
    raw[60:62] = bytes(2)
    marker.record = replace(marker.record, raw=bytes(raw))
    body.children = [_node(17, 0, lights=bytes(64)), marker]
    for i, role in enumerate((136, 15), start=1):
        parent = _node(1, role, i, i, bodies=bytes(176))
        parent.collision = _model(1)
        body.children.append(parent)
    body.children.append(_node(3, 73, markers=b"c" * 32))
    return tree


class _Damage:
    car = None

    def __init__(self):
        self.calls = []
        self.labels = {}

    def assignment(self, _body, lod):
        self.calls.append(lod)
        return self.labels[lod]

    @staticmethod
    def bound(pair):
        return pair


class Mounts(TestCase):
    def setUp(self):
        self.place = Placement(0, 0)
        tubes = [tri for x in (0.6, 0.4, -0.4, -0.6) for tri in _tube((x, 0.2), 0.04, 1.6, 2.1)]
        section = _section("exhausta", tubes)
        fine = section.subsections[0]
        coarse = replace(fine, lod=3)
        section.subsections.append(coarse)
        self.body = [_body(), section]
        self.damage = _Damage()
        for sub in (fine, coarse):
            self.damage.labels[sub.lod] = {
                (id(sub), k): (1, 1) if k < len(tubes) // 2 else (2, 2) for k in range(len(tubes))
            }
        self.data = _blank().encode()
        self.tips = exhaust.find_tips(self.body, self.place)
        self.assertEqual(len(self.tips), 4)

    def build(self, data=None):
        with patch.object(exhaust_mounts, "_combustion", return_value=True):
            return exhaust.patch_upvh(
                data or self.data, self.tips, body=self.body, place=self.place, damage=self.damage, lods=(3, 3, 1)
            )

    def test_four_tips_shared_section_and_shifted_parent(self):
        out, report = self.build()
        self.assertEqual(self.damage.calls, [1, 3])
        self.assertEqual([p["role"] for p in report["parents"]], [136, 136, 15, 15])
        self.assertEqual([p["model"] for p in report["parents"]], [1, 1, 2, 2])
        markers = exhaust.host_markers(out)
        self.assertEqual([m.parent for m in markers], [4, 4, 7, 7])
        self.assertEqual([round(m.position[0], 2) for m in markers], [-0.6, -0.4, 0.4, 0.6])
        before, after = upvh.parse(self.data), upvh.parse(out)
        self.assertEqual(before.table("lights"), after.table("lights"))
        self.assertEqual(before.table("bodies"), after.table("bodies"))
        self.assertEqual(self.data[before.pdl_offset :], out[after.pdl_offset :])
        self.assertEqual(after.table("markers")[::5], before.table("markers"))
        for m in markers:
            self.assertEqual(after.records[m.record].raw[68:], bytes(range(12)))
            self.assertEqual(after.records[m.parent].raw[12:16], b"\x04\0\0\0")
        skipped = bytearray(out)
        skipped[upvh.HEADER_SIZE + 4 * upvh.RECORD_SIZE + 12] = 0
        self.assertEqual(set(range(len(after.records))) - set(exhaust_mounts._reachable(upvh.parse(skipped))), {5, 6})
        self.assertEqual(Tree.decode(out).encode(preserve_indices=True), out)

    def test_keep_whole_car_on_conflict_or_missing_triangle(self):
        for lod in (1, 3):
            labels = self.damage.labels[lod]
            key = next(iter(labels))
            labels[key] = (2, 2)
            self.assertEqual(self.build()[0], self.data)
            del labels[key]
            self.assertEqual(self.build()[0], self.data)
            labels[key] = (1, 1)
        self.tips.reverse()
        self.assertEqual(self.build()[0], self.data)

    def test_lights_shift_both_parents_and_keep_six_key_track(self):
        tree = _blank()
        body = tree.root.children[0]
        body.children.append(_node(1, 124, 3, 3, hinges=bytes(48)))
        keys = tuple(panel_animation.Key(0, i, 0, i) for i in range(4))
        track = panel_animation.Track(1, keys, keys[:2], b"opaque")
        data = panel_animation.write(tree.encode(), panel_animation.Animation((track,), {7: range(1)}))
        out, report = self.build(data)
        self.assertEqual(panel_animation.read(out).bindings, {11: range(1)})
        chassis = generated_lights.identity(upvh.parse(out).records[1])
        plan = make_plan([lamp(lights.POSITION, i) for i in range(3)])
        entries = generated_lights.allocate(plan, dict.fromkeys(plan.lamps, chassis))
        final = generated_lights.rebuild(out, entries)
        self.assertEqual(generated_lights.refresh_flags(final), final)
        self.assertEqual(upvh.parse(final).table("markers"), upvh.parse(out).table("markers"))
        self.assertEqual(panel_animation.read(final), panel_animation.Animation((track,), {13: range(1)}))
        h = upvh.parse(final)
        markers = exhaust.host_markers(final)
        self.assertEqual([m.parent for m in markers], [6, 6, 9, 9])
        for m, row in zip(markers, report["parents"], strict=True):
            r = h.records[m.parent]
            self.assertIn(m.record, exhaust_mounts._reachable(h))
            self.assertEqual(row, {"uid": r.uid.hex(), "role": r.role, "slot": r.slot, "model": r.model})

    def test_reject_tail_disagreement_or_missing_body(self):
        tree = _blank()
        parent = tree.root.children[0]
        other = parent.children[-1]
        original = other.record
        other.record = replace(original, raw=original.raw[:68] + bytes(12))
        data = tree.encode()
        self.assertEqual(self.build(data)[0], data)
        other.record = original
        parent.children[2].entries.clear()
        data = tree.encode()
        self.assertEqual(self.build(data)[0], data)

    def test_preserve_controls(self):
        self.assertEqual(exhaust.patch_upvh(self.data, self.tips)[0], self.data)
        with patch.object(exhaust_mounts, "_combustion", return_value=False):
            self.assertEqual(
                exhaust_mounts.add(self.data, self.tips, self.body, self.place, self.damage, [1])[0], self.data
            )
        self.tips.append(self.tips[0])
        self.assertEqual(self.build()[0], self.data)
        self.assertFalse(self.damage.calls)
