"""Synthetic AWHF trees. No game files needed."""

import struct
import unittest

from dsfforza.formats import panel_animation as pa
from dsfforza.formats import upvh
from dsfforza.formats.upvh_writer import Node, Tree


def _node(kind, role, slot=-1, model=-1, *, tracks=(-1, 0), **entries):
    header = bytearray(96)
    struct.pack_into("<4s8xII", header, 0, b"AWHF", 26, 1)
    raw = bytearray(b"\xff" * 80)
    raw[12:20] = bytes(8)
    raw[68:] = bytes(range(12))  # unknown words survive a rebuild
    struct.pack_into("<HH", raw, 8, kind, role)
    struct.pack_into("<bBh", raw, 40, *tracks, model)
    struct.pack_into("<h", raw, 52, slot)
    if kind in (1, 2):
        raw[:8] = b"abcd1234"
    return Node(upvh.parse(bytes(header + raw)).records[0], entries)


def _model(n):
    return struct.pack("<IIfI", 16 + 96 * n, 96 * n, 1.25, n) + bytes(96 * n)


def _tree():
    root = _node(4, 0)
    root.collision = _model(3)
    body = _node(1, 38, 0, 0, bodies=bytes(176))
    door = _node(1, 32, 1, 1, hinges=b"d" * 48)
    door.collision = _model(1)
    mirror = _node(1, 41, 2, 2, mirrors=bytes(16))
    mirror.children.append(_node(3, 73, markers=b"a" * 32))
    door.children.append(mirror)
    body.children = [door, _node(3, 92, markers=b"b" * 32)]
    root.children = [body]
    return Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root)


