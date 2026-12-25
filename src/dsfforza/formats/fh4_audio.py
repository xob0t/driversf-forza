"""FH4 Steam FEV project metadata. See research/fh4-audio.md for the field evidence."""

import math
import struct
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def _short(data, at):
    return struct.unpack_from("<H", data, at)[0]


def _project(path):
    # Only read FEV metadata. The appended sample banks can be hundreds of MB.
    with path.open("rb") as stream:
        header = stream.read(40)
        if header[:4] != b"RIFF" or header[8:12] != b"FEV " or header[28:32] != b"LIST" or header[36:40] != b"PROJ":
            raise ValueError(f"{path.name}: expected FEV project")
        size = struct.unpack_from("<I", header, 32)[0] - 4
        if not 0 <= size <= path.stat().st_size - 40:
            raise ValueError(f"{path.name}: invalid project size")
        return stream.read(size)


def _chunks(data):
    pos = 0
    while pos + 8 <= len(data):
        tag, size = struct.unpack_from("<4sI", data, pos)
        if tag == bytes(4):
            return
        pos += 8
        if pos + size > len(data) or (tag == b"LIST" and size < 4):
            raise ValueError("Truncated FEV chunk")
        raw = data[pos : pos + size]
        if tag == b"LIST":
            yield raw[:4], raw[4:], True
        else:
            yield tag, raw, False
        pos += size + size % 2


def _records(data):
    result = defaultdict(list)
    for tag, raw, group in _chunks(data):
        if group and tag not in (b"WAIT", b"EVIT", b"GBUS", b"PMLO"):
            for key, values in _records(raw).items():
                result[key].extend(values)
        else:
            result[tag].append(raw)
    return result


def _names(data):
    # STDT radix tree. Internal links index contiguous child nodes, leaves
    # index the GUID table. Both the string and reference fields are u24.
    nodes = _short(data, 4) >> 1
    table = 8 + 8 * nodes
    count = _short(data, table) >> 1
    start = table + 4 + 16 * count
    strings = data[start + 4 : start + 4 + _short(data, start)]
    todo = [(0, "")]
    seen = set()
    result = {}
    while todo:
        index, prefix = todo.pop()
        if index in seen or index >= nodes:
            raise ValueError("Invalid STDT node")
        seen.add(index)
        offset, link = struct.unpack_from("<II", data, 8 + index * 8)
        offset &= 0xFFFFFF
        ref = link & 0xFFFFFF
        children = link >> 24
        if offset != 0xFFFFFF:
            prefix += strings[offset : strings.index(b"\0", offset)].decode()
        if children:
            todo.extend((i, prefix) for i in range(ref, ref + children))
        elif ref < count:
            at = table + 4 + 16 * ref
            result[data[at : at + 16]] = prefix
        else:
            raise ValueError("Invalid STDT event reference")
    if len(result) != count or len(seen) != nodes:
        raise ValueError("Incomplete STDT tree")
    return result


@dataclass(frozen=True)
class Layer:
    bank: Path
    stream: int
    start: float
    end: float
    rpm: float
    volume: float = 1.0


def _parameter(data):
    return data[23 : 23 + _short(data, 21)].decode()


def _waves(records):
    waves = {r[:16]: struct.unpack_from("<I", r, 22)[0] + 1 for r in records[b"WAV "]}
    result = {}
    for data in records[b"WAIT"]:
        row = _records(data)
        wave, inst = row[b"WAIB"][0], row[b"INST"][0]
        if len(inst) >= 73:
            # WAIT/INST+16 is the FMOD single-instrument volume trim in dB
            # (research/fh4-audio.md, Wave volume trim).
            result[wave[:16]] = (
                waves[wave[16:32]],
                inst[53:69],
                struct.unpack_from("<f", inst, 69)[0],
                struct.unpack_from("<f", inst, 16)[0],
            )
    return result


def _bindings(p):
    # PMLB +48 counts instrument GUID / start / span entries. Empty lists
    # omit the stride (research/fh4-audio.md, FMOD event and wave references).
    if len(p) < 50:
        raise ValueError("Truncated PMLB header")
    count = _short(p, 48) >> 1
    if not count and len(p) == 50:
        return ()
    if not count or len(p) != 52 + 24 * count or _short(p, 50) != 24:
        raise ValueError("Invalid PMLB instrument table")
    return struct.iter_unpack("<16sff", p[52:])


def _layers(bank):
    records = _records(_project(bank))
    waves = _waves(records)
    params = {r[:16]: _parameter(r) for r in records[b"PRMB"]}
    for raw in records[b"PMLO"]:
        p = _records(raw)[b"PMLB"][0]
        if params.get(p[16:32]) != "EngineRPM":
            continue
        for key, start, span in _bindings(p):
            if key not in waves:
                continue
            stream, param, rpm, vol_db = waves[key]
            if not (
                params.get(param) == "EngineRPM"
                and math.isfinite(rpm)
                and rpm > 0
                and math.isfinite(vol_db)
                and 0 <= start < start + span < math.inf
            ):
                continue
            try:
                volume = 10.0 ** (vol_db / 20.0)
            except OverflowError:
                continue
            if volume > 0:
                yield p[32:48], Layer(bank, stream, start, start + span, rpm, volume)


