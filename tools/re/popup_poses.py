"""Render the two endpoint poses of the disposable #122 probe on indexed source sections."""

import argparse
import json
import struct
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from dsfforza import REPO
from dsfforza.build import gentle, jobpool, port_car
from dsfforza.convert.damage.core import load_mesh
from dsfforza.formats import chnk, panel_animation, upvh, vehicle_mesh
from dsfforza.game import car_render as cr
from dsfforza.harness import forza_render as fr
from dsfforza.harness import render_compare as rc


def matrix(vector):
    # Rodrigues' formula for the DSF rotation vector (panel-playback.md).
    angle = np.linalg.norm(vector)
    if angle == 0:
        return np.eye(3)
    x, y, z = vector / angle
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + np.sin(angle) * k + (1 - np.cos(angle)) * (k @ k)


def draw(scene, cam):
    w, h = 460, 175
    frame = cr.rasterize(scene, cr._View(scene, cam, w, h))
    color, alpha = cr.shade(scene, frame, cr.LIGHTINGS["day"], None, shadow=False)
    return Image.fromarray(rc.to_srgb8(color.reshape(h, w, 3), alpha.reshape(h, w)))


def read_fixture(data):
    h = upvh.parse(data)
    if h.counts["anim_descriptors"] != 2:
        return None
    raw = bytearray(data)
    at = h.offsets["anim_descriptors"]
    for _ in range(2):
        if raw[at : at + 2] != b"HL":
            return None
        # Restore the placeholder speed kind for the stock key reader only.
        struct.pack_into("<H", raw, at, 1)
        at += 16
    return h, panel_animation.read(bytes(raw))


def check_slots(mesh, slots):
    """Inspect actual part 0 draws. Check every corner, including repeat passes."""
    counts = Counter()
    light_ids = {slot: set() for slot in slots}
    for lod in mesh.parts[0].lods:
        for index in lod.submodels:
            sub = mesh.submodels[index]
            buffer = mesh.vertex_buffers[sub.vertex_buffer]
            if not (element := buffer.element(9)):
                continue
            corners = vehicle_mesh.element_array(buffer, element)[vehicle_mesh.submodel_tris(mesh, sub)]
            for slot in slots:
                active = corners[:, :, 0] == slot
                moving = active.any(axis=1)
                if not moving.any():
                    continue
                if not active[moving].all():
                    raise ValueError(f"triangle straddles lamp slot {slot}")
                counts[lod.mask, slot] += int(moving.sum())
                light_ids[slot].update(int(i) - 1 for i in np.unique(corners[moving, :, 2]) if i)
    return dict(counts), light_ids


def report_slots(stream, entries, h, tracks, name):
    slots = {h.records[i].slot for i in tracks.bindings}
    drawn = set()
    for kind, entry in entries.items():
        counts, ids = check_slots(load_mesh(stream, entry), slots)
        print(name, kind, counts, ids)
        drawn.update(*ids.values())
    # Shader byte 2 indexes the light by ID. Record +30 instead indexes the table.
    lights = h.table("lights")
    for record, parent in zip(h.records, upvh.parents(h), strict=True):
        if record.type == 17:
            slot = h.records[parent].slot
            light = lights[record.light]
            (light_id,) = struct.unpack_from("<I", light, 0x28)
            if light_id in drawn or slot in slots:
                print(name, "light", light_id, "type", hex(light[0x2F]), "parent slot", slot)


def render_pair(row, fixture, animation):
    h, tracks = fixture
    name = row["media"]
    (clip,) = [c for c in animation["clips"] if c["name"] == "lightsdown_to_lightsup" and c["root"] == "headlight"]
    poses = clip["samples"][-1]["matrices"]
    folder = port_car.car_folder(REPO / "out/cache", row["game"], name)
    fs = fr.body_scene(folder, name, row["placement"], 1, cr.Paint.flat((195, 54, 29)), plan_lamps=False)
    sc = fs.scene
    out = replace(sc, pos=sc.pos.copy(), nrm=sc.nrm.copy())
    pts = []
    for rec, span in tracks.bindings.items():
        r = h.records[rec]
        prefix = f"{r.slot},{r.model} "
        (section,) = [
            s for s, owners in row["damage"]["sections"]["1"].items() if any(k.startswith(prefix) for k in owners)
        ]
        mask = np.isin(sc.tag, [j for j, o in enumerate(fs.origins) if o.section == section])
        pivot = np.array(struct.unpack_from("<3f", h.table("hinges")[r.hinge]))
        track = tracks.tracks[span.start]
        p, v = track.pose(track.translation[-1].time)
        rot = matrix(np.array(v))
        out.pos[mask] = (sc.pos[mask] - pivot) @ rot.T + pivot + p
        out.nrm[mask] = sc.nrm[mask] @ rot.T
        # Independently convert the original GR2 affine transform by P M P^-1.
        m = np.array(poses[section + "_LOD0"])
        t = np.array(fr._placement(row["placement"]).point([0, 0, 0]))
        b = np.diag([-1, 1, -1])
        expected = ((sc.pos[mask] - t) @ b @ m[:3, :3].T + m[:3, 3]) @ b + t
        print(
            name,
            section,
            mask.sum(),
            "triangles, max error (m)",
            np.max(np.linalg.norm(expected - out.pos[mask], axis=-1)),
        )
        pts.append(sc.pos[mask].reshape(-1, 3))
    target = np.concatenate(pts).mean(axis=0)
    cam = cr.Camera(0, 0, 0, target + np.array([0.65, 0.69, 2.45]), (-0.65, -0.69, -2.45), 50)
    plate = Image.new("RGB", (922, 198), "#18202a")
    label = ImageDraw.Draw(plate)
    label.text((8, 3), name + "    /    bind", fill="white")
    label.text((471, 3), "DSF keys    /    open", fill="white")
    plate.paste(draw(sc, cam), (0, 22))
    plate.paste(draw(out, cam), (462, 22))
    return plate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--paths", type=Path, required=True)
    args = parser.parse_args()
    gentle.set_idle()
    folder = REPO / "out/popup"
    with jobpool.acquire("popup renders"), (folder / "playback.sp").open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        rows = json.loads((args.build / "dngvehicles.json").read_bytes())["cars"]
        scenarios = {(c["game"], c["media"]): c for c in json.loads(args.paths.read_bytes())}
        plates = []
        for row in rows:
            entries = upvh.entries_for(stream, root.entries, row["spool_id"], None)
            leaf = chnk.child(chnk.child(entries[0], "NONR"), "UPVH")
            if fixture := read_fixture(chnk.leaf_bytes(stream, leaf)):
                report_slots(stream, entries, *fixture, row["media"])
                plates.append(render_pair(row, fixture, scenarios[row["game"], row["media"]]))
        if not plates:
            parser.error("no lamp probe in playback.sp")
        sheet = Image.new("RGB", (plates[0].width, len(plates) * plates[0].height))
        for i, plate in enumerate(plates):
            sheet.paste(plate, (0, i * plate.height))
        sheet.save(folder / "poses.jpg", quality=90)


if __name__ == "__main__":
    main()
