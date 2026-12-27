"""Dashboard rasterization, sampling, blending and image processing."""

from __future__ import annotations

import ctypes

import numpy as np

from . import runtime
from .abi import _C_DBL_P, _C_FLT_P, _C_I32, _C_I32_P, _C_I64_P, _C_U8_P, _C_VOID_P


def dash_curves_raster(cov: np.ndarray, pts_c: np.ndarray, uv_c: np.ndarray, *, sign: int = 1) -> bool:
    lib = runtime._load_kernel()
    if lib is None or not cov.flags.c_contiguous or cov.dtype != np.float32:
        return False
    p_c = np.ascontiguousarray(pts_c, dtype=np.float64).reshape(-1, 3, 2)
    u_c = np.ascontiguousarray(uv_c, dtype=np.float64).reshape(-1, 3, 2)
    if sign > 0:
        lib.dsff_dash_curves_raster(
            cov.ctypes.data_as(_C_FLT_P),
            cov.shape[0],
            cov.shape[1],
            p_c.ctypes.data_as(_C_DBL_P),
            u_c.ctypes.data_as(_C_DBL_P),
            len(p_c),
        )
    else:
        lib.dsff_dash_curves_raster_signed(
            cov.ctypes.data_as(_C_FLT_P),
            cov.shape[0],
            cov.shape[1],
            p_c.ctypes.data_as(_C_DBL_P),
            u_c.ctypes.data_as(_C_DBL_P),
            len(p_c),
            int(sign),
        )
    return True


