"""Synthetic fixtures for the FH4 RX-7 probe. No game files or Blender needed."""

import math
import sqlite3
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np
from PIL import Image

from dsfforza.build import fh4 as command
from dsfforza.convert import fh4 as probe
from dsfforza.convert import forza_materials as fm


def colours(*, secondary=False):
    header = bytearray(44)
    header[:6] = b"burG\x01\x01"
    header[20:26] = b"LCNM\x01\x01"
    struct.pack_into("<I", header, 28, len(header))
    ref = b"metallic.materialbin"
    layer = struct.pack("<I3fB", 29, 1, 0.5, 0, len(ref)) + ref
    if secondary:
        layer = struct.pack("<I3fB", 3840, 0, 0, 0, len(ref)) + ref + layer
    body = bytes([1, 2 if secondary else 1]) + layer
    struct.pack_into("<III", header, 32, len(header), len(body), len(body))
    return header + body + bytes((-len(body)) % 4)


def clip(codec=0, src=0):
    data = bytearray(484)
    data[:16] = bytes.fromhex("e59b495e6f631f141e13eba990beedc4")
    struct.pack_into("<9I", data, 104, codec, 456, 16, 16, 0, 0, 0, 472, 1)
    struct.pack_into("<III", data, 472, src, 0, 8)
    struct.pack_into("<10I", data, 32, 7, len(data), zlib.crc32(data[104:]), 72, 8, 0, 0, 0, 0, 0x80000039)
    return data


