"""Stroke lettering, nameplates and maker badges."""

from __future__ import annotations

import itertools
import math

import numpy as np

from dsfforza.game import plate_fonts

from .image import Image
from .layout import BADGE_BOX, CELL

# --- nameplates: a small stroke font ----------------------------------------------------
# Strokes on a 4 x 6 grid (x right, y down); each glyph is a list of polylines.
# TODO(fit, #139): the letterforms and the chrome look of _text_plate are drawn by eye "in the
# style of" vanilla's plates, which are each car's own logotype (no typeset font to measure).
# Model labels use this only without a usable source UI face or glyph. Also used for maker badges.

STROKES = {
    "A": [[(0, 6), (0, 2), (2, 0), (4, 2), (4, 6)], [(0, 3.5), (4, 3.5)]],
    "B": [[(0, 0), (0, 6), (3, 6), (4, 5), (4, 4), (3, 3), (0, 3)], [(0, 0), (3, 0), (4, 1), (4, 2), (3, 3)]],
    "C": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 5), (1, 6), (3, 6), (4, 5)]],
    "D": [[(0, 0), (0, 6), (3, 6), (4, 5), (4, 1), (3, 0), (0, 0)]],
    "E": [[(4, 0), (0, 0), (0, 6), (4, 6)], [(0, 3), (3, 3)]],
    "F": [[(4, 0), (0, 0), (0, 6)], [(0, 3), (3, 3)]],
    "G": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 5), (1, 6), (3, 6), (4, 5), (4, 3), (2, 3)]],
    "H": [[(0, 0), (0, 6)], [(4, 0), (4, 6)], [(0, 3), (4, 3)]],
    "I": [[(1, 0), (3, 0)], [(2, 0), (2, 6)], [(1, 6), (3, 6)]],
    "J": [[(4, 0), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "K": [[(0, 0), (0, 6)], [(4, 0), (0, 3.5)], [(1.3, 2.7), (4, 6)]],
    "L": [[(0, 0), (0, 6), (4, 6)]],
    "M": [[(0, 6), (0, 0), (2, 3), (4, 0), (4, 6)]],
    "N": [[(0, 6), (0, 0), (4, 6), (4, 0)]],
    "O": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)]],
    "P": [[(0, 6), (0, 0), (3, 0), (4, 1), (4, 2), (3, 3), (0, 3)]],
    "Q": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)], [(2.5, 4.5), (4, 6)]],
    "R": [[(0, 6), (0, 0), (3, 0), (4, 1), (4, 2), (3, 3), (0, 3)], [(2, 3), (4, 6)]],
    "S": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 2), (1, 3), (3, 3), (4, 4), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "T": [[(0, 0), (4, 0)], [(2, 0), (2, 6)]],
    "U": [[(0, 0), (0, 5), (1, 6), (3, 6), (4, 5), (4, 0)]],
    "V": [[(0, 0), (2, 6), (4, 0)]],
    "W": [[(0, 0), (1, 6), (2, 3), (3, 6), (4, 0)]],
    "X": [[(0, 0), (4, 6)], [(4, 0), (0, 6)]],
    "Y": [[(0, 0), (2, 3), (4, 0)], [(2, 3), (2, 6)]],
    "Z": [[(0, 0), (4, 0), (0, 6), (4, 6)]],
    "0": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)], [(4, 1), (0, 5)]],
    "1": [[(1, 1), (2, 0), (2, 6)], [(1, 6), (3, 6)]],
    "2": [[(0, 1), (1, 0), (3, 0), (4, 1), (4, 2), (0, 6), (4, 6)]],
    "3": [[(0, 1), (1, 0), (3, 0), (4, 1), (4, 2), (3, 3), (1, 3)], [(3, 3), (4, 4), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "4": [[(3, 6), (3, 0), (0, 4), (4, 4)]],
    "5": [[(4, 0), (0, 0), (0, 3), (3, 3), (4, 4), (4, 5), (3, 6), (0, 6)]],
    "6": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 5), (1, 6), (3, 6), (4, 5), (4, 4), (3, 3), (0, 3)]],
    "7": [[(0, 0), (4, 0), (1.5, 6)]],
    "8": [
        [
            (1, 3),
            (0, 2),
            (0, 1),
            (1, 0),
            (3, 0),
            (4, 1),
            (4, 2),
            (3, 3),
            (1, 3),
            (0, 4),
            (0, 5),
            (1, 6),
            (3, 6),
            (4, 5),
            (4, 4),
            (3, 3),
        ]
    ],
    "9": [[(4, 3), (1, 3), (0, 2), (0, 1), (1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "-": [[(0.5, 3.2), (3.5, 3.2)]],
    ".": [[(1.8, 5.8), (2.2, 5.8)]],
    "/": [[(0, 6), (4, 0)]],
    "&": [[(4, 6), (1, 2), (1, 1), (2, 0), (3, 1), (3, 2), (0, 4), (0, 5), (1, 6), (2, 6), (4, 4)]],
    "#": [[(1.4, 0), (0.6, 6)], [(3.4, 0), (2.6, 6)], [(0, 2), (4, 2)], [(0, 4), (4, 4)]],
    "'": [[(1, 0), (1, 1.6)]],
    '"': [[(1, 0), (1, 1.6)], [(2.6, 0), (2.6, 1.6)]],
    "(": [[(3, 0), (2, 1), (1.6, 3), (2, 5), (3, 6)]],
    ")": [[(1, 0), (2, 1), (2.4, 3), (2, 5), (1, 6)]],
    ",": [[(1.3, 5.6), (0.7, 7)]],
    ":": [[(1, 1.8), (1, 1.8)], [(1, 5.8), (1, 5.8)]],
    "!": [[(1, 0), (1, 3.8)], [(1, 5.8), (1, 5.8)]],
    "+": [[(0.5, 3.2), (3.5, 3.2)], [(2, 1.7), (2, 4.7)]],
    # letters NFD does not split into a base and a mark
    "Ø": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)], [(4.4, -0.6), (-0.4, 6.6)]],
    "Æ": [[(0, 6), (0, 2), (2, 0), (4, 0)], [(2, 0), (2, 6), (4, 6)], [(0, 3.5), (3.4, 3.5)]],
    "Œ": [[(4, 0), (1, 0), (0, 1), (0, 5), (1, 6), (4, 6)], [(2, 0), (2, 6)], [(2, 3), (3.6, 3)]],
    "Ł": [[(0.8, 0), (0.8, 6), (4, 6)], [(-0.4, 3.8), (2.2, 2.2)]],
    "Đ": [[(0.6, 0), (0.6, 6), (3.2, 6), (4, 5), (4, 1), (3.2, 0), (0.6, 0)], [(-0.6, 3), (2, 3)]],
    "Þ": [[(0, 0), (0, 6)], [(0, 1.4), (3, 1.4), (4, 2.4), (4, 3.4), (3, 4.4), (0, 4.4)]],
    "Ħ": [[(0, 0), (0, 6)], [(4, 0), (4, 6)], [(0, 3.4), (4, 3.4)], [(-0.6, 1.4), (4.6, 1.4)]],
    "Ŧ": [[(0, 0), (4, 0)], [(2, 0), (2, 6)], [(0.8, 3), (3.2, 3)]],
    "Ŋ": [[(0, 6), (0, 0)], [(0, 1), (1, 0), (3, 0), (4, 1), (4, 7), (3, 8), (2, 8)]],
}
STROKES["Ð"] = STROKES["Đ"]

