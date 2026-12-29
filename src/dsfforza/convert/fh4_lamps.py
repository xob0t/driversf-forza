"""FH4 stock lamp controller bindings. See research/fh4-emitters.md."""

import math
import re
import struct

# CBMP hashes for the indices into the CarLightScenario shader's packed
# light-controller array. The emissive family branches on a separate flag.
LIGHT_OFFSET = 423718142
LIGHT_MASK_ENABLED = 145932671  # normlite PS sets its indexed contribution to zero without the mask
EMISSIVE_OFFSET = 1227912096
# Alternate MTPR hash sharing the exact 16-byte CBMP GUID of EMISSIVE_OFFSET on
# 3,378 exterior draws across the 759 FH4 player scenes (research/fh4-emitters.md,
# #926 PR 2). Retains 20/21 turn controllers when EMISSIVE_OFFSET is set to 70.
EMISSIVE_OFFSET_ALT = 2019041490
# gls_ch1normmaskglossch2norm (CBMP 0x764) and lighting_gls_2ch2maps_ch1lerp
# (CBMP 0x794): CB0[0][12].x indexes CB3[4] when EMISSIVE_ENABLED is True,
# and CB0[0][2..3].rgb are lerped by T_mask.r (3686404753).
PATTERN_EMISSIVE_OFFSET = 3970273188
PATTERN_EMISSION_COLOURS = (3519705867, 1210586378)
EMISSIVE_ENABLED = 200487307
# glm_ch1_illuminatingglass* and gls_ch1glossopacityemissive(_lego) CBMP.
# See research/fh4-emitters.md.
GLASS_EMISSION_RGB_MAP = 4285001346  # [11].w / [12].y / [10].w
GLASS_EMISSION_COLOUR = 2614023278  # [1].rgb
EMISSION_GAIN = 1866843633  # also the sole int_m_ch2normglossalphaemissive gain, [6].z
GLASS_EMISSION_GAINS = (EMISSION_GAIN, 325377669)  # [8].w,[9].x or [8].z,[8].w
LIGHTING = {
    "lighting_ch1normlite_ch1mask",
    "lighting_ch1normlite_ch1mask_ch1opacity",
    "lighting_ch1normlite_ch1mask_wrad",
    "lighting_ch1simple",
    "lighting_ch1simple_wrad",
    "lighting_ch2normlite_ch1mask",
    "lighting_ch2normlite_ch1mask_wrad",
    "lighting_nomaps",
}
INT_CH2 = "int_m_ch2normglossalphaemissive"
EMISSIVE = {
    "lighting_ch1normlitertint",
    "lbk_ch1normal_ch1illumination",
    "lbk_ch1normal_ch3illumination",
    "int_m_ch1normglossalphaemissive",
    INT_CH2,
    "m_ch1normglossalphaemissive",
    "m_ch2normglossalphaemissive",
}
ILLUMINATING_GLASS = frozenset(
    {
        "glm_ch1_illuminatingglass",
        "glm_ch1_illuminatingglass_ch1mask",
        "glm_ch2_illuminatingglass_ch1mask",
    }
)
# Emissive glass shaders whose CarLightScenario.pc.pso gates emission by
# EMISSIVE_ENABLED, both GLASS_EMISSION_GAINS, and (when RGB_MAP is False)
# GLASS_EMISSION_COLOUR.
GLASS_EMISSIVE_SHADERS = ILLUMINATING_GLASS | frozenset(
    {
        "gls_ch1glossopacityemissive",
        "gls_ch1glossopacityemissive_lego",
    }
)
# B2 two-tint pattern glass shaders (CarLightScenario.pc.pso, #1243 PR 2):
# emission gated by EMISSIVE_ENABLED, GLASS_EMISSION_GAINS, PATTERN_EMISSION_COLOURS,
# and controller index PATTERN_EMISSIVE_OFFSET (3970273188).
PATTERN_GLASS_SHADERS = frozenset(
    {
        "gls_ch1normmaskglossch2norm",
        "lighting_gls_2ch2maps_ch1lerp",
    }
)
# B3 lit glass shaders (CarLightScenario.pc.pso, #1243 PR 2): unconditional
# indexed emission on EMISSIVE_OFFSET (1227912096) with GLASS_EMISSION_GAINS,
# T11[21]/T12[22] (1156339763), and GLASS_EMISSION_RGB_MAP / GLASS_EMISSION_COLOUR.
LIT_GLASS_SHADERS = frozenset(
    {
        "lighting_gls_ch2norm_ch1patternmask",
        "lighting_gls_ch1diffuse_ch2norm",
        "lighting_gls_ch1diffuse_ch1norm",
        "gls_litch2bump_ch1masktint",
    }
)

