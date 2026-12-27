"""End-to-end integration tests for --host-free pillars (Part of #903).

Covers all five decoupled systems wired into --host-free:
  1. Host-free root collision hull (#1137)
  2. Host-free licence plates (#1130)
  3. Host-free s12 crush & planar UV1 decal fields (#1138)
  4. Host-free SSIC VSCT derivation & occupant rig (#1136)
  5. Host-free vehicleStats metadata (#1131)
plus strict invariance of default (host_free=False) builds.
"""

from __future__ import annotations

import io
import struct
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from dsfforza import REPO
from dsfforza.build import car_manager, car_package, clone_vehicle, dsfcar, port_batch, port_car, vehiclestats_meta
from dsfforza.convert import lamp_shaders, plates
from dsfforza.convert.cockpit import occupant
from dsfforza.convert.damage import mesh_fields
from dsfforza.convert.damage.core import load_mesh
from dsfforza.convert.forza2dsf import ConvertOptions, car_dims, convert, load_car
from dsfforza.formats import upvh
from dsfforza.formats.chnk import Entry, leaf_bytes, read_chunk, write_chunk
from dsfforza.formats.vehicle_mesh import child
from dsfforza.formats.vehicles import SSLP_HEADER, SSLP_RECORD, VSCT_RECORD, parse_sslp

VANILLA = REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
FM4_DB = REPO / "out" / "db" / "fm4_gamedb.slt"
FH1_DB = REPO / "out" / "db" / "fh1_gamedb.slt"


def _make_minimal_vehc(spool_id: int, *, full: bool) -> Entry:
    if full:
        vsvh = Entry("VSVH", 0, 4, 0, 4, None, payload=struct.pack("<I", spool_id))
        vo3d = Entry("VO3D", 0, 16, 0, 4, None, payload=struct.pack("<I4sII", spool_id, b"VO3D", 1, 0))
        spid = Entry("SPID", 0, 4, 0, 4, None, payload=struct.pack("<I", spool_id))
        upvh = Entry("UPVH", 0, 0x18, 0, 4, None, payload=b"\x00" * 0x14 + struct.pack("<I", spool_id))
        nonr = Entry("NONR", 0, 0, 0, 4, None, children=[vsvh, vo3d, spid, upvh])
    else:
        nonr = Entry("NONR", 0, 0, 0, 4, None, children=[Entry("MODL", 0, 16, 0, 4, None, payload=b"\x00" * 16)])
    return Entry("VEHC", 0, 0, 0, 12, "Saloon 15", children=[nonr], name_raw=b"Saloon 15")


def _make_minimal_archive(source_id: int, source_vsct: bytes) -> tuple[io.BytesIO, list[Entry]]:
    vehcs = [_make_minimal_vehc(source_id, full=(k == 0)) for k in range(3)]
    sslp_head = SSLP_HEADER.pack(1, 3, 0, 0, 0, 0, 0) + b"\x00" * 4
    sslp_body = b"".join(SSLP_RECORD.pack(source_id + k * 1000, k, k) for k in range(3))
    vsct_payload = b"VSCT" + struct.pack("<HH", 1, 3) + source_vsct
    ssic = Entry(
        "SSIC",
        0,
        0,
        0,
        4,
        None,
        children=[
            Entry(
                "NONR",
                0,
                0,
                0,
                4,
                None,
                children=[
                    Entry("SSLP", 0, len(sslp_head + sslp_body), 0, 4, None, payload=sslp_head + sslp_body),
                    Entry("VSCT", 0, len(vsct_payload), 0, 4, None, payload=vsct_payload),
                ],
            )
        ],
    )
    buf = io.BytesIO()
    write_chunk(buf, buf, [*vehcs, ssic], version=3)
    buf.seek(0)
    root = read_chunk(buf, 0)
    return buf, root.entries


