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
from dsfforza.build import car_compression, car_gui, car_manager, dsfcar, forza_roster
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
        # configure_runtime redirects cache writes into the fixture. Restore the paths after the test.
        self.enterContext(mock.patch.dict("os.environ"))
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
        self.enterContext(mock.patch.dict("os.environ"))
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
        m, sp, images, uids, sids = dsfcar.read_for_install(pkg)
        key = m["key"]

        # Stage car.sp under <game>/dsfcars/.staging/<stage_id>/<key>/car.sp (matching writable web flow)
        # while only lightweight manifest/images are placed in the worker's /stage dir.
        stage_id = "build-42"
        staged_dir = self.game / "dsfcars" / ".staging" / stage_id / key
        staged_dir.mkdir(parents=True, exist_ok=True)
        (staged_dir / dsfcar.CAR).write_bytes(sp)

        stage = self.tmp / "stage"
        car_dir = stage / car_manager.CARS_DIR / key
        car_dir.mkdir(parents=True)
        (car_dir / dsfcar.MANIFEST).write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")
        for name, data in images.items():
            (car_dir / name).write_bytes(data)

        res = worker_py.apply_manager(
            self.game,
            [
                {
                    "type": "install_unpacked",
                    "key": key,
                    "stage_id": stage_id,
                    "uids_b64": car_manager._encode_uids(uids or frozenset()),
                    "sound_ids_b64": car_manager._encode_sound_ids(sids or frozenset()),
                    "car_sp_sha256": m["car"]["sha256"],
                }
            ],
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

    def test_staged_hires_emblem_compat_and_cleanup(self) -> None:
        from dsfforza.formats import dds as dds_fmt

        tile_w, tile_h = gui_assets.EMBLEM_TILE_SIZE
        hires_emblem = dds_fmt.dds_file(b"\xff\x80\x20\xff" * (tile_w * tile_h), tile_w, tile_h, mips=1, fourcc=b"DXT5")
        pkgs = self.tmp / "hires-pkgs"
        pkgs.mkdir()
        pkg = _make_package(pkgs, "CAR_HR_01", emblem=hires_emblem)

        # Older plugin: hud.fonts + hud.multi_emblem without hud.hires_emblem -> writes compat 512x256 DDS.
        old_caps = (
            "archive.packages archive.ids lua.packages archive.gui_pictures locale.strings hud.fonts hud.multi_emblem"
        )
        game = self.tmp / "hires-game"
        self._setup_gui_game(game, old_caps)
        stage = self.tmp / "hires-stage-old"
        with (
            mock.patch.object(car_gui, "font_state", return_value=({65}, False)),
            mock.patch.object(gui_assets, "vanilla_codes", return_value=({}, {})),
            mock.patch.object(gui_assets, "read_strings", return_value={}),
            mock.patch.object(gui_assets, "require_vanilla_stats"),
        ):
            res = worker_py.apply_manager(game, [{"type": "install", "package": pkg.name}], pkgs, out_dir=stage)
        self.assertTrue(res["ok"], res.get("error"))
        compat_rel = "dsfcars/cars/emblem_compat_1.dds"
        self.assertIn(compat_rel, res["writes"])
        self.assertEqual((stage / compat_rel).stat().st_size, 128 + 512 * 256)

        # Apply writes to game dir, then upgrade plugin to hud.hires_emblem -> compat file scheduled for delete.
        for rel in res["writes"]:
            dst = game / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(stage / rel, dst)
        new_caps = f"{old_caps} hud.hires_emblem"
        plugin(game, new_caps)
        pkg2 = _make_package(pkgs, "CAR_HR_02", emblem=hires_emblem)
        stage2 = self.tmp / "hires-stage-new"
        with (
            mock.patch.object(car_gui, "font_state", return_value=({65}, False)),
            mock.patch.object(gui_assets, "vanilla_codes", return_value=({}, {})),
            mock.patch.object(gui_assets, "read_strings", return_value={}),
            mock.patch.object(gui_assets, "require_vanilla_stats"),
        ):
            res2 = worker_py.apply_manager(game, [{"type": "install", "package": pkg2.name}], pkgs, out_dir=stage2)
        self.assertTrue(res2["ok"], res2.get("error"))
        self.assertNotIn(compat_rel, res2["writes"])
        self.assertIn(compat_rel, res2["deletes"])
        self.assertIn(
            r"emblem dsfcars\cars\forza.fh1.CAR_HR_01\emblem.dds",
            (stage2 / "dsfcars/cars/glyphs.txt").read_text(encoding="utf-8"),
        )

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


def _check_compression_modes(test: unittest.TestCase, tmp: Path, job: dict, plain: bytes) -> None:
    """Exercise both download and direct-install paths with the same synthetic conversion."""
    for mode, header, caps in (
        ("deflate", (1, 1), {"archive.compressed_packages"}),
        ("zstd-f1", (2, 3), {"archive.compressed_packages_v2"}),
        ("zstd", (2, 2), {"archive.compressed_packages_v2"}),
        ("off", None, set()),
    ):
        with test.subTest(game=job["game"], mode=mode):
            options = {**job, "car_compression": mode}
            with mock.patch.object(car_compression, "compress_car_sp", wraps=car_compression.compress_car_sp) as encode:
                packed = worker_py.build_car({**options, "unpack_only": False})
                test.assertTrue(packed["ok"], packed.get("error"))
                if mode in ("zstd-f1", "zstd"):
                    encode.assert_called_once_with(plain, mode, level=6)
            path = tmp / f"{job['game']}-{mode}.dsfcar"
            path.write_bytes(packed["dsfcar_bytes"])
            test.assertEqual(dsfcar.validate(path), [])
            manifest, sp, _ = dsfcar.read(path)
            test.assertEqual(manifest["source"]["game"], job["game"])
            test.assertEqual(
                set(manifest["requires"]) & {car_compression.CAPABILITY, car_compression.CAPABILITY_V2}, caps
            )
            test.assertEqual(dsfcar.requires_of(path), set(manifest["requires"]))
            if header is None:
                test.assertEqual(sp, plain)
            else:
                info = car_compression.parse_dsfz(sp)
                test.assertEqual((info.format_version, info.codec), header)
                test.assertEqual(car_compression.decompress_car_sp(sp), plain)

            unpacked = worker_py.build_car({**options, "unpack_only": True})
            test.assertTrue(unpacked["ok"], unpacked.get("error"))
            test.assertEqual(unpacked["members"][dsfcar.CAR], sp)
            test.assertEqual(json.loads(unpacked["members"][dsfcar.MANIFEST]), manifest)


class BuildCarTest(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(mock.patch.dict("os.environ"))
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
            self.assertEqual(render_calls, [True, False])
            for game in ("FH1", "FM4"):
                source = {**base_job["source"], "game": game, "where": game, "iso": f"/repo/assets/{game}.iso"}
                job = {**base_job, "game": game, "games": game, "source": source}
                _check_compression_modes(self, self.tmp, job, sp_bytes)

        self.assertTrue(packed["ok"], packed.get("error"))
        self.assertTrue(unpacked["ok"], unpacked.get("error"))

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

            # A car from another game ("FM4") requests its own game's emblem without invalidating FH1's.
            entry_fm4 = {"media": "BMW_M3E36_97", "game": "FM4", "spool_id": 3}
            worker_py._render_car_images(entry_fm4, self.dsf, chunk_path, self.game, [self.iso], render_picture=True)
            self.assertEqual(m_emb.call_count, 2)
            self.assertEqual(m_emb.call_args_list[0].kwargs.get("game"), "FH1")
            self.assertEqual(m_emb.call_args_list[1].kwargs.get("game"), "FM4")
            # Re-rendering another FM4 car hits the FM4 emblem cache.
            worker_py._render_car_images(entry_fm4, self.dsf, chunk_path, self.game, [self.iso], render_picture=True)
            self.assertEqual(m_emb.call_count, 2)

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


class PerformanceAndParityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(mock.patch.dict("os.environ"))
        self.tmp = Path(tempfile.mkdtemp(prefix="dsff-web-perf-"))
        self.game = self.tmp / "game"
        self.cache = self.tmp / "out" / "cache"
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 62])
        plugin(self.game)
        worker_py.clear_caches()

    def tearDown(self) -> None:
        worker_py.clear_caches()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_configure_runtime_sets_both_glass_donor_and_damage_cache_envs(self) -> None:
        import os

        worker_py.configure_runtime(self.game, self.cache)
        self.assertEqual(os.environ.get("DSFF_GLASS_DONOR_CACHE"), str(self.cache / "glass-donors"))
        self.assertEqual(os.environ.get("DSFFORZA_GLASS_DONOR_CACHE"), str(self.cache / "glass-donors"))
        self.assertEqual(os.environ.get("DSFF_DAMAGE_CACHE"), str(self.cache / "damage-host"))

    def test_threadpoolctl_noop_stub_supports_one_blas_thread(self) -> None:
        import sys

        saved = sys.modules.get("threadpoolctl")
        try:
            sys.modules.pop("threadpoolctl", None)
            self.assertTrue(worker_py.install_threadpoolctl_stub(force=True))
            limiter = gui_assets.one_blas_thread()
            limiter.restore_original_limits()
            with limiter:
                pass
            import threadpoolctl

            self.assertEqual(threadpoolctl.threadpool_info(), [])
        finally:
            if saved is not None:
                sys.modules["threadpoolctl"] = saved
            else:
                sys.modules.pop("threadpoolctl", None)

    def test_discover_preserves_caches_when_inputs_unchanged_and_seeds_car_texts(self) -> None:
        fake_iso = self.tmp / "FH1.iso"
        fake_iso.write_bytes(b"\0" * 32)
        fake_roster = {
            "vw_beetle_04": forza_roster.Car(
                "VW_Beetle_04",
                [forza_roster.Source("FH1", "FH1", "media/cars/VW_Beetle_04.zip", 1000, 10, "car", iso=str(fake_iso))],
                year=2004,
            ),
            "bmw_m3_08": forza_roster.Car(
                "BMW_M3_08",
                [forza_roster.Source("FH1", "FH1", "media/cars/BMW_M3_08.zip", 1000, 10, "car", iso=str(fake_iso))],
                year=2008,
            ),
        }
        texts_map = {
            "VW_Beetle_04": {"make": "VOLKSWAGEN", "model": "BEETLE", "family": None, "year": 2004},
            "BMW_M3_08": {"make": "BMW", "model": "M3", "family": "M3", "year": 2008},
        }
        with (
            mock.patch.object(
                worker_py,
                "classify_forza_files",
                return_value=([fake_iso], [], [{"file": "FH1.iso", "game": "FH1", "where": "FH1"}], [], []),
            ),
            mock.patch("dsfforza.build.forza_roster.roster", return_value=(fake_roster, [])),
            mock.patch("dsfforza.game.gui_assets.car_texts", return_value=texts_map),
            mock.patch("dsfforza.build.builder_version.read", return_value="release v0.5.0"),
        ):
            worker_py.discover(self.game, [fake_iso], self.cache)

            # Populate sentinel entries in _EMBLEM_CACHE and _CLASSIFY_CACHE and re-run discover with SAME inputs.
            worker_py._EMBLEM_CACHE[("sentinel", 1, 1)] = b"x"
            worker_py._CLASSIFY_CACHE[("sentinel",)] = ([], [], [], [], [])
            worker_py.discover(self.game, [fake_iso], self.cache)
            self.assertIn(("sentinel", 1, 1), worker_py._EMBLEM_CACHE)
            self.assertIn(("sentinel",), worker_py._CLASSIFY_CACHE)

            # Verify car-texts.json was persisted and a fresh worker's _RenderAssetsCache hits it with 0 car_texts calls!
            self.assertTrue((self.cache / worker_py.CAR_TEXTS_CACHE_FILE).is_file())
            fresh_cache = worker_py._RenderAssetsCache()
            ui_key = worker_py._ui_cache_key([fake_iso])
            with mock.patch.object(gui_assets, "car_texts", side_effect=AssertionError("should hit car-texts.json")):
                t1 = fresh_cache.get_car_text(
                    {"game": "FH1", "media": "VW_Beetle_04"}, [fake_iso], ui_key, cache_dir=self.cache
                )
                t2 = fresh_cache.get_car_text(
                    {"game": "FH1", "media": "BMW_M3_08"}, [fake_iso], ui_key, cache_dir=self.cache
                )
            self.assertEqual(t1, texts_map["VW_Beetle_04"])
            self.assertEqual(t2, texts_map["BMW_M3_08"])

            # Mutating the mounted ISO invalidates caches on the next discover().
            fake_iso.write_bytes(b"\1" * 64)
            worker_py.discover(self.game, [fake_iso], self.cache)
            self.assertNotIn(("sentinel", 1, 1), worker_py._EMBLEM_CACHE)
            self.assertNotIn(("sentinel",), worker_py._CLASSIFY_CACHE)

    def test_assemble_car_package_parses_car_sp_and_hashes_once(self) -> None:
        from dsfforza.formats import chnk

        sp_bytes = car_sp(self.tmp / "single-parse.sp", car=1, host=205)
        entry = {
            "game": "FH1",
            "media": "VW_Beetle_04",
            "spool_id": 1,
            "host": 205,
            "name": "Volkswagen Beetle (2004)",
            "year": 2004,
            "handling": {"bars": {"Speed": 0.4, "Strength": 0.5, "Drift": 0.6}},
            "sound": {"sound_host": 205},
        }
        t_info = {"make": "VOLKSWAGEN", "model": "BEETLE", "family": None, "year": 2004}
        images = {dsfcar.BADGE: png(58, 58), dsfcar.PLATE: png(98, 34), dsfcar.PICTURE: dds()}

        with (
            mock.patch.object(chnk, "read_chunk", wraps=chnk.read_chunk) as m_chnk_read,
            mock.patch.object(dsfcar, "read_chunk", wraps=dsfcar.read_chunk) as m_dsfcar_read,
            mock.patch.object(dsfcar, "inspect_car_sp", wraps=dsfcar.inspect_car_sp) as m_inspect,
            mock.patch.object(dsfcar, "sha256", wraps=dsfcar.sha256) as m_sha,
        ):
            m, members = worker_py._assemble_car_package(
                entry, t_info, "VOLKSWAGEN", sp_bytes, images, version=1, builder="release v0.5.0"
            )

        self.assertEqual(m_chnk_read.call_count, 0, f"expected 0 direct chnk.read_chunk, got {m_chnk_read.call_count}")
        self.assertTrue(
            all(call.kwargs.get("depth") == 0 for call in m_dsfcar_read.call_args_list),
            f"expected only depth=0 shallow reads in dsfcar, got {m_dsfcar_read.call_args_list}",
        )
        self.assertEqual(m_inspect.call_count, 1, f"expected 1 shallow inspect_car_sp, got {m_inspect.call_count}")
        self.assertEqual(m_sha.call_count, 1, f"expected 1 sha256 of car.sp, got {m_sha.call_count}")

        # Packed ZIP passes full dsfcar.validate() with zero problems.
        pkg_path = self.tmp / "checked.dsfcar"
        with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_STORED) as zf:
            for name, data in members.items():
                zf.writestr(name, data)
        self.assertEqual(dsfcar.validate(pkg_path), [])
        self.assertEqual(m["car"]["sha256"], dsfcar.sha256(sp_bytes))

        # Tampered manifest sha256 is still rejected by _validate_car_members.
        bad_m = json.loads(json.dumps(m))
        bad_m["car"]["sha256"] = "0" * 64
        probs = worker_py._validate_car_members(bad_m, sp_bytes, members)
        self.assertTrue(any("SHA-256" in p for p in probs), probs)

    def _make_synthetic_backdrop_inputs(self, count: int) -> tuple[dict, list, object, object, object]:
        import numpy as np

        from dsfforza.formats import dds as dds_fmt

        w, h = gui_assets.PICTURE_SIZE
        fake_stats = {
            i + 1: {"Picture1": f'"car_{i}"', "Manufacturer": str(10 + i), "Model": str(100 + i)} for i in range(count)
        }
        pics = []
        for i in range(count):
            arr = np.zeros((h, w, 4), dtype=np.uint8)
            arr[..., 0] = (40 + i * 25) & 255
            arr[..., 1] = (90 + i * 15) & 255
            arr[..., 2] = (140 + i * 10) & 255
            arr[..., 3] = 255
            dds_bytes = dds_fmt.dds_file(arr.tobytes(), w, h, mips=1, fourcc=b"DXT5")
            _, _, px = dds_fmt.decode_dds(dds_bytes)
            im = np.frombuffer(bytes(px), dtype=np.uint8).reshape(h, w, 4)
            pics.append((f"car_{i}", dds_bytes, im))
        ref_rgb = np.full((h, w, 3), 100, dtype=np.int16)
        ref_known = np.ones((h, w), dtype=bool)
        glyph_masks = np.zeros((count, h, w), dtype=bool)
        for i in range(count):
            glyph_masks[i, 20 : 40 + i, 10:50] = True
        return fake_stats, pics, ref_rgb, ref_known, glyph_masks

    def test_parallel_backdrop_chunks_match_single_worker_bit_for_bit(self) -> None:
        import numpy as np

        w, h = gui_assets.PICTURE_SIZE
        (self.game / "Install").mkdir(parents=True, exist_ok=True)
        (self.game / "media").mkdir(parents=True, exist_ok=True)
        gui_sp = self.game / "Install" / "gui.sp"
        fonts = self.game / "media" / "Fonts.fchunk"
        gui_sp.write_bytes(b"fake-gui-sp")
        fonts.write_bytes(b"fake-fonts")

        out_a, out_b = self.tmp / "single" / "out", self.tmp / "parallel" / "out"
        for root in (out_a, out_b):
            lua = root / "lua-src" / "LuaScripts.copy" / "vehiclestats" / "vehiclestats.lua"
            lua.parent.mkdir(parents=True, exist_ok=True)
            lua.write_text("-- stats\n", encoding="utf-8")

        fake_stats, pics, ref_rgb, ref_known, glyph_masks = self._make_synthetic_backdrop_inputs(6)

        def fake_fit(task: tuple[list[int], np.ndarray, np.ndarray]) -> tuple[np.ndarray, float]:
            sids, _im, _gm = task
            sid = sids[0] if sids else 0
            mask = np.zeros((h, w), dtype=bool)
            mask[60:180, 200 + sid * 15 : 240 + sid * 15] = True
            return mask, 0.99

        with (
            mock.patch.object(gui_assets, "_vanilla_picture_records", return_value=pics),
            mock.patch.object(gui_assets, "vanilla_stats", return_value=fake_stats),
            mock.patch.object(gui_assets, "_multi_maker_dxt5_ref", return_value=(ref_rgb, ref_known)),
            mock.patch.object(gui_assets, "_vanilla_glyph_masks", return_value=(glyph_masks, 6, 6)),
            mock.patch.object(gui_assets, "_fit_backdrop_car", side_effect=fake_fit),
            mock.patch.dict("os.environ", DSF_GAME_DIR=str(self.game)),
        ):
            # The desktop recovery path and the web worker must see the same mocks.
            with (
                worker_py._with_out_paths(out_a / "cache"),
                mock.patch.multiple(
                    gui_assets.backdrop,
                    _vanilla_picture_records=gui_assets._vanilla_picture_records,
                    vanilla_stats=gui_assets.vanilla_stats,
                    _multi_maker_dxt5_ref=gui_assets._multi_maker_dxt5_ref,
                    _vanilla_glyph_masks=gui_assets._vanilla_glyph_masks,
                    _fit_backdrop_car=gui_assets._fit_backdrop_car,
                ),
            ):
                gui_assets.vanilla_backdrop(gui_sp, jobs=1, rebuild=True)

            prep = worker_py.backdrop_prepare(self.game, out_b / "cache")
            self.assertFalse(prep["cached"])
            self.assertEqual(prep["count"], 6)

            mask_stride = (w * h + 7) // 8
            dds_offsets, pos = [], 0
            for ln in prep["dds_lengths"]:
                dds_offsets.append(pos)
                pos += ln

            def run_slice(idxs: list[int], *, send_ref: bool) -> dict:
                dds_part = b"".join(
                    prep["dds_blob"][dds_offsets[i] : dds_offsets[i] + prep["dds_lengths"][i]] for i in idxs
                )
                glyph_part = b"".join(prep["glyph_bits"][i * mask_stride : (i + 1) * mask_stride] for i in idxs)
                return worker_py.backdrop_chunk(
                    self.game,
                    out_b / "cache",
                    idxs,
                    [prep["sids_list"][i] for i in idxs],
                    dds_part,
                    [prep["dds_lengths"][i] for i in idxs],
                    glyph_part,
                    w,
                    h,
                    ref_rgb_bytes=prep["ref_rgb_bytes"] if send_ref else None,
                    ref_known_bytes=prep["ref_known_bytes"] if send_ref else None,
                    ref_id=prep["ref_id"],
                )

            chunks = [
                run_slice([4, 5], send_ref=True),
                run_slice([0, 1], send_ref=False),
                run_slice([2, 3], send_ref=False),
            ]
            fin = worker_py.backdrop_finalize(
                [i for c in chunks for i in c["indices"]],
                [r for c in chunks for r in c["recalls"]],
                b"".join(c["packed_masks"] for c in chunks),
            )
            self.assertTrue(fin["ok"])
            self.assertEqual((fin["count"], fin["kept"]), (6, 6))

            plan = worker_py.prewarm_plan(self.game, [], out_b / "cache", include_backdrop=True)
            self.assertTrue(plan["ok"] and plan["backdrop_cached"] and not plan["backdrop_needed"])

        for fname in (
            gui_assets.BACKDROP_CACHE,
            gui_assets.BACKDROP_COV_CACHE,
            gui_assets.BACKDROP_FILLED_CACHE,
            gui_assets.BACKDROP_FILLED_META_CACHE,
        ):
            self.assertEqual(
                (out_b / "cache" / "gui" / fname).read_bytes(),
                (out_a / "cache" / "gui" / fname).read_bytes(),
                f"{fname} differed between single-worker and parallel backdrop!",
            )

    def test_backdrop_obs_bits_skips_double_dds_decode_and_matches_dds_path(self) -> None:
        import numpy as np

        from dsfforza.formats import dds as dds_fmt

        w, h = 16, 8
        pics = []
        glyph_masks = []
        for idx in range(4):
            rgba = np.zeros((h, w, 4), dtype=np.uint8)
            rgba[..., :3] = 20 + idx * 10
            rgba[..., 3] = 255
            rgba[2:6, 3 + idx : 7 + idx, 0] = 220
            raw_dds = dds_fmt.dds_file(rgba.tobytes(), w, h, mips=1, fourcc=b"DXT5")
            pics.append((f"car_{idx}", raw_dds, rgba))
            glyph_masks.append(np.zeros((h, w), dtype=bool))
        stats = {10 + i: {"Picture1": f'"car_{i}"', "Manufacturer": "1", "Model": str(i)} for i in range(4)}
        gui_sp = self.game / "Install" / "gui.sp"
        fonts = self.game / "media" / "Fonts.fchunk"
        gui_sp.parent.mkdir(parents=True, exist_ok=True)
        fonts.parent.mkdir(parents=True, exist_ok=True)
        gui_sp.write_bytes(b"gui-stub")
        fonts.write_bytes(b"fonts-stub")

        out_c = self.tmp / "bd_obs"
        vstats = out_c / "lua-src" / "LuaScripts.copy" / "vehiclestats" / "vehiclestats.lua"
        vstats.parent.mkdir(parents=True, exist_ok=True)
        vstats.write_text("-- stub\n", encoding="utf-8")

        def fake_fit_obs(_sp, sids, obs_car, _obs_valid):
            return obs_car.copy(), 1.0 if sids else 0.0

        with (
            mock.patch.object(gui_assets, "_vanilla_picture_records", return_value=pics),
            mock.patch.object(gui_assets, "vanilla_stats", return_value=stats),
            mock.patch.object(
                gui_assets,
                "_multi_maker_dxt5_ref",
                return_value=(np.full((h, w, 3), 25, dtype=np.int16), np.ones((h, w), dtype=bool)),
            ),
            mock.patch.object(gui_assets, "_vanilla_glyph_masks", return_value=(glyph_masks, 4, 4)),
            mock.patch.object(gui_assets, "_fit_backdrop_car_obs", side_effect=fake_fit_obs),
            mock.patch.dict("os.environ", DSF_GAME_DIR=str(self.game)),
        ):
            prep = worker_py.backdrop_prepare(self.game, out_c / "cache", include_dds=False)
            self.assertNotIn("dds_blob", prep)
            self.assertIn("obs_car_bits", prep)
            self.assertIn("obs_valid_bits", prep)

            # backdrop_chunk with obs_car_bits/obs_valid_bits must NOT call decode_dds!
            with mock.patch.object(dds_fmt, "decode_dds", side_effect=AssertionError("must not re-decode DDS")):
                chunk = worker_py.backdrop_chunk(
                    self.game,
                    out_c / "cache",
                    [0, 1, 2, 3],
                    prep["sids_list"],
                    None,
                    None,
                    None,
                    w,
                    h,
                    ref_id=prep["ref_id"],
                    obs_car_bits=prep["obs_car_bits"],
                    obs_valid_bits=prep["obs_valid_bits"],
                )
            self.assertTrue(chunk["ok"])
            self.assertEqual(chunk["recalls"], [1.0, 1.0, 1.0, 1.0])
            worker_py.backdrop_abort()

    def test_install_package_fast_validates_manifest_and_images_and_rejects_swapped_metadata(self) -> None:
        """PR #934 #4: _install_package_fast routes through full dsfcar.read_for_install validation
        and never skips manifest/image validation or trusts unbound UID/sound metadata."""
        from dsfforza.build import car_manager, dsfcar

        worker_py.clear_caches()
        base_pkg = _make_package(self.tmp, "CarA", version=1)
        manifest, car_sp, images = dsfcar.read(base_pkg)
        car_sha = manifest["car"]["sha256"]
        fake_uids_b64 = car_manager._encode_uids(frozenset())
        fake_sids_b64 = car_manager._encode_sound_ids(frozenset())

        # 1. Malformed manifest inside ZIP must be rejected even with supplied uids_b64/sound_ids_b64.
        bad_manifest_pkg = self.tmp / "bad_manifest.dsfcar"
        bad_m = json.loads(json.dumps(manifest))
        bad_m["names"]["display"] = ""  # invalid empty display name
        with zipfile.ZipFile(bad_manifest_pkg, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr(dsfcar.MANIFEST, json.dumps(bad_m))
            zf.writestr(dsfcar.CAR, car_sp)
            for k, v in images.items():
                zf.writestr(k, v)

        mgr = car_manager.Manager(self.game)
        with (
            mock.patch.object(mgr, "require_plugin"),
            self.assertRaises(ValueError),
        ):
            worker_py._install_package_fast(
                mgr,
                bad_manifest_pkg,
                force=True,
                uids_b64=fake_uids_b64,
                sound_ids_b64=fake_sids_b64,
                car_sp_sha256=car_sha,
            )

        # 2. Invalid image payload inside ZIP must be rejected even with supplied metadata.
        bad_img_pkg = self.tmp / "bad_img.dsfcar"
        with zipfile.ZipFile(bad_img_pkg, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr(dsfcar.MANIFEST, json.dumps(manifest))
            zf.writestr(dsfcar.CAR, car_sp)
            for k, v in images.items():
                zf.writestr(k, b"not-a-valid-png" if k == dsfcar.BADGE else v)

        with (
            mock.patch.object(mgr, "require_plugin"),
            self.assertRaises(ValueError),
        ):
            worker_py._install_package_fast(
                mgr,
                bad_img_pkg,
                force=True,
                uids_b64=fake_uids_b64,
                sound_ids_b64=fake_sids_b64,
                car_sp_sha256=car_sha,
            )

    def test_install_unpacked_car_enforces_uid_and_sound_clashes_and_sha_binding(self) -> None:
        """PR #934 #4 / Round 2 #2: _install_unpacked_car NEVER trusts caller-supplied ID lists,
        rejects missing car.sp without an in-worker verified summary, enforces UID/sound clashes
        using verified summary IDs even if caller passes empty lists, and reads WWiseDefault.pck
        from gui_base when staged."""
        from dataclasses import replace

        from dsfforza.build import car_manager, dsfcar

        worker_py.clear_caches()
        pkg = _make_package(self.tmp, "UnpA", version=1)
        manifest, car_sp, _images = dsfcar.read(pkg)
        car_sha = manifest["car"]["sha256"]
        shared_uid = b"\xaa\xbb\xcc\xdd\x11\x22\x33\x44"
        shared_sid = 0x55667788
        empty_uids = car_manager._encode_uids(frozenset())
        empty_sids = car_manager._encode_sound_ids(frozenset())

        mgr = car_manager.Manager(self.game)
        # Seed an already-installed car owning shared_uid and shared_sid.
        mgr.state["ids"]["forza.fh1.Existing"] = 304
        mgr.state["cars"]["forza.fh1.Existing"] = {"id": 304, "version": 1, "enabled": True, "sha256": "1" * 64}
        mgr.state.setdefault("uids", {})["forza.fh1.Existing"] = {
            "sha256": "1" * 64,
            "data": car_manager._encode_uids(frozenset({shared_uid})),
        }
        mgr.state.setdefault("sound_ids", {})["forza.fh1.Existing"] = {
            "sha256": "1" * 64,
            "data": car_manager._encode_sound_ids(frozenset({shared_sid})),
        }
        mgr._set_cached_uids("forza.fh1.Existing", "1" * 64, frozenset({shared_uid}))
        mgr._set_cached_sound_ids("forza.fh1.Existing", "1" * 64, frozenset({shared_sid}))

        folder = mgr.cars_dir / "forza.fh1.UnpA"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / dsfcar.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")

        # 1. Missing car.sp and no in-worker verified summary must ALWAYS fail even if caller
        # supplies matching car_sp_sha256 and ID lists.
        with (
            mock.patch.object(mgr, "require_plugin"),
            self.assertRaises(ValueError),
        ):
            worker_py._install_unpacked_car(
                mgr,
                "forza.fh1.UnpA",
                force=True,
                uids_b64=empty_uids,
                sound_ids_b64=empty_sids,
                car_sp_sha256=car_sha,
            )

        # 2. Cached in-worker summary with shared_uid: caller passing EMPTY uids_b64 must STILL
        # trigger UID clash (both without car.sp and with car.sp on disk).
        base_info = dsfcar.inspect_car_sp(car_sp, collect_uids=True, collect_sound_ids=True, car_sha256=car_sha)
        worker_py._VERIFIED_CAR_SP_SUMMARIES[car_sha] = replace(
            base_info, defined_uids=frozenset({shared_uid}), sound_ids=frozenset()
        )
        with (
            mock.patch.object(mgr, "require_plugin"),
            self.assertRaisesRegex(SystemExit, "UID clash"),
        ):
            worker_py._install_unpacked_car(
                mgr,
                "forza.fh1.UnpA",
                force=True,
                uids_b64=empty_uids,
                sound_ids_b64=empty_sids,
                car_sp_sha256=car_sha,
            )

        # 3. Cached in-worker summary with shared_sid: caller passing EMPTY sound_ids_b64 must STILL
        # trigger Wwise sound ID clash (even with car.sp present on disk).
        (folder / dsfcar.CAR).write_bytes(car_sp)
        worker_py._VERIFIED_CAR_SP_SUMMARIES[car_sha] = replace(
            base_info, defined_uids=frozenset(), sound_ids=frozenset({shared_sid})
        )
        with (
            mock.patch.object(mgr, "require_plugin"),
            self.assertRaisesRegex(SystemExit, "Wwise sound ID clash"),
        ):
            worker_py._install_unpacked_car(
                mgr,
                "forza.fh1.UnpA",
                force=True,
                uids_b64=empty_uids,
                sound_ids_b64=empty_sids,
                car_sp_sha256=car_sha,
            )

        # 4. With cache cleared and real car.sp on disk (or in .staging), inspects car.sp cleanly
        # and ignores bogus caller-supplied uids/sound_ids/sha256.
        worker_py.clear_caches()
        with (
            mock.patch.object(mgr, "require_plugin"),
            mock.patch.object(mgr, "save"),
        ):
            worker_py._install_unpacked_car(
                mgr,
                "forza.fh1.UnpA",
                force=True,
                uids_b64=car_manager._encode_uids(frozenset({shared_uid})),
                sound_ids_b64=car_manager._encode_sound_ids(frozenset({shared_sid})),
                car_sp_sha256="0" * 64,
            )
        self.assertIn("forza.fh1.UnpA", mgr.state["cars"])

        # 5. Staged Manager uses gui_base (/game), not stage (/stage), for vanilla WWiseDefault.pck checks.
        stage_dir = self.tmp / "stage"
        stage_dir.mkdir()
        staged_mgr = car_manager.Manager(
            stage_dir,
            archive=self.game / "Install" / "dngvehicles.sp",
            gui_base=self.game,
        )
        seen_game_args: list[Path] = []

        def fake_archive_sound_ids(_archive: Path, *, game: Path | None = None):
            assert game is not None
            seen_game_args.append(game)
            return frozenset({shared_sid})

        with (
            mock.patch.object(car_manager, "archive_sound_ids", side_effect=fake_archive_sound_ids),
            self.assertRaisesRegex(SystemExit, "Wwise sound ID clash"),
        ):
            staged_mgr._check_sound_clashes("forza.fh1.UnpA", frozenset({shared_sid}))
        self.assertEqual(seen_game_args, [self.game])

    def test_read_builder_version_cached_resolves_worktree_gitdir_and_clears(self) -> None:
        """PR #934 nit: linked-worktree .git file gitdir: resolution & clear_caches() reset."""
        import dsfforza
        from dsfforza.build import builder_version

        fake_repo = self.tmp / "wt_repo"
        fake_git = self.tmp / "main_git" / "worktrees" / "wt_repo"
        fake_repo.mkdir(parents=True)
        fake_git.mkdir(parents=True)
        (fake_repo / "VERSION").write_text("0.5.0\n", encoding="utf-8")
        (fake_repo / ".git").write_text(f"gitdir: {fake_git}\n", encoding="utf-8")
        (fake_git / "HEAD").write_text("ref: refs/heads/a\n", encoding="utf-8")
        (fake_git / "index").write_bytes(b"idx1")

        self.assertEqual(worker_py._resolve_git_dir(fake_repo), fake_git)

        calls = 0
        orig_read = builder_version.read

        def counting_read():
            nonlocal calls
            calls += 1
            return f"git v{calls}"

        counting_read.__module__ = "dsfforza.build.builder_version"
        worker_py.clear_caches()
        with (
            mock.patch.object(dsfforza, "REPO", fake_repo),
            mock.patch.object(builder_version, "read", counting_read),
        ):
            v1 = worker_py._read_builder_version_cached()
            v2 = worker_py._read_builder_version_cached()
            self.assertEqual((v1, v2, calls), ("git v1", "git v1", 1))
            # Mutate worktree HEAD -> invalidates cache automatically.
            (fake_git / "HEAD").write_text("ref: refs/heads/branch-two\n", encoding="utf-8")
            v3 = worker_py._read_builder_version_cached()
            self.assertEqual((v3, calls), ("git v2", 2))
            # clear_caches() also resets the memo.
            worker_py.clear_caches()
            v4 = worker_py._read_builder_version_cached()
            self.assertEqual((v4, calls), ("git v3", 3))
        _ = orig_read

    def test_staged_apply_manager_emits_traffic_lua_seeds_ini_and_deletes_stale_traffic(self) -> None:
        """Issue #1087: staged apply_manager emits traffic.lua, seeds plugins/dsfcars.ini,
        and emits deletes for removed dsfcars/traffic/* files (plus empty dsfcars/generated/)."""
        from types import SimpleNamespace

        from dsfforza.build import runtime_traffic, traffic

        pkgs = self.tmp / "traffic-pkgs"
        pkgs.mkdir()
        pkg_a, pkg_b = _make_package(pkgs, "TRF_A_10"), _make_package(pkgs, "TRF_B_10")

        (self.game / car_manager.PLUGIN).write_bytes(
            b"MZ\0DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages archive.slots\0"
            + runtime_traffic.MARKER
            + b"\0"
        )
        (self.game / traffic.PLUGIN_INI).write_text("[archive]\nvehicle_slots=50\n[traffic]\nruntime_pool=0\n", "utf-8")
        (self.game / traffic.AI_FILE).parent.mkdir(parents=True, exist_ok=True)
        (self.game / traffic.AI_FILE).write_bytes(b"AIEX-STUB")

        mgr = car_manager.Manager(self.game, log=lambda *_: None)
        with mgr.batch():
            key_a = mgr.install(pkg_a)
            tc = traffic.TrafficControl(mgr)
            tc.set_traffic([key_a], on=False)
            tc.pin([key_a], [6, 9])
            tc.t["iv"] = {"ports": False, "per_region": 12}
            tc.t["ambient"] = {"on": True, "default": {"ports": "fill"}}

        # Seed stale pools.bin and static redirect from an earlier state on disk.
        (self.game / runtime_traffic.POOL_FILE).parent.mkdir(parents=True, exist_ok=True)
        (self.game / runtime_traffic.POOL_FILE).write_bytes(b"STALE-POOLS")
        (self.game / traffic.AI_COPY).write_bytes(b"OLD-STATIC-AI")
        (self.game / traffic.AI_SLOTS).write_text("35\n", encoding="utf-8")
        car_gui.set_redirect(self.game, traffic.AI_FILE, traffic.AI_COPY)

        # 1. With [traffic] runtime_pool=0 in plugins/dsfcars.ini, _seed_staging copies dsfcars.ini
        # so TrafficControl sees runtime_pool=0 (static path -> unlinks pools.bin) and vehicle_slots=50.
        stage1 = self.tmp / "stage-traffic-static"
        observed: list[tuple[bool, int]] = []

        def fake_plan(tc_self):
            slots = traffic.plugin_slots(
                tc_self.m.game, car_manager.plugin_capabilities(tc_self.m.game / car_manager.PLUGIN)
            )
            observed.append((tc_self.live_pools(), slots))
            tc_self.planned_slots = slots
            ai = SimpleNamespace(edits=SimpleNamespace(ranges={0: b"x"}, lists={}), to_bytes=lambda: b"NEW-STATIC-AI")
            return ai, []

        with mock.patch.object(traffic.TrafficControl, "plan", fake_plan):
            res1 = worker_py.apply_manager(
                self.game, [{"type": "install", "package": pkg_b.name}], pkgs, out_dir=stage1
            )
        self.assertTrue(res1["ok"], res1.get("error"))
        self.assertEqual(observed, [(False, 50)])

        traffic_lua_rel = traffic.TRAFFIC_LUA.as_posix()
        self.assertIn(traffic_lua_rel, res1["writes"])
        lua_text = (stage1 / traffic.TRAFFIC_LUA).read_text(encoding="utf-8")
        for needle in ("traffic = false", "regions = { 6, 9 }", "ports = false", "per_region = 12"):
            self.assertIn(needle, lua_text)

        self.assertIn(runtime_traffic.POOL_FILE.as_posix(), res1["deletes"])
        self.assertIn(traffic.AI_COPY.as_posix(), res1["writes"])
        self.assertIn(traffic.AI_SLOTS.as_posix(), res1["writes"])
        self.assertEqual((stage1 / traffic.AI_SLOTS).read_text(encoding="utf-8"), "50\n")

        # 2. Switch runtime_pool=1 -> live pools write pools.bin, unlink static AI + .slots,
        # and unlink dsfcars/generated/redirect.txt (leaving an empty dsfcars/generated/ dir in stage!).
        (self.game / traffic.PLUGIN_INI).write_text("[archive]\nvehicle_slots=50\n[traffic]\nruntime_pool=1\n", "utf-8")
        stage2 = self.tmp / "stage-traffic-live"
        with mock.patch.object(runtime_traffic, "build", return_value=(b"DSFPOOL2-LIVE", [])):
            res2 = worker_py.apply_manager(self.game, [{"type": "disable", "key": key_a}], out_dir=stage2)
        self.assertTrue(res2["ok"], res2.get("error"))
        self.assertIn(traffic_lua_rel, res2["writes"])
        self.assertIn(runtime_traffic.POOL_FILE.as_posix(), res2["writes"])
        self.assertIn(traffic.AI_COPY.as_posix(), res2["deletes"])
        self.assertIn(traffic.AI_SLOTS.as_posix(), res2["deletes"])
        self.assertIn(car_gui.GENERATED.as_posix(), res2["deletes"])

    def test_render_car_images_uses_stock_model_normalization(self) -> None:
        """Issue #1090: _render_car_images matches vanilla plates via gui_assets.stock_model
        (punctuation/spacing/diacritics normalization) in parity with desktop gui_assets.py."""
        worker_py.clear_caches()
        game = self.tmp / "norm-plate-game"
        (game / "Install").mkdir(parents=True)
        (game / "Install" / "gui.sp").write_bytes(b"gui")
        (game / "media").mkdir(parents=True)
        (game / "media" / "Fonts.fchunk").write_bytes(b"fonts")
        (game / "Locale" / "English").mkdir(parents=True)
        (game / "Locale" / "English" / "global.fchunk").write_bytes(b"loc")

        vanilla_plate_img = gui_assets.Image(16, 8, bytearray(16 * 8 * 4))
        vanilla_plate_img.kind = "plate"
        vanilla_badge_img = gui_assets.Image(16, 16, bytearray(16 * 16 * 4))
        vanilla_badge_img.kind = "badge"
        synth_plate_img = gui_assets.Image(12, 6, bytearray(12 * 6 * 4))
        synth_plate_img.kind = "plate"

        # Vanilla strings use accented "TT RS COUPÉ" while Forza car text has unaccented "TT RS COUPE".
        makes = {"AUDI": (0x1001, "ID:MAKE")}
        models = {("AUDI", "TT RS COUP\u00c9"): (0x2002, "ID:MODEL")}
        seen_compose: list[tuple[object, object]] = []

        def fake_vanilla_glyph(_sheet, _recs, code, kind):
            if kind == "badge" and code == 0x1001:
                return vanilla_badge_img
            if kind == "plate" and code == 0x2002:
                return vanilla_plate_img
            return None

        def fake_compose(_rendered, badge, plate, _backdrop):
            seen_compose.append((badge, plate))
            return gui_assets.Image(4, 4, bytearray(4 * 4 * 4))

        with (
            mock.patch.object(worker_py._RENDER_CACHE, "get_template", return_value=b"tpl"),
            mock.patch.object(worker_py._RENDER_CACHE, "get_ui", return_value=(object(), "ui-k")),
            mock.patch.object(
                worker_py._RENDER_CACHE,
                "get_car_text",
                return_value={"make": "AUDI", "model": "TT RS COUPE", "family": None, "year": 2010},
            ),
            mock.patch.object(worker_py._RENDER_CACHE, "get_logo", return_value=None),
            mock.patch.object(worker_py._RENDER_CACHE, "get_emblem", return_value=dds()),
            mock.patch.object(worker_py._RENDER_CACHE, "get_backdrop", return_value=object()),
            mock.patch.object(worker_py._RENDER_CACHE, "get_fonts", return_value=(object(), {})),
            mock.patch.object(gui_assets, "read_strings", return_value={1: "stub"}),
            mock.patch.object(gui_assets, "vanilla_codes", return_value=(makes, models)),
            mock.patch.object(gui_assets, "vanilla_glyph", side_effect=fake_vanilla_glyph),
            mock.patch.object(gui_assets, "badge_glyph", return_value=vanilla_badge_img),
            mock.patch.object(gui_assets, "maker_badge", return_value=vanilla_badge_img),
            mock.patch.object(gui_assets, "nameplate", return_value=synth_plate_img),
            mock.patch.object(gui_assets, "render_car", return_value=object()),
            mock.patch.object(gui_assets, "compose_picture", side_effect=fake_compose),
            mock.patch.object(gui_assets, "picture_dds", return_value=dds()),
            mock.patch.object(gui_assets, "preview_rgba", return_value=bytearray(4 * 4 * 4)),
        ):
            worker_py._render_car_images(
                {"media": "AUD_TTRS_10", "game": "FH1", "spool_id": 1},
                game / "Install" / "dngvehicles.sp",
                self.tmp / "chunk.bin",
                game,
                [],
                render_picture=True,
                render_preview_png=False,
            )

        self.assertEqual(len(seen_compose), 1)
        self.assertIs(seen_compose[0][0], vanilla_badge_img)
        self.assertIs(seen_compose[0][1], vanilla_plate_img)
        worker_py.clear_caches()


class Fh4WebWorkerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(mock.patch.dict("os.environ"))
        self.tmp = Path(tempfile.mkdtemp(prefix="dsff-web-fh4-"))
        self.game = self.tmp / "game"
        self.cache = self.tmp / "out" / "cache"
        archive(self.game / "Install" / "dngvehicles.sp", [1, 2, 62, 266])
        plugin(self.game)
        worker_py.clear_caches()

    def tearDown(self) -> None:
        worker_py.clear_caches()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_fh4_db(self, path: Path, *, full: bool = True) -> Path:
        import contextlib
        import sqlite3

        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            extra = ", IsOpenWheel INT, VisibleOnlyIfOwned INT" if full else ""
            db.execute(
                "CREATE TABLE Data_Car ("
                "Id INT, MediaName TEXT, Year INT, MakeID INT, DisplayName TEXT, ModelShort TEXT, "
                "FrontTireWidthMM INT, FrontTireAspect INT, FrontWheelDiameterIN INT, "
                f"RearTireWidthMM INT, RearTireAspect INT, RearWheelDiameterIN INT{extra})"
            )
            if full:
                db.execute(
                    "CREATE TABLE List_UpgradeTireCompound ("
                    "Ordinal INT, IsStock INT, TireModelName TEXT, WetTireModelName TEXT, SnowTireModelName TEXT)"
                )
                db.execute("CREATE TABLE List_UpgradeMotor (MotorID INT, Ordinal INT, IsStock INT)")
                db.execute(
                    "CREATE TABLE Data_Motor (MotorID INT, NumRPMEntriesArray INT, TorqueCurveFullThrottleID INT)"
                )
                db.execute("CREATE TABLE List_UpgradeEngine (EngineID INT, Ordinal INT, IsStock INT)")
                db.execute("CREATE TABLE Data_Drivetrain (DrivetrainID INT)")
                db.execute("CREATE TABLE List_TorqueCurve (TorqueCurveID INT, NumTorqueValues INT)")
                db.execute("CREATE TABLE List_CarMake (ID INT, IconPathLarge TEXT, IconPath TEXT)")
            vals = (
                424,
                "MAZ_RX7_97",
                1997,
                1,
                "RX-7",
                "RX-7",
                225,
                50,
                16,
                225,
                50,
                16,
                *([] if not full else [0, 0]),
            )
            placeholders = ",".join("?" * len(vals))
            db.execute(f"INSERT INTO Data_Car VALUES ({placeholders})", vals)
            if full:
                db.execute("INSERT INTO List_UpgradeTireCompound VALUES (424, 1, 'c', 'c', 'c')")
                db.execute("INSERT INTO List_CarMake VALUES (1, '', '')")
        return path

    def test_classify_fh4_sources_and_discover_notes_when_db_missing(self) -> None:
        fh4_cars = self.tmp / "fh4" / "media" / "cars"
        fh4_cars.mkdir(parents=True)
        with zipfile.ZipFile(fh4_cars / "MAZ_RX7_97.zip", "w") as z:
            z.writestr("dummy.txt", b"ok")

        # Media alone without decrypted DB reports a clear note and skips cleanly.
        res = worker_py.discover(self.game, [str(fh4_cars)], self.cache)
        self.assertTrue(res["ok"])
        self.assertIsNotNone(res["fh4"])
        self.assertEqual(res["fh4"]["archives"], 1)
        self.assertIsNone(res["fh4"]["db"])
        self.assertTrue(any("SQLite" in n for n in res["notes"]))

        # Adding a full FH4 SQLite DB classifies it without producing disc warnings.
        db_path = self._make_fh4_db(self.tmp / "fh4_gamedb.slt", full=True)
        isos, pkgs, _, _, disc_notes = worker_py.classify_forza_files([str(fh4_cars), str(db_path)])
        self.assertEqual(isos, [])
        self.assertEqual(pkgs, [])
        self.assertEqual(disc_notes, [])

        cars, found_db, _, info, _ = worker_py.classify_fh4_sources([str(fh4_cars), str(db_path)])
        self.assertEqual(cars, fh4_cars)
        self.assertEqual(found_db, db_path)
        self.assertEqual(info["db_kind"], "full")

    def test_discover_fh4_merges_and_caches_roster_rows(self) -> None:
        from dsfforza.build import fh4 as fh4_build

        fh4_cars = self.tmp / "fh4" / "media" / "cars"
        fh4_cars.mkdir(parents=True)
        with zipfile.ZipFile(fh4_cars / "MAZ_RX7_97.zip", "w") as z:
            z.writestr("dummy.txt", b"ok")
        en_zip = fh4_cars.parent / "stripped" / "stringtables" / "EN.zip"
        en_zip.parent.mkdir(parents=True)
        en_zip.write_bytes(b"PK")
        db_path = self._make_fh4_db(self.tmp / "fh4_gamedb.slt", full=True)

        fake_scene = mock.Mock(ordinal=424)
        fake_strings = mock.Mock()
        fake_strings.names.return_value = ("Mazda", "RX-7", "RX-7")

        with (
            mock.patch.object(fh4_build, "check_shared_inputs"),
            mock.patch.object(fh4_build, "reader", return_value={}),
            mock.patch.object(fh4_build, "scene_file", return_value=fake_scene) as scene_mock,
            mock.patch.object(fh4_build, "_player_scene", return_value=True),
            mock.patch.object(fh4_build, "_strings", return_value=fake_strings),
        ):
            res1 = worker_py.discover(self.game, [str(fh4_cars), str(db_path)], self.cache)
            self.assertTrue(res1["ok"])
            self.assertEqual(len(res1["cars"]), 1)
            row = res1["cars"][0]
            self.assertEqual(row["key"], "forza.fh4.MAZ_RX7_97")
            self.assertEqual(row["game"], "FH4")
            self.assertEqual(row["source_label"], "FH4")
            self.assertEqual(row["make"], "MAZDA")
            self.assertEqual(row["model"], "RX-7")
            self.assertEqual(row["year"], 1997)
            self.assertEqual(row["source"]["ordinal"], 424)
            self.assertEqual(scene_mock.call_count, 1)

            # Second discover hits cache/fh4-roster.json and does not reopen car ZIPs.
            res2 = worker_py.discover(self.game, [str(fh4_cars), str(db_path)], self.cache)
            self.assertEqual(len(res2["cars"]), 1)
            self.assertEqual(scene_mock.call_count, 1)

    def test_build_car_fh4_packages_and_validates_with_builder_and_multi_emblem(self) -> None:
        from dsfforza.build import car_package
        from dsfforza.build import fh4 as fh4_build

        fh4_cars = self.tmp / "fh4" / "media" / "cars"
        fh4_cars.mkdir(parents=True)
        db_path = self._make_fh4_db(self.tmp / "fh4_gamedb.slt", full=True)
        fake_sp = car_sp(self.tmp / "built.sp", car=1, host=266)
        fake_spec = {
            "media": "MAZ_RX7_97",
            "ordinal": 424,
            "make": "Mazda",
            "model": "RX-7",
            "year": 1997,
            "host": 266,
            "tyre": [225, 50, 16],
            "tyre_model": "c",
            "provenance": "fh4_gamedb.slt + EN.zip",
            "speed_kmh": None,
            "tach_rpm": None,
            "rear_tyre": [225, 50, 16],
            "host_free": True,
        }

        def fake_run(_cars, run_dir, _spec, _db, **_kwargs):
            run_dir.mkdir(parents=True, exist_ok=True)
            chunk = run_dir / "MAZ_RX7_97.chnk"
            chunk.write_bytes(b"chunk")
            (run_dir / "report.json").write_text(json.dumps({"handling": {"bars": {"speed": 0.6}}}), encoding="utf-8")
            return chunk, self.game / "Install" / "dngvehicles.sp", {"speed": 0.6}

        fake_images = {
            dsfcar.PICTURE: dds(),
            dsfcar.BADGE: png(58, 58),
            dsfcar.PLATE: png(98, 34),
            dsfcar.EMBLEM: dds(),
        }

        with (
            mock.patch.object(fh4_build, "reader", return_value={}),
            mock.patch.object(fh4_build, "_strings", return_value=mock.Mock()),
            mock.patch.object(fh4_build, "_stock_car", return_value=(fake_spec, {})),
            mock.patch.object(fh4_build, "run", side_effect=fake_run),
            mock.patch.object(fh4_build, "_release_car"),
            mock.patch.object(car_package, "make_bytes", return_value=(1, fake_sp)),
            mock.patch.object(worker_py, "_render_fh4_car_images", return_value=("MAZDA", fake_images, None)),
        ):
            job = {
                "media": "MAZ_RX7_97",
                "game": "FH4",
                "game_dir": str(self.game),
                "cache": str(self.cache),
                "fh4_cars": str(fh4_cars),
                "fh4_db": str(db_path),
                "builder": "release v0.9.0",
            }
            res = worker_py.build_car({**job, "unpack_only": True, "car_compression": "off"})
            _check_compression_modes(self, self.tmp, job, fake_sp)

        self.assertTrue(res["ok"], res.get("error"))
        self.assertEqual(res["key"], "forza.fh4.MAZ_RX7_97")
        self.assertEqual(res["manifest"]["source"]["game"], "FH4")
        self.assertEqual(res["manifest"]["source"]["builder"], "release v0.9.0")
        self.assertIn("hud.multi_emblem", res["manifest"]["requires"])
        self.assertIsNotNone(res["members"])
        self.assertIn(dsfcar.CAR, res["members"])
        self.assertIn(dsfcar.EMBLEM, res["members"])


if __name__ == "__main__":
    unittest.main()