class Native(unittest.TestCase):
    def test_stock_requires_stock_parent_and_keeps_wheels(self):
        upgrades = {i: Obj(id=i, is_stock=i != 2, parent_is_stock=i != 3) for i in (1, 2, 3)}
        models = [Obj(upgrade_ids=ids, model=i) for i, ids in enumerate([[1, 2], [2], [3], [1]])]
        scene = Obj(
            parts=[Obj(models=["fixed"])],
            part_brakes=None,
            upgradable_parts=[Obj(upgrades=upgrades, models=models)],
            part_wheels=Obj(models=["wheel"]),
        )
        self.assertEqual(list(probe.stock(scene)), ["fixed", 0, 3, "wheel"])

    def test_part_aliases_and_optional_brakes(self):
        for name in ("gauges", "seats", "seat", "interior"):
            self.assertEqual(probe.section_name(name, "test"), "interior")
        self.assertEqual(probe.section_name("bumperr", "test"), "bumperRa")
        plate = [Obj(type=name, draw_groups=1) for name in ("plate", "plates")]
        lf = Obj(bone_name="spindleLF", draw_groups=0, type="Wheels", transform=np.eye(4))
        scene = Obj(parts=[Obj(models=plate)], upgradable_parts=[], part_wheels=Obj(models=[lf]), part_brakes=None)
        spec = Obj(tyre=(205, 45, 17), tyre_model="c")
        lib = Obj(model=lambda _: Obj(set_weights=lambda *_: None), read=lambda x: x)
        with tempfile.TemporaryDirectory() as tmp:
            cars = Path(tmp)
            folder = cars / "_library/scene/tires"
            folder.mkdir(parents=True)
            with zipfile.ZipFile(folder / "tire_c.zip", "w") as z:
                z.writestr("tireL_c.modelbin", b"")
            self.assertEqual([m[0] for m in probe.models(lib, scene, cars, spec)], ["TireCompound"])
            scene.part_brakes = Obj(
                models=[Obj(bone_name="spindleLF", path="Rotor", levels_of_detail=1, transform=np.eye(4))]
            )
            self.assertEqual([m[0] for m in probe.models(lib, scene, cars, spec)], ["TireCompound", "Brakes"])

    def test_fixed_bezel_cannot_rebind_popup(self):
        hinge = np.eye(4)
        hinge[3, :3] = [1, 2, 3]
        bones = [Obj(name="boneHeadlightL", transform=hinge), Obj(name="<root>", transform=np.eye(4))]
        model = Obj(skeleton=Obj(bones=bones))
        pivots = {}

        def bind(index):
            return probe.section_for_mesh(
                "PrimaryLights", "headlightl", model, Obj(bone_index=index), pivots, articulated=True
            )

        self.assertEqual(bind(0), "headlightL")
        self.assertEqual(bind(1), "body")
        self.assertEqual(pivots, {"headlightL": (1, 2, -3)})
        hinge[3, 0] = 2
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            bind(0)

    def test_tilted_needle_parent_frame(self):
        # 90 degrees about X at rest, then another 90 about Y in the parent.
        first = np.array([1.0, 0, 0, 1]) / math.sqrt(2)
        last = np.array([1.0, 1, -1, 1]) / 2
        axis, sweep = probe.needle_arc(first * 1.00001, last, np.diag([1, 1, -1, 1]))
        np.testing.assert_allclose(axis, [0, -1, 0])
        self.assertAlmostEqual(sweep, 90)
        # Nearly identical controls with an unnormalised dot above one.
        axis, sweep = probe.needle_arc(np.array([0, 0, 0, 1.001]), np.array([0, 0, 1e-6, 1.001]), np.eye(4))
        self.assertTrue(math.isfinite(sweep))

    def test_gauge_slot_is_bounded_and_unique(self):
        sheet = probe.Sheets(None)
        tex = Obj(path="a_gauges_diff")
        mat = Obj(name="dial", params=Obj(parameters={probe.DIFFUSE: tex}))
        model = Obj(uvs=[[(-1, 4), (2, -1)]])
        with patch.object(sheet, "texture", return_value=Image.new("RGBA", (1, 1))):
            uv = np.array(sheet.uv(mat, model, 0, 2)) * probe.SIZE
            np.testing.assert_allclose(uv, [[0.5, 0.5], [2047.5, 1023.5]])
            tex.path = "b_gauges_diff"
            with self.assertRaisesRegex(ValueError, "Multiple textures"):
                sheet.uv(mat, model, 0, 2)

    def test_scaled_scene_atlas(self):
        pixel = bytes((255, 128, 64, 57))
        folder = Path("fh4")
        with fm.scene_atlas(folder, 1, 1, pixel):
            cache = fm.AtlasCache(folder.resolve(), read_only=True)
            scaled = cache.get(fm.scaled_family(fm.WHEEL, 0.5))[2]
            self.assertEqual(list(scaled), [*fm.scale_texels(list(pixel[:3]), 0.5), 57])
            self.assertEqual(cache.get(fm.WHEEL)[2], pixel)

    def test_archive_spelling_is_canonical(self):
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(Path(tmp) / "ABC_Car_00.zip", "w"):
                pass
            args = Obj(
                car="abc_car_00",
                cars=Path(tmp),
                db=None,
                year=2000,
                make="ABC",
                model="Car",
                tyre=(205, 45, 17),
                tyre_model="c",
                host=1,
                speed_kmh=None,
                tach_rpm=None,
            )
            with patch.object(command, "reader"), patch.object(command, "scene_file", return_value=Obj(ordinal=17)):
                self.assertEqual(command.specification(args).media, "ABC_Car_00")

    def test_palette(self):
        (colour,) = probe.palette(colours())
        self.assertEqual(colour.rgb, (255, 128, 0))
        self.assertTrue(colour.metallic)
        self.assertEqual(probe.palette(colours(secondary=True)), [colour])
        for bad in [b"", colours()[:32], colours()[:-1], colours() + b"x"]:
            with self.assertRaises(ValueError):
                probe.palette(bad)

    def test_raw_granny(self):
        self.assertEqual(probe.ClipData(clip()).ptr(0), 8)
        corrupt = clip()
        corrupt[-1] ^= 1
        for bad in [b"", corrupt, clip(codec=2), clip(src=9)]:
            with self.assertRaises(ValueError):
                probe.ClipData(bad)

    def test_geometry(self):
        points = [(1.0, 2.0, 3.0), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)]
        faces = [(0, 2, 1)]
        model = Obj(process_mesh=lambda _: (None, faces, points, points, 5, None))
        mesh = Obj(name="test")
        xyz, normals, start, indices = probe.decode(model, mesh, 0.5)
        self.assertEqual(start, 5)
        self.assertEqual(xyz[0].tolist(), [-0.5, 3, 2])
        self.assertEqual(normals[0].tolist(), [-1, 3, 2])
        self.assertEqual(indices.tolist(), [0, 2, 1])
        for bad in [(0, 2, 3), (-1, 1, 2), (0, 1)]:
            faces[0] = bad
            with self.assertRaises(ValueError):
                probe.decode(model, mesh)

    def test_headlamp_glass_stays_with_cover(self):
        self.assertEqual(probe.section_name("PrimaryLights", "glasslhl"), "headlightL")
        self.assertEqual(probe.section_name("PrimaryLights", "headlightr"), "headlightR")
        self.assertEqual(probe.section_name("BumperR", "trunkbay"), "body")

    def test_gauges_keep_long_arc(self):
        angle = math.radians(250) / 2
        q = np.array([[0, 0, 0, 1], [0, 0, -math.sin(angle), math.cos(angle)]])
        track = Obj(orientation=Obj(controls=q))
        pivots = dict.fromkeys(["tach", "speed"], (0, 0, 0))
        with patch.object(probe, "motion", return_value=(1, track, np.eye(4))):
            result = dict(probe.gauges(None, pivots, {"speed_min": None, "tach_min": None}, 180, 9000))
        for gauge, _ in result.values():
            self.assertAlmostEqual(gauge.sweep_deg, 250)

    def test_explicit_metadata_and_ordinal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cars.slt"
            db = sqlite3.connect(path)
            db.executescript("""
             CREATE TABLE Data_Car(Id, MediaName, Year, FrontTireWidthMM,FrontTireAspect,FrontWheelDiameterIN,RearTireWidthMM,RearTireAspect,RearWheelDiameterIN);
             INSERT INTO Data_Car VALUES (7,'TEST_01',2001,195,55,15,195,55,15);
             INSERT INTO Data_Car VALUES (8,'TEST_02',2002,195,55,15,205,50,15);
             CREATE TABLE List_UpgradeTireCompound(Ordinal,IsStock,TireModelName);
             INSERT INTO List_UpgradeTireCompound VALUES (7,0,'other'),(7,1,'WET_c');
            """)
            db.close()
            self.assertEqual(command.database_spec(path, "test_01", 7), (2001, (195, 55, 15), "WET_c"))
            with self.assertRaisesRegex(ValueError, "unique"):
                command.database_spec(path, "TEST_01", 8)
            with self.assertRaisesRegex(ValueError, "Staggered"):
                command.database_spec(path, "TEST_02", 8)

    def test_source_atlas_scope_and_copy(self):
        folder = Path("fh4")
        pixel = bytes((255, 128, 64, 255))
        with fm.scene_atlas(folder, 1, 1, pixel):
            self.assertIsNone(fm.decoded_atlas(Path("fh1")))
            a = fm.AtlasCache(folder)
            a.get(fm.WHEEL)[2][0] = 0
            self.assertEqual(fm.AtlasCache(folder, read_only=True).get(fm.WHEEL)[2], pixel)
            with self.assertRaises(RuntimeError), fm.scene_atlas(folder, 1, 1, bytes(4)):
                raise RuntimeError()
            self.assertEqual(fm.decoded_atlas(folder)[2], pixel)
        self.assertIsNone(fm.decoded_atlas(folder))

    def test_no_implicit_mazda_defaults(self):
        self.assertEqual(dict(probe.gauges(None, {}, {}, None, None)), {})
        args = command.parser().parse_args(
            [
                "build",
                "cars",
                "--car",
                "TEST_01",
                "--host",
                "15",
                "--make",
                "Test",
                "--model",
                "T",
                "--tyre",
                "195",
                "55",
                "15",
                "--out",
                "out",
            ]
        )
        self.assertIsNone(args.year)
        self.assertIsNone(args.tyre_model)
        self.assertIsNone(args.speed_kmh)

    def test_shared_left_and_right_marker_geometry(self):
        xyz = np.array([[-1, 0, 0], [-2, 0, 0], [-1, 1, 0], [1, 0, 0], [2, 0, 0], [1, 1, 0]])
        left, right = list(probe.indicator_faces(xyz, np.array([2, 1, 0, 3, 5, 4])))
        self.assertEqual(left[0], "indicator_left")
        self.assertEqual(right[0], "indicator_right")
        self.assertEqual(left[1][left[2]].tolist(), [2, 1, 0])
        self.assertEqual(right[1][right[2]].tolist(), [3, 5, 4])
        with self.assertRaises(ValueError):
            list(probe.indicator_faces(xyz, np.array([0, 1, 4])))

    def test_material_functions(self):
        def material(name):
            return Obj(name=name, params=Obj(shader_name="lighting_ch1simple", parameters={}))

        self.assertEqual(probe.role("PrimaryLights", "headlightl", material("lbk_002(headlight)")), "oldhead")
        self.assertEqual(probe.role("SecondaryLights", "taillightl", material("lbk_003(reverse)")), "reverse_light")
        self.assertEqual(probe.role("SecondaryLights", "taillightchmsl", material("lbk_001")), "tail_light")

    def test_priority_is_by_media_not_model(self):
        old = [
            {"game": "FH1", "media": "TEST_01"},
            {"game": "FM4", "media": "TEST_01"},
            {"game": "FM4", "media": "TEST_02"},
        ]
        new = [{"game": "FH4", "media": "Test_01"}, {"game": "FH4", "media": "TEST_03"}]
        self.assertEqual(command.preferred(old, new), old[2:] + new)
        with self.assertRaises(ValueError):
            command.preferred(old, new + new)

    def test_repeat_preserves_edges_and_gradient(self):
        xyz = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], float)
        normals = np.tile([0, 0, 1.0], (3, 1))
        idx = np.array([0, 1, 2])
        self.assertTrue(np.array_equal(probe.tiled_uv(xyz, normals, idx, xyz[:, :2])[3], xyz[:, :2]))
        points, _, faces, uv = probe.tiled_uv(xyz, normals, idx, xyz[:, :2] * 4 - 1)
        self.assertTrue(np.all((uv >= 0) & (uv <= 1)))
        triangles = faces.reshape(-1, 3)
        a, b, c = points[triangles].transpose(1, 0, 2)
        self.assertAlmostEqual(np.cross(b - a, c - a)[:, 2].sum() / 2, 0.5)
        np.testing.assert_allclose(np.diff(uv[triangles], axis=1), 4 * np.diff(points[triangles, :2], axis=1))

    def test_tiled_heater_stripes(self):
        points = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], float)
        normals = np.tile([0, 0, 1.0], (4, 1))
        mask = np.array([[0], [255], [0], [0]])
        xyz, nrm, idx = probe.heater_lines(points, normals, np.array([0, 1, 2, 2, 1, 3]), points[:, 1] * 2 - 1, mask)
        a, b, c = xyz[idx.reshape(-1, 3)].transpose(1, 0, 2)
        self.assertAlmostEqual(np.cross(b - a, c - a)[:, 2].sum() / 2, 0.25)
        self.assertTrue(np.all(nrm[:, 2] == 1))
