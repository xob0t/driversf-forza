"""Volume staging, combustion/motor assembly, and full vehicle sound bank builds."""

from __future__ import annotations

import itertools
import json
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from dsfforza.formats import wwise_bank as wb

from .audio import _peak_normalize, rms, seamless, to_bank_rate, write_wav
from .checks import lint_bank, same_structure
from .constants import ENGINE_TYPE_FIELD, ENGINE_TYPES, EVENT_FIELDS, MAX_SECONDS, RATE, VOLUME_MIN_DB
from .curves import pitch_error, retune
from .forza import pick_emissions, pick_loops
from .index import bank_ids, fresh_ids
from .preview import pitch_ranges, render_sweep
from .rtpc import _volume_curve, vehicle_rpm_span
from .template import Slot, loop_sets, set_media, slot_mix_info


@dataclass
class Sound:
    """A converted engine sound: the new SBAK and VSVH and what went into them."""

    sbak: bytes
    vsvh: bytes
    report: dict
    template_sbak: bytes
    template_vsvh: bytes
    decoded: list = field(default_factory=list)  # (wav name, float pcm) per new loop

    def write(self, out: Path) -> None:
        """SBAK.bin, VSVH.bin, report.json, wav/ and the two sweeps."""
        (out / "wav").mkdir(parents=True, exist_ok=True)
        for old in (out / "wav").glob("*.wav"):
            old.unlink()
        for name, pcm in self.decoded:
            write_wav(out / "wav" / name, pcm)
        # The template as the game would play it on this car (its own rpm range).
        write_wav(out / "sweep_template.wav", render_sweep(wb.Bank.parse(self.template_sbak), self.template_vsvh))
        write_wav(out / "sweep_new.wav", render_sweep(wb.Bank.parse(self.sbak), self.vsvh))
        (out / "SBAK.bin").write_bytes(self.sbak)
        (out / "VSVH.bin").write_bytes(self.vsvh)
        (out / "report.json").write_text(json.dumps(self.report, indent=1))


def _hybrid_anchor(anchor_db, recordings, petrol, decoded_rms):
    # Driver.exe 0x00c7594c clamps each voice at 0 dB. Reduce the shared
    # offset once so no recording needs more than its decoded RMS, keeping
    # the ratios between both engines even on the loudest templates.
    limit = min(r.wav_db - r.source_db for r in recordings.values())
    for name, rows in petrol.items():
        for (eff, _, _), wav in zip(rows, decoded_rms[name], strict=True):
            if eff > 0 and wav > 0:
                limit = min(limit, 20 * math.log10(wav / eff))
    return min(anchor_db, limit)


def _volume_knots(curve, idle, redline):
    """Project ThreePointCurve's x = c_rpm * r + c_thr at full load (0x82bad588)."""
    if not curve.c_rpm:
        return
    for x in (curve.x0, curve.x1, curve.x2):
        r = (x - curve.c_thr) / curve.c_rpm
        if not 0 <= r <= 1:
            continue
        rpm = idle + r * (redline - idle)
        # Repeated x can step. Eval holds y0 through x0 and takes y2 at x2.
        # Bracket the jump with adjacent Driver float inputs, leaving no
        # representable RPM on a fictitious ramp (FIA_595_68, LOT_Eleven_56).
        if x == curve.x0 == curve.x1 or x == curve.x1 == curve.x2:
            rounded = np.float32(rpm)
            right = float(rounded) < rpm
            if float(rounded) == rpm:
                right = (x == curve.x0) == (curve.c_rpm > 0)
            adjacent = float(np.nextafter(rounded, np.float32(math.inf if right else -math.inf)))
            if idle <= adjacent <= redline:
                yield adjacent
            rpm = float(rounded)
        yield rpm


