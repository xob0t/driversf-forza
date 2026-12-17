"""dsff report (src/dsfforza/build/report.py): what it collects from a fake release folder,
game folder and logs, the redaction of the user's folder, log trimming, how the install
was made, and `dsff install --report`. Offline, no game files, well under a second.

uv run python -m tests report
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

from tests.test_car_manager import archive as fake_archive
from tests.test_car_manager import plugin as fake_plugin
from tests.test_dsfcar import car_sp, dds, manifest, png

from dsfforza import REPO
from dsfforza.build import car_gui, car_manager, dsfcar, install, report

PROFILE = r"C:\Users\Jane Doe"


def _touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def _exe(path: Path) -> None:
    data = bytearray(1024)
    data[0:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", data, 0x80 + 6, 1)  # NumberOfSections
    struct.pack_into("<I", data, 0x80 + 8, install.EXE_TIMESTAMP)
    struct.pack_into("<H", data, 0x80 + 20, 0xE0)  # SizeOfOptionalHeader (PE32)
    struct.pack_into("<I", data, 0x80 + 24 + 56, install.EXE_IMAGE_SIZE)
    section = 0x80 + 24 + 0xE0
    name, va, size = install.EXE_TEXT
    data[section : section + 8] = name.encode().ljust(8, b"\0")
    struct.pack_into("<II", data, section + 8, size, va)
    _touch(path, bytes(data))


# --- redaction, trimming ---------------------------------------------------------------------------


def test_redactor_replaces_the_profile_folder_in_every_spelling():
    r = report.Redactor(PROFILE, "Jane Doe")
    assert r(r"C:\Users\Jane Doe\Desktop\dsf") == r"%USERPROFILE%\Desktop\dsf"
    assert r("c:/users/jane doe/x.iso") == "%USERPROFILE%/x.iso"
    assert r(json.dumps({"p": PROFILE + r"\out"})) == '{"p": "%USERPROFILE%\\\\out"}'
    assert r(f"in {PROFILE}.") == "in %USERPROFILE%."
    assert r(rf"'{PROFILE}'") == "'%USERPROFILE%'"
    # another drive's Users folder: the name goes, the drive stays
    assert r(r"D:\Users\Jane Doe\Documents") == r"D:\Users\%USERNAME%\Documents"
    # not another user's folder that starts with the same name
    assert r(r"C:\Users\Jane Doe2\x") == r"C:\Users\Jane Doe2\x"
    assert r(r"C:\Users\Jane Doe.old\x") == r"C:\Users\Jane Doe.old\x"
    assert r(r"D:\Games\Driver San Francisco") == r"D:\Games\Driver San Francisco"


def test_trimmed_keeps_the_start_and_the_end_of_a_long_log():
    with tempfile.TemporaryDirectory() as tmp:
        short = _touch(Path(tmp) / "short.log", b"one\ntwo\n")
        assert report.trimmed(short) == "one\ntwo\n"
        long = _touch(Path(tmp) / "long.log", b"S" * 100 + b"m" * 10_000 + b"E" * 100)
        text = report.trimmed(long, limit=200, head=100)
        assert text.startswith("S" * 100) and text.endswith("E" * 100)
        assert "[... 10000 bytes left out by dsff report ...]" in text
        assert len(text) < 300


# --- version and install method --------------------------------------------------------------------


def test_version_of_a_release_a_checkout_and_a_source_zip():
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        assert report.version_info(repo)["kind"] == "source zip"
        assert "not a release" in report.version_text(report.version_info(repo))
        _touch(repo / "VERSION", b"v0.2.0 0123456789abcdef\n")
        v = report.version_info(repo)
        assert (v["kind"], v["version"], v["commit"]) == ("release", "v0.2.0", "0123456789abcdef")
        assert report.version_text(v).startswith("v0.2.0 (release zip")


def _log(repo: Path, name: str, lines: list[str]) -> Path:
    return _touch(repo / "out" / "logs" / name, "\n".join(lines).encode())


def test_install_method_from_the_logs_and_the_record():
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        path = _log(
            repo,
            "install-20261027-235500.log",
            [
                "[dsff install 23:55:00] dsff install ",
                "[dsff install 23:55:00] started by install.cmd",
                r"[dsff install 23:55:02] port_batch build --out x --iso C:\d\FH 1.iso --iso C:\d\b.ISO --jobs 2",
                "[dsff install 00:10:00] stage install",
                "[dsff install 00:11:00] stage install: done 3 cars into D:\\g",
            ],
        )
        run = report.log_run(path)
        assert run["launcher"] == "install.cmd" and run["outcome"] == "finished"
        assert run["installed_at"] == "2026-10-28T00:11:00"  # past midnight
        assert report.iso_args(run["port_batch"]) == [Path(r"C:\d\FH 1.iso"), Path(r"C:\d\b.ISO")]
        record = {"state": "installed", "installed": "2026-10-28T00:10:05", "build": str(repo / "out" / "build")}
        assert report.install_method(record, [run], repo) == "install.cmd (install-20261027-235500.log)"
        # tools/install.ps1 by hand: no log, its own build folder
        old = {"state": "installed", "installed": "2026-10-01T12:00:00", "build": str(repo / "out" / "install-build")}
        assert "old README" in report.install_method(old, [run], repo)
        assert report.install_method(None, [run], repo) == "not installed"
        assert report.install_method({"state": "uninstalled"}, [], repo) == "not installed (uninstalled)"
        failed = report.log_run(
            _log(
                repo,
                "install-20261029-100000.log",
                ["[dsff install 10:00:00] dsff install ", "[dsff install 10:00:01] FAILED in preflight: - no discs"],
            )
        )
        assert failed["outcome"] == "FAILED in preflight: - no discs" and failed["launcher"] is None


# --- the whole collection ---------------------------------------------------------------------------


def _fake_setup(root: Path) -> tuple[Path, Path, Path]:
    """A release folder with a build and logs, a game folder with a dsfforza install and
    other mods, and a Documents folder with a save. Returns (repo, game, documents)."""
    repo, game, docs = root / "release", root / "game", root / "docs"
    _touch(repo / "VERSION", b"v0.2.0 abc123\n")
    _touch(repo / "tools" / "game" / "lua" / "player" / "bootstrap.lua", b"-- ours\n")
    _touch(repo / "tools" / "game" / "lua" / "dsfcars" / "register.lua", b"-- register\n")
    build = repo / "out" / "build"
    _touch(build / "dngvehicles.sp", b"ARCHIVE")
    _touch(build / "dngvehicles.lua", b"-- ported\n")
    _touch(build / "gui" / "gui.sp", b"GUI")
    _touch(build / "gui" / "Fonts.fchunk", b"FONTS")
    _touch(build / "gui" / "hud.lua", b'[1] = { Picture1 = "dsfforza_bmw_m3e30_91" }\n')
    _touch(
        build / "batch-report.json",
        json.dumps(
            {
                "archive_bytes": 7,
                "jobs": 2,
                "ok": [{"spool_id": 1, "media": "BMW_M3E30_91", "game": "FH1", "host": 205, "lint": "ok"}],
                "failed": [{"media": "FER_F40_87", "cause": "convert", "error": "KeyError: 'x'"}],
                "failed_by_cause": {"convert": 1},
                "reuse": {"reused": [], "rebuilt": {}},
            }
        ).encode(),
    )
    _touch(build / "dngvehicles.json", json.dumps({"batch": {"id_policy": "asi"}, "cars": []}).encode())
    _touch(build / "work" / "FER_F40_87.log", f"Traceback in {PROFILE}\\src\nKeyError: 'x'\n".encode())
    for i in range(5):
        _log(repo, f"install-2026102{i}-100000.log", [f"[dsff install 10:00:00] dsff install --car {i}"])
    _touch(repo / "assets" / "notes.txt", b"hi")
    _touch(repo / "assets" / "fh1 image.iso", b"\0" * 4096)  # not an Xbox disc image

    _exe(game / "Driver.exe")
    installed = {
        "Install/dngvehicles.sp": b"ARCHIVE",
        "Install/gui.sp": b"GUI",
        "media/Fonts.fchunk": b"OTHER FONTS",  # not the build's
        "Common/UserLuaScripts/bootstrap.lua": b"-- ours\n",
        "Common/UserLuaScripts/dsfcars/hud.lua": b"changed after install",
    }
    entries = []
    for relative, data in installed.items():
        _touch(game / relative, data)
        entries.append(
            {
                "path": relative.replace("/", "\\"),
                "action": "replaced" if relative.startswith(("Install", "media")) else "created",
                "installed_sha256": _sha(b"[1] = {}\n" if relative.endswith("hud.lua") else data),
            }
        )
    entries.append({"path": "plugins\\dsfcars.asi", "action": "created", "installed_sha256": "00"})  # missing
    record = {
        "state": "installed",
        "installed": "2026-10-24T10:00:30",
        "build": str(build),
        "cars": ["BMW_M3E30_91"],
        "entries": entries,
    }
    _touch(game / "dsfcars-backup" / "install.json", json.dumps(record).encode())
    _touch(game / "dsfcars-backup" / "Install" / "dngvehicles.sp", b"VANILLA BACKUP")
    _touch(game / "plugins" / "dsfcars.log", b"dsfforza: patched 12 sites\n")
    _touch(game / "plugins" / "dsfcars.ini", b"[hands]\nenabled=1\n")
    _touch(game / "plugins" / "DriverNGHook.asi", b"hook")
    _touch(game / "plugins" / "other_mod.asi", b"other")
    _touch(game / "scripts" / "widescreen.asi", b"ws")
    _touch(game / "dinput8.dll", b"....InitializeASI....")
    _touch(game / "Driver.log", b"L" * 300_000 + f"\n[Lua] user file {PROFILE}\\x\n".encode())
    _touch(game / "Common" / "UserLuaScripts" / "othermod" / "init.lua", b"--")
    _touch(game / "Driver_20261023_145430.dmp", b"MDMP" + b"\0" * 60)
    save = docs / "Ubisoft" / "Driver San Francisco" / "reloaded" / "savegames"
    _touch(save / "autosave.dat", b"SECRET SAVE BYTES")
    _touch(docs / "Ubisoft" / "Driver San Francisco" / "graphics.ini", b"[Graphics]\nWidth=1920\n")
    return repo, game, docs


def test_other_mods_notes_a_chained_bootstrap():
    """install.ps1 -Force keeps another mod's bootstrap.lua as dsfcars/chained-bootstrap.lua; it
    counts as chained only while the active bootstrap is ours and loads it."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, game, _ = _fake_setup(Path(tmp))
        assert report.other_mods(game, None, repo)["bootstrap_lua"] == "dsfforza's"
        ours = b'-- ours\nlocal CHAINED = "dsfcars\\\\chained-bootstrap.lua"\n'
        _touch(repo / "tools" / "game" / "lua" / "player" / "bootstrap.lua", ours)
        _touch(game / "Common" / "UserLuaScripts" / "bootstrap.lua", ours)
        _touch(game / "Common" / "UserLuaScripts" / "dsfcars" / "chained-bootstrap.lua", b"-- Felony Rework")
        state = report.other_mods(game, None, repo)["bootstrap_lua"]
        assert state == "dsfforza's, chaining another mod's", state
        # A bootstrap of ours from before the rename names dsfforza\chained-bootstrap.lua: it doesn't
        # run the copy under dsfcars.
        entry = {"path": "Common\\UserLuaScripts\\bootstrap.lua", "action": "created"}
        record = {"state": "installed", "entries": [entry]}
        older = b'-- ours, older\nlocal CHAINED = "dsfforza\\\\chained-bootstrap.lua"\n'
        _touch(game / "Common" / "UserLuaScripts" / "bootstrap.lua", older)
        state = report.other_mods(game, record, repo)
        assert (
            state["bootstrap_lua"] == "dsfforza's (another version), stale dsfcars\\chained-bootstrap.lua (not run)"
        ), state
        # The shipped bootstrap names the path this check looks for.
        shipped = (REPO / "tools" / "game" / "lua" / "player" / "bootstrap.lua").read_bytes().lower()
        assert b"dsfcars\\\\chained-bootstrap.lua" in shipped
        _touch(game / "Common" / "UserLuaScripts" / "bootstrap.lua", ours)
        # Another installer put its bootstrap back over ours: the chained copy no longer runs.
        _touch(game / "Common" / "UserLuaScripts" / "bootstrap.lua", b'user_open("felonyrework.lua")')
        state = report.other_mods(game, None, repo)["bootstrap_lua"]
        assert state == "another mod's, stale dsfcars\\chained-bootstrap.lua (not run)", state