def dash_mesh_dedup(tri_arr, px, py, uv, bounds, *, need_uv: bool):
    lib = runtime._load_kernel()
    if lib is None:
        return None
    mx0, my0, mx1, my1 = bounds
    tri_c = np.ascontiguousarray(tri_arr, dtype=np.int64).reshape(-1, 3)
    px_c = np.ascontiguousarray(px, dtype=np.float64)
    py_c = np.ascontiguousarray(py, dtype=np.float64)
    uv_c = np.ascontiguousarray(uv, dtype=np.float64).reshape(-1, 2) if need_uv else np.empty((0, 2), np.float64)
    ly_p, lx_p, u_p, v_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        cnt = lib.dsff_dash_mesh_dedup(
            tri_c.ctypes.data_as(_C_I64_P),
            len(tri_c),
            px_c.ctypes.data_as(_C_DBL_P),
            py_c.ctypes.data_as(_C_DBL_P),
            uv_c.ctypes.data_as(_C_DBL_P),
            1 if need_uv else 0,
            int(mx0),
            int(my0),
            int(mx1),
            int(my1),
            ctypes.byref(ly_p),
            ctypes.byref(lx_p),
            ctypes.byref(u_p),
            ctypes.byref(v_p),
        )
        if cnt < 0:
            raise MemoryError("dsff_dash_mesh_dedup allocation failed")
        if cnt == 0:
            return ()
        ly = runtime._take_array(ly_p.value or 0, cnt, np.int32)
        lx = runtime._take_array(lx_p.value or 0, cnt, np.int32)
        u = runtime._take_array(u_p.value or 0, cnt, np.float64) if need_uv else None
        v = runtime._take_array(v_p.value or 0, cnt, np.float64) if need_uv else None
    finally:
        for p in (ly_p, lx_p, u_p, v_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ly, lx, u, v, mx0, my0


def dash_sample_bilinear(tex: np.ndarray, u: np.ndarray, v: np.ndarray):
    lib = runtime._load_kernel()
    if (
        lib is None
        or tex.ndim != 3
        or tex.dtype != np.float32
        or tex.shape[0] <= 0
        or tex.shape[1] <= 0
        or u.shape != v.shape
        or u.dtype != v.dtype
        or u.dtype not in (np.float32, np.float64)
    ):
        return None
    tex_c = np.ascontiguousarray(tex, dtype=np.float32)
    h, w, ch = tex_c.shape
    shape = u.shape
    n = int(u.size)
    if u.dtype == np.float32:
        uc = np.ascontiguousarray(u, dtype=np.float32).ravel()
        vc = np.ascontiguousarray(v, dtype=np.float32).ravel()
        out = np.empty((n, ch), dtype=np.float64)
        lib.dsff_dash_sample_bilinear_f32(
            tex_c.ctypes.data_as(_C_FLT_P),
            h,
            w,
            ch,
            uc.ctypes.data_as(_C_FLT_P),
            vc.ctypes.data_as(_C_FLT_P),
            n,
            out.ctypes.data_as(_C_DBL_P),
        )
        return out.reshape(*shape, ch)
    uc = np.ascontiguousarray(u, dtype=np.float64).ravel()
    vc = np.ascontiguousarray(v, dtype=np.float64).ravel()
    out = np.empty((n, ch), dtype=np.float64)
    lib.dsff_dash_sample_bilinear_f64(
        tex_c.ctypes.data_as(_C_FLT_P),
        h,
        w,
        ch,
        uc.ctypes.data_as(_C_DBL_P),
        vc.ctypes.data_as(_C_DBL_P),
        n,
        out.ctypes.data_as(_C_DBL_P),
    )
    return out.reshape(*shape, ch)


def dash_blend(
    dst_rgb: np.ndarray,
    dst_alpha: np.ndarray | None,
    src_rgb: np.ndarray,
    src_a: np.ndarray,
    *,
    premul: bool,
) -> bool:
    lib = runtime._load_kernel()
    if lib is None:
        return False
    if (
        dst_rgb.ndim != 3
        or src_rgb.ndim != 3
        or src_a.ndim != 2
        or dst_rgb.shape != src_rgb.shape
        or dst_rgb.shape[:2] != src_a.shape
        or dst_rgb.shape[2] != 3
        or not dst_rgb.flags.writeable
        or dst_rgb.dtype != np.float32
        or src_rgb.dtype != np.float32
        or src_a.dtype != np.float32
        or dst_rgb.strides[1:] != (12, 4)
        or dst_rgb.strides[0] % 12 != 0
        or src_rgb.strides[1:] != (12, 4)
        or src_rgb.strides[0] % 12 != 0
        or src_a.strides[1] != 4
        or src_a.strides[0] % 4 != 0
    ):
        return False
    if dst_alpha is not None and (
        dst_alpha.shape != src_a.shape
        or not dst_alpha.flags.writeable
        or dst_alpha.dtype != np.float32
        or dst_alpha.strides[1] != 4
        or dst_alpha.strides[0] != dst_rgb.strides[0] // 3
    ):
        return False
    h, w = src_a.shape
    da_p = dst_alpha.ctypes.data_as(_C_FLT_P) if dst_alpha is not None else ctypes.cast(0, _C_FLT_P)
    lib.dsff_dash_blend(
        dst_rgb.ctypes.data_as(_C_FLT_P),
        da_p,
        dst_rgb.strides[0] // 12,
        src_rgb.ctypes.data_as(_C_FLT_P),
        src_rgb.strides[0] // 12,
        src_a.ctypes.data_as(_C_FLT_P),
        src_a.strides[0] // 4,
        h,
        w,
        1 if premul else 0,
    )
    return True


def dash_blur(
    p0: np.ndarray,
    k: np.ndarray,
    left_pad: int,
    right_pad: int,
    oh: int,
    ow: int,
) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None or p0.shape[2] > 8:
        return None
    p0_c = np.ascontiguousarray(p0, dtype=np.float32)
    k_c = np.ascontiguousarray(k, dtype=np.float32)
    c = p0_c.shape[2] - 1
    out = np.empty((oh, ow, c), dtype=np.float32)
    rc = lib.dsff_dash_blur(
        p0_c.ctypes.data_as(_C_FLT_P),
        p0_c.shape[1],
        c,
        k_c.ctypes.data_as(_C_FLT_P),
        len(k_c),
        int(left_pad),
        int(right_pad),
        int(oh),
        int(ow),
        out.ctypes.data_as(_C_FLT_P),
    )
    return out if rc == 0 else None


def dash_tex_sample_sep(img: np.ndarray, tu: np.ndarray, tv: np.ndarray) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None or img.ndim != 3 or img.dtype != np.float32:
        return None
    img_c = np.ascontiguousarray(img, dtype=np.float32)
    tu_c = np.ascontiguousarray(tu, dtype=np.float32).ravel()
    tv_c = np.ascontiguousarray(tv, dtype=np.float32).ravel()
    ih, iw, ch = img_c.shape
    nu, nv = len(tu_c), len(tv_c)
    out = np.empty((nv, nu, ch), dtype=np.float32)
    rc = lib.dsff_dash_tex_sample_sep(
        img_c.ctypes.data_as(_C_FLT_P),
        ih,
        iw,
        ch,
        tu_c.ctypes.data_as(_C_FLT_P),
        nu,
        tv_c.ctypes.data_as(_C_FLT_P),
        nv,
        out.ctypes.data_as(_C_FLT_P),
    )
    return out if rc == 0 else None


def dash_blend_sparse(
    dst_rgb: np.ndarray,
    dst_alpha: np.ndarray | None,
    buf_y0: int,
    buf_x0: int,
    py: np.ndarray,
    px: np.ndarray,
    rgb_val,
    cov_val,
    *,
    empty: bool,
) -> bool:
    lib = runtime._load_kernel()
    if (
        lib is None
        or dst_rgb.ndim != 3
        or dst_rgb.shape[2] != 3
        or not dst_rgb.flags.c_contiguous
        or not dst_rgb.flags.writeable
        or dst_rgb.dtype != np.float32
    ):
        return False
    if dst_alpha is not None and (
        dst_alpha.shape != dst_rgb.shape[:2]
        or not dst_alpha.flags.c_contiguous
        or not dst_alpha.flags.writeable
        or dst_alpha.dtype != np.float32
    ):
        return False
    py_c = np.ascontiguousarray(py, dtype=np.int32).ravel()
    px_c = np.ascontiguousarray(px, dtype=np.int32).ravel()
    if len(py_c) != len(px_c):
        return False
    scalar = not isinstance(cov_val, np.ndarray)
    if scalar:
        rgb_c = np.ascontiguousarray(rgb_val, dtype=np.float32).ravel()
        if len(rgb_c) != 3:
            return False
        cov_c = np.array([cov_val], dtype=np.float32)
    else:
        rgb_c = np.ascontiguousarray(rgb_val, dtype=np.float32).reshape(-1, 3)
        cov_c = np.ascontiguousarray(cov_val, dtype=np.float32).ravel()
        if len(rgb_c) != len(py_c) or len(cov_c) != len(py_c):
            return False
    da_p = dst_alpha.ctypes.data_as(_C_FLT_P) if dst_alpha is not None else ctypes.cast(0, _C_FLT_P)
    lib.dsff_dash_blend_sparse(
        dst_rgb.ctypes.data_as(_C_FLT_P),
        da_p,
        dst_rgb.shape[0],
        dst_rgb.shape[1],
        int(buf_y0),
        int(buf_x0),
        py_c.ctypes.data_as(_C_I32_P),
        px_c.ctypes.data_as(_C_I32_P),
        rgb_c.ctypes.data_as(_C_FLT_P),
        cov_c.ctypes.data_as(_C_FLT_P),
        len(py_c),
        1 if scalar else 0,
        1 if empty else 0,
    )
    return True


def dash_quad_blend_sep(
    dst_rgb: np.ndarray,
    dst_alpha: np.ndarray | None,
    img: np.ndarray,
    tu: np.ndarray,
    tv: np.ndarray,
    col3: np.ndarray,
    op_a: float,
) -> tuple[int, int] | None:
    lib = runtime._load_kernel()
    if lib is None or img.ndim != 3 or img.shape[2] != 4 or img.dtype != np.float32:
        return None
    if (
        dst_rgb.ndim != 3
        or dst_rgb.shape[2] != 3
        or not dst_rgb.flags.writeable
        or dst_rgb.dtype != np.float32
        or dst_rgb.strides[1:] != (12, 4)
        or dst_rgb.strides[0] % 12 != 0
    ):
        return None
    img_c = np.ascontiguousarray(img, dtype=np.float32)
    tu_c = np.ascontiguousarray(tu, dtype=np.float32).ravel()
    tv_c = np.ascontiguousarray(tv, dtype=np.float32).ravel()
    if dst_rgb.shape[:2] != (len(tv_c), len(tu_c)):
        return None
    if dst_alpha is not None and (
        dst_alpha.shape != (len(tv_c), len(tu_c))
        or not dst_alpha.flags.writeable
        or dst_alpha.dtype != np.float32
        or dst_alpha.strides[1] != 4
        or dst_alpha.strides[0] != dst_rgb.strides[0] // 3
    ):
        return None
    hy0 = _C_I32(0)
    hy1 = _C_I32(0)
    da_p = dst_alpha.ctypes.data_as(_C_FLT_P) if dst_alpha is not None else ctypes.cast(0, _C_FLT_P)
    rc = lib.dsff_dash_quad_blend_sep(
        dst_rgb.ctypes.data_as(_C_FLT_P),
        da_p,
        dst_rgb.strides[0] // 12,
        img_c.ctypes.data_as(_C_FLT_P),
        img_c.shape[0],
        img_c.shape[1],
        tu_c.ctypes.data_as(_C_FLT_P),
        len(tu_c),
        tv_c.ctypes.data_as(_C_FLT_P),
        len(tv_c),
        float(col3[0]),
        float(col3[1]),
        float(col3[2]),
        float(op_a),
        ctypes.byref(hy0),
        ctypes.byref(hy1),
    )
    return (int(hy0.value), int(hy1.value)) if rc == 0 else None


def dash_shade_mesh(
    ly: np.ndarray,
    lx: np.ndarray,
    u: np.ndarray,
    v: np.ndarray,
    mx0: int,
    my0: int,
    tex,
    col3: np.ndarray,
    op_a: float,
):
    lib = runtime._load_kernel()
    if lib is None:
        return None
    if isinstance(tex, tuple):
        _, img, (pu, pv, su, sv) = tex
        has_xf = 1
    else:
        img = tex
        pu = pv = su = sv = 0.0
        has_xf = 0
    if img.ndim != 3 or img.shape[2] != 4 or img.dtype != np.float32:
        return None
    ly_c = np.ascontiguousarray(ly, dtype=np.int32).ravel()
    lx_c = np.ascontiguousarray(lx, dtype=np.int32).ravel()
    u_c = np.ascontiguousarray(u, dtype=np.float64).ravel()
    v_c = np.ascontiguousarray(v, dtype=np.float64).ravel()
    img_c = np.ascontiguousarray(img, dtype=np.float32)
    py_p, px_p, rgb_p, cov_p = _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        cnt = lib.dsff_dash_shade_mesh(
            ly_c.ctypes.data_as(_C_I32_P),
            lx_c.ctypes.data_as(_C_I32_P),
            u_c.ctypes.data_as(_C_DBL_P),
            v_c.ctypes.data_as(_C_DBL_P),
            len(ly_c),
            int(mx0),
            int(my0),
            img_c.ctypes.data_as(_C_FLT_P),
            img_c.shape[0],
            img_c.shape[1],
            has_xf,
            float(pu),
            float(pv),
            float(su),
            float(sv),
            float(col3[0]),
            float(col3[1]),
            float(col3[2]),
            float(op_a),
            ctypes.byref(py_p),
            ctypes.byref(px_p),
            ctypes.byref(rgb_p),
            ctypes.byref(cov_p),
        )
        if cnt < 0:
            raise MemoryError("dsff_dash_shade_mesh allocation failed")
        if cnt == 0:
            return ()
        py = runtime._take_array(py_p.value or 0, cnt, np.int32)
        px = runtime._take_array(px_p.value or 0, cnt, np.int32)
        rgb = runtime._take_array(rgb_p.value or 0, cnt * 3, np.float32).reshape(cnt, 3)
        cov = runtime._take_array(cov_p.value or 0, cnt, np.float32)
    finally:
        for p in (py_p, px_p, rgb_p, cov_p):
            if p.value:
                lib.dsff_accel_free(p.value)
    return ("sparse", py, px, rgb, cov)


def dash_rgb_to_u8(src: np.ndarray, dst: np.ndarray | None = None) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if (
        lib is None
        or src.ndim != 3
        or src.shape[2] != 3
        or src.dtype != np.float32
        or src.strides[1:] != (12, 4)
        or src.strides[0] % 12 != 0
    ):
        return None
    h, w = src.shape[:2]
    if dst is None:
        dst = np.empty((h, w, 3), dtype=np.uint8)
    elif (
        dst.shape != (h, w, 3)
        or not dst.flags.writeable
        or dst.dtype != np.uint8
        or dst.strides[1:] != (3, 1)
        or dst.strides[0] % 3 != 0
    ):
        return None
    lib.dsff_dash_rgb_to_u8(
        src.ctypes.data_as(_C_FLT_P),
        src.strides[0] // 12,
        dst.ctypes.data_as(_C_U8_P),
        dst.strides[0] // 3,
        h,
        w,
    )
    return dst


def dash_write_image_ss2(src: np.ndarray, dst: np.ndarray) -> bool:
    lib = runtime._load_kernel()
    if (
        lib is None
        or src.ndim != 3
        or src.shape[2] != 3
        or src.dtype != np.float32
        or src.strides[1:] != (12, 4)
        or src.strides[0] % 12 != 0
        or dst.ndim != 3
        or dst.shape[2] != 3
        or not dst.flags.writeable
        or dst.dtype != np.uint8
        or dst.strides[1:] != (3, 1)
        or dst.strides[0] % 3 != 0
    ):
        return False
    out_h, out_w = dst.shape[:2]
    if src.shape[0] < out_h * 2 or src.shape[1] < out_w * 2:
        return False
    lib.dsff_dash_write_image_ss2(
        src.ctypes.data_as(_C_FLT_P),
        src.strides[0] // 12,
        dst.ctypes.data_as(_C_U8_P),
        dst.strides[0] // 3,
        out_h,
        out_w,
    )
    return True


def dash_rpm_diff(
    k: int,
    changes: int,
    thresh: int,
    inv255: float,
    crop: np.ndarray,
    prev: np.ndarray,
    base: np.ndarray,
    cur: np.ndarray,
    ev_step: np.ndarray,
    ev_col: np.ndarray,
    count: np.ndarray,
    flicker: np.ndarray,
    ov_flags: np.ndarray,
) -> int | None:
    lib = runtime._load_kernel()
    if lib is None or changes <= 0:
        return None
    if count.ndim != 2:
        return None
    bh, bw = count.shape
    if (
        crop.shape != (bh, bw, 3)
        or prev.shape != (bh, bw, 3)
        or base.shape != (bh, bw, 3)
        or cur.shape != (bh, bw, 3)
        or ev_step.shape != (changes, bh, bw)
        or ev_col.shape != (changes, bh, bw, 3)
        or flicker.shape != (bh, bw)
        or ov_flags.shape != (bh, bw)
        or crop.dtype != np.uint8
        or prev.dtype != np.uint8
        or base.dtype != np.uint8
        or cur.dtype != np.uint8
        or ev_step.dtype != np.int32
        or ev_col.dtype != np.float32
        or count.dtype != np.int32
        or flicker.dtype != np.bool_
        or ov_flags.dtype != np.uint8
        or not (
            crop.flags.c_contiguous
            and prev.flags.c_contiguous
            and base.flags.c_contiguous
            and cur.flags.c_contiguous
            and cur.flags.writeable
            and ev_step.flags.c_contiguous
            and ev_step.flags.writeable
            and ev_col.flags.c_contiguous
            and ev_col.flags.writeable
            and count.flags.c_contiguous
            and count.flags.writeable
            and flicker.flags.c_contiguous
            and flicker.flags.writeable
            and ov_flags.flags.c_contiguous
            and ov_flags.flags.writeable
        )
    ):
        return None
    n = int(count.size)
    flk_u8 = flicker.view(np.uint8)
    return int(
        lib.dsff_dash_rpm_diff(
            int(k),
            n,
            int(changes),
            int(thresh),
            float(inv255),
            crop.ctypes.data_as(_C_U8_P),
            prev.ctypes.data_as(_C_U8_P),
            base.ctypes.data_as(_C_U8_P),
            cur.ctypes.data_as(_C_U8_P),
            ev_step.ctypes.data_as(_C_I32_P),
            ev_col.ctypes.data_as(_C_FLT_P),
            count.ctypes.data_as(_C_I32_P),
            flk_u8.ctypes.data_as(_C_U8_P),
            ov_flags.ctypes.data_as(_C_U8_P),
        )
    )


def _unpack_quad_tex(tex) -> tuple[np.ndarray | None, int, float, float, float, float] | None:
    if tex is None:
        return None, 0, 0.0, 0.0, 1.0, 1.0
    if isinstance(tex, tuple):
        _, img, (pu, pv, su, sv) = tex
        has_xf = 1
    else:
        img = tex
        pu, pv, su, sv = 0.0, 0.0, 1.0, 1.0
        has_xf = 0
    img_c = np.ascontiguousarray(img, dtype=np.float32)
    if img_c.ndim != 3 or img_c.shape[2] != 4:
        return None
    return img_c, has_xf, float(pu), float(pv), float(su), float(sv)


def dash_quad_layer_box(
    x0: int,
    x1: int,
    y0: int,
    y1: int,
    mat,
    t,
    ox: float,
    oy: float,
    scale: float,
    colour,
    op: float,
    tex,
    *,
    pres_w: float = 1280.0,
    pres_h: float = 720.0,
) -> tuple | None:
    """Exact C++ translation of `dash_scene.Canvas._quad_layer_box`: returns `('empty',)` or `(y0, x0, rgb, a)`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    col = np.array(colour, np.float32)
    op_a = np.float32(col[3] * op)
    if op_a == 0.0:
        return ("empty",)
    unpacked = _unpack_quad_tex(tex)
    if unpacked is None:
        return None
    img_c, has_xf, pu, pv, su, sv = unpacked
    img_p = img_c.ctypes.data_as(_C_FLT_P) if img_c is not None else ctypes.cast(0, _C_FLT_P)
    ih = int(img_c.shape[0]) if img_c is not None else 0
    iw = int(img_c.shape[1]) if img_c is not None else 0
    oy_c, ox_c, oh_c, ow_c, const_c = _C_I32(), _C_I32(), _C_I32(), _C_I32(), _C_I32()
    rgb_p, a_p = _C_VOID_P(), _C_VOID_P()
    try:
        rc = lib.dsff_dash_quad_layer_box(
            int(x0),
            int(x1),
            int(y0),
            int(y1),
            float(mat[0, 0]),
            float(mat[0, 1]),
            float(mat[1, 0]),
            float(mat[1, 1]),
            float(t[0]),
            float(t[1]),
            float(ox),
            float(oy),
            float(scale),
            float(pres_w),
            float(pres_h),
            float(col[0]),
            float(col[1]),
            float(col[2]),
            float(op_a),
            img_p,
            ih,
            iw,
            has_xf,
            pu,
            pv,
            su,
            sv,
            ctypes.byref(oy_c),
            ctypes.byref(ox_c),
            ctypes.byref(oh_c),
            ctypes.byref(ow_c),
            ctypes.byref(const_c),
            ctypes.byref(rgb_p),
            ctypes.byref(a_p),
        )
        if rc == 0:
            return ("empty",)
        if rc == -2:
            return None
        if rc < 0:
            raise MemoryError("dsff_dash_quad_layer_box allocation failed")
        h, w = int(oh_c.value), int(ow_c.value)
        if const_c.value:
            rgb = np.broadcast_to(col[:3] * op_a, (h, w, 3))
            alpha = np.broadcast_to(op_a, (h, w))
        else:
            rgb = np.empty((h, w, 3), dtype=np.float32)
            alpha = np.empty((h, w), dtype=np.float32)
            if h * w > 0:
                ctypes.memmove(rgb.ctypes.data, rgb_p.value or 0, rgb.nbytes)
                ctypes.memmove(alpha.ctypes.data, a_p.value or 0, alpha.nbytes)
    finally:
        if rgb_p.value:
            lib.dsff_accel_free(rgb_p.value)
        if a_p.value:
            lib.dsff_accel_free(a_p.value)
    return int(oy_c.value), int(ox_c.value), rgb, alpha


def dash_tjunction_hits(
    edges: np.ndarray,
    xs: np.ndarray,
    ys: np.ndarray,
    orig_ids: np.ndarray,
    y_index: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Batch C++ translation of `digital_dash._edge_tjunction_hits`: returns `(offsets, hit_x, hit_y)`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    e_c = np.ascontiguousarray(edges, dtype=np.float64).reshape(-1, 4)
    xs_c = np.ascontiguousarray(xs, dtype=np.float64).ravel()
    ys_c = np.ascontiguousarray(ys, dtype=np.float64).ravel()
    oid_c = np.ascontiguousarray(orig_ids, dtype=np.int32).ravel()
    n_edges = len(e_c)
    n_pts = len(xs_c)
    if len(ys_c) != n_pts or len(oid_c) != n_pts:
        return None
    if y_index is not None:
        ys_y_c = np.ascontiguousarray(y_index[0], dtype=np.float64).ravel()
        xs_y_c = np.ascontiguousarray(y_index[1], dtype=np.float64).ravel()
        oy_c = np.ascontiguousarray(y_index[2], dtype=np.int32).ravel()
        if len(ys_y_c) != n_pts or len(xs_y_c) != n_pts or len(oy_c) != n_pts:
            return None
        ys_y_p = ys_y_c.ctypes.data_as(_C_DBL_P) if n_pts else ctypes.cast(0, _C_DBL_P)
        xs_y_p = xs_y_c.ctypes.data_as(_C_DBL_P) if n_pts else ctypes.cast(0, _C_DBL_P)
        oy_p = oy_c.ctypes.data_as(_C_I32_P) if n_pts else ctypes.cast(0, _C_I32_P)
    else:
        ys_y_p = ctypes.cast(0, _C_DBL_P)
        xs_y_p = ctypes.cast(0, _C_DBL_P)
        oy_p = ctypes.cast(0, _C_I32_P)
    offsets = np.empty(n_edges + 1, dtype=np.int64)
    hx_p, hy_p = _C_VOID_P(), _C_VOID_P()
    e_p = e_c.ctypes.data_as(_C_DBL_P) if n_edges else ctypes.cast(0, _C_DBL_P)
    xs_p = xs_c.ctypes.data_as(_C_DBL_P) if n_pts else ctypes.cast(0, _C_DBL_P)
    ys_p = ys_c.ctypes.data_as(_C_DBL_P) if n_pts else ctypes.cast(0, _C_DBL_P)
    oid_p = oid_c.ctypes.data_as(_C_I32_P) if n_pts else ctypes.cast(0, _C_I32_P)
    try:
        total = lib.dsff_dash_tjunction_hits(
            e_p,
            n_edges,
            xs_p,
            ys_p,
            oid_p,
            ys_y_p,
            xs_y_p,
            oy_p,
            n_pts,
            offsets.ctypes.data_as(_C_I64_P),
            ctypes.byref(hx_p),
            ctypes.byref(hy_p),
        )
        if total == -2:
            return None
        if total < 0:
            raise MemoryError("dsff_dash_tjunction_hits allocation failed")
        hit_x = runtime._take_array(hx_p.value or 0, total, np.float64)
        hit_y = runtime._take_array(hy_p.value or 0, total, np.float64)
    finally:
        if hx_p.value:
            lib.dsff_accel_free(hx_p.value)
        if hy_p.value:
            lib.dsff_accel_free(hy_p.value)
    return offsets, hit_x, hit_y


def dash_edram_to_srgb_u8(src: np.ndarray, lut: np.ndarray, dst: np.ndarray | None = None) -> np.ndarray | None:
    """Exact C++ replacement for `dash_scene.edram_to_srgb_u8` (supports strided 3D RGB slices)."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    lut_c = (
        lut
        if (lut.dtype == np.uint8 and lut.flags.c_contiguous and lut.ndim == 1)
        else np.ascontiguousarray(lut, dtype=np.uint8).ravel()
    )
    if (
        src.dtype == np.float32
        and src.ndim == 3
        and src.strides[2] == 4
        and src.strides[1] == src.shape[2] * 4
        and src.strides[0] >= src.shape[1] * src.shape[2] * 4
        and src.strides[0] % 4 == 0
    ):
        h = int(src.shape[0])
        row_elems = int(src.shape[1] * src.shape[2])
        src_row_stride = int(src.strides[0] // 4)
        if (
            dst is not None
            and dst.dtype == np.uint8
            and dst.shape == src.shape
            and dst.flags.writeable
            and dst.strides[2] == 1
            and dst.strides[1] == dst.shape[2]
            and dst.strides[0] >= row_elems
        ):
            out = dst
            dst_row_stride = int(dst.strides[0])
        else:
            out = np.empty(src.shape, dtype=np.uint8)
            dst_row_stride = row_elems
        rc = lib.dsff_dash_edram_to_srgb_u8(
            src.ctypes.data_as(_C_FLT_P),
            src_row_stride,
            h,
            row_elems,
            lut_c.ctypes.data_as(_C_U8_P),
            int(lut_c.size),
            out.ctypes.data_as(_C_U8_P),
            dst_row_stride,
        )
        if rc != 0:
            return None
        if dst is not None and out is not dst:
            dst[:] = out
            return dst
        return out
    src_c = src if (src.dtype == np.float32 and src.flags.c_contiguous) else np.ascontiguousarray(src, dtype=np.float32)
    out = (
        dst
        if (dst is not None and dst.dtype == np.uint8 and dst.shape == src_c.shape and dst.flags["C_CONTIGUOUS"])
        else np.empty(src_c.shape, dtype=np.uint8)
    )
    rc = lib.dsff_dash_edram_to_srgb_u8(
        src_c.ctypes.data_as(_C_FLT_P),
        int(src_c.size),
        1,
        int(src_c.size),
        lut_c.ctypes.data_as(_C_U8_P),
        int(lut_c.size),
        out.ctypes.data_as(_C_U8_P),
        int(src_c.size),
    )
    if rc != 0:
        return None
    if dst is not None and out is not dst:
        dst[:] = out
        return dst
    return out


def dash_downsample_2x2(buf: np.ndarray, rows: int, w: int) -> np.ndarray | None:
    """Exact C++ 2x2 float32 box downsample matching `dash_scene._downsample_canvas` (ss=2)."""
    lib = runtime._load_kernel()
    if lib is None or buf.dtype != np.float32 or rows < 0 or w < 0:
        return None
    if buf.ndim == 3:
        ch = int(buf.shape[2])
        if buf.strides[2] != 4 or buf.strides[1] != ch * 4 or buf.strides[0] % (ch * 4) != 0:
            return None
        stride_px = int(buf.strides[0] // (ch * 4))
        out = np.empty((rows, w, ch), dtype=np.float32)
    elif buf.ndim == 2:
        ch = 1
        if buf.strides[1] != 4 or buf.strides[0] % 4 != 0:
            return None
        stride_px = int(buf.strides[0] // 4)
        out = np.empty((rows, w), dtype=np.float32)
    else:
        return None
    if rows == 0 or w == 0:
        return out
    rc = lib.dsff_dash_downsample_2x2(
        buf.ctypes.data_as(_C_FLT_P),
        stride_px,
        int(rows),
        int(w),
        ch,
        out.ctypes.data_as(_C_FLT_P),
    )
    return out if rc == 0 else None
