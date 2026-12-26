"""Offline unit tests for host-free SSIC VSCT derivation and packing."""

from __future__ import annotations

import io
import struct
import tempfile
import unittest
from pathlib import Path

from dsfforza.build import car_package, clone_vehicle, host_select
from dsfforza.convert.cockpit import occupant
from dsfforza.formats.chnk import Entry, find, leaf_bytes, read_chunk, write_chunk
from dsfforza.formats.vehicles import SSLP_HEADER, SSLP_RECORD, VSCT_RECORD, parse_vsct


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


def _write_minimal_work_chnk(path: Path, spool_id: int) -> None:
    vehcs = [_make_minimal_vehc(spool_id, full=(k == 0)) for k in range(3)]
    with path.open("wb") as out:
        write_chunk(out, io.BytesIO(), vehcs, version=3)


class TestVsctDerivation(unittest.TestCase):
    def test_sanitize_vsct_name(self) -> None:
        self.assertEqual(clone_vehicle.sanitize_vsct_name("BMW_M5_12"), "BMW_M5_12")
        self.assertEqual(clone_vehicle.sanitize_vsct_name("CHE_Express2500Cargo_05"), "CHE_Express2500C")
        self.assertEqual(len(clone_vehicle.sanitize_vsct_name("CHE_Express2500Cargo_05")), 16)
        self.assertEqual(clone_vehicle.sanitize_vsct_name("A/B:C*D?E"), "A_B_C_D_E")
        self.assertEqual(clone_vehicle.sanitize_vsct_name("Café 911"), "Caf_911")
        for reserved in ("", "   ", "unknown", "UNKNOWN", "antillivo3", "landroamer"):
            self.assertEqual(clone_vehicle.sanitize_vsct_name(reserved), "Forza_Vehicle")

    def test_derive_occupant_rig(self) -> None:
        for body in ("bus", "truck"):
            self.assertEqual(clone_vehicle.derive_occupant_rig(body), occupant.RIG_TRUCK)
        for body in ("sedan", "wagon", "hatch", "suv", "pickup", "van"):
            self.assertEqual(clone_vehicle.derive_occupant_rig(body), occupant.RIG_SALOON)
        for body in ("coupe", "convertible", "muscle", "supercar", "race"):
            self.assertEqual(clone_vehicle.derive_occupant_rig(body), occupant.RIG_SPORT)
            self.assertEqual(
                clone_vehicle.derive_occupant_rig(body, sport_roof_clearance=0.0),
                occupant.RIG_SPORT,
            )
            self.assertEqual(
                clone_vehicle.derive_occupant_rig(body, sport_roof_clearance=0.02),
                occupant.RIG_SPORT,
            )
            self.assertEqual(
                clone_vehicle.derive_occupant_rig(body, sport_roof_clearance=-0.013),
                occupant.RIG_SPORT_LOW,
            )
        # Roof clearance only upgrades sport-family bodies, not sedans, trucks, or unknown bodies.
        self.assertEqual(
            clone_vehicle.derive_occupant_rig("sedan", sport_roof_clearance=-0.02),
            occupant.RIG_SALOON,
        )
        self.assertEqual(
            clone_vehicle.derive_occupant_rig("bus", sport_roof_clearance=-0.02),
            occupant.RIG_TRUCK,
        )
        self.assertEqual(clone_vehicle.derive_occupant_rig("unknown_body"), occupant.RIG_SALOON)
        self.assertEqual(
            clone_vehicle.derive_occupant_rig("unknown_body", sport_roof_clearance=-0.02),
            occupant.RIG_SALOON,
        )

    def test_derive_vsct_category(self) -> None:
        cases = [
            ("bus", 2012, 0x0A),
            ("truck", 2012, 0x07),
            ("van", 2005, 0x0E),
            ("pickup", 2008, 0x0B),
            ("suv", 2009, 0x0F),
            ("sedan", 2012, 0x10),
            ("wagon", 2009, 0x10),
            ("hatch", 2011, 0x11),
            ("hatch", 1968, 0x16),
            ("muscle", 1969, 0x0C),
            ("muscle", 1986, 0x0C),
            ("muscle", 1990, 0x0C),
            ("muscle", 2000, 0x0D),
            ("muscle", 2009, 0x0D),
            ("supercar", 2011, 0x12),
            ("race", 2003, 0x12),
            ("coupe", 2010, 0x13),
            ("coupe", 1961, 0x16),
            ("convertible", 1960, 0x16),
            ("convertible", 2010, 0x13),
            ("unknown_body", None, 0x10),
        ]
        for body, year, expected in cases:
            cat = clone_vehicle.derive_vsct_category(body, year)
            self.assertEqual(cat, expected, f"body={body} year={year}")
            self.assertNotIn(cat, host_select.SPECIAL_CATEGORIES)
            self.assertTrue(0 <= cat <= clone_vehicle.VSCT_CATEGORY_MAX)

    def test_derive_vsct_spec_and_pack(self) -> None:
        spec = clone_vehicle.derive_vsct_spec("MCL_MP412C_11", body="supercar", year=2011)
        self.assertEqual(spec.name, "MCL_MP412C_11")
        self.assertEqual(spec.vehicle_type, 0)
        self.assertEqual(spec.occupant_rig, occupant.RIG_SPORT)
        self.assertEqual(spec.category, 0x12)
        self.assertEqual(spec.shift_up, 0)
        self.assertEqual(spec.shift_down, 0)
        self.assertEqual(spec.is_automatic, 0)

        rec = clone_vehicle.build_vsct_record(304, spec)
        self.assertEqual(len(rec), VSCT_RECORD.size)
        sid, b2, b3, pad, name_b, b16, b17, b18, b19, b1a, b1b = VSCT_RECORD.unpack(rec)
        self.assertEqual((sid, b2, b3, pad), (304, 0, 0, 0))
        self.assertEqual(name_b, b"MCL_MP412C_11\x00\x00\x00")
        self.assertEqual((b16, b17, b18, b19, b1a, b1b), (0, 1, 0, 0, 0, 0x12))

        # 16-char name must still keep +0x16 == 0x00 NUL terminator.
        long_spec = clone_vehicle.derive_vsct_spec("CHE_Express2500Cargo_05", body="van", year=2005)
        long_rec = clone_vehicle.build_vsct_record(305, long_spec)
        self.assertEqual(long_rec[6:22], b"CHE_Express2500C")
        self.assertEqual(long_rec[22], 0)
        self.assertEqual(long_rec[23], 1)

        # CVT and single-speed EV set is_automatic=1.
        cvt = clone_vehicle.derive_vsct_spec("CHE_Volt_11", body="sedan", year=2011, is_cvt=True)
        self.assertEqual(cvt.is_automatic, 1)
        ev = clone_vehicle.derive_vsct_spec("NIS_Leaf_11", body="hatch", year=2011, num_gears=1)
        self.assertEqual(ev.is_automatic, 1)

    def test_build_vsct_record_validation(self) -> None:
        good = clone_vehicle.VsctSpec(name="Test", occupant_rig=0, category=0x13)
        with self.assertRaises(ValueError):
            clone_vehicle.build_vsct_record(-1, good)
        with self.assertRaises(ValueError):
            clone_vehicle.build_vsct_record(0x10000, good)
        with self.assertRaises(ValueError):
            clone_vehicle.build_vsct_record(1, clone_vehicle.VsctSpec("Test", occupant_rig=9, category=0x10))
        with self.assertRaises(ValueError):
            clone_vehicle.build_vsct_record(1, clone_vehicle.VsctSpec("Test", occupant_rig=0, category=25))
        with self.assertRaises(ValueError):
            clone_vehicle.build_vsct_record(
                1, clone_vehicle.VsctSpec("Test", occupant_rig=0, category=0x10, shift_up=8)
            )
        with self.assertRaises(ValueError):
            clone_vehicle.build_vsct_record(
                1, clone_vehicle.VsctSpec("Test", occupant_rig=0, category=0x10, is_automatic=2)
            )
        with self.assertRaises(ValueError):
            clone_vehicle.patch_vsct_ids(b"\x00" * 28, 304)


