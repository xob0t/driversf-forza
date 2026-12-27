"""Stock wheel archive resolution (`Data_Car.StockWheelID -> List_Wheels.MediaName`) and
cache-stamp invalidation in `port_car.extract_wheel` / `prepare_car` (issue #1033)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
from unittest import mock

from tests.test_discs import FH1, FM4, _disc, _zip
from tests.test_dlc import _live

from dsfforza.build import fm4_dlc, forza_roster, port_car


def test_default_base_refreshes_both_sheets_and_preserves_legacy_cache_only():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = "media/cars/car.zip"
        files = {
            "car.carbin": b"main",
            "NoDamage.xds": b"plain",
            "nodamage_LOD0.xds": b"plain cockpit",
            "nodamage_darkGrey.xds": b"grey",
            "NoDamage_darkGrey_LOD0.XDS": b"grey cockpit",
            "nodamage_silvertrim.xds": b"silver",
        }
        iso = _disc(root / "test.iso", FH1, files={path: _zip(files)})
        src = forza_roster.Source("FH1", "FH1", path, 0, len(files), "car", iso=str(iso))
        db = root / "game.slt"
        con = sqlite3.connect(db)
        con.executescript("""
            CREATE TABLE Data_Car(Id, MediaName);
            INSERT INTO Data_Car VALUES(5, 'CAR'), (6, 'other');
            CREATE TABLE Combo_Colors(Ordinal, Sequence, BaseTexture);
            INSERT INTO Combo_Colors VALUES(6, 1, 'nodamage.tga'), (5, 7, 'nodamage.tga'),
                (5, 1, 'NODAMAGE_DARKGREY.TGA');
        """)
        con.close()
        folder = port_car.extract_car(src, "car", root)
        stamp = folder / "source.json"
        old = json.loads(stamp.read_text())
        old.pop("default_base")
        stamp.write_text(json.dumps(old))
        main = folder / "NoDamage.xds"
        cockpit = folder / "nodamage_LOD0.xds"
        with mock.patch.object(port_car, "open_car_zip", side_effect=AssertionError):
            assert port_car.extract_car(src, "car", root, cache_only=True, gamedb=db) == folder
        assert json.loads(stamp.read_text()) == old
        assert (main.read_bytes(), cockpit.read_bytes()) == (b"plain", b"plain cockpit")

        port_car.extract_car(src, "car", root, gamedb=db)
        assert (main.read_bytes(), cockpit.read_bytes()) == (b"grey", b"grey cockpit")
        assert json.loads(stamp.read_text())["variants"] == {
            "nodamage.xds": "nodamage_darkgrey.xds",
            "nodamage_lod0.xds": "nodamage_darkgrey_lod0.xds",
        }
        assert len([p for p in folder.iterdir() if p.suffix.lower() == ".xds"]) == 2
        with mock.patch.object(port_car, "open_car_zip", side_effect=AssertionError):
            assert port_car.extract_car(src, "car", root, gamedb=db) == folder

        # The RAV4 silvertrim sheet has no matching LOD0. Replacing a complete
        # pair must restore plain LOD0 and remove the old variant provenance.
        for base, expected in [("nodamage_silvertrim.tga", b"silver"), ("absent.tga", b"plain"), ("", b"plain")]:
            con = sqlite3.connect(db)
            con.execute("UPDATE Combo_Colors SET BaseTexture=? WHERE Ordinal=5 AND Sequence=1", (base,))
            con.commit()
            con.close()
            port_car.extract_car(src, "car", root, gamedb=db)
            assert (main.read_bytes(), cockpit.read_bytes()) == (expected, b"plain cockpit")
            variants = json.loads(stamp.read_text())["variants"]
            assert variants == ({"nodamage.xds": "nodamage_silvertrim.xds"} if expected == b"silver" else {})


def test_default_base_beats_sorted_variant_without_plain():
    names = {"nodamagegreen.xds", "nodamagegreen_lod0.xds", "nodamageredb.xds", "nodamageredb_lod0.xds"}
    assert port_car.colour_variants(names, set(), "nodamageredb") == {
        "nodamage.xds": "nodamageredb.xds",
        "nodamage_lod0.xds": "nodamageredb_lod0.xds",
    }
    assert port_car.colour_variants(names, set(), "absent")["nodamage.xds"] == "nodamagegreen.xds"


def _wheel_db(
    cars: list[tuple[str, int | None]],
    wheels: list[tuple[int, str | None]],
    *,
    first_car_id: int = 1,
) -> bytes:
    """In-memory SQLite gamedb with Data_Car(MediaName, StockWheelID) and List_Wheels(ID, MediaName)."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE Data_Car (Id INTEGER PRIMARY KEY, MediaName TEXT, StockWheelID INTEGER)")
    db.execute("CREATE TABLE List_Wheels (ID INTEGER PRIMARY KEY, MediaName TEXT)")
    for idx, (media, swid) in enumerate(cars, start=first_car_id):
        db.execute("INSERT INTO Data_Car VALUES (?, ?, ?)", (idx, media, swid))
    for wid, wmedia in wheels:
        db.execute("INSERT INTO List_Wheels VALUES (?, ?)", (wid, wmedia))
    blob = db.serialize()
    db.close()
    return blob


