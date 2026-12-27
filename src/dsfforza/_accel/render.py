"""Car rendering and z-buffer kernels."""

from __future__ import annotations

import ctypes

import numpy as np

from . import runtime
from .abi import _C_DBL_P, _C_FLT_P, _C_I32_P, _C_I64_P, _C_U8_P, _C_VOID_P


def car_render_fragments(
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    width: int,
    height: int,
    *,
    top_left: bool = False,
):
    """Rasterize screen triangles `(T, 3)` into `(k, w, t)` fragments, with optional D3D9 top-left rule."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    sx_c = np.ascontiguousarray(sx, dtype=np.float64).reshape(-1, 3)
    sy_c = np.ascontiguousarray(sy, dtype=np.float64).reshape(-1, 3)
    sw_c = np.ascontiguousarray(sw, dtype=np.float64).reshape(-1, 3)
    kp, wp, tp = _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    try:
        total = lib.dsff_car_render_fragments_v2(
            sx_c.ctypes.data_as(_C_DBL_P),
            sy_c.ctypes.data_as(_C_DBL_P),
            sw_c.ctypes.data_as(_C_DBL_P),
            len(sx_c),
            int(width),
            int(height),
            1 if top_left else 0,
            ctypes.byref(kp),
            ctypes.byref(wp),
            ctypes.byref(tp),
        )
        if total < 0:
            raise MemoryError("dsff_car_render_fragments_v2 allocation failed")
        k = runtime._take_array(kp.value or 0, total, np.int64)
        w = runtime._take_array(wp.value or 0, total, np.float32)
        t = runtime._take_array(tp.value or 0, total, np.int64)
    finally:
        for p in (kp, wp, tp):
            if p.value:
                lib.dsff_accel_free(p.value)
    return k, w, t


def car_render_opaque(
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    tri_ids: np.ndarray,
    back: np.ndarray,
    width: int,
    height: int,
    back_bias: float,
    depth: np.ndarray,
    tri: np.ndarray,
    bias_ctx=None,
    int_bias: tuple[float, float] = (0.0, 0.0),
    lens_bias: float = 0.0,
) -> bool:
    lib = runtime._load_kernel()
    if lib is None or width <= 0 or height <= 0:
        return False
    size = int(width) * int(height)
    if not depth.flags.c_contiguous or not depth.flags.writeable or depth.dtype != np.float32 or depth.size != size:
        return False
    if not tri.flags.c_contiguous or not tri.flags.writeable or tri.dtype != np.int64 or tri.size != size:
        return False
    sx_c = np.ascontiguousarray(sx, dtype=np.float64).reshape(-1, 3)
    sy_c = np.ascontiguousarray(sy, dtype=np.float64).reshape(-1, 3)
    sw_c = np.ascontiguousarray(sw, dtype=np.float64).reshape(-1, 3)
    ids_c = np.ascontiguousarray(tri_ids, dtype=np.int64).ravel()
    back_c = np.ascontiguousarray(back, dtype=np.uint8).ravel()
    if bias_ctx is not None:
        gw_c = np.ascontiguousarray(bias_ctx[0], dtype=np.float32).ravel()
        lw_c = np.ascontiguousarray(bias_ctx[1], dtype=np.float32).ravel()
        bl_c = np.ascontiguousarray(bias_ctx[2], dtype=np.uint8).ravel()
        gw_p = gw_c.ctypes.data_as(_C_FLT_P)
        lw_p = lw_c.ctypes.data_as(_C_FLT_P)
        bl_p = bl_c.ctypes.data_as(_C_U8_P)
    else:
        gw_p = ctypes.cast(0, _C_FLT_P)
        lw_p = ctypes.cast(0, _C_FLT_P)
        bl_p = ctypes.cast(0, _C_U8_P)
    lib.dsff_car_render_opaque(
        sx_c.ctypes.data_as(_C_DBL_P),
        sy_c.ctypes.data_as(_C_DBL_P),
        sw_c.ctypes.data_as(_C_DBL_P),
        ids_c.ctypes.data_as(_C_I64_P),
        len(ids_c),
        back_c.ctypes.data_as(_C_U8_P),
        int(width),
        int(height),
        float(back_bias),
        depth.ctypes.data_as(_C_FLT_P),
        tri.ctypes.data_as(_C_I64_P),
        gw_p,
        lw_p,
        bl_p,
        float(int_bias[0]),
        float(int_bias[1]),
        float(lens_bias),
    )
    return True


def car_render_project(
    pos: np.ndarray,
    nrm: np.ndarray,
    eye: np.ndarray,
    fwd: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    width: int,
    height: int,
    focal: float,
):
    lib = runtime._load_kernel()
    if lib is None or pos.dtype != np.float32 or nrm.dtype != np.float32:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float32).reshape(-1, 3, 3)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float32).reshape(-1, 3, 3)
    eye_c = np.ascontiguousarray(eye, dtype=np.float64).ravel()
    fwd_c = np.ascontiguousarray(fwd, dtype=np.float64).ravel()
    right_c = np.ascontiguousarray(right, dtype=np.float64).ravel()
    up_c = np.ascontiguousarray(up, dtype=np.float64).ravel()
    nt = len(pos_c)
    sx = np.empty((nt, 3), dtype=np.float64)
    sy = np.empty((nt, 3), dtype=np.float64)
    sw = np.empty((nt, 3), dtype=np.float64)
    ok = np.empty(nt, dtype=np.uint8)
    back = np.empty(nt, dtype=np.uint8)
    lib.dsff_car_render_project(
        pos_c.ctypes.data_as(_C_FLT_P),
        nrm_c.ctypes.data_as(_C_FLT_P),
        nt,
        eye_c.ctypes.data_as(_C_DBL_P),
        fwd_c.ctypes.data_as(_C_DBL_P),
        right_c.ctypes.data_as(_C_DBL_P),
        up_c.ctypes.data_as(_C_DBL_P),
        int(width),
        int(height),
        float(focal),
        sx.ctypes.data_as(_C_DBL_P),
        sy.ctypes.data_as(_C_DBL_P),
        sw.ctypes.data_as(_C_DBL_P),
        ok.ctypes.data_as(_C_U8_P),
        back.ctypes.data_as(_C_U8_P),
    )
    return sx, sy, sw, ok.view(np.bool_), back.view(np.bool_)


def car_render_surface(
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    nrm: np.ndarray,
    uv: np.ndarray,
    ao: np.ndarray,
    k: np.ndarray,
    tri: np.ndarray,
    fwd: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    width: int,
    height: int,
    focal: float,
):
    lib = runtime._load_kernel()
    if lib is None or nrm.dtype != np.float32 or uv.dtype != np.float32 or ao.dtype != np.float32:
        return None
    sx_c = np.ascontiguousarray(sx, dtype=np.float64).reshape(-1, 3)
    sy_c = np.ascontiguousarray(sy, dtype=np.float64).reshape(-1, 3)
    sw_c = np.ascontiguousarray(sw, dtype=np.float64).reshape(-1, 3)
    nrm_c = np.ascontiguousarray(nrm, dtype=np.float32).reshape(-1, 3, 3)
    uv_c = np.ascontiguousarray(uv, dtype=np.float32).reshape(-1, 3, 2)
    ao_c = np.ascontiguousarray(ao, dtype=np.float32).reshape(-1, 3)
    k_c = np.ascontiguousarray(k, dtype=np.int64).ravel()
    tri_c = np.ascontiguousarray(tri, dtype=np.int64).ravel()
    fwd_c = np.ascontiguousarray(fwd, dtype=np.float64).ravel()
    right_c = np.ascontiguousarray(right, dtype=np.float64).ravel()
    up_c = np.ascontiguousarray(up, dtype=np.float64).ravel()
    n = len(k_c)
    n_out = np.empty((n, 3), dtype=np.float64)
    uv_out = np.empty((n, 2), dtype=np.float64)
    ao_out = np.empty(n, dtype=np.float64)
    ray_out = np.empty((n, 3), dtype=np.float64)
    lib.dsff_car_render_surface(
        sx_c.ctypes.data_as(_C_DBL_P),
        sy_c.ctypes.data_as(_C_DBL_P),
        sw_c.ctypes.data_as(_C_DBL_P),
        nrm_c.ctypes.data_as(_C_FLT_P),
        uv_c.ctypes.data_as(_C_FLT_P),
        ao_c.ctypes.data_as(_C_FLT_P),
        k_c.ctypes.data_as(_C_I64_P),
        tri_c.ctypes.data_as(_C_I64_P),
        n,
        fwd_c.ctypes.data_as(_C_DBL_P),
        right_c.ctypes.data_as(_C_DBL_P),
        up_c.ctypes.data_as(_C_DBL_P),
        int(width),
        int(height),
        float(focal),
        n_out.ctypes.data_as(_C_DBL_P),
        uv_out.ctypes.data_as(_C_DBL_P),
        ao_out.ctypes.data_as(_C_DBL_P),
        ray_out.ctypes.data_as(_C_DBL_P),
    )
    return n_out, uv_out, ao_out, ray_out


def car_render_shadow(
    k: np.ndarray,
    eye: np.ndarray,
    fwd: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    width: int,
    height: int,
    focal: float,
    ground: float,
    cx: float,
    cz: float,
    hx: float,
    hz: float,
    soft: float,
    shadow_alpha: float,
) -> np.ndarray | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    k_c = np.ascontiguousarray(k, dtype=np.int64).ravel()
    eye_c = np.ascontiguousarray(eye, dtype=np.float64).ravel()
    fwd_c = np.ascontiguousarray(fwd, dtype=np.float64).ravel()
    right_c = np.ascontiguousarray(right, dtype=np.float64).ravel()
    up_c = np.ascontiguousarray(up, dtype=np.float64).ravel()
    out = np.empty(len(k_c), dtype=np.float64)
    lib.dsff_car_render_shadow(
        k_c.ctypes.data_as(_C_I64_P),
        len(k_c),
        eye_c.ctypes.data_as(_C_DBL_P),
        fwd_c.ctypes.data_as(_C_DBL_P),
        right_c.ctypes.data_as(_C_DBL_P),
        up_c.ctypes.data_as(_C_DBL_P),
        int(width),
        int(height),
        float(focal),
        float(ground),
        float(cx),
        float(cz),
        float(hx),
        float(hz),
        float(soft),
        float(shadow_alpha),
        out.ctypes.data_as(_C_DBL_P),
    )
    return out


def _pack_alpha_cut_textures(alpha_textures) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Pack per-material alpha-cutout masks (None if not alpha-tested) into flat C arrays."""
    n_mats = len(alpha_textures)
    offs = np.full(n_mats, -1, dtype=np.int64)
    ws = np.zeros(n_mats, dtype=np.int32)
    hs = np.zeros(n_mats, dtype=np.int32)
    chunks: list[np.ndarray] = []
    cursor = 0
    for idx, tex in enumerate(alpha_textures):
        if tex is None:
            continue
        arr = np.asarray(tex)
        if arr.ndim == 3 and arr.shape[2] >= 4:
            thresh = 128 if arr.dtype == np.uint8 else 0.5
            mask = np.ascontiguousarray(arr[:, :, 3] < thresh, dtype=np.uint8)
        elif arr.ndim == 2:
            mask = np.ascontiguousarray(arr != 0, dtype=np.uint8)
        else:
            continue
        h, w = mask.shape
        if h <= 0 or w <= 0:
            continue
        offs[idx] = cursor
        ws[idx] = w
        hs[idx] = h
        chunks.append(mask.ravel())
        cursor += h * w
    packed = np.concatenate(chunks) if chunks else np.zeros(1, dtype=np.uint8)
    return offs, ws, hs, packed


