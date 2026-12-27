"""Sample body triangles for wheel clearance and side-view depth."""

from __future__ import annotations

import math

import numpy as np

SAMPLE_STEP = 0.008  # m between sample points on body triangles near a wheel


ARCH_CELL = 0.005  # m: the side view's depth cells


def _tri_max_edges(tris: np.ndarray) -> np.ndarray:
    e0 = tris[:, 1] - tris[:, 0]
    e1 = tris[:, 2] - tris[:, 1]
    e2 = tris[:, 0] - tris[:, 2]
    return np.sqrt(
        np.maximum(
            np.maximum((e0 * e0).sum(axis=1), (e1 * e1).sum(axis=1)),
            (e2 * e2).sum(axis=1),
        )
    )


def near_points(
    body: np.ndarray, hub: np.ndarray, reach: float, step: float = SAMPLE_STEP, *, bounds=None, tri_edges=None
) -> np.ndarray:
    """Points on the body triangles within ``reach`` of the hub (box test), sampled about
    every ``step`` metres."""
    lo, hi = hub - reach, hub + reach
    tmin, tmax = bounds if bounds is not None else (body.min(axis=1), body.max(axis=1))
    mask = np.all((tmax >= lo) & (tmin <= hi), axis=1)
    sel = body[mask]
    if not len(sel):
        return np.zeros((0, 3))
    edges = tri_edges[mask] if tri_edges is not None else _tri_max_edges(sel)
    ns = np.clip(np.ceil(edges / step).astype(int), 1, 80)
    out = []
    order = np.argsort(ns, kind="mergesort")
    s_ns = ns[order]
    cuts = np.flatnonzero(s_ns[1:] != s_ns[:-1]) + 1
    starts = np.r_[0, cuts]
    stops = np.r_[cuts, len(s_ns)]
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        n = int(s_ns[a])
        tri = sel[order[a:b]]
        w = _bary_weights(n)
        b_mat = np.ascontiguousarray(tri.transpose(1, 0, 2).reshape(3, -1))
        pts_n = (w @ b_mat).reshape(len(w), len(tri), 3).transpose(1, 0, 2).reshape(-1, 3)
        out.append(pts_n)
    pts = out[0] if len(out) == 1 else np.concatenate(out)
    return pts[np.all((pts >= lo) & (pts <= hi), axis=1)]


