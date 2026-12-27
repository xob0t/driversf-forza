"""Vanilla Wwise vehicle template bank inspection and loop slot discovery."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from dsfforza.formats import wwise_bank as wb
from dsfforza.formats.chnk import read_root

from .constants import BUS_EXT, PITCH_LIMIT, RPM, VOLUME_MIN_DB, VSVH_EVENTS
from .rtpc import _volume_curve, warp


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
