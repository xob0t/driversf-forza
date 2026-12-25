"""Geometry cutouts for the baseline audit and materials without native alpha testing.

Exterior badges and emblems now use the GPU path in decals.py.

Forza draws its badge techniques with an alpha test: texels with alpha below one
half are discarded, so a badge is often one quad over the lettering, the
letters in the alpha channel and one flat colour in RGB (the 205 T16's
"205 turbo 16": a quad of solid red). DSF's Chassis material, which converted
badges used to draw with, has no alpha test, so the whole quad showed: a red bar on the
205's tailgate, cream plates on the Firebird, a dark band across the Mustang
Boss 429's bonnet stripe (research/forza-materials.md, "Badge plates").
`dsf_materials.Texturing` drops triangles the test removes entirely
(`forza_materials.triangle_alpha_cut`); this module replaces the triangles it
removes in part with triangles covering only the texels that pass:

- the texel centres inside the UV triangle with alpha >= 128 form a mask;
- its outlines (marching squares at the half-way line between texel centres)
  are simplified (Douglas-Peucker, CUT_TOLERANCE texels) and triangulated
  (ear clipping, holes bridged to their outline); an outline that does not
  triangulate falls back to the mask's rectangles (exact, more triangles);
- each new vertex is the source triangle's barycentric blend at that point
  (position, UVs, normal, Forza AO byte), so the pieces stay on the surface and
  sample the same texels as before.

    cut_alpha_tested(sections, atlases) -> (sections, report)
"""

from __future__ import annotations

import dataclasses
import math

from dsfforza.convert import forza_materials as fm
from dsfforza.formats import carbin

# Forza's alpha test discards every texel under ALPHA_PASS, so every kept alpha-tested
# triangle with at least one passing and one hidden texel centre inside it (0 < passed <
# inside) is cut to its passing texels (research/forza-materials.md, "Badge plates").
# CUT_TOLERANCE is half a source texel: marching squares runs on the midpoints between
# adjacent texel centres, so 0.5 texels is the discrete mask's sampling half-width (tol 0
# retains every 1-texel staircase corner and pushes 110/721 exteriors and 6/721 full
# entries past the stock 0x280000 buffer in that survey).
# At coarser Forza LODs (LOD > 1), Forza decimates body meshes (and where it also decimates
# badge triangles, the remaining quads still sample full-resolution atlas texels). Because
# Forza carbin stores no per-car LOD switch distances, _lod_scales approximates the per-LOD
# coarsening with zero fitted constants by scaling CUT_TOLERANCE linearly with each car's
# own non-alpha-tested body mean finite edge-length ratio relative to its finest positive
# LOD (median 1.33x / 1.78x / 2.27x / 4.54x at LOD 2 / 3 / 4 / 5 over 721 cars), keeping
# 0/721 full entries over the stock read limit (0x280000) in that survey.
CUT_MIN_HIDDEN = 0.0
CUT_MIN_TEXELS = 1
CUT_TOLERANCE = 0.5  # texels (source atlas): sampling half-width at LOD 0/1,
# scaled by _lod_scales(sections) at coarser Forza LODs
MASK_MARGIN = 2.0  # texels of the mask kept beyond a triangle's edges before clipping
ALPHA_PASS = 128  # Forza's alpha test drops texels under half alpha (forza-materials.md)


# --- mask -> polygons ----------------------------------------------------------------


# Marching-squares crossings per cell code (tl 8, tr 4, br 2, bl 1), as (from, to) edges of
# the cell (0 top, 1 right, 2 bottom, 3 left), the filled side on the walker's right as
# seen in the texture (x right, y down); saddles (5, 10) join the filled corners.
_CROSSINGS = {
    1: ((3, 2),),
    2: ((2, 1),),
    3: ((3, 1),),
    4: ((1, 0),),
    5: ((3, 0), (1, 2)),
    6: ((2, 0),),
    7: ((3, 0),),
    8: ((0, 3),),
    9: ((0, 2),),
    10: ((0, 1), (2, 3)),
    11: ((0, 1),),
    12: ((1, 3),),
    13: ((1, 2),),
    14: ((2, 3),),
}


