"""Generate DSF entries for emitters with proven damage parents.

The unit of allocation is a drawn LampPlan group, including all its LODs.
Only the actual DamagePlan can name a new parent. See research/mixed-lights.md.
"""

from __future__ import annotations

import math
import struct
from collections import defaultdict
from dataclasses import dataclass, replace

from dsfforza.convert import lights
from dsfforza.formats import upvh

# Driver 1.04 0x8E82B0 has 32 objects, GPCH 130 has 32 colours including
# the no-light colour. s9 byte 2 = id + 1 (research/lights-re.md).
MAX_LIGHTS = 31
LIGHT = 17  # UPVH record type, research/upvh.md
LIGHT_BELOW = 0x0E  # bit 0 on all and only ancestors of type 17, research/lights.md
# UPVH physical roles in damage/core.py. Every vanilla light directly on
# these parts agrees with the indicated end (research/mixed-lights.md).
FRONT_PARTS = {4, 33, 34, 35, 37, 50, 51}  # bonnet, wings, bumper, structure, headlights
REAR_PARTS = {5, 36, 124}  # boot, bumper, hatch
CHASSIS = 38  # Direct parent of 802 rear lamps and four special front lamps in vanilla.
# Driver 1.04 0x8E65D0 sets the normal and emergency flare bits from these
# masks indexed by type - 1 (research/draw-distance.md, "Which lamps flare").
FLARES = 0x139C047C | 0x45500


class UnsupportedError(ValueError):
    """No proven assignment. Keep the entire host plan, including its geometry IDs."""


def identity(record: upvh.Record) -> tuple:
    """Record numbers change during mirror, gauge and exhaust edits."""
    return record.uid, record.role, record.slot, record.model


def parents(plan: lights.LampPlan, damage, chase=None) -> dict:
    """Resolve every emitting triangle through the same assignment as full_lod/exterior.

    Do this before native optics. Shatter-only surfaces follow their backing
    lamp and never vote for an emitter's parent. None marks a conflict
    requiring the old switch, flare and damage owner as a unit.
    """
    sections = damage.car.body
    lods = {id(sub): sub.lod for section in sections for sub in section.subsections}
    assignments = {lod: damage.assignment(sections, lod) for lod in sorted({lods[sid] for sid, _ in plan.tri_lamp})}
    pairs = defaultdict(set)
    for tri, key in plan.tri_lamp.items():
        pairs[key].add(assignments[lods[tri[0]]].get(tri))
    if chase is not None:
        # A chase cabin can retain just the lamp subsections of a body section.
        # Check its actual assignment too, even during a full-only size probe.
        filtered, lod = chase
        subs = {id(sub) for s in filtered for sub in s.subsections if sub.lod == lod}
        assign = damage.assignment(filtered, lod)
        for tri, key in plan.tri_lamp.items():
            if tri[0] in subs:
                pairs[key].add(assign.get(tri))
    result = {}
    for lamp in plan.drawn_lamps():
        choices = pairs[lamp.key]
        if None in choices or not choices:
            raise UnsupportedError(f"{lamp.key} missing damage assignment")
        if len(choices) > 1:
            result[lamp.key] = None
            continue
        panel = damage.panels.get(next(iter(choices)))
        if panel is None or len(panel.records) != 1 or panel.record.uid is None or panel.part is None:
            raise UnsupportedError(f"{lamp.key} has no unique MODL parent")
        # A section can contain geometry at both ends, e.g. glassLHL
        # on the Express. Don't put its tail lamps on the headlights.
        opposite = REAR_PARTS if lamp.front else FRONT_PARTS
        result[lamp.key] = None if panel.record.role in opposite else identity(panel.record)
    return result


@dataclass(frozen=True)
class Entry:
    parent: tuple
    lamp: lights.Lamp
    donor_id: int | None = None


