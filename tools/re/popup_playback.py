"""Write the disposable Headlights probe archive. See research/pop-up-headlamps.md."""

import argparse
import json
import math
import struct
from pathlib import Path

import numpy as np
from tools.re import forza_animation as survey

from dsfforza import REPO
from dsfforza.build import gentle, jobpool, port_car
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import chnk, forza_animation, panel_animation, upvh
from dsfforza.formats.upvh_writer import Tree


def owners(sections, names):
    """One private, stable panel per named mesh across all reported LODs."""
    if len(set(names)) != 2 or len(names) != 2:
        return {}
    result = {}
    for name in names:
        keys = {k for lod in sections.values() for k in lod.get(name, {})}
        if len(keys) != 1:
            return {}
        (key,) = keys
        slot, model = map(int, key.split()[0].split(","))
        if slot <= 0 or any(
            k.startswith(f"{slot},")
            for lod in sections.values()
            for other, panels in lod.items()
            if other != name
            for k in panels
        ):
            return {}
        result[name] = (slot, model)
    return result


def source(row):
    handle, archive, prefix = port_car.open_car_zip(survey.source_for(row, REPO / "assets"))
    try:
        files = {i.filename.replace("\\", "/").lower(): i for i in archive.entries()}
        members = (survey.ATTRIBS, survey.EVENTS, survey.SKELETON, survey.ANIMATION)
        return forza_animation.read(*(archive.read(files[prefix + name]) for name in members))
    finally:
        handle.close()


def opening(src):
    """Identify the stock headlight pair by event, clip and root together."""
    (part,) = src.events
    (clip,) = [c for c in src.clips if c.root == "headlight" and c.name == "lightsdown_to_lightsup"]
    (closed,) = [s for s in part.children if s.attributes["name"] == part.attributes["defaultstate"]]
    (trigger,) = closed.children
    (condition,) = trigger.children
    if (
        trigger.attributes.get("animationname") != clip.name
        or condition.attributes.get("inputtype") != "Headlight"
        or clip.end > src.animation.duration
    ):
        raise ValueError("expected in-race Headlight opening")
    return clip


def rotation_vector(matrix):
    """Principal log for the probe's rigid motions below a half turn."""
    # DSF coordinates flip X and Z, a proper rotation. The axial vector
    # transforms the same way as an ordinary vector.
    axis = np.array([matrix[1, 2] - matrix[2, 1], matrix[0, 2] - matrix[2, 0], matrix[0, 1] - matrix[1, 0]])
    length = np.linalg.norm(axis)
    angle = math.atan2(length, np.trace(matrix) - 1)
    if angle == math.pi:
        raise ValueError("ambiguous half turn")
    return axis * (angle / length) if length else axis


def motion(open_pose, pivot, template):
    translation, rotation = [], []
    # The stock carbin is already the parked pose. The first GR2 sample
    # can be offset from it. Return to identity to restore DSF's rest state.
    for i, matrix in enumerate((np.eye(4), open_pose)):
        r = matrix[:3, :3]
        dx, dy, dz = r @ pivot + matrix[:3, 3] - pivot
        time = i / 120  # 00899E50, one evaluation step
        translation.append(panel_animation.Key(-dx, dy, -dz, time))
        rotation.append(panel_animation.Key(*rotation_vector(r), time))
    return panel_animation.Track(template.kind, tuple(translation), tuple(rotation), template.tail)


def bind(data, row, panels, template):
    tree = Tree.decode(data)
    h = upvh.parse(data)
    if h.counts["anim_descriptors"] or h.counts["hinges"] + 2 > 32:
        raise ValueError("expected two free hinge states and no existing tracks")
    src = source(row)
    clip = opening(src)
    model = src.models[clip.root]
    world = model.world()
    place = Placement(row["placement"]["dy"], row["placement"]["dz"])
    opened = src.sample(clip, 1)
    tracks, bindings = [], {}
    for mesh, path in model.meshes.items():
        if mesh.casefold().startswith("damage_"):
            continue
        name = mesh.removesuffix("_LOD0")
        if name not in panels:
            raise ValueError(f"unassigned mesh {name}")
        pair = panels[name]
        (node,) = [n for n in tree.root.walk() if n.record.type == 1 and (n.record.slot, n.record.model) == pair]
        if node.record.role not in (50, 51) or node.record.hinge >= 0 or any(n.record.type == 1 for n in node.children):
            raise ValueError(f"non-independent headlight {pair}")
        pivot = (model.basis @ world[path.split("|")[-2]])[:3, 3]
        # Same unconstrained X hinge as damage.independent._hinge, 240/242.
        node.entries["hinges"] = struct.pack("<12f", *place.point(pivot), 1, 1, 0, 0, 0, 0, 0, 0, 0)
        bindings[node.record.index] = range(len(tracks), len(tracks) + 1)
        tracks.append(motion(opened[mesh], pivot, template))
    if len(bindings) != 2 or len(tracks) != 2:
        raise ValueError("expected exactly two lamp hinges")
    raw = tree.encode(reindex={"hinges"})
    raw = panel_animation.write(raw, panel_animation.Animation(tuple(tracks), bindings))
    Tree.decode(raw)
    # The stock codec deliberately only accepts kinds 0..4. Replace the
    # fixture kind last so a release build can never run this as speed.
    out = bytearray(raw)
    start = upvh.parse(raw).offsets["anim_descriptors"]
    for i in range(2):
        out[start + i * 16 : start + i * 16 + 2] = b"HL"
    return bytes(out)


def experiment(archive, rows, inventory, output):
    with archive.open("rb") as stream:
        root = chnk.read_chunk(stream, 0)

        def hierarchy(sid):
            full = upvh.entries_for(stream, root.entries, sid, None)[0]
            return chnk.child(chnk.child(full, "NONR"), "UPVH")

        # Fixture only. Keep 240's opaque tail to isolate the dispatcher.
        # No travel time borrowed from a wing or from the Forza state graph.
        (template,) = panel_animation.read(chnk.leaf_bytes(stream, hierarchy(240))).tracks
        for row in rows:
            name = row["media"]
            names = inventory.get((row["game"], name))
            if not names:
                continue
            panels = owners(row["damage"]["sections"], names)
            if not panels:
                print(name, "no exclusive pair")
                continue
            leaf = hierarchy(row["spool_id"])
            data = chnk.leaf_bytes(stream, leaf)
            try:
                leaf.payload = bind(data, row, panels, template)
            except ValueError as exc:
                print(name, exc)
                continue
            print(row["spool_id"], name, panels, len(leaf.payload) - len(data))
        with output.open("wb") as out:
            chnk.write_chunk(out, stream, root.entries, root.version)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--survey", type=Path, required=True)
    args = parser.parse_args()
    gentle.set_idle()
    with jobpool.acquire("lamp playback fixture"):
        rows = json.loads((args.build / "dngvehicles.json").read_bytes())["cars"]
        inventory = {(r["game"], r["media"]): r["tracks"] for r in json.loads(args.survey.read_bytes())}
        destination = REPO / "out/popup/playback.sp"
        destination.parent.mkdir(exist_ok=True, parents=True)
        experiment(args.build / "dngvehicles.sp", rows, inventory, destination)


if __name__ == "__main__":
    main()
