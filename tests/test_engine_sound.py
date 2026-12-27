"""Idle engine sound fixes (Part of #571, Fixes #650, Fixes #548):
- warp and warp_many lower-endpoint clamping matching Wwise CAkConversionTable::Convert (#650);
- EngineAmbient=L0, Exhaust/EngineIntake=L3 HT selection matching FH1/FM4 default.xex;
- uniform full-load (throttle=1.0) evaluation matching Driver.exe FUN_00552920;
- Forza HT rpm_min cutoff on slot 0 per Switch branch (never muting AI-only Set B);
- interior-start XMA2-clean seamless() loop trimming with rpm-derived cycle window and strict max_seconds cap.

No game data is read.

uv run python -m tests engine_sound     # or every test: uv run python -m tests
"""

from __future__ import annotations

import struct
import tempfile
import wave
from pathlib import Path
from unittest import mock

import numpy as np
from tests.test_discs import FM4, _disc
from tests.test_dlc import _zip
from tests.test_engine_sound_muted import ENGINES, LOD1, _fsb
from tests.test_engine_sound_volume import (
    _pack_action_play,
    _pack_event,
    _pack_layer_container,
    _pack_node_base,
    _pack_sound,
    _synthetic_bank,
    _wem,
)

from dsfforza.convert import engine_sound as es
from dsfforza.formats import forza_audio as fa
from dsfforza.formats import wwise_bank as wb


def _pack_switch(bus: int, group: int, children: list[int], switches: list[tuple[int, list[int]]]) -> bytes:
    out = bytearray(_pack_node_base(bus=bus, parent=0, volume=0.0))
    out += struct.pack("<IIIB", 1, group, 0, 0)
    out += struct.pack("<I", len(children)) + b"".join(struct.pack("<I", c) for c in children)
    out += struct.pack("<I", len(switches))
    for sw_id, chs in switches:
        out += struct.pack("<II", sw_id, len(chs)) + b"".join(struct.pack("<I", c) for c in chs)
    out += struct.pack("<I", 0)
    return bytes(out)


def _xf_pts(rpms: tuple[float, ...], k: int) -> list[tuple[float, float, int]]:
    r = rpms[k]
    if k == 0:
        return [(0.0, 255.0, 9), (r, 255.0, 4), (rpms[1], 0.0, 9)]
    if k == len(rpms) - 1:
        return [(rpms[k - 1], 0.0, 1), (r, 255.0, 9), (12000.0, 255.0, 9)]
    return [(rpms[k - 1], 0.0, 1), (r, 255.0, 7), (rpms[k + 1], 0.0, 9)]


def _synthetic_bank_with_ai(rpms: tuple[float, ...] = (900.0, 2200.0, 4200.0, 6000.0)) -> tuple[bytes, bytes]:
    """Minimal v48 bank matching all 122 vanilla templates' audio_mode switch layout:
    Player (0x12e47f22) plays both Set A and Set B; AI (0xa34e9eb1) plays Set B only."""
    audio_mode, sw_player, sw_ai = 0xBF71C30C, 0x12E47F22, 0xA34E9EB1
    bank_id = 0x10000002
    t = np.arange(512) / es.RATE
    wem = _wem(np.sin(2 * np.pi * 125.0 * t) * 0.4)
    media = [[0x6100 + k, wem] for k in range(len(rpms))] + [[0x7100 + k, wem] for k in range(len(rpms))]
    objects: list[wb.HircObject] = []

    def add_layer(bus: int, parent: int, lay_obj_id: int, lay_id: int, sid_base: int, mid_base: int) -> None:
        sids = [sid_base + k for k in range(len(rpms))]
        assocs = [(sids[k], _xf_pts(rpms, k)) for k in range(len(rpms))]
        for k, r in enumerate(rpms):
            objects.append(
                wb.HircObject(
                    2,
                    sids[k],
                    _pack_sound(media_id=mid_base + k, bank_id=bank_id, parent=lay_obj_id, volume=0.0, rpm=r),
                )
            )
        objects.append(
            wb.HircObject(
                9,
                lay_obj_id,
                _pack_layer_container(
                    bus=bus, parent=parent, volume=-2.0, children=sids, layer_id=lay_id, layer_rtpcs=[], assocs=assocs
                ),
            )
        )

    add_layer(0x043E8270, 0x3801, 0x4001, 0x5001, 0x6001, 0x6100)  # Player Set A
    add_layer(0x3168B708, 0x3802, 0x4002, 0x5002, 0x7001, 0x7100)  # Player Set B
    add_layer(0x25694F2E, 0x3802, 0x4003, 0x5003, 0x7201, 0x7100)  # AI Set B (shares Set B media)
    objects.append(
        wb.HircObject(6, 0x3801, _pack_switch(0, audio_mode, [0x4001], [(sw_player, [0x4001]), (sw_ai, [])]))
    )
    objects.append(
        wb.HircObject(
            6, 0x3802, _pack_switch(0, audio_mode, [0x4002, 0x4003], [(sw_player, [0x4002]), (sw_ai, [0x4003])])
        )
    )
    objects.append(wb.HircObject(3, 0x3001, _pack_action_play(0x3801, bank_id)))
    objects.append(wb.HircObject(4, 0x2001, _pack_event([0x3001])))
    objects.append(wb.HircObject(3, 0x3002, _pack_action_play(0x3802, bank_id)))
    objects.append(wb.HircObject(4, 0x2002, _pack_event([0x3002])))

    bkhd = struct.pack("<IIII", wb.VERSION, bank_id, 0, 0)
    stid_name = b"test_ai_bank"
    stid = struct.pack("<IIIB", 1, 1, bank_id, len(stid_name)) + stid_name
    bank = wb.Bank([["BKHD", bkhd], ["DIDX", b""], ["DATA", b""], ["HIRC", b""], ["STID", stid]], media, objects)
    bank.reparse()
    sbak = bank.build()
    vsvh = bytearray(es.VSVH_SIZE)
    struct.pack_into("<I", vsvh, 0x00, 249)
    struct.pack_into("<I", vsvh, 0x04, 0x2001)
    struct.pack_into("<I", vsvh, 0x0C, 0x2002)
    struct.pack_into("<II", vsvh, 0x94, int(rpms[0]), int(rpms[-1]))
    return sbak, bytes(vsvh)