def allocate(plan: lights.LampPlan, by_key: dict) -> list[Entry]:
    """Reject the entire plan before changing any IDs if even one group cannot fit."""
    order = plan.drawn_lamps()
    if not order:
        raise UnsupportedError("no emitting groups")
    if len(order) > MAX_LIGHTS:
        raise UnsupportedError(f"{len(order)} emitting groups exceed {MAX_LIGHTS}")
    if plan.slots or plan.optics_tri_lamp or any(l.light_id is not None for l in plan.lamps.values()):
        raise ValueError("expected a fresh LampPlan")
    if any(by_key.get(l.key) is None for l in order):
        raise UnsupportedError("missing damage parent")
    entries = [Entry(by_key[l.key], l) for l in order]
    plan.set_daytime(order, order)
    return _install(plan, entries, {})


def _install(plan: lights.LampPlan, entries: list[Entry], borrowed: dict) -> list[Entry]:
    for i, entry in enumerate(entries):
        entry.lamp.light_id = i
    for key, owner in borrowed.items():
        plan.lamps[key].light_id = owner.light_id
    plan.slots = [(None, i, entry.lamp) for i, entry in enumerate(entries)]
    plan.__dict__.pop("_by_sub_light", None)
    plan.__dict__.pop("_by_sub_emit_light", None)
    return entries


def _donor_parents(h: upvh.Hierarchy) -> dict[int, tuple]:
    """Index the actual type-17 parents by light ID, independent of table order."""
    par = upvh.parents(h)
    rows = h.table("lights")
    result = {}
    for leaf in h.records:
        if leaf.type != LIGHT:
            continue
        parent = h.records[par[leaf.index]]
        lid = struct.unpack_from("<I", rows[leaf.light], 0x28)[0]
        if parent.type != 1 or lid in result:
            raise UnsupportedError("no unique donor light parent")
        result[lid] = identity(parent)
    if result.keys() != set(range(len(rows))):
        raise UnsupportedError("invalid donor light IDs")
    return result


def _front_path(h: upvh.Hierarchy) -> set[tuple]:
    """Include unlabelled children of front parts, e.g. the Explorer's indicators."""
    par = upvh.parents(h)
    front = set()
    for r in h.records:
        if r.type == 1 and (r.role in FRONT_PARTS or (r.role == 0 and par[r.index] in front)):
            front.add(r.index)
    return {identity(h.records[i]) for i in front}


def guard_front(plan: lights.LampPlan, by_key: dict, data: bytes) -> dict:
    """Override only damage parents. An independent borrower keeps its own switch.

    The chassis damage state can break front lights in a rear hit (Express,
    Kenworth). A front lamp needs its donor's actual front path in this
    case. Do not import a mirror assignment into a complete generated car.
    See research/mixed-lights.md, "Front lamps on the chassis".
    """
    candidates = [l for l in plan.drawn_lamps() if l.front and (p := by_key[l.key]) and p[1] == CHASSIS]
    if not candidates:
        return {}
    if not plan.slots:
        # Probe the donor without touching a complete generated plan's IDs,
        # daytime decision, cache or unassigned list.
        plan = lights.LampPlan(lamps={k: replace(l) for k, l in plan.lamps.items()}, tri_lamp=plan.tri_lamp)
        plan.assign(data)
        candidates = [plan.lamps[l.key] for l in candidates]
    h = upvh.parse(data)
    donor = _donor_parents(h)
    front = _front_path(h)
    partial = None in by_key.values() or len(by_key) > MAX_LIGHTS
    result = {}
    for lamp in candidates:
        parent = donor.get(lamp.light_id)
        if parent in front:
            result[lamp.key] = parent
        elif partial:
            # No proven front path. Keep the existing donor allocation
            # on a fallback car, including any original wrong-end rows.
            result[lamp.key] = None
    return result