class Writer(unittest.TestCase):
    def test_remount_recomputes_door_flag_and_pops(self):
        data = _tree().encode()
        before = upvh.parse(data)
        self.assertEqual(upvh.read_tree_fields(before.records[2].raw), (1, 0, 1))
        self.assertEqual(upvh.read_tree_fields(before.records[4].raw), (0, 1, 1))
        tree = Tree.decode(data)
        body = tree.root.children[0]
        body.children.insert(1, body.children[0].children.pop())
        after = upvh.parse(tree.encode())
        self.assertEqual(upvh.parents(after), [None, 0, 1, 1, 3, 1])
        self.assertEqual(upvh.read_tree_fields(after.records[2].raw), (0, 1, 1))
        self.assertEqual(upvh.read_tree_fields(after.records[4].raw), (0, 0, 0))
        self.assertEqual(after.records[3].raw[68:], bytes(range(12)))
        broken = bytearray(after.data)
        broken[96 + 2 * 80 + 12] |= 1
        with self.assertRaisesRegex(ValueError, "stale tree"):
            Tree.decode(bytes(broken))

    def test_permuted_tables_and_selective_reindex(self):
        tree = Tree.decode(_tree().encode())
        body = tree.root.children[0]
        body.children.reverse()
        data = tree.encode(preserve_indices=True)
        self.assertEqual(Tree.decode(data).encode(preserve_indices=True), data)
        self.assertEqual(upvh.parse(data).table("markers"), [b"a" * 32, b"b" * 32])
        body.children.insert(0, _node(17, 0, lights=bytes(64)))
        after = upvh.parse(tree.encode(reindex={"lights"}))
        self.assertEqual(after.table("markers"), upvh.parse(data).table("markers"))
        self.assertEqual(after.records[2].light, 0)
        self.assertEqual(upvh.parse(tree.encode()).table("markers"), [b"b" * 32, b"a" * 32])
        body.children.append(_node(17, 0, lights=bytes(64)))
        with self.assertRaisesRegex(ValueError, "order"):
            tree.encode()

    def test_pdl_offsets_and_unreferenced_tail(self):
        tree = _tree()
        tree.trailing_models = (_model(4),)
        tree = Tree.decode(tree.encode())
        tree.root.children[0].children[0].collision = _model(2)
        data = tree.encode()
        h = upvh.parse(data)
        self.assertEqual(h.records[0].collision, len(_model(2)))
        self.assertEqual(h.records[2].collision, 0)
        self.assertEqual(data[h.pdl_offset + 16 :], _model(2) + _model(3) + _model(4))
        self.assertEqual(struct.unpack_from("<4I", data, h.pdl_offset), (1, 3, h.pdl_size - 16, 16))
        self.assertEqual(Tree.decode(data).encode(), data)
        broken = bytearray(data)
        broken[96 + 32] += 1
        with self.assertRaisesRegex(ValueError, "offset"):
            Tree.decode(bytes(broken))
        tree.root.collision = _model(1)[:-1]
        with self.assertRaisesRegex(ValueError, "length"):
            tree.encode()

    def test_shared_parts_and_unbound_animation(self):
        tree = _tree()
        tree.anim_descriptors = bytes(range(48))
        tree.anim_keys = bytes(range(48, 240))
        tree.header = tree.header[:0x30] + b"XY" + tree.header[0x32:]
        body = tree.root.children[0]
        body.children.append(_node(1, 124, -1, 2, tracks=(1, 2)))
        for role in (27, 28):
            body.children.append(_node(2, role, 0, 0, wheels=bytes(32)))
        data = tree.encode()
        self.assertEqual(Tree.decode(data).encode(), data)
        h = upvh.parse(data)
        self.assertEqual(h.records[-1].uid, h.records[-2].uid)
        self.assertEqual(h.records[-1].uid, b"1234abcd")
        self.assertEqual([r.raw[12] & 2 for r in h.records], [2, 2, 0, 0, 0, 0, 0, 0, 0])
        self.assertEqual(h.counts["anim_keys"], 12)
        self.assertEqual(data[0x2E:0x32], b"\x03\x00XY")
        self.assertEqual(h.records[6].raw[40:42], b"\x01\x02")
        self.assertEqual(b"".join(h.table("anim_keys")), tree.anim_keys)
        self.assertEqual(b"".join(h.table("anim_descriptors")), tree.anim_descriptors)
        tree.anim_descriptors = tree.anim_descriptors[:32]
        with self.assertRaisesRegex(ValueError, "animation range"):
            tree.encode()

    def test_four_plus_two_keys_bound_and_disabled(self):
        tree = _tree()
        tree.root.children[0].children.insert(0, _node(17, 0, lights=bytes(64)))
        data = tree.encode()
        keys = tuple(pa.Key(0, i, 0, i) for i in range(4))
        track = pa.Track(1, keys, keys[:2], b"opaque")
        start = upvh.parse(data).offsets["lights"]
        for bindings in ({3: range(1)}, {}):
            animation = pa.Animation((track,), bindings)
            result = pa.write(data, animation)
            h = upvh.parse(result)
            self.assertEqual((h.counts["anim_descriptors"], h.counts["anim_keys"]), (1, 6))
            self.assertEqual(h.offsets["anim_keys"], start + 16)
            self.assertEqual(h.offsets["lights"], start + 7 * 16)
            self.assertEqual(result[start + 7 * 16 :], data[start:])
            self.assertEqual(Tree.decode(result).encode(), result)
            self.assertEqual(pa.read(result), animation)
            self.assertEqual(pa.write(result, pa.Animation((), {})), data)

    def test_independent_u16_counts_and_limits(self):
        tree = _tree()
        tree.anim_descriptors = bytes(256 * 16)
        tree.anim_keys = bytes(1025 * 16)
        data = tree.encode()
        self.assertEqual(Tree.decode(data).encode(), data)
        for name in ("anim_keys", "anim_descriptors"):
            for invalid in (bytes(15), bytes(65536 * 16)):
                tree = _tree()
                setattr(tree, name, invalid)
                with self.assertRaisesRegex(ValueError, name):
                    tree.encode()

    def test_last_dispatchable_descriptor(self):
        tree = _tree()
        tree.anim_descriptors = bytes(256 * 16)
        tree.anim_keys = bytes(1024 * 16)
        body = tree.root.children[0]
        body.children.append(_node(1, 124, 3, 3, tracks=(127, 128)))
        self.assertEqual(Tree.decode(tree.encode()).anim_descriptors, tree.anim_descriptors)
        body.children[-1] = _node(1, 124, 3, 3, tracks=(127, 129))
        with self.assertRaisesRegex(ValueError, "animation range"):
            tree.encode()

    def test_limits_and_order(self):
        tree = _tree()
        body = tree.root.children[0]
        for i in range(3, 64):
            body.children.append(_node(1, 0, i if i < 32 else -1, i))
        body.children.extend(_node(3, 77, markers=bytes(32)) for _ in range(4))
        Tree.decode(tree.encode())
        for extra in (
            _node(1, 0, 32, 63),
            _node(1, 0, -1, 64),
            _node(3, 77, markers=bytes(32)),
            _node(1, 0, -1, 1),
            _node(1, 0, 3, 63),
            body,
        ):
            body.children.append(extra)
            with self.assertRaises(ValueError):
                tree.encode()
            body.children.pop()

    def test_bad_subtrees_and_indices(self):
        data = _tree().encode()
        for offset, value in ((96 + 80 + 20, 0), (96 + 160 + 20, 5), (96 + 4 * 80 + 26, 1)):
            broken = bytearray(data)
            broken[offset] = value
            with self.assertRaises(ValueError):
                Tree.decode(bytes(broken))

    def test_headlight_exception_is_import_only(self):
        tree = _tree()
        outer = _node(1, 51, 3, 3)
        outer.children.append(_node(1, 51, 4, 4))
        tree.root.children[0].children.append(outer)
        raw = bytearray(tree.encode())
        self.assertEqual(raw[96 + 6 * 80 + 24], 0)
        raw[96 + 6 * 80 + 24] = 1
        decoded = Tree.decode(bytes(raw))
        self.assertEqual(decoded.encode(), raw)
        decoded.root.children[0].children[-1].children.clear()
        with self.assertRaisesRegex(ValueError, "headlight pop"):
            decoded.encode()