# Controller outputs in cars/_library/DefaultLightControllers.xml and the
# 64-entry enum table in ForzaHorizon4.exe (VA 0x145501640; index 70 is
# Offset_Null). DSF decides when to switch each lamp. Its running and brake
# combination is taillight2S. High-beam outputs 17 and 71 respond to both
# Headlight and Highbeam, while 37 (Offset_HighBeamSepAmount) responds to
# Highbeam alone and maps to oldhead because DSF has one headlamp state;
# FogLightAmount (18) and FogLightRearAmount (48) share the same Fog input.
FRONT = {
    13: "oldhead",
    15: "drlwhite",
    17: "oldhead",
    18: "fogwhite",
    37: "oldhead",
    38: "drlwhite",
    71: "oldhead",
}
REAR = {
    0: "tail_light",
    1: "reverse_light",
    15: "drlred",
    18: "fogred",
    32: "taillightst",
    48: "fogred",
    69: "taillight2S",
}
# Material slots can name the bulb, side or finish after the function.
# Reject the complete off variant even if another token names the turn.
TURN = re.compile(
    r"^(?!.*[_+]off(?:[_ )+]|$))(?:.*[_ (+])?"
    r"(?:(?:left|right|[lr]|head|bulb)?turn(?:signal(?:bulb)?|light[lr]?|bulb|left|right|[lr]|\d+)?"
    r"|glsturnsignal(?:bulb)?"
    r"|indi(?:cator[slr]?)?"
    r"|(?:left|right|side|glass)?signal[lr]?)"
    r"(?=[_ )+]|$)"
)
SIDED = re.compile(r"(?:headlight|taillight|foglight)([lr])(?:bulbs?\d*)?")
COVER_SIDED = re.compile(r"(?:glass|lens)([lr])[htf]l$")
# Non-light exterior attachments that carry dedicated turn or reverse housings.
EXTERIOR_TURN_KINDS = frozenset({"bumperf", "bumperr", "fenders", "doors", "platform", "hood"})
EXTERIOR_REVERSE_KINDS = frozenset({"bumperr", "platform"})
EXTERIOR_SIDE = re.compile(
    r"(?:(?:bumperf|bumperr|fenders|body|hood|wingmirror)?sidemarker(?:custom|bulbs?)?|wingmirror)([lr])(?:bulbs?\d*)?$"
)
EXTERIOR_TURNS = {
    (21, "l"): "indicator_left",
    (20, "r"): "indicator_right",
    (67, "l"): "slinlorange",
    (68, "r"): "slinrorange",
}
GLASS_TURN_SHADERS = frozenset({"glm_ch1_illuminatingglass", "glm_ch1_illuminatingglass_ch1mask"})
GLASS_TURN_PARTS = {
    ("secondarylights", "glassltl", 21): "indicator_left",
    ("secondarylights", "glassrtl", 20): "indicator_right",
    ("platform", "glassbodysidemarkerl", 21): "indicator_left",
    ("platform", "glassbodysidemarkerr", 20): "indicator_right",
    ("fenders", "glassbumperfsidemarkerl", 21): "indicator_left",
    ("fenders", "glassbumperfsidemarkerr", 20): "indicator_right",
}


def bind(ns):
    """Keep the four-byte integer payload skipped by the pinned reader."""
    parameter = ns["ShaderParameter"]
    original = parameter.deserialize

    def deserialize(self, stream):
        original(self, stream)
        if self.type == 4 and self.hash in (
            LIGHT_OFFSET,
            EMISSIVE_OFFSET,
            EMISSIVE_OFFSET_ALT,
            PATTERN_EMISSIVE_OFFSET,
        ):
            end = stream.tell()
            (self.value,) = struct.unpack("<I", stream[end - 4 : end])

    parameter.deserialize = deserialize


