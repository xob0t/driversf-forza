"""Synthetic AWHF trees. No game files needed."""

import struct
import unittest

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
    return Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root, b"")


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
        tree.animation = bytes(range(240))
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
        self.assertEqual(h.counts["anim"], 12)
        self.assertEqual(h.records[6].raw[40:42], b"\x01\x02")
        self.assertEqual(b"".join(h.table("anim")), tree.animation)
        tree.animation = tree.animation[:160]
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
