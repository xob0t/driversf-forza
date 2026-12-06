"""Data-derived engine sound volume mixing (Part of #571): Wwise v48 dB_96_3
conversion, Bank.set_volume in-place patching, Forza ThreePointCurve + PhysicsCoeff
evaluation and ET-over-HT override, same_structure Sound vs Container volume checks,
independent per-loop peak normalization, Layer vehicle_rpm param=0 RTPC zeroing,
and render_sweep Wwise gain staging. No game data is read.

uv run python -m tests engine_sound_volume     # or every test: uv run python -m tests
"""

from __future__ import annotations

import math
import struct
import tempfile
import wave
from pathlib import Path
from unittest import mock

import numpy as np
from tests.test_discs import FM4, _disc
from tests.test_dlc import _zip
from tests.test_engine_sound_muted import ENGINES, LOD1, _fsb

from dsfforza.convert import engine_sound as es
from dsfforza.formats import forza_audio as fa
from dsfforza.formats import wwise_bank as wb

# --------------------------------------------------------------------------- synthetic v48 bank


def _wem(samples: np.ndarray, rate: int = es.RATE) -> bytes:
    """Minimal valid RIFF/WAVE Wwise IMA ADPCM .wem."""
    pcm16 = np.clip(np.round(samples * 32767), -32768, 32767).astype(int).tolist()
    adpcm = wb.encode_ima(pcm16)
    avg_bytes = rate * wb.BLOCK // wb.BLOCK_SAMPLES
    fmt = struct.pack("<HHIIHH", 2, 1, rate, avg_bytes, wb.BLOCK, 4)
    return wb.Wem(fmt, [(b"fmt ", fmt), (b"data", adpcm)]).build()


def _pack_rtpcs(rtpcs: list[tuple[int, int, int, list[tuple[float, float, int]]]]) -> bytes:
    """Pack v48 RTPC table: list of (rtpc_id, param, scaling, points)."""
    out = bytearray(struct.pack("<H", len(rtpcs)))
    for idx, (rid, param, scaling, pts) in enumerate(rtpcs):
        out += struct.pack("<IBIIIBH", 0, 0, rid, param, 100 + idx, scaling, len(pts))
        for x, y, interp in pts:
            out += struct.pack("<ffI", x, y, interp)
    return bytes(out)


def _pack_node_base(
    *,
    bus: int = 0,
    parent: int = 0,
    volume: float = 0.0,
    rtpcs: list[tuple[int, int, int, list[tuple[float, float, int]]]] = (),
) -> bytes:
    out = bytearray()
    out += struct.pack("<BB", 0, 0)  # _fx: override=0, nfx=0
    out += struct.pack("<II", bus, parent)
    out += struct.pack("<BBBb", 0, 0, 0, 0)
    out += struct.pack("<12f", volume, *([0.0] * 11))
    out += struct.pack("<I", 0)
    out += struct.pack("<B", 0)  # _positioning: override=0
    out += bytes(7)  # AdvSettingsParams
    out += struct.pack("<B", 0)
    out += struct.pack("<H", 0)  # 0 states
    out += _pack_rtpcs(list(rtpcs))
    return bytes(out)


def _pack_sound(
    *,
    media_id: int,
    bank_id: int,
    parent: int,
    volume: float,
    rpm: float,
) -> bytes:
    pitch_pts = [(x, es.cents(x, rpm), 4) for x in (0, 500, 1000, 2000, 3000, 4500, 6000, 9000, 12000)]
    out = bytearray()
    out += struct.pack("<IIII", 0x00020001, 0, media_id, bank_id)
    out += struct.pack("<II", 0, 0)  # offset, size (patched on Bank.build)
    out += struct.pack("<B", 0)
    out += _pack_node_base(parent=parent, volume=volume, rtpcs=[(es.RPM, 2, 0, pitch_pts)])
    out += struct.pack("<hhh", 0, 0, 0)  # loop=0
    return bytes(out)


