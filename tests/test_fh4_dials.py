"""Printed FH4 gauge faces. Synthetic meshes and BC1/BC7 blocks only."""

import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import numpy as np
from PIL import Image

from dsfforza.convert import fh4, fh4_dials
from dsfforza.formats import dds


def texture_blocks(blocks, *, fmt=98, width=None, height=4):
    # Build a BC7 DX10 DDS from a sequence of (r, g, b, a) per 4x4 block.
    def block(rgba):
        bits = 1 << 6
        for i, value in enumerate(rgba):
            bits |= (value >> 1) * 129 << (7 + 14 * i)
        return bits.to_bytes(16, "little")

    if width is None:
        width = len(blocks) * 4
    header = dds.dds_header(width, height, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0)
    return header + b"".join(block(rgba) for rgba in blocks)


def texture(fmt=98, alpha=254):
    return texture_blocks([(0, 64, 254, alpha), (128, 0, 64, alpha)], fmt=fmt)


def bc1(fmt, *, last=2):
    header = dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0)
    # RGB565 red > green, all four selectors. Blue < red uses the
    # three-colour palette with index 3 reserved for transparent black.
    four = struct.pack("<HHI", 0xF800, 0x07E0, 0xE4E4E4E4)
    three = struct.pack("<HHI", 0x001F, 0xF800, 0x2AAAAAAA | last << 30)
    return header + four + three


