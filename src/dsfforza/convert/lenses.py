"""Forza lamp lens / glass technique predicates and filter helpers.

Under native v4 GPU lamp shaders (`lamp_shaders.py`), Forza lenses (`detail_glass_*`),
covers (`lights_glass`, `glass`), and translucent lamp glass (`lights_gls_*`) render
natively on the GPU. This module retains the shared technique predicates, the vanilla
daytime headlamp alpha reference table (`DAY_HEAD_ALPHA`, used by `lamp_shaders.py`),
and `lens_filter()` (used by `game/car_render.py`).
"""

from __future__ import annotations

import numpy as np

# Lens techniques on the Lights atlas: filters over what lies behind (lens_filter).
LENS_PREFIXES = ("detail_glass",)
COVERS = ("lights_glass",)  # = dsf_materials.TEXTURED_COVERS
LAMP_GLASS = "lights_gls_"

# A clear or amber lens's GlassColor.rgb when the car sets none (Normal.xml): the filter's floor.
# As written in the settings: Forza converts the RGB of every four-component setting from sRGB to
# linear before it uploads it (research/forza-lenses-re.md, section 7), so the clear lens's 0.2
# is 0.033 in the shader (_linear_setting).
LENS_GLASS_COLOUR = {"detail_glass_clear": 0.2, "detail_glass_amber": 0.0}

# Vanilla DSF day-lit head lamps (type 0x1D) seen from straight ahead: the visible white lamp
# texels' alpha at percentiles (0, 5, 10, 20..90, 93, 95, 97, 98, 99, 99.5, 100), pooled over
# the 32 vanilla vehicles that have them (out/dayglow/dsffront.py on the full entries).
DAY_HEAD_ALPHA = (0, 0, 5, 14, 24, 37, 55, 74, 97, 135, 157, 180, 199, 215, 235, 247, 254, 255, 255)


def _linear_setting(rgb) -> np.ndarray:
    """A ShaderSettings colour's RGB as Forza's shaders get it: sRGB to linear, unclamped."""
    c = np.asarray(rgb, float)
    return np.where(c <= 0.04045, c / 12.92, ((np.abs(c) + 0.055) / 1.055) ** 2.4 * np.sign(c))


def is_lens_technique(technique: str) -> bool:
    return technique.startswith(LENS_PREFIXES)


def is_glass_technique(technique: str) -> bool:
    """Lamp glass / lens / cover techniques that cast no sky occlusion."""
    t = technique.lower()
    return is_lens_technique(technique) or t.startswith(LAMP_GLASS) or t in COVERS


def lens_filter(technique: str, rgb, settings: dict) -> np.ndarray:
    """What a lens passes per channel, in Forza's square light space (byte / 255, squared), for
    lens texels rgb (..., 3+): L + GlassColor.rgb on clear and amber lenses (LENS_GLASS_COLOUR
    unless the car sets its own, linear: _linear_setting), DarkValues + (LightValues -
    DarkValues) L.r with L.g and L.b as they are on red ones (defaults 0 and 1); clipped at 1
    (research/forza-lenses-re.md: detail_glass_clear, _amber, _red, their first pass)."""
    lin = (np.asarray(rgb, float)[..., :3] / 255) ** 2
    own = settings.get(technique, {})
    t = technique.lower()
    if t.startswith("detail_glass_red"):
        dark, light = own.get("DarkValues", 0.0), own.get("LightValues", 1.0)
        f = lin.copy()
        f[..., 0] = dark + (light - dark) * lin[..., 0]
    else:
        base = next((v for k, v in LENS_GLASS_COLOUR.items() if t.startswith(k)), 0.0)
        colour = own.get("GlassColor")
        f = lin + _linear_setting(colour[:3] if colour else base)
    return np.clip(f, 0.0, 1.0)
