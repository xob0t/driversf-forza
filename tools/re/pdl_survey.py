"""Compare serialized PDLs with DSF's box union and their full-entry mesh and source data.

uv run python tools/re/pdl_survey.py --work out/build/work --json out/pdl.json
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.build import gentle, jobpool
from dsfforza.convert.damage.host import read_part0
from dsfforza.convert.damage.tree import (
    PDL_SHAPE_BOX,
    PDL_SHAPE_CYLINDER,
    PDL_SHAPE_SPHERE,
    panel_box_inertia,
)
from dsfforza.formats import chnk, upvh, vehicles
from dsfforza.formats.upvh_writer import Tree

# Collision surface material names at Driver.exe 0x00F2F6D0 (indexed by prim +0x45, 00BD1E80).
SURFACE_MATERIALS = {
    0x00: "Default",
    0x09: "Car",
    0x0A: "Tyre",
    0x16: "CarRough",
}


def decode_flags(flags: int) -> dict:
    """Decode primitive +0x44 u32: u8 shape type, u8 surface material, u16 bitflags."""
    shape = flags & 0xFF
    material = (flags >> 8) & 0xFF
    bits = (flags >> 16) & 0xFFFF
    return {
        "shape": shape,
        "material": material,
        "material_name": SURFACE_MATERIALS.get(material),
        "bits": bits,
    }


def frame(data, at=0):
    return np.array(struct.unpack_from("<16f", data, at)).reshape(4, 4)


def primitive(data, i):
    at = 16 + i * 96
    size, flags = struct.unpack_from("<II", data, at + 64)
    if size != 96:
        raise ValueError("unexpected primitive size")
    return flags, frame(data, at), np.array(struct.unpack_from("<3f", data, at + 80))


def _shape_extents(half, shape: int = PDL_SHAPE_BOX):
    if shape == PDL_SHAPE_BOX:
        return np.asarray(half, dtype=float)
    if shape == PDL_SHAPE_CYLINDER:
        # Driver.exe 00BD44D6..00BD4542: local Y is axis (+0x50), XZ is radius (+0x54).
        return np.array([half[1], half[0], half[1]], dtype=float)
    if shape == PDL_SHAPE_SPHERE:
        return np.array([half[0], half[0], half[0]], dtype=float)
    raise ValueError(f"unsupported primitive shape {shape}")


def bounds(mat, half, *, shape: int = PDL_SHAPE_BOX, body_rot=None):
    # Absolute projection of a rotated box/cylinder/sphere onto the three car axes.
    rot, pos = mat[:3, :3], mat[3, :3]
    if body_rot is not None:
        rot = rot @ body_rot.T
        pos = pos @ body_rot.T
    extent = _shape_extents(half, shape) @ np.abs(rot)
    return np.array([pos - extent, pos + extent])


def model_bounds(model, body_rot=None):
    """Exact Driver.exe 00BD4340 / 00BD4C10 / 00BD5200 bounds and radius for any
    box/cylinder/sphere model (including compounds and rotated panel bodies)."""
    radius = struct.unpack_from("<f", model, 8)[0]
    count = model[12]
    shapes = [primitive(model, i) for i in range(count)]
    active = shapes[1:] if count > 1 else shapes
    boxes = np.array([bounds(m, e, shape=f & 0xFF, body_rot=body_rot) for f, m, e in active])
    lo, hi = boxes[:, 0].min(0), boxes[:, 1].max(0)
    half_diag = math.dist(lo, hi) / 2
    result = {
        "count": count,
        "flags": [f for f, _, _ in shapes],
        "radius": radius,
        "half_diagonal": half_diag,
        "radius_error": radius - half_diag,
    }
    if count > 1:
        f0, m0, e0 = shapes[0]
        stored = bounds(m0, e0, shape=f0 & 0xFF, body_rot=body_rot)
        result.update(
            stored=stored.tolist(),
            union=[lo.tolist(), hi.tolist()],
            prim0_error=float(abs(stored - [lo, hi]).max()),
            protrusion=float(np.maximum(stored[0] - lo, hi - stored[1]).max()),
        )
    return result


def compound(model):
    """Predict the translated-back model bounds in double precision, not bit-identical floats."""
    radius, count = struct.unpack_from("<fI", model, 8)
    shapes = [primitive(model, i) for i in range(count)]
    result = {"flags": [f for f, _, _ in shapes], "radius": radius}
    if count < 2 or shapes[0][0] != 0 or any(f != 0x900 for f, _, _ in shapes[1:]):
        return result
    children = np.array([bounds(m, e) for _, m, e in shapes[1:]])
    lo, hi = children[:, 0].min(0), children[:, 1].max(0)
    stored = bounds(*shapes[0][1:])
    result.update(
        stored=stored.tolist(),
        union=[lo.tolist(), hi.tolist()],
        max_error=float(abs(stored - [lo, hi]).max()),
        protrusion=float(np.maximum(stored[0] - lo, hi - stored[1]).max()),
        half_diagonal=math.dist(lo, hi) / 2,
        radius_excess=radius - math.dist(*stored) / 2,
    )
    return result


def panels(tree, rows):
    # Use the same (transform, panel) pairs as damage.host. Never choose
    # between two records with the same pair.
    points = defaultdict(list)
    for p, _, pair in rows:
        points[pair].append(p)
    grouped = defaultdict(list)
    for n in tree.root.walk():
        r = n.record
        if r.type == 1:
            grouped[max(0, r.slot), r.model].append(n)
    for pair, nodes in grouped.items():
        if len(nodes) != 1 or pair not in points:
            continue
        n = nodes[0]
        if "bodies" not in n.entries or n.collision is None or len(n.collision) != 112:
            continue
        flags, m, e = primitive(n.collision, 0)
        if flags != 0x900:
            continue
        # UPVH inverse body transform, then inverse of the box's local frame.
        b = frame(n.entries["bodies"])
        body = np.array(points[pair]) @ b[:3, :3] + b[3, :3]
        local = (body - m[3, :3]) @ m[:3, :3].T
        delta = np.array([-e - local.min(0), e - local.max(0)])
        mb = model_bounds(n.collision, body_rot=b[:3, :3])
        ix, iy, iz, mass = struct.unpack_from("<4f", n.entries["bodies"], 0x40)
        exact_i = panel_box_inertia(n.collision, 0, mass)
        inertia_rel_err = (
            max(abs(a / c - 1.0) for a, c in zip((ix, iy, iz), exact_i, strict=True)) if exact_i is not None else None
        )
        yield {
            "record": n.record.index,
            "role": n.record.role,
            "mesh_error": float(abs(delta).max()),
            "overhang": float(np.maximum(delta[0], -delta[1]).max()),
            "radius_error": struct.unpack_from("<f", n.collision, 8)[0] - math.dist(*bounds(m, e)) / 2,
            "radius_error_car": mb["radius_error"],
            "inertia_rel_error": inertia_rel_err,
        }


def inspect(data, rows):
    h = upvh.parse(data)
    tree = Tree.decode(data)
    if tree.encode(preserve_indices=True) != data:
        raise ValueError("UPVH round-trip failed")
    owned = Counter()
    all_flags = Counter()
    damaged_offsets = []
    panel_radius_max_err = 0.0
    panel_prim0_max_err = 0.0
    for node in tree.root.walk():
        off38 = struct.unpack_from("<i", node.record.raw, 0x38)[0]
        if off38 != -1:
            damaged_offsets.append(off38)
        if node.collision is None:
            continue
        at = h.pdl_offset + 16 + node.record.collision
        if data[at : at + len(node.collision)] != node.collision or node.record.collision > 0xFFFFFF:
            raise ValueError("PDL record points outside owned model")
        owned[node.record.type] += 1
        body_rot = frame(node.entries["bodies"])[:3, :3] if "bodies" in node.entries else None
        mb = model_bounds(node.collision, body_rot=body_rot)
        all_flags.update(mb["flags"])
        if node.record.type == 1:
            panel_radius_max_err = max(panel_radius_max_err, abs(mb["radius_error"]))
            if "prim0_error" in mb:
                panel_prim0_max_err = max(panel_prim0_max_err, mb["prim0_error"])
    return {
        "version": h.type,
        "owned": owned,
        "damaged_offsets": damaged_offsets,
        "trailing": len(tree.trailing_models),
        "flags": {f"{k:#x}": v for k, v in sorted(all_flags.items())},
        "root": compound(tree.root.collision),
        "root_bounds": model_bounds(tree.root.collision),
        "panel_radius_max_error": panel_radius_max_err,
        "panel_prim0_max_error": panel_prim0_max_err,
        "panels": list(panels(tree, rows)),
    }


def source(path):
    game = json.loads(path.with_suffix(".job.json").read_text(encoding="utf-8"))["game"]
    xml = REPO / "out/cache" / game.lower() / path.stem / "physics/maxdata.xml"
    if not xml.exists():
        return None
    collision = ET.parse(xml).find("Collision")
    if collision is None:
        return {}
    spheres = collision.find("CollSpheres")
    box = collision.find("BoundingBox")
    return {
        "box": dict(box.attrib) if box is not None else None,
        "transform": dict(spheres.attrib) if spheres is not None else None,
        "flags": [s.get("Flags") for s in spheres] if spheres is not None else [],
    }


def entry(stream, vehicle):
    data = chnk.leaf_bytes(stream, chnk.child(chnk.child(vehicle, "NONR"), "UPVH"))
    return inspect(data, read_part0(stream, vehicle, 4))


def survey(args):
    vanilla, ports = {}, {}
    with args.vanilla.open("rb") as stream:
        entries, _, rows = vehicles.open_shallow(stream, ssic_depth=1)
        for sid, index, kind in rows:
            if kind == 0:
                vanilla[sid] = entry(stream, chnk.parse_entry(stream, entries[index]))
    if args.work:
        for path in sorted(args.work.glob("*.chnk")):
            with path.open("rb") as stream:
                ports[path.stem] = entry(stream, chnk.read_chunk(stream, 0).entries[0])
            ports[path.stem]["source"] = source(path)
        if not ports:
            raise ValueError("no port chunks")
    return {"vanilla": vanilla, "ports": ports}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vanilla", type=Path, default=REPO / "out/vanilla/Install/dngvehicles.sp")
    p.add_argument("--work", type=Path)
    p.add_argument("--json", type=Path, required=True)
    args = p.parse_args()
    gentle.set_idle()
    with jobpool.acquire("PDL survey"):
        results = survey(args)
        args.json.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        for fleet, rows in results.items():
            errors = [r["root"]["max_error"] for r in rows.values() if "union" in r["root"]]
            print(fleet, len(rows), "roots", len(errors), "box compounds", max(errors, default=None), "max error (m)")


if __name__ == "__main__":
    main()
