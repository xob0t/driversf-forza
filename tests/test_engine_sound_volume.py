"""Data-derived engine sound volume mixing (Part of #571): Wwise v48 dB_96_3
conversion, Bank.set_volume in-place patching, Forza ThreePointCurve + PhysicsCoeff
evaluation and ET-over-HT override, same_structure Sound vs Container volume checks,
independent per-loop peak normalization, Layer vehicle_rpm param=0 RTPC gain,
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


def _driver_weight(kind, t):
    """Scalar reference for 0x00c67b04, independent of the vectorized lookup."""

    def table(fn, x):
        pos = float(np.float32(x)) * 332
        i = min(int(pos), 331)
        a, b = (float(np.float32(fn(k / 332))) for k in (i, i + 1))
        return a + (pos - i) * (b - a)

    def recip(x):
        return table(lambda u: 1 - math.sin((1 - u) * 1.5707963705062866), x)

    if kind == 3:
        return (1 - recip(1 - 2 * t)) / 2 if t < 0.5 else (1 + recip(2 * t - 1)) / 2
    if kind == 5:
        return recip(2 * t) / 2 if t < 0.5 else 1 - recip(2 - 2 * t) / 2
    return {
        0: lambda: 1 - table(lambda u: u**3, 1 - t),
        1: lambda: 1 - recip(1 - t),
        2: lambda: 1 - table(lambda u: u**1.41, 1 - t),
        4: lambda: t,
        6: lambda: table(lambda u: u**1.41, t),
        7: lambda: recip(t),
        8: lambda: table(lambda u: u**3, t),
        9: lambda: 0,
    }[kind]()


def test_rtpc_all_dispatch_entries_and_table_intervals():
    # Every table entry and off-grid samples between them, including both S halves.
    xs = np.linspace(0, 1, 4 * 332 + 1, dtype=np.float32)
    for kind in range(10):
        for a, b in ((0, 255), (255, 0)):
            pts = [(0, a, kind), (1, b, 9)]
            weights = [_driver_weight(kind, float(x)) for x in xs[1:-1]]
            expected = np.array([a, *(a + (b - a) * w for w in weights), b], dtype=np.float32)
            if kind == 4:
                # 0x00c65a15 rounds the product to float before adding a.
                expected = a + (b - a) * xs
            got = es.curve_at_many(pts, xs)
            assert np.array_equal(got, expected), kind
            assert np.all(np.diff(got) * (b - a) >= 0)
            for i in (0, 1, 331, 664, 997, -1):
                assert es.curve_at(pts, xs[i]) == got[i]
    # A sine/reciprocal pair overlaps at equal power, not half amplitude.
    assert es.curve_at([(0, 0, 1), (1, 255, 9)], 0.5) == es.curve_at([(0, 255, 7), (1, 0, 9)], 0.5)


def test_rtpc_uses_lower_knot_and_clamps_at_exact_knots():
    pts = [(1, -2, 9), (2, 7, 4), (4, 21, 8), (6, -3, 9)]
    xs = np.array([7, 6, 5, 4, 3, 2, 1.999, 1, 0])
    assert es.curve_at_many(pts, xs).tolist() == [-3, -3, 18, 21, 14, 7, -2, -2, -2]
    assert np.all(es.curve_at_many(pts[:1], xs) == -2)
    assert es.curve_at_many(pts, np.array([])).size == 0
    # The first matching knot wins even if the next span has zero width.
    assert es.curve_at([(1, 5, 9), (2, 7, 4), (2, 9, 4)], 2) == 7


def test_volume_scaling_uses_second_table_after_interpolation():
    # Floats returned by emulating 1.04's 0x00c65970 with scaling 2, including
    # the two end intervals where analytic dB conversion differs most.
    rt = {"points": [(0, -96.3, 1), (6000, 96.3, 9)], "scaling": 2}
    xs = np.array([0, 1, 1234, 3000, 5999, 6000])
    expected = [-96.3, -91.78985595703125, -3.945456027984619, 4.645298004150391, 96.28905487060547, 96.3]
    assert np.array_equal(es._volume_curve(rt, xs), np.array(expected, dtype=np.float32))


def test_layer_scaling_and_voice_ceiling_in_driver_order():
    # 0x00c65970 with scaling 1 followed by 0x00c758d0, no other mutes.
    fade = es.curve_at_many([(0, 0, 1), (1, 255, 9)], np.array([0, 0.001, 0.5, 1]))
    quiet = np.array([-96.3, -78.20811462402344, -8.822761535644531, -6], dtype=np.float32)
    capped = np.array([-96.3, -77.00599670410156, -3.0103225708007812, 0], dtype=np.float32)
    assert np.array_equal(es._voice_db(-6, fade), quiet)
    assert np.array_equal(es._voice_db(3, fade), capped)


def test_sweep_samples_a_sub_grid_constant_step_without_smearing():
    raw, vsvh = _synthetic_bank(anc_vol_a=-3, layer_rtpc_a=[(0, 0, 4), (6000, 0, 4)])
    bank = wb.Bank.parse(raw)
    slot, pitch, _ = es.slot_curves(bank, vsvh)["A"][0]
    xf = [(900, 0, 9), (901, 255, 9), (902, 0, 9)]

    # One RPM per sample, followed by a hold. The old secondary grid
    # skipped the entire interval. Compare to the same voice without a fade.
    def render(fade):
        with mock.patch.object(es, "slot_curves", return_value={"A": [(slot, pitch, fade)]}):
            return es.render_sweep(bank, vsvh, seconds=(0, 5100 / es.RATE, 0.01, 0.01, 0.01))

    sweep = render(xf)
    full = render(None)
    assert np.flatnonzero(sweep).tolist() == [1]
    assert sweep[1] == full[1]
    # Same -6 dB voice at the emulated Sine midpoint above.
    sine = render([(900, 0, 1), (902, 255, 9)])
    assert math.isclose(20 * math.log10(sine[1] / full[1]), -8.822761535644531 + 6)
    assert bank.build() == raw


def test_silent_bank_has_no_pitch_or_sweep_signal():
    raw, vsvh = _synthetic_bank()
    bank = wb.Bank.parse(raw)
    bank.media.clear()
    assert es.pitch_ranges(bank, vsvh) == {name: {"pitch": None, "pitch_main": None, "loops": []} for name in "AB"}
    assert not es.render_sweep(bank, vsvh, seconds=(0.01,) * 5).any()


def test_preview_interpolation_does_not_change_converted_bank():
    # A nonlinear upper-half volume curve would change the anchor and
    # every Sound.volume if the new evaluator leaked into conversion.
    raw, vsvh = _synthetic_bank(layer_rtpc_a=[(0, -80, 8), (6000, 0, 9)])
    bank = wb.Bank.parse(raw)
    slot = es.loop_sets(bank, vsvh)["A"][2]
    assert es.slot_mix_info(bank, slot, 1)[1] < es.slot_mix_info(bank, slot, 1, template=True)[1]
    pcm = np.sin(2 * np.pi * 125 * np.arange(1024) / es.RATE)
    loops = [es.ForzaLoop(str(r), r, 500, 6500, 0.8, es.RATE, pcm) for r in (900, 2200, 4200, 6000)]
    forza = {
        "idle": 900,
        "redline": 6000,
        "et": "test_ET.xml",
        "emissions": {k: {"ht": "test.xml", "bank": "test.fsb", "loops": loops} for k in ("EngineAmbient", "Exhaust")},
        "missing": {},
    }

    def build():
        return es.build_sound(raw, vsvh, forza, namespace=1, reserved=set(), tag="test")

    def linear(points, xs):
        return es.warp_many([(x, y) for x, y, _ in points], xs)

    with mock.patch.object(es, "curve_at_many", linear):
        before = build()
    after = build()
    assert (before.sbak, before.vsvh) == (after.sbak, after.vsvh)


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


def test_only_nested_layer_rpm_volume_may_resize():
    raw, _ = _synthetic_bank()
    for rid, param, scaling in ((es.RPM, 0, 2), (es.RPM, 2, 2), (es.RPM, 0, 1), (1, 0, 2)):
        host = wb.Bank.parse(raw)
        layer = next(o for o in host.objects if o.type == 9)
        (rt,) = layer.info["layers"][0]["rtpcs"]
        # v48 RTPC header ends in id, param, curve id, scaling, u16 count.
        body = bytearray(layer.body)
        struct.pack_into("<IIIB", body, rt["at"] - 15, rid, param, rt["curve_id"], scaling)
        layer.body = bytes(body)
        host.reparse()
        mapping = {o.id: o.id for o in host.objects} | {m: m for m, _ in host.media}
        new = wb.Bank.parse(host.build())
        obj = new.by_id()[layer.id]
        # More than 255 knots exercises both bytes of the count.
        pts = [(float(i), 0.0, 4) for i in range(257)]
        es._resize_layer_points(obj, [(rt["at"], len(rt["points"]), "<H", pts)])
        new = wb.Bank.parse(new.build())
        assert new.by_id()[layer.id].info["layers"][0]["rtpcs"][0]["points"] == pts
        problems = es.same_structure(host, new, mapping, host.bank_id)
        assert (not problems) == ((rid, param, scaling) == (es.RPM, 0, 2))

    # Even a Sound's ordinary pitch array must keep its original size.
    new = wb.Bank.parse(host.build())
    sound = next(o for o in new.objects if o.type == 2)
    (rt,) = sound.info["rtpcs"]
    es._resize_layer_points(sound, [(rt["at"], len(rt["points"]), "<H", pts)])
    assert es.same_structure(host, wb.Bank.parse(new.build()), mapping, host.bank_id)


def test_full_load_projection_extremum_and_chord_error():
    # D = 0.2 + 0.8*r, GCV = 1 - 0.5*r. Peak at r = 7/8.
    dsp = fa.VolumeCurve(c_rpm=0.5, c_thr=0.5, x0=0.5, y0=0.2, x1=0.625, y1=0.4)
    gcv = fa.VolumeCurve(c_rpm=1, y1=0.75, y2=0.5)
    peak, pts = es._rpm_volume_curve(dsp, gcv, 1000, 9000)
    assert math.isclose(peak, 0.9 * 0.5625)
    assert {1000, 3000, 5000, 8000, 9000} <= {round(x) for x, _, _ in pts}
    assert any(round(x) == 8000 and y == 0 for x, y, _ in pts)
    for g in (gcv, fa.VolumeCurve(c_rpm=1, y0=0.3, y1=0.65)):
        peak, pts = es._rpm_volume_curve(dsp, g, 1000, 9000)
        r = np.linspace(0, 1, 10001)
        ref = np.array([dsp.eval(x, 1) * g.eval(x, 1) for x in r])
        gain = (1 + es.curve_at_many(pts, 1000 + 8000 * r) / 96.3) * peak
        assert np.max(np.abs(20 * np.log10(gain / ref))) <= 0.05


def test_repeated_gcv_knot_holds_through_exact_half_rpm():
    for end in (0.7, 0.77):  # FIA_595_68 and LOT_Eleven_56
        gcv = fa.VolumeCurve(c_rpm=1, x0=0.5, x1=0.5, y0=1, y1=0.85, y2=end)
        peak, points = es._rpm_volume_curve(fa.IDENTITY_VOLUME_CURVE, gcv, 1000, 7000)
        assert peak == 1
        assert es.curve_at(points, 4000) == 0
        after = np.nextafter(np.float32(4000), np.float32(7000))
        assert abs(es.curve_at(points, after) - 96.3 * (0.85 - 1)) < 1e-5
        assert abs(es.curve_at(points, 7000) - 96.3 * (end - 1)) < 1e-5


def test_sound_demand_cancels_layer_before_voice_ceiling():
    raw, header = _synthetic_bank()
    bank = wb.Bank.parse(raw)
    sets = es.loop_sets(bank, header)
    loops = [es.ForzaLoop("loop", r, 0, 6000, 1, es.RATE, None) for r in (900, 2200, 4200, 6000)]
    picked = {k: ("test", loops, loops, [1] * 4, []) for k in sets}
    decoded = {k: [0.5] * 4 for k in sets}
    tpl = {k: [(-2, 0)] * 4 for k in sets}
    gcv = fa.VolumeCurve(c_rpm=1, y0=0.25, y1=1)
    source = {"idle": 900, "redline": 6000, "emissions": {"test": {}}, "global_volume": gcv}
    anchor, metrics, volumes = es._apply_volume_mix(bank, sets, picked, decoded, tpl, source, {})
    assert anchor == 0
    assert metrics["A"][0]["sound_volume_db"] == 8  # +6 dB peak demand and -2 dB ancestor
    layer = es._volume_curve({"points": volumes["A"], "scaling": 2}, np.array([900, 6000]))
    effective = es._voice_db(8 - 2 + layer, np.array([255, 255]))
    np.testing.assert_allclose(effective, [-6.0412, 0], atol=0.002)


def test_motor_banks_match_static_recording_gain_byte_for_byte():
    from tests import test_electric_sound as electric

    def build(source):
        sound = es.build_sound(*_synthetic_bank(), source, namespace=1, reserved=set(), tag="motor")
        return sound.sbak, sound.vsvh

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for source in (electric._hybrid(root), electric._read(root, electric.FH1, electric._disc_files())):
            actual = build(source)
            # Independent static reference. Fold the original recording-point
            # GCV into loop gain and remove the ET curve from the input.
            curve = source.pop("global_volume")
            for emission in source["emissions"].values():
                for loop in emission["loops"]:
                    r = (loop.rpm - source["idle"]) / (source["redline"] - source["idle"])
                    loop.volume *= curve.eval(r, 1)
            assert actual == build(source)


def test_build_sound_peak_normalizes_independently_and_writes_layer_gain():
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
    dsp_a = fa.VolumeCurve(c_rpm=1.0, x0=0.0, y0=0.4, x1=0.5, y1=0.7, x2=1.0, y2=1.0)
    dsp_b = fa.VolumeCurve(c_rpm=1.0, x0=0.0, y0=0.5, x1=0.5, y1=0.75, x2=1.0, y2=1.0)
    gcv = fa.VolumeCurve(c_rpm=1.0, x0=0.0, y0=0.7, x1=0.5, y1=0.85, x2=1.0, y2=1.0)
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

    # 2. The u16 RTPC arrays grew in front of the u32 association arrays.
    assert new_bank.build() == built.sbak
    assert built.report["curves"]["layer_vol_dynamic"] == 2
    owners = es.set_of_objects(new_bank, built.vsvh)
    for obj in new_bank.objects:
        for layer in obj.info.get("layers", []):
            (rt,) = layer["rtpcs"]
            assert (rt["rtpc"], rt["param"], rt["scaling"]) == (es.RPM, 0, 2)
            assert struct.unpack_from("<H", obj.body, rt["at"] - 2)[0] == len(rt["points"]) > 4
            assert len(layer["assoc"]) == 4
            dsp = dsp_a if owners[obj.id] == "A" else dsp_b
            for rpm, y, interp in rt["points"]:
                r = (rpm - 900) / 5100
                assert interp == 4
                assert abs(y - 96.3 * (dsp.eval(r, 1) * gcv.eval(r, 1) - 1)) < 1e-5

    # 3. Equal recordings have equal static gain. The Layer carries the idle attenuation.
    effs_a = [row["effective_db"] for row in built.report["sets"]["A"]["loops"]]
    vols_b = [row["sound_volume_db"] for row in built.report["sets"]["B"]["loops"]]
    assert effs_a[0] < effs_a[-1] - 6.0, f"idle A effective level should be quieter than redline A: {effs_a}"
    assert len(set(vols_b)) == 1
    effs_b = [row["effective_db"] for row in built.report["sets"]["B"]["loops"]]
    assert abs(effs_b[0] - effs_b[-1] - 20 * math.log10(0.5 * 0.7)) < 0.02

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

    def idle_rms(raw):
        # At full fade the voice dB difference is preserved. During a handoff
        # 0x00c75984 multiplies that difference by the current mute ratio.
        sweep = es.render_sweep(wb.Bank.parse(raw), vsvh, seconds=sec)
        return es.rms(sweep[: int(sec[0] * es.RATE)])

    r_loud = idle_rms(sbak_loud)
    r_quiet = idle_rms(sbak_quiet)
    r_ceiled = idle_rms(sbak_ceiled)
    r_rtpc = idle_rms(sbak_rtpc)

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
    dsp_zero_idle = fa.VolumeCurve(c_rpm=1.0, x0=0.0, y0=0.0, x1=0.5, y1=0.5, x2=1.0, y2=1.0)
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
    # Zero at idle applies only there. The same recording becomes audible as RPM rises.
    for name in "AB":
        first = built.report["sets"][name]["loops"][0]
        assert first["sound_volume_db"] > -96.3
        assert first["effective_db"] <= first["wav_rms_db"] - 96.3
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