def _mixed(plan, order, by_key, donor):
    # Run the original allocation on the *whole* car first. A mixed
    # borrower needs the actual owner's switch, flare and break state.
    # Retain that owner once even if it has a proven panel of its own.
    owners = {lid: lamp for _, lid, lamp in plan.slots}
    mixed = [l for l in order if by_key[l.key] is None]
    keep = {l.light_id for l in mixed if l.light_id is not None}
    borrowed = {l.key: owners[l.light_id] for l in mixed if l.light_id is not None and owners[l.light_id] is not l}
    entries = []
    for lamp in order:
        lid = lamp.light_id
        if lid in keep and owners[lid] is lamp:
            entries.append(Entry(donor[lid], lamp, lid))
        elif by_key[lamp.key] is not None:
            entries.append(Entry(by_key[lamp.key], lamp))
    if len(entries) == len(keep):
        raise UnsupportedError("no independent groups")
    return entries, borrowed, [l.key for l in mixed if l.light_id is None]


def _keep_partition(plan, order, by_key, donor, reason) -> list[Entry]:
    """Keep the donor partition, including IDs and flare positions. Only move whole leaves."""
    if len(donor) > MAX_LIGHTS or any(l is None for _, _, l in plan.slots) or plan.unlit:
        raise UnsupportedError(reason)
    groups = defaultdict(set)
    for lamp in order:
        groups[lamp.light_id].add((by_key[lamp.key], lamp.flags, lamp.front, lamp.side))
    entries = []
    for _, lid, owner in sorted(plan.slots, key=lambda slot: slot[1]):
        parent = by_key[owner.key]
        if parent is None or len(groups[lid]) != 1 or parent == donor[lid]:
            entries.append(Entry(donor[lid], owner, lid))
        else:
            entries.append(Entry(parent, owner))
    if all(e.donor_id is not None for e in entries):
        raise UnsupportedError(reason)
    return entries


def _coincident_flares(entries: list[Entry]) -> bool:
    """Only owners have a sprite. Ignore borrowers and non-flaring switches."""
    points = set()
    for entry in entries:
        lamp = entry.lamp
        if FLARES & (1 << (lamp.type - 1)):
            # Compare exactly as read from the float32 table, including +/- zero.
            point = struct.unpack("<3f", struct.pack("<3f", *lamp.table_position))
            if point in points:
                return True
            points.add(point)
    return False


def allocate_with_donor(plan: lights.LampPlan, by_key: dict, data: bytes) -> tuple[list[Entry], str | None]:
    """Use an already assigned plan. On failure leave that allocation intact."""
    order = plan.drawn_lamps()
    donor = _donor_parents(upvh.parse(data))
    if len(order) > MAX_LIGHTS:
        reason = f"{len(order)} emitting groups exceed {MAX_LIGHTS}"
    else:
        entries, borrowed, unlit = _mixed(plan, order, by_key, donor)
        if not _coincident_flares(entries):
            # Keep assign's car-wide daytime switch. Counting newly separate
            # position rows again can turn off existing running headlights.
            plan.unlit = unlit
            return _install(plan, entries, borrowed), None
        reason = "coincident flare positions"
    return _keep_partition(plan, order, by_key, donor, reason), reason


def _entry(lamp: lights.Lamp, tail: bytes) -> bytes:
    # All 2,179 vanilla entries have these w values and angles. The last
    # 16 bytes are constant within each vehicle (research/host-free.md).
    return (
        struct.pack("<10fII", *lamp.table_position, 1, *lamp.direction, 0, math.pi, math.pi, lamp.light_id, lamp.flags)
        + tail
    )


def _first_tail(h: upvh.Hierarchy) -> bytes:
    # Driver 0088EF9E..A4 overwrites +30/+34/+38 from the parent.
    # Reproduce the repeated last mirror or gauge vector on disk
    # (research/lights.md, "First light records").
    rows = h.table("mirrors") or h.table("seats")
    if not rows:
        raise UnsupportedError("no mirror or gauge for light row padding")
    return rows[-1][-16:]


