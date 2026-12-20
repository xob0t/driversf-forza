"""Read the build roster's original car ZIPs without extracting or changing caches."""

import argparse
import json
import xml.etree.ElementTree as ET
import zlib
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.build import forza_roster, gentle, jobpool, port_car
from dsfforza.formats import carbin, forza_animation

ATTRIBS = "carattribs.xml"
EVENTS = "caranimationevents.xml"
SKELETON = "car_skeleton_lod05.gr2"
ANIMATION = "car_animations_lod05.gr2"


def source_for(row, assets):
    source = row["source"]
    iso = source["iso"]
    package = source["package"]
    if iso:
        iso = str(assets / iso)
    else:
        (match,) = assets.rglob(package)
        package = str(match)
    return forza_roster.Source(row["game"], source["where"], source["path"], 0, 0, "car", iso, package)


def _model(model, tracks):
    world = model.world()
    return {
        "meshes": model.meshes,
        "bones": [
            {
                "name": b.name,
                "parent": b.parent,
                "local": b.local.tolist(),
                "inverse_world": b.inverse_world.tolist(),
                "bind_error": float(np.max(np.abs(world[b.name] @ b.inverse_world - np.eye(4)))),
                "curve_formats": [
                    tracks[b.name].orientation.format,
                    tracks[b.name].position.format,
                    tracks[b.name].scale.format,
                ],
                "opposite_controls": _opposite(tracks[b.name].orientation.controls),
            }
            for b in model.bones
        ],
    }


def _opposite(controls):
    """Indices with negative dot product against the preceding quaternion."""
    return (1 + np.flatnonzero((controls[1:] * controls[:-1]).sum(axis=1) < 0)).tolist()


def _samples(source, clip):
    return [
        {
            "phase": phase,
            "seconds": clip.start + phase * (clip.end - clip.start),
            "matrices": {name: m.tolist() for name, m in source.sample(clip, phase).items()},
        }
        for phase in (0.0, 0.5, 1.0)
    ]


def _draws(source, models, files, clips):
    for filename, blob in files.items():
        parsed = carbin.parse_full(blob)
        if not parsed.complete:
            raise ValueError(f"incomplete {filename}")
        for root in models:
            for draw in forza_animation.draws(source.models[root], parsed.sections):
                section = parsed.sections[draw.section_index]
                pool = section.lod_vertices if draw.lod else section.lod0_vertices
                points = carbin.pool_arrays(pool)[0][draw.vertices]
                center = points.mean(axis=0)
                row = {
                    "file": filename,
                    "section": section.name,
                    "index": draw.section_index,
                    "mesh": draw.mesh,
                    "lod": draw.lod,
                    "vertices": len(points),
                    "triangles": draw.triangles,
                    "center_m": center.tolist(),
                    "clips": [],
                }
                for index, clip in enumerate(clips):
                    if clip["root"] != root:
                        continue
                    samples = []
                    for sample in clip["samples"]:
                        matrix = np.array(sample["matrices"][draw.mesh])
                        delta = points @ (matrix[:3, :3] - np.eye(3)).T + matrix[:3, 3]
                        samples.append(
                            {
                                "mean_delta_m": delta.mean(axis=0).tolist(),
                                "max_distance_m": float(np.linalg.norm(delta, axis=1).max()),
                            }
                        )
                    # Huayra repeats four names with different time ranges.
                    row["clips"].append({"clip_index": index, "samples": samples})
                models[root]["draws"].append(row)


def describe(source, files):
    clips = [{**asdict(c), "samples": _samples(source, c)} for c in source.clips]
    roots = dict.fromkeys(c.root for c in source.clips)
    models = {root: {**_model(source.models[root], source.animation.groups[root]), "draws": []} for root in roots}
    _draws(source, models, files, clips)
    return {
        "events": [asdict(e) for e in source.events],
        "clips": clips,
        "duration": source.animation.duration,
        "step": source.animation.step,
        "basis": source.animation.basis.tolist(),
        "models": models,
        "other_groups": sorted(source.models.keys() - models.keys()),
    }


def inventory(row, assets):
    media = row["media"].lower()
    handle, archive, prefix = port_car.open_car_zip(source_for(row, assets))
    try:
        entries = {}
        for info in archive.entries():
            path = info.filename.replace("\\", "/").lower()
            if path.startswith(prefix):
                entries[path[len(prefix) :]] = info
        cache = port_car.car_folder(REPO / "out/cache", row["game"], row["media"])

        def member(name):
            # Avoid decoding XMem a second time when the build cached this exact member.
            info = entries[name]
            path = cache / name
            if path.is_file():
                data = path.read_bytes()
                if len(data) == info.file_size and zlib.crc32(data) == info.CRC:
                    return data
            return archive.read(info)

        result = {
            "media": row["media"],
            "game": row["game"],
            "files": [f for f in (ATTRIBS, EVENTS, SKELETON, ANIMATION) if f in entries],
        }
        if ATTRIBS not in entries:
            return dict(result, status="missing XML")
        attribs = member(ATTRIBS)
        try:
            clips = forza_animation.read_clips(attribs)
        except ET.ParseError as exc:
            return dict(result, status="invalid XML", error=str(exc))
        if not any(c.in_race for c in clips):
            return dict(result, status="other animations" if clips else "no clips")
        source = forza_animation.read(attribs, *(member(f) for f in (EVENTS, SKELETON, ANIMATION)))
        files = {
            name: member(name)
            for name in (media + ".carbin", media + "_lod0.carbin", media + "_cockpit.carbin")
            if name in entries
        }
        if media + ".carbin" not in files:
            raise ValueError(f"missing {media}.carbin")
        return dict(result, status="in race", **describe(source, files))
    finally:
        handle.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--assets", type=Path, default=REPO / "assets")
    parser.add_argument("--car", action="append")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    gentle.set_idle()
    with jobpool.acquire("survey"):
        rows = json.loads((args.build / "dngvehicles.json").read_bytes())["cars"]
        wanted = {n.casefold() for n in args.car or []}
        missing = wanted - {row["media"].casefold() for row in rows}
        if missing:
            parser.error(f"unknown car(s) {sorted(missing)}")
        cars = []
        for row in rows:
            if wanted and row["media"].casefold() not in wanted:
                continue
            try:
                cars.append(inventory(row, args.assets))
            except Exception as exc:
                exc.add_note(row["media"])
                raise
        print(Counter(c["status"] for c in cars))
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(json.dumps(cars, indent=1, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
