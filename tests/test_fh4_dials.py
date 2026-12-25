"""Printed FH4 gauge faces. Synthetic meshes and BC1/BC7 blocks only."""

import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import numpy as np
from PIL import Image

from dsfforza.convert import fh4, fh4_dials
from dsfforza.formats import dds


def texture(fmt=98, alpha=254):
    # Mode 6 with equal endpoints, zero p bits and selectors.
    def block(rgb):
        bits = 1 << 6
        for i, value in enumerate((*rgb, alpha)):
            bits |= (value >> 1) * 129 << (7 + 14 * i)
        return bits.to_bytes(16, "little")

    header = dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0)
    return header + block((0, 64, 254)) + block((128, 0, 64))


def bc1(fmt, *, last=2):
    header = dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0)
    # RGB565 red > green, all four selectors. Blue < red uses the
    # three-colour palette with index 3 reserved for transparent black.
    four = struct.pack("<HHI", 0xF800, 0x07E0, 0xE4E4E4E4)
    three = struct.pack("<HHI", 0x001F, 0xF800, 0x2AAAAAAA | last << 30)
    return header + four + three


def part(kind="Gauges", path="odd.swatchbin", shader="int_gauges"):
    fields = {fh4.DIFFUSE: Obj(path=path), 1972415244: Obj(value=(1.0, 1.0)), 3930519298: Obj(path="lit")}
    mat = Obj(name="dial", params=Obj(shader_name=shader, parameters=fields))
    mesh = Obj(
        name="gaugeCluster_a_LODS0",
        material_id=0,
        levels_of_detail=2,
        render_pass=0x38,
        vertex_layout_id=0,
        uv_transforms=[((1 / 16, 7 / 8), (7 / 8, -3 / 4))],
    )
    layout = Obj(elements={"TEXCOORD0": Obj(format=35)})
    model = Obj(
        meshes=[mesh], materials=[mat], draw_groups=3, vertex_layouts=[layout], uvs=[[(0.25, 0.75), (0.75, 0.25)]]
    )
    return kind, model, 2


def planned(*parts, data=None):
    read = Mock(return_value=Obj(buffer=texture() if data is None else data))
    sheets = fh4.Sheets({"Texture": Obj(from_path=read)})
    sheets.plan(parts, set())
    return sheets


