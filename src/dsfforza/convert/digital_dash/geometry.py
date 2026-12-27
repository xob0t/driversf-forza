"""2D polygon clipping, T-junction insertion, display components, and 3D barycentrics."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right

import numpy as np

from dsfforza.convert.digital_dash.model import PLANAR_TOLERANCE, DisplayPatch


def _poly_area(poly: list[tuple[float, float]]) -> float:
    s = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return 0.5 * s


def _is_convex(poly: list[tuple[float, float]]) -> bool:
    if len(poly) < 3:
        return False
    pts = list(reversed(poly)) if _poly_area(poly) < 0 else poly
    n = len(pts)
    for i in range(n):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % n]
        cx, cy = pts[(i + 2) % n]
        if (bx - ax) * (cy - by) - (by - ay) * (cx - bx) < -1e-9:
            return False
    return True


def _clean_poly(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for pt in pts:
        if not out or abs(pt[0] - out[-1][0]) > 1e-9 or abs(pt[1] - out[-1][1]) > 1e-9:
            out.append(pt)
    if len(out) > 1 and abs(out[0][0] - out[-1][0]) <= 1e-9 and abs(out[0][1] - out[-1][1]) <= 1e-9:
        out.pop()
    return out if len(out) >= 3 else []


def _clip_halfplane(
    poly: list[tuple[float, float]], a: float, b: float, c: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Split convex 2D polygon by a*x + b*y + c >= 0 (pos) vs <= 0 (neg).
    Canonicalizes segment endpoints so shared edges compute bit-identical split points."""
    n = len(poly)
    if not n:
        return [], []
    eps = 1e-9
    vals = []
    all_pos = True
    all_neg = True
    for x, y in poly:
        v = a * x + b * y + c
        vals.append(v)
        if v < -eps:
            all_pos = False
        if v > eps:
            all_neg = False
    if all_pos:
        return poly, []
    if all_neg:
        return [], poly
    pos: list[tuple[float, float]] = []
    neg: list[tuple[float, float]] = []
    for i in range(n):
        p0, v0 = poly[i], vals[i]
        nxt = i + 1 if i + 1 < n else 0
        p1, v1 = poly[nxt], vals[nxt]
        if v0 >= -eps:
            pos.append(p0)
        if v0 <= eps:
            neg.append(p0)
        if (v0 > eps and v1 < -eps) or (v0 < -eps and v1 > eps):
            if p0 <= p1:
                t = v0 / (v0 - v1)
                mid = (p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1]))
            else:
                t = v1 / (v1 - v0)
                mid = (p1[0] + t * (p0[0] - p1[0]), p1[1] + t * (p0[1] - p1[1]))
            pos.append(mid)
            neg.append(mid)
    return _clean_poly(pos), _clean_poly(neg)


