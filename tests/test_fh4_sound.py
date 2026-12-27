"""Synthetic FMOD project chunks and PCM for the FH4 sound bridge."""

import io
import struct
import threading
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from dsfforza.convert import fh4_sound
from dsfforza.formats import fh4_audio as fev


def _chunk(tag, data):
    return struct.pack("<4sI", tag, len(data)) + data + bytes(len(data) % 2)


def _list(tag, *parts):
    return _chunk(b"LIST", tag + b"".join(parts))


def _param(key, name):
    return _chunk(b"PRMB", key + bytes(5) + struct.pack("<H", len(name)) + name)


def _param_list(owner, param, *instruments):
    data = bytes(16) + param + owner + struct.pack("<H", 2 * len(instruments) + 1)
    if instruments:
        data += struct.pack("<H", 24) + b"".join(i + struct.pack("<ff", 0, 1) for i in instruments)
    return _list(b"PMLO", _chunk(b"PMLB", data))


BANK = Path("GLB.bank")
LAYER = fev.Layer(BANK, 4, 900, 1500, 1234)


class TestBank(unittest.TestCase):
    def test_one_hop_and_load_selection(self):
        car, load, coast, bus = (bytes([i]) * 16 for i in range(4))
        names = {car: "event:/Master/Cars/b", load: "A_Exhaust", coast: "B_Exhaust"}
        data = _chunk(b"EVTB", car)
        for event, group in [(load, bus), (coast, bytes(16))]:
            data += _list(b"EVIT", _chunk(b"EVIB", bytes(16) + event), _chunk(b"INST", bytes(83) + group))
        with (
            patch.object(fev, "_mapping", return_value={"a": "B", "b": "C"}),
            patch.object(fev, "_project", return_value=data),
            patch.object(fev, "_library", return_value=(names, {load: [LAYER], coast: [LAYER]})),
            patch.object(fev, "_rising", return_value=[bus]) as rising,
        ):
            self.assertEqual(fev.sources(Path("audio"), "A"), ("PG_B.bank", {"Exhaust": ("A_Exhaust", [LAYER])}))
            # The same EXH module rises on one PG bus and falls on another.
            names[load] = "A_EXH_accell"
            self.assertEqual(fev.sources(Path("audio"), "A")[1]["Exhaust"][0], "A_EXH_accell")
            rising.return_value = [bytes(16)]
            self.assertEqual(fev.sources(Path("audio"), "A")[1]["Exhaust"][0], "B_Exhaust")
            rising.return_value = []
            with self.assertRaisesRegex(ValueError, "no unambiguous"):
                fev.sources(Path("audio"), "A")
            # PG_LAM_Veneno_13 has only EXH and an excluded OffLoad sibling.
            names[coast] = "B_Exhaust_OffLoad"
            self.assertEqual(fev.sources(Path("audio"), "A")[1], {"Exhaust": ("A_EXH_accell", [LAYER])})

    def test_intake_recording_on_exhaust_event(self):
        car, engine, exhaust, rpm, eng_level, exh_level = (bytes([i]) * 16 for i in range(6))
        intake, load, coast, bus = (bytes([i]) * 16 for i in range(6, 10))
        names = {car: "event:/Master/Cars/X", intake: "A_Intake", load: "B_Intake_Stereo_A", coast: "C_Exhaust"}

        data = b"".join(_chunk(b"EVTB", key) for key in (car, engine, exhaust))
        data += (
            _param(rpm, b"EngineRPM")
            + _param(eng_level, b"EngineUpgradeLevel")
            + _param(exh_level, b"ExhaustUpgradeLevel")
        )
        data += _param_list(engine, eng_level) + _param_list(exhaust, exh_level)
        data += _param_list(car, eng_level) + _param_list(car, exh_level)
        a, b, c = (bytes([i]) * 16 for i in range(10, 13))
        data += _param_list(engine, rpm, a) + _param_list(exhaust, rpm, b, c)
        for instrument, event, group in ((a, intake, bus), (b, load, bus), (c, coast, bytes(16))):
            data += _list(b"EVIT", _chunk(b"EVIB", instrument + event), _chunk(b"INST", bytes(83) + group))
        with (
            patch.object(fev, "_mapping", return_value={}),
            patch.object(fev, "_project", return_value=data) as project,
            patch.object(fev, "_library", return_value=(names, {i: [LAYER] for i in (intake, load, coast)})),
            patch.object(fev, "_rising", return_value=[bus]) as rising,
        ):
            selected = fev.sources(Path("audio"), "X")[1]
            self.assertEqual(selected["Exhaust"][0], names[load])
            self.assertEqual(selected["EngineIntake"][0], names[intake])
            rising.return_value = [bus, bytes(16)]
            self.assertNotIn("Exhaust", fev.sources(Path("audio"), "X")[1])
            rising.return_value = [bus]
            # Conflicting owners or both parameters leave the original singleton intact.
            for extra in (_param_list(car, rpm, b), _param_list(exhaust, eng_level)):
                project.return_value = data + extra
                self.assertEqual(fev.sources(Path("audio"), "X")[1]["Exhaust"][0], names[coast])

    def test_exhaust_owner_across_parameters(self):
        exhaust, other, unknown, level, rpm, throttle = (bytes([i]) * 16 for i in range(6))
        only, both, conflict, orphan = (bytes([i]) * 16 for i in range(6, 10))
        data = _chunk(b"EVTB", exhaust) + _chunk(b"EVTB", other)
        data += _param(level, b"ExhaustUpgradeLevel") + _param(rpm, b"EngineRPM") + _param(throttle, b"Throttle")
        data += _param_list(exhaust, level) + _param_list(unknown, level)
        # The Volvo exhaust modules in the RS3 and Sport Quattro banks have only a Throttle trigger.
        data += _param_list(exhaust, throttle, only, both) + _param_list(exhaust, rpm, both, conflict)
        data += _param_list(other, throttle, conflict) + _param_list(unknown, rpm, orphan)
        self.assertEqual(fev._exhaust_instruments(fev._records(data)), {only, both})

    def test_empty_and_malformed_parameter_lists(self):
        empty = bytes(48) + struct.pack("<H", 1)
        self.assertEqual(list(fev._bindings(empty)), [])
        one = bytes(48) + struct.pack("<H", 3)
        for p in (empty[:-1], one, one + struct.pack("<H", 16) + bytes(24), one + struct.pack("<H", 24) + bytes(23)):
            with self.subTest(p=p), self.assertRaisesRegex(ValueError, "PMLB"):
                fev._exhaust_instruments(fev._records(_list(b"PMLO", _chunk(b"PMLB", p))))

    def test_exhaust_token(self):
        self.assertEqual(fev._emission("event:/Modules/X_EXH_accell"), "Exhaust")
        for name in ("X_EXH_OffLoad", "X_EXH_Dec", "X_Exhibit", "X_EXH/Y"):
            self.assertIsNone(fev._emission(name))

    def test_names(self):
        nodes = struct.pack("<II", 0, 2 << 24 | 1) + struct.pack("<IIII", 7, 0, 9, 1)
        ids = b"a" * 16 + b"b" * 16
        suffixes = b"event:\0A\0B\0"
        tree = (
            struct.pack("<II", 0, 6) + nodes + struct.pack("<I", 4) + ids + struct.pack("<I", len(suffixes)) + suffixes
        )
        self.assertEqual(fev._names(tree), {b"a" * 16: "event:A", b"b" * 16: "event:B"})

    def test_direct_rpm_instrument(self):
        key, wav, param, event = (bytes([i]) * 16 for i in range(4))
        header = _chunk(b"WAV ", wav + bytes(6) + struct.pack("<I", 3))
        table = bytes(16) + param + event + struct.pack("<HH16sff", 2, 24, key, 900, 600)
        cases = [
            (b"EngineRPM", 1234, 0.0, [(event, LAYER)]),
            (b"EngineRPM", 1234, -35.0, [(event, replace(LAYER, volume=10.0 ** (-35.0 / 20.0)))]),
            (b"EngineRPM", 1234, 10.0, [(event, replace(LAYER, volume=10.0 ** (10.0 / 20.0)))]),
            (b"EngineRPM", 1234, float("nan"), []),
            (b"EngineRPM", 1234, float("inf"), []),
            (b"EngineRPM", 1234, float("-inf"), []),
            (b"EngineRPM", 1234, 1e30, []),
            (b"Gear", 1234, 0.0, []),
            (b"EngineRPM", 0, 0.0, []),
        ]
        for name, rpm, vol_db, expected in cases:
            inst = bytes(16) + struct.pack("<f", vol_db) + bytes(33) + param + struct.pack("<f", rpm)
            data = header + _param(param, name) + _list(b"WAIT", _chunk(b"WAIB", key + wav), _chunk(b"INST", inst))
            with patch.object(fev, "_project", return_value=data + _list(b"PMLO", _chunk(b"PMLB", table))):
                self.assertEqual(list(fev._layers(BANK)), expected)

    def test_chunk_bounds(self):
        with self.assertRaisesRegex(ValueError, "Truncated"):
            fev._records(_chunk(b"DATA", b"12")[:-1])

    def test_throttle_owner_and_slope(self):
        prop = bytes(8) + bytes.fromhex("28a15bd6f5a6d941b6a1a7c402f329ac") + struct.pack("<HH", 2, 16)
        param, up, down, other, first, second = (bytes([i]) * 16 for i in range(6))
        data = _param(param, b"Throttle") + _list(
            b"PMLO", _chunk(b"PMLB", bytes(16) + param), _chunk(b"CTRO", bytes(4) + first + second)
        )
        for group, ctrl in [(up, first), (down, second), (other, first)]:
            data += _list(b"GBUS", _chunk(b"GBSB", group), _chunk(b"PROP", prop + ctrl))
        for group, ctrl, end in [(up, first, 1), (down, second, -1)]:
            curve = bytes([ctrl[0] + 2]) * 16
            data += _chunk(b"CTRL", ctrl + group + curve)
            data += _chunk(b"CURV", curve + ctrl + struct.pack("<HHff8xff8x", 4, 16, 0, 0, 1, end))
        self.assertEqual(list(fev._rising(fev._records(data))), [up])


