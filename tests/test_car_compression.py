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

            # Bad format_version (1 and 2 are valid; 0 and 3 are rejected)
            for bad_ver in (0, 3):
                bad = bytearray(comp)
                struct.pack_into("<I", bad, 4, bad_ver)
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


def _make_dds_bytes(fourcc: bytes, body: bytes, magic: bytes = b"DDS ") -> bytes:
    header = bytearray(128)
    header[:4] = magic
    header[84:88] = fourcc
    return bytes(header) + body


def _pack_chnk(entries: list[Entry], version: int = 3) -> bytes:
    buf = io.BytesIO()
    write_chunk(buf, io.BytesIO(), entries, version, {})
    return buf.getvalue()


def _make_rich_car_sp(tmp: Path, *, with_names: bool = False, pad_bytes: int = 0) -> bytes:
    """Build a valid plain car.sp with real DXTC (DXT1 + DXT5), VXCK (stride 28), and IXCK (u16)."""
    model_id = 1
    host = 205
    vo3d = leaf("VO3D", struct.pack("<I", model_id) + b"\x00" * 12)
    vsvh = leaf("VSVH", struct.pack("<I", model_id) + b"\x00" * 12)
    spid = leaf("SPID", struct.pack("<I", model_id) + b"\x00" * 12)
    upvh = leaf("UPVH", b"\x00" * 0x14 + struct.pack("<I", model_id) + b"\x00" * 8)
    nonr = node("NONR", [vo3d, vsvh, spid, upvh], align=4)

    dxt1_body = bytes((i * 37 + 11) & 0xFF for i in range(8 * 64 + (pad_bytes // 16) * 8))
    dxt5_body = bytes((i * 53 + 7) & 0xFF for i in range(16 * 64 + (pad_bytes // 16) * 16))
    vxdt_body = bytes((i * 19 + 3) & 0xFF for i in range(28 * 120))
    ixdt_vals = [0, 1, 2, 65535, 0, 32768, 32767, 65534, 1, 0, 100, 101]
    ixdt_body = struct.pack(f"<{len(ixdt_vals)}H", *ixdt_vals)

    def make_mdxn(uid_byte: bytes, extra: int = 0) -> Entry:
        tex1 = node(
            "TEXC",
            [leaf("UIDC", uid_byte * 8, align=4), leaf("DXTC", _make_dds_bytes(b"DXT1", dxt1_body), align=4)],
            align=4,
        )
        tex5 = node(
            "TEXC",
            [
                leaf("UIDC", bytes([uid_byte[0] + 16]) * 8, align=4),
                leaf("DXTC", _make_dds_bytes(b"DXT5", dxt5_body), align=4),
            ],
            align=4,
        )
        vxck = node(
            "VXCK",
            [
                leaf("VXHD", struct.pack("<QII", 0x1122334455667788, 120, 28), align=4),
                leaf("VXDT", vxdt_body + b"\x55" * (extra - (extra % 28)), align=4),
            ],
            align=4,
        )
        ixck = node(
            "IXCK",
            [
                leaf("IXHD", struct.pack("<QIIQ", 0x8877665544332211, len(ixdt_vals), 2, 0), align=4),
                leaf("IXDT", ixdt_body, align=4),
            ],
            align=4,
        )
        return node("MDXN", [node("DRSP", [tex1, tex5, vxck, ixck], align=4)], align=4)

    def make_vehc(kids: list[Entry], name: str | None) -> Entry:
        e = node("VEHC", kids)
        if name is not None:
            e.name = name
            e.name_raw = name.encode("ascii")
        return e

    vehc0 = make_vehc([make_mdxn(b"\x01", pad_bytes), nonr], "veh0" if with_names else None)
    vehc1 = make_vehc([make_mdxn(b"\x02")], "veh1" if with_names else None)
    vehc2 = make_vehc([make_mdxn(b"\x03")], "veh2" if with_names else None)

    chnk_path = tmp / "RICH_Car.chnk"
    with chnk_path.open("wb") as f:
        write_chunk(f, io.BytesIO(), [vehc0, vehc1, vehc2], 3, {})

    vsct_payload = b"VSCT" + struct.pack("<HH", 1, 3) + b"".join(vsct_record(host, b"host") for _ in range(3))
    ssic = node("SSIC", [node("NONR", [leaf("VSCT", vsct_payload)], align=4)])
    dsf_path = tmp / "dngvehicles.sp"
    with dsf_path.open("wb") as f:
        write_chunk(f, io.BytesIO(), [ssic], 3, {})

    _, plain = car_package.make_bytes(chnk_path, None, host, dsf_path)
    return plain


class TestF1Filter(unittest.TestCase):
    def test_dxtc_split2_bc1_bc3_and_passthroughs(self):
        # BC1 (DXT1): 3 blocks -> [ep0, ep1, ep2 | ix0, ix1, ix2]
        bc1_blocks = [
            b"\x01\x02\x03\x04\x11\x12\x13\x14",
            b"\x21\x22\x23\x24\x31\x32\x33\x34",
            b"\x41\x42\x43\x44\x51\x52\x53\x54",
        ]
        bc1_raw = _make_dds_bytes(b"DXT1", b"".join(bc1_blocks))
        bc1_expected = _make_dds_bytes(
            b"DXT1",
            b"\x01\x02\x03\x04\x21\x22\x23\x24\x41\x42\x43\x44\x11\x12\x13\x14\x31\x32\x33\x34\x51\x52\x53\x54",
        )
        # BC3 (DXT5): 2 blocks -> [a_ep(4) | a_ix(12) | c_ep(8) | c_ix(8)]
        b0 = bytes(range(0x10))
        b1 = bytes(range(0x10, 0x20))
        bc3_raw = _make_dds_bytes(b"DXT5", b0 + b1)
        bc3_expected = _make_dds_bytes(
            b"DXT5",
            b0[0:2] + b1[0:2] + b0[2:8] + b1[2:8] + b0[8:12] + b1[8:12] + b0[12:16] + b1[12:16],
        )
        # Untouched cases: unknown FourCC, non-multiple lengths, empty body, short leaf, non-DDS magic
        untouched = [
            _make_dds_bytes(b"ATI2", b"\xaa" * 32),
            _make_dds_bytes(b"DXT1", b"\xbb" * 10),
            _make_dds_bytes(b"DXT5", b"\xcc" * 20),
            _make_dds_bytes(b"DXT1", b""),
            b"DDS " + b"\x00" * 60,
            _make_dds_bytes(b"DXT1", b"\xdd" * 16, magic=b"XXXX"),
        ]

        raw_chnk = _pack_chnk(
            [
                node("TEXC", [leaf("DXTC", bc1_raw, align=4)], align=4),
                node("TEXC", [leaf("DXTC", bc3_raw, align=4)], align=4),
                *[node("TEXC", [leaf("DXTC", payload, align=4)], align=4) for payload in untouched],
            ]
        )
        filtered = car_compression.filter_f1(raw_chnk)
        self.assertEqual(len(filtered), len(raw_chnk))
        self.assertIn(bc1_expected, filtered)
        self.assertIn(bc3_expected, filtered)
        for payload in untouched:
            self.assertIn(payload, filtered)
        self.assertEqual(car_compression.unfilter_f1(filtered), raw_chnk)

    def test_vxdt_bshuf_d8_strides_and_sibling_fallback(self):
        for stride in (2, 16, 20, 28, 32, 256):
            for count in (1, 7):
                # Include 0 <-> 255 wrapping deltas in every lane.
                vxdt = bytes((v * 251 + b * 17) & 0xFF for v in range(count) for b in range(stride))
                vxhd = struct.pack("<QII", 0xCAFE, count, stride)
                # Standard order: VXHD before VXDT
                raw = _pack_chnk([node("VXCK", [leaf("VXHD", vxhd, align=4), leaf("VXDT", vxdt, align=4)], align=4)])
                filt = car_compression.filter_f1(raw)
                if count > 1:
                    self.assertNotEqual(filt, raw)
                self.assertEqual(car_compression.unfilter_f1(filt), raw)
                # Reversed sibling order: VXDT before VXHD (matches PR #1353 fallback)
                raw_rev = _pack_chnk(
                    [node("VXCK", [leaf("VXDT", vxdt, align=4), leaf("VXHD", vxhd, align=4)], align=4)]
                )
                filt_rev = car_compression.filter_f1(raw_rev)
                self.assertEqual(car_compression.unfilter_f1(filt_rev), raw_rev)

        # Invalid/missing VXHD or non-multiple length leaves VXDT untouched.
        for vxhd, vxdt in (
            (struct.pack("<QII", 0, 4, 1), b"\x11\x22\x33\x44"),
            (struct.pack("<QII", 0, 1, 257), b"\x55" * 257),
            (struct.pack("<QII", 0, 2, 16), b"\x66" * 20),
            (None, b"\x77" * 32),
        ):
            kids = [leaf("VXDT", vxdt, align=4)]
            if vxhd is not None:
                kids.insert(0, leaf("VXHD", vxhd, align=4))
            raw = _pack_chnk([node("VXCK", kids, align=4)])
            self.assertEqual(car_compression.filter_f1(raw), raw)
            self.assertEqual(car_compression.unfilter_f1(raw), raw)

    def test_ixdt_delta16_zz_bs_wrapping_and_sibling_fallback(self):
        # Cross 0 <-> 65535 and signed int16 extremes (-32768, +32767)
        vals = [0, 65535, 0, 1, 65535, 32767, 65535, 32768, 0, 32768, 65535, 1, 0]
        ixdt = struct.pack(f"<{len(vals)}H", *vals)
        ixhd = struct.pack("<QIIQ", 0xBEEF, len(vals), 2, 0)
        for kids in (
            [leaf("IXHD", ixhd, align=4), leaf("IXDT", ixdt, align=4)],
            [leaf("IXDT", ixdt, align=4), leaf("IXHD", ixhd, align=4)],
        ):
            raw = _pack_chnk([node("IXCK", kids, align=4)])
            filt = car_compression.filter_f1(raw)
            self.assertNotEqual(filt, raw)
            self.assertEqual(car_compression.unfilter_f1(filt), raw)

        # Untouched when index_size != 2, odd byte length, or missing IXHD
        for kids in (
            [leaf("IXHD", struct.pack("<QIIQ", 0, 4, 4, 0), align=4), leaf("IXDT", b"\x01\x02\x03\x04" * 4, align=4)],
            [leaf("IXHD", struct.pack("<QIIQ", 0, 3, 2, 0), align=4), leaf("IXDT", b"\x01\x02\x03", align=4)],
            [leaf("IXDT", ixdt, align=4)],
        ):
            raw = _pack_chnk([node("IXCK", kids, align=4)])
            self.assertEqual(car_compression.filter_f1(raw), raw)
            self.assertEqual(car_compression.unfilter_f1(raw), raw)

    def test_leaf_starting_with_chnk_magic_not_misclassified(self):
        # Craft raw VXDT starting with b"CHNK" and another whose filtered lane-0 deltas spell b"CHNK".
        vxhd = struct.pack("<QII", 1, 4, 2)
        vxdt_chnk = b"CHNK" + b"\x10\x20\x30\x40"
        vxhd_chnk = struct.pack("<QII", 1, 2, 4)
        l0 = [
            ord("C"),
            (ord("C") + ord("H")) & 0xFF,
            (ord("C") + ord("H") + ord("N")) & 0xFF,
            (ord("C") + ord("H") + ord("N") + ord("K")) & 0xFF,
        ]
        vxdt_filt_chnk = bytes([l0[0], 1, l0[1], 2, l0[2], 3, l0[3], 4])
        raw = _pack_chnk(
            [
                node("VXCK", [leaf("VXHD", vxhd_chnk, align=4), leaf("VXDT", vxdt_chnk, align=4)], align=4),
                node("VXCK", [leaf("VXHD", vxhd, align=4), leaf("VXDT", vxdt_filt_chnk, align=4)], align=4),
                node("VXCK", [leaf("VXDT", b"CHNK" + b"\xff" * 20, align=4)], align=4),  # missing VXHD
            ]
        )
        filt = car_compression.filter_f1(raw)
        self.assertIn(b"CHNK\x01\x01\x01\x01", filt)
        self.assertEqual(car_compression.unfilter_f1(filt), raw)

    def test_pr1353_cpp_test_vector_bit_exact_parity(self):
        # Exact codec-3 Zstd+F1 test vector from PR #1353 tools/asi/src/mod_archive.cpp (st_dsfz).
        import zlib

        f1_zstd = bytes(
            [
                0x28,
                0xB5,
                0x2F,
                0xFD,
                0x60,
                0x60,
                0x02,
                0x05,
                0x0B,
                0x00,
                0xC4,
                0x0F,
                0x43,
                0x48,
                0x4E,
                0x4B,
                0x60,
                0x03,
                0x00,
                0x00,
                0x01,
                0x00,
                0x00,
                0x00,
                0x03,
                0x00,
                0x00,
                0x00,
                0x4D,
                0x44,
                0x58,
                0x4E,
                0x20,
                0x00,
                0x04,
                0x00,
                0x40,
                0x03,
                0x00,
                0x00,
                0x43,
                0x48,
                0x4E,
                0x4B,
                0x40,
                0x44,
                0x52,
                0x53,
                0x50,
                0x20,
                0x04,
                0x54,
                0x45,
                0x58,
                0x43,
                0x50,
                0xC0,
                0x10,
                0x01,
                0xD0,
                0x00,
                0x00,
                0x00,
                0x56,
                0x58,
                0x43,
                0x4B,
                0xE0,
                0x49,
                0x58,
                0x43,
                0x4B,
                0xB0,
                0x02,
                0x70,
                0x00,
                0xC0,
                0x00,
                0x58,
                0x54,
                0x43,
                0xA0,
                0x44,
                0x53,
                0x20,
                0x00,
                0x44,
                0x58,
                0x54,
                0x31,
                0x00,
                0x0B,
                0x30,
                0x55,
                0x7A,
                0x33,
                0x58,
                0x7D,
                0xA2,
                0x5B,
                0x80,
                0xA5,
                0xCA,
                0x83,
                0xA8,
                0xCD,
                0xF2,
                0x9F,
                0xC4,
                0xE9,
                0x0E,
                0xC7,
                0xEC,
                0x11,
                0x36,
                0xEF,
                0x14,
                0x39,
                0x5E,
                0x17,
                0x3C,
                0x61,
                0x86,
                0xD0,
                0xB0,
                0x35,
                0x07,
                0x3C,
                0x57,
                0x8C,
                0xA7,
                0xDC,
                0x71,
                0xA6,
                0xDB,
                0x10,
                0x45,
                0x7A,
                0xC1,
                0xF6,
                0x2B,
                0x60,
                0x95,
                0xCA,
                0x11,
                0x46,
                0x7B,
                0xB0,
                0xE5,
                0x1A,
                0xAF,
                0xE4,
                0x19,
                0x4E,
                0xFF,
                0x34,
                0x69,
                0x9E,
                0x4F,
                0x84,
                0xB9,
                0xEE,
                0x83,
                0xB8,
                0xED,
                0x22,
                0xD3,
                0x08,
                0x3D,
                0x72,
                0x23,
                0x58,
                0x8D,
                0xC2,
                0x02,
                0x56,
                0x58,
                0x48,
                0x44,
                0x30,
                0x10,
                0x44,
                0x54,
                0x40,
                0x8C,
                0x00,
                0x00,
                0x00,
                0x88,
                0x77,
                0x66,
                0x55,
                0x44,
                0x33,
                0x22,
                0x11,
                0x05,
                0x00,
                0x00,
                0x00,
                0x1C,
                0x2C,
                0x2C,
                0x2C,
                0x2C,
                0x20,
                0x3D,
                0x5A,
                0x77,
                0x94,
                0xB1,
                0xCE,
                0xEB,
                0x08,
                0x25,
                0x42,
                0x5F,
                0x7C,
                0x99,
                0xB6,
                0xD3,
                0xF0,
                0x0D,
                0x2A,
                0x47,
                0x64,
                0x81,
                0x9E,
                0xBB,
                0xD8,
                0xF5,
                0x12,
                0x00,
                0x70,
                0x49,
                0x18,
                0x44,
                0x54,
                0x50,
                0x14,
                0x00,
                0x00,
                0x00,
                0x11,
                0x22,
                0x33,
                0x44,
                0x55,
                0x66,
                0x77,
                0x88,
                0x0A,
                0x02,
                0x02,
                0x05,
                0x02,
                0xFF,
                0x01,
                0x35,
                0x01,
                0x04,
                0xFF,
                0x00,
                0xFF,
                0x3F,
                0xA8,
                0x31,
                0xA8,
                0x44,
                0x53,
                0x4A,
                0x0B,
                0x0A,
                0x2A,
                0x95,
                0x65,
                0x0C,
                0x60,
                0x83,
                0xC4,
                0x69,
                0x31,
                0x11,
                0x20,
                0x12,
                0xB2,
                0x28,
                0x59,
                0x52,
                0x52,
                0x4E,
                0xFD,
                0xB3,
                0xCE,
                0x01,
                0xA5,
                0x03,
                0xE3,
                0xDB,
                0x93,
                0x31,
                0x70,
                0x33,
                0xE5,
                0x67,
                0xAC,
                0x33,
                0x95,
                0x1F,
                0x13,
                0x8D,
                0x6A,
                0x80,
                0x49,
                0x09,
                0xA4,
                0xF1,
                0x09,
                0x15,
                0xBD,
                0x24,
                0x65,
                0x73,
                0x1E,
                0x42,
                0x02,
                0x98,
                0x8A,
                0x53,
                0xB7,
                0xBA,
                0x11,
                0x0C,
                0x79,
                0x65,
                0xA8,
                0xC3,
                0xCC,
                0xF9,
                0x5C,
                0x56,
                0xCF,
                0x04,
                0xFD,
                0xC4,
                0x64,
                0xE9,
                0x0E,
                0x02,
                0x53,
                0x56,
                0x34,
                0xDA,
                0x3E,
                0xC2,
                0x3F,
                0xC2,
                0x1C,
                0xF9,
                0x90,
                0xF0,
                0x07,
            ]
        )
        filtered = car_compression._zstd_decompress(f1_zstd, 864)
        unfiltered = car_compression.unfilter_f1(filtered)
        self.assertEqual(zlib.crc32(unfiltered) & 0xFFFFFFFF, 0x3EF9CB94)
        self.assertEqual(car_compression.filter_f1(unfiltered), filtered)

    def test_malformed_and_bounds_checked_inputs(self):
        # Short / bad magic / LZW bit / bad total / table past total / overlapping entry / OOB entry
        bad_inputs = [
            b"",
            b"CHNK" + b"\x00" * 8,
            b"NOPE" + struct.pack("<III", 16, 0, 3),
            b"CHNK" + struct.pack("<III", 16, 0, 0x80000003),
            b"CHNK" + struct.pack("<III", 8, 0, 3),
            b"CHNK" + struct.pack("<III", 32, 0, 3),
            b"CHNK" + struct.pack("<III", 16, 1, 3),
            # Child overlapping entry table (offset 16 < table_end 32, size 4 > 0)
            b"CHNK" + struct.pack("<III", 48, 1, 3) + ENTRY.pack(b"TEST", 16, 0, 0, 4, 0, 4) + b"\x00" * 16,
            # Child extending past total
            b"CHNK" + struct.pack("<III", 32, 1, 3) + ENTRY.pack(b"TEST", 32, 0, 0, 4, 0, 4),
        ]
        for bad in bad_inputs:
            with self.assertRaises(ValueError):
                car_compression.filter_f1(bad)
            with self.assertRaises(ValueError):
                car_compression.unfilter_f1(bad)

        # Depth limit: depth == 16 passes, depth == 17 fails.
        def nested_chnk(depth: int) -> bytes:
            inner = leaf("DATA", b"\x01\x02\x03\x04", align=4)
            cur = inner
            for _ in range(depth):
                cur = node("WRAP", [cur], align=4)
            return _pack_chnk([cur])

        ok16 = nested_chnk(car_compression.F1_MAX_DEPTH)
        self.assertEqual(car_compression.unfilter_f1(car_compression.filter_f1(ok16)), ok16)
        too_deep = nested_chnk(car_compression.F1_MAX_DEPTH + 1)
        with self.assertRaises(ValueError):
            car_compression.filter_f1(too_deep)
        with self.assertRaises(ValueError):
            car_compression.unfilter_f1(too_deep)

        # Trailing name + alignment padding after total_size is preserved untouched.
        raw = _pack_chnk([leaf("DATA", b"\xaa" * 16, align=4)]) + b"VEH0>>>>"
        self.assertEqual(car_compression.filter_f1(raw), raw)
        self.assertEqual(car_compression.unfilter_f1(raw), raw)


class TestDsfzV2Codec(unittest.TestCase):
    def test_roundtrip_zstd_and_zstd_f1_all_modes_and_levels(self):
        with tempfile.TemporaryDirectory() as td:
            for with_names in (False, True):
                plain = _make_rich_car_sp(Path(td), with_names=with_names)
                c1 = car_compression.compress_car_sp(plain, "deflate")
                c2 = car_compression.compress_car_sp(plain, "zstd")
                c3 = car_compression.compress_car_sp(plain, "zstd-f1")
                c3_fast = car_compression.compress_car_sp(plain, "zstd-f1", level=3)

                i1 = car_compression.parse_dsfz(c1)
                i2 = car_compression.parse_dsfz(c2)
                i3 = car_compression.parse_dsfz(c3)
                self.assertEqual((i1.format_version, i1.codec), (1, car_compression.CODEC_DEFLATE))
                self.assertEqual((i2.format_version, i2.codec), (2, car_compression.CODEC_ZSTD))
                self.assertEqual((i3.format_version, i3.codec), (2, car_compression.CODEC_ZSTD_F1))
                # CRC-32 is always of the uncompressed, unfiltered original VEHC bytes.
                self.assertEqual([e.crc32 for e in i1.entries], [e.crc32 for e in i2.entries])
                self.assertEqual([e.crc32 for e in i1.entries], [e.crc32 for e in i3.entries])

                for comp in (c1, c2, c3, c3_fast):
                    self.assertEqual(car_compression.decompress_car_sp(comp), plain)
                    self.assertEqual(car_compression.compress_car_sp(comp, "off"), plain)

                # Also accept format_version = 1 with codec in (2, 3) (matching PR #1353).
                c3_v1hdr = bytearray(c3)
                struct.pack_into("<I", c3_v1hdr, 4, 1)
                self.assertEqual(car_compression.decompress_car_sp(bytes(c3_v1hdr)), plain)

                # Transcoding between modes and idempotence on matching mode.
                self.assertEqual(car_compression.compress_car_sp(c3, "zstd-f1"), c3)
                self.assertEqual(car_compression.compress_car_sp(c1, "zstd-f1"), c3)
                self.assertEqual(car_compression.compress_car_sp(c3, "deflate"), c1)

            # Invalid levels rejected cleanly.
            plain = _make_rich_car_sp(Path(td))
            for mode, bad_level in (("deflate", 10), ("deflate", -1), ("zstd", 23), ("zstd-f1", -8)):
                with self.assertRaises(ValueError):
                    car_compression.compress_car_sp(plain, mode, level=bad_level)
            with self.assertRaises(TypeError):
                car_compression.compress_car_sp(plain, "zstd", level=True)

    def test_v2_parallel_matches_serial_and_v4_large_vehicle(self):
        with tempfile.TemporaryDirectory() as td:
            plain = _make_rich_car_sp(Path(td), with_names=True, pad_bytes=140_000)
            for mode in ("zstd", "zstd-f1"):
                par = car_compression.compress_car_sp(plain, mode, parallel=True)
                seq = car_compression.compress_car_sp(plain, mode, parallel=False)
                self.assertEqual(par, seq)
                self.assertEqual(car_compression.decompress_car_sp(par), plain)

            # Large v4 vehicle (> 2.5 MiB)
            plain_v4, _, _ = _make_plain_car_sp(Path(td), pad_bytes=vehicle_spool.STATIC_READ_BUFFER + 0x10000)
            comp_v4 = car_compression.compress_car_sp(plain_v4, "zstd-f1")
            info = car_compression.parse_dsfz(comp_v4)
            self.assertEqual(info.format_version, 2)
            self.assertEqual(info.codec, car_compression.CODEC_ZSTD_F1)
            self.assertEqual(info.root_version, vehicle_spool.EXTENDED_VERSION)
            self.assertEqual(car_compression.decompress_car_sp(comp_v4), plain_v4)
            reqs = dsfcar.shader_requirements(comp_v4)
            self.assertIn(car_compression.CAPABILITY_V2, reqs)
            self.assertNotIn(car_compression.CAPABILITY, reqs)
            self.assertIn(vehicle_spool.CAPABILITY, reqs)

    def test_v2_corrupt_frames_and_unknown_codec_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            plain = _make_rich_car_sp(Path(td), with_names=True)
            for mode in ("zstd", "zstd-f1"):
                comp = car_compression.compress_car_sp(plain, mode)
                info = car_compression.parse_dsfz(comp)
                e0 = info.entries[0]

                # Unknown codecs rejected at parse_dsfz
                for bad_codec in (0, 4, 99):
                    bad = bytearray(comp)
                    struct.pack_into("<I", bad, 8, bad_codec)
                    with self.assertRaises(ValueError):
                        car_compression.parse_dsfz(bad)

                # Unknown codec passed directly to inflate_entry
                with self.assertRaises(ValueError):
                    car_compression.inflate_entry(comp, e0, codec=99)

                # Bit-flipped Zstd payload
                bad = bytearray(comp)
                bad[e0.stored_offset + e0.stored_size - 2] ^= 0x55
                with self.assertRaises(ValueError):
                    car_compression.decompress_car_sp(bad)

                # Truncated Zstd frame
                bad = bytearray(comp)
                e0_size_off = car_compression.DSFZ_HEADER.size + ENTRY.size + 8
                struct.pack_into("<I", bad, e0_size_off, e0.stored_size - 4)
                with self.assertRaises(ValueError):
                    car_compression.decompress_car_sp(bad)

                # Trailing garbage after Zstd frame
                bad = bytearray(comp)
                e0_off_off = car_compression.DSFZ_HEADER.size + ENTRY.size + 4
                new_off = len(bad)
                bad.extend(comp[e0.stored_offset : e0.stored_offset + e0.stored_size] + b"\xee\xee")
                struct.pack_into("<II", bad, e0_off_off, new_off, e0.stored_size + 2)
                with self.assertRaises(ValueError):
                    car_compression.decompress_car_sp(bad)

                # Concatenated duplicate Zstd frame rejected
                bad = bytearray(comp)
                new_off = len(bad)
                frame = comp[e0.stored_offset : e0.stored_offset + e0.stored_size]
                bad.extend(frame + frame)
                struct.pack_into("<II", bad, e0_off_off, new_off, len(frame) * 2)
                with self.assertRaises(ValueError):
                    car_compression.decompress_car_sp(bad)

                # Corrupt CRC-32 rejected by both decompress_car_sp and dsfcar.car_sp_problems
                bad = bytearray(comp)
                crc_off = car_compression.DSFZ_HEADER.size + car_compression.DSFZ_ENTRY.size - 4
                bad[crc_off] ^= 1
                with self.assertRaises(ValueError):
                    car_compression.decompress_car_sp(bad)
                self.assertTrue(dsfcar.car_sp_problems(bytes(bad), 1, 205))

    def test_v2_capabilities_and_dsfcar_roundtrip(self):
        import zipfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plain = _make_rich_car_sp(root, with_names=True)
            uids_plain = car_manager.sp_uids(plain)
            self.assertEqual(len(uids_plain), 8)

            for mode, expected_cap, other_cap in (
                ("deflate", car_compression.CAPABILITY, car_compression.CAPABILITY_V2),
                ("zstd", car_compression.CAPABILITY_V2, car_compression.CAPABILITY),
                ("zstd-f1", car_compression.CAPABILITY_V2, car_compression.CAPABILITY),
            ):
                comp = car_compression.compress_car_sp(plain, mode)
                self.assertEqual(dsfcar.car_sp_problems(comp, 1, 205), [])
                self.assertEqual(car_manager.sp_uids(comp), uids_plain)
                reqs = dsfcar.shader_requirements(comp)
                self.assertIn(expected_cap, reqs)
                self.assertNotIn(other_cap, reqs)

                manifest = {
                    "format": dsfcar.FORMAT,
                    "format_version": dsfcar.FORMAT_VERSION,
                    "key": f"forza.fh1.TEST_{mode.replace('-', '_')}",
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
                    "requires": [*dsfcar.PIPELINE_REQUIRES, other_cap],
                }
                # Wrong compression capability must be rejected.
                with self.assertRaises(ValueError):
                    dsfcar.write(root / f"bad-{mode}.dsfcar", manifest, comp, {})

                manifest["requires"] = [*dsfcar.PIPELINE_REQUIRES, expected_cap]
                pkg_path = dsfcar.write(root / f"good-{mode}.dsfcar", manifest, comp, {})
                self.assertEqual(dsfcar.validate(pkg_path), [])
                self.assertIn(expected_cap, dsfcar.requires_of(pkg_path))
                self.assertNotIn(other_cap, dsfcar.requires_of(pkg_path))
                read_m, read_sp, _ = dsfcar.read(pkg_path)
                self.assertEqual(read_sp, comp)
                self.assertIn(expected_cap, read_m["requires"])

            # Defense-in-depth: even if car.json omits archive.compressed_packages_v2,
            # requires_of still emits it when car.sp header uses codec 2 or 3.
            comp_v2 = car_compression.compress_car_sp(plain, "zstd-f1")
            tampered = root / "tampered-v2.dsfcar"
            with zipfile.ZipFile(tampered, "w", zipfile.ZIP_STORED) as z:
                z.writestr(dsfcar.MANIFEST, json.dumps({"requires": list(dsfcar.PIPELINE_REQUIRES)}))
                z.writestr(dsfcar.CAR, comp_v2)
            self.assertIn(car_compression.CAPABILITY_V2, dsfcar.requires_of(tampered))

    def test_all_header_version_codec_combinations_capability_gating(self):
        """Legacy v1-only plugins require format_version == 1 && codec == 1.
        All other 5 accepted (format_version in {1, 2}, codec in {1, 2, 3}) combinations
        must require archive.compressed_packages_v2 across CarSpSummary, shader_requirements,
        _shader_problems, requires_of, and Manager.install()."""
        import os
        import zipfile

        from tests.test_car_manager import archive as make_archive
        from tests.test_car_manager import plugin as make_plugin

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plain = _make_rich_car_sp(root, with_names=True)
            plain_summary = dsfcar.inspect_car_sp(plain)
            base_by_codec = {
                car_compression.CODEC_DEFLATE: car_compression.compress_car_sp(plain, "deflate"),
                car_compression.CODEC_ZSTD: car_compression.compress_car_sp(plain, "zstd"),
                car_compression.CODEC_ZSTD_F1: car_compression.compress_car_sp(plain, "zstd-f1"),
            }

            game = root / "game"
            make_archive(game / "Install" / "dngvehicles.sp", [1, 2])
            make_plugin(
                game,
                f"archive.packages archive.ids lua.packages {car_compression.CAPABILITY}",
            )
            env_patch = mock.patch.dict(
                os.environ, {car_manager.ARCHIVE_UID_CACHE_ENV: str(root / "archive-uids.json")}
            )

            with env_patch:
                for fmt_ver in (car_compression.FORMAT_VERSION, car_compression.FORMAT_VERSION_V2):
                    for codec in car_compression.SUPPORTED_CODECS:
                        with self.subTest(format_version=fmt_ver, codec=codec):
                            is_v1_only = fmt_ver == 1 and codec == car_compression.CODEC_DEFLATE
                            want_cap = car_compression.CAPABILITY if is_v1_only else car_compression.CAPABILITY_V2
                            other_cap = car_compression.CAPABILITY_V2 if is_v1_only else car_compression.CAPABILITY

                            sp_buf = bytearray(base_by_codec[codec])
                            struct.pack_into("<I", sp_buf, 4, fmt_ver)
                            sp = bytes(sp_buf)

                            self.assertEqual(car_compression.capability_for_codec(codec, fmt_ver), want_cap)
                            info = car_compression.parse_dsfz(sp)
                            self.assertEqual((info.format_version, info.codec), (fmt_ver, codec))
                            self.assertEqual(car_compression.decompress_car_sp(sp), plain)

                            summary = dsfcar.inspect_car_sp(sp)
                            self.assertEqual(summary.compression_capability, want_cap)
                            from_plain = dsfcar.compressed_summary_from_plain(plain_summary, sp)
                            self.assertEqual(from_plain.compression_capability, want_cap)

                            reqs = dsfcar.shader_requirements(sp, summary=summary)
                            self.assertIn(want_cap, reqs)
                            self.assertNotIn(other_cap, reqs)
                            self.assertTrue(dsfcar._shader_problems(sp, [*dsfcar.PIPELINE_REQUIRES, other_cap]))
                            self.assertEqual(dsfcar._shader_problems(sp, [*dsfcar.PIPELINE_REQUIRES, want_cap]), [])

                            manifest = {
                                "format": dsfcar.FORMAT,
                                "format_version": dsfcar.FORMAT_VERSION,
                                "key": f"forza.fh1.TEST_V{fmt_ver}_C{codec}",
                                "version": 1,
                                "car": {"file": dsfcar.CAR, "sha256": dsfcar.sha256(sp), "model_id": 1, "host": 205},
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
                                "requires": [*dsfcar.PIPELINE_REQUIRES, other_cap],
                            }
                            with self.assertRaises(ValueError):
                                dsfcar.write(root / f"bad-v{fmt_ver}-c{codec}.dsfcar", manifest, sp, {})

                            manifest["requires"] = [*dsfcar.PIPELINE_REQUIRES, want_cap]
                            pkg_path = dsfcar.write(root / f"good-v{fmt_ver}-c{codec}.dsfcar", manifest, sp, {})
                            self.assertEqual(dsfcar.validate(pkg_path), [])
                            pkg_reqs = dsfcar.requires_of(pkg_path)
                            self.assertIn(want_cap, pkg_reqs)
                            self.assertNotIn(other_cap, pkg_reqs)

                            # Tampered car.json claiming only v1 must still emit v2 via requires_of for all 5 v2 combos.
                            if not is_v1_only:
                                forged = root / f"forged-v{fmt_ver}-c{codec}.dsfcar"
                                with zipfile.ZipFile(forged, "w", zipfile.ZIP_STORED) as z:
                                    z.writestr(
                                        dsfcar.MANIFEST,
                                        json.dumps({**manifest, "requires": [*dsfcar.PIPELINE_REQUIRES, other_cap]}),
                                    )
                                    z.writestr(dsfcar.CAR, sp)
                                self.assertIn(car_compression.CAPABILITY_V2, dsfcar.requires_of(forged))

                            # v1-only plugin in Manager.install() accepts only (1, 1) and rejects all 5 v2 combos.
                            mgr = car_manager.Manager(game, log=lambda *_: None)
                            if is_v1_only:
                                installed_key = mgr.install(pkg_path)
                                self.assertEqual(installed_key, manifest["key"])
                            else:
                                with self.assertRaisesRegex(SystemExit, car_compression.CAPABILITY_V2):
                                    mgr.install(pkg_path)

    def test_stdlib_compression_zstd_backend_path(self):
        """Verify the Python 3.14+ PEP 784 compression.zstd code path via a shim over zstandard."""
        import types

        import zstandard

        class _CP:
            compression_level = "compression_level"
            window_log = "window_log"
            content_size_flag = "content_size_flag"

        class _DP:
            window_log_max = "window_log_max"

        class _StdlibDecompressor:
            def __init__(self, *, options=None):
                self._wlog = (options or {}).get(_DP.window_log_max, 25)
                self.eof = False
                self.unused_data = b""

            def decompress(self, data, max_length=-1):
                dctx = zstandard.ZstdDecompressor(max_window_size=1 << self._wlog)
                dec = dctx.decompressobj()
                out = dec.decompress(data)
                self.eof = dec.eof
                self.unused_data = dec.unused_data
                return out[:max_length] if max_length >= 0 else out

        seen_options: list[dict] = []

        def _fake_compress(data, *, options=None):
            seen_options.append(dict(options or {}))
            params = zstandard.ZstdCompressionParameters.from_level(
                options[_CP.compression_level],
                window_log=options[_CP.window_log],
                write_content_size=bool(options[_CP.content_size_flag]),
            )
            return zstandard.ZstdCompressor(compression_params=params).compress(data)

        fake_mod = types.SimpleNamespace(
            CompressionParameter=_CP,
            DecompressionParameter=_DP,
            ZstdDecompressor=_StdlibDecompressor,
            ZstdError=zstandard.ZstdError,
            compress=_fake_compress,
        )
        with tempfile.TemporaryDirectory() as td, mock.patch.object(car_compression, "_stdlib_zstd", fake_mod):
            plain = _make_rich_car_sp(Path(td), with_names=True)
            comp = car_compression.compress_car_sp(plain, "zstd-f1", level=9)
            self.assertTrue(seen_options)
            self.assertEqual(
                seen_options[0],
                {"compression_level": 9, "window_log": car_compression.ZSTD_WINDOW_LOG, "content_size_flag": 1},
            )
            self.assertEqual(car_compression.decompress_car_sp(comp), plain)
            # Trailing bytes rejected on stdlib path too
            with self.assertRaises(ValueError):
                car_compression._zstd_decompress(comp[:20], 100)


if __name__ == "__main__":
    unittest.main()
