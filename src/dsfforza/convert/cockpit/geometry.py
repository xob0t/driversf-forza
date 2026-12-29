"""The Forza cockpit's geometry: section names and constants, vector helpers, the steering
wheel and gauge fits, their calibration, the eye and the display faces."""

from __future__ import annotations

import itertools
import math
import re
import sqlite3
import struct
from dataclasses import dataclass, field
from pathlib import Path

from dsfforza.convert._geom import (
    vec_add as _add,
)
from dsfforza.convert._geom import (
    vec_cross as _cross,
)
from dsfforza.convert._geom import (
    vec_dot_sum as _dot,
)
from dsfforza.convert._geom import (
    vec_norm_sum as _norm,
)
from dsfforza.convert._geom import (
    vec_scale as _scale,
)
from dsfforza.convert._geom import (
    vec_sub as _sub,
)
from dsfforza.formats import carbin

# Forza CameraSettings.ini (FM4 Media/Camera/CameraSettings.ini, FH1 media/camera.zip):
# Driver\DefaultOffsetFromSteeringWheel{X,Y,Z}, used by CCamDriver::vt[28]
# (FM4 0x8267cf18, FH1 0x8284ce80) when all seven cockpit CameraOverrides fields are zero.
DEFAULT_EYE_OFFSET = (0.0, 0.21, -0.51)
INTERIOR_MASK = 64
STEERING_MARKER_ROLE = 0x2F
GAUGE_IDS = {"speed": 2, "tach": 1}  # Forza needle family -> DSF gauge id (FUN_00891670)
# Needle angle (degrees) = gauge-table u32 x input; the input is rpm x 0.0002
# for the tachometer and mph x 0.0125 for the speedometer (FUN_00891670), so
# the u32 is degrees per GAUGE_UNITS[family] (rpm or mph).
GAUGE_UNITS = {"tach": 5000.0, "speed": 80.0}
MPH_PER_MS = 2.23704  # DAT_00DE2EB4: the speedometer's m/s -> mph
SPEED_DIAL_PARAM, SPEED_FLOOR_PARAM = 605, 606  # VO3D: speedometer clamp (mph), default 255 / 0
# Forza CCarDynamics::GetMaxSpeed aero drag conversion (FM4 0x8281e82c..0x8281e854;
# constants 0x82000fd4, 0x820cfa88, 0x820cfa80) and float32(1/3) exponent (FM4 0x82001480).
FORZA_DRAG_K = 0.01 * 9.806650161743164 * 0.0002223948516610489
FORZA_AERO_EXP = struct.unpack(">f", struct.pack(">f", 1.0 / 3.0))[0]
# Forza boost gauge constants (confirmed-static, FM4 / FH1 default.xex):
# CCar::UpdatePresentation (FM4 0x82344ce8/0x82344d74/0x82344d94, FH1 0x824d5e80/0x824d5f0c/0x824d5f2c)
# subtracts standard atmospheric pressure 14.7 psi (FM4 0x82008db0 / 0x820cf79c, FH1 0x822368a4)
# from absolute intake pressure; at idle (throttle = 0), both CTurbo::Update (FM4 0x82305eb8,
# FH1 0x82d2bad4) and CSupercharger::Update (FM4 0x82305ca4..0x82305cf0, reading 3.675 loaded at
# FM4 0x8281a004 / FH1 0x82d26974 and stored via stfs to CEngine+0x73c at FM4 0x8281a094 and
# CEngine+0x740 at FH1 0x82d26a04) drive intake pressure to 3.675 psi (0.25 atm -> -11.025 psi gauge).
FORZA_ATMOS_PSI = 14.7
FORZA_IDLE_INTAKE_PSI = 3.675
# Forza turbo/SC DB loaders (FM4 0x8289ea44, 0x8289eae0): forced induction is disabled when
# |MaxScale - 1.0| < 0.001 (FM4 0x82000f7c).
FORZA_FI_EPS = 0.001


# Forza digital readouts: a shader picks the digits. UV0 through the
# subsection's first transform lands on the label sheet the digits come from;
# through the second transform (the uv1 slot of uv_transform) it lands on
# the display's own face where there is one: the S2000's whole cluster (bar
# tachometer, scale, temperature and fuel marks), the LFA's central dial, the
# 370Z's LCD panels (research/cockpit.md, "Digital clusters"). Such faces are
# drawn textured (DISPLAY_FACE); the rest as a blank display.
DIGITAL_TECHNIQUES = {"digital_gauge"}
# Confirmed-static (FH1 cockpit_digital_gauge PS 0x9f250, FM4 PS 0x25cdc): samples only
# digitalGaugeSampler (runtime Dash_<car>.bsg render target cleared to (0, 0, 0, 0),
# multiplied by DigitalGaugeScale = 0.09, no base colour in interior_LOD0). Unlit or
# undriven digital_gauge faces therefore evaluate to linear (0, 0, 0) -> (0, 0, 0, 255).
DISPLAY_COLOUR = (0, 0, 0, 255)
DISPLAY_FACE = "digital_gauge_face"  # renamed subsection: classify_cockpit -> textured, interior_LOD0
# A face mapping is a real picture of the display when it is undistorted
# (median ratio of the UV map's singular values) and at least as dense as a
# coarse cabin texture (UV units per metre; cabins run 3 to 9). Elsewhere the
# second transform is a swatch (under 0.15 per metre) or a stretched strip
# (anisotropy 17 to 320).
FACE_MAX_ANISOTROPY = 2.0
FACE_MIN_DENSITY = 1.0
# Confirmed-static (FH1 ps 0xf5490, FM4 ps 0x1c9cc CTAB; Normal.xml <missing> omits BlackColor):
# CCarBodyModel fallback technique `missing` uses compiled CTAB default (0.001, 0.001, 0.001) linear
# (linear_to_srgb(0.001) * 255 = 3.29 -> (3, 3, 3, 255)).
MISSING_BLACK_LINEAR = (0.001, 0.001, 0.001)
MISSING_BLACK_RGBA = (3, 3, 3, 255)
# Fallback flat colours for synthetic converter pod geometry (`dsf_dial_display`/`dsf_dial_bezel`)
# and untextured placeholders with no finite UV mapping (`FLAT_DEFAULT` -> `missing` fallback).
# Real Forza cabin/outside trims derive their flat colour from Forza's shaders,
# Normal.xml / ShaderSettings.xml, Shared.zip means, car `wood.xds`, and
# interior_LOD0/nodamage_LOD0 texels (`derived_flat_colour`); mirror glass and tiling
# chrome use DSF's shared chrome. The #507 audit found no real FLAT_DEFAULT
# hits across 1,480 cars. Label cutouts now use FORZA_Decal_LOD1 in kind 1.
# TODO(fit, #505): dsf_dial_bezel (synthetic converter pod housing alongside POD_BEZEL = 0.006).
FLAT_COCKPIT = [
    (re.compile(r"^dsf_dial_display$"), DISPLAY_COLOUR),  # a virtual display's screen (pod_display)
    (re.compile(r"^dsf_dial_bezel$"), (30, 30, 32, 255)),  # ... and its housing
]
FLAT_DEFAULT = MISSING_BLACK_RGBA
VIRTUAL_ONLY_FLAT = {r"^dsf_dial_display$", r"^dsf_dial_bezel$"}  # only where a wheel display moved (pod_display)
# Confirmed-static (150-vehicle audit of out/vanilla/Install/dngvehicles.sp, 147 kind-1
# interiors): 145/147 use GLOBAL_Chassis_LOD1 (10122b9653b14e2a, stride 32, flag 5); the
# other 2 (Fire_Truck, VW_Camper_1965) have no exterior paint in kind 1.
INTERIOR_PAINT = bytes.fromhex("10122b9653b14e2a")
# Confirmed-static (147/147 vanilla kind-1 interiors): rearview and side mirror glass use
# GLOBAL_Chassis_Chrome (00128338d7fd1027, stride 32, flag 5, dynamic cubemap reflection)
# at UV0 u=0.956..0.973, v=0.770..0.867 (forza2dsf.CHROME_UV = (0.9536, 0.8135)).
INTERIOR_MIRROR = bytes.fromhex("00128338d7fd1027")
# Confirmed-static (Forza Shared.zip ShaderSettings/Normal.xml + FH1/FM4 shaders_v16.fxobj):
# cabin atlas shaders (cockpit_plastic, cockpit_leather, cockpit_cloth, cockpit_solid,
# cockpit_stitching) multiply interior_LOD0 by PaintScale = 0.50; cockpit_mottled
# (FH1 0xa8dd0, FM4 0x2c274) uses CockpitPlasticPaintScale = 0.35; cockpit_bump_stitching
# (FH1 0xa5148, FM4 0x29fb4) multiplies interior_LOD0 by StitchColor = (0.7, 0.7, 0.7);
# cockpit_wood (FH1 0xac154, FM4 0x2d740) multiplies wood.xds by PaintScale = 0.25.
CABIN_BASE_PAINT_SCALE = 0.50
MOTTLED_PAINT_SCALE = 0.35
# Confirmed-static (FH1 0xa5148 / FM4 0x29fb4 CTAB; absent from Normal.xml in both games):
# Forza runs srgb_to_linear only on ShaderSettings XML vector parameters (FH1 0x82c44740 ->
# 0x8244d220, FM4 0x8285cfd0 -> 0x82346b90, research/forza-lenses-re.md section 7), so the
# compiled CTAB default (0.7, 0.7, 0.7) is already in linear shader space.
STITCH_COLOR_LINEAR = (0.7, 0.7, 0.7)
WOOD_PAINT_SCALE = 0.25
# Confirmed-static (FH1 0xa41a0 / FM4 0x28f3c + Shared.zip/ShaderSettings/Normal.xml +
# Shared.zip/textures.xml + clouds_s_LOD0.xds, fetch dword 0x810000FE):
# cockpit_suede multiplies interior_LOD0 by DiffuseColorMultiply (Normal.xml 1.0) and
# MottleLight + (MottleDark - MottleLight) * PWL(CloudsSampler.r); both games' Normal.xml
# set MottleLight = 0.52 and MottleDark = 0.05 (superseding CTAB 0 / 1), and clouds_s_LOD0.xds
# has Xenos PWL red-channel mean 0.40501713 -> default scale 0.329642 / 0.50 = 0.659284.
SUEDE_DIFFUSE_MULTIPLY = 1.0
SUEDE_MOTTLE_LIGHT = 0.52
SUEDE_MOTTLE_DARK = 0.05
SUEDE_CLOUDS_LIN = 0.40501713
# Confirmed-static (FH1/FM4 shaders_v16.fxobj + Shared.zip ShaderSettings/Normal.xml):
# diffuse scale parameter and default for cabin car-atlas shaders (applied relative to
# CABIN_BASE_PAINT_SCALE = 0.50 used by textured interior_LOD0 subsections).
CABIN_PAINT_SCALE: dict[str, tuple[str, float]] = {
    "mottled": ("CockpitPlasticPaintScale", MOTTLED_PAINT_SCALE),  # FH1 0xa8dd0, FM4 0x2c274
    "plastic": ("CockpitPlasticPaintScale", CABIN_BASE_PAINT_SCALE),  # FH1 0xa0f84
    "leather": ("PaintScale", CABIN_BASE_PAINT_SCALE),  # FH1 0xa2b14
    "cloth": ("PaintScale", CABIN_BASE_PAINT_SCALE),  # FH1 0xa8890
    "solid": ("PaintScale", CABIN_BASE_PAINT_SCALE),  # FH1 0xaba4c
    "stitching": ("PaintScale", CABIN_BASE_PAINT_SCALE),  # FH1 0xa321c, FM4 0x27ec0
    "metal": ("PaintScale", 0.002),  # FH1 0xa76f0, FM4 0x2b3a4 (Normal.xml 0.002)
    "metal2": ("PaintScale", 0.010),  # FH1 0xa7fc0, FM4 0x2b3a4 (Normal.xml 0.010)
    "rubber": ("PaintScale", CABIN_BASE_PAINT_SCALE),
    "reflector": ("PaintScale", CABIN_BASE_PAINT_SCALE),
    "bump_leather": ("CockpitPaintScale", CABIN_BASE_PAINT_SCALE),  # FH1 0xa48c4
    "bump_leather2": ("CockpitPaintScale", CABIN_BASE_PAINT_SCALE),
    "bump_leather3": ("CockpitPaintScale", CABIN_BASE_PAINT_SCALE),
    "bump_plastic": ("CockpitPaintScale", 0.30),  # FH1 0xa3924
    "bump_plastic2": ("CockpitPaintScale", CABIN_BASE_PAINT_SCALE),
    "bump_plastic3": ("CockpitPaintScale", 0.30),
}
# Confirmed-static (Normal.xml + FH1/FM4 shaders_v16.fxobj + Shared.zip/textures.xml):
# procedural / shared-texture shaders with no car-atlas diffuse fetch. XML RGBs are sRGB 0..1;
# compiled FXL CTAB defaults absent from Normal.xml (cockpit_carbon_fiber_no_env) are linear.
CARBON_FIBER_COLORS = ((0.05, 0.05, 0.05), (0.10, 0.10, 0.10))  # cockpit_carbon_fiber, carbon_fiber{,2,3}
CARBON_FIBER2_COLORS = ((0.20, 0.20, 0.20), (0.30, 0.30, 0.30))  # cockpit_carbon_fiber{2,3} (Normal.xml)
# Confirmed-static (FH1 0xaca1c/0xad508, FM4 0x2e078, verified to 2.2e-16 via xenos.Machine):
# carbonFiber.xds (64x64 DXT5) splits pixels 50/50 on alpha >= 0.5 (2048/4096 tangent T,
# 2048/4096 bitangent B); direct diffuse uses lerp(c1, c2, 0.5 + 0.5*(V.w)) (mean 0.5 over
# the 50/50 weave halves and symmetric tangent azimuths), while ambient uses c1 alone.
# Exact full-sphere projected-area (N.V > 0) L2 projection onto a single flat diffuse albedo
# (L_amb + L_dir) * c_eff in DSF ClearDay lighting (paint._DSF_SUN_LUM, _DSF_AMB_MID,
# _DSF_AMB_HALF, _DSF_SUN_DIR . _DSF_AMB_AXIS; research/cockpit.md) gives:
#   w2 = 0.5 * (E[L_amb * L_dir] + E[L_dir^2]) / E[(L_amb + L_dir)^2] = 0.36585913 (R^2 = 0.914).
CARBON_FIBER_MIX = 0.36585913
UNICOLOR_CARBON_COLOR = (0.10, 0.10, 0.10)  # cockpit_unicolor_carbon_fiber (Normal.xml, sRGB)
CARBON_NO_ENV_LINEAR = (0.20, 0.20, 0.20)  # cockpit_carbon_fiber_no_env CTAB (FH1 0xb0194 / FM4 0x30468, linear)
HEADLINER_COLOR = (0.24, 0.24, 0.24)  # cockpit_headliner (FH1 0xa9530, FM4 0x2ca5c)
BLACK_COLOR = (0.20, 0.20, 0.20)  # black (FH1 0x8adf4, FM4 0x1c9cc)
RUBBER_TRIM_COLOR = (0.15, 0.15, 0.15)  # rubber_trim (FH1 0x89034, FM4 0x1c1a0)
# Confirmed-static (FH1 PS 0xd9050, FM4 PS 0x3ad10 + Shared.zip/textures.xml +
# bumper_frame.xds: 512x512 DXT1, fetch dword 0x840000FE = Xenos PWL gamma RGB,
# byte-identical in FH1 and FM4, SHA-256 e015fc86...): BumperFrameSampler linear
# mean [0.119136, 0.119537, 0.119382] -> sRGB (97, 97, 97, 255); Normal.xml and
# all car ShaderSettings.xml supply no diffuse colour or scale parameter.
BUMPER_FRAME_COLOR = (97, 97, 97, 255)
GRILLE_COLOR = (0.80, 0.80, 0.80)  # grille{1,2}{,_alpha} (Normal.xml, sRGB)
# Confirmed-static (FH1 & FM4 Shared.zip/textures.xml): Grille1Sampler -> grille1_alpha.xds,
# Grille2Sampler -> grille2_alpha.xds (64x64 DXT5, fetch dword 0x810000FE: Xenos PWL gamma RGB
# and raw alpha, identical in both games; *_s_LOD0.xds are SuperLOD Grille*DiffuseSampler).
# Alpha variants emit sqrt(linear) with SRCALPHA blend, so compositing over a black cavity and
# returning to linear light gives mean(PWL(rgb) * alpha^2); opaque variants emit alpha = 1.
GRILLE_TEXEL_LIN: dict[str, tuple[float, float, float]] = {
    "grille1": (0.028846, 0.030107, 0.028846),  # FH1 0xd7ae0, FM4 0x391a0
    "grille1_alpha": (0.025726, 0.026222, 0.025726),  # FH1 0xd803c, FM4 0x39888
    "grille2": (0.012115, 0.012418, 0.012115),  # FH1 0xd8598, FM4 0x39f58
    "grille2_alpha": (0.011136, 0.011246, 0.011136),  # FH1 0xd8af4, FM4 0x3a640
}
# Detail techniques whose UVs run along thin strips or noise tiles of the
# atlas (stitching lines, mottled plastic): at the cockpit atlas's scale they
# smear into neighbouring cells (white blocks on the Raptor's wheel, a
# speckled band under the M5's cluster). Also `wood` (cockpit_wood, FH1 0xac154 /
# FM4 0x2d740: samples CockpitWoodSampler = wood.xds, never interior_LOD0 or
# nodamage_LOD0, even when its UVs stay inside [0, 1]). Drawn flat in their
# derived Forza colour.
FORCE_FLAT = re.compile(
    r"^(mottled|bump_stitching|stitching|wood|dsf_dial_display|dsf_dial_bezel)$",
    re.I,
)
DASHBOARD_INSTRUMENT = 0x75FAD367  # VDCL name hash of the needle buffers' semantic 8 (u, v, gauge id, 0)

