"""Unit tests for `web/worker_py.py` (browser Web Builder Pyodide worker engine).

Runs completely offline with synthetic archives, packages, and mocks (no game folder or
Forza discs required).
"""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests.test_car_manager import archive, plugin
from tests.test_dsfcar import car_sp, dds, manifest, png

from dsfforza import REPO
from dsfforza.build import car_gui, car_manager, dsfcar, forza_roster
from dsfforza.formats import forza_audio as fa
from dsfforza.game import gui_assets


def _load_worker_py():
    path = REPO / "web" / "worker_py.py"
    spec = importlib.util.spec_from_file_location("dsff_web_worker_py", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


worker_py = _load_worker_py()


def _make_package(
    tmp: Path,
    media: str,
    *,
    game: str = "FH1",
    version: int = 1,
    car_id: int = 1,
    host: int = 205,
    builder: str | None = "release v0.4.0",
    emblem: bytes | None = None,
) -> Path:
    sp = car_sp(tmp / f"{media}-v{version}.sp", car=car_id, host=host)
    m = manifest(key=dsfcar.key_of(game, media), version=version)
    m["car"].update(model_id=car_id, host=host)
    source = {"pipeline": "dsfforza", "game": game, "media": media}
    if builder is not None:
        source["builder"] = builder
    m["source"] = source
    images = {dsfcar.PICTURE: dds(), dsfcar.BADGE: png(58, 58), dsfcar.PLATE: png(98, 34)}
    if emblem is not None:
        images[dsfcar.EMBLEM] = emblem
    return dsfcar.write(tmp / f"{m['key']}{dsfcar.SUFFIX}", m, sp, images)


class ReadInstalledStateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dsff-web-test-"))
        self.game = self.tmp / "game"
        self.game.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_missing_manager_json(self) -> None:
        status, legacy, warnings = worker_py.read_installed_state(self.game)
        self.assertEqual(status, {"cars": [], "removed": []})
        self.assertEqual(legacy, [])
        self.assertEqual(warnings, [])

    def test_corrupt_manager_json_returns_warning(self) -> None:
        state_path = self.game / car_manager.CARS_DIR / car_manager.STATE
        state_path.parent.mkdir(parents=True)
        state_path.write_text("{not valid json", encoding="utf-8")

        status, legacy, warnings = worker_py.read_installed_state(self.game)
        self.assertEqual(status, {"cars": [], "removed": []})
        self.assertEqual(legacy, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("manager.json", warnings[0])

    def test_legacy_format_1_read_only(self) -> None:
        """Format-1 manager.json (inline manifest, no car.json) is read without mutating disk."""
        cars_dir = self.game / car_manager.CARS_DIR
        cars_dir.mkdir(parents=True)
        key = "forza.fh1.VW_Beetle_04"
        inline_manifest = manifest(key=key, version=1)
        inline_manifest["source"] = {
            "pipeline": "dsfforza",
            "game": "FH1",
            "media": "VW_Beetle_04",
            "builder": "release v0.2.0",
        }
        state_payload = {
            "format": 1,
            "ids": {key: 3, "forza.fm4.BMW_M3_08": 5},
            "cars": {
                key: {
                    "id": 3,
                    "version": 1,
                    "enabled": True,
                    "sha256": "a" * 64,
                    "manifest": inline_manifest,
                }
            },
        }
        state_path = cars_dir / car_manager.STATE
        raw_text = json.dumps(state_payload)
        state_path.write_text(raw_text, encoding="utf-8")

        status, legacy, warnings = worker_py.read_installed_state(self.game)
        self.assertEqual(legacy, [])
        self.assertEqual(warnings, [])
        self.assertEqual(len(status["cars"]), 1)
        self.assertEqual(status["cars"][0]["key"], key)
        self.assertEqual(status["cars"][0]["id"], 3)
        self.assertEqual(status["cars"][0]["builder"], "release v0.2.0")
        self.assertEqual(status["removed"], [{"key": "forza.fm4.BMW_M3_08", "id": 5}])
        # Must stay completely read-only (no format-2 rewrite on disk).
        self.assertEqual(state_path.read_text(encoding="utf-8"), raw_text)

    def test_legacy_layout_detected(self) -> None:
        (self.game / "dsfforza").mkdir()
        (self.game / "plugins").mkdir()
        (self.game / "plugins" / "dsfforza.asi").write_bytes(b"MZ")

        _, legacy, _ = worker_py.read_installed_state(self.game)
        self.assertIn("dsfforza", legacy)
        self.assertIn("plugins/dsfforza.asi", legacy)


class DiscoverTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dsff-web-disc-"))
        self.game = self.tmp / "game"
        self.cache = self.tmp / "out" / "cache"
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 62])
        plugin(self.game)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_discover_merges_roster_and_installed_statuses(self) -> None:
        # Install two cars: one current, one outdated, and one disabled-only (not on disc).
        pkg_cur = _make_package(self.tmp, "VW_Beetle_04", builder="release v0.4.0")
        pkg_old = _make_package(self.tmp, "BMW_M3_08", game="FM4", builder="release v0.3.0")
        pkg_off = _make_package(self.tmp, "AUD_R8_10", game="FH1", builder="release v0.4.0")
        mgr = car_manager.Manager(self.game, log=lambda *_: None)
        with mgr.batch():
            mgr.install(pkg_cur)
            mgr.install(pkg_old)
            off_key = mgr.install(pkg_off)
            mgr.set_enabled(off_key, enabled=False)

        fake_iso = self.tmp / "FH1.iso"
        fake_iso.write_bytes(b"\0" * 16)
        fake_roster = {
            "vw_beetle_04": forza_roster.Car(
                "VW_Beetle_04",
                [forza_roster.Source("FH1", "FH1", "media/cars/VW_Beetle_04.zip", 1000, 10, "car", iso=str(fake_iso))],
                year=2004,
            ),
            "bmw_m3_08": forza_roster.Car(
                "BMW_M3_08",
                [
                    forza_roster.Source(
                        "FM4", "FM4 disc 1", "media/cars/BMW_M3_08.zip", 1000, 10, "car", iso=str(fake_iso)
                    )
                ],
                year=2008,
            ),
            "por_911_12": forza_roster.Car(
                "POR_911_12",
                [
                    forza_roster.Source(
                        "FM4",
                        "FM4 DLC / Porsche",
                        "Media/DLCZips/p.zip::media/cars/POR_911_12/",
                        1000,
                        10,
                        "car",
                        package="/tmp/porsche",
                    )
                ],
                year=2012,
            ),
        }

        with (
            mock.patch.object(
                worker_py,
                "classify_forza_files",
                return_value=([fake_iso], [], [{"file": "FH1.iso", "game": "FH1", "where": "FH1"}], [], []),
            ),
            mock.patch("dsfforza.build.forza_roster.roster", return_value=(fake_roster, ["scanned 3 cars"])),
            mock.patch(
                "dsfforza.game.gui_assets.car_texts",
                return_value={
                    "VW_Beetle_04": {"make": "VOLKSWAGEN", "model": "BEETLE", "family": None, "year": 2004},
                    "BMW_M3_08": {"make": "BMW", "model": "M3", "family": "M3", "year": 2008},
                    "POR_911_12": {"make": "PORSCHE", "model": "911", "family": None, "year": 2012},
                },
            ),
            mock.patch("dsfforza.build.builder_version.read", return_value="release v0.4.0"),
        ):
            res = worker_py.discover(self.game, [fake_iso], self.cache)

        self.assertTrue(res["ok"])
        self.assertEqual(res["builder"], "release v0.4.0")
        by_key = {c["key"]: c for c in res["cars"]}
        self.assertEqual(by_key["forza.fh1.VW_Beetle_04"]["status"], "installed")
        self.assertFalse(by_key["forza.fh1.VW_Beetle_04"]["update_available"])
        self.assertEqual(by_key["forza.fm4.BMW_M3_08"]["status"], "update_available")
        self.assertTrue(by_key["forza.fm4.BMW_M3_08"]["update_available"])
        self.assertEqual(by_key["forza.fm4.POR_911_12"]["status"], "not_installed")
        self.assertEqual(by_key["forza.fm4.POR_911_12"]["source_label"], "DLC")
        # Installed-only car (AUD_R8_10) is also surfaced so the user can manage it.
        self.assertEqual(by_key["forza.fh1.AUD_R8_10"]["status"], "disabled")
        self.assertFalse(by_key["forza.fh1.AUD_R8_10"]["on_disc"])

    def test_discover_dlc_fallback_uses_pack_make_when_car_texts_empty(self) -> None:
        from tests.test_dlc import _assets

        assets = _assets(self.tmp)
        packs = forza_roster.unique_packages(forza_roster.dlc_packages(assets))
        cars, _ = forza_roster.roster([], packs)

        with (
            mock.patch.object(
                worker_py,
                "classify_forza_files",
                return_value=([], packs, [], [{"name": "Test Car Pack", "valid": True}], []),
            ),
            mock.patch("dsfforza.build.forza_roster.roster", return_value=(cars, [])),
            mock.patch("dsfforza.game.gui_assets.car_texts", return_value={}),
            mock.patch("dsfforza.build.builder_version.read", return_value="release v0.4.0"),
        ):
            res = worker_py.discover(self.game, [packs[0].path], self.cache)

        by_key = {c["key"]: c for c in res["cars"]}
        row = by_key["forza.fm4.POR_959_87"]
        self.assertEqual(row["make"], "PORSCHE")
        self.assertEqual(row["display"], "Porsche 959 (1987)")


class ApplyManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dsff-web-mgr-"))
        self.game = self.tmp / "game"
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 62])
        plugin(self.game)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_staged_install_enable_disable_remove_keeps_game_readonly(self) -> None:
        pkgs = self.tmp / "pkgs"
        pkgs.mkdir()
        pkg_a = _make_package(pkgs, "CAR_A_10", builder="release v0.4.0")
        pkg_b = _make_package(pkgs, "CAR_B_10", builder="release v0.4.0")
        stage = self.tmp / "stage"

        res = worker_py.apply_manager(
            self.game,
            [
                {"type": "install", "package": pkg_a.name},
                {"type": "install", "package": pkg_b.name},
                {"type": "disable", "key": "forza.fh1.CAR_B_10"},
            ],
            pkgs,
            out_dir=stage,
        )
        self.assertTrue(res["ok"], res.get("error"))
        # Read-only game_dir was NOT touched.
        self.assertFalse((self.game / "dsfcars").exists())
        # Stage contains manager.json, cars.txt, packages.lua, and both cars' unpacked folders.
        self.assertIn("dsfcars/cars/manager.json", res["writes"])
        self.assertIn("dsfcars/cars/cars.txt", res["writes"])
        self.assertIn("Common/UserLuaScripts/dsfcars/packages.lua", res["writes"])
        self.assertIn("dsfcars/cars/forza.fh1.CAR_A_10/car.sp", res["writes"])

        cars = {c["key"]: c for c in res["status"]["cars"]}
        self.assertTrue(cars["forza.fh1.CAR_A_10"]["enabled"])
        self.assertFalse(cars["forza.fh1.CAR_B_10"]["enabled"])

        # Copy staged outputs into game, then test remove in a second staged pass.
        for rel in res["writes"]:
            dst = self.game / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(stage / rel, dst)

        stage2 = self.tmp / "stage2"
        res2 = worker_py.apply_manager(
            self.game,
            [{"type": "remove", "key": "forza.fh1.CAR_B_10"}],
            out_dir=stage2,
        )
        self.assertTrue(res2["ok"], res2.get("error"))
        self.assertIn("dsfcars/cars/forza.fh1.CAR_B_10", res2["deletes"])
        self.assertEqual([c["key"] for c in res2["status"]["cars"]], ["forza.fh1.CAR_A_10"])
        self.assertEqual([r["key"] for r in res2["status"]["removed"]], ["forza.fh1.CAR_B_10"])

    def test_install_unpacked_incremental_flow(self) -> None:
        pkgs = self.tmp / "pkgs"
        pkgs.mkdir()
        pkg = _make_package(pkgs, "VW_Beetle_04", builder="release v0.4.0")
        m, _, images = dsfcar.read(pkg)
        key = m["key"]

        stage = self.tmp / "stage"
        car_dir = stage / car_manager.CARS_DIR / key
        car_dir.mkdir(parents=True)
        (car_dir / dsfcar.MANIFEST).write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")
        for name, data in images.items():
            (car_dir / name).write_bytes(data)

        res = worker_py.apply_manager(
            self.game,
            [{"type": "install_unpacked", "key": key}],
            out_dir=stage,
        )
        self.assertTrue(res["ok"], res.get("error"))
        self.assertEqual(len(res["status"]["cars"]), 1)
        self.assertEqual(res["status"]["cars"][0]["key"], key)
        self.assertEqual(res["status"]["cars"][0]["id"], 3)

    def test_collect_staged_writes_tracks_virtual_gui_lists(self) -> None:
        stage = self.tmp / "stage-vgui"
        (stage / "dsfcars" / "cars").mkdir(parents=True)
        for name in ("manager.json", "cars.txt", "pictures.txt", "strings.txt", "glyphs.txt"):
            (stage / "dsfcars" / "cars" / name).write_text("ok\n", encoding="utf-8")
        writes, deletes = worker_py._collect_staged_writes(stage, set(), set())
        self.assertIn("dsfcars/cars/pictures.txt", writes)
        self.assertIn("dsfcars/cars/strings.txt", writes)
        self.assertIn("dsfcars/cars/glyphs.txt", writes)
        self.assertIn("dsfcars/generated", deletes)
        self.assertNotIn("dsfcars/cars/pictures.txt", deletes)

        # When virtual lists are absent (e.g. zero enabled cars), they are marked for deletion.
        for name in ("pictures.txt", "strings.txt", "glyphs.txt"):
            (stage / "dsfcars" / "cars" / name).unlink()
        writes2, deletes2 = worker_py._collect_staged_writes(stage, set(), set())
        self.assertNotIn("dsfcars/cars/pictures.txt", writes2)
        self.assertIn("dsfcars/cars/pictures.txt", deletes2)
        self.assertIn("dsfcars/cars/strings.txt", deletes2)
        self.assertIn("dsfcars/cars/glyphs.txt", deletes2)

    def test_missing_plugin_gate_and_override(self) -> None:
        (self.game / car_manager.PLUGIN).unlink()
        pkgs = self.tmp / "pkgs"
        pkgs.mkdir()
        pkg = _make_package(pkgs, "CAR_X_10")

        blocked = worker_py.apply_manager(
            self.game, [{"type": "install", "package": pkg.name}], pkgs, allow_missing_plugin=False
        )
        self.assertFalse(blocked["ok"])
        self.assertIn("dsfcars.asi", blocked["error"])

        allowed = worker_py.apply_manager(
            self.game, [{"type": "install", "package": pkg.name}], pkgs, allow_missing_plugin=True
        )
        self.assertTrue(allowed["ok"], allowed.get("error"))
        self.assertEqual(len(allowed["warnings"]), 1)

    def test_refuses_legacy_layout(self) -> None:
        (self.game / "dsfforza").mkdir()
        (self.game / "plugins").mkdir(exist_ok=True)
        (self.game / "plugins" / "dsfforza.asi").write_bytes(b"MZ")
        res = worker_py.apply_manager(self.game, [], None)
        self.assertFalse(res["ok"])
        self.assertIn("Legacy", res["error"])
        self.assertIn("plugins/dsfforza.asi", res["error"])
        self.assertIn("tools/install.ps1", res["error"])
        self.assertNotIn("\\", res["error"])

    def _setup_gui_game(self, game: Path, caps: str) -> None:
        archive(game / "Install" / "dngvehicles.sp", [1, 2, 62])
        plugin(game, capabilities=caps)
        (game / "Install" / "gui.sp").write_bytes(b"gui")
        (game / "media").mkdir(parents=True, exist_ok=True)
        (game / "media" / "Fonts.fchunk").write_bytes(b"fonts")
        (game / "Locale" / "English").mkdir(parents=True, exist_ok=True)
        (game / "Locale" / "English" / "global.fchunk").write_bytes(b"loc")

    def test_staged_virtual_gui_matches_direct_byte_for_byte(self) -> None:
        caps = "archive.packages archive.ids lua.packages archive.gui_pictures locale.strings hud.fonts"
        emblem_bytes = dds()
        pkgs = self.tmp / "vgui-pkgs"
        pkgs.mkdir()
        pkg_a = _make_package(pkgs, "LAM_Reventon_08", emblem=emblem_bytes)
        pkg_b = _make_package(pkgs, "BMW_M3E30_91", emblem=emblem_bytes)
        pkg_c = _make_package(pkgs, "AUD_R8_10", emblem=None)

        direct_game = self.tmp / "direct-game"
        staged_game = self.tmp / "staged-game"
        for g in (direct_game, staged_game):
            self._setup_gui_game(g, caps)
            mgr = car_manager.Manager(g, log=lambda *_: None)
            with (
                mock.patch.object(car_gui, "font_state", return_value=({65}, False)),
                mock.patch.object(gui_assets, "vanilla_codes", return_value=({}, {})),
                mock.patch.object(gui_assets, "read_strings", return_value={}),
                mock.patch.object(gui_assets, "require_vanilla_stats"),
                mgr.batch(),
            ):
                mgr.install(pkg_a)
                mgr.install(pkg_b)
                mgr.install(pkg_c)

        stage = self.tmp / "stage-virtual"
        actions = [{"type": "disable", "key": "forza.fh1.BMW_M3E30_91"}]
        with (
            mock.patch.object(car_gui, "font_state", return_value=({65}, False)),
            mock.patch.object(gui_assets, "vanilla_codes", return_value=({}, {})),
            mock.patch.object(gui_assets, "read_strings", return_value={}),
            mock.patch.object(gui_assets, "require_vanilla_stats"),
        ):
            res_direct = worker_py.apply_manager(direct_game, actions)
            res_staged = worker_py.apply_manager(staged_game, actions, out_dir=stage)

        self.assertTrue(res_direct["ok"], res_direct.get("error"))
        self.assertTrue(res_staged["ok"], res_staged.get("error"))
        self.assertEqual(res_staged["status"], res_direct["status"])

        # Staging must not copy heavy image bytes into stage_dir in virtual GUI mode.
        staged_car = stage / car_manager.CARS_DIR / "forza.fh1.LAM_Reventon_08"
        for img in (dsfcar.PICTURE, dsfcar.BADGE, dsfcar.PLATE, dsfcar.EMBLEM):
            self.assertTrue((staged_car / img).is_file())
            self.assertEqual((staged_car / img).stat().st_size, 0, f"{img} should be a 0-byte stub in staging")

        # Every output file must be byte-identical to direct mode and contain game-relative paths.
        compared = (
            "dsfcars/cars/manager.json",
            "dsfcars/cars/cars.txt",
            "dsfcars/cars/pictures.txt",
            "dsfcars/cars/strings.txt",
            "dsfcars/cars/glyphs.txt",
            "Common/UserLuaScripts/dsfcars/packages.lua",
            "Common/UserLuaScripts/dsfcars/packages_hud.lua",
        )
        for rel in compared:
            self.assertIn(rel, res_staged["writes"])
            self.assertEqual(
                (stage / rel).read_bytes(),
                (direct_game / rel).read_bytes(),
                f"staged {rel} differed from direct mode",
            )

        pics_txt = (stage / "dsfcars/cars/pictures.txt").read_text(encoding="utf-8")
        self.assertIn(r"dsfforza_lam_reventon_08 dsfcars\cars\forza.fh1.LAM_Reventon_08\picture.dds", pics_txt)
        glyphs_txt = (stage / "dsfcars/cars/glyphs.txt").read_text(encoding="utf-8")
        self.assertIn(r"dsfcars\cars\forza.fh1.LAM_Reventon_08\badge.png", glyphs_txt)
        self.assertIn(r"dsfcars\cars\forza.fh1.LAM_Reventon_08\plate.png", glyphs_txt)
        self.assertIn(r"emblem dsfcars\cars\forza.fh1.LAM_Reventon_08\emblem.dds", glyphs_txt)
        hud_lua = (stage / "Common/UserLuaScripts/dsfcars/packages_hud.lua").read_text(encoding="utf-8")
        self.assertIn("GarageEmblem = 1", hud_lua)
        self.assertIn("dsfcars/generated", res_staged["deletes"])

    def test_staged_legacy_plugin_reads_real_images_and_emblem(self) -> None:
        caps = "archive.packages archive.ids lua.packages"
        emblem_bytes = dds()
        pkgs = self.tmp / "legacy-pkgs"
        pkgs.mkdir()
        pkg_a = _make_package(pkgs, "CAR_LEG_01", emblem=emblem_bytes)
        pkg_b = _make_package(pkgs, "CAR_LEG_02", emblem=emblem_bytes)

        game = self.tmp / "legacy-game"
        self._setup_gui_game(game, caps)

        def fake_copy(*args, **_kwargs):
            args[1].write_bytes(b"copy")
            return {}

        mgr = car_manager.Manager(game, log=lambda *_: None)
        with (
            mock.patch.object(car_gui, "font_state", return_value=({65}, False)),
            mock.patch.object(gui_assets, "vanilla_codes", return_value=({}, {})),
            mock.patch.object(gui_assets, "read_strings", return_value={}),
            mock.patch.object(gui_assets, "require_vanilla_stats"),
            mock.patch.object(gui_assets, "add_pictures", side_effect=fake_copy),
            mock.patch.object(gui_assets, "add_glyphs", side_effect=fake_copy),
            mock.patch.object(gui_assets, "add_strings", side_effect=fake_copy),
            mgr.batch(),
        ):
            mgr.install(pkg_a)
            mgr.install(pkg_b)

        stage = self.tmp / "stage-legacy"
        with (
            mock.patch.object(car_gui, "font_state", return_value=({65}, False)),
            mock.patch.object(gui_assets, "vanilla_codes", return_value=({}, {})),
            mock.patch.object(gui_assets, "read_strings", return_value={}),
            mock.patch.object(gui_assets, "require_vanilla_stats"),
            mock.patch.object(gui_assets, "add_pictures", side_effect=fake_copy) as add_pic,
            mock.patch.object(gui_assets, "add_glyphs", side_effect=fake_copy) as add_fnt,
            mock.patch.object(gui_assets, "add_strings", side_effect=fake_copy) as add_str,
        ):
            res = worker_py.apply_manager(
                game,
                [{"type": "disable", "key": "forza.fh1.CAR_LEG_02"}],
                out_dir=stage,
            )

        self.assertTrue(res["ok"], res.get("error"))
        add_pic.assert_called_once()
        add_fnt.assert_called_once()
        add_str.assert_called_once()
        self.assertIn("dsfforza_car_leg_01", add_pic.call_args.args[2])
        self.assertEqual(len(add_pic.call_args.args[2]["dsfforza_car_leg_01"]), len(emblem_bytes))
        self.assertEqual(add_fnt.call_args.args[3], {gui_assets.FORZA_LOGO_UID: emblem_bytes})
        self.assertIn("dsfcars/generated/gui.sp", res["writes"])
        self.assertIn("dsfcars/generated/Fonts.fchunk", res["writes"])
        self.assertIn("dsfcars/generated/redirect.txt", res["writes"])

    def test_staged_emblem_cache_and_unpacked_override(self) -> None:
        worker_py._EMBLEM_CACHE.clear()
        emblem_a = dds()
        emblem_b = emblem_a[:-1] + b"\xff"
        key_seeded = "forza.fh1.CAR_SEEDED"
        key_new = "forza.fh1.CAR_NEW"

        game = self.tmp / "cache-game"
        stage = self.tmp / "cache-stage"
        (game / car_manager.CARS_DIR / key_seeded).mkdir(parents=True)
        (game / car_manager.CARS_DIR / key_seeded / dsfcar.EMBLEM).write_bytes(emblem_a)
        (stage / car_manager.CARS_DIR / key_seeded).mkdir(parents=True)
        (stage / car_manager.CARS_DIR / key_seeded / dsfcar.EMBLEM).write_bytes(b"")
        (stage / car_manager.CARS_DIR / key_new).mkdir(parents=True)
        (stage / car_manager.CARS_DIR / key_new / dsfcar.EMBLEM).write_bytes(emblem_b)

        cars = [
            {"id": 1, "key": key_seeded, "folder": stage / car_manager.CARS_DIR / key_seeded},
            {"id": 2, "key": key_new, "folder": stage / car_manager.CARS_DIR / key_new},
        ]
        with worker_py._with_staged_emblems(game, {key_seeded}, use_cache=True):
            first = car_gui.emblems(cars)
            self.assertEqual(first, {1: emblem_a, 2: emblem_b})
            with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("should hit emblem cache")):
                cached_only = car_gui.emblems([cars[0]])
            self.assertEqual(cached_only, {1: emblem_a})
        worker_py._EMBLEM_CACHE.clear()


class BuildCarTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dsff-web-build-"))
        self.game = self.tmp / "game"
        self.cache = self.tmp / "out" / "cache"
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 62])

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_build_car_retries_fallback_and_packs_valid_dsfcar(self) -> None:
        attempts: list[list[str]] = []

        def fake_worker(job_path: Path) -> int:
            job = json.loads(job_path.read_text(encoding="utf-8"))
            attempts.append(list(job["port_options"]))
            report_path = Path(job["report"])
            chunk_path = Path(job["chunk"])
            if "--damage" in job["port_options"]:
                report = {
                    "ok": False,
                    "media": job["media"],
                    "error": "ValueError: panel split failed",
                    "traceback": 'File "src/dsfforza/convert/damage/core.py", line 10',
                }
                report_path.write_text(json.dumps(report), encoding="utf-8")
                return 1

            chunk_path.write_bytes(b"FAKECHNK")
            report = {
                "ok": True,
                "media": job["media"],
                "game": job["game"],
                "spool_id": job["spool_id"],
                "host": 205,
                "entry": {
                    "media": job["media"],
                    "game": job["game"],
                    "name": "Volkswagen Beetle (2004)",
                    "year": 2004,
                    "host": 205,
                    "spool_id": job["spool_id"],
                    "handling": {"bars": {"Speed": 0.4, "Strength": 0.5, "Drift": 0.6}},
                    "sound": {"sound_host": 205},
                },
            }
            report_path.write_text(json.dumps(report), encoding="utf-8")
            return 0

        sp_bytes = car_sp(self.tmp / "built.sp", car=1, host=205)
        fake_images = {
            dsfcar.BADGE: png(58, 58),
            dsfcar.PLATE: png(98, 34),
            dsfcar.PICTURE: dds(),
        }
        fake_preview = png(512, 256)

        job_dict = {
            "media": "VW_Beetle_04",
            "game": "FH1",
            "year": 2004,
            "games": "FH1",
            "source": {
                "game": "FH1",
                "where": "FH1",
                "path": "media/cars/VW_Beetle_04.zip",
                "size": 1,
                "files": 1,
                "kind": "car",
                "iso": "/repo/assets/FH1.iso",
                "package": "",
            },
            "spool_id": 1,
            "game_dir": str(self.game),
            "cache": str(self.cache),
            "isos": [],
            "builder": "release v0.4.0",
        }

        with (
            mock.patch("dsfforza.build.port_batch.worker", side_effect=fake_worker),
            mock.patch("dsfforza.build.car_package.make_bytes", return_value=(1, sp_bytes)),
            mock.patch.object(
                worker_py,
                "_render_car_images",
                return_value=(
                    {"make": "VOLKSWAGEN", "model": "BEETLE", "family": None, "year": 2004},
                    "VOLKSWAGEN",
                    fake_images,
                    fake_preview,
                ),
            ),
        ):
            res = worker_py.build_car(job_dict)

        self.assertTrue(res["ok"], res.get("error"))
        self.assertEqual(len(attempts), 2)
        self.assertIn("--damage", attempts[0])
        self.assertNotIn("--damage", attempts[1])
        self.assertEqual(res["key"], "forza.fh1.VW_Beetle_04")
        self.assertEqual(res["picture_png_bytes"], fake_preview)
        self.assertIsNotNone(res["dsfcar_bytes"])

        # Validate the packed .dsfcar bytes end-to-end with dsfcar.validate.
        out_pkg = self.tmp / "out.dsfcar"
        out_pkg.write_bytes(res["dsfcar_bytes"])
        self.assertEqual(dsfcar.validate(out_pkg), [])
        m, _, _ = dsfcar.read(out_pkg)
        self.assertEqual(m["source"]["builder"], "release v0.4.0")
        self.assertEqual(m["garage"], {"speed": 0.4, "strength": 0.5, "drift": 0.6})

    def test_build_car_failure_returns_error_dict(self) -> None:
        def fail_worker(job_path: Path) -> int:
            job = json.loads(job_path.read_text(encoding="utf-8"))
            Path(job["report"]).write_text(json.dumps({"ok": False, "error": "boom"}), encoding="utf-8")
            return 1

        job_dict = {
            "media": "BAD_CAR_99",
            "game": "FH1",
            "source": {
                "game": "FH1",
                "where": "FH1",
                "path": "x",
                "size": 1,
                "files": 1,
                "kind": "car",
                "iso": "",
                "package": "",
            },
            "game_dir": str(self.game),
            "cache": str(self.cache),
            "isos": [],
        }
        with mock.patch("dsfforza.build.port_batch.worker", side_effect=fail_worker):
            res = worker_py.build_car(job_dict)

        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "boom")
        self.assertIsNone(res["dsfcar_bytes"])
        self.assertEqual(res["dsfcar_size"], 0)
        self.assertIsNone(res["members"])

    def test_build_car_unpack_only_matches_packed_zip_and_validates(self) -> None:
        def fake_worker(job_path: Path) -> int:
            job = json.loads(job_path.read_text(encoding="utf-8"))
            Path(job["chunk"]).write_bytes(b"FAKECHNK")
            report = {
                "ok": True,
                "media": job["media"],
                "game": job["game"],
                "spool_id": job["spool_id"],
                "host": 205,
                "entry": {
                    "media": job["media"],
                    "game": job["game"],
                    "name": "Volkswagen Beetle (2004)",
                    "year": 2004,
                    "host": 205,
                    "spool_id": job["spool_id"],
                    "handling": {"bars": {"Speed": 0.4, "Strength": 0.5, "Drift": 0.6}},
                    "sound": {"sound_host": 205},
                },
            }
            Path(job["report"]).write_text(json.dumps(report), encoding="utf-8")
            return 0

        sp_bytes = car_sp(self.tmp / "built-parity.sp", car=1, host=205)
        fake_images = {
            dsfcar.BADGE: png(58, 58),
            dsfcar.PLATE: png(98, 34),
            dsfcar.PICTURE: dds(),
            dsfcar.EMBLEM: dds(),
        }
        fake_preview = png(512, 256)
        render_calls: list[bool] = []

        def fake_render(*_args, render_preview_png: bool = True, **_kwargs):
            render_calls.append(render_preview_png)
            return (
                {"make": "VOLKSWAGEN", "model": "BEETLE", "family": None, "year": 2004},
                "VOLKSWAGEN",
                dict(fake_images),
                fake_preview if render_preview_png else None,
            )

        base_job = {
            "media": "VW_Beetle_04",
            "game": "FH1",
            "year": 2004,
            "games": "FH1",
            "source": {
                "game": "FH1",
                "where": "FH1",
                "path": "media/cars/VW_Beetle_04.zip",
                "size": 1,
                "files": 1,
                "kind": "car",
                "iso": "/repo/assets/FH1.iso",
                "package": "",
            },
            "spool_id": 1,
            "game_dir": str(self.game),
            "cache": str(self.cache),
            "isos": [],
            "builder": "release v0.4.0",
        }

        with (
            mock.patch("dsfforza.build.port_batch.worker", side_effect=fake_worker),
            mock.patch("dsfforza.build.car_package.make_bytes", return_value=(1, sp_bytes)),
            mock.patch.object(worker_py, "_render_car_images", side_effect=fake_render),
        ):
            packed = worker_py.build_car(base_job)
            unpacked = worker_py.build_car({**base_job, "unpack_only": True, "render_preview_png": False})

        self.assertTrue(packed["ok"], packed.get("error"))
        self.assertTrue(unpacked["ok"], unpacked.get("error"))
        self.assertEqual(render_calls, [True, False])

        self.assertIsNotNone(packed["dsfcar_bytes"])
        self.assertEqual(packed["picture_png_bytes"], fake_preview)
        self.assertIsNone(packed["members"])
        self.assertEqual(packed["dsfcar_size"], len(packed["dsfcar_bytes"]))

        self.assertIsNone(unpacked["dsfcar_bytes"])
        self.assertIsNone(unpacked["picture_png_bytes"])
        self.assertIsInstance(unpacked["members"], dict)
        self.assertEqual(unpacked["manifest"], packed["manifest"])
        self.assertEqual(unpacked["dsfcar_size"], sum(len(v) for v in unpacked["members"].values()))

        # Byte-for-byte parity between every member in unpack_only and the packed .dsfcar ZIP.
        with zipfile.ZipFile(io.BytesIO(packed["dsfcar_bytes"])) as zf:
            self.assertEqual(set(unpacked["members"].keys()), set(zf.namelist()))
            for name in zf.namelist():
                self.assertEqual(unpacked["members"][name], zf.read(name), f"member {name} differed")

        # Validation still rejects invalid images in unpack_only mode.
        bad_images = {**fake_images, dsfcar.PICTURE: b"not-a-dds"}
        with (
            mock.patch("dsfforza.build.port_batch.worker", side_effect=fake_worker),
            mock.patch("dsfforza.build.car_package.make_bytes", return_value=(1, sp_bytes)),
            mock.patch.object(
                worker_py,
                "_render_car_images",
                return_value=(
                    {"make": "VOLKSWAGEN", "model": "BEETLE", "family": None, "year": 2004},
                    "VOLKSWAGEN",
                    bad_images,
                    None,
                ),
            ),
        ):
            invalid = worker_py.build_car({**base_job, "unpack_only": True, "render_preview_png": False})
        self.assertFalse(invalid["ok"])
        self.assertIn("validation", invalid["error"])

        # Plugin capability check still runs in unpack_only mode.
        plugin(self.game, capabilities="archive.packages")  # missing archive.ids
        with (
            mock.patch("dsfforza.build.port_batch.worker", side_effect=fake_worker),
            mock.patch("dsfforza.build.car_package.make_bytes", return_value=(1, sp_bytes)),
            mock.patch.object(worker_py, "_render_car_images", side_effect=fake_render),
        ):
            blocked = worker_py.build_car(
                {**base_job, "unpack_only": True, "render_preview_png": False, "check_plugin": True}
            )
        self.assertFalse(blocked["ok"])
        self.assertIn("archive.ids", blocked["error"])


