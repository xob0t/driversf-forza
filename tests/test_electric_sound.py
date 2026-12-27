"""Synthetic FEV1, XDVDFS and v48 banks. No game files are needed."""

import math
import sqlite3
import struct
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from tests.test_discs import FH1, FM4, _disc, _zip
from tests.test_dlc import _live
from tests.test_engine_sound_muted import ENGINES, LOD1, _fake_decode, _fsb, _ht
from tests.test_engine_sound_volume import _synthetic_bank

from dsfforza.convert import electric_sound
from dsfforza.convert import engine_sound as es
from dsfforza.formats import forza_audio as fa
from dsfforza.formats import wwise_bank as wb

MOTOR = "Media/audio/cars/ElectricMotor"


def _event():
    data = bytearray(3191)
    data[:8] = b"FEV1\0\0@\0"
    data[0x5DD:0x5E9] = b"ElectricRPM\0"
    struct.pack_into("<f", data, 0x5F1, 16000.0)
    for at in (0x161, 0x1DD, 0x3CF, 0x581):
        struct.pack_into("<f", data, at, 1)
    struct.pack_into("<I", data, 0x66B, 6)
    for i, level in enumerate((0.5, 0.25, 1.0, 0.75, 0.625, 0.125)):
        struct.pack_into("<f", data, 0x67F + i * 70, level)
    struct.pack_into("<I", data, 0x813, 8)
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
            struct.pack_into("<f", data, base + 58 * i + 38, 1)
            names[index] = f"Lane{lane}_{rpm}_sample"
            name = f"wav/{names[index]}.wav".encode() + b"\0"
            prop = (0, 1, 2, 3, 4, 5, 2, 3)[definition]
            entry = struct.pack("<I2s4I", 2, b"x", prop, 1, 0, 100)
            entry += struct.pack("<I", len(name)) + name + struct.pack("<I15sII", 15, b"ElectricEngine", index, 1)
            data[pos : pos + len(entry)] = entry
            pos += len(entry)
    return bytes(data), _fsb(names)


def _disc_files(*, harmonic_gain=0):
    fev, fsb = _event()
    et = b'<EngineSettings audio_rpm_idle="0" audio_rpm_redline="13999" num_cylinders="0"/>'
    et += b'<VolumeAdjustments ElectricMotorVolume="0.35"/>'
    et += f'<GlobalCarVolume><PhysicsCoeff/><ThreePointCurve x1="0" x2="0" y0="{harmonic_gain}" y1="0" y2="0"/></GlobalCarVolume>'.encode()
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
        assert [v.gain for v in motor.layers["B"]] == [0.5, 0.25, 1.0, 0.75]
        assert [v.gain for v in motor.layers["A"]] == [0.625, 0.125, 1.0, 0.75]
        sbak, vsvh = _synthetic_bank()
        result = es.build_sound(
            sbak, vsvh, source, namespace=1, reserved=set(), tag="electric", bank_name="dsfforza_fh1_TST_EV_11"
        )
        bank = wb.Bank.parse(result.sbak)
        assert not bank.validate() and not es.lint_bank(bank, result.vsvh)
        # Driver.exe FUN_00552920 / FUN_00554230 disable RPM mapping when VSVH+94 == 0.
        assert struct.unpack_from("<II", result.vsvh, 0x94) == (1, 13999)
        assert result.report["vsvh_rpm_range"] == [1, 13999]
        assert len(bank.media) == 8
        assert electric_sound.has_motor_layers(bank, es.loop_sets(bank, result.vsvh))
        original = wb.Bank.parse(sbak)
        assert not electric_sound.has_motor_layers(original, es.loop_sets(original, vsvh))
        assert result.report["pitch_error"]["detune"] == 0
        for rows in es.slot_curves(bank, result.vsvh).values():
            assert [round(slot.recording) for slot, _, _ in rows] == [3500, 5500, 9500, 12500]
            assert rows[0][2][0] == (1.0, 0.0, 4)
            assert all(es.curve_at(xf, 0) == 0 for _, _, xf in rows)
            assert all(es.curve_at(xf, 1) == 0 for _, _, xf in rows)
            assert all(any(es.curve_at(xf, x) > 0 for _, _, xf in rows) for x in range(2, 14000, 100))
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


def test_fh1_requires_matching_fm4_tuning():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        files = _disc_files()
        source = _read(root, FH1, files)
        assert source["motor"].alone
        # An all-NA ET with zero idle/cylinders and positive motor gain
        # alone does not match the FM4 source when harmonic gain differs.
        assert "motor" not in _read(root, FH1, _disc_files(harmonic_gain=1))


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
            pack.unlink()
            disc.unlink()
            cached = es.forza_engine("TST_EV_11", "fm4", [], cache, package=pack)
            assert cached["motor"] == source["motor"]
            assert cached["emissions"].keys() == source["emissions"].keys()


def test_pack_without_discs_or_tuning_cache_cannot_supply_motor():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        pack = root / "test.pack"
        pack.write_bytes(_live({"Media/DLCZips/1.zip": _zip({"media/db/patch/1_merge.slt": _config(8)})}, "Hybrid"))
        try:
            es.forza_engine("TST_EV_11", "fm4", [], root / "cache", package=pack)
        except LookupError as error:
            assert "no FM4 disc" in str(error)
        else:
            raise AssertionError("pack alone reused disc audio")


