"""Give a ported car its own Forza engine sound (media swap into a vanilla Wwise bank).

DSF drives a vehicle's engine with two sets of rpm-layered loops in its
Wwise bank (research/engine-sound.md): set A is played by the event at
VSVH+04 on emitter A, set B by VSVH+0C on emitter B. Each loop is a Sound
with a pitch curve 1200*log2(rpm / recording rpm) on vehicle_rpm and a
layer crossfade on vehicle_rpm. The game maps the car's normalised rpm
(VO3D p40..p42) onto VSVH+94..+98, the bank's rpm range.

The conversion keeps a vanilla template bank's hierarchy (events, switches,
layers, load and speed RTPCs) and replaces the loops of both sets:

1. Forza: <car>_ET.xml gives idle/redline and the HT file per emission;
   the HT file gives the FSB bank and every loop's rpm (src/dsfforza/formats/forza_audio.py).
   One emission per set (A = engine ambience, since emitter A sits at the
   engine; B = exhaust, emitter B at the exhaust marker); as many loops as
   the set has slots are picked, spread over idle..redline.
2. Each loop is cut to at most --max-seconds with a crossfaded seam, resampled
   (periodic FFT resample) to 32 kHz and a whole number of 64-sample ADPCM
   blocks, scaled to the template set's loudness and encoded to Wwise IMA ADPCM.
3. Crossfade and other vehicle_rpm curves are warped from the template's rpm
   recording rpms to the Forza ones. Where a layer retains both neighbours
   of an HT handoff, its overlap sets the fade interval. The pitch curves are
   1200*log2(rpm / Forza recording rpm) on x points the loops of a crossfade layer
   share (shared_grid), so loops heard together stay in tune with each other, as
   in every vanilla set. VSVH+94/+98 become the ET's audio idle/redline, and
   port_car sets the VO3D's p596 to 0, so the rpm the bank gets is linear in the
   engine rpm (research/engine-sound.md, "Pitch"). VSVH+4C (engine type) follows
   the Forza cylinder count.
4. Bank ID, every HIRC object, layer and media ID get fresh IDs (Wwise
   indexes them globally: a copy with the template's IDs would play the
   template's media whenever that car is loaded first), and the VSVH event
   fields follow. Fresh IDs live in a deterministic 23-bit car namespace
   derived from the car's Wwise bank name (`car_namespace`: `fnv1` of
   `dsfforza_<game>_<media>`), with 9 bits (512 slots) per bank: independent
   of build-time spool ID, avoiding all vanilla/WWiseDefault.pck reserved IDs
   (`fresh_ids`).

Templates (`template_order`): vanilla sample banks with the 370Z layout (two
loop sets of 6 to 8 loops, no granular GRBK), in the order of
src/dsfforza/build/host_select.py's sound ranking for the car (identity, engine, era), the
explicit --sound-host first. port_car tries them, and shorter loops, until the
car's NONR fits its 0x6D000 buffer, and keeps the host's sound when none does.

Commands:

    uv run dsff engine_sound convert --car MAZ_RX7_97 --game fh1 --host 227 --out out/sound/MAZ_RX7_97
    uv run dsff engine_sound cache-tuning  # alongside the existing .fsb and WAV caches
    uv run dsff engine_sound apply out/sound/build/dngvehicles.sp out/sound/build/dngvehicles.sound.sp \\
        --spool 1 --sound out/sound/MAZ_RX7_97
    uv run dsff engine_sound sets 227          # a vanilla bank's loop sets
    uv run dsff engine_sound templates         # vanilla banks usable as templates
    uv run dsff engine_sound lint out/testdrive8/dngvehicles.sp --id 1 [--vanilla ...]

convert outputs in --out: SBAK.bin, VSVH.bin, report.json, wav/ (every new
loop as the game will decode it) and sweep_{template,new}.wav (an offline
render of an idle -> redline -> idle sweep through both sets' curves, full load).
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import itertools
import json
import math
import os
import shutil
import struct
import sys
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.formats import wwise_bank as wb
from dsfforza.formats.chnk import read_chunk, read_root, write_chunk

DEFAULT_DSF = REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
CACHE = REPO / "out" / "cache" / "sound"
RPM = 0x9C4D0121
RATE = 32000
VSVH_SIZE = 0x9C
VSVH_EVENTS = (0x04, 0x0C)  # Play events of set A and set B
# VSVH fields holding event IDs of the vehicle's own bank: on all 150 vanilla cars
# every non-zero value at these offsets is an Event in the car's bank, and no
# other field ever is (research/engine-sound.md).
EVENT_FIELDS = (
    0x04,
    0x08,
    0x0C,
    0x10,
    0x14,
    0x1C,
    0x24,
    0x28,
    0x2C,
    0x34,
    0x38,
    0x3C,
    0x40,
    0x44,
    0x48,
    0x54,
    0x58,
    0x5C,
    0x68,
    0x6C,
    0x70,
    0x74,
    0x78,
)
ENGINE_TYPE_FIELD = 0x4C
# VSVH+4C -> sw_engine_type state (Driver.exe 0x550300: value - 1 indexes a table, out of range = v8;
# 10 maps to il5, not il6). The states pick one of three rpm-following tone generators in the
# HUD bank of WWiseDefault.pck: 200 Hz at 12000 rpm (v8, h4, il4), 250 Hz (il5, v10), 300 Hz
# (v6, vr6, h6, v12, il6), i.e. 1, 1.25 and 1.5 times the crank frequency.
ENGINE_TYPES = {1: "v6", 2: "v8", 3: "v10", 4: "v12", 5: "vr6", 6: "h4", 7: "h6", 8: "il4", 9: "il5", 10: "il5"}
TEMPLATE_SLOTS = range(6, 9)  # loops per set of a usable template ("370Z layout")
# Each Forza bank gets its own 512-ID slice (9 local bits; largest vanilla template is 237 IDs,
# plus at most ~30 electric/hybrid motor IDs) under a 23-bit car namespace (8,388,607 buckets).
ID_LOCAL_BITS = 9
ID_NAMESPACE_BITS = 32 - ID_LOCAL_BITS
ID_NAMESPACE_MAX = (1 << ID_NAMESPACE_BITS) - 1
MAX_SECONDS = (1.1, 0.8, 0.6)  # loop lengths tried in turn against the NONR budget
EMISSION_GROUP = {"Exhaust": "ExhaustL", "EngineAmbient": "EngineAmbient", "EngineIntake": "EngineIntake"}
# FH1 default.xex 0x824d688c..0x824d68ac -> 0x82bccac4..0x82bccaec -> 0x82bcb180..0x82bcb1d0;
# FM4 default.xex 0x823d388c..0x823d38a4 -> 0x82a859bc..0x82a859e0 -> 0x82a801f0..0x82a8023c:
# EngineAmbient always reads L0; EngineIntake and Exhaust unconditionally index L3 (literal 3).
EMISSION_LEVEL = {"EngineAmbient": "L0", "EngineIntake": "L3", "Exhaust": "L3"}
# Emission per set, first one the car has (race cars often lack one).
SET_EMISSIONS = {"A": ("EngineAmbient", "EngineIntake", "Exhaust"), "B": ("Exhaust", "EngineAmbient", "EngineIntake")}
VANILLA_INDEX_VERSION = 2
PITCH_LIMIT = 4800.0  # cents; every vanilla pitch curve is clamped to +-4800
PITCH_END = 12000.0  # the last x of every vanilla pitch curve (1986 of 1986)
# Target peak for independent per-loop WAV normalization before IMA ADPCM encoding:
# matches vanilla DSF's median loop peak (0.968) and eliminates whole-set peak-crushing.
PEAK_TARGET = 0.97
# Player Exterior bus IDs in WWiseDefault.pck (identical across all 122 vanilla templates:
# Set A 0x043e8270 and Set B 0x3168b708, both 0 dB -> parent bus 0x064f0542 at -3 dB).
BUS_EXT = frozenset({0x043E8270, 0x3168B708})
VOLUME_MIN_DB = -wb.DB963_MAX  # -96.3 dB Wwise v48 floor (Driver.exe 0x00c85800)
# The vehicle_rpm the game sends (research/engine-sound.md, "rpm path"): FUN_008B2370 multiplies
# the shaped rpm by 1 + 0.1 x noise (DAT_00F3F27C; FUN_008BB7C0 is one octave of gradient noise
# over a table filled at run time, taken here as at most 1 in size); FUN_00552920 multiplies
# vehicle_rpm by 1 + (1 - rec+0xB0) x (2 rand - 1) x 0.05 (DAT_00DD6974), where rec+0xB0 is
# FUN_008BBDE0's 1.0, or 0.8 (DAT_00DD6870) while +0xD84 is above 0.9.
RPM_NOISE = 0.1
RPM_JITTER = 0.05 * (1 - 0.8)
VO3D_AUDIO_SHAPE = 596  # p596: FUN_008B2370's rpm + p596 x (rpm^2 / p42 - rpm), read nowhere else


def fnv1(text: str) -> int:
    h = 2166136261
    for c in text.lower().encode():
        h = (h * 16777619) & 0xFFFFFFFF
        h ^= c
    return h


def write_atomic(path: Path, data: bytes) -> None:
    from dsfforza.build import _fs

    _fs.write_atomic(path, data, keep_if_locked=True)


# --------------------------------------------------------------------------- template side


@dataclass
class Slot:
    media: int
    rpm: float  # where the pitch curve crosses 0 cents (wb.sound_rpm)
    sounds: list = field(default_factory=list)
    recording: float = 0.0  # the rpm the pitch curve was sampled for (recording_rpm)


def recording_rpm(points) -> float | None:
    """The recording rpm R a pitch curve was made for. Vanilla pitch curves are
    1200 * log2(x / R) sampled at fixed x and joined linearly, so each point inside the
    +-4800 cent clamp gives R = x / 2^(cents / 1200) (the median of them; all agree to 0.3%
    on 1986 of the 1986 vanilla loop curves). Their 0-cent crossing (wb.sound_rpm) lies a
    little above R, where the straight segment crosses 0 (921 for R = 902 on the 370Z 227).
    Each loop's crossfade peaks at R on 1962 of those curves (research/engine-sound.md,
    "Crossfades and pitch curves")."""
    rs = sorted(x / 2 ** (y / 1200) for x, y, *_ in points if x > 0 and -PITCH_LIMIT < y < PITCH_LIMIT)
    return rs[len(rs) // 2] if rs else None


def vanilla_sound(dsf: Path, spool: int) -> tuple[bytes, bytes]:
    """(SBAK, VSVH) of a vanilla vehicle's kind-0 entry."""
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.formats.vehicles import find

    with dsf.open("rb") as s:
        entries = read_root(s).entries
        for sid, index, kind in cv.sslp_records(s, entries):
            if sid == spool and kind == 0:
                vsrt = find(find(entries[index].children, "NONR").children, "VSRT")
                parts = {c.tag: cv.read_leaf(s, c) for c in vsrt.children}
                return parts["SBAK"], parts["VSVH"]
    raise KeyError(f"no vanilla vehicle {spool}")


def subtree(bank: wb.Bank, root: int) -> list[wb.HircObject]:
    objs, out, todo, seen = bank.by_id(), [], [root], set()
    while todo:
        o = objs.get(todo.pop())
        if o is None or o.id in seen:
            continue
        seen.add(o.id)
        out.append(o)
        todo.extend(o.info.get("children", []))
    return out


def play_target(bank: wb.Bank, event: int) -> int | None:
    objs = bank.by_id()
    ev = objs.get(event)
    if ev is None or ev.type != 4:
        return None
    for a in ev.info["actions"]:
        if a in objs and objs[a].info["action"] == 0x04011:
            return objs[a].info["target"]
    return None


def loop_sets(bank: wb.Bank, vsvh: bytes) -> dict[str, list[Slot]]:
    """Set name -> slots (one per embedded media with an rpm pitch curve), by rpm."""
    media = {m for m, _ in bank.media}
    sets, taken = {}, set()
    for name, off in zip("AB", VSVH_EVENTS):
        target = play_target(bank, struct.unpack_from("<I", vsvh, off)[0])
        slots: dict[int, Slot] = {}
        for o in subtree(bank, target) if target else []:
            if o.type == 2 and o.info["source"] in media and wb.sound_rpm(o):
                if o.info["source"] in taken:
                    raise ValueError(f"media {o.info['source']:08x} is in both loop sets")
                rpm = wb.sound_rpm(o)
                pitch = next(rt["points"] for rt in o.info["rtpcs"] if rt["rtpc"] == RPM and rt["param"] == 2)
                slot = slots.setdefault(
                    o.info["source"], Slot(o.info["source"], rpm, recording=recording_rpm(pitch) or rpm)
                )
                slot.sounds.append(o.id)
        taken |= set(slots)
        sets[name] = sorted(slots.values(), key=lambda s: s.rpm)
    return sets


def set_media(bank: wb.Bank, vsvh: bytes) -> set[int]:
    """Every embedded media a Sound under set A's or set B's play event uses."""
    media = {m for m, _ in bank.media}
    out = set()
    for off in VSVH_EVENTS:
        target = play_target(bank, struct.unpack_from("<I", vsvh, off)[0])
        out |= {
            o.info["source"]
            for o in (subtree(bank, target) if target else [])
            if o.type == 2 and o.info["source"] in media
        }
    return out


def set_of_objects(bank: wb.Bank, vsvh: bytes) -> dict[int, str]:
    out = {}
    for name, off in zip("AB", VSVH_EVENTS):
        target = play_target(bank, struct.unpack_from("<I", vsvh, off)[0])
        for o in subtree(bank, target) if target else []:
            out.setdefault(o.id, name)
    return out


