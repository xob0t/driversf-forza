"""Fit projected car silhouettes to observed pixels in vanilla pictures."""

from __future__ import annotations

import numpy as np

from dsfforza import _accel

from .image import _mask_box, _rescale
from .layout import _BACKDROP_SEED


def _place_coverage(cov: np.ndarray, tx1: int, ty1: int, height: int, shape: tuple[int, int]) -> np.ndarray:
    """Place a car_render.coverage mask scaled to `height` with right/bottom edges at (tx1, ty1)."""
    box = _mask_box(cov)
    placed = np.zeros(shape, bool)
    if box is None:
        return placed
    x0, y0, x1, y1 = box
    w = max(1, round((x1 - x0) * height / (y1 - y0)))
    scaled = _rescale(cov[y0:y1, x0:x1], w, height)
    top, left = ty1 - height, tx1 - w
    sy0, sy1 = max(0, -top), min(height, shape[0] - top)
    sx0, sx1 = max(0, -left), min(w, shape[1] - left)
    if sy0 < sy1 and sx0 < sx1:
        placed[top + sy0 : top + sy1, left + sx0 : left + sx1] = scaled[sy0:sy1, sx0:sx1]
    return placed


def _iou_on(placed: np.ndarray, obs_car: np.ndarray, obs_valid: np.ndarray) -> float:
    a, b = placed & obs_valid, obs_car & obs_valid
    return int((a & b).sum()) / max(1, int((a | b).sum()))


def _cov_iou_scorer(cov: np.ndarray, obs_valid: np.ndarray, obs_car_valid: np.ndarray, b_sum: int):
    """Exact IoU scorer for placing `cov` at `(tx1, ty1, height)` without allocating full-frame buffers."""
    box = _mask_box(cov)
    if box is None:
        return lambda _tx1, _ty1, _height: 0.0
    x0, y0, x1, y1 = box
    crop = cov[y0:y1, x0:x1]
    cw, ch_src = x1 - x0, y1 - y0
    h_out, w_out = obs_valid.shape
    scaled_cache: dict[int, tuple[int, np.ndarray]] = {}

    def score(tx1: int, ty1: int, height: int) -> float:
        cached = scaled_cache.get(height)
        if cached is None:
            w = max(1, round(cw * height / ch_src))
            cached = (w, _rescale(crop, w, height))
            scaled_cache[height] = cached
        w, scaled = cached
        top, left = ty1 - height, tx1 - w
        sy0, sy1 = max(0, -top), min(height, h_out - top)
        sx0, sx1 = max(0, -left), min(w, w_out - left)
        if sy0 >= sy1 or sx0 >= sx1:
            return 0.0
        sub = scaled[sy0:sy1, sx0:sx1]
        py0, py1, px0, px1 = top + sy0, top + sy1, left + sx0, left + sx1
        a_sum = int((sub & obs_valid[py0:py1, px0:px1]).sum())
        ab_sum = int((sub & obs_car_valid[py0:py1, px0:px1]).sum())
        return ab_sum / max(1, a_sum + b_sum - ab_sum)

    return score


def _bool_u8(arr: np.ndarray) -> np.ndarray:
    """Zero-copy C-contiguous uint8 view of a bool array when possible."""
    if arr.dtype == np.uint8 and arr.flags.c_contiguous:
        return arr
    if arr.dtype == np.bool_ and arr.flags.c_contiguous:
        return arr.view(np.uint8)
    return np.ascontiguousarray(arr, dtype=np.uint8)


def _refine_box_cands(tx1: int, ty1: int, ch: int, step_xy: int, step_h: int) -> tuple[tuple[int, int, int], ...]:
    return (
        (tx1 - step_xy, ty1, ch),
        (tx1 + step_xy, ty1, ch),
        (tx1, ty1 - step_xy, ch),
        (tx1, ty1 + step_xy, ch),
        (tx1, ty1, max(80, ch - step_h)),
        (tx1, ty1, min(255, ch + step_h)),
    )


def _refine_box_accel(
    cov_u8: np.ndarray,
    v_u8: np.ndarray,
    cv_u8: np.ndarray,
    b_sum: int,
    box: tuple[int, int, int],
    step_xy: int,
    step_h: int,
    max_iters: int,
) -> tuple[int, int, int, float] | None:
    return _accel.refine_box(cov_u8, box, v_u8, cv_u8, b_sum, step_xy, step_h, max_iters)


