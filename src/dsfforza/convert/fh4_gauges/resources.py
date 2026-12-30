"""Shared gauge constants, vector fonts, static markings and DX11 sampling."""

from __future__ import annotations

import functools
import itertools
import math
import re
import struct
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import dash_shader, dash_tracks, digital_dash
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4_gauge_layers import native_crop

_PAGE = (1280, 720)  # FH4 root Canvas
_SIZE = dash_shader.SIZE  # default 512-square digital atlas
_HD_SIZE = dash_shader.HD_SIZE  # 2048-square FORZA_Dashboard2K atlas
# Valid atlas tiers in ascending VRAM/archive-size order:
# - Volt (GPCH 163, tracks empty): any PoT size, starting with 512x512 (256 KiB) ->
#   1024x512 (512 KiB) -> 1024x1024 (1.0 MiB) -> 2048x2048 (4.0 MiB).
# - FORZA_Dashboard (tracks non-empty): square only, 512x512 (v1) -> 2048x2048 (v2).
_VOLT_TIERS: tuple[tuple[int, int], ...] = ((_SIZE, _SIZE), (1024, _SIZE), (1024, 1024), (_HD_SIZE, _HD_SIZE))
_TACH_TIERS: tuple[tuple[int, int], ...] = ((_SIZE, _SIZE), (_HD_SIZE, _HD_SIZE))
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