def _pack_layer_container(
    *,
    bus: int,
    parent: int,
    volume: float,
    children: list[int],
    layer_id: int,
    layer_rtpcs: list[tuple[int, int, int, list[tuple[float, float, int]]]],
    assocs: list[tuple[int, list[tuple[float, float, int]]]],
) -> bytes:
    out = bytearray(_pack_node_base(bus=bus, parent=parent, volume=volume))
    out += struct.pack("<I", len(children)) + b"".join(struct.pack("<I", c) for c in children)
    out += struct.pack("<I", 1)  # 1 layer
    out += struct.pack("<I", layer_id)
    out += _pack_rtpcs(layer_rtpcs)
    out += struct.pack("<If", es.RPM, 0.0)
    out += struct.pack("<I", len(assocs))
    for child, pts in assocs:
        out += struct.pack("<II", child, len(pts))
        for x, y, interp in pts:
            out += struct.pack("<ffI", x, y, interp)
    return bytes(out)


def _pack_action_play(target: int, bank_id: int) -> bytes:
    return struct.pack("<IIiiiII", 0x04011, target, 0, 0, 0, 0, bank_id)


def _pack_event(actions: list[int]) -> bytes:
    return struct.pack("<I", len(actions)) + b"".join(struct.pack("<I", a) for a in actions)


def _synthetic_bank(
    *,
    anc_vol_a: float = -2.0,
    anc_vol_b: float = -3.0,
    snd_vols_a: tuple[float, ...] = (-3.0, 0.0, 0.0, 0.0),
    snd_vols_b: tuple[float, ...] = (-7.0, 0.0, 0.0, 0.0),
    layer_rtpc_a: list[tuple[float, float, int]] | None = None,
    layer_rtpc_b: list[tuple[float, float, int]] | None = None,
    rpms: tuple[float, ...] = (900.0, 2200.0, 4200.0, 6000.0),
    wav_amp_a: float = 0.4,
    wav_amp_b: float = 0.4,
) -> tuple[bytes, bytes]:
    """Minimal valid v48 template bank + VSVH with two 4-slot sets on Player Exterior buses."""
    bank_id = 0x10000001
    t = np.arange(512) / es.RATE
    sine = np.sin(2 * np.pi * 125.0 * t)
    media: list[list] = []
    objects: list[wb.HircObject] = []

    if layer_rtpc_a is None:
        layer_rtpc_a = [(0.0, -19.81, 4), (3500.0, -9.96, 4), (6000.0, 0.0, 4)]
    if layer_rtpc_b is None:
        layer_rtpc_b = [(0.0, 0.0, 4), (6000.0, 0.0, 4)]

    set_specs = [
        ("A", 0x043E8270, 0x2001, 0x3001, 0x4001, 0x5001, 0x6001, anc_vol_a, snd_vols_a, layer_rtpc_a, wav_amp_a),
        ("B", 0x3168B708, 0x2002, 0x3002, 0x4002, 0x5002, 0x7001, anc_vol_b, snd_vols_b, layer_rtpc_b, wav_amp_b),
    ]
    ev_ids = {}
    for sname, bus, ev_id, act_id, lay_obj_id, lay_id, base_id, anc_v, s_vols, l_rtpc, w_amp in set_specs:
        ev_ids[sname] = ev_id
        children, assocs = [], []
        for k, (r, sv) in enumerate(zip(rpms, s_vols)):
            mid = base_id + 0x100 + k
            sid = base_id + k
            media.append([mid, _wem(sine * w_amp)])
            objects.append(
                wb.HircObject(2, sid, _pack_sound(media_id=mid, bank_id=bank_id, parent=lay_obj_id, volume=sv, rpm=r))
            )
            children.append(sid)
            if k == 0:
                xf = [(0.0, 255.0, 4), (r, 255.0, 4), (rpms[1], 0.0, 4)]
            elif k == len(rpms) - 1:
                xf = [(0.0, 0.0, 4), (rpms[-2], 0.0, 4), (r, 255.0, 4), (12000.0, 255.0, 4)]
            else:
                xf = [(0.0, 0.0, 4), (rpms[k - 1], 0.0, 4), (r, 255.0, 4), (rpms[k + 1], 0.0, 4)]
            assocs.append((sid, xf))
        objects.append(
            wb.HircObject(
                9,
                lay_obj_id,
                _pack_layer_container(
                    bus=bus,
                    parent=0,
                    volume=anc_v,
                    children=children,
                    layer_id=lay_id,
                    layer_rtpcs=[(es.RPM, 0, 2, l_rtpc)],
                    assocs=assocs,
                ),
            )
        )
        objects.append(wb.HircObject(3, act_id, _pack_action_play(lay_obj_id, bank_id)))
        objects.append(wb.HircObject(4, ev_id, _pack_event([act_id])))

    bkhd = struct.pack("<IIII", wb.VERSION, bank_id, 0, 0)
    stid_name = b"test_bank"
    stid = struct.pack("<IIIB", 1, 1, bank_id, len(stid_name)) + stid_name
    bank = wb.Bank([["BKHD", bkhd], ["DIDX", b""], ["DATA", b""], ["HIRC", b""], ["STID", stid]], media, objects)
    bank.reparse()
    raw = bank.build()
    # Confirm our synthetic bank parses and rebuilds byte-identically
    assert wb.Bank.parse(raw).build() == raw

    vsvh = bytearray(es.VSVH_SIZE)
    struct.pack_into("<I", vsvh, 0x00, 227)
    struct.pack_into("<I", vsvh, 0x04, ev_ids["A"])
    struct.pack_into("<I", vsvh, 0x0C, ev_ids["B"])
    struct.pack_into("<II", vsvh, 0x94, int(rpms[0]), int(rpms[-1]))
    return raw, bytes(vsvh)