class XmaBridgeTest(unittest.TestCase):
    def tearDown(self) -> None:
        fa.set_bank_decoder(None)

    def test_install_xma_decoder_bank_bridge(self) -> None:
        class FakeBridge:
            def decodeFsbBank(self, _data):  # noqa: N802 - matches JS bridge method name
                return [{"index": 0, "wavBytes": b"RIFFfakewav"}]

        tmp = Path(tempfile.mkdtemp(prefix="dsff-web-xma-"))
        try:
            fsb_file = tmp / "bank.fsb"
            fsb_file.write_bytes(b"FSB4dummy")
            out_dir = tmp / "wavs"
            fake_fsb = fa.Fsb(
                version=0x40000,
                flags=0,
                header_bytes=0,
                data_bytes=0,
                subsongs=[fa.Subsong(0, "idle_loop", 100, 100, 0, 99, 0, 44100, 1, 0, 0)],
            )
            self.assertTrue(worker_py.install_xma_decoder(FakeBridge()))
            written = fa.decode_bank(fsb_file, fake_fsb, out_dir)
            self.assertEqual(len(written), 1)
            self.assertEqual(written[0].read_bytes(), b"RIFFfakewav")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class RenderCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dsff-web-rcache-"))
        self.game = self.tmp / "game"
        (self.game / "Install").mkdir(parents=True)
        (self.game / "media").mkdir(parents=True)
        (self.game / "Locale" / "English").mkdir(parents=True)
        self.dsf = self.game / "Install" / "dngvehicles.sp"
        self.gui_sp = self.game / "Install" / "gui.sp"
        self.fonts = self.game / "media" / "Fonts.fchunk"
        self.locale = self.game / "Locale" / "English" / "global.fchunk"
        for p in (self.dsf, self.gui_sp, self.fonts, self.locale):
            p.write_bytes(b"stub")
        self.iso = self.tmp / "FH1.iso"
        self.iso.write_bytes(b"iso")
        worker_py._RENDER_CACHE.clear()

    def tearDown(self) -> None:
        worker_py._RENDER_CACHE.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_render_car_images_reuses_worker_invariant_assets_and_invalidates(self) -> None:
        class FakeUI:
            closed = False

            def close(self) -> None:
                self.closed = True

        fake_ui = FakeUI()
        fake_backdrop = gui_assets.Image(512, 256, fill=(10, 20, 30, 255))
        fake_badge = gui_assets.Image(40, 40, fill=(200, 10, 10, 255))
        fake_plate = gui_assets.Image(80, 20, fill=(220, 220, 220, 255))
        fake_car = gui_assets.Image(100, 50, fill=(0, 255, 0, 255))
        fake_font = gui_assets.Image(64, 64, fill=(0, 0, 0, 0))
        fake_pic = gui_assets.Image(512, 256, fill=(50, 60, 70, 255))
        fake_dds = dds()

        entry_a = {"media": "BMW_M3E30_91", "game": "FH1", "spool_id": 1}
        entry_b = {"media": "BMW_M5_12", "game": "FH1", "spool_id": 2}
        chunk_path = self.tmp / "car.chnk"
        chunk_path.write_bytes(b"CHNK")

        with (
            mock.patch.object(worker_py._RENDER_CACHE, "get_template", return_value=fake_dds) as m_tpl,
            mock.patch.object(gui_assets.ForzaUI, "of", return_value=fake_ui) as m_ui,
            mock.patch.object(gui_assets, "logo_image", return_value=fake_badge) as m_logo,
            mock.patch.object(gui_assets, "badge_glyph", return_value=fake_badge),
            mock.patch.object(gui_assets, "nameplate", return_value=fake_plate),
            mock.patch.object(gui_assets, "emblem_dds", return_value=(fake_dds, fake_badge)) as m_emb,
            mock.patch.object(gui_assets, "vanilla_backdrop", return_value=fake_backdrop) as m_bd,
            mock.patch.object(gui_assets, "read_strings", return_value={1: "BMW"}) as m_str,
            mock.patch.object(gui_assets, "vanilla_codes", return_value=({}, {})) as m_codes,
            mock.patch.object(gui_assets, "glyph_images", return_value=(fake_font, {})) as m_fonts,
            mock.patch.object(
                gui_assets,
                "car_texts",
                side_effect=lambda entries, _isos: {
                    e["media"]: {"make": "BMW", "model": e["media"], "family": None, "year": 1991} for e in entries
                },
            ),
            mock.patch.object(gui_assets, "render_car", return_value=fake_car),
            mock.patch.object(gui_assets, "compose_picture", return_value=fake_pic),
            mock.patch.object(gui_assets, "picture_dds", return_value=fake_dds),
        ):
            worker_py._render_car_images(entry_a, self.dsf, chunk_path, self.game, [self.iso], render_picture=True)
            worker_py._render_car_images(entry_b, self.dsf, chunk_path, self.game, [self.iso], render_picture=True)

            self.assertEqual(m_tpl.call_count, 2)
            # Invariant assets computed once across both cars!
            m_ui.assert_called_once()
            m_emb.assert_called_once()
            m_bd.assert_called_once()
            m_str.assert_called_once()
            m_codes.assert_called_once()
            m_fonts.assert_called_once()
            # Same make ("Bmw"): logo fetched once across both BMW cars!
            m_logo.assert_called_once()

            # Mutating Fonts.fchunk invalidates the font sheet and backdrop caches.
            self.fonts.write_bytes(b"stub-updated")
            worker_py._render_car_images(entry_b, self.dsf, chunk_path, self.game, [self.iso], render_picture=True)
            self.assertEqual(m_fonts.call_count, 2)
            self.assertEqual(m_bd.call_count, 2)
            m_ui.assert_called_once()

        # Clearing cache closes open ForzaUI handles.
        self.assertFalse(fake_ui.closed)
        worker_py._RENDER_CACHE.clear()
        self.assertTrue(fake_ui.closed)

    def test_render_car_images_skips_preview_png_when_disabled(self) -> None:
        from dsfforza.formats import xds

        class FakeUI:
            def close(self) -> None:
                pass

        fake_backdrop = gui_assets.Image(512, 256, fill=(10, 20, 30, 255))
        fake_badge = gui_assets.Image(40, 40, fill=(200, 10, 10, 255))
        fake_plate = gui_assets.Image(80, 20, fill=(220, 220, 220, 255))
        fake_car = gui_assets.Image(100, 50, fill=(0, 255, 0, 255))
        fake_font = gui_assets.Image(64, 64, fill=(0, 0, 0, 0))
        fake_pic = gui_assets.Image(512, 256, fill=(50, 60, 70, 255))
        fake_dds = dds()
        entry = {"media": "BMW_M3E30_91", "game": "FH1", "spool_id": 1}
        chunk_path = self.tmp / "car-nopng.chnk"
        chunk_path.write_bytes(b"CHNK")

        with (
            mock.patch.object(worker_py._RENDER_CACHE, "get_template", return_value=fake_dds),
            mock.patch.object(gui_assets.ForzaUI, "of", return_value=FakeUI()),
            mock.patch.object(gui_assets, "logo_image", return_value=fake_badge),
            mock.patch.object(gui_assets, "badge_glyph", return_value=fake_badge),
            mock.patch.object(gui_assets, "nameplate", return_value=fake_plate),
            mock.patch.object(gui_assets, "emblem_dds", return_value=(fake_dds, fake_badge)),
            mock.patch.object(gui_assets, "vanilla_backdrop", return_value=fake_backdrop),
            mock.patch.object(gui_assets, "read_strings", return_value={1: "BMW"}),
            mock.patch.object(gui_assets, "vanilla_codes", return_value=({}, {})),
            mock.patch.object(gui_assets, "glyph_images", return_value=(fake_font, {})),
            mock.patch.object(
                gui_assets,
                "car_texts",
                return_value={"BMW_M3E30_91": {"make": "BMW", "model": "M3", "family": None, "year": 1991}},
            ),
            mock.patch.object(gui_assets, "render_car", return_value=fake_car),
            mock.patch.object(gui_assets, "compose_picture", return_value=fake_pic),
            mock.patch.object(gui_assets, "picture_dds", return_value=fake_dds),
            mock.patch.object(gui_assets, "preview_rgba", wraps=gui_assets.preview_rgba) as m_prev_rgba,
            mock.patch.object(xds, "png_bytes", wraps=xds.png_bytes) as m_png,
        ):
            _, _, images_no_png, prev_none = worker_py._render_car_images(
                entry,
                self.dsf,
                chunk_path,
                self.game,
                [self.iso],
                render_picture=True,
                render_preview_png=False,
            )
            self.assertEqual(images_no_png[dsfcar.PICTURE], fake_dds)
            self.assertIsNone(prev_none)
            m_prev_rgba.assert_not_called()
            self.assertEqual(m_png.call_count, 2)  # badge + plate only

            _, _, images_with_png, prev_png = worker_py._render_car_images(
                entry,
                self.dsf,
                chunk_path,
                self.game,
                [self.iso],
                render_picture=True,
                render_preview_png=True,
            )
            self.assertEqual(images_with_png[dsfcar.PICTURE], fake_dds)
            self.assertIsNotNone(prev_png)
            self.assertTrue(prev_png.startswith(b"\x89PNG\r\n\x1a\n"))
            m_prev_rgba.assert_called_once()
            self.assertEqual(m_png.call_count, 5)  # + badge + plate + preview PNG


if __name__ == "__main__":
    unittest.main()