class SourceReplay(unittest.TestCase):
    def test_missing_marker_needs_unique_section_pair_and_body(self):
        from tools.re import upvh_survey

        from dsfforza.convert.exhaust import Tip

        tree = _tree()
        body = tree.root.children[0]
        tips = [Tip((0, 0, -2), (0, 0, -1), (0.1, 0.1))]
        named = [("exhausta", tips)]
        sections = {"1": {"exhausta": {"0,0 chassis": 5}}}
        resolve = upvh_survey._new_parents
        self.assertEqual(resolve(tree, named, tips, sections), [body])
        self.assertEqual(resolve(tree, named * 2, tips, sections), "no unique section")
        self.assertEqual(resolve(tree, named, tips, {"1": {}}), "no unique damage pair")
        mixed = {**sections, "3": {"exhausta": {"1,1 door": 2}}}
        self.assertEqual(resolve(tree, named, tips, mixed), "no unique damage pair")
        body.children.insert(0, _node(1, 0, -1, 0))
        self.assertEqual(resolve(tree, named, tips, sections), "no unique body")
        body.children.pop(0)
        body.entries.clear()
        self.assertEqual(resolve(tree, named, tips, sections), "no unique body")

    def test_shared_wheel_uses_front_size_for_both_cylinders(self):
        from tools.re import upvh_survey

        from dsfforza.convert.forza2dsf.car import CarDims

        template = bytearray(_model(1))
        struct.pack_into("<I", template, 84, 0x901)
        dims = CarDims(2.5, 0, 1.75, 0.25, 0.25, "test")
        tyres = {"front": (0.5, 0.25), "rear": (0.75, 0.375)}
        for split in (False, True):
            tree = _tree()
            for role in (28, 27, 30, 29):
                wheel = _node(2, role, 0, 0, wheels=bytes(32), hinges=bytes(48))
                wheel.collision = bytes(template)
                tree.root.children[0].children.append(wheel)
            upvh_survey._axles(tree, dims, tyres, {}, split=split)
            data = upvh_survey._wheel_data(Tree.decode(tree.encode()))
            for role, (hub, hinge, model) in data.items():
                self.assertEqual(hub[:12], hinge[:12])
                diameter, width = tyres["rear" if split and role in (29, 30) else "front"]
                self.assertEqual(struct.unpack_from("<3f", model, 96), (width / 2, diameter / 2, 0))
                x, _, z = struct.unpack_from("<3f", hub)
                self.assertEqual(x, (1.75 - width) / 2 * (1 if role in (27, 29) else -1))
                self.assertEqual(z, 1.25 if role in (27, 28) else -1.25)

    def test_new_exhaust_leaves_and_ambiguous_parents(self):
        from tools.re import upvh_survey

        from dsfforza.convert.exhaust import Tip

        tree = _tree()
        body = tree.root.children[0]
        body.children.append(_node(3, 77, markers=bytes(32)))
        tips = [Tip((x, 0, -2), (0, 0, -1), (0.1, 0.1)) for x in (-0.5, 0.5)]
        self.assertEqual(upvh_survey._exhausts(tree, tips), "generated")
        result = Tree.decode(tree.encode())
        markers = upvh_survey._markers(result)
        self.assertEqual([struct.unpack_from("<4f", m) for _, _, m in markers], [(*t.centre, 1) for t in tips])
        self.assertEqual([role for _, role, _ in markers], [38, 38])
        body.children[0].children.append(body.children.pop())
        before = tree.encode()
        self.assertEqual(upvh_survey._exhausts(tree, tips[:1]), "multiple parents")
        self.assertEqual(tree.encode(), before)
