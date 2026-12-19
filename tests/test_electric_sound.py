"""Synthetic FEV1, XDVDFS and v48 banks. No game files are needed."""

import sqlite3
import struct
import tempfile
from pathlib import Path
from unittest import mock

import numpy as np
from tests.test_discs import FH1, FM4, _disc, _zip
from tests.test_dlc import _live
from tests.test_engine_sound_muted import ENGINES, LOD1, _fake_decode, _fsb, _ht
from tests.test_engine_sound_volume import _synthetic_bank

from dsfforza.convert import engine_sound as es
from dsfforza.formats import forza_audio as fa
from dsfforza.formats import wwise_bank as wb

MOTOR = "Media/audio/cars/ElectricMotor"


def _event():
    data = bytearray(3191)
    data[:8] = b"FEV1\0\0@\0"
    data[0x5DD:0x5E9] = b"ElectricRPM\0"
    struct.pack_into("<f", data, 0x5F1, 16000.0)
    names = [""] * 8
    pos = 0x817
    for lane, (base, gain) in enumerate(((0x26F, 0x37B), (0x42D, 0x52D))):
        for i, (x, y) in enumerate(((0, 0), (0.03, 0.25), (0.15, 0.8))):
            struct.pack_into("<ffi", data, gain + i * 12, x, y, 1)
        for i, (rpm, start, end) in enumerate(
            ((3500, 0, 0.356), (5500, 0.169, 0.553), (9500, 0.376, 0.771), (12500, 0.597, 1.0))
        ):
            definition = lane * 4 + i
            index = lane * 4 + (i + 1) % 4
            struct.pack_into("<Hff12xIf", data, base + 58 * i, definition, start, end - start, 1, rpm / 16000)
            names[index] = f"Lane{lane}_{rpm}_sample"
            name = f"wav/{names[index]}.wav".encode() + b"\0"
            entry = struct.pack("<I", len(name)) + name + struct.pack("<I15sII", 15, b"ElectricEngine", index, 1)
            data[pos : pos + len(entry)] = entry
            pos += len(entry)
    return bytes(data), _fsb(names)


def _disc_files():
    fev, fsb = _event()
    et = b'<EngineSettings audio_rpm_idle="0" audio_rpm_redline="13999" num_cylinders="0"/>'
    et += b'<VolumeAdjustments ElectricMotorVolume="0.35"/>'
    ht = {}
    for tag in fa.EMISSIONS:
        et += f'<{tag}><Upgrade L0="{tag}_HT.xml"/></{tag}>'.encode()
        ht[f"{tag}_HT.xml"] = _ht("NA.fsb", es.EMISSION_GROUP[tag], [(0, 800, 1)])
    return {
        f"{ENGINES}/enginetuning.zip": _zip({"TST_EV_11_ET.xml": b"<Engine>" + et + b"</Engine>"}),
        f"{ENGINES}/harmonictuning.zip": _zip(ht),
        f"{MOTOR}/ElectricEngine.fev": fev,
        f"{MOTOR}/ElectricEngine.fsb": fsb,
    }


def _read(root, title, files):
    disc = _disc(root / "source.iso", title, 1, 1, files=files)
    with mock.patch.object(fa, "decode_bank", _fake_decode), mock.patch.object(fa, "vgmstream_path", return_value=None):
        return es.forza_engine("TST_EV_11", "fh1" if title == FH1 else "fm4", [disc], root / "cache" / "sound")


def test_real_event_references_and_disabled_harmonics():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        files = _disc_files()
        source = _read(root, FH1, files)
        assert not source["emissions"]
        motor = source["motor"]
        assert motor.alone and motor.volume == 0.35
        assert [v.index for v in motor.layers["B"]] == [1, 2, 3, 0]
        assert [v.index for v in motor.layers["A"]] == [5, 6, 7, 4]
        sbak, vsvh = _synthetic_bank()
        result = es.build_sound(sbak, vsvh, source, namespace=1, reserved=set(), tag="electric")
        bank = wb.Bank.parse(result.sbak)
        assert not bank.validate() and not es.lint_bank(bank, result.vsvh)
        assert struct.unpack_from("<II", result.vsvh, 0x94) == (0, 13999)
        assert len(bank.media) == 8
        assert result.report["pitch_error"]["detune"] == 0
        for rows in es.slot_curves(bank, result.vsvh).values():
            assert [round(slot.recording) for slot, _, _ in rows] == [3500, 5500, 9500, 12500]
            assert all(es.curve_at(xf, 0) == 0 for _, _, xf in rows)
            assert all(any(es.curve_at(xf, x) > 0 for _, _, xf in rows) for x in range(1, 14000, 100))
        # Cached WAVs must not hide a missing disc event or bank.
        for ext in ("fev", "fsb"):
            incomplete = files.copy()
            incomplete.pop(f"{MOTOR}/ElectricEngine.{ext}")
            try:
                _read(root, FH1, incomplete)
            except LookupError as error:
                assert "electricengine." + ext in str(error)
            else:
                raise AssertionError("used motor without supplied source")


