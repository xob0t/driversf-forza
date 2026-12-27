"""Connected-component labelling, convex hulls, discrete bar segments, and edge pieces."""

from __future__ import annotations

import itertools
import math

import numpy as np

from dsfforza.convert.digital_dash.model import (
    CELL_SHOWN,
    CHANGES,
    EDGE_SHOWN,
    LIT_DIFFERENCE,
    SEGMENT_DETAIL,
    SEGMENT_FOREIGN,
    SEGMENT_HULL,
    SEGMENT_STEPS,
)
from dsfforza.convert.digital_dash.rpm_cells import static_detail
from dsfforza.convert.digital_dash.scene import _shown_box


def _union_adjacent_runs(sr_l: list[int], sc_l: list[int], ec_l: list[int]) -> list[int]:
    """Union-find parents for 8-connected horizontal runs."""
    n_runs = len(sr_l)
    parent = list(range(n_runs))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    row_ranges: list[tuple[int, int]] = []
    idx = 0
    while idx < n_runs:
        r0, j = sr_l[idx], idx + 1
        while j < n_runs and sr_l[j] == r0:
            j += 1
        row_ranges.append((idx, j))
        idx = j
    for (p0, p1), (c0, c1) in itertools.pairwise(row_ranges):
        if sr_l[c0] != sr_l[p0] + 1:
            continue
        pi, ci = p0, c0
        while pi < p1 and ci < c1:
            if sc_l[pi] <= ec_l[ci] and sc_l[ci] <= ec_l[pi]:
                ra, rb = find(pi), find(ci)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
            if ec_l[pi] < ec_l[ci]:
                pi += 1
            else:
                ci += 1
    return [find(i) for i in range(n_runs)]


def _mask_runs_cropped(mask):
    """Crop boolean mask to its tight True bbox and return (ry0, cx0, sr_l, sc_l, ec_l) or None."""
    row_any = mask.any(axis=1)
    if not row_any.any():
        return None
    ry = np.flatnonzero(row_any)
    ry0, ry1 = int(ry[0]), int(ry[-1]) + 1
    sub = mask[ry0:ry1]
    cx = np.flatnonzero(sub.any(axis=0))
    cx0, cx1 = int(cx[0]), int(cx[-1]) + 1
    sub = sub[:, cx0:cx1]
    sh, sw = sub.shape
    padded = np.zeros((sh, sw + 2), dtype=np.int8)
    padded[:, 1:-1] = sub
    diff = np.diff(padded, axis=1)
    sr, sc = np.nonzero(diff == 1)
    _, ec = np.nonzero(diff == -1)
    if not len(sr):
        return None
    return ry0, cx0, sr.tolist(), sc.tolist(), ec.tolist()


def _labels(mask):
    """The 8-connected groups of a boolean mask: (label image, -1 off the mask; their
    bounding boxes (x0, x1, y0, y1) by label)."""
    h, w = mask.shape
    labels = np.full((h, w), -1, np.int32)
    got = _mask_runs_cropped(mask)
    if got is None:
        return labels, []
    ry0, cx0, sr_l, sc_l, ec_l = got
    roots = _union_adjacent_runs(sr_l, sc_l, ec_l)
    root_to_lab: dict[int, int] = {}
    boxes_mut: list[list[int]] = []
    for rt, r, x0, x1 in zip(roots, sr_l, sc_l, ec_l, strict=True):
        ar, ax0, ax1 = r + ry0, x0 + cx0, x1 + cx0
        lab = root_to_lab.get(rt)
        if lab is None:
            lab = len(boxes_mut)
            root_to_lab[rt] = lab
            boxes_mut.append([ax0, ax1, ar, ar + 1])
        else:
            b = boxes_mut[lab]
            b[0] = min(b[0], ax0)
            b[1] = max(b[1], ax1)
            b[3] = max(b[3], ar + 1)
        labels[ar, ax0:ax1] = lab
    return labels, [tuple(b) for b in boxes_mut]


