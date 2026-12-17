"""Shared UV-triangle texel rasterizers used across exterior materials, trim art, lenses and lights."""

from __future__ import annotations

import math

import numpy as np

CELLS_CHUNK = 1 << 21  # triangles_cells: bounding-box texels tested at a time
CELLS_ONE_BY_ONE = 4096  # triangles_cells: boxes of more texels go through triangle_cells

TEXELS_CHUNK = 1 << 21  # texels_many: bounding-box texels tested at a time
TEXELS_ONE_BY_ONE = 4096  # texels_many: boxes of more texels go through texels
TEXELS_BATCH_MIN = 8  # texels_many: fewer small boxes than this and every triangle goes through texels


def vec_sub(a, b) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def vec_add(a, b) -> tuple[float, float, float]:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def vec_dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def vec_dot_sum(a, b) -> float:
    """Compensated-summation dot product matching Python 3.12+ sum()."""
    return sum(x * y for x, y in zip(a, b))


def vec_cross(a, b) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def vec_scale(a, k: float) -> tuple[float, float, float]:
    return (a[0] * k, a[1] * k, a[2] * k)


def vec_unit(a) -> tuple[float, float, float] | None:
    length = math.sqrt(vec_dot(a, a))
    return (a[0] / length, a[1] / length, a[2] / length) if length > 1e-12 else None


def vec_norm_sum(a) -> tuple[float, float, float]:
    length = math.sqrt(vec_dot_sum(a, a)) or 1.0
    return vec_scale(a, 1 / length)


def ray_hit(origin, direction, tri, *, dot=vec_dot) -> float | None:
    """Distance along a unit ray to a triangle (Moller-Trumbore), or None."""
    p0, p1, p2 = tri
    e1, e2 = vec_sub(p1, p0), vec_sub(p2, p0)
    h = vec_cross(direction, e2)
    a = dot(e1, h)
    if abs(a) < 1e-12:
        return None
    f = 1 / a
    sv = vec_sub(origin, p0)
    u = f * dot(sv, h)
    if u < 0 or u > 1:
        return None
    q = vec_cross(sv, e1)
    v = f * dot(direction, q)
    if v < 0 or u + v > 1:
        return None
    t = f * dot(e2, q)
    return t if t > 0 else None


def _rasterize_chunks(
    xs: np.ndarray,
    ys: np.ndarray,
    area: np.ndarray,
    x0: np.ndarray,
    y0: np.ndarray,
    bw: np.ndarray,
    size: np.ndarray,
    chunk: int,
    *,
    with_bary: bool = False,
):
    """Test bounding-box texel centres of triangles in chunks of about `chunk` box texels.
    Yields (rows, cols, bary_or_None, owner) per non-empty chunk."""
    x_0 = np.ascontiguousarray(xs[:, 0])
    x_1 = np.ascontiguousarray(xs[:, 1])
    x_2 = np.ascontiguousarray(xs[:, 2])
    y_0 = np.ascontiguousarray(ys[:, 0])
    y_1 = np.ascontiguousarray(ys[:, 1])
    y_2 = np.ascontiguousarray(ys[:, 2])
    n = len(size)
    done = 0
    while done < n:
        end = done + max(1, int(np.searchsorted(np.cumsum(size[done:], dtype=np.int64), chunk, "right")))
        sel = np.arange(done, end)[size[done:end] > 0]
        done = end
        if not len(sel):
            continue
        k = size[sel].astype(np.intp, copy=False)
        if (k == 1).all():
            tri = sel
            gy = y0[tri] + 0.5
            gx = x0[tri] + 0.5
        else:
            tri = np.repeat(sel, k)
            k32 = k.astype(np.int32)
            local = np.arange(int(k.sum()), dtype=np.int32) - np.repeat(np.cumsum(k32) - k32, k32)
            q_row, q_col = np.divmod(local, bw[tri].astype(np.int32))
            gy = (q_row + y0[tri]) + 0.5
            gx = (q_col + x0[tri]) + 0.5
        a = area[tri]
        x1t, x2t, y1t, y2t = x_1[tri], x_2[tri], y_1[tri], y_2[tri]
        w0 = ((x1t - gx) * (y2t - gy) - (y1t - gy) * (x2t - gx)) / a
        x0t, y0t = x_0[tri], y_0[tri]
        w1 = ((x2t - gx) * (y0t - gy) - (y2t - gy) * (x0t - gx)) / a
        if with_bary:
            w2 = 1 - w0 - w1
            inside = np.flatnonzero((w0 >= 0) & (w1 >= 0) & (w2 >= 0))
            bary = np.stack([w0[inside], w1[inside], w2[inside]], 1)
        else:
            inside = np.flatnonzero((w0 >= 0) & (w1 >= 0) & (w0 + w1 <= 1))
            bary = None
        yield (gy[inside] - 0.5).astype(np.int64), (gx[inside] - 0.5).astype(np.int64), bary, tri[inside]