# --------------------------------------------------------------------------- tests


def test_db963_matches_driver_exe_values_and_roundtrips():
    # Confirmed-static values from Driver.exe 0x00c85800 (AkCurveScaling_dB_96_3)
    cases = [
        (0.0, 0.0, 1e-9),
        (-19.81, -2.0, 0.01),
        (-48.04, -6.0, 0.01),
        (42.15, 5.0, 0.01),
        (-62.13, -9.0, 0.01),
        (-90.22, -24.0, 0.02),
        (-96.3, -96.3, 1e-9),
        (96.3, 96.3, 1e-9),
        (-120.0, -96.3, 1e-9),
        (120.0, 96.3, 1e-9),
    ]
    for y, expected_db, tol in cases:
        got = wb.db963_to_db(y)
        assert abs(got - expected_db) <= tol, f"db963_to_db({y}) = {got}, expected {expected_db}"

    for db in (-96.3, -40.0, -24.0, -9.0, -6.0, -2.0, -0.1, 0.0, 0.1, 5.0, 12.0, 96.3):
        y = wb.db_to_db963(db)
        back = wb.db963_to_db(y)
        assert abs(back - db) < 1e-6, f"round-trip failed for {db}: y={y}, back={back}"
    assert wb.db_to_db963(-200.0) == -96.3
    assert wb.db_to_db963(200.0) == 96.3


def test_bank_set_volume_preserves_size_and_roundtrips():
    sbak, _vsvh = _synthetic_bank()
    bank = wb.Bank.parse(sbak)
    snd = next(o for o in bank.objects if o.type == 2)
    orig_len = len(snd.body)
    orig_bank_len = len(sbak)

    for target in (-12.3, 0.0, 3.5, -96.3):
        bank.set_volume(snd, target)
        assert len(snd.body) == orig_len
        assert abs(snd.info["volume"] - target) < 1e-5
        rebuilt = bank.build()
        assert len(rebuilt) == orig_bank_len
        parsed = wb.Bank.parse(rebuilt)
        assert not parsed.validate()
        parsed_snd = parsed.by_id()[snd.id]
        assert abs(parsed_snd.info["volume"] - target) < 1e-5


