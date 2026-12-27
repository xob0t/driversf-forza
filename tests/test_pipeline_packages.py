"""port_batch --packages (write_packages) and install.py's package install, without a real build."""

import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dsfforza.build import dsfcar, install, install_display, pack_reuse, port_batch
from dsfforza.game import gui_assets


class WritePackagesTest(unittest.TestCase):
    def setUp(self):
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.out / port_batch.PACKAGES).mkdir()
        self.args = argparse.Namespace(iso=None, packages=True)
        self.cars = [{"media": "CAR_A_10"}, {"media": "CAR_B_10"}]
        self.events = []

    def progress(self, event, **data):
        self.events.append((event, data))

    def fake_pack(self, written: list[str], seen_builders: list | None = None):
        def pack(build, media, out_dir, isos=None, *, builder=None):
            self.assertEqual((build, media), (self.out, ["CAR_A_10", "CAR_B_10"]))
            self.assertEqual(out_dir, self.out / (port_batch.PACKAGES + ".new"))  # staged, swapped in whole
            self.assertIsInstance(isos, list)  # the build's disc images (gui_isos): names and logos
            if seen_builders is not None:
                seen_builders.append(builder)
            out_dir.mkdir(parents=True, exist_ok=True)
            paths = []
            for name in written:
                (out_dir / name).write_bytes(b"new")
                paths.append(out_dir / name)
            return paths

        return pack

    def test_writes_a_whole_new_set(self):
        folder = self.out / port_batch.PACKAGES
        (folder / "forza.fh1.GONE_10.dsfcar").write_bytes(b"old")
        names = ["forza.fh1.CAR_A_10.dsfcar", "forza.fh1.CAR_B_10.dsfcar"]
        timings = {}
        seen: list = []
        with mock.patch.object(dsfcar, "pack", side_effect=self.fake_pack(names, seen)):
            port_batch.write_packages(self.args, self.out, self.cars, timings, self.progress, builder="release v0.3.2")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), names)
        self.assertFalse((self.out / (port_batch.PACKAGES + ".new")).exists())
        self.assertEqual(timings["packages"], 2)
        self.assertEqual(seen, ["release v0.3.2"])
        self.assertEqual(self.events[0], ("packages", {"cars": 2}))

    def test_a_failure_leaves_no_packages(self):
        """Reported, not raised (the build stands); no package of this or an earlier build is
        left for an install to take, and the report says why."""
        folder = self.out / port_batch.PACKAGES
        (folder / "forza.fh1.CAR_A_10.dsfcar").write_bytes(b"old")
        for side_effect in (ValueError("no VO3D"), self.fake_pack(["forza.fh1.CAR_A_10.dsfcar"])):
            timings = {}
            with mock.patch.object(dsfcar, "pack", side_effect=side_effect):
                port_batch.write_packages(self.args, self.out, self.cars, timings, self.progress)
            self.assertIn("packages_error", timings)
            self.assertFalse(folder.exists())
            self.assertFalse((self.out / (port_batch.PACKAGES + ".new")).exists())
            self.assertEqual(self.events[-1][0], "packages_failed")
        self.assertIn("1 packages for 2 cars", timings["packages_error"])


class PackageProblemTest(unittest.TestCase):
    def setUp(self):
        self.build = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cars = [{"media": "CAR_A_10", "game": "FH1"}, {"media": "CAR_B_10", "game": "FM4"}]
        (self.build / "dngvehicles.json").write_text(json.dumps({"cars": cars}))
        (self.build / "batch-report.json").write_text(json.dumps({"timings_s": {"packages": 2}}))
        (self.build / "packages").mkdir()

    def add(self, key: str) -> None:
        (self.build / "packages" / f"{key}.dsfcar").write_bytes(b"x")

    def test_problems(self):
        self.assertIn("no car packages", install.package_problem(self.build))
        self.add("forza.fh1.CAR_A_10")
        self.assertIn("1 cars without a package", install.package_problem(self.build))
        self.add("forza.fm4.CAR_B_10")
        self.assertIsNone(install.package_problem(self.build))
        self.add("forza.fh1.OTHER_10")
        self.assertIn("1 packages of other cars", install.package_problem(self.build))
        (self.build / "packages" / "forza.fh1.OTHER_10.dsfcar").unlink()
        (self.build / "batch-report.json").write_text(json.dumps({"timings_s": {"packages_error": "ValueError: x"}}))
        self.assertIn("failed (ValueError: x)", install.package_problem(self.build))