def _components(mask) -> list:
    """Bounding boxes (x0, x1, y0, y1) of the 8-connected groups of a boolean mask."""
    got = _mask_runs_cropped(mask)
    if got is None:
        return []
    ry0, cx0, sr_l, sc_l, ec_l = got
    roots = _union_adjacent_runs(sr_l, sc_l, ec_l)
    root_to_lab: dict[int, int] = {}
    boxes_mut: list[list[int]] = []
    for rt, r, x0, x1 in zip(roots, sr_l, sc_l, ec_l, strict=True):
        ar, ax0, ax1 = r + ry0, x0 + cx0, x1 + cx0
        lab = root_to_lab.get(rt)
        if lab is None:
            lab = len(boxes_mut)
            root_to_lab[rt] = lab
            boxes_mut.append([ax0, ax1, ar, ar + 1])
        else:
            b = boxes_mut[lab]
            b[0] = min(b[0], ax0)
            b[1] = max(b[1], ax1)
            b[3] = max(b[3], ar + 1)
    return [tuple(b) for b in boxes_mut]


def _hull(group, x0: int, y0: int, corners: bool = True) -> list:
    """Convex hull of the True pixels of `group` (a mask whose top left pixel is (x0, y0)):
    of their corners (a polygon covering them), or of their centres."""
    col_any = group.any(axis=0)
    xs = np.flatnonzero(col_any)
    if not len(xs):
        return []
    sub = group[:, xs]
    ymin = np.argmax(sub, axis=0)
    ymax = group.shape[0] - 1 - np.argmax(sub[::-1], axis=0)
    if corners:
        pts_set = set()
        for x, y_lo, y_hi in zip(xs.tolist(), ymin.tolist(), ymax.tolist(), strict=True):
            xx = x0 + x
            pts_set.add((xx, y0 + y_lo))
            pts_set.add((xx + 1, y0 + y_lo))
            pts_set.add((xx, y0 + y_hi + 1))
            pts_set.add((xx + 1, y0 + y_hi + 1))
        pts = sorted(pts_set)
    else:
        pts_set = set()
        for x, y_lo, y_hi in zip(xs.tolist(), ymin.tolist(), ymax.tolist(), strict=True):
            xx = x0 + x + 0.5
            pts_set.add((xx, y0 + y_lo + 0.5))
            if y_hi != y_lo:
                pts_set.add((xx, y0 + y_hi + 0.5))
        pts = sorted(pts_set)
    if len(pts) < 3:
        return pts

    def half(points):
        out = []
        for q in points:
            qx, qy = q
            while len(out) >= 2:
                ox, oy = out[-2]
                ax, ay = out[-1]
                if (ax - ox) * (qy - oy) - (ay - oy) * (qx - ox) <= 0:
                    out.pop()
                else:
                    break
            out.append(q)
        return out

    lower, upper = half(pts), half(pts[::-1])
    return lower[:-1] + upper[:-1]


def _area(poly) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1], strict=True))) / 2


def _polygon_mask(poly, box):
    """Pixels of `box` (x0, x1, y0, y1) whose centres are inside the polygon."""
    from PIL import Image, ImageDraw

    x0, x1, y0, y1 = box
    img = Image.new("L", (x1 - x0, y1 - y0), 0)
    ImageDraw.Draw(img).polygon([(x - x0 - 0.5, y - y0 - 0.5) for x, y in poly], fill=255)
    return np.asarray(img) > 0


def _means(base, ev_step, ev_col, on, box, k: int):
    """(rest, colours, steps) of a piece lit at step k over the pixels `on` (a mask of
    `box`): their mean colours at rest and after each change, like bar_cells' cells; None
    if they hardly change."""
    x0, x1, y0, y1 = box
    on = on.reshape(-1)
    if not on.any():
        return None
    rest = base[y0:y1, x0:x1, :3].reshape(-1, 3)[on].mean(0)
    state, colours = base[y0:y1, x0:x1, :3], []
    for level in range(CHANGES):
        state = np.where((ev_step[level][y0:y1, x0:x1] >= 0)[..., None], ev_col[level][y0:y1, x0:x1], state)
        colours.append(state.reshape(-1, 3)[on].mean(0))
    if np.abs(colours[0] - rest).max() <= LIT_DIFFERENCE:
        return None
    first = ev_step[0][y0:y1, x0:x1].reshape(-1)[on]
    steps, lit = [int(k)], first >= 0
    for level in range(1, CHANGES):
        later = ev_step[level][y0:y1, x0:x1].reshape(-1)[on]
        has = lit & (later >= 0)
        steps.append(int(k + np.median(later[has] - first[has])) if has.sum() * 2 >= max(1, lit.sum()) else -1)
    return rest, np.stack(colours), steps


