"""Compare bound active-aero panels in batch work chunks with original indexed GR2 poses."""

import argparse
import json
import math
from pathlib import Path

import numpy as np
from tools.re.forza_animation import ANIMATION, ATTRIBS, EVENTS, SKELETON, source_for

from dsfforza import REPO
from dsfforza.build import gentle, jobpool, port_car
from dsfforza.convert import active_aero, damage
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import carbin, chnk, forza_animation, panel_animation, upvh, vehicle_mesh
from dsfforza.game import game_paths


def _original(row):
    handle, archive, prefix = port_car.open_car_zip(source_for(row, REPO / "assets"))
    try:
        entries = {e.filename.replace("\\", "/").lower(): e for e in archive.entries()}

        def member(name):
            return archive.read(entries[prefix + name])

        source = forza_animation.read(*(member(name) for name in (ATTRIBS, EVENTS, SKELETON, ANIMATION)))
        sections = carbin.parse(member(row["media"].lower() + ".carbin"))
        return source, sections
    finally:
        handle.close()


def _points(draws, sections, name):
    from dsfforza.convert import forza_materials as fm

    selected = [d for d in draws if sections[d.section_index].name == name]
    (mesh,) = {d.mesh for d in selected}
    points = []
    glass_extra = {}
    for draw in selected:
        section = sections[draw.section_index]
        pool = section.lod_vertices if draw.lod else section.lod0_vertices
        points.append(carbin.pool_arrays(pool)[0][draw.vertices])
        glass_extra[draw.lod] = sum(
            len(sub.tri_array())
            for sub in section.subsections
            if sub.lod == draw.lod and fm.classify(sub.material) == (fm.TEXTURED, "lights")
        )
    return mesh, np.vstack(points), {d.lod: d.triangles for d in selected}, glass_extra


def _rotation_matrix(rv: tuple[float, float, float]) -> np.ndarray:
    """Exact 3D Rodrigues rotation matrix matching Driver.exe 00514150."""
    angle = math.hypot(*rv)
    if angle == 0.0:
        return np.eye(3)
    ux, uy, uz = (c / angle for c in rv)
    s = math.sin(angle * 0.5)
    c = math.cos(angle * 0.5)
    x, y, z = ux * s, uy * s, uz * s
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * c), 2 * (x * z + y * c)],
            [2 * (x * y + z * c), 1 - 2 * (x * x + z * z), 2 * (y * z - x * c)],
            [2 * (x * z - y * c), 2 * (y * z + x * c), 1 - 2 * (x * x + y * y)],
        ]
    )


def _compare(track, pivot, place, points, matrices):
    """Sample tick and midpoint separately. Include native rotation suppression."""
    relative = place.points_array(points) - pivot
    errors = []
    for phase, matrix in matrices:
        expected = place.points_array(points @ matrix[:3, :3].T + matrix[:3, 3])
        displacement, rv = track.pose(phase * track.translation[-1].time)
        rotation = _rotation_matrix(rv)
        actual = relative @ rotation.T + pivot + displacement
        errors.append(float(np.linalg.norm(expected - actual, axis=1).max() * 1000))
    return {"tick_mm": max(errors[::2]), "half_tick_mm": max(errors[1::2]), "deployed_mm": errors[-1]}


def _bound(mesh, part, pair):
    """Count indexed triangles with the final s9 pair at all three corners."""
    counts = {}
    for lod in mesh.parts[part].lods:
        count = 0
        for index in lod.submodels:
            sub = mesh.submodels[index]
            buffer = mesh.vertex_buffers[sub.vertex_buffer]
            if (element := buffer.element(9)) is None:
                continue
            s9 = vehicle_mesh.element_array(buffer, element)
            corners = s9[vehicle_mesh.submodel_tris(mesh, sub), :2]
            belongs = (corners == pair).all(axis=2)
            if np.any(belongs.any(axis=1) != belongs.all(axis=1)):
                raise ValueError(f"mixed animation binding on part {part}, mask {lod.mask}")
            count += int(belongs[:, 0].sum())
        counts[lod.mask] = count
    return counts


def _verify_plan(stream, row, source, sections, place, animation):
    """Check all serialized tracks, including retained unbound descriptors."""
    entries = chnk.read_root(stream).entries
    donor = upvh.entries_for(stream, entries, row["host"], None)[0]
    data = chnk.leaf_bytes(stream, chnk.child(chnk.child(donor, "NONR"), "UPVH"))
    groups = active_aero.groups(source, sections, place, data)
    original = panel_animation.read(data)
    tracks = original.tracks + tuple(t for group in groups for t in group.tracks)
    encoded = panel_animation.write(data, panel_animation.Animation(tracks, {}))
    if animation.tracks != panel_animation.read(encoded).tracks:
        raise ValueError("serialized tracks differ from plan")
    plan = {}
    cursor = len(original.tracks)
    for group in groups:
        span = range(cursor, cursor + len(group.tracks))
        cursor += len(group.tracks)
        plan[group.sections[0]] = (span, group.pivot)
    return plan