def test_forza_eval_volume_curve_clamping_and_negtq_sign():
    # FH1 default.xex 0x82bad588: x = c_rpm*rpm + c_thr*thr + c_pos*posTq - c_neg*negTq
    curve = fa.VolumeCurve(
        c_rpm=0.4,
        c_thr=0.6,
        c_pos_tq=0.5,
        c_neg_tq=0.5,
        x0=0.2,
        y0=0.3,
        x1=0.6,
        y1=0.7,
        x2=1.0,
        y2=0.9,
    )
    # Clamping below x0 and above x2
    assert abs(fa.eval_volume_curve(curve, 0.0, 0.0) - 0.3) < 1e-9  # x=0.0 <= 0.2
    assert abs(fa.eval_volume_curve(curve, 1.0, 1.0, pos_tq=0.5) - 0.9) < 1e-9  # x=1.25 >= 1.0
    # Segment 1: x = 0.4*1.0 + 0.6*0.0 = 0.4 -> halfway between (0.2, 0.3) and (0.6, 0.7) -> 0.5
    assert abs(fa.eval_volume_curve(curve, 1.0, 0.0) - 0.5) < 1e-9
    # Segment 2: x = 0.4*0.5 + 0.6*1.0 = 0.8 -> halfway between (0.6, 0.7) and (1.0, 0.9) -> 0.8
    assert abs(fa.eval_volume_curve(curve, 0.5, 1.0) - 0.8) < 1e-9
    # NegTorque has a MINUS sign: x = 0.4*1.0 + 0.6*1.0 - 0.5*0.8 = 0.6 -> y1 = 0.7
    assert abs(fa.eval_volume_curve(curve, 1.0, 1.0, neg_tq=0.8) - 0.7) < 1e-9
    # PosTorque has a PLUS sign: x = 0.4*0.0 + 0.6*0.0 + 0.5*0.8 = 0.4 -> 0.5
    assert abs(fa.eval_volume_curve(curve, 0.0, 0.0, pos_tq=0.8) - 0.5) < 1e-9
    # Identity default
    assert fa.IDENTITY_VOLUME_CURVE.eval(0.0, 0.0) == 1.0
    assert fa.IDENTITY_VOLUME_CURVE.eval(1.0, 1.0) == 1.0


