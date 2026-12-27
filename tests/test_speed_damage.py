"""The batched (numpy) versions of the damage step's per-vertex and per-triangle
loops give exactly what the original loops gave: Grid.nearest_many,
Uv1Field.lookup_many, DamagePlan._disp_prefetch and _uv1_prefetch,
zone_maps and zone_votes. Each reference below is the original code, kept here
only to compare against; the inputs are random scenes with the cases the
batched paths must get right (copies of points, points on cell boundaries,
equal distances and scores).

uv run python tests/test_speed_damage.py     # or: uv run python -m tests speed_damage
"""

from __future__ import annotations

import math
import random
import struct
from collections import Counter
from types import SimpleNamespace

from tests.test_speed import _nearest_reference

from dsfforza.convert import damage
from dsfforza.convert.damage import core as damage_core

# --- Grid.nearest ---------------------------------------------------------------------


def _point_scene(rng: random.Random, cell: float):
    """Points in dense clusters and a sparse spread, with copies of positions (the
    host's split vertices), some on cell corners; and query points on them, on
    cell corners, near and far."""
    centres = [tuple(rng.uniform(-1, 1) for _ in range(3)) for _ in range(rng.randint(1, 4))]
    pts = []
    for _ in range(rng.choice([1, 2, 5, 17, 80, 400, 1500])):
        c, s = rng.choice(centres), rng.choice([0.01, 0.05, 0.2, 0.6])
        pts.append(tuple(c[a] + rng.gauss(0, s) for a in range(3)))
    if rng.random() < 0.3:
        pts = [tuple(round(x / cell) * cell for x in p) for p in pts]
    if rng.random() < 0.6:
        pts += [rng.choice(pts) for _ in range(len(pts) // 2 + 1)]
        rng.shuffle(pts)
    qs = []
    for _ in range(rng.choice([1, 40, 150])):
        kind = rng.random()
        if kind < 0.2:
            qs.append(rng.choice(pts))
        elif kind < 0.3:
            qs.append(tuple(rng.randint(-15, 15) * cell for _ in range(3)))
        elif kind < 0.8:
            p = rng.choice(pts)
            qs.append(tuple(x + rng.gauss(0, 0.05) for x in p))
        else:
            qs.append(tuple(rng.uniform(-2.5, 2.5) for _ in range(3)))
    return pts, qs


def test_nearest_many_matches_nearest():
    """Grid.nearest_many against nearest and the original ring search, under
    several settings: the default, small chunks, a first look at ring 0, 1 or 4,
    mostly the cube of offsets or always every occupied cell, no one-by-one."""
    rng = random.Random(41)
    saved = damage_core.NEAREST_RINGS, damage_core.NEAREST_CHUNK, damage_core.NEAREST_CUBE, damage_core.NEAREST_FEW
    settings = [saved, (2, 50, 4, 32), (0, 400_000, 64, 0), (4, 1000, 0, 0), (1, 300, 4, 1)]
    try:
        for scene in range(40):
            cell = rng.choice([0.06, 0.08])
            pts, qs = _point_scene(rng, cell)
            grid = damage.Grid(pts, list(range(len(pts))), cell=cell)
            for k in (1, 6, 16):
                want = [grid.nearest(q, k) for q in qs]
                if scene % 5 == 0 and k == 6:  # nearest itself against the ring search (a few: it is slow)
                    assert want[:8] == [_nearest_reference(grid, q, k) for q in qs[:8]]
                for setting in settings:
                    (
                        damage_core.NEAREST_RINGS,
                        damage_core.NEAREST_CHUNK,
                        damage_core.NEAREST_CUBE,
                        damage_core.NEAREST_FEW,
                    ) = setting
                    fresh = damage.Grid(pts, list(range(len(pts))), cell=cell)
                    assert fresh.nearest_many(qs, k) == want, (scene, k, setting)
    finally:
        damage_core.NEAREST_RINGS, damage_core.NEAREST_CHUNK, damage_core.NEAREST_CUBE, damage_core.NEAREST_FEW = saved
    assert damage.Grid([], []).nearest_many([(0.0, 0.0, 0.0)]) == [[]]
    assert damage.Grid([(0.0, 0.0, 0.0)], [0]).nearest_many([]) == []


def test_nearest_many_on_exact_ring_distances():
    """Points exactly t * cell away along an axis (the stop test's <= decides),
    and a k-th and (k + 1)-th at the same distance from different positions."""
    saved = damage_core.NEAREST_FEW
    try:
        damage_core.NEAREST_FEW = 0
        cell = 0.08
        pts = [(t * cell, 0.0, 0.0) for t in range(-6, 7)] + [(0.0, t * cell, 0.0) for t in range(-6, 7)]
        pts += [(0.0, 0.0, t * cell) for t in range(-6, 7)] + [(0.0, 0.0, 0.0)] * 3
        grid = damage.Grid(pts, list(range(len(pts))), cell=cell)
        qs = [(0.0, 0.0, 0.0), (cell / 2, 0.0, 0.0), (1e-17, 0.0, 0.0), (0.0, -cell, 0.0), (3 * cell, 3 * cell, 0.0)]
        for k in (1, 3, 4, 6, 7, 16):
            assert (
                grid.nearest_many(qs, k)
                == [grid.nearest(q, k) for q in qs]
                == [_nearest_reference(grid, q, k) for q in qs]
            )
    finally:
        damage_core.NEAREST_FEW = saved


# --- Uv1Field.lookup --------------------------------------------------------------------


def _lookup_reference(field: damage.Uv1Field, q, pair, material, local, any_panel=False, normal=None, chart=None):
    """The original Uv1Field.lookup (Grid.nearest is tested against the ring search above)."""
    keys = (
        ([("chart", chart)] if chart is not None else [])
        + ([] if any_panel else [("pm", pair, material), ("pc", pair, local)])
        + [("m", material), ("c", local), ("all",), ("tiled",)]
    )
    for key in keys:
        grid = field.groups.get(key)
        if grid is None:
            continue
        best = None
        for _, n in grid.nearest(q, 16):
            t = field.tris[grid.values[n]]
            d, bary = damage.closest_on_triangle(q, *t[0])
            score = math.sqrt(d) + (damage.FACING_WEIGHT * (1 - damage._dot(normal, t[5])) if normal else 0.0)
            if best is None or score < best[0]:
                best = (score, bary, t[1], field.chart[grid.values[n]])
        if best is not None:
            bary, uvs = best[1], best[2]
            return (
                (sum(bary[k] * uvs[k][0] for k in range(3)), sum(bary[k] * uvs[k][1] for k in range(3))),
                best[3],
            )
    return None


PAIRS = [(0, 0), (1, 2), (3, 4), (5, 6)]
MATERIALS = [b"m0", b"m1", b"m2"]


def _uv1_scene(rng: random.Random) -> damage.Uv1Field:
    """Host UV1 triangles: clusters and a sparse spread over panels and materials,
    charts joined through shared corners, exact copies (equal scores, decided by
    the nearest order), coplanar neighbours, degenerate and tiled UVs."""
    tris = []
    for _ in range(rng.choice([3, 60, 400, 1200])):
        c = rng.choice([(0.5, 0.2, -0.3), (-0.6, 0.1, 0.4)]) if rng.random() < 0.6 else (0, 0, 0)
        spread = 0.15 if c != (0, 0, 0) else 0.9
        a = tuple(c[i] + rng.uniform(-spread, spread) for i in range(3))
        size = 0.3 if rng.random() < 0.05 else 0.04
        corners = [a] + [tuple(a[i] + rng.uniform(-size, size) for i in range(3)) for _ in range(2)]
        if tris and rng.random() < 0.3:  # shares a corner with an earlier triangle (one chart)
            corners[0] = rng.choice(tris)[0][rng.randrange(3)]
        corners = tuple(corners)
        normal = damage._norm(damage._cross(damage._sub(corners[1], corners[0]), damage._sub(corners[2], corners[0])))
        if normal is None:
            continue
        kind = rng.random()
        if kind < 0.05:  # degenerate UV
            u0 = (rng.random(), rng.random())
            uvs = (u0, u0, (u0[0] + 0.001, u0[1]))
        elif kind < 0.1:  # tiled
            uvs = tuple((rng.uniform(-4, 5), rng.uniform(-4, 5)) for _ in range(3))
        else:
            uvs = tuple((rng.random(), rng.random()) for _ in range(3))
        pair, material = rng.choice(PAIRS), rng.choice(MATERIALS)
        tris.append((corners, uvs, pair, material, material == b"m0", normal))
        if rng.random() < 0.1:  # a copy on another panel
            tris.append((corners, uvs, rng.choice(PAIRS), material, material == b"m0", normal))
        if rng.random() < 0.05:  # a coplanar neighbour across an edge
            far = tuple(corners[1][i] + corners[2][i] - corners[0][i] for i in range(3))
            tris.append(((corners[2], corners[1], far), uvs, pair, material, material == b"m0", normal))
    return damage.Uv1Field(tris, damage.Box((-1, -1, -1), (1, 1, 1)))


def _uv1_items(rng: random.Random, field: damage.Uv1Field, count: int) -> list:
    items = []
    charts = sorted(set(field.chart))
    for _ in range(count):
        kind = rng.random()
        if kind < 0.3 and field.tris:
            pts = rng.choice(field.tris)[0]
            q = rng.choice(pts) if rng.random() < 0.5 else tuple(sum(p[a] for p in pts) / 3 for a in range(3))
        elif kind < 0.4:
            q = tuple(rng.randint(-15, 15) * 0.06 for _ in range(3))
        else:
            q = tuple(rng.uniform(-1.3, 1.3) for _ in range(3))
        normal = damage._norm(tuple(rng.uniform(-1, 1) for _ in range(3))) if rng.random() < 0.8 else None
        chart = rng.choice(charts + [-1]) if charts and rng.random() < 0.2 else None
        pair = rng.choice(PAIRS + [(9, 9)])
        material = rng.choice(MATERIALS + [b"none"])
        items.append((q, pair, material, rng.random() < 0.5, rng.random() < 0.2, normal, chart))
    return items


def test_lookup_many_matches_lookup():
    rng = random.Random(43)
    saved = damage_core.NEAREST_FEW
    try:
        for scene in range(8):
            field = _uv1_scene(rng)
            items = _uv1_items(rng, field, 200)
            want = [field.lookup(*item) for item in items]
            assert want == [_lookup_reference(field, *item) for item in items]
            for few in (32, 0):
                damage_core.NEAREST_FEW = few
                fresh = damage.Uv1Field(field.tris, field.box)
                assert fresh.lookup_many(items) == want, (scene, few)
    finally:
        damage_core.NEAREST_FEW = saved
    assert damage.Uv1Field([], damage.Box((-1, -1, -1), (1, 1, 1))).lookup_many(items[:3]) == [None] * 3


def test_lookup_many_equal_scores_go_by_nearest_order():
    """Two copies of a triangle with different UVs: the same score, and the one
    nearest's order has first wins (lookup keeps a best only on a lower score)."""
    corners = ((0.0, 0.0, 0.0), (0.1, 0.0, 0.0), (0.0, 0.1, 0.0))
    up = (0.0, 0.0, 1.0)
    tris = [
        (corners, ((0.1, 0.1), (0.2, 0.1), (0.1, 0.2)), (1, 2), b"m1", False, up),
        (corners, ((0.6, 0.6), (0.7, 0.6), (0.6, 0.7)), (1, 2), b"m1", False, up),
    ]
    field = damage.Uv1Field(tris, damage.Box((-1, -1, -1), (1, 1, 1)))
    items = [((0.02, 0.03, z), (1, 2), b"m1", False, False, up, None) for z in (0.0, 0.05, -0.2)] * 12
    want = [_lookup_reference(field, *item) for item in items]
    assert all(w[0][0] < 0.5 for w in want)  # the first copy's UVs
    assert field.lookup_many(items) == want


def test_lookup_many_near_equal_centroid_distances_order():
    """Batched lookup_many matches scalar lookup when >= 32 queries hit equal
    surface scores and near-equal centroid distances within the top 16."""
    import numpy as np

    up = (0.0, 0.0, 1.0)
    # Two triangles that overlap at query point q (both distance 0 -> equal score),
    # with centroids at nearly equal distances from q where ||p||^2 + ||q||^2 - 2 p.q
    # loses precision vs math.dist unless inner ties are re-sorted with math.dist.
    q0 = (0.5, 0.5, 0.0)
    eps = 1e-13
    # Triangle A covers q0; centroid at (0.5 + 0.1, 0.5 + 0.0, 0.0)
    t_a = ((0.4, 0.4, 0.0), (0.8, 0.4, 0.0), (0.6, 0.7, 0.0))
    # Triangle B covers q0; centroid very slightly closer in math.dist than A
    # Shift vertices equally so centroid is shifted by -eps along x from A's centroid.
    ca = tuple(sum(p[i] for p in t_a) / 3 for i in range(3))
    dx = ca[0] - q0[0]
    dy = ca[1] - q0[1]
    # Rotate centroid slightly around q0 so distance differs by ~1e-14
    r = math.hypot(dx, dy)
    ang = math.atan2(dy, dx) + 0.3
    cb_near = (q0[0] + (r - eps) * math.cos(ang), q0[1] + (r - eps) * math.sin(ang), 0.0)
    cb_far = (q0[0] + (r + eps) * math.cos(ang), q0[1] + (r + eps) * math.sin(ang), 0.0)

    def tri_at_centroid(c):
        # Equilateral-ish large triangle containing q0 with exact centroid ~c
        return (
            (c[0] - 0.5, c[1] - 0.4, 0.0),
            (c[0] + 0.5, c[1] - 0.4, 0.0),
            (c[0], c[1] + 0.8, 0.0),
        )

    # Put t_far before t_near so a wrong tie order flips which UV chart wins.
    tris = [
        (tri_at_centroid(cb_far), ((0.1, 0.1), (0.2, 0.1), (0.1, 0.2)), (1, 2), b"m1", False, up),
        (tri_at_centroid(cb_near), ((0.8, 0.8), (0.9, 0.8), (0.8, 0.9)), (1, 2), b"m1", False, up),
    ]
    # Add 20 more triangles around q0 at similar distances so top-16 selection is active.
    rng = random.Random(101)
    for k in range(20):
        a = ang + 0.6 + k * 0.2
        rad = r + rng.choice((-2 * eps, -eps, 0.0, eps, 2 * eps, 0.05))
        c = (q0[0] + rad * math.cos(a), q0[1] + rad * math.sin(a), 0.0)
        u = 0.02 * (k + 2)
        tris.append((tri_at_centroid(c), ((u, u), (u + 0.01, u), (u, u + 0.01)), (1, 2), b"m1", False, up))

    field = damage.Uv1Field(tris, damage.Box((-2, -2, -2), (2, 2, 2)))
    # 40 queries (>= NEAREST_FEW = 32) around q0 to trigger both batched paths.
    items = [
        ((q0[0] + (i % 5 - 2) * 1e-14, q0[1] + (i // 5 - 4) * 1e-14, 0.0), (1, 2), b"m1", False, False, up, None)
        for i in range(40)
    ]
    want = [_lookup_reference(field, *item) for item in items]
    assert field.lookup_many(items) == want
    # Also test the cell-grid batched path (force direct limit below len(tris)).
    saved_chunk = damage_core.NEAREST_CHUNK
    try:
        damage_core.NEAREST_CHUNK = 50
        pts = field.groups[("pm", (1, 2), b"m1")].points
        assert len(pts) == len(tris)
        # Verify nearest_arrays matches Grid.nearest element-by-element on all 40 queries.
        grid = field.groups[("pm", (1, 2), b"m1")]
        qs = [it[0] for it in items]
        dists, idxs, counts = grid.nearest_arrays(np.asarray(qs, dtype=np.float64), 16)
        off = 0
        for row_i, q in enumerate(qs):
            ref = grid.nearest(q, 16)
            cnt = int(counts[row_i])
            assert cnt == len(ref)
            assert [int(x) for x in idxs[off : off + cnt]] == [n for _, n in ref]
            assert all(float(dists[off + j]) == ref[j][0] for j in range(cnt))
            off += cnt
    finally:
        damage_core.NEAREST_CHUNK = saved_chunk


def test_write_normal_deltas_degenerate_and_cancellation():
    """_write_normal_deltas matches per-triangle Python accumulation on degenerate
    triangles and cancellation-sensitive face normals."""
    from dsfforza.convert.damage import plan as dp

    def ref_write(buf, stride, o5, base_vertex, idx, verts, pos, dmg):
        n0 = {v: [0.0, 0.0, 0.0] for v in verts}
        n1 = {v: [0.0, 0.0, 0.0] for v in verts}
        for t in range(0, len(idx) - 2, 3):
            a, b, c = base_vertex + idx[t], base_vertex + idx[t + 1], base_vertex + idx[t + 2]
            f0 = damage._cross(damage._sub(pos[b], pos[a]), damage._sub(pos[c], pos[a]))
            f1 = damage._cross(damage._sub(dmg[b], dmg[a]), damage._sub(dmg[c], dmg[a]))
            for v in (a, b, c):
                for k in range(3):
                    n0[v][k] += f0[k]
                    n1[v][k] += f1[k]
        for v in verts:
            at = v * stride
            d0, d1 = damage_core.normal_delta(buf[at + o5], buf[at + o5 + 1], damage._norm(n0[v]), damage._norm(n1[v]))
            buf[at + o5 + 2] = d0
            buf[at + o5 + 3] = d1

    stride, o5 = 32, 16
    # Vertex 0 is shared by: a degenerate triangle (0,1,2), a huge +z face (0,3,4),
    # an equal-and-opposite huge -z face (0,4,3), and a tiny +x face (0,5,6).
    pos = {
        0: (0.0, 0.0, 0.0),
        1: (0.5, 0.0, 0.0),
        2: (1.0, 0.0, 0.0),  # collinear with 0,1 -> degenerate
        3: (1000.0, 0.0, 0.0),
        4: (0.0, 1000.0, 0.0),
        5: (0.0, 1e-6, 0.0),
        6: (0.0, 0.0, 1e-6),
        7: (0.1, 0.2, 0.3),  # intact non-degenerate, crushed degenerate
        8: (0.2, 0.2, 0.3),
        9: (0.1, 0.3, 0.3),
    }
    dmg = dict(pos)
    dmg[5] = (0.0, 1e-6, 1e-6)
    dmg[6] = (1e-6, 0.0, 0.0)
    dmg[8] = dmg[7]  # collapses tri (7,8,9) when crushed
    dmg[9] = dmg[7]
    verts = sorted(pos)
    idx = [0, 1, 2, 0, 3, 4, 0, 4, 3, 0, 5, 6, 7, 8, 9]

    buf_got = bytearray(len(verts) * stride)
    for v in verts:
        buf_got[v * stride + o5] = (v * 37 + 40) % 256
        buf_got[v * stride + o5 + 1] = (v * 53 + 90) % 256
    buf_want = bytearray(buf_got)
    dp._write_normal_deltas(buf_got, stride, o5, 0, idx, verts, pos, dmg)
    ref_write(buf_want, stride, o5, 0, idx, verts, pos, dmg)
    assert buf_got == buf_want


def test_damage_plan_retry_cache_reports_and_box_namespace():
    """Shared host_cache preserves islands_merged and host_border_motion diagnostics
    on retry cache hits, and namespaces _disp_cache/_uv1_cache by forza_box."""
    rng = random.Random(71)
    f = _host_field(rng)
    f.uv1 = _uv1_scene(rng)
    f.local = {b"m0"}
    f2d = SimpleNamespace(SHARED={}, SHARED_EXTERIOR={}, PAINT=b"m1")

    host_cache: dict = {}

    def make_plan(box: damage.Box):
        p = _plan(f2d)
        p.forza_box = box
        p.full_field = f
        p._host_cache = host_cache
        p._assign = {}
        p._members = {}
        p.swinging = set()
        p.report = {"panels": {}}
        p._motion = host_cache.setdefault("_dmg_motion", {})
        box_ns = (p.forza_box.lo, p.forza_box.hi)
        p._disp_cache = host_cache.setdefault(("_dmg_disp_cache", box_ns, p.opts.k), {})
        p._uv1_cache = host_cache.setdefault(("_dmg_uv1_cache", box_ns), {})
        return p

    box_a = damage.Box((-1.0, -0.5, -2.0), (1.0, 0.8, 2.0))
    box_b = damage.Box((-1.2, -0.5, -2.5), (1.2, 0.9, 2.5))
    p1 = make_plan(box_a)
    secs = [SimpleNamespace(name="body")]
    p1.report["islands_merged"] = {"1": {"body": 3}}
    p1.report["shut_line_parts"] = {"door_lf": 1}
    p1.report["door_tears_m"] = {"1": [0.02]}
    p1._assign_cache_put(secs, 1, {(1, 0): (0, 0)}, {(0, 0): {1}}, {"body": 1})
    m1 = p1._border_motion(f)
    assert "host_border_motion" in p1.report
    d1 = p1._disp(f, (0, 0), (0.2, 0.1, 0.3))
    u1 = p1._uv1(f, (0.2, 0.1, 0.3), (0, 0), b"m1")

    # Retry with same box restores diagnostics from cache.
    p2 = make_plan(box_a)
    assert p2._assign_cache_get(secs, 1) == {(1, 0): (0, 0)}
    assert p2.report["islands_merged"]["1"] == {"body": 3}
    assert p2.report["shut_line_parts"] == {"door_lf": 1}
    assert p2.report["door_tears_m"]["1"] == [0.02]
    assert p2._border_motion(f) == m1
    assert p2.report["host_border_motion"] == p1.report["host_border_motion"]

    # Retry with a different forza_box uses separate disp/uv1 caches and matches a fresh plan.
    p3 = make_plan(box_b)
    assert p3._disp_cache is not p1._disp_cache
    assert p3._uv1_cache is not p1._uv1_cache
    fresh_b = _plan(f2d)
    fresh_b.forza_box = box_b
    assert p3._disp(f, (0, 0), (0.2, 0.1, 0.3)) == fresh_b._disp(f, (0, 0), (0.2, 0.1, 0.3))
    assert p3._uv1(f, (0.2, 0.1, 0.3), (0, 0), b"m1") == fresh_b._uv1(f, (0.2, 0.1, 0.3), (0, 0), b"m1")
    assert p3._disp(f, (0, 0), (0.2, 0.1, 0.3)) != d1 or u1 is not None


# --- DamagePlan._disp, _uv1 -------------------------------------------------------------


def _disp_reference(plan, f: damage.HostField, pair, p) -> tuple:
    """The original DamagePlan._disp."""
    scale = f.box.scale_to(plan.forza_box)
    src, flip = plan._source(f, pair)
    grid = f.by_pair[src] if src is not None else f.all_grid
    q = plan._forza_norm(p)
    hits = grid.nearest((-q[0], q[1], q[2]) if flip else q, plan.opts.k)
    wsum, d = 0.0, [0.0, 0.0, 0.0]
    for dist, n in hits:
        w = 1.0 / (dist + 0.02) ** 2
        disp = f.disp[grid.values[n]]
        if flip:
            disp = (-disp[0], disp[1], disp[2])
        for a in range(3):
            d[a] += w * disp[a]
        wsum += w
    return tuple(d[a] / wsum * scale[a] for a in range(3)) if wsum else (0.0, 0.0, 0.0)


def _plan(f2d=None):
    plan = object.__new__(damage.DamagePlan)
    plan.opts = damage.DamageOptions()
    plan.forza_box = damage.Box((-1.1, -0.7, -2.3), (1.0, 0.8, 2.2))
    plan.f2d = f2d
    # Doors 31 (-x) and 32 (+x): the +x door has a record but no host vertices, so
    # it borrows the -x door's, mirrored.
    plan.panels = {
        (0, 0): damage.Panel((0, 0), [], 0, 38),
        (1, 2): damage.Panel((1, 2), [], 1, 31),
        (3, 4): damage.Panel((3, 4), [], 2, 32),
        (5, 6): damage.Panel((5, 6), [], 3, 4),
    }
    return plan


def _host_field(rng: random.Random) -> damage.HostField:
    points, disp, pairs = [], [], []
    for _ in range(rng.choice([30, 400, 2000])):
        c = rng.choice([(0.5, 0.2, -0.3), (-0.6, 0.1, 0.4), (0.0, 0.0, 0.0)])
        p = tuple(c[a] + rng.gauss(0, 0.3) for a in range(3))
        for _ in range(rng.choice([1, 1, 2, 3])):  # split vertices: copies of a position
            points.append(p)
            disp.append(tuple(rng.gauss(0, 0.05) for _ in range(3)))
            pairs.append(rng.choice([(0, 0), (1, 2), (5, 6)]))
    f = damage.HostField(points, disp, pairs, damage.Box.of(points))
    groups = {}
    for n, pair in enumerate(pairs):
        groups.setdefault(pair, []).append(n)
    for pair, ns in groups.items():
        f.by_pair[pair] = damage.Grid([f.normalise(points[n]) for n in ns], ns)
    f.all_grid = damage.Grid([f.normalise(p) for p in points], list(range(len(points))))
    return f


def test_disp_prefetch_matches_disp():
    rng = random.Random(47)
    for _ in range(4):
        f = _host_field(rng)
        plan = _plan()
        keys = []
        for _ in range(300):
            p = rng.choice(f.points) if rng.random() < 0.3 else tuple(rng.uniform(-1.5, 1.5) for _ in range(3))
            keys.append((rng.choice([(0, 0), (1, 2), (3, 4), (5, 6), (7, 8)]), p))
        keys += keys[:20]  # asked twice
        plan._disp_prefetch(f, keys)
        cache = dict(plan._disp_cache)
        fid = damage.plan._field_token(f)
        assert len(cache) == len({(fid, pair, p) for pair, p in keys})
        fresh = _plan()
        for pair, p in keys:
            want = _disp_reference(fresh, f, pair, p)
            assert cache[(fid, pair, p)] == want == fresh._disp(f, pair, p)


def test_uv1_prefetch_matches_uv1():
    rng = random.Random(53)
    field = _uv1_scene(rng)
    f = damage.HostField([], [], [], damage.Box((-1, -1, -1), (1, 1, 1)), uv1=field, local={b"m0"})
    f2d = SimpleNamespace(SHARED={"a": b"m1"}, SHARED_EXTERIOR={}, PAINT=b"m1")
    items = [
        (q, pair, material, any_panel, normal, chart)
        for q, pair, material, _, any_panel, normal, chart in _uv1_items(rng, field, 300)
    ]
    plan = _plan(f2d)
    plan._forza_norm = lambda p: tuple(x * 0.9 for x in p)
    plan._uv1_prefetch(f, items + items[:10])
    cache = dict(plan._uv1_cache)
    fid = damage.plan._field_token(f)
    fresh = _plan(f2d)
    fresh._forza_norm = plan._forza_norm
    for p, pair, material, any_panel, normal, chart in items:
        want = _lookup_reference(
            field, fresh._forza_norm(p), pair, material, fresh._is_local(f, material), any_panel, normal, chart
        )
        got = cache[(fid, pair, material, p, any_panel, normal, chart)]
        assert got == want == fresh._uv1(f, p, pair, material, any_panel, normal, chart)


# --- zone_maps, zone_vote --------------------------------------------------------------


def _zone_maps_reference(body, place, lods, zones=damage.EXPOSED_ZONES) -> dict:
    """The original zone_maps: every sample of every triangle, one at a time."""
    maps = {}
    for kind, is_panel, axis, sign, which, _ in zones:
        across = [a for a in range(3) if a != axis]
        pick = max if which == "inner" else min
        secs = [s for s in body if is_panel(s.name.lower())]
        for lod in lods:
            cells: dict = {}
            for s in secs:
                for sub in s.subsections:
                    if sub.lod != lod:
                        continue
                    pool = s.vertices_for(sub)
                    for t in sub.triangles():
                        for p in damage._tri_samples([place.point(pool[i].position) for i in t], damage.BAY_CELL / 2):
                            key = (
                                math.floor(p[across[0]] / damage.BAY_CELL),
                                math.floor(p[across[1]] / damage.BAY_CELL),
                            )
                            d = sign * p[axis]
                            old = cells.get(key)
                            cells[key] = d if old is None else pick(old, d)
            if cells:
                maps[(lod, kind)] = cells
    return maps


def _zone_vote_reference(maps, lod, pts, zones=damage.EXPOSED_ZONES):
    """The original zone_vote and zone_of."""

    def zone_of(c):
        for kind, _, axis, sign, which, reach in zones:
            cells = maps.get((lod, kind))
            if not cells:
                continue
            across = [a for a in range(3) if a != axis]
            d0 = cells.get((math.floor(c[across[0]] / damage.BAY_CELL), math.floor(c[across[1]] / damage.BAY_CELL)))
            if d0 is None:
                continue
            d = sign * c[axis] - d0
            if d > (damage.BAY_CLEARANCE if which == "inner" else damage.BUMPER_CLEARANCE) and (
                reach is None or d < reach
            ):
                return kind
        return None

    c = tuple(sum(p[k] for p in pts) / 3 for k in range(3))
    samples = [c] + list(damage._tri_samples(pts, damage.ZONE_STEP))
    votes = Counter(zone_of(q) for q in samples)
    votes.pop(None, None)
    if not votes:
        return None
    kind, n = votes.most_common(1)[0]
    return kind if n >= damage.ZONE_SHARE * len(samples) else None


class _Sub:
    def __init__(self, lod, tris):
        self.lod, self.tris = lod, tris

    def triangles(self):
        return list(self.tris)


class _Section:
    def __init__(self, name, subs, pool):
        self.name, self.subsections, self.pool = name, subs, pool

    def vertices_for(self, _sub):
        return self.pool


def _panel_body(rng: random.Random):
    """Bonnet, boot lid and bumpers over a car-sized box (placed space: +y up,
    +z front), in two LODs, with triangles of every sample count up to the cap
    of 40, degenerate ones, copies (equal extremes), points on cell boundaries
    and at a zero coordinate of either sign."""
    body = []
    for name, centre in (
        ("hood", (0.0, 0.8, 1.2)),
        ("trunk_lid", (0.0, 0.85, -1.6)),
        ("bumperF", (0.0, 0.4, 2.1)),
        ("bumperR", (0.0, 0.4, -2.2)),
        ("door_lf", (0.8, 0.6, 0.0)),
    ):
        pool, subs = [], []
        for lod in (1, 2):
            tris = []
            for _ in range(rng.choice([5, 40, 150])):
                size = rng.choice([0.01, 0.05, 0.3, 2.5])
                a = tuple(centre[i] + rng.uniform(-0.6, 0.6) for i in range(3))
                corners = [a] + [tuple(a[i] + rng.uniform(-size, size) for i in range(3)) for _ in range(2)]
                kind = rng.random()
                if kind < 0.1:
                    corners = [tuple(round(x / damage.BAY_CELL) * damage.BAY_CELL for x in p) for p in corners]
                elif kind < 0.15:
                    corners = [corners[0]] * 3
                elif kind < 0.2:
                    corners = [(rng.choice([0.0, -0.0]), p[1], rng.choice([0.0, -0.0, p[2]])) for p in corners]
                base = len(pool)
                pool += [SimpleNamespace(position=p) for p in corners]
                tris.append((base, base + 1, base + 2))
                if rng.random() < 0.1:
                    tris.append((base, base + 1, base + 2))
            subs.append(_Sub(lod, tris))
        body.append(_Section(name, subs, pool))
    # A bonnet piece flat at y = 0 (corners of either sign of zero) away from the
    # rest: its cells' innermost value is a zero, the first one met.
    pool, subs = [], []
    for lod in (1, 2):
        tris = []
        for _ in range(30):
            a = (3.0 + rng.uniform(-0.3, 0.3), 0.0, rng.uniform(-0.3, 0.3))
            corners = [(a[0] + rng.uniform(-0.1, 0.1), rng.choice([0.0, -0.0]), a[2] + rng.uniform(-0.1, 0.1))]
            corners += [(c[0] + 0.05, rng.choice([0.0, -0.0]), c[2]) for c in corners]
            corners += [(corners[0][0], rng.choice([0.0, -0.0]), corners[0][2] + 0.05)]
            base = len(pool)
            pool += [SimpleNamespace(position=p) for p in corners]
            tris.append((base, base + 1, base + 2))
        subs.append(_Sub(lod, tris))
    body.append(_Section("hood_flat", subs, pool))
    return body


def _same(a: dict, b: dict) -> bool:
    """Equal maps, with each value's float bits (the sign of zero too)."""
    return a.keys() == b.keys() and all(
        a[k].keys() == b[k].keys() and all(struct.pack("<d", a[k][c]) == struct.pack("<d", b[k][c]) for c in a[k])
        for k in a
    )


def test_zone_maps_match_the_sample_loop():
    rng = random.Random(59)
    place = SimpleNamespace(point=lambda p: p)
    for _ in range(4):
        body = _panel_body(rng)
        for engine in (None, "rear"):
            zones = damage.exposed_zones(engine)
            want = _zone_maps_reference(body, place, [1, 2], zones)
            assert want and _same(damage.zone_maps(body, place, [1, 2], zones), want)
            zeros = {math.copysign(1, v) for cells in want.values() for v in cells.values() if v == 0}
            assert zeros == {1.0, -1.0}  # both signs of zero are kept values


def test_zone_votes_match_zone_vote():
    rng = random.Random(61)
    place = SimpleNamespace(point=lambda p: p)
    for _ in range(3):
        body = _panel_body(rng)
        zones = damage.exposed_zones(rng.choice([None, "mid"]))
        maps = _zone_maps_reference(body, place, [1, 2], zones)
        tris = []
        for _ in range(300):  # trims around and under the panels
            c = rng.choice([(0.0, 0.6, 1.2), (0.0, 0.6, -1.6), (0.0, 0.3, 1.9), (0.0, 0.3, -2.0), (0.0, 0.0, 0.0)])
            size = rng.choice([0.02, 0.1, 0.5, 1.5])
            a = tuple(c[i] + rng.uniform(-0.7, 0.7) for i in range(3))
            pts = [a] + [tuple(a[i] + rng.uniform(-size, size) for i in range(3)) for _ in range(2)]
            if rng.random() < 0.1:
                pts = [tuple(round(x / damage.BAY_CELL) * damage.BAY_CELL for x in p) for p in pts]
            elif rng.random() < 0.05:  # zeros of either sign (the centroid's sum starts at 0)
                pts = [tuple(rng.choice([0.0, -0.0]) if k != 1 else p[k] for k in range(3)) for p in pts]
            tris.append(pts)
        # The samples, bit for bit (the centroid's sum order and sign of zero too),
        # and each sample's zone.
        got, total = damage._vote_samples(tris)
        want = [
            q
            for pts in tris
            for q in [tuple(sum(p[k] for p in pts) / 3 for k in range(3)), *damage._tri_samples(pts, damage.ZONE_STEP)]
        ]
        assert total.tolist() == [1 + len(list(damage._tri_samples(pts, damage.ZONE_STEP))) for pts in tris]
        assert got.tobytes() == struct.pack(f"<{3 * len(want)}d", *(x for q in want for x in q))
        for lod in (1, 2):
            names = [damage.zone_of(maps, lod, q, zones) for q in want]
            assert [zones[z][0] if z >= 0 else None for z in damage._zones_at(maps, lod, got, zones)] == names
        for lod in (1, 2, 3):
            want = [_zone_vote_reference(maps, lod, pts, zones) for pts in tris]
            assert want == [damage.zone_vote(maps, lod, pts, zones) for pts in tris]
            assert damage.zone_votes(maps, lod, tris, zones) == want
            assert sum(w is not None for w in want) > (10 if lod < 3 else -1)
    assert damage.zone_votes({}, 1, []) == []


def test_zones_at_on_exact_thresholds():
    """Points whose depth behind a map cell is exactly a zone's clearance or reach
    (zone_of's strict > and <), a float step either side, and on cell borders."""
    rng = random.Random(67)
    zones = damage.exposed_zones()
    maps, pts, exact = {}, [], 0
    for z, (kind, _, axis, sign, which, reach) in enumerate(zones):
        across = [a for a in range(3) if a != axis]
        cells = maps.setdefault((1, kind), {})
        clearance = damage.BAY_CLEARANCE if which == "inner" else damage.BUMPER_CLEARANCE
        for _ in range(60):
            key = (rng.randint(-20, 20) + 100 * z, rng.randint(-20, 20))
            d0 = cells.setdefault(key, rng.uniform(-2, 2))
            for edge in [clearance] + ([reach] if reach is not None else []):
                c = sign * (edge + d0)
                exact += sign * c - d0 == edge
                for v in (c, math.nextafter(c, math.inf), math.nextafter(c, -math.inf)):
                    p = [0.0, 0.0, 0.0]
                    p[axis] = v
                    for a, k in zip(across, key, strict=True):
                        p[a] = (k + rng.choice([0.0, 0.5, 1.0])) * damage.BAY_CELL
                    pts.append(tuple(p))
    import numpy as np

    got = damage._zones_at(maps, 1, np.array(pts), zones)
    want = [damage.zone_of(maps, 1, p, zones) for p in pts]
    assert [zones[z][0] if z >= 0 else None for z in got] == want
    assert {None, *(z[0] for z in zones)} == set(want) and exact > 30


def test_repartition_nearest_labels_skips_door_unaffected_bit_exact():
    """Pass-2 _repartition_nearest_labels skips re-queries outside removed pairs' expanded
    7-cell bbox while matching a full Pass-2 recompute bit-for-bit."""
    import numpy as np

    rng = np.random.default_rng(73)
    # Build host triangles: chassis (0,0) across the car, front/rear bumpers (0,2)/(0,3) at +/-z,
    # and a left door (1,1) strictly in the mid-z band (-0.25..0.25) on -x.
    host_tris = []
    up = (0.0, 1.0, 0.0)
    for z_c, x_c, pair in (
        (-0.9, 0.0, (0, 3)),
        (-0.85, 0.2, (0, 3)),
        (-0.85, -0.2, (0, 3)),
        (0.9, 0.0, (0, 2)),
        (0.85, 0.2, (0, 2)),
        (0.85, -0.2, (0, 2)),
        (0.0, 0.0, (0, 0)),
        (0.1, 0.4, (0, 0)),
        (-0.1, 0.4, (0, 0)),
        (0.0, -0.7, (1, 1)),
        (0.1, -0.7, (1, 1)),
        (-0.1, -0.7, (1, 1)),
    ):
        for _ in range(4):
            a = (x_c + float(rng.uniform(-0.04, 0.04)), 0.0, z_c + float(rng.uniform(-0.04, 0.04)))
            b = (a[0] + 0.05, 0.0, a[2])
            c = (a[0], 0.0, a[2] + 0.05)
            host_tris.append(((a, b, c), pair, up, True))

    f = damage.HostField([], [], [], damage.Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0)), tris=host_tris)
    plan = _plan()
    plan.forza_box = damage.Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
    plan._grids = {}

    # 3 subsections: sub 100 (far rear, unaffected), sub 200 (skipped door), sub 300 (mid + far front)
    c1 = np.column_stack((rng.uniform(-0.3, 0.3, 40), np.zeros(40), rng.uniform(-0.95, -0.82, 40)))
    c2 = np.column_stack((rng.uniform(-0.8, -0.6, 20), np.zeros(20), rng.uniform(-0.15, 0.15, 20)))
    c3 = np.vstack(
        (
            np.column_stack((rng.uniform(-0.8, 0.4, 30), np.zeros(30), rng.uniform(-0.2, 0.2, 30))),
            np.column_stack((rng.uniform(-0.3, 0.3, 40), np.zeros(40), rng.uniform(0.82, 0.95, 40))),
        )
    )
    cents_p1 = np.vstack((c1, c2, c3))
    nrms_p1 = np.tile(np.array([0.0, 1.0, 0.0]), (len(cents_p1), 1))
    good_p1 = np.ones(len(cents_p1), dtype=bool)
    paint_p1 = np.ones(len(cents_p1), dtype=bool)
    allowed_1 = {(0, 0), (0, 2), (0, 3), (1, 1)}
    allowed_2 = {(0, 0), (0, 2), (0, 3)}
    p1_raw = plan._nearest_pairs_arrays(cents_p1, allowed_1, f, nrms_p1, good_p1, paint_p1)
    pass1 = (allowed_1, [(100, len(c1)), (200, len(c2)), (300, len(c3))], p1_raw)

    # Pass 2 keeps sub 100 and sub 300 (drops DoorSection sub 200).
    cents_p2 = np.vstack((c1, c3))
    nrms_p2 = np.tile(np.array([0.0, 1.0, 0.0]), (len(cents_p2), 1))
    good_p2 = np.ones(len(cents_p2), dtype=bool)
    paint_p2 = np.ones(len(cents_p2), dtype=bool)

    queried_counts = []
    orig_nearest = plan._nearest_pairs_arrays

    def counting_nearest(pts_arr, *args, **kwargs):
        queried_counts.append(len(pts_arr))
        return orig_nearest(pts_arr, *args, **kwargs)

    plan._nearest_pairs_arrays = counting_nearest
    got = plan._repartition_nearest_labels(
        pass1, [(100, len(c1)), (300, len(c3))], cents_p2, nrms_p2, good_p2, paint_p2, allowed_2, f
    )
    want = orig_nearest(cents_p2, allowed_2, f, nrms_p2, good_p2, paint_p2)
    assert got == want
    assert queried_counts and queried_counts[0] < len(cents_p2), f"expected skip, queried {queried_counts}"


def test_build_and_remap_host_free_field_array_native():
    """Array-native _build_host_free_field & _remap_host_free_field match tuple construction
    and pre-populate identical _tri_arrays / _tri_meta caches."""
    import numpy as np

    from dsfforza.convert.damage import plan_fields
    from dsfforza.convert.damage.uv import _tri_arrays
    from dsfforza.formats import upvh as upvh_mod

    body_box = damage.Box((-1.0, 0.0, -2.0), (1.0, 1.5, 2.0))
    panels = {
        (0, 0): damage.Panel((0, 0), [SimpleNamespace(index=0)], 0, 38),
        (1, 2): damage.Panel((1, 2), [SimpleNamespace(index=1)], 1, 31),
        (2, 3): damage.Panel((2, 3), [SimpleNamespace(index=2)], 2, 37),
    }
    rng = np.random.default_rng(79)
    door_tris = rng.uniform(-0.8, 0.8, (30, 3, 3))
    door_tris[5, 1] = door_tris[5, 0]  # degenerate triangle filtered out
    layout = SimpleNamespace(
        body_box=body_box,
        panels={
            38: body_box,
            31: damage.Box((-1.0, 0.2, -0.5), (-0.7, 1.1, 0.5)),
            37: damage.Box((-0.9, 0.1, 1.0), (0.9, 0.9, 2.0)),
        },
        panel_tris={31: door_tris},
        windscreen=None,
        rear_glass=None,
    )
    orig_parse = upvh_mod.parse
    try:
        upvh_mod.parse = lambda _data: SimpleNamespace(records=[])
        f = plan_fields._build_host_free_field(panels, layout, b"")
    finally:
        upvh_mod.parse = orig_parse

    assert len(f.tris) > 0
    assert bool(f.tris)
    # Materialised tuples match direct indexing and slicing.
    as_list = list(f.tris)
    assert f.tris[0] == as_list[0]
    assert f.tris[-1] == as_list[-1]
    assert f.tris[1:4] == as_list[1:4]

    # Pre-populated _tri_arrays and _tri_meta match fresh computation from plain tuples bit-for-bit.
    plain = damage.HostField(f.points, f.disp, f.pairs, f.box, f.by_pair, f.all_grid, None, set(), as_list)
    c_got, n_got, e_got = _tri_arrays(f)
    c_ref, n_ref, e_ref = _tri_arrays(plain)
    for a, b in zip((*c_got, *n_got, *e_got), (*c_ref, *n_ref, *e_ref), strict=True):
        np.testing.assert_array_equal(a, b)
    m_got = damage.DamagePlan._tri_meta(f)
    m_ref = damage.DamagePlan._tri_meta(plain)
    assert m_got[0] == m_ref[0] and m_got[1] == m_ref[1] and m_got[4] == m_ref[4]
    np.testing.assert_array_equal(m_got[2], m_ref[2])
    np.testing.assert_array_equal(m_got[3], m_ref[3])
    np.testing.assert_array_equal(m_got[5], m_ref[5])

    # Remap preserves exact remapped pairs and pre-populated arrays.
    moved = np.tile(np.arange(256, dtype=np.uint8), (2, 1))
    moved[0, 1], moved[1, 2] = 7, 9
    remapped = plan_fields._remap_host_free_field(f, moved)
    assert remapped.tris[0][1] == (0, 0)
    assert {(t[1]) for t in remapped.tris} == {(0, 0), (7, 9), (2, 3)}
    assert "_tri_arrays" in remapped.__dict__ and "_tri_meta" in remapped.__dict__


def test_damage_votes_cell_boundary_division_parity():
    """Query cell quantization uses division (q / cell) matching Python _vote on IEEE-754
    boundaries where q * (1.0 / cell) rounds up to the next cell (e.g. nextafter(0.4, 0.0) / 0.08)."""
    import os

    import numpy as np

    from dsfforza import _accel
    from dsfforza.convert.damage.core import PANEL_FACING

    # Place pair (0, 1) at cell x=-3 (distance 7 cells from x-cell 4, but 8 cells from x-cell 5)
    # and pair (0, 2) at cell x=12 (distance 8 cells from x-cell 4, but 7 cells from x-cell 5),
    # so cell 4 vs cell 5 flips the assigned panel directly.
    cell = 0.08
    up = (0.0, 0.0, 1.0)
    tri_left = ((-3.0 * cell + 0.01, 0.01, 0.01), (-3.0 * cell + 0.03, 0.01, 0.01), (-3.0 * cell + 0.01, 0.03, 0.01))
    tri_right = ((12.0 * cell + 0.01, 0.01, 0.01), (12.0 * cell + 0.03, 0.01, 0.01), (12.0 * cell + 0.01, 0.03, 0.01))
    # Same layout on y and z axes so all 3 coordinate divisions are covered.
    tri_y_lo = ((0.01, -3.0 * cell + 0.01, 0.01), (0.03, -3.0 * cell + 0.01, 0.01), (0.01, -3.0 * cell + 0.03, 0.01))
    tri_y_hi = ((0.01, 12.0 * cell + 0.01, 0.01), (0.03, 12.0 * cell + 0.01, 0.01), (0.01, 12.0 * cell + 0.03, 0.01))
    tri_z_lo = ((0.01, 0.01, -3.0 * cell + 0.01), (0.03, 0.01, -3.0 * cell + 0.01), (0.01, 0.03, -3.0 * cell + 0.01))
    tri_z_hi = ((0.01, 0.01, 12.0 * cell + 0.01), (0.03, 0.01, 12.0 * cell + 0.01), (0.01, 0.03, 12.0 * cell + 0.01))

    host_tris = [
        (tri_left, (0, 1), up, False),
        (tri_right, (0, 2), up, False),
        (tri_y_lo, (0, 3), up, False),
        (tri_y_hi, (0, 4), up, False),
        (tri_z_lo, (0, 5), up, False),
        (tri_z_hi, (0, 6), up, False),
    ]
    f_mock = SimpleNamespace(tris=host_tris)
    plan = _plan()
    plan._grids = {}
    plan.forza_box = damage.Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
    index = plan._tri_index(f_mock, {(0, p) for p in range(1, 7)})

    edge = math.nextafter(0.4, 0.0)
    assert math.floor(edge / cell) == 4 and math.floor(edge * (1.0 / cell)) == 5
    q_pts = [
        (edge, 0.01, 0.01),
        (0.01, edge, 0.01),
        (0.01, 0.01, edge),
        (0.4, 0.01, 0.01),
    ]
    q_nrms = [up, up, up, up]

    want_oracle = [plan._vote(index, f_mock, p, n, None) for p, n in zip(q_pts, q_nrms, strict=True)]
    got_acc = plan._votes(index, f_mock, q_pts, q_nrms, None)
    assert got_acc == want_oracle

    prev = os.environ.get("DSFFORZA_NO_ACCEL")
    os.environ["DSFFORZA_NO_ACCEL"] = "1"
    try:
        got_py = plan._votes(index, f_mock, q_pts, q_nrms, None)
    finally:
        if prev is None:
            os.environ.pop("DSFFORZA_NO_ACCEL", None)
        else:
            os.environ["DSFFORZA_NO_ACCEL"] = prev
    assert got_acc == got_py

    if _accel.load() is not None:
        _, _, handle = plan._get_vote_accel_entry(index, f_mock)
        _, out_slow = _accel.damage_votes_query(
            handle,
            np.asarray(q_pts, dtype=np.float64),
            np.ones(len(q_pts), dtype=bool),
            np.asarray(q_nrms, dtype=np.float64),
            cell,
            PANEL_FACING,
            None,
        )
        assert not out_slow.any()
