"""Optional native x64 accelerator DLL (`dsff_accel.dll`, built by `tools/accel/build.ps1`).

Every kernel matches the pure-Python/NumPy implementation bit-for-bit under MSVC `/fp:precise`.
If the DLL is missing, wrong architecture, ABI-mismatched, or disabled via `DSFFORZA_NO_ACCEL=1`,
`load()` returns `None` and callers fall back transparently to Python/NumPy.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

import numpy as np

from dsfforza import REPO

ABI_VERSION = 1

_C_VOID_P = ctypes.c_void_p
_C_I32 = ctypes.c_int32
_C_I64 = ctypes.c_int64
_C_DBL = ctypes.c_double
_C_U8_P = ctypes.POINTER(ctypes.c_uint8)
_C_I64_P = ctypes.POINTER(ctypes.c_int64)
_C_DBL_P = ctypes.POINTER(ctypes.c_double)

_CACHE: list[ctypes.CDLL | None] = []


def _dll_candidates() -> tuple[Path, ...]:
    return (
        REPO / "out" / "accel" / "dsff_accel.dll",
        REPO / "plugin" / "dsff_accel.dll",
    )


def _configure(lib: ctypes.CDLL) -> ctypes.CDLL:
    lib.dsff_accel_abi_version.argtypes = []
    lib.dsff_accel_abi_version.restype = _C_I32

    lib.dsff_accel_free.argtypes = [_C_VOID_P]
    lib.dsff_accel_free.restype = None

    lib.dsff_visibility_raster.argtypes = [
        _C_DBL_P,  # parts (P, 3, 3)
        _C_I64_P,  # owner (P,)
        _C_I64,  # n_parts
        _C_I32,  # resolution
        _C_DBL_P,  # depth (R*R,)
        _C_I64_P,  # ids (R*R,) or NULL
        _C_U8_P,  # covered (P,)
        _C_U8_P,  # bbox (P,)
    ]
    lib.dsff_visibility_raster.restype = None

    lib.dsff_triangles_cells.argtypes = [
        _C_I64,  # height
        _C_I64,  # width
        _C_DBL_P,  # pts (n, 3, 2)
        _C_I64,  # n
        _C_I64_P,  # offsets (n + 1,)
        ctypes.POINTER(_C_VOID_P),  # rows_out
        ctypes.POINTER(_C_VOID_P),  # cols_out
    ]
    lib.dsff_triangles_cells.restype = _C_I64

    lib.dsff_texels_many.argtypes = [
        _C_DBL_P,  # uv_px (n, 3, 2)
        _C_I64,  # n
        _C_I64_P,  # offsets (n + 1,)
        ctypes.POINTER(_C_VOID_P),  # ix_out
        ctypes.POINTER(_C_VOID_P),  # iy_out
        ctypes.POINTER(_C_VOID_P),  # bary_out
    ]
    lib.dsff_texels_many.restype = _C_I64

    lib.dsff_lenses_intersect.argtypes = [
        _C_DBL_P,  # origins
        _C_DBL_P,  # dirs
        _C_I64,  # n
        _C_DBL_P,  # v0
        _C_DBL_P,  # e1
        _C_DBL_P,  # e2
        _C_DBL_P,  # lo
        _C_DBL_P,  # hi
        _C_I64,  # m
        _C_DBL,  # ray_depth
        _C_DBL,  # group_margin
        ctypes.POINTER(_C_VOID_P),  # ray_idx_out
        ctypes.POINTER(_C_VOID_P),  # tri_idx_out
        ctypes.POINTER(_C_VOID_P),  # t_out
        ctypes.POINTER(_C_VOID_P),  # u_out
        ctypes.POINTER(_C_VOID_P),  # v_out
    ]
    lib.dsff_lenses_intersect.restype = _C_I64

    lib.dsff_dds_colour_blocks.argtypes = [_C_U8_P, _C_I64, _C_U8_P]
    lib.dsff_dds_colour_blocks.restype = None

    lib.dsff_dds_alpha_blocks.argtypes = [_C_U8_P, _C_I64, _C_U8_P]
    lib.dsff_dds_alpha_blocks.restype = None

    lib.dsff_dds_encode_dxt1.argtypes = [_C_U8_P, _C_I32, _C_I32, _C_U8_P]
    lib.dsff_dds_encode_dxt1.restype = None

    lib.dsff_dds_encode_dxt5.argtypes = [_C_U8_P, _C_I32, _C_I32, _C_U8_P]
    lib.dsff_dds_encode_dxt5.restype = None

    lib.dsff_wheel_sky.argtypes = [
        _C_DBL_P,  # pts
        _C_DBL_P,  # nrm
        _C_I64,  # n_pts
        _C_DBL_P,  # tri
        _C_I64,  # n_tri
        _C_DBL_P,  # hemi
        _C_I32,  # n_rays
        _C_DBL,  # h
        _C_I32,  # skip_voxels
        _C_I32,  # block_steps
        _C_DBL,  # sky_side
        _C_DBL_P,  # vis_out
    ]
    lib.dsff_wheel_sky.restype = _C_I32
    return lib


def load() -> ctypes.CDLL | None:
    """Return the loaded native accelerator DLL, or None when unavailable/disabled."""
    if os.environ.get("DSFFORZA_NO_ACCEL") == "1":
        return None
    if _CACHE:
        return _CACHE[0]
    if sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8:
        _CACHE.append(None)
        return None
    for path in _dll_candidates():
        if not path.is_file():
            continue
        try:
            lib = _configure(ctypes.CDLL(str(path)))
            if lib.dsff_accel_abi_version() != ABI_VERSION:
                continue
        except (OSError, AttributeError):
            continue
        _CACHE.append(lib)
        return lib
    _CACHE.append(None)
    return None


def _take_array(lib: ctypes.CDLL, ptr_val: int, count: int, dtype) -> np.ndarray:
    arr = np.empty(count, dtype=dtype)
    if count and ptr_val:
        ctypes.memmove(arr.ctypes.data, ptr_val, arr.nbytes)
    if ptr_val:
        lib.dsff_accel_free(ptr_val)
    return arr


def visibility_raster(parts: np.ndarray, owner: np.ndarray, resolution: int, depth: np.ndarray, ids=None):
    lib = load()
    if lib is None:
        return None
    parts_c = np.ascontiguousarray(parts, dtype=np.float64)
    owner_c = np.ascontiguousarray(owner, dtype=np.int64)
    if not depth.flags.c_contiguous or depth.dtype != np.float64:
        return None
    if ids is not None and (not ids.flags.c_contiguous or ids.dtype != np.int64):
        return None
    n_parts = len(parts_c)
    covered = np.zeros(n_parts, dtype=np.uint8)
    bbox = np.zeros(n_parts, dtype=np.uint8)
    ids_p = ids.ctypes.data_as(_C_I64_P) if ids is not None else ctypes.cast(0, _C_I64_P)
    lib.dsff_visibility_raster(
        parts_c.ctypes.data_as(_C_DBL_P),
        owner_c.ctypes.data_as(_C_I64_P),
        n_parts,
        int(resolution),
        depth.ctypes.data_as(_C_DBL_P),
        ids_p,
        covered.ctypes.data_as(_C_U8_P),
        bbox.ctypes.data_as(_C_U8_P),
    )
    return covered.view(bool), bbox.view(bool)


def triangles_cells(height: int, width: int, pts: np.ndarray):
    lib = load()
    if lib is None:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3, 2)
    n = len(pts_c)
    offsets = np.zeros(n + 1, dtype=np.int64)
    rows_p = _C_VOID_P()
    cols_p = _C_VOID_P()
    total = lib.dsff_triangles_cells(
        int(height),
        int(width),
        pts_c.ctypes.data_as(_C_DBL_P),
        n,
        offsets.ctypes.data_as(_C_I64_P),
        ctypes.byref(rows_p),
        ctypes.byref(cols_p),
    )
    if total < 0:
        if rows_p.value:
            lib.dsff_accel_free(rows_p.value)
        if cols_p.value:
            lib.dsff_accel_free(cols_p.value)
        raise MemoryError("dsff_triangles_cells allocation failed")
    try:
        rows = _take_array(lib, rows_p.value or 0, total, np.int64)
        rows_p.value = 0
        cols = _take_array(lib, cols_p.value or 0, total, np.int64)
        cols_p.value = 0
    finally:
        if rows_p.value:
            lib.dsff_accel_free(rows_p.value)
        if cols_p.value:
            lib.dsff_accel_free(cols_p.value)
    return rows, cols, offsets


def texels_many(uv_px: np.ndarray):
    lib = load()
    if lib is None:
        return None
    uv_c = np.ascontiguousarray(uv_px, dtype=np.float64).reshape(-1, 3, 2)
    n = len(uv_c)
    offsets = np.zeros(n + 1, dtype=np.int64)
    ix_p, iy_p, bary_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    total = lib.dsff_texels_many(
        uv_c.ctypes.data_as(_C_DBL_P),
        n,
        offsets.ctypes.data_as(_C_I64_P),
        ctypes.byref(ix_p),
        ctypes.byref(iy_p),
        ctypes.byref(bary_p),
    )
    if total < 0:
        for p in (ix_p, iy_p, bary_p):
            if p.value:
                lib.dsff_accel_free(p.value)
        raise MemoryError("dsff_texels_many allocation failed")
    try:
        ix = _take_array(lib, ix_p.value or 0, total, np.int64)
        ix_p.value = 0
        iy = _take_array(lib, iy_p.value or 0, total, np.int64)
        iy_p.value = 0
        bary = _take_array(lib, bary_p.value or 0, total * 3, np.float64).reshape(total, 3)
        bary_p.value = 0
    finally:
        for p in (ix_p, iy_p, bary_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ix, iy, bary, offsets


def lenses_intersect(origins, dirs, v0, e1, e2, lo, hi, ray_depth: float, group_margin: float):
    lib = load()
    if lib is None:
        return None
    o_c = np.ascontiguousarray(origins, dtype=np.float64).reshape(-1, 3)
    d_c = np.ascontiguousarray(dirs, dtype=np.float64).reshape(-1, 3)
    v0_c = np.ascontiguousarray(v0, dtype=np.float64).reshape(-1, 3)
    e1_c = np.ascontiguousarray(e1, dtype=np.float64).reshape(-1, 3)
    e2_c = np.ascontiguousarray(e2, dtype=np.float64).reshape(-1, 3)
    lo_c = np.ascontiguousarray(lo, dtype=np.float64).reshape(-1, 3)
    hi_c = np.ascontiguousarray(hi, dtype=np.float64).reshape(-1, 3)
    ri_p, ti_p, t_p, u_p, v_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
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
        for p in (ri_p, ti_p, t_p, u_p, v_p):
            if p.value:
                lib.dsff_accel_free(p.value)
        raise MemoryError("dsff_lenses_intersect allocation failed")
    try:
        ri = _take_array(lib, ri_p.value or 0, hits, np.intp)
        ri_p.value = 0
        ti = _take_array(lib, ti_p.value or 0, hits, np.intp)
        ti_p.value = 0
        ts = _take_array(lib, t_p.value or 0, hits, np.float64)
        t_p.value = 0
        us = _take_array(lib, u_p.value or 0, hits, np.float64)
        u_p.value = 0
        vs = _take_array(lib, v_p.value or 0, hits, np.float64)
        v_p.value = 0
    finally:
        for p in (ri_p, ti_p, t_p, u_p, v_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ri, ti, ts, us, vs


def dds_colour_blocks(px: np.ndarray) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    px_c = np.ascontiguousarray(px, dtype=np.uint8).reshape(-1, 16, 3)
    out = np.empty((len(px_c), 8), dtype=np.uint8)
    lib.dsff_dds_colour_blocks(px_c.ctypes.data_as(_C_U8_P), len(px_c), out.ctypes.data_as(_C_U8_P))
    return out


def dds_alpha_blocks(alpha: np.ndarray) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    a_c = np.ascontiguousarray(alpha, dtype=np.uint8).reshape(-1, 16)
    out = np.empty((len(a_c), 8), dtype=np.uint8)
    lib.dsff_dds_alpha_blocks(a_c.ctypes.data_as(_C_U8_P), len(a_c), out.ctypes.data_as(_C_U8_P))
    return out


def dds_encode_dxt1(rgba: bytes | bytearray, width: int, height: int) -> bytes | None:
    lib = load()
    if lib is None:
        return None
    src = np.frombuffer(rgba, dtype=np.uint8, count=width * height * 4)
    out = np.empty(((width // 4) * (height // 4), 8), dtype=np.uint8)
    lib.dsff_dds_encode_dxt1(src.ctypes.data_as(_C_U8_P), int(width), int(height), out.ctypes.data_as(_C_U8_P))
    return out.tobytes()


def dds_encode_dxt5(rgba: bytes | bytearray, width: int, height: int) -> bytes | None:
    lib = load()
    if lib is None:
        return None
    src = np.frombuffer(rgba, dtype=np.uint8, count=width * height * 4)
    out = np.empty(((width // 4) * (height // 4), 16), dtype=np.uint8)
    lib.dsff_dds_encode_dxt5(src.ctypes.data_as(_C_U8_P), int(width), int(height), out.ctypes.data_as(_C_U8_P))
    return out.tobytes()


def wheel_sky(
    pts: np.ndarray,
    nrm: np.ndarray,
    tri: np.ndarray,
    hemi: np.ndarray,
    h: float,
    skip_voxels: int,
    block_steps: int,
    sky_side: float,
) -> np.ndarray | None:
    lib = load()
    if lib is None:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float64).reshape(-1, 3)
    tri_c = np.ascontiguousarray(tri, dtype=np.float64).reshape(-1, 3, 3)
    hemi_c = np.ascontiguousarray(hemi, dtype=np.float64).reshape(-1, 3)
    vis = np.empty(len(pts_c), dtype=np.float64)
    rc = lib.dsff_wheel_sky(
        pts_c.ctypes.data_as(_C_DBL_P),
        nrm_c.ctypes.data_as(_C_DBL_P),
        len(pts_c),
        tri_c.ctypes.data_as(_C_DBL_P),
        len(tri_c),
        hemi_c.ctypes.data_as(_C_DBL_P),
        len(hemi_c),
        float(h),
        int(skip_voxels),
        int(block_steps),
        float(sky_side),
        vis.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return vis