# Diacritics: a precomposed letter (É, Ó, Ü, Ñ, Ç, Å, Č, ...) is drawn as its
# NFD base letter plus these strokes. The letters are bold (a stroke is
# almost 2 units wide), so marks above sit clear of the letter's top at y 0 and
# go up to about y -3.4, marks below go down to about y 8.6; _text_plate gives
# the plate that much more height only when a text has such a mark.
MARKS_ABOVE = {
    "\N{COMBINING GRAVE ACCENT}": [[(1.0, -3.4), (2.6, -2.4)]],
    "\N{COMBINING ACUTE ACCENT}": [[(1.4, -2.4), (3.0, -3.4)]],
    "\N{COMBINING CIRCUMFLEX ACCENT}": [[(0.6, -2.4), (2, -3.4), (3.4, -2.4)]],
    "\N{COMBINING TILDE}": [[(0.2, -2.5), (1.2, -3.4), (2.8, -2.5), (3.8, -3.4)]],
    "\N{COMBINING MACRON}": [[(0.6, -2.9), (3.4, -2.9)]],
    "\N{COMBINING BREVE}": [[(0.6, -3.4), (1.3, -2.5), (2.7, -2.5), (3.4, -3.4)]],
    "\N{COMBINING DOT ABOVE}": [[(2, -2.9), (2, -2.9)]],
    "\N{COMBINING DIAERESIS}": [[(0.8, -2.9), (0.8, -2.9)], [(3.2, -2.9), (3.2, -2.9)]],
    "\N{COMBINING RING ABOVE}": [[(2, -2.2), (2.8, -3.0), (2, -3.8), (1.2, -3.0), (2, -2.2)]],
    "\N{COMBINING DOUBLE ACUTE ACCENT}": [[(0.6, -2.4), (1.8, -3.4)], [(2.4, -2.4), (3.6, -3.4)]],
    "\N{COMBINING CARON}": [[(0.6, -3.4), (2, -2.4), (3.4, -3.4)]],
}
MARKS_BELOW = {
    "\N{COMBINING DOT BELOW}": [[(2, 8.0), (2, 8.0)]],
    "\N{COMBINING COMMA BELOW}": [[(2.3, 7.6), (1.7, 8.6)]],
    "\N{COMBINING CEDILLA}": [[(2, 6), (2.4, 7.4), (3.0, 7.8), (2.4, 8.6), (1.2, 8.6)]],
    "\N{COMBINING OGONEK}": [[(3.6, 6), (2.8, 7.4), (3.4, 8.6), (4.2, 8.6)]],
}
# Advance of the narrow punctuation drawn at x 1 (a share of a letter's 5.4 units, a
# space's is 0.6): 2.4 units between its stroke and the neighbours' stems either side.
NARROW = {"'": 0.63, ",": 0.63, ":": 0.63, "!": 0.63, '"': 0.93}
MARK_STACK = 2.2  # a second mark above another (Vietnamese) sits this much higher
# Characters drawn as another one (typographic quotes and dashes in Forza's names).
CHAR_FOLD = {
    "\N{RIGHT SINGLE QUOTATION MARK}": "'",
    "\N{LEFT SINGLE QUOTATION MARK}": "'",
    "\N{LEFT DOUBLE QUOTATION MARK}": '"',
    "\N{RIGHT DOUBLE QUOTATION MARK}": '"',
    "\N{EN DASH}": "-",
    "\N{EM DASH}": "-",
    "\N{ACUTE ACCENT}": "'",
    "\N{MODIFIER LETTER APOSTROPHE}": "'",  # "ŉ".upper()
    "\N{LATIN SMALL LETTER KRA}": "K",  # no capital
}
# Ligatures drawn as their letters (text_plate's upper() already makes ß "SS").
TEXT_FOLD = str.maketrans(
    {
        "Ĳ": "IJ",
        "Ŀ": "L",
        "Ǆ": "DŽ",
        "ǅ": "DŽ",
        "Ǉ": "LJ",
        "ǈ": "LJ",
        "Ǌ": "NJ",
        "ǋ": "NJ",
        "Ǳ": "DZ",
        "ǲ": "DZ",
        "ẞ": "SS",
    }
)