def _ancestor_chain(objs: dict[int, wb.HircObject], oid: int) -> list[wb.HircObject]:
    chain: list[wb.HircObject] = []
    cur = objs.get(oid)
    seen: set[int] = set()
    while cur is not None and cur.id not in seen:
        seen.add(cur.id)
        chain.append(cur)
        cur = objs.get(cur.info.get("parent", 0))
    return chain


def _sound_bus(objs: dict[int, wb.HircObject], oid: int) -> int:
    for o in _ancestor_chain(objs, oid):
        if o.info.get("bus", 0):
            return o.info["bus"]
    return 0


def _layer_width(bank: wb.Bank) -> dict[int, int]:
    width: dict[int, int] = {}
    for o in bank.objects:
        for layer in o.info.get("layers", []):
            if layer["xfade_rtpc"] == RPM:
                for child, _pts, _at in layer["assoc"]:
                    width[child] = max(width.get(child, 0), len(layer["assoc"]))
    return width


def exterior_sound(bank: wb.Bank, slot: Slot, objs: dict[int, wb.HircObject] | None = None) -> wb.HircObject:
    """The slot's Player Exterior Sound (bus 0x043e8270 / 0x3168b708 on all 122 vanilla
    templates; falls back to the Sound in the widest vehicle_rpm layer for synthetic banks)."""
    objs = objs if objs is not None else bank.by_id()
    for sid in slot.sounds:
        if _sound_bus(objs, sid) in BUS_EXT:
            return objs[sid]
    width = _layer_width(bank)
    return max((objs[i] for i in slot.sounds), key=lambda o: width.get(o.id, 0))


def _layer_vol_rtpcs(objs: dict[int, wb.HircObject], snd: wb.HircObject) -> list[dict]:
    """All vehicle_rpm param=0 (Volume) RTPCs on layers containing `snd` in its ancestor chain."""
    out = []
    for anc in _ancestor_chain(objs, snd.id)[1:]:
        for layer in anc.info.get("layers", []):
            if any(c == snd.id for c, _pts, _at in layer["assoc"]):
                for rt in layer["rtpcs"]:
                    if rt["rtpc"] == RPM and rt["param"] == 0:
                        out.append(rt)
    return out


def _template_rtpc_db(rt: dict, rpm: float) -> float:
    # Preserve the existing converter's linear template reference for the
    # upper-half RMS anchor (#571). Playback diagnostics use _volume_curve.
    y = warp([(x, y) for x, y, _ in rt["points"]], rpm)
    return wb.db963_to_db(y) if rt["scaling"] == 2 else y


def slot_mix_info(
    bank: wb.Bank, slot: Slot, wav_rms: float, objs: dict[int, wb.HircObject] | None = None, *, template: bool = False
) -> tuple[float, float]:
    """(anc_vol_ext, effective_db) for `slot` at its recording rpm under Player Exterior routing.

    template=True keeps the converter's original linear RMS reference.
    Playback matches Driver.exe CAkParameterNode::GetAudioParameters (0x00c87e20),
    CAkLayer::GetAudioParameters (0x00c8bb10), and the hard 0.0 dB voice volume ceiling in
    CAkPBI::CalculateMutedEffectiveVolume (0x00c758d0..0x00c759a4).
    """
    objs = objs if objs is not None else bank.by_id()
    snd = exterior_sound(bank, slot, objs)
    anc_vol = sum(o.info.get("volume", 0.0) for o in _ancestor_chain(objs, snd.id)[1:])
    curves = _layer_vol_rtpcs(objs, snd)
    if template:
        rtpc_db = sum(_template_rtpc_db(rt, slot.recording) for rt in curves)
    else:
        rtpc_db = sum(float(_volume_curve(rt, np.array([slot.recording]))[0]) for rt in curves)
    v_eff = min(0.0, snd.info["volume"] + anc_vol + rtpc_db)
    wav_db = 20.0 * math.log10(wav_rms) if wav_rms > 0 else VOLUME_MIN_DB
    return anc_vol, wav_db + v_eff


# --------------------------------------------------------------------------- vanilla index


def game_dir(dsf: Path | None = None) -> Path:
    if os.environ.get("DSF_GAME_DIR"):
        return Path(os.environ["DSF_GAME_DIR"])
    if dsf is not None:
        from dsfforza.game import game_paths

        found = game_paths.game_dir_of(dsf)
        if found is not None and found.resolve() != game_paths.REPO_VANILLA.resolve():
            return found.parent if found.name in game_paths.BACKUPS else found
    from dsfforza.game import game_paths

    return game_paths.game_dir()


def find_pck(game: Path) -> Path | None:
    for media in ("Media", "media"):
        path = game / media / "WWiseDefault.pck"
        if path.is_file():
            return path
    return None


_PCK_BANK_TAGS = frozenset((b"BKHD", b"DIDX", b"DATA", b"HIRC", b"STID", b"STMG", b"ENVS", b"FXPR"))


def _pck_bank_ids(f, q: int, out: set[int]) -> None:
    """Collect DIDX media IDs and HIRC object IDs from a bank without reading DATA payloads."""
    f.seek(q)
    chdr = f.read(8)
    if len(chdr) < 8 or chdr[:4] != b"BKHD":
        return
    while len(chdr) == 8 and chdr[:4] in _PCK_BANK_TAGS:
        tag, n = chdr[:4], struct.unpack_from("<I", chdr, 4)[0]
        body = q + 8
        if tag == b"DIDX":
            didx = f.read(n)
            out.update(struct.unpack_from("<I", didx, i)[0] for i in range(0, n, 12))
        elif tag == b"HIRC":
            hirc = f.read(n)
            p = 4
            for _ in range(struct.unpack_from("<I", hirc, 0)[0]):
                _t, osize, oid = struct.unpack_from("<III", hirc, p)
                out.add(oid)
                p += 8 + osize
        else:
            f.seek(body + n)
        q = body + n
        chdr = f.read(8)


def pck_ids(path: Path) -> set[int]:
    """Bank, HIRC object, media and streamed file IDs of an AKPK package
    (header: magic, header size, version, then the language map, bank and stream
    lookup tables; LUT entries {u32 id, u32 block, u64 size, u32 start block, u32 language})."""
    out: set[int] = set()
    with path.open("rb") as f:
        hdr = f.read(0x18)
        if len(hdr) < 0x18 or hdr[:4] != b"AKPK":
            raise ValueError(f"{path}: not an AKPK package")
        _magic, _hsize, _ver, lang, banks, streams = struct.unpack("<4sIIIII", hdr)
        for is_banks, at, size in ((True, 0x18 + lang, banks), (False, 0x18 + lang + banks, streams)):
            if size < 4:
                continue
            f.seek(at)
            lut = f.read(size)
            count = struct.unpack_from("<I", lut, 0)[0]
            if not count:
                continue
            step = (size - 4) // count
            for k in range(count):
                fid, block, _size, start, _lang = struct.unpack_from("<IIQII", lut, 4 + k * step)
                out.add(fid)
                if is_banks:
                    _pck_bank_ids(f, start * block, out)
    return out


def bank_ids(bank: wb.Bank, references: bool = True) -> set[int]:
    """IDs a bank defines (bank, objects, layers, media) and, with references,
    every ID it refers to (children, parents, buses, RTPCs, switches, states)."""
    out = {bank.bank_id} | {m for m, _ in bank.media}
    for o in bank.objects:
        out.add(o.id)
        i = o.info
        out |= {layer["id"] for layer in i.get("layers", [])}
        if not references:
            continue
        out |= {struct.unpack_from("<I", o.body, at)[0] for at in i["refs"]}
        out |= {rt["rtpc"] for rt in i.get("rtpcs", [])}
        for layer in i.get("layers", []):
            out.add(layer["xfade_rtpc"])
            out |= {rt["rtpc"] for rt in layer["rtpcs"]}
        if o.type == 6:
            out |= {i["group"], i["default"]} | {sw for sw, _ in i["switches"]}
        for state in i.get("states", []):
            out |= {state[0], state[2]}
        if "bus" in i:
            out.add(i["bus"])
    out.discard(0)
    return out


_VANILLA_INDEX_MEMO: dict[tuple[str, str, int], dict] = {}


def _read_vanilla_index_cache(cache: Path, key: str) -> dict | None:
    if not cache.is_file():
        return None
    try:
        cache_mtime = cache.stat().st_mtime_ns
    except OSError:
        cache_mtime = -1
    memo_key = (str(cache), key, cache_mtime)
    if memo_key in _VANILLA_INDEX_MEMO:
        return _VANILLA_INDEX_MEMO[memo_key]
    try:
        data = json.loads(cache.read_text())
        if data.get("key") == key:
            data["reserved"] = set(data["reserved"])
            data["banks"] = {int(k): v for k, v in data["banks"].items()}
            _VANILLA_INDEX_MEMO.clear()
            _VANILLA_INDEX_MEMO[memo_key] = data
            return data
    except (ValueError, KeyError, OSError):
        pass
    return None


def vanilla_index(
    dsf: Path = DEFAULT_DSF, cache: Path = CACHE / "vanilla-banks.json", game: Path | None = None
) -> dict:
    """Facts about the vanilla vehicle banks, cached by archive (and pck) size and mtime:
    "reserved": every ID the vanilla vehicle banks and WWiseDefault.pck define or use
    (fresh IDs avoid them); "banks": per base spool ID, the loop sets, sizes, rpm range,
    granular flag and whether it can be a template."""
    pck = find_pck(game or game_dir(dsf))
    stat = dsf.stat()
    # Neither the archive's nor the pck's path: they may be read from the game folder,
    # its dsfcars-backup copy, or a different mount point (handling_dsf.load_fleet).
    key = f"{VANILLA_INDEX_VERSION}:{stat.st_size}:{int(stat.st_mtime)}"
    if pck:
        pck_stat = pck.stat()
        key += f":{pck_stat.st_size}:{int(pck_stat.st_mtime)}"
    cached = _read_vanilla_index_cache(cache, key)
    if cached is not None:
        return cached
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.formats.vehicles import find

    reserved = set(wb.KNOWN_IDS)
    banks = {}
    with dsf.open("rb") as s:
        entries = read_root(s).entries
        for sid, index, kind in cv.sslp_records(s, entries):
            if kind != 0:
                continue
            nonr = find(entries[index].children, "NONR")
            vsrt = next((c for c in nonr.children if c.tag == "VSRT"), None)
            if vsrt is None:
                continue
            parts = {c.tag: cv.read_leaf(s, c) for c in vsrt.children}
            bank = wb.Bank.parse(parts["SBAK"])
            reserved |= bank_ids(bank)
            vsvh = parts["VSVH"]
            row = {
                "name": entries[index].name,
                "sbak": len(parts["SBAK"]),
                "grbk": "GRBK" in parts,
                "vsrt": vsrt.size,
                "bank_id": bank.bank_id,
                "rpm": list(struct.unpack_from("<II", vsvh, 0x94)),
                "engine_type": struct.unpack_from("<I", vsvh, ENGINE_TYPE_FIELD)[0],
                "sets": {},
                "why": "",
            }
            try:
                sets = loop_sets(bank, vsvh)
                row["sets"] = {k: [round(s.rpm) for s in v] for k, v in sets.items()}
                row["other_media"] = len(set_media(bank, vsvh) - {s.media for v in sets.values() for s in v})
            except ValueError as error:
                row["why"] = str(error)
            if not row["why"]:
                counts = [len(row["sets"].get(k, [])) for k in "AB"]
                if row["grbk"]:
                    row["why"] = "granular (GRBK)"
                elif not all(counts):
                    row["why"] = "no sample loop sets"
                elif not all(c in TEMPLATE_SLOTS for c in counts):
                    row["why"] = f"{counts[0]}+{counts[1]} loops (not the 370Z layout)"
                elif row["other_media"]:
                    # e.g. 126/129/184/178/302: a random container of 0.13 s idle grains
                    # pitched on its parent; they would keep playing the template's engine
                    row["why"] = f"{row['other_media']} more embedded media in the loop sets (idle grains)"
            banks[sid] = row
    if pck:
        reserved |= pck_ids(pck)
    data = {"key": key, "pck": str(pck) if pck else None, "reserved": sorted(reserved), "banks": banks}
    write_atomic(cache, json.dumps(data).encode())
    data["reserved"] = reserved
    try:
        cache_mtime = cache.stat().st_mtime_ns
    except OSError:
        cache_mtime = -1
    _VANILLA_INDEX_MEMO.clear()
    _VANILLA_INDEX_MEMO[(str(cache), key, cache_mtime)] = data
    return data


def car_namespace(game: str, media: str) -> int:
    """Deterministic 23-bit Wwise ID namespace (1..ID_NAMESPACE_MAX) from the car's
    Wwise bank name (`dsfforza_<game>_<media>`, hashed with Wwise's own 32-bit FNV-1).
    Independent of build-time spool ID so converted chunks stay ID-neutral (#635)."""
    return 1 + (fnv1(f"dsfforza_{game.lower()}_{media}") % ID_NAMESPACE_MAX)


