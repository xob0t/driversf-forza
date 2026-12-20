"""Round-trip vanilla UPVHs and port_batch work/*.chnk, then replay source parts in memory.

uv run python tools/re/upvh_survey.py --work out/build/work --source --json out/upvh.json
"""

from __future__ import annotations

import argparse
import json
import math
import struct
from collections import Counter
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import gentle, jobpool
from dsfforza.convert import exhaust, forza2dsf
from dsfforza.convert.forza2dsf import wheels
from dsfforza.formats import chnk, upvh, vehicles
from dsfforza.formats.upvh_writer import Node, Tree
from dsfforza.formats.vo3d import VO3D


def _full(stream, entry):
    nonr = chnk.find(chnk.read_chunk(stream, entry.offset, depth=0).entries, "NONR")
    leaves = chnk.read_chunk(stream, nonr.offset, depth=0).entries
    return tuple(chnk.leaf_bytes(stream, chnk.find(leaves, tag)) for tag in ("UPVH", "MODL", "VO3D"))


def check(data, modl):
    tree = Tree.decode(data)
    if tree.encode(preserve_indices=True) != data:
        raise ValueError("preserving indices changed UPVH")
    h = upvh.parse(data)
    parts = upvh.modl_part_uids(modl)
    if h.model_uid != parts[0] or any(r.uid and r.uid not in parts for r in h.records):
        raise ValueError("unresolved MODL part")
    canonical = tree.encode()
    rebuilt = Tree.decode(canonical)
    if (
        rebuilt.encode() != canonical
        or rebuilt.anim_descriptors != tree.anim_descriptors
        or rebuilt.anim_keys != tree.anim_keys
    ):
        raise ValueError("unstable canonical layout")
    for a, b in zip(tree.root.walk(), rebuilt.root.walk(), strict=True):
        if a.entries != b.entries or a.collision != b.collision or a.record.raw[40:42] != b.record.raw[40:42]:
            raise ValueError(f"reindex changed record {a.record.index} bindings")
    models = [r.model for r in h.records if r.type == 1]
    changed = upvh.parse(canonical)
    attrs = ("marker", "hinge", "body", "seat", "mirror", "light", "lod_link", "attachment", "wheel")
    return {
        "records": len(h.records),
        "canonical": canonical == data,
        "reordered": [
            a
            for a in attrs
            if any(getattr(r, a) != getattr(s, a) for r, s in zip(h.records, changed.records, strict=True))
        ],
        "tracks": h.counts["anim_descriptors"],
        "tail": len(tree.trailing_models),
        "shared_panel": len(set(models)) < len(models),
        "shared_wheel": len({r.uid for r in h.records if r.type == 2}) < h.counts["wheels"],
        "max_slot": max(r.slot for r in h.records),
        "max_model": max(models),
        "exhausts": len(exhaust.host_markers(data)),
        "collisions": sum(r.collision >= 0 for r in h.records),
    }


def _vec3(data):
    return struct.unpack_from("<3f", data)


def _cylinder(template, radius, width):
    # research/wheels.md, "Tyres in the road". Preserve the primitive's
    # orientation, material and unknown words. Reject other collision shapes.
    if (
        template is None
        or len(template) != 112
        or struct.unpack_from("<I", template, 84)[0] != 0x901
        or struct.unpack_from("<f", template, 104)[0] != 0
    ):
        raise ValueError("unsupported wheel model")
    out = bytearray(template)
    struct.pack_into("<f", out, 8, math.sqrt((width / 2) ** 2 + 2 * radius**2))
    struct.pack_into("<2f", out, 96, width / 2, radius)
    return bytes(out)


def _wheel(node, point, size):
    entries = node.entries
    if _vec3(entries["wheels"]) != _vec3(entries["hinges"]):
        raise ValueError("wheel hinge is offset from hub")
    entries["wheels"] = point + entries["wheels"][12:]
    entries["hinges"] = point + entries["hinges"][12:]
    node.collision = _cylinder(node.collision, *size)


