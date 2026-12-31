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
        spec = Obj(tyre=(205, 45, 17), rear_tyre=None, tyre_model="c")
        lib = Obj(model=lambda _: Obj(set_weights=lambda *_: None), read=lambda x: x)
        with tempfile.TemporaryDirectory() as tmp:
            cars = Path(tmp)
            folder = cars / "_library/scene/tires"
            folder.mkdir(parents=True)
            with zipfile.ZipFile(folder / "tire_c.zip", "w") as z:
                z.writestr("tireL_c.modelbin", b"")
            tyres = probe.tyre_sources(cars, spec)
            self.assertEqual([m[0] for m in probe.models(lib, scene, tyres, spec)], ["TireCompound"])
            scene.part_brakes = Obj(
                models=[Obj(bone_name="spindleLF", path="Rotor", levels_of_detail=1, transform=np.eye(4))]
            )
            self.assertEqual([m[0] for m in probe.models(lib, scene, tyres, spec)], ["TireCompound", "Brakes"])

    def test_skip_only_embedded_us_plate_hardware(self):
        def mesh(name, material, lod, render_pass=0x11):
            return Obj(name=name, material_id=material, levels_of_detail=lod, render_pass=render_pass)

        hardware = [
            mesh("PlatelightUS_a_LOD3", 0, 16),
            mesh("PlatelightUS_a_LOD3", 1, 16, 0x3C),
            mesh("PLATELIGHTUS_a_LOD4", 0, 32),
            mesh("PLATELIGHTUS_a_LOD4", 1, 32, 0x3C),
            mesh("PlatelightUS_a_LOD5", 1, 64, 0x3C),
        ]
        keep = [
            mesh("taillightC_a_LOD3", 2, 16),
            mesh("taillightCBulbs_a_LODS0", 3, 3, 0x3C),
            mesh("taillightL_a_LOD4", 1, 32),
            mesh("PlatelightUSCustom_a_LOD5", 0, 64),
        ]
        materials = [Obj(name=name) for name in ("blkPlastic_SGL", "Plate_Light", "chrome", "gls_lightbulb")]
        model = Obj(meshes=hardware + keep, materials=materials, draw_groups=1)
        selected = list(probe.selected_meshes("SecondaryLights", model, 127, set()))
        self.assertEqual([m for m, *_ in selected], keep)
        self.assertEqual([lods for _, _, _, lods, _ in selected], [[3], [1], [4], [5]])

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
                rear_tyre=None,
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
        with patch.object(probe.clips, "motion", return_value=(1, track, np.eye(4))):
            result = dict(
                probe.gauges(probe.dial_inputs(None, 180, 9000), pivots, {"speed_min": None, "tach_min": None})
            )
        self.assertEqual(set(result), {"speed", "tach"})
        for gauge, _ in result.values():
            self.assertAlmostEqual(gauge.sweep_deg, 250)

    def test_optional_dials_are_independent_and_printed_limit_wins(self):
        controls = np.array([[0, 0, 0, 1], [0, 0, 1, 0]], dtype=float)
        clip = (1, Obj(orientation=Obj(controls=controls)), np.eye(4))
        scales = {"speed": (150, 1 / 150), "tach": (8, 1 / 8)}
        with patch.object(probe.fh4_gsf, "read_archive", return_value=scales):
            with patch.object(probe.clips, "motion", return_value=clip):
                inputs = probe.dial_inputs(None, 180, None)
                self.assertAlmostEqual(inputs["speed"][2], 180 / 1.609344)
                self.assertIn("printed", inputs["speed"][3])
                self.assertEqual(inputs["tach"][2], 8000)
                self.assertIn("GSF", inputs["tach"][3])
            with patch.object(probe.clips, "motion", side_effect=[ValueError("missing"), clip]):
                self.assertEqual(set(probe.dial_inputs(None, None, None)), {"tach"})
            with (
                patch.object(probe.clips, "motion", side_effect=ValueError("missing")),
                self.assertRaisesRegex(ValueError, "missing"),
            ):
                probe.dial_inputs(None, 180, None)

    def test_needle_requires_matching_bone_and_one_pivot(self):
        def mesh(name, index):
            return Obj(name=name, bone_index=index, material_id=0, render_pass=16, levels_of_detail=2)

        def bone(name, x):
            return Obj(name=name, transform=[None, None, None, (x, 0, 0, 1)])

        bones = [bone("boneSpeed", 0), bone("boneTach", 1), bone("boneSpeed", 2)]
        model = Obj(
            draw_groups=2, materials=[None], skeleton=Obj(bones=bones), meshes=[mesh("speed_0", 0), mesh("tach_0", 1)]
        )
        parts = [("Dash", model, 2, 0, False)]
        inputs = {"speed", "tach"}
        with patch.object(probe.clips, "role", return_value="gauge_emissive"):
            self.assertEqual(set(probe.dial_bindings(parts, inputs)), inputs)
            model.meshes.append(mesh("speed_1", 2))
            self.assertEqual(set(probe.dial_bindings(parts, inputs)), {"tach"})
            model.meshes[-1] = mesh("speed_1", -1)
            self.assertEqual(set(probe.dial_bindings(parts, inputs)), {"tach"})
            model.meshes[-1] = mesh("speed_1", 1)
            self.assertEqual(probe.dial_bindings(parts, inputs), {})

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
            self.assertEqual(command.database_spec(path, "test_01", 7), (2001, (195, 55, 15), (195, 55, 15), "WET_c"))
            with self.assertRaisesRegex(ValueError, "unique"):
                command.database_spec(path, "TEST_01", 8)
            self.assertEqual(command.database_spec(path, "TEST_02", 8), (2002, (195, 55, 15), (205, 50, 15), None))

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
        self.assertEqual(dict(probe.gauges({}, {}, {})), {})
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

    def test_preferred_drops_exact_make_year_model_duplicates_only(self):
        base = [
            {"game": "FH1", "media": "FIA_595_68", "make": "ABARTH", "year": 1968, "model": "595 ESSEESSE"},
            {"game": "FH1", "media": "FOR_ShelbyGT500_13", "make": "FORD", "year": 2013, "model": "SHELBY GT500"},
            {"game": "FH1", "media": "AUS_MiniCooperS_65", "make": "MINI", "year": 1965, "model": "COOPER S"},
            {"game": "FH1", "media": "AUS_ShowCaseMiniCooperS_65", "make": "MINI", "year": 1965, "model": "COOPER S"},
            {"game": "FH1", "media": "VW_IECorrado_95", "make": "VOLKSWAGEN", "year": 1995, "model": "CORRADO VR6"},
            {"game": "FM4", "media": "POR_Alias_12", "make": "POR", "year": 2012, "model": "911 GT2 RS"},
            # Distinct trims / years / makes must stay.
            {"game": "FH1", "media": "PEU_ShowCase205T16_84", "make": "PEUGEOT", "year": 1984, "model": "205 TURBO 16"},
            {"game": "FM4", "media": "FIA_595_69", "make": "ABARTH", "year": 1969, "model": "595 ESSEESSE"},
        ]
        additions = [
            {"game": "FH4", "media": "FIA_595SS_68", "make": "Abarth", "year": 1968, "model": "595 esseesse"},
            {"game": "FH4", "media": "FOR_MustangGT500_13", "make": "Ford", "year": 2013, "model": "Shelby GT500"},
            {"game": "FH4", "media": "MIN_CooperS_65", "make": "MINI", "year": 1965, "model": "Cooper S"},
            {"game": "FH4", "media": "VW_Corrado_95", "make": "Volkswagen", "year": 1995, "model": "Corrado VR6"},
            {"game": "FH4", "media": "POR_911GT2RS_12", "make": "Porsche", "year": 2012, "model": "911 GT2 RS"},
            {
                "game": "FH4",
                "media": "PEU_205T16_HE_84",
                "make": "Peugeot",
                "year": 1984,
                "model": "205 Turbo 16 Forza Edition",
            },
            # Two distinct FH4 media editions sharing (make, year, model) stay intact.
            {"game": "FH4", "media": "AUS_FX4_64", "make": "Austin", "year": 1964, "model": "FX4 Taxi"},
            {"game": "FH4", "media": "AUS_FX4_Stories_64", "make": "Austin", "year": 1964, "model": "FX4 Taxi"},
        ]
        selected = command.preferred(base, additions)
        self.assertEqual(
            [r["media"] for r in selected], ["PEU_ShowCase205T16_84", "FIA_595_69"] + [r["media"] for r in additions]
        )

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

    def test_priority_preserves_ids_and_recycles_last(self):
        rows = [
            {"media": m, "game": g} for g, m in (("FM4", "Z"), ("FH4", "A"), ("FH4", "B"), ("FH1", "C"), ("FH4", "D"))
        ]
        old = {"forza.fh1.a": 5, "forza.fm4.Z": 6, "forza.fh4.B": 7, "forza.fh1.C": 8}
        chosen, ids, omitted = command.roster_plan(rows, old, [5, 6, 7, 8])
        self.assertEqual([r["media"] for r in chosen], ["A", "B", "D", "Z"])
        self.assertEqual(ids, {"forza.fh4.A": 5, "forza.fm4.Z": 6, "forza.fh4.B": 7, "forza.fh4.D": 8})
        self.assertEqual(omitted, [rows[3]])
        self.assertEqual(command.roster_plan(rows, old, [5, 6, 7, 8, 9])[1]["forza.fh4.D"], 9)
        with self.assertRaisesRegex(ValueError, "FH4 alone"):
            command.roster_plan(rows, old, [1, 2])

    def test_dashboard_must_be_outside_both_spans(self):
        hubs = [(-1, 0, -2), (1, 0, 2)]
        points = np.array([[6.91, 0.75, -5.05], [6.92, 0.79, -5.0], [0, 0, 0]])
        self.assertTrue(probe.detached_dash(points, [0, 1], hubs))
        self.assertFalse(probe.detached_dash(points, [0, 1, 2], hubs))
        points[0, 0] = 0.5
        self.assertFalse(probe.detached_dash(points, [0, 1], hubs))

    def test_draw_limit_preserves_ranges_and_lod_references(self):
        from dsfforza.convert.forza2dsf.builder import Builder, NewSub

        b = Builder(bytes(4))
        limit = 3 * 65535
        a = NewSub(b.new_uid(), b"mat", 32, 150, 60, limit, 5)
        c = NewSub(b.new_uid(), b"trim", 16, 30, 60 + limit, limit + 3, 4)
        b.subs = [a, c]
        lods = {0: {4: [a, c], 8: [c]}}
        b.split_scene_draws(lods)
        self.assertEqual([s.index_count for s in b.subs], [limit, limit, 3])
        self.assertEqual(len({s.uid for s in b.subs}), 3)
        self.assertEqual(lods[0][4], b.subs)
        self.assertEqual(lods[0][8], b.subs[1:])
        last = b.subs[-1]
        self.assertEqual(
            (last.first_index, last.base_vertex, last.material, last.flag), (60 + 2 * limit, 30, b"trim", 4)
        )

    def test_cross_archive_material_and_guid(self):
        import contextlib

        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            cars = Path(tmp)
            name = "base_15_diff_3421df16-8859-4e0d-9f80-4ad4070918fb.swatchbin"
            with zipfile.ZipFile(cars / "Base_15.zip", "w") as z:
                z.writestr("textures/" + name, b"symbols")
                z.writestr("materials/a.materialbin", b"base")
            car = stack.enter_context(zipfile.ZipFile(cars / "Variant_15.zip", "w"))
            lib = probe.Library(stack, cars, car, {"MaterialInstance": type("Material", (), {})}, "Variant_15")
            self.assertEqual(lib.read("game:/media/cars/base_15/materials/a.materialbin"), b"base")
            self.assertEqual(lib.read("game:/media/cars/_library/textures/alt/" + name), b"symbols")
            with self.assertRaises(KeyError):
                lib.read("game:/media/cars/_library/textures/alt/" + name.replace("3421", "1111"))

    def test_fleet_specs(self):
        row = {
            "media": "CAR_One_16",
            "ordinal": 1,
            "make": "Car",
            "model": "One",
            "year": 2016,
            "host": 278,
            "tyre": [205, 55, 16],
            "tyre_model": "c",
            "provenance": "test",
            "speed_kmh": None,
            "tach_rpm": None,
        }
        self.assertEqual(command.fleet_specs([row])[0].media, row["media"])
        for bad in (
            {"media": "../tmp"},
            {"tyre_model": "x/y"},
            {"tyre": [205]},
            {"rear_tyre": [0, 1, 2]},
            {"year": True},
        ):
            with self.assertRaises(ValueError):
                command.fleet_specs([row | bad])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            command.fleet_specs([row, row | {"media": "car_one_16"}])

    def test_dxgi_srgb_relabels_only_the_decoder_copy(self):
        data = bytearray(148)
        data[84:88] = b"DX10"
        for fmt in (72, 75, 78):
            struct.pack_into("<I", data, 128, fmt)
            sheet = probe.Sheets({"Texture": Obj(from_path=lambda _: Obj(buffer=data))})
            with patch.object(Image, "open", side_effect=lambda file: file.getvalue()) as decoder:
                relabelled = sheet.texture("art")
            decoder.assert_called_once()
            self.assertEqual(data[128], fmt)
            self.assertEqual(relabelled[128], fmt - 1)

    def test_spindle_layouts(self):
        p = {"hubLF": (-1, 0, 2), "hubRF": (1, 0, 2), "hubLR": (-1, 0, -2), "hubRR": (1, 0, -2)}

        def dims():
            wheels = [Obj(bone_name=k, transform=[None, None, None, v]) for k, v in p.items()]
            with (
                patch.object(probe.wheels, "tyre_size", return_value=(0.4, 0.3)),
                patch.object(probe.wheels, "tyre_centre", return_value=(0, 0, 0)),
            ):
                return probe.dimensions(Obj(part_wheels=Obj(models=wheels)), [])

        self.assertIsNone(dims().middle_axle)
        p["spindleLM"] = (-1, 0, -0.75)
        with self.assertRaisesRegex(ValueError, "layout"):
            dims()
        p["spindleRM"] = (1, 0, -0.75)
        self.assertEqual(dims().middle_axle, (2, 0.75))

    def test_variant_bindings(self):
        model = Obj(skeleton=Obj(bones=[Obj(name="boneSteeringWheelSpindle")]))
        self.assertEqual(
            probe.section_for_mesh("Dash", "steering", model, Obj(bone_index=0), {}, articulated=False),
            "steering_wheel",
        )
        self.assertEqual(probe.part_type("Primary_lights"), "PrimaryLights")
        self.assertEqual(probe.part_type("Secondary_lights"), "SecondaryLights")
        self.assertEqual(
            probe.lamp_role(
                "SecondaryLights", "taillightlbulbs", "gls_lightbulb_custom_tail", "gls_ch1glossopacityemissive"
            ),
            "drlred",
        )
        self.assertEqual(
            probe.lamp_role(
                "PrimaryLights", "headlightl", "lights_smooth_ch1_custom_headhigh", "lbk_ch1normal_ch1illumination"
            ),
            "oldhead",
        )

    def test_signed_mask(self):
        header = bytearray(148)
        struct.pack_into("<II", header, 12, 1, 4)
        selectors = 0 | (1 << 3) | (6 << 6) | (7 << 9)
        image = probe.signed_mask(header + struct.pack("<bb", -127, 127) + selectors.to_bytes(6, "little"))
        self.assertEqual(list(image.tobytes()), [0, 255, 0, 255])

    def test_sheet_plan_separates_different_art(self):
        sheet = probe.Sheets(None)

        def art(path):
            return Obj(name="symbols", params=Obj(parameters={probe.DIFFUSE: Obj(path=path)}))

        mats = [art("a"), art("b"), art("A")]
        model = Obj(
            materials=mats,
            meshes=[
                Obj(name="dash", material_id=i, render_pass=16, levels_of_detail=lod)
                for i, lod in enumerate((2, 64, 2))
            ],
            uvs=[[(0, 0), (1, 1)]],
        )
        sheet.plan([("Dash", model, 66, 0)], set())
        with patch.object(sheet, "texture", return_value=Image.new("RGBA", (1, 1))):
            a, b, c = [sheet.uv(mat, model, 0, 2) for mat in mats]
        self.assertEqual(a, c)
        self.assertLess(a[1][0], b[0][0])
        self.assertEqual(len(sheet.images), 2)

    def test_shader_bound_glass_and_lamps(self):
        glass = Obj(name="gls_clear", params=Obj(shader_name="car_windsheild", parameters={}))
        self.assertEqual(probe.role("Platform", "glassf", glass), "frontwindow")
        self.assertEqual(
            probe.lamp_role("PrimaryLights", "headlightl", "lbk_smoothchrome", "lighting_ch1normlite_ch1mask"),
            "oldhead",
        )
        self.assertEqual(
            probe.lamp_role("SecondaryLights", "taillightr", "reverser", "lighting_ch1simple"), "reverse_light"
        )
        self.assertEqual(
            probe.lamp_role("SecondaryLights", "taillightl", "braketaill", "lighting_ch1simple"), "drlbrakered"
        )

    def test_tiled_heater_stripes(self):
        points = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], float)
        normals = np.tile([0, 0, 1.0], (4, 1))
        mask = np.array([[0], [255], [0], [0]])
        xyz, nrm, idx = probe.heater_lines(points, normals, np.array([0, 1, 2, 2, 1, 3]), points[:, :2] * 2 - 1, mask)
        a, b, c = xyz[idx.reshape(-1, 3)].transpose(1, 0, 2)
        self.assertAlmostEqual(np.cross(b - a, c - a)[:, 2].sum() / 2, 0.25)
        self.assertTrue(np.all(nrm[:, 2] == 1))

    def test_rear_heater_samples_scaled_source_v(self):
        mask = np.zeros((32, 2), np.uint8)
        mask[12:14] = 255
        params = {
            probe.OPACITY: Obj(path="defrostlines_001_opac"),
            3417561480: Obj(value=True),
            1334899531: Obj(value=(0.0, 2.75)),
        }
        mat = Obj(name="lines", params=Obj(shader_name="ch1_alphablend", parameters=params))
        points = np.eye(3)
        sheets = probe.Sheets(None)
        with (
            patch.object(probe.mesh, "decode", return_value=(points, points, 1, np.arange(3))),
            patch.object(probe.sheets, "swatch", return_value=(255, 255, 255)),
            patch.object(sheets, "texture", return_value=Image.fromarray(mask)) as texture,
        ):
            # E63 S: (1 - 0.5) * 2.75 wraps to 12/32. Scaling before
            # undoing the reader's flip would sample a transparent row.
            model = Obj(uvs=[[(0, 0)] + [(0, 0.5)] * 3])
            _, _, indices, atlas = probe.mesh_data(model, None, mat, "glassrint", 0, sheets)
            np.testing.assert_array_equal(indices, [0, 1, 2])
            self.assertFalse(atlas)

            # The reader seeds UVs with integer zeros. Source V 1 wraps
            # to the same first opaque row after multiplying by 1.375.
            model.uvs[0][1:] = [(0, 0)] * 3
            params[1334899531].value = (0.0, 1.375)
            _, _, indices, _ = probe.mesh_data(model, None, mat, "glassr", 0, sheets)
            np.testing.assert_array_equal(indices, [0, 1, 2])

            # NSX-R GT: zero is a real scale. Unit V would retain this triangle.
            model.uvs[0][1:] = [(0, 0.6)] * 3
            params[1334899531].value = (0.0, 0.0)
            _, _, indices, _ = probe.mesh_data(model, None, mat, "glassr", 0, sheets)
            self.assertEqual(len(indices), 0)

            # Unit-scale two-dimensional art keeps its original atlas UVs.
            mask[12, 0] = 0
            texture.return_value = Image.fromarray(mask)
            params[1334899531].value = (1, 1)
            _, vertices, indices, atlas = probe.mesh_data(model, None, mat, "glassr", 0, sheets)
            self.assertTrue(atlas)
            np.testing.assert_array_equal(indices, [0, 1, 2])
            original = probe.atlas_uv(np.array(model.uvs[0][1:]), *probe.ART["heater_mask"][1:])
            self.assertEqual([v.uv0 for v in vertices], original)

    def test_scaled_heater_grid(self):
        # One row and one column. The intersection must only be drawn once.
        mask = np.zeros((4, 4), np.uint8)
        mask[1, :] = mask[:, 1] = 255
        params = {
            probe.OPACITY: Obj(path="defrostlines_005_opac"),
            probe.HEATER_MASK_ENABLED: Obj(value=True),
            probe.HEATER_TILING: Obj(value=(3.25, 1.1)),
        }
        mat = Obj(name="lines", params=Obj(shader_name="ch1_alphablend", parameters=params))
        points = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], float)
        normals = np.tile([0, 0, 1.0], (4, 1))
        faces = np.array([0, 1, 2, 2, 1, 3])
        stored = np.array([[0, 1], [1, 1], [0, 0], [1, 0]])
        model = Obj(uvs=[stored.copy()])
        sheets = probe.Sheets(None)
        with (
            patch.object(probe.mesh, "decode", return_value=(points, normals, 0, faces)),
            patch.object(probe.sheets, "swatch", return_value=(30, 20, 10)),
            patch.object(sheets, "texture", return_value=Image.fromarray(mask)) as texture,
        ):
            xyz, _, indices, atlas = probe.mesh_data(model, None, mat, "glassrint", 0, sheets)
            self.assertFalse(atlas)
            np.testing.assert_array_equal(model.uvs[0], stored)
            a, b, c = xyz[indices.reshape(-1, 3)].transpose(1, 0, 2)
            area = np.cross(b - a, c - a)[:, 2] / 2
            self.assertTrue((area > 0).all())
            # Three full columns and one row across the scaled square.
            self.assertAlmostEqual(area.sum(), 1 - (1 - 0.75 / 3.25) * (1 - 0.25 / 1.1))
            centres = (a + b + c)[:, :2] / 3
            u, v = np.floor(centres * (3.25, 1.1) * 4).astype(int).T % 4
            self.assertTrue((mask[v, u] == 255).all())

            # A constant coordinate samples the mask. Zero is not a visibility flag.
            params[probe.HEATER_TILING].value = (0, 0)
            _, _, indices, _ = probe.mesh_data(model, None, mat, "glassr", 0, sheets)
            self.assertEqual(len(indices), 0)
            mask[[0, 0, -1, -1], [0, -1, 0, -1]] = 255
            texture.return_value = Image.fromarray(mask)
            _, _, indices, _ = probe.mesh_data(model, None, mat, "glassr", 0, sheets)
            self.assertEqual(len(indices), len(faces))

    @staticmethod
    def cutout_material():
        params = {
            probe.OPACITY: Obj(path="DefrostLines_002_opac"),
            4111874494: Obj(value=(0.04, 0.024, 0.021, 1)),
            94634471: Obj(value=False),
            2560295535: Obj(value=False),
            2797540840: Obj(value=True),
            1334899531: Obj(value=(1, 1)),
        }
        return Obj(name="defrost", params=Obj(shader_name="int_ch1_normdiffuseopacity", parameters=params))

    def test_cutout_heater_uses_only_the_inward_cockpit_draw(self):
        mat = self.cutout_material()
        params = mat.params.parameters
        mesh = Obj(name="glassr_a", render_pass=0x38, levels_of_detail=2, material_id=0)
        model = Obj(draw_groups=39, meshes=[mesh], materials=[mat])
        self.assertEqual(list(probe.selected_meshes("Windows", model, 2, set())), [(mesh, "glassr", mat, [1], False)])
        mesh.name = "glassrint_a"
        self.assertEqual(
            list(probe.selected_meshes("InteriorWindows", model, 2, set())), [(mesh, "glassrint", mat, [], True)]
        )
        self.assertFalse(probe.cutout_heater("glassfint", mesh, mat))
        self.assertFalse(probe.cutout_heater("glassr", Obj(render_pass=0x3C), mat))
        for key in params:
            with self.subTest(missing=key), patch.dict(params):
                del params[key]
                self.assertFalse(probe.driver_draw("InteriorWindows", "glassrint", mesh, mat, set()))
        for key in (94634471, 2560295535, 2797540840):
            with self.subTest(switch=key), patch.dict(params, {key: Obj(value=not params[key].value)}):
                self.assertFalse(probe.cutout_heater("glassr", mesh, mat))
        params[probe.OPACITY].path = "rivet_opac"
        self.assertFalse(probe.cutout_heater("glassr", mesh, mat))

    def test_unit_cutout_heater_clips_a_pane_and_preserves_modelled_wires(self):
        mat = self.cutout_material()
        mesh = Obj(render_pass=0x38)
        sheets = probe.Sheets(None)
        mask = np.array([[0, 0], [255, 0]], np.uint8)
        points = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], float)
        normals = np.tile([0, 0, 1.0], (4, 1))
        faces = np.array([0, 1, 2, 2, 1, 3])

        def clip(part, uv):
            with (
                patch.object(probe.mesh, "decode", return_value=(points, normals, 0, faces)),
                patch.object(probe.sheets, "swatch", return_value=(57, 43, 40)),
                patch.object(sheets, "texture", return_value=Image.fromarray(mask)),
            ):
                xyz, _, indices, atlas = probe.mesh_data(Obj(uvs=[uv]), mesh, mat, part, 0, sheets)
            self.assertFalse(atlas)
            return xyz[indices]

        pane = clip("glassr", points[:, :2])
        np.testing.assert_array_equal(pane.min(0), [0, 0, 0])
        np.testing.assert_array_equal(pane.max(0), [0.5, 0.5, 0])
        np.testing.assert_array_equal(clip("glassrint", points[:, :2] / 4), points[faces])
        with self.assertRaisesRegex(ValueError, "Unsupported heater opacity mask"):
            mask[1, 0] = 127
            clip("glassr", points[:, :2])

    def test_scaled_grayscale_heater_keeps_atlas(self):
        points = np.eye(3)
        mask = np.array([[0, 0], [128, 0]], np.uint8)
        # Stored (0.5, 0.75) becomes source (1.625, 0.275), in tile (1, 0).
        uv = np.array([[0.5, 0.75]] * 3)
        _, _, indices, samples = probe.heater_geometry(points, points, np.arange(3), uv, mask, (3.25, 1.1))
        np.testing.assert_array_equal(indices, [0, 1, 2])
        np.testing.assert_allclose(samples, [[0.625, 0.725]] * 3)
        np.testing.assert_array_equal(uv, [[0.5, 0.75]] * 3)

    def test_disabled_heater_mask_keeps_unclipped_driver_draw(self):
        mesh = Obj(name="glassrint_a", render_pass=0x1C, levels_of_detail=2, material_id=0)
        params = {probe.HEATER_MASK_ENABLED: Obj(value=False), probe.HEATER_TILING: Obj(value=(1.0, 2.75))}
        mat = Obj(name="lines", params=Obj(shader_name="ch1_alphablend", parameters=params))
        model = Obj(draw_groups=2, meshes=[mesh], materials=[mat], uvs=[[(0, 0)] * 3])
        points = np.eye(3)
        for name, mask in (("001", [[0, 0], [255, 255]]), ("005", [[0, 255], [255, 0]])):
            params[probe.OPACITY] = Obj(path=f"defrostlines_{name}_opac")
            if name == "005":
                del params[probe.HEATER_TILING]  # Bypassed sampling needs no tiling input.
            sheets = probe.Sheets(None)
            with (
                self.subTest(name=name),
                patch.object(probe.mesh, "decode", return_value=(points, points, 0, np.arange(3))),
                patch.object(probe.sheets, "swatch", return_value=(30, 20, 10)),
                patch.object(sheets, "texture", return_value=Image.fromarray(np.array(mask, np.uint8))) as texture,
            ):
                self.assertTrue(probe.driver_draw("InteriorWindows", "glassrint", mesh, mat, set()))
                sheets.plan([("InteriorWindows", model, 2, 0)], set())
                xyz, vertices, indices, atlas = probe.mesh_data(model, mesh, mat, "glassrint", 0, sheets)
                texture.assert_not_called()
                self.assertNotIn("heater_mask", sheets.counts)
                self.assertFalse(atlas)
                self.assertEqual(sheets.cells, {(30, 20, 10): 0})
                np.testing.assert_array_equal(xyz, points)
                np.testing.assert_array_equal(indices, [0, 1, 2])
                self.assertEqual(len(vertices), 3)

    def test_incomplete_heater_binding_identifies_missing_parameter(self):
        params = {probe.OPACITY: Obj(path="defrostlines_001_opac"), probe.HEATER_TILING: Obj(value=(1.0, 2.75))}
        mat = Obj(name="lines", params=Obj(shader_name="ch1_alphablend", parameters=params))
        with self.assertRaisesRegex(ValueError, "lines.*3417561480"):
            probe.heater_mask("glassr", mat)
        params[probe.HEATER_MASK_ENABLED] = Obj(value=True)
        del params[probe.HEATER_TILING]
        with self.assertRaisesRegex(ValueError, "lines.*1334899531"):
            probe.heater_mask("glassr", mat)