def _arch_wheel_gap(
    body: np.ndarray,
    centre: np.ndarray,
    radius: float,
    width: float,
    _outboard: float,
    reach: float,
    *,
    bounds=None,
    tri_edges=None,
) -> float:
    """Exact equivalent of ``wheel_clearance.gap(near_points(body, centre, reach), Wheel(...))``
    for an unsteered wheel at ``centre`` with zero offset, pre-culling triangles strictly inboard
    of ``centre[0]`` or strictly inside ``TYRE_CORE * radius`` before sampling."""
    from dsfforza.convert.wheel_clearance import TYRE_CORE

    lo, hi = centre - reach, centre + reach
    tmin, tmax = bounds if bounds is not None else (body.min(axis=1), body.max(axis=1))
    cx, cy, cz = float(centre[0]), float(centre[1]), float(centre[2])
    mask = (
        (tmax[:, 0] >= lo[0])
        & (tmin[:, 0] <= hi[0])
        & (tmax[:, 1] >= lo[1])
        & (tmin[:, 1] <= hi[1])
        & (tmax[:, 2] >= lo[2])
        & (tmin[:, 2] <= hi[2])
    )
    # Only points with (pt_x - cx) * outboard >= 0 contribute to wc.gap (convex combination).
    if cx > 0.0:
        mask &= tmax[:, 0] >= cx - 1e-12
    else:
        mask &= tmin[:, 0] <= cx + 1e-12
    sel_idx = np.flatnonzero(mask)
    if not len(sel_idx):
        return math.inf
    sel = body[sel_idx]
    core_r = TYRE_CORE * radius
    # Distance to axis (cy, cz) is convex, so its max on a triangle is at one of the 3 corners.
    r2_max = ((sel[:, :, 1] - cy) ** 2 + (sel[:, :, 2] - cz) ** 2).max(axis=1)
    keep_core = r2_max > (core_r - 1e-9) ** 2
    if not keep_core.any():
        return math.inf
    if not keep_core.all():
        sel_idx = sel_idx[keep_core]
        sel = sel[keep_core]
    edges = tri_edges[sel_idx] if tri_edges is not None else _tri_max_edges(sel)
    ns = np.clip(np.ceil(edges / SAMPLE_STEP).astype(int), 1, 80)
    tri_all_in = (
        (tmin[sel_idx, 0] >= lo[0])
        & (tmax[sel_idx, 0] <= hi[0])
        & (tmin[sel_idx, 1] >= lo[1])
        & (tmax[sel_idx, 1] <= hi[1])
        & (tmin[sel_idx, 2] >= lo[2])
        & (tmax[sel_idx, 2] <= hi[2])
    )
    half_w = width / 2.0
    best = math.inf
    order = np.argsort(ns, kind="mergesort")
    s_ns = ns[order]
    cuts = np.flatnonzero(s_ns[1:] != s_ns[:-1]) + 1
    starts = np.r_[0, cuts]
    stops = np.r_[cuts, len(s_ns)]
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        n = int(s_ns[a])
        grp = order[a:b]
        tri = sel[grp]
        w = _bary_weights(n)
        b_mat = np.ascontiguousarray(tri.transpose(1, 0, 2).reshape(3, -1))
        pts = (w @ b_mat).reshape(len(w), len(tri), 3).transpose(1, 0, 2).reshape(-1, 3)
        if not bool(tri_all_in[grp].all()):
            pts = pts[
                (pts[:, 0] >= lo[0])
                & (pts[:, 0] <= hi[0])
                & (pts[:, 1] >= lo[1])
                & (pts[:, 1] <= hi[1])
                & (pts[:, 2] >= lo[2])
                & (pts[:, 2] <= hi[2])
            ]
            if not len(pts):
                continue
        dx = pts[:, 0] - cx
        out = dx if cx > 0.0 else -dx
        keep_x = out >= 0.0
        if not keep_x.any():
            continue
        r = np.hypot(pts[keep_x, 1] - cy, pts[keep_x, 2] - cz)
        keep_r = r > core_r
        if not keep_r.any():
            continue
        q1 = r[keep_r] - radius
        q2 = out[keep_x][keep_r] - half_w
        sdf = np.minimum(np.maximum(q1, q2), 0.0) + np.hypot(np.maximum(q1, 0.0), np.maximum(q2, 0.0))
        val = float(sdf.min())
        best = min(best, val)
    return best


def side_depth(pts: np.ndarray, centre: np.ndarray, outboard: float, extent: float, radius: float, face: float):
    """The wheel and the body round it as seen from the wheel's side, orthographic: per
    ARCH_CELL square of the side view (forward, up) round ``centre``, the outermost x (times
    ``outboard``) of what is there, NaN where nothing is. The tyre is a disc of ``radius`` at its
    outer face's x (``face``, times ``outboard``) that hides the body points inside it and inboard
    of that face (the wheel-well liner, suspension). Returns (depth grid, its origin)."""
    n = int(math.ceil(2 * extent / ARCH_CELL))
    origin = np.array([centre[2] - extent, centre[1] - extent])
    inv_cell = 1.0 / ARCH_CELL
    f = pts[:, 2]
    u = pts[:, 1]
    x = pts[:, 0] * outboard
    fi = np.floor((f - origin[0]) * inv_cell).astype(np.int64)
    ui = np.floor((u - origin[1]) * inv_cell).astype(np.int64)
    ok = (fi >= 0) & (fi < n) & (ui >= 0) & (ui < n)
    r2 = radius * radius
    df = f - centre[2]
    du = u - centre[1]
    ok &= ~((df * df + du * du < r2) & (x < face))
    depth_flat = np.full(n * n, -np.inf)
    if ok.any():
        np.maximum.at(depth_flat, fi[ok] * n + ui[ok], x[ok])
    depth = depth_flat.reshape(n, n)
    gf, gu = np.meshgrid(
        origin[0] + (np.arange(n) + 0.5) * ARCH_CELL, origin[1] + (np.arange(n) + 0.5) * ARCH_CELL, indexing="ij"
    )
    tyre = (gf - centre[2]) ** 2 + (gu - centre[1]) ** 2 < r2
    depth[tyre] = np.maximum(depth[tyre], face)
    depth[np.isinf(depth)] = np.nan
    return depth, origin


_BARY_CACHE: dict[int, np.ndarray] = {}