def _write_db(path: Path, blob: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    return path


def test_read_stock_wheels_and_stock_wheel_media_lookup():
    """DB helper resolves Data_Car.StockWheelID -> List_Wheels.MediaName case-insensitively
    and returns None gracefully on missing/partial DBs."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db_path = _write_db(
            root / "gamedb.slt",
            _wheel_db(
                [
                    ("HOL_1_CommodoreVE_11", 751),
                    ("AUS_ShowCaseMiniCooperS_65", 11111),
                    ("ORPHAN_Car_00", 99999),
                    ("NULL_Wheel_00", None),
                ],
                [(751, "HOL_88_CommodoreVE_11"), (11111, "AUS_MiniCooperS_65")],
            ),
        )
        assert port_car.stock_wheel_media(db_path, "HOL_1_CommodoreVE_11") == "HOL_88_CommodoreVE_11"
        assert port_car.stock_wheel_media(db_path, "hol_1_commodoreve_11") == "HOL_88_CommodoreVE_11"
        assert port_car.stock_wheel_media(db_path, "AUS_ShowCaseMiniCooperS_65") == "AUS_MiniCooperS_65"
        assert port_car.stock_wheel_media(db_path, "ORPHAN_Car_00") is None
        assert port_car.stock_wheel_media(db_path, "NULL_Wheel_00") is None
        assert port_car.stock_wheel_media(None, "HOL_1_CommodoreVE_11") is None
        assert port_car.stock_wheel_media(root / "missing.slt", "HOL_1_CommodoreVE_11") is None

        # A minimal DB without List_Wheels returns None without raising.
        minimal = root / "minimal.slt"
        con = sqlite3.connect(minimal)
        con.execute("CREATE TABLE Data_Car (MediaName TEXT)")
        con.execute("INSERT INTO Data_Car VALUES ('HOL_1_CommodoreVE_11')")
        con.commit()
        con.close()
        assert port_car.stock_wheel_media(minimal, "HOL_1_CommodoreVE_11") is None


def test_extract_wheel_resolves_fh1_and_fm4_disc_stock_wheels_and_invalidates_empty_cache():
    """FH1 Showcase and FM4 disc 1 race cars resolve StockWheelID -> List_Wheels.MediaName,
    invalidate pre-existing empty wheel_source.json stamps, and hit cache on subsequent calls."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"

        # FH1: AUS_ShowCaseMiniCooperS_65 -> AUS_MiniCooperS_65
        fh1_db = _write_db(
            root / "fh1_gamedb.slt",
            _wheel_db([("AUS_ShowCaseMiniCooperS_65", 11111)], [(11111, "AUS_MiniCooperS_65")]),
        )
        fh1_iso = _disc(
            root / "fh1.iso",
            FH1,
            files={
                "media/cars/AUS_ShowCaseMiniCooperS_65.zip": _zip({"AUS_ShowCaseMiniCooperS_65.carbin": b"car"}),
                "media/wheels/AUS_MiniCooperS_65.zip": _zip(
                    {
                        "wheel.xds": b"mini-wheel-xds",
                        "AUS_MiniCooperS_65.carbin": b"mini-wheel-carbin",
                        "wheel2.xds": b"mini-blur-xds",
                    }
                ),
            },
        )
        fh1_src = forza_roster.Source(
            "FH1", "FH1", "media/cars/AUS_ShowCaseMiniCooperS_65.zip", 0, 1, "car", iso=str(fh1_iso)
        )
        # Pre-seed an old empty wheel_source.json (pre-fix cache state).
        fh1_car_dir = cache / "fh1" / "AUS_ShowCaseMiniCooperS_65"
        fh1_car_dir.mkdir(parents=True)
        (fh1_car_dir / port_car.WHEEL_STAMP).write_text(
            json.dumps(
                {
                    "path": "media/wheels/AUS_ShowCaseMiniCooperS_65.zip",
                    "prefix": "",
                    "wanted": list(port_car.WHEEL_FILES),
                    "files": [],
                }
            )
        )

        logs: list[str] = []
        files = port_car.extract_wheel(fh1_src, "AUS_ShowCaseMiniCooperS_65", cache, log=logs.append, gamedb=fh1_db)
        assert files == ["wheel.carbin", "wheel.xds", "wheel2.xds"]
        assert (fh1_car_dir / "wheel.xds").read_bytes() == b"mini-wheel-xds"
        assert (fh1_car_dir / "wheel.carbin").read_bytes() == b"mini-wheel-carbin"
        assert (fh1_car_dir / "wheel2.xds").read_bytes() == b"mini-blur-xds"
        assert len(logs) == 1 and "AUS_MiniCooperS_65.zip" in logs[0]

        # Second call hits cache without opening the ISO.
        logs.clear()
        with mock.patch.object(port_car, "XIso", side_effect=AssertionError("ISO should not be reopened")):
            files2 = port_car.extract_wheel(
                fh1_src, "AUS_ShowCaseMiniCooperS_65", cache, log=logs.append, gamedb=fh1_db
            )
        assert files2 == files and logs == []

        # FM4 disc 1: HOL_1_CommodoreVE_11 -> HOL_88_CommodoreVE_11 (including ShaderSettings.xml)
        fm4_db = _write_db(
            root / "fm4_gamedb.slt",
            _wheel_db([("HOL_1_CommodoreVE_11", 751)], [(751, "HOL_88_CommodoreVE_11")]),
        )
        fm4_iso = _disc(
            root / "fm4.iso",
            FM4,
            1,
            2,
            files={
                "Media/cars/HOL_1_CommodoreVE_11.zip": _zip({"HOL_1_CommodoreVE_11.carbin": b"car"}),
                "Media/wheels/HOL_88_CommodoreVE_11.zip": _zip(
                    {
                        "wheel.xds": b"hol88-xds",
                        "HOL_88_CommodoreVE_11.carbin": b"hol88-carbin",
                        "wheel2.xds": b"hol88-blur",
                        "ShaderSettings.xml": b"<ShaderSettings/>",
                    }
                ),
            },
        )
        fm4_src = forza_roster.Source(
            "FM4", "FM4 disc 1", "Media/cars/HOL_1_CommodoreVE_11.zip", 0, 1, "car", iso=str(fm4_iso)
        )
        fm4_car_dir = cache / "fm4" / "HOL_1_CommodoreVE_11"
        fm4_car_dir.mkdir(parents=True)
        (fm4_car_dir / port_car.WHEEL_STAMP).write_text(
            json.dumps(
                {
                    "path": "Media/wheels/HOL_1_CommodoreVE_11.zip",
                    "prefix": "",
                    "wanted": list(port_car.WHEEL_FILES),
                    "files": [],
                }
            )
        )
        files_fm4 = port_car.extract_wheel(fm4_src, "HOL_1_CommodoreVE_11", cache, log=lambda _: None, gamedb=fm4_db)
        assert files_fm4 == ["wheel.carbin", "wheel.xds", "wheel2.xds", "wheel_shadersettings.xml"]
        assert (fm4_car_dir / "wheel_shadersettings.xml").read_bytes() == b"<ShaderSettings/>"


def test_extract_wheel_resolves_fm4_disc2_pack_and_invalidates_empty_prefix_stamp():
    """FM4 disc 2 pack cars (e.g. BMW_6_M3GTR_01 -> BMW_2_M3GTR_05) resolve inside the pack's
    inner zip and invalidate pre-existing empty stamps whose prefix named the car."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        fm4_db = _write_db(
            root / "fm4_gamedb.slt",
            _wheel_db([("BMW_6_M3GTR_01", 234)], [(234, "BMW_2_M3GTR_05")]),
        )
        inner = _zip(
            {
                "media/cars/BMW_6_M3GTR_01/bmw_6_m3gtr_01.carbin": b"car",
                "media/wheels/BMW_2_M3GTR_05/wheel.xds": b"bmw2-xds",
                "media/wheels/BMW_2_M3GTR_05/bmw_2_m3gtr_05.carbin": b"bmw2-carbin",
                "media/wheels/BMW_2_M3GTR_05/wheel2.xds": b"bmw2-blur",
            }
        )
        pack_bytes = _live({"Media/DLCZips/0002_pri_65.zip": inner}, "2001-2005 Car Pack")
        pkg_path = "content/0000000000000000/4d530910/00000002/4d53091000000002"
        d2_iso = _disc(root / "fm4_d2.iso", FM4, 2, 2, files={pkg_path: pack_bytes})
        src = forza_roster.Source(
            "FM4",
            "FM4 disc 2 / 2001-2005 Car Pack",
            "Media/DLCZips/0002_pri_65.zip::media/cars/BMW_6_M3GTR_01/",
            0,
            1,
            "car",
            iso=str(d2_iso),
            package=pkg_path,
        )
        car_dir = cache / "fm4" / "BMW_6_M3GTR_01"
        car_dir.mkdir(parents=True)
        (car_dir / port_car.WHEEL_STAMP).write_text(
            json.dumps(
                {
                    "path": "Media/DLCZips/0002_pri_65.zip",
                    "prefix": "media/wheels/bmw_6_m3gtr_01/",
                    "wanted": list(port_car.WHEEL_FILES),
                    "files": [],
                }
            )
        )
        files = port_car.extract_wheel(src, "BMW_6_M3GTR_01", cache, log=lambda _: None, gamedb=fm4_db)
        assert files == ["wheel.carbin", "wheel.xds", "wheel2.xds"]
        assert (car_dir / "wheel.xds").read_bytes() == b"bmw2-xds"
        assert (car_dir / "wheel.carbin").read_bytes() == b"bmw2-carbin"
        stamp = json.loads((car_dir / port_car.WHEEL_STAMP).read_text())
        assert stamp["prefix"] == "media/wheels/bmw_2_m3gtr_05/"


def test_extract_wheel_fallback_when_stock_target_missing_and_both_missing():
    """If List_Wheels.MediaName is absent on disc, falls back to <CarMediaName>.zip and caches
    the fallback; if neither exists, returns [] gracefully and caches the miss."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        db_path = _write_db(
            root / "fh1_gamedb.slt",
            _wheel_db(
                [("LOT_ElanSprint_72", 77), ("GHOST_Car_99", 88)],
                [(77, "LOT_ElanElanSprint_72"), (88, "MISSING_Wheel_99")],
            ),
        )
        # Disc has LOT_ElanSprint_72.zip only (missing the typo'd LOT_ElanElanSprint_72.zip)
        # and neither archive for GHOST_Car_99.
        iso = _disc(
            root / "fh1.iso",
            FH1,
            files={
                "media/cars/LOT_ElanSprint_72.zip": _zip({"LOT_ElanSprint_72.carbin": b"car"}),
                "media/wheels/LOT_ElanSprint_72.zip": _zip(
                    {"wheel.xds": b"elan-xds", "LOT_ElanSprint_72.carbin": b"elan-carbin"}
                ),
                "media/cars/GHOST_Car_99.zip": _zip({"GHOST_Car_99.carbin": b"car"}),
            },
        )
        elan_src = forza_roster.Source("FH1", "FH1", "media/cars/LOT_ElanSprint_72.zip", 0, 1, "car", iso=str(iso))
        files = port_car.extract_wheel(elan_src, "LOT_ElanSprint_72", cache, log=lambda _: None, gamedb=db_path)
        assert files == ["wheel.carbin", "wheel.xds"]
        assert (cache / "fh1" / "LOT_ElanSprint_72" / "wheel.xds").read_bytes() == b"elan-xds"
        stamp = json.loads((cache / "fh1" / "LOT_ElanSprint_72" / port_car.WHEEL_STAMP).read_text())
        assert stamp["path"] == "media/wheels/LOT_ElanSprint_72.zip"
        assert stamp["stock"] == ["media/wheels/LOT_ElanElanSprint_72.zip", ""]
        # Second call hits fallback cache without opening ISO.
        with mock.patch.object(port_car, "XIso", side_effect=AssertionError("ISO should not be reopened")):
            assert (
                port_car.extract_wheel(elan_src, "LOT_ElanSprint_72", cache, log=lambda _: None, gamedb=db_path)
                == files
            )

        # Neither stock nor car media archive exists -> [] cached without reopening ISO.
        ghost_src = forza_roster.Source("FH1", "FH1", "media/cars/GHOST_Car_99.zip", 0, 1, "car", iso=str(iso))
        assert port_car.extract_wheel(ghost_src, "GHOST_Car_99", cache, log=lambda _: None, gamedb=db_path) == []
        with mock.patch.object(port_car, "XIso", side_effect=AssertionError("ISO should not be reopened")):
            assert port_car.extract_wheel(ghost_src, "GHOST_Car_99", cache, log=lambda _: None, gamedb=db_path) == []