def fresh_ids(namespace: int, tag: str, olds, reserved: set[int]) -> dict[int, int]:
    """old -> new ID: `(namespace << ID_LOCAL_BITS) | local` within the namespace's
    512-ID slice, starting from `fnv1("tag:old") & mask` and linearly probing until
    the value is non-zero, not reserved, not one of the old IDs and not already given.
    Deterministic; distinct namespaces occupy disjoint slices and can never collide."""
    if not 0 < namespace <= ID_NAMESPACE_MAX:
        raise ValueError(f"ID namespace {namespace} out of range (1..{ID_NAMESPACE_MAX})")
    olds = set(olds)
    slots = 1 << ID_LOCAL_BITS
    mask = slots - 1
    base = namespace << ID_LOCAL_BITS
    out, given = {}, set()
    for old in sorted(olds):
        start = fnv1(f"{tag}:{old:08x}") & mask
        for step in range(slots):
            new = base | ((start + step) & mask)
            if new and new not in reserved and new not in olds and new not in given:
                out[old] = new
                given.add(new)
                break
        else:
            raise ValueError(f"Wwise ID namespace {namespace} exhausted ({len(olds)} IDs)")
    return out


def engine_type(cylinders: int | None, layout: str | None) -> int | None:
    """VSVH+4C for a Forza engine (host_select.Engine fields), or None (keep the template's).
    The value picks a tone of 1, 1.25 or 1.5 times the crank frequency (half the
    firing frequency of 4, 5 and 6 cylinders): 6-cylinders get v6, since 10 (il6)
    is mapped to il5 by Driver.exe."""
    if not cylinders or layout == "E":
        return None
    if layout == "R":  # rotors fire once per eccentric shaft turn
        return 8 if cylinders <= 2 else 1
    if layout == "F":
        return 6 if cylinders <= 4 else 7
    if cylinders <= 4:
        return 8
    if cylinders == 5:
        return 9
    if cylinders == 6:
        return 5 if layout == "W" else 1  # Forza files the VR6 as W
    return {8: 2, 10: 3, 12: 4, 16: 2}.get(cylinders, 2)


# --------------------------------------------------------------------------- Forza side


@dataclass
class ForzaLoop:
    name: str
    rpm: int
    rpm_min: int
    rpm_max: int
    volume: float
    rate: int
    pcm: np.ndarray | None  # float, channel 0, -1..1 (or lazily loaded from _wav_path)
    ht_order: int | None = None  # position in the HT group before dropping muted/missing loops
    _wav_path: Path | None = field(default=None, repr=False, compare=False)

    def __getattribute__(self, item: str):
        val = super().__getattribute__(item)
        if item in ("pcm", "rate") and super().__getattribute__("pcm") is None:
            path = super().__getattribute__("_wav_path")
            if path is not None:
                pcm, rate = read_wav(path)
                object.__setattr__(self, "pcm", pcm)
                object.__setattr__(self, "rate", rate)
                object.__setattr__(self, "_wav_path", None)
                return pcm if item == "pcm" else rate
        return val


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        ch, rate = w.getnchannels(), w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float64) * (1.0 / 32768.0)
    return x.reshape(-1, ch)[:, 0], rate


def isos_for(game: str, isos: list[Path]) -> list[Path]:
    """The given disc images that belong to game ("fh1"/"fm4"), disc 1 first: by each
    image's default.xex (forza_roster.discs_of), never by its file name."""
    from dsfforza.build.forza_roster import discs_of

    return discs_of(isos, game)


def _decoded(fsb_path: Path, fsb, folder: Path, vgmstream: str | Path | None) -> list[Path]:
    """The FSB's subsongs as WAVs in folder (decoded once; workers racing on the
    same bank each decode to their own folder and the first rename wins). Resolves
    `vgmstream` only when decoding is needed and no in-process decoder hook is
    registered, so complete cached WAVs and WASM builds work without
    vgmstream-cli on disk."""
    from dsfforza.formats import forza_audio as fa

    wavs = sorted(folder.glob("*.wav")) if folder.is_dir() else []
    if len(wavs) == len(fsb.subsongs):
        return wavs
    vgm: Path | None = None
    if fa.get_bank_decoder() is None:
        try:
            vgm = fa.vgmstream_path(str(vgmstream) if vgmstream is not None else None)
        except SystemExit as error:
            raise LookupError(str(error)) from None
    temp = folder.with_name(f"{folder.name}.{os.getpid()}.tmp")
    shutil.rmtree(temp, ignore_errors=True)
    fa.decode_bank(fsb_path, fsb, temp, vgm)
    if folder.is_dir() and len(list(folder.glob("*.wav"))) != len(fsb.subsongs):
        shutil.rmtree(folder, ignore_errors=True)  # a broken earlier decode
    try:
        Path(temp).replace(folder)
    except OSError:
        shutil.rmtree(temp, ignore_errors=True)
    wavs = sorted(folder.glob("*.wav"))
    if len(wavs) != len(fsb.subsongs):
        raise RuntimeError(f"decoding {fsb_path.name}: {len(wavs)} of {len(fsb.subsongs)} WAVs")
    return wavs


def _media_parts(name: str) -> tuple[str, str, int | None]:
    """(make, model, two-digit year) of a media name, lower case: CHE_Corvette_60 ->
    ("che", "corvette", 60), MAZ_16_B09_09 -> ("maz", "16_b09", 9)."""
    parts = name.lower().split("_")
    year = int(parts[-1]) if len(parts) > 2 and parts[-1].isdigit() and len(parts[-1]) == 2 else None
    return parts[0], "_".join(parts[1:-1] if year is not None else parts[1:]), year


def nearest_tuning(car: str, names: list[str]) -> str | None:
    """The EngineTuning car name (from `names`, the <car>_ET.xml stems) closest to
    `car` when it has none of its own: the same make and model with the nearest
    year, else the same make and a model that contains the other (IECorrado and
    Corrado, Q7 and Q7V12TDI) with the nearest year. None if neither exists."""
    make, model, year = _media_parts(car)

    def gap(other_year):
        if year is None or other_year is None:
            return 50
        return min(abs(year - other_year), 100 - abs(year - other_year))  # 99 and 01 are close

    best = None
    for name in names:
        m, mod, y = _media_parts(name)
        if m != make or not mod or name.lower() == car.lower():
            continue
        if mod == model:
            rank = 0
        elif len(min(mod, model, key=len)) >= 4 and (mod in model or model in mod):
            rank = 1
        else:
            continue
        key = (rank, gap(y), name.lower())
        if best is None or key < best[0]:
            best = (key, name)
    return best[1] if best else None


def _disc_folder(root: Path, iso: Path) -> Path:
    from dsfforza.build.forza_roster import identify

    return root / "tuning" if identify(iso).disc == 1 else root / "tuning" / "disc2"


def _cached_pack(root: Path, package: Path, car: str) -> Path:
    """source.json records a possibly foreign path. Match the original basename
    in the pack inventory, disambiguating duplicate names by the pack's Data_Car."""
    from dsfforza.build import _fs

    name = str(package).replace("\\", "/").rsplit("/", 1)[-1].lower()
    matches = {}
    for index in (root / "dlc").glob("*/tuning/index.json"):
        data = _fs.read_json(index, {})
        folder = index.parent.parent
        if name in (data.get("source", [""])[0].lower(), folder.name.lower()):
            matches[folder] = data.get("configs", {})
    if len(matches) > 1:
        matches = {p: cfg for p, cfg in matches.items() if car.lower() in cfg}
    if len(matches) != 1:
        raise LookupError(f"no unique cached DLC tuning for {car} ({name}) in {root}")
    return next(iter(matches))


def _audio_sources(
    car: str, game: str, isos: list[Path], package: Path | None, cache: Path, stack: contextlib.ExitStack
):
    from dsfforza.formats import forza_audio as fa

    root = cache / game
    if not isos:
        tuning = root / "tuning"
        if not tuning.exists():
            return []
        sources = [fa.DirSource(tuning, root)]
        if package:
            pack = _cached_pack(root, package, car)
            sources.append(fa.DirSource(pack / "tuning", pack))
        if (tuning / "disc2").exists():
            sources.append(fa.DirSource(tuning / "disc2", root))
        return sources

    mounts = [(iso, _disc_folder(root, iso)) for iso in isos_for(game, isos)]
    if package and mounts:
        pack = root / "dlc" / package_content_id(package)
        insert_at = 1 if mounts[0][1] == root / "tuning" else 0
        mounts.insert(insert_at, (package, pack / "tuning"))
    sources = []
    for path, folder in mounts:
        source = stack.enter_context(contextlib.closing(fa.Source(str(path))))
        fa.cache_tuning(source, folder, dlc=path == package)
        source.bank_dir = folder.parent if path == package else root
        sources.append(source)
    return sources


def _engine_tuning(car: str, game: str, isos: list[Path], package: Path | None = None, *, cache: Path = CACHE):
    """(game, sources, Tuning, EngineTuning, substitute note) for a car: its own ET
    file on its game's discs, else on the other game's (CHE_Corvette_60 is an FM4
    car whose ET is on the FH1 disc), else the nearest_tuning of the same make and
    model on its game's, then the other game's discs. The sources of the chosen
    game stay open (the caller closes them). Raises LookupError.

    package: a DLC car's own pack file. Inserted after disc 1 and before disc 2 to
    match FM4 default.xex VFS priority (0x82960b00 descending uint32, 0x82968318
    first-match): disc 1 tuning zips mount at 95 + zipprioritybias(50) = 145
    (0x824253f0, 0x823e7db4) and disc 1 loose game:\\ files at 100 (0x8240bee4),
    both shadowing DLC <N>_pri_65.zip / <N>_pri_65/ at priority 65 (0x8242ef30).
    Disc 2 packages also mount at priority 65, so the car's own pack precedes disc 2
    (research/engine-sound.md, "FM4 DLC cars")."""
    from dsfforza.formats import forza_audio as fa

    order = [game] + [g for g in ("fh1", "fm4") if g != game]
    loaded = {}

    def load(g):
        if g not in loaded:
            with contextlib.ExitStack() as stack:
                sources = _audio_sources(car, g, isos, package if g == game else None, cache, stack)
                if g == game and not sources:
                    raise LookupError(f"no {game.upper()} disc images or cached tuning in {cache / game}")
                loaded[g] = (sources, fa.Tuning(sources) if sources else None)
                stack.pop_all()
        return loaded[g]

    choice = None
    try:
        for g in order:
            _, tuning = load(g)
            if tuning is not None and f"{car}_et.xml".lower() in tuning.et:
                choice = (g, car, None if g == game else f"{car}_ET.xml from the {g.upper()} discs")
                break
        else:
            for g in order:
                _, tuning = load(g)
                if tuning is None:
                    continue
                stems = [k[: -len("_et.xml")] for k in tuning.et if k.endswith("_et.xml")]
                other = nearest_tuning(car, stems)
                if other is not None:
                    where = "" if g == game else f" from the {g.upper()} discs"
                    choice = (g, other, f"no {car}_ET.xml: the same model's {{file}}{where}")
                    break
        if choice is None:
            raise LookupError(f"no {car}_ET.xml in any EngineTuning zip")
        g, name, note = choice
        sources, tuning = loaded[g]
        et = tuning.engine(name)
        return g, sources, tuning, et, note and note.replace("{file}", et.file.rsplit("/", 1)[-1])
    finally:
        for g, (sources, _) in loaded.items():
            if choice is None or g != choice[0]:
                for s in sources:
                    s.close()


def package_content_id(package: Path) -> str:
    """A pack's STFS content ID: the header's SHA-1 at 0x32C, in hex. It changes with the
    pack's content, and the Xbox names the pack file by it (all 16 of the user's FM4 DLC
    packs are named <content ID>4D), so it tells two packs apart whatever their file names."""
    with package.open("rb") as stream:
        stream.seek(0x32C)
        return stream.read(20).hex().upper()


def _resolve_upgrade_ht(et, emission: str) -> tuple[str, str | None]:
    """(level_key, ht_name) for `emission` per FH1/FM4 XEX (EngineAmbient=L0, Exhaust/Intake=L3)."""
    em_upgrades = et.upgrades.get(emission, {})
    level_key = EMISSION_LEVEL.get(emission, "L0")
    if level_key not in em_upgrades:
        level_key = "L0"
    return level_key, em_upgrades.get(level_key)


def _dsp_volume_for(et, ht, emission: str) -> tuple:
    """(VolumeCurve, source label) for `emission` (FH1 default.xex 0x82bcd048 / 0x82bc97ec / 0x82bbe9b0)."""
    from dsfforza.formats import forza_audio as fa

    group_idx = fa.EMISSION_GROUP_INDEX.get(emission)
    if group_idx is not None and group_idx in et.harmonic_volume:
        return et.harmonic_volume[group_idx], f"ET:EmissionGroup{group_idx}"
    if ht.dsp_volume is not None:
        return ht.dsp_volume, "HT:DSP"
    return fa.IDENTITY_VOLUME_CURVE, "identity"


def _engine_bank(sources, name, car, *, cache_only: bool):
    """Resolve ownership before checking disk. A cache miss on a higher mount
    must not silently select another mount's recording or a different emission."""
    from dsfforza.formats import forza_audio as fa

    for source in sources:
        for bank in source.find_name(name):
            if fa.BANK_DIR not in bank.path.lower():
                continue
            path = source.bank_dir / name
            if path.is_file():
                return path
            if cache_only:
                # Xbox and Windows names are case-insensitive. The same bank can
                # be referenced with different case by two HTs on a Linux worker.
                match = next(source.bank_dir.glob(name, case_sensitive=False), None)
                if match and match.is_file() and match.name.lower() == name.lower():
                    return match
                raise LookupError(f"missing cached bank for {car}: {path}")
            write_atomic(path, bank.read())
            return path
    if cache_only:
        raise LookupError(f"no cached bank {name} for {car}")
    return None


