"""Vertex encoding, remapping, deduplication and tyre UVs."""

from __future__ import annotations

import ctypes

import numpy as np

from . import runtime
from .abi import _C_DBL_P, _C_I32_P, _C_I64_P, _C_U8_P, _C_VOID_P


def encode_vertices(
    stride: int,
    pos: np.ndarray,
    uv0: np.ndarray,
    uv1: np.ndarray | None,
    normal: np.ndarray,
    s9,
    sky: np.ndarray,
    *,
    position_scale: float = 4096.0,
) -> bytes | None:
    """Exact batch DSF vertex encoder matching `forza2dsf/vertices.py:encode_vertices_batch` (strides 32/28/20)."""
    lib = runtime._load_kernel()
    if lib is None or stride not in (32, 28, 20):
        return None
    pos_c = (
        pos
        if (
            isinstance(pos, np.ndarray)
            and pos.dtype == np.float64
            and pos.flags.c_contiguous
            and pos.ndim == 2
            and pos.shape[1] == 3
        )
        else np.ascontiguousarray(pos, dtype=np.float64).reshape(-1, 3)
    )
    n = len(pos_c)
    if n == 0:
        return b""
    uv0_c = (
        uv0
        if (
            isinstance(uv0, np.ndarray)
            and uv0.dtype == np.float64
            and uv0.flags.c_contiguous
            and uv0.ndim == 2
            and uv0.shape[1] == 2
        )
        else np.ascontiguousarray(uv0, dtype=np.float64).reshape(-1, 2)
    )
    nrm_c = (
        normal
        if (
            isinstance(normal, np.ndarray)
            and normal.dtype == np.float64
            and normal.flags.c_contiguous
            and normal.ndim == 2
            and normal.shape[1] == 3
        )
        else np.ascontiguousarray(normal, dtype=np.float64).reshape(-1, 3)
    )
    sky_c = (
        sky
        if (isinstance(sky, np.ndarray) and sky.dtype == np.float64 and sky.flags.c_contiguous and sky.ndim == 1)
        else np.ascontiguousarray(sky, dtype=np.float64).ravel()
    )
    if len(uv0_c) != n or len(nrm_c) != n or len(sky_c) != n:
        return None
    if stride == 32:
        if uv1 is None:
            return None
        uv1_c = (
            uv1
            if (
                isinstance(uv1, np.ndarray)
                and uv1.dtype == np.float64
                and uv1.flags.c_contiguous
                and uv1.ndim == 2
                and uv1.shape[1] == 2
            )
            else np.ascontiguousarray(uv1, dtype=np.float64).reshape(-1, 2)
        )
        if len(uv1_c) != n:
            return None
        uv1_p = uv1_c.ctypes.data_as(_C_DBL_P)
    else:
        uv1_p = ctypes.cast(0, _C_DBL_P)
    if isinstance(s9, np.ndarray):
        s9_c = np.ascontiguousarray(s9.view(np.uint8)).ravel()
    elif isinstance(s9, (bytes, bytearray, memoryview)):
        s9_c = np.frombuffer(s9, dtype=np.uint8)
    else:
        s9_c = np.frombuffer(b"".join(s9), dtype=np.uint8)
    if len(s9_c) != n * 4:
        return None
    out = np.empty(n * stride, dtype=np.uint8)
    rc = lib.dsff_encode_vertices(
        int(stride),
        pos_c.ctypes.data_as(_C_DBL_P),
        uv0_c.ctypes.data_as(_C_DBL_P),
        uv1_p,
        nrm_c.ctypes.data_as(_C_DBL_P),
        s9_c.ctypes.data_as(_C_U8_P),
        sky_c.ctypes.data_as(_C_DBL_P),
        n,
        float(position_scale),
        out.ctypes.data_as(_C_U8_P),
    )
    return out.tobytes() if rc == 0 else None