class TestHostFreeDefaultsAndMetadata(unittest.TestCase):
    def test_host_free_defaults_and_cli_combinations(self) -> None:
        self.assertFalse(ConvertOptions().host_free_hierarchy)
        self.assertEqual(port_car.HOST_FREE_TEMPLATE_ID, 266)
        self.assertEqual(port_car.HOST_FREE_SOUND_FALLBACK_ID, 236)

        pc_parser = port_car.build_parser()
        base = ["--dsf", "x.sp", "--out", "y.sp", "--car", "NIS_370Z_10"]
        p_default = pc_parser.parse_args(base)
        self.assertTrue(p_default.host_free)
        self.assertFalse(p_default.legacy_host)
        self.assertFalse(p_default.host_free_hierarchy)

        p_hf = pc_parser.parse_args([*base, "--host-free"])
        self.assertTrue(p_hf.host_free)
        self.assertFalse(p_hf.legacy_host)

        p_legacy = pc_parser.parse_args([*base, "--legacy-host"])
        self.assertFalse(p_legacy.host_free)
        self.assertTrue(p_legacy.legacy_host)

        p_explicit_host = pc_parser.parse_args([*base, "--host", "227"])
        self.assertEqual(p_explicit_host.host, 227)
        self.assertFalse(p_explicit_host.host_free)

        p_explicit_host_hf = pc_parser.parse_args([*base, "--host", "227", "--host-free"])
        self.assertEqual(p_explicit_host_hf.host, 227)
        self.assertTrue(p_explicit_host_hf.host_free)

        with self.assertRaises(SystemExit):
            pc_parser.parse_args([*base, "--host-free", "--legacy-host"])

        pb_parser = port_batch.build_parser()
        b_default = pb_parser.parse_args(["build", "--out", "out/tmp"])
        self.assertTrue(b_default.host_free)
        self.assertFalse(b_default.legacy_host)
        self.assertFalse(b_default.host_free_hierarchy)

        b_hf = pb_parser.parse_args(["build", "--out", "out/tmp", "--host-free"])
        self.assertTrue(b_hf.host_free)

        b_legacy = pb_parser.parse_args(["build", "--out", "out/tmp", "--legacy-host"])
        self.assertFalse(b_legacy.host_free)
        self.assertTrue(b_legacy.legacy_host)

        pl_default = pb_parser.parse_args(["plan"])
        self.assertTrue(pl_default.host_free)
        pl_legacy = pb_parser.parse_args(["plan", "--legacy-host"])
        self.assertFalse(pl_legacy.host_free)

        with self.assertRaises(SystemExit):
            pb_parser.parse_args(["build", "--out", "out/tmp", "--host-free", "--legacy-host"])

        # port_batch port_options resolution: default and --host-free share keys, never colliding with --legacy-host
        # or explicit donor --host <id>.
        default_opts = port_batch._resolve_batch_port_options(b_default, ["--vehicle-buffer", "--damage"])
        hf_opts = port_batch._resolve_batch_port_options(b_hf, ["--vehicle-buffer", "--damage"])
        legacy_opts = port_batch._resolve_batch_port_options(b_legacy, ["--vehicle-buffer", "--damage"])
        donor_opts = port_batch._resolve_batch_port_options(
            b_default, ["--vehicle-buffer", "--damage", "--host", "227"]
        )
        donor_hf_opts = port_batch._resolve_batch_port_options(b_hf, ["--vehicle-buffer", "--damage", "--host", "227"])
        self.assertEqual(default_opts, ["--vehicle-buffer", "--damage", "--host-free"])
        self.assertEqual(hf_opts, default_opts)
        self.assertEqual(legacy_opts, ["--vehicle-buffer", "--damage", "--legacy-host"])
        self.assertEqual(donor_opts, ["--vehicle-buffer", "--damage", "--host", "227"])
        self.assertEqual(donor_hf_opts, ["--vehicle-buffer", "--damage", "--host", "227", "--host-free"])
        self.assertFalse(port_batch.port_car_args([*base, *donor_opts]).host_free)
        self.assertTrue(port_batch.port_car_args([*base, *donor_hf_opts]).host_free)
        with self.assertRaises(SystemExit):
            port_batch._resolve_batch_port_options(b_legacy, ["--vehicle-buffer", "--host-free"])

    def test_host_free_sound_fallback_and_six_wheeler_guard(self) -> None:
        from dsfforza.build import host_select as hs

        base = ["--dsf", "x.sp", "--out", "y.sp", "--car", "NIS_370Z_10"]
        pc_default = port_car.build_parser().parse_args(base)
        pc_sound = port_car.build_parser().parse_args([*base, "--sound-host", "205"])
        pc_sound_236 = port_car.build_parser().parse_args([*base, "--sound-host", "236"])
        pc_forced_hf_sound = port_car.build_parser().parse_args(
            [*base, "--host", "227", "--host-free", "--sound-host", "205"]
        )
        pc_legacy = port_car.build_parser().parse_args([*base, "--legacy-host"])
        fake_hosts = [
            {"id": 266, "model": "ASYM_Desanne_2007_Civ"},
            {"id": 227, "model": "Nissan_370Z_2009_Civ"},
            {"id": 236, "model": "Pontiac_Trans_Am_1980"},
        ]
        ranked_227 = [SimpleNamespace(id=227, host=fake_hosts[1], score=95.0, reasons=["same model"], excluded=None)]

        # Default host-free pins template 266 and fallback VSRT 236.
        with (
            mock.patch.object(hs, "survey", return_value=fake_hosts),
            mock.patch.object(hs, "forza_info", return_value=SimpleNamespace(media="NIS_370Z_10")),
            mock.patch.object(hs, "same_vehicle", return_value=None),
            mock.patch.object(hs, "rank", side_effect=AssertionError("rank must be skipped in host-free mode")),
        ):
            host, sound, choice, _ = port_car._pick_hosts(
                pc_default, "NIS_370Z_10", "FH1", Path(), Path("fake.slt"), [], lambda *_: None
            )
            self.assertEqual((host, sound), (266, 236))
            self.assertTrue(choice.get("host_free"))
            self.assertEqual(choice["sound_fallback"], 236)

            # Explicit --sound-host overrides fallback 236 and omits sound_fallback metadata.
            host_s, sound_s, choice_s, _ = port_car._pick_hosts(
                pc_sound, "NIS_370Z_10", "FH1", Path(), Path("fake.slt"), [], lambda *_: None
            )
            self.assertEqual((host_s, sound_s), (266, 205))
            self.assertTrue(choice_s.get("host_free"))
            self.assertNotIn("sound_fallback", choice_s)

            # Explicit --sound-host 236 does not masquerade as sound_fallback.
            host_s236, sound_s236, choice_s236, _ = port_car._pick_hosts(
                pc_sound_236, "NIS_370Z_10", "FH1", Path(), Path("fake.slt"), [], lambda *_: None
            )
            self.assertEqual((host_s236, sound_s236), (266, 236))
            self.assertTrue(choice_s236.get("host_free"))
            self.assertNotIn("sound_fallback", choice_s236)

            # Explicit --host 227 --host-free --sound-host 205 records host_free=True without sound_fallback.
            host_f, sound_f, choice_f, _ = port_car._pick_hosts(
                pc_forced_hf_sound, "NIS_370Z_10", "FH1", Path(), Path("fake.slt"), [], lambda *_: None
            )
            self.assertEqual((host_f, sound_f), (227, 205))
            self.assertEqual(choice_f["mode"], "forced")
            self.assertTrue(choice_f.get("host_free"))
            self.assertNotIn("sound_fallback", choice_f)

        # --legacy-host runs host_select.rank and leaves sound None.
        with (
            mock.patch.object(hs, "survey", return_value=fake_hosts),
            mock.patch.object(hs, "forza_info", return_value=SimpleNamespace(media="NIS_370Z_10")),
            mock.patch.object(hs, "same_vehicle", return_value=None),
            mock.patch.object(hs, "describe", return_value="desc"),
            mock.patch.object(hs, "rank", return_value=ranked_227),
        ):
            host_l, sound_l, choice_l, _ = port_car._pick_hosts(
                pc_legacy, "NIS_370Z_10", "FH1", Path(), Path("fake.slt"), [], lambda *_: None
            )
            self.assertEqual((host_l, sound_l), (227, None))
            self.assertEqual(choice_l["mode"], "auto")

        # 6-wheeler (dims.middle_axle is not None) automatically falls back to legacy host_select.
        logs: list[str] = []
        dims_6x6 = SimpleNamespace(middle_axle=-0.65)
        with (
            mock.patch.object(hs, "survey", return_value=fake_hosts),
            mock.patch.object(hs, "forza_info", return_value=SimpleNamespace(media="MER_G63_6x6_14")),
            mock.patch.object(hs, "same_vehicle", return_value=None),
            mock.patch.object(hs, "describe", return_value="6x6 truck"),
            mock.patch.object(hs, "rank", return_value=ranked_227) as mock_rank,
        ):
            host_6, sound_6, choice_6, _ = port_car._pick_hosts(
                pc_default, "MER_G63_6x6_14", "FH4", Path(), Path("fake.slt"), [], logs.append, dims=dims_6x6
            )
        mock_rank.assert_called_once()
        self.assertEqual((host_6, sound_6), (227, None))
        self.assertIn("6-wheel", choice_6.get("host_free_fallback", ""))
        self.assertTrue(any("6-wheel" in line and "middle_axle" in line for line in logs))

        # build_car also forces host_free=False / host_free_hierarchy=False when dims.middle_axle is set.
        seen_opts: list[ConvertOptions] = []
        fake_car = SimpleNamespace(name="MER_G63_6x6_14", body=[SimpleNamespace(subsections=[SimpleNamespace(lod=1)])])
        fake_clones = [SimpleNamespace(children=[]), SimpleNamespace(children=[]), SimpleNamespace(children=[])]

        def fake_convert(_s, _f, _e, _c, _d, opts, **_kw):
            seen_opts.append(opts)
            return {"placement": {}}

        build_logs: list[str] = []
        with (
            mock.patch.object(port_car, "_shared_build_materials", return_value=({}, {})),
            mock.patch.object(
                port_car, "derive_host_free_vsct", side_effect=AssertionError("must not derive host-free VSCT for 6x6")
            ),
            mock.patch.object(port_car.cockpit, "vsct_rig", return_value=1),
            mock.patch.object(port_car.clone_vehicle, "make_clones", return_value=fake_clones),
            mock.patch.object(
                port_car.clone_vehicle, "copy_sound", side_effect=AssertionError("must not copy fallback 236 for 6x6")
            ),
            mock.patch.object(port_car.clone_vehicle, "renew_uids", return_value=[]),
            mock.patch.object(port_car.forza2dsf, "convert", side_effect=fake_convert),
            mock.patch.object(port_car, "_apply_post_convert", return_value={"ok": False}) as mock_post,
            mock.patch.object(port_car, "check_entry", return_value=({"VEHC": 1}, [])),
        ):
            _, rep = port_car.build_car(
                io.BytesIO(),
                [],
                227,
                304,
                fake_car,
                dims_6x6,
                pc_default,
                {0: 0x6D000, 1: 0x1000, 2: 0x1000},
                {0: 1 << 24, 1: 1 << 24, 2: 1 << 24},
                build_logs.append,
            )
        self.assertEqual(len(seen_opts), 1)
        self.assertFalse(seen_opts[0].host_free_hierarchy)
        self.assertIs(mock_post.call_args.kwargs["host_free"], False)
        self.assertNotIn("vsct", rep)
        self.assertNotIn("vehicle_stats", rep)
        self.assertTrue(any("6-wheel" in line for line in build_logs))

    def test_dsfcar_manifest_year_fallback_to_vehicle_stats(self) -> None:
        self.assertEqual(dsfcar._manifest_year({"year": 2009, "vehicle_stats": {"year": "2010"}}, {"year": 2008}), 2009)
        self.assertEqual(dsfcar._manifest_year({"year": None, "vehicle_stats": {"year": "2010"}}, {"year": 2008}), 2008)
        self.assertEqual(dsfcar._manifest_year({"year": None, "vehicle_stats": {"year": "2010"}}, {"year": None}), 2010)
        self.assertEqual(dsfcar._manifest_year({"vehicle_stats": {"year": 2011}}, {}), 2011)
        self.assertIsNone(dsfcar._manifest_year({"year": None, "vehicle_stats": {"year": ""}}, {}))
        self.assertIsNone(dsfcar._manifest_year({"year": None, "vehicle_stats": {"year": "²"}}, {}))
        self.assertIsNone(dsfcar._manifest_year({}, {}))

    def test_fh4_host_free_default_and_cli_combinations(self) -> None:
        from dsfforza.build import fh4

        # 1. _port_car_args honors spec.host_free and explicit host_free override (e.g. 6-wheel guard).
        spec_hf = fh4.Spec(
            "MAZ_RX7_97", 424, "Mazda", "RX-7", 1997, 266, [225, 50, 16], "a", "db", None, None, host_free=True
        )
        args_hf = fh4._port_car_args(Path("v.sp"), Path("o.sp"), spec_hf, physics=object())
        self.assertEqual(args_hf.host, 266)
        self.assertTrue(args_hf.host_free)
        self.assertEqual(args_hf.handling, "fh4")
        self.assertFalse(args_hf.no_handling)

        args_hf_nophys = fh4._port_car_args(Path("v.sp"), Path("o.sp"), spec_hf, physics=None)
        self.assertEqual(args_hf_nophys.host, 266)
        self.assertTrue(args_hf_nophys.host_free)
        self.assertTrue(args_hf_nophys.no_handling)
        self.assertTrue(args_hf_nophys.no_forza_sound)

        spec_legacy = fh4.Spec(
            "MAZ_RX7_97", 424, "Mazda", "RX-7", 1997, 227, [225, 50, 16], "a", "db", None, None, host_free=False
        )
        args_legacy = fh4._port_car_args(Path("v.sp"), Path("o.sp"), spec_legacy, physics=object())
        self.assertEqual(args_legacy.host, 227)
        self.assertFalse(args_legacy.host_free)
        self.assertEqual(args_legacy.handling, "fh4")

        # Explicit host_free=False overrides even a host_free=True spec (6-wheeler runtime guard).
        args_override = fh4._port_car_args(Path("v.sp"), Path("o.sp"), spec_hf, physics=object(), host_free=False)
        self.assertFalse(args_override.host_free)

        # Backward compatibility: SimpleNamespace / legacy Spec without host_free defaults to donor mode.
        args_compat = fh4._port_car_args(
            Path("v.sp"), Path("o.sp"), SimpleNamespace(media="MAZ_RX7_97", host=227), physics=object()
        )
        self.assertFalse(args_compat.host_free)

        # 2. CLI parser parity for build, stock, and fleet.
        p = fh4.parser()
        for subcmd in (
            ["build", "cars", "--car", "MAZ_RX7_97", "--db", "db.slt", "--out", "o"],
            ["stock", "cars", "--car", "MAZ_RX7_97", "--db", "db.slt", "--out", "o"],
            ["fleet", "cars", "--car", "MAZ_RX7_97", "--db", "db.slt", "--out", "o"],
        ):
            self.assertIsNone(fh4._cli_host_free(p.parse_args(subcmd)))
            self.assertTrue(fh4._cli_host_free(p.parse_args([*subcmd, "--host-free"])))
            self.assertFalse(fh4._cli_host_free(p.parse_args([*subcmd, "--legacy-host"])))
            with self.assertRaises(SystemExit):
                p.parse_args([*subcmd, "--host-free", "--legacy-host"])

        # 3. fleet_specs backward compatibility with manifests lacking host_free + validation of host_free type.
        legacy_row = {
            "media": "MAZ_RX7_97",
            "ordinal": 424,
            "make": "Mazda",
            "model": "RX-7",
            "year": 1997,
            "host": 278,
            "tyre": [225, 50, 16],
            "tyre_model": "a",
            "provenance": "db",
            "speed_kmh": None,
            "tach_rpm": None,
            "rear_tyre": [225, 50, 16],
        }
        (parsed_legacy,) = fh4.fleet_specs([legacy_row])
        self.assertFalse(parsed_legacy.host_free)
        (parsed_hf,) = fh4.fleet_specs([legacy_row | {"host": 266, "host_free": True}])
        self.assertTrue(parsed_hf.host_free)
        with self.assertRaisesRegex(ValueError, "host_free"):
            fh4.fleet_specs([legacy_row | {"host_free": "yes"}])

        # 4. fleet --manifest rejects --host-free / --legacy-host flags.
        with self.assertRaisesRegex(ValueError, "--manifest"):
            fh4._fleet_command(
                p.parse_args(["fleet", "cars", "--manifest", "specs.json", "--out", "o", "--legacy-host"])
            )
        with self.assertRaisesRegex(ValueError, "--manifest"):
            fh4._fleet_command(p.parse_args(["fleet", "cars", "--manifest", "specs.json", "--out", "o", "--host-free"]))

    def test_fh4_car_buckets_body_and_vehiclestats(self) -> None:
        import sqlite3

        from dsfforza.build import host_select as hs

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "fh4_buckets.slt"
            con = sqlite3.connect(db)
            con.executescript(
                """
                CREATE TABLE Data_Car (
                    Id INTEGER, MediaName TEXT, Year INTEGER, ClassID INTEGER, CarTypeID INTEGER,
                    FamilyBodyID INTEGER, EnginePlacementID INTEGER, RegionID INTEGER,
                    CurbWeight REAL, BaseCost REAL, SimPeakPower REAL, SimPeakTorque REAL,
                    "TopSpeed-mph" REAL, DriveTypeID INTEGER, EngineConfigID INTEGER,
                    CylinderID INTEGER, AspirationTypeId INTEGER
                );
                CREATE TABLE Data_Car_Buckets (CarId INTEGER, CarBucket INTEGER, BucketHero INTEGER);
                CREATE TABLE List_DriveType (ID INTEGER, DriveType TEXT);
                CREATE TABLE List_EngineConfig (ConfigID INTEGER, EngineConfig TEXT);
                CREATE TABLE List_Cylinders (CylinderID INTEGER, Number INTEGER, Rotors INTEGER);
                CREATE TABLE List_Aspiration (AspirationID INTEGER, Aspiration TEXT);
                INSERT INTO List_DriveType VALUES (1, 'FWD'), (2, 'RWD'), (3, 'AWD');
                INSERT INTO List_EngineConfig VALUES (1, 'V'), (3, 'I'), (5, 'F'), (6, 'E');
                INSERT INTO List_Cylinders VALUES (1, 4, 0), (3, 6, 0), (4, 8, 0), (6, 12, 0), (10, 0, 0);
                INSERT INTO List_Aspiration VALUES (1, 'Natural'), (8, 'None');
                -- FH4 FamilyBodyID=44 (Ultimate GT) would misclassify as SPECIALITY/race without Data_Car_Buckets.
                INSERT INTO Data_Car VALUES (1, 'LAM_LP6704SV_10', 2010, 5, 1, 44, 2, 2, 16.6, 500000, 4930, 6.6, 212, 3, 1, 6, 1);
                INSERT INTO Data_Car_Buckets VALUES (1, 11, 0);
                -- FH4 FamilyBodyID=1 (None) EV SUV in bucket 39 (Sports Utility Heroes).
                INSERT INTO Data_Car VALUES (2, 'JAG_IPACE_18', 2018, 3, 1, 1, 1, 2, 22.1, 250000, 2940, 6.96, 124, 3, 6, 10, 8);
                INSERT INTO Data_Car_Buckets VALUES (2, 39, 0);
                -- Classic muscle in bucket 28 with FH4 FamilyBodyID=15.
                INSERT INTO Data_Car VALUES (3, 'CHE_CamaroSS_69', 1969, 1, 1, 15, 1, 3, 16.2, 110000, 2800, 5.7, 130, 2, 1, 4, 1);
                INSERT INTO Data_Car_Buckets VALUES (3, 28, 0);
                -- CarBucket=0 E3 Senna must not fall back to sedan.
                INSERT INTO Data_Car VALUES (4, 'MCL_WellingtonAE3_18', 2018, 5, 1, 1, 2, 2, 13.0, 1800000, 5883, 8.0, 208, 2, 1, 4, 1);
                INSERT INTO Data_Car_Buckets VALUES (4, 0, 0);
                """
            )
            con.commit()
            con.close()

            lam_info = hs.forza_info("LAM_LP6704SV_10", {"FH4": db}, "FH4")
            self.assertEqual(lam_info.body, "supercar")
            lam_meta = vehiclestats_meta.derive("LAM_LP6704SV_10", [db], game="FH4")
            self.assertEqual(lam_meta.online_group, vehiclestats_meta.ONLINE_GROUPS["EXOTIC"])
            self.assertEqual(lam_meta.cylinders, "V12")

            ipace_info = hs.forza_info("JAG_IPACE_18", {"FH4": db}, "FH4")
            self.assertEqual(ipace_info.body, "suv")
            ipace_meta = vehiclestats_meta.derive("JAG_IPACE_18", [db], game="FH4")
            self.assertEqual(ipace_meta.online_group, vehiclestats_meta.ONLINE_GROUPS["LARGE"])
            self.assertEqual(ipace_meta.cylinders, "Electric")

            cam_info = hs.forza_info("CHE_CamaroSS_69", {"FH4": db}, "FH4")
            self.assertEqual(cam_info.body, "muscle")
            cam_meta = vehiclestats_meta.derive("CHE_CamaroSS_69", [db], game="FH4")
            self.assertEqual(cam_meta.online_group, vehiclestats_meta.ONLINE_GROUPS["MUSCLE"])

            e3_info = hs.forza_info("MCL_WellingtonAE3_18", {"FH4": db}, "FH4")
            self.assertEqual(e3_info.body, "coupe")

    def test_lua_snippet_and_manager_default_unchanged_without_vehicle_stats(self) -> None:
        entry = {
            "spool_id": 304,
            "host": 266,
            "media": "NIS_370Z_10",
            "name": "2010 Nissan 370Z",
            "year": 2010,
            "make": "Nissan",
            "model": "370Z",
            "game": "FH1",
            "handling": {"bars": {"speed": 0.6, "strength": 0.4, "drift": 0.7}},
        }
        lua = port_car.lua_snippet({"archive": "dngvehicles.sp", "cars": [entry]})
        car_line = next(line for line in lua.splitlines() if "[304] =" in line)
        for key in (
            "cylinders",
            "drivetrain",
            "powerImperial",
            "powerMetric",
            "torqueImperial",
            "torqueMetric",
            "weightImperial",
            "weightMetric",
            "onlineGroup",
            "tier",
            "price",
        ):
            self.assertNotIn(f"{key} =", car_line)

        gfields = dsfcar._garage_manifest_fields(entry)
        self.assertEqual(gfields, {"speed": 0.6, "strength": 0.4, "drift": 0.7})

    def test_vehicle_stats_metadata_flows_through_lua_manifest_and_manager(self) -> None:
        vs_fields = {
            "year": "2010",
            "cylinders": "V6",
            "drivetrain": "RWD",
            "powerImperial": "332",
            "powerMetric": "248",
            "torqueImperial": "270",
            "torqueMetric": "366",
            "weightImperial": "3232",
            "weightMetric": "1466",
            "onlineGroup": "231207",
            "tier": 2,
            "price": 30000,
        }
        entry = {
            "spool_id": 304,
            "host": 266,
            "media": "NIS_370Z_10",
            "name": "2010 Nissan 370Z",
            "year": 2010,
            "make": "Nissan",
            "model": "370Z",
            "game": "FH1",
            "handling": {"bars": {"speed": 0.6, "strength": 0.4, "drift": 0.7}},
            "vehicle_stats": vs_fields,
        }
        lua = port_car.lua_snippet({"archive": "dngvehicles.sp", "cars": [entry]})
        car_line = next(line for line in lua.splitlines() if "[304] =" in line)
        for key in vs_fields:
            self.assertIn(f"{key} =", car_line)
        self.assertIn('cylinders = "V6"', car_line)
        self.assertIn('drivetrain = "RWD"', car_line)
        self.assertIn('onlineGroup = "231207"', car_line)
        self.assertIn("tier = 2", car_line)
        self.assertIn("price = 30000", car_line)

        gfields = dsfcar._garage_manifest_fields(entry)
        expected_garage = {
            "speed": 0.6,
            "strength": 0.4,
            "drift": 0.7,
            **{k: v for k, v in vs_fields.items() if k != "year"},
        }
        self.assertEqual(gfields, expected_garage)
        self.assertEqual(dsfcar._garage_images_problems({"garage": gfields}), [])
        bad_tier = dict(gfields, tier="2")
        self.assertTrue(dsfcar._garage_images_problems({"garage": bad_tier}))
        bad_drive = dict(gfields, drivetrain=42)
        self.assertTrue(dsfcar._garage_images_problems({"garage": bad_drive}))

        with tempfile.TemporaryDirectory() as td:
            install_dir = Path(td) / "install"
            install_dir.mkdir()
            mgr = car_manager.Manager(install_dir)
            manifest = {
                "car": {"host": 266},
                "names": {"display": "2010 Nissan 370Z", "make": "Nissan", "model": "370Z", "year": 2010},
                "source": {"media": "NIS_370Z_10", "game": "FH1"},
                "garage": gfields,
            }
            with mock.patch.object(mgr, "manifest", return_value=manifest):
                pkg_lua = mgr.lua([(304, "forza.fh1.NIS_370Z_10")])
            for key in (k for k in vs_fields if k != "year"):
                self.assertIn(f"{key} =", pkg_lua)
            self.assertIn('powerImperial = "332"', pkg_lua)
            self.assertIn("price = 30000", pkg_lua)