def test_forza_et_harmonic_tunings_overrides_ht_dsp_and_falls_back_cleanly():
    def _curve_xml(rpm_c: float, thr_c: float, y0: float, y1: float, y2: float) -> str:
        return (
            f'<PhysicsCoeff RPM="{rpm_c}" Throttle="{thr_c}" PosTorque="0" NegTorque="0"/>'
            f'<ThreePointCurve x0="0" y0="{y0}" x1="0.5" y1="{y1}" x2="1" y2="{y2}"/>'
        )

    et_with_htun = (
        "<EngineTuning>"
        '<EngineSettings audio_rpm_idle="800" audio_rpm_redline="7000"/>'
        f"<GlobalCarVolume>{_curve_xml(0, 1, 0.5, 0.75, 1.0)}</GlobalCarVolume>"
        "<HarmonicTunings>"
        f"<EmissionGroup1><Volume><Gain>{_curve_xml(0, 1, 0.25, 0.5, 0.75)}</Gain></Volume></EmissionGroup1>"
        f"<EmissionGroup2><Volume><Gain>{_curve_xml(0, 1, 0.3, 0.6, 0.9)}</Gain></Volume></EmissionGroup2>"
        "</HarmonicTunings>"
        '<EngineAmbient><Upgrade L0="A_HT.xml"/></EngineAmbient>'
        '<Exhaust><Upgrade L0="B_HT.xml"/></Exhaust>'
        "</EngineTuning>"
    ).encode()

    et_without_htun = (
        b"<EngineTuning>"
        b'<EngineSettings audio_rpm_idle="800" audio_rpm_redline="7000"/>'
        b'<EngineAmbient><Upgrade L0="A_HT.xml"/></EngineAmbient>'
        b'<Exhaust><Upgrade L0="NoDsp_HT.xml"/></Exhaust>'
        b"</EngineTuning>"
    )

    ht_a = (
        '<Soundbank name="A.fsb">'
        f"<DSP><Volume><Gain>{_curve_xml(0, 1, 0.4, 0.6, 0.8)}</Gain></Volume></DSP>"
        '<EngineAmbient><Loop wavebankindex="0" rpm_min="500" rpm_sample="1000" rpm_max="3000" volume="0.8"/></EngineAmbient>'
        "</Soundbank>"
    ).encode()
    ht_b = (
        b'<Soundbank name="B.fsb">'
        b'<ExhaustL><Loop wavebankindex="0" rpm_min="500" rpm_sample="1000" rpm_max="3000" volume="0.8"/></ExhaustL>'
        b"</Soundbank>"
    )

    def _fake_decode(_fsb_path: Path, fsb, folder: Path, _vgm: Path) -> list[Path]:
        folder.mkdir(parents=True, exist_ok=True)
        out = []
        for s in fsb.subsongs:
            path = folder / f"{s.index:02d}_{s.name}.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(s.rate)
                w.writeframes(struct.pack(f"<{s.samples}h", *([2000] * s.samples)))
            out.append(path)
        return out

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        disc = _disc(
            root / "fm4 disc 1.iso",
            FM4,
            1,
            2,
            files={
                f"{ENGINES}/enginetuning.zip": _zip(
                    {"CAR_A_00_ET.xml": et_with_htun, "CAR_B_00_ET.xml": et_without_htun}
                ),
                f"{ENGINES}/harmonictuning.zip": _zip({"A_HT.xml": ht_a, "B_HT.xml": ht_b, "NoDsp_HT.xml": ht_b}),
                f"{LOD1}/A.fsb": _fsb(["L0"]),
                f"{LOD1}/B.fsb": _fsb(["E0"]),
            },
        )
        with (
            mock.patch.object(es, "_decoded", _fake_decode),
            mock.patch.object(fa, "vgmstream_path", lambda _given: Path("vgmstream-cli.exe")),
        ):
            f_et = es.forza_engine("CAR_A_00", "fm4", [disc], root / "cache")
            f_ht = es.forza_engine("CAR_B_00", "fm4", [disc], root / "cache")

        # ET HarmonicTunings overrides HT DSP (0.25 at thr=0 vs HT's 0.4)
        assert f_et["emissions"]["EngineAmbient"]["dsp_source"] == "ET:EmissionGroup1"
        assert abs(f_et["emissions"]["EngineAmbient"]["dsp_volume"].eval(0.0, 0.0) - 0.25) < 1e-6
        assert abs(f_et["emissions"]["Exhaust"]["dsp_volume"].eval(0.0, 1.0) - 0.9) < 1e-6
        assert abs(f_et["global_volume"].eval(0.0, 0.0) - 0.5) < 1e-6

        # Without ET HarmonicTunings: falls back to HT DSP (0.4), or identity (1.0) if HT lacks DSP
        assert f_ht["emissions"]["EngineAmbient"]["dsp_source"] == "HT:DSP"
        assert abs(f_ht["emissions"]["EngineAmbient"]["dsp_volume"].eval(0.0, 0.0) - 0.4) < 1e-6
        assert f_ht["emissions"]["Exhaust"]["dsp_source"] == "identity"
        assert abs(f_ht["emissions"]["Exhaust"]["dsp_volume"].eval(0.0, 0.0) - 1.0) < 1e-6
        assert abs(f_ht["global_volume"].eval(0.0, 0.0) - 1.0) < 1e-6


def test_same_structure_allows_sound_volume_but_catches_container_volume():
    sbak, _vsvh = _synthetic_bank()
    host = wb.Bank.parse(sbak)
    mapping = {o.id: o.id for o in host.objects}
    mapping |= {m: m for m, _ in host.media}

    # Changing a Sound's volume passes same_structure
    mod_snd = wb.Bank.parse(sbak)
    snd = next(o for o in mod_snd.objects if o.type == 2)
    mod_snd.set_volume(snd, 2.5)
    assert es.same_structure(host, wb.Bank.parse(mod_snd.build()), mapping, host.bank_id) == []

    # Changing a Layer container's volume MUST be caught by same_structure
    mod_lay = wb.Bank.parse(sbak)
    lay = next(o for o in mod_lay.objects if o.type == 9)
    mod_lay.set_volume(lay, -8.0)
    problems = es.same_structure(host, wb.Bank.parse(mod_lay.build()), mapping, host.bank_id)
    assert problems and "Layer" in problems[0], problems