def solid_dds(width, height, fmt, block):
    header = dds.dds_header(width, height, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0)
    return header + block * (width // 4 * (height // 4))


def part(kind="Gauges", path="odd.swatchbin", shader="int_gauges", *, uvs=None, faces=None):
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
    uv_list = [(0.25, 0.75), (0.75, 0.25)] if uvs is None else list(uvs)
    model = Obj(meshes=[mesh], materials=[mat], draw_groups=3, vertex_layouts=[layout], uvs=[uv_list])
    if faces is not None:
        pts = np.zeros((len(uv_list), 3))
        model.process_mesh = lambda _mesh, f=faces, p=pts: (None, f, p, p, 0, None)
    return kind, model, 2


def planned(*parts, data=None):
    if isinstance(data, dict):

        def _read(path):
            item = data[path]
            return item if hasattr(item, "buffer") else Obj(buffer=item)

        read = Mock(side_effect=_read)
    else:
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

    def test_bc1_center_stack_shares_the_cluster_face(self):
        for fmt, rgb in ((71, (213, 156, 3)), (72, (170, 85, 3))):
            stack, draw = part("CenterStack"), part()
            dial = draw[1].materials[0]
            if fmt == 72:
                dial.params.parameters[3930519298].path = dial.params.parameters[fh4.DIFFUSE].path
            for parts in ((stack, draw), (draw, stack)):
                sheets = planned(*parts, data=bc1(fmt))
                other = stack[1].materials[0]
                self.assertEqual(set(sheets.printed_gauges), {id(dial), id(other)})
                self.assertEqual(fh4.role("CenterStack", "centerstackbezels", other, sheets=sheets), "gauge_emissive")
                self.assertEqual(len(sheets.images), 1)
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
            self.assertEqual(face.getpixel((2, 1)), (3, mid, 225, 255))
            self.assertEqual(face.getpixel((6, 3)), (high, 3, mid, 255))
            sheets.ns["Texture"].from_path.assert_called_once_with("odd.swatchbin")

    def test_wrapped_face_keeps_interpolation_and_owns_only_its_material(self):
        stack, draw = part("Hood"), part()
        model = draw[1]
        model.meshes[0].uv_transforms[0] = ((0, 1.25), (-0.25, 1))
        model.uvs[0] = [(0.875, 1.125), (1.125, 0.875)]
        sheets = planned(stack, draw, data=texture(fmt=99))
        mat = model.materials[0]
        self.assertTrue(fh4.gauge_art(mat, sheets))
        self.assertTrue(fh4.gauge_art(stack[1].materials[0], sheets))
        self.assertEqual(len(sheets.images), 1)
        self.assertEqual(sheets.counts["gayge_001"], 1)
        pixels = np.array(sheets.uv(mat, model, 0, 2)) * fh4.SIZE
        np.testing.assert_array_equal(pixels, [[15, 7.5], [17, 8.5]])
        # The U=1 seam still falls midway between the two vertices.
        face = sheets.images[0, 0]
        self.assertEqual(face.getpixel((15, 7)), (128, 3, 64, 255))
        self.assertEqual(face.getpixel((16, 8)), (3, 64, 225, 255))
        sheets.ns["Texture"].from_path.assert_called_once_with("odd.swatchbin")

    def test_other_draw_does_not_claim_the_face(self):
        exterior = part("CenterConsole")
        exterior[1].draw_groups = fh4.EXTERIOR
        shared = part("Hood")
        shared[1].meshes.append(Obj(**(vars(shared[1].meshes[0]) | {"levels_of_detail": 8})))
        for other in (part("Doors"), part("Dash", shader="int_symbols"), exterior, (*shared[:2], 10)):
            draw = part()
            sheets = planned(other, draw)
            self.assertFalse(fh4.gauge_art(other[1].materials[0], sheets))
            self.assertTrue(fh4.gauge_art(draw[1].materials[0], sheets))
            self.assertEqual(sheets.counts["gayge_001"], 1)

    def test_sibling_cluster_passes_and_switches(self):
        normal = part(shader="int_gauges_normal")
        self.assertIs(planned(normal).printed_gauge, normal[1].materials[0])
        self.assertFalse(planned(normal, data=texture(alpha=0)).printed_gauges)
        normal[1].meshes[0].render_pass = 0x11
        self.assertFalse(planned(normal).printed_gauges)

        lerp = part(shader="gauges_diffemissivelerp")
        mat = lerp[1].materials[0]
        fields = mat.params.parameters
        fields.update({83425786: Obj(value=True), 2797540840: Obj(value=False)})
        self.assertFalse(planned(lerp).printed_gauges)  # 0x38
        lerp[1].meshes[0].render_pass = 0x11
        self.assertIs(planned(lerp).printed_gauge, mat)
        for key, wrong in ((83425786, False), (2797540840, True), (1972415244, (1, 2))):
            original = fields.pop(key)
            self.assertFalse(planned(lerp).printed_gauges)
            fields[key] = Obj(value=wrong)
            self.assertFalse(planned(lerp).printed_gauges)
            fields[key] = original

    def test_distinct_faces_keep_native_pixels_and_share_secondary_placement(self):
        draw = part(path="car_gauges_diff")
        console, stack = part("CenterConsole", "clock"), part("CenterStack", "clock")
        data = {"car_gauges_diff": texture(98), "clock": texture(99)}
        sheets = planned(console, draw, stack, data=data)
        self.assertEqual(sheets.counts["gayge_001"], 1)
        self.assertEqual(set(sheets.images), {(0, 0), (24, 0)})
        for item, offset, mid in ((draw, 0, 137), (console, 24, 64), (stack, 24, 64)):
            model = item[1]
            uv = np.array(sheets.uv(model.materials[0], model, 0, 2)) * fh4.SIZE
            np.testing.assert_array_equal(uv, [[offset + 10, 9], [offset + 14, 11]])
            self.assertEqual(sheets.images[offset, 0].getpixel((10, 9)), (3, mid, 225, 255))

    def test_vertical_stack_and_overflow_preserve_the_primary(self):
        draw, pod = part(), part("Dash", "pod")
        data = {"odd.swatchbin": texture(98), "pod": texture(99)}
        # At width 8, 128 periods plus both aligned borders need 1040
        # texels per face. At height 4, 124 periods give exactly 512.
        for item in (draw, pod):
            item[1].meshes[0].uv_transforms = [((0, 128), (0, 124))]
        sheets = planned(draw, pod, data=data)
        self.assertEqual(set(sheets.images), {(0, 0), (0, 512)})
        pixels = np.array(sheets.uv(pod[1].materials[0], pod[1], 0, 2)) * fh4.SIZE
        np.testing.assert_array_equal(pixels, [[10, 521], [14, 523]])
        pod[1].meshes[0].uv_transforms = [((0, 128), (0, 125))]
        refused = planned(draw, pod, data=data)
        self.assertIs(refused.printed_gauge, draw[1].materials[0])
        self.assertEqual(refused.images, planned(draw, data=data).images)
        self.assertIsNone(refused.private_gauge)

    def test_rejected_secondary_keeps_the_legacy_slot(self):
        draw, pod = part(path="car_gauges_diff"), part("CenterStack", "pod")
        for invalid in (texture(80), texture(alpha=0)):
            sheets = planned(draw, pod, data={"car_gauges_diff": texture(98), "pod": invalid})
            self.assertFalse(sheets.printed_gauges)
            self.assertFalse(sheets.images)
            self.assertEqual(sheets.counts["gayge_001"], 1)

        # A valid additional material cannot displace another legacy draw.
        legacy = part("Dash", "other_gauges_diff")
        data = {"car_gauges_diff": texture(98), "other_gauges_diff": texture(80), "pod": texture(99)}
        sheets = planned(draw, legacy, pod, data=data)
        self.assertFalse(sheets.printed_gauges)
        self.assertFalse(sheets.images)
        self.assertEqual(sheets.counts["gayge_001"], 2)

    def test_inset_primary_needs_full_padding_before_sharing(self):
        # An inset 1024-square primary fits alone. The padded copy would
        # cross the bottom of gayge_001, even with a tiny clock beside it.
        primary, clock = part(), part("CenterStack", "clock")
        primary[1].meshes[0].uv_transforms = [((0.125, 0.75), (1 / 1024, 1022 / 1024))]
        header = dds.dds_header(1024, 1024, 1, fourcc=b"DX10") + struct.pack("<5I", 98, 3, 0, 1, 0)
        data = {"odd.swatchbin": header + texture()[148:164] * (256 * 256), "clock": texture(99)}
        sheets = planned(primary, clock, data=data)
        self.assertIs(sheets.printed_gauge, primary[1].materials[0])
        self.assertEqual(sheets.images[0, 0].size, (1024, 1024))
        self.assertIsNone(sheets.private_gauge)

    def test_shared_t16_dash_and_lone_dash_are_planned(self):
        # Secondary Dash int_gauges sharing the exact same t16 joins Gauges
        # under one GaugeWindow without splitting gayge_001.
        dash, draw = part("Dash"), part()
        draw[1].meshes[0].uv_transforms[0] = ((0, 1.25), (-0.25, 1))
        draw[1].uvs[0] = [(0.875, 1.125), (1.125, 0.875)]
        dash[1].meshes[0].uv_transforms[0] = ((0.25, 0.5), (0.25, 0.5))
        dash[1].uvs[0] = [(0.25, 0.75), (0.75, 0.25)]
        sheets = planned(dash, draw, data=texture(fmt=99))
        self.assertTrue(fh4.gauge_art(draw[1].materials[0], sheets))
        self.assertTrue(fh4.gauge_art(dash[1].materials[0], sheets))
        self.assertEqual(sheets.counts["gayge_001"], 1)
        sheets.ns["Texture"].from_path.assert_called_once_with("odd.swatchbin")
        dash_px = np.array(sheets.uv(dash[1].materials[0], dash[1], 0, 2)) * fh4.SIZE
        np.testing.assert_array_equal(dash_px, [[10, 9], [14, 11]])
        # A lone Dash-only int_gauges car with a vacant slot (e.g. HOL_CommodoreVK_85)
        # is also planned into gayge_001.
        lone = part("Dash")
        lone_sheets = planned(lone, data=texture(fmt=98))
        self.assertTrue(fh4.gauge_art(lone[1].materials[0], lone_sheets))
        self.assertEqual(lone_sheets.counts["gayge_001"], 1)

    def test_duplicate_guid_gauges_unify_and_supersede_legacy_slot(self):
        # Two Gauges int_gauges draws (one legacy "gauges_diff", one non-legacy)
        # sharing identical decoded t16 unify onto one joint GaugeWindow.
        legacy = part("Gauges", "car_gauges_diff.swatchbin")
        extra = part("Gauges", "lib_gauges_001_diff.swatchbin")
        legacy[1].meshes[0].uv_transforms[0] = ((0.0, 1.0), (0.0, 0.75))
        extra[1].meshes[0].uv_transforms[0] = ((0.25, 1.0), (0.25, 1.0))
        data = {
            "car_gauges_diff.swatchbin": texture(fmt=99),
            "lib_gauges_001_diff.swatchbin": texture(fmt=99),
        }
        sheets = planned(legacy, extra, data=data)
        self.assertTrue(fh4.gauge_art(legacy[1].materials[0], sheets))
        self.assertTrue(fh4.gauge_art(extra[1].materials[0], sheets))
        self.assertEqual(len(sheets.printed_gauges), 2)
        self.assertEqual(sheets.counts["gayge_001"], 1)
        # Both materials map through the single unified slot without collision.
        self.assertEqual(len(sheets.uv(legacy[1].materials[0], legacy[1], 0, 2)), 2)
        self.assertEqual(len(sheets.uv(extra[1].materials[0], extra[1], 0, 2)), 2)
        # Legacy "gauges_diff" Gauges + shared-t16 Dash (e.g. VW_GolfGTi16vMk2_92) also unifies.
        leg_g = part("Gauges", "car_gauges_diff.swatchbin")
        sh_dash = part("Dash", "lib_gauges_002_diff.swatchbin")
        sh_sheets = planned(
            leg_g,
            sh_dash,
            data={"car_gauges_diff.swatchbin": texture(99), "lib_gauges_002_diff.swatchbin": texture(99)},
        )
        self.assertEqual(len(sh_sheets.printed_gauges), 2)
        self.assertTrue(fh4.gauge_art(leg_g[1].materials[0], sh_sheets))
        self.assertTrue(fh4.gauge_art(sh_dash[1].materials[0], sh_sheets))
        self.assertEqual(sh_sheets.counts["gayge_001"], 1)
        # Single-draw legacy "gauges_diff" stays untouched (byte-identical).
        single = part("Gauges", "car_gauges_diff.swatchbin")
        single_sheets = planned(single, data=data)
        self.assertFalse(single_sheets.printed_gauges)
        self.assertFalse(single_sheets.images)
        self.assertEqual(single_sheets.counts["gayge_001"], 1)
        single_sheets.ns["Texture"].from_path.assert_not_called()

    def test_duplicate_guid_with_disjoint_bc7_noise_unifies_but_conflict_rejects(self):
        # 32x4 image: block 0 (x 0..3) and block 4 (x 16..19) are > 1+PAD apart on both wrap sides.
        base = [(0, 64, 254, 254)] * 8
        tweaked = list(base)
        tweaked[4] = (0, 66, 254, 254)  # Differs only in block 4 (x 16..19).
        t_base = Obj(buffer=texture_blocks(base, fmt=99), guid="{11111111-2222-3333-4444-555555555555}")
        t_tweak = Obj(buffer=texture_blocks(tweaked, fmt=99), guid="{11111111-2222-3333-4444-555555555555}")
        data = {"car_gauges_diff.swatchbin": t_base, "lib_gauges_001_diff.swatchbin": t_tweak}
        # Draw A covers only x in [1.5, 2.0], Draw B covers only x in [17.2, 17.8].
        a_uv = [(1.5 / 32, 0.75), (2.0 / 32, 0.75), (1.75 / 32, 0.25)]
        b_uv = [(17.2 / 32, 0.75), (17.8 / 32, 0.75), (17.5 / 32, 0.25)]
        for order in ((0, 1), (1, 0)):
            a = part("Gauges", "car_gauges_diff.swatchbin", uvs=a_uv, faces=[[0, 1, 2]])
            b = part("Gauges", "lib_gauges_001_diff.swatchbin", uvs=b_uv, faces=[[0, 1, 2]])
            pair = (a, b) if order == (0, 1) else (b, a)
            sheets = planned(*pair, data=data)
            self.assertEqual(len(sheets.printed_gauges), 2)
            # Chosen image must be t_tweak so both draws match their source texels bit-for-bit.
            self.assertEqual(sheets.images[0, 0].getpixel((17, 2))[1], 66)
        # If Draw A also covers block 4 (conflict inside footprint, e.g. CHE_CorvetteStingray_67),
        # unification declines and legacy keeps the slot untouched.
        a_conflict = part("Gauges", "car_gauges_diff.swatchbin", uvs=b_uv, faces=[[0, 1, 2]])
        b_conflict = part("Gauges", "lib_gauges_001_diff.swatchbin", uvs=b_uv, faces=[[0, 1, 2]])
        sheets = planned(a_conflict, b_conflict, data=data)
        self.assertFalse(sheets.printed_gauges)
        self.assertTrue(fh4.gauge_art(a_conflict[1].materials[0], sheets))
        self.assertFalse(fh4.gauge_art(b_conflict[1].materials[0], sheets))
        # Empty GUID string must not unify differing textures.
        empty_data = {
            "car_gauges_diff.swatchbin": Obj(buffer=t_base.buffer, guid=""),
            "lib_gauges_001_diff.swatchbin": Obj(buffer=t_tweak.buffer, guid=""),
        }
        a_empty = part("Gauges", "car_gauges_diff.swatchbin", uvs=a_uv, faces=[[0, 1, 2]])
        b_empty = part("Gauges", "lib_gauges_001_diff.swatchbin", uvs=b_uv, faces=[[0, 1, 2]])
        self.assertFalse(planned(a_empty, b_empty, data=empty_data).printed_gauges)

    def test_dash_gayge_001_slot_name_blocks_plan_gauges(self):
        # A Dash int_gauges draw whose own slot name is "gayge_001" owns that ART slot
        # and cannot be superseded by plan_gauges (no clobber of paths["gayge_001"]).
        dash = part("Dash", "dash_dial.swatchbin")
        dash[1].materials[0].name = "gayge_001|gaugepod_a"
        draw = part("Gauges", "odd.swatchbin")
        for draws in ((dash, draw), (draw, dash)):
            sheets = planned(*draws, data={"dash_dial.swatchbin": texture(98), "odd.swatchbin": texture(99)})
            self.assertFalse(sheets.printed_gauges)
            self.assertFalse(sheets.images)
            self.assertEqual(sheets.counts["gayge_001"], 1)
            sheets.ns["Texture"].from_path.assert_not_called()

    def test_shared_material_dash_siblings_are_admitted_atomically(self):
        # Two Dash DriverEye int_gauges meshes sharing one material instance must pass
        # or fail together so an invalid sibling is never promoted via id(mat).
        dds_half = texture_blocks(
            [(0, 64, 254, 254), (128, 0, 64, 254), (254, 254, 254, 0), (254, 254, 254, 0)], fmt=98
        )
        safe_uv = [(2.6 / 16, 0.75), (5.4 / 16, 0.75), (4.0 / 16, 0.25)]
        bad_uv = [(9.0 / 16, 0.75), (12.0 / 16, 0.75), (10.5 / 16, 0.25)]

        def make_dash_pair(m2_overrides, *, m2_uv=None):
            dash = part("Dash", "odd.swatchbin", uvs=safe_uv + (m2_uv or safe_uv))
            model = dash[1]
            m1 = model.meshes[0]
            m2 = Obj(**(vars(m1) | m2_overrides))
            model.meshes.append(m2)
            pts = np.zeros((3, 3))
            model.process_mesh = lambda mesh, a=m1, p=pts: (None, [[0, 1, 2]], p, p, 0 if mesh is a else 3, None)
            return dash

        for dash, data in (
            # Oversized sibling UV transform
            (make_dash_pair({"uv_transforms": [((0, 1), (0, 256))]}), texture(98)),
            # Non-0x38 sibling render pass
            (make_dash_pair({"render_pass": 0x11}), texture(98)),
            # Transparent-footprint sibling mesh
            (make_dash_pair({}, m2_uv=bad_uv), dds_half),
        ):
            draw = part("Gauges", "odd.swatchbin", uvs=safe_uv, faces=[[0, 1, 2]])
            sheets = planned(draw, dash, data=data)
            self.assertTrue(fh4.gauge_art(draw[1].materials[0], sheets))
            self.assertFalse(fh4.gauge_art(dash[1].materials[0], sheets))
            self.assertEqual(len(sheets.printed_gauges), 1)
            self.assertEqual(sheets.counts["gayge_001"], 1)

    def test_covered_footprint_opacity_accepts_unused_canvas_and_rejects_sampled_alpha(self):
        # 16x4 image: blocks 0..1 (x 0..7) opaque (a=254), blocks 2..3 (x 8..15) transparent (a=0).
        dds_data = texture_blocks(
            [(0, 64, 254, 254), (128, 0, 64, 254), (254, 254, 254, 0), (254, 254, 254, 0)], fmt=98
        )
        # Direct decode without meshes still rejects whole-image zero alpha.
        self.assertIsNone(fh4_dials.decode_face(dds_data, (16, 4)))
        # Triangle strictly inside x in [2.5, 5.5] (distance >= 2.5 from x=8 and x=15 wrap seam).
        safe_uv = [(2.6 / 16, 0.75), (5.4 / 16, 0.75), (4.0 / 16, 0.25)]
        safe = part("Gauges", uvs=safe_uv, faces=[[0, 1, 2]])
        im = fh4_dials.decode_face(dds_data, (16, 4), draws=[(safe[1], safe[1].meshes[0])])
        self.assertIsNotNone(im)
        # Unused canvas gets out_a = 255 so Texturing PAD/ALIGN never triggers _paint_through.
        self.assertEqual(im.getextrema()[3], (255, 255))
        sheets = planned(safe, data=dds_data)
        self.assertTrue(fh4.gauge_art(safe[1].materials[0], sheets))
        self.assertEqual(sheets.images[0, 0].getextrema()[3], (255, 255))
        # Triangle grazing within 1 texel of x=8 (transparent block 2) -> rejected.
        graze_right = part("Gauges", uvs=[(5.0 / 16, 0.75), (7.6 / 16, 0.75), (6.0 / 16, 0.25)], faces=[[0, 1, 2]])
        self.assertIsNone(fh4_dials.decode_face(dds_data, (16, 4), draws=[(graze_right[1], graze_right[1].meshes[0])]))
        # Triangle grazing within 1 texel of x=0 (wraps to x=15 in transparent block 3) -> rejected.
        graze_wrap = part("Gauges", uvs=[(0.4 / 16, 0.75), (3.0 / 16, 0.75), (2.0 / 16, 0.25)], faces=[[0, 1, 2]])
        self.assertIsNone(fh4_dials.decode_face(dds_data, (16, 4), draws=[(graze_wrap[1], graze_wrap[1].meshes[0])]))
        # Triangle directly over transparent block -> rejected.
        over_zero = part("Gauges", uvs=[(9.0 / 16, 0.75), (12.0 / 16, 0.75), (10.5 / 16, 0.25)], faces=[[0, 1, 2]])
        self.assertIsNone(fh4_dials.decode_face(dds_data, (16, 4), draws=[(over_zero[1], over_zero[1].meshes[0])]))
        # Huge finite UV that overflows to inf after scaling -> cleanly rejected (no OverflowError).
        huge = part("Gauges", uvs=[(1e308, 0.75), (1e308, 0.25), (0.5, 0.5)], faces=[[0, 1, 2]])
        self.assertIsNone(fh4_dials.decode_face(dds_data, (16, 4), draws=[(huge[1], huge[1].meshes[0])]))

    def test_joint_gauge_window_unifies_or_rejects_oversize(self):
        a, b = part()[1], part()[1]
        a.meshes[0].uv_transforms[0] = ((0.0, 0.5), (0.0, 0.5))
        b.meshes[0].uv_transforms[0] = ((0.5, 0.5), (0.5, 0.5))
        win = fh4_dials.joint_gauge_window([(a, a.meshes[0]), (b, b.meshes[0])], (8, 4), (24, 20))
        self.assertEqual(win.origin, (-8, -8))
        self.assertEqual(win.size, (24, 20))
        self.assertIsNone(fh4_dials.joint_gauge_window([(a, a.meshes[0]), (b, b.meshes[0])], (8, 4), (20, 20)))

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
            planned(part(), part(path="second"), data={"odd.swatchbin": texture(98), "second": texture(99)}),
            planned(part(), data=texture(alpha=0)),
            planned(part(), data=texture(fmt=74)),
            planned(part(), data=bc1(71, last=3)),
            planned(part(), data=bc1(72)[:-1]),
            planned(part(), data=texture()[:-1]),
        ):
            self.assertFalse(sheet.images)
            self.assertFalse(sheet.counts.get("gayge_001"))