def _refine_box(
    cov: np.ndarray,
    box: tuple[int, int, int],
    obs_car: np.ndarray,
    obs_valid: np.ndarray,
    step_xy: int,
    step_h: int,
    max_iters: int,
    *,
    obs_car_valid: np.ndarray | None = None,
    b_sum: int | None = None,
    obs_valid_u8: np.ndarray | None = None,
    obs_car_valid_u8: np.ndarray | None = None,
) -> tuple[int, int, int, float]:
    tx1, ty1, ch = box
    if obs_car_valid is None:
        obs_car_valid = obs_car & obs_valid
    if b_sum is None:
        b_sum = int(obs_car_valid.sum())
    if _accel.load() is not None:
        res = _refine_box_accel(
            _bool_u8(cov),
            _bool_u8(obs_valid) if obs_valid_u8 is None else obs_valid_u8,
            _bool_u8(obs_car_valid) if obs_car_valid_u8 is None else obs_car_valid_u8,
            b_sum,
            box,
            step_xy,
            step_h,
            max_iters,
        )
        if res is not None:
            return res
    score = _cov_iou_scorer(cov, obs_valid, obs_car_valid, b_sum)
    best_s = score(tx1, ty1, ch)
    for _ in range(max_iters):
        improved = False
        for nx, ny, nh in _refine_box_cands(tx1, ty1, ch, step_xy, step_h):
            s = score(nx, ny, nh)
            if s > best_s + 1e-5:
                best_s, tx1, ty1, ch, improved = s, nx, ny, nh, True
        if not improved:
            break
    return tx1, ty1, ch, best_s


def _eval_silhouette_grid(
    cov: np.ndarray,
    grid_cands: list[tuple[int, int, int]],
    inv_perm: list[int],
    grid_tx: np.ndarray,
    grid_ty: np.ndarray,
    grid_h: np.ndarray,
    obs_valid: np.ndarray,
    obs_car_valid: np.ndarray,
    obs_valid_u8: np.ndarray,
    obs_car_valid_u8: np.ndarray,
    b_sum: int,
    *,
    use_accel: bool,
) -> tuple[float, tuple[int, int, int]] | None:
    if not grid_cands:
        return None
    if use_accel:
        scores = _accel.cov_iou_grid(_bool_u8(cov), obs_valid_u8, obs_car_valid_u8, b_sum, grid_tx, grid_ty, grid_h)
        if scores is not None:
            s_list = scores.tolist()
            best_s, best_box = -1.0, grid_cands[0]
            for orig_i, box_try in enumerate(grid_cands):
                s = s_list[inv_perm[orig_i]]
                if s > best_s:
                    best_s, best_box = s, box_try
            return best_s, best_box
    score = _cov_iou_scorer(cov, obs_valid, obs_car_valid, b_sum)
    best_s, best_box = -1.0, grid_cands[0]
    for box_try in grid_cands:
        s = score(*box_try)
        if s > best_s:
            best_s, best_box = s, box_try
    return best_s, best_box