_SHADER_TOKEN = re.compile(r"<!--.*?-->|<\s*(/?)\s*([A-Za-z_][\w.]*)([^<>]*?)(/?)\s*>", re.S)
_SHADER_ATTR = re.compile(r'([A-Za-z_]\w*)\s*=\s*"([^"]*)"')


def flat_colour(technique: str) -> tuple[int, int, int, int]:
    return next((c for pattern, c in FLAT_COCKPIT if pattern.search(technique)), FLAT_DEFAULT)


def parse_shader_colours(car_dir: Path | None) -> dict[str, dict[str, tuple[float, float, float]]]:
    """Read RGB colour parameters (`r`, `g`, `b` in sRGB 0..1) from the car's ShaderSettings.xml
    as `{technique (lower): {param: (r, g, b)}}`; `{}` if absent."""
    if car_dir is None or not Path(car_dir).is_dir():
        return {}
    path = next((p for p in Path(car_dir).iterdir() if p.name.lower() == "shadersettings.xml"), None)
    if path is None:
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    out: dict[str, dict[str, tuple[float, float, float]]] = {}
    stack: list[str] = []
    for m in _SHADER_TOKEN.finditer(text):
        if m.group(0).startswith("<!--"):
            continue
        close, name, attrs, selfclose = m.groups()
        if close:
            if stack and stack[-1] == name.lower():
                stack.pop()
            continue
        values = dict(_SHADER_ATTR.findall(attrs))
        if selfclose or values:
            if len(stack) >= 2 and all(c in values for c in "rgb"):
                try:
                    rgb = (float(values["r"]), float(values["g"]), float(values["b"]))
                except ValueError:
                    continue
                if all(math.isfinite(c) for c in rgb):
                    out.setdefault(stack[-1], {})[name] = rgb
            continue
        stack.append(name.lower())
    return out


def _srgb_byte(lin: float) -> int:
    from dsfforza.convert.paint import linear_to_srgb

    return max(0, min(255, round(linear_to_srgb(max(0.0, min(1.0, lin))) * 255)))


def _rgb_param(
    colours: dict[str, dict[str, tuple[float, float, float]]],
    techniques: tuple[str, ...],
    param: str,
    default: tuple[float, float, float],
) -> tuple[float, float, float]:
    for t in techniques:
        hit = colours.get(t, {}).get(param)
        if hit is not None:
            return hit
    return default


def _scalar_param(
    settings: dict[str, dict[str, float]],
    techniques: tuple[str, ...],
    param: str,
    default: float,
) -> float:
    for t in techniques:
        hit = settings.get(t, {}).get(param)
        if hit is not None:
            return hit
    return default


def _sample_subsection_rgb(
    section: carbin.Section,
    sub: carbin.SubSection,
    atlases,
    classifier,
) -> tuple[float, float, float] | None:
    """Mean sRGB (0..255) of `sub`'s own Forza atlas texels at triangle corners and
    centroids (wrapping UVs mod 1 for tiling subsections, clamping [0, 1] otherwise).
    Returns None when the subsection has no finite UV mapping (e.g. Turn 10 empty-slot
    `<section>_LOD<n>` placeholder meshes with m_UVOffsetScale = (FLT_MAX, -inf), or NaN)."""
    from dsfforza.convert import forza_materials as fm

    if atlases is None:
        return None
    m = fm.resolve(section, sub, classifier)
    if m.family is None or not all(math.isfinite(c) for c in m.uv_transform):
        return None
    try:
        w, h, rgba = atlases.get(m.family)
    except (FileNotFoundError, KeyError, ValueError):
        return None
    import numpy as np

    pool = section.vertices_for(sub)
    t_arr = carbin.sub_tri_array(sub)
    if not len(t_arr):
        return None
    uv = m.uv_array(carbin.pool_arrays(pool)[2])[t_arr]  # (T, 3, 2)
    centre = (uv[:, 0, :] + uv[:, 1, :] + uv[:, 2, :]) / 3.0
    pts_uv = np.concatenate((uv.reshape(-1, 2), centre), axis=0)
    finite = np.isfinite(pts_uv[:, 0]) & np.isfinite(pts_uv[:, 1])
    if not finite.any():
        return None
    u = pts_uv[finite, 0]
    v = pts_uv[finite, 1]
    if m.kind == "tiling":
        cu = np.mod(u, 1.0)
        cv = np.mod(v, 1.0)
    else:
        cu = np.minimum(1.0, np.maximum(0.0, u))
        cv = np.minimum(1.0, np.maximum(0.0, v))
    xs = np.clip((cu * w).astype(np.int64), 0, w - 1)
    ys = np.clip((cv * h).astype(np.int64), 0, h - 1)
    px = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
    sampled = px[ys, xs, :3]
    n = len(sampled)
    return (
        int(sampled[:, 0].sum(dtype=np.int64)) / n,
        int(sampled[:, 1].sum(dtype=np.int64)) / n,
        int(sampled[:, 2].sum(dtype=np.int64)) / n,
    )


def _scale_srgb_rgb(rgb: tuple[float, float, float], scales: tuple[float, float, float]) -> tuple[int, int, int, int]:
    from dsfforza.convert.paint import srgb_to_linear

    return (
        _srgb_byte(srgb_to_linear(rgb[0] / 255.0) * scales[0]),
        _srgb_byte(srgb_to_linear(rgb[1] / 255.0) * scales[1]),
        _srgb_byte(srgb_to_linear(rgb[2] / 255.0) * scales[2]),
        255,
    )


def _carbon_flat_colour(
    tech: str,
    cc: dict[str, dict[str, tuple[float, float, float]]],
    *,
    outside: bool,
) -> tuple[int, int, int, int]:
    """Forza-derived RGBA for carbon_fiber* shaders with exact per-technique defaults
    and no cross-leakage between exterior and cockpit ShaderSettings overrides."""
    from dsfforza.convert.paint import srgb_to_linear

    key = tech if outside else f"cockpit_{tech}"
    own = cc.get(key, {})
    if "carbon_fiber_no_env" in tech:
        # Single diffuse colour, no CarbonFiberDiffuseSampler; absent from Normal.xml so
        # compiled CTAB default (0.2, 0.2, 0.2) is linear while XML overrides are sRGB.
        if "CarbonFiberDiffuseColor" in own:
            return tuple(max(0, min(255, round(c * 255))) for c in own["CarbonFiberDiffuseColor"]) + (255,)
        return tuple(_srgb_byte(c) for c in CARBON_NO_ENV_LINEAR) + (255,)
    if "unicolor_carbon_fiber" in tech:
        rgb = own.get("CarbonFiberDiffuseColor", UNICOLOR_CARBON_COLOR)
        return tuple(max(0, min(255, round(c * 255))) for c in rgb) + (255,)
    defaults = (
        CARBON_FIBER2_COLORS if (not outside and tech in ("carbon_fiber2", "carbon_fiber3")) else CARBON_FIBER_COLORS
    )
    c1 = own.get("CarbonFiberDiffuseColor", defaults[0])
    c2 = own.get("CarbonFiberDiffuseColor2", defaults[1])
    return tuple(
        _srgb_byte((1.0 - CARBON_FIBER_MIX) * srgb_to_linear(a) + CARBON_FIBER_MIX * srgb_to_linear(b))
        for a, b in zip(c1, c2)
    ) + (255,)