@lru_cache(maxsize=1)
def _library(folder):
    names = _names(_records(_project(folder / "MasterBank.strings.bank"))[b"STDT"][0])
    layers = defaultdict(list)
    for name in ("GLB_CarSource.bank", "GLB_CarSourceCU.bank"):
        for guid, layer in _layers(folder / name):
            if "/EngineModules/" in names.get(guid, ""):
                layers[guid].append(layer)
    return names, layers


def _throttle(records):
    params = {r[:16]: _parameter(r) for r in records[b"PRMB"]}
    ids = set()
    for raw in records[b"PMLO"]:
        row = _records(raw)
        if params.get(row[b"PMLB"][0][16:32]) == "Throttle":
            for ctrl in row[b"CTRO"]:
                ids.update(ctrl[i : i + 16] for i in range(4, len(ctrl), 16))
    curves = {c[:16]: c for c in records[b"CURV"]}
    return {(c[16:32], c[:16]): curves[c[32:48]] for c in records[b"CTRL"] if c[:16] in ids}


def _rising(records):
    """Groups with a rising Throttle control on the shared RX-7 mix property."""
    curves = _throttle(records)
    for data in records[b"GBUS"]:
        row = _records(data)
        group = row[b"GBSB"][0][:16]
        for p in row[b"PROP"]:
            if p[8:24].hex() != "28a15bd6f5a6d941b6a1a7c402f329ac" or len(p) < 28 or _short(p, 26) != 16:
                continue
            for i in range(28, 28 + 16 * (_short(p, 24) >> 1), 16):
                c = curves.get((group, p[i : i + 16]))
                if not c or len(c) < 68 or _short(c, 34) != 16 or _short(c, 32) >> 1 < 2:
                    continue
                if len(c) != 36 + 16 * (_short(c, 32) >> 1):
                    raise ValueError("Invalid Throttle curve")
                if struct.unpack_from("<f", c, len(c) - 12)[0] > struct.unpack_from("<f", c, 40)[0]:
                    yield group


def _emission(event):
    name = event.rsplit("/", 1)[-1].lower()
    if name.endswith(("_dec", "_offload")):
        return None
    # FH4 also labels exhaust modules with an EXH token. The PG bus,
    # not the "accell" suffix, determines load (research/fh4-audio.md).
    if "exhaust" in name or "exh" in name.split("_"):
        return "Exhaust"
    if "intake" in name or name.endswith("_int"):
        return "EngineIntake"
    if "engine" in name:
        return "EngineAmbient"
    return None


def _exhaust_instruments(records):
    """Instruments belonging exclusively to one local exhaust event."""
    params = {r[:16]: _parameter(r) for r in records[b"PRMB"]}
    events = {e[:16] for e in records[b"EVTB"]}
    parameters = defaultdict(set)
    owners = defaultdict(set)
    for raw in records[b"PMLO"]:
        p = _records(raw)[b"PMLB"][0]
        owner = p[32:48]
        parameters[owner].add(params.get(p[16:32]))
        # PG triggers can be Throttle alone even for shared EngineRPM waves.
        for key, _, _ in _bindings(p):
            owners[key].add(owner)
    # The car event itself exposes both parameters. Only the local exhaust
    # event has ExhaustUpgradeLevel alone (research/fh4-audio.md, Exhaust routing).
    exhaust = {
        e for e in events if "ExhaustUpgradeLevel" in parameters[e] and "EngineUpgradeLevel" not in parameters[e]
    }
    return {key for key, parents in owners.items() if len(parents) == 1 and parents <= exhaust}


@lru_cache(maxsize=1)
def _mapping(audio):
    return {
        r.attrib["mediaName"].casefold(): r.attrib["engineName"]
        for r in ET.parse(audio / "cars/CarEngineEventMapping.xml").getroot().findall("Engine")
    }


def sources(audio, media):
    """One XML hop, then PG event references to the two shared sound banks."""
    name = _mapping(audio).get(media.casefold(), media)
    if not name or Path(name).name != name:
        raise ValueError("Invalid PG bank name")
    folder = audio / "fmodopus/x64"
    bank = folder / f"PG_{name}.bank"
    records = _records(_project(bank))
    names, layers = _library(folder)
    if not any(names.get(e[:16], "").casefold() == f"event:/master/cars/{name}".casefold() for e in records[b"EVTB"]):
        raise ValueError(f"Missing car event in {bank.name}")
    rising = set(_rising(records))
    exhaust = _exhaust_instruments(records)
    groups = defaultdict(dict)
    for data in records[b"EVIT"]:
        row = _records(data)
        instrument = row[b"EVIB"][0]
        guid = instrument[16:32]
        if guid in layers and (family := _emission(names[guid])):
            if family == "EngineIntake" and instrument[:16] in exhaust:
                family = "Exhaust"
            groups[family][guid] = groups[family].get(guid, False) or row[b"INST"][0][83:99] in rising
    selected = {}
    for family, events in groups.items():
        # DSF uses the on-load contour. Do not guess between ambiguous layers.
        candidates = list(events) if len(events) == 1 else [g for g, on in events.items() if on]
        if len(candidates) == 1:
            guid = candidates[0]
            selected[family] = (names[guid], sorted(layers[guid], key=lambda layer: layer.rpm))
    if not selected:
        raise ValueError(f"{bank.name}: no unambiguous EngineRPM module")
    return bank.name, selected