def test_collect_and_zip_a_fake_setup():
    with tempfile.TemporaryDirectory() as tmp:
        repo, game, docs = _fake_setup(Path(tmp))
        save = docs / "Ubisoft" / "Driver San Francisco" / "reloaded" / "savegames"
        with (
            mock.patch.object(install, "documents_dir", lambda: docs),
            mock.patch.object(install, "default_save_dir", lambda: save),
            mock.patch.object(report, "find_uv", lambda: None),
        ):
            data, files = report.collect(repo, game)
        assert data["errors"] == {}
        assert data["version"]["version"] == "v0.2.0"
        g = data["game"]
        assert g["driver_exe"]["is_1_04"] and g["found_by"] == "--game"
        assert g["dsfforza"]["packages"] is False
        assert g["packages"] is None
        assert g["plugin_log_lines"] == []
        rows = {r["path"]: r for r in g["dsfforza"]["files"]}
        assert rows["Install\\dngvehicles.sp"]["now"] == "as installed"
        assert rows["Install\\dngvehicles.sp"]["matches_build"] is True
        assert rows["media\\Fonts.fchunk"]["matches_build"] is False
        assert rows["Common\\UserLuaScripts\\dsfcars\\hud.lua"]["now"] == "CHANGED since install"
        assert rows["plugins\\dsfcars.asi"]["now"] == "missing"
        assert g["archive"].startswith("the dsfforza build")
        mods = g["mods"]
        assert mods["asi_loader"] == "dinput8.dll"
        assert mods["bootstrap_lua"] == "dsfforza's"
        assert [a["path"] for a in mods["other_asi"]] == ["plugins\\other_mod.asi", "scripts\\widescreen.asi"]
        assert mods["user_lua_scripts"] == ["bootstrap.lua", str(Path("othermod/init.lua"))]
        assert [d["name"] for d in g["crash_dumps"]] == ["Driver_20261023_145430.dmp"]
        b = data["build"]
        assert b["cars"] == 1 and b["failed"][0]["media"] == "FER_F40_87"
        assert b["options"] == {"id_policy": "asi"}
        assert b["car_table"][0][:2] == [1, "BMW_M3E30_91"]
        discs = data["discs"]
        assert [i["is"] for i in discs["images"]] == ["not a Forza disc (not an Xbox 360 disc image)"]
        assert {a["name"] for a in discs["assets_folder"]} == {"notes.txt", "fh1 image.iso"}
        assert [f["name"] for f in data["save"]["files"]] == ["autosave.dat"]
        # the newest three install logs, the game's logs, the failed car's log, settings
        assert sorted(n for n in files if n.startswith("logs/install-")) == [
            f"logs/install-2026102{i}-100000.log" for i in (2, 3, 4)
        ]
        for name in (
            "logs/dsfcars.log",
            "logs/Driver.log",
            "logs/cars/FER_F40_87.log",
            "logs/Driver_20261023_145430.txt",
            "files/plugins/dsfcars.ini",
            "files/dsfcars-backup/install.json",
            "files/graphics.ini",
        ):
            assert name in files, name
        assert len(files["logs/Driver.log"]) < report.LOG_LIMIT + 200
        assert files["logs/Driver.log"].rstrip().endswith("\\x")

        lines = report.summary_lines(data)
        text = "\n".join(lines)
        assert "v0.2.0 (release zip" in text
        assert "Driver.exe 1.04" in text
        assert "changed or missing: Common\\UserLuaScripts\\dsfcars\\hud.lua, plugins\\dsfcars.asi" in text
        assert "not the files of the build it came from: media\\Fonts.fchunk" in text
        assert "FER_F40_87: convert" in text
        assert "ASI loader dinput8.dll" in text

        target = report.write_zip(data, files, lines, Path(tmp) / "out" / "r.zip", report.Redactor(PROFILE, "Jane Doe"))
        with zipfile.ZipFile(target) as z:
            names = z.namelist()
            blob = b"".join(z.read(n) for n in names)
        assert not (Path(tmp) / "out" / "r.zip.part").exists()
        assert "summary.txt" in names and "report.json" in names
        assert not [n for n in names if n.lower().endswith((".iso", ".dat", ".sp", ".dmp", ".exe"))]
        assert b"SECRET SAVE BYTES" not in blob and b"VANILLA BACKUP" not in blob
        assert b"Jane Doe" not in blob and b"%USERPROFILE%" in blob


