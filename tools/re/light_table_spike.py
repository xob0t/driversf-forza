"""Inspect DSF lamp tables, audit s9 and cover slots, or replay a built roster.

uv run python tools/re/light_table_spike.py survey out/build
uv run python tools/re/light_table_spike.py check out/build/dngvehicles.sp --id 1
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import struct
from pathlib import Path

from dsfforza import REPO
from dsfforza.convert import damage, forza2dsf, generated_lights, lights
from dsfforza.formats import upvh as U
from dsfforza.formats.vehicle_mesh import child, payload


def cmd_show(args) -> None:
    from dsfforza.formats.chnk import read_chunk

    with args.archive.open("rb") as stream:
        root = read_chunk(stream, 0)
        full = U.entries_for(stream, root.entries, args.id, None)[0]
        h = U.parse(payload(stream, child(child(full, "NONR"), "UPVH")))
    par = U.parents(h)
    table = h.table("lights")
    print(f"{len(h.records)} records, {len(table)} lights")
    for r in h.records:
        if r.type == generated_lights.LIGHT:
            e = table[r.light]
            pos = struct.unpack_from("<3f", e)
            lid, flags = struct.unpack_from("<II", e, 0x28)
            p = h.records[par[r.index]]
            print(
                f"  record {r.index:3d} light {r.light:2d} id {lid:2d} flags {flags:#010x} "
                f"under record {p.index} role {p.role}: ({pos[0]:+.2f}, {pos[1]:+.2f}, {pos[2]:+.2f})"
            )


def _cover_slots(stream, vehc):
    """MARP constants select colours independently of passive s9 shatter IDs."""
    slots = set()
    for maco in child(child(vehc, "MDXN"), "DRSP").children:
        if maco.tag != "MACO":
            continue
        for marc in (m for m in maco.children if m.tag == "MARC"):
            for param in (p for p in marc.children if p.tag == "MARP"):
                data = payload(stream, param)
                for offset in range(0, len(data) - 51, 52):
                    name = data[offset : offset + 32].split(b"\0")[0]
                    if name in (b"g_v4CoverSlotL", b"g_v4CoverSlotR"):
                        slots.add((name.decode(), struct.unpack_from("<4f", data, offset + 32)))
    return sorted(slots)


def cmd_check(args) -> None:
    """Every light byte (s9 byte 2) the full and exterior entries' vertices carry against
    the light table: an entry with that id exists, and the vertices' centroid is near it."""
    from dsfforza.formats import vehicle_mesh as vm
    from dsfforza.formats.chnk import read_chunk

    with args.archive.open("rb") as stream:
        root = read_chunk(stream, 0)
        kinds = U.entries_for(stream, root.entries, args.id, None)
        h = U.parse(payload(stream, child(child(kinds[0], "NONR"), "UPVH")))
        covers = {kind: _cover_slots(stream, kinds[kind]) for kind in (0, 2)}
    entries = {struct.unpack_from("<I", e, 0x28)[0]: struct.unpack_from("<3f", e) for e in h.table("lights")}
    if (
        len(entries) != h.counts["lights"]
        or set(entries) != set(range(len(entries)))
        or len(entries) > generated_lights.MAX_LIGHTS
    ):
        raise ValueError("invalid light table IDs")
    for kind in (0, 2):
        for name, slots in covers[kind]:
            if any(lb and lb - 1 not in entries for lb in slots):
                raise ValueError(f"kind {kind}: invalid {name} slots {slots}")
            if any(slots):
                print(f"kind {kind}: {name} {slots}")
        _, mesh = vm.load(args.archive, root.entries.index(kinds[kind]), root.entries)
        sums: dict[int, list] = {}
        for sub in mesh.submodels:
            vb = mesh.vertex_buffers[sub.vertex_buffer]
            s9 = next((e for e in vb.elements if e.semantic == 9), None)
            if s9 is None:
                continue
            for _, tri in vm.triangles(mesh, sub):
                codes = {vb.read(s9, v)[2] for v in tri}
                if len(codes) != 1:
                    raise ValueError(f"kind {kind}: mixed light bytes on a triangle: {codes}")
                b = codes.pop()
                for v in tri:
                    if b:
                        acc = sums.setdefault(b, [0, 0.0, 0.0, 0.0])
                        p = vm.position(vb, v)
                        acc[0] += 1
                        for k in range(3):
                            acc[k + 1] += p[k]
        worst = []
        for b, (n, *s) in sorted(sums.items()):
            c = tuple(x / n for x in s)
            e = entries.get(b - 1)
            worst.append((round(math.dist(c, e), 3) if e else None, b - 1))
        missing = [lid for d, lid in worst if d is None]
        if missing:
            raise ValueError(f"kind {kind}: missing light IDs {missing}")
        far = sorted((d, lid) for d, lid in worst if d is not None)[-3:]
        print(
            f"kind {kind}: {len(sums)} light ids on vertices, {len(entries)} table entries; "
            f"ids without an entry {missing}; farthest centroid-entry distances {far}"
        )