def _loops(mask) -> list[list[tuple[float, float]]]:
    """Closed outlines of a boolean grid (mask[y][x], sampled at texel centres
    x + 0.5, y + 0.5), counter-clockwise around filled areas (y down: as seen in
    the texture), clockwise around holes. Marching squares with the outline
    through the midpoints between samples; saddles join the filled corners. The
    cell codes come from numpy; the cells on an outline are walked in row order."""
    import numpy as np

    if isinstance(mask, np.ndarray):
        h, w = mask.shape
        arr = mask
    else:
        h = len(mask)
        w = len(mask[0]) if h else 0
        arr = np.asarray(mask, dtype=bool) if (h and w) else None
    padded = np.zeros((h + 2, w + 2), np.uint8)
    if h and w:
        padded[1:-1, 1:-1] = arr
    # cell (x, y), x and y from -1: corners at(x, y), at(x + 1, y), at(x + 1, y + 1), at(x, y + 1)
    code = (padded[:-1, :-1] << 3) | (padded[:-1, 1:] << 2) | (padded[1:, 1:] << 1) | padded[1:, :-1]
    rows, cols = np.nonzero((code != 0) & (code != 15))
    if not len(rows):
        return []
    # Segment keys: packed doubled coordinates of edge midpoints (offset +4 keeps both >= 0).
    nxt: dict[int, int] = {}
    cross = _CROSSINGS
    for y, x, k in zip((rows - 1).tolist(), (cols - 1).tolist(), code[rows, cols].tolist(), strict=True):
        x2 = (x << 1) + 4
        y2 = (y << 1) + 4
        e0 = ((x2 + 1) << 20) | y2
        e1 = ((x2 + 2) << 20) | (y2 + 1)
        e2 = ((x2 + 1) << 20) | (y2 + 2)
        e3 = (x2 << 20) | (y2 + 1)
        edges = (e0, e1, e2, e3)
        for f, t in cross[k]:
            nxt[edges[f]] = edges[t]
    loops = []
    mask20 = (1 << 20) - 1
    while nxt:
        start, cur = next(iter(nxt.items()))
        del nxt[start]
        loop = [start]
        while cur != start:
            loop.append(cur)
            cur = nxt.pop(cur, None)
            if cur is None:  # open chain: should not happen on a padded grid
                loop = []
                break
        if len(loop) >= 3:
            # midpoint keys -> texel-space coordinates (sample (x, y) sits at x + 0.5, y + 0.5)
            loops.append([(((k >> 20) - 4) * 0.5 + 0.5, ((k & mask20) - 4) * 0.5 + 0.5) for k in reversed(loop)])
    return loops


def _area(poly) -> float:
    return 0.5 * sum(poly[i - 1][0] * poly[i][1] - poly[i][0] * poly[i - 1][1] for i in range(len(poly)))


def _simplify(poly, tolerance: float):
    """Douglas-Peucker on a closed loop (split at its two farthest-apart points)."""
    n = len(poly)
    if n <= 4:
        return poly
    i0 = 0
    i1 = max(range(n), key=lambda i: (poly[i][0] - poly[0][0]) ** 2 + (poly[i][1] - poly[0][1]) ** 2)

    def dp(pts):
        if len(pts) < 3:
            return pts
        (ax, ay), (bx, by) = pts[0], pts[-1]
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        best, k = -1.0, 0
        for j in range(1, len(pts) - 1):
            px, py = pts[j]
            d = abs(dx * (ay - py) - dy * (ax - px)) / length if length > 1e-12 else math.hypot(px - ax, py - ay)
            if d > best:
                best, k = d, j
        if best <= tolerance:
            return [pts[0], pts[-1]]
        return dp(pts[: k + 1])[:-1] + dp(pts[k:])

    first = dp(poly[i0 : i1 + 1])
    second = dp(poly[i1:] + [poly[0]])
    out = first[:-1] + second[:-1]
    return out if len(out) >= 3 and abs(_area(out)) > 1e-9 else poly