class PrintedDials(unittest.TestCase):
    def test_bc1_colour_profiles_and_three_colour_palette(self):
        for fmt, high, low, mid in ((71, 213, 156, 187), (72, 170, 85, 127)):
            data = bc1(fmt)
            image = fh4_dials.decode_face(data, (8, 4))
            self.assertEqual(image.getpixel((0, 0)), (225, 3, 3, 255))
            self.assertEqual(image.getpixel((2, 0)), (high, low, 3, 255))
            self.assertEqual(image.getpixel((3, 0)), (low, high, 3, 255))
            self.assertEqual(image.getpixel((7, 3)), (mid, 3, mid, 255))
            self.assertIsNone(fh4_dials.decode_face(bc1(fmt, last=3), (8, 4)))

    def test_face_requires_supported_complete_base_level(self):
        for data in (bc1(71), bc1(72), texture(), texture(99)):
            for end in (0, 128, 147, 148, len(data) - 1):
                self.assertIsNone(fh4_dials.decode_face(data[:end], (8, 4)))
            self.assertIsNone(fh4_dials.decode_face(data, (4, 4)))
        for fmt in (70, 74, 75, 77, 78, 80, 97):
            self.assertIsNone(fh4_dials.decode_face(texture(fmt), (8, 4)))

    def test_bc1_face_shares_its_path_without_claiming_the_other_draw(self):
        for fmt, rgb in ((71, (213, 156, 3)), (72, (170, 85, 3))):
            stack, draw = part("CenterStack"), part()
            dial = draw[1].materials[0]
            if fmt == 72:
                dial.params.parameters[3930519298].path = dial.params.parameters[fh4.DIFFUSE].path
            for parts in ((stack, draw), (draw, stack)):
                sheets = planned(*parts, data=bc1(fmt))
                other = stack[1].materials[0]
                self.assertIs(sheets.printed_gauge, dial)
                self.assertEqual(fh4.role("CenterStack", "centerstackbezels", other, sheets=sheets), "interior")
                self.assertEqual(sheets.images[0, 0].getpixel((2, 0)), (*rgb, 255))
                self.assertEqual(sheets.counts["gayge_001"], 1)
                sheets.ns["Texture"].from_path.assert_called_once_with("odd.swatchbin")

    def test_periodic_window_includes_padded_regions(self):
        model = part()[1]
        mesh = model.meshes[0]
        # Reversed U from 10 to -2, V from -1 to 5 in source texels.
        mesh.uv_transforms[0] = ((1.25, -1.5), (-0.25, 1.5))
        window = fh4_dials.gauge_window(model, mesh, (8, 4), (28, 24))
        self.assertEqual(window.origin, (-8, -8))
        self.assertEqual(window.size, (28, 24))
        image = Image.fromarray(np.arange(8 * 4 * 4, dtype=np.uint8).reshape(4, 8, 4))
        repeated = window.repeat(image)
        np.testing.assert_array_equal(repeated, np.tile(np.asarray(image), (6, 4, 1))[:, :28])
        # An individual vertex modulo would interpolate across the wrong side.
        uv = np.array([[0.875, 0.125], [1.125, -0.125]])
        np.testing.assert_array_equal(window.pixels(uv), [[15, 11.5], [17, 12.5]])
        self.assertIsNone(fh4_dials.gauge_window(model, mesh, (8, 4), (24, 24)))
        self.assertIsNone(fh4_dials.gauge_window(model, mesh, (8, 4), (28, 20)))

    def test_unbounded_periodic_window(self):
        model = part()[1]
        mesh = model.meshes[0]
        for transforms in ([], [None], [((0, 1), (0, float("nan")))], [((0, 1), (0, 1000))]):
            mesh.uv_transforms = transforms
            self.assertIsNone(fh4_dials.gauge_window(model, mesh, (8, 4), (2048, 1024)))
        mesh.uv_transforms = [((0, 1), (0, 1))]
        model.vertex_layouts[0].elements["TEXCOORD0"].format = 16
        self.assertIsNone(fh4_dials.gauge_window(model, mesh, (8, 4), (2048, 1024)))

    def test_day_face_at_native_size_with_inverted_reader_v(self):
        for fmt, mid, high in [(98, 137, 188), (99, 64, 128)]:
            draw = part()
            model = draw[1]
            mat = model.materials[0]
            sheets = planned(draw, data=texture(fmt))
            self.assertEqual(fh4.role("Gauges", "gaugecluster", mat, sheets=sheets), "gauge_emissive")
            self.assertEqual(sheets.counts["gayge_001"], 1)
            uv = sheets.uv(mat, model, 0, 2)
            np.testing.assert_allclose(np.array(uv) * fh4.SIZE, [[2, 1], [6, 3]])
            face = sheets.images[0, 0]
            self.assertEqual(face.size, (8, 4))
            self.assertEqual(face.getpixel((2, 1)), (3, mid, 225, 254))
            self.assertEqual(face.getpixel((6, 3)), (high, 3, mid, 254))
            sheets.ns["Texture"].from_path.assert_called_once_with("odd.swatchbin")

    def test_wrapped_face_keeps_interpolation_and_owns_only_its_material(self):
        dash, draw = part("Dash"), part()
        model = draw[1]
        model.meshes[0].uv_transforms[0] = ((0, 1.25), (-0.25, 1))
        model.uvs[0] = [(0.875, 1.125), (1.125, 0.875)]
        sheets = planned(dash, draw, data=texture(fmt=99))
        mat = model.materials[0]
        self.assertTrue(fh4.gauge_art(mat, sheets))
        self.assertFalse(fh4.gauge_art(dash[1].materials[0], sheets))
        self.assertEqual(sheets.counts["gayge_001"], 1)
        pixels = np.array(sheets.uv(mat, model, 0, 2)) * fh4.SIZE
        np.testing.assert_array_equal(pixels, [[15, 7.5], [17, 8.5]])
        # The U=1 seam still falls midway between the two vertices.
        face = sheets.images[0, 0]
        self.assertEqual(face.getpixel((15, 7)), (128, 3, 64, 254))
        self.assertEqual(face.getpixel((16, 8)), (3, 64, 225, 254))
        sheets.ns["Texture"].from_path.assert_called_once_with("odd.swatchbin")

    def test_other_draw_does_not_claim_the_face(self):
        for path in ("odd.swatchbin", "clock.swatchbin"):
            dash, draw = part("Dash", path), part()
            sheets = planned(dash, draw)
            self.assertFalse(fh4.gauge_art(dash[1].materials[0], sheets))
            self.assertTrue(fh4.gauge_art(draw[1].materials[0], sheets))
            self.assertEqual(sheets.counts["gayge_001"], 1)

    def test_existing_art_keeps_the_whole_slot(self):
        legacy = part("Dash", "old_gauges_diff", "w_int_gauges")
        new = part()
        for draws in ((legacy, new), (new, legacy)):
            sheets = planned(*draws)
            self.assertTrue(fh4.gauge_art(legacy[1].materials[0], sheets))
            self.assertFalse(fh4.gauge_art(new[1].materials[0], sheets))
            self.assertEqual(sheets.counts["gayge_001"], 1)
            sheets.ns["Texture"].from_path.assert_not_called()

    def test_unsupported_draws_leave_the_slot_free(self):
        oversize, scaled, exterior, shared, other_art = part(), part(), part(), part(), part()
        oversize[1].meshes[0].uv_transforms[0] = ((0, 1), (0, 256))  # No room for padding.
        scaled[1].materials[0].params.parameters[1972415244].value = (1.0, 2.0)
        exterior[1].draw_groups = fh4.EXTERIOR
        shared[1].meshes.append(Obj(**(vars(shared[1].meshes[0]) | {"levels_of_detail": 8})))
        other_art[1].materials[0].name = "symbols"
        for sheet in (
            planned(oversize),
            planned(scaled),
            planned(exterior),
            planned((shared[0], shared[1], 10)),
            planned(other_art),
            planned(part(shader="int_symbols")),
            planned(part(), part(path="second")),
            planned(part(), data=texture(alpha=0)),
            planned(part(), data=texture(fmt=74)),
            planned(part(), data=bc1(71, last=3)),
            planned(part(), data=bc1(72)[:-1]),
            planned(part(), data=texture()[:-1]),
        ):
            self.assertFalse(sheet.images)
            self.assertFalse(sheet.counts.get("gayge_001"))