class EngineStartDials(unittest.TestCase):
    def setUp(self):
        self.nav = part("CenterStack", "mask")
        self.model = self.nav[1]
        self.mat = self.model.materials[0]
        self.fields = self.mat.params.parameters
        self.fields[423718142] = Obj(value=12)
        self.fields[1447328092] = Obj(value=(1, 1))
        self.mask = solid_dds(4, 4, 80, bytes(8))

    def test_running_engine_blends_unclamped_lit_map_in_linear_light(self):
        for fmt, rgb in [(98, (0, 137, 254)), (99, (0, 64, 254)), (71, (255, 0, 0)), (72, (255, 0, 0))]:
            lit = texture(fmt) if fmt >= 98 else bc1(fmt)
            sheets = planned(self.nav, data={"mask": self.mask, "lit": lit})
            self.assertIs(sheets.printed_gauge, self.mat)
            self.assertEqual(sheets.images[0, 0].getpixel((0, 0)), (*rgb, 255))
            self.assertIsNone(sheets.private_gauge)
            self.assertEqual(sheets.counts["gayge_001"], 1)

    def test_controller_tiling_and_black_placeholder_required(self):
        for key, wrong in [(423718142, 46), (1447328092, (1, 2)), (1972415244, (2, 1))]:
            field = self.fields.pop(key)
            for value in (None, wrong):
                if value is not None:
                    self.fields[key] = Obj(value=value)
                self.assertFalse(planned(self.nav, data={"mask": self.mask, "lit": texture()}).printed_gauges)
            self.fields[key] = field
        nonblack = solid_dds(4, 4, 80, bytes([1]) + bytes(7))
        for mask in (nonblack, self.mask[:-1], solid_dds(4, 4, 81, bytes(8))):
            self.assertFalse(planned(self.nav, data={"mask": mask, "lit": texture()}).printed_gauges)
        diffuse = planned(self.nav, data={"mask": texture(), "lit": texture(99)})
        self.assertEqual(diffuse.images[0, 0].getpixel((0, 0)), (3, 137, 225, 255))

    def test_minimum_opaque_alpha_is_a_blend_weight(self):
        # Both BC7 mode 6 P-bits set, giving blue 255 and alpha 253.
        bits = int.from_bytes(texture(99, 252)[148:164], "little") | (3 << 63)
        lit = solid_dds(8, 4, 99, bits.to_bytes(16, "little"))
        sheets = planned(self.nav, data={"mask": self.mask, "lit": lit})
        self.assertEqual(sheets.images[0, 0].getpixel((0, 0)), (1, 65, 254, 255))

    def test_reject_missing_cutout_or_overflowing_lit_art(self):
        tall = solid_dds(512, 2048, 99, texture()[148:164])
        for lit in (None, texture(alpha=252), bc1(72, last=3), tall):
            data = {"mask": self.mask}
            if lit:
                data["lit"] = lit
            sheets = planned(self.nav, data=data)
            self.assertFalse(sheets.printed_gauges)
            self.assertIsNone(sheets.private_gauge)
        self.model.meshes[0].uv_transforms = [((0, 1), (0, 1))]
        padded = solid_dds(1024, 1024, 99, texture()[148:164])
        self.assertFalse(planned(self.nav, data={"mask": self.mask, "lit": padded}).printed_gauges)