def car_render_opaque_alpha(
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    tri_ids: np.ndarray,
    back: np.ndarray,
    width: int,
    height: int,
    back_bias: float,
    depth: np.ndarray,
    tri: np.ndarray,
    uv: np.ndarray,
    mat: np.ndarray,
    alpha_textures,
    *,
    bias_ctx=None,
    int_bias: tuple[float, float] = (0.0, 0.0),
    lens_bias: float = 0.0,
) -> bool:
    """Rasterize opaque triangles including optional alpha-cutout texture sampling (`_alpha_cut`).

    `alpha_textures` is a sequence indexed by material ID: `None` for opaque materials, or a
    `(H, W, 4)` float32 RGBA texture (drops where `alpha < 0.5`) or `(H, W)` bool/uint8 drop mask.
    """
    lib = runtime._load_kernel()
    if lib is None or width <= 0 or height <= 0:
        return False
    size = int(width) * int(height)
    if not depth.flags.c_contiguous or not depth.flags.writeable or depth.dtype != np.float32 or depth.size != size:
        return False
    if not tri.flags.c_contiguous or not tri.flags.writeable or tri.dtype != np.int64 or tri.size != size:
        return False
    sx_c = np.ascontiguousarray(sx, dtype=np.float64).reshape(-1, 3)
    sy_c = np.ascontiguousarray(sy, dtype=np.float64).reshape(-1, 3)
    sw_c = np.ascontiguousarray(sw, dtype=np.float64).reshape(-1, 3)
    ids_c = np.ascontiguousarray(tri_ids, dtype=np.int64).ravel()
    back_c = np.ascontiguousarray(back, dtype=np.uint8).ravel()
    uv_c = np.ascontiguousarray(uv, dtype=np.float32).reshape(-1, 3, 2)
    mat_c = np.ascontiguousarray(mat, dtype=np.int32).ravel()
    offs, ws, hs, tex_cut = _pack_alpha_cut_textures(alpha_textures)
    if bias_ctx is not None:
        gw_c = np.ascontiguousarray(bias_ctx[0], dtype=np.float32).ravel()
        lw_c = np.ascontiguousarray(bias_ctx[1], dtype=np.float32).ravel()
        bl_c = np.ascontiguousarray(bias_ctx[2], dtype=np.uint8).ravel()
        gw_p, lw_p, bl_p = gw_c.ctypes.data_as(_C_FLT_P), lw_c.ctypes.data_as(_C_FLT_P), bl_c.ctypes.data_as(_C_U8_P)
    else:
        gw_p, lw_p, bl_p = ctypes.cast(0, _C_FLT_P), ctypes.cast(0, _C_FLT_P), ctypes.cast(0, _C_U8_P)
    lib.dsff_car_render_opaque_alpha(
        sx_c.ctypes.data_as(_C_DBL_P),
        sy_c.ctypes.data_as(_C_DBL_P),
        sw_c.ctypes.data_as(_C_DBL_P),
        ids_c.ctypes.data_as(_C_I64_P),
        len(ids_c),
        back_c.ctypes.data_as(_C_U8_P),
        int(width),
        int(height),
        float(back_bias),
        depth.ctypes.data_as(_C_FLT_P),
        tri.ctypes.data_as(_C_I64_P),
        gw_p,
        lw_p,
        bl_p,
        float(int_bias[0]),
        float(int_bias[1]),
        float(lens_bias),
        uv_c.ctypes.data_as(_C_FLT_P),
        mat_c.ctypes.data_as(_C_I32_P),
        offs.ctypes.data_as(_C_I64_P),
        ws.ctypes.data_as(_C_I32_P),
        hs.ctypes.data_as(_C_I32_P),
        len(offs),
        tex_cut.ctypes.data_as(_C_U8_P),
    )
    return True