def _first_entries(plan: lights.LampPlan, by_key: dict, h: upvh.Hierarchy) -> tuple[list[Entry] | None, str | None]:
    """Without a donor switch, leave unproven groups unlit. Never borrow a new ID."""
    # Check the original export before conversion can add panel tracks.
    # The last-vector copy holds on all 131 untracked exports with the
    # (1, 4) record trailer and a mirror or gauge, but not other layouts.
    if (
        h.counts["anim_descriptors"]
        or h.counts["anim_keys"]
        or struct.unpack_from("<II", h.records[0].raw, 0x44) != (1, 4)
    ):
        raise UnsupportedError("unknown light row padding layout")
    _first_tail(h)
    order = plan.drawn_lamps()
    if len(order) > MAX_LIGHTS:
        raise UnsupportedError(f"{len(order)} emitting groups exceed {MAX_LIGHTS}")
    front = _front_path(h)
    rear = {identity(r) for r in h.records if r.type == 1 and (r.role in REAR_PARTS or r.role == CHASSIS)}
    entries = []
    unlit = []
    for lamp in order:
        parent = by_key[lamp.key]
        # No existing front switch can rescue a chassis assignment. See
        # research/mixed-lights.md, "Front lamps on the chassis".
        if parent not in (front if lamp.front else rear):
            unlit.append(lamp.key)
        else:
            entries.append(Entry(parent, lamp))
    if not entries:
        raise UnsupportedError("no independent groups")
    # HEAD (0x01) gains a flare when promoted to HEAD_DAYTIME (0x1D).
    plan.set_daytime(order, [e.lamp for e in entries])
    if _coincident_flares(entries):
        # The ordinary donor fallback would promote the heads again with
        # zero owners. Leave every group off and unassigned instead.
        for lamp in order:
            lamp.daytime = False
        plan.unlit = [lamp.key for lamp in order]
        return None, "coincident flare positions"
    plan.unlit = unlit
    return _install(plan, entries, {}), None


def _valid_panel_for_lamp(panel, *, front: bool) -> bool:
    opposite = REAR_PARTS if front else FRONT_PARTS
    return (
        panel is not None
        and len(panel.records) == 1
        and panel.record.uid is not None
        and panel.part is not None
        and panel.record.role not in opposite
    )


def _multi_panel_lamps(plan: lights.LampPlan, damage, chase) -> tuple[dict, dict, dict]:
    sections = damage.car.body
    sub_map = {id(sub): (section, sub) for section in sections for sub in section.subsections}
    lods = {sid: sub.lod for sid, (_, sub) in sub_map.items()}
    assignments = {lod: damage.assignment(sections, lod) for lod in sorted({lods[sid] for sid, _ in plan.tri_lamp})}
    chase_assign = None
    chase_subs: set[int] = set()
    if chase is not None:
        filtered, chase_lod = chase
        chase_subs = {id(sub) for s in filtered for sub in s.subsections if sub.lod == chase_lod}
        chase_assign = damage.assignment(filtered, chase_lod)

    tris_by_key: dict[tuple, list[tuple[int, int, tuple | None]]] = defaultdict(list)
    for (sid, k), key in plan.tri_lamp.items():
        pair = assignments[lods[sid]].get((sid, k))
        if chase_assign is not None and sid in chase_subs and chase_assign.get((sid, k)) != pair:
            pair = None
        tris_by_key[key].append((sid, k, pair))

    to_split: dict[tuple, dict[tuple, list[tuple[int, int]]]] = {}
    for lamp in plan.drawn_lamps():
        by_pair: dict[tuple, list[tuple[int, int]]] = defaultdict(list)
        if any(pair is None for _, _, pair in tris_by_key[lamp.key]):
            continue
        for sid, k, pair in tris_by_key[lamp.key]:
            by_pair[pair].append((sid, k))
        if len(by_pair) > 1 and all(_valid_panel_for_lamp(damage.panels.get(p), front=lamp.front) for p in by_pair):
            to_split[lamp.key] = by_pair
    return to_split, lods, sub_map


