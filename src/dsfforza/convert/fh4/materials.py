"""Classify FH4 parts, material roles, lamp lenses and window panes."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import PureWindowsPath

import numpy as np
from PIL import Image

from dsfforza.convert import fh4_badge_bake, fh4_calipers, fh4_emblems, fh4_forzavista, fh4_lamps, fh4_paint, paint
from dsfforza.convert import forza_materials as fm
from dsfforza.formats import dds

# Geometry groups for this scene. Main and driver-eye meshes come from the same car.
CABIN = {"CenterConsole", "Dash", "Details", "Floor", "Gauges", "Pillar", "Seats", "CenterStack", "InteriorLOD"}
PANELS = {
    "bumperf": "bumperFa",
    "bumperr": "bumperRa",
    "hood": "hooda",
    "hoodliner": "hooda",
    "headlightl": "headlightL",
    "headlightr": "headlightR",
    "headlightlbulbs": "headlightL",
    "headlightrbulbs": "headlightR",
    "glasslhl": "headlightL",
    "glassrhl": "headlightR",
    "lenslhl": "headlightL",
    "lensrhl": "headlightR",
    "trunk": "trunk",
    "trunkliner": "trunk",
    "wingmirrorl": "mirrorL",
    "wingmirrorr": "mirrorR",
    "glassf": "glassF",
    "glassr": "glassR",
    "glasslf": "glassLF",
    "glassrf": "glassRF",
    "steeringwheel": "steering_wheel",
    "exhaustr": "exhaust",
    "exhaustl": "exhaust",
}

# Stationary luggage/storage/engine tubs packaged inside BumperF or BumperR
# modelbins across the 759-car FH4 roster (e.g. BumperF/trunkbay_a on 122 cars
# including LAM_Countach_88 and BAC_Mono_14, BumperF/trunkbayf_a on
# REN_AlpineA110_73, BumperR/trunkbay* on 509 cars, BumperR/storagerbay_a on
# LAM_Countach_88). They belong to the chassis rather than detachable bumpers.
STATIONARY_BAYS = ("trunkbay", "storagerbay", "enginebay")

# Explicit sided PrimaryLights headlight assembly parts outside PANELS
# (759-car FH4 stock roster census, research/damage.md).
_PRIMARY_HEADLIGHT_L = frozenset(
    {
        "headlightlbulbs001",
        "headlightlbulbs002",
        "headlightbulbl",
        "headlightllightbulb",
        "headlightlcustom",
        "headlightcustoml",
        "headlightlcover",
        "headlightcoversl",
        "headlightlcoveremblem",
        "headlightlglass",
        "headlightllens",
        "headlightltrim",
        "headlightllivery",
        "headlightlliveryemmisive",
        "llenslhl",
        "glasslhllens",
        "glasslenslhl",
        "incandescentl",
        "bucketl",
    }
)
_PRIMARY_HEADLIGHT_R = frozenset(
    {
        "headlightrbulbs001",
        "headlightrbulbs002",
        "headlightbulbr",
        "headlightrlightbulb",
        "headlightrmbulbs",
        "headlightrsbulbs",
        "headlightrcustom",
        "headlightcustomr",
        "headlightrcover",
        "headlightcoversr",
        "headlightrglass",
        "headlightrlens",
        "headlightrlivery",
        "headlighr",
        "llensrhl",
        "lensrhr",
        "lenslhr",
        "glassrhllens",
        "glasslensrhl",
        "glasslhr",
        "glassrhllivery",
        "incandescentr",
        "bucketr",
    }
)
_HEADLIGHT_L_STEMS = ("headlightl", "glasslhl", "lenslhl")
_HEADLIGHT_R_STEMS = ("headlightr", "glassrhl", "lensrhl")


PART_TYPES = {
    k.casefold(): k
    for k in CABIN
    | {
        "PrimaryLights",
        "SecondaryLights",
        "TireCompound",
        "Wheels",
        "Brakes",
        "BumperF",
        "BumperR",
        "ControlArm",
        "InteriorWindows",
        "Windows",
        "Plate",
    }
}
PART_TYPES.update(
    {
        "plates": "Plate",
        "seat": "Seats",
        "interior": "InteriorLOD",
        # Stock CarScene spelling typos on LOT_ExigeS_12 and FER_F40Competizione_89.
        "secondaylights": "SecondaryLights",
        "secondaryights": "SecondaryLights",
    }
)


def part_type(name):
    return PART_TYPES.get(name.casefold().replace("_", ""), name)


# Exterior panel parts whose canonical token can trail an ASCII-earlier
# accessory/base prefix in Forza's pipe-joined mesh names (e.g.
# hoodVent_a_LODS0|hood_a_LODS0, trunkCustom_a_LODS0|trunk_a_LODS0,
# mirrorBaseL_a_LODS0|wingMirrorL_a_LODS0, headlightLBulbs_a_LODS0|headlightL_a_LODS0).
# Requiring the matched token to agree with the modelbin's own attachment stem
# excludes stationary bays (trunkBay|trunkLiner in trunkbay_a.modelbin) and
# cross-kind collisions (glassL_label|glassR_label in glasslhl_a.modelbin).
# Liner stems (hoodliner, trunkliner) are excluded because FH4 places
# articulated lid struts (#1148) in liner modelbins and collapses lower
# chassis-anchored struts or split-tailgate bones onto root in pipe-joined
# draws (TAL_SunbeamLotus_79, HOL_SandmanHQ_74); standalone unmerged liners
# still route through PANELS. Windows/InteriorWindows stay on their dedicated
# pane_position/fh4_glass routes and Chassis exhaust stays on ExhaustDraw.
# See research/fh4-import.md (#1318).
PIPE_PANEL_PARTS = frozenset(
    {
        "hood",
        "trunk",
        "wingmirrorl",
        "wingmirrorr",
        "headlightl",
        "headlightr",
        "glasslhl",
        "glassrhl",
    }
)


def _pipe_panel(mesh_name: str | None, attachment_path: str | None) -> str | None:
    if not mesh_name or "|" not in mesh_name or not attachment_path:
        return None
    stem_part = PureWindowsPath(attachment_path).stem.lower().split("_")[0]
    if stem_part not in PIPE_PANEL_PARTS:
        return None
    if any(seg.split("_")[0].strip().lower() == stem_part for seg in mesh_name.split("|")):
        return PANELS[stem_part]
    return None


def _attachment_stem(attachment_path: str | None) -> str:
    return PureWindowsPath(attachment_path).stem.lower().split("_")[0] if attachment_path else ""


def _is_stationary_bay(part: str, attachment_path: str | None) -> bool:
    return part.startswith(STATIONARY_BAYS) or _attachment_stem(attachment_path).startswith(STATIONARY_BAYS)


def _primary_headlight_section(part: str, attachment_path: str | None) -> str | None:
    if part in _PRIMARY_HEADLIGHT_L:
        return "headlightL"
    if part in _PRIMARY_HEADLIGHT_R:
        return "headlightR"
    if part in ("lens", "lensl", "lensr"):
        stem = _attachment_stem(attachment_path)
        if stem.startswith(_HEADLIGHT_L_STEMS):
            return "headlightL"
        if stem.startswith(_HEADLIGHT_R_STEMS):
            return "headlightR"
    return None


def section_name(kind, part, *, mesh_name=None, attachment_path=None):
    kind = part_type(kind)
    if kind in ("Wheels", "TireCompound", "Brakes"):
        return "wheel"
    if part in PANELS:
        return PANELS[part]
    if kind == "PrimaryLights" and (hl := _primary_headlight_section(part, attachment_path)):
        return hl
    if panel := _pipe_panel(mesh_name, attachment_path):
        return panel
    if kind in CABIN or part.startswith("doorcard"):
        return "interior"
    if kind == "BumperF":
        return "body" if _is_stationary_bay(part, attachment_path) else "bumperFa"
    if kind == "BumperR":
        return "body" if _is_stationary_bay(part, attachment_path) else "bumperRa"
    if kind == "SecondaryLights":
        return "taillight"
    return "body"


# FH4 material names in the RX-7 stock scene to DSF converter semantics.
ROLES = {
    "carpaint": "body_fh4",
    "mirrorleft": "mirrorLeft",
    "mirrorright": "mirrorRight",
    "mirror_center": "mirrorMiddle",
    "chrome": "chrome",
    "gls_window": "window",
    "gls_winddow": "window",
    "gls_windsheild": "window",
    "red_glass": "detail_glass_red",
    "amber_glass": "detail_glass_amber",
    "clear_glass": "detail_glass_clear",
    "clearglass": "detail_glass_clear",
    "gls_sealedbeam_014": "glass",
    "gls_ridgesch1_003": "glass",
    "gls_patternch1_003": "glass",
    "gls_sealedbeam_014_custom": "glass",
    "gls_limotint": "black_glass",
    "blackglass": "black_glass",
    "gayge_001": "gauge_emissive",
}


# Functions explicitly named in FH4 lighting shader instances. CHMSL is the
# centre high-mounted stop lamp. Unlabelled material slots remain unclassified.
EMITTERS = {
    "brakelights": "tail_light",
    "turn_signal": "indicator_left",
    "reverse_lights": "reverse_light",
    "turnr": "indicator_right",
    "reverse": "reverse_light",
    "brake_and_headlight": "drlbrakered",
    "turnl": "indicator_left",
    "turnsignal": "indicator_left",
    "hl": "oldhead",
    "drl": "drlwhite",
    "driving_lights": "tail_light",
    "plate_light": "white_brake",
}


REAR_FUNCTIONS = {
    "(daytbra)": "drlbrakered",
    "(dayt)": "drlred",
    "(reverse)": "reverse_light",
    "_headbr": "drlbrakered",
    "_br": "tail_light",
    "_re": "reverse_light",
}


def labelled_lamp(kind, part, name, shader):
    # On the brick models the emissive surface is the outside lens. The
    # separate gls_backface_totalinternalreflection draw is its inside.
    if shader == "gls_ch1glossopacityemissive_lego":
        if kind == "PrimaryLights" and (
            name in {"projector_headlight", "projector_headlight_outer"}
            or (part in {"glasslhl", "glassrhl"} and name in {"gls_outer", "gls_outside", "gls_clear"})
        ):
            return "oldhead"
        if kind == "SecondaryLights" and part in {"glassltl", "glassrtl"} and name in {"gls_outer", "gls_ch1_flat"}:
            return "drlred"
    if kind == "SecondaryLights" and shader == "lbk_ch1normal_ch1illumination" and name.endswith("_tailbr"):
        return "drlbrakered"
    if kind == "PrimaryLights" and shader == "lbk_ch1normal_ch1illumination" and name.endswith("_custom_headhigh"):
        return "oldhead"
    if (shader or "").startswith("lighting_"):
        if kind == "PrimaryLights" and part in {"barlightcf", "barlightcbulbs"}:
            return "oldhead"
        if kind == "SecondaryLights" and (
            part.startswith("bartaillight") or (part.startswith("taillight") and name == "emmisive")
        ):
            return "drlred"
        if "turn" in name and part.endswith(("l", "r")):
            return "indicator_right" if part.endswith("r") else "indicator_left"
        if kind == "PrimaryLights" and part.startswith("headlight") and "head" in name:
            return "oldhead"
        if kind == "SecondaryLights":
            if "reverse" in name:
                return "reverse_light"
            if "brake" in name or name.endswith(("_tailbr", "_br")):
                return "drlbrakered" if "tail" in name else "tail_light"
            if "tail" in name or name.endswith(("_head", "_headlight")) or name == "hl":
                return "drlred"
    return None


def lamp_role(kind, part, name, shader, *, fields=None, controller=None):
    if labelled := labelled_lamp(kind, part, name, shader):
        return labelled
    if kind == "PrimaryLights":
        if name == "gls_sealedbeam_014":
            return "oldhead"
        if shader.startswith("lighting_") and (
            name.endswith(("_head", "(headlight)"))
            or (
                controller not in ("drlwhite", "fogwhite")
                and not fh4_lamps.passive_lighting(shader, fields)
                and (
                    (part.startswith("headlight") and "drl" not in name)
                    or part in {"headlightlbulbs", "headlightrbulbs"}
                )
            )
        ):
            return "oldhead"
    if kind != "SecondaryLights":
        return None
    if fh4_lamps.plate_light(part, name, shader, fields):
        # Like disc numplate, retain the surface without a DSF light slot while
        # preserving technique_source(...) == "numplate" for plates.py's lamp cues.
        return "dsf_trim_art~numplate"
    if "bulbs" in part:
        if name.endswith("_custom_tail"):
            return "drlred"
        if name.endswith("_custom_brake"):
            return "tail_light"
        if name.endswith("_custom_reverse"):
            return "reverse_light"
    if shader.startswith("lighting_"):
        if (
            part == "taillightchmsl"
            and controller not in ("reverse_light", "fogred")
            and not fh4_lamps.passive_lighting(shader, fields)
        ):
            return "tail_light"
        return next((role for suffix, role in REAR_FUNCTIONS.items() if name.endswith(suffix)), None)
    return None


# PC glass shader tint on the light assembly's glass and lens meshes.
# Keep emissive bulbs and LEGO's combined emitter/glass on their own routes.
# See research/fh4-lenses.md.
GLASS_TINT = 421910975
# gls_ch1normmaskglossch2norm & lighting_gls_2ch2maps_ch1lerp CB0[0][0], [1],
# [13].x, and T18[28]/T16[26] (3686404753); see research/fh4-lenses.md (#1243 PR 2).
PATTERN_GLASS = "gls_ch1normmaskglossch2norm"
PATTERN_TINT = 1833211687
PATTERN_TINT_2 = 4104581414
PATTERN_MASK_ENABLED = 1037986871
PATTERN_MASK = 3686404753
PATTERN_OPACITY_2 = 691601806
PATTERN_OPACITY_LERP = 3869656548
PATTERN_GLASS_SHADERS = fh4_lamps.PATTERN_GLASS_SHADERS
# B3 lit glass shaders (CarLightScenario.pc.pso, #1243 PR 2)
LIT_GLASS_SHADERS = fh4_lamps.LIT_GLASS_SHADERS
DIFFUSE_GLASS_SHADERS = frozenset({"lighting_gls_ch1diffuse_ch2norm", "lighting_gls_ch1diffuse_ch1norm"})
DIFFUSE_GLASS_TINT = 2380495562  # T8[18].rgb on lighting_gls_ch1diffuse_ch{1,2}norm
MASK_TINT_GLASS = "gls_litch2bump_ch1masktint"
MASK_TINT_ENABLED = 3234666774  # CB0[0][9].x on gls_litch2bump_ch1masktint
MASK_TINT_MAP = 4008505140  # T8[18].rgb on gls_litch2bump_ch1masktint
# B4 alpha-knockout glass shaders (CarLightScenario.pc.pso, #1243 PR 3):
# - gls_ch1norm_alphaknockout (CBMP @0x734, TXMP @0x814, PS L534-537, L571, L2545-2563)
# - gls_ch1norm_alphaknockout_updated (CBMP @0x7f4, TXMP @0x914, PS L535-546, L578-579, L2562-2580)
# Coverage samples T5[16].r (1770825295) at TEXCOORD0 * 1334899531 (S1[1] wrap);
# opacity uses T6[18].r (10058461) at TEXCOORD0 * 1552850904 on _updated when 699291321 is True,
# else scalar 130281832. Output o0 scales reflection by coverage and o1 blends from 1 to
# (1 - F) * (1 - opacity) * GLASS_TINT by coverage, with zero emission or light controllers.
ALPHA_KNOCKOUT_SHADERS = frozenset({"gls_ch1norm_alphaknockout", "gls_ch1norm_alphaknockout_updated"})
ALPHA_KNOCKOUT_UPDATED = "gls_ch1norm_alphaknockout_updated"
ALPHA_KNOCKOUT_OPACITY = 130281832  # CB0[0][2].y (@0x78e) / CB0[0][4].y (@0x87a)
ALPHA_KNOCKOUT_COV_TILING = 1334899531  # CB0[0][1].zw (@0x762) / CB0[0][3].xy (@0x84e)
ALPHA_KNOCKOUT_COV_MAP = 1770825295  # T5[16].r (@0x816 / @0x916)
ALPHA_KNOCKOUT_OP_MAP_ENABLED = 699291321  # CB0[0][6].x (@0x8d2, _updated only)
ALPHA_KNOCKOUT_OP_TILING = 1552850904  # CB0[0][2].xy (@0x822, _updated only)
ALPHA_KNOCKOUT_OP_MAP = 10058461  # T6[18].r (@0x942, _updated only)
_KNOCKOUT_FORBIDDEN_KEYS = (
    fh4_lamps.EMISSIVE_OFFSET,
    fh4_lamps.LIGHT_OFFSET,
    fh4_lamps.EMISSIVE_OFFSET_ALT,
    fh4_lamps.PATTERN_EMISSIVE_OFFSET,
    fh4_lamps.EMISSIVE_ENABLED,
)
# glm_ch1_illuminatingglass_ch1mask CB0[0][1] and [11].w (fh4-lenses.md).
EMISSION_COLOUR = fh4_lamps.GLASS_EMISSION_COLOUR
EMISSION_RGB_MAP = fh4_lamps.GLASS_EMISSION_RGB_MAP
# Also used by gls_ch1glossopacityemissive (CBMP/TXMP, fh4-lenses.md).
LENS_MASK_ENABLED = 3570293091
LENS_MASK = 3243737750
LENS_MIN = 4148941383
LENS_TILING = 4083908582
ILLUMINATING_GLASS = fh4_lamps.ILLUMINATING_GLASS
# Free strip below the rivet and heater masks, above the solid swatches
# (research/fh4-lenses.md). Each binding keeps its source resolution.
LENS_STRIP_X = 1280
LENS_CELL = 256
LENS_SHADERS = {
    "gls_ch1glossopacityemissive",
    "gls_ch2glossopacityemissive",
    "int_gls_ch1glossopacityemissive",
    "glm_ch1bumpglass",
    "rad_gls_ch2bumpglass",
    "rad_glm_ch1bumpglass",
}
SIDEMARKER_COVER_KINDS = frozenset({"bumperf", "bumperr", "fenders", "doors", "platform"})
# CarLightScenario dual-source transmission without indexed emission, plus
# proven zero-emission constant-transmission glass shaders.
# glm_ch2bumpch1mask CB0[0][1].rgb, [7].x and [7].y (LENS_MASK_ENABLED);
# rad_glm_ch2bump_ch1mask CB0[0][1].rgb and [16].x (no LENS_MASK_ENABLED).
# See research/fh4-lenses.md, "Passive inner lenses and side markers".
RIDGED_GLASS = "glm_ch2bumpch1mask"
RAD_RIDGED_GLASS = "rad_glm_ch2bump_ch1mask"
RIDGED_TINT = 1661209993
RIDGED_TINT_SELECTOR = 3655031411
# CarLightScenario clean opacity floor: 1769197932 on the two ridged shaders
# (CB0[0][3].z / CB0[0][11].y), 3255745165 on the remaining passive glass shaders.
# When opacity >= 1.0, (1 - opacity) == 0 leaves zero clean transmission.
GLASS_OPACITY = 3255745165
RIDGED_OPACITY = 1769197932
PASSIVE_GLASS = {
    "glm_ch1bumpglass",
    "gls_ch2glossopacityemissive",
    "rad_gls_ch2bumpglass",
    "rad_glm_ch1bumpglass",
    RIDGED_GLASS,
    RAD_RIDGED_GLASS,
}
PASSIVE_EMISSIVE_GLASS = ILLUMINATING_GLASS | {"gls_ch1glossopacityemissive"}
MARKER_ASSEMBLIES = SIDEMARKER_COVER_KINDS | {"hood", "roof", "trunk"}
# DXGI UNORM formats whose red channel is bounded in [0, 1] (excluding float
# formats like BC6H_UF16=95 and signed formats like BC4_SNORM=81).
UNORM_MASK_FORMATS = frozenset({28, 29, 71, 72, 74, 75, 77, 78, 80, 98, 99})
SRGB_MASK_FORMATS = frozenset({29, 72, 75, 78, 99})


def _finite_nonbool(value) -> float | None:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.integer, np.floating)):
        return None
    num = float(value)
    return num if math.isfinite(num) else None


def _valid_lens_opacity(shader, fields) -> bool:
    if shader in ALPHA_KNOCKOUT_SHADERS:
        return True
    if shader in (RIDGED_GLASS, RAD_RIDGED_GLASS) or shader in LIT_GLASS_SHADERS:
        opacity_key = RIDGED_OPACITY
    else:
        opacity_key = GLASS_OPACITY
    if opacity_key in fields:
        opacity = _finite_nonbool(getattr(fields[opacity_key], "value", None))
        if opacity is None or opacity >= 1.0:
            return False
    if (
        shader in PATTERN_GLASS_SHADERS
        and getattr(fields.get(PATTERN_OPACITY_LERP), "value", None) is True
        and PATTERN_OPACITY_2 in fields
    ):
        op2 = _finite_nonbool(getattr(fields[PATTERN_OPACITY_2], "value", None))
        if op2 is None or op2 >= 1.0:
            return False
    return True


def valid_lens_tint(tint) -> tuple[float, float, float] | None:
    """Validate a 4-component non-negative finite linear lens tint."""
    if isinstance(tint, np.ndarray):
        if tint.ndim != 1 or len(tint) != 4 or tint.dtype == np.bool_:
            return None
        items = tint.tolist()
    elif isinstance(tint, (tuple, list)) and len(tint) == 4:
        items = tint
    else:
        return None
    nums = [_finite_nonbool(x) for x in items]
    if any(x is None for x in nums) or any(x < 0.0 for x in nums[:3]):
        return None
    return nums[0], nums[1], nums[2]


def valid_lens_min(fields) -> float | None:
    """Validate LENS_MIN as a finite non-negative non-bool float."""
    num = _finite_nonbool(getattr(fields.get(LENS_MIN), "value", None))
    return num if num is not None and num >= 0.0 else None


def valid_knockout_opacity(fields) -> float | None:
    """Validate scalar opacity 130281832 on alpha-knockout shaders as finite non-bool in [0, 1]."""
    num = _finite_nonbool(getattr(fields.get(ALPHA_KNOCKOUT_OPACITY), "value", None))
    return num if num is not None and 0.0 <= num <= 1.0 else None


def valid_tiling_vec(fields, key: int) -> tuple[float, float] | None:
    """Validate a finite non-bool 2-component UV tiling scale (including (0, 0))."""
    val = getattr(fields.get(key), "value", None)
    if isinstance(val, np.ndarray):
        if val.ndim != 1 or len(val) != 2 or val.dtype == np.bool_:
            return None
        items = val.tolist()
    elif isinstance(val, (tuple, list)) and len(val) == 2:
        items = val
    else:
        return None
    sx, sy = _finite_nonbool(items[0]), _finite_nonbool(items[1])
    return (sx, sy) if sx is not None and sy is not None else None


def valid_lens_tiling(fields) -> tuple[float, float] | None:
    """Validate LENS_TILING as a finite non-bool 2-component scale (including (0, 0))."""
    return valid_tiling_vec(fields, LENS_TILING)


def srgb_tint_rgb(tint: tuple[float, float, float], scale: float = 1.0) -> tuple[int, int, int]:
    """Encode scaled linear RGB tint to sRGB bytes, matching D3D9 Lights sampler."""
    return tuple(round(paint.linear_to_srgb(min(max(c * scale, 0.0), 1.0)) * 255) for c in tint[:3])


def _knockout_assembly(kind, part) -> bool:
    return part_type(kind) in ("PrimaryLights", "SecondaryLights") and not part.casefold().startswith("damage")


def _passive_lamp_assembly(kind, part) -> bool:
    kind = part_type(kind)
    part_low = part.casefold()
    if part_low.startswith("damage"):
        return False
    if kind in ("PrimaryLights", "SecondaryLights"):
        return True
    klow = kind.casefold()
    if klow in ("bumperf", "bumperr") and part_low.startswith(("glass", "lens")):
        return True
    return klow in MARKER_ASSEMBLIES and (
        "sidemarker" in part_low or "sidemaker" in part_low or bool(fh4_lamps.SIDED.fullmatch(part_low))
    )


def pattern_mask_active(shader, fields) -> bool:
    """True when a B2 pattern glass shader evaluates lerp(c0, c1, T_mask.r)."""
    if shader == "lighting_gls_2ch2maps_ch1lerp":
        return True
    return shader == PATTERN_GLASS and getattr(fields.get(PATTERN_MASK_ENABLED), "value", None) is True


def lens_tint(mat):
    """Linear transmission colour for the flat FH4 lens swatch."""
    shader = mat.params.shader_name
    fields = mat.params.parameters
    if shader in PATTERN_GLASS_SHADERS:
        c0 = getattr(fields.get(PATTERN_TINT), "value", None)
        if not pattern_mask_active(shader, fields):
            return c0
        v0 = valid_lens_tint(c0)
        v1 = valid_lens_tint(getattr(fields.get(PATTERN_TINT_2), "value", None))
        return c0 if v0 is not None and v0 == v1 else None
    if shader == "lighting_gls_ch2norm_ch1patternmask":
        return getattr(fields.get(RIDGED_TINT), "value", None)
    if shader == MASK_TINT_GLASS:
        if getattr(fields.get(MASK_TINT_ENABLED), "value", None) is not False:
            return None
        return getattr(fields.get(RIDGED_TINT), "value", None)
    if shader in DIFFUSE_GLASS_SHADERS:
        return None
    key = GLASS_TINT
    if shader in (RIDGED_GLASS, RAD_RIDGED_GLASS):
        # Only the unmasked second tint is resolved. rad_glm_ch2bump_ch1mask
        # has no LENS_MASK_ENABLED parameter; [7].z/[16].y controls the
        # opacity pattern independently of the tint selector.
        switches = (RIDGED_TINT_SELECTOR, LENS_MASK_ENABLED) if shader == RIDGED_GLASS else (RIDGED_TINT_SELECTOR,)
        if any(getattr(fields.get(k), "value", None) is not False for k in switches):
            return None
        key = RIDGED_TINT
    return getattr(fields.get(key), "value", None)


def _has_cover_tint(mat) -> bool:
    """Validate that an active cover shader carries its DXBC transmission tint binding."""
    shader = mat.params.shader_name
    fields = mat.params.parameters
    if shader in ILLUMINATING_GLASS or shader == "gls_ch1glossopacityemissive":
        return GLASS_TINT in fields
    if not _valid_lens_opacity(shader, fields):
        return False
    if shader in PATTERN_GLASS_SHADERS:
        c0 = valid_lens_tint(getattr(fields.get(PATTERN_TINT), "value", None))
        if c0 is None:
            return False
        if not pattern_mask_active(shader, fields):
            return shader == PATTERN_GLASS and getattr(fields.get(PATTERN_MASK_ENABLED), "value", None) is False
        c1 = valid_lens_tint(getattr(fields.get(PATTERN_TINT_2), "value", None))
        return c1 is not None and bool(getattr(fields.get(PATTERN_MASK), "path", None))
    if shader == "lighting_gls_ch2norm_ch1patternmask":
        return valid_lens_tint(getattr(fields.get(RIDGED_TINT), "value", None)) is not None
    if shader in DIFFUSE_GLASS_SHADERS:
        return bool(getattr(fields.get(DIFFUSE_GLASS_TINT), "path", None))
    if shader == MASK_TINT_GLASS:
        use_map = getattr(fields.get(MASK_TINT_ENABLED), "value", None)
        if use_map is True:
            return bool(getattr(fields.get(MASK_TINT_MAP), "path", None))
        if use_map is False:
            return valid_lens_tint(getattr(fields.get(RIDGED_TINT), "value", None)) is not None
    return False


def _passive_b2_transmission(shader, fields, sheets, *, source=None) -> bool:
    if fh4_lamps.LIGHT_OFFSET in fields or not fh4_lamps.pattern_emission_zero(fields):
        return False
    if shader == PATTERN_GLASS and getattr(fields.get(PATTERN_MASK_ENABLED), "value", None) is False:
        return valid_lens_tint(getattr(fields.get(PATTERN_TINT), "value", None)) is not None
    if not pattern_mask_active(shader, fields):
        return False
    c0 = valid_lens_tint(getattr(fields.get(PATTERN_TINT), "value", None))
    c1 = valid_lens_tint(getattr(fields.get(PATTERN_TINT_2), "value", None))
    if c0 is None or c1 is None:
        return False
    if c0 == c1:
        return True
    return sheets is not None and source is not None and sheets.has_passive_lens(*source)


def _passive_b3_transmission(shader, fields, sheets, *, source=None) -> bool:
    if fh4_lamps.LIGHT_OFFSET in fields or not fh4_lamps.lit_glass_emission_zero(fields):
        return False
    if shader == "lighting_gls_ch2norm_ch1patternmask":
        return valid_lens_tint(getattr(fields.get(RIDGED_TINT), "value", None)) is not None
    if shader == MASK_TINT_GLASS:
        use_map = getattr(fields.get(MASK_TINT_ENABLED), "value", None)
        if use_map is False:
            return valid_lens_tint(getattr(fields.get(RIDGED_TINT), "value", None)) is not None
        if use_map is True:
            return sheets is not None and source is not None and sheets.has_passive_lens(*source)
        return False
    return sheets is not None and source is not None and sheets.has_passive_lens(*source)


def _passive_b4_transmission(fields, sheets, *, source=None) -> bool:
    if any(k in fields for k in _KNOCKOUT_FORBIDDEN_KEYS):
        return False
    return sheets is not None and source is not None and sheets.has_passive_lens(*source)


def _passive_transmission(shader, fields, sheets, *, source=None):
    if not _valid_lens_opacity(shader, fields):
        return False
    if shader in ALPHA_KNOCKOUT_SHADERS:
        return _passive_b4_transmission(fields, sheets, source=source)
    if shader in PASSIVE_GLASS:
        # None of these programs binds a controller. Leave unexpected bindings
        # (including the unresolved Offset_MarkerLight) on their previous route.
        return not any(
            k in fields for k in (fh4_lamps.EMISSIVE_OFFSET, fh4_lamps.LIGHT_OFFSET, fh4_lamps.EMISSIVE_OFFSET_ALT)
        )
    if shader in PATTERN_GLASS_SHADERS:
        return _passive_b2_transmission(shader, fields, sheets, source=source)
    if shader in LIT_GLASS_SHADERS:
        return _passive_b3_transmission(shader, fields, sheets, source=source)
    if shader not in PASSIVE_EMISSIVE_GLASS or fh4_lamps.LIGHT_OFFSET in fields:
        return False
    if not fh4_lamps.glass_emission_zero(fields):
        return False
    # gls_ch1glossopacityemissive routes any LENS_MASK_ENABLED=True draw
    # through lens_uv(); require LENS_MASK_ENABLED explicitly False so solid
    # swatches never touch unplanned lens strip cells.
    if shader == "gls_ch1glossopacityemissive":
        return getattr(fields.get(LENS_MASK_ENABLED), "value", None) is False
    if constant_transmission(fields, sheets):
        return True
    return sheets is not None and source is not None and sheets.has_passive_lens(*source)


def passive_lamp_lens(kind, part, mat, *, sheets=None, source=None):
    shader = mat.params.shader_name
    if shader in ALPHA_KNOCKOUT_SHADERS:
        if not _knockout_assembly(kind, part):
            return False
        return _passive_b4_transmission(mat.params.parameters, sheets, source=source)
    if (
        shader not in PASSIVE_GLASS
        and shader not in PASSIVE_EMISSIVE_GLASS
        and shader not in PATTERN_GLASS_SHADERS
        and shader not in LIT_GLASS_SHADERS
    ) or not _passive_lamp_assembly(kind, part):
        return False
    if not _passive_transmission(shader, mat.params.parameters, sheets, source=source):
        return False
    if sheets is not None and source is not None and sheets.has_passive_lens(*source):
        return True
    return valid_lens_tint(lens_tint(mat)) is not None


def lamp_cover(kind, part):
    return kind in ("PrimaryLights", "SecondaryLights") and part.startswith(("glass", "lens"))


def sidemarker_cover(kind, part):
    return kind.casefold() in SIDEMARKER_COVER_KINDS and part.startswith(("glass", "lens")) and "sidemarker" in part


def passive_pattern_lens(kind, part, mat):
    # The mask blends two tints. The independent [15].z switch enables
    # indexed emission. Require both switches explicitly off and exclude
    # unresolved Offset_MarkerLight (72) via pattern_emission_zero.
    fields = mat.params.parameters
    return (
        mat.params.shader_name == PATTERN_GLASS
        and (lamp_cover(kind, part) or sidemarker_cover(kind, part))
        and _valid_lens_opacity(PATTERN_GLASS, fields)
        and valid_lens_tint(getattr(fields.get(PATTERN_TINT), "value", None)) is not None
        and getattr(fields.get(PATTERN_MASK_ENABLED), "value", None) is False
        and getattr(fields.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is False
        and fh4_lamps.pattern_emission_zero(fields)
    )


def constant_transmission(fields, sheets):
    switch = getattr(fields.get(LENS_MASK_ENABLED), "value", None)
    if switch is False:
        return True
    # max(T9.r, 1) is constant 1.0 for every UNORM mask format (DXGI 28/29/71-78/80/98/99).
    # Float textures (e.g. BC6H_UF16=95) can exceed one, so check the actual binding.
    if switch is not True or valid_lens_min(fields) != 1.0:
        return False
    path = getattr(fields.get(LENS_MASK), "path", None)
    return bool(path and sheets is not None and sheets.unorm_mask_size(path) is not None)


def zero_emission_cover(kind, part, mat):
    if mat.params.shader_name not in ILLUMINATING_GLASS or not lamp_cover(kind, part):
        return False
    fields = mat.params.parameters
    return getattr(fields.get(GLASS_TINT), "value", None) is not None and fh4_lamps.glass_emission_zero(fields)


def lens_key(fields):
    return fields[LENS_MASK].path.casefold(), fields[GLASS_TINT].value, fields[LENS_MIN].value


def inset_lens_uv(model, mesh, size, *, wrapped=False):
    # R16G16_UNORM maps [0, 1] to offset + scale * [0, 1] before
    # the importer's V flip. Keep the base mip's whole bilinear footprint
    # inside the tile so atlas_uv needs no clamp or repeat cuts.
    uv = model.vertex_layouts[mesh.vertex_layout_id].elements.get("TEXCOORD0")
    if getattr(uv, "format", None) != 35 or not mesh.uv_transforms or mesh.uv_transforms[0] is None:
        return False
    # A periodic copy on either side. Leave the bilinear half texel
    # plus half a texel for binary16 rounding at 2048 (fh4-lenses.md).
    return all(
        min(edge, 1 - edge) * length >= (1.0 - length if wrapped else 0.5)
        for (offset, scale), length in zip(mesh.uv_transforms[0], size, strict=True)
        for edge in (offset, offset + scale)
    )


def variable_transmission(fields):
    # Clamp T9.r from below before multiplying by the linear tint.
    # Only unit tiling is verified here. Zero tiling samples a wrapped corner.
    minimum = getattr(fields.get(LENS_MIN), "value", None)
    return (
        getattr(fields.get(LENS_MASK_ENABLED), "value", None) is True
        and minimum is not None
        and 0.0 <= minimum < 1.0
        and getattr(fields.get(LENS_TILING), "value", None) == (1.0, 1.0)
        and bool(getattr(fields.get(LENS_MASK), "path", None))
    )


def zero_emission_lens(kind, part, mat, sheets, *, source=None):
    if not zero_emission_cover(kind, part, mat):
        return False
    fields = mat.params.parameters
    if not _valid_lens_opacity(mat.params.shader_name, fields):
        return False
    if constant_transmission(fields, sheets):
        return True
    if sheets is None:
        return False
    if variable_transmission(fields) and lens_key(fields) in sheets.variable_lenses:
        return True
    return source is not None and sheets.has_passive_lens(*source)


def masked_lens(mat):
    if mat.params.shader_name in ILLUMINATING_GLASS:
        return variable_transmission(mat.params.parameters)
    switch = mat.params.parameters.get(LENS_MASK_ENABLED)
    return mat.params.shader_name == "gls_ch1glossopacityemissive" and switch is not None and switch.value


def lens_filter(src, tint, minimum):
    """Bake the PC glass shader's red mask and linear tint before sRGB encoding."""
    red = src if src.mode == "L" else src.getchannel("R")
    # Pillow marks DXGI BC7_UNORM_SRGB with gamma metadata. Its bytes
    # are still encoded. BC4_UNORM and RGBA8_UNORM are linear samples.
    values = [i / 255 for i in range(256)]
    if "gamma" in src.info:
        values = [paint.srgb_to_linear(v) for v in values]
    channels = [red.point([round(paint.linear_to_srgb(c * max(v, minimum)) * 255) for v in values]) for c in tint[:3]]
    return Image.merge("RGB", channels).convert("RGBA")