def car_render_coverage(
    pos: np.ndarray,
    eye: np.ndarray,
    fwd: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    width: int,
    height: int,
    focal: float,
) -> np.ndarray | None:
    """Fused projection + occupancy raster returning `(height, width)` bool mask (`car_render.coverage`)."""
    lib = runtime._load_kernel()
    if lib is None or width <= 0 or height <= 0:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float32)
    if pos_c.ndim != 3 or pos_c.shape[1:] != (3, 3):
        return None
    eye_c = np.ascontiguousarray(eye, dtype=np.float64).ravel()
    fwd_c = np.ascontiguousarray(fwd, dtype=np.float64).ravel()
    right_c = np.ascontiguousarray(right, dtype=np.float64).ravel()
    up_c = np.ascontiguousarray(up, dtype=np.float64).ravel()
    if eye_c.size != 3 or fwd_c.size != 3 or right_c.size != 3 or up_c.size != 3:
        return None
    mask = np.empty((int(height), int(width)), dtype=np.uint8)
    pos_p = pos_c.ctypes.data_as(_C_FLT_P) if len(pos_c) else ctypes.cast(0, _C_FLT_P)
    rc = lib.dsff_car_render_coverage(
        pos_p,
        len(pos_c),
        eye_c.ctypes.data_as(_C_DBL_P),
        fwd_c.ctypes.data_as(_C_DBL_P),
        right_c.ctypes.data_as(_C_DBL_P),
        up_c.ctypes.data_as(_C_DBL_P),
        int(width),
        int(height),
        float(focal),
        mask.ctypes.data_as(_C_U8_P),
    )
    return mask.view(bool) if rc == 0 else None