class TestOccupantRigOverride(unittest.TestCase):
    def test_vsct_rig_explicit_override_skips_archive(self) -> None:
        self.assertEqual(occupant.vsct_rig(None, [], 266, rig=occupant.RIG_SPORT), 0)
        self.assertEqual(occupant.vsct_rig(None, [], 266, rig=occupant.RIG_SALOON), 1)
        self.assertEqual(occupant.vsct_rig(None, [], 266, rig=occupant.RIG_TRUCK), 3)
        self.assertEqual(occupant.vsct_rig(None, [], 266, rig=occupant.RIG_SPORT_LOW), 4)
        with self.assertRaises(ValueError):
            occupant.vsct_rig(None, [], 266, rig=99)


class TestRegisterClonesAndCarPackageVsct(unittest.TestCase):
    def test_register_clones_default_and_override(self) -> None:
        desanne_spec = clone_vehicle.VsctSpec(
            name="ASYM_Desanne_200",
            occupant_rig=occupant.RIG_SALOON,
            category=0x10,
            vehicle_type=1,
            is_automatic=1,
        )
        src_vsct = clone_vehicle.build_vsct_records(266, desanne_spec)
        stream, entries = _make_minimal_archive(266, src_vsct)

        # Default (vsct=None) copies source 266's bytes verbatim under new_id 304.
        clones_default = clone_vehicle.make_clones(stream, entries, 266, 304, None)
        clone_vehicle.register_clones(stream, entries, clones_default, 266, 304)

        # Derived VsctSpec overrides source 266 under new_id 305.
        mcl_spec = clone_vehicle.derive_vsct_spec("MCL_MP412C_11", body="supercar", year=2011)
        clones_spec = clone_vehicle.make_clones(stream, entries, 266, 305, None)
        clone_vehicle.register_clones(stream, entries, clones_spec, 266, 305, vsct=mcl_spec)

        # Raw 84-byte override rewrites spool_id under new_id 306.
        bus_spec = clone_vehicle.derive_vsct_spec("BUS_TOUR_12", body="bus", year=2012)
        bus_raw = clone_vehicle.build_vsct_records(999, bus_spec)
        clones_raw = clone_vehicle.make_clones(stream, entries, 266, 306, None)
        clone_vehicle.register_clones(stream, entries, clones_raw, 266, 306, vsct=bus_raw)

        vsct_entry = find(find(find(entries, "SSIC").children, "NONR").children, "VSCT")
        parsed = parse_vsct(leaf_bytes(stream, vsct_entry))
        self.assertEqual(parsed[304], ("ASYM_Desanne_200", (1, 1, 0, 0, 1, 0, 0, 1, 0x10)))
        self.assertEqual(parsed[305], ("MCL_MP412C_11", (0, 0, 0, 0, 1, 0, 0, 0, 0x12)))
        self.assertEqual(parsed[306], ("BUS_TOUR_12", (0, 3, 0, 0, 1, 0, 0, 0, 0x0A)))

        # Unexpected non-None type for vsct raises TypeError rather than falling back to source_id.
        clones_bad = clone_vehicle.make_clones(stream, entries, 266, 307, None)
        with self.assertRaises(TypeError):
            clone_vehicle.register_clones(stream, entries, clones_bad, 266, 307, vsct=84)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            clone_vehicle.register_clones(stream, entries, clones_bad, 266, 307, vsct="bad")  # type: ignore[arg-type]

    def test_car_package_make_bytes_vsct_override_fast_and_rewrite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            chnk = Path(td) / "car.chnk"
            _write_minimal_work_chnk(chnk, 310)
            spec = clone_vehicle.derive_vsct_spec("AST_One77_10", body="supercar", year=2010)

            # Fast path (new_id=None): archive=None and host=None work without touching vanilla archive.
            old_id, sp_fast = car_package.make_bytes(chnk, None, vsct_override=spec)
            self.assertEqual(old_id, 310)
            with io.BytesIO(sp_fast) as s:
                root = read_chunk(s, 0)
                vsct_blob = leaf_bytes(s, find(root.entries, "VSCT"))
            self.assertEqual(vsct_blob, clone_vehicle.build_vsct_records(310, spec))

            # Fast path (new_id=None) with raw 84-byte override patches record IDs to old_id (310).
            raw_override = clone_vehicle.build_vsct_records(1, spec)
            old_id_raw, sp_fast_raw = car_package.make_bytes(chnk, None, vsct_override=raw_override)
            self.assertEqual(old_id_raw, 310)
            with io.BytesIO(sp_fast_raw) as s:
                root_raw = read_chunk(s, 0)
                vsct_blob_raw = leaf_bytes(s, find(root_raw.entries, "VSCT"))
            self.assertEqual(vsct_blob_raw, clone_vehicle.build_vsct_records(310, spec))

            # Rewrite path (new_id=700) with VsctSpec.
            old_id2, sp_rew = car_package.make_bytes(chnk, 700, vsct_override=spec)
            self.assertEqual(old_id2, 310)
            with io.BytesIO(sp_rew) as s:
                root2 = read_chunk(s, 0)
                vsct_blob2 = leaf_bytes(s, find(root2.entries, "VSCT"))
                self.assertEqual(car_package.car_id(s, root2.entries[0]), 700)
            self.assertEqual(vsct_blob2, clone_vehicle.build_vsct_records(700, spec))

            # Raw 84-byte override via car_package.make().
            out_sp = Path(td) / "pkg.sp"
            self.assertEqual(car_package.make(chnk, 701, None, None, out_sp, vsct_override=raw_override), 310)
            with out_sp.open("rb") as s:
                root3 = read_chunk(s, 0)
                vsct_blob3 = leaf_bytes(s, find(root3.entries, "VSCT"))
            self.assertEqual(vsct_blob3, clone_vehicle.build_vsct_records(701, spec))

            # Invalid vsct_override length (28 bytes) raises ValueError; invalid type (int) raises TypeError.
            with self.assertRaises(ValueError):
                car_package.make_bytes(chnk, None, vsct_override=b"\x00" * 28)
            with self.assertRaises(TypeError):
                car_package.make_bytes(chnk, None, vsct_override=84)  # type: ignore[arg-type]
            with self.assertRaises(TypeError):
                car_package.make_bytes(chnk, 702, vsct_override=84)  # type: ignore[arg-type]

            # Missing archive/host without override raises ValueError.
            with self.assertRaises(ValueError):
                car_package.make_bytes(chnk, None)


if __name__ == "__main__":
    unittest.main()
