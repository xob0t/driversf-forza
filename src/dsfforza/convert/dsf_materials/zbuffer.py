"""Rasterise lamp triangles into depth and interpolated UV samples."""

from __future__ import annotations

import numpy as np

from dsfforza.convert.dsf_materials.base import VISIBLE_STEP

ZBUFFER_CHUNK = 1 << 21  # _zbuffer: bounding-box samples tested at a time


def _top_left_inside(xt: np.ndarray, yt: np.ndarray, a: np.ndarray, w0, w1, w2) -> np.ndarray:
    """D3D9 top-left fill rule on oriented 2D triangle edges so shared edges emit once."""
    sgn = np.where(a < 0, 1.0, -1.0)
    dx0, dy0 = sgn * (xt[:, 2] - xt[:, 1]), sgn * (yt[:, 2] - yt[:, 1])
    dx1, dy1 = sgn * (xt[:, 0] - xt[:, 2]), sgn * (yt[:, 0] - yt[:, 2])
    dx2, dy2 = sgn * (xt[:, 1] - xt[:, 0]), sgn * (yt[:, 1] - yt[:, 0])
    tl0 = (dy0 > 0) | ((dy0 == 0) & (dx0 < 0))
    tl1 = (dy1 > 0) | ((dy1 == 0) & (dx1 < 0))
    tl2 = (dy2 > 0) | ((dy2 == 0) & (dx2 < 0))
    return ((w0 > 0) | ((w0 == 0) & tl0)) & ((w1 > 0) | ((w1 == 0) & tl1)) & ((w2 > 0) | ((w2 == 0) & tl2))


def _zbuffer_fragments(
    pos: np.ndarray,
    uvs: np.ndarray,
    x0: float,
    y0: float,
    width: int,
    height: int,
    *,
    cull_sign: int = 0,
    step_x: float = VISIBLE_STEP,
    step_y: float = VISIBLE_STEP,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Every triangle fragment (sample_idx, z, u, v) on `_zbuffer`'s orthographic grid.
    When `cull_sign` is +1 or -1, only triangles whose 2D signed area has that sign
    (matching GPU backface culling `rs_cullmode = 2`) are emitted."""
    P, U, W, H = pos, uvs, width, height
    if not len(P):
        return (
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.float64),
            np.empty(0, dtype=np.float64),
            np.empty(0, dtype=np.float64),
        )
    from dsfforza import _accel

    fast = _accel.zbuffer_fragments(P, U, x0, y0, W, H, cull_sign=cull_sign, step_x=step_x, step_y=step_y)
    if fast is not None:
        return fast
    n = len(P)
    X = (P[:, :, 0] - x0) / step_x
    Y = (P[:, :, 1] - y0) / step_y
    Z = P[:, :, 2]
    if not (np.isfinite(X).all() and np.isfinite(Y).all()):
        raise ValueError("cannot convert float NaN to integer")
    area = (X[:, 1] - X[:, 0]) * (Y[:, 2] - Y[:, 0]) - (Y[:, 1] - Y[:, 0]) * (X[:, 2] - X[:, 0])
    gx0 = np.trunc(X.min(1))
    gy0 = np.trunc(Y.min(1))
    bw = np.ceil(X.max(1)) + 1 - gx0
    bh = np.ceil(Y.max(1)) + 1 - gy0
    if cull_sign > 0:
        facing = area > 1e-9
    elif cull_sign < 0:
        facing = area < -1e-9
    else:
        facing = ~(np.abs(area) < 1e-9)
    drawn = facing & (bw > 0) & (bh > 0)
    bw = np.where(drawn, bw, 0).astype(np.int64)
    size = bw * np.where(drawn, bh, 0).astype(np.int64)
    gx0, gy0 = np.where(drawn, gx0, 0).astype(np.int64), np.where(drawn, gy0, 0).astype(np.int64)
    s_parts, z_parts, u_parts, v_parts = [], [], [], []
    done = 0
    while done < n:
        end = done + max(1, int(np.searchsorted(np.cumsum(size[done:]), ZBUFFER_CHUNK, "right")))
        sel = np.arange(done, end)[size[done:end] > 0]
        done = end
        if not len(sel):
            continue
        k = size[sel].astype(np.intp, copy=False)
        tri = np.repeat(sel, k)
        local = np.arange(int(k.sum())) - np.repeat(np.cumsum(k) - k, k)
        w = bw[tri]
        gx = (local % w + gx0[tri]) + 0.5
        gy = (local // w + gy0[tri]) + 0.5
        Xt, Yt, a = X[tri], Y[tri], area[tri]
        w0 = ((Xt[:, 1] - gx) * (Yt[:, 2] - gy) - (Yt[:, 1] - gy) * (Xt[:, 2] - gx)) / a
        w1 = ((Xt[:, 2] - gx) * (Yt[:, 0] - gy) - (Yt[:, 2] - gy) * (Xt[:, 0] - gx)) / a
        w2 = ((Xt[:, 0] - gx) * (Yt[:, 1] - gy) - (Yt[:, 0] - gy) * (Xt[:, 1] - gx)) / a
        inside = _top_left_inside(Xt, Yt, a, w0, w1, w2)
        Zt = Z[tri]
        z = w0 * Zt[:, 0] + w1 * Zt[:, 1] + w2 * Zt[:, 2]
        ix, iy = gx.astype(np.int64), gy.astype(np.int64)
        ok = np.nonzero(inside & (ix >= 0) & (iy >= 0) & (ix < W) & (iy < H) & (z > -np.inf))[0]
        if not len(ok):
            continue
        Ut = U[tri[ok]]
        w0, w1, w2 = w0[ok], w1[ok], w2[ok]
        s_parts.append(iy[ok] * W + ix[ok])
        z_parts.append(z[ok])
        u_parts.append(w0 * Ut[:, 0, 0] + w1 * Ut[:, 1, 0] + w2 * Ut[:, 2, 0])
        v_parts.append(w0 * Ut[:, 0, 1] + w1 * Ut[:, 1, 1] + w2 * Ut[:, 2, 1])
    if not s_parts:
        empty_f = np.empty(0, dtype=np.float64)
        return np.empty(0, dtype=np.int64), empty_f, empty_f, empty_f
    return (
        np.concatenate(s_parts),
        np.concatenate(z_parts),
        np.concatenate(u_parts),
        np.concatenate(v_parts),
    )