def _ownership(merged, chase, group, lods, triangles, glass_extra):
    pair = group["pair"]
    actual = {
        "chase": _bound(chase, 0, pair),
        "merged": _bound(merged, 0, pair),
        "damage_part": _bound(merged, group["part"], pair),
    }
    for kind, lod_map in (
        ("chase", {2: lods["exterior"]}),
        ("merged", {**{int(m): lod for m, lod in lods["full"].items()}, 1: lods["shadow"]}),
        ("damage_part", {int(m): lod for m, lod in lods["full"].items()}),
    ):
        for mask, lod in lod_map.items():
            base = triangles.get(lod, 0)
            extra = glass_extra.get(lod, 0)
            got = actual[kind].get(mask, 0)
            if not base <= got <= base + extra:
                raise ValueError(f"wrong triangle ownership for {pair} ({kind} mask {mask}): {got} vs {base}(+{extra})")
    if actual["damage_part"].get(1, 0) != 0:
        raise ValueError(f"unexpected shadow triangles on damage_part for {pair}: {actual['damage_part']}")
    if {k: v for k, v in actual["merged"].items() if k != 1} != {
        k: v for k, v in actual["damage_part"].items() if k != 1
    }:
        raise ValueError(f"merged and damage_part disagree for {pair}: {actual}")
    return actual


def panels(path, row, vanilla):
    source, sections = _original(row)
    stage_by_kind = {stage.kind: stage for stage in active_aero.stages(source)}
    root = next(iter(stage_by_kind.values())).clip.root
    model = source.models[root]
    draws = forza_animation.draws(model, sections)
    place = Placement(row["placement"]["dy"], row["placement"]["dz"])
    with path.open("rb") as stream:
        full, _, exterior = chnk.read_chunk(stream).entries
        data = chnk.leaf_bytes(stream, chnk.child(chnk.child(full, "NONR"), "UPVH"))
        merged = damage.load_mesh(stream, full)
        chase = damage.load_mesh(stream, exterior)
    animation = panel_animation.read(data)
    hierarchy = upvh.parse(data)
    plan = _verify_plan(vanilla, row, source, sections, place, animation)
    groups = row["damage"]["independent_panels"]["groups"]
    if len(groups) != len(plan):
        raise ValueError("incomplete panel report")
    for group in groups:
        (name,) = group["sections"]
        (record,) = [r for r in hierarchy.records if r.type == 1 and [r.slot, r.model] == group["pair"]]
        bound = animation.bindings[record.index]
        expected_span, origin = plan.pop(name)
        if record.hinge < 0 or bound != expected_span:
            raise ValueError(f"{name}: panel track without hinge or wrong binding")
        pivot = np.array(hierarchy.vec4s("hinges")[record.hinge][:3])
        # The manifest rounds dy and dz to four decimals. Allow half a
        # decimal step plus float32 packing error at the stored coordinate.
        tolerance = np.array([0, 0.00005, 0.00005]) + np.abs(np.spacing(pivot.astype(np.float32))) / 2
        if np.any(np.abs(pivot - origin) > tolerance):
            raise ValueError(f"{name}: pivot differs from placed source")
        mesh, points, triangles, glass_extra = _points(draws, sections, name)
        track_reports = []
        for idx in bound:
            track = animation.tracks[idx]
            clip = stage_by_kind[track.kind].clip
            duration = track.translation[-1].time
            phases = np.linspace(0, 1, 2 * (len(track.translation) - 1) + 1)
            matrices = ((p, source.sample(clip, p)[mesh]) for p in phases)
            track_reports.append(
                {
                    "kind": track.kind,
                    "seconds": duration,
                    "keys": len(track.translation),
                    "poses": [track.pose(t * duration) for t in (0, 0.25, 0.5, 0.75, 1)],
                    **_compare(track, pivot, place, points, matrices),
                }
            )
        yield {
            "section": name,
            "triangles": triangles,
            "vertices": len(points),
            "pair": group["pair"],
            **_ownership(merged, chase, group, row["lods"], triangles, glass_extra),
            "record": record.index,
            "hinge": record.hinge,
            "pivot": pivot.tolist(),
            "tracks": track_reports,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("builds", type=Path, nargs="+")
    args = parser.parse_args()
    gentle.set_idle()
    with jobpool.acquire("verify active aero"), game_paths.vanilla(None).open("rb") as vanilla:
        report = {}
        for build in args.builds:
            for path in sorted((build / "work").glob("*.chnk")):
                row = json.loads(path.with_suffix(".json").read_bytes())["entry"]
                if "independent_panels" in row.get("damage", {}):
                    report[path.stem] = list(panels(path, row, vanilla))
        if not report:
            parser.error("no independent panels found")
        print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