def atlas_uv(uv, x, y, w, h):
    # Keep the bilinear footprint within this image, including both edges.
    pixels = np.clip(uv * (w, h), 0.5, (w - 0.5, h - 0.5))
    return [((x + u) / SIZE, (y + h - v) / SIZE) for u, v in pixels]


def emitter_role(kind, part, name, params):
    controller = fh4_lamps.emitter(kind, part, name, params)
    # Sided turns identify the bulb even inside a headlight or bumper assembly.
    # The generic headlight and unsided turn defaults below lose that detail.
    if controller in ("indicator_left", "indicator_right", "slinlorange", "slinrorange"):
        return controller
    if lamp := lamp_role(kind, part, name, params.shader_name, fields=params.parameters, controller=controller):
        # A generic red running/tail fallback yields to an indexed running,
        # tail/brake, reverse or rear-fog controller. Keep explicit named roles.
        if lamp == "drlred" and controller in ("taillightst", "taillight2S", "reverse_light", "fogred"):
            return controller
        return lamp
    if name == "turn_signal" and part.endswith("r"):
        return "indicator_right"
    if name in EMITTERS:
        return EMITTERS[name]
    return controller


# Inward and outward copies use distinct windings. These are the pane
# programs, separate from trim, edge glass and decals (research/fh4-glass.md).
PANE_SHADERS = {
    "car_windsheild",
    "car_windsheild_interior",
    "car_windsheild_lego",
    "car_windsheild_interior_lego",
    "car_window",
    "car_window_interior",
    "car_rearglass",
}
EDGE_GLASS = {
    "int_simpleglass",
    "w_int_simpleglass",
    "int_simpleglass_lego",
    "int_gls_ch1glossopacityemissive",
    "int_gls_ch2glossopacityemissive",
}