def _procedural_flat_colour(
    tech: str,
    ss: dict[str, dict[str, float]],
    cc: dict[str, dict[str, tuple[float, float, float]]],
    *,
    outside: bool,
    wood_lin: tuple[float, float, float] | None,
) -> tuple[int, int, int, int] | None:
    """Forza-derived RGBA for procedural / shared-texture shaders with no car-atlas diffuse
    fetch in shaders_v16.fxobj; None for car-atlas shaders."""
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert.paint import srgb_to_linear

    if "carbon_fiber" in tech:
        return _carbon_flat_colour(tech, cc, outside=outside)
    if tech == "headliner":
        rgb = _rgb_param(cc, ("cockpit_headliner",), "CockpitHeadlinerColor", HEADLINER_COLOR)
        return tuple(max(0, min(255, round(c * 255))) for c in rgb) + (255,)
    if tech.startswith("black_glass"):
        # Confirmed-static (FH1 0x956e8 / 0x95e20): black_glass has no base sampler and no
        # diffuse term (pure black diffuse beneath env reflection + Phong specular).
        return (0, 0, 0, 255)
    if tech in ("bottom", "bottom_2"):
        # Confirmed-static (FH1 0x81b48): bottom reads BottomColor (default 0, no baseSampler).
        rgb = _rgb_param(cc, (tech,), "BottomColor", (0.0, 0.0, 0.0))
        return tuple(max(0, min(255, round(c * 255))) for c in rgb) + (255,)
    if tech == "black":
        rgb = _rgb_param(cc, ("black",), "BlackColor", BLACK_COLOR)
        return tuple(max(0, min(255, round(c * 255))) for c in rgb) + (255,)
    if tech == "missing" or tech in fm.BODY_WHEEL_BLUR_TECHNIQUES or (outside and "wood" in tech):
        # Outside `wood` (e.g. FH1 FER_F40_87 a_pillar:wood, 3,956 tris): LOD-0 remapper
        # (FH1 0x82da03d0 / FM4 0x828f9c30) leaves outside sections un-prefixed (`wood`),
        # which does not exist in shaders_v16.fxobj, so Forza falls back to `missing`.
        own_missing = cc.get("missing", {}).get("BlackColor")
        if own_missing is not None:
            return tuple(max(0, min(255, round(c * 255))) for c in own_missing) + (255,)
        return tuple(_srgb_byte(c) for c in MISSING_BLACK_LINEAR) + (255,)
    if tech.startswith("rubber_trim"):
        rgb = _rgb_param(cc, (tech,), "DiffuseColor", RUBBER_TRIM_COLOR)
        return tuple(max(0, min(255, round(c * 255))) for c in rgb) + (255,)
    if tech == "bumper_frame":
        return BUMPER_FRAME_COLOR
    if tech in GRILLE_TEXEL_LIN:
        gcol = _rgb_param(cc, (tech,), "GrilleColor", GRILLE_COLOR)
        t_lin = GRILLE_TEXEL_LIN[tech]
        return tuple(_srgb_byte(tl * srgb_to_linear(c)) for tl, c in zip(t_lin, gcol)) + (255,)
    if "wood" in tech:
        if wood_lin is not None:
            ps = _scalar_param(ss, ("cockpit_wood",), "PaintScale", WOOD_PAINT_SCALE)
            k = ps / CABIN_BASE_PAINT_SCALE
            return tuple(_srgb_byte(c * k) for c in wood_lin) + (255,)
        # Confirmed-static (FH1 cockpit_wood PS 0xac154, FM4 PS 0x2d740 + Shared.zip textures.xml):
        # CockpitWoodSampler loads %CARFOLDER%/wood.xds with no shared fallback; when a car zip
        # genuinely lacks wood.xds (MER_C32AMG_04, MIN_Clubman_11, VW_SciroccoR_11), an unbound
        # Xenos sampler returns (0, 0, 0) -> 0 * PaintScale = (0, 0, 0, 255).
        return (0, 0, 0, 255)
    return None


def _cabin_atlas_scale(
    tech: str,
    ss: dict[str, dict[str, float]],
    cc: dict[str, dict[str, tuple[float, float, float]]],
) -> tuple[float, float, float] | None:
    """Linear RGB scale relative to CABIN_BASE_PAINT_SCALE (0.50) for cabin car-atlas shaders."""
    from dsfforza.convert.paint import srgb_to_linear

    if tech == "bump_stitching":
        xml_sc = cc.get("cockpit_bump_stitching", {}).get("StitchColor")
        if xml_sc is not None:
            return tuple(srgb_to_linear(c) / CABIN_BASE_PAINT_SCALE for c in xml_sc)
        return tuple(c / CABIN_BASE_PAINT_SCALE for c in STITCH_COLOR_LINEAR)
    if tech == "suede":
        dmul = _scalar_param(ss, ("cockpit_suede",), "DiffuseColorMultiply", SUEDE_DIFFUSE_MULTIPLY)
        ml = _scalar_param(ss, ("cockpit_suede",), "MottleLight", SUEDE_MOTTLE_LIGHT)
        md = _scalar_param(ss, ("cockpit_suede",), "MottleDark", SUEDE_MOTTLE_DARK)
        k = dmul * (ml + (md - ml) * SUEDE_CLOUDS_LIN) / CABIN_BASE_PAINT_SCALE
        return (k, k, k)
    spec = CABIN_PAINT_SCALE.get(tech)
    if spec is not None:
        param, default = spec
        ps = _scalar_param(ss, (f"cockpit_{tech}",), param, default)
        k = ps / CABIN_BASE_PAINT_SCALE
        return (k, k, k)
    return None


def derived_flat_colour(
    section: carbin.Section,
    sub: carbin.SubSection,
    atlases=None,
    settings: dict[str, dict[str, float]] | None = None,
    colours: dict[str, dict[str, tuple[float, float, float]]] | None = None,
    *,
    outside: bool = False,
    classifier=None,
    wood_lin: tuple[float, float, float] | None = None,
) -> tuple[int, int, int, int]:
    """Forza-derived RGBA for a flat cockpit subsection (no eye-chosen fallback where Forza's
    shaders, Normal.xml / ShaderSettings.xml, Shared.zip means, or car atlases supply it)."""
    from dsfforza.convert import forza_materials as fm

    raw_tech = sub.material.lower()
    if raw_tech in ("dsf_dial_display", "dsf_dial_bezel"):
        return flat_colour(sub.material)
    src_name = fm.technique_source(sub.material)
    tech = src_name.lower()
    ss = settings or {}
    cc = colours or {}
    proc = _procedural_flat_colour(tech, ss, cc, outside=outside, wood_lin=wood_lin)
    if proc is not None:
        return proc

    # Car-atlas shaders (mottled, stitching, bump_stitching, tiling metal/plastic/leather/suede):
    # sample the subsection's own Forza atlas texels. Only cockpit_stitching / cockpit_bump_stitching
    # exist in shaders_v16.fxobj (no exterior variants), so they always sample interior_LOD0 even on
    # a_pillar (FH1 FER_F40_87).
    cls = fm.classify_cockpit if classifier is None else classifier
    sample_cls = (lambda _n, _s=None: (fm.TEXTURED, fm.INTERIOR)) if tech in ("stitching", "bump_stitching") else cls
    sampled = _sample_subsection_rgb(section, sub, atlases, sample_cls)
    if sampled is not None:
        if not outside or tech in ("stitching", "bump_stitching"):
            scales = _cabin_atlas_scale(tech, ss, cc)
            if scales is not None and scales != (1.0, 1.0, 1.0):
                return _scale_srgb_rgb(sampled, scales)
        elif outside:
            k = fm.texel_scale(ss, src_name)
            if k != 1.0:
                return _scale_srgb_rgb(sampled, (k, k, k))
        return (round(sampled[0]), round(sampled[1]), round(sampled[2]), 255)
    return flat_colour(sub.material)


# Cockpit sections that are not drawn in DSF's cockpit view by default.
# Upgrade cages (`cagerace`/`cageRace`) are filtered upstream by forza2dsf.vanilla_sections
# from gamedb.slt so stock ShowCase cages survive into cockpit rendering (#575).
SKIP_SECTIONS: set[str] = set()
LIGHT_SECTIONS = re.compile(r"(head|tail)light", re.I)
NEEDLE = re.compile(r"^(?P<family>[a-z]+)_(?P<pose>min|mid|max)$", re.I)
# Main-carbin sections never copied into the interior shell.
SHELL_SKIP = re.compile(r"^(wheel|undercarriage|blur|.*_plate_(front|rear)$)", re.I)  # plates.py


# --- small vector helpers -----------------------------------------------------------


def _mean(points):
    n = len(points)
    return tuple(sum(p[i] for p in points) / n for i in range(3))


def _eigen_sym3(m):
    """Eigenvalues/vectors of a symmetric 3x3 (Jacobi), ascending."""
    a = [row[:] for row in m]
    v = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    for _ in range(60):
        p, q = max(((i, j) for i in range(3) for j in range(i + 1, 3)), key=lambda t: abs(a[t[0]][t[1]]))
        if abs(a[p][q]) < 1e-14:
            break
        th = 0.5 * math.atan2(2 * a[p][q], a[q][q] - a[p][p])
        c, s = math.cos(th), math.sin(th)
        for k in range(3):
            akp, akq = a[k][p], a[k][q]
            a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
        for k in range(3):
            apk, aqk = a[p][k], a[q][k]
            a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
        for k in range(3):
            vkp, vkq = v[k][p], v[k][q]
            v[k][p], v[k][q] = c * vkp - s * vkq, s * vkp + c * vkq
    return sorted((a[i][i], tuple(v[k][i] for k in range(3))) for i in range(3))


def _covariance(vectors, centre=(0.0, 0.0, 0.0)):
    n = len(vectors)
    if n > 16:
        import numpy as np

        d = np.asarray(vectors, dtype=np.float64) - np.asarray(centre, dtype=np.float64)
        return ((d.T @ d) / n).tolist()
    return [[sum((p[i] - centre[i]) * (p[j] - centre[j]) for p in vectors) / n for j in range(3)] for i in range(3)]


def quat_from_to(a, b) -> tuple[float, float, float, float]:
    """Shortest-arc unit quaternion (x, y, z, w) rotating unit vector a onto b."""
    a, b = _norm(a), _norm(b)
    c = _dot(a, b)
    if c < -0.999999:
        axis = _norm(_cross(a, (1, 0, 0)) if abs(a[0]) < 0.9 else _cross(a, (0, 1, 0)))
        return (*axis, 0.0)
    x, y, z = _cross(a, b)
    w = 1 + c
    n = math.sqrt(x * x + y * y + z * z + w * w)
    return (x / n, y / n, z / n, w / n)


def quat_rotate(q, v):
    x, y, z, w = q
    u = (x, y, z)
    t = _scale(_cross(u, v), 2)
    return _add(_add(v, _scale(t, w)), _cross(u, t))


# --- Forza cockpit geometry -----------------------------------------------------------


def load_cockpit(folder: Path, name: str) -> list[carbin.Section] | None:
    from dsfforza.convert import forza2dsf

    path = forza2dsf.find_file(folder, f"{name}_cockpit.carbin")
    if path is None:
        return None
    result = carbin.parse_full(path.read_bytes())
    if not result.complete:
        raise ValueError(f"{path.name}: only {len(result.sections)}/{result.declared} sections parsed")
    return result.sections


def section_points(section: carbin.Section, materials: set[str] | None = None, *, wheel_fit=False) -> list[tuple]:
    pts = []
    for sub in section.subsections:
        # Newly restored DriverEye overlays rotate with the hub, but do
        # not contribute to the shared wheel fit (research/fh4-badges.md).
        if wheel_fit and getattr(sub, "driver_only_overlay", False):
            continue
        if materials is not None and sub.material not in materials:
            continue
        t_arr = carbin.sub_tri_array(sub)
        if not len(t_arr):
            continue
        pos = carbin.pool_arrays(section.vertices_for(sub))[0][t_arr.ravel()]
        pts.extend(zip(pos[:, 0].tolist(), pos[:, 1].tolist(), pos[:, 2].tolist(), strict=True))
    return pts


@dataclass
class Wheel:
    centre: tuple  # Forza space
    axis: tuple  # unit, Forza space, pointing from the wheel towards the driver
    radius: float


# TODO(fit, #507): RIM_RADIUS_FRAC (0.75) selects rim-tube vertices from the
# wheel's radial profile. Tested in 2026-12-26's 709-cockpit cache audit against radial-gap
# (< 2 mm gap on 191/709 cars due to continuous spokes, max -37.4 mm drift), Otsu
# (max -34.3 mm), and histogram peak/valley (up to 74.4 mm / +22.3 mm regressions).
RIM_RADIUS_FRAC = 0.75


def header_wheel(
    section: carbin.Section,
    position: tuple[float, float, float] | None,
    axis: tuple[float, float, float] | None,
) -> Wheel:
    """Steering wheel centre, column axis and rim radius from Forza's authored
    CDriverControls::SteeringWheelPositionLOD0 and SteeringWheelAxisLOD0 (carbin
    header 0x228/0x238 FM4, 0x22C/0x23C FH1, present on all 708 real cockpits
    in the 721-car Xbox stock roster). Absent or unusable data falls back to
    fit_wheel. FH4 and promoted main-carbin wheels use geometry directly.

    `position` lies on Forza's exact rotation axis (zero eccentricity on flat-bottom
    and butterfly wheels and immune to 1 m columns such as FOR_5_FGFalcon_11), while
    its axial offset along `axis` can sit at the column boss (up to ~83 mm ahead of
    the rim on CHE_CamaroSS_10 / NIS_370Z_10). Placing `centre = position + depth * axis`
    preserves the exact rotation line while putting `centre` in the rim plane where
    DSF's hand rig (`hand_shift`, `grip_params`) grips the wheel."""
    if position is None or axis is None:
        return fit_wheel(section)
    if not (all(math.isfinite(c) for c in position) and all(math.isfinite(c) for c in axis)):
        return fit_wheel(section)
    ax_len = math.sqrt(_dot(axis, axis))
    if ax_len <= 1e-6:
        return fit_wheel(section)
    pts = list(set(section_points(section)))
    if not pts:
        return fit_wheel(section)
    import numpy as np

    ax = _scale(axis, 1.0 / ax_len)
    if ax[2] < 0:
        ax = _scale(ax, -1)
    arr = np.asarray(pts, dtype=np.float64)
    pos = np.asarray(position, dtype=np.float64)
    ax_arr = np.asarray(ax, dtype=np.float64)
    d = arr - pos
    along = d @ ax_arr
    rad = np.sqrt(np.maximum(0.0, (d * d).sum(axis=1) - along * along))
    r_max = float(rad.max())
    if r_max <= 1e-6:
        return fit_wheel(section)
    keep = rad >= RIM_RADIUS_FRAC * r_max
    depth = float(along[keep].mean())
    radius = float(rad[keep].mean())
    return Wheel(_add(position, _scale(ax, depth)), ax, radius)


