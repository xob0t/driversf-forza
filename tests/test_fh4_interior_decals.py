"""FH4 int_ch1_normdiffuseopacity t17 shift patterns, with synthetic BC7 blocks."""

import unittest
from copy import copy
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np
from tests.test_fh4_dials import part, planned, texture_blocks

from dsfforza.convert import fh4

PATH = r"Game:\Media\cars\_library\Textures\ShiftPatterns\Swatches\label.swatchbin"
DATA = texture_blocks([(20, 40, 60, 0), (240, 200, 160, 254)], fmt=99)


def label():
    kind, model, mask = part("CenterConsole", shader="int_ch1_normdiffuseopacity")
    mesh = model.meshes[0]
    mesh.name = "handBrake_label"
    mesh.uv_transforms = [((0.75, 0.5), (0.0, 1.0))]
    model.uvs = [[(0.75, 1.0), (1.25, 1.0), (1.0, 0.0)]]
    mat = model.materials[0]
    mat.name = "label"
    mat.params.parameters = {
        3165326196: Obj(path=PATH),
        1770825295: Obj(path="ignored_t16"),
        4111874494: Obj(value=(0, 1, 0, 1)),
        94634471: Obj(value=True),
        2560295535: Obj(value=False),
        2797540840: Obj(value=True),
        142355561: Obj(value=(1, 1)),
    }
    return kind, model, mask


def occupied(name):
    kind, model, mask = part("Dash", shader="int_symbols")
    model.materials[0].name = name
    model.materials[0].params.parameters = {fh4.OPACITY: Obj(path="existing")}
    return kind, model, mask


