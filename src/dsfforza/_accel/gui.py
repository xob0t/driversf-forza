"""Garage backdrops, glyphs, silhouettes, emblems and image resizing."""

from __future__ import annotations

import ctypes

import numpy as np

from . import runtime
from .abi import _C_DBL, _C_DBL_P, _C_FLT_P, _C_I32, _C_I32_P, _C_I64_P, _C_U8_P


def harmonic_fill(padded: np.ndarray, known: np.ndarray, max_iters: int, omega: float, tol: float) -> bool:
    lib = runtime._load_kernel()
    if lib is None:
        return False
    if padded.dtype != np.float64 or not padded.flags.c_contiguous:
        return False
    h, w = known.shape
    if padded.shape != (h + 2, w + 2, 3):
        return False
    known_c = np.ascontiguousarray(known, dtype=np.uint8)
    rc = lib.dsff_harmonic_fill(
        padded.ctypes.data_as(_C_DBL_P),
        known_c.ctypes.data_as(_C_U8_P),
        int(h),
        int(w),
        int(max_iters),
        float(omega),
        float(tol),
    )
    return rc == 0


def backdrop_median(
    pictures: np.ndarray,
    masks: np.ndarray,
    panel: tuple[int, int, int, int],
    min_obs: int,
) -> tuple[np.ndarray, np.ndarray] | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    n, h, w, ch = pictures.shape
    if ch != 4 or masks.shape != (n, h, w):
        return None
    x0, y0, x1, y1 = panel
    if x0 < 0 or y0 < 0 or x1 < x0 or y1 < y0 or x1 > w or y1 > h or min_obs < 1:
        return None
    pics_c = np.ascontiguousarray(pictures, dtype=np.uint8)
    masks_c = np.ascontiguousarray(masks, dtype=np.uint8)
    med = np.empty((y1 - y0, x1 - x0, 3), dtype=np.uint8)
    cov = np.empty((y1 - y0, x1 - x0), dtype=np.uint8)
    rc = lib.dsff_backdrop_median(
        pics_c.ctypes.data_as(_C_U8_P),
        masks_c.ctypes.data_as(_C_U8_P),
        int(n),
        int(h),
        int(w),
        int(x0),
        int(y0),
        int(x1),
        int(y1),
        int(min_obs),
        med.ctypes.data_as(_C_U8_P),
        cov.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return med, cov


def match_glyph(
    picture: np.ndarray,
    glyph: np.ndarray,
    region: tuple[int, int, int, int],
) -> tuple[float, int, int] | None:
    lib = runtime._load_kernel()
    if lib is None:
        return None
    if picture.ndim != 3 or picture.shape[2] != 4 or glyph.ndim != 3 or glyph.shape[2] != 4:
        return None
    pic_h, pic_w = picture.shape[:2]
    gh, gw = glyph.shape[:2]
    x0, y0, x1, y1 = region
    pic_c = np.ascontiguousarray(picture, dtype=np.uint8)
    gl_c = np.ascontiguousarray(glyph, dtype=np.uint8)
    err = _C_DBL(0.0)
    mx = _C_I32(0)
    my = _C_I32(0)
    rc = lib.dsff_match_glyph(
        pic_c.ctypes.data_as(_C_U8_P),
        int(pic_h),
        int(pic_w),
        gl_c.ctypes.data_as(_C_U8_P),
        int(gh),
        int(gw),
        int(x0),
        int(y0),
        int(x1),
        int(y1),
        ctypes.byref(err),
        ctypes.byref(mx),
        ctypes.byref(my),
    )
    if rc != 0:
        return None
    return float(err.value), int(mx.value), int(my.value)


def cov_iou_grid(
    cov: np.ndarray,
    obs_valid: np.ndarray,
    obs_car_valid: np.ndarray,
    b_sum: int,
    tx1s: np.ndarray,
    ty1s: np.ndarray,
    heights: np.ndarray,
) -> np.ndarray | None:
    """Batch IoU scores for candidate `(tx1, ty1, height)` placements (`gui_assets._cov_iou_scorer`)."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    cov_c = np.ascontiguousarray(cov, dtype=np.uint8)
    valid_c = np.ascontiguousarray(obs_valid, dtype=np.uint8)
    car_c = np.ascontiguousarray(obs_car_valid, dtype=np.uint8)
    if cov_c.ndim != 2 or valid_c.ndim != 2 or car_c.shape != valid_c.shape:
        return None
    tx_c = np.ascontiguousarray(tx1s, dtype=np.int32).ravel()
    ty_c = np.ascontiguousarray(ty1s, dtype=np.int32).ravel()
    h_c = np.ascontiguousarray(heights, dtype=np.int32).ravel()
    n_cands = len(tx_c)
    if len(ty_c) != n_cands or len(h_c) != n_cands:
        return None
    scores = np.empty(n_cands, dtype=np.float64)
    if n_cands == 0:
        return scores
    rc = lib.dsff_cov_iou_grid(
        cov_c.ctypes.data_as(_C_U8_P),
        int(cov_c.shape[0]),
        int(cov_c.shape[1]),
        valid_c.ctypes.data_as(_C_U8_P),
        car_c.ctypes.data_as(_C_U8_P),
        int(valid_c.shape[0]),
        int(valid_c.shape[1]),
        int(b_sum),
        tx_c.ctypes.data_as(_C_I32_P),
        ty_c.ctypes.data_as(_C_I32_P),
        h_c.ctypes.data_as(_C_I32_P),
        n_cands,
        scores.ctypes.data_as(_C_DBL_P),
    )
    return scores if rc == 0 else None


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


def refine_box(
    cov: np.ndarray,
    box: tuple[int, int, int],
    obs_valid: np.ndarray,
    obs_car_valid: np.ndarray,
    b_sum: int,
    step_xy: int,
    step_h: int,
    max_iters: int,
) -> tuple[int, int, int, float] | None:
    """Exact sequential coordinate descent matching `gui_assets._refine_box` bit-for-bit."""
    lib = runtime._load_kernel()
    if lib is None or max_iters < 0:
        return None
    cov_c = np.ascontiguousarray(cov, dtype=np.uint8)
    valid_c = np.ascontiguousarray(obs_valid, dtype=np.uint8)
    car_c = np.ascontiguousarray(obs_car_valid, dtype=np.uint8)
    if cov_c.ndim != 2 or valid_c.ndim != 2 or car_c.shape != valid_c.shape:
        return None
    tx1_in, ty1_in, ch_in = int(box[0]), int(box[1]), int(box[2])
    tx_out, ty_out, ch_out = _C_I32(), _C_I32(), _C_I32()
    best_out = _C_DBL()
    rc = lib.dsff_refine_box(
        cov_c.ctypes.data_as(_C_U8_P),
        int(cov_c.shape[0]),
        int(cov_c.shape[1]),
        valid_c.ctypes.data_as(_C_U8_P),
        car_c.ctypes.data_as(_C_U8_P),
        int(valid_c.shape[0]),
        int(valid_c.shape[1]),
        int(b_sum),
        tx1_in,
        ty1_in,
        ch_in,
        int(step_xy),
        int(step_h),
        int(max_iters),
        ctypes.byref(tx_out),
        ctypes.byref(ty_out),
        ctypes.byref(ch_out),
        ctypes.byref(best_out),
    )
    return (int(tx_out.value), int(ty_out.value), int(ch_out.value), float(best_out.value)) if rc == 0 else None


def emblem_cluster_3d(tri_p: np.ndarray, gap: float) -> np.ndarray | None:
    """Exact C++ spatial-grid union-find clustering matching `gui_assets._cluster_triangles_3d`."""
    lib = runtime._load_kernel()
    if lib is None:
        return None
    tp = np.ascontiguousarray(tri_p, dtype=np.float64)
    if tp.ndim != 3 or tp.shape[1:] != (3, 3):
        return None
    n = int(tp.shape[0])
    out = np.empty(n, dtype=np.int32)
    if n == 0:
        return out
    rc = lib.dsff_emblem_cluster_3d(
        tp.ctypes.data_as(_C_DBL_P),
        n,
        float(gap),
        out.ctypes.data_as(_C_I32_P),
    )
    return out if rc == 0 else None


def emblem_rasterize(
    px_x: np.ndarray,
    px_y: np.ndarray,
    z2: np.ndarray,
    f_uv: np.ndarray,
    f_cn: np.ndarray,
    is_chrome: np.ndarray,
    normal: np.ndarray,
    tex_rgba: np.ndarray,
    img_w: int,
    img_h: int,
    alpha_cut: int,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Exact C++ orthographic badge rasterizer matching `gui_assets._rasterize_emblem_cluster`."""
    lib = runtime._load_kernel()
    if lib is None or img_w <= 0 or img_h <= 0:
        return None
    x_c = np.ascontiguousarray(px_x, dtype=np.float64)
    y_c = np.ascontiguousarray(px_y, dtype=np.float64)
    z_c = np.ascontiguousarray(z2, dtype=np.float64)
    uv_c = np.ascontiguousarray(f_uv, dtype=np.float64)
    cn_c = np.ascontiguousarray(f_cn, dtype=np.float64)
    ch_c = np.ascontiguousarray(is_chrome, dtype=np.uint8)
    nrm_c = np.ascontiguousarray(normal, dtype=np.float64).ravel()
    tex_c = np.ascontiguousarray(tex_rgba, dtype=np.uint8)
    n_tris = int(x_c.shape[0])
    if (
        x_c.shape != (n_tris, 3)
        or y_c.shape != (n_tris, 3)
        or z_c.shape != (n_tris, 3)
        or uv_c.shape != (n_tris, 3, 2)
        or cn_c.shape != (n_tris, 3)
        or ch_c.shape != (n_tris,)
        or nrm_c.shape != (3,)
        or tex_c.ndim != 3
        or tex_c.shape[0] <= 0
        or tex_c.shape[1] <= 0
        or tex_c.shape[2] != 4
    ):
        return None
    out_rgba = np.empty((img_h, img_w, 4), dtype=np.uint8)
    out_ndot = np.empty((img_h, img_w), dtype=np.float32)
    rc = lib.dsff_emblem_rasterize(
        x_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        y_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        z_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        uv_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        cn_c.ctypes.data_as(_C_DBL_P) if n_tris else ctypes.cast(0, _C_DBL_P),
        ch_c.ctypes.data_as(_C_U8_P) if n_tris else ctypes.cast(0, _C_U8_P),
        n_tris,
        nrm_c.ctypes.data_as(_C_DBL_P),
        tex_c.ctypes.data_as(_C_U8_P),
        int(tex_c.shape[0]),
        int(tex_c.shape[1]),
        int(img_w),
        int(img_h),
        int(alpha_cut),
        out_rgba.ctypes.data_as(_C_U8_P),
        out_ndot.ctypes.data_as(_C_FLT_P),
    )
    return (out_rgba, out_ndot) if rc == 0 else None


def image_resize(src_rgba: np.ndarray, out_w: int, out_h: int) -> np.ndarray | None:
    """Exact C++ sparse separable float64 box resize matching `gui_assets.Image.resize`."""
    lib = runtime._load_track4()
    if lib is None:
        return None
    src_c = np.ascontiguousarray(src_rgba, dtype=np.uint8)
    if src_c.ndim != 3 or src_c.shape[2] != 4 or out_w <= 0 or out_h <= 0:
        return None
    in_h, in_w = int(src_c.shape[0]), int(src_c.shape[1])
    out = np.empty((int(out_h), int(out_w), 4), dtype=np.uint8)
    rc = lib.dsff_image_resize(
        src_c.ctypes.data_as(_C_U8_P),
        in_h,
        in_w,
        int(out_h),
        int(out_w),
        out.ctypes.data_as(_C_U8_P),
    )
    return out if rc == 0 else None


def fit_vanilla_silhouette(
    pos: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    obs_car: np.ndarray,
    obs_valid: np.ndarray,
    seed: tuple[int, int, int, int],
) -> tuple[float, np.ndarray] | None:
    """Exact C++ full silhouette fit matching `gui_assets._fit_vanilla_silhouette`."""
    lib = runtime._load_track4()
    if lib is None:
        return None
    pos_c = np.ascontiguousarray(pos, dtype=np.float32)
    if pos_c.ndim != 3 or pos_c.shape[1:] != (3, 3):
        return None
    lo_c = np.ascontiguousarray(lo, dtype=np.float64).ravel()
    hi_c = np.ascontiguousarray(hi, dtype=np.float64).ravel()
    if lo_c.shape != (3,) or hi_c.shape != (3,):
        return None
    oc_c = (
        obs_car.view(np.uint8)
        if (obs_car.dtype == np.bool_ and obs_car.flags.c_contiguous)
        else np.ascontiguousarray(obs_car, dtype=np.uint8)
    )
    ov_c = (
        obs_valid.view(np.uint8)
        if (obs_valid.dtype == np.bool_ and obs_valid.flags.c_contiguous)
        else np.ascontiguousarray(obs_valid, dtype=np.uint8)
    )
    if oc_c.ndim != 2 or ov_c.shape != oc_c.shape:
        return None
    out_h, out_w = int(oc_c.shape[0]), int(oc_c.shape[1])
    placed = np.empty((out_h, out_w), dtype=np.uint8)
    iou = _C_DBL(0.0)
    n_tris = int(pos_c.shape[0])
    rc = lib.dsff_fit_vanilla_silhouette(
        pos_c.ctypes.data_as(_C_FLT_P) if n_tris else ctypes.cast(0, _C_FLT_P),
        n_tris,
        lo_c.ctypes.data_as(_C_DBL_P),
        hi_c.ctypes.data_as(_C_DBL_P),
        oc_c.ctypes.data_as(_C_U8_P),
        ov_c.ctypes.data_as(_C_U8_P),
        out_h,
        out_w,
        int(seed[1]),
        int(seed[2]),
        int(seed[3]),
        ctypes.byref(iou),
        placed.ctypes.data_as(_C_U8_P),
    )
    if rc != 0:
        return None
    return float(iou.value), placed.view(np.bool_)