def fit_wheel(section: carbin.Section) -> Wheel:
    """Steering wheel centre and column axis from geometry alone (PCA fallback for
    FH4, stub/missing cockpit carbins, host interiors, and header-less sections;
    real FM4/FH1 cockpits use header_wheel directly). The axis is the direction of
    least spread (PCA). The rim is every point at RIM_RADIUS_FRAC of the largest
    radius from the centroid or more; the centre is the middle of the rim's extent
    in the wheel plane (a vertex mean is biased by uneven tessellation), at the
    rim's mean depth along the axis. The axis is then refitted to the rim alone
    (fit_wheel_points)."""
    return fit_wheel_points(list(set(section_points(section, wheel_fit=True))))


# Fallback column-slice guards for fit_wheel_points ONLY (FH4, stubs, header-less
# meshes). The #507 stock replay used geometry for 759 FH4 cars and the
# 10 stub and 3 missing Xbox cockpits, and header_wheel for the other 708.
# Some Forza wheels are modelled with their column (the FM4 FG Falcon racers: a
# 1 m shaft to the bulkhead) or a deep quick-release spacer (FM4 TT-R): the
# column pulls the least-spread direction off the wheel's own (the Falcons'
# came out 74 deg up, radius 6 cm) and the vanilla hand grips missed by 9 cm.
# TODO(fit, #507): COLUMN_DEPTH / WHEEL_DEPTH remain only in the header-less
# fit_wheel_points fallback (FH4 / stubs / host_wheel / steering_axle).
COLUMN_DEPTH = 0.30  # m along Forza z: a deeper section carries its column
WHEEL_DEPTH = 0.22  # m kept at the driver's end then (a 0.2 m rim at 30 deg spans 0.13)
RIM_REFITS = 3


def _fit_rim(pts: list[tuple], axis, about) -> tuple[tuple, tuple, float, list]:
    """(centre, axis, radius, rim points) for a given axis: the rim is every
    point at RIM_RADIUS_FRAC of the largest radius about `about` or more."""
    import numpy as np

    from dsfforza.formats.carbin import _neumaier3

    u = _norm(_cross(axis, (1, 0, 0)) if abs(axis[0]) < 0.9 else _cross(axis, (0, 1, 0)))
    v = _cross(axis, u)
    arr = np.asarray(pts, dtype=np.float64)
    d0 = arr - np.asarray(about, dtype=np.float64)
    along0 = _neumaier3(d0[:, 0] * axis[0], d0[:, 1] * axis[1], d0[:, 2] * axis[2])
    d0_sq = _neumaier3(d0[:, 0] * d0[:, 0], d0[:, 1] * d0[:, 1], d0[:, 2] * d0[:, 2])
    r0 = np.sqrt(np.maximum(0.0, d0_sq - along0 * along0))
    r_max = float(r0.max())
    keep = r0 >= RIM_RADIUS_FRAC * r_max
    rim_arr = arr[keep]
    rim = [pts[i] for i in np.flatnonzero(keep).tolist()]
    us = _neumaier3(rim_arr[:, 0] * u[0], rim_arr[:, 1] * u[1], rim_arr[:, 2] * u[2])
    vs = _neumaier3(rim_arr[:, 0] * v[0], rim_arr[:, 1] * v[1], rim_arr[:, 2] * v[2])
    cu = (float(us.min()) + float(us.max())) / 2
    cv = (float(vs.min()) + float(vs.max())) / 2
    along_rim = _neumaier3(rim_arr[:, 0] * axis[0], rim_arr[:, 1] * axis[1], rim_arr[:, 2] * axis[2])
    depth = sum(along_rim.tolist()) / len(rim)
    centre = _add(_add(_scale(u, cu), _scale(v, cv)), _scale(axis, depth))
    dc = rim_arr - np.asarray(centre, dtype=np.float64)
    along_c = _neumaier3(dc[:, 0] * axis[0], dc[:, 1] * axis[1], dc[:, 2] * axis[2])
    dc_sq = _neumaier3(dc[:, 0] * dc[:, 0], dc[:, 1] * dc[:, 1], dc[:, 2] * dc[:, 2])
    rc = np.sqrt(np.maximum(0.0, dc_sq - along_c * along_c))
    return centre, axis, sum(rc.tolist()) / len(rim), rim


def _wheel(centre, axis, r) -> Wheel:
    if axis[2] < 0:  # Forza: the driver sits behind the wheel, at larger z
        axis = _scale(axis, -1)
    return Wheel(centre, axis, r)


def _wheel_candidates(pts: list[tuple]):
    """(name, Wheel, rim points) fits of one wheel: the least-spread axis of
    all points ("pca"); then the rim's own plane (its points' least-spread
    direction), the rim picked again about the new centre, RIM_REFITS times
    ("rim"); and both again on the WHEEL_DEPTH at the driver's end (+z) when
    the points run deeper than COLUMN_DEPTH (a modelled column)."""
    sets = [("", pts)]
    z_max = max(p[2] for p in pts)
    if z_max - min(p[2] for p in pts) > COLUMN_DEPTH:
        end = [p for p in pts if p[2] >= z_max - WHEEL_DEPTH]
        if len(end) >= 12:
            sets.append(("driver end ", end))
    for prefix, ps in sets:
        centroid = _mean(ps)
        axis = _norm(_eigen_sym3(_covariance(ps, centroid))[0][1])
        centre, axis, r, rim = _fit_rim(ps, axis, centroid)
        yield prefix + "pca", _wheel(centre, axis, r), rim
        for _ in range(RIM_REFITS):
            if len(rim) < 3:
                break
            plane = _norm(_eigen_sym3(_covariance(rim, _mean(rim)))[0][1])
            if _dot(plane, axis) < 0:
                plane = _scale(plane, -1)
            centre, axis, r, rim = _fit_rim(ps, plane, centre)
        yield prefix + "rim", _wheel(centre, axis, r), rim


def rim_scatter(w: Wheel, rim: list[tuple]) -> float:
    """How far `rim` is from a circle: RMS of its radial misfit plus RMS of its
    spread along the axis (m)."""
    import numpy as np

    d = np.asarray(rim, dtype=np.float64) - np.asarray(w.centre, dtype=np.float64)
    ax = np.asarray(w.axis, dtype=np.float64)
    along = d @ ax
    radial = np.sqrt(np.maximum(0.0, (d * d).sum(axis=1) - along * along)) - w.radius
    mean = float(along.mean())
    return math.sqrt(float((radial * radial).mean())) + math.sqrt(float(((along - mean) ** 2).mean()))


def fit_wheel_points(pts: list[tuple]) -> Wheel:
    """fit_wheel on a list of points (Forza space): of _wheel_candidates, the
    one whose rim is the best circle (rim_scatter). A hub spacer or a column
    modelled with the wheel no longer tilts it."""
    return min(((rim_scatter(w, rim), n, w) for n, (_, w, rim) in enumerate(_wheel_candidates(pts))))[2]


# TODO(fit, #507): align_main_wheel plausibility guard. Stock replay, research/cockpit.md:
# Xbox 0.1014..0.2330 m, max move 0.4114 m; FH4 0.1202..0.2231 m, max move 0.0628 m.
# No rejections in either roster. These bounds still guard synthetic or broken wheels.
MAIN_WHEEL_RADIUS = (0.08, 0.30)
MAIN_WHEEL_MAX_MOVE = 0.5
CIRCLE_REFITS = 10  # rim picked again about the new circle; it settles in 2 to 4 on the roster
CIRCLE_SETTLED = 1e-4  # m: the centre moved less than this


def solve3(m, rhs):
    """m x = rhs for a 3x3 m (Gaussian elimination, partial pivoting)."""
    a = [list(row) + [r] for row, r in zip(m, rhs)]
    for i in range(3):
        p = max(range(i, 3), key=lambda k: abs(a[k][i]))
        a[i], a[p] = a[p], a[i]
        if abs(a[i][i]) < 1e-18:
            raise ZeroDivisionError("singular")
        for k in range(i + 1, 3):
            f = a[k][i] / a[i][i]
            a[k] = [x - f * y for x, y in zip(a[k], a[i])]
    x = [0.0, 0.0, 0.0]
    for i in (2, 1, 0):
        x[i] = (a[i][3] - sum(a[i][j] * x[j] for j in range(i + 1, 3))) / a[i][i]
    return x


def _plane_circle(xs, ys) -> tuple[float, float, float]:
    """(x, y, radius) of the least-squares circle through 2D points (Kasa: x² + y² =
    2ax + 2by + c, linear in a, b, c)."""
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)  # centred, for the conditioning
    rows = [(2 * (x - mx), 2 * (y - my), 1.0, (x - mx) ** 2 + (y - my) ** 2) for x, y in zip(xs, ys)]
    m = [[sum(r[i] * r[j] for r in rows) for j in range(3)] for i in range(3)]
    a, b, c = solve3(m, [sum(r[i] * r[3] for r in rows) for i in range(3)])
    return mx + a, my + b, math.sqrt(max(0.0, c + a * a + b * b))


def fit_rim_circle(pts: list[tuple], axis) -> Wheel:
    """A steering wheel's rim as the least-squares circle through it. The rim is
    every point at 75% of the largest radius from the current axis line or more
    (as _fit_rim); the axis is the rim's plane (its least-spread direction), the
    centre the circle's, at the rim's mean depth; repeated about each new circle
    until it settles. Main-carbin wheels are coarse polygons (the E36 M3's: a
    16-gon rim, three flat spokes): the middle of the rim's extent, which
    _fit_rim takes, follows the vertex that sticks out furthest, and its refits
    walked 6 cm off the E36's ring; a circle through all rim points doesn't."""
    import numpy as np

    pts_arr = np.asarray(pts, dtype=np.float64)
    centre, axis = _mean(pts), _norm(axis)
    r = 0.0
    for _ in range(CIRCLE_REFITS):
        u = _norm(_cross(axis, (1, 0, 0)) if abs(axis[0]) < 0.9 else _cross(axis, (0, 1, 0)))
        v = _cross(axis, u)
        rel = pts_arr - np.asarray(centre, dtype=np.float64)
        ax_arr = np.asarray(axis, dtype=np.float64)
        along = rel @ ax_arr
        radial = np.sqrt(np.maximum(0.0, (rel * rel).sum(axis=1) - along * along))
        r_max = float(radial.max())
        keep = radial >= RIM_RADIUS_FRAC * r_max
        if int(keep.sum()) < 3:
            break
        rim_arr = rel[keep]
        xs = rim_arr @ np.asarray(u, dtype=np.float64)
        ys = rim_arr @ np.asarray(v, dtype=np.float64)
        try:
            cu, cv, r = _plane_circle(xs.tolist(), ys.tolist())
        except ZeroDivisionError:
            break
        depth = float(along[keep].mean())
        moved = _add(_add(_scale(u, cu), _scale(v, cv)), _scale(axis, depth))
        centre = _add(centre, moved)
        rm = rim_arr - rim_arr.mean(axis=0)
        plane = _norm(_eigen_sym3(((rm.T @ rm) / len(rm)).tolist())[0][1])
        axis = plane if _dot(plane, axis) >= 0 else _scale(plane, -1)
        if math.sqrt(_dot(moved, moved)) < CIRCLE_SETTLED:
            break
    return _wheel(centre, axis, r)


def main_wheel_points(section: carbin.Section) -> list[tuple]:
    """The shape of a main-carbin steering wheel at its finest LOD: its points without
    the decals (fm.ALPHA_TESTED techniques: the hub badge). cutout.cut_alpha_tested
    turns a badge quad into its letters' outline before the cockpit is fitted (the FH1
    XKR-S's 4 triangles into 160, the Camaro ZL1's 5 into 114, the M Coupe's 2 into 37),
    all of them at the hub, which pulled the rim fit in to 0.022, 0.139 and 0.143 m
    (0.161, 0.171 and 0.176 m without them; issue #86)."""
    from dsfforza.convert import forza_materials as fm

    promoted = promote_lod(section)
    if promoted is None:
        return []
    shape = {sub.material for sub in promoted.subsections if sub.material not in fm.ALPHA_TESTED}
    return list(set(section_points(promoted, shape)))


def fit_main_wheel(section: carbin.Section, near: Wheel) -> Wheel | None:
    """The rim of a main-carbin steering wheel at its finest LOD (main_wheel_points,
    fit_rim_circle from the cockpit wheel's axis, `near`: the same wheel, modelled
    apart). Seeding Kasa's circle fit with `near.axis` excludes any modelled column
    on iteration 0 (0/709 neighbourhood retries in the 2026-12-26 cache audit, including FH1
    Mustang Boss 429 at r = 0.1638 m)."""
    pts = main_wheel_points(section)
    if len(pts) < 3:
        return None
    return fit_rim_circle(pts, near.axis)