def test_build_sound_peak_normalizes_independently_and_zeroes_layer_rtpc():
    sbak, vsvh = _synthetic_bank(anc_vol_a=-2.0, anc_vol_b=-3.0)
    t = np.arange(1024) / es.RATE
    sine = np.sin(2 * np.pi * 125.0 * t)
    # Loop 0 has a short high-amplitude burst (high crest factor, peak=1.0, low RMS) that used
    # to peak-crush the entire set; loops 1..3 are quiet steady sines (amplitude 0.1).
    spiky = sine * 0.05
    spiky[10:26] = np.sin(np.linspace(0, np.pi, 16))
    steady = sine * 0.1

    rpms = [900, 2200, 4200, 6000]
    loops_a = [
        es.ForzaLoop("A0", rpms[0], 500, 1500, 0.5, es.RATE, spiky),
        *[es.ForzaLoop(f"A{k}", rpms[k], rpms[k] - 500, rpms[k] + 500, 0.8, es.RATE, steady) for k in range(1, 4)],
    ]
    loops_b = [
        es.ForzaLoop(f"B{k}", rpms[k], rpms[k] - 500, rpms[k] + 500, 0.8, es.RATE, steady * 1.5) for k in range(4)
    ]
    dsp_a = fa.VolumeCurve(c_thr=1.0, x0=0.0, y0=0.4, x1=0.5, y1=0.7, x2=1.0, y2=1.0)
    dsp_b = fa.VolumeCurve(c_thr=1.0, x0=0.0, y0=0.5, x1=0.5, y1=0.75, x2=1.0, y2=1.0)
    gcv = fa.VolumeCurve(c_thr=1.0, x0=0.0, y0=0.7, x1=0.5, y1=0.85, x2=1.0, y2=1.0)
    forza = {
        "idle": 900.0,
        "redline": 6000.0,
        "et": "test_ET.xml",
        "global_volume": gcv,
        "emissions": {
            "EngineAmbient": {
                "ht": "A_HT.xml",
                "bank": "A.fsb",
                "loops": loops_a,
                "dsp_volume": dsp_a,
                "dsp_source": "ET:EmissionGroup1",
            },
            "Exhaust": {
                "ht": "B_HT.xml",
                "bank": "B.fsb",
                "loops": loops_b,
                "dsp_volume": dsp_b,
                "dsp_source": "ET:EmissionGroup2",
            },
        },
        "missing": {},
    }

    built = es.build_sound(sbak, vsvh, forza, namespace=1, reserved=set(), tag="test")
    new_bank = wb.Bank.parse(built.sbak)

    # 1. Every loop WAV is independently peak-normalized near PEAK_TARGET (0.97), no set-wide crushing
    for name, pcm in built.decoded:
        pk = float(np.abs(pcm).max())
        assert 0.90 <= pk <= 1.0, f"{name}: peak {pk:.3f} not peak-normalized near {es.PEAK_TARGET}"

    # 2. Every Layer vehicle_rpm param=0 RTPC has y == 0.0 at every point (count & interp preserved)
    zeroed_curves = 0
    for o in new_bank.objects:
        for lay in o.info.get("layers", []):
            for rt in lay["rtpcs"]:
                if rt["rtpc"] == es.RPM and rt["param"] == 0:
                    zeroed_curves += 1
                    assert all(y == 0.0 for _x, y, _i in rt["points"]), rt["points"]
    assert zeroed_curves == 2
    assert built.report["curves"]["layer_vol_zeroed"] == 2

    # 3. Effective output encodes idle attenuation (slot 0 quieter than slot 3 on both sets);
    # on Set B (equal crest factor across slots), Sound.volume itself is lower at idle than redline.
    effs_a = [row["effective_db"] for row in built.report["sets"]["A"]["loops"]]
    vols_b = [row["sound_volume_db"] for row in built.report["sets"]["B"]["loops"]]
    assert effs_a[0] < effs_a[-1] - 6.0, f"idle A effective level should be quieter than redline A: {effs_a}"
    assert vols_b[0] < vols_b[-1] - 4.0, f"idle B Sound.volume should be quieter than redline B: {vols_b}"
    # Every slot's total effective gain (v_sound + anc_vol) stays <= 0.0 dB
    for sname, anc in (("A", -2.0), ("B", -3.0)):
        for row in built.report["sets"][sname]["loops"]:
            assert row["sound_volume_db"] + anc <= 0.05, (sname, row)

    # 4. Joint A+B upper-half effective power matches template's upper-half A+B effective power
    tpl_bank = wb.Bank.parse(sbak)
    tpl_objs = tpl_bank.by_id()
    tpl_wavs = {m: wb.Wem.parse(w).pcm_arrays()[0].astype(np.float64) / 32768 for m, w in tpl_bank.media}
    tpl_sets = es.loop_sets(tpl_bank, vsvh)
    tpl_upper = sum(
        sum(10.0 ** (es.slot_mix_info(tpl_bank, s, es.rms(tpl_wavs[s.media]), tpl_objs)[1] / 10.0) for s in slots[2:])
        / 2
        for slots in tpl_sets.values()
    )
    new_upper = sum(
        sum(10.0 ** (row["effective_db"] / 10.0) for row in built.report["sets"][sname]["loops"][2:]) / 2
        for sname in ("A", "B")
    )
    assert abs(10.0 * math.log10(new_upper / tpl_upper)) < 0.25