def triangle_cells(shape, pts):
    """(rows, columns) index arrays of the texels whose centres lie inside a
    texel-space triangle of an image of `shape` (height, width); its corners'
    and centroid's texels if it covers no centre; none for non-finite UVs."""
    height, width = shape[:2]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    if not all(math.isfinite(c) for c in xs + ys):  # non-finite UVs (a GMC_YukonXL_01 trim): no texels
        return np.zeros(0, dtype=int), np.zeros(0, dtype=int)
    x0, x1 = max(0, int(math.floor(min(xs)))), min(width, int(math.ceil(max(xs))) + 1)
    y0, y1 = max(0, int(math.floor(min(ys)))), min(height, int(math.ceil(max(ys))) + 1)
    area = (xs[1] - xs[0]) * (ys[2] - ys[0]) - (ys[1] - ys[0]) * (xs[2] - xs[0])
    if x0 < x1 and y0 < y1 and abs(area) > 1e-12:
        gy, gx = np.arange(y0, y1)[:, None] + 0.5, np.arange(x0, x1) + 0.5  # np.mgrid's values, broadcast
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


def triangles_cells(shape, pts, *, chunk: int = CELLS_CHUNK, one_by_one: int = CELLS_ONE_BY_ONE):
    """triangle_cells of many texel-space triangles at once (pts: (n, 3, 2)): the
    (rows, columns) of every triangle's texels one after the other, each triangle's in
    triangle_cells' order, and the offsets (n + 1) where each triangle's start; the same
    arithmetic per texel, without a numpy call per triangle. Triangles whose box holds more
    than `one_by_one` texels go through triangle_cells itself (its broadcast grid costs
    less per texel there)."""
    height, width = shape[:2]
    pts = np.asarray(pts, dtype=np.float64).reshape(-1, 3, 2)
    from dsfforza import _accel

    fast = _accel.triangles_cells(height, width, pts)
    if fast is not None:
        return fast
    n = len(pts)
    finite = np.isfinite(pts).all((1, 2))  # non-finite UVs (a GMC_YukonXL_01 trim): no texels
    pts = np.where(finite[:, None, None], pts, 0.0)
    xs, ys = pts[:, :, 0], pts[:, :, 1]
    # The box (x0, x1) x (y0, y1), clamped as triangle_cells does (clipped first: no overflow).
    x0 = np.maximum(0, np.clip(np.floor(xs.min(1)), -1, width + 1)).astype(np.int64)
    x1 = np.minimum(width, np.clip(np.ceil(xs.max(1)), -2, width) + 1).astype(np.int64)
    y0 = np.maximum(0, np.clip(np.floor(ys.min(1)), -1, height + 1)).astype(np.int64)
    y1 = np.minimum(height, np.clip(np.ceil(ys.max(1)), -2, height) + 1).astype(np.int64)
    area = (xs[:, 1] - xs[:, 0]) * (ys[:, 2] - ys[:, 0]) - (ys[:, 1] - ys[:, 0]) * (xs[:, 2] - xs[:, 0])
    boxed = finite & (x0 < x1) & (y0 < y1) & (np.abs(area) > 1e-12)
    bw = np.where(boxed, x1 - x0, 0)
    size = bw * np.where(boxed, y1 - y0, 0)
    count = np.zeros(n, np.intp)
    rows, cols, owner = [], [], []
    for k in np.nonzero(size > one_by_one)[0].tolist():
        r, c = triangle_cells(shape, [tuple(p) for p in pts[k].tolist()])
        rows.append(r)
        cols.append(c)
        owner.append(np.full(len(r), k, np.intp))
        count[k] = len(r)
    size = np.where(size > one_by_one, 0, size)
    for r, c, _, o in _rasterize_chunks(xs, ys, area, x0, y0, bw, size, chunk):
        rows.append(r)
        cols.append(c)
        owner.append(o)
        count += np.bincount(o, minlength=n)
    # A finite triangle with no texel centre inside: its corners' and centroid's texels.
    corner = np.nonzero(finite & (count == 0))[0]
    if len(corner):
        cx = np.concatenate([xs[corner], ((xs[corner, 0] + xs[corner, 1]) + xs[corner, 2])[:, None] / 3], 1)
        cy = np.concatenate([ys[corner], ((ys[corner, 0] + ys[corner, 1]) + ys[corner, 2])[:, None] / 3], 1)
        # int() truncates towards 0, then the clamp: clipped first, the same texel
        rows.append(np.minimum(height - 1, np.maximum(0, np.trunc(np.clip(cy, -1, height)).astype(np.int64))).ravel())
        cols.append(np.minimum(width - 1, np.maximum(0, np.trunc(np.clip(cx, -1, width)).astype(np.int64))).ravel())
        owner.append(np.repeat(corner, 4))
        count[corner] = 4
    if not owner:
        return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(n + 1, np.intp)
    order = np.argsort(np.concatenate(owner), kind="stable")  # by triangle, each one's texels in the order found
    offsets = np.zeros(n + 1, np.intp)
    np.cumsum(count, out=offsets[1:])
    return np.concatenate(rows)[order], np.concatenate(cols)[order], offsets