def _rpm_volume_curve(dsp, gcv, idle, redline):
    """Peak and scaling-2 Layer points for the continuous full-load gain."""

    def factors(rpm):
        r = (rpm - idle) / (redline - idle)
        return dsp.eval(r, 1.0), gcv.eval(r, 1.0)

    samples = []

    def segment(lo, hi):
        d, g = factors(lo)
        end_d, end_g = factors(hi)
        dd, dg = end_d - d, end_g - g
        a = dd * dg  # G(t) = (d + dd*t)(g + dg*t), t in [0, 1].
        left, right = d * g, end_d * end_g
        if a and np.nextafter(np.float32(lo), np.float32(math.inf)) < np.float32(hi):
            vertex = -(dd * g + dg * d) / (2 * a)
            # For chord C, G/C - 1 = -a*t*(1-t)/C. Its maximum magnitude
            # is |a|/(sqrt(left)+sqrt(right))². Require <= half a Sound
            # step (0x00c7aa30, tenths of a dB), in the error's direction.
            limit = abs(10 ** (math.copysign(0.05, -a) / 20) - 1)
            split = lo + (hi - lo) * vertex
            if not (0 < vertex < 1 and np.float32(lo) < np.float32(split) < np.float32(hi)):
                split = (lo + hi) / 2 if abs(a) > limit * (math.sqrt(left) + math.sqrt(right)) ** 2 else None
            if split is not None:
                segment(lo, split)
                segment(split, hi)
                return
        samples.append((lo, left))

    # Projected knots can coincide at float precision (e.g. r = 0.3 / 0.3
    # versus (1 - 0.7) / 0.3). Preserve exact source positions for evaluation.
    projected = (*_volume_knots(dsp, idle, redline), *_volume_knots(gcv, idle, redline), idle, redline)
    knots = {np.float32(x): x for x in projected}
    for lo, hi in itertools.pairwise(sorted(knots.values())):
        segment(lo, hi)
    samples.append((redline, math.prod(factors(redline))))
    peak = max(gain for _, gain in samples)
    # 0x00c85800 negative branch in reverse. Type 4 linearly interpolates y,
    # hence linear amplitude. For a silent set Sound already carries the floor.
    return peak, [(x, wb.DB963_MAX * (gain / peak - 1) if peak else 0.0, 4) for x, gain in samples]


def _apply_volume_mix(
    bank: wb.Bank,
    sets: dict[str, list[Slot]],
    picked: dict[str, tuple],
    decoded_rms: dict[str, list[float]],
    tpl_mix: dict[str, list[tuple[float, float]]],
    forza: dict,
    recordings,
) -> tuple[float, dict[str, list[dict]], dict[str, list]]:
    """Keep the joint upper-half anchor at recording RPMs, then split each
    target between static Sound volume and the set's Layer RPM curve."""
    from dsfforza.formats import forza_audio as fa

    idle, redline = forza["idle"], forza["redline"]
    gcv_curve = forza.get("global_volume") or fa.IDENTITY_VOLUME_CURVE
    volumes, peaks = {}, {}
    forza_slot: dict[str, list[tuple[float, float, float]]] = {}
    tpl_upper, forza_upper = 0.0, 0.0
    for name, slots in sets.items():
        emission, _loops, chosen, raw_rms, _pcms = picked[name]
        dsp_curve = forza["emissions"][emission].get("dsp_volume") or fa.IDENTITY_VOLUME_CURVE
        # FH4 direct instruments have no ET volume fields. Hybrid motor
        # voices share the petrol layers and must not inherit their gain.
        if not forza.get("motor") and "global_volume" in forza:
            peaks[name], volumes[name] = _rpm_volume_curve(dsp_curve, gcv_curve, idle, redline)
        rows = []
        for loop, r_rms in zip(chosen, raw_rms):
            rpm_norm = max(0.0, min(1.0, (loop.rpm - idle) / (redline - idle))) if redline > idle else 0.0
            # Driver.exe FUN_00552920 (0x00552f62..0x00552fc0) sends vehicle_engineload=1.0
            # both at idle (< 1.1*p40) and on full throttle, and 0 of 122 templates have a
            # Volume(vehicle_engineload) RTPC (load is dynamic Parametric EQ only). Evaluating
            # Forza's curves at uniform throttle=1.0 preserves the true per-RPM contour without
            # baking an unphysical throttle=0 -> 1 step discontinuity between slot 0 and slot 1.
            dsp_g = dsp_curve.eval(rpm_norm, 1.0)
            gcv_g = gcv_curve.eval(rpm_norm, 1.0)
            rows.append((r_rms * loop.volume * dsp_g * gcv_g, dsp_g, gcv_g))
        forza_slot[name] = rows
        half = len(slots) // 2
        if half < len(slots):
            tpl_upper += sum(10.0 ** (eff_db / 10.0) for _, eff_db in tpl_mix[name][half:]) / (len(slots) - half)
            forza_upper += sum(eff * eff for eff, _, _ in rows[half:]) / (len(slots) - half)

    anchor_db = 10.0 * math.log10(tpl_upper / forza_upper) if tpl_upper > 0 and forza_upper > 0 else 0.0
    if recordings:
        anchor_db = _hybrid_anchor(anchor_db, recordings, forza_slot, decoded_rms)
    objs = bank.by_id()
    metrics: dict[str, list[dict]] = {}
    for name, slots in sets.items():
        set_rows = []
        _, _, chosen, raw_rms, _ = picked[name]
        layer_db = (
            _volume_curve({"scaling": 2, "points": volumes[name]}, np.array([loop.rpm for loop in chosen]))
            if name in volumes
            else np.zeros(len(slots))
        )
        for k, slot in enumerate(slots):
            anc_vol_ext = tpl_mix[name][k][0]
            eff, dsp_g, gcv_g = forza_slot[name][k]
            w_rms = decoded_rms[name][k]
            wav_db = 20.0 * math.log10(w_rms) if w_rms > 0 else VOLUME_MIN_DB
            target_eff = 20.0 * math.log10(eff) + anchor_db if eff > 0 else VOLUME_MIN_DB
            static = raw_rms[k] * chosen[k].volume * peaks[name] if name in volumes else eff
            v_sound = VOLUME_MIN_DB
            if static > 0:
                # 0x00c8bb51 adds Layer before 0x00c7593f caps the voice.
                # Positive demand at peak can cancel attenuation elsewhere.
                demand = 20.0 * math.log10(static) + anchor_db - wav_db
                if name not in volumes:
                    demand = min(0.0, demand)
                v_sound = max(VOLUME_MIN_DB, round((demand - anc_vol_ext) * 10.0) / 10.0)
            if v_sound == 0.0:
                v_sound = 0.0
            for sid in slot.sounds:
                bank.set_volume(objs[sid], v_sound)
            actual_eff = wav_db + min(0.0, v_sound + anc_vol_ext + float(layer_db[k]))
            set_rows.append(
                {
                    "sound_volume_db": round(v_sound, 1),
                    "target_eff_db": round(target_eff, 2),
                    "effective_db": round(actual_eff, 2),
                    "dsp_gain": round(dsp_g, 4),
                    "gcv_gain": round(gcv_g, 4),
                    "wav_rms_db": round(wav_db, 2),
                }
            )
        metrics[name] = set_rows
    return anchor_db, metrics, volumes