def align_main_wheel(section: carbin.Section, target: Wheel) -> tuple[carbin.Section | None, dict]:
    """The main carbin's steering wheel (drawn in the full and exterior entries, so in
    the chase views) moved, turned and scaled onto the cockpit's (`target`), where
    the hand rig grips (research/cockpit.md, "The driver in the chase views"). Forza
    models the two apart: the S5S Raptor's main-carbin wheel sits 15 cm ahead of its
    cockpit wheel, the 1993 Skyline's 17 cm. Returns (None, report) when the main
    wheel can't be fitted."""
    import copy

    main = fit_main_wheel(section, target)
    if main is None:
        return None, {"kept": "no LOD"}
    report = {
        "main_centre": [round(c, 4) for c in main.centre],
        "main_radius": round(main.radius, 4),
        "move": round(math.dist(main.centre, target.centre), 4),
        "turn_deg": round(math.degrees(math.acos(max(-1.0, min(1.0, _dot(main.axis, target.axis))))), 2),
        "scale": round(target.radius / main.radius, 4) if main.radius else None,
    }
    if not MAIN_WHEEL_RADIUS[0] <= main.radius <= MAIN_WHEEL_RADIUS[1] or report["move"] > MAIN_WHEEL_MAX_MOVE:
        report["kept"] = "implausible main-carbin wheel fit"
        return None, report
    q = quat_from_to(main.axis, target.axis)
    k = target.radius / main.radius

    def _transform_pool(pool):
        if not pool:
            return []
        if isinstance(pool, carbin._VertexPool) and pool._arrays is not None and pool._items is None:
            import numpy as np

            pos, nrm, uv0, uv1, ao = pool._arrays
            qx, qy, qz, qw = q
            qv = np.array((qx, qy, qz), dtype=np.float64)
            mc = np.asarray(main.centre, dtype=np.float64)
            tc = np.asarray(target.centre, dtype=np.float64)
            scaled = (pos - mc) * k
            tp = np.cross(qv, scaled) * 2.0
            new_pos = tc + scaled + tp * qw + np.cross(qv, tp)
            tn = np.cross(qv, nrm) * 2.0
            new_nrm = nrm + tn * qw + np.cross(qv, tn)
            return carbin._VertexPool(
                arrays=(new_pos, new_nrm, uv0, uv1, ao),
                extra_arr=pool._extra_arr,
                position_step=None,
            )
        return [
            carbin.Vertex(
                _add(target.centre, quat_rotate(q, _scale(_sub(v.position, main.centre), k))),
                v.uv0,
                v.uv1,
                quat_rotate(q, v.normal),
                v.extra,
            )
            for v in pool
        ]

    out = copy.copy(section)
    out.lod_vertices = _transform_pool(section.lod_vertices)
    out.lod0_vertices = _transform_pool(section.lod0_vertices)
    return out, report


@dataclass
class Gauge:
    family: str  # "speed", "tach", ...
    pivot: tuple  # Forza space
    normal: tuple  # unit, Forza space, pointing into the dash (forward, -z)
    sweep_deg: float  # min -> max pose, positive = clockwise seen by the driver
    rest: carbin.Section  # the pose drawn (min)


def _plane_rotation(xs, ys, normal):
    """(angle, pivot) of the 2D rotation taking points xs to ys in the plane
    perpendicular to `normal` (angle counter-clockwise about +normal)."""
    u = _norm(_cross(normal, (0, 1, 0)) if abs(normal[1]) < 0.9 else _cross(normal, (1, 0, 0)))
    v = _cross(normal, u)
    a = [(_dot(p, u), _dot(p, v)) for p in xs]
    b = [(_dot(p, u), _dot(p, v)) for p in ys]
    ca = (sum(p[0] for p in a) / len(a), sum(p[1] for p in a) / len(a))
    cb = (sum(p[0] for p in b) / len(b), sum(p[1] for p in b) / len(b))
    cross = sum((p[0] - ca[0]) * (q[1] - cb[1]) - (p[1] - ca[1]) * (q[0] - cb[0]) for p, q in zip(a, b))
    dot = sum((p[0] - ca[0]) * (q[0] - cb[0]) + (p[1] - ca[1]) * (q[1] - cb[1]) for p, q in zip(a, b))
    theta = math.atan2(cross, dot)
    if abs(theta) < 1e-3:
        return theta, None
    c, s = math.cos(theta), math.sin(theta)
    # pivot: (I - R) p = cb - R ca
    bx, by = cb[0] - (c * ca[0] - s * ca[1]), cb[1] - (s * ca[0] + c * ca[1])
    m00, m01, m10, m11 = 1 - c, s, -s, 1 - c
    det = m00 * m11 - m01 * m10
    px, py = (bx * m11 - m01 * by) / det, (m00 * by - m10 * bx) / det
    depth = sum(_dot(p, normal) for p in xs) / len(xs)
    return theta, _add(_add(_scale(u, px), _scale(v, py)), _scale(normal, depth))


def _matched_pose_points(a: carbin.Section, b: carbin.Section):
    """Corresponding points of two poses, or None."""
    if len(a.lod0_vertices) == len(b.lod0_vertices):
        return [v.position for v in a.lod0_vertices], [v.position for v in b.lod0_vertices]
    # Poses welded differently (FM4 CTS-V: 136, 135 and 137 vertices) but with
    # the same triangles: match triangle corners instead of pool entries.
    pa, pb = section_points(a), section_points(b)
    return (pa, pb) if pa and len(pa) == len(pb) else None


def _pose_plane_normal(poses: dict[str, carbin.Section]) -> tuple[float, float, float] | None:
    """Unit dial normal pointing into the dash (-z) from displacement PCA across poses.
    Returns None when displacements are degenerate (identical or collinear poses)."""
    order = [poses[k] for k in ("min", "mid", "max") if k in poses]
    if len(order) < 2:
        return None
    disp = [
        _sub(y, x) for a, b in itertools.pairwise(order) for m in (_matched_pose_points(a, b),) if m for x, y in zip(*m)
    ]
    if not disp:
        return None
    eig = _eigen_sym3(_covariance(disp))
    if eig[1][0] <= 1e-10:  # displacements must span a 2D plane, not a point or line
        return None
    normal = _norm(eig[0][1])
    if normal[2] > 0:
        normal = _scale(normal, -1)  # into the dash: forward in Forza is -z
    return normal


def _header_matches_poses(
    poses: dict[str, carbin.Section],
    pivot: tuple[float, float, float],
    normal: tuple[float, float, float],
    sweep_deg: float,
) -> bool:
    """Physical check against Forza's min/max meshes: rotating the min needle tip by
    MaxRotation lands closer to the max tip than to the min tip. Rejects degenerate
    exporter placeholders (e.g. PEU_ShowCase205T16_84 -0.06/-1.0 deg)."""
    max_sec = poses.get("max")
    if max_sec is None or not max_sec.lod0_vertices:
        return abs(sweep_deg) > 1e-3
    min_tip = max((v.position for v in poses["min"].lod0_vertices), key=lambda p: math.dist(p, pivot))
    max_tip = max((v.position for v in max_sec.lod0_vertices), key=lambda p: math.dist(p, pivot))
    if math.dist(min_tip, max_tip) <= 1e-6:
        return True  # identical min/max poses cannot refute a valid header
    rot_tip = rotate_about(min_tip, pivot, normal, sweep_deg)
    return math.dist(rot_tip, max_tip) < math.dist(rot_tip, min_tip)


def header_gauge(
    family: str,
    poses: dict[str, carbin.Section],
    hdr: carbin.HeaderGauge | None,
) -> Gauge | None:
    """Build a Gauge from Forza's carbin header Gauges entry (FM4 0x8236ff50, FH1
    0x8245a870: linear angle = MaxRotation * param about GaugeAxis through GaugePivot),
    falling back to fit_gauge only when the header entry is absent or inconsistent with
    the needle poses."""
    if (
        hdr is not None
        and "min" in poses
        and poses["min"].lod0_vertices
        and abs(hdr.max_rotation) > 1e-6
        and any(abs(c) > 1e-6 for c in hdr.pivot)
    ):
        # Forza header axis maps to carbin space as (-ax, -ay, az); flipping if z > 0
        # keeps normal[2] <= 0 (into the dash) and preserves sweep sign (research/cockpit.md).
        hdr_n = _norm((-hdr.axis[0], -hdr.axis[1], hdr.axis[2]))
        sweep_deg = math.degrees(hdr.max_rotation)
        if hdr_n[2] > 0:
            hdr_n = _scale(hdr_n, -1)
            sweep_deg = -sweep_deg
        # On ~12 older FM2 cockpits (e.g. EAG_Talon_98, BMW_E46M3_05) the header leaves
        # GaugeAxis at (0, 0, -1) on a tilted cluster; the poses' own dial plane keeps
        # the needle flush on the dial face.
        normal = _pose_plane_normal(poses) or hdr_n
        if _header_matches_poses(poses, hdr.pivot, normal, sweep_deg):
            return Gauge(family, hdr.pivot, normal, sweep_deg, poses["min"])
    return fit_gauge(family, poses)


def _step_fit_error(xs: list[tuple], ys: list[tuple], pivot: tuple, normal: tuple, theta: float) -> float:
    deg = math.degrees(theta)
    return max(math.dist(rotate_about(x, pivot, normal, deg), y) for x, y in zip(xs, ys))


def _pose_cloud_error(
    src: list[tuple],
    dst: list[tuple],
    pivot: tuple[float, float, float],
    normal: tuple[float, float, float],
    theta: float,
) -> float:
    """Mean nearest-point distance from `src` rotated by `theta` (radians) about
    `(pivot, normal)` onto `dst` — the same geometric registration metric as `_turn_onto`."""
    import numpy as np

    pa = np.unique(np.round(np.array(src, dtype=np.float64), 6), axis=0) - np.array(pivot)
    pb = np.unique(np.round(np.array(dst, dtype=np.float64), 6), axis=0) - np.array(pivot)
    n = np.array(_norm(normal))
    c, s = math.cos(theta), math.sin(theta)
    turned = pa * c + np.cross(n, pa) * s + np.outer(pa @ n, n) * (1 - c)
    d = ((turned[:, None, :] - pb[None, :, :]) ** 2).sum(axis=2)
    return float(np.sqrt(d.min(axis=1)).mean())


def _reordered_mid_fit(
    order: list[carbin.Section],
    normal: tuple[float, float, float],
    pivots: list[tuple[float, float, float]],
    thetas: list[float | None],
    step_errs: list[float],
) -> tuple[tuple[float, float, float], list[float]] | None:
    """When `min->max` has a matched rigid rotation whose residual beats the worst
    step error (e.g. FM4 EAG_Talon_98 boost where `mid` reverses vertex order),
    compare the two pivot models' unordered cloud registration error across
    `(min->mid, min->max)` and adopt `min->max` strictly when it lowers the residual."""
    mm = _matched_pose_points(order[0], order[2])
    if mm is None:
        return None
    th_mm, piv_mm = _plane_rotation(*mm, normal)
    if piv_mm is None:
        return None
    err_mm = _step_fit_error(*mm, piv_mm, normal, th_mm)
    if pivots and not (step_errs and max(step_errs) > err_mm):
        return None
    pts0, pts1, pts2 = (section_points(s) for s in order)
    t2_a = _turn_onto(pts0, pts1, piv_mm, normal)
    t2_b = _turn_onto(pts1, pts2, piv_mm, normal)
    if not pivots:
        return piv_mm, [t2_a, t2_b]
    p1 = _mean(pivots)
    t1_a = thetas[0] if thetas[0] is not None else _turn_onto(pts0, pts1, p1, normal)
    t1_b = thetas[1] if thetas[1] is not None else _turn_onto(pts1, pts2, p1, normal)
    c1 = _pose_cloud_error(pts0, pts1, p1, normal, t1_a) + _pose_cloud_error(pts0, pts2, p1, normal, t1_a + t1_b)
    c2 = _pose_cloud_error(pts0, pts1, piv_mm, normal, t2_a) + _pose_cloud_error(
        pts0, pts2, piv_mm, normal, t2_a + t2_b
    )
    return (piv_mm, [t2_a, t2_b]) if c2 < c1 else None


def fit_gauge(family: str, poses: dict[str, carbin.Section]) -> Gauge | None:
    """Pivot and dial normal from the poses of one needle (min, mid, max: the
    same mesh rotated about the pivot). Displacements are perpendicular to
    the dial normal; in that plane each step is a 2D rotation about the
    pivot. The sweep adds min -> mid -> max, each the short way round."""
    order = [poses[k] for k in ("min", "mid", "max") if k in poses]
    if len(order) < 2 or "min" not in poses:
        return None
    if not order[0].lod0_vertices:
        return None

    steps = [(a, b, _matched_pose_points(a, b)) for a, b in itertools.pairwise(order)]
    disp = [_sub(y, x) for _, _, m in steps if m for x, y in zip(*m)]
    if not disp:
        return None
    normal = _norm(_eigen_sym3(_covariance(disp))[0][1])
    if normal[2] > 0:
        normal = _scale(normal, -1)  # into the dash: forward in Forza is -z
    thetas, pivots, step_errs = [], [], []
    for _, _, m in steps:
        theta, pivot = _plane_rotation(*m, normal) if m else (None, None)
        thetas.append(theta)
        if pivot is not None:
            pivots.append(pivot)
            step_errs.append(_step_fit_error(*m, pivot, normal, theta))
    if len(order) == 3:
        alt = _reordered_mid_fit(order, normal, pivots, thetas, step_errs)
        if alt is not None:
            return Gauge(family, alt[0], normal, math.degrees(sum(alt[1])), poses["min"])
    if not pivots:
        return None
    pivot = _mean(pivots)
    # A pose with extra triangles (FM4 Mini Cooper S 2003, Lancer Evo IX MR, Insignia
    # VXR: the min pose) or reordered vertices has no point-to-point match: its turn is
    # the one that lays its points onto the next pose's, about the matched pivot.
    for k, (a, b, m) in enumerate(steps):
        if m is None:
            thetas[k] = _turn_onto(section_points(a), section_points(b), pivot, normal)
    # A viewer looking along +normal (the driver) sees positive angles clockwise.
    return Gauge(family, pivot, normal, math.degrees(sum(thetas)), poses["min"])