def _poly_bbox(poly: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    p0 = poly[0]
    x0 = x1 = p0[0]
    y0 = y1 = p0[1]
    for x, y in poly[1:]:
        if x < x0:
            x0 = x
        elif x > x1:
            x1 = x
        if y < y0:
            y0 = y
        elif y > y1:
            y1 = y
    return x0, x1, y0, y1


def _split_by_convex(
    polys: list[list[tuple[float, float]]], cutter: list[tuple[float, float]]
) -> tuple[list[list[tuple[float, float]]], list[list[tuple[float, float]]]]:
    """Partition convex 2D polygons against convex polygon `cutter` -> (inside, outside)."""
    if _poly_area(cutter) < 0:
        cutter = list(reversed(cutter))
    cx0, cx1, cy0, cy1 = _poly_bbox(cutter)
    edges = []
    m = len(cutter)
    for i in range(m):
        x0, y0 = cutter[i]
        x1, y1 = cutter[(i + 1) % m]
        a, b = -(y1 - y0), x1 - x0
        ln = math.hypot(a, b)
        if ln > 1e-12:
            edges.append((a / ln, b / ln, -(a * x0 + b * y0) / ln))
    inside_all, outside_all = [], []
    cx0_p, cx1_m, cy0_p, cy1_m = cx0 + 1e-9, cx1 - 1e-9, cy0 + 1e-9, cy1 - 1e-9
    for poly in polys:
        px0, px1, py0, py1 = _poly_bbox(poly)
        if px1 <= cx0_p or px0 >= cx1_m or py1 <= cy0_p or py0 >= cy1_m:
            outside_all.append(poly)
            continue
        cur = poly
        outs = []
        for a, b, c in edges:
            cur, out = _clip_halfplane(cur, a, b, c)
            if out and abs(_poly_area(out)) > 1e-7:
                outs.append(out)
            if not cur:
                break
        if cur and abs(_poly_area(cur)) > 1e-7:
            inside_all.append(cur)
            outside_all.extend(outs)
        else:
            outside_all.append(poly)
    return inside_all, outside_all


def _point_in_tris_2d(x: float, y: float, tris_2d: list) -> bool:
    for item in tris_2d:
        (ax, ay), (bx, by), (cx, cy), d = item[:4]
        if len(item) > 4:
            xlo, xhi, ylo, yhi = item[4]
            if x < xlo or x > xhi or y < ylo or y > yhi:
                continue
        l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / d
        l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / d
        if l1 >= -1e-6 and l2 >= -1e-6 and 1.0 - l1 - l2 >= -1e-6:
            return True
    return False


def _rect_covered(rect: tuple[float, float, float, float], pad: float, fronts: list[list]) -> bool:
    if not fronts:
        return False
    x0, x1, y0, y1 = rect[0] - pad, rect[1] + pad, rect[2] - pad, rect[3] + pad
    corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    return any(all(_point_in_tris_2d(cx, cy, f_t2d) for cx, cy in corners) for f_t2d in fronts)


def _patch_components(patch: DisplayPatch) -> list[dict]:
    """Group `patch`'s triangles into 3D connected components, sorted back-to-front along
    `patch.towards_eye`, with affine-planarity fit and 3D bounding boxes."""
    vmap: dict[tuple[float, float, float], int] = {}
    tri_v = []
    for tri in patch.points:
        tv = []
        for pt in tri:
            key = (round(pt[0], 5), round(pt[1], 5), round(pt[2], 5))
            vi = vmap.get(key)
            if vi is None:
                vi = len(vmap)
                vmap[key] = vi
            tv.append(vi)
        tri_v.append(tv)
    adj: list[set[int]] = [set() for _ in range(len(tri_v))]
    v2t: dict[int, list[int]] = {}
    for ti, tv in enumerate(tri_v):
        for vi in tv:
            for o in v2t.get(vi, ()):
                adj[ti].add(o)
                adj[o].add(ti)
            v2t.setdefault(vi, []).append(ti)
    seen: set[int] = set()
    n_eye = np.array(patch.towards_eye, dtype=np.float64)
    comps = []
    for ti in range(len(tri_v)):
        if ti in seen:
            continue
        comp = []
        stk = [ti]
        seen.add(ti)
        while stk:
            u = stk.pop()
            comp.append(u)
            for w in adj[u]:
                if w not in seen:
                    seen.add(w)
                    stk.append(w)
        rts = np.array([patch.rt(uv) for k in comp for uv in patch.uv0[k]], dtype=np.float64)
        pts = np.array([pt for k in comp for pt in patch.points[k]], dtype=np.float64)
        A = np.column_stack([rts, np.ones(len(rts))])
        coef, _, _, _ = np.linalg.lstsq(A, pts, rcond=None)
        err = float(np.linalg.norm(A @ coef - pts, axis=1).max())
        tris_2d = []
        for k in comp:
            (ax, ay), (bx, by), (cx, cy) = (patch.rt(uv) for uv in patch.uv0[k])
            d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(d) > 1e-12:
                pad = 1e-3 * max(abs(bx - ax), abs(cx - ax), abs(by - ay), abs(cy - ay), 1.0)
                bbox = (min(ax, bx, cx) - pad, max(ax, bx, cx) + pad, min(ay, by, cy) - pad, max(ay, by, cy) + pad)
                tris_2d.append(((ax, ay), (bx, by), (cx, cy), d, bbox))
        comps.append(
            {
                "tris": comp,
                "is_planar": err < PLANAR_TOLERANCE,
                "coef": coef,
                "tris_2d": tris_2d,
                "z_mean": float((pts @ n_eye).mean()),
                "bmin": pts.min(axis=0),
                "bmax": pts.max(axis=0),
            }
        )
    comps.sort(key=lambda c: c["z_mean"])
    return comps


def _edge_tjunction_scan(
    ax: float,
    ay: float,
    dx: float,
    dy: float,
    seg2: float,
    cross_tol: float,
    prim: list[float],
    sec: list[float],
    orig: list[int],
    p_lo: float,
    p_hi: float,
    s_lo: float,
    s_hi: float,
    *,
    prim_is_x: bool,
) -> list[tuple[float, float]]:
    lo_i = bisect_left(prim, p_lo - 1e-6)
    hi_i = bisect_right(prim, p_hi + 1e-6)
    if lo_i >= hi_i:
        return []
    s_lo_t, s_hi_t = s_lo - 1e-6, s_hi + 1e-6
    if prim[lo_i] == prim[hi_i - 1]:
        lo_i = bisect_left(sec, s_lo_t, lo_i, hi_i)
        hi_i = bisect_right(sec, s_hi_t, lo_i, hi_i)
        if lo_i >= hi_i:
            return []
    hits = []
    for k in range(lo_i, hi_i):
        sv = sec[k]
        if sv < s_lo_t or sv > s_hi_t:
            continue
        pv = prim[k]
        cx, cy = (pv, sv) if prim_is_x else (sv, pv)
        if abs((cx - ax) * dy - (cy - ay) * dx) >= cross_tol:
            continue
        t = ((cx - ax) * dx + (cy - ay) * dy) / seg2
        if 1e-5 < t < 1.0 - 1e-5:
            hits.append((t, orig[k], cx, cy))
    if len(hits) > 1:
        hits.sort()
    return [(cx, cy) for _, _, cx, cy in hits]


def _edge_tjunction_hits(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    xs: list[float],
    ys: list[float],
    orig_ids: list[int],
    y_index: tuple[list[float], list[float], list[int]] | None = None,
) -> list[tuple[float, float]]:
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    if seg2 < 1e-12:
        return []
    cross_tol = 1e-5 * math.sqrt(seg2)
    xlo, xhi = (ax, bx) if ax <= bx else (bx, ax)
    ylo, yhi = (ay, by) if ay <= by else (by, ay)
    if y_index is not None and abs(dy) < abs(dx):
        ys_y, xs_y, orig_y = y_index
        return _edge_tjunction_scan(
            ax, ay, dx, dy, seg2, cross_tol, ys_y, xs_y, orig_y, ylo, yhi, xlo, xhi, prim_is_x=False
        )
    return _edge_tjunction_scan(ax, ay, dx, dy, seg2, cross_tol, xs, ys, orig_ids, xlo, xhi, ylo, yhi, prim_is_x=True)


def _tjunction_edge_cache_accel(piece_list: list, xs, ys, orig_ids, y_index) -> dict:
    from dsfforza import _accel

    edge_cache: dict[tuple[float, float, float, float], list[tuple[float, float]]] = {}
    if _accel.load() is None:
        return edge_cache
    uniq_edges: list[tuple[float, float, float, float]] = []
    edge_seen: set[tuple[float, float, float, float]] = set()
    for poly, _ in piece_list:
        n = len(poly)
        for i in range(n):
            ax, ay = poly[i]
            bx, by = poly[i + 1 if i + 1 < n else 0]
            ek = (ax, ay, bx, by)
            if ek not in edge_seen and (bx, by, ax, ay) not in edge_seen:
                edge_seen.add(ek)
                uniq_edges.append(ek)
    if not uniq_edges:
        return edge_cache
    fast_tj = _accel.dash_tjunction_hits(
        np.asarray(uniq_edges, dtype=np.float64),
        np.asarray(xs, dtype=np.float64),
        np.asarray(ys, dtype=np.float64),
        np.asarray(orig_ids, dtype=np.int32),
        (
            np.asarray(y_index[0], dtype=np.float64),
            np.asarray(y_index[1], dtype=np.float64),
            np.asarray(y_index[2], dtype=np.int32),
        ),
    )
    if fast_tj is None:
        return edge_cache
    offs_l, hx_l, hy_l = (a.tolist() for a in fast_tj)
    for ei, ek in enumerate(uniq_edges):
        a_i, b_i = offs_l[ei], offs_l[ei + 1]
        edge_cache[ek] = [] if a_i == b_i else list(zip(hx_l[a_i:b_i], hy_l[a_i:b_i], strict=True))
    return edge_cache


def _insert_tjunctions(piece_list: list) -> list:
    """Insert vertices from adjacent polygons onto any edge they lie strictly inside so
    shared boundaries between id=5, id=1, and digits have zero T-junctions."""
    pts_all = []
    seen = set()
    for poly, _ in piece_list:
        for x, y in poly:
            key = (round(x, 6), round(y, 6))
            if key not in seen:
                seen.add(key)
                pts_all.append((x, y))
    if not pts_all:
        return piece_list
    # Sort unique points by (x, y) and by (y, x) so identical-x / identical-y runs support binary search.
    # Keep original index for identical tie-breaking on equal projection parameter t.
    indexed_x = sorted(((x, y, idx) for idx, (x, y) in enumerate(pts_all)), key=lambda item: (item[0], item[1]))
    xs = [item[0] for item in indexed_x]
    ys = [item[1] for item in indexed_x]
    orig_ids = [item[2] for item in indexed_x]
    indexed_y = sorted(((y, x, idx) for idx, (x, y) in enumerate(pts_all)), key=lambda item: (item[0], item[1]))
    y_index = ([item[0] for item in indexed_y], [item[1] for item in indexed_y], [item[2] for item in indexed_y])
    edge_cache = _tjunction_edge_cache_accel(piece_list, xs, ys, orig_ids, y_index)
    out_list = []
    for poly, meta in piece_list:
        new_poly = []
        n = len(poly)
        for i in range(n):
            ax, ay = poly[i]
            bx, by = poly[i + 1 if i + 1 < n else 0]
            new_poly.append((ax, ay))
            ek = (ax, ay, bx, by)
            hits = edge_cache.get(ek)
            if hits is None:
                rev = edge_cache.get((bx, by, ax, ay))
                if rev is not None:
                    hits = rev[::-1] if len(rev) > 1 else rev
                else:
                    hits = _edge_tjunction_hits(ax, ay, bx, by, xs, ys, orig_ids, y_index)
                edge_cache[ek] = hits
            if hits:
                new_poly.extend(hits)
        out_list.append((new_poly, meta))
    return out_list


def _bary_3d(patch: DisplayPatch, k: int, x: float, y: float) -> tuple[float, float, float]:
    (ax, ay), (bx, by), (cx, cy) = (patch.rt(uv) for uv in patch.uv0[k])
    d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / d
    l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / d
    l3 = 1.0 - l1 - l2
    pts = patch.points[k]
    return (
        l1 * pts[0][0] + l2 * pts[1][0] + l3 * pts[2][0],
        l1 * pts[0][1] + l2 * pts[1][1] + l3 * pts[2][1],
        l1 * pts[0][2] + l2 * pts[1][2] + l3 * pts[2][2],
    )


def _oriented_fan(corners: list[tuple[float, float, float]], towards_eye: tuple[float, float, float]) -> list:
    """Fan triangulation of a convex polygon oriented so cross(b-a, c-a) . towards_eye > 0."""
    n = len(corners)
    tris = [(0, i, i + 1) for i in range(1, n - 1)]
    for i, j, k in tris:
        a, b, c = corners[i], corners[j], corners[k]
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        if nx * nx + ny * ny + nz * nz > 1e-20:
            if nx * towards_eye[0] + ny * towards_eye[1] + nz * towards_eye[2] < 0.0:
                return [(0, m + 1, m) for m in range(1, n - 1)]
            return tris
    return tris


def _clip_axis(
    poly: list[tuple[float, float]], axis: int, cut: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Split on x (axis 0) or y (axis 1), keeping the positive side first.
    As in _clip_halfplane, order endpoints so adjacent edges split identically."""
    eps = 1e-9
    lo = hi = poly[0][axis]
    for point in poly[1:]:
        value = point[axis]
        if value < lo:
            lo = value
        elif value > hi:
            hi = value
    if lo >= cut - eps:
        return poly, []
    if hi <= cut + eps:
        return [], poly
    n = len(poly)
    pos: list[tuple[float, float]] = []
    neg: list[tuple[float, float]] = []
    for i in range(n):
        p0 = poly[i]
        v0 = p0[axis] - cut
        p1 = poly[i + 1 if i + 1 < n else 0]
        v1 = p1[axis] - cut
        if v0 >= -eps:
            pos.append(p0)
        if v0 <= eps:
            neg.append(p0)
        if (v0 > eps and v1 < -eps) or (v0 < -eps and v1 > eps):
            if p0 <= p1:
                t = v0 / (v0 - v1)
                mid = (p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1]))
            else:
                t = v1 / (v1 - v0)
                mid = (p1[0] + t * (p0[0] - p1[0]), p1[1] + t * (p0[1] - p1[1]))
            pos.append(mid)
            neg.append(mid)
    return _clean_poly(pos), _clean_poly(neg)
