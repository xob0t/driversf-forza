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
from typing import NamedTuple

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
VISIBLE_STEP = 0.005  # metres per sample of orthographic lamp-depth grids


def fm4_car(car_dir) -> bool:
    """Whether the car comes from FM4 (its folder under out/cache/fm4)."""
    return "fm4" in (p.lower() for p in Path(car_dir).parts)


DEFAULT_PLAIN = (74, 72, 74, 15)
# TODO(fit, #796): fitted to vanilla chassis textures; replace
# clamp((lum - 45) * 0.55, 0, 255) with a derived linear specular mask for
# GPCH 133/159 (0.03 * tex.a) once Xbox c42 and tone-map exposure are logged.
CHASSIS_ALPHA_LUM, CHASSIS_ALPHA_GAIN = 45, 0.55
# nodamage texels this transparent and this bright are the paint-through body
# area (white, alpha 0): they get the plain texel, and no cockpit tone.
PAINT_THROUGH_ALPHA, PAINT_THROUGH_MIN_RGB = 16, 200


def _paint_through(family: str, r: int, g: int, b: int, a: int) -> bool:
    return fm.base_family(family) == fm.NODAMAGE and a < PAINT_THROUGH_ALPHA and min(r, g, b) > PAINT_THROUGH_MIN_RGB


# Lamp-cover techniques whose texels Forza draws (lights_glass: texel x GlassColor, alpha
# capped by GlassMaxOpacity). Plain `glass` samples no texture at all (shaders_v16.fxobj).
TEXTURED_COVERS = ("lights_glass",)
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


