"""Damage grids, votes, UV1, exposure, displacement and pins."""

from __future__ import annotations

import ctypes

import numpy as np

from . import runtime
from .abi import _C_DBL_P, _C_I8_P, _C_I32, _C_I32_P, _C_I64_P, _C_U8_P, _C_VOID_P


def grid_nearest(
    pts: np.ndarray,
    grid_meta: tuple,
    queries: np.ndarray,
    k: int,
    cell: float,
    slack: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    lo, size, ckeys_s, codes_s, cstart_s, ccount_s, corder = grid_meta
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    q_c = np.ascontiguousarray(queries, dtype=np.float64).reshape(-1, 3)
    n_pts, n_q = len(pts_c), len(q_c)
    if n_pts <= 0 or n_q <= 0 or k <= 0:
        return None
    want = min(int(k), n_pts)
    if want + 8 > 128 and n_pts > 128:
        return None
    ck_c = np.ascontiguousarray(ckeys_s, dtype=np.int64).reshape(-1, 3)
    co_c = np.ascontiguousarray(codes_s, dtype=np.int64).ravel()
    cs_c = np.ascontiguousarray(cstart_s, dtype=np.int64).ravel()
    cc_c = np.ascontiguousarray(ccount_s, dtype=np.int64).ravel()
    ord_c = np.ascontiguousarray(corder, dtype=np.int64).ravel()
    out_d = np.empty((n_q, want), dtype=np.float64)
    out_i = np.empty((n_q, want), dtype=np.int64)
    out_c = np.empty(n_q, dtype=np.int64)
    out_slow = np.empty(n_q, dtype=np.uint8)
    rc = lib.dsff_grid_nearest(
        pts_c.ctypes.data_as(_C_DBL_P),
        n_pts,
        float(cell),
        float(slack),
        int(lo[0]),
        int(lo[1]),
        int(lo[2]),
        int(size[0]),
        int(size[1]),
        int(size[2]),
        ck_c.ctypes.data_as(_C_I64_P),
        co_c.ctypes.data_as(_C_I64_P),
        cs_c.ctypes.data_as(_C_I64_P),
        cc_c.ctypes.data_as(_C_I64_P),
        len(co_c),
        ord_c.ctypes.data_as(_C_I64_P),
        q_c.ctypes.data_as(_C_DBL_P),
        n_q,
        int(k),
        out_d.ctypes.data_as(_C_DBL_P),
        out_i.ctypes.data_as(_C_I64_P),
        out_c.ctypes.data_as(_C_I64_P),
        out_slow.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_d, out_i, out_c, out_slow


def uv1_lookup(
    tri_data: tuple,
    q_pts: np.ndarray,
    has_nrm: np.ndarray,
    nrm_pts: np.ndarray,
    tri_idx: np.ndarray,
    lens: np.ndarray,
    facing_weight: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    corners_p, edges_p, tnormals_p, tuvs_p = tri_data
    n_tris = len(corners_p)
    q_c = np.ascontiguousarray(q_pts, dtype=np.float64).reshape(-1, 3)
    has_c = np.ascontiguousarray(has_nrm, dtype=np.uint8).ravel()
    nrm_c = np.ascontiguousarray(nrm_pts, dtype=np.float64).reshape(-1, 3)
    ti_c = np.ascontiguousarray(tri_idx, dtype=np.int64).ravel()
    len_c = np.ascontiguousarray(lens, dtype=np.int64).ravel()
    n_q = len(q_c)
    if n_q <= 0 or n_tris <= 0 or len(has_c) != n_q or len(nrm_c) != n_q or len(len_c) != n_q:
        return None
    out_u = np.empty(n_q, dtype=np.float64)
    out_v = np.empty(n_q, dtype=np.float64)
    out_tri = np.empty(n_q, dtype=np.int64)
    out_bad = np.empty(n_q, dtype=np.uint8)
    rc = lib.dsff_uv1_lookup(
        corners_p.ctypes.data_as(_C_DBL_P),
        edges_p.ctypes.data_as(_C_DBL_P),
        tnormals_p.ctypes.data_as(_C_DBL_P),
        tuvs_p.ctypes.data_as(_C_DBL_P),
        n_tris,
        q_c.ctypes.data_as(_C_DBL_P),
        has_c.ctypes.data_as(_C_U8_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        ti_c.ctypes.data_as(_C_I64_P),
        len_c.ctypes.data_as(_C_I64_P),
        n_q,
        float(facing_weight),
        out_u.ctypes.data_as(_C_DBL_P),
        out_v.ctypes.data_as(_C_DBL_P),
        out_tri.ctypes.data_as(_C_I64_P),
        out_bad.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_u, out_v, out_tri, out_bad


def damage_votes(
    tri_data: tuple,
    q_pts: np.ndarray,
    has_nrm: np.ndarray,
    nrm_pts: np.ndarray,
    cell: float,
    facing_weight: float,
    reach: float | None,
) -> tuple[np.ndarray, np.ndarray] | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    corners_p, edges_p, tnormals_p, lo_p, hi_p, rank_p, pair_p = tri_data
    n_tris = len(corners_p)
    q_c = np.ascontiguousarray(q_pts, dtype=np.float64).reshape(-1, 3)
    has_c = np.ascontiguousarray(has_nrm, dtype=np.uint8).ravel()
    nrm_c = np.ascontiguousarray(nrm_pts, dtype=np.float64).reshape(-1, 3)
    n_q = len(q_c)
    if n_q <= 0 or n_tris <= 0:
        return None
    out_pair = np.empty(n_q, dtype=np.int32)
    out_slow = np.empty(n_q, dtype=np.uint8)
    rc = lib.dsff_damage_votes(
        corners_p.ctypes.data_as(_C_DBL_P),
        edges_p.ctypes.data_as(_C_DBL_P),
        tnormals_p.ctypes.data_as(_C_DBL_P),
        lo_p.ctypes.data_as(_C_I64_P),
        hi_p.ctypes.data_as(_C_I64_P),
        rank_p.ctypes.data_as(_C_I32_P),
        pair_p.ctypes.data_as(_C_I32_P),
        n_tris,
        q_c.ctypes.data_as(_C_DBL_P),
        has_c.ctypes.data_as(_C_U8_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        n_q,
        float(cell),
        float(facing_weight),
        1 if reach is not None else 0,
        float(reach) if reach is not None else 0.0,
        out_pair.ctypes.data_as(_C_I32_P),
        out_slow.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_pair, out_slow


def border_motion(pts: np.ndarray, pair_ids: np.ndarray, seam_border: float) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    pids_c = np.ascontiguousarray(pair_ids, dtype=np.int32).ravel()
    n_pts = len(pts_c)
    if n_pts == 0:
        return np.empty(0, dtype=np.int32)
    out = np.empty(n_pts, dtype=np.int32)
    rc = lib.dsff_border_motion(
        pts_c.ctypes.data_as(_C_DBL_P),
        pids_c.ctypes.data_as(_C_I32_P),
        n_pts,
        float(seam_border),
        out.ctypes.data_as(_C_I32_P),
    )
    if rc != 0:
        return None
    return out


class GridHandle:
    """Opaque persistent 3D spatial grid handle for repeated `grid_nearest` queries."""

    def __init__(self, lib: ctypes.CDLL, handle: int, n_pts: int) -> None:
        self._lib = lib
        self._handle = handle
        self.n_pts = n_pts

    @property
    def closed(self) -> bool:
        return self._handle == 0

    def close(self) -> None:
        """Release the native spatial grid handle (idempotent)."""
        h = self._handle
        if h:
            self._handle = 0
            self._lib.dsff_grid_destroy(_C_VOID_P(h))

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> GridHandle:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def nearest(
        self,
        queries: np.ndarray,
        k: int,
        slack: float,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
        """Query `k` nearest points on this persistent grid."""
        return grid_nearest_handle(self, queries, k, slack)


def grid_create(pts: np.ndarray, grid_meta: tuple, cell: float) -> GridHandle | None:
    """Create a persistent native spatial grid handle (owns dense table + copies of grid arrays)."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    lo, size, ckeys_s, codes_s, cstart_s, ccount_s, corder = grid_meta
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    n_pts = len(pts_c)
    if n_pts <= 0:
        return None
    ck_c = np.ascontiguousarray(ckeys_s, dtype=np.int64).reshape(-1, 3)
    co_c = np.ascontiguousarray(codes_s, dtype=np.int64).ravel()
    cs_c = np.ascontiguousarray(cstart_s, dtype=np.int64).ravel()
    cc_c = np.ascontiguousarray(ccount_s, dtype=np.int64).ravel()
    ord_c = np.ascontiguousarray(corder, dtype=np.int64).ravel()
    if len(ord_c) != n_pts or not (len(ck_c) == len(co_c) == len(cs_c) == len(cc_c)):
        return None
    if int(ord_c.min()) < 0 or int(ord_c.max()) >= n_pts:
        return None
    if len(cs_c) and bool(np.any((cs_c < 0) | (cc_c < 0) | (cs_c > n_pts) | (cc_c > (n_pts - cs_c)))):
        return None
    handle = lib.dsff_grid_create(
        pts_c.ctypes.data_as(_C_DBL_P),
        n_pts,
        float(cell),
        int(lo[0]),
        int(lo[1]),
        int(lo[2]),
        int(size[0]),
        int(size[1]),
        int(size[2]),
        ck_c.ctypes.data_as(_C_I64_P),
        co_c.ctypes.data_as(_C_I64_P),
        cs_c.ctypes.data_as(_C_I64_P),
        cc_c.ctypes.data_as(_C_I64_P),
        len(co_c),
        ord_c.ctypes.data_as(_C_I64_P),
    )
    if not handle:
        return None
    return GridHandle(lib, int(handle), n_pts)


def grid_destroy(handle: GridHandle | None) -> None:
    """Release a `GridHandle` (no-op if None or already closed)."""
    if handle is not None:
        handle.close()


def grid_nearest_handle(
    handle: GridHandle,
    queries: np.ndarray,
    k: int,
    slack: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Query `k` nearest neighbours using a persistent `GridHandle`."""
    if handle is None or handle.closed:
        return None
    q_c = np.ascontiguousarray(queries, dtype=np.float64).reshape(-1, 3)
    n_q = len(q_c)
    n_pts = handle.n_pts
    if n_pts <= 0 or n_q <= 0 or k <= 0:
        return None
    want = min(int(k), n_pts)
    if want + 8 > 128 and n_pts > 128:
        return None
    out_d = np.empty((n_q, want), dtype=np.float64)
    out_i = np.empty((n_q, want), dtype=np.int64)
    out_c = np.empty(n_q, dtype=np.int64)
    out_slow = np.empty(n_q, dtype=np.uint8)
    rc = handle._lib.dsff_grid_nearest_handle(
        _C_VOID_P(handle._handle),
        q_c.ctypes.data_as(_C_DBL_P),
        n_q,
        int(k),
        float(slack),
        out_d.ctypes.data_as(_C_DBL_P),
        out_i.ctypes.data_as(_C_I64_P),
        out_c.ctypes.data_as(_C_I64_P),
        out_slow.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_d, out_i, out_c, out_slow


def exposed_ray_visibility(
    tris: np.ndarray,
    occ_tris: np.ndarray,
    occ_zid: np.ndarray,
    dirs: np.ndarray,
    n_zones: int,
    *,
    ray_eps: float = 1e-3,
    ray_cell: float = 0.08,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Upper-hemisphere 7-probe ray-panel visibility matching `damage/exposed.py:_ray_panel_visibility`."""
    lib = runtime._load_kernel()
    if lib is None or n_zones < 0:
        return None
    t_c = np.ascontiguousarray(tris, dtype=np.float64)
    o_c = np.ascontiguousarray(occ_tris, dtype=np.float64)
    z_c = np.ascontiguousarray(occ_zid, dtype=np.int8).ravel()
    d_c = np.ascontiguousarray(dirs, dtype=np.float64)
    if t_c.ndim != 3 or t_c.shape[1:] != (3, 3) or o_c.ndim != 3 or o_c.shape[1:] != (3, 3):
        return None
    if len(z_c) != len(o_c) or d_c.ndim != 2 or d_c.shape[1] != 3:
        return None
    n_tris = len(t_c)
    best_miss = np.empty(n_tris, dtype=np.float64)
    best_panel = np.empty((n_tris, int(n_zones)), dtype=np.float64)
    if n_tris == 0:
        return best_miss, best_panel
    o_p = o_c.ctypes.data_as(_C_DBL_P) if len(o_c) else ctypes.cast(0, _C_DBL_P)
    z_p = z_c.ctypes.data_as(_C_I8_P) if len(z_c) else ctypes.cast(0, _C_I8_P)
    d_p = d_c.ctypes.data_as(_C_DBL_P) if len(d_c) else ctypes.cast(0, _C_DBL_P)
    p_p = best_panel.ctypes.data_as(_C_DBL_P) if n_zones > 0 else ctypes.cast(0, _C_DBL_P)
    rc = lib.dsff_exposed_ray_visibility(
        t_c.ctypes.data_as(_C_DBL_P),
        n_tris,
        o_p,
        z_p,
        len(o_c),
        d_p,
        len(d_c),
        int(n_zones),
        float(ray_eps),
        float(ray_cell),
        best_miss.ctypes.data_as(_C_DBL_P),
        p_p,
    )
    return (best_miss, best_panel) if rc == 0 else None


def uv1_lookup_handle(
    handle: GridHandle,
    grid_values: np.ndarray,
    tri_data: tuple,
    q_pts: np.ndarray,
    has_nrm: np.ndarray,
    nrm_pts: np.ndarray,
    k: int,
    slack: float,
    facing_weight: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Fused persistent-GridHandle nearest-k + UV1 closest-triangle scoring + Neumaier3 interpolation."""
    if handle is None or handle.closed:
        return None
    corners_p, edges_p, tnormals_p, tuvs_p = tri_data
    n_tris = len(corners_p)
    vals_c = (
        grid_values
        if (grid_values.dtype == np.int64 and grid_values.flags.c_contiguous and grid_values.ndim == 1)
        else np.ascontiguousarray(grid_values, dtype=np.int64).ravel()
    )
    q_c = (
        q_pts
        if (q_pts.dtype == np.float64 and q_pts.flags.c_contiguous and q_pts.ndim == 2 and q_pts.shape[1] == 3)
        else np.ascontiguousarray(q_pts, dtype=np.float64).reshape(-1, 3)
    )
    has_c = (
        has_nrm.view(np.uint8).ravel()
        if (isinstance(has_nrm, np.ndarray) and has_nrm.dtype in (np.uint8, np.bool_) and has_nrm.flags.c_contiguous)
        else np.ascontiguousarray(has_nrm, dtype=np.uint8).ravel()
    )
    nrm_c = (
        nrm_pts
        if (nrm_pts.dtype == np.float64 and nrm_pts.flags.c_contiguous and nrm_pts.ndim == 2 and nrm_pts.shape[1] == 3)
        else np.ascontiguousarray(nrm_pts, dtype=np.float64).reshape(-1, 3)
    )
    n_q = len(q_c)
    if len(vals_c) != handle.n_pts or len(has_c) != n_q or len(nrm_c) != n_q or n_tris <= 0 or k <= 0:
        return None
    out_u = np.empty(n_q, dtype=np.float64)
    out_v = np.empty(n_q, dtype=np.float64)
    out_tri = np.empty(n_q, dtype=np.int64)
    out_bad = np.empty(n_q, dtype=np.uint8)
    if n_q == 0:
        return out_u, out_v, out_tri, out_bad.view(bool)
    rc = handle._lib.dsff_uv1_lookup_handle(
        _C_VOID_P(handle._handle),
        vals_c.ctypes.data_as(_C_I64_P),
        corners_p.ctypes.data_as(_C_DBL_P),
        edges_p.ctypes.data_as(_C_DBL_P),
        tnormals_p.ctypes.data_as(_C_DBL_P),
        tuvs_p.ctypes.data_as(_C_DBL_P),
        n_tris,
        q_c.ctypes.data_as(_C_DBL_P),
        has_c.ctypes.data_as(_C_U8_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        n_q,
        int(k),
        float(slack),
        float(facing_weight),
        out_u.ctypes.data_as(_C_DBL_P),
        out_v.ctypes.data_as(_C_DBL_P),
        out_tri.ctypes.data_as(_C_I64_P),
        out_bad.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return out_u, out_v, out_tri, out_bad.view(bool)


class DamageVotesHandle:
    """Opaque persistent CSR block-index handle for repeated `damage_votes` queries."""

    def __init__(self, lib: ctypes.CDLL, handle: int) -> None:
        self._lib = lib
        self._handle = handle

    @property
    def closed(self) -> bool:
        return self._handle == 0

    def close(self) -> None:
        """Release the native votes handle (idempotent)."""
        h = self._handle
        if h:
            self._handle = 0
            self._lib.dsff_damage_votes_destroy(_C_VOID_P(h))

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> DamageVotesHandle:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def query(
        self,
        q_pts: np.ndarray,
        has_nrm: np.ndarray,
        nrm_pts: np.ndarray,
        cell: float,
        facing_weight: float,
        reach: float | None,
    ) -> tuple[np.ndarray, np.ndarray] | None:
        return damage_votes_query(self, q_pts, has_nrm, nrm_pts, cell, facing_weight, reach)


def damage_votes_create(tri_data: tuple) -> DamageVotesHandle | None:
    """Build a persistent native CSR block index over damage vote triangles."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    corners_p, edges_p, tnormals_p, lo_p, hi_p, rank_p, pair_p = tri_data
    corners_c = np.ascontiguousarray(corners_p, dtype=np.float64)
    edges_c = np.ascontiguousarray(edges_p, dtype=np.float64)
    tnormals_c = np.ascontiguousarray(tnormals_p, dtype=np.float64)
    lo_c = np.ascontiguousarray(lo_p, dtype=np.int64)
    hi_c = np.ascontiguousarray(hi_p, dtype=np.int64)
    rank_c = np.ascontiguousarray(rank_p, dtype=np.int32)
    pair_c = np.ascontiguousarray(pair_p, dtype=np.int32)
    n_tris = int(corners_c.shape[0]) if corners_c.ndim >= 1 else -1
    if n_tris < 0 or n_tris > 0x7FFFFFFF:
        return None
    if (
        corners_c.shape not in ((n_tris, 9), (n_tris, 3, 3))
        or edges_c.shape not in ((n_tris, 6), (n_tris, 2, 3))
        or tnormals_c.shape != (n_tris, 3)
        or lo_c.shape != (n_tris, 3)
        or hi_c.shape != (n_tris, 3)
        or rank_c.shape != (n_tris,)
        or pair_c.shape != (n_tris,)
    ):
        return None
    c_p = corners_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P)
    e_p = edges_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P)
    n_p = tnormals_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P)
    l_p = lo_c.ctypes.data_as(_C_I64_P) if n_tris else ctypes.cast(0, _C_I64_P)
    h_p = hi_c.ctypes.data_as(_C_I64_P) if n_tris else ctypes.cast(0, _C_I64_P)
    r_p = rank_c.ctypes.data_as(_C_I32_P) if n_tris else ctypes.cast(0, _C_I32_P)
    p_p = pair_c.ctypes.data_as(_C_I32_P) if n_tris else ctypes.cast(0, _C_I32_P)
    handle = lib.dsff_damage_votes_create(c_p, e_p, n_p, l_p, h_p, r_p, p_p, n_tris)
    return DamageVotesHandle(lib, int(handle)) if handle else None


def damage_votes_destroy(handle: DamageVotesHandle | None) -> None:
    """Release a `DamageVotesHandle` (no-op if None or already closed)."""
    if handle is not None:
        handle.close()


def damage_votes_query(
    handle: DamageVotesHandle,
    q_pts: np.ndarray,
    has_nrm: np.ndarray,
    nrm_pts: np.ndarray,
    cell: float,
    facing_weight: float,
    reach: float | None,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Query panel votes using a persistent `DamageVotesHandle`."""
    if handle is None or handle.closed:
        return None
    q_c = np.ascontiguousarray(q_pts, dtype=np.float64).reshape(-1, 3)
    has_c = np.ascontiguousarray(has_nrm, dtype=np.uint8).ravel()
    nrm_c = np.ascontiguousarray(nrm_pts, dtype=np.float64).reshape(-1, 3)
    n_q = len(q_c)
    if len(has_c) != n_q or len(nrm_c) != n_q:
        return None
    out_pair = np.empty(n_q, dtype=np.int32)
    out_slow = np.empty(n_q, dtype=np.uint8)
    if n_q == 0:
        return out_pair, out_slow.view(bool)
    rc = handle._lib.dsff_damage_votes_query(
        _C_VOID_P(handle._handle),
        q_c.ctypes.data_as(_C_DBL_P),
        has_c.ctypes.data_as(_C_U8_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        n_q,
        float(cell),
        float(facing_weight),
        1 if reach is not None else 0,
        float(reach) if reach is not None else 0.0,
        out_pair.ctypes.data_as(_C_I32_P),
        out_slow.ctypes.data_as(_C_U8_P),
    )
    return (out_pair, out_slow.view(bool)) if rc == 0 else None


def exposed_smooth_labels(
    labels: np.ndarray,
    areas: np.ndarray,
    corners: np.ndarray,
    *,
    passes: int = 2,
    island_area: float = 0.08,
    island_triangles: int = 3,
    island_area_max: float = 0.3,
) -> tuple[np.ndarray, int] | None:
    """Exact C++ translation of `damage/exposed.py:smooth_labels` on int32 label IDs & int64 `(N, 3, 3)` corners."""
    lib = runtime._load_kernel()
    if lib is None or passes < 0:
        return None
    lbl_c = np.array(labels, dtype=np.int32, copy=True, order="C").ravel()
    areas_c = np.ascontiguousarray(areas, dtype=np.float64).ravel()
    corners_c = np.ascontiguousarray(corners, dtype=np.int64)
    n = len(lbl_c)
    if len(areas_c) != n or (n > 0 and corners_c.shape != (n, 3, 3)):
        return None
    if n == 0:
        return lbl_c, 0
    merged = _C_I32()
    rc = lib.dsff_exposed_smooth_labels(
        lbl_c.ctypes.data_as(_C_I32_P),
        areas_c.ctypes.data_as(_C_DBL_P),
        corners_c.ctypes.data_as(_C_I64_P),
        n,
        int(passes),
        float(island_area),
        int(island_triangles),
        float(island_area_max),
        ctypes.byref(merged),
    )
    return (lbl_c, int(merged.value)) if rc == 0 else None


def damage_normal_deltas(
    buf: bytearray,
    stride: int,
    o5: int,
    tri_loc: np.ndarray,
    v_arr: np.ndarray,
    pos_arr: np.ndarray,
    dmg_arr: np.ndarray,
    *,
    same_pos: bool,
) -> bool:
    """Exact C++ replacement for `convert/damage/plan.py:_write_normal_deltas`."""
    lib = runtime._load_kernel()
    if lib is None:
        return False
    nv = int(len(v_arr))
    if nv == 0:
        return True
    u8 = np.frombuffer(buf, dtype=np.uint8)
    tl_c = np.ascontiguousarray(tri_loc, dtype=np.int32).reshape(-1, 3)
    va_c = np.ascontiguousarray(v_arr, dtype=np.int64)
    pos_c = np.ascontiguousarray(pos_arr, dtype=np.float64).reshape(nv, 3)
    dmg_c = pos_c if same_pos else np.ascontiguousarray(dmg_arr, dtype=np.float64).reshape(nv, 3)
    rc = int(
        lib.dsff_damage_normal_deltas(
            u8.ctypes.data_as(_C_U8_P),
            int(u8.size),
            int(stride),
            int(o5),
            tl_c.ctypes.data_as(_C_I32_P) if len(tl_c) else ctypes.cast(0, _C_I32_P),
            int(len(tl_c)),
            va_c.ctypes.data_as(_C_I64_P),
            pos_c.ctypes.data_as(_C_DBL_P),
            dmg_c.ctypes.data_as(_C_DBL_P),
            nv,
            1 if same_pos else 0,
        )
    )
    return rc == 0


def pin_weights(pts: np.ndarray, queries: np.ndarray, seam_reach: float) -> np.ndarray | None:
    """Exact C++ spatial-grid + SSE2 replacement for `DamagePlan._pin_weights_batch`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    n_q = int(len(queries))
    out = np.empty(n_q, dtype=np.float64)
    if n_q == 0:
        return out
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    q_c = np.ascontiguousarray(queries, dtype=np.float64).reshape(n_q, 3)
    rc = int(
        lib.dsff_pin_weights(
            pts_c.ctypes.data_as(_C_DBL_P) if len(pts_c) else ctypes.cast(0, _C_DBL_P),
            int(len(pts_c)),
            q_c.ctypes.data_as(_C_DBL_P),
            n_q,
            float(seam_reach),
            out.ctypes.data_as(_C_DBL_P),
        )
    )
    return out if rc == 0 else None


def exposed_zone_votes(
    tris: np.ndarray,
    z_axis: np.ndarray,
    z_across0: np.ndarray,
    z_across1: np.ndarray,
    z_sign: np.ndarray,
    z_clearance: np.ndarray,
    z_has_reach: np.ndarray,
    z_reach: np.ndarray,
    z_off: np.ndarray,
    z_len: np.ndarray,
    cell_codes: np.ndarray,
    cell_d0: np.ndarray,
    bay_cell: float,
    zone_step: float,
    zone_share: float,
) -> np.ndarray | None:
    """Exact C++ replacement for `convert/damage/exposed.py:zone_votes`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    tris_c = np.ascontiguousarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    n_tris = int(len(tris_c))
    out = np.empty(n_tris, dtype=np.int32)
    if n_tris == 0:
        return out
    n_zones = int(len(z_axis))
    rc = int(
        lib.dsff_exposed_zone_votes(
            tris_c.ctypes.data_as(_C_DBL_P),
            n_tris,
            n_zones,
            z_axis.ctypes.data_as(_C_I32_P) if n_zones else ctypes.cast(0, _C_I32_P),
            z_across0.ctypes.data_as(_C_I32_P) if n_zones else ctypes.cast(0, _C_I32_P),
            z_across1.ctypes.data_as(_C_I32_P) if n_zones else ctypes.cast(0, _C_I32_P),
            z_sign.ctypes.data_as(_C_DBL_P) if n_zones else ctypes.cast(0, _C_DBL_P),
            z_clearance.ctypes.data_as(_C_DBL_P) if n_zones else ctypes.cast(0, _C_DBL_P),
            z_has_reach.ctypes.data_as(_C_U8_P) if n_zones else ctypes.cast(0, _C_U8_P),
            z_reach.ctypes.data_as(_C_DBL_P) if n_zones else ctypes.cast(0, _C_DBL_P),
            z_off.ctypes.data_as(_C_I64_P) if n_zones else ctypes.cast(0, _C_I64_P),
            z_len.ctypes.data_as(_C_I64_P) if n_zones else ctypes.cast(0, _C_I64_P),
            cell_codes.ctypes.data_as(_C_I64_P) if len(cell_codes) else ctypes.cast(0, _C_I64_P),
            cell_d0.ctypes.data_as(_C_DBL_P) if len(cell_d0) else ctypes.cast(0, _C_DBL_P),
            float(bay_cell),
            float(zone_step),
            float(zone_share),
            out.ctypes.data_as(_C_I32_P),
        )
    )
    return out if rc == 0 else None