def _rect(box) -> list:
    x0, x1, y0, y1 = box
    return [(x0, y1), (x1, y1), (x1, y0), (x0, y0)]


def _segment_labels(mask):
    """The parts of a boolean mask joined only by bridges a pixel or two wide (the
    antialiased pixels under a segmented bar's separators): the mask opened (eroded by a
    pixel, labelled, grown back by two inside the mask). Pixels of no part are -1."""
    m = np.pad(mask, 1)
    core = mask & m[:-2, 1:-1] & m[2:, 1:-1] & m[1:-1, :-2] & m[1:-1, 2:]
    labels, _ = _labels(core)
    for _ in range(2):
        grown = labels.copy()
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            shifted = np.full(labels.shape, -1, np.int32)
            ys = slice(max(0, dy), labels.shape[0] + min(0, dy))
            yd = slice(max(0, -dy), labels.shape[0] + min(0, -dy))
            xs = slice(max(0, dx), labels.shape[1] + min(0, dx))
            xd = slice(max(0, -dx), labels.shape[1] + min(0, -dx))
            shifted[yd, xd] = labels[ys, xs]
            take = mask & (grown < 0) & (shifted >= 0)
            grown[take] = shifted[take]
        labels = grown
    count = int(labels.max()) + 1
    ys, xs = np.nonzero(labels >= 0)
    ns = labels[ys, xs]
    lo_x, lo_y = np.full(count, labels.shape[1]), np.full(count, labels.shape[0])
    hi_x, hi_y = np.zeros(count, int), np.zeros(count, int)
    np.minimum.at(lo_x, ns, xs)
    np.minimum.at(lo_y, ns, ys)
    np.maximum.at(hi_x, ns, xs + 1)
    np.maximum.at(hi_y, ns, ys + 1)
    return labels, [(int(a), int(b), int(c), int(d)) for a, b, c, d in zip(lo_x, hi_x, lo_y, hi_y, strict=True)]


def bar_segments(base, ev_step, ev_col, shown, detail, c: int):
    """Segments: parts of what the rpm lights (`_segment_labels`: joined to the rest by
    bridges a pixel or two wide at most) lit within SEGMENT_STEPS steps and nearly convex,
    each one piece over its convex hull, lit at its median step: shift lights and LEDs (the Zonda
    Cinque's, on displays of their own), the segments of segmented bars (GranTurismo S,
    599XX, LP700-4). Cells would cut a segment into parts, each mostly off a light's
    display or over the separators between segments. The hull is the segment's core's
    (its rim may reach over a separator); it takes in at most SEGMENT_FOREIGN of other
    lit pixels or earlier segments and SEGMENT_DETAIL of static detail or pixels off the
    display. Specks under half a cell (a needle's trace) are left to the cells,
    which average them as the eye would. Returns ([(outline, rest, colours, steps)], the
    pixels the segments cover)."""
    first = ev_step[0]
    lit_mask = first >= 0
    lit_padded = np.pad(lit_mask, 1)
    labels, boxes = _segment_labels(lit_mask)
    covered = np.zeros(first.shape, bool)
    out = []
    for n, (x0, x1, y0, y1) in enumerate(boxes):
        group = labels[y0:y1, x0:x1] == n
        s = first[y0:y1, x0:x1][group]
        if s.max() - s.min() > SEGMENT_STEPS or min(x1 - x0, y1 - y0) < c / 2 or group.sum() < c * c / 4:
            continue
        outline = _hull(group, x0, y0)
        if len(outline) < 3 or _area(outline) > SEGMENT_HULL * group.sum():
            continue  # not convex (an arc lit at one step): cells
        # The piece covers the segment's core (pixels whose 4 neighbours are lit too): its
        # antialiased rim may reach over a separator.
        lit = lit_padded[y0 : y1 + 2, x0 : x1 + 2]
        core = group & lit[:-2, 1:-1] & lit[2:, 1:-1] & lit[1:-1, :-2] & lit[1:-1, 2:]
        if core.sum() < 3:
            continue
        hull = _hull(core, x0, y0)
        box = (x0, x1, y0, y1)
        inside = _polygon_mask(_hull(core, x0, y0, corners=False), box) | core
        if (
            len(hull) < 3
            or (inside & (detail[y0:y1, x0:x1] | ~shown[y0:y1, x0:x1])).sum() > SEGMENT_DETAIL * inside.sum()
        ):
            continue
        other = (labels[y0:y1, x0:x1] != n) & (first[y0:y1, x0:x1] >= 0) | covered[y0:y1, x0:x1]
        if (inside & other).sum() > SEGMENT_FOREIGN * inside.sum():
            continue
        m = _means(base, ev_step, ev_col, group, box, int(np.median(s)))
        if m is None:
            continue
        covered[y0:y1, x0:x1] |= inside | group
        out.append((hull, *m))
    return out, covered


