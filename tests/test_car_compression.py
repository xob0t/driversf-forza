"""Tests for format-level DSFZ v1 car.sp compression across Python, dsfcar, car_manager, and Web Builder."""

from __future__ import annotations

import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_car_package import leaf, node, vsct_record

from dsfforza import REPO
from dsfforza.build import car_compression, car_manager, car_package, dsfcar, install
from dsfforza.formats import vehicle_spool
from dsfforza.formats.chnk import ENTRY, Entry, write_chunk


def _make_plain_car_sp(
    tmp: Path,
    *,
    model_id: int = 1,
    host: int = 205,
    pad_bytes: int = 0,
    with_names: bool = False,
) -> tuple[bytes, Path, Path]:
    """Build a valid synthetic plain car.sp (v3 or v4 if pad_bytes pushes past 2.5 MiB)."""
    vo3d = leaf("VO3D", struct.pack("<I", model_id) + b"\x00" * 12)
    vsvh = leaf("VSVH", struct.pack("<I", model_id) + b"\x00" * 12)
    spid = leaf("SPID", struct.pack("<I", model_id) + b"\x00" * 12)
    upvh = leaf("UPVH", b"\x00" * 0x14 + struct.pack("<I", model_id) + b"\x00" * 8)
    nonr = node("NONR", [vo3d, vsvh, spid, upvh], align=4)

    def make_mdxn(fill_byte: bytes, uid: bytes, extra: int = 0) -> Entry:
        texc = node("TEXC", [leaf("UIDC", uid + fill_byte * (56 + extra), align=4)], align=4)
        drsp = node("DRSP", [texc], align=4)
        return node("MDXN", [drsp], align=4)

    def make_vehc(kids: list[Entry], name: str | None) -> Entry:
        e = node("VEHC", kids)
        if name is not None:
            e.name = name
            e.name_raw = name.encode("ascii")
        return e

    vehc0 = make_vehc([make_mdxn(b"\x11", b"\x01" * 8, pad_bytes), nonr], "veh0" if with_names else None)
    vehc1 = make_vehc([make_mdxn(b"\x22", b"\x02" * 8)], "veh1" if with_names else None)
    vehc2 = make_vehc([make_mdxn(b"\x33", b"\x03" * 8)], "veh2" if with_names else None)

    chnk_path = tmp / "TEST_Car.chnk"
    with chnk_path.open("wb") as f:
        write_chunk(f, io.BytesIO(), [vehc0, vehc1, vehc2], 3, {})

    vsct_payload = b"VSCT" + struct.pack("<HH", 1, 3) + b"".join(vsct_record(host, b"host") for _ in range(3))
    ssic = node("SSIC", [node("NONR", [leaf("VSCT", vsct_payload)], align=4)])
    dsf_path = tmp / "dngvehicles.sp"
    with dsf_path.open("wb") as f:
        write_chunk(f, io.BytesIO(), [ssic], 3, {})

    _, plain = car_package.make_bytes(chnk_path, None, host, dsf_path)
    return plain, chnk_path, dsf_path