def _sub_tri_geom(sid: int, sub_map: dict, place, cache: dict) -> tuple:
    hit = cache.get(sid)
    if hit is not None:
        return hit
    from dsfforza.formats import carbin

    section, sub = sub_map[sid]
    t_arr = carbin.sub_tri_array(sub)
    pos_arr, nrm_arr = carbin.pool_arrays(section.vertices_for(sub))[:2]
    p_fn = getattr(place, "points_array", None)
    if p_fn is not None:
        pts_np = p_fn(pos_arr)[t_arr]
        nrm_np = (nrm_arr * (-1.0, 1.0, -1.0))[t_arr]
    else:
        import numpy as np

        pts_np = np.array([[place.point(p) for p in tri] for tri in pos_arr[t_arr].tolist()], dtype=np.float64)
        nrm_np = np.array([[place.normal(n) for n in tri] for tri in nrm_arr[t_arr].tolist()], dtype=np.float64)
    areas, cents, nrms = lights._tri_geometry_arrays(pts_np, nrm_np)
    hit = (areas.tolist(), cents.tolist(), nrms.tolist())
    cache[sid] = hit
    return hit


def _build_panel_sub_lamps(plan: lights.LampPlan, to_split: dict, damage, lods: dict, sub_map: dict) -> dict:
    used_clusters: dict[tuple, set[int]] = defaultdict(set)
    for k in plan.lamps:
        used_clusters[k[:3]].add(k[3])
    geom_cache: dict[int, tuple] = {}
    replacements: dict[tuple, list[tuple[lights.Lamp, list[tuple[int, int]]]]] = {}
    for key, by_pair in to_split.items():
        orig = plan.lamps[key]
        finest = min(orig.per_lod)
        built: list[tuple[lights.Lamp, list[tuple[int, int]]]] = []
        for members in by_pair.values():
            sub_lamp = lights.Lamp(
                orig.function,
                orig.side,
                orig.front,
                orig.colour,
                cluster=orig.cluster,
                popup=orig.popup,
                popup_position=orig.popup_position,
            )
            for sid, k in members:
                areas, cents, nrms = _sub_tri_geom(sid, sub_map, damage.place, geom_cache)
                sub_lamp.measure(lods[sid], areas[k], cents[k], nrms[k])
            if finest not in sub_lamp.per_lod or sub_lamp.per_lod[finest][0] <= 0.0:
                built = []
                break
            built.append((sub_lamp, members))
        if not built:
            continue
        built.sort(key=lambda item: -item[0].area)
        group_key = key[:3]
        for idx, (sub_lamp, _) in enumerate(built):
            if idx == 0:
                sub_lamp.cluster = orig.cluster
                continue
            nxt = 0
            while nxt in used_clusters[group_key]:
                nxt += 1
            used_clusters[group_key].add(nxt)
            sub_lamp.cluster = nxt
        replacements[key] = built
    return replacements


_REAR_TAIL_FUNCTIONS = frozenset({lights.TAIL, lights.BRAKE})


def _compatible_orphan_lamp(orig: lights.Lamp, cand: lights.Lamp) -> bool:
    if cand.front != orig.front:
        return False
    if cand.function == orig.function:
        return True
    return not orig.front and orig.function in _REAR_TAIL_FUNCTIONS and cand.function in _REAR_TAIL_FUNCTIONS