def edge_pieces(base, ev_step, ev_col, shown, in_cell, c: int, detail=None) -> list:
    """The rpm's changes the segments and cells leave out (a bar along a display's edge,
    where cells are mostly off the display), per step and connected group as one
    rectangle: its box if EDGE_SHOWN of it is on the display, else the rows and columns of
    the box CELL_SHOWN shown. Each is off every drawn cell and earlier piece, a cell or
    more on each side (no slivers), and takes the mean colours of its shown pixels:
    [(outline, rest, colours, steps)] like bar_segments. `detail`: static_detail of these,
    if made already."""
    first = ev_step[0]
    if detail is None:
        detail = static_detail(base, ev_step, shown, c)
    taken = in_cell | detail  # drawn cells, detail, then each edge piece
    left = (first >= 0) & ~taken
    if not left.any():
        return []
    ly_nz = np.flatnonzero(left.any(axis=1))
    lx_nz = np.flatnonzero(left.any(axis=0))
    ly0, ly1 = int(ly_nz[0]), int(ly_nz[-1]) + 1
    lx0, lx1 = int(lx_nz[0]), int(lx_nz[-1]) + 1
    left_sub = left[ly0:ly1, lx0:lx1]
    first_sub = first[ly0:ly1, lx0:lx1]
    out = []
    for k in np.unique(first_sub[left_sub]):
        for bx0, bx1, by0, by1 in _components(left_sub & (first_sub == k)):
            x0, x1, y0, y1 = lx0 + bx0, lx0 + bx1, ly0 + by0, ly0 + by1
            if taken[y0:y1, x0:x1].any() or shown[y0:y1, x0:x1].mean() < EDGE_SHOWN:
                free_box = shown[y0:y1, x0:x1] & ~taken[y0:y1, x0:x1]
                (a, b), (t, u) = _shown_box(free_box, (0, x1 - x0, 0, y1 - y0), CELL_SHOWN)
                nx0, nx1 = x0 + int(math.floor(a)), x0 + int(math.ceil(b))
                ny0, ny1 = y0 + int(math.floor(t)), y0 + int(math.ceil(u))
                x0, x1, y0, y1 = nx0, nx1, ny0, ny1
                if x1 <= x0 or y1 <= y0 or not (shown[y0:y1, x0:x1] & ~taken[y0:y1, x0:x1]).all():
                    continue
            if min(x1 - x0, y1 - y0) < c:
                continue
            m = _means(base, ev_step, ev_col, shown[y0:y1, x0:x1], (x0, x1, y0, y1), int(k))
            if m is None:
                continue
            taken[y0:y1, x0:x1] = True
            out.append((_rect((x0, x1, y0, y1)), *m))
    return out