def forza_engine(
    car: str,
    game: str,
    isos: list[Path],
    cache: Path,
    emissions: list[str] | None = None,
    vgmstream: str | None = None,
    package: Path | str | None = None,
) -> dict:
    """Idle, redline and the decoded audible (volume > 0) loops of a Forza car's emissions
    (default: every emission its ET file names; EngineAmbient=L0, EngineIntake/Exhaust=L3 per
    FH1 0x824d688c/0x82bcb180 and FM4 0x823d388c/0x82a801f0). `package`: a DLC car's own pack
    file (its forza_roster.Source.package), ordered after disc 1 and before disc 2 per FM4's
    VFS mount priority (145/100 > 65); banks taken from the pack are cached apart, under
    <cache>/<game>/dlc/<pack content ID>/. Raises LookupError when the car's audio can't be
    resolved. With no images, use only cached mounts and treat package as the
    identity saved by scan_cache, never as a local file to open."""
    from dsfforza.formats import forza_audio as fa

    game = game.lower()
    isos = [Path(p) for p in isos]
    package = Path(package) if package else None
    game, sources, tuning, et, substitute = _engine_tuning(car, game, isos, package, cache=cache)
    pack = next((s for s in sources if package is not None and s.spec == str(package)), None)
    try:
        out = {
            "idle": float(et.settings.get("audio_rpm_idle", 0)),
            "redline": float(et.settings.get("audio_rpm_redline", 0)),
            "et": et.file,
            "global_volume": et.global_volume,
            "emissions": {},
            "missing": {},
        }
        if substitute:
            out["et_substitute"] = substitute
        disabled = set()
        for emission in emissions or list(EMISSION_GROUP):
            level_key, ht_name = _resolve_upgrade_ht(et, emission)
            if not ht_name or ht_name.lower() in ("na.xml", "na"):
                out["missing"][emission] = f"no {emission} {level_key} in {et.file}" + (
                    f" ({ht_name})" if ht_name else ""
                )
                continue
            try:
                ht, _ = tuning.harmonic(ht_name)
            except KeyError as error:
                if not isos:
                    raise LookupError(f"missing cached harmonic tuning {ht_name} for {car}") from error
                out["missing"][emission] = str(error).strip("'\"")
                continue
            if ht.bank == "NA.fsb":  # FM4 0x82a793dc..0x82a79410 clears this group's loop count
                disabled.add(emission)
                out["missing"][emission] = f"{ht_name}: NA.fsb (disabled)"
                continue
            fsb_path = _engine_bank(sources, ht.bank, car, cache_only=not isos)
            if fsb_path is None:
                where = "in its pack or " if pack is not None else ""
                out["missing"][emission] = f"bank {ht.bank} not {where}on the {game.upper()} discs"
                continue
            fsb = fa.parse_fsb(fsb_path.read_bytes())
            wavs = _decoded(fsb_path, fsb, fsb_path.with_suffix(""), vgmstream)
            by_index = {int(w.name.split("_", 1)[0]): w for w in wavs}
            group = EMISSION_GROUP[emission]
            group_loops = (lp for lp in ht.loops if lp.group == group)
            matched = [(order, lp) for order, lp in enumerate(group_loops) if lp.index in by_index]
            loops = [
                ForzaLoop(
                    fsb.subsongs[lp.index].name,
                    lp.rpm_sample,
                    lp.rpm_min,
                    lp.rpm_max,
                    lp.volume,
                    0,
                    None,
                    ht_order=order,
                    _wav_path=by_index[lp.index],
                )
                for order, lp in matched
                if lp.volume > 0
            ]
            if not loops:
                why = f"all {len(matched)} {group} loops muted (volume <= 0)" if matched else f"no {group} loops"
                out["missing"][emission] = f"{ht_name}: {why}"
                continue
            dsp_volume, dsp_source = _dsp_volume_for(et, ht, emission)
            out["emissions"][emission] = {
                "ht": ht_name,
                "upgrade_level": level_key,
                "bank": ht.bank,
                "loops": sorted(loops, key=lambda l: l.rpm),
                "dsp_volume": dsp_volume,
                "dsp_source": dsp_source,
            }
        from dsfforza.convert import electric_sound

        motor = electric_sound.read_motor(car, game, isos, package, sources, et, out, disabled, cache, vgmstream)
        if motor:
            out["motor"] = motor
        return out
    finally:
        for s in sources:
            s.close()


def pick_emissions(forza: dict, wanted: dict[str, str] | None = None) -> dict[str, str]:
    """Set -> emission: the wanted one, else the first of SET_EMISSIONS the car has;
    the two sets get different emissions when the car has two."""
    if (motor := forza.get("motor")) and motor.alone:
        return {"A": "ElectricWet", "B": "ElectricDirect"}
    have = forza["emissions"]
    out = {}
    for name in "AB":
        order = ([wanted[name]] if wanted and wanted.get(name) else []) + list(SET_EMISSIONS[name])
        choice = next((e for e in order if e in have and e not in out.values()), None) or next(
            (e for e in order if e in have), None
        )
        if choice is None:
            raise LookupError("no usable emission: " + "; ".join(forza["missing"].values()))
        out[name] = choice
    return out


def pick_loops(loops: list[ForzaLoop], n: int, redline: float) -> list[ForzaLoop]:
    """n audible (volume > 0) loops from the lowest to the highest at or below the
    redline (+10%), chosen to minimise the largest rpm ratio between neighbours (then
    the sum of squared log gaps): each loop is pitched as little as possible before the
    crossfade hands over. Muted loops (volume <= 0) are ignored unless every input loop
    is muted (forza_engine already drops them so an all-muted emission falls back via
    pick_emissions). With fewer than n loops, the largest rpm gap is split in turn by a
    copy of its lower loop pitched to the gap's geometric middle (periodic resample: the
    loop plays faster, as the game would pitch it)."""
    from itertools import combinations

    active = [l for l in loops if l.volume > 0] or loops
    usable = [l for l in active if l.rpm <= redline * 1.1] or active
    if len(usable) < n:
        out = sorted(usable, key=lambda l: l.rpm)
        while len(out) < n:
            if len(out) == 1:
                low, rpm = out[0], out[0].rpm * 1.25
            else:
                k = max(range(len(out) - 1), key=lambda j: out[j + 1].rpm / out[j].rpm)
                low, rpm = out[k], math.sqrt(out[k].rpm * out[k + 1].rpm)
            pcm = periodic_resample(low.pcm, max(64, round(len(low.pcm) * low.rpm / rpm)))
            out.append(
                ForzaLoop(f"{low.name}@{round(rpm)}", round(rpm), low.rpm_min, low.rpm_max, low.volume, low.rate, pcm)
            )
            out.sort(key=lambda l: l.rpm)
        return out
    if len(usable) == n:
        return usable
    logs = [math.log(l.rpm) for l in usable]
    best, pick = None, None
    for mid in combinations(range(1, len(usable) - 1), n - 2):
        idx = (0, *mid, len(usable) - 1)
        gaps = [logs[b] - logs[a] for a, b in itertools.pairwise(idx)]
        key = (round(max(gaps), 6), sum(g * g for g in gaps))
        if best is None or key < best:
            best, pick = key, idx
    return [usable[i] for i in pick]


# --------------------------------------------------------------------------- audio


CUT_SLACK = 1e-9  # far above the float error of a correlation (about 1e-12 for 3000 samples)
XMA_FRAME_SAMPLES = 512  # Xbox 360 XMA2 MDCT frame size (4 x 128-sample subframes)


