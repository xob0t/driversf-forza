"""FH1/FM4 ElectricEngine event and the Wwise motor voices (research/engine-sound.md, #497)."""

from __future__ import annotations

import hashlib
import itertools
import math
import sqlite3
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza.convert import engine_sound as es
from dsfforza.formats import forza_audio as fa
from dsfforza.formats import wwise_bank as wb


@dataclass
class Voice:
    index: int
    rpm: int
    curve: list[tuple[float, float, int]]
    gain: float


@dataclass
class Motor:
    volume: float
    layers: dict[str, list[Voice]]
    waves: dict[int, Path]
    alone: bool


def _has_motor(car, isos, cache, package, sources):
    """Stock FM4 powertrain, including a DLC car's own database patch."""
    from dsfforza.build import forza_roster, port_car

    if package and not isos:
        configs = next((s.configs for s in sources if s.configs is not None), {})
        if car.lower() not in configs:
            raise LookupError(f"no cached DLC EngineConfigID for {car}")
        return configs[car.lower()] > 5  # same CCarDynamics check as the live database below
    if package:
        dbs, _, _ = forza_roster.pack_contents(forza_roster.Package(package))
    else:
        path = port_car.extract_gamedb(isos, "fm4", cache.parent)
        dbs = [sqlite3.connect(path)] if path else []
    try:
        for db in dbs:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='Data_Car'").fetchone():
                row = db.execute(
                    "SELECT EngineConfigID FROM Data_Car WHERE MediaName=? COLLATE NOCASE", (car,)
                ).fetchone()
                if row:
                    # CCarDynamics vt+400 > 5 (FM4 823d3908); List_EngineConfig.
                    return row[0] > 5
        return False
    finally:
        for db in dbs:
            db.close()


def _file(sources, name):
    for source in sources:
        for f in source.find_name(name):
            if f.path.lower().endswith("/cars/electricmotor/" + name):
                return f
    raise LookupError(f"no ElectricMotor/{name} on supplied discs")


def _matches_fm4_motor(et, out, volume):
    """Exact audio fields shared by all three FM4 motor-only sources and FH1's electric ET."""
    # FH1 traffic can have a conventional dynamics config. Only transfer
    # the FM4 route for the same source tuning, including a zero harmonic
    # gain curve. See "Electric and hybrid cars" in research/engine-sound.md.
    return (
        et.settings.get("num_cylinders") == "0"
        and (out["idle"], out["redline"], volume) == (0, 13999, 0.35)
        and et.global_volume == fa.VolumeCurve(x1=0, x2=0, y0=0, y1=0, y2=0)
    )


def read_motor(car, game, isos, package, sources, et, out, disabled, cache, vgmstream):
    """Resolve the separate event only for a complete electric or hybrid source."""
    alone = disabled == set(fa.EMISSIONS)
    if not alone:
        # Both hybrid HT sets have a muted prefix. A missing HT or FSB is not an EV.
        if not all(e in out["emissions"] for e in fa.EMISSIONS):
            return None
        if any(v["loops"][0].rpm_min <= out["idle"] for v in out["emissions"].values()):
            return None
    volume = float(et.volumes.get("ElectricMotorVolume", 0))
    if not 0 < volume <= 1 or "audio_rpm_idle" not in et.settings or out.get("et_substitute"):
        return None
    if game == "fm4":
        if not _has_motor(car, isos, cache, package, sources):
            return None
    elif not (game == "fh1" and alone and _matches_fm4_motor(et, out, volume)):
        return None
    fev = _file(sources, "electricengine.fev").read()
    fsb_file = _file(sources, "electricengine.fsb")
    data = fsb_file.read()
    fsb = fa.parse_fsb(data)
    layers = event(fev, fsb)
    path = cache / game / hashlib.sha256(data).hexdigest() / fsb_file.name
    if not path.exists():
        es.write_atomic(path, data)
    wavs = es._decoded(path, fsb, path.with_suffix(""), vgmstream)
    return Motor(volume, layers, {int(w.name.split("_", 1)[0]): w for w in wavs}, alone)


# Both discs use FEV1 0x400000, two layers of four 58-byte sound instances.
# Instance fields: definition, start, width, ... auto-pitch flag, normalized reference.
_INSTANCE = struct.Struct("<Hff12xIf28x")