def test_collect_without_a_game_folder_or_a_build():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("DSF_GAME_DIR", None)
        with (
            mock.patch.object(report, "user_game_dir", lambda: None),
            mock.patch.object(report, "find_uv", lambda: None),
            mock.patch.object(install, "default_save_dir", lambda: Path(tmp) / "nosave"),
            mock.patch.object(install, "documents_dir", lambda: Path(tmp) / "nodocs"),
        ):
            data, files = report.collect(Path(tmp))
        assert data["errors"] == {}
        assert data["game"] == {"path": None, "found_by": "DSF_GAME_DIR is not set"}
        assert data["version"]["kind"] == "source zip"
        text = "\n".join(report.summary_lines(data))
        assert "Game:       not found (DSF_GAME_DIR is not set)" in text
        assert "Last build: none" in text
        assert files == {}


def test_a_failing_part_is_noted_not_fatal():
    with tempfile.TemporaryDirectory() as tmp:
        with (
            mock.patch.object(report, "system_info", side_effect=RuntimeError("boom")),
            mock.patch.object(report, "find_uv", lambda: None),
            mock.patch.object(install, "default_save_dir", lambda: Path(tmp) / "nosave"),
            mock.patch.object(install, "documents_dir", lambda: Path(tmp) / "nodocs"),
        ):
            data, _ = report.collect(Path(tmp), Path(tmp) / "nogame")
        assert data["errors"] == {"system": "RuntimeError: boom"}
        assert "Report errors: system: RuntimeError: boom" in report.summary_lines(data)