def _rebind_coarse_panel_orphans(plan: lights.LampPlan, damage, chase) -> None:
    """Rebind coarse-LOD triangles whose panel has no finest-LOD triangles in their cluster.

    At coarse LODs (LOD 3-5), decimation can shift a centre CHMSL triangle slightly off
    x = 0 so LampPlan._cluster attaches it to a side taillight on a different panel.
    Re-attaching such coarse-only panel orphans to the nearest drawn lamp on their own
    damage panel (same end, compatible function) restores the LOD 1 panel ownership.
    """
    sections = damage.car.body
    sub_map = {id(sub): (section, sub) for section in sections for sub in section.subsections}
    lods = {sid: sub.lod for sid, (_, sub) in sub_map.items()}
    assignments = {lod: damage.assignment(sections, lod) for lod in sorted({lods[sid] for sid, _ in plan.tri_lamp})}
    chase_assign = None
    chase_subs: set[int] = set()
    if chase is not None:
        filtered, chase_lod = chase
        chase_subs = {id(sub) for s in filtered for sub in s.subsections if sub.lod == chase_lod}
        chase_assign = damage.assignment(filtered, chase_lod)

    drawn = plan.drawn_lamps()
    finest_pairs: dict[tuple, set[tuple]] = defaultdict(set)
    tris_by_key: dict[tuple, list[tuple[int, int, tuple | None]]] = defaultdict(list)
    for (sid, k), key in plan.tri_lamp.items():
        pair = assignments[lods[sid]].get((sid, k))
        if chase_assign is not None and sid in chase_subs and chase_assign.get((sid, k)) != pair:
            pair = None
        tris_by_key[key].append((sid, k, pair))
        if pair is not None and key in plan.lamps and lods[sid] == min(plan.lamps[key].per_lod):
            finest_pairs[key].add(pair)

    by_panel: dict[tuple, list[lights.Lamp]] = defaultdict(list)
    for lamp in drawn:
        if len(finest_pairs[lamp.key]) == 1:
            by_panel[next(iter(finest_pairs[lamp.key]))].append(lamp)

    geom_cache: dict[int, tuple] = {}
    moved = False
    for lamp in drawn:
        fp = finest_pairs[lamp.key]
        if not fp:
            continue
        for sid, k, pair in tris_by_key[lamp.key]:
            if pair is None or pair in fp or lods[sid] == min(lamp.per_lod):
                continue
            cands = [c for c in by_panel.get(pair, ()) if c is not lamp and _compatible_orphan_lamp(lamp, c)]
            if not cands:
                continue
            _, cents, _ = _sub_tri_geom(sid, sub_map, damage.place, geom_cache)
            target = min(cands, key=lambda c: math.dist(c.position, cents[k]))
            plan.tri_lamp[(sid, k)] = target.key
            moved = True
    if moved:
        plan.__dict__.pop("_by_sub_light", None)
        plan.__dict__.pop("_by_sub_emit_light", None)


def _split_by_damage_panel(plan: lights.LampPlan, damage, chase=None) -> None:
    """Split multi-panel FH4 LampPlan clusters by their exact damage panel owner.

    When FH4's per-panel light routing places adjacent emitters on distinct
    physical panels (e.g. an inner trunk-lid taillight on role 5 next to an
    outer quarter taillight on chassis 38, or a bumper driving light on role 35
    near a headlight on role 50/51), LampPlan._cluster can still merge them
    into one spatial cluster when separated by less than CLUSTER_GAP (0.2 m).
    Split such clusters only when every resulting panel group has positive area
    on the lamp's finest LOD, valid non-opposite-end MODL ownership, fits
    within MAX_LIGHTS, and creates no coincident flare coordinates.
    """
    if getattr(getattr(damage, "car", None), "scene", None) is None or not plan.tri_lamp:
        return
    if plan.slots or plan.optics_tri_lamp or any(l.light_id is not None for l in plan.lamps.values()):
        return
    _rebind_coarse_panel_orphans(plan, damage, chase)
    to_split, lods, sub_map = _multi_panel_lamps(plan, damage, chase)
    if not to_split:
        return
    replacements = _build_panel_sub_lamps(plan, to_split, damage, lods, sub_map)
    if not replacements:
        return
    new_drawn = [l for l in plan.drawn_lamps() if l.key not in replacements]
    for built in replacements.values():
        new_drawn.extend(sub_lamp for sub_lamp, _ in built)
    if len(new_drawn) > MAX_LIGHTS:
        return
    # HEAD (0x01) gains a flare when promoted to HEAD_DAYTIME (0x1D); probe
    # _coincident_flares on copies after provisional set_daytime so two split
    # HEAD lamps with identical float32 coordinates never pass and then collide.
    probe = [replace(l) for l in new_drawn]
    plan.set_daytime(probe, probe)
    if _coincident_flares([Entry((), l) for l in probe]):
        return
    for key, built in replacements.items():
        del plan.lamps[key]
        for sub_lamp, members in built:
            plan.lamps[sub_lamp.key] = sub_lamp
            for tri in members:
                plan.tri_lamp[tri] = sub_lamp.key
    plan.__dict__.pop("_by_sub_light", None)
    plan.__dict__.pop("_by_sub_emit_light", None)


