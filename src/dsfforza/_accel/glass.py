"""Lens intersections, glass panes and donor pieces."""

from __future__ import annotations

import ctypes

import numpy as np

from . import runtime
from .abi import _C_DBL_P, _C_I32, _C_I32_P, _C_I64, _C_U8_P, _C_VOID_P


def lenses_intersect(origins, dirs, v0, e1, e2, lo, hi, ray_depth: float, group_margin: float):
    """Legacy lens-bake ray-triangle intersection kernel (retained for dsff_accel ABI 10 compatibility)."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    arrays = [np.asarray(a) for a in (origins, dirs, v0, e1, e2, lo, hi)]
    if any(a.dtype != np.float64 or a.ndim != 2 or a.shape[1] != 3 for a in arrays):
        return None
    o_c, d_c, v0_c, e1_c, e2_c, lo_c, hi_c = (np.ascontiguousarray(a, dtype=np.float64) for a in arrays)
    if len(o_c) != len(d_c) or not (len(v0_c) == len(e1_c) == len(e2_c) == len(lo_c) == len(hi_c)):
        return None
    ri_p, ti_p, t_p, u_p, v_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        hits = lib.dsff_lenses_intersect(
            o_c.ctypes.data_as(_C_DBL_P),
            d_c.ctypes.data_as(_C_DBL_P),
            len(o_c),
            v0_c.ctypes.data_as(_C_DBL_P),
            e1_c.ctypes.data_as(_C_DBL_P),
            e2_c.ctypes.data_as(_C_DBL_P),
            lo_c.ctypes.data_as(_C_DBL_P),
            hi_c.ctypes.data_as(_C_DBL_P),
            len(v0_c),
            float(ray_depth),
            float(group_margin),
            ctypes.byref(ri_p),
            ctypes.byref(ti_p),
            ctypes.byref(t_p),
            ctypes.byref(u_p),
            ctypes.byref(v_p),
        )
        if hits < 0:
            raise MemoryError("dsff_lenses_intersect allocation failed")
        ri = runtime._take_array(ri_p.value or 0, hits, np.int64).astype(np.intp, copy=False)
        ti = runtime._take_array(ti_p.value or 0, hits, np.int64).astype(np.intp, copy=False)
        ts = runtime._take_array(t_p.value or 0, hits, np.float64)
        us = runtime._take_array(u_p.value or 0, hits, np.float64)
        vs = runtime._take_array(v_p.value or 0, hits, np.float64)
    finally:
        for p in (ri_p, ti_p, t_p, u_p, v_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ri, ti, ts, us, vs


def lenses_closing(pos: np.ndarray, values: np.ndarray, radius: float) -> np.ndarray | None:
    """Legacy lens-bake morphological closing kernel (retained for dsff_accel ABI 10 compatibility)."""
    lib = runtime._load_kernel()
    if lib is None or pos.dtype != np.float64:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float64).reshape(-1, 3)
    val_c = np.ascontiguousarray(values, dtype=np.float64).reshape(-1)
    out = np.empty(len(pos_c), dtype=np.float64)
    rc = lib.dsff_lenses_closing(
        pos_c.ctypes.data_as(_C_DBL_P),
        val_c.ctypes.data_as(_C_DBL_P),
        len(pos_c),
        float(radius),
        out.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return out.astype(values.dtype, copy=False)


def glass_filled_and_rim(c_ci: np.ndarray, c_cj: np.ndarray, s0: float, t0: float, cell: float):
    lib = runtime._load_kernel()
    if lib is None:
        return None
    ci_c = np.ascontiguousarray(c_ci, dtype=np.int32).ravel()
    cj_c = np.ascontiguousarray(c_cj, dtype=np.int32).ravel()
    if len(ci_c) != len(cj_c):
        return None
    ni = _C_I32(0)
    nj = _C_I32(0)
    f_p = _C_VOID_P()
    r_p = _C_VOID_P()
    try:
        n_rim = lib.dsff_glass_filled_and_rim(
            ci_c.ctypes.data_as(_C_I32_P),
            cj_c.ctypes.data_as(_C_I32_P),
            len(ci_c),
            float(s0),
            float(t0),
            float(cell),
            ctypes.byref(ni),
            ctypes.byref(nj),
            ctypes.byref(f_p),
            ctypes.byref(r_p),
        )
        if n_rim == -2:
            return None
        if n_rim < 0:
            raise MemoryError("dsff_glass_filled_and_rim allocation failed")
        fh, fw = int(ni.value) + 1, int(nj.value) + 1
        filled_2d = runtime._take_array(f_p.value or 0, fh * fw, np.uint8).reshape(fh, fw)
        rim = runtime._take_array(r_p.value or 0, n_rim * 4, np.float64).reshape(n_rim, 4)
    finally:
        if f_p.value:
            lib.dsff_accel_free(f_p.value)
        if r_p.value:
            lib.dsff_accel_free(r_p.value)
    return filled_2d, rim


def glass_pane_past_batch(
    tri_q: np.ndarray,
    gw: int,
    gh: int,
    t_starts: np.ndarray,
    t_ends: np.ndarray,
    t_tris: np.ndarray,
    t_ci: np.ndarray,
    t_cj: np.ndarray,
    t_flat: np.ndarray,
    filled_2d: np.ndarray,
    s0: float,
    t0: float,
    cell: float,
    qpts: np.ndarray,
) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    tq_c = np.ascontiguousarray(tri_q, dtype=np.float64).reshape(-1, 3, 2)
    ts_c = np.ascontiguousarray(t_starts, dtype=np.int32).ravel()
    te_c = np.ascontiguousarray(t_ends, dtype=np.int32).ravel()
    tt_c = np.ascontiguousarray(t_tris, dtype=np.int32).ravel()
    tci_c = np.ascontiguousarray(t_ci, dtype=np.int32).ravel()
    tcj_c = np.ascontiguousarray(t_cj, dtype=np.int32).ravel()
    tf_c = np.ascontiguousarray(t_flat, dtype=np.int32).ravel()
    f2d_c = np.ascontiguousarray(filled_2d, dtype=np.uint8)
    qp_c = np.ascontiguousarray(qpts, dtype=np.float64).reshape(-1, 2)
    out = np.empty(len(qp_c), dtype=np.float64)
    rc = lib.dsff_glass_pane_past_batch(
        tq_c.ctypes.data_as(_C_DBL_P),
        len(tq_c),
        int(gw),
        int(gh),
        ts_c.ctypes.data_as(_C_I32_P),
        te_c.ctypes.data_as(_C_I32_P),
        tt_c.ctypes.data_as(_C_I32_P),
        tci_c.ctypes.data_as(_C_I32_P),
        tcj_c.ctypes.data_as(_C_I32_P),
        tf_c.ctypes.data_as(_C_I32_P),
        len(tf_c),
        f2d_c.ctypes.data_as(_C_U8_P),
        f2d_c.shape[0],
        f2d_c.shape[1],
        float(s0),
        float(t0),
        float(cell),
        qp_c.ctypes.data_as(_C_DBL_P),
        len(qp_c),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def glass_pane_lift_batch(
    tri_q: np.ndarray,
    tri_pts: np.ndarray,
    tri_nrm: np.ndarray,
    outward,
    gw: int,
    gh: int,
    c_starts: np.ndarray,
    c_ends: np.ndarray,
    c_tris: np.ndarray,
    c_ci: np.ndarray,
    c_cj: np.ndarray,
    c_flat: np.ndarray,
    s0: float,
    t0: float,
    cell: float,
    lift: float,
    qpts: np.ndarray,
):
    lib = runtime._load_kernel()
    if lib is None:
        return None
    tq_c = np.ascontiguousarray(tri_q, dtype=np.float64).reshape(-1, 3, 2)
    tp_c = np.ascontiguousarray(tri_pts, dtype=np.float64).reshape(-1, 3, 3)
    tn_c = np.ascontiguousarray(tri_nrm, dtype=np.float64).reshape(-1, 3, 3)
    out_c = np.ascontiguousarray(outward, dtype=np.float64).ravel()
    cs_c = np.ascontiguousarray(c_starts, dtype=np.int32).ravel()
    ce_c = np.ascontiguousarray(c_ends, dtype=np.int32).ravel()
    ct_c = np.ascontiguousarray(c_tris, dtype=np.int32).ravel()
    cci_c = np.ascontiguousarray(c_ci, dtype=np.int32).ravel()
    ccj_c = np.ascontiguousarray(c_cj, dtype=np.int32).ravel()
    cf_c = np.ascontiguousarray(c_flat, dtype=np.int32).ravel()
    qp_c = np.ascontiguousarray(qpts, dtype=np.float64).reshape(-1, 2)
    nq = len(qp_c)
    ok_out = np.empty(nq, dtype=np.uint8)
    pos_out = np.empty((nq, 3), dtype=np.float64)
    nrm_out = np.empty((nq, 3), dtype=np.float64)
    rc = lib.dsff_glass_pane_lift_batch(
        tq_c.ctypes.data_as(_C_DBL_P),
        tp_c.ctypes.data_as(_C_DBL_P),
        tn_c.ctypes.data_as(_C_DBL_P),
        len(tq_c),
        out_c.ctypes.data_as(_C_DBL_P),
        int(gw),
        int(gh),
        cs_c.ctypes.data_as(_C_I32_P),
        ce_c.ctypes.data_as(_C_I32_P),
        ct_c.ctypes.data_as(_C_I32_P),
        cci_c.ctypes.data_as(_C_I32_P),
        ccj_c.ctypes.data_as(_C_I32_P),
        cf_c.ctypes.data_as(_C_I32_P),
        len(cf_c),
        float(s0),
        float(t0),
        float(cell),
        float(lift),
        qp_c.ctypes.data_as(_C_DBL_P),
        nq,
        ok_out.ctypes.data_as(_C_U8_P),
        pos_out.ctypes.data_as(_C_DBL_P),
        nrm_out.ctypes.data_as(_C_DBL_P),
    )
    return (ok_out, pos_out, nrm_out) if rc == 0 else None


def glass_fin_heights(tris, outward, piece_step: float) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None or not len(tris):
        return None
    t_c = np.ascontiguousarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    o_c = np.ascontiguousarray(outward, dtype=np.float64).ravel()
    out = np.empty((len(t_c), 3), dtype=np.float64)
    rc = lib.dsff_glass_fin_heights(
        t_c.ctypes.data_as(_C_DBL_P),
        len(t_c),
        o_c.ctypes.data_as(_C_DBL_P),
        float(piece_step),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def glass_pieces(tris: np.ndarray, step: float) -> tuple[np.ndarray, int] | None:
    """Exact C++ piece clustering matching `convert/glass.py:_pieces`."""
    lib = runtime._load_track4()
    if lib is None:
        return None
    t_c = np.ascontiguousarray(tris, dtype=np.float64)
    if t_c.ndim != 3 or t_c.shape[1:] != (3, 3):
        return None
    n_tris = int(t_c.shape[0])
    gids = np.empty(n_tris, dtype=np.int32)
    n_groups = _C_I32(0)
    rc = lib.dsff_glass_pieces(
        t_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        n_tris,
        float(step),
        gids.ctypes.data_as(_C_I32_P) if n_tris else ctypes.cast(0, _C_I32_P),
        ctypes.byref(n_groups),
    )
    if rc != 0:
        return None
    return gids, int(n_groups.value)


def glass_bin_pane(tri_q: np.ndarray, s0: float, t0: float, cell: float):
    """Exact C++ pane binning matching `convert/glass.py:_bin_pane_csr` (returns NumPy int32 CSR arrays)."""
    lib = runtime._load_track4()
    if lib is None:
        return None
    q_c = np.ascontiguousarray(tri_q, dtype=np.float64)
    if q_c.ndim != 3 or q_c.shape[1:] != (3, 2) or q_c.shape[0] == 0:
        return None
    gw = _C_I32(0)
    gh = _C_I32(0)
    t_s = _C_VOID_P()
    t_e = _C_VOID_P()
    t_t = _C_VOID_P()
    t_tl = _C_I64(0)
    t_f = _C_VOID_P()
    t_ol = _C_I64(0)
    c_s = _C_VOID_P()
    c_e = _C_VOID_P()
    c_t = _C_VOID_P()
    c_tl = _C_I64(0)
    c_f = _C_VOID_P()
    c_ol = _C_I64(0)
    rc = lib.dsff_glass_bin_pane(
        q_c.ctypes.data_as(_C_DBL_P),
        int(q_c.shape[0]),
        float(s0),
        float(t0),
        float(cell),
        ctypes.byref(gw),
        ctypes.byref(gh),
        ctypes.byref(t_s),
        ctypes.byref(t_e),
        ctypes.byref(t_t),
        ctypes.byref(t_tl),
        ctypes.byref(t_f),
        ctypes.byref(t_ol),
        ctypes.byref(c_s),
        ctypes.byref(c_e),
        ctypes.byref(c_t),
        ctypes.byref(c_tl),
        ctypes.byref(c_f),
        ctypes.byref(c_ol),
    )
    try:
        if rc != 0:
            return None
        gwi, ghi = int(gw.value), int(gh.value)
        total = gwi * ghi
        t_starts = runtime._take_array(t_s.value or 0, total, np.int32)
        t_ends = runtime._take_array(t_e.value or 0, total, np.int32)
        t_tris = runtime._take_array(t_t.value or 0, int(t_tl.value), np.int32)
        t_flat = runtime._take_array(t_f.value or 0, int(t_ol.value), np.int32)
        c_starts = runtime._take_array(c_s.value or 0, total, np.int32)
        c_ends = runtime._take_array(c_e.value or 0, total, np.int32)
        c_tris = runtime._take_array(c_t.value or 0, int(c_tl.value), np.int32)
        c_flat = runtime._take_array(c_f.value or 0, int(c_ol.value), np.int32)
        return (gwi - 1, ghi - 1), gwi, ghi, (t_starts, t_ends, t_tris, t_flat), (c_starts, c_ends, c_tris, c_flat)
    finally:
        for ptr in (t_s, t_e, t_t, t_f, c_s, c_e, c_t, c_f):
            if ptr.value:
                lib.dsff_accel_free(ptr.value)


def glass_window_rim(
    pts: np.ndarray, a_axis, b_axis, cell: float, rim_bins: int
) -> tuple[bool, tuple[float, float], tuple[float, float], list[float]] | None:
    """Direct C++ window rim extraction matching `_Rim(_Pane(pts, a_axis, b_axis, outward))`."""
    lib = runtime._load_track4()
    if lib is None:
        return None
    p_c = np.ascontiguousarray(pts, dtype=np.float64)
    if p_c.ndim != 3 or p_c.shape[1:] != (3, 3):
        return None
    a_c = np.ascontiguousarray(a_axis, dtype=np.float64).ravel()
    b_c = np.ascontiguousarray(b_axis, dtype=np.float64).ravel()
    if a_c.shape != (3,) or b_c.shape != (3,):
        return None
    has_rim = _C_I32(0)
    centre = np.empty(2, dtype=np.float64)
    half = np.empty(2, dtype=np.float64)
    reach = np.empty(int(rim_bins), dtype=np.float64)
    n_tris = int(p_c.shape[0])
    rc = lib.dsff_glass_window_rim(
        p_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        n_tris,
        a_c.ctypes.data_as(_C_DBL_P),
        b_c.ctypes.data_as(_C_DBL_P),
        float(cell),
        int(rim_bins),
        ctypes.byref(has_rim),
        centre.ctypes.data_as(_C_DBL_P),
        half.ctypes.data_as(_C_DBL_P),
        reach.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    if not has_rim.value:
        return False, (0.0, 0.0), (0.0, 0.0), []
    return True, (float(centre[0]), float(centre[1])), (float(half[0]), float(half[1])), reach.tolist()


def glass_donor_pieces(tris: np.ndarray, a_axis, b_axis, step: float) -> list[tuple[float, float, int, float]] | None:
    """Direct C++ donor piece stats matching `glass.donor_set`."""
    lib = runtime._load_track4()
    if lib is None:
        return None
    t_c = np.ascontiguousarray(tris, dtype=np.float64)
    if t_c.ndim != 3 or t_c.shape[1:] != (3, 3):
        return None
    a_c = np.ascontiguousarray(a_axis, dtype=np.float64).ravel()
    b_c = np.ascontiguousarray(b_axis, dtype=np.float64).ravel()
    if a_c.shape != (3,) or b_c.shape != (3,):
        return None
    stats_p = _C_VOID_P()
    n_tris = int(t_c.shape[0])
    n_pcs = lib.dsff_glass_donor_pieces(
        t_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        n_tris,
        a_c.ctypes.data_as(_C_DBL_P),
        b_c.ctypes.data_as(_C_DBL_P),
        float(step),
        ctypes.byref(stats_p),
    )
    try:
        if n_pcs < 0:
            return None
        if n_pcs == 0:
            return []
        arr = runtime._take_array(stats_p.value or 0, int(n_pcs) * 4, np.float64).reshape(int(n_pcs), 4)
        return [(float(r[0]), float(r[1]), int(r[2]), float(r[3])) for r in arr.tolist()]
    finally:
        if stats_p.value:
            lib.dsff_accel_free(stats_p.value)