def _inside(pt, poly) -> bool:
    x, y = pt
    hit = False
    for i in range(len(poly)):
        (x0, y0), (x1, y1) = poly[i - 1], poly[i]
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            hit = not hit
    return hit


def _cross(o, a, b) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _segments_cross(p1, p2, q1, q2) -> bool:
    d1, d2 = _cross(q1, q2, p1), _cross(q1, q2, p2)
    d3, d4 = _cross(p1, p2, q1), _cross(p1, p2, q2)
    return ((d1 > 1e-12 and d2 < -1e-12) or (d1 < -1e-12 and d2 > 1e-12)) and (
        (d3 > 1e-12 and d4 < -1e-12) or (d3 < -1e-12 and d4 > 1e-12)
    )


def _bridge(outer, hole, others=()):
    """Join a hole (clockwise) into its outline (counter-clockwise) through the
    shortest segment from the hole's rightmost vertex to an outline vertex that
    crosses no edge of the outline, the hole or the outline's other holes."""
    hi = max(range(len(hole)), key=lambda i: (hole[i][0], -hole[i][1]))
    m = hole[hi]
    edges = [(q[i - 1], q[i]) for q in (outer, hole, *others) for i in range(len(q))]
    order = sorted(range(len(outer)), key=lambda i: (outer[i][0] - m[0]) ** 2 + (outer[i][1] - m[1]) ** 2)
    for oi in order:
        p = outer[oi]
        if not any(_segments_cross(m, p, a, b) for a, b in edges if p not in (a, b) and m not in (a, b)):
            return outer[: oi + 1] + hole[hi:] + hole[: hi + 1] + outer[oi:]
    return None


def _point_in_tri(p, a, b, c) -> bool:
    """Inside or on the boundary."""
    return _cross(a, b, p) >= -1e-12 and _cross(b, c, p) >= -1e-12 and _cross(c, a, p) >= -1e-12


def _blocks_ear(poly, idx, i0, i1, i2, a, b, c):
    """A vertex of idx other than i0, i1, i2 (and other than a point equal to a, b or c)
    that lies in triangle abc (the first in idx order), else None: _point_in_tri's
    arithmetic, written out for speed."""
    ax, ay = a
    bx, by = b
    cx, cy = c
    minx = (ax if ax < bx else bx) if (ax if ax < bx else bx) < cx else cx
    maxx = (ax if ax > bx else bx) if (ax if ax > bx else bx) > cx else cx
    miny = (ay if ay < by else by) if (ay if ay < by else by) < cy else cy
    maxy = (ay if ay > by else by) if (ay if ay > by else by) > cy else cy
    minx -= 1e-9
    maxx += 1e-9
    miny -= 1e-9
    maxy += 1e-9
    abx, aby, bcx, bcy, cax, cay = bx - ax, by - ay, cx - bx, cy - by, ax - cx, ay - cy
    for j in idx:
        if j in (i0, i1, i2):
            continue
        p = poly[j]
        px, py = p
        if px < minx or px > maxx or py < miny or py > maxy:
            continue
        if (
            abx * (py - ay) - aby * (px - ax) >= -1e-12
            and bcx * (py - by) - bcy * (px - bx) >= -1e-12
            and cax * (py - cy) - cay * (px - cx) >= -1e-12
            and p not in (a, b, c)
        ):
            return j
    return None


def _drop_collinear(poly):
    """The loop without vertices on a straight line between their neighbours."""
    out = list(poly)
    changed = True
    while changed and len(out) > 3:
        changed = False
        for k in range(len(out)):
            if abs(_cross(out[k - 1], out[k], out[(k + 1) % len(out)])) <= 1e-12:
                out.pop(k)
                changed = True
                break
    return out


