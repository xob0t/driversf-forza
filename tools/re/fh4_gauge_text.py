"""Offline geometry for one unkerned FH4 instrument readout.

See research/fh4-digital-gauges.md. Supply the resolved Canvas coordinates.
No XAML execution or font substitution.
"""

import math
import struct
from dataclasses import dataclass
from numbers import Integral

import numpy as np


@dataclass(frozen=True)
class Glyph:
    advance: float
    triangles: np.ndarray


@dataclass(frozen=True)
class Font:
    family: str
    ascent: float
    glyphs: dict[str, Glyph]
    pairs: set[str]


def _geometry(page, offset, code, vertices, indices):
    # .vfont0 repeats the directory entry, then half4 vertices and local u16 indices.
    start = offset + 12
    end = start + 8 * vertices + 2 * indices
    if end > len(page) or indices % 3 or struct.unpack_from("<III", page, offset) != (code, vertices, indices):
        raise ValueError("Invalid glyph page record")
    points = np.frombuffer(page, "<f2", vertices * 4, start).reshape(-1, 4)
    faces = np.frombuffer(page, "<u2", indices, start + 8 * vertices).reshape(-1, 3)
    if not np.isfinite(points).all() or (faces >= vertices).any():
        raise ValueError("Invalid glyph geometry")
    return points[faces].astype(float), end


def read_font(header: bytes, page: bytes) -> Font:
    """Read the single-page .vfont/.vfont0 layout of the five digital gauge fonts."""
    # +128 four counts, +144 normalized ascent. Directory at +196, then
    # 12-byte pair records and one (glyph count, page bytes, glyph count) trailer.
    if len(header) < 196:
        raise ValueError("Short font header")
    count, pairs, pages, chunks = struct.unpack_from("<4H", header, 128)
    (ascent,) = struct.unpack_from("<f", header, 144)
    end = 196 + count * 28
    if (pages, chunks) != (1, 1) or not count or len(header) != end + 12 * (pairs + 1):
        raise ValueError("Unsupported font directory")
    if struct.unpack_from("<III", header, len(header) - 12) != (count, len(page), count):
        raise ValueError("Invalid page trailer")
    family = header[:128].partition(b"\0")[0].decode("ascii")
    if not family or not math.isfinite(ascent) or ascent <= 0:
        raise ValueError("Invalid family or ascent")
    glyphs = {}
    cursor = 0
    for pos in range(196, end, 28):
        code, advance, nv, ni, offset = struct.unpack_from("<IfHHI", header, pos)
        if offset != cursor or chr(code) in glyphs or not math.isfinite(advance) or advance < 0:
            raise ValueError("Invalid glyph directory entry")
        triangles, cursor = _geometry(page, offset, code, nv, ni)
        glyphs[chr(code)] = Glyph(advance, triangles)
    if cursor != len(page):
        raise ValueError("Unexpected glyph page tail")
    kern = {chr(a) + chr(b) for a, b, _ in struct.iter_unpack("<IIf", header[end:-12])}
    return Font(family, ascent, glyphs, kern)


def position(font: Font, text: str, *, left, width, size, alignment, baseline, scale_x=1.0) -> np.ndarray:
    """Canvas triangles (x, y, u, v, sign), before mesh clipping. Scale about the block centre.

    The caller chooses a baseline explicitly. Top + size * font.ascent is a
    useful prediction for DG5 and DG2, but misses the DG1 I-PACE capture.
    """
    # Restrict this probe to the DG readout digits, punctuation and gear glyphs.
    if not text or not all(c in "0123456789.,:RND" and c in font.glyphs for c in text):
        raise ValueError("Unsupported instrument text")
    if any(pair in text for pair in font.pairs):
        raise ValueError("Kerning not verified")
    if not all(map(math.isfinite, (left, width, size, baseline, scale_x))) or min(width, size, scale_x) <= 0:
        raise ValueError("Invalid text placement")
    glyphs = [font.glyphs[c] for c in text]
    remaining = width - size * sum(g.advance for g in glyphs)
    offsets = {"Left": 0.0, "Center": remaining / 2, "Right": remaining}
    if alignment not in offsets:
        raise ValueError("Unsupported text alignment")
    pen = offsets[alignment]
    centre = width / 2
    result = []
    for glyph in glyphs:
        # GlyphInstanceData VS at file 0x5b0fbc0 separates |x| and sign.
        # The -0.5 em origin vector at 0x5c8f520 is checked against captures.
        x, y, u, v = np.moveaxis(glyph.triangles, -1, 0)
        canvas_x = left + centre + scale_x * (pen - centre + size * (abs(x) - 0.5))
        result.append(np.stack((canvas_x, baseline - size * y, u, v, np.sign(x)), axis=-1))
        pen += size * glyph.advance
    return np.concatenate(result)


