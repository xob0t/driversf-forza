"""Offline unit tests for cache-only roster discovery, extraction fallback, and batch builds
when Forza Xbox 360 ISO disc images are absent or `--cache-only` is passed."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.test_discs import FH1, FM4, _disc, _zip

from dsfforza.build import fm4_dlc, forza_roster, port_batch, port_car


def _assert_system_exit(fn, match: str | None = None) -> SystemExit:
    try:
        fn()
    except SystemExit as exc:
        if match is not None and not re.search(match, str(exc)):
            raise AssertionError(f"SystemExit {str(exc)!r} did not match {match!r}") from exc
        return exc
    raise AssertionError("expected SystemExit")


def _write_gamedb(path: Path, rows: list[tuple], *, with_selectable: bool) -> Path:
    """Write a minimal SQLite gamedb.slt with Data_Car rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        if with_selectable:
            db.execute("CREATE TABLE Data_Car (MediaName TEXT, Year INT, IsDrivable INT, IsSelectable INT)")
            db.executemany("INSERT INTO Data_Car VALUES (?, ?, ?, ?)", rows)
        else:
            db.execute("CREATE TABLE Data_Car (MediaName TEXT, Year INT, IsDrivable INT)")
            db.executemany("INSERT INTO Data_Car VALUES (?, ?, ?)", rows)
        db.commit()
    finally:
        db.close()
    return path


def _seed_car(
    cache: Path,
    game: str,
    media: str,
    *,
    where: str | None = None,
    iso: str = "",
    package: str = "",
    path: str | None = None,
    extra_files: dict[str, bytes] | None = None,
    write_stamp: bool = True,
    write_carbin: bool = True,
) -> Path:
    """Create a synthetic extracted car folder under `<cache>/<game>/<media>/`."""
    folder = cache / game.lower() / media
    folder.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    if write_carbin:
        (folder / f"{media}.carbin").write_bytes(b"carbin")
        written.append(f"{media}.carbin")
    for rel, data in (extra_files or {}).items():
        target = folder / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written.append(rel)
    if write_stamp:
        stamp = {
            "game": game.upper(),
            "where": where or game.upper(),
            "iso": iso,
            "package": package,
            "path": path or f"media/cars/{media}.zip",
            "files": sorted(written),
            "wanted": list(port_car.WANTED),
            "variants": {},
        }
        (folder / "source.json").write_text(json.dumps(stamp, indent=1), encoding="utf-8")
    return folder