def _ear_clip(poly):
    """Triangles of a simple counter-clockwise polygon (y up), or None."""
    idx = list(range(len(poly)))
    tris = []
    guard = 0
    # (i0, i1, i2) -> a vertex found in that ear: while it is left, the ear is still blocked
    # (the same test on the same points), so later rounds needn't look again.
    blocker: dict = {}
    left = [True] * len(poly)
    while len(idx) > 3:
        guard += 1
        if guard > 4 * len(poly) * len(poly):
            return None
        found = False
        n = len(idx)
        for k in range(n):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % n]
            a, b, c = poly[i0], poly[i1], poly[i2]
            if _cross(a, b, c) <= 1e-12:
                continue  # reflex or flat
            j = blocker.get((i0, i1, i2))
            if j is not None and left[j]:
                continue
            j = _blocks_ear(poly, idx, i0, i1, i2, a, b, c)
            if j is not None:
                blocker[(i0, i1, i2)] = j
                continue
            tris.append((a, b, c))
            left[idx.pop(k)] = False
            found = True
            break
        if not found:
            # Only flat corners left (collinear runs from the bridge): drop one.
            flat = [k for k in range(n) if abs(_cross(poly[idx[k - 1]], poly[idx[k]], poly[idx[(k + 1) % n]])) <= 1e-12]
            if not flat:
                return None
            left[idx.pop(flat[0])] = False
    if len(idx) == 3 and _cross(poly[idx[0]], poly[idx[1]], poly[idx[2]]) > 1e-12:
        tris.append(tuple(poly[i] for i in idx))
    return tris


def _rectangles(mask, x_off: float, y_off: float):
    """Fallback: the mask's row runs merged downwards, two triangles each (texel squares)."""
    rows = mask.tolist() if hasattr(mask, "tolist") else mask
    h = len(rows)
    tris, open_ = [], {}
    for y in range(h + 1):
        row = rows[y] if y < h else []
        runs, x = set(), 0
        while x < len(row):
            if row[x]:
                x1 = x
                while x1 < len(row) and row[x1]:
                    x1 += 1
                runs.add((x, x1))
                x = x1
            else:
                x += 1
        for run, y0 in list(open_.items()):
            if run not in runs:
                (a, b) = run
                p = [(a + x_off, y0 + y_off), (b + x_off, y0 + y_off), (b + x_off, y + y_off), (a + x_off, y + y_off)]
                tris += [(p[0], p[1], p[2]), (p[0], p[2], p[3])]
                del open_[run]
        for run in runs:
            open_.setdefault(run, y)
    return tris


def mask_triangles(mask, x_off: float = 0.0, y_off: float = 0.0, tolerance: float = CUT_TOLERANCE):
    """Triangles (texel-space points, offset by (x_off, y_off)) covering a
    boolean mask sampled at texel centres; the outlines run half-way between
    filled and empty samples. Outlines that cross themselves once simplified are
    tried again with less simplification (none last: marching-squares loops are
    simple), then the mask's rectangles. Returns (triangles, used_fallback)."""
    # The loops are in texture space (y down); work in y-up (negate y) so that
    # filled outlines are counter-clockwise.
    flipped = [[(x, -y) for x, y in loop] for loop in _loops(mask)]
    for tol in (tolerance, tolerance / 2, 0.0):
        tris = _triangulate([_drop_collinear(_simplify(loop, tol) if tol else loop) for loop in flipped])
        if tris is not None:
            return [tuple((x + x_off, -y + y_off) for x, y in t) for t in tris], False
    return _rectangles(mask, x_off, y_off), True


def _triangulate(simple):
    """Ear-clipped triangles of outlines (y up: filled counter-clockwise, holes
    clockwise), or None if one doesn't triangulate to its area."""
    outers = [p for p in simple if _area(p) > 0]
    holes = [p for p in simple if _area(p) < 0]
    groups = {i: [] for i in range(len(outers))}
    for hole in holes:
        probe = hole[0]
        owners = [i for i, o in enumerate(outers) if _inside((probe[0] + 1e-4, probe[1] + 1e-4), o)]
        if owners:
            groups[min(owners, key=lambda i: abs(_area(outers[i])))].append(hole)
    tris = []
    for i, outer in enumerate(outers):
        poly = outer
        ok = True
        pending = sorted(groups[i], key=lambda q: -max(p[0] for p in q))
        for n, hole in enumerate(pending):
            poly = _bridge(poly, hole, pending[n + 1 :])
            if poly is None:
                ok = False
                break
        part = _ear_clip(poly) if ok else None
        want = _area(outer) + sum(_area(q) for q in groups[i])
        if part is None or abs(sum(_cross(*t) for t in part) / 2 - want) > 0.01 * abs(want) + 0.5:
            return None  # self-crossing after simplification
        tris += part
    return tris