def _counts(report):
    ids = [l["light_id"] for l in report["lamps"] if l["light_id"] is not None]
    return {
        "groups": len(report["lamps"]),
        "used": len(set(ids)),
        "shared": len(ids) != len(set(ids)),
        "entries": len(set(ids)) + report["spare_entries"],
        "unlit": report["unlit"],
    }


def _replay_parents(plan, dmg, finished, chase):
    """The old port renewed UIDs and inserted hubs. Match the same MODL
    part and role before resolving its final identity, never its old slot."""
    by_key = generated_lights.parents(plan, dmg, chase)
    source = {generated_lights.identity(p.record): p for p in dmg.panels.values()}
    result = {}
    for key, parent in by_key.items():
        if parent is None:
            result[key] = None
            continue
        old = source[parent]
        matches = [p for p in finished.values() if p.role == old.role and p.part == old.part]
        if len(matches) != 1 or len(matches[0].records) != 1:
            raise generated_lights.UnsupportedError(f"{key} has no unique final panel")
        result[key] = generated_lights.identity(matches[0].record)
    return result


def _signature(report):
    # Placement in the manifest is rounded. Test grouping and switches
    # independently of sub-millimetre differences in the centres.
    return [(l["function"], l["side"], l["front"], l["triangles"], l["flags"], l["light_id"]) for l in report["lamps"]]


def _light_bits(data):
    """Audit the serialized flag independently by walking up from each light."""
    h = U.parse(data)
    par = U.parents(h)
    expected = set()
    for r in h.records:
        if r.type == generated_lights.LIGHT:
            i = par[r.index]
            while i is not None:
                expected.add(i)
                i = par[i]
    actual = {r.index for r in h.records if r.raw[generated_lights.LIGHT_BELOW] & 1}
    return {"set": len(actual), "missing": len(expected - actual), "stale": len(actual - expected)}


def _reachable_markers(h):
    par = U.parents(h)
    count = 0
    for r in h.records:
        if r.type != 3:
            continue
        i = par[r.index]
        while i is not None:
            if not any(h.records[i].raw[12:16]):
                raise ValueError(f"marker {r.index} blocked by record {i}")
            i = par[i]
        count += 1
    return count


def _rows(data):
    h = U.parse(data)
    par = U.parents(h)
    rows = h.table("lights")
    result = {}
    for leaf in h.records:
        if leaf.type == generated_lights.LIGHT:
            row = rows[leaf.light]
            parent = generated_lights.identity(h.records[par[leaf.index]])
            result[struct.unpack_from("<I", row, 40)[0]] = (parent, row[:40] + row[44:])
    return result


def _audit_front(plan, donor, data, rewritten, complete):
    """Compare against #836, including its generated cars, independently of original row z."""
    old, new = _rows(data), _rows(rewritten)
    chassis, moved = [], []
    for lamp in plan.drawn_lamps():
        if not lamp.front or lamp.light_id is None or new[lamp.light_id][0][1] != generated_lights.CHASSIS:
            continue
        chassis.append(lamp.key)
        lid = donor.lamps[lamp.key].light_id
        before = complete.get(lamp.key) or (old[lid][0] if lid is not None else None)
        if before and before[1] != generated_lights.CHASSIS:
            moved.append((lamp.key, before[1]))
    return {"front_on_chassis": chassis, "front_to_chassis": moved}