def is_atlas_kind(kind) -> bool:
    """Texturing.material kinds drawn through the atlas: the host Chassis and Lights
    materials, the gloss copies of the Lights one (GLOSS_PREFIX), the wheel sharp rims
    (WHEEL_RIM_PREFIX), the wheel's blur disc (WHEEL_BLUR_MAT), and textured native
    lamp-optics materials (OPTICS_MUL_PREFIX, OPTICS_COV_TEX_PREFIX,
    OPTICS_BACKING_PREFIX, OPTICS_GLASS_PREFIX)."""
    return kind in (CHASSIS, LIGHTS_MAT, WHEEL_BLUR_MAT) or (
        isinstance(kind, str)
        and kind.startswith(
            (
                GLOSS_PREFIX,
                WHEEL_RIM_PREFIX,
                OPTICS_MUL_PREFIX,
                OPTICS_COV_TEX_PREFIX,
                OPTICS_BACKING_PREFIX,
                OPTICS_GLASS_PREFIX,
            )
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
WHEEL_RIM_PREFIX = "wheel_rim"
SPOKE_DISC_MATERIALS = (bytes.fromhex("001262258aa7c428"), bytes.fromhex("10122b9e53b14e2a"))  # full, exterior
WHEEL_RIM_TEMPLATES = (bytes.fromhex("001251d20eeac228"), bytes.fromhex("10122b9d53b14e2a"))  # GLOBAL_Wheel_Blur(_LOD1)
SPOKE_DISC_TEXTURE = bytes.fromhex("0012622354a4c428")  # the vanilla disc picture they sample
WHEEL_BLUR_TEXELS = 128
WHEEL_BLUR_LAYOUT = (20, 7)  # stride, MODL flag (alpha-blended)
WHEEL_RIM_LAYOUT = (20, 7)  # stride, MODL flag (alpha-blended, z-write enabled)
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


@dataclass(frozen=True, order=True)
class WheelRimSpec:
    """Parameters for one FORZA_WheelRim(_Full/_LOD1) sharp-rim MACO (stride 20, s9.byte3=0 fade)."""

    intensity: float
    power: float
    reflection: float
    fresnel_power: float
    bias: float
    fresnel_min: float = LIGHTS_FRESNEL_MIN
    spec_alpha_mask: float = 0.0


def _fit_disc_fresnel_schlick(refl_mu: np.ndarray) -> tuple[float, float, float, float]:
    """Discrete solid-angle L2 fit of FORZA_WheelBlur's Schlick/chrome/linear Fresnel
    ``A * max(F_min, (1 - mu)^p_F + bias)`` to ``refl_mu`` over ``_BLUR_MU``.
    Returns ``(A_tot, F_min, bias, fresnel_power)``. Exact (0 RMSE) for single-material
    GlossMaterial (p=5), chrome_rim (p=16, bias=1), and GLOBAL_Tyre (p=1, F_min=0.2)."""
    y = np.asarray(refl_mu, dtype=np.float64)
    y = np.where(np.isfinite(y), np.maximum(y, 0.0), 0.0)
    y_mean = float(y @ _BLUR_W_MU)
    if y_mean <= 1e-12:
        return 0.0, LIGHTS_FRESNEL_MIN, 0.0, 5.0
    best = (y_mean, 1.0, -1.0, 1.0)
    best_err = float(((y - y_mean) ** 2) @ _BLUR_W_MU)
    knees = np.concatenate(([0.0], np.linspace(0.01, 0.98, 98)))
    for p_f in (1.0, 5.0, 16.0):
        u = (1.0 - _BLUR_MU) ** p_f
        ramp = np.maximum(0.0, u[None, :] - knees[:, None])
        r_mean = ramp @ _BLUR_W_MU
        dr = ramp - r_mean[:, None]
        denom = (dr * dr) @ _BLUR_W_MU
        valid = denom > 1e-18
        slope = np.where(valid, ((dr * (y - y_mean)[None, :]) @ _BLUR_W_MU) / np.where(valid, denom, 1.0), 0.0)
        c0 = y_mean - slope * r_mean
        ok = valid & (c0 >= 0.0) & (slope > 1e-12)
        if not ok.any():
            continue
        yhat = c0[ok, None] + slope[ok, None] * ramp[ok]
        errs = ((yhat - y[None, :]) ** 2) @ _BLUR_W_MU
        k = int(np.argmin(errs))
        if float(errs[k]) < best_err - 1e-15:
            best_err = float(errs[k])
            a = float(slope[ok][k])
            c0_k = float(c0[ok][k])
            u_k = float(knees[ok][k])
            if u_k <= 1e-12:
                bias = c0_k / a
                f_min = min(LIGHTS_FRESNEL_MIN, bias)
            else:
                f_min = c0_k / a
                bias = f_min - u_k
            best = (a, f_min, bias, p_f)
    return best


def wheel_blur_gloss_hdr(
    rr: np.ndarray,
    spec_i: np.ndarray,
    spec_e: np.ndarray,
    refl_mu: np.ndarray,
    cov: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, dict[str, float]]:
    """Derive per-ring reflection mask ``tex.g(r)`` (linear before sRGB encode),
    per-ring specular mask ``tex.a(r)`` (linear), and FORZA_WheelBlur MACO float
    parameters from rim-conditioned per-ring rotational means weighted by visible
    rim area ``r * cov(r)`` (#974 Part B)."""
    rr_c = _sanitize_nonneg(rr)
    spec_i_c = _sanitize_nonneg(spec_i)
    spec_e_c = _sanitize_nonneg(spec_e)
    refl_mu_c = _sanitize_nonneg(refl_mu)
    cov_c = _sanitize_nonneg(cov) if cov is not None else np.ones_like(rr_c)
    if not len(rr_c):
        return (
            np.zeros(0, dtype=np.float64),
            np.zeros(0, dtype=np.float64),
            {
                "g_hSpecularPower": VANILLA_MAX_SPECULAR_POWER,
                "g_hSpecularIntensity": 0.0,
                "g_hReflectionAmount": 0.0,
                "g_fCubemapFresnelMin": LIGHTS_FRESNEL_MIN,
                "g_hReflectionFresnelBias": 0.0,
                "g_hFresnelPower": 5.0,
            },
        )
    dr = rr_c[1] - rr_c[0] if len(rr_c) > 1 else 1.0
    area = rr_c * dr * cov_c
    area_sum = float(area.sum())
    if area_sum > 1e-12:
        w_r = area / area_sum
    else:
        plain_area = rr_c * dr
        ps = float(plain_area.sum())
        w_r = (plain_area / ps) if ps > 1e-12 else np.full(len(rr_c), 1.0 / len(rr_c))
    cov_on = cov_c > 1e-6

    # Reflection: normalized per-ring tex.g (max 1.0 on peak covered ring) + exact Schlick Fresnel.
    r_tot_mu = w_r @ refl_mu_c
    r_ring_hem = refl_mu_c @ _BLUR_W_MU
    a_tot, f_min, bias, f_pow = _fit_disc_fresnel_schlick(r_tot_mu)
    r_peak = float(r_ring_hem[cov_on].max()) if cov_on.any() else float(r_ring_hem.max())
    if r_peak > 1e-12 and a_tot > 0.0:
        green = np.clip(r_ring_hem / r_peak, 0.0, 1.0)
        g_q = _srgb_decode(np.rint(_srgb_encode(green) * 255.0) / 255.0)
        g_tot = float(g_q @ w_r)
        a_disc = (a_tot / g_tot) if g_tot > 1e-12 else 0.0
    else:
        green = np.zeros_like(rr_c)
        a_disc = 0.0

    # Specular: dedicated linear BC3 alpha channel tex.a + g_hSpecularIntensity / Power.
    s_tot = float(spec_i_c @ w_r)
    e_tot = float(spec_e_c @ w_r)
    e_peak = float(spec_e_c[cov_on].max()) if cov_on.any() else float(spec_e_c.max())
    if e_tot > 1e-12 and e_peak > 1e-12:
        alpha_spec = np.clip(spec_e_c / e_peak, 0.0, 1.0)
        a_q = np.rint(alpha_spec * 255.0) / 255.0
        a_spec_tot = float(a_q @ w_r)
        p_disc = min(VANILLA_MAX_SPECULAR_POWER, max(1.0, s_tot / e_tot - 1.0))
        s_disc = (e_tot * (p_disc + 1.0) / a_spec_tot) if a_spec_tot > 1e-12 else 0.0
    else:
        alpha_spec = np.zeros_like(rr_c)
        p_disc = VANILLA_MAX_SPECULAR_POWER
        s_disc = 0.0

    params = {
        "g_hSpecularPower": float(p_disc),
        "g_hSpecularIntensity": float(s_disc),
        "g_hReflectionAmount": float(a_disc),
        "g_fCubemapFresnelMin": float(f_min),
        "g_hReflectionFresnelBias": float(bias),
        "g_hFresnelPower": float(f_pow),
    }
    return green, alpha_spec, params


def wheel_blur_ramp(
    radius_of_texel: np.ndarray,
    rr: np.ndarray,
    mean: np.ndarray,
    green: np.ndarray | None = None,
    *,
    cov: np.ndarray | None = None,
    alpha: np.ndarray | None = None,
) -> tuple[bytearray, tuple[float, float, float]]:
    """The disc's texels from the rim's rotational mean (rim_rotational_mean, wheel_blur_gloss):
    per texel, its radius on the wheel (radius_of_texel, (h, w) in metres; NaN off the disc) ->
    red encode_sRGB(lum(M(r)) / lum(C)) with C the area-weighted (or area*cov weighted when cov
    is given) mean of M, its largest channel 1 (g_vec4WheelBlurColour); green encode_sRGB(green(r))
    (0 when omitted); blue encode_sRGB(cov(r)) (255 when omitted); alpha linear specular mask
    (255 when omitted). Returns (RGBA bytes, C)."""
    area = rr * (rr[1] - rr[0] if len(rr) > 1 else 1.0)  # a ring's area is 2 pi r dr
    if cov is not None:
        cov_c = np.clip(_sanitize_nonneg(cov), 0.0, 1.0)
        w_area = area * cov_c
        w_sum = float(w_area.sum())
        if w_sum <= 1e-12:
            w_area, w_sum = area, max(float(area.sum()), 1e-12)
    else:
        cov_c = None
        w_area, w_sum = area, max(float(area.sum()), 1e-12)
    mean_rgb = (mean * w_area[:, None]).sum(0) / w_sum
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
    if cov_c is not None:
        out[..., 2] = np.rint(_srgb_encode(np.interp(r, rr, cov_c)) * 255)
    else:
        out[..., 2] = 255
    if alpha is not None:
        out[..., 3] = np.rint(np.clip(np.interp(r, rr, alpha), 0.0, 1.0) * 255)
    else:
        out[..., 3] = 255
    return bytearray(out.tobytes()), (float(tint[0]), float(tint[1]), float(tint[2]))


def blur_disc_material(
    stream,
    drsp: Entry,
    source: Entry,
    texture: bytes,
    uid: bytes,
    params: dict[str, float] | None = None,
    *,
    lod1: bool | None = None,
) -> bytes:
    """Add to `drsp` (after its last TEXC/MACO) a wheel blur disc MACO sampling `texture`
    under `uid`. When `lod1` is given (True/False), builds a native FORZA_WheelBlur(_LOD1/_Full)
    MACO with live HDR spherical env map (LOD1), Schlick Fresnel, and separate specular alpha;
    otherwise clones the legacy SpokeDisc MACO `source` directly."""
    kids = list(drsp.children)
    at = max([i for i, e in enumerate(kids) if e.tag in ("TEXC", "MACO")], default=-1) + 1
    if lod1 is not None:
        from dsfforza.convert import wheel_shaders as ws

        gpch = ws.UIDS[ws.BLUR_EXTERIOR if lod1 else ws.BLUR_FULL]
        name = f"{ws.MAT_PREFIX_BLUR}{'LOD1' if lod1 else 'Full'}"
        maco = ws.build_wheel_maco(
            stream,
            source,
            uid,
            name,
            gpch,
            ws.make_blur_marps(texture, lod1=lod1, params=params),
            zwrite_depth=False,
        )
    else:
        maco = retarget_material(stream, source, {SPOKE_DISC_TEXTURE: texture}, uid)
        if params:
            set_material_params(stream, maco, params)
    kids.insert(at, maco)
    drsp.children = kids
    return uid


def add_wheel_rims(
    stream,
    drsp: Entry,
    source: Entry,
    texture: bytes,
    specs: list[WheelRimSpec],
    prefix: bytes,
    *,
    lod1: bool,
) -> dict[str, bytes]:
    """Add one FORZA_WheelRim(_Full/_LOD1) MACO per WheelRimSpec to `drsp`."""
    from dsfforza.convert import wheel_shaders as ws

    if not specs:
        return {}
    kids = list(drsp.children)
    at = max([i for i, e in enumerate(kids) if e.tag in ("TEXC", "MACO")], default=-1) + 1
    gpch = ws.UIDS[ws.RIM_EXTERIOR if lod1 else ws.RIM_FULL]
    tag = "LOD1" if lod1 else "Full"
    out: dict[str, bytes] = {}
    for n, spec in enumerate(specs):
        uid = gloss_uid(prefix, n)
        maco = ws.build_wheel_maco(
            stream,
            source,
            uid,
            f"{ws.MAT_PREFIX_RIM}{tag}_{n}",
            gpch,
            ws.make_rim_marps(
                texture,
                lod1=lod1,
                intensity=spec.intensity,
                power=spec.power,
                reflection=spec.reflection,
                fresnel_power=spec.fresnel_power,
                bias=spec.bias,
                fresnel_min=spec.fresnel_min,
                spec_alpha_mask=spec.spec_alpha_mask,
            ),
            zwrite_depth=True,
        )
        kids.insert(at + n, maco)
        out[f"{WHEEL_RIM_PREFIX}{n}"] = uid
    drsp.children = kids
    return out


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
# TODO(fit, #796): derive the existing five-car daylight intensity conversion.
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
    `green` (0..255 sRGB, as drawn; at least `floor`); None when both terms are negligible.

    GPCH 155 (`Lights_LOD1`) and GPCH 130 (`Lights`) sample `g_samDiffuseMap` with
    `D3DSAMP_SRGBTEXTURE = 1` (confirmed-static: `Driver.exe` `0xbc017e` -> `0xbc3b2c`,
    `dwCaps = 0x409008 & 0x8000` on all 150/150 vanilla host chassis textures), so the
    shader multiplies `g_hReflectionAmount` by linear `_srgb_decode(tex.g)`."""
    specular = min(GLOSS_INTENSITY_MAX, GLOSS_SPECULAR_SCALE * g.specular)
    intensity = _q(specular, GLOSS_STEPS["intensity"]) if specular >= GLOSS_MIN else 0.0
    power = _q(min(GLOSS_POWER_RANGE[1], max(GLOSS_POWER_RANGE[0], g.power / GLOSS_POWER_RATIO)), GLOSS_STEPS["power"])
    reflection = GLOSS_REFLECTION_SCALE * g.reflection
    g_lin = float(_srgb_decode(np.array(min(255.0, max(green, floor)) / 255.0)))
    amount = _q(min(GLOSS_REFLECTION_MAX, reflection / g_lin), GLOSS_STEPS["reflection"])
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


def _find_regions_arr(triangles, src_size: tuple[int, int]) -> tuple[list[tuple[int, int, int, int]], np.ndarray]:
    """Array-native find_regions returning (rects, owner int64 ndarray)."""
    width, height = src_size
    try:
        uv = np.asarray(triangles, dtype=np.float64)
    except (ValueError, TypeError):
        uv = None
    if uv is None or uv.ndim != 3 or uv.shape[1:] != (3, 2) or np.isnan(uv).any():
        rects, owner_l = _find_regions_loop(triangles, src_size)
        return rects, np.asarray(owner_l, dtype=np.int64)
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
        rects, owner_l = _find_regions_loop(triangles, src_size)
        return rects, np.asarray(owner_l, dtype=np.int64)
    return _find_regions_np_arr(boxes)


def find_regions(triangles: list, src_size: tuple[int, int]) -> tuple[list[tuple[int, int, int, int]], list[int]]:
    """Recursive XY cut of the UV triangles' boxes (in source texels): split
    along empty seams until none is left, so every triangle lies inside one
    rectangle. Returns the rectangles (x0, y0, x1, y1) and each triangle's
    rectangle index. With numpy (_find_regions_np_arr) unless a UV is NaN or a box
    is inside out; then box by box (_find_regions_loop)."""
    rects, owner = _find_regions_arr(triangles, src_size)
    return rects, owner.tolist()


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


def _find_regions_np_arr(boxes) -> tuple[list[tuple[int, int, int, int]], np.ndarray]:
    """find_regions' cut on a box array (_groups_np, _best_split_np): the same
    rectangles in the same order, returning owner as an int64 array."""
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
    return rects, owner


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
    if not len(P):
        return (
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.float64),
            np.empty(0, dtype=np.float64),
            np.empty(0, dtype=np.float64),
        )
    from dsfforza import _accel

    fast = _accel.zbuffer_fragments(P, U, x0, y0, W, H, cull_sign=cull_sign, step_x=step_x, step_y=step_y)
    if fast is not None:
        return fast
    n = len(P)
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
        empty_f = np.empty(0, dtype=np.float64)
        return np.empty(0, dtype=np.int64), empty_f, empty_f, empty_f
    return (
        np.concatenate(s_parts),
        np.concatenate(z_parts),
        np.concatenate(u_parts),
        np.concatenate(v_parts),
    )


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
    wheel_ids: set = field(default_factory=set)  # id(section) of the Forza wheel model (plan(wheels=...))
    art_flat: set = field(default_factory=set)  # id(sub): trim artwork drawn flat (ART_MIN_SCALE_SHARE)
    pack_scale: float = 0.0  # the uniform scale _pack found (before family weights)
    # (id(sub), triangle index) -> (LOD, area in m2, outside the cabin) of atlas triangles (_floors)
    tri_area: dict = field(default_factory=dict)
    raised: dict = field(default_factory=dict)  # (family, region index) -> its floor's DSF texels per m
    use_floors: bool = True  # plan() lays out without the floors while it judges the artwork budget
    wheel_paint: dict = field(default_factory=dict)  # rim technique -> PaintScale applied (_wheel_paint_scale)
    # The wheel's blur disc (WHEEL_BLUR_MAT) and fading sharp rims (WHEEL_RIM_PREFIX):
    # plan(wheel_blur=True) puts the blur ramp in the atlas and routes sharp rims onto
    # FORZA_WheelRim(_Full/_LOD1) so rims fade out cleanly with wheel spin (#974 Part B).
    wheel_blur_enabled: bool = False
    wheel_blur_tint: tuple | None = None  # g_vec4WheelBlurColour RGB (wheel_blur_ramp)
    wheel_blur_params: dict[str, float] | None = None  # FORZA_WheelBlur MACO float params
    wheel_rim_specs: list = field(default_factory=list)  # [WheelRimSpec]
    wheel_rim_map: dict = field(default_factory=dict)  # id(sub) -> index into wheel_rim_specs
    # "front"/"rear" -> the wheel part's fit the build draws that axle's rotor with
    # (forza2dsf conversion's part_fit: axial, radial, tyre centre); prepare(rotor_fits=...).
    # An axle without one: identity, the wheel model at its own size.
    rotor_fits: dict = field(default_factory=dict)
    # Matching brake rotor mode for the blur ramp (True/"full", "plain", False/"none").
    brake_rotors: bool | str = True
    # Exterior only: route Forza lenses, covers, and backing lamps onto v4 GPU GPCH shaders (lamp_shaders.py).
    native_optics: bool = True
    native_decals: bool = False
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
    optics_sub_info: dict = field(default_factory=dict)  # id(sub) -> (section.name, sub.material)
    # Atlas trims and rims with Forza's specular and reflection draw with copies of the
    # host Lights material (GLOSS_PREFIX, _plan_gloss). With a classifier (the cockpit),
    # only the subsections gloss_filter(section, sub) accepts (the outside parts it holds).
    gloss_enabled: bool = True
    gloss_filter: object = None
    gloss_max: int = GLOSS_MAX_MATERIALS
    gloss: dict = field(default_factory=dict)  # id(sub) -> index into gloss_materials
    gloss_materials: list = field(default_factory=list)  # [GlossMaterial]
    gloss_report: dict = field(default_factory=dict)  # technique -> {material index: triangles}

    # -- planning --
    def plan(
        self,
        sections,
        lods,
        extra_solids: dict | None = None,
        wheels=None,
        wheel_blur: bool = False,
        *,
        pack: bool = True,
        shared_rim=None,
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
        self.wheel_blur_enabled = bool(wheel_blur)
        self.wheel_rim_specs = []
        self.wheel_rim_map = {}
        if self.atlases is None or self.filler or wheels is not None:
            self.atlases = fm.AtlasCache(self.car_dir, lod0=self.lod0)
        work = [(section, lods) for section in sections]
        if wheels is not None and self.wheel_texture():
            if fm.WHEEL not in self.families:
                self.families = tuple(self.families) + (fm.WHEEL,)
            side = max(self.atlases.get(fm.WHEEL)[:2])
            self.weights.setdefault(fm.WHEEL, WHEEL_WEIGHT * min(1.0, WHEEL_TEXELS / side))
            self.wheel_ids |= {id(section) for section in wheels[0]}
            work += [(section, set(wheels[1])) for section in wheels[0]]
            self.wheel_paint = self._wheel_paint_scale(wheels[0], set(wheels[1]), shared_rim=shared_rim)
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
        if self.native_optics and self.classifier is None and fm.LIGHTS in self.families:
            self._plan_native_optics(work)
        # Trims whose Forza technique scales its texels (trim_art, fm.with_scale) sample
        # the scaled atlas, a family of its own.
        for section, section_lods in work:
            for sub in section.subsections:
                if sub.lod in section_lods:
                    family = self._resolve(section, sub).family
                    if family and family not in self.families and fm.base_family(family) in self.families:
                        self.families = tuple(self.families) + (family,)
                        self.weights.setdefault(family, self.weights.get(fm.base_family(family), 1.0))
        fam_chunks: dict[str, list] = {f: [] for f in self.families}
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
                if self.native_decals:
                    from dsfforza.convert import decals

                    if sub.material.lower() in decals.CUTOUT | decals.WHEEL:
                        continue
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
                        uv_out = np.asarray(sub_uvs, dtype=np.float64).reshape(-1, 3, 2)
                        cut = fm.triangles_alpha_cut(self.atlases.get(m.family), sub_uvs) if alpha_tested else None
                    else:
                        uv_out = m.uv_array(uv0_arr)[t_arr]
                        cut = fm.triangles_alpha_cut(self.atlases.get(m.family), uv_out) if alpha_tested else None
                    p_t = pos_arr[t_arr]
                    e1 = p_t[:, 1] - p_t[:, 0]
                    e2 = p_t[:, 2] - p_t[:, 0]
                    cx = e1[:, 1] * e2[:, 2] - e1[:, 2] * e2[:, 1]
                    cy = e1[:, 2] * e2[:, 0] - e1[:, 0] * e2[:, 2]
                    cz = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
                    areas = 0.5 * np.sqrt(cx * cx + cy * cy + cz * cz)
                    n_t = len(t_arr)
                    if alpha_tested and any(cut):
                        cut_arr = np.asarray(cut, dtype=bool)
                        for k in np.flatnonzero(cut_arr).tolist():
                            self.dropped.add((sid, k))
                        keep_idx = np.flatnonzero(~cut_arr)
                        if not len(keep_idx):
                            self.cutout.add(sid)
                            continue
                        uv_out = uv_out[keep_idx]
                        areas = areas[keep_idx]
                        ks = keep_idx.astype(np.int64)
                    else:
                        ks = np.arange(n_t, dtype=np.int64)
                    fam_chunks[m.family].append((sid, uv_out, ks, sub.lod, areas, not_cabin, alpha_tested))
                    self.atlas_subs.add(sid)
                elif self._uses_atlas(m) and m.kind == "swatch":
                    swatches.append((sub, m))
        fam_data = self._pack_fam_chunks(fam_chunks)
        art_sids = {sid for f in self.families for sid, _, _ in fam_data[f][6] if sid in art_subs}
        self._has_art = bool(art_sids)
        # The artwork budget below is judged without the density floors (_floors): raised,
        # an engine picture that is itself artwork would push the rest of the car's
        # artwork flat (JAG_XJ220_93: 21 subsections).
        self.use_floors = not art_sids
        region_cache: dict[tuple[str, frozenset[int]], tuple[list, np.ndarray]] = {}
        self._layout_arrays(
            fam_data,
            swatches,
            extra_solids,
            region_cache=region_cache,
            excluded=frozenset(),
            pack=pack or bool(art_sids),
            build_sub_owners=not art_sids,
        )
        chosen: set[int] = set()
        if art_sids:
            # Trim artwork and detail (trim_art) may not cost the rest of the car much
            # resolution: past ART_MIN_SCALE_SHARE the detail subsections take one flat
            # colour each, then the artwork's too.
            with_all = self.pack_scale
            flat = {sid: self._art_swatch(*art_subs[sid]) for sid in art_sids}

            def layout(flat_ids, *, final: bool = False):
                excl = frozenset(flat_ids)
                self._layout_arrays(
                    fam_data,
                    # In art_subs' (the carbin's) order, not flat_ids': a set of id()s, whose order
                    # changes from run to run and would move the swatch cells with it.
                    swatches + [(art_subs[sid][1], flat[sid]) for sid in art_subs if sid in excl],
                    extra_solids,
                    region_cache=region_cache,
                    excluded=excl,
                    build_sub_owners=final,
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
            layout(chosen, final=True)
            for sid in chosen:
                section, sub = art_subs[sid][:2]
                self.resolved[(id(section), id(sub))] = flat[sid]
                self.atlas_subs.discard(sid)
            self.art_flat = chosen
        for section, _ in work:
            for sub in section.subsections:
                m = self.resolved.get((id(section), id(sub)))
                if m is not None:
                    self.planned[id(sub)] = (sub, m)
        self._plan_gloss(work)
        if wheel_blur and self.wheel_ids and self.wheel_texture():
            self._plan_wheel_rims(work)
        if blur_slot is not None:
            ramp = self._wheel_blur_ramp(shared_rim or wheels[0], set(wheels[1]), *blur_slot)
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

    def _gloss_texels(self, section, sub, m, image):
        from dsfforza.convert import trim_art
        from dsfforza.formats import carbin

        t_arr = carbin.sub_tri_array(sub)
        if not len(t_arr):
            return None
        sub_drop = self._sub_dropped(id(sub))
        if sub_drop:
            keep = np.ones(len(t_arr), dtype=bool)
            for k in sub_drop:
                if 0 <= k < len(t_arr):
                    keep[k] = False
            t_arr = t_arr[keep]
            if not len(t_arr):
                return None
        h, w = image.shape[:2]
        uv0 = carbin.pool_arrays(section.vertices_for(sub))[2]
        x_off, x_scale, y_off, y_scale = m.uv_transform
        raw = uv0[t_arr]
        pts = np.empty((len(t_arr), 3, 2), dtype=np.float64)
        pts[:, :, 0] = (raw[:, :, 0] * x_scale + x_off) * w
        pts[:, :, 1] = (raw[:, :, 1] * y_scale + y_off) * h
        ys, xs, _ = trim_art.triangles_cells(image.shape, pts)
        texels = image[ys, xs]
        if m.family != fm.WHEEL:  # paint-through filler is drawn as the plain texel
            opaque = texels[texels[:, 3] >= trim_art.ALPHA_OPAQUE]
            texels = opaque if len(opaque) else texels
        return texels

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
                        images[m.family] = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
                    texels = self._gloss_texels(section, sub, m, images[m.family])
                    if texels is None:
                        continue
                    base = fm.base_family(m.family)
                    if self.lift.get(base) or self.tone.get(base):  # the cockpit's lifted trims
                        mean = [int(round(c)) for c in texels.mean(0)]
                        green = float(self._convert_texel(m.family, *mean)[1])
                    else:
                        # Average linear green (what GPCH 155/130 multiplies by g_hReflectionAmount)
                        # and pass its equivalent sRGB 0..255 value to gloss_material.
                        g_lin_mean = float(_srgb_decode_u8_lut()[texels[:, 1]].mean())
                        green = float(_srgb_encode(np.array(g_lin_mean)) * 255.0)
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

    def _plan_wheel_rims(self, work) -> None:
        """Route wheel sharp-rim subsections onto dedicated stride-20 FORZA_WheelRim(_Full/_LOD1)
        materials (s9.byte3=0 fade-out) and prune wheel-only GlossMaterial copies from body gloss."""
        from dsfforza.convert.forza2dsf.wheels import is_blur_disc

        spec_idx: dict[WheelRimSpec, int] = {}
        wheel_sids: set[int] = set()
        for section, section_lods in work:
            if id(section) not in self.wheel_ids:
                continue
            for sub in section.subsections:
                if sub.lod not in section_lods or is_blur_disc(sub):
                    continue
                sid = id(sub)
                if sid in self.wheel_rim_map:
                    continue
                kind = self.material(section, sub)
                if isinstance(kind, str) and kind.startswith(GLOSS_PREFIX):
                    gm = self.gloss_materials[int(kind[len(GLOSS_PREFIX) :])]
                    spec = WheelRimSpec(
                        gm.intensity,
                        gm.power,
                        gm.reflection,
                        gm.fresnel_power,
                        gm.bias,
                        LIGHTS_FRESNEL_MIN,
                        0.0,
                    )
                elif kind == CHASSIS:
                    spec = WheelRimSpec(
                        CHASSIS_SPECULAR_INTENSITY,
                        CHASSIS_SPECULAR_POWER,
                        0.0,
                        1.0,
                        0.0,
                        LIGHTS_FRESNEL_MIN,
                        1.0,
                    )
                else:
                    continue
                idx = spec_idx.setdefault(spec, len(self.wheel_rim_specs))
                if idx == len(self.wheel_rim_specs):
                    self.wheel_rim_specs.append(spec)
                self.wheel_rim_map[sid] = idx
                wheel_sids.add(sid)
        if not wheel_sids or not self.gloss:
            return
        # Remove wheel subsections from body gloss and drop any GlossMaterial no body trim uses.
        for sid in wheel_sids:
            self.gloss.pop(sid, None)
        used = sorted(set(self.gloss.values()))
        if len(used) < len(self.gloss_materials):
            remap = {old: new for new, old in enumerate(used)}
            self.gloss_materials = [self.gloss_materials[old] for old in used]
            self.gloss = {sid: remap[old] for sid, old in self.gloss.items()}
            self.gloss_report = {
                tech: {remap[old]: n for old, n in per.items() if old in remap}
                for tech, per in self.gloss_report.items()
            }
            self.gloss_report = {tech: per for tech, per in self.gloss_report.items() if per}

    @staticmethod
    def _fill_empty_rings(rr: np.ndarray, cov_on: np.ndarray, arr: np.ndarray) -> np.ndarray:
        """Fill uncovered rings (cov == 0) from nearest covered ring along radius so bilinear
        filtering across spoke-to-gap boundaries never bleeds black into covered rings."""
        if cov_on.all() or not cov_on.any():
            return arr
        out = arr.copy()
        r_on = rr[cov_on]
        if out.ndim == 1:
            out[~cov_on] = np.interp(rr[~cov_on], r_on, arr[cov_on])
        else:
            for j in range(out.shape[1]):
                out[~cov_on, j] = np.interp(rr[~cov_on], r_on, arr[cov_on, j])
        return out

    def _wheel_blur_ramp(self, sections, lods, w: int, h: int):
        """The blur disc's texels, tint and FORZA_WheelBlur MACO float parameters for the picture
        slot (w x h) from the converted rim spinning (#974 Part B):
        - front-facing rim triangles ONLY (excluding tyre, blur disc, and brake rotor, since the
          real 3D rotor & stationary caliper draw behind the transparent blur disc);
        - per-ring spoke coverage cov(r) -> sRGB-encoded tex.b(r) so hardware sRGB decode gives
          exact linear alpha = cov(r) * opacity;
        - rim-conditioned albedo M_rim(r), reflection tex.g(r), and linear specular tex.a(r)
          (never diluted by empty spoke gaps, avoiding cov(r)^2 double-attenuation)."""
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
        tris, sub_spans = self._drawn_wheel_spans(rims, finest, include_rotor=False, front_facing=True)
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
                si, se, rmu, _ = gfn.batch(ks, wts)
                spec_i[pos] = si
                spec_e[pos] = se
                refl_mu[pos] = rmu
        cov_mask = index >= 0
        cnt = cov_mask.sum(1)
        cov = cnt / float(WHEEL_BLUR_ANGLES)
        denom = np.maximum(cnt, 1).astype(np.float64)
        cov_on = cnt > 0
        rgb_rim = self._fill_empty_rings(
            rr, cov_on, rgb.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES, 3).sum(1) / denom[:, None]
        )
        spec_i_rim = self._fill_empty_rings(
            rr, cov_on, spec_i.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES).sum(1) / denom
        )
        spec_e_rim = self._fill_empty_rings(
            rr, cov_on, spec_e.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES).sum(1) / denom
        )
        refl_mu_rim = self._fill_empty_rings(
            rr, cov_on, refl_mu.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES, len(_BLUR_MU)).sum(1) / denom[:, None]
        )
        green, alpha_spec, params = wheel_blur_gloss_hdr(rr, spec_i_rim, spec_e_rim, refl_mu_rim, cov=cov)
        gu, gv = np.meshgrid((np.arange(w) + 0.5) / w, (np.arange(h) + 0.5) / h)
        yz = np.stack([gu, gv, np.ones_like(gu)], -1) @ to_yz
        texel_r = np.minimum(np.hypot(yz[..., 0] - cy, yz[..., 1] - cz), radius)
        rgba, tint = wheel_blur_ramp(texel_r, rr, rgb_rim, green, cov=cov, alpha=alpha_spec)
        return rgba, tint, params

    @staticmethod
    def _remap_tri_evaluator(fn, keep: np.ndarray):
        """Wrap a per-triangle evaluator `fn(k, wts)` / `fn.batch(ks, wts)` so local
        triangle indices map through `keep` after backface culling."""
        if fn is None:
            return None
        batch_fn = getattr(fn, "batch", None)

        def wrapped(k, wts):
            return fn(int(keep[k]), wts)

        if batch_fn is not None:

            def wrapped_batch(ks, wts):
                return batch_fn(keep[ks], wts)

            wrapped.batch = wrapped_batch
        return wrapped

    @staticmethod
    def _filter_front_facing(raw_items, *, front_facing: bool):
        cull_front = False
        if front_facing:
            for pos, _, _ in raw_items:
                fn_x = (pos[:, 1, 1] - pos[:, 0, 1]) * (pos[:, 2, 2] - pos[:, 0, 2]) - (pos[:, 1, 2] - pos[:, 0, 2]) * (
                    pos[:, 2, 1] - pos[:, 0, 1]
                )
                if (fn_x < 0.0).any():
                    cull_front = True
                    break
        tri_chunks, sub_spans = [], []
        total = 0
        for pos, fn, gfn in raw_items:
            if cull_front:
                fn_x = (pos[:, 1, 1] - pos[:, 0, 1]) * (pos[:, 2, 2] - pos[:, 0, 2]) - (pos[:, 1, 2] - pos[:, 0, 2]) * (
                    pos[:, 2, 1] - pos[:, 0, 1]
                )
                keep = np.flatnonzero(fn_x < 0.0)
                if not len(keep):
                    continue
                pos = pos[keep]
                fn = Texturing._remap_tri_evaluator(fn, keep)
                gfn = Texturing._remap_tri_evaluator(gfn, keep)
            tri_chunks.append(pos)
            start_tri = total
            total += len(pos)
            sub_spans.append((start_tri, total, fn, gfn))
        return tri_chunks, sub_spans, total

    def _drawn_wheel_spans(self, rims, lod: int, *, include_rotor: bool = True, front_facing: bool = False):
        """(triangles (n, 3, 3), [(start_tri, stop_tri, colours_fn, gloss_fn), ...]) for the
        wheel as the build draws it at `lod`. When `front_facing=True`, keeps front-facing
        rim triangles (`fn_x < 0` in Forza wheel frame) matching D3D9 backface culling."""
        from dsfforza.convert.forza2dsf.wheels import is_blur_disc, is_rotor, wheel_role
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        raw_items = []
        for s in rims:
            for sub in s.subsections:
                if sub.lod != lod or is_blur_disc(sub) or is_rotor(sub) or wheel_role(sub.material) == "tyre":
                    continue
                fn = self.wheel_albedo(s, sub)
                if fn is None:  # not drawn (Forza's blur discs, shadows)
                    continue
                gfn = self.wheel_gloss(s, sub)
                t_arr = sub_tri_array(sub)
                if not len(t_arr):
                    continue
                pos = pool_arrays(s.vertices_for(sub))[0][t_arr]
                raw_items.append((pos, fn, gfn))
        if not raw_items:
            return None, None
        tri_chunks, sub_spans, total = self._filter_front_facing(raw_items, front_facing=front_facing)
        if not tri_chunks:
            return None, None
        if include_rotor:
            rotor = self._front_rotor(lod)  # the brake rotor behind the spokes, as it is drawn
            if rotor is not None:
                r_pos = pool_arrays(rotor.lod_vertices)[0]
                for sub in rotor.subsections:
                    fn = self.wheel_albedo(rotor, sub)
                    gfn = self.wheel_gloss(rotor, sub)
                    t_arr = sub_tri_array(sub)
                    if not len(t_arr):
                        continue
                    tri_chunks.append(r_pos[t_arr])
                    start_tri = total
                    total += len(t_arr)
                    sub_spans.append((start_tri, total, fn, gfn))
        return np.concatenate(tri_chunks, axis=0), sub_spans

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
            from dsfforza.formats.carbin import pool_arrays, sub_tri_array

            pool = section.vertices_for(sub)
            t_arr = sub_tri_array(sub)
            sources = m.uv_array(pool_arrays(pool)[2])[t_arr] if len(t_arr) else np.empty((0, 3, 2), dtype=np.float64)
            swatch_g = swatch_a = 0.0
        if mat_kind.startswith(WHEEL_RIM_PREFIX):
            spec = self.wheel_rim_specs[int(mat_kind[len(WHEEL_RIM_PREFIX) :])]
            if spec.spec_alpha_mask >= 0.5:
                return self._make_wheel_chassis_evaluators(sources, swatch_a, chassis_a_map, th, tw)
            return self._make_wheel_gloss_evaluators(spec, sources, swatch_g, g_lin_map, th, tw)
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
            if is_blur_disc(sub) or role not in TYRE_SWATCH_RED:
                return None
            grey = float(_srgb_decode(np.array(TYRE_SWATCH_RED[role] / 255.0)))

            def const_colours(_k, wts):
                return np.full((len(wts), 3), grey)

            const_colours.batch = const_colours
            return const_colours
        if m.kind == "swatch" and m.colour is not None:
            conv = self._convert_texel(m.family, *m.colour)
            rgb = _srgb_decode(np.array(conv[:3], dtype=np.float64) / 255.0)

            def swatch_colours(_k, wts):
                return np.broadcast_to(rgb, (len(wts), 3))

            swatch_colours.batch = swatch_colours
            return swatch_colours
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        linear = self._wheel_linear()
        th, tw = linear.shape[:2]
        pool = section.vertices_for(sub)
        t_arr = sub_tri_array(sub)
        sources = m.uv_array(pool_arrays(pool)[2])[t_arr] if len(t_arr) else np.empty((0, 3, 2), dtype=np.float64)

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
            hit = (key, _srgb_decode_u8_lut()[px[..., :3]])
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

    @staticmethod
    def _wheel_paint_groups(sections, lods, settings, size, scales, *, skip=()):
        """UV triangles by scale, most frequent first so smaller groups draw on top."""
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        w, h = size
        tri_chunks: dict[float, list] = {}
        tri_counts: dict[float, int] = {}
        for section in sections:
            for sub in section.subsections:
                if sub.lod not in lods or id(sub) in skip:
                    continue
                m = fm.resolve(section, sub, fm.classify_wheel)
                if m.family != fm.WHEEL or m.kind not in ("textured", "swatch"):
                    continue
                k = fm.wheel_paint_scale(sub.material, settings)
                scales[sub.material] = k
                # chrome_rim / chrome_rim_V2 never sample baseSampler (wheel.xds) in Forza
                # (FH1 ps 0xe9304 / 0xe9ae8, FM4 ps 0x44d48); they resolve to a solid
                # ChromeDiffuseScale swatch, so skip their unused UVs here to avoid
                # overwriting rim / inner_rim texels in wheel.xds.
                if fm.chrome_diffuse_scale(settings, sub.material) is not None:
                    continue
                t_arr = sub_tri_array(sub)
                if not len(t_arr):
                    tri_chunks.setdefault(k, [])
                    tri_counts.setdefault(k, 0)
                    continue
                uv = m.uv_array(pool_arrays(section.vertices_for(sub))[2])[t_arr]
                uv[..., 0] *= w
                uv[..., 1] *= h
                tri_chunks.setdefault(k, []).append(uv)
                tri_counts[k] = tri_counts.get(k, 0) + len(t_arr)
        return {k: tri_chunks[k] for k in sorted(tri_chunks, key=lambda k: -tri_counts[k])}

    def _wheel_paint_scale(self, sections, lods, *, shared_rim=None) -> dict[str, float]:
        """Scale, in place, the RGB of the wheel texture's texels by the PaintScale
        of the rim technique whose UV triangles cover them (fm.wheel_paint_scale):
        Forza's rim shaders multiply the texel by it, DSF's Chassis material draws
        the texel as is. Texels no triangle covers take the scale that covers the
        most texels. Without it a light grey rim texture (the Lotus Carlton's 182,
        the median rim 156) drew near white (research/wheels.md, "Rim
        brightness"). Returns {technique: scale} of the wheel's techniques."""
        from dsfforza import _accel
        from dsfforza.convert import _geom

        settings = fm.wheel_shader_settings(self.car_dir)
        w, h, rgba = self.atlases.get(fm.WHEEL)
        scales: dict[str, float] = {}
        primary = self._wheel_paint_groups(shared_rim or sections, lods, settings, (w, h), scales)
        extra = {}
        if shared_rim:
            # Keep the common rim's original paint priority and blur picture.
            # Only the independent LR brake can introduce new swatches.
            seen = {id(sub) for section in shared_rim for sub in section.subsections}
            extra = self._wheel_paint_groups(sections, lods, settings, (w, h), scales, skip=seen)
        order = list(primary | extra)
        if not order or all(k == 1.0 for k in order):
            return scales
        px = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
        # Forza's rim / inner_rim / outer_rim pixel shaders (FH1 0xe87d0 / 0xeb8e4 / 0xea2cc,
        # FM4 0x44104 / 0x4587c) multiply linear baseSampler RGB by PaintScale, and DSF's
        # g_samDiffuseMap is sRGB-decoded by D3D9 (dwCaps 0x409008 & 0x8000): scale in linear
        # light before sRGB encoding (matching fm.scale_texels).
        lin = _srgb_decode(np.arange(256, dtype=np.float64) / 255.0)
        luts = np.rint(_srgb_encode(np.array(order, dtype=np.float64)[:, None] * lin[None, :]) * 255.0).astype(np.uint8)
        if len(order) == 1:
            px[:, :, :3] = luts[0, px[:, :, :3]]
            return scales

        label = np.full((h, w), -1, dtype=np.int16)
        for k, chunks in primary.items():
            if chunks:
                ys, xs, _ = _geom.triangles_cells((h, w), np.concatenate(chunks))
                label[ys, xs] = order.index(k)
        if extra:
            # Freeze the front fallback before adding rear-only coverage so
            # even unreferenced texels keep their original scale.
            free = label < 0
            covered = label[~free]
            label[free] = int(np.bincount(covered).argmax()) if len(covered) else 0
            for k, chunks in extra.items():
                if chunks:
                    ys, xs, _ = _geom.triangles_cells((h, w), np.concatenate(chunks))
                    take = free[ys, xs]
                    label[ys[take], xs[take]] = order.index(k)
        if not _accel.wheel_paint_scale_apply(px, label, luts):
            covered = label[label >= 0]
            base = int(np.bincount(covered).argmax()) if len(covered) else 0
            label[label < 0] = base
            px[:, :, :3] = luts[label[:, :, None], px[:, :, :3]]
        return scales

    @staticmethod
    def _sub_has_ends(section, sub) -> tuple[bool, bool]:
        """Return ``(has_front, has_rear)`` in Forza coords (-z front, +z rear) for ``sub``."""
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        pool = section.vertices_for(sub)
        if not pool:
            return False, False
        t_arr = sub_tri_array(sub)
        if not len(t_arr):
            return False, False
        z = pool_arrays(pool)[0][:, 2][t_arr]
        cz = (z[:, 0] + z[:, 1] + z[:, 2]) / 3.0
        return bool((cz <= 0.0).any()), bool((cz > 0.0).any())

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

    def _collect_native_optics(self, body) -> None:
        """Route detail_glass_*, non-window lights_glass, lamp-cover glass, translucent
        lights_gls_*/reflector (FORZA_LampGlass), and all opaque Forza backing lamps
        (FORZA_LampBacking) onto native GPU GPCH shaders sampling the raw Lights sheet."""
        import dataclasses

        from dsfforza.convert import lamp_shaders, lenses

        full_settings = lamp_shaders.parse_lamp_settings(self.car_dir)
        self._reset_native_optics_state()
        mul_by_spec: dict = {}
        cov_by_spec: dict = {}
        raw_families = set()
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
                if t.startswith("detail_glass_") and m.family == fm.LIGHTS and m.kind in ("textured", "swatch"):
                    spec = lamp_shaders.lens_mul_spec(t, full_settings)
                    idx = mul_by_spec.setdefault(spec, len(self.optics_mul_specs))
                    if idx == len(self.optics_mul_specs):
                        self.optics_mul_specs.append(spec)
                    self.optics_mul_map[id(sub)] = idx
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                    family = fm.LIGHTS_FH4 if t == "detail_glass_fh4" else fm.LIGHTS_RAW
                    self.resolved[(id(section), id(sub))] = dataclasses.replace(m, family=family)
                    raw_families.add(family)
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
                    raw_families.add(fm.LIGHTS_RAW)
                elif lamp_shaders.is_lamp_cover_glass(section.name, sub.material, win_secs):
                    idx = _add_cov(lamp_shaders.cover_spec("glass", full_settings))
                    self.optics_cov_map[id(sub)] = idx
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                elif m.family == fm.LIGHTS and m.kind in ("textured", "swatch") and m.role == fm.TEXTURED:
                    is_translucent = (
                        (t.startswith(lenses.LAMP_GLASS) and t not in TEXTURED_COVERS) or t == "reflector"
                    ) and float(full_settings.get(t, {}).get("glassmaxopacity", 1.0)) < 0.999
                    if is_translucent:
                        self.optics_glass_subs[id(sub)] = t
                    else:
                        self.optics_backing_subs[id(sub)] = t
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                    self.resolved[(id(section), id(sub))] = dataclasses.replace(m, family=fm.LIGHTS_RAW)
                    raw_families.add(fm.LIGHTS_RAW)
        for family in sorted(raw_families.difference(self.families)):
            self.families = tuple(self.families) + (family,)
            self.weights.setdefault(family, self.weights.get(fm.LIGHTS, 1.0))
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

    def _plan_native_optics(self, work) -> None:
        """Resolve exterior body subsections and route Forza lenses, covers, translucent
        lamp glass, and backing lamps onto v4 GPU shaders sampling the raw Lights sheet."""
        body = []
        for section, section_lods in work:
            if id(section) in self.wheel_ids:
                continue
            body.append(section)
            for sub in section.subsections:
                if sub.lod in section_lods:
                    self.resolved[(id(section), id(sub))] = self._resolve(section, sub)
        self._collect_native_optics(body)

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

    @staticmethod
    def _pack_fam_chunks(fam_chunks: dict[str, list]) -> dict[str, tuple]:
        """Concatenate per-family triangle chunk lists into flat NumPy arrays + sub spans."""
        out: dict[str, tuple] = {}
        for fam, chunks in fam_chunks.items():
            if not chunks:
                out[fam] = (
                    np.empty((0, 3, 2), dtype=np.float64),
                    np.empty(0, dtype=np.int64),
                    np.empty(0, dtype=np.int32),
                    np.empty(0, dtype=np.float64),
                    np.empty(0, dtype=bool),
                    np.empty(0, dtype=bool),
                    [],
                )
                continue
            uvs = np.concatenate([c[1] for c in chunks], axis=0)
            ks = np.concatenate([c[2] for c in chunks], axis=0)
            areas = np.concatenate([c[4] for c in chunks], axis=0)
            n = len(uvs)
            lods = np.empty(n, dtype=np.int32)
            outside = np.empty(n, dtype=bool)
            tested = np.empty(n, dtype=bool)
            spans: list[tuple[int, int, int]] = []
            pos = 0
            for sid, uv_c, _, lod, _, not_cab, alpha_t in chunks:
                end = pos + len(uv_c)
                lods[pos:end] = lod
                outside[pos:end] = not_cab
                tested[pos:end] = alpha_t
                spans.append((sid, pos, end))
                pos = end
            out[fam] = (uvs, ks, lods, areas, outside, tested, spans)
        return out

    @staticmethod
    def _filter_fam_data(fam_tuple, excluded: frozenset[int]):
        uvs, ks, lods, areas, outside, tested, spans = fam_tuple
        if not excluded:
            return spans, uvs, ks, lods, areas, outside, tested
        kept_spans = [(sid, a, b) for sid, a, b in spans if sid not in excluded]
        if not kept_spans:
            return kept_spans, uvs[:0], ks[:0], lods[:0], areas[:0], outside[:0], tested[:0]
        if len(kept_spans) == len(spans):
            return kept_spans, uvs, ks, lods, areas, outside, tested
        mask = np.ones(len(uvs), dtype=bool)
        for sid, a, b in spans:
            if sid in excluded:
                mask[a:b] = False
        return kept_spans, uvs[mask], ks[mask], lods[mask], areas[mask], outside[mask], tested[mask]

    @staticmethod
    def _record_sub_owners(owners_by_sub: dict, kept_spans, owner_arr, ks_use) -> None:
        pos = 0
        for sid, a, b in kept_spans:
            ln = b - a
            own_s = owner_arr[pos : pos + ln]
            ks_s = ks_use[pos : pos + ln]
            pos += ln
            o0 = int(own_s[0])
            if (own_s == o0).all():
                prev = owners_by_sub.get(sid)
                if prev is None or prev == o0:
                    owners_by_sub[sid] = o0
                elif isinstance(prev, dict):
                    for k_i in ks_s.tolist():
                        prev[k_i] = o0
                else:
                    owners_by_sub[sid] = dict.fromkeys(ks_s.tolist(), o0)
            else:
                d = owners_by_sub.get(sid)
                if not isinstance(d, dict):
                    d = {}
                    owners_by_sub[sid] = d
                d.update(zip(ks_s.tolist(), own_s.tolist(), strict=True))

    def _layout_arrays(
        self,
        fam_data: dict[str, tuple],
        swatches,
        extra_solids,
        *,
        region_cache: dict,
        excluded: frozenset[int],
        pack: bool = True,
        build_sub_owners: bool = True,
    ) -> None:
        """Array-native _layout: avoids per-triangle Python list/tuple and owners dict churn."""
        self.regions, self.owners, self.alpha_only = {}, {}, set()
        self.solids, self.solid_colours, self.scale = {}, {}, {}
        self._render_kept = None
        self.__dict__.pop("_owners_by_sub", None)
        self.__dict__.pop("_dropped_by_sub", None)
        owners_by_sub: dict[int, int | dict[int, int]] = {}
        fam_owners: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
        finest_lod: int | None = None
        for family in self.families:
            w, h, _ = self.atlases.get(family)
            self.src_sizes[family] = (w, h)
            uvs, _, lods, *_ = fam_data[family]
            if len(lods):
                fl = int(lods.min())
                finest_lod = fl if finest_lod is None else min(finest_lod, fl)
            if not len(uvs):
                self.regions[family] = []
                continue
            kept_spans, uv_use, ks_use, lod_use, area_use, out_use, test_use = self._filter_fam_data(
                fam_data[family], excluded
            )
            if not kept_spans:
                self.regions[family] = []
                continue
            ck = (family, frozenset(sid for sid, _, _ in kept_spans))
            cached = region_cache.get(ck)
            if cached is None:
                cached = _find_regions_arr(uv_use, (w, h))
                region_cache[ck] = cached
            rects, owner_arr = cached
            n_reg = len(rects)
            self.regions[family] = [Region(family, r) for r in rects]
            if n_reg:
                has_any = np.bincount(owner_arr, minlength=n_reg) > 0
                has_non = np.bincount(owner_arr[~test_use], minlength=n_reg) > 0
                self.alpha_only.update((family, n) for n in np.flatnonzero(has_any & ~has_non).tolist())
            fam_owners[family] = (uv_use, lod_use, area_use, out_use, owner_arr)
            if build_sub_owners:
                self._record_sub_owners(owners_by_sub, kept_spans, owner_arr, ks_use)
        if build_sub_owners:
            self._owners_by_sub = owners_by_sub
        self._floors_arrays(fam_owners, finest_lod)
        self._finish_layout_swatches(swatches, extra_solids, pack=pack)

    def _floors_arrays(self, fam_owners: dict, finest: int | None) -> None:
        self.raised = {}
        if self.classifier is not None or not self.use_floors or finest is None:
            return
        width, height = self.size
        demand = []
        for family in self.families:
            if fm.base_family(family) != fm.NODAMAGE or family not in fam_owners:
                continue
            uv, lods, areas, outside, owner = fam_owners[family]
            n_reg = len(self.regions[family])
            if not n_reg:
                continue
            sel = (lods == finest) & outside
            if not sel.any():
                continue
            w, h = self.src_sizes[family]
            uv_s = uv[sel]
            own_s = owner[sel]
            area = np.bincount(own_s, weights=areas[sel], minlength=n_reg)
            u0, v0 = uv_s[:, 0, 0], uv_s[:, 0, 1]
            u1, v1 = uv_s[:, 1, 0], uv_s[:, 1, 1]
            u2, v2 = uv_s[:, 2, 0], uv_s[:, 2, 1]
            tri_tex = 0.5 * np.abs((u1 - u0) * (v2 - v0) - (u2 - u0) * (v1 - v0)) * w * h
            texels = np.bincount(own_s, weights=tri_tex, minlength=n_reg)
            for n, r in enumerate(self.regions[family]):
                rect = (r.src[2] - r.src[0]) * (r.src[3] - r.src[1])
                a_n, t_n = float(area[n]), float(texels[n])
                if a_n < FLOOR_MIN_AREA or t_n <= 0 or t_n < FLOOR_MIN_COVER * rect:
                    continue
                density = math.sqrt(t_n / a_n)
                r.floor = min(1.0, FLOOR_DENSITY / density)
                demand.append((family, n, r))
        cost = sum((r.src[2] - r.src[0]) * (r.src[3] - r.src[1]) * r.floor**2 for _, _, r in demand)
        if cost > FLOOR_MAX_SHARE * width * height:
            for _, _, r in demand:
                r.floor *= math.sqrt(FLOOR_MAX_SHARE * width * height / cost)
        for family, n, r in demand:
            self.raised[(family, n)] = r.floor

    def _finish_layout_swatches(self, swatches, extra_solids, *, pack: bool = True) -> None:
        fm.sample_colours([m for _, m in swatches if m.colour is None], self.atlases)
        for sub, m in swatches:
            if m.technique in fm.ALPHA_TESTED and m.colour[3] < 128:
                self.cutout.add(id(sub))
                continue
            if m.family in self.filler and m.colour[3] < 128:
                m.colour = tuple(self.filler[m.family][:3]) + (m.colour[3],)
            colour = self._convert_texel(m.family, *m.colour)
            self.solid_colours[("swatch",) + colour] = colour
        self.solid_colours[("paint",)] = self.plain
        for key, colour in (extra_solids or {}).items():
            self.solid_colours[key] = tuple(colour)
        if pack:
            self._pack()
        else:
            self.solids = {k: (i, 0) for i, k in enumerate(self.solid_colours)}
            self.scale = dict.fromkeys(self.families, 1.0)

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
        pack: bool = True,
    ) -> None:
        """Regions, swatch cells and packing for these atlas triangles and swatches."""
        self.regions, self.owners, self.alpha_only = {}, {}, set()
        self.solids, self.solid_colours, self.scale = {}, {}, {}
        self._render_kept = None  # render's blocks
        self.__dict__.pop("_owners_by_sub", None)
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
        self._floors(tris, keys)
        self._finish_layout_swatches(swatches, extra_solids, pack=pack)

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
        return fm.decoded_atlas(self.car_dir) is not None or self._has(fm.WHEEL)

    def _has(self, family: str) -> bool:
        try:
            fm.texture_path(self.car_dir, family, self.lod0)
        except (FileNotFoundError, OSError):
            return False
        return True

    def _wheel_settings(self) -> dict[str, dict[str, float]]:
        hit = self.__dict__.get("_wheel_settings_cache")
        if hit is None:
            try:
                hit = fm.wheel_shader_settings(self.car_dir)
            except OSError:
                hit = {}
            self.__dict__["_wheel_settings_cache"] = hit
        return hit

    def _resolve(self, section, sub) -> fm.SubMaterial:
        if id(section) in self.wheel_ids:
            m = fm.resolve(section, sub, fm.classify_wheel)
            chrome_diff = fm.chrome_diffuse_scale(self._wheel_settings(), sub.material)
            if chrome_diff is not None and m.family == fm.WHEEL:
                # Confirmed-static (FH1 ps 0xe9304 / 0xe9ae8, FM4 ps 0x44d48): chrome_rim and
                # chrome_rim_V2 have no baseSampler fetch; their diffuse albedo is scalar
                # ChromeDiffuseScale in linear light, encoded to sRGB for DSF's sRGB sampler.
                import dataclasses

                c = int(round(float(_srgb_encode(np.array(chrome_diff))) * 255.0))
                return dataclasses.replace(m, kind="swatch", colour=(c, c, c, 255))
            return m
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
        return m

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

    def material(self, section, sub) -> str:
        sid = id(sub)
        if sid in self.cutout:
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
        if self._uses_atlas(m) and has_tex:
            if m.family in (fm.LIGHTS, fm.LIGHTS_RAW):
                return LIGHTS_MAT
            if m.family == fm.WHEEL_BLUR:
                return WHEEL_BLUR_MAT
            if sid in self.wheel_rim_map:
                return f"{WHEEL_RIM_PREFIX}{self.wheel_rim_map[sid]}"
            if sid in self.gloss:
                return f"{GLOSS_PREFIX}{self.gloss[sid]}"
            return CHASSIS
        if m.role == fm.TEXTURED:
            return fm.TRIM  # tiling/procedural lamp parts: untextured
        return m.role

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
        sub_own = self._sub_owners(sub_id)
        owners = self.owners
        src_size = self.src_sizes[family]
        dst_size = self.size
        scales = [self._scale_of(r) for r in regions]
        tags = [(family, i) for i in range(len(regions))]
        sub_dropped = self._sub_dropped(sub_id) if dropped else None

        def _atlas_fn(k, raw):
            if sub_dropped is not None and k in sub_dropped:
                return None, DROP
            n = sub_own if isinstance(sub_own, int) else (sub_own[k] if sub_own is not None else owners[(sub_id, k)])
            rmap = regions[n].map
            sc = scales[n]
            uvs = m.triangle(raw) if is_tile else [m_uv(r0) for r0 in raw]
            mapped = [rmap(min(1.0, max(0.0, u)), min(1.0, max(0.0, v)), src_size, sc, dst_size) for u, v in uvs]
            return mapped, ((family, n, m.tile(raw)) if is_tile else tags[n])

        return _atlas_fn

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
        sub_own = self._sub_owners(id(sub))
        if isinstance(sub_own, int):
            n = sub_own
        elif sub_own is not None:
            n = sub_own[triangle_index]
        else:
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

    @staticmethod
    def _cover_lamp_info(lamps, lb_info, sid, k, lb):
        # Two same-function emitters can share a donor byte (#831). Keep
        # each triangle's own side for the channel's L/R area totals. Leave
        # the switch choice on cross-function fallbacks unchanged.
        fn, side = lb_info[lb]
        key = getattr(lamps, "tri_lamp", {}).get((sid, k))
        if key is not None and lamps.lamps[key].function == fn:
            side = lamps.lamps[key].side
        return fn, side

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
        channel 3 (B) gets any remaining function (`brake`, `brake_ind`, `drl_ind`, `fog`, etc.).
        When a rear end has >4 functions because one side uses `tail` (`0x18`) and the other
        `brake_ind` (`0x19`/`0x1A`, identical `inv_slot_scale` & `run_frac=0.2`), `brake_ind`
        shares channel 0 via its per-side `slot_l`/`slot_r` uniform. If >4 incompatible
        functions still remain (e.g. `fog`, which DSF never lights, alongside 4 active rear
        functions on `fh1/FER_F50_95`), keep the 4 highest-priority functions (`lights.PRIORITY`)
        in the cross-term map; omitted functions still transmit `(1 - a)^2 * B_emit` directly
        from `FORZA_LampBacking` (#1050)."""
        from dsfforza.convert import lights

        preferred = (
            {0: ("head",), 1: ("position",), 2: ("indicator",), 3: ("drl_ind", "tail", "fog")}
            if front
            else {0: ("tail",), 1: ("reverse",), 2: ("indicator",), 3: ("brake", "brake_ind", "drl_ind", "fog")}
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
        remaining = sorted((fn for fn in funcs if fn not in out), key=lambda fn: (lights.PRIORITY.get(fn, 9), fn))
        for fn in remaining:
            if not free_ch:
                break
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
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        for section, sub, m in bak_subs:
            if sub.lod != lamp_lod:
                continue
            pool = section.vertices_for(sub)
            if not pool:
                continue
            t_arr = sub_tri_array(sub)
            if not len(t_arr):
                continue
            sid = id(sub)
            sw_col = m.colour if m.kind == "swatch" else None
            pos_arr, _, uv0_arr, *_ = pool_arrays(pool)
            pts_all = pos_arr[t_arr]
            z_sum = pts_all[:, 0, 2] + pts_all[:, 1, 2] + pts_all[:, 2, 2]
            keep = np.flatnonzero(z_sum < 0.0 if front else z_sum > 0.0)
            if not len(keep):
                continue
            pts_k = pts_all[keep]
            if front:
                pts_k = pts_k.copy()
                pts_k[:, :, 2] = -pts_k[:, :, 2]
            e1 = pts_k[:, 1] - pts_k[:, 0]
            e2 = pts_k[:, 2] - pts_k[:, 0]
            areas_k = 0.5 * np.linalg.norm(np.cross(e1, e2), axis=1)
            pts_list = pts_k.tolist()
            areas_list = areas_k.tolist()
            uv_all = (
                None
                if sw_col is not None
                else (None if isinstance(m, TileWrapped) else m.uv_array(uv0_arr)[t_arr[keep]].tolist())
            )
            uv0_list = uv0_arr[t_arr[keep]].tolist() if (sw_col is None and uv_all is None) else None
            for idx_i, k in enumerate(keep.tolist()):
                pts_i = pts_list[idx_i]
                pts = [
                    (pts_i[0][0], pts_i[0][1], pts_i[0][2]),
                    (pts_i[1][0], pts_i[1][1], pts_i[1][2]),
                    (pts_i[2][0], pts_i[2][1], pts_i[2][2]),
                ]
                lb = lamps.light_byte(sub, k) if lamps is not None else 0
                spec = self._backing_spec_for_tri(sid, lb) if lb > 0 else None
                is_emit = (
                    spec is not None
                    and spec.mask_mode < 3
                    and spec.inv_slot_scale > 0.0
                    and (max(spec.glow_rgb_lin) > 0.0 or max(spec.glow_run_rgb_lin) > 0.0)
                    and lb in lb_info
                )
                if is_emit:
                    fn, side = self._cover_lamp_info(lamps, lb_info, sid, k, lb)
                    active_funcs.setdefault(fn, []).append((lb, side, spec, areas_list[idx_i]))
                    gkey = (fn, lb, spec, sw_col)
                else:
                    gkey = (None, 0, None, sw_col)
                if sw_col is not None:
                    uvs = [(0.0, 0.0), (0.0, 0.0), (0.0, 0.0)]
                elif uv_all is not None:
                    u_i = uv_all[idx_i]
                    uvs = [(u_i[0][0], u_i[0][1]), (u_i[1][0], u_i[1][1]), (u_i[2][0], u_i[2][1])]
                else:
                    uvs = triangle_uv(m, uv0_list[idx_i])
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
            ch = func_to_ch.get(fn)
            if ch is not None:
                by_ch.setdefault(ch, []).extend(entries)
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
            ch = func_to_ch.get(fn)
            if ch is None:
                continue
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

    def _convert_texels_batch(self, family: str, rgba: np.ndarray) -> np.ndarray:
        """Vectorized exact equivalent of _convert_texel on an (..., 4) uint8/int array -> (..., 4) uint8."""
        if family in (fm.WHEEL_BLUR, fm.LIGHTS_FH4):
            return rgba.astype(np.uint8, copy=True)
        if family in (fm.LIGHTS_RAW, fm.LIGHTS):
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
        if family in (fm.WHEEL_BLUR, fm.LIGHTS_FH4):
            return r, g, b, a  # wheel ramp and FH4 lens sheet already use the output transfer
        if family in (fm.LIGHTS_RAW, fm.LIGHTS):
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
        if _paint_through(family, r, g, b, a):
            return self.plain  # paint-through body texel
        lum = (r + g + b) / 3
        return r, g, b, max(0, min(255, int((lum - CHASSIS_ALPHA_LUM) * CHASSIS_ALPHA_GAIN)))

    def render(self) -> bytearray:
        """The atlas as RGBA8 (plain paint colour where nothing is placed). Each
        region texel is the box average of the source texels under it, converted
        (_convert_texel); the sums come from a summed-area table."""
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

        buf = bytearray(bytes(self.plain) * (width * height))
        out = np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 4)
        # The converted blocks of the last render, by region, kept while the region and its
        # source texels are the same. Skip hashing & copying on the first render (most atlases
        # are rendered once); populate the cache only if render() is called again.
        kept = getattr(self, "_render_kept", None) or {}
        cache_blocks = bool(getattr(self, "_render_seen", False))
        self._render_seen = True
        self._render_kept = {} if cache_blocks else None
        for family in self.families:
            if not self.regions[family]:
                continue
            sw, sh, src = self.atlases.get(family)
            texels_in = np.frombuffer(src, dtype=np.uint8).reshape(sh, sw, 4)
            digest = hashlib.blake2b(src).digest() if cache_blocks else b""
            for n_region, r in enumerate(self.regions[family]):
                if r.size[0] <= 0 or r.size[1] <= 0:
                    continue
                s = self._scale_of(r)
                cut = self.cutout_colour is not None and (family, n_region) in self.alpha_only
                if cache_blocks:
                    key = (family, n_region, r.src, r.dst, r.size, s, cut, digest)
                    if key in kept:
                        block, cut_mask = kept[key]
                        self._render_kept[key] = kept[key]
                        block = block.copy()
                    else:
                        block, cut_mask = self._render_block(family, r, s, texels_in)
                        self._render_kept[key] = (block.copy(), cut_mask)
                    if cut:
                        block[cut_mask] = self.cutout_colour
                    out[r.dst[1] : r.dst[1] + r.size[1], r.dst[0] : r.dst[0] + r.size[0]] = block
                elif not self._render_block_direct(family, r, s, texels_in, out, cut=cut):
                    block, cut_mask = self._render_block(family, r, s, texels_in)
                    if cut:
                        block[cut_mask] = self.cutout_colour
                    out[r.dst[1] : r.dst[1] + r.size[1], r.dst[0] : r.dst[0] + r.size[0]] = block
        for key, (x0, y0) in self.solids.items():
            out[y0 : y0 + SOLID_CELL, x0 : x0 + SOLID_CELL] = self.solid_colours[key]
        del out
        return buf

    def _render_block_params(self, family: str):
        if family in (fm.WHEEL_BLUR, fm.LIGHTS_FH4):
            return 0, False, 0.0, None, None
        if family in (fm.LIGHTS_RAW, fm.LIGHTS):
            from dsfforza.convert import lamp_shaders

            return 1, False, 0.0, None, lamp_shaders.PWL_TO_SRGB_LUT
        base_fam = fm.base_family(family)
        return (
            2,
            base_fam == fm.NODAMAGE,
            float(self.lift.get(base_fam) or 0.0),
            self.tone.get(base_fam),
            None,
        )

    def _render_block_direct(
        self, family: str, r: Region, s: float, texels_in: np.ndarray, out: np.ndarray, *, cut: bool
    ) -> bool:
        from dsfforza import _accel

        mode, is_nodamage, lift_floor, tone, pwl_lut = self._render_block_params(family)
        fast = _accel.atlas_render_block(
            texels_in,
            r.src[0],
            r.src[1],
            r.size[0],
            r.size[1],
            PAD,
            s,
            mode,
            is_nodamage=is_nodamage,
            lift_floor=lift_floor,
            tone=tone,
            plain_rgba=self.plain,
            pwl_lut=pwl_lut,
            cutout_rgba=self.cutout_colour if cut else None,
            dst_out=out,
            dst_x=r.dst[0],
            dst_y=r.dst[1],
            need_cut_mask=False,
        )
        return fast is not None

    def _render_block(self, family: str, r: Region, s: float, texels_in: np.ndarray):
        """One region's texels for render(), converted (_convert_texel) before the cutout
        colour: (block, the boxes whose mean alpha is under 128)."""
        from dsfforza import _accel

        mode, is_nodamage, lift_floor, tone, pwl_lut = self._render_block_params(family)
        fast = _accel.atlas_render_block(
            texels_in,
            r.src[0],
            r.src[1],
            r.size[0],
            r.size[1],
            PAD,
            s,
            mode,
            is_nodamage=is_nodamage,
            lift_floor=lift_floor,
            tone=tone,
            plain_rgba=self.plain,
            pwl_lut=pwl_lut,
            need_cut_mask=True,
        )
        if fast is not None:
            return fast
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
        block = self._convert_texels_batch(family, mean)
        return block, mean[:, :, 3] < 128

    def _render_texels(self) -> bytearray:
        """render() texel by texel (for layouts past the atlas edge)."""
        width, height = self.size
        out = bytearray(bytes(self.plain) * (width * height))
        for family in self.families:
            if not self.regions[family]:
                continue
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
        if not getattr(self, "_dds_seen", False):
            self._dds_seen = True
            return dds_file(self.render(), *self.size, self.mips, template, self.fourcc)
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


@functools.lru_cache(maxsize=1)
def _srgb_decode_u8_lut() -> np.ndarray:
    return _srgb_decode(np.arange(256, dtype=np.float64) / 255.0)


_MARP_NAME_CACHE: dict[bytes, str] = {}


def material_info(stream, maco: Entry) -> dict:
    """{uid, path, textures (set of UIDs in type-9 params), params (names)}."""
    uid = current(stream, child(maco, "MAHE"))[:8]
    path = current(stream, child(maco, "MATX")).split(b"\0", 1)[0].decode("latin-1")
    textures, names = set(), set()
    name_cache = _MARP_NAME_CACHE
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            data = current(stream, p)
            raw_name = data[:32]
            name = name_cache.get(raw_name)
            if name is None:
                name = raw_name.split(b"\0", 1)[0].decode("latin-1")
                name_cache[raw_name] = name
            names.add(name)
            if name == "g_texDiffuseMap" and struct.unpack_from("<I", data, 48)[0] == 9:
                textures.add(data[32:40])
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


def _with_blur(stream, drsp: Entry, installed: Installed, blur: tuple | None, *, lod1: bool | None = None) -> Installed:
    if blur is not None:
        params = blur[2] if len(blur) > 2 else None
        use_lod1 = blur[3] if len(blur) > 3 else lod1
        uid = blur_disc_material(stream, drsp, blur[0], installed.texture, blur[1], params=params, lod1=use_lod1)
        installed.materials[WHEEL_BLUR_MAT] = uid
        installed.layout[uid] = WHEEL_BLUR_LAYOUT
        installed.optics_order[uid] = 2
    return installed


def _with_wheel_rims(
    stream,
    drsp: Entry,
    installed: Installed,
    wheel_rims: tuple | None,
    *,
    lod1: bool,
) -> Installed:
    if wheel_rims is not None:
        source, specs, prefix = wheel_rims
        uids = add_wheel_rims(stream, drsp, source, installed.texture, specs, prefix, lod1=lod1)
        installed.materials.update(uids)
        installed.layout.update(dict.fromkeys(uids.values(), WHEEL_RIM_LAYOUT))
        for u in uids.values():
            installed.optics_order[u] = 0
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
    decals: dict = field(default_factory=dict)

    @staticmethod
    def _split_tri_mask(mask: np.ndarray, ks, true_uid: bytes, false_uid: bytes) -> dict[bytes, object]:
        if ks is None:
            if not len(mask):
                return {}
            t_ks, f_ks, first_true = np.flatnonzero(mask), np.flatnonzero(~mask), bool(mask[0])
        else:
            k_arr = np.asarray(ks, dtype=np.int64)
            if not len(k_arr):
                return {}
            sel = mask[k_arr]
            t_ks, f_ks, first_true = k_arr[sel], k_arr[~sel], bool(sel[0])
        order = ((true_uid, t_ks), (false_uid, f_ks)) if first_true else ((false_uid, f_ks), (true_uid, t_ks))
        return {uid: arr for uid, arr in order if len(arr)}

    def sub_tri_materials(self, section, sub, material: bytes, lamps, ks=None) -> dict[bytes, object] | None:
        """Per-triangle material routing for the rare subsections whose triangles map to >1
        material UID without slicing geometry: (a) triangle-split trim/decal routes,
        (b) dual-end `lights_glass` covers (3 cars) and (c) backing/glass subsections whose
        triangles span >1 DSF `(b3, b2)` `BackingSpec`."""
        sid = id(sub)
        route = self.decals.get(sid)
        if route is not None and route.coarse is not None and route.coarse.any() and not route.coarse.all():
            from dsfforza.convert.decals import PREFIX

            coarse_uid = self.installed.materials[PREFIX + route.name + ".coarse"]
            return self._split_tri_mask(route.coarse, ks, coarse_uid, material)
        if route is not None and not route.selected.all():
            from dsfforza.convert.dsf_common import PAINT, PAINT_LOD1

            paint = PAINT_LOD1 if self._lod1 else PAINT
            return self._split_tri_mask(route.selected, ks, material, paint)
        dual = self.texturing.optics_cov_dual_end.get(sid)
        if dual is not None:
            f_uid = self.installed.materials.get(f"{OPTICS_COV_TEX_PREFIX}{dual[0]}")
            r_uid = self.installed.materials.get(f"{OPTICS_COV_TEX_PREFIX}{dual[1]}")
            if f_uid is not None and r_uid is not None and f_uid != r_uid:
                from dsfforza.formats.carbin import pool_arrays, sub_tri_array

                t_arr = sub_tri_array(sub)
                k_arr = np.arange(len(t_arr), dtype=np.int64) if ks is None else np.asarray(ks, dtype=np.int64)
                if not len(k_arr):
                    return {}
                pos = pool_arrays(section.vertices_for(sub))[0]
                t_sel = t_arr[k_arr]
                cz = (pos[t_sel[:, 0], 2] + pos[t_sel[:, 1], 2] + pos[t_sel[:, 2], 2]) / 3.0
                is_rear = cz > 0.0
                r_ks = k_arr[is_rear]
                f_ks = k_arr[~is_rear]
                order = ((r_uid, r_ks), (f_uid, f_ks)) if bool(is_rear[0]) else ((f_uid, f_ks), (r_uid, r_ks))
                return {uid: arr for uid, arr in order if len(arr)}
        lb_kinds = self.texturing.optics_sub_lb_map.get(sid)
        if lb_kinds is not None and lamps is not None:
            ks_iter = range(len(sub.triangles())) if ks is None else ks
            by_mat: dict[bytes, list[int]] = {}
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
        if route := self.decals.get(id(sub)):
            from dsfforza.convert.decals import PREFIX

            name = route.name + ".coarse" if route.coarse is not None and route.coarse.all() else route.name
            return self.installed.materials[PREFIX + name]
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
        if route := self.decals.get(id(sub)):
            if route.regions is not None:
                return lambda k, _raw: (route.uv[k].tolist(), tuple(route.regions[k].tolist()))
            return lambda k, _raw: (route.uv[k].tolist(), "decal")
        return self.texturing.sub_uv_fn(section, sub)

    def sub_uv_batch(self, section, sub, k_arr, raw_uv0):
        if route := self.decals.get(id(sub)):
            if route.regions is not None:
                offsets, tag_ids = np.unique(route.regions[k_arr], axis=0, return_inverse=True)
                return None, route.uv[k_arr], tag_ids.reshape(-1), list(map(tuple, offsets))
            return None, route.uv[k_arr], None, ("decal",)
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
    wheel_rims_ext,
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
    _with_wheel_rims(stream, ext_drsp, ext, wheel_rims_ext, lod1=True)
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


def _install_wheel_blur_order(installed: Installed, t: Texturing, *, lod1: bool) -> None:
    if not getattr(t, "wheel_blur_enabled", False):
        return
    from dsfforza.convert.dsf_common import SPOKE_DISC, SPOKE_DISC_LOD1, WHEEL_BLUR_SHARED, WHEEL_BLUR_SHARED_LOD1

    installed.optics_order.setdefault(WHEEL_BLUR_SHARED_LOD1 if lod1 else WHEEL_BLUR_SHARED, 0)
    installed.optics_order.setdefault(SPOKE_DISC_LOD1 if lod1 else SPOKE_DISC, 2)


def _wheel_rims_arg(t: Texturing, blur_materials: dict, seed: bytes, n: int, xor: int):
    specs = getattr(t, "wheel_rim_specs", None)
    if not specs:
        return None
    source = blur_materials.get(WHEEL_RIM_TEMPLATES[n]) or blur_materials.get(SPOKE_DISC_MATERIALS[n])
    if source is None:
        return None
    return (source, specs, seed[:3] + bytes([seed[3] ^ xor]))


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
    shared_rim=None,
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
            tuple(id(s) for s in shared_rim) if shared_rim is not None else (),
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
            native_decals=True,
            native_optics=use_native_optics,
        )
        t.plan(sections, set(lods), wheels=wheels, wheel_blur=use_blur, shared_rim=shared_rim)
        if tex_key is not None:
            retry_cache[tex_key] = t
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
        return (source, uid, t.wheel_blur_params, n == 1)

    full = install_full(
        stream,
        full_drsp,
        dds,
        gloss=t.gloss_materials,
        gloss_prefix=seed[:3] + bytes([seed[3] ^ 0x3C]),
        blur=blur(0, 0x5B),
    )
    _with_wheel_rims(stream, full_drsp, full, _wheel_rims_arg(t, blur_materials, seed, 0, 0x4A), lod1=False)
    _install_wheel_blur_order(full, t, lod1=False)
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
        _wheel_rims_arg(t, blur_materials, seed, 1, 0x4B),
        ext_glass_tpl,
        host,
        use_native_optics=use_native_optics,
        defer_dds=defer_dds,
    )
    if ext_binding is not None:
        _install_wheel_blur_order(ext_binding.installed, t, lod1=True)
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


def alpha_tested_needle(info: dict) -> bool:
    """_Dials tests alpha at 0.5. The Volt's _Digital_Dials declares the same
    parameter but its shader does not test it (research/cockpit.md, Digital displays)."""
    path = info.get("path", "").lower()
    return (
        path.endswith("_dials.matxml")
        and not path.endswith("_digital_dials.matxml")
        and "g_hAlphaTestRefValue" in info.get("params", ())
    )


class AlphaTestTexture(NamedTuple):
    """Same tuple as decode_dds, sampled with _Dials' alpha test."""

    width: int
    height: int
    rgba: bytearray


def preview_texture(textures, info):
    tex = textures.get(next(iter(info["textures"]))) if info and info["textures"] else None
    if tex and alpha_tested_needle(info):
        tex = AlphaTestTexture(*tex)
    return tex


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
        tex = preview_texture(textures, info)
        if info and info["textures"] and tex is None:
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

        alpha_test = isinstance(tex, AlphaTestTexture)

        def pixel(w0: float, w1: float, w2: float) -> bytes | None:
            u = w0 * uvs[0][0] + w1 * uvs[1][0] + w2 * uvs[2][0]
            t = w0 * uvs[0][1] + w1 * uvs[1][1] + w2 * uvs[2][1]
            o = ((min(th - 1, max(0, int(t * th)))) * tw + min(tw - 1, max(0, int(u * tw)))) * 4
            if alpha_test and trgba[o + 3] < 128:
                return None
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