def test_dsff_install_report_runs_the_report():
    with mock.patch.object(report, "main", return_value=0) as run:
        assert install.main(["--report", "--game", r"D:\g"]) == 0
        run.assert_called_once_with(["--game", r"D:\g"])
    with mock.patch.object(report, "main", return_value=0) as run:
        assert install.main(["--report"]) == 0
        run.assert_called_once_with([])


# --- car packages ----------------------------------------------------------------------------------


def _make_package(tmp: Path, media: str, *, builder: str | None = None, version: int = 1) -> Path:
    tmp.mkdir(parents=True, exist_ok=True)
    sp = car_sp(tmp / f"{media}.sp", car=1, host=205)
    m = manifest(key=f"forza.fh1.{media}", version=version)
    m["car"].update(model_id=1, host=205)
    source = {"pipeline": "dsfforza", "game": "FH1", "media": media}
    if builder is not None:
        source["builder"] = builder
    m["source"] = source
    m["names"]["display"] = f"Display {media}"
    images = {dsfcar.PICTURE: dds(), dsfcar.BADGE: png(58, 56), dsfcar.PLATE: png(98, 34)}
    return dsfcar.write(tmp / f"{media}.dsfcar", m, sp, images)


def _collect_isolated(repo: Path, game: Path, tmp: Path) -> tuple[dict, dict]:
    with (
        mock.patch.object(install, "documents_dir", lambda: tmp / "nodocs"),
        mock.patch.object(install, "default_save_dir", lambda: tmp / "nosave"),
        mock.patch.object(report, "find_uv", lambda: None),
    ):
        return report.collect(repo, game)


