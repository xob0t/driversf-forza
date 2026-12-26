"""FH4 printed instrument markings and live vector-font gear/speed displays on DSF's Volt digital dial path.

Static markings use the first flat-backed image under a separate reading layer,
cross-checked against the shipped capture. Live gear islands composite literal
XAML layers and FH4's decoded `.vfont` glyphs (DG2_LCD, Moire, DG4_PF_Ronda_Seven,
DG5_QuartzMS) via the disassembled VS (0x5b0fbc0) and Loop-Blinn/linear PS
(0x56c9970) onto a 7-cell R,1-6 column with disjoint 4x4 BC3 block rows for DSF's
gear channel (6, 0). Live right-aligned `{Binding Speed}` islands slice strictly
planar meshes along `.vfont`-derived (optionally slanted) digit parallelograms
onto DSF's 11-cell `SPEED_DIGITS` (2, 0..2) or `KMH_DIGITS` (3, 0..2) channels
with the complement on `STATIC` (5, 0). Neither path copies capture pixels. See
research/fh4-digital-gauges.md.
"""

from __future__ import annotations

import copy
import functools
import math
import re
import struct
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import dash_shader, digital_dash
from dsfforza.convert.damage.parts import part_components_arrays
from dsfforza.convert.fh4_gauge_layers import _over, native_crop
from dsfforza.formats import carbin

_PAGE = (1280, 720)  # FH4 root Canvas
_SIZE = dash_shader.SIZE  # existing 512-square digital atlas, no resizing
_UI = "{http://schemas.microsoft.com/winfx/2006/xaml/presentation}"
_X = "{http://schemas.microsoft.com/winfx/2006/xaml}"
_NAME = f"{_X}Name"
_LOCAL = "{clr-namespace:ForzaUI}"
_GEAR_CHARS = digital_dash.GEAR_CHARS  # R123456: DSF FUN_00891896 gear / 7
_GEAR_VALUES = (-1, 1, 2, 3, 4, 5, 6)  # integer gears matching DSF GEAR (6, 0) slots
_GEAR_STEP = np.float32(1.0 / 7.0)  # float32(1/7) at Driver.exe 0x00891896
# 7 cells on 512px atlas => 73.14px pitch => 18 BC3 blocks (72px); reserving 1 block (4px) for
# phase + 1 block (4px) for +/-1 texel padding and integer rounding leaves 16 BC3 blocks (64px).
_GEAR_MAX_CELL_PX = 64.0
_DIGITS = "0123456789"
_SPEED_CHARS = ("", *_DIGITS)  # blank, 0..9: DSF FUN_00891670 / mod_dash.cpp
_DIGIT_STEP = np.float32(digital_dash.DIGIT_PITCH)  # float32(23/256) exact
_SPEED_SLOTS = 3  # units, tens, hundreds (VO3D p605 = 255 mph / 410 km/h)
# Max point-to-plane deviation for planar UV->3D slicing (m): FH4 16-bit cabin
# vertex quantization is ~0.02-0.03 mm; curved screens and 3D bezels exceed 0.2 mm.
_PLANAR_MAX_DEV_M = 1e-4
# Capture-verified FH4 digital-gauge .vfont families (media/ui/Fonts.zip).
# DG1_ArialBold is loaded solely for off-crop literal text advance bounds; it is
# never rendered on-crop because of its unsolved vertical offset (research/fh4-digital-gauges.md).
_RENDER_VFONTS = {
    "DG2_LCD": "DG2_LCD-BOLD.vfont",
    "Moire": "DG3_Moire-Bold.vfont",
    "DG4_PF_Ronda_Seven": "DG4_PF_Ronda_Seven.vfont",
    "DG5_QuartzMS": "DG5_QuartzMS.vfont",
}
_ALL_DG_VFONTS = {**_RENDER_VFONTS, "DG1_Arial": "DG1_ArialBold.vfont"}
_DG_ALL_FAMILIES = frozenset(_ALL_DG_VFONTS)
# Max vertical glyph extent below Canvas.Top across all 5 FH4 DG .vfont files
# (DG4_PF_Ronda_Seven.vfont: ascent 1.375 - min_y -0.253 = 1.628 em; min top is +0.011 em).
_DG_MAX_BOT_EM = 1.63
_DG_MAX_OVERHANG_EM = 0.5  # max |x| - 0.5 - advance across DG1..DG5 glyphs (measured <= 0.060 em)
# Provable worst-case character counts for bounded FH4 DigitalGaugeViewModel bindings,
# derived from DigitalGaugeConfig ranges across all 485 FH4 XAMLs, ForzaHorizon4.exe
# 0x505fc28 ("{0}:{1}"), and the 23-glyph DG1..DG5 .vfont charset (no AM/PM letters):
#   Gear: MaxGear <= 10 across all XAMLs -> 2 chars (R/N/P/D/1..10)
#   Speed: integer mph or km/h -> 4 chars (<= 9999)
#   Time: "{0}:{1}" HH:MM -> 5 chars
#   BoostText: MinBoost/MaxBoost in [-11, 60] -> 6 chars (e.g. "-99.99")
#   ExternalTemp: "-99.9°" -> 6 chars
#   TripMeter: "000.0" (MAZ_RX7_97) -> 9 chars (<= 999,999.9)
#   Odometer: "000,663.7" (MAZ_RX7_97) -> 11 chars (<= 9,999,999.9)
_BINDING_MAX_CHARS = {
    "{Binding Gear}": 2,
    "{Binding Speed}": 4,
    "{Binding Time}": 5,
    "{Binding BoostText}": 6,
    "{Binding ExternalTemp}": 6,
    "{Binding TripMeter}": 9,
    "{Binding Odometer}": 11,
}
_STYLE_REF = re.compile(r"StaticResource\s+([^}]+)")
_TARGET_REF = re.compile(r"StaticResource\s+([^}]+)")


@dataclass(frozen=True)
class _Glyph:
    advance: float
    triangles: np.ndarray


@dataclass(frozen=True)
class _Font:
    family: str
    ascent: float
    glyphs: dict[str, _Glyph]
    pairs: set[str]
    max_pos_kern: float = 0.0


@dataclass(frozen=True)
class _SpeedFontMetrics:
    advance: float
    slant_em: float  # m_em where x - m_em * y minimizes width over 0..9 interior vertices
    u_min: float
    u_max: float
    y_min: float
    y_max: float
    gap_em: float  # advance - (u_max - u_min), strictly positive


def _convex_hull_2d(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    uniq = sorted(set(pts))
    if len(uniq) <= 2:
        return uniq

    def cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lo: list[tuple[float, float]] = []
    for p in uniq:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], p) <= 0.0:
            lo.pop()
        lo.append(p)
    hi: list[tuple[float, float]] = []
    for p in reversed(uniq):
        while len(hi) >= 2 and cross(hi[-2], hi[-1], p) <= 0.0:
            hi.pop()
        hi.append(p)
    return lo[:-1] + hi[:-1]


def _edge_d_zero_roots(u0: float, v0: float, s0: float, u1: float, v1: float, s1: float) -> list[float]:
    """Exact interior roots t in (0, 1) of d(t) = (v(t) - u(t)^2) * s(t) = 0 along a triangle edge."""
    roots: list[float] = []
    if (s0 > 0.0) != (s1 > 0.0):
        roots.append(-s0 / (s1 - s0))
    du, dv = u1 - u0, v1 - v0
    c = v0 - u0 * u0
    b = dv - 2.0 * u0 * du
    a = -du * du
    if abs(a) <= 1e-12:
        if abs(b) > 1e-12:
            roots.append(-c / b)
    else:
        disc = b * b - 4.0 * a * c
        if disc >= 0.0:
            sq = math.sqrt(disc)
            roots.append((-b - sq) / (2.0 * a))
            roots.append((-b + sq) / (2.0 * a))
    return [t for t in roots if 1e-7 < t < 1.0 - 1e-7]


def _append_curve_interior(
    pts_x: list[float], pts_y: list[float], gx: np.ndarray, gy: np.ndarray, u: np.ndarray, v: np.ndarray
) -> None:
    """Append exact interior points and x/y extrema of the Loop-Blinn curve v = u^2 inside one triangle."""
    mat = np.array([u, v, [1.0, 1.0, 1.0]], dtype=float)
    if abs(float(np.linalg.det(mat))) <= 1e-12:
        return
    inv = np.linalg.inv(mat)
    # Barycentric coordinates w(u) = c0 + c1*u + c2*u^2 along v = u^2.
    c0, c1, c2 = inv[:, 2], inv[:, 0], inv[:, 1]
    u_lo, u_hi = float(u.min()), float(u.max())
    if u_hi <= u_lo + 1e-12:
        return
    # Exact analytical x and y extrema of P(u) = a2*u^2 + a1*u + a0 plus uniform arc samples.
    us = list(np.linspace(u_lo, u_hi, 33))
    for coord in (gx, gy):
        a2 = float(c2 @ coord)
        a1 = float(c1 @ coord)
        if abs(a2) > 1e-12:
            u_ext = -a1 / (2.0 * a2)
            if u_lo < u_ext < u_hi:
                us.append(u_ext)
    for ut in us:
        w = c0 + c1 * ut + c2 * (ut * ut)
        if float(w.min()) >= -1e-7:
            pts_x.append(float(w @ gx))
            pts_y.append(float(w @ gy))


