"""Synthetic BitKnit2 streams and a three-bone FH4 scene, built without assets."""

import struct
import unittest
import zlib

import numpy as np

from dsfforza.formats import bitknit2, fh4_skeleton

_MARK = b"\xb1\x75"
# Synthetic command sequences encoded backwards from A = B = 65536.
# 'A', delta 1, distance 2 inserted then promoted, 7*8192 + 8190 matched bytes.
_AB = bytes.fromhex("ff072da541ffeb00f31faf02e0ff35130100ffffe0ff2e039a81ff7fe0ff28030180ff7fde0f1000")
# Two zero deltas followed by a four-byte rank-0 match in the next quantum.
_MORE = bytes.fromhex("02002d00a0495000347d")


class TestBitKnit2(unittest.TestCase):
    def test_rank_model_adaptation(self):
        model = bitknit2._Model(40)
        for _ in range(1023):
            model.decode(65536)  # zero residue, always rank zero
        self.assertEqual(model.table[1], 32768 // 40)
        model.decode(65536)
        # The last observation receives the remainder plus one. Average
        # the old CDF with the new one, which starts with one per symbol.
        for i in range(1, 41):
            self.assertEqual(model.table[i], (32768 * i // 40 + i + 32768 - 40 + 1) // 2)

    def test_quantum_boundaries(self):
        raw = b"\0\0" + b"C" * 65536
        for first, expected in ((_AB, b"AB" * 32768), (raw, b"C" * 65536)):
            self.assertEqual(bitknit2.decompress(_MARK + first, 65536), expected)
            self.assertEqual(bitknit2.decompress(_MARK + first + _MORE, 65542), expected + expected[-6:])
            self.assertEqual(bitknit2.decompress(_MARK + first + b"\0\0XY", 65538), expected + b"XY")

    def test_delta_and_cache(self):
        # 'A', +1, new distance 2 length 2, rank 6 length 4, +2, +1.
        coded = _MARK + bytes.fromhex("0800da005206a900487c6f943701")
        self.assertEqual(bitknit2.decompress(coded, 10), b"ABABABABCC")
        self.assertEqual(bitknit2.decompress(_MARK + b"\0\0AB\0\0", 2), b"AB")

    def test_match_straddles_quantum(self):
        # Change the last length from 8190 to 8192. The next command
        # starts at 65538 and must retain the distance-2 predictor.
        longer = _AB[:-4] + bytes.fromhex("e00f1000")
        self.assertEqual(bitknit2.decompress(_MARK + longer + _MORE, 65544), b"AB" * 32772)
        with self.assertRaises(ValueError):
            bitknit2.decompress(_MARK + longer, 65536)

    def test_invalid_streams(self):
        for stream, size in (
            (b"\0\0\0\0AB", 2),
            (_MARK + b"\0\0A", 2),
            (_MARK + b"\0\0AB", 4),
            (_MARK + b"\0\0ABXX", 2),
            (_MARK + _AB, 65534),
            (_MARK + _AB, 65538),
            (_MARK + _AB + _MORE, 65540),
            (_MARK + bytes.fromhex("9f27dc5a41c0f07c"), 4),  # distance 2 after only 'A'
            (_MARK + bytes.fromhex("100088004101bd00"), 2),  # bad terminal states
            (_MARK, bitknit2.MAX_SIZE + 2),
            (_MARK, 0),
            (_MARK, 1),
        ):
            with self.subTest(size=size), self.assertRaises(ValueError):
                bitknit2.decompress(stream, size)
        for cut in range(0, len(_AB), 2):
            with self.assertRaises(ValueError):
                bitknit2.decompress(_MARK + _AB[:cut], 65536)


def _write(buf, pos, fmt, *values):
    struct.pack_into("<" + fmt, buf, pos, *values)


def _crc(blob):
    _write(blob, 40, "I", zlib.crc32(blob[104:]))
    return bytes(blob)


def _scene():
    # FileInfo, ArtToolInfo, two reference slots, Skeleton, Model and three Bones.
    data = bytearray(148 + 88 + 16 + 40 + 112 + 3 * 164)
    schema = bytearray()
    links = {0: (0, 148), 52: (0, 236), 100: (0, 244), 236: (0, 252), 244: (0, 292), 264: (0, 404), 300: (0, 252)}
    types = {}

    def string(name):
        start = len(data)
        data.extend(name.encode("ascii") + b"\0")
        data.extend(bytes(-len(data) % 4))
        return 0, start

    def definition(fields, **refs):
        start = len(schema)
        for field in fields.split():
            name, kind, *width = field.split("/")
            pos = len(schema)
            types[pos + 4] = string(name)
            if int(kind) in (2, 3, 4):
                types[pos + 12] = (6, refs.get(name, 0))
            schema.extend(struct.pack("<I16xI20x", int(kind), int(width[0]) if width else 0))
        schema.extend(bytes(44))
        return start

    bone = definition("Name/8 ParentIndex/19 Transform/9 InverseWorldTransform/10/16 LODError/10 ExtendedData/5")
    sk = definition("Name/8 Bones/3 LODType/19 ExtendedData/5", Bones=bone)
    model = definition("Name/8 Skeleton/2 InitialPlacement/9 MeshBindings/3 ExtendedData/5", Skeleton=sk)
    art = definition(
        "FromArtToolName/8 ArtToolMajorRevision/19 ArtToolMinorRevision/19 ArtToolPointerSize/19 "
        "UnitsPerMeter/10 Origin/10/3 RightVector/10/3 UpVector/10/3 BackVector/10/3 ExtendedData/5"
    )
    root = definition(
        "ArtToolInfo/2 ExporterInfo/2 FromFileName/8 Textures/4 Materials/4 Skeletons/4 VertexDatas/4 "
        "TriTopologies/4 Meshes/4 Models/4 TrackGroups/4 Animations/4 ExtendedData/5",
        ArtToolInfo=art,
        Skeletons=sk,
        Models=model,
    )
    _write(data, 168, "13f", 1, 0, 0, 0, *np.diag([1, 1, -1]).flat)
    for pos, count in ((48, 1), (96, 1), (260, 3)):
        _write(data, pos, "I", count)
    links[252] = links[292] = links[404] = string("GrannyRootBone")
    links[568] = string("spindle")
    links[732] = string("hand")
    _write(data, 312, "16f", 0, 0, 0, 0, 0, 0, 1, *np.eye(3).flat)
    # Root translation (1, 0, 0), a quarter turn about Z, then a local step of 2 along X.
    world = np.eye(4)
    world[0, 3] = 1
    _write(data, 412, "iI16f16f", -1, 1, 1, 0, 0, 0, 0, 0, 1, *np.eye(3).flat, *np.linalg.inv(world).T.flat)
    world[:2, :2] = [[0, -1], [1, 0]]
    _write(data, 576, "iI16f16f", 0, 2, 0, 0, 0, 0, 0, 1, 1, *np.eye(3).flat, *np.linalg.inv(world).T.flat)
    world[1, 3] = 2
    _write(data, 740, "iI16f16f", 1, 1, 2, 0, 0, 0, 0, 0, 1, *np.eye(3).flat, *np.linalg.inv(world).T.flat)
    return data, links, schema, types, root


def _file(data, links, schema, types, root):
    blob = bytearray(456)
    blob[:16] = bytes.fromhex("e59b495e6f631f141e13eba990beedc4")
    _write(blob, 16, "I", 456)
    sections = ((0, data, links), (6, schema, types))
    for i, payload, _ in sections:
        size = len(payload)
        _write(blob, 104 + 44 * i, "7I", 4, len(blob), size + 4, size, 4, size, size)
        blob.extend(_MARK + b"\0\0" + payload)
    for i, _, table in sections:
        raw = _MARK + b"\0\0" + b"".join(struct.pack("<III", k, *v) for k, v in table.items())
        _write(blob, 104 + 44 * i + 28, "3I", len(blob), len(table), len(blob) + 4 + len(raw))
        blob.extend(struct.pack("<I", len(raw)) + raw)
    _write(blob, 32, "10I", 7, len(blob), 0, 72, 8, 6, root, 0, 0, 0x80000039)
    return _crc(blob)


class TestScene(unittest.TestCase):
    def test_lookup(self):
        s = fh4_skeleton.read_skeleton(_file(*_scene()))
        self.assertEqual(s.name, "GrannyRootBone")
        np.testing.assert_array_equal(s.basis, np.diag([1, 1, -1, 1]))
        np.testing.assert_array_equal(s.placement, np.eye(4))
        self.assertIsNone(s.bones[s.name].parent)
        np.testing.assert_array_equal(s.bones[s.name].parent_world, np.eye(4))
        hand = s.bones["hand"]
        self.assertEqual(hand.parent, "spindle")
        np.testing.assert_allclose(
            hand.parent_world, [[0, -1, 0, 1], [1, 0, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], atol=1e-14
        )
        np.testing.assert_array_equal(hand.local[:3, 3], [2, 0, 0])
        np.testing.assert_array_equal(hand.inverse_world[:3, 3], [-2, 1, 0])
        np.testing.assert_allclose(hand.parent_world @ hand.local @ hand.inverse_world, np.eye(4), atol=1e-14)

    def test_layout(self):
        clean = _file(*_scene())
        for blob in (clean[:455], clean[:-2], clean[:-1] + b"X", clean + b"XX"):
            with self.assertRaises(ValueError):
                fh4_skeleton.read_skeleton(blob)
        for pos, value in (
            (0, 0),
            (16, 0),
            (32, 6),
            (52, 0),
            (56, 44),
            (68, 0x80000033),
            (104, 2),
            (108, 460),
            (116, 1 << 30),
            (132, 456),
            (136, 1 << 30),
            (140, 0),
            (144, 1),
            (160, 4),
            (456, 0),
        ):
            blob = bytearray(clean)
            _write(blob, pos, "I", value)
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                fh4_skeleton.read_skeleton(_crc(blob))

    def test_fixups(self):
        clean = _file(*_scene())
        (rel,) = struct.unpack_from("<I", clean, 132)
        # Corrupt the byte count, then duplicate the first source in the raw stream.
        for pos, value in ((rel, 0xFFFFFFFF), (rel + 8 + 12, 0)):
            blob = bytearray(clean)
            _write(blob, pos, "I", value)
            with self.assertRaises(ValueError):
                fh4_skeleton.read_skeleton(_crc(blob))
        for field, target in (
            (4, (0, 4)),
            (2, (0, 4)),
            (1 << 20, (0, 4)),
            (52, (1, 0)),
            (52, (6, 4)),
            (52, (0, 1)),
            (52, (0, 1 << 20)),
            (300, (0, 292)),
            (404, (0, 0)),
            (732, (0, 0)),
            (732, (6, 0)),
        ):
            data, links, schema, types, root = _scene()
            links[field] = target
            with self.subTest(field=field, target=target), self.assertRaises(ValueError):
                fh4_skeleton.read_skeleton(_file(data, links, schema, types, root))
        items = _scene()
        del items[1][732]
        with self.assertRaises(ValueError):
            fh4_skeleton.read_skeleton(_file(*items))

    def test_schema(self):
        for pos, value in ((0, 19), (3 * 44 + 20, 15), (6 * 44, 1)):
            items = _scene()
            _write(items[2], pos, "I", value)
            with self.assertRaises(ValueError):
                fh4_skeleton.read_skeleton(_file(*items))
        items = _scene()
        items[3][items[4] + 12] = (6, 0)
        with self.assertRaises(ValueError):
            fh4_skeleton.read_skeleton(_file(*items))

    def test_names(self):
        for replacement in (b"\xff", b"X" * 1025 + b"\0", b"no terminator"):
            data, links, schema, types, root = _scene()
            links[732] = (0, len(data))
            data.extend(replacement)
            data.extend(b"X" * (-len(data) % 4))
            with self.assertRaises(ValueError):
                fh4_skeleton.read_skeleton(_file(data, links, schema, types, root))

    def test_hierarchy(self):
        for pos, fmt, value in (
            (48, "I", 2),
            (96, "I", 0),
            (260, "I", 0xFFFFFFFF),
            (168, "f", 0),
            (312, "f", 1),
            (412, "i", 0),
            (576, "i", -1),
            (576, "i", 2),
            (740, "i", 2),
            (744, "I", 8),
            (748, "f", float("nan")),
            (772, "f", 0),
            (776, "f", 0),
            (812, "f", float("inf")),
            (872, "f", 0),
        ):
            items = _scene()
            _write(items[0], pos, fmt, value)
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                fh4_skeleton.read_skeleton(_file(*items))
        items = _scene()
        items[1][732] = items[1][568]
        with self.assertRaises(ValueError):
            fh4_skeleton.read_skeleton(_file(*items))