def _setup_package_game(root: Path, *, with_install_json: bool) -> tuple[Path, Path]:
    """A fake game folder with installed car packages (enabled, disabled, removed), optional
    install.json, and a synthetic vehicle archive."""
    repo, game, pkgs_tmp = root / "repo", root / "game", root / "pkgs"
    repo.mkdir(parents=True, exist_ok=True)
    _touch(repo / "VERSION", b"v0.3.2 deadbeef\n")
    _touch(repo / "tools" / "game" / "lua" / "player" / "bootstrap.lua", b"-- ours\n")
    _touch(repo / "tools" / "game" / "lua" / "dsfcars" / "register.lua", b"-- register\n")

    _exe(game / "Driver.exe")
    fake_archive(game / "Install" / "dngvehicles.sp", [1, 2, 4, 62])
    fake_plugin(
        game,
        "archive.packages archive.ids lua.packages archive.gui_pictures locale.strings hud.fonts",
    )
    _touch(game / "plugins" / "dsfcars.ini", b"[archive]\npackages=1\n")
    _touch(game / "Common" / "UserLuaScripts" / "bootstrap.lua", b"-- ours\n")
    _touch(game / "Common" / "UserLuaScripts" / "dsfcars" / "register.lua", b"-- register\n")

    mgr = car_manager.Manager(game, log=lambda *_a: None)
    key_a = mgr.install(_make_package(pkgs_tmp, "CAR_A_10", builder="release v0.3.2"))
    key_b = mgr.install(_make_package(pkgs_tmp, "CAR_B_10", builder=None))
    key_c = mgr.install(_make_package(pkgs_tmp, "CAR_C_10", builder="release v0.3.2"))
    mgr.set_enabled(key_b, enabled=False)
    mgr.remove(key_c)
    assert key_a == "forza.fh1.CAR_A_10"

    if with_install_json:
        entries = []
        for rel in (
            "plugins\\dsfcars.asi",
            "Common\\UserLuaScripts\\bootstrap.lua",
            "Common\\UserLuaScripts\\dsfcars\\register.lua",
        ):
            target = game / Path(*rel.split("\\"))
            entries.append({"path": rel, "action": "created", "installed_sha256": _sha(target.read_bytes())})
        record = {
            "state": "installed",
            "installed": "2026-12-17T10:00:00",
            "build": str(repo / "out" / "build"),
            "cars": ["forza.fh1.CAR_A_10", "forza.fh1.CAR_B_10", "forza.fh1.CAR_C_10"],
            "entries": entries,
            "packages": True,
        }
        _touch(game / "dsfcars-backup" / "install.json", json.dumps(record).encode())
    return repo, game


