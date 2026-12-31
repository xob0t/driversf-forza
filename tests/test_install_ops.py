"""Unit tests for src/dsfforza/build/install_ops.py and in-process integration with install.py.

Covers install, idempotent reinstall, status, uninstall + backup restore, legacy dsfforza
migration, dry-run, failure rollback, hook/loader unpacking, leftover backups, and verifying
that `dsff install` runs install_ops in-process without spawning PowerShell.

uv run python -m tests test_install_ops
"""

from __future__ import annotations

import io
import json
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests.test_car_manager import archive
from tests.test_dsfcar import car_sp, dds, manifest, png

from dsfforza import REPO
from dsfforza.build import car_manager, dsfcar, install, install_display, install_ops

LUA = Path("Common") / "UserLuaScripts"
OLD_BOOTSTRAP = (
    b"-- dsfforza player bootstrap: registers the added Forza cars with the game.\n"
    b'local Bootstrapper = {}\nfunction Bootstrapper.Launch() user_open("dsfforza\\\\register.lua") end\n'
    b"return Bootstrapper\n"
)


def test_game_running_matches_the_game_directory_not_a_name_prefix():
    with tempfile.TemporaryDirectory() as tmp:
        game = Path(tmp) / "DSF"
        sibling = game.with_name("DSF Test")
        assert not install_ops.game_running(game, lambda _: [])
        assert not install_ops.game_running(game, lambda _: [sibling / "Driver.exe"])
        assert install_ops.game_running(game, lambda _: [game / "Driver.exe"])
        assert install_ops.game_running(game, lambda _: [None])


def _tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): install_ops.sha256(p) for p in sorted(root.rglob("*")) if p.is_file()}


def _valid_pe_exe(path: Path) -> None:
    data = bytearray(1024)
    data[0:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", data, 0x80 + 6, 1)
    struct.pack_into("<I", data, 0x80 + 8, install.EXE_TIMESTAMP)
    struct.pack_into("<H", data, 0x80 + 20, 0xE0)
    struct.pack_into("<I", data, 0x80 + 24 + 56, install.EXE_IMAGE_SIZE)
    section = 0x80 + 24 + 0xE0
    name, va, size = install.EXE_TEXT
    data[section : section + 8] = name.encode().ljust(8, b"\0")
    struct.pack_into("<II", data, section + 8, size, va)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(data))


class InstallOpsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dsff-ops-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.game = self.tmp / "game"
        _valid_pe_exe(self.game / "Driver.exe")
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 4, 62])
        (self.game / "Install" / "gui.sp").write_bytes(b"vanilla gui.sp")
        self.vanilla = _tree(self.game)
        self.build = self._make_build(["CAR_A_10", "CAR_B_10"])
        self.asi = self._make_plugin()
        self.hook_dir = self._make_hook_dir()
        self.loader_zip = self._make_loader_zip()

    def test_preflight_keeps_pre_rename_merged_ids_when_low_range_is_full(self):
        ported = self.game / LUA / "dsfforza" / "ported.lua"
        ported.parent.mkdir(parents=True)
        ported.write_text(
            'return {cars = {[40] = {media = "CAR_A_10", game = "FH1"}, [41] = {media = "CAR_B_10", game = "FH1"}}}',
            encoding="utf-8",
        )
        archive(self.game / car_manager.ARCHIVE, list(range(1, 1000)))
        before = _tree(self.game)
        files = sorted((self.build / "packages").glob("*.dsfcar"))
        # The old plugin can keep both merged IDs but cannot allocate 1000.
        install_ops._check_install_ids(self.game, files, self.asi)
        self.assertEqual(_tree(self.game), before)
        with self.assertRaisesRegex(install_ops.InstallError, "archive.roster_2k"):
            install_ops._check_install_ids(self.game, [*files, Path("forza.fh1.NEW.dsfcar")], self.asi)

    def test_preflight_does_not_cache_ids_of_a_merged_archive_being_replaced(self):
        # A sector-padded merged archive can have the same size and timestamp
        # as the original restored between preflight and manager allocation.
        path = self.game / car_manager.ARCHIVE
        archive(path, [1, 2, 4, 62, 40, 3])
        stamp = path.stat()
        install_ops._check_install_ids(self.game, sorted((self.build / "packages").glob("*.dsfcar")), self.asi)
        archive(path, [1, 2, 4, 62])
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(path.stat().st_size, stamp.st_size)
        self.assertEqual(car_manager.archive_ids(path), {1, 2, 4, 62})

    def _make_build(self, media: list[str], *, folder: str = "build") -> Path:
        build = self.tmp / folder
        (build / "packages").mkdir(parents=True)
        cars = []
        for idx, name in enumerate(media):
            key = dsfcar.key_of("FH1", name)
            car_manifest = manifest(key=key)
            car_manifest["source"] = {"pipeline": "test", "game": "FH1", "media": name}
            sp = car_sp(self.tmp / f"{name}.sp")
            images = {dsfcar.PICTURE: dds(), dsfcar.BADGE: png(58, 58), dsfcar.PLATE: png(98, 34)}
            dsfcar.write(build / "packages" / f"{key}{dsfcar.SUFFIX}", car_manifest, sp, images)
            # Include keys differing only in case (glassLR / glasslR) as real dngvehicles.json has.
            cars.append({"media": name, "game": "FH1", "spool_id": 700 + idx, "parts": {"glassLR": 1, "glasslR": 2}})
        (build / "dngvehicles.json").write_text(json.dumps({"cars": cars}), encoding="utf-8")
        (build / "batch-report.json").write_text(json.dumps({"timings_s": {"packages": len(cars)}}), encoding="utf-8")
        return build

    def _make_plugin(self, caps: bytes = b"archive.packages archive.ids lua.packages") -> Path:
        plugin = self.tmp / f"plugin-{abs(hash(caps)) & 0xFFFF:04x}"
        plugin.mkdir(exist_ok=True)
        asi = plugin / "dsfcars.asi"
        asi.write_bytes(b"plugin\0" + car_manager.CAPABILITIES_MARKER + caps + b"\0")
        (plugin / "dsfcars.ini").write_text("[archive]\npackages=0\n", encoding="utf-8")
        return asi

    def _make_hook_dir(self) -> Path:
        hook = self.tmp / "hook"
        (hook / "plugins" / "DriverNGHook").mkdir(parents=True)
        (hook / "plugins" / "DriverNGHook.asi").write_bytes(b"MZ hook")
        (hook / "plugins" / "DriverNGHook" / "init.lua").write_text("-- hook\n", encoding="utf-8")
        return hook

    def _make_loader_zip(self) -> Path:
        zpath = self.tmp / "asi-loader.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("dinput8.dll", b"MZ....InitializeASI....")
        return zpath

    def _opts(self, **overrides) -> install_ops.InstallOptions:
        base = {
            "game": self.game,
            "build": self.build,
            "asi_path": self.asi,
            "skip_hook": True,
            "check_running": False,
        }
        base.update(overrides)
        return install_ops.InstallOptions(**base)

    def _ids(self) -> dict[str, int]:
        state = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text(encoding="utf-8"))
        return {k[len("forza.fh1.") :]: c["id"] for k, c in state["cars"].items()}

    def test_compresses_only_staged_payloads_after_preflight(self):
        install_ops.install_build(self._opts(), log=lambda _: None)
        before = _tree(self.game)
        opts = self._opts(force=True, compress_cars=True)
        with (
            mock.patch.object(install_ops, "_compact_tool", side_effect=install_ops.InstallError("no compression")),
            self.assertRaisesRegex(install_ops.InstallError, "no compression"),
        ):
            install_ops.install_build(opts, log=lambda _: None)
        self.assertEqual(_tree(self.game), before)
        with (
            mock.patch.object(install_ops, "_compact_tool", return_value=Path("compact.exe")),
            mock.patch.object(install_ops, "_compress_car") as compress,
        ):
            install_ops.install_build(opts, log=lambda _: None)
        self.assertEqual(compress.call_count, 2)
        for call in compress.call_args_list:
            path = call.args[1]
            self.assertEqual(path.name, "car.sp")
            self.assertTrue(path.parent.name.startswith(".stage-"))
            self.assertTrue(path.parent.parent.samefile(self.game / car_manager.CARS_DIR))

    def test_explicit_roster_ids_preflight_and_restore(self):
        install_ops.install_build(self._opts(), log=lambda _: None)
        before = _tree(self.game)
        old = self._ids()
        path = self.tmp / "ids.json"
        a, b = "forza.fh1.CAR_A_10", "forza.fh1.CAR_B_10"

        def apply(values, *, force=True, dry=False):
            path.write_text(json.dumps(values), encoding="utf-8")
            install_ops.install_build(self._opts(force=force, roster_ids=path, dry_run=dry), log=lambda _: None)

        target = {a: 501, b: 500, "forza.fm4.RETIRED_01": 502}
        with self.assertRaisesRegex(install_ops.InstallError, "requires --force"):
            apply(target, force=False)
        for bad in [
            {a: 501},
            {a: 501, b: 501},
            {a: 1, b: 501},
            {a: True, b: 501},
            {a: 501, b: 1000},
            {a: 501, a.lower(): 502, b: 500},
        ]:
            with self.assertRaises(install_ops.InstallError):
                apply(bad)
        apply(target, dry=True)
        self.assertEqual(_tree(self.game), before)
        apply(target)
        self.assertEqual(self._ids(), {"CAR_A_10": 501, "CAR_B_10": 500})
        state = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text(encoding="utf-8"))
        self.assertEqual(state["ids"], target)
        apply({"forza.fh1." + k: v for k, v in old.items()})
        self.assertEqual(self._ids(), old)

    def test_replace_high_id_map_and_restore_with_older_plugin(self):
        keys = ["forza.fh1.CAR_A_10", "forza.fh1.CAR_B_10"]
        ids = self.tmp / "extended.json"
        ids.write_text(json.dumps(dict(zip(keys, [1000, 2200], strict=True))), encoding="utf-8")
        before = _tree(self.game)
        with self.assertRaisesRegex(install_ops.InstallError, "archive.roster_2k"):
            install_ops.install_build(self._opts(force=True, roster_ids=ids), log=lambda _: None)
        self.assertEqual(_tree(self.game), before)
        extended = self._make_plugin(b"archive.packages archive.ids lua.packages archive.roster_2k")
        install_ops.install_build(self._opts(force=True, asi_path=extended, roster_ids=ids), log=lambda _: None)
        self.assertEqual(self._ids(), {"CAR_A_10": 1000, "CAR_B_10": 2200})
        ids.write_text(json.dumps(dict(zip(keys, [500, 501], strict=True))), encoding="utf-8")
        install_ops.install_build(self._opts(force=True, roster_ids=ids), log=lambda _: None)
        self.assertEqual(self._ids(), {"CAR_A_10": 500, "CAR_B_10": 501})

    def test_extended_ids_checked_before_replacement(self):
        state = self.game / car_manager.CARS_DIR / car_manager.STATE
        state.parent.mkdir(parents=True)
        high = {"forza.fh1.CAR_A_10": 2200}
        full = {f"old.{i}": i for i in car_manager.id_order()}
        for ids, message in [
            (high, "archive.roster_2k"),
            ({k: v for k, v in full.items() if v <= dsfcar.MAX_BASE_ID}, "archive.roster_2k"),
            (full, "No free model ID"),
        ]:
            with self.subTest(message=message, count=len(ids)):
                state.write_text(json.dumps({"format": 1, "cars": {}, "ids": ids}), encoding="utf-8")
                before = _tree(self.game)
                with self.assertRaisesRegex(install_ops.InstallError, message):
                    install_ops.install_build(self._opts(force=True), log=lambda _: None)
                self.assertEqual(_tree(self.game), before)

    def test_install_status_and_uninstall_with_foreign_bootstrap_and_hook(self):
        foreign_bootstrap = self.game / LUA / "bootstrap.lua"
        foreign_bootstrap.parent.mkdir(parents=True, exist_ok=True)
        foreign_bootstrap.write_bytes(b"-- another mod's bootstrap\n")
        before = _tree(self.game)

        # Without --force, foreign bootstrap is refused and nothing changes.
        with self.assertRaises(install_ops.InstallError) as ctx:
            install_ops.install_build(self._opts(), log=lambda _: None)
        self.assertIn("bootstrap.lua belongs to another mod", str(ctx.exception))
        self.assertEqual(_tree(self.game), before)

        # With --force, hook dir + loader zip + write_profile install cleanly and chain bootstrap.
        logs: list[str] = []
        record = install_ops.install_build(
            self._opts(
                skip_hook=False,
                hook_archive=self.hook_dir,
                asi_loader=self.loader_zip,
                write_profile=True,
                force=True,
            ),
            vc_check=lambda: True,
            log=logs.append,
        )
        self.assertIsNotNone(record)
        self.assertEqual(record["state"], "installed")
        self.assertTrue((self.game / "dinput8.dll").is_file())
        self.assertTrue((self.game / "plugins" / "DriverNGHook.asi").is_file())
        self.assertTrue((self.game / "plugins" / "DriverNGHook" / "init.lua").is_file())
        self.assertEqual(
            (self.game / LUA / "dsfcars" / "chained-bootstrap.lua").read_bytes(), b"-- another mod's bootstrap\n"
        )
        self.assertIn("writeProfile = true", (self.game / LUA / "dsfcars" / "config.lua").read_text(encoding="utf-8"))
        self.assertEqual(self._ids(), {"CAR_A_10": 3, "CAR_B_10": 5})

        # Status reports installed files, ASI loader and VC++ runtime.
        status_lines: list[str] = []
        install_ops.show_status(self.game, vc_check=lambda: True, log=status_lines.append)
        status_text = "\n".join(status_lines)
        self.assertIn("2 car packages", status_text)
        self.assertIn("ASI loader: dinput8.dll", status_text)
        self.assertIn("VC++ x86 runtime: present", status_text)
        self.assertIn("as installed", status_text)

        # Uninstall restores the foreign bootstrap and removes everything else except manager.json.
        (self.game / "plugins" / "dsfcars.log").write_text("log", encoding="utf-8")
        install_ops.uninstall_game(self.game, check_running=False, log=lambda _: None)
        after = _tree(self.game)
        self.assertTrue(after.pop(str(car_manager.CARS_DIR / car_manager.STATE)))
        self.assertEqual(after, before)
        self.assertFalse((self.game / install_ops.BACKUP_DIR).exists())

    def test_idempotent_reinstall_keeps_ids_and_keep_backup_flag(self):
        install_ops.install_build(self._opts(), log=lambda _: None)
        ids = self._ids()

        with self.assertRaises(install_ops.InstallError) as ctx:
            install_ops.install_build(self._opts(), log=lambda _: None)
        self.assertIn("already installed", str(ctx.exception))

        install_ops.install_build(self._opts(force=True), log=lambda _: None)
        self.assertEqual(self._ids(), ids)

        install_ops.uninstall_game(self.game, keep_backup=True, check_running=False, log=lambda _: None)
        backup_manifest = install_ops.read_manifest(self.game)
        self.assertIsNotNone(backup_manifest)
        self.assertEqual(backup_manifest["state"], "uninstalled")
        self.assertTrue((self.game / install_ops.BACKUP_DIR).is_dir())

    def test_dry_run_changes_nothing(self):
        before = _tree(self.game)
        lines: list[str] = []
        result = install_ops.install_build(self._opts(dry_run=True), log=lines.append)
        self.assertIsNone(result)
        self.assertTrue(any("[dry-run]" in line for line in lines))
        self.assertEqual(_tree(self.game), before)

        install_ops.install_build(self._opts(), log=lambda _: None)
        installed_tree = _tree(self.game)
        u_lines: list[str] = []
        install_ops.uninstall_game(self.game, dry_run=True, check_running=False, log=u_lines.append)
        self.assertTrue(any("[dry-run]" in line for line in u_lines))
        self.assertEqual(_tree(self.game), installed_tree)

    def test_failure_rollback_restores_replaced_files_and_removes_partial_files(self):
        foreign_bootstrap = self.game / LUA / "bootstrap.lua"
        foreign_bootstrap.parent.mkdir(parents=True, exist_ok=True)
        foreign_bootstrap.write_bytes(b"-- original user mod\n")
        before = _tree(self.game)

        with (
            mock.patch.object(
                install_ops,
                "_install_car_packages",
                side_effect=install_ops.InstallError("simulated package failure"),
            ),
            self.assertRaises(install_ops.InstallError) as ctx,
        ):
            install_ops.install_build(self._opts(force=True, write_profile=True), log=lambda _: None)

        self.assertIn("simulated package failure", str(ctx.exception))
        # Replaced foreign bootstrap restored, created files removed, backup folder cleaned up, no manager.json created.
        self.assertEqual(_tree(self.game), before)
        self.assertFalse((self.game / install_ops.BACKUP_DIR).exists())
        self.assertFalse((self.game / "dsfcars").exists())

    def test_migrate_legacy_install_and_dry_run(self):
        install_ops.install_build(self._opts(), log=lambda _: None)
        ids = self._ids()
        # Age to pre-rename dsfforza layout.
        (self.game / "dsfcars-backup").rename(self.game / "dsfforza-backup")
        (self.game / "dsfcars").rename(self.game / "dsfforza")
        (self.game / LUA / "dsfcars").rename(self.game / LUA / "dsfforza")
        for ext in ("asi", "ini"):
            (self.game / "plugins" / f"dsfcars.{ext}").rename(self.game / "plugins" / f"dsfforza.{ext}")
        (self.game / "plugins" / "dsfforza.log").write_text("old log", encoding="utf-8")
        (self.game / LUA / "bootstrap.lua").write_bytes(OLD_BOOTSTRAP)
        cars_txt = self.game / "dsfforza" / "cars" / car_manager.LIST
        cars_txt.write_text(cars_txt.read_text(encoding="utf-8").replace("dsfcars\\", "dsfforza\\"), encoding="utf-8")
        mpath = self.game / "dsfforza-backup" / "install.json"
        rec = json.loads(mpath.read_text(encoding="utf-8-sig"))
        for e in rec["entries"]:
            e["path"] = e["path"].replace("dsfcars", "dsfforza")
            if e["path"].endswith("bootstrap.lua"):
                e["installed_sha256"] = install_ops.sha256(self.game / LUA / "bootstrap.lua")
        for key in ("runtime_files", "created_dirs"):
            rec[key] = [p.replace("dsfcars", "dsfforza") for p in rec[key]]
        mpath.write_text(json.dumps(rec, indent=1), encoding="utf-8")

        aged_tree = _tree(self.game)
        dry_lines: list[str] = []
        install_ops.migrate_command(
            self.game, asi_path=self.asi, dry_run=True, check_running=False, log=dry_lines.append
        )
        self.assertTrue(any("[dry-run]" in line for line in dry_lines))
        self.assertEqual(_tree(self.game), aged_tree)

        mig_lines: list[str] = []
        install_ops.migrate_command(self.game, asi_path=self.asi, check_running=False, log=mig_lines.append)
        self.assertTrue(any("migrated" in line for line in mig_lines))
        self.assertEqual(self._ids(), ids)
        self.assertEqual(car_manager.old_layout(self.game), [])
        self.assertEqual(install_ops.read_manifest(self.game)["migration"], "done")

    def test_leftover_backup_resolution(self):
        gui = self.game / "Install" / "gui.sp"
        vanilla_bytes = b"vanilla gui"
        gui_vanilla_sha = install_ops.sha256(gui)
        gui.write_bytes(b"modified gui")
        backup_gui = self.game / install_ops.BACKUP_DIR / "Install" / "gui.sp"
        backup_gui.parent.mkdir(parents=True, exist_ok=True)
        backup_gui.write_bytes(vanilla_bytes)
        fake_vanilla = install_ops.sha256(backup_gui)
        self.assertNotEqual(gui_vanilla_sha, fake_vanilla)

        with mock.patch.dict(install_ops.VANILLA_HASHES, {"Install\\gui.sp": fake_vanilla}):
            with self.assertRaises(install_ops.InstallError):
                install_ops.resolve_leftover_backup(self.game, force=False, log=lambda _: None)
            install_ops.resolve_leftover_backup(self.game, force=True, log=lambda _: None)
        self.assertEqual(gui.read_bytes(), vanilla_bytes)

    def test_dsff_install_runs_in_process_without_powershell(self):
        """Stage 6 and --status/--uninstall in install.py never spawn powershell.exe."""
        args = install.build_parser().parse_args(
            [
                "--install-only",
                "--game",
                str(self.game),
                "--build",
                str(self.build),
                "--asi",
                str(self.asi),
                "--skip-hook",
                "--no-save-backup",
                "--out",
                str(self.tmp / "out"),
            ]
        )
        probes = install.Probes(
            running=lambda _g: False, vc_runtime=lambda: True, free=lambda _p: 1 << 50, loader=lambda _g: "dinput8.dll"
        )
        run = install.Run(args, install_display.PlainReporter(io.StringIO()), probes)
        run.game = self.game
        run.plugin = self.asi
        run.summary.log = self.tmp / "install.log"

        with mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess.run must not be called")):
            with mock.patch("sys.stdout", io.StringIO()):
                detail = run.install()
            self.assertIn("2 cars into", detail)
            self.assertTrue(run.summary.installed)
            self.assertIn("plugins\\dsfcars.asi", run.summary.created)

            status_args = install.build_parser().parse_args(["--status", "--game", str(self.game)])
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                self.assertEqual(install.passthrough(status_args), 0)
            self.assertIn("2 car packages", out.getvalue())

            uninstall_args = install.build_parser().parse_args(["--uninstall", "--game", str(self.game)])
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(install.passthrough(uninstall_args), 0)

        after = _tree(self.game)
        self.assertTrue(after.pop(str(car_manager.CARS_DIR / car_manager.STATE)))
        self.assertEqual(after, self.vanilla)

    def test_loader_zip_without_dinput8_raises_and_cleans_temp(self):
        bad_zip = self.tmp / "empty.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("readme.txt", b"hi")
        with self.assertRaises(install_ops.InstallError) as ctx:
            install_ops.get_asi_loader_dll(bad_zip, download=False, repo=REPO)
        self.assertIn("no dinput8.dll", str(ctx.exception))

    def test_corrupt_manifest_refuses_install_and_preserves_backup(self):
        # Simulate a damaged install.json alongside an existing backup of another mod's bootstrap.lua.
        backup_boot = self.game / install_ops.BACKUP_DIR / "scripts" / "bootstrap.lua"
        backup_boot.parent.mkdir(parents=True, exist_ok=True)
        backup_boot.write_text("-- original foreign bootstrap\n", encoding="utf-8")
        mpath = install_ops.manifest_path(self.game)
        mpath.write_text("{damaged json", encoding="utf-8")
        with self.assertRaises(install_ops.InstallError) as ctx:
            install_ops.install_build(self._opts(), vc_check=lambda: True, loader_check=lambda _g: "dinput8.dll")
        self.assertIn("unreadable", str(ctx.exception))
        self.assertEqual(backup_boot.read_text(encoding="utf-8"), "-- original foreign bootstrap\n")

    def test_ps1_shim_handles_spaces_and_trailing_backslash(self):
        spaced = self.tmp / "Driver San Francisco"
        shutil.copytree(self.game, spaced)
        game_with_slash = str(spaced) + "\\"
        build_with_slash = str(self.build) + "\\"
        script = REPO / "tools" / "install.ps1"
        res = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "-GamePath",
                game_with_slash,
                "-Build",
                build_with_slash,
                "-AsiPath",
                str(self.asi),
                "-SkipHook",
                "-DryRun",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertIn("would install", res.stdout)

    def test_lua_bootstrap_install_skips_drivernghook_and_vc_redist(self):
        asi_boot = self._make_plugin(b"archive.packages archive.ids lua.packages lua.bootstrap")
        logs: list[str] = []
        record = install_ops.install_build(
            self._opts(
                asi_path=asi_boot,
                skip_hook=False,
                asi_loader=self.loader_zip,
                download=False,
            ),
            vc_check=lambda: False,
            log=logs.append,
        )
        self.assertIsNotNone(record)
        self.assertEqual(record["state"], "installed")
        self.assertTrue((self.game / "dinput8.dll").is_file())
        self.assertTrue((self.game / "plugins" / "dsfcars.asi").is_file())
        self.assertFalse((self.game / "plugins" / "DriverNGHook.asi").exists())
        self.assertFalse((self.game / "plugins" / "DriverNGHook").exists())
        self.assertFalse(any("WARNING" in line for line in logs), logs)

        status_lines: list[str] = []
        install_ops.show_status(self.game, vc_check=lambda: False, log=status_lines.append)
        status_text = "\n".join(status_lines)
        self.assertIn("built-in Lua bootstrap", status_text)
        self.assertIn("VC++ x86 runtime: not installed (not needed)", status_text)

    def test_lua_bootstrap_upgrade_removes_our_old_drivernghook(self):
        # First install with an older plugin (no lua.bootstrap): installs our DriverNGHook.asi + scripts.
        install_ops.install_build(
            self._opts(
                skip_hook=False,
                hook_archive=self.hook_dir,
                asi_loader=self.loader_zip,
            ),
            vc_check=lambda: True,
            log=lambda _: None,
        )
        self.assertTrue((self.game / "plugins" / "DriverNGHook.asi").is_file())
        self.assertTrue((self.game / "plugins" / "DriverNGHook" / "init.lua").is_file())

        # Upgrade with a lua.bootstrap plugin (even without VC++ x86): removes our old DriverNGHook cleanly.
        asi_boot = self._make_plugin(b"archive.packages archive.ids lua.packages lua.bootstrap")
        logs: list[str] = []
        install_ops.install_build(
            self._opts(
                asi_path=asi_boot,
                skip_hook=False,
                asi_loader=self.loader_zip,
                force=True,
            ),
            vc_check=lambda: False,
            log=logs.append,
        )
        self.assertFalse((self.game / "plugins" / "DriverNGHook.asi").exists())
        self.assertFalse((self.game / "plugins" / "DriverNGHook").exists())
        self.assertTrue((self.game / "dinput8.dll").is_file())
        self.assertTrue((self.game / "plugins" / "dsfcars.asi").is_file())
        self.assertFalse(any("WARNING" in line for line in logs), logs)

    def test_lua_bootstrap_preserves_third_party_drivernghook_and_warns_without_vc(self):
        # Pre-existing third-party DriverNGHook.asi (not installed by us) must never be deleted.
        third_party_hook = self.game / "plugins" / "DriverNGHook.asi"
        third_party_hook.parent.mkdir(parents=True, exist_ok=True)
        third_party_hook.write_bytes(b"MZ felony rework hook")

        asi_boot = self._make_plugin(b"archive.packages archive.ids lua.packages lua.bootstrap")
        logs: list[str] = []
        record = install_ops.install_build(
            self._opts(
                asi_path=asi_boot,
                skip_hook=False,
                asi_loader=self.loader_zip,
            ),
            vc_check=lambda: False,
            log=logs.append,
        )
        self.assertIsNotNone(record)
        self.assertEqual(third_party_hook.read_bytes(), b"MZ felony rework hook")
        self.assertTrue(any("WARNING" in line and "DriverNGHook.asi" in line for line in logs), logs)
        self.assertTrue(any("stands down" in line for line in logs), logs)

        # Uninstall also preserves the third-party DriverNGHook.asi.
        install_ops.uninstall_game(self.game, check_running=False, log=lambda _: None)
        self.assertEqual(third_party_hook.read_bytes(), b"MZ felony rework hook")

    def test_lua_bootstrap_upgrade_preserves_modified_drivernghook(self):
        # We installed DriverNGHook.asi earlier, then another mod replaced it on disk.
        install_ops.install_build(
            self._opts(
                skip_hook=False,
                hook_archive=self.hook_dir,
                asi_loader=self.loader_zip,
            ),
            vc_check=lambda: True,
            log=lambda _: None,
        )
        hook_path = self.game / "plugins" / "DriverNGHook.asi"
        hook_path.write_bytes(b"MZ replaced by felony rework")

        asi_boot = self._make_plugin(b"archive.packages archive.ids lua.packages lua.bootstrap")
        logs: list[str] = []
        install_ops.install_build(
            self._opts(
                asi_path=asi_boot,
                skip_hook=False,
                asi_loader=self.loader_zip,
                force=True,
            ),
            vc_check=lambda: False,
            log=logs.append,
        )
        self.assertEqual(hook_path.read_bytes(), b"MZ replaced by felony rework")
        self.assertTrue(any("WARNING" in line and "VC++ x86" in line for line in logs), logs)

    def test_install_build_assigns_fh4_before_fh1_before_fm4(self):
        build = self.tmp / "mixed-build"
        (build / "packages").mkdir(parents=True)
        specs = [("FM4", "CAR_FM4_10"), ("FH1", "CAR_FH1_10"), ("FH4", "CAR_FH4_10")]
        cars = []
        for idx, (game, name) in enumerate(specs):
            key = dsfcar.key_of(game, name)
            car_manifest = manifest(key=key)
            car_manifest["source"] = {"pipeline": "test", "game": game, "media": name}
            sp = car_sp(self.tmp / f"{game}_{name}.sp")
            images = {dsfcar.PICTURE: dds(), dsfcar.BADGE: png(58, 58), dsfcar.PLATE: png(98, 34)}
            dsfcar.write(build / "packages" / f"{key}{dsfcar.SUFFIX}", car_manifest, sp, images)
            cars.append({"media": name, "game": game, "spool_id": 700 + idx})
        (build / "dngvehicles.json").write_text(json.dumps({"cars": cars}), encoding="utf-8")
        (build / "batch-report.json").write_text(json.dumps({"timings_s": {"packages": len(cars)}}), encoding="utf-8")

        install_ops.install_build(self._opts(build=build), log=lambda _: None)
        state = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text(encoding="utf-8"))
        self.assertEqual(
            [
                state["ids"]["forza.fh4.CAR_FH4_10"],
                state["ids"]["forza.fh1.CAR_FH1_10"],
                state["ids"]["forza.fm4.CAR_FM4_10"],
            ],
            [3, 5, 6],
        )

    def test_force_reinstall_preserves_disabled_overlapping_keys_only(self):
        """#938: forced reinstall preserves disabled flags for overlapping keys, drops omitted
        cars' disabled state, and keeps explicit uninstall semantics separate."""
        full = self._make_build(["CAR_A_10", "CAR_B_10", "CAR_C_10"], folder="build-full")
        install_ops.install_build(self._opts(build=full), log=lambda _: None)
        ids = self._ids()
        mgr = car_manager.Manager(self.game, log=lambda _: None)
        mgr.set_enabled("forza.fh1.CAR_A_10", enabled=False)
        mgr.set_enabled("forza.fh1.CAR_C_10", enabled=False)

        # Replacement build omits CAR_C_10: CAR_A_10 stays disabled, CAR_B_10 stays enabled.
        subset = self._make_build(["CAR_A_10", "CAR_B_10"], folder="build-subset")
        install_ops.install_build(self._opts(build=subset, force=True), log=lambda _: None)
        state = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text(encoding="utf-8"))
        self.assertEqual(self._ids(), {"CAR_A_10": ids["CAR_A_10"], "CAR_B_10": ids["CAR_B_10"]})
        self.assertFalse(state["cars"]["forza.fh1.CAR_A_10"]["enabled"])
        self.assertTrue(state["cars"]["forza.fh1.CAR_B_10"]["enabled"])
        self.assertNotIn("forza.fh1.CAR_C_10", state["cars"])
        self.assertEqual(car_manager.Manager(self.game, log=lambda _: None).verify(), [])

        # Re-adding previously omitted CAR_C_10 enables it, while CAR_A_10 stays disabled.
        install_ops.install_build(self._opts(build=full, force=True), log=lambda _: None)
        state = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text(encoding="utf-8"))
        self.assertEqual(self._ids(), ids)
        self.assertFalse(state["cars"]["forza.fh1.CAR_A_10"]["enabled"])
        self.assertTrue(state["cars"]["forza.fh1.CAR_B_10"]["enabled"])
        self.assertTrue(state["cars"]["forza.fh1.CAR_C_10"]["enabled"])

        # Explicit uninstall clears disabled state; subsequent install enables all cars.
        install_ops.uninstall_game(self.game, check_running=False, log=lambda _: None)
        install_ops.install_build(self._opts(build=full), log=lambda _: None)
        state = json.loads((self.game / car_manager.CARS_DIR / car_manager.STATE).read_text(encoding="utf-8"))
        self.assertTrue(all(c["enabled"] for c in state["cars"].values()))


if __name__ == "__main__":
    unittest.main()