def test_render_sweep_applies_sound_volume_ancestors_rtpc_and_ceiling():
    # Template with -6 dB Sound.volume + -3 dB ancestor = -9 dB vs 0 dB Sound.volume + -3 dB ancestor = -3 dB
    sbak_loud, vsvh = _synthetic_bank(
        anc_vol_a=-3.0,
        anc_vol_b=-3.0,
        snd_vols_a=(0.0, 0.0, 0.0, 0.0),
        snd_vols_b=(0.0, 0.0, 0.0, 0.0),
        layer_rtpc_a=[(0.0, 0.0, 4), (6000.0, 0.0, 4)],
        layer_rtpc_b=[(0.0, 0.0, 4), (6000.0, 0.0, 4)],
        wav_amp_a=0.1,
        wav_amp_b=0.1,
    )
    sbak_quiet, _ = _synthetic_bank(
        anc_vol_a=-3.0,
        anc_vol_b=-3.0,
        snd_vols_a=(-6.0, -6.0, -6.0, -6.0),
        snd_vols_b=(-6.0, -6.0, -6.0, -6.0),
        layer_rtpc_a=[(0.0, 0.0, 4), (6000.0, 0.0, 4)],
        layer_rtpc_b=[(0.0, 0.0, 4), (6000.0, 0.0, 4)],
        wav_amp_a=0.1,
        wav_amp_b=0.1,
    )
    # Positive +10 dB Sound.volume + -3 dB ancestor = +7 dB, clamped to 0.0 dB ceiling (+3 dB above loud's -3 dB)
    sbak_ceiled, _ = _synthetic_bank(
        anc_vol_a=-3.0,
        anc_vol_b=-3.0,
        snd_vols_a=(10.0, 10.0, 10.0, 10.0),
        snd_vols_b=(10.0, 10.0, 10.0, 10.0),
        layer_rtpc_a=[(0.0, 0.0, 4), (6000.0, 0.0, 4)],
        layer_rtpc_b=[(0.0, 0.0, 4), (6000.0, 0.0, 4)],
        wav_amp_a=0.1,
        wav_amp_b=0.1,
    )
    # Layer RTPC -48.04 (dB_96_3 = -6.0 dB) should match -6 dB Sound.volume
    sbak_rtpc, _ = _synthetic_bank(
        anc_vol_a=-3.0,
        anc_vol_b=-3.0,
        snd_vols_a=(0.0, 0.0, 0.0, 0.0),
        snd_vols_b=(0.0, 0.0, 0.0, 0.0),
        layer_rtpc_a=[(0.0, -48.04, 4), (6000.0, -48.04, 4)],
        layer_rtpc_b=[(0.0, -48.04, 4), (6000.0, -48.04, 4)],
        wav_amp_a=0.1,
        wav_amp_b=0.1,
    )
    sec = (0.1, 0.2, 0.1, 0.2, 0.1)
    r_loud = es.rms(es.render_sweep(wb.Bank.parse(sbak_loud), vsvh, seconds=sec))
    r_quiet = es.rms(es.render_sweep(wb.Bank.parse(sbak_quiet), vsvh, seconds=sec))
    r_ceiled = es.rms(es.render_sweep(wb.Bank.parse(sbak_ceiled), vsvh, seconds=sec))
    r_rtpc = es.rms(es.render_sweep(wb.Bank.parse(sbak_rtpc), vsvh, seconds=sec))

    assert abs(20.0 * math.log10(r_quiet / r_loud) - (-6.0)) < 0.05
    assert abs(20.0 * math.log10(r_rtpc / r_loud) - (-6.0)) < 0.05
    assert abs(20.0 * math.log10(r_ceiled / r_loud) - 3.0) < 0.05