class TestHostFreeVsctBulkAndPackage(unittest.TestCase):
    def test_vsct_spec_roundtrip_and_bulk_register(self) -> None:
        donor_vsct = clone_vehicle.build_vsct_records(
            266,
            clone_vehicle.VsctSpec(
                name="ASYM_Desanne_200",
                category=1,
                occupant_rig=occupant.RIG_SALOON,
            ),
        )
        stream, entries = _make_minimal_archive(266, donor_vsct)

        hf_spec = clone_vehicle.derive_vsct_spec(
            "LAM_DiabloSV_97",
            body="supercar",
            year=1997,
            sport_roof_clearance=-0.015,
        )
        self.assertEqual(hf_spec.occupant_rig, occupant.RIG_SPORT_LOW)
        self.assertEqual(port_car.vsct_spec_from_dict(asdict(hf_spec)), hf_spec)
        self.assertIsNone(port_car.vsct_spec_from_dict(None))

        ev_spec = clone_vehicle.derive_vsct_spec(
            "NIS_Leaf_11",
            body="hatch",
            year=2011,
            num_gears=1,
        )
        self.assertEqual(ev_spec.is_automatic, 1)

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            w_hf = td_path / "hf.chnk"
            with w_hf.open("wb") as f:
                write_chunk(f, io.BytesIO(), [_make_minimal_vehc(304, full=(k == 0)) for k in range(3)], version=3)

            ssic = entries[-1]
            records = parse_sslp(leaf_bytes(stream, child(child(ssic, "NONR"), "SSLP")))
            all_clones = [
                *(_make_minimal_vehc(304, full=(k == 0)) for k in range(3)),
                *(_make_minimal_vehc(305, full=(k == 0)) for k in range(3)),
                *(_make_minimal_vehc(306, full=(k == 0)) for k in range(3)),
            ]
            port_batch._register_clones_bulk(
                stream,
                entries,
                ssic,
                records,
                all_clones,
                [
                    (266, 304, 3, hf_spec),
                    (266, 305, 3, None),
                    (266, 306, 3, ev_spec),
                ],
            )
            vsct_bytes = leaf_bytes(stream, child(child(ssic, "NONR"), "VSCT"))
            _, count = struct.unpack_from("<HH", vsct_bytes, 4)
            recs = {}
            for i in range(count):
                rec = VSCT_RECORD.unpack_from(vsct_bytes, 8 + i * VSCT_RECORD.size)
                # VSCT_RECORD fields: id, vtype, rig, reserved, name[16], b0, b1, up, dn, auto, cat.
                recs[rec[0]] = rec
            self.assertEqual(recs[304][4].rstrip(b"\x00").decode("ascii"), "LAM_DiabloSV_97")
            self.assertEqual(recs[304][2], occupant.RIG_SPORT_LOW)
            self.assertEqual(recs[304][10], hf_spec.category)
            # Default entry (vsct=None) still copies donor 266 verbatim.
            self.assertEqual(recs[305][4].rstrip(b"\x00").decode("ascii"), "ASYM_Desanne_200")
            self.assertEqual(recs[305][2], occupant.RIG_SALOON)
            self.assertEqual(recs[305][10], 1)
            # EV entry has is_automatic=1.
            self.assertEqual(recs[306][4].rstrip(b"\x00").decode("ascii"), "NIS_Leaf_11")
            self.assertEqual(recs[306][9], 1)

            # Package with vsct_override passes dsfcar._vsct_problems with model_id=304 and host=266.
            old_id, pkg_sp = car_package.make_bytes(w_hf, None, vsct_override=hf_spec)
            self.assertEqual(old_id, 304)
            pkg_buf = io.BytesIO(pkg_sp)
            pkg_root = read_chunk(pkg_buf, 0)
            self.assertEqual(
                dsfcar._vsct_problems(pkg_sp, pkg_root.entries[3], 266, model_id=304),
                [],
            )
            # Mismatched ID must still be rejected.
            self.assertTrue(dsfcar._vsct_problems(pkg_sp, pkg_root.entries[3], 266, model_id=305))