def plate_light(part, name, shader, fields):
    """Rear plate lighting verified against the stock plate meshes (#957)."""
    if shader != "lighting_ch1normlite_ch1mask" or not fields:
        return False
    # The centre assembly can include plate lamps below the actual stop.
    # On sided assemblies require the explicit label. Other rear surfaces
    # also use HeadlightAmount (13). See research/fh4-emitters.md.
    if part != "taillightchmsl" and not (part in ("taillightl", "taillightr") and name == "plate_light"):
        return False
    field = fields.get(LIGHT_OFFSET)
    return (
        field is not None
        and field.type == 4
        and field.value == 13
        and getattr(fields.get(LIGHT_MASK_ENABLED), "value", None) is True
    )


def _scalar_emission_positive(fields, gains=GLASS_EMISSION_GAINS):
    colour = getattr(fields.get(GLASS_EMISSION_COLOUR), "value", None)
    return bool(
        colour
        and any(channel > 0 for channel in colour[:3])
        and all((getattr(fields.get(key), "value", None) or 0) > 0 for key in gains)
    )


def _emissive_offset(fields, *, allow_alt_turn=False, require_scalar_emission=False):
    field = fields.get(EMISSIVE_OFFSET)
    if getattr(field, "type", None) != 4:
        return None
    if allow_alt_turn and field.value == 70:
        alt = fields.get(EMISSIVE_OFFSET_ALT)
        guid = getattr(field, "guid", None)
        if (
            getattr(alt, "type", None) == 4
            and alt.value in (20, 21)
            and isinstance(guid, (bytes, bytearray))
            and len(guid) == 16
            and guid == getattr(alt, "guid", None)
            and (not require_scalar_emission or _scalar_emission_positive(fields))
        ):
            return alt.value
    return field.value


def passive_lighting(shader, fields):
    """Check the shader's own controller for Offset_Null (research/fh4-lenses.md, #1269)."""
    if not fields:
        return False
    if shader == "lighting_ch1normlitertint":
        return _emissive_offset(fields) == 70
    # _wrad adds headlight radiosity from CB3[4][3].y independently of this index.
    if shader not in LIGHTING or shader.endswith("_wrad"):
        return False
    field = fields.get(LIGHT_OFFSET)
    return field is not None and field.type == 4 and field.value == 70


def black_scalar_emission(fields):
    colour = getattr(fields.get(GLASS_EMISSION_COLOUR), "value", None)
    return (
        getattr(fields.get(GLASS_EMISSION_RGB_MAP), "value", None) is False
        and colour is not None
        and colour[:3] == (0.0, 0.0, 0.0)
    )


def glass_emission_zero(fields):
    """Prove a passive filter independently of its transmission mask (#1243)."""
    offset = _emissive_offset(fields, allow_alt_turn=True)
    if offset == 72:  # Offset_MarkerLight is unresolved, unlike Offset_Null (70).
        return False
    if offset == 70 or getattr(fields.get(EMISSIVE_ENABLED), "value", None) is False:
        return True
    for key in GLASS_EMISSION_GAINS:
        gain = getattr(fields.get(key), "value", None)
        if gain is not None and gain <= 0:
            return True
    return black_scalar_emission(fields)


def _glass_turn(kind, part, fields):
    # CarLightScenario PS multiplies T13.r (optionally times T8.r) on
    # glm_ch1_illuminatingglass_ch1mask, or T12[22] (no optional T8.r) on
    # glm_ch1_illuminatingglass, by [1].rgb, both gains and controller
    # [10].x/[9].x on the scalar path. On the Isetta, 1953 Corvette, 2000GT
    # and 850CSi these covers bind verified turn slots (including same-GUID
    # EMISSIVE_OFFSET_ALT when EMISSIVE_OFFSET is 70). Never infer from tint
    # or 70 (Offset_Null) alone.
    offset = _emissive_offset(fields, allow_alt_turn=True)
    if (
        offset is None
        or getattr(fields.get(EMISSIVE_ENABLED), "value", None) is not True
        or getattr(fields.get(GLASS_EMISSION_RGB_MAP), "value", None) is not False
        or not _scalar_emission_positive(fields)
    ):
        return None
    return GLASS_TURN_PARTS.get((kind.casefold(), part, offset))