def _axles(tree, dims, tyres, params, *, split):
    # The four-wheel branch in conversion.py and settle_wheels. The first
    # hub pass writes floats before VO3D rest compression is applied.
    nodes = [n for n in tree.root.walk() if n.record.type == 2]
    if sorted(n.record.role for n in nodes) != [27, 28, 29, 30]:
        raise ValueError("expected four standard wheel roles")
    old = [_vec3(n.entries["wheels"]) for n in nodes]
    y = sum(p[1] for p in old) / 4
    z = (max(p[2] for p in old) + min(p[2] for p in old)) / 2
    fits = wheels.axle_fits(dims.radius, dims.tyre_width, tyres)
    if not split:
        fits["rear"] = fits["front"]
    sizes = {k: (dims.radius * radial, dims.tyre_width * axial) for k, (axial, radial) in fits.items()}
    radius = sizes["front"][0]
    front = ((dims.track_outer - sizes["front"][1]) / 2, y, z + dims.wheelbase / 2)
    rear = (
        ((dims.rear_track_outer or dims.track_outer) - sizes["rear"][1]) / 2,
        y + sizes["rear"][0] - radius,
        z - dims.wheelbase / 2,
    )
    poses = {"front": _vec3(struct.pack("<3f", *front)), "rear": _vec3(struct.pack("<3f", *rear))}
    up = wheels.rest_offsets(params, poses["front"][2], poses["rear"][2])
    # Same 1 mm skip as settle_wheels (entry.py), for comparison with that build.
    settle = max(map(abs, up.values())) >= 0.001
    for node in nodes:
        role = node.record.role
        axle = "front" if role in (27, 28) else "rear"
        x, height, mid = poses[axle]
        point = struct.pack("<3f", x if role in (27, 29) else -x, height - (up[axle] if settle else 0), mid)
        _wheel(node, point, sizes[axle])
    return forza2dsf.Placement(dy=y - radius + dims.ride_height, dz=z + dims.mid_z)


def _exhausts(tree, tips):
    """One leaf per opening. Only reuse unambiguous parent slots."""
    anchors = [(p, n) for p in tree.root.walk() for n in p.children if (n.record.type, n.record.role) == (3, 77)]
    if not anchors or not tips or len(tips) > exhaust.MAX_MARKERS:
        return "no anchor" if not anchors else "no tip" if not tips else "over capacity"
    if any(n.children or n.entries.keys() != {"markers"} or n.collision for _, n in anchors):
        raise ValueError("exhaust template owns other data")
    if len(anchors) != len(tips):
        if len({p for p, _ in anchors}) != 1:
            return "multiple parents"
        parent, first = anchors[0]
        at = parent.children.index(first)
        if parent.children[at : at + len(anchors)] != [n for _, n in anchors]:
            return "noncontiguous anchors"
        # Blank the old run. The template carries the parent's unknown
        # record words, never the original positions or quaternions.
        parent.children[at : at + len(anchors)] = [first]
        anchors = [(parent, first)] * len(tips)
    ordered = sorted(anchors, key=lambda pair: _vec3(pair[1].entries["markers"])[0])
    for (parent, anchor), (pos, direction) in zip(ordered, exhaust.targets(tips, len(tips)), strict=True):
        entry = struct.pack("<8f", *pos, 1, *exhaust.quaternion(direction))
        parent.children.insert(parent.children.index(anchor), Node(anchor.record, {"markers": entry}))
    for parent, anchor in set(anchors):
        parent.children.remove(anchor)
    return "generated"


def _wheel_data(tree):
    return {
        n.record.role: (n.entries["wheels"], n.entries["hinges"], n.collision)
        for n in tree.root.walk()
        if n.record.type == 2
    }


def _markers(tree):
    return [
        (p.record.type, p.record.role, n.entries["markers"])
        for p in tree.root.walk()
        for n in p.children
        if n.record.type == 3 and n.record.role == 77
    ]


def _prototype(hosts):
    # Require agreement through the last index (+0x42), except leaf pops
    # and marker index. Keep the exporter's opaque tail from one explicit
    # sample, the documented Desanne (upvh.md, "Exhaust markers").
    records = [r for data in hosts.values() for r in upvh.parse(data).records if (r.type, r.role) == (3, 77)]
    if len({r.raw[:0x16] + r.raw[0x1C:0x44] for r in records}) != 1:
        raise ValueError("no common exhaust record template")
    return next(r for r in upvh.parse(hosts[266]).records if (r.type, r.role) == (3, 77))


def _marker(tip):
    return struct.pack("<8f", *tip.centre, 1, *exhaust.quaternion(tip.direction))


def _new_parents(tree, named_tips, tips, sections):
    """Require an exact emitted pose, one s9 pair across LODs and one body owning it."""
    parents = []
    for tip in tips:
        owners = [name for name, found in named_tips for other in found if _marker(tip) == _marker(other)]
        if len(owners) != 1:
            return "no unique section"
        labels = {label for lod in sections.values() for label in lod.get(owners[0], {})}
        if owners[0] not in sections["1"] or len(labels) != 1:
            return "no unique damage pair"
        slot, model = map(int, next(iter(labels)).split()[0].split(","))
        matches = [
            n
            for n in tree.root.walk()
            if n.record.type == 1 and (max(n.record.slot, 0), n.record.model) == (slot, model)
        ]
        if len(matches) != 1 or "bodies" not in matches[0].entries:
            return "no unique body"
        parents.append(matches[0])
    return parents


