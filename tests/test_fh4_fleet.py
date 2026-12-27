"""FH4 standalone and persistent package builds on synthetic vehicle chunks."""

import io
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

from tests.test_car_package import vsct_record
from tests.test_dsfcar import dds, leaf, node, vehc

from dsfforza.build import dsfcar, fh4
from dsfforza.formats import upvh
from dsfforza.formats.vehicles import SSLP_RECORD
from dsfforza.game import gui_assets as gui

SPEC = fh4.Spec("ABC_Car_10", 7, "Example", "Car", 2010, 205, (225, 50, 16), "A", "test", None, None)


class FleetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dsf = self.root / "dngvehicles.sp"
        self.cars = self.root / "media/cars"
        sslp = struct.pack("<2xH24x", 1) + SSLP_RECORD.pack(SPEC.host, 0, 0)
        vsct = b"VSCT" + struct.pack("<HH", 1, 3) + vsct_record(SPEC.host, b"host") * 3
        nonr = node("NONR", [leaf("SSLP", sslp), leaf("VSCT", vsct)], align=4)
        with self.dsf.open("wb") as stream:
            fh4.write_chunk(stream, None, [vehc(SPEC.host), node("SSIC", [nonr])])
            stream.truncate(1 << 20)  # port_batch._trim_chnk_roots retains vanilla roots >= 1 MiB
        self.addCleanup(fh4._package_inputs.cache_clear)
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(fh4.game_paths, "vanilla", return_value=self.dsf))
        self.slot = self.enterContext(patch.object(fh4.jobpool, "acquire"))
        self.enterContext(patch.object(fh4.gentle, "set_idle"))
        self.enterContext(patch.object(fh4.fm, "scene_atlas"))
        car = SimpleNamespace(sections=[], scene=SimpleNamespace(colours={}, gauges={}))
        sheets = SimpleNamespace(private_gauge=None, unresolved=[], raw=None)
        self.enterContext(patch.object(fh4, "read_car", return_value=(car, None, sheets, {})))
        self.enterContext(patch.object(fh4.port_car, "build_car", side_effect=self.convert))
        self.limits = self.enterContext(patch.object(fh4.port_car, "build_limits", wraps=fh4.port_car.build_limits))
        self.enterContext(patch.object(fh4.port_batch.lint, "_populate_lint_ctx_from_vanilla"))
        self.lint = self.enterContext(patch.object(upvh, "lint_vehicle", return_value=0))
        self.standalone_lint = self.enterContext(patch.object(fh4.port_car, "run_lint", return_value=(True, "ok")))
        self.backdrop = self.enterContext(
            patch.object(gui, "vanilla_backdrop_with_coverage", return_value=(gui.Image(*gui.PICTURE_SIZE), None))
        )
        self.emblem = self.enterContext(patch.object(fh4, "emblem", return_value=dds()))
        self.enterContext(patch.object(fh4, "template", return_value=None))
        self.render = self.enterContext(patch.object(gui, "render_car", side_effect=self.render_scene))

    def convert(self, stream, entries, *_args, **_kwargs):
        self.assertEqual(len(entries), 2)
        self.assertEqual(fh4.port_car.clone_vehicle.sslp_records(stream, entries), [(SPEC.host, 0, 0)])
        report = {
            "lights": {"lamps": [{"function": "head"}]},
            "cockpit": {"interior": {"glass_windows": {"side": {}}}},
        }
        return [vehc(1), vehc(None), vehc(None)], report

    def render_scene(self, archive, spool_id):
        if isinstance(archive, tuple):
            vanilla, path = archive
            self.assertEqual(vanilla, self.dsf)
            index = 0
        else:
            path, index = archive, 1  # first clone after the vanilla host
        with path.open("rb") as stream:
            entries = fh4.read_chunk(stream).entries
            model = fh4.car_package.car_id(stream, entries[index])
        self.assertEqual(model, spool_id)
        return gui.Image(32, 16, fill=(model, 64, 128, 255))

    def test_merged_and_chunk_package_parity(self):
        merged, direct = self.root / "merged", self.root / "direct"
        fh4.build_package(self.cars, merged, SPEC, merged_archive=True)
        fh4.build_package(self.cars, direct, SPEC, merged_archive=False)
        archive = merged / "dngvehicles.sp"
        chunk = Path("work") / (SPEC.media + ".chnk")
        self.assertTrue((merged / "dngvehicles.lua").is_file())
        self.assertFalse((direct / "dngvehicles.sp").exists())
        self.assertFalse((direct / "dngvehicles.lua").exists())
        self.standalone_lint.assert_called_once_with(archive, 1, self.dsf, SPEC.host, plain_glass=True)
        self.lint.assert_called_once()
        _, sid, vehc_index, args = self.lint.call_args.args
        self.assertEqual((sid, vehc_index, args.source, args.vanilla), (1, None, SPEC.host, self.dsf))
        self.assertTrue(args.plain_glass)
        self.assertFalse(args.no_sound or args.allow_shared)
        self.assertEqual(self.render.call_args_list, [call(archive, 1), call((self.dsf, direct / chunk), 1)])
        for path in (chunk, Path("garage.png")):
            self.assertEqual((merged / path).read_bytes(), (direct / path).read_bytes())
        packages = [dsfcar.read(next((out / "packages").glob("*.dsfcar"))) for out in (merged, direct)]
        self.assertEqual(packages[0], packages[1])

    def test_worker_reuses_vanilla_across_lint_failure(self):
        from dsfforza.convert import trim_art
        from dsfforza.convert.forza2dsf import wheels

        (self.root / "packages").mkdir()
        self.lint.side_effect = [0, 1, 0]
        names = ["Car_A", "Car_B", "Car_C"]
        caches = (wheels._ARCH_BODY_CACHE, wheels._ARCH_TREE_CACHE, trim_art._SPLIT_TRIM_CACHE)
        for cache in caches:
            self.enterContext(patch.dict(cache, clear=True))
        results = []
        for name in names:
            for cache in caches:
                cache[name] = object()
            results.append(fh4._fleet_worker((self.cars, self.root, replace(SPEC, media=name), None, "off")))
            self.assertFalse(any(caches))
        self.assertEqual(results, [("Car_A", None), ("Car_B", "ValueError: Archive lint failed"), ("Car_C", None)])
        self.assertEqual(self.slot.call_args_list, [call("FH4 " + name, 1400 << 20) for name in names])
        self.assertEqual(self.slot.return_value.__exit__.call_count, 3)
        self.standalone_lint.assert_not_called()
        self.backdrop.assert_called_once()
        self.emblem.assert_called_once_with(self.cars)
        self.limits.assert_called_once()
        self.assertEqual(self.render.call_count, 2)
        self.assertEqual(len(list((self.root / "packages").glob("*.dsfcar"))), 2)

    def test_fleet_hygiene_shared_cache_blas_prewarm_and_vgmstream_cap(self):
        import os

        from dsfforza.convert import fh4_sound

        # _PackageInputs uses shared gui.CACHE (out/cache/gui).
        fh4._package_inputs.cache_clear()
        _ = fh4._package_inputs(self.cars).backdrop
        self.assertEqual(self.backdrop.call_args.kwargs["cache_dir"], gui.CACHE)

        # _limit_blas_threads sets BLAS/OMP env defaults without clobbering an explicit caller override.
        with patch.dict(os.environ, {"OMP_NUM_THREADS": "2"}, clear=False):
            os.environ.pop("OPENBLAS_NUM_THREADS", None)
            os.environ.pop("MKL_NUM_THREADS", None)
            fh4._limit_blas_threads()
            self.assertEqual(os.environ["OPENBLAS_NUM_THREADS"], "1")
            self.assertEqual(os.environ["MKL_NUM_THREADS"], "1")
            self.assertEqual(os.environ["OMP_NUM_THREADS"], "2")

        # _init_fleet_worker seeds backdrop/emblem (zero worker calls) and enforces vgmstream=1 when workers > 1,
        # even if the caller's environment already set a higher or malformed value.
        fh4._package_inputs.cache_clear()
        self.backdrop.reset_mock()
        self.emblem.reset_mock()
        prewarmed_bd = gui.Image(*gui.PICTURE_SIZE)
        prewarmed_emb = dds()
        for ambient in (None, "4", "invalid"):
            with patch.dict(os.environ, {}, clear=False):
                if ambient is None:
                    os.environ.pop(fh4_sound._VGMSTREAM_WORKERS_ENV, None)
                else:
                    os.environ[fh4_sound._VGMSTREAM_WORKERS_ENV] = ambient
                fh4._init_fleet_worker(self.cars, prewarmed_bd, prewarmed_emb, 4)
                self.assertEqual(os.environ.get(fh4_sound._VGMSTREAM_WORKERS_ENV), "1")
                self.assertEqual(fh4_sound._decode_workers(), 1)
                self.assertIs(fh4._package_inputs(self.cars).backdrop, prewarmed_bd)
                self.assertIs(fh4._package_inputs(self.cars).game_emblem, prewarmed_emb)
        self.backdrop.assert_not_called()
        self.emblem.assert_not_called()

        # Single-worker init leaves vgmstream at its default 4 threads; malformed/out-of-range env clamps safely.
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(fh4_sound._VGMSTREAM_WORKERS_ENV, None)
            fh4._init_fleet_worker(self.cars, prewarmed_bd, prewarmed_emb, 1)
            self.assertNotIn(fh4_sound._VGMSTREAM_WORKERS_ENV, os.environ)
            self.assertEqual(fh4_sound._decode_workers(), 4)
            self.assertEqual(fh4_sound._decode_workers(2), 2)
            self.assertEqual(fh4_sound._decode_workers(99), 4)
            for raw, expected in (("abc", 1), ("", 1), ("0", 1), ("-3", 1), ("2", 2), ("99", 4)):
                os.environ[fh4_sound._VGMSTREAM_WORKERS_ENV] = raw
                self.assertEqual(fh4_sound._decode_workers(), expected)