def _config(config):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE Data_Car(MediaName TEXT,EngineConfigID INTEGER)")
    db.execute("INSERT INTO Data_Car VALUES ('TST_EV_11',?)", (config,))
    db.commit()
    data = db.serialize()
    db.close()
    return data


def test_fm4_requires_electric_powertrain():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        files = _disc_files()
        files["Media/db/gamedb.slt"] = _config(3)
        source = _read(root, FM4, files)
        assert "motor" not in source
        try:
            es.pick_emissions(source)
        except LookupError as exc:
            assert "disabled" in str(exc)
        else:
            raise AssertionError("NA alone routed a petrol car to the motor")


def test_fm4_hybrid_uses_pack_config_and_disc_event():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        files = {k: v for k, v in _disc_files().items() if k.startswith(MOTOR)}
        files[f"{LOD1}/Hybrid.fsb"] = _fsb(["petrol"])
        files["Media/db/gamedb.slt"] = _config(3)
        patch = {"media/db/patch/1_merge.slt": _config(8)}
        et = '<EngineSettings audio_rpm_idle="0" audio_rpm_redline="5800" num_cylinders="4"/>'
        et += '<VolumeAdjustments ElectricMotorVolume="0.30"/>'
        for tag in fa.EMISSIONS:
            et += f'<{tag}><Upgrade L0="{tag}_HT.xml"/></{tag}>'
            patch[f"{ENGINES}/harmonictuning/{tag}_HT.xml"] = _ht("Hybrid.fsb", es.EMISSION_GROUP[tag], [(0, 930, 1)])
        patch[f"{ENGINES}/enginetuning/TST_EV_11_ET.xml"] = f"<Engine>{et}</Engine>".encode()
        pack = root / "test.pack"
        pack.write_bytes(_live({"Media/DLCZips/1.zip": _zip(patch)}, "Hybrid"))
        disc = _disc(root / "source.iso", FM4, 1, 2, files=files)
        cache = root / "cache" / "sound"
        with (
            mock.patch.object(fa, "decode_bank", _fake_decode),
            mock.patch.object(fa, "vgmstream_path", return_value=None),
        ):
            source = es.forza_engine("TST_EV_11", "fm4", [disc], cache, package=pack)
            assert not source["motor"].alone and source["motor"].volume == 0.3
            assert set(source["emissions"]) == set(fa.EMISSIONS)
            try:
                es.forza_engine("TST_EV_11", "fm4", [], cache, package=pack)
            except LookupError as error:
                assert "no FM4 disc" in str(error)
            else:
                raise AssertionError("pack alone reused disc audio")


def test_hybrid_preserves_motor_under_both_petrol_bands():
    with tempfile.TemporaryDirectory() as d:
        source = _read(Path(d), FH1, _disc_files())
        source["motor"].alone = False
        source["redline"] = 5800
        pcm = np.sin(np.linspace(0, 2 * np.pi, 512, endpoint=False))
        for name, cut in (("EngineAmbient", 1127), ("Exhaust", 810)):
            loops = [
                es.ForzaLoop(str(r), r, cut if i == 0 else r - 500, r + 500, 0.8, 32000, pcm)
                for i, r in enumerate((1370, 2300, 4000, 5800))
            ]
            source["emissions"][name] = {"ht": name, "bank": name, "loops": loops}
        result = es.build_sound(*_synthetic_bank(), source, namespace=2, reserved=set(), tag="hybrid")
        bank = wb.Bank.parse(result.sbak)
        assert len(bank.media) == 16 and not bank.validate()
        assert result.report["pitch_error"]["detune"] == 0
        for name, rows in es.slot_curves(bank, result.vsvh).items():
            curves = {round(slot.recording): xf for slot, _, xf in rows}
            cut = 1127 if name == "A" else 810
            assert es.curve_at(curves[1370], cut) == 0
            assert es.curve_at(curves[1370], cut + 1) > 0
            assert es.curve_at(curves[3500], cut) > 0
            assert es.curve_at(curves[3500], 3500) > 0 and es.curve_at(curves[4000], 3500) > 0
