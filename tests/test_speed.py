"""The fast (numpy, indexed) versions of the converter's hot loops give exactly
what the original pure-Python loops gave. Each reference below is the original
code, kept here only to compare against; the inputs are random scenes (a few
seconds in all).

uv run python tests/test_speed.py     # or every test: uv run python -m tests speed
"""

from __future__ import annotations

import math
import random

from dsfforza.convert import cockpit, damage
from dsfforza.convert.damage import plan as damage_plan
from dsfforza.formats import carbin

# --- damage.Grid.nearest ------------------------------------------------------------


def _nearest_reference(grid: damage.Grid, p, k: int):
    """The original ring-by-ring search over every cell of each ring."""
    if not grid.points:
        return []
    cx, cy, cz = grid._key(p)
    found = []
    r = 0
    while True:
        for dx in range(-r, r + 1):
            for dy in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    if max(abs(dx), abs(dy), abs(dz)) != r:
                        continue
                    for n in grid.cells.get((cx + dx, cy + dy, cz + dz), ()):
                        found.append((math.dist(p, grid.points[n]), n))
        if len(found) >= min(k, len(grid.points)) and sorted(found)[min(k, len(found)) - 1][0] <= r * grid.cell:
            break
        if len(found) == len(grid.points):
            break
        r += 1
    found.sort()
    return found[:k]


def test_grid_nearest_matches_the_ring_search():
    rng = random.Random(7)
    for _ in range(25):
        n = rng.choice([1, 2, 5, 17, 80, 300])
        cell = rng.choice([0.06, 0.08, 0.1])
        centres = [tuple(rng.uniform(-1, 1) for _ in range(3)) for _ in range(rng.randint(1, 4))]
        pts = []
        for _ in range(n):
            c, s = rng.choice(centres), rng.choice([0.01, 0.1, 0.4])
            pts.append(tuple(c[a] + rng.gauss(0, s) for a in range(3)))
        if rng.random() < 0.3:  # on cell boundaries, with equal distances
            pts = [tuple(round(x / cell) * cell for x in p) for p in pts]
        grid = damage.Grid(pts, list(range(n)), cell=cell)
        for _ in range(12):
            q = rng.choice(pts) if rng.random() < 0.2 else tuple(rng.uniform(-1.2, 1.2) for _ in range(3))
            k = rng.choice([1, 6, 16])
            assert grid.nearest(q, k) == _nearest_reference(grid, q, k)
    assert damage.Grid([], []).nearest((0.0, 0.0, 0.0)) == []


def test_closest_on_triangles_matches_closest_on_triangle():
    import numpy as np

    rng = random.Random(11)
    tris, points = [], []
    for _ in range(400):
        a = tuple(rng.uniform(-1, 1) for _ in range(3))
        kind = rng.random()
        if kind < 0.1:  # degenerate: a point, or a line
            b = a if rng.random() < 0.5 else tuple(a[i] + rng.uniform(-0.2, 0.2) for i in range(3))
            c = b
        else:
            b = tuple(a[i] + rng.uniform(-0.3, 0.3) for i in range(3))
            c = tuple(a[i] + rng.uniform(-0.3, 0.3) for i in range(3))
        tris.append((a, b, c))
        points.append(rng.choice([a, b, c]) if rng.random() < 0.1 else tuple(rng.uniform(-1.2, 1.2) for _ in range(3)))
    corners = np.array(tris, dtype=np.float64)
    for p in points[:60]:
        d, bary = damage.closest_on_triangles(p, corners)
        for n, t in enumerate(tris):
            want_d, want_bary = damage.closest_on_triangle(p, *t)
            assert d[n] == want_d and tuple(bary[n].tolist()) == want_bary


def _vote_reference(cells, cell, f, q, normal, reach=None):
    """The original DamagePlan._vote: every cell of each ring, one closest_on_triangle per triangle."""
    from collections import Counter

    key = tuple(int(math.floor(q[a] / cell)) for a in range(3))
    scored = []
    for r in range(8):
        seen = set()
        for dx in range(-r, r + 1):
            for dy in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    if max(abs(dx), abs(dy), abs(dz)) != r:
                        continue
                    seen.update(cells.get((key[0] + dx, key[1] + dy, key[2] + dz), ()))
        for n in seen:
            t = f.tris[n]
            d, _ = damage.closest_on_triangle(q, *t[0])
            scored.append(
                (math.sqrt(d) + (damage.PANEL_FACING * (1 - damage._dot(normal, t[2])) if normal else 0.0), t[1])
            )
        if len(scored) >= 3 and sorted(scored)[2][0] <= r * cell:
            break
    if reach is not None:
        scored = [sc for sc in scored if sc[0] <= reach]
    if not scored:
        return None
    votes = Counter()
    for score, pair in sorted(scored)[:3]:
        votes[pair] += 1.0 / (score + 0.005)
    return votes.most_common(1)[0][0]


def test_panel_vote_matches_the_ring_search():
    from collections import defaultdict

    rng = random.Random(23)
    tris = []
    for _ in range(900):  # dense patches and a sparse spread, four panels
        c = rng.choice([(0.5, 0.2, -0.3), (-0.6, 0.1, 0.4)]) if rng.random() < 0.7 else (0, 0, 0)
        spread = 0.08 if c != (0, 0, 0) else 0.9
        a = tuple(c[i] + rng.uniform(-spread, spread) for i in range(3))
        corners = (
            a,
            tuple(a[i] + rng.uniform(-0.05, 0.05) for i in range(3)),
            tuple(a[i] + rng.uniform(-0.05, 0.05) for i in range(3)),
        )
        normal = damage._norm(damage._cross(damage._sub(corners[1], corners[0]), damage._sub(corners[2], corners[0])))
        if normal is not None:
            tris.append((corners, rng.choice([(0, 0), (1, 2), (3, 4), (5, 6)]), normal, rng.random() < 0.5))
    f = damage.HostField([], [], [], damage.Box((-1, -1, -1), (1, 1, 1)), tris=tris)
    plan = object.__new__(damage.DamagePlan)
    plan._grids = {}
    plan._forza_norm = lambda p: p
    allowed = {(0, 0), (1, 2), (3, 4), (5, 6)}
    index = plan._tri_index(f, allowed)
    cells = defaultdict(list)
    for n, (pts, _, _, _) in enumerate(tris):
        lo = [int(math.floor(min(p[a] for p in pts) / 0.08)) for a in range(3)]
        hi = [int(math.floor(max(p[a] for p in pts) / 0.08)) for a in range(3)]
        for i in range(lo[0], hi[0] + 1):
            for j in range(lo[1], hi[1] + 1):
                for k in range(lo[2], hi[2] + 1):
                    cells[(i, j, k)].append(n)
    for _ in range(150):
        q = tuple(rng.uniform(-1, 1) for _ in range(3))
        normal = damage._norm(tuple(rng.uniform(-1, 1) for _ in range(3))) if rng.random() < 0.8 else None
        reach = rng.choice([None, 0.12])
        assert plan._vote(index, f, q, normal, reach) == _vote_reference(cells, 0.08, f, q, normal, reach)


def _vote_scene(rng: random.Random):
    """Host triangles (f.tris rows) with the cases the batched vote must get right:
    dense patches and a sparse spread (stops at every ring, and none by ring 7),
    large triangles over many cells (scored once per ring they touch), exact
    duplicates on different panels and coplanar copies (equal scores, decided by
    the panel), and corners on cell boundaries."""
    panels = [(0, 0), (1, 2), (3, 4), (5, 6), (1, 0)]
    tris = []
    for _ in range(rng.choice([40, 300, 900])):
        c = rng.choice([(0.5, 0.2, -0.3), (-0.6, 0.1, 0.4)]) if rng.random() < 0.6 else (0, 0, 0)
        spread = 0.08 if c != (0, 0, 0) else 0.9
        a = tuple(c[i] + rng.uniform(-spread, spread) for i in range(3))
        size = 0.4 if rng.random() < 0.08 else 0.05
        corners = [a] + [tuple(a[i] + rng.uniform(-size, size) for i in range(3)) for _ in range(2)]
        if rng.random() < 0.15:  # on cell boundaries
            corners = [tuple(round(x / 0.08) * 0.08 for x in p) for p in corners]
        corners = tuple(corners)
        normal = damage._norm(damage._cross(damage._sub(corners[1], corners[0]), damage._sub(corners[2], corners[0])))
        if normal is None:
            continue
        tris.append((corners, rng.choice(panels), normal, rng.random() < 0.5))
        if rng.random() < 0.1:  # the same triangle on another panel
            tris.append((corners, rng.choice(panels), normal, rng.random() < 0.5))
        if rng.random() < 0.05:  # a shifted copy in its plane: equal distances off the patch
            shift = damage._cross(normal, (0.0, 0.0, 1.0))
            moved = tuple(tuple(p[i] + 0.01 * shift[i] for i in range(3)) for p in corners)
            tris.append((moved, rng.choice(panels), normal, rng.random() < 0.5))
    return damage.HostField([], [], [], damage.Box((-1, -1, -1), (1, 1, 1)), tris=tris)


def test_batched_panel_votes_match_the_ring_search():
    """DamagePlan._votes (all of a section's points at once, by ring counts) against
    the original per-point ring search, over several VOTE_RINGS schedules: the
    default, single rounds, and (1,) where most points fall back to _vote."""
    from collections import defaultdict

    rng = random.Random(31)
    saved = damage_plan.VOTE_RINGS, damage_plan.VOTE_CHUNK
    try:
        for scene in range(6):
            f = _vote_scene(rng)
            plan = object.__new__(damage.DamagePlan)
            plan._grids = {}
            plan._forza_norm = lambda p: p
            allowed = {(0, 0), (1, 2), (3, 4), (5, 6), (1, 0)}
            if scene % 3 == 1:
                allowed = {(1, 2), (3, 4)}
            for paint in (False, True):
                index = plan._tri_index(f, allowed, paint=paint)
                if index is None:
                    continue
                cells = defaultdict(list)
                for n, (pts, pair, _, is_paint) in enumerate(f.tris):
                    if pair not in allowed or (paint and not is_paint):
                        continue
                    lo = [int(math.floor(min(p[a] for p in pts) / 0.08)) for a in range(3)]
                    hi = [int(math.floor(max(p[a] for p in pts) / 0.08)) for a in range(3)]
                    for i in range(lo[0], hi[0] + 1):
                        for j in range(lo[1], hi[1] + 1):
                            for k in range(lo[2], hi[2] + 1):
                                cells[(i, j, k)].append(n)
                qs, normals = [], []
                for _ in range(80):
                    kind = rng.random()
                    if kind < 0.3:  # on a host triangle: a corner, or its centroid
                        pts = rng.choice(f.tris)[0]
                        q = (
                            rng.choice(pts)
                            if rng.random() < 0.5
                            else tuple(sum(p[a] for p in pts) / 3 for a in range(3))
                        )
                    elif kind < 0.4:  # on a cell boundary
                        q = tuple(rng.randint(-12, 12) * 0.08 for _ in range(3))
                    else:
                        q = tuple(rng.uniform(-1.3, 1.3) for _ in range(3))
                    qs.append(q)
                    normals.append(
                        damage._norm(tuple(rng.uniform(-1, 1) for _ in range(3))) if rng.random() < 0.8 else None
                    )
                for reach in (None, 0.12):
                    want = [_vote_reference(cells, 0.08, f, q, n, reach) for q, n in zip(qs, normals, strict=True)]
                    for rings, chunk in (((1, 2, 3, 5, 7), 400_000), ((7,), 50), ((2, 4), 1000), ((1,), 400_000)):
                        damage_plan.VOTE_RINGS, damage_plan.VOTE_CHUNK = rings, chunk
                        assert plan._votes(index, f, qs, normals, reach) == want, (scene, paint, reach, rings)
    finally:
        damage_plan.VOTE_RINGS, damage_plan.VOTE_CHUNK = saved


def test_batched_panel_vote_stops_on_an_exact_ring_score():
    """The third best exactly at r * cell stops the ring loop at r (<=). Two small
    triangles of one panel at distance exactly k * 0.08 under the point, and a
    large one of another panel nearer that spans rings k..k+2: stopped at ring k
    the small ones win; one ring later the large one counts twice and wins."""
    flat = (0.0, 0.0, 1.0)
    small = ((0.0, 0.0, 0.0), (0.03, 0.0, 0.0), (0.0, 0.03, 0.0))
    large = ((0.0, 0.0, 0.01), (-0.3, 0.0, 0.01), (0.0, -0.3, 0.01))
    tris = [(small, (1, 2), flat, True), (small, (1, 2), flat, True), (large, (5, 6), flat, True)]
    f = damage.HostField([], [], [], damage.Box((-1, -1, -1), (1, 1, 1)), tris=tris)
    plan = object.__new__(damage.DamagePlan)
    plan._grids = {}
    plan._forza_norm = lambda p: p
    index = plan._tri_index(f, {(1, 2), (5, 6)})
    cells = index[1]
    qs = [(0.0, 0.0, k * 0.08) for k in (1, 2, 3)]
    want = [_vote_reference(cells, 0.08, f, q, None) for q in qs]
    assert want == [(1, 2)] * 3
    assert plan._votes(index, f, qs, [None] * 3) == want


