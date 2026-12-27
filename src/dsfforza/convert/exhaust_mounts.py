"""Add exhausts only where the opening triangles identify one DSF body.

See research/exhaust-mounts.md for vanilla leaf fields, the parser's
subtree skip and the per-vehicle exporter tail.
"""

from __future__ import annotations

import sqlite3
import struct
from contextlib import closing
from dataclasses import replace

from dsfforza.convert import exhaust, forza2dsf
from dsfforza.convert.damage.host import section_rule
from dsfforza.formats import upvh
from dsfforza.formats.upvh_writer import Node, Tree


def _entry(tip):
    # All 289 vanilla role-77 marker positions have w = 1 at +0x0C.
    return struct.pack("<8f", *tip.centre, 1, *exhaust.quaternion(tip.direction))


def _template(tree):
    # 289/289 vanilla exhausts have this leaf layout, including the
    # unbound indices, empty animation range, +2C = 3 and +3C = 0.
    # Only the role, pops and marker index differ from seats and role 92.
    markers = [n for n in tree.root.walk() if n.record.type == exhaust.MARKER_TYPE]
    if len({n.record.raw[0x44:] for n in markers}) != 1:
        return None
    for node in markers:
        r = node.record
        if r.role not in (10, 11, 92) or node.children or node.entries.keys() != {"markers"}:
            continue
        if r.raw[12:22] != bytes(8) + b"\x01\0":
            continue
        if struct.unpack_from("<20h", r.raw, 28) != (-1,) * 6 + (255, -1, 3) + (-1,) * 7 + (0, -1, -1, -1):
            continue
        return replace(r, role=exhaust.ROLE)
    return None


def _bands(body, place):
    others = [s for s in body if not exhaust.SECTION.match(s.name)]
    other_tris = exhaust._triangles(others, place)
    sources = []
    tris = exhaust._triangles(exhaust.exhaust_sections(body), place, sources=sources)
    found = exhaust._tip_parts(tris, other_tris)
    if not found:
        sources.clear()
        tris = exhaust.find_pipes(others, place, sources=sources, body_tris=other_tris)
        found = exhaust._tip_parts(tris, other_tris, named=False)
    for tip, part in found:
        yield _entry(tip), [sources[i] for i in part]


def _bindings(section, body, place, damage, lods):
    # DamagePlan.assignment splits a two-sided exhaust by the sign of
    # triangle centroid x. Use its actual labels, never infer a panel from
    # the sign. At coarser LODs the opening itself can be gone.
    bindings = {}
    for lod in lods:
        assignments = damage.assignment(body, lod)
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            tris = exhaust._section_triangles(section, sub, place)
            for k, x in enumerate(tris[:, :, 0].mean(axis=1)):
                key = (id(sub), k)
                bindings[key] = (assignments.get(key), x > 0)
    return bindings


def _owner(band, bindings):
    if any(key not in bindings for key in band):
        return None
    pairs = {bindings[key][0] for key in band}
    if len(pairs) != 1 or None in pairs:
        return None
    pair = pairs.pop()
    if all(p == pair for p, _ in bindings.values()):
        return pair
    sides = {bindings[key][1] for key in band}
    if len(sides) != 1 or any(p != pair for p, side in bindings.values() if side in sides):
        return None
    return pair


def _mounts(tips, body, place, damage, lods):
    bands = list(_bands(body, place))
    if [_entry(t) for t in tips] != [entry for entry, _ in bands]:
        return None
    by_section = {}
    mounts = []
    for entry, band in bands:
        ids = {sid for sid, _, _ in band}
        if len(ids) != 1:
            return None
        sid = ids.pop()
        if sid not in by_section:
            section = next(s for s in body if id(s) == sid)
            # These two rules use only the section's own triangles. Removing
            # the LOD1 cabin for chase view cannot change their labels.
            if not exhaust.SECTION.match(section.name) and not section.name.lower().startswith("bumperr"):
                return None
            if section_rule(section.name)[0] not in ("fixed", "side"):
                return None
            by_section[sid] = _bindings(section, body, place, damage, lods)
        pair = _owner([(sub, k) for _, sub, k in band], by_section[sid])
        if pair is None or damage.bound(pair) != pair:
            return None
        mounts.append((pair, entry))
    return mounts