def clear_window_view(kind, mat):
    # A Windows attachment can carry both windings of the same pane.
    # These slots use the transmissive PC pass, unlike arbitrary meshes
    # called gls_clear. See fh4-glass.md, "Two-channel window glass".
    if kind == "Windows" and mat.params.shader_name == "gls_ch2glossopacityemissive":
        slot = mat.name.lower().split("|")[0]
        return {"gls_clear": EXTERIOR, "gls_clear_inside": COCKPIT}.get(slot)
    return None


def pane_position(part, shader):
    pos = part.strip().lower().removesuffix("int")
    if pos in ("glasslfsmall", "glassrfsmall"):
        return pos.removesuffix("small")
    return "glassf" if pos == "glassc" and shader == "car_windsheild" else pos


def inner_panes(parts):
    positions = set()
    for kind, model, mask, *_ in parts:
        if kind != "InteriorWindows" or not model.draw_groups & COCKPIT:
            continue
        for m in model.meshes:
            if m.material_id < 0 or not m.render_pass & 16 or not m.levels_of_detail & mask & LOD0:
                continue
            shader = model.materials[m.material_id].params.shader_name
            if shader in PANE_SHADERS and shader != "car_windsheild_lego":
                positions.add(pane_position(m.name.split("_")[0].lower(), shader))
    return positions


def window_role(kind, shader, part):
    if kind == "InteriorWindows" and shader == WINDSCREEN_LIVERY:
        return "dsf_trim_art"  # Only an opaque strip can pass driver_draw.
    if shader == "carmirrors":
        # Both sides can share one material called mirrorleft.
        return {"wingmirrorl": "mirrorLeft", "wingmirrorr": "mirrorRight", "rearviewmirror": "mirrorMiddle"}.get(part)
    if kind == "InteriorWindows" and (shader in PANE_SHADERS or shader in EDGE_GLASS):
        return "frontwindow" if pane_position(part, shader) == "glassf" else "window"
    if kind == "Windows" and shader in PANE_SHADERS:
        return "frontwindow" if pane_position(part, shader) == "glassf" else "window"
    if shader == "car_windsheild" and part == "glassf":
        return "frontwindow"
    # Both glass programs bind the same tint and write the same transmission
    # target. Use the shader before a slot name such as gls_clear (fh4-glass.md).
    if shader == "car_rearglass" and part in ("glassr", "trunkglass"):
        return "window"
    if shader in ("car_window", "car_windsheild") and part.startswith("glass"):
        return "window"
    return None


# None is a final decision to omit the draw, distinct from checking its lens.
CHECK_LENS = object()


def _art_slot_role(name, mat, sheets):
    if name in ART and name != "gayge_001" and ART[name][0] in mat.params.parameters:
        if ART[name][0] != OPACITY:
            return "cockpit_badge"
        state = art_opacity_state(mat, sheets)
        if state == "cutout":
            return "cockpit_badge"
        if state == "transparent":
            return None
    if symbol_art(mat, sheets):
        return "cockpit_badge"
    return CHECK_LENS


def _pre_lens_role(kind, part, name, mat, sheets=None):
    if kind == "TireCompound":
        return "tire"
    if kind == "Brakes":
        return "inner_rim"
    if kind == "Wheels":
        return "rim" if name == "wheel_emblem" else name
    shader = mat.params.shader_name
    if getattr(mat, "mfr_nodraw", False) is True or shader in ("nodraw", "gls_backface_totalinternalreflection"):
        return None
    if shader == WINDSCREEN_LIVERY and kind != "Windows" and blended_banner(mat):
        return INTERIOR_BANNER
    if clear_window_view(kind, mat):
        return "frontwindow" if pane_position(part, shader) == "glassf" else "window"
    if pane := window_role(kind, shader, part):
        return pane
    if name == "brake_and_tail_light":
        return "drlbrakered"
    if gauge_art(mat, sheets):
        return "gauge_emissive"
    if (art_role := _art_slot_role(name, mat, sheets)) is not CHECK_LENS:
        return art_role
    if name == "backfacinggeo":
        return None
    if _has_cover_tint(mat) and (function := fh4_lamps.cover_function(kind, part, mat.params, name)):
        return fh4_lamps.EMITTING_LENS + function
    if lamp := emitter_role(kind, part, name, mat.params):
        return lamp
    if (
        shader in LENS_SHADERS
        and (lamp_cover(kind, part) or (sidemarker_cover(kind, part) and not masked_lens(mat)))
        and GLASS_TINT in mat.params.parameters
    ):
        return "detail_glass_fh4"
    return CHECK_LENS


def _slot_role(kind, part, name, mat):
    if name == "gls_clear":
        return None
    if mat.params.shader_name == "car_limotintglass" and name in ("gls_window", "gls_winddow", "gls_windsheild"):
        return "black_glass"
    if name == "gls_winddow" and part == "glassf":
        return "frontwindow"
    return ROLES.get(name) or fallback_role(kind, part, mat)


def role(kind, part, mat, *, sheets=None, source=None):
    kind = part_type(kind)
    name = mat.name.lower().split("|")[0]
    tech = _pre_lens_role(kind, part, name, mat, sheets)
    if tech is not CHECK_LENS:
        return tech
    if zero_emission_lens(kind, part, mat, sheets, source=source):
        return "detail_glass_fh4"
    return _slot_role(kind, part, name, mat)


# FH4 specificuse/ and interior_donotuse/ cavity-backing library materials
# (confirmed-static across all 759 stock player scenes, research/fh4-views.md).
# Every simplediffuse / zeroblack draw on a backfacingGeo slot inherits from
# these backing materials; other MATI parents are real authored surface
# materials whose DCC slot happened to be named backfacingGeo.
BACKING_PARENTS = frozenset({"backfacinggeo", "zeroblack", "frame"})
BACKING_SHADERS = frozenset({"simplediffuse", "zeroblack"})


def cockpit_backfacing_role(kind, part, mesh, mat, *, sheets=None):
    """Recover cockpit-only opaque draws whose DCC slot is named backfacingGeo
    but whose MATI parent is a real authored surface material (research/fh4-views.md)."""
    if mesh.render_pass != 0x11 or mat.name.lower().split("|")[0] != "backfacinggeo":
        return None
    parent = getattr(mat, "parent_material", None)
    if not parent:
        return None
    stem = parent.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".materialbin")
    shader = (mat.params.shader_name or "").lower()
    if stem in BACKING_PARENTS or shader in BACKING_SHADERS:
        return None
    if stem == "chrome" and fm.is_cockpit_exterior(section_name(kind, part)):
        return "chrome"
    # Require a resolved swatch so incomplete metal bindings never fall back to white.
    if sheets is None or swatch(sheets.ns, mat) is None:
        return None
    if stem in ("blackglass", "gls_limotint"):
        return "black_glass"
    return fallback_role(kind, part, mat)


# int_simpleglass CBMP bytes 0, 16, 20 and 24 in the clear instrument pass
# (0x1c). The shader uses (1 - CB0[0][1].y) * tint in transmission.
# See #967 and #1006 for the source surveys and vanilla Zonda's chassis-linked cover.
CLEAR_GAUGE_GLASS = {
    GLASS_TINT: (1.0, 1.0, 1.0, 1.0),
    1087173465: 0.25,
    3255745165: float(np.float32(0.02)),
    3179414405: 1.0,
}


def clear_simple_gauge_glass(mat, render_pass):
    if render_pass != 0x1C or mat.params.shader_name != "int_simpleglass":
        return False
    return {key: getattr(p, "value", None) for key, p in mat.params.parameters.items()} == CLEAR_GAUGE_GLASS


def hood_gauge_cover(kind, part, mat, render_pass):
    # The hood instrument uses the cabin cover's transmission pass (#1265).
    return kind == "Hood" and not part.startswith("damage") and clear_simple_gauge_glass(mat, render_pass)


def _mesh_role_base(kind, part, mesh, mat, lods, driver, inserts, sheets, *, model=None):
    source = (model, mesh) if model is not None else None
    insert = lods and kind == "Windows" and part in inserts and mat.params.shader_name == "int_simpleglass"
    tech = "window" if insert else role(kind, part, mat, sheets=sheets, source=source)
    if lods and (
        (tech == "dsf_trim_art" and hood_gauge_cover(kind, part, mat, mesh.render_pass))
        or (
            mesh.render_pass == 0x3C
            and (
                tech == "dsf_trim_art"
                or (
                    tech == "black_glass"
                    and part_type(kind) in ("PrimaryLights", "SecondaryLights")
                    and mat.name.lower().split("|")[0] == "blackglass"
                )
            )
            and passive_lamp_lens(kind, part, mat, sheets=sheets, source=source)
        )
    ):
        tech = "detail_glass_fh4"
    if not tech and driver:
        # Keep exterior draws (lods) untouched so damage panels and fh4_backing stay intact.
        tech = cockpit_backfacing_role(kind, part, mesh, mat, sheets=sheets)
        if tech:
            return tech, [], True
    return backing_technique(tech, mat.params), lods, False


def exterior_pure_metal(tech: str | None, lods, mat, sheets) -> bool:
    """True when an exterior fallback `dsf_trim_art` draw is a neutral bare conductor."""
    if not lods or tech != "dsf_trim_art":
        return False
    ns = getattr(sheets, "ns", None) if sheets is not None else None
    return is_pure_metal_chrome(ns, mat)


def _mesh_role(kind, part, mesh, mat, lods, driver, inserts, sheets, *, model=None):
    tech, exterior, deferred = _mesh_role_base(kind, part, mesh, mat, lods, driver, inserts, sheets, model=model)
    if not deferred and exterior_pure_metal(tech, exterior, mat, sheets):
        return "chrome", exterior, False
    return tech, exterior, deferred


def backing_technique(tech, params):
    # Unassigned housings still reflect, with no UPVH emitter.
    # Never promote non-LIGHTS (int_)m_ch* draws (e.g. 17k chassis/engine/door draws).
    if (
        tech in ("dsf_trim_art", "chrome")
        and params.shader_name not in ILLUMINATING_GLASS
        and params.shader_name not in METAL_EMISSIVE_SHADERS
        and backing_pbr(params)
    ):
        return "fh4_reflector"
    return tech


def fallback_role(kind, part, mat):
    if section_name(kind, part) in ("interior", "steering_wheel"):
        return "interior"
    if getattr(mat, "primary_paint", False) is True:
        return "body_fh4"
    # car_limotintglass writes only the opaque reflection target. Reuse the
    # named gls_limotint technique for unnamed exterior trim (fh4-glass.md).
    if mat.params.shader_name == "car_limotintglass":
        return "black_glass"
    if passive_pattern_lens(kind, part, mat):
        return "detail_glass_fh4"
    return "dsf_trim_art"


# CarLightScenario.pc.pso material constants. See fh4-emitters.md, #1244.
LIGHTING_METAL_F0 = 2475239088
LIGHTING_IS_METAL = 2560295535
RTNT_F0 = 237580586
RTNT_SW = 259058124
LBK_CH3_F0 = 530277512
METAL_LIGHTING = fh4_lamps.LIGHTING | {
    "lighting_rainlightch1",
    "lighting_rainlightch1_nofade",
    "ch3_nonmetallightbuckets",  # CB0[0][11].x selects metal despite the name (fh4-lenses.md, #1244).
}
LBK_SCALES = {
    "lbk_ch1normal_ch1illumination": LIGHTING_METAL_F0,
    "lbk_ch1normal_ch3illumination": LBK_CH3_F0,
}

# Confirmed-static CarLightScenario.pc.pso emission colour & RGB-map bindings (#1244 PR C):
# - lighting_ch1simple (@0x68c, PS L145-154) & lighting_rainlightch1(_nofade) (@0x6d4/@0x77c, L141-150):
#     selects T5[16].rgb (2408123936) when [8].z (3755275132) else (1, 1, 1),
#     then overwrites with T5[16].r * CB0[0][2].rgb (1149437674) when [8].w (128760095) is zero.
# - lighting_ch1simple_wrad (@0x704, L148-153, L193):
#     multiplies (T5[16].rgb when [15].z (3755275132) else (1, 1, 1)) by CB0[0][2].rgb (1149437674).
# - lighting_ch1normlitertint (@0x734, L139-143), (int_)m_ch1normglossalphaemissive (@0x764/@0x7c4):
#     selects T_emit.rgb (1156339763) when 128760095 else T_emit.r * 3272132913.
# - lbk_ch1normal_ch{1,3}illumination (@0x794, L171-180; CH3 VS L353 v1.xy = TEXCOORD2):
#     sums T6[18](r1 * 763429556) with optional T4[16](uv{0|2} * 3582298242) gated by 1547525043,
#     then replaces with r5.x * 3272132913 when 128760095 is zero.
# - glm_* / gls_* / lighting_gls_* / gls_litch2bump_ch1masktint:
#     selects T_emit.rgb (1156339763) when 4285001346 else T_emit.r * 2614023278 (200487307 gate on GLASS_EMISSIVE_SHADERS).
# - PATTERN_GLASS_SHADERS: interpolates 3519705867 -> 1210586378 by T_mask.r (L1284-1285 / L1195-1196).
LIGHTING_EMISSION_COLOUR = 1149437674
SIMPLE_RGB_MAP = 3755275132
EMIT_RGB_MAP = 128760095
GLASS_EMISSION_T8_SWITCH = 3589082118
LBK_ADD_EMIT_ENABLED = 1547525043
LBK_ADD_EMIT_MAP = 2343487776
LBK_ADD_EMIT_TILING = 3582298242
SIMPLE_EMIT_SHADERS = frozenset({"lighting_ch1simple", "lighting_rainlightch1", "lighting_rainlightch1_nofade"})
SCALAR_LIGHTING_EMIT_SHADERS = frozenset(
    {
        "lighting_ch1normlite_ch1mask",
        "lighting_ch1normlite_ch1mask_wrad",
        "lighting_ch1normlite_ch1mask_ch1opacity",
        "lighting_ch2normlite_ch1mask",
        "lighting_ch2normlite_ch1mask_wrad",
        "lighting_nomaps",
        "lighting_flashinglights_001",
    }
)
GLASS_RGB_EMIT_SHADERS = fh4_lamps.GLASS_EMISSIVE_SHADERS | LIT_GLASS_SHADERS
CH1_METAL_EMIT_SHADERS = frozenset(
    {"lighting_ch1normlitertint", "m_ch1normglossalphaemissive", "int_m_ch1normglossalphaemissive"}
)
CH2_METAL_EMIT_SHADERS = frozenset({"m_ch2normglossalphaemissive", "int_m_ch2normglossalphaemissive"})


def unit_chromaticity(rgb) -> tuple[float, float, float] | None:
    """Scale-invariant linear chromaticity c / max(c); fails closed (None) on zero/invalid."""
    if isinstance(rgb, np.ndarray):
        if rgb.ndim != 1 or len(rgb) not in (3, 4) or rgb.dtype == np.bool_:
            return None
        items = rgb[:3].tolist()
    elif isinstance(rgb, (tuple, list)) and len(rgb) in (3, 4):
        items = rgb[:3]
    else:
        return None
    nums = [_finite_nonbool(x) for x in items]
    if any(x is None or x < 0.0 for x in nums):
        return None
    peak = max(nums)
    if peak <= 0.0:
        return None
    return nums[0] / peak, nums[1] / peak, nums[2] / peak


def _field_unit_chroma(fields: dict, key: int) -> tuple[float, float, float] | None:
    return unit_chromaticity(getattr(fields.get(key), "value", None))


def _scalar_mode(fields: dict, key: int) -> tuple | None:
    chroma = _field_unit_chroma(fields, key)
    return ("scalar", chroma) if chroma is not None else None


