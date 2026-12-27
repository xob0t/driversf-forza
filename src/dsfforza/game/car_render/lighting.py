"""Studio and world lighting, lamp emission, tone mapping and display colour."""

from __future__ import annotations

import functools
import math
from dataclasses import dataclass

import numpy as np

from dsfforza import REPO
from dsfforza.game.car_render.model import LampInfo
from dsfforza.game.car_render.view import _View

# Studio environment, linear RGB (scaled by GARAGE_STUDIO for garage pictures, and by
# DAY / DAY_LIT / DARK for render_compare / forza_render).
ENV_ZENITH = np.array([0.25, 0.25, 0.25])
ENV_HORIZON = np.array([0.04, 0.0425, 0.0475])
ENV_GROUND = np.array([0.015, 0.015, 0.016])
ENV_FLOOR_FAR = np.array([0.06, 0.06, 0.065])
SOFTBOX_DIR = np.array([0.45, 0.75, -0.5]) / np.linalg.norm([0.45, 0.75, -0.5])
SOFTBOX_EDGE = (0.86, 0.95)  # cosines: dark outside the first, full inside the second
SOFTBOX = 0.45
KEY_LIGHT = (-0.5, 0.55, 0.55)  # towards the light, car frame before the camera turn (see _light)
KEY_POWER = 0.96
SKY_AMBIENT, GROUND_AMBIENT = 0.62, 0.007
EXPOSURE = 0.85
# GPCH 14/26 g_vDirectionalOcclusionAmount.x from SSIC GLOBAL_Chassis(_LOD1) MACOs
# (research/paint-re.md, confirmed-static & confirmed-runtime): dir = 1 + 0.66 * (ao - 1).
DIRECTIONAL_OCCLUSION = 0.66


_ENV_SKY_DELTA = ENV_ZENITH - ENV_HORIZON
_ENV_FLOOR_DELTA = ENV_FLOOR_FAR - ENV_GROUND
_SOFTBOX_SPAN = SOFTBOX_EDGE[1] - SOFTBOX_EDGE[0]


def _environment(d: np.ndarray) -> np.ndarray:
    """Radiance arriving from direction d (N, 3), world frame (+y up): a soft
    studio sky over a dark floor."""
    y = d[:, 1:2]
    s = np.sqrt(np.clip(y, 0, 1))
    fl = np.clip(1 + y * 4, 0, 1)
    t = np.clip((y + 0.02) / 0.08, 0, 1)
    t = t * t * (3 - 2 * t)
    # A soft box above and beyond the car (as the camera sees it): the bright streak
    # bonnets and roofs show.
    box = np.clip((d @ SOFTBOX_DIR - SOFTBOX_EDGE[0]) / _SOFTBOX_SPAN, 0, 1)[:, None]
    out = ENV_GROUND + _ENV_FLOOR_DELTA * fl
    out *= 1 - t
    sky = ENV_HORIZON + _ENV_SKY_DELTA * s
    sky *= t
    out += sky
    out += SOFTBOX * box * box * (3 - 2 * box)
    return out


def _light(view: _View) -> np.ndarray:
    """The key light, turned with the camera so it always comes from its upper left."""
    lx, ly, lz = KEY_LIGHT
    d = lx * view.right + ly * np.array([0.0, 1.0, 0.0]) + lz * view.eye_dir
    return d / np.linalg.norm(d)


@dataclass(frozen=True)
class Lighting:
    """The light a frame is shaded in: scales of the environment (sky and reflections),
    the sky ambient and the key light, the lamps that are on (a Lua light mask: 1
    Headlights, 2 Brakes, 4 DaytimeRunning; lights.lamp_level), and how the frame is
    shown: the garage pictures' tone (exposure None) or the game's post chain with the
    mood's exposure e and white W (research/lights-re.md, "The tone map and exposure")."""

    name: str = "day"
    env: float = 1.0
    ambient: float = 1.0
    key: float = 1.0
    lamps: int = 0
    exposure: float | None = None
    white: float = 5.0
    # Garage studio authored parameters (defaults preserve DAY / DAY_LIT / DARK bit-for-bit):
    spec: float | None = None  # specular scale; defaults to key when None
    tint: tuple[float, float, float] = (1.0, 1.0, 1.0)  # linear studio white balance
    gamma: float = 1.0  # linear contrast power before sRGB
    ground: float = 1.0  # ground-ambient multiplier
    haze: float = 1.0  # glass-haze multiplier
    ao_direct: bool = False  # GPCH 26 occlusion: amb = ao, dir = 1 + 0.66 * (ao - 1)


DAY = Lighting()
# Garage pictures only (authored domain, validated held out across five prefix-grouped
# folds on all 142 vanilla cards and the 103-card strict split; research/gui-assets.md,
# "Studio search"). Five-fold held-out RGB / tone MAE at 1000x1000: all 142 .18163 / .14772
# (vs .20405 / .21658 old studio, .23096 / .19463 DAY_LIT, .20125 / .21763 unlit; beats all
# three baselines in 5/5 folds); strict 103 .18323 / .13735 (vs .19785 / .21202 old studio,
# .22329 / .18287 DAY_LIT, .20087 / .21442 unlit; beats all three in 5/5 folds).
# Full-142 fit from tools/re/garage_tone_heldout.py:
# w_sky=0.4000, w_key=1.1500, w_spec=1.6562, w_env=2.0000, tint=(1.3175, 1, 0.6800), gamma=1.2500.
GARAGE_STUDIO = Lighting(
    "garage",
    env=2.0,
    ambient=round(0.4 / SKY_AMBIENT, 6),
    key=round(1.15 / KEY_POWER, 6),
    spec=1.6562,
    tint=(1.3175, 1.0, 0.68),
    gamma=1.25,
    ground=0.0,
    haze=0.0,
    ao_direct=True,
)
# ClearDay with the running lights, as every car drives in free roam. Its exposure: e
# measured 1.64 to 1.75 in day frames (La 0.15 to 0.19); maxluminance 5.
DAY_LIT = Lighting("day_lit", lamps=4, exposure=1.7)
# The story's darkest mood, LastChapter (moods.lua; DSF has no night): directional light 0.21
# against ClearDay's 3, ambient about 1.4 times ClearDay's, vehEnvmapmultiplier 1.5 against 3;
# the running lights; middlegrey 1, HDRTonemapOffset 1 (so e = 1 at any La), maxluminance 2.
DARK = Lighting("dark", 0.5, 1.4, 0.07, 4, exposure=1.0, white=2.0)
LIGHTINGS = {lt.name: lt for lt in (DAY, DAY_LIT, DARK)}

