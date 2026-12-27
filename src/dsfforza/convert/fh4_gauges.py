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
import itertools
import math
import re
import struct
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import dash_shader, dash_tracks, decals, digital_dash
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.parts import part_components_arrays
from dsfforza.convert.fh4_gauge_layers import _over, native_crop
from dsfforza.convert.forza2dsf.materials import POSITION_SCALE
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
_TACH_SLIDE_DUR = 10000  # 0.0001 SeekPct resolution (<= 1 RPM on 10,000 RPM tach), fits u16
_TACH_MAX_LAYERS = dash_tracks.ROW  # 7-bit layer index in FORZA_Dashboard -(1 + first + 128 * last)
_DIGITS = "0123456789"
_SPEED_CHARS = ("", *_DIGITS)  # blank, 0..9: DSF FUN_00891670 / mod_dash.cpp
_DIGIT_STEP = np.float32(digital_dash.DIGIT_PITCH)  # float32(23/256) exact
_SPEED_SLOTS = 3  # units, tens, hundreds (VO3D p605 = 255 mph / 410 km/h)
# Exact international m/s -> mph conversion for DigitalGaugeConfig.MaxSpeed (1 / 0.44704).
_MPH_PER_MS = 3.6 / digital_dash.KMH_PER_MPH
# Max collinearity deviation (deg) across intermediate AnalogSpeed RotateTransform.Angle keyframes.
_NEEDLE_LINEAR_TOL_DEG = 1e-3
# Exact D3D9/WPF half-alpha (0.5) coverage boundary for opaque sprite pixels (128 / 255).
_NEEDLE_ALPHA_CUTOFF = 128
# Half-texel pixel-grid quantization bound (0.5 px) for Ramer-Douglas-Peucker contour simplification.
_NEEDLE_CONTOUR_TOL_PX = 0.5
_NEEDLE_SOURCE = "FH4 AnalogSpeed 2D needle"
# Max point-to-plane deviation for planar UV->3D slicing (m): FH4 16-bit cabin
# vertex quantization is ~0.02-0.03 mm; curved screens and 3D bezels exceed 0.2 mm.
_PLANAR_MAX_DEV_M = 1e-4
# Exact DSF int16 position quantization lattice (forza2dsf.POSITION_SCALE = 4096 -> 1/4096 m = 0.2441 mm):
# each axis rounds by at most 0.5/4096 m (sqrt(3)/8192 = 0.2114 mm Euclidean), so two independently
# quantized surfaces (Digital_Dials/FORZA_Dashboard vs _Interior backing) can drift relative to each
# other by at most sqrt(3)/4096 = 0.4229 mm along any direction.
_DSF_QUANT_PAIR = math.sqrt(3.0) / POSITION_SCALE
_F32_EPS = float(np.finfo(np.float32).eps)
_F64_EPS = float(np.finfo(np.float64).eps)
# Behind-display backing subtraction (#1140): DSF's _Interior pass (GPCH 136de89864000000)
# transforms with camera-relative g_mtxWorldRotationToScreen, whereas Digital_Dials
# (GPCH d1a1ec7a64000000) and FORZA_Dashboard transform through raw world coordinates
# (g_ObjectToWorld + s_WorldToScreen), producing up to ~2.9 mm float32 depth jitter at SF
# world coords plus sqrt(3)/4096 = 0.423 mm int16 position quantization
# (digital_dash.SHEET_SAFE_DEPTH = 3.5 mm; research/cockpit.md #195). All 147/147 vanilla
# kind-1 _Interior MACOs set rs_cullmode = 0 (D3DCULL_NONE), so both front- and back-facing
# backing faces draw and Z-fight; rs_zbias is unrestored at Driver.exe 0x00BBC420
# (research/forza-decal-re.md), and lifting the display forward would pierce needles
# (+0.07..+2.5 mm) and bezel rims (+0.04..+1.1 mm).
_BACKING_SAFE_DEPTH = digital_dash.SHEET_SAFE_DEPTH
# Slab depth and recess shift add _DSF_QUANT_PAIR so that even under worst-case opposing int16
# quantization of the digital display and the backing face, packed depth stays >= SHEET_SAFE_DEPTH.
_BACKING_SLAB_DEPTH = _BACKING_SAFE_DEPTH + _DSF_QUANT_PAIR
_BACKING_RECESS_DEPTH = _BACKING_SLAB_DEPTH
# Coplanar / shared-edge float32 precision bound (8 ULPs of float32 = 9.54e-7 m):
# Forza cabin coordinates lie in [-2, +2] m (per-axis ULP <= 2 * _F32_EPS, Euclidean <=
# 2 * sqrt(3) * _F32_EPS = 4.13e-7 m; 8 * _F32_EPS bounds the difference of two float32
# vertices / plane-distance dot products across ~2 m without merging distinct vertices or
# touching geometry strictly in front of the display).
_BACKING_F32_TOL = 8.0 * _F32_EPS
# Exact 45-degree face-vs-wall partition (|dot(n_back, n_island)| >= cos(45 deg) = sqrt(1/2)):
# keeps opaque backing faces parallel to the display plane and excludes perpendicular recess walls.
_BACKING_FACE_COS_MIN = math.sqrt(0.5)
# Float64 barycentric clip guard (256 ULPs of float64 = 5.68e-14 m): absorbs worst-case
# float64 dot-product cancellation over ~2 m cabin coordinates across sequential plane clips
# while remaining 7 orders of magnitude below _BACKING_F32_TOL.
_BACKING_CLIP_EPS = 256.0 * _F64_EPS
# Exact square of float32 machine epsilon (1.42e-14 m^2), below which triangle edges cannot be
# distinguished at float32 vertex precision (6 orders below one 1/4096 m int16 lattice cell).
_BACKING_MIN_AREA_M2 = _F32_EPS * _F32_EPS
# Non-opaque / needle techniques excluded from _Interior backing recession:
# - decals.COCKPIT_CUTOUT (7 alpha-tested decal techniques routed later by decals.plan_cockpit)
# - gauge_needle / dsf_needle (parked or synthetic dial needles, cockpit/interior.py:parked_needle)
_BACKING_SKIP_TECHNIQUES = decals.COCKPIT_CUTOUT | frozenset({"gauge_needle", "dsf_needle"})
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


def _parse_keytime_any(raw: str | None) -> float | None:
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
    return sec if math.isfinite(sec) and sec >= 0.0 else None


def _parse_keytime(raw: str | None) -> float | None:
    sec = _parse_keytime_any(raw)
    return sec if sec is not None and sec <= 1.0 else None


def _parse_vis_keyframe(kf: ET.Element, *, any_time: bool = False) -> tuple[float, str, bool] | None:
    if kf.tag.split("}")[-1] != "DiscreteObjectKeyFrame" or "KeySpline" in kf.attrib or "EasingFunction" in kf.attrib:
        return None
    kt = (_parse_keytime_any if any_time else _parse_keytime)(kf.get("KeyTime"))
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


def _parse_double_keyframe(
    kf: ET.Element, *, unit_range: bool, any_time: bool = False
) -> tuple[float, float, bool] | None:
    tag = kf.tag.split("}")[-1]
    if tag not in {"LinearDoubleKeyFrame", "EasingDoubleKeyFrame", "DiscreteDoubleKeyFrame"}:
        return None
    if len(kf) > 0 or "KeySpline" in kf.attrib or "EasingFunction" in kf.attrib:
        return None
    kt = (_parse_keytime_any if any_time else _parse_keytime)(kf.get("KeyTime"))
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


@dataclass(frozen=True)
class _TachPlan:
    max_rpm: int
    sb_keys: frozenset[str]
    flash_sb_keys: frozenset[str]
    # target_name -> prop_key ("vis" | "op") -> sorted tuple of (t, value, is_discrete)
    tracks: dict[str, dict[str, tuple[tuple[float, str | float, bool], ...]]]
    # EventTrigger Loaded Shift Lights Flash targets: target_name -> prop_key -> t=0 value
    flash_t0: dict[str, dict[str, str | float]]
    unsupported: frozenset[str]


def _page_max_rpm(page: ET.Element) -> int | None:
    """Read FH4's `<local:DigitalGaugeConfig MaxRpm="..."/>` (drives `{Binding Tach}` SeekPct = rpm / MaxRpm)."""
    cfgs = list(page.iter(f"{_LOCAL}DigitalGaugeConfig"))
    if len(cfgs) != 1:
        return None
    raw = cfgs[0].get("MaxRpm")
    if raw is None:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    if not (math.isfinite(val) and val.is_integer()):
        return None
    rpm = int(val)
    return rpm if 1 <= rpm <= 65535 else None


def _parse_vis_op_track(
    track: ET.Element, *, allow_repeat: bool = False, any_time: bool = False
) -> tuple[str, str, tuple[tuple[float, str | float, bool], ...]] | None:
    valid_repeat = track.get("RepeatBehavior") in {None, "Forever"} if allow_repeat else _is_single_play(track)
    if (
        not valid_repeat
        or track.get("AutoReverse", "False") != "False"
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
        parsed = [_parse_vis_keyframe(kf, any_time=any_time) for kf in track]
    elif tag == "DoubleAnimationUsingKeyFrames" and prop in _OPACITY_PROPS:
        prop_key = "op"
        parsed = [_parse_double_keyframe(kf, unit_range=True, any_time=any_time) for kf in track]
    else:
        return None
    if any(p is None for p in parsed):
        return None
    kfs = tuple(p for p in parsed if p is not None)
    if any(kfs[i + 1][0] <= kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    return target, prop_key, kfs


def _parse_flash_storyboard(sb: ET.Element) -> list[tuple[str, str, str | float]] | None:
    """Validate one Loaded RepeatBehavior='Forever' flash storyboard; return `(target, prop, t0_val)` list."""
    if (
        not len(sb)
        or sb.get("AutoReverse", "False") != "False"
        or not _has_default_timing(sb)
        or "Duration" in sb.attrib
    ):
        return None
    sb_rep = sb.get("RepeatBehavior")
    if sb_rep not in {None, "Forever"}:
        return None
    seen: set[tuple[str, str]] = set()
    entries: list[tuple[str, str, str | float]] = []
    for tr in sb:
        if sb_rep != "Forever" and tr.get("RepeatBehavior") != "Forever":
            return None
        parsed = _parse_vis_op_track(tr, allow_repeat=True, any_time=True)
        if parsed is None:
            return None
        tn, pk, kfs = parsed
        if kfs[0][0] != 0.0 or (tn, pk) in seen:
            return None
        v0 = kfs[0][1]
        if (pk == "vis" and v0 != "Visible") or (pk == "op" and float(v0) <= 0.0):
            return None
        seen.add((tn, pk))
        entries.append((tn, pk, v0))
    return entries


def _parse_loaded_flash(
    page: ET.Element, sbs: dict[str, ET.Element], dup_keys: set[str], controlled_sbs: set[str]
) -> tuple[set[str], dict[str, dict[str, str | float]], set[str]]:
    """Parse FrameworkElement.Loaded RepeatBehavior='Forever' Shift Lights Flash vis/op tracks."""
    flash_sbs: set[str] = set()
    flash_t0: dict[str, dict[str, str | float]] = {}
    conflicts: set[str] = set()
    for trig in page.findall(f".//{_UI}EventTrigger"):
        if trig.get("RoutedEvent") != "FrameworkElement.Loaded":
            continue
        for bsb in trig.findall(f".//{_UI}BeginStoryboard"):
            m = _TARGET_REF.search(bsb.get("Storyboard", ""))
            if m is None:
                continue
            sk = m.group(1).strip()
            if sk in dup_keys or sk in controlled_sbs or sk in flash_sbs:
                continue
            sb = sbs.get(sk)
            entries = _parse_flash_storyboard(sb) if sb is not None else None
            if entries is None:
                continue
            flash_sbs.add(sk)
            for tn, pk, v0 in entries:
                dst = flash_t0.setdefault(tn, {})
                if pk in dst:
                    conflicts.add(tn)
                else:
                    dst[pk] = v0
    return flash_sbs, flash_t0, conflicts


def _tach_other_sbs_compatible(
    page: ET.Element, own_sbs: set[str], managed: set[str], tracks: dict, controlled_sbs: set[str]
) -> set[str]:
    """Return subset of `managed` targets conflicted by another storyboard (allows overridden single-play startup)."""
    bad: set[str] = set()
    for other_sb in page.findall(f".//{_UI}Storyboard"):
        okey = other_sb.get(f"{_X}Key", "")
        if okey in own_sbs:
            continue
        is_ctrl = okey in controlled_sbs
        for tr in other_sb.iter():
            tn = next((v for k, v in tr.items() if k.endswith("TargetName")), None)
            if tn not in managed:
                continue
            if is_ctrl or not (_is_single_play(other_sb) and _is_single_play(tr)):
                bad.add(tn)
                continue
            prop = tr.get("Storyboard.TargetProperty", "")
            pk = "vis" if prop in _VISIBILITY_PROPS else ("op" if prop in _OPACITY_PROPS else None)
            if pk is None or tn not in tracks or pk not in tracks[tn] or tracks[tn][pk][0][0] != 0.0:
                bad.add(tn)
    return bad


def _collect_tach_sbs(
    ctrls: list[ET.Element], sbs: dict[str, ET.Element], dup_keys: set[str]
) -> tuple[set[str], dict, set[str]] | None:
    sb_keys: set[str] = set()
    tracks: dict[str, dict[str, tuple[tuple[float, str | float, bool], ...]]] = {}
    unsupported: set[str] = set()
    for ctrl in ctrls:
        match = _TARGET_REF.search(ctrl.get("Target", ""))
        if match is None:
            return None
        sk = match.group(1).strip()
        if sk in dup_keys or sk not in sbs:
            return None
        if sk in sb_keys:
            continue
        sb = sbs[sk]
        if not _is_single_play(sb) or not _has_default_timing(sb) or "Duration" in sb.attrib:
            return None
        sb_keys.add(sk)
        for tr in sb:
            tn = next((v for k, v in tr.items() if k.endswith("TargetName")), None)
            parsed = _parse_vis_op_track(tr)
            if parsed is None:
                if tn:
                    unsupported.add(tn)
                continue
            ptn, pk, kfs = parsed
            entry = tracks.setdefault(ptn, {})
            if pk in entry:
                unsupported.add(ptn)
            else:
                entry[pk] = kfs
    return sb_keys, tracks, unsupported


def _parse_tach_plan(page: ET.Element) -> _TachPlan | None:
    """Parse `{Binding Tach}` StoryboardController(s) + `DigitalGaugeConfig.MaxRpm` + Loaded flash storyboards."""
    max_rpm = _page_max_rpm(page)
    if max_rpm is None:
        return None
    ctrls = [c for c in page.findall(f".//{_LOCAL}StoryboardController") if c.get("SeekPct") == "{Binding Tach}"]
    if not ctrls:
        return None
    sbs: dict[str, ET.Element] = {}
    dup_keys: set[str] = set()
    for sb in page.findall(f".//{_UI}Storyboard"):
        k = sb.get(f"{_X}Key", "")
        if k in sbs:
            dup_keys.add(k)
        sbs[k] = sb
    collected = _collect_tach_sbs(ctrls, sbs, dup_keys)
    if collected is None:
        return None
    sb_keys, tracks, unsupported = collected
    controlled_sbs = {
        m.group(1).strip()
        for c in page.findall(f".//{_LOCAL}StoryboardController")
        if (m := _TARGET_REF.search(c.get("Target", ""))) is not None
    }
    flash_sbs, flash_t0, flash_conflicts = _parse_loaded_flash(page, sbs, dup_keys, controlled_sbs)
    unsupported.update(flash_conflicts)
    for tn in list(flash_t0):
        if tn in tracks or tn in unsupported:
            unsupported.add(tn)
            flash_t0.pop(tn, None)
    for tn in unsupported:
        tracks.pop(tn, None)
    if not tracks:
        return None
    bad = _tach_other_sbs_compatible(page, sb_keys | flash_sbs, set(tracks) | set(flash_t0), tracks, controlled_sbs)
    for tn in bad:
        tracks.pop(tn, None)
        flash_t0.pop(tn, None)
        unsupported.add(tn)
    if not tracks:
        return None
    return _TachPlan(max_rpm, frozenset(sb_keys), frozenset(flash_sbs), tracks, flash_t0, frozenset(unsupported))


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
    # Fill colour cannot move a shape. Keep the storyboard target for on-crop rejection (#935).
    if track.tag == _UI + "ColorAnimationUsingKeyFrames" and prop == "(Shape.Fill).(SolidColorBrush.Color)":
        return
    entry = anim_map.setdefault(target, {})
    key = _anim_prop_key(prop)
    vals = _track_values(track) if key is not None else None
    if key is None or vals is None:
        entry["other"] = None
        return
    lo, hi = min(vals), max(vals)
    prev = entry.get(key)
    entry[key] = (lo, hi) if prev is None else (min(prev[0], lo), max(prev[1], hi))


def _parse_startup_opacity_end(track: ET.Element) -> float | None:
    tag = track.tag.split("}")[-1]
    if tag == "DoubleAnimation":
        if len(track) > 0:
            return None
        raw = track.get("To")
        if raw is None:
            return None
        try:
            val = float(raw)
        except ValueError:
            return None
        return val if math.isfinite(val) and 0.0 <= val <= 1.0 else None
    if tag != "DoubleAnimationUsingKeyFrames" or not len(track):
        return None
    parsed = [_parse_double_keyframe(kf, unit_range=True, any_time=True) for kf in track]
    if any(p is None for p in parsed):
        return None
    kfs = [p for p in parsed if p is not None]
    if any(kfs[i + 1][0] < kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    return float(kfs[-1][1])


def _parse_startup_vis_end(track: ET.Element) -> str | None:
    if track.tag.split("}")[-1] != "ObjectAnimationUsingKeyFrames" or not len(track):
        return None
    parsed = [_parse_vis_keyframe(kf, any_time=True) for kf in track]
    if any(p is None for p in parsed):
        return None
    kfs = [p for p in parsed if p is not None]
    if any(kfs[i + 1][0] < kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    return str(kfs[-1][1])


def _triggered_startup_sbs(
    page: ET.Element, controlled_sbs: set[str]
) -> tuple[dict[str, ET.Element], set[str], set[str]]:
    """Collect valid single-play HoldEnd storyboards triggered by StartUp or FrameworkElement.Loaded."""
    sbs: dict[str, ET.Element] = {}
    dup_keys: set[str] = set()
    for sb in page.findall(f".//{_UI}Storyboard"):
        k = sb.get(f"{_X}Key", "")
        if k in sbs:
            dup_keys.add(k)
        sbs[k] = sb
    triggered: set[str] = set()
    for tr in page.findall(f".//{_LOCAL}EventFireTrigger"):
        if tr.get("Event") == "StartUp" and (m := _TARGET_REF.search(tr.get("Storyboard", ""))) is not None:
            triggered.add(m.group(1).strip())
    for trig in page.findall(f".//{_UI}EventTrigger"):
        if trig.get("RoutedEvent") != "FrameworkElement.Loaded":
            continue
        for bsb in trig.findall(f".//{_UI}BeginStoryboard"):
            if (m := _TARGET_REF.search(bsb.get("Storyboard", ""))) is not None:
                triggered.add(m.group(1).strip())
    valid_keys: set[str] = set()
    for k in triggered:
        if k in dup_keys or k in controlled_sbs or k not in sbs:
            continue
        sb = sbs[k]
        if _is_single_play(sb) and _has_default_timing(sb) and "Duration" not in sb.attrib:
            valid_keys.add(k)
    return sbs, dup_keys, valid_keys


def _startup_track_ok(tr: ET.Element, tn: str, non_startup_targets: set[str]) -> bool:
    return (
        tn not in non_startup_targets
        and _is_single_play(tr)
        and _has_default_timing(tr)
        and "Duration" not in tr.attrib
        and "By" not in tr.attrib
        and tr.get("IsAdditive", "False") == "False"
        and tr.get("IsCumulative", "False") == "False"
    )


def _startup_steady_states(page: ET.Element, controlled_sbs: set[str]) -> tuple[frozenset[str], frozenset[str]]:
    """Return `(startup_hidden, startup_visible)` target names from triggered single-play startup storyboards."""
    sbs, dup_keys, valid_keys = _triggered_startup_sbs(page, controlled_sbs)
    if not valid_keys:
        return frozenset(), frozenset()
    non_startup_targets = {
        tn
        for sb in page.findall(f".//{_UI}Storyboard")
        if sb.get(f"{_X}Key", "") not in valid_keys or sb.get(f"{_X}Key", "") in dup_keys
        for e in sb.iter()
        if (tn := next((v for kk, v in e.items() if kk.endswith("TargetName")), None))
    }
    steady_op: dict[str, float] = {}
    steady_vis: dict[str, str] = {}
    bad: set[str] = set()
    for k in valid_keys:
        for tr in sbs[k]:
            tn = next((v for kk, v in tr.items() if kk.endswith("TargetName")), None)
            if not tn:
                continue
            if not _startup_track_ok(tr, tn, non_startup_targets):
                bad.add(tn)
                continue
            prop = tr.get("Storyboard.TargetProperty", "")
            if prop in _OPACITY_PROPS:
                val = _parse_startup_opacity_end(tr)
                if val is None or tn in steady_op:
                    bad.add(tn)
                else:
                    steady_op[tn] = val
            elif prop in _VISIBILITY_PROPS:
                val_s = _parse_startup_vis_end(tr)
                if val_s is None or tn in steady_vis:
                    bad.add(tn)
                else:
                    steady_vis[tn] = val_s
            else:
                bad.add(tn)
    hidden = frozenset(
        tn
        for tn in (steady_op.keys() | steady_vis.keys()) - bad
        if steady_op.get(tn) == 0.0 or steady_vis.get(tn) in {"Hidden", "Collapsed"}
    )
    visible = frozenset(
        tn
        for tn in (steady_vis.keys() - bad - hidden)
        if steady_vis.get(tn) == "Visible" and steady_op.get(tn) in (None, 1.0)
    )
    return hidden, visible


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
    startup_hidden, startup_visible = _startup_steady_states(page, controlled_sbs)
    return styles, all_targets, active_zero_targets, geom_targets, anim_map, startup_hidden, startup_visible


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
    check_y: bool = True,
) -> bool:
    """True when an un-rotated DG FastTextBlock cannot reach `box_n` regardless of string length."""
    if ff not in _DG_ALL_FAMILIES or abs(skew_x) >= 89.0:
        return False
    nx0, ny0, nx1, ny1 = box_n
    if check_y and (top >= ny1 or top + sz * _DG_MAX_BOT_EM <= ny0):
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


def _font_overhang_em(font: _Font) -> float:
    """Exact max horizontal glyph overhang past [0, advance] in em, derived directly from `.vfont` vertices."""
    if not font.glyphs:
        return _DG_MAX_OVERHANG_EM
    over = 0.0
    for g in font.glyphs.values():
        if g.triangles.size:
            gx = np.abs(g.triangles[..., 0]) - 0.5
            over = max(over, float(-gx.min()), float(gx.max() - g.advance))
    return max(0.0, over)


def _bounded_text_span(text: str, font: _Font | None, sz: float) -> float | None:
    if font is None:
        return None
    if text.startswith("{Binding "):
        max_chars = _BINDING_MAX_CHARS.get(text)
        if max_chars is None or not font.glyphs:
            return None
        max_adv = max(g.advance for g in font.glyphs.values())
        return (max_chars * max_adv + max(0, max_chars - 1) * font.max_pos_kern) * sz
    if not all(ch in font.glyphs for ch in text):
        return None
    return (sum(font.glyphs[ch].advance for ch in text) + max(0, len(text) - 1) * font.max_pos_kern) * sz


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
    if abs(skew_x) >= 89.0 or ((sx != 1.0 or skew_x != 0.0) and not rto_centre):
        return False
    span = _bounded_text_span(text, font, sz)
    if span is None:
        return False
    mid_x = left + w / 2.0
    # Derived .vfont overhang + local round() pen shift (<= 0.5 * sx) + 1-px AA margin + skew shear.
    over_em = _font_overhang_em(font)
    pad_x = over_em * sz * sx + 0.5 * sx + 1.0 + abs(math.tan(math.radians(skew_x))) * vert_extent
    if w == 0.0:
        # Auto-width FastTextBlock: any anchor in [left-span, left+span] scaled by sx around rto_x in [0, 1]
        # stays inside [left - (1 + sx) * span - pad_x, left + (1 + sx) * span + pad_x].
        lo_x, hi_x = left - (1.0 + sx) * span - pad_x, left + (1.0 + sx) * span + pad_x
    elif align == "Right":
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
        if ff not in _DG_ALL_FAMILIES or sy != 1.0 or skew_x != 0.0:
            return False
        if top >= ny1 or top + g_max <= ny0:
            return True
        return _bounded_text_outside_crop(
            node.get("Text", ""),
            st.all_fonts.get(ff or ""),
            left,
            0.0,
            sz,
            align,
            sx,
            0.0,
            st.box_n,
            rto_centre=_is_centre_origin(rto),
            vert_extent=h_max,
        )
    rto_c = _is_centre_origin(rto)
    if sy != 1.0:
        if ff not in _DG_ALL_FAMILIES:
            return False
        rto_pt = _parse_rto_str(rto)
        if rto_pt is None or not (0.0 <= rto_pt[1] <= 1.0):
            return False
        # Exact affine envelope for y' = (1 - sy)*py + sy*y with py in [top, top+h_max], y in [top, top+g_max].
        y_lo = top - (sy - 1.0) * h_max if sy > 1.0 else top
        y_hi = top + sy * g_max if sy > 1.0 else top + h_max
        _, ny0, _, ny1 = st.box_n
        if y_lo >= ny1 or y_hi <= ny0:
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
            vert_extent=max(h_max, sy * h_max),
        )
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
        if "Width" in node.attrib and "Height" in node.attrib:
            return False
        img = _resolve_rgba8(node, st)
        if img is None:
            return False
        dims = _image_resolved_dims(node, img.shape[1], img.shape[0])
        if dims is None:
            return False
        rw, rh = dims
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
        if not _canvas_children_ok(node, name, st):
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
        return all(
            _subtree_outside_crop(child, px + cx, py + cy, st)
            for child in node
            if child.tag != f"{_UI}Canvas.RenderTransform"
        )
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
    startup_hidden: frozenset[str] = frozenset()
    startup_visible: frozenset[str] = frozenset()
    analog_speed_target: str | None = None
    speed_needle_hits: list | None = None
    post_needle_rgb: np.ndarray | None = None

    def __post_init__(self):
        self.gear_blocks = []
        self.speed_blocks = []
        self.speed_needle_hits = []

    def is_analog_target(self, name: str) -> bool:
        return self.analog_gear is not None and self.analog_t is not None and name in self.analog_gear.tracks


def _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, gear_char="", **kw) -> _GearEvalState:
    styles, all_targets, ctrl_targets, geom_targets, anim_map, startup_hidden, startup_visible = page_ctx
    return _GearEvalState(
        crop_s,
        box_n,
        scale,
        fonts,
        all_fonts,
        styles,
        all_targets,
        ctrl_targets,
        geom_targets,
        anim_map,
        resolve,
        gear_char,
        startup_hidden=startup_hidden,
        startup_visible=startup_visible,
        **kw,
    )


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


def _eval_speed_needle_image(node: ET.Element, px: float, py: float, op: float, st: _GearEvalState) -> bool:
    """Validate and record a live AnalogSpeed rotating Image needle without baking it into st.rgb."""
    if op != 1.0 or st.rgb is None or st.speed_needle_hits is None:
        return False
    # Reject OpacityMask or any non-RenderTransform property-element child on the needle Image.
    if any(child.tag != f"{_UI}Image.RenderTransform" for child in node):
        return False
    rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh)) or rw <= 0 or rh <= 0:
        return False
    rto = _parse_rto(node)
    tg = _element_transform(node, "Image")
    if rto is None or tg is None or tg[0] == 0.0 or tg[1] == 0.0:
        return False
    sx, sy, tx, ty, _ = tg
    img = st.resolve(node.attrib["Source"])
    if img.dtype != np.uint8 or img.ndim != 3 or img.shape[2] != 4 or np.any(img[..., :3] > img[..., 3:]):
        return False
    sh, sw = img.shape[:2]
    if not _valid_image_stretch(node, rw, rh, sw, sh):
        return False
    st.speed_needle_hits.append((rx, ry, rw, rh, rto[0], rto[1], sx, sy, tx, ty, img))
    st.post_needle_rgb = st.rgb.copy()
    return True


