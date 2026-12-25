"""damage.host_setup's cache across cars: a car whose host entries differ from another
car's only by the UIDs renew_uids gave them gets, through the cache, exactly the fields
it would make itself (materials put back to its own UIDs, every dict in the same order);
a corrupt file is made again; old code versions' folders are pruned. No game files: the
host's fields are random (as in tests/test_speed_damage.py) and host_key is faked.

uv run python tests/test_damage_cache.py     # or: uv run python -m tests damage_cache
"""

from __future__ import annotations

import os
import random
import tempfile
import time
from pathlib import Path
from unittest import mock

from dsfforza.convert import damage
from dsfforza.convert.damage import host_cache

PAIRS = [(0, 0), (1, 2), (3, 4), (5, 6)]


def _host_field(rng: random.Random, points: int) -> damage.HostField:
    pts, disp, pairs = [], [], []
    for _ in range(points):
        p = tuple(rng.gauss(0, 0.4) for _ in range(3))
        pts.append(p)
        disp.append(tuple(rng.gauss(0, 0.05) for _ in range(3)))
        pairs.append(rng.choice(PAIRS))
    f = damage.HostField(pts, disp, pairs, damage.Box.of(pts))
    groups = {}
    for n, pair in enumerate(pairs):
        groups.setdefault(pair, []).append(n)
    for pair, ns in groups.items():
        f.by_pair[pair] = damage.Grid([f.normalise(pts[n]) for n in ns], ns)
    f.all_grid = damage.Grid([f.normalise(p) for p in pts], list(range(len(pts))))
    f.tris = [((pts[0], pts[1], pts[2]), PAIRS[1], (0.0, 0.0, 1.0), True)]
    return f


def _uv1_tris(rng: random.Random, materials: list) -> list:
    tris = []
    for _ in range(rng.choice([5, 80, 300])):
        a = tuple(rng.uniform(-1, 1) for _ in range(3))
        corners = (a, *(tuple(a[i] + rng.uniform(-0.05, 0.05) for i in range(3)) for _ in range(2)))
        uvs = tuple((rng.random(), rng.random()) for _ in range(3))
        m = rng.randrange(len(materials))
        tris.append((corners, uvs, rng.choice(PAIRS), m, m < 2, (0.0, 0.0, 1.0)))
    return tris


def _car(rng_seed: int, uids: list, shared: bytes, separate_exterior: bool):
    """One car's host fields, materials named by `uids` (the entry's own, renewed per
    car) and `shared` (an engine material, the same for every car)."""
    rng = random.Random(rng_seed)
    materials = [*uids[:3], shared]
    box = damage.Box((-1, -1, -1), (1, 1, 1))
    full = _host_field(rng, 300)
    full.uv1 = damage.Uv1Field([(*t[:3], materials[t[3]], *t[4:]) for t in _uv1_tris(rng, materials)], box)
    ext = full
    if separate_exterior:
        ext = _host_field(rng, 60)
        ext.uv1 = damage.Uv1Field([(*t[:3], materials[t[3]], *t[4:]) for t in _uv1_tris(rng, materials)], box)
    interior = damage.Uv1Field([(*t[:3], materials[t[3]], *t[4:]) for t in _uv1_tris(rng, materials)], box)
    for f in {id(full): full, id(ext): ext}.values():
        f.local = set(uids[:3])
    return full, ext, interior


def _state(fields) -> list:
    def grid(g):
        return repr((g.cell, g.points, g.values, list(g.cells.items())))

    def uv1(u):
        return (
            "None"
            if u is None
            else repr((u.box, u.tris, u.chart)) + "".join(f"{k!r}{grid(g)}" for k, g in u.groups.items())
        )

    def field(f):
        return (
            repr((f.points, f.disp, f.pairs, f.box, f.tris, sorted(f.local)))
            + grid(f.all_grid)
            + "".join(f"{k!r}{grid(g)}" for k, g in f.by_pair.items())
            + uv1(f.uv1)
        )

    full, ext, interior = fields
    return [field(full), field(ext), uv1(interior), full is ext]


def _run(folder: Path, seed: int, uids: list, separate_exterior: bool):
    """host_setup for one car with host_key, _host_compute and local_materials faked."""
    fresh = _car(seed, uids, b"shared01", separate_exterior)
    with (
        mock.patch.object(host_cache, "host_key", return_value=(f"key{seed}{separate_exterior}", list(uids))),
        mock.patch.object(host_cache, "_host_compute", return_value=fresh),
        mock.patch.object(host_cache, "local_materials", return_value=set(uids[:3])),
    ):
        got = damage.host_setup(None, object(), object() if separate_exterior else None, object(), folder)
    return got, _car(seed, uids, b"shared01", separate_exterior)


