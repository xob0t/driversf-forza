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

from dsfforza.build import car_compression, dsfcar, fh4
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
        self.assertTrue(car_compression.is_compressed(packages[0][1]))
        self.assertFalse(car_compression.is_compressed(archive.read_bytes()[:4]))

    def test_default_compression_dsfz_and_off_opt_out(self):
        compressed_dir = self.root / "compressed"
        plain_dir = self.root / "plain"
        fh4.build_package(self.cars, compressed_dir, SPEC, merged_archive=False)
        fh4.build_package(self.cars, plain_dir, SPEC, compression="off", merged_archive=False)

        (comp_pkg,) = (compressed_dir / "packages").glob("*.dsfcar")
        (plain_pkg,) = (plain_dir / "packages").glob("*.dsfcar")
        self.assertEqual(dsfcar.validate(comp_pkg), [])
        self.assertEqual(dsfcar.validate(plain_pkg), [])

        comp_manifest, comp_sp, _ = dsfcar.read(comp_pkg)
        plain_manifest, plain_sp, _ = dsfcar.read(plain_pkg)
        self.assertTrue(car_compression.is_compressed(comp_sp))
        self.assertFalse(car_compression.is_compressed(plain_sp))
        self.assertTrue(plain_sp.startswith(b"CHNK"))
        self.assertIn(car_compression.CAPABILITY, comp_manifest["requires"])
        self.assertNotIn(car_compression.CAPABILITY, plain_manifest["requires"])
        self.assertEqual(car_compression.decompress_car_sp(comp_sp), plain_sp)

        # Direct fh4.package() also defaults to DSFZ and supports explicit compression="off".
        chunk = plain_dir / "work" / (SPEC.media + ".chnk")
        pkg_default_dir = self.root / "pkg-default"
        pkg_off_dir = self.root / "pkg-off"
        pkg_default_dir.mkdir()
        pkg_off_dir.mkdir()
        backdrop = gui.Image(*gui.PICTURE_SIZE)
        fh4.package(chunk, self.dsf, pkg_default_dir, backdrop, SPEC, dds(), {})
        fh4.package(chunk, self.dsf, pkg_off_dir, backdrop, SPEC, dds(), {}, compression="off")
        (p_def,) = (pkg_default_dir / "packages").glob("*.dsfcar")
        (p_off,) = (pkg_off_dir / "packages").glob("*.dsfcar")
        self.assertEqual(dsfcar.validate(p_def), [])
        self.assertEqual(dsfcar.validate(p_off), [])
        m_def, sp_def, _ = dsfcar.read(p_def)
        m_off, sp_off, _ = dsfcar.read(p_off)
        self.assertTrue(car_compression.is_compressed(sp_def))
        self.assertFalse(car_compression.is_compressed(sp_off))
        self.assertIn(car_compression.CAPABILITY, m_def["requires"])
        self.assertNotIn(car_compression.CAPABILITY, m_off["requires"])
        self.assertEqual(car_compression.decompress_car_sp(sp_def), sp_off)

    def test_cli_car_compression_defaults_and_forwarding(self):
        import json

        p = fh4.parser()
        build_base = ["build", str(self.cars), "--car", SPEC.media, "--db", "db.slt", "--out", str(self.root / "b")]
        fleet_base = ["fleet", str(self.cars), "--manifest", "specs.json", "--out", str(self.root / "f")]
        for base in (build_base, fleet_base):
            self.assertEqual(p.parse_args(base).car_compression, car_compression.DEFAULT)
            self.assertEqual(p.parse_args([*base, "--car-compression", "deflate"]).car_compression, "deflate")
            self.assertEqual(p.parse_args([*base, "--car-compression", "zstd"]).car_compression, "zstd")
            self.assertEqual(p.parse_args([*base, "--car-compression", "zstd-f1"]).car_compression, "zstd-f1")
            self.assertEqual(p.parse_args([*base, "--car-compression", "off"]).car_compression, "off")
            with self.assertRaises(SystemExit):
                p.parse_args([*base, "--car-compression", "lz4"])

        with (
            patch.object(fh4, "specification", return_value=SPEC),
            patch.object(fh4, "build_package") as build_pkg,
        ):
            fh4.main(build_base)
            self.assertEqual(build_pkg.call_args.kwargs["compression"], "deflate")
            fh4.main([*build_base, "--car-compression", "off"])
            self.assertEqual(build_pkg.call_args.kwargs["compression"], "off")

        manifest_path = self.root / "specs.json"
        manifest_path.write_text(
            json.dumps(
                [
                    {
                        "media": SPEC.media,
                        "ordinal": SPEC.ordinal,
                        "make": SPEC.make,
                        "model": SPEC.model,
                        "year": SPEC.year,
                        "host": SPEC.host,
                        "tyre": list(SPEC.tyre),
                        "tyre_model": SPEC.tyre_model,
                        "provenance": SPEC.provenance,
                        "speed_kmh": None,
                        "tach_rpm": None,
                        "rear_tyre": None,
                    }
                ]
            ),
            encoding="utf-8",
        )
        fleet_cli = ["fleet", str(self.cars), "--manifest", str(manifest_path), "--out", str(self.root / "fleet-out")]
        with patch.object(fh4, "fleet") as run_fleet:
            fh4._fleet_command(p.parse_args(fleet_cli))
            self.assertEqual(run_fleet.call_args.kwargs["compression"], "deflate")
            fh4._fleet_command(p.parse_args([*fleet_cli, "--car-compression", "off"]))
            self.assertEqual(run_fleet.call_args.kwargs["compression"], "off")

        # fleet() defaults to deflate and validates invalid modes before creating the output directory.
        bad_out = self.root / "bad-compression"
        with self.assertRaises(ValueError):
            fh4.fleet(self.cars, bad_out, [SPEC], 1, compression="invalid")
        self.assertFalse(bad_out.exists())
        with self.assertRaises(ValueError):
            fh4.build_package(self.cars, bad_out, SPEC, compression="invalid")
        self.assertFalse(bad_out.exists())

        seen_tasks: list[tuple] = []

        class _FakePool:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def imap_unordered(self, _fn, tasks):
                seen_tasks.extend(tasks)
                return [(SPEC.media, None)]

        fleet_out = self.root / "fleet-default"
        with (
            patch("multiprocessing.get_context") as get_ctx,
            patch.object(fh4, "_install_manifest"),
        ):
            get_ctx.return_value.Pool.return_value = _FakePool()
            fh4.fleet(self.cars, fleet_out, [SPEC], 1)
        self.assertEqual(len(seen_tasks), 1)
        self.assertEqual(seen_tasks[0][4], car_compression.DEFAULT)

    def test_stage_accepts_compressed_fh4_package(self):
        import json

        from dsfforza.build import install_ops

        built = self.root / "built"
        fh4.build_package(self.cars, built, SPEC, merged_archive=False)
        (pkg,) = (built / "packages").glob("*.dsfcar")

        base = self.root / "base"
        (base / "packages").mkdir(parents=True)
        (base / "packages" / "forza.fh1.Base_Car.dsfcar").write_bytes(b"placeholder")
        (base / "dngvehicles.json").write_text(
            json.dumps(
                {
                    "cars": [{"game": "FH1", "media": "Base_Car"}],
                    "vanilla_sha256": install_ops.VANILLA_ARCHIVE_SHA256,
                }
            ),
            encoding="utf-8",
        )
        staged = self.root / "staged"
        fh4.stage(base, [pkg], staged)
        staged_pkg = staged / "packages" / pkg.name
        self.assertTrue(staged_pkg.is_file())
        self.assertEqual(dsfcar.validate(staged_pkg), [])
        manifest, sp, _ = dsfcar.read(staged_pkg)
        self.assertTrue(car_compression.is_compressed(sp))
        self.assertIn(car_compression.CAPABILITY, manifest["requires"])

    def test_stage_deduplicates_exact_make_year_model_from_base_packages(self):
        import json
        import zipfile

        from dsfforza.build import install_ops

        spec_595 = replace(SPEC, media="FIA_595SS_68", make="Abarth", model="595 esseesse", year=1968)
        built = self.root / "built-595"
        fh4.build_package(self.cars, built, spec_595, merged_archive=False)
        (pkg,) = (built / "packages").glob("*.dsfcar")

        base = self.root / "base-595"
        (base / "packages").mkdir(parents=True)
        for media, make, model, year in (
            ("FIA_595_68", "ABARTH", "595 ESSEESSE", None),  # null year in car.json must not clobber manifest year
            ("KEEP_Car_99", "ABARTH", "595 ESSEESSE", 1969),
        ):
            with zipfile.ZipFile(base / "packages" / f"forza.fh1.{media}.dsfcar", "w") as zf:
                zf.writestr(
                    dsfcar.MANIFEST,
                    json.dumps({"names": {"make": make, "model": model, "year": year}}),
                )
        (base / "dngvehicles.json").write_text(
            json.dumps(
                {
                    "cars": [
                        {"game": "FH1", "media": "FIA_595_68", "name": "Fiat 595 (1968)", "year": 1968},
                        {"game": "FH1", "media": "KEEP_Car_99", "name": "Fiat 595 (1969)", "year": 1969},
                    ],
                    "vanilla_sha256": install_ops.VANILLA_ARCHIVE_SHA256,
                }
            ),
            encoding="utf-8",
        )
        staged = self.root / "staged-595"
        fh4.stage(base, [pkg], staged)
        manifest = json.loads((staged / "dngvehicles.json").read_text(encoding="utf-8"))
        self.assertEqual(
            [(r["game"], r["media"]) for r in manifest["cars"]],
            [("FH1", "KEEP_Car_99"), ("FH4", "FIA_595SS_68")],
        )

        # Missing names.year on an FH4 addition package must not crash stage().
        data, car_sp, imgs = dsfcar.read(pkg)
        data["names"].pop("year", None)
        no_year_pkg = self.root / "no-year" / pkg.name
        dsfcar.write(no_year_pkg, data, car_sp, imgs)
        staged_no_year = self.root / "staged-no-year"
        fh4.stage(base, [no_year_pkg], staged_no_year)
        manifest_ny = json.loads((staged_no_year / "dngvehicles.json").read_text(encoding="utf-8"))
        self.assertEqual(
            [(r["game"], r["media"]) for r in manifest_ny["cars"]],
            [("FH1", "FIA_595_68"), ("FH1", "KEEP_Car_99"), ("FH4", "FIA_595SS_68")],
        )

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