# The game's colour grade (PostProcessing.fx: a 16^3 LUT after the Reinhard curve; node [r, g, b]
# at input (r, g, b) / 15, output display linear): ClearDay's is a 16 x 16 x 16 A8R8G8B8 DDS in
# media/SfxMisc.fchunk, the chunk with UID GRADE_UID (research/paint-re.md, "The grade"), read
# from DSF_GAME_DIR; without the game, src/dsfforza/data/paint_grade.json, a fit of it from dumped frames
# (within 10 / 255). The story's dark mood uses grade 7, not traced; it is drawn with ClearDay's.
GRADE_UID = bytes.fromhex("0012e109a4d88c2d")
GRADE_FIT = REPO / "src" / "dsfforza" / "data" / "paint_grade.json"


@functools.cache
def grade_lut() -> np.ndarray:
    """The grade as [r, g, b, 3] float32: the game's, else the fit (shared with paint.grade_lut)."""
    from dsfforza.convert import paint

    return paint.grade_lut().astype(np.float32)


def grade(c: np.ndarray) -> np.ndarray:
    """Trilinear lookup of colours c (..., 3) in 0..1 in the grade."""
    lut = grade_lut()
    n = lut.shape[0] - 1
    x = np.clip(np.asarray(c, np.float32), 0, 1) * n
    i0 = np.minimum(np.floor(x).astype(int), n - 1)
    f = x - i0
    out = np.zeros(x.shape, np.float32)
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = (f[..., 0] if dr else 1 - f[..., 0]) * (f[..., 1] if dg else 1 - f[..., 1])
                w = w * (f[..., 2] if db else 1 - f[..., 2])
                out += w[..., None] * lut[i0[..., 0] + dr, i0[..., 1] + dg, i0[..., 2] + db]
    return out


REC709 = np.array([0.2125, 0.7154, 0.0721], np.float32)


def tonemap(colour: np.ndarray, e: float, white: float) -> np.ndarray:
    """The game's Reinhard (PostProcessing.fx): c x e (1 + e L / W^2) / (1 + e L)."""
    lum = colour @ REC709
    return colour * (e * (1 + e * lum / white**2) / (1 + e * lum))[..., None]


def display(colour: np.ndarray, lighting: Lighting = DAY) -> np.ndarray:
    """Display-linear colour (0..1) of shade()'s linear colour in this lighting: the garage
    studio balance and contrast (GARAGE_STUDIO), the compare harness's linear DAY exposure,
    or the game's tone map and colour grade (bloom and grain left out)."""
    if lighting.exposure is None:
        if lighting.tint != (1.0, 1.0, 1.0) or lighting.gamma != 1.0:
            out = np.maximum(colour * np.asarray(lighting.tint, np.float32), 0.0)
            if lighting.gamma != 1.0:
                out = np.power(out, np.float32(lighting.gamma))
            return np.clip(out, 0.0, 1.0)
        return np.clip(colour * EXPOSURE, 0, 1)
    return grade(tonemap(colour, lighting.exposure, lighting.white))


def dsf_lamp_rgb(lamps: list[LampInfo] | None, lighting: Lighting) -> np.ndarray | None:
    """(L, 3) linear colour each lamp's texel of alpha 1 adds in this light, as the game
    uploads it: vehColourBoost x colour x level (research/lights-re.md)."""
    from dsfforza.convert import lights

    if not lamps:
        return None
    rgb = []
    for lp in lamps:
        colour = np.array(lights.LAMP_COLOUR.get(lp.colour, lights.LAMP_COLOUR[lights.WHITE]))
        if lp.reference_tint is not None:
            # Replace chromaticity only. An HDR shader colour already
            # contains Forza's gain. Preserve the DSF palette peak (#841).
            peak = max(lp.reference_tint)
            colour = np.array(lp.reference_tint) * (colour.max() / peak if peak > 0 else 0)
        rgb.append(lights.VEH_COLOUR_BOOST * colour * lights.lamp_level(lp.type, lighting.lamps))
    return np.array(rgb, np.float32)


SUN_ELEVATION = 25.0  # degrees: compare renders' sun, beyond the car as the camera sees it
SUN_POWER = 1.0  # its specular against the key light's (no diffuse: the tone stays the garage's)


def _sun(view: _View) -> np.ndarray:
    """Towards the sun: from beyond the car, SUN_ELEVATION above the horizon."""
    away = -view.eye_dir * np.array([1.0, 0.0, 1.0])
    away /= max(np.linalg.norm(away), 1e-9)
    e = math.radians(SUN_ELEVATION)
    return away * math.cos(e) + np.array([0.0, math.sin(e), 0.0])