class PrivateDials(unittest.TestCase):
    def setUp(self):
        self.model = part()[1]
        self.mesh = self.model.meshes[0]
        self.mesh.uv_transforms[0] = ((0, 1), (1, -1))
        self.capacity = fh4.ART["gayge_001"][-2:]
        self.image = Image.new("RGBA", (1024, 1024))

    def face(self):
        return fh4_dials.PrivateGauge.from_overflow(self.model, self.mesh, self.image, self.capacity)

    def test_keep_native_map_and_draw_identity(self):
        for fmt in (71, 72, 98, 99):
            blocks = (bc1(fmt) if fmt in (71, 72) else texture(fmt))[148:]
            header = dds.dds_header(1024, 1024, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0)
            self.image = fh4_dials.decode_face(header + blocks * (256 * 128), self.capacity)
            face = self.face()
            self.assertIs(face.image, self.image)
            self.assertIs(face.mesh, self.mesh)
            # Even a structurally identical draw using the same material is unrelated.
            self.assertIsNone(face.corners(Obj(**vars(self.mesh)), np.zeros((3, 2)), [0, 1, 2]))

    def test_only_a_valid_oversized_window(self):
        self.assertIsNone(fh4_dials.gauge_window(self.model, self.mesh, self.image.size, self.capacity))
        self.assertIsNotNone(self.face())
        self.assertIsNone(fh4_dials.PrivateGauge.from_overflow(self.model, self.mesh, self.image, (2048, 512)))
        self.mesh.uv_transforms[0] = ((0, 1), (0, 0.5))
        self.assertIsNotNone(fh4_dials.gauge_window(self.model, self.mesh, self.image.size, self.capacity))
        self.assertIsNone(self.face())
        for transform in (None, ((0, 1),), ((0, 1), (0, float("inf")))):
            self.mesh.uv_transforms[0] = transform
            self.assertIsNone(self.face())
        self.mesh.uv_transforms[0] = ((0, 1), (0, 2))
        self.model.vertex_layouts[0].elements["TEXCOORD0"].format = 16
        self.assertIsNone(self.face())
        self.model.vertex_layouts[0].elements["TEXCOORD0"].format = 35
        self.image = Image.new("RGBA", (512, 1024))
        self.assertIsNone(self.face())
        self.image = None
        self.assertIsNone(self.face())

    def test_index_components_preserve_seams_and_multi_tile_interpolation(self):
        # Two triangles share only index 2. Index 5 duplicates its UV but
        # belongs to an independent island with a different integer shift.
        source = np.array(
            [
                (0.875, -28.25),
                (1.125, -28.25),
                (1, -27.75),
                (4.25, -26),
                (4, -26),
                (1, -27.75),
                (1.125, -28.25),
                (0.875, -28),
            ]
        )
        reader = source * (1, -1) + (0, 1)
        ids = np.array([[0, 1, 2], [5, 6, 7], [2, 3, 4]])
        corners = self.face().corners(self.mesh, reader, ids.ravel())
        shifts = np.array([[3, -27], [1, -28], [3, -27]])
        np.testing.assert_array_equal(corners, source[ids] - shifts[:, None])
        np.testing.assert_array_equal(corners[0, 2], corners[2, 0])
        # The midpoint of the seam edge is still an integer U.
        self.assertEqual(corners[0, :2, 0].mean(), -2)
        weights = np.array([0.25, 0.25, 0.5])
        np.testing.assert_array_equal((weights @ corners) % 1, (weights @ source[ids]) % 1)
        np.testing.assert_array_equal(reader, source * (1, -1) + (0, 1))
        # vertex_uv accepts both 1D flat and 2D (T, 3) index arrays.
        v_flat = self.face().vertex_uv(self.mesh, reader, ids.ravel())
        v_2d = self.face().vertex_uv(self.mesh, reader, ids)
        np.testing.assert_array_equal(v_2d, v_flat)
        np.testing.assert_array_equal(v_2d[ids], corners)

    def test_conflicting_weld_declines_the_face(self):
        ids = np.array([[9, 5, 12], [12, 5, 88]])
        corners = np.array([[(0, 0), (0.5, 1), (1, 1)], [(1, 1), (0.5, 1), (1, 0)]], dtype=float)
        corners[1, 1, 0] = np.nextafter(0.5, 1)
        vertices, uv = fh4_dials.welded_uv(ids, corners)
        self.assertEqual(uv.dtype, np.float16)
        np.testing.assert_array_equal(uv[np.searchsorted(vertices, ids)], corners.astype(np.float16))
        # Equal wrapped samples at a vertex do not imply equal gradients.
        corners[1, 0, 0] -= 1
        self.assertIsNone(fh4_dials.welded_uv(ids, corners))
        self.assertIsNone(fh4_dials.welded_uv(ids, corners[:1]))

    def test_invalid_source_or_unrepresentable_corners(self):
        face = self.face()
        uv = np.zeros((3, 2))
        for ids in ([], [0, 1], [1, -1, 2], [0, 1, 3], [0.5, 1, 2], [[0], [1], [2]]):
            self.assertIsNone(face.corners(self.mesh, uv, ids))
        self.assertIsNone(fh4_dials.welded_uv([[0], [1], [2]], uv[None]))
        for value in (float("nan"), float("inf"), 200000):
            uv[0, 0] = value
            self.assertIsNone(face.corners(self.mesh, uv, [0, 1, 2]))
            self.assertIsNone(fh4_dials.welded_uv([0, 1, 2], uv[None]))
