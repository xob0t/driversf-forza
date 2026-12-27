"""Offline sweep synthesis and pitch-range inspection for vehicle banks."""

from __future__ import annotations

import struct

import numpy as np

from dsfforza.formats import wwise_bank as wb

from .constants import RATE, RPM
from .rtpc import _FADE_MAX, _voice_gain, _volume_curve, curve_at, curve_at_many
from .template import Slot, _ancestor_chain, _layer_vol_rtpcs, exterior_sound, loop_sets


def slot_curves(bank: wb.Bank, vsvh: bytes) -> dict[str, list[tuple[Slot, list, list | None]]]:
    """Set -> (slot, pitch points, crossfade points or None) per loop, from the Sound
    in the rpm layer with the most loops (the player's; AI layers hold a 4-loop
    subset with wide crossfades), else the first Sound of the slot."""
    objs = bank.by_id()
    xfade, width = {}, {}
    for o in bank.objects:
        for layer in o.info.get("layers", []):
            if layer["xfade_rtpc"] == RPM:
                for child, pts, _ in layer["assoc"]:
                    if len(layer["assoc"]) > width.get(child, 0):
                        xfade[child], width[child] = pts, len(layer["assoc"])
    out = {}
    for name, slots in loop_sets(bank, vsvh).items():
        rows = []
        for s in slots:
            snd = exterior_sound(bank, s, objs)
            pitch = next(rt["points"] for rt in snd.info["rtpcs"] if rt["rtpc"] == RPM and rt["param"] == 2)
            rows.append((s, pitch, xfade.get(snd.id)))
        out[name] = rows
    return out


def pitch_ranges(bank: wb.Bank, vsvh: bytes) -> dict[str, dict]:
    """Per set, over the bank's rpm range VSVH+94..+98: the pitch ratio each loop is
    played at while its crossfade gain is above -40 dB (min, max), the overall
    range ("pitch") and the range of the loudest loop at each rpm ("pitch_main")."""
    lo, hi = struct.unpack_from("<II", vsvh, 0x94)
    grid = np.linspace(lo, hi, 401)
    out = {}
    for name, rows in slot_curves(bank, vsvh).items():
        if not rows:  # The vanilla Volt (250) has no RPM loops.
            out[name] = {"pitch": None, "pitch_main": None, "loops": []}
            continue
        loops, all_ratios = [], []
        gains = np.array([_voice_gain(0, curve_at_many(xf, grid)) if xf else np.ones(len(grid)) for _, _, xf in rows])
        cents_arr = np.array([curve_at_many(pitch, grid) for _, pitch, _ in rows])
        active = gains.max(axis=0) > 0.01
        cols = np.flatnonzero(active) if active.any() else np.arange(len(grid))
        main = 2 ** (cents_arr[gains[:, cols].argmax(axis=0), cols] / 1200)
        for (s, pitch, _xf), gain in zip(rows, gains):
            live = grid[gain > 0.01]
            if not len(live):
                loops.append({"rpm": round(s.rpm), "pitch": None})
                continue
            ratios = [float(2 ** (curve_at(pitch, g) / 1200)) for g in (live[0], live[-1])]
            all_ratios += ratios
            loops.append(
                {
                    "rpm": round(s.rpm),
                    "pitch": [round(min(ratios), 3), round(max(ratios), 3)],
                    "rpm_range": [int(round(live[0])), int(round(live[-1]))],
                }
            )
        out[name] = {
            "pitch": [round(min(all_ratios), 3), round(max(all_ratios), 3)] if all_ratios else None,
            "pitch_main": [round(float(main.min()), 3), round(float(main.max()), 3)],
            "loops": loops,
        }
    return out


def render_sweep(bank: wb.Bank, vsvh: bytes, seconds=(1.0, 6.0, 1.0, 4.0, 1.0)) -> np.ndarray:
    """Idle, ramp to redline, hold, ramp down, idle over the bank's rpm range; both
    sets at full load, each loop pitched, crossfaded, and gain-staged by its Wwise
    Sound.volume, ancestor volumes, Layer vehicle_rpm param=0 RTPC (dB_96_3), and
    0.0 dB voice ceiling (Driver.exe 0x00c758d0..0x00c759a4)."""
    from dsfforza import _accel

    lo, hi = struct.unpack_from("<II", vsvh, 0x94)
    objs = bank.by_id()
    media = {m: wb.Wem.parse(w).pcm_arrays()[0].astype(np.float64) / 32768 for m, w in bank.media}
    n = int(sum(seconds) * RATE)
    t = np.arange(n) / RATE
    hold0, up, hold1, down, hold2 = seconds
    norm = np.interp(t, np.cumsum([0, hold0, up, hold1, down, hold2]), [0, 0, 1, 1, 0, 0])
    bank_rpm = lo + (hi - lo) * norm
    # Use every distinct float RPM. Pass integer indices to the native
    # mixer so each lookup hits a knot, even on steps and narrow handoffs.
    grid, sample = np.unique(bank_rpm.astype(np.float32), return_inverse=True)
    indices = np.arange(len(grid), dtype=np.float64)
    positions = sample.astype(np.float64)
    out = np.zeros(n)
    for rows in slot_curves(bank, vsvh).values():
        for s, pitch, xf in rows:
            snd = exterior_sound(bank, s, objs)
            anc_vol = sum(o.info.get("volume", 0.0) for o in _ancestor_chain(objs, snd.id)[1:])
            fade = curve_at_many(xf, grid) if xf else np.full(len(grid), _FADE_MAX, dtype=np.float64)
            live = fade > 0
            if not live.any():
                continue
            # Silent samples still advance phase but need no volume lookups.
            active = grid[live]
            db = np.full(len(active), snd.info["volume"] + anc_vol, dtype=np.float64)
            for rt in _layer_vol_rtpcs(objs, snd):
                db += _volume_curve(rt, active)
            gain = np.zeros(len(grid))
            gain[live] = _voice_gain(db, fade[live])
            cents = curve_at_many(pitch, grid)
            src = media[s.media]
            if _accel.sound_sweep_loop(positions, indices, None, gain, 2 ** (cents / 1200), src, out):
                continue
            out += _play(src, cents[sample]) * gain[sample]
    peak = float(np.abs(out).max())
    return out / peak * 0.9 if peak > 0.9 else out


def _play(src: np.ndarray, cents: np.ndarray) -> np.ndarray:
    """The loop `src` played at `cents` per output sample, linearly interpolated."""
    # A running sum of positive steps: np.fmod is `%` there (and quicker), and i0 < len(src).
    pos = np.fmod(np.cumsum(2 ** (cents / 1200)), len(src))
    i0 = pos.astype(int)
    frac = pos - i0
    i1 = i0 + 1
    i1[i1 == len(src)] = 0
    return src[i0] * (1 - frac) + src[i1] * frac