def _audit_partial(plan, donor, parents, entries, vanilla, data, rewritten, partition):
    """Compare against the donor's effective rows, including shared switches and flare origins."""
    old = _rows(donor.patch_upvh(data))
    new = _rows(rewritten)
    ends = {i: struct.unpack_from("<f", row, 8)[0] > 0 for i, (_, row) in _rows(vanilla).items()}
    mixed = [k for k, p in parents.items() if p is None]
    result = {
        "mixed": mixed,
        "retained": [],
        "wrong_before": [],
        "wrong_after": [],
        "moved": [],
        "partition": partition,
    }
    owners = {i: lamp for _, i, lamp in donor.slots}
    for i, entry in enumerate(entries):
        if entry.donor_id is None:
            continue
        if old[entry.donor_id] != new[i] or owners[entry.donor_id].key != entry.lamp.key:
            raise ValueError("changed donor owner, flare, switch or damage")
        result["retained"].append(entry.lamp.key)
    for lamp in plan.drawn_lamps():
        key = lamp.key
        a, b = donor.lamps[key].light_id, lamp.light_id
        if a is not None and ends[a] != lamp.front:
            result["wrong_before"].append(key)
        if b is None:
            if a is not None or parents[key] is not None:
                raise ValueError("lost a group")
            continue
        entry = entries[b]
        if entry.donor_id is not None:
            if a != entry.donor_id:
                raise ValueError("new donor sharing")
            if ends[a] != lamp.front:
                result["wrong_after"].append(key)
        elif parents[key] != new[b][0] or parents[key] is None:
            raise ValueError("unproven generated parent")
        if partition:
            if a != b or old[a][1] != new[b][1]:
                raise ValueError("changed preserved switch, ID or flare")
        elif entry.donor_id is None and entry.lamp is not lamp:
            raise ValueError("shared generated entry")
        if a is not None and old[a][0] != new[b][0]:
            result["moved"].append(key)
    if len({e.lamp.key for e in entries}) != len(entries):
        raise ValueError("duplicate flare owner")
    return result