def _bary_weights(n: int) -> np.ndarray:
    w = _BARY_CACHE.get(n)
    if w is None:
        i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
        keep = i + j <= n
        a, b = i[keep] / n, j[keep] / n
        w = np.stack((1 - a - b, a, b), axis=1)
        _BARY_CACHE[n] = w
    return w


def _cull_occluded_tris(idx_n, tri_max_x, tri_bounds, depth_grid):
    fi0, fi1, ui0, ui1 = tri_bounds
    f0, f1, u0, u1 = fi0[idx_n], fi1[idx_n], ui0[idx_n], ui1[idx_n]
    single = (f0 == f1) & (u0 == u1)
    if single.all():
        return idx_n[tri_max_x[idx_n] > depth_grid[f0, u0]]
    keep = np.zeros(len(idx_n), dtype=bool)
    if single.any():
        keep[single] = tri_max_x[idx_n[single]] > depth_grid[f0[single], u0[single]]
    for pos in np.flatnonzero(~single).tolist():
        ti = int(idx_n[pos])
        if tri_max_x[ti] > float(depth_grid[fi0[ti] : fi1[ti] + 1, ui0[ti] : ui1[ti] + 1].min()):
            keep[pos] = True
    return idx_n[keep]


def _scatter_depth_needed(tc, w, *, all_in: bool, depth_flat, needed_flat, params) -> None:
    from dsfforza import _accel

    if (
        _accel.wheel_side_depth_scatter(
            tc, w, all_in=all_in, depth_flat=depth_flat, needed_flat=needed_flat, params=params
        )
        is not None
    ):
        return
    n_grid, oz, oy, inv_cell, cz, cy, r2, face, outboard, box = params
    lo0, lo1, lo2, hi0, hi1, hi2 = box
    mt = len(tc)
    pz_m = w @ tc[:, :, 2].T
    pz_m -= oz
    pz_m *= inv_cell
    np.floor(pz_m, out=pz_m)
    fi = pz_m.ravel().astype(np.int32)
    ok = (fi >= 0) & (fi < n_grid)
    if not ok.any():
        return
    py_m = w @ tc[:, :, 1].T
    py_m -= oy
    py_m *= inv_cell
    np.floor(py_m, out=py_m)
    ui = py_m.ravel().astype(np.int32)
    ok &= (ui >= 0) & (ui < n_grid)
    if not ok.any():
        return
    ok_idx = np.flatnonzero(ok)
    flat_idx = fi[ok_idx] * n_grid + ui[ok_idx]
    hit = needed_flat[flat_idx]
    if not hit.any():
        return
    hit_pos = ok_idx[hit]
    hit_flat = flat_idx[hit]
    wi, ti = np.divmod(hit_pos, mt)
    w0, w1, w2 = w[wi, 0], w[wi, 1], w[wi, 2]
    t_hit = tc[ti]
    px = w0 * t_hit[:, 0, 0] + w1 * t_hit[:, 1, 0] + w2 * t_hit[:, 2, 0]
    pyh = w0 * t_hit[:, 0, 1] + w1 * t_hit[:, 1, 1] + w2 * t_hit[:, 2, 1]
    pzh = w0 * t_hit[:, 0, 2] + w1 * t_hit[:, 1, 2] + w2 * t_hit[:, 2, 2]
    if not all_in:
        in_box = (px >= lo0) & (px <= hi0) & (pyh >= lo1) & (pyh <= hi1) & (pzh >= lo2) & (pzh <= hi2)
        if not in_box.any():
            return
        px, pyh, pzh, hit_flat = px[in_box], pyh[in_box], pzh[in_box], hit_flat[in_box]
    x = px * outboard
    above = x > depth_flat[hit_flat]
    if above.any():
        x_ab, fi_ab = x[above], hit_flat[above]
        keep_ab = ~(((pzh[above] - cz) ** 2 + (pyh[above] - cy) ** 2 < r2) & (x_ab < face))
        if keep_ab.any():
            np.maximum.at(depth_flat, fi_ab[keep_ab], x_ab[keep_ab])