def zbuffer_fragments(
    pos: np.ndarray,
    uvs: np.ndarray,
    x0: float,
    y0: float,
    width: int,
    height: int,
    *,
    cull_sign: int = 0,
    step_x: float = 0.005,
    step_y: float = 0.005,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Exact C++ translation of `dsf_materials._zbuffer_fragments`: returns `(sample_idx, z, u, v)`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float64)
    uvs_c = np.ascontiguousarray(uvs, dtype=np.float64)
    if pos_c.ndim != 3 or pos_c.shape[1:] != (3, 3) or uvs_c.ndim != 3 or uvs_c.shape != (len(pos_c), 3, 2):
        return None
    sp, zp, up, vp = _C_VOID_P(), _C_VOID_P(), _C_VOID_P(), _C_VOID_P()
    pos_p = pos_c.ctypes.data_as(_C_DBL_P) if len(pos_c) else ctypes.cast(0, _C_DBL_P)
    uvs_p = uvs_c.ctypes.data_as(_C_DBL_P) if len(uvs_c) else ctypes.cast(0, _C_DBL_P)
    try:
        total = lib.dsff_zbuffer_fragments(
            pos_p,
            uvs_p,
            len(pos_c),
            float(x0),
            float(y0),
            int(width),
            int(height),
            int(cull_sign),
            float(step_x),
            float(step_y),
            ctypes.byref(sp),
            ctypes.byref(zp),
            ctypes.byref(up),
            ctypes.byref(vp),
        )
        if total == -2:
            return None
        if total < 0:
            raise MemoryError("dsff_zbuffer_fragments allocation failed")
        s_arr = runtime._take_array(sp.value or 0, total, np.int64)
        z_arr = runtime._take_array(zp.value or 0, total, np.float64)
        u_arr = runtime._take_array(up.value or 0, total, np.float64)
        v_arr = runtime._take_array(vp.value or 0, total, np.float64)
    finally:
        for p in (sp, zp, up, vp):
            if p.value:
                lib.dsff_accel_free(p.value)
    return s_arr, z_arr, u_arr, v_arr


