"""Visibility, triangle grids, sky BVHs, ray queries and clustering."""

from __future__ import annotations

import ctypes

import numpy as np

from . import runtime
from .abi import _C_DBL_P, _C_I32_P, _C_I64_P, _C_U8_P, _C_VOID_P


def visibility_raster(parts: np.ndarray, owner: np.ndarray, resolution: int, depth: np.ndarray, ids=None):
    lib = runtime._load_kernel()
    if lib is None or resolution <= 0:
        return None
    parts_c = np.ascontiguousarray(parts, dtype=np.float64)
    owner_c = np.ascontiguousarray(owner, dtype=np.int64)
    if parts_c.ndim != 3 or parts_c.shape[1:] != (3, 3) or owner_c.ndim != 1 or len(owner_c) != len(parts_c):
        return None
    n_cells = int(resolution) * int(resolution)
    if not depth.flags.c_contiguous or not depth.flags.writeable or depth.dtype != np.float64 or depth.size != n_cells:
        return None
    if ids is not None and (
        not ids.flags.c_contiguous or not ids.flags.writeable or ids.dtype != np.int64 or ids.size != n_cells
    ):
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


def visible_triangles_eye(
    rx: np.ndarray,
    ry: np.ndarray,
    rz: np.ndarray,
    glass: np.ndarray,
    resolution: int,
    near_plane: float,
    tiny_slack: float,
    seen: np.ndarray,
) -> bool:
    lib = runtime._load_kernel()
    if lib is None:
        return False
    rx_c = np.ascontiguousarray(rx, dtype=np.float64)
    ry_c = np.ascontiguousarray(ry, dtype=np.float64)
    rz_c = np.ascontiguousarray(rz, dtype=np.float64)
    gl_c = np.ascontiguousarray(glass, dtype=np.uint8)
    if not seen.flags.c_contiguous or seen.dtype != np.bool_:
        return False
    seen_u8 = seen.view(np.uint8)
    rc = lib.dsff_visible_triangles_eye(
        rx_c.ctypes.data_as(_C_DBL_P),
        ry_c.ctypes.data_as(_C_DBL_P),
        rz_c.ctypes.data_as(_C_DBL_P),
        gl_c.ctypes.data_as(_C_U8_P),
        len(rx_c),
        int(resolution),
        float(near_plane),
        float(tiny_slack),
        seen_u8.ctypes.data_as(_C_U8_P),
    )
    return rc == 0


def triangles_cells(height: int, width: int, pts: np.ndarray):
    lib = runtime._load_kernel()
    if lib is None or height <= 0 or width <= 0:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64)
    if pts_c.ndim != 3 or pts_c.shape[1:] != (3, 2):
        return None
    n = len(pts_c)
    offsets = np.zeros(n + 1, dtype=np.int64)
    rows_p = _C_VOID_P()
    cols_p = _C_VOID_P()
    try:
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
            raise MemoryError("dsff_triangles_cells allocation failed")
        rows = runtime._take_array(rows_p.value or 0, total, np.int64)
        cols = runtime._take_array(cols_p.value or 0, total, np.int64)
    finally:
        if rows_p.value:
            lib.dsff_accel_free(rows_p.value)
        if cols_p.value:
            lib.dsff_accel_free(cols_p.value)
    return rows, cols, offsets.astype(np.intp, copy=False)