def test_scan_cache_reads_fh1_fm4_and_dlc_with_gamedb_metadata():
    """scan_cache discovers FH1, FM4 disc 1/2, FM4 DLC, and stamp-less car folders,
    skips non-car helper dirs and incomplete folders, and reads year/playable from gamedb."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        db_dir = root / "db"

        _write_gamedb(
            cache / "fh1" / "gamedb.slt",
            [("AST_One77_10", 2010, 1, 1), ("DOD_Durango_99", 1999, 1, 0)],
            with_selectable=True,
        )
        _write_gamedb(
            cache / "fm4" / "gamedb.slt",
            [("BMW_M3_08", 2008, 1), ("NIS_GTR_10", 2010, 1)],
            with_selectable=False,
        )
        _write_gamedb(
            cache / "fm4" / "dlc-accc312cc420" / "gamedb.slt",
            [("BMW_M3_08", 2008, 1), ("NIS_GTR_10", 2010, 1), ("AH_3000_65", 1965, 1)],
            with_selectable=False,
        )

        # Non-car directories that must be ignored.
        for non_car in ("fh1/strings", "fh1/dash_media", "fh1/trim_media", "fm4/strings", "fm4/trim_media"):
            (cache / non_car).mkdir(parents=True, exist_ok=True)
            (cache / non_car / "dummy.txt").write_text("x", encoding="utf-8")

        # Incomplete folder (source.json without a carbin on disk) must be skipped.
        _seed_car(cache, "FH1", "GHOST_Car_00", iso="missing.iso", write_carbin=False)

        _seed_car(
            cache,
            "FH1",
            "AST_One77_10",
            where="FH1",
            iso=r"C:\nonexistent\Forza.Horizon.XBOX360.iso",
            extra_files={"Physics/MAXData.xml": b"<MAXData/>", "nodamage.xds": b"xds"},
        )
        _seed_car(
            cache,
            "FH1",
            "DOD_Durango_99",
            where="FH1",
            iso=r"C:\nonexistent\Forza.Horizon.XBOX360.iso",
        )
        # FM4 disc 2 pack car: has both iso and package -> NOT dlc.
        _seed_car(
            cache,
            "FM4",
            "BMW_M3_08",
            where="FM4 disc 2 / 2006-2010 Car Pack",
            iso=r"C:\nonexistent\fm4_d2.iso",
            package="content/0000000000000000/4d530910/00000002/4d53091000000003",
            path="Media/DLCZips/0003_pri_65.zip::media/cars/BMW_M3_08/",
        )
        # FM4 DLC car: empty iso + package -> dlc=True.
        _seed_car(
            cache,
            "FM4",
            "AH_3000_65",
            where="FM4 DLC / May TopGear Car Pack",
            iso="",
            package=r"C:\nonexistent\DLC\DBA95078",
            path="Media/DLCZips/32_pri_65.zip::media/cars/AH_3000_65/",
        )
        # Folder without source.json, carbin only.
        _seed_car(cache, "FM4", "NIS_GTR_10", write_stamp=False)

        with mock.patch.object(forza_roster, "XIso", side_effect=AssertionError("ISO should not be opened")):
            cars = forza_roster.scan_cache(cache, db_dir=db_dir)

        assert set(cars) == {"ast_one77_10", "dod_durango_99", "bmw_m3_08", "ah_3000_65", "nis_gtr_10"}
        assert cars["ast_one77_10"].year == 2010
        assert cars["ast_one77_10"].sources[0].playable is True
        assert cars["ast_one77_10"].sources[0].dlc is False
        assert "physics/maxdata.xml" in forza_roster.source_files(cars["ast_one77_10"].sources[0])

        assert cars["dod_durango_99"].year == 1999
        assert cars["dod_durango_99"].sources[0].playable is False

        assert cars["bmw_m3_08"].year == 2008
        assert cars["bmw_m3_08"].sources[0].dlc is False
        assert cars["bmw_m3_08"].sources[0].package.startswith("content/")

        assert cars["ah_3000_65"].year == 1965
        assert cars["ah_3000_65"].sources[0].dlc is True
        assert cars["ah_3000_65"].sources[0].playable is True

        assert cars["nis_gtr_10"].year == 2010
        assert cars["nis_gtr_10"].sources[0].where == "FM4 (cache)"
        assert cars["nis_gtr_10"].sources[0].dlc is False


def test_scan_cache_gamedb_db_dir_layouts():
    """cached_gamedb and scan_cache find out/db/{fh1,fm4}_gamedb.slt and out/db/{fh1,fm4}/gamedb.slt."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        db_dir = root / "db"
        _seed_car(cache, "FH1", "VW_SciroccoGT_09", iso="missing_fh1.iso")
        _seed_car(cache, "FM4", "AUD_R8_08", iso="missing_fm4.iso")

        fh1_db = _write_gamedb(db_dir / "fh1_gamedb.slt", [("VW_SciroccoGT_09", 2009, 1, 1)], with_selectable=True)
        fm4_db = _write_gamedb(db_dir / "fm4" / "gamedb.slt", [("AUD_R8_08", 2008, 1)], with_selectable=False)

        assert forza_roster.cached_gamedb("FH1", cache, db_dir=db_dir) == fh1_db
        assert forza_roster.cached_gamedb("FM4", cache, db_dir=db_dir) == fm4_db

        cars = forza_roster.scan_cache(cache, db_dir=db_dir)
        assert cars["vw_sciroccogt_09"].year == 2009
        assert cars["aud_r8_08"].year == 2008


