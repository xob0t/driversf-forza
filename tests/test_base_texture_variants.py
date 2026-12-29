"""Factory base texture extraction and cache-only selection (#1209)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest import mock

from tests.test_discs import FH1, _disc, _zip

from dsfforza.build import forza_roster, port_car
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import paint


def _fixture(root: Path):
    db = root / "game.slt"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE Data_Car(Id, MediaName);
        INSERT INTO Data_Car VALUES(5, 'CAR'), (6, 'other');
        CREATE TABLE Combo_Colors(Ordinal, Sequence, BaseTexture);
        INSERT INTO Combo_Colors VALUES
            (6, 1, 'nodamage_other.tga'), (5, 10, 'nodamage_silvertrim.tga'),
            (5, 2, 'nodamage.tga'), (5, 3, 'NODAMAGEgrey.tga'), (5, 1, ' nodamageGrey.TGA ');
    """)
    con.close()
    path = "media/cars/car.zip"
    files = {
        "car.carbin": b"main",
        "NoDamage.xds": b"plain",
        "nodamage_LOD0.xds": b"plain cockpit",
        "nodamageGrey.xds": b"grey",
        "NODAMAGEgrey_LOD0.XDS": b"grey cockpit",
        "nodamage_silvertrim.xds": b"silver",
        "nodamage_other.xds": b"other",
    }
    iso = _disc(root / "game.iso", FH1, files={path: _zip(files)})
    return forza_roster.Source("FH1", "FH1", path, 0, len(files), "car", iso=str(iso)), db


def _pair(folder: Path):
    return tuple(fm.texture_path(folder, fm.NODAMAGE, lod0=high).read_bytes() for high in (False, True))


