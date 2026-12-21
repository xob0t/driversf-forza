"""Count marker roles, check paired attachment rows, classify every vanilla role from
Driver.exe 1.04 static RE, and compare positions to each port's host.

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

# Exhaustive Driver.exe 1.04 static classification of all 29 vanilla marker roles
# plus role 87 (handled by 0088E310, 0 vanilla instances). See research/marker-roles.md.
ROLE_CLASSIFICATION: dict[int, tuple[str, str]] = {
    0: ("active", "00885050 default -> 00882DF0 -> 0088D230(3, 0) glass damage fallback (effect 3)"),
    1: ("active", "0088F328 -> spec+0x3BD0, read by 0087C7F4 (0087BC30) coupling update"),
    10: ("active", "005606D0 / 00561CAD driver seat"),
    11: ("active", "005606F6 / 00561CC9 front passenger seat"),
    45: ("active", "0088F06D -> spec+0x3B2C, read by 0087E0C0 / 0087BC30 / 0087E610 tow hitch"),
    46: ("active", "0088F0E9 -> spec+0x3B58, read by 0087BC30 / 0087E6D0 front tow receiver"),
    47: ("active", "0088E310 (+0x37E0/+0x37F0) steering wheel & 0088DF80 -> 0088D3B0 head camera"),
    48: ("active", "0051DB8C -> 0088D2B0 (up to 4) tanker-top effect vents (0051D5B0)"),
    57: ("active", "00560705 / 00561CE5 rear seat 1"),
    58: ("active", "0056074E / 00561D01 rear seat 2"),
    63: (
        "active",
        "00885050 (part 8) glass shatter + 005B61BD cockpit/bonnet glass-distance uniform 0x75C3DADD"
        " (+0x3B84 cache unused)",
    ),
    64: (
        "active",
        "00885050 (part 38) glass shatter + 005B61D7 cockpit/bonnet rear-window distance uniform 0x75C3DADD",
    ),
    65: ("active", "00885050 (part 31 front +x door) -> 00882DF0 glass shatter (effect 3)"),
    66: ("active", "00885050 (part 54 rear +x door) -> 00882DF0 glass shatter (effect 3)"),
    67: ("active", "00885050 (part 32 front -x door) -> 00882DF0 glass shatter (effect 3)"),
    68: ("active", "00885050 (part 55 rear -x door) -> 00882DF0 glass shatter (effect 3)"),
    69: ("unread", "zero static references in Driver.exe 1.04 (under headlamp 51)"),
    70: ("unread", "zero static references in Driver.exe 1.04 (under headlamp 50)"),
    71: ("unread", "zero static references in Driver.exe 1.04 (coincides with role 85)"),
    72: ("unread", "zero static references in Driver.exe 1.04 (coincides with role 85)"),
    73: ("unread", "zero static references in Driver.exe 1.04 (under mirror 41)"),
    74: ("unread", "zero static references in Driver.exe 1.04 (under mirror 40)"),
    75: ("unread", "zero static references in Driver.exe 1.04 (under front structure 37)"),
    76: ("unread", "zero static references in Driver.exe 1.04 (under chassis 38)"),
    77: ("active", "0088E310 (+0x39A0, max 4) exhaust smoke (00881DD0, effect 13) & sound B"),
    81: ("active", "0088E310 (+0x3B00) engine sound A (00550F2F) & damage fire/smoke (00880E20, effect 16)"),
    85: ("attachment", "spec+0x4894 attachment+0x18 == 0 read by 008E8950 (008D5A90 / Lua setTrail, ETrailType=0)"),
    86: ("attachment", "spec+0x4894 attachment+0x18 == 1 read by 008E8950 (008D5A90 / Lua setTrail, ETrailType=1)"),
    87: ("active", "0088E310 (+0x3A50) damage effect 15 (00880E20); 0 vanilla instances"),
    92: ("unread", "zero static references in Driver.exe 1.04 (roof centreline)"),
}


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


def survey(archive, work=None):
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
    if work is not None:
        for path in sorted(work.glob("*.chnk")):
            meta_path = path.with_suffix(".json")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            host = meta["host"]
            with path.open("rb") as stream:
                actual = _positions(_read(stream, chnk.read_chunk(stream, 0, depth=0).entries[0]))
            expected = donors[host]
            for role in actual.keys() | expected.keys():
                records[role] += len(actual[role])
                counts[role]["port_equal"][actual[role] == expected[role]] += 1
            ports += 1
        if not ports:
            raise ValueError("no port chunks")
    roles_out = {}
    for role, row in counts.items():
        status, note = ROLE_CLASSIFICATION.get(role, ("unknown", ""))
        roles_out[role] = {**row, "port_records": records[role], "status": status, "note": note}
    return {
        "hosts": len(donors),
        "ports": ports,
        "roles": roles_out,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vanilla", type=Path, default=REPO / "out/vanilla/Install/dngvehicles.sp")
    parser.add_argument("--work", type=Path, default=None)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    gentle.set_idle()
    with jobpool.acquire("marker role survey"):
        result = survey(args.vanilla, args.work)
        args.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        for role, row in sorted(result["roles"].items()):
            print(
                f"{role:3d} {row['status']:10s} vanilla={sum(row['parents'].values()):4d} "
                f"ports={row['port_records']:4d} moved={row.get('port_equal', {}).get(False, 0):3d}"
            )


if __name__ == "__main__":
    main()