# --- carbin sections ------------------------------------------------------------------


def _tri_mask(alpha_pass, size, pts):
    """(mask ndarray, x0, y0, inside count, passed count) for a texel-space
    triangle: the counts over the texel centres inside it; the mask holds the
    passing texels within MASK_MARGIN texels of it (clip_to_triangle trims the
    pieces back to its edges, so the pieces of two neighbouring triangles meet
    on their shared edge), padded by one empty texel on every side."""
    width, height = size
    (ax, ay), (bx, by), (cx, cy) = pts
    min_x = ax if ax < bx else bx
    min_x = min(min_x, cx)
    max_x = ax if ax > bx else bx
    max_x = max(max_x, cx)
    min_y = ay if ay < by else by
    min_y = min(min_y, cy)
    max_y = ay if ay > by else by
    max_y = max(max_y, cy)
    m = MASK_MARGIN + 1
    x0 = max(0, int(math.floor(min_x - m)))
    x1 = min(width, int(math.ceil(max_x + m)) + 1)
    y0 = max(0, int(math.floor(min_y - m)))
    y1 = min(height, int(math.ceil(max_y + m)) + 1)
    area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if x0 >= x1 or y0 >= y1 or abs(area) < 1e-9:
        return None
    passing = alpha_pass[y0:y1, x0:x1]
    # Fast reject: if every texel in the padded bbox passes (inside - passed == 0) or
    # none passes (passed == 0), cut_alpha_tested always skips this triangle.
    if not passing.any() or passing.all():
        return None
    import numpy as np

    gy = (np.arange(y0, y1, dtype=np.float64) + 0.5)[:, None]
    gx = (np.arange(x0, x1, dtype=np.float64) + 0.5)[None, :]
    w0 = ((bx - gx) * (cy - gy) - (by - gy) * (cx - gx)) / area
    w1 = ((cx - gx) * (ay - gy) - (cy - gy) * (ax - gx)) / area
    w2 = 1.0 - w0 - w1
    inside = (w0 >= 0) & (w1 >= 0) & (w2 >= 0)
    inside_n = int(inside.sum())
    if inside_n < CUT_MIN_TEXELS:
        return None
    passed_n = int((inside & passing).sum())
    if passed_n in (0, inside_n) or inside_n - passed_n < CUT_MIN_HIDDEN * inside_n:
        return None
    # Distance (texels) to each edge line: barycentric weight x the height over that edge.
    abs_area = abs(area)
    l0 = math.hypot(bx - cx, by - cy)
    l1 = math.hypot(cx - ax, cy - ay)
    l2 = math.hypot(ax - bx, ay - by)
    near = (
        (w0 * abs_area / max(l0, 1e-9) >= -MASK_MARGIN)
        & (w1 * abs_area / max(l1, 1e-9) >= -MASK_MARGIN)
        & (w2 * abs_area / max(l2, 1e-9) >= -MASK_MARGIN)
    )
    padded = np.zeros((passing.shape[0] + 2, passing.shape[1] + 2), bool)
    padded[1:-1, 1:-1] = passing & near
    return padded, x0 - 1, y0 - 1, inside_n, passed_n


def clip_to_triangle(piece, tri):
    """A convex polygon (texel space) clipped to a triangle (Sutherland-Hodgman);
    [] if nothing is left."""
    sign = 1.0 if _cross(*tri) > 0 else -1.0
    poly = list(piece)
    for k in range(3):
        a, b = tri[k], tri[(k + 1) % 3]
        out = []
        for i in range(len(poly)):
            p, q = poly[i - 1], poly[i]
            dp, dq = sign * _cross(a, b, p), sign * _cross(a, b, q)
            if dq >= 0:
                if dp < 0:
                    t = dp / (dp - dq)
                    out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
                out.append(q)
            elif dp >= 0:
                t = dp / (dp - dq)
                out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
        poly = out
        if len(poly) < 3:
            return []
    return poly


