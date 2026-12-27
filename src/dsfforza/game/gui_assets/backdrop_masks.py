"""Detect foreground and glyphs in vanilla garage pictures."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

from dsfforza.formats import dds as dds_fmt

from .font import glyph_images
from .image import _mask_box
from .layout import BADGE_CELL, CELL, LAYOUT_MATCH, PANEL, PICTURE_SIZE, PLATE_CELL, match_glyph

# Backdrop recovery constants (issue #552; research/gui-assets.md, "Backdrop recovery"):
# - DXT5 compresses pixels in aligned 4 x 4 blocks (`DXT5_BLOCK`), so foreground masks snap
#   to 4 x 4 block boundaries to exclude sub-block colour bleed without heuristic padding.
# - RGB565 stores 5-bit R/B and 6-bit G, so pure greyscale backdrop pixels satisfy R == B and
#   |R - G| <= RGB565_GREY_TOL (exact worst-case quantization gap between 5-bit and 6-bit;
#   confirmed across 100% of 54,419 multi-maker DXT5 anchor pixels).
# - Per-car shadow support is derived from validated `car_render.GARAGE_SHADOW` scaled to the
#   car's fitted height (3*sigma tail < 0.13/255 < 0.5 uint8 rounding, plus 1 px raster AA).
# - BACKDROP_FIT_RECALL: tooling QC gate rejecting the few vanilla cars whose gui.sp picture
#   carries body/roof hardware absent from dngvehicles.sp kind 2 (rollcage, lightbars, etc.).
# - BACKDROP_MIN_OBS = 1 preserves every genuine unmasked backdrop observation; strictly unseen
#   interior pixels (cov == 0) remain transparent (alpha = 0) in recovery.
DXT5_BLOCK = 4
RGB565_GREY_TOL = 8
BACKDROP_FIT_RECALL = 0.99
BACKDROP_MIN_OBS = 1


def _snap_dxt5_blocks(mask: np.ndarray) -> np.ndarray:
    """Expand a boolean mask to full aligned 4 x 4 DXT5 blocks (any block touched by a True pixel)."""
    h, w = mask.shape
    bh, bw = h // DXT5_BLOCK, w // DXT5_BLOCK
    if bh * DXT5_BLOCK != h or bw * DXT5_BLOCK != w:
        raise ValueError(f"mask shape {(h, w)} is not a multiple of DXT5_BLOCK={DXT5_BLOCK}")
    blk = mask.reshape(bh, DXT5_BLOCK, bw, DXT5_BLOCK).any(axis=(1, 3))
    return np.repeat(np.repeat(blk, DXT5_BLOCK, axis=0), DXT5_BLOCK, axis=1)


def _is_greyscale_rgb565(rgb: np.ndarray) -> np.ndarray:
    """True where RGB obeys the exact DXT5 RGB565 greyscale invariant: R == B and |R - G| <= 8.
    Both the monochrome Bay Bridge backdrop and a black drop shadow composited over it satisfy
    this invariant; any pixel violating it inside PANEL outside glyphs is guaranteed car/glass."""
    r = rgb[..., 0].astype(np.int16)
    gr = rgb[..., 1].astype(np.int16)
    b = rgb[..., 2].astype(np.int16)
    return (r == b) & (np.abs(r - gr) <= RGB565_GREY_TOL)


def _backdrop_shadow_pad(height: int) -> tuple[int, int, int, int]:
    """Directional (left, top, right, bottom) shadow + 1 px AA pad for a car of pixel `height`,
    derived from validated `car_render.GARAGE_SHADOW` (3*sigma tail < 0.13/255 < 0.5 uint8)."""
    from dsfforza.game import car_render as cr

    dx, dy, sigma, _peak, ref_h = cr.GARAGE_SHADOW
    scale = height / ref_h
    r3 = 3.0 * sigma * scale
    left = max(1, math.ceil((-dx * scale) + r3)) + 1
    right = max(1, math.ceil((dx * scale) + r3)) + 1
    top = max(1, math.ceil((-dy * scale) + r3)) + 1
    bottom = max(1, math.ceil((dy * scale) + r3)) + 1
    return (left, top, right, bottom)


def _dilate_rect(mask: np.ndarray, pad: tuple[int, int, int, int]) -> np.ndarray:
    """Asymmetric box dilation: a True pixel at (y, x) marks [y-top..y+bottom, x-left..x+right]."""
    left, top, right, bottom = pad
    h, w = mask.shape
    ys_nz = np.flatnonzero(mask.any(axis=1))
    if not len(ys_nz):
        return np.zeros((h, w), dtype=bool)
    xs_nz = np.flatnonzero(mask.any(axis=0))
    y0 = max(0, int(ys_nz[0]) - top)
    y1 = min(h, int(ys_nz[-1]) + 1 + bottom)
    x0 = max(0, int(xs_nz[0]) - left)
    x1 = min(w, int(xs_nz[-1]) + 1 + right)
    sub = mask[y0:y1, x0:x1]
    sh, sw = sub.shape
    cs_x = np.cumsum(np.pad(sub.astype(np.int32), ((0, 0), (1, 0))), axis=1)
    xs = np.arange(sw)
    horiz = (cs_x[:, np.minimum(sw, xs + left + 1)] - cs_x[:, np.maximum(0, xs - right)]) > 0
    cs_y = np.cumsum(np.pad(horiz.astype(np.int32), ((1, 0), (0, 0))), axis=0)
    ys = np.arange(sh)
    dil = (cs_y[np.minimum(sh, ys + top + 1), :] - cs_y[np.maximum(0, ys - bottom), :]) > 0
    if y0 == 0 and y1 == h and x0 == 0 and x1 == w:
        return dil
    out = np.zeros((h, w), dtype=bool)
    out[y0:y1, x0:x1] = dil
    return out


def _best_maker_block(
    row_b: np.ndarray,
    row_v: np.ndarray,
    row_ord: np.ndarray,
    maker_arr: np.ndarray,
    maker_bits: np.ndarray | None,
    min_makers: int,
    min_pics: int,
) -> int | None:
    diff_pos = np.flatnonzero(row_b[1:] != row_b[:-1]) + 1
    starts = np.concatenate(([0], diff_pos))
    ends = np.concatenate((diff_pos, [len(row_b)]))
    best_b = None
    best_key = (-1, -1, 0)
    for s, e in zip(starts.tolist(), ends.tolist()):
        if e - s < min_makers:
            continue
        sub_v = row_v[s:e]
        cnt = int(sub_v.sum())
        if cnt < min_makers:
            continue
        orig_idx = row_ord[s:e][sub_v]
        if maker_bits is not None:
            n_mk = int(np.bitwise_or.reduce(maker_bits[orig_idx])).bit_count()
        else:
            n_mk = len(set(maker_arr[orig_idx].tolist()))
        if n_mk < min_makers:
            continue
        cand_key = (n_mk, cnt, -int(orig_idx[0]))
        if cand_key > best_key:
            best_key = cand_key
            best_b = int(row_b[s])
    return best_b if (best_b is not None and best_key[1] >= min_pics) else None


def _multi_maker_dxt5_ref(
    dds_list: list[bytes], makers: list[int], *, min_makers: int = 5, min_pics: int = 10
) -> tuple[np.ndarray, np.ndarray]:
    """Tooling bootstrap: backdrop-independent anchor pixels from exact 8-byte DXT5 colour
    blocks (bytes 8..16) shared across at least `min_makers` distinct makers and `min_pics`
    pictures (excluding uniform 0x0000/0xFFFF blocks). Used only to locate observable car
    pixels during 3D silhouette fitting; never written directly to the recovered backdrop.
    Returns (ref_rgb int16 (H, W, 3), ref_known bool (H, W))."""
    w, h = PICTURE_SIZE
    bw, bh = w // 4, h // 4
    n_pics = len(dds_list)
    blocks = np.stack([np.frombuffer(d[dds_fmt.DDS_HEADER_SIZE :], np.uint8).reshape(bh, bw, 16) for d in dds_list])
    col = np.ascontiguousarray(blocks[:, :, :, 8:16])
    blk64 = col.view(np.uint64).reshape(n_pics, bh, bw)
    c01 = col[:, :, :, :4].view("<u2").reshape(n_pics, bh, bw, 2)
    valid = ~((c01[..., 0] == c01[..., 1]) & ((c01[..., 0] == 0x0000) | (c01[..., 0] == 0xFFFF)))
    ref_blocks = np.zeros((bh, bw, 16), np.uint8)
    ref_known = np.zeros((h, w), bool)
    px0, py0, px1, py1 = PANEL
    by0, by1 = py0 // 4, (py1 + 3) // 4
    bx0, bx1 = px0 // 4, (px1 + 3) // 4

    p_valid = valid[:, by0:by1, bx0:bx1]
    p_blk = blk64[:, by0:by1, bx0:bx1]
    cand_y, cand_x = np.nonzero(p_valid.sum(axis=0) >= min_pics)
    if len(cand_y) and n_pics >= min_pics:
        v_mat = np.ascontiguousarray(p_valid[:, cand_y, cand_x].T)
        b_mat = np.ascontiguousarray(p_blk[:, cand_y, cand_x].T)
        order = np.argsort(b_mat, axis=1, kind="stable")
        rows_idx = np.arange(len(cand_y))[:, None]
        sb = b_mat[rows_idx, order]
        sv = v_mat[rows_idx, order]
        step = min_pics - 1
        has_dup = ((sb[:, : n_pics - step] == sb[:, step:]) & (sv[:, : n_pics - step] | sv[:, step:])).any(axis=1)
        uniq_makers = {mk: idx for idx, mk in enumerate(dict.fromkeys(makers))}
        maker_arr = np.array([uniq_makers[mk] for mk in makers], dtype=np.int32)
        maker_bits = (np.uint64(1) << maker_arr.astype(np.uint64)) if len(uniq_makers) <= 64 else None
        for idx in np.flatnonzero(has_dup).tolist():
            best_b = _best_maker_block(sb[idx], sv[idx], order[idx], maker_arr, maker_bits, min_makers, min_pics)
            if best_b is not None:
                by = by0 + int(cand_y[idx])
                bx = bx0 + int(cand_x[idx])
                ref_blocks[by, bx, 0:8] = (255, 255, 0, 0, 0, 0, 0, 0)
                ref_blocks[by, bx, 8:16] = np.frombuffer(best_b.to_bytes(8, sys.byteorder), np.uint8)
                ref_known[max(py0, by * 4) : min(py1, (by + 1) * 4), max(px0, bx * 4) : min(px1, (bx + 1) * 4)] = True
    tpl = bytearray(dds_list[0])
    tpl[dds_fmt.DDS_HEADER_SIZE :] = ref_blocks.tobytes()
    _, _, px = dds_fmt.decode_dds(bytes(tpl))
    ref_rgb = np.frombuffer(bytes(px), np.uint8).reshape(h, w, 4)[..., :3].astype(np.int16)
    return ref_rgb, ref_known


def _match_one_glyph(
    picture: np.ndarray, records: dict, sheet_px: np.ndarray, code: int, cell: tuple[int, int]
) -> tuple[bool, np.ndarray | None]:
    """Match one badge or plate glyph in `picture`; returns (matched, (H, W) alpha>0 mask)."""
    r = records.get(code)
    if r is None:
        return False, None
    gl = sheet_px[r[2] : r[2] + r[4], r[1] : r[1] + r[3]]
    ex, ey = cell[0] + r[5], cell[1] + r[6]
    rx0, ry0 = max(0, ex - 16), max(0, ey - 20)
    rx1, ry1 = min(155, ex + r[3] + 16), min(215, ey + r[4] + 20)
    if rx1 - rx0 < r[3] or ry1 - ry0 < r[4]:
        return False, None
    err, mx, my = match_glyph(picture, gl, (rx0, ry0, rx1, ry1))
    if err >= LAYOUT_MATCH:
        return False, None
    mask = np.zeros(picture.shape[:2], bool)
    mask[my : my + r[4], mx : mx + r[3]] = gl[..., 3] > 0
    return True, mask


def _glyph_cell_fallback(origins: list[tuple[int, int]], cell: tuple[int, int], shape: tuple[int, int]) -> np.ndarray:
    """DXT5-block-aligned union of matched `CELL x CELL` glyph cells clipped to `PANEL`,
    used when a vanilla picture draws alternate badge/plate art not in `vehicles_font`."""
    x0, y0, x1, y1 = PANEL
    oxs = [o[0] for o in origins] or [cell[0]]
    oys = [o[1] for o in origins] or [cell[1]]
    fx0, fy0 = max(x0, min(oxs)), max(y0, min(oys))
    fx1, fy1 = min(x1, max(oxs) + CELL), min(y1, max(oys) + CELL)
    mask = np.zeros(shape, bool)
    mask[fy0:fy1, fx0:fx1] = True
    return _snap_dxt5_blocks(mask)


def _vanilla_glyph_masks(
    pics: list[tuple[str, bytes, np.ndarray]],
    by_pic_glyph: dict[str, tuple[int, int]],
    fonts: Path | None = None,
) -> tuple[np.ndarray, int, int]:
    """Per-picture boolean mask covering badge and plate glyphs (matched 1:1 to vehicles_font,
    dilated by 1 px for integer-match/AA tolerance and snapped to aligned 4 x 4 DXT5 blocks;
    unmatched alternate-art glyphs mask the matched `CELL x CELL` origin union)."""
    sheet, records = glyph_images(fonts)
    spx = sheet.array()
    h, w = PICTURE_SIZE[1], PICTURE_SIZE[0]
    matched: list[list[np.ndarray | None]] = [[None, None] for _ in pics]
    origins: list[list[tuple[int, int]]] = [[], []]
    badges = plates = 0
    for i, (name, _, im) in enumerate(pics):
        codes = by_pic_glyph.get(name)
        if codes is None:
            continue
        for idx, cell in enumerate((BADGE_CELL, PLATE_CELL)):
            ok, raw = _match_one_glyph(im, records, spx, codes[idx], cell)
            if not ok or raw is None:
                continue
            matched[i][idx] = raw
            badges += int(idx == 0)
            plates += int(idx == 1)
            r = records[codes[idx]]
            mb = _mask_box(raw)
            gb = _mask_box(spx[r[2] : r[2] + r[4], r[1] : r[1] + r[3], 3] > 0)
            if mb is not None and gb is not None:
                origins[idx].append((mb[0] - gb[0] - r[5], mb[1] - gb[1] - r[6]))
    fallbacks = (
        _glyph_cell_fallback(origins[0], BADGE_CELL, (h, w)),
        _glyph_cell_fallback(origins[1], PLATE_CELL, (h, w)),
    )
    masks = np.zeros((len(pics), h, w), bool)
    for i, pair in enumerate(matched):
        for idx, raw in enumerate(pair):
            if raw is not None:
                masks[i] |= _snap_dxt5_blocks(_dilate_rect(raw, (1, 1, 1, 1)))
            else:
                masks[i] |= fallbacks[idx]
    return masks, badges, plates