def _definitions(data, fsb):
    """The two ElectricEngine projects share six property records across eight definitions."""
    # FEV1 SoundDef properties, 70 bytes each. Volume (+16) is linear.
    if struct.unpack_from("<I", data, 0x66B)[0] != 6 or struct.unpack_from("<I", data, 0x813)[0] != 8:
        raise ValueError("unexpected ElectricEngine definition counts")
    levels = [struct.unpack_from("<f", data, 0x67F + 70 * i)[0] for i in range(6)]
    if not all(0 < x <= 1 for x in levels):
        raise ValueError("invalid ElectricEngine definition volume")
    at = 0x817

    def string():
        nonlocal at
        if at + 4 > len(data):
            raise ValueError("truncated ElectricEngine definition")
        size = struct.unpack_from("<I", data, at)[0]
        at += 4 + size
        if not size or at > len(data) or data[at - 1]:
            raise ValueError("invalid ElectricEngine string")
        return data[at - size : at - 1].decode("ascii")

    defs = []
    for _ in fsb.subsongs:
        string()  # SoundDef name
        if at + 16 > len(data):
            raise ValueError("truncated ElectricEngine wave")
        prop, count, kind, weight = struct.unpack_from("<4I", data, at)
        at += 16
        name = string().removeprefix("wav/").removesuffix(".wav")
        if (
            prop >= len(levels)
            or (count, kind, weight) != (1, 0, 100)
            or string() != "ElectricEngine"
            or at + 8 > len(data)
        ):
            raise ValueError("unsupported ElectricEngine wave")
        index = struct.unpack_from("<I", data, at)[0]
        at += 8  # FSB index, duration in ms
        defs.append((index, name, levels[prop]))
    if sorted(index for index, _, _ in defs) != list(range(8)):
        raise ValueError("invalid ElectricEngine wave references")
    return defs


def event(data: bytes, fsb: fa.Fsb) -> dict[str, list[Voice]]:
    """Read the two shipped ElectricEngine layouts, not arbitrary Designer projects."""
    if len(data) != 3191 or data[:8] != b"FEV1\0\0@\0" or data[0x5DD:0x5E9] != b"ElectricRPM\0":
        raise ValueError("unsupported ElectricEngine FEV")
    top = struct.unpack_from("<f", data, 0x5F1)[0]
    if top != 16000 or len(fsb.subsongs) != 8:
        raise ValueError("unexpected ElectricRPM range or FSB count")
    # Both shipped projects have unity master, event, full-load Throttle
    # endpoints and instance multipliers. Reject layouts with extra gain.
    unity = [0x161, 0x1DD, 0x3CF, 0x581]
    unity.extend(base + k * _INSTANCE.size + 38 for base in (0x26F, 0x42D) for k in range(4))
    if any(struct.unpack_from("<f", data, at)[0] != 1 for at in unity):
        raise ValueError("unsupported ElectricEngine gain")
    defs = _definitions(data, fsb)
    result = {}
    # B is the only set the AI hears. Give it the direct layer. A adds the wet layer.
    for name, base, at in (("B", 0x26F, 0x37B), ("A", 0x42D, 0x52D)):
        gains = [struct.unpack_from("<ff", data, at + k * 12) for k in range(3)]
        areas = [_INSTANCE.unpack_from(data, base + k * _INSTANCE.size) for k in range(4)]
        result[name] = _voices(areas, gains, top, defs, fsb)
    if sorted(v.index for layer in result.values() for v in layer) != list(range(8)):
        raise ValueError("incomplete ElectricEngine layers")
    return result


def _voices(areas, gains, top, defs, fsb):
    voices = []
    for k, (definition, start, width, auto, ref) in enumerate(areas):
        if definition >= len(defs) or auto != 1 or not start < ref < start + width:
            raise ValueError("invalid ElectricEngine region")
        index, name, gain = defs[definition]
        rpm = round(ref * top)
        # FSB4 names stop after 29 characters. The FEV retains the full RPM.
        if name[:29] != fsb.subsongs[index].name or f"_{rpm}_" not in name:
            raise ValueError("unexpected electric wave")
        # Keep the Designer overlaps, with DSF's sine in / reciprocal out and
        # 0..255 layer gains. Both throttle curves reach unity at full load.
        level = gains[-1][1]
        if k == 0:
            points = [(x, y, 4) for x, y in gains if x >= start]
            if start > 0:
                points.insert(0, (start, 0.0, 4))
        else:
            prev = areas[k - 1]
            points = [(start, 0.0, 1), (prev[1] + prev[2], level, 4)]
        if k + 1 < len(areas):
            points.extend([(areas[k + 1][1], level, 7), (start + width, 0.0, 9)])
        else:
            points.append((start + width, level, 9))
        curve = [(x * top, y * 255, shape) for x, y, shape in points]
        if k == 0 and curve[0] == (0.0, 0.0, 4):
            # Driver.exe FUN_00552920 / FUN_00554230 require VSVH+0x94 != 0, so zero-idle
            # motor banks sit at vehicle_rpm = 1 at standstill; keep gain exact 0.0 there.
            curve[0] = (1.0, 0.0, 4)
        if any(a[0] >= b[0] for a, b in itertools.pairwise(curve)):
            raise ValueError("non-increasing motor crossfade")
        voices.append(Voice(index, rpm, curve, gain))
    return voices