def _scatter_depth_full(tc, w, *, all_in: bool, depth_flat, params) -> int:
    from dsfforza import _accel

    fast = _accel.wheel_side_depth_scatter(tc, w, all_in=all_in, depth_flat=depth_flat, needed_flat=None, params=params)
    if fast is not None:
        return fast
    n_grid, oz, oy, inv_cell, cz, cy, r2, face, outboard, box = params
    lo0, lo1, lo2, hi0, hi1, hi2 = box
    w0, w1, w2 = w[:, 0:1], w[:, 1:2], w[:, 2:3]
    px = ((w0 * tc[:, 0, 0] + w1 * tc[:, 1, 0]) + w2 * tc[:, 2, 0]).ravel()
    py = ((w0 * tc[:, 0, 1] + w1 * tc[:, 1, 1]) + w2 * tc[:, 2, 1]).ravel()
    pz = ((w0 * tc[:, 0, 2] + w1 * tc[:, 1, 2]) + w2 * tc[:, 2, 2]).ravel()
    if all_in:
        cnt = len(px)
    else:
        in_box = (px >= lo0) & (px <= hi0) & (py >= lo1) & (py <= hi1) & (pz >= lo2) & (pz <= hi2)
        cnt = int(in_box.sum())
        if not cnt:
            return 0
        px, py, pz = px[in_box], py[in_box], pz[in_box]
    x = px * outboard
    fi = np.floor((pz - oz) * inv_cell).astype(np.int32)
    ui = np.floor((py - oy) * inv_cell).astype(np.int32)
    ok = (fi >= 0) & (fi < n_grid) & (ui >= 0) & (ui < n_grid)
    if ok.any():
        flat_idx, x_ok = fi[ok] * n_grid + ui[ok], x[ok]
        above = x_ok > depth_flat[flat_idx]
        if above.any():
            x_ab, fi_ab = x_ok[above], flat_idx[above]
            keep_ab = ~(((pz[ok][above] - cz) ** 2 + (py[ok][above] - cy) ** 2 < r2) & (x_ab < face))
            if keep_ab.any():
                np.maximum.at(depth_flat, fi_ab[keep_ab], x_ab[keep_ab])
    return cnt


def _filter_needed_tris(sel, fi0, fi1, ui0, ui1, needed, n_grid: int, sel_edges=None):
    sat = np.zeros((n_grid + 1, n_grid + 1), dtype=np.int32)
    sat[1:, 1:] = needed.cumsum(axis=0).cumsum(axis=1)
    touches = (sat[fi1 + 1, ui1 + 1] - sat[fi0, ui1 + 1] - sat[fi1 + 1, ui0] + sat[fi0, ui0]) > 0
    edges_out = sel_edges[touches] if sel_edges is not None else None
    return sel[touches], fi0[touches], fi1[touches], ui0[touches], ui1[touches], edges_out


