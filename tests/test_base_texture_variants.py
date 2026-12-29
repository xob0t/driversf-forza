"""Factory base texture extraction and cache-only selection (#1209)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
from unittest import mock

from tests.test_discs import FH1, _disc, _zip

from dsfforza.build import forza_roster, port_car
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
    files = {p.name.lower(): p for p in folder.iterdir()}
    return files["nodamage.xds"].read_bytes(), files["nodamage_lod0.xds"].read_bytes()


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
            port_car.extract_car(source, "car", root, gamedb=db, cache_only=True)
            assert _pair(folder) == (b"grey", b"grey cockpit")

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
        con = sqlite3.connect(db)
        with mock.patch.object(port_car, "open_car_zip", side_effect=AssertionError):
            for base, expected in [
                ("nodamage_silvertrim.tga", (b"silver", b"plain cockpit")),
                ("nodamage.tga", (b"plain", b"plain cockpit")),
                ("nodamagegrey.tga", (b"grey", b"grey cockpit")),
            ]:
                con.execute("UPDATE Combo_Colors SET BaseTexture=? WHERE Ordinal=5 AND Sequence=1", (base,))
                con.commit()
                port_car.extract_car(source, "car", root, gamedb=db, cache_only=True)
                assert _pair(folder) == expected
                assert paint._bound_atlas(folder) == base
        con.close()


def test_legacy_cache_only_prefers_named_sheets_when_available():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source, db = _fixture(root)
        folder = port_car.extract_car(source, "car", root)
        stamp = folder / "source.json"
        original = stamp.read_bytes()
        with mock.patch.object(port_car, "open_car_zip", side_effect=AssertionError):
            port_car.extract_car(source, "car", root, gamedb=db, cache_only=True)
            assert _pair(folder) == (b"plain", b"plain cockpit")
            assert stamp.read_bytes() == original
            (folder / "NoDamageGrey.XDS").write_bytes(b"grey")
            port_car.extract_car(source, "car", root, gamedb=db, cache_only=True)
            assert _pair(folder) == (b"grey", b"plain cockpit")
            assert paint._bound_atlas(folder) == "nodamagegrey.tga"
            assert json.loads(stamp.read_text())["variants"] == {"nodamage.xds": "nodamagegrey.xds"}
            (folder / "nodamagegrey_LOD0.xds").write_bytes(b"grey cockpit")
            port_car.extract_car(source, "car", root, gamedb=db, cache_only=True)
            assert _pair(folder) == (b"grey", b"grey cockpit")
            assert (folder / "base_textures/nodamage.xds").read_bytes() == b"plain"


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
        port_car.extract_car(source, "car", root, gamedb=db)
        assert _pair(folder) == (b"grey", b"grey cockpit")
        assert paint._bound_atlas(folder) == "nodamagegrey.tga"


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
