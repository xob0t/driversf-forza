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
            patch.object(fh4.wheels, "tyre_size", return_value=(0.4, 0.235)),
            patch.object(fh4.wheels, "tyre_centre", return_value=(0, 0, 0)),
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
            patch.object(fh4.export, "reader"),
            patch.object(fh4.export, "Library"),
            patch.object(fh4.export, "scene_file", return_value=self.scene),
            patch.object(fh4.export, "palette", return_value=[]),
            patch.object(fh4.export, "read_parts", decoded_parts),
            patch.object(fh4.Sheets, "finish"),
            patch.object(fh4.export, "dimensions"),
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

    def test_nominal_anchor_widths_and_def_ride_height_dimensions(self):
        # Equal-sized wheel: measured mesh (0.3107, 0.195) vs nominal 205/60R15 (0.3159, 0.205).
        layout = AxleLayout(1.570, 1.500, 2.100, -0.050, None, -0.045, 0.168, 0.168)
        with (
            patch.object(fh4.wheels, "tyre_size", return_value=(0.3107, 0.195)),
            patch.object(fh4.wheels, "tyre_centre", return_value=(0.0, 0.0, 0.0)),
        ):
            d = fh4.dimensions(
                self.scene,
                [],
                layout=layout,
                tyre_widths=(0.205, 0.205),
                tyre_radii=(0.3159, 0.3159),
                front_drawn_radius=None,
            )
        self.assertEqual((d.anchor_front_width, d.anchor_rear_width), (0.205, 0.205))
        self.assertAlmostEqual(d.track, 1.570 - 0.205)
        # Front hub Y in Forza space = drawn_front_r - ride_height == By + R_nom - H_def.
        self.assertAlmostEqual(d.radius - d.ride_height, -0.045 + 0.3159 - 0.168, places=9)
        # Staggered wheel with front_drawn_radius == R_nom_F.
        staggered = AxleLayout(1.600, 1.660, 2.974, 0.0, None, 0.0, 0.140, 0.220)
        with (
            patch.object(fh4.wheels, "tyre_size", return_value=(0.310, 0.200)),
            patch.object(fh4.wheels, "tyre_centre", return_value=(0.0, 0.0, 0.0)),
        ):
            ds = fh4.dimensions(
                self.scene,
                [],
                layout=staggered,
                tyre_widths=(0.205, 0.275),
                tyre_radii=(0.318, 0.355),
                front_drawn_radius=0.318,
            )
        self.assertAlmostEqual(ds.ride_height, 0.180, places=9)  # (H_f + H_r)/2 - B_y
        self.assertAlmostEqual(ds.wheelbase, (2.974**2 + 0.080**2) ** 0.5, places=9)

    def test_rake_pitch_sign_and_level_tyre_bottoms_for_roadster_and_trophy_truck(self):
        import math

        import numpy as np

        from dsfforza.convert.cockpit.geometry import Gauge
        from dsfforza.convert.fh4_backing import Backing
        from dsfforza.formats import carbin, panel_animation

        cases = [
            # FOR_RoadsterBJ_32: nose-down (-80 mm rake, H_f < H_r, staggered)
            ("FOR_RoadsterBJ_32", 2.974, -0.040, 0.0, 0.140, 0.220, 0.318, 0.355, -1),
            # HON_TrophyTruck_15: nose-up (+92 mm rake, H_f > H_r, equal)
            ("HON_TrophyTruck_15", 3.180, 0.015, 0.0, 0.427, 0.335, 0.469, 0.469, +1),
        ]
        for name, wb, mid_z, by, hf, hr, rf, rr, expected_front_sign in cases:
            with self.subTest(car=name):
                layout = AxleLayout(1.6, 1.7, wb, mid_z, None, by, hf, hr)
                y_pivot, mz, theta, wb_eff = fh4._rake_pose(layout, rf, rr)
                self.assertEqual(mz, mid_z)
                self.assertAlmostEqual(wb_eff, math.hypot(wb, hr - hf), places=12)

                # Pre-pitch Forza body space (-Z forward, +Y up): front/rear arch centres and ground contacts.
                zf, zr = mid_z - wb / 2, mid_z + wb / 2
                yf, yr = by + rf - hf, by + rr - hr
                gf, gr = by - hf, by - hr

                v_front_arch = carbin.Vertex((-0.8, yf, zf), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0))
                v_rear_arch = carbin.Vertex((-0.8, yr, zr), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0))
                v_front_ground = carbin.Vertex((0.0, gf, zf), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0))
                v_rear_ground = carbin.Vertex((0.0, gr, zr), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0))
                body_sec = carbin.Section("body", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
                body_sec.lod_vertices = [v_front_arch, v_rear_arch, v_front_ground, v_rear_ground]
                cabin_sec = carbin.Section("speed_min", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
                cabin_sec.lod0_vertices = [carbin.Vertex((0.3, 0.8, -0.5), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0))]
                backing = [
                    Backing(
                        1,
                        np.array([[0.0, yf, zf], [0.0, yr, zr]], dtype=float),
                        np.array([[0.0, 1.0, 0.0], [0.0, 0.0, -1.0]], dtype=float),
                        np.array([[0, 1, 0]], dtype=int),
                        (0.0, 0.0, 0.0),
                        [],
                    )
                ]
                gauge = Gauge("speed", (0.3, 0.8, -0.5), (0.0, 0.0, -1.0), 220.0, cabin_sec)
                dials = {"speed": (gauge, None)}
                track = panel_animation.Track(
                    panel_animation.POPUP_HEADLAMP,
                    (panel_animation.Key(0.0, 0.0, 0.0, 0.0), panel_animation.Key(0.0, 0.0, 0.1, 1.0)),
                    (panel_animation.Key(0.0, 0.0, 0.0, 0.0), panel_animation.Key(0.5, 0.0, 0.0, 1.0)),
                    b"\x00" * 6,
                )
                tracks = {"headlightL": ((0.5, 0.6, zf), track)}

                fh4._apply_rake_pitch([body_sec], [cabin_sec], backing, dials, tracks, y_pivot, mid_z, theta)

                p_fa, p_ra, p_fg, p_rg = (v.position for v in body_sec.lod_vertices)
                # (a) Front arch moves DOWN on FOR_RoadsterBJ_32 (-1) and UP on HON_TrophyTruck_15 (+1).
                self.assertGreater((p_fa[1] - yf) * expected_front_sign, 0.03)
                self.assertGreater((p_ra[1] - yr) * (-expected_front_sign), 0.03)
                # (b) Ground contacts / tyre bottoms are level to float precision (Y_bot_F == Y_bot_R).
                self.assertAlmostEqual(p_fg[1], p_rg[1], places=12)
                y_hub_f = y_pivot + 0.5 * (rf - rr)
                y_hub_r = y_pivot - 0.5 * (rf - rr)
                self.assertAlmostEqual(y_hub_f - rf, y_hub_r - rr, places=12)
                # (c) Pitched arches match target DSF hubs to <= 1.0 mm Z and <= 0.02 mm Y.
                self.assertLessEqual(abs(p_fa[2] - (mid_z - wb_eff / 2)), 0.001)
                self.assertLessEqual(abs(p_ra[2] - (mid_z + wb_eff / 2)), 0.001)
                self.assertLessEqual(abs(p_fa[1] - y_hub_f), 2e-5)
                self.assertLessEqual(abs(p_ra[1] - y_hub_r), 2e-5)
                # Normals stay unit length and follow rigid pitch; backing matches body section.
                for v in body_sec.lod_vertices:
                    self.assertAlmostEqual(math.dist(v.normal, (0.0, 0.0, 0.0)), 1.0, places=12)
                self.assertAlmostEqual(backing[0].positions[0, 1], p_fa[1], places=12)
                self.assertAlmostEqual(backing[0].positions[0, 2], p_fa[2], places=12)
                self.assertAlmostEqual(backing[0].normals[1, 1], body_sec.lod_vertices[0].normal[1], places=12)
                # Gauge pivot stays coincident with pitched needle mesh; normal rotates with cabin.
                self.assertEqual(gauge.pivot, cabin_sec.lod0_vertices[0].position)
                self.assertEqual(gauge.normal, cabin_sec.lod0_vertices[0].normal)
                # Popup track hinge pitches in Forza space; DSF-space translation pitches nose-down for theta > 0.
                new_hinge, new_track = tracks["headlightL"]
                self.assertGreater((new_hinge[1] - 0.6) * expected_front_sign, 0.03)
                self.assertGreater(new_track.translation[1].y * expected_front_sign, 0.002)
                # Pure X-axis popup rotation vector is invariant under X-axis pitch.
                self.assertAlmostEqual(new_track.rotation[1].x, 0.5, places=12)
                self.assertAlmostEqual(new_track.rotation[1].y, 0.0, places=12)
                self.assertAlmostEqual(new_track.rotation[1].z, 0.0, places=12)

    def test_rake_pitch_is_noop_when_level_and_rotates_six_wheeler_middle_axle(self):
        from dsfforza.formats import carbin

        v = carbin.Vertex((1.0, 2.0, 3.0), (0.1, 0.2), (0.3, 0.4), (0.0, 1.0, 0.0))
        sec = carbin.Section("body", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        sec.lod_vertices = [v]
        fh4._apply_rake_pitch([sec], [], [], {}, {}, 0.2, 0.0, 0.0)
        self.assertIs(sec.lod_vertices[0], v)

        # HEN_Velociraptor6x6_18 style 6x6 with -20 mm rake
        self.scene.part_wheels.models.extend(
            [spindle("spindleLM", -1, -0.5, "rear"), spindle("spindleRM", 1, -0.5, "rear")]
        )
        layout = AxleLayout(2.0, 2.0, 4.74, 0.0, 1.15, 0.0, 0.30, 0.32)
        d = self.dims(layout=layout, tyre_widths=(0.315, 0.315), tyre_radii=(0.45, 0.45))
        self.assertIsNotNone(d.middle_axle)
        self.assertEqual(d.middle_axle[0], 2.0)
        self.assertAlmostEqual(d.middle_axle[1], 1.15, delta=0.001)

    def test_rake_pitch_preserves_dial_section_trace_and_fm4_default_anchors(self):
        import numpy as np

        from dsfforza.convert.fh4_dials import DialSection
        from dsfforza.convert.forza2dsf.car import CarDims
        from dsfforza.formats import carbin

        # FM4/FH1 CarDims leave anchor_*_width as None so track and half-track stay byte-identical.
        fm4_dims = CarDims(2.55, 0.0, 1.80, 0.32, 0.24, "MAXData")
        self.assertIsNone(fm4_dims.anchor_front_width)
        self.assertIsNone(fm4_dims.anchor_rear_width)
        self.assertAlmostEqual(fm4_dims.track, 1.80 - 0.24)

        # DialSection (#1030) must keep vertex object identity with the pitched pool.
        verts = [
            carbin.Vertex((0.0, 0.5, -0.2), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
            carbin.Vertex((0.1, 0.5, -0.2), (0.5, 0.0), (0.0, 0.0), (0.0, 0.0, -1.0)),
            carbin.Vertex((0.0, 0.6, -0.2), (0.0, 0.5), (0.0, 0.0), (0.0, 0.0, -1.0)),
        ]
        uv = np.array([[0.1, 0.2], [0.3, 0.4], [0.5, 0.6]], dtype=float)
        sections = {}
        fh4.add(sections, "cockpit", 0, "interior", verts, np.array([0, 1, 2]), dial=uv)
        sec = sections["cockpit"]
        sub = sec.subsections[0]
        self.assertIsInstance(sub, DialSection)
        fh4._apply_rake_pitch([], [sec], [], {}, {}, 0.2, 0.0, 0.03)
        _, _, traced_uv = sub.dial_trace(sec.lod0_vertices, 0, [0, 1, 2], [0, 1, 2])
        self.assertIsNotNone(traced_uv)
        self.assertEqual(traced_uv.shape, (1, 3, 2))
        self.assertTrue(np.allclose(traced_uv[0], uv))

    def test_rake_pitch_pitches_part9_eye_anchor_without_double_pitching_wheel_fallback(self):
        # #1039: FH4 raked cars must pitch CarPartPositions[PartId=9] with the same rigid
        # axle-pivot pitch as body/cabin meshes, without double-pitching raw_wheel.centre.
        import math
        import sqlite3
        import tempfile
        from pathlib import Path

        from dsfforza.convert.cockpit import geometry

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "fh4_gamedb.slt"
            con = sqlite3.connect(db)
            con.executescript(
                """
                CREATE TABLE Data_Car (Id INT, MediaName TEXT);
                CREATE TABLE CarPartPositions (Ordinal INT, PartId INT, PartPosX REAL, PartPosY REAL, PartPosZ REAL);
                INSERT INTO Data_Car VALUES (1, 'TEST_RAKE_11'), (2, 'TEST_FALLBACK_11');
                INSERT INTO CarPartPositions VALUES (1, 9, -0.40, 1.35, 0.85);
                """
            )
            con.commit()
            con.close()

            y_pivot, mid_z, theta = 0.25, 0.10, math.radians(0.958)
            raw_anchor, _ = geometry.eye_anchor("TEST_RAKE_11", [db])
            pitched_anchor, src = geometry.eye_anchor("TEST_RAKE_11", [db], rake_pose=(y_pivot, mid_z, theta))
            expected = fh4._pitch_point(raw_anchor, y_pivot, mid_z, math.cos(theta), math.sin(theta))
            self.assertIn("CarPartPositions[9]", src)
            for a, b in zip(pitched_anchor, expected, strict=True):
                self.assertAlmostEqual(a, b, places=9)
            # Zero rake stays byte-identical.
            noop_anchor, _ = geometry.eye_anchor("TEST_RAKE_11", [db], rake_pose=(y_pivot, mid_z, 0.0))
            self.assertEqual(noop_anchor, raw_anchor)
            # Fallback to an already-pitched wheel centre must not be double-pitched.
            from types import SimpleNamespace

            wheel = SimpleNamespace(centre=(-0.40, 1.0, -0.8))
            fb_anchor, fb_src = geometry.eye_anchor(
                "TEST_FALLBACK_11", [db], wheel=wheel, rake_pose=(y_pivot, mid_z, theta)
            )
            self.assertEqual(fb_anchor, wheel.centre)
            self.assertEqual(fb_src, "wheel centre fallback")

    def test_fh4_popups_convert_translation_to_dsf_space_and_align_rotvec_across_pi(self):
        # #1062: fh4.popups() must apply active_aero._AXES = diag(-1, 1, -1) to translation
        # keys and call active_aero._align_rotvec so >180 deg rolling drums never snap across +/-pi.
        import math
        from unittest.mock import patch

        import numpy as np

        from dsfforza.convert import active_aero

        class _FakeTrack:
            def matrix(self, t):
                # Rotate 0 -> 195 deg about X in GR2 space and translate by (+0.02, -0.05, +0.03) in GR2 space.
                # basis = diag(1, 1, -1, 1) -> Forza movement (+0.02, -0.05, -0.03)
                # active_aero._AXES = diag(-1, 1, -1) -> DSF movement (-0.02, -0.05, +0.03).
                ang = math.radians(195.0) * t
                c, s = math.cos(ang), math.sin(ang)
                m = np.eye(4, dtype=float)
                m[1, 1], m[1, 2] = c, -s
                m[2, 1], m[2, 2] = s, c
                m[:3, 3] = np.array([0.5, 0.6, 1.2]) + t * np.array([0.02, -0.05, 0.03])
                return m

        basis = np.diag([1.0, 1.0, -1.0, 1.0])
        with patch.object(fh4.clips, "motion", return_value=(1.0, _FakeTrack(), basis)):
            tracks = fh4.popups(None, {"headlightL": (0.5, 0.6, -1.2)})
        _, track = tracks["headlightL"]
        # t = 0 key is exact zero.
        self.assertEqual((track.translation[0].x, track.translation[0].y, track.translation[0].z), (0.0, 0.0, 0.0))
        self.assertEqual((track.rotation[0].x, track.rotation[0].y, track.rotation[0].z), (0.0, 0.0, 0.0))
        # t = 1 translation is in DSF vehicle space: (-0.02, -0.05, +0.03).
        end_t = track.translation[-1]
        self.assertAlmostEqual(end_t.x, -0.02, places=6)
        self.assertAlmostEqual(end_t.y, -0.05, places=6)
        self.assertAlmostEqual(end_t.z, 0.03, places=6)
        # Rotation vectors stay continuous across pi (no jump > 0.2 rad between consecutive ticks).
        import itertools

        rvs = [np.array([k.x, k.y, k.z]) for k in track.rotation]
        max_step = max(float(np.linalg.norm(b - a)) for a, b in itertools.pairwise(rvs))
        self.assertLess(max_step, 0.2)
        self.assertAlmostEqual(float(np.linalg.norm(rvs[-1])), math.radians(195.0), places=5)
        # Matches active_aero.rodrigues_matrix at end pose.
        got_rot = active_aero.rodrigues_matrix(tuple(rvs[-1]))
        end_m = basis @ _FakeTrack().matrix(1.0) @ np.linalg.inv(_FakeTrack().matrix(0.0)) @ basis
        want_rot = active_aero._AXES @ end_m[:3, :3] @ active_aero._AXES
        np.testing.assert_allclose(got_rot, want_rot, atol=1e-6)