def _missing(tree, template, body, place, tips, sections):
    """#64: try adding leaves to a port with no role-77 record. Never export it."""
    if not tips or len(tips) > exhaust.MAX_MARKERS:
        return "no tip" if not tips else "over capacity"
    others = exhaust._triangles([s for s in body if not exhaust.SECTION.match(s.name)], place).reshape(-1, 3)
    named = [(s.name, exhaust._tips(exhaust._triangles([s], place), others)) for s in exhaust.exhaust_sections(body)]
    parents = _new_parents(tree, named, tips, sections)
    if isinstance(parents, str):
        return parents
    for parent, tip in zip(parents, tips, strict=True):
        parent.children.append(Node(template, {"markers": _marker(tip)}))
    positions = {n: i for i, n in enumerate(tree.root.walk())}
    expected = [(positions[p], p.record.uid, _marker(t)) for p, t in zip(parents, tips, strict=True)]
    decoded = Tree.decode(tree.encode(reindex={"markers"}))
    actual = [
        (p.record.index, p.record.uid, n.entries["markers"])
        for p in decoded.root.walk()
        for n in p.children
        if (n.record.type, n.record.role) == (3, 77)
    ]
    if Counter(expected) != Counter(actual):
        raise ValueError("generated exhaust bindings changed")
    return [p.record.role for p in parents]


def replay(source, port, params, folder, template, sections):
    car = forza2dsf.load_car(folder, folder.name)
    dims = forza2dsf.car_dims(car)
    tyres = wheels.axle_tyres(car.name, [forza2dsf.cached_gamedb(folder)])
    tree = Tree.decode(source)
    actual = Tree.decode(port)
    # The mesh planner already made this decision. A single shared part
    # draws front-sized tyres on both axles, even with different DB sizes.
    split = len({n.record.uid for n in actual.root.walk() if n.record.type == 2}) > 1
    place = _axles(tree, dims, tyres, params, split=split)
    tips = exhaust.find_tips(car.body, place)
    status = _exhausts(tree, tips)
    generated = Tree.decode(tree.encode())
    output = {"tips": len(tips), "exhaust": status, "split": split}
    predicted, built = _wheel_data(generated), _wheel_data(actual)
    for i, name in enumerate(("wheels", "hinges", "cylinders")):
        output[name] = sum(predicted[r][i] == built[r][i] for r in predicted)
    if status == "generated":
        output["markers_match"] = _markers(generated) == _markers(actual)
        output["same_markers"] = Counter(_markers(generated)) == Counter(_markers(actual))
    elif status == "no anchor":
        output["missing"] = _missing(actual, template, car.body, place, tips, sections)
    return output


def _port(task):
    path, inputs = task
    with path.open("rb") as stream:
        data, modl, vo3d = _full(stream, chnk.read_chunk(stream, 0, depth=0).entries[0])
    row = check(data, modl)
    if inputs is not None:
        source, template, game, sections = inputs
        folder = REPO / "out/cache" / game.lower() / path.stem
        row.update(replay(source, data, VO3D.parse(vo3d).params, folder, template, sections))
    return path.stem, row


def survey(args):
    hosts, vanilla, ports = {}, {}, {}
    tasks = []
    with jobpool.acquire("hierarchy survey"), args.vanilla.open("rb") as stream:
        entries, _, rows = vehicles.open_shallow(stream, ssic_depth=1)
        for sid, index, kind in rows:
            if kind != 0:
                continue
            data, modl, _ = _full(stream, entries[index])
            hosts[sid] = data
            vanilla[sid] = check(data, modl)
        if args.work:
            template = _prototype(hosts) if args.source else None
            for path in sorted(args.work.glob("*.chnk")):
                if args.car and path.stem not in args.car:
                    continue
                inputs = None
                if args.source:
                    report = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
                    sections = report["entry"]["damage"]["sections"]
                    inputs = hosts[report["host"]], template, report["game"], sections
                tasks.append((path, inputs))
            if not tasks or set(args.car or []) - {t[0].stem for t in tasks}:
                raise ValueError("missing car chunks")
    if tasks:
        with jobpool.executor(args.jobs, "hierarchy survey", initializer=gentle.set_idle) as pool:
            for name, row in pool.map(_port, tasks):
                ports[name] = row
                if len(ports) % 50 == 0:
                    print(len(ports), name, flush=True)
    return {"vanilla": vanilla, "ports": ports}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vanilla", type=Path, default=REPO / "out/vanilla/Install/dngvehicles.sp")
    p.add_argument("--work", type=Path)
    p.add_argument("--car", action="append")
    p.add_argument("--source", action="store_true")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--json", type=Path, required=True)
    args = p.parse_args()
    if (args.source or args.car) and not args.work:
        p.error("--source and --car require --work")
    gentle.set_idle()
    results = survey(args)
    args.json.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    for fleet, rows in results.items():
        if rows:
            print(fleet, len(rows), "vehicles", sum(r["records"] for r in rows.values()), "records")
            for key in ("canonical", "tracks", "exhaust", "markers_match", "wheels", "hinges", "cylinders"):
                if counts := Counter(r[key] for r in rows.values() if key in r):
                    print(key, counts)


if __name__ == "__main__":
    main()