def test_nearest_pairs_match_nearest_pair():
    """The batched _nearest_pairs (paint triangles try the paint vote first) gives
    what the per-point vote path gives."""
    rng = random.Random(37)
    f = _vote_scene(rng)
    plan = object.__new__(damage.DamagePlan)
    plan._grids = {}
    plan._forza_norm = lambda p: p
    allowed = {(0, 0), (1, 2), (3, 4), (5, 6), (1, 0)}
    qs = [tuple(rng.uniform(-1, 1) for _ in range(3)) for _ in range(150)]
    normals = [damage._norm(tuple(rng.uniform(-1, 1) for _ in range(3))) for _ in qs]
    paints = [rng.random() < 0.5 for _ in qs]
    want = []
    for q, n, paint in zip(qs, normals, paints, strict=True):
        pair = plan._vote(plan._tri_index(f, allowed, paint=True), f, q, n, damage.PAINT_REACH) if paint else None
        want.append(pair if pair is not None else plan._vote(plan._tri_index(f, allowed), f, q, n))
    assert plan._nearest_pairs(qs, allowed, f, normals, paints) == want
    assert [plan._nearest_pair(q, allowed, f, n, p) for q, n, p in zip(qs, normals, paints, strict=True)] == want


# --- cockpit.visible_triangles -----------------------------------------


def _visible_reference(sections, eyes, resolution=256, near_keep=0.25, tiny_slack=0.03):
    """The original per-pixel loops of cockpit.visible_triangles."""
    from dsfforza.convert import forza_materials as fm

    tris, glass = [], set()
    for si, s in enumerate(sections):
        for ui, sub in enumerate(s.subsections):
            if sub.lod != 0:
                continue
            is_glass = fm.classify_cockpit(sub.material)[0] == fm.GLASS
            pool = s.lod0_vertices
            for k, t in enumerate(sub.triangles()):
                if is_glass:
                    glass.add(len(tris))
                tris.append(((si, ui), k, tuple(pool[i].position for i in t), tuple((si, i) for i in t)))
    seen = set(glass)
    half = resolution / 2
    for eye in eyes:
        rel = [tuple(tuple(p[a] - eye[a] for a in range(3)) for p in t[2]) for t in tris]
        for n, r in enumerate(rel):
            if min(x * x + y * y + z * z for x, y, z in r) < near_keep * near_keep:
                seen.add(n)
        for axis, sign in cockpit.CUBE_FACES:
            ids = [-1] * (resolution * resolution)
            depth = [0.0] * (resolution * resolution)
            tiny = []
            for n, r in enumerate(rel):
                if n in glass:
                    continue
                covered, best = False, None
                for pts in cockpit._face_parts(r, axis, sign, half):
                    (px, py, pw), (qx, qy, qw), (rx, ry, rw) = pts
                    x0, x1 = max(int(min(px, qx, rx)), 0), min(int(max(px, qx, rx)) + 1, resolution)
                    y0, y1 = max(int(min(py, qy, ry)), 0), min(int(max(py, qy, ry)) + 1, resolution)
                    if x0 >= x1 or y0 >= y1:
                        continue
                    area = (qx - px) * (ry - py) - (qy - py) * (rx - px)
                    cx, cy = int((px + qx + rx) / 3), int((py + qy + ry) / 3)
                    if 0 <= cx < resolution and 0 <= cy < resolution:
                        best = (cy * resolution + cx, max(pw, qw, rw))
                    if abs(area) < 1e-12:
                        continue
                    for y in range(y0, y1):
                        yc = y + 0.5
                        for x in range(x0, x1):
                            xc = x + 0.5
                            w0 = ((qx - xc) * (ry - yc) - (qy - yc) * (rx - xc)) / area
                            w1 = ((rx - xc) * (py - yc) - (ry - yc) * (px - xc)) / area
                            w2 = 1 - w0 - w1
                            if w0 < 0 or w1 < 0 or w2 < 0:
                                continue
                            covered = True
                            w = w0 * pw + w1 * qw + w2 * rw
                            k = y * resolution + x
                            if w > depth[k]:
                                depth[k] = w
                                ids[k] = n
                if not covered and best is not None:
                    tiny.append((n, best[0], best[1]))
            seen.update(i for i in ids if i >= 0)
            seen.update(n for n, k, w in tiny if w >= depth[k] * (1 - tiny_slack))
    verts = {v for n in seen - glass for v in tris[n][3]}
    kept = {}
    for n, (key, k, _, vids) in enumerate(tris):
        if n in seen or any(v in verts for v in vids):
            kept.setdefault(key, set()).add(k)
    return kept


def _cabin(rng: random.Random, triangles: int) -> list[carbin.Section]:
    """A random cabin around the origin: small and large triangles, some crossing
    the eye's near planes, shared vertices, a glass subsection, duplicates (equal
    depths) and one degenerate triangle."""
    sections = []
    for name, material in (("dash", "plastic"), ("glassf", "cockpit_glass"), ("seat", "leather")):
        verts, indices = [], []
        for _ in range(triangles):
            c = [rng.uniform(-1.2, 1.2) for _ in range(3)]
            size = rng.choice([0.004, 0.03, 0.2, 0.9])
            base = len(verts)
            for _ in range(3):
                p = tuple(c[a] + rng.uniform(-size, size) for a in range(3))
                verts.append(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)))
            indices += [base, base + 1, base + 2]
            if rng.random() < 0.2:  # a neighbour sharing an edge
                verts.append(
                    carbin.Vertex(tuple(c[a] + rng.uniform(-size, size) for a in range(3)), (0, 0), (0, 0), (0, 0, 1))
                )
                indices += [base + 1, base + 2, base + 3]
            if rng.random() < 0.05:  # the same triangle twice
                indices += [base, base + 1, base + 2]
        verts += [carbin.Vertex((0.3, 0.1, -0.5), (0, 0), (0, 0), (0, 0, 1))] * 3  # degenerate
        indices += [len(verts) - 3, len(verts) - 2, len(verts) - 1]
        sub = carbin.SubSection(material, 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, indices)
        sections.append(carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=[sub]))
    return sections


def test_visible_triangles_match_the_pixel_loops():
    rng = random.Random(3)
    for triangles, resolution in ((60, 32), (150, 48)):
        sections = _cabin(rng, triangles)
        eyes = [(0.0, 0.0, 0.0), (0.12, 0.0, 0.0), (0.0, 0.08, -0.05)]
        assert cockpit.visible_triangles(sections, eyes, resolution) == _visible_reference(sections, eyes, resolution)


# --- formats.xds: untile and decode_rgba -------------------------------------------------