def test_package_install_with_install_json_and_virtual_gui_lists():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo, game = _setup_package_game(root, with_install_json=True)
        _touch(
            game / car_gui.PICTURES_LIST,
            b"# comment\ndsfforza_car_a_10 dsfcars\\cars\\forza.fh1.CAR_A_10\\picture.dds\n",
        )
        _touch(
            game / car_gui.STRINGS_LIST,
            b"# comment\n700000 CAR A\n700001 MAKE A\n900256 \\u0100\n",
        )
        _touch(
            game / car_gui.GLYPHS_LIST,
            b"# comment\nglyph 256 badge dsfcars\\cars\\forza.fh1.CAR_A_10\\badge.png\n"
            b"emblem dsfcars\\cars\\forza.fh1.CAR_A_10\\emblem.dds\n",
        )
        _touch(
            game / "plugins" / "dsfcars.log",
            "\n".join(
                [
                    "18:44:03.001 dsfcars.asi v0.3.2, ini dsfcars.ini",
                    "18:44:03.010 packages: 3 dsfcars\\cars\\forza.fh1.CAR_A_10\\car.sp: VEHC 100/10/10 bytes, NONR 0x10/0x10/0x10",
                    f"18:44:03.011 packages: 1 car packages from {PROFILE}\\game\\dsfcars\\cars\\cars.txt",
                    "18:44:03.012 optics: SSIC entry 0 already holds all custom GPCH shaders",
                    "18:44:03.020 gui_virtual: 1 garage pictures from dsfcars\\cars\\pictures.txt",
                    "18:44:03.021 gui: 005A13C4 spool open hooked; 1 virtual garage pictures",
                    "18:44:03.022 gui: served virtual SPOI #0 (root 1100, 143360 bytes, reader 0123) dsfforza_car_a_10",
                    "18:44:03.030 locale: 3 runtime strings from dsfcars\\cars\\strings.txt",
                    "18:44:03.040 font_virtual: 1 glyphs + emblem from dsfcars\\cars\\glyphs.txt",
                    "18:44:03.041 fonts: 00496DC6/00497256 fchunk open hooked for virtual vehicles_font",
                ]
            ).encode(),
        )

        data, files = _collect_isolated(repo, game, root)
        assert data["errors"] == {}
        g = data["game"]
        assert g["dsfforza"]["packages"] is True
        pkgs = g["packages"]
        assert pkgs is not None
        assert pkgs["layout"] == "dsfcars"
        assert pkgs["manager_json"] is True
        assert pkgs["state_format"] == car_manager.STATE_FORMAT
        assert (pkgs["installed"], pkgs["enabled"], pkgs["disabled"], pkgs["removed"]) == (2, 1, 1, 1)
        assert pkgs["builders"] == {"release v0.3.2": 1, "unknown": 1}
        assert pkgs["verify"] == []
        assert pkgs["cars_txt"]["exists"] is True and pkgs["cars_txt"]["entries"] == 1
        assert pkgs["gui_lists"]["pictures"]["entries"] == 1
        assert pkgs["gui_lists"]["strings"]["entries"] == 3
        assert pkgs["gui_lists"]["glyphs"]["entries"] == 2
        assert pkgs["redirect_txt"]["exists"] is False and pkgs["redirect_txt"]["entries"] == 0
        assert "archive.gui_pictures" in pkgs["plugin_capabilities"]

        # Per-car VEHC and per-picture served SPOI spam are filtered; key summary lines are kept.
        log_lines = g["plugin_log_lines"]
        assert any(line.startswith("packages: 1 car packages from ") for line in log_lines)
        assert not any("VEHC 100/10/10" in line for line in log_lines)
        assert not any("served virtual SPOI" in line for line in log_lines)
        assert any(line.startswith("optics:") for line in log_lines)
        assert any(line.startswith("gui_virtual:") for line in log_lines)
        assert any(line.startswith("gui: 005A13C4") for line in log_lines)
        assert any(line.startswith("locale: 3 runtime strings") for line in log_lines)
        assert any(line.startswith("font_virtual:") for line in log_lines)
        assert any(line.startswith("fonts: 00496DC6") for line in log_lines)

        lines = report.summary_lines(data)
        text = "\n".join(lines)
        assert "(packages)" in text
        assert "Packages:   2 installed (1 enabled, 1 disabled, 1 removed)" in text
        assert "builders: release v0.3.2 (1), unknown (1)" in text
        assert "verify: ok" in text
        assert "cars.txt: 1; virtual GUI: pictures 1, strings 3, glyphs 2" in text
        assert "forza.fh1.CAR_A_10 v1  Display CAR_A_10  [release v0.3.2]" in text
        assert "forza.fh1.CAR_B_10 v1  Display CAR_B_10" in text
        assert "forza.fh1.CAR_C_10 (removed; ID reserved)" in text
        assert "Plugin log: packages: 1 car packages from " in text

        # Redaction scrubs PROFILE paths from summary.txt, report.json, and dsfcars.log inside the zip.
        target = report.write_zip(data, files, lines, root / "out" / "r.zip", report.Redactor(PROFILE, "Jane Doe"))
        with zipfile.ZipFile(target) as z:
            blob = b"".join(z.read(n) for n in z.namelist())
        assert b"Jane Doe" not in blob and b"%USERPROFILE%" in blob


def test_web_builder_packages_without_install_json():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo, game = _setup_package_game(root, with_install_json=False)

        data, _ = _collect_isolated(repo, game, root)
        assert data["errors"] == {}
        assert data["installed_by"] == "car packages without install.json (car_manager or Web Builder)"
        g = data["game"]
        assert g["dsfforza"]["state"] == "not installed"
        pkgs = g["packages"]
        assert pkgs is not None
        assert pkgs["installed"] == 2 and pkgs["enabled"] == 1 and pkgs["disabled"] == 1
        assert pkgs["verify"] == []

        text = "\n".join(report.summary_lines(data))
        assert "Installed:  car packages without install.json (car_manager or Web Builder)" in text
        assert "dsfforza:   not installed (no install.json; car packages present)" in text
        assert "Packages:   2 installed (1 enabled, 1 disabled, 1 removed)" in text


