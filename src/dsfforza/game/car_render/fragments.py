"""Tiled triangle coverage and perspective depth at pixel centres."""

from __future__ import annotations

import numpy as np

TILE = 16  # largest tile side, pixels


def _top_left_mask(ax, ay, bx, by, cx, cy, a, l0, l1, l2):
    """D3D9 top-left fill rule on oriented screen edges so shared edges emit once."""
    sgn = np.where(a < 0, 1.0, -1.0)
    dx0, dy0 = sgn * (cx - bx), sgn * (cy - by)
    dx1, dy1 = sgn * (ax - cx), sgn * (ay - cy)
    dx2, dy2 = sgn * (bx - ax), sgn * (by - ay)
    tl0 = (dy0 > 0) | ((dy0 == 0) & (dx0 < 0))
    tl1 = (dy1 > 0) | ((dy1 == 0) & (dx1 < 0))
    tl2 = (dy2 > 0) | ((dy2 == 0) & (dx2 < 0))
    return ((l0 > 0) | ((l0 == 0) & tl0)) & ((l1 > 0) | ((l1 == 0) & tl1)) & ((l2 > 0) | ((l2 == 0) & tl2))


def _iter_fragments_1x1(sx, sy, sw, x0, y0, area, items, width: int, chunk: int, *, top_left: bool = False):
    """Fast 1D fragment generator for triangles whose pixel bbox is 1x1."""
    for start in range(0, len(items), chunk):
        t = items[start : start + chunk]
        xc = x0[t] + 0.5
        yc = y0[t] + 0.5
        ax, ay, bx, by, cx, cy = sx[t, 0], sy[t, 0], sx[t, 1], sy[t, 1], sx[t, 2], sy[t, 2]
        a = area[t]
        l0 = ((bx - xc) * (cy - yc) - (by - yc) * (cx - xc)) / a
        l1 = ((cx - xc) * (ay - yc) - (cy - yc) * (ax - xc)) / a
        if top_left:
            l2 = ((ax - xc) * (by - yc) - (ay - yc) * (bx - xc)) / a
            f = np.flatnonzero(_top_left_mask(ax, ay, bx, by, cx, cy, a, l0, l1, l2))
        else:
            l2 = 1 - l0 - l1
            f = np.flatnonzero((l0 >= 0) & (l1 >= 0) & (l2 >= 0))
        if not len(f):
            continue
        tri = t[f]
        w = l0[f] * sw[tri, 0] + l1[f] * sw[tri, 1] + l2[f] * sw[tri, 2]
        yield y0[tri] * width + x0[tri], w.astype(np.float32), tri