def dedup_pos_nrm(pts: np.ndarray, nrm: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Fast O(N) hash-table deduplication of `(pts, nrm)` float64 rows, canonicalising -0.0 to +0.0."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    p = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    n = np.ascontiguousarray(nrm, dtype=np.float64).reshape(-1, 3)
    if len(p) != len(n):
        return None
    n_pts = int(len(p))
    if n_pts == 0:
        return (
            np.empty((0, 3), dtype=np.float64),
            np.empty((0, 3), dtype=np.float64),
            np.empty(0, dtype=np.intp),
        )
    first = np.empty(n_pts, dtype=np.int64)
    inv = np.empty(n_pts, dtype=np.int64)
    n_uniq = int(
        lib.dsff_dedup_pos_nrm(
            p.ctypes.data_as(_C_DBL_P),
            n.ctypes.data_as(_C_DBL_P),
            n_pts,
            first.ctypes.data_as(_C_I64_P),
            inv.ctypes.data_as(_C_I64_P),
        )
    )
    if n_uniq < 0:
        return None
    idx = first[:n_uniq].astype(np.intp, copy=False)
    return (
        np.ascontiguousarray(p[idx], dtype=np.float64),
        np.ascontiguousarray(n[idx], dtype=np.float64),
        inv.astype(np.intp, copy=False),
    )


def remap_indices_i32(
    remap: np.ndarray,
    flat_i: np.ndarray,
    cur_verts: int,
    max_verts: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | int | None:
    """Single-pass C++ first-occurrence vertex remapping. Returns (out_idx, new_i, first_pos),
    -3 on merge overflow, or None when accel is unavailable."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    flat_c = (
        flat_i
        if (flat_i.dtype == np.int32 and flat_i.flags.c_contiguous)
        else np.ascontiguousarray(flat_i, dtype=np.int32)
    )
    n_flat = int(len(flat_c))
    out_idx = np.empty(n_flat, dtype=np.int32)
    if n_flat == 0:
        empty = np.empty(0, dtype=np.int32)
        return out_idx, empty, empty
    max_new = min(n_flat, int(len(remap)))
    out_new = np.empty(max_new, dtype=np.int32)
    out_first = np.empty(max_new, dtype=np.int32)
    n_new = int(
        lib.dsff_remap_indices_i32(
            remap.ctypes.data_as(_C_I32_P),
            int(len(remap)),
            flat_c.ctypes.data_as(_C_I32_P),
            n_flat,
            int(cur_verts),
            int(max_verts),
            out_idx.ctypes.data_as(_C_I32_P),
            out_new.ctypes.data_as(_C_I32_P),
            out_first.ctypes.data_as(_C_I32_P),
        )
    )
    if n_new == -3:
        return -3
    if n_new < 0:
        return None
    return out_idx, out_new[:n_new], out_first[:n_new]


def remap_sub_local(
    flat_i: np.ndarray,
    n_pool: int,
    cur_verts: int,
    max_verts: int,
    *,
    tri_gid: np.ndarray | None = None,
    corner_key: np.ndarray | None = None,
):
    """O(n_flat) single-use first-occurrence remapper without allocating an n_pool array.
    Returns (out_idx, new_i, first_pos, new_gid_or_None), -3 on merge overflow, or None."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    fi = (
        flat_i
        if (flat_i.dtype == np.int32 and flat_i.flags.c_contiguous)
        else np.ascontiguousarray(flat_i, dtype=np.int32)
    )
    n_flat = int(fi.size)
    if n_flat == 0:
        e = np.empty(0, dtype=np.int32)
        return e, e, e, (e if tri_gid is not None else None)
    tg_c = (
        None
        if tri_gid is None
        else (
            tri_gid
            if (tri_gid.dtype == np.int32 and tri_gid.flags.c_contiguous)
            else np.ascontiguousarray(tri_gid, dtype=np.int32)
        )
    )
    ck_c = (
        None
        if corner_key is None
        else (
            corner_key
            if (corner_key.dtype == np.int64 and corner_key.flags.c_contiguous)
            else np.ascontiguousarray(corner_key, dtype=np.int64)
        )
    )
    out_idx = np.empty(n_flat, dtype=np.int32)
    out_new_i = np.empty(n_flat, dtype=np.int32)
    out_first = np.empty(n_flat, dtype=np.int32)
    out_gid = np.empty(n_flat, dtype=np.int32) if tg_c is not None else None
    n_new = lib.dsff_remap_sub_local(
        fi.ctypes.data,
        n_flat,
        int(n_pool),
        tg_c.ctypes.data if tg_c is not None else 0,
        ck_c.ctypes.data if ck_c is not None else 0,
        int(cur_verts),
        int(max_verts),
        out_idx.ctypes.data,
        out_new_i.ctypes.data,
        out_first.ctypes.data,
        out_gid.ctypes.data if out_gid is not None else 0,
    )
    if n_new == -3:
        return -3
    if n_new < 0:
        return None
    k = int(n_new)
    return out_idx, out_new_i[:k], out_first[:k], (out_gid[:k] if out_gid is not None else None)


def remap_sub_multi(
    gid_remaps: list[np.ndarray],
    n_pool: int,
    flat_i: np.ndarray,
    tri_gid: np.ndarray,
    cur_verts: int,
    max_verts: int,
):
    """Single-pass multi-gid remapper updating per-gid int32 remap arrays in place.
    Returns (out_idx, new_i, first_pos, new_gid), -3 on merge overflow, or None."""
    lib = runtime._load_kernel()
    if lib is None or not gid_remaps:
        return None
    fi = np.ascontiguousarray(flat_i, dtype=np.int32).ravel()
    tg = np.ascontiguousarray(tri_gid, dtype=np.int32).ravel()
    n_flat = int(fi.size)
    if n_flat == 0:
        e = np.empty(0, dtype=np.int32)
        return e, e, e, e
    n_gids = len(gid_remaps)
    ptrs = (_C_VOID_P * n_gids)(*(r.ctypes.data for r in gid_remaps))
    out_idx = np.empty(n_flat, dtype=np.int32)
    out_new_i = np.empty(n_flat, dtype=np.int32)
    out_first = np.empty(n_flat, dtype=np.int32)
    out_gid = np.empty(n_flat, dtype=np.int32)
    n_new = lib.dsff_remap_sub_multi(
        ptrs,
        n_gids,
        int(n_pool),
        fi.ctypes.data_as(_C_I32_P),
        tg.ctypes.data_as(_C_I32_P),
        n_flat,
        int(cur_verts),
        int(max_verts),
        out_idx.ctypes.data_as(_C_I32_P),
        out_new_i.ctypes.data_as(_C_I32_P),
        out_first.ctypes.data_as(_C_I32_P),
        out_gid.ctypes.data_as(_C_I32_P),
    )
    if n_new == -3:
        return -3
    if n_new < 0:
        return None
    k = int(n_new)
    return out_idx, out_new_i[:k], out_first[:k], out_gid[:k]


def encode_sub_vertices(
    stride: int,
    p_pos: np.ndarray,
    p_nrm: np.ndarray,
    p_uv0: np.ndarray,
    p_uv1: np.ndarray,
    p_ao: np.ndarray | None,
    baked_sky: np.ndarray | None,
    new_i: np.ndarray,
    first_pos: np.ndarray | None,
    *,
    wheel_mode: bool = False,
    dy: float = 0.0,
    dz: float = 0.0,
    wheel_fit: tuple = (1.0, 1.0),
    uv0_mode: int = 0,
    uv_xform: tuple[float, float, float, float] = (0.0, 1.0, 0.0, 1.0),
    const_uv: tuple[float, float] = (0.0, 0.0),
    uv0_corners: np.ndarray | None = None,
    uv1_from_uv0_mode: int = 0,
    uv1_from_uv0_mask: np.ndarray | None = None,
    s9_table_bytes: bytes = b"\x00\x00\x00\x00",
    s9_idx: np.ndarray | None = None,
    angles: np.ndarray | None = None,
    position_scale: float = 4096.0,
    default_ao: float = 1.0,
    forza_ao_full: float = 255.0,
    sky_floor: float = 0.15,
    sky_range: float = 0.85,
) -> bytes | None:
    """Fused transform + UV + AO/sky + VDCL vertex packer for `geometry.py`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    ni = (
        new_i if (new_i.dtype == np.int32 and new_i.flags.c_contiguous) else np.ascontiguousarray(new_i, dtype=np.int32)
    )
    n_new = int(ni.size)
    if n_new == 0:
        return b""
    pos_c = (
        p_pos
        if (p_pos.dtype == np.float64 and p_pos.flags.c_contiguous)
        else np.ascontiguousarray(p_pos, dtype=np.float64)
    )
    nrm_c = (
        p_nrm
        if (p_nrm.dtype == np.float64 and p_nrm.flags.c_contiguous)
        else np.ascontiguousarray(p_nrm, dtype=np.float64)
    )
    uv0_c = (
        p_uv0
        if (p_uv0.dtype == np.float64 and p_uv0.flags.c_contiguous)
        else np.ascontiguousarray(p_uv0, dtype=np.float64)
    )
    uv1_c = (
        p_uv1
        if (p_uv1.dtype == np.float64 and p_uv1.flags.c_contiguous)
        else np.ascontiguousarray(p_uv1, dtype=np.float64)
    )
    n_pool = int(pos_c.shape[0])
    ao_c = (
        None
        if p_ao is None
        else (
            p_ao if (p_ao.dtype == np.uint8 and p_ao.flags.c_contiguous) else np.ascontiguousarray(p_ao, dtype=np.uint8)
        )
    )
    sky_c = (
        None
        if baked_sky is None
        else (
            baked_sky
            if (baked_sky.dtype == np.float64 and baked_sky.flags.c_contiguous)
            else np.ascontiguousarray(baked_sky, dtype=np.float64)
        )
    )
    fp_c = (
        None
        if first_pos is None
        else (
            first_pos
            if (first_pos.dtype == np.int32 and first_pos.flags.c_contiguous)
            else np.ascontiguousarray(first_pos, dtype=np.int32)
        )
    )
    uvc_c = (
        None
        if uv0_corners is None
        else (
            uv0_corners
            if (uv0_corners.dtype == np.float64 and uv0_corners.flags.c_contiguous)
            else np.ascontiguousarray(uv0_corners, dtype=np.float64)
        )
    )
    m_c = (
        None
        if uv1_from_uv0_mask is None
        else (
            uv1_from_uv0_mask
            if (uv1_from_uv0_mask.dtype == np.uint8 and uv1_from_uv0_mask.flags.c_contiguous)
            else np.ascontiguousarray(uv1_from_uv0_mask, dtype=np.uint8)
        )
    )
    s9_t = np.frombuffer(s9_table_bytes, dtype=np.uint8)
    n_s9 = len(s9_table_bytes) // 4
    s9i_c = (
        None
        if s9_idx is None
        else (
            s9_idx
            if (s9_idx.dtype == np.int32 and s9_idx.flags.c_contiguous)
            else np.ascontiguousarray(s9_idx, dtype=np.int32)
        )
    )
    ang_c = (
        None
        if angles is None
        else (
            angles
            if (angles.dtype == np.float64 and angles.flags.c_contiguous)
            else np.ascontiguousarray(angles, dtype=np.float64)
        )
    )
    w_sx, w_sr = float(wheel_fit[0]), float(wheel_fit[1])
    w_cx, w_cy, w_cz = (
        (float(wheel_fit[2]), float(wheel_fit[3]), float(wheel_fit[4])) if len(wheel_fit) >= 5 else (0.0, 0.0, 0.0)
    )
    out = np.empty(n_new * stride, dtype=np.uint8)
    rc = lib.dsff_encode_sub_vertices(
        int(stride),
        pos_c.ctypes.data,
        nrm_c.ctypes.data,
        uv0_c.ctypes.data,
        uv1_c.ctypes.data,
        ao_c.ctypes.data if ao_c is not None else 0,
        sky_c.ctypes.data if sky_c is not None else 0,
        n_pool,
        ni.ctypes.data,
        fp_c.ctypes.data if fp_c is not None else 0,
        n_new,
        1 if wheel_mode else 0,
        float(dy),
        float(dz),
        w_cx,
        w_cy,
        w_cz,
        w_sx,
        w_sr,
        int(uv0_mode),
        float(uv_xform[0]),
        float(uv_xform[1]),
        float(uv_xform[2]),
        float(uv_xform[3]),
        float(const_uv[0]),
        float(const_uv[1]),
        uvc_c.ctypes.data if uvc_c is not None else 0,
        int(uvc_c.size // 2) if uvc_c is not None else 0,
        int(uv1_from_uv0_mode),
        m_c.ctypes.data if m_c is not None else 0,
        s9_t.ctypes.data,
        s9i_c.ctypes.data if s9i_c is not None else 0,
        int(n_s9),
        ang_c.ctypes.data if ang_c is not None else 0,
        float(position_scale),
        float(default_ao),
        float(forza_ao_full),
        float(sky_floor),
        float(sky_range),
        out.ctypes.data,
    )
    if rc != 0:
        return None
    return out.tobytes()


def tyre_uvs(
    tris_pos: np.ndarray,
    r_in: float,
    r_out: float,
    x_min: float,
    x_max: float,
    tread_edges,
    side_edges,
    tread_uv: tuple[float, float, float, float],
    ring_uv: tuple[float, float, float, float],
) -> tuple[np.ndarray, np.ndarray] | None:
    """Exact C++ TyreMap.uvs + round(..., 5); returns (uv (N*3, 2) f64, qkey (N*3,) i64) or None."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    tp = np.ascontiguousarray(tris_pos, dtype=np.float64)
    if tp.ndim != 3 or tp.shape[1:] != (3, 3):
        return None
    n_tris = int(tp.shape[0])
    if n_tris == 0:
        return np.empty((0, 2), dtype=np.float64), np.empty(0, dtype=np.int64)
    te = np.ascontiguousarray(tread_edges, dtype=np.float64).ravel()
    se = np.ascontiguousarray(side_edges, dtype=np.float64).ravel()
    tuv = np.ascontiguousarray(tread_uv, dtype=np.float64).ravel()
    ruv = np.ascontiguousarray(ring_uv, dtype=np.float64).ravel()
    uv_out = np.empty((n_tris * 3, 2), dtype=np.float64)
    qk_out = np.empty(n_tris * 3, dtype=np.int64)
    rc = lib.dsff_tyre_uvs(
        tp.ctypes.data_as(_C_DBL_P),
        n_tris,
        float(r_in),
        float(r_out),
        float(x_min),
        float(x_max),
        te.ctypes.data_as(_C_DBL_P),
        int(te.size),
        se.ctypes.data_as(_C_DBL_P),
        int(se.size),
        tuv.ctypes.data_as(_C_DBL_P),
        ruv.ctypes.data_as(_C_DBL_P),
        uv_out.ctypes.data_as(_C_DBL_P),
        qk_out.ctypes.data_as(_C_I64_P),
    )
    if rc != 0:
        return None
    return uv_out, qk_out