def _survey_car(batch, c, stream, root):
    from dsfforza.convert import forza_materials
    from dsfforza.convert.cockpit.chase import exterior_sections
    from dsfforza.convert.damage.host import host_panels
    from dsfforza.formats.chnk import read_chunk

    name = c["media"]
    folder = REPO / "out" / "cache" / c["game"].lower() / name
    car = forza2dsf.load_car(folder, name)
    host = U.entries_for(stream, root.entries, c["host"], None)
    pl = c["placement"]
    place = forza2dsf.Placement(dy=pl["dy"], dz=pl["dz"])
    texel = lights.texel_sampler(forza_materials.AtlasCache(folder, read_only=True))
    plan = lights.LampPlan.build(car.body, place, pl["host_axle_mid"], texel, fh1=car.game == "FH1")
    dmg = damage.DamagePlan(stream, host[0], host[2], car, place, log=lambda *_: None)
    original = c["lights"]
    before = _counts(original)
    result = {"media": name, "before": before, "after": before}
    # Assign a shallow copy of each lamp so a mismatch cannot silently
    # count as a generated car or pollute the fresh plan.
    donor = lights.LampPlan(lamps={k: dataclasses.replace(l) for k, l in plan.lamps.items()}, tri_lamp=plan.tri_lamp)
    if _signature(donor.assign(dmg.upvh).report()) != _signature(original):
        return {**result, "donor": "source plan differs from batch"}
    with (batch / "work" / f"{name}.chnk").open("rb") as f:
        nonr = child(read_chunk(f, 0).entries[0], "NONR")
        data = payload(f, child(nonr, "UPVH"))
        finished = host_panels(data, payload(f, child(nonr, "MODL")))
    before["light_bits"] = _light_bits(data)
    chase = None
    if c.get("chase_cabin"):
        lod = c["lods"]["exterior"]
        chase = (exterior_sections(car.body, lod), lod)
    complete = {}
    try:
        parents = _replay_parents(plan, dmg, finished, chase)
        partial = None in parents.values() or len(parents) > generated_lights.MAX_LIGHTS
        if not partial:
            complete = parents.copy()
        guarded = generated_lights.guard_front(donor, parents, data)
        if guarded:
            result["guarded"] = [(k, p[1] if p else None) for k, p in guarded.items()]
            parents.update(guarded)
        if partial:
            plan.assign(dmg.upvh)
            entries, partition = generated_lights.allocate_with_donor(plan, parents, data)
        else:
            entries = generated_lights.allocate(plan, parents)
    except generated_lights.UnsupportedError as error:
        result["donor"] = str(error)
        rewritten = generated_lights.refresh_flags(data)
        plan = donor
    else:
        rewritten = generated_lights.rebuild(data, entries)
        result["coincident_flares"] = generated_lights._coincident_flares(entries)
        if partial:
            result["partial"] = _audit_partial(plan, donor, parents, entries, dmg.upvh, data, rewritten, partition)
    result.update(_audit_front(plan, donor, data, rewritten, complete))
    groups = plan.report()
    old_tree, new_tree = U.parse(data), U.parse(rewritten)
    # Shared groups in the manifest report their own desired flags.
    # Compare the effective switches on the actual slot owners instead.
    before_flags = dict(struct.unpack_from("<II", e, 0x28) for e in old_tree.table("lights"))
    after_flags = dict(struct.unpack_from("<II", e, 0x28) for e in new_tree.table("lights"))
    for old, new in zip(original["lamps"], groups["lamps"], strict=True):
        if new["light_id"] is None or old["light_id"] is None:
            continue
        a = before_flags[old["light_id"]]
        b = after_flags[new["light_id"]]
        if a != b:
            result.setdefault("flag_changes", []).append([old["function"], hex(a), hex(b)])
    old_parts = [r for r in old_tree.records if r.type != generated_lights.LIGHT]
    new_parts = [r for r in new_tree.records if r.type != generated_lights.LIGHT]
    for a, b in zip(old_parts, new_parts, strict=True):
        if (a.raw[14] ^ b.raw[14]) & 1:
            key = "set" if b.raw[14] & 1 else "clear"
            result[key] = result.get(key, 0) + 1
    result["markers"] = _reachable_markers(new_tree)
    return {
        **result,
        "after": {**_counts(groups), "light_bits": _light_bits(rewritten)},
        "animated": bool(old_tree.counts["anim_descriptors"]),
        "delta": len(rewritten) - len(data),
    }


def cmd_survey(args):
    """Static replay only. Rebuilds no meshes and writes no game data."""
    from dsfforza.formats.chnk import read_chunk

    cars = json.loads((args.batch / "dngvehicles.json").read_text(encoding="utf8"))["cars"]
    with (REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp").open("rb") as stream:
        root = read_chunk(stream, 0)
        for c in cars:
            if not args.car or c["media"] in args.car:
                print(json.dumps(_survey_car(args.batch, c, stream, root)), flush=True)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("archive", type=Path)
    s.add_argument("--id", type=int, required=True)
    c = sub.add_parser("check")
    c.add_argument("archive", type=Path)
    c.add_argument("--id", type=int, required=True)
    survey = sub.add_parser(
        "survey", help="Read existing batch work/*.chnk and cached Forza cars, emit one JSON row per car"
    )
    survey.add_argument("batch", type=Path)
    survey.add_argument("--car", action="append")
    args = ap.parse_args(argv)
    from dsfforza.build import gentle, jobpool

    gentle.set_idle()
    with jobpool.acquire("light table " + args.cmd):
        {"show": cmd_show, "check": cmd_check, "survey": cmd_survey}[args.cmd](args)


if __name__ == "__main__":
    main()