def _combustion(bank, vsvh, sets, forza, emissions, report, span, decoded, recordings):
    host_wavs = {m: wb.Wem.parse(w).pcm_arrays()[0].astype(np.float64) / 32768 for m, w in bank.media}
    objs = bank.by_id()
    tpl_mix = {
        name: [slot_mix_info(bank, s, rms(host_wavs[s.media]), objs, template=True) for s in slots]
        for name, slots in sets.items()
    }
    new_media, new_rpm = {}, {}
    idle, redline = forza["idle"], forza["redline"]
    lo_old, hi_old = report["template_rpm_range"]
    max_seconds = report["max_seconds"]
    template = wb.Wem.parse(bank.media[0][1])
    picked = {}  # per set: (emission, loops, chosen, raw_rms, 16-bit peak-normalized loops)
    for name, slots in sets.items():
        emission = emissions[name]
        loops = forza["emissions"][emission]["loops"]
        chosen = pick_loops(loops, len(slots), redline)
        cut = [seamless(l.pcm, l.rate, max_seconds, rpm=l.rpm) for l in chosen]
        resampled = [to_bank_rate(c, l.rate) for c, l in zip(cut, chosen)]
        raw_rms = [rms(r) for r in resampled]
        normed = [_peak_normalize(r) for r in resampled]
        pcms = [np.clip(np.round(x * 32767), -32768, 32767).astype(int) for x in normed]
        picked[name] = (emission, loops, chosen, raw_rms, pcms)
    # Check for slope overload inside IMA blocks, including away from loop boundaries.
    encoded = iter(wb.encode_ima_many([pcm for *_, pcms in picked.values() for pcm in pcms], lookahead=True))
    decoded_rms: dict[str, list[float]] = {}
    loop_rows: dict[str, list[dict]] = {}
    for name, slots in sets.items():
        emission, loops, chosen, _raw_rms, pcms = picked[name]
        rows, dec_rms = [], []
        for k, (slot, loop, pcm) in enumerate(zip(slots, chosen, pcms)):
            enc = next(encoded)
            wem = template.with_data(enc, RATE).build()
            new_media[slot.media] = wem
            new_rpm[slot.media] = float(loop.rpm)
            dec_pcm = wb.decode_ima_arrays(enc, 1)[0].astype(np.float64) * (1.0 / 32768.0)
            dec_rms.append(rms(dec_pcm))
            decoded.append((f"{name}{k}_{loop.rpm:05d}rpm_{loop.name}.wav", dec_pcm))
            rows.append(
                {
                    "slot": k,
                    "template_media": f"{slot.media:08x}",
                    "template_rpm": round(slot.rpm),
                    "forza": loop.name,
                    "rpm": loop.rpm,
                    "volume": loop.volume,
                    "seconds": round(len(pcm) / RATE, 3),
                    "bytes": len(wem),
                }
            )
        decoded_rms[name] = dec_rms
        loop_rows[name] = rows

    anchor_db, vol_metrics, volumes = _apply_volume_mix(bank, sets, picked, decoded_rms, tpl_mix, forza, recordings)
    report["anchor_db"] = round(anchor_db, 2)
    anchor_gain = round(10.0 ** (anchor_db / 20.0), 3)
    for name in sets:
        emission, loops, _chosen, _raw_rms, _pcms = picked[name]
        for row, vmet in zip(loop_rows[name], vol_metrics[name]):
            row.update(vmet)
        report["sets"][name] = {
            "emission": emission,
            "bank": forza["emissions"][emission]["bank"],
            "ht": forza["emissions"][emission]["ht"],
            "upgrade_level": forza["emissions"][emission].get("upgrade_level", "L0"),
            "dsp_source": forza["emissions"][emission].get("dsp_source", "identity"),
            "anc_vol_ext_db": round(tpl_mix[name][0][0], 2),
            "available": len(loops),
            "gain": anchor_gain,
            "loops": loop_rows[name],
        }

    bank.replace_media(new_media)
    # FH1 default.xex 0x82bc4f00..0x82bc4f34 mutes any loop below its HT rpm_min. Apply that
    # cutoff to a set's slot 0 when the other set or the separate electric motor covers idle.
    covers_idle = {name: picked[name][2][0].rpm_min <= idle for name in sets}
    slot0_min = {
        name: float(picked[name][2][0].rpm_min)
        for name in sets
        if not covers_idle[name] and (forza.get("motor") or any(covers_idle.values()))
    }
    report["curves"] = retune(
        bank,
        bytes(vsvh),
        sets,
        new_rpm,
        (lo_old, hi_old),
        (max(1, round(idle)), round(redline)),
        span,
        slot0_min=slot0_min or None,
        selected={name: chosen for name, (_, _, chosen, *_) in picked.items()},
        hybrid=bool(forza.get("motor")),
        volumes=volumes,
    )
    return anchor_db