def texels_many(uv_px: np.ndarray):
    lib = runtime._load_kernel()
    if lib is None:
        return None
    uv_c = np.ascontiguousarray(uv_px, dtype=np.float64)
    if uv_c.ndim != 3 or uv_c.shape[1:] != (3, 2):
        return None
    n = len(uv_c)
    offsets = np.zeros(n + 1, dtype=np.int64)
    ix_p, iy_p, bary_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        total = lib.dsff_texels_many(
            uv_c.ctypes.data_as(_C_DBL_P),
            n,
            offsets.ctypes.data_as(_C_I64_P),
            ctypes.byref(ix_p),
            ctypes.byref(iy_p),
            ctypes.byref(bary_p),
        )
        if total == -2:
            return None
        if total < 0:
            raise MemoryError("dsff_texels_many allocation failed")
        ix = runtime._take_array(ix_p.value or 0, total, np.int64)
        iy = runtime._take_array(iy_p.value or 0, total, np.int64)
        bary = runtime._take_array(bary_p.value or 0, total * 3, np.float64).reshape(total, 3)
    finally:
        for p in (ix_p, iy_p, bary_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ix, iy, bary, offsets.astype(np.intp, copy=False)


def body_sky(
    pts: np.ndarray,
    nrm: np.ndarray,
    tri: np.ndarray,
    hemi: np.ndarray,
    normal_eps: float,
    *,
    threads: int = 1,
) -> np.ndarray | None:
    hemi_c = np.ascontiguousarray(hemi, dtype=np.float64)
    if hemi_c.ndim != 2 or hemi_c.shape[1] != 3 or len(hemi_c) == 0:
        raise ValueError("hemi must be a non-empty (n_rays, 3) array")
    lib = runtime._load_kernel()
    if lib is None:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float64)
    tri_c = np.ascontiguousarray(tri, dtype=np.float64)
    if (
        pts_c.ndim != 2
        or pts_c.shape[1] != 3
        or nrm_c.shape != pts_c.shape
        or tri_c.ndim != 3
        or tri_c.shape[1:] != (3, 3)
        or len(hemi_c) > (0x7FFFFFFF // 3)
        or len(tri_c) > (0x7FFFFFFF // 2)
    ):
        return None
    sky = np.empty(len(pts_c), dtype=np.float64)
    if len(pts_c) == 0:
        return sky
    n_threads = max(1, int(threads))
    if n_threads > 1:
        rc = lib.dsff_body_sky_mt(
            pts_c.ctypes.data_as(_C_DBL_P),
            nrm_c.ctypes.data_as(_C_DBL_P),
            len(pts_c),
            tri_c.ctypes.data_as(_C_DBL_P),
            len(tri_c),
            hemi_c.ctypes.data_as(_C_DBL_P),
            len(hemi_c),
            float(normal_eps),
            n_threads,
            sky.ctypes.data_as(_C_DBL_P),
        )
    else:
        rc = lib.dsff_body_sky(
            pts_c.ctypes.data_as(_C_DBL_P),
            nrm_c.ctypes.data_as(_C_DBL_P),
            len(pts_c),
            tri_c.ctypes.data_as(_C_DBL_P),
            len(tri_c),
            hemi_c.ctypes.data_as(_C_DBL_P),
            len(hemi_c),
            float(normal_eps),
            sky.ctypes.data_as(_C_DBL_P),
        )
    return sky if rc == 0 else None


def triangles_texels(image: np.ndarray, pts: np.ndarray):
    lib = runtime._load_kernel()
    if (
        lib is None
        or image.ndim != 3
        or image.dtype.hasobject
        or image.dtype.kind not in ("u", "i", "f", "b")
        or image.shape[0] <= 0
        or image.shape[1] <= 0
    ):
        return None
    img_c = np.ascontiguousarray(image)
    h, w, ch = img_c.shape
    elem_bytes = ch * img_c.dtype.itemsize
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3, 2)
    n = len(pts_c)
    offsets = np.zeros(n + 1, dtype=np.int64)
    out_p = _C_VOID_P()
    try:
        total = lib.dsff_triangles_texels(
            img_c.ctypes.data_as(_C_U8_P),
            h,
            w,
            elem_bytes,
            pts_c.ctypes.data_as(_C_DBL_P),
            n,
            offsets.ctypes.data_as(_C_I64_P),
            ctypes.byref(out_p),
        )
        if total < 0:
            raise MemoryError("dsff_triangles_texels allocation failed")
        raw = runtime._take_array(out_p.value or 0, total * ch, img_c.dtype).reshape(total, ch)
    finally:
        if out_p.value:
            lib.dsff_accel_free(out_p.value)
    return raw, offsets.astype(np.intp, copy=False)


def single_link(points, gap: float) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    pts_c = np.ascontiguousarray(points, dtype=np.float64).reshape(-1, 3)
    n = len(pts_c)
    roots = np.empty(n, dtype=np.int32)
    rc = lib.dsff_single_link(pts_c.ctypes.data_as(_C_DBL_P), n, float(gap), roots.ctypes.data_as(_C_I32_P))
    return roots if rc == 0 else None


class BodySkyBvh:
    """Opaque persistent BVH4 handle for repeated `body_sky` and `ray_hits_bvh` queries."""

    def __init__(self, lib: ctypes.CDLL, handle: int) -> None:
        self._lib = lib
        self._handle = handle

    @property
    def closed(self) -> bool:
        return self._handle == 0

    def close(self) -> None:
        """Release the native BVH handle (idempotent)."""
        h = self._handle
        if h:
            self._handle = 0
            self._lib.dsff_body_sky_bvh_destroy(_C_VOID_P(h))

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> BodySkyBvh:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def query(
        self,
        pts: np.ndarray,
        nrm: np.ndarray,
        hemi: np.ndarray,
        normal_eps: float,
        *,
        threads: int = 1,
    ) -> np.ndarray | None:
        """Compute single-sided cosine-weighted sky visibility against this BVH."""
        return body_sky_bvh_query(self, pts, nrm, hemi, normal_eps, threads=threads)

    def ray_hits(
        self,
        origins: np.ndarray,
        dirs: np.ndarray,
        *,
        t_min: float = 0.0,
        t_max: np.ndarray | float | None = None,
        two_sided: bool = True,
        compensated_dot: bool = False,
        inclusive_max: bool = False,
    ) -> np.ndarray | None:
        """Batch ray-any-hit query against this BVH (exact double-precision Moller-Trumbore)."""
        return ray_hits_bvh(
            self,
            origins,
            dirs,
            t_min=t_min,
            t_max=t_max,
            two_sided=two_sided,
            compensated_dot=compensated_dot,
            inclusive_max=inclusive_max,
        )


def body_sky_bvh_create(tri: np.ndarray) -> BodySkyBvh | None:
    """Build a persistent native BVH4 over triangles `(N, 3, 3)` float64."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    tri_c = np.ascontiguousarray(tri, dtype=np.float64)
    if tri_c.ndim != 3 or tri_c.shape[1:] != (3, 3) or len(tri_c) > (0x7FFFFFFF // 2):
        return None
    tri_p = tri_c.ctypes.data_as(_C_DBL_P) if len(tri_c) else ctypes.cast(0, _C_DBL_P)
    handle = lib.dsff_body_sky_bvh_create(tri_p, len(tri_c))
    if not handle:
        return None
    return BodySkyBvh(lib, int(handle))


def body_sky_bvh_destroy(bvh: BodySkyBvh | None) -> None:
    """Release a `BodySkyBvh` handle (no-op if None or already closed)."""
    if bvh is not None:
        bvh.close()


def body_sky_bvh_query(
    bvh: BodySkyBvh,
    pts: np.ndarray,
    nrm: np.ndarray,
    hemi: np.ndarray,
    normal_eps: float,
    *,
    threads: int = 1,
) -> np.ndarray | None:
    """Query sky visibility `(N,)` float64 using a persistent `BodySkyBvh` handle."""
    hemi_c = np.ascontiguousarray(hemi, dtype=np.float64)
    if hemi_c.ndim != 2 or hemi_c.shape[1] != 3 or len(hemi_c) == 0:
        raise ValueError("hemi must be a non-empty (n_rays, 3) array")
    if bvh is None or bvh.closed:
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float64)
    if pts_c.ndim != 2 or pts_c.shape[1] != 3 or nrm_c.shape != pts_c.shape or len(hemi_c) > (0x7FFFFFFF // 3):
        return None
    sky = np.empty(len(pts_c), dtype=np.float64)
    if len(pts_c) == 0:
        return sky
    n_threads = max(1, int(threads))
    if n_threads > 1:
        rc = bvh._lib.dsff_body_sky_bvh_query_mt(
            _C_VOID_P(bvh._handle),
            pts_c.ctypes.data_as(_C_DBL_P),
            nrm_c.ctypes.data_as(_C_DBL_P),
            len(pts_c),
            hemi_c.ctypes.data_as(_C_DBL_P),
            len(hemi_c),
            float(normal_eps),
            n_threads,
            sky.ctypes.data_as(_C_DBL_P),
        )
    else:
        rc = bvh._lib.dsff_body_sky_bvh_query(
            _C_VOID_P(bvh._handle),
            pts_c.ctypes.data_as(_C_DBL_P),
            nrm_c.ctypes.data_as(_C_DBL_P),
            len(pts_c),
            hemi_c.ctypes.data_as(_C_DBL_P),
            len(hemi_c),
            float(normal_eps),
            sky.ctypes.data_as(_C_DBL_P),
        )
    return sky if rc == 0 else None


def ray_hits_bvh(
    bvh: BodySkyBvh,
    origins: np.ndarray,
    dirs: np.ndarray,
    *,
    t_min: float = 0.0,
    t_max: np.ndarray | float | None = None,
    two_sided: bool = True,
    compensated_dot: bool = False,
    inclusive_max: bool = False,
) -> np.ndarray | None:
    """Batch ray-any-hit test against a `BodySkyBvh` matching `_geom.ray_hit` semantics.

    Returns a `(n_rays,)` bool ndarray where True means any triangle hit in `(t_min, t_max)`
    (or `(t_min, t_max]` when `inclusive_max=True`). Set `compensated_dot=True` to match
    `cockpit.visibility._ray_hit` (`vec_dot_sum` / Python 3.12+ `sum()`).
    """
    if bvh is None or bvh.closed:
        return None
    orig_c = np.ascontiguousarray(origins, dtype=np.float64)
    dirs_c = np.ascontiguousarray(dirs, dtype=np.float64)
    if orig_c.ndim != 2 or orig_c.shape[1] != 3 or dirs_c.shape != orig_c.shape:
        return None
    n_rays = len(orig_c)
    hits = np.empty(n_rays, dtype=np.uint8)
    if n_rays == 0:
        return hits.view(bool)
    if t_max is None:
        tmax_p = ctypes.cast(0, _C_DBL_P)
        tmax_c = None
    elif np.ndim(t_max) == 0:
        tmax_c = np.full(n_rays, float(t_max), dtype=np.float64)
        tmax_p = tmax_c.ctypes.data_as(_C_DBL_P)
    else:
        tmax_c = np.ascontiguousarray(t_max, dtype=np.float64).ravel()
        if len(tmax_c) != n_rays:
            return None
        tmax_p = tmax_c.ctypes.data_as(_C_DBL_P)
    rc = bvh._lib.dsff_ray_hits_bvh(
        _C_VOID_P(bvh._handle),
        orig_c.ctypes.data_as(_C_DBL_P),
        dirs_c.ctypes.data_as(_C_DBL_P),
        n_rays,
        float(t_min),
        tmax_p,
        1 if two_sided else 0,
        1 if compensated_dot else 0,
        1 if inclusive_max else 0,
        hits.ctypes.data_as(_C_U8_P),
    )
    return hits.view(bool) if rc == 0 else None


def body_sky_bvh_query_union(
    base_bvh: BodySkyBvh,
    extra_bvh: BodySkyBvh,
    pts: np.ndarray,
    nrm: np.ndarray,
    hemi: np.ndarray,
    normal_eps: float,
) -> np.ndarray | None:
    """Query `body_sky` against `base_bvh U extra_bvh` without rebuilding `base_bvh`."""
    lib = runtime._load_kernel()
    if lib is None or base_bvh is None or extra_bvh is None or base_bvh.closed or extra_bvh.closed:
        return None
    p = np.ascontiguousarray(pts, dtype=np.float64).reshape(-1, 3)
    n = np.ascontiguousarray(nrm, dtype=np.float64).reshape(-1, 3)
    h = np.ascontiguousarray(hemi, dtype=np.float64).reshape(-1, 3)
    if len(p) != len(n) or len(h) == 0:
        return None
    out = np.empty(len(p), dtype=np.float64)
    if len(p) == 0:
        return out
    rc = lib.dsff_body_sky_bvh_query_union(
        base_bvh._handle,
        extra_bvh._handle,
        p.ctypes.data_as(_C_DBL_P),
        n.ctypes.data_as(_C_DBL_P),
        int(len(p)),
        h.ctypes.data_as(_C_DBL_P),
        int(len(h)),
        float(normal_eps),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def ray_hits_bvh_transformed(
    bvh: BodySkyBvh,
    origins: np.ndarray,
    dirs: np.ndarray,
    hub: tuple[float, float, float],
    side: float,
    *,
    t_min: float = 1e-9,
    t_max: float | np.ndarray | None = None,
    two_sided: bool = True,
    compensated_dot: bool = False,
    inclusive_max: bool = True,
) -> np.ndarray | None:
    """Any-hit query against body-space `bvh` transformed into hub frame `(tri - hub) * (side, 1, side)`."""
    lib = runtime._load_kernel()
    if lib is None or bvh is None or bvh.closed:
        return None
    orig_c = np.ascontiguousarray(origins, dtype=np.float64).reshape(-1, 3)
    dir_c = np.ascontiguousarray(dirs, dtype=np.float64).reshape(-1, 3)
    if len(orig_c) != len(dir_c):
        return None
    n_rays = int(len(orig_c))
    out = np.empty(n_rays, dtype=np.uint8)
    if n_rays == 0:
        return out.astype(bool)
    if t_max is None:
        tmax_ptr = ctypes.cast(0, _C_DBL_P)
        tmax_c = None
    elif np.ndim(t_max) == 0:
        tmax_c = np.full(n_rays, float(t_max), dtype=np.float64)
        tmax_ptr = tmax_c.ctypes.data_as(_C_DBL_P)
    else:
        tmax_c = np.ascontiguousarray(t_max, dtype=np.float64).reshape(-1)
        if len(tmax_c) != n_rays:
            return None
        tmax_ptr = tmax_c.ctypes.data_as(_C_DBL_P)
    rc = lib.dsff_ray_hits_bvh_transformed(
        bvh._handle,
        orig_c.ctypes.data_as(_C_DBL_P),
        dir_c.ctypes.data_as(_C_DBL_P),
        n_rays,
        float(t_min),
        tmax_ptr,
        1 if two_sided else 0,
        1 if compensated_dot else 0,
        1 if inclusive_max else 0,
        float(hub[0]),
        float(hub[1]),
        float(hub[2]),
        float(side),
        out.ctypes.data_as(_C_U8_P),
    )
    return out.astype(bool) if rc == 0 else None