def car_render_shade_studio(
    nn: np.ndarray,
    uv: np.ndarray,
    occ_1d: np.ndarray,
    rr: np.ndarray,
    ao_1d: np.ndarray | None,
    light: np.ndarray,
    sh,
    lighting,
    mat_mode: int,
    base_col: np.ndarray,
    paint,
    tex_u8: np.ndarray | None,
    u8_srgb_lin: np.ndarray,
    u8_f32: np.ndarray,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Exact C++ studio shader matching `car_render._shade_studio`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    nn_c = np.ascontiguousarray(nn, dtype=np.float64)
    rr_c = np.ascontiguousarray(rr, dtype=np.float64)
    occ_c = np.ascontiguousarray(occ_1d, dtype=np.float32).ravel()
    light_c = np.ascontiguousarray(light, dtype=np.float64).ravel()
    base_c = np.ascontiguousarray(base_col, dtype=np.float32).ravel()
    n = int(nn_c.shape[0])
    if nn_c.shape != (n, 3) or rr_c.shape != (n, 3) or len(occ_c) != n or len(light_c) != 3 or len(base_c) != 3:
        return None
    out_rgb = np.empty((n, 3), dtype=np.float32)
    out_f = np.empty(n, dtype=np.float32)
    if n == 0:
        return out_rgb, out_f
    if ao_1d is not None and lighting.ao_direct:
        ao_c = np.ascontiguousarray(ao_1d, dtype=np.float64).ravel()
        if len(ao_c) != n:
            return None
        ao_p = ao_c.ctypes.data_as(_C_DBL_P)
    else:
        ao_p = ctypes.cast(0, _C_DBL_P)
    if tex_u8 is not None:
        if tex_u8.dtype != np.uint8 or tex_u8.ndim != 3 or tex_u8.shape[2] != 4:
            return None
        uv_c = np.ascontiguousarray(uv, dtype=np.float64)
        if uv_c.shape != (n, 2):
            return None
        tex_c = np.ascontiguousarray(tex_u8, dtype=np.uint8)
        srgb_c = np.ascontiguousarray(u8_srgb_lin, dtype=np.float32)
        f32_c = np.ascontiguousarray(u8_f32, dtype=np.float32)
        uv_p = uv_c.ctypes.data_as(_C_DBL_P)
        tex_p = tex_c.ctypes.data_as(_C_U8_P)
        th, tw = int(tex_c.shape[0]), int(tex_c.shape[1])
        srgb_p = srgb_c.ctypes.data_as(_C_FLT_P)
        f32_p = f32_c.ctypes.data_as(_C_FLT_P)
    else:
        uv_p = ctypes.cast(0, _C_DBL_P)
        tex_p = ctypes.cast(0, _C_U8_P)
        th, tw = 0, 0
        srgb_p = ctypes.cast(0, _C_FLT_P)
        f32_p = ctypes.cast(0, _C_FLT_P)
    if paint is not None:
        c2_c = np.asarray(paint.c2, dtype=np.float32)
        c3_c = np.asarray(paint.c3, dtype=np.float32)
        has_paint = 1
        c2_p = c2_c.ctypes.data_as(_C_FLT_P)
        c3_p = c3_c.ctypes.data_as(_C_FLT_P)
        p_pow = float(paint.power)
        p_bias = float(paint.bias)
    else:
        has_paint = 0
        c2_p = ctypes.cast(0, _C_FLT_P)
        c3_p = ctypes.cast(0, _C_FLT_P)
        p_pow = 1.0
        p_bias = 0.0
    spec_scale = float(lighting.key if lighting.spec is None else lighting.spec)
    rc = lib.dsff_car_render_shade_studio(
        nn_c.ctypes.data_as(_C_DBL_P),
        uv_p,
        occ_c.ctypes.data_as(_C_FLT_P),
        rr_c.ctypes.data_as(_C_DBL_P),
        ao_p,
        n,
        light_c.ctypes.data_as(_C_DBL_P),
        float(sh.diffuse),
        float(sh.f0),
        float(sh.reflect),
        float(sh.gloss),
        float(sh.highlight),
        float(sh.power),
        float(lighting.env),
        float(lighting.ambient),
        float(lighting.key),
        spec_scale,
        float(lighting.ground),
        1 if (lighting.ao_direct and ao_1d is not None) else 0,
        int(mat_mode),
        base_c.ctypes.data_as(_C_FLT_P),
        has_paint,
        c2_p,
        c3_p,
        p_pow,
        p_bias,
        tex_p,
        th,
        tw,
        srgb_p,
        f32_p,
        out_rgb.ctypes.data_as(_C_FLT_P),
        out_f.ctypes.data_as(_C_FLT_P),
    )
    return (out_rgb, out_f) if rc == 0 else None


def car_render_to_rgba(
    colour: np.ndarray,
    alpha: np.ndarray,
    width: int,
    height: int,
    tint: tuple[float, float, float],
    gamma: float,
    exposure_mul: float,
    *,
    use_tint_gamma: bool,
    active: np.ndarray | None = None,
) -> np.ndarray | None:
    """Fused display + sRGB + uint8 conversion matching `car_render.to_rgba` (exposure is None)."""
    lib = runtime._load_track4()
    if lib is None:
        return None
    col_c = np.ascontiguousarray(colour, dtype=np.float32)
    alp_c = np.ascontiguousarray(alpha, dtype=np.float32).ravel()
    size = int(width) * int(height)
    if col_c.shape != (size, 3) or alp_c.shape != (size,):
        return None
    if active is not None:
        act_c = np.ascontiguousarray(active, dtype=np.int64).ravel()
        if act_c.size == 0:
            return np.zeros((int(height), int(width), 4), dtype=np.uint8)
        act_p = act_c.ctypes.data_as(_C_I64_P)
        n_act = int(act_c.size)
    else:
        act_c = None
        act_p = ctypes.cast(0, _C_I64_P)
        n_act = 0
    out = np.empty((int(height), int(width), 4), dtype=np.uint8)
    rc = lib.dsff_car_render_to_rgba(
        col_c.ctypes.data_as(_C_FLT_P),
        alp_c.ctypes.data_as(_C_FLT_P),
        act_p,
        n_act,
        size,
        float(tint[0]),
        float(tint[1]),
        float(tint[2]),
        float(gamma),
        float(exposure_mul),
        1 if use_tint_gamma else 0,
        out.ctypes.data_as(_C_U8_P),
    )
    return out if rc == 0 else None