def _eval_image(node: ET.Element, px: float, py: float, name: str, op: float, st: _GearEvalState) -> bool:
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    if st.analog_speed_target is not None and name == st.analog_speed_target:
        return _eval_speed_needle_image(node, px, py, op, st)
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


def _eval_leaf_visibility(
    node: ET.Element, tag: str, px: float, py: float, name: str, st: _GearEvalState
) -> tuple[bool, float | None]:
    """Resolve leaf visibility/opacity. Returns `(ok, opacity_or_None_if_skipped)`."""
    vis = node.get("Visibility", "Visible")
    op = float(node.get("Opacity", 1))
    if not (math.isfinite(op) and 0 <= op <= 1):
        return False, None
    if st.is_analog_target(name):
        assert st.analog_gear is not None and st.analog_t is not None
        vis = st.analog_gear.eval_visibility(name, st.analog_t, vis)
        op = st.analog_gear.eval_double(name, "op", st.analog_t, op)
        if not (math.isfinite(op) and 0 <= op <= 1):
            return False, None
        if vis != "Visible" or op == 0.0:
            if not _rect_or_image_outside(node, tag, px, py, name, st):
                st.analog_hits += 1
            return True, None
        return True, op
    if name in st.startup_hidden:
        return True, None
    if vis != "Visible":
        return _subtree_outside_crop(node, px, py, st), None
    if op == 0.0 and name not in st.controlled_targets:
        return True, None
    return True, op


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
    ok, op = _eval_leaf_visibility(node, tag, px, py, name, st)
    if not ok or op is None:
        return ok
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
        if name in st.startup_hidden or (op == 0.0 and name not in st.controlled_targets):
            return True
        if name in st.startup_visible and op == 1.0:
            vis = "Visible"
        elif name in st.all_targets or vis != "Visible" or op != 1.0:
            return name not in st.geom_targets and _subtree_outside_crop(node, px, py, st)
    if node.get("ClipToBounds", "False") == "True" or node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    if not _canvas_children_ok(node, name, st):
        return False
    cx, cy = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    if not (math.isfinite(cx) and math.isfinite(cy)) or not _eval_canvas_bg(node, root, px, py, cx, cy, st):
        return False
    return all(
        _eval_node(child, root, px + cx, py + cy, st)
        for child in _sort_children_zindex(node)
        if child.tag != f"{_UI}Canvas.RenderTransform"
    )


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
    page_ctx = _page_context(page)
    for scale in _gear_candidate_scales(float(hi_n[1] - lo_n[1])):
        geom = _gear_crop_and_cells(lo_n, hi_n, scale)
        if geom is None:
            continue
        crop_s, box_n, col_w, cells = geom
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        probe = _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, "1")
        if not _eval_node(root, root, 0.0, 0.0, probe) or probe.rgb is None or len(probe.gear_blocks) != 1:
            continue
        font, left, top, w, sz, align, sx = probe.gear_blocks[0]
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        if not _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale):
            continue
        tiles = []
        for ch in _GEAR_CHARS:
            st = _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, ch)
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
    page_ctx = _page_context(page)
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
            st = _make_eval_state(
                crop_s,
                box_n,
                scale,
                fonts,
                all_fonts,
                page_ctx,
                resolve,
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
        st = _make_eval_state(
            crop_s,
            box_n,
            digit_scale,
            fonts,
            all_fonts,
            page_ctx,
            resolve,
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
        probe = _make_eval_state(crop_s, box_n, comp_scale, fonts, all_fonts, page_ctx, resolve, speed_slot=-1)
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


# --- Live {Binding Tach} opacity/visibility LED bars & shift lights (FORZA_Dashboard) ---


def _eval_vis_limit(kfs: tuple[tuple[float, str | float, bool], ...], t: float, base: str, *, left: bool) -> str:
    val = base
    for kt, kv, _ in kfs:
        if (kt < t - 1e-12) if (left and t > 0.0) else (kt <= t + 1e-12):
            val = str(kv)
        else:
            break
    return val


def _eval_op_limit(kfs: tuple[tuple[float, str | float, bool], ...], t: float, base: float, *, left: bool) -> float:
    t0, v0, d0 = kfs[0]
    if t < t0 - 1e-12 or (left and t > 0.0 and abs(t - t0) <= 1e-12 and d0):
        if d0 or t0 <= 0.0:
            return base
        return base + (t / t0) * (float(v0) - base)
    for i in range(len(kfs) - 1):
        ti, vi, _ = kfs[i]
        tj, vj, dj = kfs[i + 1]
        if ti - 1e-12 <= t < tj - 1e-12:
            if dj or tj <= ti:
                return float(vi)
            return float(vi) + ((t - ti) / (tj - ti)) * (float(vj) - float(vi))
        if left and t > 0.0 and abs(t - tj) <= 1e-12:
            return float(vi) if dj else float(vj)
    return float(kfs[-1][1])


def _node_eff_op(plan: _TachPlan, name: str, base_vis: str, base_op: float, t: float, *, left: bool) -> float:
    if name in plan.flash_t0:
        ft = plan.flash_t0[name]
        vis = str(ft.get("vis", base_vis))
        op = float(ft.get("op", base_op))
        return op if vis == "Visible" else 0.0
    tr = plan.tracks.get(name)
    if not tr:
        return base_op if base_vis == "Visible" else 0.0
    vis = _eval_vis_limit(tr["vis"], t, base_vis, left=left) if "vis" in tr else base_vis
    if vis != "Visible":
        return 0.0
    return _eval_op_limit(tr["op"], t, base_op, left=left) if "op" in tr else base_op


def _chain_opacity_curve(
    plan: _TachPlan, chain: tuple[tuple[str, str, float], ...]
) -> tuple[tuple[float, float, float], ...] | None:
    """Exact piecewise-linear/step effective opacity `(t, v_left, v_right)` over ancestor->leaf chain."""
    has_flash = any(nm in plan.flash_t0 for nm, _, _ in chain)
    if has_flash:
        # A Loaded forever-flashing leaf must be gated by a {Binding Tach} ancestor Canvas hidden at t=0.
        ancestors = chain[:-1]
        if not any(
            nm in plan.tracks and _node_eff_op(plan, nm, bv, bo, 0.0, left=False) == 0.0 for nm, bv, bo in ancestors
        ):
            return None
    ts_set = {0.0, 1.0}
    for nm, _, _ in chain:
        for kfs in plan.tracks.get(nm, {}).values():
            for kt, _, _ in kfs:
                ts_set.add(kt)
    ts = sorted(ts_set)

    def eval_chain(t: float, *, left: bool) -> float:
        prod = 1.0
        for nm, bv, bo in chain:
            prod *= _node_eff_op(plan, nm, bv, bo, t, left=left)
            if prod == 0.0:
                return 0.0
        return prod

    pts: list[tuple[float, float, float]] = []
    for i, t in enumerate(ts):
        vl = eval_chain(t, left=True) if i > 0 else eval_chain(t, left=False)
        vr = eval_chain(t, left=False)
        if not (0.0 <= vl <= 1.0 and 0.0 <= vr <= 1.0):
            return None
        pts.append((t, vl, vr))
    # Reject simultaneous non-constant opacity ramps on two chain nodes (quadratic product).
    for (ta, _, vra), (tb, vlb, _) in itertools.pairwise(pts):
        if tb > ta + 1e-9:
            mid = eval_chain(0.5 * (ta + tb), left=False)
            if abs(mid - 0.5 * (vra + vlb)) > 1e-5:
                return None
    return _simplify_curve(tuple(pts))


def _simplify_curve(pts: tuple[tuple[float, float, float], ...]) -> tuple[tuple[float, float, float], ...]:
    if len(pts) <= 2:
        return pts
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        t, vl, vr = pts[i]
        if abs(vl - vr) > 1e-6:
            out.append(pts[i])
            continue
        ta, _, vra = out[-1]
        tb, vlb, _ = pts[i + 1]
        if tb > ta + 1e-12:
            interp = vra + ((t - ta) / (tb - ta)) * (vlb - vra)
            if abs(vl - interp) <= 1e-6:
                continue
        out.append(pts[i])
    out.append(pts[-1])
    return tuple(out)


def _sum_curves(
    ca: tuple[tuple[float, float, float], ...], cb: tuple[tuple[float, float, float], ...]
) -> tuple[tuple[float, float, float], ...] | None:
    """Exact pointwise sum of two piecewise-linear/step curves with strictly disjoint non-zero support."""

    def eval_curve(c: tuple[tuple[float, float, float], ...], t: float, *, left: bool) -> float:
        for i, (ti, vl, vr) in enumerate(c):
            if abs(t - ti) <= 1e-12:
                return vl if (left and i > 0) else vr
            if i + 1 < len(c) and ti < t < c[i + 1][0]:
                tj, vlj, _ = c[i + 1]
                return vr + ((t - ti) / (tj - ti)) * (vlj - vr)
        return c[-1][2]

    ts = sorted({t for t, _, _ in ca} | {t for t, _, _ in cb})
    samples: list[tuple[float, float, float, float, float]] = []
    for i, t in enumerate(ts):
        vla = eval_curve(ca, t, left=i > 0)
        vlb = eval_curve(cb, t, left=i > 0)
        vra = eval_curve(ca, t, left=False)
        vrb = eval_curve(cb, t, left=False)
        if (vla > 1e-6 and vlb > 1e-6) or (vra > 1e-6 and vrb > 1e-6):
            return None
        samples.append((t, vla, vlb, vra, vrb))
    for (_, _, _, vra, vrb), (_, vla_n, vlb_n, _, _) in itertools.pairwise(samples):
        if (vra + vla_n) > 1e-6 and (vrb + vlb_n) > 1e-6:
            return None
    pts = [(t, min(1.0, max(0.0, vla + vlb)), min(1.0, max(0.0, vra + vrb))) for t, vla, vlb, vra, vrb in samples]
    return _simplify_curve(tuple(pts))


def _curve_constant_value(curve: tuple[tuple[float, float, float], ...]) -> float | None:
    v0 = curve[0][2]
    if all(abs(vl - v0) <= 1e-6 and abs(vr - v0) <= 1e-6 for _, vl, vr in curve):
        return v0
    return None


def _curve_to_slide(curve: tuple[tuple[float, float, float], ...]) -> dash_tracks.Slide | None:
    """Compile a piecewise-linear/step opacity curve onto a FORZA_Dashboard `Slide` (<= 6 keys)."""
    if _curve_constant_value(curve) is not None:
        return None
    # Expand into raw (tick, pct) pairs; FORZA_Dashboard holds first/last value outside [t0, t_last].
    raw: list[tuple[int, float]] = []
    for i, (t, vl, vr) in enumerate(curve):
        tick = round(t * _TACH_SLIDE_DUR)
        if i > 0 and abs(vl - vr) > 1e-6:
            raw.append((tick, vl * 100.0))
            raw.append((tick, vr * 100.0))
        else:
            raw.append((tick, vr * 100.0))
    # Trim leading/trailing constant holds (FORZA_Dashboard clamps s=0 before first key, returns last after).
    while len(raw) >= 3 and abs(raw[0][1] - raw[1][1]) <= 1e-4 and abs(raw[1][1] - raw[2][1]) <= 1e-4:
        raw.pop(0)
    if len(raw) >= 2 and abs(raw[0][1] - raw[1][1]) <= 1e-4:
        raw.pop(0)
    while len(raw) >= 3 and abs(raw[-1][1] - raw[-2][1]) <= 1e-4 and abs(raw[-2][1] - raw[-3][1]) <= 1e-4:
        raw.pop()
    if len(raw) >= 2 and abs(raw[-1][1] - raw[-2][1]) <= 1e-4:
        raw.pop()
    if not (2 <= len(raw) <= dash_tracks.KEYS):
        return None
    if any(raw[i + 1][0] < raw[i][0] for i in range(len(raw) - 1)):
        return None
    keys: list[tuple[int, float, int, float, int, float]] = []
    for i, (ti, vi) in enumerate(raw):
        if i + 1 < len(raw):
            _, vj = raw[i + 1]
            # Exact linear interpolation in cubic Bezier form: h1 = v0 + (v1-v0)/3, h2 = v0 + 2*(v1-v0)/3.
            h1 = vi + (vj - vi) / 3.0
            h2 = vi + 2.0 * (vj - vi) / 3.0
            keys.append((ti, vi, 0, h1, 0, h2))
        else:
            keys.append((ti, vi, 0, 0.0, 0, 0.0))
    return dash_tracks.Slide(_TACH_SLIDE_DUR, tuple(keys))


def _tight_subcrop(
    bx0: float, by0: float, bx1: float, by1: float, crop_s: tuple[int, int, int, int], scale: float
) -> tuple[int, int, int, int] | None:
    ox, oy, x_end, y_end = crop_s
    sx0 = max(ox, math.floor(bx0 * scale) - 1)
    sy0 = max(oy, math.floor(by0 * scale) - 1)
    sx1 = min(x_end, math.ceil(bx1 * scale) + 1)
    sy1 = min(y_end, math.ceil(by1 * scale) + 1)
    return (sx0, sy0, sx1, sy1) if sx1 > sx0 and sy1 > sy0 else None


def _sample_dx11_image(
    img: np.ndarray, rx: float, ry: float, rw: float, rh: float, crop_s: tuple[int, int, int, int], scale: float
) -> np.ndarray | None:
    """Sample premultiplied float RGBA [0, 1] using VS 0x5a688c0 AA + PS 0x56f9cf0 bilinear border clamp."""
    if scale <= 0 or rw <= 0 or rh <= 0 or np.any(img[..., :3] > img[..., 3:]):
        return None
    ox, oy, x_end, y_end = crop_s
    out = np.zeros((y_end - oy, x_end - ox, 4), dtype=float)
    sub = _tight_subcrop(rx, ry, rx + rw, ry + rh, crop_s, scale)
    if sub is None:
        return out
    sx0, sy0, sx1, sy1 = sub
    sh, sw = img.shape[:2]
    yy, xx = np.mgrid[sy0:sy1, sx0:sx1]
    cov = _vs_aa_cov(xx, yy, rx, ry, rw, rh, scale)
    if not np.any(cov > 0):
        return out
    cx = (xx + 0.5) / scale
    cy = (yy + 0.5) / scale
    fx = ((cx - rx) / rw) * sw - 0.5
    fy = ((cy - ry) / rh) * sh - 0.5
    ix0 = np.floor(fx).astype(int)
    iy0 = np.floor(fy).astype(int)
    wx = (fx - ix0)[..., None]
    wy = (fy - iy0)[..., None]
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
    out[sy0 - oy : sy1 - oy, sx0 - ox : sx1 - ox] = sampled * (cov[..., None] / 255.0)
    return out


def _sample_dx11_rect(
    col: tuple[int, int, int],
    bounds: tuple[float, float, float, float],
    crop_s: tuple[int, int, int, int],
    scale: float,
) -> np.ndarray:
    ox, oy, x_end, y_end = crop_s
    out = np.zeros((y_end - oy, x_end - ox, 4), dtype=float)
    bx0, by0, bx1, by1 = bounds
    sub = _tight_subcrop(bx0, by0, bx1, by1, crop_s, scale)
    if sub is None:
        return out
    sx0, sy0, sx1, sy1 = sub
    yy, xx = np.mgrid[sy0:sy1, sx0:sx1]
    cov = _vs_aa_cov(xx, yy, bx0, by0, bx1 - bx0, by1 - by0, scale)
    sl = out[sy0 - oy : sy1 - oy, sx0 - ox : sx1 - ox]
    sl[..., :3] = cov[..., None] * (np.array(col, float) / 255.0)
    sl[..., 3] = cov
    return out


def _edram_premul_from_srgb_premul(rgba: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Convert premultiplied sRGB float RGBA [0,1] into FORZA_Dashboard EDRAM premultiplied `(E_rgb, alpha)`."""
    a = np.clip(rgba[..., 3], 0.0, 1.0)
    safe_a = np.where(a > 1e-6, a, 1.0)[..., None]
    c_srgb = np.clip(rgba[..., :3] / safe_a, 0.0, 1.0)
    e_src = np.sqrt(np.maximum(fm.srgb_to_linear(c_srgb), 0.0))
    return e_src * a[..., None], a


def _encode_tach_tile(e_premul: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    """Encode EDRAM premultiplied `(E_rgb, alpha)` into sRGB RGB + linear A uint8 for FORZA_Dashboard."""
    clamped = np.minimum(np.clip(e_premul, 0.0, 1.0), alpha[..., None])
    out = np.empty((*alpha.shape, 4), dtype=np.uint8)
    out[..., :3] = np.rint(255.0 * fm.linear_to_srgb(clamped.astype(np.float32))).astype(np.uint8)
    out[..., 3] = np.rint(255.0 * np.clip(alpha, 0.0, 1.0)).astype(np.uint8)
    return out


@dataclass
class _TachOp:
    kind: str  # "static" | "live"
    # For static: ("fill", col) | ("rect", col, bounds, op) | ("img", img, bounds, op) | ("text", ...)
    # For live: (py0, py1, px0, px1, rgba_sub, curve)
    payload: tuple


@dataclass
class _TachEvalState:
    base_st: _GearEvalState
    plan: _TachPlan
    ops: list[_TachOp]
    has_base: bool = False


def _tach_static_skip(name: str, vis: str, op: float, st: _GearEvalState) -> bool:
    """True when an un-animated element is a harmless startup opacity=0/hidden mask or static hidden node."""
    if name in st.startup_hidden:
        return True
    if op == 0.0 and name not in st.controlled_targets:
        return True
    return vis in {"Hidden", "Collapsed"} and name not in st.all_targets


def _resolve_rgba8(node: ET.Element, st: _GearEvalState) -> np.ndarray | None:
    """Resolve an Image's `Source` into a validated uint8 RGBA array, or None on missing/invalid source."""
    src = node.get("Source", "")
    if not src:
        return None
    try:
        img = st.resolve(src)
    except (KeyError, ValueError):
        return None
    return img if (img.dtype == np.uint8 and img.ndim == 3 and img.shape[2] == 4) else None


def _image_resolved_dims(node: ET.Element, sw: int, sh: int) -> tuple[float, float] | None:
    """Resolve WPF Image (width, height), supporting Auto omitted Width or Height from native aspect."""
    if sw <= 0 or sh <= 0 or node.get("Stretch", "Uniform") not in {"Uniform", "Fill"}:
        return None
    has_w, has_h = "Width" in node.attrib, "Height" in node.attrib
    if not has_w and not has_h:
        return (float(sw), float(sh))
    rw = float(node.get("Width", 0)) if has_w else 0.0
    rh = float(node.get("Height", 0)) if has_h else 0.0
    if not (math.isfinite(rw) and math.isfinite(rh)):
        return None
    if has_w and not has_h and rw > 0:
        rh = rw * (sh / sw)
    elif has_h and not has_w and rh > 0:
        rw = rh * (sw / sh)
    return (rw, rh) if (rw > 0 and rh > 0) else None


def _eval_tach_rect_live(
    col: tuple[int, int, int],
    bounds: tuple[float, float, float, float],
    clipped: tuple[float, float, float, float],
    chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
) -> bool:
    curve = _chain_opacity_curve(tst.plan, chain)
    if curve is None:
        return False
    const_v = _curve_constant_value(curve)
    if const_v is not None:
        if const_v > 0.0:
            tst.ops.append(_TachOp("static", ("rect", col, bounds, clipped, const_v)))
        return True
    rgba = _sample_dx11_rect(col, bounds, tst.base_st.crop_s, tst.base_st.scale)
    yy, xx = np.nonzero(rgba[..., 3] > 0.0)
    if not len(xx):
        return True
    py0, py1, px0, px1 = int(yy.min()), int(yy.max()) + 1, int(xx.min()), int(xx.max()) + 1
    tst.ops.append(_TachOp("live", (py0, py1, px0, px1, rgba[py0:py1, px0:px1].copy(), curve)))
    return True


def _eval_tach_rect(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    vis: str,
    op: float,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
) -> bool:
    st = tst.base_st
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    chain = (*anc_chain, (name, vis, op))
    self_managed = name in tst.plan.tracks or name in tst.plan.flash_t0
    is_live = self_managed or any(nm in tst.plan.tracks or nm in tst.plan.flash_t0 for nm, _, _ in anc_chain)
    if not self_managed and _tach_static_skip(name, vis, op, st):
        return True
    if _rect_or_image_outside(node, "Rectangle", px, py, name, st):
        return True
    if name in tst.plan.unsupported or (name in st.all_targets and not self_managed):
        return False
    rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    rad_x, rad_y = float(node.get("RadiusX", 0)), float(node.get("RadiusY", 0))
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh, rad_x, rad_y)) or rw < 0 or rh < 0:
        return False
    has_stroke = "Stroke" in node.attrib
    if has_stroke and node.get("Stroke") != node.get("Fill"):
        return False
    bounds = _elem_transformed_bounds(node, "Rectangle", rx, ry, rw, rh)
    col = _xaml_colour(node.get("Fill"))
    if bounds is None or col is None:
        return False
    nx0, ny0, nx1, ny1 = st.box_n
    clipped = (max(nx0, bounds[0]), max(ny0, bounds[1]), min(nx1, bounds[2]), min(ny1, bounds[3]))
    if clipped[2] <= clipped[0] or clipped[3] <= clipped[1]:
        return True
    if rad_x != 0.0 or rad_y != 0.0:
        return False
    if not is_live:
        if vis != "Visible":
            return False
        if op == 1.0 and clipped == st.box_n:
            tst.ops.append(_TachOp("static", ("fill", col)))
            tst.has_base = True
            return True
        if not tst.has_base or (
            has_stroke and (not math.isfinite(sw := float(node.get("StrokeThickness", 1.0))) or sw != 0.0)
        ):
            return False
        tst.ops.append(_TachOp("static", ("rect", col, bounds, clipped, op)))
        return True
    if not tst.has_base or (
        has_stroke and (not math.isfinite(sw := float(node.get("StrokeThickness", 1.0))) or sw != 0.0)
    ):
        return False
    return _eval_tach_rect_live(col, bounds, clipped, chain, tst)


def _eval_tach_image_live(
    img: np.ndarray,
    bounds: tuple[float, float, float, float],
    chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
) -> bool:
    curve = _chain_opacity_curve(tst.plan, chain)
    if curve is None:
        return False
    const_v = _curve_constant_value(curve)
    if const_v is not None:
        if const_v > 0.0:
            tst.ops.append(_TachOp("static", ("img", img, bounds, const_v)))
        return True
    bx0, by0, bx1, by1 = bounds
    rgba = _sample_dx11_image(img, bx0, by0, bx1 - bx0, by1 - by0, tst.base_st.crop_s, tst.base_st.scale)
    if rgba is None:
        return False
    yy, xx = np.nonzero(rgba[..., 3] > 0.0)
    if not len(xx):
        return True
    py0, py1, px0, px1 = int(yy.min()), int(yy.max()) + 1, int(xx.min()), int(xx.max()) + 1
    tst.ops.append(_TachOp("live", (py0, py1, px0, px1, rgba[py0:py1, px0:px1].copy(), curve)))
    return True


def _resolve_tach_image(
    node: ET.Element,
    rx: float,
    ry: float,
    st: _GearEvalState,
) -> tuple[np.ndarray, tuple[float, float, float, float]] | str | None:
    """Resolve Image bounds, cull off-crop before loading explicit-sized Sources, and validate Stretch."""
    img: np.ndarray | None = None
    if "Width" in node.attrib and "Height" in node.attrib:
        rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
        if not (math.isfinite(rw) and math.isfinite(rh)) or rw <= 0 or rh <= 0:
            return None
    else:
        img = _resolve_rgba8(node, st)
        if img is None:
            return None
        dims = _image_resolved_dims(node, img.shape[1], img.shape[0])
        if dims is None:
            return None
        rw, rh = dims
    bounds = _elem_transformed_bounds(node, "Image", rx, ry, rw, rh)
    if bounds is None:
        return None
    bx0, by0, bx1, by1 = bounds
    nx0, ny0, nx1, ny1 = st.box_n
    if bx1 <= bx0 or by1 <= by0:
        return None
    if bx1 <= nx0 or bx0 >= nx1 or by1 <= ny0 or by0 >= ny1:
        return "outside"
    if img is None:
        img = _resolve_rgba8(node, st)
        if img is None:
            return None
    sh, sw = img.shape[:2]
    if not _valid_image_stretch(node, rw, rh, sw, sh):
        return None
    return img, bounds


def _eval_tach_image(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    vis: str,
    op: float,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
) -> bool:
    st = tst.base_st
    if node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    chain = (*anc_chain, (name, vis, op))
    self_managed = name in tst.plan.tracks or name in tst.plan.flash_t0
    is_live = self_managed or any(nm in tst.plan.tracks or nm in tst.plan.flash_t0 for nm, _, _ in anc_chain)
    if not self_managed and _tach_static_skip(name, vis, op, st):
        return True
    if _rect_or_image_outside(node, "Image", px, py, name, st):
        return True
    if name in tst.plan.unsupported or (name in st.all_targets and not self_managed):
        return False
    rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    if not (math.isfinite(rx) and math.isfinite(ry)) or not tst.has_base:
        return False
    resolved = _resolve_tach_image(node, rx, ry, st)
    if resolved == "outside":
        return True
    if resolved is None:
        return False
    img, bounds = resolved
    if not is_live:
        if vis != "Visible":
            return False
        tst.ops.append(_TachOp("static", ("img", img, bounds, op)))
        return True
    return _eval_tach_image_live(img, bounds, chain, tst)


def _eval_tach_text(
    node: ET.Element,
    px: float,
    py: float,
    name: str,
    vis: str,
    op: float,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
) -> bool:
    st = tst.base_st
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
    if any(nm in tst.plan.tracks or nm in tst.plan.flash_t0 for nm, _, _ in (*anc_chain, (name, vis, op))):
        return False
    if name in st.startup_hidden:
        return True
    if vis != "Visible":
        return False
    if op == 0.0 and name not in st.controlled_targets:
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
    text = node.get("Text", "")
    if font is None or fg is None or not tst.has_base or align not in ("Center", "Right"):
        return False
    if len(text) != 1 or text not in font.glyphs:
        return False
    tst.ops.append(_TachOp("static", ("text", font, text, left, top, w, sz, align, sx, fg, op)))
    return True


def _eval_tach_canvas_bg(
    node: ET.Element,
    root: ET.Element,
    px: float,
    py: float,
    cx: float,
    cy: float,
    *,
    is_tach_canvas: bool,
    tst: _TachEvalState,
) -> bool:
    bg = node.get("Background", "Transparent")
    if bg in {"Transparent", "#00000000"}:
        return True
    if is_tach_canvas:
        return False
    col = _xaml_colour(bg)
    if col is None:
        return False
    if node is root:
        tst.ops.append(_TachOp("static", ("fill", col)))
        tst.has_base = True
        return True
    cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
    nx0, ny0, nx1, ny1 = tst.base_st.box_n
    if not (math.isfinite(cw) and math.isfinite(ch)):
        return False
    if px + cx < nx1 and px + cx + cw > nx0 and py + cy < ny1 and py + cy + ch > ny0:
        if px + cx <= nx0 and px + cx + cw >= nx1 and py + cy <= ny0 and py + cy + ch >= ny1:
            tst.ops.append(_TachOp("static", ("fill", col)))
            tst.has_base = True
            return True
        return False
    return True


def _canvas_children_ok(node: ET.Element, name: str, st: _GearEvalState) -> bool:
    """Allow VisualStateGroups and exact identity Canvas.RenderTransform (Blend boilerplate) when not geom-animated."""
    rt_tag = f"{_UI}Canvas.RenderTransform"
    saw_rt = False
    for c in node:
        ctag = c.tag.split("}")[-1]
        if "." not in ctag or c.tag.endswith("VisualStateGroups"):
            continue
        if (
            c.tag == rt_tag
            and not saw_rt
            and name not in st.geom_targets
            and not any(e.get(_NAME) in st.all_targets for e in c.iter())
        ):
            saw_rt = True
            if _parse_transform_group(c) != (1.0, 1.0, 0.0, 0.0, False):
                return False
            continue
        return False
    return True


def _eval_tach_canvas(
    node: ET.Element,
    root: ET.Element,
    px: float,
    py: float,
    name: str,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
) -> bool:
    st = tst.base_st
    op = float(node.get("Opacity", 1))
    if not (math.isfinite(op) and 0.0 <= op <= 1.0):
        return False
    vis = node.get("Visibility", "Visible")
    is_tach_canvas = name in tst.plan.tracks
    if name in tst.plan.unsupported:
        return name not in st.geom_targets and _subtree_outside_crop(node, px, py, st)
    if not is_tach_canvas:
        if name in st.startup_hidden or (op == 0.0 and name not in st.controlled_targets):
            return True
        if name in st.startup_visible and op == 1.0:
            vis = "Visible"
        elif name in st.all_targets or vis != "Visible" or op != 1.0:
            return name not in st.geom_targets and _subtree_outside_crop(node, px, py, st)
    if node.get("ClipToBounds", "False") == "True" or node.attrib.keys() & _UNSUPPORTED_ELEM_ATTRS:
        return False
    if not _canvas_children_ok(node, name, st):
        return False
    cx, cy = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    if not (math.isfinite(cx) and math.isfinite(cy)):
        return False
    if not _eval_tach_canvas_bg(node, root, px, py, cx, cy, is_tach_canvas=is_tach_canvas, tst=tst):
        return False
    next_chain = (*anc_chain, (name, vis, op)) if is_tach_canvas else anc_chain
    return all(
        _eval_tach_node(child, root, px + cx, py + cy, next_chain, tst)
        for child in _sort_children_zindex(node)
        if child.tag != f"{_UI}Canvas.RenderTransform"
    )


def _eval_tach_node(
    node: ET.Element,
    root: ET.Element,
    px: float,
    py: float,
    anc_chain: tuple[tuple[str, str, float], ...],
    tst: _TachEvalState,
) -> bool:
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
        return _is_empty_path(node, name, tst.base_st)
    if tag == "Canvas":
        return _eval_tach_canvas(node, root, px, py, name, anc_chain, tst)
    vis = node.get("Visibility", "Visible")
    op = float(node.get("Opacity", 1))
    if not (math.isfinite(op) and 0.0 <= op <= 1.0):
        return False
    if tag == "Rectangle":
        return _eval_tach_rect(node, px, py, name, vis, op, anc_chain, tst)
    if tag == "Image":
        return _eval_tach_image(node, px, py, name, vis, op, anc_chain, tst)
    if tag == "FastTextBlock":
        return _eval_tach_text(node, px, py, name, vis, op, anc_chain, tst)
    return False


def _apply_static_op_srgb(
    rgb: np.ndarray, op_data: tuple, crop_s: tuple[int, int, int, int], box_n: tuple[int, int, int, int], scale: float
) -> bool:
    kind = op_data[0]
    ox, oy, x_end, y_end = crop_s
    if kind == "fill":
        rgb[:] = op_data[1]
        return True
    if kind == "rect":
        _, col, bounds, clipped, op = op_data
        if op == 1.0 and clipped == box_n:
            rgb[:] = col
            return True
        se = [v * scale for v in clipped]
        if any(abs(v - round(v)) > 1e-6 for v in se):
            _composite_dx11_rect(rgb, col, bounds, crop_s, scale, op)
            return True
        ix0, iy0, ix1, iy1 = (int(round(v)) for v in se)
        _over(rgb[iy0 - oy : iy1 - oy, ix0 - ox : ix1 - ox], np.array((*col, 255), np.uint8), op)
        return True
    if kind == "img":
        _, img, (bx0, by0, bx1, by1), op = op_data
        bw, bh = bx1 - bx0, by1 - by0
        sh, sw = img.shape[:2]
        exact_aligned = (
            (sh, sw) == (bh, bw)
            and bx0.is_integer()
            and by0.is_integer()
            and (scale == 1.0 or (scale == 0.5 and all(int(v) % 2 == 0 for v in (bx0, by0, bw, bh))))
        )
        if exact_aligned:
            nx0, ny0, nx1, ny1 = box_n
            ex0, ey0, ex1, ey1 = max(nx0, bx0), max(ny0, by0), min(nx1, bx1), min(ny1, by1)
            ix0, iy0, ix1, iy1 = int(ex0), int(ey0), int(ex1), int(ey1)
            src = img[iy0 - int(by0) : iy1 - int(by0), ix0 - int(bx0) : ix1 - int(bx0)]
            if scale == 1.0:
                _over(rgb[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
            else:
                nat = np.repeat(np.repeat(rgb, 2, axis=0), 2, axis=1)
                _over(nat[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
                rgb[:] = np.rint(nat.reshape(y_end - oy, 2, x_end - ox, 2, 3).mean((1, 3))).astype(np.uint8)
            return True
        return _composite_dx11_image(rgb, img, bx0, by0, bw, bh, crop_s, scale, op)
    if kind == "text":
        _, font, ch, left, top, w, sz, align, sx, fg, op = op_data
        cov = _vfont_coverage(
            font, ch, crop_s, left=left, top=top, width=w, size=sz, align=align, scale_x=sx, opacity=op, scale=scale
        )
        rgb[:] = np.rint(rgb * (1.0 - cov[..., None]) + np.array(fg, float) * cov[..., None]).astype(np.uint8)
        return True
    return False


def _static_op_edram_rgba(
    op_data: tuple, crop_s: tuple[int, int, int, int], scale: float
) -> tuple[np.ndarray, np.ndarray] | None:
    """Premultiplied EDRAM (E_rgb, alpha) of one static op over crop_s, for folding static foreground over live layers."""
    ox, oy, x_end, y_end = crop_s
    kind = op_data[0]
    if kind == "fill":
        e = np.sqrt(np.maximum(fm.srgb_to_linear(np.array(op_data[1], float) / 255.0), 0.0))
        return np.broadcast_to(e, (y_end - oy, x_end - ox, 3)).copy(), np.ones((y_end - oy, x_end - ox), float)
    if kind == "rect":
        _, col, bounds, _, op = op_data
        rgba = _sample_dx11_rect(col, bounds, crop_s, scale) * op
        return _edram_premul_from_srgb_premul(rgba)
    if kind == "img":
        _, img, (bx0, by0, bx1, by1), op = op_data
        rgba = _sample_dx11_image(img, bx0, by0, bx1 - bx0, by1 - by0, crop_s, scale)
        if rgba is None:
            return None
        return _edram_premul_from_srgb_premul(rgba * op)
    if kind == "text":
        _, font, ch, left, top, w, sz, align, sx, fg, op = op_data
        cov = _vfont_coverage(
            font, ch, crop_s, left=left, top=top, width=w, size=sz, align=align, scale_x=sx, opacity=op, scale=scale
        )
        e = np.sqrt(np.maximum(fm.srgb_to_linear(np.array(fg, float) / 255.0), 0.0))
        return cov[..., None] * e, cov
    return None


def _merge_identical_live_ops(ops: list[_TachOp]) -> list[_TachOp]:
    """Collapse matching `*_On` + `*_Flashing` pairs with identical box & RGBA across time-disjoint live ops."""
    out = list(ops)
    i = 0
    while i < len(out):
        if out[i].kind != "live":
            i += 1
            continue
        py0, py1, px0, px1, rgba_a, curve_a = out[i].payload
        merged = False
        for j in range(i + 1, len(out)):
            if out[j].kind == "static":
                # Any static layer between i and j could alter painter order -> stop searching.
                break
            qy0, qy1, qx0, qx1, rgba_b, curve_b = out[j].payload
            same_box = (py0, py1, px0, px1) == (qy0, qy1, qx0, qx1)
            if same_box and rgba_a.shape == rgba_b.shape and np.allclose(rgba_a, rgba_b, atol=1e-6):
                # Commuting j backward past intervening live ops k in (i, j) is exact when every
                # spatially overlapping k has strictly disjoint non-zero time support with j.
                can_commute = all(
                    not (
                        out[k].payload[0] < qy1
                        and out[k].payload[1] > qy0
                        and out[k].payload[2] < qx1
                        and out[k].payload[3] > qx0
                    )
                    or _sum_curves(out[k].payload[5], curve_b) is not None
                    for k in range(i + 1, j)
                )
                summed = _sum_curves(curve_a, curve_b) if can_commute else None
                if summed is not None and _curve_to_slide(summed) is not None:
                    out[i] = _TachOp("live", (py0, py1, px0, px1, rgba_a, summed))
                    out.pop(j)
                    merged = True
                    break
        if not merged:
            i += 1
    return out


def _build_tach_island_layers(
    ops: list[_TachOp],
    plan: _TachPlan,
    crop_s: tuple[int, int, int, int],
    box_n: tuple[int, int, int, int],
    scale: float,
    tri_mask: np.ndarray,
) -> tuple[np.ndarray, list[tuple[tuple[int, int, int, int], dash_tracks.Track, np.ndarray]]] | None:
    ox, oy, x_end, y_end = crop_s
    tw, th = x_end - ox, y_end - oy
    base_rgb = np.zeros((th, tw, 3), dtype=np.uint8)
    last_fill = -1
    for idx, op in enumerate(ops):
        if op.kind == "static" and op.payload[0] == "fill":
            last_fill = idx
    active_ops = _merge_identical_live_ops(ops[last_fill:] if last_fill >= 0 else ops)
    if not any(o.kind == "live" for o in active_ops):
        return None
    for op in active_ops:
        if op.kind == "static" and not _apply_static_op_srgb(base_rgb, op.payload, crop_s, box_n, scale):
            return None
    # Precompute static foreground above each live op in painter order.
    step = round(1.0 / scale)
    fg_rgb = np.zeros((th, tw, 3), dtype=float)
    fg_a = np.zeros((th, tw), dtype=float)
    has_fg = False
    layers_rev: list[tuple[tuple[int, int, int, int], dash_tracks.Track, np.ndarray]] = []
    any_visible_on_tris = False
    for op in reversed(active_ops):
        if op.kind == "static":
            ed = _static_op_edram_rgba(op.payload, crop_s, scale)
            if ed is None:
                return None
            er, ea = ed
            # Static op lies beneath already-accumulated foreground `fg`.
            fg_rgb = fg_rgb + (1.0 - fg_a[..., None]) * er
            fg_a = fg_a + (1.0 - fg_a) * ea
            has_fg = True
            continue
        py0, py1, px0, px1, rgba_sub, curve = op.payload
        slide = _curve_to_slide(curve)
        if slide is None:
            return None
        e_premul, a = _edram_premul_from_srgb_premul(rgba_sub)
        if has_fg:
            f_r = fg_rgb[py0:py1, px0:px1]
            f_a = fg_a[py0:py1, px0:px1]
            # Affine foreground fold: F(L over B) = F(B) + (a * f_r + (1 - f_a) * e_premul - a * F(B)).
            e_premul = a[..., None] * f_r + (1.0 - f_a[..., None]) * e_premul
        tile = _encode_tach_tile(e_premul, a)
        if np.any((tile[..., 3] > 0) & tri_mask[py0:py1, px0:px1]):
            any_visible_on_tris = True
        x0, x1 = (ox + px0) * step, (ox + px1) * step
        y0, y1 = (oy + py0) * step, (oy + py1) * step
        if not (0 <= x0 < x1 <= _PAGE[0] and 0 <= y0 < y1 <= _PAGE[1]):
            return None
        track = dash_tracks.Track(slide, None, plan.max_rpm, square_alpha=False)
        layers_rev.append(((x0, x1, y0, y1), track, tile))
    if not any_visible_on_tris or not layers_rev:
        return None
    layers_rev.reverse()
    return base_rgb, layers_rev


def _tach_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    plan: _TachPlan,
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
    page_ctx = _page_context(page)
    for scale in (s for s in (1.0, 0.5) if s <= max_scale):
        ox = (math.floor(float(lo_n[0] * scale) - 1.0) // 4) * 4
        oy = (math.floor(float(lo_n[1] * scale) - 1.0) // 4) * 4
        x_end = ((math.ceil(float(hi_n[0] * scale) + 1.0) + 3) // 4) * 4
        y_end = ((math.ceil(float(hi_n[1] * scale) + 1.0) + 3) // 4) * 4
        if ox < 0 or oy < 0 or x_end > int(_PAGE[0] * scale) or y_end > int(_PAGE[1] * scale):
            continue
        tw, th = x_end - ox, y_end - oy
        if tw <= 0 or th <= 0 or tw > _SIZE or th > _SIZE:
            continue
        step = round(1.0 / scale)
        box_n = (ox * step, oy * step, x_end * step, y_end * step)
        crop_s = (ox, oy, x_end, y_end)
        base_st = _make_eval_state(crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve)
        tst = _TachEvalState(base_st, plan, [])
        if not _eval_tach_node(root, root, 0.0, 0.0, (), tst) or not tst.has_base:
            continue
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        built = _build_tach_island_layers(tst.ops, plan, crop_s, box_n, scale, tri_mask)
        if built is not None:
            base_rgb, layers = built
            return scale, (ox, oy), base_rgb, layers
    return None


def _tach_island(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    plan: _TachPlan,
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    max_scale: float = 1.0,
):
    try:
        return _tach_island_inner(page, resolve, fonts, all_fonts, plan, xy, triangles, max_scale=max_scale)
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


@dataclass
class _TachBaseTile:
    dst_x: int
    dst_y: int
    pixels: np.ndarray  # (th, tw, 3) uint8


@dataclass
class _TachLayerRecord:
    box: tuple[int, int, int, int]  # (x0, x1, y0, y1) in 1280x720 Canvas
    track: dash_tracks.Track
    tile: np.ndarray  # (th, tw, 4) uint8 sRGB-EDRAM premul
    uv_rect: tuple[int, int, int, int]  # (a, b, c, d) inside 512x512 atlas


@dataclass
class _TachIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    uv4: np.ndarray  # (N_used, 4): (u_base, v_base, page_x - 640, page_y - 360)
    first_layer: int
    last_layer: int
    scale: float


@dataclass
class _TachGroup:
    max_rpm: int
    bases: tuple[_TachBaseTile, ...]
    layers: tuple[_TachLayerRecord, ...]
    islands: tuple[_TachIsland, ...]


def _shelf_pack_rects(
    rects: list[tuple[int, int, int]], width: int, y_start: int, height: int
) -> dict[int, tuple[int, int]] | None:
    """Pack BC3-aligned (idx, cw, ch) rectangles into [0, width) x [y_start, height)."""
    x, y, row = 0, y_start, 0
    placed: dict[int, tuple[int, int]] = {}
    for idx, cw, ch in sorted(rects, key=lambda r: (-r[2], -r[1], r[0])):
        if cw > width:
            return None
        if x + cw > width:
            x, y, row = 0, y + row, 0
        if y + ch > height:
            return None
        placed[idx] = (x, y)
        x += cw
        row = max(row, ch)
    return placed


def _pack_tach_group(
    matched: list[tuple[tuple, tuple]],
    max_rpm: int,
    *,
    right_limit: int,
    reserved_y: int,
) -> _TachGroup | None:
    """Deduplicate identical base crops / live layer sequences and BC3-pack into 512x512."""
    # Deduplicate layer sequences so symmetric/shared-UV LED islands share identical layer ranges.
    global_layers: list[tuple[tuple[int, int, int, int], dash_tracks.Track, np.ndarray]] = []
    seq_to_range: dict[tuple, tuple[int, int]] = {}
    island_ranges: list[tuple[int, int]] = []
    for _, (_, _, _, layers) in matched:
        seq_key = tuple((box, track.pack(), tile.shape, tile.tobytes()) for box, track, tile in layers)
        rng = seq_to_range.get(seq_key)
        if rng is None:
            first = len(global_layers)
            global_layers.extend(layers)
            last = len(global_layers) - 1
            if len(global_layers) > _TACH_MAX_LAYERS:
                return None
            rng = (first, last)
            seq_to_range[seq_key] = rng
        island_ranges.append(rng)

    # Deduplicate identical base crops.
    base_list: list[tuple[float, int, int, np.ndarray]] = []
    base_map: dict[tuple, int] = {}
    island_base_idx: list[int] = []
    for _, (scale, (ox, oy), base_rgb, _) in matched:
        bkey = (scale, ox, oy, base_rgb.shape, base_rgb.tobytes())
        bidx = base_map.get(bkey)
        if bidx is None:
            bidx = len(base_list)
            base_list.append((scale, ox, oy, base_rgb))
            base_map[bkey] = bidx
        island_base_idx.append(bidx)

    ctrl_h = dash_tracks.BLOCK * ((len(global_layers) + 1) // 2)
    y_start = max(ctrl_h, reserved_y)
    # Build packing items: base crops (0..nb-1) with 1-px edge pad + layer tiles (nb..nb+nl-1) with 1-px edge pad.
    nb = len(base_list)
    rects: list[tuple[int, int, int]] = []
    for i, (_, _, _, rgb) in enumerate(base_list):
        bh, bw = rgb.shape[:2]
        rects.append((i, ((bw + 5) // 4) * 4, ((bh + 5) // 4) * 4))
    for j, (_, _, tile) in enumerate(global_layers):
        th, tw = tile.shape[:2]
        rects.append((nb + j, ((tw + 5) // 4) * 4, ((th + 5) // 4) * 4))
    placed = _shelf_pack_rects(rects, right_limit, y_start, _SIZE)
    if placed is None:
        return None

    bases = tuple(_TachBaseTile(placed[i][0] + 1, placed[i][1] + 1, base_list[i][3]) for i in range(nb))
    layer_recs: list[_TachLayerRecord] = []
    for j, (box, track, tile) in enumerate(global_layers):
        px, py = placed[nb + j]
        th, tw = tile.shape[:2]
        layer_recs.append(_TachLayerRecord(box, track, tile, (px + 1, px + 1 + tw, py + 1, py + 1 + th)))

    islands: list[_TachIsland] = []
    for k, ((section, sub, selected, xy, sel_tris), (scale, (ox, oy), _, _)) in enumerate(matched):
        b_tile = bases[island_base_idx[k]]
        used = np.unique(sel_tris)
        pts_u = xy[used]
        u_base = (pts_u[:, 0] * scale - ox + b_tile.dst_x) / _SIZE
        v_base = (pts_u[:, 1] * scale - oy + b_tile.dst_y) / _SIZE
        uv4 = np.column_stack((u_base, v_base, pts_u[:, 0] - _PAGE[0] / 2.0, pts_u[:, 1] - _PAGE[1] / 2.0))
        first, last = island_ranges[k]
        islands.append(_TachIsland(section, sub, selected, uv4, first, last, scale))
    return _TachGroup(max_rpm, bases, tuple(layer_recs), tuple(islands))


# --- Live AnalogSpeed 2D rotating speedo needles (dash_needles / GAUGE_IDS["speed"] = 2) ---


@dataclass(frozen=True)
class _AnalogSpeedPlan:
    sb_key: str
    target_name: str
    max_speed_ms: float
    a0: float
    a1: float


@dataclass
class _SpeedNeedleIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    orig_xy: np.ndarray  # Canvas (x, y) matching np.unique(subsection.indices[selected])
    uv: np.ndarray  # normalized into 512x512 atlas at (dst_x, dst_y)
    scale: float
    pixels: np.ndarray  # static dial face WITHOUT the needle
    dst_x: int
    dst_y: int
    max_speed_ms: float
    a0: float
    a1: float
    pivot_canvas: tuple[float, float]
    rt_corners: tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]
    contour_quads: tuple[tuple[tuple[float, float], ...], ...]
    main_colour: tuple[int, int, int, int]
    target_name: str


def _page_max_speed(page: ET.Element) -> float | None:
    """Read FH4's `<local:DigitalGaugeConfig MaxSpeed="..."/>` (metres per second)."""
    cfgs = list(page.iter(f"{_LOCAL}DigitalGaugeConfig"))
    if len(cfgs) != 1:
        return None
    raw = cfgs[0].get("MaxSpeed")
    if raw is None:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    return val if math.isfinite(val) and val > 0.0 else None


def _parse_analog_speed_track(tr: ET.Element) -> tuple[str, float, float] | None:
    if (
        not _is_single_play(tr)
        or not _has_default_timing(tr)
        or "Duration" in tr.attrib
        or "By" in tr.attrib
        or "EasingFunction" in tr.attrib
        or tr.get("IsAdditive", "False") != "False"
        or tr.get("IsCumulative", "False") != "False"
    ):
        return None
    if tr.tag.split("}")[-1] != "DoubleAnimationUsingKeyFrames" or len(tr) < 2:
        return None
    target = next((v for k, v in tr.items() if k.endswith("TargetName")), None)
    prop = tr.get("Storyboard.TargetProperty", "")
    if not target or not (
        prop.startswith("(UIElement.RenderTransform).") and prop.endswith(".(RotateTransform.Angle)")
    ):
        return None
    parsed = [_parse_double_keyframe(kf, unit_range=False) for kf in tr]
    if any(p is None or p[2] for p in parsed):
        return None
    kfs = [(p[0], p[1]) for p in parsed if p is not None]
    if kfs[0][0] != 0.0 or kfs[-1][0] != 1.0 or any(kfs[i + 1][0] <= kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    a0, a1 = kfs[0][1], kfs[-1][1]
    if abs(a1 - a0) <= 1e-3:
        return None
    if any(abs(ai - (a0 + ti * (a1 - a0))) > _NEEDLE_LINEAR_TOL_DEG for ti, ai in kfs):
        return None
    return target, a0, a1


def _parse_analog_speed(page: ET.Element) -> _AnalogSpeedPlan | None:
    """Parse single-track linear `<StoryboardController SeekPct="{Binding AnalogSpeed}"/>` + `MaxSpeed`."""
    max_speed = _page_max_speed(page)
    if max_speed is None:
        return None
    ctrls = [c for c in page.findall(f".//{_LOCAL}StoryboardController") if c.get("SeekPct") == "{Binding AnalogSpeed}"]
    if len(ctrls) != 1:
        return None
    match = _TARGET_REF.search(ctrls[0].get("Target", ""))
    if match is None:
        return None
    sb_key = match.group(1).strip()
    sbs = [sb for sb in page.findall(f".//{_UI}Storyboard") if sb.get(f"{_X}Key") == sb_key]
    if len(sbs) != 1:
        return None
    sb = sbs[0]
    if not _is_single_play(sb) or not _has_default_timing(sb) or "Duration" in sb.attrib or len(sb) != 1:
        return None
    parsed = _parse_analog_speed_track(sb[0])
    if parsed is None:
        return None
    target_name, a0, a1 = parsed
    for other_sb in page.findall(f".//{_UI}Storyboard"):
        if other_sb is sb:
            continue
        for e in other_sb.iter():
            if next((v for k, v in e.items() if k.endswith("TargetName")), None) == target_name:
                return None
    return _AnalogSpeedPlan(sb_key, target_name, max_speed, a0, a1)


def _dp_joint_knots(pts_y: list[float], bnds: np.ndarray, i0: int, i1: int) -> list[int]:
    if i1 <= i0 + 1:
        return [i0, i1]
    t = (np.asarray(pts_y[i0 : i1 + 1], dtype=float) - pts_y[i0]) / (pts_y[i1] - pts_y[i0])
    interp = bnds[i0] + t[:, None] * (bnds[i1] - bnds[i0])
    err = np.abs(bnds[i0 : i1 + 1] - interp).max(axis=1)
    k = int(np.argmax(err))
    if float(err[k]) <= _NEEDLE_CONTOUR_TOL_PX:
        return [i0, i1]
    left = _dp_joint_knots(pts_y, bnds, i0, i0 + k)
    right = _dp_joint_knots(pts_y, bnds, i0 + k, i1)
    return left[:-1] + right


def _row_opaque_runs(mask: np.ndarray) -> list[list[tuple[int, int]]]:
    """Contiguous [x0, x1) opaque pixel runs per row of a 2D boolean mask."""
    h, w = mask.shape
    out: list[list[tuple[int, int]]] = []
    for y in range(h):
        r = mask[y]
        runs: list[tuple[int, int]] = []
        x = 0
        while x < w:
            if not r[x]:
                x += 1
                continue
            x0 = x
            while x < w and r[x]:
                x += 1
            runs.append((x0, x))
        out.append(runs)
    return out


def _extract_needle_sprite_quads(
    img: np.ndarray,
) -> tuple[list[tuple[tuple[float, float], ...]], tuple[int, int, int, int]] | None:
    """Extract coplanar sprite-space contour quads and alpha-weighted linear mean RGB from an RGBA8 sprite."""
    mask = img[..., 3] >= _NEEDLE_ALPHA_CUTOFF
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    a = img[ys, xs, 3:4].astype(float) / 255.0
    rgb_srgb = np.clip(img[ys, xs, :3].astype(float) / img[ys, xs, 3:4].astype(float), 0.0, 1.0)
    mean_lin = (fm.srgb_to_linear(rgb_srgb) * a).sum(axis=0) / a.sum()
    mean_srgb = fm.linear_to_srgb(mean_lin)
    main_col = (*tuple(int(round(float(v) * 255.0)) for v in mean_srgb), 255)
    # Scan along the longer opaque axis so both vertical and horizontal sprites simplify cleanly.
    transpose = int(xs.max() - xs.min()) > int(ys.max() - ys.min())
    work = mask.T if transpose else mask
    row_runs = _row_opaque_runs(work)
    n_rows = work.shape[0]
    quads: list[tuple[tuple[float, float], ...]] = []

    def _emit(pts: list[tuple[float, float]]) -> None:
        mapped = tuple((py, px) for px, py in pts) if transpose else tuple(pts)
        quads.append(mapped)

    y = 0
    while y < n_rows:
        runs = row_runs[y]
        if not runs:
            y += 1
            continue
        if len(runs) != 1:
            for x0, x1 in runs:
                _emit(
                    [(float(x0), float(y)), (float(x1), float(y)), (float(x1), float(y + 1)), (float(x0), float(y + 1))]
                )
            y += 1
            continue
        y1 = y + 1
        while y1 < n_rows and len(row_runs[y1]) == 1:
            y1 += 1
        pts_y = [float(y), *(ry + 0.5 for ry in range(y, y1)), float(y1)]
        bnds = np.asarray(
            [[float(row_runs[ry][0][0]), float(row_runs[ry][0][1])] for ry in (y, *range(y, y1), y1 - 1)],
            dtype=float,
        )
        knots = _dp_joint_knots(pts_y, bnds, 0, len(pts_y) - 1)
        for ka, kb in itertools.pairwise(knots):
            ya, yb = pts_y[ka], pts_y[kb]
            if yb <= ya + 1e-6:
                continue
            _emit(
                [
                    (float(bnds[ka, 0]), ya),
                    (float(bnds[ka, 1]), ya),
                    (float(bnds[kb, 1]), yb),
                    (float(bnds[kb, 0]), yb),
                ]
            )
        y = y1
    return (quads, main_col) if quads else None


def _needle_canvas_mapper(
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    rto_x: float,
    rto_y: float,
    sx: float,
    sy: float,
    tx: float,
    ty: float,
    sw: int,
    sh: int,
    ang_deg: float,
):
    piv_x = rx + rto_x * rw + tx
    piv_y = ry + rto_y * rh + ty
    rad = math.radians(ang_deg)
    ca, sa = math.cos(rad), math.sin(rad)

    def map_pt(u_px: float, v_px: float) -> tuple[float, float]:
        lx = ((u_px / sw) - rto_x) * rw * sx
        ly = ((v_px / sh) - rto_y) * rh * sy
        return piv_x + lx * ca - ly * sa, piv_y + lx * sa + ly * ca

    return (piv_x, piv_y), map_pt


def _pack_static_box(w: int, h: int, right_x: int, occupied: list[tuple[int, int, int, int]]) -> tuple[int, int] | None:
    """Pack a BC3-aligned (w, h) box inside [0, right_x) x [0, _SIZE), clear of `occupied`."""
    if w <= 0 or h <= 0 or w > right_x or h > _SIZE:
        return None
    cand_xs = sorted({0, *(ox1 for _, _, ox1, _ in occupied)})
    cand_ys = sorted({0, *(oy1 for _, _, _, oy1 in occupied)})
    for cy in cand_ys:
        if cy + h > _SIZE:
            continue
        for cx in cand_xs:
            if cx + w > right_x:
                continue
            if all(cx + w <= ox0 or cx >= ox1 or cy + h <= oy0 or cy >= oy1 for ox0, oy0, ox1, oy1 in occupied):
                return cx, cy
    return None


def _swept_disk_unchanged(
    before: np.ndarray,
    after: np.ndarray,
    crop_s: tuple[int, int, int, int],
    scale: float,
    piv: tuple[float, float],
    radius: float,
) -> bool:
    """Confirm no layer after Speedo_Needle painted pixels inside the needle's swept disk."""
    ox, oy, x_end, y_end = crop_s
    diff = np.any(before != after, axis=-1)
    if not diff.any():
        return True
    yy, xx = np.mgrid[oy:y_end, ox:x_end]
    cx = (xx + 0.5) / scale
    cy = (yy + 0.5) / scale
    inside = (cx - piv[0]) ** 2 + (cy - piv[1]) ** 2 <= (radius + 1.0 / scale) ** 2
    return not np.any(diff & inside)


def _speed_needle_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    plan: _AnalogSpeedPlan,
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    section: str,
    sub: carbin.SubSection,
    selected: np.ndarray,
    occupied: list[tuple[int, int, int, int]],
    right_limit: int,
) -> _SpeedNeedleIsland | None:
    if not _consistent_uv_winding(xy, triangles):
        return None
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    page_ctx = _page_context(page)
    for scale in (1.0, 0.5):
        ox = (math.floor(float(lo_n[0] * scale) - 1.0) // 4) * 4
        oy = (math.floor(float(lo_n[1] * scale) - 1.0) // 4) * 4
        x_end = ((math.ceil(float(hi_n[0] * scale) + 1.0) + 3) // 4) * 4
        y_end = ((math.ceil(float(hi_n[1] * scale) + 1.0) + 3) // 4) * 4
        if ox < 0 or oy < 0 or x_end > int(_PAGE[0] * scale) or y_end > int(_PAGE[1] * scale):
            continue
        tw, th = x_end - ox, y_end - oy
        dst = _pack_static_box(tw, th, right_limit, occupied)
        if dst is None:
            continue
        box_n = (int(ox / scale), int(oy / scale), int(x_end / scale), int(y_end / scale))
        crop_s = (ox, oy, x_end, y_end)
        st = _make_eval_state(
            crop_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, analog_speed_target=plan.target_name
        )
        if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None or st.post_needle_rgb is None:
            continue
        if len(st.speed_needle_hits or ()) != 1 or st.gear_blocks or st.speed_blocks:
            continue
        rx, ry, rw, rh, rto_x, rto_y, sx, sy, tx, ty, sprite = st.speed_needle_hits[0]
        extracted = _extract_needle_sprite_quads(sprite)
        if extracted is None:
            continue
        spr_quads, main_col = extracted
        sh, sw = sprite.shape[:2]
        piv, map_pt = _needle_canvas_mapper(rx, ry, rw, rh, rto_x, rto_y, sx, sy, tx, ty, sw, sh, plan.a0)
        # Pivot must lie inside the island's UV0 triangle union.
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        px_i, py_i = int(math.floor(piv[0] * scale)) - ox, int(math.floor(piv[1] * scale)) - oy
        if not (0 <= px_i < tw and 0 <= py_i < th and tri_mask[py_i, px_i]):
            continue
        contour_quads = tuple(tuple(map_pt(u, v) for u, v in q) for q in spr_quads)
        all_pts = [pt for q in contour_quads for pt in q]
        radius = max(math.hypot(pt[0] - piv[0], pt[1] - piv[1]) for pt in all_pts)
        if radius <= 1.0 or not _swept_disk_unchanged(st.post_needle_rgb, st.rgb, crop_s, scale, piv, radius):
            continue
        ys_op, xs_op = np.nonzero(sprite[..., 3] >= _NEEDLE_ALPHA_CUTOFF)
        rt_corners = (
            map_pt(float(xs_op.min()), float(ys_op.min())),
            map_pt(float(xs_op.max()) + 1.0, float(ys_op.min())),
            map_pt(float(xs_op.max()) + 1.0, float(ys_op.max()) + 1.0),
            map_pt(float(xs_op.min()), float(ys_op.max()) + 1.0),
        )
        used = np.unique(triangles)
        uv_norm = np.column_stack(
            ((xy[used, 0] * scale - ox + dst[0]) / _SIZE, (xy[used, 1] * scale - oy + dst[1]) / _SIZE)
        )
        return _SpeedNeedleIsland(
            section=section,
            subsection=sub,
            selected=selected,
            orig_xy=xy[used],
            uv=uv_norm,
            scale=scale,
            pixels=st.rgb,
            dst_x=dst[0],
            dst_y=dst[1],
            max_speed_ms=plan.max_speed_ms,
            a0=plan.a0,
            a1=plan.a1,
            pivot_canvas=piv,
            rt_corners=rt_corners,
            contour_quads=contour_quads,
            main_colour=main_col,
            target_name=plan.target_name,
        )
    return None


def _speed_needle_island(
    page, resolve, fonts, all_fonts, plan, xy, triangles, *, section, sub, selected, occupied, right_limit
) -> _SpeedNeedleIsland | None:
    try:
        return _speed_needle_island_inner(
            page,
            resolve,
            fonts,
            all_fonts,
            plan,
            xy,
            triangles,
            section=section,
            sub=sub,
            selected=selected,
            occupied=occupied,
            right_limit=right_limit,
        )
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _find_speed_needle_island(
    page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, right_limit
) -> _SpeedNeedleIsland | None:
    plan = _parse_analog_speed(page)
    if plan is None or not unclaimed:
        return None
    occupied: list[tuple[int, int, int, int]] = []
    if static_hit is not None:
        sh, sw = static_hit.pixels.shape[:2]
        occupied.append((0, 0, ((sw + 3) // 4) * 4, ((sh + 3) // 4) * 4))
    if speed_hit is not None:
        ch, cw = speed_hit.comp_pixels.shape[:2]
        occupied.append(
            (
                speed_hit.comp_dst_x,
                speed_hit.comp_dst_y,
                speed_hit.comp_dst_x + ((cw + 3) // 4) * 4,
                speed_hit.comp_dst_y + ((ch + 3) // 4) * 4,
            )
        )
    hit: _SpeedNeedleIsland | None = None
    for section, sub, selected, xy, sel_tris in unclaimed:
        ndata = _speed_needle_island(
            page,
            resolve,
            fonts,
            all_fonts,
            plan,
            xy,
            sel_tris,
            section=section,
            sub=sub,
            selected=selected,
            occupied=occupied,
            right_limit=right_limit,
        )
        if ndata is not None:
            if hit is not None:
                return None
            hit = ndata
    return hit


def _speed_needle_plane(
    section: carbin.Section, isl: _SpeedNeedleIsland
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Verify strict 3D planarity and exact planar UV->3D affine mapping for a 2D speedo needle island."""
    if not any(getattr(sub, "_source_sub", sub) is isl.subsection for sub in section.subsections):
        return None
    orig_indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
    used_verts = np.unique(orig_indices[isl.selected])
    if len(used_verts) != len(isl.orig_xy) or len(used_verts) < 3:
        return None
    pos3 = np.asarray([section.lod0_vertices[int(vi)].position for vi in used_verts], dtype=float)
    if not _is_planar_3d(pos3):
        return None
    a_mat = np.column_stack((isl.orig_xy, np.ones(len(isl.orig_xy), dtype=float)))
    coef, _, _, _ = np.linalg.lstsq(a_mat, pos3, rcond=None)
    if float(np.linalg.norm(a_mat @ coef - pos3, axis=1).max()) > _PLANAR_MAX_DEV_M:
        return None
    n_cross = np.cross(coef[0], coef[1])
    if float(np.linalg.norm(n_cross)) <= 1e-9:
        return None
    return coef, pos3.mean(axis=0), n_cross


def _needle_contour_section(
    contour_quads: tuple[tuple[tuple[float, float], ...], ...],
    colour: tuple[int, int, int, int],
    map_3d,
    towards_eye: tuple[float, float, float],
    version: int,
) -> carbin.Section:
    """Build a single-colour contoured double-sided needle carbin.Section for mats.needles."""
    pool: list[carbin.Vertex] = []
    idx: list[int] = []
    for q in contour_quads:
        base = len(pool)
        for cx, cy in q:
            pool.append(carbin.Vertex(map_3d(cx, cy), (0.0, 0.0), (0.0, 0.0), towards_eye, bytes(8)))
        idx.extend((base, base + 1, base + 2, base, base + 2, base + 3))
        idx.extend((base, base + 2, base + 1, base, base + 3, base + 2))
    sub = carbin.SubSection("dsf_needle", 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, idx)
    sub.needle_rgba = colour
    zero = (0.0, 0.0, 0.0)
    return carbin.Section("speed_min", zero, zero, zero, pool, pool, [sub], version)


def _build_speed_needle_dict(
    section: carbin.Section, isl: _SpeedNeedleIsland, eye: tuple[float, float, float] | tuple
) -> tuple[dict, carbin.Section] | None:
    plane = _speed_needle_plane(section, isl)
    if plane is None:
        return None
    coef, centre, n_cross = plane
    n_unit = n_cross / float(np.linalg.norm(n_cross))
    if len(eye) == 3 and all(math.isfinite(c) for c in eye):
        eye_dir = np.asarray(eye, dtype=float) - centre
        towards = n_unit if float(np.dot(n_unit, eye_dir)) >= 0.0 else -n_unit
    else:
        # Forza cabin faces +z toward the driver.
        towards = n_unit if n_unit[2] >= 0.0 else -n_unit
    towards_t = (float(towards[0]), float(towards[1]), float(towards[2]))
    # Positive WPF RotateTransform.Angle turns +e_x toward +e_y (right-handed about n_cross).
    # DSF gauge normal = -towards_t (into the dash); reverse=True flips that axis.
    axis_sign = 1.0 if float(np.dot(n_cross, -towards)) > 0.0 else -1.0
    reverse = bool(axis_sign * (isl.a1 - isl.a0) < 0.0)
    top_mph = isl.max_speed_ms * _MPH_PER_MS
    per_unit = abs(isl.a1 - isl.a0) / top_mph

    def map_3d(cx: float, cy: float, lift: float = 0.0) -> tuple[float, float, float]:
        p = cx * coef[0] + cy * coef[1] + coef[2] + lift * towards
        return (float(p[0]), float(p[1]), float(p[2]))

    lift = digital_dash.NEEDLE_LIFT
    needle_dict = {
        "family": "speed",
        "patch": SimpleNamespace(towards_eye=towards_t),
        "pivot": isl.pivot_canvas,
        "pivot3d": map_3d(*isl.pivot_canvas, 0.0),
        "rt": list(isl.rt_corners),
        "corners": [map_3d(cx, cy, lift) for cx, cy in isl.rt_corners],
        "colour": isl.main_colour,
        "per_unit": per_unit,
        "rest_deg": 0.0,
        "reverse": reverse,
        "top": top_mph,
    }
    rest_sec = _needle_contour_section(
        isl.contour_quads, isl.main_colour, lambda x, y: map_3d(x, y, lift), towards_t, section.version
    )
    return needle_dict, rest_sec


def _bind_speed_needle_face(
    sections: list,
    isl: _SpeedNeedleIsland,
    rgba: np.ndarray,
    quads: list,
    removed: dict[tuple[int, int], np.ndarray],
) -> tuple[int, carbin.Section | None]:
    found = _locate_island(sections, isl)
    if found is None:
        return 0, None
    si, ui = found
    section = sections[si]
    sub = section.subsections[ui]
    if _speed_needle_plane(section, isl) is None:
        return 0, None
    indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
    vertices = np.unique(indices[isl.selected])
    visible = np.asarray(sub.indices).reshape(-1, 3)
    keep = np.isin(visible[:, 0], vertices)
    if not keep.any():
        return 0, None
    prev = removed.get((si, ui))
    removed[si, ui] = keep if prev is None else (prev | keep)
    chosen = visible[keep]
    used, local = np.unique(chosen, return_inverse=True)
    corners = [section.lod0_vertices[i].position for i in used]
    quads.append(
        digital_dash.Quad(
            corners,
            isl.uv[np.searchsorted(vertices, used)],
            digital_dash.STATIC,
            local.reshape(-1, 3).tolist(),
            single_sided=True,
        )
    )
    h, w = isl.pixels.shape[:2]
    rgba[isl.dst_y : isl.dst_y + h, isl.dst_x : isl.dst_x + w, :3] = isl.pixels
    return len(chosen), section


def _find_tach_group(
    page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, speed_needle_hit, right_limit
) -> _TachGroup | None:
    tach_plan = _parse_tach_plan(page)
    if tach_plan is None or not unclaimed:
        return None
    reserved_y = 0
    if static_hit is not None:
        reserved_y = max(reserved_y, ((static_hit.pixels.shape[0] + 3) // 4) * 4)
    if speed_hit is not None:
        reserved_y = max(reserved_y, ((speed_hit.comp_dst_y + speed_hit.comp_pixels.shape[0] + 3) // 4) * 4)
    if speed_needle_hit is not None:
        reserved_y = max(reserved_y, ((speed_needle_hit.dst_y + speed_needle_hit.pixels.shape[0] + 3) // 4) * 4)
    for max_scale in (1.0, 0.5):
        matched = []
        for item in unclaimed:
            _, _, _, xy, sel_tris = item
            tdata = _tach_island(page, resolve, fonts, all_fonts, tach_plan, xy, sel_tris, max_scale=max_scale)
            if tdata is not None:
                matched.append((item, tdata))
        if not matched:
            return None
        group = _pack_tach_group(matched, tach_plan.max_rpm, right_limit=right_limit, reserved_y=reserved_y)
        if group is not None:
            return group
    return None


def _blit_padded_rgb(rgba: np.ndarray, dst_x: int, dst_y: int, rgb: np.ndarray) -> None:
    """Blit RGB tile at (dst_x, dst_y) inside BC3-aligned block [dst_x-1, dst_x-1+cw) x [dst_y-1, dst_y-1+ch)."""
    th, tw = rgb.shape[:2]
    cw, ch = ((tw + 5) // 4) * 4, ((th + 5) // 4) * 4
    padded = np.pad(rgb, ((1, ch - th - 1), (1, cw - tw - 1), (0, 0)), mode="edge")
    rgba[dst_y - 1 : dst_y - 1 + ch, dst_x - 1 : dst_x - 1 + cw, :3] = padded


def _blit_padded_rgba(rgba: np.ndarray, dst_x: int, dst_y: int, tile: np.ndarray) -> None:
    """Blit RGBA tile at (dst_x, dst_y) inside BC3-aligned block with edge padding on all 4 channels."""
    th, tw = tile.shape[:2]
    cw, ch = ((tw + 5) // 4) * 4, ((th + 5) // 4) * 4
    padded = np.pad(tile, ((1, ch - th - 1), (1, cw - tw - 1), (0, 0)), mode="edge")
    rgba[dst_y - 1 : dst_y - 1 + ch, dst_x - 1 : dst_x - 1 + cw] = padded


def _bind_tach(
    sections: list,
    tach: _TachGroup,
    rgba: np.ndarray,
    quads: list,
    removed: dict[tuple[int, int], np.ndarray],
) -> tuple[int, int, list[dash_tracks.Track], list[tuple]]:
    tach_tris = 0
    bound_islands = 0
    for isl in tach.islands:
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
        code = 1 + isl.first_layer + dash_tracks.ROW * isl.last_layer
        quads.append(
            digital_dash.Quad(
                corners,
                isl.uv4[np.searchsorted(vertices, used)].tolist(),
                (-code, 0),
                local.reshape(-1, 3).tolist(),
                single_sided=True,
            )
        )
        tach_tris += len(chosen)
        bound_islands += 1
    if not tach_tris:
        return 0, 0, [], []
    for base in tach.bases:
        _blit_padded_rgb(rgba, base.dst_x, base.dst_y, base.pixels)
    tracks: list[dash_tracks.Track] = []
    layers_meta: list[tuple] = []
    for i, rec in enumerate(tach.layers):
        a, _, c, _ = rec.uv_rect
        _blit_padded_rgba(rgba, a, c, rec.tile)
        if rec.track not in tracks:
            tracks.append(rec.track)
        tidx = tracks.index(rec.track)
        data = bytearray(rec.track.pack())
        struct.pack_into("<4H", data, 52, *rec.box)
        struct.pack_into("<4H", data, dash_tracks.HALF + 52, *rec.uv_rect)
        xx, yy = (i % 2) * 256, (i // 2) * dash_tracks.BLOCK
        rgba[yy : yy + dash_tracks.BLOCK, xx : xx + 256, 3] = np.repeat(np.frombuffer(data, np.uint8), 2)
        layers_meta.append((rec.box, rec.uv_rect, tidx))
    return tach_tris, bound_islands, tracks, layers_meta


@dataclass
class Panel:
    static: _StaticIsland | None = None
    gears: tuple[_GearIsland, ...] = ()
    speed: _SpeedIsland | None = None
    speed_needle: _SpeedNeedleIsland | None = None
    tach: _TachGroup | None = None

    @property
    def gear(self) -> _GearIsland | None:
        return self.gears[0] if self.gears else None

    @property
    def image(self) -> str | None:
        return self.static.image if self.static is not None else None

    def provides(self, static_sections: dict[str, carbin.Section]) -> tuple[str, ...]:
        """Return live digital-digit gauge readouts this panel provides (checked before VO3D p605 patching)."""
        if self.speed is not None:
            section = static_sections.get(self.speed.section)
            if (
                section is not None
                and any(getattr(sub, "_source_sub", sub) is self.speed.subsection for sub in section.subsections)
                and _slice_speed_island(section, self.speed) is not None
            ):
                return ("speed",)
        return ()

    def bind_gauges(self, fit) -> None:
        """Bind any live 2D AnalogSpeed needle into `fit.gauges` / `fit.calibration` via `dash_needles`."""
        if self.speed_needle is None or "speed" in fit.gauges:
            return
        section = fit.static.get(self.speed_needle.section)
        if section is None:
            return
        built = _build_speed_needle_dict(section, self.speed_needle, fit.eye)
        if built is None:
            return
        needle_dict, rest_sec = built
        from dsfforza.convert.cockpit.displays import dash_needles

        (g, cal) = dash_needles(SimpleNamespace(needles=[needle_dict]), section.version)[0]
        g = replace(g, rest=rest_sec)
        cal.source = _NEEDLE_SOURCE
        fit.gauges["speed"] = g
        fit.calibration["speed"] = cal

    def _speed_needle_active(self, fit) -> bool:
        if self.speed_needle is None or "speed" in getattr(fit, "unturned", ()):
            return False
        return "speed" in fit.gauges and getattr(fit.calibration.get("speed"), "source", None) == _NEEDLE_SOURCE

    def bind(self, fit, sections, *, vo3d_data: bytes | None = None, place=None):
        """Move only surviving faces of verified islands to the digital draw."""
        active_gears = self.gears if (self.gears and _valid_dsf_gearbox(vo3d_data)) else ()
        active_needle = self.speed_needle if self._speed_needle_active(fit) else None
        islands: list[_StaticIsland | _GearIsland] = [
            *([self.static] if self.static is not None else []),
            *active_gears,
        ]
        if not islands and self.speed is None and active_needle is None and self.tach is None:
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
        needle_tris, needle_sec = (
            _bind_speed_needle_face(sections, active_needle, rgba, quads, removed)
            if active_needle is not None
            else (0, None)
        )
        plan_needles: list[dict] = []
        if needle_tris and active_needle is not None and needle_sec is not None:
            built = _build_speed_needle_dict(needle_sec, active_needle, fit.eye)
            if built is not None:
                plan_needles.append(built[0])
        tach_tris, bound_tach_islands, tach_tracks, tach_layers = (
            _bind_tach(sections, self.tach, rgba, quads, removed) if self.tach is not None else (0, 0, [], [])
        )
        if not quads:
            return fit
        _strip_moved_faces(sections, removed)
        _clip_backing_faces(sections, quads, fit, vo3d_data=vo3d_data, place=place)
        plan = digital_dash.DigitalPlan(
            _SIZE,
            _SIZE,
            bytearray(rgba.tobytes()),
            quads,
            needles=plan_needles,
            tracks=tach_tracks,
            layers=tach_layers,
        )
        report = _build_report(
            self.static,
            bound_gears,
            self.speed,
            active_needle if needle_tris else None,
            self.tach,
            static_tris,
            gear_tris,
            speed_tris,
            needle_tris,
            tach_tris,
            bound_tach_islands,
        )
        return replace(
            fit,
            digital_plan=plan,
            digital_displays=report,
            digital=fit.digital + static_tris + gear_tris + speed_tris + needle_tris + tach_tris,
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


@dataclass(frozen=True)
class _BackingSlab:
    origins: np.ndarray  # (5, 3) inward plane points: 3 eye-edge planes + front + back
    normals: np.ndarray  # (5, 3) unit inward plane normals
    bmin: np.ndarray  # (3,) world-space AABB min
    bmax: np.ndarray  # (3,) world-space AABB max
    quad_normal: np.ndarray  # (3,) unit area-weighted quad normal toward eye


def _backing_camera_eyes(eye_or_fit, vo3d_data: bytes | None) -> tuple[np.ndarray, tuple[np.ndarray, ...]] | None:
    """Resolve rest cockpit eye plus host camera-envelope eyes (VO3D p542 speed advance, p583 right look)."""
    if hasattr(eye_or_fit, "eye") or hasattr(eye_or_fit, "camera"):
        raw_eye = getattr(eye_or_fit, "camera", None) or getattr(eye_or_fit, "eye", None)
        fit_eye = getattr(eye_or_fit, "eye", None) if getattr(eye_or_fit, "camera", None) else None
    else:
        raw_eye = eye_or_fit
        fit_eye = None
    if raw_eye is None or len(raw_eye) != 3:
        return None
    eye = np.asarray(raw_eye, dtype=np.float64)
    if not np.all(np.isfinite(eye)):
        return None
    extras: list[np.ndarray] = []
    if fit_eye is not None and len(fit_eye) == 3:
        fe = np.asarray(fit_eye, dtype=np.float64)
        if np.all(np.isfinite(fe)) and float(np.linalg.norm(fe - eye)) > _BACKING_F32_TOL:
            extras.append(fe)
    if vo3d_data is not None:
        from dsfforza.formats.vo3d import VO3D

        try:
            v = VO3D.parse(vo3d_data)
            p542 = float(v.get(542) or 0.0)
            p583 = float(v.get(583) or 0.0)
        except (ValueError, KeyError, TypeError, struct.error):
            p542 = p583 = 0.0
        for advance in (p542, p583):
            if advance > 0.0:
                # Forza forward is -Z (DSF +Z); see cockpit/visibility.py:cull_offsets.
                extras.append(eye + np.array((0.0, 0.0, -advance), dtype=np.float64))
    return eye, tuple(extras)


def _tri_max_cos_view(d0: np.ndarray, d1: np.ndarray, d2: np.ndarray, dn: np.ndarray, ek: np.ndarray) -> float:
    """Exact upper bound on dn · (ek - p) / |ek - p| for p in triangle (d0, d1, d2)
    expanded by _DSF_QUANT_PAIR in-plane (accounting for int16 display vertex rounding)."""
    h = float(np.dot(dn, ek - d0))
    if h <= _BACKING_F32_TOL:
        return 0.0
    foot = ek - h * dn
    # Inside-triangle test in the plane of (d0, d1, d2): if `foot` is inside, max cos = 1.0.
    s0 = float(np.dot(np.cross(d1 - d0, foot - d0), dn))
    s1 = float(np.dot(np.cross(d2 - d1, foot - d1), dn))
    s2 = float(np.dot(np.cross(d0 - d2, foot - d2), dn))
    if (s0 >= 0.0 and s1 >= 0.0 and s2 >= 0.0) or (s0 <= 0.0 and s1 <= 0.0 and s2 <= 0.0):
        return 1.0
    min_d = float("inf")
    for va, vb in ((d0, d1), (d1, d2), (d2, d0)):
        ab = vb - va
        ab2 = float(np.dot(ab, ab))
        t = 0.0 if ab2 <= _BACKING_MIN_AREA_M2 else max(0.0, min(1.0, float(np.dot(foot - va, ab)) / ab2))
        d = float(np.linalg.norm(foot - (va + t * ab)))
        min_d = min(min_d, d)
    return h / math.hypot(h, max(0.0, min_d - _DSF_QUANT_PAIR))


def _slab_extra_pad(
    verts: tuple[np.ndarray, ...],
    dn: np.ndarray,
    inward: np.ndarray,
    eye: np.ndarray,
    extra_eyes: tuple[np.ndarray, ...],
    z_n_req: float,
    floor: float = 0.0,
) -> float:
    pad = floor
    for ek in extra_eyes:
        for dv in verts:
            h = float(np.dot(dn, ek - dv))
            if h <= _BACKING_F32_TOL:
                continue
            ray = dv - ek
            rl = float(np.linalg.norm(ray))
            if rl > _BACKING_F32_TOL:
                cos_ek = h / rl
                d_ray = min(
                    z_n_req / max(cos_ek, _F32_EPS), _BACKING_SAFE_DEPTH + _DSF_QUANT_PAIR / max(cos_ek, _F32_EPS)
                )
                p_back = dv + (d_ray / rl) * ray
                pad = max(pad, -float(np.dot(p_back - eye, inward)))
    return pad


def _slab_bevel_planes(
    corners: tuple[np.ndarray, np.ndarray, np.ndarray],
    dn: np.ndarray,
    side_normals: list[np.ndarray],
    side_pads: list[float],
    eye: np.ndarray,
    extra_eyes: tuple[np.ndarray, ...],
    z_n_req: float,
) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Corner bevel planes whenever an offset corner miter exceeds the right-angle miter sqrt(2)*pad:
    - both adjacent edges expanded: angle < 90 deg (dot(sn_prev, sn_next) < 0)
    - one adjacent edge expanded:   angle < 45 deg (dot(sn_prev, sn_next) < -sqrt(1/2))
    Clamps unbounded spikes on sliver display triangles (e.g. POR_911TurboS_14) to <= pad while
    preserving the full Minkowski quantization + camera radius around every display vertex."""
    bevel_origins: list[np.ndarray] = []
    bevel_normals: list[np.ndarray] = []
    for k in range(3):
        prev_i = (k - 1) % 3
        p_prev, p_next = side_pads[prev_i], side_pads[k]
        if p_prev <= 0.0 and p_next <= 0.0:
            continue
        sn_prev, sn_next = side_normals[prev_i], side_normals[k]
        limit = 0.0 if (p_prev > 0.0 and p_next > 0.0) else -_BACKING_FACE_COS_MIN
        if float(np.dot(sn_prev, sn_next)) >= limit:
            continue
        b = sn_prev + sn_next
        bl = float(np.linalg.norm(b))
        if bl <= _BACKING_MIN_AREA_M2:
            continue
        b /= bl
        b_pad = _slab_extra_pad((corners[k],), dn, b, eye, extra_eyes, z_n_req, floor=max(p_prev, p_next))
        bevel_origins.append(eye - b_pad * b)
        bevel_normals.append(b)
    return bevel_origins, bevel_normals


def _tri_backing_slab(
    d0: np.ndarray,
    d1: np.ndarray,
    d2: np.ndarray,
    eye: np.ndarray,
    quad_normal: np.ndarray,
    extra_eyes: tuple[np.ndarray, ...] = (),
    expand_edges: tuple[bool, bool, bool] = (True, True, True),
) -> _BackingSlab | None:
    dn = np.cross(d1 - d0, d2 - d0)
    dl = float(np.linalg.norm(dn))
    if dl <= _BACKING_MIN_AREA_M2:
        return None
    dn /= dl
    to_eye = eye - (d0 + d1 + d2) / 3.0
    eye_dist = float(np.linalg.norm(to_eye))
    if eye_dist <= _BACKING_F32_TOL:
        return None
    cos_view = float(np.dot(dn, to_eye / eye_dist))
    if cos_view < 0.0:
        dn = -dn
        cos_view = -cos_view
        d1, d2 = d2, d1
        expand_edges = (expand_edges[2], expand_edges[1], expand_edges[0])
    if cos_view <= _F32_EPS:
        return None
    front_eyes = [ek for ek in (eye, *extra_eyes) if float(np.dot(dn, ek - d0)) > _BACKING_F32_TOL]
    if not front_eyes:
        return None
    cos_max = max(_tri_max_cos_view(d0, d1, d2, dn, ek) for ek in front_eyes)
    # Exact normal-plane depth guaranteeing quantized ray depth >= SHEET_SAFE_DEPTH from every
    # eye in `front_eyes` under worst-case opposing int16 rounding (_DSF_QUANT_PAIR along `dn`
    # is NOT shrunk by cos_max): z_n_unquantized - _DSF_QUANT_PAIR >= SHEET_SAFE_DEPTH * cos_max.
    z_n_req = _BACKING_SAFE_DEPTH * cos_max + _DSF_QUANT_PAIR
    d_ray_eye = z_n_req / max(cos_view, _F32_EPS)
    # Worst-case opposing int16 quantization drift across a frustum side plane pivoting at `eye`:
    # display edge vertex moves <= Q_HALF (amplified by 1 + D/L at depth D), backing vertex <= Q_HALF.
    q_side_pad = _DSF_QUANT_PAIR * (1.0 + d_ray_eye / (2.0 * eye_dist))
    side_origins = []
    side_normals = []
    side_pads = []
    max_pad = q_side_pad
    for (va, vb, opp), expand in zip(((d0, d1, d2), (d1, d2, d0), (d2, d0, d1)), expand_edges, strict=True):
        sn = np.cross(vb - eye, va - eye)
        if float(np.dot(sn, opp - eye)) < 0.0:
            sn = -sn
        nl = float(np.linalg.norm(sn))
        if nl <= _BACKING_MIN_AREA_M2:
            return None
        sn /= nl
        pad = q_side_pad + _slab_extra_pad((va, vb), dn, sn, eye, extra_eyes, z_n_req) if expand else 0.0
        max_pad = max(max_pad, pad)
        side_origins.append(eye - pad * sn)
        side_normals.append(sn)
        side_pads.append(pad)
    bevel_origins, bevel_normals = _slab_bevel_planes(
        (d0, d1, d2), dn, side_normals, side_pads, eye, extra_eyes, z_n_req
    )
    o_front = d0 + _BACKING_F32_TOL * dn
    o_back = d0 - z_n_req * dn
    origins = np.array((*side_origins, *bevel_origins, o_front, o_back), dtype=np.float64)
    normals = np.array((*side_normals, *bevel_normals, -dn, dn), dtype=np.float64)
    bmin, bmax = _slab_exact_aabb(origins, normals, (d0, d1, d2), max_pad + _DSF_QUANT_PAIR)
    return _BackingSlab(origins, normals, bmin, bmax, quad_normal)


def _slab_exact_aabb(
    origins: np.ndarray,
    normals: np.ndarray,
    fallback_pts: tuple[np.ndarray, ...],
    fallback_pad: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Exact conservative AABB of the expanded slab polyhedron
    {x : normals @ (x - origins) >= -_BACKING_F32_TOL} via exact 3-plane vertex intersections
    on the front and back planes (<= 30 3x3 Cramer solves; exact at any steep tilt angle)."""
    m = len(normals)
    n_side = m - 2
    rhs = (origins * normals).sum(axis=1) - _BACKING_F32_TOL
    verts: list[np.ndarray] = []
    for fb in (m - 2, m - 1):
        n2, r2 = normals[fb], float(rhs[fb])
        for i in range(n_side):
            n0, r0 = normals[i], float(rhs[i])
            for j in range(i + 1, n_side):
                n1, r1 = normals[j], float(rhs[j])
                c12 = np.cross(n1, n2)
                det = float(np.dot(n0, c12))
                if abs(det) <= _BACKING_MIN_AREA_M2:
                    continue
                x = (r0 * c12 + r1 * np.cross(n2, n0) + r2 * np.cross(n0, n1)) / det
                if np.all(normals @ x >= rhs - _BACKING_F32_TOL):
                    verts.append(x)
    if verts:
        arr = np.asarray(verts, dtype=np.float64)
        return arr.min(axis=0) - _BACKING_F32_TOL, arr.max(axis=0) + _BACKING_F32_TOL
    fb_arr = np.asarray(fallback_pts, dtype=np.float64)
    return fb_arr.min(axis=0) - fallback_pad, fb_arr.max(axis=0) + fallback_pad


def _quad_backing_slabs(quads: list, eye: np.ndarray, extra_eyes: tuple[np.ndarray, ...] = ()) -> list[_BackingSlab]:
    # Detect internal shared edges geometrically across all quads (unwelded multi-segment
    # displays like MAZ_RX8R3_11 duplicate corner vertices across segments and across quads).
    geom = _GeomPointRegistry()
    raw_tris: list[tuple[np.ndarray, np.ndarray, np.ndarray, int, int, int, np.ndarray]] = []
    edge_counts: dict[tuple[int, int], int] = {}
    for quad in quads:
        q_tris = quad.triangles()
        if not q_tris:
            continue
        pts = np.asarray(quad.corners, dtype=np.float64)
        tri3 = pts[np.asarray(q_tris, dtype=np.intp)]
        nsum = np.cross(tri3[:, 1] - tri3[:, 0], tri3[:, 2] - tri3[:, 0]).sum(axis=0)
        nlen = float(np.linalg.norm(nsum))
        if nlen <= _BACKING_MIN_AREA_M2:
            continue
        q_n = nsum / nlen
        if float(np.dot(q_n, eye - pts.mean(axis=0))) < 0.0:
            q_n = -q_n
        gids = [geom.intern(p) for p in pts]
        for i, j, k in q_tris:
            gi, gj, gk = gids[i], gids[j], gids[k]
            if len({gi, gj, gk}) < 3:
                continue
            raw_tris.append((pts[i], pts[j], pts[k], gi, gj, gk, q_n))
            for gu, gv in ((gi, gj), (gj, gk), (gk, gi)):
                ek = (gu, gv) if gu < gv else (gv, gu)
                edge_counts[ek] = edge_counts.get(ek, 0) + 1
    slabs: list[_BackingSlab] = []
    for d0, d1, d2, gi, gj, gk, q_n in raw_tris:
        exp = (
            edge_counts[(gi, gj) if gi < gj else (gj, gi)] == 1,
            edge_counts[(gj, gk) if gj < gk else (gk, gj)] == 1,
            edge_counts[(gk, gi) if gk < gi else (gi, gk)] == 1,
        )
        slab = _tri_backing_slab(d0, d1, d2, eye, q_n, extra_eyes, expand_edges=exp)
        if slab is not None:
            slabs.append(slab)
    return slabs


def _split_bary_poly(
    poly: list[np.ndarray], planes: np.ndarray
) -> tuple[list[list[np.ndarray]], list[np.ndarray] | None]:
    """Partition a convex polygon against a 5-plane slab in barycentric coordinates:
    returns (outside_pieces, inside_piece_or_None). Leaves a miss untouched."""
    eps = _BACKING_CLIP_EPS
    inside = poly
    pieces: list[list[np.ndarray]] = []
    for plane in planes:
        outside: list[np.ndarray] = []
        rest: list[np.ndarray] = []
        for i, end in enumerate(inside):
            start = inside[i - 1]
            a = float(start @ plane)
            b = float(end @ plane)
            if (a < -eps and b > eps) or (b < -eps and a > eps):
                cut = start + (end - start) * (a / (a - b))
                outside.append(cut)
                rest.append(cut)
            if b <= eps:
                outside.append(end)
            if b >= -eps:
                rest.append(end)
        if len(rest) < 3 or not any(float(v @ plane) > eps for v in rest):
            return [poly], None
        if len(outside) >= 3 and any(float(v @ plane) < -eps for v in outside):
            pieces.append(outside)
        inside = rest
    return pieces, inside


def _bary_poly_area(poly: list[np.ndarray], tri_area: float) -> float:
    if len(poly) < 3:
        return 0.0
    acc = 0.0
    n = len(poly)
    for i in range(n):
        u, v = poly[i], poly[(i + 1) % n]
        acc += float(u[0] * v[1] - v[0] * u[1])
    return abs(acc) * tri_area


def _blend_quat_one(quats: np.ndarray, weights: np.ndarray, dtype) -> np.ndarray:
    q_raw = quats.astype(np.float64)
    ref = q_raw[0]
    aligned = [ref]
    for qi in q_raw[1:]:
        aligned.append(-qi if float(np.dot(ref, qi)) < 0.0 else qi)
    blended = weights @ np.asarray(aligned, dtype=np.float64)
    ql = float(np.linalg.norm(blended))
    if ql > _F64_EPS:
        unit = blended / ql
    else:
        rlen = float(np.linalg.norm(ref))
        unit = ref / rlen if rlen > _F64_EPS else ref
    if np.issubdtype(dtype, np.integer):
        scale = float(np.iinfo(dtype).max)
        return np.clip(np.rint(unit * scale), -scale, scale).astype(dtype)
    return unit.astype(dtype)


def _quat_match(q1: np.ndarray, q2: np.ndarray, dtype) -> bool:
    if np.issubdtype(dtype, np.integer):
        return bool(np.array_equal(q1, q2) or np.array_equal(q1, -q2))
    d1 = q1.astype(np.float64)
    d2 = q2.astype(np.float64)
    n1 = float(np.linalg.norm(d1))
    n2 = float(np.linalg.norm(d2))
    if n1 <= _F64_EPS or n2 <= _F64_EPS:
        return bool(np.allclose(d1, d2, atol=_BACKING_F32_TOL))
    return abs(float(np.dot(d1, d2))) / (n1 * n2) >= 1.0 - _BACKING_F32_TOL


class _GeomPointRegistry:
    """Cockpit-wide geometric position registry separating 3D position identity from per-vertex attributes."""

    def __init__(self) -> None:
        self._cell = _BACKING_F32_TOL * 2.0
        self._grid: dict[tuple[int, int, int], list[int]] = {}
        self.pos: list[np.ndarray] = []

    def intern(self, p: np.ndarray) -> int:
        inv = 1.0 / self._cell
        cx, cy, cz = math.floor(p[0] * inv), math.floor(p[1] * inv), math.floor(p[2] * inv)
        tol2 = _BACKING_F32_TOL * _BACKING_F32_TOL
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for gid in self._grid.get((cx + dx, cy + dy, cz + dz), ()):
                        d = self.pos[gid] - p
                        if float(np.dot(d, d)) <= tol2:
                            return gid
        gid = len(self.pos)
        self.pos.append(np.asarray(p, dtype=np.float64).copy())
        self._grid.setdefault((cx, cy, cz), []).append(gid)
        return gid


def _extract_pool_arrays(pool):
    """Extract (pos, nrm, uv0, uv1, ao, extra_arr, extra_bytes, quats) from a lazy _VertexPool or list[Vertex]."""
    quats = getattr(pool, "quaternions", None)
    if isinstance(pool, carbin._VertexPool) and pool._items is None and pool._arrays is not None:
        pos_a, nrm_a, uv0_a, uv1_a, ao_a = pool._arrays
        return pos_a, nrm_a, uv0_a, uv1_a, ao_a, pool._extra_arr, None, quats
    pos_a = np.array([v.position for v in pool], dtype=np.float64)
    nrm_a = np.array([v.normal for v in pool], dtype=np.float64)
    uv0_a = np.array([v.uv0 for v in pool], dtype=np.float64) if pool and pool[0].uv0 else None
    uv1_a = np.array([v.uv1 for v in pool], dtype=np.float64) if pool and pool[0].uv1 else None
    extra_b = [v.extra for v in pool]
    ao_a = np.array([e[0] if e else 0 for e in extra_b], dtype=np.uint8) if any(extra_b) else None
    return pos_a, nrm_a, uv0_a, uv1_a, ao_a, None, extra_b, quats


class _BackingSectionPool:
    """Attribute-preserving vertex pool for one section backed by the global geometric registry."""

    def __init__(self, pool, geom: _GeomPointRegistry) -> None:
        self.pool = pool
        self.geom = geom
        pos_a, nrm_a, uv0_a, uv1_a, ao_a, extra_arr, extra_b, quats = _extract_pool_arrays(pool)
        self.base_vcount = len(pos_a)
        self.base_pos = pos_a
        self.base_nrm = nrm_a
        self.base_uv0 = uv0_a
        self.base_uv1 = uv1_a
        self.base_ao = ao_a
        self.base_extra_arr = extra_arr
        self.base_extra_bytes = extra_b
        self.base_quats = quats
        self.added_pos: list[np.ndarray] = []
        self.added_nrm: list[np.ndarray] = []
        self.added_uv0: list[np.ndarray] = []
        self.added_uv1: list[np.ndarray] = []
        self.added_ao: list[int] = []
        self.added_extra_row: list[np.ndarray] = []
        self.added_extra_bytes: list[bytes] = []
        self.added_quats: list[np.ndarray] = []
        self.vid_gid: dict[int, int] = {}
        self.by_gid: dict[int, list[int]] = {}
        self.deep_map: dict[int, int] = {}

    def vpos(self, vid: int) -> np.ndarray:
        return self.base_pos[vid] if vid < self.base_vcount else self.added_pos[vid - self.base_vcount]

    def vnrm(self, vid: int) -> np.ndarray:
        return self.base_nrm[vid] if vid < self.base_vcount else self.added_nrm[vid - self.base_vcount]

    def vuv0(self, vid: int) -> np.ndarray | None:
        if self.base_uv0 is None:
            return None
        return self.base_uv0[vid] if vid < self.base_vcount else self.added_uv0[vid - self.base_vcount]

    def vuv1(self, vid: int) -> np.ndarray | None:
        if self.base_uv1 is None:
            return None
        return self.base_uv1[vid] if vid < self.base_vcount else self.added_uv1[vid - self.base_vcount]

    def vao(self, vid: int) -> int | None:
        if self.base_ao is None:
            return None
        return int(self.base_ao[vid]) if vid < self.base_vcount else self.added_ao[vid - self.base_vcount]

    def vextra_tail(self, vid: int) -> bytes:
        if self.base_extra_arr is not None:
            row = self.base_extra_arr[vid] if vid < self.base_vcount else self.added_extra_row[vid - self.base_vcount]
            return row[1:].tobytes() if len(row) > 1 else b""
        if self.base_extra_bytes is not None:
            b = self.base_extra_bytes[vid] if vid < self.base_vcount else self.added_extra_bytes[vid - self.base_vcount]
            return b[1:] if len(b) > 1 else b""
        return b""

    def vquat(self, vid: int) -> np.ndarray | None:
        if self.base_quats is None:
            return None
        return self.base_quats[vid] if vid < self.base_vcount else self.added_quats[vid - self.base_vcount]

    def gid_of(self, vid: int) -> int:
        gid = self.vid_gid.get(vid)
        if gid is None:
            gid = self.geom.intern(self.vpos(vid))
            self.vid_gid[vid] = gid
            bucket = self.by_gid.setdefault(gid, [])
            if vid not in bucket:
                bucket.append(vid)
        return gid

    def _attrs_match(
        self,
        vid: int,
        nrm: np.ndarray,
        uv0: np.ndarray | None,
        uv1: np.ndarray | None,
        ao: int | None,
        extra_tail: bytes,
        quat: np.ndarray | None,
    ) -> bool:
        if ao is not None and self.vao(vid) != ao:
            return False
        if self.vextra_tail(vid) != extra_tail:
            return False
        if uv0 is not None and float(np.linalg.norm(self.vuv0(vid) - uv0)) > _BACKING_F32_TOL:
            return False
        if uv1 is not None and float(np.linalg.norm(self.vuv1(vid) - uv1)) > _BACKING_F32_TOL:
            return False
        en = self.vnrm(vid)
        enl = float(np.linalg.norm(en))
        if enl > _F64_EPS and float(np.dot(en / enl, nrm)) < 1.0 - _BACKING_F32_TOL:
            return False
        return quat is None or _quat_match(self.vquat(vid), quat, self.base_quats.dtype)

    def _append_vertex(
        self,
        pos: np.ndarray,
        nrm: np.ndarray,
        uv0: np.ndarray | None,
        uv1: np.ndarray | None,
        ao: int | None,
        extra_src_vid: int,
        quat: np.ndarray | None,
        gid: int | None,
    ) -> int:
        vid = self.base_vcount + len(self.added_pos)
        self.added_pos.append(pos)
        self.added_nrm.append(nrm)
        if self.base_uv0 is not None:
            self.added_uv0.append(uv0)
        if self.base_uv1 is not None:
            self.added_uv1.append(uv1)
        if self.base_ao is not None:
            self.added_ao.append(ao)
        if self.base_extra_arr is not None:
            row = (
                self.base_extra_arr[extra_src_vid]
                if extra_src_vid < self.base_vcount
                else self.added_extra_row[extra_src_vid - self.base_vcount]
            ).copy()
            if ao is not None and len(row) > 0:
                row[0] = ao
            self.added_extra_row.append(row)
        elif self.base_extra_bytes is not None:
            src_b = (
                self.base_extra_bytes[extra_src_vid]
                if extra_src_vid < self.base_vcount
                else self.added_extra_bytes[extra_src_vid - self.base_vcount]
            )
            self.added_extra_bytes.append(bytes([ao]) + src_b[1:] if src_b and ao is not None else src_b)
        if self.base_quats is not None:
            self.added_quats.append(quat)
        if gid is not None:
            self.vid_gid[vid] = gid
            self.by_gid.setdefault(gid, []).append(vid)
        return vid

    def _interp_and_intern(self, src_vids: tuple[int, ...], weights: np.ndarray, gid: int | None = None) -> int:
        if gid is None:
            p_raw = weights @ np.array([self.vpos(v) for v in src_vids], dtype=np.float64)
            gid = self.geom.intern(p_raw)
        n_raw = weights @ np.array([self.vnrm(v) for v in src_vids], dtype=np.float64)
        nl = float(np.linalg.norm(n_raw))
        nrm = n_raw / nl if nl > _F64_EPS else self.vnrm(src_vids[0])
        uv0 = (
            weights @ np.array([self.vuv0(v) for v in src_vids], dtype=np.float64)
            if self.base_uv0 is not None
            else None
        )
        uv1 = (
            weights @ np.array([self.vuv1(v) for v in src_vids], dtype=np.float64)
            if self.base_uv1 is not None
            else None
        )
        ao = (
            max(0, min(255, round(float(weights @ np.array([self.vao(v) for v in src_vids], dtype=np.float64)))))
            if self.base_ao is not None
            else None
        )
        extra_tail = self.vextra_tail(src_vids[0])
        quat = (
            _blend_quat_one(np.array([self.vquat(v) for v in src_vids]), weights, self.base_quats.dtype)
            if self.base_quats is not None
            else None
        )
        for existing in self.by_gid.get(gid, ()):
            if self._attrs_match(existing, nrm, uv0, uv1, ao, extra_tail, quat):
                return existing
        return self._append_vertex(self.geom.pos[gid].copy(), nrm, uv0, uv1, ao, src_vids[0], quat, gid)

    def surface_vertex(self, tri_idx: tuple[int, int, int], w: np.ndarray) -> int:
        for corner in range(3):
            if w[corner] >= 1.0 - _BACKING_F32_TOL:
                vid = tri_idx[corner]
                self.gid_of(vid)
                return vid
        return self._interp_and_intern(tri_idx, w)

    def edge_split_vertex(self, e0: int, e1: int, t: float, gid: int) -> int:
        return self._interp_and_intern((e0, e1), np.array((1.0 - t, t), dtype=np.float64), gid=gid)

    def deep_vertex(self, vid: int, eye: np.ndarray, slabs: list[_BackingSlab] = ()) -> int:
        cached = self.deep_map.get(vid)
        if cached is not None:
            return cached
        p = self.vpos(vid)
        ray = p - eye
        rl = float(np.linalg.norm(ray))
        if rl > _BACKING_F32_TOL:
            u_ray = ray / rl
            shift = _BACKING_RECESS_DEPTH + 2.0 * _BACKING_F32_TOL
            for slab in slabs:
                if (
                    p[0] < slab.bmin[0]
                    or p[0] > slab.bmax[0]
                    or p[1] < slab.bmin[1]
                    or p[1] > slab.bmax[1]
                    or p[2] < slab.bmin[2]
                    or p[2] > slab.bmax[2]
                ):
                    continue
                if np.all(np.einsum("pc,pc->p", p - slab.origins, slab.normals) >= -_BACKING_F32_TOL):
                    dn = slab.normals[-1]
                    denom = -float(np.dot(u_ray, dn))
                    if denom > _F32_EPS:
                        needed = (float(np.dot(p - slab.origins[-1], dn)) + 2.0 * _BACKING_F32_TOL) / denom
                        shift = max(shift, needed)
            shifted = p + shift * u_ray
        else:
            shifted = p.copy()
        dvid = self._append_vertex(
            shifted,
            self.vnrm(vid).copy(),
            self.vuv0(vid).copy() if self.base_uv0 is not None else None,
            self.vuv1(vid).copy() if self.base_uv1 is not None else None,
            self.vao(vid),
            vid,
            self.vquat(vid).copy() if self.base_quats is not None else None,
            gid=None,
        )
        self.deep_map[vid] = dvid
        return dvid

    def all_positions(self) -> np.ndarray:
        if not self.added_pos:
            return self.base_pos
        return np.vstack((self.base_pos, np.asarray(self.added_pos, dtype=np.float64)))

    def materialize(self):
        if not self.added_pos:
            return self.pool
        add_pos = np.asarray(self.added_pos, dtype=np.float64)
        add_nrm = np.asarray(self.added_nrm, dtype=np.float64)
        if isinstance(self.pool, carbin._VertexPool) and self.pool._items is None and self.pool._arrays is not None:
            pos_a, nrm_a, uv0_a, uv1_a, ao_a = self.pool._arrays
            new_ao = np.concatenate((ao_a, np.asarray(self.added_ao, dtype=np.uint8))) if ao_a is not None else None
            new_extra = (
                np.vstack((self.base_extra_arr, np.asarray(self.added_extra_row, dtype=self.base_extra_arr.dtype)))
                if self.base_extra_arr is not None
                else None
            )
            new_quats = (
                np.vstack((self.base_quats, np.asarray(self.added_quats, dtype=self.base_quats.dtype)))
                if self.base_quats is not None
                else None
            )
            return carbin._VertexPool(
                None,
                (
                    np.vstack((pos_a, add_pos)),
                    np.vstack((nrm_a, add_nrm)),
                    np.vstack((uv0_a, np.asarray(self.added_uv0, dtype=np.float64))),
                    np.vstack((uv1_a, np.asarray(self.added_uv1, dtype=np.float64))),
                    new_ao,
                ),
                extra_arr=new_extra,
                position_step=self.pool._position_step,
                quaternions=new_quats,
            )
        added: list[carbin.Vertex] = []
        for i in range(len(self.added_pos)):
            pos_t = tuple(float(c) for c in add_pos[i])
            nrm_t = tuple(float(c) for c in add_nrm[i])
            uv0_t = tuple(float(c) for c in self.added_uv0[i]) if self.base_uv0 is not None else ()
            uv1_t = tuple(float(c) for c in self.added_uv1[i]) if self.base_uv1 is not None else ()
            extra = self.added_extra_bytes[i] if self.base_extra_bytes is not None else b""
            added.append(carbin.Vertex(pos_t, uv0_t, uv1_t, nrm_t, extra))
        if self.base_quats is not None:
            new_quats = np.vstack((self.base_quats, np.asarray(self.added_quats, dtype=self.base_quats.dtype)))
            return carbin._VertexPool(list(self.pool) + added, quaternions=new_quats)
        return list(self.pool) + added


def _backing_sub_changes(
    c_xyz: np.ndarray, c_n: np.ndarray, c_area: np.ndarray, slabs: list[_BackingSlab]
) -> dict[int, tuple[list[list[np.ndarray]], list[list[np.ndarray]]]]:
    """Partition each hit backing triangle into (outside_polys, inside_polys)."""
    changes: dict[int, tuple[list[list[np.ndarray]], list[list[np.ndarray]]]] = {}
    unit_tri = [
        np.array((1.0, 0.0, 0.0), dtype=np.float64),
        np.array((0.0, 1.0, 0.0), dtype=np.float64),
        np.array((0.0, 0.0, 1.0), dtype=np.float64),
    ]
    for slab in slabs:
        par = np.abs(c_n @ slab.quad_normal) >= _BACKING_FACE_COS_MIN
        if not par.any():
            continue
        hit_mask = (
            par
            & (c_xyz[:, :, 0].max(axis=1) >= slab.bmin[0])
            & (c_xyz[:, :, 0].min(axis=1) <= slab.bmax[0])
            & (c_xyz[:, :, 1].max(axis=1) >= slab.bmin[1])
            & (c_xyz[:, :, 1].min(axis=1) <= slab.bmax[1])
            & (c_xyz[:, :, 2].max(axis=1) >= slab.bmin[2])
            & (c_xyz[:, :, 2].min(axis=1) <= slab.bmax[2])
        )
        if not hit_mask.any():
            continue
        hit_local = np.flatnonzero(hit_mask)
        dists = np.einsum("kvc,pc->kvp", c_xyz[hit_local], slab.normals) - (slab.origins * slab.normals).sum(axis=1)
        active = (dists.max(axis=1) >= 0.0).all(axis=1)
        for li in np.flatnonzero(active):
            ci = int(hit_local[li])
            out_polys, in_polys = changes.get(ci, ([unit_tri], []))
            if not out_polys:
                continue
            tri_area = float(c_area[ci])
            planes = dists[li].T
            next_out: list[list[np.ndarray]] = []
            did_cut = False
            for poly in out_polys:
                o_pieces, i_piece = _split_bary_poly(poly, planes)
                if i_piece is not None and _bary_poly_area(i_piece, tri_area) > _BACKING_MIN_AREA_M2:
                    did_cut = True
                    in_polys.append(i_piece)
                    next_out.extend(p for p in o_pieces if _bary_poly_area(p, tri_area) > _BACKING_MIN_AREA_M2)
                else:
                    next_out.append(poly)
            if did_cut:
                changes[ci] = (next_out, in_polys)
    return changes


def _triangulate_split_tri(e0: list[int], e1: list[int], e2: list[int]) -> list[tuple[int, int, int]]:
    """Triangulate a triangle whose 3 directed edge chains are e0=[a..b], e1=[b..c], e2=[c..a]
    with zero collinear triangles in one exact pass (1 + p + q + r triangles)."""
    p, q, r = len(e0) - 2, len(e1) - 2, len(e2) - 2
    if p == 0 and q == 0 and r == 0:
        return [(e0[0], e1[0], e2[0])]
    if q == 0 and r == 0:
        return [(e0[i], e0[i + 1], e2[0]) for i in range(p + 1)]
    if p == 0 and r == 0:
        return [(e0[0], e1[j], e1[j + 1]) for j in range(q + 1)]
    if p == 0 and q == 0:
        return [(e1[0], e2[k], e2[k + 1]) for k in range(r + 1)]
    if r == 0:
        return [(e0[i], e0[i + 1], e1[1]) for i in range(p + 1)] + [(e0[0], e1[j], e1[j + 1]) for j in range(1, q + 1)]
    if p == 0:
        return [(e1[j], e1[j + 1], e2[1]) for j in range(q + 1)] + [(e1[0], e2[k], e2[k + 1]) for k in range(1, r + 1)]
    if q == 0:
        return [(e2[k], e2[k + 1], e0[1]) for k in range(r + 1)] + [(e2[0], e0[i], e0[i + 1]) for i in range(1, p + 1)]
    return (
        [(e0[1], e1[1], e2[1])]
        + [(e0[i], e0[i + 1], e1[1]) for i in range(1, p + 1)]
        + [(e1[j], e1[j + 1], e2[1]) for j in range(1, q + 1)]
        + [(e2[k], e2[k + 1], e0[1]) for k in range(1, r + 1)]
    )


def _split_edge_chain(
    u: int,
    v: int,
    gu: int,
    gv: int,
    cand_gids: list[int],
    cand_pts: np.ndarray,
    sec_pool: _BackingSectionPool,
) -> list[int]:
    """Split directed edge (u -> v) at every strictly interior collinear geometric point in one sorted pass."""
    p0 = sec_pool.geom.pos[gu]
    p1 = sec_pool.geom.pos[gv]
    ab = p1 - p0
    ab2 = float(np.dot(ab, ab))
    tol = _BACKING_F32_TOL
    if ab2 <= (2.0 * tol) ** 2:
        return [u, v]
    ab_len = math.sqrt(ab2)
    tol2 = tol * tol
    splits: list[tuple[float, int]] = []
    for idx, gid in enumerate(cand_gids):
        if gid in (gu, gv):
            continue
        pv = cand_pts[idx]
        proj = float(np.dot(pv - p0, ab)) / ab_len
        if not (tol < proj < ab_len - tol):
            continue
        t = proj / ab_len
        diff = (pv - p0) - t * ab
        if float(np.dot(diff, diff)) <= tol2:
            splits.append((t, gid))
    if not splits:
        return [u, v]
    splits.sort(key=lambda item: item[0])
    chain = [u]
    for t, gid in splits:
        chain.append(sec_pool.edge_split_vertex(u, v, t, gid))
    chain.append(v)
    return chain


def _split_tjunctions_single_pass(
    tris: list[tuple[int, int, int]],
    cut_gids: list[int],
    cut_pts: np.ndarray,
    sec_pool: _BackingSectionPool,
) -> list[tuple[int, int, int]]:
    """Eliminate all T-junctions on `tris` in one exact O(k log k) sorted-parameter pass per edge."""
    if not tris or not cut_gids:
        return tris
    pad = _BACKING_F32_TOL
    out: list[tuple[int, int, int]] = []
    for a, b, c in tris:
        ga, gb, gc = sec_pool.gid_of(a), sec_pool.gid_of(b), sec_pool.gid_of(c)
        pts = np.array((sec_pool.geom.pos[ga], sec_pool.geom.pos[gb], sec_pool.geom.pos[gc]), dtype=np.float64)
        lo = pts.min(axis=0) - pad
        hi = pts.max(axis=0) + pad
        in_box = np.flatnonzero(
            (cut_pts[:, 0] >= lo[0])
            & (cut_pts[:, 0] <= hi[0])
            & (cut_pts[:, 1] >= lo[1])
            & (cut_pts[:, 1] <= hi[1])
            & (cut_pts[:, 2] >= lo[2])
            & (cut_pts[:, 2] <= hi[2])
        )
        if not len(in_box):
            out.append((a, b, c))
            continue
        c_gids = [cut_gids[i] for i in in_box.tolist()]
        c_pts = cut_pts[in_box]
        e0 = _split_edge_chain(a, b, ga, gb, c_gids, c_pts, sec_pool)
        e1 = _split_edge_chain(b, c, gb, gc, c_gids, c_pts, sec_pool)
        e2 = _split_edge_chain(c, a, gc, ga, c_gids, c_pts, sec_pool)
        out.extend(_triangulate_split_tri(e0, e1, e2))
    return out


def _fan_polys(
    polys: list[list[np.ndarray]],
    tri_idx: tuple[int, int, int],
    sec_pool: _BackingSectionPool,
    cut_gids: set[int],
) -> list[tuple[int, int, int]]:
    tris: list[tuple[int, int, int]] = []
    for poly in polys:
        vids = [sec_pool.surface_vertex(tri_idx, w) for w in poly]
        for vid in vids:
            cut_gids.add(sec_pool.gid_of(vid))
        for i in range(1, len(vids) - 1):
            a, b, c = vids[0], vids[i], vids[i + 1]
            if len({a, b, c}) == 3:
                tris.append((a, b, c))
    return tris


def _is_backing_subsection(section: carbin.Section, sub: carbin.SubSection) -> bool:
    """True iff `sub` draws opaque `_Interior` backing (excluding glass, skip, alpha-tested decals, and needles)."""
    if sub.lod != 0:
        return False
    if fm.classify_cockpit(sub.material, section.name)[0] in (fm.GLASS, fm.SKIP):
        return False
    return sub.material.lower() not in _BACKING_SKIP_TECHNIQUES


def _find_sub_backing_changes(
    sub: carbin.SubSection,
    pos: np.ndarray,
    slabs: list[_BackingSlab],
    g_bmin: np.ndarray,
    g_bmax: np.ndarray,
) -> tuple[np.ndarray, dict[int, tuple[list[list[np.ndarray]], list[list[np.ndarray]]]]]:
    t_arr = carbin.sub_tri_array(sub)
    if not len(t_arr):
        return t_arr, {}
    tp = pos[t_arr]
    cand = (
        (tp[:, :, 0].max(axis=1) >= g_bmin[0])
        & (tp[:, :, 0].min(axis=1) <= g_bmax[0])
        & (tp[:, :, 1].max(axis=1) >= g_bmin[1])
        & (tp[:, :, 1].min(axis=1) <= g_bmax[1])
        & (tp[:, :, 2].max(axis=1) >= g_bmin[2])
        & (tp[:, :, 2].min(axis=1) <= g_bmax[2])
    )
    if not cand.any():
        return t_arr, {}
    c_idx = np.flatnonzero(cand)
    c_xyz = tp[c_idx]
    c_cross = np.cross(c_xyz[:, 1] - c_xyz[:, 0], c_xyz[:, 2] - c_xyz[:, 0])
    c_len = np.linalg.norm(c_cross, axis=1)
    valid = c_len > _BACKING_MIN_AREA_M2
    if not valid.any():
        return t_arr, {}
    c_idx = c_idx[valid]
    c_xyz = c_xyz[valid]
    c_n = c_cross[valid] / c_len[valid, None]
    c_area = 0.5 * c_len[valid]
    changes = _backing_sub_changes(c_xyz, c_n, c_area, slabs)
    return t_arr, {int(c_idx[ci]): pair for ci, pair in changes.items()}


def _filter_quantized_nondegenerate(tris: list[tuple[int, int, int]], qpos: np.ndarray) -> list[tuple[int, int, int]]:
    """Drop triangles that collapse to exact zero area on DSF's 1/4096 m int16 position lattice."""
    if not tris:
        return []
    arr = np.asarray(tris, dtype=np.intp)
    qa = qpos[arr[:, 0]]
    ab = qpos[arr[:, 1]] - qa
    ac = qpos[arr[:, 2]] - qa
    cross = np.cross(ab, ac)
    keep = (cross[:, 0] != 0) | (cross[:, 1] != 0) | (cross[:, 2] != 0)
    if bool(keep.all()):
        return tris
    return [tris[i] for i in np.flatnonzero(keep).tolist()]


def _pool_positions(pool) -> np.ndarray:
    arrays = getattr(pool, "_arrays", None)
    if arrays is not None and len(arrays[0]) == len(pool):
        return arrays[0]
    return np.array([v.position for v in pool], dtype=np.float64)


def _split_near_untouched(
    untouched: np.ndarray, pos: np.ndarray, c_lo: np.ndarray, c_hi: np.ndarray
) -> tuple[np.ndarray, list[tuple[int, int, int]]]:
    if not len(untouched):
        return untouched, []
    up = pos[untouched]
    near_mask = (
        (up[:, :, 0].max(axis=1) >= c_lo[0])
        & (up[:, :, 0].min(axis=1) <= c_hi[0])
        & (up[:, :, 1].max(axis=1) >= c_lo[1])
        & (up[:, :, 1].min(axis=1) <= c_hi[1])
        & (up[:, :, 2].max(axis=1) >= c_lo[2])
        & (up[:, :, 2].min(axis=1) <= c_hi[2])
    )
    if not near_mask.any():
        return untouched, []
    return untouched[~near_mask], [(int(a), int(b), int(c)) for a, b, c in untouched[near_mask].tolist()]


def _collect_backing_hits(
    sections: list, slabs: list[_BackingSlab], g_bmin: np.ndarray, g_bmax: np.ndarray
) -> tuple[dict[int, np.ndarray], dict[tuple[int, int], tuple[np.ndarray, dict]]]:
    sec_pos: dict[int, np.ndarray] = {}
    sub_hits: dict[tuple[int, int], tuple[np.ndarray, dict]] = {}
    for si, section in enumerate(sections):
        if not section.lod0_vertices:
            continue
        pos = _pool_positions(section.lod0_vertices)
        sec_pos[si] = pos
        for ui, sub in enumerate(section.subsections):
            if not _is_backing_subsection(section, sub):
                continue
            t_arr, real_changes = _find_sub_backing_changes(sub, pos, slabs, g_bmin, g_bmax)
            if real_changes:
                sub_hits[(si, ui)] = (t_arr, real_changes)
    return sec_pos, sub_hits


def _stage_clipped_backing(
    sections: list,
    sub_hits: dict[tuple[int, int], tuple[np.ndarray, dict]],
    geom: _GeomPointRegistry,
) -> tuple[
    dict[int, _BackingSectionPool],
    set[int],
    dict[tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]]]],
]:
    sec_pools: dict[int, _BackingSectionPool] = {}
    cut_gids: set[int] = set()
    staged: dict[tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]]]] = {}
    for (si, ui), (t_arr, real_changes) in sub_hits.items():
        sp = sec_pools.get(si)
        if sp is None:
            sp = _BackingSectionPool(sections[si].lod0_vertices, geom)
            sec_pools[si] = sp
        out_tris: list[tuple[int, int, int]] = []
        in_tris: list[tuple[int, int, int]] = []
        for ti, (kept_out, kept_in) in real_changes.items():
            tri_idx = (int(t_arr[ti, 0]), int(t_arr[ti, 1]), int(t_arr[ti, 2]))
            out_tris.extend(_fan_polys(kept_out, tri_idx, sp, cut_gids))
            in_tris.extend(_fan_polys(kept_in, tri_idx, sp, cut_gids))
        untouched = np.delete(t_arr, sorted(real_changes), axis=0)
        staged[(si, ui)] = (untouched, out_tris, in_tris)
    return sec_pools, cut_gids, staged


def _split_and_collect_surface_edges(
    sections: list,
    sec_pos: dict[int, np.ndarray],
    staged_clipped: dict[tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]]]],
    sec_pools: dict[int, _BackingSectionPool],
    geom: _GeomPointRegistry,
    cut_list: list[int],
    cut_pts: np.ndarray,
) -> tuple[
    set[tuple[int, int]],
    dict[tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]], bool]],
]:
    c_lo = cut_pts.min(axis=0) - _BACKING_F32_TOL
    c_hi = cut_pts.max(axis=0) + _BACKING_F32_TOL
    surface_geom_edges: set[tuple[int, int]] = set()
    staged_final: dict[
        tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]], bool]
    ] = {}
    for si, section in enumerate(sections):
        pos = sec_pos.get(si)
        if pos is None:
            continue
        for ui, sub in enumerate(section.subsections):
            if not _is_backing_subsection(section, sub):
                continue
            clipped_info = staged_clipped.get((si, ui))
            if clipped_info is not None:
                untouched, out_tris, in_tris = clipped_info
                far_tris, near_tris = _split_near_untouched(untouched, pos, c_lo, c_hi)
                sp = sec_pools[si]
                surf_tris = _split_tjunctions_single_pass(out_tris + near_tris, cut_list, cut_pts, sp)
                recess_base = _split_tjunctions_single_pass(in_tris, cut_list, cut_pts, sp)
                staged_final[(si, ui)] = (far_tris, surf_tris, recess_base, True)
            else:
                far_tris, near_tris = _split_near_untouched(carbin.sub_tri_array(sub), pos, c_lo, c_hi)
                if not near_tris:
                    continue
                sp = sec_pools.get(si)
                if sp is None:
                    sp = _BackingSectionPool(section.lod0_vertices, geom)
                    sec_pools[si] = sp
                surf_tris = _split_tjunctions_single_pass(near_tris, cut_list, cut_pts, sp)
                staged_final[(si, ui)] = (far_tris, surf_tris, [], len(surf_tris) != len(near_tris))
            for a, b, c in surf_tris:
                ga, gb, gc = sp.gid_of(a), sp.gid_of(b), sp.gid_of(c)
                surface_geom_edges.add((ga, gb) if ga < gb else (gb, ga))
                surface_geom_edges.add((gb, gc) if gb < gc else (gc, gb))
                surface_geom_edges.add((gc, ga) if gc < ga else (ga, gc))
    return surface_geom_edges, staged_final


def _emit_recessed_section(
    section: carbin.Section,
    si: int,
    sp: _BackingSectionPool,
    staged_final: dict[
        tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]], bool]
    ],
    surface_geom_edges: set[tuple[int, int]],
    eye: np.ndarray,
    slabs: list[_BackingSlab],
    place,
) -> carbin.Section:
    recess_and_skirts: dict[int, tuple[np.ndarray, list[tuple[int, int, int]]]] = {}
    for ui in range(len(section.subsections)):
        entry = staged_final.get((si, ui))
        if entry is None or not entry[3]:
            continue
        far_tris, surf_tris, recess_base, _ = entry
        recess_tris: list[tuple[int, int, int]] = []
        skirt_tris: list[tuple[int, int, int]] = []
        for a, b, c in recess_base:
            da, db, dc = (sp.deep_vertex(v, eye, slabs) for v in (a, b, c))
            recess_tris.append((da, db, dc))
            ga, gb, gc = sp.gid_of(a), sp.gid_of(b), sp.gid_of(c)
            for u, v, du, dv, gu, gv in ((a, b, da, db, ga, gb), (b, c, db, dc, gb, gc), (c, a, dc, da, gc, ga)):
                if ((gu, gv) if gu < gv else (gv, gu)) in surface_geom_edges:
                    skirt_tris.extend(((u, v, dv), (u, dv, du)))
        recess_and_skirts[ui] = (far_tris, [*surf_tris, *recess_tris, *skirt_tris])

    all_pos = sp.all_positions()
    dsf_pos = place.points_array(all_pos) if place is not None else all_pos
    qpos = np.rint(dsf_pos * POSITION_SCALE).astype(np.int64)
    new_subs: list[carbin.SubSection] = []
    for ui, sub in enumerate(section.subsections):
        mod = recess_and_skirts.get(ui)
        if mod is None:
            new_subs.append(sub)
            continue
        far_tris, built_tris = mod
        kept_tris = _filter_quantized_nondegenerate(built_tris, qpos)
        out_indices = far_tris.ravel().tolist() if len(far_tris) else []
        for a, b, c in kept_tris:
            out_indices.extend((a, b, c))
        if out_indices:
            out_sub = copy.copy(sub)
            out_sub.index_type = 4
            out_sub.indices = out_indices
            out_sub._triangles = None
            new_subs.append(out_sub)
    updated = copy.copy(section)
    updated.subsections = new_subs
    updated.lod0_vertices = sp.materialize()
    return updated


def _clip_backing_faces(sections: list, quads: list, eye_or_fit, *, vo3d_data: bytes | None = None, place=None) -> None:
    """Recess behind-display eye-frustum slabs past SHEET_SAFE_DEPTH with watertight conforming skirts."""
    cam = _backing_camera_eyes(eye_or_fit, vo3d_data)
    if cam is None:
        return
    eye, extra_eyes = cam
    slabs = _quad_backing_slabs(quads, eye, extra_eyes)
    if not slabs:
        return
    g_bmin = np.minimum.reduce([s.bmin for s in slabs])
    g_bmax = np.maximum.reduce([s.bmax for s in slabs])
    sec_pos, sub_hits = _collect_backing_hits(sections, slabs, g_bmin, g_bmax)
    if not sub_hits:
        return
    geom = _GeomPointRegistry()
    sec_pools, cut_gids, staged_clipped = _stage_clipped_backing(sections, sub_hits, geom)
    cut_list = sorted(cut_gids)
    cut_pts = np.array([geom.pos[g] for g in cut_list], dtype=np.float64)
    surface_geom_edges, staged_final = _split_and_collect_surface_edges(
        sections, sec_pos, staged_clipped, sec_pools, geom, cut_list, cut_pts
    )
    for si in sorted({s for (s, _u), (_f, _sf, _r, dirty) in staged_final.items() if dirty}):
        sections[si] = _emit_recessed_section(
            sections[si], si, sec_pools[si], staged_final, surface_geom_edges, eye, slabs, place
        )


def _build_report(
    static: _StaticIsland | None,
    bound_gears: list[tuple[_GearIsland, int]],
    speed: _SpeedIsland | None,
    speed_needle: _SpeedNeedleIsland | None,
    tach: _TachGroup | None,
    static_tris: int,
    gear_tris: int,
    speed_tris: int,
    needle_tris: int,
    tach_tris: int,
    bound_tach_islands: int,
) -> dict:
    parts = []
    provides: list[str] = []
    report: dict = {"triangles": static_tris + gear_tris + speed_tris + needle_tris + tach_tris, "provides": provides}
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
    if needle_tris and speed_needle is not None:
        parts.append("FH4 AnalogSpeed live needle")
        report["needles"] = ["speed"]
        if "speed" not in provides:
            provides.append("speed")
        report["speed_needle_island"] = {
            "target": speed_needle.target_name,
            "scale": speed_needle.scale,
            "max_speed_mph": round(speed_needle.max_speed_ms * _MPH_PER_MS, 2),
            "sweep_deg": round(speed_needle.a1 - speed_needle.a0, 2),
            "triangles": needle_tris,
        }
    if tach_tris and tach is not None:
        parts.append("FH4 live tach LEDs")
        report["tach_layers"] = len(tach.layers)
        report["tach_islands"] = {
            "islands": bound_tach_islands,
            "layers": len(tach.layers),
            "max_rpm": tach.max_rpm,
            "triangles": tach_tris,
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


def _drop_claimed(unclaimed: list, hit) -> list:
    return [
        item
        for item in unclaimed
        if not (item[0] == hit.section and item[1] is hit.subsection and np.array_equal(item[2], hit.selected))
    ]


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
    if speed_hit is not None:
        unclaimed = _drop_claimed(unclaimed, speed_hit)
        right_limit = min(c.col_x for c in speed_hit.columns)
    speed_needle_hit = _find_speed_needle_island(
        page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, right_limit
    )
    if speed_needle_hit is not None:
        unclaimed = _drop_claimed(unclaimed, speed_needle_hit)
    tach_group = _find_tach_group(
        page, resolve, fonts, all_fonts, unclaimed, static_hit, speed_hit, speed_needle_hit, right_limit
    )
    return static_hit, tuple(gear_hits), speed_hit, speed_needle_hit, tach_group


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
        static_hit, gear_hits, speed_hit, speed_needle_hit, tach_group = _find_islands(
            page, resolve, capture, fonts, all_fonts, meshes
        )
    except (ValueError, KeyError, OverflowError, IndexError, ET.ParseError, struct.error):
        return None
    if static_hit is None and not gear_hits and speed_hit is None and speed_needle_hit is None and tach_group is None:
        return None
    return Panel(
        static=static_hit,
        gears=gear_hits,
        speed=speed_hit,
        speed_needle=speed_needle_hit,
        tach=tach_group,
    )
