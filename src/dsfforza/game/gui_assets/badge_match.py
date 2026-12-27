"""Match maker logos and model lettering against emblem candidates."""

from __future__ import annotations

import itertools

import numpy as np

from .image import Image
from .lettering import CHAR_FOLD, NARROW, TEXT_FOLD, _plate_coverage, glyph_strokes

EMBLEM_PLATE_BOX = (98, 34)  # CELL - 1 x dsfcar.image_limits()["plate.png"][1] (vanilla median 97 x 21, p90 99 x 37)
_EMBLEM_WORD_CACHE: dict[tuple[str, float], np.ndarray | None] = {}


def _emblem_blur3(img: np.ndarray) -> np.ndarray:
    p = np.pad(img, 1, mode="edge")
    return (
        p[:-2, :-2]
        + 2 * p[:-2, 1:-1]
        + p[:-2, 2:]
        + 2 * p[1:-1, :-2]
        + 4 * p[1:-1, 1:-1]
        + 2 * p[1:-1, 2:]
        + p[2:, :-2]
        + 2 * p[2:, 1:-1]
        + p[2:, 2:]
    ) / 16.0


def _emblem_sobel(img: np.ndarray) -> np.ndarray:
    p = np.pad(img, 1, mode="edge")
    gx = (p[:-2, 2:] + 2 * p[1:-1, 2:] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[1:-1, :-2] + p[2:, :-2])
    gy = (p[2:, :-2] + 2 * p[2:, 1:-1] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[:-2, 1:-1] + p[:-2, 2:])
    return np.hypot(gx, gy)


def _emblem_ncc(a: np.ndarray, b: np.ndarray) -> float:
    fa, fb = a - a.mean(), b - b.mean()
    denom = float(np.linalg.norm(fa) * np.linalg.norm(fb))
    return float((fa * fb).sum() / denom) if denom > 1e-6 else 0.0