def test_legacy_redirect_txt_fallback_and_redirect_log_lines():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo, game = _setup_package_game(root, with_install_json=True)
        _touch(
            game / car_gui.GENERATED / car_gui.REDIRECT,
            b"# written by dsff car_manager\n"
            b"Install\\gui.sp|dsfcars\\generated\\gui.sp\n"
            b"media\\Fonts.fchunk|dsfcars\\generated\\Fonts.fchunk\n"
            b"Locale\\English\\global.fchunk|dsfcars\\generated\\Locale\\English\\global.fchunk\n",
        )
        _touch(
            game / "plugins" / "dsfcars.log",
            "\n".join(
                [
                    "12:00:00.001 redirect: Install\\gui.sp -> dsfcars\\generated\\gui.sp",
                    "12:00:00.002 redirect: 0085AC1E CreateFileA -> 01234567; 3 files replaced",
                    "12:00:00.003 redirect: 'Install\\gui.sp' opened as D:\\game\\dsfcars\\generated\\gui.sp",
                ]
            ).encode(),
        )

        data, _ = _collect_isolated(repo, game, root)
        pkgs = data["game"]["packages"]
        assert pkgs["gui_lists"]["pictures"]["exists"] is False
        assert pkgs["gui_lists"]["strings"]["exists"] is False
        assert pkgs["gui_lists"]["glyphs"]["exists"] is False
        assert pkgs["redirect_txt"]["exists"] is True
        assert pkgs["redirect_txt"]["entries"] == 3
        assert pkgs["redirect_txt"]["lines"][0] == "Install\\gui.sp|dsfcars\\generated\\gui.sp"

        log_lines = data["game"]["plugin_log_lines"]
        assert log_lines == [
            "redirect: Install\\gui.sp -> dsfcars\\generated\\gui.sp",
            "redirect: 0085AC1E CreateFileA -> 01234567; 3 files replaced",
        ]

        text = "\n".join(report.summary_lines(data))
        assert "cars.txt: 1; redirect.txt: 3" in text
        assert "virtual GUI:" not in text
        assert "Plugin log: redirect: Install\\gui.sp -> dsfcars\\generated\\gui.sp" in text


def test_package_verify_reports_missing_sp_changed_sp_id_clash_and_list_mismatch():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo, game = _setup_package_game(root, with_install_json=True)
        # Break CAR_A_10 (ID 3): change car.sp bytes, add ID 3 to dngvehicles.sp (clash), and wipe cars.txt.
        # Break CAR_B_10 (ID 5, disabled): delete car.sp.
        (game / car_manager.CARS_DIR / "forza.fh1.CAR_A_10" / "car.sp").write_bytes(b"TAMPERED")
        (game / car_manager.CARS_DIR / "forza.fh1.CAR_B_10" / "car.sp").unlink()
        fake_archive(game / "Install" / "dngvehicles.sp", [1, 2, 3, 4, 62])
        (game / car_manager.CARS_DIR / car_manager.LIST).write_text("# empty\n", encoding="utf-8")

        data, _ = _collect_isolated(repo, game, root)
        pkgs = data["game"]["packages"]
        problems = pkgs["verify"]
        assert any("CAR_A_10" in p and "changed since it was installed" in p for p in problems), problems
        assert any("CAR_A_10" in p and "ID 3 is in" in p for p in problems), problems
        assert any("CAR_B_10" in p and "is missing" in p for p in problems), problems
        assert any("cars.txt: ID 3 lists nothing" in p for p in problems), problems

        text = "\n".join(report.summary_lines(data))
        assert f"verify: {len(problems)} problem(s)" in text
        assert "verify: forza.fh1.CAR_B_10:" in text


