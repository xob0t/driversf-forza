"""Wheel swatches, rim and blur disc shading, colour transforms and radial ramps."""

from __future__ import annotations

import functools
from dataclasses import dataclass

import numpy as np

from dsfforza.convert import forza_materials as fm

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


@functools.lru_cache(maxsize=1)
def _srgb_decode_u8_lut() -> np.ndarray:
    return _srgb_decode(np.arange(256, dtype=np.float64) / 255.0)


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


# Atlas weight of the wheel texture against nodamage/Lights (DSF texels per
# wheel.xds texel = WHEEL_WEIGHT x the atlas's uniform scale, at most 1). A
# wheel.xds bigger than WHEEL_TEXELS (512² on the Veyron and 300C; 256² on 36 of
# the 40 testdrive cars, 128² on two) is weighted down to that size, so one
# detailed wheel doesn't shrink the rest of the car's atlas (the Veyron's
# nodamage scale went from 0.59 to 0.49 without it).
WHEEL_WEIGHT = 1.0
WHEEL_TEXELS = 256
