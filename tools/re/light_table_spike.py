"""Build paired experimental archives with port_batch, without changing production defaults.

uv run python tools/re/light_table_spike.py build --out out/after --car MAZ_Miata_94 --jobs 2
uv run python tools/re/light_table_spike.py check out/after/dngvehicles.sp --id 1

Add --normal for the same batch with donor tables. Both runs bypass the car store.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import math
import struct
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from dsfforza import REPO
from dsfforza.convert import damage, forza2dsf, generated_lights, lights
from dsfforza.formats import upvh as U
from dsfforza.formats.vehicle_mesh import child, payload


class SpikePlan(lights.LampPlan):
    entries: list | None = None
    reason: str | None = None

    def assign(self, upvh: bytes):
        if self.entries is None:
            return super().assign(upvh)
        return self


ORIGINAL_CONVERT = forza2dsf.convert


def convert_then_rebuild(stream, full, exterior, car, dims, opts, log=print, interior=None):
    """Temporary adapter. Resolve damage on the post-plate, post-split body before
    optics installation. Delay leaf edits until after mirror/gauge/exhaust edits.
    Capture the plan at patch time so a LOD retry reusing native materials also
    reuses exactly the IDs those materials were built with.
    """
    if not opts.damage or opts.skip_full or not opts.lights:
        raise ValueError("the light spike requires damage, lights and a full entry")
    active = None
    original_build = SpikePlan.build
    original_geometry = damage.DamagePlan._geometry

    def geometry(dmg, builder, sections, lod, *args, **kwargs):
        plan = kwargs.get("lamps")
        if plan and plan.entries is not None:
            # Check the actual full/exterior assignment too. The chase cabin
            # can replace sections and compute a separate assignment.
            assignment = dmg.assignment(sections, lod)
            subs = {id(sub) for s in sections for sub in s.subsections if sub.lod == lod}
            for tri, key in plan.tri_lamp.items():
                lid = plan.lamps[key].light_id
                if lid is None or tri[0] not in subs:
                    continue
                panel = dmg.panels[assignment[tri]]
                if len(panel.records) != 1 or generated_lights.identity(panel.record) != plan.entries[lid].parent:
                    raise ValueError(f"damage assignment changed for {key} on LOD {lod}")
        return original_geometry(dmg, builder, sections, lod, *args, **kwargs)

    def build(sections, place, *args, **kwargs):
        plan = original_build(sections, place, *args, **kwargs)
        dmg = damage.DamagePlan(
            stream,
            full,
            exterior,
            dataclasses.replace(car, body=sections),
            place,
            opts.damage_opts,
            log=log,
            interior=interior,
            engine=damage.engine_placement(car.name, opts.gamedbs, car.folder),
        )
        try:
            if not U.parse(dmg.upvh).counts["lights"]:
                raise generated_lights.UnsupportedError("no donor light record template")
            plan.entries = generated_lights.allocate(plan, generated_lights.parents(plan, dmg))
        except generated_lights.UnsupportedError as error:
            plan.reason = str(error)
        return plan

    def capture(plan, data):
        nonlocal active
        active = plan
        return data if plan.entries is not None else super(SpikePlan, plan).patch_upvh(data)

    with (
        patch.object(damage.DamagePlan, "_geometry", geometry),
        patch.object(lights, "LampPlan", SpikePlan),
        patch.object(SpikePlan, "build", staticmethod(build)),
        patch.object(SpikePlan, "patch_upvh", capture),
    ):
        report = ORIGINAL_CONVERT(stream, full, exterior, car, dims, opts, log=log, interior=interior)
    if active is None:
        raise ValueError("missing light plan")
    if active.entries is None:
        log(f"spike: kept donor lights: {active.reason}")
        report["spike_lights"] = {"donor": active.reason}
        return report
    upvh = child(child(full, "NONR"), "UPVH")
    upvh.payload = generated_lights.rebuild(payload(stream, upvh), active.entries)
    log(f"spike: {len(active.entries)} generated lights, {len(active.optics_tri_lamp)} shatter bindings")
    report["spike_lights"] = {
        "parent_by_id": [e.parent[1:] for e in active.entries],
        "shatter_triangles": len(active.optics_tri_lamp),
    }
    return report


def cmd_build(args) -> None:
    """Send only port_batch's two conversion worker commands through this script."""
    from dsfforza.build import port_batch

    if not args.normal and importlib.util.find_spec("dsfforza.formats.upvh_writer") is None:
        raise SystemExit("The experiment requires the separate UPVH hierarchy writer (research/lights.md).")
    popen = subprocess.Popen

    def launch(cmd, *pos, **kw):
        if (
            not args.normal
            and len(cmd) >= 4
            and cmd[1:3] == ["-m", "dsfforza.build.port_batch"]
            and cmd[3] in ("_worker", "_worker_loop")
        ):
            cmd = [cmd[0], str(Path(__file__).resolve()), *cmd[3:]]
        return popen(cmd, *pos, **kw)

    argv = ["build", "--dsf", str(args.dsf), "--out", str(args.out), "--jobs", str(args.jobs), "--no-store"]
    for car in args.car:
        argv += ["--car", car]
    with patch.object(subprocess, "Popen", launch):
        port_batch.main(argv)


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


def _replay_parents(plan, dmg, finished):
    """The old port renewed UIDs and inserted hubs. Match the same MODL
    part and role before resolving its final identity, never its old slot."""
    by_key = generated_lights.parents(plan, dmg)
    source = {generated_lights.identity(p.record): p for p in dmg.panels.values()}
    result = {}
    for key, parent in by_key.items():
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


def _survey_car(batch, c, stream, root):
    from dsfforza.convert import forza_materials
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
    try:
        parents = _replay_parents(plan, dmg, finished)
        entries = generated_lights.allocate(plan, parents)
    except generated_lights.UnsupportedError as error:
        return {**result, "donor": str(error)}
    rewritten = generated_lights.rebuild(data, entries)
    return {
        **result,
        "after": {**_counts(plan.report()), "light_bits": _light_bits(rewritten)},
        "animated": bool(U.parse(data).counts["anim"]),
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
    b = sub.add_parser("build")
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--car", action="append", required=True)
    b.add_argument("--dsf", type=Path, default=REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp")
    b.add_argument("--jobs", type=int, default=2)
    b.add_argument("--normal", action="store_true", help="the converter as it is (the before build)")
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
    if args.cmd == "build":
        cmd_build(args)
        return
    from dsfforza.build import gentle, jobpool

    gentle.set_idle()
    with jobpool.acquire("light table " + args.cmd):
        {"show": cmd_show, "check": cmd_check, "survey": cmd_survey}[args.cmd](args)


if __name__ == "__main__":
    if sys.argv[1:2] in (["_worker"], ["_worker_loop"]):
        from dsfforza.build import port_batch

        forza2dsf.convert = convert_then_rebuild
        port_batch.main()
    else:
        main(sys.argv[1:])
