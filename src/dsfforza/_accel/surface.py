"""Wheel surfaces, plates, trim, paint, cutouts and atlases."""

from __future__ import annotations

import ctypes

import numpy as np

from . import runtime
from .abi import _C_DBL, _C_DBL_P, _C_I8_P, _C_I16_P, _C_I32, _C_I32_P, _C_I64_P, _C_U8_P, _C_VOID_P


def wheel_turn(rays, bounds, triangles):
    lib = runtime._load_kernel()
    if lib is None or not hasattr(lib, "dsff_wheel_turn"):
        return None
    rays, bounds, triangles = (np.ascontiguousarray(a, dtype=np.float64) for a in (rays, bounds, triangles))
    n = len(triangles)
    if rays.shape != (len(rays), 5) or bounds.shape != (2 * n, 4) or triangles.shape != (n, 4, 6):
        return None
    blocked = np.empty(len(rays), dtype=np.float64)
    rc = lib.dsff_wheel_turn(
        rays.ctypes.data_as(_C_DBL_P),
        len(rays),
        bounds.ctypes.data_as(_C_DBL_P),
        triangles.ctypes.data_as(_C_DBL_P),
        n,
        blocked.ctypes.data_as(_C_DBL_P),
    )
    return blocked if rc == 0 else None


def wheel_rays(
    pts: np.ndarray,
    nrm: np.ndarray,
    tri: np.ndarray,
    hemi: np.ndarray,
    h: float,
    skip_voxels: int,
    block_steps: int,
    sky_side: float,
) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None or not hasattr(lib, "dsff_wheel_rays"):
        return None
    pts_c = np.ascontiguousarray(pts, dtype=np.float64)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float64)
    tri_c = np.ascontiguousarray(tri, dtype=np.float64)
    hemi_c = np.ascontiguousarray(hemi, dtype=np.float64)
    if (
        pts_c.ndim != 2
        or pts_c.shape[1] != 3
        or nrm_c.shape != pts_c.shape
        or tri_c.ndim != 3
        or tri_c.shape[1:] != (3, 3)
        or hemi_c.ndim != 2
        or hemi_c.shape[1] != 3
        or len(hemi_c) == 0
    ):
        return None
    vis = np.empty((len(pts_c), len(hemi_c)), dtype=np.float64)
    rc = lib.dsff_wheel_rays(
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


def plates_depth_map(
    v: np.ndarray,
    tri_cls: np.ndarray,
    tri_feat: np.ndarray,
    s0: float,
    y1: float,
    px_size: float,
    width: int,
    height: int,
    depth: np.ndarray,
    cls_out: np.ndarray,
    feat_out: np.ndarray,
    sec_out: np.ndarray,
) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    v_c = np.ascontiguousarray(v, dtype=np.float64).reshape(-1, 3, 3)
    tc_c = np.ascontiguousarray(tri_cls, dtype=np.int8).ravel()
    tf_c = np.ascontiguousarray(tri_feat, dtype=np.int8).ravel()
    wrote = np.zeros(len(v_c), dtype=np.uint8)
    lib.dsff_plates_depth_map(
        v_c.ctypes.data_as(_C_DBL_P),
        tc_c.ctypes.data_as(_C_I8_P),
        tf_c.ctypes.data_as(_C_I8_P),
        len(v_c),
        float(s0),
        float(y1),
        float(px_size),
        int(width),
        int(height),
        depth.ctypes.data_as(_C_DBL_P),
        cls_out.ctypes.data_as(_C_I8_P),
        feat_out.ctypes.data_as(_C_I8_P),
        sec_out.ctypes.data_as(_C_I32_P),
        wrote.ctypes.data_as(_C_U8_P),
    )
    return wrote


def trim_fill_views(
    tris: np.ndarray,
    spacing: float,
    inv_px: float,
    axis_vecs,
    view_tuples: list[tuple],
) -> bool:
    lib = runtime._load_kernel()
    if lib is None:
        return False
    tris_c = np.ascontiguousarray(tris, dtype=np.float64)
    axes_c = np.ascontiguousarray(axis_vecs, dtype=np.float64)
    if (
        tris_c.ndim != 3
        or tris_c.shape[1:] != (3, 3)
        or axes_c.ndim != 2
        or axes_c.shape[1] != 3
        or not (0 < len(axes_c) <= 32)
    ):
        return False
    n_axes = len(axes_c)
    nv = len(view_tuples)
    v_idx = np.empty((nv, 3), dtype=np.int32)
    v_sgn = np.empty((nv, 3), dtype=np.float64)
    v_x0 = np.empty(nv, dtype=np.float64)
    v_y0 = np.empty(nv, dtype=np.float64)
    v_w = np.empty(nv, dtype=np.int32)
    v_h = np.empty(nv, dtype=np.int32)
    buf_ptrs = (_C_DBL_P * nv)()
    for i, (buf, x0, _x1, y0, _y1, w, h, di, sd, ri, sr, ui, su) in enumerate(view_tuples):
        if (
            not (0 <= di < n_axes and 0 <= ri < n_axes and 0 <= ui < n_axes)
            or w <= 0
            or h <= 0
            or not buf.flags.c_contiguous
            or not buf.flags.writeable
            or buf.dtype != np.float64
            or buf.size != int(w) * int(h)
        ):
            return False
        v_idx[i] = (di, ri, ui)
        v_sgn[i] = (sd, sr, su)
        v_x0[i] = x0
        v_y0[i] = y0
        v_w[i] = w
        v_h[i] = h
        buf_ptrs[i] = buf.ctypes.data_as(_C_DBL_P)
    lib.dsff_trim_fill_views(
        tris_c.ctypes.data_as(_C_DBL_P),
        len(tris_c),
        float(spacing),
        float(inv_px),
        len(axes_c),
        axes_c.ctypes.data_as(_C_DBL_P),
        nv,
        v_idx.ctypes.data_as(_C_I32_P),
        v_sgn.ctypes.data_as(_C_DBL_P),
        v_x0.ctypes.data_as(_C_DBL_P),
        v_y0.ctypes.data_as(_C_DBL_P),
        v_w.ctypes.data_as(_C_I32_P),
        v_h.ctypes.data_as(_C_I32_P),
        buf_ptrs,
    )
    return True


def trim_classify_batch(
    every: np.ndarray,
    offsets: np.ndarray,
    alpha_opaque: int,
    art_min_opaque: float,
    art_min_level: float,
    detail_min_level: float,
    detail_min_spread: float,
    grey_min_level: float,
    metal_max_chroma: float,
    metal_max_spread: float,
    metal_max_level: float,
    scale_lut: np.ndarray,
    *,
    is_metal_word: bool,
) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    ev_c = np.ascontiguousarray(every, dtype=np.int16)
    off_c = np.ascontiguousarray(offsets, dtype=np.int64)
    lut_c = np.ascontiguousarray(scale_lut, dtype=np.float64)
    n_tris = len(off_c) - 1
    out = np.empty(n_tris, dtype=np.int8)
    rc = lib.dsff_trim_classify_batch(
        ev_c.ctypes.data_as(_C_I16_P),
        ev_c.shape[1],
        off_c.ctypes.data_as(_C_I64_P),
        n_tris,
        int(alpha_opaque),
        float(art_min_opaque),
        float(art_min_level),
        float(detail_min_level),
        float(detail_min_spread),
        float(grey_min_level),
        1 if is_metal_word else 0,
        float(metal_max_chroma),
        float(metal_max_spread),
        float(metal_max_level),
        lut_c.ctypes.data_as(_C_DBL_P),
        out.ctypes.data_as(_C_I8_P),
    )
    return out if rc == 0 else None


def wheel_side_depth_scatter(
    tc: np.ndarray, w: np.ndarray, *, all_in: bool, depth_flat: np.ndarray, needed_flat, params
):
    lib = runtime._load_kernel()
    if (
        lib is None
        or not depth_flat.flags.c_contiguous
        or not depth_flat.flags.writeable
        or depth_flat.dtype != np.float64
    ):
        return None
    n_grid, oz, oy, inv_cell, cz, cy, r2, face, outboard, box = params
    ng = int(n_grid)
    if ng <= 0 or depth_flat.size != ng * ng:
        return None
    tc_c = (
        tc
        if (tc.dtype == np.float64 and tc.flags.c_contiguous and tc.ndim == 3 and tc.shape[1:] == (3, 3))
        else np.ascontiguousarray(tc, dtype=np.float64).reshape(-1, 3, 3)
    )
    w_c = (
        w
        if (w.dtype == np.float64 and w.flags.c_contiguous and w.ndim == 2 and w.shape[1] == 3)
        else np.ascontiguousarray(w, dtype=np.float64).reshape(-1, 3)
    )
    lo0, lo1, lo2, hi0, hi1, hi2 = box
    if needed_flat is not None:
        if (
            isinstance(needed_flat, np.ndarray)
            and needed_flat.dtype in (np.uint8, np.bool_)
            and needed_flat.flags.c_contiguous
        ):
            nf_c = needed_flat.view(np.uint8).ravel()
        else:
            nf_c = np.ascontiguousarray(needed_flat, dtype=np.uint8).ravel()
        if nf_c.size != ng * ng:
            return None
        nf_p = nf_c.ctypes.data_as(_C_U8_P)
    else:
        nf_p = ctypes.cast(0, _C_U8_P)
    rc = int(
        lib.dsff_wheel_side_depth_scatter(
            tc_c.ctypes.data_as(_C_DBL_P),
            len(tc_c),
            w_c.ctypes.data_as(_C_DBL_P),
            len(w_c),
            1 if all_in else 0,
            nf_p,
            depth_flat.ctypes.data_as(_C_DBL_P),
            ng,
            float(oz),
            float(oy),
            float(inv_cell),
            float(cz),
            float(cy),
            float(r2),
            float(face),
            float(outboard),
            float(lo0),
            float(lo1),
            float(lo2),
            float(hi0),
            float(hi1),
            float(hi2),
        )
    )
    return rc if rc >= 0 else None


def plates_rest(
    d: np.ndarray,
    y: np.ndarray,
    s: np.ndarray,
    t_vals: np.ndarray,
    abs_t: np.ndarray,
    b_vals: np.ndarray,
    opening: float,
):
    lib = runtime._load_kernel()
    if lib is None or not len(d):
        return None
    d_c = np.ascontiguousarray(d, dtype=np.float64).ravel()
    y_c = np.ascontiguousarray(y, dtype=np.float64).ravel()
    s_c = np.ascontiguousarray(s, dtype=np.float64).ravel()
    tv_c = np.ascontiguousarray(t_vals, dtype=np.float64).ravel()
    at_c = np.ascontiguousarray(abs_t, dtype=np.float64).ravel()
    bv_c = np.ascontiguousarray(b_vals, dtype=np.float64).ravel()
    best_ti = _C_I32(0)
    best_bi = _C_I32(0)
    lo_best = _C_DBL(0.0)
    gaps = np.empty(len(d_c), dtype=np.float64)
    rc = lib.dsff_plates_rest(
        d_c.ctypes.data_as(_C_DBL_P),
        y_c.ctypes.data_as(_C_DBL_P),
        s_c.ctypes.data_as(_C_DBL_P),
        len(d_c),
        tv_c.ctypes.data_as(_C_DBL_P),
        at_c.ctypes.data_as(_C_DBL_P),
        len(tv_c),
        bv_c.ctypes.data_as(_C_DBL_P),
        len(bv_c),
        float(opening),
        ctypes.byref(best_ti),
        ctypes.byref(best_bi),
        ctypes.byref(lo_best),
        gaps.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return int(best_ti.value), int(best_bi.value), float(lo_best.value), gaps


def cutout_tri(
    alpha_pass: np.ndarray,
    pts,
    tolerance: float,
    cut_min_hidden: float,
    cut_min_texels: int,
    mask_margin: float,
):
    lib = runtime._load_kernel()
    if lib is None:
        return None
    if alpha_pass.dtype == np.bool_ and alpha_pass.flags.c_contiguous:
        ap_c = alpha_pass.view(np.uint8)
    elif alpha_pass.dtype == np.uint8 and alpha_pass.flags.c_contiguous:
        ap_c = alpha_pass
    else:
        ap_c = np.ascontiguousarray(alpha_pass, dtype=np.uint8)
    h, w = ap_c.shape
    pts_c = np.ascontiguousarray(pts, dtype=np.float64).ravel()
    inside = _C_I32(0)
    passed = _C_I32(0)
    fallback = _C_I32(0)
    tris_p = _C_VOID_P()
    try:
        n_tris = lib.dsff_cutout_tri(
            ap_c.ctypes.data_as(_C_U8_P),
            w,
            h,
            pts_c.ctypes.data_as(_C_DBL_P),
            float(tolerance),
            float(cut_min_hidden),
            int(cut_min_texels),
            float(mask_margin),
            ctypes.byref(inside),
            ctypes.byref(passed),
            ctypes.byref(fallback),
            ctypes.byref(tris_p),
        )
        if n_tris == -2:
            return None
        if n_tris < 0:
            raise MemoryError("dsff_cutout_tri allocation failed")
        tris = runtime._take_array(tris_p.value or 0, n_tris * 6, np.float64).reshape(n_tris, 3, 2)
    finally:
        if tris_p.value:
            lib.dsff_accel_free(tris_p.value)
    return int(inside.value), int(passed.value), bool(fallback.value), tris


def wheel_face_raster(
    tris: np.ndarray,
    centre: tuple[float, float],
    radii: np.ndarray,
    cos_a: np.ndarray,
    sin_a: np.ndarray,
    edge_eps: float,
) -> tuple[np.ndarray, np.ndarray] | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    tris_c = np.ascontiguousarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    radii_c = np.ascontiguousarray(radii, dtype=np.float64).reshape(-1)
    cos_c = np.ascontiguousarray(cos_a, dtype=np.float64).reshape(-1)
    sin_c = np.ascontiguousarray(sin_a, dtype=np.float64).reshape(-1)
    angles = len(cos_c)
    if angles <= 0 or len(sin_c) != angles:
        return None
    n_radii = len(radii_c)
    index = np.empty((n_radii, angles), dtype=np.int64)
    weights = np.empty((n_radii, angles, 3), dtype=np.float64)
    rc = lib.dsff_wheel_face_raster(
        tris_c.ctypes.data_as(_C_DBL_P),
        len(tris_c),
        float(centre[0]),
        float(centre[1]),
        radii_c.ctypes.data_as(_C_DBL_P),
        n_radii,
        cos_c.ctypes.data_as(_C_DBL_P),
        sin_c.ctypes.data_as(_C_DBL_P),
        angles,
        float(edge_eps),
        index.ctypes.data_as(_C_I64_P),
        weights.ctypes.data_as(_C_DBL_P),
    )
    if rc != 0:
        return None
    return index, weights


def plate_coverage(
    segs: np.ndarray,
    width: int,
    height: int,
    ss: int,
    stroke: float,
    outline: float,
    reach: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Exact nameplate stroke coverage rasterizer matching `gui_assets._plate_coverage`.

    Returns `(core_out, edge_out, unsure_coords)` where `unsure_coords` is an `(m, 4)` int32 array
    of `(px, py, sx, sy)` samples near the `stroke` / `stroke + outline` boundaries for exact
    Python `math.hypot` resolution; returns `None` if unavailable or inputs are out of range."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    if (
        isinstance(width, bool)
        or isinstance(height, bool)
        or isinstance(ss, bool)
        or not isinstance(width, int)
        or not isinstance(height, int)
        or not isinstance(ss, int)
        or not (0 <= width <= 0x7FFFFFFF and 0 <= height <= 0x7FFFFFFF and 1 <= ss <= 0x7FFFFFFF)
    ):
        return None
    if width * height > 0x0FFFFFFF:
        return None
    arr = np.asarray(segs)
    if arr.ndim != 2 or arr.shape[1] != 4:
        return None
    n_segs = int(arr.shape[0])
    if n_segs > 0x0FFFFFFF:
        return None
    seg_c = np.ascontiguousarray(arr, dtype=np.float64)
    if width == 0 or height == 0:
        return (
            np.zeros((height, width), dtype=np.int64),
            np.zeros((height, width), dtype=np.int64),
            np.empty((0, 4), dtype=np.int32),
        )
    core_out = np.empty((height, width), dtype=np.int64)
    edge_out = np.empty((height, width), dtype=np.int64)
    unsure_cap = 4096
    unsure_buf = np.empty((unsure_cap, 4), dtype=np.int32)
    unsure_count = ctypes.c_int32(0)
    rc = lib.dsff_plate_coverage(
        seg_c.ctypes.data_as(_C_DBL_P) if n_segs else ctypes.cast(0, _C_DBL_P),
        n_segs,
        width,
        height,
        ss,
        float(stroke),
        float(outline),
        float(reach),
        core_out.ctypes.data_as(_C_I64_P),
        edge_out.ctypes.data_as(_C_I64_P),
        unsure_buf.ctypes.data_as(_C_I32_P),
        unsure_cap,
        ctypes.byref(unsure_count),
    )
    if rc != 0:
        return None
    return core_out, edge_out, unsure_buf[: unsure_count.value].copy()


def paint_solve(t_lin: np.ndarray, light: float, la: float, iters: int, black, lut: np.ndarray) -> np.ndarray | None:
    """Exact C++ paint albedo solver matching `convert/paint.py:_solve`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    tl_c = np.ascontiguousarray(t_lin, dtype=np.float64).ravel()
    if tl_c.shape != (3,):
        return None
    blk_arr = np.broadcast_to(np.asarray(black, dtype=np.float64), (3,))
    blk_c = np.ascontiguousarray(blk_arr, dtype=np.float64)
    lut_c = np.ascontiguousarray(lut, dtype=np.float64)
    if lut_c.ndim != 4 or lut_c.shape[0] != lut_c.shape[1] or lut_c.shape[0] != lut_c.shape[2] or lut_c.shape[3] != 3:
        return None
    out = np.empty(3, dtype=np.float64)
    rc = lib.dsff_paint_solve(
        tl_c.ctypes.data_as(_C_DBL_P),
        float(light),
        float(la),
        int(iters),
        blk_c.ctypes.data_as(_C_DBL_P),
        lut_c.ctypes.data_as(_C_DBL_P),
        int(lut_c.shape[0]),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out if rc == 0 else None


def atlas_render_block(
    texels_in: np.ndarray,
    src_x0: int,
    src_y0: int,
    dst_w: int,
    dst_h: int,
    pad: int,
    scale: float,
    mode: int,
    *,
    is_nodamage: bool = False,
    lift_floor: float = 0.0,
    tone: tuple[float, float] | None = None,
    plain_rgba: tuple[int, int, int, int] = (0, 0, 0, 0),
    pwl_lut: np.ndarray | None = None,
    cutout_rgba: tuple[int, int, int, int] | None = None,
    dst_out: np.ndarray | None = None,
    dst_x: int = 0,
    dst_y: int = 0,
    need_cut_mask: bool = False,
) -> tuple[np.ndarray, np.ndarray | None] | None:
    """Exact tiled C++17+SSE2 atlas block renderer matching `dsf_materials._render_block` +
    `_convert_texels_batch` (+ optional cutout fill). When `dst_out` is provided, writes
    directly into `dst_out[dst_y:dst_y+dst_h, dst_x:dst_x+dst_w]` without intermediate copies."""
    lib = runtime._load_kernel()
    if lib is None or dst_w <= 0 or dst_h <= 0:
        return None
    src = (
        texels_in
        if (texels_in.dtype == np.uint8 and texels_in.flags.c_contiguous and texels_in.ndim == 3)
        else np.ascontiguousarray(texels_in, dtype=np.uint8)
    )
    sh, sw = int(src.shape[0]), int(src.shape[1])
    if dst_out is not None:
        if (
            dst_out.dtype != np.uint8
            or dst_out.ndim != 3
            or dst_out.shape[2] != 4
            or not dst_out.flags.c_contiguous
            or dst_x < 0
            or dst_y < 0
            or dst_x + dst_w > dst_out.shape[1]
            or dst_y + dst_h > dst_out.shape[0]
        ):
            return None
        dst_stride = int(dst_out.shape[1])
        dst_view = dst_out[dst_y : dst_y + dst_h, dst_x : dst_x + dst_w]
        dst_ptr = ctypes.cast(dst_view.ctypes.data, _C_U8_P)
        ret_block = dst_view
    else:
        ret_block = np.empty((dst_h, dst_w, 4), dtype=np.uint8)
        dst_stride = dst_w
        dst_ptr = ret_block.ctypes.data_as(_C_U8_P)
    cut_mask = np.empty((dst_h, dst_w), dtype=np.uint8) if need_cut_mask else None
    plain_arr = np.array(plain_rgba, dtype=np.uint8)
    cut_arr = np.array(cutout_rgba, dtype=np.uint8) if cutout_rgba is not None else None
    lut_c = (
        None
        if pwl_lut is None
        else (
            pwl_lut
            if (pwl_lut.dtype == np.uint8 and pwl_lut.flags.c_contiguous)
            else np.ascontiguousarray(pwl_lut, dtype=np.uint8)
        )
    )
    rc = lib.dsff_atlas_render_block(
        src.ctypes.data_as(_C_U8_P),
        sw,
        sh,
        int(src_x0),
        int(src_y0),
        int(dst_w),
        int(dst_h),
        int(pad),
        float(scale),
        int(mode),
        1 if is_nodamage else 0,
        float(lift_floor),
        1 if tone is not None else 0,
        float(tone[0]) if tone is not None else 1.0,
        float(tone[1]) if tone is not None else 1.0,
        plain_arr.ctypes.data_as(_C_U8_P),
        lut_c.ctypes.data_as(_C_U8_P) if lut_c is not None else ctypes.cast(0, _C_U8_P),
        1 if cut_arr is not None else 0,
        cut_arr.ctypes.data_as(_C_U8_P) if cut_arr is not None else ctypes.cast(0, _C_U8_P),
        dst_ptr,
        dst_stride,
        cut_mask.ctypes.data_as(_C_U8_P) if cut_mask is not None else ctypes.cast(0, _C_U8_P),
    )
    if rc != 0:
        return None
    return ret_block, (cut_mask.view(bool) if cut_mask is not None else None)


def wheel_paint_scale_apply(rgba: np.ndarray, label: np.ndarray, luts: np.ndarray) -> bool:
    """In-place wheel PaintScale LUT application matching dsf_materials._wheel_paint_scale."""
    lib = runtime._load_kernel()
    if lib is None:
        return False
    if rgba.dtype != np.uint8 or rgba.ndim != 3 or rgba.shape[2] != 4 or not rgba.flags.c_contiguous:
        return False
    h, w = int(rgba.shape[0]), int(rgba.shape[1])
    if label.dtype != np.int16 or label.shape != (h, w) or not label.flags.c_contiguous:
        return False
    if luts.dtype != np.uint8 or luts.ndim != 2 or luts.shape[1] != 256 or not luts.flags.c_contiguous:
        return False
    rc = lib.dsff_wheel_paint_scale_apply(
        rgba.ctypes.data_as(_C_U8_P),
        h,
        w,
        label.ctypes.data_as(_C_I16_P),
        luts.ctypes.data_as(_C_U8_P),
        int(luts.shape[0]),
    )
    return rc == 0