class LegacyOverflow(unittest.TestCase):
    def setUp(self):
        self.uv = [(0, 1), (1, 1), (1, 0.75), (0, 0.25), (1, 0.25), (1, 0)]
        self.draw = part(path="gauges_diff", uvs=self.uv, faces=[(0, 1, 2), (3, 4, 5)])
        self.model = self.draw[1]
        self.mesh = self.model.meshes[0]
        self.mesh.uv_transforms = [((0, 1), (0, 1))]
        self.mat = self.model.materials[0]
        self.data = {"gauges_diff": solid_dds(1024, 1024, 98, texture()[148:164]), "aux": texture(99)}

    def test_private_face_fits_beside_clock_or_both_door_labels(self):
        for parts in [(part("CenterStack", "aux"),), (part("Doors", "aux"), part("Doors", "aux"))]:
            sheets = planned(self.draw, *parts, data=self.data)
            self.assertEqual(len(sheets.printed_gauges), len(parts) + 1)
            self.assertIsNone(sheets.private_gauge)  # no extra DDS pair
            self.assertEqual(sheets.counts["gayge_001"], 1)
            window, pos = sheets.printed_gauge_placements[id(self.mat)]
            self.assertEqual(pos, (0, 0))
            self.assertEqual(window.row_gap, (272, 496))
            self.assertEqual(window.size, (1040, 544))
            pixels = np.array(sheets.uv(self.mat, self.model, 0, 6)) * fh4.SIZE
            expected = np.array(self.uv) * (1024, -1024) + (8, 1032)
            expected[3:, 1] -= 496
            np.testing.assert_array_equal(pixels, expected)
            for _, model, _ in parts:
                _, pos = sheets.printed_gauge_placements[id(model.materials[0])]
                self.assertEqual(pos, (1040, 0))
            # Both sides retain their own padding, including the wrap seam.
            rows = np.arange(1024, dtype=np.int32)[:, None]
            copy = np.asarray(window.repeat(Image.fromarray(rows)))[:, 0]
            np.testing.assert_array_equal(copy, np.r_[1016:1024, 0:264, 760:1024, 0:8])

    def test_no_supersession_without_valid_auxiliary_and_a_safe_gap(self):
        aux = part("Dash", "aux")
        invalid = self.data | {"aux": texture(alpha=0)}
        for parts, data in [((), self.data), ((aux,), invalid), ((self.draw, aux), self.data)]:
            sheets = planned(self.draw, *parts, data=data)
            self.assertFalse(sheets.printed_gauges)
            self.assertIsNone(sheets.private_gauge)
            self.assertEqual(sheets.counts["gayge_001"], 1)
        # The same vertex extrema with a triangle spanning the middle.
        self.model.uvs[0][2] = (1, 0)
        self.assertFalse(planned(self.draw, aux, data=self.data).printed_gauges)

    def test_invalid_sibling_blocks_both_door_draws(self):
        door = part("Doors", "aux")
        door[1].meshes.append(Obj(**(vars(door[1].meshes[0]) | {"render_pass": 0x11})))
        sheets = planned(self.draw, door, data=self.data)
        self.assertFalse(sheets.printed_gauges)
        self.assertIsNone(sheets.private_gauge)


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


