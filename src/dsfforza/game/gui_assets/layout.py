"""Shared garage picture geometry, glyph metrics and matching."""

from __future__ import annotations

import numpy as np

from dsfforza import _accel

from .image import Image

PICTURE_SIZE = (512, 256)


# --- the garage picture -----------------------------------------------------------------

# Opaque backdrop rectangle of the 142 vanilla garage pictures (x0, y0, x1, y1):
# all four edges (x = 1, x = 469, y = 1, y = 199) have alpha >= 250 across 100% of pictures
# (unlicensed_big_rig has 417 interior pixels < 250; y = 200 and x = 470 are opaque only on
# car overhangs: 43.81% and 40.19% respectively).
PANEL = (1, 1, 470, 200)
# Height, right and bottom in pixels, each intercept + slope * solid aspect.
# Theil-Sen, research/gui-assets.md "Framing". Five grouped folds, 142 cards:
# median absolute height error 12 -> 9 px, mean silhouette IoU 0.7070 -> 0.7349.
CAR_FRAME = ((287.26807429, -32.23130391), (476.30879332, 11.25485681), (263.03310660, -11.92279800))
# Original backdrop search seed when no car pixels are observed.
_BACKDROP_SEED = (100, 14, 498, 244)
# The badge and the plate (research/gui-assets.md, "Picture layout"): every vanilla picture
# shows its car's own vehicles_font badge and plate glyphs at 1:1, each placed in its 99 x 99
# cell as the font places it (the record's x and y offsets). Matched pixel for pixel in the
# 142 vanilla pictures (121 badges and 118 plates at RMS under 30/255; the rest are other art,
# all the Cadillac and Dodge badges among them), the cells' top-left corners are, as medians,
# (20, 51) for the badge (10th to 90th percentile x 18 to 22, y 43 to 53) and (20, 147) for
# the plate (x 18 to 23, y 139 to 151).
BADGE_CELL = (20, 51)
PLATE_CELL = (20, 147)


CELL = 99


# Vanilla glyph metrics (vehicles_font, 186 glyphs; research/gui-assets.md, "Badge glyphs"):
# maker badges sit on the cell's bottom (y offset + h = 99 for 20 of the 36, 90 to 100 for the
# rest), model nameplates are centred on y = 25 (median of the 141 plates' centres, 17.5 to
# 33.5; median 97 x 21, up to 47 high); both are centred across the 99-wide cell (glyph
# centre x 48.5 to 53.5; bottom-aligned, a nameplate sits about 60 units low, over the HUD's
# boost bar).
#
# The box a logo badge fills: the cell's width (19 of the 36 vanilla badges are 95 to 100 wide:
# Bentley, Aston Martin, Ruf, Dodge, ...) and 56 high, the median height of the 15 vanilla
# badges narrower than 90 (the ones the width doesn't bound: Alfa Romeo 58, Nissan 52, VW 56,
# Abarth 56, ...). It puts 26 of the 36 vanilla badges' sizes within 3 px (median 1 px); a
# 58 square put 8 (median 37 px: every wide badge drawn 58 wide).
BADGE_BOX = (CELL - 1, 56)
PLATE_CENTRE_Y = 25


def glyph_y(img: Image, h: int) -> int:
    if getattr(img, "kind", "badge") == "plate":
        return max(0, min(CELL - h, round(PLATE_CENTRE_Y - h / 2)))
    return CELL - h


# --- the vanilla pictures' badge and plate cells, the badge box (`gui_assets layout`) ------------

LAYOUT_MATCH = 30.0  # RMS (0..255) under which a glyph counts as found in a picture (DXT5 on both sides)


def match_glyph(picture, glyph, region: tuple[int, int, int, int]) -> tuple[float, int, int]:
    """(RMS of the RGB difference, x, y): where `glyph` ((h, w, 4) array) fits best at 1:1 in
    `region` of `picture` ((H, W, 4) array), over its pixels of alpha above 200."""
    hit = _accel.match_glyph(picture, glyph, region)
    if hit is not None:
        return hit
    from numpy.lib.stride_tricks import sliding_window_view

    x0, y0, x1, y1 = region
    area = picture[y0:y1, x0:x1, :3].astype(np.float32)
    h, w = glyph.shape[:2]
    on = glyph[..., 3] > 200
    windows = np.moveaxis(sliding_window_view(area, (h, w), axis=(0, 1)), 2, -1)[..., on, :]
    err = np.sqrt(((windows - glyph[..., :3][on].astype(np.float32)) ** 2).mean(axis=(2, 3)))
    i = np.unravel_index(np.argmin(err), err.shape)
    return float(err[i]), x0 + int(i[1]), y0 + int(i[0])