def test_scan_cache_prefers_playable_fm4_over_fh1_traffic_stub_and_dlc_overlap():
    """Cache-only pick_source prefers playable FM4 over FH1 AI-traffic stub, keeps FH1 for
    playable overlaps, respects @fh1/@fm4, and resolves FH1 vs FM4 DLC without opening ISOs."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        db_dir = root / "db"

        _write_gamedb(
            cache / "fh1" / "gamedb.slt",
            [
                ("CHR_PTCruiser_04", 2004, 1, 0),
                ("CHE_ImpalaSS_64", 1964, 1, 1),
                ("DOD_Durango_99", 1999, 1, 0),
                ("POR_959_87", 1987, 1, 1),
            ],
            with_selectable=True,
        )
        _write_gamedb(
            cache / "fm4" / "gamedb.slt",
            [("CHR_PTCruiser_04", 2004, 1), ("CHE_ImpalaSS_64", 1964, 1)],
            with_selectable=False,
        )
        _write_gamedb(
            cache / "fm4" / "dlc-111111111111" / "gamedb.slt",
            [("CHR_PTCruiser_04", 2004, 1), ("CHE_ImpalaSS_64", 1964, 1), ("POR_959_87", 1987, 1)],
            with_selectable=False,
        )

        _seed_car(cache, "FH1", "CHR_PTCruiser_04", iso="fh1.iso")
        _seed_car(cache, "FM4", "CHR_PTCruiser_04", iso="fm4.iso")
        _seed_car(cache, "FH1", "CHE_ImpalaSS_64", iso="fh1.iso")
        _seed_car(cache, "FM4", "CHE_ImpalaSS_64", iso="fm4.iso")
        _seed_car(cache, "FH1", "DOD_Durango_99", iso="fh1.iso")
        _seed_car(cache, "FH1", "POR_959_87", iso="fh1.iso", extra_files={"nodamage.xds": b"x"})
        _seed_car(
            cache,
            "FM4",
            "POR_959_87",
            where="FM4 DLC / Porsche Expansion Pack",
            iso="",
            package="missing_pack",
            path="Media/DLCZips/34_pri_65.zip::media/cars/POR_959_87/",
            extra_files={"nodamage.xds": b"x"},
        )

        cars = forza_roster.scan_cache(cache, db_dir=db_dir)
        with (
            mock.patch.object(forza_roster, "XIso", side_effect=AssertionError("ISO should not be opened")),
            mock.patch.object(forza_roster, "open_package", side_effect=AssertionError("pack should not be opened")),
        ):
            _, pt = port_car.pick_source(cars, port_car.CarRequest("CHR_PTCruiser_04", None))
            assert pt.game == "FM4" and pt.playable is True

            _, pt_fh1 = port_car.pick_source(cars, port_car.CarRequest("CHR_PTCruiser_04", "FH1"))
            assert pt_fh1.game == "FH1" and pt_fh1.playable is False

            _, impala = port_car.pick_source(cars, port_car.CarRequest("CHE_ImpalaSS_64", None))
            assert impala.game == "FH1" and impala.playable is True

            _, durango = port_car.pick_source(cars, port_car.CarRequest("DOD_Durango_99", None))
            assert durango.game == "FH1" and durango.playable is False

            # Playable FH1 disc vs playable FM4 DLC with identical inputs -> FH1 wins via choose_source.
            _, por = port_car.pick_source(cars, port_car.CarRequest("POR_959_87", None))
            assert por.game == "FH1" and not por.dlc


def test_extract_car_and_sidecars_cache_only_and_missing_carbin_error():
    """Cache-only extraction uses already-cached files without touching ISOs, and raises an
    actionable SystemExit naming the missing carbin when a car isn't cached."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        # Even if a fake file exists at source.iso, cache_only=True must not touch it.
        fake_iso = root / "forza.iso"
        fake_iso.write_bytes(b"not an iso")

        folder = _seed_car(
            cache,
            "FH1",
            "VW_SciroccoGT_09",
            iso=str(fake_iso),
            write_stamp=False,
            extra_files={
                "wheel.carbin": b"w",
                "wheel.xds": b"wx",
                "rotorLF_LOD0.carbin": b"rf",
                "ColorShaderSettings1.xml": b"<c/>",
                "digitalgauge/Dash_VW_SciroccoGT_09.bsg": b"bsg",
            },
        )
        src_live_path = forza_roster.Source("FH1", "FH1", "media/cars/VW_SciroccoGT_09.zip", 0, 1, "car", str(fake_iso))
        src_missing_iso = forza_roster.Source(
            "FH1", "FH1", "media/cars/VW_SciroccoGT_09.zip", 0, 1, "car", str(root / "gone.iso")
        )

        with (
            mock.patch.object(port_car, "XIso", side_effect=AssertionError("XIso must not be called")),
            mock.patch.object(port_car, "open_package", side_effect=AssertionError("open_package must not be called")),
        ):
            # Explicit cache_only=True ignores the existing fake_iso completely.
            assert port_car.extract_car(src_live_path, "VW_SciroccoGT_09", cache, cache_only=True) == folder
            assert port_car.extract_wheel(src_live_path, "VW_SciroccoGT_09", cache, cache_only=True) == [
                "wheel.carbin",
                "wheel.xds",
            ]
            assert port_car.extract_brakes(src_live_path, "VW_SciroccoGT_09", cache, cache_only=True) == [
                "rotorLF_LOD0.carbin"
            ]
            assert port_car.extract_colour_settings(src_live_path, "VW_SciroccoGT_09", cache, cache_only=True) == [
                "ColorShaderSettings1.xml"
            ]
            assert port_car.extract_dash(src_live_path, "VW_SciroccoGT_09", cache, cache_only=True) == [
                "Dash_VW_SciroccoGT_09.bsg"
            ]

            # Missing ISO with cache_only=False falls back gracefully to cached files too.
            assert port_car.extract_car(src_missing_iso, "VW_SciroccoGT_09", cache) == folder
            assert port_car.extract_wheel(src_missing_iso, "VW_SciroccoGT_09", cache) == ["wheel.carbin", "wheel.xds"]
            assert port_car.extract_brakes(src_missing_iso, "VW_SciroccoGT_09", cache) == ["rotorLF_LOD0.carbin"]
            assert port_car.extract_colour_settings(src_missing_iso, "VW_SciroccoGT_09", cache) == [
                "ColorShaderSettings1.xml"
            ]
            assert port_car.extract_dash(src_missing_iso, "VW_SciroccoGT_09", cache) == ["Dash_VW_SciroccoGT_09.bsg"]

        # Uncached car raises a clear actionable error naming the missing carbin.
        missing_src = forza_roster.Source(
            "FH1", "FH1", "media/cars/MISSING_Car_99.zip", 0, 1, "car", str(root / "no.iso")
        )
        exc_co = _assert_system_exit(
            lambda: port_car.extract_car(missing_src, "MISSING_Car_99", cache, cache_only=True)
        )
        assert "MISSING_Car_99.carbin" in str(exc_co)
        assert "--iso" in str(exc_co)

        exc_missing = _assert_system_exit(lambda: port_car.extract_car(missing_src, "MISSING_Car_99", cache))
        assert "MISSING_Car_99.carbin" in str(exc_missing)
        assert "--iso" in str(exc_missing)


