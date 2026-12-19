"""Textured DSF materials for converted Forza cars: chassis atlas, TEXC, MACO.

A DSF car textures everything through one chassis texture (TEXC in the full
entry, 512x512 DXT5 with 4 mips on the Desanne) and two local materials that
sample it through UV0 (MACO, `g_texDiffuseMap` = the TEXC's UID):

    Chassis  stride-28 submodels, low specular (interior bits, badges)
    Lights   stride-32 submodels, reflective, decal normal map on UV1

The clean exterior entry (N+2000, the one drawn for the player's car) has its
own pair of materials that reference the full entry's TEXC UID, and the
shared paint material overlays the same texture through UV0. Texel alpha is
a specular / glow mask: it follows luminance on chassis texels
(about (lum - 45) * 0.55) and holds the bulb glow on lamp texels.

This module:

- packs the parts of the Forza atlases (nodamage, Lights, and the car's
  wheel.xds for the rims) that textured subsections actually use into one
  DSF atlas (`Texturing`), with solid cells for colour swatches and for the
  plain paint texel;
- encodes it as DXT5 with mips (`encode_dxt5`, `dds_file`);
- installs it: replaces the host TEXC's DDS and keeps every UID, so the
  host materials of all three entries pick it up (`install_full`,
  `install_exterior`);
- renders a textured preview of a VEHC entry (`preview`).

    uv run dsff dsf_materials atlas out/fh1/NIS_370Z_10 --png out/atlas.png
    uv run dsff dsf_materials preview out/370z-tex.sp 452 --png out/tex.png
"""

from __future__ import annotations

import argparse
import copy
import functools
import math
import os
import re
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.formats.chnk import Entry, child, leaf_bytes
from dsfforza.formats.dds import (  # noqa: F401 - re-exported for callers/tests
    DDS_HEADER_SIZE,
    DEFAULT_MIPS,
    _alpha_blocks,
    _blocks,
    _colour_blocks,
    _encode_reusing,
    dds_file,
    dds_header,
    dds_size,
    decode_dds,
    downsample,
    encode_dxt1,
    encode_dxt5,
)
from dsfforza.formats.vehicle_mesh import payload

# The Desanne's chassis texture: DXT5, 4 mip levels, and its plain paint texel.
DEFAULT_SIZE = (512, 512)
# Paint UV0 does not sample the vehicle's texture: both paint materials
# (GLOBAL_Chassis, GLOBAL_Chassis_LOD1) sample the shared SSIC texture
# 00122b73d1fa1227, a 1024 x 512 atlas of masks and parts, and 57 to 91% of
# every vanilla car's paint triangles sit in its (240, 192, 240) block (50 x 50
# texels centred here). UV0 elsewhere draws the paint black or grey
# (research/lights.md, "Paint").
PAINT_TEXEL_UV = (0.8481, 0.7119)  # forza2dsf.PAINT_UV (0.835, 0.703) is inside the same block
# Lamp texel alpha (the Lights shader adds lamp colour x brightness x texel alpha,
# research/lights.md). "matched" (default): a score s = Forza glow mask x (0.6 + 0.4 x
# brightest channel), all 0..1, mapped through a curve per texel hue (red, amber, white) that
# puts the converted texels on vanilla DSF's lamp alpha distribution (quantile match of
# six FH1/FM4 cars against 146 vanilla vehicles, out/lamps/scripts/fit_lut.py). It keeps
# the order of the texels, so hot spots, reflector cells and dark edges stay where
# Forza has them, and a near-black lens only glows where its glow mask is bright.
# Mode "raw" keeps Forza's alpha as is (analysis builds). The earlier modes ("value",
# "luma", "gamma") are described in research/lights.md. Module-level so an A/B build can
# switch it; DSFFORZA_LIGHTS_ALPHA overrides it for port_batch workers.
LIGHTS_ALPHA_MODES = ("matched", "raw")
LIGHTS_ALPHA = os.environ.get("DSFFORZA_LIGHTS_ALPHA", "matched")
if LIGHTS_ALPHA not in LIGHTS_ALPHA_MODES:
    raise ValueError(f"DSFFORZA_LIGHTS_ALPHA={LIGHTS_ALPHA!r}: one of {', '.join(LIGHTS_ALPHA_MODES)}")
# "matched" curves: score knots -> vanilla alpha knots (vanilla percentiles 0, 5, 10, 20,
# ..., 90, 93, 95, 97, 98, 99, 99.5 of amber and of white lamps; red lamps also have
# 85 and 100, LAMP_PERCENTILES). Per hue, not per lamp type: the texels are converted before
# the lamp plan exists, and the two types whose glow players see most have rankings of their own
# (lenses.day_glow onto vanilla's 0x1D alpha, lenses.tail_glow onto its 0x18 alpha). The other
# types the converter gives lamps glow inside vanilla's per-type ranges by day (research/lights.md,
# "Lamp alpha per type, measured by day").
_LAMP_X_RED = (
    0.0,
    0.199,
    0.313,
    0.458,
    0.529,
    0.586,
    0.627,
    0.672,
    0.715,
    0.768,
    0.785,
    0.798,
    0.815,
    0.831,
    0.853,
    0.87,
    0.896,
    0.922,
    0.961,
)
_LAMP_Y_RED = (0, 0, 0, 3, 8, 14, 21, 30, 43, 63, 78, 106, 130, 153, 187, 211, 239, 252, 255)
_LAMP_X_WHITE = (
    0.0,
    0.117,
    0.135,
    0.177,
    0.373,
    0.557,
    0.677,
    0.755,
    0.813,
    0.898,
    0.922,
    0.936,
    0.947,
    0.951,
    0.961,
    0.97,
    0.975,
)
_LAMP_Y_WHITE = (0, 0, 1, 9, 18, 29, 43, 60, 84, 119, 142, 173, 197, 216, 237, 248, 255)
_LAMP_Y_AMBER = (0, 0, 1, 7, 14, 22, 31, 44, 61, 84, 100, 124, 145, 167, 196, 217, 242)
LAMP_CURVES = {
    "red": (_LAMP_X_RED, _LAMP_Y_RED),
    "white": (_LAMP_X_WHITE, _LAMP_Y_WHITE),
    "amber": (_LAMP_X_WHITE, _LAMP_Y_AMBER),
}


# "matched" also darkens red lamp lenses to vanilla's brightness: Forza's red lamp texels
# are brighter (brightest channel median 144, M3 E30 199, DMC-12 158) than vanilla's
# (103), so its lenses looked lit in daylight before any lamp was on. Brightest channel
# x -> at most y (quantile match like the alpha curves; red hue only, never brighter).
_LENS_X_RED = (0, 98, 106, 128, 144, 158, 172, 189, 222, 249, 255)
_LENS_Y_RED = (0, 73, 82, 93, 103, 114, 123, 139, 161, 180, 218)


def _interp(s: float, xs, ys) -> float:
    if s >= xs[-1]:
        return float(ys[-1])
    for i in range(1, len(xs)):
        if s < xs[i]:
            return ys[i - 1] + (s - xs[i - 1]) / (xs[i] - xs[i - 1]) * (ys[i] - ys[i - 1])
    return float(ys[-1])


# Vanilla red lamp alpha at the percentiles LAMP_PERCENTILES (= _LAMP_Y_RED).
LAMP_PERCENTILES = (0, 5, 10, 20, 30, 40, 50, 60, 70, 80, 85, 90, 93, 95, 97, 98, 99, 99.5, 100)
RED_CURVE_MIN_TEXELS = 200  # fewer red lamp texels: the shared red curve
RED_CURVE_SAMPLES = 40000  # about this many texels sampled over a car's lights regions
# Score knots of a car's red curve for different alphas stay at least this far apart. A car whose red texels are
# mostly one flat lens (SUB_WRXSTi_04: 60% of them at 0.69 +- DXT noise) had knots 1e-4
# apart there, so the noise of a flat red lens became alpha 8 to 30 in blotches and the
# lit lamp glowed mottled (user report on out/final4). 0.01 is about the score noise of a
# flat DXT texel (5 levels of the red channel).
RED_CURVE_MIN_GAP = 0.01


def red_lamp_curve(scores: list[float]):
    """One car's red lamp curve: its own red texel scores' percentiles -> vanilla's red
    alpha percentiles, so every car's red lamps land on vanilla's distribution (with one
    curve for all cars a dim Forza mask gave the S2000 a tail median of 2 and the
    Challenger 73; in game the S2000's and S5S's lamps barely lit, run
    20261024-002212). None with too few texels (the shared curve is used)."""
    if len(scores) < RED_CURVE_MIN_TEXELS:
        return None
    ordered = sorted(scores)
    xs = []
    for k, q in enumerate(LAMP_PERCENTILES):
        x = ordered[min(len(ordered) - 1, int(q / 100 * (len(ordered) - 1) + 0.5))]
        if xs:  # knots for one alpha (the zeros at the bottom) only need to stay in order
            x = max(x, xs[-1] + (RED_CURVE_MIN_GAP if _LAMP_Y_RED[k] != _LAMP_Y_RED[k - 1] else 1e-4))
        xs.append(x)
    return tuple(xs), _LAMP_Y_RED


# What a camera straight behind the car sees of vanilla red brake lamps: the brightest channel
# of the texels on the visible lamp surface, area-weighted (orthographic rear view z-buffered
# over the lamp geometry, full entries of 140 vanilla vehicles, pooled; out/emissive/rearlamps.py):
# p5 35, p25 71, median 92, p75 115, p95 153.
VISIBLE_RED_VANILLA_MEDIAN = 92
VISIBLE_RED_MIN_SAMPLES = 400  # fewer visible red lamp samples: the shared lens curve only
VISIBLE_STEP = 0.005  # metres per sample of the rear view


def _shared_lens(v: float) -> float:
    return min(float(v), _interp(v, _LENS_X_RED, _LENS_Y_RED))


def red_lens_scale(visible: list[int]) -> float | None:
    """One car's extra darkening of its red lamp texels: the factor that brings the median
    brightness of its visible red lamp surface (Forza values seen from behind, through the
    shared curve) down to vanilla's visible median; never above 1. The shared curve is
    texel-weighted over every red lamp texel, hidden bulbs and reflectors included, so a car
    whose outer lens is one bright, flat red kept it well above vanilla: the Audi TT RS's tail
    lens (Forza 177, 128 after the shared curve, the vanilla A4 beside it 101) read flat pink in
    daylight whether braking or not (user report on out/testdrive9; run vm-20261024-051926,
    red lamp pixels 224 on the throttle against vanilla's 159 to 178). None with too few
    samples."""
    if len(visible) < VISIBLE_RED_MIN_SAMPLES:
        return None
    ordered = sorted(_shared_lens(v) for v in visible)
    median = ordered[len(ordered) // 2]
    return min(1.0, VISIBLE_RED_VANILLA_MEDIAN / median) if median > 0 else None


# What a camera straight ahead of the car sees of vanilla front lamps: the brightest channel of
# the white texels (lamp_hue) on the visible lamp surface, area-weighted (orthographic front
# view z-buffered over the lamp geometry of the full entries of 142 vanilla vehicles, pooled):
# p5 41, p25 93, median 137, p75 180, p95 230 (per-vehicle median p10 82, p50 134, p90 178).
# Forza's white lamp texels are brighter: the Lotus Carlton's head lamps (a light clear lens
# over a white reflector, baked by lenses.py) 206, the Lancer Evo VI's 173, the M3 E30's 197.
VISIBLE_WHITE_VANILLA_MEDIAN = 137


def fm4_car(car_dir) -> bool:
    """Whether the car comes from FM4 (its folder under out/cache/fm4)."""
    return "fm4" in (p.lower() for p in Path(car_dir).parts)


# FM4 techniques Forza draws without a glow (research/forza-lenses-re.md: their texel alpha is an
# opacity or unread, not a glow mask).
FM4_NO_GLOW = ("head_light", "textured_reflector", "reflector")


def fm4_order(colour: np.ndarray, uvs: np.ndarray, dark: np.ndarray) -> np.ndarray:
    """The glow order of an FM4 car's rear lamp texels (lenses.rear_lamp_glow): FM4's lamp shaders
    glow by the texel colour, BrakeColor x L (research/forza-lenses-re.md), so the texel's linear
    red; texels only the no-glow techniques' triangles (`dark`, FM4_NO_GLOW: reflectors, head lamp
    bowls the plan lights with a tail) sample come last."""
    from dsfforza.convert import _geom

    h, w = colour.shape[:2]
    order = ((colour[..., 0] / 255 + 0.055) / 1.055) ** 2.4
    glowing = np.zeros((h, w), bool)
    sampled = np.zeros((h, w), bool)
    ix, iy, _, at = _geom.texels_many(uvs * (w, h))
    owner = np.repeat(np.arange(len(uvs)), np.diff(at))
    ok = (ix >= 0) & (ix < w) & (iy >= 0) & (iy < h)
    sampled[iy[ok], ix[ok]] = True
    lit = ok & ~dark[owner]
    glowing[iy[lit], ix[lit]] = True
    return np.where(sampled & ~glowing, 0.0, order)


def white_lens_scale(visible: list[int]) -> float | None:
    """One car's darkening of its white lamp texels: the factor that brings the median
    brightness of its visible white front lamp surface (Forza values seen from ahead, lenses
    baked) down to vanilla's visible median; never above 1. Forza's head lamps are light grey
    lenses over white reflectors (the Carlton's lens 195 over a reflector at 205 to 221), so
    they looked lit in daylight with the lamps off, and lit by day (0x1D, research/lights.md)
    the glow on top of them blew them out into white blobs (issue #115). None with too few
    samples."""
    if len(visible) < VISIBLE_RED_MIN_SAMPLES:
        return None
    ordered = sorted(visible)
    median = ordered[len(ordered) // 2]
    return min(1.0, VISIBLE_WHITE_VANILLA_MEDIAN / median) if median > 0 else None


def matched_lamp_texel(
    r: int, g: int, b: int, a: int, red_curve=None, lens_scale=None, white_scale=None
) -> tuple[int, int, int, int]:
    """Vanilla-like lamp texel (LIGHTS_ALPHA "matched"): alpha from the curves, red
    lenses darkened to vanilla's brightness (the shared curve, then this car's
    red_lens_scale), white texels by this car's white_lens_scale (never brighter).
    Alpha is scored on the original texel."""
    alpha = matched_lamp_alpha(r, g, b, a, red_curve)
    hue = lamp_hue(r, g, b)
    if hue == "red":
        v = max(r, g, b)
        if v:
            k = _shared_lens(v) / v * (lens_scale if lens_scale is not None else 1.0)
            r, g, b = (int(c * k + 0.5) for c in (r, g, b))
    elif hue == "white" and white_scale is not None and white_scale < 1.0:
        r, g, b = (int(c * white_scale + 0.5) for c in (r, g, b))
    return r, g, b, alpha


def lamp_hue(r: int, g: int, b: int) -> str:
    """Lamp texel colour class for the "matched" curves."""
    if r > 1.6 * g and r > 1.6 * b:
        return "red"
    if r > 1.2 * b + 20 and g > 0.35 * r and g > 1.2 * b:
        return "amber"
    return "white"


def lamp_score(r: int, g: int, b: int, a: int) -> float:
    """The "matched" ranking: Forza's glow mask, weighted a little by brightness."""
    return (a / 255) * (0.6 + 0.4 * max(r, g, b) / 255)


def matched_lamp_alpha(r: int, g: int, b: int, a: int, red_curve=None) -> int:
    """Vanilla-like lamp alpha from a Forza lamp texel (LIGHTS_ALPHA "matched");
    red_curve: this car's own (score knots, alpha knots) for red texels."""
    hue = lamp_hue(r, g, b)
    xs, ys = red_curve if hue == "red" and red_curve else LAMP_CURVES[hue]
    return int(_interp(lamp_score(r, g, b, a), xs, ys) + 0.5)


DEFAULT_PLAIN = (74, 72, 74, 15)
# Chassis texels (not lamps): alpha follows luminance, as on vanilla chassis
# textures (module docstring): (lum - CHASSIS_ALPHA_LUM) x CHASSIS_ALPHA_GAIN.
CHASSIS_ALPHA_LUM, CHASSIS_ALPHA_GAIN = 45, 0.55
# nodamage texels this transparent and this bright are the paint-through body
# area (white, alpha 0): they get the plain texel, and no cockpit tone.
PAINT_THROUGH_ALPHA, PAINT_THROUGH_MIN_RGB = 16, 200


def _paint_through(family: str, r: int, g: int, b: int, a: int) -> bool:
    return fm.base_family(family) == fm.NODAMAGE and a < PAINT_THROUGH_ALPHA and min(r, g, b) > PAINT_THROUGH_MIN_RGB


# Rear lamp lenses (Texturing.is_lens): a lamp-cover glass subsection behind
# this Forza z (front is -z; the 40 testdrive cars' rear lenses sit at +1.5 to
# +2.5) whose mean texel is this much redder than green and blue, and this
# opaque. Matches the M3 E30, Silvia, 300C, M5 E28, 205 T16 and DMC-12 tail
# lenses (red minus max(green, blue) 98 to 135, alpha 138 to 241); clear and
# smoked covers (Supra, RX-7, IS F, Range Rover: 13 to 58) stay glass.
LENS_REAR_Z, LENS_MIN_RED, LENS_MIN_ALPHA = 0.5, 80, 128
# Lamp-cover techniques whose texels Forza draws (lights_glass: texel x GlassColor, alpha
# capped by GlassMaxOpacity). Plain `glass` samples no texture at all (shaders_v16.fxobj:
# its pixel shaders read only the environment and damage-glass maps; colour GlassColor,
# opacity from the Fresnel term), so its UVs' texels are never seen: the Devon GTX's clear
# tail covers sit on flat red texels, and moved to the atlas they hid the lamp as a flat red
# plate (issue #160).
TEXTURED_COVERS = ("lights_glass",)  # lights_gls_noemit is lamp glass (lenses.NO_GLOW_GLASS)
# Textured lamp covers (Texturing.lamp_cover) are baked over the lamp when a Lights-atlas surface
# lies up to COVER_DEPTH behind this share of their area. Plain `glass` over a lamp stays DSF window
# glass: Forza draws it at opacity GlassColor.w (0.3) plus the Fresnel term, blended in its square
# light space, so one layer keeps (1 - opacity)^2, 26% of the lamp head-on; DSF window glass keeps
# about half (research/forza-lenses-re.md section 7, research/lights-re.md). Left out (#160, #247,
# #284) the lamp showed whole, about four times Forza's.
COVER_MIN_SHARE, COVER_DEPTH = 0.3, 0.3
# A lamp cover whose Lights texels are this share or more of its lenses' texels is a second skin
# over them (_bake_lenses): left out.
COVER_ON_LENS = 0.9
# A tiling lamp part with at most this share of its UV area past the tiles its triangles are laid
# from (each triangle's UV centroid's) is unwrapped, that area clamped into the tile (unwrap_tiles).
# Roster (out/l6/tile_area.py): the KIA Forte Koup's bowls 0.4%, the Mini JCW's reflector 0.9%,
# the Shelby GT500 13's boot tail lamp 14 to 22%; parts past it are LOD 5's few large triangles.
TILE_CROSS_SHARE = 0.25
WINDOW_SECTIONS = ("glassf", "glassr", "glasslf", "glassrf", "glasslm", "glassrm", "glasslr", "glassrr", "glasst")

CHASSIS, LIGHTS_MAT = "chassis", "lights"
OPTICS_MUL_PREFIX = "optics_mul_"
OPTICS_COV_TEX_PREFIX = "optics_cov_tex_"
OPTICS_COV_PLAIN_PREFIX = "optics_cov_plain_"
OPTICS_BACKING_PREFIX = "optics_backing_"
OPTICS_GLASS_PREFIX = "optics_glass_"
GLASS_TEMPLATES = (bytes.fromhex("001283369afd1027"), bytes.fromhex("10122b9953b14e2a"))


@functools.lru_cache(maxsize=1)
def _pwl_lin_lut() -> np.ndarray:
    from dsfforza.convert import lamp_shaders

    return np.array([lamp_shaders._pwl_gamma_to_linear(i) for i in range(256)], dtype=np.float64)


def _clear_day_knee_batch(lin: np.ndarray) -> np.ndarray:
    """Exact DSF ClearDay unclipped, non-blooming linear albedo ceiling `paint.knee(h)`
    (research/paint-re.md section 7) evaluated vectorized over linear RGB (..., 3) in [0, 1]."""
    from dsfforza.convert import paint

    peak = lin.max(axis=-1)
    safe_peak = np.where(peak > 0.0, peak, 1.0)
    hue = lin / safe_peak[..., None]
    y709 = hue @ paint.REC709
    y601 = np.maximum(hue @ paint.REC601, 1e-12)
    x = 2.0 / (1.0 - y709 + np.sqrt((1.0 - y709) ** 2 + 4.0 * y709 / (paint.WHITE**2)))
    bright = (1.0 + paint.LA_REF + paint.BLOOM_THRESHOLD) / y601
    cap = np.minimum(1.0, np.minimum(x / paint.exposure(paint.LA_REF), bright) / paint.LIGHT_SUN)
    return np.where(peak > 0.0, cap, 1.0)


def _derived_lamp_rgb_batch(r: np.ndarray, g: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Derived Forza Lights.xds -> DSF Lights sRGB bytes (..., 3) with zero hue threshold:
    Xenos hardware PWLGammaToLinear -> hue-preserving scale by ClearDay's paint.knee(h)
    ceiling -> D3D9 sRGB encode (forza-lenses-re.md section 1 & 11, paint-re.md section 7)."""
    from dsfforza.convert import paint

    lut = _pwl_lin_lut()
    lin = np.stack((lut[r], lut[g], lut[b]), axis=-1)
    albedo = lin * _clear_day_knee_batch(lin)[..., None]
    return np.clip(np.rint(paint.encode_srgb(albedo) * 255.0), 0.0, 255.0).astype(np.uint8)


def derived_lamp_rgb(r: int, g: int, b: int) -> tuple[int, int, int]:
    """Scalar exact equivalent of _derived_lamp_rgb_batch for one Forza Lights.xds texel."""
    from dsfforza.convert import paint

    lut = _pwl_lin_lut()
    lin = np.array([lut[r], lut[g], lut[b]], dtype=np.float64)
    albedo = lin * paint.knee(lin)
    srgb = paint.encode_srgb(albedo)
    return tuple(int(max(0, min(255, round(float(c) * 255.0)))) for c in srgb)


def is_atlas_kind(kind) -> bool:
    """Texturing.material kinds drawn through the atlas: the host Chassis and Lights
    materials, the gloss copies of the Lights one (GLOSS_PREFIX), the wheel's blur disc
    (WHEEL_BLUR_MAT), and textured native lamp-optics materials (OPTICS_MUL_PREFIX,
    OPTICS_COV_TEX_PREFIX, OPTICS_BACKING_PREFIX, OPTICS_GLASS_PREFIX)."""
    return kind in (CHASSIS, LIGHTS_MAT, WHEEL_BLUR_MAT) or (
        isinstance(kind, str)
        and kind.startswith(
            (GLOSS_PREFIX, OPTICS_MUL_PREFIX, OPTICS_COV_TEX_PREFIX, OPTICS_BACKING_PREFIX, OPTICS_GLASS_PREFIX)
        )
    )


# --- the wheel's speed-blur disc (forza2dsf.wheel_blur_section) ------------------------
#
# The disc draws with a copy of DSF's shared GLOBAL_Wheel_Blur_SpokeDisc (_LOD1 in the
# exterior), its texture swapped for the car's atlas: the slot of Forza's spinning-wheel picture
# (fm.WHEEL_BLUR), whose texels are replaced by the converted rim spinning (wheel_blur_ramp,
# research/forza-lamps-blur-re.md section 2.4). The disc's program (GPCH 114/120) draws
# `light x tex.r x g_vec4WheelBlurColour` at opacity `tex.b x opacity`; a port's rim keeps drawing
# under it (its Chassis and gloss programs don't read the fade byte), so the disc is opaque (blue
# 255) and carries the whole spinning look. A wheel spinning shows, at each radius, the mean of
# what is drawn round that circle, so per ring:
#     M(r)  = the rotational mean of the linear albedo the converted rim is drawn with (the front-
#             most non-disc, non-tyre surface of the wheel model along the axle; nothing, albedo 0,
#             where the spokes leave a gap)
#     C     = one RGB per car, g_vec4WheelBlurColour: M's area-weighted mean, its largest channel 1
#     tex.r = encode_sRGB(lum(M(r)) / lum(C)), clipped at 1
# The disc's vertex sky on each ring is the rim's there (forza2dsf.wheel_blur_skies), so the light
# it is drawn with is the rim's too. The disc is blurred, so WHEEL_BLUR_TEXELS across are enough
# (the slot weighted down to it, which the atlas's uniform scale takes down to 50 to 120 texels).
# The disc's program (GPCH 114/120, research/forza-lamps-blur-re.md 2.1) samples g_samDiffuseMap
# with D3DSAMP_SRGBTEXTURE enabled (confirmed-static: Driver.exe 0xbc017e reads
# DDS_HEADER.dwCaps & 0x8000 -> SamplerStateCache::Flush 0xbc3b2c; vanilla SpokeDisc
# 0012622354a4c428, GLOBAL_Tyre 00122b7bf7fa1227, and 150/150 vanilla host chassis textures set
# 0x409008, which dds_file copies via template), so tex.r, tex.g and tex.b are decoded from sRGB
# to linear while tex.a stays linear.
# In GPCH 120, tex.g is both the specular intensity (max(R.V, 1e-4)^g_hSpecularPower x tex.g x
# s_LightSpecularColour x dirAmount) and the reflection mask (tex.g x g_hReflectionAmount x
# max(g_fCubemapFresnelMin, 1 - N.V + g_hReflectionFresnelBias)). wheel_blur_gloss derives the
# disc copy's four material floats and per-ring linear tex.g(r) from the rim's own drawn DSF
# materials (GlossMaterial, Chassis, GLOBAL_Tyre), conserving total specular flux, total
# reflection across N.V, and per-ring total ClearDay gloss flux (#700).
WHEEL_BLUR_MAT = "wheel_blur"
SPOKE_DISC_MATERIALS = (bytes.fromhex("001262258aa7c428"), bytes.fromhex("10122b9e53b14e2a"))  # full, exterior
SPOKE_DISC_TEXTURE = bytes.fromhex("0012622354a4c428")  # the vanilla disc picture they sample
WHEEL_BLUR_TEXELS = 128
WHEEL_BLUR_LAYOUT = (20, 7)  # stride, MODL flag (alpha-blended)
# Rings and angles the rim is sampled on (wheel_blur_ramp): finer than the disc's texels (the slot
# holds at most WHEEL_BLUR_TEXELS across, so a ring per texel of its radius), angles enough for a
# mean over a dozen spokes.
WHEEL_BLUR_RINGS = 64
WHEEL_BLUR_ANGLES = 180


# What the wheel parts drawn on the shared tyre texture GLOBAL_Tyre (SSIC 00122b7bf7fa1227: red
# the grey level, green the specular/reflection mask) are drawn with at their forza2dsf.WHEEL_UV
# swatches, read from the vanilla archive (car_render._decode_texture). The brake rotor
# (forza2dsf.brake_rotor_section; all 68 ROTOR_TYRE_SWATCHES plus Xenos-decoded shared/rotor0.xds
# FH1 fallbacks ROTOR_DISC R 128 / G 240 and ROTOR_HUB R 21 / G 0; #524) and the rims without the
# car's wheel texture or whose Forza UVs tile (fm.resolve kind "tiling": the Cayenne 12's and
# GTO 97's rim), by wheel_role: rim (0.906, 0.0078) R 131 / G 190, inner (0.4375, 0.0547) R 65 /
# G 5, chrome (0.117, 0.0078) R 197 / G 239.
def _build_tyre_swatches() -> tuple[dict[str, int], dict[str, int]]:
    from dsfforza.convert.forza2dsf.wheels import ROTOR_TYRE_SWATCHES

    red = {"dsf_rotor_disc": 128, "dsf_rotor_hub": 21, "rim": 131, "inner": 65, "chrome": 197}
    green = {"dsf_rotor_disc": 240, "dsf_rotor_hub": 0, "rim": 190, "inner": 5, "chrome": 239}
    for name, _, r, g in ROTOR_TYRE_SWATCHES:
        red[name] = r
        green[name] = g
    return red, green


TYRE_SWATCH_RED, TYRE_SWATCH_GREEN = _build_tyre_swatches()
# Confirmed-static DSF material constants read from vanilla MACOs (all 289 host Chassis, all 287
# host Lights, and SSIC GLOBAL_Tyre / GLOBAL_Tyre_LOD1).
CHASSIS_SPECULAR_INTENSITY = 0.03
CHASSIS_SPECULAR_POWER = 24.0
TYRE_SPECULAR_POWER = 30.0
TYRE_REFLECTION_AMOUNT = 0.5
TYRE_FRESNEL_MIN = 0.2
LIGHTS_FRESNEL_MIN = 0.2
LIGHTS_SPECULAR_POWER = 150.0
# Highest g_hSpecularPower shipped on vanilla vehicle materials (GLOBAL_Chassis(_LOD1) paint and
# GLOBAL_Glass(_LOD1) in SSIC; research/paint-re.md section 2). Used to cap g_hSpecularPower when
# lifting tex.g above DXT5's 6-bit green floor for reflection-only/near-zero-specular chrome rims.
VANILLA_MAX_SPECULAR_POWER = 1500.0
_LUMA = np.array([0.2126, 0.7152, 0.0722])
# Discrete hemisphere quadrature grid over mu = N.V in [0, 1] (41 trapezoidal samples, uniform in
# mu = solid angle dOmega = 2 pi dmu) and 99 candidate knees for fitting GPCH 120's piecewise-
# linear Fresnel max(F_min, 1 - mu + bias). Against a 4001-sample / 1000-knee reference, relative
# RMSE differs by <= 0.00113 and hemispherical mean by <= 0.0005 across Tyre, rim and chrome curves.
_BLUR_MU = np.linspace(0.0, 1.0, 41)
_BLUR_W_MU = np.full_like(_BLUR_MU, 1.0 / (len(_BLUR_MU) - 1))
_BLUR_W_MU[0] *= 0.5
_BLUR_W_MU[-1] *= 0.5
_BLUR_FRESNEL_KNEES = np.linspace(0.02, 1.0, 99)
# ClearDay linear-light flux factors for weighting GPCH 120's specular and reflection terms when
# one per-ring tex.g(r) represents both (confirmed-runtime constants from research/paint-re.md
# section 2; wheel open sky ao = 0.5 from research/wheels.md, averaged over sunlit and shaded
# sides of the car; SSIC cubemap 00122b6970fa1227 mean linear Rec. 709 luminance 0.2126):
#   s_LightSpecularColour = (40, 39.125, 30.194) -> luma 38.6662068;
#   dirAmount_sun = 1 + 0.66 * (0.5 - 1) = 0.67 (g_vDirectionalOcclusionAmount = 0.66)
#     -> _BLUR_SPEC_FLUX = 38.6662068 * 0.5 * 0.67 = 12.953179278;
#   shadowMod_sun = 0.638 * 0.67 + 0.112 * 0.5 + 0.25 = 0.73346;
#   shadowMod_shade = 0.112 * 0.5 + 0.25 = 0.3060; g_fTexMul2.z = 3.0 (vehEnvmapmultiplier)
#     -> _BLUR_REFL_FLUX = 0.2126 * 3.0 * 0.5 * (0.73346 + 0.3060) = 0.331483794.
_BLUR_SPEC_FLUX = float(np.array([40.0, 39.125, 30.194]) @ _LUMA) * (0.5 * (1.0 + 0.66 * (0.5 - 1.0)))
_BLUR_REFL_FLUX = 0.2126 * 3.0 * (0.5 * ((0.638 * 0.67 + 0.112 * 0.5 + 0.25) + (0.112 * 0.5 + 0.25)))


def _srgb_decode(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _srgb_encode(c: np.ndarray) -> np.ndarray:
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


# Smallest nonzero RGB565 6-bit green endpoint in DXT5 (g6 = 1 -> 8-bit 4, formats/dds.py): flat
# blocks below 3 round to 0, so zero/near-zero-specular chrome rims fall back to the rim's own
# reflection-weighted g_hReflectionAmount instead of collapsing their green channel to 0.
_DXT5_GREEN_LSB = float(_srgb_decode(np.array(4 / 255.0)))


def _fit_disc_fresnel(refl_mu: np.ndarray) -> tuple[float, float, float]:
    """Discrete solid-angle L2 fit (41-point trapezoidal quadrature on _BLUR_MU, 99 candidate
    knees on _BLUR_FRESNEL_KNEES) of GPCH 120's piecewise-linear Fresnel curve
    A * max(F_min, 1 - mu + bias) = c0 + A * max(0, mu_k - mu) to the rim's area-weighted
    reflection curve `refl_mu`. Returns (A_tot, F_min, bias)."""
    y = np.asarray(refl_mu, dtype=np.float64)
    y = np.where(np.isfinite(y), np.maximum(y, 0.0), 0.0)
    y_mean = float(y @ _BLUR_W_MU)
    if y_mean <= 1e-12:
        return 0.0, TYRE_FRESNEL_MIN, 0.0
    # Flat-Fresnel candidate (chrome: max(1, 1 - mu - 1) = 1 for all mu >= 0)
    best = (y_mean, 1.0, -1.0)
    best_err = float(((y - y_mean) ** 2) @ _BLUR_W_MU)
    ramp = np.maximum(0.0, _BLUR_FRESNEL_KNEES[:, None] - _BLUR_MU[None, :])
    r_mean = ramp @ _BLUR_W_MU
    dr = ramp - r_mean[:, None]
    denom = (dr * dr) @ _BLUR_W_MU
    valid = denom > 1e-18
    slope = np.where(valid, ((dr * (y - y_mean)[None, :]) @ _BLUR_W_MU) / np.where(valid, denom, 1.0), 0.0)
    c0 = y_mean - slope * r_mean
    ok = valid & (c0 >= 0.0) & (slope > 1e-12)
    if ok.any():
        yhat = c0[ok, None] + slope[ok, None] * ramp[ok]
        errs = ((yhat - y[None, :]) ** 2) @ _BLUR_W_MU
        k = int(np.argmin(errs))
        if float(errs[k]) < best_err:
            a = float(slope[ok][k])
            f_min = float(c0[ok][k]) / a
            mu_k = float(_BLUR_FRESNEL_KNEES[ok][k])
            best = (a, f_min, f_min + mu_k - 1.0)
    return best


def _sanitize_nonneg(arr: np.ndarray) -> np.ndarray:
    a = np.asarray(arr, dtype=np.float64)
    return np.where(np.isfinite(a), np.maximum(a, 0.0), 0.0)


def _fallback_reflection_green(
    r_ring_hem: np.ndarray,
    r_tot_hem: float,
    e_tot: float,
    refl_amt_w: np.ndarray,
    w_r: np.ndarray,
) -> np.ndarray:
    """Per-ring linear green for reflection-dominated wheels whose specular mean s_tot lies below
    _DXT5_GREEN_LSB: follows r_ring_hem without clipping 1.0, scaled to stay cleanly representable
    in DXT5 6-bit green while allowing g_hSpecularPower <= VANILLA_MAX_SPECULAR_POWER to conserve
    hemispherical specular flux e_tot (or minimizing the residual lobe when e_tot == 0)."""
    g_unit = r_ring_hem / r_tot_hem
    g_cap = 1.0 / max(float(g_unit.max()), 1e-12)
    if e_tot > 1e-12:
        g_target = min(g_cap, max(_DXT5_GREEN_LSB, e_tot * (VANILLA_MAX_SPECULAR_POWER + 1.0)))
    else:
        a_rim = float(refl_amt_w @ w_r) / r_tot_hem
        g_rim = (r_tot_hem / a_rim) if a_rim > 1e-12 else r_tot_hem
        g_target = min(g_cap, max(_DXT5_GREEN_LSB, g_rim))
    return g_target * g_unit


def wheel_blur_gloss(
    rr: np.ndarray,
    spec_i: np.ndarray,
    spec_e: np.ndarray,
    refl_mu: np.ndarray,
    refl_amt_w: np.ndarray,
) -> tuple[np.ndarray, dict[str, float]]:
    """Derive the blur disc's per-ring linear green channel g(r) and GPCH 120 MACO float
    parameters from the spinning rim's per-ring rotational means (#700):
    - spec_i(r): mean specular intensity s;
    - spec_e(r): mean hemispherical specular flux s / (p + 1);
    - refl_mu(r, mu): mean reflection coefficient over _BLUR_MU;
    - refl_amt_w(r): mean of (hemispherical reflection x material g_hReflectionAmount).
    Computes g_hSpecularPower and g_hReflectionAmount against the quantized disc green G_tot so
    hemispherical specular flux (G_tot / (p + 1) = E_tot, capped at VANILLA_MAX_SPECULAR_POWER)
    and total reflection across viewing angles are conserved together."""
    rr_c = _sanitize_nonneg(rr)
    spec_i_c = _sanitize_nonneg(spec_i)
    spec_e_c = _sanitize_nonneg(spec_e)
    refl_mu_c = _sanitize_nonneg(refl_mu)
    refl_amt_c = _sanitize_nonneg(refl_amt_w)
    if not len(rr_c):
        return np.zeros(0, dtype=np.float64), {
            "g_hSpecularPower": VANILLA_MAX_SPECULAR_POWER,
            "g_hReflectionAmount": 0.0,
            "g_fCubemapFresnelMin": TYRE_FRESNEL_MIN,
            "g_hReflectionFresnelBias": 0.0,
        }
    area = rr_c * (rr_c[1] - rr_c[0] if len(rr_c) > 1 else 1.0)
    area_sum = float(area.sum())
    w_r = (area / area_sum) if area_sum > 1e-12 else np.full(len(rr_c), 1.0 / len(rr_c))
    s_tot = float(spec_i_c @ w_r)
    e_tot = float(spec_e_c @ w_r)
    r_tot_mu = w_r @ refl_mu_c
    r_ring_hem = refl_mu_c @ _BLUR_W_MU
    r_tot_hem = float(r_ring_hem @ w_r)
    a_tot, f_min, bias = _fit_disc_fresnel(r_tot_mu)
    if r_tot_hem > 1e-12 and s_tot < _DXT5_GREEN_LSB:
        g_raw = _fallback_reflection_green(r_ring_hem, r_tot_hem, e_tot, refl_amt_c, w_r)
    elif s_tot > 0.0:
        flux = _BLUR_SPEC_FLUX * spec_e_c + _BLUR_REFL_FLUX * r_ring_hem
        flux_tot = float(flux @ w_r)
        g_raw = (s_tot * flux / flux_tot) if flux_tot > 1e-18 else spec_i_c
    else:
        g_raw = np.zeros_like(spec_i_c)
    green = np.clip(g_raw, 0.0, 1.0)
    g_q = _srgb_decode(np.rint(_srgb_encode(green) * 255.0) / 255.0)
    g_tot = float(g_q @ w_r)
    a_disc = (a_tot / g_tot) if g_tot > 1e-12 and a_tot > 0.0 else 0.0
    p_disc = (
        min(VANILLA_MAX_SPECULAR_POWER, max(1.0, g_tot / e_tot - 1.0))
        if e_tot > 1e-12 and g_tot > 1e-12
        else VANILLA_MAX_SPECULAR_POWER
    )
    params = {
        "g_hSpecularPower": float(p_disc),
        "g_hReflectionAmount": float(a_disc),
        "g_fCubemapFresnelMin": float(f_min),
        "g_hReflectionFresnelBias": float(bias),
    }
    return green, params


def rim_rotational_mean(tris, colours, centre, radius: float, rings=WHEEL_BLUR_RINGS, angles=WHEEL_BLUR_ANGLES):
    """The rotational mean M(r) of the converted rim (research/forza-lamps-blur-re.md 2.4).
    tris: (n, 3, 3) positions of the rim's triangles in the Forza wheel frame (axle along x, the
    face toward -x); colours: (triangle index, barycentric weights (k, 3)) -> the linear RGB the
    rim is drawn with there (k, 3). On `rings` rings
    from the centre (y, z) to `radius`, `angles` samples each, the front-most triangle along the
    axle (smallest x, forza2dsf.face_raster) gives the colour; a sample no triangle covers counts
    as 0 (nothing drawn there). Returns (ring radii (rings,), M (rings, 3))."""
    from dsfforza.convert.forza2dsf.wheels import face_raster

    rr = (np.arange(rings) + 0.5) / rings * radius
    index, weights = face_raster(tris, centre, rr, angles)
    rgb = np.zeros((rings, angles, 3))
    for t in np.unique(index[index >= 0]):
        sel = index == t
        rgb[sel] = colours(int(t), weights[sel])
    return rr, rgb.mean(1)


def _disc_map(sections):
    """The blur disc's map from its UV0 to the wheel's (y, z): a least-squares fit of (u, v, 1)
    -> (y, z) over the disc's vertices (forza2dsf.wheel_blur_section) that aren't clamped at the
    picture's edge; returns (map (3, 2), those vertices' (y, z) (n, 2)), or None without a disc."""
    rows, yz = [], []
    for s in sections:
        for sub in s.subsections:
            if sub.material != fm.WHEEL_BLUR_TECHNIQUE:
                continue
            m = fm.resolve(s, sub, fm.classify_wheel)
            pool = s.vertices_for(sub)
            for i in {i for t in sub.triangles() for i in t}:
                u, v = m.uv(pool[i].uv0)
                if 0.0 < u < 1.0 and 0.0 < v < 1.0:
                    rows.append((u, v, 1.0))
                    yz.append(pool[i].position[1:])
    if len(rows) < 3:
        return None
    return np.linalg.lstsq(np.array(rows), np.array(yz), rcond=None)[0], np.array(yz)


def wheel_blur_ramp(
    radius_of_texel: np.ndarray, rr: np.ndarray, mean: np.ndarray, green: np.ndarray | None = None
) -> tuple[bytearray, tuple[float, float, float]]:
    """The disc's texels from the rim's rotational mean (rim_rotational_mean, wheel_blur_gloss):
    per texel, its radius on the wheel (radius_of_texel, (h, w) in metres; NaN off the disc) ->
    red encode_sRGB(lum(M(r)) / lum(C)) with C the area-weighted mean of M, its largest channel 1
    (g_vec4WheelBlurColour); green encode_sRGB(green(r)) (0 when omitted); blue and alpha 255
    (opaque). Returns (RGBA bytes, C)."""
    area = rr * (rr[1] - rr[0] if len(rr) > 1 else 1.0)  # a ring's area is 2 pi r dr
    mean_rgb = (mean * area[:, None]).sum(0) / max(float(area.sum()), 1e-12)
    tint = mean_rgb / mean_rgb.max() if mean_rgb.max() > 0 else np.ones(3)
    level = (mean @ _LUMA) / max(float(tint @ _LUMA), 1e-12)
    r = np.nan_to_num(radius_of_texel, nan=float(rr[-1]))
    red = _srgb_encode(np.interp(r, rr, level))
    h, w = radius_of_texel.shape
    out = np.empty((h, w, 4), dtype=np.uint8)
    out[..., 0] = np.rint(red * 255)
    if green is not None:
        out[..., 1] = np.rint(_srgb_encode(np.interp(r, rr, green)) * 255)
    else:
        out[..., 1] = 0
    out[..., 2] = 255
    out[..., 3] = 255
    return bytearray(out.tobytes()), (float(tint[0]), float(tint[1]), float(tint[2]))


def blur_disc_material(
    stream, drsp: Entry, source: Entry, texture: bytes, uid: bytes, params: dict[str, float] | None = None
) -> bytes:
    """Add to `drsp` (after its last TEXC/MACO) a copy of the shared SpokeDisc MACO `source`
    sampling `texture` under `uid`, with float `params` applied (set_material_params); returns
    the UID."""
    kids = list(drsp.children)
    at = max([i for i, e in enumerate(kids) if e.tag in ("TEXC", "MACO")], default=-1) + 1
    maco = retarget_material(stream, source, {SPOKE_DISC_TEXTURE: texture}, uid)
    if params:
        set_material_params(stream, maco, params)
    kids.insert(at, maco)
    drsp.children = kids
    return uid


def shared_macos(stream, entries, uids) -> dict[bytes, Entry]:
    """{uid: MACO} of these shared materials in the archive's SSIC chunk."""
    from dsfforza.formats.vehicles import find

    found: dict[bytes, Entry] = {}
    wanted = set(uids)

    def walk(e):
        if e.tag == "MACO":
            uid = current(stream, child(e, "MAHE"))[:8]
            if uid in wanted:
                found[uid] = e
            return
        for c in e.children or []:
            walk(c)

    walk(find(entries, "SSIC"))
    return found


# Atlas weight of the wheel texture against nodamage/Lights (DSF texels per
# wheel.xds texel = WHEEL_WEIGHT x the atlas's uniform scale, at most 1). A
# wheel.xds bigger than WHEEL_TEXELS (512² on the Veyron and 300C; 256² on 36 of
# the 40 testdrive cars, 128² on two) is weighted down to that size, so one
# detailed wheel doesn't shrink the rest of the car's atlas (the Veyron's
# nodamage scale went from 0.59 to 0.49 without it).
WHEEL_WEIGHT = 1.0
WHEEL_TEXELS = 256
DROP = "drop"  # triangle_uvs tag: leave this triangle out (alpha-tested away in Forza)
# Trim artwork (src/dsfforza/convert/trim_art.py: the Alfa GTA's quadrifoglio badges,
# the Crossfire's vent strakes) goes through the atlas unless that leaves the car less
# than this share of the atlas scale it has without it; then each of its subsections
# takes one flat colour. 60 tiny `misc` triangles of the Jeep GC SRT8's headlamps
# (a 365 x 15 texel strip) took it from 0.479 to 0.324, the DB9's 4 bumper_frame
# triangles from 0.75 to 0.63 (research/forza-materials.md, "Trim artwork").
# Dark trim detail (trim_art.DETAIL_TECHNIQUE: the Cougar Eliminator's grille bars) goes
# first: past the share it takes one flat colour per subsection and the artwork is tried
# again on its own.
ART_TECHNIQUES = ("dsf_trim_art", "dsf_trim_art_lights")  # trim_art.ART_TECHNIQUE
DETAIL_TECHNIQUES = ("dsf_trim_detail",)  # trim_art.DETAIL_TECHNIQUE
# trim_art.GREY_TECHNIQUE and GLOSS_TECHNIQUE: one flat colour cell each
GREY_TECHNIQUES = ("dsf_trim_grey", "dsf_trim_gloss")
ART_MIN_SCALE_SHARE = 0.9

# --- gloss: Forza's specular and reflection on trims and rims ------------------------
#
# Forza adds a specular and a cube-map reflection to its trims and rims
# (fm.gloss_params; research/forza-materials.md, "Gloss"). The host Chassis material the
# atlas trims and rims draw with has almost none (g_hSpecularIntensity 0.03 x texel
# alpha, power 24, no reflection), the shared trim even less (0.01 x the shared
# texture's green). The host's Lights material, the vanilla cars' reflective one, runs a
# program (SSIC GPCH d3f06377, _LOD1: ef85326d) that draws the atlas RGB lit like the
# Chassis one plus
#     g_hSpecularIntensity x (R.V)^g_hSpecularPower x the sun's specular colour
#   + env x saturate(texel G x g_hReflectionAmount
#                    x max(g_fCubemapFresnelMin, (1 - N.V)^g_hFresnelPower + g_hReflectionFresnelBias))
#   + texel alpha x the colour of the vertex's lamp (semantic 9 byte 2; 0 = no lamp, none)
# so copies of it with their own parameters (GlossMaterial; installed next to the host's
# materials in the full and exterior entries, gloss_entries) draw Forza's terms: the
# specular unmasked like Forza's and with its power (Forza's is Phong too: the view's
# reflection vector, the one its cube map reads, dotted with the light, to
# SpecularPower), the reflection with Schlick's Fresnel (power 5, bias F0), divided by
# the texel's green that masks it.
GLOSS_PREFIX = "gloss"  # Texturing.material kinds "gloss0", "gloss1"...: GlossMaterial n
GLOSS_SPECULAR_SCALE = float(os.environ.get("DSFFORZA_GLOSS_SPEC", "0.01"))  # DSF intensity per Forza SpecularAmount
GLOSS_REFLECTION_SCALE = float(os.environ.get("DSFFORZA_GLOSS_REFL", "0.5"))  # DSF reflection per Forza's
# Forza's power over DSF's for the same highlight: 1, both are (R.V)^p. A ratio of 4
# (Forza taken as Blinn's (N.H)^p) made every lobe four times broader, and a flat black
# trim lit end to end in the sun (the Camaro ZL1 12's splitter).
GLOSS_POWER_RATIO = 1.0
GLOSS_POWER_RANGE = (4.0, 150.0)  # broader lobes light whole panels in the sun
GLOSS_INTENSITY_MAX = 0.0625  # some cars set SpecularAmount 12 (the Boss 429's plastic2)
GLOSS_GREEN_FLOOR = 16  # texel green the reflection amount is scaled for at least: regions (texels vary)
GLOSS_CELL_GREEN_FLOOR = 2  # ... and colour cells (one exact colour: the Cougar's scoop sides, 4)
GLOSS_REFLECTION_MAX = 16.0
GLOSS_MIN = 0.005  # specular intensity and reflection below this: none (both: no gloss material)
GLOSS_MAX_MATERIALS = 12  # per entry; more distinct ones merge into the nearest
# Grid steps (ratios) of the parameters: few distinct materials, a reflection within a
# factor of 2 of Forza's.
GLOSS_STEPS = {"intensity": 2.0, "power": 2**0.5, "reflection": 4.0}
CHROME_FRESNEL = (16.0, 1.0)  # (power, bias): chrome reflects alike at every angle
GLOSS_FRESNEL_POWER = 5.0


def _q(value: float, step: float = 2**0.5) -> float:
    """value rounded to a geometric grid (steps of `step`), 3 significant digits."""
    if value <= 0:
        return 0.0
    return float(f"{step ** math.floor(math.log(value, step) + 0.5):.3g}")


@dataclass(frozen=True, order=True)
class GlossMaterial:
    """The parameters of one copy of the host Lights material (see GLOSS_PREFIX)."""

    intensity: float  # g_hSpecularIntensity
    power: float  # g_hSpecularPower
    reflection: float  # g_hReflectionAmount
    fresnel_power: float  # g_hFresnelPower
    bias: float  # g_hReflectionFresnelBias

    def params(self) -> dict[str, float]:
        return {
            "g_hSpecularIntensity": self.intensity,
            "g_hSpecularPower": self.power,
            "g_hReflectionAmount": self.reflection,
            "g_hFresnelPower": self.fresnel_power,
            "g_hReflectionFresnelBias": self.bias,
        }


def gloss_material(g: fm.Gloss, green: float, floor: float = GLOSS_GREEN_FLOOR) -> GlossMaterial | None:
    """The DSF material for a Forza technique's gloss `g` on texels whose green averages
    `green` (0..255, as drawn; at least `floor`); None when both terms are negligible."""
    specular = min(GLOSS_INTENSITY_MAX, GLOSS_SPECULAR_SCALE * g.specular)
    intensity = _q(specular, GLOSS_STEPS["intensity"]) if specular >= GLOSS_MIN else 0.0
    power = _q(min(GLOSS_POWER_RANGE[1], max(GLOSS_POWER_RANGE[0], g.power / GLOSS_POWER_RATIO)), GLOSS_STEPS["power"])
    reflection = GLOSS_REFLECTION_SCALE * g.reflection
    amount = _q(min(GLOSS_REFLECTION_MAX, reflection * 255 / max(green, floor)), GLOSS_STEPS["reflection"])
    if not intensity and reflection < GLOSS_MIN:
        return None
    if g.fresnel_scalar is None:
        fresnel_power, bias = CHROME_FRESNEL
    else:
        fresnel_power, bias = GLOSS_FRESNEL_POWER, round(g.f0, 3)
    if reflection < GLOSS_MIN:
        amount = 0.0
    return GlossMaterial(intensity, power if intensity else 1.0, amount, fresnel_power, bias)


def merge_gloss(counts: dict[GlossMaterial, int], limit: int = GLOSS_MAX_MATERIALS) -> dict:
    """{material: the material it is drawn with}: the `limit` most used (by triangles) as
    they are, the others the nearest of those (log distance over the parameters)."""
    kept = sorted(counts, key=lambda m: (-counts[m], m))[:limit]

    def distance(a: GlossMaterial, b: GlossMaterial) -> float:
        d = 0.0
        for x, y in ((a.intensity, b.intensity), (a.power, b.power), (a.reflection, b.reflection)):
            d += (math.log(x + 0.01) - math.log(y + 0.01)) ** 2
        return d + (a.bias - b.bias) ** 2 + (a.fresnel_power != b.fresnel_power)

    return {m: m if m in kept else min(kept, key=lambda k: (distance(m, k), k)) for m in counts}


# --- atlas layout -------------------------------------------------------------------

SOLID_CELL = 8  # destination texels per solid-colour cell
PAD = 4  # destination texels of real neighbouring content around each region
ALIGN = 4  # DXT block alignment
MIN_GAP = 2  # source texels of empty seam needed to cut regions apart
# Large nodamage pictures drawn over the outside of the car. The atlas packs every
# region at one scale, so a picture spread over a large surface gets as few texels per
# metre as Forza gave it relative to the rest, halved or worse by the pack: the F50's
# engine, a 198 x 137 picture over 1.37 m2 under the rear window, came out at 68 texels/m
# (Forza's own LOD 1 texture: 131), while its 2 cm badges kept 500 to 1800. A region whose
# triangles outside the cabin (CABIN_SECTIONS) cover FLOOR_MIN_AREA or more of the car is
# packed at no fewer than FLOOR_DENSITY DSF texels per metre over them, never above its
# Forza resolution; the rest of the atlas pays for it through the uniform scale. Only a
# region whose outside triangles use FLOOR_MIN_COVER of its texels or more: one that
# merges the picture with other artwork (find_regions cuts only along empty seams) would
# raise all of it (the Zonda R's 236 x 818, 4% used by the outside triangles, would take
# half the atlas). At most FLOOR_MAX_SHARE of the atlas goes to raised regions (their
# floors shrink together past that). The cabin stays at the uniform scale: the exterior's
# low-detail cabin covers 3 to 9 m2 at Forza's lowest densities and doesn't fit raised
# (the F50's would take more than the whole atlas at Forza's resolution).
FLOOR_DENSITY = 120.0
FLOOR_MIN_AREA = 0.25
FLOOR_MIN_COVER = 0.4
FLOOR_MAX_SHARE = 0.15
CABIN_SECTIONS = re.compile(r"(interior|seat[lr]?|steering_wheel|cage\w*|driver\w*)", re.I)


@dataclass
class Region:
    """A rectangle of a Forza atlas copied into the DSF atlas at `scale`."""

    family: str
    src: tuple[int, int, int, int]  # x0, y0, x1, y1 in source texels
    dst: tuple[int, int] = (0, 0)  # top-left of the padded block in the DSF atlas
    size: tuple[int, int] = (0, 0)  # padded block size in DSF texels
    scale: float = 0.0  # DSF texels per source texel (Texturing._pack)
    floor: float = 0.0  # the least scale it may get (Texturing._floors; 0: the family's)

    def map(
        self, u: float, v: float, src_size: tuple[int, int], scale: float, atlas: tuple[int, int]
    ) -> tuple[float, float]:
        x = self.dst[0] + PAD + (u * src_size[0] - self.src[0]) * scale
        y = self.dst[1] + PAD + (v * src_size[1] - self.src[1]) * scale
        return x / atlas[0], y / atlas[1]


def _groups(ids: list[int], boxes, axis: int) -> list[list[int]]:
    """Split box ids along one axis wherever an empty seam of MIN_GAP texels
    separates them."""
    order = sorted(ids, key=lambda i: boxes[i][axis])
    groups, end = [], None
    for i in order:
        if end is None or boxes[i][axis] >= end + MIN_GAP:
            groups.append([])
            end = boxes[i][axis + 2]
        groups[-1].append(i)
        end = max(end, boxes[i][axis + 2])
    return groups


def _merge_region_boxes(boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    """Re-merge source region rects along MIN_GAP seams (same XY-cut partition as find_regions),
    restoring combined LIGHTS regions that split apart when native optics moved lenses to LIGHTS_RAW."""
    if not boxes:
        return []
    out: list[tuple[int, int, int, int]] = []

    def cut(ids: list[int]) -> None:
        for axis in (0, 1):
            parts = _groups(ids, boxes, axis)
            if len(parts) > 1:
                for p in parts:
                    cut(p)
                return
        out.append(
            (
                min(boxes[i][0] for i in ids),
                min(boxes[i][1] for i in ids),
                max(boxes[i][2] for i in ids),
                max(boxes[i][3] for i in ids),
            )
        )

    cut(list(range(len(boxes))))
    return out


def _area(b) -> int:
    return (b[2] - b[0]) * (b[3] - b[1])


def _bbox(a, b):
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _best_split(ids: list[int], boxes, gain: float = 0.85, min_area: int = 64 * 64) -> list[list[int]] | None:
    """For a group with no empty seam (an L shape, say): split the boxes by
    centre along x or y where the two halves' bounding boxes have the least
    total area. The halves may overlap (texels get duplicated). None unless it
    saves at least 1 - `gain` of the area."""
    whole = (
        min(boxes[i][0] for i in ids),
        min(boxes[i][1] for i in ids),
        max(boxes[i][2] for i in ids),
        max(boxes[i][3] for i in ids),
    )
    if len(ids) < 2 or _area(whole) < min_area:
        return None
    best = None
    for axis in (0, 1):
        order = sorted(ids, key=lambda i: boxes[i][axis] + boxes[i][axis + 2])
        prefix, acc = [], None
        for i in order:
            acc = boxes[i] if acc is None else _bbox(acc, boxes[i])
            prefix.append(acc)
        acc = None
        for k in range(len(order) - 1, 0, -1):
            acc = boxes[order[k]] if acc is None else _bbox(acc, boxes[order[k]])
            total = _area(prefix[k - 1]) + _area(acc)
            if best is None or total < best[0]:
                best = (total, order[:k], order[k:])
    if best is None or best[0] > gain * _area(whole):
        return None
    return [best[1], best[2]]


def find_regions(triangles: list, src_size: tuple[int, int]) -> tuple[list[tuple[int, int, int, int]], list[int]]:
    """Recursive XY cut of the UV triangles' boxes (in source texels): split
    along empty seams until none is left, so every triangle lies inside one
    rectangle. Returns the rectangles (x0, y0, x1, y1) and each triangle's
    rectangle index. With numpy (_find_regions_np) unless a UV is NaN or a box
    is inside out; then box by box (_find_regions_loop)."""
    width, height = src_size
    try:
        uv = np.asarray(triangles, dtype=np.float64)
    except (ValueError, TypeError):
        uv = None
    if uv is None or uv.ndim != 3 or uv.shape[1:] != (3, 2) or np.isnan(uv).any():
        return _find_regions_loop(triangles, src_size)
    # The loop's min(1.0, max(0.0, u)) for non-NaN u (a -0.0 can differ, but not its floor or ceil).
    us = np.minimum(1.0, np.maximum(0.0, uv[:, :, 0])) * width
    vs = np.minimum(1.0, np.maximum(0.0, uv[:, :, 1])) * height
    boxes = np.stack(
        (
            np.maximum(0, np.floor(us.min(axis=1)).astype(np.int64) - 1),
            np.maximum(0, np.floor(vs.min(axis=1)).astype(np.int64) - 1),
            np.minimum(width, np.ceil(us.max(axis=1)).astype(np.int64) + 1),
            np.minimum(height, np.ceil(vs.max(axis=1)).astype(np.int64) + 1),
        ),
        axis=1,
    )
    if not ((boxes[:, 2] >= boxes[:, 0]).all() and (boxes[:, 3] >= boxes[:, 1]).all()):
        return _find_regions_loop(triangles, src_size)
    return _find_regions_np(boxes)


def _groups_np(ids, boxes, axis: int) -> list:
    """_groups for a box array with x1 >= x0, y1 >= y0: in the loop's sweep, the
    running end of a group is then the running end of all boxes so far (a new
    group starts at or past every earlier end, and its own end is past its
    start), so the seams are where a start reaches the earlier boxes' largest
    end + MIN_GAP."""
    order = ids[np.argsort(boxes[ids, axis], kind="stable")]  # sorted() is stable
    start, end = boxes[order, axis], boxes[order, axis + 2]
    seam = np.flatnonzero(start[1:] >= np.maximum.accumulate(end)[:-1] + MIN_GAP) + 1
    return np.split(order, seam)


def _best_split_np(ids, boxes, gain: float = 0.85, min_area: int = 64 * 64):
    """_best_split on a box array: prefix and suffix boxes by accumulated min /
    max; per axis the smallest total, at the largest k among equals (the loop
    goes down from the end and keeps the first), y only if strictly smaller."""
    b = boxes[ids]
    whole = (int(b[:, 0].min()), int(b[:, 1].min()), int(b[:, 2].max()), int(b[:, 3].max()))
    if len(ids) < 2 or _area(whole) < min_area:
        return None
    best = None
    for axis in (0, 1):
        order = ids[np.argsort(b[:, axis] + b[:, axis + 2], kind="stable")]
        s = boxes[order]
        lo, hi = np.minimum.accumulate(s[:, :2], axis=0), np.maximum.accumulate(s[:, 2:], axis=0)
        rlo = np.minimum.accumulate(s[::-1, :2], axis=0)[::-1]
        rhi = np.maximum.accumulate(s[::-1, 2:], axis=0)[::-1]
        head = (hi[:-1] - lo[:-1]).prod(axis=1)  # area of the boxes [0, k), k = 1 .. n - 1
        tail = (rhi[1:] - rlo[1:]).prod(axis=1)  # area of the boxes [k, n)
        total = head + tail
        k = len(total) - int(np.argmin(total[::-1]))  # the largest k with the smallest total
        if best is None or int(total[k - 1]) < best[0]:
            best = (int(total[k - 1]), order[:k], order[k:])
    if best is None or best[0] > gain * _area(whole):
        return None
    return [best[1], best[2]]


def _find_regions_np(boxes) -> tuple[list[tuple[int, int, int, int]], list[int]]:
    """find_regions' cut on a box array (_groups_np, _best_split_np): the same
    rectangles in the same order."""
    rects, owner = [], np.zeros(len(boxes), dtype=np.int64)
    stack = [(np.arange(len(boxes)), 0)]
    while stack:
        ids, axis = stack.pop()
        if not len(ids):
            continue
        for a in (axis, 1 - axis):
            groups = _groups_np(ids, boxes, a)
            if len(groups) > 1:
                stack.extend((g, 1 - a) for g in groups)
                break
        else:
            halves = _best_split_np(ids, boxes)
            if halves:
                stack.extend((g, axis) for g in halves)
                continue
            b = boxes[ids]
            owner[ids] = len(rects)
            rects.append((int(b[:, 0].min()), int(b[:, 1].min()), int(b[:, 2].max()), int(b[:, 3].max())))
    return rects, owner.tolist()


def _find_regions_loop(triangles: list, src_size: tuple[int, int]) -> tuple[list[tuple[int, int, int, int]], list[int]]:
    """find_regions box by box."""
    width, height = src_size
    boxes = []
    for tri in triangles:
        us = [min(1.0, max(0.0, u)) * width for u, _ in tri]
        vs = [min(1.0, max(0.0, v)) * height for _, v in tri]
        boxes.append(
            (
                max(0, math.floor(min(us)) - 1),
                max(0, math.floor(min(vs)) - 1),
                min(width, math.ceil(max(us)) + 1),
                min(height, math.ceil(max(vs)) + 1),
            )
        )
    rects, owner = [], [0] * len(boxes)
    stack = [(list(range(len(boxes))), 0)]
    while stack:
        ids, axis = stack.pop()
        if not ids:
            continue
        for a in (axis, 1 - axis):
            groups = _groups(ids, boxes, a)
            if len(groups) > 1:
                stack.extend((g, 1 - a) for g in groups)
                break
        else:
            halves = _best_split(ids, boxes)
            if halves:
                stack.extend((g, axis) for g in halves)
                continue
            rect = (
                min(boxes[i][0] for i in ids),
                min(boxes[i][1] for i in ids),
                max(boxes[i][2] for i in ids),
                max(boxes[i][3] for i in ids),
            )
            for i in ids:
                owner[i] = len(rects)
            rects.append(rect)
    return rects, owner


def _round_up(n: float, step: int = ALIGN) -> int:
    return -(-int(math.ceil(n)) // step) * step


def skyline_pack(sizes: list[tuple[int, int]], width: int, height: int) -> list[tuple[int, int]] | None:
    """Skyline bottom-left packing, largest first: each rectangle goes where
    its far edge ends up lowest. None if they don't fit."""
    order = sorted(range(len(sizes)), key=lambda i: (-max(sizes[i]), -sizes[i][0] * sizes[i][1]))
    sky = [(0, 0, width)]  # segments (x, y, w), left to right
    pos: list[tuple[int, int] | None] = [None] * len(sizes)
    for i in order:
        w, h = sizes[i]
        best = None
        for k, (x, _, _) in enumerate(sky):
            if x + w > width:
                break
            y, end, j = 0, x + w, k
            while j < len(sky) and sky[j][0] < end:
                y = max(y, sky[j][1])
                j += 1
            if y + h <= height and (best is None or (y + h, x) < (best[1] + h, best[0])):
                best = (x, y)
        if best is None:
            return None
        x, y = best
        pos[i] = best
        new = []
        for sx, sy, sw in sky:
            if sx + sw <= x or sx >= x + w:
                new.append((sx, sy, sw))
                continue
            if sx < x:
                new.append((sx, sy, x - sx))
            if sx + sw > x + w:
                new.append((x + w, sy, sx + sw - x - w))
        new.append((x, y + h, w))
        new.sort()
        sky = []
        for seg in new:
            if sky and sky[-1][1] == seg[1] and sky[-1][0] + sky[-1][2] == seg[0]:
                sky[-1] = (sky[-1][0], seg[1], sky[-1][2] + seg[2])
            else:
                sky.append(seg)
    return pos  # type: ignore[return-value]


# --- the converter-facing object ------------------------------------------------------


@dataclass
class TileWrapped(fm.SubMaterial):
    """A tiling subsection laid on the atlas triangle by triangle (triangle()): each
    triangle's UVs less the whole tile its UV centroid lies in, so it samples the texels
    Forza's wrapping sampler reads, inside 0..1 (a triangle across a tile edge clamped into
    it). Vertices of triangles in different tiles get UVs apart: the tile goes into the
    vertex tag (Texturing.triangle_uvs). collapse: (axis, value) of a streak part, whose
    triangles run over many tiles along that axis: every UV there is `value` (one texel
    column or row, unwrap_tiles). uv() of one vertex alone is its first triangle's (shift:
    raw UV0 -> (du, dv)); per triangle, use triangle()."""

    shift: dict = field(default_factory=dict)
    collapse: tuple | None = None
    drifted: bool = False  # a coarse LOD's part laid though it crosses (_finer_in_a_tile)

    def _place(self, u: float, v: float, tile) -> tuple[float, float]:
        out = [min(1.0, max(0.0, c - t)) for c, t in zip((u, v), tile)]
        if self.collapse is not None:
            out[self.collapse[0]] = self.collapse[1]
        return out[0], out[1]

    def uv(self, raw: tuple[float, float]) -> tuple[float, float]:
        return self._place(*super().uv(raw), self.shift.get(tuple(raw), (0.0, 0.0)))

    def tile(self, raw_tri) -> tuple[int, int]:
        """The tile a triangle (its raw UV0s) is laid from: its UV centroid's (0 along a
        collapsed axis)."""
        uvs = [super(TileWrapped, self).uv(r) for r in raw_tri]
        tile = [math.floor(sum(c[a] for c in uvs) / len(uvs)) for a in (0, 1)]
        if self.collapse is not None:
            tile[self.collapse[0]] = 0
        return tile[0], tile[1]

    def triangle(self, raw_tri) -> list[tuple[float, float]]:
        """The UVs of one triangle (its raw UV0s), inside the 0..1 tile."""
        tile = self.tile(raw_tri)
        return [self._place(*super(TileWrapped, self).uv(r), tile) for r in raw_tri]


def triangle_uv(m: fm.SubMaterial, raw_tri) -> list[tuple[float, float]]:
    """The UVs of one triangle (its raw UV0s) as Texturing lays it on the atlas: a tiling lamp
    part's per triangle (TileWrapped.triangle), else each vertex's own."""
    if isinstance(m, TileWrapped):
        return m.triangle(raw_tri)
    return [m.uv(r) for r in raw_tri]


def _tile_samples(n: int = 8) -> np.ndarray:
    """Barycentric points a triangle is sampled at for the share of it outside its tile
    (unwrap_tiles): the centres of its n x n sub-triangles, one per equal area."""
    pts = [(i + 1 / 3, j + 1 / 3) for i in range(n) for j in range(n - i)]
    pts += [(i + 2 / 3, j + 2 / 3) for i in range(n) for j in range(n - i - 1)]
    a = np.array(pts) / n
    return np.stack([a[:, 0], a[:, 1], 1 - a.sum(1)], 1)


_TILE_SAMPLES = _tile_samples()


def _outside_share(uv: np.ndarray, axes) -> float:
    """Share of the UV area of triangles `uv` (n, 3, 2) that lies outside the tile of each
    triangle's UV centroid along `axes` (all triangles alike when none has an area)."""
    tile = np.floor(uv.mean(1))
    pts = np.einsum("sk,tkc->tsc", _TILE_SAMPLES, uv) - tile[:, None, :]
    out = ((pts[..., axes] < 0) | (pts[..., axes] > 1)).any(2).mean(1)
    d1, d2 = uv[:, 1] - uv[:, 0], uv[:, 2] - uv[:, 0]
    area = np.abs(d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0])
    if area.sum() <= 0:
        area = np.ones(len(uv))
    return float((out * area).sum() / area.sum())


def _streak_value(uv: np.ndarray, axis: int, image: np.ndarray | None) -> float:
    """The atlas coordinate a streak part's long axis is laid on (unwrap_tiles): the texel
    column (axis 0; a row for axis 1) closest to the mean of each row it crosses over the
    whole atlas, which is what Forza's sampler shows of a texture repeated many times along
    that axis (the lowest mip). 0.5 without the atlas."""
    if image is None:
        return 0.5
    img = image.astype(float) if axis == 0 else image.transpose(1, 0, 2).astype(float)
    n = img.shape[0]
    other = uv[..., 1 - axis] - np.floor(uv[..., 1 - axis].mean(1))[:, None]
    lo = int(np.clip(math.floor(other.min() * n), 0, n - 1))
    hi = int(np.clip(math.ceil(other.max() * n), lo + 1, n))
    rows = img[lo:hi]  # (rows, columns, 4)
    err = ((rows - rows.mean(1, keepdims=True)) ** 2).sum((0, 2))
    return (int(err.argmin()) + 0.5) / img.shape[1]


def _finer_in_a_tile(section, sub, m: fm.SubMaterial) -> bool:
    """Whether the finer LODs of a subsection's part (same section and technique, a lower LOD)
    lie in one tile, every triangle inside it: the part doesn't tile, a coarse LOD's UVs only
    drift over the tile's edge."""
    tiles = set()
    for other in section.subsections:
        if other.material != sub.material or other.lod >= sub.lod or not other.triangles():
            continue
        pool = section.vertices_for(other)
        uv = np.array([[m.uv(pool[i].uv0) for i in t] for t in other.triangles()], float)
        if _outside_share(uv, [0, 1]) > 0:
            return False
        tiles |= {tuple(t) for t in np.floor(uv.mean(1)).astype(int).tolist()}
    return len(tiles) == 1


def unwrap_tiles(section, sub, m: fm.SubMaterial, image: np.ndarray | None = None) -> TileWrapped | None:
    """A tiling lamp part (UVs past 0..1) laid into the 0..1 tile triangle by triangle
    (TileWrapped): an ordinary textured part. The FM4 Mustang GT's round head lamp bowls
    (`textured_reflector`, u -2.9 to 3.9) sit in tiles -3, 0 and 3; drawn as one flat colour
    (_tiling_swatch) they were plain white domes. Each triangle takes the tile its UV
    centroid is in, and what lies past that tile is clamped into it: at most
    TILE_CROSS_SHARE of the part's UV area (the KIA Forte Koup's bowls 0.4%, a mesh
    continuous across a tile edge). A streak part, whose triangles run over many tiles along
    one axis (median span a tile or more) and stay inside one along the other, is laid on
    one texel column or row (_streak_value; `image`: the Lights atlas, (h, w, 4)): the Ford
    Shelby GT500 13's tail strips repeat a red band 187 times along u, which Forza draws as
    the band's rows. A coarse LOD's part whose finer LODs lie in one tile (_finer_in_a_tile) is
    laid triangle by triangle whatever it clamps: decimated, its UVs drift over the tile's edge
    (the Dodge Viper SRT-10 03's LOD 5 reflector, u -0.06 to 0.15 against its finer LODs' 0.01
    to 0.84, 41% of its UV area past the edge; the Ferrari F50's LOD 3 head lamps 27%).
    None otherwise (_tiling_swatch: one flat colour)."""
    import dataclasses

    pool = section.vertices_for(sub)
    tris = sub.triangles()
    if not tris:
        return None
    uv = np.array([[m.uv(pool[i].uv0) for i in t] for t in tris], float)
    collapse, drifted = None, False
    if _outside_share(uv, [0, 1]) > TILE_CROSS_SHARE and not (drifted := _finer_in_a_tile(section, sub, m)):
        long = np.median(uv.max(1) - uv.min(1), 0) >= 1.0
        if long.sum() != 1:
            return None
        axis = int(np.argmax(long))
        if _outside_share(uv, [1 - axis]) > TILE_CROSS_SHARE:
            return None
        collapse = (axis, _streak_value(uv, axis, image))
    base = {f.name: getattr(m, f.name) for f in dataclasses.fields(fm.SubMaterial)}
    base["kind"] = "textured"
    wrapped = TileWrapped(**base, collapse=collapse, drifted=drifted)
    laid = np.array([wrapped.triangle([pool[i].uv0 for i in t]) for t in tris], float)
    for t in tris:
        tile = wrapped.tile([pool[i].uv0 for i in t])
        for i in t:
            wrapped.shift.setdefault(tuple(pool[i].uv0), tile)
    wrapped.bounds = (*laid.reshape(-1, 2).min(0).tolist(), *laid.reshape(-1, 2).max(0).tolist())
    return wrapped


def resolve_lamp(section, sub, classifier=None, atlases: fm.AtlasCache | None = None) -> fm.SubMaterial:
    """fm.resolve, with a tiling Lights subsection unwrapped (unwrap_tiles) when it can be: what
    lenses and lights sample of a lamp part is what Texturing draws (atlases: the car's, for a
    streak part's texel column)."""
    m = fm.resolve(section, sub, classifier or fm.classify)
    if m.kind == "tiling" and fm.base_family(m.family or "") == fm.LIGHTS:
        return unwrap_tiles(section, sub, m, lights_image(atlases)) or m
    return m


def lights_image(atlases: fm.AtlasCache | None) -> np.ndarray | None:
    """The Lights atlas of `atlases` as (h, w, 4) uint8 (None without it)."""
    if atlases is None:
        return None
    try:
        w, h, rgba = atlases.get(fm.LIGHTS)
    except (FileNotFoundError, OSError):
        return None
    return np.frombuffer(bytes(rgba), np.uint8).reshape(h, w, 4)


ZBUFFER_CHUNK = 1 << 21  # _zbuffer: bounding-box samples tested at a time


def _top_left_inside(xt: np.ndarray, yt: np.ndarray, a: np.ndarray, w0, w1, w2) -> np.ndarray:
    """D3D9 top-left fill rule on oriented 2D triangle edges so shared edges emit once."""
    sgn = np.where(a < 0, 1.0, -1.0)
    dx0, dy0 = sgn * (xt[:, 2] - xt[:, 1]), sgn * (yt[:, 2] - yt[:, 1])
    dx1, dy1 = sgn * (xt[:, 0] - xt[:, 2]), sgn * (yt[:, 0] - yt[:, 2])
    dx2, dy2 = sgn * (xt[:, 1] - xt[:, 0]), sgn * (yt[:, 1] - yt[:, 0])
    tl0 = (dy0 > 0) | ((dy0 == 0) & (dx0 < 0))
    tl1 = (dy1 > 0) | ((dy1 == 0) & (dx1 < 0))
    tl2 = (dy2 > 0) | ((dy2 == 0) & (dx2 < 0))
    return ((w0 > 0) | ((w0 == 0) & tl0)) & ((w1 > 0) | ((w1 == 0) & tl1)) & ((w2 > 0) | ((w2 == 0) & tl2))


def _zbuffer_fragments(
    pos: np.ndarray,
    uvs: np.ndarray,
    x0: float,
    y0: float,
    width: int,
    height: int,
    *,
    cull_sign: int = 0,
    step_x: float = VISIBLE_STEP,
    step_y: float = VISIBLE_STEP,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Every triangle fragment (sample_idx, z, u, v) on `_zbuffer`'s orthographic grid.
    When `cull_sign` is +1 or -1, only triangles whose 2D signed area has that sign
    (matching GPU backface culling `rs_cullmode = 2`) are emitted."""
    P, U, W, H = pos, uvs, width, height
    empty_i = np.empty(0, dtype=np.int64)
    empty_f = np.empty(0, dtype=np.float64)
    n = len(P)
    if not n:
        return empty_i, empty_f, empty_f, empty_f
    X = (P[:, :, 0] - x0) / step_x
    Y = (P[:, :, 1] - y0) / step_y
    Z = P[:, :, 2]
    if not (np.isfinite(X).all() and np.isfinite(Y).all()):
        raise ValueError("cannot convert float NaN to integer")
    area = (X[:, 1] - X[:, 0]) * (Y[:, 2] - Y[:, 0]) - (Y[:, 1] - Y[:, 0]) * (X[:, 2] - X[:, 0])
    gx0 = np.trunc(X.min(1))
    gy0 = np.trunc(Y.min(1))
    bw = np.ceil(X.max(1)) + 1 - gx0
    bh = np.ceil(Y.max(1)) + 1 - gy0
    if cull_sign > 0:
        facing = area > 1e-9
    elif cull_sign < 0:
        facing = area < -1e-9
    else:
        facing = ~(np.abs(area) < 1e-9)
    drawn = facing & (bw > 0) & (bh > 0)
    bw = np.where(drawn, bw, 0).astype(np.int64)
    size = bw * np.where(drawn, bh, 0).astype(np.int64)
    gx0, gy0 = np.where(drawn, gx0, 0).astype(np.int64), np.where(drawn, gy0, 0).astype(np.int64)
    s_parts, z_parts, u_parts, v_parts = [], [], [], []
    done = 0
    while done < n:
        end = done + max(1, int(np.searchsorted(np.cumsum(size[done:]), ZBUFFER_CHUNK, "right")))
        sel = np.arange(done, end)[size[done:end] > 0]
        done = end
        if not len(sel):
            continue
        k = size[sel].astype(np.intp, copy=False)
        tri = np.repeat(sel, k)
        local = np.arange(int(k.sum())) - np.repeat(np.cumsum(k) - k, k)
        w = bw[tri]
        gx = (local % w + gx0[tri]) + 0.5
        gy = (local // w + gy0[tri]) + 0.5
        Xt, Yt, a = X[tri], Y[tri], area[tri]
        w0 = ((Xt[:, 1] - gx) * (Yt[:, 2] - gy) - (Yt[:, 1] - gy) * (Xt[:, 2] - gx)) / a
        w1 = ((Xt[:, 2] - gx) * (Yt[:, 0] - gy) - (Yt[:, 2] - gy) * (Xt[:, 0] - gx)) / a
        w2 = ((Xt[:, 0] - gx) * (Yt[:, 1] - gy) - (Yt[:, 0] - gy) * (Xt[:, 1] - gx)) / a
        inside = _top_left_inside(Xt, Yt, a, w0, w1, w2)
        Zt = Z[tri]
        z = w0 * Zt[:, 0] + w1 * Zt[:, 1] + w2 * Zt[:, 2]
        ix, iy = gx.astype(np.int64), gy.astype(np.int64)
        ok = np.nonzero(inside & (ix >= 0) & (iy >= 0) & (ix < W) & (iy < H) & (z > -np.inf))[0]
        if not len(ok):
            continue
        Ut = U[tri[ok]]
        w0, w1, w2 = w0[ok], w1[ok], w2[ok]
        s_parts.append(iy[ok] * W + ix[ok])
        z_parts.append(z[ok])
        u_parts.append(w0 * Ut[:, 0, 0] + w1 * Ut[:, 1, 0] + w2 * Ut[:, 2, 0])
        v_parts.append(w0 * Ut[:, 0, 1] + w1 * Ut[:, 1, 1] + w2 * Ut[:, 2, 1])
    if not s_parts:
        return empty_i, empty_f, empty_f, empty_f
    return (
        np.concatenate(s_parts),
        np.concatenate(z_parts),
        np.concatenate(u_parts),
        np.concatenate(v_parts),
    )


def _zbuffer(pos: np.ndarray, uvs: np.ndarray, x0: float, y0: float, width: int, height: int):
    """Texturing._lamp_view's orthographic z-buffer of triangles `pos` (n, 3, 3) with UVs `uvs`
    (n, 3, 2) on a (height, width) grid of VISIBLE_STEP cells from (x0, y0): per sample, the largest z of the
    triangles over its centre (-inf if none) and the UV there. Drawn in order one triangle at a
    time, a sample keeps the first triangle with the largest z (a later one must be nearer):
    the same here, from every triangle's samples at once (each sample's z and UV the same
    arithmetic)."""
    P, U, W, H = pos, uvs, width, height
    depth = np.full((H, W), -np.inf)
    uv = np.zeros((H, W, 2))
    n = len(P)
    if not n:
        return depth, uv
    X = (P[:, :, 0] - x0) / VISIBLE_STEP
    Y = (P[:, :, 1] - y0) / VISIBLE_STEP
    Z = P[:, :, 2]
    if not (np.isfinite(X).all() and np.isfinite(Y).all()):
        raise ValueError("cannot convert float NaN to integer")  # as int() of the one-at-a-time grid
    area = (X[:, 1] - X[:, 0]) * (Y[:, 2] - Y[:, 0]) - (Y[:, 1] - Y[:, 0]) * (X[:, 2] - X[:, 0])
    gx0 = np.trunc(X.min(1))  # int(): towards 0
    gy0 = np.trunc(Y.min(1))
    bw = np.ceil(X.max(1)) + 1 - gx0
    bh = np.ceil(Y.max(1)) + 1 - gy0
    drawn = ~(np.abs(area) < 1e-9) & (bw > 0) & (bh > 0)
    bw = np.where(drawn, bw, 0).astype(np.int64)
    size = bw * np.where(drawn, bh, 0).astype(np.int64)
    gx0, gy0 = np.where(drawn, gx0, 0).astype(np.int64), np.where(drawn, gy0, 0).astype(np.int64)
    found = []  # (sample, z, triangle, u, v)
    done = 0
    while done < n:
        end = done + max(1, int(np.searchsorted(np.cumsum(size[done:]), ZBUFFER_CHUNK, "right")))
        sel = np.arange(done, end)[size[done:end] > 0]
        done = end
        if not len(sel):
            continue
        k = size[sel].astype(np.intp, copy=False)
        tri = np.repeat(sel, k)
        local = np.arange(int(k.sum())) - np.repeat(np.cumsum(k) - k, k)
        w = bw[tri]
        gx = (local % w + gx0[tri]) + 0.5
        gy = (local // w + gy0[tri]) + 0.5
        Xt, Yt, a = X[tri], Y[tri], area[tri]
        w0 = ((Xt[:, 1] - gx) * (Yt[:, 2] - gy) - (Yt[:, 1] - gy) * (Xt[:, 2] - gx)) / a
        w1 = ((Xt[:, 2] - gx) * (Yt[:, 0] - gy) - (Yt[:, 2] - gy) * (Xt[:, 0] - gx)) / a
        w2 = 1 - w0 - w1
        Zt = Z[tri]
        z = w0 * Zt[:, 0] + w1 * Zt[:, 1] + w2 * Zt[:, 2]
        ix, iy = gx.astype(int), gy.astype(int)
        # z > -inf: the test a first triangle passes against the empty buffer (NaN never does)
        ok = np.nonzero((w0 >= 0) & (w1 >= 0) & (w2 >= 0) & (ix < W) & (iy < H) & (z > -np.inf))[0]
        Ut = U[tri[ok]]
        w0, w1, w2 = w0[ok], w1[ok], w2[ok]
        found.append(
            (
                iy[ok] * W + ix[ok],
                z[ok],
                tri[ok],
                w0 * Ut[:, 0, 0] + w1 * Ut[:, 1, 0] + w2 * Ut[:, 2, 0],
                w0 * Ut[:, 0, 1] + w1 * Ut[:, 1, 1] + w2 * Ut[:, 2, 1],
            )
        )
    if not found:
        return depth, uv
    sample, z, tri, u, v = (np.concatenate(c) for c in zip(*found))
    order = np.lexsort((tri, -z, sample))  # per sample: the largest z, the first triangle of those
    sample, z, u, v = sample[order], z[order], u[order], v[order]
    first = np.ones(len(sample), bool)
    first[1:] = sample[1:] != sample[:-1]
    depth.reshape(-1)[sample[first]] = z[first]
    uv.reshape(-1, 2)[sample[first], 0] = u[first]
    uv.reshape(-1, 2)[sample[first], 1] = v[first]
    return depth, uv


@dataclass
class Texturing:
    """Decides, for one Forza car, which DSF material and UVs each subsection
    gets, and builds the chassis atlas they sample.

    Build it from the sections and LODs that will be converted, then:
      - `material(section, sub)` -> "chassis" / "lights" (textured through the
        atlas) or a forza_materials role (paint, glass, trim, tyre, skip) for
        DSF's shared materials;
      - `triangle_uvs(section, sub, raw_uvs)` -> atlas UVs for one triangle
        and a tag to key shared vertices with;
      - `paint_uv` -> the plain texel paint vertices should point at;
      - `dds(template)` -> the encoded atlas.
    """

    car_dir: Path
    size: tuple[int, int] = DEFAULT_SIZE
    mips: int = DEFAULT_MIPS
    plain: tuple[int, int, int, int] = DEFAULT_PLAIN
    weights: dict[str, float] = field(default_factory=lambda: {fm.NODAMAGE: 1.0, fm.LIGHTS: 1.0, fm.INTERIOR: 1.0})
    # Cockpit carbins (src/dsfforza/convert/cockpit/): the _LOD0 atlases, fm.classify_cockpit,
    # and interior_LOD0 as a third family.
    lod0: bool = False
    classifier: object = None
    families: tuple = (fm.NODAMAGE, fm.LIGHTS)
    fourcc: bytes = b"DXT5"
    # family -> floor: RGB = floor + c * (255 - floor) / 255 (cockpit trims are
    # dark detail maps that Forza's cockpit shaders tint and light).
    lift: dict = field(default_factory=dict)
    # family -> (brightness, saturation) multipliers applied after the lift
    # (cockpit: Forza's flat interior swatches, e.g. the Mustang's pure red,
    # come out far brighter and more saturated under DSF's interior lighting).
    tone: dict = field(default_factory=dict)
    # Opt-in (cockpit): in regions only alpha-tested techniques use, texels
    # below half alpha get this RGBA, since the target material has no alpha
    # test (label decals on light backgrounds otherwise show as plates).
    cutout_colour: tuple | None = None
    # Opt-in (cockpit): family -> RGB written over source texels with alpha
    # below PAINT_THROUGH_ALPHA before anything samples the atlas (alpha kept, so alpha tests
    # still see them as transparent). nodamage_LOD0's alpha-0 texels are
    # paint-through filler (white on most cars, a grey badge background on
    # the Jeep GC SRT8), not trim colour (research/cockpit.md, "Light cockpit
    # trims" and "Cabin trims sample interior_LOD0").
    filler: dict = field(default_factory=dict)
    alpha_only: set = field(default_factory=set)  # (family, region index) used only by alpha-tested tris
    resolved: dict = field(default_factory=dict)  # (id(section), id(sub)) -> SubMaterial
    planned: dict = field(default_factory=dict)  # id(sub) -> (sub, its SubMaterial in plan()); submaterial
    regions: dict = field(default_factory=dict)  # family -> [Region]
    owners: dict = field(default_factory=dict)  # (id(sub), triangle index) -> region index
    solids: dict = field(default_factory=dict)  # key -> (x, y) of a solid cell
    solid_colours: dict = field(default_factory=dict)  # key -> RGBA
    scale: dict = field(default_factory=dict)  # family -> DSF texels per source texel
    src_sizes: dict = field(default_factory=dict)
    atlases: fm.AtlasCache | None = None
    atlas_subs: set = field(default_factory=set)  # id(sub) with triangles in the atlas
    dropped: set = field(default_factory=set)  # (id(sub), triangle index) cut out by alpha
    cutout: set = field(default_factory=set)  # id(sub) entirely cut out by alpha
    lens_subs: set = field(default_factory=set)  # id(sub): rear lamp lenses moved from glass to the atlas (is_lens)
    # (lod, positions, atlas uvs, (section name, technique)) of Lights-atlas triangles
    lamp_tris: list = field(default_factory=list)
    lamp_swatch_tris: list = field(default_factory=list)  # (lod, positions) of Lights swatch triangles
    _covers: dict = field(default_factory=dict)  # id(sub) -> (sub, lamp_cover): sub kept so its id can't be reused
    wheel_ids: set = field(default_factory=set)  # id(section) of the Forza wheel model (plan(wheels=...))
    art_flat: set = field(default_factory=set)  # id(sub): trim artwork drawn flat (ART_MIN_SCALE_SHARE)
    pack_scale: float = 0.0  # the uniform scale _pack found (before family weights)
    # (id(sub), triangle index) -> (LOD, area in m2, outside the cabin) of atlas triangles (_floors)
    tri_area: dict = field(default_factory=dict)
    raised: dict = field(default_factory=dict)  # (family, region index) -> its floor's DSF texels per m
    use_floors: bool = True  # plan() lays out without the floors while it judges the artwork budget
    wheel_paint: dict = field(default_factory=dict)  # rim technique -> PaintScale applied (_wheel_paint_scale)
    # The wheel's blur disc (WHEEL_BLUR_MAT): plan(wheel_blur=True) puts the picture in the atlas.
    wheel_blur_tint: tuple | None = None  # g_vec4WheelBlurColour RGB (wheel_blur_ramp)
    wheel_blur_params: dict[str, float] | None = None  # GPCH 120 MACO float params (wheel_blur_gloss)
    # "front"/"rear" -> the wheel part's fit the build draws that axle's rotor with
    # (forza2dsf conversion's part_fit: axial, radial, tyre centre); prepare(rotor_fits=...).
    # An axle without one: identity, the wheel model at its own size.
    rotor_fits: dict = field(default_factory=dict)
    # Matching brake rotor mode for the blur ramp (True/"full", "plain", False/"none").
    brake_rotors: bool | str = True
    # Exterior only: lamp lenses baked over what lies behind them (src/dsfforza/convert/lenses.py),
    # or rendered natively on the GPU via custom SSIC GPCH shaders (lamp_shaders.py).
    bake_lenses: bool = True
    native_optics: bool = False
    optics_mul_specs: list = field(default_factory=list)  # [lamp_shaders.LensMulSpec]
    optics_mul_map: dict = field(default_factory=dict)  # id(sub) -> index into optics_mul_specs
    optics_cov_specs: list = field(default_factory=list)  # [lamp_shaders.CoverSpec]
    optics_cov_map: dict = field(default_factory=dict)  # id(sub) -> index into optics_cov_specs
    optics_cov_dual_end: dict = field(default_factory=dict)  # id(sub) -> (front_cov_idx, rear_cov_idx)
    optics_backing_subs: dict = field(default_factory=dict)  # id(sub) -> lowercase Forza technique (opaque)
    optics_glass_subs: dict = field(default_factory=dict)  # id(sub) -> lowercase Forza technique (translucent)
    optics_glass_behind: dict = field(default_factory=dict)  # id(sub) -> True when behind detail_glass_*
    optics_backing_specs: list = field(default_factory=list)  # [lamp_shaders.BackingSpec] (opaque)
    optics_glass_specs: list = field(default_factory=list)  # [lamp_shaders.BackingSpec] (translucent)
    optics_backing_map: dict = field(default_factory=dict)  # id(sub) -> index into optics_backing_specs
    optics_glass_map: dict = field(default_factory=dict)  # id(sub) -> index into optics_glass_specs
    optics_sub_lb_map: dict = field(default_factory=dict)  # id(sub) -> {light_byte: kind_str} (multi-spec subs)
    fallback_lights_subs: set = field(default_factory=set)  # id(sub) of native lenses reverted to Lights (no backing)
    optics_sub_info: dict = field(default_factory=dict)  # id(sub) -> (section.name, sub.material)
    # (lod, positions, uvs, mul_spec_idx, sub_id) of native detail_glass_* triangles for lens-filter compensation
    native_lens_tris: list = field(default_factory=list)
    # (lod, positions, uvs, cov_spec_idx, sub_id) of native FORZA_LampCover triangles for cover transmission
    native_cover_tris: list = field(default_factory=list)
    lens_report: dict = field(default_factory=dict)  # lenses.bake's report
    # (section name, technique) of swatch lenses left out, their tint on the lamp behind (lenses.bake)
    dropped_lenses: set = field(default_factory=set)
    # Atlas trims and rims with Forza's specular and reflection draw with copies of the
    # host Lights material (GLOSS_PREFIX, _plan_gloss). With a classifier (the cockpit),
    # only the subsections gloss_filter(section, sub) accepts (the outside parts it holds).
    gloss_enabled: bool = True
    gloss_filter: object = None
    gloss_max: int = GLOSS_MAX_MATERIALS
    gloss: dict = field(default_factory=dict)  # id(sub) -> index into gloss_materials
    gloss_materials: list = field(default_factory=list)  # [GlossMaterial]
    gloss_report: dict = field(default_factory=dict)  # technique -> {material index: triangles}
    # Head lamps by day (issue #124): the raw glow of the clear front lens texels and the head lamp
    # surfaces (lenses.new_glow, lens_glow, lamp_glow); None: none. _glow() turns it into glow
    # alpha, which render() takes over the converted alpha.
    lamp_raw: np.ndarray | None = None
    glow_owners: dict = field(default_factory=dict)  # lamp number in lamp_raw -> (section, sub) (lenses._GlowSum)
    # Each lens texel's filter (lenses.bake `filters`, (h, w, 3) linear RGB, NaN elsewhere): the colour
    # the lens passes the light behind it in (head_filters); None before the bake.
    lens_filters: np.ndarray | None = None
    # The planned rear tail lamps' triangles at the finest lamp LOD: (atlas UVs (n, 3, 2), lamp
    # number (n,)), set after the lamp plan (Binding.set_rear_lamps); None: no rear ranking.
    rear_lamps: tuple | None = None

    # -- planning --
    def plan(
        self,
        sections,
        lods,
        extra_solids: dict | None = None,
        wheels=None,
        wheel_blur: bool = False,
        *,
        retry_cache: dict | None = None,
    ) -> Texturing:
        """Resolve every subsection at `lods` and lay out the atlas.
        extra_solids: key -> RGBA cells to reserve as well (`solid_uv(key)`).
        wheels: (wheel sections, their LODs): the Forza wheel model, whose rims
        then sample the car's wheel texture (fm.classify_wheel) through the
        atlas, like the centre caps vanilla wheels draw with the Chassis material.
        Without the wheel texture in the car folder the rims keep their
        swatches (forza2dsf.WHEEL_UV). wheel_blur: the wheel's blur disc
        (forza2dsf.wheel_blur_section, among the wheel sections) samples Forza's
        spinning-wheel picture (fm.WHEEL_BLUR) through the atlas when the car folder
        has it (WHEEL_BLUR_MAT); else it keeps the shared disc."""
        self.atlases = fm.AtlasCache(self.car_dir, lod0=self.lod0)
        work = [(section, lods) for section in sections]
        if wheels is not None and self.wheel_texture():
            if fm.WHEEL not in self.families:
                self.families = tuple(self.families) + (fm.WHEEL,)
            side = max(self.atlases.get(fm.WHEEL)[:2])
            self.weights.setdefault(fm.WHEEL, WHEEL_WEIGHT * min(1.0, WHEEL_TEXELS / side))
            self.wheel_ids |= {id(section) for section in wheels[0]}
            work += [(section, set(wheels[1])) for section in wheels[0]]
            self.wheel_paint = self._wheel_paint_scale(wheels[0], set(wheels[1]))
        blur_slot = None
        if wheels is not None and wheel_blur and self._has(fm.WHEEL_BLUR):
            if fm.WHEEL_BLUR not in self.families:
                self.families = tuple(self.families) + (fm.WHEEL_BLUR,)
            w, h, _ = self.atlases.get(fm.WHEEL_BLUR)
            self.weights.setdefault(fm.WHEEL_BLUR, min(1.0, WHEEL_BLUR_TEXELS / max(w, h)))
            blur_slot = (w, h)
            if not self.wheel_ids:
                self.wheel_ids |= {id(section) for section in wheels[0]}
                work += [(section, set(wheels[1])) for section in wheels[0]]
        for family, rgb in self.filler.items():
            if family in self.families:
                fm.fill_transparent(self.atlases.get(family), rgb, below=PAINT_THROUGH_ALPHA)
        if self.bake_lenses and self.classifier is None and fm.LIGHTS in self.families:
            self._bake_lenses(work, lods, retry_cache=retry_cache)
        # Trims whose Forza technique scales its texels (trim_art, fm.with_scale) sample
        # the scaled atlas, a family of its own.
        for section, section_lods in work:
            for sub in section.subsections:
                if sub.lod in section_lods:
                    family = self._resolve(section, sub).family
                    if family and family not in self.families and fm.base_family(family) in self.families:
                        self.families = tuple(self.families) + (family,)
                        self.weights.setdefault(family, self.weights.get(fm.base_family(family), 1.0))
        tris: dict[str, list] = {f: [] for f in self.families}
        keys: dict[str, list] = {f: [] for f in self.families}
        tested: dict[str, list] = {f: [] for f in self.families}
        swatches: list[fm.SubMaterial] = []
        art_subs = {}  # id(sub) -> (section, sub, SubMaterial): trim artwork and detail (trim_art)
        detail_ids = set()  # id(sub) of the detail ones
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        for section, section_lods in work:
            not_cabin = not CABIN_SECTIONS.fullmatch(section.name)
            for sub in section.subsections:
                if sub.lod not in section_lods:
                    continue
                # Resolved once (_bake_lenses resolves first: is_lens reads the unbaked lens).
                sid = id(sub)
                m = self.resolved.get((id(section), sid)) or self._resolve(section, sub)
                self.resolved[(id(section), sid)] = m
                alpha_tested = m.technique in fm.ALPHA_TESTED
                if self._uses_atlas(m) and m.kind == "textured":
                    technique = fm.technique_scale(m.technique)[0]
                    if technique in ART_TECHNIQUES or technique in DETAIL_TECHNIQUES:
                        art_subs[sid] = (section, sub, m)
                    if technique in DETAIL_TECHNIQUES:
                        detail_ids.add(sid)
                    pool = section.vertices_for(sub)
                    t_arr = sub_tri_array(sub)
                    if not len(t_arr):
                        self.cutout.add(sid)
                        continue
                    pos_arr, _, uv0_arr, *_ = pool_arrays(pool)
                    if isinstance(m, TileWrapped):
                        sub_tris = sub.triangles()
                        sub_uvs = [m.triangle([pool[i].uv0 for i in tri]) for tri in sub_tris]
                    else:
                        x_off, x_scale, y_off, y_scale = m.uv_transform
                        uv_t = uv0_arr[t_arr]
                        uv_out = np.empty_like(uv_t)
                        uv_out[:, :, 0] = uv_t[:, :, 0] * x_scale + x_off
                        uv_out[:, :, 1] = uv_t[:, :, 1] * y_scale + y_off
                        sub_uvs = [
                            [(r[0][0], r[0][1]), (r[1][0], r[1][1]), (r[2][0], r[2][1])] for r in uv_out.tolist()
                        ]
                    cut = fm.triangles_alpha_cut(self.atlases.get(m.family), sub_uvs) if alpha_tested else None
                    p_t = pos_arr[t_arr]
                    e1 = p_t[:, 1] - p_t[:, 0]
                    e2 = p_t[:, 2] - p_t[:, 0]
                    cx = e1[:, 1] * e2[:, 2] - e1[:, 2] * e2[:, 1]
                    cy = e1[:, 2] * e2[:, 0] - e1[:, 0] * e2[:, 2]
                    cz = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
                    areas = (0.5 * np.sqrt(cx * cx + cy * cy + cz * cz)).tolist()
                    is_lights = m.family == fm.LIGHTS or fm.is_lights_rear(m.family)
                    is_native_lens = sid in self.optics_mul_map
                    p_list = p_t.tolist() if (is_lights or is_native_lens) else None
                    fam_tris = tris[m.family]
                    fam_keys = keys[m.family]
                    fam_tested = tested[m.family]
                    tri_area = self.tri_area
                    lod = sub.lod
                    kept_any = False
                    mul_idx = self.optics_mul_map.get(sid) if is_native_lens else None
                    for k, (uvs, area) in enumerate(zip(sub_uvs, areas, strict=True)):
                        if alpha_tested and cut[k]:
                            self.dropped.add((sid, k))
                            continue
                        key_k = (sid, k)
                        fam_tris.append(uvs)
                        fam_keys.append(key_k)
                        tri_area[key_k] = (lod, area, not_cabin)
                        if is_lights:
                            pk = p_list[k]
                            self.lamp_tris.append(
                                (
                                    lod,
                                    [
                                        (pk[0][0], pk[0][1], pk[0][2]),
                                        (pk[1][0], pk[1][1], pk[1][2]),
                                        (pk[2][0], pk[2][1], pk[2][2]),
                                    ],
                                    uvs,
                                    (section.name, sub.material),
                                    m.family,
                                )
                            )
                        elif mul_idx is not None:
                            pk = p_list[k]
                            self.native_lens_tris.append(
                                (
                                    lod,
                                    [
                                        (pk[0][0], pk[0][1], pk[0][2]),
                                        (pk[1][0], pk[1][1], pk[1][2]),
                                        (pk[2][0], pk[2][1], pk[2][2]),
                                    ],
                                    uvs,
                                    mul_idx,
                                    sid,
                                )
                            )
                        fam_tested.append(alpha_tested)
                        kept_any = True
                    if kept_any:
                        self.atlas_subs.add(sid)
                    if sid not in self.atlas_subs:
                        self.cutout.add(sid)
                elif self._uses_atlas(m) and m.kind == "swatch":
                    swatches.append((sub, m))
                    if fm.base_family(m.family) == fm.LIGHTS:
                        pool = section.vertices_for(sub)
                        self.lamp_swatch_tris += [(sub.lod, [pool[i].position for i in t]) for t in sub.triangles()]
        art = {key for f in self.families for key in keys[f] if key[0] in art_subs}
        self._has_art = bool(art)
        # The artwork budget below is judged without the density floors (_floors): raised,
        # an engine picture that is itself artwork would push the rest of the car's
        # artwork flat (JAG_XJ220_93: 21 subsections).
        self.use_floors = not art
        region_cache: dict[tuple[str, frozenset[int]], tuple[list, list]] = {}
        self._layout(tris, keys, tested, swatches, extra_solids, region_cache=region_cache, excluded=frozenset())
        chosen: set[int] = set()
        if art:
            # Trim artwork and detail (trim_art) may not cost the rest of the car much
            # resolution: past ART_MIN_SCALE_SHARE the detail subsections take one flat
            # colour each, then the artwork's too.
            with_all = self.pack_scale
            flat = {sid: self._art_swatch(*art_subs[sid]) for sid in {k[0] for k in art}}

            def layout(flat_ids):
                excl = frozenset(flat_ids)
                kept = {f: [n for n, key in enumerate(keys[f]) if key[0] not in excl] for f in self.families}
                self._layout(
                    {f: [tris[f][n] for n in kept[f]] for f in self.families},
                    {f: [keys[f][n] for n in kept[f]] for f in self.families},
                    {f: [tested[f][n] for n in kept[f]] for f in self.families},
                    # In art_subs' (the carbin's) order, not flat_ids': a set of id()s, whose order
                    # changes from run to run and would move the swatch cells with it.
                    swatches + [(art_subs[sid][1], flat[sid]) for sid in art_subs if sid in excl],
                    extra_solids,
                    region_cache=region_cache,
                    excluded=excl,
                )
                return self.pack_scale

            base = layout(set(flat))
            details = set(flat) & detail_ids
            if with_all >= ART_MIN_SCALE_SHARE * base:
                chosen = set()
            elif details and layout(details) >= ART_MIN_SCALE_SHARE * base:
                chosen = details
            else:
                chosen = set(flat)
            self.use_floors = True
            layout(chosen)
            for sid in chosen:
                section, sub = art_subs[sid][:2]
                self.resolved[(id(section), id(sub))] = flat[sid]
                self.atlas_subs.discard(sid)
            self.art_flat = chosen
        if self.native_optics:
            kept_swatches = swatches + [
                (art_subs[sid][1], self.resolved[(id(art_subs[sid][0]), sid)]) for sid in art_subs if sid in chosen
            ]
            self._plan_layout_state = (
                {f: [tris[f][n] for n, k in enumerate(keys[f]) if k[0] not in chosen] for f in self.families},
                {f: [keys[f][n] for n, k in enumerate(keys[f]) if k[0] not in chosen] for f in self.families},
                {f: [tested[f][n] for n, k in enumerate(keys[f]) if k[0] not in chosen] for f in self.families},
                kept_swatches,
                extra_solids,
            )
        for section, _ in work:
            for sub in section.subsections:
                m = self.resolved.get((id(section), id(sub)))
                if m is not None:
                    self.planned[id(sub)] = (sub, m)
        self._plan_gloss(work)
        if blur_slot is not None:
            ramp = self._wheel_blur_ramp(wheels[0], set(wheels[1]), *blur_slot)
            if ramp is not None:
                self.atlases.get(fm.WHEEL_BLUR)[2][:] = ramp[0]
                self.wheel_blur_tint, self.wheel_blur_params = ramp[1], ramp[2]
        return self

    def add_extra_solids(self, extra: dict) -> bool:
        """Add extra solid swatch cells and re-pack in place (exact same result as re-running
        plan() with merged extra_solids when no trim-art budget decision was involved)."""
        if not extra:
            return True
        if getattr(self, "_has_art", False):
            return False
        for key, colour in extra.items():
            self.solid_colours[key] = tuple(colour)
        self.solids = {}
        self._pack()
        return True

    def _plan_gloss(self, work) -> None:
        """Pick a gloss material (GlossMaterial) for every subsection drawn with the
        Chassis material from nodamage (trims, badges) or the wheel texture (rims) whose
        Forza technique has a specular or a reflection (fm.gloss_params with the car's
        ShaderSettings; a wheel's with its own chain, fm.wheel_shader_settings): Forza's terms
        on the green its texels average as drawn. At most
        gloss_max distinct ones (merge_gloss). With a classifier (the cockpit), only where
        gloss_filter allows; the green is then taken after lift and tone, as drawn."""
        if not self.gloss_enabled or self.atlases is None:
            return
        if self.classifier is not None and self.gloss_filter is None:
            return
        from dsfforza.convert import trim_art

        try:
            settings = fm.shader_settings(self.car_dir)
            wheel_settings = fm.wheel_shader_settings(self.car_dir)  # a wheel's own chain (#424)
        except OSError:
            settings = wheel_settings = {}
        picks: dict[int, tuple[GlossMaterial, str, int]] = {}  # id(sub) -> (material, technique, triangles)
        images: dict[str, np.ndarray] = {}
        for section, section_lods in work:
            for sub in section.subsections:
                if sub.lod not in section_lods or id(sub) in picks or self.material(section, sub) != CHASSIS:
                    continue
                if self.gloss_filter is not None and not self.gloss_filter(section, sub):
                    continue
                m = self.submaterial(section, sub)
                if fm.base_family(m.family) not in (fm.NODAMAGE, fm.WHEEL):
                    continue
                technique = fm.technique_source(m.technique)
                g = fm.gloss_params(wheel_settings if fm.base_family(m.family) == fm.WHEEL else settings, technique)
                if g is None:
                    continue
                floor = GLOSS_GREEN_FLOOR
                if m.kind == "swatch":
                    green, floor = float(self._convert_texel(m.family, *m.colour)[1]), GLOSS_CELL_GREEN_FLOOR
                else:
                    if m.family not in images:
                        w, h, rgba = self.atlases.get(m.family)
                        images[m.family] = np.frombuffer(bytes(rgba), dtype=np.uint8).reshape(h, w, 4)
                    image = images[m.family]
                    h, w = image.shape[:2]
                    pool = section.vertices_for(sub)
                    kept = [tri for k, tri in enumerate(sub.triangles()) if (id(sub), k) not in self.dropped]
                    if not kept:
                        continue
                    ys, xs, _ = trim_art.triangles_cells(image.shape, trim_art.texel_points(m, pool, kept, w, h))
                    texels = image[ys, xs]
                    if m.family != fm.WHEEL:  # paint-through filler is drawn as the plain texel
                        opaque = texels[texels[:, 3] >= trim_art.ALPHA_OPAQUE]
                        texels = opaque if len(opaque) else texels
                    green = float(texels[:, 1].mean())
                    base = fm.base_family(m.family)
                    if self.lift.get(base) or self.tone.get(base):  # the cockpit's lifted trims
                        mean = [int(round(c)) for c in texels.mean(0)]
                        green = float(self._convert_texel(m.family, *mean)[1])
                mat = gloss_material(g, green, floor)
                if mat is not None:
                    picks[id(sub)] = (mat, technique, len(sub.triangles()))
        counts: dict[GlossMaterial, int] = {}
        for mat, _, n in picks.values():
            counts[mat] = counts.get(mat, 0) + n
        merged = merge_gloss(counts, self.gloss_max)
        self.gloss_materials = sorted(set(merged.values()))
        index = {mat: n for n, mat in enumerate(self.gloss_materials)}
        self.gloss, self.gloss_report = {}, {}
        for sid, (mat, technique, n) in picks.items():
            k = index[merged[mat]]
            self.gloss[sid] = k
            per = self.gloss_report.setdefault(technique, {})
            per[k] = per.get(k, 0) + n

    def _wheel_blur_ramp(self, sections, lods, w: int, h: int):
        """The blur disc's texels, tint and GPCH 120 MACO float parameters for the picture slot
        (w x h) from the converted rim spinning (wheel_blur_gloss, wheel_blur_ramp): the rim is
        the finest LOD's non-disc, non-tyre wheel subsections as the build draws them
        (_drawn_wheel, wheel_albedo, wheel_gloss) plus the front brake rotor (_front_rotor).
        A texel's radius comes from the disc's own map (_disc_map). Runs after _plan_gloss so each
        subsection's GlossMaterial / Chassis / GLOBAL_Tyre assignment is final. None without a
        disc or a rim."""
        from dsfforza.convert.forza2dsf.car import tyre_centre
        from dsfforza.convert.forza2dsf.wheels import face_raster

        disc_map = _disc_map(sections)
        if disc_map is None:
            return None
        to_yz, disc_yz = disc_map
        rims = [s for s in sections if not any(sub.material == fm.WHEEL_BLUR_TECHNIQUE for sub in s.subsections)]
        try:
            cy, cz = tyre_centre(rims)[1:]
        except ValueError:
            cy, cz = 0.0, 0.0
        finest = min(lods)
        tris, sub_spans = self._drawn_wheel_spans(rims, finest)
        if tris is None:
            return None
        radius = float(max(np.hypot(disc_yz[:, 0] - cy, disc_yz[:, 1] - cz).max(), 1e-3))
        rr = (np.arange(WHEEL_BLUR_RINGS) + 0.5) / WHEEL_BLUR_RINGS * radius
        index, weights = face_raster(tris, (cy, cz), rr, WHEEL_BLUR_ANGLES)
        n_cells = WHEEL_BLUR_RINGS * WHEEL_BLUR_ANGLES
        rgb = np.zeros((n_cells, 3))
        spec_i = np.zeros(n_cells)
        spec_e = np.zeros(n_cells)
        refl_mu = np.zeros((n_cells, len(_BLUR_MU)))
        refl_amt_w = np.zeros(n_cells)
        flat_idx = index.ravel()
        flat_cov = np.flatnonzero(flat_idx >= 0)
        if len(flat_cov):
            cov_tris = flat_idx[flat_cov]
            w_flat = weights.reshape(-1, 3)
            for start_tri, stop_tri, fn, gfn in sub_spans:
                mask_sub = (cov_tris >= start_tri) & (cov_tris < stop_tri)
                if not mask_sub.any():
                    continue
                pos = flat_cov[mask_sub]
                ks = cov_tris[mask_sub] - start_tri
                wts = w_flat[pos]
                rgb[pos] = fn.batch(ks, wts)
                si, se, rmu, ramt = gfn.batch(ks, wts)
                spec_i[pos] = si
                spec_e[pos] = se
                refl_mu[pos] = rmu
                refl_amt_w[pos] = ramt
        rgb = rgb.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES, 3)
        spec_i = spec_i.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES)
        spec_e = spec_e.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES)
        refl_mu = refl_mu.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES, len(_BLUR_MU))
        refl_amt_w = refl_amt_w.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES)
        green, params = wheel_blur_gloss(rr, spec_i.mean(1), spec_e.mean(1), refl_mu.mean(1), refl_amt_w.mean(1))
        gu, gv = np.meshgrid((np.arange(w) + 0.5) / w, (np.arange(h) + 0.5) / h)
        yz = np.stack([gu, gv, np.ones_like(gu)], -1) @ to_yz
        texel_r = np.minimum(np.hypot(yz[..., 0] - cy, yz[..., 1] - cz), radius)
        rgba, tint = wheel_blur_ramp(texel_r, rr, rgb.mean(1), green)
        return rgba, tint, params

    def _drawn_wheel_spans(self, rims, lod: int):
        """(triangles (n, 3, 3), [(start_tri, stop_tri, colours_fn, gloss_fn), ...]) for the
        wheel as the build draws it at `lod`."""
        from dsfforza.convert.forza2dsf.wheels import is_blur_disc, wheel_role

        tris, sub_spans = [], []
        for s in rims:
            for sub in s.subsections:
                if sub.lod != lod or is_blur_disc(sub) or wheel_role(sub.material) == "tyre":
                    continue
                fn = self.wheel_albedo(s, sub)
                if fn is None:  # not drawn (Forza's blur discs, shadows)
                    continue
                gfn = self.wheel_gloss(s, sub)
                pool = s.vertices_for(sub)
                start_tri = len(tris)
                for t in sub.triangles():
                    tris.append([pool[i].position for i in t])
                if len(tris) > start_tri:
                    sub_spans.append((start_tri, len(tris), fn, gfn))
        if not tris:
            return None, None
        rotor = self._front_rotor(lod)  # the brake rotor behind the spokes, as it is drawn
        for sub in rotor.subsections if rotor is not None else ():
            fn = self.wheel_albedo(rotor, sub)
            gfn = self.wheel_gloss(rotor, sub)
            start_tri = len(tris)
            for t in sub.triangles():
                tris.append([rotor.lod_vertices[i].position for i in t])
            if len(tris) > start_tri:
                sub_spans.append((start_tri, len(tris), fn, gfn))
        return np.array(tris, dtype=np.float64), sub_spans

    def _drawn_wheel(self, rims, lod: int):
        """(triangles (n, 3, 3), colours, gloss) of the wheel as the build draws it at `lod`: the
        rim subsections (on the wheel atlas or GLOBAL_Tyre's swatches, wheel_albedo / wheel_gloss)
        and the front brake rotor (its swatches). (None, None, None) without a rim."""
        tris, sub_spans = self._drawn_wheel_spans(rims, lod)
        if tris is None:
            return None, None, None
        owner = []
        for start_tri, stop_tri, fn, gfn in sub_spans:
            for k in range(stop_tri - start_tri):
                owner.append((fn, gfn, k))

        def colours(t, wts):
            fn, _, k = owner[t]
            return fn(k, wts)

        def gloss_eval(t, wts):
            _, gfn, k = owner[t]
            return gfn(k, wts)

        return tris, colours, gloss_eval

    @staticmethod
    def _make_wheel_gloss_evaluators(gm, sources, swatch_g, g_lin_map, th: int, tw: int):
        fres = np.maximum(LIGHTS_FRESNEL_MIN, (1.0 - _BLUR_MU) ** gm.fresnel_power + gm.bias)
        fres_hem = float(fres @ _BLUR_W_MU)
        s_e = gm.intensity / (gm.power + 1.0)

        def eval_gloss(k, wts):
            n = len(wts)
            if sources is None:
                g_lin = np.full(n, swatch_g)
            else:
                uv = wts @ sources[k]
                x = np.clip(((uv[:, 0] % 1.0) * tw).astype(int), 0, tw - 1)
                y = np.clip(((uv[:, 1] % 1.0) * th).astype(int), 0, th - 1)
                g_lin = g_lin_map[y, x]
            rb = g_lin * gm.reflection
            return (
                np.full(n, gm.intensity),
                np.full(n, s_e),
                rb[:, None] * fres[None, :],
                rb * (fres_hem * gm.reflection),
            )

        def eval_gloss_batch(ks, wts):
            n = len(wts)
            if sources is None:
                g_lin = np.full(n, swatch_g)
            else:
                s = sources[ks]
                u = wts[:, 0] * s[:, 0, 0] + wts[:, 1] * s[:, 1, 0] + wts[:, 2] * s[:, 2, 0]
                v = wts[:, 0] * s[:, 0, 1] + wts[:, 1] * s[:, 1, 1] + wts[:, 2] * s[:, 2, 1]
                x = np.clip(((u % 1.0) * tw).astype(int), 0, tw - 1)
                y = np.clip(((v % 1.0) * th).astype(int), 0, th - 1)
                g_lin = g_lin_map[y, x]
            rb = g_lin * gm.reflection
            return (
                np.full(n, gm.intensity),
                np.full(n, s_e),
                rb[:, None] * fres[None, :],
                rb * (fres_hem * gm.reflection),
            )

        eval_gloss.batch = eval_gloss_batch
        return eval_gloss

    @staticmethod
    def _make_wheel_chassis_evaluators(sources, swatch_a, chassis_a_map, th: int, tw: int):
        zero_mu = np.zeros(len(_BLUR_MU))

        def eval_chassis(k, wts):
            n = len(wts)
            if sources is None:
                s_val = np.full(n, CHASSIS_SPECULAR_INTENSITY * swatch_a)
            else:
                uv = wts @ sources[k]
                x = np.clip(((uv[:, 0] % 1.0) * tw).astype(int), 0, tw - 1)
                y = np.clip(((uv[:, 1] % 1.0) * th).astype(int), 0, th - 1)
                s_val = CHASSIS_SPECULAR_INTENSITY * chassis_a_map[y, x]
            return (
                s_val,
                s_val / (CHASSIS_SPECULAR_POWER + 1.0),
                np.broadcast_to(zero_mu, (n, len(_BLUR_MU))),
                np.zeros(n),
            )

        def eval_chassis_batch(ks, wts):
            n = len(wts)
            if sources is None:
                s_val = np.full(n, CHASSIS_SPECULAR_INTENSITY * swatch_a)
            else:
                s = sources[ks]
                u = wts[:, 0] * s[:, 0, 0] + wts[:, 1] * s[:, 1, 0] + wts[:, 2] * s[:, 2, 0]
                v = wts[:, 0] * s[:, 0, 1] + wts[:, 1] * s[:, 1, 1] + wts[:, 2] * s[:, 2, 1]
                x = np.clip(((u % 1.0) * tw).astype(int), 0, tw - 1)
                y = np.clip(((v % 1.0) * th).astype(int), 0, th - 1)
                s_val = CHASSIS_SPECULAR_INTENSITY * chassis_a_map[y, x]
            return (
                s_val,
                s_val / (CHASSIS_SPECULAR_POWER + 1.0),
                np.broadcast_to(zero_mu, (n, len(_BLUR_MU))),
                np.zeros(n),
            )

        eval_chassis.batch = eval_chassis_batch
        return eval_chassis

    def wheel_gloss(self, section, sub):
        """gloss(triangle index k, barycentric weights (n, 3)) -> (spec_i, spec_e, refl_mu,
        refl_amt_w) for triangle k of `sub` as DSF draws it (GlossMaterial GPCH 155, host Chassis
        GPCH 133, or GLOBAL_Tyre GPCH 104). None when wheel_albedo is None."""
        from dsfforza.convert.forza2dsf.wheels import is_blur_disc, is_rotor, wheel_role

        m = self.submaterial(section, sub)
        atlas = (
            not is_rotor(sub)
            and m.family == fm.WHEEL
            and m.kind in ("textured", "swatch")
            and self.atlases is not None
            and self.wheel_texture()
        )
        if not atlas:
            role = sub.material if is_rotor(sub) else wheel_role(sub.material)
            if is_blur_disc(sub) or role not in TYRE_SWATCH_GREEN:
                return None
            g_lin = float(_srgb_decode(np.array(TYRE_SWATCH_GREEN[role] / 255.0)))
            fres = np.maximum(TYRE_FRESNEL_MIN, 1.0 - _BLUR_MU)
            r_m = g_lin * TYRE_REFLECTION_AMOUNT * fres
            r_amt = float(r_m @ _BLUR_W_MU) * TYRE_REFLECTION_AMOUNT
            s_e = g_lin / (TYRE_SPECULAR_POWER + 1.0)

            def eval_tyre(_k, wts):
                return (
                    np.full(len(wts), g_lin),
                    np.full(len(wts), s_e),
                    np.broadcast_to(r_m, (len(wts), len(_BLUR_MU))),
                    np.full(len(wts), r_amt),
                )

            eval_tyre.batch = eval_tyre
            return eval_tyre
        mat_kind = self.material(section, sub)
        g_lin_map, chassis_a_map = self._wheel_gloss_maps()
        th, tw = g_lin_map.shape
        if m.kind == "swatch" and m.colour is not None:
            conv = self._convert_texel(m.family, *m.colour)
            swatch_g = float(_srgb_decode(np.array(conv[1] / 255.0)))
            swatch_a = conv[3] / 255.0
            sources = None
        else:
            pool = section.vertices_for(sub)
            sources = np.array([[m.uv(pool[i].uv0) for i in t] for t in sub.triangles()], dtype=np.float64)
            swatch_g = swatch_a = 0.0
        if mat_kind.startswith(GLOSS_PREFIX):
            gm = self.gloss_materials[int(mat_kind[len(GLOSS_PREFIX) :])]
            return self._make_wheel_gloss_evaluators(gm, sources, swatch_g, g_lin_map, th, tw)
        return self._make_wheel_chassis_evaluators(sources, swatch_a, chassis_a_map, th, tw)

    def _wheel_gloss_maps(self) -> tuple[np.ndarray, np.ndarray]:
        """(linear green (h, w), linear Chassis alpha (h, w)) of the wheel atlas after
        _wheel_paint_scale, cached once per plan."""
        tw, th, texels = self.atlases.get(fm.WHEEL)
        key = (id(texels), tw, th)
        hit = self.__dict__.get("_wheel_gloss_cache")
        if hit is None or hit[0] != key:
            px = np.frombuffer(bytes(texels), dtype=np.uint8).reshape(th, tw, 4)
            g_lin = _srgb_decode(px[..., 1] / 255.0)
            lum = px[..., :3].mean(-1)
            a_lin = np.clip(((lum - CHASSIS_ALPHA_LUM) * CHASSIS_ALPHA_GAIN).astype(np.int64), 0, 255) / 255.0
            hit = (key, (g_lin, a_lin))
            self.__dict__["_wheel_gloss_cache"] = hit
        return hit[1]

    def wheel_albedo(self, section, sub):
        """colours(triangle index k, barycentric weights (n, 3)) -> the linear RGB (n, 3) the
        build draws triangle k of the wheel subsection `sub` with (forza2dsf.wheel_material):
        a rim on the wheel atlas (fm.resolve kind textured or swatch, with the car's wheel
        texture) its texel (Forza's texel x PaintScale, _wheel_paint_scale) decoded from sRGB,
        nearest-sampled; a brake rotor (forza2dsf.brake_rotor_section) or a rim on GLOBAL_Tyre
        (no wheel texture, or Forza UVs that tile) its swatch grey (TYRE_SWATCH_RED). None for
        what isn't drawn (Forza's blur discs, shadows; an emblem off the atlas) and the tyre."""
        from dsfforza.convert.forza2dsf.wheels import is_blur_disc, is_rotor, wheel_role

        m = fm.resolve(section, sub, fm.classify_wheel)
        atlas = (
            not is_rotor(sub)
            and m.family == fm.WHEEL
            and m.kind in ("textured", "swatch")
            and self.atlases is not None
            and self.wheel_texture()
        )
        if not atlas:
            role = sub.material if is_rotor(sub) else wheel_role(sub.material)
            if is_blur_disc(sub) or role not in TYRE_SWATCH_RED:
                return None
            grey = float(_srgb_decode(np.array(TYRE_SWATCH_RED[role] / 255.0)))

            def const_colours(_k, wts):
                return np.full((len(wts), 3), grey)

            const_colours.batch = const_colours
            return const_colours
        linear = self._wheel_linear()
        th, tw = linear.shape[:2]
        pool = section.vertices_for(sub)
        sources = np.array([[m.uv(pool[i].uv0) for i in t] for t in sub.triangles()], dtype=np.float64)

        def colours(k, wts):
            uv = wts @ sources[k]
            x = np.clip(((uv[:, 0] % 1.0) * tw).astype(int), 0, tw - 1)
            y = np.clip(((uv[:, 1] % 1.0) * th).astype(int), 0, th - 1)
            return linear[y, x]

        def colours_batch(ks, wts):
            s = sources[ks]
            u = wts[:, 0] * s[:, 0, 0] + wts[:, 1] * s[:, 1, 0] + wts[:, 2] * s[:, 2, 0]
            v = wts[:, 0] * s[:, 0, 1] + wts[:, 1] * s[:, 1, 1] + wts[:, 2] * s[:, 2, 1]
            x = np.clip(((u % 1.0) * tw).astype(int), 0, tw - 1)
            y = np.clip(((v % 1.0) * th).astype(int), 0, th - 1)
            return linear[y, x]

        colours.batch = colours_batch
        return colours

    def _wheel_linear(self) -> np.ndarray:
        """The wheel atlas's RGB decoded from sRGB, (h, w, 3), once per plan (after
        _wheel_paint_scale has scaled it)."""
        tw, th, texels = self.atlases.get(fm.WHEEL)
        key = (id(texels), tw, th)
        hit = self.__dict__.get("_wheel_linear_cache")
        if hit is None or hit[0] != key:
            px = np.frombuffer(bytes(texels), dtype=np.uint8).reshape(th, tw, 4)
            hit = (key, _srgb_decode(px[..., :3] / 255.0))
            self.__dict__["_wheel_linear_cache"] = hit
        return hit[1]

    def _front_rotor(self, lod: int):
        """The front brake rotor section as the build draws it (forza2dsf.brake_rotor_section of
        the car's rotor carbin with the wheel part's fit, rotor_fits), in the wheel model's frame,
        or None without one. The fit puts the rotor at Forza's own size once the wheel model is
        scaled by it, so against the unscaled rim the rotor is 1 / fit of its own size, as on
        the car (research/wheels.md, "Brake rotors"; #596)."""
        from dsfforza.convert.forza2dsf.car import load_rotors
        from dsfforza.convert.forza2dsf.wheels import (
            PLAIN_ROTOR_MAX_TRIANGLES,
            _rotor_triangles,
            brake_rotor_section,
        )

        if not self.brake_rotors or self.brake_rotors == "none":
            return None
        try:
            rotors = load_rotors(self.car_dir)
        except (OSError, ValueError):
            return None
        axle = "front" if rotors.get("front") else "rear"
        rotor = rotors.get(axle)
        if not rotor:
            return None
        want_plain = self.brake_rotors == "plain" and len(_rotor_triangles(rotor)[0]) > PLAIN_ROTOR_MAX_TRIANGLES
        car_dir = self.car_dir if self.car_dir.is_dir() else None
        return brake_rotor_section(rotor, lod, self.rotor_fits.get(axle, (1.0, 1.0)), car_dir=car_dir, plain=want_plain)

    def _wheel_paint_scale(self, sections, lods) -> dict[str, float]:
        """Scale, in place, the RGB of the wheel texture's texels by the PaintScale
        of the rim technique whose UV triangles cover them (fm.wheel_paint_scale):
        Forza's rim shaders multiply the texel by it, DSF's Chassis material draws
        the texel as is. Texels no triangle covers take the scale that covers the
        most texels. Without it a light grey rim texture (the Lotus Carlton's 182,
        the median rim 156) drew near white (research/wheels.md, "Rim
        brightness"). Returns {technique: scale} of the wheel's techniques."""
        settings = fm.wheel_shader_settings(self.car_dir)
        w, h, rgba = self.atlases.get(fm.WHEEL)
        scales: dict[str, float] = {}
        triangles: dict[float, list] = {}
        for section in sections:
            for sub in section.subsections:
                if sub.lod not in lods:
                    continue
                m = fm.resolve(section, sub, fm.classify_wheel)
                if m.family != fm.WHEEL or m.kind not in ("textured", "swatch"):
                    continue
                k = fm.wheel_paint_scale(sub.material, settings)
                scales[sub.material] = k
                pool = section.vertices_for(sub)
                triangles.setdefault(k, []).extend(
                    [(u * w, v * h) for u, v in (m.uv(pool[i].uv0) for i in t)] for t in sub.triangles()
                )
        if all(k == 1.0 for k in triangles):
            return scales
        from dsfforza.convert import _geom

        label = np.full((h, w), -1, dtype=np.int64)
        order = sorted(triangles, key=lambda k: -len(triangles[k]))  # the fewer triangles drawn last, on top
        for n, k in enumerate(order):
            ys, xs, _ = _geom.triangles_cells((h, w), np.array(triangles[k], dtype=np.float64).reshape(-1, 3, 2))
            label[ys, xs] = n
        covered = label[label >= 0]
        base = int(np.bincount(covered).argmax()) if len(covered) else 0
        label[label < 0] = base
        factor = np.array(order, dtype=np.float64)[label]
        px = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
        px[:, :, :3] = np.clip(np.rint(px[:, :, :3] * factor[:, :, None]), 0, 255).astype(np.uint8)
        return scales

    def _record_cover_tris(self, section, sub, m: fm.SubMaterial, cov_idx: int) -> None:
        pool = section.vertices_for(sub)
        if not pool:
            return
        is_tex = self.optics_cov_specs[cov_idx].is_textured and m.kind == "textured"
        for tri in sub.triangles():
            pts = [pool[i].position for i in tri]
            uvs = [m.uv(pool[i].uv0) for i in tri] if is_tex else [(0.0, 0.0), (0.0, 0.0), (0.0, 0.0)]
            self.native_cover_tris.append((sub.lod, pts, uvs, cov_idx, id(sub)))

    @staticmethod
    def _sub_has_ends(section, sub) -> tuple[bool, bool]:
        """Return ``(has_front, has_rear)`` in Forza coords (-z front, +z rear) for ``sub``."""
        pool = section.vertices_for(sub)
        if not pool:
            return False, False
        has_front = has_rear = False
        for t in sub.triangles():
            cz = (pool[t[0]].position[2] + pool[t[1]].position[2] + pool[t[2]].position[2]) / 3.0
            if cz > 0.0:
                has_rear = True
            else:
                has_front = True
            if has_front and has_rear:
                break
        return has_front, has_rear

    def _reset_native_optics_state(self) -> None:
        self.optics_mul_specs = []
        self.optics_mul_map = {}
        self.optics_cov_specs = []
        self.optics_cov_map = {}
        self.optics_cov_dual_end = {}
        self.optics_backing_subs = {}
        self.optics_glass_subs = {}
        self.optics_glass_behind = {}
        self.optics_backing_specs = []
        self.optics_glass_specs = []
        self.optics_backing_map = {}
        self.optics_glass_map = {}
        self.optics_sub_lb_map = {}
        self.native_cover_tris = []

    def _collect_native_optics(self, body) -> None:
        """Route detail_glass_*, non-window lights_glass, lamp-cover glass, translucent
        lights_gls_*/reflector (FORZA_LampGlass), and all opaque Forza backing lamps
        (FORZA_LampBacking) onto native GPU GPCH shaders sampling fm.LIGHTS_RAW."""
        import dataclasses

        from dsfforza.convert import lamp_shaders, lenses

        full_settings = lamp_shaders.parse_lamp_settings(self.car_dir)
        self._reset_native_optics_state()
        mul_by_spec: dict = {}
        cov_by_spec: dict = {}
        has_raw_tex = False
        win_secs = set(WINDOW_SECTIONS)

        def _add_cov(spec) -> int:
            idx = cov_by_spec.setdefault(spec, len(self.optics_cov_specs))
            if idx == len(self.optics_cov_specs):
                self.optics_cov_specs.append(spec)
            return idx

        for section in body:
            for sub in section.subsections:
                m = self.resolved.get((id(section), id(sub)))
                if m is None:
                    continue
                t = m.technique.lower()
                if (
                    t.startswith("detail_glass_")
                    and m.family == fm.LIGHTS
                    and m.kind in ("textured", "swatch")
                    and (section.name, sub.material) not in self.dropped_lenses
                ):
                    spec = lamp_shaders.lens_mul_spec(t, full_settings)
                    idx = mul_by_spec.setdefault(spec, len(self.optics_mul_specs))
                    if idx == len(self.optics_mul_specs):
                        self.optics_mul_specs.append(spec)
                    self.optics_mul_map[id(sub)] = idx
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                    self.resolved[(id(section), id(sub))] = dataclasses.replace(m, family=fm.LIGHTS_RAW)
                    has_raw_tex = True
                elif (
                    t in TEXTURED_COVERS
                    and fm.glass_name(section.name) not in win_secs
                    and m.family == fm.LIGHTS
                    and m.kind in ("textured", "swatch")
                ):
                    has_front, has_rear = self._sub_has_ends(section, sub)
                    if has_front and has_rear:
                        f_idx = _add_cov(lamp_shaders.cover_spec("lights_glass", full_settings, is_rear=False))
                        r_idx = _add_cov(lamp_shaders.cover_spec("lights_glass", full_settings, is_rear=True))
                        self.optics_cov_dual_end[id(sub)] = (f_idx, r_idx)
                        idx = r_idx
                    else:
                        idx = _add_cov(lamp_shaders.cover_spec("lights_glass", full_settings, is_rear=has_rear))
                    self.optics_cov_map[id(sub)] = idx
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                    m_raw = dataclasses.replace(m, role=fm.TEXTURED, family=fm.LIGHTS_RAW)
                    self.resolved[(id(section), id(sub))] = m_raw
                    self._record_cover_tris(section, sub, m_raw, idx)
                    has_raw_tex = True
                elif lamp_shaders.is_lamp_cover_glass(section.name, sub.material, win_secs):
                    idx = _add_cov(lamp_shaders.cover_spec("glass", full_settings))
                    self.optics_cov_map[id(sub)] = idx
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                    self._record_cover_tris(section, sub, m, idx)
                elif (
                    m.family == fm.LIGHTS
                    and m.kind in ("textured", "swatch")
                    and m.role == fm.TEXTURED
                    and (section.name, sub.material) not in self.dropped_lenses
                ):
                    is_translucent = (
                        (t.startswith(lenses.LAMP_GLASS) and t not in TEXTURED_COVERS) or t == "reflector"
                    ) and float(full_settings.get(t, {}).get("glassmaxopacity", 1.0)) < 0.999
                    if is_translucent:
                        self.optics_glass_subs[id(sub)] = t
                    else:
                        self.optics_backing_subs[id(sub)] = t
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                    self.resolved[(id(section), id(sub))] = dataclasses.replace(m, family=fm.LIGHTS_RAW)
                    has_raw_tex = True
        if has_raw_tex and fm.LIGHTS_RAW not in self.families:
            self.families = tuple(self.families) + (fm.LIGHTS_RAW,)
            self.weights.setdefault(fm.LIGHTS_RAW, self.weights.get(fm.LIGHTS, 1.0))
        self._resolve_cover_behind_lens(body)

    def _collect_end_depth_tris(self, body, *, rear: bool):
        """Collect finest-LOD lens (`optics_mul_map`), cover/lamp-glass (`optics_cov_map` |
        `optics_glass_subs`), and opaque triangles at one end (`rear=True`: z > 0; `rear=False`: z < 0)."""
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        mul_by_lod: dict[int, list] = {}
        cov_by_lod: dict[int, dict[int, list]] = {}
        op_by_lod: dict[int, list] = {}
        win_secs = set(WINDOW_SECTIONS)
        for section in body:
            sec_is_win = fm.glass_name(section.name) in win_secs
            for sub in section.subsections:
                sid = id(sub)
                pool = section.vertices_for(sub)
                if not pool:
                    continue
                t_arr = sub_tri_array(sub)
                if not len(t_arr):
                    continue
                pos = pool_arrays(pool)[0][t_arr]
                cz = pos[..., 2].mean(axis=1)
                sel = cz > 0.0 if rear else cz < 0.0
                if not sel.any():
                    continue
                p_end = pos[sel]
                if sid in self.optics_mul_map:
                    mul_by_lod.setdefault(sub.lod, []).append(p_end)
                elif sid in self.optics_cov_map or sid in self.optics_glass_subs:
                    cov_by_lod.setdefault(sub.lod, {}).setdefault(sid, []).append(p_end)
                elif not sec_is_win and sub.material.lower() not in ("window", "glass"):
                    op_by_lod.setdefault(sub.lod, []).append(p_end)
        if not mul_by_lod or not cov_by_lod:
            return None
        p_mul = np.concatenate(mul_by_lod[min(mul_by_lod)], axis=0)
        cov_l = {sid: np.concatenate(arrs, axis=0) for sid, arrs in cov_by_lod[min(cov_by_lod)].items()}
        p_op = np.concatenate(op_by_lod[min(op_by_lod)], axis=0) if op_by_lod else None
        return p_mul, cov_l, p_op

    @staticmethod
    def _raster_nearest_z(pts: np.ndarray, x0: float, y0: float, w: int, h: int, *, rear: bool) -> np.ndarray:
        """Nearest-to-camera z-buffer on a VISIBLE_STEP XY grid (+z for rear, -z for front)."""
        z = np.full(w * h, -np.inf if rear else np.inf, dtype=np.float64)
        if not len(pts):
            return z
        dummy_uv = np.zeros((len(pts), 3, 2), dtype=np.float64)
        samp, zf, _, _ = _zbuffer_fragments(
            pts, dummy_uv, x0, y0, w, h, cull_sign=1 if rear else -1, step_x=VISIBLE_STEP, step_y=VISIBLE_STEP
        )
        if len(samp):
            if rear:
                np.maximum.at(z, samp, zf)
            else:
                np.minimum.at(z, samp, zf)
        return z

    def _cover_behind_lens_states(self, body) -> dict[tuple[str, str], str]:
        """Classify each overlapping cover `(section_name, material)` as `'behind'` or `'front'`
        relative to mutually visible `detail_glass_*` lenses at the same end."""
        sub_state: dict[tuple[str, str], str] = {}
        for rear in (True, False):
            got = self._collect_end_depth_tris(body, rear=rear)
            if got is None:
                continue
            p_mul, cov_l, p_op = got
            all_cov = np.concatenate(list(cov_l.values()), axis=0)
            x0 = float(min(p_mul[..., 0].min(), all_cov[..., 0].min())) - VISIBLE_STEP
            x1 = float(max(p_mul[..., 0].max(), all_cov[..., 0].max())) + VISIBLE_STEP
            y0 = float(min(p_mul[..., 1].min(), all_cov[..., 1].min())) - VISIBLE_STEP
            y1 = float(max(p_mul[..., 1].max(), all_cov[..., 1].max())) + VISIBLE_STEP
            w = max(1, int(math.ceil((x1 - x0) / VISIBLE_STEP)))
            h = max(1, int(math.ceil((y1 - y0) / VISIBLE_STEP)))
            z_mul = self._raster_nearest_z(p_mul, x0, y0, w, h, rear=rear)
            if p_op is not None:
                m_box = (
                    (p_op[..., 0].max(axis=1) >= x0)
                    & (p_op[..., 0].min(axis=1) <= x1)
                    & (p_op[..., 1].max(axis=1) >= y0)
                    & (p_op[..., 1].min(axis=1) <= y1)
                )
                z_op = self._raster_nearest_z(p_op[m_box], x0, y0, w, h, rear=rear)
            else:
                z_op = np.full(w * h, -np.inf if rear else np.inf, dtype=np.float64)
            mul_vis = np.isfinite(z_mul) & ((z_mul >= z_op - 1e-4) if rear else (z_mul <= z_op + 1e-4))
            for sid, p_cov in cov_l.items():
                z_cov = self._raster_nearest_z(p_cov, x0, y0, w, h, rear=rear)
                cov_vis = np.isfinite(z_cov) & ((z_cov >= z_op - 1e-4) if rear else (z_cov <= z_op + 1e-4))
                ov = mul_vis & cov_vis
                if not ov.any():
                    continue
                diff = (z_mul[ov] - z_cov[ov]) if rear else (z_cov[ov] - z_mul[ov])
                behind_px = int((diff > 1e-4).sum())
                front_px = int((diff < -1e-4).sum())
                key = self.optics_sub_info.get(sid)
                if key is None or (behind_px == 0 and front_px == 0):
                    continue
                st = "behind" if behind_px > front_px else "front"
                if sub_state.get(key) != "behind":
                    sub_state[key] = st
        return sub_state

    def _resolve_cover_behind_lens(self, body) -> None:
        """Determine per-CoverSpec and per-FORZA_LampGlass draw order against `FORZA_LensMultiply`
        (`detail_glass_*`) from actual 3D depth on mutually visible (unoccluded) overlapping pixels."""
        import dataclasses

        if not self.optics_mul_map or (not self.optics_cov_map and not self.optics_glass_subs):
            return
        sub_state = self._cover_behind_lens_states(body)
        if not sub_state:
            return
        for sid in self.optics_glass_subs:
            if sub_state.get(self.optics_sub_info.get(sid)) == "behind":
                self.optics_glass_behind[sid] = True
        by_idx: dict[int, list[int]] = {}
        for sid, idx in self.optics_cov_map.items():
            by_idx.setdefault(idx, []).append(sid)
        remapped: dict[int, int] = {}
        for idx, sids in list(by_idx.items()):
            states = {
                sub_state[self.optics_sub_info[sid]] for sid in sids if self.optics_sub_info.get(sid) in sub_state
            }
            if not states or states == {"front"}:
                continue
            if states == {"behind"}:
                self.optics_cov_specs[idx] = dataclasses.replace(self.optics_cov_specs[idx], behind_lens=True)
                continue
            new_idx = len(self.optics_cov_specs)
            self.optics_cov_specs.append(dataclasses.replace(self.optics_cov_specs[idx], behind_lens=True))
            for sid in sids:
                if sub_state.get(self.optics_sub_info.get(sid)) == "behind":
                    self.optics_cov_map[sid] = new_idx
                    remapped[sid] = new_idx
        if remapped:
            self.native_cover_tris = [
                (lod, pts, uvs, remapped.get(sid, idx), sid) for lod, pts, uvs, idx, sid in self.native_cover_tris
            ]

    def _collect_baked_lenses(self, body, lods, settings, ids: set) -> None:
        """Legacy software-baked lens selection (used when native_optics is False)."""
        import dataclasses

        from dsfforza.convert import lenses

        shapes = self._lamp_shapes(body, set(lods))
        for section in body:
            for sub in section.subsections:
                m = self.resolved.get((id(section), id(sub)))
                if m is None or m.family != fm.LIGHTS or m.kind != "textured":
                    continue
                technique = m.technique.lower()
                if self.lamp_cover(section, sub, m, shapes):
                    if m.role != fm.TEXTURED:
                        m = dataclasses.replace(m, role=fm.TEXTURED)
                        self.resolved[(id(section), id(sub))] = m
                    self.lens_subs.add(id(sub))
                    ids.add(id(sub))
                elif m.role == fm.TEXTURED and (
                    lenses.is_lens_technique(m.technique)
                    or (
                        technique.startswith(lenses.LAMP_GLASS)
                        and technique not in TEXTURED_COVERS
                        and lenses.opacity_rule(m.technique, settings)[1] < 1.0
                    )
                ):
                    ids.add(id(sub))
        self._drop_lens_skins(body, set(lods), ids)

    def _bake_lenses(self, work, lods, *, retry_cache: dict | None = None) -> None:
        """Forza's lamp lenses and lamp glass are glass; the Lights material is opaque.
        With native_optics enabled, detail_glass_* lenses draw via FORZA_LensMultiply +
        FORZA_LensReflect and exterior glass / lights_glass covers via FORZA_LampCover on
        the dedicated un-darkened LIGHTS_RAW atlas family (zero UV overlap against opaque
        LIGHTS; research/forza-lenses-re.md section 8). Semi-transparent lights_gls_* lamp
        glass (GlassMaxOpacity < 1) still bakes via lenses.bake(), and lamp_glow() stays
        active for front opaque head-lamp day glow."""
        from dsfforza.convert import lenses

        settings = lenses.glass_settings(self.car_dir)
        ids: set[int] = set()
        body = []
        for section, section_lods in work:
            if id(section) in self.wheel_ids:
                continue
            body.append(section)
            for sub in section.subsections:
                if sub.lod in section_lods:
                    self.resolved[(id(section), id(sub))] = self._resolve(section, sub)
        if self.native_optics:
            self._plan_body = body
            self._plan_lods = set(lods)
            self._collect_native_optics(body)
        else:
            self._collect_baked_lenses(body, lods, settings, ids)
        # The head lamps' raw glow (clear front lenses and head lamp surfaces), for _glow.
        w, h, src_lights = self.atlases.get(fm.LIGHTS)
        # Preserve unmodified Forza Lights.xds pixels before lenses.bake() edits fm.LIGHTS in place
        # (semi-transparent emitting lights_gls_* glass must read its original shader alpha mask).
        self._raw_lights_rgba = bytes(src_lights)
        glow = lenses.new_glow(h, w)
        self.lens_filters = np.full((h, w, 3), np.nan)
        if ids:
            self.lens_report = lenses.bake(
                body,
                set(lods),
                self.atlases,
                ids,
                self.car_dir,
                glow=glow,
                dropped=self.dropped_lenses,
                owners=self.glow_owners,
                filters=self.lens_filters,
                retry_cache=retry_cache,
                skip_ids=self.native_lens_subs if self.native_optics else None,
            )
        lenses.lamp_glow(body, set(lods), self.atlases, glow, self.glow_owners)
        self.lamp_raw = glow if np.isfinite(glow[..., 0]).any() else None
        if self.native_optics and not self.optics_backing_subs:
            self._split_conflicting_rear_lights(body, set(lods))

    def _scan_lights_uv_ownership(self, body, lod: int, w: int, h: int):
        """Return (front_head_uv, emit_subs) at `lod` over fm.LIGHTS.

        `front_head_uv` marks texels owned by front non-derived lamps (head lamps, front
        reflectors, `lamp_raw` day-glow texels) so derived emitters never overwrite them;
        `emit_subs` collects all opaque `LAMP_GLOW_DEFAULTS` emitting subsections (both front
        and rear: tail, brake, indicator, reverse, sidelight, DRL, fog)."""
        from dsfforza.convert import _geom
        from dsfforza.convert import lamp_shaders as ls

        front_head_uv = (
            np.isfinite(self.lamp_raw[..., 0]).copy() if self.lamp_raw is not None else np.zeros((h, w), dtype=bool)
        )
        emit_subs: list[tuple[str, str, np.ndarray, np.ndarray]] = []
        for section in body:
            for sub in section.subsections:
                if sub.lod != lod:
                    continue
                m = self.resolved.get((id(section), id(sub)))
                if (
                    m is None
                    or m.family != fm.LIGHTS
                    or m.kind != "textured"
                    or not self._uses_atlas(m)
                    or id(sub) in self.native_lens_subs
                ):
                    continue
                pool = section.vertices_for(sub)
                tris = list(sub.triangles())
                if not tris:
                    continue
                uvs = np.array([triangle_uv(m, [pool[i].uv0 for i in tr]) for tr in tris], dtype=np.float64)
                zs = np.array([sum(pool[i].position[2] for i in tr) / 3.0 for tr in tris], dtype=np.float64)
                ex, ey, _, at = _geom.texels_many(uvs * (w, h))
                owner = np.repeat(np.arange(len(tris)), np.diff(at))
                ok = (ex >= 0) & (ex < w) & (ey >= 0) & (ey < h)
                ex, ey, owner = ex[ok], ey[ok], owner[ok]
                if not len(ex):
                    continue
                if sub.material.lower() in ls.LAMP_GLOW_DEFAULTS:
                    emit_subs.append((section.name, sub.material, ex, ey))
                else:
                    f_sel = zs[owner] < 0
                    if f_sel.any():
                        front_head_uv[ey[f_sel], ex[f_sel]] = True
        return front_head_uv, emit_subs

    @staticmethod
    def _assign_rear_buckets(
        rear_red_subs: list[tuple[str, str, np.ndarray, np.ndarray]],
        conflict_uv: np.ndarray,
        settings: dict,
        h: int,
        w: int,
    ) -> dict[tuple[str, str], str]:
        """Greedily pack emitting Lights subsections into fm.LIGHTS or fm.LIGHTS_REAR[#N] so
        no bucket mixes incompatible derived glow scales or overlaps front head-lamp UVs."""
        from dsfforza.convert import lamp_shaders as ls

        buckets: list[tuple[str, dict[float | None, np.ndarray]]] = [(fm.LIGHTS, {None: conflict_uv})]
        assigned: dict[tuple[str, str], str] = {}
        for sec_name, mat_name, ex, ey in sorted(rear_red_subs, key=lambda x: (x[0], x[1])):
            sc = round(ls.lamp_glow_scale(mat_name, settings) or 0.0, 6)
            chosen_fam = None
            for fam, masks in buckets:
                if any(mask[ey, ex].any() for k, mask in masks.items() if k != sc):
                    continue
                chosen_fam = fam
                masks.setdefault(sc, np.zeros((h, w), dtype=bool))[ey, ex] = True
                break
            if chosen_fam is None:
                n_extra = len(buckets) - 1
                chosen_fam = fm.LIGHTS_REAR if n_extra == 0 else f"{fm.LIGHTS_REAR}#{n_extra}"
                m_new = np.zeros((h, w), dtype=bool)
                m_new[ey, ex] = True
                buckets.append((chosen_fam, {sc: m_new}))
            if chosen_fam != fm.LIGHTS:
                assigned[(sec_name, mat_name)] = chosen_fam
        return assigned

    def _split_conflicting_rear_lights(self, body, lods: set[int]) -> None:
        """Separate emitting LIGHTS subsections whose UVs overlap front head lamps or other
        emitting lamps with incompatible derived glow scales onto fm.LIGHTS_REAR[#N] (same
        DSF Lights material, separate atlas rects), and record front head-lamp UV ownership
        so derived emitters never leak into front head lamps."""
        import dataclasses

        from dsfforza.convert import lamp_shaders as ls

        w, h, _ = self.atlases.get(fm.LIGHTS)
        front_uv, emit_subs = self._scan_lights_uv_ownership(body, min(lods), w, h)
        self._front_lights_uv = front_uv if front_uv.any() else None
        if not emit_subs:
            return
        settings = ls.parse_lamp_settings(self.car_dir)
        assigned = self._assign_rear_buckets(emit_subs, front_uv, settings, h, w)
        if not assigned:
            return
        added_fams: list[str] = []
        for section in body:
            for sub in section.subsections:
                target_fam = assigned.get((section.name, sub.material))
                if target_fam is None:
                    continue
                key = (id(section), id(sub))
                m = self.resolved.get(key)
                if m is not None and m.family == fm.LIGHTS and m.kind == "textured":
                    self.resolved[key] = dataclasses.replace(m, family=target_fam)
                    if target_fam not in added_fams:
                        added_fams.append(target_fam)
        for fam in added_fams:
            if fam not in self.families:
                self.families = tuple(self.families) + (fam,)
                self.weights.setdefault(fam, self.weights.get(fm.LIGHTS, 1.0))

    def _drop_lens_skins(self, sections, lods, ids: set) -> None:
        """Lamp covers (lamp_cover, in `ids`) whose texels are COVER_ON_LENS or more of the
        lenses' texels are a second skin over the lenses, drawn with the lens artwork: left out
        (dropped_lenses) and not baked. Baked, each cover wrote its own bake into the lenses'
        texels: the Panoz Esperante's covers both sample the left tail lenses' texels, and the
        left tails came out paler and glowed more than the right (the right lenses have texels
        of their own)."""
        from dsfforza.convert import lenses

        w, h, _ = self.atlases.get(fm.LIGHTS)
        lod = min(lods)
        lens_texels, covers = set(), []
        for section in sections:
            for sub in section.subsections:
                if sub.lod != lod or id(sub) not in ids:
                    continue
                m = self.resolved[(id(section), id(sub))]
                got = lenses._lens_samples(section, sub, m, w, h)
                if got is None:
                    continue
                texels = set((got[1] * w + got[0]).tolist())
                if m.technique.lower() in TEXTURED_COVERS:
                    covers.append((section, sub, texels))
                elif lenses.is_lens_technique(m.technique):
                    lens_texels |= texels
        for section, sub, texels in covers:
            if len(texels & lens_texels) >= COVER_ON_LENS * len(texels):
                self.dropped_lenses.add((section.name, sub.material))
        if not covers:
            return
        for section in sections:
            for sub in section.subsections:
                if (section.name, sub.material) in self.dropped_lenses:
                    ids.discard(id(sub))

    def _lamp_shapes(self, sections, lods) -> list:
        """(lod, positions) of the Lights surfaces of `sections` (atlas or swatch; not lenses or covers),
        for _over_lamp before plan() has collected lamp_tris."""
        from dsfforza.convert import lenses

        out = []
        for section in sections:
            for sub in section.subsections:
                m = self.resolved.get((id(section), id(sub)))
                if (
                    sub.lod not in lods
                    or m is None
                    or m.role != fm.TEXTURED
                    or fm.base_family(m.family or "") != fm.LIGHTS
                    or lenses.is_lens_technique(m.technique)
                    or m.technique.lower() in TEXTURED_COVERS
                ):
                    continue
                pool = section.vertices_for(sub)
                out += [(sub.lod, [pool[i].position for i in t]) for t in sub.triangles()]
        return out

    def lamp_cover(self, section, sub, m: fm.SubMaterial, shapes=None) -> bool:
        """A textured lamp cover (TEXTURED_COVERS: lights_glass) on the
        Lights atlas, outside the window sections, with a Lights surface behind at least
        COVER_MIN_SHARE of its area: baked over the lamp (_bake_lenses) instead of drawn as
        DSF's dark window glass, which hid the lamp (127 cars, issue #89), or moved to the
        atlas as an opaque plate (is_lens). Forza draws it as the texel with an opacity of
        max(texel alpha, GlassColor.w) capped by GlassMaxOpacity (lenses.opacity_rule)."""
        if (
            self.classifier is not None
            or fm.base_family(m.family or "") != fm.LIGHTS
            or m.kind != "textured"
            or m.technique.lower() not in TEXTURED_COVERS
            or fm.glass_name(section.name) in WINDOW_SECTIONS  # lexanF..: race cars' windows
        ):
            return False
        key = ("textured", id(sub))
        if key not in self._covers or self._covers[key][0] is not sub:
            self._covers[key] = (sub, self._over_lamp(section, sub, shapes) >= COVER_MIN_SHARE)
        return self._covers[key][1]

    def _art_swatch(self, section, sub, m: fm.SubMaterial) -> fm.SubMaterial:
        """A trim-artwork subsection as one flat colour: the mean of the opaque
        texels under its triangles (trim_art.triangle_texels)."""
        import dataclasses

        from dsfforza.convert import trim_art

        w, h, rgba = self.atlases.get(m.family)
        image = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)  # read only here: no copy
        pool = section.vertices_for(sub)
        from dsfforza.formats.carbin import sub_tri_array

        ys, xs, _ = trim_art.triangles_cells(image.shape, trim_art.texel_points(m, pool, sub_tri_array(sub), w, h))
        texels = image[ys, xs]
        opaque = texels[texels[:, 3] >= trim_art.ALPHA_OPAQUE]
        colour = tuple(int(round(c)) for c in (opaque if len(opaque) else texels).mean(0))
        return dataclasses.replace(m, kind="swatch", colour=colour)

    def _tiling_swatch(self, section, sub, m: fm.SubMaterial) -> fm.SubMaterial:
        """A lamp part that tiles the Lights atlas (UVs past 0..1) and that unwrap_tiles can't
        lay on the atlas (triangles across a tile edge) as one flat Lights colour: the
        mean texel at its corners and centres, UVs wrapped as Forza's sampler does. The
        atlas regions can't hold a tiling footprint, and as untextured trim the bowls
        drew in the shared trim's dark texel: the Mustang's head lamps were a black strip
        (issue #158)."""
        import dataclasses

        w, h, rgba = self.atlases.get(m.family)
        image = np.frombuffer(bytes(rgba), dtype=np.uint8).reshape(h, w, 4)
        pool = section.vertices_for(sub)
        uvs = np.array([[m.uv(pool[i].uv0) for i in tri] for tri in sub.triangles()], float)
        if not len(uvs):
            return m
        uvs = np.concatenate([uvs.reshape(-1, 2), uvs.mean(1)]) % 1.0
        texels = image[(uvs[:, 1] * h).astype(int).clip(0, h - 1), (uvs[:, 0] * w).astype(int).clip(0, w - 1)]
        colour = tuple(int(round(c)) for c in texels.astype(float).mean(0))
        return dataclasses.replace(m, kind="swatch", colour=colour)

    def _layout(
        self,
        tris,
        keys,
        tested,
        swatches,
        extra_solids,
        *,
        region_cache: dict | None = None,
        excluded: frozenset[int] | None = None,
    ) -> None:
        """Regions, swatch cells and packing for these atlas triangles and swatches."""
        self.regions, self.owners, self.alpha_only = {}, {}, set()
        self.solids, self.solid_colours, self.scale = {}, {}, {}
        self._glow_kept = self._render_kept = None  # _glow_parts', render's blocks
        for family in self.families:
            w, h, _ = self.atlases.get(family)
            self.src_sizes[family] = (w, h)
            if not tris[family]:
                rects, owner = [], []
            elif region_cache is not None and excluded is not None:
                fam_sids = {k[0] for k in keys[family]}
                ck = (family, frozenset(fam_sids))
                cached = region_cache.get(ck)
                if cached is None:
                    cached = find_regions(tris[family], (w, h))
                    region_cache[ck] = cached
                rects, owner = cached
            else:
                rects, owner = find_regions(tris[family], (w, h))
            self.regions[family] = [Region(family, r) for r in rects]
            for key, n in zip(keys[family], owner):
                self.owners[key] = n
            mixed = {n for n, t in zip(owner, tested[family]) if not t}
            self.alpha_only |= {(family, n) for n in set(owner) - mixed}
        lights_sig = (
            id(self.atlases),
            tuple(
                (f, tuple(r.src for r in self.regions.get(f, ())))
                for f in self.families
                if f in (fm.LIGHTS, fm.LIGHTS_RAW) or fm.is_lights_rear(f)
            ),
            len(self.native_lens_tris),
            self.native_optics,
        )
        if lights_sig != getattr(self, "_lights_sig", None):
            self._red_curve_done = self._lens_scale_done = self._white_scale_done = self._glow_done = False
            self._lights_sig = lights_sig
        self._floors(tris, keys)
        # Swatch cells only once the regions are known: a red lamp swatch's
        # alpha comes from the car's own red curve (_red_lamp_curve, sampled
        # over the lights regions), and triangle_uvs converts the colour again
        # to find its cell. Converted before the regions, the swatch got the
        # shared curve here and the car's curve there: KeyError for the FH1
        # M5's and Gallardo's red tail lamp swatches.
        fm.sample_colours([m for _, m in swatches if m.colour is None], self.atlases)  # art swatches have theirs
        for sub, m in swatches:
            if m.technique in fm.ALPHA_TESTED and m.colour[3] < 128:
                self.cutout.add(id(sub))
                continue
            if m.family in self.filler and m.colour[3] < 128:
                # Mostly filler (the Jeep's wheel leather: a 4-texel footprint
                # a third on badge letters): all filler.
                m.colour = tuple(self.filler[m.family][:3]) + (m.colour[3],)
            colour = self._convert_texel(m.family, *m.colour)
            self.solid_colours[("swatch",) + colour] = colour
        self.solid_colours[("paint",)] = self.plain
        for key, colour in (extra_solids or {}).items():
            self.solid_colours[key] = tuple(colour)
        self._pack()

    def _floors(self, tris, keys) -> None:
        """Region.floor for the regions drawn over a large surface outside the cabin
        (FLOOR_DENSITY, FLOOR_MIN_AREA, FLOOR_MAX_SHARE): from each region's triangles at
        the finest LOD planned, its source texels per metre on the car. Exterior atlases
        only (no classifier: the cockpit weights its own families)."""
        self.raised = {}
        if self.classifier is not None or not self.use_floors:
            return
        lods = [v[0] for v in self.tri_area.values()]
        if not lods:
            return
        finest = min(lods)
        width, height = self.size
        demand = []
        for family in self.families:
            if fm.base_family(family) != fm.NODAMAGE:  # the car's artwork; lamps keep the uniform scale
                continue
            w, h = self.src_sizes[family]
            area = [0.0] * len(self.regions[family])
            texels = [0.0] * len(self.regions[family])
            for uvs, key in zip(tris[family], keys[family]):
                lod, a, outside = self.tri_area.get(key, (None, 0.0, False))
                if lod != finest or not outside:
                    continue
                n = self.owners[key]
                (u0, v0), (u1, v1), (u2, v2) = uvs[:3]
                area[n] += a
                texels[n] += 0.5 * abs((u1 - u0) * (v2 - v0) - (u2 - u0) * (v1 - v0)) * w * h
            for n, r in enumerate(self.regions[family]):
                rect = (r.src[2] - r.src[0]) * (r.src[3] - r.src[1])
                if area[n] < FLOOR_MIN_AREA or texels[n] <= 0 or texels[n] < FLOOR_MIN_COVER * rect:
                    continue
                density = math.sqrt(texels[n] / area[n])  # source texels per metre
                r.floor = min(1.0, FLOOR_DENSITY / density)
                demand.append((family, n, r))
        cost = sum((r.src[2] - r.src[0]) * (r.src[3] - r.src[1]) * r.floor**2 for _, _, r in demand)
        if cost > FLOOR_MAX_SHARE * width * height:
            for _, _, r in demand:
                r.floor *= math.sqrt(FLOOR_MAX_SHARE * width * height / cost)
        for family, n, r in demand:
            self.raised[(family, n)] = r.floor

    def wheel_texture(self) -> bool:
        """Whether the car folder holds the wheel texture (port_car.extract_wheel)."""
        return self._has(fm.WHEEL)

    def _has(self, family: str) -> bool:
        try:
            fm.texture_path(self.car_dir, family, self.lod0)
        except (FileNotFoundError, OSError):
            return False
        return True

    def _resolve(self, section, sub) -> fm.SubMaterial:
        if id(section) in self.wheel_ids:
            return fm.resolve(section, sub, fm.classify_wheel)
        m = fm.resolve(section, sub, self.classifier or fm.classify)
        technique, scale = fm.technique_scale(m.technique)
        if scale != 1.0 and m.family:
            import dataclasses

            m = dataclasses.replace(m, family=fm.scaled_family(m.family, scale))
        if technique in GREY_TECHNIQUES and self.atlases is not None and m.kind == "textured":
            return self._art_swatch(section, sub, m)
        tiling_lamp = m.role == fm.TEXTURED and fm.base_family(m.family) == fm.LIGHTS and m.kind == "tiling"
        if tiling_lamp and self.atlases is not None and self.classifier is None:
            return unwrap_tiles(section, sub, m, lights_image(self.atlases)) or self._tiling_swatch(section, sub, m)
        if self.classifier is None and self.is_lens(section, sub, m):
            import dataclasses

            m = dataclasses.replace(m, role=fm.TEXTURED)
            self.lens_subs.add(id(sub))
        return m

    def _over_lamp(self, section, sub, shapes=None) -> float:
        """Share of a subsection's area whose triangle centres, seen along z towards the car,
        lie on a Lights triangle (shapes: (lod, positions); default lamp_tris and
        lamp_swatch_tris; same LOD) 0 to COVER_DEPTH behind."""
        if shapes is None:
            shapes = [(t[0], t[1]) for t in self.lamp_tris] + self.lamp_swatch_tris
        lods = {t[0] for t in shapes}
        if not lods:
            return 0.0
        lod = sub.lod if sub.lod in lods else min(lods)
        lamps = np.array([t[1] for t in shapes if t[0] == lod], float)  # (n, 3, 3)
        pool = section.vertices_for(sub)
        tris = np.array([[pool[i].position for i in t] for t in sub.triangles()], float)
        if not len(tris):
            return 0.0
        area = 0.5 * np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1)
        if area.sum() <= 0:
            return 0.0
        centres = tris.mean(1)
        outward = -1.0 if centres[:, 2].mean() < 0 else 1.0  # Forza's front is -z
        a, b, c = lamps[:, 0], lamps[:, 1], lamps[:, 2]
        hit = np.zeros(len(centres), bool)
        for i, (x, y, z) in enumerate(centres):

            def side(p, q, x=x, y=y):
                return (q[:, 0] - p[:, 0]) * (y - p[:, 1]) - (q[:, 1] - p[:, 1]) * (x - p[:, 0])

            d1, d2, d3 = side(a, b), side(b, c), side(c, a)
            inside = ((d1 >= 0) & (d2 >= 0) & (d3 >= 0)) | ((d1 <= 0) & (d2 <= 0) & (d3 <= 0))
            depth = (z - lamps[inside][:, :, 2].mean(1)) * outward
            hit[i] = bool(((depth > 0) & (depth < COVER_DEPTH)).any())
        return float(area[hit].sum() / area.sum())

    def is_lens(self, section, sub, m: fm.SubMaterial) -> bool:
        """A coloured rear lamp lens drawn with a textured lamp-cover glass technique
        (lights_glass on the Lights atlas; not plain glass,
        TEXTURED_COVERS). DSF's
        shared glass would draw it clear, with the glass texture's crack
        bands, over whatever lies behind: the DMC-12's tail lamps are a white
        reflector under a red, amber and white grid lens, and came out white
        with crack lines (runs host-20261023-082346, -083742). Vanilla tail lamps
        are opaque Lights-material texels, so such lenses go to the atlas.
        Front covers stay glass: on several FH1 cars (Challenger, S65, 300C,
        Golf R) their UVs land on red texels Forza doesn't show."""
        if (
            m.role != fm.GLASS
            or m.family != fm.LIGHTS
            or m.kind != "textured"
            or m.technique.lower() not in TEXTURED_COVERS
            or self.atlases is None
            or fm.LIGHTS not in self.families
        ):
            return False
        pool = section.vertices_for(sub)
        used = {i for tri in sub.triangles() for i in tri}
        if not used or sum(pool[i].position[2] for i in used) / len(used) < LENS_REAR_Z:
            return False  # Forza's front is -z
        w, h, rgba = self.atlases.get(fm.LIGHTS)
        total = [0, 0, 0, 0]
        for i in used:
            u, v = m.uv(pool[i].uv0)
            x = min(w - 1, max(0, int(u * w)))
            y = min(h - 1, max(0, int(v * h)))
            for c in range(4):
                total[c] += rgba[(y * w + x) * 4 + c]
        r, g, b, a = (t / len(used) for t in total)
        return r - max(g, b) >= LENS_MIN_RED and a >= LENS_MIN_ALPHA

    def _uses_atlas(self, m: fm.SubMaterial) -> bool:
        if m.family is None or m.family not in self.families:
            return False
        return m.role == fm.TEXTURED

    def _pack(self) -> None:
        width, height = self.size
        regions = [r for family in self.families for r in self.regions[family]]
        solid_keys = list(self.solid_colours)

        def attempt(s: float):
            sizes = [
                (
                    _round_up((r.src[2] - r.src[0]) * self._region_scale(s, r)) + 2 * PAD,
                    _round_up((r.src[3] - r.src[1]) * self._region_scale(s, r)) + 2 * PAD,
                )
                for r in regions
            ]
            sizes += [(SOLID_CELL, SOLID_CELL)] * len(solid_keys)
            pos = skyline_pack(sizes, width, height)
            return (s, sizes, pos) if pos is not None else None

        # Largest uniform scale (never above the Forza resolution) that packs.
        best = attempt(1.0)
        lo, hi = 0.0, 1.0
        while best is None or (best[0] < 1.0 and hi - lo > 0.002):
            s = (lo + hi) / 2
            if s < 0.02:
                raise ValueError(f"textured regions don't fit a {width}x{height} atlas")
            result = attempt(s)
            if result is not None:
                best, lo = result, s
            else:
                hi = s
        s, sizes, pos = best
        for r, size, p in zip(regions, sizes, pos):
            r.dst, r.size, r.scale = p, size, self._region_scale(s, r)
        for key, p in zip(solid_keys, pos[len(regions) :]):
            self.solids[key] = p
        self.scale = {family: self._family_scale(s, family) for family in self.families}
        self.pack_scale = s

    def _scale_of(self, r: Region) -> float:
        """The scale _pack gave a region; its family's for one laid out by hand."""
        return r.scale or self.scale[r.family]

    def _region_scale(self, s: float, r: Region) -> float:
        """A region's scale: its family's, or its floor (_floors) where that is higher."""
        return max(self._family_scale(s, r.family), r.floor)

    def _family_scale(self, s: float, family: str) -> float:
        """DSF texels per source texel for a family: the weighted uniform
        scale, never above the Forza resolution (a weighted family would
        otherwise be upscaled while the others still need room)."""
        return min(1.0, s * self.weights[family])

    # -- per-subsection answers --
    def submaterial(self, section, sub) -> fm.SubMaterial:
        """The subsection's material as plan() resolved it, also when a later pass (plates,
        damage.split_exposed) hands it in inside a new section object; a subsection those
        passes make (a plate, a split piece) is a new object, resolved here. Resolved again,
        a planned subsection lost what plan() decided after _resolve, and with no atlas cell
        it drew as shared trim in the exterior entry, the one the player's car draws:
        - a tiling lamp part sampled the Lights atlas after lenses.bake had written into it
          and a plain lamp swatch had no colour (the Mustang GT 05's head lamp bowls never
          glowed, issue #158), and lamp glass baked as a lens (_bake_lenses) drew as window
          glass;
        - trim artwork (trim_art) became a fresh grey swatch (_art_swatch) or, drawn flat
          (art_flat), its textured self, and never reached its gloss material (issue #173)."""
        key = (id(section), id(sub))
        if key not in self.resolved:
            planned = self.planned.get(id(sub))
            self.resolved[key] = planned[1] if planned and planned[0] is sub else self._resolve(section, sub)
        return self.resolved[key]

    @property
    def native_lens_subs(self) -> frozenset[int]:
        """id(sub) of subsections rendered via native GPU optics (cannot emit light themselves)."""
        return frozenset(self.optics_mul_map) | frozenset(self.optics_cov_map)

    def _repack_reverted_raw(self, reverted_raw: set[int]) -> None:
        state = getattr(self, "_plan_layout_state", None)
        if state is None or not reverted_raw:
            return
        tris, keys, tested, swatches, extra_solids = state
        if fm.LIGHTS_RAW not in tris or fm.LIGHTS not in tris:
            return
        new_raw_t, new_raw_k, new_raw_a = [], [], []
        for tri_uv, key_k, is_at in zip(tris[fm.LIGHTS_RAW], keys[fm.LIGHTS_RAW], tested[fm.LIGHTS_RAW], strict=True):
            if key_k[0] in reverted_raw:
                tris[fm.LIGHTS].append(tri_uv)
                keys[fm.LIGHTS].append(key_k)
                tested[fm.LIGHTS].append(is_at)
            else:
                new_raw_t.append(tri_uv)
                new_raw_k.append(key_k)
                new_raw_a.append(is_at)
        tris[fm.LIGHTS_RAW] = new_raw_t
        keys[fm.LIGHTS_RAW] = new_raw_k
        tested[fm.LIGHTS_RAW] = new_raw_a
        self._layout(tris, keys, tested, swatches, extra_solids)
        self.__dict__.pop("_owners_by_sub", None)
        self.__dict__.pop("_dropped_by_sub", None)
        self.__dict__.pop("_render_kept", None)

    def _revert_optics_tris(self, sub_ids: set[int] | frozenset[int], reverted_raw: set[int]) -> None:
        self.lamp_tris.extend(
            (t[0], t[1], t[2], self.optics_sub_info.get(t[4], ("", "")))
            for t in self.native_lens_tris
            if t[4] in sub_ids
        )
        self.native_lens_tris = [t for t in self.native_lens_tris if t[4] not in sub_ids]
        self.lamp_tris.extend(
            (t[0], t[1], t[2], self.optics_sub_info.get(t[4], ("", "")))
            for t in self.native_cover_tris
            if t[4] in reverted_raw
        )
        self.native_cover_tris = [t for t in self.native_cover_tris if t[4] not in sub_ids]

    def _bake_reverted_raw(self, reverted_raw: set[int]) -> None:
        """Bake reverted fallback detail_glass_*/lights_glass subsections onto fm.LIGHTS
        (just as _bake_lenses does for non-native lenses) so fallback lamps inherit their
        backing's glow alpha (e.g. FH1 NIS_GTR_12 bumperRa/detail_glass_red over fogred)."""
        if not reverted_raw or self.atlases is None or not self.bake_lenses:
            return
        body = getattr(self, "_plan_body", None)
        lods = getattr(self, "_plan_lods", None)
        if not body or not lods:
            return
        from dsfforza.convert import lenses

        w, h, _ = self.atlases.get(fm.LIGHTS)
        glow = self.lamp_raw if self.lamp_raw is not None else lenses.new_glow(h, w)
        if self.lens_filters is None:
            self.lens_filters = np.full((h, w, 3), np.nan)
        lenses.bake(
            body,
            lods,
            self.atlases,
            reverted_raw,
            self.car_dir,
            glow=glow,
            dropped=None,
            owners=self.glow_owners,
            filters=self.lens_filters,
            skip_ids=self.native_lens_subs,
        )
        if np.isfinite(glow[..., 0]).any():
            self.lamp_raw = glow

    def drop_native_optics(self, sub_ids: set[int] | frozenset[int]) -> None:
        """Revert fallback lens/cover subsections with no drawn emitting backing back to
        non-native DSF materials (Lights / Glass) and route their UVs and regions back from
        fm.LIGHTS_RAW to fm.LIGHTS so they receive full Lights conversion and glow alpha."""
        import dataclasses

        if not sub_ids:
            return
        changed = False
        reverted_raw: set[int] = set()
        for sid in sub_ids:
            changed = (self.optics_mul_map.pop(sid, None) is not None) or changed
            changed = (self.optics_cov_map.pop(sid, None) is not None) or changed
            self.fallback_lights_subs.add(sid)
        for key, m in list(self.resolved.items()):
            if key[1] in sub_ids and m.family == fm.LIGHTS_RAW:
                self.resolved[key] = dataclasses.replace(m, family=fm.LIGHTS, role=fm.TEXTURED)
                reverted_raw.add(key[1])
                changed = True
        for sid in reverted_raw:
            planned = self.planned.get(sid)
            if planned is not None and planned[1].family == fm.LIGHTS_RAW:
                self.planned[sid] = (planned[0], dataclasses.replace(planned[1], family=fm.LIGHTS, role=fm.TEXTURED))
        if not changed:
            return
        self._revert_optics_tris(sub_ids, reverted_raw)
        self._bake_reverted_raw(reverted_raw)
        self._repack_reverted_raw(reverted_raw)
        self.__dict__.pop("_mul_mask_kept", None)
        self.__dict__.pop("_glow_kept", None)
        self._red_curve_done = False
        self._glow_done = False

    def material(self, section, sub) -> str:
        sid = id(sub)
        if sid in self.cutout or self.dropped_lens(section, sub):
            return fm.SKIP
        m = self.submaterial(section, sub)
        has_tex = (m.kind == "textured" and sid in self.atlas_subs) or (m.kind == "swatch" and self._has_cell(m))
        if sid in self.optics_mul_map and has_tex:
            return f"{OPTICS_MUL_PREFIX}{self.optics_mul_map[sid]}"
        if sid in self.optics_cov_map:
            idx = self.optics_cov_map[sid]
            spec = self.optics_cov_specs[idx]
            if not spec.is_textured:
                return f"{OPTICS_COV_PLAIN_PREFIX}{idx}"
            if has_tex:
                return f"{OPTICS_COV_TEX_PREFIX}{idx}"
        if sid in self.optics_backing_map and has_tex:
            return f"{OPTICS_BACKING_PREFIX}{self.optics_backing_map[sid]}"
        if sid in self.optics_glass_map and has_tex:
            return f"{OPTICS_GLASS_PREFIX}{self.optics_glass_map[sid]}"
        if sid in self.fallback_lights_subs and m.family == fm.LIGHTS_RAW and has_tex:
            return LIGHTS_MAT
        if self._uses_atlas(m) and has_tex:
            if m.family in (fm.LIGHTS, fm.LIGHTS_RAW) or fm.is_lights_rear(m.family):
                return LIGHTS_MAT
            if m.family == fm.WHEEL_BLUR:
                return WHEEL_BLUR_MAT
            if sid in self.gloss:
                return f"{GLOSS_PREFIX}{self.gloss[sid]}"
            return CHASSIS
        if m.role == fm.TEXTURED:
            return fm.TRIM  # tiling/procedural lamp parts: untextured
        return m.role

    def dropped_lens(self, section, sub) -> bool:
        """A swatch lens left out at every LOD: lenses.bake laid its tint over the lamp behind."""
        return (section.name, sub.material) in self.dropped_lenses

    def _has_cell(self, m: fm.SubMaterial) -> bool:
        """Whether a swatch has its colour cell: a subsection at a LOD plan() didn't lay
        out (the cockpit's shell of exterior sections) has none; a trim_art grey cell
        there gets a colour from _resolve all the same, and draws as shared trim."""
        return m.colour is not None and ("swatch",) + self._convert_texel(m.family, *m.colour) in self.solids

    def solid_uv(self, key) -> tuple[float, float]:
        x, y = self.solids[key]
        return (x + SOLID_CELL / 2) / self.size[0], (y + SOLID_CELL / 2) / self.size[1]

    @property
    def paint_uv(self) -> tuple[float, float]:
        return self.solid_uv(("paint",))

    def sub_uv_fn(self, section, sub):
        """Fast per-subsection triangle_uvs callable (hoists submaterial/material/region setup)."""
        sub_id = id(sub)
        dropped = self.dropped
        m = self.submaterial(section, sub)
        is_atlas = is_atlas_kind(self.material(section, sub))
        is_tile = isinstance(m, TileWrapped)
        m_uv = m.uv
        if not is_atlas:
            if not dropped:
                if is_tile:
                    return lambda _k, raw: (m.triangle(raw), None)
                return lambda _k, raw: ([m_uv(r) for r in raw], None)

            def _non_atlas(k, raw):
                if (sub_id, k) in dropped:
                    return None, DROP
                return (m.triangle(raw) if is_tile else [m_uv(r) for r in raw]), None

            return _non_atlas
        if m.kind == "swatch":
            key = ("swatch",) + self._convert_texel(m.family, *m.colour)
            suv = self.solid_uv(key)
            if not dropped:
                return lambda _k, raw, _suv=suv, _key=key: ([_suv] * len(raw), _key)

            def _swatch(k, raw, _suv=suv, _key=key):
                if (sub_id, k) in dropped:
                    return None, DROP
                return [_suv] * len(raw), _key

            return _swatch
        family = m.family
        regions = self.regions[family]
        owners = self.owners
        src_size = self.src_sizes[family]
        dst_size = self.size
        scales = [self._scale_of(r) for r in regions]
        tags = [(family, i) for i in range(len(regions))]

        def _atlas_fn(k, raw):
            if dropped and (sub_id, k) in dropped:
                return None, DROP
            n = owners[(sub_id, k)]
            r = regions[n]
            sc = scales[n]
            rmap = r.map
            if is_tile:
                uvs = m.triangle(raw)
                mapped = [rmap(min(1.0, max(0.0, u)), min(1.0, max(0.0, v)), src_size, sc, dst_size) for u, v in uvs]
                return mapped, (family, n, m.tile(raw))
            mapped = []
            for r0 in raw:
                u, v = m_uv(r0)
                mapped.append(rmap(min(1.0, max(0.0, u)), min(1.0, max(0.0, v)), src_size, sc, dst_size))
            return mapped, tags[n]

        return _atlas_fn

    def remap_split_triangles(self, remap: dict[int, list[int]]) -> None:
        """Update per-triangle atlas ownership (`owners`, `dropped`, `tri_area`) after a subsection's
        triangles are subdivided into child triangles (`id(sub) -> [orig_k, ...]`)."""
        if not remap:
            return
        for sid, orig_ks in remap.items():
            old_owners = {k: self.owners.pop((sid, k)) for k in set(orig_ks) if (sid, k) in self.owners}
            old_dropped = {k for k in set(orig_ks) if (sid, k) in self.dropped}
            for k in old_dropped:
                self.dropped.discard((sid, k))
            old_areas = {k: self.tri_area.pop((sid, k)) for k in set(orig_ks) if (sid, k) in self.tri_area}
            for new_k, orig_k in enumerate(orig_ks):
                if orig_k in old_owners:
                    self.owners[(sid, new_k)] = old_owners[orig_k]
                if orig_k in old_dropped:
                    self.dropped.add((sid, new_k))
                if orig_k in old_areas:
                    self.tri_area[(sid, new_k)] = old_areas[orig_k]
        self.__dict__.pop("_owners_by_sub", None)
        self.__dict__.pop("_dropped_by_sub", None)

    def _sub_owners(self, sub_id: int):
        """Cached per-sub owner lookup: single region index int, or {k: region_idx}."""
        cache = self.__dict__.get("_owners_by_sub")
        if cache is None:
            tmp: dict[int, dict[int, int]] = {}
            for (sid, k), n in self.owners.items():
                tmp.setdefault(sid, {})[k] = n
            cache = {}
            for sid, d in tmp.items():
                vals = set(d.values())
                cache[sid] = next(iter(vals)) if len(vals) == 1 else d
            self._owners_by_sub = cache
        return cache.get(sub_id)

    def _sub_dropped(self, sub_id: int) -> set[int] | None:
        if not self.dropped:
            return None
        cache = self.__dict__.get("_dropped_by_sub")
        if cache is None:
            cache = {}
            for sid, k in self.dropped:
                cache.setdefault(sid, set()).add(k)
            self._dropped_by_sub = cache
        return cache.get(sub_id)

    def _sub_uv_tile_wrapped(self, m: TileWrapped, u_raw, v_raw):
        """Apply TileWrapped per-triangle tile shift, clamp, and collapse to (T, 3) UVs."""
        # Fast float64 sum for interior triangles; recompute integer-boundary centroids with
        # Python's compensated sum() so TileWrapped.tile() parity holds to the last bit.
        u_mean = ((u_raw[:, 0] + u_raw[:, 1]) + u_raw[:, 2]) / 3.0
        v_mean = ((v_raw[:, 0] + v_raw[:, 1]) + v_raw[:, 2]) / 3.0
        tx = np.floor(u_mean).astype(np.int64)
        ty = np.floor(v_mean).astype(np.int64)
        if m.collapse is not None:
            if m.collapse[0] == 0:
                tx = np.zeros_like(tx)
            else:
                ty = np.zeros_like(ty)
        if m.collapse is None or m.collapse[0] != 0:
            amb_u = np.flatnonzero(np.abs(u_mean - np.rint(u_mean)) < 1e-12)
            for idx in amb_u.tolist():
                tx[idx] = math.floor(sum(u_raw[idx].tolist()) / 3)
        if m.collapse is None or m.collapse[0] != 1:
            amb_v = np.flatnonzero(np.abs(v_mean - np.rint(v_mean)) < 1e-12)
            for idx in amb_v.tolist():
                ty[idx] = math.floor(sum(v_raw[idx].tolist()) / 3)
        u_s = u_raw - tx[:, None]
        v_s = v_raw - ty[:, None]
        u = np.where(np.isnan(u_s), 0.0, np.clip(u_s, 0.0, 1.0))
        v = np.where(np.isnan(v_s), 0.0, np.clip(v_s, 0.0, 1.0))
        if m.collapse is not None:
            if m.collapse[0] == 0:
                u[:] = m.collapse[1]
            else:
                v[:] = m.collapse[1]
        return u, v, tx, ty

    def sub_uv_batch(self, section, sub, k_arr, raw_uv0):
        """Vectorized batch equivalent of sub_uv_fn (including TileWrapped)."""
        m = self.submaterial(section, sub)
        is_tw = isinstance(m, TileWrapped)
        sub_id = id(sub)
        sub_drop = self._sub_dropped(sub_id)
        if sub_drop:
            keep = np.fromiter((int(k) not in sub_drop for k in k_arr.tolist()), dtype=bool, count=len(k_arr))
            if not keep.any():
                return keep, None, None, (None,)
            k_arr = k_arr[keep]
            raw_uv0 = raw_uv0[keep]
        else:
            keep = None
        is_atlas = is_atlas_kind(self.material(section, sub))
        x_off, x_scale, y_off, y_scale = m.uv_transform
        u_raw = raw_uv0[:, :, 0] * x_scale + x_off
        v_raw = raw_uv0[:, :, 1] * y_scale + y_off
        if is_tw:
            u, v, tx, ty = self._sub_uv_tile_wrapped(m, u_raw, v_raw)
        else:
            u, v, tx, ty = u_raw, v_raw, None, None
        if not is_atlas:
            return keep, np.stack((u, v), axis=2), None, (None,)
        if m.kind == "swatch":
            key = ("swatch",) + self._convert_texel(m.family, *m.colour)
            return keep, self.solid_uv(key), None, (key,)
        family = m.family
        regions = self.regions[family]
        src_w, src_h = self.src_sizes[family]
        dst_w, dst_h = self.size
        if not is_tw:
            # Match scalar min(1.0, max(0.0, x)) which clamps NaN to 0.0 (np.clip preserves NaN).
            u = np.where(np.isnan(u), 0.0, np.clip(u, 0.0, 1.0))
            v = np.where(np.isnan(v), 0.0, np.clip(v, 0.0, 1.0))
        own = self._sub_owners(sub_id)
        if isinstance(own, int):
            r = regions[own]
            sc = self._scale_of(r)
            mx = (r.dst[0] + PAD + (u * src_w - r.src[0]) * sc) / dst_w
            my = (r.dst[1] + PAD + (v * src_h - r.src[1]) * sc) / dst_h
            if not is_tw:
                return keep, np.stack((mx, my), axis=2), None, ((family, own),)
            reg_arr = np.full(len(tx), own, dtype=np.int64)
        else:
            reg_idx = np.fromiter((own[int(k)] for k in k_arr.tolist()), dtype=np.int32, count=len(k_arr))
            scales = np.array([self._scale_of(r) for r in regions], dtype=np.float64)
            dst_x = np.array([r.dst[0] for r in regions], dtype=np.float64)
            dst_y = np.array([r.dst[1] for r in regions], dtype=np.float64)
            src_x = np.array([r.src[0] for r in regions], dtype=np.float64)
            src_y = np.array([r.src[1] for r in regions], dtype=np.float64)
            sc = scales[reg_idx][:, None]
            mx = (dst_x[reg_idx][:, None] + PAD + (u * src_w - src_x[reg_idx][:, None]) * sc) / dst_w
            my = (dst_y[reg_idx][:, None] + PAD + (v * src_h - src_y[reg_idx][:, None]) * sc) / dst_h
            if not is_tw:
                tags = tuple((family, i) for i in range(len(regions)))
                return keep, np.stack((mx, my), axis=2), reg_idx, tags
            reg_arr = reg_idx.astype(np.int64)
        uniq_rows, tag_ids = np.unique(np.column_stack((reg_arr, tx, ty)), axis=0, return_inverse=True)
        tags = tuple((family, int(r), (int(cx), int(cy))) for r, cx, cy in uniq_rows.tolist())
        return keep, np.stack((mx, my), axis=2), tag_ids.astype(np.int32), tags

    def triangle_uvs(self, section, sub, triangle_index: int, raw_uvs) -> tuple[list, object]:
        """Atlas UVs for one triangle of a textured subsection (forza UVs
        transformed for anything else), plus a tag for vertex sharing; the
        tag is DROP for triangles to leave out."""
        if (id(sub), triangle_index) in self.dropped:
            return None, DROP
        m = self.submaterial(section, sub)
        uvs = triangle_uv(m, raw_uvs)
        if not is_atlas_kind(self.material(section, sub)):
            return uvs, None
        if m.kind == "swatch":
            key = ("swatch",) + self._convert_texel(m.family, *m.colour)
            return [self.solid_uv(key)] * len(uvs), key
        n = self.owners[(id(sub), triangle_index)]
        region = self.regions[m.family][n]
        mapped = [
            region.map(
                min(1.0, max(0.0, u)),
                min(1.0, max(0.0, v)),
                self.src_sizes[m.family],
                self._scale_of(region),
                self.size,
            )
            for u, v in uvs
        ]
        if isinstance(m, TileWrapped):
            # A vertex in triangles laid from two tiles has a UV in each.
            return mapped, (m.family, n, m.tile(raw_uvs))
        return mapped, (m.family, n)

    # -- rendering --
    def _raw_only_lights_mask(self, sw: int, sh: int, body, lods) -> np.ndarray | None:
        """(sh, sw) bool mask of LIGHTS_RAW region pixels not sampled by any emitting fm.LIGHTS sub."""
        raw_regs = self.regions.get(fm.LIGHTS_RAW, ()) if self.regions else ()
        if not raw_regs:
            return None
        from dsfforza.convert import lenses

        in_raw = np.zeros((sh, sw), dtype=bool)
        for reg in raw_regs:
            in_raw[max(0, reg.src[1]) : min(sh, reg.src[3]), max(0, reg.src[0]) : min(sw, reg.src[2])] = True
        used_emit = np.zeros((sh, sw), dtype=bool)
        native_subs = self.native_lens_subs
        for section in body:
            for sub in section.subsections:
                if sub.lod not in lods or id(sub) in native_subs:
                    continue
                m = self.submaterial(section, sub)
                if m.kind != "textured" or m.family != fm.LIGHTS:
                    continue
                ix, iy, _, _ = lenses._sub_texels(m, section.vertices_for(sub), sub.triangles(), sw, sh)
                used_emit[iy.clip(0, sh - 1), ix.clip(0, sw - 1)] = True
        return in_raw & ~used_emit

    def _accum_native_lens_view(
        self,
        *,
        front: bool,
        sw: int,
        sh: int,
        im1: np.ndarray,
        raw_img: np.ndarray,
        acc: np.ndarray,
        cnt: np.ndarray,
    ) -> None:
        """Pull-sample the orthographic opaque lamp view at every native FORZA_LensMultiply
        texel and accumulate the GPU post-lens RGBA (behind * filter) into (acc, cnt)."""
        from dsfforza.convert import _geom, lenses

        vd = self._lamp_view(front=front, grid=True, with_depth=True)
        if vd is None:
            return
        (rows, cols), hit, (x0, y0), step, depth_opaque = vd
        H, W = hit.shape
        bg_row = np.full((H, W), -1, dtype=np.int64)
        bg_col = np.full((H, W), -1, dtype=np.int64)
        bg_row[hit] = rows
        bg_col[hit] = cols
        pwl_lut = _pwl_lin_lut()
        housing = np.array(lenses.HOUSING, dtype=np.float64)
        for spec_idx, (p_list, u_list) in self._group_optics_tris(self.native_lens_tris, front=front).items():
            P = np.array(p_list, dtype=np.float64)
            U = np.array(u_list, dtype=np.float64)
            ix, iy, bary, at = _geom.texels_many(U * (sw, sh))
            if not len(ix):
                continue
            owner = np.repeat(np.arange(len(P)), np.diff(at))
            ok = (ix >= 0) & (ix < sw) & (iy >= 0) & (iy < sh)
            ix, iy, bary, owner = ix[ok], iy[ok], bary[ok], owner[ok]
            pos = np.einsum("ij,ijk->ik", bary, P[owner])
            gx = np.floor((pos[:, 0] - x0) / step).astype(np.int64)
            gy = np.floor((pos[:, 1] - y0) / step).astype(np.int64)
            in_grid = (gx >= 0) & (gx < W) & (gy >= 0) & (gy < H)
            bg = np.broadcast_to(housing, (len(ix), 4)).copy()
            if in_grid.any():
                ig_gx, ig_gy = gx[in_grid], gy[in_grid]
                ig_hit = hit[ig_gy, ig_gx] & (pos[in_grid, 2] > depth_opaque[ig_gy, ig_gx] - 1e-4)
                if ig_hit.any():
                    idx_hit = np.flatnonzero(in_grid)[ig_hit]
                    bg[idx_hit] = im1[bg_row[ig_gy[ig_hit], ig_gx[ig_hit]], bg_col[ig_gy[ig_hit], ig_gx[ig_hit]]]
            spec = self.optics_mul_specs[spec_idx]
            flt = np.clip(pwl_lut[raw_img[iy, ix, :3]] * np.asarray(spec.scale) + np.asarray(spec.bias), 0.0, 1.0)
            out_px = np.empty_like(bg)
            out_px[:, :3] = bg[:, :3] * np.sqrt(flt)
            out_px[:, 3] = bg[:, 3] * flt.max(axis=-1)
            np.add.at(acc, (iy, ix), out_px)
            np.add.at(cnt, (iy, ix), 1.0)

    def _red_lamp_curve_native(self, sw: int, sh: int, src, regions):
        """Post-lens red lamp curve when native GPU optics are active: pull-sample the
        orthographic opaque backing onto every native FORZA_LensMultiply lens texel
        (LIGHTS_RAW-only pixels) through its decoded linear filter F (rgb * sqrt(F),
        alpha * max(F)), then scan the deduplicated union of fm.LIGHTS and fm.LIGHTS_RAW
        regions while skipping unprojected LIGHTS_RAW-only padding texels."""
        body = getattr(self, "_plan_body", None)
        lods = getattr(self, "_plan_lods", None)
        if not body or not lods:
            return None
        raw_only = self._raw_only_lights_mask(sw, sh, body, lods)
        if raw_only is None or not raw_only.any():
            return None
        im1 = np.frombuffer(bytes(src), np.uint8).reshape(sh, sw, 4)
        im_est = im1.astype(np.float64).copy()
        projected = np.zeros((sh, sw), dtype=bool)
        if fm.LIGHTS_RAW in self.families and self.native_lens_tris:
            raw_img = np.frombuffer(bytes(self.atlases.get(fm.LIGHTS_RAW)[2]), np.uint8).reshape(sh, sw, 4)
            acc = np.zeros((sh, sw, 4), dtype=np.float64)
            cnt = np.zeros((sh, sw), dtype=np.float64)
            for front in (False, True):
                self._accum_native_lens_view(front=front, sw=sw, sh=sh, im1=im1, raw_img=raw_img, acc=acc, cnt=cnt)
            proj = raw_only & (cnt > 0)
            if proj.any():
                im_est[proj] = acc[proj] / cnt[proj, None]
                projected = proj
        extra_regs = [
            reg for fam, regs in self.regions.items() if fam == fm.LIGHTS_RAW or fm.is_lights_rear(fam) for reg in regs
        ]
        boxes = _merge_region_boxes([reg.src for reg in (*regions, *extra_regs)])
        in_reg = np.zeros((sh, sw), dtype=bool)
        for x0, y0, x1, y1 in boxes:
            in_reg[max(0, y0) : min(sh, y1), max(0, x0) : min(sw, x1)] = True
        in_reg &= ~(raw_only & ~projected)
        area = int(in_reg.sum())
        if area <= 0:
            return []
        step = max(1, int((area / RED_CURVE_SAMPLES) ** 0.5))
        px = im_est[::step, ::step][in_reg[::step, ::step]]
        if not len(px):
            return []
        r, g, b, a = px[:, 0], px[:, 1], px[:, 2], px[:, 3]
        is_red = (r > 1.6 * g) & (r > 1.6 * b)
        if not is_red.any():
            return []
        sc = (a[is_red] / 255.0) * (0.6 + 0.4 * np.maximum(np.maximum(r[is_red], g[is_red]), b[is_red]) / 255.0)
        return sc.tolist()

    def _red_lamp_curve(self):
        """This car's red lamp curve (red_lamp_curve) from the red texels inside its
        lights regions; None until the regions are known."""
        if getattr(self, "_red_curve_done", False):
            return self._red_curve
        regions = self.regions.get(fm.LIGHTS) if self.regions else None
        if not regions or self.atlases is None:
            return None
        sw, sh, src = self.atlases.get(fm.LIGHTS)
        scores = self._red_lamp_curve_native(sw, sh, src, regions) if self.native_optics else None
        if scores is None:
            area = sum((r.src[2] - r.src[0]) * (r.src[3] - r.src[1]) for r in regions)
            step = max(1, int((area / RED_CURVE_SAMPLES) ** 0.5))
            scores = []
            for reg in regions:
                for y in range(reg.src[1], min(sh, reg.src[3]), step):
                    for x in range(reg.src[0], min(sw, reg.src[2]), step):
                        o = (y * sw + x) * 4
                        r, g, b, a = src[o], src[o + 1], src[o + 2], src[o + 3]
                        if lamp_hue(r, g, b) == "red":
                            scores.append(lamp_score(r, g, b, a))
        self._red_curve, self._red_curve_done = red_lamp_curve(scores), True
        return self._red_curve

    def visible_red(self) -> list[int]:
        """Brightest channel of the red Lights-atlas texels a camera straight behind the car
        sees (orthographic, z-buffered over the Lights-atlas triangles of the finest planned
        LOD, one sample per VISIBLE_STEP; Forza's rear is +z). Hidden bulbs, reflectors and
        inner lenses don't count. Clear lamp-cover glass is drawn transparent, so it doesn't
        hide anything here either."""
        px = self._visible_lamp_texels(front=False)
        if px is None:
            return []
        r, g, b = px[:, 0], px[:, 1], px[:, 2]
        red = (r > 1.6 * g) & (r > 1.6 * b)  # lamp_hue "red"
        return px[red, :3].max(1).tolist()

    def visible_white(self) -> list[int]:
        """Brightest channel of the white (lamp_hue) Lights-atlas texels a camera straight
        ahead of the car sees: as visible_red, from the front (Forza -z), over the
        triangles in the front half of the car only."""
        px = self._visible_lamp_texels(front=True)
        if px is None:
            return []
        r, g, b = px[:, 0], px[:, 1], px[:, 2]
        red = (r > 1.6 * g) & (r > 1.6 * b)
        amber = (r > 1.2 * b + 20) & (g > 0.35 * r) & (g > 1.2 * b)
        return px[~red & ~amber, :3].max(1).tolist()

    def _visible_lamp_texels(self, front: bool):
        """RGBA (n, 4) of the Lights-atlas texels an orthographic camera straight behind
        (front: ahead of) the car sees, one per VISIBLE_STEP; None without lamps.
        With native FORZA_LensMultiply, attenuates covered samples by sqrt(F) so
        visible_red / visible_white measure the post-lens brightness seen in game."""
        sw, sh, src = self.atlases.get(fm.LIGHTS)
        img = np.frombuffer(bytes(src), np.uint8).reshape(sh, sw, 4)
        if not self.native_lens_tris:
            seen = self._lamp_view(front)
            return None if seen is None else img[seen].astype(int)
        view_d = self._lamp_view(front, grid=True, with_depth=True)
        if view_d is None:
            return None
        seen, hit = view_d[0], view_d[1]
        px = img[seen].astype(np.float64)
        got = self._native_lens_filter_grid(view_d, front=front, include_covers=False)
        if got is not None:
            grid_flt, covered = got
            cov = covered[hit]
            if cov.any():
                px[cov, :3] *= np.sqrt(np.clip(grid_flt[hit][cov], 0.0, 1.0))
        return np.clip(np.rint(px), 0, 255).astype(int)

    def _lamp_view(self, front: bool, grid: bool = False, rear_half: bool = False, *, with_depth: bool = False):
        """(rows, columns) of the Lights-atlas texels _visible_lamp_texels sees, one per sample
        (grid: ((rows, columns), the (H, W) mask of the view's samples in their order, the
        view's origin x, y, its step)); with_depth also appends the (H, W) opaque z-buffer;
        None without lamps. Drawn once per view while the lamp triangles and the lenses left
        out are the same (plan() lays the atlas out up to four times, and each layout asks
        for the views again)."""
        if not self.lamp_tris or self.atlases is None:
            return None
        sw, sh, _ = self.atlases.get(fm.LIGHTS)
        key = (
            front,
            grid,
            rear_half,
            with_depth,
            id(self.lamp_tris),
            len(self.lamp_tris),
            frozenset(self.dropped_lenses),
            sw,
            sh,
        )
        views = getattr(self, "_lamp_views", None)
        if views is None or views[0] != key[4:]:
            views = self._lamp_views = (key[4:], {})
        if key[:4] not in views[1]:
            views[1][key[:4]] = self._draw_lamp_view(front, grid, rear_half, with_depth=with_depth)
        return views[1][key[:4]]

    def _draw_lamp_view(self, front: bool, grid: bool, rear_half: bool, *, with_depth: bool = False):
        """_lamp_view, drawn."""
        lod = min(t[0] for t in self.lamp_tris)
        tris = [t for t in self.lamp_tris if t[0] == lod]
        if rear_half:  # behind the car: the rear half's lamps only (the body hides the rest)
            # and, as from the front, not the lenses left out (the X6 M's flat red tail glass)
            tris = [t for t in tris if sum(p[2] for p in t[1]) > 0 and t[3] not in self.dropped_lenses]
            if not tris:
                return None
        if front:  # Forza's front is -z; the camera looks down +z, nearest = largest -z
            # Lenses left out (dropped_lenses) aren't drawn: kept in the view they hid the lamps
            # behind them, and the Venom GT's head lamps got no day glow under its lexan (#250).
            tris = [
                (t[0], [(x, y, -z) for x, y, z in t[1]], t[2])
                for t in tris
                if sum(p[2] for p in t[1]) < 0 and t[3] not in self.dropped_lenses
            ]
            if not tris:
                return None
        P = np.array([t[1] for t in tris], float)  # (n, 3, 3)
        U = np.array([t[2] for t in tris], float)  # (n, 3, 2)
        x0, y0 = P[..., 0].min(), P[..., 1].min()
        W = int((P[..., 0].max() - x0) / VISIBLE_STEP) + 2
        H = int((P[..., 1].max() - y0) / VISIBLE_STEP) + 2
        if W * H > 4_000_000:
            return None
        depth, uv = _zbuffer(P, U, x0, y0, W, H)
        hit = np.isfinite(depth)
        sw, sh, _ = self.atlases.get(fm.LIGHTS)
        u = (uv[hit, 0].clip(0, 1) * sw).astype(int).clip(0, sw - 1)
        v = (uv[hit, 1].clip(0, 1) * sh).astype(int).clip(0, sh - 1)
        if not grid:
            return (v, u)
        if with_depth:
            return ((v, u), hit, (x0, y0), VISIBLE_STEP, depth)
        return ((v, u), hit, (x0, y0), VISIBLE_STEP)

    def _group_optics_tris(self, tris: list, *, front: bool) -> dict[int, tuple[list, list]]:
        if not tris:
            return {}
        lod = min(t[0] for t in tris)
        by_spec: dict[int, tuple[list, list]] = {}
        for t_lod, pts, uvs, spec_idx, _sid in tris:
            if t_lod != lod:
                continue
            mz = (pts[0][2] + pts[1][2] + pts[2][2]) / 3.0
            if front:
                if mz >= 0:
                    continue
                pts = [(x, y, -z) for x, y, z in pts]
            elif mz <= 0:
                continue
            p_list, u_list = by_spec.setdefault(spec_idx, ([], []))
            p_list.append(pts)
            u_list.append(uvs)
        return by_spec

    def _native_lens_filter_grid(
        self, view_with_depth, *, front: bool, include_covers: bool = False
    ) -> tuple[np.ndarray, np.ndarray] | None:
        """Linear RGB transmission (H, W, 3) and boolean covered mask (H, W) of native
        FORZA_LensMultiply (and optionally FORZA_LampCover straight-on (1 - a)^2) triangles
        sitting in front of the opaque lamp view on the same orthographic grid."""
        if self.atlases is None:
            return None
        mul_by_spec = (
            self._group_optics_tris(self.native_lens_tris, front=front)
            if self.native_lens_tris and fm.LIGHTS_RAW in self.families
            else {}
        )
        cov_by_spec = self._group_optics_tris(self.native_cover_tris, front=front) if include_covers else {}
        if not mul_by_spec and not cov_by_spec:
            return None
        _, hit, (x0, y0), _step, depth_opaque = view_with_depth
        H, W = hit.shape
        raw_img = None
        if fm.LIGHTS_RAW in self.families:
            sw, sh, raw_src = self.atlases.get(fm.LIGHTS_RAW)
            raw_img = np.frombuffer(bytes(raw_src), np.uint8).reshape(sh, sw, 4)
        pwl_lut = _pwl_lin_lut()
        grid_flt = np.ones((H, W, 3), dtype=np.float64)
        covered = np.zeros((H, W), dtype=bool)
        grid_flat = grid_flt.reshape(H * W, 3)
        cov_flat = covered.reshape(H * W)
        hit_flat = hit.reshape(H * W)
        depth_flat = depth_opaque.reshape(H * W)
        # Match GPU backface culling (rs_cullmode = 2, D3DCULL_CW): rear (+z) front-facing
        # triangles have positive 2D area; front (-z, z-negated) have negative 2D area.
        cull_sign = -1 if front else 1
        for spec_idx, (p_list, u_list) in mul_by_spec.items():
            samp, z_f, u_f, v_f = _zbuffer_fragments(
                np.array(p_list, dtype=np.float64),
                np.array(u_list, dtype=np.float64),
                x0,
                y0,
                W,
                H,
                cull_sign=cull_sign,
            )
            if not len(samp):
                continue
            in_front = hit_flat[samp] & (z_f > depth_flat[samp] - 1e-4)
            if not in_front.any():
                continue
            s_ok = samp[in_front]
            lu = (u_f[in_front].clip(0, 1) * sw).astype(int).clip(0, sw - 1)
            lv = (v_f[in_front].clip(0, 1) * sh).astype(int).clip(0, sh - 1)
            px = raw_img[lv, lu, :3]
            spec = self.optics_mul_specs[spec_idx]
            flt = np.maximum(
                pwl_lut[px] * np.asarray(spec.scale, dtype=np.float64) + np.asarray(spec.bias, dtype=np.float64),
                0.0,
            )
            np.multiply.at(grid_flat, s_ok, flt)
            cov_flat[s_ok] = True
        for spec_idx, (p_list, u_list) in cov_by_spec.items():
            samp, z_f, u_f, v_f = _zbuffer_fragments(
                np.array(p_list, dtype=np.float64),
                np.array(u_list, dtype=np.float64),
                x0,
                y0,
                W,
                H,
                cull_sign=cull_sign,
            )
            if not len(samp):
                continue
            in_front = hit_flat[samp] & (z_f > depth_flat[samp] - 1e-4)
            if not in_front.any():
                continue
            s_ok = samp[in_front]
            spec = self.optics_cov_specs[spec_idx]
            fr_raw = spec.fresnel_scalar * spec.f0
            if spec.is_textured and raw_img is not None:
                lu = (u_f[in_front].clip(0, 1) * sw).astype(int).clip(0, sw - 1)
                lv = (v_f[in_front].clip(0, 1) * sh).astype(int).clip(0, sh - 1)
                tex_a = raw_img[lv, lu, 3].astype(np.float64) / 255.0
                a = np.minimum(np.maximum(np.maximum(tex_a, spec.glass_w) + fr_raw, 0.0), spec.max_opacity)
                trans = np.repeat(((1.0 - a) ** 2)[:, None], 3, axis=1)
            else:
                a = min(max(spec.glass_w + fr_raw, 0.0), spec.max_opacity)
                trans = np.full((len(s_ok), 3), (1.0 - a) ** 2, dtype=np.float64)
            np.multiply.at(grid_flat, s_ok, trans)
            cov_flat[s_ok] = True
        return (grid_flt, covered) if covered.any() else None

    @staticmethod
    def _cell_plane_z(
        tris_p: np.ndarray, owner: np.ndarray, pos: np.ndarray, cx: np.ndarray, cy: np.ndarray, step: float
    ) -> np.ndarray:
        """Evaluate each triangle's plane z at cell centre (cx, cy), clamped to its own z span,
        using the same non-degenerate projected-area criterion as _zbuffer (|area_grid| >= 1e-9)."""
        tri_n = np.cross(tris_p[:, 1] - tris_p[:, 0], tris_p[:, 2] - tris_p[:, 0])
        p0 = tris_p[owner, 0]
        no = tri_n[owner]
        flat = np.abs(no[:, 2]) >= 1e-9 * (step * step)
        z_cell = pos[:, 2].copy()
        if flat.any():
            zf = (
                p0[flat, 2]
                - (no[flat, 0] * (cx[flat] - p0[flat, 0]) + no[flat, 1] * (cy[flat] - p0[flat, 1])) / no[flat, 2]
            )
            z_cell[flat] = np.clip(
                zf, tris_p[:, :, 2].min(axis=1)[owner[flat]], tris_p[:, :, 2].max(axis=1)[owner[flat]]
            )
        return z_cell

    @staticmethod
    def _dilate_1px(mask: np.ndarray) -> np.ndarray:
        """Strict 8-connected 1-texel dilation of a 2D boolean mask."""
        pad = np.pad(mask, 1, mode="constant", constant_values=False)
        return (
            pad[:-2, :-2]
            | pad[:-2, 1:-1]
            | pad[:-2, 2:]
            | pad[1:-1, :-2]
            | pad[1:-1, 1:-1]
            | pad[1:-1, 2:]
            | pad[2:, :-2]
            | pad[2:, 1:-1]
            | pad[2:, 2:]
        )

    def _pull_filter_to_texels(
        self,
        view_with_depth,
        grid_flt: np.ndarray,
        covered: np.ndarray,
        *,
        front: bool,
        family: str | None = None,
    ) -> np.ndarray | None:
        """Pull-sample orthographic (grid_flt, covered) onto 100% of every opaque backing lamp
        triangle's UV texels (optionally restricted to `family`, while sharing the full-car
        depth buffer `view_with_depth`)."""
        from dsfforza.convert import _geom

        _, hit, (x0, y0), step, depth_opaque = view_with_depth
        H, W = hit.shape
        sw, sh, _ = self.atlases.get(fm.LIGHTS)
        lod = min(t[0] for t in self.lamp_tris)
        if front:
            tris = [
                ([(x, y, -z) for x, y, z in t[1]], t[2])
                for t in self.lamp_tris
                if t[0] == lod
                and sum(p[2] for p in t[1]) < 0
                and t[3] not in self.dropped_lenses
                and (family is None or (t[4] if len(t) >= 5 else fm.LIGHTS) == family)
            ]
        else:
            tris = [
                (t[1], t[2])
                for t in self.lamp_tris
                if t[0] == lod
                and sum(p[2] for p in t[1]) > 0
                and t[3] not in self.dropped_lenses
                and (family is None or (t[4] if len(t) >= 5 else fm.LIGHTS) == family)
            ]
        if not tris:
            return None
        P = np.array([t[0] for t in tris], dtype=np.float64)
        U = np.array([t[1] for t in tris], dtype=np.float64)
        ix, iy, bary, at = _geom.texels_many(U * (sw, sh))
        if not len(ix):
            return None
        owner = np.repeat(np.arange(len(P)), np.diff(at))
        ok = (ix >= 0) & (ix < sw) & (iy >= 0) & (iy < sh)
        ix, iy, bary, owner = ix[ok], iy[ok], bary[ok], owner[ok]
        pos = np.einsum("ij,ijk->ik", bary, P[owner])
        gx = np.floor((pos[:, 0] - x0) / step).astype(np.int64).clip(0, W - 1)
        gy = np.floor((pos[:, 1] - y0) / step).astype(np.int64).clip(0, H - 1)
        z_cell = self._cell_plane_z(P, owner, pos, x0 + (gx + 0.5) * step, y0 + (gy + 0.5) * step, step)
        vis = hit[gy, gx] & (z_cell >= depth_opaque[gy, gx] - 1e-4)
        acc = np.zeros((sh, sw, 3), dtype=np.float64)
        cnt = np.zeros((sh, sw), dtype=np.float64)
        has_cov = np.zeros((sh, sw), dtype=bool)
        if vis.any():
            np.add.at(acc, (iy[vis], ix[vis]), grid_flt[gy[vis], gx[vis]])
            np.add.at(cnt, (iy[vis], ix[vis]), 1.0)
            vc = vis & covered[gy, gx]
            has_cov[iy[vc], ix[vc]] = True
            if vc.any():
                tri_cov_sum = np.zeros((len(P), 3), dtype=np.float64)
                tri_cov_cnt = np.zeros(len(P), dtype=np.float64)
                np.add.at(tri_cov_sum, owner[vc], grid_flt[gy[vc], gx[vc]])
                np.add.at(tri_cov_cnt, owner[vc], 1.0)
                rim = ~vis & (tri_cov_cnt[owner] > 0) & self._dilate_1px(has_cov)[iy, ix]
                if rim.any():
                    rim_flt = tri_cov_sum[owner[rim]] / tri_cov_cnt[owner[rim], None]
                    np.add.at(acc, (iy[rim], ix[rim]), rim_flt)
                    np.add.at(cnt, (iy[rim], ix[rim]), 1.0)
                    has_cov[iy[rim], ix[rim]] = True
        out = np.full((sh, sw, 3), np.nan, dtype=np.float64)
        ok_f = has_cov & (cnt > 0)
        if not ok_f.any():
            return None
        out[ok_f] = acc[ok_f] / cnt[ok_f, None]
        return out

    def _rear_lens_filter_map(
        self,
        view_with_depth,
        *,
        front: bool = False,
        include_covers: bool = True,
        family: str | None = None,
    ) -> np.ndarray | None:
        """Per-texel (sh, sw, 3) mean linear RGB transmission of native FORZA_LensMultiply
        and FORZA_LampCover layers over all visible samples of any covered opaque LIGHTS
        texel (uncovered samples of a shared backing texel contribute 1.0); NaN if never covered."""
        got = self._native_lens_filter_grid(view_with_depth, front=front, include_covers=include_covers)
        if got is None:
            return None
        grid_flt, covered = got
        if self.lamp_tris:
            return self._pull_filter_to_texels(view_with_depth, grid_flt, covered, front=front, family=family)
        (rows, cols), hit, *_ = view_with_depth
        sw, sh, _ = self.atlases.get(fm.LIGHTS)
        cov_samples = covered[hit]
        if not cov_samples.any():
            return None
        f_all = grid_flt[hit]
        acc = np.zeros((sh, sw, 3), dtype=np.float64)
        cnt = np.zeros((sh, sw), dtype=np.float64)
        has_cov = np.zeros((sh, sw), dtype=bool)
        np.add.at(acc, (rows, cols), f_all)
        np.add.at(cnt, (rows, cols), 1.0)
        has_cov[rows[cov_samples], cols[cov_samples]] = True
        out = np.full((sh, sw, 3), np.nan, dtype=np.float64)
        ok = has_cov & (cnt > 0)
        out[ok] = acc[ok] / cnt[ok, None]
        return out

    def _native_mul_mask(self, family: str = fm.LIGHTS) -> np.ndarray | None:
        """(sh, sw) bool mask of opaque LIGHTS texels of `family` covered by a front or rear
        FORZA_LensMultiply lens: the GPU lens already darkens these texels, so red_lens_scale /
        white_lens_scale must not darken them a second time (kept per family so RGB coverage
        never crosses between fm.LIGHTS and split fm.LIGHTS_REAR[#N] rectangles)."""
        if not self.native_lens_tris or self.atlases is None:
            return None
        cache = getattr(self, "_mul_mask_kept", None)
        base_key = (len(self.lamp_tris), len(self.native_lens_tris), frozenset(self.dropped_lenses))
        if cache is None or cache[0] != base_key:
            cache = (base_key, {})
            self._mul_mask_kept = cache
        if family in cache[1]:
            return cache[1][family]
        sw, sh, _ = self.atlases.get(fm.LIGHTS)
        mask = np.zeros((sh, sw), dtype=bool)
        for front in (True, False):
            vd = self._lamp_view(front=front, grid=True, rear_half=not front, with_depth=True)
            if vd is None:
                continue
            fm_map = self._rear_lens_filter_map(vd, front=front, include_covers=False, family=family)
            if fm_map is not None:
                mask |= np.isfinite(fm_map[..., 0])
        out = mask if mask.any() else None
        cache[1][family] = out
        return out

    def _red_lens_scale(self):
        """This car's red lens darkening (red_lens_scale); None until planned."""
        if getattr(self, "_lens_scale_done", False):
            return self._lens_scale
        if self.atlases is None or not self.regions:
            return None
        self._lens_scale, self._lens_scale_done = red_lens_scale(self.visible_red()), True
        return self._lens_scale

    def _white_lens_scale(self):
        """This car's white lamp texel darkening (white_lens_scale); None until planned."""
        if getattr(self, "_white_scale_done", False):
            return self._white_scale
        if self.atlases is None or not self.regions:
            return None
        self._white_scale, self._white_scale_done = white_lens_scale(self.visible_white()), True
        return self._white_scale

    def _glow(self, family: str = fm.LIGHTS):
        """Glow alpha of the head lamps by day (lenses.day_glow of lamp_raw, ranked per lamp
        over the surface a camera straight ahead sees) and of the planned rear tail lamps a camera
        straight behind sees, a float array the size of the Lights atlas, NaN where the converted
        alpha stays; None when there is none, until planned, and under LIGHTS_ALPHA "raw".
        For fm.LIGHTS_REAR (conflicting rear red-emitting subsections split off fm.LIGHTS), returns
        only the split rear pre-lens glow so front day_glow never overwrites it."""
        if LIGHTS_ALPHA != "matched":
            return None
        if not getattr(self, "_glow_done", False):
            if self.atlases is None or not self.regions:
                return None
            front, rear = self._glow_parts()
            if front is None:
                self._lamp_glow = rear
            elif rear is None:
                self._lamp_glow = front
            else:
                self._lamp_glow = np.where(np.isfinite(front), front, rear)
            self._glow_done = True
        if fm.is_lights_rear(family):
            return getattr(self, "_rear_split_glows", {}).get(family)
        return self._lamp_glow

    def _native_lamp_inputs(self):
        """Return (uvs, dark, techs, fams, dsf_types, dsf_colours) from _native_lamp_tris
        if populated, else from rear_lamps + _rear_lamp_techniques, else None."""
        native = getattr(self, "_native_lamp_tris", None)
        if native is not None:
            return native
        if not self.rear_lamps:
            return None
        techs = getattr(self, "_rear_lamp_techniques", None)
        if not techs or len(techs) != len(self.rear_lamps[1]):
            return None
        uvs, _ids, dark = self.rear_lamps
        fams = getattr(self, "_rear_lamp_families", None)
        if not fams or len(fams) != len(techs):
            fams = [fm.LIGHTS] * len(techs)
        n = len(techs)
        return uvs, dark, techs, fams, [None] * n, [None] * n

    def _native_rear_lamp_glow(self, colour: np.ndarray) -> tuple[np.ndarray | None, dict[str, np.ndarray]]:
        """Derived pre-lens DSF backing glow alpha (0..255, NaN elsewhere) for opaque Forza
        lamp techniques when native Forza GPU lamp optics are active.

        Returns (rear_main, rear_splits) for fm.LIGHTS and each split fm.LIGHTS_REAR[#N] family.
        Reads the unmodified Forza Lights.xds shader mask (snapshotted before lenses.bake()
        modifies fm.LIGHTS in place) and converts Forza's confirmed-static shader glow
        (forza-lenses-re.md section 2, 7 & 11) into DSF's live per-entry linear lamp scale:
          - FH1 emitting techniques (tail, brake, indicator, reverse, sidelight, DRL, fog):
            (Colour_lin.r / DSF_scale) * (A_raw / 255)
          - FM4 emitting techniques (tail_light*, reverse_light*):
            (Colour_lin.r / DSF_scale) * PWLGammaToLinear(R_raw)
          - Non-emitting reflectors (FM4_NO_GLOW on rear planned lamps, lights_gls_noemit):
            0 when the car has an emitting lamp (emitting wins on shared texels)
          - Fallback lenses (detail_glass_*): left NaN so matched_lamp_alpha applies.
        rear_main masks out front head-lamp UV ownership (_front_lights_uv) so derived emitters
        never leak into front head lamps; conflicting emitting subsections live on dedicated
        fm.LIGHTS_REAR[#N] buckets so incompatible scales and front day_glow never collide."""
        from dsfforza.convert import _geom
        from dsfforza.convert import lamp_shaders as ls

        inputs = self._native_lamp_inputs()
        if inputs is None:
            return None, {}
        uvs, dark, techs, fams, dsf_types, dsf_colours = inputs
        sh, sw = colour.shape[:2]
        raw_bytes = getattr(self, "_raw_lights_rgba", None)
        mask_src = (
            np.frombuffer(raw_bytes, np.uint8).reshape(sh, sw, 4)
            if raw_bytes is not None and len(raw_bytes) == sh * sw * 4
            else colour
        )
        settings = ls.parse_lamp_settings(self.car_dir)
        is_fm4 = fm4_car(self.car_dir)
        pwl_lut = _pwl_lin_lut()
        ex, ey, _, at = _geom.texels_many(uvs * (sw, sh))
        scales = [
            ls.lamp_glow_scale(t, settings, dsf_type=dt, dsf_colour=dc)
            for t, dt, dc in zip(techs, dsf_types, dsf_colours)
        ]
        has_any_emit = any(sc is not None for sc in scales)
        front_uv = getattr(self, "_front_lights_uv", None)

        def build_for(target_fam: str, *, exclude_front: bool) -> np.ndarray | None:
            acc = np.zeros((sh, sw), dtype=np.float64)
            cnt = np.zeros((sh, sw), dtype=np.float64)
            noemit = np.zeros((sh, sw), dtype=bool)
            for n, sc in enumerate(scales):
                if fams[n] != target_fam:
                    continue
                ix, iy = ex[at[n] : at[n + 1]], ey[at[n] : at[n + 1]]
                ok = (ix >= 0) & (ix < sw) & (iy >= 0) & (iy < sh)
                ix, iy = ix[ok], iy[ok]
                if not len(ix):
                    continue
                if sc is not None:
                    mask = pwl_lut[mask_src[iy, ix, 0]] if is_fm4 else mask_src[iy, ix, 3].astype(np.float64) / 255.0
                    np.add.at(acc, (iy, ix), np.clip(sc * mask, 0.0, 1.0) * 255.0)
                    np.add.at(cnt, (iy, ix), 1.0)
                elif (dark[n] or techs[n].lower() == "lights_gls_noemit") and has_any_emit:
                    noemit[iy, ix] = True
            if exclude_front and front_uv is not None:
                cnt[front_uv] = 0.0
                noemit[front_uv] = False
            if not cnt.any() and not noemit.any():
                return None
            out = np.full((sh, sw), np.nan, dtype=np.float64)
            emit = cnt > 0
            out[emit] = acc[emit] / cnt[emit]
            out[noemit & ~emit] = 0.0
            return out

        rear_main = build_for(fm.LIGHTS, exclude_front=True)
        rear_splits: dict[str, np.ndarray] = {}
        for fam in sorted({f for f in fams if fm.is_lights_rear(f)}):
            g = build_for(fam, exclude_front=False)
            if g is not None:
                rear_splits[fam] = g
        return rear_main, rear_splits

    def _glow_parts(self):
        """_glow's head lamp glow by day and its derived/rear lamp glow. Kept for the next
        _glow while the Lights texels, the lamp glow map and the lamp triangles are the same;
        _layout drops them."""
        import hashlib

        from dsfforza.convert import lenses

        sw, sh, src = self.atlases.get(fm.LIGHTS)
        key = (
            hashlib.blake2b(src).digest(),
            id(self.lamp_raw),
            len(self.lamp_tris),
            frozenset(self.dropped_lenses),
            id(self.rear_lamps),
            id(getattr(self, "_native_lamp_tris", None)),
        )
        kept = getattr(self, "_glow_kept", None)
        if kept is not None and kept[0] == key:
            self._rear_split_glows = kept[3]
            return kept[1], kept[2]
        colour = np.frombuffer(bytes(src), np.uint8).reshape(sh, sw, 4)
        front = None
        if self.lamp_raw is not None:
            view = self._lamp_view(front=True, grid=True)
            front = None if view is None else lenses.day_glow(self.lamp_raw, view, colour)
        # The planned rear tail lamps seen from behind (#290, #391): where the front has no glow
        # of its own. With native GPU lamp optics, emitting backing bulbs carry Forza's own
        # pre-lens glow mask (forza-lenses-re.md section 2 & 11); legacy/fallback mode uses rear_lamp_glow.
        need_rear_view = bool(self.rear_lamps) or bool(self.native_lens_tris) or bool(self.native_cover_tris)
        view_d = self._lamp_view(front=False, grid=True, rear_half=True, with_depth=True) if need_rear_view else None
        rear = None
        rear_splits: dict[str, np.ndarray] = {}
        prelens_rear = False
        has_native_lamps = bool(getattr(self, "_native_lamp_tris", None)) or bool(
            self.rear_lamps and getattr(self, "_rear_lamp_techniques", None)
        )
        if self.native_optics and has_native_lamps:
            rear, rear_splits = self._native_rear_lamp_glow(colour)
            prelens_rear = rear is not None or bool(rear_splits)
        elif view_d is not None and self.rear_lamps:
            uvs, ids, dark = self.rear_lamps
            order = fm4_order(colour, uvs, dark) if fm4_car(self.car_dir) else None
            # No floor at the converted alpha (#290's "the ranking only raises"): that alpha is the
            # per-hue "matched" curves' rank, a fit onto vanilla's lamps, and the white curve on a
            # clear tail glass's white texels (the Ford Focus RS500's lights_gls_ tails: 79% of their
            # visible samples raised, alpha p95 150 to 251, #404).
            rear = lenses.rear_lamp_glow(colour, view_d[:4], uvs, ids, order=order)
        if view_d is not None and (self.native_lens_tris or self.native_cover_tris):
            # Native FORZA_LensMultiply * FORZA_LampCover multiply backing HDR emission by
            # F_mul * (1 - a_cover)^2 on the GPU. Post-lens target alpha (matched_lamp_alpha on
            # unranked reverse/indicator lamps, or legacy rear_lamp_glow) is divided by dense
            # GPU transmission; derived pre-lens Forza rear glow already accounts for the lens.
            flt_map = self._rear_lens_filter_map(view_d, include_covers=True, family=fm.LIGHTS)
            if flt_map is not None:
                cov = np.isfinite(flt_map[..., 0])
                front_uv = getattr(self, "_front_lights_uv", None)
                if front_uv is not None:
                    cov = cov & ~front_uv
                rf = colour[..., 0].astype(np.float64)
                gf = colour[..., 1].astype(np.float64)
                bf = colour[..., 2].astype(np.float64)
                is_red = (rf > 1.6 * gf) & (rf > 1.6 * bf)
                is_amber = ~is_red & (rf > 1.2 * bf + 20.0) & (gf > 0.35 * rf) & (gf > 1.2 * bf)
                f_red = flt_map[..., 0]
                f_amber = (flt_map[..., 0] + 0.229057 * flt_map[..., 1]) / 1.229057
                f_white = (flt_map[..., 0] + 0.957607 * flt_map[..., 1] + 0.760489 * flt_map[..., 2]) / 2.718096
                f_eff_unranked = np.where(is_red, f_red, np.where(is_amber, f_amber, f_white))
                if rear is None:
                    rear = np.full((sh, sw), np.nan, dtype=np.float64)
                else:
                    rear = rear.copy()
                if not prelens_rear:
                    ranked = cov & np.isfinite(rear) & (f_red > 0.0)
                    if ranked.any():
                        rear[ranked] = np.clip(rear[ranked] / f_red[ranked], 0.0, 255.0)
                unranked = cov & ~np.isfinite(rear) & (f_eff_unranked > 0.0)
                if unranked.any():
                    base_a = self._convert_lights_batch(
                        colour[unranked, 0].astype(np.int64),
                        colour[unranked, 1].astype(np.int64),
                        colour[unranked, 2].astype(np.int64),
                        colour[unranked, 3].astype(np.int64),
                    )[..., 3].astype(np.float64)
                    rear[unranked] = np.clip(base_a / f_eff_unranked[unranked], 0.0, 255.0)
        self._rear_split_glows = rear_splits
        self._glow_kept = (key, front, rear, rear_splits)
        return front, rear

    def _collect_rear_lamp_tris(self, sections, lamp_of) -> tuple | None:
        if not self.lamp_tris or self.atlases is None:
            return None
        lod = min(t[0] for t in self.lamp_tris)
        # By subsection: the plates and damage passes replace the section objects after plan().
        by_sub = {sub_id: m for (_, sub_id), m in self.resolved.items()}
        uvs, ids, dark, techs, fams = [], [], [], [], []
        for section in sections:
            for sub in section.subsections:
                m = by_sub.get(id(sub))
                if (
                    sub.lod != lod
                    or m is None
                    or (m.family != fm.LIGHTS and not fm.is_lights_rear(m.family))
                    or m.kind != "textured"
                ):
                    continue
                if (section.name, sub.material) in self.dropped_lenses:
                    continue
                pool = section.vertices_for(sub)
                for k, tri in enumerate(sub.triangles()):
                    lamp = lamp_of(sub, k)
                    if lamp is not None:
                        uvs.append(triangle_uv(m, [pool[i].uv0 for i in tri]))
                        ids.append(lamp)
                        dark.append(sub.material.lower().startswith(FM4_NO_GLOW))
                        techs.append(sub.material)
                        fams.append(m.family)
        if not ids:
            return None
        return np.array(uvs, float).reshape(-1, 3, 2), np.array(ids, int), np.array(dark, bool), techs, fams

    def rear_lamp_tris(self, sections, lamp_of) -> tuple | None:
        """(atlas UVs (n, 3, 2), lamp numbers (n,), whether Forza draws the triangle without a glow
        (n,): FM4_NO_GLOW techniques) of the Lights atlas triangles at the finest lamp LOD whose
        planned lamp is a rear red lamp: lamp_of(sub, k) gives triangle k of `sub`'s lamp number,
        None for none (lights.LampPlan.rear_tail_lamp). None without any."""
        got = self._collect_rear_lamp_tris(sections, lamp_of)
        return None if got is None else got[:3]

    def set_rear_lamp_tris(self, sections, lamp_of) -> bool:
        """Populate rear_lamps and their Forza technique names for planned rear tail/brake lamps."""
        got = self._collect_rear_lamp_tris(sections, lamp_of)
        if got is None:
            self.rear_lamps = None
            self._rear_lamp_techniques = None
            self._rear_lamp_families = None
            return False
        self.rear_lamps = got[:3]
        self._rear_lamp_techniques = got[3]
        self._rear_lamp_families = got[4]
        return True

    def _opaque_lights_subs(self, sections, by_sub: dict, lod: int):
        """Yield (section, sub, m) for finest-LOD opaque Lights / LIGHTS_REAR[#N] subsections."""
        for section in sections:
            for sub in section.subsections:
                m = by_sub.get(id(sub))
                if (
                    sub.lod == lod
                    and m is not None
                    and (m.family == fm.LIGHTS or fm.is_lights_rear(m.family))
                    and m.kind == "textured"
                    and id(sub) not in self.native_lens_subs
                    and (section.name, sub.material) not in self.dropped_lenses
                ):
                    yield section, sub, m

    def _collect_native_lamp_tris(self, sections, lamps) -> tuple | None:
        """Collect finest-LOD opaque Lights / LIGHTS_REAR[#N] triangles with their finalized
        DSF (type, colour) slot and Forza technique for derived Forza-to-DSF emission alpha."""
        from dsfforza.convert import lamp_shaders as ls

        if self.atlases is None:
            return None
        by_sub = {sub_id: m for (_, sub_id), m in self.resolved.items()}
        if self.lamp_tris:
            lod = min(t[0] for t in self.lamp_tris)
        else:
            lods = [
                sub.lod
                for section in sections
                for sub in section.subsections
                if (m := by_sub.get(id(sub))) is not None
                and (m.family == fm.LIGHTS or fm.is_lights_rear(m.family))
                and m.kind == "textured"
                and id(sub) not in self.native_lens_subs
            ]
            if not lods:
                return None
            lod = min(lods)
        slot_by_id = {lid: sl for _, lid, sl in lamps.slots if sl is not None}
        uvs, dark, techs, fams, dsf_types, dsf_colours = [], [], [], [], [], []
        for section, sub, m in self._opaque_lights_subs(sections, by_sub, lod):
            t_low = sub.material.lower()
            is_emit = t_low in ls.LAMP_GLOW_DEFAULTS
            is_noemit_gls = t_low == "lights_gls_noemit"
            is_fm4_dark = t_low.startswith(FM4_NO_GLOW)
            if not (is_emit or is_noemit_gls or is_fm4_dark):
                continue
            pool = section.vertices_for(sub)
            for k, tri in enumerate(sub.triangles()):
                rear_dark = is_fm4_dark and lamps.rear_tail_lamp(sub, k) is not None
                if not (is_emit or is_noemit_gls or rear_dark):
                    continue
                key = lamps.tri_lamp.get((id(sub), k))
                lamp = lamps.lamps.get(key) if key is not None else None
                slot = slot_by_id.get(lamp.light_id, lamp) if lamp is not None and lamp.light_id is not None else None
                uvs.append(triangle_uv(m, [pool[i].uv0 for i in tri]))
                dark.append(rear_dark or is_noemit_gls)
                techs.append(sub.material)
                fams.append(m.family)
                dsf_types.append(slot.type if slot is not None else None)
                dsf_colours.append(slot.colour if slot is not None else None)
        if not techs:
            return None
        return (
            np.array(uvs, dtype=np.float64).reshape(-1, 3, 2),
            np.array(dark, dtype=bool),
            techs,
            fams,
            dsf_types,
            dsf_colours,
        )

    def set_native_lamp_tris(self, sections, lamps) -> bool:
        """Populate finest-LOD native opaque Lights triangles across all Forza emitting and
        non-emitting lamp techniques from the finalized LampPlan."""
        got = self._collect_native_lamp_tris(sections, lamps)
        self._native_lamp_tris = got
        return got is not None

    def _collect_v4_cover_tris(self, sections, *, front: bool = False):
        """Collect finest-LOD rear (`front=False`) or front (`front=True`) textured
        `FORZA_LampCover` triangles: `(P, cov_spec_indices)` or None."""
        per_lod: dict[int, tuple[list, set[int]]] = {}
        for section in sections:
            for sub in section.subsections:
                sid = id(sub)
                dual = self.optics_cov_dual_end.get(sid)
                if dual is not None:
                    cov_idx = dual[0] if front else dual[1]
                else:
                    cov_idx = self.optics_cov_map.get(sid)
                if cov_idx is None:
                    continue
                spec = self.optics_cov_specs[cov_idx]
                if not spec.is_textured:
                    continue
                if dual is None and bool(spec.is_rear) == front:
                    continue
                pool = section.vertices_for(sub)
                if not pool:
                    continue
                bucket = per_lod.setdefault(sub.lod, ([], set()))
                for k, tri in enumerate(sub.triangles()):
                    if (sid, k) in self.dropped:
                        continue
                    pts = [pool[i].position for i in tri]
                    z_sum = pts[0][2] + pts[1][2] + pts[2][2]
                    if (z_sum >= 0.0) if front else (z_sum <= 0.0):
                        continue
                    bucket[0].append(pts)
                    bucket[1].add(cov_idx)
        non_empty = {lod: v for lod, v in per_lod.items() if v[0]}
        if not non_empty:
            return None
        p_list, spec_idxs = non_empty[min(non_empty)]
        return np.asarray(p_list, dtype=np.float64), frozenset(spec_idxs)

    @staticmethod
    def _lamp_slot_by_lb(lamps) -> dict[int, object]:
        slot_by_id = {lid: sl for _, lid, sl in getattr(lamps, "slots", ()) if sl is not None}
        lamps_dict = getattr(lamps, "lamps", None)
        if not isinstance(lamps_dict, dict):
            return {}
        return {
            int(lamp.light_id) + 1: slot_by_id.get(lamp.light_id, lamp)
            for lamp in lamps_dict.values()
            if getattr(lamp, "light_id", None) is not None
        }

    @staticmethod
    def _lamp_info_by_lb(lamps, *, front: bool) -> dict[int, tuple[str, str]]:
        """Map `light_byte -> (function, side)` for assigned lamps at `front`."""
        lamps_dict = getattr(lamps, "lamps", None)
        if not isinstance(lamps_dict, dict):
            return {}
        out: dict[int, tuple[str, str]] = {}
        for lamp in lamps_dict.values():
            lid = getattr(lamp, "light_id", None)
            if lid is None or bool(getattr(lamp, "front", False)) != front:
                continue
            out[int(lid) + 1] = (str(getattr(lamp, "function", "other")), str(getattr(lamp, "side", "C")))
        return out

    def plan_backing_specs(self, sections, lamps=None) -> tuple[list, list, dict, dict, dict]:
        """Resolve and deduplicate `BackingSpec`s for all opaque (`FORZA_LampBacking`) and
        translucent (`FORZA_LampGlass`) native lamp subsections from the finalized `LampPlan`."""
        from dsfforza.convert import lamp_shaders as ls

        self.optics_backing_specs = []
        self.optics_glass_specs = []
        self.optics_backing_map = {}
        self.optics_glass_map = {}
        self.optics_sub_lb_map = {}
        if not self.optics_backing_subs and not self.optics_glass_subs:
            return [], [], {}, {}, {}

        is_fm4 = fm4_car(self.car_dir)
        settings = ls.parse_lamp_settings(self.car_dir)
        all_techs = set(self.optics_backing_subs.values()) | set(self.optics_glass_subs.values())
        has_fh1_head = (not is_fm4) and bool(all_techs & ls.FH1_HEAD_EMITTER_TECHS)
        has_head_any = bool(all_techs & ls.HEAD_TECHS)
        lb_slot = self._lamp_slot_by_lb(lamps) if lamps is not None else {}
        by_sid = {id(sub): sub for section in sections for sub in section.subsections}
        head_lods = {
            by_sid[sid].lod
            for sub_dict in (self.optics_backing_subs, self.optics_glass_subs)
            for sid, tech in sub_dict.items()
            if sid in by_sid and tech in ls.HEAD_TECHS
        }

        bak_idx_by_spec: dict = {}
        gls_idx_by_spec: dict = {}

        def _add_spec(spec, *, is_glass: bool) -> int:
            if is_glass:
                idx = gls_idx_by_spec.setdefault(spec, len(self.optics_glass_specs))
                if idx == len(self.optics_glass_specs):
                    self.optics_glass_specs.append(spec)
                return idx
            idx = bak_idx_by_spec.setdefault(spec, len(self.optics_backing_specs))
            if idx == len(self.optics_backing_specs):
                self.optics_backing_specs.append(spec)
            return idx

        for is_glass, sub_dict in ((False, self.optics_backing_subs), (True, self.optics_glass_subs)):
            prefix = OPTICS_GLASS_PREFIX if is_glass else OPTICS_BACKING_PREFIX
            dest_map = self.optics_glass_map if is_glass else self.optics_backing_map
            for sid, tech in sub_dict.items():
                sub = by_sid.get(sid)
                if lamps is not None and sub is not None:
                    sub_lmap = (
                        lamps.emit_light_map(sub) if hasattr(lamps, "emit_light_map") else lamps.sub_light_map(sub)
                    )
                else:
                    sub_lmap = {}
                lbs = sorted(set(sub_lmap.values())) if sub_lmap else [0]
                if sub is not None and sub_lmap and len(sub_lmap) < len(sub.triangles()):
                    lbs = [0, *lbs]
                behind = bool(self.optics_glass_behind.get(sid, False)) if is_glass else False
                has_head = (sub.lod in head_lods) if sub is not None else has_head_any
                lb_to_idx: dict[int, int] = {}
                for lb in lbs:
                    slot = lb_slot.get(lb) if lb > 0 else None
                    spec = ls.backing_spec(
                        tech,
                        settings,
                        fm4=is_fm4,
                        dsf_type=getattr(slot, "type", None),
                        dsf_colour=getattr(slot, "colour", None),
                        has_head_tech=has_head,
                        has_fh1_head_emitter=has_fh1_head,
                        behind_lens=behind,
                    )
                    lb_to_idx[lb] = _add_spec(spec, is_glass=is_glass)
                unique_idxs = sorted(set(lb_to_idx.values()))
                dest_map[sid] = unique_idxs[0]
                if len(unique_idxs) > 1:
                    self.optics_sub_lb_map[sid] = {lb: f"{prefix}{idx}" for lb, idx in lb_to_idx.items()}

        return (
            self.optics_backing_specs,
            self.optics_glass_specs,
            self.optics_backing_map,
            self.optics_glass_map,
            self.optics_sub_lb_map,
        )

    def _backing_spec_for_tri(self, sid: int, lb: int):
        """Return resolved `BackingSpec` for triangle `(sid, lb)`, or None."""
        lb_map = self.optics_sub_lb_map.get(sid)
        if lb_map is not None:
            kind = lb_map.get(lb) or lb_map.get(0)
            if kind is None:
                return None
            if kind.startswith(OPTICS_BACKING_PREFIX):
                return self.optics_backing_specs[int(kind[len(OPTICS_BACKING_PREFIX) :])]
            if kind.startswith(OPTICS_GLASS_PREFIX):
                return self.optics_glass_specs[int(kind[len(OPTICS_GLASS_PREFIX) :])]
            return None
        if sid in self.optics_backing_map:
            return self.optics_backing_specs[self.optics_backing_map[sid]]
        if sid in self.optics_glass_map:
            return self.optics_glass_specs[self.optics_glass_map[sid]]
        return None

    @staticmethod
    def _assign_cover_channels(funcs: list[str], *, front: bool) -> dict[str, int]:
        """Assign emitting lamp functions behind one cover end to channels 0..3.

        Channel 0 (DXT5 A) supports two-state `col0_run/run_lvl0` and gets `tail` (rear) or
        `head` (front); channel 1 (R) gets `reverse`/`position`; channel 2 (G) gets `indicator`;
        channel 3 (B) gets any remaining function (`brake`, `brake_ind`, `fog`, etc.). When a
        rear end has 5 functions because one side uses `tail` (`0x18`) and the other `brake_ind`
        (`0x19`/`0x1A`, identical `inv_slot_scale` & `run_frac=0.2`), `brake_ind` shares channel
        0 via its per-side `slot_l`/`slot_r` uniform."""
        preferred = (
            {0: ("head",), 1: ("position",), 2: ("indicator",), 3: ("tail", "fog")}
            if front
            else {0: ("tail",), 1: ("reverse",), 2: ("indicator",), 3: ("brake", "brake_ind", "fog")}
        )
        out: dict[str, int] = {}
        used_ch: set[int] = set()
        for ch, names in preferred.items():
            for fn in names:
                if fn in funcs and fn not in out and ch not in used_ch:
                    out[fn] = ch
                    used_ch.add(ch)
                    break
        if not front and "brake_ind" in funcs and "brake_ind" not in out and "tail" in out and len(funcs) > 4:
            out["brake_ind"] = out["tail"]
        free_ch = [c for c in range(4) if c not in used_ch]
        for fn in funcs:
            if fn not in out:
                if not free_ch:
                    raise ValueError(
                        f"cover end ({'front' if front else 'rear'}) has > 4 incompatible functions: {funcs}"
                    )
                out[fn] = free_ch.pop(0)
        return out

    @staticmethod
    def _encode_cover_emit_v4_dds(ch_lin: np.ndarray, ew: int, eh: int) -> bytes | None:
        """Encode 4-channel linear backing masks `(4, eh, ew)` in `[0, 1]` into a linear DXT5 DDS
        (ch0->A, ch1->R, ch2->G, ch3->B), downsampling in linear space BEFORE `sqrt()`."""
        if float(ch_lin.max()) <= 1e-4:
            return None
        mips = max(1, int(math.log2(min(ew, eh))) - 1)
        levels: list[bytes] = []
        cur = ch_lin
        w, h = ew, eh
        for lvl in range(mips):
            enc = np.clip(np.rint(np.sqrt(np.clip(cur, 0.0, 1.0)) * 255.0), 0, 255).astype(np.uint8)
            rgba = np.empty((h, w, 4), dtype=np.uint8)
            rgba[..., 0] = enc[1]  # R = ch1
            rgba[..., 1] = enc[2]  # G = ch2
            rgba[..., 2] = enc[3]  # B = ch3
            rgba[..., 3] = enc[0]  # A = ch0 (independent DXT5 alpha block)
            levels.append(encode_dxt5(rgba.tobytes(), w, h))
            if lvl + 1 >= mips or w < 8 or h < 8:
                break
            cur = 0.25 * (cur[:, 0::2, 0::2] + cur[:, 0::2, 1::2] + cur[:, 1::2, 0::2] + cur[:, 1::2, 1::2])
            w //= 2
            h //= 2
        return dds_header(ew, eh, len(levels), template=None, fourcc=b"DXT5") + b"".join(levels)

    def _collect_v4_backing_end(self, sections, lamps, *, front: bool):
        """Collect finest-LOD backing triangles (both opaque `FORZA_LampBacking` and translucent
        `FORZA_LampGlass`) at `front`: returns `(groups, func_specs)` where each group is keyed by
        `(func, lb, spec, sw_col)` and non-emitting occluders carry `func=None`."""
        by_sub = {sub_id: m for (_, sub_id), m in self.resolved.items()}
        bak_subs = [
            (section, sub, by_sub[id(sub)])
            for section in sections
            for sub in section.subsections
            if id(sub) in by_sub
            and (id(sub) in self.optics_backing_subs or id(sub) in self.optics_glass_subs)
            and by_sub[id(sub)].kind in ("textured", "swatch")
        ]
        if not bak_subs:
            return None
        lamp_lod = min(sub.lod for _, sub, _ in bak_subs)
        lb_info = self._lamp_info_by_lb(lamps, front=front)
        groups: dict[tuple, tuple[list, list]] = {}
        active_funcs: dict[str, list[tuple[int, str, object, float]]] = {}
        for section, sub, m in bak_subs:
            if sub.lod != lamp_lod:
                continue
            pool = section.vertices_for(sub)
            if not pool:
                continue
            sid = id(sub)
            sw_col = m.colour if m.kind == "swatch" else None
            for k, tri in enumerate(sub.triangles()):
                pts = [pool[i].position for i in tri]
                z_sum = pts[0][2] + pts[1][2] + pts[2][2]
                if (z_sum >= 0.0) if front else (z_sum <= 0.0):
                    continue
                if front:
                    pts = [(p[0], p[1], -p[2]) for p in pts]
                lb = lamps.light_byte(sub, k) if lamps is not None else 0
                spec = self._backing_spec_for_tri(sid, lb) if lb > 0 else None
                is_emit = (
                    spec is not None
                    and spec.inv_slot_scale > 0.0
                    and (max(spec.glow_rgb_lin) > 0.0 or max(spec.glow_run_rgb_lin) > 0.0)
                    and lb in lb_info
                )
                if is_emit:
                    fn, side = lb_info[lb]
                    area = 0.5 * float(
                        np.linalg.norm(
                            np.cross(
                                np.asarray(pts[1]) - np.asarray(pts[0]),
                                np.asarray(pts[2]) - np.asarray(pts[0]),
                            )
                        )
                    )
                    active_funcs.setdefault(fn, []).append((lb, side, spec, area))
                    gkey = (fn, lb, spec, sw_col)
                else:
                    gkey = (None, 0, None, sw_col)
                uvs = (
                    [(0.0, 0.0), (0.0, 0.0), (0.0, 0.0)]
                    if sw_col is not None
                    else triangle_uv(m, [pool[i].uv0 for i in tri])
                )
                p_list, u_list = groups.setdefault(gkey, ([], []))
                p_list.append(pts)
                u_list.append(uvs)
        return (groups, active_funcs) if active_funcs else None

    @staticmethod
    def _resolve_v4_cover_channels(active_funcs: dict, func_to_ch: dict[str, int]):
        """Resolve per-channel L/R uniform VS slots, inverse scales, and Forza HDR colors."""
        from dsfforza.convert import lamp_shaders as ls

        by_ch: dict[int, list] = {}
        for fn, entries in active_funcs.items():
            by_ch.setdefault(func_to_ch[fn], []).extend(entries)
        slot_l = [0.0, 0.0, 0.0, 0.0]
        slot_r = [0.0, 0.0, 0.0, 0.0]
        inv_sc = [0.0, 0.0, 0.0, 0.0]
        ch_cols: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)] * 4
        ch_peak = [0.0, 0.0, 0.0, 0.0]
        col0_run = (0.0, 0.0, 0.0)
        run_lvl0 = 0.0
        for ch, entries in by_ch.items():
            area_l: dict[int, float] = {}
            area_r: dict[int, float] = {}
            best_spec = None
            best_peak = -1.0
            for lb, side, spec, area in entries:
                if side in ("L", "C"):
                    area_l[lb] = area_l.get(lb, 0.0) + area
                if side in ("R", "C"):
                    area_r[lb] = area_r.get(lb, 0.0) + area
                pk = max(*spec.glow_rgb_lin, *spec.glow_run_rgb_lin)
                if pk > best_peak:
                    best_peak = pk
                    best_spec = spec
            if area_l:
                slot_l[ch] = float(max(area_l, key=area_l.__getitem__))
            if area_r:
                slot_r[ch] = float(max(area_r, key=area_r.__getitem__))
            if best_spec is not None:
                inv_sc[ch] = best_spec.inv_slot_scale
                ch_cols[ch] = best_spec.glow_rgb_lin
                ch_peak[ch] = max(best_peak, 1e-6)
                if ch == 0 and best_spec.run_lvl > 0.0:
                    col0_run = best_spec.glow_run_rgb_lin
                    run_lvl0 = best_spec.run_lvl
        channels = ls.CoverEmitChannels(
            slot_l=tuple(slot_l),
            slot_r=tuple(slot_r),
            inv_scale=tuple(inv_sc),
            col0=ch_cols[0],
            col0_run=col0_run,
            run_lvl0=run_lvl0,
            col1=ch_cols[1],
            col2=ch_cols[2],
            col3=ch_cols[3],
        )
        return channels, ch_peak

    @staticmethod
    def _eval_v4_group_mask(
        spec, sw_col, ratio: float, u_f: np.ndarray, v_f: np.ndarray, raw_img: np.ndarray, pwl_lut: np.ndarray
    ) -> np.ndarray:
        if spec.mask_mode == 2:
            return np.full(len(u_f), ratio, dtype=np.float64)
        if sw_col is not None:
            if spec.mask_mode == 1:
                gsum = max(sum(spec.glow_rgb_lin), 1e-6)
                m0 = sum(float(pwl_lut[sw_col[i]]) * spec.glow_rgb_lin[i] for i in range(3)) / gsum
            else:
                m0 = sw_col[3] / 255.0
            return np.full(len(u_f), m0 * ratio, dtype=np.float64)
        sh, sw = raw_img.shape[:2]
        lu = (u_f.clip(0.0, 1.0) * sw).astype(np.int64).clip(0, sw - 1)
        lv = (v_f.clip(0.0, 1.0) * sh).astype(np.int64).clip(0, sh - 1)
        if spec.mask_mode == 1:
            rgb = pwl_lut[raw_img[lv, lu, :3]]
            g = np.asarray(spec.glow_rgb_lin, dtype=np.float64)
            return (rgb @ g) / max(float(g.sum()), 1e-6) * ratio
        return (raw_img[lv, lu, 3].astype(np.float64) / 255.0) * ratio

    def _build_end_cover_emit_v4(self, sections, lamps, *, front: bool, place=None) -> CoverEndEmit | None:
        """Build ONE unsplit 4-channel linear DXT5 cross-term emit map and uniform VS slot
        config (`CoverEmitChannels`) for one cover end (`front` or `rear`)."""
        cov = self._collect_v4_cover_tris(sections, front=front)
        if cov is None:
            return None
        p_cov, cov_specs = cov
        bak = self._collect_v4_backing_end(sections, lamps, front=front)
        if bak is None:
            return None
        groups, active_funcs = bak
        func_to_ch = self._assign_cover_channels(sorted(active_funcs), front=front)
        channels, ch_peak = self._resolve_v4_cover_channels(active_funcs, func_to_ch)

        x_min, x_max = float(p_cov[..., 0].min()), float(p_cov[..., 0].max())
        y_min, y_max = float(p_cov[..., 1].min()), float(p_cov[..., 1].max())
        dx, dy = max(x_max - x_min, VISIBLE_STEP), max(y_max - y_min, VISIBLE_STEP)
        ew = min(512, max(64, 1 << (max(1, math.ceil(dx / VISIBLE_STEP) + 4) - 1).bit_length()))
        eh = min(256, max(32, 1 << (max(1, math.ceil(dy / VISIBLE_STEP) + 4) - 1).bit_length()))
        step_x, step_y = dx / max(ew - 4, 1), dy / max(eh - 4, 1)
        x0, y0 = 0.5 * (x_min + x_max) - 0.5 * ew * step_x, 0.5 * (y_min + y_max) - 0.5 * eh * step_y
        x1, y1 = x0 + ew * step_x, y0 + eh * step_y

        sw, sh, raw_src = self.atlases.get(fm.LIGHTS_RAW)
        raw_img = np.frombuffer(bytes(raw_src), np.uint8).reshape(sh, sw, 4)
        pwl_lut, cull_sign = _pwl_lin_lut(), (-1 if front else 1)

        p_cov_use = p_cov.copy() if front else p_cov
        if front:
            p_cov_use[..., 2] = -p_cov_use[..., 2]
        cov_z = np.full(eh * ew, -np.inf, dtype=np.float64)
        cs, cz, _, _ = _zbuffer_fragments(
            p_cov_use,
            np.zeros((len(p_cov_use), 3, 2), dtype=np.float64),
            x0,
            y0,
            ew,
            eh,
            cull_sign=cull_sign,
            step_x=step_x,
            step_y=step_y,
        )
        if not len(cs):
            return None
        np.maximum.at(cov_z, cs, cz)

        bak_z, ch_buf = np.full(eh * ew, -np.inf, dtype=np.float64), np.zeros((4, eh * ew), dtype=np.float64)
        for (fn, _lb, spec, sw_col), (p_list, u_list) in groups.items():
            samp, z_f, u_f, v_f = _zbuffer_fragments(
                np.asarray(p_list, dtype=np.float64),
                np.asarray(u_list, dtype=np.float64),
                x0,
                y0,
                ew,
                eh,
                cull_sign=cull_sign,
                step_x=step_x,
                step_y=step_y,
            )
            if not len(samp):
                continue
            order = np.lexsort((z_f, samp))
            s_o = samp[order]
            last = np.ones(len(s_o), dtype=bool)
            last[:-1] = s_o[:-1] != s_o[1:]
            idx = order[last]
            better = z_f[idx] > bak_z[samp[idx]]
            if not better.any():
                continue
            win = idx[better]
            s_w = samp[win]
            bak_z[s_w], ch_buf[:, s_w] = z_f[win], 0.0
            if fn is None or spec is None:
                continue
            ch = func_to_ch[fn]
            ratio = min(1.0, max(*spec.glow_rgb_lin, *spec.glow_run_rgb_lin) / ch_peak[ch])
            ch_buf[ch, s_w] = np.clip(
                self._eval_v4_group_mask(spec, sw_col, ratio, u_f[win], v_f[win], raw_img, pwl_lut), 0.0, 1.0
            )

        ok = np.isfinite(cov_z) & np.isfinite(bak_z) & (cov_z >= bak_z - 1e-4)
        ch_buf[:, ~ok] = 0.0
        dds = self._encode_cover_emit_v4_dds(ch_buf.reshape(4, eh, ew), ew, eh)
        if dds is None:
            return None
        if place is not None:
            dx0, dy0, _ = place.point((x0, y0, 0.0))
            dx1, dy1, _ = place.point((x1, y1, 0.0))
        else:
            dx0, dy0, dx1, dy1 = -x0, y0, -x1, y1
        sx, sy = 1.0 / (dx1 - dx0), 1.0 / (dy1 - dy0)
        return CoverEndEmit(dds=dds, emit_uv=(sx, sy, -dx0 * sx, -dy0 * sy), channels=channels, cov_specs=cov_specs)

    def build_cover_emit_maps(self, sections, lamps, place=None) -> dict[str, CoverEndEmit] | None:
        """Build ONE 4-channel linear DXT5 cross-term emit map per cover end (`rear`, `front`)
        for unsplit v4 `FORZA_LampCover` MACOs (zero triangle slicing, zero cover MACO cloning)."""
        if (
            not self.optics_cov_map
            or self.atlases is None
            or fm.LIGHTS_RAW not in self.families
            or not any(s.is_textured for s in self.optics_cov_specs)
        ):
            return None
        out: dict[str, CoverEndEmit] = {}
        for end, front in (("rear", False), ("front", True)):
            built = self._build_end_cover_emit_v4(sections, lamps, front=front, place=place)
            if built is not None:
                out[end] = built
        return out or None

    def build_native_lamp_bundle(self, sections, lamps=None, place=None) -> NativeLampBundle | None:
        """Build deduplicated v4 `FORZA_LampBacking` / `FORZA_LampGlass` specs and unsplit
        per-end `FORZA_LampCover` 4-channel cross-term maps from the finalized `LampPlan`."""
        if not self.native_optics:
            return None
        b_specs, g_specs, b_map, g_map, sub_lb_map = self.plan_backing_specs(sections, lamps)
        cover_emits = self.build_cover_emit_maps(sections, lamps, place=place) if lamps is not None else None
        if not b_specs and not g_specs and not cover_emits:
            return None
        return NativeLampBundle(
            backing_specs=list(b_specs),
            glass_specs=list(g_specs),
            backing_map=dict(b_map),
            glass_map=dict(g_map),
            sub_lb_map={k: dict(v) for k, v in sub_lb_map.items()},
            cover_emits=cover_emits or {},
        )

    def head_filters(self, sections, lamp_of) -> dict[int, tuple[float, float, float]]:
        """{lamp number: the mean colour (linear RGB) of the lens filters its glow passes} for the
        planned front head lamps, over what a camera straight ahead sees of each (its glow alpha as
        the weight: each texel's light): lamp_of(sub, k) gives triangle k of `sub`'s lamp number,
        None for none (lights.LampPlan.front_head_lamp). A texel behind no lens passes white (1, 1, 1).
        A Forza lens multiplies every light behind it by its filter (research/forza-lenses-re.md
        section 2), so a lamp seen through a selective-yellow lens glows yellow."""
        tris = self.rear_lamp_tris(sections, lamp_of)
        view = self._lamp_view(front=True, grid=True, with_depth=bool(self.native_lens_tris))
        if tris is None or view is None:
            return {}
        uvs, ids, _ = tris
        rows, cols = view[0]
        from dsfforza.convert import _geom

        sw, sh, src = self.atlases.get(fm.LIGHTS)
        colour = np.frombuffer(bytes(src), np.uint8).reshape(sh, sw, 4)
        texel_lamp = np.full((sh, sw), -1)
        ex, ey, _, at = _geom.texels_many(uvs * (sw, sh))
        for n in range(len(ids)):
            ix, iy = ex[at[n] : at[n + 1]], ey[at[n] : at[n + 1]]
            ok = (ix >= 0) & (ix < sw) & (iy >= 0) & (iy < sh)
            texel_lamp[iy[ok], ix[ok]] = ids[n]
        front, _ = self._glow_parts()
        lamp = texel_lamp[rows, cols]
        seen = lamp >= 0
        rows_s, cols_s, lamp_s = rows[seen], cols[seen], lamp[seen]
        alpha = front[rows_s, cols_s] if front is not None else np.full(len(rows_s), np.nan)
        unset = ~np.isfinite(alpha)
        if unset.any():  # texels with no day glow glow by their converted alpha
            alpha[unset] = [
                self._convert_texel(fm.LIGHTS, *map(int, colour[y, x]))[3] for y, x in zip(rows_s[unset], cols_s[unset])
            ]
        # Behind a native GPU FORZA_LensMultiply lens, the GPU already multiplies the emitted
        # bulb light by the lens filter (e.g. DOD_126_ViperGTSR_03's yellow lexan). Only
        # software-baked lenses (self.lens_filters) need UPVH b2 tinting so the backing bulb
        # isn't double-tinted.
        filt = np.ones((len(rows_s), 3))
        if self.lens_filters is not None:
            got = self.lens_filters[rows_s, cols_s]
            filt = np.where(np.isfinite(got), got, 1.0)
        out = {}
        for n in np.unique(lamp_s).tolist():
            sel = lamp_s == n
            w = alpha[sel]
            if w.sum() > 0:
                out[n] = tuple(float(c) for c in (filt[sel] * w[:, None]).sum(0) / w.sum())
        return out

    def _convert_lights_batch(self, r: np.ndarray, g: np.ndarray, b: np.ndarray, a: np.ndarray) -> np.ndarray:
        if LIGHTS_ALPHA == "raw":
            return np.stack((r, g, b, a), axis=-1).astype(np.uint8)
        rf, gf, bf = r.astype(np.float64), g.astype(np.float64), b.astype(np.float64)
        is_red = (rf > 1.6 * gf) & (rf > 1.6 * bf)
        is_amber = ~is_red & (rf > 1.2 * bf + 20.0) & (gf > 0.35 * rf) & (gf > 1.2 * bf)
        vmax = np.maximum(np.maximum(rf, gf), bf)
        score = (a.astype(np.float64) / 255.0) * (0.6 + 0.4 * vmax / 255.0)
        red_curve = self._red_lamp_curve()
        r_xs, r_ys = red_curve if red_curve else LAMP_CURVES["red"]
        a_xs, a_ys = LAMP_CURVES["amber"]
        w_xs, w_ys = LAMP_CURVES["white"]
        alpha = np.where(
            is_red,
            np.interp(score, r_xs, r_ys),
            np.where(is_amber, np.interp(score, a_xs, a_ys), np.interp(score, w_xs, w_ys)),
        )
        alpha_u8 = (alpha + 0.5).astype(np.int64)
        if self.native_optics:
            rgb_u8 = _derived_lamp_rgb_batch(r, g, b)
            return np.concatenate((rgb_u8, alpha_u8[..., None].astype(np.uint8)), axis=-1)
        lens_scale = self._red_lens_scale()
        white_scale = self._white_lens_scale()
        red_nz = is_red & (vmax > 0.0)
        if red_nz.any():
            ls = lens_scale if lens_scale is not None else 1.0
            sv = vmax[red_nz]
            shared = np.minimum(sv, np.interp(sv, _LENS_X_RED, _LENS_Y_RED))
            kr = shared / sv * ls
            r[red_nz] = (rf[red_nz] * kr + 0.5).astype(np.int64)
            g[red_nz] = (gf[red_nz] * kr + 0.5).astype(np.int64)
            b[red_nz] = (bf[red_nz] * kr + 0.5).astype(np.int64)
        if white_scale is not None and white_scale < 1.0:
            is_white = ~is_red & ~is_amber
            if is_white.any():
                r[is_white] = (rf[is_white] * white_scale + 0.5).astype(np.int64)
                g[is_white] = (gf[is_white] * white_scale + 0.5).astype(np.int64)
                b[is_white] = (bf[is_white] * white_scale + 0.5).astype(np.int64)
        return np.stack((r, g, b, alpha_u8), axis=-1).astype(np.uint8)

    def _convert_texels_batch(self, family: str, rgba: np.ndarray) -> np.ndarray:
        """Vectorized exact equivalent of _convert_texel on an (..., 4) uint8/int array -> (..., 4) uint8."""
        if family == fm.WHEEL_BLUR:
            return rgba.astype(np.uint8, copy=True)
        if family == fm.LIGHTS_RAW:
            from dsfforza.convert import lamp_shaders

            out_raw = rgba.astype(np.uint8, copy=True)
            out_raw[..., :3] = lamp_shaders.PWL_TO_SRGB_LUT[out_raw[..., :3]]
            return out_raw
        r = rgba[..., 0].astype(np.int64, copy=True)
        g = rgba[..., 1].astype(np.int64, copy=True)
        b = rgba[..., 2].astype(np.int64, copy=True)
        a = rgba[..., 3].astype(np.int64, copy=True)
        base_fam = fm.base_family(family)
        floor = self.lift.get(base_fam)
        if floor:
            scale_f = (255 - floor) / 255.0
            r = (floor + r * scale_f).astype(np.int64)
            g = (floor + g * scale_f).astype(np.int64)
            b = (floor + b * scale_f).astype(np.int64)
        is_nodamage = base_fam == fm.NODAMAGE
        tone = self.tone.get(base_fam)
        if tone:
            pt = is_nodamage & (a < PAINT_THROUGH_ALPHA) & (np.minimum(np.minimum(r, g), b) > PAINT_THROUGH_MIN_RGB)
            k, sat = tone
            grey = (r + g + b) / 3.0
            nr = np.clip(((grey + (r - grey) * sat) * k).astype(np.int64), 0, 255)
            ng = np.clip(((grey + (g - grey) * sat) * k).astype(np.int64), 0, 255)
            nb = np.clip(((grey + (b - grey) * sat) * k).astype(np.int64), 0, 255)
            r, g, b = np.where(pt, r, nr), np.where(pt, g, ng), np.where(pt, b, nb)
        if family == fm.LIGHTS or fm.is_lights_rear(family):
            return self._convert_lights_batch(r, g, b, a)
        lum = (r + g + b) / 3.0
        out_a = np.clip(((lum - CHASSIS_ALPHA_LUM) * CHASSIS_ALPHA_GAIN).astype(np.int64), 0, 255)
        out = np.stack((r, g, b, out_a), axis=-1).astype(np.uint8)
        if is_nodamage:
            pt = (a < PAINT_THROUGH_ALPHA) & (np.minimum(np.minimum(r, g), b) > PAINT_THROUGH_MIN_RGB)
            if pt.any():
                out[pt] = self.plain
        return out

    def _convert_texel(self, family: str, r: int, g: int, b: int, a: int) -> tuple[int, int, int, int]:
        """Forza texel -> DSF conventions (alpha = specular / glow mask)."""
        if family == fm.WHEEL_BLUR:
            return r, g, b, a  # made in plan() (_wheel_blur_ramp)
        if family == fm.LIGHTS_RAW:
            from dsfforza.convert import lamp_shaders

            lut = lamp_shaders.PWL_TO_SRGB_LUT
            return int(lut[r]), int(lut[g]), int(lut[b]), a
        floor = self.lift.get(fm.base_family(family))
        if floor:
            r, g, b = (int(floor + c * (255 - floor) / 255) for c in (r, g, b))
        tone = self.tone.get(fm.base_family(family))
        if tone and not _paint_through(family, r, g, b, a):
            k, sat = tone
            grey = (r + g + b) / 3
            r, g, b = (max(0, min(255, int((grey + (c - grey) * sat) * k))) for c in (r, g, b))
        if family == fm.LIGHTS or fm.is_lights_rear(family):
            if LIGHTS_ALPHA == "raw":  # analysis only: Forza's alpha as is
                return r, g, b, a
            if self.native_optics:
                dr, dg, db = derived_lamp_rgb(r, g, b)
                _, _, _, alpha = matched_lamp_texel(r, g, b, a, self._red_lamp_curve(), None, None)
                return dr, dg, db, alpha
            return matched_lamp_texel(
                r, g, b, a, self._red_lamp_curve(), self._red_lens_scale(), self._white_lens_scale()
            )
        if _paint_through(family, r, g, b, a):
            return self.plain  # paint-through body texel
        lum = (r + g + b) / 3
        return r, g, b, max(0, min(255, int((lum - CHASSIS_ALPHA_LUM) * CHASSIS_ALPHA_GAIN)))

    def render(self) -> bytearray:
        """The atlas as RGBA8 (plain paint colour where nothing is placed). Each
        region texel is the box average of the source texels under it, converted
        (_convert_texel); the sums come from a summed-area table and each distinct
        average is converted once."""
        width, height = self.size
        inside = all(
            r.dst[0] >= 0 and r.dst[1] >= 0 and r.dst[0] + r.size[0] <= width and r.dst[1] + r.size[1] <= height
            for family in self.families
            for r in self.regions[family]
        ) and all(
            x >= 0 and y >= 0 and x + SOLID_CELL <= width and y + SOLID_CELL <= height for x, y in self.solids.values()
        )
        if not inside:  # a region past the atlas edge: the texel loop (it wraps into the next row)
            return self._render_texels()
        import hashlib

        out = np.empty((height, width, 4), dtype=np.uint8)
        out[:, :] = self.plain
        # The converted blocks of the last render, by region, kept while the region and its
        # source texels are the same.
        kept = getattr(self, "_render_kept", None) or {}
        self._render_kept = {}
        for family in self.families:
            sw, sh, src = self.atlases.get(family)
            if not self.regions[family]:
                continue
            texels_in = np.frombuffer(src, dtype=np.uint8).reshape(sh, sw, 4)
            digest = hashlib.blake2b(src).digest()
            converted: dict[int, tuple] = {}  # packed RGBA average -> texel
            for n_region, r in enumerate(self.regions[family]):
                if r.size[0] <= 0 or r.size[1] <= 0:
                    continue
                s = self._scale_of(r)
                cut = self.cutout_colour is not None and (family, n_region) in self.alpha_only
                key = (family, n_region, r.src, r.dst, r.size, s, cut, digest)
                if key in kept:
                    block, top, left, shape, (y0, y1, x0, x1), n, cut_mask = kept[key]
                    self._render_kept[key] = kept[key]
                    block = block.copy()
                else:
                    block, top, left, shape, (y0, y1, x0, x1), n, cut_mask = self._render_block(
                        family, r, s, texels_in, converted
                    )
                    self._render_kept[key] = (block.copy(), top, left, shape, (y0, y1, x0, x1), n, cut_mask)
                if family == fm.LIGHTS or fm.is_lights_rear(family):
                    self._apply_lights_overrides(block, top, left, shape, y0, y1, x0, x1, n, texels_in, family=family)
                if cut:
                    block[cut_mask] = self.cutout_colour
                out[r.dst[1] : r.dst[1] + r.size[1], r.dst[0] : r.dst[0] + r.size[0]] = block
        for key, (x0, y0) in self.solids.items():
            out[y0 : y0 + SOLID_CELL, x0 : x0 + SOLID_CELL] = self.solid_colours[key]
        return bytearray(out.tobytes())

    def _apply_lights_overrides(
        self, block, top, left, shape, y0, y1, x0, x1, n, texels_in, *, family: str = fm.LIGHTS
    ) -> None:
        """Overlay Lights-atlas per-texel overrides onto one packed block:
        1) backing texels covered by native FORZA_LensMultiply keep un-darkened Forza RGB
           so red_lens_scale / white_lens_scale do not double-darken under the GPU filter;
        2) _glow(family) front/rear glow alphas replace the default matched alpha."""
        window = (slice(top, top + shape[0] - 1), slice(left, left + shape[1] - 1))
        mul_mask = self._native_mul_mask(family)
        if mul_mask is not None:
            m = mul_mask[window]
            if m.any():
                from dsfforza.convert import lamp_shaders as ls

                raw = ls.PWL_TO_SRGB_LUT[texels_in[window][..., :3]].astype(np.float64)
                msums = np.zeros(shape[:2] + (4,), dtype=np.float64)
                msums[1:, 1:, :3] = np.where(m[..., None], raw, 0.0).cumsum(0).cumsum(1)
                msums[1:, 1:, 3] = m.astype(np.float64).cumsum(0).cumsum(1)
                mbox = msums[y1, x1] - msums[y0, x1] - msums[y1, x0] + msums[y0, x0]
                cov_n = mbox[:, :, 3]
                has = cov_n > 0.5
                if has.any():
                    keep_n = np.maximum(n[:, :, 0] - cov_n, 0.0)
                    rgb = (mbox[:, :, :3] + block[:, :, :3].astype(np.float64) * keep_n[:, :, None]) / n[:, :, 0:1]
                    block[:, :, :3][has] = np.clip(np.rint(rgb[has]), 0, 255).astype(np.uint8)
        glow = self._glow(family)
        if glow is not None:
            g = glow[window]
            lit = np.isfinite(g)
            if lit.any():
                keep = np.where(lit, 0.0, 1.0)
                sums = np.zeros(shape[:2] + (2,))
                sums[1:, 1:] = np.stack([np.where(lit, g, 0.0), keep], -1).cumsum(0).cumsum(1)
                box = sums[y1, x1] - sums[y0, x1] - sums[y1, x0] + sums[y0, x0]
                k = box[:, :, 1] < n[:, :, 0] - 1e-9
                a = (box[:, :, 0] + block[:, :, 3] * box[:, :, 1]) / n[:, :, 0]
                block[:, :, 3][k] = np.clip(np.rint(a[k]), 0, 255).astype(np.uint8)

    def _render_block(self, family: str, r: Region, s: float, texels_in: np.ndarray, converted: dict):
        """One region's texels for render(), converted (_convert_texel; `converted`: packed
        RGBA average -> texel, the family's so far) before the Lights glow and the cutout
        colour: (block, the window of source texels under it: top, left, the summed-area
        table's shape, the box bounds (y0, y1, x0, x1) in the window, the texels per box n,
        the boxes whose mean alpha is under 128)."""
        sh, sw = texels_in.shape[:2]
        inv_s = 1.0 / s
        fy0 = r.src[1] + (np.arange(r.size[1], dtype=np.float64) - PAD) / s
        y0 = np.clip(np.floor(fy0).astype(np.int64), 0, sh - 1)
        y1 = np.maximum(y0 + 1, np.minimum(sh, np.floor(fy0 + inv_s).astype(np.int64)))
        fx0 = r.src[0] + (np.arange(r.size[0], dtype=np.float64) - PAD) / s
        x0 = np.clip(np.floor(fx0).astype(np.int64), 0, sw - 1)
        x1 = np.maximum(x0 + 1, np.minimum(sw, np.floor(fx0 + inv_s).astype(np.int64)))
        top, left = int(y0.min()), int(x0.min())
        bot, right = int(y1.max()), int(x1.max())
        rh, rw = bot - top, right - left
        y0_rel, y1_rel = y0[:, None] - top, y1[:, None] - top
        x0_rel, x1_rel = x0[None, :] - left, x1[None, :] - left
        n = ((y1_rel - y0_rel) * (x1_rel - x0_rel))[:, :, None]
        if ((y1_rel - y0_rel) == 1).all() and ((x1_rel - x0_rel) == 1).all():
            mean = texels_in[y0[:, None], x0[None, :]].astype(np.int64)
            shape = (rh + 1, rw + 1, 4)
        else:
            # The summed-area table of the source texels under this region only:
            # the same integer box sums as a table of the whole atlas. Computed in-place in
            # int32 whenever the worst-case sum fits (<= 2^31 - 1, e.g. up to 2048x4096) so a
            # 2048x2048 _LOD0 atlas uses 64 MiB instead of three simultaneous 128 MiB int64 arrays.
            dtype = np.int32 if rh * rw * 255 <= 0x7FFF_FFFF else np.int64
            table = np.zeros((rh + 1, rw + 1, 4), dtype=dtype)
            inner = table[1:, 1:]
            inner[:] = texels_in[top:bot, left:right]
            np.cumsum(inner, axis=0, out=inner)
            np.cumsum(inner, axis=1, out=inner)
            acc = table[y1_rel, x1_rel] - table[y0_rel, x1_rel] - table[y1_rel, x0_rel] + table[y0_rel, x0_rel]
            mean = (acc // n).astype(np.int64, copy=False)
            shape = table.shape
        del converted
        block = self._convert_texels_batch(family, mean)
        return block, top, left, shape, (y0_rel, y1_rel, x0_rel, x1_rel), n, mean[:, :, 3] < 128

    def _render_texels(self) -> bytearray:
        """render() texel by texel (for layouts past the atlas edge)."""
        width, height = self.size
        out = bytearray(bytes(self.plain) * (width * height))
        for family in self.families:
            sw, sh, src = self.atlases.get(family)
            for n_region, r in enumerate(self.regions[family]):
                s = self._scale_of(r)
                cut = self.cutout_colour is not None and (family, n_region) in self.alpha_only
                for dy in range(r.size[1]):
                    y = r.dst[1] + dy
                    fy0 = r.src[1] + (dy - PAD) / s
                    y0 = max(0, min(sh - 1, int(math.floor(fy0))))
                    y1 = max(y0 + 1, min(sh, int(math.floor(fy0 + 1 / s))))
                    for dx in range(r.size[0]):
                        x = r.dst[0] + dx
                        fx0 = r.src[0] + (dx - PAD) / s
                        x0 = max(0, min(sw - 1, int(math.floor(fx0))))
                        x1 = max(x0 + 1, min(sw, int(math.floor(fx0 + 1 / s))))
                        acc = [0, 0, 0, 0]
                        for yy in range(y0, y1):
                            o = (yy * sw + x0) * 4
                            row = src[o : o + (x1 - x0) * 4]
                            for c in range(4):
                                acc[c] += sum(row[c::4])
                        n = (y1 - y0) * (x1 - x0)
                        texel = self._convert_texel(family, *(v // n for v in acc))
                        if (family == fm.LIGHTS or fm.is_lights_rear(family)) and self._glow(family) is not None:
                            g = self._glow(family)[y0:y1, x0:x1]
                            lit = np.isfinite(g)
                            keep = np.where(lit, 0.0, 1.0)
                            if lit.any():
                                a = (g[lit].sum() + texel[3] * keep.sum()) / n
                                texel = (*texel[:3], max(0, min(255, int(round(a)))))
                        if cut and acc[3] // n < 128:
                            texel = self.cutout_colour
                        o = (y * width + x) * 4
                        out[o : o + 4] = bytes(texel)
        for key, (x0, y0) in self.solids.items():
            colour = bytes(self.solid_colours[key])
            for y in range(y0, y0 + SOLID_CELL):
                o = (y * width + x0) * 4
                out[o : o + SOLID_CELL * 4] = colour * SOLID_CELL
        return out

    def dds(self, template: bytes | None = None) -> bytes:
        if getattr(self, "_dds_reuse", None) is None:
            self._dds_reuse = {}  # dds_file's blocks of the last encoding
        return dds_file(self.render(), *self.size, self.mips, template, self.fourcc, reuse=self._dds_reuse)

    def summary(self) -> str:
        parts = []
        for family in self.families:
            raised = [r.scale for n, r in enumerate(self.regions[family]) if r.scale > self.scale[family] + 1e-9]
            parts.append(
                f"{family}: {len(self.regions[family])} regions at {self.scale[family]:.3f}x"
                + (f" ({len(raised)} raised to {', '.join(f'{s:.3f}x' for s in raised)})" if raised else "")
            )
        if self.wheel_blur_tint is not None:
            parts.append("wheel blur tint " + "/".join(f"{c:.2f}" for c in self.wheel_blur_tint))
        paint = {t: k for t, k in self.wheel_paint.items() if k != 1.0}
        if paint:
            parts.append("rim PaintScale " + ", ".join(f"{t} {round(k, 3):g}" for t, k in sorted(paint.items())))
        return f"atlas {self.size[0]}x{self.size[1]}, " + ", ".join(parts) + f", {len(self.solids)} solid cells"


# --- DSF materials and textures in a DRSP ------------------------------------------


@dataclass
class Param:
    name: str
    value: bytes
    type: int


def parse_marp(data: bytes) -> Param:
    return Param(data[:32].split(b"\0", 1)[0].decode("latin-1"), data[32:48], struct.unpack_from("<I", data, 48)[0])


current = leaf_bytes


def material_info(stream, maco: Entry) -> dict:
    """{uid, path, textures (set of UIDs in type-9 params), params (names)}."""
    uid = current(stream, child(maco, "MAHE"))[:8]
    path = current(stream, child(maco, "MATX")).split(b"\0", 1)[0].decode("latin-1")
    textures, names = set(), set()
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag == "MARP":
                param = parse_marp(current(stream, p))
                names.add(param.name)
                if param.type == 9 and param.name == "g_texDiffuseMap":
                    textures.add(param.value[:8])
    return {"uid": uid, "path": path, "textures": textures, "params": names}


def material_kind(info: dict) -> str | None:
    """'chassis' or 'lights' for a host vehicle material, by its MATX name,
    else by the decal normal map only the lights material has."""
    path = info["path"].lower().replace("\\", "/").rsplit("/", 1)[-1]
    if "_lights" in path:
        return LIGHTS_MAT
    if "_chassis" in path:
        return CHASSIS
    if "g_texDecalNormalMap" in info["params"]:
        return LIGHTS_MAT
    return None


def retarget_material(stream, maco: Entry, textures: dict[bytes, bytes], new_uid: bytes | None = None) -> Entry:
    """Copy of a MACO whose g_texDiffuseMap UIDs are remapped through
    `textures` (old -> new) and, if given, whose own UID is `new_uid`."""
    e = copy.deepcopy(maco)
    mahe = child(e, "MAHE")
    if new_uid is not None:
        mahe.payload = new_uid + current(stream, mahe)[8:]
    for marc in e.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            data = current(stream, p)
            param = parse_marp(data)
            if param.type == 9 and param.value[:8] in textures:
                p.payload = data[:32] + textures[param.value[:8]] + data[40:]
    return e


def set_material_params(stream, maco: Entry, values: dict[str, float]) -> int:
    """Set, in place, the float parameters named in `values` in every pass (MARC) of a
    MACO that has them (type-1 MARPs; the other parameters and passes are left alone).
    Returns how many MARPs changed."""
    changed = 0
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            data = current(stream, p)
            param = parse_marp(data)
            if param.type == 1 and param.name in values:
                p.payload = data[:32] + struct.pack("<f", values[param.name]) + data[36:]
                changed += 1
    return changed


def material_params(stream, maco: Entry) -> dict[str, float]:
    """The float (type 1) parameters of a MACO's first pass that has each."""
    out: dict[str, float] = {}
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag == "MARP":
                param = parse_marp(current(stream, p))
                if param.type == 1:
                    out.setdefault(param.name, struct.unpack_from("<f", param.value)[0])
    return out


def gloss_uid(prefix: bytes, n: int) -> bytes:
    """UID of gloss material n: forza2dsf.Builder.new_uid's vanilla-looking layout (byte 1
    0x12, byte 7 0x2D with its top bit clear) on its own 4-byte prefix."""
    n += 1
    return bytes([(n << 4) & 0xFF, 0x12, n >> 4, prefix[0], prefix[1], prefix[2], prefix[3] & 0x7F, 0x2D])


def add_gloss(stream, drsp: Entry, lights: Entry, gloss: list, prefix: bytes, textures=None) -> dict[str, bytes]:
    """Add one copy of the Lights MACO `lights` per GlossMaterial to `drsp` (after its
    last TEXC/MACO), each with its parameters and a UID from `prefix` (gloss_uid);
    `textures` remaps their texture UIDs (retarget_material). Returns {kind: UID}."""
    kids = list(drsp.children)
    at = max([i for i, e in enumerate(kids) if e.tag in ("TEXC", "MACO")], default=-1) + 1
    out = {}
    for n, mat in enumerate(gloss):
        uid = gloss_uid(prefix, n)
        e = retarget_material(stream, lights, textures or {}, uid)
        set_material_params(stream, e, mat.params())
        kids.insert(at + n, e)
        out[f"{GLOSS_PREFIX}{n}"] = uid
    drsp.children = kids
    return out


def texture_entry(texc: Entry, dds: bytes, new_uid: bytes | None = None) -> Entry:
    """Copy of a TEXC holding `dds` (and `new_uid`, if given)."""
    e = copy.deepcopy(texc)
    child(e, "DXTC").payload = dds
    if new_uid is not None:
        child(e, "UIDC").payload = new_uid
    return e


@dataclass
class Installed:
    """What a converter needs after installing the atlas in one entry."""

    materials: dict[str, bytes]  # "chassis"/"lights"/"optics_*" -> material UID to use in SBBH
    texture: bytes  # TEXC UID the materials sample
    layout: dict[bytes, tuple[int, int]]  # material UID -> (vertex stride, MODL flag)
    mul_to_refl: dict[bytes, bytes] = field(default_factory=dict)  # FORZA_LensMultiply UID -> FORZA_LensReflect UID
    optics_order: dict[bytes, int] = field(
        default_factory=dict
    )  # custom optics UID -> -1(inner cover)/0(mul)/1(refl)/2(outer cover)


STRIDES = {CHASSIS: (28, 5), LIGHTS_MAT: (32, 5)}


def host_materials(stream, drsp: Entry, lod1: bool = False) -> dict[str, tuple[Entry, dict]]:
    """Chassis/Lights materials a DRSP defines, first of each kind. With `lod1`,
    only the exterior's *_LOD1 ones (a full entry may define both)."""
    found = {}
    for e in drsp.children:
        if e.tag == "MACO":
            info = material_info(stream, e)
            kind = material_kind(info)
            if lod1 and "_lod1" not in info["path"].lower():
                continue
            if kind and kind not in found:
                found[kind] = (e, info)
    return found


def _with_gloss(installed: Installed, gloss: dict[str, bytes]) -> Installed:
    installed.materials.update(gloss)
    installed.layout.update(dict.fromkeys(gloss.values(), STRIDES[LIGHTS_MAT]))
    return installed


def install_full(
    stream,
    drsp: Entry,
    dds: bytes,
    gloss: list | None = None,
    gloss_prefix: bytes = b"\x00\x00\x5a\x3c",
    blur: tuple[Entry, bytes] | None = None,
) -> Installed:
    """Install the atlas in a full (kind 0) entry's DRSP, in place.

    The host TEXC that the Chassis/Lights materials sample gets the new DDS;
    every UID stays (exterior/interior references and the paint overlay keep
    working). The entry's size grows by the difference in DDS size only.
    gloss:   GlossMaterials (Texturing.gloss_materials): copies of the Lights
             material, UIDs from `gloss_prefix` (add_gloss), kinds "gloss<n>".
    blur:    (shared SpokeDisc MACO, UID): its copy sampling the atlas, kind
             WHEEL_BLUR_MAT (blur_disc_material).
    """
    installed = _install_full(stream, drsp, dds, gloss, gloss_prefix)
    return _with_blur(stream, drsp, installed, blur)


def _with_blur(stream, drsp: Entry, installed: Installed, blur: tuple | None) -> Installed:
    if blur is not None:
        params = blur[2] if len(blur) > 2 else None
        uid = blur_disc_material(stream, drsp, blur[0], installed.texture, blur[1], params=params)
        installed.materials[WHEEL_BLUR_MAT] = uid
        installed.layout[uid] = WHEEL_BLUR_LAYOUT
    return installed


def _install_full(stream, drsp, dds, gloss, gloss_prefix) -> Installed:
    found = host_materials(stream, drsp)
    if set(found) != {CHASSIS, LIGHTS_MAT}:
        raise ValueError(f"host entry needs a Chassis and a Lights material, found {sorted(found)}")
    texcs = {payload(stream, child(e, "UIDC"))[:8]: e for e in drsp.children if e.tag == "TEXC"}
    host_tex = next(iter(found[CHASSIS][1]["textures"]))
    if host_tex not in texcs:
        raise ValueError(f"chassis texture {host_tex.hex()} not in this entry")
    if dds is not None:
        child(texcs[host_tex], "DXTC").payload = dds
    installed = Installed(
        {k: v[1]["uid"] for k, v in found.items()}, host_tex, {v[1]["uid"]: STRIDES[k] for k, v in found.items()}
    )
    return _with_gloss(installed, add_gloss(stream, drsp, found[LIGHTS_MAT][0], gloss or [], gloss_prefix))


def install_exterior(
    stream,
    drsp: Entry,
    full: Installed,
    fallback: list[Entry] | None = None,
    gloss: list | None = None,
    gloss_prefix: bytes = b"\x00\x00\x5a\xc3",
    blur: tuple[Entry, bytes] | None = None,
) -> Installed:
    """Use the clean exterior (kind 2) entry's own Chassis/Lights materials;
    they sample the full entry's TEXC by UID.

    Most vanilla vehicles define one or both of their exterior's _LOD1
    materials in the interior or the full entry instead (the Desanne and 370Z
    keep both in the exterior); the `fallback` DRSPs (interior, full) are
    searched for the missing *_LOD1 ones, which the exterior then uses by
    UID, as vanilla exteriors do. blur: as for install_full (the _LOD1 SpokeDisc)."""
    installed = _install_exterior(stream, drsp, full, fallback, gloss, gloss_prefix)
    return _with_blur(stream, drsp, installed, blur)


def _install_exterior(stream, drsp, full, fallback, gloss, gloss_prefix) -> Installed:
    found = host_materials(stream, drsp)
    for other in fallback or []:
        for kind, value in host_materials(stream, other, lod1=True).items():
            found.setdefault(kind, value)
    if set(found) != {CHASSIS, LIGHTS_MAT}:
        raise ValueError(f"exterior entry needs a Chassis and a Lights material, found {sorted(found)}")
    gloss_uids = add_gloss(stream, drsp, found[LIGHTS_MAT][0], gloss or [], gloss_prefix)
    installed = Installed(
        {k: v[1]["uid"] for k, v in found.items()},
        full.texture,
        {v[1]["uid"]: STRIDES[k] for k, v in found.items()},
    )
    return _with_gloss(installed, gloss_uids)


def host_texture(stream, drsp: Entry) -> bytes | None:
    """The DDS the host's Chassis material samples (its header, size and mip count)."""
    found = host_materials(stream, drsp)
    if CHASSIS not in found:
        return None
    tex = next(iter(found[CHASSIS][1]["textures"]))
    for e in drsp.children:
        if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == tex:
            return payload(stream, child(e, "DXTC"))
    return None


@dataclass
class CoverEndEmit:
    """Unsplit 4-channel cross-term emit map and VS slot config for one cover end (`rear` or `front`)."""

    dds: bytes
    emit_uv: tuple[float, float, float, float]
    channels: object  # lamp_shaders.CoverEmitChannels
    cov_specs: frozenset[int] = field(default_factory=frozenset)


@dataclass
class NativeLampBundle:
    """Finalized v4 native lamp specs (`FORZA_LampBacking`, `FORZA_LampGlass`) and unsplit
    per-end `FORZA_LampCover` 4-channel cross-term maps."""

    backing_specs: list = field(default_factory=list)
    glass_specs: list = field(default_factory=list)
    backing_map: dict[int, int] = field(default_factory=dict)
    glass_map: dict[int, int] = field(default_factory=dict)
    sub_lb_map: dict[int, dict[int, str]] = field(default_factory=dict)
    cover_emits: dict[str, CoverEndEmit] = field(default_factory=dict)


def _upsert_drsp_entry(drsp: Entry, stream, tag: str, id_tag: str, uid: bytes, entry: Entry) -> None:
    """Replace an existing `tag` child matching `uid` in `drsp`, or insert after the last `tag`."""
    kids = list(drsp.children)
    existing = next(
        (i for i, e in enumerate(kids) if e.tag == tag and current(stream, child(e, id_tag))[:8] == uid), None
    )
    if existing is not None:
        kids[existing] = entry
    else:
        at = max([i for i, e in enumerate(kids) if e.tag == tag], default=-1) + 1
        kids.insert(at, entry)
    drsp.children = kids


@dataclass
class Binding:
    """Texturing bound to one entry's materials: what add_geometry needs."""

    texturing: Texturing
    installed: Installed
    _dds_template: bytes | None = None
    _dds_finalized: bool = True
    _uid_seed: bytes = b"\x00\x00\x00\x00"
    _lights_template: Entry | None = None
    _glass_template: Entry | None = None
    _lod1: bool = False

    def sub_tri_materials(self, section, sub, material: bytes, lamps, ks=None) -> dict[bytes, list[int]] | None:
        """Per-triangle material routing for the rare subsections whose triangles map to >1
        material UID without slicing geometry: (a) dual-end `lights_glass` covers (3 cars) and
        (b) backing/glass subsections whose triangles span >1 DSF `(b3, b2)` `BackingSpec`."""
        sid = id(sub)
        dual = self.texturing.optics_cov_dual_end.get(sid)
        if dual is not None:
            f_uid = self.installed.materials.get(f"{OPTICS_COV_TEX_PREFIX}{dual[0]}")
            r_uid = self.installed.materials.get(f"{OPTICS_COV_TEX_PREFIX}{dual[1]}")
            if f_uid is not None and r_uid is not None and f_uid != r_uid:
                pool = section.vertices_for(sub)
                tris = sub.triangles()
                ks_iter = range(len(tris)) if ks is None else ks
                by_mat: dict[bytes, list[int]] = {}
                for k in ks_iter:
                    tri = tris[k]
                    cz = (pool[tri[0]].position[2] + pool[tri[1]].position[2] + pool[tri[2]].position[2]) / 3.0
                    by_mat.setdefault(r_uid if cz > 0.0 else f_uid, []).append(k)
                return by_mat
        lb_kinds = self.texturing.optics_sub_lb_map.get(sid)
        if lb_kinds is not None and lamps is not None:
            ks_iter = range(len(sub.triangles())) if ks is None else ks
            by_mat = {}
            for k in ks_iter:
                lb = lamps.light_byte(sub, k)
                kind = lb_kinds.get(lb) or lb_kinds.get(0)
                uid = self.installed.materials.get(kind, material) if kind is not None else material
                by_mat.setdefault(uid, []).append(k)
            return by_mat
        return None

    def material(self, section, sub, shared: dict[str, bytes | None]) -> bytes | None:
        """DSF material UID for a subsection; `shared` maps the roles paint,
        glass, trim, tyre (and skip -> None) to DSF's shared materials."""
        kind = self.texturing.material(section, sub)
        if kind in self.installed.materials:
            return self.installed.materials[kind]
        return shared.get(kind)

    @property
    def mul_to_refl(self) -> dict[bytes, bytes]:
        return self.installed.mul_to_refl

    @property
    def optics_order(self) -> dict[bytes, int]:
        return self.installed.optics_order

    def sub_uv_fn(self, section, sub):
        return self.texturing.sub_uv_fn(section, sub)

    def sub_uv_batch(self, section, sub, k_arr, raw_uv0):
        return self.texturing.sub_uv_batch(section, sub, k_arr, raw_uv0)

    def triangle_uvs(self, section, sub, triangle_index: int, raw_uvs):
        return self.texturing.triangle_uvs(section, sub, triangle_index, raw_uvs)

    def _write_dds(self, stream, vehc: Entry) -> tuple[bytes, bytes | None]:
        """Encode the atlas DDS and install it on `vehc`'s TEXC; returns (dds, host_template)."""
        drsp = child(child(vehc, "MDXN"), "DRSP")
        texc = next(
            e
            for e in drsp.children
            if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == self.installed.texture
        )
        dxtc = child(texc, "DXTC")
        host = self._dds_template if self._dds_template is not None else payload(stream, dxtc)
        dds = self.texturing.dds(template=host)
        dxtc.payload = dds
        self._dds_finalized = True
        self._last_dds = dds
        return dds, host

    def install_dds_bytes(self, stream, vehc: Entry, dds: bytes) -> None:
        """Install pre-encoded DDS bytes on `vehc`'s TEXC (retry cache)."""
        drsp = child(child(vehc, "MDXN"), "DRSP")
        texc = next(
            e
            for e in drsp.children
            if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == self.installed.texture
        )
        child(texc, "DXTC").payload = dds
        self._dds_finalized = True
        self._last_dds = dds

    def finalize_dds(self, stream, vehc: Entry, log=None) -> bool:
        """Encode and install the atlas DDS if prepare(defer_dds=True) deferred it."""
        if self._dds_finalized:
            return False
        dds, host = self._write_dds(stream, vehc)
        if log is not None:
            log(
                f"{self.texturing.summary()}; texture {self.installed.texture.hex()}, "
                f"DDS {len(dds):#x} bytes (host {len(host) if host else 0:#x})"
            )
        return True

    def release_encode_caches(self) -> None:
        """Drop DDS/render scratch caches on the shared Texturing after final encoding."""
        self.texturing.__dict__.pop("_dds_reuse", None)
        self.texturing.__dict__.pop("_render_kept", None)
        self.texturing.__dict__.pop("_plan_layout_state", None)
        self.texturing.__dict__.pop("_plan_body", None)
        self.texturing.__dict__.pop("_plan_lods", None)

    def set_rear_lamps(self, stream, vehc: Entry, sections, lamp_of, lamps=None) -> bool:
        """Populate rear tail-lamp rankings and (when native_optics is active and `lamps` is
        supplied) derived Forza-to-DSF emission alphas for all opaque Lights techniques, then
        install the atlas in `vehc` (this binding's full entry; the exterior entry draws the
        same texture). When prepare(defer_dds=True) deferred the initial encode, this performs
        the single DDS encode directly with the lamp glow already in place.
        False when the plan has neither rear tail lamps nor native emitting lamp triangles."""
        t = self.texturing
        has_rear = t.set_rear_lamp_tris(sections, lamp_of)
        has_native = t.set_native_lamp_tris(sections, lamps) if (t.native_optics and lamps is not None) else False
        if not has_rear and not has_native:
            return False
        t._glow_done = False
        self._write_dds(stream, vehc)
        return True

    def _install_backing_and_glass_macos(self, stream, vehc: Entry, data: NativeLampBundle) -> None:
        """Install deduplicated opaque `FORZA_LampBacking` and translucent `FORZA_LampGlass` MACOs."""
        from dsfforza.convert import lamp_shaders as ls

        drsp = child(child(vehc, "MDXN"), "DRSP")
        seed = self._uid_seed
        lod1 = self._lod1
        tag = "LOD1" if lod1 else "Full"
        if data.backing_specs and self._lights_template is not None:
            b_gpch = ls.UID_LAMP_BACKING_LOD1 if lod1 else ls.UID_LAMP_BACKING_FULL
            b_prefix = seed[:3] + bytes([seed[3] ^ (0xEA if lod1 else 0xE2)])
            for k, spec in enumerate(data.backing_specs):
                uid = gloss_uid(b_prefix, k)
                maco = ls.build_optics_maco(
                    stream,
                    self._lights_template,
                    uid,
                    f"{ls.MAT_PREFIX_BACKING}{tag}_{k}",
                    b_gpch,
                    ls.make_backing_marps(spec, self.installed.texture, lod1=lod1, translucent=False),
                    opaque=True,
                )
                _upsert_drsp_entry(drsp, stream, "MACO", "MAHE", uid, maco)
                self.installed.materials[f"{OPTICS_BACKING_PREFIX}{k}"] = uid
                self.installed.layout[uid] = (32, 5)
        if data.glass_specs and self._glass_template is not None:
            g_gpch = ls.UID_LAMP_GLASS_LOD1 if lod1 else ls.UID_LAMP_GLASS_FULL
            g_prefix = seed[:3] + bytes([seed[3] ^ (0xEB if lod1 else 0xE3)])
            for k, spec in enumerate(data.glass_specs):
                uid = gloss_uid(g_prefix, k)
                maco = ls.build_optics_maco(
                    stream,
                    self._glass_template,
                    uid,
                    f"{ls.MAT_PREFIX_LAMP_GLASS}{tag}_{k}",
                    g_gpch,
                    ls.make_lamp_glass_marps(spec, self.installed.texture, lod1=lod1),
                    opaque=False,
                )
                _upsert_drsp_entry(drsp, stream, "MACO", "MAHE", uid, maco)
                self.installed.materials[f"{OPTICS_GLASS_PREFIX}{k}"] = uid
                self.installed.layout[uid] = (32, 7)
                self.installed.optics_order[uid] = -2 if spec.behind_lens else 2

    def install_native_lamps_data(
        self,
        stream,
        full_vehc: Entry,
        exterior_vehc: Entry | None,
        ext_binding: Binding | None,
        data: NativeLampBundle | None,
    ) -> bool:
        """Install v4 `FORZA_LampBacking` + `FORZA_LampGlass` MACOs and patch unsplit per-end
        `FORZA_LampCover` MACOs in-place with their 4-channel `g_texCoverEmitMap` (zero cloning)."""
        if data is None:
            return False
        t = self.texturing
        t.optics_backing_specs = list(data.backing_specs)
        t.optics_glass_specs = list(data.glass_specs)
        t.optics_backing_map = dict(data.backing_map)
        t.optics_glass_map = dict(data.glass_map)
        t.optics_sub_lb_map = {k: dict(v) for k, v in data.sub_lb_map.items()}

        self._install_backing_and_glass_macos(stream, full_vehc, data)
        if exterior_vehc is not None and ext_binding is not None:
            ext_binding._install_backing_and_glass_macos(stream, exterior_vehc, data)

        if data.cover_emits:
            seed = self._uid_seed
            full_drsp = child(child(full_vehc, "MDXN"), "DRSP")
            host_texc = next(
                e
                for e in full_drsp.children
                if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == self.installed.texture
            )
            full_macos = {current(stream, child(e, "MAHE"))[:8]: e for e in full_drsp.children if e.tag == "MACO"}
            ext_drsp = child(child(exterior_vehc, "MDXN"), "DRSP") if exterior_vehc is not None else None
            ext_macos = (
                {current(stream, child(e, "MAHE"))[:8]: e for e in ext_drsp.children if e.tag == "MACO"}
                if ext_drsp is not None
                else {}
            )
            for end_idx, (_end, ce) in enumerate(sorted(data.cover_emits.items())):
                emit_uid = gloss_uid(seed[:3] + bytes([seed[3] ^ 0xE7]), end_idx)
                _upsert_drsp_entry(
                    full_drsp, stream, "TEXC", "UIDC", emit_uid, texture_entry(host_texc, ce.dds, emit_uid)
                )
                for k in sorted(ce.cov_specs):
                    key = f"{OPTICS_COV_TEX_PREFIX}{k}"
                    uid = self.installed.materials.get(key)
                    if uid is not None and uid in full_macos:
                        _patch_cover_emit_maco(stream, full_macos[uid], emit_uid, ce.emit_uv, ce.channels)
                    if ext_binding is not None:
                        ext_uid = ext_binding.installed.materials.get(key)
                        if ext_uid is not None and ext_uid in ext_macos:
                            _patch_cover_emit_maco(stream, ext_macos[ext_uid], emit_uid, ce.emit_uv, ce.channels)
        return True

    def install_native_lamps(
        self,
        stream,
        full_vehc: Entry,
        exterior_vehc: Entry | None,
        ext_binding: Binding | None,
        sections,
        lamps=None,
        place=None,
    ) -> NativeLampBundle | None:
        """Build and install v4 `FORZA_LampBacking`, `FORZA_LampGlass`, and unsplit `FORZA_LampCover`
        4-channel cross-term emit maps from the finalized `LampPlan`."""
        data = self.texturing.build_native_lamp_bundle(sections, lamps, place=place)
        if data is not None:
            self.install_native_lamps_data(stream, full_vehc, exterior_vehc, ext_binding, data)
        return data

    @property
    def paint_uv(self) -> tuple[float, float]:
        # The paint block of the shared paint texture, whatever the mode (the
        # atlas's plain cell was wrong: paint doesn't sample the vehicle texture).
        return PAINT_TEXEL_UV

    @property
    def layout(self) -> dict[bytes, tuple[int, int]]:
        return self.installed.layout


def _patch_cover_emit_maco(
    stream, maco: Entry, emit_uid: bytes, emit_uv: tuple[float, float, float, float], ch
) -> None:
    """Bind v4 4-channel `g_texCoverEmitMap`, `g_v4CoverEmitUv`, uniform VS slot constants, and
    per-channel Forza linear HDR colors in-place on every colour pass of unsplit `maco`."""
    vec4_updates = {
        "g_v4CoverEmitParams": (1.0, 0.0, 0.0, 0.0),
        "g_v4CoverEmitUv": emit_uv,
        "g_v4CoverSlotL": ch.slot_l,
        "g_v4CoverSlotR": ch.slot_r,
        "g_v4CoverInvScale": ch.inv_scale,
        "g_v4CoverCol0": (*ch.col0, 0.0),
        "g_v4CoverCol0Run": (*ch.col0_run, ch.run_lvl0),
        "g_v4CoverCol1": (*ch.col1, 0.0),
        "g_v4CoverCol2": (*ch.col2, 0.0),
        "g_v4CoverCol3": (*ch.col3, 0.0),
    }
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            data = current(stream, p)
            param = parse_marp(data)
            if param.type == 9 and param.name == "g_texCoverEmitMap":
                p.payload = data[:32] + emit_uid + data[40:]
            elif param.type == 3 and param.name in vec4_updates:
                p.payload = data[:32] + struct.pack("<4f", *(float(x) for x in vec4_updates[param.name])) + data[48:]


def _install_optics_macos(
    stream,
    drsp: Entry,
    installed: Installed,
    texturing: Texturing,
    seed: bytes,
    glass_template: Entry,
    *,
    lod1: bool,
) -> None:
    """Install local FORZA_LensMultiply, FORZA_LensReflect and FORZA_LampCover MACOs into `drsp`."""
    from dsfforza.convert import lamp_shaders

    mul_specs = texturing.optics_mul_specs
    cov_specs = texturing.optics_cov_specs
    if not mul_specs and not cov_specs:
        return
    kids = list(drsp.children)
    at = max([i for i, e in enumerate(kids) if e.tag in ("TEXC", "MACO")], default=-1) + 1
    xor = 0xD7 if lod1 else 0x7D
    prefix = seed[:3] + bytes([seed[3] ^ xor])
    uid_n = 0
    added: list[Entry] = []

    for k, spec in enumerate(mul_specs):
        mul_uid = gloss_uid(prefix, uid_n)
        uid_n += 1
        refl_uid = gloss_uid(prefix, uid_n)
        uid_n += 1
        mul_maco = lamp_shaders.build_optics_maco(
            stream,
            glass_template,
            mul_uid,
            f"{lamp_shaders.MAT_PREFIX_MUL}{k}",
            lamp_shaders.UID_LENS_MUL,
            lamp_shaders.make_mul_marps(spec, installed.texture),
        )
        refl_gpch = lamp_shaders.UID_LENS_REFL_LOD1 if lod1 else lamp_shaders.UID_LENS_REFL_FULL
        refl_maco = lamp_shaders.build_optics_maco(
            stream,
            glass_template,
            refl_uid,
            f"{lamp_shaders.MAT_PREFIX_REFL}{'LOD1' if lod1 else 'Full'}_{k}",
            refl_gpch,
            lamp_shaders.make_refl_marps(spec, lod1=lod1),
        )
        added.extend([mul_maco, refl_maco])
        installed.materials[f"{OPTICS_MUL_PREFIX}{k}"] = mul_uid
        installed.layout[mul_uid] = (32, 7)
        installed.layout[refl_uid] = (32, 7)
        installed.mul_to_refl[mul_uid] = refl_uid
        installed.optics_order[mul_uid] = 0
        installed.optics_order[refl_uid] = 1

    for k, spec in enumerate(cov_specs):
        cov_uid = gloss_uid(prefix, uid_n)
        uid_n += 1
        cov_gpch = lamp_shaders.UID_LAMP_COVER_LOD1 if lod1 else lamp_shaders.UID_LAMP_COVER_FULL
        cov_maco = lamp_shaders.build_optics_maco(
            stream,
            glass_template,
            cov_uid,
            f"{lamp_shaders.MAT_PREFIX_COVER}{'LOD1' if lod1 else 'Full'}_{k}",
            cov_gpch,
            lamp_shaders.make_cover_marps(spec, installed.texture, lod1=lod1),
        )
        added.append(cov_maco)
        key = f"{OPTICS_COV_TEX_PREFIX}{k}" if spec.is_textured else f"{OPTICS_COV_PLAIN_PREFIX}{k}"
        installed.materials[key] = cov_uid
        installed.layout[cov_uid] = (32, 7)
        installed.optics_order[cov_uid] = -1 if spec.behind_lens else 3

    kids[at:at] = added
    drsp.children = kids


def _find_lights_template(stream, drsp: Entry | None, fallback: list[Entry] | None = None) -> Entry | None:
    if drsp is None:
        return None
    found = host_materials(stream, drsp)
    for other in fallback or ():
        for kind, value in host_materials(stream, other, lod1=True).items():
            found.setdefault(kind, value)
    return found[LIGHTS_MAT][0] if LIGHTS_MAT in found else None


def _prepare_ext_binding(
    stream,
    exterior_vehc: Entry | None,
    interior_vehc: Entry | None,
    full_drsp: Entry,
    full: Installed,
    t: Texturing,
    seed: bytes,
    blur_ext,
    ext_glass_tpl: Entry | None,
    host: bytes | None,
    *,
    use_native_optics: bool,
    defer_dds: bool,
) -> Binding | None:
    if exterior_vehc is None:
        return None
    ext_drsp = child(child(exterior_vehc, "MDXN"), "DRSP")
    fallback = ([child(child(interior_vehc, "MDXN"), "DRSP")] if interior_vehc is not None else []) + [full_drsp]
    ext = install_exterior(
        stream,
        ext_drsp,
        full,
        fallback=fallback,
        gloss=t.gloss_materials,
        gloss_prefix=seed[:3] + bytes([seed[3] ^ 0xC3]),
        blur=blur_ext,
    )
    ext_lights_tpl = _find_lights_template(stream, ext_drsp, fallback)
    if use_native_optics:
        _install_optics_macos(stream, ext_drsp, ext, t, seed, ext_glass_tpl, lod1=True)
    return Binding(
        t,
        ext,
        _dds_template=host,
        _dds_finalized=not defer_dds,
        _uid_seed=seed,
        _lights_template=ext_lights_tpl,
        _glass_template=ext_glass_tpl,
        _lod1=True,
    )


def _atlas_dims(host: bytes | None, size: tuple[int, int] | None, mips: int | None) -> tuple[tuple[int, int], int]:
    if host is None:
        return size or DEFAULT_SIZE, mips or DEFAULT_MIPS
    height, width = struct.unpack_from("<II", host, 12)
    return size or (width, height), mips or struct.unpack_from("<I", host, 28)[0] or DEFAULT_MIPS


def prepare(
    stream,
    full_vehc: Entry,
    exterior_vehc: Entry | None,
    car_dir: Path,
    sections,
    lods,
    size: tuple[int, int] | None = None,
    mips: int | None = None,
    log=print,
    interior_vehc: Entry | None = None,
    wheels=None,
    uid_seed: bytes | None = None,
    blur_materials: dict | None = None,
    rotor_fits: dict | None = None,
    *,
    brake_rotors: bool | str = True,
    defer_dds: bool = False,
    retry_cache: dict | None = None,
    glass_materials: dict | None = None,
) -> tuple[Binding, Binding | None]:
    """Plan and encode the car's atlas and install it in a host vehicle's full
    entry (and its clean exterior entry). Call before rebuilding the DRSPs,
    and keep the entries' TEXC/MACO (forza2dsf.rebuild_drsp with
    keep_host_materials=True). Atlas size and mip count default to the host
    chassis texture's, leaving the entry size unchanged.
    wheels: (wheel sections, LODs), see Texturing.plan. blur_materials: the shared
    SpokeDisc MACOs (shared_macos(SPOKE_DISC_MATERIALS)); with them the wheel's blur disc
    samples Forza's spinning-wheel picture (Texturing.plan(wheel_blur=True)). rotor_fits:
    axle -> the wheel part's fit (Texturing.rotor_fits)."""
    full_drsp = child(child(full_vehc, "MDXN"), "DRSP")
    host = host_texture(stream, full_drsp)
    size, mips = _atlas_dims(host, size, mips)
    # The atlas's background and plain cell: the Desanne's neutral texel (paint
    # itself samples the shared paint texture, PAINT_TEXEL_UV).
    plain = DEFAULT_PLAIN
    blur_materials = blur_materials or {}
    glass_materials = glass_materials or {}
    use_blur = all(u in blur_materials for u in SPOKE_DISC_MATERIALS)
    use_native_optics = all(u in glass_materials for u in GLASS_TEMPLATES)
    tex_key = (
        (
            "tex_plan",
            tuple(sorted(lods)),
            tuple(sorted(wheels[1])) if wheels is not None else (),
            tuple(id(s) for s in wheels[0]) if wheels is not None else (),
            use_blur,
            use_native_optics,
            size,
            mips,
            tuple(sorted((rotor_fits or {}).items())),
            brake_rotors,
            tuple(id(s) for s in sections),
        )
        if retry_cache is not None
        else None
    )
    t = retry_cache.get(tex_key) if tex_key is not None else None
    if t is None:
        t = Texturing(
            Path(car_dir),
            size=size,
            mips=mips,
            plain=plain,
            rotor_fits=dict(rotor_fits or {}),
            brake_rotors=brake_rotors,
            native_optics=use_native_optics,
        )
        t.plan(sections, set(lods), wheels=wheels, wheel_blur=use_blur, retry_cache=retry_cache)
        if tex_key is not None:
            retry_cache[tex_key] = t
    if t.lens_report:
        log(
            "lenses baked over their lamps: "
            + ", ".join(
                f"{k} {v['texels']} texels ({v['behind']:.0%} with something behind)"
                for k, v in sorted(t.lens_report.items())
            )
        )
    if wheels is not None and fm.WHEEL not in t.families:
        log(f"no {fm.FAMILY_FILES[fm.WHEEL][0]} in {car_dir}: rims keep flat swatches")
    if defer_dds:
        dds = None
    else:
        dds_key = ("tex_dds", tex_key, host) if tex_key is not None else None
        dds = retry_cache.get(dds_key) if dds_key is not None else None
        if dds is None:
            dds = t.dds(template=host)
            if dds_key is not None:
                retry_cache[dds_key] = dds
    # The gloss materials' UIDs: the car's own (uid_seed, forza2dsf.Builder's), apart for each entry.
    seed = uid_seed or b"\x00\x00\x00\x00"
    blurred = fm.WHEEL_BLUR in t.families

    def blur(n: int, xor: int):
        source = blur_materials.get(SPOKE_DISC_MATERIALS[n])
        if not (blurred and source):
            return None
        uid = gloss_uid(seed[:3] + bytes([seed[3] ^ xor]), 0)
        return (source, uid, t.wheel_blur_params) if t.wheel_blur_params else (source, uid)

    full = install_full(
        stream,
        full_drsp,
        dds,
        gloss=t.gloss_materials,
        gloss_prefix=seed[:3] + bytes([seed[3] ^ 0x3C]),
        blur=blur(0, 0x5B),
    )
    if use_native_optics:
        _install_optics_macos(stream, full_drsp, full, t, seed, glass_materials[GLASS_TEMPLATES[0]], lod1=False)
    if t.gloss_materials:
        log(
            "gloss materials (Lights copies; intensity/power/reflection/fresnel power/bias): "
            + "; ".join(
                f"{n}: {m.intensity:g}/{m.power:g}/{m.reflection:g}/{m.fresnel_power:g}/{m.bias:g}"
                for n, m in enumerate(t.gloss_materials)
            )
            + " for "
            + ", ".join(f"{k} {v}" for k, v in sorted(t.gloss_report.items()))
        )
    full_lights_tpl = _find_lights_template(stream, full_drsp)
    full_glass_tpl = glass_materials.get(GLASS_TEMPLATES[0]) if use_native_optics else None
    ext_glass_tpl = glass_materials.get(GLASS_TEMPLATES[1]) if use_native_optics else None
    ext_binding = _prepare_ext_binding(
        stream,
        exterior_vehc,
        interior_vehc,
        full_drsp,
        full,
        t,
        seed,
        blur(1, 0xB5),
        ext_glass_tpl,
        host,
        use_native_optics=use_native_optics,
        defer_dds=defer_dds,
    )
    if not defer_dds:
        log(
            f"{t.summary()}; texture {full.texture.hex()}, DDS {len(dds):#x} bytes (host {len(host) if host else 0:#x})"
        )
    full_binding = Binding(
        t,
        full,
        _dds_template=host,
        _dds_finalized=not defer_dds,
        _uid_seed=seed,
        _lights_template=full_lights_tpl,
        _glass_template=full_glass_tpl,
        _lod1=False,
    )
    if use_native_optics and not defer_dds:
        full_binding.install_native_lamps(stream, full_vehc, exterior_vehc, ext_binding, sections, None)
    return full_binding, ext_binding


# --- textured preview ---------------------------------------------------------------

FLAT = {  # shared materials (forza2dsf constants), preview colours
    "001283358afd1027": (150, 24, 28),  # paint
    "001283369afd1027": (90, 110, 130),  # glass
    "0012833b12fe1027": (40, 40, 44),  # trim
    "00128337b2fd1027": (22, 22, 22),  # tyre
}


VIEWS = {"side": (2, 1, 0, 1, 1), "top": (0, 2, 1, -1, 1), "front": (0, 1, 2, 1, 1), "rear": (0, 1, 2, -1, -1)}


def preview(
    archive: Path,
    vehc_index: int,
    png: Path,
    mask: int | None = None,
    size: int = 400,
    views: tuple[str, ...] = ("side", "top", "front", "rear"),
) -> dict:
    """Render side, top, front and rear views of one VEHC with its local
    materials textured (nearest texel of the top mip; textures are looked up
    by UID across the whole archive) and shared materials flat-coloured."""
    from dsfforza.formats import vehicle_mesh as vm
    from dsfforza.formats.chnk import read_chunk

    _, mesh = vm.load(archive, vehc_index)
    textures, materials = {}, {}
    with archive.open("rb") as stream:
        root = read_chunk(stream, 0)
        wanted = {vehc_index} | {
            i
            for i in range(max(0, vehc_index - 2), min(len(root.entries), vehc_index + 3))
            if root.entries[i].tag == "VEHC"
        }
        for i in wanted:
            drsp = child(child(root.entries[i], "MDXN"), "DRSP")
            for e in drsp.children:
                if e.tag == "TEXC":
                    textures[payload(stream, child(e, "UIDC"))[:8]] = decode_dds(payload(stream, child(e, "DXTC")))
                elif e.tag == "MACO":
                    info = material_info(stream, e)
                    materials[info["uid"]] = info
    subs = vm.lod_submodels(mesh, mask) if mask is not None else mesh.submodels
    stats = {"textured_triangles": 0, "flat_triangles": 0, "missing_texture": 0}
    tris = []
    for sub in subs:
        info = materials.get(sub.material)
        tex = None
        if info and info["textures"]:
            tex = textures.get(next(iter(info["textures"])))
            if tex is None:
                stats["missing_texture"] += 1
        flat = FLAT.get(sub.material.hex(), (200, 0, 200))
        for vb, tri in vm.triangles(mesh, sub):
            uv_el = vb.element(8)
            pts = [vm.position(vb, i) for i in tri]
            uvs = [vb.read(uv_el, i)[:2] for i in tri] if tex else None
            tris.append((pts, uvs, tex, flat))
            stats["textured_triangles" if tex else "flat_triangles"] += 1
    _render(tris, png, size, [VIEWS[v] for v in views])
    return stats


def _render(tris, path: Path, size: int, views: list) -> None:
    from dsfforza.formats import vehicle_mesh as vm

    ortho_views = [(h, flip, v, d, sign) for h, v, d, sign, flip in views]

    def shader(item, ndl: float):
        shade = 0.35 + 0.65 * ndl
        _pts3, uvs, tex, flat = item
        if not tex:
            return bytes(min(255, int(c * shade)) for c in flat)
        tw, th, trgba = tex

        def pixel(w0: float, w1: float, w2: float) -> bytes:
            u = w0 * uvs[0][0] + w1 * uvs[1][0] + w2 * uvs[2][0]
            t = w0 * uvs[0][1] + w1 * uvs[1][1] + w2 * uvs[2][1]
            o = ((min(th - 1, max(0, int(t * th)))) * tw + min(tw - 1, max(0, int(u * tw)))) * 4
            return bytes(min(255, int(c * shade)) for c in trgba[o : o + 3])

        return pixel

    vm.render_orthographic(tris, ortho_views, path, size, shader)


# --- CLI ---------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("atlas", help="build a car's DSF chassis atlas")
    a.add_argument("car", type=Path)
    a.add_argument("--carbin")
    a.add_argument("--lods", default="1,2,3,4,5")
    a.add_argument("--size", default="512x512")
    a.add_argument("--mips", type=int, default=DEFAULT_MIPS)
    a.add_argument("--png", type=Path, help="RGB preview")
    a.add_argument("--dds", type=Path)
    p = sub.add_parser("preview", help="render a VEHC entry with its textures")
    p.add_argument("archive", type=Path)
    p.add_argument("vehc", type=int)
    p.add_argument("--lod", type=int, help="MODL mask (4, 8, 16, 1, 2, 64)")
    p.add_argument("--png", type=Path, required=True)
    p.add_argument("--size", type=int, default=400)
    p.add_argument("--views", default="side,top,front,rear")
    args = parser.parse_args(argv)

    if args.cmd == "atlas":
        from dsfforza.formats import carbin

        sections = carbin.parse((args.car / (args.carbin or f"{args.car.name}.carbin")).read_bytes())
        w, h = (int(x) for x in args.size.split("x"))
        t = Texturing(args.car, size=(w, h), mips=args.mips)
        t.plan(sections, {int(x) for x in args.lods.split(",")})
        print(t.summary())
        rgba = t.render()
        if args.png:
            from dsfforza.formats import xds

            opaque = bytearray(rgba)
            opaque[3::4] = b"\xff" * (w * h)
            xds.write_png(args.png, w, h, opaque)
        if args.dds:
            args.dds.write_bytes(dds_file(rgba, w, h, args.mips))
            print(f"wrote {args.dds} ({dds_size(w, h, args.mips):#x} bytes)")
    else:
        stats = preview(args.archive, args.vehc, args.png, args.lod, args.size, tuple(args.views.split(",")))
        print(stats)


if __name__ == "__main__":
    sys.exit(main())
