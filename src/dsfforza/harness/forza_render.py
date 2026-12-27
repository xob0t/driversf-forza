"""The Forza reference render: a Forza car with Forza's own materials, placed as the
converter placed it, for `dsff render_compare` (research/render-compare.md) and
`dsff lamp_audit`.

The main carbin's vanilla body sections at one LOD (the LOD the converter drew the
entry from: `lods` in the build's per-car report), turned and moved into DSF car
space by the conversion's `Placement` (forza2dsf), and the Forza wheel model on the
hubs where the built car's wheels stand. Each subsection is drawn as Forza's race
shaders draw its technique (research/forza-materials.md, research/forza-lenses-re.md
§1, §2, §7):

- the texel from the technique's atlas (nodamage, Lights, wheel.xds) through
  m_UVOffsetScale, wrapped like Forza's sampler; one flat colour for swatches;
- paint techniques: texel x alpha + paint x (1 - alpha), the paint the built car's
  palette gives, through DSF's paint program (the same paint in both renders);
- trims: the texel times the technique's texel scale (PristinePaintScale or
  PaintScale), specular and reflection from `forza_materials.gloss_params` (the
  car's ShaderSettings.xml over the shared Normal.xml defaults);
- chrome: the texel times ChromeDiffuseScale under a reflection of CubeScale;
- alpha-tested badges and emblems cut at alpha 128;
- lamps, lenses, covers, and reflectors: decoded Forza `shaders_v16.fxobj` race
  pixel shaders (`ForzaLampSpec`, verified to 0.0 error against `tools/re/forza_lens.py`):
  Xenos `PWLGammaToLinear` RGB texture decode (alpha linear), per-car
  `ShaderSettings.xml` over shared `Normal.xml`/`.fxobj` defaults with CPU
  sRGB->linear float4 upload, exact FM4 vs FH1 unlit & glow maths, and `sqrt(linear)`
  multi-layer compositing with Xbox 360 unsigned `7e3` EDRAM `[0, 32)` clamping;
  passive optics (`detail_glass_*`, `lights_glass`, `glass`, `lights_gls_noemit`,
  `textured_reflector`, `reflector`) never emit light;
- windows: DSF's window glass (the same glass in both renders).

Every triangle carries its origin (section, technique, region, lamp function):
`ForzaScene.origins`, indexed by `scene.tag`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from dsfforza.game import car_render as cr

# Forza's specular in this renderer's light: what dsf_materials.gloss_material maps a
# Forza SpecularAmount onto (GLOSS_SPECULAR_SCALE) times DSF's (car_render.DSF_SPECULAR),
# and its reflection the same way (GLOSS_REFLECTION_SCALE): a gloss trim converted
# within the converter's caps draws alike in both renders.
FORZA_SPECULAR = cr.DSF_SPECULAR * 0.01
FORZA_REFLECTION = 0.5
CHROME_DEFAULTS = (2.0, 0.1)  # CubeScale, ChromeDiffuseScale (Shared.zip Normal.xml, the chrome techniques)
TILING_FLAT = 8.0  # |UV scale| above this on the Lights atlas: flat too
TILING_COLOUR = (0.006, 0.006, 0.007)  # linear
TYRE_COLOUR = (0.018, 0.018, 0.018)
LAMP_SHADING = cr.Shading(1.0, 0.04, 0.5, 1.0, 4.0 * FORZA_SPECULAR, 128.0, True)

# Xbox 360 Xenos unsigned 7e3 EDRAM color format (D3DFMT_A2B10G10R10F_EDRAM 0x1A2201BF,
# research/forza-lenses-re.md §1): render target holds sqrt(linear) in [0, 32) -> linear [0, 1024).
EDRAM_MAX_ENC = 32.0
EDRAM_MAX_LIN = EDRAM_MAX_ENC * EDRAM_MAX_ENC

# The black frit round the windows: on the atlas's white body area (alpha 0) in its UVs,
# drawn as gloss black (no texel; the converter's shared trim).
UNTEXTURED_BLACK = ("black_glass", "black_glass_breakable")
UNTEXTURED_GLASS = ("glass", "glass_2", "red_glass")
LAMP_GLASS_PREFIX = "lights_gls_"
LAMP_SECTION = re.compile(r"^(head|tail|fog|brake|indicator|signal|marker|reverse)\w*|^glass[lr]?(hl|tl)", re.I)

# --- Decoded Forza race lamp/lens/cover/reflector shaders (research/forza-lenses-re.md §1, §2, §7) ---


def srgb_to_linear_upload(c: float) -> float:
    """CPU sRGB->linear upload on float4 ShaderSettings RGB (FH1 0x8244d220, FM4 0x82346b90).
    Unclamped so HDR values > 1 (e.g. BrakeColor=2 -> 4.95385, 15 -> 589.70) pass verbatim."""
    a = abs(float(c))
    lin = a / 12.92 if a <= 0.04045 else ((a + 0.055) / 1.055) ** 2.4
    return math.copysign(lin, float(c))


def pwl_to_linear(g: np.ndarray) -> np.ndarray:
    """Xbox 360 Xenos hardware PWLGammaToLinear (sign_xyz=3 on Lights/nodamage atlases;
    research/forza-lenses-re.md §1). Exact match to tools/re/forza_lens.pwl."""
    g64 = np.clip(np.asarray(g, dtype=np.float64), 0.0, 1.0)
    scale = np.where(
        g64 >= 192.0 / 255.0,
        8.0 / 1024.0,
        np.where(g64 >= 96.0 / 255.0, 4.0 / 1024.0, np.where(g64 >= 64.0 / 255.0, 2.0 / 1024.0, 1.0 / 1024.0)),
    )
    offset = np.where(
        g64 >= 192.0 / 255.0,
        -1024.0,
        np.where(g64 >= 96.0 / 255.0, -256.0, np.where(g64 >= 64.0 / 255.0, -64.0, 0.0)),
    )
    v = g64 * (255.0 * 1024.0 * scale) + offset
    v = v + np.trunc(v * scale)
    return v / 1023.0


def _lin3(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (srgb_to_linear_upload(r), srgb_to_linear_upload(g), srgb_to_linear_upload(b))


# Linear AmbientColor shared by all lights_gls_* techniques in Normal.xml (0.7, 0.7, 0.6 sRGB).
_GLS_AMB = _lin3(0.7, 0.7, 0.6)

# Techniques whose vertex shader zeroes the SH ambient interpolant (and cube_dampner).
_SH_ZERO_TECHS = frozenset(
    {
        "head_light",
        "head_light2",
        "lights_glass",
        "detail_glass_clear",
        "detail_glass_red",
        "detail_glass_amber",
        "glass",
        "glass_2",
        "red_glass",
    }
)
# Opaque lamp techniques whose PS outputs alpha = min(1 + Fr, GlassMaxOpacity) (rest output 1.0).
_GMAX_ALPHA_PREFIXES = ("head_light", "tail_light", "reverse_light")

# Exact shared defaults per technique from FH1 & FM4 shaders_v16.fxobj CTAB overridden by
# shared Normal.xml (CPU sRGB->linear uploaded for float4 XML params; compiled .fxobj defaults
# already linear). FH1 and FM4 agree on every shared technique.
# Keys: lowercase param name -> float (scalar) or (r, g, b, a) tuple (linear RGB, raw alpha).
_LAMP_BASE_DEFAULTS: dict[str, object] = {
    "paintscale": 1.0,
    "ambientcolor": (0.1, 0.1, 0.1, 0.0),
    "cubescale": 1.0,
    "glasscolor": (1.0, 1.0, 1.0, 1.0),
    "glassmaxopacity": 1.0,
    "fresnelindex": 1.65,
    "fresnelscalar": 1.0,
    "dynamicenvlightmapdampner": 0.0,
    "darkvalues": 0.0,
    "lightvalues": 1.0,
    "direct": 0.1,
    "glancing": 0.4,
    "fresnelscale": 1.0,
    "fresnelpower": 5.0,
    "fresnelbiasa": 0.0,
}

_GLS_BASE: dict[str, object] = {
    "paintscale": 0.7,
    "ambientcolor": (*_GLS_AMB, 0.0),
    "glasscolor": (1.0, 1.0, 1.0, 1.0),
    "glassmaxopacity": 1.0,
    "fresnelindex": 1.65,
    "fresnelscalar": 1.0,
    "dynamicenvlightmapdampner": 0.0,
}

FORZA_LAMP_DEFAULTS: dict[str, dict[str, object]] = {
    # Lenses (detail_glass_*)
    "detail_glass_clear": {
        "paintscale": 0.2,
        "glasscolor": (*_lin3(0.2, 0.2, 0.2), 0.6),
        "glassmaxopacity": 0.7,
        "fresnelindex": 3.55,
        "fresnelscalar": 1.0,
        "dynamicenvlightmapdampner": 0.3,
    },
    "detail_glass_amber": {
        "paintscale": 0.2,
        "glasscolor": (0.0, 0.0, 0.0, 0.8),
        "glassmaxopacity": 0.7,
        "fresnelindex": 1.45,
        "fresnelscalar": 0.7,
        "dynamicenvlightmapdampner": 0.3,
    },
    "detail_glass_red": {
        "paintscale": 0.2,
        "glasscolor": (*_lin3(0.25, 0.0, 0.0), 0.0),
        "glassmaxopacity": 0.7,
        "fresnelindex": 1.65,
        "fresnelscalar": 0.7,
        "dynamicenvlightmapdampner": 0.3,
        "darkvalues": 0.0,
        "lightvalues": 1.0,
    },
    # Plain glass covers & red_glass
    "glass": {
        "glasscolor": (*_lin3(0.1, 0.1, 0.1), 0.3),
        "glassmaxopacity": 1.0,
        "fresnelindex": 3.55,
        "fresnelscalar": 0.6,
        "dynamicenvlightmapdampner": 0.3,
    },
    "glass_2": {
        "glasscolor": (*_lin3(0.1, 0.1, 0.1), 0.3),
        "glassmaxopacity": 1.0,
        "fresnelindex": 3.55,
        "fresnelscalar": 0.6,
        "dynamicenvlightmapdampner": 0.3,
    },
    "red_glass": {
        "glasscolor": (*_lin3(0.85, 0.0, 0.0), 0.6),
        "glassmaxopacity": 0.8,
        "fresnelindex": 3.0,
        "fresnelscalar": 1.0,
        "dynamicenvlightmapdampner": 0.3,
    },
    # Textured cover (lights_glass)
    "lights_glass": {
        "paintscale": 1.0,
        "glasscolor": (*_lin3(0.5, 0.5, 0.5), 0.0),
        "glassmaxopacity": 1.0,
        "fresnelindex": 1.65,
        "fresnelscalar": 1.0,
        "dynamicenvlightmapdampner": 0.0,
    },
    # Lamp glass (lights_gls_*)
    "lights_gls_noemit": {**_GLS_BASE},
    "lights_gls_tail_light": {**_GLS_BASE, "brakecolor": (*_lin3(0.7, 0.0, 0.0), 0.0)},
    "lights_gls_taillight2s": {
        **_GLS_BASE,
        "brakecolor": (*_lin3(0.7, 0.0, 0.0), 0.0),
        "taillightcolor": (*_lin3(0.5, 0.0, 0.0), 0.0),
    },
    "lights_gls_taillightst": {**_GLS_BASE, "taillightcolor": (1.0, 0.0, 0.0, 0.0)},
    "lights_gls_reverse_light": {**_GLS_BASE, "reverselightcolor": (*_lin3(0.6, 0.6, 0.6), 0.0)},
    "lights_gls_indicator_left": {**_GLS_BASE, "indicatorlightcolor": (*_lin3(1.0, 0.28, 0.0), 0.0)},
    "lights_gls_indicator_right": {**_GLS_BASE, "indicatorlightcolor": (*_lin3(1.0, 0.28, 0.0), 0.0)},
    "lights_gls_hidhead": {**_GLS_BASE, "hidheadlightcolor": (1.0, 1.0, 1.0, 0.0)},
    "lights_gls_oldhead": {**_GLS_BASE, "oldheadlightcolor": (*_lin3(1.0, 0.75, 0.5), 0.0)},
    # Reflectors
    "reflector": {
        "paintscale": 0.75,
        "cubescale": 0.5,
        "glasscolor": (1.0, 1.0, 1.0, 1.0),
        "dynamicenvlightmapdampner": 0.3,
    },
    "textured_reflector": {"paintscale": 0.3, "cubescale": 0.9, "dynamicenvlightmapdampner": 0.3},
    # Shared FM4/FH1 opaque lamps
    "head_light": {"paintscale": 0.3, "cubescale": 0.9, "dynamicenvlightmapdampner": 0.3},
    "head_light2": {"paintscale": 1.0, "cubescale": 1.0, "dynamicenvlightmapdampner": 0.3},
    "tail_light": {
        "paintscale": 0.3,
        "cubescale": 0.9,
        "dynamicenvlightmapdampner": 0.3,
        "brakecolor": (*_lin3(2.0, 0.0, 0.0), 0.0),
    },
    "tail_light_lod0": {
        "paintscale": 0.3,
        "cubescale": 0.9,
        "dynamicenvlightmapdampner": 0.3,
        "brakecolor": (*_lin3(2.0, 0.0, 0.0), 0.0),
    },
    "tail_light2": {
        "paintscale": 0.01,
        "cubescale": 0.6,
        "dynamicenvlightmapdampner": 0.3,
        "brakecolor": (*_lin3(0.6, 0.0, 0.0), 0.0),
    },
    "tail_light_on": {
        "paintscale": 1.0,
        "cubescale": 1.0,
        "dynamicenvlightmapdampner": 0.3,
        "brakecolor": (*_lin3(3.6, 0.0, 0.0), 1.0),
    },
    "reverse_light": {
        "paintscale": 0.3,
        "cubescale": 0.9,
        "glassmaxopacity": 0.8,
        "dynamicenvlightmapdampner": 0.3,
        "reverselightcolor": (1.0, 1.0, 1.0, 1.0),
    },
    "reverse_light_lod0": {
        "paintscale": 0.3,
        "cubescale": 0.9,
        "glassmaxopacity": 1.0,
        "dynamicenvlightmapdampner": 0.0,
        "reverselightcolor": (1.0, 1.0, 1.0, 1.0),
    },
    "white_brake": {
        "paintscale": 1.0,
        "cubescale": 1.0,
        "dynamicenvlightmapdampner": 0.3,
        "whitebrakecolor": (*_lin3(0.8, 0.0, 0.0), 1.0),
    },
    # FH1-specific opaque lamps (Normal.xml overrides linearised; .fxobj CTAB defaults already linear)
    "taillightst": {"taillightcolor": (0.4, 0.0, 0.0, 1.0)},
    "taillight2s": {"brakecolor": (1.5, 0.0, 0.0, 1.0), "taillightcolor": (0.4, 0.0, 0.0, 1.0)},
    "brkreverse": {"brakecolor": (1.5, 0.0, 0.0, 1.0), "reverselightcolor": (1.0, 1.0, 1.0, 1.0)},
    "brinl": {"brakecolor": (1.5, 0.0, 0.0, 1.0)},
    "brinr": {"brakecolor": (1.5, 0.0, 0.0, 1.0)},
    "lindtailside": {
        "brakecolor": (1.5, 0.0, 0.0, 1.0),
        "taillightcolor": (0.4, 0.0, 0.0, 1.0),
        "indicatorredlightcolor": (1.0, 0.0, 0.0, 1.0),
    },
    "rindtailside": {
        "brakecolor": (1.5, 0.0, 0.0, 1.0),
        "taillightcolor": (0.4, 0.0, 0.0, 1.0),
        "indicatorredlightcolor": (1.0, 0.0, 0.0, 1.0),
    },
    "indicator_left": {"indicatorlightcolor": (1.0, 0.28, 0.0, 1.0)},
    "indicator_right": {"indicatorlightcolor": (1.0, 0.28, 0.0, 1.0)},
    "linred": {"indicatorredlightcolor": (1.0, 0.0, 0.0, 1.0)},
    "rinred": {"indicatorredlightcolor": (1.0, 0.0, 0.0, 1.0)},
    "hidhead": {"hidheadlightcolor": (*_lin3(1.0, 0.8, 0.8), 1.0)},
    "oldhead": {"oldheadlightcolor": (*_lin3(1.4, 0.9, 0.6), 1.0)},
    "xenonhead": {"xenonheadlightcolor": (*_lin3(1.0, 1.0, 1.1), 1.0)},
    "fullbeam": {"fullbeamcolor": (*_lin3(1.0, 0.8, 0.8), 1.0)},
    "fogred": {"fogredcolor": (1.0, 0.0, 0.0, 1.0)},
    "fogwhite": {"fogwhitecolor": (0.8, 0.8, 0.8, 1.0)},
    "drlwhite": {"drlwhitecolor": (1.0, 1.0, 1.0, 1.0)},
    "drlwhiteswitch": {"drlwhitecolor": (1.0, 1.0, 1.0, 1.0)},
    "drlred": {"drlredcolor": (1.0, 0.0, 0.0, 1.0)},
    "drlorange": {"drlorangecolor": (1.0, 0.66, 0.0, 1.0)},
    "drlbrakered": {"drlredcolor": (1.0, 0.0, 0.0, 1.0)},
    "drlbrakeorange": {"drlorangecolor": (1.0, 0.66, 0.0, 1.0)},
    "drlinlwhite": {"drlwhitecolor": (1.0, 1.0, 1.0, 1.0)},
    "drlinrwhite": {"drlwhitecolor": (1.0, 1.0, 1.0, 1.0)},
    "drlinlred": {"drlredcolor": (1.0, 0.0, 0.0, 1.0)},
    "drlinrred": {"drlredcolor": (1.0, 0.0, 0.0, 1.0)},
    "drlinlorange": {"drlorangecolor": (1.0, 0.66, 0.0, 1.0)},
    "drlinrorange": {"drlorangecolor": (1.0, 0.66, 0.0, 1.0)},
    "slorange": {"sidelightsorangecolor": (1.0, 0.66, 0.0, 1.0)},
    "slinlorange": {"sidelightsorangecolor": (1.0, 0.66, 0.0, 1.0)},
    "slinrorange": {"sidelightsorangecolor": (1.0, 0.66, 0.0, 1.0)},
}

_GLOW_PARAM_NAMES = (
    "brakecolor",
    "reverselightcolor",
    "indicatorlightcolor",
    "indicatorredlightcolor",
    "taillightcolor",
    "hidheadlightcolor",
    "oldheadlightcolor",
    "xenonheadlightcolor",
    "fullbeamcolor",
    "fogredcolor",
    "fogwhitecolor",
    "drlwhitecolor",
    "drlredcolor",
    "drlorangecolor",
    "sidelightsorangecolor",
    "whitebrakecolor",
)

# Simple single-colour FH1 glow table: technique -> (colour_param, state_attr).
_FH1_SIMPLE_GLOW: dict[str, tuple[str, str]] = {
    "tail_light": ("brakecolor", "brake"),
    "tail_light2": ("brakecolor", "brake"),
    "tail_light_lod0": ("brakecolor", "brake"),
    "tail_light_on": ("brakecolor", "brake"),
    "lights_gls_tail_light": ("brakecolor", "brake"),
    "reverse_light": ("reverselightcolor", "reverse"),
    "reverse_light_lod0": ("reverselightcolor", "reverse"),
    "lights_gls_reverse_light": ("reverselightcolor", "reverse"),
    "indicator_left": ("indicatorlightcolor", "indicator_l"),
    "indicator_right": ("indicatorlightcolor", "indicator_r"),
    "lights_gls_indicator_left": ("indicatorlightcolor", "indicator_l"),
    "lights_gls_indicator_right": ("indicatorlightcolor", "indicator_r"),
    "linred": ("indicatorredlightcolor", "indicator_l"),
    "rinred": ("indicatorredlightcolor", "indicator_r"),
    "taillightst": ("taillightcolor", "lamps_on"),
    "lights_gls_taillightst": ("taillightcolor", "lamps_on"),
    "hidhead": ("hidheadlightcolor", "lamps_on"),
    "lights_gls_hidhead": ("hidheadlightcolor", "lamps_on"),
    "oldhead": ("oldheadlightcolor", "lamps_on"),
    "lights_gls_oldhead": ("oldheadlightcolor", "lamps_on"),
    "xenonhead": ("xenonheadlightcolor", "lamps_on"),
    "fullbeam": ("fullbeamcolor", "fullbeam"),
    "fogred": ("fogredcolor", "fog"),
    "fogwhite": ("fogwhitecolor", "fog"),
    "drlwhite": ("drlwhitecolor", "drl"),
    "drlred": ("drlredcolor", "drl"),
    "drlorange": ("drlorangecolor", "drl"),
    "slorange": ("sidelightsorangecolor", "sidelight"),
}

# Dual-intensity FH1 DRL/SL techniques: colour * primary * (0.5 + 0.5 * secondary).
_FH1_DUAL_GLOW: dict[str, tuple[str, str, str]] = {
    "drlbrakered": ("drlredcolor", "drl", "brake"),
    "drlbrakeorange": ("drlorangecolor", "drl", "brake"),
    "drlinlwhite": ("drlwhitecolor", "drl", "indicator_l"),
    "drlinrwhite": ("drlwhitecolor", "drl", "indicator_r"),
    "drlinlred": ("drlredcolor", "drl", "indicator_l"),
    "drlinrred": ("drlredcolor", "drl", "indicator_r"),
    "drlinlorange": ("drlorangecolor", "drl", "indicator_l"),
    "drlinrorange": ("drlorangecolor", "drl", "indicator_r"),
    "slinlorange": ("sidelightsorangecolor", "sidelight", "indicator_l"),
    "slinrorange": ("sidelightsorangecolor", "sidelight", "indicator_r"),
}

_FM4_GLOW: dict[str, tuple[str, str]] = {
    "tail_light": ("brakecolor", "brake"),
    "tail_light2": ("brakecolor", "brake"),
    "tail_light_lod0": ("brakecolor", "brake"),
    "tail_light_on": ("brakecolor", "brake"),
    "reverse_light": ("reverselightcolor", "reverse"),
    "reverse_light_lod0": ("reverselightcolor", "reverse"),
}

_FH1_COMBINED_TECHS = frozenset(
    {
        "taillight2s",
        "lights_gls_taillight2s",
        "brkreverse",
        "brinl",
        "brinr",
        "lindtailside",
        "rindtailside",
        "drlwhiteswitch",
    }
)


@dataclass(frozen=True)
class ForzaLampState:
    """Explicit Forza shader lamp state registers (decoupled from DSF's LampPlan).

    FM4 reads only `brake` (`brakeReverseAmount.x`) and `reverse` (`brakeReverseAmount.y`);
    FH1 reads `dynamicLightsAmount` (brake, reverse, indicator_l, indicator_r),
    `dynamicLights2` (lamps_on, fullbeam, drl, fog), and
    `dynamicLights3` (ind_mode_l, ind_mode_r, sidelight).
    """

    brake: float = 0.0
    reverse: float = 0.0
    indicator_l: float = 0.0
    indicator_r: float = 0.0
    lamps_on: float = 0.0
    fullbeam: float = 0.0
    drl: float = 0.0
    fog: float = 0.0
    ind_mode_l: float = 0.0
    ind_mode_r: float = 0.0
    sidelight: float = 0.0


FORZA_STATES: dict[str, ForzaLampState] = {
    "off": ForzaLampState(),
    "running": ForzaLampState(lamps_on=1.0, drl=1.0, sidelight=1.0),
    "drl": ForzaLampState(drl=1.0, sidelight=1.0),
    "head": ForzaLampState(lamps_on=1.0, drl=1.0, sidelight=1.0),
    "brake": ForzaLampState(brake=1.0, lamps_on=1.0, drl=1.0, sidelight=1.0),
    "reverse": ForzaLampState(reverse=1.0, lamps_on=1.0, drl=1.0, sidelight=1.0),
    "indicator_l": ForzaLampState(indicator_l=1.0, ind_mode_l=1.0, lamps_on=1.0, drl=1.0, sidelight=1.0),
    "indicator_r": ForzaLampState(indicator_r=1.0, ind_mode_r=1.0, lamps_on=1.0, drl=1.0, sidelight=1.0),
    "indicator": ForzaLampState(indicator_l=1.0, indicator_r=1.0, ind_mode_l=1.0, ind_mode_r=1.0),
    "fog": ForzaLampState(fog=1.0, lamps_on=1.0, drl=1.0, sidelight=1.0),
}


@dataclass(frozen=True)
class ForzaLampSpec:
    """Decoded Forza race pixel shader parameters for one lamp, lens, cover, or reflector."""

    technique: str
    family: str  # "lamp" | "reflector" | "lamp_glass" | "cover" | "lens" | "glass"
    fm4: bool
    sh_zero: bool
    damp_zero: bool
    paint_scale: float = 1.0
    ambient_color: tuple[float, float, float] = (0.1, 0.1, 0.1)
    cube_scale: float = 1.0
    glass_color: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    glass_max_opacity: float = 1.0
    fresnel_index: float = 1.65
    fresnel_scalar: float = 1.0
    env_dampner: float = 0.0
    dark_values: float = 0.0
    light_values: float = 1.0
    direct: float = 0.1
    glancing: float = 0.4
    fresnel_scale: float = 1.0
    fresnel_power: float = 5.0
    fresnel_bias_a: float = 0.0
    glow_colors: tuple[tuple[str, tuple[float, float, float]], ...] = ()

    def glow_color(self, name: str) -> tuple[float, float, float]:
        for k, v in self.glow_colors:
            if k == name:
                return v
        return (0.0, 0.0, 0.0)


def forza_lamp_family(technique: str) -> str:
    """Forza shader family matching tools/re/forza_lens.family."""
    t = technique.lower()
    if t.startswith("detail_glass"):
        return "lens"
    if t.startswith(LAMP_GLASS_PREFIX):
        return "lamp_glass"
    if t == "lights_glass":
        return "cover"
    if t in UNTEXTURED_GLASS:
        return "glass"
    if t == "reflector":
        return "reflector"
    return "lamp"


def is_forza_emitter(technique: str, *, fm4: bool = False) -> bool:
    """Whether `technique` emits light in Forza's race pixel shader."""
    t = technique.lower()
    if fm4:
        return t in _FM4_GLOW
    return t in _FH1_SIMPLE_GLOW or t in _FH1_DUAL_GLOW or t in _FH1_COMBINED_TECHS


def parse_forza_lamp_settings(car_dir: Path) -> dict[str, dict[str, object]]:
    """Read raw float4s. The reference shader linearises RGB on upload."""
    from dsfforza.convert import forza_materials as fm

    return fm.parse_lamp_settings(car_dir)


def forza_lamp_spec(
    technique: str,
    settings: dict[str, dict[str, object]] | None = None,
    *,
    fm4: bool = False,
    linearise_overrides: bool = True,
) -> ForzaLampSpec:
    """Resolve a ForzaLampSpec from car ShaderSettings over shared Normal.xml/.fxobj defaults."""
    t = technique.lower()
    merged: dict[str, object] = {**_LAMP_BASE_DEFAULTS, **FORZA_LAMP_DEFAULTS.get(t, {})}
    raw_own = (settings or {}).get(t, {})
    for k, v in raw_own.items():
        kl = k.lower()
        if kl == "lightsvalues":
            kl = "lightvalues"
        if isinstance(v, (tuple, list)):
            rgb = _lin3(v[0], v[1], v[2]) if linearise_overrides else (float(v[0]), float(v[1]), float(v[2]))
            a = float(v[3]) if len(v) > 3 else 0.0
            merged[kl] = (*rgb, a)
        else:
            merged[kl] = float(v)

    def _f(key: str) -> float:
        v = merged[key]
        return float(v[0]) if isinstance(v, (tuple, list)) else float(v)

    def _v4(key: str) -> tuple[float, float, float, float]:
        v = merged[key]
        if isinstance(v, (tuple, list)):
            return (float(v[0]), float(v[1]), float(v[2]), float(v[3]) if len(v) > 3 else 0.0)
        f = float(v)
        return (f, f, f, 0.0)

    amb = _v4("ambientcolor")
    glow_items = tuple((gk, _v4(gk)[:3]) for gk in _GLOW_PARAM_NAMES if gk in merged)
    sh0 = t in _SH_ZERO_TECHS
    return ForzaLampSpec(
        technique=t,
        family=forza_lamp_family(t),
        fm4=fm4,
        sh_zero=sh0,
        damp_zero=sh0,
        paint_scale=_f("paintscale"),
        ambient_color=amb[:3],
        cube_scale=_f("cubescale"),
        glass_color=_v4("glasscolor"),
        glass_max_opacity=_f("glassmaxopacity"),
        fresnel_index=_f("fresnelindex"),
        fresnel_scalar=_f("fresnelscalar"),
        env_dampner=_f("dynamicenvlightmapdampner"),
        dark_values=_f("darkvalues"),
        light_values=_f("lightvalues"),
        direct=_f("direct"),
        glancing=_f("glancing"),
        fresnel_scale=_f("fresnelscale"),
        fresnel_power=_f("fresnelpower"),
        fresnel_bias_a=_f("fresnelbiasa"),
        glow_colors=glow_items,
    )


def eval_forza_glow(spec: ForzaLampSpec, lin_t: np.ndarray, alpha_t: np.ndarray, state: ForzaLampState) -> np.ndarray:
    """Exact decoded Forza glow term (N, 3) linear RGB. Passive techniques always return 0."""
    n = len(alpha_t)
    t = spec.technique
    if spec.fm4:
        entry = _FM4_GLOW.get(t)
        if entry is None:
            return np.zeros((n, 3), np.float64)
        cname, sattr = entry
        amt = float(getattr(state, sattr))
        if amt == 0.0:
            return np.zeros((n, 3), np.float64)
        col = np.asarray(spec.glow_color(cname), dtype=np.float64)
        return lin_t * (col * amt)[None, :]
    if t in _FH1_SIMPLE_GLOW:
        cname, sattr = _FH1_SIMPLE_GLOW[t]
        amt = float(getattr(state, sattr))
        if amt == 0.0:
            return np.zeros((n, 3), np.float64)
        col = np.asarray(spec.glow_color(cname), dtype=np.float64)
        return alpha_t[:, None] * (col * amt)[None, :]
    if t in _FH1_DUAL_GLOW:
        cname, p_attr, s_attr = _FH1_DUAL_GLOW[t]
        amt = float(getattr(state, p_attr)) * (0.5 + 0.5 * float(getattr(state, s_attr)))
        if amt == 0.0:
            return np.zeros((n, 3), np.float64)
        col = np.asarray(spec.glow_color(cname), dtype=np.float64)
        return alpha_t[:, None] * (col * amt)[None, :]
    if t in _FH1_COMBINED_TECHS:
        col3 = _eval_fh1_combined_color(spec, state)
        return alpha_t[:, None] * col3[None, :]
    return np.zeros((n, 3), np.float64)


def _eval_fh1_combined_color(spec: ForzaLampSpec, st: ForzaLampState) -> np.ndarray:
    t = spec.technique
    if t in ("taillight2s", "lights_gls_taillight2s"):
        tc = np.asarray(spec.glow_color("taillightcolor"), np.float64)
        bc = np.asarray(spec.glow_color("brakecolor"), np.float64)
        return (tc + st.brake * (bc - tc)) * min(max(st.lamps_on + st.brake, 0.0), 1.0)
    if t == "brkreverse":
        bc = np.asarray(spec.glow_color("brakecolor"), np.float64)
        rc = np.asarray(spec.glow_color("reverselightcolor"), np.float64)
        return (bc + st.reverse * (rc - bc)) * min(max(st.brake + st.reverse, 0.0), 1.0)
    if t in ("brinl", "brinr"):
        bc = np.asarray(spec.glow_color("brakecolor"), np.float64)
        ind, mode = (st.indicator_l, st.ind_mode_l) if t == "brinl" else (st.indicator_r, st.ind_mode_r)
        return bc * (st.brake + mode * (ind - st.brake))
    if t in ("lindtailside", "rindtailside"):
        tc = np.asarray(spec.glow_color("taillightcolor"), np.float64) * st.lamps_on
        bc = np.asarray(spec.glow_color("brakecolor"), np.float64) * st.brake
        ic = np.asarray(spec.glow_color("indicatorredlightcolor"), np.float64)
        ind, mode = (st.indicator_l, st.ind_mode_l) if t == "lindtailside" else (st.indicator_r, st.ind_mode_r)
        base = np.maximum(tc, bc)
        return base + mode * (ic * ind - base)
    # drlwhiteswitch
    dc = np.asarray(spec.glow_color("drlwhitecolor"), np.float64)
    return dc * (st.drl * (1.0 - st.lamps_on))


def eval_forza_passes(
    spec: ForzaLampSpec,
    texel: np.ndarray,
    n: np.ndarray,
    view_dir: np.ndarray,
    sun_dir: np.ndarray,
    sun_colour: np.ndarray,
    sky: np.ndarray,
    env_lin: np.ndarray,
    state: ForzaLampState | None = None,
    *,
    lamp_rgb: np.ndarray | None = None,
    reflection_scaler: float = 1.0,
    cube_dampner: float = 1.0,
    shadow: float | np.ndarray = 1.0,
) -> list[tuple[str, np.ndarray, np.ndarray]]:
    """Vectorized closed-form Forza race pixel shader passes (verified 0.0 error vs forza_lens.spec).

    Returns a list of `(blend_mode, rgb_enc, alpha)` tuples where `rgb_enc` is in Forza's
    `sqrt(linear)` RT encoding (unclamped; call `composite_forza_passes` for EDRAM clamping)
    and `blend_mode` is one of `"opaque"`, `"alpha"`, `"mul"`, `"add"`.
    """
    n64 = np.asarray(n, dtype=np.float64)
    v64 = np.asarray(view_dir, dtype=np.float64)
    s64 = np.asarray(sun_dir, dtype=np.float64)
    if s64.ndim == 1:
        ndl = n64 @ s64
    else:
        ndl = np.einsum("ni,ni->n", n64, s64)
    ndv = np.clip(np.einsum("ni,ni->n", n64, v64), 0.0, 1.0)
    hl = np.clip(0.5 * ndl + 0.5, 0.0, 1.0) ** 2

    eta = spec.fresnel_index
    f0 = ((eta - 1.0) / (eta + 1.0)) ** 2
    fres = f0 + (1.0 - f0) * (1.0 - ndv) ** 5
    e2 = np.maximum(np.asarray(env_lin, dtype=np.float64), 0.0)
    sh_d = np.asarray(shadow, dtype=np.float64)
    if spec.env_dampner != 0.0 and not np.all(sh_d == 1.0):
        e2 = e2 * (1.0 + (sh_d - 1.0) * spec.env_dampner)

    tex64 = np.asarray(texel, dtype=np.float64)
    lin_t = pwl_to_linear(tex64[:, :3])
    alpha_t = np.clip(tex64[:, 3], 0.0, 1.0)
    fam = spec.family

    if fam == "lens":
        return _eval_lens_passes(spec, lin_t, ndv, e2)
    if fam == "glass":
        return _eval_plain_glass_passes(spec, hl, fres, e2, reflection_scaler)

    sun_c = np.ones(3, np.float64) if spec.fm4 else np.asarray(sun_colour, dtype=np.float64)
    sh = np.zeros_like(n64) if spec.sh_zero else np.asarray(sky, dtype=np.float64)
    damp = 0.0 if spec.damp_zero else float(cube_dampner)
    glow = _resolve_glow(spec, lin_t, alpha_t, state, lamp_rgb)

    if fam in ("lamp_glass", "cover"):
        return _eval_cover_or_gls_passes(spec, lin_t, alpha_t, hl, fres, sun_c, sh, e2, glow, reflection_scaler, damp)
    return _eval_opaque_lamp_passes(spec, lin_t, alpha_t, hl, fres, sun_c, sh, e2, glow, state, reflection_scaler)


def _eval_lens_passes(
    spec: ForzaLampSpec, lin_t: np.ndarray, ndv: np.ndarray, e2: np.ndarray
) -> list[tuple[str, np.ndarray, np.ndarray]]:
    if spec.technique == "detail_glass_red":
        filt = lin_t.copy()
        filt[:, 0] = spec.dark_values + (spec.light_values - spec.dark_values) * lin_t[:, 0]
    else:
        gc = np.asarray(spec.glass_color[:3], dtype=np.float64)
        filt = lin_t + gc[None, :]
    p0 = np.sqrt(np.maximum(filt, 0.0))
    p_ndv = np.where(
        ndv > 0.0, np.power(np.maximum(ndv, 0.0), spec.fresnel_power), 1.0 if spec.fresnel_power == 0.0 else 0.0
    )
    k = spec.glancing + (spec.direct - spec.glancing) * (spec.fresnel_scale * p_ndv + spec.fresnel_bias_a)
    p1 = e2 * k[:, None]
    ones = np.ones(len(ndv), dtype=np.float64)
    return [("mul", p0, ones), ("add", p1, ones)]


def _eval_plain_glass_passes(
    spec: ForzaLampSpec, hl: np.ndarray, fres: np.ndarray, e2: np.ndarray, reflection_scaler: float
) -> list[tuple[str, np.ndarray, np.ndarray]]:
    fr_raw = spec.fresnel_scalar * reflection_scaler * fres
    fr = np.clip(fr_raw, 0.0, 1.0)
    gc_rgb = np.asarray(spec.glass_color[:3], dtype=np.float64)
    gc = gc_rgb[None, :] * (0.4 + 0.6 * hl)[:, None]
    c = gc + (e2 - gc) * fr[:, None]
    a = np.minimum(np.maximum(spec.glass_color[3] + fr_raw, 0.0), spec.glass_max_opacity)
    return [("alpha", np.sqrt(np.maximum(c, 0.0)), a)]


def _eval_cover_or_gls_passes(
    spec: ForzaLampSpec,
    lin_t: np.ndarray,
    alpha_t: np.ndarray,
    hl: np.ndarray,
    fres: np.ndarray,
    sun_c: np.ndarray,
    sh: np.ndarray,
    e2: np.ndarray,
    glow: np.ndarray,
    reflection_scaler: float,
    damp: float,
) -> list[tuple[str, np.ndarray, np.ndarray]]:
    fr_raw = spec.fresnel_scalar * reflection_scaler * fres
    fr = np.clip(fr_raw * (damp if spec.family == "lamp_glass" else 1.0), 0.0, 1.0)
    gc = np.asarray(spec.glass_color[:3], dtype=np.float64)[None, :]
    amb_c = np.asarray(spec.ambient_color, dtype=np.float64)[None, :]
    dir_term = gc * spec.paint_scale * sun_c[None, :] * hl[:, None]
    c = lin_t * (gc * amb_c * sh + dir_term + (e2 - dir_term) * fr[:, None]) + glow
    if spec.family == "cover":
        a = np.minimum(np.maximum(np.maximum(alpha_t, spec.glass_color[3]) + fr_raw, 0.0), spec.glass_max_opacity)
    else:
        a = np.full(len(alpha_t), spec.glass_max_opacity, dtype=np.float64)
    return [("alpha", np.sqrt(np.maximum(c, 0.0)), a)]


def _eval_opaque_lamp_passes(
    spec: ForzaLampSpec,
    lin_t: np.ndarray,
    alpha_t: np.ndarray,
    hl: np.ndarray,
    fres: np.ndarray,
    sun_c: np.ndarray,
    sh: np.ndarray,
    e2: np.ndarray,
    glow: np.ndarray,
    state: ForzaLampState | None,
    reflection_scaler: float,
) -> list[tuple[str, np.ndarray, np.ndarray]]:
    gc = np.asarray(spec.glass_color[:3], dtype=np.float64)[None, :] if spec.family == "reflector" else 1.0
    amb_c = np.asarray(spec.ambient_color, dtype=np.float64)[None, :]
    is_wb = spec.technique == "white_brake"
    wb_on = is_wb and state is not None and state.brake > 0.0
    tint = np.asarray(spec.glow_color("whitebrakecolor"), dtype=np.float64)[None, :] if wb_on else 1.0
    if spec.fm4:
        c = amb_c * sh + lin_t * (gc * tint * spec.paint_scale * hl[:, None] + spec.cube_scale * e2) + glow
    else:
        c = (
            lin_t * (gc * tint * (spec.paint_scale * sun_c[None, :] * hl[:, None] + amb_c * sh) + spec.cube_scale * e2)
            + glow
        )
    fr_raw = spec.fresnel_scalar * reflection_scaler * fres
    if spec.family == "reflector":
        a = np.minimum(np.maximum(np.maximum(alpha_t, spec.glass_color[3]) + fr_raw, 0.0), spec.glass_max_opacity)
    elif is_wb:
        a = np.minimum(np.maximum(1.0 + fr_raw, 0.0), spec.glass_max_opacity)
    elif spec.technique.startswith(_GMAX_ALPHA_PREFIXES):
        a = np.minimum(1.0 + fr_raw, spec.glass_max_opacity)
    else:
        a = np.ones(len(alpha_t), dtype=np.float64)
    return [("opaque", np.sqrt(np.maximum(c, 0.0)), a)]


def _resolve_glow(
    spec: ForzaLampSpec,
    lin_t: np.ndarray,
    alpha_t: np.ndarray,
    state: ForzaLampState | None,
    lamp_rgb: np.ndarray | None,
) -> np.ndarray:
    if state is not None:
        return eval_forza_glow(spec, lin_t, alpha_t, state)
    if lamp_rgb is None or spec.family in ("lens", "cover", "glass", "reflector"):
        return np.zeros((len(alpha_t), 3), dtype=np.float64)
    if spec.technique in ("lights_gls_noemit", "textured_reflector"):
        return np.zeros((len(alpha_t), 3), dtype=np.float64)
    lrgb = np.asarray(lamp_rgb, dtype=np.float64)
    if spec.fm4 and spec.technique in _FM4_GLOW:
        return lin_t * lrgb
    return alpha_t[:, None] * lrgb


def composite_forza_passes(
    dst_enc: np.ndarray,
    passes: list[tuple[str, np.ndarray, np.ndarray]],
    clamp: float = EDRAM_MAX_ENC,
) -> np.ndarray:
    """Blend Forza passes over `dst_enc` (sqrt-encoded RGB) in order with unsigned clamp [0, clamp]."""
    dst = np.asarray(dst_enc, dtype=np.float64).copy()
    for mode, rgb_enc, alpha in passes:
        src = np.clip(rgb_enc, 0.0, clamp)
        a = np.clip(alpha, 0.0, 1.0)[:, None]
        if mode == "opaque":
            dst = src
        elif mode == "mul":
            dst = np.clip(dst * src, 0.0, clamp)
        elif mode == "add":
            dst = np.clip(dst + src, 0.0, clamp)
        else:  # "alpha" (SRCALPHA, INVSRCALPHA in sqrt(linear) space)
            dst = np.clip(src * a + dst * (1.0 - a), 0.0, clamp)
    return dst


def _forza_env_and_sky(
    n: np.ndarray, ray: np.ndarray, lighting: cr.Lighting
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(sun_colour, sky, env_lin) from car_render's studio light for Forza race shaders."""
    refl = ray - 2.0 * np.einsum("ni,ni->n", ray, n)[:, None] * n
    env_lin = np.clip(cr._environment(refl) * lighting.env, 0.0, None)
    sky = (cr.GROUND_AMBIENT + (cr.SKY_AMBIENT - cr.GROUND_AMBIENT) * (1.0 + n[:, 1:2]) / 2.0) * lighting.ambient
    sky = np.repeat(sky, 3, axis=1)
    sun_c = np.full(3, cr.KEY_POWER * lighting.key, dtype=np.float64)
    return sun_c, sky, env_lin


def _sample_lamp_rgb(lamp: np.ndarray | None, lamp_rgb: np.ndarray | None, count: int) -> np.ndarray | None:
    if lamp is None or lamp_rgb is None:
        return None
    out = np.zeros((count, 3), dtype=np.float64)
    on = lamp >= 0
    if on.any():
        out[on] = lamp_rgb[lamp[on]]
    return out


def shade_forza_opaque(
    mat: cr.Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    lighting: cr.Lighting,
    forza_state: ForzaLampState | None,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray | None,
) -> np.ndarray:
    """Shade an opaque Forza lamp/reflector/opaque-lights_gls material into linear HDR RGB."""
    spec: ForzaLampSpec = mat.forza_lamp
    texel = cr._sample(mat.texture, uv) if mat.texture is not None else np.zeros((len(n), 4), np.float32)
    sun_c, sky, env_lin = _forza_env_and_sky(n, ray, lighting)
    lrgb = None if forza_state is not None else _sample_lamp_rgb(lamp, lamp_rgb, len(n))
    passes = eval_forza_passes(spec, texel, n, -ray, light, sun_c, sky, env_lin, forza_state, lamp_rgb=lrgb)
    enc = np.clip(passes[-1][1], 0.0, EDRAM_MAX_ENC)
    return (enc * enc).astype(np.float32)


def composite_forza_layer(
    behind_lin: np.ndarray,
    behind_alpha: np.ndarray,
    mat: cr.Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    lighting: cr.Lighting,
    forza_state: ForzaLampState | None,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Composite one transparent Forza lens/cover/glass/lamp_glass layer in sqrt(linear) space."""
    spec: ForzaLampSpec = mat.forza_lamp
    texel = cr._sample(mat.texture, uv) if mat.texture is not None else np.zeros((len(n), 4), np.float32)
    sun_c, sky, env_lin = _forza_env_and_sky(n, ray, lighting)
    lrgb = None if forza_state is not None else _sample_lamp_rgb(lamp, lamp_rgb, len(n))
    passes = eval_forza_passes(spec, texel, n, -ray, light, sun_c, sky, env_lin, forza_state, lamp_rgb=lrgb)
    dst_enc = np.sqrt(np.clip(behind_lin, 0.0, EDRAM_MAX_LIN))
    out_enc = composite_forza_passes(dst_enc, passes, clamp=EDRAM_MAX_ENC)
    out_lin = (out_enc * out_enc).astype(np.float32)
    if spec.family == "lens":
        p1_lin = np.clip(passes[1][1], 0.0, EDRAM_MAX_ENC) ** 2
        new_a = np.clip(np.maximum(behind_alpha, p1_lin.max(axis=1)), 0.0, 1.0).astype(np.float32)
    else:
        a = np.clip(passes[0][2], 0.0, 1.0)
        a_lin = 1.0 - (1.0 - a) ** 2
        new_a = np.where(behind_alpha >= 0.999, 1.0, 1.0 - (1.0 - behind_alpha) * (1.0 - a_lin)).astype(np.float32)
    return out_lin, new_a


# Regions of the comparison (render_compare.REGIONS).
BODY, TRIMS, CHROME, GLASS, PLATES, BADGES, WHEELS, FRONT_LAMPS, REAR_LAMPS = (
    "body",
    "trims",
    "chrome",
    "glass",
    "plates",
    "badges",
    "wheels",
    "front_lamps",
    "rear_lamps",
)
COCKPIT, GAUGES, CABIN, DISPLAYS = "cockpit", "gauges", "cabin", "displays"
CABIN_SECTION = re.compile(r"^(interior|seat|steering_wheel|dash|cagerace|driver)", re.I)


@dataclass(frozen=True)
class Origin:
    """Where a reference triangle came from."""

    section: str
    technique: str
    region: str
    function: str = ""  # lamps: lights.TECHNIQUE_FUNCTION's function, "lens", "cover", "reflector", "lamp"
    role: str = ""


@dataclass
class ForzaScene:
    scene: cr.Scene
    origins: list[Origin]
    lod: int
    notes: dict = field(default_factory=dict)


def lamp_function(technique: str, section: str, family: str | None) -> str | None:
    """The lamp part a technique is (None: not a lamp part)."""
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert import lights

    t = technique
    entry = lights.TECHNIQUE_FUNCTION.get(t)
    if entry is not None:
        return entry[0]
    if t in lights.REFLECTORS:
        return "reflector"
    if t in lights.LAMP_COVERS or t.startswith(LAMP_GLASS_PREFIX):
        return "cover"
    if family == "lights":
        return "lamp" if LAMP_SECTION.match(fm.glass_name(section)) or t.startswith("lights_") else "lamp_trim"
    return None


def region_of(section: str, technique: str, role: str, family: str | None, front: bool) -> tuple[str, str]:
    """(region, lamp function) of a body subsection's triangle."""
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert.cockpit.chase_lamps import is_lamp_part

    t = fm.technique_source(technique).lower()
    # Main-carbin cabin sections also carry exterior emitters and their optics (#816).
    if (CABIN_SECTION.match(section) or t in ("interior", "interior_banner")) and not is_lamp_part(t):
        return CABIN, ""
    if is_window(section, t):
        return GLASS, ""
    function = lamp_function(t, section, family)
    if function is not None and function != "lamp_trim":
        return (FRONT_LAMPS if front else REAR_LAMPS), function
    if t in ("numberplate", "numplate", "numberplate_body"):
        return PLATES, ""
    if "badge" in t or "emblem" in t:
        return BADGES, ""
    if role == fm.PAINT:
        return BODY, ""
    if role == fm.GLASS:
        return GLASS, ""
    if role == fm.CHROME:
        return CHROME, ""
    if role == fm.TYRE:
        return WHEELS, ""
    return TRIMS, ""


def is_window(section: str, technique: str) -> bool:
    """A window drawn with the lamp-cover technique `glass` (FH1 cars' windscreens and side
    windows): the converter keeps those as window glass (dsf_materials.WINDOW_SECTIONS)."""
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza_materials as fm

    return technique.lower() == "glass" and fm.glass_name(section) in dm.WINDOW_SECTIONS


class _Atlases:
    """Forza atlases as float arrays (h, w, 4), sRGB as stored, per family."""

    def __init__(self, folder: Path, lod0: bool = False):
        from dsfforza.convert import forza_materials as fm

        self.raw = fm.AtlasCache(folder, lod0=lod0)
        self.arrays: dict[str, np.ndarray | None] = {}

    def get(self, family: str | None) -> np.ndarray | None:
        if family is None:
            return None
        if family not in self.arrays:
            try:
                w, h, rgba = self.raw.get(family)
            except (FileNotFoundError, OSError, ValueError):
                self.arrays[family] = None
            else:
                self.arrays[family] = np.frombuffer(bytes(rgba), np.uint8).reshape(h, w, 4).astype(np.float32) / 255
        return self.arrays[family]


def _settings(folder: Path) -> dict:
    from dsfforza.convert import forza_materials as fm

    try:
        return fm.shader_settings(folder)
    except OSError:
        return {}


def _gloss_shading(gloss, base: cr.Shading | None = None) -> cr.Shading:
    if gloss is None:
        return base or cr.Shading(1.0, 0.04, 0.0, 1.0, 0.0, 1.0, True)
    return cr.Shading(
        1.0,
        float(gloss.f0) if gloss.fresnel_scalar is not None else 1.0,
        float(gloss.reflection * FORZA_REFLECTION),
        1.0,
        float(gloss.specular * FORZA_SPECULAR),
        float(max(1.0, gloss.power)),
        True,
    )


def _reference_decal(m, t, own, gloss, paint, *, wheel, factory_livery=False):
    from dsfforza.convert import decals

    # The reference reads Xenos PWL source bytes, independently of the DSF DDS.
    m.pwl = True
    m.decal = True
    m.alpha_test = t in decals.CUTOUT | decals.WHEEL
    m.paint = paint
    m.paint_blend = t in decals.BODY | decals.TRIMS | {"badge2", "emblem", "stripe_badge"} and not (
        factory_livery and t in decals.STOCK_RGB
    )
    m.paint_scale = own.get("PaintScale", 1.0)
    if t in decals.STOCK_PAINT:
        m.program = "paint"
        m.shading = cr.dsf_shading("paint")
    elif t == "stripe_badge":
        # FH1 0xDDABC / FM4 0x3F4F4 CTAB defaults; separate stripe coat optics
        # from the underlying live body palette (#806, car_render._configure_vehicle_material).
        index = max(1.0, own.get("FresnelIndex", 1.65))
        f0 = ((index - 1.0) / (index + 1.0)) ** 2
        scalar = max(0.0, own.get("FresnelScalar", 1.0))
        m.program = "paint"
        m.decal_coat = (f0, scalar)
        m.shading = cr.Shading(1.0, f0, scalar, 1.0, 0.0, 1.0, True)
    else:
        m.shading = _gloss_shading(gloss)
        if gloss is not None:
            m.shading = cr.Shading(
                1, gloss.f0, gloss.fresnel_scalar, 1, gloss.specular * FORZA_SPECULAR, gloss.power, True
            )
        if t in {"badge", "brake_badge"}:
            m.scale = own.get("PaintScale", 0.5 if t == "badge" else 1.0)
        elif t == "emblem":
            m.scale = own.get("PaintScale", 0.13)
            m.paint_scale = m.scale**2
            m.cube_tint = own.get("CubeScale", 0.8)
        elif wheel:
            m.ink_tint = tuple(own.get("TintColor." + c, 1.0) for c in "rgb")
        elif t != "dullplastic":
            m.scale = own.get("PristinePaintScale", 1.0)
    return m


class _Materials:
    """One car_render.Material per (technique, family, UV kind, swatch colour)."""

    def __init__(
        self,
        folder: Path,
        paint: cr.Paint,
        lod0: bool = False,
        classifier=None,
        paint_trims: bool = True,
        *,
        fm4: bool | None = None,
        factory_livery: bool = False,
    ):
        """paint_trims: the paint shows through the low-alpha texels of paint-blending
        techniques (PAINT_TECHNIQUES, e.g. liveries, trim_decal); not in the cockpit, whose
        PaintColor isn't the body's."""
        from dsfforza.convert import dsf_materials
        from dsfforza.convert import forza_materials as fm

        self.trim_settings = {}
        self.trim_root = None
        self.paint_trims = paint_trims
        self.factory_livery = factory_livery
        self.atlases = _Atlases(folder, lod0)
        self.settings = _settings(folder)
        self.lamp_settings = parse_forza_lamp_settings(folder)
        self.fm4 = dsf_materials.fm4_car(folder) if fm4 is None else fm4
        try:  # a wheel's own chain: Tire/Normal.xml's race sections and its archive's file (#424)
            self.wheel_settings = fm.wheel_shader_settings(folder)
        except OSError:
            self.wheel_settings = {}
        self.paint = paint
        self.classifier = classifier or fm.classify
        self.materials: list[cr.Material] = []
        self.index: dict = {}

    def _make_forza_lamp(self, tech: str, t: str, tex: np.ndarray | None) -> cr.Material:
        spec = forza_lamp_spec(t, self.lamp_settings, fm4=self.fm4)
        transparent = spec.family in ("lens", "cover", "glass") or (
            spec.family == "lamp_glass" and spec.glass_max_opacity < 0.999
        )
        m = cr.Material(
            "lens" if transparent else "textured",
            None if spec.family == "glass" else tex,
            np.array(TILING_COLOUR, np.float32),
            forza_lamp=spec,
            program="forza_lens" if transparent else "forza_lamp",
            name=tech,
        )
        # Passive optical techniques (detail_glass_*, lights_glass, glass, lights_gls_noemit,
        # textured_reflector, reflector) never emit; head_light stays emissive=True only for
        # render_compare's LampPlan-driven day_lit mode (eval_forza_glow always returns 0 for it).
        m.emissive = is_forza_emitter(t, fm4=self.fm4) or (not transparent and t.startswith("head_light"))
        return m

    def get(self, section, sub, wheel: bool = False) -> tuple[int | None, str, str | None]:
        """(material index or None to leave out, role, family) of a subsection."""
        from dsfforza.convert import decals
        from dsfforza.convert import forza_materials as fm

        classifier = fm.classify_wheel if wheel else self.classifier
        sm = fm.resolve(section, sub, classifier)
        stock = (
            self.factory_livery
            and not wheel
            and decals.stock_rgb(
                sm.technique.lower(), outside=classifier is fm.classify or fm.is_cockpit_exterior(section.name)
            )
        )
        if stock and sm.technique == "liveryBadge":
            sm.role, sm.family = fm.classify(sm.technique, factory_livery=True)
        if sm.role == fm.SKIP or sm.kind == "none":
            return None, sm.role, sm.family
        tech = sm.technique
        if not wheel and tech.lower() in self.trim_settings:
            key = ("trim", tech.lower())
            if key not in self.index:
                self.index[key] = len(self.materials)
                self.materials.append(self._trim(tech.lower()))
            return self.index[key], sm.role, sm.family
        if is_window(section.name, tech):
            key = ("window",)
            if key not in self.index:
                self.index[key] = len(self.materials)
                self.materials.append(cr.Material("glass", None, np.zeros(3, np.float32), program="glass", name=tech))
            return self.index[key], fm.GLASS, None
        # These programs always read UV0, including repeated tiles and
        # small footprints. The chassis atlas swatch heuristics don't apply.
        direct = stock or (self.paint_trims and tech.lower() in decals.EXTERIOR | decals.WHEEL)
        swatch = None
        if not direct and sm.kind == "swatch" and sm.family:
            atlas = self.atlases.raw.get(sm.family) if self.atlases.get(sm.family) is not None else None
            swatch = fm.footprint_colour(atlas, sm.bounds) if atlas is not None else None
        # Tiling UVs: the Lights atlas wraps (the Mustang GT 05's bowls sit in tiles -3, 0 and 3,
        # research/lights.md); elsewhere they read a global texture of the shader (tread,
        # carbon, grille mesh) we don't have: one flat dark colour.
        flat = (
            not direct
            and sm.kind == "tiling"
            and (sm.family != fm.LIGHTS or max(abs(sub.uv_transform[1]), abs(sub.uv_transform[3])) > TILING_FLAT)
        )
        key = (
            tech,
            sm.role,
            sm.family,
            sm.kind if sm.kind != "tiling" else ("flat" if flat else "wrap"),
            swatch,
            direct,
        )
        if key not in self.index:
            self.index[key] = len(self.materials)
            self.materials.append(self._make(tech, sm, swatch, flat, wheel, direct=direct))
        return self.index[key], sm.role, sm.family

    def _trim(self, t):
        from dsfforza.convert import forza_materials as fm
        from dsfforza.convert import trims

        surface = trims.surface(t, self.trim_settings[t])
        tex = None
        if t in trims.SHARED:
            w, h, data = fm._decoded(self.trim_root / trims.SHARED[t])
            tex = np.frombuffer(data, np.uint8).reshape(h, w, 4).astype(np.float32) / 255
        elif t in trims.RGB:
            tex = self.atlases.get(fm.NODAMAGE)
        m = cr.Material(
            "trim_alpha" if t in trims.CLIPPED else "textured",
            tex,
            np.zeros(3),
            program="forza_trim",
            name=t,
            trim=surface,
            pwl=True,
            alpha_test=False,
        )
        if t in trims.CARBON:
            m.weave = trims.normal_image(self.trim_root / trims.NORMAL).astype(np.float32) / 255
        return m

    def _make(self, tech: str, sm, swatch, flat: bool, wheel: bool, *, direct: bool) -> cr.Material:
        from dsfforza.convert import forza_materials as fm

        t = tech.lower()
        tex = self.atlases.get(sm.family)
        if swatch is not None:
            tex = (np.array(swatch, np.float32) / 255).reshape(1, 1, 4)
        if flat:
            tex = None
        settings = self.wheel_settings if wheel else self.settings
        own = settings.get(t, {})
        grey = np.array(TILING_COLOUR, np.float32)
        m = cr.Material("textured", tex, grey, program=f"forza_{sm.role}", name=tech)
        if sm.role == fm.TYRE:
            m.kind, m.texture, m.colour = "textured", None, np.array(TYRE_COLOUR, np.float32)
            m.shading = cr.Shading(1.0, 0.02, 0.03, 0.1, 0.05 * FORZA_SPECULAR, 8.0, True)
            return m
        if t in UNTEXTURED_BLACK:
            m.texture, m.colour = None, np.array(TILING_COLOUR, np.float32)
            m.shading = cr.Shading(1.0, 0.04, 0.3, 1.0, 2.0 * FORZA_SPECULAR, 128.0, True)
            return m
        if sm.role == fm.GLASS and sm.family != fm.LIGHTS and t not in UNTEXTURED_GLASS:
            m.kind, m.texture, m.program = "glass", None, "glass"
            return m
        if t in FORZA_LAMP_DEFAULTS:
            return self._make_forza_lamp(tech, t, tex)
        gloss = fm.gloss_params(settings, tech)
        if tex is not None and direct:
            return _reference_decal(m, t, own, gloss, self.paint, wheel=wheel, factory_livery=self.factory_livery)
        if sm.role == fm.PAINT:
            # The built car's palette entry through DSF's paint program, as ours: the shared
            # atlas's paint texel is (255, 198, 255), so the albedo is the palette colour
            # itself (research/paint-re.md, "The atlas texel").
            m.kind = "metallic" if self.paint.metallic else "paint"
            m.paint = self.paint
            m.shading = cr.dsf_shading("paint")
            m.paint_blend, m.texture = tex is not None, tex
            m.scale = fm.texel_scale(settings, tech) if tex is not None else 1.0
            m.packed = False
            # _base draws a paint kind from its texture as tex.r x lerp(1, paint, tex.b);
            # a Forza paint technique's texel is a colour: route it through "textured".
            if tex is not None:
                m.kind = "textured"
            m.alpha_test = t in fm.ALPHA_TESTED
            return m
        if sm.role == fm.CHROME or (wheel and fm.chrome_diffuse_scale(settings, tech) is not None):
            cube = float(own.get("CubeScale", CHROME_DEFAULTS[0]))
            diffuse = float(own.get("ChromeDiffuseScale", CHROME_DEFAULTS[1]))
            if wheel:
                diffuse = fm.wheel_paint_scale(tech, settings)
                cube = fm.gloss_params(settings, tech).cube if fm.gloss_params(settings, tech) else 1.0
            m.scale = diffuse
            m.shading = cr.Shading(1.0, 1.0, cube * FORZA_REFLECTION, 1.0, 0.0, 1.0, True)
            m.program = "forza_chrome"
            return m
        if wheel:
            m.scale = fm.wheel_paint_scale(tech, settings)
        elif sm.role in (fm.TRIM, fm.TEXTURED) and sm.family != fm.LIGHTS:
            m.scale = fm.texel_scale(settings, tech, fm4=self.fm4)
        if sm.family == fm.LIGHTS:
            return self._make_forza_lamp(tech, t, tex)
        m.shading = _gloss_shading(gloss)
        m.alpha_test = t in fm.ALPHA_TESTED
        if self.paint_trims and t in fm.PAINT_TECHNIQUES and tex is not None and swatch is None:
            m.paint_blend = True
            m.paint = self.paint
        return m


def _triangles(section, sub, point, normal):
    """(pos (n, 3, 3), nrm (n, 3, 3), raw uv (n, 3, 2), ao (n, 3)) of a subsection."""
    from dsfforza.convert import forza2dsf

    pool = section.vertices_for(sub)
    tris = np.array(sub.triangles(), np.int64).reshape(-1, 3)
    if not len(tris):
        z = np.zeros((0, 3, 3), np.float32)
        return z, z, np.zeros((0, 3, 2), np.float32), np.zeros((0, 3), np.float32)
    used = np.unique(tris)
    remap = {int(v): i for i, v in enumerate(used)}
    pos = np.array([point(pool[i].position) for i in used], np.float32)
    nrm = np.array([normal(pool[i].normal) for i in used], np.float32)
    x_off, x_scale, y_off, y_scale = sub.uv_transform[:4]
    uv = np.array([(pool[i].uv0[0] * x_scale + x_off, pool[i].uv0[1] * y_scale + y_off) for i in used], np.float32)
    ao = np.array([forza2dsf.vertex_sky(pool[i], pool, normal(pool[i].normal)) for i in used], np.float32)
    idx = np.vectorize(remap.__getitem__)(tris)
    return pos[idx], nrm[idx], uv[idx], ao[idx]


_CARS: dict = {}


def load_car(folder: Path, media: str):
    """forza2dsf.load_car, kept for the last car (the body and the cockpit references
    read the same carbin)."""
    from dsfforza.convert import forza2dsf

    key = (str(Path(folder).resolve()), media)
    if key not in _CARS:
        _CARS.clear()
        _CARS[key] = forza2dsf.load_car(Path(folder), media)
    return _CARS[key]


def _placement(placement: dict):
    from dsfforza.convert import forza2dsf

    return forza2dsf.Placement(float(placement["dy"]), float(placement["dz"]))


def _build_body_lamp_table(out: list, materials: list[cr.Material]) -> tuple[list[np.ndarray], list[cr.LampInfo]]:
    lamp_infos: list[cr.LampInfo] = []
    lamp_of = {}
    lamp: list[np.ndarray] = []
    for pos, *_rest, m, _tag, lamp_type in out:
        idx = np.full(len(pos), -1, np.int32)
        if lamp_type is not None and materials[m].emissive:
            # FH1 slorange is SideLightsOrangeColor * sidelight * alpha.
            # Keep DSF's switch and level, but a POSITION slot's white/red
            # palette index loses the source tint (forza-lenses-re.md, #841).
            spec = materials[m].forza_lamp
            tint = None
            if spec is not None and not spec.fm4 and spec.technique == "slorange":
                tint = spec.glow_color("sidelightsorangecolor")
            for key in {tuple(int(v) for v in row) for row in lamp_type if row[0]}:
                slot = (*key, tint)
                if slot not in lamp_of:
                    lamp_of[slot] = len(lamp_infos)
                    lamp_infos.append(cr.LampInfo(*key, reference_tint=tint))
                idx[(lamp_type[:, 0] == key[0]) & (lamp_type[:, 1] == key[1])] = lamp_of[slot]
        lamp.append(idx)
    return lamp, lamp_infos


def _trim_attributes(mat, uv, section, sub, fibres, index):
    if mat.trim is not None:
        uv *= mat.trim.scale
    if mat.weave is not None:
        pool = section.vertices_for(sub)
        q = pool.quaternions.astype(float)
        length = np.linalg.norm(q, axis=1, keepdims=True)
        q /= np.where(length == 0, 1, length)
        x, y, z, w = q.T
        axis = np.column_stack((-2 * (x * z + y * w), 2 * (y * z - x * w), 2 * (x * x + y * y) - 1))
        fibres[index] = axis[sub.triangles()].astype(np.float32)


def _add_fibres(scene, fibres, parts):
    if fibres:
        scene.fibre = np.concatenate([fibres[i] if i in fibres else np.zeros_like(p[0]) for i, p in enumerate(parts)])


def body_scene(
    folder: Path,
    media: str,
    placement: dict,
    lod: int,
    paint: cr.Paint,
    hubs=None,
    daytime_heads: bool = True,
    *,
    plan_lamps: bool = True,
) -> ForzaScene:
    """The reference scene of the main carbin's vanilla body at `lod`, with the wheel
    model on `hubs` ([(position, quaternion)] where the built car's wheels stand; None:
    no wheels). Every lamp, lens, cover, and reflector uses Forza's exact decoded race
    pixel shaders (`ForzaLampSpec`). When `plan_lamps=True` (default, for `render_compare`),
    also attaches DSF LampPlan entries for `day_lit`; set `plan_lamps=False` when driving
    the scene purely via `ForzaLampState` (`dsff lamp_audit`)."""
    from dsfforza.convert import forza2dsf, lights
    from dsfforza.convert import forza_materials as fm

    car = load_car(Path(folder), media)
    place = _placement(placement)
    from dsfforza.convert import trims

    mats = _Materials(Path(folder), paint, fm4=car.game == "FM4", factory_livery=car.factory_livery)
    mats.trim_settings = trims.settings(Path(folder))
    mats.trim_root = Path(folder).parent / trims.FOLDER
    fibres = {}
    plan = (
        lights.LampPlan.build(
            car.body,
            place,
            float(placement.get("host_axle_mid", 0.0)),
            texel=lights.texel_sampler(fm.AtlasCache(Path(folder))),
            fh1=car.game == "FH1",  # as the converter plans it (forza2dsf.conversion)
        )
        if plan_lamps
        else None
    )
    names = [s.name for s in car.body]
    parts, origins, origin_index = [], [], {}
    for section in car.body:
        if forza2dsf.raised_lamp(section.name, names):
            continue  # pop-up lamps: the lowered state (forza2dsf.vanilla_sections)
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            m, role, family = mats.get(section, sub)
            if m is None:
                continue
            pos, nrm, uv, ao = _triangles(section, sub, place.point, place.normal)
            if not len(pos):
                continue
            _trim_attributes(mats.materials[m], uv, section, sub, fibres, len(parts))
            lamp_type = None
            if plan is not None:
                lamp_type = np.zeros((len(pos), 2), np.int32)  # (type byte, colour byte) per triangle
                for k in range(len(pos)):
                    lp = plan.lamps.get(plan.tri_lamp.get((id(sub), k)))
                    if lp is not None:
                        t = lights.HEAD_DAYTIME if lp.function == lights.HEAD and daytime_heads else lp.type
                        lamp_type[k] = (t, lp.colour)
            parts.append((pos, nrm, uv, ao, m, section.name, sub.material, role, family, lamp_type))
    if not parts:
        raise ValueError(f"{media}: no body triangles at LOD {lod}")
    allpos = np.concatenate([p[0] for p in parts]).reshape(-1, 3)
    mid_z = float((allpos[:, 2].min() + allpos[:, 2].max()) / 2)
    out = []
    for pos, nrm, uv, ao, m, sname, tech, role, family, lamp_type in parts:
        front = pos[:, :, 2].mean(axis=1) > mid_z
        tag = np.zeros(len(pos), np.int64)
        for end in (True, False):
            sel = front == end
            if not sel.any():
                continue
            region, function = region_of(sname, tech, role, family, end)
            key = (sname, tech, region, function, role)
            if key not in origin_index:
                origin_index[key] = len(origins)
                origins.append(Origin(sname, tech, region, function, role))
            tag[sel] = origin_index[key]
        out.append((pos, nrm, uv, ao, m, tag, lamp_type))
    lamp, lamp_infos = _build_body_lamp_table(out, mats.materials)
    scene = cr.Scene(
        np.concatenate([o[0] for o in out]),
        np.concatenate([o[1] for o in out]),
        np.concatenate([o[2] for o in out]),
        np.concatenate([o[3] for o in out]),
        np.concatenate([np.full(len(o[0]), o[4], np.int32) for o in out]),
        mats.materials,
        np.zeros(sum(len(o[0]) for o in out), bool),
        np.concatenate(lamp),
        lamp_infos,
        np.concatenate([o[5] for o in out]),
    )
    _add_fibres(scene, fibres, parts)
    fs = ForzaScene(scene, origins, lod, {"mid_z": mid_z, "game": car.game, "lamp_settings": mats.lamp_settings})
    if hubs:
        fs = join(fs, wheel_scene(car, folder, placement, lod, paint, hubs))
    return fs


def wheel_scene(car, folder: Path, placement: dict, lod: int, paint: cr.Paint, hubs) -> ForzaScene:
    """The Forza wheel model at the body's LOD (forza2dsf.wheel_lod), sized per axle as the
    converter sizes it (front_fit, rear_fit, tyre_centre) and set on each hub."""
    from dsfforza.convert import forza2dsf

    lod = forza2dsf.wheel_lod(car.wheel, lod)
    mats = _Materials(Path(folder), paint)
    centre = tuple(placement.get("tyre_centre", (0.0, 0.0, 0.0)))
    zs = [float(h[0][2]) for h in hubs]
    mid = sum(zs) / len(zs)
    scenes = []
    origin = Origin("wheel", "wheel", WHEELS, "", "wheel")
    for axle in ("front", "rear"):
        fit = (*placement.get(f"{axle}_fit", placement.get("front_fit", (1.0, 1.0))), *centre)
        on = [h for h in hubs if (float(h[0][2]) > mid) == (axle == "front")] or (hubs if axle == "front" else [])
        if not on:
            continue
        pos_l, nrm_l, uv_l, ao_l, mat_l = [], [], [], [], []
        for section in car.wheel:
            for sub in section.subsections:
                if sub.lod != lod or forza2dsf.wheel_role(sub.material) is None:
                    continue
                m, _, _ = mats.get(section, sub, wheel=True)
                if m is None:
                    continue
                pos, nrm, uv, ao = _triangles(
                    section,
                    sub,
                    lambda p, f=fit: forza2dsf.wheel_point(p, f),
                    lambda n, f=fit: forza2dsf.wheel_normal(n, f),
                )
                pos_l.append(pos)
                nrm_l.append(nrm / np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-9))
                uv_l.append(uv)
                ao_l.append(np.full(ao.shape, 0.6, np.float32))
                mat_l.append(np.full(len(pos), m, np.int32))
        if not pos_l:
            continue
        pos, nrm = np.concatenate(pos_l), np.concatenate(nrm_l)
        for hub, q in on:
            r = cr._quat_matrix(q)
            n = len(pos)
            scenes.append(
                cr.Scene(
                    pos @ r.T + hub,
                    nrm @ r.T,
                    np.concatenate(uv_l),
                    np.concatenate(ao_l),
                    np.concatenate(mat_l),
                    mats.materials,
                    np.zeros(n, bool),
                    np.full(n, -1, np.int32),
                    [],
                    np.zeros(n, np.int64),
                )
            )
    if not scenes:
        return ForzaScene(_empty(mats.materials), [origin], lod)
    return ForzaScene(cr.Scene.join(scenes), [origin], lod)


def _empty(materials) -> cr.Scene:
    z = np.zeros((0, 3, 3), np.float32)
    return cr.Scene(
        z,
        z,
        np.zeros((0, 3, 2), np.float32),
        np.zeros((0, 3), np.float32),
        np.zeros(0, np.int32),
        materials,
        np.zeros(0, bool),
        np.zeros(0, np.int32),
        [],
        np.zeros(0, np.int64),
    )


def join(a: ForzaScene, b: ForzaScene) -> ForzaScene:
    """One reference scene of two (b's origins renumbered after a's)."""
    b_scene = cr.Scene(**{**b.scene.__dict__, "tag": b.scene.tag + len(a.origins)})
    return ForzaScene(cr.Scene.join([a.scene, b_scene]), a.origins + b.origins, a.lod, {**b.notes, **a.notes})


# --- the cockpit -----------------------------------------------------------------------------

GAUGE_TECHNIQUE = re.compile(r"^(cockpit_)?(z_)?(digital_)?gauge|needle", re.I)
DISPLAY_TECHNIQUE = re.compile(r"^(cockpit_)?(z_)?digital_gauge", re.I)


def cockpit_region(section: str, technique: str, role: str, family: str | None, front: bool) -> tuple[str, str]:
    """(region, lamp function) of a cockpit-carbin triangle: gauges (dials, needles,
    displays), the cabin, or for its outside sections (A-pillars, bonnet, mirrors) the
    body regions."""
    from dsfforza.convert import cockpit
    from dsfforza.convert import forza_materials as fm

    t = fm.technique_source(technique)
    if DISPLAY_TECHNIQUE.match(t):
        return DISPLAYS, ""  # drawn live (Forza's dash scene, DSF's digital dials): not compared
    if GAUGE_TECHNIQUE.match(t) or cockpit.NEEDLE.match(section):
        return GAUGES, ""
    if fm.is_cockpit_cabin(section) or section.lower().startswith("dsf_"):
        return COCKPIT, ""
    region, function = region_of(section, technique, role, family, front)
    return (COCKPIT if region == CABIN else region), function


def cockpit_scene(
    folder: Path, media: str, placement: dict, paint: cr.Paint, shell_lod: int = 1
) -> tuple[ForzaScene, dict]:
    """The reference of the cockpit view: the cockpit carbin's static sections and its
    needles at rest (as cockpit.fit measures them, the main carbin's cabin standing in for
    a stub), drawn as Forza's cockpit shaders do (forza_materials.classify_cockpit, the
    _LOD0 atlases), and the main carbin's body at `shell_lod` round it. Returns the scene
    and {eye (Forza space)}."""
    from dsfforza.convert import cockpit
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert import paint as paint_mod

    folder = Path(folder)
    car = load_car(folder, media)
    place = _placement(placement)
    gamedb = paint_mod.find_gamedb(folder)
    sections = cockpit.load_cockpit(folder, media) or []
    cf = cockpit.fit(sections, media, [gamedb] if gamedb else [], folder=folder, main_sections=car.sections)
    static = {
        n: s for n, s in cf.static.items() if n not in cockpit.SKIP_SECTIONS and not cockpit.LIGHT_SECTIONS.search(n)
    }
    for family, poses in cf.needles.items():
        pose = cockpit.parked_needle(poses, cf.gauges.get(family), cf.parked_params.get(family, 0.0))
        static[pose.name] = pose
    classifier = fm.classify_cockpit
    if not cf.lod0_atlases:

        def classifier(name):
            role, family = fm.classify_cockpit(name)
            return role, fm.NODAMAGE if family == fm.INTERIOR else family

    mats = _Materials(
        folder, paint, lod0=cf.lod0_atlases, classifier=classifier, paint_trims=False, factory_livery=car.factory_livery
    )
    skip = {n.lower() for n in cf.static} | {n.lower() for n in cf.shell_skip} | {n.lower() for n in static}
    shell = [s for s in car.body if s.name.lower() not in skip and not cockpit.SHELL_SKIP.match(s.name)]
    shell_mats = _Materials(folder, paint, factory_livery=car.factory_livery)
    lods = sorted({sub.lod for s in shell for sub in s.subsections if sub.lod > 0})
    lod = max((x for x in lods if x <= shell_lod), default=lods[0] if lods else 1)
    groups = [(list(static.values()), 0, mats, cockpit_region), (shell, lod, shell_mats, region_of)]
    parts, origins, origin_index = [], [], {}
    all_materials: list = []
    for secs, at, mm, regioner in groups:
        offset = len(all_materials)
        for section in secs:
            for sub in section.subsections:
                if sub.lod != at:
                    continue
                m, role, family = mm.get(section, sub)
                if m is None:
                    continue
                pos, nrm, uv, ao = _triangles(section, sub, place.point, place.normal)
                if not len(pos):
                    continue
                region, function = regioner(section.name, sub.material, role, family, True)
                key = (section.name, sub.material, region, function, role)
                if key not in origin_index:
                    origin_index[key] = len(origins)
                    origins.append(Origin(section.name, sub.material, region, function, role))
                parts.append((pos, nrm, uv, ao, m + offset, origin_index[key]))
        all_materials += mm.materials
    if not parts:
        raise ValueError(f"{media}: no cockpit triangles")
    n = sum(len(p[0]) for p in parts)
    scene = cr.Scene(
        np.concatenate([p[0] for p in parts]),
        np.concatenate([p[1] for p in parts]),
        np.concatenate([p[2] for p in parts]),
        np.concatenate([p[3] for p in parts]),
        np.concatenate([np.full(len(p[0]), p[4], np.int32) for p in parts]),
        all_materials,
        np.ones(n, bool),
        np.full(n, -1, np.int32),
        [],
        np.concatenate([np.full(len(p[0]), p[5], np.int64) for p in parts]),
    )
    return ForzaScene(scene, origins, 0, {"source": cf.source}), {"eye": cf.eye}