def test_extract_wheel_case_only_difference_preserves_existing_cache_stamp():
    """When List_Wheels.MediaName differs from Car.MediaName only in case (e.g. CHE_VOLT_11 vs
    CHE_Volt_11), existing wheel_source.json stays a cache hit with zero re-extraction."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        db_path = _write_db(
            root / "fm4_gamedb.slt",
            _wheel_db([("CHE_Volt_11", 500)], [(500, "CHE_VOLT_11")]),
        )
        src = forza_roster.Source("FM4", "FM4 disc 1", "Media/cars/CHE_Volt_11.zip", 0, 1, "car", iso="unused.iso")
        car_dir = cache / "fm4" / "CHE_Volt_11"
        car_dir.mkdir(parents=True)
        (car_dir / port_car.WHEEL_STAMP).write_text(
            json.dumps(
                {
                    "path": "Media/wheels/CHE_Volt_11.zip",
                    "prefix": "",
                    "wanted": list(port_car.WHEEL_FILES),
                    "files": ["wheel.carbin", "wheel.xds"],
                }
            )
        )
        with mock.patch.object(port_car, "XIso", side_effect=AssertionError("ISO should not be opened")):
            files = port_car.extract_wheel(src, "CHE_Volt_11", cache, log=lambda _: None, gamedb=db_path)
        assert files == ["wheel.carbin", "wheel.xds"]


def test_extract_wheel_with_fm4_dlc_merged_gamedb():
    """FM4 DLC merge preserves List_Wheels rows so a DLC pack car resolves StockWheelID."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        disc_db = _write_db(root / "disc.slt", _wheel_db([("BASE_Car_10", 1)], [(1, "BASE_Car_10")]))
        patch_bytes = _wheel_db([("DLC_Race_12", 9001)], [(9001, "DLC_Base_12")], first_car_id=2001)
        merged_db = root / "merged.slt"
        fm4_dlc.merge(disc_db, [(34000, "media/db/patch/34000_merge.slt", patch_bytes)], merged_db)

        inner = _zip(
            {
                "media/cars/DLC_Race_12/dlc_race_12.carbin": b"car",
                "media/wheels/DLC_Base_12/wheel.xds": b"dlc-wheel-xds",
                "media/wheels/DLC_Base_12/dlc_base_12.carbin": b"dlc-wheel-carbin",
            }
        )
        pack_path = root / "dlc_pack"
        pack_path.write_bytes(_live({"Media/DLCZips/34_pri_65.zip": inner}, "Test DLC Pack"))
        src = forza_roster.Source(
            "FM4",
            "FM4 DLC / Test DLC Pack",
            "Media/DLCZips/34_pri_65.zip::media/cars/DLC_Race_12/",
            0,
            1,
            "car",
            iso="",
            package=str(pack_path),
        )
        files = port_car.extract_wheel(src, "DLC_Race_12", cache, log=lambda _: None, gamedb=merged_db)
        assert files == ["wheel.carbin", "wheel.xds"]
        assert (cache / "fm4" / "DLC_Race_12" / "wheel.xds").read_bytes() == b"dlc-wheel-xds"
        assert (cache / "fm4" / "DLC_Race_12" / "wheel.carbin").read_bytes() == b"dlc-wheel-carbin"