def _turn_onto(a: list[tuple], b: list[tuple], pivot, normal) -> float:
    """Angle (radians, right-handed about `normal` through `pivot`) that best
    lays points `a` onto points `b`: the mean distance from each turned point
    to its nearest in `b`, searched over the whole circle, then refined."""
    import numpy as np

    pa = np.unique(np.round(np.array(a, dtype=np.float64), 6), axis=0) - np.array(pivot)
    pb = np.unique(np.round(np.array(b, dtype=np.float64), 6), axis=0) - np.array(pivot)
    n = np.array(_norm(normal))

    def cost(theta: float) -> float:
        c, s = math.cos(theta), math.sin(theta)
        turned = pa * c + np.cross(n, pa) * s + np.outer(pa @ n, n) * (1 - c)
        d = ((turned[:, None, :] - pb[None, :, :]) ** 2).sum(axis=2)
        return float(np.sqrt(d.min(axis=1)).mean())

    best = min((cost(math.radians(deg)), math.radians(deg)) for deg in range(-180, 180))[1]
    step = math.radians(0.5)
    while step > math.radians(0.01):
        best = min((cost(best + k * step), best + k * step) for k in (-1, 0, 1))[1]
        step /= 2
    return best


def gauge_ticks(folder: Path | None) -> dict[str, list[tuple[float, float]]]:
    """CarAttribs.xml <Gauges>: family (lower case: speed, tach, fuel, ...) ->
    [(param, value)]. Param 0..1 runs from the needle's min to its max pose;
    speed values are m/s, tach values rpm."""
    import xml.etree.ElementTree as ET

    if folder is None or not Path(folder).is_dir():
        return {}
    path = next((p for p in Path(folder).iterdir() if p.name.lower() == "carattribs.xml"), None)
    if path is None:
        return {}
    try:
        root = ET.fromstring(path.read_bytes())
    except ET.ParseError:
        return {}
    out = {}
    for gauge in root.iter("Gauges"):
        for family in gauge:
            ticks = [
                (float(t.get("Param")), float(t.get("Value")))
                for t in family.iter("TickMark")
                if t.get("Param") is not None and t.get("Value") is not None
            ]
            if ticks:
                out[family.tag.lower()] = ticks
    return out


@dataclass
class GaugeCalibration:
    """What the DSF gauge table needs for one Forza needle."""

    family: str
    gauge_id: int
    sweep: int  # u32: needle degrees per GAUGE_UNITS[family] (rpm or mph)
    reverse: bool  # needle turns counter-clockwise: the dial normal is flipped
    rest_deg: float  # turn of the min pose (about the Forza normal) to put it on 0
    dial_max: float  # last mark (mph or rpm)
    residual_deg: float  # worst tick off the linear fit
    source: str


def _tyre_radius_m(width_mm: float, aspect: float, diam_in: float) -> float:
    return (diam_in * 0.0254) / 2.0 + (width_mm / 1000.0) * (aspect / 100.0)


def _stock_wing_drag(con: sqlite3.Connection, car_id: int) -> float:
    """Front bumper + rear wing aero drag from List_AeroPhysics (FM4 0x8281e934..0x8281ea04)."""
    body = con.execute(
        "SELECT CarBodyID FROM List_UpgradeCarBody WHERE Ordinal = ? AND IsStock = 1", (car_id,)
    ).fetchone()
    if body is None:
        return 0.0
    extra = 0.0
    for table in ("List_UpgradeCarBodyFrontBumper", "List_UpgradeRearWing"):
        try:
            row = con.execute(
                f"SELECT a.DefaultTuneSlider, a.Drag0, a.Drag1 FROM {table} u "
                "JOIN List_AeroPhysics a ON a.AeroPhysicsID = u.AeroPhysicsID "
                "WHERE u.CarBodyID = ? AND u.IsStock = 1",
                (body[0],),
            ).fetchone()
        except sqlite3.Error:
            row = None
        if row is not None and row[1] is not None and row[2] is not None:
            slider = float(row[0] or 0.0)
            extra += (float(row[1]) + slider * (float(row[2]) - float(row[1]))) * FORZA_DRAG_K
    return extra


def _query_rpm_limits(con: sqlite3.Connection, car_id: int) -> tuple[float, float, float] | None:
    """(TorqueCurveMaxRPM, RedlineRPM, w_mid rad/s) from ICE camshaft or EV Data_Motor."""
    cam = con.execute(
        "SELECT c.RedlineRPM, c.TorqueCurveMaxRPM FROM List_UpgradeEngine e "
        "JOIN List_UpgradeEngineCamshaft c ON c.EngineID = e.EngineID AND c.IsStock = 1 "
        "WHERE e.Ordinal = ? AND e.IsStock = 1",
        (car_id,),
    ).fetchone()
    if cam is not None and cam[0] is not None and cam[1] is not None:
        redline, max_rpm = float(cam[0]), float(cam[1])
        return max_rpm, redline, 0.5 * (redline + max_rpm) * (math.pi / 30.0)
    try:
        mot = con.execute(
            "SELECT m.RedlineRPM FROM List_UpgradeMotor u "
            "JOIN Data_Motor m ON m.MotorID = u.MotorID "
            "WHERE u.Ordinal = ? AND u.IsStock = 1",
            (car_id,),
        ).fetchone()
    except sqlite3.Error:
        mot = None
    if mot is not None and mot[0] is not None:
        max_rpm = float(mot[0])
        return max_rpm, max_rpm, max_rpm * (math.pi / 30.0)
    return None


def _dropoff_boost_max_psi(
    scale_val: float,
    rpm0: float,
    rpm1: float,
    sc0: float,
    sc1: float,
    w_mid: float,
) -> float:
    """Forza CCarDynamics::GetMaxBoost() - 14.7 (FM4 0x822c7228, FH1 0x82d23568;
    max_psi_abs from CEngine::LoadICE FM4 0x8281a038..0x8281a0bc / FH1 0x82d269a8..0x82d26a14)."""
    raw_abs = ((scale_val - 1.0) * 2.0 + 1.0) * FORZA_ATMOS_PSI
    if raw_abs <= FORZA_ATMOS_PSI:
        return raw_abs - FORZA_ATMOS_PSI
    delta = raw_abs - FORZA_ATMOS_PSI
    p0 = sc0 * delta + FORZA_ATMOS_PSI
    p1 = sc1 * delta + FORZA_ATMOS_PSI
    w0, w1 = rpm0 * (math.pi / 30.0), rpm1 * (math.pi / 30.0)
    w_lo, w_hi = (w0, w1) if w0 <= w1 else (w1, w0)
    if w_mid <= w_lo or w_hi <= w_lo:
        abs_p = p0
    elif w_mid >= w_hi:
        abs_p = p1
    else:
        abs_p = p0 + ((w_mid - w_lo) / (w_hi - w_lo)) * (p1 - p0)
    return abs_p - FORZA_ATMOS_PSI


def _query_forced_induction(con: sqlite3.Connection, engine_id: int, w_mid: float) -> tuple[bool, float]:
    """(has_forced_induction, max_boost_gauge_psi) per FM4 0x822c7228 / FH1 0x82d23568
    (checks stock turbo first, then stock DSC/CSC supercharger)."""
    fi_tables = (
        ("List_UpgradeEngineTurboSingle", "MaxScale"),
        ("List_UpgradeEngineTurboTwin", "MaxScale"),
        ("List_UpgradeEngineTurboQuad", "MaxScale"),
        ("List_UpgradeEngineDSC", "RedlineRPMScale"),
        ("List_UpgradeEngineCSC", "RedlineRPMScale"),
    )
    for table, col in fi_tables:
        try:
            row = con.execute(
                f"SELECT {col}, TorqueDropOffRPM0, TorqueDropOffRPM1, TorqueDropOffScale0, TorqueDropOffScale1 "
                f"FROM {table} WHERE EngineID = ? AND IsStock = 1",
                (engine_id,),
            ).fetchone()
        except sqlite3.Error:
            row = None
        if row is not None and row[0] is not None and abs(float(row[0]) - 1.0) >= FORZA_FI_EPS:
            return True, _dropoff_boost_max_psi(
                float(row[0]),
                float(row[1] or 0.0),
                float(row[2] or 0.0),
                float(row[3] if row[3] is not None else 1.0),
                float(row[4] if row[4] is not None else 1.0),
                w_mid,
            )
    return False, 0.0


def _query_fuel_and_boost(con: sqlite3.Connection, car_id: int, w_mid: float) -> dict[str, float]:
    """Fuel tank capacity (Data_Engine.GasTankSize, FM4 0x82819f08 / FH1 0x82becbd8) and
    forced-induction boost limit (FM4 0x822c7228 / FH1 0x82d23568)."""
    out: dict[str, float] = {}
    try:
        eng = con.execute(
            "SELECT e.EngineID, e.GasTankSize FROM List_UpgradeEngine u "
            "JOIN Data_Engine e ON e.EngineID = u.EngineID "
            "WHERE u.Ordinal = ? AND u.IsStock = 1",
            (car_id,),
        ).fetchone()
    except sqlite3.Error:
        return out
    if eng is None:
        return out
    if eng[1] is not None and float(eng[1]) > 0.0:
        out["fuel_max"] = float(eng[1])
    has_fi, boost_max = _query_forced_induction(con, int(eng[0]), w_mid)
    out["has_forced_induction"] = 1.0 if has_fi else 0.0
    out["boost_max"] = boost_max
    return out


def _query_forza_limits(con: sqlite3.Connection, name: str) -> dict[str, float] | None:
    """Forza CCarDynamics::GetMaxSpeed() (mph), GetMaxRPM() (rpm), GetMaxFuel() (GasTankSize),
    and GetMaxBoost() - 14.7 (psi) from one gamedb (FM4 0x822d5880 / 0x822ca530 / 0x822c6f60 /
    0x822c7228, FH1 0x82d32268 / 0x82d1d0d0 / 0x82d1d830 / 0x82d23568; research/cockpit.md)."""
    con.row_factory = sqlite3.Row
    car = con.execute("SELECT * FROM Data_Car WHERE lower(MediaName) = lower(?)", (name,)).fetchone()
    if car is None:
        return None
    rpm_info = _query_rpm_limits(con, car["Id"])
    if rpm_info is None:
        return None
    max_rpm, redline_rpm, w_mid = rpm_info
    out: dict[str, float] = {"tach": max_rpm, "redline": redline_rpm}
    out.update(_query_fuel_and_boost(con, car["Id"], w_mid))
    dt = con.execute(
        "SELECT d.DrivetrainID, t.DrivetypeID FROM List_UpgradeDrivetrain d "
        "JOIN Data_Drivetrain t ON t.DrivetrainID = d.DrivetrainID "
        "WHERE d.Ordinal = ? AND d.IsStock = 1",
        (car["Id"],),
    ).fetchone()
    if dt is None:
        return out
    gb = con.execute(
        "SELECT * FROM List_UpgradeDrivetrainTransmission WHERE DrivetrainID = ? AND IsStock = 1",
        (dt["DrivetrainID"],),
    ).fetchone()
    if gb is None:
        return out
    ratios = [
        float(gb[f"GearRatio{i}"])
        for i in range(1, int(gb["NumGears"]))
        if gb[f"GearRatio{i}"] is not None and float(gb[f"GearRatio{i}"]) > 0
    ]
    if not ratios or not gb["FinalDriveRatio"]:
        return out
    wheel_r = (
        _tyre_radius_m(car["FrontTireWidthMM"], car["FrontTireAspect"], car["FrontWheelDiameterIN"])
        if dt["DrivetypeID"] == 1
        else _tyre_radius_m(car["RearTireWidthMM"], car["RearTireAspect"], car["RearWheelDiameterIN"])
    )
    v_gear = (w_mid / (ratios[-1] * float(gb["FinalDriveRatio"]))) * wheel_r
    raw_drag_scale = 1.0 if car["GameDragScale"] is None else float(car["GameDragScale"])
    raw_torque_scale = 1.0 if car["GameTorqueScale"] is None else float(car["GameTorqueScale"])
    drag_scale = max(0.5, min(1.5, raw_drag_scale))
    torque_scale = max(0.5, min(1.5, raw_torque_scale))
    drag_total = float(car["BodyAeroLongitudinalDrag"]) * drag_scale * FORZA_DRAG_K + _stock_wing_drag(con, car["Id"])
    p_sim = float(car["SimPeakPower"] or 0.0)
    v_aero = (p_sim * torque_scale / drag_total) ** FORZA_AERO_EXP if drag_total > 0 and p_sim > 0 else v_gear
    is_cvt = gb["CVTShiftTime"] is not None and float(gb["CVTShiftTime"]) > 0.0
    v_max_ms = v_aero if is_cvt else min(v_gear, v_aero)
    if v_max_ms > 0:
        out["speed"] = v_max_ms * MPH_PER_MS
    return out


def eval_gauge_ticks(
    ticks: list[tuple[float, float]] | None,
    val: float,
    min_val: float,
    max_val: float,
) -> float:
    """Forza's analog gauge tick evaluator (FM4 0x82944320, FH1 0x82dd4bd0).
    NumTicks == 0 returns linear (val - min_val) / (max_val - min_val) (defensively
    returning 0.0 when max_val == min_val instead of raw XEX fdivs NaN/inf).
    Otherwise piecewise linear over [(0.0, min_val), *ticks, (1.0, max_val)] with
    endpoint params clamped to [-1, 1] and segment fraction clamped to [0, 1] via PPC
    fsel (FM4 0x829443e0..0x82944400, FH1 0x82dd4c90..0x82dd4cb0): on a zero-span
    segment hi_v == lo_v, val > lo_v divides to +inf -> fsel 1.0, while val <= lo_v
    divides to -inf or 0/0 NaN -> fsel 0.0."""
    if not ticks:
        return 0.0 if max_val == min_val else (val - min_val) / (max_val - min_val)
    lo_p, lo_v = 0.0, min_val
    i = 0
    n = len(ticks)
    while i < n:
        tp, tv = ticks[i]
        if val < tv:
            break
        lo_p, lo_v = tp, tv
        i += 1
    hi_p, hi_v = (1.0, max_val) if i == n else ticks[i]
    lo_p = max(-1.0, min(1.0, lo_p))
    hi_p = max(-1.0, min(1.0, hi_p))
    if hi_v == lo_v:
        t = 1.0 if val > lo_v else 0.0
    else:
        t = max(0.0, min(1.0, (val - lo_v) / (hi_v - lo_v)))
    return lo_p + t * (hi_p - lo_p)


