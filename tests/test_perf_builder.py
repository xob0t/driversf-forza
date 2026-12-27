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
    def test_batch_defers_gui_and_traffic_while_saving_state_durably(self) -> None:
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

            with (
                mock.patch.object(car_manager, "_write_text", side_effect=counting_write),
                mock.patch.object(m, "generate_gui") as m_gui,
                mock.patch.object(m, "write_traffic") as m_traffic,
            ):
                # Empty batch should not regenerate GUI or traffic.
                with m.batch():
                    pass
                self.assertEqual(m_gui.call_count, 0)
                self.assertEqual(m_traffic.call_count, 0)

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
                    # Durable per-change state/list writes preserve rollback safety (3 changes x 3 files = 9).
                    self.assertEqual(write_calls, 9)
                    # Expensive GUI & traffic regeneration stay deferred until batch exit.
                    self.assertEqual(m_gui.call_count, 0)
                    self.assertEqual(m_traffic.call_count, 0)
                self.assertEqual(m_gui.call_count, 1)
                self.assertEqual(m_traffic.call_count, 1)

    def test_renders_releases_jobpool_slots_on_error(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        from dsfforza.build import jobpool

        released: list[int] = []

        class FakeSlot:
            def __init__(self, idx: int) -> None:
                self.idx = idx

            def release(self) -> None:
                released.append(self.idx)

        fake_ui = mock.MagicMock()
        fake_ui.names = set()
        cars = [{"spool_id": 1, "media": "A"}, {"spool_id": 2, "media": "B"}]

        # 1. Context manager releases slots even if an exception occurs inside the with-block.
        with (
            mock.patch.object(jobpool, "lease", return_value=[FakeSlot(1), FakeSlot(2)]),
            self.assertRaises(RuntimeError),
            gui_assets._Renders(lambda _s: Path("x"), cars, fake_ui, 2, False, set(), None, None),
        ):
            raise RuntimeError("boom")
        self.assertEqual(released, [1, 2])

        # 2. Failed ThreadPoolExecutor construction also releases leased slots.
        released.clear()
        with (
            mock.patch.object(jobpool, "lease", return_value=[FakeSlot(3), FakeSlot(4)]),
            mock.patch.object(ThreadPoolExecutor, "__init__", side_effect=OSError("no threads")),
            self.assertRaises(OSError),
        ):
            gui_assets._Renders(lambda _s: Path("x"), cars, fake_ui, 2, False, set(), None, None)
        self.assertEqual(released, [3, 4])

    def test_batch_transactional_commit_writes_once_and_rolls_back_on_save_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "game"
            (game / "plugins").mkdir(parents=True)
            (game / "plugins" / "dsfcars.asi").write_bytes(
                b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages\0"
            )
            m = car_manager.Manager(game, log=lambda *_: None)

            def make_manifest(key: str, ver: int) -> dict:
                return {
                    "format": dsfcar.FORMAT,
                    "format_version": dsfcar.FORMAT_VERSION,
                    "key": key,
                    "version": ver,
                    "car": {"file": "car.sp", "sha256": f"{ver:064x}", "model_id": 1, "host": 205},
                    "names": {
                        "display": f"Car {key} v{ver}",
                        "make": "TEST",
                        "model": key,
                        "family": None,
                        "year": 2010,
                        "maker_group": "TEST",
                    },
                    "garage": {},
                    "images": {},
                    "requires": ["archive.packages", "archive.ids"],
                }

            # 1. Install 3 cars in a batch: manager.json/cars.txt/packages.lua written ONCE at batch exit.
            write_calls = 0
            real_write = car_manager._write_text

            def counting_write(path: Path, text: str) -> None:
                nonlocal write_calls
                if path.name in (car_manager.STATE, car_manager.LIST, "packages.lua"):
                    write_calls += 1
                real_write(path, text)

            with (
                mock.patch.object(car_manager, "_write_text", side_effect=counting_write),
                mock.patch.object(m, "generate_gui"),
                mock.patch.object(m, "write_traffic"),
            ):
                with m.batch():
                    for idx in range(3):
                        key = f"forza.fh1.TX_{idx}"
                        m._install_loaded(make_manifest(key, 1), b"v1-car-sp", {}, uids=frozenset())
                    self.assertEqual(write_calls, 0)
                # Written exactly once at exit: manager.json + cars.txt + packages.lua = 3.
                self.assertEqual(write_calls, 3)

            # 2. Upgrade all 3 cars in a batch where writing manager.json fails: ALL 3 folders must
            # roll back to their v1 contents and state must stay at v1!
            def failing_state_write(path: Path, text: str) -> None:
                if path.name == car_manager.STATE:
                    raise OSError("disk full")
                real_write(path, text)

            with (
                mock.patch.object(car_manager, "_write_text", side_effect=failing_state_write),
                mock.patch.object(m, "generate_gui"),
                mock.patch.object(m, "write_traffic"),
                self.assertRaises(OSError),
                m.batch(),
            ):
                for idx in range(3):
                    key = f"forza.fh1.TX_{idx}"
                    m._install_loaded(make_manifest(key, 2), b"v2-car-sp", {}, uids=frozenset())

            for idx in range(3):
                key = f"forza.fh1.TX_{idx}"
                self.assertEqual((m.cars_dir / key / dsfcar.CAR).read_bytes(), b"v1-car-sp")
                self.assertEqual(m.state["cars"][key]["version"], 1)
                self.assertFalse((m.cars_dir / f"{key}.old").exists())

    def test_plugin_capabilities_cache_invalidates_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dsfcars.asi"
            p.write_bytes(b"DSFCARS-CAPABILITIES: archive.packages archive.ids\0")
            c1 = car_manager.plugin_capabilities(p)
            self.assertEqual(c1, {"archive.packages", "archive.ids"})
            # Mutating returned set must not pollute cache.
            c1.add("fake")
            self.assertEqual(car_manager.plugin_capabilities(p), {"archive.packages", "archive.ids"})
            # Rewriting plugin with different size invalidates cache.
            p.write_bytes(b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages\0")
            self.assertEqual(car_manager.plugin_capabilities(p), {"archive.packages", "archive.ids", "lua.packages"})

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
                mock.patch.object(gui_assets.backdrop, "_prepare_vanilla_backdrop_inputs", side_effect=fake_prepare),
                mock.patch.object(gui_assets.backdrop, "_vanilla_picture_records", return_value=pics),
                mock.patch.object(gui_assets.backdrop, "_init_backdrop_worker"),
                mock.patch.object(gui_assets.backdrop, "_fit_backdrop_car", side_effect=fake_fit),
                mock.patch.object(gui_assets, "VEHICLE_STATS_LUA", fake_gui),
                mock.patch.object(gui_assets.game_paths, "vanilla", return_value=fake_sp),
                mock.patch.object(gui_assets.backdrop, "vanilla_file", return_value=fake_fonts),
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

    def test_scene_bounds_and_pos_f32_cache_invalidate_on_rebind(self) -> None:
        pos1 = np.array([[[0.0, 1.0, 2.0], [3.0, -1.0, 4.0], [1.0, 2.0, 0.0]]], dtype=np.float32)
        nrm = np.zeros_like(pos1)
        uv = np.zeros((1, 3, 2), dtype=np.float32)
        ao = np.ones((1, 3), dtype=np.float32)
        mat = np.zeros((1,), dtype=np.int32)
        scene = car_render.Scene(pos1, nrm, uv, ao, mat, [])
        lo1, hi1 = scene.bounds()
        self.assertTrue(np.array_equal(lo1, np.array([0.0, -1.0, 0.0], dtype=np.float32)))
        self.assertTrue(np.array_equal(hi1, np.array([3.0, 2.0, 4.0], dtype=np.float32)))
        self.assertIs(scene.bounds()[0], lo1)
        f1 = scene._pos_f32()
        self.assertIs(scene._pos_f32(), f1)
        self.assertTrue(f1.flags.c_contiguous)
        pos2 = np.array([[[-5.0, 0.0, 1.0], [2.0, 6.0, 3.0], [0.0, 0.0, 0.0]]], dtype=np.float32)
        scene.pos = pos2
        lo2, hi2 = scene.bounds()
        self.assertTrue(np.array_equal(lo2, np.array([-5.0, 0.0, 0.0], dtype=np.float32)))
        self.assertTrue(np.array_equal(hi2, np.array([2.0, 6.0, 3.0], dtype=np.float32)))
        self.assertIsNot(scene._pos_f32(), f1)

    def test_car_render_base_u8_and_to_rgba_active_bit_exact(self) -> None:
        rng = np.random.default_rng(123)
        raw = rng.integers(0, 256, (64, 4), dtype=np.uint8)
        f32 = raw.astype(np.float32) / 255
        colour = np.array([0.35, 0.12, 0.78], dtype=np.float32)
        colour_arr = rng.uniform(0.0, 1.0, (64, 3)).astype(np.float32)
        for kind, packed, col in (
            ("paint", True, colour_arr),
            ("paint", False, colour_arr),
            ("textured", False, colour),
            ("lights", False, colour),
            ("trim", False, colour),
        ):
            mat = car_render.Material(kind, colour, None, packed)
            got = car_render._base_u8(mat, raw, col, 64)
            ref = car_render._base(mat, f32, col, 64)
            self.assertTrue(np.array_equal(got, ref), f"mismatch for {(kind, packed)}")

        rgb = np.zeros((16 * 20, 3), dtype=np.float32)
        alpha = np.zeros((16 * 20,), dtype=np.float32)
        active = np.flatnonzero((np.arange(16 * 20) % 3) == 0)
        rgb[active] = rng.uniform(0.0, 1.5, (len(active), 3)).astype(np.float32)
        alpha[active] = rng.uniform(0.0, 1.0, len(active)).astype(np.float32)
        self.assertTrue(
            np.array_equal(
                car_render.to_rgba(rgb, alpha, 20, 16, active=active),
                car_render.to_rgba(rgb, alpha, 20, 16),
            )
        )

    def test_dilate_rect_and_paste_and_multi_maker_edge_case(self) -> None:
        # _dilate_rect cropped vs direct pixel-by-pixel asymmetric dilation reference
        for mask in (
            np.zeros((24, 32), dtype=bool),
            np.pad(np.ones((4, 5), dtype=bool), ((10, 10), (13, 14))),
            np.pad(np.ones((3, 3), dtype=bool), ((0, 21), (29, 0))),
        ):
            got = gui_assets._dilate_rect(mask, (3, 2, 4, 1))
            ref = np.zeros_like(mask)
            for py, px in zip(*np.nonzero(mask)):
                ref[max(0, py - 2) : min(mask.shape[0], py + 2), max(0, px - 3) : min(mask.shape[1], px + 5)] = True
            self.assertTrue(np.array_equal(got, ref))

        # Image.paste exact parity (0, 255, and partial alpha)
        rng = np.random.default_rng(9)
        dst1 = gui_assets.Image(16, 12)
        dst1.px[:] = rng.integers(0, 256, 16 * 12 * 4, dtype=np.uint8).tobytes()
        dst2 = gui_assets.Image(16, 12, bytearray(dst1.px))
        src = gui_assets.Image(10, 8)
        s_arr = rng.integers(0, 256, (8, 10, 4), dtype=np.uint8)
        s_arr[0:2, :, 3] = 0
        s_arr[2:4, :, 3] = 255
        src.px[:] = s_arr.tobytes()
        dst1.paste(src, 4, 3)
        # Reference full-frame Porter-Duff over (matching pre-optimization Image.paste)
        da = dst2.array().astype(np.float64)
        sa = src.array().astype(np.float64)
        sub = da[3:11, 4:14]
        a = sa[..., 3] / 255
        b = sub[..., 3] / 255
        out_a = a + b * (1 - a)
        nz = a > 0
        rgb_out = (sa[..., :3] * a[..., None] + sub[..., :3] * (b * (1 - a))[..., None]) / np.where(
            out_a > 0, out_a, 1.0
        )[..., None]
        sub[nz, :3] = np.floor(rgb_out[nz] + 0.5)
        sub[nz, 3] = np.floor(out_a[nz] * 255 + 0.5)
        dst2.px[:] = da.astype(np.uint8).tobytes()
        self.assertEqual(bytes(dst1.px), bytes(dst2.px))

        # _multi_maker_dxt5_ref: block value with more distinct makers (>= min_makers) but < min_pics
        # must win max() and be rejected instead of falling through to a secondary block value.
        w, h = gui_assets.PICTURE_SIZE
        bw, bh = w // 4, h // 4
        hdr = dds.dds_header(w, h, 1, b"DXT5")
        blk_a = b"\x20\x00\x40\x00\x11\x22\x33\x44"  # 4 distinct makers, 4 pics (< min_pics=5)
        blk_b = b"\x60\x00\x80\x00\x55\x66\x77\x88"  # 3 distinct makers, 6 pics (>= min_pics=5)
        by, bx = gui_assets.PANEL[1] // 4, gui_assets.PANEL[0] // 4
        dds_list, makers = [], []
        for i in range(10):
            arr = np.zeros((bh, bw, 16), dtype=np.uint8)
            arr[:, :, 8:16] = 0
            arr[by, bx, 8:16] = np.frombuffer(blk_a if i < 4 else blk_b, np.uint8)
            dds_list.append(hdr + arr.tobytes())
            makers.append(i if i < 4 else 10 + (i % 3))
        _, ref_known = gui_assets._multi_maker_dxt5_ref(dds_list, makers, min_makers=3, min_pics=5)
        self.assertFalse(bool(ref_known[by * 4 : (by + 1) * 4, bx * 4 : (bx + 1) * 4].any()))


class TestHostSelectAndLintInProcess(unittest.TestCase):
    def test_gamedb_tables_minimal_schema_and_vertex_roots(self) -> None:
        import sqlite3

        from dsfforza.build import host_select as hs
        from dsfforza.convert.damage import part_components

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "min.slt"
            con = sqlite3.connect(db)
            con.executescript(
                "CREATE TABLE Data_Car (Id, MediaName, Year, CylinderID);"
                "CREATE TABLE List_Cylinders (CylinderID, Number);"
                "CREATE TABLE Data_CarBody (Id);"
                "INSERT INTO List_Cylinders VALUES (1, 6);"
                "INSERT INTO Data_Car VALUES (4, 'TEST_Car_99', 1999, 1);"
                "INSERT INTO Data_CarBody VALUES (4000);"
            )
            con.commit()
            con.close()
            cars, bodies = hs._gamedb_tables(db)
            self.assertEqual(cars["test_car_99"]["CylNumber"], 6)
            self.assertEqual(bodies[4000], {"Id": 4000})

        tris = [(0, 1, 2), (2, 3, 4), (5, 6, 7), (7, 8, 5), (9, 10, 11)]
        roots = hs._vertex_roots([t[0] for t in tris], [t[1] for t in tris], [t[2] for t in tris], 12)
        got_groups = {}
        for ti, t in enumerate(tris):
            got_groups.setdefault(roots[t[0]], []).append(ti)
        ref_groups = {}
        for ti, cid in enumerate(part_components([[t[0], t[1], t[2]] for t in tris])):
            ref_groups.setdefault(cid, []).append(ti)
        self.assertEqual(sorted(got_groups.values()), sorted(ref_groups.values()))

    def test_lint_all_in_process_matches_subprocess_and_vanilla_cache_roundtrip(self) -> None:
        import subprocess
        import sys

        from dsfforza.formats.vehicles import SSLP_RECORD

        # Pack/unpack round-trip of vanilla lint base
        key = ("c:\\fake\\dngvehicles.sp", 123456, 7890123)
        sample_base = {
            "vehcs": [(0, 512, "Car_A", b"\x01" * 16), (1, 256, "Car_B", b"\x02" * 8)],
            "sound_contents": [{100: b"a" * 20, 200: b"b" * 20}],
            "sound_cars": [(62, 0, True, 0), (63, 1, False, -1)],
        }
        packed = port_batch._pack_vanilla_lint_base(key, sample_base)
        self.assertEqual(port_batch._unpack_vanilla_lint_base(packed, key), sample_base)
        self.assertIsNone(port_batch._unpack_vanilla_lint_base(packed, ("other", 123456, 7890123)))

        # In-process lint_all vs subprocess upvh lint-many on a synthetic 2-car archive
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sp = root / "archive.sp"
            sslp_hdr = bytearray(0x1C)
            struct.pack_into("<H", sslp_hdr, 2, 2)
            sslp_body = SSLP_RECORD.pack(1, 0, 0) + SSLP_RECORD.pack(2, 1, 0)
            vehc0 = _node("VEHC", [_node("NONR", [_leaf("MODL", b"\0" * 16), _leaf("UPVH", b"BAD!")], align=4)])
            vehc1 = _node("VEHC", [_node("NONR", [_leaf("MODL", b"\0" * 16), _leaf("UPVH", b"BAD!")], align=4)])
            ssic = _node("SSIC", [_node("NONR", [_leaf("SSLP", bytes(sslp_hdr) + sslp_body)], align=4)])
            with sp.open("wb") as f:
                write_chunk(f, None, [vehc0, vehc1, ssic])
            cars = [
                {"media": "CAR_A", "spool_id": 1, "host": 266},
                {"media": "CAR_B", "spool_id": 2, "host": 266},
            ]
            with mock.patch.dict(os.environ, {"DSFFORZA_CACHE_DIR": tmp}):
                facts_in = port_batch.lint_all(sp, sp, cars, 1, log=lambda *_: None, facts=True)
            cmd = [
                sys.executable,
                "-m",
                "dsfforza.formats.upvh",
                "lint-many",
                str(sp),
                "--vanilla",
                str(sp),
                "--jobs",
                "1",
                "--facts",
                "--car",
                "1:266",
                "--car",
                "2:266",
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            rows = {
                json.loads(line)["id"]: json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")
            }
            for c in cars:
                r = rows[c["spool_id"]]
                self.assertEqual(c["lint"], "ok" if r["ok"] else r["text"].strip())
                self.assertEqual(facts_in[c["media"]], r["facts"])


class TestPackagingOptimizations(unittest.TestCase):
    @staticmethod
    def _make_chunk_and_archive(root: Path, *, car_id: int = 1, host: int = 205) -> tuple[Path, Path]:
        from tests.test_car_package import leaf, node, vsct_record
        from tests.test_dsfcar import vehc

        chunk = root / "TEST_Car_10.chnk"
        chunk.parent.mkdir(parents=True, exist_ok=True)
        with chunk.open("wb") as f:
            write_chunk(f, None, [vehc(car_id), vehc(None), vehc(None)])
        records = b"".join(vsct_record(c, b"host") for c in (host, 266) for _ in range(3))
        table = b"VSCT" + struct.pack("<HH", 1, 6) + records
        dsf = root / "dngvehicles.sp"
        with dsf.open("wb") as f:
            write_chunk(f, None, [node("SSIC", [node("NONR", [leaf("VSCT", table)], align=4)])])
        return chunk, dsf

    def test_make_bytes_fast_matches_fallback_bit_for_bit(self) -> None:
        from dsfforza.build import car_package

        with tempfile.TemporaryDirectory() as tmp:
            chunk, dsf = self._make_chunk_and_archive(Path(tmp), car_id=7, host=205)
            raw_bytes = chunk.read_bytes()
            sha_out: list[str] = []
            old_id_fast, fast_ba = car_package.make_bytes(
                chunk, None, 205, dsf, as_bytearray=True, raw_sha256_out=sha_out
            )
            self.assertEqual(old_id_fast, 7)
            self.assertIsInstance(fast_ba, bytearray)
            self.assertEqual(len(sha_out), 1)
            self.assertEqual(sha_out[0], dsfcar.sha256(raw_bytes))

            with mock.patch.object(car_package, "_make_bytes_fast", return_value=None):
                old_id_slow, slow_b = car_package.make_bytes(chunk, None, 205, dsf)
            self.assertEqual(old_id_slow, 7)
            self.assertEqual(bytes(fast_ba), slow_b)

            # Corrupt/non-CHNK header falls back safely (returns None from fast path).
            bad = Path(tmp) / "bad.chnk"
            bad.write_bytes(b"NOPE" + b"\0" * 64)
            self.assertIsNone(car_package._make_bytes_fast(bad, b"\0" * 16))

    def test_dsfcar_incremental_reuse_and_invalidation(self) -> None:
        from tests.test_dsfcar import dds

        from dsfforza.build import car_package

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build = root / "build"
            (build / "work").mkdir(parents=True)
            (build / "pack" / "pictures").mkdir(parents=True)
            chunk, dsf = self._make_chunk_and_archive(build / "work", car_id=1, host=205)
            (build / "pack" / "pictures" / "dsfforza_test_car_10.dds").write_bytes(dds())
            dng = {
                "vanilla": str(dsf),
                "cars": [
                    {
                        "media": "TEST_Car_10",
                        "game": "FH1",
                        "name": "Test Car (2010)",
                        "year": 2010,
                        "spool_id": 1,
                        "host": 205,
                        "sound": {"sound_host": 205},
                        "handling": {"bars": {"Speed": 0.5, "Strength": 0.25, "Drift": 0.75}},
                    }
                ],
            }
            (build / "dngvehicles.json").write_text(json.dumps(dng), encoding="utf-8")

            class FakeImage:
                def __init__(self, w: int, h: int, px: bytearray) -> None:
                    self.w, self.h, self.px = w, h, px

            gui = mock.MagicMock()
            gui.Image = FakeImage
            gui.car_texts.return_value = {"TEST_Car_10": {"make": "TEST", "model": "CAR", "family": None, "year": 2010}}
            gui.dsf_make.return_value = "TEST"
            gui.logo_image.return_value = None
            gui.maker_badge.return_value = FakeImage(32, 32, bytearray(32 * 32 * 4))
            gui.badge_glyph.side_effect = lambda img: img
            gui.picture_plate_keys.return_value = []
            gui.nameplate.return_value = FakeImage(64, 24, bytearray(64 * 24 * 4))
            gui.emblem_texture.return_value = dds()
            gui.CARD_ATLAS_SIZE = (512, 256)
            gui.PICTURE_SIZE = (512, 256)
            gui.CELL = 99
            gui.BADGE_BOX = (98, 56)
            gui.TEXT_BADGE_H = 56

            out1 = root / "b1" / "packages"
            idx1 = root / "b1" / "pack" / dsfcar.PACKAGE_INDEX
            out2 = root / "b2" / "packages"
            idx2 = root / "b2" / "pack" / dsfcar.PACKAGE_INDEX
            out3 = root / "b3" / "packages"
            idx3 = root / "b3" / "pack" / dsfcar.PACKAGE_INDEX
            with mock.patch.object(dsfcar, "_gui", return_value=gui):
                [p1] = dsfcar.pack(
                    build,
                    ["TEST_Car_10"],
                    out1,
                    version=1,
                    builder="release v0.5.0",
                    reuse_index_path=idx1,
                    log=lambda *_: None,
                )
                self.assertTrue(idx1.is_file())
                # Second pack with identical inputs reuses without invoking car_package.make_bytes.
                with mock.patch.object(car_package, "make_bytes", side_effect=AssertionError("must reuse")):
                    [p2] = dsfcar.pack(
                        build,
                        ["TEST_Car_10"],
                        out2,
                        version=1,
                        builder="release v0.5.0",
                        reuse_dirs=[out1],
                        reuse_index_path=idx2,
                        log=lambda *_: None,
                    )
                    # In-place reuse (out_dir == reuse_dir) also succeeds without unlinking source.
                    [p2_same] = dsfcar.pack(
                        build,
                        ["TEST_Car_10"],
                        out2,
                        version=1,
                        builder="release v0.5.0",
                        reuse_dirs=[out2],
                        reuse_index_path=idx2,
                        log=lambda *_: None,
                    )
                self.assertEqual(p1.read_bytes(), p2.read_bytes())
                self.assertEqual(p1.read_bytes(), p2_same.read_bytes())

                # Changing builder invalidates reuse and rebuilds cleanly.
                with mock.patch.object(car_package, "make_bytes", wraps=car_package.make_bytes) as m_make:
                    [p3] = dsfcar.pack(
                        build,
                        ["TEST_Car_10"],
                        out3,
                        version=1,
                        builder="release v0.6.0",
                        reuse_dirs=[out1],
                        reuse_index_path=idx3,
                        log=lambda *_: None,
                    )
                    self.assertEqual(m_make.call_count, 1)
                self.assertEqual(dsfcar.validate(p3), [])
                # Corrupting the prior package forces rebuild instead of reusing broken bytes.
                p3.write_bytes(b"corrupt")
                out4 = root / "b4" / "packages"
                idx4 = root / "b4" / "pack" / dsfcar.PACKAGE_INDEX
                with mock.patch.object(car_package, "make_bytes", wraps=car_package.make_bytes) as m_make2:
                    [p4] = dsfcar.pack(
                        build,
                        ["TEST_Car_10"],
                        out4,
                        version=1,
                        builder="release v0.6.0",
                        reuse_dirs=[out3],
                        reuse_index_path=idx4,
                        log=lambda *_: None,
                    )
                    self.assertEqual(m_make2.call_count, 1)
                self.assertEqual(dsfcar.validate(p4), [])
                self.assertEqual(chunk.is_file(), True)

    def test_fm4_dlc_pack_ui_cached_disk_roundtrip_and_invalidation(self) -> None:
        from tests.test_dlc import _assets

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = _assets(root / "assets")
            cache_dir = root / "cache"
            packs = forza_roster.unique_packages(forza_roster.dlc_packages(assets))
            fm4_dlc._PACK_UI_CACHE.clear()
            with mock.patch.dict(os.environ, {"DSFFORZA_CACHE_DIR": str(cache_dir)}):
                ui1 = fm4_dlc.PackUI.cached(packs)
                cache_file = cache_dir / "fm4" / "pack-ui.json"
                self.assertTrue(cache_file.is_file())
                # Clearing in-memory cache loads from disk without rescanning DLC packs.
                fm4_dlc._PACK_UI_CACHE.clear()
                with mock.patch.object(
                    forza_roster, "pack_contents", side_effect=AssertionError("must hit disk cache")
                ):
                    ui2 = fm4_dlc.PackUI.cached(packs)
                self.assertEqual(ui1.files, ui2.files)
                self.assertEqual(ui1.keys, ui2.keys)
                # Touching a pack file invalidates both memory and disk caches.
                st = packs[0].path.stat()
                os.utime(packs[0].path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
                with mock.patch.object(forza_roster, "pack_contents", wraps=forza_roster.pack_contents) as m_scan:
                    fm4_dlc.PackUI.cached(packs)
                    self.assertEqual(m_scan.call_count, len(packs))

    def test_direct_byte_scanners_handle_malformed_buffers(self) -> None:
        from tests.test_dsfcar import car_sp

        with tempfile.TemporaryDirectory() as tmp:
            sp = car_sp(Path(tmp) / "ok.sp", car=3, host=205)
            info = dsfcar.inspect_car_sp(sp)
            self.assertEqual(dict(info.id_fields).get("VO3D"), 3)
            self.assertEqual(car_manager._bytes_defined_uids(sp), car_manager.sp_uids(sp))
            # Truncated/non-CHNK buffers return None / parse_error safely without raising.
            for bad in (b"", b"CHNK", b"NOPE" + b"\0" * 64, sp[:24]):
                self.assertIsNone(car_manager._bytes_defined_uids(bad))
                self.assertIsNone(dsfcar._parse_raw_chnk(memoryview(bad), 0, len(bad)))
                self.assertIsNotNone(dsfcar.inspect_car_sp(bad).parse_error)

    def test_batch_rollback_on_mid_batch_error_nested_duplicate_mixed_and_partial_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "game"
            (game / "plugins").mkdir(parents=True)
            (game / "plugins" / "dsfcars.asi").write_bytes(
                b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages\0"
            )
            m = car_manager.Manager(game, log=lambda *_: None)

            def mk_m(key: str, ver: int) -> dict:
                return {
                    "format": dsfcar.FORMAT,
                    "format_version": dsfcar.FORMAT_VERSION,
                    "key": key,
                    "version": ver,
                    "car": {"file": "car.sp", "sha256": f"{ver:064x}", "model_id": 1, "host": 205},
                    "names": {
                        "display": f"Car {key} v{ver}",
                        "make": "TEST",
                        "model": key,
                        "family": None,
                        "year": 2010,
                        "maker_group": "TEST",
                    },
                    "garage": {},
                    "images": {},
                    "requires": ["archive.packages", "archive.ids"],
                }

            # Seed initial car A (v1) and car B (v1).
            with mock.patch.object(m, "generate_gui"), mock.patch.object(m, "write_traffic"), m.batch():
                m._install_loaded(mk_m("forza.fh1.A_01", 1), b"a-v1", {}, uids=frozenset({b"11111111"}))
                m._install_loaded(mk_m("forza.fh1.B_01", 1), b"b-v1", {}, uids=frozenset({b"22222222"}))

            orig_state_bytes = (m.cars_dir / car_manager.STATE).read_bytes()
            orig_list_bytes = (m.cars_dir / car_manager.LIST).read_bytes()
            orig_lua_bytes = (m.game / car_manager.LUA).read_bytes()

            # 1. Mid-batch failure after duplicate upgrade + disable + remove + new install rolls EVERYTHING back.
            with (
                mock.patch.object(m, "generate_gui") as m_gui,
                mock.patch.object(m, "write_traffic") as m_traf,
                self.assertRaises(SystemExit),
                m.batch(atomic=True),
            ):
                m._install_loaded(mk_m("forza.fh1.A_01", 2), b"a-v2", {}, uids=frozenset({b"11111112"}))
                m._install_loaded(mk_m("forza.fh1.A_01", 3), b"a-v3", {}, uids=frozenset({b"11111113"}))
                m.set_enabled("forza.fh1.A_01", enabled=False)
                m.remove("forza.fh1.B_01")
                m._install_loaded(mk_m("forza.fh1.C_01", 1), b"c-v1", {}, uids=frozenset({b"33333333"}))
                raise SystemExit("second package failed")

            self.assertEqual(m_gui.call_count, 0)
            self.assertEqual(m_traf.call_count, 0)
            self.assertFalse(m._dirty)
            self.assertEqual((m.cars_dir / "forza.fh1.A_01" / dsfcar.CAR).read_bytes(), b"a-v1")
            self.assertEqual((m.cars_dir / "forza.fh1.B_01" / dsfcar.CAR).read_bytes(), b"b-v1")
            self.assertFalse((m.cars_dir / "forza.fh1.C_01").exists())
            self.assertEqual((m.cars_dir / car_manager.STATE).read_bytes(), orig_state_bytes)
            self.assertEqual((m.cars_dir / car_manager.LIST).read_bytes(), orig_list_bytes)
            self.assertEqual((m.game / car_manager.LUA).read_bytes(), orig_lua_bytes)
            fresh = car_manager.Manager(game, log=lambda *_: None)
            self.assertEqual(sorted(fresh.state["cars"]), ["forza.fh1.A_01", "forza.fh1.B_01"])
            self.assertTrue(fresh.state["cars"]["forza.fh1.A_01"]["enabled"])
            self.assertEqual(fresh.state["cars"]["forza.fh1.A_01"]["version"], 1)
            self.assertNotIn("forza.fh1.C_01", fresh.state["ids"])

            # 2. Nested batch savepoint: inner-only failure does NOT leak _dirty (no GUI/traffic run).
            with (
                mock.patch.object(m, "generate_gui") as m_gui2,
                mock.patch.object(m, "write_traffic") as m_traf2,
                m.batch(atomic=True),
                self.assertRaises(RuntimeError),
                m.batch(),
            ):
                m._install_loaded(mk_m("forza.fh1.E_01", 1), b"e-v1", {}, uids=frozenset({b"55555555"}))
                raise RuntimeError("inner-only fail")
            self.assertEqual(m_gui2.call_count, 0)
            self.assertEqual(m_traf2.call_count, 0)
            self.assertFalse(m._dirty)
            self.assertFalse((m.cars_dir / "forza.fh1.E_01").exists())
            self.assertNotIn("forza.fh1.E_01", m.state["ids"])

            # 3. Nested batch with outer work + caught inner failure commits outer only.
            with mock.patch.object(m, "generate_gui"), mock.patch.object(m, "write_traffic"), m.batch(atomic=True):
                m._install_loaded(mk_m("forza.fh1.D_01", 1), b"d-v1", {}, uids=frozenset({b"44444444"}))
                with self.assertRaises(RuntimeError), m.batch():
                    m._install_loaded(mk_m("forza.fh1.E_01", 1), b"e-v1", {}, uids=frozenset({b"55555555"}))
                    raise RuntimeError("inner fail")
            self.assertTrue((m.cars_dir / "forza.fh1.D_01" / dsfcar.CAR).is_file())
            self.assertFalse((m.cars_dir / "forza.fh1.E_01").exists())
            self.assertNotIn("forza.fh1.E_01", m.state["ids"])

    def test_atomic_batch_defers_reassign_and_refuses_explicit_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "game"
            (game / "plugins").mkdir(parents=True)
            (game / "plugins" / "dsfcars.asi").write_bytes(
                b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages\0"
            )
            m = car_manager.Manager(game, log=lambda *_: None)

            def mk_m(key: str) -> dict:
                return {
                    "format": dsfcar.FORMAT,
                    "format_version": dsfcar.FORMAT_VERSION,
                    "key": key,
                    "version": 1,
                    "car": {"file": "car.sp", "sha256": "1" * 64, "model_id": 1, "host": 205},
                    "names": {
                        "display": f"Car {key}",
                        "make": "TEST",
                        "model": key,
                        "family": None,
                        "year": 2010,
                        "maker_group": "TEST",
                    },
                    "garage": {},
                    "images": {},
                    "requires": ["archive.packages", "archive.ids"],
                }

            with mock.patch.object(m, "generate_gui"), mock.patch.object(m, "write_traffic"), m.batch(atomic=True):
                m._install_loaded(mk_m("forza.fh1.A_01"), b"a-v1", {}, uids=frozenset({b"11111111"}))
                m._install_loaded(mk_m("forza.fh1.B_01"), b"b-v1", {}, uids=frozenset({b"22222222"}))

            orig_state_bytes = (m.cars_dir / car_manager.STATE).read_bytes()
            orig_b_id = m.state["cars"]["forza.fh1.B_01"]["id"]
            for op_name, op in (
                ("save", m.save),
                ("save_state", m.save_state),
                ("seed", m.seed),
                ("uninstall", m.uninstall),
            ):
                with (
                    mock.patch.object(car_manager, "archive_ids", return_value={orig_b_id}),
                    mock.patch.object(m, "generate_gui") as m_gui,
                    mock.patch.object(m, "write_traffic") as m_traf,
                    self.assertRaises(RuntimeError, msg=op_name),
                    m.batch(atomic=True),
                ):
                    m.set_enabled("forza.fh1.A_01", enabled=False)
                    new_b_id = m.reassign("forza.fh1.B_01")
                    self.assertNotEqual(new_b_id, orig_b_id)
                    op()
                self.assertEqual(m_gui.call_count, 0, op_name)
                self.assertEqual(m_traf.call_count, 0, op_name)
                self.assertFalse(m._dirty, op_name)
                self.assertTrue(m.state["cars"]["forza.fh1.A_01"]["enabled"], op_name)
                self.assertEqual(m.state["cars"]["forza.fh1.B_01"]["id"], orig_b_id, op_name)
                self.assertEqual(m.state["ids"]["forza.fh1.B_01"], orig_b_id, op_name)
                self.assertEqual((m.cars_dir / car_manager.STATE).read_bytes(), orig_state_bytes, op_name)
                self.assertTrue((m.cars_dir / "forza.fh1.A_01" / dsfcar.CAR).is_file(), op_name)
                self.assertTrue((m.cars_dir / "forza.fh1.B_01" / dsfcar.CAR).is_file(), op_name)

    def test_batch_partial_save_failure_restores_all_three_state_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "game"
            (game / "plugins").mkdir(parents=True)
            (game / "plugins" / "dsfcars.asi").write_bytes(
                b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages\0"
            )
            m = car_manager.Manager(game, log=lambda *_: None)

            def mk_m(key: str, ver: int) -> dict:
                return {
                    "format": dsfcar.FORMAT,
                    "format_version": dsfcar.FORMAT_VERSION,
                    "key": key,
                    "version": ver,
                    "car": {"file": "car.sp", "sha256": f"{ver:064x}", "model_id": 1, "host": 205},
                    "names": {
                        "display": f"Car {key} v{ver}",
                        "make": "TEST",
                        "model": key,
                        "family": None,
                        "year": 2010,
                        "maker_group": "TEST",
                    },
                    "garage": {},
                    "images": {},
                    "requires": ["archive.packages", "archive.ids"],
                }

            with mock.patch.object(m, "generate_gui"), mock.patch.object(m, "write_traffic"), m.batch():
                m._install_loaded(mk_m("forza.fh1.A_01", 1), b"a-v1", {}, uids=frozenset({b"11111111"}))

            pre_state = (m.cars_dir / car_manager.STATE).read_bytes()
            pre_list = (m.cars_dir / car_manager.LIST).read_bytes()
            pre_lua = (m.game / car_manager.LUA).read_bytes()
            real_write = car_manager._write_text
            for fail_name in (car_manager.LIST, "packages.lua"):

                def fail_on(path: Path, text: str, _target: str = fail_name) -> None:
                    if path.name == _target:
                        raise OSError(f"write failed: {_target}")
                    real_write(path, text)

                with (
                    mock.patch.object(car_manager, "_write_text", side_effect=fail_on),
                    mock.patch.object(m, "generate_gui"),
                    mock.patch.object(m, "write_traffic"),
                    self.assertRaises(OSError),
                    m.batch(),
                ):
                    m._install_loaded(mk_m("forza.fh1.F_01", 1), b"f-v1", {}, uids=frozenset({b"66666666"}))

                self.assertFalse(m._dirty)
                self.assertFalse((m.cars_dir / "forza.fh1.F_01").exists())
                self.assertEqual((m.cars_dir / car_manager.STATE).read_bytes(), pre_state)
                self.assertEqual((m.cars_dir / car_manager.LIST).read_bytes(), pre_list)
                self.assertEqual((m.game / car_manager.LUA).read_bytes(), pre_lua)
                fresh2 = car_manager.Manager(game, log=lambda *_: None)
                self.assertNotIn("forza.fh1.F_01", fresh2.state["cars"])
                self.assertNotIn("forza.fh1.F_01", fresh2.state["ids"])
                self.assertNotIn("forza.fh1.F_01", fresh2.state.get("uids", {}))
                self.assertNotIn("forza.fh1.F_01", m._car_uids)
                self.assertEqual(fresh2.car_uids("forza.fh1.A_01"), frozenset({b"11111111"}))

    def test_install_car_packages_prefetch_error_rolls_back_atomically(self) -> None:
        import zipfile

        from tests.test_dsfcar import car_sp, dds, manifest, png

        from dsfforza.build import install_ops

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            (game / "plugins").mkdir(parents=True)
            (game / "plugins" / "dsfcars.asi").write_bytes(
                b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages\0"
            )
            pkgs_dir = root / "pkgs"
            pkgs_dir.mkdir()
            sp1 = car_sp(root / "car1.sp", car=1, host=205)
            m1 = manifest(key="forza.fh1.GOOD_01", version=1)
            m1["car"].update(model_id=1, host=205)
            p1 = dsfcar.write(
                pkgs_dir / "forza.fh1.GOOD_01.dsfcar",
                m1,
                sp1,
                {dsfcar.PICTURE: dds(), dsfcar.BADGE: png(32, 32), dsfcar.PLATE: png(64, 24)},
            )
            # Second package passes requires_of() (valid car.json) but has corrupt car.sp so prefetch fails.
            p2 = pkgs_dir / "forza.fh1.BAD_02.dsfcar"
            m2 = manifest(key="forza.fh1.BAD_02", version=1)
            with zipfile.ZipFile(p2, "w", zipfile.ZIP_STORED) as zf:
                zf.writestr(dsfcar.MANIFEST, json.dumps(m2))
                zf.writestr(dsfcar.CAR, b"not-a-valid-car-sp")

            with (
                mock.patch.object(car_manager.Manager, "require_gui_data"),
                mock.patch.object(car_manager.Manager, "generate_gui") as m_gui,
                mock.patch.object(car_manager.Manager, "write_traffic") as m_traf,
                self.assertRaises(ValueError),
            ):
                install_ops._install_car_packages(game, [p1, p2], log=lambda *_: None)

            self.assertEqual(m_gui.call_count, 0)
            self.assertEqual(m_traf.call_count, 0)
            self.assertFalse((game / car_manager.CARS_DIR / "forza.fh1.GOOD_01").exists())
            fresh = car_manager.Manager(game, log=lambda *_: None)
            self.assertEqual(fresh.state["cars"], {})
            self.assertEqual(fresh.state["ids"], {})

    def test_differential_malformed_and_compressed_maco_fallback(self) -> None:
        from tests.test_car_package import leaf, node, vsct_record
        from tests.test_dsfcar import vehc

        from dsfforza.convert import dash_shader
        from dsfforza.formats import chnk as chnk_mod

        with tempfile.TemporaryDirectory() as tmp:
            # Build a valid car.sp with a MACO containing a MAHE UID and a MARH referencing dash_shader.UID.
            uid_bytes = b"\xaa\xbb\xcc\xdd\x11\x22\x33\x44"
            marh_payload = b"\0" * 16 + dash_shader.UID + b"\0" * 16
            maco = node(
                "MACO",
                [
                    leaf("MAHE", uid_bytes + b"\0" * 8, align=4),
                    node("MARC", [leaf("MARH", marh_payload, align=4)], align=4),
                ],
                align=4,
            )
            v0 = vehc(1)
            v0.children.append(node("MDXN", [node("DRSP", [maco], align=4)], align=4))
            records = b"".join(vsct_record(205, b"host") for _ in range(3))
            sp_path = Path(tmp) / "dash.sp"
            with sp_path.open("wb") as f:
                write_chunk(f, None, [v0, vehc(None), vehc(None), leaf("VSCT", records, align=4)])
            base_sp = bytearray(sp_path.read_bytes())

            # Find the MACO header offset and its DRSP entry offset.
            root = chnk_mod.read_chunk(io.BytesIO(base_sp), 0)
            mdxn = chnk_mod.find(root.entries[0].children, "MDXN")
            drsp = chnk_mod.find(mdxn.children, "DRSP")
            maco_entry = chnk_mod.find(drsp.children, "MACO")

            # Variant A: normal; Variant B: MACO compressed flag set; Variant C: MACO declared size +1 past DRSP.
            sp_comp = bytearray(base_sp)
            _, _, _, maco_ver = chnk_mod.HEADER.unpack_from(sp_comp, maco_entry.offset)
            struct.pack_into("<I", sp_comp, maco_entry.offset + 12, maco_ver | 0x80000000)

            sp_over = bytearray(base_sp)
            drsp_entry_pos = drsp.offset + chnk_mod.HEADER.size
            tag, rel, ver, nlen, al, res, sz = chnk_mod.ENTRY.unpack_from(sp_over, drsp_entry_pos)
            self.assertEqual(tag, b"MACO")
            chnk_mod.ENTRY.pack_into(sp_over, drsp_entry_pos, tag, rel, ver, nlen, al, res, sz + 1)

            sp_short = bytearray(base_sp)
            chnk_mod.ENTRY.pack_into(sp_short, drsp_entry_pos, tag, rel, ver, nlen, al, res, 15)

            for name, raw in (
                ("normal", bytes(base_sp)),
                ("compressed_maco", bytes(sp_comp)),
                ("oversized_maco", bytes(sp_over)),
                ("short_maco_15", bytes(sp_short)),
            ):
                info = dsfcar.inspect_car_sp(raw)
                self.assertIn(dash_shader.UID, info.shader_uids, f"{name}: missing dash_shader.UID")
                self.assertIn("archive.dash_shaders_v1", dsfcar.shader_requirements(raw, summary=info), name)
                # Differential check against pure streaming _stream_defined_uids (bypassing _bytes_defined_uids).
                got_uids = car_manager.sp_uids(raw)
                with mock.patch.object(car_manager, "_bytes_defined_uids", return_value=None):
                    ref_uids = car_manager.sp_uids(raw)
                self.assertEqual(got_uids, ref_uids, f"{name}: UID mismatch vs reference reader")
                self.assertIn(uid_bytes, got_uids, f"{name}: missing MAHE UID")

    def test_make_bytes_fast_validates_spool_before_alloc_and_checks_first_nonr(self) -> None:
        from tests.test_car_package import leaf, node, vehc

        from dsfforza.build import car_package
        from dsfforza.formats import chnk as chnk_mod

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chunk, dsf = self._make_chunk_and_archive(root, car_id=7, host=205)
            # 1. align_log2=31 must raise ValueError from vehicle_spool.root_version BEFORE allocating gigabytes.
            bad_align = bytearray(chunk.read_bytes())
            tag, off, ver, nlen, _al, res, sz = chnk_mod.ENTRY.unpack_from(bad_align, chnk_mod.HEADER.size)
            chnk_mod.ENTRY.pack_into(bad_align, chnk_mod.HEADER.size, tag, off, ver, nlen, 31, res, sz)
            bad_path = root / "huge_align.chnk"
            bad_path.write_bytes(bytes(bad_align))
            with self.assertRaises(ValueError):
                car_package.make_bytes(bad_path, None, 205, dsf)

            # 1b. Empty second VEHC with align_log2=30 must also be rejected BEFORE layout allocation (fast & fallback).
            empty_align = bytearray(chunk.read_bytes())
            e1_pos = chnk_mod.HEADER.size + chnk_mod.ENTRY.size
            tag1, off1, ver1, _nlen1, _al1, res1, _sz1 = chnk_mod.ENTRY.unpack_from(empty_align, e1_pos)
            chnk_mod.ENTRY.pack_into(empty_align, e1_pos, tag1, off1, ver1, 0, 30, res1, 0)
            empty_path = root / "empty_align.chnk"
            empty_path.write_bytes(bytes(empty_align))
            with self.assertRaises(ValueError):
                car_package.make_bytes(empty_path, None, 205, dsf)
            with self.assertRaises(ValueError):
                car_package.make_bytes(empty_path, 7, 205, dsf)

            # 2. First NONR lacking VO3D followed by a second NONR with VO3D must fail (matching reference car_id).
            v0 = node(
                "VEHC",
                [
                    node("NONR", [leaf("MODL", b"\0" * 16)], align=4),
                    node("NONR", [leaf("VO3D", struct.pack("<I4sII", 9, b"VO3D", 1, 0))], align=4),
                ],
            )
            dup_nonr = root / "dup_nonr.chnk"
            with dup_nonr.open("wb") as f:
                write_chunk(f, None, [v0, vehc(None), vehc(None)])
            with self.assertRaises((StopIteration, ValueError)):
                car_package.make_bytes(dup_nonr, None, 205, dsf)

    def test_corrupt_pack_ui_and_plugin_identity_cache_invalidation(self) -> None:
        from tests.test_dlc import _assets

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Corrupt PackUI disk caches must never raise TypeError or drop entries; cache namespace isolated.
            assets = _assets(root / "assets")
            packs = forza_roster.unique_packages(forza_roster.dlc_packages(assets))
            cache1 = root / "c1"
            cache2 = root / "c2"
            fm4_dlc._PACK_UI_CACHE.clear()
            for bad_payload in (
                {"format": fm4_dlc._PACK_UI_CACHE_FORMAT, "key": [None], "files": {}, "keys": {}},
                {
                    "format": fm4_dlc._PACK_UI_CACHE_FORMAT,
                    "key": [list(x) for x in fm4_dlc._pack_ui_key(packs)],
                    "files": {"bad": [None, "a", "b"]},
                    "keys": {},
                },
                {
                    "format": fm4_dlc._PACK_UI_CACHE_FORMAT,
                    "key": [list(x) for x in fm4_dlc._pack_ui_key(packs)],
                    "files": {"foreign": [str((root / "unrelated.stfs").resolve()), "inner.zip", "a.xds"]},
                    "keys": {},
                },
            ):
                p = cache1 / "fm4" / "pack-ui.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(bad_payload), encoding="utf-8")
                fm4_dlc._PACK_UI_CACHE.clear()
                with mock.patch.dict(os.environ, {"DSFFORZA_CACHE_DIR": str(cache1)}):
                    ui = fm4_dlc.PackUI.cached(packs)
                    self.assertIsInstance(ui.files, dict)
                    self.assertNotIn("foreign", ui.files)
            with mock.patch.dict(os.environ, {"DSFFORZA_CACHE_DIR": str(cache2)}):
                fm4_dlc.PackUI.cached(packs)
                self.assertTrue((cache2 / "fm4" / "pack-ui.json").is_file())

            # 2. plugin_capabilities invalidates when a different file replaces the plugin with same size & mtime.
            p_old = root / "dsfcars.asi"
            p_new = root / "dsfcars_replacement.asi"
            b1 = b"DSFCARS-CAPABILITIES: archive.packages archive.ids\0"
            b2 = b"DSFCARS-CAPABILITIES: archive.packages lua.pack123\0"
            self.assertEqual(len(b1), len(b2))
            p_old.write_bytes(b1)
            st_old = p_old.stat()
            self.assertEqual(car_manager.plugin_capabilities(p_old), {"archive.packages", "archive.ids"})
            p_new.write_bytes(b2)
            os.utime(p_new, ns=(st_old.st_atime_ns, st_old.st_mtime_ns))
            p_new.replace(p_old)
            os.utime(p_old, ns=(st_old.st_atime_ns, st_old.st_mtime_ns))
            self.assertEqual(car_manager.plugin_capabilities(p_old), {"archive.packages", "lua.pack123"})

    def test_reuse_rejects_same_size_same_mtime_tamper_and_locked_index(self) -> None:
        from tests.test_dsfcar import dds

        from dsfforza.build import car_package

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build = root / "build"
            (build / "work").mkdir(parents=True)
            (build / "pack" / "pictures").mkdir(parents=True)
            _chunk, dsf = self._make_chunk_and_archive(build / "work", car_id=1, host=205)
            (build / "pack" / "pictures" / "dsfforza_test_car_10.dds").write_bytes(dds())
            dng = {
                "vanilla": str(dsf),
                "cars": [
                    {
                        "media": "TEST_Car_10",
                        "game": "FH1",
                        "name": "Test Car (2010)",
                        "year": 2010,
                        "spool_id": 1,
                        "host": 205,
                        "sound": {"sound_host": 205},
                        "handling": {"bars": {"Speed": 0.5, "Strength": 0.25, "Drift": 0.75}},
                    }
                ],
            }
            (build / "dngvehicles.json").write_text(json.dumps(dng), encoding="utf-8")

            class FakeImage:
                def __init__(self, w: int, h: int, px: bytearray) -> None:
                    self.w, self.h, self.px = w, h, px

            gui = mock.MagicMock()
            gui.Image = FakeImage
            gui.car_texts.return_value = {"TEST_Car_10": {"make": "TEST", "model": "CAR", "family": None, "year": 2010}}
            gui.dsf_make.return_value = "TEST"
            gui.logo_image.return_value = None
            gui.maker_badge.return_value = FakeImage(32, 32, bytearray(32 * 32 * 4))
            gui.badge_glyph.side_effect = lambda img: img
            gui.picture_plate_keys.return_value = []
            gui.nameplate.return_value = FakeImage(64, 24, bytearray(64 * 24 * 4))
            gui.emblem_texture.return_value = dds()
            gui.CARD_ATLAS_SIZE = (512, 256)
            gui.PICTURE_SIZE = (512, 256)
            gui.CELL = 99
            gui.BADGE_BOX = (98, 56)
            gui.TEXT_BADGE_H = 56

            out1 = root / "r1" / "packages"
            idx1 = root / "r1" / "pack" / dsfcar.PACKAGE_INDEX
            out2 = root / "r2" / "packages"
            with mock.patch.object(dsfcar, "_gui", return_value=gui):
                [p1] = dsfcar.pack(
                    build,
                    ["TEST_Car_10"],
                    out1,
                    version=1,
                    builder="release v0.5.0",
                    reuse_index_path=idx1,
                    log=lambda *_: None,
                )
                st = p1.stat()
                orig_bytes = p1.read_bytes()
                import zipfile

                with zipfile.ZipFile(io.BytesIO(orig_bytes), "r") as zf:
                    orig_members = {n: zf.read(n) for n in sorted(zf.namelist())}
                tampered = bytearray(orig_bytes)
                tampered[-1] ^= 0xFF
                p1.write_bytes(bytes(tampered))
                os.utime(p1, ns=(st.st_atime_ns, st.st_mtime_ns))
                with mock.patch.object(car_package, "make_bytes", wraps=car_package.make_bytes) as m_make:
                    [p2] = dsfcar.pack(
                        build,
                        ["TEST_Car_10"],
                        out2,
                        version=1,
                        builder="release v0.5.0",
                        reuse_dirs=[out1],
                        log=lambda *_: None,
                    )
                    self.assertEqual(m_make.call_count, 1)
                with zipfile.ZipFile(p2, "r") as zf:
                    rebuilt_members = {n: zf.read(n) for n in sorted(zf.namelist())}
                self.assertEqual(rebuilt_members, orig_members)

            timings: dict = {}
            args = mock.MagicMock()
            real_unlink = Path.unlink

            def locked_unlink(self_path: Path, *a, **kw) -> None:
                if self_path.name == dsfcar.PACKAGE_INDEX + ".new":
                    raise PermissionError("locked index")
                return real_unlink(self_path, *a, **kw)

            with mock.patch.object(Path, "unlink", locked_unlink):
                port_batch.write_packages(args, build, dng["cars"], timings, None, builder="release v0.5.0")
            self.assertIn("PermissionError", timings.get("packages_error", ""))


if __name__ == "__main__":
    unittest.main()