def _glyph_contour_xy(triangles: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Return exact (gx, gy) points of the d >= 0 glyph interior (vertices, d=0 edge roots, and Loop-Blinn curves)."""
    pts_x: list[float] = []
    pts_y: list[float] = []
    for tri in triangles:
        x = tri[:, 0]
        sign = np.where(x > 0, 1.0, np.where(x < 0, -1.0, 0.0))
        if np.any(sign == 0):
            return None
        gx = np.abs(x) - 0.5
        gy = tri[:, 1]
        u = tri[:, 2].astype(float)
        v = tri[:, 3].astype(float)
        d = (v - u * u) * sign
        for i in range(3):
            if d[i] >= -1e-6:
                pts_x.append(float(gx[i]))
                pts_y.append(float(gy[i]))
            j = (i + 1) % 3
            for t in _edge_d_zero_roots(
                float(u[i]), float(v[i]), float(sign[i]), float(u[j]), float(v[j]), float(sign[j])
            ):
                pts_x.append(float(gx[i] + t * (gx[j] - gx[i])))
                pts_y.append(float(gy[i] + t * (gy[j] - gy[i])))
        if np.any(u != 0.0):
            _append_curve_interior(pts_x, pts_y, gx.astype(float), gy.astype(float), u, v)
    if not pts_x:
        return None
    return np.asarray(pts_x, dtype=float), np.asarray(pts_y, dtype=float)


def _speed_font_metrics(font: _Font) -> _SpeedFontMetrics | None:
    """Derive monospace digit spacing and minimum-width slant directly from `.vfont` data."""
    if font.family not in _RENDER_VFONTS or not all(d in font.glyphs for d in _DIGITS):
        return None
    advances = {font.glyphs[d].advance for d in _DIGITS}
    if len(advances) != 1:
        return None
    advance = next(iter(advances))
    if not (math.isfinite(advance) and advance > 0):
        return None
    if any(len(p) == 2 and p[0] in _DIGITS and p[1] in _DIGITS for p in font.pairs):
        return None
    vx_parts: list[np.ndarray] = []
    vy_parts: list[np.ndarray] = []
    for d in _DIGITS:
        contour = _glyph_contour_xy(font.glyphs[d].triangles)
        if contour is None:
            return None
        vx_parts.append(contour[0])
        vy_parts.append(contour[1])
    vx = np.concatenate(vx_parts)
    vy = np.concatenate(vy_parts)
    hull = _convex_hull_2d(list(zip(vx.tolist(), vy.tolist(), strict=True)))
    slopes = [0.0]
    for i in range(len(hull)):
        a, b = hull[i], hull[(i + 1) % len(hull)]
        if abs(b[1] - a[1]) > 1e-6:
            slopes.append((b[0] - a[0]) / (b[1] - a[1]))
    w0 = float(vx.max() - vx.min())
    best_w, best_m = min((float((vx - m * vy).max() - (vx - m * vy).min()), m) for m in slopes)
    m_em = 0.0 if w0 <= best_w + 1e-6 else best_m
    proj = vx - m_em * vy
    u_min, u_max = float(proj.min()), float(proj.max())
    y_min, y_max = float(vy.min()), float(vy.max())
    gap_em = advance - (u_max - u_min)
    if gap_em <= 0.0 or y_max <= y_min:
        return None
    return _SpeedFontMetrics(advance, m_em, u_min, u_max, y_min, y_max, gap_em)


def _read_vfont_glyph(page: bytes, offset: int, code: int, vertices: int, indices: int) -> tuple[np.ndarray, int]:
    start = offset + 12
    end = start + 8 * vertices + 2 * indices
    if end > len(page) or indices % 3 or struct.unpack_from("<III", page, offset) != (code, vertices, indices):
        raise ValueError("Invalid glyph page record")
    points = np.frombuffer(page, "<f2", vertices * 4, start).reshape(-1, 4)
    faces = np.frombuffer(page, "<u2", indices, start + 8 * vertices).reshape(-1, 3)
    if not np.isfinite(points).all() or (faces >= vertices).any():
        raise ValueError("Invalid glyph geometry")
    return points[faces].astype(float), end


def read_vfont(header: bytes, page: bytes) -> _Font:
    """Read FH4's single-page .vfont/.vfont0 layout (research/fh4-digital-gauges.md)."""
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
    glyphs: dict[str, _Glyph] = {}
    cursor = 0
    for pos in range(196, end, 28):
        code, advance, nv, ni, offset = struct.unpack_from("<IfHHI", header, pos)
        if offset != cursor or chr(code) in glyphs or not math.isfinite(advance) or advance < 0:
            raise ValueError("Invalid glyph directory entry")
        triangles, cursor = _read_vfont_glyph(page, offset, code, nv, ni)
        glyphs[chr(code)] = _Glyph(advance, triangles)
    if cursor != len(page):
        raise ValueError("Unexpected glyph page tail")
    kern_records = list(struct.iter_unpack("<IIf", header[end:-12]))
    if any(not math.isfinite(val) for _, _, val in kern_records):
        raise ValueError("Invalid kerning value")
    kern = {chr(a) + chr(b) for a, b, _ in kern_records}
    max_pos_kern = max((val for _, _, val in kern_records if val > 0.0), default=0.0)
    return _Font(family, ascent, glyphs, kern, max_pos_kern)


@functools.lru_cache(maxsize=4)
def _load_dg_fonts(fonts_zip: Path) -> tuple[dict[str, _Font], dict[str, _Font]]:
    """Return (renderable_fonts, all_dg_fonts) from FH4 media/ui/Fonts.zip."""
    if not fonts_zip.is_file():
        return {}, {}
    renderable: dict[str, _Font] = {}
    all_fonts: dict[str, _Font] = {}
    try:
        with zipfile.ZipFile(fonts_zip) as fz:
            for family, filename in _ALL_DG_VFONTS.items():
                try:
                    font = read_vfont(fz.read(filename), fz.read(filename + "0"))
                except (KeyError, ValueError, struct.error):
                    continue
                if font.family != family:
                    continue
                all_fonts[family] = font
                if family in _RENDER_VFONTS:
                    renderable[family] = font
    except (OSError, zipfile.BadZipFile):
        return {}, {}
    return renderable, all_fonts


def _vfont_glyph_xy(
    font: _Font,
    char: str,
    *,
    left: float,
    top: float,
    width: float,
    size: float,
    align: str,
    scale_x: float,
    pen: float | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return (canvas_x, canvas_y, u, v, sign) per triangle for one FH4 .vfont glyph (VS 0x5b0fbc0)."""
    if (
        font.family not in _RENDER_VFONTS
        or len(char) != 1
        or char not in font.glyphs
        or not all(math.isfinite(val) for val in (left, top, width, size, scale_x))
        or width <= 0
        or size <= 0
        or scale_x <= 0
    ):
        raise ValueError("Expected one supported DG glyph and finite positive metrics")
    glyph = font.glyphs[char]
    if pen is None:
        remaining = width - size * glyph.advance
        # Local Canvas pen rounding verified to 1 byte on Center (DG2, DG4, DG5, Moire)
        # and Right (FER_F430Scuderia_07, MAS_MC12_04, MAS_MC12_HE_04, TOY_GT86_13, MAZ_RX8R3_11).
        pen = {"Center": round(remaining / 2.0), "Right": round(remaining)}[align]
    centre = width / 2.0
    baseline = top + size * font.ascent
    x, y, u, v = np.moveaxis(glyph.triangles, -1, 0)
    # VS 0x5b0fbc0: abs(x) for position, sign(x) (+1 for x>0, -1 for x<0, 0 for x==0) in o1.z.
    sign = np.where(x > 0, 1.0, np.where(x < 0, -1.0, 0.0))
    if np.any(sign == 0):
        raise ValueError("Zero-sign .vfont vertex unsupported")
    # Origin (-0.5, 0) from 0x5c8f520; local pen rounded before ScaleX about block centre.
    canvas_x = left + centre + scale_x * (pen - centre + size * (np.abs(x) - 0.5))
    canvas_y = baseline - size * y
    return canvas_x, canvas_y, u, v, sign


def _vfont_coverage(
    font: _Font,
    char: str,
    crop: tuple[int, int, int, int],
    *,
    left: float,
    top: float,
    width: float,
    size: float,
    align: str,
    scale_x: float,
    opacity: float,
    scale: float,
    pen: float | None = None,
) -> np.ndarray:
    """Evaluate FH4's .vfont VS (0x5b0fbc0) and Loop-Blinn/linear PS (0x56c9970) with AAtweak=(1,0.5,1,1)."""
    if not (math.isfinite(opacity) and 0 <= opacity <= 1 and math.isfinite(scale) and scale > 0):
        raise ValueError("Expected finite valid opacity and positive scale")
    canvas_x, canvas_y, u, v, sign = _vfont_glyph_xy(
        font, char, left=left, top=top, width=width, size=size, align=align, scale_x=scale_x, pen=pen
    )
    x0, y0, x1, y1 = crop
    result = np.zeros((y1 - y0, x1 - x0))
    for ti in range(len(v)):
        xy = np.stack((canvas_x[ti], canvas_y[ti]), axis=-1) * scale - (x0, y0)
        lo_x, lo_y = np.maximum(0, np.floor(xy.min(0))).astype(int)
        hi_x, hi_y = np.minimum(result.shape[::-1], np.ceil(xy.max(0))).astype(int)
        if lo_x >= hi_x or lo_y >= hi_y:
            continue
        basis = xy[:2] - xy[2]
        if np.linalg.det(basis) == 0:
            continue
        yy, xx = np.mgrid[lo_y:hi_y, lo_x:hi_x]
        inv = np.linalg.inv(basis)
        weights = (np.stack((xx, yy), axis=-1) + 0.5 - xy[2]) @ inv
        inside = (weights >= 0).all(axis=-1) & (weights.sum(axis=-1) <= 1)
        du = u[ti, :2] - u[ti, 2]
        dv = v[ti, :2] - v[ti, 2]
        ds = sign[ti, :2] - sign[ti, 2]
        uu = weights @ du + u[ti, 2]
        vv = weights @ dv + v[ti, 2]
        ss = weights @ ds + sign[ti, 2]
        # PS 0x56c9970 / 0x5769a00 / 0x576a950: Loop-Blinn distance (v - u^2) * s with
        # DX11 2x2 hardware pixel-quad coarse finite differences at (x_rt & ~1, y_rt & ~1).
        gu = inv @ du
        gv = inv @ dv
        gs = inv @ ds
        dist = (vv - uu * uu) * ss
        qx = ((xx + x0) & ~1) - x0
        qy = ((yy + y0) & ~1) - y0
        w00 = (np.stack((qx, qy), axis=-1) + 0.5 - xy[2]) @ inv
        u00 = w00 @ du + u[ti, 2]
        v00 = w00 @ dv + v[ti, 2]
        s00 = w00 @ ds + sign[ti, 2]
        d00 = (v00 - u00 * u00) * s00
        d10 = ((v00 + gv[0]) - (u00 + gu[0]) ** 2) * (s00 + gs[0])
        d01 = ((v00 + gv[1]) - (u00 + gu[1]) ** 2) * (s00 + gs[1])
        length = np.hypot(d10 - d00, d01 - d00)
        alpha = np.where(
            length > 0, np.clip(0.5 + dist / np.where(length > 0, length, 1.0), 0.0, 1.0), (dist > 0).astype(float)
        )
        dst = result[lo_y:hi_y, lo_x:hi_x]
        dst += inside * opacity * alpha * (1.0 - dst)
    return result


def _swatch(ns, data, encoding):
    bundle = ns["Bundle"]()
    bundle.deserialize(ns["BinaryStream"](data))
    blob = bundle.blobs[ns["Tag"].TXCB][0]
    header = blob.metadata[ns["Tag"].TXCH].stream.read()
    w, h = struct.unpack_from("<II", header, 24)
    if struct.unpack_from("<I", header, 64)[0] != encoding or struct.unpack_from("<I", header, 40)[0]:
        raise ValueError("unsupported gauge swatch")
    channels = 4 if encoding == 13 else 1  # literal UI RGBA8 or capture red plane
    if not w or not h or struct.unpack_from("<I", header, 76)[0] != w * h * channels:
        raise ValueError("invalid gauge swatch level")
    return np.frombuffer(blob.stream.read(), np.uint8, w * h * channels).reshape(h, w, channels)


def _mask(triangles, w, h):
    """Union at texel centres, preserving gaps and either winding."""
    mask = np.zeros((h, w), bool)
    for tri in triangles:
        a, b, c = tri
        if (b[0] - a[0]) * (c[1] - a[1]) == (b[1] - a[1]) * (c[0] - a[0]):
            continue
        x, y = np.floor(tri.min(0)).astype(int)
        right, bottom = np.ceil(tri.max(0)).astype(int)
        x, y = max(0, x), max(0, y)
        right, bottom = min(w, right), min(h, bottom)
        if x >= right or y >= bottom:
            continue
        u, v = np.arange(x, right) + 0.5, np.arange(y, bottom)[:, None] + 0.5
        edges = [(q[0] - p[0]) * (v - p[1]) - (q[1] - p[1]) * (u - p[0]) for p, q in ((a, b), (b, c), (c, a))]
        mask[y:bottom, x:right] |= np.logical_and.reduce([e >= 0 for e in edges]) | np.logical_and.reduce(
            [e <= 0 for e in edges]
        )
    return mask


def _single_ink(rgb, backing):
    """Every byte triple must be possible from one foreground over the declared base.

    Intersect coverage intervals implied by nearest-byte rounding in each
    channel. Neither colour is fitted. Keep the actual pixels unchanged.
    """
    colours = rgb.reshape(-1, 3).astype(float)
    base = np.asarray(backing)
    ink = colours[colours[:, 0].argmax()]
    delta = ink - base
    if delta[0] <= 0 or colours[:, 0].min() != base[0]:
        return False
    if np.any(colours[:, delta == 0] != base[delta == 0]):
        return False
    varying = delta != 0
    scale = delta[varying]
    coverage = (colours[:, varying] - base[varying]) / scale
    half = 0.5 / abs(scale)
    low = np.maximum(0, (coverage - half).max(1))
    high = np.minimum(1, (coverage + half).min(1))
    return np.all(low <= high)


def _matches(rgb, triangles, capture, origin):
    """Compare only whole blocks on the mesh with no downsampling ambiguity."""
    step = _PAGE[0] // capture.shape[1]
    h, w = rgb.shape[:2]
    x, y = origin
    observed = capture[y // step : (y + h) // step, x // step : (x + w) // step]
    red = rgb[:, :, 0]

    def blocks(selection):
        return selection.reshape(h // step, step, w // step, step).all((1, 3))

    inside = blocks(_mask(triangles, w, h))
    ink = inside & blocks(red == red.max())
    base = inside & blocks(red == red.min())
    return ink.any() and (observed[ink] == red.max()).all() and (observed[base] == red.min()).any()


def _reading(node):
    if node is None:
        return False
    if node.tag == f"{_LOCAL}FastTextBlock":
        return node.get("Text", "").startswith("{Binding ")
    # A separate rotating pointer. Never freeze a keyframe onto the dial.
    if node.tag != _UI + "Image" or len(node) != 1 or "RenderTransformOrigin" not in node.attrib:
        return False
    rotation = node.find(f"{_UI}Image.RenderTransform/{_UI}TransformGroup/{_UI}RotateTransform")
    angle = float(rotation.get("Angle", 0)) if rotation is not None else 0
    return math.isfinite(angle) and angle != 0


def panel(page, resolve, capture, xy, triangles):
    """One native-size, BC3-aligned static island with a border for bilinear sampling."""
    pts = xy[triangles]
    lo = np.floor((pts.min((0, 1)) - 1) / 4).astype(int) * 4
    hi = np.ceil((pts.max((0, 1)) + 1) / 4).astype(int) * 4
    if (lo < 0).any() or (hi > _PAGE).any() or (hi - lo > _SIZE).any():
        return None
    prefix = native_crop(page, (*lo, *hi), resolve)
    if len(prefix.images) != 1 or prefix.backing is None or not _reading(prefix.stop):
        return None
    if not _single_ink(prefix.rgb, prefix.backing) or not _matches(prefix.rgb, pts - lo, capture, lo):
        return None
    return prefix.rgb, lo, prefix.images[0]


def _xaml_colour(value: str | None) -> tuple[int, int, int] | None:
    if value == "Black":
        return (0, 0, 0)
    if value == "White":
        return (255, 255, 255)
    if value and len(value) == 9 and value.startswith("#FF"):
        try:
            r, g, b = bytes.fromhex(value[3:])
        except ValueError:
            return None
        else:
            return r, g, b
    return None


_OPACITY_PROPS = frozenset({"(UIElement.Opacity)", "Opacity"})
_VISIBILITY_PROPS = frozenset({"(UIElement.Visibility)", "Visibility"})
_VIS_OR_OPACITY_PROPS = _OPACITY_PROPS | _VISIBILITY_PROPS
_VIS_VALUES = {
    "Visible": "Visible",
    "Hidden": "Hidden",
    "Collapsed": "Collapsed",
    "{x:Static Visibility.Visible}": "Visible",
    "{x:Static Visibility.Hidden}": "Hidden",
    "{x:Static Visibility.Collapsed}": "Collapsed",
}


@dataclass(frozen=True)
class _AnalogGearPlan:
    sb_key: str
    min_gear: int
    max_gear: int
    # target_name -> prop_key ("vis" | "op" | "tx" | "ty") -> sorted tuple of (t, value, is_discrete)
    tracks: dict[str, dict[str, tuple[tuple[float, str | float, bool], ...]]]

    def seek_pct(self, gear: int) -> float:
        return min(1.0, max(0.0, (gear - self.min_gear) / (self.max_gear - self.min_gear)))

    def eval_visibility(self, target: str, t: float, base: str) -> str:
        kfs = self.tracks.get(target, {}).get("vis")
        if not kfs:
            return base
        val = base
        for kt, kv, _ in kfs:
            if kt <= t + 1e-12:
                val = str(kv)
            else:
                break
        return val

    def eval_double(self, target: str, prop: str, t: float, base: float) -> float:
        kfs = self.tracks.get(target, {}).get(prop)
        if not kfs:
            return base
        t0, v0, d0 = kfs[0]
        if t < t0:
            if d0 or t0 <= 0.0:
                return base
            return base + (t / t0) * (float(v0) - base)
        for i in range(len(kfs) - 1):
            ti, vi, _ = kfs[i]
            tj, vj, dj = kfs[i + 1]
            if ti <= t < tj:
                if dj or tj <= ti:
                    return float(vi)
                return float(vi) + ((t - ti) / (tj - ti)) * (float(vj) - float(vi))
        return float(kfs[-1][1])


def _parse_keytime(raw: str | None) -> float | None:
    if not raw:
        return None
    parts = raw.strip().split(":")
    try:
        if len(parts) == 1:
            sec = float(parts[0])
        elif len(parts) == 3:
            sec = float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
        else:
            return None
    except ValueError:
        return None
    return sec if math.isfinite(sec) and 0.0 <= sec <= 1.0 else None


def _parse_vis_keyframe(kf: ET.Element) -> tuple[float, str, bool] | None:
    if kf.tag.split("}")[-1] != "DiscreteObjectKeyFrame" or "KeySpline" in kf.attrib or "EasingFunction" in kf.attrib:
        return None
    kt = _parse_keytime(kf.get("KeyTime"))
    if kt is None:
        return None
    raw = kf.get("Value")
    if raw is None:
        if len(kf) != 1 or not kf[0].tag.endswith("DiscreteObjectKeyFrame.Value") or len(kf[0]) != 1:
            return None
        inner = kf[0][0]
        if inner.tag.split("}")[-1] != "Visibility" or len(inner) > 0:
            return None
        raw = (inner.text or "").strip()
    elif len(kf) > 0:
        return None
    val = _VIS_VALUES.get(raw)
    return (kt, val, True) if val is not None else None


def _parse_double_keyframe(kf: ET.Element, *, unit_range: bool) -> tuple[float, float, bool] | None:
    tag = kf.tag.split("}")[-1]
    if tag not in {"LinearDoubleKeyFrame", "EasingDoubleKeyFrame", "DiscreteDoubleKeyFrame"}:
        return None
    if len(kf) > 0 or "KeySpline" in kf.attrib or "EasingFunction" in kf.attrib:
        return None
    kt = _parse_keytime(kf.get("KeyTime"))
    if kt is None:
        return None
    try:
        val = float(kf.get("Value", ""))
    except ValueError:
        return None
    if not math.isfinite(val) or (unit_range and not (0.0 <= val <= 1.0)):
        return None
    return (kt, val, tag == "DiscreteDoubleKeyFrame")


def _has_default_timing(elem: ET.Element) -> bool:
    """True when BeginTime is 0 (or omitted), SpeedRatio is 1.0 (or omitted), and FillBehavior is HoldEnd."""
    if "BeginTime" in elem.attrib:
        bt = _parse_keytime(elem.get("BeginTime"))
        if bt is None or bt != 0.0:
            return False
    if "SpeedRatio" in elem.attrib:
        try:
            sr = float(elem.get("SpeedRatio", ""))
        except ValueError:
            return False
        if not math.isfinite(sr) or sr != 1.0:
            return False
    return elem.get("FillBehavior", "HoldEnd") == "HoldEnd"


def _parse_analog_track(track: ET.Element) -> tuple[str, str, tuple[tuple[float, str | float, bool], ...]] | None:
    if (
        not _is_single_play(track)
        or not _has_default_timing(track)
        or "Duration" in track.attrib
        or "By" in track.attrib
        or "EasingFunction" in track.attrib
        or track.get("IsAdditive", "False") != "False"
        or track.get("IsCumulative", "False") != "False"
    ):
        return None
    target = next((v for k, v in track.items() if k.endswith("TargetName")), None)
    prop = track.get("Storyboard.TargetProperty", "")
    tag = track.tag.split("}")[-1]
    if not target or not len(track):
        return None
    if tag == "ObjectAnimationUsingKeyFrames" and prop in _VISIBILITY_PROPS:
        prop_key = "vis"
        parsed = [_parse_vis_keyframe(kf) for kf in track]
    elif tag == "DoubleAnimationUsingKeyFrames":
        if prop in _OPACITY_PROPS:
            prop_key, unit_range = "op", True
        elif prop.startswith("(UIElement.RenderTransform).") and prop.endswith(".(TranslateTransform.X)"):
            prop_key, unit_range = "tx", False
        elif prop.startswith("(UIElement.RenderTransform).") and prop.endswith(".(TranslateTransform.Y)"):
            prop_key, unit_range = "ty", False
        else:
            return None
        parsed = [_parse_double_keyframe(kf, unit_range=unit_range) for kf in track]
    else:
        return None
    if any(p is None for p in parsed):
        return None
    kfs = tuple(p for p in parsed if p is not None)
    if any(kfs[i + 1][0] <= kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    return target, prop_key, kfs


def _page_gear_range(page: ET.Element) -> tuple[int, int] | None:
    cfgs = list(page.iter(f"{_LOCAL}DigitalGaugeConfig"))
    if len(cfgs) != 1:
        return None
    lo_raw, hi_raw = cfgs[0].get("MinGear"), cfgs[0].get("MaxGear")
    if lo_raw is None or hi_raw is None:
        return None
    try:
        lo_f, hi_f = float(lo_raw), float(hi_raw)
    except ValueError:
        return None
    if not (math.isfinite(lo_f) and math.isfinite(hi_f) and lo_f.is_integer() and hi_f.is_integer()):
        return None
    lo, hi = int(lo_f), int(hi_f)
    return (lo, hi) if hi > lo else None


def _other_sbs_compatible(page: ET.Element, sb_key: str, tracks: dict, controlled_sbs: set[str]) -> bool:
    """Confirm no other storyboard conflicts with AnalogGear targets (allows overridden single-play startup)."""
    for other_sb in page.findall(f".//{_UI}Storyboard"):
        okey = other_sb.get(f"{_X}Key", "")
        if okey == sb_key:
            continue
        is_ctrl = okey in controlled_sbs
        for tr in other_sb.iter():
            tn = next((v for k, v in tr.items() if k.endswith("TargetName")), None)
            if tn not in tracks:
                continue
            if is_ctrl or not (_is_single_play(other_sb) and _is_single_play(tr)):
                return False
            prop = tr.get("Storyboard.TargetProperty", "")
            pk = "vis" if prop in _VISIBILITY_PROPS else ("op" if prop in _OPACITY_PROPS else None)
            if pk is None or pk not in tracks[tn] or tracks[tn][pk][0][0] != 0.0:
                return False
    return True


def _parse_analog_gear(page: ET.Element) -> _AnalogGearPlan | None:
    """Parse `<StoryboardController SeekPct="{Binding AnalogGear}"/>` + `DigitalGaugeConfig`."""
    ctrls = [c for c in page.findall(f".//{_LOCAL}StoryboardController") if c.get("SeekPct") == "{Binding AnalogGear}"]
    if len(ctrls) != 1:
        return None
    match = _TARGET_REF.search(ctrls[0].get("Target", ""))
    if match is None:
        return None
    sb_key = match.group(1).strip()
    gear_range = _page_gear_range(page)
    if gear_range is None:
        return None
    sbs = [sb for sb in page.findall(f".//{_UI}Storyboard") if sb.get(f"{_X}Key") == sb_key]
    if len(sbs) != 1:
        return None
    sb = sbs[0]
    if not _is_single_play(sb) or not _has_default_timing(sb) or "Duration" in sb.attrib or not len(sb):
        return None
    tracks: dict[str, dict[str, tuple[tuple[float, str | float, bool], ...]]] = {}
    for tr in sb:
        parsed = _parse_analog_track(tr)
        if parsed is None:
            return None
        tn, pk, kfs = parsed
        t_entry = tracks.setdefault(tn, {})
        if pk in t_entry:
            return None
        t_entry[pk] = kfs
    controlled_sbs = {
        m.group(1).strip()
        for c in page.findall(f".//{_LOCAL}StoryboardController")
        if (m := _TARGET_REF.search(c.get("Target", ""))) is not None
    }
    if not _other_sbs_compatible(page, sb_key, tracks, controlled_sbs):
        return None
    return _AnalogGearPlan(sb_key, gear_range[0], gear_range[1], tracks)


def _is_single_play(elem: ET.Element) -> bool:
    """True unless a Storyboard or timeline repeats or auto-reverses."""
    if elem.get("AutoReverse", "False") != "False":
        return False
    repeat = elem.get("RepeatBehavior")
    return repeat is None or repeat in {"1x", "1"}


def _opacity_ends_zero(track: ET.Element, sb: ET.Element) -> bool:
    """True when an uncontrolled Opacity animation plays once and ends at steady-state 0."""
    prop = track.get("Storyboard.TargetProperty", "")
    if prop not in _OPACITY_PROPS:
        return True
    if not (_is_single_play(sb) and _is_single_play(track)):
        return False
    keyframes = [k for k in track if "KeyFrame" in k.tag]
    if not keyframes:
        to_val = track.get("To")
        return to_val is not None and float(to_val) == 0.0
    last_val = keyframes[-1].get("Value")
    return last_val is not None and float(last_val) == 0.0


def _track_values(track: ET.Element) -> list[float] | None:
    if (
        "By" in track.attrib
        or "EasingFunction" in track.attrib
        or track.get("IsAdditive", "False") != "False"
        or track.get("IsCumulative", "False") != "False"
    ):
        return None
    children = list(track)
    try:
        if children:
            if any(
                "KeyFrame" not in k.tag or len(k) > 0 or "KeySpline" in k.attrib or "EasingFunction" in k.attrib
                for k in children
            ):
                return None
            vals = [float(k.get("Value", "")) for k in children]
        else:
            vals = [float(track.attrib[a]) for a in ("From", "To") if a in track.attrib]
    except ValueError:
        return None
    return vals if vals and all(math.isfinite(v) for v in vals) else None


def _anim_prop_key(prop: str) -> str | None:
    suffixes = {
        "(RotateTransform.Angle)": "rot",
        "(ScaleTransform.ScaleX)": "sx",
        "(ScaleTransform.ScaleY)": "sy",
        "(TranslateTransform.X)": "tx",
        "(TranslateTransform.Y)": "ty",
    }
    for suffix, key in suffixes.items():
        if prop.endswith(suffix):
            return key
    if prop in {"(FrameworkElement.Width)", "Width"}:
        return "w"
    if prop in {"(FrameworkElement.Height)", "Height"}:
        return "h"
    return None


def _record_geom_anim(anim_map: dict[str, dict], target: str, track: ET.Element, prop: str) -> None:
    entry = anim_map.setdefault(target, {})
    key = _anim_prop_key(prop)
    vals = _track_values(track) if key is not None else None
    if key is None or vals is None:
        entry["other"] = None
        return
    lo, hi = min(vals), max(vals)
    prev = entry.get(key)
    entry[key] = (lo, hi) if prev is None else (min(prev[0], lo), max(prev[1], hi))


def _page_context(page: ET.Element):
    styles: dict[str, dict[str, str]] = {}
    for style in page.findall(f".//{_UI}Style"):
        key = style.get(f"{_X}Key")
        if key:
            styles[key] = {s.get("Property", ""): s.get("Value", "") for s in style.findall(f"{_UI}Setter")}
    controlled_sbs = set()
    for ctrl in page.findall(f".//{_LOCAL}StoryboardController"):
        if match := _TARGET_REF.search(ctrl.get("Target", "")):
            controlled_sbs.add(match.group(1).strip())
    all_targets = {v for e in page.iter() for k, v in e.items() if k.endswith("TargetName")}
    active_zero_targets: set[str] = set()
    geom_targets: set[str] = set()
    anim_map: dict[str, dict] = {}
    for sb in page.findall(f".//{_UI}Storyboard"):
        is_controlled = sb.get(f"{_X}Key", "") in controlled_sbs
        for e in sb.iter():
            target = next((v for k, v in e.items() if k.endswith("TargetName")), None)
            if target is None:
                continue
            prop = e.get("Storyboard.TargetProperty", "")
            if prop not in _VIS_OR_OPACITY_PROPS:
                geom_targets.add(target)
                _record_geom_anim(anim_map, target, e, prop)
            if is_controlled or not _opacity_ends_zero(e, sb):
                active_zero_targets.add(target)
    return styles, all_targets, active_zero_targets, geom_targets, anim_map


def _gear_cells_layout(ymin_s: float, ymax_s: float, oy: int) -> list[tuple[int, int, int]] | None:
    """Return 7 (row_i, block_row_start, block_row_end) tuples if all 4x4 BC3 block rows are disjoint."""
    used: set[int] = set()
    cells: list[tuple[int, int, int]] = []
    for i in range(len(_GEAR_CHARS)):
        dv = float(np.float32(i) * _GEAR_STEP) * _SIZE
        row_i = round(dv)
        # +/-1 texel covers bilinear (0.5), f16 UV quantization (<=0.25) and sub-texel shift.
        lo = (ymin_s - oy) + dv - 1.0
        hi = (ymax_s - oy) + dv + 1.0
        b0 = math.floor(lo) // 4
        b1 = (math.ceil(hi) + 3) // 4
        if b0 < 0 or b1 > _SIZE // 4:
            return None
        blocks = set(range(b0, b1))
        if used & blocks:
            return None
        used |= blocks
        cells.append((row_i, b0 * 4, b1 * 4))
    return cells


def _parse_rto_str(rto: str | None) -> tuple[float, float] | None:
    if not rto:
        return (0.0, 0.0)
    parts = rto.split(",")
    if len(parts) != 2:
        return None
    ox_f, oy_f = float(parts[0]), float(parts[1])
    return (ox_f, oy_f) if (math.isfinite(ox_f) and math.isfinite(oy_f)) else None


def _parse_rto(node: ET.Element) -> tuple[float, float] | None:
    return _parse_rto_str(node.get("RenderTransformOrigin"))


_TRANSFORM_ORDER = {
    "ScaleTransform": 0,
    "SkewTransform": 1,
    "RotateTransform": 2,
    "TranslateTransform": 3,
}
_UNSUPPORTED_ELEM_ATTRS = frozenset(
    {"RenderTransform", "LayoutTransform", "Clip", "Margin", "Canvas.Right", "Canvas.Bottom", "Style"}
)
_UNSUPPORTED_TEXT_ATTRS = frozenset(
    {"RenderTransform", "LayoutTransform", "Clip", "Margin", "Canvas.Right", "Canvas.Bottom"}
)


def _iter_transforms(rt: ET.Element) -> list[ET.Element] | None:
    if len(rt) != 1:
        return None
    child = rt[0]
    if child.tag.split("}")[-1] == "TransformGroup":
        return None if any(len(c) > 0 for c in child) else list(child)
    return None if len(child) > 0 else [child]


def _parse_transform_group(rt: ET.Element) -> tuple[float, float, float, float, bool] | None:
    """Parse strict Scale->Skew->Rotate->Translate TransformGroup (max one each); returns (sx, sy, tx, ty, rotated)."""
    items = _iter_transforms(rt)
    if items is None:
        return None
    sx, sy, tx, ty = 1.0, 1.0, 0.0, 0.0
    rotated = False
    last_rank = -1
    for el in items:
        etag = el.tag.split("}")[-1]
        rank = _TRANSFORM_ORDER.get(etag)
        if rank is None or rank <= last_rank:
            return None
        last_rank = rank
        if etag == "ScaleTransform":
            if float(el.get("CenterX", 0)) != 0.0 or float(el.get("CenterY", 0)) != 0.0:
                return None
            s_x, s_y = float(el.get("ScaleX", 1)), float(el.get("ScaleY", 1))
            if not (math.isfinite(s_x) and math.isfinite(s_y)):
                return None
            sx, sy = s_x, s_y
        elif etag == "SkewTransform":
            if any(float(v) != 0.0 for v in el.attrib.values()):
                return None
        elif etag == "RotateTransform":
            if float(el.get("CenterX", 0)) != 0.0 or float(el.get("CenterY", 0)) != 0.0:
                return None
            ang = float(el.get("Angle", 0))
            if not math.isfinite(ang):
                return None
            rotated = ang != 0.0
        else:
            dx, dy = float(el.get("X", 0)), float(el.get("Y", 0))
            if not (math.isfinite(dx) and math.isfinite(dy)):
                return None
            tx, ty = dx, dy
    return sx, sy, tx, ty, rotated


def _element_transform(node: ET.Element, tag: str) -> tuple[float, float, float, float, bool] | None:
    """Return (sx, sy, tx, ty, rotated) for a Rectangle/Image element, rejecting unknown children."""
    if not len(node):
        return (1.0, 1.0, 0.0, 0.0, False)
    rt = None
    allowed_paint = {f"{_UI}{tag}.Fill", f"{_UI}{tag}.OpacityMask"}
    for child in node:
        if child.tag == f"{_UI}{tag}.RenderTransform":
            if rt is not None:
                return None
            rt = child
        elif child.tag not in allowed_paint:
            return None
    return _parse_transform_group(rt) if rt is not None else (1.0, 1.0, 0.0, 0.0, False)


def _hull_for_params(
    rx: float, ry: float, w: float, h: float, rto, sx: float, sy: float, *, rotated: bool, pad: float = 0.0
):
    px, py = rx + rto[0] * w, ry + rto[1] * h
    lx0, ly0, lx1, ly1 = rx - pad, ry - pad, rx + w + pad, ry + h + pad
    if rotated:
        rad = max(
            math.hypot((cx - px) * sx, (cy - py) * sy) for cx, cy in ((lx0, ly0), (lx1, ly0), (lx0, ly1), (lx1, ly1))
        )
        return px - rad, py - rad, px + rad, py + rad
    a, b = px + (lx0 - px) * sx, px + (lx1 - px) * sx
    c, d = py + (ly0 - py) * sy, py + (ly1 - py) * sy
    return min(a, b), min(c, d), max(a, b), max(c, d)


def _animated_outside(
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    tg: tuple[float, float, float, float, bool],
    rto: tuple[float, float],
    anim: dict | None,
    box_n: tuple[int, int, int, int],
    *,
    stroke_pad: float = 0.0,
) -> bool:
    """True when an element stays strictly outside `box_n` over its base transform and all storyboard keyframes."""
    if anim and "other" in anim:
        return False
    base_sx, base_sy, base_tx, base_ty, rotated = tg
    is_rot = rotated or bool(anim and "rot" in anim)
    sx_vals = {base_sx, *(anim["sx"] if anim and "sx" in anim else ())}
    sy_vals = {base_sy, *(anim["sy"] if anim and "sy" in anim else ())}
    tx_vals = {base_tx, *(anim["tx"] if anim and "tx" in anim else ())}
    ty_vals = {base_ty, *(anim["ty"] if anim and "ty" in anim else ())}
    w_vals = {rw, *(anim["w"] if anim and "w" in anim else ())}
    h_vals = {rh, *(anim["h"] if anim and "h" in anim else ())}
    if any(v < 0 for v in w_vals) or any(v < 0 for v in h_vals):
        return False
    hulls = [
        _hull_for_params(rx, ry, w, h, rto, sx, sy, rotated=is_rot, pad=stroke_pad)
        for w in w_vals
        for h in h_vals
        for sx in sx_vals
        for sy in sy_vals
    ]
    x0 = min(b[0] for b in hulls) + min(tx_vals)
    y0 = min(b[1] for b in hulls) + min(ty_vals)
    x1 = max(b[2] for b in hulls) + max(tx_vals)
    y1 = max(b[3] for b in hulls) + max(ty_vals)
    nx0, ny0, nx1, ny1 = box_n
    return x1 <= nx0 or x0 >= nx1 or y1 <= ny0 or y0 >= ny1


def _elem_transformed_bounds(
    node: ET.Element,
    tag: str,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    *,
    override_tx: float | None = None,
    override_ty: float | None = None,
) -> tuple[float, float, float, float] | None:
    """Exact axis-aligned bounds of a Rectangle/Image with pure Scale/Translate RenderTransform."""
    if not len(node):
        if override_tx is not None or override_ty is not None:
            return None
        return (rx, ry, rx + rw, ry + rh)
    rt = node.find(f"{_UI}{tag}.RenderTransform")
    if rt is None or len(node) != 1:
        return None
    tg = _parse_transform_group(rt)
    if tg is None or tg[4] or tg[0] <= 0 or tg[1] <= 0:
        return None
    sx, sy, tx, ty, _ = tg
    if override_tx is not None:
        tx = override_tx
    if override_ty is not None:
        ty = override_ty
    if (sx != 1.0 or sy != 1.0) and "RenderTransformOrigin" not in node.attrib:
        return None
    rto = _parse_rto(node)
    if rto is None:
        return None
    x0, y0, x1, y1 = _hull_for_params(rx, ry, rw, rh, rto, sx, sy, rotated=False)
    return x0 + tx, y0 + ty, x1 + tx, y1 + ty


def _sort_children_zindex(node: ET.Element) -> list[ET.Element]:
    """Stable WPF Panel.ZIndex ordering of direct Canvas children (default 0; rejects non-integers)."""

    def zkey(child: ET.Element) -> int:
        for k, v in child.attrib.items():
            if k.endswith("ZIndex"):
                return int(v)
        return 0

    return sorted(node, key=zkey)


def _is_centre_origin(value: str | None) -> bool:
    if not value:
        return False
    parts = value.split(",")
    if len(parts) != 2:
        return False
    return float(parts[0]) == 0.5 and float(parts[1]) == 0.5


def _text_outside_crop(
    ff: str | None,
    left: float,
    top: float,
    w: float,
    sz: float,
    align: str,
    sx: float,
    skew_x: float,
    box_n: tuple[int, int, int, int],
    *,
    rto_centre: bool,
    vert_extent: float,
) -> bool:
    """True when an un-rotated DG FastTextBlock cannot reach `box_n` regardless of string length."""
    if ff not in _DG_ALL_FAMILIES or abs(skew_x) >= 89.0:
        return False
    nx0, ny0, nx1, ny1 = box_n
    if top >= ny1 or top + sz * _DG_MAX_BOT_EM <= ny0:
        return True
    if (sx != 1.0 or skew_x != 0.0) and not rto_centre:
        return False
    mid_x = left + w / 2.0
    bx0, bx1 = mid_x - w * sx / 2.0, mid_x + w * sx / 2.0
    # Horizontal shear from SkewTransform(AngleX) over full layout/glyph height `vert_extent`.
    pad_x = _DG_MAX_OVERHANG_EM * sz * sx + abs(math.tan(math.radians(skew_x))) * vert_extent
    if align == "Right" and bx1 + pad_x <= nx0:
        return True
    return align == "Left" and bx0 - pad_x >= nx1


def _bounded_text_outside_crop(
    text: str,
    font: _Font | None,
    left: float,
    w: float,
    sz: float,
    align: str,
    sx: float,
    skew_x: float,
    box_n: tuple[int, int, int, int],
    *,
    rto_centre: bool,
    vert_extent: float,
) -> bool:
    """Provable horizontal bound for literal or bounded-binding text using `.vfont` glyph advances."""
    if font is None or abs(skew_x) >= 89.0 or ((sx != 1.0 or skew_x != 0.0) and not rto_centre):
        return False
    if text.startswith("{Binding "):
        max_chars = _BINDING_MAX_CHARS.get(text)
        if max_chars is None or not font.glyphs:
            return False
        max_adv = max(g.advance for g in font.glyphs.values())
        span = (max_chars * max_adv + max(0, max_chars - 1) * font.max_pos_kern) * sz
    else:
        if not all(ch in font.glyphs for ch in text):
            return False
        span = (sum(font.glyphs[ch].advance for ch in text) + max(0, len(text) - 1) * font.max_pos_kern) * sz
    mid_x = left + w / 2.0
    # Overhang + local round() pen shift (<= 0.5 * sx) + 1-px AA margin + skew shear.
    pad_x = _DG_MAX_OVERHANG_EM * sz * sx + 0.5 * sx + 1.0 + abs(math.tan(math.radians(skew_x))) * vert_extent
    if align == "Right":
        lo_x, hi_x = mid_x + sx * (w / 2.0 - span) - pad_x, mid_x + sx * (w / 2.0) + pad_x
    elif align == "Center":
        lo_x, hi_x = mid_x - sx * (span / 2.0) - pad_x, mid_x + sx * (span / 2.0) + pad_x
    elif align == "Left":
        lo_x, hi_x = mid_x - sx * (w / 2.0) - pad_x, mid_x + sx * (span - w / 2.0) + pad_x
    else:
        return False
    nx0, _, nx1, _ = box_n
    return hi_x <= nx0 or lo_x >= nx1


def _text_node_outside_crop(node: ET.Element, px: float, py: float, st: _GearEvalState) -> bool:
    name = node.get(_NAME, "FastTextBlock")
    if name in st.geom_targets or node.attrib.keys() & _UNSUPPORTED_TEXT_ATTRS:
        return False
    st_props = _resolve_text_style(node, st)
    if st_props is None or st_props.keys() & _UNSUPPORTED_TEXT_ATTRS:
        return False
    ff = node.get("FontFamily") or st_props.get("FontFamily")
    align = node.get("TextAlignment") or st_props.get("TextAlignment") or "Left"
    rto = node.get("RenderTransformOrigin") or st_props.get("RenderTransformOrigin")
    left = px + float(node.get("Canvas.Left", 0))
    top = py + float(node.get("Canvas.Top", 0))
    w = float(node.get("Width", 0))
    sz = float(node.get("FontSize", st_props.get("FontSize", 0)))
    h_decl = float(node.get("Height", st_props.get("Height", 0)))
    sx, sy, skew_x, other = _text_transform(node)
    if (
        other
        or not all(math.isfinite(v) for v in (left, top, w, sz, h_decl, sx, sy, skew_x))
        or w < 0
        or sz <= 0
        or h_decl < 0
        or sx <= 0
        or sy <= 0
    ):
        return False
    g_max = sz * _DG_MAX_BOT_EM
    h_max = max(h_decl, g_max)
    if w == 0.0:
        _, ny0, _, ny1 = st.box_n
        return ff in _DG_ALL_FAMILIES and sy == 1.0 and skew_x == 0.0 and (top >= ny1 or top + g_max <= ny0)
    if sy != 1.0:
        if ff not in _DG_ALL_FAMILIES or skew_x != 0.0:
            return False
        rto_pt = _parse_rto_str(rto)
        if rto_pt is None or not (0.0 <= rto_pt[1] <= 1.0):
            return False
        # Exact affine envelope for y' = (1 - sy)*py + sy*y with py in [top, top+h_max], y in [top, top+g_max].
        y_lo = top - (sy - 1.0) * h_max if sy > 1.0 else top
        y_hi = top + sy * g_max if sy > 1.0 else top + h_max
        _, ny0, _, ny1 = st.box_n
        return y_lo >= ny1 or y_hi <= ny0
    rto_c = _is_centre_origin(rto)
    if _text_outside_crop(ff, left, top, w, sz, align, sx, skew_x, st.box_n, rto_centre=rto_c, vert_extent=h_max):
        return True
    return _bounded_text_outside_crop(
        node.get("Text", ""),
        st.all_fonts.get(ff or ""),
        left,
        w,
        sz,
        align,
        sx,
        skew_x,
        st.box_n,
        rto_centre=rto_c,
        vert_extent=h_max,
    )


def _is_empty_path(node: ET.Element, name: str, st: _GearEvalState) -> bool:
    """Zero-size unstroked Blend Path artefact (Stretch='Fill' or no Fill; e.g. Data='M-32,608')."""
    return (
        float(node.get("Width", -1)) == 0.0
        and float(node.get("Height", -1)) == 0.0
        and "Stroke" not in node.attrib
        and (node.get("Stretch") == "Fill" or "Fill" not in node.attrib)
        and not (node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS)
        and name not in st.all_targets
        and len(node) == 0
    )


def _rect_or_image_outside(node: ET.Element, tag: str, px: float, py: float, name: str, st: _GearEvalState) -> bool:
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh)) or rw < 0 or rh < 0:
        return False
    stroke_pad = 0.0
    if tag == "Rectangle" and "Stroke" in node.attrib:
        sw = float(node.get("StrokeThickness", 1.0))
        if not math.isfinite(sw) or sw < 0:
            return False
        stroke_pad = sw / 2.0
    if tag == "Image" and (rw <= 0 or rh <= 0):
        return False
    rto = _parse_rto(node)
    tg = _element_transform(node, tag)
    if rto is None or tg is None:
        return False
    return _animated_outside(rx, ry, rw, rh, tg, rto, st.anim_map.get(name), st.box_n, stroke_pad=stroke_pad)


def _subtree_outside_crop(node: ET.Element, px: float, py: float, st: _GearEvalState) -> bool:
    """True if every drawable element in `node`'s subtree is strictly outside `st.box_n`."""
    tag = node.tag.split("}")[-1]
    name = node.get(_NAME, tag)
    if tag in {"StoryboardController", "VisualStateManager.VisualStateGroups"}:
        return True
    if tag == "Path":
        return _is_empty_path(node, name, st)
    if tag == "Canvas":
        if (
            name in st.geom_targets
            or node.get("ClipToBounds", "False") == "True"
            or node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS
        ):
            return False
        if any("." in c.tag.split("}")[-1] and not c.tag.endswith("VisualStateGroups") for c in node):
            return False
        cx, cy = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
        if not (math.isfinite(cx) and math.isfinite(cy)):
            return False
        if node.get("Background", "Transparent") != "Transparent":
            cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
            nx0, ny0, nx1, ny1 = st.box_n
            if not (math.isfinite(cw) and math.isfinite(ch)) or (
                px + cx < nx1 and px + cx + cw > nx0 and py + cy < ny1 and py + cy + ch > ny0
            ):
                return False
        return all(_subtree_outside_crop(child, px + cx, py + cy, st) for child in node)
    if tag in ("Rectangle", "Image"):
        return _rect_or_image_outside(node, tag, px, py, name, st)
    return tag == "FastTextBlock" and _text_node_outside_crop(node, px, py, st)


def _resolve_text_style(node: ET.Element, st: _GearEvalState) -> dict[str, str] | None:
    if "Style" not in node.attrib:
        return {}
    match = _STYLE_REF.search(node.attrib["Style"])
    if match is None:
        return None
    key = match.group(1).strip()
    return st.styles.get(key)


def _text_transform(node: ET.Element) -> tuple[float, float, float, bool]:
    """Return (scale_x, scale_y, skew_x, has_other_transform) for a FastTextBlock."""
    sx, sy, skew_x, other, saw_skew = 1.0, 1.0, 0.0, False, False
    rt_tag = f"{_LOCAL}FastTextBlock.RenderTransform"
    rt = None
    for child in node:
        if child.tag == rt_tag and rt is None:
            rt = child
        else:
            return sx, sy, skew_x, True
    if rt is None:
        return sx, sy, skew_x, other
    items = _iter_transforms(rt)
    if items is None:
        return sx, sy, skew_x, True
    for el in items:
        tag = el.tag.split("}")[-1]
        if tag == "ScaleTransform":
            if saw_skew or float(el.get("CenterX", 0.0)) != 0.0 or float(el.get("CenterY", 0.0)) != 0.0:
                other = True
            sx *= float(el.get("ScaleX", 1.0))
            sy *= float(el.get("ScaleY", 1.0))
        elif tag == "SkewTransform":
            ax = float(el.get("AngleX", 0.0))
            if (
                float(el.get("AngleY", 0.0)) != 0.0
                or float(el.get("CenterX", 0.0)) != 0.0
                or float(el.get("CenterY", 0.0)) != 0.0
            ):
                other = True
            if ax != 0.0:
                if saw_skew:
                    other = True
                skew_x = ax
                saw_skew = True
        elif tag in ("RotateTransform", "TranslateTransform"):
            if any(float(v) != 0.0 for v in el.attrib.values()):
                other = True
        else:
            other = True
    return sx, sy, skew_x, other


@dataclass
class _GearEvalState:
    crop_s: tuple[int, int, int, int]
    box_n: tuple[int, int, int, int]
    scale: float
    fonts: dict[str, _Font]
    all_fonts: dict[str, _Font]
    styles: dict[str, dict[str, str]]
    all_targets: set[str]
    controlled_targets: set[str]
    geom_targets: set[str]
    anim_map: dict[str, dict]
    resolve: object
    gear_char: str
    rgb: np.ndarray | None = None
    gear_blocks: list[tuple[_Font, float, float, float, float, str, float]] | None = None
    speed_slot: int | None = None  # None: gear mode, -1: speed complement, 0..2: digit slot
    speed_char: str = ""
    speed_blocks: list[tuple[_Font, float, float, float, float, float]] | None = None
    used_image: bool = False
    analog_gear: _AnalogGearPlan | None = None
    analog_t: float | None = None
    analog_hits: int = 0

    def __post_init__(self):
        self.gear_blocks = []
        self.speed_blocks = []

    def is_analog_target(self, name: str) -> bool:
        return self.analog_gear is not None and self.analog_t is not None and name in self.analog_gear.tracks


def _vs_aa_cov(xx: np.ndarray, yy: np.ndarray, rx: float, ry: float, rw: float, rh: float, scale: float) -> np.ndarray:
    """1-pixel screen-space edge AA ramp from ForzaHorizon4.exe VS 0x5a688c0."""
    qx0, qx1 = rx * scale, (rx + rw) * scale
    qy0, qy1 = ry * scale, (ry + rh) * scale
    cov_x = np.clip(np.minimum((xx + 0.5) - (qx0 - 0.5), (qx1 + 0.5) - (xx + 0.5)), 0.0, 1.0)
    cov_y = np.clip(np.minimum((yy + 0.5) - (qy0 - 0.5), (qy1 + 0.5) - (yy + 0.5)), 0.0, 1.0)
    return cov_x * cov_y


def _composite_dx11_rect(
    dst: np.ndarray,
    col: tuple[int, int, int],
    bounds: tuple[float, float, float, float],
    crop_s: tuple[int, int, int, int],
    scale: float,
    op: float,
) -> None:
    """Composite a solid unrounded Rectangle with VS 0x5a688c0 1-px AA ramp + PS 0x56f9cf0 blend."""
    ox, oy, x_end, y_end = crop_s
    yy, xx = np.mgrid[oy:y_end, ox:x_end]
    bx0, by0, bx1, by1 = bounds
    cov = _vs_aa_cov(xx, yy, bx0, by0, bx1 - bx0, by1 - by0, scale)
    if not np.any(cov > 0):
        return
    p = (op * cov)[..., None]
    dst[:] = np.rint(p * np.array(col, float) + (1.0 - p) * dst).astype(np.uint8)


def _analog_tx_ty(name: str, st: _GearEvalState, node: ET.Element, tag: str) -> tuple[float | None, float | None]:
    if not st.is_analog_target(name):
        return None, None
    assert st.analog_gear is not None and st.analog_t is not None
    tracks = st.analog_gear.tracks[name]
    if "tx" not in tracks and "ty" not in tracks:
        return None, None
    tg = _element_transform(node, tag)
    if tg is None:
        return None, None
    tx = st.analog_gear.eval_double(name, "tx", st.analog_t, tg[2]) if "tx" in tracks else None
    ty = st.analog_gear.eval_double(name, "ty", st.analog_t, tg[3]) if "ty" in tracks else None
    return tx, ty


def _fill_rect_pixels(
    st: _GearEvalState,
    col: tuple[int, int, int],
    bounds: tuple[float, float, float, float],
    clipped: tuple[float, float, float, float],
    op: float,
) -> bool:
    ox, oy, x_end, y_end = st.crop_s
    ex0, ey0, ex1, ey1 = clipped
    if op == 1.0 and clipped == st.box_n:
        st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
        return True
    if st.rgb is None:
        return False
    se = [v * st.scale for v in (ex0, ey0, ex1, ey1)]
    if any(abs(v - round(v)) > 1e-6 for v in se):
        _composite_dx11_rect(st.rgb, col, bounds, st.crop_s, st.scale, op)
        return True
    ix0, iy0, ix1, iy1 = (int(round(v)) for v in se)
    _over(st.rgb[iy0 - oy : iy1 - oy, ix0 - ox : ix1 - ox], np.array((*col, 255), np.uint8), op)
    return True


def _eval_rect(node: ET.Element, px: float, py: float, name: str, op: float, st: _GearEvalState) -> bool:
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    if _rect_or_image_outside(node, "Rectangle", px, py, name, st):
        return True
    is_ag = st.is_analog_target(name)
    rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    rad_x, rad_y = float(node.get("RadiusX", 0)), float(node.get("RadiusY", 0))
    if (
        not all(math.isfinite(v) for v in (rx, ry, rw, rh, rad_x, rad_y))
        or rw < 0
        or rh < 0
        or (name in st.all_targets and not is_ag)
    ):
        return False
    has_stroke = "Stroke" in node.attrib
    if has_stroke and node.get("Stroke") != node.get("Fill"):
        return False
    ov_tx, ov_ty = _analog_tx_ty(name, st, node, "Rectangle")
    bounds = _elem_transformed_bounds(node, "Rectangle", rx, ry, rw, rh, override_tx=ov_tx, override_ty=ov_ty)
    col = _xaml_colour(node.get("Fill"))
    if bounds is None or col is None:
        return False
    if is_ag:
        st.analog_hits += 1
    nx0, ny0, nx1, ny1 = st.box_n
    clipped = (max(nx0, bounds[0]), max(ny0, bounds[1]), min(nx1, bounds[2]), min(ny1, bounds[3]))
    if clipped[2] <= clipped[0] or clipped[3] <= clipped[1]:
        return is_ag and not has_stroke
    # Identical colour over an already-uniform buffer is an exact no-op even on fractional or rounded edges.
    if st.rgb is not None and (st.rgb == np.array(col, np.uint8)).all():
        return True
    if rad_x != 0.0 or rad_y != 0.0:
        return False
    if op == 1.0 and clipped == st.box_n:
        ox, oy, x_end, y_end = st.crop_s
        st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
        return True
    if has_stroke and (not math.isfinite(sw := float(node.get("StrokeThickness", 1.0))) or sw != 0.0):
        return False
    return _fill_rect_pixels(st, col, bounds, clipped, op)


def _composite_dx11_image(
    dst: np.ndarray,
    img: np.ndarray,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    crop_s: tuple[int, int, int, int],
    scale: float,
    op: float,
) -> bool:
    """DX11 fractional/scaled Image compositing (ForzaHorizon4.exe VS 0x5a688c0 + PS 0x56f9cf0).

    Bilinear half-texel sampling with D3D11_TEXTURE_ADDRESS_BORDER = (0, 0, 0, 0),
    weighted by the 1-px screen-space edge AA ramp, premultiplied source-over.
    """
    if scale <= 0 or rw <= 0 or rh <= 0 or np.any(img[..., :3] > img[..., 3:]):
        return False
    ox, oy, x_end, y_end = crop_s
    sh, sw = img.shape[:2]
    yy, xx = np.mgrid[oy:y_end, ox:x_end]
    cov = _vs_aa_cov(xx, yy, rx, ry, rw, rh, scale)
    if not np.any(cov > 0):
        return True
    cx = (xx + 0.5) / scale
    cy = (yy + 0.5) / scale
    fx = ((cx - rx) / rw) * sw - 0.5
    fy = ((cy - ry) / rh) * sh - 0.5
    ix0 = np.floor(fx).astype(int)
    iy0 = np.floor(fy).astype(int)
    wx = (fx - ix0)[..., None]
    wy = (fy - iy0)[..., None]
    # 1-texel transparent border yields exact D3D11_TEXTURE_ADDRESS_BORDER = (0, 0, 0, 0).
    pad = np.pad(img.astype(float), ((1, 1), (1, 1), (0, 0)))
    x0i = np.clip(ix0 + 1, 0, sw + 1)
    x1i = np.clip(ix0 + 2, 0, sw + 1)
    y0i = np.clip(iy0 + 1, 0, sh + 1)
    y1i = np.clip(iy0 + 2, 0, sh + 1)
    sampled = (
        (1.0 - wx) * (1.0 - wy) * pad[y0i, x0i]
        + wx * (1.0 - wy) * pad[y0i, x1i]
        + (1.0 - wx) * wy * pad[y1i, x0i]
        + wx * wy * pad[y1i, x1i]
    )
    p = (op * cov)[..., None]
    weight = 1.0 - p * (sampled[..., 3:] / 255.0)
    dst[:] = np.rint(p * sampled[..., :3] + dst * weight).astype(np.uint8)
    return True


def _valid_image_stretch(node: ET.Element, rw: float, rh: float, sw: int, sh: int) -> bool:
    stretch = node.get("Stretch", "Uniform")
    if stretch == "Fill":
        return True
    return stretch == "Uniform" and math.isclose(rw * sh, rh * sw, rel_tol=1e-6, abs_tol=1e-6)


def _eval_image(node: ET.Element, px: float, py: float, name: str, op: float, st: _GearEvalState) -> bool:
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    if _rect_or_image_outside(node, "Image", px, py, name, st):
        return True
    is_ag = st.is_analog_target(name)
    nx0, ny0, nx1, ny1 = st.box_n
    ox, oy, x_end, y_end = st.crop_s
    rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    if (
        not all(math.isfinite(v) for v in (rx, ry, rw, rh))
        or rw <= 0
        or rh <= 0
        or (name in st.all_targets and not is_ag)
        or st.rgb is None
    ):
        return False
    ov_tx, ov_ty = _analog_tx_ty(name, st, node, "Image")
    bounds = _elem_transformed_bounds(node, "Image", rx, ry, rw, rh, override_tx=ov_tx, override_ty=ov_ty)
    if bounds is None:
        return False
    bx0, by0, bx1, by1 = bounds
    bw, bh = bx1 - bx0, by1 - by0
    if bw <= 0 or bh <= 0:
        return False
    if is_ag:
        st.analog_hits += 1
    if bx1 <= nx0 or bx0 >= nx1 or by1 <= ny0 or by0 >= ny1:
        return True
    img = st.resolve(node.attrib["Source"])
    if img.dtype != np.uint8 or img.ndim != 3 or img.shape[2] != 4:
        return False
    sh, sw = img.shape[:2]
    if not _valid_image_stretch(node, rw, rh, sw, sh):
        return False
    st.used_image = True
    # Keep exact screen-aligned native-size images (1.0 integer or 0.5 even-aligned) byte-identical.
    exact_aligned = (
        (sh, sw) == (bh, bw)
        and bx0.is_integer()
        and by0.is_integer()
        and (st.scale == 1.0 or (st.scale == 0.5 and all(int(v) % 2 == 0 for v in (bx0, by0, bw, bh))))
    )
    if exact_aligned:
        ex0, ey0, ex1, ey1 = max(nx0, bx0), max(ny0, by0), min(nx1, bx1), min(ny1, by1)
        ix0, iy0, ix1, iy1 = int(ex0), int(ey0), int(ex1), int(ey1)
        src = img[iy0 - int(by0) : iy1 - int(by0), ix0 - int(bx0) : ix1 - int(bx0)]
        if st.scale == 1.0:
            _over(st.rgb[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
        else:
            nat = np.repeat(np.repeat(st.rgb, 2, axis=0), 2, axis=1)
            _over(nat[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
            st.rgb[:] = np.rint(nat.reshape(y_end - oy, 2, x_end - ox, 2, 3).mean((1, 3))).astype(np.uint8)
        return True
    return _composite_dx11_image(st.rgb, img, bx0, by0, bw, bh, st.crop_s, st.scale, op)


def _eval_text(node: ET.Element, px: float, py: float, name: str, op: float, st: _GearEvalState) -> bool:
    if node.attrib.keys() & _UNSUPPORTED_TEXT_ATTRS:
        return False
    st_props = _resolve_text_style(node, st)
    if (
        st_props is None
        or st_props.get("Visibility", "Visible") != "Visible"
        or st_props.keys() & _UNSUPPORTED_TEXT_ATTRS
    ):
        return False
    if _text_node_outside_crop(node, px, py, st):
        return True
    ff = node.get("FontFamily") or st_props.get("FontFamily")
    align = node.get("TextAlignment") or st_props.get("TextAlignment") or "Left"
    fg = _xaml_colour(node.get("Foreground") or st_props.get("Foreground"))
    rto = node.get("RenderTransformOrigin") or st_props.get("RenderTransformOrigin")
    left = px + float(node.get("Canvas.Left", 0))
    top = py + float(node.get("Canvas.Top", 0))
    w = float(node.get("Width", 0))
    sz = float(node.get("FontSize", st_props.get("FontSize", 0)))
    sx, sy, skew_x, other = _text_transform(node)
    if not all(math.isfinite(v) for v in (left, top, w, sz, sx, sy, skew_x)) or w <= 0 or sz <= 0 or sx <= 0:
        return False
    if name in st.all_targets or other or sy != 1.0 or skew_x != 0.0 or (sx != 1.0 and not _is_centre_origin(rto)):
        return False
    font = st.fonts.get(ff or "")
    if font is None or fg is None or st.rgb is None or align not in ("Center", "Right"):
        return False
    text = node.get("Text", "")
    pen: float | None = None
    if text == "{Binding Speed}":
        if st.speed_slot is None or align != "Right" or _speed_font_metrics(font) is None:
            return False
        st.speed_blocks.append((font, left, top, w, sz, sx))
        if st.speed_slot < 0 or not st.speed_char:
            return True
        step = sz * font.glyphs["0"].advance
        pen = round(w - step) - st.speed_slot * step
        ch = st.speed_char
    elif text == "{Binding Gear}":
        if st.speed_slot is not None or st.analog_gear is not None:
            return False
        st.gear_blocks.append((font, left, top, w, sz, align, sx))
        ch = st.gear_char
    elif len(text) == 1 and text in font.glyphs:
        ch = text
    else:
        return False
    cov = _vfont_coverage(
        font,
        ch,
        st.crop_s,
        left=left,
        top=top,
        width=w,
        size=sz,
        align=align,
        scale_x=sx,
        opacity=op,
        scale=st.scale,
        pen=pen,
    )
    st.rgb[:] = np.rint(st.rgb * (1.0 - cov[..., None]) + np.array(fg, float) * cov[..., None]).astype(np.uint8)
    return True


def _eval_node(node: ET.Element, root: ET.Element, px: float, py: float, st: _GearEvalState) -> bool:
    tag = node.tag.split("}")[-1]
    name = node.get(_NAME, tag)
    if tag == "StoryboardController":
        return True
    if tag == "VisualStateManager.VisualStateGroups":
        return not any(
            e.tag not in {_UI + "VisualState", _UI + "VisualStateGroup"} or e.attrib.keys() - {_NAME}
            for e in node.iter()
            if e is not node
        )
    if tag == "Path":
        return _is_empty_path(node, name, st)
    if tag == "Canvas":
        return _eval_canvas(node, root, px, py, name, st)
    is_ag = st.is_analog_target(name)
    vis = node.get("Visibility", "Visible")
    op = float(node.get("Opacity", 1))
    if not (math.isfinite(op) and 0 <= op <= 1):
        return False
    if is_ag:
        assert st.analog_gear is not None and st.analog_t is not None
        vis = st.analog_gear.eval_visibility(name, st.analog_t, vis)
        op = st.analog_gear.eval_double(name, "op", st.analog_t, op)
        if not (math.isfinite(op) and 0 <= op <= 1):
            return False
        if vis != "Visible" or op == 0.0:
            if not _rect_or_image_outside(node, tag, px, py, name, st):
                st.analog_hits += 1
            return True
    else:
        if vis != "Visible":
            return _subtree_outside_crop(node, px, py, st)
        if op == 0.0 and name not in st.controlled_targets:
            return True
    if tag == "Rectangle":
        return _eval_rect(node, px, py, name, op, st)
    if tag == "Image":
        return _eval_image(node, px, py, name, op, st)
    if tag == "FastTextBlock":
        return _eval_text(node, px, py, name, op, st)
    return False


def _eval_canvas_bg(node: ET.Element, root: ET.Element, px: float, py: float, cx: float, cy: float, st) -> bool:
    bg = node.get("Background", "Transparent")
    if bg in {"Transparent", "#00000000"}:
        return True
    col = _xaml_colour(bg)
    if col is None:
        return False
    ox, oy, x_end, y_end = st.crop_s
    if node is root:
        st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
        return True
    cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not (math.isfinite(cw) and math.isfinite(ch)):
        return False
    nx0, ny0, nx1, ny1 = st.box_n
    if px + cx < nx1 and px + cx + cw > nx0 and py + cy < ny1 and py + cy + ch > ny0:
        if px + cx <= nx0 and px + cx + cw >= nx1 and py + cy <= ny0 and py + cy + ch >= ny1:
            st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
            return True
        return False
    return True


def _eval_canvas(node: ET.Element, root: ET.Element, px: float, py: float, name: str, st: _GearEvalState) -> bool:
    op = float(node.get("Opacity", 1))
    if not (math.isfinite(op) and 0 <= op <= 1):
        return False
    vis = node.get("Visibility", "Visible")
    if st.is_analog_target(name):
        assert st.analog_gear is not None and st.analog_t is not None
        if set(st.analog_gear.tracks[name]) - {"vis"} or op != 1.0:
            return False
        vis = st.analog_gear.eval_visibility(name, st.analog_t, vis)
        if vis != "Visible":
            if not _subtree_outside_crop(node, px, py, st):
                st.analog_hits += 1
            return True
        st.analog_hits += 1
    else:
        if op == 0.0 and name not in st.controlled_targets:
            return True
        if name in st.all_targets or vis != "Visible" or op != 1.0:
            return name not in st.geom_targets and _subtree_outside_crop(node, px, py, st)
    if node.get("ClipToBounds", "False") == "True" or node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    if any("." in c.tag.split("}")[-1] and not c.tag.endswith("VisualStateGroups") for c in node):
        return False
    cx, cy = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    if not (math.isfinite(cx) and math.isfinite(cy)) or not _eval_canvas_bg(node, root, px, py, cx, cy, st):
        return False
    return all(_eval_node(child, root, px + cx, py + cy, st) for child in _sort_children_zindex(node))


def _gear_island(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    xy: np.ndarray,
    triangles: np.ndarray,
):
    """One isolated verified-font live gear island rendered for R,1-6, fitting 7 BC3-isolated cells."""
    try:
        return _gear_island_inner(page, resolve, fonts, all_fonts, xy, triangles)
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _gear_candidate_scales(h_nat: float) -> list[float]:
    scales = [1.0, 0.5]
    if h_nat * 0.5 > _GEAR_MAX_CELL_PX:
        scales.append(_GEAR_MAX_CELL_PX / h_nat)
    return scales


def _gear_crop_and_cells(
    lo_n: np.ndarray, hi_n: np.ndarray, scale: float
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int], int, list[tuple[int, int, int]]] | None:
    xmin_s, ymin_s = float(lo_n[0] * scale), float(lo_n[1] * scale)
    xmax_s, ymax_s = float(hi_n[0] * scale), float(hi_n[1] * scale)
    ox, oy = math.floor(xmin_s - 1.0), math.floor(ymin_s - 1.0)
    x_end, y_end = math.ceil(xmax_s + 1.0), math.ceil(ymax_s + 1.0)
    tw = x_end - ox
    col_w = ((tw + 3) // 4) * 4
    if ox < 0 or oy < 0 or x_end > math.ceil(_PAGE[0] * scale) or y_end > math.ceil(_PAGE[1] * scale) or col_w > _SIZE:
        return None
    cells = _gear_cells_layout(ymin_s, ymax_s, oy)
    if cells is None:
        return None
    box_n = (
        max(0, math.floor(ox / scale)),
        max(0, math.floor(oy / scale)),
        min(_PAGE[0], math.ceil(x_end / scale)),
        min(_PAGE[1], math.ceil(y_end / scale)),
    )
    return (ox, oy, x_end, y_end), box_n, col_w, cells


def _gear_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    xy: np.ndarray,
    triangles: np.ndarray,
):
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    styles, all_targets, controlled_targets, geom_targets, anim_map = _page_context(page)
    for scale in _gear_candidate_scales(float(hi_n[1] - lo_n[1])):
        geom = _gear_crop_and_cells(lo_n, hi_n, scale)
        if geom is None:
            continue
        crop_s, box_n, col_w, cells = geom
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        probe = _GearEvalState(
            crop_s,
            box_n,
            scale,
            fonts,
            all_fonts,
            styles,
            all_targets,
            controlled_targets,
            geom_targets,
            anim_map,
            resolve,
            "1",
        )
        if not _eval_node(root, root, 0.0, 0.0, probe) or probe.rgb is None or len(probe.gear_blocks) != 1:
            continue
        font, left, top, w, sz, align, sx = probe.gear_blocks[0]
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        if not _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale):
            continue
        tiles = []
        for ch in _GEAR_CHARS:
            st = _GearEvalState(
                crop_s,
                box_n,
                scale,
                fonts,
                all_fonts,
                styles,
                all_targets,
                controlled_targets,
                geom_targets,
                anim_map,
                resolve,
                ch,
            )
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None:
                tiles = []
                break
            tiles.append(st.rgb)
        if len(tiles) == len(_GEAR_CHARS):
            return font.family, scale, (ox, oy, col_w), cells, tiles
    return None


def _analog_gear_island(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    analog_gear: _AnalogGearPlan,
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    max_scale: float = 1.0,
):
    """One live AnalogGear storyboard island rendered across DSF's 7 GEAR states (-1, 1..6)."""
    try:
        return _analog_gear_island_inner(
            page, resolve, fonts, all_fonts, analog_gear, xy, triangles, max_scale=max_scale
        )
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _analog_gear_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    analog_gear: _AnalogGearPlan,
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    max_scale: float = 1.0,
):
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    styles, all_targets, controlled_targets, geom_targets, anim_map = _page_context(page)
    for scale in (s for s in _gear_candidate_scales(float(hi_n[1] - lo_n[1])) if s <= max_scale):
        geom = _gear_crop_and_cells(lo_n, hi_n, scale)
        if geom is None:
            continue
        crop_s, box_n, col_w, cells = geom
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        tiles: list[np.ndarray] = []
        total_hits = 0
        for g in _GEAR_VALUES:
            st = _GearEvalState(
                crop_s,
                box_n,
                scale,
                fonts,
                all_fonts,
                styles,
                all_targets,
                controlled_targets,
                geom_targets,
                anim_map,
                resolve,
                "",
                analog_gear=analog_gear,
                analog_t=analog_gear.seek_pct(g),
            )
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None or st.gear_blocks or st.speed_blocks:
                tiles = []
                break
            total_hits += st.analog_hits
            tiles.append(st.rgb)
        if len(tiles) != len(_GEAR_VALUES) or total_hits == 0:
            continue
        if len({t.tobytes() for t in tiles}) < 2:
            continue
        stack = np.stack(tiles, axis=0)
        diff_mask = np.any(stack != stack[0], axis=(0, 3))
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        if not np.any(diff_mask & tri_mask):
            continue
        return "AnalogGear", scale, (ox, oy, col_w), cells, tiles
    return None


def _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale) -> bool:
    x0, y0, x1, y1 = crop_s
    for ch in _GEAR_CHARS:
        cx, cy, _, _, _ = _vfont_glyph_xy(font, ch, left=left, top=top, width=w, size=sz, align=align, scale_x=sx)
        sx_pts, sy_pts = cx * scale, cy * scale
        if sx_pts.min() < x0 or sx_pts.max() > x1 or sy_pts.min() < y0 or sy_pts.max() > y1:
            return False
        cov = _vfont_coverage(
            font, ch, crop_s, left=left, top=top, width=w, size=sz, align=align, scale_x=sx, opacity=1.0, scale=scale
        )
        lit = cov > 0.5
        if not lit.any() or not tri_mask[lit].all():
            return False
    return True


def _page_use_mph(page: ET.Element) -> bool | None:
    """Read FH4's `<local:DigitalGaugeConfig UseMPH="True|False"/>` (case-insensitive XAML bool)."""
    cfgs = list(page.iter(f"{_LOCAL}DigitalGaugeConfig"))
    if len(cfgs) != 1:
        return None
    raw = cfgs[0].get("UseMPH")
    if raw is None:
        return None
    low = raw.strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return None


def _speed_cells_layout(ymin_s: float, ymax_s: float, oy: int) -> tuple[int, list[tuple[int, int, int]]] | None:
    """Find shift_v in (0, 1, 2) giving 11 pairwise-disjoint 4x4 BC3 block rows at DIGIT_PITCH = 23/256."""
    for shift_v in (2, 1, 0):
        used: set[int] = set()
        cells: list[tuple[int, int, int]] = []
        ok = True
        for i in range(len(_SPEED_CHARS)):
            dv = float(np.float32(i) * _DIGIT_STEP) * _SIZE
            row_i = round(dv) + shift_v
            lo = (ymin_s - oy) + shift_v + dv - 1.0
            hi = (ymax_s - oy) + shift_v + dv + 1.0
            b0 = math.floor(lo) // 4
            b1 = (math.ceil(hi) + 3) // 4
            if b0 < 0 or b1 > _SIZE // 4:
                ok = False
                break
            blocks = set(range(b0, b1))
            if used & blocks:
                ok = False
                break
            used |= blocks
            cells.append((row_i, b0 * 4, b1 * 4))
        if ok:
            return shift_v, cells
    return None


def _clip_poly_halfplane(poly: np.ndarray, a: float, b: float, c: float) -> np.ndarray:
    """Clip convex polygon (N, D) with xy in columns 0..1 to half-plane a*x + b*y <= c."""
    n = len(poly)
    if n < 3:
        return poly[:0]
    vals = a * poly[:, 0] + b * poly[:, 1] - c
    if np.all(vals <= 0.0):
        return poly
    if np.all(vals >= 0.0):
        return poly[:0]
    out: list[np.ndarray] = []
    for i in range(n):
        j = (i + 1) % n
        vi, vj = float(vals[i]), float(vals[j])
        in_i, in_j = vi <= 0.0, vj <= 0.0
        if in_i:
            out.append(poly[i])
        if in_i != in_j and vi != 0.0 and vj != 0.0:
            t = min(1.0, max(0.0, vi / (vi - vj)))
            out.append(poly[i] + t * (poly[j] - poly[i]))
    return np.asarray(out, dtype=float) if len(out) >= 3 else poly[:0]


def _clip_poly_cell(
    poly: np.ndarray,
    y_lo: float | None,
    y_hi: float | None,
    s_slope: float,
    s_lo: float | None,
    s_hi: float | None,
) -> np.ndarray:
    cur = poly
    if y_lo is not None and len(cur) >= 3:
        cur = _clip_poly_halfplane(cur, 0.0, -1.0, -y_lo)
    if y_hi is not None and len(cur) >= 3:
        cur = _clip_poly_halfplane(cur, 0.0, 1.0, y_hi)
    if s_lo is not None and len(cur) >= 3:
        cur = _clip_poly_halfplane(cur, -1.0, -s_slope, -s_lo)
    if s_hi is not None and len(cur) >= 3:
        cur = _clip_poly_halfplane(cur, 1.0, s_slope, s_hi)
    return cur


def _poly_area_2d(poly: np.ndarray) -> float:
    if len(poly) < 3:
        return 0.0
    x, y = poly[:, 0], poly[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _consistent_uv_winding(xy: np.ndarray, triangles: np.ndarray) -> bool:
    """Require all non-degenerate island UV triangles to share the same 2D orientation (no UV folds)."""
    pts = xy[triangles]
    a, b, c = pts[:, 0], pts[:, 1], pts[:, 2]
    cross = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    nz = cross[np.abs(cross) > 1e-6]
    return bool(len(nz) and (np.all(nz > 0) or np.all(nz < 0)))


def _slots_covered_by_triangles(
    pts_2d: np.ndarray, y_top: float, y_bot: float, s_slope: float, s_edges: tuple[float, float, float, float]
) -> bool:
    """Verify exact 2D triangle-union containment of all 3 digit parallelograms."""
    s2, s1, s0, s_hi = s_edges
    h = y_bot - y_top
    if h <= 0:
        return False
    slot_bounds = [(s0, s_hi), (s1, s0), (s2, s1)]
    for slo, shi in slot_bounds:
        expected = (shi - slo) * h
        if expected <= 0:
            return False
        covered = 0.0
        for tri in pts_2d:
            clipped = _clip_poly_cell(tri, y_top, y_bot, s_slope, slo, shi)
            if len(clipped) >= 3:
                covered += _poly_area_2d(clipped)
        if abs(covered - expected) > 1e-4 * expected:
            return False
    return True


def _speed_slot_glyphs_fit(
    font: _Font,
    tri_mask: np.ndarray,
    crop_s: tuple[int, int, int, int],
    *,
    left: float,
    top: float,
    width: float,
    size: float,
    scale_x: float,
    pen: float,
    scale: float,
    y_top: float,
    y_bot: float,
    s_slope: float,
    s_lo: float,
    s_hi: float,
) -> bool:
    x0, y0, x1, y1 = crop_s
    for ch in _DIGITS:
        cx, cy, _, _, _ = _vfont_glyph_xy(
            font, ch, left=left, top=top, width=width, size=size, align="Right", scale_x=scale_x, pen=pen
        )
        sx_pts, sy_pts = cx * scale, cy * scale
        if sx_pts.min() < x0 or sx_pts.max() > x1 or sy_pts.min() < y0 or sy_pts.max() > y1:
            return False
        cov = _vfont_coverage(
            font,
            ch,
            crop_s,
            left=left,
            top=top,
            width=width,
            size=size,
            align="Right",
            scale_x=scale_x,
            opacity=1.0,
            scale=scale,
            pen=pen,
        )
        lit = cov > 0.5
        if not lit.any():
            return False
        yy, xx = np.nonzero(lit)
        if not tri_mask[yy, xx].all():
            return False
        px = (xx + x0 + 0.5) / scale
        py = (yy + y0 + 0.5) / scale
        ps = px + s_slope * py
        if (py < y_top).any() or (py > y_bot).any() or (ps < s_lo).any() or (ps > s_hi).any():
            return False
    return True


def _valid_dsf_gearbox(vo3d_data: bytes | None) -> bool:
    """Confirm DSF's gearbox count stays inside 1..6 forward gears with reverse < 0.

    Gear 7 would add float32(7) * float32(1/7) == 1.0 to V, wrapping onto R.
    Note: at Panel.bind time (cockpit/interior.py), `vo3d_data` is the host's VO3D
    before handling.apply runs later in port_car.
    """
    if vo3d_data is None:
        return True
    from dsfforza.build import handling

    try:
        vo3d = handling.VO3D.parse(vo3d_data)
    except (ValueError, struct.error):
        return False
    count = vo3d.get(282)
    rev = vo3d.get(275)
    if count is None or rev is None or not math.isfinite(count) or not count.is_integer():
        return False
    n = int(count)
    if not (1 <= n <= handling.MAX_GEARS) or not (math.isfinite(rev) and rev < 0):
        return False
    return all((r := vo3d.get(276 + i)) is not None and math.isfinite(r) and r > 0 for i in range(n))


@dataclass
class _StaticIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    uv: np.ndarray
    pixels: np.ndarray
    image: str | None


@dataclass
class _GearIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    uv: np.ndarray  # normalized into its 512x512 column
    col_x: int
    col_w: int
    scale: float
    cells: list[tuple[int, int, int]]
    tiles: list[np.ndarray]
    font: str = "DG2_LCD"


@dataclass
class _SpeedSlotColumn:
    ox: int
    oy: int
    col_w: int
    shift_v: int
    cells: list[tuple[int, int, int]]
    tiles: list[np.ndarray]  # 11 RGB tiles: blank, 0..9
    col_x: int = 0


@dataclass
class _SpeedIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    orig_xy: np.ndarray  # Canvas (x, y) matching sorted unique vertices of isl.subsection.indices[selected]
    use_mph: bool
    font: str
    slant_em: float
    comp_scale: float
    comp_ox: int
    comp_oy: int
    comp_pixels: np.ndarray
    comp_dst_x: int
    comp_dst_y: int
    digit_scale: float
    y_top: float
    y_bot: float
    s_slope: float
    s_edges: tuple[float, float, float, float]  # (s_2_lo, s_1_lo, s_0_lo, s_0_hi)
    columns: tuple[_SpeedSlotColumn, _SpeedSlotColumn, _SpeedSlotColumn]  # units, tens, hundreds


def _blit_strip_column(
    rgba: np.ndarray, col_x: int, col_w: int, cells: list[tuple[int, int, int]], tiles: list[np.ndarray]
) -> None:
    """Blit strip tiles into [col_x, col_x + col_w), clamped strictly inside each cell's [b0, b1) BC3 rows."""
    for (row_i, b0, b1), tile in zip(cells, tiles, strict=True):
        th, tw = tile.shape[:2]
        padded = np.empty((th, col_w, 3), np.uint8)
        padded[:, :tw] = tile
        if tw < col_w:
            padded[:, tw:] = tile[:, -1:]
        dst0, dst1 = max(row_i, b0), min(row_i + th, b1)
        if dst0 < dst1:
            rgba[dst0:dst1, col_x : col_x + col_w, :3] = padded[dst0 - row_i : dst1 - row_i]
        if b0 < dst0:
            rgba[b0:dst0, col_x : col_x + col_w, :3] = padded[0:1]
        if dst1 < b1:
            rgba[dst1:b1, col_x : col_x + col_w, :3] = padded[-1:]


def _blit_gear_column(rgba: np.ndarray, gear: _GearIsland) -> None:
    """Blit 7 gear tiles into [col_x, col_x + col_w), clamped strictly inside each cell's [b0, b1) BC3 rows."""
    _blit_strip_column(rgba, gear.col_x, gear.col_w, gear.cells, gear.tiles)


def _render_speed_slot_column(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts_2d: np.ndarray,
    block: tuple[_Font, float, float, float, float, float],
    slot_idx: int,
    *,
    digit_scale: float,
    y_top: float,
    y_bot: float,
    s_slope: float,
    s_lo: float,
    s_hi: float,
) -> _SpeedSlotColumn | None:
    styles, all_targets, ctrl_targets, geom_targets, anim_map = page_ctx
    font, left, top, w, sz, sx = block
    x_corners = [s_lo - s_slope * y_top, s_hi - s_slope * y_top, s_lo - s_slope * y_bot, s_hi - s_slope * y_bot]
    xmin_s, xmax_s = min(x_corners) * digit_scale, max(x_corners) * digit_scale
    ymin_s, ymax_s = y_top * digit_scale, y_bot * digit_scale
    ox, oy = math.floor(xmin_s - 1.0), math.floor(ymin_s - 1.0)
    x_end, y_end = math.ceil(xmax_s + 1.0), math.ceil(ymax_s + 1.0)
    tw, th = x_end - ox, y_end - oy
    col_w = ((tw + 3) // 4) * 4
    if ox < 0 or oy < 0 or x_end > math.ceil(_PAGE[0] * digit_scale) or y_end > math.ceil(_PAGE[1] * digit_scale):
        return None
    if col_w <= 0 or col_w > _SIZE:
        return None
    layout = _speed_cells_layout(ymin_s, ymax_s, oy)
    if layout is None:
        return None
    shift_v, cells = layout
    box_n = (
        max(0, math.floor(ox / digit_scale)),
        max(0, math.floor(oy / digit_scale)),
        min(_PAGE[0], math.ceil(x_end / digit_scale)),
        min(_PAGE[1], math.ceil(y_end / digit_scale)),
    )
    crop_s = (ox, oy, x_end, y_end)
    tri_mask = _mask(pts_2d * digit_scale - (ox, oy), tw, th)
    step = sz * font.glyphs["0"].advance
    pen = round(w - step) - slot_idx * step
    if not _speed_slot_glyphs_fit(
        font,
        tri_mask,
        crop_s,
        left=left,
        top=top,
        width=w,
        size=sz,
        scale_x=sx,
        pen=pen,
        scale=digit_scale,
        y_top=y_top,
        y_bot=y_bot,
        s_slope=s_slope,
        s_lo=s_lo,
        s_hi=s_hi,
    ):
        return None
    # Driver.exe FUN_00891670 (0x008917A1..0x008918E0) sets offset_add = 23/256 only after the
    # first nonzero digit, so at 0 mph it writes 0.0f for all places including units (comp=0),
    # while 10/20/... writes 1*23/256 (cell 1) and mod_dash.cpp writes 1*23/256 at 0 km/h.
    # Putting '0' in cell 0 of the units column (slot_idx == 0, matching vanilla MP4-12C's
    # 0,0,1..9 strip) shows "  0" at rest while keeping cell 0 blank on tens and hundreds.
    chars = ("0", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9") if slot_idx == 0 else _SPEED_CHARS
    tiles: list[np.ndarray] = []
    for ch in chars:
        st = _GearEvalState(
            crop_s,
            box_n,
            digit_scale,
            fonts,
            all_fonts,
            styles,
            all_targets,
            ctrl_targets,
            geom_targets,
            anim_map,
            resolve,
            "",
            speed_slot=slot_idx,
            speed_char=ch,
        )
        if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None or len(st.speed_blocks) != 1:
            return None
        if digit_scale not in (1.0, 0.5) and st.used_image:
            return None
        tiles.append(st.rgb)
    return _SpeedSlotColumn(ox, oy, col_w, shift_v, cells, tiles)


def _pack_speed_comp(comp_w: int, comp_h: int, right_x: int, static: _StaticIsland | None) -> tuple[int, int] | None:
    if right_x < 0:
        return None
    if static is None:
        return (0, 0) if comp_w <= right_x and comp_h <= _SIZE else None
    sh, sw = static.pixels.shape[:2]
    if sw > right_x:
        return None
    if comp_w <= right_x and sh + comp_h <= _SIZE:
        return (0, sh)
    if sw + comp_w <= right_x and comp_h <= _SIZE:
        return (sw, 0)
    return None


def _speed_island(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    section: str,
    sub: carbin.SubSection,
    selected: np.ndarray,
    static_hit: _StaticIsland | None,
    right_limit: int,
) -> _SpeedIsland | None:
    """One verified right-aligned monospace `{Binding Speed}` island, packed alongside static/gear."""
    try:
        return _speed_island_inner(
            page,
            resolve,
            fonts,
            all_fonts,
            xy,
            triangles,
            section=section,
            sub=sub,
            selected=selected,
            static_hit=static_hit,
            right_limit=right_limit,
        )
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _try_speed_digit_scale(
    root: ET.Element,
    page_ctx: tuple,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    pts: np.ndarray,
    block: tuple[_Font, float, float, float, float, float],
    metrics: _SpeedFontMetrics,
    *,
    digit_scale: float,
    comp_w: int,
    comp_h: int,
    right_limit: int,
    static_hit: _StaticIsland | None,
) -> (
    tuple[float, float, float, tuple[float, float, float, float], tuple[_SpeedSlotColumn, ...], tuple[int, int]] | None
):
    font, left, top, w, sz, sx = block
    baseline = top + sz * font.ascent
    s_slope = sx * metrics.slant_em
    step_local = sz * metrics.advance
    pen_0 = round(w - step_local)
    centre = w / 2.0
    s_orig_0 = left + centre + sx * (pen_0 - centre) + s_slope * baseline
    s_slot_w = sx * step_local
    s_0_lo = s_orig_0 + sx * sz * (metrics.u_min - metrics.gap_em / 2.0)
    s_0_hi = s_orig_0 + sx * sz * (metrics.u_max + metrics.gap_em / 2.0)
    s_edges = (s_0_lo - 2.0 * s_slot_w, s_0_lo - s_slot_w, s_0_lo, s_0_hi)
    y_top = (baseline - sz * metrics.y_max) - 1.0 / digit_scale
    y_bot = (baseline - sz * metrics.y_min) + 1.0 / digit_scale
    if not _slots_covered_by_triangles(pts, y_top, y_bot, s_slope, s_edges):
        return None
    slot_bounds = [(s_edges[2], s_edges[3]), (s_edges[1], s_edges[2]), (s_edges[0], s_edges[1])]
    cols: list[_SpeedSlotColumn] = []
    for k, (slo, shi) in enumerate(slot_bounds):
        col = _render_speed_slot_column(
            root,
            page_ctx,
            resolve,
            fonts,
            all_fonts,
            pts,
            block,
            k,
            digit_scale=digit_scale,
            y_top=y_top,
            y_bot=y_bot,
            s_slope=s_slope,
            s_lo=slo,
            s_hi=shi,
        )
        if col is None:
            return None
        cols.append(col)
    total_col_w = sum(c.col_w for c in cols)
    comp_dst = _pack_speed_comp(comp_w, comp_h, right_limit - total_col_w, static_hit)
    if comp_dst is None:
        return None
    cur_x = right_limit
    for col in cols:
        cur_x -= col.col_w
        col.col_x = cur_x
    return y_top, y_bot, s_slope, s_edges, (cols[0], cols[1], cols[2]), comp_dst


def _speed_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    section: str,
    sub: carbin.SubSection,
    selected: np.ndarray,
    static_hit: _StaticIsland | None,
    right_limit: int,
) -> _SpeedIsland | None:
    use_mph = _page_use_mph(page)
    if use_mph is None or not _consistent_uv_winding(xy, triangles):
        return None
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    page_ctx = _page_context(page)
    styles, all_targets, ctrl_targets, geom_targets, anim_map = page_ctx

    for comp_scale in (1.0, 0.5):
        ox = (math.floor(float(lo_n[0] * comp_scale) - 1.0) // 4) * 4
        oy = (math.floor(float(lo_n[1] * comp_scale) - 1.0) // 4) * 4
        x_end = ((math.ceil(float(hi_n[0] * comp_scale) + 1.0) + 3) // 4) * 4
        y_end = ((math.ceil(float(hi_n[1] * comp_scale) + 1.0) + 3) // 4) * 4
        if ox < 0 or oy < 0 or x_end > int(_PAGE[0] * comp_scale) or y_end > int(_PAGE[1] * comp_scale):
            continue
        comp_w, comp_h = x_end - ox, y_end - oy
        if comp_w <= 0 or comp_h <= 0 or comp_w > right_limit or comp_h > _SIZE:
            continue
        box_n = (int(ox / comp_scale), int(oy / comp_scale), int(x_end / comp_scale), int(y_end / comp_scale))
        crop_s = (ox, oy, x_end, y_end)
        probe = _GearEvalState(
            crop_s,
            box_n,
            comp_scale,
            fonts,
            all_fonts,
            styles,
            all_targets,
            ctrl_targets,
            geom_targets,
            anim_map,
            resolve,
            "",
            speed_slot=-1,
        )
        if not _eval_node(root, root, 0.0, 0.0, probe) or probe.rgb is None or len(probe.speed_blocks) != 1:
            continue
        block = probe.speed_blocks[0]
        font, _, _, _, sz, _ = block
        metrics = _speed_font_metrics(font)
        if metrics is None:
            continue
        h_ink_nat = sz * (metrics.y_max - metrics.y_min)
        cand_scales = [1.0, 0.5]
        # When 0.5x ink height exceeds the 39-texel guaranteed phase-independent interior of
        # the 42-texel BC3-disjoint cell (42 - 1 integer row phase - 2 +/-1 texel padding),
        # evaluate the exact analytical vector scale (39.0 / h_ink_nat) if no raster Image overlaps.
        if h_ink_nat * 0.5 > 39.0:
            cand_scales.append(39.0 / h_ink_nat)
        for digit_scale in cand_scales:
            built = _try_speed_digit_scale(
                root,
                page_ctx,
                resolve,
                fonts,
                all_fonts,
                pts,
                block,
                metrics,
                digit_scale=digit_scale,
                comp_w=comp_w,
                comp_h=comp_h,
                right_limit=right_limit,
                static_hit=static_hit,
            )
            if built is None:
                continue
            y_top, y_bot, s_slope, s_edges, cols, comp_dst = built
            used = np.unique(triangles)
            return _SpeedIsland(
                section=section,
                subsection=sub,
                selected=selected,
                orig_xy=xy[used],
                use_mph=use_mph,
                font=font.family,
                slant_em=metrics.slant_em,
                comp_scale=comp_scale,
                comp_ox=ox,
                comp_oy=oy,
                comp_pixels=probe.rgb,
                comp_dst_x=comp_dst[0],
                comp_dst_y=comp_dst[1],
                digit_scale=digit_scale,
                y_top=y_top,
                y_bot=y_bot,
                s_slope=s_slope,
                s_edges=s_edges,
                columns=cols,
            )
    return None


def _is_planar_3d(pts3: np.ndarray) -> bool:
    if len(pts3) < 3:
        return False
    c = pts3 - pts3.mean(axis=0)
    _, sv, vh = np.linalg.svd(c, full_matrices=False)
    if sv[1] <= 1e-6:
        return False
    return float(np.abs(c @ vh[-1]).max()) <= _PLANAR_MAX_DEV_M


def _emit_sliced_quad(
    polys: list[np.ndarray],
    slot: tuple[int, int],
    uv_scale: float,
    uv_ox: int,
    uv_oy: int,
    dst_x: int,
    dst_y: int,
) -> tuple[digital_dash.Quad | None, int]:
    corners: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    tris: list[list[int]] = []
    for poly in polys:
        if len(poly) < 3 or _poly_area_2d(poly) <= 1e-9:
            continue
        base = len(corners)
        for v in poly:
            corners.append((float(v[2]), float(v[3]), float(v[4])))
            uvs.append(
                (
                    (float(v[0]) * uv_scale - uv_ox + dst_x) / _SIZE,
                    (float(v[1]) * uv_scale - uv_oy + dst_y) / _SIZE,
                )
            )
        for j in range(1, len(poly) - 1):
            tris.append([base, base + j, base + j + 1])
    if not tris:
        return None, 0
    return digital_dash.Quad(corners, uvs, slot, tris, single_sided=True), len(tris)


def _slice_tris_into_grid(
    section: carbin.Section, isl: _SpeedIsland, orig_verts: np.ndarray, chosen: np.ndarray
) -> tuple[list[np.ndarray], list[list[np.ndarray]], list[float]]:
    y_bands = ((None, isl.y_top), (isl.y_top, isl.y_bot), (isl.y_bot, None))
    s2, s1, s0, s_hi = isl.s_edges
    s_bands = ((None, s2), (s2, s1), (s1, s0), (s0, s_hi), (s_hi, None))
    comp_polys: list[np.ndarray] = []
    digit_polys: list[list[np.ndarray]] = [[], [], []]
    digit_areas = [0.0, 0.0, 0.0]

    for tri in chosen:
        v_idx = np.searchsorted(orig_verts, tri)
        xy_tri = isl.orig_xy[v_idx]
        p3_tri = np.asarray([section.lod0_vertices[int(vi)].position for vi in tri], dtype=float)
        poly5 = np.hstack((xy_tri, p3_tri))
        for iy, (ylo, yhi) in enumerate(y_bands):
            y_clipped = _clip_poly_cell(poly5, ylo, yhi, isl.s_slope, None, None)
            if len(y_clipped) < 3:
                continue
            for is_idx, (slo, shi) in enumerate(s_bands):
                cell_poly = _clip_poly_cell(y_clipped, None, None, isl.s_slope, slo, shi)
                if len(cell_poly) < 3:
                    continue
                if iy == 1 and is_idx in (1, 2, 3):
                    slot_k = 3 - is_idx  # is_idx 3->0 (units), 2->1 (tens), 1->2 (hundreds)
                    digit_polys[slot_k].append(cell_poly)
                    digit_areas[slot_k] += _poly_area_2d(cell_poly)
                else:
                    comp_polys.append(cell_poly)
    return comp_polys, digit_polys, digit_areas


def _slice_speed_island(
    section: carbin.Section, isl: _SpeedIsland, visible_tris: np.ndarray | None = None
) -> tuple[list[digital_dash.Quad], int] | None:
    """Verify strict 3D planarity and slice visible island triangles into zero-T-junction complement + 3 digit quads."""
    orig_indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
    orig_verts = np.unique(orig_indices[isl.selected])
    if visible_tris is None:
        chosen = orig_indices[isl.selected]
    else:
        keep = np.isin(visible_tris[:, 0], orig_verts)
        if not keep.any():
            return None
        chosen = visible_tris[keep]
    used_verts = np.unique(chosen)
    pos3_all = np.asarray([section.lod0_vertices[i].position for i in used_verts], dtype=float)
    if not _is_planar_3d(pos3_all):
        return None

    comp_polys, digit_polys, digit_areas = _slice_tris_into_grid(section, isl, orig_verts, chosen)
    s2, s1, s0, s_hi = isl.s_edges
    h = isl.y_bot - isl.y_top
    expected = [(s_hi - s0) * h, (s0 - s1) * h, (s1 - s2) * h]
    if visible_tris is None:
        if any(abs(a - e) > 1e-4 * e for a, e in zip(digit_areas, expected, strict=True)):
            return None
    elif any(a > e * (1.0 + 1e-4) for a, e in zip(digit_areas, expected, strict=True)):
        return None

    quads: list[digital_dash.Quad] = []
    total_tris = 0
    comp_q, comp_n = _emit_sliced_quad(
        comp_polys,
        digital_dash.STATIC,
        isl.comp_scale,
        isl.comp_ox,
        isl.comp_oy,
        isl.comp_dst_x,
        isl.comp_dst_y,
    )
    if comp_q is not None:
        quads.append(comp_q)
        total_tris += comp_n
    slots = digital_dash.SPEED_DIGITS if isl.use_mph else digital_dash.KMH_DIGITS
    for k in range(_SPEED_SLOTS):
        col = isl.columns[k]
        dq, dn = _emit_sliced_quad(digit_polys[k], slots[k], isl.digit_scale, col.ox, col.oy, col.col_x, col.shift_v)
        if dq is None:
            if visible_tris is None:
                return None
            continue
        quads.append(dq)
        total_tris += dn
    if not quads:
        return None
    return quads, total_tris


def _bind_speed(
    sections: list, speed: _SpeedIsland, rgba: np.ndarray, quads: list, removed: dict[tuple[int, int], np.ndarray]
) -> int:
    found = _locate_island(sections, speed)
    if found is None:
        return 0
    si, ui = found
    section = sections[si]
    sub = section.subsections[ui]
    indices = np.asarray(speed.subsection.indices).reshape(-1, 3)
    vertices = np.unique(indices[speed.selected])
    visible = np.asarray(sub.indices).reshape(-1, 3)
    keep = np.isin(visible[:, 0], vertices)
    if not keep.any():
        return 0
    sliced = _slice_speed_island(section, speed, visible)
    if sliced is None:
        return 0
    s_quads, s_tris = sliced
    prev = removed.get((si, ui))
    removed[si, ui] = keep if prev is None else (prev | keep)
    quads.extend(s_quads)
    ch, cw = speed.comp_pixels.shape[:2]
    dx, dy = speed.comp_dst_x, speed.comp_dst_y
    rgba[dy : dy + ch, dx : dx + cw, :3] = speed.comp_pixels
    for col in speed.columns:
        _blit_strip_column(rgba, col.col_x, col.col_w, col.cells, col.tiles)
    return s_tris


@dataclass
class Panel:
    static: _StaticIsland | None = None
    gears: tuple[_GearIsland, ...] = ()
    speed: _SpeedIsland | None = None

    @property
    def gear(self) -> _GearIsland | None:
        return self.gears[0] if self.gears else None

    @property
    def image(self) -> str | None:
        return self.static.image if self.static is not None else None

    def provides(self, static_sections: dict[str, carbin.Section]) -> tuple[str, ...]:
        """Return live gauge readouts this panel provides (checked before VO3D p605 patching)."""
        if self.speed is None:
            return ()
        section = static_sections.get(self.speed.section)
        if section is None:
            return ()
        if not any(getattr(sub, "_source_sub", sub) is self.speed.subsection for sub in section.subsections):
            return ()
        return ("speed",) if _slice_speed_island(section, self.speed) is not None else ()

    def bind(self, fit, sections, *, vo3d_data: bytes | None = None):
        """Move only surviving faces of verified islands to the digital draw."""
        active_gears = self.gears if (self.gears and _valid_dsf_gearbox(vo3d_data)) else ()
        islands: list[_StaticIsland | _GearIsland] = [
            *([self.static] if self.static is not None else []),
            *active_gears,
        ]
        if not islands and self.speed is None:
            return fit
        rgba = np.full((_SIZE, _SIZE, 4), 255, np.uint8)
        quads = []
        removed: dict[tuple[int, int], np.ndarray] = {}
        static_tris = 0
        gear_tris = 0
        bound_gears: list[tuple[_GearIsland, int]] = []
        for isl in islands:
            found = _locate_island(sections, isl)
            if found is None:
                continue
            si, ui = found
            section = sections[si]
            sub = section.subsections[ui]
            indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
            vertices = np.unique(indices[isl.selected])
            visible = np.asarray(sub.indices).reshape(-1, 3)
            keep = np.isin(visible[:, 0], vertices)
            if not keep.any():
                continue
            prev = removed.get((si, ui))
            removed[si, ui] = keep if prev is None else (prev | keep)
            chosen = visible[keep]
            used, local = np.unique(chosen, return_inverse=True)
            corners = [section.lod0_vertices[i].position for i in used]
            slot = digital_dash.STATIC if isinstance(isl, _StaticIsland) else digital_dash.GEAR
            quads.append(
                digital_dash.Quad(
                    corners,
                    isl.uv[np.searchsorted(vertices, used)],
                    slot,
                    local.reshape(-1, 3).tolist(),
                    single_sided=True,
                )
            )
            if isinstance(isl, _StaticIsland):
                h, w = isl.pixels.shape[:2]
                rgba[:h, :w, :3] = isl.pixels
                static_tris += len(chosen)
            else:
                _blit_gear_column(rgba, isl)
                gear_tris += len(chosen)
                bound_gears.append((isl, len(chosen)))
        speed_tris = _bind_speed(sections, self.speed, rgba, quads, removed) if self.speed is not None else 0
        if not quads:
            return fit
        _strip_moved_faces(sections, removed)
        plan = digital_dash.DigitalPlan(_SIZE, _SIZE, bytearray(rgba.tobytes()), quads)
        report = _build_report(self.static, bound_gears, self.speed, static_tris, gear_tris, speed_tris)
        return replace(
            fit, digital_plan=plan, digital_displays=report, digital=fit.digital + static_tris + gear_tris + speed_tris
        )


def _locate_island(sections, isl) -> tuple[int, int] | None:
    for si, section in enumerate(sections):
        if section.name != isl.section:
            continue
        for ui, sub in enumerate(section.subsections):
            if getattr(sub, "_source_sub", sub) is isl.subsection:
                return si, ui
    return None


def _strip_moved_faces(sections, removed: dict[tuple[int, int], np.ndarray]) -> None:
    by_section: dict[int, list[tuple[int, np.ndarray]]] = {}
    for (si, ui), mask in removed.items():
        by_section.setdefault(si, []).append((ui, mask))
    for si, items in by_section.items():
        updated = copy.copy(sections[si])
        subs = list(updated.subsections)
        for ui, mask in sorted(items, reverse=True):
            sub = subs[ui]
            visible = np.asarray(sub.indices).reshape(-1, 3)
            rest = visible[~mask]
            subs[ui : ui + 1] = [replace(sub, indices=rest.ravel().tolist())] if rest.size else []
        updated.subsections = subs
        sections[si] = updated


def _build_report(
    static: _StaticIsland | None,
    bound_gears: list[tuple[_GearIsland, int]],
    speed: _SpeedIsland | None,
    static_tris: int,
    gear_tris: int,
    speed_tris: int,
) -> dict:
    parts = []
    provides: list[str] = []
    report: dict = {"triangles": static_tris + gear_tris + speed_tris, "provides": provides}
    if static_tris and static is not None:
        parts.append("FH4 static markings")
        report["image"] = static.image
    if gear_tris and bound_gears:
        first = bound_gears[0][0]
        parts.append(f"FH4 {first.font} live gear")
        report["gear"] = len(bound_gears)
        report["gear_island"] = {"font": first.font, "scale": round(first.scale, 5), "triangles": gear_tris}
        if len(bound_gears) > 1:
            report["gear_islands"] = [
                {"font": g.font, "scale": round(g.scale, 5), "triangles": nt} for g, nt in bound_gears
            ]
    if speed_tris and speed is not None:
        units = "mph" if speed.use_mph else "kmh"
        parts.append(f"FH4 {speed.font} live speed ({units})")
        report["speed"] = _SPEED_SLOTS
        provides.append("speed")
        report["speed_island"] = {
            "font": speed.font,
            "units": units,
            "scale": speed.comp_scale,
            "digit_scale": round(speed.digit_scale, 5),
            "slant_em": round(speed.slant_em, 5),
            "triangles": speed_tris,
        }
    report["source"] = " + ".join(parts)
    return report


def _find_speed_island(page, resolve, fonts, all_fonts, unclaimed, static_hit, right_limit) -> _SpeedIsland | None:
    if not fonts:
        return None
    speed_hit: _SpeedIsland | None = None
    for section, sub, selected, xy, sel_tris in unclaimed:
        sdata = _speed_island(
            page,
            resolve,
            fonts,
            all_fonts,
            xy,
            sel_tris,
            section=section,
            sub=sub,
            selected=selected,
            static_hit=static_hit,
            right_limit=right_limit,
        )
        if sdata is not None:
            if speed_hit is not None:
                return None
            speed_hit = sdata
    return speed_hit


def _pack_gear_islands(matched: list, other: list, min_x: int) -> tuple[list[_GearIsland], list]:
    right_x = _SIZE
    hits: list[_GearIsland] = []
    remaining = list(other)
    for item, gdata in matched:
        section, sub, selected, xy, sel_tris = item
        font_family, scale, (ox, oy, col_w), cells, tiles = gdata
        col_x = right_x - col_w
        if col_x < min_x:
            remaining.append(item)
            continue
        used = np.unique(sel_tris)
        g_uv = np.column_stack(((xy[used, 0] * scale - ox + col_x) / _SIZE, (xy[used, 1] * scale - oy) / _SIZE))
        hits.append(_GearIsland(section, sub, selected, g_uv, col_x, col_w, scale, cells, tiles, font_family))
        right_x = col_x
    return hits, remaining


def _find_analog_gear_islands(page, resolve, fonts, all_fonts, unclaimed, static_hit) -> tuple[list[_GearIsland], list]:
    analog_gear = _parse_analog_gear(page)
    if analog_gear is None:
        return [], unclaimed
    min_x = static_hit.pixels.shape[1] if static_hit is not None else 0
    matched = []
    other = []
    for item in unclaimed:
        _, _, _, xy, sel_tris = item
        gdata = _analog_gear_island(page, resolve, fonts, all_fonts, analog_gear, xy, sel_tris)
        if gdata is None:
            other.append(item)
        else:
            matched.append((item, gdata))
    if not matched:
        return [], unclaimed
    # If multiple AnalogGear islands exceed available atlas width at 1.0, downscale to 0.5 so all fit.
    if sum(gdata[2][2] for _, gdata in matched) > _SIZE - min_x:
        rescaled = []
        for item, gdata in matched:
            _, _, _, xy, sel_tris = item
            alt = _analog_gear_island(page, resolve, fonts, all_fonts, analog_gear, xy, sel_tris, max_scale=0.5)
            rescaled.append((item, alt if alt is not None else gdata))
        matched = rescaled
    return _pack_gear_islands(matched, other, min_x)


def _safe_panel(page, resolve, capture, xy, sel_tris):
    try:
        return panel(page, resolve, capture, xy, sel_tris)
    except ValueError:
        return None


def _find_islands(page, resolve, capture, fonts, all_fonts, meshes):
    static_hit: _StaticIsland | None = None
    ambiguous_static = False
    width, height = _PAGE
    matched_gears: list[tuple[tuple, tuple]] = []
    unclaimed: list[tuple[str, carbin.SubSection, np.ndarray, np.ndarray, np.ndarray]] = []
    for section, sub, uv, indices in meshes:
        xy = uv * (width, -height) + (0, height)
        triangles = indices.reshape(-1, 3)
        groups = np.asarray(part_components_arrays(triangles, len(xy)))
        for group in np.unique(groups):
            selected = groups == group
            sel_tris = triangles[selected]
            used = np.unique(sel_tris)
            if capture is not None and not ambiguous_static:
                data = _safe_panel(page, resolve, capture, xy, sel_tris)
                if data is not None:
                    if static_hit is not None:
                        ambiguous_static = True
                        static_hit = None
                    else:
                        pixels, lo, name = data
                        static_hit = _StaticIsland(section, sub, selected, (xy[used] - lo) / _SIZE, pixels, name)
                        continue
            item = (section, sub, selected, xy, sel_tris)
            if fonts:
                gdata = _gear_island(page, resolve, fonts, all_fonts, xy, sel_tris)
                if gdata is not None:
                    matched_gears.append((item, gdata))
                    continue
            unclaimed.append(item)
    min_x = static_hit.pixels.shape[1] if static_hit is not None else 0
    gear_hits, unclaimed = _pack_gear_islands(matched_gears, unclaimed, min_x)
    if not gear_hits:
        gear_hits, unclaimed = _find_analog_gear_islands(page, resolve, fonts, all_fonts, unclaimed, static_hit)
    right_limit = min((g.col_x for g in gear_hits), default=_SIZE)
    speed_hit = _find_speed_island(page, resolve, fonts, all_fonts, unclaimed, static_hit, right_limit)
    return static_hit, tuple(gear_hits), speed_hit


def find(ns, z, media, meshes, *, font: _Font | dict[str, _Font] | None = None):
    if not meshes:
        return None
    files = {f.lower(): f for f in z.namelist()}
    pages = [f for f in files if f.startswith("ui/") and f.endswith(".xaml")]
    if len(pages) != 1:
        return None
    if font is None:
        fonts, all_fonts = (
            _load_dg_fonts(Path(z.filename).parent.parent / "ui" / "Fonts.zip")
            if getattr(z, "filename", None)
            else ({}, {})
        )
    elif isinstance(font, _Font):
        fonts = {font.family: font} if font.family in _RENDER_VFONTS else {}
        all_fonts = {font.family: font}
    else:
        fonts = {k: v for k, v in font.items() if k in _RENDER_VFONTS}
        all_fonts = dict(font)

    def resolve(source):
        path = source.lower().removeprefix(f"game:/media/cars/{media.lower()}/ui/")
        return _swatch(ns, z.read(files["ui/" + path.removesuffix(".png") + ".swatchbin"]), 13)

    try:
        page = ET.fromstring(z.read(files[pages[0]]))
        (root,) = page.findall(_UI + "Canvas")
        if (float(root.attrib["Width"]), float(root.attrib["Height"])) != _PAGE:
            return None
        capture = None
        cap_key = files.get("textures/gauges/digitalgaugecapture.swatchbin")
        if cap_key is not None:
            raw_cap = _swatch(ns, z.read(cap_key), 19)[:, :, 0]
            if raw_cap.shape in ((720, 1280), (360, 640)):
                capture = raw_cap
        static_hit, gear_hits, speed_hit = _find_islands(page, resolve, capture, fonts, all_fonts, meshes)
    except (ValueError, KeyError, OverflowError, IndexError, ET.ParseError, struct.error):
        return None
    if static_hit is None and not gear_hits and speed_hit is None:
        return None
    return Panel(static=static_hit, gears=gear_hits, speed=speed_hit)
