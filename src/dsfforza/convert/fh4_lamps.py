"""FH4 stock lamp controller bindings. See research/fh4-emitters.md."""

import re
import struct

# CBMP hashes for the indices into the CarLightScenario shader's packed
# light-controller array. The emissive family branches on a separate flag.
LIGHT_OFFSET = 423718142
LIGHT_MASK_ENABLED = 145932671  # normlite PS sets its indexed contribution to zero without the mask
EMISSIVE_OFFSET = 1227912096
EMISSIVE_ENABLED = 200487307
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
EMISSIVE = {
    "lighting_ch1normlitertint",
    "lbk_ch1normal_ch1illumination",
    "lbk_ch1normal_ch3illumination",
    "int_m_ch1normglossalphaemissive",
    "m_ch1normglossalphaemissive",
    "m_ch2normglossalphaemissive",
    "gls_ch1glossopacityemissive",
}

# Controller outputs in cars/_library/DefaultLightControllers.xml. DSF
# decides when to switch each lamp. Its running and brake combination is
# taillight2S. The two high-beam combinations also respond to Headlight.
FRONT = {13: "oldhead", 15: "drlwhite", 17: "oldhead", 18: "fogwhite", 71: "oldhead"}
REAR = {0: "tail_light", 1: "reverse_light", 15: "drlred", 32: "taillightst", 48: "fogred", 69: "taillight2S"}
TURN = re.compile(r"(?:^|[_ (])(?:turn|turn_?signal|turnlight|indicators?)\)?$")
SIDED = re.compile(r"(?:headlight|taillight|foglight)([lr])(?:bulbs\d*)?")


def bind(ns):
    """Keep the four-byte integer payload skipped by the pinned reader."""
    parameter = ns["ShaderParameter"]
    original = parameter.deserialize

    def deserialize(self, stream):
        original(self, stream)
        if self.type == 4 and self.hash in (LIGHT_OFFSET, EMISSIVE_OFFSET):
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


def emitter(kind, part, name, params):
    """Select an emitter without replacing a separate lens or damage draw."""
    if kind not in ("PrimaryLights", "SecondaryLights") or part.startswith(("glass", "lens", "damage")):
        return None
    shader, fields = params.shader_name, params.parameters
    if shader in LIGHTING:
        if "normlite_" in shader and not getattr(fields.get(LIGHT_MASK_ENABLED), "value", False):
            return None
        field = fields.get(LIGHT_OFFSET)
    elif shader in EMISSIVE and getattr(fields.get(EMISSIVE_ENABLED), "value", False):
        if shader == "gls_ch1glossopacityemissive" and "bulbs" not in part:
            return None
        field = fields.get(EMISSIVE_OFFSET)
    else:
        return None
    if field is None or field.type != 4:
        return None
    offset = field.value
    # 20 and 21 bind the right and left turn controllers. Offset 70 is
    # shared by many unrelated materials, including explicit (turn) slots.
    # Use a named turn surface only on a sided light assembly.
    if (side := SIDED.fullmatch(part)) and (offset in (20, 21) or (offset == 70 and TURN.search(name))):
        return "indicator_left" if side[1] == "l" else "indicator_right"
    return (FRONT if kind == "PrimaryLights" else REAR).get(offset)