def glyph_strokes(ch: str) -> list | None:
    """The polylines of one (upper-case) character on the 4 x 6 grid, marks
    included; None when the stroke font cannot draw it."""
    ch = CHAR_FOLD.get(ch, ch)
    if ch in STROKES:
        return STROKES[ch]
    if ch == " ":
        return []
    import unicodedata

    base, *marks = unicodedata.normalize("NFD", ch)
    if base not in STROKES or not marks:
        return None
    lines = list(STROKES[base])
    above = below = 0
    for mark in marks:
        if mark in MARKS_ABOVE:
            lift = -MARK_STACK * above
            lines += [[(x, y + lift) for x, y in line] for line in MARKS_ABOVE[mark]]
            above += 1
        elif mark in MARKS_BELOW and not below:
            lines += MARKS_BELOW[mark]
            below += 1
        else:
            return None
    return lines


def missing_glyphs(text: str) -> str:
    """The characters of `text` the nameplate stroke font cannot draw (in order, once each)."""
    return "".join(dict.fromkeys(ch for ch in text.upper().translate(TEXT_FOLD) if glyph_strokes(ch) is None))


def _segment_distance(px, py, a, b) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


PLATE_TILE = (8, 24)  # rows x columns of samples' pixels measured together in _plate_coverage


def _plate_coverage(segs, width: int, height: int, ss: int, stroke: float, outline: float, reach: float):
    """(core, edge), (height, width) int arrays: how many of a pixel's ss x ss samples lie
    within `stroke` of the nearest stroke segment, and how many within the outline beyond
    it. The distances come from numpy, a tile of PLATE_TILE pixels at a time, over the
    segments whose box is within `reach` of the tile. A segment farther than `reach` from
    a pixel never decides it either way (it is more than stroke + outline away), so the
    tile's segments give each sample the decision the segments near its row would. A
    sample within 1e-9 of either limit is measured again with _segment_distance over the
    segments near its pixel (math.hypot), as the per-sample loop did, so every count is
    the loop's."""
    import numpy as np

    from dsfforza import _accel

    if not segs:
        return np.zeros((height, width), np.int64), np.zeros((height, width), np.int64)
    seg = np.array([(a[0], a[1], b[0], b[1]) for a, b in segs], dtype=np.float64)
    fast = _accel.plate_coverage(seg, width, height, ss, stroke, outline, reach)
    if fast is not None:
        core_count, edge_count, unsure_coords = fast
        if len(unsure_coords):
            local_by_pixel: dict[tuple[int, int], list] = {}
            for px, py, sx, sy in unsure_coords.tolist():
                pkey = (px, py)
                local = local_by_pixel.get(pkey)
                if local is None:
                    local = [
                        (a, b)
                        for a, b in segs
                        if min(a[1], b[1]) - reach <= py + 1
                        and max(a[1], b[1]) + reach >= py
                        and min(a[0], b[0]) - reach <= px + 1
                        and max(a[0], b[0]) + reach >= px
                    ]
                    local_by_pixel[pkey] = local
                if not local:
                    continue
                exact = min(_segment_distance(px + (sx + 0.5) / ss, py + (sy + 0.5) / ss, a, b) for a, b in local)
                if exact <= stroke:
                    core_count[py, px] += 1
                elif exact <= stroke + outline:
                    edge_count[py, px] += 1
        return core_count, edge_count
    core_count = np.zeros((height, width), np.int64)
    edge_count = np.zeros((height, width), np.int64)
    ylo, yhi = np.minimum(seg[:, 1], seg[:, 3]) - reach, np.maximum(seg[:, 1], seg[:, 3]) + reach
    xlo, xhi = np.minimum(seg[:, 0], seg[:, 2]) - reach, np.maximum(seg[:, 0], seg[:, 2]) + reach
    offsets = np.array([(sx + 0.5) / ss for sx in range(ss)])
    tile_rows, tile_cols = PLATE_TILE
    for r0 in range(0, height, tile_rows):
        r1 = min(height, r0 + tile_rows)
        rows = np.flatnonzero((ylo <= r1) & (yhi >= r0))  # near any row r0..r1 - 1 (row py: ylo <= py + 1, yhi >= py)
        if not len(rows):
            continue
        fy_rows = np.arange(r0, r1, dtype=np.float64)[:, None, None, None] + offsets[None, None, :, None]
        for c0 in range(0, width, tile_cols):
            c1 = min(width, c0 + tile_cols)
            pick = rows[(xlo[rows] <= c1) & (xhi[rows] >= c0)]
            if not len(pick):
                continue
            ax, ay, bx, by = (seg[pick, k] for k in range(4))
            dx, dy = bx - ax, by - ay
            length = dx * dx + dy * dy
            # samples (row, column, sy, sx) along the first axis, segments along the second
            nr, nc = r1 - r0, c1 - c0
            shape = (nr, nc, ss, ss)
            fx = np.broadcast_to(
                np.arange(c0, c1, dtype=np.float64)[None, :, None, None] + offsets[None, None, None, :], shape
            ).reshape(-1, 1)
            fy = np.broadcast_to(fy_rows, shape).reshape(-1, 1)
            with np.errstate(divide="ignore", invalid="ignore"):
                t = np.where(length == 0, 0.0, np.clip(((fx - ax) * dx + (fy - ay) * dy) / length, 0.0, 1.0))
            d = np.hypot(fx - (ax + t * dx), fy - (ay + t * dy)).min(axis=1)
            core = d <= stroke
            edge = ~core & (d <= stroke + outline)
            unsure = np.flatnonzero((np.abs(d - stroke) < 1e-9) | (np.abs(d - (stroke + outline)) < 1e-9))
            for i in unsure.tolist():
                row, col, sy, sx = np.unravel_index(i, shape)
                px, py = c0 + int(col), r0 + int(row)
                local = [
                    (a, b)
                    for a, b in segs
                    if min(a[1], b[1]) - reach <= py + 1
                    and max(a[1], b[1]) + reach >= py
                    and min(a[0], b[0]) - reach <= px + 1
                    and max(a[0], b[0]) + reach >= px
                ]
                fxi, fyi = px + (sx + 0.5) / ss, py + (sy + 0.5) / ss
                exact = min(_segment_distance(fxi, fyi, a, b) for a, b in local)
                core[i], edge[i] = exact <= stroke, stroke < exact <= stroke + outline
            core_count[r0:r1, c0:c1] = core.reshape(nr, nc, -1).sum(axis=2)
            edge_count[r0:r1, c0:c1] = edge.reshape(nr, nc, -1).sum(axis=2)
    return core_count, edge_count


