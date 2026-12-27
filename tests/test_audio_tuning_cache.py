"""Round-trip synthetic disc and DLC mounts without any source media or decoder."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_discs import FH1, FM4, _disc, _zip
from tests.test_dlc_sound import ENGINES, LOD1, _et, _fake_decode, _fsb, _ht, _setup

from dsfforza.convert import engine_sound as es
from dsfforza.formats import forza_audio as fa


class TestTuningCache(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "sound"
        self.disc, self.pack = _setup(self.root)
        self.pack_dir = self.cache / "fm4" / "dlc" / es.package_content_id(self.pack)
        self.enterContext(mock.patch.object(fa, "vgmstream_path", return_value=None))
        self.decode = self.enterContext(mock.patch.object(fa, "decode_bank", side_effect=_fake_decode))

    def test_cache_command_and_cross_game_before_nearest(self):
        files = {
            f"{ENGINES}/EngineTuning.zip": _zip({"DISC_Car_01_ET.xml": _et({"Exhaust": "X_HT.xml"})}),
            f"{ENGINES}/HarmonicTuning.zip": _zip({"X_HT.xml": _ht("X.fsb", "ExhaustL", 1000)}),
            f"{ENGINES}/DSPTuning.zip": _zip({"X_DSP.xml": b"<dsp/>"}),
            "Media/audio/cars/CarModelTuning.zip": _zip({"X_CM.xml": b"<model/>"}),
            f"{LOD1}/X.fsb": _fsb("fh1"),
        }
        fh1 = _disc(self.root / "another.iso", FH1, files=files)
        es.main(
            [
                "cache-tuning",
                "--cache",
                str(self.cache),
                "--iso",
                str(fh1),
                "--iso",
                str(self.disc),
                "--dlc",
                str(self.pack.parent),
            ]
        )
        folder = self.cache / "fh1" / "tuning"
        for path, data in files.items():
            if path.endswith(".zip"):
                self.assertEqual((folder / Path(path).name).read_bytes(), data)
        self.assertTrue((self.pack_dir / "tuning/enginetuning/POR_959_87_ET.xml").is_file())
        tuning = fa.Tuning([fa.DirSource(folder, folder.parent)])
        self.assertEqual(tuning.dsp["x_dsp.xml"][1](), b"<dsp/>")
        self.assertEqual(tuning.car_model["x_cm.xml"][1](), b"<model/>")
        # The command only needs to add tuning to an existing bank cache.
        self.assertFalse((folder.parent / "X.fsb").exists())
        for game, car in [("fh1", "DISC_Car_01"), ("fm4", "DISC_Car_00")]:
            es.forza_engine(car, game, [fh1, self.disc], self.cache)
        self.disc.unlink()
        fh1.unlink()
        self.decode.reset_mock()
        own = es.forza_engine("DISC_Car_01", "fh1", [], self.cache)
        cross = es.forza_engine("DISC_Car_01", "fm4", [], self.cache)
        nearest = es.forza_engine("DISC_Car_02", "fm4", [], self.cache)
        self.assertNotIn("et_substitute", own)
        self.assertEqual(cross["et_substitute"], "DISC_Car_01_ET.xml from the FH1 discs")
        self.assertEqual(cross["emissions"]["Exhaust"]["loops"][0].name, "fh1")
        self.assertIn("DISC_Car_00_ET.xml", nearest["et_substitute"])
        self.assertEqual(nearest["emissions"]["Exhaust"]["loops"][0].name, "disc exhaust")
        self.decode.assert_not_called()

    def test_automatic_population_preserves_mount_order_without_source_paths(self):
        disc2 = _disc(
            self.root / "second.iso",
            FM4,
            2,
            2,
            files={
                f"{ENGINES}/HarmonicTuning/Pack_Amb_HT.xml": _ht("Other.fsb", "EngineAmbient", 1000),
                f"{LOD1}/6T0_959_Amb.fsb": _fsb("disc two"),
                f"{ENGINES}/EngineTuning/SECOND_ET.xml": _et({"Exhaust": "Second_HT.xml"}),
                f"{ENGINES}/HarmonicTuning/Second_HT.xml": _ht("Second.fsb", "ExhaustL", 3500),
                f"{LOD1}/Second.fsb": _fsb("second"),
            },
        )
        self.pack = self.pack.rename(self.pack.with_name("renamed.pack"))
        images = [disc2, self.disc]
        es.forza_engine("POR_959_87", "fm4", images, self.cache, package=self.pack)
        es.forza_engine("SECOND", "fm4", images, self.cache)
        for path in [*images, self.pack]:
            path.unlink()
        self.decode.reset_mock()
        package = r"C:\foreign\renamed.pack"
        with mock.patch.object(fa.Source, "__init__", side_effect=AssertionError("opened live source")):
            cached = es.forza_engine("POR_959_87", "fm4", [], self.cache, package=package)
            second = es.forza_engine("SECOND", "fm4", [], self.cache)
        self.assertEqual(cached["emissions"]["Exhaust"]["loops"][0].name, "disc exhaust")
        self.assertEqual(cached["emissions"]["EngineAmbient"]["loops"][0].name, "pack ambient")
        self.assertEqual(second["emissions"]["Exhaust"]["loops"][0].name, "second")
        self.decode.assert_not_called()
        # A lower-priority bank must not fill a hole in the selected pack.
        (self.cache / "fm4/6T0_959_Amb.fsb").write_bytes(_fsb("disc two"))
        (self.pack_dir / "6T0_959_Amb.fsb").unlink()
        with self.assertRaisesRegex(LookupError, "6T0_959_Amb.fsb"):
            es.forza_engine("POR_959_87", "fm4", [], self.cache, package=package)
        with self.assertRaisesRegex(LookupError, "DLC tuning"):
            es.forza_engine("POR_959_87", "fm4", [], self.cache, package="unknown.pack")

    def test_incomplete_mount_cannot_change_tuning_or_emissions(self):
        with self.assertRaisesRegex(LookupError, "cached tuning"):
            es.forza_engine("DISC_Car_00", "fm4", [], self.cache)
        es.forza_engine("DISC_Car_00", "fm4", [self.disc], self.cache)
        for rel in ("tuning/enginetuning.zip", "tuning/harmonictuning.zip", "Shared_Int.fsb"):
            path = self.cache / "fm4" / rel
            path.unlink()
            with self.assertRaisesRegex(LookupError, path.name):
                es.forza_engine("DISC_Car_00", "fm4", [], self.cache)
            es.forza_engine("DISC_Car_00", "fm4", [self.disc], self.cache)
            self.assertTrue(path.is_file())
        es.forza_engine("POR_959_87", "fm4", [self.disc], self.cache, package=self.pack)
        (self.pack_dir / "tuning/enginetuning/POR_959_87_ET.xml").unlink()
        with self.assertRaisesRegex(LookupError, "POR_959_87_ET.xml"):
            es.forza_engine("POR_959_87", "fm4", [], self.cache, package=self.pack)