def assign(plan: lights.LampPlan, data: bytes, damage, chase=None) -> tuple[list[Entry] | None, str | None]:
    """Select the complete plan before building s9, backing materials or cover uniforms."""
    if damage is None:
        reason = "no damage plan"
    else:
        try:
            _split_by_damage_panel(plan, damage, chase)
            h = upvh.parse(data)
            by_key = parents(plan, damage, chase)
            if not h.counts["lights"]:
                return _first_entries(plan, by_key, h)
            if len(by_key) <= MAX_LIGHTS and None not in by_key.values():
                guarded = guard_front(plan, by_key, data)
                reason = f"preserved front parents {list(guarded)}" if guarded else None
                return allocate(plan, by_key | guarded), reason
            plan.assign(data)
            guarded = guard_front(plan, by_key, data)
            entries, partition = allocate_with_donor(plan, by_key | guarded, data)
        except UnsupportedError as error:
            reason = str(error)
        else:
            retained = [e.donor_id for e in entries if e.donor_id is not None]
            reason = f"{partition or 'mixed'}: retained donor parents {retained}"
            if guarded:
                reason += f", guarded front groups {list(guarded)}"
            return entries, reason
    if not plan.slots:
        plan.assign(data)
    return None, reason


def refresh_flags(data: bytes) -> bytes:
    """Set +0x0E bit 0 exactly on final light ancestors, also for donor plans."""
    h = upvh.parse(data)
    par = upvh.parents(h)
    marked = set()
    out = bytearray(data)
    for r in reversed(h.records):
        below = r.index in marked
        if below or r.type == LIGHT:
            marked.add(par[r.index])
        if bool(r.raw[LIGHT_BELOW] & 1) == below:
            continue
        # FUN_0088E310 skips the subtree on a zero +0x0C word. Never
        # remove a marker's only traversal bit or fabricate a marker flag.
        if (
            not below
            and int.from_bytes(r.raw[12:16], "little") == 1 << 16
            and any(c.type == 3 for c in h.records[r.index + 1 : r.index + r.subtree])
        ):
            raise ValueError(f"clearing light flag would hide a marker under record {r.index}")
        out[upvh.HEADER_SIZE + r.index * upvh.RECORD_SIZE + LIGHT_BELOW] ^= 1
    return bytes(out)


def _invariants(h: upvh.Hierarchy) -> tuple:
    """All non-light payloads, including PDL, and non-light record bindings.

    Only the light bit, subtree size and hinge pops at +0x14..19 can change
    on the remaining records. +0x28..29 includes the animation range.
    """
    return (
        [
            (r.raw[:LIGHT_BELOW], r.raw[LIGHT_BELOW] & ~1, r.raw[0x0F:0x14], r.raw[0x1A:])
            for r in h.records
            if r.type != LIGHT
        ],
        h.data[h.offsets["hinges"] : h.offsets["lights"]],
        h.data[h.offsets["lod_links"] :],
    )


