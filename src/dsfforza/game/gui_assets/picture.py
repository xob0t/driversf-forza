"""Render and compose the garage picture and encode previews and DDS textures."""

from __future__ import annotations

import math
import struct
from pathlib import Path

import numpy as np

from dsfforza.formats import dds as dds_fmt

from .image import Image
from .layout import BADGE_CELL, CAR_FRAME, CELL, PICTURE_SIZE, PLATE_CELL, glyph_y


def glyph_offset(img: Image) -> tuple[int, int]:
    """Where a glyph sits in its 99 x 99 cell: a vanilla glyph's record offsets (`cell`, from
    vanilla_glyph), else as add_glyphs places a new one (centred across, glyph_y down)."""
    cell = getattr(img, "cell", None)
    return cell if cell is not None else ((CELL - img.w) // 2, glyph_y(img, img.h))


def _picture_fit(
    solid: np.ndarray, box: tuple[int, int, int, int], glyphs: np.ndarray, frame=CAR_FRAME
) -> tuple[int, int, int, int]:
    """Resize and paste coordinates for the largest fit clear of the glyphs.

    Each solid source row covers a half-open range of destination rows under
    Image.resize's area filter. At its leftmost pixel check the entire span
    for glyph ink at or to the right. Column prefix sums handle enlargement
    as well as empty rows between letters.
    """
    x0, y0, x1, y1 = box
    sw, sh = x1 - x0, y1 - y0
    if sw <= 0 or sh <= 0:
        raise ValueError("car solid box must have positive width and height")
    aspect = sw / sh
    height, right, bottom = (round(a + b * aspect) for a, b in frame)
    # Leave a clear pixel at each edge, as on the left and top of PANEL.
    right = min(max(2, right), PICTURE_SIZE[0] - 1)
    bottom = min(max(2, bottom), PICTURE_SIZE[1] - 1)
    height = max(1, height)
    limit = min(right - 1, round(min(height, bottom - 1) * aspect))
    rows = np.flatnonzero(solid.any(axis=1))
    edge = solid.argmax(axis=1)[rows]
    blocked = np.logical_or.accumulate(glyphs[:, ::-1], axis=1)[:, ::-1]
    prefix = np.pad(blocked.cumsum(axis=0, dtype=np.int32), ((1, 0), (0, 0)))
    src_h, src_w = solid.shape
    for width in range(max(1, limit), 0, -1):
        w, h = max(1, round(width * src_w / sw)), max(1, round(width * src_h / sw))
        if width == 1 and y1 > 0:
            h = min(h, max(1, (bottom - 1) * src_h // y1))
        left = right - math.ceil(x1 * w / src_w)
        top = bottom - math.ceil(y1 * h / src_h)
        if left + x0 * w // src_w < 1 or top + y0 * h // src_h < 1:
            continue
        x = left + edge * w // src_w
        start = top + rows * h // src_h
        stop = top + ((rows + 1) * h + src_h - 1) // src_h
        if np.array_equal(prefix[stop, x], prefix[start, x]):
            return w, h, left, top
    raise ValueError("no room for the car on the garage picture")


def _glyph_layer(badge: Image | None, plate: Image | None) -> Image:
    """Badge and plate glyphs placed in their 99 x 99 cells at BADGE_CELL / PLATE_CELL,
    fitting oversized glyphs to CELL - 1 just as add_glyphs does."""
    glyphs = Image(*PICTURE_SIZE)
    for img, (cx, cy) in ((badge, BADGE_CELL), (plate, PLATE_CELL)):
        if img is not None:
            if img.w > CELL - 1 or img.h > CELL - 1:  # as add_glyphs fits it
                img = img.fit(CELL - 1, CELL - 1)
            xo, yo = glyph_offset(img)
            glyphs.paste(img, cx + xo, cy + yo)
    return glyphs


def _fit_shadow(image: Image, left: int, top: int, right: int, bottom: int) -> Image:
    """Fit overflowing shadow-only margins in the space left on the card.

    _picture_fit guarantees the solid pixels fit. Keep their scale and
    area-average only the strips beyond them, including the far penumbra.
    """
    w, h = PICTURE_SIZE
    x, y = left + image.w, top + image.h
    if x > w:
        tail = image.crop(right, 0, image.w, image.h).resize(w - left - right, image.h)
        image = Image.from_array(np.concatenate((image.array()[:, :right], tail.array()), axis=1))
    if y > h:
        tail = image.crop(0, bottom, image.w, image.h).resize(image.w, h - top - bottom)
        image = Image.from_array(np.concatenate((image.array()[:bottom], tail.array()), axis=0))
    return image


def compose_picture(car: Image, badge: Image | None, plate: Image | None, backdrop: Image) -> Image:
    """The garage picture: the car over the backdrop, its badge and plate glyphs (as the HUD
    shows them: badge_glyph or a vanilla badge, nameplate or a vanilla plate) at 1:1 in their
    cells at BADGE_CELL and PLATE_CELL."""
    w, h = PICTURE_SIZE
    out = Image(w, h, backdrop.px)
    glyphs = _glyph_layer(badge, plate)
    raw_box = getattr(car, "solid", None)
    box = raw_box if raw_box and raw_box[2] > raw_box[0] and raw_box[3] > raw_box[1] else None
    # Same alpha cuts as render_car and forza_car_image respectively.
    solid = car.array()[..., 3] > (250 if box else 12)
    fw, fh, left, top = _picture_fit(solid, box or (0, 0, car.w, car.h), glyphs.array()[..., 3] > 0)
    fitted = car.resize(fw, fh)
    if box:
        right, bottom = math.ceil(box[2] * fw / car.w), math.ceil(box[3] * fh / car.h)
        fitted = _fit_shadow(fitted, left, top, right, bottom)
    out.paste(fitted, left, top)
    out.paste(glyphs, 0, 0)
    return out


def vanilla_glyph(sheet: Image, records: dict, code: int, kind: str) -> Image | None:
    """A vanilla vehicles_font glyph (glyph_images' sheet and records) as an Image that keeps
    its cell offsets (`cell`), or None when the font has no such glyph on page 0 (where every
    vanilla glyph is)."""
    r = records.get(code)
    if r is None or r[3] <= 0 or r[4] <= 0 or r[9] != 0:
        return None
    img = sheet.crop(r[1], r[2], r[1] + r[3], r[2] + r[4])
    img.cell, img.kind = (r[5], r[6]), kind
    return img


_PREVIEW_GREY_CACHE: dict[tuple[int, int], np.ndarray] = {}


def preview_rgba(picture: Image) -> bytearray:
    """The picture over a grey checkerboard (16-pixel squares of 140 and 90), opaque: the
    PNG preview. Per channel int(value * a + grey * (1 - a)), a = alpha / 255, in numpy."""
    rgba = picture.array()
    key = (picture.h, picture.w)
    grey = _PREVIEW_GREY_CACHE.get(key)
    if grey is None:
        ys, xs = np.indices(key)
        grey = np.where((xs // 16 + ys // 16) % 2, 90, 140)
        _PREVIEW_GREY_CACHE[key] = grey
    a = rgba[..., 3] / 255
    out = np.full_like(rgba, 255)
    out[..., :3] = (rgba[..., :3] * a[..., None] + (grey * (1 - a))[..., None]).astype(np.int64)
    return bytearray(out.tobytes())


def picture_dds(img: Image, template: bytes | None = None) -> bytes:
    """512 x 256 DXT5 without mips, header like the vanilla pictures'."""
    dds = bytearray(dds_fmt.dds_file(img.px, img.w, img.h, 1, template))
    struct.pack_into("<I", dds, 28, 0)  # vanilla pictures: mip count 0
    return bytes(dds)


# --- software render of a converted car (car_render.py) ---------------------------------

# _View fits the bounding sphere to the width. A square preserves that
# sphere vertically too (560 cropped 24/142 vanilla silhouettes, "Framing").
RENDER_SIZE = (1000, 1000)


def render_car(archive: Path, spool_id: int, size: tuple[int, int] = RENDER_SIZE, camera=None) -> Image:
    """The converted car as the vanilla garage pictures show theirs (car_render.py:
    clean exterior with its cabin and wheels, garage shadow), cropped; `.solid` is the
    car's own box in the image (without the shadow), which compose_picture fits."""
    from dsfforza.game import car_render

    # Kind 2 (clean exterior) already holds every car's own cabin (converted chase cabin or
    # Forza LOD-1 cabin, like vanilla vehicles). Compositing kind 1 on top draws the host's
    # vanilla interior through any port that fell back to its host's kind-1 interior.
    scene = car_render.load_scene(archive, spool_id, interior=False)
    rgba = car_render.render(scene, camera or car_render.VANILLA_CAMERA, *size)
    img = Image.from_array(rgba)
    solid = img.bbox(250)
    box = img.bbox(4)
    if box is None or solid is None:
        return img
    out = img.crop(*box)
    out.solid = (solid[0] - box[0], solid[1] - box[1], solid[2] - box[0], solid[3] - box[1])
    return out