class TestConversion(unittest.TestCase):
    def test_recordings_decode_overlapping_layers_once_in_rpm_order(self):
        higher = replace(LAYER, rpm=2000, stream=5)
        later = replace(LAYER, start=1400, end=1800)
        groups = {"Exhaust": ("ex", [higher]), "EngineAmbient": ("en", [higher, later, LAYER])}
        completed = threading.Event()
        order = []

        def decode(layer, executable):
            self.assertEqual(executable, Path(__file__).resolve())
            if layer.stream == LAYER.stream:
                self.assertTrue(completed.wait(timeout=5))
            order.append(layer.stream)
            completed.set()
            return layer

        with (
            patch.object(fev, "sources", return_value=("bank", groups)),
            patch.object(fh4_sound.forza_audio, "DEFAULT_VGMSTREAM", Path(__file__)),
            patch.object(fh4_sound, "decode", decode),
        ):
            data = fh4_sound.recordings(None, "test", 15000)
        self.assertEqual(order, [5, 4, 5])
        self.assertEqual(list(data["emissions"]), ["EngineAmbient", "Exhaust"])
        self.assertEqual(data["emissions"]["EngineAmbient"]["loops"], [replace(LAYER, end=1800), higher])
        self.assertEqual((data["idle"], data["redline"]), (LAYER.rpm, higher.rpm))

    def test_recordings_propagate_decode_error_to_donor_fallback(self):
        groups = {"Exhaust": ("ex", [LAYER, replace(LAYER, rpm=2000, stream=5)])}
        with (
            patch.object(fev, "sources", return_value=("bank", groups)),
            patch.object(fh4_sound.forza_audio, "DEFAULT_VGMSTREAM", Path(__file__)),
            patch.object(fh4_sound, "decode", side_effect=ValueError("bad wave")),
        ):
            with self.assertRaisesRegex(ValueError, "bad wave"):
                fh4_sound.recordings(None, "test", 7000)
            plan, report = fh4_sound.plan(None, [], None, Path("cars"), None, "test", 7000, log=lambda *_: None)
        self.assertIsNone(plan)
        self.assertEqual(report, {"ok": False, "reason": "bad wave"})

    def test_motor_only_templates_drop_combustion_events(self):
        sound = fh4_sound.sound
        hosts = fh4_sound.host_select
        donor = bytes(range(0x9C))
        expected = bytearray(donor)
        for offset in (0x14, 0x1C, 0x24, 0x28, 0x2C, 0x68, 0x6C, 0x70, 0x74, 0x78):
            expected[offset : offset + 4] = bytes(4)
        with (
            patch.object(fh4_sound, "recordings", return_value={}),
            patch.object(hosts, "forza_info") as info,
            patch.object(hosts, "survey"),
            patch.object(hosts, "rank", return_value=[]),
            patch.object(sound, "vanilla_index", return_value={"reserved": set()}),
            patch.object(sound, "template_order", return_value=[206, 227]),
            patch.object(sound.Plan, "template", return_value=(b"bank", donor)),
        ):
            for layout, cylinders in (("E", 0), ("I", 4), (None, None)):
                info.return_value = SimpleNamespace(engine=hosts.Engine(cylinders, layout, "na", None))
                plan, _ = fh4_sound.plan(None, [], None, Path("cars"), None, "test", 7000)
                for sid in plan.templates:
                    self.assertEqual(plan.template(sid), (b"bank", bytes(expected) if layout == "E" else donor))

    def test_overlapping_same_wave(self):
        later = replace(LAYER, start=1400, end=1800)
        self.assertEqual(fh4_sound._unique_layers("test", [later, LAYER]), [replace(LAYER, end=1800)])
        # Viper FD binds stream 829 at -4 dB on a secondary track (earlier start) and 0 dB on the main track.
        quieter = replace(LAYER, volume=10.0 ** (-4.0 / 20.0))
        self.assertEqual(fh4_sound._unique_layers("test", [later, quieter]), [replace(LAYER, end=1800, volume=1.0)])
        for changed in [{"bank": Path("other.bank")}, {"stream": 5}, {"rpm": 1234.1}, {"start": 1600}]:
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                fh4_sound._unique_layers("test", [LAYER, replace(later, **changed)])

    def test_pcm_and_truncation(self):
        data = io.BytesIO()
        with wave.open(data, "wb") as output:
            output.setparams((2, 2, 48000, 0, "NONE", "NONE"))
            output.writeframes(struct.pack("<hhhh", -32768, 1, 16384, 2))
        trimmed = replace(LAYER, volume=10.0 ** (-35.0 / 20.0))
        with patch.object(fh4_sound.subprocess, "run") as run:
            run.return_value.stdout = data.getvalue()
            loop = fh4_sound.decode(trimmed, "decoder")
            self.assertEqual(loop.rate, 48000)
            self.assertAlmostEqual(loop.volume, 10.0 ** (-35.0 / 20.0))
            self.assertEqual(loop.pcm.tolist(), [-1, 0.5])
            self.assertEqual(run.call_args.args[0], ["decoder", "-p", "-i", "-s", "4", str(BANK)])
            run.return_value.stdout = data.getvalue()[:-4]
            with self.assertRaisesRegex(ValueError, "Truncated"):
                fh4_sound.decode(LAYER, "decoder")

    def test_bad_project_keeps_donor(self):
        logs = []
        with patch.object(fev, "sources", side_effect=struct.error("bad bank")):
            plan, report = fh4_sound.plan(None, [], None, Path("cars"), None, "test", 7000, log=logs.append)
        self.assertIsNone(plan)
        self.assertEqual(report, {"ok": False, "reason": "bad bank"})
        self.assertIn("test", logs[0])
