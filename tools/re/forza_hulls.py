"""Read indexed physics meshes from the original car archives, without extracting assets.

uv run python tools/re/forza_hulls.py --work out/build/work --json out/hulls.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import struct
from collections import Counter
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.build import gentle, jobpool, port_car
from dsfforza.build.forza_roster import Source
from dsfforza.convert import forza2dsf
from dsfforza.formats import carbin


def _block(data):
    # Big endian, mixed list. Sphere records also follow the polyhedron
    # on some cars. See research/pdl.md.
    matches = []
    footer = bytes.fromhex("000000010000ffffffff")
    count = struct.unpack_from(">I", data, 0x84)[0]
    pos = 0x88
    for _ in range(count):
        tag = struct.unpack_from(">I", data, pos)[0]
        if tag == 0:
            pos += 22
        elif tag == 2:
            length = struct.unpack_from(">I", data, pos + 4)[0]
            start = pos + 8
            if (
                length < 104
                or data[start : start + 4] != b"\x02\x04\0\0"
                or struct.unpack_from(">I", data, start + 100)[0] != length
            ):
                raise ValueError("invalid mesh header")
            matches.append(data[start : start + length])
            pos = start + length
        else:
            raise ValueError("unexpected physics record")
    if data[pos:] != footer or len(matches) != 1:
        raise ValueError("unresolved physics block")
    return matches[0]


def _faces(data, start, count):
    for i in range(count):
        at, size = struct.unpack_from(">IB", data, start + 8 * i)
        face = data[at : at + size]
        if at < start + count * 8 or len(face) != size or len(set(face)) != size or size < 3:
            raise ValueError("invalid face")
        yield face


def decode(data):
    block = _block(data)
    if not np.array_equal(np.frombuffer(block, ">f4", 16, 16).reshape(4, 4), np.eye(4)):
        raise ValueError("unresolved hull transform")
    vertices, links, edges, faces, nv, ne, nf = struct.unpack_from(">4I3B", block, 80)
    if (
        not (104 <= vertices < links <= edges < faces < len(block))
        or links != vertices + 16 * nv
        or faces != edges + 2 * ne
        or nv - ne + nf != 2
    ):
        raise ValueError("unexpected hull layout")
    points = np.frombuffer(block, ">f4", 4 * nv, vertices).reshape(-1, 4)
    if not np.isfinite(points).all() or points[:, 3].any():
        raise ValueError("invalid vertex")
    pairs = list(struct.iter_unpack("BB", block[edges:faces]))
    loops = list(_faces(block, faces, nf))
    directed = Counter((a, b) for face in loops for a, b in zip(face, face[1:] + face[:1], strict=True))
    expected = Counter(pairs + [(b, a) for a, b in pairs])
    if directed != expected or len(expected) != 2 * ne or {a for a, _ in expected} != set(range(nv)):
        raise ValueError("edge table and face cycles disagree")
    return points[:, :3].astype(float), loops


def _archive(source):
    image, archive, prefix = port_car.open_car_zip(source)
    try:
        for info in archive.entries():
            if info.filename.replace("\\", "/").lower() == prefix + "physicsdefinition.bin":
                return archive.read(info)
    finally:
        image.close()
    return None


def _body(game, name):
    db = REPO / "out/db" / f"{game.lower()}_gamedb.slt"
    conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        return conn.execute(
            "SELECT ModelWheelbase,ModelFrontTrackOuter,ModelRearTrackOuter,BottomCenterWheelbasePosZ,"
            "PristineBoundingBoxMinX,PristineBoundingBoxMinY,PristineBoundingBoxMinZ,"
            "PristineBoundingBoxMaxX,PristineBoundingBoxMaxY,PristineBoundingBoxMaxZ "
            "FROM Data_Car c JOIN Data_CarBody b ON b.Id=c.Id*1000 WHERE lower(c.MediaName)=lower(?)",
            (name,),
        ).fetchone()
    finally:
        conn.close()


def _mesh(game, name):
    car = forza2dsf.load_car(REPO / "out/cache" / game.lower() / name, name)
    # Same intact geometry and source coordinates as car._arch_fit_wheels.
    lod = min(sub.lod for section in car.body for sub in section.subsections if sub.lod > 0)
    points = np.concatenate(
        [
            carbin.pool_arrays(section.vertices_for(sub))[0][sub.tri_array().ravel()]
            for section in car.body
            for sub in section.subsections
            if sub.lod == lod
        ]
    )
    return [points.min(0).tolist(), points.max(0).tolist()]


def measure(path):
    job = json.loads(path.read_text(encoding="utf-8"))
    game = job["game"]
    name = path.name.removesuffix(".job.json")
    data = _archive(Source(**job["source"]))
    row = {"game": game, "size": len(data) if data is not None else None}
    if data is None:
        return row
    try:
        points, loops = decode(data)
    except (ValueError, struct.error) as error:
        return {**row, "error": str(error)}
    lo, hi = points.min(0), points.max(0)
    row.update(
        vertices=len(points),
        faces=len(loops),
        lo=lo.tolist(),
        hi=hi.tolist(),
        box=bool(len(points) == 8 and np.all((points == lo) | (points == hi))),
        body=_body(game, name),
        mesh=_mesh(game, name),
    )
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--json", type=Path, required=True)
    args = p.parse_args()
    gentle.set_idle()
    with jobpool.acquire("source hulls"):
        rows = {}
        for path in sorted(args.work.glob("*.job.json")):
            rows[path.name.removesuffix(".job.json")] = measure(path)
        if not rows:
            p.error("empty work directory")
        args.json.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
        print(Counter((r["game"], r["size"] is not None, r.get("error")) for r in rows.values()))


if __name__ == "__main__":
    main()
