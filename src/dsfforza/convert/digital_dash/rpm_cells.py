"""RPM event accumulation, weighted Gaussian blur, static detail, and bar-cell aggregation."""

from __future__ import annotations

import itertools
import math

import numpy as np

from dsfforza.convert.digital_dash.model import (
    CELL_BLUR,
    CELL_SHOWN,
    CHANGES,
    LIT_DIFFERENCE,
    STATIC_DETAIL,
    STATIC_SHARE,
)


def _blocks(a, c: int):
    """Sums of `a` over c x c blocks of its first two axes (padded with zeros)."""
    h, w = a.shape[:2]
    rows, cols = -(-h // c), -(-w // c)
    a = np.pad(a, [(0, rows * c - h), (0, cols * c - w)] + [(0, 0)] * (a.ndim - 2))
    return a.reshape(rows, c, cols, c, *a.shape[2:]).sum((1, 3))


def _block_values(a, c: int, fill):
    """(rows, cols, c * c): each block's values of a 2-D array (padded with `fill`)."""
    h, w = a.shape
    rows, cols = -(-h // c), -(-w // c)
    a = np.pad(a, [(0, rows * c - h), (0, cols * c - w)], constant_values=fill)
    return a.reshape(rows, c, cols, c).transpose(0, 2, 1, 3).reshape(rows, cols, c * c)


def _blur_fallback(a, weight, k, iy0, iy1, ix0, ix1, oh, ow, top_pad, bot_pad, left_pad, right_pad, c):
    from dsfforza import _accel

    w_sub = weight[iy0:iy1, ix0:ix1]
    ih, iw = iy1 - iy0, ix1 - ix0
    m = len(k)
    p0 = np.empty((top_pad + ih + bot_pad, iw, c + 1), np.float32)
    if top_pad:
        p0[:top_pad].fill(0.0)
    if bot_pad:
        p0[top_pad + ih :].fill(0.0)
    np.multiply(a[iy0:iy1, ix0:ix1], w_sub[..., None], out=p0[top_pad : top_pad + ih, :, :c])
    p0[top_pad : top_pad + ih, :, c] = w_sub
    res = _accel.dash_blur(p0, k, left_pad, right_pad, oh, ow)
    if res is not None:
        return res
    res = np.empty((oh, ow, c), np.float32)
    strip = max(1, (1 << 15) // max(1, iw * (c + 1)))
    for sy0 in range(0, oh, strip):
        sy1 = min(oh, sy0 + strip)
        sh = sy1 - sy0
        acc0 = np.zeros((sh, iw, c + 1), np.float32)
        scratch0 = np.empty_like(acc0)
        for t in range(m):
            np.multiply(p0[sy0 + t : sy1 + t], k[t], out=scratch0)
            acc0 += scratch0
        p1 = np.pad(acc0, ((0, 0), (left_pad, right_pad), (0, 0)))
        acc1 = np.zeros((sh, ow, c + 1), np.float32)
        scratch1 = np.empty_like(acc1)
        for t in range(m):
            np.multiply(p1[:, t : t + ow], k[t], out=scratch1)
            acc1 += scratch1
        res[sy0:sy1] = acc1[..., :c] / np.maximum(acc1[..., c : c + 1], np.float32(1e-6))
    return res


def _blur(
    a,
    weight,
    sigma: float,
    *,
    roi: tuple[int, int, int, int] | None = None,
    crop_out: bool = False,
    mul_w_out: bool = False,
):
    """`a` (H, W, C) blurred by a Gaussian of `sigma` pixels, each pixel counted by its
    `weight` (H, W): pixels of weight 0 (off the displays) don't bleed in."""
    if sigma <= 0:
        if crop_out and roi is not None:
            ry0, ry1, rx0, rx1 = roi
            y0, y1 = max(0, ry0), min(a.shape[0], ry1)
            x0, x1 = max(0, rx0), min(a.shape[1], rx1)
            out = a[y0:y1, x0:x1]
            return out * weight[y0:y1, x0:x1, None] if mul_w_out else out
        return a * weight[..., None] if mul_w_out else a
    r = int(math.ceil(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2).astype(np.float32)
    h, w, c = a.shape
    if roi is not None:
        ry0, ry1, rx0, rx1 = roi
        oy0, oy1 = max(0, ry0), min(h, ry1)
        ox0, ox1 = max(0, rx0), min(w, rx1)
        if oy0 >= oy1 or ox0 >= ox1:
            return np.zeros((0, 0, c), np.float32) if crop_out else np.zeros((h, w, c), np.float32)
    else:
        nz = (weight != 0) & (a[..., 0] != 0 if c == 1 else (a != 0).any(axis=-1))
        ys = np.flatnonzero(nz.any(axis=1))
        if not len(ys):
            return np.zeros((h, w, c), np.float32)
        xs = np.flatnonzero(nz.any(axis=0))
        # Output can be nonzero only within radius r of nz; computing those pixels needs
        # weight within radius r of the output box (at most 2*r around nz).
        oy0, oy1 = max(0, int(ys[0]) - r), min(h, int(ys[-1]) + 1 + r)
        ox0, ox1 = max(0, int(xs[0]) - r), min(w, int(xs[-1]) + 1 + r)
    iy0, iy1 = max(0, oy0 - r), min(h, oy1 + r)
    ix0, ix1 = max(0, ox0 - r), min(w, ox1 + r)
    oh, ow = oy1 - oy0, ox1 - ox0
    top_pad = r - (oy0 - iy0)
    bot_pad = r - (iy1 - oy1)
    left_pad = r - (ox0 - ix0)
    right_pad = r - (ix1 - ox1)
    res = _blur_fallback(a, weight, k, iy0, iy1, ix0, ix1, oh, ow, top_pad, bot_pad, left_pad, right_pad, c)
    if mul_w_out:
        np.multiply(res, weight[oy0:oy1, ox0:ox1, None], out=res)
    if crop_out or (oy0 == 0 and oy1 == h and ox0 == 0 and ox1 == w):
        return res
    out = np.zeros((h, w, c), np.float32)
    out[oy0:oy1, ox0:ox1] = res
    return out


def static_detail(base, ev_step, shown, c: int):
    """Shown pixels the rpm never changes that stand out from the bar at rest (the
    Viper 2013's numerals and ticks over its lit fan): a cell over them would draw them
    as its mean colour. Their rest luminance differs by STATIC_DETAIL or more from the
    mean rest luminance of the lit pixels near them (5 cells round)."""
    lum = base[..., :3] @ np.array([0.299, 0.587, 0.114], np.float32)
    lit = (ev_step[0] >= 0).astype(np.float32)
    near = _blur((lum * lit)[..., None], lit, 2.5 * c)[..., 0]  # one channel: _blur's are independent
    seen = _blur(lit[..., None], np.ones_like(lit), 2.5 * c)[..., 0] > 0.01
    return shown & (ev_step[0] < 0) & seen & (np.abs(lum - near) >= STATIC_DETAIL)


def _lower_median_valid(vals: np.ndarray, valid: np.ndarray, out_fill: float = np.nan) -> np.ndarray:
    """Exact equivalent of np.nanpercentile(np.where(valid, vals, np.nan), 50, axis=-1, method='lower')
    without nanpercentile's per-slice Python wrapper."""
    rows, cols, _ = vals.shape
    out = np.full((rows, cols), out_fill, dtype=np.float32)
    cnt = valid.sum(axis=-1)
    has = cnt > 0
    if not has.any():
        return out
    ri, ci = np.nonzero(has)
    sub = np.where(valid[ri, ci], vals[ri, ci], np.float32(np.inf))
    sub.sort(axis=-1)
    mid = (cnt[ri, ci] - 1) // 2
    out[ri, ci] = sub[np.arange(len(ri)), mid]
    return out


def _bar_cell_steps(
    first, lit, count, ev_step, c: int, cy0: int, cy1: int, cx0: int, cx1: int, ry0: int, ry1: int, rx0: int, rx1: int
):
    shape = count.shape
    steps0 = np.full(shape, np.nan, np.float32)
    first_roi, lit_roi, count_roi = first[cy0:cy1, cx0:cx1], lit[cy0:cy1, cx0:cx1], count[cy0:cy1, cx0:cx1]
    steps0[cy0:cy1, cx0:cx1] = _lower_median_valid(first_roi, lit_roi)
    steps = [steps0]
    for level in range(1, CHANGES):
        s_out = np.full(shape, np.nan, np.float32)
        ev_roi = ev_step[level, ry0:ry1, rx0:rx1]
        if (ev_roi >= 0).any():
            later_roi = _block_values(ev_roi, c, -1).astype(np.float32)
            valid_g = lit_roi & (later_roi >= 0)
            has = (later_roi >= 0).sum(-1) * 2 >= np.maximum(count_roi, 1)
            mid = _lower_median_valid(later_roi - first_roi, valid_g)
            s_out[cy0:cy1, cx0:cx1] = np.where(has & (count_roi > 0), steps0[cy0:cy1, cx0:cx1] + mid, np.nan)
        steps.append(s_out)
    return np.stack([np.where(np.isnan(s), -1, s) for s in steps]).astype(np.int32)


def bar_cells(base, ev_step, ev_col, shown, c: int, blocked=None, detail=None):
    """What the rpm changes, filtered onto cells of c x c render-target pixels: (rest,
    colours, steps, drawn). Per cell, `rest` and each `colours[level]` are the mean colours
    of its shown pixels at rest and after each change (pixels that don't change keep their
    colour), blurred first: detail finer than a cell (the S2000's stripes, 3.5 pixels
    apart in cells of 4) would otherwise beat with the cells into a mottle of two shades.
    `steps[0]` is the median step its pixels first change at, and
    `steps[1]` the step of the second change if at least half of them have one (else -1).
    A cell is `drawn` when it is CELL_SHOWN on the displays, changes visibly, holds no more
    than STATIC_SHARE of static detail and no `blocked` pixel. `detail`: static_detail of
    these, if made already."""
    weight = shown.astype(np.float32)
    n = _blocks(weight, c)
    per = np.maximum(n, 1)[..., None]
    sigma = CELL_BLUR * c if c > 1 else 0.0
    first = _block_values(ev_step[0], c, -1).astype(np.float32)
    lit = first >= 0
    count = lit.sum(-1)
    h_img, w_img = shown.shape
    lit_cells = count > 0
    if not lit_cells.any():
        nr, nc = n.shape
        empty_rgb = np.zeros((nr, nc, 3), np.float32)
        return (
            empty_rgb,
            np.zeros((CHANGES, nr, nc, 3), np.float32),
            np.full((CHANGES, nr, nc), -1, np.int32),
            np.zeros((nr, nc), bool),
        )
    cy = np.flatnonzero(lit_cells.any(axis=1))
    cx = np.flatnonzero(lit_cells[int(cy[0]) : int(cy[-1]) + 1].any(axis=0))
    cy0, cy1 = int(cy[0]), int(cy[-1]) + 1
    cx0, cx1 = int(cx[0]), int(cx[-1]) + 1
    ry0, ry1 = cy0 * c, min(h_img, cy1 * c)
    rx0, rx1 = cx0 * c, min(w_img, cx1 * c)
    r_pad = int(math.ceil(3 * sigma)) if sigma > 0 else 0
    sy0, sy1 = max(0, ry0 - r_pad), min(h_img, ry1 + r_pad)
    sx0, sx1 = max(0, rx0 - r_pad), min(w_img, rx1 + r_pad)
    roi_sub = (ry0 - sy0, ry1 - sy0, rx0 - sx0, rx1 - sx0)
    w_crop = np.ascontiguousarray(weight[sy0:sy1, sx0:sx1])
    per_roi = per[cy0:cy1, cx0:cx1]

    def _blur_cells(img_sub):
        out_c = np.zeros((*n.shape, 3), np.float32)
        bl = _blur(img_sub, w_crop, sigma, roi=roi_sub, crop_out=True, mul_w_out=True)
        out_c[cy0:cy1, cx0:cx1] = _blocks(bl, c) / per_roi
        return out_c

    base_sub = np.ascontiguousarray(base[sy0:sy1, sx0:sx1, :3])
    rest = _blur_cells(base_sub)
    state, colours = base_sub, []
    for level in range(CHANGES):
        has_ev = ev_step[level, sy0:sy1, sx0:sx1] >= 0
        if has_ev.any():
            state = np.where(has_ev[..., None], ev_col[level, sy0:sy1, sx0:sx1], state)
            colours.append(_blur_cells(state))
        else:
            colours.append(colours[-1] if colours else rest)
    steps = _bar_cell_steps(first, lit, count, ev_step, c, cy0, cy1, cx0, cx1, ry0, ry1, rx0, rx1)
    change = np.abs(colours[0] - rest).max(-1)
    detail = static_detail(base, ev_step, shown, c) if detail is None else detail
    covers = _blocks(detail.astype(np.float32), c) > STATIC_SHARE * c * c
    if blocked is not None:  # pixels another piece covers: no overlap at all
        covers |= _blocks(blocked.astype(np.float32), c) > 0
    drawn = (count > 0) & (n >= CELL_SHOWN * c * c) & (change > LIT_DIFFERENCE) & ~covers
    steps[:, ~drawn] = -1
    return rest, np.stack(colours), steps, drawn


def cell_runs(step, column, drawn) -> list:
    """Per row of cells, the runs (j0, j1, step, column) of drawn cells with one step and
    one column."""
    n_rows, n_cols = drawn.shape
    if n_cols == 0:
        return [[] for _ in range(n_rows)]
    rows: list = []
    for i in range(n_rows):
        d_row = drawn[i]
        if not d_row.any():
            rows.append([])
            continue
        s_row = step[i]
        c_row = column[i]
        # Transition wherever drawn flips OR (both drawn and step or column changes).
        chg = np.empty(n_cols + 1, dtype=bool)
        chg[0] = True
        chg[n_cols] = True
        chg[1:n_cols] = (d_row[1:] != d_row[:-1]) | (
            d_row[1:] & ((s_row[1:] != s_row[:-1]) | (c_row[1:] != c_row[:-1]))
        )
        edges = np.flatnonzero(chg).tolist()
        d_l = d_row.tolist()
        s_l = s_row.tolist()
        c_l = c_row.tolist()
        rows.append([(a, b, s_l[a], c_l[a]) for a, b in itertools.pairwise(edges) if d_l[a]])
    return rows


def _apply_rpm_diff(
    k: int,
    diff_p: np.ndarray,
    crop: np.ndarray,
    base_crop: np.ndarray,
    cur_u8: np.ndarray,
    state: tuple,
    thresh_u8: np.uint8,
    inv255: np.float32,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Update RPM event/colour/flicker arrays for changed pixels `diff_p`; return overflow coords or None."""
    ev_step_sub, ev_col_sub, count_sub, flicker_sub = state
    py_m, px_m = np.nonzero(diff_p)
    cp, bp, up = crop[py_m, px_m], base_crop[py_m, px_m], cur_u8[py_m, px_m]
    db = np.maximum(cp, bp) - np.minimum(cp, bp)
    on_m = (db[:, 0] >= thresh_u8) | (db[:, 1] >= thresh_u8) | (db[:, 2] >= thresh_u8)
    cnt_m = count_sub[py_m, px_m]
    flk = (cnt_m > 0) & ~on_m
    if flk.any():
        flicker_sub[py_m[flk], px_m[flk]] = True
    du = np.maximum(cp, up) - np.minimum(cp, up)
    chg_m = ((du[:, 0] >= thresh_u8) | (du[:, 1] >= thresh_u8) | (du[:, 2] >= thresh_u8)) & on_m
    has_changed = bool(chg_m.any())
    if has_changed:
        for level in range(CHANGES):
            sel = chg_m & (cnt_m == level)
            if sel.any():
                ys_s, xs_s = py_m[sel], px_m[sel]
                ev_step_sub[level, ys_s, xs_s] = k
                ev_col_sub[level, ys_s, xs_s] = cp[sel].astype(np.float32) * inv255
    # while a pixel settles (fades in) its latest colour refines the change
    settle_m = ~chg_m & on_m & (cnt_m > 0)
    if settle_m.any():
        for level in range(CHANGES):
            sel = settle_m & (cnt_m == level + 1)
            if sel.any():
                ev_col_sub[level, py_m[sel], px_m[sel]] = cp[sel].astype(np.float32) * inv255
    if not has_changed:
        return None
    ov = chg_m & (cnt_m == CHANGES)
    ys_c, xs_c = py_m[chg_m], px_m[chg_m]
    count_sub[ys_c, xs_c] = np.minimum(cnt_m[chg_m] + 1, CHANGES)
    cur_u8[ys_c, xs_c] = cp[chg_m]
    return (py_m[ov], px_m[ov]) if ov.any() else None


def _accumulate_rpm_events_accel(frames_iter, base_u8: np.ndarray, thresh_u8: int, inv255: float):
    """Fast native path for _accumulate_rpm_events on contiguous dirty-box buffers."""
    from dsfforza import _accel

    hgt, wid = base_u8.shape[:2]
    ev_step = np.full((CHANGES, hgt, wid), -1, np.int32)
    ev_col = np.zeros((CHANGES, hgt, wid, 3), np.float32)
    flicker = np.zeros((hgt, wid), bool)
    cur_u8 = prev_crop = base_crop = ov_flags = sub_box = sub_state = None
    has_ov = 0
    for k, (box, crop) in enumerate(frames_iter):
        if box is None or crop is None:
            continue
        if cur_u8 is None:
            dx0, dx1, dy0, dy1 = box
            bh, bw = dy1 - dy0, dx1 - dx0
            sub_box = box
            base_crop = np.ascontiguousarray(base_u8[dy0:dy1, dx0:dx1])
            cur_u8 = base_crop.copy()
            prev_crop = base_crop
            sub_state = (
                np.full((CHANGES, bh, bw), -1, np.int32),
                np.zeros((CHANGES, bh, bw, 3), np.float32),
                np.zeros((bh, bw), np.int32),
                np.zeros((bh, bw), bool),
            )
            ov_flags = np.zeros((bh, bw), np.uint8)
        if crop is prev_crop and not has_ov:
            continue
        crop_c = np.ascontiguousarray(crop)
        rc = _accel.dash_rpm_diff(
            k,
            CHANGES,
            thresh_u8,
            inv255,
            crop_c,
            prev_crop,
            base_crop,
            cur_u8,
            sub_state[0],
            sub_state[1],
            sub_state[2],
            sub_state[3],
            ov_flags,
        )
        assert rc is not None
        has_ov = rc
        prev_crop = crop_c
    if sub_state is not None and sub_box is not None:
        dx0, dx1, dy0, dy1 = sub_box
        ev_step[:, dy0:dy1, dx0:dx1] = sub_state[0]
        ev_col[:, dy0:dy1, dx0:dx1] = sub_state[1]
        flicker[dy0:dy1, dx0:dx1] = sub_state[3]
    return ev_step, ev_col, flicker


def _accumulate_rpm_events(frames_iter, base_u8: np.ndarray):
    """Accumulate per-pixel RPM step/colour/flicker arrays from an iter_frame_diffs_rgb stream."""
    from dsfforza import _accel

    # Exact uint8 equivalent of abs(a/255 - b/255) > LIT_DIFFERENCE (verified across all 65536 pairs).
    thresh_u8 = np.uint8(int(LIT_DIFFERENCE * 255) + 1)
    inv255 = np.float32(1.0 / 255.0)
    if _accel.load() is not None:
        return _accumulate_rpm_events_accel(frames_iter, base_u8, int(thresh_u8), float(inv255))
    hgt, wid = base_u8.shape[:2]
    ev_step = np.full((CHANGES, hgt, wid), -1, np.int32)
    ev_col = np.zeros((CHANGES, hgt, wid, 3), np.float32)
    count = np.zeros((hgt, wid), np.int32)
    flicker = np.zeros((hgt, wid), bool)
    cur_u8 = None
    prev_crop = None
    overflow: tuple[np.ndarray, np.ndarray] | None = None
    for k, (box, crop) in enumerate(frames_iter):
        if box is None or crop is None:
            continue
        dx0, dx1, dy0, dy1 = box
        if cur_u8 is None:
            cur_u8 = base_u8[dy0:dy1, dx0:dx1].copy()
            base_crop = base_u8[dy0:dy1, dx0:dx1]
            prev_crop = base_crop
            state = (
                ev_step[:, dy0:dy1, dx0:dx1],
                ev_col[:, dy0:dy1, dx0:dx1],
                count[dy0:dy1, dx0:dx1],
                flicker[dy0:dy1, dx0:dx1],
            )
        if crop is prev_crop:
            if overflow is not None:
                # A pixel that overflowed count == CHANGES on the prior frame settles here even if unchanged.
                state[1][CHANGES - 1, overflow[0], overflow[1]] = (
                    crop[overflow[0], overflow[1]].astype(np.float32) * inv255
                )
                overflow = None
            continue
        # Pixels identical to the previous frame cannot flip on/changed/flicker or refine ev_col,
        # except pixels that overflowed count == CHANGES on the previous frame (handled via `overflow`).
        diff_p = (
            (crop[..., 0] != prev_crop[..., 0])
            | (crop[..., 1] != prev_crop[..., 1])
            | (crop[..., 2] != prev_crop[..., 2])
        )
        if overflow is not None:
            diff_p[overflow[0], overflow[1]] = True
            overflow = None
        prev_crop = crop
        if diff_p.any():
            overflow = _apply_rpm_diff(k, diff_p, crop, base_crop, cur_u8, state, thresh_u8, inv255)
    return ev_step, ev_col, flicker