def test_a_cached_host_is_the_cars_own():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for separate in (True, False):
            car_a = [bytes([n, 0x12, 1, 2, 3, 4, 5, 0x2D]) for n in range(1, 6)]
            car_b = [bytes([n, 0x12, 9, 9, 9, 9, 9, 0x2D]) for n in range(1, 6)]
            got_a, want_a = _run(folder, 7, car_a, separate)  # made, stored
            assert _state(got_a) == _state(want_a)
            files = list(folder.rglob("*.z"))
            assert files and not list(folder.rglob("*.tmp"))
            got_b, want_b = _run(folder, 7, car_b, separate)  # another car on the host: loaded
            assert _state(got_b) == _state(want_b)
            assert _state(got_b) != _state(want_a)  # its own UIDs, not the first car's
            got_b2, _ = _run(folder, 7, car_b, separate)
            assert _state(got_b2) == _state(want_b)


def test_an_unreadable_file_is_made_again():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        uids = [bytes([n, 0x12, 1, 2, 3, 4, 5, 0x2D]) for n in range(1, 6)]
        _run(folder, 3, uids, True)
        for f in folder.rglob("*.z"):
            f.write_bytes(b"not a cache file")
        got, want = _run(folder, 3, uids, True)
        assert _state(got) == _state(want)


def test_old_code_versions_are_pruned():
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp)
        old, recent, keep = cache / "aaaaaaaaaaaa", cache / "bbbbbbbbbbbb", cache / "cccccccccccc"
        for d in (old, recent, keep):
            d.mkdir()
            (d / "x.z").write_bytes(b"x")
        then = time.time() - (damage.HOST_CACHE_KEEP_DAYS + 1) * 86400
        os.utime(old, (then, then))
        damage._prune_host_cache(cache, keep)
        assert not old.exists() and recent.exists() and keep.exists()


def test_uids_are_numbered_by_first_appearance():
    renewed = {b"AAAAAAAA", b"BBBBBBBB"}
    order: dict = {}
    out = damage._canonical(b"xxBBBBBBBByyAAAAAAAAzzBBBBBBBB", renewed, order)
    assert list(order) == [b"BBBBBBBB", b"AAAAAAAA"]
    assert out == b"xx\xffUID\0\0\0\0yy\xffUID\1\0\0\0zz\xffUID\0\0\0\0"
    assert damage._canonical(b"short", renewed, {}) == b"short"