def _simple_emission_mode(shader: str, fields: dict) -> tuple | None:
    if shader == "lighting_ch1simple_wrad":
        use_tex = getattr(fields.get(SIMPLE_RGB_MAP), "value", None)
        chroma = _field_unit_chroma(fields, LIGHTING_EMISSION_COLOUR)
        if chroma is None or not isinstance(use_tex, bool):
            return None
        return ("rgb_map", 2408123936, 694459652, 0, chroma) if use_tex else ("scalar", chroma)
    use_rgb = getattr(fields.get(EMIT_RGB_MAP), "value", None)
    if use_rgb is False:
        return _scalar_mode(fields, LIGHTING_EMISSION_COLOUR)
    if use_rgb is True:
        use_tex = getattr(fields.get(SIMPLE_RGB_MAP), "value", None)
        if use_tex is True:
            return ("rgb_map", 2408123936, 694459652, 0, None)
        if use_tex is False:
            return ("scalar", (1.0, 1.0, 1.0))
    return None


def _metal_emission_mode(shader: str, fields: dict) -> tuple | None:
    if getattr(fields.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is not True:
        return None
    use_rgb = getattr(fields.get(EMIT_RGB_MAP), "value", None)
    if use_rgb is False:
        return _scalar_mode(fields, METAL_EMISSION_COLOUR)
    if use_rgb is not True:
        return None
    if shader in CH1_METAL_EMIT_SHADERS:
        return ("rgb_map", 1156339763, 763429556, 0, None)
    add_t4 = getattr(fields.get(LBK_ADD_EMIT_ENABLED), "value", None)
    if not isinstance(add_t4, bool):
        return None
    t4_ch = 2 if shader == "lbk_ch1normal_ch3illumination" else 0
    return ("lbk_rgb", 1156339763, add_t4, LBK_ADD_EMIT_MAP, LBK_ADD_EMIT_TILING, t4_ch)


def _glass_emission_mode(shader: str, fields: dict) -> tuple | None:
    if (
        shader in fh4_lamps.GLASS_EMISSIVE_SHADERS
        and getattr(fields.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is not True
    ):
        return None
    use_rgb = getattr(fields.get(EMISSION_RGB_MAP), "value", None)
    if use_rgb is False:
        return _scalar_mode(fields, EMISSION_COLOUR)
    if use_rgb is not True:
        return None
    if (
        shader in ("glm_ch1_illuminatingglass_ch1mask", "glm_ch2_illuminatingglass_ch1mask")
        and getattr(fields.get(GLASS_EMISSION_T8_SWITCH), "value", None) is not False
    ):
        return None
    return ("rgb_map", 1156339763, 763429556, int(shader.startswith("glm_ch2")), None)


def _pattern_emission_mode(fields: dict) -> tuple | None:
    if getattr(fields.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is not True:
        return None
    c0 = _banner_base_rgb(fields.get(fh4_lamps.PATTERN_EMISSION_COLOURS[0]))
    c1 = _banner_base_rgb(fields.get(fh4_lamps.PATTERN_EMISSION_COLOURS[1]))
    if c0 is None or c1 is None:
        return None
    p0, p1 = max(c0), max(c1)
    if p0 <= 0.0 and p1 <= 0.0:
        return None
    if p0 <= 0.0:
        return ("scalar", unit_chromaticity(c1))
    if p1 <= 0.0 or c0 == c1:
        return ("scalar", unit_chromaticity(c0))
    return ("pattern_lerp", c0, c1)


def emission_mode(shader: str | None, fields: dict | None) -> tuple | None:
    """Confirmed-static DXBC emission colour/RGB-map descriptor, failing closed on missing/invalid."""
    if not shader or not isinstance(fields, dict):
        return None
    if shader in SIMPLE_EMIT_SHADERS or shader == "lighting_ch1simple_wrad":
        return _simple_emission_mode(shader, fields)
    if shader in SCALAR_LIGHTING_EMIT_SHADERS:
        return _scalar_mode(fields, LIGHTING_EMISSION_COLOUR)
    if shader in CH1_METAL_EMIT_SHADERS or shader in LBK_SCALES:
        return _metal_emission_mode(shader, fields)
    if shader in GLASS_RGB_EMIT_SHADERS:
        return _glass_emission_mode(shader, fields)
    if shader in PATTERN_GLASS_SHADERS:
        return _pattern_emission_mode(fields)
    if shader in CH2_METAL_EMIT_SHADERS:
        if getattr(fields.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is not True:
            return None
        return _scalar_mode(fields, EMISSION_COLOUR)
    return None


# rad_ch1_diffnorm / rad_ch2_diffnorm CarLightScenario.pc.pso
# (CBMP @0x65c, TXMP @0x908, PS L108-121, L1222-1235, L1244-1265; research/fh4-lenses.md, #1244):
# - [15].x (94634471): diffuse map switch -> T5[16] (3165326196 @ UV0*142355561 | 3394122313 @ UV1*822378793)
# - [15].y (2560295535): IsMetal -> metal D=0, F0=[1]*[2] (2475239088 * (2946951298 | 3222774398));
#   dielectric D=[0] (4111874494) or T5[16], F0=[3] (707099360, 0.04 on 100% of stock draws); gloss [12].y (1391041955).
RAD_DIFFNORM_DIFFUSE = 4111874494
RAD_DIFFNORM_DIELECTRIC_F0 = 707099360
RAD_DIFFNORM_USE_MAP = 94634471
RAD_DIFFNORM_GLOSS = 1391041955
RAD_DIFFNORM_TINTS = {
    "rad_ch1_diffnorm": 2946951298,
    "rad_ch2_diffnorm": 3222774398,
}
RAD_DIFFNORM_MAPS = {
    "rad_ch1_diffnorm": (3165326196, 142355561, 0),
    "rad_ch2_diffnorm": (3394122313, 822378793, 1),
}
_RAD_DIELECTRIC_F0 = 0.04
_RAD_DIELECTRIC_F0_TOL = 1e-4


def _rad_rgb(fields, key) -> tuple[float, float, float] | None:
    """Validate a 3- or 4-component non-negative finite linear RGB parameter."""
    return _banner_base_rgb(fields.get(key))


def _is_rad_dielectric_f0(f0: tuple[float, float, float]) -> bool:
    return all(abs(c - _RAD_DIELECTRIC_F0) <= _RAD_DIELECTRIC_F0_TOL for c in f0)


def _rad_diffnorm_pbr(shader, fields) -> tuple[bool, float] | None:
    """Validated (is_metal, gloss) for rad_ch{1,2}_diffnorm under FORZA_FH4LampBacking."""
    if not isinstance(fields, dict):
        return None
    metal = getattr(fields.get(LIGHTING_IS_METAL), "value", None)
    if not isinstance(metal, bool):
        return None
    gloss = _unit_num(fields, RAD_DIFFNORM_GLOSS)
    if gloss is None:
        return None
    if metal:
        if _rad_rgb(fields, LIGHTING_METAL_F0) is None or _rad_rgb(fields, RAD_DIFFNORM_TINTS[shader]) is None:
            return None
        return True, gloss
    if getattr(fields.get(RAD_DIFFNORM_USE_MAP), "value", None) is not False:
        return None
    diel_f0 = _rad_rgb(fields, RAD_DIFFNORM_DIELECTRIC_F0)
    if diel_f0 is None or not _is_rad_dielectric_f0(diel_f0):
        return None
    if _rad_rgb(fields, RAD_DIFFNORM_DIFFUSE) is None:
        return None
    return False, gloss


# (int_)m_ch{1,2}normglossalphaemissive CarLightScenario.pc.pso metallic IBL &
# emission-mask bindings (#1244 PR D, research/fh4-lenses.md):
# - m_ch1normglossalphaemissive (CBMP @0x764, TXMP @0xa94, PS L152-198, L748, L819-863, L1901-1915)
# - m_ch2normglossalphaemissive (CBMP @0x764, TXMP @0xa54, PS L160-205, L811-852, L1889-1903)
# - int_m_ch1normglossalphaemissive (CBMP @0x7c4, TXMP @0xa5c, PS L114-213, L1199-1215)
# - int_m_ch2normglossalphaemissive (CBMP @0x7c4, TXMP @0x9ec, PS L114-209, L1197-1215)
# Pure metal (diffuse = 0), F0 = CB0[0][1] * CB0[0][2] (237580586 * 530277512) when
# mapped/lerp switches are False, scalar gloss = 1391041955 when gloss-lerp switch is False,
# Karis/Lazarov IBL F_ibl = F0 * (0.25 * gloss + 0.75) at normal incidence.
# Exterior m_ch{1,2} fail closed when EMISSIVE_ENABLED (200487307) is False (unsupported
# 3-channel T17[27] TEXCOORD4 branch); interior int_m_ch{1,2} evaluate zero emission cleanly
# when 200487307 is False (unlit pure metal).
METAL_EMISSIVE_CH1_SHADERS = frozenset({"m_ch1normglossalphaemissive", "int_m_ch1normglossalphaemissive"})
METAL_EMISSIVE_CH2_SHADERS = frozenset({"m_ch2normglossalphaemissive", "int_m_ch2normglossalphaemissive"})
METAL_EMISSIVE_SHADERS = METAL_EMISSIVE_CH1_SHADERS | METAL_EMISSIVE_CH2_SHADERS
METAL_EMISSIVE_EXTERIOR_SHADERS = frozenset({"m_ch1normglossalphaemissive", "m_ch2normglossalphaemissive"})
METAL_CH1_GLOSS_LERP = 1510843242  # m_ch1 CB0[0][15].x, int_m_ch1 CB0[0][10].w
METAL_CH2_GLOSS_LERP = 4121226912  # m_ch2 CB0[0][14].x, int_m_ch2 CB0[0][8].w


def _metal_emissive_f0(shader: str, fields) -> tuple[float, float, float] | None:
    """Validated pure-metal F0 = C1 * C2 for constant-branch (int_)m_ch{1,2}normglossalphaemissive."""
    if shader not in METAL_EMISSIVE_SHADERS or not isinstance(fields, dict):
        return None
    em_en = getattr(fields.get(fh4_lamps.EMISSIVE_ENABLED), "value", None)
    if shader in METAL_EMISSIVE_EXTERIOR_SHADERS:
        if em_en is not True:
            return None  # Unsupported 3-channel T17[27] RGB-mask branch when False.
    elif not isinstance(em_en, bool):
        return None
    ch1 = shader in METAL_EMISSIVE_CH1_SHADERS
    mapped_key = fh4_emblems.DIFFUSE_MAP if ch1 else fh4_emblems.CH2_DIFFUSE
    lerp_key = fh4_emblems.LERP if ch1 else fh4_emblems.CH2_LERP
    if getattr(fields.get(mapped_key), "value", None) is not False:
        return None
    if getattr(fields.get(lerp_key), "value", None) is not False:
        return None
    c1 = _rad_rgb(fields, fh4_emblems.COLOUR)
    c2 = _rad_rgb(fields, fh4_emblems.MULTIPLIER)
    if c1 is None or c2 is None:
        return None
    return tuple(a * b for a, b in zip(c1, c2, strict=True))


def _metal_emissive_pbr(shader: str, fields) -> tuple[bool, float] | None:
    """Validated (True, gloss) for (int_)m_ch{1,2}normglossalphaemissive under FORZA_FH4LampBacking."""
    if _metal_emissive_f0(shader, fields) is None:
        return None
    glerp_key = METAL_CH1_GLOSS_LERP if shader in METAL_EMISSIVE_CH1_SHADERS else METAL_CH2_GLOSS_LERP
    if getattr(fields.get(glerp_key), "value", None) is not False:
        return None
    gloss = _unit_num(fields, RAD_DIFFNORM_GLOSS)
    return (True, gloss) if gloss is not None else None


def backing_pbr(params):
    """CarLightScenario material constants, independent of the lamp function."""
    shader = getattr(params, "shader_name", None)
    fields = getattr(params, "parameters", None)
    if not shader or not fields:
        return None
    if any(
        getattr(fields.get(key), "value", None) == 72 for key in (fh4_lamps.LIGHT_OFFSET, fh4_lamps.EMISSIVE_OFFSET)
    ):
        return None  # Offset_MarkerLight is unresolved (#1243).
    if shader in RAD_DIFFNORM_TINTS:
        return _rad_diffnorm_pbr(shader, fields)
    if shader in METAL_EMISSIVE_SHADERS:
        return _metal_emissive_pbr(shader, fields)
    if shader in METAL_LIGHTING:
        metal = getattr(fields.get(LIGHTING_IS_METAL), "value", None)
    elif shader in LBK_SCALES or shader in ("lighting_ch1normlitertint", "lighting_flashinglights_001"):
        metal = True
    elif shader in ILLUMINATING_GLASS:
        metal = False
    else:
        return None
    # Flashing lights bind gloss at [4].x. Other programs use the lighting/lbk
    # CH1 or rtint/lbk CH3/glass hashes (fh4-lenses.md, #1244).
    if shader == "lighting_flashinglights_001":
        gloss = fields.get(2982486073)
    else:
        gloss = fields.get(1610174055) or fields.get(1391041955)
    if metal is None or getattr(gloss, "value", None) is None:
        return None
    return metal, gloss.value


def reflector_f0(shader, params, *, texture_fallback=False):
    """Linear normal-incidence reflectance, before the sheet's sRGB encode."""
    if shader in RAD_DIFFNORM_TINTS:
        if not isinstance(params, dict) or getattr(params.get(LIGHTING_IS_METAL), "value", None) is not True:
            return None
        base = _rad_rgb(params, LIGHTING_METAL_F0)
        tint = _rad_rgb(params, RAD_DIFFNORM_TINTS[shader])
        if base is None or tint is None:
            return None
        return tuple(b * t for b, t in zip(base, tint, strict=True))
    if shader in METAL_EMISSIVE_SHADERS:
        return _metal_emissive_f0(shader, params)
    if shader == "lighting_flashinglights_001" or (
        shader in METAL_LIGHTING and getattr(params.get(LIGHTING_IS_METAL), "value", None) is True
    ):
        return getattr(params.get(LIGHTING_METAL_F0), "value", None)
    if shader != "lighting_ch1normlitertint" and shader not in LBK_SCALES:
        return None
    colour = getattr(params.get(RTNT_F0), "value", None)
    textured = getattr(params.get(RTNT_SW), "value", None)
    if colour is None or textured is None or (textured and not texture_fallback):
        return None
    if shader == "lighting_ch1normlitertint":
        return colour
    scale = getattr(params.get(LBK_SCALES[shader]), "value", None)
    if scale is not None:
        return tuple(c * s for c, s in zip(colour[:3], scale[:3], strict=True))
    return None


# Exterior / wheel / brake metal CarLightScenario.pc.pso CBMP & TXMP hashes
# (research/fh4-paint.md, #1240 PR 1):
# - m_ch1normglossalphaemissive (CBMP 0x764, TXMP 0xa94, PS 152-198, 819-845):
#     [0] FIRST, [1] COLOUR, [2] MULTIPLIER, [3] METAL_EMISSION_COLOUR (gated by
#     [15].z EMISSION), [14].y DIFFUSE_MAP -> T18[28] METAL_TINT_MAP,
#     [14].z LERP -> T7[17].r GLOSS.
# - m_ch1normglossalphaemissive_updated (CBMP 0x824, TXMP 0xb80, PS 143-163, 838-849):
#     same metal branch at [1]/[2]/[3] & [15].xy / [16].w, plus dielectric override
#     [15].z METAL_UPDATED_DIELECTRIC -> D = [0] METAL_UPDATED_DIFFUSE, F0 = 0.04.
# - m_ch1norm_ch2gloss_sch1lerp (CBMP 0x764, TXMP 0x9d0, PS 139-149):
#     [0] FIRST, [1] COLOUR, [2] MULTIPLIER, [12].x CH2_DIFFUSE -> T17[28] METAL_TINT_MAP,
#     unconditional T6[17].r GLOSS lerp on shared TEXCOORD1 * [8].xy.
METAL_TINT_MAP = 1284940182
METAL_EMISSION_COLOUR = 3272132913
METAL_UPDATED_DIFFUSE = 915893291
METAL_UPDATED_DIELECTRIC = 2361114463
METAL_CH1_SHADERS = frozenset({"m_ch1normglossalphaemissive", "m_ch1normglossalphaemissive_updated"})
METAL_CH2_LERP = "m_ch1norm_ch2gloss_sch1lerp"
METAL_EMISSION_GATED_SHADERS = METAL_CH1_SHADERS | frozenset(
    {
        "int_m_ch1normglossalphaemissive",
        "m_ch2normglossalphaemissive",
        "int_m_ch2normglossalphaemissive",
    }
)

# Brake-disc rotor CarLightScenario.pc.{vso,pso} CBMP & TXMP hashes
# (research/fh4-paint.md, #1240 PR 2):
# - rotor (CBMP 16, TXMP 16, VS 369-372, PS 129-194, 1732-1733)
# - ambakes_rotor (CBMP 15, TXMP 17, VS 363-366, PS 119-165)
# Both pass transformed TEXCOORD3 in v1.zw, sample T18.a at v1.zw * C4.xy,
# evaluate clean diffuse D = lerp(C0, C1, T18.a) if C7.x else C0, blend
# w = lerp(T18.a, T17.a(v1.zw * (18.043480, 7.173913)), T19.r(v1.zw)) if C7.z
# else T18.a, and evaluate F0 = lerp(C2, C3, w) (at normal incidence C7.y r8 = 1).
ROTOR_SHADERS = frozenset({"rotor", "ambakes_rotor"})
ROTOR_DIFFUSE_A = 1152988284  # CB0[0][0]
ROTOR_DIFFUSE_B = 3713749629  # CB0[0][1]
ROTOR_DISC_TILING = 2912882079  # CB0[0][4].xy
ROTOR_DIFFUSE_LERP = 2992870666  # CB0[0][7].x
ROTOR_GRAIN_BLEND = 926621450  # CB0[0][7].z
ROTOR_GRAIN_MAP = 398211992  # T6[17].a (rotor) / T7[18].a (ambakes_rotor)
ROTOR_DISC_MAP = 3905994620  # T7[18].a (rotor) / T8[19].a (ambakes_rotor)
ROTOR_BLEND_MAP = 2896880834  # T8[19].r (rotor) / T9[20].r (ambakes_rotor)
ROTOR_GRAIN_TILING = (18.043480, 7.173913)  # PS l(18.043480, 7.173913)
# 1- and 2-channel DXGI formats (BC4_UNORM/SNORM, BC5_UNORM/SNORM) have no alpha channel; D3D11 returns 1.0.
_ROTOR_NO_ALPHA_FMTS = frozenset({fh4_emblems.BC4, fh4_badge_bake._BC4_SNORM, fh4_emblems.BC5, 84})


def _triangle_quadrature(subdivisions: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Equal-area barycentric centroids of an n x n triangle subdivision."""
    pts = []
    for i in range(subdivisions):
        for j in range(subdivisions - i):
            pts.append(((i + 1.0 / 3.0) / subdivisions, (j + 1.0 / 3.0) / subdivisions))
            if i + j + 1 < subdivisions:
                pts.append(((i + 2.0 / 3.0) / subdivisions, (j + 2.0 / 3.0) / subdivisions))
    arr = np.asarray(pts, dtype=np.float64)
    return 1.0 - arr[:, 0] - arr[:, 1], arr[:, 0], arr[:, 1]


# n=8 (64 equal-area samples/tri) matches n=16 within <= 2 sRGB on all 2,951 stock draws.
_ROTOR_QUAD = _triangle_quadrature(8)


def _decode_linear_rgb(ns, path, cache):
    """Decode a DX10 DDS swatchbin to hardware-linear float64 RGB (H, W, 3).

    Honors D3D11 sRGB hardware decode (DXGI 29/72/75/78/99) and missing-channel
    zero fill (BC4 -> (R, 0, 0), BC5 -> (R, G, 0)) rather than Pillow's greyscale
    expansion (fh4_badge_bake._decode).
    """
    data = fh4_calipers._load_dds_bytes(ns, path, cache)
    if data is None:
        return None
    if len(data) >= fh4_emblems.BLOCK_START and data[:4] == b"DDS " and data[84:88] == b"DX10":
        fmt = struct.unpack_from("<I", data, dds.DDS_HEADER_SIZE)[0]
        if fmt == fh4_badge_bake._RGBA_SRGB:
            h, w = struct.unpack_from("<II", data, 12)
            if len(data) < fh4_emblems.BLOCK_START + w * h * 4:
                return None
            rgba = np.frombuffer(data, np.uint8, w * h * 4, fh4_emblems.BLOCK_START).reshape(h, w, 4)
            return fh4_emblems._SRGB_TO_LINEAR[rgba[:, :, :3]]
    decoded = fh4_calipers._decode_dds_rgba(data)
    if decoded is None:
        return None
    rgba, fmt = decoded
    if fmt in (fh4_emblems.BC4, fh4_badge_bake._BC4_SNORM):
        rgb = np.zeros((*rgba.shape[:2], 3), dtype=np.float64)
        rgb[..., 0] = rgba[..., 0].astype(np.float64) / 255.0
        return rgb
    lin = fh4_calipers._to_linear_rgb(rgba[:, :, :3], fmt)
    if fmt == fh4_emblems.BC5:
        lin = lin.copy()
        lin[..., 2] = 0.0
    return lin


def _metal_map_mean(ns, field, *, red_only=False):
    """Cached per-car hardware-linear area mean of an FH4 texture."""
    path = getattr(field, "path", None)
    if not isinstance(path, str) or not path:
        return None
    averages = ns.setdefault("metal_surface_averages", {}) if isinstance(ns, dict) else {}
    key = path.casefold(), red_only
    if key not in averages:
        lin = _decode_linear_rgb(ns, path, {})
        if lin is None or not lin.size:
            averages[key] = None
        elif red_only:
            averages[key] = float(lin[:, :, 0].mean())
        else:
            mean = lin.mean(axis=(0, 1))
            averages[key] = (float(mean[0]), float(mean[1]), float(mean[2]))
    return averages[key]


def _ch1_metal_swatch(ns, shader, params):
    """Clean normal-incidence reflectance for m_ch1normglossalphaemissive(_updated)."""
    if getattr(params.get(fh4_emblems.EMISSION), "value", None) is not False:
        return None
    if shader == "m_ch1normglossalphaemissive_updated":
        dielectric = getattr(params.get(METAL_UPDATED_DIELECTRIC), "value", None)
        if not isinstance(dielectric, bool):
            return None
        if dielectric:
            diff = getattr(params.get(METAL_UPDATED_DIFFUSE), "value", None)
            return fh4_forzavista.reflectance(diff, (0.04, 0.04, 0.04)) if diff is not None else None
    mapped = getattr(params.get(fh4_emblems.DIFFUSE_MAP), "value", None)
    lerp_on = getattr(params.get(fh4_emblems.LERP), "value", None)
    if not isinstance(mapped, bool) or not isinstance(lerp_on, bool):
        return None
    colour = (
        _metal_map_mean(ns, params.get(METAL_TINT_MAP))
        if mapped
        else getattr(params.get(fh4_emblems.COLOUR), "value", None)
    )
    mult = getattr(params.get(fh4_emblems.MULTIPLIER), "value", None)
    if colour is None or mult is None:
        return None
    f0 = np.asarray(colour[:3], dtype=np.float64) * np.asarray(mult[:3], dtype=np.float64)
    if lerp_on:
        low = getattr(params.get(fh4_emblems.FIRST), "value", None)
        if low is None:
            return None
        low_rgb = np.asarray(low[:3], dtype=np.float64)
        if not np.array_equal(low_rgb, f0):
            weight = _metal_map_mean(ns, params.get(fh4_emblems.GLOSS), red_only=True)
            if weight is None:
                return None
            f0 = low_rgb + weight * (f0 - low_rgb)
    return fh4_forzavista.reflectance((0.0, 0.0, 0.0), f0)


def _ch2_lerp_swatch(ns, params):
    """Clean normal-incidence reflectance for m_ch1norm_ch2gloss_sch1lerp (PS 139-149)."""
    mapped = getattr(params.get(fh4_emblems.CH2_DIFFUSE), "value", None)
    low = getattr(params.get(fh4_emblems.FIRST), "value", None)
    mult = getattr(params.get(fh4_emblems.MULTIPLIER), "value", None)
    if not isinstance(mapped, bool) or low is None or mult is None:
        return None
    low_rgb = np.asarray(low[:3], dtype=np.float64)
    mult_rgb = np.asarray(mult[:3], dtype=np.float64)
    if not mapped:
        colour = getattr(params.get(fh4_emblems.COLOUR), "value", None)
        if colour is None:
            return None
        high_rgb = np.asarray(colour[:3], dtype=np.float64) * mult_rgb
        if np.array_equal(low_rgb, high_rgb):
            f0 = low_rgb
        else:
            weight = _metal_map_mean(ns, params.get(fh4_emblems.GLOSS), red_only=True)
            if weight is None:
                return None
            f0 = low_rgb + weight * (high_rgb - low_rgb)
        return fh4_forzavista.reflectance((0.0, 0.0, 0.0), f0)
    # T17[28] and T6[17] share wrapped TEXCOORD1 * [8].xy (PS 139, 143, 147);
    # evaluate per-texel on their finer grid before area averaging.
    gloss_path = getattr(params.get(fh4_emblems.GLOSS), "path", None)
    tint_path = getattr(params.get(METAL_TINT_MAP), "path", None)
    if not gloss_path or not tint_path:
        return None
    cache = {}
    gloss_lin = _decode_linear_rgb(ns, gloss_path, cache)
    tint_lin = _decode_linear_rgb(ns, tint_path, cache)
    if gloss_lin is None or tint_lin is None:
        return None
    weight = gloss_lin[:, :, 0:1]
    shape = tuple(map(max, weight.shape[:2], tint_lin.shape[:2]))
    if weight.shape[:2] != shape:
        weight = fh4_badge_bake._sample(weight, shape, clamp=False)
    if tint_lin.shape[:2] != shape:
        tint_lin = fh4_badge_bake._sample(tint_lin, shape, clamp=False)
    f0 = (low_rgb + weight * (tint_lin * mult_rgb - low_rgb)).mean(axis=(0, 1))
    return fh4_forzavista.reflectance((0.0, 0.0, 0.0), f0)


def _rotor_num(value) -> float | None:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.integer, np.floating)):
        return None
    num = float(value)
    return num if math.isfinite(num) else None


def _has_bool(value) -> bool:
    if isinstance(value, (bool, np.bool_)):
        return True
    if isinstance(value, (list, tuple)):
        return any(_has_bool(item) for item in value)
    return False


def _rotor_float_array(values, *, ndim: int) -> np.ndarray | None:
    if not isinstance(values, np.ndarray) and _has_bool(values):
        return None
    try:
        arr = np.asarray(values)
    except (TypeError, ValueError):
        return None
    if arr.ndim != ndim or arr.dtype == np.bool_ or not np.issubdtype(arr.dtype, np.number):
        return None
    out = arr.astype(np.float64, copy=False)
    return out if np.isfinite(out).all() else None


def _rotor_vec(params, key) -> np.ndarray | None:
    val = getattr(params.get(key), "value", None)
    if isinstance(val, np.ndarray):
        if val.ndim != 1 or len(val) < 3 or val.dtype == np.bool_:
            return None
        items = val[:3].tolist()
    elif isinstance(val, (tuple, list)) and len(val) >= 3:
        items = val[:3]
    else:
        return None
    nums = [_rotor_num(x) for x in items]
    if any(x is None or x < 0.0 or x > 1.0 for x in nums):
        return None
    return np.array(nums, dtype=np.float64)


def _rotor_tiling(params, key) -> tuple[float, float] | None:
    val = getattr(params.get(key), "value", None)
    if isinstance(val, np.ndarray):
        if val.ndim != 1 or len(val) != 2 or val.dtype == np.bool_:
            return None
        items = val.tolist()
    elif isinstance(val, (tuple, list)) and len(val) == 2:
        items = val
    else:
        return None
    u, v = _rotor_num(items[0]), _rotor_num(items[1])
    return (u, v) if u is not None and v is not None else None


def _rotor_uv3_inputs(uv3_tris, areas) -> tuple[np.ndarray, np.ndarray | None] | None:
    uv3 = _rotor_float_array(uv3_tris, ndim=3)
    if uv3 is None or uv3.shape[1:] != (3, 2) or not len(uv3):
        return None
    if areas is None:
        return uv3, None
    area_arr = _rotor_float_array(areas, ndim=1)
    if area_arr is None or len(area_arr) != len(uv3) or (area_arr < 0.0).any():
        return None
    keep = area_arr > 0.0
    if not keep.any():
        return None
    uv3 = uv3[keep]
    area_arr = area_arr[keep]
    total = float(area_arr.sum())
    if not math.isfinite(total) or total <= 0.0:
        return None
    return uv3, area_arr / total


def _decode_rotor_channel(ns, field, *, channel: int) -> np.ndarray | None:
    """Cached per-car linear plane for rotor T18.a / T17.a (channel=3) or T19.r (channel=0)."""
    path = getattr(field, "path", None)
    if not isinstance(path, str) or not path:
        return None
    planes = ns.setdefault("rotor_channels", {}) if isinstance(ns, dict) else {}
    key = path.casefold(), channel
    if key not in planes:
        if channel == 0:
            lin = _decode_linear_rgb(ns, path, {})
            planes[key] = lin[:, :, 0] if lin is not None and lin.size else None
        else:
            data = fh4_calipers._load_dds_bytes(ns, path, {})
            decoded = fh4_calipers._decode_dds_rgba(data) if data is not None else None
            if decoded is None or not decoded[0].size:
                planes[key] = None
            else:
                rgba, fmt = decoded
                if fmt in _ROTOR_NO_ALPHA_FMTS:
                    planes[key] = np.ones(rgba.shape[:2], dtype=np.float64)
                else:
                    planes[key] = rgba[:, :, 3].astype(np.float64) / 255.0
    return planes[key]


def _sample_wrap(plane: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Bilinear wrap sampling matching D3D11 S1[1] (g_samplerLinearWrap)."""
    h, w = plane.shape
    x = u * w - 0.5
    y = v * h - 0.5
    x0 = np.floor(x).astype(np.int64)
    y0 = np.floor(y).astype(np.int64)
    fx = x - x0
    fy = y - y0
    x0 %= w
    x1 = (x0 + 1) % w
    y0 %= h
    y1 = (y0 + 1) % h
    top = plane[y0, x0] + fx * (plane[y0, x1] - plane[y0, x0])
    bot = plane[y1, x0] + fx * (plane[y1, x1] - plane[y1, x0])
    return top + fy * (bot - top)


def _rotor_uv3_reflectance(
    t18: np.ndarray,
    t17: np.ndarray | None,
    t19: np.ndarray | None,
    c0: np.ndarray,
    c1: np.ndarray | None,
    c2: np.ndarray,
    c3: np.ndarray,
    c4: tuple[float, float],
    uv3_tris: np.ndarray,
    tri_weights: np.ndarray | None,
) -> tuple[int, int, int]:
    b0, b1, b2 = _ROTOR_QUAD
    u3 = uv3_tris[:, :, 0]
    v3 = uv3_tris[:, :, 1]
    qu = u3[:, 0:1] * b0 + u3[:, 1:2] * b1 + u3[:, 2:3] * b2
    qv = v3[:, 0:1] * b0 + v3[:, 1:2] * b1 + v3[:, 2:3] * b2
    a18 = _sample_wrap(t18, qu * c4[0], qv * c4[1])
    if t17 is not None and t19 is not None:
        a17 = _sample_wrap(t17, qu * ROTOR_GRAIN_TILING[0], qv * ROTOR_GRAIN_TILING[1])
        m19 = _sample_wrap(t19, qu, qv)
        w = a18 + m19 * (a17 - a18)
    else:
        w = a18
    if tri_weights is not None:
        wt = tri_weights[:, None] / len(b0)
    else:
        wt = np.full((len(uv3_tris), 1), 1.0 / (len(uv3_tris) * len(b0)), dtype=np.float64)
    d = c0 + a18[..., None] * (c1 - c0) if c1 is not None else c0
    f0 = c2 + w[..., None] * (c3 - c2)
    r_bar = ((d * (1.0 - f0) + f0) * wt[..., None]).sum(axis=(0, 1))
    return fh4_forzavista.reflectance(r_bar, (0.0, 0.0, 0.0))


def rotor_swatch(ns, mat, *, uv3_tris: np.ndarray | None = None, areas: np.ndarray | None = None):
    """Clean normal-incidence reflectance for rotor / ambakes_rotor (PS 129-194, 1732-1733)."""
    mat_params = getattr(mat, "params", None)
    params = getattr(mat_params, "parameters", None)
    if getattr(mat_params, "shader_name", None) not in ROTOR_SHADERS or not isinstance(params, dict):
        return None
    uv3_arr, tri_weights = None, None
    if uv3_tris is not None:
        checked = _rotor_uv3_inputs(uv3_tris, areas)
        if checked is None:
            return None
        uv3_arr, tri_weights = checked
    diff_lerp = getattr(params.get(ROTOR_DIFFUSE_LERP), "value", None)
    grain_blend = getattr(params.get(ROTOR_GRAIN_BLEND), "value", None)
    c0 = _rotor_vec(params, ROTOR_DIFFUSE_A)
    c2 = _rotor_vec(params, fh4_emblems.FIRST)
    c3 = _rotor_vec(params, fh4_emblems.MULTIPLIER)
    if not isinstance(diff_lerp, bool) or not isinstance(grain_blend, bool) or c0 is None or c2 is None or c3 is None:
        return None
    c1 = _rotor_vec(params, ROTOR_DIFFUSE_B) if diff_lerp else None
    if diff_lerp and c1 is None:
        return None
    diff_varies = diff_lerp and not np.array_equal(c0, c1)
    f0_varies = not np.array_equal(c2, c3)
    if not diff_varies and not f0_varies:
        return fh4_forzavista.reflectance(c0, c2)
    tiling = _rotor_tiling(params, ROTOR_DISC_TILING)
    t18 = _decode_rotor_channel(ns, params.get(ROTOR_DISC_MAP), channel=3) if tiling is not None else None
    if tiling is None or t18 is None:
        return None
    need_grain = grain_blend and f0_varies
    t17 = _decode_rotor_channel(ns, params.get(ROTOR_GRAIN_MAP), channel=3) if need_grain else None
    t19 = _decode_rotor_channel(ns, params.get(ROTOR_BLEND_MAP), channel=0) if need_grain else None
    if need_grain and (t17 is None or t19 is None):
        return None
    if uv3_arr is not None:
        return _rotor_uv3_reflectance(
            t18, t17, t19, c0, c1 if diff_varies else None, c2, c3, tiling, uv3_arr, tri_weights
        )
    m18 = float(t18.mean())
    d = c0 + m18 * (c1 - c0) if diff_varies else c0
    w = m18 + float(t19.mean()) * (float(t17.mean()) - m18) if need_grain else m18
    f0 = c2 + w * (c3 - c2)
    return fh4_forzavista.reflectance(d, f0)


# CH2 diffuse-textured, fabric-diffuse, and clearcoat metal CarLightScenario.pc.pso
# CBMP & TXMP hashes (research/fh4-paint.md, #1240 PR 3):
# - int_ch2_norm_diffuse (CBMP 0x6bc, TXMP 0x784, PS 111-144, 1086-1087)
# - w_int_ch2_norm_diffuse (CBMP 0x6ec, TXMP 0x7a0, PS 116-180, 1112-1113):
#     D = T5[16].rgb (700810370, unclamped linear RGB),
#     F0 = 0.04 * 1610174055 if 1243282170 else 0.04, R = D * (1 - F0) + F0.
# - fabric_diffusetexture (CBMP 0x6d4, TXMP 0x770, PS 109-151, 1057, 1067):
#     T5[16].rgb (3394122313) + 0.035 * T6[17].a (4192733069), attenuated toward
#     T7[18].r (2908767733) by saturate(309112195); F0 = 0.04 at normal incidence.
# - w_fabric_diffusetexture (CBMP 0x704, TXMP 0x7e4, PS 114-120, 1117, 1127):
#     D = T5[16].rgb (3394122313), F0 = 0.04, R = D * 0.96 + 0.04.
# - clc_ch2norm_ch1knockoutmask (CBMP 0x764, TXMP 0x920, PS 667-708, 734-737, 1625-1712):
#     clean C10.x (1812199748) off: base C0 (2475239088) * C1 (1472405926),
#     clearcoat F_cc 0.045 weighted by C2.x (188194408).
# - int_clc_metalch2normalch1mask (CBMP 0x794, TXMP 0x990, PS 138-177, 1079-1163):
#     clean C10.z (200487307) & C9.x (1812199748) off: tint T6[18].rgb (3878017450)
#     if C9.z (1312426078) else C1 (1472405926), base C0 * tint, clearcoat 0.045 * C2.x.
CH2_NORM_DIFFUSE_SHADERS = frozenset({"int_ch2_norm_diffuse", "w_int_ch2_norm_diffuse"})
CH2_DIFFUSE_MAP = 700810370  # T5[16]
CH2_F0_SCALE_SWITCH = 1243282170  # CB0[0][2].y
CH2_GLOSS_SCALAR = 1610174055  # CB0[0][1].y / [1].z

FABRIC_DIFFUSE_SHADERS = frozenset({"fabric_diffusetexture", "w_fabric_diffusetexture"})
FABRIC_DIFFUSE_MAP = 3394122313  # T5[16]
FABRIC_NORMAL_MAP = 4192733069  # T6[17].a (linear alpha; BC4/BC5 -> 1.0)
FABRIC_VARIATION_MAP = 2908767733  # T7[18].r (BC5_UNORM red)
FABRIC_MASK_WEIGHT = 309112195  # CB0[0][2].x
FABRIC_HEIGHT_LIFT = 0.035  # fabric_diffusetexture PS 138 l(0.035)

CLC_METAL_SHADERS = frozenset({"clc_ch2norm_ch1knockoutmask", "int_clc_metalch2normalch1mask"})
CLC_SPECULAR_TINT = 1472405926  # CB0[0][1]
CLC_CLEARCOAT_PARAMS = 188194408  # CB0[0][2].x = clearcoat weight
CLC_NORMAL_ALPHA_F0 = 1812199748  # CB0[0][10].x / [9].x
INT_CLC_TINT_MAP_SWITCH = 1312426078  # CB0[0][9].z
INT_CLC_TINT_MAP = 3878017450  # T6[18]
CLC_CLEARCOAT_F0 = 0.045  # clc_* PS 1630 / 1083 l(0.045)


def _alpha_map_mean(ns, field) -> float | None:
    """Cached per-car D3D11 linear alpha mean (never sRGB-decoded; BC4/BC5 -> 1.0)."""
    path = getattr(field, "path", None)
    if not isinstance(path, str) or not path:
        return None
    averages = ns.setdefault("surface_alpha_averages", {}) if isinstance(ns, dict) else {}
    key = path.casefold()
    if key not in averages:
        plane = _decode_rotor_channel(ns, field, channel=3)
        averages[key] = float(plane.mean()) if plane is not None and plane.size else None
    return averages[key]


def _vec_x(params, key) -> float | None:
    """First component of a validated finite non-bool float sequence/1D array in [0, 1]."""
    val = getattr(params.get(key), "value", None)
    if isinstance(val, np.ndarray):
        if val.ndim != 1 or not len(val) or val.dtype == np.bool_:
            return None
        items = val.tolist()
    elif isinstance(val, (tuple, list)) and val:
        items = val
    else:
        return None
    if any(_rotor_num(x) is None for x in items):
        return None
    w = _rotor_num(items[0])
    return w if w is not None and 0.0 <= w <= 1.0 else None


def _clc_weight(params) -> float | None:
    return _vec_x(params, CLC_CLEARCOAT_PARAMS)


def _unit_num(params, key) -> float | None:
    """Finite non-bool scalar in [0, 1] from params[key].value."""
    val = _rotor_num(getattr(params.get(key), "value", None))
    return val if val is not None and 0.0 <= val <= 1.0 else None


# carpaint_standardCarLightScenario.pc.pso CBMP & TXMP hashes
# (research/fh4-paint.md, #1240 PR 5; CBMP 35 entries, TXMP 18 entries):
# - Base & paint selection (PS 142-183):
#     paint colour r7 selects [1] when [14].y else [2] (or T8[17] when [14].w);
#     base colour r6 selects T8[17] or [0] when [15].x else r7 times [9].x;
#     clean diffuse D clamps r6 to [0.0, 0.75].
# - Metallic flake layer & gloss (PS 241-299, 895, 1808-1903, 1906-1925, 2003-2056):
#     metallic weight w_m takes min(T22[31].r if [15].w else [10].y, 1.0);
#     metallic F0 reads [3] (2752865311, type 0 vector skipped by carbin_importer);
#     sub-clearcoat base reflectance is (1 - w_m) * D + w_m * (r7 * F0_m).
#     Flake gloss [9].w (2580310449) and clearcoat gloss sat([11].y * [4].x)
#     (418977416 * 1068103113) are retained on WheelPaint for PR 6 PBR lighting
#     transfer; clearcoat Fresnel F_cc = 0.04 is a specular mirror layer and is
#     not baked into DSF diffuse albedo.
CARPAINT_STANDARD = "carpaint_standard"
CARPAINT_UNIQUE_COLOUR = 3933310910  # CB0[0][0] UniqueBaseColorColorParam (type 1)
CARPAINT_GROUP_COLOUR = 1352962  # CB0[0][1] PaintColorGroupColorParam (type 1)
CARPAINT_BASE_COLOUR = 3234539552  # CB0[0][2] PaintColorColorParam (type 1)
CARPAINT_METALLIC_F0 = 2752865311  # CB0[0][3] metallic/flake F0 vector (type 0)
CARPAINT_CLEARCOAT_GLOSS = 1068103113  # CB0[0][4].x clearcoat gloss (type 1)
CARPAINT_DIFFUSE_SCALE = 1948413061  # CB0[0][9].x DiffuseScale (type 2)
CARPAINT_FLAKE_GLOSS = 2580310449  # CB0[0][9].w FlakeGloss_floatVal (type 2)
CARPAINT_METALLIC_WEIGHT = 2263846833  # CB0[0][10].y metallic weight (type 2)
CARPAINT_CLEARCOAT_SCALE = 418977416  # CB0[0][11].y clearcoat gloss scale (type 2)
CARPAINT_UNIQUE_TEX_SWITCH = 2518010538  # CB0[0][14].x UniqueBaseTextureSwitchBool (type 3)
CARPAINT_GROUP_SWITCH = 2013285020  # CB0[0][14].y ColorGroupSwitchBool (type 3)
CARPAINT_DIFFUSE_TEX_SWITCH = 1902750849  # CB0[0][14].w CH1DiffuseTextureSwitchBool (type 3)
CARPAINT_UNIQUE_COL_SWITCH = 3789039613  # CB0[0][15].x UniqueBaseColorSwitchBool (type 3)
CARPAINT_METALLIC_MAP_SWITCH = 4030612271  # CB0[0][15].w metallic weight map switch (type 3)
CARPAINT_METALLIC_MAP = 729748373  # T22[31].r metallic weight map (type 6)
CARPAINT_DIFFUSE_MAX = 0.75  # PS 183 min r5.yzw, r5.yyzw, l(0, 0.75, 0.75, 0.75)


@dataclass(frozen=True)
class WheelPaint:
    """Decoded carpaint_standard wheel finish (CarLightScenario.pc.pso)."""

    base_reflectance: tuple[float, float, float]
    diffuse: tuple[float, float, float]
    metallic_f0: tuple[float, float, float]
    diffuse_scale: float
    metallic_weight: float
    flake_gloss: float
    clearcoat_gloss: float


def bind_wheel_paint(ns) -> None:
    """Retain carpaint_standard's type-0 metallic F0 vector (2752865311) skipped by carbin_importer."""
    param_cls = ns.get("ShaderParameter") if isinstance(ns, dict) else None
    if param_cls is None or getattr(param_cls, "_wheel_paint_bound", False):
        return
    original = param_cls.deserialize

    def deserialize(self, stream):
        original(self, stream)
        if self.type == 0 and self.hash == CARPAINT_METALLIC_F0 and not hasattr(self, "value"):
            end = stream.tell()
            self.value = struct.unpack("<4f", stream[end - 16 : end])

    param_cls.deserialize = deserialize
    param_cls._wheel_paint_bound = True


def _carpaint_switches(params: dict) -> tuple[bool, bool, bool, bool, bool] | None:
    switches = (
        getattr(params.get(CARPAINT_UNIQUE_TEX_SWITCH), "value", None),
        getattr(params.get(CARPAINT_GROUP_SWITCH), "value", None),
        getattr(params.get(CARPAINT_DIFFUSE_TEX_SWITCH), "value", None),
        getattr(params.get(CARPAINT_UNIQUE_COL_SWITCH), "value", None),
        getattr(params.get(CARPAINT_METALLIC_MAP_SWITCH), "value", None),
    )
    if any(not isinstance(s, bool) for s in switches):
        return None
    return switches


def decode_carpaint_wheel(ns, mat) -> WheelPaint | None:
    """Clean sub-clearcoat base reflectance and PBR gloss inputs for carpaint_standard wheels."""
    mat_params = getattr(mat, "params", None)
    params = getattr(mat_params, "parameters", None)
    if getattr(mat_params, "shader_name", None) != CARPAINT_STANDARD or not isinstance(params, dict):
        return None
    switches = _carpaint_switches(params)
    if switches is None:
        return None
    unique_tex, color_group, diff_tex, unique_col, metal_map = switches
    if unique_tex or diff_tex:
        return None
    r7 = _rotor_vec(params, CARPAINT_GROUP_COLOUR if color_group else CARPAINT_BASE_COLOUR)
    f0 = _rotor_vec(params, CARPAINT_METALLIC_F0)
    flake_gloss = _unit_num(params, CARPAINT_FLAKE_GLOSS)
    cc_base = _vec_x(params, CARPAINT_CLEARCOAT_GLOSS)
    cc_scale = _unit_num(params, CARPAINT_CLEARCOAT_SCALE)
    if r7 is None or f0 is None or flake_gloss is None or cc_base is None or cc_scale is None:
        return None
    if unique_col:
        r6 = _rotor_vec(params, CARPAINT_UNIQUE_COLOUR)
        if r6 is None:
            return None
        if CARPAINT_DIFFUSE_SCALE in params:
            diffuse_scale = _unit_num(params, CARPAINT_DIFFUSE_SCALE)
            if diffuse_scale is None:
                return None
        else:
            diffuse_scale = 0.0
    else:
        diffuse_scale = _unit_num(params, CARPAINT_DIFFUSE_SCALE)
        if diffuse_scale is None:
            return None
        r6 = r7 * diffuse_scale
    if metal_map:
        raw_w = _metal_map_mean(ns, params.get(CARPAINT_METALLIC_MAP), red_only=True)
        w_m = raw_w if raw_w is not None and math.isfinite(raw_w) and 0.0 <= raw_w <= 1.0 else None
    else:
        w_m = _unit_num(params, CARPAINT_METALLIC_WEIGHT)
    if w_m is None:
        return None
    d = np.clip(r6, 0.0, CARPAINT_DIFFUSE_MAX)
    r_base = np.clip((1.0 - w_m) * d + w_m * (r7 * f0), 0.0, 1.0)
    return WheelPaint(
        base_reflectance=(float(r_base[0]), float(r_base[1]), float(r_base[2])),
        diffuse=(float(d[0]), float(d[1]), float(d[2])),
        metallic_f0=(float(f0[0]), float(f0[1]), float(f0[2])),
        diffuse_scale=diffuse_scale,
        metallic_weight=w_m,
        flake_gloss=flake_gloss,
        clearcoat_gloss=min(max(cc_base * cc_scale, 0.0), 1.0),
    )


def _ch2_norm_diffuse_swatch(ns, params):
    """Clean normal-incidence reflectance for (w_)int_ch2_norm_diffuse."""
    if not isinstance(params, dict):
        return None
    scale_f0 = getattr(params.get(CH2_F0_SCALE_SWITCH), "value", None)
    if not isinstance(scale_f0, bool):
        return None
    if scale_f0:
        gloss = _rotor_num(getattr(params.get(CH2_GLOSS_SCALAR), "value", None))
        if gloss is None or gloss < 0.0 or gloss > 1.0:
            return None
        f0 = 0.04 * gloss
    else:
        f0 = 0.04
    diff = _metal_map_mean(ns, params.get(CH2_DIFFUSE_MAP))
    if diff is None:
        return None
    return fh4_forzavista.reflectance(diff, (f0, f0, f0))


def _fabric_diffuse_swatch(ns, shader, params):
    """Clean normal-incidence reflectance for (w_)fabric_diffusetexture."""
    if not isinstance(params, dict):
        return None
    diff = _metal_map_mean(ns, params.get(FABRIC_DIFFUSE_MAP))
    if diff is None:
        return None
    d = np.asarray(diff, dtype=np.float64)
    if shader == "fabric_diffusetexture":
        raw_k = _rotor_num(getattr(params.get(FABRIC_MASK_WEIGHT), "value", None))
        t6_a = _alpha_map_mean(ns, params.get(FABRIC_NORMAL_MAP))
        if raw_k is None or t6_a is None:
            return None
        k = min(max(raw_k, 0.0), 1.0)
        d = d + FABRIC_HEIGHT_LIFT * t6_a
        if k > 0.0:
            t7_r = _metal_map_mean(ns, params.get(FABRIC_VARIATION_MAP), red_only=True)
            if t7_r is None:
                return None
            d = d * (1.0 - k + k * t7_r)
    return fh4_forzavista.reflectance(d, (0.04, 0.04, 0.04))


def _clc_metal_swatch(ns, shader, params):
    """Clean normal-incidence reflectance for clearcoat metal CLC shaders."""
    if not isinstance(params, dict):
        return None
    if (
        shader == "int_clc_metalch2normalch1mask"
        and getattr(params.get(fh4_emblems.EMISSION), "value", None) is not False
    ):
        return None
    if getattr(params.get(CLC_NORMAL_ALPHA_F0), "value", None) is not False:
        return None
    c0 = _rotor_vec(params, LIGHTING_METAL_F0)
    w_cc = _clc_weight(params)
    if c0 is None or w_cc is None:
        return None
    if shader == "int_clc_metalch2normalch1mask":
        mapped = getattr(params.get(INT_CLC_TINT_MAP_SWITCH), "value", None)
        if not isinstance(mapped, bool):
            return None
        if mapped:
            mean = _metal_map_mean(ns, params.get(INT_CLC_TINT_MAP))
            tint = np.asarray(mean, dtype=np.float64) if mean is not None else None
        else:
            tint = _rotor_vec(params, CLC_SPECULAR_TINT)
    else:
        tint = _rotor_vec(params, CLC_SPECULAR_TINT)
    if tint is None:
        return None
    f_cc = w_cc * CLC_CLEARCOAT_F0
    return fh4_forzavista.reflectance(c0 * tint, (f_cc, f_cc, f_cc))


def _decode_unorm_rgb_bytes(data: bytes | None) -> np.ndarray | None:
    """Decode an UNORM/SRGB DX10 DDS payload to hardware-linear float64 RGB (H, W, 3).

    Honors D3D11 sRGB decode on DXGI 29/72/75/78/99, linear UNORM on
    28/71/74/77/80/98, and BC4 missing-channel zero fill. Fails closed on
    float, signed, truncated, or corrupt payloads.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 148:
        return None
    if bytes(data[:4]) != b"DDS " or bytes(data[84:88]) != b"DX10":
        return None
    fmt = struct.unpack_from("<I", data, 128)[0]
    if fmt not in UNORM_MASK_FORMATS:
        return None
    h, w = struct.unpack_from("<II", data, 12)
    if w <= 0 or h <= 0:
        return None
    if fmt in (28, 29):
        if len(data) < 148 + w * h * 4:
            return None
        rgb_u8 = np.frombuffer(data, np.uint8, w * h * 4, 148).reshape(h, w, 4)[:, :, :3]
    else:
        block_bytes = 8 if fmt in (71, 72, 80) else 16
        if len(data) < 148 + ((w + 3) // 4) * ((h + 3) // 4) * block_bytes:
            return None
        decoded = fh4_calipers._decode_dds_rgba(bytes(data))
        if decoded is None or decoded[0].shape[:2] != (h, w):
            return None
        rgb_u8 = decoded[0][:, :, :3]
    if fmt == 80:
        out = np.zeros((h, w, 3), dtype=np.float64)
        out[:, :, 0] = rgb_u8[:, :, 0].astype(np.float64) / 255.0
        return out
    if fmt in SRGB_MASK_FORMATS:
        return fh4_emblems._SRGB_TO_LINEAR[rgb_u8]
    return rgb_u8.astype(np.float64) / 255.0


def _unorm_map_mean(ns, field) -> tuple[float, float, float] | None:
    """Cached per-car hardware-linear area mean of an UNORM/SRGB FH4 texture."""
    if not isinstance(ns, dict) or "Texture" not in ns:
        return None
    path = getattr(field, "path", None)
    if not isinstance(path, str) or not path:
        return None
    averages = ns.setdefault("rad_surface_averages", {})
    key = path.replace("\\", "/").casefold()
    if key not in averages:
        data = fh4_calipers._load_dds_bytes(ns, path, {})
        lin = _decode_unorm_rgb_bytes(data)
        if lin is None or not lin.size:
            averages[key] = None
        else:
            mean = lin.mean(axis=(0, 1))
            averages[key] = (float(mean[0]), float(mean[1]), float(mean[2]))
    return averages[key]


def _rad_diffnorm_swatch(ns, shader, params):
    """Clean Lights/surface colour for rad_ch{1,2}_diffnorm (CBMP @0x65c, PS L108-121)."""
    if not isinstance(params, dict):
        return None
    metal = getattr(params.get(LIGHTING_IS_METAL), "value", None)
    if not isinstance(metal, bool):
        return None
    if metal:
        f0 = reflector_f0(shader, params)
        return srgb_tint_rgb(f0) if f0 is not None else None
    use_map = getattr(params.get(RAD_DIFFNORM_USE_MAP), "value", None)
    if not isinstance(use_map, bool):
        return None
    diel_f0 = _rad_rgb(params, RAD_DIFFNORM_DIELECTRIC_F0)
    if diel_f0 is None or any(c > 1.0 for c in diel_f0):
        return None
    if not use_map:
        diff = _rad_rgb(params, RAD_DIFFNORM_DIFFUSE)
        if diff is None:
            return None
        if _is_rad_dielectric_f0(diel_f0):
            return srgb_tint_rgb(diff)
        return srgb_tint_rgb(tuple(d * (1.0 - f) + f for d, f in zip(diff, diel_f0, strict=True)))
    tex_key, tiling_key, _ = RAD_DIFFNORM_MAPS[shader]
    if _rotor_tiling(params, tiling_key) is None:
        return None
    diff = _unorm_map_mean(ns, params.get(tex_key))
    if diff is None:
        return None
    return srgb_tint_rgb(tuple(d * (1.0 - f) + f for d, f in zip(diff, diel_f0, strict=True)))


# Confirmed-static FH4 spare-tire / tire-tread CarLightScenario.pc.pso
# reflectance inputs (research/fh4-paint.md):
# - sparetire (CBMP @0x5b4, PS L685/769-770/789/1695-1706/2263) &
#   sparetirech1 (CBMP @0x5fc, identical clean BRDF):
#     clean D = (0.006049, 0.006049, 0.006512), F0 = CB0[0][0].xyz (530277512).
# - tiretread (CBMP @0x5b4, PS L137-156, L887-893):
#     sidewall letters switch (1925863744) and F0-lerp switch (4132851909) both
#     False -> D = (0.001821, 0.001214, 0.002125), F0 = (0.04, 0.04, 0.04).
# - tiretread_whitewall (CBMP @0x6a4, PS L661-700/766-767/788/1695/1706):
#     D = 3130746511, F0 = 530277512.
SPARE_TIRE_SHADERS = frozenset({"sparetire", "sparetirech1", "tiretread", "tiretread_whitewall"})
SPARETIRE_DIFFUSE = (0.006049, 0.006049, 0.006512)
TIRETREAD_DIFFUSE = (0.001821, 0.001214, 0.002125)
TIRETREAD_LETTERS_SWITCH = 1925863744
TIRETREAD_F0_LERP_SWITCH = 4132851909
TIRETREAD_WHITEWALL_DIFFUSE = 3130746511

CARPAINT_SHADERS = frozenset({CARPAINT_STANDARD, "carpaint_standard_interior"})
CARPAINT_FLAKE = "carpaint_standard_flakeglossmask"
CARPAINT_LIVERYLERP = "carpaint_liverylerp"
CARPAINT_SWATCH_SHADERS = CARPAINT_SHADERS | frozenset({CARPAINT_FLAKE})
BANNER_SHADERS = frozenset({"car_windsheildbanner", "car_windsheildbanner_livery"})
CARPAINT_ALPHA_SWITCH = 3780761211  # CB0[0][16].x CH1AlphaSwitchBool
CARPAINT_DIFFUSE_TEX = 3165326196  # T8[17] diffuse/livery texture
BANNER_DIFFUSE_SWITCH = 94634471  # car_windsheildbanner(_livery) diffuse texture switch


def _spare_tire_swatch(shader, params):
    """Clean normal-incidence reflectance for sparetire/tiretread shaders."""
    if not isinstance(params, dict):
        return None
    if shader in ("sparetire", "sparetirech1"):
        f0 = _rotor_vec(params, fh4_emblems.MULTIPLIER)
        return fh4_forzavista.reflectance(SPARETIRE_DIFFUSE, f0) if f0 is not None else None
    if shader == "tiretread":
        if (
            getattr(params.get(TIRETREAD_LETTERS_SWITCH), "value", None) is not False
            or getattr(params.get(TIRETREAD_F0_LERP_SWITCH), "value", None) is not False
        ):
            return None
        return fh4_forzavista.reflectance(TIRETREAD_DIFFUSE, (0.04, 0.04, 0.04))
    if shader == "tiretread_whitewall":
        diff = _rotor_vec(params, TIRETREAD_WHITEWALL_DIFFUSE)
        f0 = _rotor_vec(params, fh4_emblems.MULTIPLIER)
        return fh4_forzavista.reflectance(diff, f0) if diff is not None and f0 is not None else None
    return None


def _valid_srgb_swatch(colour) -> tuple[int, int, int] | None:
    if (
        isinstance(colour, tuple)
        and len(colour) == 3
        and all(isinstance(c, int) and not isinstance(c, bool) and 0 <= c <= 255 for c in colour)
    ):
        return colour
    return None


# int_ch1_normdiffuseopacity / w_int_ch1_normdiffuseopacity CarLightScenario.pc.pso
# (CBMP @0x74c / @0x77c, TXMP @0x898 / @0x8f4, PS L110-127, L170-178; research/fh4-paint.md):
# - [7].x (94634471): True -> T6[17] (3165326196) RGBA at UV0*[4].xy;
#   False -> D = [0] (4111874494), opacity = T5[16].r (1770825295) at UV0*[4].zw (1334899531).
# - [7].y (2560295535 IS_METAL): True -> D = 0, F0 = [1]*[2] (2395847380 or 2475239088 * 1559741323);
#   False -> F0 = [3] (707099360).
# - [8].y / [8].z (2797540840 USE_OPACITY): False forces opacity = 1.0.
NDOP_SHADERS = frozenset({"int_ch1_normdiffuseopacity", "w_int_ch1_normdiffuseopacity"})
NDOP_METAL_BASE = 2395847380
NDOP_METAL_MULT = 1559741323
NDOP_OPACITY_TILING = 1334899531
_OPACITY_SWITCHES = (fh4_emblems.USE_OPACITY, 3417561480)

# lod1interiorCarLightScenario.pc.pso (CBMP @0x5fc, TXMP @0x614, PS L104-108; research/fh4-paint.md):
# T5[16] (2165207588 DIFFUSE): D = 0.6 * t16.rgb * (1 - t16.a),
# F0 = clamp(t16.a, 0.005, (0.549585, 0.556114, 0.554256)), R = D * (1 - F0) + F0.
LOD1_INTERIOR_SHADER = "lod1interior"
_LOD1_INTERIOR_F0_MIN = 0.005
_LOD1_INTERIOR_F0_MAX = (0.549585, 0.556114, 0.554256)


def _opacity_texel00(ns, path: str) -> int | None:
    """Cached red byte at texel (0, 0) for zero-tiled ART[OPACITY] masks."""
    if not isinstance(ns, dict) or "Texture" not in ns or not isinstance(path, str) or not path:
        return None
    cache = ns.setdefault("opacity_t00", {})
    key = path.replace("\\", "/").casefold()
    if key not in cache:
        data = fh4_calipers._load_dds_bytes(ns, path, {})
        decoded = fh4_calipers._decode_dds_rgba(data) if data is not None else None
        cache[key] = int(decoded[0][0, 0, 0]) if decoded is not None and decoded[0].size else None
    return cache[key]


def art_opacity_state(mat, sheets=None) -> str:
    """Classify an ART[OPACITY] material as 'cutout', 'opaque', or 'transparent'.

    Honors USE_OPACITY=False (PS forces opacity=1.0 -> 'opaque') and, when
    USE_DIFFUSE_NORM (94634471) is not True (PS L112-118 skips T5[16] when True),
    OPACITY_TILING=(0, 0) (all UVs sample texel (0, 0): >=128 -> 'opaque',
    <128 -> 'transparent').
    """
    params = getattr(getattr(mat, "params", None), "parameters", None)
    if not isinstance(params, dict):
        return "cutout"
    if any(getattr(params.get(sw), "value", None) is False for sw in _OPACITY_SWITCHES):
        return "opaque"
    if getattr(params.get(RAD_DIFFNORM_USE_MAP), "value", None) is not True and valid_tiling_vec(
        params, NDOP_OPACITY_TILING
    ) == (0.0, 0.0):
        path = getattr(params.get(OPACITY), "path", None)
        ns = getattr(sheets, "ns", None) if sheets is not None else None
        t00 = _opacity_texel00(ns, path) if isinstance(path, str) and path else None
        if t00 is None:
            return "opaque"
        return "opaque" if t00 >= 128 else "transparent"
    return "cutout"


# Physical conductor vs dielectric bounds confirmed across all 759 FH4 player cars
# (research/fh4-forzavista.md, research/fh4-paint.md):
# - Pure bare metals have D == 0 (metal/CLC/NDOP shaders) or Forza's 0.0048 black
#   diffuse floor (<= 0.02) on dielectric-capable shaders.
# - Physical PBR bare conductors (Fe 0.56, Cr 0.55, Ti 0.54, Ni 0.66, Al 0.91, Ag 0.97)
#   satisfy min(F0) >= 0.50 (above all dielectrics F0 <= 0.08 and dark gunmetals).
# - DSF GLOBAL_LOD_Chrome / GLOBAL_Chassis_Chrome is achromatic (SSIC grey ramp), so
#   restrict to neutral conductors ((max - min) / max <= 0.10) to keep brass/copper/gold colored.
_PURE_METAL_DIFFUSE_MAX = 0.02
_PURE_METAL_F0_MIN = 0.50
_PURE_METAL_CHROMA_MAX = 0.10


def _vec3_value(fields: dict, key: int) -> tuple[float, float, float] | None:
    val = getattr(fields.get(key), "value", None)
    if val is None or isinstance(val, (str, bytes)) or len(val) < 3:
        return None
    nums = [_finite_nonbool(val[i]) for i in range(3)]
    if any(n is None for n in nums):
        return None
    return nums[0], nums[1], nums[2]


def _vec3_product(fields: dict, a: int, b: int) -> tuple[float, float, float] | None:
    va, vb = _vec3_value(fields, a), _vec3_value(fields, b)
    return (va[0] * vb[0], va[1] * vb[1], va[2] * vb[2]) if va and vb else None


def _metal_prog_f0(ns, shader: str, fields: dict) -> tuple[float, float, float] | None:
    ch1 = shader in ("int_m_ch1normglossalphaemissive", "m_ch1normglossalphaemissive")
    colour = _vec3_value(fields, fh4_emblems.COLOUR)
    multiplier = _vec3_value(fields, fh4_emblems.MULTIPLIER)
    if getattr(fields.get(fh4_emblems.DIFFUSE_MAP if ch1 else fh4_emblems.CH2_DIFFUSE), "value", None) is True:
        avg = fh4_forzavista._map_average(ns, fields.get(METAL_TINT_MAP))
        colour = (float(avg[0]), float(avg[1]), float(avg[2])) if avg is not None and len(avg) >= 3 else None
    if colour is None or multiplier is None:
        return None
    f0_arr = np.multiply(colour, multiplier)
    if getattr(fields.get(fh4_emblems.LERP if ch1 else fh4_emblems.CH2_LERP), "value", None) is True:
        low = _vec3_value(fields, fh4_emblems.FIRST)
        if low is None:
            return None
        if not np.array_equal(low, f0_arr):
            weight = fh4_forzavista._map_average(ns, fields.get(fh4_emblems.GLOSS), mask=True)
            if weight is None:
                return None
            f0_arr = np.asarray(low) + weight * (f0_arr - np.asarray(low))
    return float(f0_arr[0]), float(f0_arr[1]), float(f0_arr[2])


def _clc_metal_diffuse_f0(
    ns, shader: str, fields: dict
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    # Clean clearcoat-metal branches (CLC_METAL_SHADERS and
    # fh4_calipers.py clc_metalch2normalch1mask PS 148-211, 800-829, 1847-1858).
    if shader == "clc_metalch2normalch1mask":
        dv = _vec3_value(fields, 1940513503)
        spec = _vec3_product(fields, LIGHTING_METAL_F0, 2221386404)
        wf = _finite_nonbool(getattr(fields.get(2263846833), "value", None))
        if dv is None or spec is None or wf is None or not (0.0 <= wf <= 1.0):
            return None
        om = 1.0 - wf
        return (om * dv[0], om * dv[1], om * dv[2]), (wf * spec[0], wf * spec[1], wf * spec[2])
    if (
        shader == "int_clc_metalch2normalch1mask"
        and getattr(fields.get(fh4_emblems.EMISSION), "value", None) is not False
    ):
        return None
    if getattr(fields.get(CLC_NORMAL_ALPHA_F0), "value", None) is not False:
        return None
    c0 = _vec3_value(fields, LIGHTING_METAL_F0)
    if (
        shader == "int_clc_metalch2normalch1mask"
        and getattr(fields.get(INT_CLC_TINT_MAP_SWITCH), "value", None) is True
    ):
        avg = fh4_forzavista._map_average(ns, fields.get(INT_CLC_TINT_MAP))
        tint = (float(avg[0]), float(avg[1]), float(avg[2])) if avg is not None and len(avg) >= 3 else None
    else:
        tint = _vec3_value(fields, CLC_SPECULAR_TINT)
    return ((0.0, 0.0, 0.0), (c0[0] * tint[0], c0[1] * tint[1], c0[2] * tint[2])) if c0 and tint else None


def _ndop_diffuse_f0(shader: str, fields: dict) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    # (w_)int_ch1_normdiffuseopacity CarLightScenario.pc.pso PS L122-127
    # (research/fh4-paint.md): IS_METAL=True sets D=0 and F0=[1]*[2].
    if getattr(fields.get(LIGHTING_IS_METAL), "value", None) is not True:
        return None
    base_key = LIGHTING_METAL_F0 if shader == "w_int_ch1_normdiffuseopacity" else NDOP_METAL_BASE
    f0 = _vec3_product(fields, base_key, NDOP_METAL_MULT)
    return ((0.0, 0.0, 0.0), f0) if f0 else None


def _pure_metal_diffuse_f0(ns, mat) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """Decode linear `(diffuse, F0)` for FH4 shaders with statically verified PBR inputs."""
    params = getattr(mat, "params", None)
    shader = getattr(params, "shader_name", None)
    fields = getattr(params, "parameters", None)
    if not shader or not isinstance(fields, dict):
        return None
    if shader in fh4_forzavista._INTERIOR:
        d_key, f_key, scale = fh4_forzavista._INTERIOR[shader]
        dv = _vec3_value(fields, d_key)
        f0 = _vec3_product(fields, f_key, scale) if scale else _vec3_value(fields, f_key)
        return (dv, f0) if dv and f0 else None
    if shader == "ch2diffnormglossalphaemissive":
        dv, f0 = _vec3_value(fields, 4015836681), _vec3_product(fields, fh4_emblems.COLOUR, fh4_emblems.MULTIPLIER)
        return (dv, f0) if dv and f0 else None
    if shader == "ext_simplemetal":
        f0 = _vec3_product(fields, fh4_emblems.COLOUR, LIGHTING_METAL_F0)
        return ((0.0, 0.0, 0.0), f0) if f0 else None
    if shader in fh4_forzavista._METALS or shader == "m_ch1normglossalphaemissive":
        f0 = _metal_prog_f0(ns, shader, fields)
        return ((0.0, 0.0, 0.0), f0) if f0 else None
    if shader in ("clc_ch2norm_ch1knockoutmask", "int_clc_metalch2normalch1mask", "clc_metalch2normalch1mask"):
        return _clc_metal_diffuse_f0(ns, shader, fields)
    if shader in NDOP_SHADERS:
        return _ndop_diffuse_f0(shader, fields)
    return None


def is_pure_metal_chrome(ns, mat) -> bool:
    """True when `mat` is a neutral high-reflectance bare conductor that should draw on
    DSF's shared chrome (`GLOBAL_LOD_Chrome` / `GLOBAL_Chassis_Chrome`) instead of baking
    its specular `F0` as bright chalk-white on the flat diffuse palette."""
    if getattr(mat, "primary_paint", False) or getattr(mat, "mfr_solid_override", False):
        return False
    res = _pure_metal_diffuse_f0(ns, mat)
    if res is None:
        return False
    diffuse, f0 = res
    if not all(math.isfinite(x) for x in (*diffuse, *f0)):
        return False
    if min(diffuse) < 0.0 or max(diffuse) > _PURE_METAL_DIFFUSE_MAX:
        return False
    lo_f0, hi_f0 = min(f0), max(f0)
    if lo_f0 < _PURE_METAL_F0_MIN or hi_f0 <= 0.0:
        return False
    return (hi_f0 - lo_f0) <= _PURE_METAL_CHROMA_MAX * hi_f0


def _ndop_swatch(ns, shader, params):
    """Exact CarLightScenario reflectance for (w_)int_ch1_normdiffuseopacity."""
    if not isinstance(params, dict):
        return None
    is_metal = getattr(params.get(LIGHTING_IS_METAL), "value", None)
    if not isinstance(is_metal, bool):
        return None
    if is_metal:
        base_key = LIGHTING_METAL_F0 if shader == "w_int_ch1_normdiffuseopacity" else NDOP_METAL_BASE
        base = _rad_rgb(params, base_key)
        mult = _rad_rgb(params, NDOP_METAL_MULT)
        if base is None or mult is None:
            return None
        return fh4_forzavista.reflectance((0.0, 0.0, 0.0), tuple(a * b for a, b in zip(base, mult, strict=True)))
    use_diff = getattr(params.get(RAD_DIFFNORM_USE_MAP), "value", None)
    diel_f0 = _rad_rgb(params, RAD_DIFFNORM_DIELECTRIC_F0)
    if not isinstance(use_diff, bool) or diel_f0 is None or any(c > 1.0 for c in diel_f0):
        return None
    diff = _metal_map_mean(ns, params.get(CARPAINT_DIFFUSE_TEX)) if use_diff else _rad_rgb(params, RAD_DIFFNORM_DIFFUSE)
    if diff is None:
        return None
    return fh4_forzavista.reflectance(diff, diel_f0)


def _decode_unorm_rgba_bytes(data: bytes | None) -> tuple[np.ndarray, np.ndarray] | None:
    """Decode an UNORM/SRGB DX10 DDS to hardware-linear (rgb_f64, alpha_f64)."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 148:
        return None
    if bytes(data[:4]) != b"DDS " or bytes(data[84:88]) != b"DX10":
        return None
    fmt = struct.unpack_from("<I", data, 128)[0]
    if fmt not in UNORM_MASK_FORMATS:
        return None
    h, w = struct.unpack_from("<II", data, 12)
    if w <= 0 or h <= 0:
        return None
    if fmt in (28, 29):
        if len(data) < 148 + w * h * 4:
            return None
        rgba_u8 = np.frombuffer(data, np.uint8, w * h * 4, 148).reshape(h, w, 4)
    else:
        block_bytes = 8 if fmt in (71, 72, 80) else 16
        if len(data) < 148 + ((w + 3) // 4) * ((h + 3) // 4) * block_bytes:
            return None
        decoded = fh4_calipers._decode_dds_rgba(bytes(data))
        if decoded is None or decoded[0].shape[:2] != (h, w):
            return None
        rgba_u8 = decoded[0]
    if fmt == 80:
        rgb_lin = np.zeros((h, w, 3), dtype=np.float64)
        rgb_lin[:, :, 0] = rgba_u8[:, :, 0].astype(np.float64) / 255.0
        return rgb_lin, np.ones((h, w), dtype=np.float64)
    alpha_lin = rgba_u8[:, :, 3].astype(np.float64) / 255.0
    if fmt in SRGB_MASK_FORMATS:
        return fh4_emblems._SRGB_TO_LINEAR[rgba_u8[:, :, :3]], alpha_lin
    return rgba_u8[:, :, :3].astype(np.float64) / 255.0, alpha_lin


def _lod1_interior_swatch(ns, params):
    """Exact CarLightScenario reflectance for lod1interior from T5[16] (PS L104-108)."""
    if not isinstance(ns, dict) or "Texture" not in ns or not isinstance(params, dict):
        return None
    path = getattr(params.get(DIFFUSE), "path", None)
    if not isinstance(path, str) or not path:
        return None
    averages = ns.setdefault("lod1_interior_averages", {})
    key = path.replace("\\", "/").casefold()
    if key not in averages:
        data = fh4_calipers._load_dds_bytes(ns, path, {})
        decoded = _decode_unorm_rgba_bytes(data)
        if decoded is None or not decoded[0].size:
            averages[key] = None
        else:
            rgb_lin, alpha_lin = decoded
            a = alpha_lin[:, :, None]
            d = 0.6 * rgb_lin * (1.0 - a)
            f0 = np.clip(a, _LOD1_INTERIOR_F0_MIN, _LOD1_INTERIOR_F0_MAX)
            mean = (d * (1.0 - f0) + f0).mean(axis=(0, 1))
            averages[key] = srgb_tint_rgb((float(mean[0]), float(mean[1]), float(mean[2])))
    return averages[key]


def _derived_swatch(ns, mat, shader, params):
    """Confirmed-static per-shader reflectance decoders; returns (handled, rgb)."""
    if shader in NDOP_SHADERS:
        return True, _ndop_swatch(ns, shader, params)
    if shader == LOD1_INTERIOR_SHADER:
        return True, _lod1_interior_swatch(ns, params)
    if shader in SPARE_TIRE_SHADERS:
        return True, _spare_tire_swatch(shader, params)
    if shader in RAD_DIFFNORM_TINTS:
        return True, _rad_diffnorm_swatch(ns, shader, params)
    if shader in METAL_CH1_SHADERS:
        if (rgb := _ch1_metal_swatch(ns, shader, params)) is not None:
            return True, rgb
        if getattr(params.get(fh4_emblems.EMISSION), "value", None) is False:
            return True, None
        return False, None
    if shader == METAL_CH2_LERP:
        return True, _ch2_lerp_swatch(ns, params)
    if shader in ROTOR_SHADERS:
        return True, rotor_swatch(ns, mat)
    if shader in CH2_NORM_DIFFUSE_SHADERS:
        return True, _ch2_norm_diffuse_swatch(ns, params)
    if shader in FABRIC_DIFFUSE_SHADERS:
        return True, _fabric_diffuse_swatch(ns, shader, params)
    if shader in CLC_METAL_SHADERS:
        return True, _clc_metal_swatch(ns, shader, params)
    return False, None


def _t17_visible_mean(ns, path: str | None, *, cutout: bool) -> tuple[int, int, int] | None:
    """Cached visible-texel linear mean of a non-placeholder t17 texture for swatch fallback."""
    if not isinstance(ns, dict) or "Texture" not in ns or fh4_paint.is_placeholder_t17(path):
        return None
    averages = ns.setdefault("carpaint_t17_averages", {})
    key = path.replace("\\", "/").casefold(), cutout
    if key not in averages:
        data = fh4_calipers._load_dds_bytes(ns, path, {})
        decoded = fh4_calipers._decode_dds_rgba(data) if data is not None else None
        if decoded is None or not decoded[0].size:
            averages[key] = None
        else:
            rgba, fmt = decoded
            lin = fh4_calipers._to_linear_rgb(rgba[:, :, :3], fmt)
            if cutout:
                mask = rgba[:, :, 3] >= 128
                pts = lin[mask] if mask.any() else lin.reshape(-1, 3)
            else:
                pts = lin.reshape(-1, 3)
            mean = pts.mean(axis=0)
            averages[key] = tuple(round(paint.linear_to_srgb(min(max(float(c), 0.0), 1.0)) * 255) for c in mean)
    return averages[key]


def _carpaint_param_rgb(params, key, fallback_hash) -> tuple[int, int, int] | None:
    field = params.get(key) if key is not None else None
    if field is None and key != fallback_hash:
        field = params.get(fallback_hash)
    col = _banner_base_rgb(field)
    return tuple(round(paint.linear_to_srgb(min(max(x, 0.0), 1.0)) * 255) for x in col) if col is not None else None


def _mat_t17_path(mat, params) -> str | None:
    override = getattr(mat, "mfr_livery_t17", None)
    if isinstance(override, str) and override:
        return override
    path = getattr(params.get(CARPAINT_DIFFUSE_TEX), "path", None) if isinstance(params, dict) else None
    return path if isinstance(path, str) else None


def _carpaint_liverylerp_swatch(ns, mat, params, keys) -> tuple[bool, tuple[int, int, int] | None]:
    """Decode carpaint_liverylerp fallback swatch without ever picking neon-green PaintColorGroup."""
    if not isinstance(params, dict):
        return True, _valid_srgb_swatch(getattr(mat, "mfr_paint", None))
    diff_sw = getattr(keys, "CH1DiffuseTextureSwitchBool", CARPAINT_DIFFUSE_TEX_SWITCH)
    diff_field = params.get(diff_sw)
    if diff_field is None and diff_sw != CARPAINT_DIFFUSE_TEX_SWITCH:
        diff_field = params.get(CARPAINT_DIFFUSE_TEX_SWITCH)
    if getattr(diff_field, "value", None) is True:
        t17_path = _mat_t17_path(mat, params)
        cutout = getattr(params.get(CARPAINT_ALPHA_SWITCH), "value", None) is True
        if (rgb := _t17_visible_mean(ns, t17_path, cutout=cutout)) is not None:
            return True, rgb
    paint_key = getattr(keys, "PaintColorColorParam", CARPAINT_BASE_COLOUR)
    if (rgb := _carpaint_param_rgb(params, paint_key, CARPAINT_BASE_COLOUR)) is not None:
        return True, rgb
    return True, _valid_srgb_swatch(getattr(mat, "mfr_paint", None))


def _carpaint_textured_fallback(ns, mat, params, keys, mfr_rgb) -> tuple[int, int, int] | None:
    """Resolve fallback swatch for ch1d=True carpaint without ever reading disabled UniqueBase."""
    t17_path = _mat_t17_path(mat, params)
    cutout = getattr(params.get(CARPAINT_ALPHA_SWITCH), "value", None) is True
    if (rgb := _t17_visible_mean(ns, t17_path, cutout=cutout)) is not None:
        return rgb
    if mfr_rgb is not None:
        return mfr_rgb
    group_sw = getattr(keys, "ColorGroupSwitchBool", None)
    group_on = getattr(params.get(group_sw), "value", None) if group_sw is not None else None
    if group_on is True:
        rgb = _carpaint_param_rgb(params, getattr(keys, "PaintColorGroupColorParam", None), CARPAINT_GROUP_COLOUR)
        if rgb is not None:
            return rgb
    return _carpaint_param_rgb(params, getattr(keys, "PaintColorColorParam", None), CARPAINT_BASE_COLOUR)


def _carpaint_solid_param(params, keys) -> tuple[int, int, int] | None:
    group_sw = getattr(keys, "ColorGroupSwitchBool", None)
    group_on = getattr(params.get(group_sw), "value", None) if group_sw is not None else None
    key = (
        getattr(keys, "PaintColorGroupColorParam", None)
        if group_on is True
        else getattr(keys, "PaintColorColorParam", None)
        if group_on is False
        else None
    )
    if key is not None and (col := _banner_base_rgb(params.get(key))) is not None:
        return tuple(round(paint.linear_to_srgb(min(max(x, 0.0), 1.0)) * 255) for x in col)
    return None


def _effective_swatch_params(mat):
    """Return (shader_name, parameters) from mfr_livery_ref when attached, else mat.params."""
    if getattr(mat, "mfr_livery_ref", None) is not None:
        eff_shader, eff_params = fh4_paint.effective_livery_params(mat)
        if eff_shader is not None and eff_params is not None:
            return eff_shader, eff_params
    return mat.params.shader_name, mat.params.parameters


def _carpaint_swatch(ns, mat, shader, params, keys) -> tuple[bool, tuple[int, int, int] | None]:
    """Decode carpaint_standard(_interior/_flakeglossmask)/liverylerp without disabled UniqueBase red."""
    if shader == CARPAINT_LIVERYLERP:
        return _carpaint_liverylerp_swatch(ns, mat, params, keys)
    if shader in BANNER_SHADERS:
        if isinstance(params, dict) and getattr(params.get(BANNER_DIFFUSE_SWITCH), "value", None) is True:
            t17_path = getattr(params.get(CARPAINT_DIFFUSE_TEX), "path", None)
            cutout = getattr(params.get(CARPAINT_ALPHA_SWITCH), "value", None) is True
            if (rgb := _t17_visible_mean(ns, t17_path, cutout=cutout)) is not None:
                return True, rgb
        return False, None
    if shader not in CARPAINT_SWATCH_SHADERS:
        return False, None
    mfr_rgb = _valid_srgb_swatch(getattr(mat, "mfr_paint", None))
    if getattr(mat, "mfr_solid_override", False) is True and mfr_rgb is not None:
        return True, mfr_rgb
    uniq_sw = getattr(keys, "UniqueBaseColorSwitchBool", None) if keys is not None else None
    diff_sw = getattr(keys, "CH1DiffuseTextureSwitchBool", None) if keys is not None else None
    if not isinstance(params, dict) or uniq_sw is None or diff_sw is None:
        return (True, mfr_rgb) if mfr_rgb is not None else (False, None)
    # carpaint_standard / _interior / _flakeglossmask (CBMP @0x674 / @0x74c, PS L117-168):
    # when UniqueBaseColorSwitchBool is False, UniqueBaseColorColorParam is never read.
    uniq_on = getattr(params.get(uniq_sw), "value", None)
    diff_on = getattr(params.get(diff_sw), "value", None)
    if uniq_on is not False:
        return (True, mfr_rgb) if (mfr_rgb is not None and diff_on is False) else (False, None)
    if diff_on is True:
        return True, _carpaint_textured_fallback(ns, mat, params, keys, mfr_rgb)
    if mfr_rgb is not None:
        return True, mfr_rgb
    return True, (_carpaint_solid_param(params, keys) if diff_on is False else None)


def swatch(ns, mat, *, texture_fallback=False, lamp=False):
    if getattr(mat, "wheel_carpaint", False):
        wp = getattr(mat, "wheel_paint_pbr", None)
        if not isinstance(wp, WheelPaint):
            wp = decode_carpaint_wheel(ns, mat)
        if wp is None:
            return None
        return tuple(round(paint.linear_to_srgb(x) * 255) for x in wp.base_reflectance)
    if (colour := getattr(mat, "wheel_paint", None)) is not None:
        return tuple(round(paint.linear_to_srgb(x) * 255) for x in colour[:3])
    shader, params = _effective_swatch_params(mat)
    # This reflection-only program has no diffuse term (fh4-glass.md).
    # Cockpit trim samples the sheet, including the black_glass technique.
    if shader == "car_limotintglass":
        return (0, 0, 0)
    if lamp and shader in METAL_EMISSIVE_SHADERS:
        f0 = reflector_f0(shader, params)
        return srgb_tint_rgb(f0) if f0 is not None else None
    if (rgb := fh4_forzavista.surface_swatch(ns, mat)) is not None:
        return rgb
    handled, rgb = _derived_swatch(ns, mat, shader, params)
    if handled:
        return rgb
    if (
        shader not in METAL_EMISSIVE_SHADERS
        and (f0 := reflector_f0(shader, params, texture_fallback=texture_fallback)) is not None
    ):
        return tuple(round(paint.linear_to_srgb(x) * 255) for x in f0[:3])
    keys = ns.get("ShaderParameterName") if isinstance(ns, dict) else None
    handled, rgb = _carpaint_swatch(ns, mat, shader, params, keys)
    if handled:
        return rgb
    if keys is None:
        return None
    # Named diffuse constants from the reference reader, then the glass tint.
    skip_emission = (
        shader in METAL_EMISSION_GATED_SHADERS and getattr(params.get(fh4_emblems.EMISSION), "value", None) is False
    )
    for k in (
        keys.DiffuseColorAColorParam,
        keys.ColorColorParam,
        keys.ColorGroupColorParam,
        keys.DiffuseColorGroupColorParam,
        keys.DiffuseColorColorParam,
        keys.UniqueBaseColorColorParam,
        keys.PaintColorGroupColorParam,
        keys.PaintColorColorParam,
        GLASS_TINT,
        METAL_EMISSION_COLOUR,  # RX-7 turn_signal and wheel_emblem RGBA
    ):
        if k == METAL_EMISSION_COLOUR and skip_emission:
            continue
        if k in params:
            return tuple(round(paint.linear_to_srgb(x) * 255) for x in params[k].value[:3])
    return None


# FH4 RX-7 int_gauges / int_symbols diffuse and int_ch1_normdiffuseopacity mask hashes.
# Sheet layout is internal. Leave the bottom 256 rows for solid swatches.
DIFFUSE = 2165207588
OPACITY = 1770825295
SIZE = 2048
ART = {
    "gayge_001": (DIFFUSE, 0, 0, 2048, 1024),
    "symbols": (DIFFUSE, 0, 1024, 768, 768),
    "symbols_embossed": (OPACITY, 768, 1024, 512, 512),
    "leather_embossedch1_001": (OPACITY, 768, 1536, 512, 128),
    "int_symbolscustom_001": (OPACITY, 1280, 1024, 256, 256),
    "rivet_003": (OPACITY, 1280, 1280, 256, 256),
    "heater_mask": (OPACITY, 1536, 1024, 512, 512),
}


def gauge_art(mat, sheets=None):
    if sheets is not None:
        printed = getattr(sheets, "printed_gauges", None)
        if isinstance(printed, dict) and id(mat) in printed:
            return True
    texture = mat.params.parameters.get(DIFFUSE)
    return texture is not None and "gauges_diff" in texture.path.lower()


def symbol_art(mat, sheets=None):
    # int_symbols [6].x can replace RGB, but t16.a always supplies coverage.
    # int_ch1diffusemap [3].z selects coverage for cutouts (opaque for bays).
    shader = mat.params.shader_name
    if shader not in ("int_symbols", "int_ch1diffusemap") or mat.name.lower().partition("|")[0] == "gayge_001":
        return False
    if shader == "int_ch1diffusemap" and getattr(mat.params.parameters.get(2797540840), "value", None) is not True:
        return False
    if sheets is not None:
        return id(mat) in sheets.surfaces
    key = DIFFUSE if shader == "int_symbols" else 82358208
    return bool(getattr(mat.params.parameters.get(key), "path", None))


EXTERIOR = 0x01
COCKPIT = 0x02
LOD0 = 0x02


# int_ch1_windshieldlivery_001 CBMP bytes 0, 36, 48 and 52, TXMP t16/t17.
# See research/fh4-glass.md, "Interior windscreen liveries".
WINDSCREEN_LIVERY = "int_ch1_windshieldlivery_001"
INTERIOR_BANNER = "interior_banner.fh4"
BANNER_BASE = 2561877057
BANNER_OPACITY = 65870207
BANNER_USE_MASK = 3073366582
BANNER_FORCE_COVERAGE = 1395131121
BANNER_MASK = 3809937978
BANNER_DIFFUSE = 4238628311


def _banner_base_rgb(field) -> tuple[float, float, float] | None:
    """Validate linear base RGB (CB0[0][0].xyz) as 3- or 4-component non-negative finite floats."""
    val = getattr(field, "value", None)
    if isinstance(val, np.ndarray):
        if val.ndim != 1 or len(val) not in (3, 4) or val.dtype == np.bool_:
            return None
        items = val[:3].tolist()
    elif isinstance(val, (tuple, list)) and len(val) in (3, 4):
        items = val[:3]
    else:
        return None
    nums = [_finite_nonbool(x) for x in items]
    if any(x is None or x < 0.0 for x in nums):
        return None
    return nums[0], nums[1], nums[2]


def opaque_banner(mat) -> bool:
    """Only the forced-coverage branch with unit opacity guarantees opacity at every mip."""
    fields = mat.params.parameters
    return (
        getattr(mat, "banner_flags", None) == 0
        and getattr(fields.get(BANNER_FORCE_COVERAGE), "value", None) is True
        and getattr(fields.get(BANNER_OPACITY), "value", None) == 1
        and getattr(fields.get(BANNER_USE_MASK), "value", None) is False
        and getattr(fields.get(BANNER_BASE), "value", None) is not None
        and bool(getattr(fields.get(BANNER_DIFFUSE), "path", None))
    )


def blended_banner(mat) -> bool:
    """Zero-flag int_ch1_windshieldlivery_001 draws routed to kind-1 FORZA_Trim_LOD1 (#937)."""
    if getattr(getattr(mat, "params", None), "shader_name", None) != WINDSCREEN_LIVERY:
        return False
    if getattr(mat, "banner_flags", None) != 0 or opaque_banner(mat):
        return False
    fields = getattr(mat.params, "parameters", None)
    if not isinstance(fields, dict):
        return False
    use_mask = getattr(fields.get(BANNER_USE_MASK), "value", None)
    force_cov = getattr(fields.get(BANNER_FORCE_COVERAGE), "value", None)
    opacity = _finite_nonbool(getattr(fields.get(BANNER_OPACITY), "value", None))
    diff_path = getattr(fields.get(BANNER_DIFFUSE), "path", None)
    if (
        not isinstance(use_mask, bool)
        or not isinstance(force_cov, bool)
        or opacity is None
        or not (0.0 < opacity <= 1.0)
        or not isinstance(diff_path, str)
        or not diff_path
    ):
        return False
    if use_mask:
        mask_path = getattr(fields.get(BANNER_MASK), "path", None)
        if not isinstance(mask_path, str) or not mask_path:
            return False
    return not (force_cov and _banner_base_rgb(fields.get(BANNER_BASE)) is None)