def test_report_is_strictly_readonly_for_format1_and_legacy_dsfforza_layout():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo, game = root / "repo", root / "game"
        repo.mkdir()
        _exe(game / "Driver.exe")
        fake_archive(game / "Install" / "dngvehicles.sp", [1, 2])

        # Format-1 manager.json with embedded manifest and NO car.json in the car folder.
        state_path = game / car_manager.CARS_DIR / car_manager.STATE
        car_folder = game / car_manager.CARS_DIR / "forza.fh1.OLD_CAR_99"
        sp_bytes = b"SPDATA"
        _touch(car_folder / "car.sp", sp_bytes)
        fmt1 = {
            "format": 1,
            "ids": {"forza.fh1.OLD_CAR_99": 3},
            "cars": {
                "forza.fh1.OLD_CAR_99": {
                    "id": 3,
                    "version": 1,
                    "enabled": True,
                    "sha256": dsfcar.sha256(sp_bytes),
                    "manifest": {
                        "names": {"display": "Old Car 99"},
                        "car": {"sha256": dsfcar.sha256(sp_bytes)},
                        "source": {"game": "FH1", "media": "OLD_CAR_99"},
                    },
                }
            },
        }
        original_bytes = json.dumps(fmt1).encode()
        _touch(state_path, original_bytes)
        _touch(game / car_manager.CARS_DIR / car_manager.LIST, b"3 dsfcars\\cars\\forza.fh1.OLD_CAR_99\\car.sp\n")

        data, _ = _collect_isolated(repo, game, root)
        # Must NOT have upgraded manager.json or written car.json!
        assert state_path.read_bytes() == original_bytes
        assert not (car_folder / "car.json").exists()
        pkgs = data["game"]["packages"]
        assert pkgs["state_format"] == 1
        assert pkgs["installed"] == 1 and pkgs["cars"][0]["display"] == "Old Car 99"

        # Legacy pre-rename dsfforza\ layout + plugins\dsfforza.log
        legacy_game = root / "legacy_game"
        _exe(legacy_game / "Driver.exe")
        legacy_state = legacy_game / "dsfforza" / "cars" / "manager.json"
        _touch(legacy_state, original_bytes)
        _touch(legacy_game / "dsfforza" / "cars" / "cars.txt", b"3 dsfforza\\cars\\forza.fh1.OLD_CAR_99\\car.sp\n")
        _touch(
            legacy_game / "dsfforza" / "generated" / "redirect.txt", b"Install\\gui.sp|dsfforza\\generated\\gui.sp\n"
        )
        _touch(legacy_game / "plugins" / "dsfforza.log", b"10:00:00.000 packages: 1 car packages from cars.txt\n")

        legacy_data, _ = _collect_isolated(repo, legacy_game, root)
        assert legacy_state.read_bytes() == original_bytes
        lpkgs = legacy_data["game"]["packages"]
        assert lpkgs["layout"] == "dsfforza"
        assert lpkgs["installed"] == 1
        assert lpkgs["cars_txt"]["entries"] == 1
        assert lpkgs["redirect_txt"]["entries"] == 1
        assert legacy_data["game"]["plugin_log_lines"] == ["packages: 1 car packages from cars.txt"]
        assert "[legacy dsfforza\\]" in "\n".join(report.summary_lines(legacy_data))


def test_corrupt_manager_json_and_unreadable_archive_do_not_crash_report():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo, game = root / "repo", root / "game"
        repo.mkdir()
        _exe(game / "Driver.exe")
        _touch(game / car_manager.CARS_DIR / car_manager.STATE, b"{not json")

        data, _ = _collect_isolated(repo, game, root)
        assert data["errors"] == {}
        assert data["game"]["packages"]["error"]
        assert "error reading manager.json" in "\n".join(report.summary_lines(data))

        # Valid manager.json with non-CHNK dngvehicles.sp: status succeeds, verify_error recorded.
        repo2, game2 = _setup_package_game(root / "bad_archive", with_install_json=False)
        _touch(game2 / "Install" / "dngvehicles.sp", b"NOT_A_CHNK")
        data2, _ = _collect_isolated(repo2, game2, root)
        assert data2["errors"] == {}
        pkgs2 = data2["game"]["packages"]
        assert pkgs2["installed"] == 2
        assert pkgs2["verify"] is None and pkgs2["verify_error"]
        assert "verify failed" in "\n".join(report.summary_lines(data2))


def test_combined_virtual_gui_with_traffic_redirect_and_summary_caps():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        log = _touch(
            root / "dsfcars.log",
            "\n".join(f"12:00:00.{i:03d} packages: line {i}" for i in range(25)).encode(),
        )
        capped = report.plugin_log_lines(log, limit=5)
        assert len(capped) == 6
        assert capped[-1] == "... 20 more matching lines in dsfcars.log"

        pkgs = {
            "layout": "dsfcars",
            "manager_json": True,
            "installed": 20,
            "enabled": 20,
            "disabled": 0,
            "removed": 0,
            "builders": {"release v0.3.2": 20},
            "verify": [f"problem {i}" for i in range(12)],
            "status": [f"{i:4} on  forza.fh1.CAR_{i} v1  Car {i}" for i in range(20)],
            "cars_txt": {"exists": True, "entries": 20},
            "gui_lists": {
                "pictures": {"exists": True, "entries": 20},
                "strings": {"exists": True, "entries": 40},
                "glyphs": {"exists": True, "entries": 10},
            },
            "redirect_txt": {"exists": True, "entries": 1},
        }
        summary = "\n".join(report._packages_summary(pkgs))
        assert "cars.txt: 20; virtual GUI: pictures 20, strings 40, glyphs 10; redirect.txt: 1" in summary
        assert "... 2 more verify problems in report.json" in summary
        assert "... 5 more cars in report.json" in summary

        log_summary = "\n".join(report._plugin_log_summary([f"packages: {i}" for i in range(20)]))
        assert f"... {20 - report.SUMMARY_PLUGIN_LOG} more in report.json" in log_summary