_TEXT_PLATES: dict = {}


def text_plate(text: str, height: int = 40, italic: float = 0.22) -> Image:
    """A chrome nameplate in the style of DSF's vehicles_font model badges:
    bold strokes, light-to-dark vertical gradient, dark outline, transparent
    background. Characters without strokes are skipped. Cached (a few seconds
    of pure Python per name; the garage picture and the HUD plate of a car
    share one render): treat the result as read-only."""
    key = (text.upper().translate(TEXT_FOLD), height, italic)
    if key not in _TEXT_PLATES:
        _TEXT_PLATES[key] = _text_plate(*key)
    return _TEXT_PLATES[key]


def _text_plate(text: str, height: int, italic: float) -> Image:
    """`height` is the plate's height for letters without marks (the grid's 6
    units plus the outline); a text with marks above or below the letters
    (glyph_strokes) gets that much more room above or below."""
    # TODO(fit, #139): stroke, outline, advance, italic and the chrome gradient below are by eye.
    cell = height / 9.0  # grid unit in pixels
    stroke = cell * 0.95  # half-width of a stroke
    outline = cell * 0.55
    advance = 5.4 * cell
    widths = [advance * (0.6 if ch == " " else NARROW.get(CHAR_FOLD.get(ch, ch), 1)) for ch in text]
    glyphs = [glyph_strokes(ch) or [] for ch in text]
    ys = [y for lines in glyphs for line in lines for _, y in line]
    above = max(0.0, -min(ys, default=0.0))  # grid units over the letters' top (y 0)
    below = max(0.0, max(ys, default=6.0) - 6.0)
    extra_top = math.ceil(above * cell)
    height += extra_top + math.ceil(below * cell)
    width = int(sum(widths) + 2 * (stroke + outline) + italic * 6 * cell + 2)
    origin_y = 1.5 * cell + extra_top
    segs = []
    x = stroke + outline + 1
    for lines, w in zip(glyphs, widths):
        for line in lines:
            pts = [(x + gx * cell + italic * (6 - gy) * cell, origin_y + gy * cell) for gx, gy in line]
            segs += list(itertools.pairwise(pts))
        x += w
    if above or below:  # a mark on the last letter (sheared right) may need more width
        width = max(width, math.ceil(max(p[0] for seg in segs for p in seg) + stroke + outline + 1))
    img = Image(width, height)
    ss = 3
    reach = stroke + outline + 1
    core, edge = _plate_coverage(segs, width, height, ss, stroke, outline, reach)
    shades = []
    for py in range(height):
        t = (py - origin_y) / (6 * cell)  # 0 top .. 1 bottom of the letters
        # chrome: bright top, a dark band just under the middle, bright again below
        shades.append(235 - 150 * math.exp(-(((t - 0.55) / 0.18) ** 2)) - 40 * max(0.0, t))
    # Per covered pixel, as numpy over the image (the same float operations per pixel):
    # alpha = min(1, c + e), lum = max(0, (shade * c + 20 * e) / max(alpha, 1e-6)), int().
    drawn = (core != 0) | (edge != 0)
    c, e = core / (ss * ss), edge / (ss * ss)
    alpha = np.minimum(1.0, c + e)
    lum = np.maximum(0.0, (np.array(shades)[:, None] * c + 20 * e) / np.maximum(alpha, 1e-6))
    pixels = np.stack([lum, lum, np.minimum(255, lum * 1.03), alpha * 255], axis=-1).astype(np.int64)
    img.array()[drawn] = pixels[drawn].astype(np.uint8)
    return img