def _blend(corners, pts, point) -> carbin.Vertex:
    """The source triangle's vertex at texel-space `point` (barycentric; clamped
    onto the triangle against rounding)."""
    (ax, ay), (bx, by), (cx, cy) = pts
    px, py = point
    area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    wb = ((px - ax) * (cy - ay) - (py - ay) * (cx - ax)) / area
    wc = ((bx - ax) * (py - ay) - (by - ay) * (px - ax)) / area
    w0 = 1.0 - wb - wc
    w0 = max(w0, 0.0)
    w1 = wb if wb > 0.0 else 0.0
    w2 = wc if wc > 0.0 else 0.0
    s = sum((w0, w1, w2)) or 1.0
    w0 /= s
    w1 /= s
    w2 /= s
    c0, c1, c2 = corners
    p0, p1, p2 = c0.position, c1.position, c2.position
    u0, u1, u2 = c0.uv0, c1.uv0, c2.uv0
    v0, v1, v2 = c0.uv1, c1.uv1, c2.uv1
    n0, n1, n2 = c0.normal, c1.normal, c2.normal
    nx = sum((w0 * n0[0], w1 * n1[0], w2 * n2[0]))
    ny = sum((w0 * n0[1], w1 * n1[1], w2 * n2[1]))
    nz = sum((w0 * n0[2], w1 * n1[2], w2 * n2[2]))
    length = math.sqrt(sum((nx * nx, ny * ny, nz * nz))) or 1.0
    nearest = c0 if (w0 >= w1 and w0 >= w2) else (c1 if w1 >= w2 else c2)
    extra = nearest.extra
    if extra:
        ao = round(sum((w0 * c0.extra[0], w1 * c1.extra[0], w2 * c2.extra[0])))
        extra = bytes([255 if ao > 255 else ao]) + extra[1:]
    return carbin.Vertex(
        (
            sum((w0 * p0[0], w1 * p1[0], w2 * p2[0])),
            sum((w0 * p0[1], w1 * p1[1], w2 * p2[1])),
            sum((w0 * p0[2], w1 * p1[2], w2 * p2[2])),
        ),
        (sum((w0 * u0[0], w1 * u1[0], w2 * u2[0])), sum((w0 * u0[1], w1 * u1[1], w2 * u2[1]))),
        (sum((w0 * v0[0], w1 * v1[0], w2 * v2[0])), sum((w0 * v0[1], w1 * v1[1], w2 * v2[1]))),
        (nx / length, ny / length, nz / length),
        extra,
    )


def _lod_scales(sections) -> dict[int, float]:
    """Per-LOD linear geometric coarsening of Forza's body mesh relative to its
    finest positive LOD (LOD 1 on all 721 roster cars), measured as the ratio of
    mean finite triangle edge length across non-alpha-tested subsections.

    Geometric approximation: scaling badge outline tolerance in source texels
    linearly with the body's mean edge-length ratio matches Forza's per-car
    mesh coarsening without fitted constants (Forza carbin stores no per-car
    LOD switch distances, and even where Forza decimates badge triangles across
    LODs the remaining quads still sample full-resolution atlas texels).
    Non-alpha-tested geometry is used so cut-out badge triangles never perturb
    `_lod_scales` itself across repeated calls. LOD 0 and absent/degenerate LODs
    fall back to 1.0, and the ratio is floored at 1.0 so simplification never
    goes below the half-texel sampling width CUT_TOLERANCE.
    """
    import numpy as np

    edge_sum: dict[int, float] = {}
    edge_cnt: dict[int, int] = {}
    for section in sections:
        for sub in section.subsections:
            lod = sub.lod
            if lod <= 0 or sub.material in fm.ALPHA_TESTED:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pos = carbin.pool_arrays(section.vertices_for(sub))[0]
            p0, p1, p2 = pos[t_arr[:, 0]], pos[t_arr[:, 1]], pos[t_arr[:, 2]]
            edges = np.linalg.norm(p1 - p0, axis=1) + np.linalg.norm(p2 - p1, axis=1) + np.linalg.norm(p0 - p2, axis=1)
            finite = np.isfinite(edges)
            if not finite.any():
                continue
            edge_sum[lod] = edge_sum.get(lod, 0.0) + float(edges[finite].sum())
            edge_cnt[lod] = edge_cnt.get(lod, 0) + 3 * int(finite.sum())
    means = {lod: edge_sum[lod] / edge_cnt[lod] for lod in edge_sum if edge_cnt[lod] > 0}
    if not means:
        return {}
    ref_mean = means[min(means)]
    if ref_mean <= 0.0 or not math.isfinite(ref_mean):
        return {}
    return {lod: max(1.0, mean / ref_mean) for lod, mean in means.items()}