def test_extract_gamedb_db_dir_fallback_preserves_iso_behavior():
    """extract_gamedb falls back to db_dir when isos is empty, while keeping ISO-mode misses None."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        db_dir = root / "db"
        fh1_db = _write_gamedb(db_dir / "fh1_gamedb.slt", [("A_1", 2001, 1, 1)], with_selectable=True)
        fm4_db = _write_gamedb(db_dir / "fm4" / "gamedb.slt", [("B_2", 2002, 1)], with_selectable=False)

        assert port_car.extract_gamedb([], "FH1", cache, db_dir=db_dir) == fh1_db
        assert port_car.extract_gamedb([], "FM4", cache, db_dir=db_dir) == fm4_db

        # Normal ISO mode with only an FM4 disc must NOT return an FH1 gamedb from out/db.
        fm4_iso = _disc(root / "fm4.iso", FM4, 1, 2, files={"Media/db/gamedb.slt": fm4_db.read_bytes()})
        assert port_car.extract_gamedb([fm4_iso], "FH1", root / "iso_cache") is None
        extracted = port_car.extract_gamedb([fm4_iso], "FM4", root / "iso_cache")
        assert extracted == root / "iso_cache" / "fm4" / "gamedb.slt"
        assert extracted.read_bytes() == fm4_db.read_bytes()


def test_car_entry_dlc_make_from_pack_info_and_windows_basename():
    """car_entry resolves DLC makes from cached pack-info.json without reading packs when isos=[],
    and extracts file basenames cleanly even from Windows paths on POSIX."""
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "cache"
        (cache / "fm4").mkdir(parents=True)
        (cache / "fm4" / "pack-info.json").write_text(
            json.dumps(
                {
                    "format": 1,
                    "entries": {"k1": {"ah_3000_65": {"display": "3000 MKIII", "make": "Austin-Healey", "year": 1965}}},
                }
            ),
            encoding="utf-8",
        )
        dlc_src = forza_roster.Source(
            "FM4",
            "FM4 DLC / May TopGear Car Pack",
            "Media/DLCZips/32_pri_65.zip::media/cars/AH_3000_65/",
            0,
            1,
            "car",
            iso="",
            package=r"C:\nonexistent\assets\DLC\DBA95078",
        )
        with (
            mock.patch.dict(os.environ, {fm4_dlc.ENV: "0"}, clear=False),
            mock.patch.object(fm4_dlc, "source_make", side_effect=AssertionError("must not read DLC pack")),
        ):
            entry = port_car.car_entry("AH_3000_65", 1965, "FM4", dlc_src, cache, 304, 266, "Desanne", {}, isos=[])
        assert entry["name"] == "Austin-Healey 3000 (1965)"
        assert entry["source"]["package"] == "DBA95078"

        disc_src = forza_roster.Source(
            "FH1", "FH1", "media/cars/AST_One77_10.zip", 0, 1, "car", iso=r"C:\nonexistent\assets\Forza.Horizon.iso"
        )
        disc_entry = port_car.car_entry("AST_One77_10", 2010, "FH1", disc_src, cache, 305, 266, "Desanne", {}, isos=[])
        assert disc_entry["source"]["iso"] == "Forza.Horizon.iso"


def test_prepare_car_cache_only_resolves_dlc_gamedb_and_never_opens_iso():
    """prepare_car in cache-only mode uses cached_gamedb (including FM4 DLC merged gamedb),
    passes cache_only=True, and never invokes fm4_dlc.for_source or open_car_zip."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        dlc_db = _write_gamedb(
            cache / "fm4" / "dlc-abc123" / "gamedb.slt", [("AH_3000_65", 1965, 1)], with_selectable=False
        )
        folder = _seed_car(
            cache,
            "FM4",
            "AH_3000_65",
            where="FM4 DLC / May TopGear Car Pack",
            iso="",
            package=str(root / "missing_pack"),
            path="Media/DLCZips/32_pri_65.zip::media/cars/AH_3000_65/",
        )
        src = forza_roster.Source(
            "FM4",
            "FM4 DLC / May TopGear Car Pack",
            "Media/DLCZips/32_pri_65.zip::media/cars/AH_3000_65/",
            0,
            1,
            "car",
            iso="",
            package=str(root / "missing_pack"),
        )
        args = SimpleNamespace(cache=cache, damage=None, no_cockpit=True, cache_only=True)
        fake_car = SimpleNamespace(body=[SimpleNamespace(subsections=[SimpleNamespace(material="badge2")])])
        with (
            mock.patch.object(fm4_dlc, "for_source", side_effect=AssertionError("must not call fm4_dlc.for_source")),
            mock.patch.object(port_car, "open_car_zip", side_effect=AssertionError("must not open car zip")),
            mock.patch.object(port_car, "XIso", side_effect=AssertionError("must not open XIso")),
            mock.patch.object(port_car.forza2dsf, "load_car", return_value=fake_car),
            mock.patch.object(port_car.forza2dsf, "car_dims", return_value=SimpleNamespace()),
            mock.patch.object(port_car, "_pick_hosts", return_value=(266, None, {}, None)),
        ):
            prep = port_car.prepare_car(args, src, "AH_3000_65", [], log=lambda _: None)

        assert prep.folder == folder
        assert prep.gamedb == dlc_db