class DialAlphaCutouts(unittest.TestCase):
    @staticmethod
    def _cutout_bc7(fmt=98):
        # 16x4: blocks 0..1 opaque (a=254), blocks 2..3 transparent (a=0).
        return texture_blocks([(0, 64, 254, 254), (128, 0, 64, 254), (0, 0, 0, 0), (0, 0, 0, 0)], fmt=fmt)

    @staticmethod
    def _cutout_part(kind="Gauges", path="overlay.swatchbin", *, uv_span=None):
        uvs = [(0.1, 0.75), (0.95, 0.1), (0.45, 0.25)] if uv_span is None else uv_span
        draw = part(kind, path, uvs=uvs, faces=[[0, 1, 2]])
        draw[1].meshes[0].uv_transforms = [((0.0, 1.0), (0.0, 1.0))]
        return draw

    def test_decode_face_alpha_clamps_daytime_rgb_and_preserves_alpha(self):
        draw = self._cutout_part()
        draws = [(draw[1], draw[1].meshes[0])]
        for fmt, mid, high in ((98, 137, 188), (99, 64, 128)):
            im = fh4_dials.decode_face_alpha(self._cutout_bc7(fmt), (16, 4), draws=draws)
            self.assertIsNotNone(im)
            self.assertEqual(im.getpixel((0, 0)), (3, mid, 225, 254))
            self.assertEqual(im.getpixel((4, 0)), (high, 3, mid, 254))
            self.assertEqual(im.getpixel((10, 0))[3], 0)
        for fmt, high, low in ((71, 213, 156), (72, 170, 85)):
            im = fh4_dials.decode_face_alpha(bc1(fmt, last=3), (8, 4), draws=draws)
            self.assertIsNotNone(im)
            self.assertEqual(im.getpixel((2, 0)), (high, low, 3, 255))
            self.assertEqual(im.getpixel((7, 3))[3], 0)

    def test_decode_face_alpha_rejects_opaque_subthreshold_corrupt_and_bad_uv(self):
        draw = self._cutout_part()
        draws = [(draw[1], draw[1].meshes[0])]
        # Fully opaque footprint must stay on opaque decode_face.
        self.assertIsNone(fh4_dials.decode_face_alpha(texture(98, alpha=254), (8, 4), draws=draws))
        # All-transparent or sub-128 alpha (cannot pass clip(t.a - 0.5)) -> rejected.
        self.assertIsNone(fh4_dials.decode_face_alpha(texture(98, alpha=0), (8, 4), draws=draws))
        self.assertIsNone(fh4_dials.decode_face_alpha(texture(98, alpha=24), (8, 4), draws=draws))
        # Unsupported DXGI / truncated / empty draws / missing process_mesh / bad UVs.
        data = self._cutout_bc7(98)
        for bad_data in (b"", data[:100], data[:-1], texture(80), texture(74), b"DDS " + b"\x00" * 200):
            self.assertIsNone(fh4_dials.decode_face_alpha(bad_data, (16, 4), draws=draws))
        self.assertIsNone(fh4_dials.decode_face_alpha(data, (16, 4), draws=[]))
        no_mesh = part("Gauges", "overlay.swatchbin")
        self.assertIsNone(fh4_dials.decode_face_alpha(data, (16, 4), draws=[(no_mesh[1], no_mesh[1].meshes[0])]))
        bad_uv = self._cutout_part(uv_span=[(float("nan"), 0.5), (0.5, 0.5), (0.5, 0.25)])
        self.assertIsNone(fh4_dials.decode_face_alpha(data, (16, 4), draws=[(bad_uv[1], bad_uv[1].meshes[0])]))
        short_uv = self._cutout_part()
        short_uv[1].uvs = [[(0.1, 0.5)]]
        self.assertIsNone(fh4_dials.decode_face_alpha(data, (16, 4), draws=[(short_uv[1], short_uv[1].meshes[0])]))

    def test_vacant_gayge_001_places_cutout_with_align_moat_and_unifies_shared_dash(self):
        cluster = self._cutout_part("Gauges", "shared_cutout.swatchbin")
        pod = self._cutout_part("Dash", "shared_cutout.swatchbin")
        sheets = planned(cluster, pod, data=self._cutout_bc7(98))
        self.assertFalse(sheets.printed_gauges)
        self.assertIsNone(sheets.private_gauge)
        self.assertFalse(sheets.dial_alpha_sheets)
        self.assertEqual(sheets.counts["gayge_001"], 1)
        self.assertEqual(
            set(sheets.dial_alpha_cells),
            {(id(cluster[1]), id(cluster[1].meshes[0])), (id(pod[1]), id(pod[1].meshes[0]))},
        )
        # Placed at (4, 4) with ALIGN=4 transparent moat around the periodic window.
        self.assertIn((4, 4), sheets.images)
        sheets.finish()
        arr = np.asarray(sheets.sheet)
        self.assertEqual(int(arr[:4, :64, 3].max()), 0)
        self.assertEqual(int(arr[:64, :4, 3].max()), 0)

    def test_oversized_1024_and_occupied_gayge_001_route_to_dial_alpha_sheets(self):
        # 1024x1024 cutout with full [0, 1] UV transform overflows gayge_001's 1016 px inset height.
        half_blocks = (self._cutout_bc7(98)[148:164] + self._cutout_bc7(98)[180:196]) * (128 * 256)
        big_dds = dds.dds_header(1024, 1024, 1, fourcc=b"DX10") + struct.pack("<5I", 98, 3, 0, 1, 0) + half_blocks
        big = self._cutout_part("Gauges", "big_1024.swatchbin")
        sheets_big = planned(big, data={"big_1024.swatchbin": big_dds})
        self.assertFalse(sheets_big.dial_alpha_cells)
        self.assertFalse(sheets_big.images)
        self.assertFalse(sheets_big.counts.get("gayge_001"))
        sheet_obj = sheets_big.dial_alpha_sheets.get((id(big[1]), id(big[1].meshes[0])))
        self.assertIsNotNone(sheet_obj)
        self.assertEqual(sheet_obj.rgba.shape, (1024, 1024, 4))
        self.assertEqual(int(sheet_obj.rgba[:, :, 3].min()), 0)
        self.assertEqual(int(sheet_obj.rgba[:, :, 3].max()), 254)

        # Occupied gayge_001 (opaque primary + two cutout Dash overlays sharing one t16) ->
        # primary stays untouched in printed_gauges; both overlays share ONE DialAlphaSheet.
        primary = part("Gauges", "primary.swatchbin")
        ov1 = self._cutout_part("Dash", "sym_overlay.swatchbin")
        ov2 = self._cutout_part("CenterStack", "sym_overlay.swatchbin")
        data = {"primary.swatchbin": texture(98), "sym_overlay.swatchbin": self._cutout_bc7(99)}
        sheets_occ = planned(primary, ov1, ov2, data=data)
        self.assertIs(sheets_occ.printed_gauge, primary[1].materials[0])
        self.assertFalse(sheets_occ.dial_alpha_cells)
        s1 = sheets_occ.dial_alpha_sheets[(id(ov1[1]), id(ov1[1].meshes[0]))]
        s2 = sheets_occ.dial_alpha_sheets[(id(ov2[1]), id(ov2[1].meshes[0]))]
        self.assertIs(s1, s2)
        self.assertEqual(s1.key, "sym_overlay.swatchbin")

    def test_bc1_three_colour_alpha_cutout_admitted_with_geometry(self):
        draw = self._cutout_part("Gauges", "bc1_cutout.swatchbin")
        sheets = planned(draw, data=bc1(71, last=3))
        self.assertIn((id(draw[1]), id(draw[1].meshes[0])), sheets.dial_alpha_cells)
        self.assertFalse(sheets.printed_gauges)

    def test_driver_dial_alpha_maps_uvs_and_fails_closed(self):
        from dsfforza.convert.fh4 import parts as fh4_parts
        from dsfforza.convert.fh4.mesh import _MeshPool

        draw = self._cutout_part("Gauges", "shared.swatchbin")
        model, mesh = draw[1], draw[1].meshes[0]
        sheets = planned(draw, data=self._cutout_bc7(98))
        xyz = np.zeros((3, 3), dtype=float)
        nrm = np.tile(np.array([[0.0, 1.0, 0.0]]), (3, 1))
        uv_orig = np.zeros((3, 2), dtype=float)
        verts = _MeshPool((xyz, nrm, uv_orig, uv_orig, None), np.zeros((3, 2), dtype=bool))
        decoded = (xyz, nrm, 0, np.array([0, 1, 2]))

        # Cell route maps UV0 into gayge_001 and leaves dial_alpha=None.
        mat, drv_verts, drv_sheet = fh4_parts._driver_dial_alpha(model, mesh, decoded, verts, sheets, "interior")
        self.assertEqual(mat, "z_gauge_emissive_alpha")
        self.assertIsNone(drv_sheet)
        window, pos = sheets.dial_alpha_cells[(id(model), id(mesh))]
        expected = (window.pixels(np.asarray(model.uvs[0])) + pos) / fh4.SIZE
        np.testing.assert_allclose(drv_verts._arrays[2], expected)

        # Unrelated mesh sharing the same material stays untouched (draw identity).
        other_mesh = Obj(**vars(mesh))
        mat_o, verts_o, sheet_o = fh4_parts._driver_dial_alpha(model, other_mesh, decoded, verts, sheets, "interior")
        self.assertEqual(mat_o, "interior")
        self.assertIs(verts_o, verts)
        self.assertIsNone(sheet_o)

        # Sheet route undoes V flip and returns DialAlphaSheet.
        sheet = fh4_dials.DialAlphaSheet("k", np.zeros((16, 16, 4), dtype=np.uint8))
        sheets.dial_alpha_cells.clear()
        sheets.dial_alpha_sheets[(id(model), id(mesh))] = sheet
        mat_s, verts_s, sheet_s = fh4_parts._driver_dial_alpha(model, mesh, decoded, verts, sheets, "interior")
        self.assertEqual(mat_s, "z_gauge_emissive_alpha")
        self.assertIs(sheet_s, sheet)
        raw = np.asarray(model.uvs[0])
        np.testing.assert_allclose(verts_s._arrays[2], np.column_stack((raw[:, 0], 1.0 - raw[:, 1])))

        # Short or non-finite model.uvs fails closed cleanly.
        model.uvs = [[(0.1, 0.2)]]
        mat_f, verts_f, sheet_f = fh4_parts._driver_dial_alpha(model, mesh, decoded, verts, sheets, "interior")
        self.assertEqual(mat_f, "interior")
        self.assertIs(verts_f, verts)
        self.assertIsNone(sheet_f)

        # Mock() sheets fail closed cleanly without raising TypeError on membership / get.
        from unittest.mock import Mock

        mock_sheets = Mock()
        self.assertEqual(fh4_parts._dial_alpha_maps(mock_sheets), ({}, {}))
        mat_m, verts_m, sheet_m = fh4_parts._driver_dial_alpha(model, mesh, decoded, verts, mock_sheets, "interior")
        self.assertEqual(mat_m, "interior")
        self.assertIs(verts_m, verts)
        self.assertIsNone(sheet_m)

    def test_z_gauge_emissive_alpha_does_not_occlude_backplate(self):
        from tests.test_speed import _visible_reference

        from dsfforza.convert.cockpit import visibility
        from dsfforza.formats import carbin

        xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        # Solid dial backplate at z = +1.0, completely behind a larger card at z = +0.8.
        back_verts = [
            carbin.Vertex((-0.1, -0.1, 1.0), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
            carbin.Vertex((0.1, -0.1, 1.0), (1.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
            carbin.Vertex((0.1, 0.1, 1.0), (1.0, 1.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
            carbin.Vertex((-0.1, 0.1, 1.0), (0.0, 1.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
        ]
        front_verts = [
            carbin.Vertex((-0.3, -0.3, 0.8), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
            carbin.Vertex((0.3, -0.3, 0.8), (1.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
            carbin.Vertex((0.3, 0.3, 0.8), (1.0, 1.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
            carbin.Vertex((-0.3, 0.3, 0.8), (0.0, 1.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
        ]
        eyes = [(0.0, 0.0, 0.0)]

        back = carbin.Section(
            "interior_back",
            (0.0,) * 3,
            (0.0,) * 3,
            (1.0,) * 3,
            [],
            back_verts,
            [carbin.SubSection("interior", 0, 4, xform, [0, 1, 2, 0, 2, 3])],
        )
        # Sanity: an opaque card at z=0.8 occludes the backplate at z=1.0.
        opaque_front = carbin.Section(
            "interior_front",
            (0.0,) * 3,
            (0.0,) * 3,
            (1.0,) * 3,
            [],
            front_verts,
            [carbin.SubSection("interior", 0, 4, xform, [0, 1, 2, 0, 2, 3])],
        )
        self.assertNotIn((0, 0), visibility.visible_triangles([back, opaque_front], eyes, resolution=64))

        # z_gauge_emissive_alpha card at z=0.8 must NOT occlude the solid backplate behind it.
        alpha_front = carbin.Section(
            "interior_front",
            (0.0,) * 3,
            (0.0,) * 3,
            (1.0,) * 3,
            [],
            front_verts,
            [carbin.SubSection("z_gauge_emissive_alpha", 0, 4, xform, [0, 1, 2, 0, 2, 3])],
        )
        kept = visibility.visible_triangles([back, alpha_front], eyes, resolution=64)
        self.assertEqual(kept[(0, 0)], {0, 1})
        self.assertEqual(kept[(1, 0)], {0, 1})
        self.assertEqual(kept, _visible_reference([back, alpha_front], eyes, resolution=64))

    def test_sync_root_lids_preserves_dial_alpha(self):
        from dsfforza.convert.fh4 import parts as fh4_parts
        from dsfforza.convert.fh4.lids import LidSection
        from dsfforza.formats import carbin

        xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        verts = [carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0))] * 3
        ext_sub = LidSection("interior", 1, 4, xform, [0, 1, 2], "hooda", None)
        ext_sec = carbin.Section("body", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, verts, [], [ext_sub])
        drv_sub = carbin.SubSection("z_gauge_emissive_alpha", 0, 4, xform, [0, 1, 2])
        sheet = fh4_dials.DialAlphaSheet("hood_dial.swatchbin", np.zeros((4, 4, 4), dtype=np.uint8))
        drv_sub.dial_alpha = sheet
        drv_sec = carbin.Section("interior", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], verts, [drv_sub])

        dm = fh4_parts._DriverMeshes({"interior": drv_sec})
        dm.root_links.append(("body", 0, "interior", 0))
        dm.sync_root_lids({"body": ext_sec})
        promoted = drv_sec.subsections[0]
        self.assertIsInstance(promoted, LidSection)
        self.assertEqual(promoted.lid_bind, "hooda")
        self.assertIs(promoted.dial_alpha, sheet)