def test_extract_wheel_cleans_stale_files_on_reextract():
    """Re-extracting from a different wheel archive removes stale optional files (e.g.
    wheel_shadersettings.xml) that the new archive does not provide."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        db_path = _write_db(root / "fm4.slt", _wheel_db([("CAR_A_10", 2)], [(2, "CAR_B_10")]))
        iso = _disc(
            root / "fm4.iso",
            FM4,
            1,
            2,
            files={"Media/wheels/CAR_B_10.zip": _zip({"wheel.xds": b"new-xds"})},
        )
        src = forza_roster.Source("FM4", "FM4 disc 1", "Media/cars/CAR_A_10.zip", 0, 1, "car", iso=str(iso))
        car_dir = cache / "fm4" / "CAR_A_10"
        car_dir.mkdir(parents=True)
        (car_dir / "wheel_shadersettings.xml").write_bytes(b"stale-settings")
        (car_dir / port_car.WHEEL_STAMP).write_text(
            json.dumps(
                {
                    "path": "Media/wheels/CAR_A_10.zip",
                    "prefix": "",
                    "wanted": list(port_car.WHEEL_FILES),
                    "files": ["wheel.xds", "wheel_shadersettings.xml"],
                }
            )
        )
        files = port_car.extract_wheel(src, "CAR_A_10", cache, log=lambda _: None, gamedb=db_path)
        assert files == ["wheel.xds"]
        assert not (car_dir / "wheel_shadersettings.xml").exists()


def test_prepare_car_passes_for_source_gamedb_to_extract_wheel():
    """prepare_car resolves gamedb via fm4_dlc.for_source before extract_wheel and passes it in
    (shared by port_car, port_batch.worker, and web/worker_py.build_car)."""
    from types import SimpleNamespace

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fake_db = root / "fm4" / "gamedb.slt"
        fake_folder = root / "fm4" / "HOL_1_CommodoreVE_11"
        src = forza_roster.Source("FM4", "FM4 disc 1", "Media/cars/HOL_1_CommodoreVE_11.zip", 0, 1, "car", iso="d1.iso")
        args = SimpleNamespace(cache=root, damage=None, no_cockpit=True)
        seen_wheel_kwargs: dict = {}

        def fake_extract_wheel(_source, _media, _cache, _log, **kwargs):
            seen_wheel_kwargs.update(kwargs)
            return []

        fake_car = SimpleNamespace(body=[])
        with (
            mock.patch.object(fm4_dlc, "for_source", return_value=fake_db) as mock_for_source,
            mock.patch.object(port_car, "extract_car", return_value=fake_folder),
            mock.patch.object(port_car, "extract_wheel", side_effect=fake_extract_wheel),
            mock.patch.object(port_car, "extract_brakes", return_value=[]),
            mock.patch.object(port_car, "extract_colour_settings", return_value=[]),
            mock.patch.object(port_car, "extract_trim_media", return_value=None),
            mock.patch.object(port_car.forza2dsf, "load_car", return_value=fake_car),
            mock.patch.object(port_car.forza2dsf, "car_dims", return_value=SimpleNamespace()),
            mock.patch.object(port_car, "_pick_hosts", return_value=(266, None, {}, None)),
        ):
            prep = port_car.prepare_car(args, src, "HOL_1_CommodoreVE_11", [Path("d1.iso")], log=lambda _: None)

        mock_for_source.assert_called_once_with(src, [Path("d1.iso")], root)
        assert seen_wheel_kwargs == {"gamedb": fake_db}
        assert prep.gamedb == fake_db


def test_main_passes_plain_glass_to_run_lint():
    """#1074: standalone port_car.main() passes plain_glass=port_batch.plain_glass(c) to run_lint()."""
    from types import SimpleNamespace

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dsf = root / "vanilla.sp"
        dsf.write_bytes(b"vanilla")
        out_sp = root / "out.sp"

        roadster_report = {
            "lods": {"full": 0, "exterior": 0},
            "placement": {"source": "test"},
            "cockpit": {"eye": [0.0, 1.0, 0.0], "interior": {"glass_windows": {"lamp": {"triangles": 4}}}},
        }
        coupe_report = {
            "lods": {"full": 0, "exterior": 0},
            "placement": {"source": "test"},
            "cockpit": {
                "eye": [0.0, 1.0, 0.0],
                "interior": {"glass_windows": {"windscreen": {"host_window": 0, "triangles": 4}}},
            },
        }
        src_r = forza_roster.Source("FH1", "FH1", "p1", 0, 1, "car", iso="fh1.iso")
        src_c = forza_roster.Source("FH1", "FH1", "p2", 0, 1, "car", iso="fh1.iso")
        rcars = {
            "ROADSTER_01": SimpleNamespace(name="ROADSTER_01", year=2010, games="FH1"),
            "COUPE_01": SimpleNamespace(name="COUPE_01", year=2010, games="FH1"),
        }
        preps = {
            "ROADSTER_01": SimpleNamespace(source=src_r, host=205),
            "COUPE_01": SimpleNamespace(source=src_c, host=205),
        }
        reports = {"ROADSTER_01": roadster_report, "COUPE_01": coupe_report}

        def fake_pick(_cars, req):
            rc = rcars[req.media]
            return rc, preps[req.media].source

        def fake_prepare(_args, _src, media, _isos, _log):
            return preps[media]

        def fake_convert(_stream, _entries, prep, _sid, *_a, **_kw):
            media = "ROADSTER_01" if prep.source is src_r else "COUPE_01"
            return [object(), object(), object()], reports[media]

        def fake_car_entry(media, _year, _games, source, _cache, sid, host, _host_name, report, **_kw):
            return {"media": media, "game": source.game, "spool_id": sid, "host": host, **report}

        def fake_write_chunk(handle, *_a, **_kw):
            handle.write(b"merged")

        lint_calls: list[tuple[int, bool]] = []

        def fake_run_lint(_out, sid, _dsf, _host, _share, *, plain_glass=False):
            lint_calls.append((sid, plain_glass))
            return True, "ok"

        fake_root = SimpleNamespace(entries=[SimpleNamespace(name="Host")] * 7)
        sslp_rows = [(205, 0, 0), (1, 1, 0), (1001, 2, 1), (2001, 3, 2), (2, 4, 0), (1002, 5, 1), (2002, 6, 2)]
        argv = [
            "--dsf",
            str(dsf),
            "--out",
            str(out_sp),
            "--iso",
            "fh1.iso",
            "--first-id",
            "1",
            "--car",
            "ROADSTER_01",
            "--car",
            "COUPE_01",
        ]
        with (
            mock.patch.object(port_car, "roster", return_value=(rcars, {})),
            mock.patch.object(port_car, "pick_source", side_effect=fake_pick),
            mock.patch.object(port_car, "prepare_car", side_effect=fake_prepare),
            mock.patch.object(port_car, "read_chunk", return_value=fake_root),
            mock.patch.object(port_car, "build_limits", return_value=({}, {})),
            mock.patch.object(port_car.clone_vehicle, "sslp_records", return_value=sslp_rows),
            mock.patch.object(port_car.clone_vehicle, "taken_ids", return_value={205}),
            mock.patch.object(port_car, "convert_car", side_effect=fake_convert),
            mock.patch.object(port_car.clone_vehicle, "register_clones"),
            mock.patch.object(port_car, "car_entry", side_effect=fake_car_entry),
            mock.patch.object(port_car, "_check_merge_clashes"),
            mock.patch.object(port_car.vehicle_spool, "output_version", return_value=3),
            mock.patch.object(port_car, "write_chunk", side_effect=fake_write_chunk),
            mock.patch.object(port_car, "run_lint", side_effect=fake_run_lint),
            mock.patch.object(port_car, "lua_snippet", return_value="return {}\n"),
        ):
            port_car.main(argv)

        assert lint_calls == [(1, True), (2, False)]