def _hybrid(root):
    source = _read(root, FH1, _disc_files())
    source["motor"].alone = False
    source["redline"] = 5800
    source["global_volume"] = fa.VolumeCurve(y0=0.5, y1=0.6, y2=0.7, c_rpm=1)
    pcm = np.sin(np.linspace(0, 2 * np.pi, 512, endpoint=False))
    for name, cut in (("EngineAmbient", 1127), ("Exhaust", 810)):
        loops = [
            es.ForzaLoop(str(r), r, cut if i == 0 else r - 500, r + 500, 0.8, 32000, pcm)
            for i, r in enumerate((1370, 2300, 4000, 5800))
        ]
        source["emissions"][name] = {"ht": name, "bank": name, "loops": loops}
    return source


def test_hybrid_preserves_motor_under_both_petrol_bands():
    with tempfile.TemporaryDirectory() as d:
        source = _hybrid(Path(d))
        result = es.build_sound(*_synthetic_bank(), source, namespace=2, reserved=set(), tag="hybrid")
        bank = wb.Bank.parse(result.sbak)
        assert struct.unpack_from("<II", result.vsvh, 0x94) == (1, 5800)
        assert len(bank.media) == 16 and not bank.validate()
        assert result.report["pitch_error"]["detune"] == 0
        for name, rows in es.slot_curves(bank, result.vsvh).items():
            curves = {round(slot.recording): xf for slot, _, xf in rows}
            cut = 1127 if name == "A" else 810
            assert es.curve_at(curves[3500], 1) == 0
            assert es.curve_at(curves[1370], cut) == 0
            assert es.curve_at(curves[1370], cut + 1) > 0
            assert es.curve_at(curves[3500], cut) > 0
            assert es.curve_at(curves[3500], 3500) > 0 and es.curve_at(curves[4000], 3500) > 0


def test_motor_level_references_and_parent_compensation():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        for source in (_read(root, FH1, _disc_files()), _hybrid(root)):
            for a, b in ((0, -5), (-3, 0)):
                template = _synthetic_bank(anc_vol_a=a, anc_vol_b=b)
                result = es.build_sound(*template, source, namespace=3, reserved=set(), tag="mix")
                bank = wb.Bank.parse(result.sbak)
                anchor = result.report.get("anchor_db", 0)
                assert source["motor"].alone == (anchor == 0)
                for name, slots in es.loop_sets(bank, result.vsvh).items():
                    for voice in source["motor"].layers[name]:
                        slot = next(s for s in slots if round(s.recording) == voice.rpm)
                        wav = wb.Wem.parse(dict(bank.media)[slot.media]).pcm_arrays()[0]
                        parent, actual = es.slot_mix_info(bank, slot, es.rms(wav / 32768))
                        assert parent == (a if name == "A" else b)
                        # _fake_decode emits constant int16 1000. Compare the
                        # rebuilt WEM + routing against the original signal.
                        expected = 20 * math.log10(1000 / 32768 * 0.35 * voice.gain) + anchor
                        assert abs(actual - expected) <= 0.055  # 0.1 dB voices and 0.01 dB report


def test_hybrid_checks_petrol_structure_before_adding_motor():
    with tempfile.TemporaryDirectory() as d:
        source = _hybrid(Path(d))
        with (
            mock.patch.object(es, "same_structure", return_value=["changed petrol parent"]),
            mock.patch.object(electric_sound, "install") as install,
        ):
            try:
                es.build_sound(*_synthetic_bank(), source, namespace=1, reserved=set(), tag="hybrid")
            except RuntimeError as error:
                assert "changed petrol parent" in str(error)
            else:
                raise AssertionError("accepted a broken petrol hierarchy")
            install.assert_not_called()


def test_hybrid_anchor_respects_both_engines_headroom():
    recording = electric_sound.Recording(b"", np.zeros(0), 0, -18, -9)
    petrol = {"A": [(0.25, 1, 1)]}
    # The motor has 9 dB of headroom, petrol has 20 log10(2) dB.
    assert es._hybrid_anchor(3, {0: recording}, petrol, {"A": [0.5]}) == 3
    assert es._hybrid_anchor(12, {0: recording}, petrol, {"A": [0.5]}) == 20 * math.log10(2)
    assert es._hybrid_anchor(12, {0: recording}, petrol, {"A": [1.0]}) == 9


def test_lint_rejects_zero_vsvh94_on_motor_bank():
    with tempfile.TemporaryDirectory() as d:
        source = _read(Path(d), FH1, _disc_files())
        result = es.build_sound(
            *_synthetic_bank(), source, namespace=4, reserved=set(), tag="electric", bank_name="dsfforza_fh1_TST_EV_11"
        )
        spool = struct.unpack_from("<I", result.vsvh, 0)[0]

        def _lint(vsvh_bytes: bytes) -> list[tuple[bool, str]]:
            vsrt = SimpleNamespace(
                tag="VSRT",
                children=[
                    SimpleNamespace(tag="VSVH", payload=vsvh_bytes),
                    SimpleNamespace(tag="SBAK", payload=result.sbak),
                ],
            )
            vehc = SimpleNamespace(tag="VEHC", children=[SimpleNamespace(tag="NONR", children=[vsrt])])
            cache = {"index": {spool: 0}, "has_vsrt": {spool: True}, "content": {}, "by_id": {}}
            return es.lint(None, [vehc], spool, cache=cache)

        ok_rows = _lint(result.vsvh)
        assert all(ok for ok, _ in ok_rows), ok_rows

        bad_vsvh = bytearray(result.vsvh)
        struct.pack_into("<I", bad_vsvh, 0x94, 0)
        bad_rows = _lint(bytes(bad_vsvh))
        rpm_checks = [row for row in bad_rows if "VSVH+94/+98" in row[1]]
        assert len(rpm_checks) == 1 and not rpm_checks[0][0]
