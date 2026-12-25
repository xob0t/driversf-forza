"""Synthetic DSF compound and big-endian Forza physics records."""

import math
import struct
import unittest

import numpy as np
from tools.re import forza_hulls, pdl_survey


def _tetrahedron():
    # Four vertices, six undirected edges and four oriented triangles.
    vertices, links, edges, faces = 112, 176, 224, 236
    block = bytearray(280)
    block[:4] = bytes.fromhex("02040000")
    block[16:80] = np.eye(4, dtype=">f4").tobytes()
    struct.pack_into(">4I4BI", block, 80, vertices, links, edges, faces, 4, 6, 4, 0, len(block))
    for i, xyz in enumerate(((0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1))):
        struct.pack_into(">4f", block, vertices + 16 * i, *xyz, 0)
    block[edges:faces] = bytes([0, 1, 0, 2, 0, 3, 1, 2, 1, 3, 2, 3])
    for i, loop in enumerate(((0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3))):
        at = faces + 32 + 3 * i
        struct.pack_into(">IB", block, faces + 8 * i, at, 3)
        block[at : at + 3] = bytes(loop)
    return block


def _physics(block):
    sphere = struct.pack(">IH4f", 0, 2, 1, 2, 3, 0.25)
    return (
        bytes(132)
        + struct.pack(">I", 3)
        + sphere
        + struct.pack(">II", 2, len(block))
        + block
        + sphere
        + bytes.fromhex("000000010000ffffffff")
    )


def _box(flags, centre, half, angle=0):
    c, s = math.cos(angle), math.sin(angle)
    matrix = (c, s, 0, 0, -s, c, 0, 0, 0, 0, 1, 0, *centre, 1)
    return struct.pack("<16f4I4f", *matrix, 96, flags, 0, 0, *half, 0)


class CollisionSurveyTest(unittest.TestCase):
    def test_hull_between_spheres(self):
        vertices, loops = forza_hulls.decode(_physics(_tetrahedron()))
        np.testing.assert_array_equal(vertices[1:], np.eye(3))
        self.assertEqual(loops[-1], bytes([2, 0, 3]))

    def test_invalid_topology(self):
        block = _tetrahedron()
        block[224] = 2
        with self.assertRaisesRegex(ValueError, "edge table"):
            forza_hulls.decode(_physics(block))

    def test_bad_length(self):
        block = _tetrahedron()
        block[103] ^= 1
        with self.assertRaisesRegex(ValueError, "header"):
            forza_hulls.decode(_physics(block))

    def test_rotated_children_ignore_stale_header(self):
        header = struct.pack("<IIfI", 304, 288, 42, 3)
        first = _box(0, (0, 0, 0), (1, 1, 1))
        rotated = _box(0x900, (3, 0, 0), (2, 1, 1), math.pi / 2)
        other = _box(0x900, (0, 0, 0), (1, 1, 1))
        row = pdl_survey.compound(header + first + rotated + other)
        np.testing.assert_allclose(row["union"], [[-1, -2, -1], [4, 2, 1]])
        self.assertAlmostEqual(row["half_diagonal"], math.sqrt(45) / 2)
        self.assertAlmostEqual(row["protrusion"], 3)
        self.assertNotIn("union", pdl_survey.compound(header + first + rotated + _box(0x901, (0, 0, 0), (1, 1, 0))))

    def test_decode_flags_and_cylinder_bounds(self):
        self.assertEqual(
            pdl_survey.decode_flags(0x21600),
            {"shape": 0, "material": 0x16, "material_name": "CarRough", "bits": 2},
        )
        self.assertEqual(
            pdl_survey.decode_flags(0xA01),
            {"shape": 1, "material": 0x0A, "material_name": "Tyre", "bits": 0},
        )
        # Cylinder rotated 90 deg about Z (local Y -> world X): AABB half-extents are (h, r, r).
        header = struct.pack("<IIfI", 112, 96, math.sqrt(0.12**2 + 2 * 0.34**2), 1)
        cyl = _box(0x901, (0, 0, 0), (0.12, 0.34, 0), math.pi / 2)
        mb = pdl_survey.model_bounds(header + cyl)
        self.assertAlmostEqual(mb["radius_error"], 0.0, places=6)