def test_extract_wood_stamped_casing_and_stale_cleanup():
    """#507 PR B: extract_wood extracts wood.xds / Wood.xds on demand when <car>_cockpit.carbin
    has a wood subsection, hits its wood_source.json stamp without reopening the zip, skips
    non-wood cockpits, preserves cached wood.xds in cache_only mode, and unlinks stale wood.xds
    when the source changes to one lacking wood.xds."""
    from types import SimpleNamespace

    from dsfforza.formats import carbin

    class FakeEntry:
        def __init__(self, filename: str):
            self.filename = filename

        def is_dir(self) -> bool:
            return False

    class FakeArchive:
        def __init__(self, files: dict[str, bytes]):
            self._files = files

        def entries(self):
            return [FakeEntry(k) for k in self._files]

        def read(self, entry: FakeEntry) -> bytes:
            return self._files[entry.filename]

    class FakeHandle:
        def close(self) -> None:
            pass

    def _cockpit_with(mat: str) -> list[carbin.Section]:
        v = [carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0))] * 3
        return [
            carbin.Section(
                "interior",
                (0.0, 0.0, 0.0),
                (0.0, 0.0, 0.0),
                (0.0, 0.0, 0.0),
                lod0_vertices=v,
                subsections=[carbin.SubSection(mat, 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
            )
        ]

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "fm4" / "ALF_GTA_65"
        folder.mkdir(parents=True)
        src1 = forza_roster.Source("FM4", "FM4 disc 1", "media/cars/ALF_GTA_65.zip", 0, 1, "car", iso="d1.iso")
        src2 = forza_roster.Source(
            "FM4", "FM4 DLC", "media/cars/ALF_GTA_65/", 0, 1, "car", package="/wt1/assets/dlc.pak"
        )
        src2_other_wt = forza_roster.Source(
            "FM4", "FM4 DLC", "media/cars/ALF_GTA_65/", 0, 1, "car", package="/wt2/assets/dlc.pak"
        )
        opens = 0

        def open_wood(_src):
            nonlocal opens
            opens += 1
            if _src is src1:
                return FakeHandle(), FakeArchive({"Wood.xds": b"WOOD_BYTES_1"}), ""
            return FakeHandle(), FakeArchive({"interior_LOD0.xds": b"NO_WOOD"}), ""

        # 1. Non-wood cockpit: never opens zip, writes no stamp.
        with (
            mock.patch.object(port_car.cockpit, "load_cockpit", return_value=_cockpit_with("leather")),
            mock.patch.object(port_car, "open_car_zip", side_effect=open_wood),
        ):
            assert port_car.extract_wood(src1, "ALF_GTA_65", folder, log=lambda _: None) == []
            assert opens == 0
            assert not (folder / port_car.WOOD_STAMP).exists()

        # 2. Wood cockpit with capitalized Wood.xds in archive: extracts canonical wood.xds and stamps it.
        with (
            mock.patch.object(port_car.cockpit, "load_cockpit", return_value=_cockpit_with("wood")),
            mock.patch.object(port_car, "open_car_zip", side_effect=open_wood),
        ):
            assert port_car.extract_wood(src1, "ALF_GTA_65", folder, log=lambda _: None) == ["wood.xds"]
            assert opens == 1
            assert (folder / "wood.xds").read_bytes() == b"WOOD_BYTES_1"
            stamp = json.loads((folder / port_car.WOOD_STAMP).read_text())
            assert stamp["files"] == ["wood.xds"] and stamp["path"] == src1.path

            # 3. Second call hits stamp without reopening zip.
            assert port_car.extract_wood(src1, "ALF_GTA_65", folder, log=lambda _: None) == ["wood.xds"]
            assert opens == 1

            # 4. Deleted wood.xds triggers check_files=True re-extraction.
            (folder / "wood.xds").unlink()
            assert port_car.extract_wood(src1, "ALF_GTA_65", folder, log=lambda _: None) == ["wood.xds"]
            assert opens == 2
            assert (folder / "wood.xds").read_bytes() == b"WOOD_BYTES_1"

            # 5. cache_only mode preserves existing wood.xds without opening zip even on a different source.
            assert port_car.extract_wood(src2, "ALF_GTA_65", folder, log=lambda _: None, cache_only=True) == [
                "wood.xds"
            ]
            assert opens == 2
            assert (folder / "wood.xds").is_file()

            # 6. Source change to an archive lacking wood.xds unlinks stale wood.xds and stamps portable package basename.
            assert port_car.extract_wood(src2, "ALF_GTA_65", folder, log=lambda _: None) == []
            assert opens == 3
            assert not (folder / "wood.xds").exists()
            stamp2 = json.loads((folder / port_car.WOOD_STAMP).read_text())
            assert stamp2["files"] == [] and stamp2["package"] == "dlc.pak"
            # Another worktree path to the same DLC package hits the stamp without reopening the zip.
            assert port_car.extract_wood(src2_other_wt, "ALF_GTA_65", folder, log=lambda _: None) == []
            assert opens == 3

        # 7. prepare_car invokes extract_wood when not args.no_cockpit.
        args = SimpleNamespace(cache=Path(tmp), damage=None, no_cockpit=False)
        fake_car = SimpleNamespace(body=[])
        with (
            mock.patch.object(fm4_dlc, "for_source", return_value=None),
            mock.patch.object(port_car, "extract_car", return_value=folder),
            mock.patch.object(port_car, "extract_wheel", return_value=[]),
            mock.patch.object(port_car, "extract_brakes", return_value=[]),
            mock.patch.object(port_car, "extract_colour_settings", return_value=[]),
            mock.patch.object(port_car, "extract_dash", return_value=[]),
            mock.patch.object(port_car, "extract_wood", return_value=["wood.xds"]) as mock_wood,
            mock.patch.object(port_car, "extract_trim_media", return_value=None),
            mock.patch.object(port_car.forza2dsf, "load_car", return_value=fake_car),
            mock.patch.object(port_car.forza2dsf, "car_dims", return_value=SimpleNamespace()),
            mock.patch.object(port_car, "_pick_hosts", return_value=(266, None, {}, None)),
        ):
            port_car.prepare_car(args, src1, "ALF_GTA_65", [Path("d1.iso")], log=lambda _: None)
        mock_wood.assert_called_once()