def triangle_texels(image, pts):
    """RGBA rows (numpy, int) of the texels whose centres lie inside a texel-space
    triangle; its corners' and centroid's texels if it covers no centre."""
    ys, xs = triangle_cells(image.shape, pts)
    return image[ys, xs].astype(int)


def triangles_texels(image, pts):
    """triangle_texels of many triangles (triangles_cells): the RGBA rows of all of them one
    after the other and the offsets where each triangle's start."""
    from dsfforza import _accel

    fast = _accel.triangles_texels(image, pts)
    if fast is not None:
        rows, offsets = fast
        return rows.astype(int), offsets
    ys, xs, offsets = triangles_cells(image.shape, pts)
    return image[ys, xs].astype(int), offsets


def texels(uv_px: np.ndarray):
    """Texel centres (ix, iy) inside a UV triangle in pixel units and their barycentric
    weights (w0, w1, w2); a triangle holding no centre gives its centroid's texel."""
    xs, ys = uv_px[:, 0], uv_px[:, 1]
    area = (xs[1] - xs[0]) * (ys[2] - ys[0]) - (ys[1] - ys[0]) * (xs[2] - xs[0])
    x0, x1 = int(math.floor(xs.min())), int(math.ceil(xs.max()))
    y0, y1 = int(math.floor(ys.min())), int(math.ceil(ys.max()))
    if abs(area) > 1e-9 and x1 > x0 and y1 > y0:
        gy, gx = np.mgrid[y0:y1, x0:x1] + 0.5
        w0 = ((xs[1] - gx) * (ys[2] - gy) - (ys[1] - gy) * (xs[2] - gx)) / area
        w1 = ((xs[2] - gx) * (ys[0] - gy) - (ys[2] - gy) * (xs[0] - gx)) / area
        w2 = 1 - w0 - w1
        inside = (w0 >= 0) & (w1 >= 0) & (w2 >= 0)
        if inside.any():
            ix, iy = (gx[inside] - 0.5).astype(int), (gy[inside] - 0.5).astype(int)
            return ix, iy, np.stack([w0[inside], w1[inside], w2[inside]], 1)
    cx, cy = xs.mean(), ys.mean()
    return np.array([int(cx)]), np.array([int(cy)]), np.array([[1 / 3, 1 / 3, 1 / 3]])