def test_port_batch_common_cache_only_fallback_explicit_and_iso_mode():
    """port_batch.common falls back to scan_cache when no ISOs exist, respects --cache-only
    even when ISOs exist, still errors when neither ISOs nor cache exist, and keeps normal
    ISO mode unchanged."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dsf = root / "Game" / "Install" / "dngvehicles.sp"
        dsf.parent.mkdir(parents=True)
        dsf.write_bytes(b"vanilla")
        empty_cache = root / "empty_cache"
        cache = root / "cache"
        fh1_db = _write_gamedb(cache / "fh1" / "gamedb.slt", [("AST_One77_10", 2010, 1, 1)], with_selectable=True)
        fm4_disc_db = _write_gamedb(cache / "fm4" / "gamedb.slt", [("BMW_M3_08", 2008, 1)], with_selectable=False)
        fm4_dlc_db = _write_gamedb(
            cache / "fm4" / "dlc-abcdef" / "gamedb.slt",
            [("BMW_M3_08", 2008, 1), ("AH_3000_65", 1965, 1)],
            with_selectable=False,
        )
        _seed_car(cache, "FH1", "AST_One77_10", iso="missing_fh1.iso")
        _seed_car(cache, "FM4", "BMW_M3_08", iso="missing_fm4.iso")
        _seed_car(
            cache,
            "FM4",
            "AH_3000_65",
            where="FM4 DLC / May TopGear Car Pack",
            iso="",
            package="missing_pack",
            path="Media/DLCZips/32_pri_65.zip::media/cars/AH_3000_65/",
        )

        # 1. Neither ISOs nor cached cars -> preserves the exact existing SystemExit message.
        args_empty = SimpleNamespace(dsf=dsf, iso=None, cache=empty_cache, no_fm4_dlc=False, cache_only=False)
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(forza_roster, "default_images", return_value=[]),
            mock.patch.object(port_batch.selection, "lower_priority"),
        ):
            _assert_system_exit(
                lambda: port_batch.common(args_empty),
                match=r"no Forza disc images \(assets/\*\.iso or --iso\)",
            )

        # 2. No ISOs + populated cache -> automatic cache-only fallback with FH1 + FM4 + DLC.
        args_auto = SimpleNamespace(dsf=dsf, iso=None, cache=cache, no_fm4_dlc=False, cache_only=False)
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(forza_roster, "default_images", return_value=[]),
            mock.patch.object(forza_roster, "identify_all", side_effect=AssertionError("must not identify ISOs")),
            mock.patch.object(port_batch.selection, "lower_priority"),
            mock.patch("dsfforza.game.game_data.prepare") as mock_prepare,
        ):
            got_dsf, got_isos, got_cars, got_dbs = port_batch.common(args_auto)
        assert got_dsf == dsf
        assert got_isos == []
        assert args_auto.cache_only is True
        assert set(got_cars) == {"ast_one77_10", "bmw_m3_08", "ah_3000_65"}
        assert got_dbs == {"FH1": fh1_db, "FM4": fm4_dlc_db}
        mock_prepare.assert_called_once()
        assert mock_prepare.call_args.args[1] == []

        # 3. Explicit --cache-only ignores real ISOs, disables fm4_dlc, and gui_isos returns [].
        fake_iso = _disc(root / "fh1.iso", FH1, files={"media/cars/X.zip": _zip({"X.carbin": b"x"})})
        args_explicit = SimpleNamespace(dsf=dsf, iso=[fake_iso], cache=cache, no_fm4_dlc=True, cache_only=True)
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(forza_roster, "default_images", return_value=[fake_iso]),
            mock.patch.object(forza_roster, "identify_all", side_effect=AssertionError("must not identify ISOs")),
            mock.patch.object(port_batch.selection, "lower_priority"),
            mock.patch("dsfforza.game.game_data.prepare"),
        ):
            _, got_isos2, got_cars2, got_dbs2 = port_batch.common(args_explicit)
            assert port_batch.gui_isos(args_explicit) == []
            assert not fm4_dlc.enabled()
        assert got_isos2 == []
        # --no-fm4-dlc filters out cached DLC cars and uses FM4 disc gamedb.
        assert set(got_cars2) == {"ast_one77_10", "bmw_m3_08"}
        assert got_dbs2 == {"FH1": fh1_db, "FM4": fm4_disc_db}

        # 4. Normal ISO mode (ISOs present, --cache-only False) keeps the existing ISO path untouched.
        args_iso = SimpleNamespace(dsf=dsf, iso=[fake_iso], cache=cache, no_fm4_dlc=True, cache_only=False)
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(port_batch.selection, "lower_priority"),
            mock.patch("dsfforza.game.game_data.prepare"),
            mock.patch.object(port_batch.selection, "string_tables") as mock_strings,
            mock.patch.object(forza_roster, "scan_cache", side_effect=AssertionError("must not scan_cache")),
        ):
            _, got_isos3, got_cars3, _ = port_batch.common(args_iso)
        assert got_isos3 == [fake_iso.resolve()]
        assert set(got_cars3) == {"x"}
        mock_strings.assert_called_once_with([fake_iso.resolve()])


def test_cli_parsers_and_cmd_build_propagate_cache_only():
    """--cache-only is accepted by port_car, port_batch plan, and port_batch build, and
    cmd_build forwards --cache-only into worker port_options."""
    pc_args = port_car.build_parser().parse_args(["--dsf", "v.sp", "--out", "o.sp", "--car", "A", "--cache-only"])
    assert pc_args.cache_only is True

    pb_plan = port_batch.build_parser().parse_args(["plan", "--cache-only", "--car", "A"])
    assert pb_plan.cache_only is True

    pb_build = port_batch.build_parser().parse_args(
        ["build", "--out", "out/b", "--cache-only", "--host-free", "--car", "A"]
    )
    assert pb_build.cache_only is True and pb_build.host_free is True

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "b"
        seen_opts: list[list[str]] = []
        pick = port_batch.Pick("AST_One77_10", "FH1", 2010, "FH1", {"game": "FH1"}, spool_id=304)

        def fake_build_jobs(_picks, _dsf, _isos, _cache, port_options, _out):
            seen_opts.append(list(port_options))
            return []

        args = SimpleNamespace(
            out=out,
            port="--vehicle-buffer",
            host_free=True,
            host_free_hierarchy=True,
            cache_only=True,
            progress=None,
            cache=Path(tmp) / "cache",
            resume=False,
            jobs=1,
        )
        with mock.patch.multiple(
            port_batch.build,
            common=lambda *_a: (Path(tmp) / "v.sp", [], {}, {}),
            plan_build=lambda *_a: ([pick], [], 1100),
            warm_caches=lambda *_a: None,
            build_jobs=fake_build_jobs,
            open_reuse=lambda *_a: (None, None),
            print_version=lambda: None,
            convert_cars=lambda *_a, **_kw: {"AST_One77_10": {"media": "AST_One77_10", "ok": True}},
            open_pack_reuse=lambda *_a: None,
            finish=lambda *_a: None,
        ):
            port_batch.cmd_build(args)
        assert seen_opts == [["--vehicle-buffer", "--host-free-hierarchy", "--host-free", "--cache-only"]]


def test_port_car_load_roster_for_main_modes():
    """port_car._load_roster_for_main handles explicit --cache-only, automatic cache fallback,
    empty-cache error, and normal ISO mode."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "cache"
        empty = root / "empty"
        _seed_car(cache, "FH1", "VW_SciroccoGT_09", iso="missing.iso")

        # Explicit --cache-only with populated cache.
        args_co = SimpleNamespace(cache=cache, iso=None, cache_only=True)
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(port_car, "roster", side_effect=AssertionError("must not call roster")),
        ):
            os.environ.pop(fm4_dlc.ENV, None)
            isos, cars = port_car._load_roster_for_main(args_co)
            assert not fm4_dlc.enabled()
        assert isos == [] and "vw_sciroccogt_09" in cars

        # Explicit --cache-only with empty cache raises SystemExit.
        with mock.patch.dict(os.environ, {}, clear=False):
            _assert_system_exit(
                lambda: port_car._load_roster_for_main(SimpleNamespace(cache=empty, iso=None, cache_only=True)),
                match="no cached cars",
            )

        # Auto-fallback when default_images() is empty and cache has cars.
        args_auto = SimpleNamespace(cache=cache, iso=None, cache_only=False)
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(port_car, "default_images", return_value=[]),
            mock.patch.object(port_car, "roster", side_effect=AssertionError("must not call roster")),
        ):
            os.environ.pop(fm4_dlc.ENV, None)
            isos2, cars2 = port_car._load_roster_for_main(args_auto)
            assert not fm4_dlc.enabled()
        assert isos2 == [] and "vw_sciroccogt_09" in cars2 and args_auto.cache_only is True

        # Normal ISO mode calls roster(isos) directly.
        fake_iso = root / "fh1.iso"
        args_iso = SimpleNamespace(cache=cache, iso=[fake_iso], cache_only=False)
        with mock.patch.object(port_car, "roster", return_value=({"ok": object()}, [])) as mock_roster:
            isos3, cars3 = port_car._load_roster_for_main(args_iso)
        assert isos3 == [fake_iso] and "ok" in cars3
        mock_roster.assert_called_once_with([fake_iso])