def test_assign_cache_key_changes_on_subsection_mutation():
    """#786: DamagePlan._assign_cache_key must invalidate when pool length or sub.indices mutates."""
    from dsfforza.formats import carbin

    verts = [
        carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((1.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((0.0, 1.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)),
    ]
    sub = carbin.SubSection("lights_glass", 5, 4, (0.0,) * 8, [0, 1, 2])
    sec = carbin.Section("glassLTL", (0, 0, 0), (0, 0, 0), (0, 0, 0), verts, [], [sub])

    plan = damage.DamagePlan.__new__(damage.DamagePlan)
    plan._host_cache = {}
    plan.full_field = object()
    k1 = plan._assign_cache_key([sec], 5)
    verts.append(carbin.Vertex((0.5, 0.5, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)))
    k2 = plan._assign_cache_key([sec], 5)
    sub.indices = [0, 1, 3, 0, 3, 2]
    k3 = plan._assign_cache_key([sec], 5)
    assert len({k1, k2, k3}) == 3


def _make_retry_field(
    box: damage.Box, disp_val: tuple[float, float, float], pair: tuple[int, int], uv: tuple[float, float]
) -> damage.HostField:
    pts = [(0.0, 0.0, 0.0)]
    f = damage.HostField(pts, [disp_val], [pair], box)
    f.by_pair[pair] = damage.Grid([f.normalise(pts[0])], [0])
    f.all_grid = damage.Grid([f.normalise(pts[0])], [0])
    f.tris = [(((0.0, 0.0, 0.0), (0.2, 0.0, 0.0), (0.0, 0.2, 0.0)), pair, (0.0, 0.0, 1.0), True)]
    f.uv1 = damage.Uv1Field(
        [(((0.0, 0.0, 0.0), (0.2, 0.0, 0.0), (0.0, 0.2, 0.0)), (uv, uv, uv), pair, b"shared01", False, (0, 0, 1))],
        box,
    )
    return f


def _make_retry_plan(f: damage.HostField, box: damage.Box, host_cache: dict) -> damage.DamagePlan:
    from dsfforza.convert import forza2dsf

    p = damage.DamagePlan.__new__(damage.DamagePlan)
    p.f2d = forza2dsf
    p.opts = damage.DamageOptions()
    p.forza_box = box
    p.full_field = f
    p.ext_field = f
    p.panels = {pair: damage.Panel(pair, [], None, 38) for pair in f.by_pair}
    p.chassis = (0, 0)
    p.report = {}
    p._host_cache = host_cache
    p._grids = host_cache.setdefault("_dmg_grids", {})
    p._motion = host_cache.setdefault("_dmg_motion", {})
    box_ns = (box.lo, box.hi)
    p._disp_cache = host_cache.setdefault(("_dmg_disp_cache", box_ns, p.opts.k), {})
    p._uv1_cache = host_cache.setdefault(("_dmg_uv1_cache", box_ns), {})
    return p


def test_retry_cache_does_not_collide_when_host_field_id_reused():
    """#1058: persistent retry_cache dicts must not return stale/swapped hits when
    a caliper retry drops ('damage_host', ...) and CPython reuses freed id(HostField)."""
    import dataclasses
    import gc

    box = damage.Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
    retry_cache: dict = {}
    f_same = _make_retry_field(box, (0.1, 0.0, 0.0), (0, 0), (0.2, 0.3))
    p_a = _make_retry_plan(f_same, box, retry_cache)
    p_b = _make_retry_plan(f_same, box, retry_cache)
    d_a = p_a._disp(f_same, (0, 0), (0.0, 0.0, 0.0))
    idx_a = p_a._tri_index(f_same, {(0, 0)})
    assert p_b._disp(f_same, (0, 0), (0.0, 0.0, 0.0)) == d_a
    assert p_b._tri_index(f_same, {(0, 0)}) is idx_a

    # Drop the old HostField shell (as _drop_caliper_retry_entries drops 'damage_host')
    # and allocate replacement shells until pymalloc reuses an exact id() (or across 30 tries).
    base = _make_retry_field(box, (0.1, 0.0, 0.0), (0, 0), (0.2, 0.3))
    reused_id = False
    for step in range(30):
        f1 = dataclasses.replace(base)
        old_id = id(f1)
        p1 = _make_retry_plan(f1, box, retry_cache)
        assert p1._disp(f1, (0, 0), (0.0, 0.0, 0.0)) == (0.1, 0.0, 0.0)
        p1._disp_prefetch(f1, [((0, 0), (0.05, 0.0, 0.0))])
        uv1_old = p1._uv1(f1, (0.0, 0.0, 0.0), (0, 0), b"shared01")
        assert uv1_old is not None and abs(uv1_old[0][0] - 0.2) < 1e-6
        idx1 = p1._tri_index(f1, {(0, 0)})
        ak1 = p1._assign_cache_key([], 1)
        del p1, f1
        gc.collect()

        f2 = _make_retry_field(box, (0.5, 0.0, 0.0), (0, 0), (0.8, 0.9))
        if id(f2) == old_id:
            reused_id = True
        p2 = _make_retry_plan(f2, box, retry_cache)
        assert p2._disp(f2, (0, 0), (0.0, 0.0, 0.0)) == (0.5, 0.0, 0.0), f"stale _disp hit at step {step}"
        p2._disp_prefetch(f2, [((0, 0), (0.05, 0.0, 0.0))])
        assert p2._disp(f2, (0, 0), (0.05, 0.0, 0.0)) == (0.5, 0.0, 0.0), f"stale _disp_prefetch hit at step {step}"
        uv1_new = p2._uv1(f2, (0.0, 0.0, 0.0), (0, 0), b"shared01")
        assert uv1_new is not None and abs(uv1_new[0][0] - 0.8) < 1e-6, f"stale _uv1 hit at step {step}"
        assert p2._tri_index(f2, {(0, 0)}) is not idx1, f"stale _tri_index hit at step {step}"
        assert p2._assign_cache_key([], 1) != ak1, f"stale _assign_cache_key collision at step {step}"
        if reused_id:
            break
    assert reused_id, "expected CPython pymalloc to reuse a freed HostField id() within 30 iterations"