class TestDsfzCodec(unittest.TestCase):
    def test_roundtrip_v3_and_names(self):
        with tempfile.TemporaryDirectory() as td:
            for with_names in (False, True):
                plain, _, _ = _make_plain_car_sp(Path(td), with_names=with_names)
                comp = car_compression.compress_car_sp(plain)
                self.assertTrue(car_compression.is_compressed(comp))
                self.assertFalse(car_compression.is_compressed(plain))
                self.assertEqual(car_compression.decompress_car_sp(comp), plain)
                # Mode 'off' returns plain bytes unchanged (or decompresses DSFZ back to plain).
                self.assertEqual(car_compression.compress_car_sp(plain, "off"), plain)
                self.assertEqual(car_compression.compress_car_sp(comp, "off"), plain)

    def test_roundtrip_v4_large_vehicle(self):
        with tempfile.TemporaryDirectory() as td:
            plain, _, _ = _make_plain_car_sp(Path(td), pad_bytes=vehicle_spool.STATIC_READ_BUFFER + 0x10000)
            comp = car_compression.compress_car_sp(plain)
            self.assertLess(len(comp), len(plain) // 10)
            info = car_compression.parse_dsfz(comp)
            self.assertEqual(info.root_version, vehicle_spool.EXTENDED_VERSION)
            self.assertEqual(car_compression.decompress_car_sp(comp), plain)
            summary = dsfcar.inspect_car_sp(comp)
            self.assertTrue(summary.compressed)
            self.assertEqual(summary.version, vehicle_spool.EXTENDED_VERSION)
            self.assertEqual(summary.buffer_capability, vehicle_spool.CAPABILITY)
            reqs = dsfcar.shader_requirements(comp, summary=summary)
            self.assertIn(car_compression.CAPABILITY, reqs)
            self.assertIn(vehicle_spool.CAPABILITY, reqs)

    def test_corrupt_streams_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            plain, _, _ = _make_plain_car_sp(Path(td), with_names=True)
            comp = car_compression.compress_car_sp(plain)
            info = car_compression.parse_dsfz(comp)

            # Bad format_version
            bad = bytearray(comp)
            struct.pack_into("<I", bad, 4, 2)
            with self.assertRaises(ValueError):
                car_compression.parse_dsfz(bad)

            # Bad codec
            bad = bytearray(comp)
            struct.pack_into("<I", bad, 8, 99)
            with self.assertRaises(ValueError):
                car_compression.parse_dsfz(bad)

            # Non-zero flags
            bad = bytearray(comp)
            struct.pack_into("<I", bad, 20, 1)
            with self.assertRaises(ValueError):
                car_compression.parse_dsfz(bad)

            # Corrupt CRC-32
            bad = bytearray(comp)
            crc_off = car_compression.DSFZ_HEADER.size + car_compression.DSFZ_ENTRY.size - 4
            bad[crc_off] ^= 1
            with self.assertRaises(ValueError):
                car_compression.decompress_car_sp(bad)
            self.assertTrue(dsfcar.car_sp_problems(bytes(bad), 1, 205))

            # Forged NONR size
            bad = bytearray(comp)
            nonr_off = car_compression.DSFZ_HEADER.size + ENTRY.size
            struct.pack_into("<I", bad, nonr_off, info.entries[0].nonr_size + 4)
            with self.assertRaises(ValueError):
                car_compression.decompress_car_sp(bad)

            # Trailing garbage on DEFLATE stream
            bad = bytearray(comp) + b"\x00"
            e0_size_off = car_compression.DSFZ_HEADER.size + ENTRY.size + 8
            struct.pack_into("<I", bad, e0_size_off, info.entries[0].stored_size + 1)
            with self.assertRaises(ValueError):
                car_compression.decompress_car_sp(bad)

            # Mismatched uncompressed name
            bad = bytearray(comp)
            bad[info.entries[0].name_offset] ^= 0xFF
            with self.assertRaises(ValueError):
                car_compression.decompress_car_sp(bad)

    def test_dsfcar_and_sp_uids_parity(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plain, _, _ = _make_plain_car_sp(root, with_names=True)
            comp = car_compression.compress_car_sp(plain)

            self.assertEqual(dsfcar.car_sp_problems(comp, 1, 205), [])
            uids_comp = car_manager.sp_uids(comp)
            self.assertEqual(uids_comp, {b"\x01" * 8, b"\x02" * 8, b"\x03" * 8})
            self.assertEqual(uids_comp, car_manager.sp_uids(plain))
            comp_file = root / "car.sp"
            comp_file.write_bytes(comp)
            self.assertEqual(car_manager.sp_uids(comp_file), uids_comp)

            # Missing capability in manifest.requires must be rejected.
            manifest = {
                "format": dsfcar.FORMAT,
                "format_version": dsfcar.FORMAT_VERSION,
                "key": "forza.fh1.TEST_Car",
                "version": 1,
                "car": {"file": dsfcar.CAR, "sha256": dsfcar.sha256(comp), "model_id": 1, "host": 205},
                "names": {
                    "display": "Test Car",
                    "make": "Test",
                    "model": "Car",
                    "family": None,
                    "year": 2010,
                    "maker_group": "Test",
                },
                "garage": {"speed": 0.5, "strength": 0.5, "drift": 0.5},
                "images": {},
                "requires": list(dsfcar.PIPELINE_REQUIRES),
            }
            with self.assertRaises(ValueError):
                dsfcar.write(root / "bad.dsfcar", manifest, comp, {})

            manifest["requires"] = [*dsfcar.PIPELINE_REQUIRES, car_compression.CAPABILITY]
            pkg_path = dsfcar.write(root / "good.dsfcar", manifest, comp, {})
            self.assertEqual(dsfcar.validate(pkg_path), [])
            read_m, read_sp, _ = dsfcar.read(pkg_path)
            self.assertEqual(read_sp, comp)
            self.assertIn(car_compression.CAPABILITY, read_m["requires"])

    def test_install_space_and_cli_option(self):
        build_c, game_c = install.space_needed(100, reusing=True, compression="deflate")
        build_p, game_p = install.space_needed(100, reusing=True, compression="off")
        self.assertLess(game_c, game_p)
        self.assertLess(build_c, build_p)
        args = install.build_parser().parse_args(["--car-compression", "off"])
        self.assertEqual(args.car_compression, "off")
        args_default = install.build_parser().parse_args([])
        self.assertEqual(args_default.car_compression, "deflate")

    @mock.patch.dict("os.environ")
    def test_web_builder_supports_deflate_and_off(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("_test_web_worker_py", REPO / "web" / "worker_py.py")
        assert spec and spec.loader
        worker_py = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker_py)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plain, _, dsf_path = _make_plain_car_sp(root, with_names=True)
            game = root / "game"
            (game / "Install").mkdir(parents=True)
            (game / "Install" / "dngvehicles.sp").write_bytes(dsf_path.read_bytes())
            cache = root / "cache"
            cache.mkdir()

            def fake_worker(job_path: Path) -> int:
                job = json.loads(job_path.read_text(encoding="utf-8"))
                Path(job["chunk"]).write_bytes(b"FAKE")
                Path(job["report"]).write_text(
                    json.dumps(
                        {
                            "ok": True,
                            "media": job["media"],
                            "game": job["game"],
                            "spool_id": 1,
                            "host": 205,
                            "entry": {
                                "media": job["media"],
                                "game": job["game"],
                                "name": "Test Car (2010)",
                                "year": 2010,
                                "spool_id": 1,
                                "host": 205,
                                "handling": {"bars": {"Speed": 0.5, "Strength": 0.5, "Drift": 0.5}},
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                return 0

            base_job = {
                "media": "TEST_Car_10",
                "game": "FH1",
                "year": 2010,
                "games": "FH1",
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
                "spool_id": 1,
                "game_dir": str(game),
                "cache": str(cache),
                "isos": [],
                "builder": "test",
                "unpack_only": True,
                "render_picture": False,
                "render_preview_png": False,
            }
            with (
                mock.patch("dsfforza.build.port_batch.worker", side_effect=fake_worker),
                mock.patch("dsfforza.build.car_package.make_bytes", return_value=(1, plain)),
                mock.patch.object(
                    worker_py,
                    "_render_car_images",
                    return_value=({"make": "TEST", "model": "CAR", "family": None, "year": 2010}, "TEST", {}, None),
                ),
            ):
                res_default = worker_py.build_car(base_job)
                res_off = worker_py.build_car({**base_job, "car_compression": "off"})

            self.assertTrue(res_default["ok"], res_default.get("error"))
            self.assertTrue(res_off["ok"], res_off.get("error"))
            sp_default = res_default["members"][dsfcar.CAR]
            sp_off = res_off["members"][dsfcar.CAR]
            self.assertTrue(car_compression.is_compressed(sp_default))
            self.assertFalse(car_compression.is_compressed(sp_off))
            self.assertEqual(car_compression.decompress_car_sp(sp_default), sp_off)
            self.assertIn(car_compression.CAPABILITY, res_default["manifest"]["requires"])
            self.assertNotIn(car_compression.CAPABILITY, res_off["manifest"]["requires"])

        html = (REPO / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (REPO / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="setting-car-compression"', html)
        self.assertIn("car_compression: state.carCompression", app_js)

    def test_fh4_package_and_saturated_pool_avoid_nested_slot_deadlock(self):
        """#1070: fh4.package passes parallel=False under build_package's outer jobpool slot,
        and compress_car_sp never blocks in jobpool.acquire when the caller already holds a slot."""
        import concurrent.futures
        import os

        from dsfforza.build import fh4, jobpool

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Build a plain car.sp larger than the 128 KiB parallel threshold.
            plain, _, _ = _make_plain_car_sp(root, with_names=True, pad_bytes=140_000)
            self.assertGreaterEqual(len(plain), 128 << 10)
            expected = car_compression.compress_car_sp(plain, "deflate", parallel=False)

            # 1. fh4.package() passes parallel=False to compress_car_sp().
            seen: list[dict] = []

            def fake_compress(raw, mode, **kwargs):
                seen.append({"mode": mode, **kwargs})
                return raw

            spec = fh4.Spec("TEST_Car_10", 1, "Test", "Car", 2010, 205, [255, 35, 19], "street", "test", None, None)
            with (
                mock.patch("dsfforza.build.car_package.make_bytes", return_value=(1, plain)),
                mock.patch("dsfforza.build.car_compression.compress_car_sp", side_effect=fake_compress),
                mock.patch("dsfforza.build.fh4.images", return_value={}),
                mock.patch("dsfforza.build.dsfcar.write", return_value=root / "packages" / "x.dsfcar"),
                mock.patch("dsfforza.build.dsfcar.validate", return_value=[]),
            ):
                fh4.package(None, None, root, None, spec, None, {}, compression="deflate")
            self.assertEqual(seen, [{"mode": "deflate", "parallel": False}])

            # 2. Even with parallel=True, two concurrent callers holding every slot of a 2-slot
            # pool finish without deadlocking and produce bit-exact compressed output.
            pool_dir = root / "pool"
            pool_dir.mkdir()
            with (
                mock.patch.dict(os.environ, {jobpool.POOL_ENV: str(pool_dir), jobpool.RAM_ENV: "off"}),
                mock.patch.object(jobpool, "size", return_value=2),
            ):
                s1 = jobpool.try_acquire("worker1", folder=pool_dir, total=2)
                s2 = jobpool.try_acquire("worker2", folder=pool_dir, total=2)
                assert s1 is not None and s2 is not None
                try:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as tp:
                        f1 = tp.submit(car_compression.compress_car_sp, plain, "deflate", parallel=True)
                        f2 = tp.submit(car_compression.compress_car_sp, plain, "deflate", parallel=True)
                        self.assertEqual(f1.result(timeout=15), expected)
                        self.assertEqual(f2.result(timeout=15), expected)
                finally:
                    s1.release()
                    s2.release()


if __name__ == "__main__":
    unittest.main()
