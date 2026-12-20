"""Replay marker insertion against a baseline work directory. See research/exhaust-mounts.md."""

import argparse
import json
from collections import Counter
from pathlib import Path

from upvh_survey import _axles, _full

from dsfforza import REPO
from dsfforza.build import gentle, jobpool
from dsfforza.convert import damage, exhaust, exhaust_mounts, forza2dsf
from dsfforza.convert.cockpit.chase import exterior_sections
from dsfforza.convert.forza2dsf import wheels
from dsfforza.formats import chnk, upvh
from dsfforza.formats.upvh_writer import Tree
from dsfforza.formats.vo3d import VO3D


def _hosts(stream, entries):
    nonr = chnk.child(chnk.find(entries, "SSIC"), "NONR")
    rows = upvh.parse_sslp(chnk.leaf_bytes(stream, chnk.child(nonr, "SSLP")))
    hosts = {}
    counts = Counter()
    tails = set()
    for sid, index, kind in rows:
        if kind:
            continue
        data, _, _ = _full(stream, entries[index])
        hosts[sid] = data
        tree = Tree.decode(data)
        template = exhaust_mounts._template(tree)
        nodes = list(tree.root.walk())
        assert len({n.record.raw[68:] for n in nodes if n.record.type == 3}) == 1
        for node in nodes:
            r = node.record
            if r.type == 1 and r.role in (15, 136):
                assert all((c.record.type, c.record.role) == (3, 77) for c in node.children)
                assert int.from_bytes(r.raw[12:16], "little") == (4 if node.children else 0)
                counts["parents" if node.children else "bare"] += 1
            if (r.type, r.role) == (3, 77):
                assert template
                t = template.raw
                assert r.raw[:10] + r.raw[12:22] + r.raw[28:] == t[:10] + t[12:22] + t[28:]
                tails.add(t[68:])
                counts["matching_templates"] += 1
    print(len(hosts), "hosts", counts, len(tails), "tails")
    return hosts


def _replay(stream, entries, source, path, data, vo3d):
    report = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    folder = REPO / "out/cache" / report["game"].lower() / path.stem
    car = forza2dsf.load_car(folder, path.stem)
    tyres = wheels.axle_tyres(car.name, [forza2dsf.cached_gamedb(folder)])
    split = len({r.uid for r in upvh.parse(data).records if r.type == 2}) > 1
    place = _axles(Tree.decode(source), forza2dsf.car_dims(car), tyres, VO3D.parse(vo3d).params, split=split)
    tips = exhaust.find_tips(car.body, place)
    levels = report["entry"]["lods"]
    lods = (*levels["full"].values(), levels["exterior"])
    host = upvh.entries_for(stream, entries, report["host"], None)
    plan = damage.DamagePlan(stream, host[0], host[2], car, place, log=lambda *_: None)
    for lod in levels["full"].values():
        plan.assignment(car.body, lod)

    def run():
        return exhaust.patch_upvh(data, tips, body=car.body, place=place, damage=plan, lods=lods)

    probe = run()
    chase = exterior_sections(car.body, levels["exterior"])
    exterior = plan.assignment(chase, levels["exterior"])
    normal = plan.assignment(car.body, levels["exterior"])
    out, result = run()
    assert probe == (out, result)
    if out != data:
        for _, band in exhaust_mounts._bands(car.body, place):
            for _, sub, k in band:
                assert normal[sub, k] == exterior[sub, k]
    h = upvh.parse(out)
    result["records"] = [(m.record, m.parent, h.records[m.parent].body) for m in exhaust.host_markers(out)]
    result["lods"] = sorted(set(lods))
    result["sound"] = {k: v["emission"] for k, v in report["entry"]["forza_sound"]["sets"].items()}
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("--json", type=Path, required=True)
    args = p.parse_args()
    gentle.set_idle()
    rows = {}
    with jobpool.acquire("exhaust replay"), (REPO / "out/vanilla/Install/dngvehicles.sp").open("rb") as stream:
        entries = chnk.read_chunk(stream, 0).entries
        hosts = _hosts(stream, entries)
        for path in sorted(args.work.glob("*.chnk")):
            with path.open("rb") as f:
                data, _, vo3d = _full(f, chnk.read_chunk(f, 0, depth=0).entries[0])
            if exhaust.host_markers(data):
                continue
            sid = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))["host"]
            rows[path.stem] = _replay(stream, entries, hosts[sid], path, data, vo3d)
    args.json.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    print(len(rows), "without anchors", Counter(len(row["records"]) for row in rows.values()))


if __name__ == "__main__":
    main()
