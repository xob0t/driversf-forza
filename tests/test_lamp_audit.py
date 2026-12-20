"""Multi-state DSF vs Forza lamp audit oracle metrics, taxonomy, and CLI.

uv run python -m tests lamp_audit
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np

from dsfforza import cli
from dsfforza.game import car_render as cr
from dsfforza.harness import forza_render as fr
from dsfforza.harness import lamp_audit as la
from dsfforza.harness import render_compare as rc


def _meta(**overrides) -> dict:
    base = {
        "game": "FM4",
        "techniques": ["tail_light"],
        "has_detail_glass": False,
        "has_lights_glass": False,
        "has_plain_glass": False,
        "has_lights_gls": False,
        "has_lights_gls_noemit": False,
        "has_reflector": False,
        "has_fog": False,
        "has_drl": False,
        "has_slorange": False,
        "max_brake_lin": 4.95,
        "max_reverse_lin": 1.0,
        "lights_glass_max_op": None,
        "dsf_has_optics_mul": False,
        "dsf_has_optics_refl": False,
        "dsf_has_optics_cover": False,
        "dsf_has_cover_emit_map": False,
        "dsf_cover_behind_lens": False,
        "dsf_lamp_types": [[0x18, 6]],
        "dsf_non_lamp_frac": 0.0,
    }
    base.update(overrides)
    return base


def test_cabin_stop_lamp_is_checked_separately_even_when_small_or_hidden():
    assert fr.region_of("interior", "tail_light", "textured", "lights", False) == (fr.REAR_LAMPS, "tail")
    assert fr.region_of("interior", "reflector", "textured", "lights", False) == (fr.CABIN, "")
    origins = [
        fr.Origin("interior", "tail_light", fr.REAR_LAMPS, "tail"),
        fr.Origin("taillightR", "tail_light", fr.REAR_LAMPS, "tail"),
    ]
    pos = np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[2, 0, 0], [3, 0, 0], [2, 1, 0]]], float)
    ref = SimpleNamespace(pos=pos, tag=np.array([0, 1]))
    ours = SimpleNamespace(pos=pos[:, ::-1] + 0.0001, lamp=np.array([-1, 0]), lamps=[cr.LampInfo(2, 6)])
    inp = SimpleNamespace(ours=ours, ref=ref, origins=origins)
    frame = SimpleNamespace(view=SimpleNamespace(width=2, height=1), tri=np.array([0, 1]), layers=[])
    glow = np.ones((1, 2, 3))
    dark = glow.copy()
    dark[0, 0] = 0

    def audit(delta, mask=la.MASK_BRAKE):
        metrics, flags = {}, []
        la._audit_cabin_lamp(inp, frame, mask, delta, glow, metrics, flags)
        return metrics["cabin"], [f["what"] for f in flags]

    assert audit(dark)[1] == ["dead_cabin_lamp"]
    frame.tri[0] = -1
    assert audit(dark)[1] == ["dead_cabin_lamp"]  # absent geometry even if the reference is hidden
    ours.lamp[0] = 0
    assert audit(dark)[1] == []
    frame.tri[0] = 0
    assert audit(dark)[1] == ["dead_cabin_lamp"]  # bound but blocked
    assert audit(glow) == ({"triangles": 1, "bound": 1, "ref_lit_px": 1, "responding_px": 1}, [])
    ours.lamps[0] = cr.LampInfo(8, 8)
    assert audit(glow)[1] == ["dead_cabin_lamp"]  # reverse slot cannot brake
    origins[0] = fr.Origin("interior", "reverse_light", fr.REAR_LAMPS, "reverse")
    assert audit(glow, la.MASK_REV)[1] == []
    ours.lamp[0] = -1
    assert audit(glow, la.MASK_REV)[1] == ["dead_cabin_lamp"]  # adjacent bulb still lights the area


def test_identical_off_and_lit_states_raise_no_flags():
    h, w = 60, 80
    roi = np.zeros((h, w), bool)
    roi[10:50, 10:70] = True
    rng = np.random.default_rng(7)
    base = np.full((h, w, 3), 0.05, np.float32)
    base[roi] = rng.uniform(0.04, 0.35, size=(int(roi.sum()), 3))
    pmap = np.full((h, w), rc.PID["lights"], np.uint8)

    m_off = la.score_off_state(base, base, roi, roi, pmap)
    assert m_off["dE_mean"] == 0.0 and m_off["ssim"] == 1.0 and m_off["missing_frac"] == 0.0
    assert la._off_flags("rear", m_off, _meta()) == []

    lit = base.copy()
    lit[20:40, 20:60, 0] += 1.5
    m_lit = la.score_lit_state(lit, base, lit, base, roi, mode="direct")
    assert m_lit["dead_frac"] == 0.0 and m_lit["bleed_frac"] == 0.0 and m_lit["iou"] == 1.0
    assert m_lit["spatial_corr"] > 0.99 and m_lit["hue_err_deg"] == 0.0 and m_lit["chroma_err"] == 0.0
    assert la._lit_flags("rear", "brake", m_lit, _meta()) == []


def test_brake_contrast_keeps_dim_increments_and_a_stuck_port():
    # A bright tail can pass the brake-vs-off comparison while stuck at full brightness.
    # The other pixels are a steady position light, an unlit chamber and a non-lamp.
    mask = np.array([[True, True, True, False]])
    off = np.zeros((1, 4, 3), np.float32)
    run, brake = off.copy(), off.copy()
    run[0, :, 0] = [0.4, 0.5, 0.0, 0.1]
    brake[0, :, 0] = [0.42, 0.5, 0.0, 0.9]
    m = la._brake_contrast(mask, off, run, brake, off, brake, brake)
    assert m["pixels"] == m["ref_running_px"] == 1
    assert m["ref"]["delta_linear_r"] == 0.02
    assert m["ref"]["delta_r8"] > 0
    assert m["ours"]["delta_linear_r"] == m["ours"]["delta_r8"] == 0
    assert la._brake_contrast(mask, off, run, run, off, run, brake) == {"pixels": 0}


def test_brake_contrast_pairs_display_pixels_before_taking_signed_median():
    mask = np.ones((1, 3), bool)
    off = np.zeros((1, 3, 3), np.float32)
    run, brake = off.copy(), off.copy()
    run[0, :, 0] = [0.2, 0.4, 0.8]
    brake[0, :, 0] = [0.8, 0.2, 0.4]
    # A source without running emission (FM4) is measured against its actual dark state.
    m = la._brake_contrast(mask, off, off, brake, off, run, brake)
    assert m["pixels"] == 3 and m["ref_running_px"] == 0
    assert m["ref"]["delta_r8"] > 0
    assert m["ours"]["running_r8"] == m["ours"]["brake_r8"]
    assert m["ours"]["delta_r8"] < 0 and m["ours"]["delta_linear_r"] == -0.2


def test_grade_can_hide_a_real_linear_brake_response():
    # Pure red already reaches the end of the grade in both frames.
    running = np.array([[1.0, 0, 0]])
    brake = running * 2
    m = la._brake_response(np.zeros_like(running), running, brake)
    assert m["brake_r8"] == m["running_r8"] > m["off_r8"]
    assert m["delta_r8"] == 0 and m["delta_linear_r"] == 1


def test_diagonal_cover_stripe_triggers_spatial_mismatch():
    """Diagonal triangle / zebra-stripe split over a lights_glass chamber is caught cleanly."""
    h, w = 60, 80
    roi = np.zeros((h, w), bool)
    roi[10:50, 10:70] = True
    base = np.full((h, w, 3), 0.05, np.float32)
    ref = base.copy()
    ref[15:45, 15:65, 0] += 1.2
    ours = base.copy()
    # Cut out half the chamber diagonally + add stray diagonal band.
    yy, xx = np.mgrid[0:h, 0:w]
    diag = (yy - 15) > (xx - 15) * 0.6
    ours[(yy >= 15) & (yy < 45) & (xx >= 15) & (xx < 65) & diag, 0] += 1.2
    m = la.score_lit_state(ours, base, ref, base, roi, mode="direct")
    assert m["dead_frac"] > 0.35 or m["iou"] < 0.6
    flags = la._lit_flags("rear", "brake", m, _meta(has_lights_glass=True, dsf_has_optics_cover=True))
    assert any(f["what"] in ("dead_lamp", "spatial_mismatch") for f in flags), flags


def test_unlit_bleed_catches_distinct_fog_chamber():
    """A 100px unlit chamber glowing in running state (like #563 NIS_GTR_12 fogred) is caught."""
    h, w = 60, 80
    roi = np.zeros((h, w), bool)
    roi[10:50, 5:75] = True
    base = np.full((h, w, 3), 0.05, np.float32)
    ref = base.copy()
    ref[15:35, 10:35, 0] += 0.5  # left tail (500 px)
    ref[15:35, 45:70, 0] += 0.5  # right tail (500 px)
    ours = ref.copy()
    ours[35:45, 35:46, 0] += 0.5  # extra 110 px centre fog chamber glowing where Forza is off
    m = la.score_lit_state(ours, base, ref, base, roi, mode="direct")
    assert m["bleed_px"] >= 100 and m["bleed_frac"] >= 0.09
    flags = la._lit_flags("rear", "running", m, _meta(has_fog=True))
    assert any(f["what"] == "unlit_bleed" and la.RC_UNLIT_BLEED in f["root_causes"] for f in flags), flags


def test_white_vs_white_reverse_no_false_hue_while_white_vs_yellow_flags():
    """Warm white DSF reverse vs neutral white Forza reverse does not false-flag hue; yellow vs white does."""
    h, w = 40, 40
    roi = np.ones((h, w), bool)
    base = np.full((h, w, 3), 0.05, np.float32)
    ref_white = base.copy()
    ref_white[10:30, 10:30] += np.array([1.0, 1.0, 1.0], np.float32)
    ours_warm = base.copy()
    ours_warm[10:30, 10:30] += np.array([1.0, 0.958, 0.760], np.float32)  # DSF LAMP_COLOUR[8]
    m_rev = la.score_lit_state(ours_warm, base, ref_white, base, roi, mode="direct")
    assert m_rev["hue_err_deg"] == 0.0 and m_rev["chroma_err"] < 0.08
    assert la._lit_flags("rear", "reverse", m_rev, _meta()) == []

    # Selective yellow Forza headlamp vs white DSF headlamp (#416) -> chroma_err flags cleanly.
    ref_yellow = base.copy()
    ref_yellow[10:30, 10:30] += np.array([1.0, 0.95, 0.02], np.float32)
    m_yel = la.score_lit_state(ours_warm, base, ref_yellow, base, roi, mode="fm4_head_proxy")
    assert m_yel["chroma_err"] > 0.20
    flags = la._lit_flags("front", "running", m_yel, _meta(has_detail_glass=True))
    assert any(f["what"] == "hue_mismatch" for f in flags), flags


def test_small_chamber_and_hdr_hotspot_thresholds():
    """Small (<5% ROI) indicator keeps non-zero p95, and HDR hotspot doesn't hide covered glow."""
    h, w = 80, 100
    roi = np.ones((h, w), bool)  # 8,000 px
    base = np.full((h, w, 3), 0.02, np.float32)
    ref = base.copy()
    ref[10:20, 10:20, 0] += 1.0  # 100 px = 1.25% of ROI
    ours = ref.copy()
    m = la.score_lit_state(ours, base, ref, base, roi, mode="direct")
    assert m["ref_p95"] >= 0.99 and m["ours_p95"] >= 0.99 and m["brightness_ratio"] == 1.0

    # HDR hotspot (50 linear on 10 px) beside covered lamp (0.4 linear on 200 px): covered lamp still lit!
    ref2 = base.copy()
    ref2[10:30, 10:20, 0] += 0.4  # 200 px covered glow
    ref2[10:12, 10:15, 0] += 50.0  # 10 px uncovered HDR spike
    m2 = la.score_lit_state(ref2, base, ref2, base, roi, mode="direct")
    assert m2["ref_lit_px"] == 200


def test_front_cover_blocked_and_cli_registration():
    """Front lights_glass crushing daytime 0x1D glow triggers front_cover_blocked; CLI registered."""
    assert "lamp_audit" in cli.TOOLS
    args = la.build_parser().parse_args(
        ["run", "--build", "b", "--out", "o", "--cars", "A,B", "--jobs", "2", "--resume"]
    )
    assert (args.cmd, args.cars, args.jobs, args.resume) == ("run", "A,B", 2, True)

    m = {
        "mode": "fm4_head_proxy",
        "ref_lit_px": 500,
        "ours_lit_px": 450,
        "dead_frac": 0.1,
        "bleed_frac": 0.0,
        "bleed_px": 0,
        "iou": 0.85,
        "spatial_corr": 0.85,
        "hue_err_deg": 0.0,
        "chroma_err": 0.05,
        "drl_p95": 0.03,
    }
    flags = la._lit_flags("front", "running", m, _meta(has_lights_glass=True, dsf_lamp_types=[[0x1D, 8]]))
    assert any(f["what"] == "front_cover_blocked" and la.RC_COVER_BLOCKED in f["root_causes"] for f in flags), flags

    summary, tax = la.summarize_results(
        [
            {
                "media": "CAR_A",
                "spool_id": 1,
                "game": "FM4",
                "rear_score": 2.0,
                "front_score": 1.0,
                "total_score": 3.0,
                "rear_flagged": True,
                "front_flagged": True,
                "worst_rear_state": "brake",
                "worst_front_state": "running",
                "root_causes": [la.RC_COVER_BLOCKED],
                "flags": flags,
                "views": {"rear": {"off": {}}, "front": {"off": {}, "running": m}},
            }
        ],
        Path("b"),
        1.5,
        (400, 225),
    )
    assert summary["audited"] == 1 and tax[la.RC_COVER_BLOCKED]["cars"] == 1
