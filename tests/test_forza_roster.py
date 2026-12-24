"""Source selection and Data_Car playability rules (issue #1017): FH1 AI-traffic stubs
(`IsSelectable=0`) must not override full FM4 player cars (`IsDrivable=1`), while
single-source FH1 traffic cars, explicit `@fh1`/`@fm4` overrides, and playable overlaps
keep their expected sources across desktop and Web Builder paths."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest import mock

from tests.test_discs import FH1, FM4, _disc, _zip
from tests.test_dlc import _live, _lsb2

from dsfforza.build import forza_roster, port_car

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))


def _gamedb(rows: list[tuple], *, with_selectable: bool) -> bytes:
    """In-memory SQLite gamedb.slt with a Data_Car table matching FH1 or FM4."""
    db = sqlite3.connect(":memory:")
    if with_selectable:
        db.execute("CREATE TABLE Data_Car (MediaName TEXT, Year INT, IsDrivable INT, IsSelectable INT)")
        db.executemany("INSERT INTO Data_Car VALUES (?, ?, ?, ?)", rows)
    else:
        db.execute("CREATE TABLE Data_Car (MediaName TEXT, Year INT, IsDrivable INT)")
        db.executemany("INSERT INTO Data_Car VALUES (?, ?, ?)", rows)
    blob = db.serialize()
    db.close()
    return blob


def _car_zip(name: str, extra: dict[str, bytes] | None = None) -> bytes:
    return _zip({f"{name}.carbin": b"main", f"{name}_cockpit.carbin": b"cockpit", **(extra or {})})


def test_roster_reads_playable_flags_from_disc_gamedb_across_disc_order():
    """FH1 IsSelectable=0 marks traffic stubs as playable=False; FM4 disc 2 cars inherit
    Data_Car.IsDrivable=1 from FM4 disc 1 regardless of disc argument order."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fh1_db = _gamedb(
            [
                ("CHR_PTCruiser_04", 2004, 1, 0),
                ("FOR_TaurusSHO_10", 2010, 1, 0),
                ("DOD_Durango_99", 1999, 1, 0),
                ("CHE_ImpalaSS_64", 1964, 1, 1),
            ],
            with_selectable=True,
        )
        fm4_db = _gamedb(
            [
                ("CHR_PTCruiser_04", 2004, 1),
                ("FOR_TaurusSHO_10", 2010, 1),
                ("CHE_ImpalaSS_64", 1964, 1),
            ],
            with_selectable=False,
        )
        fh1 = _disc(
            root / "fh1.iso",
            FH1,
            files={
                "media/db/gamedb.slt": fh1_db,
                "media/cars/CHR_PTCruiser_04.zip": _car_zip("CHR_PTCruiser_04", {"ShaderSettings.xml": b"<s/>"}),
                "media/cars/FOR_TaurusSHO_10.zip": _car_zip("FOR_TaurusSHO_10", {"ShaderSettings.xml": b"<s/>"}),
                "media/cars/DOD_Durango_99.zip": _car_zip("DOD_Durango_99"),
                "media/cars/CHE_ImpalaSS_64.zip": _car_zip("CHE_ImpalaSS_64"),
            },
        )
        fm4_d1 = _disc(
            root / "fm4_d1.iso",
            FM4,
            1,
            2,
            files={
                "Media/db/gamedb.slt": fm4_db,
                # FM4 Taurus SHO intentionally lacks ShaderSettings.xml (as on the real disc).
                "Media/cars/FOR_TaurusSHO_10.zip": _car_zip("FOR_TaurusSHO_10"),
                "Media/cars/CHE_ImpalaSS_64.zip": _car_zip("CHE_ImpalaSS_64"),
            },
        )
        # Put CHR_PTCruiser_04 in an FM4 disc 2 PIRS car pack (no gamedb on disc 2).
        inner_d2 = _zip(
            {
                "media/cars/CHR_PTCruiser_04/chr_ptcruiser_04.carbin": b"main",
                "media/cars/CHR_PTCruiser_04/chr_ptcruiser_04_cockpit.carbin": b"cockpit",
            }
        )
        d2_pack = _live({"Media/DLCZips/0002_pri_65.zip": inner_d2}, "2001-2005 Car Pack")
        fm4_d2 = _disc(
            root / "fm4_d2.iso",
            FM4,
            2,
            2,
            files={"content/0000000000000000/4d530910/00000002/4d53091000000002": d2_pack},
        )

        # Pass FM4 disc 2 BEFORE FM4 disc 1 and FH1 to verify order independence.
        cars, _ = forza_roster.roster([fm4_d2, fh1, fm4_d1])

        # Stub-vs-full overlaps pick FM4 (disc 1 and disc 2 alike).
        _, pt = port_car.pick_source(cars, port_car.CarRequest("CHR_PTCruiser_04", None))
        assert pt.game == "FM4" and pt.playable is True and "2001-2005 Car Pack" in pt.where
        _, taurus = port_car.pick_source(cars, port_car.CarRequest("FOR_TaurusSHO_10", None))
        assert taurus.game == "FM4" and taurus.playable is True

        # Playable overlap keeps FH1 preference.
        _, impala = port_car.pick_source(cars, port_car.CarRequest("CHE_ImpalaSS_64", None))
        assert impala.game == "FH1" and impala.playable is True

        # Single-source FH1 AI-traffic stub still works.
        _, durango = port_car.pick_source(cars, port_car.CarRequest("DOD_Durango_99", None))
        assert durango.game == "FH1" and durango.playable is False

        # Explicit @fh1 / @fm4 overrides are respected even when FH1 is a stub.
        _, pt_fh1 = port_car.pick_source(cars, port_car.CarRequest("CHR_PTCruiser_04", "FH1"))
        assert pt_fh1.game == "FH1" and pt_fh1.playable is False
        _, impala_fm4 = port_car.pick_source(cars, port_car.CarRequest("CHE_ImpalaSS_64", "FM4"))
        assert impala_fm4.game == "FM4" and impala_fm4.playable is True