def _snapshot(folder: Path):
    return {p.relative_to(folder): (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.rglob("*") if p.is_file()}


def _convert(source, root: Path, db: Path | None, *, cache_only=True):
    """Exercise the production binding, stopping where geometry and paint consume it."""
    folder = port_car.extract_car(source, "car", root, gamedb=db, cache_only=cache_only)
    prep = port_car.PreparedCar("car", source, folder, None, None, db, 1, None, {})
    args = SimpleNamespace(cache_only=cache_only, sound_host=None)

    def read_pair(*_args, **_kwargs):
        return (_pair(folder), paint._bound_atlas(folder)), {}

    with (
        mock.patch.object(port_car, "forza_sound_plan", return_value=(None, {})),
        mock.patch.object(port_car, "build_car", side_effect=read_pair),
    ):
        result, _ = port_car.convert_car(None, [], prep, 1, args, None, None, {1: "host"}, [], lambda _: None)
    return result


def test_extract_all_factory_sheets_and_refresh_nondefault_changes():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source, db = _fixture(root)
        folder = port_car.extract_car(source, "car", root, gamedb=db)
        assert _pair(folder) == (b"grey", b"grey cockpit")
        assert paint._bound_atlas(folder) == "nodamagegrey.tga"
        variants = folder / "base_textures"
        assert {p.name: p.read_bytes() for p in variants.iterdir()} == {
            "nodamage.xds": b"plain",
            "nodamage_lod0.xds": b"plain cockpit",
            "nodamagegrey.xds": b"grey",
            "nodamagegrey_lod0.xds": b"grey cockpit",
            "nodamage_silvertrim.xds": b"silver",
        }
        with mock.patch.object(port_car, "open_car_zip", side_effect=AssertionError):
            port_car.extract_car(source, "car", root, gamedb=db)
            (folder / "NoDamage.xds").unlink()
            assert _convert(source, root, db) == ((b"grey", b"grey cockpit"), "nodamagegrey.tga")
            assert not (folder / "NoDamage.xds").exists()

        con = sqlite3.connect(db)
        con.execute("INSERT INTO Combo_Colors VALUES(5, 11, 'nodamage_other.tga')")
        con.commit()
        con.close()
        port_car.extract_car(source, "car", root, gamedb=db)
        assert (variants / "nodamage_other.xds").read_bytes() == b"other"
        assert _pair(folder) == (b"grey", b"grey cockpit")
        (variants / "nodamagegrey.xds").unlink()
        port_car.extract_car(source, "car", root, gamedb=db)
        assert (variants / "nodamagegrey.xds").read_bytes() == b"grey"


def test_cached_factory_sheets_restore_plain_lod0_without_disc():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source, db = _fixture(root)
        folder = port_car.extract_car(source, "car", root, gamedb=db)
        before = _snapshot(folder)
        con = sqlite3.connect(db)
        with mock.patch.object(port_car, "open_car_zip", side_effect=AssertionError):
            for base, expected in [
                ("nodamage_silvertrim.tga", (b"silver", b"plain cockpit")),
                ("nodamage.tga", (b"plain", b"plain cockpit")),
                ("nodamagegrey.tga", (b"grey", b"grey cockpit")),
            ]:
                con.execute("UPDATE Combo_Colors SET BaseTexture=? WHERE Ordinal=5 AND Sequence=1", (base,))
                con.commit()
                assert _convert(source, root, db) == (expected, base)
                assert _pair(folder) == (b"grey", b"grey cockpit")
                assert paint._bound_atlas(folder) == "nodamagegrey.tga"
        con.close()
        assert _snapshot(folder) == before


def test_legacy_cache_only_prefers_named_sheets_when_available():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source, db = _fixture(root)
        folder = port_car.extract_car(source, "car", root)
        with (
            mock.patch.object(port_car, "open_car_zip", side_effect=AssertionError),
            mock.patch.object(port_car._fs, "write_atomic", side_effect=PermissionError),
        ):
            assert _convert(source, root, db) == ((b"plain", b"plain cockpit"), "nodamage.tga")
            (folder / "NoDamageGrey.XDS").write_bytes(b"grey")
            assert _convert(source, root, db) == ((b"grey", b"plain cockpit"), "nodamagegrey.tga")
            (folder / "nodamagegrey_LOD0.xds").write_bytes(b"grey cockpit")
            before = _snapshot(folder)
            assert _convert(source, root, db) == ((b"grey", b"grey cockpit"), "nodamagegrey.tga")
            assert _snapshot(folder) == before
            assert _pair(folder) == (b"plain", b"plain cockpit")
            assert not (folder / "base_textures").exists()


def test_partial_override_keeps_prior_lod0_provenance():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source, db = _fixture(root)
        folder = port_car.extract_car(source, "car", root)
        stamp = folder / "source.json"
        old = json.loads(stamp.read_bytes())
        old["variants"] = {"nodamage_lod0.xds": "NoDamage_Other_LOD0.XDS"}
        stamp.write_text(json.dumps(old))
        (folder / "nodamage_LOD0.xds").write_bytes(b"other cockpit")
        (folder / "NoDamageGrey.XDS").write_bytes(b"grey")
        (folder / "NoDamageGrey_LOD0.XDS.tmp").write_bytes(b"incomplete")
        before = _snapshot(folder)
        assert _convert(source, root, db) == ((b"grey", b"other cockpit"), "nodamagegrey.tga")
        assert _snapshot(folder) == before
        assert "nodamagegrey_lod0.xds.tmp" not in port_car._cached_sheets(folder)
        (folder / "NoDamageGrey_LOD0.XDS").write_bytes(b"grey cockpit")
        before = _snapshot(folder)
        assert _convert(source, root, db) == ((b"grey", b"grey cockpit"), "nodamagegrey.tga")
        assert _snapshot(folder) == before
        assert not (folder / "base_textures").exists()


def test_mixed_case_stamp_recognizes_existing_main_when_named_lod0_arrives():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source, db = _fixture(root)
        folder = port_car.extract_car(source, "car", root)
        (folder / "NoDamage.xds").write_bytes(b"grey")
        (folder / "source.json").write_text('{"variants":{"nodamage.xds":"NoDamageGrey.XDS"}}')
        (folder / "NoDamageGrey_LOD0.XDS").write_bytes(b"grey cockpit")
        before = _snapshot(folder)
        assert _convert(source, root, db) == ((b"grey", b"grey cockpit"), "nodamagegrey.tga")
        assert _snapshot(folder) == before


def test_concurrent_selections_do_not_share_paths_or_overwrite_originals():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source, db = _fixture(root)
        folder = port_car.extract_car(source, "car", root, gamedb=db)
        stamp = folder / "source.json"
        old = json.loads(stamp.read_bytes())
        old["variants"] = {key: name.upper() for key, name in old["variants"].items()}
        stamp.write_text(json.dumps(old))
        originals = folder / "base_textures"
        (originals / "nodamagegrey.xds").unlink()
        (originals / "nodamagegrey_lod0.xds").unlink()
        (originals / "nodamagegrey.xds.tmp").write_bytes(b"incomplete")
        assert "nodamagegrey.xds.tmp" not in port_car._cached_sheets(originals)
        before = _snapshot(folder)
        ready = Barrier(2)

        def read_finish(stem):
            paths = port_car._cached_base_paths(folder, stem)
            with fm.base_textures(folder, paths):
                ready.wait(timeout=10)
                return _pair(folder), paint._bound_atlas(folder)

        with ThreadPoolExecutor(max_workers=2) as workers:
            assert list(workers.map(read_finish, ["nodamagegrey", "nodamage_silvertrim"])) == [
                ((b"grey", b"grey cockpit"), "nodamagegrey.tga"),
                ((b"silver", b"plain cockpit"), "nodamage_silvertrim.tga"),
            ]
        assert _snapshot(folder) == before
        assert _pair(folder) == (b"grey", b"grey cockpit")


def test_unstamped_named_cache_with_missing_image():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source, db = _fixture(root)
        Path(source.iso).unlink()
        folder = root / "fh1/car"
        folder.mkdir(parents=True)
        (folder / "car.carbin").write_bytes(b"car")
        (folder / "nodamagegrey.xds").write_bytes(b"grey")
        (folder / "nodamagegrey_LOD0.xds").write_bytes(b"grey cockpit")
        before = _snapshot(folder)
        assert _convert(source, root, db, cache_only=False) == ((b"grey", b"grey cockpit"), "nodamagegrey.tga")
        assert _snapshot(folder) == before


def test_cache_only_main_alone_and_no_database_preserve_existing_files():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source, db = _fixture(root)
        folder = root / "fh1/car"
        folder.mkdir(parents=True)
        (folder / "car.carbin").write_bytes(b"car")
        main = folder / "NoDamage.xds"
        main.write_bytes(b"plain")
        with mock.patch.object(port_car, "open_car_zip", side_effect=AssertionError):
            port_car.extract_car(source, "car", root, gamedb=db, cache_only=True)
            assert main.read_bytes() == b"plain"
            (folder / "nodamageGrey.xds").write_bytes(b"grey")
            port_car.extract_car(source, "car", root, cache_only=True)
            assert main.read_bytes() == b"plain"
            assert not (folder / "source.json").exists()
