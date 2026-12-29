"""dsff install (src/dsfforza/build/install.py): stage skipping, reuse detection,
preflight errors, the progress model and the plain display; the pinned downloads
(src/dsfforza/build/thirdparty.py) and the release zip's file list
(src/dsfforza/build/package.py). Offline, no game files, well under a second.

uv run python -m tests install
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import struct
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

from dsfforza.build import forza_roster, install, install_display, package, port_batch, thirdparty


def _tmp():
    return tempfile.TemporaryDirectory()


def _touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# --- jobs, selection ---------------------------------------------------------------------------


def test_default_jobs_follow_the_cpus_ram_and_gentle():
    gb = 1 << 30
    assert install.default_jobs(8, gentle_on=False, ram=32 * gb) == 8  # a worker per logical CPU
    assert install.default_jobs(16, gentle_on=False, ram=32 * gb) == 16  # 32 GB fits all 16 at WORKER_RAM (800 MiB)
    assert install.default_jobs(16, gentle_on=False, ram=10 * gb) == 12  # RAM-capped: 10 GB // 800 MiB
    assert install.default_jobs(6, gentle_on=False, ram=32 * gb) == 6
    assert install.default_jobs(16, gentle_on=False, ram=8 * gb) == 10
    assert install.default_jobs(1, gentle_on=False, ram=32 * gb) == 1
    assert install.default_jobs(None, gentle_on=False, ram=32 * gb) == 1
    assert install.default_jobs(16, gentle_on=False, ram=1 * gb) == 1
    assert install.default_jobs(16, gentle_on=True, ram=32 * gb) == 2


def test_lint_and_render_processes_follow_the_free_ram():
    from dsfforza.build import port_batch

    gb = 1 << 30
    assert port_batch.lint_jobs(16, 30 * gb) == 16  # 30 GB fits all 16 at LINT_RAM (400 MiB)
    assert port_batch.lint_jobs(16, 4 * gb) == 10  # RAM-capped: 4 GB // 400 MiB
    assert port_batch.lint_jobs(4, 30 * gb) == 4
    assert port_batch.lint_jobs(16, 1 * gb) == 2
    assert port_batch.render_jobs(16, 30 * gb) == 16 and port_batch.render_jobs(16, 4 * gb) == 10


def test_count_cars_merges_lists_and_names():
    with _tmp() as tmp:
        lst = Path(tmp) / "cars.txt"
        lst.write_text("# comment\nNIS_370Z_10\nBMW_M5_12@fm4  # x\n\nnis_370z_10\n", encoding="utf-8")
        assert install.count_cars([lst], []) == 2
        assert install.count_cars([lst], ["FOR_GT_05@fh1", "BMW_M5_12"]) == 3


# --- prepare --------------------------------------------------------------------------------------


def _prepared(out: Path) -> None:
    for variant in ("LuaScripts", "LuaScripts.copy"):
        _touch(out / "lua-src" / variant / "vehiclestats" / "vehiclestats.lua")
    for name in ("fh1", "fm4"):
        _touch(out / "db" / f"{name}_gamedb.slt", b"db")
        _touch(out / "cache" / name / "gamedb.slt", b"db")


def test_prepare_runs_only_when_its_files_are_missing_or_stale():
    with _tmp() as tmp:
        game, out = Path(tmp) / "game", Path(tmp) / "out"
        package_file = _touch(game / "media" / "ScriptsLuaScripts.fchunk")
        os.utime(package_file, (1_000_000, 1_000_000))
        needed, force, why = install.prepare_status(game, out)
        assert needed and not force and "missing" in why
        _prepared(out)
        assert install.prepare_status(game, out) == (False, False, "up to date")
        os.utime(package_file, None)  # the game's scripts changed after the files were written
        lua = out / "lua-src" / "LuaScripts" / "vehiclestats" / "vehiclestats.lua"
        os.utime(lua, (1_000_000, 1_000_000))
        needed, force, why = install.prepare_status(game, out)
        assert needed and force and "newer" in why
        for variant in ("LuaScripts", "LuaScripts.copy"):  # written again after the scripts
            os.utime(out / "lua-src" / variant / "vehiclestats" / "vehiclestats.lua", None)
        (out / "db" / "fm4_gamedb.slt").write_bytes(b"cut short")
        needed, force, why = install.prepare_status(game, out)
        assert needed and not force and "fm4_gamedb.slt" in why
        # FH1 discs only (issue #102): FM4's database can't be written, so it isn't missing.
        (out / "db" / "fm4_gamedb.slt").unlink()
        assert install.prepare_status(game, out, {"FH1"}) == (False, False, "up to date")
        assert "fm4_gamedb.slt missing" in install.prepare_status(game, out, {"FH1", "FM4"})[2]


# --- plugin ----------------------------------------------------------------------------------------


def test_plugin_state_from_its_stamp():
    with _tmp() as tmp:
        asi = Path(tmp) / "dsfcars.asi"
        assert install.plugin_state(asi, "abc") == "missing"
        _touch(asi, b"MZ plugin")
        assert install.plugin_state(asi, "abc") == "unverified"
        stamp = {"sources": "abc", "sha256": install.sha256(asi)}
        install.stamp_path(asi).write_text(json.dumps(stamp), encoding="utf-8")
        assert install.plugin_state(asi, "abc") == "current"
        assert install.plugin_state(asi, "changed sources") == "stale"
        asi.write_bytes(b"MZ another build")
        assert install.plugin_state(asi, "abc") == "stale"


def test_plugin_action_builds_only_when_it_must_and_can():
    assert install.plugin_action("current", vs=True) == "keep"
    assert install.plugin_action("current", vs=False) == "keep"
    assert install.plugin_action("stale", vs=True) == "build"
    assert install.plugin_action("unverified", vs=True) == "build"
    assert install.plugin_action("missing", vs=True) == "build"
    assert install.plugin_action("stale", vs=False) == "use"
    assert install.plugin_action("unverified", vs=False) == "use"
    assert install.plugin_action("missing", vs=False) == "missing"
    assert install.plugin_action("current", vs=True, rebuild=True) == "build"
    assert install.plugin_action("current", vs=False, rebuild=True) == "missing"


def test_missing_plugin_tells_a_source_zip_from_a_release():
    with _tmp() as d:
        source = install.missing_plugin_error(Path(d))  # GitHub's "Download ZIP": no VERSION
        assert "source code download" in str(source)
        assert install.RELEASES_URL in source.hint
        _touch(Path(d) / "VERSION", b"v0.1.8 01526c14\n")  # package.py writes it into every release
        release = install.missing_plugin_error(Path(d))
        assert "release copy" in str(release)
        assert "--asi FILE" in release.hint


def test_asi_sources_digest_ignores_line_ends():
    with _tmp() as tmp:
        root = Path(tmp)
        _touch(root / "src" / "a.cpp", b"int a;\r\nint b;\r\n")
        _touch(root / "build.ps1", b"x")
        first = install.asi_sources_digest(root)
        (root / "src" / "a.cpp").write_bytes(b"int a;\nint b;\n")
        assert install.asi_sources_digest(root) == first
        (root / "src" / "a.cpp").write_bytes(b"int a;\nint c;\n")
        assert install.asi_sources_digest(root) != first


# --- reuse and the build folders ------------------------------------------------------------------


def _build(folder: Path, cars: int) -> Path:
    _touch(folder / "batch-report.json", b"{}")
    (folder / "work").mkdir(parents=True, exist_ok=True)
    for n in range(cars):
        _touch(folder / "work" / f"CAR_{n}.job.json", b"{}")
        _touch(folder / "work" / f"CAR_{n}.chnk", b"CHNK")
    return folder


def test_reuse_sources_prefer_the_last_build_then_an_interrupted_one():
    with _tmp() as tmp:
        out = Path(tmp) / "out"
        dirs = install.BuildDirs.of(out / "build")
        assert dirs.staging.name == "build.new" and dirs.partial.name == "build.partial"
        assert install.reuse_sources(dirs, [], no_reuse=False) == []
        older = _build(out / "final3", 3)
        bigger = _build(out / "final4", 5)
        assert install.reuse_sources(dirs, [], no_reuse=False) == [bigger]  # found under out/
        assert install.reuse_sources(dirs, [], no_reuse=False, discover=False) == []
        _build(dirs.out, 2)
        _build(dirs.partial, 1)
        assert install.reuse_sources(dirs, [older], no_reuse=False) == [dirs.out, dirs.partial, older]
        assert install.reuse_sources(dirs, [dirs.out], no_reuse=False) == [dirs.out, dirs.partial]
        assert install.reuse_sources(dirs, [older], no_reuse=True) == []


def test_earlier_build_breaks_ties_by_the_newest_report():
    with _tmp() as tmp:
        out = Path(tmp)
        a, b = _build(out / "a", 4), _build(out / "b", 4)
        os.utime(a / "batch-report.json", (1_000_000, 1_000_000))
        assert install.earlier_build(out, []) == b
        assert install.earlier_build(out, [b]) == a
        _build(out / "empty", 0)
        assert install.earlier_build(out / "nothing here", []) is None


def test_an_interrupted_build_becomes_partial_and_a_finished_one_replaces_the_last():
    with _tmp() as tmp:
        dirs = install.BuildDirs.of(Path(tmp) / "build")
        assert install.start_staging(dirs) is None
        _build(dirs.staging, 2)  # left by a run that was stopped
        note = install.start_staging(dirs)
        assert "interrupted" in note and (dirs.partial / "work" / "CAR_1.job.json").exists()
        assert not dirs.staging.exists()
        _touch(dirs.staging / "nothing.txt")  # no work/: just removed
        assert install.start_staging(dirs) is None and not dirs.staging.exists()
        _build(dirs.out, 1)
        _touch(dirs.staging / "dngvehicles.sp", b"new")
        assert install.promote(dirs) == dirs.out
        assert (dirs.out / "dngvehicles.sp").read_bytes() == b"new"
        assert not dirs.staging.exists() and not dirs.partial.exists()
        assert not dirs.out.with_name("build.old").exists()


def test_promote_rewrites_merge_plan_and_read_plan_prefers_build_work():
    """#939: promoting build.new -> build rewrites dngvehicles.plan.json away from build.new,
    and port_batch.read_plan always resolves a build's own work/ chunks even if a subsequent
    build later populates build.new/work/."""
    from dsfforza.build import port_batch

    with _tmp() as tmp:
        root = Path(tmp)
        dirs = install.BuildDirs.of(root / "build")
        (dirs.staging / "work").mkdir(parents=True)
        (dirs.staging / "work" / "CAR_A.chnk").write_bytes(b"promoted-a")
        (dirs.staging / "work" / "CAR_B.chnk").write_bytes(b"promoted-b")
        vanilla = root / "vanilla.sp"
        port_batch.write_plan(
            dirs.staging / port_batch.MERGE_PLAN,
            vanilla,
            [
                {
                    "chunk": str((dirs.staging / "work" / "CAR_A.chnk").resolve()),
                    "chunk_id": 1,
                    "spool_id": 1,
                    "host": 205,
                },
                {"chunk": str(dirs.staging / "work" / "CAR_B.chnk"), "chunk_id": 2, "spool_id": 2, "host": 205},
            ],
        )

        assert install.promote(dirs) == dirs.out
        raw_plan = json.loads((dirs.out / port_batch.MERGE_PLAN).read_text(encoding="utf-8"))
        assert all("build.new" not in c["chunk"] for c in raw_plan["cars"]), raw_plan
        assert Path(raw_plan["cars"][0]["chunk"]).read_bytes() == b"promoted-a"
        assert Path(raw_plan["cars"][1]["chunk"]).read_bytes() == b"promoted-b"

        # Even if an older/unrewritten plan points at build.new and a later build creates
        # unrelated chunks in build.new/work/, port_batch.read_plan reads build/work/.
        stale_chunk = dirs.staging / "work" / "CAR_A.chnk"
        stale_chunk.parent.mkdir(parents=True)
        stale_chunk.write_bytes(b"unrelated-next-build")
        port_batch.write_plan(
            dirs.out / port_batch.MERGE_PLAN,
            vanilla,
            [{"chunk": str(stale_chunk.resolve()), "chunk_id": 1, "spool_id": 1, "host": 205}],
        )
        dsf, cars = port_batch.read_plan(dirs.out / port_batch.MERGE_PLAN)
        assert dsf == vanilla
        assert Path(cars[0]["chunk"]) == dirs.out / "work" / "CAR_A.chnk"
        assert Path(cars[0]["chunk"]).read_bytes() == b"promoted-a"

        # A remerge build has no work/ directory and keeps its recorded source path.
        remerge = root / "remerged"
        remerge.mkdir()
        port_batch.write_plan(
            remerge / port_batch.MERGE_PLAN,
            vanilla,
            [{"chunk": str(dirs.out / "work" / "CAR_A.chnk"), "chunk_id": 1, "spool_id": 10, "host": 205}],
        )
        _, rc = port_batch.read_plan(remerge / port_batch.MERGE_PLAN)
        assert Path(rc[0]["chunk"]) == dirs.out / "work" / "CAR_A.chnk"


def test_space_needed_counts_converted_cars_more():
    build_reuse, game = install.space_needed(573, reusing=True)
    build_new, game2 = install.space_needed(573, reusing=False)
    assert build_new > build_reuse and game == game2
    # Compressed default: ~4 MiB/car for packages, plus 38 MiB/car for fresh work/extraction.
    assert 2 * install.GIB < build_reuse < 4 * install.GIB
    assert 23 * install.GIB < build_new < 26 * install.GIB
    assert 2 * install.GIB < game < 3 * install.GIB
    # Uncompressed opt-out reserves ~18 MiB/car for packages and installed cars.
    build_off, game_off = install.space_needed(573, reusing=True, compression="off")
    build_off_new, _ = install.space_needed(573, reusing=False, compression="off")
    assert 10 * install.GIB < build_off < 11 * install.GIB
    assert 31 * install.GIB < build_off_new < 33 * install.GIB
    assert 10 * install.GIB < game_off < 11 * install.GIB


# --- preflight ----------------------------------------------------------------------------------------


def _exe(
    path: Path, stamp: int = install.EXE_TIMESTAMP, size: int = install.EXE_IMAGE_SIZE, text=install.EXE_TEXT
) -> None:
    """A PE header as Driver.exe 1.04's: timestamp, image size and its first section."""
    data = bytearray(1024)
    data[0:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", data, 0x80 + 6, 1)  # NumberOfSections
    struct.pack_into("<I", data, 0x80 + 8, stamp)
    struct.pack_into("<H", data, 0x80 + 20, 0xE0)  # SizeOfOptionalHeader (PE32)
    struct.pack_into("<I", data, 0x80 + 24 + 56, size)
    section = 0x80 + 24 + 0xE0
    data[section : section + 8] = text[0].encode().ljust(8, b"\0")
    struct.pack_into("<II", data, section + 8, text[2], text[1])  # VirtualSize, VirtualAddress
    _touch(path, bytes(data))


def _args(*argv: str, out: Path):
    args = install.build_parser().parse_args([*argv, "--out", str(out)])
    args.jobs = 1
    return args


def _run(args, running=False, free=1 << 50, vc=True, loader="winmm.dll"):
    probes = install.Probes(
        running=lambda _game: running, vc_runtime=lambda: vc, free=lambda _path: free, loader=lambda _game: loader
    )
    return install.Run(args, install_display.PlainReporter(io.StringIO()), probes)


def _fake_game(root: Path) -> Path:
    game = root / "game"
    _exe(game / "Driver.exe")
    _touch(game / "Install" / "dngvehicles.sp", b"not the vanilla archive")
    (game / "media").mkdir()
    return game


def _problems(run) -> str:
    try:
        run.preflight()
    except install.StageError as error:
        return str(error)
    return ""


def test_exe_build_reads_the_pe_header():
    with _tmp() as tmp:
        exe = Path(tmp) / "Driver.exe"
        _exe(exe)
        assert install.exe_build(exe) == (install.EXE_TIMESTAMP, install.EXE_IMAGE_SIZE)
        _touch(exe, b"not a PE file" * 10)
        assert install.exe_build(exe) is None
        assert install.exe_build(Path(tmp) / "missing.exe") is None


def test_exe_problem_checks_what_the_plugin_checks():
    with _tmp() as tmp:
        exe = Path(tmp) / "Driver.exe"
        _exe(exe)
        assert install.exe_text(exe) == install.EXE_TEXT
        assert install.exe_problem(exe) is None
        _exe(exe, stamp=0x4E000000)
        assert "not version 1.04" in install.exe_problem(exe)
        # #482: the 1.04 timestamp and image size, but another first section: the plugin patches nothing
        _exe(exe, text=(".text", 0x1000, 0x9C0000))
        assert "different code section" in install.exe_problem(exe)
        _touch(exe, b"not a PE file" * 10)
        assert install.exe_problem(exe) == "not a Windows program file"


def test_preflight_refuses_an_exe_the_plugin_would_not_patch():
    with _tmp() as tmp:
        game = _fake_game(Path(tmp))
        _exe(game / "Driver.exe", text=("UPX0", 0x1000, 0x9C7171))
        run = _run(_args("--game", str(game), out=Path(tmp) / "build"))
        problems = _problems(run)
        assert "different code section" in problems
        assert "leaves any other unpatched" in problems


def test_preflight_needs_the_game_folder():
    with _tmp() as tmp, mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("DSF_GAME_DIR", None)
        run = _run(_args("--build-only", out=Path(tmp) / "build"))
        try:
            run.preflight()
            raise AssertionError("no error")
        except install.StageError as error:
            assert "DSF_GAME_DIR is not set" in str(error) and "--game" in error.hint
        run = _run(_args("--build-only", "--game", tmp, out=Path(tmp) / "build"))
        assert "No Driver.exe" in _problems(run)


def test_preflight_lists_every_problem_at_once():
    with _tmp() as tmp:
        root = Path(tmp)
        game = _fake_game(root)
        _exe(game / "Driver.exe", stamp=0x12345678)
        args = _args("--game", str(game), "--iso", str(root / "missing.iso"), "--car", "NIS_370Z_10", out=root / "b")
        text = _problems(_run(args, running=True, free=0, vc=False, loader=None))
        assert "is not version 1.04" in text
        assert "not the vanilla 1.04 vehicle archive" in text
        assert "Disc image not found" in text
        assert "Driver.exe is running" in text
        # Built-in lua.bootstrap removes the VC++ x86 requirement on clean installs.
        assert "Visual C++" not in text
        assert "Not enough disk space" in text
        assert text.count("\n- ") >= 4


def test_preflight_vc_runtime_only_for_older_plugin_or_soft_warning_for_third_party_hook():
    from dsfforza.build import car_manager

    with _tmp() as tmp:
        root = Path(tmp)
        game = _fake_game(root)
        old_asi = _touch(
            root / "old.asi",
            b"MZ" + car_manager.CAPABILITIES_MARKER + b"archive.packages archive.ids lua.packages\0",
        )
        new_asi = _touch(
            root / "new.asi",
            b"MZ" + car_manager.CAPABILITIES_MARKER + b"archive.packages archive.ids lua.packages lua.bootstrap\0",
        )
        # Older plugin without lua.bootstrap still requires VC++ x86 and DriverNGHook.
        args_old = _args("--install-only", "--no-download", "--game", str(game), "--asi", str(old_asi), out=root / "b")
        text_old = _problems(_run(args_old, vc=False, loader="dinput8.dll"))
        assert "Visual C++" in text_old

        # New plugin with lua.bootstrap passes preflight without VC++ x86 and without DriverNGHook.
        args_new = _args("--install-only", "--no-download", "--game", str(game), "--asi", str(new_asi), out=root / "b")
        run_new = _run(args_new, vc=False, loader="dinput8.dll")
        assert _problems(run_new) == ""
        assert not run_new.summary.notes

        # With a pre-existing third-party DriverNGHook.asi and no VC++ x86: soft warning, not a blocker.
        _touch(game / "plugins" / "DriverNGHook.asi", b"MZ third party")
        run_tp = _run(args_new, vc=False, loader="dinput8.dll")
        assert _problems(run_tp) == ""
        assert any("DriverNGHook.asi" in n and "Visual C++" in n for n in run_tp.summary.notes)


def test_preflight_build_only_skips_the_install_checks():
    with _tmp() as tmp:
        root = Path(tmp)
        game = _fake_game(root)
        iso = _touch(root / "fh1.iso")
        args = _args("--build-only", "--game", str(game), "--iso", str(iso), "--car", "X_1", out=root / "b")
        text = _problems(_run(args, running=True, vc=False, loader=None))
        assert "running" not in text and "Visual C++" not in text
        assert "not the vanilla" in text  # the build reads the vanilla archive
        assert "fh1.iso: not an Xbox 360 disc image" in text  # an empty file: no Forza disc at all
        fh1 = forza_roster.Disc(iso, "FH1", 1, 1)  # what tests/test_discs.py's images are
        with (
            mock.patch.object(install, "VANILLA_ARCHIVE_SHA256", install.sha256(game / "Install" / "dngvehicles.sp")),
            mock.patch.object(forza_roster, "identify", return_value=fh1),
        ):
            run = _run(args, running=True)
            info = run.preflight()
            assert "DSF 1.04" in info and "discs FH1" in info and run.isos == [iso]
            assert "no FM4 disc: its cars are skipped" in info


def test_preflight_another_mods_bootstrap_needs_force_and_its_archive_stays():
    """The cars install beside the game's files: another mod's archive is no reason to stop
    an install (only a build reads the vanilla one), its bootstrap.lua is replaced only with
    --force, and there is no build or install without the plugin any more."""
    with _tmp() as tmp:
        root = Path(tmp)
        game = _fake_game(root)  # an archive that isn't vanilla
        iso = _touch(root / "fh1.iso")
        _touch(game / "Common" / "UserLuaScripts" / "bootstrap.lua", b"-- another mod")
        args = _args("--game", str(game), "--iso", str(iso), "--car", "X_1", out=root / "b")
        text = _problems(_run(args))
        assert "bootstrap.lua belongs to another mod" in text
        forced = _args("--force", "--game", str(game), "--iso", str(iso), "--car", "X_1", out=root / "b")
        assert "bootstrap.lua" not in _problems(_run(forced))
        installing = _args("--install-only", "--force", "--game", str(game), out=root / "b")
        run = _run(installing)
        assert "archive not vanilla (another mod's: kept)" in run.preflight()
        missing = _args("--game", str(game), "--iso", str(iso), "--list", str(root / "none.txt"), out=root / "b")
        assert "Car list not found" in _problems(_run(missing))
        for gone in ("--no-plugin", "--packages"):
            try:
                _args(gone, out=root / "b")
                raise AssertionError(f"{gone} still parses")
            except SystemExit:
                pass


def test_a_reinstall_supplies_the_hook_and_loader_its_uninstall_removes():
    """install.ps1 -Force uninstalls first: a DriverNGHook or ASI loader the earlier
    dsfforza install created is gone by the time it installs, so it must be passed again;
    ones the game had before stay."""
    with _tmp() as tmp:
        game = _fake_game(Path(tmp))
        _touch(game / "plugins" / "DriverNGHook.asi")
        _touch(game / "dinput8.dll")
        run = _run(_args("--game", str(game), out=Path(tmp) / "b"), loader="dinput8.dll")
        run.game = game
        assert run.game_has_hook() and run.game_has_loader()  # no install recorded: the user's own
        created = [
            {"path": "dinput8.dll", "action": "created"},
            {"path": "plugins\\DriverNGHook.asi", "action": "created"},
        ]
        run.record = {"state": "installed", "entries": created}
        assert not run.game_has_hook() and not run.game_has_loader()
        run.record = {"state": "uninstalled", "entries": created}
        assert run.game_has_hook() and run.game_has_loader()


def _gui_build(root: Path, cars: dict[int, str], hud: dict[int, str] | None, files=("gui.sp", "Fonts.fchunk")):
    cars_json = [{"spool_id": i, "media": m} for i, m in cars.items()]
    _touch(root / "dngvehicles.json", json.dumps({"cars": cars_json}).encode())
    for name in files:
        _touch(root / "gui" / name)
    if hud is not None:
        rows = "".join(
            f'\t[{i}] = {{ Manufacturer = 43, Model = 158, Picture1 = "dsfforza_{m.lower()}" }},\n'
            for i, m in hud.items()
        )
        _touch(root / "gui" / "hud.lua", f"return {{\n{rows}}}\n".encode())


def test_gui_problem_needs_the_builds_own_gui():
    """The Ford Ka showed "SHELBY GT500" (a ported car without its hud.lua entry):
    a build without gui/, or with another build's, isn't installed."""
    ka = {404: "FOR_Ka_11", 412: "FOR_ShelbyGT500_10"}
    with _tmp() as tmp:
        root = Path(tmp)
        _gui_build(root / "ok", ka, ka)
        assert install.gui_problem(root / "ok") is None
        _gui_build(root / "nogui", ka, None, files=())
        _touch(root / "nogui" / "batch-report.json", json.dumps({"timings_s": {"gui_error": "OSError: x"}}).encode())
        why = install.gui_problem(root / "nogui")
        assert "without --gui" in why and "gui/hud.lua" in why and "OSError: x" in why
        _gui_build(root / "nofont", ka, ka, files=("gui.sp",))
        assert "gui/Fonts.fchunk" in install.gui_problem(root / "nofont")
        # A subset build: the same IDs hold other cars.
        _gui_build(root / "other", ka, {404: "FOR_ShelbyGT500_10", 412: "FOR_ShelbyGT500_13"})
        why = install.gui_problem(root / "other")
        assert "ID 404: for_shelbygt500_10, not FOR_Ka_11" in why and "2 hud.lua entries" in why
        _gui_build(root / "fewer", ka, {412: "FOR_ShelbyGT500_10"})
        assert "no hud.lua entry for 1 cars (IDs 404)" in install.gui_problem(root / "fewer")


# --- progress -------------------------------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_tracker_counts_cars_rate_eta_and_failures():
    clock = Clock()
    t = install_display.Tracker(clock=clock)
    t.handle("plan", cars=["A", "B", "C", "D"], skipped=[{"media": "Z", "error": "not a car on the discs"}])
    assert t.total == 4 and t.failures[0].cause == "not selected"
    t.seconds_hint = 60.0
    t.handle("convert", todo=["A", "B", "C"], reused=["D"], rebuilt={"A": "code dsfforza.x.y", "B": "not built there"})
    assert t.done == 1 and t.eta() == 3 * 60.0 / 1 and t.rebuilt == {"code changed": 1, "not built there": 1}
    t.handle("car_start", media="A", spool_id=1)
    assert "A" in t.running
    clock.now = 60.0
    notes = t.handle("car_retry", media="A", why="without --damage", cause="damage.py: ValueError")
    assert notes[0][0] == "warn"
    t.handle("car_done", media="A", report={"ok": True, "seconds": 60})
    assert t.converted == 1 and t.rate() == 1.0 and t.eta() == 120.0
    t.handle("car_start", media="B", spool_id=2)
    notes = t.handle("car_done", media="B", report={"ok": False, "cause": "extraction", "error": "x"}, log="b.log")
    assert notes == [("error", "B: extraction (log b.log)")] and t.failures[-1].log == "b.log"
    t.handle("verify", cars=["D"])
    t.handle("car_start", media="D", spool_id=4, verify=True)
    t.handle("car_done", media="D", report={"ok": True})
    assert t.verify_done == 1 and t.converted == 2  # a reuse check is not a converted car
    # Issue #133: D came out different; dsff install goes on (its fresh copy, E converted again).
    t.reused = 2
    notes = t.handle("verify_mismatch", cars=["D (DIFFERENT)"], redo=["E"])
    assert notes[0][0] == "warn" and "D (DIFFERENT)" in notes[0][1] and t.reused == 1 and t.phase == "convert"
    assert t.stage == "build"
    t.handle("merge", cars=3)
    assert t.stage == "pack" and "merging 3" in t.pack_detail()
    t.handle("gui", cars=2)
    t.handle("gui_log", text="1 A: picture ...")
    assert t.pack_detail().startswith("garage pictures and badges 1/2")
    t.handle("done", report="r.json")
    assert t.phase == "done"


def test_summary_notes_a_verify_mismatch():
    """Issue #133: the build goes on and the summary says what happened."""
    with tempfile.TemporaryDirectory() as tmp:
        build = Path(tmp) / "build"
        build.mkdir()
        mismatch = {"different": ["BMW_Z4_11"], "failed": [], "converted_again": ["A", "B"], "fresh_copies": []}
        report = {
            "ok": [{"media": m} for m in ("BMW_Z4_11", "A", "B", "C")],
            "failed": [],
            "reuse": {"reused": ["C"], "verify_mismatch": mismatch},
        }
        (build / "batch-report.json").write_text(json.dumps(report), encoding="utf-8")
        run = _run(_args("--build-only", out=build))
        run.read_report(build)
        assert run.summary.reused == 1 and run.summary.built == 3
        assert any("BMW_Z4_11" in n and "2 other reused cars" in n for n in run.summary.notes)


def test_plain_display_is_ascii_and_moves_build_to_pack():
    stream = io.StringIO()
    r = install_display.PlainReporter(stream)
    r.stage("build", "running")
    r.stage("build", "running", "reusing cars from out\\build")
    r.event("plan", cars=["A"], skipped=[])
    r.event("convert", todo=["A"], reused=[], rebuilt={}, jobs=1, gentle=True)
    r.event("car_start", media="A", spool_id=1)
    r.event("car_done", media="A", report={"ok": True, "seconds": 5})
    r.event("merge", cars=1)
    assert r.states["build"][0] == "done" and r.states["pack"][0] == "running"
    r.note("✗ unicode → ascii", "error")
    text = stream.getvalue()
    text.encode("ascii")
    assert text.count("[build] Build cars...") == 1
    assert "done  A ok" in text and "out/gentle" in text and "merging 1 cars" in text


def test_display_says_why_cars_wait_for_the_job_pool():
    """#654: cars waiting on the job pool's RAM budget are named as such, not only "queued"."""
    from rich.console import Console

    stream = io.StringIO()
    r = install_display.PlainReporter(stream)
    r.event("plan", cars=["A", "B"], skipped=[])
    r.event("convert", todo=["A", "B"], reused=[], rebuilt={}, jobs=2)
    wait = "waiting for RAM: needs 3.2 GB; 4.0 GB available - 3.0 GB spare"
    r.event("pool_wait", text=wait, reason="ram")
    r.event("pool_wait", text=wait.replace("4.0", "4.1"), reason="ram")  # the figures move: said once
    assert stream.getvalue().count("job pool: waiting for RAM") == 1 and r.tracker.pool_wait.startswith("waiting")
    live = install_display.LiveReporter(Console(file=io.StringIO(), width=120, height=30, force_terminal=False))
    live.stage("build", "running")
    for event, data in (("plan", {"cars": ["A", "B"]}), ("convert", {"todo": ["A", "B"], "jobs": 2})):
        live.event(event, **data)
    live.event("pool_wait", text=wait, reason="ram")
    out = Console(file=io.StringIO(), width=120, height=30)
    out.print(live.render())
    assert "2 queued, 2 at a time" in out.file.getvalue() and wait in out.file.getvalue()
    live.event("pool_wait", text=None, reason=None)  # a car started within the budget
    assert live.tracker.pool_wait is None


def test_summary_lines_name_failures_logs_and_uninstall():
    s = install.Summary(
        elapsed=3725,
        build_dir=Path("out/build"),
        in_archive=3,
        built=1,
        reused=2,
        failed=[install.CarFailure("X_1", "extraction", "boom", "out/build/work/X_1.log")],
        archive_bytes=3 * install.GIB,
        game=Path("D:/game"),
        replaced=["Install\\dngvehicles.sp"],
        created=["plugins\\dsfcars.asi"],
        save_backup=Path("out/save-backups/1/savegames"),
        log=Path("out/logs/x.log"),
        installed=True,
    )
    text = "\n".join(install_display.summary_lines(s))
    assert "1:02:05" in text and "3 in the archive (1 built, 2 reused), 1 failed" in text
    assert "X_1: extraction" in text and "out/build/work/X_1.log" in text.replace("\\", "/")
    assert "3.00 GiB" in text and "dsff install --uninstall" in text and "save-backups" in text


def test_display_and_summary_for_no_archive_package_build():
    """#486: player builds pass --no-archive; display reports car packages rather than '? archive'."""
    from rich.console import Console

    with _tmp() as tmp:
        build = Path(tmp) / "build"
        build.mkdir()
        s = install.Summary(
            elapsed=125,
            build_dir=build,
            in_archive=3,
            built=1,
            reused=2,
            archive_bytes=None,
            packages_bytes=18 * install.MIB,
        )
        assert install_display.pack_done_detail(s) == "3 cars, 18 MiB packages, garage pictures, badges"
        assert "?" not in install_display.pack_done_detail(s)
        s_no_size = install.Summary(build_dir=build, in_archive=3, archive_bytes=None, packages_bytes=None)
        assert install_display.pack_done_detail(s_no_size) == "3 cars, packages, garage pictures, badges"
        s_arch = install.Summary(build_dir=build, in_archive=3, archive_bytes=3 * install.GIB)
        assert install_display.pack_done_detail(s_arch) == "3 cars, 3.00 GiB archive, garage pictures, badges"

        plain = "\n".join(install_display.summary_lines(s))
        assert "3 ready (1 built, 2 reused), 0 failed" in plain
        assert "Packages:" in plain and "18 MiB" in plain
        assert "in the archive" not in plain and "Archive:" not in plain

        buf = io.StringIO()
        live = install_display.LiveReporter(Console(file=buf, width=120, height=30, force_terminal=False))
        live.summary(s)
        rendered = buf.getvalue()
        assert "3 ready (1 built, 2 reused), 0 failed" in rendered
        assert "Packages" in rendered and "18 MiB" in rendered
        assert "in the archive" not in rendered

        stream = io.StringIO()
        rep = install_display.PlainReporter(stream)
        rep.event("pack_reused", source=str(build), cars=3)
        rep.event("packages", cars=3)
        out = stream.getvalue()
        assert "reusing its pack and garage pictures" in out
        assert "writing 3 car packages" in out


def test_staging_promote_and_read_report_with_plan_only_build():
    """#486: staging/promote, read_report, gui_problem and package_problem work with dngvehicles.plan.json (no dngvehicles.sp)."""
    with _tmp() as tmp:
        root = Path(tmp)
        dirs = install.BuildDirs.of(root / "build")
        _build(dirs.out, 1)
        _touch(dirs.staging / "dngvehicles.plan.json", b'{"vanilla": "v.sp", "cars": []}\n')
        _gui_build(dirs.staging, {1: "CAR_A_10"}, {1: "CAR_A_10"})
        (dirs.staging / "dngvehicles.json").write_text(
            json.dumps({"cars": [{"spool_id": 1, "media": "CAR_A_10", "game": "FH1"}]}),
            encoding="utf-8",
        )
        pkg_data = b"PK" + b"\0" * 4094
        _touch(dirs.staging / "packages" / "forza.fh1.CAR_A_10.dsfcar", pkg_data)
        _touch(
            dirs.staging / "batch-report.json",
            json.dumps(
                {
                    "archive_bytes": None,
                    "ok": [{"media": "CAR_A_10"}],
                    "failed": [],
                    "timings_s": {"packages": 1},
                }
            ).encode(),
        )

        promoted = install.promote(dirs)
        assert promoted == dirs.out
        assert (dirs.out / "dngvehicles.plan.json").is_file()
        assert not (dirs.out / "dngvehicles.sp").exists()
        assert install.gui_problem(dirs.out) is None
        assert install.package_problem(dirs.out) is None

        run = _run(_args("--build-only", out=dirs.out))
        run.read_report(dirs.out)
        assert run.summary.in_archive == 1
        assert run.summary.archive_bytes is None
        assert run.summary.packages_bytes == len(pkg_data)


# --- pinned downloads ------------------------------------------------------------------------------------


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_download_checks_the_hash():
    data = b"release asset"
    good = hashlib.sha256(data).hexdigest().upper()
    with _tmp() as tmp:
        target = Path(tmp) / "x" / "asset.zip"
        thirdparty.download("https://example/asset.zip", target, good, opener=lambda _url: Response(data))
        assert target.read_bytes() == data
        target.unlink()
        try:
            thirdparty.download("https://example/asset.zip", target, "0" * 64, opener=lambda _url: Response(data))
            raise AssertionError("no error")
        except thirdparty.DownloadError as error:
            assert "SHA-256" in str(error)
        assert not target.exists() and not target.with_name("asset.zip.part").exists()


def test_downloads_use_the_os_certificate_check():
    # Python's own check failed on a fresh Windows (GitHub's release host's root not in the store
    # yet, issue #95); truststore asks Windows, which fetches missing roots.
    import truststore

    seen = {}

    def urlopen(url, context=None, timeout=None):
        seen.update(url=url, context=context, timeout=timeout)
        return Response(b"")

    assert thirdparty.download.__defaults__[-1] is thirdparty.open_url
    assert thirdparty.fetch.__defaults__[-2] is thirdparty.open_url
    with mock.patch.object(thirdparty.urllib.request, "urlopen", urlopen):
        thirdparty.open_url("https://example/asset.zip")
    assert seen["url"] == "https://example/asset.zip"
    assert isinstance(seen["context"], truststore.SSLContext) and seen["timeout"]


def test_fetch_unpacks_a_pinned_zip_once():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("vgmstream-cli.exe", b"MZ")
        z.writestr("COPYING", b"license")
    data = buffer.getvalue()
    tool = thirdparty.Tool(
        "vgm", "r1", "https://example/vgm.zip", hashlib.sha256(data).hexdigest().upper(), "vgm", "vgmstream-cli.exe"
    )
    calls = []

    def opener(url):
        calls.append(url)
        return Response(data)

    with _tmp() as tmp, mock.patch.dict(thirdparty.TOOLS, {"vgm": tool}):
        root = Path(tmp)
        assert not thirdparty.ready("vgm", root, root)
        folder = thirdparty.fetch("vgm", root, root, opener=opener, log=lambda _t: None)
        assert (folder / "vgmstream-cli.exe").read_bytes() == b"MZ"
        assert json.loads((folder / "pinned.json").read_text())["version"] == "r1"
        assert thirdparty.ready("vgm", root, root)
        thirdparty.fetch("vgm", root, root, opener=opener, log=lambda _t: None)
        assert len(calls) == 1


def test_unpack_refuses_paths_outside_the_folder():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("../evil.txt", b"x")
    with _tmp() as tmp:
        archive = _touch(Path(tmp) / "a.zip", buffer.getvalue())
        try:
            thirdparty.unpack_zip(archive, Path(tmp) / "out")
            raise AssertionError("no error")
        except thirdparty.DownloadError:
            pass
        assert not (Path(tmp) / "evil.txt").exists()


def test_pinned_tools_have_versions_and_hashes():
    for tool in thirdparty.TOOLS.values():
        assert tool.url.startswith("https://github.com/") and tool.version in tool.url
        assert len(tool.sha256) == 64 and tool.sha256 == tool.sha256.upper()


# --- release zip ------------------------------------------------------------------------------------------


def test_package_takes_the_player_files_and_refuses_game_data():
    tracked = [
        *package.FILES,
        "src/dsfforza/__init__.py",
        "src/dsfforza/build/install.py",
        "tools/batches/all.txt",
        "tools/release/launcher.ps1",
        "tools/wsb/run-series.ps1",
        "research/batch.md",
        "tests/test_install.py",
        "tools/game/lua/dsfcars/garagetest.lua",
    ]
    files = package.select(tracked)
    assert "tools/install.ps1" in files and "src/dsfforza/build/install.py" in files and "install.cmd" in files
    assert not any(f.startswith(("tests/", "tools/wsb/")) for f in files)
    assert "research/batch.md" not in files and "research/forza-roster.tsv" in files
    assert "tools/game/lua/dsfcars/garagetest.lua" not in files
    for bad in ("src/dsfforza/x.iso", "tools/batches/dngvehicles.sp"):
        try:
            package.select([*tracked, bad])
            raise AssertionError(f"{bad} packaged")
        except SystemExit as error:
            assert bad in str(error)
    try:
        package.select([f for f in tracked if f != "uv.lock"])
        raise AssertionError("missing file not noticed")
    except SystemExit as error:
        assert "uv.lock" in str(error)


def test_paint_grade_lives_in_package_data_and_is_packaged():
    from dsfforza import REPO
    from dsfforza.build import builder_version
    from dsfforza.convert import paint
    from dsfforza.game import car_render

    expected = REPO / "src" / "dsfforza" / "data" / "paint_grade.json"
    assert expected == paint.GRADE_FIT and expected == car_render.GRADE_FIT
    assert expected.is_file()
    assert "src/dsfforza/data/paint_grade.json" in package.select(package.tracked())
    assert "tools/re" not in builder_version.DIRTY_PATHS


def test_build_only_log_requires_a_completed_build():
    from contextlib import redirect_stderr, redirect_stdout

    from dsfforza.build import report

    with _tmp() as tmp:
        root = Path(tmp)
        path = root / "install-20261220-100000.log"
        for error in (None, RuntimeError("conversion failed")):
            run = _run(_args("--build-only", out=root / "build"))
            with (
                mock.patch.object(run, "preflight", return_value="ready"),
                mock.patch.object(run, "prepare", return_value="ready"),
                mock.patch.object(run, "plugin_stage", return_value="ready"),
                mock.patch.object(run, "build", side_effect=error),
                path.open("w", encoding="utf-8") as log,
                redirect_stdout(log),
                redirect_stderr(log),
            ):
                install.log("dsff install --build-only")
                code = install.execute(run)
            outcome = report.log_run(path)["outcome"]
            if error:
                assert code == 1 and outcome.startswith("FAILED in build:")
            else:
                assert code == 0 and outcome == "finished"
                assert "installed_at" not in report.log_run(path)

        path.write_text(
            "[dsff install 10:00:00] dsff install --build-only\n[dsff install 10:00:01] stage plugin: done ready\n"
        )
        assert report.log_run(path)["outcome"] == "unfinished or interrupted"


def test_port_batch_argv():
    with _tmp() as tmp:
        root = Path(tmp)
        args = _args("--no-fm4-dlc", "--car", "AAA_X_01@fm4", "--verify-pack", out=root / "build")
        run = _run(args)
        run.isos, run.vanilla_archive = [root / "a.iso"], root / "v.sp"
        argv = run.port_batch_argv(root / "build.new", [root / "old"])
        assert argv == [
            *(
                "build",
                "--out",
                str(root / "build.new"),
                "--dsf",
                str(root / "v.sp"),
                "--gui",
                "--packages",
                "--no-archive",
            ),
            *(
                "--id-policy",
                "asi",
                "--root-limit",
                "3003",
                "--wide-glyphs",
                "--car-compression",
                "deflate",
                "--no-fm4-dlc",
            ),
            *("--car", "AAA_X_01@fm4", "--iso", str(root / "a.iso"), "--reuse", str(root / "old")),
            *("--jobs", "1", "--verify-reuse", "2", "--verify-mismatch", "rebuild", "--verify-pack"),
        ]
        # The default list unless --car names the cars; nothing reused: no reuse check.
        listed = _run(_args("--no-fm4-dlc", out=root / "build"))
        listed.isos, listed.vanilla_archive = [], root / "v.sp"
        argv = listed.port_batch_argv(root / "build.new", [])
        assert argv[argv.index("--list") + 1] == str(install.DEFAULT_LIST)
        assert argv[argv.index("--verify-reuse") + 1] == "0"
        assert "--no-archive" in argv
        assert "--verify-pack" not in argv
        # port_batch's own parser takes it
        parsed = port_batch.build_parser().parse_args(argv)
        assert not parsed.no_store
        listed.args.no_reuse = True
        fresh = port_batch.build_parser().parse_args(listed.port_batch_argv(root / "build.new", []))
        assert fresh.no_store and not fresh.reuse
        assert parsed.no_archive is True


# --- native accelerator (dsff_accel.dll) ----------------------------------------------------------


def test_accel_state_from_its_stamp():
    from dsfforza import _accel

    with _tmp() as tmp:
        dll = Path(tmp) / "dsff_accel.dll"
        assert install.accel_state(dll, "abc") == "missing"
        _touch(dll, b"MZ accel")
        assert install.accel_state(dll, "abc") == "unverified"
        assert install.accel_state(dll, "abc", abi_ok=False) == "invalid"
        stamp = {"sources": "abc", "sha256": install.sha256(dll), "abi": _accel.ABI_VERSION}
        install.accel_stamp_path(dll).write_text(json.dumps(stamp), encoding="utf-8")
        assert install.accel_state(dll, "abc") == "current"
        assert install.accel_state(dll, "abc", abi_ok=False) == "invalid"
        assert install.accel_state(dll, "changed sources") == "stale"
        dll.write_bytes(b"MZ another build")
        assert install.accel_state(dll, "abc") == "stale"
        stamp_old_abi = {"sources": "abc", "sha256": install.sha256(dll), "abi": _accel.ABI_VERSION - 1}
        install.accel_stamp_path(dll).write_text(json.dumps(stamp_old_abi), encoding="utf-8")
        assert install.accel_state(dll, "abc") == "invalid"
        install.accel_stamp_path(dll).write_text("[]", encoding="utf-8")
        assert install.accel_state(dll, "abc") == "invalid"


def test_accel_sources_digest_ignores_line_ends():
    with _tmp() as tmp:
        root = Path(tmp)
        _touch(root / "src" / "a.cpp", b"int a;\r\nint b;\r\n")
        _touch(root / "build.ps1", b"x")
        first = install.accel_sources_digest(root)
        (root / "src" / "a.cpp").write_bytes(b"int a;\nint b;\n")
        assert install.accel_sources_digest(root) == first
        (root / "src" / "a.cpp").write_bytes(b"int a;\nint c;\n")
        assert install.accel_sources_digest(root) != first


def test_install_preflight_checks_accel_without_building():
    from dsfforza import _accel

    # dsff install has no --no-accel flag and never auto-builds dsff_accel.dll.
    try:
        install.build_parser().parse_args(["--no-accel"])
        raise AssertionError("--no-accel should not exist on dsff install")
    except SystemExit:
        pass

    with _tmp() as tmp:
        root = Path(tmp)
        checkout = root / "checkout"
        (checkout / ".git").mkdir(parents=True)
        _touch(checkout / "tools" / "accel" / "src" / "a.cpp", b"int a;\n")
        _touch(checkout / "tools" / "accel" / "build.ps1", b"# b\n")
        dll = _touch(checkout / "out" / "accel" / "dsff_accel.dll", b"MZ dll")
        digest = install.accel_sources_digest(checkout / "tools" / "accel")
        install.accel_stamp_path(dll).write_text(
            json.dumps({"sources": digest, "sha256": install.sha256(dll), "abi": _accel.ABI_VERSION}),
            encoding="utf-8",
        )
        release = root / "release"
        _touch(release / "VERSION", b"v1.0.0 deadbeef\n")

        def _check(repo: Path, st: _accel.AccelStatus):
            stream = io.StringIO()
            run = install.Run(_args("--build-only", out=root / "build"), install_display.PlainReporter(stream))
            with (
                mock.patch.object(_accel, "status", return_value=st),
                mock.patch.object(install.subprocess, "run", side_effect=AssertionError("must not auto-build")),
            ):
                info = run.check_accel(repo)
            return info, stream.getvalue(), run.summary.notes

        # 1. Loaded & current in checkout -> info only, no warnings.
        loaded = _accel.AccelStatus(state="loaded", path=dll, abi=_accel.ABI_VERSION)
        info, out, notes = _check(checkout, loaded)
        assert info == [f"accel ABI v{_accel.ABI_VERSION}"] and out == "" and notes == []

        # 2. Loaded & stale in checkout -> warns to rebuild with build.ps1, never invokes build.ps1.
        (checkout / "tools" / "accel" / "src" / "a.cpp").write_bytes(b"int a = 2;\n")
        info, out, notes = _check(checkout, loaded)
        assert "stale" in info[0] and "warning:" in out and "build.ps1" in out
        assert len(notes) == 1 and "stale" in notes[0]

        # 3. Missing / ABI-mismatched / load-error in checkout -> warns with build.ps1.
        for bad in (
            _accel.AccelStatus(state="missing", detail="not found at out\\accel\\dsff_accel.dll"),
            _accel.AccelStatus(
                state="abi-mismatch", path=dll, abi=_accel.ABI_VERSION - 1, detail="ABI version mismatch"
            ),
            _accel.AccelStatus(state="load-error", path=dll, detail="OSError: bad image"),
        ):
            info, out, notes = _check(checkout, bad)
            assert info == [] and "warning:" in out and "build.ps1" in out and "5x slower" in out
            assert len(notes) == 1 and "build.ps1" in notes[0]

        # 4. Missing in release copy -> warns about antivirus quarantine / re-extracting release zip (not build.ps1).
        missing_rel = _accel.AccelStatus(state="missing", detail="not found at plugin\\dsff_accel.dll")
        info, out, notes = _check(release, missing_rel)
        assert info == [] and "warning:" in out and "quarantine" in out and "build.ps1" not in out
        assert len(notes) == 1 and "plugin" in notes[0] and "dsff_accel.dll" in notes[0]

        # 5. Corrupted DLL hash in release copy stamp -> warns about integrity check (not build.ps1).
        rel_dll = _touch(release / "plugin" / "dsff_accel.dll", b"MZ release")
        install.accel_stamp_path(rel_dll).write_text(
            json.dumps({"sha256": "0" * 64, "abi": _accel.ABI_VERSION}),
            encoding="utf-8",
        )
        loaded_rel = _accel.AccelStatus(state="loaded", path=rel_dll, abi=_accel.ABI_VERSION)
        info, out, notes = _check(release, loaded_rel)
        assert "stale" in info[0] and "warning:" in out and "integrity check" in out and "build.ps1" not in out
        assert len(notes) == 1 and "SHA-256" in notes[0]

        # 6. Disabled via DSFFORZA_NO_ACCEL=1 -> no warning.
        disabled = _accel.AccelStatus(state="disabled", detail="DSFFORZA_NO_ACCEL=1")
        info, out, notes = _check(checkout, disabled)
        assert info == [] and out == "" and notes == []


def test_install_main_sets_idle_priority():
    with _tmp() as tmp:
        calls = []
        with (
            mock.patch.object(install.gentle, "set_idle", side_effect=lambda: calls.append("idle")),
            mock.patch.object(install.gentle, "apply", side_effect=lambda: calls.append("apply")),
            mock.patch.object(install, "execute", return_value=0),
        ):
            rc = install.main(["--build-only", "--plain", "--out", str(Path(tmp) / "b"), "--log", str(Path(tmp) / "l")])
        assert rc == 0 and calls == ["idle", "apply"]


def test_package_requires_valid_accel_unless_no_accel():
    from dsfforza import _accel

    with _tmp() as tmp:
        root = Path(tmp)
        asi = _touch(root / "out" / "asi" / "dsfcars.asi", b"MZ asi")
        _touch(root / "tools" / "asi" / "dsfcars.ini", b"[archive]\n")
        _touch(root / "tools" / "accel" / "src" / "a.cpp", b"int a;\n")
        _touch(root / "tools" / "accel" / "build.ps1", b"# b\n")
        tracked = [*package.FILES]
        for rel_file in tracked:
            _touch(root / rel_file, b"ok")
        out_dir = root / "dist"

        # 1. Missing accel DLL without --no-accel fails cleanly.
        with mock.patch.object(package, "commit", return_value="deadbeef"):
            try:
                package.build_zip(asi, "v1.0.0", out_dir, repo=root, files=tracked)
                raise AssertionError("expected SystemExit")
            except SystemExit as err:
                assert "--no-accel" in str(err)

        # 2. --no-accel omits plugin/dsff_accel.dll and warns on stderr.
        err_buf = io.StringIO()
        with mock.patch.object(package, "commit", return_value="deadbeef"), mock.patch("sys.stderr", err_buf):
            zpath = package.build_zip(asi, "v1.0.0", out_dir, repo=root, files=tracked, no_accel=True)
        assert "WARNING:" in err_buf.getvalue()
        with zipfile.ZipFile(zpath) as z:
            assert "driversf-forza-v1.0.0/plugin/dsff_accel.dll" not in z.namelist()

        # 3. Missing stamp, truncated/non-dict stamp, bad hash, stale sources, and non-Windows host all fail cleanly.
        dll = _touch(root / "out" / "accel" / "dsff_accel.dll", b"MZ dll")
        ok_probe = _accel.AccelStatus(state="loaded", path=dll, abi=_accel.ABI_VERSION)
        digest = install.accel_sources_digest(root / "tools" / "accel")

        # 3a. Missing dsff_accel.build.json must fail (never synthesize a stamp).
        with (
            mock.patch.object(package, "commit", return_value="deadbeef"),
            mock.patch.object(_accel, "probe_dll", return_value=ok_probe),
        ):
            try:
                package.build_zip(asi, "v1.0.0", out_dir, repo=root, files=tracked)
                raise AssertionError("expected SystemExit for missing stamp")
            except SystemExit as err:
                assert "unverified" in str(err)

        # 3b. Truncated JSON, non-dict JSON ([]), wrong DLL SHA-256, and stale sources all fail.
        for bad_stamp, needle in (
            ("{truncated", "invalid"),
            ("[]", "invalid"),
            (json.dumps({"sources": digest, "sha256": "0" * 64, "abi": _accel.ABI_VERSION}), "stale"),
            (json.dumps({"sources": "old", "sha256": install.sha256(dll), "abi": _accel.ABI_VERSION}), "stale"),
        ):
            install.accel_stamp_path(dll).write_text(bad_stamp, encoding="utf-8")
            with (
                mock.patch.object(package, "commit", return_value="deadbeef"),
                mock.patch.object(_accel, "probe_dll", return_value=ok_probe),
            ):
                try:
                    package.build_zip(asi, "v1.0.0", out_dir, repo=root, files=tracked)
                    raise AssertionError(f"expected SystemExit for {bad_stamp!r}")
                except SystemExit as err:
                    assert needle in str(err), str(err)

        # 3c. Simulated non-Windows host (wrong-arch) fails unless --no-accel is passed.
        install.accel_stamp_path(dll).write_text(
            json.dumps({"sources": digest, "sha256": install.sha256(dll), "abi": _accel.ABI_VERSION}),
            encoding="utf-8",
        )
        wrong_arch = _accel.AccelStatus(state="wrong-arch", path=dll, detail="requires 64-bit Windows")
        with (
            mock.patch.object(package, "commit", return_value="deadbeef"),
            mock.patch.object(_accel, "probe_dll", return_value=wrong_arch),
        ):
            try:
                package.build_zip(asi, "v1.0.0", out_dir, repo=root, files=tracked)
                raise AssertionError("expected SystemExit on non-Windows host")
            except SystemExit as err:
                assert "wrong-arch" in str(err) and "--no-accel" in str(err)

        # 4. Valid current accel DLL is bundled with dsff_accel.build.json.
        with (
            mock.patch.object(package, "commit", return_value="deadbeef"),
            mock.patch.object(_accel, "probe_dll", return_value=ok_probe),
        ):
            zpath2 = package.build_zip(asi, "v1.0.1", out_dir, repo=root, files=tracked)
        with zipfile.ZipFile(zpath2) as z:
            names = set(z.namelist())
            assert "driversf-forza-v1.0.1/plugin/dsff_accel.dll" in names
            assert "driversf-forza-v1.0.1/plugin/dsff_accel.build.json" in names
            assert "driversf-forza-v1.0.1/plugin/LICENSE.zstd" in names
            assert "driversf-forza-v1.0.1/tools/asi/src/LICENSE.zstd" in names
            stamp = json.loads(z.read("driversf-forza-v1.0.1/plugin/dsff_accel.build.json"))
            assert stamp["abi"] == _accel.ABI_VERSION and stamp["sources"] == digest