def test_warp_and_warp_many_clamp_below_first_knot():
    # Issue #650: crossfade [(1465, 0), (2115, 255), (2792, 0)] previously returned -221.65 at 900 rpm
    xf = [(1465.0, 0.0), (2115.0, 255.0), (2792.0, 0.0)]
    xs = np.array([0.0, 500.0, 900.0, 1465.0, 1790.0, 2115.0, 2792.0, 5000.0])
    for x in (0.0, 500.0, 900.0, 1465.0):
        assert es.warp(xf, x) == 0.0
    got = es.warp_many(xf, xs)
    assert np.allclose(got[:4], 0.0)
    assert abs(got[4] - 127.5) < 1e-6
    assert abs(got[5] - 255.0) < 1e-6
    assert np.allclose(got[6:], 0.0)

    # Descending first segment: must clamp to 255.0 below 900, never extrapolate > 255!
    desc = [(900.0, 255.0), (1500.0, 0.0)]
    assert es.warp(desc, 0.0) == 255.0
    assert es.warp(desc, 450.0) == 255.0
    assert np.allclose(
        es.warp_many(desc, np.array([0.0, 450.0, 900.0, 1200.0, 2000.0])), [255.0, 255.0, 255.0, 127.5, 0.0]
    )

    # Pitch and volume curves also clamp at both ends
    pitch = [(500.0, -1200.0), (1000.0, 0.0), (2000.0, 1200.0)]
    assert es.warp(pitch, 0.0) == -1200.0
    assert es.warp(pitch, 250.0) == -1200.0
    assert es.warp(pitch, 4000.0) == 1200.0
    assert np.array_equal(
        es.warp_many(pitch, np.array([0.0, 250.0, 500.0, 1000.0, 4000.0])),
        np.array([-1200.0, -1200.0, -1200.0, 0.0, 1200.0]),
    )
    vol = [(800.0, -20.0), (2000.0, 0.0)]
    assert es.warp(vol, 0.0) == -20.0
    assert es.warp_many(vol, np.array([0.0, 400.0, 800.0])).tolist() == [-20.0, -20.0, -20.0]


