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


@dataclass
class Motor:
    volume: float
    layers: dict[str, list[Voice]]
    waves: dict[int, Path]
    alone: bool


def _has_motor(car, isos, cache, package):
    """Stock FM4 powertrain, including a DLC car's own database patch."""
    from dsfforza.build import forza_roster, port_car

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
        if not _has_motor(car, isos, cache, package):
            return None
    elif not (alone and out["idle"] == 0 and et.settings.get("num_cylinders") == "0"):
        # FH1's traffic source lacks a stock motor row. Require the complete
        # electric ET used on both discs, never a single NA emission (Prius).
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


def event(data: bytes, fsb: fa.Fsb) -> dict[str, list[Voice]]:
    """Read the two shipped ElectricEngine layouts, not arbitrary Designer projects."""
    if len(data) != 3191 or data[:8] != b"FEV1\0\0@\0" or data[0x5DD:0x5E9] != b"ElectricRPM\0":
        raise ValueError("unsupported ElectricEngine FEV")
    top = struct.unpack_from("<f", data, 0x5F1)[0]
    if top != 16000 or len(fsb.subsongs) != 8:
        raise ValueError("unexpected ElectricRPM range or FSB count")
    # Sound definitions end with the length-prefixed bank name, FSB index and duration.
    # Definition order is NOT bank order (12500 sorts before 3500).
    marker = struct.pack("<I", 15) + b"ElectricEngine\0"
    indices = [struct.unpack_from("<I", part)[0] for part in data[0x817:].split(marker)[1:] if len(part) >= 8]
    names = [s[4:].removesuffix(".wav") for s in fa.fev_strings(data) if s.startswith("wav/")]
    if sorted(indices) != list(range(8)) or len(names) != 8:
        raise ValueError("invalid ElectricEngine wave references")
    result = {}
    # B is the only set the AI hears. Give it the direct layer. A adds the wet layer.
    for name, base, at in (("B", 0x26F, 0x37B), ("A", 0x42D, 0x52D)):
        gains = [struct.unpack_from("<ff", data, at + k * 12) for k in range(3)]
        areas = [_INSTANCE.unpack_from(data, base + k * _INSTANCE.size) for k in range(4)]
        result[name] = _voices(areas, gains, top, indices, names, fsb)
    if sorted(v.index for layer in result.values() for v in layer) != list(range(8)):
        raise ValueError("incomplete ElectricEngine layers")
    return result


def _voices(areas, gains, top, indices, names, fsb):
    voices = []
    for k, (definition, start, width, auto, ref) in enumerate(areas):
        if definition >= len(indices) or auto != 1 or not start < ref < start + width:
            raise ValueError("invalid ElectricEngine region")
        index = indices[definition]
        rpm = round(ref * top)
        # FSB4 names stop after 29 characters. The FEV retains the full RPM.
        if names[definition][:29] != fsb.subsongs[index].name or f"_{rpm}_" not in names[definition]:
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
        if any(a[0] >= b[0] for a, b in itertools.pairwise(curve)):
            raise ValueError("non-increasing motor crossfade")
        voices.append(Voice(index, rpm, curve))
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


def _clone_voices(bank, prototype, voices, media, volume, ids):
    result = {}
    for v in voices:
        # Sound starts with plugin, stream, source ID (wwise_bank.parse_object).
        body = bytearray(prototype.body)
        struct.pack_into("<I", body, 8, media[v.index])
        sound = wb.HircObject(2, next(ids), bytes(body), prototype.info.copy())
        bank.set_volume(sound, 20 * math.log10(volume))
        bank.objects.append(sound)
        result[sound.id] = v
    return result


def _media(bank, motor, ids, decoded):
    template = wb.Wem.parse(bank.media[0][1])
    media, rows = {}, {}
    for name, voices in motor.layers.items():
        rows[name] = []
        for k, v in enumerate(voices):
            x, rate = es.read_wav(motor.waves[v.index])
            # Whole XMA loops, as in the FSB. Retain their relative levels.
            pcm = np.clip(np.round(es.to_bank_rate(x, rate) * 32768), -32768, 32767).astype(int)
            wem = template.with_data(wb.encode_ima_many([pcm], lookahead=True)[0], es.RATE)
            media[v.index] = next(ids)
            raw = wem.build()
            bank.media.append([media[v.index], raw])
            label = motor.waves[v.index].stem
            decoded.append((f"{name}_motor_{v.rpm}_{label}.wav", wem.pcm_arrays()[0].astype(float) / 32768))
            rows[name].append(
                {
                    "slot": k,
                    "template_rpm": None,
                    "forza": label,
                    "rpm": v.rpm,
                    "seconds": len(pcm) / es.RATE,
                    "bytes": len(raw),
                }
            )
    return media, rows


def install(bank, sets, motor, decoded):
    """Add motor voices alongside hybrids' petrol loops, replacing them entirely for EVs."""
    used = es.bank_ids(bank)
    # Temporary unique IDs, remapped along with every other ID by fresh_ids.
    ids = (i for i in range(1, 1 << 32) if i not in used)
    media, rows = _media(bank, motor, ids, decoded)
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
        voices = _clone_voices(bank, objs[children[0]], motor.layers[name], media, motor.volume, ids)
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
