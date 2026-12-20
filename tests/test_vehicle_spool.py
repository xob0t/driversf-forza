"""The vehicle spool contract is shared by both writers, the installer and the plugin."""

import io
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_cockpit import _sized_kind1_vehc
from tests.test_dsfcar import leaf, manifest, node, vehc

from dsfforza.build import car_package, dsfcar, port_batch, port_car
from dsfforza.convert.cockpit import interior
from dsfforza.formats import chnk
from dsfforza.formats import vehicle_spool as spool


class VehicleSpoolTest(unittest.TestCase):
    def test_rounded_boundaries(self):
        entry = leaf("VEHC", b"", align=4)
        for size, version in [(0x280000, 3), (0x280800, 4), (0x400000, 4), (0x2000000, 4)]:
            entry.name_raw = b"abc"
            self.assertEqual(spool.read_size(entry, size - 4), size)
            self.assertEqual(spool.root_version(size), version)
            self.assertEqual(spool.read_size(entry, size - 3), size + 0x800)
        entry.align_log2 = 12
        self.assertEqual(spool.read_size(entry, 0x280000), 0x281000)
        with self.assertRaisesRegex(ValueError, "VEHC read size"):
            spool.root_version(spool.read_size(entry, 0x2000000))
        for name, align in [(b"x" * 253, 11), (b"", 32)]:
            entry.name_raw, entry.align_log2 = name, align
            with self.assertRaises(ValueError):
                spool.entry_span(entry, 32)

    def test_atlas_budget_follows_both_read_and_mdxn_limits(self):
        large = {0: spool.PLUGIN_READ_BUFFER, 1: spool.PLUGIN_READ_BUFFER}
        self.assertEqual(port_car.primary_atlas_size(spool.PLUGIN_READ_BUFFER, large), (2048, 2048))
        self.assertIsNone(port_car.primary_atlas_size(spool.STATIC_READ_BUFFER, large))
        for kind in (0, 1):
            self.assertIsNone(port_car.primary_atlas_size(spool.PLUGIN_READ_BUFFER, large | {kind: 0x400000}))

    def test_legacy_and_tighter_limits(self):
        for enabled, requested, expected in [(False, None, None), (True, None, 0x2000000), (True, 0x26F000, 0x26F000)]:
            args = SimpleNamespace(vehicle_buffer=enabled, mdxn_limit=requested)
            with patch.object(port_car, "vanilla_limits") as limits:
                port_car.build_limits(None, [], args)
                limits.assert_called_once_with(None, [], expected)
            self.assertEqual(port_car.read_capacity(args), 0x2000000 if enabled else 0x280000)
        v = _sized_kind1_vehc(0x3FC000)
        self.assertEqual(interior.vehc_read_size(v), 0x400000)
        self.assertTrue(port_car.check_entry(v, 1, {1: 0x1000}, {1: 0x400000})[1])
        self.assertFalse(port_car.check_entry(v, 1, {1: 0x1000}, {1: 0x400000}, 0x400000)[1])
        errors = port_car.check_entry(v, 1, {1: 0x100}, {1: 0x26F000}, 0x400000)[1]
        self.assertEqual([p.split()[0] for p in errors], ["NONR", "MDXN"])
        v = _sized_kind1_vehc(0x3FD000)
        self.assertIn("VEHC read size", port_car.check_entry(v, 1, {1: 0x1000}, {1: 0x400000}, 0x400000)[1][0])
        drsp = node("DRSP", [leaf("TEST", b"")] * (chnk.ENTRY_LIMIT + 1))
        v = node("VEHC", [node("MDXN", [drsp])])
        self.assertIn("DRSP", port_car.check_entry(v, 2, {2: 0x1000}, {2: 0x400000}, 0x400000)[1][0])

    def test_output_and_capability_follow_final_entries(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "one.chnk"
            merged = Path(folder) / "dngvehicles.sp"
            for big in [None, 0, 1, 2]:
                entries = [vehc(1), vehc(None), vehc(None)]
                if big is not None:
                    entries[big].children.append(leaf("PADD", bytes(0x280000)))
                with path.open("wb") as stream:
                    chnk.write_chunk(stream, None, entries)
                with patch.object(car_package, "host_vsct", return_value=bytes(dsfcar.VSCT_SIZE)):
                    _, data = car_package.make_bytes(path, None, 205, merged)
                port_batch.write_merged(merged, None, entries, 1, lambda _: None, write=True, info={}, plan=[])
                expected = 3 if big is None else 4
                with merged.open("rb") as stream:
                    self.assertEqual(chnk.read_chunk(stream).version, expected)
                root = chnk.read_chunk(io.BytesIO(data))
                self.assertEqual(root.version, expected)
                self.assertTrue(all(e.chunk_version == 3 for e in root.entries[:3]))
                self.assertEqual(dsfcar.car_sp_problems(data, 1), [])
                self.assertEqual(dsfcar.shader_requirements(data), [] if big is None else [spool.CAPABILITY])
                if big is not None:
                    with self.assertRaisesRegex(ValueError, spool.CAPABILITY):
                        dsfcar.write(Path(folder) / "car.dsfcar", manifest(), data, {})
                    self.assertFalse(dsfcar._shader_problems(data, ["archive.packages", spool.CAPABILITY]))
                for bad in (7 - expected, expected | 0x80000000):
                    wrong = data[:12] + struct.pack("<I", bad) + data[16:]
                    self.assertTrue(dsfcar.car_sp_problems(wrong))
                self.assertTrue(dsfcar.car_sp_problems(data[: root.entries[-1].offset + dsfcar.VSCT_SIZE - 1]))

    def test_v2_required_only_above_v1_capacity(self):
        self.assertEqual(spool.buffer_capability(0x400000), spool.CAPABILITY)
        self.assertEqual(spool.buffer_capability(0x400800), spool.CAPABILITY_V2)
        self.assertEqual(spool.buffer_capability(0x2000000), spool.CAPABILITY_V2)
        entries = [vehc(1), vehc(None), vehc(None)]
        entries[1].children.append(leaf("PADD", bytes(0x400000)))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "one.chnk"
            with path.open("wb") as stream:
                chnk.write_chunk(stream, None, entries)
            with patch.object(car_package, "host_vsct", return_value=bytes(dsfcar.VSCT_SIZE)):
                _, data = car_package.make_bytes(path, None, 205, path)
        self.assertEqual(dsfcar.shader_requirements(data), [spool.CAPABILITY_V2])
        self.assertTrue(dsfcar._shader_problems(data, [spool.CAPABILITY]))
        self.assertFalse(dsfcar._shader_problems(data, [spool.CAPABILITY_V2]))

    def test_bad_layout(self):
        with self.assertRaisesRegex(ValueError, "alignment or padding"):
            spool.output_version([leaf("VEHC", bytes(0x280001))], {}, merged=True)
        with self.assertRaisesRegex(ValueError, "plugin buffer"):
            spool.output_version([leaf("VEHC", bytes(0x2000001), align=12)], {}, merged=False)
