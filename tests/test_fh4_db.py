"""Offline FH4 stock export and paired PC STR fixtures."""

import contextlib
import json
import sqlite3
import struct
import tempfile
import unittest
import zipfile
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from dsfforza.build import fh4
from dsfforza.formats import fh4_db


def section(entries):
    buf = bytearray()
    records = bytearray()
    for key, value in entries:
        records.extend(struct.pack("<II", key, len(buf)))
        buf.extend((value + "\0").encode("utf-16-le"))
    return struct.pack("<III", len(records) + len(buf), len(buf), len(records) // 8) + records + buf


def table(name, pairs):
    values = section((fh4_db.string_id(k), v) for k, v in pairs)
    labels = section((fh4_db.string_id(k), k) for k, _ in reversed(pairs))
    return struct.pack("<2s128sHII", b"\0\4", name.encode(), 2, 140, 140 + len(values)) + values + labels


DISPLAY = "IDS_DisplayName_424"
SHORT = "IDS_ModelShort_424"
CARS = table("Data_Car", [(DISPLAY, "RX-7"), (SHORT, "Mazda RX-7 \u201997")])
MAKES = table("List_CarMake", [("IDS_DisplayName_26", "Mazda")])


class StringTables(unittest.TestCase):
    def test_hash_and_order(self):
        self.assertEqual(fh4_db.string_id("Data_Car"), 0x434455F2)
        self.assertEqual(fh4_db.string_id("List_CarMake"), 0x788FB611)
        self.assertEqual(fh4_db.string_id(DISPLAY), 0x7162CA38)
        self.assertEqual(
            fh4_db.parse_strings(CARS, "Data_Car"), {0x7162CA38: "RX-7", 0xFDB3AA56: "Mazda RX-7 \u201997"}
        )

    def test_bad_sections(self):
        bad_key = bytearray(CARS)
        bad_key[152] ^= 1
        odd_offset = bytearray(CARS)
        odd_offset[156] = 1
        for data in [
            b"",
            MAKES,
            CARS[:-1],
            CARS[:-2] + b"xx",
            bad_key,
            odd_offset,
            table("Data_Car", [(SHORT, "a"), (SHORT, "b")]),
        ]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                fh4_db.parse_strings(data, "Data_Car")


class Stock(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cars = root / "cars"
        self.out = root / "out"
        self.db = root / "sample #1.sqlite"
        self.strings = root / "stripped/stringtables/EN.zip"
        self.strings.parent.mkdir(parents=True)
        with zipfile.ZipFile(self.strings, "w") as z:
            z.writestr("Data_Car.str", CARS)
            z.writestr("List_CarMake.str", MAKES)
        self.library = self.cars / "_library/scene/tires"
        self.library.mkdir(parents=True)
        with zipfile.ZipFile(self.library / "tire_a.zip", "w") as z:
            z.writestr("TireL_A.modelbin", b"")
        with zipfile.ZipFile(self.cars / "MAZ_RX7_97.zip", "w"):
            pass
        self.sql("""
            CREATE TABLE Data_Car(Id,MediaName,Year,FrontTireWidthMM,FrontTireAspect,FrontWheelDiameterIN,
                RearTireWidthMM,RearTireAspect,RearWheelDiameterIN, MakeID, MakeName, DisplayName, ModelShort);
            INSERT INTO Data_Car VALUES (424,'maz_rx7_97',1997,225.0,50,16,245,45,17,26,NULL,'_&4847093598730242616',NULL);
            CREATE TABLE List_UpgradeTireCompound(Ordinal, IsStock, TireModelName);
            INSERT INTO List_UpgradeTireCompound VALUES (424,0,'upgrade'),(424,1,'A');
            CREATE TABLE List_UpgradeCarBody(Ordinal,IsStock,CarBodyID);
            INSERT INTO List_UpgradeCarBody VALUES (424,0,2),(424,1,1);
            CREATE TABLE Data_CarBody(Id, ModelWheelbase);
            INSERT INTO Data_CarBody VALUES (1,2.392394),(2,3);
            CREATE TABLE List_UpgradeEngine(Ordinal,IsStock,EngineID);
            INSERT INTO List_UpgradeEngine VALUES (424,1,10),(424,0,11);
            CREATE TABLE Data_Engine(Id,Cylinders);
            INSERT INTO Data_Engine VALUES (10,4),(11,8);
            CREATE TABLE List_UpgradeEngineCamshaft(EngineID, IsStock, TorqueCurveFullThrottleID);
            INSERT INTO List_UpgradeEngineCamshaft VALUES (10,1,73),(10,0,74);
            CREATE TABLE List_TorqueCurve(TorqueCurveID,v0);
            INSERT INTO List_TorqueCurve VALUES (73,0.5),(74,0.9);
            CREATE TABLE List_UpgradeDrivetrain(Ordinal,IsStock,DrivetrainID);
            INSERT INTO List_UpgradeDrivetrain VALUES (424,1,NULL);
        """)
        self.row = {"media": "maz_rx7_97", "host": 278}
        self.enterContext(patch.object(fh4, "reader"))
        self.enterContext(patch.object(fh4, "scene_file", return_value=SimpleNamespace(ordinal=424)))

    def sql(self, statements):
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.executescript(statements)

    def spec(self, *options):
        return fh4.specification(
            fh4.parser().parse_args(
                ["build", str(self.cars), "--car", "maz_rx7_97", "--out", str(self.out), "--host", "278", *options]
            )
        )

    def test_single(self):
        spec = self.spec("--db", str(self.db))
        self.assertEqual(spec.display, "1997 Mazda RX-7")
        self.assertEqual(spec.tyre_model, "a")
        self.assertEqual(spec.tyre, (225, 50, 16))
        self.assertEqual(spec.rear_tyre, (245, 45, 17))
        self.assertEqual(self.spec("--db", str(self.db), "--model", "Example").display, "1997 Mazda Example")
        self.strings.unlink()
        manual = self.spec("--db", str(self.db), "--model", "Car", "--make", "Brand", "--tyre-model", "a")
        self.assertEqual(manual.display, "1997 Brand Car")
        self.assertIn("manual tyre model", manual.provenance)
        with self.assertRaisesRegex(ValueError, "--make"):
            self.spec("--tyre", "195", "50", "16", "--year", "1997", "--tyre-model", "a")

    def add_body_geometry(self):
        self.sql("""
            ALTER TABLE Data_CarBody ADD COLUMN ModelFrontTrackOuter;
            ALTER TABLE Data_CarBody ADD COLUMN ModelRearTrackOuter;
            ALTER TABLE Data_CarBody ADD COLUMN BottomCenterWheelbasePosZ;
            UPDATE Data_CarBody SET ModelFrontTrackOuter=1.9, ModelRearTrackOuter=2.1,
                ModelWheelbase=4.5, BottomCenterWheelbasePosZ=-0.1 WHERE Id=1;
            CREATE TABLE Data_CarBody_DummyAxle(Id,DummyAxleInRear,DummyAxleWheelbase);
            INSERT INTO Data_CarBody_DummyAxle VALUES (1,1,3.5);
        """)

    def test_stock_model_geometry_independent_of_engine_tables(self):
        with fh4_db.connect(self.db) as db:
            self.assertIsNone(fh4_db.axle_layout(db, 424))
        self.add_body_geometry()
        with fh4_db.connect(self.db) as db:
            layout = fh4_db.axle_layout(db, 424)
            self.assertEqual((layout.front_outer, layout.rear_outer), (1.9, 2.1))
            self.assertEqual((layout.wheelbase, layout.mid_z), (4.5, -0.1))
            self.assertAlmostEqual(layout.middle_z, 1.15)
        self.sql("INSERT INTO List_UpgradeCarBody VALUES (424,1,1)")
        with fh4_db.connect(self.db) as db, self.assertRaisesRegex(ValueError, "one stock"):
            fh4_db.axle_layout(db, 424)

    def test_invalid_body_geometry(self):
        self.add_body_geometry()
        for values in (
            "(NULL,2.1,4.5,-0.1)",
            "(1.9,0,4.5,-0.1)",
            "(1.9,2.1,-1,-0.1)",
            "(1.9,2.1,4.5,1e999)",
        ):
            self.sql(
                "UPDATE Data_CarBody SET (ModelFrontTrackOuter,ModelRearTrackOuter,"
                f"ModelWheelbase,BottomCenterWheelbasePosZ)={values} WHERE Id=1"
            )
            with (
                self.subTest(values=values),
                fh4_db.connect(self.db) as db,
                self.assertRaisesRegex(ValueError, "dimensions"),
            ):
                fh4_db.axle_layout(db, 424)

    def test_dummy_axle_must_be_unique_and_between_the_end_axles(self):
        self.add_body_geometry()
        for rows in (
            "(1,1,3.5),(1,1,3.5)",
            "(1,0,2)",
            "(1,1,NULL)",
            "(1,1,'x')",
            "(1,1,1e999)",
            "(1,1,0)",
            "(1,1,4.5)",
        ):
            self.sql(f"DELETE FROM Data_CarBody_DummyAxle; INSERT INTO Data_CarBody_DummyAxle VALUES {rows}")
            with (
                self.subTest(rows=rows),
                fh4_db.connect(self.db) as db,
                self.assertRaisesRegex(ValueError, "dummy axle"),
            ):
                fh4_db.axle_layout(db, 424)
        self.sql("UPDATE Data_CarBody_DummyAxle SET Id=2")
        with fh4_db.connect(self.db) as db:
            self.assertIsNone(fh4_db.axle_layout(db, 424).middle_z)
        self.sql("DROP TABLE Data_CarBody_DummyAxle")
        with fh4_db.connect(self.db) as db:
            self.assertIsNone(fh4_db.axle_layout(db, 424).middle_z)

    def test_axle_layout_reads_mid_y_and_def_ride_height_over_model_fallback(self):
        self.add_body_geometry()
        self.sql("""
            ALTER TABLE Data_CarBody ADD COLUMN BottomCenterWheelbasePosy;
            ALTER TABLE Data_CarBody ADD COLUMN ModelFrontStockRideHeight;
            ALTER TABLE Data_CarBody ADD COLUMN ModelRearStockRideHeight;
            UPDATE Data_CarBody SET BottomCenterWheelbasePosy=-0.045,
                ModelFrontStockRideHeight=0.165, ModelRearStockRideHeight=0.180 WHERE Id=1;
        """)
        with fh4_db.connect(self.db) as db:
            layout = fh4_db.axle_layout(db, 424)
            self.assertAlmostEqual(layout.mid_y, -0.045)
            self.assertEqual((layout.front_ride_height, layout.rear_ride_height), (0.165, 0.180))
        self.sql("""
            CREATE TABLE List_UpgradeSpringDamper(Ordinal,IsStock,FrontSpringDamperPhysicsID,RearSpringDamperPhysicsID);
            CREATE TABLE List_SpringDamperPhysics(SpringDamperPhysicsID,DefRideHeight);
            INSERT INTO List_SpringDamperPhysics VALUES (10, 0.140), (20, 0.220);
            INSERT INTO List_UpgradeSpringDamper VALUES (424, 1, 10, 20), (424, 0, 10, 10);
        """)
        with fh4_db.connect(self.db) as db:
            layout = fh4_db.axle_layout(db, 424)
            self.assertEqual((layout.front_ride_height, layout.rear_ride_height), (0.140, 0.220))
        self.sql("UPDATE List_SpringDamperPhysics SET DefRideHeight=NULL WHERE SpringDamperPhysicsID=20")
        with fh4_db.connect(self.db) as db:
            layout = fh4_db.axle_layout(db, 424)
            self.assertEqual((layout.front_ride_height, layout.rear_ride_height), (0.140, 0.180))
        self.sql("UPDATE List_SpringDamperPhysics SET DefRideHeight=0 WHERE SpringDamperPhysicsID=10")
        with fh4_db.connect(self.db) as db, self.assertRaisesRegex(ValueError, "ride heights"):
            fh4_db.axle_layout(db, 424)
        self.sql("UPDATE List_SpringDamperPhysics SET DefRideHeight=0.140 WHERE SpringDamperPhysicsID=10")
        self.sql("INSERT INTO List_UpgradeSpringDamper VALUES (424, 1, 10, 20)")
        with fh4_db.connect(self.db) as db, self.assertRaisesRegex(ValueError, "one stock"):
            fh4_db.axle_layout(db, 424)

    def test_partial_export_rejects_stale_year_or_either_tyre_before_reading_scene(self):
        self.add_body_geometry()
        spec = self.spec("--db", str(self.db))
        with patch.object(fh4, "read_car") as read:
            stale_specs = (replace(spec, year=2000), replace(spec, rear_tyre=None), replace(spec, tyre=(205, 45, 17)))
            for index, stale in enumerate(stale_specs):
                with self.subTest(stale=stale), self.assertRaisesRegex(ValueError, "fh4 stock"):
                    fh4.run(self.cars, self.out / str(index), stale, self.db)
            read.assert_not_called()

    def test_partial_export_build_uses_stock_geometry_and_exterior_cabin(self):
        self.add_body_geometry()
        spec = self.spec("--db", str(self.db))
        car = SimpleNamespace(sections=[], scene=SimpleNamespace(colours={}, gauges={}))
        with (
            patch.object(fh4_db, "connect", wraps=fh4_db.connect) as connect,
            patch.object(fh4, "read_car", return_value=(car, None, None, None)) as read,
            patch.object(fh4.game_paths, "vanilla", return_value=self.cars / "MAZ_RX7_97.zip"),
            patch.object(fh4, "read_chunk"),
            patch.object(fh4.port_car, "build_limits", side_effect=StopIteration) as limits,
            self.assertRaises(StopIteration),
        ):
            fh4.run(self.cars, self.out, spec, self.db)
        connect.assert_called_once_with(self.db)
        self.assertAlmostEqual(read.call_args.kwargs["layout"].middle_z, 1.15)
        self.assertTrue(limits.call_args.args[2].no_chase_cabin)

    def test_powertrain_requires_matching_stock_specification(self):
        spec = self.spec("--db", str(self.db))
        self.assertIsNone(fh4.powertrain(None, spec))
        self.assertIsNone(fh4.powertrain(self.db, spec))
        with self.assertRaisesRegex(ValueError, "ordinal"):
            fh4.powertrain(self.db, replace(spec, ordinal=425))
        with (
            patch.object(fh4_db, "has_powertrain", return_value=True),
            patch.object(fh4.handling, "_read_car") as read,
        ):
            for stale in (replace(spec, year=2000), replace(spec, rear_tyre=None), replace(spec, tyre=(205, 45, 17))):
                with self.subTest(stale=stale), self.assertRaisesRegex(ValueError, "fh4 stock"):
                    fh4.powertrain(self.db, stale)
            read.assert_not_called()
            self.assertIs(fh4.powertrain(self.db, spec), read.return_value)
            self.assertEqual(read.call_args.args[1]["Id"], spec.ordinal)

    def test_fleet_database_is_explicit(self):
        manifest = self.db.with_suffix(".json")
        manifest.write_text(json.dumps([asdict(self.spec("--db", str(self.db)))]))
        args = ["fleet", str(self.cars), "--manifest", str(manifest), "--out", str(self.out)]
        with patch.object(fh4, "fleet") as fleet, patch.object(fh4.gentle, "set_idle"):
            fh4.main(args)
            self.assertIsNone(fleet.call_args.args[-1])
            fh4.main([*args, "--db", str(self.db)])
            self.assertEqual(fleet.call_args.args[-1], self.db)

    def test_worker_reports_conversion_exit(self):
        spec = self.spec("--db", str(self.db))
        self.out.mkdir()
        with (
            patch.object(fh4, "build_package", side_effect=SystemExit("no template")) as build,
            patch.object(fh4.gentle, "set_idle"),
        ):
            result = fh4._fleet_worker((self.cars, self.out, spec, self.db, "off"))
            self.assertEqual(result, (spec.media, "SystemExit: no template"))
            build.assert_called_once_with(
                self.cars, self.out / "work" / spec.media, spec, self.db, previews=False, compression="off"
            )

    def test_package_bars(self):
        spec = self.spec("--db", str(self.db))
        with (
            patch.object(fh4.car_package, "make_bytes", return_value=(1, b"")) as make_bytes,
            patch.object(fh4.car_compression, "compress_car_sp", side_effect=lambda raw, *_args, **_kwargs: raw),
            patch.object(fh4.dsfcar, "shader_requirements", return_value=[]),
            patch.object(fh4.dsfcar, "write") as write,
            patch.object(fh4.dsfcar, "validate", return_value=[]),
            patch.object(fh4, "images"),
        ):
            fh4.package(None, None, self.out, None, spec, None, {})
            self.assertNotIn("garage", write.call_args.args[1])
            self.assertIsNone(make_bytes.call_args.kwargs["vsct_override"])
            bars = {"Speed": 0.66, "Strength": 0.31, "Drift": 0.70}
            fh4.package(None, None, self.out, None, spec, None, bars)
            self.assertEqual(write.call_args.args[1]["garage"], {k.lower(): v for k, v in bars.items()})
            vs_fields = {
                "year": "1997",
                "cylinders": "2-Rotor BiTurbo",
                "drivetrain": "RWD",
                "powerImperial": "255",
                "powerMetric": "190",
                "torqueImperial": "217",
                "torqueMetric": "294",
                "weightImperial": "2822",
                "weightMetric": "1280",
                "onlineGroup": "231207",
                "tier": 3,
                "price": 30000,
            }
            vsct_sentinel = object()
            fh4.package(None, None, self.out, None, spec, None, bars, vsct=vsct_sentinel, vehicle_stats=vs_fields)
            self.assertIs(make_bytes.call_args.kwargs["vsct_override"], vsct_sentinel)
            self.assertEqual(
                write.call_args.args[1]["garage"],
                {
                    "speed": 0.66,
                    "strength": 0.31,
                    "drift": 0.70,
                    **{k: v for k, v in vs_fields.items() if k != "year"},
                },
            )

    def test_automatic_selection_excludes_scenes_without_a_player_cabin(self):
        for media, ordinal in (("Traffic", 426), ("Shared", 427)):
            with zipfile.ZipFile(self.cars / f"{media}.zip", "w"):
                pass
            self.sql(f"INSERT INTO Data_Car (Id, MediaName, Year) VALUES ({ordinal},'{media}',2004);")

        def scene(_ns, _z, media):
            return SimpleNamespace(ordinal={"Traffic": 426, "MAZ_RX7_97": 424}[media])

        def stock(scene):
            if scene.ordinal == 424:
                return [SimpleNamespace(type=t, draw_groups=1) for t in ("Dash", "Floor")]
            return [SimpleNamespace(type="Dash", draw_groups=1), SimpleNamespace(type="Floor", draw_groups=2)]

        args = ["stock", str(self.cars), "--all", "--db", str(self.db), "--out", str(self.out)]
        with (
            patch.object(fh4, "scene_file", side_effect=scene),
            patch.object(fh4.scene_data, "stock", side_effect=stock),
            patch.object(fh4, "_host", return_value=(266, True)) as host,
            patch.object(fh4.gentle, "set_idle"),
        ):
            fh4.main(args)
        host.assert_called_once()
        (spec,) = fh4.fleet_specs(json.loads((self.out / "specifications.json").read_text()))
        self.assertEqual((spec.media, spec.host, spec.host_free), ("MAZ_RX7_97", 266, True))
        reports = json.loads((self.out / "stock.json").read_text())
        self.assertEqual([r["media"] for r in reports if "skipped" in r], ["Traffic"])

    def test_host_selection_uses_matching_spindles_and_keeps_other_exclusions(self):
        def scene(positions):
            models = [SimpleNamespace(bone_name="hub" + p) for p in positions.split()]
            return SimpleNamespace(part_wheels=SimpleNamespace(models=models))

        hosts = [
            {"wheels": 4, "problems": []},
            {"wheels": 6, "problems": ["6 wheels"]},
            {"wheels": 6, "problems": ["6 wheels", "missing interior"]},
        ]
        with (
            patch.object(fh4_db, "has_powertrain", return_value=True),
            patch.object(fh4.host_select, "survey", return_value=hosts),
            patch.object(fh4.host_select, "forza_info") as info,
            patch.object(fh4.host_select, "rank", return_value=[SimpleNamespace(id=152, excluded=None)]) as rank,
        ):
            # Default 4-wheel scene pins host-free template 266 without calling host_select.rank.
            self.assertEqual(fh4._host(scene("LF RF LR RR"), "car", self.db, None), (266, True))
            self.assertEqual(fh4._host(scene("LF RF LR RR"), "car", None, None), (266, True))
            rank.assert_not_called()
            # Explicit --host without --host-free uses donor mode; with --host-free uses template mode.
            self.assertEqual(fh4._host(scene("LF RF LR RR"), "car", self.db, 278), (278, False))
            self.assertEqual(fh4._host(scene("LF RF LR RR"), "car", self.db, 278, host_free=True), (278, True))
            # 6-wheel scene always falls back to legacy 6-wheel donor selection (never template 266).
            result = fh4._host(scene("LF RF LR RR LM RM"), "car", self.db, None)
            self.assertEqual(result, (152, False))
            info.assert_called_once_with("car", {"FH4": self.db}, "FH4")
            self.assertEqual(rank.call_args.args[1], [{"wheels": 6, "problems": []}, hosts[2]])
            self.assertEqual(hosts[1]["problems"], ["6 wheels"])
            self.assertEqual(fh4._host(scene("LF RF LR RR LM RM"), "car", self.db, 152, host_free=True), (152, False))
            # --legacy-host on a 4-wheel scene runs host_select.rank on 4-wheel hosts.
            self.assertEqual(fh4._host(scene("LF RF LR RR"), "car", self.db, None, host_free=False), (152, False))
            self.assertEqual(rank.call_args.args[1], hosts[:1])
            with self.assertRaisesRegex(ValueError, "unsupported spindles"):
                fh4._host(scene("LF RF LR RR LM"), "car", self.db, None)
        with self.assertRaisesRegex(ValueError, "full FH4 export"):
            fh4._host(scene("LF RF LR RR"), "car", self.db, None, host_free=False)
        with self.assertRaisesRegex(ValueError, "--host"):
            fh4._host(scene("LF RF LR RR"), "car", None, None, host_free=False)
        with self.assertRaisesRegex(ValueError, "--host"):
            fh4._host(scene("LF RF LR RR LM RM"), "car", None, None)

    def test_fleet_installer_manifest_requires_a_complete_package_set(self):
        import hashlib

        from dsfforza.build import install_ops

        spec = self.spec("--db", str(self.db))
        archive = self.cars / "MAZ_RX7_97.zip"
        (self.out / "packages").mkdir(parents=True)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest().upper()
        with (
            patch.object(fh4.game_paths, "vanilla", return_value=archive),
            patch.object(install_ops, "VANILLA_ARCHIVE_SHA256", digest),
        ):
            with self.assertRaisesRegex(ValueError, "no car packages"):
                fh4._install_manifest(self.out, [spec])
            self.assertFalse((self.out / "dngvehicles.json").exists())
            path = self.out / "packages/forza.fh4.MAZ_RX7_97.dsfcar"
            path.touch()
            fh4._install_manifest(self.out, [spec])
            files, manifest = install_ops.check_build_packages(self.out)
            self.assertEqual(files, [path.resolve()])
            self.assertEqual(manifest["cars"], [{"game": "FH4", "media": "MAZ_RX7_97"}])
            self.assertEqual(manifest["vanilla_sha256"], digest)

    def test_refresh(self):
        stale = self.row | {
            "make": "Old",
            "model": "Wrong",
            "tyre_model": "c",
            "tyre": [1, 2, 3],
            "speed_kmh": 180,
            "tach_rpm": 9000,
            "year": 2000,
            "ordinal": 424,
            "provenance": "donor",
        }
        fh4.stock(self.cars, self.db, [stale], self.out)
        (spec,) = fh4.fleet_specs(json.loads((self.out / "specifications.json").read_text()))
        self.assertEqual((spec.media, spec.display, spec.tyre_model), ("MAZ_RX7_97", "1997 Mazda RX-7", "a"))
        self.assertEqual((spec.host, spec.speed_kmh, spec.tach_rpm), (278, 180, 9000))
        self.assertEqual((spec.tyre, spec.rear_tyre), ([225, 50, 16], [245, 45, 17]))
        self.assertNotIn("donor", spec.provenance)
        (report,) = json.loads((self.out / "stock.json").read_text())
        self.assertEqual(report["model_short"], "Mazda RX-7 \u201997")
        rows = report["rows"]
        self.assertEqual(rows["Data_CarBody"], [{"Id": 1, "ModelWheelbase": 2.392394}])
        self.assertEqual(rows["Data_Engine"], [{"Id": 10, "Cylinders": 4}])
        self.assertEqual(rows["List_TorqueCurve"], [{"TorqueCurveID": 73, "v0": 0.5}])
        self.assertNotIn("Data_Drivetrain", rows)
        with self.assertRaises(FileExistsError):
            fh4.stock(self.cars, self.db, [self.row], self.out)

    def test_malformed_selection(self):
        for rows in [
            [],
            [self.row, self.row],
            [self.row | {"ordinal": 425}],
            [self.row | {"host": False}],
            [self.row | {"speed_kmh": -1}],
        ]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                fh4.stock(self.cars, self.db, rows, self.out)
            self.assertFalse(self.out.exists())

    def test_invalid_rows(self):
        for sql, message in [
            ("UPDATE Data_Car SET DisplayName='_&X'", "reference"),
            ("UPDATE Data_Car SET DisplayName='_&1'", "Wrong string table"),
            ("UPDATE Data_Car SET DisplayName='_&4847093598730242617'", "Missing Data_Car"),
            ("UPDATE Data_Car SET DisplayName=NULL,RearTireAspect=45.5", "Rear tyre"),
            ("UPDATE Data_Car SET RearTireAspect=45,Year=0", "year"),
            ("UPDATE Data_Car SET Year=1997; INSERT INTO List_UpgradeTireCompound VALUES(424,1,'A')", "Multiple"),
            ("DELETE FROM List_UpgradeTireCompound WHERE IsStock=1", "stock tyre"),
            ("UPDATE Data_Car SET MediaName='Other'", "unique"),
        ]:
            self.sql(sql)
            with self.subTest(sql=sql), self.assertRaisesRegex(ValueError, message):
                fh4.stock(self.cars, self.db, [self.row], self.out)
            self.assertFalse(self.out.exists())

    def test_unsupported_tyre(self):
        with zipfile.ZipFile(self.library / "tire_a.zip", "w") as z:
            z.writestr("tireLF_a.modelbin", b"")
        with self.assertRaisesRegex(ValueError, "tireLR_"):
            fh4.stock(self.cars, self.db, [self.row], self.out, skip_split_tyres=True)
        self.assertFalse(self.out.exists())

    def test_split_tyres_are_supported_and_optional(self):
        self.sql("""
            INSERT INTO Data_Car SELECT 425,'SECOND',1997,195,50,16,345,45,17,26,NULL,
                'Test', 'Second' FROM Data_Car;
            INSERT INTO List_UpgradeTireCompound VALUES(425,1,'Pair');
        """)
        with zipfile.ZipFile(self.cars / "SECOND.zip", "w"):
            pass
        with zipfile.ZipFile(self.library / "tire_Pair.zip", "w") as z:
            z.writestr("tireLF_pair.modelbin", b"")
            z.writestr("tireLR_pair.modelbin", b"")
        selection = [self.row, {"media": "SECOND", "host": 251}]
        with patch.object(
            fh4,
            "scene_file",
            side_effect=lambda _ns, _z, media: SimpleNamespace(ordinal=425 if media == "SECOND" else 424),
        ):
            full = self.out.with_name("full")
            fh4.stock(self.cars, self.db, selection, full)
            first, second = json.loads((full / "specifications.json").read_text())
            self.assertEqual(first["media"], "MAZ_RX7_97")
            self.assertEqual(second["tyre_model"], "Pair")
            fh4.stock(self.cars, self.db, selection, self.out, skip_split_tyres=True)
        specs = json.loads((self.out / "specifications.json").read_text())
        self.assertEqual([s["media"] for s in specs], ["MAZ_RX7_97"])
        first, second = json.loads((self.out / "stock.json").read_text())
        self.assertNotIn("skipped", first)
        self.assertIn("Pair", second["skipped"])
        self.assertEqual(second["rows"]["Data_Car"][0]["RearTireWidthMM"], 345)

    def test_motor_and_friction_sources(self):
        self.sql("""
            DELETE FROM List_UpgradeEngine;
            CREATE TABLE List_UpgradeMotor(Ordinal,MotorID,IsStock);
            INSERT INTO List_UpgradeMotor VALUES(424,45,1),(424,46,0);
            CREATE TABLE Data_Motor(MotorID,TorqueCurveFullThrottleID);
            INSERT INTO Data_Motor VALUES(45,74),(46,73);
            CREATE TABLE List_UpgradeMotorParts(MotorID,IsStock,TorqueScale);
            INSERT INTO List_UpgradeMotorParts VALUES(45,1,1.0),(45,0,1.2);
            ALTER TABLE List_UpgradeTireCompound ADD COLUMN TireCompoundID;
            UPDATE List_UpgradeTireCompound SET TireCompoundID=5 WHERE IsStock=1;
            CREATE TABLE List_TireCompound(TireCompoundID, MomentInertia);
            INSERT INTO List_TireCompound VALUES(5,1.6),(6,1.7);
        """)
        with fh4_db.connect(self.db) as db:
            rows = fh4_db.source_rows(db, fh4_db.car_row(db, "maz_rx7_97", 424))
        self.assertNotIn("Data_Engine", rows)
        self.assertEqual(rows["List_TorqueCurve"], [{"TorqueCurveID": 74, "v0": 0.9}])
        self.assertEqual(rows["List_UpgradeMotorParts"], [{"MotorID": 45, "IsStock": 1, "TorqueScale": 1.0}])
        self.assertEqual(rows["List_TireCompound"], [{"TireCompoundID": 5, "MomentInertia": 1.6}])

    def test_read_only(self):
        with fh4_db.connect(self.db) as db, self.assertRaises(sqlite3.OperationalError):
            db.execute("DELETE FROM Data_Car")
        self.sql("DROP TABLE Data_Car")
        with self.assertRaisesRegex(ValueError, "missing Data_Car"):
            self.spec("--db", str(self.db))
        self.db.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "SQLite 3 export"):
            self.spec("--db", str(self.db))