def _emblem_gray_alpha(rgba: np.ndarray, w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    im = Image.from_array(rgba).resize(w, h).array().astype(np.float32)
    alpha = im[..., 3] / 255.0
    gray = (0.299 * im[..., 0] + 0.587 * im[..., 1] + 0.114 * im[..., 2]) / 255.0
    return gray, alpha


def _emblem_foreground_ink(rgba: np.ndarray, w: int, h: int) -> tuple[np.ndarray, bool]:
    """Letter ink map: alpha for alpha-cutout badges, luminance deviation from border for solid plates."""
    gray, alpha = _emblem_gray_alpha(rgba, w, h)
    if (alpha >= 0.45).mean() < 0.78:
        return alpha, False
    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    diff = np.abs(gray - float(np.median(border)))
    mx = float(diff.max())
    return (np.clip(diff / mx, 0.0, 1.0), True) if mx > 0.08 else (alpha, True)


def _emblem_crop_runs(mask: np.ndarray, arr: np.ndarray, *, axis: int, min_span: int, gap_merge: int = 0) -> list:
    on = mask.any(axis=1 - axis)
    padded = np.concatenate([[False], on, [False]])
    starts = np.flatnonzero(~padded[:-1] & padded[1:])
    ends = np.flatnonzero(padded[:-1] & ~padded[1:])
    if len(starts) < 2:
        return []
    runs = [[int(starts[0]), int(ends[0])]]
    for s, e in zip(starts[1:], ends[1:]):
        if gap_merge and int(s) - runs[-1][1] <= gap_merge:
            runs[-1][1] = int(e)
        else:
            runs.append([int(s), int(e)])
    if len(runs) < 2:
        return []
    parts = []
    for s, e in runs:
        if e - s < min_span:
            continue
        sub_m = mask[s:e, :] if axis == 0 else mask[:, s:e]
        sub_a = arr[s:e, :] if axis == 0 else arr[:, s:e]
        ys, xs = np.nonzero(sub_m)
        if not len(ys):
            continue
        crop = sub_a[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        if crop.shape[1] >= 12 and crop.shape[0] >= 10:
            parts.append(crop)
    return parts


def _split_logo_parts(img: Image) -> list[np.ndarray]:
    """Whole maker logo plus cleanly separated horizontal/vertical bands (symbol and wordmark)."""
    arr = img.array()
    mask = arr[..., 3] > 32
    parts = [arr]
    parts.extend(_emblem_crop_runs(mask, arr, axis=0, min_span=10))
    parts.extend(_emblem_crop_runs(mask, arr, axis=1, min_span=15, gap_merge=max(8, int(arr.shape[1] * 0.04))))
    return parts


def _logo_similarity(cand: np.ndarray, logo_part: np.ndarray) -> float:
    """Visual similarity between an extracted emblem and a Forza maker logo (or logo band)."""
    ah, aw = cand.shape[:2]
    bh, bw = logo_part.shape[:2]
    asp_a, asp_b = aw / max(1, ah), bw / max(1, bh)
    if max(asp_a, asp_b) / max(min(asp_a, asp_b), 1e-6) > 1.95:
        return 0.0
    tw = 48
    th = max(14, min(48, int(round(48.0 / max(0.5, 0.5 * (asp_a + asp_b))))))
    ga, aa = _emblem_gray_alpha(cand, tw, th)
    gb, ab = _emblem_gray_alpha(logo_part, tw, th)
    ea = _emblem_blur3(_emblem_sobel(ga * aa) + 0.5 * _emblem_sobel(aa))
    eb = _emblem_blur3(_emblem_sobel(gb * ab) + 0.5 * _emblem_sobel(ab))
    edge_ncc = _emblem_ncc(ea, eb)
    alpha_ncc = _emblem_ncc(_emblem_blur3(aa), _emblem_blur3(ab))
    gray_ncc = abs(_emblem_ncc(ga * aa, gb * ab))
    ba, bb = aa >= 0.45, ab >= 0.45
    iou = float((ba & bb).sum()) / max(1, int((ba | bb).sum()))
    if ba.mean() > 0.72 and bb.mean() > 0.72:
        return float(0.45 * edge_ncc + 0.35 * gray_ncc + 0.20 * iou) if max(edge_ncc, gray_ncc) > 0.30 else 0.0
    ink_ncc = 0.0
    if ba.mean() > 0.78 and bb.mean() <= 0.72:
        fc, _ = _emblem_foreground_ink(cand, tw, th)
        ink_ncc = max(
            _emblem_ncc(_emblem_blur3(fc), _emblem_blur3(ab)), _emblem_ncc(_emblem_blur3(1.0 - fc), _emblem_blur3(ab))
        )
    return float(max(alpha_ncc, ink_ncc, 0.5 * alpha_ncc + 0.5 * edge_ncc, 0.65 * edge_ncc + 0.35 * iou))


def _clean_word_mask(text: str, italic: float = 0.0) -> np.ndarray | None:
    """Core-only stroke mask (no dark outline) used for shift-tolerant wordmark comparison."""
    key = (text, italic)
    if key in _EMBLEM_WORD_CACHE:
        return _EMBLEM_WORD_CACHE[key]
    folded = text.upper().translate(TEXT_FOLD)
    height = 36
    cell = height / 9.0
    stroke, advance = cell * 0.85, 5.4 * cell
    widths = [advance * (0.6 if ch == " " else NARROW.get(CHAR_FOLD.get(ch, ch), 1)) for ch in folded]
    glyphs = [glyph_strokes(ch) or [] for ch in folded]
    segs = []
    x = stroke + 2.0
    for lines, w in zip(glyphs, widths):
        for line in lines:
            pts = [(x + gx * cell + italic * (6 - gy) * cell, 1.5 * cell + gy * cell) for gx, gy in line]
            segs.extend(itertools.pairwise(pts))
        x += w
    result: np.ndarray | None = None
    if segs:
        width = int(sum(widths) + 2 * stroke + italic * 6 * cell + 4)
        core, _ = _plate_coverage(segs, width, height, 2, stroke, 0.0, stroke + 1.0)
        ys, xs = np.nonzero(core > 0)
        if len(ys):
            result = (core[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1] > 0).astype(np.float32)
    _EMBLEM_WORD_CACHE[key] = result
    return result


def _resize_mask_f32(arr: np.ndarray, w: int, h: int) -> np.ndarray:
    u8 = np.zeros((*arr.shape, 4), np.uint8)
    u8[..., 3] = np.clip(np.round(arr * 255), 0, 255).astype(np.uint8)
    return Image.from_array(u8).resize(w, h).array()[..., 3].astype(np.float32) / 255.0


def _word_ncc(cand_rgba: np.ndarray, text: str) -> float:
    clean = "".join(ch for ch in text.upper() if ch.isalnum() or ch in " -&/").strip()
    if len(clean) < 2:
        return 0.0
    ah, aw = cand_rgba.shape[:2]
    asp_c = aw / max(1, ah)
    best = 0.0
    for italic in (0.0, 0.20):
        tpl = _clean_word_mask(clean, italic)
        if tpl is None:
            continue
        asp_t = tpl.shape[1] / max(1, tpl.shape[0])
        if max(asp_c, asp_t) / max(min(asp_c, asp_t), 1e-6) > 2.8:
            continue
        th = 20
        tw = max(24, min(96, int(round(th * asp_c))))
        raw_fc, is_solid = _emblem_foreground_ink(cand_rgba, tw, th)
        fc, ft = _emblem_blur3(raw_fc), _emblem_blur3(_resize_mask_f32(tpl, tw, th))
        s = max(
            _emblem_ncc(fc[:, max(0, dx) : tw + min(0, dx)], ft[:, max(0, -dx) : tw + min(0, -dx)])
            for dx in (-2, -1, 0, 1, 2)
        )
        if is_solid:
            s_inv = max(
                _emblem_ncc(1.0 - fc[:, max(0, dx) : tw + min(0, dx)], ft[:, max(0, -dx) : tw + min(0, -dx)])
                for dx in (-2, -1, 0, 1, 2)
            )
            s = max(s, s_inv)
        best = max(best, s)
    return best


def _word_match_score(cand_rgba: np.ndarray, text: str, *, allow_subcrop: bool = False) -> float:
    s = _word_ncc(cand_rgba, text)
    if allow_subcrop and len(text) >= 5:
        ah, aw = cand_rgba.shape[:2]
        if aw / max(1, ah) >= 3.5:
            sub = cand_rgba[:, int(round(aw * 0.18)) :]
            if sub.shape[1] >= 16:
                s = max(s, _word_ncc(sub, text))
    return s


def _make_word_candidates(make: str) -> list[str]:
    up = make.upper().strip()
    out = [up]
    if "-" in up:
        out.append(up.split("-")[0])
    if " " in up:
        out.extend(w for w in up.split() if len(w) >= 3)
    return [w for w in dict.fromkeys(out) if len(w) >= 3]


def _model_word_candidates(model: str, make_words: list[str], family: str | None = None) -> list[str]:
    up = model.upper().strip()
    mk_set = set(make_words)
    raw_words = [w for w in up.split() if w and not w.startswith("#")]
    filtered = [w for w in raw_words if w not in mk_set and not (len(w) == 4 and w.isdigit())]
    cands = [" ".join(filtered)] if filtered else []
    split_words = [w for w in up.replace("-", " ").split() if w]
    cands.extend(w for w in raw_words + split_words if len(w) >= 2 and not w.startswith("#") and w not in mk_set)
    for a, b in itertools.pairwise(filtered):
        cands.extend((f"{a} {b}", f"{a}{b}"))
    if family:
        fup = family.upper().strip()
        if len(fup) >= 2 and fup not in mk_set:
            cands.append(fup)
    return list(dict.fromkeys(cands))


def _are_mirror_symmetric(a: dict, b: dict) -> bool:
    ax, ay, az = a["pos"]
    bx, by, bz = b["pos"]
    if ax * bx >= 0 or abs(ax + bx) > 0.08 or abs(ay - by) > 0.06 or abs(az - bz) > 0.08:
        return False
    if abs(a["w_cm"] - b["w_cm"]) / max(a["w_cm"], b["w_cm"]) > 0.18:
        return False
    if abs(a["h_cm"] - b["h_cm"]) / max(a["h_cm"], b["h_cm"]) > 0.18:
        return False
    ga, aa = _emblem_gray_alpha(a["raw"], 32, 16)
    gb, ab = _emblem_gray_alpha(b["raw"], 32, 16)
    sim = max(
        _emblem_ncc(aa, ab),
        _emblem_ncc(aa, ab[:, ::-1]),
        _emblem_ncc(ga * aa, gb * ab),
        _emblem_ncc(ga * aa, (gb * ab)[:, ::-1]),
    )
    return sim >= 0.72


def _combine_emblems_side_by_side(left_img: np.ndarray, right_img: np.ndarray) -> np.ndarray:
    h = min(max(left_img.shape[0], right_img.shape[0], 34), 68)
    im_l, im_r = Image.from_array(left_img).fit(240, h), Image.from_array(right_img).fit(240, h)
    gap = max(4, round(min(im_l.h, im_r.h) * 0.28))
    out_h = max(im_l.h, im_r.h)
    out = Image(im_l.w + gap + im_r.w, out_h)
    out.paste(im_l, 0, (out_h - im_l.h) // 2)
    out.paste(im_r, im_l.w + gap, (out_h - im_r.h) // 2)
    return out.array()


def _pick_emblem_from_kept(kept: list[dict]) -> np.ndarray | None:
    def _rank_rear(c: dict) -> float:
        return -(c["mod_sim"] * 2.0 + min(c["w_cm"], 25.0) / 25.0)

    rl = sorted((c for c in kept if c["zone"] == "rear_left"), key=_rank_rear)
    rr = sorted((c for c in kept if c["zone"] == "rear_right"), key=_rank_rear)
    rc = sorted((c for c in kept if c["zone"] == "rear_center"), key=lambda c: -c["mod_sim"])
    sd = sorted((c for c in kept if c["zone"].startswith("side_")), key=lambda c: -c["mod_sim"])
    best_rc = rc[0] if rc and rc[0]["mod_sim"] >= 0.44 else None

    if rl or rr:
        best_off_mod = max((c["mod_sim"] for c in rl[:1] + rr[:1]), default=0.0)
        if best_rc is not None and best_rc["mod_sim"] >= max(0.48, best_off_mod + 0.15):
            return best_rc["img"]
        if rl and rr:
            a, b = rl[0], rr[0]
            comb = _combine_emblems_side_by_side(a["img"], b["img"])
            if abs(a["pos"][1] - b["pos"][1]) <= 0.20 and comb.shape[1] / max(1, comb.shape[0]) <= 9.0:
                return comb
            return (a if (a["mod_sim"], a["w_cm"]) >= (b["mod_sim"], b["w_cm"]) else b)["img"]
        return (rl[0] if rl else rr[0])["img"]
    if best_rc is not None:
        return best_rc["img"]
    if sd and sd[0]["mod_sim"] >= 0.46:
        return sd[0]["img"]
    return None


def _select_emblem_plate(
    clusters: list[dict],
    make: str,
    model: str,
    *,
    family: str | None = None,
    logo_parts: list[np.ndarray] = (),
    max_w: int = EMBLEM_PLATE_BOX[0],
    max_h: int = EMBLEM_PLATE_BOX[1],
) -> Image | None:
    if not clusters:
        return None
    sym_ids = {
        cid
        for a in clusters
        if a["zone"] == "rear_left"
        for b in clusters
        if b["zone"] == "rear_right" and _are_mirror_symmetric(a, b)
        for cid in (id(a), id(b))
    }
    mk_words = _make_word_candidates(make)
    mod_words = _model_word_candidates(model, mk_words, family)
    kept = []
    for c in clusters:
        if id(c) in sym_ids:
            continue
        l_sim = max((_logo_similarity(c["raw"], lp) for lp in logo_parts), default=0.0)
        if l_sim >= 0.46:
            continue
        mk_sim = max((_word_match_score(c["raw"], w, allow_subcrop=True) for w in mk_words), default=0.0)
        mod_sim = max((_word_match_score(c["raw"], w) for w in mod_words), default=0.0)
        if (mk_sim >= 0.29 and mk_sim >= mod_sim + 0.12) or (l_sim >= 0.34 and mk_sim >= 0.20 and mk_sim > mod_sim):
            continue
        if c["w_cm"] < 6.0 and c["aspect"] < 2.2 and mod_sim < 0.45:
            continue
        kept.append({**c, "mod_sim": mod_sim})
    chosen = _pick_emblem_from_kept(kept) if kept else None
    if chosen is None:
        return None
    plate = Image.from_array(chosen).fit(max_w, max_h)
    plate.kind = "plate"
    return plate
