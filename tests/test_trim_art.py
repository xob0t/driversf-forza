"""trim_art.triangle_cells gives what its np.mgrid form gave (kept here as the reference).

uv run python tests/test_trim_art.py      # or every test: uv run python -m tests
"""

from __future__ import annotations

import math
import random

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert import trim_art
from dsfforza.formats import carbin


def _triangle_cells_reference(shape, pts):
    """The original, with np.mgrid."""
    height, width = shape[:2]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    if not all(math.isfinite(c) for c in xs + ys):
        return np.zeros(0, dtype=int), np.zeros(0, dtype=int)
    x0, x1 = max(0, int(math.floor(min(xs)))), min(width, int(math.ceil(max(xs))) + 1)
    y0, y1 = max(0, int(math.floor(min(ys)))), min(height, int(math.ceil(max(ys))) + 1)
    area = (xs[1] - xs[0]) * (ys[2] - ys[0]) - (ys[1] - ys[0]) * (xs[2] - xs[0])
    if x0 < x1 and y0 < y1 and abs(area) > 1e-12:
        gy, gx = np.mgrid[y0:y1, x0:x1] + 0.5
        w0 = ((xs[1] - gx) * (ys[2] - gy) - (ys[1] - gy) * (xs[2] - gx)) / area
        w1 = ((xs[2] - gx) * (ys[0] - gy) - (ys[2] - gy) * (xs[0] - gx)) / area
        inside = (w0 >= 0) & (w1 >= 0) & (w0 + w1 <= 1)
        if inside.any():
            iy, ix = np.nonzero(inside)
            return iy + y0, ix + x0
    points = list(zip(xs, ys)) + [(sum(xs) / 3, sum(ys) / 3)]
    return (
        np.array([min(height - 1, max(0, int(y))) for _, y in points], dtype=int),
        np.array([min(width - 1, max(0, int(x))) for x, _ in points], dtype=int),
    )


def test_triangle_cells_match_the_mgrid_form():
    rng = random.Random(3)
    cases = [
        [(1.5, 1.5), (1.5, 1.5), (1.5, 1.5)],  # no area: corners and centroid
        [(float("nan"), 0.0), (0.0, 0.0), (1.0, 1.0)],  # non-finite: nothing
    ]
    for _ in range(3000):
        cx, cy, size = rng.uniform(-5, 260), rng.uniform(-5, 130), rng.choice((0.3, 1, 3, 10, 40))
        cases.append([(cx + rng.uniform(-size, size), cy + rng.uniform(-size, size)) for _ in range(3)])
    for pts in cases:
        (ys, xs), (ry, rx) = trim_art.triangle_cells((128, 256), pts), _triangle_cells_reference((128, 256), pts)
        assert ys.tolist() == ry.tolist() and xs.tolist() == rx.tolist() and ys.dtype == ry.dtype