def test_open_pack_reuse_isolates_carstore_in_cache_only_mode():
    """Cache-only builds keep local pack reuse (--resume/--reuse) but pass store=None to
    PackReuse so text-badge logos/pictures cannot poison the shared carstore for ISO builds."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dsf = root / "dngvehicles.sp"
        dsf.write_bytes(b"vanilla")
        out_dir = root / "build"
        prior = root / "prior"
        out_dir.mkdir()
        prior.mkdir()
        fake_store = object()
        fake_reuse = SimpleNamespace(sources=[prior])

        args_co = SimpleNamespace(
            no_pack_reuse=False,
            cache_only=True,
            id_policy="asi",
            gui=True,
            wide_glyphs=False,
            no_archive=False,
            iso=None,
        )
        pack_co = port_batch.open_pack_reuse(args_co, dsf, out_dir, 1100, fake_reuse, fake_store)
        assert pack_co is not None
        assert pack_co.store is None
        assert pack_co.settings["discs"] == []

        args_iso = SimpleNamespace(
            no_pack_reuse=False,
            cache_only=False,
            id_policy="asi",
            gui=True,
            wide_glyphs=False,
            no_archive=False,
            iso=[],
        )
        pack_iso = port_batch.open_pack_reuse(args_iso, dsf, out_dir, 1100, fake_reuse, fake_store)
        assert pack_iso is not None
        assert pack_iso.store is fake_store