def test_forza_engine_selects_l3_for_exhaust_and_intake():
    # FH1 0x824d688c/0x82bcb180 and FM4 0x823d388c/0x82a801f0: EngineAmbient=L0, Exhaust/Intake=L3
    et_xml = (
        b"<EngineTuning>"
        b'<EngineSettings audio_rpm_idle="800" audio_rpm_redline="8000"/>'
        b'<EngineAmbient><Upgrade L0="AMB_HT.xml"/></EngineAmbient>'
        b'<EngineIntake><Upgrade L0="NA.xml" L1="NA.xml" L2="INT_L2_HT.xml" L3="INT_L3_HT.xml"/></EngineIntake>'
        b'<Exhaust><Upgrade L0="NA.xml" L1="NA.xml" L2="NA.xml" L3="EXH_L3_HT.xml"/></Exhaust>'
        b"</EngineTuning>"
    )
    ht_amb = (
        b'<Soundbank name="AMB.fsb"><EngineAmbient>'
        b'<Loop wavebankindex="0" rpm_min="2000" rpm_sample="3000" rpm_max="5000" volume="0.8"/>'
        b"</EngineAmbient></Soundbank>"
    )
    ht_exh = (
        b'<Soundbank name="EXH.fsb"><ExhaustL>'
        b'<Loop wavebankindex="0" rpm_min="500" rpm_sample="900" rpm_max="3000" volume="1.0"/>'
        b"</ExhaustL></Soundbank>"
    )
    ht_int = (
        b'<Soundbank name="INT.fsb"><EngineIntake>'
        b'<Loop wavebankindex="0" rpm_min="500" rpm_sample="1000" rpm_max="3000" volume="0.8"/>'
        b"</EngineIntake></Soundbank>"
    )

    def _fake_decode(_fsb_path: Path, fsb, folder: Path, _vgm: Path) -> list[Path]:
        folder.mkdir(parents=True, exist_ok=True)
        out = []
        for s in fsb.subsongs:
            p = folder / f"{s.index:02d}_{s.name}.wav"
            with wave.open(str(p), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(s.rate)
                w.writeframes(struct.pack(f"<{s.samples}h", *([2000] * s.samples)))
            out.append(p)
        return out

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        disc = _disc(
            root / "fm4 disc 1.iso",
            FM4,
            1,
            2,
            files={
                f"{ENGINES}/enginetuning.zip": _zip({"TST_Super_11_ET.xml": et_xml}),
                f"{ENGINES}/harmonictuning.zip": _zip(
                    {"AMB_HT.xml": ht_amb, "EXH_L3_HT.xml": ht_exh, "INT_L3_HT.xml": ht_int}
                ),
                f"{LOD1}/AMB.fsb": _fsb(["A0"]),
                f"{LOD1}/EXH.fsb": _fsb(["E0"]),
                f"{LOD1}/INT.fsb": _fsb(["I0"]),
            },
        )
        with (
            mock.patch.object(es, "_decoded", _fake_decode),
            mock.patch.object(fa, "vgmstream_path", lambda _g: Path("vgmstream-cli.exe")),
        ):
            forza = es.forza_engine("TST_Super_11", "fm4", [disc], root / "cache")
            assert forza["emissions"]["EngineAmbient"]["ht"] == "AMB_HT.xml"
            assert forza["emissions"]["EngineAmbient"]["upgrade_level"] == "L0"
            assert forza["emissions"]["Exhaust"]["ht"] == "EXH_L3_HT.xml"
            assert forza["emissions"]["Exhaust"]["upgrade_level"] == "L3"
            assert forza["emissions"]["EngineIntake"]["ht"] == "INT_L3_HT.xml"
            assert forza["emissions"]["EngineIntake"]["upgrade_level"] == "L3"

    # Fallback to L0 when an ET XML only defines L0
    et_l0_only = fa.EngineTuning("x", "x.xml", {}, {}, {"Exhaust": {"L0": "ONLY_L0.xml"}}, b"")
    assert es._resolve_upgrade_ht(et_l0_only, "Exhaust") == ("L0", "ONLY_L0.xml")


def test_uniform_full_load_eliminates_slot0_throttle_cliff():
    # Mirrors SAL_S7_04 / DOD_ChargerSRT8_12: throttle-only DSP curve with huge y0 -> y2 ratio
    sbak, vsvh = _synthetic_bank(anc_vol_a=-2.0, anc_vol_b=-2.0)
    t = np.arange(1024) / es.RATE
    steady = np.sin(2 * np.pi * 125.0 * t) * 0.2
    rpms = [900, 2200, 4200, 6000]
    loops_a = [es.ForzaLoop(f"A{k}", rpms[k], 500, rpms[k] + 500, 0.8, es.RATE, steady) for k in range(4)]
    loops_b = [es.ForzaLoop(f"B{k}", rpms[k], 500, rpms[k] + 500, 0.8, es.RATE, steady) for k in range(4)]
    dsp_thr_only = fa.VolumeCurve(c_rpm=0.0, c_thr=1.0, x0=0.0, y0=0.10, x1=0.5, y1=0.35, x2=1.0, y2=0.80)
    gcv_thr_only = fa.VolumeCurve(c_rpm=0.0, c_thr=1.0, x0=0.0, y0=0.50, x1=0.5, y1=0.60, x2=1.0, y2=0.80)
    forza = {
        "idle": 900.0,
        "redline": 6000.0,
        "et": "test_ET.xml",
        "global_volume": gcv_thr_only,
        "emissions": {
            "EngineAmbient": {"ht": "A.xml", "bank": "A.fsb", "loops": loops_a, "dsp_volume": dsp_thr_only},
            "Exhaust": {"ht": "B.xml", "bank": "B.fsb", "loops": loops_b, "dsp_volume": dsp_thr_only},
        },
        "missing": {},
    }
    built = es.build_sound(sbak, vsvh, forza, namespace=3, reserved=set(), tag="test")
    for sn in ("A", "B"):
        lps = built.report["sets"][sn]["loops"]
        assert abs(lps[0]["dsp_gain"] - 0.8) < 1e-4
        assert abs(lps[0]["gcv_gain"] - 0.8) < 1e-4
        # Zero cliff between identical slot 0 and slot 1!
        assert abs(lps[1]["effective_db"] - lps[0]["effective_db"]) < 0.15


def test_slot0_rpm_min_cutoff_applied_only_when_other_set_covers_idle():
    sbak, vsvh = _synthetic_bank()
    t = np.arange(1024) / es.RATE
    steady = np.sin(2 * np.pi * 125.0 * t) * 0.2
    rpms_a = [2400, 3500, 4800, 6000]
    rpms_b = [900, 2200, 4200, 6000]
    # Case 1: A0 has rpm_min = 1800 > idle (800), while B0 covers idle (rpm_min = 500 <= 800)
    loops_a = [
        es.ForzaLoop(f"A{k}", rpms_a[k], 1800 if k == 0 else rpms_a[k] - 500, rpms_a[k] + 500, 0.8, es.RATE, steady)
        for k in range(4)
    ]
    loops_b = [
        es.ForzaLoop(f"B{k}", rpms_b[k], 500 if k == 0 else rpms_b[k] - 500, rpms_b[k] + 500, 0.8, es.RATE, steady)
        for k in range(4)
    ]
    forza = {
        "idle": 800.0,
        "redline": 6000.0,
        "et": "test_ET.xml",
        "global_volume": fa.IDENTITY_VOLUME_CURVE,
        "emissions": {
            "EngineAmbient": {"ht": "A.xml", "bank": "A.fsb", "loops": loops_a},
            "Exhaust": {"ht": "B.xml", "bank": "B.fsb", "loops": loops_b},
        },
        "missing": {},
    }
    built = es.build_sound(sbak, vsvh, forza, namespace=4, reserved=set(), tag="test")
    assert built.report["curves"]["slot0_rpm_min"] == 1
    new_bank = wb.Bank.parse(built.sbak)
    sc = es.slot_curves(new_bank, built.vsvh)
    xf_a0 = sc["A"][0][2]
    xf_b0 = sc["B"][0][2]
    # Set A slot 0 fades in from (1800, 0, Sine=1) to (2400, 255); silent at idle (800)
    assert abs(xf_a0[0][0] - 1800.0) < 1e-3 and xf_a0[0][1] == 0.0 and xf_a0[0][2] == 1
    assert es.curve_at(xf_a0, 800.0) == 0.0
    assert es.curve_at(xf_a0, 2400.0) == 255.0
    # Set B slot 0 stays active at idle (800)
    assert es.curve_at(xf_b0, 800.0) == 255.0
    # Pitch_main min of Set A reflects audible range (>= 1800 / 2400 = 0.75), not bogus 800 / 2400 = 0.33!
    assert built.report["pitch"]["A"]["pitch_main"][0] >= 0.74
    assert built.report["pitch_error"]["detune"] == 0.0

    # Case 2: BOTH A0 and B0 have rpm_min > idle -> neither is muted so idle is never silent
    loops_b_hi = [
        es.ForzaLoop(f"B{k}", rpms_a[k], 1800 if k == 0 else rpms_a[k] - 500, rpms_a[k] + 500, 0.8, es.RATE, steady)
        for k in range(4)
    ]
    forza_both = {
        **forza,
        "emissions": {**forza["emissions"], "Exhaust": {"ht": "B.xml", "bank": "B.fsb", "loops": loops_b_hi}},
    }
    built_both = es.build_sound(sbak, vsvh, forza_both, namespace=5, reserved=set(), tag="test")
    assert built_both.report["curves"]["slot0_rpm_min"] == 0
    sc_both = es.slot_curves(wb.Bank.parse(built_both.sbak), built_both.vsvh)
    assert es.curve_at(sc_both["A"][0][2], 800.0) == 255.0
    assert es.curve_at(sc_both["B"][0][2], 800.0) == 255.0


def test_slot0_rpm_min_never_mutes_ai_mode_set_b():
    # Mirrors SMA_ForTwo_12 on template 249 (idle=800, Set A covers idle, Set B rpm_min=846 > 800):
    # Wwise AI mode (audio_mode=0xa34e9eb1) has Set B only and 0 Set A sounds -> AI B0 must stay 255 at idle!
    sbak, vsvh = _synthetic_bank_with_ai()
    t = np.arange(1024) / es.RATE
    steady = np.sin(2 * np.pi * 125.0 * t) * 0.2
    rpms_a = [800, 2200, 4200, 6000]
    rpms_b = [1000, 2200, 4200, 6000]
    loops_a = [es.ForzaLoop(f"A{k}", rpms_a[k], 500, rpms_a[k] + 500, 0.8, es.RATE, steady) for k in range(4)]
    loops_b = [
        es.ForzaLoop(f"B{k}", rpms_b[k], 846 if k == 0 else rpms_b[k] - 500, rpms_b[k] + 500, 0.8, es.RATE, steady)
        for k in range(4)
    ]
    forza = {
        "idle": 800.0,
        "redline": 6000.0,
        "et": "test_ET.xml",
        "global_volume": fa.IDENTITY_VOLUME_CURVE,
        "emissions": {
            "EngineAmbient": {"ht": "A.xml", "bank": "A.fsb", "loops": loops_a},
            "Exhaust": {"ht": "B.xml", "bank": "B.fsb", "loops": loops_b},
        },
        "missing": {},
    }
    built = es.build_sound(sbak, vsvh, forza, namespace=6, reserved=set(), tag="test")
    # Only the Player Set B LayerCntr gets the cutoff (1), NOT the AI Set B LayerCntr!
    assert built.report["curves"]["slot0_rpm_min"] == 1
    new_bank = wb.Bank.parse(built.sbak)
    objs = new_bank.by_id()
    sw_b = objs[es.play_target(new_bank, struct.unpack_from("<I", built.vsvh, es.VSVH_EVENTS[1])[0])]
    sw_map = dict(sw_b.info["switches"])
    pl_layer = objs[sw_map[0x12E47F22][0]].info["layers"][0]
    ai_layer = objs[sw_map[0xA34E9EB1][0]].info["layers"][0]
    pl_idle_gains = [es.curve_at(pts, 800.0) for _cid, pts, _at in pl_layer["assoc"]]
    ai_idle_gains = [es.curve_at(pts, 800.0) for _cid, pts, _at in ai_layer["assoc"]]
    assert max(pl_idle_gains) == 0.0  # Player Set B muted below 846 rpm (Set A carries idle)
    assert max(ai_idle_gains) == 255.0  # AI Set B stays full gain at idle!
    assert built.report["pitch_error"]["detune"] == 0.0


def test_seamless_removes_xma2_boundary_step_on_short_and_long_loops():
    rate = 36000
    for duration in (0.95, 2.4):  # both shorter than 1.1s (EngB_01463) and longer than 1.1s (Exh0_01006)
        n = int(duration * rate)
        t = np.arange(n) / rate
        # Periodic 12 Hz engine idle (720 rpm) with harmonics + deliberate XMA2 boundary step at start/end
        sig = 0.3 * np.sin(2 * np.pi * 12.0 * t + 0.7) + 0.15 * np.sin(2 * np.pi * 36.0 * t + 1.2)
        sig[:128] *= np.linspace(0.0, 1.0, 128)  # cold-start MDCT ramp
        sig[-1] = sig[0] + 0.35  # sharp XMA2 boundary truncation step
        assert abs(sig[-1] - sig[0]) > 0.30

        cut = es.seamless(sig, rate, 1.1, rpm=720.0)
        assert len(cut) <= int(1.1 * rate)
        res = es._peak_normalize(es.to_bank_rate(cut, rate))
        pcm16 = np.clip(np.round(res * 32767), -32768, 32767).astype(int)
        dec = wb.decode_ima_arrays(wb.encode_ima(pcm16), 1)[0].astype(np.float64) / 32768.0
        wrap_jump = abs(float(dec[-1] - dec[0]))
        assert wrap_jump < 0.02, f"duration={duration}s: wrap jump {wrap_jump:.4f} too large"


def test_seamless_respects_short_max_seconds():
    rate = 32000
    t = np.arange(40000) / rate
    sig = 0.4 * np.sin(2 * np.pi * 100.0 * t)
    # Short max_seconds where default fade (0.06s = 1920) has 2*xf > cap (3200) must still respect max_seconds!
    cut = es.seamless(sig, rate, max_seconds=0.1, rpm=1200.0)
    assert 0 < len(cut) <= int(0.1 * rate)
    assert abs(float(cut[-1] - cut[0])) < 0.05
    # Very short cap (below XMA2 margin + 2*xf + block) still never exceeds cap
    tiny = es.seamless(sig, rate, max_seconds=0.01)
    assert len(tiny) <= int(0.01 * rate)


def test_ima_lookahead_tracks_interior_pulses_without_trading_block_or_wrap_error():
    pulse = np.zeros(2 * wb.BLOCK_SAMPLES, dtype=np.int64)
    pulse[32:36] = [2500, 15000, 27000, 25000]
    pulse[36:48] = 20000
    rng = np.random.default_rng(571)
    noise = rng.integers(-32768, 32768, size=wb.BLOCK_SAMPLES * 10)
    noise[1:3] = [-32768, 32767]  # beyond even the largest index's range
    sounds = [pulse, [], -pulse, noise, np.zeros_like(pulse)]
    baseline = wb.encode_ima_many(sounds)
    improved = wb.encode_ima_many(sounds, lookahead=True)
    assert improved == [wb.encode_ima_many([s], lookahead=True)[0] for s in sounds]
    for samples, before, after in zip(sounds, baseline, improved):
        assert len(before) == len(after)
        if not len(samples):
            continue
        old, new = (wb.decode_ima_arrays(data)[0] for data in (before, after))
        assert np.array_equal(new[:: wb.BLOCK_SAMPLES], samples[:: wb.BLOCK_SAMPLES])
        assert abs(new[-1] - new[0]) <= abs(old[-1] - old[0])
        a, b = ((pcm - samples).reshape(-1, wb.BLOCK_SAMPLES) for pcm in (old, new))
        assert np.all((b * b).sum(axis=1) <= (a * a).sum(axis=1))
        assert np.all(np.abs(b).max(axis=1) <= np.abs(a).max(axis=1))
        if samples is pulse:
            assert np.abs(b).max() < np.abs(a).max()
    assert improved[-1] == baseline[-1]


def test_ht_overlaps_keep_idle_interval_and_pitch_crossing():
    sbak, vsvh = _synthetic_bank_with_ai()
    pcm = np.sin(2 * np.pi * 125 * np.arange(1024) / es.RATE)
    # FH1 RX-7 exhaust, and the Pantera case where even the zero-cent
    # crossing lies *outside* the audible range of the first recording.
    for first, start, end, second in ((1000, 799, 1000, 1185), (1520, 962, 1084, 1635)):
        loops = [
            es.ForzaLoop("idle", first, 500, end, 1, es.RATE, pcm, ht_order=0),
            es.ForzaLoop("next", second, start, 2100, 1, es.RATE, pcm, ht_order=1),
            es.ForzaLoop("mid", 3200, 2000, 4600, 1, es.RATE, pcm, ht_order=2),
            es.ForzaLoop("high", 6000, 4500, 12000, 1, es.RATE, pcm, ht_order=3),
        ]
        forza = {
            "idle": 800,
            "redline": 6000,
            "et": "test_ET.xml",
            "emissions": {"Exhaust": {"ht": "E.xml", "bank": "E.fsb", "loops": loops}},
        }
        sound = es.build_sound(sbak, vsvh, forza, namespace=5, reserved=set(), tag="test")
        bank = wb.Bank.parse(sound.sbak)
        assert not bank.validate()
        assert sound.report["curves"]["ht_handoffs"] == 9  # 3 transitions in each of 3 layers
        assert sound.report["pitch_error"]["detune"] == 0
        for rows in es.slot_curves(bank, sound.vsvh).values():
            assert [round(s.recording) for s, _, _ in rows] == [first, second, 3200, 6000]
            left, right, third = [xf for _, _, xf in rows[:3]]
            assert left[1:] == [(start, 255.0, 4), (end, 0.0, 9)]
            assert right[:2] == [(start, 0.0, 1), (end, 255.0, 9)]
            assert es.curve_at(right, (end + second) / 2) == 255
            assert right[2:] == [(2000, 255, 7), (2100, 0, 9)]
            assert third[:2] == [(2000, 0, 1), (2100, 255, 9)]
            assert third[-2][0] == 4500
            assert rows[-1][2] == [(4500, 0, 1), (4600, 255, 9), (12000, 255, 9)]


def _ht_layer(records, indices=None):
    loops = [
        es.ForzaLoop(str(i), rpm, low, high, 1, es.RATE, None, ht_order=i) for i, (low, rpm, high) in enumerate(records)
    ]
    slots = [es.Slot(i, lp.rpm, [i]) for i, lp in enumerate(loops)]
    indices = indices or range(len(slots))
    rpms = tuple(loops[i].rpm for i in indices)
    curves = {i: _xf_pts(rpms, k) for k, i in enumerate(indices)}
    return slots, loops, curves


def test_hybrid_motor_shares_petrol_pitch_knots_between_ht_fades():
    from tests.test_electric_sound import _hybrid

    with tempfile.TemporaryDirectory() as d:
        source = _hybrid(Path(d))
        for emission in source["emissions"].values():
            for i, loop in enumerate(emission["loops"]):
                loop.ht_order = i
                loop.rpm_max = (2020, 3100, 5020, 8000)[i]
                if i:
                    loop.rpm_min = (0, 1750, 2750, 4800)[i]
        sound = es.build_sound(*_synthetic_bank_with_ai(), source, namespace=2, reserved=set(), tag="hybrid")
    assert sound.report["pitch_error"]["detune"] == 0
    for rows in es.slot_curves(wb.Bank.parse(sound.sbak), sound.vsvh).values():
        motor = next(pitch for slot, pitch, _ in rows if round(slot.recording) == 3500)
        assert {1370, 2300, 4000} <= {x for x, _, _ in motor}


def test_panoz_handoffs_keep_missing_ai_partner_on_warped_knots():
    records = [(500, 1915, 2438), (2188, 2710, 3120), (2870, 3280, 3670), (3420, 3810, 4207)]
    slots, loops, curves = _ht_layer(records)
    assert es._apply_ht_handoffs(slots, loops, curves) == 3
    assert curves[0] == [(0, 255, 9), (2188, 255, 4), (2438, 0, 9)]
    assert curves[1] == [(2188, 0, 1), (2438, 255, 9), (2870, 255, 7), (3120, 0, 9)]
    slots, loops, ai = _ht_layer(records, [0, 2, 3])
    original = ai.copy()
    assert es._apply_ht_handoffs(slots, loops, ai) == 1
    assert ai[0] == original[0]
    assert ai[2][0] == original[2][0] and ai[2][1][0] == 3280
    assert ai[2][2:] == [(3420, 255, 7), (3670, 0, 9)]


def test_ht_pairs_require_original_order_and_a_positive_ordered_overlap():
    for order in (None, 0, 2, 4):  # synthetic, repeated, skipped active or muted
        slots, loops, curves = _ht_layer([(500, 1000, 1500), (1200, 1800, 2200)])
        loops[1].ht_order = order
        original = curves.copy()
        assert es._apply_ht_handoffs(slots, loops, curves) == 0
        assert curves == original
    for low, high in ((1500, 2200), (1550, 2200), (400, 2200), (1200, 1400)):
        slots, loops, curves = _ht_layer([(500, 1000, 1500), (low, 1800, high)])
        assert es._apply_ht_handoffs(slots, loops, curves) == 0


def test_triple_overlap_finishes_incoming_fade_first():
    # AUD_RS6_03 B. The middle loop still fades in at the third loop's minimum.
    slots, loops, curves = _ht_layer([(500, 891, 1116), (866, 1091, 1352), (1102, 1362, 1624)])
    assert es._apply_ht_handoffs(slots, loops, curves) == 2
    assert curves[1] == [(866, 0, 1), (1116, 255, 7), (1352, 0, 9)]
    assert curves[2][0] == (1116, 0, 1)
    live = sum(es.curve_at_many(pts, np.arange(500, 1700)) > 0 for pts in curves.values())
    assert live.min() == 1 and live.max() == 2


def test_fixed_neighbour_limits_ht_overlap_and_collapsed_interval_reverts():
    slots, loops, curves = _ht_layer([(400, 800, 920), (600, 1200, 1550), (1100, 1700, 2400)])
    loops[0].ht_order = None
    assert es._apply_ht_handoffs(slots, loops, curves) == 1
    assert curves[1] == [(800, 0, 1), (1200, 255, 7), (1550, 0, 9)]
    assert curves[2][0] == (1200, 0, 1)
    slots, loops, curves = _ht_layer([(400, 800, 920), (600, 1200, 1100), (1000, 1700, 2400)])
    loops[0].ht_order = None
    original = curves.copy()
    assert es._apply_ht_handoffs(slots, loops, curves) == 0
    assert curves == original


def test_ht_overlap_preserves_cutoff_and_rechecks_previous_window_after_fallback():
    slots, loops, curves = _ht_layer([(1100, 1400, 1700), (1350, 1900, 2200)])
    assert es._apply_slot0_rpm_min(curves[0], 0, {0: "A"}, {"A": 1100})
    assert es._apply_ht_handoffs(slots, loops, curves) == 1
    assert curves[0] == [(1100, 0, 1), (1400, 255, 4), (1700, 0, 9)]
    assert curves[1][0] == (1400, 0, 1)

    # The last pair is fixed. B1/B2 cannot fit before it, so the B0/B1
    # handoff must now finish at B1's warped peak.
    slots, loops, curves = _ht_layer([(500, 900, 1700), (1100, 1500, 2300), (2100, 2000, 2600), (2400, 3000, 3800)])
    loops[-1].ht_order = None
    original = curves.copy()
    assert es._apply_ht_handoffs(slots, loops, curves) == 1
    assert curves[0][-1] == (1500, 0, 9)
    assert curves[1][1:] == original[1][1:]
    assert curves[2] == original[2] and curves[3] == original[3]


def _write_test_wav(path: Path, samples: int = 256, rate: int = 32000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{samples}h", *([1500] * samples)))


def test_decoded_and_forza_engine_use_cached_wavs_without_vgmstream():
    """Complete cached WAVs must satisfy _decoded() and forza_engine() without
    vgmstream-cli.exe on disk; missing/incomplete WAVs with absent vgmstream still
    raise LookupError."""
    et_xml = (
        b"<EngineTuning>"
        b'<EngineSettings audio_rpm_idle="800" audio_rpm_redline="6000"/>'
        b'<Exhaust><Upgrade L0="EXH_HT.xml"/></Exhaust>'
        b"</EngineTuning>"
    )
    ht_exh = (
        b'<Soundbank name="EXH.fsb"><ExhaustL>'
        b'<Loop wavebankindex="0" rpm_min="500" rpm_sample="1000" rpm_max="3000" volume="0.8"/>'
        b'<Loop wavebankindex="1" rpm_min="2000" rpm_sample="4000" rpm_max="6500" volume="0.9"/>'
        b"</ExhaustL></Soundbank>"
    )
    fsb_bytes = _fsb(["E0", "E1"])
    fsb = fa.parse_fsb(fsb_bytes)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        missing_vgm = root / "does-not-exist" / "vgmstream-cli.exe"
        cache = root / "cache"
        wav_dir = cache / "fm4" / "EXH"
        fsb_path = cache / "fm4" / "EXH.fsb"
        fsb_path.parent.mkdir(parents=True, exist_ok=True)
        fsb_path.write_bytes(fsb_bytes)

        # Missing cache dir + missing vgmstream -> LookupError
        try:
            es._decoded(fsb_path, fsb, wav_dir, str(missing_vgm))
        except LookupError as err:
            assert "vgmstream-cli not found" in str(err)
        else:
            raise AssertionError("expected LookupError when cache dir is missing")

        # Incomplete cache dir (1 of 2 WAVs) + missing vgmstream -> LookupError
        _write_test_wav(wav_dir / "00_E0.wav")
        try:
            es._decoded(fsb_path, fsb, wav_dir, str(missing_vgm))
        except LookupError as err:
            assert "vgmstream-cli not found" in str(err)
        else:
            raise AssertionError("expected LookupError when cached WAVs are incomplete")

        # Complete cache dir (2 of 2 WAVs) + missing vgmstream -> succeeds without calling vgmstream_path
        _write_test_wav(wav_dir / "01_E1.wav")
        with mock.patch.object(fa, "vgmstream_path", side_effect=AssertionError("should not probe vgmstream")):
            got = es._decoded(fsb_path, fsb, wav_dir, str(missing_vgm))
            assert [p.name for p in got] == ["00_E0.wav", "01_E1.wav"]

        # End-to-end forza_engine() with complete cached WAVs and absent default vgmstream
        disc = _disc(
            root / "fm4 disc 1.iso",
            FM4,
            1,
            2,
            files={
                f"{ENGINES}/enginetuning.zip": _zip({"TST_Cache_12_ET.xml": et_xml}),
                f"{ENGINES}/harmonictuning.zip": _zip({"EXH_HT.xml": ht_exh}),
                f"{LOD1}/EXH.fsb": fsb_bytes,
            },
        )
        with mock.patch.object(fa, "DEFAULT_VGMSTREAM", missing_vgm):
            forza = es.forza_engine("TST_Cache_12", "fm4", [disc], cache, emissions=["Exhaust"])
            assert len(forza["emissions"]["Exhaust"]["loops"]) == 2
            # Removing one cached WAV causes forza_engine() to raise LookupError again
            (wav_dir / "01_E1.wav").unlink()
            try:
                es.forza_engine("TST_Cache_12", "fm4", [disc], cache, emissions=["Exhaust"])
            except LookupError as err:
                assert "vgmstream-cli not found" in str(err)
            else:
                raise AssertionError("expected LookupError when cached WAV is removed")


def test_car_namespace_and_fresh_ids_are_id_neutral_and_disjoint():
    ns_fh1 = es.car_namespace("FH1", "NIS_370Z_10")
    ns_fm4 = es.car_namespace("FM4", "NIS_370Z_10")
    ns_other = es.car_namespace("FH1", "MAZ_RX7_97")
    assert 1 <= ns_fh1 <= es.ID_NAMESPACE_MAX
    assert ns_fh1 == es.car_namespace("fh1", "NIS_370Z_10")
    assert len({ns_fh1, ns_fm4, ns_other}) == 3

    olds = [0x1000 + i for i in range(250)]
    m_a = es.fresh_ids(ns_fh1, "dsfforza:227", olds, reserved=set())
    m_b = es.fresh_ids(ns_fm4, "dsfforza:227", olds, reserved=set())
    assert len(set(m_a.values())) == len(olds)
    assert set(m_a.values()).isdisjoint(set(m_b.values()))
    assert all((v >> es.ID_LOCAL_BITS) == ns_fh1 for v in m_a.values())
    # Reserved IDs inside the slice are skipped cleanly.
    hit = next(iter(m_a.values()))
    m_avoid = es.fresh_ids(ns_fh1, "dsfforza:227", olds, reserved={hit})
    assert hit not in set(m_avoid.values()) and len(set(m_avoid.values())) == len(olds)
    # Out-of-range namespace or exhausted slice raises ValueError.
    for bad_ns in (0, -1, es.ID_NAMESPACE_MAX + 1):
        try:
            es.fresh_ids(bad_ns, "t", [1], set())
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for namespace {bad_ns}")
    try:
        es.fresh_ids(1, "t", list(range(1, (1 << es.ID_LOCAL_BITS) + 2)), set())
    except ValueError as err:
        assert "exhausted" in str(err)
    else:
        raise AssertionError("expected ValueError when slice is exhausted")


def test_package_delattr_syncs_with_submodules_on_patch_cleanup():
    orig = es._decoded
    sentinel = object()
    try:
        del es._decoded
        assert "_decoded" not in es.__dict__
        assert "_decoded" not in es.forza.__dict__
        with mock.patch.object(es, "_decoded", sentinel, create=True):
            assert es._decoded is sentinel
            assert es.forza._decoded is sentinel
        assert "_decoded" not in es.__dict__
        assert "_decoded" not in es.forza.__dict__
    finally:
        es._decoded = orig
    assert es._decoded is orig
    assert es.forza._decoded is orig
