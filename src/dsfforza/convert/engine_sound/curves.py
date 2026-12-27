"""Shared pitch grid generation, HT handoff crossfades, and bank retuning."""

from __future__ import annotations

import itertools
import math
import struct

import numpy as np

from dsfforza.formats import wwise_bank as wb

from .constants import PITCH_END, PITCH_LIMIT, RPM, VSVH_EVENTS
from .forza import ForzaLoop
from .rtpc import _rpm_volume, cents, curve_at_many, support, warp, warp_map
from .template import Slot, loop_sets, play_target, recording_rpm, set_of_objects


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
