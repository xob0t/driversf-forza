"""Unit and bit-exact parity tests for Track 3 builder-infra performance optimizations.

uv run python -m tests perf_builder
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from dsfforza.build import (
    builder_version,
    car_gui,
    car_manager,
    carstore,
    dsfcar,
    fm4_dlc,
    forza_roster,
    port_batch,
    port_car,
)
from dsfforza.convert import digital_dash, glass, lamp_shaders
from dsfforza.formats import chnk, dds
from dsfforza.formats.chnk import Entry, write_chunk
from dsfforza.game import car_render, gui_assets


def _leaf(tag: str, payload: bytes, *, align: int = 2) -> Entry:
    return Entry(tag, 0, len(payload), 0, align, None, payload=payload)


def _node(tag: str, children: list[Entry], *, align: int = 2, name: str | None = None) -> Entry:
    raw = (name.encode("latin-1") + b"\0") if name else b""
    return Entry(tag, 0, 0, 0, align, name, name_raw=raw, children=children, chunk_version=3)


def _make_car_sp(
    car_id: int = 1,
    host: int = 205,
    *,
    gpch_uids: list[bytes] | None = None,
    rear_hub: bool = False,
) -> bytes:
    """Build a minimal valid car.sp CHNK with optional GPCH pass UIDs and rear-hub UPVH record."""
    from dsfforza.formats import upvh as uv
    from dsfforza.formats.vehicles import VSCT_RECORD

    # Build a minimal parseable UPVH if rear_hub is requested, else minimal ID-only UPVH.
    if rear_hub:
        rec = bytearray(uv.RECORD_SIZE)
        struct.pack_into("<H", rec, 0x08, 1)  # type = 1
        struct.pack_into("<H", rec, 0x0A, 157)  # role = 157 (rear hub)
        upvh_hdr = bytearray(uv.HEADER_SIZE)
        upvh_hdr[0:4] = b"AWHF"
        struct.pack_into("<I", upvh_hdr, 0x10, 1)  # record count
        struct.pack_into("<I", upvh_hdr, 0x14, car_id)
        upvh_bytes = bytes(upvh_hdr + rec)
    else:
        upvh_bytes = struct.pack("<20xI8x", car_id)

    nonr_kids = [
        _leaf("MODL", b"\0" * 16),
        _node("VSRT", [_leaf("VSVH", struct.pack("<I12x", car_id))], align=4),
        _leaf("VO3D", struct.pack("<I4sII", car_id, b"VO3D", 1, 0)),
        _leaf("UPVH", upvh_bytes),
        _node("SPSR", [_leaf("SPID", struct.pack("<I", car_id))], align=2),
    ]
    vehc0_kids: list[Entry] = [_node("NONR", nonr_kids, align=4)]
    if gpch_uids:
        marcs = []
        for uid in gpch_uids:
            marh = bytearray(40)
            marh[16:24] = uid
            marcs.append(_node("MARC", [_leaf("MARH", bytes(marh))]))
        maco = _node("MACO", marcs)
        vehc0_kids.append(_node("MDXN", [_node("DRSP", [maco])]))
    vehcs = [
        _node("VEHC", vehc0_kids),
        _node("VEHC", [_node("NONR", [_leaf("MODL", b"\0" * 16)], align=4)]),
        _node("VEHC", [_node("NONR", [_leaf("MODL", b"\0" * 16)], align=4)]),
    ]
    vsct = b"".join(struct.pack("<H", host) + bytes(VSCT_RECORD.size - 2) for _ in range(3))
    buf = io.BytesIO()
    write_chunk(buf, None, [*vehcs, _leaf("VSCT", vsct)])
    return buf.getvalue()


class TestCarstoreAndBatch(unittest.TestCase):
    def test_store_cars_calls_builder_version_read_once(self) -> None:
        version = "git 0123456789abcdef"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            sound = root / "sound"
            work.mkdir()
            store = carstore.Store(root / "store", log=lambda *_: None)
            jobs = []
            results = {}
            for i in range(5):
                media = f"TEST_Car{i}_10"
                job = {
                    "builder": version,
                    "media": media,
                    "game": "FH1",
                    "spool_id": 10 + i,
                    "source": {"game": "FH1", "where": "FH1", "path": f"media/cars/{media}.zip"},
                    "port_options": ["--damage"],
                    "sound_dir": str(sound),
                }
                jobs.append(job)
                results[media] = {"media": media, "ok": True, "game": "FH1"}
                (work / f"{media}.json").write_text(json.dumps(results[media]), encoding="utf-8")
                (work / f"{media}.job.json").write_text(json.dumps(job), encoding="utf-8")
                (work / f"{media}.chnk").write_bytes(b"CHNK" + bytes(128))
                (work / f"{media}.log").write_text("ok", encoding="utf-8")

            with mock.patch.object(builder_version, "read", return_value=version) as m_read:
                port_batch.store_cars(store, None, jobs, work, results)

            self.assertEqual(m_read.call_count, 1)
            self.assertEqual(store.stats["put"], 5)
            self.assertEqual(len(store.items()), 5)

    def test_clear_car_caches_preserves_vanilla_roots_dash_and_glass_donors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vanilla_file = Path(tmp) / "dngvehicles.sp"
            vanilla_file.write_bytes(b"0")
            vanilla_key = (str(vanilla_file), 2 << 20, 456)
            car_key = (r"C:\work\BMW_M3E30_91.chnk", 789, 101)
            chnk._ROOTS[vanilla_key] = "vanilla_root"
            chnk._ROOTS[car_key] = "car_root"
            digital_dash._VANILLA["__test_volt__"] = "volt_template"
            digital_dash._VANILLA_VB["__test_volt__"] = "volt_vb"
            donors = {i: f"donor_{i}" for i in range(port_batch.GLASS_DONOR_KEEP + 5)}
            glass._LIBRARY["__real_lib__"] = (["set_a"], {205: object()}, {}, donors)
            glass._LIBRARY["__synth_lib__"] = (["set_b"], {}, {}, {"tmp": object()})
            try:
                port_batch._clear_car_caches()
                self.assertIn(vanilla_key, chnk._ROOTS)
                self.assertNotIn(car_key, chnk._ROOTS)
                self.assertIn("__test_volt__", digital_dash._VANILLA)
                self.assertIn("__test_volt__", digital_dash._VANILLA_VB)
                self.assertEqual(len(glass._LIBRARY["__real_lib__"][3]), port_batch.GLASS_DONOR_KEEP)
                self.assertEqual(glass._LIBRARY["__synth_lib__"][3], {})
            finally:
                chnk._ROOTS.pop(vanilla_key, None)
                chnk._ROOTS.pop(car_key, None)
                digital_dash._VANILLA.pop("__test_volt__", None)
                digital_dash._VANILLA_VB.pop("__test_volt__", None)
                glass._LIBRARY.pop("__real_lib__", None)
                glass._LIBRARY.pop("__synth_lib__", None)

    def test_sha256_file_cached_invalidates_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.sp"
            p.write_bytes(b"hello")
            with mock.patch.dict(os.environ, {"DSFFORZA_CACHE_DIR": tmp}):
                h1 = port_batch._sha256_file_cached(p)
                with mock.patch.object(port_batch._fs, "sha256_file", side_effect=AssertionError("should hit cache")):
                    h2 = port_batch._sha256_file_cached(p)
                self.assertEqual(h1, h2)
                p.write_bytes(b"hello world!")
                h3 = port_batch._sha256_file_cached(p)
                self.assertNotEqual(h1, h3)


class TestDsfcarShallowSummary(unittest.TestCase):
    def test_inspect_car_sp_detects_shaders_and_rear_hubs(self) -> None:
        sp = _make_car_sp(
            car_id=7,
            host=205,
            gpch_uids=[lamp_shaders.UID_LENS_MUL],
            rear_hub=True,
        )
        summary = dsfcar.inspect_car_sp(sp)
        self.assertIsNone(summary.parse_error)
        self.assertIsNone(summary.version_error)
        self.assertEqual(summary.version, 3)
        self.assertEqual(summary.shader_uids, frozenset({lamp_shaders.UID_LENS_MUL}))
        self.assertTrue(summary.needs_rear_hubs)
        self.assertEqual(dsfcar.car_sp_problems(sp, 7, 205, summary=summary), [])
        self.assertEqual(
            dsfcar.shader_requirements(sp, summary=summary),
            ["archive.lamp_shaders_v4", "archive.rear_hubs_v1"],
        )
        self.assertEqual(
            dsfcar._shader_problems(sp, ["archive.lamp_shaders_v4", "archive.rear_hubs_v1"], summary=summary),
            [],
        )
        probs = dsfcar._shader_problems(sp, ["archive.packages"], summary=summary)
        self.assertEqual(len(probs), 2)

    def test_inspect_car_sp_detects_retired_gpch(self) -> None:
        retired_uid = next(iter(lamp_shaders.RETIRED_GPCH_UIDS))
        sp = _make_car_sp(car_id=3, host=205, gpch_uids=[retired_uid])
        summary = dsfcar.inspect_car_sp(sp)
        self.assertIn(retired_uid, summary.shader_uids)
        self.assertTrue(any("retired" in p for p in dsfcar.car_sp_problems(sp, 3, 205, summary=summary)))


class TestCarManagerAndGui(unittest.TestCase):
    def test_batch_defers_save_until_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "game"
            (game / "plugins").mkdir(parents=True)
            (game / "plugins" / "dsfcars.asi").write_bytes(
                b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages\0"
            )
            m = car_manager.Manager(game, log=lambda *_: None)
            write_calls = 0
            real_write = car_manager._write_text

            def counting_write(path: Path, text: str) -> None:
                nonlocal write_calls
                if path.name in (car_manager.STATE, car_manager.LIST, "packages.lua"):
                    write_calls += 1
                real_write(path, text)

            with mock.patch.object(car_manager, "_write_text", side_effect=counting_write):
                with m.batch():
                    for idx in range(3):
                        key = f"forza.fh1.TEST_{idx}"
                        folder = m.cars_dir / key
                        folder.mkdir(parents=True, exist_ok=True)
                        manifest = {
                            "format": dsfcar.FORMAT,
                            "format_version": dsfcar.FORMAT_VERSION,
                            "key": key,
                            "version": 1,
                            "car": {"file": "car.sp", "sha256": "0" * 64, "model_id": 1, "host": 205},
                            "names": {
                                "display": f"Test {idx}",
                                "make": "TEST",
                                "model": f"M{idx}",
                                "family": None,
                                "year": 2010,
                                "maker_group": "TEST",
                            },
                            "garage": {},
                            "images": {},
                            "requires": ["archive.packages", "archive.ids"],
                        }
                        (folder / dsfcar.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
                        m.state["ids"][key] = 10 + idx
                        m.state["cars"][key] = {"id": 10 + idx, "version": 1, "enabled": True, "sha256": "0" * 64}
                        m.save()
                    self.assertEqual(write_calls, 0)
                # Written once at batch exit: manager.json + cars.txt + packages.lua = 3 writes total
                self.assertEqual(write_calls, 3)

    def test_archive_uid_cache_respects_cache_dir_env(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"DSFFORZA_CACHE_DIR": tmp}, clear=False),
        ):
            os.environ.pop(car_manager.ARCHIVE_UID_CACHE_ENV, None)
            path = car_manager._archive_uid_cache_path()
            self.assertEqual(path, Path(tmp) / "archive-uids.json")

    def test_car_gui_reads_english_once_and_caches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for lang in ("English", "French"):
                p = base / "Locale" / lang / "global.fchunk"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(lang.encode())
            car_gui._STRINGS_CACHE.clear()
            with mock.patch.object(gui_assets, "read_strings", side_effect=lambda p: {1: p.parent.name}) as m_read:
                first = car_gui._read_strings_cached(base / "Locale" / "English" / "global.fchunk")
                second = car_gui._read_strings_cached(base / "Locale" / "English" / "global.fchunk")
                self.assertEqual(first, {1: "English"})
                self.assertEqual(second, {1: "English"})
                self.assertEqual(m_read.call_count, 1)


class TestRosterAndCaliperRetry(unittest.TestCase):
    def test_roster_cache_preserves_file_names_and_asdict_shape(self) -> None:
        s_fh1 = forza_roster.Source("FH1", "FH1", "media/cars/test.zip", 100, 2, "car", iso="fh1.iso")
        s_fh1._file_names = frozenset({"test.carbin", "textures.zip"})
        s_dlc = forza_roster.Source("FM4", "FM4 DLC / Pack", "p.zip::media/cars/test/", 100, 1, "car", package="p.stfs")
        s_dlc._file_names = frozenset({"test.carbin"})

        # Non-field attribute must not leak into dataclasses.asdict (preserves builder_version.car_key).
        self.assertNotIn("file_names", dataclasses.asdict(s_fh1))
        self.assertNotIn("_file_names", dataclasses.asdict(s_fh1))

        # Round-trip cache serialization (multi-source car keeps file_names).
        raw = [forza_roster._source_to_cache(s, keep_files=True) for s in (s_fh1, s_dlc)]
        restored = [forza_roster._source_from_cache(r) for r in raw]
        with mock.patch.object(forza_roster, "XIso", side_effect=AssertionError("must not open ISO")):
            best, _notes = forza_roster.choose_source(restored, ["test.carbin", "textures.zip"], ("FH1", "FM4"))
        self.assertEqual(best.game, "FH1")

        # Backward compatibility: older cache entry without file_names still loads.
        legacy = dataclasses.asdict(s_fh1)
        loaded_legacy = forza_roster._source_from_cache(legacy)
        self.assertEqual(loaded_legacy, s_fh1)
        self.assertIsNone(getattr(loaded_legacy, "_file_names", None))

    def test_fm4_dlc_car_names_caches_pack_info(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack_path = root / "pack.stfs"
            pack_path.write_bytes(b"LIVE" + bytes(64))
            pack = forza_roster.Package(pack_path, "FM4", "Test Pack", 0x4D530910, 2)
            fm4_dlc._SOURCE_INFO.clear()
            with (
                mock.patch.object(fm4_dlc, "packages", return_value=[pack]),
                mock.patch.object(
                    forza_roster,
                    "pack_info",
                    return_value={"test_car_10": {"make": "Test", "display": "Test Car"}},
                ) as m_info,
            ):
                r1 = fm4_dlc.car_names(["TEST_Car_10"], cache=root)
                r2 = fm4_dlc.car_names(["TEST_Car_10"], cache=root)
            self.assertEqual(r1, r2)
            self.assertEqual(r1["TEST_Car_10"]["make"], "Test")
            self.assertEqual(m_info.call_count, 1)

    def test_upvh_lint_many_parallel_matches_sequential(self) -> None:
        import subprocess
        import sys

        from dsfforza.formats.vehicles import SSLP_RECORD

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sp = root / "archive.sp"
            # Minimal archive with 2 kind-0 VEHCs (intentionally incomplete so lint reports deterministic failures).
            sslp_hdr = bytearray(0x1C)
            struct.pack_into("<H", sslp_hdr, 2, 2)
            sslp_body = SSLP_RECORD.pack(1, 0, 0) + SSLP_RECORD.pack(2, 1, 0)
            vehc0 = _node("VEHC", [_node("NONR", [_leaf("MODL", b"\0" * 16), _leaf("UPVH", b"BAD!")], align=4)])
            vehc1 = _node("VEHC", [_node("NONR", [_leaf("MODL", b"\0" * 16), _leaf("UPVH", b"BAD!")], align=4)])
            ssic = _node("SSIC", [_node("NONR", [_leaf("SSLP", bytes(sslp_hdr) + sslp_body)], align=4)])
            with sp.open("wb") as f:
                write_chunk(f, None, [vehc0, vehc1, ssic])
            base_cmd = [
                sys.executable,
                "-m",
                "dsfforza.formats.upvh",
                "lint-many",
                str(sp),
                "--no-sound",
                "--allow-shared",
                "--car",
                "1:266",
                "--car",
                "2:266",
            ]
            r1 = subprocess.run([*base_cmd, "--jobs", "1"], capture_output=True, text=True, check=False)
            r2 = subprocess.run([*base_cmd, "--jobs", "2"], capture_output=True, text=True, check=False)
            self.assertEqual(r1.returncode, r2.returncode)
            self.assertEqual(r1.stdout, r2.stdout)
            rows = [json.loads(line) for line in r2.stdout.splitlines() if line.strip()]
            self.assertEqual([row["id"] for row in rows], [1, 2])

    def test_drop_caliper_retry_entries_keeps_independent_work(self) -> None:
        cache = {
            ("blur_disc", (0,)): "keep",
            "_cut_trim_sets": ["keep"],
            ("cockpit_fit",): "keep",
            ("_pe_sets", "k"): ["keep"],
            ("tex_plan", (0,)): "keep",
            ("tex_dds", "k", 205): b"keep",
            ("dmg_boxes", "k"): "keep",
            "_dmg_grids": {},
            ("_dmg_disp_cache", "k", 4): {},
            ("_dmg_uv1_cache", "k"): {},
            ("interior_built", 2): "drop",
            ("damage_host",): "drop",
            ("dmg_assign", 1): "drop",
            "_dmg_motion": "drop",
            ("lamps_done", 1): "drop",
            ("_post_convert", b"v"): "drop",
            "modified_panels": "drop",
        }
        port_car._drop_caliper_retry_entries(cache)
        kept = {k[0] if isinstance(k, tuple) else k for k in cache}
        self.assertEqual(
            kept,
            {
                "blur_disc",
                "_cut_trim_sets",
                "cockpit_fit",
                "_pe_sets",
                "tex_plan",
                "tex_dds",
                "dmg_boxes",
                "_dmg_grids",
                "_dmg_disp_cache",
                "_dmg_uv1_cache",
            },
        )


class TestGuiAssetsAndCarRender(unittest.TestCase):
    def test_dxt5_sparse_bit_exact_with_encode_dxt5(self) -> None:
        img = gui_assets.Image(64, 32)
        img.px[0:16] = bytes([10, 20, 30, 255, 40, 50, 60, 128, 70, 80, 90, 64, 100, 110, 120, 0])
        self.assertEqual(gui_assets._dxt5_sparse(img), dds.encode_dxt5(img.px, img.w, img.h))

    def test_car_render_sample_uint8_matches_float32_bit_exact(self) -> None:
        rng = np.random.default_rng(42)
        tex_u8 = rng.integers(0, 256, (16, 32, 4), dtype=np.uint8)
        tex_f32 = tex_u8.astype(np.float32) / 255
        uv = rng.uniform(-0.5, 1.5, (100, 2)).astype(np.float32)
        self.assertTrue(np.array_equal(car_render._sample(tex_u8, uv), car_render._sample(tex_f32, uv)))
        self.assertTrue(np.array_equal(car_render._sample_clamp(tex_u8, uv), car_render._sample_clamp(tex_f32, uv)))

    def test_vanilla_backdrop_subset_and_finalize_parity(self) -> None:
        w, h = gui_assets.PICTURE_SIZE
        # Synthetic 4-picture backdrop recovery test comparing full vs 2-worker subset+finalize.
        rng = np.random.default_rng(7)
        bg = rng.integers(30, 200, (h, w, 3), dtype=np.uint8)
        pics = []
        fake_fitted = {}
        glyph_masks = []
        for i in range(4):
            name = f"car_{i}"
            im = np.zeros((h, w, 4), dtype=np.uint8)
            im[..., :3] = bg
            im[..., 3] = 255
            car_m = np.zeros((h, w), dtype=bool)
            car_m[80 + i * 10 : 120 + i * 10, 100:200] = True
            im[car_m, :3] = 250
            pics.append((name, b"", im))
            fake_fitted[name] = (car_m, 0.99)
            glyph_masks.append(np.zeros((h, w), dtype=bool))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_gui = root / "gui.sp"
            fake_sp = root / "dngvehicles.sp"
            fake_fonts = root / "Fonts.fchunk"
            for p in (fake_gui, fake_sp, fake_fonts):
                p.write_bytes(b"stub")

            def fake_prepare(*_a, **_kw):
                return (
                    fake_gui,
                    fake_sp,
                    fake_fonts,
                    pics,
                    {n: [i + 1] for i, (n, _, _) in enumerate(pics)},
                    bg.astype(np.int16),
                    np.ones((h, w), bool),
                    glyph_masks,
                )

            def fake_fit(task):
                sids, _im, _gm = task
                return fake_fitted[f"car_{sids[0] - 1}"]

            with (
                mock.patch.object(gui_assets, "_prepare_vanilla_backdrop_inputs", side_effect=fake_prepare),
                mock.patch.object(gui_assets, "_vanilla_picture_records", return_value=pics),
                mock.patch.object(gui_assets, "_init_backdrop_worker"),
                mock.patch.object(gui_assets, "_fit_backdrop_car", side_effect=fake_fit),
                mock.patch.object(gui_assets, "VEHICLE_STATS_LUA", fake_gui),
                mock.patch.object(gui_assets.game_paths, "vanilla", return_value=fake_sp),
                mock.patch.object(gui_assets, "vanilla_file", return_value=fake_fonts),
            ):
                m1 = gui_assets.vanilla_backdrop_masks_subset(fake_gui, car_keys=["car_0", "car_1"])
                m2 = gui_assets.vanilla_backdrop_masks_subset(fake_gui, car_keys=["car_2", "car_3"])
                merged_masks = {**m1, **m2}
                img_sub, cov_sub = gui_assets.vanilla_backdrop_finalize(
                    merged_masks, fake_gui, cache_dir=root / "c1", fill_unknown=False
                )
                img_full, cov_full = gui_assets.vanilla_backdrop_with_coverage(
                    fake_gui, rebuild=True, jobs=1, cache_dir=root / "c2", fill_unknown=False
                )
            self.assertEqual(bytes(img_sub.px), bytes(img_full.px))
            self.assertTrue(np.array_equal(cov_sub, cov_full))


if __name__ == "__main__":
    unittest.main()