def _surface_points_reference(tris, spacing: float):
    """The original, out of place."""
    if len(tris) == 0:
        return np.zeros((0, 3))
    lengths = np.linalg.norm(tris - np.roll(tris, -1, axis=1), axis=2)
    k = lengths.argmax(1)
    rows = np.arange(len(tris))
    a, b, c = tris[rows, k], tris[rows, (k + 1) % 3], tris[rows, (k + 2) % 3]
    base = lengths[rows, k]
    height = np.linalg.norm(np.cross(b - a, c - a), axis=1) / np.maximum(base, 1e-12)
    k1 = np.clip(np.ceil(base / spacing), 1, 400).astype(np.int64)
    k2 = np.clip(np.ceil(height / spacing), 1, 400).astype(np.int64)
    counts = (k1 + 1) * (k2 + 1)
    tri = np.repeat(rows, counts)
    local = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
    s = (local % (k1 + 1)[tri]) / k1[tri]
    t = (local // (k1 + 1)[tri]) / k2[tri]
    s, t = s[:, None], t[:, None]
    return (1 - t) * (a[tri] + s * (b[tri] - a[tri])) + t * c[tri]


def _seen_from_outside_reference(occluders, candidates):
    """The original depth buffers (minimum.at on fresh arrays, the hole fill by np.min)."""
    if len(candidates) == 0:
        return np.zeros(0, bool)
    surface = np.concatenate(
        [_surface_points_reference(occluders, trim_art.VIEW_PIXEL * 0.7), candidates.reshape(-1, 3)]
    )
    centroid = candidates.mean(1, keepdims=True)
    probes = np.concatenate([centroid, candidates + (centroid - candidates) * 0.25], axis=1)
    seen = np.zeros(len(candidates), bool)
    for d in trim_art._view_directions():
        d = np.array(d)
        up = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.99 else np.array([0.0, 0.0, 1.0])
        right = np.cross(up, d)
        right /= np.linalg.norm(right)
        up = np.cross(d, right)
        sx, sy, depth = surface @ right, surface @ up, -(surface @ d)
        x0, y0 = sx.min(), sy.min()
        w = int((sx.max() - x0) / trim_art.VIEW_PIXEL) + 1
        h = int((sy.max() - y0) / trim_art.VIEW_PIXEL) + 1
        ix = ((sx - x0) / trim_art.VIEW_PIXEL).astype(int)
        iy = ((sy - y0) / trim_art.VIEW_PIXEL).astype(int)
        buffer = np.full(w * h, np.inf)
        np.minimum.at(buffer, iy * w + ix, depth)
        buffer = buffer.reshape(h, w)
        holes = np.isinf(buffer)
        if holes.any():
            padded = np.pad(buffer, 1, constant_values=np.inf)
            near = np.min([padded[dy : dy + h, dx : dx + w] for dy in range(3) for dx in range(3)], axis=0)
            buffer[holes] = near[holes]
        todo = ~seen
        p = probes[todo].reshape(-1, 3)
        px = np.clip(((p @ right - x0) / trim_art.VIEW_PIXEL).astype(int), 0, w - 1)
        py = np.clip(((p @ up - y0) / trim_art.VIEW_PIXEL).astype(int), 0, h - 1)
        visible = -(p @ d) <= buffer[py, px] + trim_art.VIEW_SLACK
        seen[np.flatnonzero(todo)] = visible.reshape(-1, probes.shape[1]).any(1)
        if seen.all():
            break
    return seen


def _scene(rng, n: int):
    """A box-shaped shell of n random triangles, with some inside it."""
    centres = rng.uniform(-1, 1, (n, 1, 3)) * np.array([0.9, 0.5, 2.0])
    outer = rng.random(n) < 0.7
    centres[outer] /= np.abs(centres[outer] / np.array([0.9, 0.5, 2.0])).max(axis=2, keepdims=True)
    return centres + rng.normal(0, 0.08, (n, 3, 3))


def test_seen_from_outside_matches_the_original_buffers():
    rng = np.random.default_rng(4)
    for n in (1, 60, 400):
        occluders = _scene(rng, n)
        assert (
            trim_art._surface_points(occluders, 0.014).tobytes()
            == _surface_points_reference(occluders, 0.014).tobytes()
        )
        candidates = occluders[rng.random(n) < 0.5]
        assert (
            trim_art.seen_from_outside(occluders, candidates) == _seen_from_outside_reference(occluders, candidates)
        ).all()
    assert len(trim_art.seen_from_outside(_scene(rng, 5), np.zeros((0, 3, 3)))) == 0


def _rows(n: int, grey: int, high: int, low: int, alpha: int = 255) -> np.ndarray:
    """n texel rows as triangles_texels gives them from with_contrast: RGBA, the
    window's largest and smallest luminance."""
    return np.tile(np.array([grey, grey, grey, alpha, high, low], dtype=np.int64), (n, 1))


def test_a_picture_split_over_triangles_goes_whole():
    from dsfforza.formats import carbin

    # The F40's engine picture: one quad of four triangles round a centre vertex, two with
    # detail past DETAIL_MIN_LEVEL and two just short; and a lone dark triangle apart.
    corners = [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1), (0.5, 0, 0.5), (3, 0, 0), (4, 0, 0), (3, 0, 1)]
    pool = [carbin.Vertex(p, (p[0] / 4, p[2]), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in corners]
    tris = [[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4], [5, 6, 7]]
    rows = [_rows(40, 19, 18, 7), _rows(40, 58, 112, 40), _rows(40, 28, 35, 13), _rows(40, 41, 56, 22)]
    rows.append(_rows(40, 20, 24, 10))
    every = np.concatenate(rows)
    offsets = np.arange(0, 41 * 5, 40)[:6]
    classes = [trim_art.classify_texels("frame", r) for r in rows]
    assert classes == [None, trim_art.DETAIL, None, trim_art.DETAIL, None]
    assert [len(c) for c in sorted(trim_art.uv_charts(pool, tris), key=len)] == [1, 4]
    trim_art.whole_charts(classes, pool, tris, every, offsets, "frame", 1.0, fm.NODAMAGE)
    assert classes == [trim_art.DETAIL] * 4 + [None]
    # A chart that is mostly flat black with one triangle of detail stays as it was.
    flat = [_rows(40, 19, 18, 7), _rows(40, 58, 112, 40), _rows(40, 19, 18, 7), _rows(40, 19, 18, 7)]
    classes = [trim_art.classify_texels("frame", r) for r in flat]
    trim_art.whole_charts(classes, pool, tris[:4], np.concatenate(flat), offsets[:5], "frame", 1.0, fm.NODAMAGE)
    assert classes == [None, trim_art.DETAIL, None, None]


# --- local_contrast separable window equivalence -----------------------------------------


def _local_contrast_reference(image):
    """The original: the window's max and min over all its offsets."""
    lum = np.rint(image[..., :3].astype(np.float64) @ (0.299, 0.587, 0.114)).astype(np.int64)
    opaque = image[..., 3] >= trim_art.ALPHA_OPAQUE
    r = trim_art.DETAIL_WINDOW // 2
    hi_src = np.where(opaque, lum, -1)
    lo_src = np.where(opaque, lum, 256)
    hi, lo = hi_src.copy(), lo_src.copy()
    padded_hi = np.pad(hi_src, r, mode="edge")
    padded_lo = np.pad(lo_src, r, mode="edge")
    h, w = lum.shape
    for dy in range(trim_art.DETAIL_WINDOW):
        for dx in range(trim_art.DETAIL_WINDOW):
            hi = np.maximum(hi, padded_hi[dy : dy + h, dx : dx + w])
            lo = np.minimum(lo, padded_lo[dy : dy + h, dx : dx + w])
    hi = np.where(hi < 0, lum, hi)
    lo = np.where(lo > 255, lum, lo)
    return np.stack((hi, lo), axis=-1)


def test_local_contrast_matches_the_window_loop():
    rng = np.random.default_rng(13)
    for h, w in ((1, 1), (1, 7), (3, 2), (17, 33), (128, 64)):
        image = rng.integers(0, 256, (h, w, 4), dtype=np.uint8)
        image[..., 3] = np.where(rng.random((h, w)) < 0.4, 0, 255)
        got, want = trim_art.local_contrast(image), _local_contrast_reference(image)
        assert got.dtype == want.dtype and np.array_equal(got, want), (h, w)
        image[..., 3] = 0
        assert np.array_equal(trim_art.local_contrast(image), _local_contrast_reference(image))


# --- seen_from_outside view-order equivalence --------------------------------------------


def _seen_reference(occluders, candidates):
    """The original: the views in _view_directions' order, each projected afresh."""
    if len(candidates) == 0:
        return np.zeros(0, bool)
    surface = np.concatenate(
        [trim_art._surface_points(occluders, trim_art.VIEW_PIXEL * 0.7), candidates.reshape(-1, 3)]
    )
    centroid = candidates.mean(1, keepdims=True)
    probes = np.concatenate([centroid, candidates + (centroid - candidates) * 0.25], axis=1)
    seen = np.zeros(len(candidates), bool)
    for d in trim_art._view_directions():
        d = np.array(d)
        up = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.99 else np.array([0.0, 0.0, 1.0])
        right = np.cross(up, d)
        right /= np.linalg.norm(right)
        up = np.cross(d, right)
        sx, sy, depth = surface @ right, surface @ up, surface @ d
        np.negative(depth, out=depth)
        x0, y0 = sx.min(), sy.min()
        w = int((sx.max() - x0) / trim_art.VIEW_PIXEL) + 1
        h = int((sy.max() - y0) / trim_art.VIEW_PIXEL) + 1
        sx -= x0
        sx /= trim_art.VIEW_PIXEL
        sy -= y0
        sy /= trim_art.VIEW_PIXEL
        flat = sy.astype(int)
        flat *= w
        flat += sx.astype(int)
        buffer = np.full(w * h, np.inf)
        np.minimum.at(buffer, flat, depth)
        buffer = buffer.reshape(h, w)
        holes = np.isinf(buffer)
        if holes.any():
            padded = np.pad(buffer, 1, constant_values=np.inf)
            near = padded[:h, :w].copy()
            for dy, dx in ((dy, dx) for dy in range(3) for dx in range(3) if dy or dx):
                np.minimum(near, padded[dy : dy + h, dx : dx + w], out=near)
            buffer[holes] = near[holes]
        todo = ~seen
        p = probes[todo].reshape(-1, 3)
        px = np.clip(((p @ right - x0) / trim_art.VIEW_PIXEL).astype(int), 0, w - 1)
        py = np.clip(((p @ up - y0) / trim_art.VIEW_PIXEL).astype(int), 0, h - 1)
        visible = -(p @ d) <= buffer[py, px] + trim_art.VIEW_SLACK
        seen[np.flatnonzero(todo)] = visible.reshape(-1, probes.shape[1]).any(1)
        if seen.all():
            break
    return seen


def _box_shell_scene(rng, n):
    shell = []
    for axis in range(3):
        for side in (-1.0, 1.0):
            u, v = [a for a in range(3) if a != axis]
            for i in range(n):
                for j in range(n):
                    q = np.zeros((4, 3))
                    q[:, axis] = side
                    q[:, u] = -1 + 2 * np.array([i, i + 1, i + 1, i]) / n
                    q[:, v] = -1 + 2 * np.array([j, j, j + 1, j + 1]) / n
                    shell += [q[[0, 1, 2]], q[[0, 2, 3]]]
    loose = rng.uniform(-1.4, 1.4, (3 * n, 1, 3)) + rng.normal(0, 0.03, (3 * n, 3, 3))
    return np.concatenate([np.array(shell), loose]) * (2.0, 0.7, 1.0), len(shell)


def test_seen_from_outside_matches_the_original():
    rng = np.random.default_rng(23)
    hidden = seen = 0
    for n in (1, 3, 6, 10, 16):
        tris, shell = _box_shell_scene(rng, n)
        for candidates in (tris[shell:], tris[rng.random(len(tris)) < 0.3]):
            got = trim_art.seen_from_outside(tris, candidates)
            want = _seen_reference(tris, candidates)
            assert np.array_equal(got, want), n
            seen += int(want.sum())
            hidden += int((~want).sum())
    assert seen > 50 and hidden > 20, (seen, hidden)
    assert trim_art.seen_from_outside(tris, np.zeros((0, 3, 3))).shape == (0,)


# --- batched triangles_cells / triangles_texels / texel_points equivalence ---------------


def _random_triangles(rng, n, width, height):
    kind = rng.integers(0, 8, n)
    a = rng.uniform(-0.2, 1.2, (n, 2)) * (width, height)
    size = np.where(kind[:, None] < 2, 0.3, np.where(kind[:, None] < 5, 4.0, 40.0))
    pts = a[:, None] + rng.normal(0, 1, (n, 3, 2)) * size[:, :, None]
    pts[kind == 5, 2] = pts[kind == 5, 0]
    pts[kind == 6] = np.round(pts[kind == 6])
    pts[kind == 7, :, 1] = pts[kind == 7, :1, 1] + 1e-13 * rng.normal(size=(int((kind == 7).sum()), 3))
    pts[rng.random(n) < 0.02, rng.integers(0, 3), 0] = np.nan
    pts[rng.random(n) < 0.01, 1, 1] = np.inf
    pts[rng.random(n) < 0.01] *= 1e17
    return pts


def test_triangles_cells_match_triangle_cells():
    rng = np.random.default_rng(11)
    for case in range(12):
        width, height = int(rng.choice([1, 7, 64, 512])), int(rng.choice([1, 9, 64, 256]))
        pts = _random_triangles(rng, int(rng.choice([0, 1, 3, 400, 3000])), width, height)
        chunk, one_by_one = trim_art.CELLS_CHUNK, trim_art.CELLS_ONE_BY_ONE
        try:
            if case == 3:
                trim_art.CELLS_CHUNK = 50
            trim_art.CELLS_ONE_BY_ONE = (256, 0, 10**9)[case % 3]
            rows, cols, offsets = trim_art.triangles_cells((height, width), pts)
        finally:
            trim_art.CELLS_CHUNK, trim_art.CELLS_ONE_BY_ONE = chunk, one_by_one
        assert len(offsets) == len(pts) + 1 and offsets[0] == 0
        for k, tri in enumerate(pts):
            want_y, want_x = trim_art.triangle_cells((height, width), [tuple(map(float, p)) for p in tri])
            got = slice(offsets[k], offsets[k + 1])
            assert np.array_equal(rows[got], want_y) and np.array_equal(cols[got], want_x), (case, k, tri)
        assert offsets[-1] == len(rows) == len(cols)


def test_triangles_texels_match_triangle_texels():
    rng = np.random.default_rng(5)
    image = rng.integers(0, 256, (32, 48, 6))
    pts = _random_triangles(rng, 500, 48, 32)
    every, offsets = trim_art.triangles_texels(image, pts)
    for k, tri in enumerate(pts):
        want = trim_art.triangle_texels(image, [tuple(map(float, p)) for p in tri])
        got = every[offsets[k] : offsets[k + 1]]
        assert got.dtype == want.dtype and np.array_equal(got, want)


def test_texel_points_as_per_vertex():
    rng = np.random.default_rng(2)
    pool = [
        carbin.Vertex((0.0, 0.0, 0.0), tuple(rng.uniform(-2, 2, 2)), (0.0, 0.0), (0.0, 1.0, 0.0)) for _ in range(50)
    ]
    tris = [tuple(int(i) for i in rng.integers(0, 50, 3)) for _ in range(80)]
    m = fm.SubMaterial("misc", fm.TRIM, fm.NODAMAGE, "textured", (0.25, 0.7, -0.1, 1.3), (0, 0, 1, 1))
    pts = trim_art.texel_points(m, pool, tris, 512, 256)
    for k, tri in enumerate(tris):
        want = [((u := m.uv(pool[i].uv0))[0] * 512, u[1] * 256) for i in tri]
        assert [tuple(p) for p in pts[k].tolist()] == want
    assert trim_art.texel_points(m, pool, [], 512, 256).shape == (0, 3, 2)
    assert not math.isnan(pts.sum())


def test_lod_triangles_per_pool():
    rng = np.random.default_rng(9)
    pool = [carbin.Vertex(tuple(rng.normal(size=3)), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for _ in range(30)]
    lod0 = [carbin.Vertex(tuple(rng.normal(size=3)), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for _ in range(30)]
    subs = [
        carbin.SubSection(name, lod, 4, (0, 1, 0, 1, 0, 1, 0, 1), [int(i) for i in rng.integers(0, 30, 3 * n)])
        for name, lod, n in (("misc", 1, 5), ("glass", 1, 4), ("frame", 1, 3), ("misc", 0, 2), ("misc", 3, 1))
    ]
    sections = [carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), pool, lod0, subs)]
    got = trim_art.lod_triangles(sections, 1)
    want = np.concatenate(
        [np.array([[pool[i].position for i in t] for t in sub.triangles()]) for sub in (subs[0], subs[2])]
    )
    assert np.array_equal(got, want)
