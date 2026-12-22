"""Offline checks for FH4 stock power units and the DSF handling adapter."""

import math
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dsfforza.build import handling as H
from dsfforza.build import handling_dsf as D
from dsfforza.build import host_select as HS
from dsfforza.formats import fh4_db


class FH4Handling(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "stock #1.slt"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE Data_Car(Id, MediaName, Year, CylinderID, EngineConfigID, DriveTypeID,
                IsOpenWheel, VisibleOnlyIfOwned, SimPeakPower, SimPeakTorque, "TopSpeed-mph",
                FrontTireWidthMM, FrontTireAspect, FrontWheelDiameterIN,
                RearTireWidthMM, RearTireAspect, RearWheelDiameterIN,
                SteerMaxAngle, BodyAeroLongitudinalDrag, GameDragScale);
            INSERT INTO Data_Car VALUES (1,'TEST_EV_19',2019,NULL,6,2,0,0,1000,10,0,
                225,45,18,255,40,18,36,0.3,1);
            CREATE TABLE List_Cylinders(CylinderID, Number);
            CREATE TABLE List_UpgradeTireCompound(WetTireModelName, SnowTireModelName);
            CREATE TABLE List_UpgradeCarBody(Ordinal, IsStock, CarBodyID);
            INSERT INTO List_UpgradeCarBody VALUES(1,1,1000);
            CREATE TABLE Data_CarBody(Id, ModelWheelbase, ModelFrontTrackOuter, ModelRearTrackOuter,
                PristineBoundingBoxMinX, PristineBoundingBoxMinY, PristineBoundingBoxMinZ,
                PristineBoundingBoxMaxX, PristineBoundingBoxMaxY, PristineBoundingBoxMaxZ);
            INSERT INTO Data_CarBody VALUES(1000,2.7,1.7,1.7,-1,0,-2,1,1.4,2);
            CREATE TABLE List_UpgradeCarBodyWeight(CarBodyId, IsStock, Mass, CMBackFront, CMHeight,
                BlockDimX, BlockDimY, BlockDimZ);
            INSERT INTO List_UpgradeCarBodyWeight VALUES(1000,1,1600,0.5,0.4,1.8,1.2,4);
            CREATE TABLE List_UpgradeDrivetrain(Ordinal, IsStock, DrivetrainID);
            INSERT INTO List_UpgradeDrivetrain VALUES(1,1,2);
            CREATE TABLE Data_Drivetrain(DrivetrainID, DrivetypeID);
            INSERT INTO Data_Drivetrain VALUES(2,2);
            CREATE TABLE List_UpgradeDrivetrainTransmission(DrivetrainID, IsStock, NumGears, GearRatio0,
                GearRatio1, FinalDriveRatio, GearShiftTime);
            INSERT INTO List_UpgradeDrivetrainTransmission VALUES(2,1,2,-1,1,3.5,0.02);
            CREATE TABLE List_UpgradeDrivetrainDifferential(DrivetrainID, IsStock);
            CREATE TABLE List_UpgradeSpringDamper(Ordinal, IsStock, FrontSpringDamperPhysicsID,
                RearSpringDamperPhysicsID);
            CREATE TABLE List_SpringDamperPhysics(SpringDamperPhysicsID, DefSpringRate);
            CREATE TABLE List_UpgradeEngine(Ordinal, IsStock, EngineID);
            INSERT INTO List_UpgradeEngine VALUES(1,0,3);
            CREATE TABLE List_UpgradeMotor(Ordinal, IsStock, MotorID);
            INSERT INTO List_UpgradeMotor VALUES(1,0,4),(1,1,5);
            CREATE TABLE Data_Motor(MotorID, RedlineRPM, NumRPMEntriesArray, TorqueCurveFullThrottleID);
            INSERT INTO Data_Motor VALUES(4,3000,13,6),(5,1000,13,6);
            CREATE TABLE List_TorqueCurve(TorqueCurveID, NumTorqueValues, TorqueScale,
                v0,v1,v2,v3,v4,v5,v6,v7,v8,v9,v10,v11,v12);
            INSERT INTO List_TorqueCurve VALUES(6,13,1000,1,1,1,1,1,1,1,1,1,1,0.8,0.7,0.6);
        """)

    def test_motor_samples_continue_past_redline(self):
        car = H.load_forza("TEST_EV_19", [self.path])
        self.assertEqual(car.stall, 0)
        self.assertEqual(car.redline, 1000)
        self.assertEqual(car.curve_rpm, list(range(0, 1300, 100)))
        self.assertEqual(car.torque_at(0), 1000)
        self.assertAlmostEqual(car.peak_power[0], 900 * math.pi / 30)
        self.assertEqual(car.peak_power[1], 900)

    def test_disc_and_metadata_exports_do_not_enable_motor_reader(self):
        self.assertTrue(fh4_db.has_powertrain(self.db))
        self.db.execute("ALTER TABLE List_UpgradeTireCompound DROP COLUMN SnowTireModelName")
        self.assertFalse(fh4_db.has_powertrain(self.db))
        with self.assertRaisesRegex(ValueError, "no stock engine"):
            H._stock_power_unit(self.db, 1)
        self.db.execute("ALTER TABLE List_UpgradeTireCompound ADD COLUMN SnowTireModelName")
        self.db.execute("DROP TABLE Data_Drivetrain")
        self.assertFalse(fh4_db.has_powertrain(self.db))

    def test_stock_engine_keeps_its_own_cam_spacing(self):
        self.db.executescript("""
            UPDATE List_UpgradeEngine SET IsStock=1;
            DELETE FROM List_UpgradeMotor;
            CREATE TABLE List_UpgradeEngineCamshaft(EngineID, IsStock, RedlineRPM, StallRPM,
                TorqueCurveMaxRPM, TorqueCurveFullThrottleID);
            INSERT INTO List_UpgradeEngineCamshaft VALUES(3,1,5500,800,6000,6);
        """)
        car = H.load_forza("TEST_EV_19", [self.path])
        self.assertEqual(car.stall, 800)
        self.assertEqual(car.redline, 5500)
        self.assertEqual(car.curve_rpm, list(range(0, 6500, 500)))

    def test_bad_stock_motor_rejected(self):
        self.db.execute("UPDATE Data_Motor SET NumRPMEntriesArray=12")
        with self.assertRaisesRegex(ValueError, "sample count"):
            H._stock_power_unit(self.db, 1)
        self.db.execute("UPDATE List_UpgradeMotor SET IsStock=1")
        with self.assertRaisesRegex(ValueError, "unique stock motor"):
            H._stock_power_unit(self.db, 1)
        self.db.execute("DELETE FROM List_UpgradeMotor")
        with self.assertRaisesRegex(ValueError, "unique stock motor"):
            H._stock_power_unit(self.db, 1)

    def test_dsf_rules_and_source_isolation(self):
        base = {0: 1400, 18: 600, 42: 7000, 160: 135, 298: 40, 355: 0.01, 358: 0.006, 360: 0.33, 361: 0.25, 392: 2.6}
        host = {
            "id": 200,
            "params": base,
            "wheelbase": 2.6,
            "track": 1.55,
            "hub_y": -0.35,
            "axle_mid": 0,
            "wheels": 4,
            "category": "Sports",
            "model": "Test_Host_2010",
            "problems": [],
            "stats": {
                "WeightMetric": "1400",
                "PowerMetric": "250",
                "TorqueMetric": "400",
                "Drivetrain": "RWD",
                "Year": "2010",
            },
        }
        with (
            mock.patch.object(D, "load_fleet", return_value={200: host}),
            mock.patch.object(HS, "survey", return_value=[]),
            mock.patch.object(HS, "default_gamedbs", side_effect=AssertionError("disc database fallback")),
            mock.patch.object(HS, "rank", return_value=[]) as rank,
        ):
            for speed in (0, 170):
                self.db.execute('UPDATE Data_Car SET "TopSpeed-mph"=?', (speed,))
                self.db.commit()
                car = H.load_forza("TEST_EV_19", [self.path])
                new, report = D.apply(base, 200, car.media, [self.path], fh4=True, log=lambda *_: None)
                self.assertEqual(rank.call_args.args[0].game, "FH4")
                self.assertEqual(report["game"], "FH4")
                self.assertEqual(report["host_speed_limit"], speed == 0)
                self.assertEqual(new[160], H.dsf_top_speed(car) if speed else base[160])
                self.assertEqual(new[0], car.mass)
                self.assertEqual(new[18], H.torque_power_rule(car))
                self.assertEqual(new[42], car.redline)
                self.assertEqual(new[298], car.steer_max_angle)
                self.assertEqual(new[282], 1)
                self.assertEqual(new[361], 1 / car.final_drive)
                self.assertEqual(new[516], car.shift_time)