class InstallFlagsTest(unittest.TestCase):
    def test_install_options_passes_plugin_and_force_over_existing(self):
        """Stage 6 builds InstallOptions for in-process install_ops with the plugin and force."""
        run = install.Run.__new__(install.Run)
        run.args = argparse.Namespace(skip_hook=False, no_write_profile=False, force=False, no_download=False)
        run.game = Path("D:/game")
        run.plugin = Path("out/asi/dsfcars.asi")
        run.record = None
        opts = run.install_options(Path("out/build"), None, None)
        self.assertEqual(opts.asi_path, run.plugin)
        self.assertTrue(opts.write_profile)
        self.assertFalse(opts.force)
        run.record = {"state": "installed"}  # an earlier install, merged or not: replaced
        self.assertTrue(run.install_options(Path("out/build"), None, None).force)

    def test_tracker_shows_the_packages_step(self):
        tracker = install_display.Tracker()
        notes = tracker.handle("packages", cars=3)
        self.assertEqual(notes, [])
        self.assertEqual(tracker.pack_detail(), "writing 3 car packages")
        notes = tracker.handle("packages_failed", error="boom")
        self.assertTrue(any("car packages failed" in text for _, text in notes))


class FinishNoPackReusePicturesTest(unittest.TestCase):
    """port_batch.finish(..., pack=None) with --gui --packages (and --no-archive) writes valid
    picture.dds into every .dsfcar without writing pack/pack.json or duplicating renders."""

    def _fake_gui(self, emblem_dds: bytes):
        class Image:
            def __init__(self, w, h, px):
                self.w, self.h, self.px = w, h, px

        fake_gui = mock.MagicMock()
        fake_gui.Image = Image
        fake_gui.car_texts.return_value = {
            "TEST_Car_10": {"make": "TEST", "model": "CAR", "family": None, "year": 2010}
        }
        fake_gui.dsf_make.return_value = "TEST"
        fake_gui.logo_image.return_value = None
        fake_gui.maker_badge.return_value = Image(32, 32, bytearray(32 * 32 * 4))
        fake_gui.badge_glyph.side_effect = lambda img: img
        fake_gui.picture_plate_keys.return_value = []
        fake_gui.nameplate.return_value = Image(64, 24, bytearray(64 * 24 * 4))
        fake_gui.emblem_texture.return_value = emblem_dds
        fake_gui.CARD_ATLAS_SIZE = (512, 256)
        fake_gui.PICTURE_SIZE = (512, 256)
        fake_gui.CELL = 99
        fake_gui.BADGE_BOX = (98, 56)
        fake_gui.TEXT_BADGE_H = 56
        return fake_gui

    def _setup_build(self, root: Path) -> tuple[Path, Path, Path, Path]:
        import struct

        from tests.test_dsfcar import leaf, node, vehc

        from dsfforza.formats.chnk import write_chunk
        from dsfforza.formats.vehicles import VSCT_RECORD

        out_dir = root / "build"
        work = out_dir / "work"
        work.mkdir(parents=True)
        records = b"".join(VSCT_RECORD.pack(205, 1, 2, 3, b"host", *range(6)) for _ in range(3))
        table = b"VSCT" + struct.pack("<HH", 1, 3) + records
        dsf = root / "dngvehicles.sp"
        with dsf.open("wb") as handle:
            write_chunk(handle, None, [node("SSIC", [node("NONR", [leaf("VSCT", table)], align=4)])])
        with (work / "TEST_Car_10.chnk").open("wb") as handle:
            write_chunk(handle, None, [vehc(1), vehc(None), vehc(None)])
        # Pre-existing stale pack/pack.json from an earlier build must be cleared when pack=None.
        stale_record = out_dir / pack_reuse.FOLDER / pack_reuse.RECORD
        stale_record.parent.mkdir(parents=True, exist_ok=True)
        stale_record.write_text('{"builder": "stale"}\n', encoding="utf-8")
        return dsf, out_dir, work, stale_record

    def _check_finish(self, *, no_archive: bool) -> None:
        import time

        from tests.test_dsfcar import dds

        with tempfile.TemporaryDirectory() as tmp:
            dsf, out_dir, work, stale_record = self._setup_build(Path(tmp))
            pic = bytearray(dds(512, 256, b"DXT5"))
            pic[128:136] = b"RENDERED"
            pic_bytes = bytes(pic)
            gui_calls = 0

            def fake_merge(_dsf, archive, _ok, _work, *_a, write=True, info=None, **_k):
                plan = [{"chunk": str(work / "TEST_Car_10.chnk"), "chunk_id": 1, "spool_id": 1, "host": 205}]
                if info is not None:
                    info.update(written=write, plan=plan)
                if write:
                    archive.write_bytes(b"ARCHIVE")
                else:
                    archive.unlink(missing_ok=True)
                car = {
                    "media": "TEST_Car_10",
                    "game": "FH1",
                    "name": "Test Car (2010)",
                    "year": 2010,
                    "spool_id": 1,
                    "host": 205,
                    "host_name": "host",
                    "sound": {"sound_host": 205},
                    "handling": {"bars": {"Speed": 0.5, "Strength": 0.25, "Drift": 0.75}},
                }
                return [car], []

            def fake_lint(_src, _dsf, cars, _parallel, **_k):
                for c in cars:
                    c["lint"] = "ok"
                return {}

            def fake_gui_build(manifest, gui_out, *_a, cache=None, **_k):
                nonlocal gui_calls
                gui_calls += 1
                self.assertIsNotNone(cache)
                self.assertEqual(cache.images(), {})
                cars = json.loads(Path(manifest).read_text())["cars"]
                gui_out.mkdir(parents=True, exist_ok=True)
                for car in cars:
                    self.assertIsNone(cache.get(car, {}))
                    cache.put(car, {}, pic_bytes, "render")
                cache.keep_images({"k": None})
                return {}

            args = argparse.Namespace(
                gui=True,
                packages=True,
                no_archive=no_archive,
                no_pack_reuse=True,
                wide_glyphs=False,
                root_limit=3003,
                jobs=1,
                id_policy="asi",
                iso=[],
                progress=None,
                clean_work=False,
                verify_pack=False,
            )
            port_args = argparse.Namespace(
                host=None, sound_host=None, textures="dsf", share_host_uids=False, no_cockpit=False
            )
            ok = [{"media": "TEST_Car_10", "game": "FH1", "spool_id": 1, "host": 205, "ok": True}]
            fake_gui = self._fake_gui(dds(512, 256, b"DXT5"))
            with (
                mock.patch.object(port_batch._finish, "merge", side_effect=fake_merge),
                mock.patch.object(port_batch._finish, "lint_all", side_effect=fake_lint),
                mock.patch.object(gui_assets, "build", side_effect=fake_gui_build),
                mock.patch.object(dsfcar, "_gui", return_value=fake_gui),
            ):
                port_batch.finish(args, dsf, out_dir, work, ok, [], port_args, [], {}, time.time(), {}, pack=None)
                pkg = out_dir / port_batch.PACKAGES / "forza.fh1.TEST_Car_10.dsfcar"
                self.assertTrue(pkg.is_file())
                self.assertEqual(dsfcar.validate(pkg), [])
                manifest_out, _, images = dsfcar.read(pkg)

            self.assertEqual(gui_calls, 1)
            self.assertFalse(stale_record.exists())
            self.assertTrue((out_dir / "pack" / "pictures" / "dsfforza_test_car_10.dds").is_file())
            self.assertEqual(set(images), {dsfcar.PICTURE, dsfcar.BADGE, dsfcar.PLATE, dsfcar.EMBLEM})
            self.assertEqual(manifest_out["images"], dsfcar.IMAGE_MEMBERS)
            self.assertEqual(images[dsfcar.PICTURE], pic_bytes)
            self.assertEqual(dsfcar.dds_info(images[dsfcar.PICTURE])[:3], (512, 256, b"DXT5"))
            self.assertEqual((out_dir / "dngvehicles.sp").exists(), not no_archive)

    def test_finish_pack_none_writes_pictures_and_valid_packages(self):
        for no_archive in (False, True):
            with self.subTest(no_archive=no_archive):
                self._check_finish(no_archive=no_archive)


if __name__ == "__main__":
    unittest.main()
