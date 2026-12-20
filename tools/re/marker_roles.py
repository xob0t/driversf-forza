"""Count marker roles, check paired attachment rows and compare positions to each port's host.

uv run python tools/re/marker_roles.py --work out/build/work --json out/marker-roles.json
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import gentle, jobpool
from dsfforza.formats import chnk, upvh, vehicles


def _read(stream, vehicle):
    nonr = chnk.find(chnk.read_chunk(stream, vehicle.offset, depth=0).entries, "NONR")
    entry = chnk.find(chnk.read_chunk(stream, nonr.offset, depth=0).entries, "UPVH")
    return upvh.parse(chnk.leaf_bytes(stream, entry))


def _markers(h):
    # 0088EFB4 skips the entire subtree of a zero flags dword.
    reached = set()
    i = 0
    while i < len(h.records):
        r = h.records[i]
        if not r.subtree:
            raise ValueError("empty subtree")
        reached.add(i)
        i += 1 if any(r.raw[12:16]) else r.subtree
    parents = upvh.parents(h)
    poses = h.table("markers")
    attachments = h.table("attachments")
    for r in h.records:
        if r.type != 3:
            continue
        if r.marker < 0:
            raise ValueError("unbound marker")
        a = attachments[r.attachment] if r.attachment >= 0 else None
        yield r, poses[r.marker], a, h.records[parents[r.index]].role, r.index in reached


def _positions(h):
    # Order of occurrences matters to 0088D230. Table indices can differ
    # across rebuilt hierarchies, so compare within each role.
    result = defaultdict(list)
    for r, pose, attachment, _, _ in sorted(_markers(h), key=lambda row: row[0].marker):
        result[r.role].append((pose[:12], attachment[:12] if attachment else None))
    return result


def _tally(h, counts):
    by_position = defaultdict(list)
    for r, pose, _, _, _ in _markers(h):
        by_position[pose[:12]].append(r.role)
    for r, pose, attachment, parent, reached in _markers(h):
        row = counts[r.role]
        row["parents"][parent] += 1
        row["reach"][reached] += 1
        if attachment:
            row["kind"][attachment[24]] += 1
            row["same_xyz"][pose[:12] == attachment[:12]] += 1
            for role in by_position[attachment[:12]]:
                if role != r.role:
                    row["coincident"][role] += 1


def survey(archive, work):
    counts = defaultdict(lambda: defaultdict(Counter))
    donors = {}
    with archive.open("rb") as stream:
        entries, _, rows = vehicles.open_shallow(stream, ssic_depth=1)
        for sid, index, kind in rows:
            if kind == 0:
                h = _read(stream, entries[index])
                _tally(h, counts)
                donors[sid] = _positions(h)
    ports = 0
    records = Counter()
    for path in sorted(work.glob("*.chnk")):
        host = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))["host"]
        with path.open("rb") as stream:
            actual = _positions(_read(stream, chnk.read_chunk(stream, 0, depth=0).entries[0]))
        expected = donors[host]
        for role in actual.keys() | expected.keys():
            records[role] += len(actual[role])
            counts[role]["port_equal"][actual[role] == expected[role]] += 1
        ports += 1
    if not ports:
        raise ValueError("no port chunks")
    return {
        "hosts": len(donors),
        "ports": ports,
        "roles": {role: {**row, "port_records": records[role]} for role, row in counts.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vanilla", type=Path, default=REPO / "out/vanilla/Install/dngvehicles.sp")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    gentle.set_idle()
    with jobpool.acquire("marker role survey"):
        result = survey(args.vanilla, args.work)
        args.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        for role, row in sorted(result["roles"].items()):
            print(role, sum(row["parents"].values()), row["port_records"], row.get("port_equal", {}).get(False, 0))


if __name__ == "__main__":
    main()