def _untile_reference(data: bytes):
    """The original block-by-block untile."""
    from dsfforza.formats import xds

    fmt, width, height = xds.parse_header(data)
    fourcc, block_size = xds.FORMATS[fmt]
    payload = data[xds.HEADER_SIZE :]
    blocks_w, blocks_h = max(1, (width + 3) // 4), max(1, (height + 3) // 4)
    aligned_w, aligned_h = (blocks_w + 31) & ~31, (blocks_h + 31) & ~31
    out = bytearray(blocks_w * blocks_h * block_size)
    for n in range(aligned_w * aligned_h):
        src = n * block_size
        if src + block_size > len(payload):
            break
        x, y = xds.tiled_x(n, blocks_w, block_size), xds.tiled_y(n, blocks_w, block_size)
        if x >= blocks_w or y >= blocks_h:
            continue
        block = bytearray(payload[src : src + block_size])
        block[0::2], block[1::2] = block[1::2], block[0::2]
        dst = (y * blocks_w + x) * block_size
        out[dst : dst + block_size] = block
    return bytes(out), width, height, fourcc


def _decode_reference(blocks: bytes, width: int, height: int, fourcc: bytes) -> bytearray:
    """The original per-block, per-texel DXT decoder."""
    import struct

    def rgb565(c):
        return ((c >> 11) & 31) * 255 // 31, ((c >> 5) & 63) * 255 // 63, (c & 31) * 255 // 31

    block_size = 8 if fourcc == b"DXT1" else 16
    blocks_w, blocks_h = max(1, (width + 3) // 4), max(1, (height + 3) // 4)
    out = bytearray(width * height * 4)
    for by in range(blocks_h):
        for bx in range(blocks_w):
            b = blocks[(by * blocks_w + bx) * block_size : (by * blocks_w + bx + 1) * block_size]
            alpha = [255] * 16
            if block_size == 16:
                a0, a1 = b[0], b[1]
                table = [a0, a1] + (
                    [((6 - i) * a0 + (i + 1) * a1) // 7 for i in range(6)]
                    if a0 > a1
                    else [((4 - i) * a0 + (i + 1) * a1) // 5 for i in range(4)] + [0, 255]
                )
                bits = int.from_bytes(b[2:8], "little")
                alpha = [table[(bits >> (3 * i)) & 7] for i in range(16)]
                b = b[8:]
            c0, c1, idx = struct.unpack_from("<HHI", b)
            p0, p1 = rgb565(c0), rgb565(c1)
            if c0 > c1 or block_size == 16:
                colours = [
                    p0,
                    p1,
                    tuple((2 * x + y) // 3 for x, y in zip(p0, p1)),
                    tuple((x + 2 * y) // 3 for x, y in zip(p0, p1)),
                ]
            else:
                colours = [p0, p1, tuple((x + y) // 2 for x, y in zip(p0, p1)), (0, 0, 0)]
            for i in range(16):
                x, y = bx * 4 + i % 4, by * 4 + i // 4
                if x < width and y < height:
                    o = (y * width + x) * 4
                    out[o : o + 3] = bytes(colours[(idx >> (2 * i)) & 3])
                    out[o + 3] = alpha[i]
    return out


def _xds(fmt: int, width: int, height: int, payload: bytes) -> bytes:
    import struct

    header = bytearray(52)
    struct.pack_into(">II", header, 0x20, fmt, (width - 1) | (height - 1) << 13)
    return bytes(header) + payload


def test_xds_untile_and_decode_match_the_block_loops():
    from dsfforza.formats import xds

    rng = random.Random(13)
    for fmt, width, height, short in (
        (18, 64, 32, 0),
        (20, 128, 64, 0),
        (20, 20, 12, 0),
        (19, 8, 200, 0),
        (18, 96, 96, 300),
    ):
        block = xds.FORMATS[fmt][1]
        blocks = ((max(1, (width + 3) // 4) + 31) & ~31) * ((max(1, (height + 3) // 4) + 31) & ~31)
        payload = bytes(rng.getrandbits(8) for _ in range(blocks * block - short * block))
        data = _xds(fmt, width, height, payload)
        assert xds.untile(data) == _untile_reference(data)
        linear, w, h, fourcc = xds.untile(data)
        assert xds.decode_rgba(linear, w, h, fourcc) == _decode_reference(linear, w, h, fourcc)


# --- dsf_materials: DXT1/DXT5 encoding and the mip filter --------------------------------


def _colour_block_reference(px):
    import struct

    def q565(r, g, b):
        return ((r * 31 + 127) // 255) << 11 | ((g * 63 + 127) // 255) << 5 | ((b * 31 + 127) // 255)

    def x565(c):
        r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
        return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)

    lo = [min(p[c] for p in px) for c in range(3)]
    hi = [max(p[c] for p in px) for c in range(3)]
    axis = max(range(3), key=lambda c: hi[c] - lo[c])
    mean = [sum(p[c] for p in px) / 16 for c in range(3)]
    e0, e1 = list(hi), list(lo)
    for c in range(3):
        if c != axis and sum((p[axis] - mean[axis]) * (p[c] - mean[c]) for p in px) < 0:
            e0[c], e1[c] = lo[c], hi[c]
    inset = [(e0[c] - e1[c]) / 16 for c in range(3)]
    e0 = [max(0, min(255, round(e0[c] - inset[c]))) for c in range(3)]
    e1 = [max(0, min(255, round(e1[c] + inset[c]))) for c in range(3)]
    c0, c1 = q565(*e0), q565(*e1)
    if c0 < c1:
        c0, c1 = c1, c0
    if c0 == c1:
        return struct.pack("<HHI", c0, c1, 0)
    p0, p1 = x565(c0), x565(c1)
    pal = [p0, p1, tuple((2 * a + b) // 3 for a, b in zip(p0, p1)), tuple((a + 2 * b) // 3 for a, b in zip(p0, p1))]
    bits = 0
    for i, p in enumerate(px):
        best = min(range(4), key=lambda k: sum((p[c] - pal[k][c]) ** 2 for c in range(3)))
        bits |= best << (2 * i)
    return struct.pack("<HHI", c0, c1, bits)


def _alpha_block_reference(alpha):
    a0, a1 = max(alpha), min(alpha)
    if a0 == a1:
        return bytes((a0, a1)) + bytes(6)
    pal = [a0, a1] + [((7 - k) * a0 + k * a1) // 7 for k in range(1, 7)]
    bits = 0
    for i, a in enumerate(alpha):
        bits |= min(range(8), key=lambda k: abs(a - pal[k])) << (3 * i)
    return bytes((a0, a1)) + bits.to_bytes(6, "little")


def _encode_reference(rgba, width, height, dxt1=False):
    out = bytearray()
    for by in range(0, height, 4):
        for bx in range(0, width, 4):
            px, alpha = [], []
            for y in range(4):
                o = ((by + y) * width + bx) * 4
                row = rgba[o : o + 16]
                for x in range(4):
                    px.append((row[x * 4], row[x * 4 + 1], row[x * 4 + 2]))
                    alpha.append(row[x * 4 + 3])
            out += (b"" if dxt1 else _alpha_block_reference(alpha)) + _colour_block_reference(px)
    return bytes(out)


def _downsample_reference(rgba, width, height):
    w2, h2 = max(1, width // 2), max(1, height // 2)
    out = bytearray(w2 * h2 * 4)
    for y in range(h2):
        r0, r1 = (2 * y) * width * 4, (2 * y + 1) * width * 4
        for x in range(w2):
            a, b = r0 + 8 * x, r1 + 8 * x
            o = (y * w2 + x) * 4
            for c in range(4):
                out[o + c] = (rgba[a + c] + rgba[a + 4 + c] + rgba[b + c] + rgba[b + 4 + c] + 2) // 4
    return out, w2, h2


def test_dxt_encoders_match_the_block_loops():
    from dsfforza.convert import dsf_materials as dm

    rng = random.Random(17)
    for width, height in ((16, 8), (32, 32), (8, 4)):
        texels = []
        for _ in range(width * height):
            kind = rng.random()
            if kind < 0.3:  # flat patches: equal endpoints
                texels.append((90, 90, 90, 255))
            elif kind < 0.6:  # a gradient (correlated channels, rounding ties)
                v = rng.randrange(256)
                texels.append((v, 255 - v, v // 2, rng.choice((0, 128, 255))))
            else:
                texels.append(tuple(rng.randrange(256) for _ in range(4)))
        rgba = bytes(c for t in texels for c in t)
        assert dm.encode_dxt5(rgba, width, height) == _encode_reference(rgba, width, height)
        assert dm.encode_dxt1(rgba, width, height) == _encode_reference(rgba, width, height, dxt1=True)
        assert dm.downsample(rgba, width, height) == _downsample_reference(rgba, width, height)
    odd = bytes(rng.randrange(256) for _ in range(7 * 5 * 4))
    assert dm.downsample(odd, 7, 5) == _downsample_reference(odd, 7, 5)


def test_atlas_render_matches_the_texel_loop():
    from pathlib import Path

    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza_materials as fm

    rng = random.Random(19)

    class Atlases:
        def __init__(self):
            self.maps = {
                fm.NODAMAGE: (64, 32, bytearray(rng.randrange(256) for _ in range(64 * 32 * 4))),
                fm.LIGHTS: (32, 32, bytearray(rng.choice((0, 40, 200, 255)) for _ in range(32 * 32 * 4))),
            }

        def get(self, family):
            return self.maps[family]

    t = dm.Texturing(Path(), size=(64, 64), cutout_colour=(34, 34, 36, 0), lift={fm.NODAMAGE: 30})
    t.atlases = Atlases()
    t.regions = {
        fm.NODAMAGE: [
            dm.Region(fm.NODAMAGE, (0, 0, 40, 20), (0, 0), (28, 18)),
            dm.Region(fm.NODAMAGE, (30, 10, 64, 32), (24, 10), (40, 30)),
        ],
        fm.LIGHTS: [dm.Region(fm.LIGHTS, (2, 3, 30, 31), (4, 40), (22, 20))],
    }
    t.scale = {fm.NODAMAGE: 0.6, fm.LIGHTS: 0.75}
    t.alpha_only = {(fm.NODAMAGE, 1)}
    t.solids = {("paint",): (56, 56), ("swatch", 1, 2, 3, 4): (48, 56)}
    t.solid_colours = {("paint",): t.plain, ("swatch", 1, 2, 3, 4): (1, 2, 3, 4)}
    assert t.render() == t._render_texels()


# --- formats.wwise_bank: IMA ADPCM and WAV previews ------------------------------------


def _decode_ima_reference(data: bytes, channels: int = 1):
    import struct

    from dsfforza.formats import wwise_bank as wb

    out = [[] for _ in range(channels)]
    span = wb.BLOCK * channels
    for base in range(0, len(data) - span + 1, span):
        for ch in range(channels):
            b = base + ch * wb.BLOCK
            pred, idx = struct.unpack_from("<hB", data, b)
            idx = min(idx, 88)
            samples = [pred]
            for i in range(1, wb.BLOCK_SAMPLES):
                byte = data[b + 4 + (i - 1) // 2]
                nib = (byte >> 4) if (i - 1) & 1 else byte & 0xF
                pred, idx = wb._expand(nib, pred, idx)
                samples.append(pred)
            out[ch].extend(samples)
    return out


def _encode_block_reference(x, idx):
    from dsfforza.formats import wwise_bank as wb

    pred = x[0]
    nibs = []
    err = 0.0
    for i in range(1, wb.BLOCK_SAMPLES):
        step = wb.STEPS[idx]
        d = x[i] - pred
        sign = 8 if d < 0 else 0
        mag = min(7, (abs(d) * 4) // step) if step else 0
        nib = sign | mag
        pred, idx = wb._expand(nib, pred, idx)
        err += (x[i] - pred) ** 2
        nibs.append(nib)
    nibs.append(0)
    body = bytes(nibs[k] | (nibs[k + 1] << 4) for k in range(0, wb.BLOCK_SAMPLES, 2))
    return body, idx, err


def test_ima_adpcm_matches_the_sample_loops():
    import struct
    import tempfile
    import wave
    from pathlib import Path

    from dsfforza.formats import wwise_bank as wb

    rng = random.Random(29)
    signal = [int(20000 * math.sin(i / 7.0) + rng.randint(-3000, 3000)) for i in range(64 * 6)]
    signal += [32767, -32768] * 40 + [0] * 50  # clipping and silence
    for idx in (0, 5, 40, 88):
        for b in range(0, len(signal) - 64, 64):
            block = signal[b : b + 64]
            assert wb._encode_block(block, idx) == _encode_block_reference(block, idx)
    data = wb.encode_ima(signal)
    assert wb.decode_ima(data) == _decode_ima_reference(data)
    stereo = bytes(rng.getrandbits(8) for _ in range(wb.BLOCK * 2 * 5))
    assert wb.decode_ima(stereo, 2) == _decode_ima_reference(stereo, 2)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "x.wav"
        channels = [[1.7, -2.9, 40000, -40000.5, 12], [3, 4, -5, 6, 7, 8]]
        wb.write_wav(path, channels, 22050)
        with wave.open(str(path)) as w:
            frames = w.readframes(w.getnframes())
        want = b"".join(struct.pack("<h", max(-32768, min(32767, int(c[i])))) for i in range(5) for c in channels)
        assert frames == want


# --- gui_assets: nameplate coverage -------------------------------------------------------


def _text_plate_reference(text: str, height: int, italic: float):
    """The original per-pixel, per-sample nameplate rasteriser."""
    import itertools

    from dsfforza.game import gui_assets as g

    cell = height / 9.0
    stroke = cell * 0.95
    outline = cell * 0.55
    advance = 5.4 * cell
    widths = [advance if ch != " " else advance * 0.6 for ch in text]
    width = int(sum(widths) + 2 * (stroke + outline) + italic * 6 * cell + 2)
    img = g.Image(width, height)
    origin_y = 1.5 * cell
    segs = []
    x = stroke + outline + 1
    for ch, w in zip(text, widths):
        for line in g.STROKES.get(ch, []):
            pts = [(x + gx * cell + italic * (6 - gy) * cell, origin_y + gy * cell) for gx, gy in line]
            segs += list(itertools.pairwise(pts))
        x += w
    ss = 3
    reach = stroke + outline + 1
    for py in range(height):
        near = [(a, b) for a, b in segs if min(a[1], b[1]) - reach <= py + 1 and max(a[1], b[1]) + reach >= py]
        for px in range(width):
            local = [(a, b) for a, b in near if min(a[0], b[0]) - reach <= px + 1 and max(a[0], b[0]) + reach >= px]
            if not local:
                continue
            core = edge = 0
            for sy in range(ss):
                for sx in range(ss):
                    fx, fy = px + (sx + 0.5) / ss, py + (sy + 0.5) / ss
                    d = min(g._segment_distance(fx, fy, a, b) for a, b in local)
                    if d <= stroke:
                        core += 1
                    elif d <= stroke + outline:
                        edge += 1
            if not core and not edge:
                continue
            t = (py - origin_y) / (6 * cell)
            shade = 235 - 150 * math.exp(-(((t - 0.55) / 0.18) ** 2)) - 40 * max(0.0, t)
            c, e = core / (ss * ss), edge / (ss * ss)
            alpha = min(1.0, c + e)
            lum = max(0.0, (shade * c + 20 * e) / max(alpha, 1e-6))
            o = (py * width + px) * 4
            img.px[o : o + 4] = bytes((int(lum), int(lum), int(min(255, lum * 1.03)), int(alpha * 255)))
    return img


def test_text_plate_matches_the_sample_loops():
    from dsfforza.game import gui_assets as g

    for text, height in (("S5S RAPTOR", 76), ("M3", 40), ("205T16 & 9-8.7/", 50)):
        new, old = g._text_plate(text, height, 0.22), _text_plate_reference(text, height, 0.22)
        assert (new.w, new.h) == (old.w, old.h) and new.px == old.px


def _untile32_reference(data: bytes):
    from dsfforza.formats import xds

    _, width, height = xds.parse_header(data)
    src = data[xds.HEADER_SIZE :]
    aligned_w, aligned_h = (width + 31) & ~31, (height + 31) & ~31
    out = bytearray(width * height * 4)
    for n in range(aligned_w * aligned_h):
        o = n * 4
        if o + 4 > len(src):
            break
        x, y = xds.tiled_x(n, width, 4), xds.tiled_y(n, width, 4)
        if x >= width or y >= height:
            continue
        a, r, g, b = src[o : o + 4]
        d = (y * width + x) * 4
        out[d : d + 4] = bytes((r, g, b, a))
    return width, height, out


def test_untile32_matches_the_texel_loop():
    from dsfforza.game import gui_assets as g

    rng = random.Random(31)
    for width, height, short in ((64, 32, 0), (40, 24, 0), (96, 64, 500)):
        texels = ((width + 31) & ~31) * ((height + 31) & ~31) - short
        data = _xds(6, width, height, bytes(rng.getrandbits(8) for _ in range(4 * texels)))
        assert g.untile32(data) == _untile32_reference(data)


# --- carbin, paint, trim_art, lights, damage fast paths -----------------------------------


def test_carbin_strip_decode_matches_reference():
    """SubSection.tri_array / triangles matches the reference strip decoder on restarts and winding."""
    from dsfforza.formats import carbin as cb

    def ref_decode(idx, index_type):
        if index_type == 4:
            return [(idx[i], idx[i + 1], idx[i + 2]) for i in range(0, len(idx) - 2, 3)]
        restarts = {0xFFFFFF, 0xFFFFFFFF}
        if all(i <= 0xFFFF for i in idx if i not in restarts):
            restarts.add(0xFFFF)
        tris, run = [], []
        for i in [*idx, 0xFFFFFFFF]:
            if i in restarts:
                for k in range(len(run) - 2):
                    a, b, c = run[k], run[k + 1], run[k + 2]
                    if a in (b, c) or b == c:
                        continue
                    tris.append((a, b, c) if k % 2 == 0 else (b, a, c))
                run = []
            else:
                run.append(i)
        return tris

    cases = [
        (4, [0, 1, 2, 3, 4, 5, 6]),
        (6, [0, 1, 2, 3, 3, 4, 0xFFFF, 5, 6, 7, 8, 9, 0xFFFF, 10, 11]),
        (6, [0, 1, 2, 0xFFFFFF, 70000, 70001, 70002, 70003, 0xFFFFFFFF, 1, 2, 3]),
        (6, [0xFFFF, 0xFFFF]),
        (6, [0, 1]),
    ]
    for itype, idx in cases:
        sub = cb.SubSection("mat", 1, itype, (0.0, 1.0, 0.0, 1.0) * 2, list(idx))
        want = ref_decode(idx, itype)
        got_arr = sub.tri_array()
        assert [tuple(r) for r in got_arr.tolist()] == want
        assert sub.triangles() == want


def test_paint_grade3d_1d_matches_nd():
    """grade3d scalar 1D fast path matches the general ND path bit-for-bit."""
    import numpy as np

    from dsfforza.convert import paint

    rng = np.random.default_rng(7)
    lut = rng.random((16, 16, 16, 3), dtype=np.float64)
    for col in ([0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [0.23, 0.67, 0.91], [-0.1, 1.2, 0.5]):
        one = paint.grade3d(np.array(col, dtype=np.float64), lut)
        many = paint.grade3d(np.array([col], dtype=np.float64), lut)[0]
        assert np.array_equal(one, many)


def test_trim_art_extra_occluders_and_multiset_key():
    """seen_from_outside with split extra_occluders matches a single combined occluder array."""
    import numpy as np

    from dsfforza.convert import trim_art

    rng = np.random.default_rng(11)
    static_occ = rng.uniform(-1.0, 1.0, (40, 3, 3))
    dyn_occ = rng.uniform(-1.0, 1.0, (8, 3, 3))
    cands = rng.uniform(-1.0, 1.0, (25, 3, 3))
    combined = np.concatenate((static_occ, dyn_occ), axis=0)
    want = trim_art.seen_from_outside(combined, cands)
    got = trim_art.seen_from_outside(static_occ, cands, extra_occluders=dyn_occ)
    assert np.array_equal(got, want)
    # Multiset cache key is invariant to triangle ordering.
    perm = rng.permutation(len(static_occ))
    assert trim_art._occ_multiset_key(static_occ) == trim_art._occ_multiset_key(static_occ[perm])


def test_lights_inside_xy_batch_matches_scalar():
    """_inside_xy_batch matches the per-triangle _inside_xy loop, including degenerate triangles."""
    import numpy as np

    from dsfforza.convert import lights

    rng = np.random.default_rng(19)
    corners = rng.uniform(-1.0, 1.0, (80, 3, 3))
    # Include a collapsed point triangle and a collinear segment outside typical ray XY AABBs.
    corners[5] = np.array([[5.0, 5.0, 0.0], [5.0, 5.0, 0.0], [5.0, 5.0, 0.0]])
    corners[12] = np.array([[0.0, 0.0, 0.01], [0.5, 0.5, 0.01], [1.0, 1.0, 0.01]])
    keys = [("tail", "L", False, i % 4) for i in range(len(corners))]
    z = corners[:, :, 2].mean(axis=1)
    for front in (False, True):
        rs = [
            lights.Tri(
                None, k, "lens", "L", front, lights.WHITE, 0.01, tuple(rng.uniform(-1.0, 1.0, 3).tolist()), (0, 0, 1), 1
            )
            for k in range(60)
        ]
        want = {}
        for r in rs:
            x, y, rz = r.centre
            depth = rz - z if r.front else z - rz
            hit = (
                (depth > -lights.CLEAR_SAME_PLANE)
                & (depth < lights.CLEAR_LENS_REACH)
                & lights._inside_xy(corners, x, y)
            )
            if hit.any():
                want[id(r)] = keys[int(np.where(hit, depth, np.inf).argmin())]
        assert lights._inside_xy_batch(rs, corners, keys, z) == want


def test_sub_uv_batch_clamps_nan_to_zero():
    """sub_uv_batch matches scalar min(1.0, max(0.0, u)) by clamping NaN UVs to 0.0."""
    import numpy as np

    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza_materials as fm

    t = object.__new__(dm.Texturing)
    sub = type("_Sub", (), {"lod": 0, "material": "interior"})()
    m = fm.SubMaterial("interior", fm.INTERIOR, fm.INTERIOR, "textured", (0.0, 1.0, 0.0, 1.0), (0, 0, 1, 1))
    reg = dm.Region(fm.INTERIOR, (0, 0, 64, 64), (16, 32), (64, 64))
    t.resolved = {(id(None), id(sub)): m}
    t.dropped = set()
    t._dropped_by_sub = None
    t.regions = {fm.INTERIOR: [reg]}
    t.src_sizes = {fm.INTERIOR: (64, 64)}
    t.size = (512, 512)
    t.scale = {fm.INTERIOR: 1.0}
    t.owners = {(id(sub), 0): 0}
    t._owners_by_sub = None
    t.material = lambda _s, _sub: dm.CHASSIS

    raw_uv0 = np.array([[[float("nan"), float("nan")], [0.5, float("nan")], [float("inf"), -1.0]]], dtype=np.float64)
    keep, uv_out, reg_idx, _ = t.sub_uv_batch(None, sub, np.array([0], dtype=np.int64), raw_uv0)
    assert keep is None and reg_idx is None
    assert np.isfinite(uv_out).all()
    scalar_uvs, _ = t.triangle_uvs(None, sub, 0, [tuple(p) for p in raw_uv0[0].tolist()])
    assert np.array_equal(uv_out[0], np.array(scalar_uvs, dtype=np.float64))


def test_lenses_neighbours_preserves_sorted_cols_and_radius():
    """lenses._neighbours returns ascending index cols matching np.linalg.norm < radius."""
    import numpy as np

    from dsfforza.convert import lenses

    rng = np.random.default_rng(23)
    pos = rng.uniform(-0.2, 0.2, (120, 3))
    radius = 0.05
    got = lenses._neighbours(pos, radius)
    for rows, cols, near in got:
        assert np.array_equal(cols, np.sort(cols))
        want = np.linalg.norm(pos[rows][:, None] - pos[cols][None], axis=2) < radius
        assert np.array_equal(near, want)


def test_digital_dash_overflow_settle_on_identical_next_frame():
    """A pixel overflowing count == CHANGES settles its final ev_col even when the next frame is identical."""
    import numpy as np

    from dsfforza.convert import digital_dash as dd

    # Construct 6 frames for a 2x2 patch where pixel (0,0) changes CHANGES+1 times then holds steady.
    base = np.zeros((2, 2, 3), dtype=np.uint8)
    steps = [
        np.full((2, 2, 3), 40, dtype=np.uint8),
        np.full((2, 2, 3), 80, dtype=np.uint8),
        np.full((2, 2, 3), 120, dtype=np.uint8),
        np.full((2, 2, 3), 160, dtype=np.uint8),  # overflow: count == CHANGES (3)
    ]
    steps.append(steps[-1])  # identical reference on next frame (must settle ev_col[CHANGES-1] to 160/255)

    def run_ref():
        es = np.full((dd.CHANGES, 2, 2), -1, np.int32)
        ec = np.zeros((dd.CHANGES, 2, 2, 3), np.float32)
        cnt = np.zeros((2, 2), np.int32)
        cur = base.copy()
        thresh = np.uint8(int(dd.LIT_DIFFERENCE * 255) + 1)
        inv255 = np.float32(1.0 / 255.0)
        for k, crop in enumerate(steps):
            on = (np.maximum(crop, base) - np.minimum(crop, base)).max(-1) >= thresh
            chg = ((np.maximum(crop, cur) - np.minimum(crop, cur)).max(-1) >= thresh) & on
            for lv in range(dd.CHANGES):
                sel = chg & (cnt == lv)
                es[lv][sel] = k
                ec[lv][sel] = crop[sel].astype(np.float32) * inv255
            stl = ~chg & on & (cnt > 0)
            for lv in range(dd.CHANGES):
                sel = stl & (cnt == lv + 1)
                ec[lv][sel] = crop[sel].astype(np.float32) * inv255
            cnt[chg] = np.minimum(cnt[chg] + 1, dd.CHANGES)
            cur[chg] = crop[chg]
        return es, ec, cnt

    # Verify reference settles final ev_col to 160/255 and matches _accumulate_rpm_events.
    es_ref, ec_ref, _ = run_ref()
    assert np.allclose(ec_ref[dd.CHANGES - 1, 0, 0], 160.0 / 255.0)
    # Test both identical-reference and distinct-copy identical frames after overflow.
    for tail in (steps[-1], steps[-1].copy()):
        stream = [((0, 2, 0, 2), f) for f in (*steps[:-1], tail)]
        es_got, ec_got, flk_got = dd._accumulate_rpm_events(iter(stream), base)
        assert np.array_equal(es_got, es_ref)
        assert np.array_equal(ec_got, ec_ref)
        assert not flk_got.any()


def test_damage_closest_vertex_c_priority_and_symmetric_uv1():
    """_closest preserves Vertex-C before Edge-AB priority, and Uv1Field centroids use exact sum()."""
    import numpy as np

    from dsfforza.convert.damage import core as dc
    from dsfforza.convert.damage import uv as duv

    # Degenerate triangle where vertex C lies on segment AB: both Vertex C and Edge AB match.
    a, b, c = (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.5, 0.0, 0.0)
    p = (0.5, 0.0, 0.0)
    d_ref, bary_ref = duv.closest_on_triangle(p, a, b, c)
    d_arr, bary_arr = duv.closest_on_triangles(p, np.array([[a, b, c]], dtype=np.float64))
    assert float(d_arr[0]) == d_ref
    assert tuple(bary_arr[0].tolist()) == bary_ref

    # Mirrored triangles on x=0 with reversed vertex order must get identical y-centroids via sum().
    p_a = (0.0, 0.7303240740740741, -0.7976135842129417)
    p_bl = (-0.22716516800757217, 0.7191358024691358, -0.7901560348783846)
    p_br = (0.22716516800757217, 0.7191358024691358, -0.7901560348783846)
    p_c = (0.0, 0.8587962962962963, -0.697911886186324)
    tris = [
        ((p_a, p_bl, p_c), [(0.4, 0.3), (0.4, 0.3), (0.4, 0.3)], (0, 0), b"\x00" * 8, False, (-0.05, 0.93, -0.35)),
        ((p_c, p_br, p_a), [(0.4, 0.4), (0.4, 0.4), (0.4, 0.4)], (0, 0), b"\x00" * 8, False, (0.05, 0.93, -0.35)),
    ]
    field = duv.Uv1Field(tris, dc.Box((-1, -1, -1), (1, 1, 1)))
    pts = field.groups[("all",)].points
    assert pts[0][1] == pts[1][1]


def test_chnk_lazy_entry_after_close_and_read_failure():
    """Lazy CHNK entries still resolve after the original stream closes, and keep
    their lazy state intact if a read fails transiently."""
    import io
    import tempfile
    import weakref
    from pathlib import Path

    from dsfforza.formats import chnk

    leaf = chnk.Entry("LEAF", 0, 12, 1, 4, None, payload=b"payload-data")
    mdxn = chnk.Entry("MDXN", 0, 0, 1, 4, None, children=[leaf], chunk_version=1)
    vehc = chnk.Entry("VEHC", 0, 0, 1, 4, None, children=[mdxn], chunk_version=1)
    buf = io.BytesIO()
    chnk.write_chunk(buf, None, [vehc], version=1)
    root_bytes = buf.getvalue()

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "test.sp"
        backup = Path(folder) / "test.sp.bak"
        path.write_bytes(root_bytes)

        # Case 1: stream closed before accessing lazy depth-2 .children.
        with path.open("rb") as f:
            root = chnk._read_chunk_lazy_root(f, str(path), weakref.ref(f))
        entry = root.entries[0].children[0]
        assert isinstance(entry, chnk._LazyEntry) and entry.is_chunk
        kids = entry.children
        assert kids is not None and len(kids) == 1 and kids[0].tag == "LEAF"

        # Case 2: initial read fails (backing file missing) -> entry stays lazy and recovers.
        with path.open("rb") as f:
            root2 = chnk._read_chunk_lazy_root(f, str(path), weakref.ref(f))
        entry2 = root2.entries[0].children[0]
        assert isinstance(entry2, chnk._LazyEntry)
        path.rename(backup)
        try:
            try:
                _ = entry2.children
            except OSError:
                pass
            else:
                raise AssertionError("expected OSError when backing file is missing")
            assert entry2.is_chunk
        finally:
            backup.rename(path)
        kids2 = entry2.children
        assert kids2 is not None and len(kids2) == 1 and kids2[0].tag == "LEAF"


def test_dash_scene_banded_render_and_sparse_mesh_match_unbanded():
    """Banded Canvas rendering and sparse float32 mesh blending match an independent dense
    float32 reference bit-for-bit across ss=1/2, alpha=False/True, QuadCache hits, empty
    bands, clip boundaries, and overlapping textured + untextured meshes."""
    import numpy as np

    from dsfforza.convert import dash_scene as ds

    tex = np.zeros((16, 16, 4), dtype=np.float32)
    tex[:, :, 0] = np.linspace(0.2, 0.9, 16, dtype=np.float32)[None, :]
    tex[:, :, 1] = np.linspace(0.1, 0.8, 16, dtype=np.float32)[:, None]
    tex[:, :, 2] = 0.4
    tex[:, :, 3] = 0.75

    mesh1 = {
        "verts": [
            (-200.0, -100.0, 0.0, 0.0, 0.0, 1.0),
            (200.0, -100.0, 0.0, 1.0, 0.0, 1.0),
            (100.0, 120.0, 0.0, 0.75, 1.0, 1.0),
            (-150.0, 140.0, 0.0, 0.1, 1.0, 1.0),
        ],
        "tris": [(0, 1, 2), (0, 2, 3)],
    }
    mesh2 = {
        "verts": [
            (-50.0, -80.0, 0.0, 0.0, 0.0, 1.0),
            (150.0, -60.0, 0.0, 1.0, 0.0, 1.0),
            (80.0, 90.0, 0.0, 0.5, 1.0, 1.0),
        ],
        "tris": [(0, 1, 2)],
    }
    mat_q = np.eye(4, dtype=np.float64)
    mat_q[0, 0], mat_q[1, 1] = 3.0, 2.0
    mat_m = np.eye(4, dtype=np.float64)

    def _dense_mesh_blend(cv, layer):
        """Legacy dense float32 bounding-box layer blend for independent reference."""
        assert layer and layer[0] == "sparse"
        _, py, px, rgb_val, cov_val = layer
        assert rgb_val.dtype == np.float32
        assert (cov_val.dtype if isinstance(cov_val, np.ndarray) else type(cov_val)) in (
            np.float32,
            np.dtype("float32"),
        )
        y0, y1 = int(py.min()), int(py.max()) + 1
        x0, x1 = int(px.min()), int(px.max()) + 1
        dense_rgb = np.zeros((y1 - y0, x1 - x0, 3), dtype=np.float32)
        dense_cov = np.zeros((y1 - y0, x1 - x0), dtype=np.float32)
        dense_rgb[py - y0, px - x0] = rgb_val
        dense_cov[py - y0, px - x0] = cov_val
        cv.blend(y0, x0, dense_rgb, dense_cov, premul=True)

    for ss in (1, 2):
        for alpha in (False, True):
            # Reference: unbanded Canvas with legacy dense mesh blend.
            ref_cv = ds.Canvas(320, ss=ss, track_alpha=alpha)
            ref_cv.quad(mat_q, (1.0, 0.5, 0.25, 0.8), 1.0, tex)
            _dense_mesh_blend(ref_cv, ref_cv._mesh_layer(mat_m, (0.3, 0.9, 0.6, 0.9), 0.8, tex, mesh1))
            _dense_mesh_blend(ref_cv, ref_cv._mesh_layer(mat_m, (0.9, 0.2, 0.1, 0.7), 0.6, None, mesh2))
            want = np.asarray(ref_cv.image(alpha=alpha))

            # Banded Canvas (3 bands, including an empty top/bottom band) + QuadCache hits + eviction.
            h_out, w_out = ref_cv.H // ss, ref_cv.W // ss
            got = np.zeros((h_out, w_out, 4 if alpha else 3), dtype=np.uint8)
            qcache = ds.QuadCache()
            band_meshes: dict = {}
            band_bytes = [0]
            step = max(1, h_out // 3)
            for oy0 in range(0, h_out, step):
                oy1 = min(h_out, oy0 + step)
                bcv = ds.Canvas(320, ss=ss, cache=qcache, track_alpha=alpha, band_y=(oy0 * ss, oy1 * ss))
                bcv._band_meshes = band_meshes
                bcv._band_meshes_bytes = band_bytes
                bcv.quad(mat_q, (1.0, 0.5, 0.25, 0.8), 1.0, tex)
                bcv.mesh(mat_m, (0.3, 0.9, 0.6, 0.9), 0.8, tex, mesh1)
                bcv.mesh(mat_m, (0.9, 0.2, 0.1, 0.7), 0.6, None, mesh2)
                bcv._write_image(got, alpha=alpha)
                band_end = oy1 * ss
                for mk in [k for k, (_, py_max, _) in band_meshes.items() if py_max < band_end]:
                    _, _, sz = band_meshes.pop(mk)
                    band_bytes[0] -= sz
            assert np.array_equal(got, want)
            assert band_bytes[0] >= 0


def test_trim_art_streaming_chunks_and_fallback_match_single_chunk():
    """Chunked _fill_occ_views (> _OCC_TRI_CHUNK triangles) and extra_occluders fallback
    match single-chunk rendering."""
    import numpy as np

    from dsfforza.convert import trim_art

    rng = np.random.default_rng(42)
    occ = rng.uniform(-0.8, 0.8, (150, 3, 3))
    extra = rng.uniform(-1.2, 1.2, (12, 3, 3))  # extends beyond occ bbox -> triggers fallback
    cands = rng.uniform(-0.9, 0.9, (30, 3, 3))

    saved_chunk = trim_art._OCC_TRI_CHUNK
    try:
        trim_art._OCCLUDER_CACHE.clear()
        trim_art._OCC_TRI_CHUNK = 1000  # single chunk
        want_plain = trim_art.seen_from_outside(occ, cands)
        want_extra = trim_art.seen_from_outside(occ, cands, extra_occluders=extra)

        trim_art._OCCLUDER_CACHE.clear()
        trim_art._OCC_TRI_CHUNK = 37  # multi-chunk streaming across 5 chunks
        got_plain = trim_art.seen_from_outside(occ, cands)
        got_extra = trim_art.seen_from_outside(occ, cands, extra_occluders=extra)
        assert np.array_equal(got_plain, want_plain)
        assert np.array_equal(got_extra, want_extra)
    finally:
        trim_art._OCC_TRI_CHUNK = saved_chunk
        trim_art._OCCLUDER_CACHE.clear()


def test_clear_car_caches_clears_glass_loaded_chnk_trim_and_paint():
    """_clear_car_caches clears per-car caches while preserving glass._LIBRARY's compact sets."""
    from dsfforza.build import port_batch
    from dsfforza.convert import glass, paint, trim_art
    from dsfforza.formats import chnk

    glass._LIBRARY["__test__"] = (["set_a"], {}, {}, {"donor_1": object()})
    chnk._ROOTS[("__test__", 0, 0)] = object()
    trim_art._OCCLUDER_CACHE["__test__"] = {"occ": None, "views": {}}
    paint.swatch_albedo((128, 64, 32))
    assert paint.swatch_albedo.cache_info().currsize >= 1
    try:
        port_batch._clear_car_caches()
        assert glass._LIBRARY["__test__"][0] == ["set_a"]
        assert glass._LIBRARY["__test__"][3] == {}
        assert len(chnk._ROOTS) == 0
        assert len(trim_art._OCCLUDER_CACHE) == 0
        assert paint.swatch_albedo.cache_info().currsize == 0
    finally:
        glass._LIBRARY.pop("__test__", None)


def test_tile_wrapped_sub_uv_batch_matches_scalar():
    """Texturing._sub_uv_tile_wrapped matches TileWrapped.triangle and .tile across tiles and collapse."""
    import numpy as np

    from dsfforza.convert import dsf_materials as dm

    rng = np.random.default_rng(7)
    raw = rng.uniform(-3.5, 4.5, (64, 3, 2))
    raw[0, 0, 0] = 0.0
    raw[1, :, 0] = [1.0, 1.0, 1.0]
    raw[2, :, 1] = [-2.0, -2.0, -2.0]
    dummy = dm.Texturing.__new__(dm.Texturing)
    for collapse in (None, (0, 0.375), (1, 0.625)):
        tw = dm.TileWrapped(
            technique="textured_reflector",
            role="textured",
            family="lights",
            kind="textured",
            bounds=(0.0, 0.0, 1.0, 1.0),
            uv_transform=(0.1, 1.5, -0.2, 2.0),
            collapse=collapse,
        )
        x_off, x_scale, y_off, y_scale = tw.uv_transform
        u_raw = raw[:, :, 0] * x_scale + x_off
        v_raw = raw[:, :, 1] * y_scale + y_off
        u, v, tx, ty = dummy._sub_uv_tile_wrapped(tw, u_raw, v_raw)
        for i in range(len(raw)):
            tri_raw = [(float(raw[i, j, 0]), float(raw[i, j, 1])) for j in range(3)]
            want_tile = tw.tile(tri_raw)
            want_uv = tw.triangle(tri_raw)
            assert (int(tx[i]), int(ty[i])) == want_tile
            for j in range(3):
                assert (float(u[i, j]), float(v[i, j])) == want_uv[j]

    # Python 3.13 compensated sum() boundary: [1.0, -2**-54, -1.0] sums to -2**-54 (< 0)
    # under compensated summation but 0.0 under naive left-to-right float addition.
    tw_id = dm.TileWrapped(
        technique="textured_reflector",
        role="textured",
        family="lights",
        kind="textured",
        bounds=(0.0, 0.0, 1.0, 1.0),
        uv_transform=(0.0, 1.0, 0.0, 1.0),
    )
    edge = np.array([[[1.0, 1.0], [-(2.0**-54), -(2.0**-54)], [-1.0, -1.0]]], dtype=np.float64)
    u_e, v_e, tx_e, ty_e = dummy._sub_uv_tile_wrapped(tw_id, edge[:, :, 0], edge[:, :, 1])
    tri_edge = [(float(edge[0, j, 0]), float(edge[0, j, 1])) for j in range(3)]
    assert (int(tx_e[0]), int(ty_e[0])) == tw_id.tile(tri_edge) == (-1, -1)
    assert [(float(u_e[0, j]), float(v_e[0, j])) for j in range(3)] == tw_id.triangle(tri_edge)

    # Full sub_uv_batch with dropped triangle, multiple atlas owners, and collapse.
    class _FakeSub:
        pass

    sub = _FakeSub()
    tw_multi = dm.TileWrapped(
        technique="textured_reflector",
        role="textured",
        family="lights",
        kind="textured",
        bounds=(0.0, 0.0, 1.0, 1.0),
        uv_transform=(0.0, 1.0, 0.0, 1.0),
        collapse=(0, 0.25),
    )
    r0 = dm.Region("lights", (0, 0, 128, 128))
    r0.dst = (0, 0, 130, 130)
    r1 = dm.Region("lights", (128, 0, 256, 128))
    r1.dst = (130, 0, 260, 130)
    tx_obj = dm.Texturing.__new__(dm.Texturing)
    tx_obj.size = (512, 512)
    tx_obj.regions = {"lights": [r0, r1]}
    tx_obj.src_sizes = {"lights": (256, 256)}
    tx_obj.scale = {"lights": 1.0}
    tx_obj.scales = {}
    tx_obj.dropped = {(id(sub), 1)}
    tx_obj._dropped_by_sub = None
    tx_obj.owners = {(id(sub), 0): 0, (id(sub), 2): 1}
    tx_obj._owners_by_sub = None
    tx_obj.submaterial = lambda _sec, _sub: tw_multi
    tx_obj.material = lambda _sec, _sub: "lights"
    k_arr = np.array([0, 1, 2], dtype=np.int64)
    raw_batch = np.array(
        [
            [[0.1, 0.2], [0.2, 0.3], [0.3, 0.4]],
            [[0.5, 0.5], [0.6, 0.5], [0.5, 0.6]],
            [[0.7, 1.2], [0.8, 1.3], [0.9, 1.4]],
        ],
        dtype=np.float64,
    )
    keep, uvs_b, tag_ids, tags = tx_obj.sub_uv_batch(None, sub, k_arr, raw_batch)
    assert keep.tolist() == [True, False, True]
    assert len(uvs_b) == 2
    assert tags[tag_ids[0]] == ("lights", 0, (0, 0))
    assert tags[tag_ids[1]] == ("lights", 1, (0, 1))


def test_lenses_neighbours_float32_boundary_and_large_grid_nearest():
    """lenses._neighbours matches np.linalg.norm on float32 radius boundary;
    Grid.nearest_arrays matches Grid.nearest across large grids including ring boundaries."""
    import numpy as np

    from dsfforza.convert import lenses
    from dsfforza.convert.damage import core as dc

    # Float32 boundary case: nextafter(1.0, 0.0)^2 + 0.75^2 < 1.25^2 while norm rounds to 1.25.
    p32 = np.array(
        [[0.0, 0.0, 0.0], [np.nextafter(np.float32(1.0), np.float32(0.0)), np.float32(0.75), np.float32(0.0)]],
        dtype=np.float32,
    )
    radius = 1.25
    want_mask = np.linalg.norm(p32[:, None, :] - p32[None, :, :], axis=2) < radius
    got_mask = np.zeros((2, 2), dtype=bool)
    for rows, cols, m in lenses._neighbours(p32, radius):
        got_mask[np.ix_(rows, cols)] = m
    assert np.array_equal(got_mask, want_mask)

    # Large Grid (> _DIRECT_LIMIT) including exact ring-boundary distance (2, 2, 1) -> d = 3.
    rng = np.random.default_rng(99)
    pts = [(2.0, 2.0, 1.0), (0.3, 0.0, 0.0), (0.0, 0.4, 0.0)] + [tuple(v) for v in rng.uniform(-5.0, 5.0, (2200, 3))]
    grid = dc.Grid(pts, list(range(len(pts))), cell=1.0)
    queries = [(0.0, 0.0, 0.0)] + [tuple(v) for v in rng.uniform(-4.5, 4.5, (60, 3))]
    dists, idxs, counts = grid.nearest_arrays(queries, k=2)
    off = 0
    for qi, q in enumerate(queries):
        ref = grid.nearest(q, k=2)
        c = int(counts[qi])
        assert c == len(ref)
        for j in range(c):
            assert int(idxs[off + j]) == ref[j][1]
            if qi == 0:
                assert float(dists[off + j]) == ref[j][0]
            else:
                assert abs(float(dists[off + j]) - ref[j][0]) < 1e-12
        off += c


def test_digital_dash_blur_strip_boundary_and_visibility_tie():
    """digital_dash._blur matches naive float32 box blur across strip boundaries (> _BLUR_STRIP rows),
    and cockpit.visibility._raster breaks equal-depth ties identically across chunk boundaries."""
    import numpy as np

    from dsfforza.convert import digital_dash as dd
    from dsfforza.convert.cockpit import visibility as vis

    rng = np.random.default_rng(17)
    arr = rng.uniform(0.0, 1.0, (220, 64, 3)).astype(np.float32)
    weight = (rng.uniform(0.0, 1.0, (220, 64)) > 0.1).astype(np.float32)
    sigma = 1.5
    got = dd._blur(arr, weight, sigma)
    # Naive float32 Gaussian reference with exact same left-to-right sum order (no strip tiling).
    r = int(math.ceil(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2).astype(np.float32)
    buf = np.concatenate([arr * weight[..., None], weight[..., None]], axis=-1)
    p0 = np.pad(buf, ((r, r), (0, 0), (0, 0)))
    acc0 = np.zeros_like(buf)
    for t, kv in enumerate(k):
        acc0 += kv * p0[t : t + arr.shape[0]]
    p1 = np.pad(acc0, ((0, 0), (r, r), (0, 0)))
    acc1 = np.zeros_like(buf)
    for t, kv in enumerate(k):
        acc1 += kv * p1[:, t : t + arr.shape[1]]
    w_out = acc1[..., 3:4]
    ref = np.where(w_out > 0, acc1[..., :3] / np.where(w_out > 0, w_out, 1.0), 0.0).astype(np.float32)
    assert np.array_equal(got, ref)

    # Equal-depth tie spanning chunks: earlier triangle index must win regardless of tile size/order.
    parts = np.array(
        [
            [[0.0, 0.0, 0.5], [20.0, 0.0, 0.5], [0.0, 20.0, 0.5]],
            [[0.0, 0.0, 0.5], [4.0, 0.0, 0.5], [0.0, 4.0, 0.5]],
        ],
        dtype=np.float64,
    )
    depth = np.zeros(32 * 32, dtype=np.float64)
    ids = np.full(32 * 32, -1, dtype=np.int64)
    vis._raster(parts, np.array([10, 20], dtype=np.int64), 32, depth, ids=ids, chunk=4)
    # Tri 0 (large, owner 10) and Tri 1 (small, owner 20) share exact w=0.5 on [0..4, 0..4]:
    # smaller index (Tri 0, owner 10) wins every tied pixel.
    assert set(ids[ids >= 0].tolist()) == {10}


def test_pin_weight_negative_cell_boundaries():
    """DamagePlan._pin_weight with pre-gathered 27-neighbor cells matches exact distance across negative cells."""
    import math

    from dsfforza.convert.damage import plan as dp

    plan = dp.DamagePlan.__new__(dp.DamagePlan)
    plan._seam = {
        (-1, -1, -1): ((0, 1), (0, 2)),
        (-500, -500, -500): ((0, 1), (0, 2)),
    }
    plan._seam_paint = set(plan._seam)
    plan._border_motion = lambda _f: {}
    plan.report = {}
    plan._pin_near = plan._pin_map(None)
    plan._pin_cache = {}
    pts = [tuple(c / dp.POSITION_UNITS for c in k) for k in plan._seam]
    for p in ((0.0, 0.0, 0.0), (-0.01, -0.01, -0.01), (-0.12, -0.12, -0.12), (-0.5, -0.5, -0.5)):
        got = plan._pin_weight((0, 1), p)
        best = min(dp.SEAM_REACH, *(math.dist(p, q) for q in pts))
        t = best / dp.SEAM_REACH
        want = t * t * (3 - 2 * t)
        assert abs(got - want) < 1e-12


def test_group_seam_cells_matches_brute_force():
    """damage.plan._group_seam_cells produces identical connected components to pairwise search."""
    import math

    from dsfforza.convert.damage import plan as dp

    users = {
        (0, 0, 0): {(0, 1)},
        (2, 0, 0): {(0, 1)},  # same single panel: no union
        (5, 0, 0): {(0, 2)},  # within threshold 10 of (0,0,0) and (2,0,0)
        (14, 0, 0): {(0, 3)},  # within 10 of (5,0,0) -> chains
        (50, 50, 50): {(0, 1)},
        (58, 55, 50): {(0, 2)},  # dist sqrt(64+25) = 9.43 <= 10 -> union across cell boundary
        (100, 100, 100): {(0, 1), (0, 2)},
        (106, 106, 100): {(0, 1)},  # dist sqrt(72) = 8.49 <= 10 -> union with multi-panel vertex
    }
    thresh = 10.0

    def _components(parent: dict, keys) -> set[frozenset]:
        def find(k):
            while parent.get(k, k) != k:
                k = parent[k]
            return k

        groups: dict = {}
        for k in keys:
            r = find(k)
            groups.setdefault(r, set()).add(k)
        return {frozenset(g) for g in groups.values() if len(g) > 1}

    got_parent = dp._group_seam_cells(users, thresh)
    brute: dict = {}

    def _bf_find(k):
        while brute.get(k, k) != k:
            k = brute[k]
        return k

    keys = list(users)
    for i, a in enumerate(keys):
        for b in keys[i + 1 :]:
            if users[a] != users[b] and math.dist(a, b) <= thresh:
                ra, rb = _bf_find(a), _bf_find(b)
                if ra != rb:
                    brute[rb] = ra
    assert _components(got_parent, keys) == _components(brute, keys)


def test_trim_art_extreme_minmax_and_need_filter_match_full():
    """Extreme-triangle _ensure_ax_minmax and _tris_overlapping_need match full sampling."""
    import numpy as np

    from dsfforza.convert import trim_art

    rng = np.random.default_rng(123)
    occ = rng.uniform(-1.0, 1.0, (250, 3, 3))
    extra = np.array([[[-1.25, -0.1, -0.1], [-1.25, 0.1, -0.1], [-1.25, 0.0, 0.1]]])
    cands = rng.uniform(-0.8, 0.8, (40, 3, 3))

    views = trim_art._ordered_views()
    axis_vecs, _ = trim_art._unique_signed_axes(views)
    entry = {"occ": np.ascontiguousarray(occ, dtype=np.float64), "views": {}}
    got_mm = trim_art._ensure_ax_minmax(entry, axis_vecs)
    full_pts = trim_art._surface_points(occ, trim_art.VIEW_PIXEL * 0.7)
    pcols = (full_pts[:, 0], full_pts[:, 1], full_pts[:, 2])
    for idx, vec in enumerate(axis_vecs):
        p = trim_art._project_axis(full_pts, pcols, vec)
        assert got_mm[idx] == (float(p.min()), float(p.max()))

    # Verify fallback with _tris_overlapping_need actually runs, filters triangles,
    # and matches un-filtered fallback.
    trim_art._OCCLUDER_CACHE.clear()
    orig_filter = trim_art._tris_overlapping_need
    counts: list[tuple[int, int]] = []

    def _spy_filter(occ_c, *a, **kw):
        res = orig_filter(occ_c, *a, **kw)
        counts.append((len(occ_c), len(res)))
        return res

    try:
        trim_art._tris_overlapping_need = _spy_filter
        got_seen = trim_art.seen_from_outside(occ, cands, extra_occluders=extra)
        assert counts, "expected fallback path to invoke _tris_overlapping_need"
        assert any(kept < total for total, kept in counts), "expected filter to drop non-overlapping triangles"
        trim_art._OCCLUDER_CACHE.clear()
        trim_art._tris_overlapping_need = lambda occ_c, *_a, **_kw: occ_c
        want_seen = trim_art.seen_from_outside(occ, cands, extra_occluders=extra)
    finally:
        trim_art._tris_overlapping_need = orig_filter
        trim_art._OCCLUDER_CACHE.clear()
    assert np.array_equal(got_seen, want_seen)


def test_car_render_streaming_z_matches_batch_nearest():
    """car_render._raster_opaque (1x1 fast path, largest-first streaming, interior bias)
    matches batch _fragments + _nearest bit-for-bit, including equal-depth ties."""
    import numpy as np

    from dsfforza.game import car_render as cr

    rng = np.random.default_rng(31)
    width, height = 48, 32
    size = width * height
    # Mix of 1x1 tiny triangles, medium triangles, and an exact equal-depth tie.
    t_count = 60
    pos = rng.uniform(-1.0, 1.0, (t_count, 3, 3)).astype(np.float32)
    pos[0] = [[-0.5, -0.5, 0.0], [0.5, -0.5, 0.0], [0.0, 0.5, 0.0]]
    pos[1] = pos[0].copy()  # exact equal-depth tie with tri 0
    nrm = np.broadcast_to(np.array([0.0, 0.0, 1.0], np.float32), (t_count, 3, 3)).copy()
    uv = np.zeros((t_count, 3, 2), np.float32)
    ao = np.ones((t_count, 3), np.float32)
    mat = np.zeros(t_count, np.int32)
    mat[-4:] = 1  # glass triangles
    inside = np.zeros(t_count, bool)
    inside[25:45] = True
    mats = [
        cr.Material("paint", None, np.array([0.5, 0.2, 0.2], np.float32)),
        cr.Material("glass", None, np.array([0.1, 0.1, 0.1], np.float32)),
    ]
    scene = cr.Scene(pos, nrm, uv, ao, mat, mats, inside)
    view = cr._View(scene, cr.VANILLA_CAMERA, width, height)
    got = cr.rasterize(scene, view)

    # Independent batch reference using _fragments + _nearest.
    sx, sy, sz = view.project(scene.pos)
    ok = sz.min(axis=1) > 1e-3
    sw = np.where(ok[:, None], 1 / np.maximum(sz, 1e-3), 0)
    glass = scene.transparent
    opaque_t = np.flatnonzero(ok & ~glass)
    glass_t = np.flatnonzero(ok & glass)
    k, w, t = cr._fragments(sx[opaque_t], sy[opaque_t], sw[opaque_t], width, height)
    gk, gw, gt = cr._fragments(sx[glass_t], sy[glass_t], sw[glass_t], width, height)
    gt = glass_t[gt]
    centre = scene.pos.mean(axis=1)
    back = np.einsum("ni,ni->n", scene.nrm.mean(axis=1), centre - view.eye) > 0
    w = np.where(back[opaque_t[t]], w * (1 - cr.BACK_FACE_BIAS), w)
    kinds = np.array([m.kind for m in scene.materials])[scene.mat[gt]]
    glass_w = np.full(size, -np.inf, np.float32)
    np.maximum.at(glass_w, gk[kinds == "glass"], gw[kinds == "glass"])
    lens_w = np.full(size, -np.inf, np.float32)
    np.maximum.at(lens_w, gk[kinds == "lens"], gw[kinds == "lens"])
    bias = np.where(glass_w[k] > w, cr.INTERIOR_BIAS[0], cr.INTERIOR_BIAS[1])
    outside = ~scene.inside[opaque_t[t]]
    _, ext = cr._nearest(k[outside], w[outside], opaque_t[t][outside], size)
    lamp_mat = np.array([m.emissive for m in scene.materials] + [False])
    behind_lamp = lamp_mat[np.where(ext >= 0, scene.mat[np.maximum(ext, 0)], -1)]
    bias = np.where((lens_w[k] > w) | ((glass_w[k] > w) & behind_lamp[k]), cr.INTERIOR_LENS_BIAS, bias)
    w = np.where(scene.inside[opaque_t[t]], w * (1 - bias), w)
    want_depth, want_tri = cr._nearest(k, w, opaque_t[t], size)
    assert np.array_equal(got.tri >= 0, np.isfinite(got.depth))
    assert np.any(scene.inside[got.tri[got.tri >= 0]])
    assert np.array_equal(got.depth, want_depth)
    assert np.array_equal(got.tri, want_tri)


def test_wwise_reader_fast_take_and_curve_parity():
    """wwise_bank.Reader fast take/ref/curve paths match struct.unpack_from including error cases."""
    import struct

    from dsfforza.formats import wwise_bank as wb

    blob = struct.pack("<BIHfIBIIIBHffIffI", 7, 0x12345678, 0xABCD, 1.5, 9, 2, 3, 4, 5, 6, 2, 0.1, 0.2, 1, 0.3, 0.4, 2)
    r = wb.Reader(blob)
    assert r.take("B") == 7
    assert r.ref() == 0x12345678
    assert r.refs == [1]
    assert r.take("H") == 0xABCD
    assert r.take("f") == 1.5
    assert r.take("IBIIIBH") == (9, 2, 3, 4, 5, 6, 2)
    pts = r.curve(2)
    assert len(pts) == 2 and pts[0][2] == 1 and pts[1][2] == 2
    assert r.p == len(blob)
    # Out-of-bounds raises struct.error on both B and curve.
    for fn in (lambda: r.take("B"), lambda: r.curve(1)):
        try:
            fn()
        except struct.error:
            pass
        else:
            raise AssertionError("expected struct.error past end")


def test_glass_vectorized_slots_and_interior_regions_match_scalar():
    """glass._slot_ids_arr and _count_interior_regions match scalar _which_slot and _interior_region,
    including the 0.668..0.669 overlap between windscreen and side_front."""
    from collections import Counter

    import numpy as np

    from dsfforza.convert import glass

    rng = np.random.default_rng(55)
    uvs = rng.uniform(0.0, 1.0, (200, 3, 2))
    # Explicit boundary triangles: overlap between windscreen & side_front, interior blocks, stray.
    extra = np.array(
        [
            [[0.6685, 0.05], [0.6685, 0.06], [0.6685, 0.07]],  # in both windscreen and side_front
            [[0.05, 0.02], [0.06, 0.03], [0.07, 0.04]],  # surface block
            [[0.02, 0.15], [0.03, 0.16], [0.04, 0.17]],  # crack block
            [[0.08, 0.15], [0.09, 0.16], [0.10, 0.17]],  # shard_bright block
            [[0.20, 0.05], [0.25, 0.06], [0.30, 0.07]],  # windscreen slot
        ],
        dtype=np.float64,
    )
    all_uvs = np.concatenate([uvs, extra], axis=0)
    got_regions, got_stray = glass._count_interior_regions(all_uvs)
    want_regions: Counter[str] = Counter()
    want_stray = 0
    for tri in all_uvs.tolist():
        name = glass._interior_region([(u, v) for u, v in tri])
        if name is None:
            want_stray += 1
        else:
            want_regions[name] += 1
    assert got_stray == want_stray
    assert dict(got_regions) == dict(want_regions)


def test_chnk_mapped_preserves_buffered_reader_position():
    """chnk._mapped and MultiStream.mapped_part keep BufferedReader synchronized after mmap."""
    import tempfile
    from pathlib import Path

    from dsfforza.build.port_batch import MultiStream
    from dsfforza.formats import chnk

    payload = bytes((i * 37) & 0xFF for i in range(65536))
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "sample.bin"
        p.write_bytes(payload)
        with p.open("rb") as f:
            f.seek(20000)
            assert f.read(16) == payload[20000:20016]
            mm = chnk._mapped(f)
            assert mm is not None
            mm.close()
            f.seek(20000)
            assert f.read(17000) == payload[20000:37000]
        ms = MultiStream(p)
        try:
            ms.seek(20000)
            assert ms.read(16) == payload[20000:20016]
            mp = ms.mapped_part(20000)
            assert mp is not None
            mp[0].close()
            ms.seek(20000)
            assert ms.read(17000) == payload[20000:37000]
        finally:
            ms.close()


def _naive_tri_hit(sx, sy, sw, t_idx: int, px: float, py: float):
    import numpy as np

    ax, ay, bx, by, cx, cy = sx[t_idx, 0], sy[t_idx, 0], sx[t_idx, 1], sy[t_idx, 1], sx[t_idx, 2], sy[t_idx, 2]
    a = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if abs(a) <= 1e-12:
        return None
    l0 = ((bx - px) * (cy - py) - (by - py) * (cx - px)) / a
    l1 = ((cx - px) * (ay - py) - (cy - py) * (ax - px)) / a
    l2 = 1.0 - l0 - l1
    if l0 < 0 or l1 < 0 or l2 < 0:
        return None
    return np.float32(l0 * sw[t_idx, 0] + l1 * sw[t_idx, 1] + l2 * sw[t_idx, 2]), (l0, l1, l2)


def _naive_pixel_ref(cr, scene, sx, sy, sw, back, px_i: int, py_i: int):
    import numpy as np

    px, py = px_i + 0.5, py_i + 0.5
    glass_w = np.float32(-np.inf)
    lens_w = np.float32(-np.inf)
    for ti in (3, 4):
        h = _naive_tri_hit(sx, sy, sw, ti, px, py)
        if h is not None:
            if ti == 3:
                glass_w = max(glass_w, h[0])
            else:
                lens_w = max(lens_w, h[0])
    ext_d, ext_t = np.float32(-np.inf), -1
    for ti in (0, 1):
        h = _naive_tri_hit(sx, sy, sw, ti, px, py)
        if h is None:
            continue
        w32, (l0, l1, l2) = h
        m = scene.materials[scene.mat[ti]]
        if m.alpha_test:
            lam = np.array([l0, l1, l2]) * sw[ti]
            lam /= max(float(lam.sum()), 1e-12)
            uvp = (lam[:, None] * scene.uv[ti]).sum(axis=0)
            if cr._sample(m.texture, uvp[None])[0, 3] < 0.5:
                continue
        if back[ti]:
            w32 = np.float32(w32 * (1 - cr.BACK_FACE_BIAS))
        if w32 > ext_d or (w32 == ext_d and (ext_t < 0 or ti < ext_t)):
            ext_d, ext_t = w32, ti
    all_d, all_t = ext_d, ext_t
    h = _naive_tri_hit(sx, sy, sw, 2, px, py)
    if h is not None:
        w32 = np.float32(h[0] * (1 - cr.BACK_FACE_BIAS)) if back[2] else h[0]
        behind_lamp = ext_t >= 0 and scene.materials[scene.mat[ext_t]].emissive
        bias = cr.INTERIOR_BIAS[0] if glass_w > w32 else cr.INTERIOR_BIAS[1]
        if lens_w > w32 or (glass_w > w32 and behind_lamp):
            bias = cr.INTERIOR_LENS_BIAS
        biased = np.float32(float(w32) * (1.0 - bias))
        if biased > all_d:  # on a tie the exterior (triangle 0 or 1) wins
            all_d, all_t = biased, 2
    return all_d, all_t


def test_car_render_independent_naive_reference_alpha_lens_emissive():
    """Independent per-pixel naive reference (not sharing _iter_fragments) verifying
    alpha-tested occluders, emissive surfaces behind glass, lens bias, and 1x1 triangles."""
    import numpy as np

    from dsfforza.game import car_render as cr

    width, height = 24, 16
    alpha_tex = np.zeros((4, 4, 4), dtype=np.float32)
    alpha_tex[:, :2, :] = [1.0, 0.0, 0.0, 1.0]
    mats = [
        cr.Material("paint", None, np.array([0.4, 0.4, 0.4], np.float32)),
        cr.Material("textured", alpha_tex, np.array([1.0, 1.0, 1.0], np.float32), alpha_test=True),
        cr.Material("lights", None, np.array([1.0, 0.8, 0.2], np.float32), emissive=True),
        cr.Material("glass", None, np.array([0.1, 0.1, 0.1], np.float32)),
        cr.Material("lens", None, np.array([0.8, 0.1, 0.1], np.float32)),
    ]
    pos = np.array(
        [
            [[-0.8, -0.6, 0.0], [0.8, -0.6, 0.0], [0.0, 0.7, 0.0]],  # 0: exterior emissive lamp
            [[-0.8, -0.6, 0.1], [0.8, -0.6, 0.1], [0.0, 0.7, 0.1]],  # 1: exterior alpha-tested decal in front
            [[-0.8, -0.6, 0.05], [0.8, -0.6, 0.05], [0.0, 0.7, 0.05]],  # 2: interior surface behind glass
            [[-0.9, -0.7, 0.3], [0.9, -0.7, 0.3], [0.0, 0.8, 0.3]],  # 3: glass in front
            [[-0.3, -0.3, 0.35], [0.3, -0.3, 0.35], [0.0, 0.3, 0.35]],  # 4: lens in front
        ],
        dtype=np.float32,
    )
    nrm = np.broadcast_to(np.array([0.0, 0.0, 1.0], np.float32), pos.shape).copy()
    uv = np.array([[[0.0, 0.0], [1.0, 0.0], [0.5, 1.0]]] * len(pos), dtype=np.float32)
    ao = np.ones((len(pos), 3), np.float32)
    mat = np.array([2, 1, 0, 3, 4], np.int32)
    inside = np.array([False, False, True, False, False], bool)
    scene = cr.Scene(pos, nrm, uv, ao, mat, mats, inside)
    view = cr._View(scene, cr.Camera(0.0, 0.0, 2.0), width, height)
    got = cr.rasterize(scene, view)

    sx, sy, sz = view.project(scene.pos)
    sw = 1.0 / sz
    back = np.einsum("ni,ni->n", scene.nrm.mean(axis=1), scene.pos.mean(axis=1) - view.eye) > 0
    all_depth = np.full(width * height, -np.inf, np.float32)
    all_tri = np.full(width * height, -1, np.int64)
    for py_i in range(height):
        for px_i in range(width):
            all_depth[py_i * width + px_i], all_tri[py_i * width + px_i] = _naive_pixel_ref(
                cr, scene, sx, sy, sw, back, px_i, py_i
            )
    assert np.any(got.tri == 2)
    assert np.array_equal(got.depth, all_depth)
    assert np.array_equal(got.tri, all_tri)


def test_upvh_extract_uid_bounds_and_wwise_truncated_curve_cursor():
    """_extract_child_uid_from_buf respects res_size bounds against neighboring resources,
    and wwise_bank.Reader.curve advances cursor over complete points before raising on EOF."""
    import struct

    from dsfforza.formats import chnk, upvh
    from dsfforza.formats import wwise_bank as wb

    # Malformed chunk inside a coalesced buffer whose child offset points past res_size into neighbor bytes.
    hdr = chnk.HEADER.pack(chnk.MAGIC, 64, 1, 3) + chnk.ENTRY.pack(b"SBBH", 48, 0, 0, 0, 0, 8)
    neighbor = b"\xaa\xbb\xcc\xdd\xee\xff\x11\x22" * 4
    buf = hdr + neighbor
    assert upvh._extract_child_uid_from_buf(buf, 0, b"SBBH", res_size=len(hdr)) is None
    assert upvh._extract_child_uid_from_buf(buf, 0, b"SBBH", res_size=len(buf)) == neighbor[:8]

    # Truncated curve: 1 complete 12-byte point + 5 trailing bytes -> cursor advances by 12 before struct.error.
    r = wb.Reader(struct.pack("<ffI", 1.0, 2.0, 3) + b"\x00" * 5)
    try:
        r.curve(2)
    except struct.error:
        assert r.p == 12
    else:
        raise AssertionError("expected struct.error on truncated curve")


def test_decimate_section_matches_reference():
    """Vectorized decimate_section preserves exact first-seen pool order, collapsed-tri pool entries, and arrays."""
    import copy

    import numpy as np

    from dsfforza.convert.cockpit.visibility import decimate_section
    from dsfforza.formats import carbin

    rng = np.random.default_rng(17)
    verts = [
        carbin.Vertex(
            position=(float(p[0]), float(p[1]), float(p[2])),
            uv0=(float(u[0]), float(u[1])),
            uv1=(0.0, 0.0),
            normal=(float(n[0]), float(n[1]), float(n[2])),
            extra=bytes([i % 256, 0, 0, 0]),
        )
        for i, (p, u, n) in enumerate(
            zip(rng.uniform(-0.02, 0.02, (40, 3)), rng.uniform(0, 1, (40, 2)), rng.uniform(-1, 1, (40, 3)), strict=True)
        )
    ]
    sub0 = carbin.SubSection("mat_a", 0, 4, (0.0,) * 8, rng.integers(0, 40, 90).tolist())
    sub1 = carbin.SubSection("mat_b", 0, 4, (0.0,) * 8, rng.integers(0, 40, 60).tolist())
    sub_lod1 = carbin.SubSection("mat_c", 1, 4, (0.0,) * 8, [0, 1, 2])
    sec = carbin.Section("dash", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), [], verts, [sub0, sub1, sub_lod1])

    for cell in (0.004, 0.015, 0.0001):
        got = decimate_section(sec, cell)
        # Reference scalar implementation.
        ref_pool, ref_subs = [], []
        for sub in sec.subsections:
            if sub.lod != 0:
                ref_subs.append(sub)
                continue
            reps, tris = {}, []
            for t in sub.triangles():
                ids = []
                for i in t:
                    v = verts[i]
                    key = (tuple(round(c / cell) for c in v.position), tuple(round(c * 2) for c in v.normal))
                    if key not in reps:
                        reps[key] = len(ref_pool)
                        ref_pool.append(v)
                    ids.append(reps[key])
                if len(set(ids)) == 3:
                    tris.append(tuple(ids))
            s2 = copy.copy(sub)
            s2.index_type = 4
            s2.indices = [i for t in tris for i in t]
            ref_subs.append(s2)
        assert [v.position for v in got.lod0_vertices] == [v.position for v in ref_pool]
        assert [s.indices for s in got.subsections] == [s.indices for s in ref_subs]
        pos, nrm, _, _, ao = carbin.pool_arrays(got.lod0_vertices)
        assert pos.shape == (len(ref_pool), 3)
        assert nrm.shape == (len(ref_pool), 3)
        assert ao is not None and len(ao) == len(ref_pool)


def test_dash_curves_batch_and_cropped_and_mesh_frag_cache():
    """Batched Loop-Blinn curve rasterizer, render_cropped, and _mesh_layer frag cache match reference."""
    import numpy as np

    from dsfforza.convert import dash_scene as ds

    # 1. _rasterize_curves_batch matches scalar rasterize_curve bit-for-bit.
    rng = np.random.default_rng(19)
    pts = rng.uniform(0.0, 40.0, (25, 3, 2))
    uv = np.broadcast_to(np.array([[-1.0, 1.0], [0.0, -1.0], [1.0, 1.0]], np.float64), (25, 3, 2)).copy()
    ref_cov = np.zeros((44, 44), np.float32)
    for p, u in zip(pts, uv, strict=True):
        ds.rasterize_curve(ref_cov, p, u)
    got_cov = np.zeros((44, 44), np.float32)
    ds._rasterize_curves_batch(got_cov, pts, uv)
    assert np.array_equal(got_cov, ref_cov)

    # 2. _mesh_layer fragment cache produces identical output when scrolling tex (pu, pv) changes.
    mesh = {
        "verts": [
            (-40.0, -30.0, 0.0, 0.0, 0.0, 1.0),
            (40.0, -30.0, 0.0, 1.0, 0.0, 1.0),
            (40.0, 30.0, 0.0, 1.0, 1.0, 1.0),
            (-40.0, 30.0, 0.0, 0.0, 1.0, 1.0),
        ],
        "tris": [(0, 1, 2), (0, 2, 3)],
    }
    img = rng.uniform(0.0, 1.0, (16, 16, 4)).astype(np.float32)
    m = np.eye(4, dtype=np.float64)
    qc = ds.QuadCache()
    cv = ds.Canvas(320, ss=1, cache=qc)
    l1 = cv._mesh_layer(m, (1.0, 0.8, 0.2, 1.0), 1.0, ("xform", img, (0.0, 0.0, 1.0, 1.0)), mesh)
    assert len(qc.layers) == 1
    l2 = cv._mesh_layer(m, (1.0, 0.8, 0.2, 1.0), 1.0, ("xform", img, (0.25, 0.1, 1.0, 1.0)), mesh)
    assert len(qc.layers) == 1  # geometry cache hit despite changed (pu, pv)
    mesh_uncached = {"verts": list(mesh["verts"]), "tris": list(mesh["tris"])}
    l2_ref = ds.Canvas(320, ss=1)._mesh_layer(
        m, (1.0, 0.8, 0.2, 1.0), 1.0, ("xform", img, (0.25, 0.1, 1.0, 1.0)), mesh_uncached
    )
    assert l1[0] == "sparse" and l2[0] == "sparse"
    for a, b in zip(l2[1:], l2_ref[1:], strict=True):
        assert np.array_equal(a, b)

    # 3. render_cropped matches full render + _bbox bit-for-bit on a small quad inside a huge canvas.
    class _FakeDash:
        quad_cache = None

        def drawables(self):
            return [("quad", m, (0.9, 0.4, 0.2, 1.0), 1.0, img, None, 7, 0)]

    fake = _FakeDash()
    full_img = np.asarray(ds.render(fake, 640, keep=lambda i: i == 7, alpha=True, ss=2))
    ys, xs = np.nonzero((full_img[..., 3] / 255.0) > 0.02)
    want_box = (int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1)
    want_crop = full_img[want_box[2] : want_box[3], want_box[0] : want_box[1]]
    got_box, got_crop = ds.render_cropped(fake, 640, keep=lambda i: i == 7, ss=2)
    assert got_box == want_box
    assert np.array_equal(got_crop, want_crop)


def test_wheel_skies_cache_ignores_blur_disc_section():
    """wheel_skies cache key ignores blur-disc-only sections so LOD retries reuse sky AO."""
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert.forza2dsf import wheels
    from dsfforza.formats import carbin

    verts = [
        carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)),
        carbin.Vertex((0.0, 0.2, 0.0), (1.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)),
        carbin.Vertex((0.0, 0.0, 0.2), (0.0, 1.0), (0.0, 0.0), (1.0, 0.0, 0.0)),
    ]
    rim = carbin.Section(
        "wheel",
        (0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 1.0),
        verts,
        [],
        [carbin.SubSection("rim", 3, 4, (0.0,) * 8, [0, 1, 2])],
    )
    blur1 = carbin.Section(
        "blur_disc",
        (0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 1.0),
        verts,
        [],
        [carbin.SubSection(fm.WHEEL_BLUR_TECHNIQUE, 3, 4, (0.0,) * 8, [0, 1, 2])],
    )
    blur2 = carbin.Section(
        "blur_disc",
        (0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 1.0),
        verts,
        [],
        [carbin.SubSection(fm.WHEEL_BLUR_TECHNIQUE, 4, 4, (0.0,) * 8, [0, 1, 2])],
    )
    wheels._wheel_sky_cache.clear()
    out1 = wheels.wheel_skies([rim, blur1], 3)
    out2 = wheels.wheel_skies([rim, blur2], 3)
    assert out1 is out2


def test_pr666_review_regressions():
    """Verify float32 glyph rounding, _VertexPool mutation/pickle, _fit_rim exact parity, and buf_rect validation."""
    import pickle
    from types import SimpleNamespace

    import numpy as np

    from dsfforza.convert import dash_scene as ds
    from dsfforza.formats import carbin

    # 1. float32 glyph vertex arithmetic matches scalar NumPy 2 rounding (0.75 * 85.666664f == 64.25f).
    verts_f32 = np.array(
        [[85.666664, 10.0, 0.0, 0.0], [90.0, 10.0, 0.0, 0.0], [85.666664, 20.0, 0.0, 0.0]], dtype=np.float32
    )
    glyph = SimpleNamespace(verts=verts_f32, tris=np.array([[0, 1, 2]], dtype=np.int32), advance=10.0)
    font = SimpleNamespace(glyphs={ord("8"): glyph})
    dash = SimpleNamespace(assets=SimpleNamespace(font=lambda _n: font))
    elem = SimpleNamespace(props={"font": "f", "size": 0.75, "tracking": 0.0, "halign": 0, "valign": 0})
    tris_px, _, _ = ds._text_geometry(1.0, 0.0, 0.0, dash, np.eye(4), "8", elem, {})
    want_x0 = float(0.0 + verts_f32[0, 0] * 0.75) + ds.PRES_W / 2
    assert tris_px[0, 0, 0] == want_x0

    # 2. Canvas rejects unaligned / out-of-bounds buf_rect.
    try:
        ds.Canvas(320, ss=2, buf_rect=(1, 21, 0, 20))
    except ValueError:
        pass
    else:
        raise AssertionError("unaligned buf_rect should raise ValueError")

    # 3. _VertexPool supports mutation with array invalidation and pickle round-trip.
    pos = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], dtype=np.float64)
    nrm = np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    uv = np.zeros((2, 2), dtype=np.float64)
    pool = carbin._VertexPool(None, (pos, nrm, uv, uv, None))
    rt = pickle.loads(pickle.dumps(pool))
    assert rt == pool
    v_new = carbin.Vertex((9.0, 8.0, 7.0), (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0))
    pool.append(v_new)
    assert len(pool) == 3 and pool._arrays is None
    pa = carbin.pool_arrays(pool)
    assert pa[0].shape == (3, 3) and pa[0][2, 0] == 9.0

    # 4. _fit_rim matches exact scalar Python 3.13 sum() reference bit-for-bit.


def test_pr666_rim_and_decimate_regressions():
    """Verify _fit_rim exact compensated-sum parity and decimate_section overflow/empty handling."""
    import numpy as np

    from dsfforza.convert.cockpit import geometry as cgeom
    from dsfforza.convert.cockpit import visibility as cvis
    from dsfforza.formats import carbin

    rng = np.random.default_rng(77)
    pts = [tuple(row) for row in rng.uniform(-0.5, 0.5, (120, 3)).tolist()]
    axis = cgeom._norm((0.3, 0.4, 0.85))
    about = (0.01, -0.02, 0.03)
    got = cgeom._fit_rim(pts, axis, about)
    u = cgeom._norm(cgeom._cross(axis, (1, 0, 0)) if abs(axis[0]) < 0.9 else cgeom._cross(axis, (0, 1, 0)))
    v = cgeom._cross(axis, u)
    r0 = []
    for p in pts:
        d = cgeom._sub(p, about)
        al = cgeom._dot(d, axis)
        r0.append(float(np.sqrt(max(0.0, cgeom._dot(d, d) - al * al))))
    rmax = max(r0)
    rim_ref = [p for p, r in zip(pts, r0, strict=True) if r >= 0.75 * rmax]
    us_r = [cgeom._dot(p, u) for p in rim_ref]
    vs_r = [cgeom._dot(p, v) for p in rim_ref]
    depth_r = sum(cgeom._dot(p, axis) for p in rim_ref) / len(rim_ref)
    ctr_r = cgeom._add(
        cgeom._add(cgeom._scale(u, (min(us_r) + max(us_r)) / 2), cgeom._scale(v, (min(vs_r) + max(vs_r)) / 2)),
        cgeom._scale(axis, depth_r),
    )
    rc_r = []
    for p in rim_ref:
        d = cgeom._sub(p, ctr_r)
        al = cgeom._dot(d, axis)
        rc_r.append(float(np.sqrt(max(0.0, cgeom._dot(d, d) - al * al))))
    assert got == (ctr_r, axis, sum(rc_r) / len(rim_ref), rim_ref)

    # 5. decimate_section handles extreme small cell overflow cleanly via scalar fallback, and normalizes empty LOD0.
    vtx = [
        carbin.Vertex((0.1, 0.2, 0.3), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((0.2, 0.2, 0.3), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((0.1, 0.3, 0.3), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)),
    ]
    sec = carbin.Section(
        "s", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], vtx, [carbin.SubSection("m", 0, 4, (0.0,) * 8, [0, 1, 2])]
    )
    dec = cvis.decimate_section(sec, 1e-20)
    assert len(dec.lod0_vertices) == 3 and dec.subsections[0].indices == [0, 1, 2]
    sec_empty = carbin.Section(
        "s", (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, [], [], [carbin.SubSection("m", 0, 5, (0.0,) * 8, [])]
    )
    dec_e = cvis.decimate_section(sec_empty, 0.01)
    assert dec_e.subsections[0].index_type == 4 and dec_e.subsections[0].indices == []