def _gear_max_cell_px(atlas_h: int = _SIZE) -> float:
    """Guaranteed BC3-disjoint gear cell height for DSF's 7-cell 1/7 V pitch at `atlas_h`.

    7 cells on `atlas_h` => `atlas_h // 7` texels/cell => `(atlas_h // 7) // 4` BC3 block rows;
    reserving 1 block (4 px) for phase + 1 block (4 px) for +/-1 texel padding and integer
    rounding yields 64.0 px at 512, 136.0 px at 1024, and 284.0 px at 2048.
    """
    return float(((atlas_h // 7) // 4 - 2) * 4)


def _speed_max_ink_px(atlas_h: int = _SIZE) -> float:
    """Guaranteed BC3-disjoint speed digit ink height for DSF's 11-cell 23/256 V pitch at `atlas_h`.

    Minimum BC3-block span per cell is `floor(DIGIT_PITCH * atlas_h / 4) * 4` texels (44 px at
    512, 92 px at 1024, 184 px at 2048); subtracting 1 px for integer row phase and 4 px for
    +/-1 cutout + +/-1 bilinear texel padding yields 39.0 px at 512, 87.0 px at 1024, 179.0 px at 2048.
    """
    return float(int(math.floor(float(_DIGIT_STEP) * atlas_h / 4.0)) * 4 - 5)


_SPEED_SLOTS = 3  # units, tens, hundreds (VO3D p605 = 255 mph / 410 km/h)
# Exact international m/s -> mph conversion for DigitalGaugeConfig.MaxSpeed (1 / 0.44704).
_MPH_PER_MS = 3.6 / digital_dash.KMH_PER_MPH
# Max collinearity deviation (deg) across intermediate AnalogSpeed RotateTransform.Angle keyframes.
_NEEDLE_LINEAR_TOL_DEG = 1e-3
_NEEDLE_SOURCE = "FH4 AnalogSpeed 2D needle"
# Max point-to-plane deviation for planar UV->3D slicing (m): FH4 16-bit cabin
# vertex quantization is ~0.02-0.03 mm; curved screens and 3D bezels exceed 0.2 mm.
_PLANAR_MAX_DEV_M = 1e-4
# Capture-verified FH4 digital-gauge .vfont families (media/ui/Fonts.zip), all evaluated at dy=0.000.
# Horizon_A.vfont is FH4's `default="true"` font in Fonts.zip/fontsettings.xml (`<Include lang="*">`);
# because `DG1_Arial` is absent from fontsettings.xml, FH4 resolves `FontFamily="DG1_Arial"` to
# Horizon_A.vfont at dy=0.000. DG1_ArialBold.vfont (internal family "DG1_Arial") stays excluded from
# rendering because its FM6/FM7 capture baseline offset is not present in FH4 data.
_RENDER_VFONTS = {
    "DG2_LCD": "DG2_LCD-BOLD.vfont",
    "Moire": "DG3_Moire-Bold.vfont",
    "DG4_PF_Ronda_Seven": "DG4_PF_Ronda_Seven.vfont",
    "DG5_QuartzMS": "DG5_QuartzMS.vfont",
    "Horizon_A": "Horizon_A.vfont",
}
_ALL_DG_VFONTS = {**_RENDER_VFONTS, "DG1_Arial": "DG1_ArialBold.vfont"}
_DG_ALL_FAMILIES = frozenset(_ALL_DG_VFONTS)
# Vertical glyph extents relative to Canvas.Top across FH4's DG + Horizon_A .vfont files:
# max bottom is DG4_PF_Ronda_Seven (ascent 1.375 - min_y -0.253 = 1.628 em);
# min top is Horizon_A accented glyphs (ascent 0.8784 - max_y 0.9180 = -0.0396 em; DG1..DG5 >= +0.011 em).
_DG_MIN_TOP_EM = -0.04
_DG_MAX_BOT_EM = 1.63
_DG_MAX_OVERHANG_EM = 0.5  # max |x| - 0.5 - advance across DG1..DG5 and Horizon_A glyphs (measured <= 0.097 em)
# Provable worst-case character counts and character sets for bounded FH4
# DigitalGaugeViewModel readouts, derived from DigitalGaugeConfig ranges across all 485 FH4
# XAMLs, ForzaHorizon4.exe 0x505f1d8..0x505f320 (ViewModel property registry), 0x505fc28
# ("{0}:{1}"), 0x5052a28 ("%02d:%04.1f"), MAZ_RX7_97 captures, and the 23-glyph DG1..DG5
# .vfont charset (research/fh4-digital-gauges.md):
#   Gear: MaxGear <= 10 across all XAMLs -> 2 chars (R/N/P/D/1..10)
#   Speed: integer mph or km/h -> 4 chars (<= 9999)
#   Time: ForzaHorizon4.exe 0x505fc28 "{0}:{1}" HH:MM -> 5 chars
#   TachText: MaxRpm <= 20000 across all XAMLs -> 5 chars
#   GAccelText: signed G-load (e.g. "-9.99") -> 5 chars
#   CurPlace / MaxPlaces: race position / grid size (1..12) -> 2 chars
#   LapMin / LapMax: lap counter / lap total (<= 999) -> 3 chars
#   BoostText: MinBoost/MaxBoost in [-11, 60] across all XAMLs -> 6 chars (e.g. "-99.99")
#   FuelText: MaxFuel <= 105.0 across all XAMLs -> 6 chars (e.g. "105.00")
#   ExternalTemp: "-99.9°" -> 6 chars (with °/C/F/sign resolved through fontsettings.xml fallback)
#   *LapTime: ForzaHorizon4.exe 0x5052a28 "%02d:%04.1f" -> 9 chars (up to "999:59.99")
#   TripMeter: "000.0" (MAZ_RX7_97 capture) -> 9 chars (<= 999,999.9)
#   Odometer: "000,663.7" (MAZ_RX7_97 capture) -> 11 chars (<= 9,999,999.9)
_DIGIT_CHARS = frozenset(_DIGITS)
_BINDING_SPECS: dict[str, tuple[int, frozenset[str]]] = {
    "{Binding Gear}": (2, frozenset("0123456789RNPD ")),
    "{Binding Speed}": (4, frozenset("0123456789 ")),
    "{Binding Time}": (5, frozenset("0123456789: ")),
    "{Binding TachText}": (5, frozenset("0123456789 ")),
    "{Binding GAccelText}": (5, frozenset("0123456789.-+ ")),
    "{Binding CurPlace}": (2, frozenset("0123456789 ")),
    "{Binding MaxPlaces}": (2, frozenset("0123456789 ")),
    "{Binding LapMin}": (3, frozenset("0123456789 ")),
    "{Binding LapMax}": (3, frozenset("0123456789 ")),
    "{Binding BoostText}": (6, frozenset("0123456789.-+ ")),
    "{Binding FuelText}": (6, frozenset("0123456789.,- ")),
    "{Binding ExternalTemp}": (6, frozenset("0123456789.-+°CF ")),
    "{Binding CurLapTime}": (9, frozenset("0123456789:., ")),
    "{Binding LastLapTime}": (9, frozenset("0123456789:., ")),
    "{Binding BestLapTime}": (9, frozenset("0123456789:., ")),
    "{Binding TripMeter}": (9, frozenset("0123456789., ")),
    "{Binding Odometer}": (11, frozenset("0123456789., ")),
}
_BINDING_MAX_CHARS = {k: v[0] for k, v in _BINDING_SPECS.items()}
# FH4 DigitalGaugeViewModel text bindings with no runtime channel in DSF
# (Driver.exe 0x00891670 / mod_dash.cpp only drive Gear, Speed, and RPM;
# ViewModel properties verified in ForzaHorizon4.exe 0x505f1d8..0x505f320).
_NON_DSF_TEXT_BINDINGS = frozenset(
    {
        "{Binding Odometer}",
        "{Binding TripMeter}",
        "{Binding Time}",
        "{Binding ExternalTemp}",
        "{Binding BoostText}",
        "{Binding FuelText}",
        "{Binding CurLapTime}",
        "{Binding LastLapTime}",
        "{Binding BestLapTime}",
        "{Binding LapMin}",
        "{Binding LapMax}",
        "{Binding TachText}",
        "{Binding GAccelText}",
        "{Binding CurPlace}",
        "{Binding MaxPlaces}",
    }
)
# Confirmed unresolved XAML typos (0 hits in ForzaHorizon4.exe DigitalGaugeViewModel,
# 100% blank in shipped captures e.g. BEN_ContinentalSS_17 full-res n=4813 max=1).
_UNRESOLVED_TEXT_BINDINGS = frozenset({"{Binding Odomenter}", "{Binding Tripmeter}"})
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
    fallback: _Font | None = None
    auto_height_em: float | None = None


def _auto_height_em(header: bytes, family: str) -> float | None:
    # Single-line pivot heights distinguished by shipped 640x360 red planes, #935 Part 9D / Part 9F
    # (Horizon_A verified on MAS_LevanteS_17 116/117 w1 and BUG_Chiron_17: (1799 + 463) / 2048).
    # +156 is positive descent. The line gap at +160 does not enter ActualHeight.
    if family not in {"DG2_LCD", "DG5_QuartzMS", "Moire", "Horizon_A"}:
        return None
    ascent, descent = struct.unpack_from("<ii", header, 152)
    (units,) = struct.unpack_from("<i", header, 188)
    if ascent <= 0 or descent < 0 or units <= 0:
        return None
    return (ascent + descent) / units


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
    return _Font(family, ascent, glyphs, kern, max_pos_kern, auto_height_em=_auto_height_em(header, family))


def _parse_fontsettings(
    xml_bytes: bytes,
) -> tuple[dict[str, tuple[str, float, str | None]], tuple[str, str, float] | None] | None:
    """Parse FH4 `Fonts.zip/fontsettings.xml` `<Include lang="default">` and `<Include lang="*">` entries.

    Returns `(declared, default_entry)` where `declared` maps font
    `name -> (fileName, baselineadjust, fallback_name)` and `default_entry` is the unique
    `default="true"` `(name, fileName, baselineadjust)` from `lang="*"`.
    """
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None
    declared: dict[str, tuple[str, float, str | None]] = {}
    defaults: list[tuple[str, str, float]] = []
    for inc in root.findall(".//Include"):
        lang = inc.get("lang")
        if lang not in {"default", "*"}:
            continue
        for fn in inc.findall("FontName"):
            name = fn.get("name", "")
            filename = fn.get("fileName", "")
            if not name or not filename:
                continue
            try:
                adjust = float(fn.get("baselineadjust", "0"))
            except ValueError:
                return None
            if not math.isfinite(adjust):
                return None
            fallback_name = fn.get("fallback") or None
            declared[name] = (filename, adjust, fallback_name)
            if lang == "*" and fn.get("default", "").lower() == "true":
                defaults.append((name, filename, adjust))
    default_entry = defaults[0] if len(defaults) == 1 else None
    return declared, default_entry


def _read_zip_vfont(fz: zipfile.ZipFile, family: str, filename: str) -> _Font | None:
    try:
        font = read_vfont(fz.read(filename), fz.read(filename + "0"))
    except (KeyError, ValueError, struct.error):
        return None
    return font if font.family == family else None


def _load_declared_font(
    fz: zipfile.ZipFile,
    name: str,
    declared: dict[str, tuple[str, float, str | None]],
    loaded: dict[str, _Font | None],
    visiting: set[str],
    *,
    default_name: str | None = None,
) -> _Font | None:
    """Load `name` and its `baselineadjust == 0.0` `fallback` chain from `Fonts.zip`."""
    if name in loaded:
        return loaded[name]
    if name in visiting or name not in declared:
        return None
    filename, adjust, fb_name = declared[name]
    if adjust != 0.0:
        loaded[name] = None
        return None
    visiting.add(name)
    font = _read_zip_vfont(fz, name, filename)
    next_fb = fb_name if fb_name is not None else (default_name if default_name and name != default_name else None)
    if font is not None and next_fb is not None:
        fb_font = _load_declared_font(fz, next_fb, declared, loaded, visiting, default_name=default_name)
        if fb_font is not None:
            font = replace(font, fallback=fb_font)
    visiting.discard(name)
    loaded[name] = font
    return font


@functools.lru_cache(maxsize=4)
def _load_dg_fonts(fonts_zip: Path) -> tuple[dict[str, _Font], dict[str, _Font]]:
    """Return (renderable_fonts, all_dg_fonts) from FH4 media/ui/Fonts.zip.

    Reads `fontsettings.xml` directly: attaches each font's declared zero-offset `fallback` chain
    (`DG2_LCD -> Horizon_A`, `Moire -> Horizon_C`, and `default="true"` `Horizon_A` for DG fonts
    that omit `fallback`), and because `DG1_Arial` is absent from `<Include lang="default">` and
    `<Include lang="*">` (which declares `DG1_ArialBold` instead), maps `DG1_Arial` to the
    `default="true"` font (`Horizon_A.vfont`) at `baselineadjust = 0.000`.
    """
    if not fonts_zip.is_file():
        return {}, {}
    renderable: dict[str, _Font] = {}
    all_fonts: dict[str, _Font] = {}
    try:
        with zipfile.ZipFile(fonts_zip) as fz:
            settings = _parse_fontsettings(fz.read("fontsettings.xml")) if "fontsettings.xml" in fz.namelist() else None
            declared = settings[0] if settings is not None else None
            default_entry = settings[1] if settings is not None else None
            default_name = default_entry[0] if (default_entry is not None and default_entry[2] == 0.0) else None
            loaded: dict[str, _Font | None] = {}
            for family, filename in _RENDER_VFONTS.items():
                if declared is not None:
                    entry = declared.get(family)
                    if entry is None or entry[:2] != (filename, 0.0):
                        continue
                    font = _load_declared_font(fz, family, declared, loaded, set(), default_name=default_name)
                else:
                    font = _read_zip_vfont(fz, family, filename)
                if font is not None:
                    renderable[family] = font
                    all_fonts[family] = font
            if (
                declared is not None
                and "DG1_Arial" not in declared
                and default_name is not None
                and default_name in renderable
            ):
                fallback = renderable[default_name]
                renderable["DG1_Arial"] = fallback
                all_fonts["DG1_Arial"] = fallback
            else:
                dg1 = _read_zip_vfont(fz, "DG1_Arial", _ALL_DG_VFONTS["DG1_Arial"])
                if dg1 is not None:
                    all_fonts["DG1_Arial"] = dg1
    except (OSError, zipfile.BadZipFile):
        return {}, {}
    return renderable, all_fonts


def _literal_supported(font: _Font, text: str) -> bool:
    # No markup extensions, fallback shaping, multiline layout or kerning replay.
    return (
        bool(text)
        and not text.startswith("{")
        and all(ch in font.glyphs and ch not in "\r\n\t" for ch in text)
        and not any(a + b in font.pairs for a, b in itertools.pairwise(text))
    )


def _transform_xy(x, y, transform):
    if transform is None:
        return x, y
    return (
        transform[0, 0] * x + transform[0, 1] * y + transform[0, 2],
        transform[1, 0] * x + transform[1, 1] * y + transform[1, 2],
    )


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
    transform: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return (canvas_x, canvas_y, u, v, sign) per triangle for a single-line FH4 .vfont run (VS 0x5b0fbc0)."""
    if (
        font.family not in _RENDER_VFONTS
        or not _literal_supported(font, char)
        or not all(math.isfinite(val) for val in (left, top, width, size, scale_x))
        or width <= 0
        or size <= 0
        or scale_x <= 0
    ):
        raise ValueError("Expected supported DG glyphs and finite positive metrics")
    glyphs = [font.glyphs[ch] for ch in char]
    if pen is None:
        remaining = width - size * sum(g.advance for g in glyphs)
        # Local Canvas pen rounding verified to 1 byte on Center (DG2, DG4, DG5, Moire)
        # and Right (FER_F430Scuderia_07, MAS_MC12_04, MAS_MC12_HE_04, TOY_GT86_13, MAZ_RX8R3_11).
        pen = {"Left": 0, "Center": round(remaining / 2.0), "Right": round(remaining)}[align]
    # Round once for the run. Live Speed supplies its own slot pen.
    if len(glyphs) == 1:
        triangles = glyphs[0].triangles
    else:
        triangles = np.concatenate([g.triangles for g in glyphs])
        offsets = np.cumsum([0.0, *(size * g.advance for g in glyphs[:-1])])
        pen = pen + np.repeat(offsets, [len(g.triangles) for g in glyphs])[:, None]
    centre = width / 2.0
    baseline = top + size * font.ascent
    x, y, u, v = np.moveaxis(triangles, -1, 0)
    # VS 0x5b0fbc0: abs(x) for position, sign(x) (+1 for x>0, -1 for x<0, 0 for x==0) in o1.z.
    sign = np.where(x > 0, 1.0, np.where(x < 0, -1.0, 0.0))
    if np.any(sign == 0):
        raise ValueError("Zero-sign .vfont vertex unsupported")
    # Origin (-0.5, 0) from 0x5c8f520; local pen rounded before ScaleX about block centre.
    canvas_x = left + centre + scale_x * (pen - centre + size * (np.abs(x) - 0.5))
    canvas_y = baseline - size * y
    canvas_x, canvas_y = _transform_xy(canvas_x, canvas_y, transform)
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
    transform: np.ndarray | None = None,
) -> np.ndarray:
    """Evaluate FH4's .vfont VS (0x5b0fbc0) and Loop-Blinn/linear PS (0x56c9970) with AAtweak=(1,0.5,1,1)."""
    if not (math.isfinite(opacity) and 0 <= opacity <= 1 and math.isfinite(scale) and scale > 0):
        raise ValueError("Expected finite valid opacity and positive scale")
    canvas_x, canvas_y, u, v, sign = _vfont_glyph_xy(
        font,
        char,
        left=left,
        top=top,
        width=width,
        size=size,
        align=align,
        scale_x=scale_x,
        pen=pen,
        transform=transform,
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


def panel(page, resolve, capture, xy, triangles, *, atlas_w: int = _SIZE, atlas_h: int = _SIZE):
    """One native-size, BC3-aligned static island with a border for bilinear sampling."""
    pts = xy[triangles]
    lo = np.floor((pts.min((0, 1)) - 1) / 4).astype(int) * 4
    hi = np.ceil((pts.max((0, 1)) + 1) / 4).astype(int) * 4
    if (lo < 0).any() or (hi > _PAGE).any() or hi[0] - lo[0] > atlas_w or hi[1] - lo[1] > atlas_h:
        return None
    prefix = native_crop(page, (*lo, *hi), resolve)
    if len(prefix.images) != 1 or prefix.backing is None or not _reading(prefix.stop):
        return None
    if not _single_ink(prefix.rgb, prefix.backing) or not _matches(prefix.rgb, pts - lo, capture, lo):
        return None
    return prefix.rgb, lo, prefix.images[0]


def _xaml_colour_alpha(value: str | None) -> tuple[tuple[int, int, int], float] | None:
    """Parse WPF SolidColorBrush literals (`Black`, `White`, `#RRGGBB`, `#AARRGGBB`) into `(rgb, alpha)`."""
    if value == "Black":
        return (0, 0, 0), 1.0
    if value == "White":
        return (255, 255, 255), 1.0
    if not value or not value.startswith("#"):
        return None
    if len(value) == 7:
        try:
            r, g, b = bytes.fromhex(value[1:])
        except ValueError:
            return None
        return (r, g, b), 1.0
    if len(value) == 9:
        try:
            a, r, g, b = bytes.fromhex(value[1:])
        except ValueError:
            return None
        return (r, g, b), a / 255.0
    return None


def _xaml_colour(value: str | None) -> tuple[int, int, int] | None:
    parsed = _xaml_colour_alpha(value)
    return parsed[0] if parsed is not None and parsed[1] == 1.0 else None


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


def _affine_rect_sdf_cov(
    lx: np.ndarray,
    ly: np.ndarray,
    lx0: float,
    ly0: float,
    lx1: float,
    ly1: float,
    gx: float,
    gy: float,
) -> np.ndarray:
    """1-pixel screen-space mitered edge-distance AA ramp (VS 0x5a688c0) for local rect [lx0, lx1] x [ly0, ly1]."""
    if lx1 <= lx0 or ly1 <= ly0 or gx <= 0.0 or gy <= 0.0:
        return np.zeros_like(lx, dtype=float)
    cx = np.clip(np.minimum((lx - lx0) / gx + 0.5, (lx1 - lx) / gx + 0.5), 0.0, 1.0)
    cy = np.clip(np.minimum((ly - ly0) / gy + 0.5, (ly1 - ly) / gy + 0.5), 0.0, 1.0)
    return np.minimum(cx, cy)


def _affine_subcrop_grid(
    m: np.ndarray, rw: float, rh: float, crop_s: tuple[int, int, int, int], scale: float
) -> tuple[tuple[int, int, int, int], np.ndarray, np.ndarray, float, float] | None:
    if scale <= 0.0 or rw <= 0.0 or rh <= 0.0:
        return None
    det = float(m[0, 0] * m[1, 1] - m[0, 1] * m[1, 0])
    if abs(det) <= 1e-12:
        return None
    xs = [float(m[0, 0] * x + m[0, 1] * y + m[0, 2]) for x in (0.0, rw) for y in (0.0, rh)]
    ys = [float(m[1, 0] * x + m[1, 1] * y + m[1, 2]) for x in (0.0, rw) for y in (0.0, rh)]
    sub = _tight_subcrop(min(xs), min(ys), max(xs), max(ys), crop_s, scale)
    if sub is None:
        return None
    sx0, sy0, sx1, sy1 = sub
    yy, xx = np.mgrid[sy0:sy1, sx0:sx1]
    cx = (xx + 0.5) / scale
    cy = (yy + 0.5) / scale
    inv = np.linalg.inv(m)
    lx = inv[0, 0] * cx + inv[0, 1] * cy + inv[0, 2]
    ly = inv[1, 0] * cx + inv[1, 1] * cy + inv[1, 2]
    gx = math.hypot(float(inv[0, 0]), float(inv[0, 1])) / scale
    gy = math.hypot(float(inv[1, 0]), float(inv[1, 1])) / scale
    return sub, lx, ly, gx, gy


def _stroked_rect_covs(
    lx: np.ndarray,
    ly: np.ndarray,
    gx: float,
    gy: float,
    rw: float,
    rh: float,
    *,
    has_fill: bool,
    has_stroke: bool,
    sw: float,
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Exact WPF inset Rectangle Fill ([t/2, W-t/2]) and Stroke ([0, W] \\ [t, W-t]) AA coverages."""
    t = sw if has_stroke else 0.0
    fcov = _affine_rect_sdf_cov(lx, ly, t / 2.0, t / 2.0, rw - t / 2.0, rh - t / 2.0, gx, gy) if has_fill else None
    if has_stroke and sw > 0.0:
        ocov = _affine_rect_sdf_cov(lx, ly, 0.0, 0.0, rw, rh, gx, gy)
        icov = _affine_rect_sdf_cov(lx, ly, sw, sw, rw - sw, rh - sw, gx, gy)
        scov = np.clip(ocov - icov, 0.0, 1.0)
    else:
        scov = None
    return fcov, scov


def _composite_dx11_stroked_rect(
    dst: np.ndarray,
    fill_col: tuple[int, int, int] | None,
    stroke_col: tuple[int, int, int] | None,
    sw: float,
    m: np.ndarray,
    rw: float,
    rh: float,
    crop_s: tuple[int, int, int, int],
    scale: float,
    op: float,
    *,
    stroke_op: float | None = None,
) -> np.ndarray | None:
    """Composite an inset-stroked and/or affine Rectangle; returns painted boolean mask (or None on no-op)."""
    s_op = op if stroke_op is None else stroke_op
    grid = _affine_subcrop_grid(m, rw, rh, crop_s, scale)
    if grid is None or (op <= 0.0 and s_op <= 0.0):
        return None
    (sx0, sy0, sx1, sy1), lx, ly, gx, gy = grid
    fcov, scov = _stroked_rect_covs(
        lx,
        ly,
        gx,
        gy,
        rw,
        rh,
        has_fill=fill_col is not None and op > 0.0,
        has_stroke=stroke_col is not None and s_op > 0.0,
        sw=sw,
    )
    ox, oy, x_end, y_end = crop_s
    sl = dst[sy0 - oy : sy1 - oy, sx0 - ox : sx1 - ox]
    painted = np.zeros((sy1 - sy0, sx1 - sx0), dtype=bool)
    if fill_col is not None and op > 0.0 and fcov is not None and np.any(fcov > 0.0):
        p = (op * fcov)[..., None]
        sl[:] = np.rint(p * np.array(fill_col, float) + (1.0 - p) * sl).astype(np.uint8)
        painted |= fcov > 0.0
    if stroke_col is not None and s_op > 0.0 and scov is not None and np.any(scov > 0.0):
        p = (s_op * scov)[..., None]
        sl[:] = np.rint(p * np.array(stroke_col, float) + (1.0 - p) * sl).astype(np.uint8)
        painted |= scov > 0.0
    if not np.any(painted):
        return None
    full_mask = np.zeros((y_end - oy, x_end - ox), dtype=bool)
    full_mask[sy0 - oy : sy1 - oy, sx0 - ox : sx1 - ox] = painted
    return full_mask


def _sample_dx11_stroked_rect(
    fill_col: tuple[int, int, int] | None,
    stroke_col: tuple[int, int, int] | None,
    sw: float,
    m: np.ndarray,
    rw: float,
    rh: float,
    crop_s: tuple[int, int, int, int],
    scale: float,
    op: float = 1.0,
    *,
    stroke_op: float | None = None,
) -> np.ndarray:
    """Sample premultiplied float RGBA [0, 1] of an inset-stroked / affine Rectangle."""
    s_op = op if stroke_op is None else stroke_op
    ox, oy, x_end, y_end = crop_s
    out = np.zeros((y_end - oy, x_end - ox, 4), dtype=float)
    grid = _affine_subcrop_grid(m, rw, rh, crop_s, scale)
    if grid is None or (op <= 0.0 and s_op <= 0.0):
        return out
    (sx0, sy0, sx1, sy1), lx, ly, gx, gy = grid
    fcov, scov = _stroked_rect_covs(
        lx,
        ly,
        gx,
        gy,
        rw,
        rh,
        has_fill=fill_col is not None and op > 0.0,
        has_stroke=stroke_col is not None and s_op > 0.0,
        sw=sw,
    )
    sl = out[sy0 - oy : sy1 - oy, sx0 - ox : sx1 - ox]
    if fill_col is not None and op > 0.0 and fcov is not None and np.any(fcov > 0.0):
        pf = op * fcov
        sl[..., :3] = pf[..., None] * (np.array(fill_col, float) / 255.0)
        sl[..., 3] = pf
    if stroke_col is not None and s_op > 0.0 and scov is not None and np.any(scov > 0.0):
        ps = s_op * scov
        sl[..., :3] = ps[..., None] * (np.array(stroke_col, float) / 255.0) + (1.0 - ps[..., None]) * sl[..., :3]
        sl[..., 3] = ps + (1.0 - ps) * sl[..., 3]
    return out


def _sample_dx11_affine_image(
    img: np.ndarray,
    m: np.ndarray,
    rw: float,
    rh: float,
    crop_s: tuple[int, int, int, int],
    scale: float,
) -> np.ndarray | None:
    """Sample premultiplied float RGBA [0, 1] for an affine-transformed Image (VS 0x5a688c0 + PS 0x56f9cf0)."""
    if scale <= 0 or rw <= 0 or rh <= 0 or np.any(img[..., :3] > img[..., 3:]):
        return None
    det = float(m[0, 0] * m[1, 1] - m[0, 1] * m[1, 0])
    if abs(det) <= 1e-12:
        return None
    ox, oy, x_end, y_end = crop_s
    out = np.zeros((y_end - oy, x_end - ox, 4), dtype=float)
    grid = _affine_subcrop_grid(m, rw, rh, crop_s, scale)
    if grid is None:
        return out
    (sx0, sy0, sx1, sy1), lx, ly, gx, gy = grid
    cov = _affine_rect_sdf_cov(lx, ly, 0.0, 0.0, rw, rh, gx, gy)
    if not np.any(cov > 0.0):
        return out
    sh, sw = img.shape[:2]
    fx = (lx / rw) * sw - 0.5
    fy = (ly / rh) * sh - 0.5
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


def _composite_dx11_affine_image(
    dst: np.ndarray,
    img: np.ndarray,
    m: np.ndarray,
    rw: float,
    rh: float,
    crop_s: tuple[int, int, int, int],
    scale: float,
    op: float,
) -> tuple[bool, np.ndarray | None]:
    """Composite an affine-transformed premultiplied RGBA8 Image onto `dst`; returns `(ok, painted_mask)`."""
    rgba = _sample_dx11_affine_image(img, m, rw, rh, crop_s, scale)
    if rgba is None:
        return False, None
    if op <= 0.0 or not np.any(rgba[..., 3] > 0.0):
        return True, None
    p_rgb = (op * 255.0) * rgba[..., :3]
    p_a = (op * rgba[..., 3])[..., None]
    dst[:] = np.rint(p_rgb + dst * (1.0 - p_a)).astype(np.uint8)
    return True, rgba[..., 3] > 0.0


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