def _parent(tree, pair):
    matches = [
        node
        for node in tree.root.walk()
        if node.record.type == 1 and (max(node.record.slot, 0), node.record.model) == pair
    ]
    if len(matches) != 1 or "bodies" not in matches[0].entries:
        return None
    parent = matches[0]
    r = parent.record
    if r.role == 38:
        return parent
    if r.role not in (15, 136) or parent.children or r.raw[12:16] != bytes(4):
        return None
    # FUN_0088E310 skips the descendants of records with +0x0C dword
    # zero. All vanilla 15/136 with exhaust leaves use exactly 4 here.
    parent.record = replace(r, raw=r.raw[:12] + struct.pack("<I", 4) + r.raw[16:])
    return parent


def _reachable(h):
    i = 0
    while i < len(h.records):
        yield i
        r = h.records[i]
        i += r.subtree if r.raw[12:16] == bytes(4) else 1


def _insert(data, mounts):
    tree = Tree.decode(data)
    template = _template(tree)
    if template is None:
        return "no compatible local marker"
    owners = {pair: _parent(tree, pair) for pair in {p for p, _ in mounts}}
    if None in owners.values():
        return "no unique supported exhaust body"
    leaves = {}
    for pair, entry in mounts:
        parent = owners[pair]
        leaf = Node(template, {"markers": entry})
        parent.children.append(leaf)
        leaves[leaf] = parent
    # Preorder, including earlier insertions, determines emitter B.
    indices = {n: i for i, n in enumerate(tree.root.walk())}
    expected = [(indices[n], indices[p], p.record.uid, p.record.body, n.entries["markers"]) for n, p in leaves.items()]
    out = tree.encode(reindex={"markers"})
    h = upvh.parse(out)
    reachable = set(_reachable(h))
    table = h.table("markers")
    actual = []
    parents = []
    for marker in exhaust.host_markers(out):
        if marker.record not in reachable:
            return "parser skips exhaust subtree"
        p = h.records[marker.parent]
        actual.append((marker.record, p.index, p.uid, p.body, table[marker.marker]))
        parents.append({"uid": p.uid.hex(), "role": p.role, "slot": p.slot, "model": p.model})
    if actual != expected:
        return "exhaust parent or emitter order changed"
    # A later light pass can shift preorder indices. Log durable identities
    # in emitter order, keeping the exact index check local to this rewrite.
    return out, parents


def _combustion(car):
    # List_EngineConfig 1..5 are V, W, I, Rotary and F. A pipe alone
    # doesn't establish active exhaust on hybrids (research/engine-sound.md,
    # "Electric and hybrid cars"). Keep unknown powertrains unchanged too.
    path = forza2dsf.cached_gamedb(car.folder)
    if path is None:
        return False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT EngineConfigID FROM Data_Car WHERE MediaName=? COLLATE NOCASE", (car.name,)
        ).fetchall()
    return len(rows) == 1 and rows[0][0] in (1, 2, 3, 4, 5)


def add(data, tips, body, place, damage, lods):
    if len(tips) > exhaust.MAX_MARKERS:
        return data, {"host": [], "kept": "too many openings"}
    if not _combustion(damage.car):
        return data, {"host": [], "kept": "unconfirmed combustion exhaust"}
    mounts = _mounts(tips, body, place, damage, lods)
    if not mounts:
        return data, {"host": [], "kept": "unresolved opening ownership"}
    result = _insert(data, mounts)
    if isinstance(result, str):
        return data, {"host": [], "kept": result}
    out, parents = result
    return out, {
        "host": [],
        "count": [0, len(tips)],
        "tips": [t.report() for t in tips],
        "markers": [t.report()["centre"] for t in tips],
        "parents": parents,
    }