def _cut_candidates(x: np.ndarray, xf: int, lengths: range, tail_ref: np.ndarray):
    """The cut lengths of `seamless` that can have the largest correlation: every
    correlation at once (power-of-2 rfft cross-correlation + prefix-sum windowed energy;
    other sums than np.dot's, within ~1e-13 of them), those within CUT_SLACK of the
    largest. The loop then computes those exactly and in order. All of them if
    the inputs aren't plain finite floats."""
    if len(lengths) < 64 or xf < 1 or x.dtype != np.float64 or x.ndim != 1 or tail_ref.dtype != np.float64:
        return lengths
    lo, hi = lengths[0], lengths[-1]
    part = x[lo - xf : hi]
    if not (np.isfinite(part).all() and np.isfinite(tail_ref).all()):
        return lengths
    n_part = len(part)
    n_valid = n_part - xf + 1
    if xf >= 64:
        n_fft = 1 << (n_part - 1).bit_length()
        dots = np.fft.irfft(np.fft.rfft(part, n_fft) * np.conj(np.fft.rfft(tail_ref, n_fft)), n_fft)[:n_valid]
    else:
        dots = np.correlate(part, tail_ref, "valid")  # [k]: the cut at lo + k
    cs = np.empty(n_part + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(part * part, out=cs[1:])
    squares = np.maximum(0.0, cs[xf:] - cs[:-xf])
    approx = dots / (np.sqrt(squares) * np.linalg.norm(tail_ref) + 1e-12)
    return (lo + np.flatnonzero(approx >= approx.max() - CUT_SLACK)).tolist()


def seamless(x: np.ndarray, rate: int, max_seconds: float, fade: float = 0.06, rpm: float | None = None) -> np.ndarray:
    """A seamless loop of at most max_seconds cut from the continuous interior of x.

    Forza FSB4 subsongs are Xbox 360 XMA2 (512-sample MDCT frames): decoding from
    sample 0 starts with zero overlap-add history and ends at frame truncation, so
    x[-1] -> x[0] often carries a step discontinuity (even when len(x) <= max_seconds).
    Starting past XMA_FRAME_SAMPLES and the `fade` prefix makes `pre = x[start-xf:start]`
    exact-continuous with `x[start]`; crossfading the best-correlating tail into `pre`
    produces a zero-step wrap across both value and slope. Choosing `start` at a calm
    low-amplitude/low-slope point keeps resampling and IMA ADPCM block wrapping clean.
    When `rpm` is given, the tail search covers one 4-stroke firing cycle (2 crank
    revolutions = 120 / rpm seconds, at least `fade`).
    """
    n = len(x)
    cap = int(max_seconds * rate)
    if cap < 1:
        return x[:0]
    xf = min(int(fade * rate), cap // 3)
    margin = max(XMA_FRAME_SAMPLES, xf)
    if xf < 1 or n < margin + xf * 2 + wb.BLOCK_SAMPLES:
        return x if n <= cap else x[:cap]
    s_hi = min(margin + 2 * XMA_FRAME_SAMPLES, n - xf * 2 - wb.BLOCK_SAMPLES)
    if s_hi > margin:
        win = x[margin : s_hi + 1]
        slope = np.abs(win - x[margin - 1 : s_hi])
        start = margin + int(np.argmin(np.abs(win) + slope))
    else:
        start = margin
    pre = x[start - xf : start]
    end_lim = n - XMA_FRAME_SAMPLES if (n - start - XMA_FRAME_SAMPLES) >= xf * 2 + wb.BLOCK_SAMPLES else n
    max_len = min(cap, end_lim - start)
    if max_len < xf * 2:
        return x[start : start + cap] if start + cap <= n else x[:cap]
    if rpm is not None and rpm > 0:
        search = min(max_len - xf * 2, max(xf, int(math.ceil(120.0 / rpm * rate))))
    else:
        search = min(max_len - xf * 2, max(rate // 10, max_len // 3))
    lo = max(xf * 2, max_len - search)
    body = x[start : start + max_len]
    best, best_len = -2.0, max_len
    for length in _cut_candidates(body, xf, range(lo, max_len + 1), pre):
        seg = body[length - xf : length]
        c = float(np.dot(seg, pre) / (np.linalg.norm(seg) * np.linalg.norm(pre) + 1e-12))
        if c > best:
            best, best_len = c, length
    y = body[:best_len].copy()
    w = np.sin(np.linspace(0, math.pi / 2, xf)) ** 2
    y[best_len - xf :] = y[best_len - xf :] * (1 - w) + pre * w
    return y


def periodic_resample(x: np.ndarray, m: int) -> np.ndarray:
    """Resample one period of a periodic signal to exactly m samples (FFT)."""
    n = len(x)
    spec = np.fft.rfft(x)
    out = np.zeros(m // 2 + 1, dtype=complex)
    k = min(len(spec), len(out))
    out[:k] = spec[:k]
    if m % 2 == 0 and k == len(out) and k <= len(spec):
        out[-1] = out[-1].real
    return np.fft.irfft(out, m) * (m / n)


def to_bank_rate(x: np.ndarray, rate: int) -> np.ndarray:
    blocks = max(1, round(len(x) * RATE / rate / wb.BLOCK_SAMPLES))
    return periodic_resample(x, blocks * wb.BLOCK_SAMPLES)


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0


# --------------------------------------------------------------------------- curves


def warp(points: list[tuple[float, float]], x: float) -> float:
    """Piecewise-linear coordinate map, clamped at both ends. For bank curves use curve_at."""
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        if x <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


def warp_many(points: list[tuple[float, float]], xs: np.ndarray) -> np.ndarray:
    """[warp(points, x) for x in xs] as a float array: clamped below points[0][0]
    and above points[-1][0], taking the first bracketing segment with warp's float
    operations."""
    out = np.empty(len(xs), dtype=np.float64)
    below = xs <= points[0][0]
    out[below] = points[0][1]
    left = ~below
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        at = left & (xs <= x1)
        out[at] = y0 if x1 == x0 else y0 + (y1 - y0) * (xs[at] - x0) / (x1 - x0)
        left &= ~at
    if left.any():
        out[left] = points[-1][1]
    return out


def warp_map(old: list[float], new: list[float], top: float = 12000.0) -> list[tuple[float, float]]:
    pts = [(0.0, 0.0)] + list(zip(old, new)) + [(top, max(top, new[-1] * 1.05))]
    out = []
    for p in pts:  # keep it strictly increasing
        if not out or (p[0] > out[-1][0] and p[1] > out[-1][1]):
            out.append(p)
    return out


def cents(x: float, rpm: float) -> float:
    """The pitch a loop recorded at `rpm` needs at vehicle_rpm x, in the curves' clamp."""
    return -PITCH_LIMIT if x <= 0 else max(-PITCH_LIMIT, min(PITCH_LIMIT, 1200 * math.log2(x / rpm)))


def vehicle_rpm_span(lo: float, hi: float, engine_rpm: tuple[float, float, float] | None = None) -> tuple[float, float]:
    """The vehicle_rpm range the game sends a bank whose VSVH+94/+98 are lo/hi, with p596 0
    (research/engine-sound.md, "rpm path"). FUN_00552920 sends lo + (hi - lo) * n, at least lo,
    n = (rpm - p40) / (p42 - p40). engine_rpm = (p40, p42, p364): the engine's torque reaches 0
    at p42 * (1 + p364) (FUN_008C3CF0, research/handling.md), the top of what it drives itself
    to. Without it, the top is the redline (n = 1). Both ends widened by the noise and jitter."""
    n_top = 1.0
    if engine_rpm is not None:
        p40, p42, p364 = engine_rpm
        if p42 > p40:
            n_top = max(1.0, (p42 * (1 + p364) * (1 + RPM_NOISE) - p40) / (p42 - p40))
    return lo * (1 - RPM_JITTER), (lo + (hi - lo) * n_top) * (1 + RPM_JITTER)


def support(points) -> tuple[float, float]:
    """(a, b): a crossfade curve's gain is above 0 for a < x < b (the gain holds its first and
    last values beyond the ends)."""
    live = [k for k, p in enumerate(points) if p[1] > 0]
    if not live:
        return (0.0, 0.0)
    a = points[live[0] - 1][0] if live[0] > 0 else -math.inf
    b = points[live[-1] + 1][0] if live[-1] < len(points) - 1 else math.inf
    return (a, b)


def shared_grid(
    members: dict[int, tuple[tuple[float, float], int]], span: tuple[float, float], *, references=()
) -> dict[int, list[float]] | None:
    """x points for the pitch curves of loops crossfaded in one layer. members: Sound ->
    ((a, b) where its crossfade is above 0, its curve's point count, fixed by the template).

    Wwise joins a curve's points linearly, so between two points a curve is off
    1200 * log2(x / R) by an amount that depends only on the two x values, not on R. Loops that
    play together therefore stay in tune with each other wherever their curves share the same x
    points, as every vanilla set's curves do (one x grid per set). Here they share the knots
    (span ends, crossfade ends and any required recording RPMs) and the points added
    between knots, so they agree everywhere both are heard. Points are added where
    the largest log step remains, as long
    as every loop heard there has a point to spare. Leftover points go below the loop's range
    (x the game never sends while it is heard). None if a loop's knots don't fit its count."""
    v_min, v_top = span
    end = max(PITCH_END, v_top)
    heard = {}
    for sid, ((a, b), _n) in members.items():
        a, b = max(a, v_min), min(b, v_top)
        if a < b:
            heard[sid] = (a, b)
    raw = sorted(
        {v_min, v_top} | {x for ab in heard.values() for x in ab} | {r for r in references if v_min < r < v_top}
    )
    knots = [x for k, x in enumerate(raw) if k == 0 or x - raw[k - 1] > 0.5]
    segments = list(itertools.pairwise(knots))
    on = [[sid for sid, (a, b) in heard.items() if a < x1 and b > x0] for x0, x1 in segments]
    own = {sid: [k for k in knots if a - 0.5 <= k <= b + 0.5] for sid, (a, b) in heard.items()}
    tail = {sid: b >= v_top - 0.5 and end > v_top + 0.5 for sid, (a, b) in heard.items()}
    spare = {sid: members[sid][1] - 1 - len(own[sid]) - tail[sid] for sid in heard}
    if any(v < 0 for v in spare.values()):
        return None
    added = [0] * len(segments)
    while True:
        open_ = [k for k, sids in enumerate(on) if sids and all(spare[s] > 0 for s in sids)]
        if not open_:
            break
        k = max(open_, key=lambda j: math.log(segments[j][1] / segments[j][0]) / (added[j] + 1))
        added[k] += 1
        for s in on[k]:
            spare[s] -= 1
    out = {}
    for sid in heard:
        xs = list(own[sid])
        for k, (x0, x1) in enumerate(segments):
            if sid in on[k]:
                xs += [x0 * (x1 / x0) ** (j / (added[k] + 1)) for j in range(1, added[k] + 1)]
        xs = sorted(xs) + ([end] if tail[sid] else [])
        pad = members[sid][1] - 1 - len(xs)
        out[sid] = [0.0] + [xs[0] * j / (pad + 1) for j in range(1, pad + 1)] + xs
    return out


def _template_x(points, r: float) -> list[float]:
    """The template curve's x with the point nearest the recording rpm moved onto it."""
    xs = [p[0] for p in points]
    inner = range(1, len(xs) - 1)
    if inner:
        k = min(inner, key=lambda j: abs(math.log(max(xs[j], 1) / r)))
        if xs[k - 1] < r < xs[k + 1]:
            xs[k] = r
    return xs


def _pitch_groups(groups: list[dict], pitch: list, owner: dict[int, str]) -> list[dict]:
    """The rpm layers' {Sound: (a, b)} with every loop Sound in one: a loop Sound in no rpm
    layer is heard over the whole span, with its set's other such Sounds; a Sound in two layers
    joins them."""
    loose = {}
    for o, _rt in pitch:
        if not any(o.id in g for g in groups):
            loose.setdefault(owner.get(o.id), {})[o.id] = (-math.inf, math.inf)
    merged = []
    for g in groups + list(loose.values()):
        for h in [h for h in merged if h.keys() & g.keys()]:
            merged.remove(h)
            g = {**h, **{sid: (min(ab[0], h.get(sid, ab)[0]), max(ab[1], h.get(sid, ab)[1])) for sid, ab in g.items()}}
        merged.append(g)
    return merged


def _eligible_slot0_sounds(
    bank: wb.Bank, vsvh: bytes, sets: dict[str, list[Slot]], slot0_min: dict[str, float]
) -> dict[int, str]:
    """Slot-0 Sound ID -> set name for Sounds eligible for Forza's rpm_min cutoff.

    Only applies to a slot-0 Sound when EVERY Switch branch reaching it (e.g. player
    exterior/interior audio_mode + cameratype) also plays another set that covers idle.
    Wwise AI mode (audio_mode=0xa34e9eb1) has Set B only (0 Set A sounds on all 122
    vanilla templates), so keep its petrol idle unless a separate motor covers it.
    """
    # Both petrol sets start above idle only when the separate motor
    # supplies the low range, including set B alone for traffic.
    if slot0_min.keys() == sets.keys():
        return {sid: name for name, slots in sets.items() for sid in slots[0].sounds}
    objs = bank.by_id()
    sound_paths: dict[tuple[str, int], set[tuple]] = {}
    path_sets: dict[tuple, set[str]] = {}
    for name, off in zip("AB", VSVH_EVENTS):
        root = play_target(bank, struct.unpack_from("<I", vsvh, off)[0])
        if root is None:
            continue
        stack: list[tuple[int, tuple]] = [(root, ())]
        seen: set[tuple[int, tuple]] = set()
        while stack:
            oid, path = stack.pop()
            if (oid, path) in seen or oid not in objs:
                continue
            seen.add((oid, path))
            o = objs[oid]
            if o.type == 6:
                grp = o.info["group"]
                for sw, chs in o.info["switches"]:
                    for ch in chs:
                        stack.append((ch, (*path, (grp, sw))))
            elif o.type == 2:
                sound_paths.setdefault((name, oid), set()).add(path)
                path_sets.setdefault(path, set()).add(name)
            else:
                for ch in o.info.get("children", []):
                    stack.append((ch, path))
    eligible: dict[int, str] = {}
    for name, slots in sets.items():
        if name not in slot0_min or not slots:
            continue
        for sid in slots[0].sounds:
            paths = sound_paths.get((name, sid))
            if paths and all(any(other != name and other not in slot0_min for other in path_sets[p]) for p in paths):
                eligible[sid] = name
    return eligible


def _apply_slot0_rpm_min(
    wpts: list[tuple[float, float, int]], child: int, slot0_sounds: dict[int, str], slot0_min: dict[str, float] | None
) -> bool:
    """Apply Forza's HT rpm_min cutoff to slot 0's warped crossfade in place; returns True if applied."""
    if not slot0_min or child not in slot0_sounds or len(wpts) < 3:
        return False
    cut = slot0_min.get(slot0_sounds[child])
    if cut is None:
        return False
    cut_x = min(cut, wpts[1][0] - 1.0)
    if cut_x <= 0.0:
        return False
    # AkCurveInterpolation_Sine (1): fade in from 0 at Forza's rpm_min to 255 at slot 0's recording rpm.
    wpts[0] = (cut_x, 0.0, 1)
    return True


def _ht_pair(a: ForzaLoop, b: ForzaLoop) -> bool:
    """Original HT neighbours, in recording order, with an ordered overlap."""
    return (
        a.ht_order is not None
        and b.ht_order == a.ht_order + 1
        and a.rpm < b.rpm
        and a.rpm_min < b.rpm_min < a.rpm_max < b.rpm_max
    )


def _ht_windows(chosen: list[ForzaLoop], points: list) -> dict[int, tuple[float, float]]:
    """Slot i -> common fade interval for i and i+1 in this layer.

    FM4 0x82339618..3971c / FH1 0x82bc4f38..4fdc read the original
    neighbours even across muted records. The incoming branch wins
    until the previous maximum, so a triple delays the next fade.
    A DSF handoff to a skipped or synthetic neighbour must stay fixed.
    """
    candidates = {
        i
        for i, (a, b) in enumerate(itertools.pairwise(chosen))
        if _ht_pair(a, b) and len(points[i]) == len(points[i + 1]) == 3
    }
    while True:
        windows = {}
        for i in sorted(candidates):
            left, right = points[i], points[i + 1]
            start, end = chosen[i + 1].rpm_min, chosen[i].rpm_max
            # A flat first/last segment can move freely. Otherwise keep
            # the entire neighbouring fade, including the slot-0 cutoff.
            if i - 1 in windows:
                start = max(start, windows[i - 1][1])
            else:
                floor = left[0] if left[0][1] == left[1][1] else left[1]
                start = max(start, floor[0])
            if i + 1 not in candidates:
                ceiling = right[2] if right[2][1] == right[1][1] else right[1]
                end = min(end, ceiling[0])
            if start >= end:
                # Restoring this DSF handoff also constrains its neighbours.
                candidates.remove(i)
                break
            windows[i] = start, end
        else:
            return windows


def _apply_ht_handoffs(slots: list[Slot], chosen: list[ForzaLoop], curves: dict[int, list]) -> int:
    """Move both sides together, retaining the template's interpolation IDs."""
    ids = [next((sid for sid in slot.sounds if sid in curves), None) for slot in slots]
    windows = _ht_windows(chosen, [curves.get(sid, ()) for sid in ids])
    for i, sid in enumerate(ids):
        if i - 1 not in windows and i not in windows:
            continue
        first, peak, last = curves[sid]
        x0, x1 = windows.get(i - 1, (first[0], peak[0]))
        x2, x3 = windows.get(i, (peak[0], last[0]))
        if first[1] == peak[1]:
            x1 = x2
        if last[1] == peak[1]:
            x2 = x1
        # Constant (9) holds full gain from the end of the incoming
        # fade until the outgoing one. A shared peak needs no extra point.
        plateau = [(x1, peak[1], 9)] if x1 < x2 else []
        curves[sid] = [(x0, *first[1:]), *plateau, (x2, *peak[1:]), (x3, *last[1:])]
    return len(windows)


def _apply_layer_fades(curves, slots, chosen, slot0_sounds, slot0_min, counts):
    # Resolve the existing cutoffs first so an HT handoff cannot displace them.
    for sid, pts in curves.items():
        counts["slot0_rpm_min"] += _apply_slot0_rpm_min(pts, sid, slot0_sounds, slot0_min)
    if chosen:
        counts["ht_handoffs"] += _apply_ht_handoffs(slots, chosen, curves)


def _rpm_volume(rt):
    return rt["rtpc"] == RPM and rt["param"] == 0 and rt["scaling"] == 2


def _resize_layer_points(obj, resized):
    # Driver.exe 0x00c8b48d..b4d6 reads u16 RTPC counts, unlike the u32
    # association counts. Both precede 12-byte points. Apply all edits from
    # the end of the object so neither array invalidates the other's offsets.
    for at, old_count, fmt, pts in sorted(resized, reverse=True):
        data = struct.pack(fmt, len(pts)) + b"".join(struct.pack("<ffI", *p) for p in pts)
        obj.body = obj.body[: at - struct.calcsize(fmt)] + data + obj.body[at + 12 * old_count :]


def retune(
    bank: wb.Bank,
    vsvh: bytes,
    sets: dict[str, list[Slot]],
    new_rpm: dict[int, float],
    lo_hi_old: tuple[float, float],
    lo_hi_new: tuple[float, float],
    span: tuple[float, float] | None = None,
    slot0_min: dict[str, float] | None = None,
    selected: dict[str, list[ForzaLoop]] | None = None,
    *,
    hybrid: bool = False,
    volumes: dict[str, list] | None = None,
) -> dict:
    """Every vehicle_rpm curve and layer crossfade but the loops' pitch warped from the
    template's rpm points to the new ones (a loop set's from its loops' recording rpms, the
    rest from VSVH+94/+98). For retained HT neighbours in `selected`, use their
    authored overlap within the layer's other fades. `slot0_min`: optional per-set Forza rpm_min cutoff above idle
    (FH1 default.xex 0x82bc4f14 mutes a loop below its rpm_min), applied to slot 0's
    crossfade when the other set or the motor covers idle. Then the pitch curves, 1200 * log2(x / R) for
    the new R on x points shared by the loops of each crossfade layer (shared_grid) over
    `span`, the vehicle_rpm range the game sends (vehicle_rpm_span; default VSVH+94..+98)."""
    maps = {
        name: warp_map([s.recording for s in slots], [new_rpm[s.media] for s in slots])
        for name, slots in sets.items()
        if slots
    }
    other = warp_map(list(lo_hi_old), list(lo_hi_new))
    span = span or (float(lo_hi_new[0]), float(lo_hi_new[1]))
    owner = set_of_objects(bank, vsvh)
    sound_media = {sid: s.media for slots in sets.values() for s in slots for sid in s.sounds}
    slot0_sounds = _eligible_slot0_sounds(bank, vsvh, sets, slot0_min) if slot0_min else {}
    counts = {
        "pitch": 0,
        "warped": 0,
        "xfade": 0,
        "shared_grid": 0,
        "layer_vol_zeroed": 0,
        "slot0_rpm_min": 0,
        "ht_handoffs": 0,
    }
    pitch = []  # (Sound, its pitch curve)
    groups = []  # per rpm crossfade layer: {Sound: (a, b)}

    def warped(m, points):
        return [(warp(m, x), y, i) for x, y, i in points]

    for o in bank.objects:
        name = owner.get(o.id)
        m = maps.get(name, other)
        resized = []
        for rt in o.info.get("rtpcs", []):
            if rt["rtpc"] == RPM and rt["param"] == 2 and o.id in sound_media:
                pitch.append((o, rt))
            elif rt["rtpc"] == RPM:
                bank.set_points(o, rt["at"], warped(m, rt["points"]))
                counts["warped"] += 1
        for layer in (lay for lay in o.info.get("layers", []) if lay["xfade_rtpc"] == RPM):
            group = {}
            curves = {sid: warped(m, pts) for sid, pts, _ in layer["assoc"]}
            _apply_layer_fades(curves, sets.get(name), (selected or {}).get(name), slot0_sounds, slot0_min, counts)
            for child, points, at in layer["assoc"]:
                wpts = curves[child]
                if len(wpts) == len(points):
                    bank.set_points(o, at, wpts)
                else:
                    resized.append((at, len(points), "<I", wpts))
                counts["xfade"] += 1
                if child in sound_media:
                    a, b = support(wpts)
                    # Even a loop muted before R needs its 0-cent crossing:
                    # sound_rpm uses it to identify and order the bank's slots.
                    group[child] = (a, max(b, new_rpm[sound_media[child]]))
            groups.append(group)
            for rt in (rt for rt in layer["rtpcs"] if rt["rtpc"] == RPM):
                if volumes and name in volumes and _rpm_volume(rt):
                    resized.append((rt["at"], len(rt["points"]), "<H", volumes[name]))
                    counts["layer_vol_dynamic"] = counts.get("layer_vol_dynamic", 0) + 1
                elif rt["param"] == 0:
                    # Motor layers and FH4 still carry all gain in Sound.volume.
                    bank.set_points(o, rt["at"], [(warp(m, x), 0.0, i) for x, _y, i in rt["points"]])
                    counts["layer_vol_zeroed"] += 1
                else:
                    bank.set_points(o, rt["at"], warped(m, rt["points"]))
                    counts["warped"] += 1
        _resize_layer_points(o, resized)
    sizes = {o.id: len(rt["points"]) for o, rt in pitch}
    grid = {}
    for g in _pitch_groups(groups, pitch, owner):
        members = {sid: (ab, sizes[sid]) for sid, ab in g.items() if sid in sizes}
        # electric_sound._pitch_layer adds each petrol voice's own zero
        # crossing. Share those knots with the motor too, since HT fade
        # endpoints no longer necessarily include the recording RPMs.
        refs = [new_rpm[sound_media[sid]] for sid in members] if hybrid else ()
        xs = shared_grid(members, span, references=refs) if members else None
        grid |= {sid: xs.get(sid) if xs else None for sid in members}
    for o, rt in pitch:
        r = new_rpm[sound_media[o.id]]
        xs = grid.get(o.id)  # None: never heard over the span, or more knots than points
        counts["shared_grid"] += xs is not None
        xs = xs or _template_x(rt["points"], r)
        bank.set_points(o, rt["at"], [(x, cents(x, r), 4) for x in xs])  # 4: linear
        counts["pitch"] += 1
    bank.reparse()
    return counts


def pitch_error(bank: wb.Bank, vsvh: bytes, span: tuple[float, float] | None = None, step: float = 10.0) -> dict:
    """How far the loops' pitch curves are from 1200 * log2(x / R) over the vehicle_rpm span
    (default VSVH+94..+98), R each curve's recording_rpm, where the loop's crossfade is above 0:
    "error", the largest error of any loop (cents), and "detune", the largest difference
    between two loops of one crossfade layer heard at the same x."""
    lo, hi = struct.unpack_from("<II", vsvh, 0x94)
    v_min, v_top = span or (lo, hi)
    xs = np.arange(v_min, v_top + step, step)
    objs = bank.by_id()
    loops = {sid for slots in loop_sets(bank, vsvh).values() for s in slots for sid in s.sounds}

    pos_x = xs > 0.0
    safe_x = np.where(pos_x, xs, 1.0)
    log2_x = np.log2(safe_x)

    def curve(sid):
        pts = next(rt["points"] for rt in objs[sid].info["rtpcs"] if rt["rtpc"] == RPM and rt["param"] == 2)
        r = recording_rpm(pts)
        exact = np.where(pos_x, np.clip(1200.0 * (log2_x - math.log2(r)), -PITCH_LIMIT, PITCH_LIMIT), -PITCH_LIMIT)
        return curve_at_many(pts, xs) - exact

    worst, detune = 0.0, 0.0
    for o in bank.objects:
        for layer in o.info.get("layers", []):
            if layer["xfade_rtpc"] != RPM:
                continue
            rows = []
            for child, points, _ in layer["assoc"]:
                if child not in loops:
                    continue
                heard = curve_at_many(points, xs) > 0
                err = curve(child)
                if heard.any():
                    worst = max(worst, float(np.abs(err[heard]).max()))
                rows.append((heard, err))
            for (h0, e0), (h1, e1) in itertools.combinations(rows, 2):
                both = h0 & h1
                if both.any():
                    detune = max(detune, float(np.abs(e0[both] - e1[both]).max()))
    return {"error": round(worst, 1), "detune": round(detune, 1)}


# --------------------------------------------------------------------------- preview


# Driver.exe 1.04 0x00c54917..492b, 0x00c674d0..75c4 and 0x00c85600.
# The three [0, 1] tables store float samples of double-argument functions.
_RTPC_INTERVALS = 333 - 1


def _rtpc_tables():
    u = np.arange(_RTPC_INTERVALS + 1) / _RTPC_INTERVALS
    # 0x00c85740 (double at 0x00ea7020), 0x00c85750 (0x00de3010), 0x00c85930.
    power = u**1.41
    recip = 1 - np.sin((1 - u) * float(np.float32(math.pi / 2)))
    return tuple(a.astype(np.float32) for a in (power, recip, u**3))


_POWER, _RECIP, _CUBIC = _rtpc_tables()


def _lookup(table, pos):
    # 0x00c856e0 truncates the index and retains the fraction on the x87
    # stack. At the upper endpoint use the last interval at fraction 1.
    i = np.minimum(pos.astype(np.intp), len(table) - 2)
    a = table[i].astype(np.float64)
    return a + (pos - i) * (table[i + 1] - a)


def _weight(kind, t):
    """Driver.exe 0x00c678b0, jump table 0x00c67b04. SSE inputs, x87 blends."""
    if kind in (3, 5):
        # InvSCurve (0x00c67a7a) and SCurve (0x00c679f3) each use two
        # half-height reciprocal sine arcs, one of them reflected.
        upper = t >= 0.5
        reflect = upper if kind == 5 else ~upper
        u = np.where(upper, t - 0.5, t) * 2
        y = _lookup(_RECIP, np.where(reflect, 1 - u, u).astype(np.float64) * _RTPC_INTERVALS)
        return (upper + np.where(reflect, 1 - y, y)) * 0.5
    # Log3/Sine/Log1 reflect Exp3/SineRecip/Exp1 in both axes.
    table = {0: _CUBIC, 1: _RECIP, 2: _POWER, 6: _POWER, 7: _RECIP, 8: _CUBIC}[kind]
    u = 1 - t if kind < 3 else t
    y = _lookup(table, u.astype(np.float64) * _RTPC_INTERVALS)
    return 1 - y if kind < 3 else y


def curve_at(points, x: float) -> float:
    return float(curve_at_many(points, np.array([x]))[0])


def curve_at_many(points, xs: np.ndarray) -> np.ndarray:
    """Evaluate bank (x, y, interp) knots before scaling. Bare pairs are linear maps."""
    if len(points[0]) == 2:
        return warp_many(points, xs)
    # 0x00c659a8..65a72: stop at the first knot >= x. Only strictly
    # interior samples use the lower knot's type, even for Constant (9).
    xs = np.asarray(xs, dtype=np.float32)
    if np.any(xs[1:] < xs[:-1]):
        grid, sample = np.unique(xs, return_inverse=True)
        return curve_at_many(points, grid)[sample]
    # The sweep grid is sorted. Slice each interval once instead of
    # scanning the whole grid for every pitch knot.
    knots, values, kinds = np.asarray(points, dtype=np.float32).T
    left = np.searchsorted(xs, knots)
    right = np.searchsorted(xs, knots, side="right")
    out = np.empty_like(xs)
    start = right[0]
    out[:start] = values[0]
    for i, kind in enumerate(kinds[:-1]):
        if right[i + 1] <= start:
            continue
        a, b = values[i : i + 2]
        at = slice(start, left[i + 1])
        start = right[i + 1]
        out[at.stop : start] = b
        if kind >= 9 or a == b:  # 9 holds, higher IDs fall through with weight 0 at 0x00c678bd.
            out[at] = a
            continue
        t = (xs[at] - knots[i]) / (knots[i + 1] - knots[i])
        if kind == 4:  # SSE subss/divss/mulss/addss at 0x00c659f2
            out[at] = a + t * (b - a)
        else:
            out[at] = float(a) + _weight(int(kind), t) * (float(b) - float(a))
    out[start:] = values[-1]
    return out.astype(np.float64)


# Scaling 2 follows interpolation (0x00c65a8c). 0x00c676e7..771e builds
# another 333 floats over the float32 endpoints of 0x00c85800.
_DB_MAX = float(np.float32(wb.DB963_MAX))
_DB_SCALE = float(np.float32(_RTPC_INTERVALS / (2 * _DB_MAX)))
_DB_TABLE = np.array([wb.db963_to_db(y) for y in np.linspace(-_DB_MAX, _DB_MAX, _RTPC_INTERVALS + 1)], dtype=np.float32)


def _volume_curve(rt, xs):
    y = curve_at_many(rt["points"], xs)
    if rt["scaling"] != 2:
        return y
    # 0x00c858d0 clamps to the actual first/last samples outside the domain.
    pos = np.where(y >= _DB_MAX, _RTPC_INTERVALS, np.maximum(y + _DB_MAX, 0) * _DB_SCALE)
    return _lookup(_DB_TABLE, pos).astype(np.float32).astype(np.float64)


# 0x00c8be79 passes scaling 1 for layer associations. 0x00c67693..76ba
# builds one float per integer 0..255 with 0x00c857b0 (zero is special).
_FADE_MAX = 255
_FADE_TABLE = np.zeros(_FADE_MAX + 1, dtype=np.float32)
_FADE_TABLE[1:] = (20 * np.log10(np.arange(1, _FADE_MAX + 1) / _FADE_MAX) + wb.DB963_MAX) * (_FADE_MAX / wb.DB963_MAX)


def _voice_db(db, fade):
    # 0x00c65a9e scales the interpolated knot value. 0x00c758f0..75994
    # applies this mute ratio to the distance from -96.3 dB after the ceiling.
    scaled = _lookup(_FADE_TABLE, fade).astype(np.float32)
    ratio = scaled * np.float32(1 / _FADE_MAX)
    capped = np.minimum(np.float32(db), 0)
    return (capped + _DB_MAX) * ratio - _DB_MAX


def _voice_gain(db, fade):
    effective = _voice_db(db, fade).astype(np.float64)
    return np.where(fade > 0, 10.0 ** (effective / 20.0), 0.0)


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


def write_wav(path: Path, x: np.ndarray, rate: int = RATE) -> None:
    wb.write_wav(path, [np.clip(np.round(x * 32767), -32768, 32767).astype(int)], rate)


def same_structure(host: wb.Bank, new: wb.Bank, mapping: dict[int, int], old_bank: int) -> list[str]:
    """The new bank must be the template's hierarchy under the ID mapping: same objects
    in the same order and sizes apart from layer crossfade and RPM volume points,
    same parsed fields; only curve points, Sound initial
    volume, media offsets/sizes and IDs may differ."""
    m = dict(mapping)
    m[old_bank] = new.bank_id

    def norm(v, key="", *, allow_volume: bool = False):
        if key in ("points", "refs", "at", "offset", "size", "offset_at"):
            return None
        if allow_volume and key in ("volume", "volume_at"):
            return None
        if isinstance(v, dict):
            return {k: norm(x, k, allow_volume=allow_volume) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [norm(x, allow_volume=allow_volume) for x in v]
        if isinstance(v, int):
            return m.get(v, v)
        return v

    def fixed_size(obj):
        size = len(obj.body)
        for layer in obj.info.get("layers", []):
            size -= 12 * sum(len(pts) for _, pts, _ in layer["assoc"])
            if layer["xfade_rtpc"] == RPM:
                size -= 12 * sum(len(rt["points"]) for rt in layer["rtpcs"] if _rpm_volume(rt))
        return size

    problems = []
    if len(host.objects) != len(new.objects):
        return [f"object count {len(host.objects)} -> {len(new.objects)}"]
    for a, b in zip(host.objects, new.objects):
        if a.type != b.type or m.get(a.id) != b.id or fixed_size(a) != fixed_size(b):
            problems.append(f"{a.kind} {a.id:08x}: type/id/size changed")
            continue
        allow_vol = a.type == 2
        info = {k: v for k, v in a.info.items() if k != "layers"}
        layers = [{**l, "assoc": [(c, None, None) for c, _, _ in l["assoc"]]} for l in a.info.get("layers", [])]
        new_layers = [{**l, "assoc": [(c, None, None) for c, _, _ in l["assoc"]]} for l in b.info.get("layers", [])]
        if norm(info, allow_volume=allow_vol) != norm(
            {k: v for k, v in b.info.items() if k != "layers"}, allow_volume=allow_vol
        ) or norm(layers) != norm(new_layers):
            problems.append(f"{a.kind} {a.id:08x}: fields differ")
    if [len(w) > 0 for _, w in host.media] != [len(w) > 0 for _, w in new.media] or [
        m.get(i, i) for i, _ in host.media
    ] != [i for i, _ in new.media]:
        problems.append("media list differs")
    return problems


# --------------------------------------------------------------------------- build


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


def _peak_normalize(x: np.ndarray, target: float = PEAK_TARGET) -> np.ndarray:
    """Peak-normalize a single loop WAV independently to `target` (0.97, matching vanilla
    DSF's median 0.968), preserving silent arrays."""
    peak = float(np.abs(x).max()) if len(x) else 0.0
    return x * (target / peak) if peak > 0 else x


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


# --------------------------------------------------------------------------- port_car step


def template_order(index: dict, ranking: list[int], first: list[int] | None = None, limit: int = 3) -> list[int]:
    """Usable templates (vanilla_index "why" empty) in preference order: `first`
    (an explicit sound host), then the sound ranking, at most `limit`, and the
    370Z (227) as the proven fallback."""
    out = []
    for sid in list(first or []) + list(ranking):
        row = index["banks"].get(sid)
        if row and not row["why"] and sid not in out:
            out.append(sid)
        if len(out) >= limit:
            break
    if 227 not in out and 227 in index["banks"] and not index["banks"][227]["why"]:
        out.append(227)
    return out


class Plan:
    """The Forza sound of one car, built lazily per (template, loop length) in
    preference order; port_car.build_car installs candidates until the NONR fits."""

    def __init__(
        self,
        stream,
        entries,
        media: str,
        game: str,
        forza: dict,
        templates: list[int],
        reserved: set[int],
        engine: int | None,
        engine_text: str,
        log=print,
        *,
        namespace: int | None = None,
    ):
        self.stream, self.entries = stream, entries
        self.media, self.game = media, game.lower()
        self.namespace = car_namespace(self.game, self.media) if namespace is None else namespace
        self.forza, self.templates, self.reserved = forza, templates, reserved
        self.engine, self.engine_text, self.log = engine, engine_text, log
        self.engine_rpm: tuple[float, float, float] | None = None  # (p40, p42, p364), see build_sound
        self.built: list[Sound] = []
        self.failures: list[str] = []
        self._order = [(t, s) for t in templates for s in MAX_SECONDS]
        self._next = 0

    def set_engine_rpm(self, engine_rpm: tuple[float, float, float] | None) -> None:
        """The car's (p40, p42, p364); the candidates built for other values are dropped."""
        if engine_rpm != self.engine_rpm:
            self.engine_rpm = engine_rpm
            self.built, self.failures, self._next = [], [], 0
            self._order = [(t, s) for t in self.templates for s in MAX_SECONDS]

    def candidates(self):
        k = 0
        while True:
            if k < len(self.built):
                yield self.built[k]
                k += 1
                continue
            if self._next >= len(self._order):
                return
            template, seconds = self._order[self._next]
            self._next += 1
            try:
                sbak, vsvh = self.template(template)
                sound = build_sound(
                    sbak,
                    vsvh,
                    self.forza,
                    namespace=self.namespace,
                    reserved=self.reserved,
                    tag=f"dsfforza:{template}",
                    max_seconds=seconds,
                    engine=self.engine,
                    bank_name=f"dsfforza_{self.game}_{self.media}",
                    engine_rpm=self.engine_rpm,
                )
            except (ValueError, RuntimeError, LookupError, KeyError) as error:
                self.failures.append(f"template {template}: {error}")
                self.log(f"  forza sound: template {template} failed: {error}")
                # drop the template's other loop lengths; _next counts the entries kept before
                # the failed one, so the next entry tried is the one that followed it (#594)
                self._next = sum(o[0] != template for o in self._order[: self._next - 1])
                self._order = [o for o in self._order if o[0] != template]
                continue
            sound.report.update(template=template, media=self.media, game=self.game, engine=self.engine_text)
            self.built.append(sound)

    def template(self, sid: int) -> tuple[bytes, bytes]:
        from dsfforza.build import clone_vehicle as cv
        from dsfforza.formats.vehicles import find

        for s, index, kind in cv.sslp_records(self.stream, self.entries):
            if s == sid and kind == 0:
                vsrt = find(find(self.entries[index].children, "NONR").children, "VSRT")
                parts = {c.tag: cv.read_leaf(self.stream, c) for c in vsrt.children}
                return parts["SBAK"], parts["VSVH"]
        raise KeyError(f"no vanilla vehicle {sid}")


def install(full, sbak: bytes, vsvh: bytes, stream=None) -> dict:
    """Put a converted sound into a VEHC full entry's NONR/VSRT: new SBAK, the VSVH
    with the entry's own ID at +0, and no GRBK. Returns what was replaced."""
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.formats.vehicles import find

    nonr = find(full.children, "NONR")
    at = next(n for n, c in enumerate(nonr.children) if c.tag == "VSRT")
    vsrt = copy.deepcopy(nonr.children[at])
    old = find(vsrt.children, "VSVH")
    old_vsvh = old.payload if old.payload is not None else cv.read_leaf(stream, old)
    v = bytearray(vsvh)
    v[0:4] = old_vsvh[0:4]
    old.payload = bytes(v)
    find(vsrt.children, "SBAK").payload = sbak
    had_grbk = any(c.tag == "GRBK" for c in vsrt.children)
    vsrt.children = [c for c in vsrt.children if c.tag != "GRBK"]
    nonr.children[at] = vsrt
    return {"dropped_grbk": had_grbk}


def summary(report: dict) -> dict:
    """The batch report's per-car sound line."""
    if not report.get("ok"):
        return {"forza": False, "reason": report.get("reason")}
    return {
        "forza": True,
        "template": report["template"],
        "bank_id": report["bank_id"],
        "sbak_bytes": report["sbak_bytes"],
        "max_seconds": report["max_seconds"],
        "idle_redline": report["vsvh_rpm_range"],
        "vehicle_rpm_span": report.get("vehicle_rpm_span"),
        "pitch_error": report.get("pitch_error"),
        "p596": report.get("p596"),
        "engine_type": report["engine_type"]["state"],
        **({"motor": report["motor"]["bank"]} if "motor" in report else {}),
        **{
            f"set_{k}": {
                "emission": s["emission"],
                "bank": s["bank"],
                "loops_used": len(s["loops"]),
                "loops_available": s["available"],
                "rpms": [row["rpm"] for row in s["loops"]],
                "pitch": report["pitch"][k]["pitch"],
                "pitch_main": report["pitch"][k].get("pitch_main"),
            }
            for k, s in report["sets"].items()
        },
    }


# --------------------------------------------------------------------------- lint


def lint_bank(bank: wb.Bank, vsvh: bytes) -> list[str]:
    """Problems of a vehicle bank with its VSVH: every event field resolves to an
    Event of the bank whose actions are in the bank and whose Play/Stop targets
    exist (in the bank or not: shared objects live in other banks)."""
    problems = []
    objs = bank.by_id()
    for off in EVENT_FIELDS:
        v = struct.unpack_from("<I", vsvh, off)[0]
        if not v:
            continue
        ev = objs.get(v)
        if ev is None or ev.type != 4:
            problems.append(f"VSVH+{off:02X} {v:08x} is not an Event of bank {bank.bank_id:08x}")
            continue
        missing = [a for a in ev.info["actions"] if a not in objs or objs[a].type != 3]
        if missing:
            problems.append(f"VSVH+{off:02X} event {v:08x}: actions {[f'{a:08x}' for a in missing]} not in the bank")
    for name, off in zip("AB", VSVH_EVENTS):
        v = struct.unpack_from("<I", vsvh, off)[0]
        if v and play_target(bank, v) not in objs:
            problems.append(f"set {name} (VSVH+{off:02X}) plays nothing in the bank")
    return problems


def _content(bank: wb.Bank, raw_sbak: bytes | None = None) -> dict[int, bytes]:
    """ID -> content digest for everything a bank defines. Masked, as they differ
    between vanilla banks sharing an object: references to the bank's own ID (Sound
    file IDs, Play actions' bank), a Sound's media offset (where the media sits in
    this bank file) and an ActorMixer's children list (each bank lists only its
    own children of a shared mixer)."""
    out = {bank.bank_id: hashlib.sha1(raw_sbak if raw_sbak is not None else bank.build()).digest()}
    for mid, wem in bank.media:
        out[mid] = hashlib.sha1(wem).digest()
    own = struct.pack("<I", bank.bank_id)
    for o in bank.objects:
        body = bytearray(o.body)
        for at in o.info["refs"]:
            if body[at : at + 4] == own:
                body[at : at + 4] = b"\0\0\0\0"
        if "offset_at" in o.info:
            body[o.info["offset_at"] : o.info["offset_at"] + 4] = b"\0\0\0\0"
        if o.type == 7:
            body = body[: len(body) - 4 - 4 * len(o.info["children"])]
        out[o.id] = hashlib.sha1(bytes([o.type]) + bytes(body)).digest()
        for layer in o.info.get("layers", []):
            out[layer["id"]] = out[o.id]
    return out


def is_forza_bank(bank: wb.Bank) -> bool:
    try:
        return any(name.startswith("dsfforza") for bid, name in bank.stid() if bid == bank.bank_id)
    except StopIteration:
        return False


def bank_defined_ids(raw_sbak: bytes) -> tuple[bool, frozenset[int]]:
    """`(is_forza, defined_ids)` of a raw SBAK Wwise bank (bank, HIRC objects, layers, media)."""
    bank = wb.Bank.parse(raw_sbak)
    return is_forza_bank(bank), frozenset(bank_ids(bank, references=False))


def _vsrt_children(stream, vehc):
    """Return the child entries of `vehc`'s `NONR/VSRT`, or None. Works on both parsed
    and depth-0 shallow VEHC entries without parsing `MDXN/DRSP`."""
    from dsfforza.formats.chnk import read_chunk

    if vehc.children is not None:
        nonr = next((c for c in vehc.children if c.tag == "NONR"), None)
        if nonr is None:
            return None
        vsrt = next((c for c in nonr.children if c.tag == "VSRT"), None)
        return vsrt.children if vsrt is not None else None
    top = read_chunk(stream, vehc.offset, depth=0).entries
    nonr = next((c for c in top if c.tag == "NONR"), None)
    if nonr is None:
        return None
    nonr_ch = read_chunk(stream, nonr.offset, depth=0).entries
    vsrt = next((c for c in nonr_ch if c.tag == "VSRT"), None)
    if vsrt is None:
        return None
    return read_chunk(stream, vsrt.offset, depth=0).entries


def _sound_records(stream, root_entries) -> dict:
    """lint's per-archive tables, streamed one car at a time so the archive's hundreds of
    raw SBAK blobs and parsed Banks (~1.6 GiB on a full roster) are never held at once:
    "index" {spool ID: root entry index or None}, "content" {spool ID: {id: sha1}},
    "by_id" {id: set[spool ID]}."""
    from dsfforza.build import clone_vehicle as cv

    index_map: dict[int, int] = {}
    has_vsrt: dict[int, bool] = {}
    content: dict[int, dict[int, bytes]] = {}
    by_id: dict[int, set[int]] = {}
    by_sha1: dict[bytes, dict[int, bytes]] = {}
    for sid, index, kind in cv.sslp_records(stream, root_entries):
        if kind != 0:
            continue
        index_map[sid] = index
        vsrt_ch = _vsrt_children(stream, root_entries[index])
        has_vsrt[sid] = vsrt_ch is not None
        if vsrt_ch is None:
            continue
        sbak_entry = next((c for c in vsrt_ch if c.tag == "SBAK"), None)
        vsvh_entry = next((c for c in vsrt_ch if c.tag == "VSVH"), None)
        if sbak_entry is None or vsvh_entry is None:
            continue
        raw_sbak = cv.read_leaf(stream, sbak_entry)
        sig = hashlib.sha1(raw_sbak).digest()
        c = by_sha1.get(sig)
        if c is None:
            with contextlib.suppress(ValueError, KeyError, struct.error):
                bank = wb.Bank.parse(raw_sbak)
                c = _content(bank, raw_sbak)
                by_sha1[sig] = c
        if c is not None:
            content[sid] = c
            for i in c:
                by_id.setdefault(i, set()).add(sid)
    return {"index": index_map, "has_vsrt": has_vsrt, "content": content, "by_id": by_id}


def lint(
    stream, root_entries, spool_id: int, reserved: set[int] | None = None, cache: dict | None = None
) -> list[tuple[bool, str]]:
    """Checks of a vehicle's engine sound in an archive: VSRT parts, the bank's parse and
    byte-identical rebuild, media/offset consistency, VSVH event fields, and ID
    uniqueness across the archive. A dsfforza bank's IDs (bank, objects, layers,
    media) must be its own: no other vehicle's bank and no reserved (vanilla or
    WWiseDefault.pck) ID may equal them. Any other bank may share IDs only with
    banks that give them the same content (clones and sound hosts share their
    template's bank, as vanilla cars do). `cache` (a dict kept between calls for the
    same archive): every vehicle's bank indexed once, for linting many cars."""
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.formats.vehicles import find

    if cache is None:
        cache = {}
    if "index" not in cache:
        cache.update(_sound_records(stream, root_entries))
    rows: list[tuple[bool, str]] = []
    if spool_id not in cache["index"]:
        return [(False, f"sound: no kind-0 entry for spool {spool_id}")]
    if not cache["has_vsrt"].get(spool_id):
        return [(False, "sound: the full entry has no NONR/VSRT")]
    nonr = find(root_entries[cache["index"][spool_id]].children, "NONR")
    vsrt = next(c for c in nonr.children if c.tag == "VSRT")
    own = {c.tag: cv.read_leaf(stream, c) for c in vsrt.children}
    vsvh = own.get("VSVH", b"")
    rows.append(
        (
            len(vsvh) == VSVH_SIZE and struct.unpack_from("<I", vsvh, 0)[0] == spool_id,
            f"sound: VSVH is {VSVH_SIZE:#x} bytes with the spool ID at +0",
        )
    )
    try:
        raw_sbak = own["SBAK"]
        bank = wb.Bank.parse(raw_sbak)
    except (ValueError, KeyError, struct.error) as error:
        rows.append((False, f"sound: SBAK does not parse or rebuild byte-identically ({error})"))
        return rows
    rows.append(
        (
            True,
            f"sound: bank {bank.bank_id:08x} parses (v{bank.header[0]}, {len(bank.objects)} objects, "
            f"{len(bank.media)} media) and rebuilds byte-identically",
        )
    )
    problems = bank.validate()
    rows.append(
        (
            not problems,
            "sound: every Sound's offset/size points at its media, whole ADPCM blocks"
            + (": " + "; ".join(problems[:3]) if problems else ""),
        )
    )
    problems = lint_bank(bank, vsvh) if len(vsvh) == VSVH_SIZE else ["short VSVH"]
    rows.append(
        (
            not problems,
            "sound: VSVH event fields resolve to Events of the bank"
            + (": " + "; ".join(problems[:3]) if problems else ""),
        )
    )
    forza = is_forza_bank(bank)
    mine = cache["content"].get(spool_id) or _content(bank, raw_sbak)
    clashes, shared = [], set()
    near = set().union(*(cache["by_id"].get(i, ()) for i in mine))
    cache.setdefault("near", {})[spool_id] = sorted(sid for sid in near if sid != spool_id)
    for sid in cache["content"]:
        if sid == spool_id or sid not in near:
            continue
        theirs = cache["content"][sid]
        for i in set(mine) & set(theirs):
            if forza or mine[i] != theirs[i]:
                clashes.append(f"{i:08x} with {sid}")
            else:
                shared.add(sid)
    if forza:
        lo, hi = struct.unpack_from("<II", vsvh, 0x94)
        sets = loop_sets(bank, vsvh)
        rows.append((0 < lo < 5000 and lo < hi < 15000, f"sound: rpm range {lo}..{hi} within the VSVH+94/+98 rules"))
        rows.append(
            (all(sets.values()), f"sound: both loop sets hold embedded loops ({len(sets['A'])}+{len(sets['B'])})")
        )
        extra = set_media(bank, vsvh) - {s.media for v in sets.values() for s in v}
        rows.append(
            (
                not extra,
                "sound: the loop sets play no media but the rpm loops (no template idle grains)"
                + (f" ({len(extra)} more)" if extra else ""),
            )
        )
        rows.append(
            (
                not clashes,
                "sound: Forza bank IDs are unique in the archive"
                + (f" (clashes: {', '.join(clashes[:4])})" if clashes else f" ({len(mine)} IDs)"),
            )
        )
        if reserved is not None:
            hit = sorted(i for i in mine if i in reserved)
            rows.append(
                (
                    not hit,
                    "sound: no Forza bank ID is a vanilla or WWiseDefault.pck ID"
                    + (f" ({', '.join(f'{i:08x}' for i in hit[:4])})" if hit else ""),
                )
            )
    else:
        rows.append(
            (
                not clashes,
                "sound: IDs shared with other vehicles' banks have the same content"
                + (f" (shared with {sorted(shared)[:6]})" if shared and not clashes else "")
                + (f" (differ: {', '.join(clashes[:4])})" if clashes else ""),
            )
        )
    return rows


# --------------------------------------------------------------------------- apply, the CLI


def apply(archive: Path, target: Path, spool: int, sound: Path) -> dict:
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.build import port_car
    from dsfforza.formats.vehicles import find

    sbak = (sound / "SBAK.bin").read_bytes()
    vsvh_new = (sound / "VSVH.bin").read_bytes()
    with archive.open("rb") as s:
        root = read_chunk(s, 0)
        entries = root.entries
        nonr_limit, mdxn_max = port_car.vanilla_limits(s, entries)
        done = []
        for sid, index, kind in cv.sslp_records(s, entries):
            if sid - 1000 * kind != spool:
                continue
            vehc = entries[index]
            if not any(c.tag == "VSRT" for c in find(vehc.children, "NONR").children):
                continue
            result = install(vehc, sbak, vsvh_new, s)
            sizes, problems = port_car.check_entry(vehc, kind, nonr_limit, mdxn_max)
            if problems:
                raise SystemExit(f"spool {sid} kind {kind}: " + "; ".join(problems))
            done.append(
                {"spool": sid, "kind": kind, "nonr": hex(sizes["NONR"]), "nonr_limit": hex(nonr_limit[kind]), **result}
            )
        if not done:
            raise SystemExit(f"no VEHC with a VSRT for spool {spool}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as out:
            write_chunk(out, s, entries, root.version)
    return {"archive": str(target), "entries": done}


def _cache_tuning(args) -> None:
    from dsfforza.build import forza_roster as roster
    from dsfforza.formats import forza_audio as fa

    images = args.iso or roster.default_images()
    mounts = []
    for game in ("fm4", "fh1"):
        root = args.cache / game
        for path in isos_for(game, images):
            mounts.append((path, _disc_folder(root, path), False))
    if not mounts:
        raise SystemExit("no FH1 or FM4 disc images")
    for pack in roster.unique_packages(roster.dlc_packages(args.dlc)):
        folder = args.cache / "fm4" / "dlc" / package_content_id(pack.path) / "tuning"
        mounts.append((pack.path, folder, True))
    for path, folder, dlc in mounts:
        with contextlib.closing(fa.Source(str(path))) as source:
            fa.cache_tuning(source, folder, dlc=dlc, refresh=True)
        print(f"{path.name} -> {folder}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    warm = sub.add_parser("cache-tuning", help="cache disc and DLC tuning for use with existing FSB/WAV banks")
    warm.add_argument("--iso", type=Path, action="append", help="repeat for each disc (default: assets/*.iso)")
    warm.add_argument("--dlc", type=Path, help="FM4 DLC folder or package (default: assets/)")
    warm.add_argument("--cache", type=Path, default=CACHE, help="sound cache root (default: out/cache/sound)")
    c = sub.add_parser("convert")
    c.add_argument("--car", required=True, help="Forza media name, e.g. MAZ_RX7_97")
    c.add_argument("--game", choices=("fh1", "fm4"), required=True)
    c.add_argument("--host", type=int, default=227, help="vanilla sample-bank vehicle whose bank is the template")
    c.add_argument(
        "--spool",
        type=int,
        default=None,
        help="explicit Wwise ID namespace (default: derived from --game and --car)",
    )
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--dsf", type=Path, default=DEFAULT_DSF)
    c.add_argument(
        "--iso", type=Path, action="append", help="Forza disc images, any file names (default: assets/*.iso)"
    )
    c.add_argument("--package", type=Path, help="a DLC car's own pack file (FM4 DLC), read between discs 1 and 2")
    c.add_argument("--cache", type=Path, default=CACHE)
    c.add_argument(
        "--set-a",
        choices=sorted(EMISSION_GROUP),
        help="emission for set A (VSVH+04, emitter A at the engine marker; default EngineAmbient)",
    )
    c.add_argument(
        "--set-b",
        choices=sorted(EMISSION_GROUP),
        help="emission for set B (VSVH+0C, emitter B at the exhaust marker; default Exhaust)",
    )
    c.add_argument("--max-seconds", type=float, default=MAX_SECONDS[0], help="longest loop kept (NONR budget)")
    c.add_argument("--engine-type", type=int, help="VSVH+4C value (default: the template's)")
    a = sub.add_parser("apply")
    a.add_argument("archive", type=Path)
    a.add_argument("target", type=Path)
    a.add_argument("--spool", type=int, required=True, help="base spool ID of the ported car")
    a.add_argument("--sound", type=Path, required=True, help="a convert --out folder")
    s = sub.add_parser("sets")
    s.add_argument("host", type=int)
    s.add_argument("--dsf", type=Path, default=DEFAULT_DSF)
    t = sub.add_parser("templates")
    t.add_argument("--dsf", type=Path, default=DEFAULT_DSF)
    li = sub.add_parser("lint")
    li.add_argument("archive", type=Path)
    li.add_argument("--id", type=int, required=True, action="append")
    li.add_argument("--vanilla", type=Path, help="vanilla archive: also check Forza IDs against the reserved ones")
    args = ap.parse_args(argv)

    if args.cmd == "cache-tuning":
        _cache_tuning(args)
    elif args.cmd == "convert":
        from dsfforza.build.forza_roster import default_images

        sbak, vsvh = vanilla_sound(args.dsf, args.host)
        isos = args.iso or default_images()
        forza = forza_engine(args.car, args.game, isos, args.cache, package=args.package)
        reserved = vanilla_index(args.dsf)["reserved"]
        sound = build_sound(
            sbak,
            vsvh,
            forza,
            namespace=car_namespace(args.game, args.car) if args.spool is None else args.spool,
            reserved=reserved,
            tag=f"dsfforza:{args.host}",
            emissions={"A": args.set_a, "B": args.set_b},
            max_seconds=args.max_seconds,
            engine=args.engine_type,
            bank_name=f"dsfforza_{args.game}_{args.car}",
        )
        sound.report.update(car=args.car, game=args.game, template=args.host)
        sound.write(args.out)
        r = sound.report
        for name, st in r["sets"].items():
            print(
                f"set {name}: {st['emission']} from {st['bank']} (gain {st['gain']}, pitch {r['pitch'][name]['pitch']})"
            )
            for row in st["loops"]:
                print(
                    f"  slot {row['slot']} template {row['template_rpm'] or '-':>5} rpm -> {row['forza']:>12} "
                    f"{row['rpm']:>5} rpm {row['seconds']:.2f}s {row['bytes']:#x} B"
                )
        print(
            f"SBAK {r['sbak_bytes']:#x} (template {r['template_sbak_bytes']:#x}), bank {r['bank_id']}, "
            f"VSVH rpm {r['vsvh_rpm_range']}, curves {r['curves']}, ids {r['ids_remapped']} -> {args.out}"
        )
    elif args.cmd == "apply":
        print(json.dumps(apply(args.archive, args.target, args.spool, args.sound), indent=1))
    elif args.cmd == "templates":
        index = vanilla_index(args.dsf)
        print(f"{len(index['reserved'])} reserved IDs (pck: {index['pck']})")
        for sid, row in sorted(index["banks"].items()):
            sets = "+".join(str(len(row["sets"].get(k, []))) for k in "AB")
            print(
                f"{sid:4} {row['name'][:24]:24} {sets:6} SBAK {row['sbak']:#8x} rpm {row['rpm']} "
                f"type {ENGINE_TYPES.get(row['engine_type'], row['engine_type'])}  {row['why'] or 'template'}"
            )
    elif args.cmd == "lint":
        reserved = vanilla_index(args.vanilla)["reserved"] if args.vanilla else None
        bad = 0
        with args.archive.open("rb") as stream:
            entries = read_chunk(stream, 0).entries
            for sid in args.id:
                for ok, message in lint(stream, entries, sid, reserved):
                    bad += not ok
                    print(f"{sid} " + ("ok    " if ok else "FAIL  ") + message)
        sys.exit(1 if bad else 0)
    else:
        sbak, vsvh = vanilla_sound(args.dsf, args.host)
        bank = wb.Bank.parse(sbak)
        lo, hi = struct.unpack_from("<II", vsvh, 0x94)
        print(f"bank {bank.bank_id:08x} VSVH rpm range {lo}..{hi}")
        for name, slots in loop_sets(bank, vsvh).items():
            print(f"set {name}: " + ", ".join(f"{s.rpm:.0f} ({s.media:08x}, {len(s.sounds)} sounds)" for s in slots))


if __name__ == "__main__":
    main()