def texels_each(uv_px: np.ndarray):
    """texels_many by texels, one triangle at a time."""
    got = [texels(t) for t in uv_px]
    offsets = np.zeros(len(uv_px) + 1, np.intp)
    np.cumsum([len(g[0]) for g in got], out=offsets[1:])
    if not got:
        return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros((0, 3)), offsets
    return (*(np.concatenate([g[c] for g in got]) for c in range(3)), offsets)


def texels_many(
    uv_px: np.ndarray,
    *,
    chunk: int = TEXELS_CHUNK,
    one_by_one: int = TEXELS_ONE_BY_ONE,
    batch_min: int = TEXELS_BATCH_MIN,
):
    """texels of many UV triangles in pixel units (n, 3, 2) at once: ix, iy and the
    barycentric weights of every triangle's texels one after the other, each triangle's in
    texels' order, and the offsets (n + 1) where each triangle's start; the same arithmetic
    per texel, without numpy calls per triangle. Triangles with a non-finite corner go
    through texels one by one (which raises, as it did), and so do triangles whose box
    holds more than `one_by_one` texels (its broadcast grid costs less per texel). With
    fewer than `batch_min` boxes to batch, all of them do (the batch's fixed cost)."""
    uv_px = np.asarray(uv_px, dtype=np.float64).reshape(-1, 3, 2)
    n = len(uv_px)
    if not np.isfinite(uv_px).all():
        return texels_each(uv_px)
    from dsfforza import _accel

    fast = _accel.texels_many(uv_px)
    if fast is not None:
        return fast
    xs, ys = uv_px[:, :, 0], uv_px[:, :, 1]
    area = (xs[:, 1] - xs[:, 0]) * (ys[:, 2] - ys[:, 0]) - (ys[:, 1] - ys[:, 0]) * (xs[:, 2] - xs[:, 0])
    x0, x1 = np.floor(xs.min(1)), np.ceil(xs.max(1))
    y0, y1 = np.floor(ys.min(1)), np.ceil(ys.max(1))
    boxed = (np.abs(area) > 1e-9) & (x1 > x0) & (y1 > y0)
    bw = np.where(boxed, x1 - x0, 0).astype(np.int64)
    size = bw * np.where(boxed, y1 - y0, 0).astype(np.int64)
    if int(((size > 0) & (size <= one_by_one)).sum()) < batch_min:
        return texels_each(uv_px)
    x0, y0 = np.where(boxed, x0, 0).astype(np.int64), np.where(boxed, y0, 0).astype(np.int64)
    count = np.zeros(n, np.intp)
    ix, iy, bary, owner = [], [], [], []
    for k in np.nonzero(size > one_by_one)[0].tolist():
        got = texels(uv_px[k])
        for out, part in zip((ix, iy, bary), got, strict=True):
            out.append(part)
        owner.append(np.full(len(got[0]), k, np.intp))
        count[k] = len(got[0])
    size = np.where(size > one_by_one, 0, size)
    for r, c, b, o in _rasterize_chunks(xs, ys, area, x0, y0, bw, size, chunk, with_bary=True):
        ix.append(c)
        iy.append(r)
        bary.append(b)
        owner.append(o)
        count += np.bincount(o, minlength=n)
    # No texel centre inside: the centroid's texel (int() truncates; clipped first, the same
    # comparisons and clips downstream).
    centre = np.nonzero(count == 0)[0]
    if len(centre):
        cx = ((xs[centre, 0] + xs[centre, 1]) + xs[centre, 2]) / 3
        cy = ((ys[centre, 0] + ys[centre, 1]) + ys[centre, 2]) / 3
        ix.append(np.trunc(np.clip(cx, -(2.0**62), 2.0**62)).astype(np.int64))
        iy.append(np.trunc(np.clip(cy, -(2.0**62), 2.0**62)).astype(np.int64))
        bary.append(np.full((len(centre), 3), 1 / 3))
        owner.append(centre)
        count[centre] = 1
    offsets = np.zeros(n + 1, np.intp)
    np.cumsum(count, out=offsets[1:])
    if not owner:
        return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros((0, 3)), offsets
    order = np.argsort(np.concatenate(owner), kind="stable")  # by triangle, each one's in the order found
    return np.concatenate(ix)[order], np.concatenate(iy)[order], np.concatenate(bary)[order], offsets