def test_choose_source_prefers_playable_over_missing_optional_inputs():
    """A player-selectable source beats a non-selectable stub even if the stub carries extra
    optional files (e.g. ShaderSettings.xml on FH1 Taurus SHO / Prius vs FM4 disc 1)."""
    fh1_stub = forza_roster.Source("FH1", "FH1", "media/cars/x.zip", 0, 0, "car", "fh1.iso", playable=False)
    fm4_full = forza_roster.Source("FM4", "FM4 disc 1", "Media/cars/x.zip", 0, 0, "car", "fm4.iso", playable=True)
    fm4_dlc = forza_roster.Source(
        "FM4", "FM4 DLC / Pack", "a.zip::media/cars/x/", 0, 0, "car", "", "pkg", playable=True
    )
    wanted = ["x.carbin", "x_cockpit.carbin", "shadersettings.xml"]
    listing = {
        id(fh1_stub): {"x.carbin", "x_cockpit.carbin", "shadersettings.xml"},
        id(fm4_full): {"x.carbin", "x_cockpit.carbin"},
        id(fm4_dlc): {"x.carbin", "x_cockpit.carbin"},
    }

    best, notes = forza_roster.choose_source([fh1_stub, fm4_full], wanted, ("FH1", "FM4"), lambda s: listing[id(s)])
    assert best is fm4_full
    assert notes == [
        "FH1: all 3 inputs, not player-selectable",
        "FM4 disc 1: no shadersettings.xml",
    ]

    best_dlc, _ = forza_roster.choose_source([fh1_stub, fm4_dlc], wanted, ("FH1", "FM4"), lambda s: listing[id(s)])
    assert best_dlc is fm4_dlc

    # When every source is unplayable, fall back to input completeness then game order.
    fm4_stub = forza_roster.Source("FM4", "FM4 disc 1", "Media/cars/x.zip", 0, 0, "car", "fm4.iso", playable=False)
    listing[id(fm4_stub)] = {"x.carbin", "x_cockpit.carbin", "shadersettings.xml"}
    fallback, _ = forza_roster.choose_source([fm4_stub, fh1_stub], wanted, ("FH1", "FM4"), lambda s: listing[id(s)])
    assert fallback is fh1_stub