def parked_gauge_param(
    family: str,
    ticks: list[tuple[float, float]] | None = None,
    limits: dict[str, float] | None = None,
) -> float | None:
    """Derived Forza idle/operating gauge parameter for undriven cockpit needles
    (CCar::UpdatePresentation FM4 0x82344c60..0x82344e5c / FH1 0x824d5df8..0x824d5ff4 ->
    SetAnalogGaugeInformation FM4 0x823a4548 / FH1 0x82dd4cc0).
    Returns None when required engine gamedb fields are unavailable (distinguishing
    missing DB rows from confirmed NA engines) so callers do not fabricate a pose.
    - fuel: full tank at spawn (FuelLoad=1.0 FM4 0x8281fe38, TuneGasTankFillMax=1.0 in
      PhysicsSettings.ini -> fuel_cur = fuel_max = Data_Engine.GasTankSize).
    - boost: idle intake gauge pressure 3.675 - 14.7 = -11.025 psi for forced-induction
      cars (0.0 for confirmed NA engines) over [-14.7, boost_max].
    - power: zero load at idle (0.0 HP).
    - slots 4..13 (oiltemp, oilpressure, watertemp, volt, gaugea..f): 0.0 (zero-initialized
      in CCarPresentation's ctor FM4 0x8294bd24 / FH1 0x82dda2e8 and never written)."""
    fam = family.lower()
    raw = list(ticks or [])
    lim = limits or {}
    if fam == "fuel":
        fuel_max = lim.get("fuel_max")
        if fuel_max is None or float(fuel_max) <= 0.0:
            return None
        return eval_gauge_ticks(raw, float(fuel_max), 0.0, float(fuel_max))
    if fam == "boost":
        if "has_forced_induction" not in lim or "boost_max" not in lim:
            return None
        has_fi = bool(lim["has_forced_induction"])
        val = (FORZA_IDLE_INTAKE_PSI - FORZA_ATMOS_PSI) if has_fi else 0.0
        return eval_gauge_ticks(raw, val, -FORZA_ATMOS_PSI, float(lim["boost_max"]))
    if fam == "power":
        return eval_gauge_ticks(raw, 0.0, 0.0, 1.0)
    return 0.0


def parked_needle(
    poses: dict[str, carbin.Section],
    gauge: Gauge | None,
    param: float,
) -> carbin.Section:
    """Pose a static undriven needle at `param` as Forza's runtime does (FM4 0x8236ff50 /
    FH1 0x8245a870: rotate the `_min` mesh linearly by `MaxRotation * param` about
    `GaugeAxis` through `GaugePivot`). Falls back to nearest authored pose only for
    non-rotating gauges where no rotation fit exists (e.g. FM4 NIS_510_70 sliding fuel)."""
    import copy
    import dataclasses

    if gauge is not None:
        deg = gauge.sweep_deg * param
        if abs(deg) < 1e-6:
            return gauge.rest

        def turn(v: carbin.Vertex) -> carbin.Vertex:
            return dataclasses.replace(
                v,
                position=rotate_about(v.position, gauge.pivot, gauge.normal, deg),
                normal=rotate_about(v.normal, _ZERO_VEC3, gauge.normal, deg),
            )

        out = copy.copy(gauge.rest)
        out.lod0_vertices = [turn(v) for v in gauge.rest.lod0_vertices]
        out.lod_vertices = [turn(v) for v in gauge.rest.lod_vertices]
        return out
    if param >= 0.75 and "max" in poses:
        return poses["max"]
    if 0.25 <= param < 0.75 and "mid" in poses:
        return poses["mid"]
    return poses.get("min") or next(iter(poses.values()))


def forza_dial_limits(name: str, gamedbs: list[Path]) -> dict[str, float]:
    """Forza CCarDynamics::GetMaxSpeed() (mph), GetMaxRPM() (rpm), and RedlineRPM from
    the first gamedb.slt holding `name`."""
    for db in gamedbs:
        if not db or not Path(db).exists():
            continue
        con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
        try:
            limits = _query_forza_limits(con, name)
        except (LookupError, ValueError, sqlite3.Error):
            limits = None
        finally:
            con.close()
        if limits is not None:
            return limits
    return {}


def _fit_ols_line(pts: list[tuple[float, float]]) -> tuple[float, float, float]:
    n = len(pts)
    mx, my = sum(x for x, _ in pts) / n, sum(y for _, y in pts) / n
    denom = sum((x - mx) ** 2 for x, _ in pts)
    if denom <= 1e-12:
        raise ValueError("degenerate tick abscissae")
    b = sum((x - mx) * (y - my) for x, y in pts) / denom
    a = my - b * mx
    residual = max(abs(a + b * x - y) for x, y in pts)
    return a, b, residual


def _wrap_single_tick(
    p0: float,
    v0_scaled: float,
    dial_max: float,
    sweep_deg: float,
) -> list[tuple[float, float]]:
    """Wrap a 1-tick table with Forza's (0.0, 0.0) and (1.0, maxVal) endpoints
    (FM4 0x82944320 / FH1 0x82dd4bd0)."""
    ep: list[tuple[float, float]] = []
    if p0 > 1e-6:
        ep.append((0.0, 0.0))
    ep.append((v0_scaled, p0 * sweep_deg))
    if p0 < 1.0 - 1e-6:
        ep.append((dial_max, sweep_deg))
    return ep


def calibrate_gauge(
    g: Gauge,
    ticks: list[tuple[float, float]] | None,
    dial_max: float | None = None,
) -> GaugeCalibration:
    """Fit angle = a + b x value over the tick table (angle = param x MaxRotation, as
    Forza rotates needles strictly linearly in FM4 0x8236ff70 / FH1 0x8245a890; values in
    mph or rpm). When CarAttribs.xml has 0 or 1 tick, Forza's tick evaluator (FM4
    0x82944320 / FH1 0x82dd4bd0) uses endpoints (0.0, 0.0) and (1.0, dial_max) supplied by
    CCarDynamics::GetMaxSpeed() / GetMaxRPM(). Multi-tick tables fit strictly over the
    authored ticks so dials pinned at 180 km/h (JDM speedos) are not distorted by a
    higher top speed. DSF can only draw a + b x value with a = 0, so `rest_deg` = a turns
    the rest pose onto 0 and `sweep` = |b| x unit; a negative b (counter-clockwise needle)
    flips the dial normal instead."""
    unit = GAUGE_UNITS[g.family]
    scale = MPH_PER_MS if g.family == "speed" else 1.0
    raw = list(ticks or [])
    pts = [(v * scale, p * g.sweep_deg) for p, v in raw]
    xs = {round(x, 6) for x, _ in pts}
    if len(xs) >= 2:
        a, b, residual = _fit_ols_line(pts)
        top = max(x for x, _ in pts)
        source = f"CarAttribs {len(pts)} ticks"
    else:
        if dial_max is None or dial_max <= 0:
            raise ValueError(f"{g.family}: no CarAttribs tick table and no gamedb dial_max")
        top = float(dial_max)
        ep = _wrap_single_tick(raw[0][0], raw[0][1] * scale, top, g.sweep_deg) if len(raw) == 1 else []
        ep_xs = {round(x, 6) for x, _ in ep}
        if len(ep_xs) >= 2 and max(ep_xs) - min(ep_xs) > 1e-3:
            a, b, residual = _fit_ols_line(ep)
            top = max(x for x, _ in ep)
            source = f"CarAttribs 1 tick + gamedb {dial_max:.1f}"
        else:
            a, b, residual = 0.0, g.sweep_deg / top, 0.0
            source = f"gamedb 0..{top:.1f}"
    return GaugeCalibration(
        g.family,
        GAUGE_IDS[g.family],
        max(1, round(abs(b) * unit)),
        b < 0,
        a,
        round(top, 1),
        round(residual, 2),
        source,
    )


def rotate_about(p, pivot, axis, deg: float):
    """Rotate point p right-handed about the line (pivot, unit axis)."""
    th = math.radians(deg)
    c, s = math.cos(th), math.sin(th)
    v = _sub(p, pivot)
    r = _add(_add(_scale(v, c), _scale(_cross(axis, v), s)), _scale(axis, _dot(axis, v) * (1 - c)))
    return _add(pivot, r)


def cockpit_parts(sections: list[carbin.Section]) -> tuple[dict, dict[str, dict[str, carbin.Section]]]:
    """(name -> section of the static cockpit, needle family -> {pose: section})."""
    static, needles = {}, {}
    for s in sections:
        m = NEEDLE.match(s.name)
        if m:
            needles.setdefault(m.group("family").lower(), {})[m.group("pose").lower()] = s
        else:
            static[s.name] = s
    return static, needles


@dataclass(frozen=True)
class CockpitOverrides:
    """Forza CameraOverrides cockpit fields (CCamDriver::vt[28], FM4 0x8267cf18 / FH1 0x8284ce80)."""

    eye_offset: tuple[float, float, float]  # Forza (+x right, +y up, +z forward)
    wheel_pos: tuple[float, float, float]  # CockpitWheelPositionOffset{X,Y,Z} (+z forward)
    wheel_rot: float  # CockpitWheelRotationOffset (rad, XMMatrixRotationX)
    source: str


_ZERO_VEC3 = (0.0, 0.0, 0.0)


def cockpit_overrides(name: str, gamedbs: list[Path]) -> CockpitOverrides:
    """Read Forza's seven cockpit CameraOverrides fields from the first gamedb with the car.
    CCamDriver::vt[28] (FM4 0x8267cf18, FH1 0x8284ce80) falls back to DEFAULT_EYE_OFFSET
    and zero wheel offsets only when all seven fields are zero; if any is non-zero, the row's
    literal CamCockpitOffset and CockpitWheelPosition/RotationOffset are used."""
    for db in gamedbs:
        if not db or not Path(db).exists():
            continue
        con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
        try:
            try:
                row = con.execute(
                    "SELECT o.CamCockpitOffsetX, o.CamCockpitOffsetY, o.CamCockpitOffsetZ, "
                    "o.CockpitWheelPositionOffsetX, o.CockpitWheelPositionOffsetY, "
                    "o.CockpitWheelPositionOffsetZ, o.CockpitWheelRotationOffset "
                    "FROM CameraOverrides o JOIN Data_Car c ON c.Id = o.CarId "
                    "WHERE lower(c.MediaName) = lower(?)",
                    (name,),
                ).fetchone()
            except sqlite3.OperationalError:
                short = con.execute(
                    "SELECT o.CamCockpitOffsetX, o.CamCockpitOffsetY, o.CamCockpitOffsetZ "
                    "FROM CameraOverrides o JOIN Data_Car c ON c.Id = o.CarId "
                    "WHERE lower(c.MediaName) = lower(?)",
                    (name,),
                ).fetchone()
                row = (*short, 0.0, 0.0, 0.0, 0.0) if short is not None else None
        except sqlite3.Error:
            row = None
        finally:
            con.close()
        if row is not None:
            vals = tuple(float(x) if x is not None else 0.0 for x in row)
            if not all(math.isfinite(x) for x in vals):
                continue
            if any(x != 0.0 for x in vals):
                return CockpitOverrides(vals[:3], vals[3:6], vals[6], f"{Path(db).name} CameraOverrides")
            return CockpitOverrides(
                DEFAULT_EYE_OFFSET,
                _ZERO_VEC3,
                0.0,
                f"{Path(db).name} CameraOverrides is zero: Forza default",
            )
    return CockpitOverrides(DEFAULT_EYE_OFFSET, _ZERO_VEC3, 0.0, "no CameraOverrides row: Forza default")


def eye_offset(name: str, gamedbs: list[Path]) -> tuple[tuple[float, float, float], str]:
    """CamCockpitOffset (x, y, z) from the first gamedb that has the car."""
    ov = cockpit_overrides(name, gamedbs)
    return ov.eye_offset, ov.source