def test_build_sound_same_emission_on_both_sets_and_zero_idle_dsp_gain():
    # Mirrors BUG_VeyronSS_11 (same emission on A and B) and EngineIntake with y0=0.0 at idle
    sbak, vsvh = _synthetic_bank(anc_vol_a=-2.0, anc_vol_b=-2.0)
    t = np.arange(1024) / es.RATE
    steady = np.sin(2 * np.pi * 125.0 * t) * 0.2
    rpms = [900, 2200, 4200, 6000]
    loops = [es.ForzaLoop(f"L{k}", rpms[k], rpms[k] - 500, rpms[k] + 500, 0.8, es.RATE, steady) for k in range(4)]
    dsp_zero_idle = fa.VolumeCurve(c_thr=1.0, x0=0.0, y0=0.0, x1=0.5, y1=0.5, x2=1.0, y2=1.0)
    forza = {
        "idle": 900.0,
        "redline": 6000.0,
        "et": "test_ET.xml",
        "global_volume": fa.IDENTITY_VOLUME_CURVE,
        "emissions": {
            "EngineAmbient": {
                "ht": "A_HT.xml",
                "bank": "A.fsb",
                "loops": loops,
                "dsp_volume": dsp_zero_idle,
                "dsp_source": "ET:EmissionGroup1",
            },
        },
        "missing": {"Exhaust": "NA"},
    }
    built = es.build_sound(sbak, vsvh, forza, namespace=2, reserved=set(), tag="test")
    assert built.report["sets"]["A"]["emission"] == "EngineAmbient"
    assert built.report["sets"]["B"]["emission"] == "EngineAmbient"
    # Slot 0 has dsp_gain=0.0 -> Sound.volume floors cleanly at -96.3 dB without math domain errors
    assert built.report["sets"]["A"]["loops"][0]["sound_volume_db"] == -96.3
    assert built.report["sets"]["B"]["loops"][0]["sound_volume_db"] == -96.3
    # Upper-half A and B have identical effective levels and combined power matches template (not +3 dB)
    for k in (2, 3):
        ea = built.report["sets"]["A"]["loops"][k]["effective_db"]
        eb = built.report["sets"]["B"]["loops"][k]["effective_db"]
        assert abs(ea - eb) < 0.05
    tpl_bank = wb.Bank.parse(sbak)
    tpl_objs = tpl_bank.by_id()
    tpl_wavs = {m: wb.Wem.parse(w).pcm_arrays()[0].astype(np.float64) / 32768 for m, w in tpl_bank.media}
    tpl_sets = es.loop_sets(tpl_bank, vsvh)
    tpl_upper = sum(
        sum(10.0 ** (es.slot_mix_info(tpl_bank, s, es.rms(tpl_wavs[s.media]), tpl_objs)[1] / 10.0) for s in slots[2:])
        / 2
        for slots in tpl_sets.values()
    )
    new_upper = sum(
        sum(10.0 ** (row["effective_db"] / 10.0) for row in built.report["sets"][sname]["loops"][2:]) / 2
        for sname in ("A", "B")
    )
    assert abs(10.0 * math.log10(new_upper / tpl_upper)) < 0.25