def _array(values):
    return struct.pack(f"<I{len(values)}I", len(values), *values)


def _change_children(obj, voices, *, replace):
    """v48 LayerContainer: counted children, then layers ending in counted associations."""
    old = obj.info["children"]
    (layer,) = obj.info["layers"]
    assoc = layer["assoc"]
    if set(old) != {sid for sid, _, _ in assoc}:
        raise ValueError("motor requires a single layer covering its children")
    # Each association starts with its child ID and u32 knot count.
    offset = assoc[0][2] - 12
    prefix = obj.body[:offset]
    if prefix.count(_array(old)) != 1:
        raise ValueError("ambiguous LayerContainer children")
    children = ([] if replace else old) + list(voices)
    prefix = prefix.replace(_array(old), _array(children))
    curves = [] if replace else [(sid, pts) for sid, pts, _ in assoc]
    curves.extend((sid, voice.curve) for sid, voice in voices.items())
    obj.body = (
        prefix
        + struct.pack("<I", len(curves))
        + b"".join(
            struct.pack("<II", sid, len(pts)) + b"".join(struct.pack("<ffI", *p) for p in pts) for sid, pts in curves
        )
    )


def _pitch(obj):
    return next(rt for rt in obj.info["rtpcs"] if rt["rtpc"] == es.RPM and rt["param"] == 2)


def has_motor_layers(bank, sets):
    """Recognize the shipped ElectricEngine pitch references and parameter limit in a rebuilt bank."""
    objects = bank.by_id()
    for slots in sets.values():
        # FEV references in both layers, also in the full wav/ definition names.
        refs = {
            round(s.recording) for s in slots if all(_pitch(objects[i])["points"][-1][0] == 16000 for i in s.sounds)
        }
        if not {3500, 5500, 9500, 12500} <= refs:
            return False
    return True


def _pitch_layer(objects, layer, voices):
    """Share knots between the added motor and any petrol voices playing with them."""
    # Below R / 16 the first pitch is already at the vanilla -4800 cent
    # clamp. The FEV parameter ends at 16000, even on DSF overrun.
    low = min(v.rpm for v in voices.values()) * 2 ** (-es.PITCH_LIMIT / 1200)
    top = max(v.curve[-1][0] for v in voices.values())
    members = {sid: (es.support(v.curve), len(_pitch(objects[sid])["points"])) for sid, v in voices.items()}
    grid = es.shared_grid(members, (low, top))
    if not grid:
        raise ValueError("motor pitch knots do not fit template")
    knots = {x for row in grid.values() for x in row}
    knots.update(v.rpm for v in voices.values())
    # Use the serialized float32 boundaries. Testing an unrounded FEV
    # product against the stored knot can lose the first point of a fade.
    for sid, curve, _ in layer["assoc"]:
        knots.update(x for x, _, _ in curve)
        if sid not in voices:
            knots.update(x for x, _, _ in _pitch(objects[sid])["points"])
    for sid, curve, _ in layer["assoc"]:
        obj = objects[sid]
        rt = _pitch(obj)
        rpm = voices[sid].rpm if sid in voices else round(es.recording_rpm(rt["points"]))
        a, b = es.support(curve)
        end = top if sid in voices else rt["points"][-1][0]
        # Crossing zero cents keeps even out-of-range recordings identifiable.
        xs = {0, rpm, end} | {x for x in knots if a <= x <= b and x <= end}
        xs = sorted({float(np.float32(x)) for x in xs})
        # v48 RTPC: u16 count immediately precedes the (x, y, shape) triples.
        packed = struct.pack("<H", len(xs)) + b"".join(struct.pack("<ffI", x, es.cents(x, rpm), 4) for x in xs)
        at = rt["at"]
        obj.body = obj.body[: at - 2] + packed + obj.body[at + 12 * len(rt["points"]) :]


def _clone_voices(bank, prototype, voices, media, rows, ids):
    result = {}
    for v, row in zip(voices, rows, strict=True):
        # Sound starts with plugin, stream, source ID (wwise_bank.parse_object).
        body = bytearray(prototype.body)
        struct.pack_into("<I", body, 8, media[v.index])
        sound = wb.HircObject(2, next(ids), bytes(body), prototype.info.copy())
        bank.set_volume(sound, row["sound_volume_db"])
        bank.objects.append(sound)
        result[sound.id] = v
    return result


@dataclass
class Recording:
    raw: bytes
    samples: np.ndarray
    seconds: float
    source_db: float
    wav_db: float


