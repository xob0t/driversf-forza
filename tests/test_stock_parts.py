"""Tests for Forza stock-vs-upgrade part selection (issue #575)."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

from dsfforza.convert import forza2dsf
from dsfforza.convert.forza2dsf.materials import (
    stock_part_tokens,
    vanilla_sections,
)
from dsfforza.formats import carbin


def _secs(names: list[str]) -> list[carbin.Section]:
    return [carbin.Section(n, (0, 0, 0), (0, 0, 0), (0, 0, 0)) for n in names]


def _make_gamedb(path: Path) -> Path:
    con = sqlite3.connect(path)
    try:
        con.executescript(
            """
            CREATE TABLE Data_Car (Id INT, MediaName TEXT);
            CREATE TABLE List_PartsStrings (Id INT, PartsString TEXT);
            CREATE TABLE List_UpgradeCarBody (Ordinal INT, CarBodyID INT, IsStock INT);
            CREATE TABLE List_UpgradeRearWing (Ordinal INT, PartsStringId TEXT, IsStock INT);
            CREATE TABLE List_UpgradeCarBodyFrontBumper (CarBodyID INT, PartsStringId TEXT, IsStock INT);
            CREATE TABLE List_UpgradeCarBodyRearBumper (CarBodyID INT, PartsStringId TEXT, IsStock INT);
            CREATE TABLE List_UpgradeCarBodyHood (CarBodyID INT, PartsStringId TEXT, IsStock INT);
            CREATE TABLE List_UpgradeCarBodySideSkirt (CarBodyID INT, PartsStringId TEXT, IsStock INT);
            CREATE TABLE List_UpgradeCarBodyWeight (CarBodyId INT, PartsStringID TEXT, IsStock INT);
            CREATE TABLE List_UpgradeCarBodyChassisStiffness (CarbodyId INT, PartsStringID TEXT, IsStock INT);

            INSERT INTO List_PartsStrings VALUES
                (1, 'BumperFa'),
                (27, 'BumperFRace'),
                (28, 'BumperRa'),
                (31, 'BumperRd'),
                (55, 'Winga'),
                (58, 'Wingd'),
                (61, 'Wingg'),
                (81, 'WingRace'),
                (82, 'SkirtLa,SkirtRa'),
                (83, 'SkirtLb,SkirtRb'),
                (84, 'SkirtLc,SkirtRc'),
                (108, 'Hooda'),
                (132, 'hoodPSrace'),
                (133, 'hoodCIrace'),
                (134, '-seatR'),
                (135, '-seatL'),
                (136, 'cagerace');

            -- Car 1: standard stock car (e.g. POR_997GT3_07 / MAZ_RX7_97 / SAT_SkyRedline_07)
            INSERT INTO Data_Car VALUES (1, 'STD_Car_07');
            INSERT INTO List_UpgradeCarBody VALUES (1, 1000, 1);
            INSERT INTO List_UpgradeRearWing VALUES (1, '55', 1), (1, '58', 0), (1, '61', 0), (1, '81', 0);
            INSERT INTO List_UpgradeCarBodyFrontBumper VALUES (1000, '1', 1), (1000, '27', 0);
            INSERT INTO List_UpgradeCarBodyRearBumper VALUES (1000, '28', 1), (1000, '31', 0);
            INSERT INTO List_UpgradeCarBodyHood VALUES (1000, '108', 1), (1000, '132', 0), (1000, '133', 0);
            INSERT INTO List_UpgradeCarBodySideSkirt VALUES (1000, '82', 1), (1000, '84', 0);
            INSERT INTO List_UpgradeCarBodyWeight VALUES (1000, '0', 1), (1000, '134', 0);
            INSERT INTO List_UpgradeCarBodyChassisStiffness VALUES (1000, '0', 1), (1000, '136', 0);

            -- Car 2: stock non-'a' parts (VW_IECorrado_95 pattern: stock bumperRd + skirtLb/Rb)
            INSERT INTO Data_Car VALUES (2, 'VW_IECorrado_95');
            INSERT INTO List_UpgradeCarBody VALUES (2, 2000, 1);
            INSERT INTO List_UpgradeRearWing VALUES (2, '55', 1);
            INSERT INTO List_UpgradeCarBodyFrontBumper VALUES (2000, '1', 1);
            INSERT INTO List_UpgradeCarBodyRearBumper VALUES (2000, '31', 1), (2000, '28', 0);
            INSERT INTO List_UpgradeCarBodyHood VALUES (2000, '108', 1);
            INSERT INTO List_UpgradeCarBodySideSkirt VALUES (2000, '83', 1), (2000, '82', 0);
            INSERT INTO List_UpgradeCarBodyWeight VALUES (2000, '0', 1), (2000, '134', 0);
            INSERT INTO List_UpgradeCarBodyChassisStiffness VALUES (2000, '0', 1), (2000, '136', 0);

            -- Car 3: FH1 ShowCase rally car (stock cagerace + -seatR passenger removal)
            INSERT INTO Data_Car VALUES (3, 'FIA_ShowCase500AbarthSS_10');
            INSERT INTO List_UpgradeCarBody VALUES (3, 3000, 1);
            INSERT INTO List_UpgradeRearWing VALUES (3, '55', 1), (3, '81', 0);
            INSERT INTO List_UpgradeCarBodyFrontBumper VALUES (3000, '1', 1), (3000, '27', 0);
            INSERT INTO List_UpgradeCarBodyRearBumper VALUES (3000, '28', 1);
            INSERT INTO List_UpgradeCarBodyHood VALUES (3000, '108', 1);
            INSERT INTO List_UpgradeCarBodySideSkirt VALUES (3000, '82', 1);
            INSERT INTO List_UpgradeCarBodyWeight VALUES (3000, '134', 1);
            INSERT INTO List_UpgradeCarBodyChassisStiffness VALUES (3000, '136', 1);
            """
        )
        con.commit()
    finally:
        con.close()
    return path


def test_gamedb_drops_all_leaked_upgrades_and_junk():
    with tempfile.TemporaryDirectory() as tmp:
        db = _make_gamedb(Path(tmp) / "gamedb.slt")
        names = [
            "body",
            "doorL",
            "doorR",
            "a_pillar",
            "bumperFa",
            "bumperF0",
            "bumperFRace",
            "bumperRa",
            "bumperRd",
            "hooda",
            "hooda_vent",
            "hoodCIrace",
            "hoodPSrace",
            "wingg",
            "wingd",
            "wingRace",
            "skirtLc",
            "skirtRc",
            "cageRace",
            "cagerace",
            "exhausta",
            "exhaustLc",
            "exhaustRc",
            "taillightL",
            "taillightLd",
            "glassLTL",
            "glassLTLd",
            "mirrorL",
            "mirrorLc",
            "headlightLdown",
            "headlightLup",
            "headlightL_Cover",
            "steering_wheel",
            "steering_wheel001",
            "driver",
            "damageglassLTL",
            "seatL",
            "seatR",
        ]
        kept = [s.name for s in vanilla_sections(_secs(names), name="std_car_07", gamedb=db)]
        assert kept == [
            "body",
            "doorL",
            "doorR",
            "a_pillar",
            "bumperFa",
            "bumperRa",
            "hooda",
            "hooda_vent",
            "exhausta",
            "taillightL",
            "glassLTL",
            "mirrorL",
            "headlightLdown",
            "headlightL_Cover",
            "steering_wheel",
            "seatL",
            "seatR",
        ], kept


def test_gamedb_keeps_stock_non_a_variants_and_matches_exhaust():
    with tempfile.TemporaryDirectory() as tmp:
        db = _make_gamedb(Path(tmp) / "gamedb.slt")
        # VW_IECorrado_95: bumperRd + skirtLb/Rb are IsStock=1; bumperRa + skirtLa/Ra are IsStock=0.
        names = [
            "body",
            "bumperFa",
            "bumperRa",
            "bumperRd",
            "skirtLa",
            "skirtRa",
            "skirtLb",
            "skirtRb",
            "exhausta",
            "exhaustd",
            "exhaustc",
        ]
        kept = [s.name for s in vanilla_sections(_secs(names), name="VW_IECorrado_95", gamedb=db)]
        assert kept == ["body", "bumperFa", "bumperRd", "skirtLb", "skirtRb", "exhaustd"], kept

        # When exhaustd does not exist, rear-bumper suffix 'd' falls back to exhausta.
        names_fallback = ["body", "bumperRd", "exhausta", "exhaustc"]
        kept_fb = [s.name for s in vanilla_sections(_secs(names_fallback), name="VW_IECorrado_95", gamedb=db)]
        assert kept_fb == ["body", "bumperRd", "exhausta"], kept_fb


def test_gamedb_exhaust_lr_suppresses_center_exhaust():
    with tempfile.TemporaryDirectory() as tmp:
        db = _make_gamedb(Path(tmp) / "gamedb.slt")
        names = ["body", "bumperRa", "exhaustLa", "exhaustRa", "exhausta", "exhaustLc", "exhaustRc"]
        kept = [s.name for s in vanilla_sections(_secs(names), name="STD_Car_07", gamedb=db)]
        assert kept == ["body", "bumperRa", "exhaustLa", "exhaustRa"], kept


def test_gamedb_showcase_stock_cage_and_seat_removal():
    with tempfile.TemporaryDirectory() as tmp:
        db = _make_gamedb(Path(tmp) / "gamedb.slt")
        # Both main and cockpit carbins keep stock cagerace and drop excluded passenger seatR.
        ck_names = [
            "interior",
            "steering_wheel",
            "a_pillar",
            "seatL",
            "seatR",
            "cagerace",
            "hooda",
            "hoodb",
            "speed_min",
            "speed_mid",
            "speed_max",
            "tach_min",
            "tach_mid",
            "tach_max",
        ]
        kept = [s.name for s in vanilla_sections(_secs(ck_names), name="FIA_ShowCase500AbarthSS_10", gamedb=db)]
        assert kept == [
            "interior",
            "steering_wheel",
            "a_pillar",
            "seatL",
            "cagerace",
            "hooda",
            "speed_min",
            "speed_mid",
            "speed_max",
            "tach_min",
            "tach_mid",
            "tach_max",
        ], kept


def test_cockpit_drops_mixed_case_cagerace_and_keeps_gauges():
    with tempfile.TemporaryDirectory() as tmp:
        db = _make_gamedb(Path(tmp) / "gamedb.slt")
        names = [
            "interior",
            "steering_wheel",
            "a_pillar",
            "hooda",
            "hoodCIrace",
            "hoodPSrace",
            "cageRace",
            "boost_min",
            "boost_mid",
            "boost_max",
            "power_min",
            "power_mid",
            "power_max",
        ]
        kept = [s.name for s in vanilla_sections(_secs(names), name="STD_Car_07", gamedb=db)]
        assert kept == [
            "interior",
            "steering_wheel",
            "a_pillar",
            "hooda",
            "boost_min",
            "boost_mid",
            "boost_max",
            "power_min",
            "power_mid",
            "power_max",
        ], kept


def test_stock_part_tokens_missing_db_or_car():
    assert stock_part_tokens(None, "STD_Car_07") is None
    assert stock_part_tokens(Path("nonexistent_gamedb_575.slt"), "STD_Car_07") is None
    with tempfile.TemporaryDirectory() as tmp:
        db = _make_gamedb(Path(tmp) / "gamedb.slt")
        assert stock_part_tokens(db, "UNKNOWN_CAR_99") is None
        inc, exc = stock_part_tokens(db, "VW_IECorrado_95")
        assert set(inc) == {"Winga", "BumperFa", "BumperRd", "Hooda", "SkirtLb", "SkirtRb"}
        assert exc == ()


def test_dbless_fallback_drops_issue_575_defects_and_keeps_popups():
    names = [
        "body",
        "doorL",
        "bumperFa",
        "bumperF0",
        "bumperFRace",
        "wingg",
        "wingd",
        "wingRace",
        "cageRace",
        "skirtLc",
        "skirtRc",
        "exhausta",
        "exhaustLc",
        "taillightL",
        "taillightLd",
        "glassLTL",
        "glassLTLd",
        "mirrorL",
        "mirrorLc",
        "headlightLdown",
        "headlightLup",
        "headlightL2",
        "headlightL2up",
        "wheela",
        "wheelb",
        "speed_min",
        "speed_mid",
        "speed_max",
    ]
    kept = [s.name for s in forza2dsf.vanilla_sections(_secs(names))]
    assert kept == [
        "body",
        "doorL",
        "bumperFa",
        "exhausta",
        "taillightL",
        "glassLTL",
        "mirrorL",
        "headlightLdown",
        "headlightL2",
        "wheela",
        "speed_min",
        "speed_mid",
        "speed_max",
    ], kept