def _install_motor(sbak, bank, sets, motor, decoded, anchor_db, report, emissions, recordings):
    from dsfforza.convert import electric_sound

    # Adding motor children changes the hierarchy. Check the original
    # template against the retuned bank before permitting that change.
    host = wb.Bank.parse(sbak)
    identity = {i: i for i in bank_ids(host, references=False)}
    problems = same_structure(host, bank, identity, host.bank_id)
    if problems:
        raise RuntimeError("invalid pre-motor structure: " + "; ".join(problems[:5]))
    rows = electric_sound.install(bank, sets, motor, decoded, anchor_db, recordings)
    report["motor"] = {
        "bank": "ElectricEngine.fsb",
        "volume": motor.volume,
        "anchor_db": round(anchor_db, 2),
        "layers": rows,
    }
    if motor.alone:
        for name, loops in rows.items():
            report["sets"][name] = {
                "emission": emissions[name],
                "bank": "ElectricEngine.fsb",
                "available": len(loops),
                "loops": loops,
                "gain": motor.volume,
            }
    return bank.build()


def build_sound(
    sbak: bytes,
    vsvh: bytes,
    forza: dict,
    *,
    namespace: int,
    reserved: set[int],
    tag: str,
    emissions: dict[str, str] | None = None,
    max_seconds: float = MAX_SECONDS[0],
    engine: int | None = None,
    bank_name: str | None = None,
    engine_rpm: tuple[float, float, float] | None = None,
) -> Sound:
    """The template bank (sbak, vsvh) with the Forza loops of `forza` (forza_engine).
    engine_rpm: the car's (p40, p42, p364), for the top of the vehicle_rpm range
    (vehicle_rpm_span); the car's p596 must be 0 (port_car.fit_forza_sound sets it)."""
    bank = wb.Bank.parse(sbak)
    host_snapshot = wb.Bank(
        [list(s) for s in bank.sections],
        [[m, b"1" if w else b""] for m, w in bank.media],
        [wb.HircObject(o.type, o.id, o.body, dict(o.info)) for o in bank.objects],
        bank.data_align,
    )
    template_vsvh = bytes(vsvh)
    vsvh = bytearray(vsvh)
    sets = loop_sets(bank, vsvh)
    if not sets["A"] or not sets["B"]:
        raise ValueError("template has no sample loop sets (granular or silent)")
    if set_media(bank, vsvh) - {s.media for v in sets.values() for s in v}:
        raise ValueError("template's loop sets play more media than their rpm loops (idle grains)")
    lo_old, hi_old = struct.unpack_from("<II", vsvh, 0x94)
    idle, redline = forza["idle"], forza["redline"]
    motor = forza.get("motor")
    if not (0 <= idle < 5000 and idle < redline < 15000) or (idle == 0 and not motor):
        raise ValueError(f"idle/redline {idle:g}/{redline:g} outside the VSVH+94/+98 rules")
    emissions = pick_emissions(forza, emissions)

    report = {
        "idle": idle,
        "redline": redline,
        "et": forza["et"],
        **({"et_substitute": forza["et_substitute"]} if forza.get("et_substitute") else {}),
        "template_rpm_range": [lo_old, hi_old],
        "max_seconds": max_seconds,
        "sets": {},
    }
    # Driver.exe FUN_00552920 and FUN_00554230 skip the (p40..p42) -> (VSVH+94..+98)
    # RPM mapping when VSVH+94 == 0, sending raw physics RPM instead. Clamp zero-idle
    # motor banks to 1 so 0 < VSVH+94 < 5000 stays active (research/engine-sound.md, #497).
    lo_new, hi_new = max(1, int(round(idle))), int(round(redline))
    span = vehicle_rpm_span(lo_new, hi_new, engine_rpm)
    report["vehicle_rpm_span"] = [round(span[0]), round(span[1])]
    from dsfforza.convert import electric_sound

    decoded = []
    recordings = electric_sound.encode(bank, motor) if motor else {}
    if motor and motor.alone:
        # The original motor signal is already relative to PCM full scale.
        # There is no simultaneous petrol track to rebase it against.
        anchor_db = 0.0
        # Warp the template's non-engine RTPCs and neutralize its layer volumes.
        report["curves"] = retune(bank, vsvh, {}, {}, (lo_old, hi_old), (lo_new, hi_new), span)
        # The vanilla Volt (250) has no throttle or backfire event IDs.
        for off in (0x14, 0x1C, 0x24, 0x28, 0x2C, 0x68, 0x6C, 0x70, 0x74, 0x78):
            struct.pack_into("<I", vsvh, off, 0)
    else:
        anchor_db = _combustion(bank, vsvh, sets, forza, emissions, report, span, decoded, recordings)
    structure = sbak
    if motor:
        structure = _install_motor(sbak, bank, sets, motor, decoded, anchor_db, report, emissions, recordings)
    struct.pack_into("<II", vsvh, 0x94, lo_new, hi_new)
    old_type = struct.unpack_from("<I", vsvh, ENGINE_TYPE_FIELD)[0]
    if engine is not None:
        struct.pack_into("<I", vsvh, ENGINE_TYPE_FIELD, engine)
    report["engine_type"] = {"template": old_type, "value": struct.unpack_from("<I", vsvh, ENGINE_TYPE_FIELD)[0]}
    report["engine_type"]["state"] = ENGINE_TYPES.get(report["engine_type"]["value"], "v8")

    # fresh IDs for the bank, every object, layer and embedded media
    old_bank = bank.bank_id
    ids = bank_ids(bank, references=False)
    mapping = fresh_ids(namespace, tag, ids, reserved)
    new_bank = mapping.pop(old_bank)
    bank.remap_ids(mapping, reparse=False)
    bank.set_bank_id(new_bank, (bank_name or tag)[:60])
    patched = []
    for off in EVENT_FIELDS:
        v = struct.unpack_from("<I", vsvh, off)[0]
        if v in mapping:
            struct.pack_into("<I", vsvh, off, mapping[v])
            patched.append(f"+{off:02X}")
    raw = bank.build()
    new = wb.Bank.parse(raw)
    problems = new.validate_parsed(raw)
    host_ref = wb.Bank.parse(structure) if motor else host_snapshot
    problems += same_structure(host_ref, new, mapping, old_bank)
    problems += lint_bank(new, bytes(vsvh))
    if problems:
        raise RuntimeError("rebuilt bank invalid: " + "; ".join(problems[:5]))
    report.update(
        bank_id=f"{new_bank:08x}",
        template_bank_id=f"{old_bank:08x}",
        id_namespace=namespace,
        ids_remapped=len(mapping) + 1,
        vsvh_fields_remapped=patched,
        sbak_bytes=len(raw),
        template_sbak_bytes=len(sbak),
        vsvh_rpm_range=[lo_new, hi_new],
        pitch=pitch_ranges(new, bytes(vsvh)),
        pitch_error=pitch_error(new, bytes(vsvh), span),
    )
    return Sound(raw, bytes(vsvh), report, sbak, template_vsvh, decoded)