def cut_alpha_tested(
    sections, atlases: fm.AtlasCache, lods=None, classifier=fm.classify, *, native=(), tested=fm.ALPHA_TESTED
):
    """Sections with every kept alpha-tested triangle whose texels the alpha test
    hides in part (0 < passed < inside) replaced by triangles over the texels that pass.
    Unchanged sections are returned as they are. lods: only subsections at these
    LODs (None: all). Report: per section/technique, triangles cut, triangles
    made, fallbacks, and the source area removed (m2)."""
    sections = list(sections)
    out, report, alpha_pass_cache = [], {}, {}
    lod_scales = None
    for section in sections:
        subs, pools, changed = [], {}, False
        for sub in section.subsections:
            if (
                sub.material.lower() in native
                or sub.material not in tested
                or (lods is not None and sub.lod not in lods)
            ):
                subs.append(sub)
                continue
            m = fm.resolve(section, sub, classifier)
            if m.kind != "textured" or m.family is None or m.role == fm.SKIP:
                subs.append(sub)
                continue
            try:
                width, height, rgba = atlases.get(m.family)
            except (FileNotFoundError, OSError):
                subs.append(sub)
                continue
            if width <= 0 or height <= 0:
                subs.append(sub)
                continue
            import numpy as np

            ap_key = (m.family, id(rgba))
            alpha_pass = alpha_pass_cache.get(ap_key)
            if alpha_pass is None:
                alpha_pass = np.frombuffer(rgba, dtype=np.uint8)[3::4].reshape(height, width) >= ALPHA_PASS
                alpha_pass_cache[ap_key] = alpha_pass
            lod0 = sub.lod == 0
            source = section.vertices_for(sub)
            uv0_arr = carbin.pool_arrays(source)[2]
            t_arr = sub.tri_array()
            if not len(t_arr):
                subs.append(sub)
                continue
            # Vectorize m.uv(uv0) * (width, height) for all triangles of sub at once.
            x_off, x_scale, y_off, y_scale = m.uv_transform
            u_l = ((uv0_arr[:, 0] * x_scale + x_off) * width).tolist()
            v_l = ((uv0_arr[:, 1] * y_scale + y_off) * height).tolist()
            pool = pools.get(lod0)
            indices, cut = [], 0
            stats = report.setdefault(
                f"{section.name}/{sub.material}", {"cut": 0, "made": 0, "fallback": 0, "area": 0.0}
            )
            from dsfforza import _accel

            has_accel = _accel.load() is not None
            # Avoid measuring every body edge when all cutouts run on the GPU.
            if lod_scales is None:
                lod_scales = _lod_scales(sections)
            tol = CUT_TOLERANCE * lod_scales.get(sub.lod, 1.0)
            # Keep 0.5 / (width * height) fallback when CUT_MIN_HIDDEN == 0 so older
            # prebuilt _accel DLLs without the passed_n == inside_n check still skip
            # all-passing triangles.
            accel_min_hidden = CUT_MIN_HIDDEN or 0.5 / (width * height)
            for t0, t1, t2 in t_arr.tolist():
                pts = [(u_l[t0], v_l[t0]), (u_l[t1], v_l[t1]), (u_l[t2], v_l[t2])]
                if has_accel:
                    res = _accel.cutout_tri(alpha_pass, pts, tol, accel_min_hidden, CUT_MIN_TEXELS, MASK_MARGIN)
                    if res is not None:
                        inside, passed, fallback, out_tris = res
                        if inside == 0:
                            indices.extend((t0, t1, t2))
                            continue
                        if pool is None:
                            pool = list(source)
                            pools[lod0] = pool
                        corners = [source[t0], source[t1], source[t2]]
                        cut += 1
                        stats["cut"] += 1
                        stats["made"] += len(out_tris)
                        stats["fallback"] += int(fallback)
                        p = [c.position for c in corners]
                        e1 = [p[1][k] - p[0][k] for k in range(3)]
                        e2 = [p[2][k] - p[0][k] for k in range(3)]
                        n = (
                            e1[1] * e2[2] - e1[2] * e2[1],
                            e1[2] * e2[0] - e1[0] * e2[2],
                            e1[0] * e2[1] - e1[1] * e2[0],
                        )
                        stats["area"] += 0.5 * math.sqrt(sum(c * c for c in n)) * (inside - passed) / inside
                        made = {}
                        for tri_pts in out_tris.tolist():
                            for point in tri_pts:
                                key = (round(point[0], 4), round(point[1], 4))
                                idx_v = made.get(key)
                                if idx_v is None:
                                    idx_v = len(pool)
                                    made[key] = idx_v
                                    pool.append(_blend(corners, pts, point))
                                indices.append(idx_v)
                        continue
                found = _tri_mask(alpha_pass, (width, height), pts)
                if found is None:
                    indices.extend((t0, t1, t2))
                    continue
                mask, x0, y0, inside, passed = found
                if pool is None:
                    pool = list(source)
                    pools[lod0] = pool
                corners = [source[t0], source[t1], source[t2]]
                pieces, fallback = mask_triangles(mask, x0, y0, tol)
                cut += 1
                stats["cut"] += 1
                stats["made"] += len(pieces)
                stats["fallback"] += int(fallback)
                p = [c.position for c in corners]
                e1 = [p[1][k] - p[0][k] for k in range(3)]
                e2 = [p[2][k] - p[0][k] for k in range(3)]
                n = (e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0])
                stats["area"] += 0.5 * math.sqrt(sum(c * c for c in n)) * (inside - passed) / inside
                # Keep the source triangle's winding: texture-space orientation of the
                # source against that of each piece.
                (ax, ay), (bx, by), (qx, qy) = pts
                flip_src = (bx - ax) * (qy - ay) - (by - ay) * (qx - ax) < 0
                made = {}
                clipped = []
                for piece in pieces:
                    poly = clip_to_triangle(piece, pts)
                    clipped += [(poly[0], poly[k], poly[k + 1]) for k in range(1, len(poly) - 1)]
                stats["made"] += len(clipped) - len(pieces)
                for piece in clipped:
                    (px, py), (rx, ry), (sx, sy) = piece
                    if abs((rx - px) * (sy - py) - (ry - py) * (sx - px)) < 1e-9:
                        stats["made"] -= 1
                        continue  # a sliver along an edge
                    flip = (rx - px) * (sy - py) - (ry - py) * (sx - px) < 0
                    order = piece if flip == flip_src else (piece[0], piece[2], piece[1])
                    for point in order:
                        key = (round(point[0], 4), round(point[1], 4))
                        if key not in made:
                            made[key] = len(pool)
                            pool.append(_blend(corners, pts, point))
                        indices.append(made[key])
            if cut:
                changed = True
                subs.append(dataclasses.replace(sub, index_type=4, indices=indices))
            else:
                if stats["cut"] == 0:
                    report.pop(f"{section.name}/{sub.material}", None)
                subs.append(sub)
        if not changed:
            out.append(section)
            continue
        out.append(
            dataclasses.replace(
                section,
                subsections=subs,
                lod_vertices=pools.get(False, section.lod_vertices),
                lod0_vertices=pools.get(True, section.lod0_vertices),
            )
        )
    return out, report