def _first_record(root: upvh.Record) -> upvh.Record:
    # All 2,179 vanilla type-17 leaves agree here. The writer fills UID,
    # type, role, subtree, pops and table bindings. Keep the vehicle's
    # common record trailer. See research/lights.md, "First light records".
    raw = bytearray(upvh.RECORD_SIZE)
    raw[0x1A:0x44] = b"\xff" * (0x44 - 0x1A)
    raw[0x29] = 0  # No animation descriptors, first index -1.
    struct.pack_into("<H", raw, 0x2C, 3)
    struct.pack_into("<H", raw, 0x3C, 0)
    raw[0x44:] = root.raw[0x44:]
    return upvh.Record(
        index=-1,
        uid=None,
        type=LIGHT,
        role=0,
        subtree=1,
        marker=-1,
        hinge=-1,
        body=-1,
        collision=-1,
        seat=-1,
        mirror=-1,
        model=-1,
        light=-1,
        slot=-1,
        lod_link=-1,
        attachment=-1,
        wheel=-1,
        raw=bytes(raw),
    )


def rebuild(data: bytes, entries: list[Entry]) -> bytes:
    """Replace type-17 leaves and their table after mirror/gauge/exhaust edits."""
    from dsfforza.formats.upvh_writer import Node, Tree

    tree = Tree.decode(data)
    nodes = list(tree.root.walk())
    template = next((n for n in nodes if n.record.type == LIGHT), None)
    if not 0 < len(entries) <= MAX_LIGHTS or any(e.lamp.light_id != i for i, e in enumerate(entries)):
        raise ValueError("invalid generated light IDs")
    original = upvh.parse(data)
    if template is None:
        record = _first_record(tree.root.record)
        tail = _first_tail(original)
    else:
        record = template.record
        tail = template.entries["lights"][0x30:]
    parts = defaultdict(list)
    for node in nodes:
        if node.record.type == 1:
            parts[identity(node.record)].append(node)
        node.children = [c for c in node.children if c.record.type != LIGHT]
    for entry in entries:
        matches = parts[entry.parent]
        if len(matches) != 1:
            raise ValueError(f"generated light parent changed or ambiguous: {entry.parent}")
        # Every vanilla parent lists lights before gauges and other children.
        leaf = Node(record, entries={"lights": _entry(entry.lamp, tail)})
        matches[0].children.insert(0, leaf)
    result = refresh_flags(tree.encode(reindex={"lights"}))
    if _invariants(original) != _invariants(upvh.parse(result)):
        raise ValueError("light edit changed unrelated records or tables")
    verify(result, entries)
    return result


def verify(data: bytes, entries: list[Entry]) -> None:
    """Read back table order, IDs and final parent identities independently."""
    h = upvh.parse(data)
    par = upvh.parents(h)
    leaves = [r for r in h.records if r.type == LIGHT]
    indices = {r.index for r in leaves}
    for r in h.records:
        below = any(i in indices for i in range(r.index + 1, r.index + r.subtree))
        if bool(r.raw[LIGHT_BELOW] & 1) != below:
            raise ValueError(f"wrong light subtree bit on record {r.index}")
    table = h.table("lights")
    if [r.light for r in leaves] != list(range(len(entries))) or len(table) != len(entries):
        raise ValueError("light record/table mismatch")
    ids = [struct.unpack_from("<I", row, 0x28)[0] for row in table]
    if sorted(ids) != list(range(len(entries))):
        raise ValueError("light IDs are not a permutation")
    for leaf, row, lid in zip(leaves, table, ids, strict=True):
        parent = par[leaf.index]
        if parent is None or identity(h.records[parent]) != entries[lid].parent:
            raise ValueError(f"light {lid} on wrong damage parent")
        if row != _entry(entries[lid].lamp, row[0x30:]):
            raise ValueError(f"wrong table entry for light {lid}")