# One render height for every nameplate, which nameplate() then fits down (the text_plate cache
# keys on it): twice the plates' 38 px of the earlier picture layout. Tooling: a supersampling size.
PLATE_RENDER_H = 76


def nameplate(
    text: str, max_w: int = 98, max_h: int = 34, min_h: int = 18, *, face: plate_fonts.Face | None = None
) -> Image:
    """Fit a single source UI label into the package's plate bounds.

    TODO(fit, #139): without a usable face or glyph, the stroke fallback still splits
    a long name at the middle space below min_h. Vanilla logotypes have no typeset rule.
    """
    if face is not None and (rgba := face.render(text, (max_w, max_h))) is not None:
        return Image.from_array(rgba)
    render_h = max(2 * max_h, PLATE_RENDER_H)  # one render size for picture and HUD plates (cache)
    plate = text_plate(text, render_h)
    one = plate.fit(max_w, max_h)
    words = text.split()
    if one.h * render_h / plate.h >= min_h or len(words) < 2:  # the letters' height, without room for accents
        return one
    best = min(range(1, len(words)), key=lambda k: abs(len(" ".join(words[:k])) - len(" ".join(words[k:]))))
    lines = [text_plate(" ".join(words[:best]), render_h), text_plate(" ".join(words[best:]), render_h)]
    width = max(l.w for l in lines)
    stacked = Image(width, sum(l.h for l in lines))
    stacked.paste(lines[0], (width - lines[0].w) // 2, 0)
    stacked.paste(lines[1], (width - lines[1].w) // 2, lines[0].h)
    return stacked.fit(max_w, max_h)


# A text badge's height in the glyph cell (logo badges fill BADGE_BOX). TODO(fit, #139): chosen by
# eye; vanilla's lettered badges (DODGE, SHELBY, MCLAREN, GMC, ...) are 10 to 35 high at the cell's width.
TEXT_BADGE_H = 30


def maker_badge(name: str) -> Image:
    """A chrome text badge of the maker's name, for a maker neither FH1 nor FM4
    has a logo for (the tour bus, Kenworth). Without it the car kept the host's
    badge: another maker's logo on the HUD and in the garage maker list."""
    plate = nameplate(name, CELL - 1, TEXT_BADGE_H, 14)
    badge = Image(plate.w, plate.h, plate.px)
    badge.text_badge = True
    return badge


def badge_glyph(logo: Image) -> Image:
    """The HUD / maker-list glyph of a badge (and the garage picture's): a logo fitted to
    BADGE_BOX, a text badge to the cell's width and TEXT_BADGE_H."""
    if getattr(logo, "text_badge", False):
        glyph = logo.fit(CELL - 1, TEXT_BADGE_H)
    else:
        glyph = logo.fit(*BADGE_BOX)
    glyph.kind = "badge"
    return glyph
