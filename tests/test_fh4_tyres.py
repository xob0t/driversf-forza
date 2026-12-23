"""Stock FH4 axle-specific library meshes and wheel attachments."""

import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

from dsfforza.convert import fh4
from dsfforza.convert.forza2dsf.conversion import _rear_wheel_for_lods
from dsfforza.convert.forza2dsf.materials import POSITION_SCALE
from dsfforza.formats.fh4_db import AxleLayout


def spindle(binding, x, z, path):
    return Obj(
        type="Wheels",
        bone_name=binding,
        draw_groups=1,
        levels_of_detail=127,
        path=path,
        transform=[None, None, None, (x, 0.1, z, 1)],
    )


def model(source):
    return Obj(
        source=source,
        set_weights=Mock(),
        skeleton=Obj(bones=[Obj(name="spindle", transform=[None, None, None, (0.1, 0, 0, 1)])]),
        materials=[Obj(name="wheel_badge3" if source == "badge" else "inner_rim")],
        meshes=[Obj(render_pass=16, levels_of_detail=3, material_id=0)],
    )


class StockWheels(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cars = Path(temp.name)
        self.path = self.cars / "_library/scene/tires/tire_pair.zip"
        self.path.parent.mkdir(parents=True)
        self.spec = Obj(tyre_model="pair", tyre=(235, 85, 16), rear_tyre=(475, 40, 16))
        self.lib = Obj(read=lambda name: name, model=model)
        self.front = spindle("hubLF", -0.9, 1.5, "front")
        self.right = spindle("hubRF", 0.9, 1.5, "front")
        self.left_rear = spindle("spindleLR", 1.1, -1.5, "rear")
        self.right_rear = spindle("spindleRR", -1.1, -1.5, "rear")
        self.scene = Obj(
            parts=[],
            upgradable_parts=[],
            part_brakes=None,
            part_wheels=Obj(models=[self.front, self.right, self.left_rear, self.right_rear]),
        )

    def parts(self, hidden=()):
        tyres = fh4.tyre_sources(self.cars, self.spec, hidden=hidden)
        return list(fh4.models(self.lib, self.scene, tyres, self.spec, hidden=hidden))

    def dims(self, **kwargs):
        with (
            patch.object(fh4, "tyre_size", return_value=(0.4, 0.235)),
            patch.object(fh4, "tyre_centre", return_value=(0, 0, 0)),
        ):
            return fh4.dimensions(self.scene, [], **kwargs)

    def test_both_pairs_are_unsigned(self):
        self.front.transform[3], self.right.transform[3] = self.right.transform[3], self.front.transform[3]
        d = self.dims()
        self.assertEqual((d.track_outer, d.rear_track_outer), (1.8, 2.2))

    def test_stock_track_overrides_scene_even_with_paired_wheels(self):
        layout = AxleLayout(1.7, 2.1, 3.2, -0.25, 0.35)
        d = self.dims(layout=layout)
        self.assertEqual((d.wheelbase, d.mid_z), (3.2, -0.25))
        self.assertEqual((d.track_outer, d.rear_track_outer), (1.7, 2.1))
        self.assertAlmostEqual(d.track, 1.7 - 0.235)
        self.scene.part_wheels.models.extend(
            [spindle("spindleLM", -1, -0.5, "rear"), spindle("spindleRM", 1, -0.5, "rear")]
        )
        self.assertEqual(self.dims(layout=layout).middle_axle, (2.1, 0.35))
        partial = AxleLayout(1.7, 2.1, 3.2, -0.25)
        self.assertEqual(self.dims(layout=partial).middle_axle, (2.1, 0.5))
        self.assertEqual(self.dims().middle_axle, (2, 0.5))

    def test_rotor_follows_local_rim_spindle(self):
        self.scene.part_brakes = Obj(models=[spindle("spindleLF", -0.65, 1.5, "rotor")])
        parts = list(fh4._wheel_models(self.lib, self.scene, b"tyre", self.spec.tyre, (), rear=False))
        self.assertEqual(parts[-1][0], "Brakes")
        self.assertAlmostEqual(parts[-1][3], 0.1 - 0.235 / 2)

    def test_rotor_uses_scene_offset_when_rim_is_hidden(self):
        self.front.draw_groups = 2
        self.scene.part_brakes = Obj(models=[spindle("spindleLF", -0.65, 1.5, "rotor")])
        parts = list(fh4._wheel_models(self.lib, self.scene, b"tyre", self.spec.tyre, (), rear=False))
        self.assertEqual([p[0] for p in parts], ["TireCompound", "Brakes"])
        self.assertAlmostEqual(parts[-1][3], -0.65 - (-0.9) - 0.235 / 2)

    def test_two_tyre_models_use_own_rims_and_morphs(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireLF_PAIR.modelbin", b"front tyre")
            z.writestr("tireLR_PAIR.modelbin", b"rear tyre")
        parts = self.parts()
        self.assertEqual([p[1].source for p in parts], ["front", b"front tyre", "rear", b"rear tyre"])
        self.assertEqual([p[4] for p in parts], [False, False, True, True])
        self.assertEqual([p[3] for p in parts], [-0.1175, -0.1175, -0.2375, -0.2375])
        for index, width in [(1, 0.235), (3, 0.475)]:
            self.assertEqual(parts[index][1].set_weights.call_args.args[1], width)

    def test_shared_tyre_basis_morphs_each_axle_with_its_own_rim_and_rotor(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireL_pair.modelbin", b"shared")
        self.scene.part_brakes = Obj(models=[spindle("hubLR", 0, -1.5, "rear_rotor")])
        self.spec.tyre = (205, 50, 15)
        self.spec.rear_tyre = (275, 60, 15)
        parts = self.parts()
        self.assertEqual([p[1].source for p in parts], ["front", b"shared", "rear", b"shared", "rear_rotor"])
        front, front_tyre, rear, rear_tyre, rotor = parts
        self.assertEqual([p[4] for p in parts], [False, False, True, True, True])
        self.assertAlmostEqual(rotor[3], 0.1 - 0.275 / 2)
        self.assertIsNot(front_tyre[1], rear_tyre[1])
        for rim, tyre, width, sidewall in ((front, front_tyre, 0.205, 102.5), (rear, rear_tyre, 0.275, 165)):
            rim[1].set_weights.assert_called_once_with(((15 - 10) / 14, (1 - width) / 0.9), 1)
            tyre[1].set_weights.assert_called_once_with(
                ((sidewall - 225 + 15 * 12.7) / 275, (15 - 10) / 14, 0, 0, 0), width
            )

    def test_shared_tyre_with_different_rim_diameters_and_only_a_front_rotor(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireL_pair.modelbin", b"shared")
        # FUN_F9_18 is one of five staggered cars with only front rotors.
        self.spec.tyre = (245, 90, 15)
        self.spec.rear_tyre = (365, 50, 17)
        self.scene.part_brakes = Obj(models=[spindle("hubLF", -0.65, 1.5, "front_rotor")])
        parts = self.parts()
        self.assertEqual(
            [(kind, m.source, rear) for kind, m, _, _, rear in parts],
            [
                ("Wheels", "front", False),
                ("TireCompound", b"shared", False),
                ("Brakes", "front_rotor", False),
                ("Wheels", "rear", True),
                ("TireCompound", b"shared", True),
            ],
        )
        self.assertEqual([p[3] for p in parts], [-0.1225, -0.1225, 0.1 - 0.1225, -0.1825, -0.1825])
        for rim, tyre, inches in ((parts[0], parts[1], 15), (parts[3], parts[4], 17)):
            weight = (inches - 10) / 14
            self.assertEqual(rim[1].set_weights.call_args.args[0][0], weight)
            self.assertEqual(tyre[1].set_weights.call_args.args[0][1], weight)

    def read_wheels(self, front, rear):
        spec = self.spec
        spec.media, spec.ordinal, spec.speed_kmh, spec.tach_rpm = "roadster", 1, None, None
        self.scene.ordinal = spec.ordinal
        with zipfile.ZipFile(self.cars / "roadster.zip", "w") as z:
            z.writestr("ManufacturerColors.bin", b"")

        def decoded_parts(_lib, _scene, _tyres, _spec, _sheets, sections, *_args, **_kwargs):
            sections.update(body=Obj(), interior=Obj(), steering_wheel=Obj(), wheel=front, rear_wheel=rear)

        with (
            patch.object(fh4, "reader"),
            patch.object(fh4, "Library"),
            patch.object(fh4, "scene_file", return_value=self.scene),
            patch.object(fh4, "palette", return_value=[]),
            patch.object(fh4, "read_parts", decoded_parts),
            patch.object(fh4.Sheets, "finish"),
            patch.object(fh4, "dimensions"),
        ):
            car, *_ = fh4.read_car(self.cars, self.cars, spec)
        return car

    def test_read_car_keeps_rear_section_and_axle_sizes_separate(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireL_pair.modelbin", b"shared")
        self.spec.tyre, self.spec.rear_tyre = (205, 50, 15), (275, 60, 15)
        front = Obj(name="wheel", axle="front", subsections=[])
        rear = Obj(name="rear_wheel", axle="rear", subsections=[])
        car = self.read_wheels(front, rear)
        self.assertIs(car.wheel[0], front)
        self.assertIs(car.scene.rear_wheel[0], rear)
        self.assertEqual(car.scene.right_spinners, {})
        self.assertEqual(rear.name, "wheel")
        self.assertEqual(car.sections, [*car.body, front])
        self.assertNotIn(rear, car.sections)
        self.assertEqual(car.scene.tyres, {"front": (0.586, 0.205), "rear": (0.711, 0.275)})

    def test_equal_sizes_take_distinct_rear_rim_and_its_own_rotor(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireL_pair.modelbin", b"shared")
        self.spec.rear_tyre = list(self.spec.tyre)
        self.scene.part_brakes = Obj(models=[spindle("hubLF", 0, 1.5, "front_rotor")])
        self.assertEqual([p[1].source for p in self.parts()], ["front", b"shared", "front_rotor", "rear", b"shared"])
        self.scene.part_brakes.models.append(spindle("hubLR", 0, -1.5, "rear_rotor"))

        def axle_model(source):
            result = model(source)
            if source == "rear":
                result.skeleton.bones[0].transform[3] = (0.16, 0, 0, 1)
            return result

        self.lib.model = axle_model
        parts = self.parts()
        self.assertEqual(parts[-1][1].source, "rear_rotor")
        self.assertTrue(parts[-1][4])
        self.assertAlmostEqual(parts[-1][3], 0.16 - 0.235 / 2)

    def test_rim_only_split_preserves_measured_fit_and_shares_identical_sections(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireL_pair.modelbin", b"shared")
        self.spec.rear_tyre = self.spec.tyre
        front = Obj(name="wheel", geometry=1, subsections=[])
        for geometry in (1, 2):
            rear = Obj(name="rear_wheel", geometry=geometry, subsections=[])
            scene = self.read_wheels(front, rear).scene
            self.assertEqual(scene.rear_wheel, None if geometry == 1 else [rear])
            self.assertIsNone(scene.tyres)

    def test_paired_tyre_files_still_use_nominal_fit_at_equal_sizes(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireLF_pair.modelbin", b"front")
            z.writestr("tireLR_pair.modelbin", b"rear")
        self.spec.rear_tyre = self.spec.tyre
        rear = Obj(name="rear_wheel", subsections=[])
        scene = self.read_wheels(Obj(name="wheel", subsections=[]), rear).scene
        self.assertEqual(scene.rear_wheel, [rear])
        self.assertEqual(scene.tyres["front"], scene.tyres["rear"])

    def test_shared_equal_or_unspecified_sizes_keep_one_wheel(self):
        self.left_rear.path = self.front.path
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireL_pair.modelbin", b"shared")
        for size in (None, list(self.spec.tyre), self.spec.tyre):
            with self.subTest(size=size):
                self.spec.rear_tyre = size
                parts = self.parts()
                self.assertEqual([p[1].source for p in parts], ["front", b"shared"])

    def decoded_wheels(self, *brakes, shared=True):
        if shared:
            self.left_rear.path = self.front.path
        self.spec.rear_tyre = self.spec.tyre
        self.scene.part_brakes = Obj(models=list(brakes))
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireL_pair.modelbin", b"shared")
        tyres = fh4.tyre_sources(self.cars, self.spec)

        def triangle(source):
            result = model(source)
            mesh = result.meshes[0]
            mesh.name = "disc"
            mesh.levels_of_detail = 10  # exterior LODs 1 and 2
            mat = result.materials[0]
            mat.params = Obj(parameters={}, shader_name="solid")
            mat.wheel_paint = (1, 0, 0) if source == "red_rotor" else (0, 1, 0)
            points = [(0, 0, 0), (0, 1, 0), (0, 0, 1)]
            if isinstance(source, bytes):  # tyre spans the specified width about its centre
                points[0] = (-self.spec.tyre[0] / 1000, 0, 0)
            if source in ("same_cell_rotor", "next_cell_rotor"):
                offset = 0.25 if source == "same_cell_rotor" else 1
                points[0] = (offset / POSITION_SCALE, 0, 0)
            face = {"cyclic_rotor": (1, 2, 0), "reversed_rotor": (1, 0, 2)}.get(source, (0, 1, 2))
            normal = (0, 1, 0) if source == "normal_rotor" else (1, 0, 0)
            faces = [face, face] if source == "double_rotor" else [face]
            result.process_mesh = lambda _: (None, faces, points, [normal] * 3, 0, None)
            return result

        self.lib.model = triangle
        sections = {}
        fh4.read_parts(
            self.lib,
            self.scene,
            tyres,
            self.spec,
            fh4.Sheets({}),
            sections,
            {},
            {},
            has_clips=False,
            hidden=(),
            inputs={},
        )
        return self.read_wheels(sections["wheel"], sections["rear_wheel"])

    def test_distinct_rim_paths_compare_real_sections_after_renaming(self):
        front = spindle("spindleLF", 0, 0, "front_rotor")
        rear = spindle("spindleLR", 0, 0, "rear_rotor")
        self.assertIsNone(self.decoded_wheels(front, rear, shared=False).scene.rear_wheel)
        rear.path = "normal_rotor"
        scene = self.decoded_wheels(front, rear, shared=False).scene
        self.assertIsNotNone(scene.rear_wheel)
        self.assertIsNone(scene.rear_wheel_lods)
        self.assertIsNone(scene.tyres)

    def test_shared_rim_compares_decoded_rotors_including_materials_and_coarse_lods(self):
        front = spindle("hubLF", -0.8, 1.5, "front_rotor")
        rear = spindle("spindleLR", 0.6, -1.5, "rear_rotor")
        car = self.decoded_wheels(front, rear)
        self.assertIsNone(car.scene.rear_wheel)
        self.assertAlmostEqual(car.wheel[0].lod_vertices[-1].position[0], 0.1 - 0.235 / 2)
        rear.path = "cyclic_rotor"
        self.assertIsNone(self.decoded_wheels(front, rear).scene.rear_wheel)
        for path in ("reversed_rotor", "normal_rotor", "double_rotor"):
            rear.path = path
            self.assertEqual(self.decoded_wheels(front, rear).scene.rear_wheel_lods, {1, 2})
        rear.path = "red_rotor"
        car = self.decoded_wheels(front, rear)
        self.assertIsNone(car.scene.tyres)
        self.assertNotEqual(car.scene.rear_wheel[0].lod_vertices[-1].uv0, car.wheel[0].lod_vertices[-1].uv0)
        rear.path = "rear_rotor"
        rear.levels_of_detail = 2
        car = self.decoded_wheels(front, rear)
        self.assertEqual([s.lod for s in car.wheel[0].subsections], [1, 2, 1, 2, 1, 2])
        self.assertEqual(car.scene.rear_wheel[0].subsections, car.wheel[0].subsections[:-1])
        self.assertEqual(car.scene.rear_wheel_lods, {2})
        self.assertIsNone(_rear_wheel_for_lods(car.scene, (1, 3, 4, 5)))
        self.assertIs(_rear_wheel_for_lods(car.scene, (2, 3, 4, 5)), car.scene.rear_wheel)

    def test_rotor_positions_compare_at_dsf_vertex_precision(self):
        self.spec.tyre = (200, 50, 16)  # half-width equals the fixture's spindle X
        front = spindle("spindleLF", 0, 0, "front_rotor")
        rear = spindle("spindleLR", 0, 0, "same_cell_rotor")
        self.assertIsNone(self.decoded_wheels(front, rear).scene.rear_wheel)
        rear.path = "next_cell_rotor"
        self.assertEqual(self.decoded_wheels(front, rear).scene.rear_wheel_lods, {1, 2})

    def test_missing_rotor_stays_absent_on_its_own_axle(self):
        for bone, counts in (("hubLF", (6, 4)), ("hubLR", (4, 6))):
            car = self.decoded_wheels(spindle(bone, 0, 0, "rotor"))
            self.assertEqual((len(car.wheel[0].subsections), len(car.scene.rear_wheel[0].subsections)), counts)
            self.assertIsNone(car.scene.tyres)

    def test_incomplete_pair_fails(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireLF_PAIR.modelbin", b"front tyre")
        with self.assertRaisesRegex(ValueError, "tireLR_pair"):
            self.parts()

    def test_single_rear_uses_real_spindle_and_stock_body(self):
        self.left_rear.path = "badge"
        self.left_rear.transform[3] = (0.2, 0.1, -1.8, 1)
        self.right_rear.transform[0] = (-1, 0, 0, 0)
        self.scene.part_brakes = Obj(models=[spindle("spindleRR", -0.01, -1.5, "rotor")])
        hidden = fh4._placeholders(self.lib, self.scene)
        self.assertEqual(hidden, {"spindleLR"})
        d = self.dims(hidden=hidden, layout=AxleLayout(1.8, 0.476, 3, 0))
        self.assertEqual((d.wheelbase, d.rear_track_outer), (3.0, 0.476))
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("tireL_pair.modelbin", b"shared")
        parts = self.parts(hidden)
        self.assertEqual([p[1].source for p in parts], ["front", b"shared", "rear", b"shared", "rotor"])
        self.assertEqual(parts[-1][3], 0.01)

    def test_single_front_fallback_without_database(self):
        self.right.path = "badge"
        self.right.transform[3] = self.front.transform[3]
        hidden = fh4._placeholders(self.lib, self.scene)
        self.assertEqual(hidden, {"spindleRF"})
        self.assertEqual(self.dims(hidden=hidden).track_outer, 0.235)
        self.assertEqual(self.dims(hidden=hidden, tyre_widths=(0.14, 0.14)).track_outer, 0.14)
        self.assertEqual(self.dims(hidden=hidden, layout=AxleLayout(0.24, 2, 3, 0)).track_outer, 0.24)
