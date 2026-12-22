"""Desktop FH4 source selection, mixed staging and failure safety."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tests.test_fh4_db import CARS, MAKES

from dsfforza.build import fh4, fh4_install, install, install_ops


class DesktopFH4Test(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cars = self.root / "media" / "cars"
        self.cars.mkdir(parents=True)
        for name in ("Shared", "MAZ_RX7_97", "B"):
            (self.cars / (name + ".zip")).touch()
        self.reader = self.enterContext(patch.object(fh4, "reader"))
        self.strings = self.cars.parent / "stripped/stringtables/EN.zip"
        self.strings.parent.mkdir(parents=True)
        with zipfile.ZipFile(self.strings, "w") as z:
            z.writestr("Data_Car.str", CARS)
            z.writestr("List_CarMake.str", MAKES)
        self.emblem = self.cars.parent / "ui/textures/data_bound/Anthem.zip"
        self.emblem.parent.mkdir(parents=True)
        with zipfile.ZipFile(self.emblem, "w") as z:
            z.writestr("Icons/Anthem-Logo-Vert.swatchbin", b"logo")
        self.stage = self.root / "new"
        self.db = self.root / "db.slt"

    def args(self, *options):
        return install.build_parser().parse_args(
            ["--build-only", "--fh4", str(self.root), "--fh4-db", str(self.db), *options]
        )

    def selection(self, *options):
        with patch.object(fh4_install, "fh4_db") as db:
            db.has_powertrain.return_value = True
            return fh4_install.select(self.args(*options))

    def test_pc_only_does_not_search_default_discs(self):
        args = self.args()
        run = install.Run(args, None)
        with patch.object(fh4_install, "fh4_db"), patch.object(run, "check_disc_inputs") as discs:
            problems, _, count = run.check_build_inputs()
        self.assertEqual((problems, count), ([], 2))
        discs.assert_not_called()
        self.assertTrue(run.fh4_selection.discover)
        self.assertEqual(run.fh4_selection.disc_names, [])
        self.assertIsNone(self.selection("--iso", "disc.iso").disc_names)

    def test_shared_inputs_fail_in_preflight_before_stock_discovery(self):
        with patch.object(fh4_install, "fh4_db"), patch.object(fh4, "stock") as stock:
            run = install.Run(self.args(), None)
            self.reader.side_effect = ValueError("wrong reader")
            self.assertIn("wrong reader", run.check_build_inputs()[0][0])
            self.reader.side_effect = None
            self.emblem.unlink()
            self.assertIn("Anthem.zip", run.check_build_inputs()[0][0])
            self.strings.unlink()
            self.assertIn("EN.zip", run.check_build_inputs()[0][0])
            stock.assert_not_called()
        self.assertEqual(self.selection("--car", "B@fm4", "--iso", "disc.iso").names, [])

    def test_hires_emblem_and_missing_title_member(self):
        hires = self.cars.parent / "ui/textures/hires/data_bound/Anthem.zip"
        hires.parent.mkdir(parents=True)
        self.emblem.rename(hires)
        self.assertEqual(self.selection("--car", "B").names, ["B"])
        with zipfile.ZipFile(hires, "w") as z:
            z.writestr("other", b"")
        with self.assertRaisesRegex(ValueError, "Anthem-Logo-Vert"):
            self.selection("--car", "B")

    def test_explicit_sources_and_case_insensitive_priority(self):
        path = self.root / "cars.txt"
        path.write_text("MAZ_RX7_97@fh4 # also requested by name\nB@fm4\nC\n", encoding="utf-8")
        args = ("--iso", "a.iso", "--list", str(path), "--car", "maz_rx7_97")
        chosen = self.selection(*args)
        self.assertEqual(chosen.names, ["MAZ_RX7_97"])
        self.assertEqual(chosen.disc_names, ["B@FM4", "C"])
        run = install.Run(self.args(*args, "--jobs", "1"), None, isos=[Path("a.iso")], fh4_selection=chosen)
        run.vanilla_archive = Path("original.sp")
        argv = run.port_batch_argv(self.stage, [])
        self.assertNotIn("--list", argv)
        self.assertNotIn("maz_rx7_97", argv)
        self.assertIn("B@FM4", argv)
        self.assertIn("C", argv)

    def test_wrong_sources_are_not_replaced_by_default_roster(self):
        for args in [
            ("--car", "missing@fh4", "--iso", "a.iso"),
            ("--car", "B", "--car", "B@fh1", "--iso", "a.iso"),
            ("--car", "B@fh1"),
            ("--car", "B@unknown"),
        ]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.selection(*args)
        with patch.object(fh4_install, "fh4_db") as db:
            db.has_powertrain.return_value = False
            with self.assertRaisesRegex(ValueError, "full FH4"):
                fh4_install.select(self.args())

    def package(self, folder, game, media):
        packages = folder / "packages"
        packages.mkdir(parents=True)
        (packages / f"forza.{game.lower()}.{media}.dsfcar").write_bytes(b"payload")
        car = {"game": game, "media": media}
        manifest = {"vanilla_sha256": install_ops.VANILLA_ARCHIVE_SHA256, "cars": [car]}
        if game != "FH4":
            manifest.update(created="2026-12-22", batch={"id_policy": "asi"}, probe_ids=[1])
        (folder / "dngvehicles.json").write_text(json.dumps(manifest), encoding="utf-8")
        (folder / "batch-report.json").write_text(json.dumps({"ok": [car]}), encoding="utf-8")

    def test_publish_keeps_both_sources_and_report(self):
        self.package(self.stage / "fh4", "FH4", "A")
        self.package(self.stage, "FH1", "B")
        fh4_install.publish(self.stage, mixed=True)
        files, manifest = install_ops.check_build_packages(self.stage)
        self.assertEqual(len(files), 2)
        self.assertEqual(manifest["created"], "2026-12-22")
        self.assertEqual(manifest["batch"], {"id_policy": "asi"})
        self.assertNotIn("probe_ids", manifest)
        self.assertEqual([c["media"] for c in manifest["cars"]], ["B", "A"])
        run = install.Run(self.args(), None)
        run.read_report(self.stage)
        self.assertEqual(run.summary.built, 2)

    def test_mixed_build_stage_counts_fh4_once_without_changing_disc_rate(self):
        args = self.args("--iso", "disc.iso", "--car", "B", "--car", "C", "--out", str(self.stage))
        reporter = install.Reporter()
        run = install.Run(args, reporter, game=self.root, fh4_selection=self.selection("--iso", "disc.iso"))

        def discs(_dirs, _exclude):
            reporter.event("convert", todo=["C"], reused=["D"])
            reporter.event("car_done", media="C", report={"ok": True})
            reporter.event("merge", cars=2)

        with (
            patch.dict(install.os.environ),
            patch.object(fh4_install, "build", return_value=["B"]),
            patch.object(run, "build_discs", side_effect=discs),
            patch.object(fh4_install, "publish"),
            patch.object(install, "promote", return_value=self.stage),
        ):
            run.build()
        self.assertEqual(reporter.states["build"], ("done", "2 converted, 1 reused, 0 failed"))
        self.assertEqual(reporter.tracker.converted, 1)

    def test_duplicate_edition_rejected_before_publishing(self):
        self.package(self.stage / "fh4", "FH4", "A")
        self.package(self.stage, "FH1", "a")
        with self.assertRaisesRegex(ValueError, "still contains"):
            fh4_install.publish(self.stage, mixed=True)
        self.assertEqual(len(install_ops.check_build_packages(self.stage / "fh4")[0]), 1)

    def test_fleet_failure_does_not_replace_previous_build(self):
        out = self.root / "build"
        self.package(out, "FH1", "BEFORE")
        args = self.args("--car", "B", "--out", str(out))
        run = install.Run(args, None, game=self.root, fh4_selection=self.selection("--car", "B"))
        with (
            patch.dict(install.os.environ),
            patch.object(fh4_install, "build", side_effect=ValueError("bad archive")),
            self.assertRaisesRegex(install.StageError, "bad archive"),
        ):
            run.build()
        self.assertEqual(install_ops.check_build_packages(out)[1]["cars"][0]["media"], "BEFORE")