def test_pick_source_prefers_playable_fm4_dlc_over_fh1_stub():
    """An FH1 traffic stub overlapping an FM4 DLC player car picks the FM4 DLC car."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fh1_db = _gamedb([("TEST_Car_10", 2010, 1, 0)], with_selectable=True)
        fh1 = _disc(
            root / "fh1.iso",
            FH1,
            files={
                "media/db/gamedb.slt": fh1_db,
                "media/cars/TEST_Car_10.zip": _zip({w.format(name="test_car_10"): b"x" for w in port_car.WANTED}),
            },
        )
        car_strings, car_refs = _lsb2("Data_Car", {"IDS_DisplayName_1": "Test Car", "IDS_ModelShort_1": "Car"})
        merge = sqlite3.connect(":memory:")
        merge.execute(
            "CREATE TABLE Data_Car (Id, Year, MakeID, DisplayName, ModelShort, MediaName, FamilyModelID, IsDrivable)"
        )
        merge.execute(
            "INSERT INTO Data_Car VALUES (1, 2010, 1, ?, ?, 'TEST_Car_10', 1, 1)",
            (car_refs["IDS_DisplayName_1"], car_refs["IDS_ModelShort_1"]),
        )
        merge_bytes = merge.serialize()
        merge.close()
        inner = _zip(
            {
                "media/cars/TEST_Car_10/test_car_10.carbin": b"main",
                "media/cars/TEST_Car_10/test_car_10_cockpit.carbin": b"cockpit",
                "media/db/patch/34000_merge.slt": merge_bytes,
            }
        )
        pkg_path = root / "pack"
        pkg_path.write_bytes(
            _live(
                {
                    "Media/DLCZips/34_pri_65.zip": inner,
                    "Media/DLCZips/StringTables_pri_25034.zip": _zip({"EN/Data_Car.str": car_strings}),
                },
                "Test Pack",
            )
        )
        cars, _ = forza_roster.roster([fh1], forza_roster.dlc_packages(pkg_path))
        _, chosen = port_car.pick_source(cars, port_car.CarRequest("TEST_Car_10", None))
        assert chosen.game == "FM4" and chosen.dlc and chosen.playable is True


def test_roster_cache_roundtrip_preserves_playable_flag():
    """forza-roster.json cache serialization preserves Source.playable=False."""
    stub = forza_roster.Source(
        "FH1", "FH1", "media/cars/VW_Beetle_04.zip", 100, 10, "car", iso="fh1.iso", playable=False
    )
    full = forza_roster.Source("FM4", "FM4 disc 2", "p.zip::media/cars/VW_Beetle_04/", 200, 10, "car", iso="fm4.iso")
    raw = [forza_roster._source_to_cache(s, keep_files=True) for s in (stub, full)]
    restored = [forza_roster._source_from_cache(r) for r in raw]
    assert restored[0].playable is False
    assert restored[1].playable is True
    assert forza_roster.ROSTER_CACHE_VERSION >= 2


def test_web_builder_roster_rows_prefer_full_fm4_over_fh1_stub():
    """Web Builder's _build_roster_rows picks FM4 for stub-overridden overlaps while keeping
    playable overlaps and single-source FH1 stubs on FH1."""
    import worker_py  # type: ignore[import-not-found]

    from dsfforza.game import gui_assets

    roster_cars = {
        "chr_ptcruiser_04": forza_roster.Car(
            "CHR_PTCruiser_04",
            [
                forza_roster.Source(
                    "FH1", "FH1", "media/cars/CHR_PTCruiser_04.zip", 4580000, 30, "car", iso="fh1.iso", playable=False
                ),
                forza_roster.Source(
                    "FM4",
                    "FM4 disc 2 / 2001-2005",
                    "0002.zip::media/cars/CHR_PTCruiser_04/",
                    12350000,
                    40,
                    "car",
                    iso="fm4_d2.iso",
                    package="pkg",
                    playable=True,
                ),
            ],
            year=2004,
        ),
        "che_impalass_64": forza_roster.Car(
            "CHE_ImpalaSS_64",
            [
                forza_roster.Source(
                    "FH1", "FH1", "media/cars/CHE_ImpalaSS_64.zip", 9000000, 40, "car", iso="fh1.iso", playable=True
                ),
                forza_roster.Source(
                    "FM4",
                    "FM4 disc 1",
                    "Media/cars/CHE_ImpalaSS_64.zip",
                    9500000,
                    40,
                    "car",
                    iso="fm4_d1.iso",
                    playable=True,
                ),
            ],
            year=1964,
        ),
        "dod_durango_99": forza_roster.Car(
            "DOD_Durango_99",
            [
                forza_roster.Source(
                    "FH1", "FH1", "media/cars/DOD_Durango_99.zip", 4500000, 30, "car", iso="fh1.iso", playable=False
                ),
            ],
            year=1999,
        ),
    }
    fake_texts = {
        "CHR_PTCruiser_04": {"make": "CHRYSLER", "model": "PT CRUISER GT", "family": None, "year": 2004},
        "CHE_ImpalaSS_64": {"make": "CHEVROLET", "model": "IMPALA SS", "family": None, "year": 1964},
        "DOD_Durango_99": {"make": "DODGE", "model": "DURANGO", "family": None, "year": 1999},
    }
    with mock.patch.object(gui_assets, "car_texts", return_value=fake_texts):
        rows = worker_py._build_roster_rows(roster_cars, [], {}, "git deadbeef")
    by_media = {r["media"]: r for r in rows}
    assert by_media["CHR_PTCruiser_04"]["game"] == "FM4"
    assert by_media["CHR_PTCruiser_04"]["key"] == "forza.fm4.CHR_PTCruiser_04"
    assert by_media["CHR_PTCruiser_04"]["source"]["playable"] is True
    assert by_media["CHE_ImpalaSS_64"]["game"] == "FH1"
    assert by_media["CHE_ImpalaSS_64"]["key"] == "forza.fh1.CHE_ImpalaSS_64"
    assert by_media["DOD_Durango_99"]["game"] == "FH1"
    assert by_media["DOD_Durango_99"]["source"]["playable"] is False