class ShiftPatterns(unittest.TestCase):
    def test_only_verified_shader_branch_and_library(self):
        _, model, _ = label()
        mesh, mat = model.meshes[0], model.materials[0]
        fields = mat.params.parameters
        self.assertEqual(fh4.shift_pattern_path(mesh, mat), PATH)
        for key, other in (
            (94634471, Obj(value=False)),
            (2560295535, Obj(value=True)),
            (2797540840, Obj(value=False)),
            (142355561, Obj(value=(1, 2))),
            (3165326196, Obj(path=PATH.replace("ShiftPatterns", "OtherShiftPatterns"))),
        ):
            with self.subTest(key=key), patch.dict(fields, {key: other}):
                self.assertIsNone(fh4.shift_pattern_path(mesh, mat))
                del fields[key]
                self.assertIsNone(fh4.shift_pattern_path(mesh, mat))
        with patch.object(mesh, "render_pass", 0x11):
            self.assertIsNone(fh4.shift_pattern_path(mesh, mat))
        with patch.object(mat.params, "shader_name", "int_symbols"):
            self.assertIsNone(fh4.shift_pattern_path(mesh, mat))

    def test_native_rgba_wrap_and_geometry(self):
        draw = label()
        _, model, _ = draw
        mesh, mat = model.meshes[0], model.materials[0]
        sheets = planned(draw, data={PATH: DATA})
        sheets.ns["Texture"].from_path.assert_called_once_with(PATH)
        window, pos = sheets.shift_patterns[id(mesh)]
        self.assertEqual(pos, fh4.ART["int_symbolscustom_001"][1:3])
        self.assertEqual(window.source_size, (8, 4))
        image = sheets.images[pos]
        x, y = window.origin
        self.assertEqual(image.getpixel((7 - x, -y)), (240, 200, 160, 254))
        self.assertEqual(image.getpixel((8 - x, -y)), (20, 40, 60, 0))
        points, normals, indices = np.eye(3), -np.eye(3), np.array([2, 0, 1])
        _, vertices, faces, badge = fh4.mesh_data(
            model, mesh, mat, "handbrake", 0, sheets, decoded=(points, normals, 0, indices)
        )
        self.assertTrue(badge)
        np.testing.assert_array_equal(indices, faces)
        np.testing.assert_array_equal(points, [v.position for v in vertices])
        np.testing.assert_array_equal(normals, [v.normal for v in vertices])
        pixels = np.array([v.uv0 for v in vertices]) * fh4.SIZE - pos + window.origin
        np.testing.assert_array_equal(pixels, [(6, 0), (10, 0), (8, 4)])

    def test_only_free_cells_and_matching_meshes(self):
        draw = label()
        _, model, _ = draw
        mesh = model.meshes[0]
        other = copy(mesh)
        other.render_pass = 0x11
        model.meshes.append(other)
        small = occupied("int_symbolscustom_001")
        large = occupied("symbols_embossed")
        sheets = planned(draw, small, data=DATA)
        self.assertEqual(set(sheets.shift_patterns), {id(mesh)})
        self.assertEqual(set(sheets.images), {fh4.ART["symbols_embossed"][1:3]})
        sheets = planned(draw, small, large, data=DATA)
        self.assertFalse(sheets.shift_patterns)
        self.assertFalse(sheets.images)
        self.assertEqual(dict(sheets.counts), {"int_symbolscustom_001": 1, "symbols_embossed": 1})

    def test_shared_binding_uses_one_window_covering_both_meshes(self):
        draw = label()
        _, model, _ = draw
        first = model.meshes[0]
        second = copy(first)
        second.uv_transforms = [((-1.0, 1.0), (0.0, 1.0))]
        model.meshes.append(second)
        sheets = planned(draw, data=DATA)
        sheets.ns["Texture"].from_path.assert_called_once_with(PATH)
        window, pos = sheets.shift_patterns[id(first)]
        self.assertEqual(sheets.shift_patterns[id(second)], (window, pos))
        self.assertLess(window.origin[0], -8)
        self.assertGreater(window.origin[0] + window.size[0], 10)

    def test_both_views_keep_the_interior_section_and_only_planned_art_uses_badge(self):
        kind, model, mask = label()
        parts = [(kind, model, mask, 0, False)]
        scene = Obj(part_wheels=Obj(models=[]))
        triangle = np.eye(3), -np.eye(3), 0, np.arange(3)
        for data, expected in ((DATA, "cockpit_badge"), (DATA[:-1], "interior")):
            sheets = planned(data=data)
            body, cabin = {}, {}
            with (
                patch.object(fh4.parts, "models", return_value=parts),
                patch.object(fh4.parts, "_window_panels", return_value=({}, set(), {})),
                patch.object(fh4.mesh, "decode", return_value=triangle),
                patch.object(fh4.sheets, "swatch", return_value=(0, 255, 0)),
            ):
                fh4.read_parts(
                    None, scene, (0, 1), None, sheets, body, cabin, {}, has_clips=False, hidden=(), inputs={}
                )
            for sections, lod in ((body, 1), (cabin, 0)):
                (sub,) = sections["interior"].subsections
                self.assertEqual((sub.material, sub.lod), (expected, lod))

    def test_unavailable_or_unsupported_texture_and_window(self):
        draw = label()
        for data in ({}, DATA[:-1], texture_blocks([(0, 0, 0, 0)], fmt=98)):
            self.assertFalse(planned(draw, data=data).shift_patterns)
        mesh = draw[1].meshes[0]
        for transform in (None, ((0, 100), (0, 1))):
            mesh.uv_transforms = [transform]
            self.assertFalse(planned(draw, data=DATA).shift_patterns)

    def test_rear_heater_stays_on_constant_colour_and_t16(self):
        _, model, _ = label()
        mesh, mat = model.meshes[0], model.materials[0]
        fields = mat.params.parameters
        fields[94634471].value = False
        fields[1770825295].path = "defrostlines_002_opac"
        fields[1334899531] = Obj(value=(1, 1))
        self.assertTrue(fh4.cutout_heater("glassrint", mesh, mat))
        self.assertIsNone(fh4.shift_pattern_path(mesh, mat))