def _scatter_side_depth_pass(
    p_idx,
    *,
    cull_upfront: bool,
    cull_groups: bool,
    sel,
    ns,
    tri_max_x,
    tri_bounds,
    tri_all_in,
    depth_grid,
    depth_flat,
    needed_flat,
    params,
    total_pts: int,
) -> int:
    if not len(p_idx):
        return total_pts
    if cull_upfront and total_pts >= 20:
        p_idx = _cull_occluded_tris(p_idx, tri_max_x, tri_bounds, depth_grid)
        if not len(p_idx):
            return total_pts
    p_ns = ns[p_idx]
    order = np.argsort(-p_ns, kind="mergesort")
    s_idx = p_idx[order]
    s_ns = p_ns[order]
    cuts = np.flatnonzero(s_ns[1:] != s_ns[:-1]) + 1
    starts = np.r_[0, cuts]
    stops = np.r_[cuts, len(s_ns)]
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        n = int(s_ns[a])
        idx_n = s_idx[a:b]
        if cull_groups and total_pts >= 20:
            idx_n = _cull_occluded_tris(idx_n, tri_max_x, tri_bounds, depth_grid)
            if not len(idx_n):
                continue
        tri, all_in_n = sel[idx_n], tri_all_in[idx_n]
        w = _bary_weights(n)
        chunk_t = max(1, 200_000 // max(1, len(w)))
        for start in range(0, len(tri), chunk_t):
            tc = tri[start : start + chunk_t]
            all_in = bool(all_in_n[start : start + chunk_t].all())
            if needed_flat is not None:
                _scatter_depth_needed(
                    tc, w, all_in=all_in, depth_flat=depth_flat, needed_flat=needed_flat, params=params
                )
            else:
                total_pts += _scatter_depth_full(tc, w, all_in=all_in, depth_flat=depth_flat, params=params)
    return total_pts


def _side_depth_from_tris(
    body: np.ndarray,
    centre: np.ndarray,
    outboard: float,
    extent: float,
    radius: float,
    face: float,
    *,
    bounds=None,
    needed: np.ndarray | None = None,
    tri_edges=None,
):
    """Exact equivalent of near_points + side_depth, streaming each triangle-subdivision
    group straight into the depth grid without materialising the full point cloud.
    When `needed` (bool grid of queried cells) is given, only triangles whose 2D bbox
    touches `needed` are rasterized and `depth_grid[~needed]` is left NaN."""
    lo, hi = centre - extent, centre + extent
    tmin, tmax = bounds if bounds is not None else (body.min(axis=1), body.max(axis=1))
    box_mask = np.all((tmax >= lo) & (tmin <= hi), axis=1)
    sel_idx = np.flatnonzero(box_mask)
    if not len(sel_idx):
        return None
    sel = body[sel_idx]
    n_grid = int(math.ceil(2 * extent / ARCH_CELL))
    origin = np.array([centre[2] - extent, centre[1] - extent])
    inv_cell, r2 = 1.0 / ARCH_CELL, radius * radius
    cz, cy, oz, oy = float(centre[2]), float(centre[1]), float(origin[0]), float(origin[1])
    box = (float(lo[0]), float(lo[1]), float(lo[2]), float(hi[0]), float(hi[1]), float(hi[2]))
    use_needed = needed is not None and int(((sel >= lo) & (sel <= hi)).all(axis=2).sum()) >= 20
    total_pts = 20 if use_needed else 0
    fi0 = np.clip(np.floor((sel[:, :, 2].min(axis=1) - oz) * inv_cell).astype(np.int32), 0, n_grid - 1)
    fi1 = np.clip(np.floor((sel[:, :, 2].max(axis=1) - oz) * inv_cell).astype(np.int32), 0, n_grid - 1)
    ui0 = np.clip(np.floor((sel[:, :, 1].min(axis=1) - oy) * inv_cell).astype(np.int32), 0, n_grid - 1)
    ui1 = np.clip(np.floor((sel[:, :, 1].max(axis=1) - oy) * inv_cell).astype(np.int32), 0, n_grid - 1)
    sel_edges = tri_edges[sel_idx] if tri_edges is not None else None
    if use_needed:
        sel, fi0, fi1, ui0, ui1, sel_edges = _filter_needed_tris(sel, fi0, fi1, ui0, ui1, needed, n_grid, sel_edges)
    gf = origin[0] + (np.arange(n_grid) + 0.5) * ARCH_CELL
    gu = origin[1] + (np.arange(n_grid) + 0.5) * ARCH_CELL
    in_circ = (gf[:, None] - cz) ** 2 + (gu[None, :] - cy) ** 2 < r2
    depth_flat = np.full(n_grid * n_grid, np.inf if use_needed else -np.inf)
    depth_grid = depth_flat.reshape(n_grid, n_grid)
    if use_needed:
        depth_grid[needed] = -np.inf
        depth_grid[needed & in_circ] = face
        needed_flat = needed.ravel()
    else:
        depth_grid[in_circ] = face
        needed_flat = None
    params = (n_grid, oz, oy, inv_cell, cz, cy, r2, face, outboard, box)
    if len(sel):
        edges = sel_edges if sel_edges is not None else _tri_max_edges(sel)
        ns = np.clip(np.ceil(edges / (ARCH_CELL / 2)).astype(int), 1, 80)
        tri_max_x = (sel[:, :, 0] * outboard).max(axis=1)
        tri_bounds = (fi0, fi1, ui0, ui1)
        tri_all_in = (sel.min(axis=1) >= lo).all(axis=1) & (sel.max(axis=1) <= hi).all(axis=1)
        outer = tri_max_x >= face - 0.05
        for pass_i, pass_mask in enumerate((outer, ~outer)):
            total_pts = _scatter_side_depth_pass(
                np.flatnonzero(pass_mask),
                cull_upfront=pass_i == 1,
                cull_groups=pass_i == 0,
                sel=sel,
                ns=ns,
                tri_max_x=tri_max_x,
                tri_bounds=tri_bounds,
                tri_all_in=tri_all_in,
                depth_grid=depth_grid,
                depth_flat=depth_flat,
                needed_flat=needed_flat,
                params=params,
                total_pts=total_pts,
            )
    if total_pts < 20:
        return None
    depth_grid[(~needed | np.isinf(depth_grid)) if use_needed else np.isinf(depth_grid)] = np.nan
    return depth_grid, origin