def _glass_emissive_active(fields):
    """Require positive gains and nonzero scalar emission (or RGB emission map).

    Matches gls_ch1glossopacityemissiveCarLightScenario.pc.pso (CBMP 0x766) and
    gls_ch1glossopacityemissive_legoCarLightScenario.pc.pso (CBMP 0xa1a):
    when EMISSIVE_ENABLED is True, the shader multiplies T10[22]/T9[20] (scaled
    by CB0[0][1].rgb when GLASS_EMISSION_RGB_MAP is False) by the indexed
    controller and the product of both GLASS_EMISSION_GAINS.
    """
    if getattr(fields.get(EMISSIVE_ENABLED), "value", None) is not True:
        return False
    if not all((getattr(fields.get(key), "value", None) or 0) > 0 for key in GLASS_EMISSION_GAINS):
        return False
    rgb_map = getattr(fields.get(GLASS_EMISSION_RGB_MAP), "value", None)
    if rgb_map is True:
        return True
    if rgb_map is not False:
        return False
    colour = getattr(fields.get(GLASS_EMISSION_COLOUR), "value", None)
    return bool(colour and any(channel > 0 for channel in colour[:3]))


def _finite_float(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    num = float(value)
    return num if math.isfinite(num) else None


def _rgb_triplet(colour) -> tuple[float, float, float] | None:
    if not isinstance(colour, (tuple, list)) or len(colour) < 3:
        return None
    nums = [_finite_float(c) for c in colour[:3]]
    if any(c is None or c < 0.0 for c in nums):
        return None
    return nums[0], nums[1], nums[2]


def _positive_gains(fields, gains=GLASS_EMISSION_GAINS) -> bool:
    for key in gains:
        num = _finite_float(getattr(fields.get(key), "value", None))
        if num is None or num <= 0.0:
            return False
    return True


def _nonpositive_gain(fields, gains=GLASS_EMISSION_GAINS) -> bool:
    for key in gains:
        num = _finite_float(getattr(fields.get(key), "value", None))
        if num is not None and num <= 0.0:
            return True
    return False


def _pattern_emissive_offset(fields) -> int | None:
    field = fields.get(PATTERN_EMISSIVE_OFFSET)
    return field.value if getattr(field, "type", None) == 4 else None


def pattern_emission_zero(fields) -> bool:
    """Prove zero emission on gls_ch1normmaskglossch2norm / lighting_gls_2ch2maps_ch1lerp (#1243)."""
    offset = _pattern_emissive_offset(fields)
    if offset == 72:  # Offset_MarkerLight is unresolved, unlike Offset_Null (70).
        return False
    if getattr(fields.get(EMISSIVE_ENABLED), "value", None) is False or offset == 70:
        return True
    if _nonpositive_gain(fields):
        return True
    colours = [_rgb_triplet(getattr(fields.get(key), "value", None)) for key in PATTERN_EMISSION_COLOURS]
    return all(c == (0.0, 0.0, 0.0) for c in colours)


def _pattern_emissive_active(fields) -> bool:
    """Require EMISSIVE_ENABLED, positive gains, and at least one nonzero emission endpoint."""
    if getattr(fields.get(EMISSIVE_ENABLED), "value", None) is not True or not _positive_gains(fields):
        return False
    colours = [_rgb_triplet(getattr(fields.get(key), "value", None)) for key in PATTERN_EMISSION_COLOURS]
    return all(c is not None for c in colours) and any(any(ch > 0.0 for ch in c) for c in colours)


def lit_glass_emission_zero(fields) -> bool:
    """Prove zero emission on B3 lighting_gls_* / gls_litch2bump_ch1masktint (#1243)."""
    offset = _emissive_offset(fields, allow_alt_turn=True)
    if offset == 72:
        return False
    if offset == 70 or _nonpositive_gain(fields):
        return True
    return black_scalar_emission(fields)


def _lit_glass_emissive_active(fields) -> bool:
    """Require positive gains and nonzero scalar emission (or RGB emission map) for B3 shaders."""
    if not _positive_gains(fields):
        return False
    rgb_map = getattr(fields.get(GLASS_EMISSION_RGB_MAP), "value", None)
    if rgb_map is True:
        return True
    if rgb_map is not False:
        return False
    colour = _rgb_triplet(getattr(fields.get(GLASS_EMISSION_COLOUR), "value", None))
    return bool(colour and any(ch > 0.0 for ch in colour))


EMITTING_LENS = "detail_glass_fh4_"


def cover_function(kind, part, params, name=""):
    """Only live glass on a light assembly, with a controller for that end."""
    if kind not in ("PrimaryLights", "SecondaryLights") or part.startswith("damage"):
        return None
    shader, fields = params.shader_name, params.parameters
    is_cover = part.startswith(("glass", "lens")) or part.endswith("glass")
    table = FRONT if kind == "PrimaryLights" else REAR
    if shader in ILLUMINATING_GLASS or shader == "gls_ch1glossopacityemissive":
        if not is_cover or not _glass_emissive_active(fields):
            return None
        offset = _emissive_offset(fields, allow_alt_turn=True)
        if offset in (20, 21):
            return _glass_turn(kind, part, fields)
        if offset == 70 and name and (side := COVER_SIDED.fullmatch(part)) and TURN.search(name):
            return "indicator_left" if side[1] == "l" else "indicator_right"
        return table.get(offset)
    if shader in PATTERN_GLASS_SHADERS:
        if not is_cover or not _pattern_emissive_active(fields):
            return None
        return table.get(_pattern_emissive_offset(fields))
    if shader in LIT_GLASS_SHADERS:
        if not _lit_glass_emissive_active(fields):
            return None
        return table.get(_emissive_offset(fields, allow_alt_turn=True))
    return None


def _active_offset(part, params, *, allow_alt_turn=False):
    shader, fields = params.shader_name, params.parameters
    if shader in LIGHTING:
        if "normlite_" in shader and not getattr(fields.get(LIGHT_MASK_ENABLED), "value", False):
            return None
        field = fields.get(LIGHT_OFFSET)
        return field.value if field is not None and field.type == 4 else None
    if shader in GLASS_EMISSIVE_SHADERS:
        if part.endswith(("glass", "covers")) or not _glass_emissive_active(fields):
            return None
        return _emissive_offset(fields, allow_alt_turn=allow_alt_turn)
    if shader in EMISSIVE and getattr(fields.get(EMISSIVE_ENABLED), "value", False):
        if shader == INT_CH2:
            # CarLightScenario PS gates [7].y by [9].z and scales [3].rgb
            # by [6].z. Only the named Offset_Null turns are verified here.
            if _emissive_offset(fields) == 70 and _scalar_emission_positive(fields, (EMISSION_GAIN,)):
                return 70
            return None
        # m_ch2normglossalphaemissiveCarLightScenario.pc.pso (L824-832) gates its
        # [12].x branch by 200487307 and multiplies by [9].w * [10].x * [3].rgb.
        return _emissive_offset(
            fields,
            allow_alt_turn=allow_alt_turn,
            require_scalar_emission=shader == "m_ch2normglossalphaemissive",
        )
    return None


def emitter(kind, part, name, params):
    """Select an emitter without replacing a passive lens or damage draw."""
    if params.shader_name in GLASS_TURN_SHADERS and (turn := _glass_turn(kind, part, params.parameters)):
        return turn
    if part.startswith(("glass", "lens", "damage")):
        return None
    klow = kind.casefold()
    offset = _active_offset(part, params, allow_alt_turn=klow in EXTERIOR_TURN_KINDS)
    if offset is None:
        return None
    if kind in ("PrimaryLights", "SecondaryLights"):
        # 20 and 21 bind the right and left turn controllers. Offset 70
        # (Offset_Null) is shared by unrelated materials and named (turn) slots.
        # Use a named turn surface only on a sided light assembly.
        if (side := SIDED.fullmatch(part)) and (offset in (20, 21) or (offset == 70 and TURN.search(name))):
            return "indicator_left" if side[1] == "l" else "indicator_right"
        return (FRONT if kind == "PrimaryLights" else REAR).get(offset)
    # Require controller side and part side suffix to agree (rejects
    # artist-swapped fenders such as DOD_ChargerRT_69 and BMW_MCoupe_02).
    if klow in EXTERIOR_TURN_KINDS and (side := EXTERIOR_SIDE.fullmatch(part)):
        if offset == 70 and TURN.search(name):
            return "indicator_left" if side[1] == "l" else "indicator_right"
        if turn := EXTERIOR_TURNS.get((offset, side[1])):
            return turn
    if klow in EXTERIOR_REVERSE_KINDS and offset == 1:
        return "reverse_light"
    return None