def eye_anchor(
    name: str,
    gamedbs: list[Path],
    header_midpoint: tuple[float, float, float] | None = None,
    wheel: Wheel | None = None,
    *,
    rake_pose: tuple[float, float, float] | None = None,
) -> tuple[tuple[float, float, float], str]:
    """Forza cockpit camera anchor in carbin space (front -z).
    CCamDriver::vt[27] (FM4 0x8267ce90 via CCar+0x24::vt[7](9), FH1 0x8284cdf8 via
    CCar+0x28::vt[7](9)) reads CarPartPositions[PartId=9] (loaded by FM4 0x823c3be0). Falls back to the
    carbin header's CDriverControls hand-outer midpoint, then wheel.centre for stubs.
    When `rake_pose = (y_pivot, mid_z, theta)` is supplied (FH4 axle-pivot rake pitch),
    the unpitched database coordinate is pitched to match the cabin geometry."""
    for db in gamedbs:
        if not db or not Path(db).exists():
            continue
        con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
        try:
            row = con.execute(
                "SELECT p.PartPosX, p.PartPosY, p.PartPosZ "
                "FROM CarPartPositions p JOIN Data_Car c ON c.Id = p.Ordinal "
                "WHERE lower(c.MediaName) = lower(?) AND p.PartId = 9",
                (name,),
            ).fetchone()
        except sqlite3.Error:
            row = None
        finally:
            con.close()
        if row is not None and all(v is not None and math.isfinite(float(v)) for v in row):
            x, y, z = float(row[0]), float(row[1]), float(row[2])
            # FH1 placeholder/traffic cars (13 rows, e.g. BUS_TOUR_12, AUD_A4Avant_04)
            # carry an empty (0, 0, 0) PartId=9 entry; fall back to header/wheel.centre.
            if x != 0.0 or y != 0.0 or z != 0.0:
                pt = (x, y, -z)
                if rake_pose is not None and abs(rake_pose[2]) > 1e-6:
                    y_pivot, mid_z, theta = rake_pose
                    c, s = math.cos(theta), math.sin(theta)
                    dy, dz = pt[1] - y_pivot, pt[2] - mid_z
                    pt = (pt[0], y_pivot + dy * c + dz * s, mid_z - dy * s + dz * c)
                return pt, f"{Path(db).name} CarPartPositions[9]"
    if header_midpoint is not None:
        return header_midpoint, "cockpit header CDriverControls midpoint"
    if wheel is not None:
        return wheel.centre, "wheel centre fallback"
    return _ZERO_VEC3, "zero fallback"


def eye_point(anchor: Wheel | tuple[float, float, float], offset) -> tuple[float, float, float]:
    """Carbin space (front -z): anchor + (x, y, -z); CamCockpitOffset's +z is forward
    (CCamCockpit::Update, FM4 0x82687e74..0x82687e7c)."""
    base = anchor.centre if isinstance(anchor, Wheel) else anchor
    return (base[0] + offset[0], base[1] + offset[1], base[2] - offset[2])


def transform_cockpit_wheel(
    section: carbin.Section,
    pivot: tuple[float, float, float],
    pos_offset: tuple[float, float, float],
    rot_rad: float,
) -> carbin.Section:
    """Apply Forza's CockpitWheelRotationOffset and CockpitWheelPositionOffset to the cockpit
    steering_wheel section (ICarPresentation::SetSteeringWheelAngle, FM4 0x823143f8 /
    0x82363db0 XMMatrixRotationX). In carbin space (front -z), XMMatrixRotationX(+a) tilts
    the wheel top forward (right-handed -a about +x), then translates by (+dx, +dy, -dz)."""
    import copy
    import dataclasses

    if not (all(math.isfinite(x) for x in pos_offset) and math.isfinite(rot_rad)):
        raise ValueError(f"non-finite cockpit wheel override: pos={pos_offset!r}, rot={rot_rad!r}")
    has_pos = any(x != 0.0 for x in pos_offset)
    has_rot = rot_rad != 0.0
    if not has_pos and not has_rot:
        return section
    deg = -math.degrees(rot_rad)
    dx, dy, dz = pos_offset[0], pos_offset[1], -pos_offset[2]

    def move(v: carbin.Vertex) -> carbin.Vertex:
        p = rotate_about(v.position, pivot, (1.0, 0.0, 0.0), deg) if has_rot else v.position
        n = rotate_about(v.normal, _ZERO_VEC3, (1.0, 0.0, 0.0), deg) if has_rot else v.normal
        if has_pos:
            p = (p[0] + dx, p[1] + dy, p[2] + dz)
        return dataclasses.replace(v, position=p, normal=n)

    out = copy.copy(section)
    has_emboss = any(getattr(sub, "emboss", None) is not None for sub in section.subsections)
    pool0 = section.lod0_vertices
    if (
        (has_emboss or getattr(pool0, "quaternions", None) is not None)
        and isinstance(pool0, carbin._VertexPool)
        and pool0._items is None
    ):
        pos, nrm, uv0, uv1, ao = carbin.pool_arrays(pool0)
        new_pos, new_nrm = pos.copy(), nrm.copy()
        quats = pool0.quaternions.copy() if pool0.quaternions is not None else None
        if has_rot:
            rad = math.radians(deg)
            c_r, s_r = math.cos(rad), math.sin(rad)
            py, pz = new_pos[:, 1] - pivot[1], new_pos[:, 2] - pivot[2]
            new_pos[:, 1] = pivot[1] + py * c_r - pz * s_r
            new_pos[:, 2] = pivot[2] + py * s_r + pz * c_r
            ny, nz = new_nrm[:, 1].copy(), new_nrm[:, 2].copy()
            new_nrm[:, 1] = ny * c_r - nz * s_r
            new_nrm[:, 2] = ny * s_r + nz * c_r
            if quats is not None:
                qy, qz = quats[:, 1].copy(), quats[:, 2].copy()
                quats[:, 1] = qy * c_r - qz * s_r
                quats[:, 2] = qy * s_r + qz * c_r
        if has_pos:
            new_pos += (dx, dy, dz)
        out.lod0_vertices = carbin._VertexPool(
            None,
            (new_pos, new_nrm, uv0, uv1, ao),
            extra_arr=pool0._extra_arr,
            position_step=pool0._position_step,
            quaternions=quats,
        )
    else:
        out.lod0_vertices = [move(v) for v in section.lod0_vertices]
    out.lod_vertices = [move(v) for v in section.lod_vertices]
    if has_rot and has_emboss:
        rad = math.radians(deg)
        c_r, s_r = math.cos(rad), math.sin(rad)
        subs = []
        for sub in section.subsections:
            emb = getattr(sub, "emboss", None)
            if emb is not None:
                t_arr = emb.tangents.copy()
                ty = t_arr[:, 1].copy()
                tz = t_arr[:, 2].copy()
                t_arr[:, 1] = ty * c_r - tz * s_r
                t_arr[:, 2] = ty * s_r + tz * c_r
                s2 = copy.copy(sub)
                s2.emboss = dataclasses.replace(emb, tangents=t_arr)
                subs.append(s2)
            else:
                subs.append(sub)
        out.subsections = subs
    return out


@dataclass(frozen=True)
class PopupPanel:
    """One UPVH POPUP_HEADLAMP (0x4C48) panel binding read from the full entry's UPVH."""

    slot: int
    model: int
    pivot: tuple[float, float, float]  # DSF placed vehicle metres (from UPVH hinge)
    track: object  # panel_animation.Track (kind == POPUP_HEADLAMP)
    section: str | None = None  # optional explicit Forza section name (resolved in convert_interior if None)

    @property
    def skin(self) -> bytes:
        return bytes((self.slot & 0xFF, self.model & 0xFF, 0, 1))


@dataclass(frozen=True)
class PopupSwapPanels:
    """Paired UPVH POPUP_SWAP (0x4C53) bindings read from the full entry's UPVH."""

    down_slot: int
    down_model: int
    up_slot: int
    up_model: int
    down_sections: tuple[str, ...] = ()  # optional explicit Forza section names (tests)
    up_sections: tuple[str, ...] = ()

    @property
    def down_skin(self) -> bytes:
        return bytes((self.down_slot & 0xFF, self.down_model & 0xFF, 0, 1))

    @property
    def up_skin(self) -> bytes:
        return bytes((self.up_slot & 0xFF, self.up_model & 0xFF, 0, 1))


@dataclass
class CockpitFit:
    wheel: Wheel
    gauges: dict[str, Gauge]
    eye: tuple
    offset: tuple
    offset_source: str
    mirrors: dict[str, tuple]  # "left"/"right" (driver's view, Forza -x = left) -> glass centre
    static: dict
    needles: dict
    calibration: dict = field(default_factory=dict)  # family -> GaugeCalibration (speed, tach)
    digital: int = 0  # digital_gauge triangles (drawn as a blank display)
    source: str = "cockpit"  # "cockpit", or why the main carbin's cabin stands in
    wheel_source: str = "cockpit"
    lod0_atlases: bool = True  # cockpit carbins sample the _LOD0 atlases, the main carbin doesn't
    shell_skip: set = field(default_factory=set)  # main-carbin sections kept out of the shell too
    camera: tuple | None = None  # optional override head camera (Forza space)
    display_faces: int = 0  # digital_gauge triangles drawn textured (display_face)
    unturned: list = field(default_factory=list)  # drop_unturned: needles the host has no gauge record for
    digital_plan: object = None  # digital_dash.DigitalPlan: live digital displays (DSF's digital dials)
    digital_displays: dict = field(default_factory=dict)  # digital_displays' report
    eye_anchor: tuple | None = None  # Forza camera anchor (CarPartPositions[9], carbin space)
    anchor_source: str = ""
    wheel_offset: tuple[float, float, float] = _ZERO_VEC3  # CockpitWheelPositionOffset (Forza +z fwd)
    wheel_rotation: float = 0.0  # CockpitWheelRotationOffset (rad)
    parked_params: dict[str, float] = field(default_factory=dict)  # undriven needle family -> Forza idle param
    popup_panels: tuple[PopupPanel, ...] = ()  # UPVH POPUP_HEADLAMP panels from patch_hierarchy
    popup_swap: PopupSwapPanels | None = None  # UPVH POPUP_SWAP (0x4C53) pair from patch_hierarchy


# Main-carbin sections that make a cockpit when the cockpit carbin is a stub.
MAIN_CABIN = ("interior", "seatL", "seatR", "steering_wheel")
STUB_EXTENT = 0.5  # m: a real cockpit spans the cabin; stubs are a 0.2 m box per section
STUB_TRIANGLES = 1000  # real cockpits have tens of thousands (370Z 62,522)


def promote_lod(section: carbin.Section, lod: int | None = None) -> carbin.Section | None:
    """A copy of a main-carbin section whose finest LOD (or `lod`) poses as
    LOD 0, so the cockpit code (LOD-0 only) can use it."""
    import copy

    lods = sorted({sub.lod for sub in section.subsections if sub.lod > 0})
    if not lods:
        return None
    lod = lods[0] if lod is None else lod
    out = copy.copy(section)
    out.lod0_vertices = section.lod_vertices
    subs = []
    for sub in section.subsections:
        if sub.lod == lod:
            sub2 = copy.copy(sub)
            sub2.lod = 0
            subs.append(sub2)
    out.subsections = subs
    return out


def uv_map_stats(section: carbin.Section, sub: carbin.SubSection, transform) -> tuple[float, float]:
    """(anisotropy, density) of UV0 through `transform` (x_off, x_scale,
    y_off, y_scale) over the subsection's triangles, medians: the ratio of
    the singular values of the surface-to-UV map (1 = undistorted) and the
    square root of its determinant (UV units per metre). (inf, 0) when no
    triangle has area in both."""
    xo, xs, yo, ys = transform
    pool = section.vertices_for(sub)
    aniso, dens = [], []
    for tri in sub.triangles():
        p = [pool[i].position for i in tri]
        uv = [(pool[i].uv0[0] * xs + xo, pool[i].uv0[1] * ys + yo) for i in tri]
        e1, e2 = _sub(p[1], p[0]), _sub(p[2], p[0])
        l1 = math.sqrt(_dot(e1, e1))
        if l1 < 1e-9:
            continue
        x2 = _dot(e2, e1) / l1
        y2 = math.sqrt(max(0.0, _dot(e2, e2) - x2 * x2))
        if y2 < 1e-9:
            continue
        # Surface frame (0, 0), (l1, 0), (x2, y2) -> UV: J = [[a, b], [c, d]].
        du1, dv1, du2, dv2 = uv[1][0] - uv[0][0], uv[1][1] - uv[0][1], uv[2][0] - uv[0][0], uv[2][1] - uv[0][1]
        a, c = du1 / l1, dv1 / l1
        b, d = (du2 - a * x2) / y2, (dv2 - c * x2) / y2
        s, det = a * a + b * b + c * c + d * d, abs(a * d - b * c)
        r = math.sqrt(max(0.0, s * s / 4 - det * det))
        big, small = math.sqrt(s / 2 + r), math.sqrt(max(0.0, s / 2 - r))
        aniso.append(big / small if small > 1e-12 else math.inf)
        dens.append(math.sqrt(det))
    if not aniso:
        return math.inf, 0.0
    aniso.sort()
    dens.sort()
    return aniso[len(aniso) // 2], dens[len(dens) // 2]


def display_face(section: carbin.Section, sub: carbin.SubSection) -> carbin.SubSection | None:
    """A digital_gauge subsection whose second UV transform maps UV0 onto a
    picture of the display (undistorted and dense enough, see
    FACE_MAX_ANISOTROPY), as a textured copy (DISPLAY_FACE, that transform
    first); None for blank displays."""
    import copy

    if sub.material.lower() not in DIGITAL_TECHNIQUES or len(sub.uv_transform) < 8:
        return None
    face = tuple(sub.uv_transform[4:8])
    aniso, density = uv_map_stats(section, sub, face)
    if aniso > FACE_MAX_ANISOTROPY or density < FACE_MIN_DENSITY:
        return None
    out = copy.copy(sub)
    out.material = DISPLAY_FACE
    out.uv_transform = face + tuple(sub.uv_transform[:4]) + tuple(sub.uv_transform[8:])
    return out


def with_display_faces(section: carbin.Section) -> tuple[carbin.Section, int]:
    """The section with its textured display faces (display_face) swapped in,
    and how many triangles they hold."""
    import copy

    subs, faces = [], 0
    for sub in section.subsections:
        face = display_face(section, sub) if sub.lod == 0 else None
        if face is not None:
            faces += len(face.triangles())
        subs.append(face or sub)
    if not faces:
        return section, 0
    out = copy.copy(section)
    out.subsections = subs
    return out, faces