class TestHostFreeRealAssets(unittest.TestCase):
    def test_derive_host_free_vsct_and_vehiclestats_on_archetypes(self) -> None:
        if not FM4_DB.exists() or not FH1_DB.exists():
            self.skipTest("prepared Forza gamedb files not present")
        cache_fm4 = REPO / "out" / "cache" / "fm4"
        cache_fh1 = REPO / "out" / "cache" / "fh1"
        if not (cache_fm4 / "NIS_Leaf_11").is_dir() or not (cache_fh1 / "LAM_DiabloSV_97").is_dir():
            self.skipTest("cached archetype cars not present")

        # NIS_Leaf_11: 1 forward gear -> is_automatic=1, Electric drivetrain/cylinders.
        leaf_car = load_car(cache_fm4 / "NIS_Leaf_11", "NIS_Leaf_11")
        leaf_vsct = port_car.derive_host_free_vsct(
            leaf_car,
            SimpleNamespace(body="hatch", year=2011),
            FM4_DB,
            game="fm4",
        )
        self.assertEqual(leaf_vsct.is_automatic, 1)
        self.assertEqual(leaf_vsct.occupant_rig, occupant.RIG_SALOON)
        leaf_meta = vehiclestats_meta.derive("NIS_Leaf_11", game="fm4")
        self.assertEqual(leaf_meta.cylinders, "Electric")
        self.assertEqual(leaf_meta.year, "2011")

        # LAM_DiabloSV_97: low supercar -> DriverSport_t (4).
        diablo_car = load_car(cache_fh1 / "LAM_DiabloSV_97", "LAM_DiabloSV_97")
        diablo_vsct = port_car.derive_host_free_vsct(
            diablo_car,
            SimpleNamespace(body="supercar", year=1997),
            FH1_DB,
            game="fh1",
        )
        self.assertEqual(diablo_vsct.occupant_rig, occupant.RIG_SPORT_LOW)

        # FOR_F350SuperDuty_08: pickup -> category 0x0B, 16-char sanitized name.
        if (cache_fm4 / "FOR_F350SuperDuty_08").is_dir():
            f350_car = load_car(cache_fm4 / "FOR_F350SuperDuty_08", "FOR_F350SuperDuty_08")
            f350_vsct = port_car.derive_host_free_vsct(
                f350_car,
                SimpleNamespace(body="pickup", year=2008),
                FM4_DB,
                game="fm4",
            )
            self.assertEqual(f350_vsct.category, 0x0B)
            self.assertEqual(len(f350_vsct.name), 16)
            self.assertEqual(f350_vsct.occupant_rig, occupant.RIG_SALOON)

    def test_damage_without_textures_keeps_projection(self) -> None:
        car_dir = REPO / "out" / "cache" / "fh1" / "NIS_370Z_10"
        if not VANILLA.exists() or not car_dir.is_dir():
            self.skipTest("vanilla archive or cached NIS_370Z_10 not present")

        car = load_car(car_dir, car_dir.name)
        with VANILLA.open("rb") as stream:
            root = read_chunk(stream, 0)
            full, interior, exterior = clone_vehicle.make_clones(stream, root.entries, 266, 304, car.name)
            opts = ConvertOptions(damage=True, textures=None, host_free_hierarchy=True)
            report = convert(
                stream,
                full,
                exterior,
                car,
                car_dims(car, fit_arches=False),
                opts,
                log=lambda *_: None,
                interior=interior,
            )
        self.assertTrue(report["exposed"])
        self.assertNotIn("decals", report)

    def test_host_free_convert_zero_donor_plates_s12_uv1_and_zero_shatter_leak(self) -> None:
        car_dir = REPO / "out" / "cache" / "fh1" / "NIS_370Z_10"
        if not VANILLA.exists() or not car_dir.is_dir():
            self.skipTest("vanilla archive or cached NIS_370Z_10 not present")

        car = load_car(car_dir, "NIS_370Z_10")
        dims = car_dims(car, fit_arches=False)
        with VANILLA.open("rb") as stream:
            root = read_chunk(stream, 0)
            blur_materials, glass_materials = port_car._shared_build_materials(stream, root.entries)
            opts = ConvertOptions(
                plates=True,
                damage=True,
                damage_opts=None,
                textures="replace",
                keep_host_materials=True,
                cockpit=True,
                blur_materials=blur_materials,
                glass_materials=glass_materials,
                host_free_hierarchy=True,
            )
            full, interior, exterior = clone_vehicle.make_clones(stream, root.entries, 266, 304, "NIS_370Z_10")
            with (
                mock.patch.object(plates, "host_plates", side_effect=AssertionError("donor host_plates called")),
                mock.patch(
                    "dsfforza.convert.damage.plan.host_setup",
                    side_effect=AssertionError("donor host_setup called"),
                ),
            ):
                report = convert(
                    stream,
                    full,
                    exterior,
                    car,
                    dims,
                    opts,
                    log=lambda *_a: None,
                    interior=interior,
                )

            # 1. Post-convert UPVH lint passes cleanly across full/interior/exterior.
            ssic = next(e for e in root.entries if e.tag == "SSIC")
            lamp_shaders.inject_ssic_gpchs(stream, ssic)
            lint_ctx = upvh.LintContext(stream, root.entries)
            failures: list[str] = []
            upvh._lint_vehicle_body(
                lint_ctx,
                {0: full, 1: interior, 2: exterior},
                304,
                None,
                SimpleNamespace(source=None, vanilla=None, verbose=False, allow_shared=True, no_sound=True),
                lambda ok, msg: failures.append(msg) if not ok else None,
                None,
            )
            self.assertEqual(failures, [])

            # 2. Host-free mesh fields active.
            self.assertTrue(report["damage"]["host_free_mesh"])

            # 3. Plates planned from standard_plates() (zero donor plate reads).
            p_rep = report["plates"]["plates"]
            self.assertTrue(p_rep)
            for info in p_rep.values():
                self.assertEqual(info["host"]["spec"], "standard")

            # 4. Inspect every visible stride-32 submodel in full & exterior MODL:
            #    - Plate submodels present with PLATE_CLEAN_UV1 and PLATE_UV
            #    - Zero non-lit body vertices leak into the lamp shatter tile
            #    - Lit lamp submodels map into LAMP_SHATTER_UV
            plate_subs_found, lit_verts, non_lit_leaks = self._audit_visible_uv1(
                stream, (("full", full), ("exterior", exterior))
            )
            self.assertGreater(plate_subs_found, 0, "expected synthesized host-free plate submodels")
            self.assertGreater(lit_verts, 0, "expected lit lamp vertices")
            self.assertEqual(non_lit_leaks, 0, "non-lit vertices leaked into lamp shatter tile")

    def _audit_visible_uv1(self, stream, entries_by_label) -> tuple[int, int, int]:
        tile_u0, tile_u1 = mesh_fields._LAMP_SHATTER_TILE_U
        tile_v0, tile_v1 = mesh_fields._LAMP_SHATTER_TILE_V
        lu0, lu1 = mesh_fields.LAMP_SHATTER_UV_U
        lv0, lv1 = mesh_fields.LAMP_SHATTER_UV_V
        pu0, pv0, pu1, pv1 = plates.PLATE_UV
        plate_subs_found = lit_verts = non_lit_leaks = 0
        for label, entry in entries_by_label:
            mesh = load_mesh(stream, entry)
            drsp = child(child(entry, "MDXN"), "DRSP")
            mat_names = {
                leaf_bytes(stream, child(x, "MAHE"))[:8]: leaf_bytes(stream, child(x, "MATX"))
                .split(b"\0", 1)[0]
                .decode("latin1")
                for x in drsp.children
                if x.tag == "MACO"
            }
            plate_mat = plates.PLATE_MATERIAL_FULL if label == "full" else plates.PLATE_MATERIAL_EXTERIOR
            seen_subs = {si for part in mesh.parts for lod in part.lods if lod.mask != 1 for si in lod.submodels}
            for si in sorted(seen_subs):
                sub = mesh.submodels[si]
                if "FORZA_Decal_caliper" in mat_names.get(sub.material, ""):
                    continue
                vb = mesh.vertex_buffers[sub.vertex_buffer]
                if vb.stride != 32 or not sub.index_count:
                    continue
                idx_raw = mesh.index_buffers[sub.index_buffer]
                idxs = struct.unpack_from(f"<{sub.index_count}H", idx_raw, sub.first_index * 2)
                vidxs = sorted({sub.base_vertex + i for i in idxs})
                uv0s = [struct.unpack_from("<2e", vb.data, vi * 32 + 8) for vi in vidxs]
                uv1s = [struct.unpack_from("<2e", vb.data, vi * 32 + 12) for vi in vidxs]
                s9s = [struct.unpack_from("<4B", vb.data, vi * 32 + 16) for vi in vidxs]
                is_plate_sub = (
                    sub.material == plate_mat
                    and len(vidxs) in (4, 6)
                    and all(
                        abs(u - plates.PLATE_CLEAN_UV1[0]) < 1e-2 and abs(v - plates.PLATE_CLEAN_UV1[1]) < 1e-2
                        for u, v in uv1s
                    )
                    and all(pu0 - 1e-2 <= u <= pu1 + 1e-2 and pv0 - 1e-2 <= v <= pv1 + 1e-2 for u, v in uv0s)
                )
                if is_plate_sub:
                    plate_subs_found += 1
                    continue
                for (u, v), s9 in zip(uv1s, s9s, strict=True):
                    if s9[2] > 0:
                        lit_verts += 1
                        self.assertGreaterEqual(u, lu0 - 1e-2)
                        self.assertLessEqual(u, lu1 + 1e-2)
                        self.assertGreaterEqual(v, lv0 - 1e-2)
                        self.assertLessEqual(v, lv1 + 1e-2)
                    elif tile_u0 <= u <= tile_u1 and tile_v0 <= v <= tile_v1:
                        non_lit_leaks += 1
        return plate_subs_found, lit_verts, non_lit_leaks


if __name__ == "__main__":
    unittest.main()