def _pixel_bounds(crop):
    """Keep NumPy's fixed-width integer arithmetic out of the crop calculation."""
    try:
        left, top, right, bottom = crop
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid half-size crop") from exc
    bounds = (left, top, right, bottom)
    # NumPy registers timedelta64 as Integral too, despite its time units.
    if any(isinstance(v, (bool, np.bool_, np.timedelta64)) or not isinstance(v, Integral) for v in bounds):
        raise ValueError("Invalid half-size crop")
    x0, y0, x1, y1 = map(int, bounds)
    if not (0 <= x0 < x1 <= 640 and 0 <= y0 < y1 <= 360):
        raise ValueError("Invalid half-size crop")
    return x0, y0, x1, y1


def dg2_coverage(font: Font, char: str, crop, *, left, top, width, size, scale_x=1.0, opacity=1.0):
    """Predict a centred DG2 glyph in a 640 x 360 capture crop (left, top, right, bottom).

    Layout is in 1280 x 720 Canvas units. Return coverage before colour,
    any other layers or mesh clipping. See the DG2 edge checks in the note.
    """
    if font.family != "DG2_LCD" or len(char) != 1 or char not in font.glyphs or not 0 <= opacity <= 1:
        raise ValueError("Expected one DG2 character and a valid opacity")
    x0, y0, x1, y1 = _pixel_bounds(crop)
    # Ferrari 355 distinguishes rounding the local pen from rounding
    # the page position. The Fiat checks that ScaleX applies afterwards.
    pen = (width - size * font.glyphs[char].advance) / 2
    tris = position(
        font,
        char,
        left=left,
        width=width,
        size=size,
        alignment="Center",
        baseline=top + size * font.ascent,
        scale_x=scale_x,
    )
    tris[:, :, 0] += scale_x * (round(pen) - pen)
    if np.any(tris[:, :, 2] != 0) or np.any(tris[:, :, 4] != 1):
        raise ValueError("Only linear positive DG2 triangles verified")
    result = np.zeros((y1 - y0, x1 - x0))
    for tri in tris:
        xy = tri[:, :2] / 2 - (x0, y0)
        x, y = np.maximum(0, np.floor(xy.min(0))).astype(int)
        right, bottom = np.minimum(result.shape[::-1], np.ceil(xy.max(0))).astype(int)
        if x >= right or y >= bottom:
            continue
        basis = xy[:2] - xy[2]
        if np.linalg.det(basis) == 0:
            continue
        yy, xx = np.mgrid[y:bottom, x:right]
        inverse = np.linalg.inv(basis)
        weights = (np.stack((xx, yy), axis=-1) + 0.5 - xy[2]) @ inverse
        inside = (weights >= 0).all(axis=-1) & (weights.sum(axis=-1) <= 1)
        # PS at 0x56c9970. For u=0, sign=+1 the distance field is
        # affine v. Test AAtweak=(1, .5, 1, 1) from file 0x5c8f530.
        v = tri[:, 3]
        delta = v[:2] - v[2]
        length = np.linalg.norm(inverse @ delta)
        distance = weights @ delta + v[2]
        alpha = np.clip(0.5 + distance / length, 0, 1) if length else (distance > 0)
        dst = result[y:bottom, x:right]
        dst += inside * opacity * alpha * (1 - dst)
    return result