def encode(bank, motor):
    """Measure headroom before the common petrol + motor level is chosen."""
    template = wb.Wem.parse(bank.media[0][1])
    recordings = {}
    for v in itertools.chain.from_iterable(motor.layers.values()):
        x, rate = es.read_wav(motor.waves[v.index])
        # Whole XMA loops. Use the signed PCM range for headroom under
        # Wwise's 0 dB ceiling, then restore the source RMS below.
        source = es.to_bank_rate(x, rate)
        peak = np.abs(source).max()
        if not peak:
            raise ValueError("silent ElectricEngine recording")
        pcm = np.round(source / peak * 32767).astype(int)
        wem = template.with_data(wb.encode_ima_many([pcm], lookahead=True)[0], es.RATE)
        samples = wem.pcm_arrays()[0].astype(float) / 32768
        recordings[v.index] = Recording(
            wem.build(),
            samples,
            len(pcm) / es.RATE,
            20 * math.log10(es.rms(source) * motor.volume * v.gain),
            20 * math.log10(es.rms(samples)),
        )
    return recordings


def _levels(recording, anchor_db, parent_db):
    """Keep the original signal's level through IMA and the DSF exterior parent chain."""
    target = recording.source_db + anchor_db
    wav_db = recording.wav_db
    # DSF's voice ceiling and tenths of a dB, as in engine_sound._apply_volume_mix.
    # Use the same initial volume for the interior and traffic copies. Their
    # offsets relative to Player Exterior are authored by DSF.
    sound_db = max(es.VOLUME_MIN_DB, round(min(0.0, target - wav_db) - parent_db, 1))
    return {
        "anc_vol_ext_db": round(parent_db, 2),
        "sound_volume_db": sound_db,
        "target_eff_db": round(target, 2),
        "effective_db": round(wav_db + min(0, sound_db + parent_db), 2),
    }


def _media(bank, motor, ids, decoded, anchor_db, parents, recordings):
    media, rows = {}, {}
    for name, voices in motor.layers.items():
        rows[name] = []
        for k, v in enumerate(voices):
            recording = recordings[v.index]
            media[v.index] = next(ids)
            bank.media.append([media[v.index], recording.raw])
            label = motor.waves[v.index].stem
            decoded.append((f"{name}_motor_{v.rpm}_{label}.wav", recording.samples))
            rows[name].append(
                {
                    "slot": k,
                    "template_rpm": None,
                    "forza": label,
                    "rpm": v.rpm,
                    "seconds": recording.seconds,
                    "bytes": len(recording.raw),
                    "definition_gain": v.gain,
                    **_levels(recording, anchor_db, parents[name]),
                }
            )
    return media, rows


def install(bank, sets, motor, decoded, anchor_db, recordings):
    """Add motor voices alongside hybrids' petrol loops, replacing them entirely for EVs."""
    used = es.bank_ids(bank)
    # Temporary unique IDs, remapped along with every other ID by fresh_ids.
    ids = (i for i in range(1, 1 << 32) if i not in used)
    # All clones use the first Sound's routing in each layer. Its RPM
    # volume RTPC has already been zeroed by retune.
    parents = {name: es.slot_mix_info(bank, slots[0], 1.0)[0] for name, slots in sets.items()}
    media, rows = _media(bank, motor, ids, decoded, anchor_db, parents, recordings)
    owners = {sid: name for name, slots in sets.items() for slot in slots for sid in slot.sounds}
    objs = bank.by_id()
    covered = set()
    added = {}
    for obj in objs.values():
        children = obj.info.get("children", [])
        if not owners.keys() & set(children):
            continue
        if len(obj.info.get("layers", [])) != 1 or obj.info["layers"][0]["xfade_rtpc"] != es.RPM:
            raise ValueError("motor requires RPM layer children")
        names = {owners.get(c) for c in children}
        if None in names or len(names) != 1:
            raise ValueError("mixed motor layer")
        name = names.pop()
        voices = _clone_voices(bank, objs[children[0]], motor.layers[name], media, rows[name], ids)
        _change_children(obj, voices, replace=motor.alone)
        covered.update(children)
        added[obj.id] = voices
    if covered != owners.keys():
        raise ValueError("incomplete motor routing")
    if motor.alone:
        remove = {s.media for slots in sets.values() for s in slots}
        bank.objects = [o for o in bank.objects if o.id not in owners]
        bank.media = [m for m in bank.media if m[0] not in remove]
    bank.reparse()
    objs = bank.by_id()
    for oid, voices in added.items():
        _pitch_layer(objs, objs[oid].info["layers"][0], voices)
    bank.reparse()
    return rows