def _iter_fragments(
    sx,
    sy,
    sw,
    width: int,
    height: int,
    chunk: int = 1 << 18,
    *,
    largest_first: bool = False,
    top_left: bool = False,
):
    """Yield `(k, w, t)` fragment chunks for every pixel centre `(x + 0.5, y + 0.5)` inside
    a screen triangle `(T, 3)`. Triangles are cut into power-of-two tiles up to `TILE` pixels;
    1x1 tiles take a direct 1D path without 3D broadcasting."""
    x0 = np.clip(np.ceil(sx.min(axis=1) - 0.5), 0, width).astype(np.intp)
    x1 = np.clip(np.floor(sx.max(axis=1) - 0.5) + 1, 0, width).astype(np.intp)
    y0 = np.clip(np.ceil(sy.min(axis=1) - 0.5), 0, height).astype(np.intp)
    y1 = np.clip(np.floor(sy.max(axis=1) - 0.5) + 1, 0, height).astype(np.intp)
    area = (sx[:, 1] - sx[:, 0]) * (sy[:, 2] - sy[:, 0]) - (sy[:, 1] - sy[:, 0]) * (sx[:, 2] - sx[:, 0])
    drawn = np.flatnonzero((x0 < x1) & (y0 < y1) & (np.abs(area) > 1e-12))
    if not len(drawn):
        return
    sides = [1 << b for b in range(TILE.bit_length())]
    bw, bh = (x1 - x0)[drawn], (y1 - y0)[drawn]
    tw, th = np.ones_like(bw), np.ones_like(bh)
    for side in sides[1:]:
        tw[bw > side // 2] = side
        th[bh > side // 2] = side
    nx, ny = -(-bw // tw), -(-bh // th)
    order = list(reversed(sides)) if largest_first else sides
    for side_w in order:
        for side_h in order:
            sel = np.flatnonzero((tw == side_w) & (th == side_h))
            if not len(sel):
                continue
            if side_w == 1 and side_h == 1:
                yield from _iter_fragments_1x1(sx, sy, sw, x0, y0, area, drawn[sel], width, chunk, top_left=top_left)
                continue
            count = nx[sel] * ny[sel]
            item = np.repeat(drawn[sel], count)
            local = np.arange(len(item), dtype=np.intp) - np.repeat(np.cumsum(count) - count, count)
            item_nx = np.repeat(nx[sel], count)
            item_x = x0[item] + (local % item_nx) * side_w
            item_y = y0[item] + (local // item_nx) * side_h
            step = max(1, chunk // (side_w * side_h))
            cols = np.arange(side_w, dtype=np.intp)[:, None]
            rows = np.arange(side_h, dtype=np.intp)[:, None]
            for start in range(0, len(item), step):
                t = item[start : start + step]
                x = cols + item_x[start : start + step]  # (side_w, n)
                y = rows + item_y[start : start + step]  # (side_h, n)
                xc = np.where(x < x1[t], x + 0.5, np.nan)[None]  # (1, side_w, n)
                yc = np.where(y < y1[t], y + 0.5, np.nan)[:, None]  # (side_h, 1, n)
                ax, ay, bx, by, cx, cy = sx[t, 0], sy[t, 0], sx[t, 1], sy[t, 1], sx[t, 2], sy[t, 2]
                a = area[t]
                l0 = ((bx - xc) * (cy - yc) - (by - yc) * (cx - xc)) / a
                l1 = ((cx - xc) * (ay - yc) - (cy - yc) * (ax - xc)) / a
                if top_left:
                    l2 = ((ax - xc) * (by - yc) - (ay - yc) * (bx - xc)) / a
                    f = np.flatnonzero(_top_left_mask(ax, ay, bx, by, cx, cy, a, l0, l1, l2))
                else:
                    l2 = 1 - l0 - l1
                    f = np.flatnonzero((l0 >= 0) & (l1 >= 0) & (l2 >= 0))
                if not len(f):
                    continue
                f32 = f.astype(np.int32)
                nt = np.int32(len(t))
                r, rest = np.divmod(f32, np.int32(side_w) * nt)
                c, n = np.divmod(rest, nt)
                tri = t[n]
                w = l0.ravel()[f] * sw[tri, 0] + l1.ravel()[f] * sw[tri, 1] + l2.ravel()[f] * sw[tri, 2]
                yield y[r, n] * width + x[c, n], w.astype(np.float32), tri


def _fragments(sx, sy, sw, width: int, height: int, chunk: int = 1 << 18, *, top_left: bool = False):
    """Every pixel centre (x + 0.5, y + 0.5) inside a screen triangle (T, 3):
    (pixel index y * width + x, 1 / z there, triangle index)."""
    from dsfforza import _accel

    fast = _accel.car_render_fragments(sx, sy, sw, width, height, top_left=top_left)
    if fast is not None:
        return fast
    ks, ws, ts = [], [], []
    for k, w, t in _iter_fragments(sx, sy, sw, width, height, chunk, top_left=top_left):
        ks.append(k)
        ws.append(w)
        ts.append(t)
    if not ks:
        empty = np.zeros(0, np.int64)
        return empty, np.zeros(0, np.float32), empty
    return np.concatenate(ks), np.concatenate(ws), np.concatenate(ts)