def _fit_vanilla_silhouette(scene, obs_car: np.ndarray, obs_valid: np.ndarray) -> tuple[float, np.ndarray]:
    """Fit a vanilla car's 3D silhouette (yaw, pitch, distance, tx1, ty1, height) against
    observable car pixels (`obs_car` on `obs_valid`) without depending on an estimated backdrop."""
    lo, hi = scene.bounds()
    fast = _accel.fit_vanilla_silhouette(scene._pos_f32(), lo, hi, obs_car, obs_valid, _BACKDROP_SEED)
    if fast is not None:
        return fast
    from dsfforza.game import car_render as cr

    shape = obs_car.shape
    obs_car_valid = obs_car & obs_valid
    b_sum = int(obs_car_valid.sum())
    obs_valid_u8 = _bool_u8(obs_valid)
    obs_car_valid_u8 = _bool_u8(obs_car_valid)
    ys = np.flatnonzero(obs_car.sum(axis=1) >= 5)
    xs = np.flatnonzero(obs_car.sum(axis=0) >= 5)
    ty0_i, ty1_i = (int(ys[0]), int(ys[-1]) + 1) if len(ys) else (_BACKDROP_SEED[1], _BACKDROP_SEED[3])
    tx1_i = int(xs[-1]) + 1 if len(xs) else _BACKDROP_SEED[2]
    h_i = max(100, ty1_i - ty0_i)

    grid_cands = [
        (tx_try, ty1_i, h_try)
        for tx_try in (tx1_i - 4, tx1_i, tx1_i + 4)
        for h_try in (h_i - 16, h_i, h_i + 16)
        if 80 <= h_try <= 255
    ]
    by_h = sorted(range(len(grid_cands)), key=lambda i: grid_cands[i][2])
    inv_perm = [0] * len(grid_cands)
    for pos_i, orig_i in enumerate(by_h):
        inv_perm[orig_i] = pos_i
    grid_tx = np.array([grid_cands[i][0] for i in by_h], dtype=np.int32)
    grid_ty = np.array([grid_cands[i][1] for i in by_h], dtype=np.int32)
    grid_h = np.array([grid_cands[i][2] for i in by_h], dtype=np.int32)
    use_accel_iou = _accel.load() is not None and bool(grid_cands)

    best_s, best_cam, best_box = -1.0, cr.VANILLA_CAMERA, (tx1_i, ty1_i, h_i)
    for yaw in (28.0, 33.0, 37.0, 41.0):
        for pitch in (6.0, 11.0, 15.0, 20.0):
            for dist in (1.0, 1.3, 1.7):
                cam = cr.Camera(yaw, pitch, dist)
                cov = cr.coverage(scene, cam, 140, 94)
                hit = _eval_silhouette_grid(
                    cov,
                    grid_cands,
                    inv_perm,
                    grid_tx,
                    grid_ty,
                    grid_h,
                    obs_valid,
                    obs_car_valid,
                    obs_valid_u8,
                    obs_car_valid_u8,
                    b_sum,
                    use_accel=use_accel_iou,
                )
                if hit is not None and hit[0] > best_s:
                    best_s, best_cam, best_box = hit[0], cam, hit[1]

    cy, cp, cd = best_cam.yaw, best_cam.pitch, best_cam.distance
    cur_cov = cr.coverage(scene, best_cam, 260, 174)
    tx1, ty1, ch, best_s = _refine_box(
        cur_cov,
        best_box,
        obs_car,
        obs_valid,
        4,
        4,
        8,
        obs_car_valid=obs_car_valid,
        b_sum=b_sum,
        obs_valid_u8=obs_valid_u8,
        obs_car_valid_u8=obs_car_valid_u8,
    )
    for dyaw, dpitch, ddist, sxy, sh in ((2.0, 2.0, 0.14, 2, 2), (1.0, 1.0, 0.07, 1, 1)):
        for _ in range(4):
            improved = False
            candidates = (
                [(cy + d, cp, cd) for d in (-dyaw, dyaw) if 18.0 <= cy + d <= 52.0]
                + [(cy, cp + d, cd) for d in (-dpitch, dpitch) if 2.0 <= cp + d <= 28.0]
                + [(cy, cp, cd * m) for m in (1.0 - ddist, 1.0 + ddist) if 0.75 <= cd * m <= 3.0]
            )
            for nyaw, npitch, ndist in candidates:
                cov = cr.coverage(scene, cr.Camera(nyaw, npitch, ndist), 260, 174)
                nx, ny, nh, s = _refine_box(
                    cov,
                    (tx1, ty1, ch),
                    obs_car,
                    obs_valid,
                    sxy,
                    sh,
                    6,
                    obs_car_valid=obs_car_valid,
                    b_sum=b_sum,
                    obs_valid_u8=obs_valid_u8,
                    obs_car_valid_u8=obs_car_valid_u8,
                )
                if s > best_s + 1e-5:
                    best_s, cy, cp, cd, tx1, ty1, ch, improved = s, nyaw, npitch, ndist, nx, ny, nh, True
            if not improved:
                break
    placed = _place_coverage(cr.coverage(scene, cr.Camera(cy, cp, cd), 360, 240), tx1, ty1, ch, shape)
    return _iou_on(placed, obs_car, obs_valid), placed
