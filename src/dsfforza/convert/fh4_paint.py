"""FH4 v16 scene paint bindings and solid stock wheel finishes. See research/fh4-paint.md."""

import math
import os

from dsfforza.convert import fh4_emblems


def material_flags(stream):
    """Read the two CarRenderModel11 v16 arrays skipped by the pinned reader."""
    # Starts immediately after the model version. Path, 4x4 transform, LOD,
    # bone, bone index, one flag byte and draw groups precede the overrides.
    stream.read_string()
    stream.seek(16 * 4 + 2, os.SEEK_CUR)
    stream.read_string()
    stream.seek(2 + 1 + 4, os.SEEK_CUR)
    overrides = set()
    for _ in range(stream.read_u32()):
        overrides.add(stream.read_string())
        stream.seek(stream.read_u32(), os.SEEK_CUR)
    flags = {}
    for _ in range(stream.read_u32()):
        name = stream.read_string()
        mask = stream.read_u32()
        # Override bundles can change the shader and switches. Keep their
        # existing path until the override data is applied.
        if name not in overrides:
            flags[name] = mask
    return flags


def bind(ns):
    model = ns["CarRenderModel11"]
    original = model.deserialize

    def deserialize(self, stream):
        start = stream.tell()
        original(self, stream)
        if self.version == 16:
            end = stream.tell()
            stream.seek(start + 2)
            self.paint_flags = material_flags(stream)
            stream.seek(end)

    model.deserialize = deserialize


CARPAINT_SHADERS = ("carpaint_standard", "carpaint_standard_interior")
PRIMARY_PAINT_MASKS = (1, 4, 8, 16)


def _valid_mfr_rgb(rgb):
    if not isinstance(rgb, (tuple, list)) or len(rgb) < 3:
        return None
    if not all(
        isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) and 0.0 <= c <= 1.0
        for c in rgb[:3]
    ):
        return None
    return (round(rgb[0] * 255.0), round(rgb[1] * 255.0), round(rgb[2] * 255.0))


def _mfr_finish_rgb(mask, mfr_groups):
    """Exact seq=0 ManufacturerColors sRGB swatch for a positive bitmask, or None."""
    if not isinstance(mask, int) or isinstance(mask, bool) or mask <= 0 or not isinstance(mfr_groups, dict):
        return None
    for group, rgb in mfr_groups.items():
        if isinstance(group, int) and not isinstance(group, bool) and (group & mask):
            return _valid_mfr_rgb(rgb)
    return None


def constant_paint(keys, material):
    # carpaint_standardCarLightScenario.pc.pso (CBMP @0x674) and
    # carpaint_standard_interiorCarLightScenario.pc.pso (CBMP @0x74c):
    # [15].x selects the unique base, [14].w the diffuse texture, [14].y the
    # paint group. On the ordinary solid path [2].rgb is the shared paint input.
    fields = material.params.parameters
    switches = (
        keys.UniqueBaseColorSwitchBool,
        keys.CH1DiffuseTextureSwitchBool,
        keys.ColorGroupSwitchBool,
    )
    return (
        material.params.shader_name in CARPAINT_SHADERS
        and all(k in fields and fields[k].value is False for k in switches)
        and keys.PaintColorColorParam in fields
    )


def apply(lib, attachment, *, wheel=False):
    """Match full slot names, including the suffix after a vertical bar."""
    model = lib.model(lib.read(attachment.path))
    flags = getattr(attachment, "paint_flags", {})
    if not flags:
        return model
    keys = lib.ns["ShaderParameterName"]
    mfr_groups = lib.ns.get("manufacturer_groups") if isinstance(lib.ns, dict) else None
    # A separate emblem can sit over the cap. Keep those finishes together
    # until their different lighting is mapped (RX-7, research/fh4-paint.md).
    layered = wheel and any(m.name.lower().startswith("wheel_emblem") for m in model.materials)
    for material in model.materials:
        mask = flags.get(material.name)
        if wheel and mask == 0:
            name = material.name.lower().split("|")[0]
            shader = material.params.shader_name
            if name == "wheel_emblem":
                material.wheel_emblem = fh4_emblems.image(lib.ns, material) or fh4_emblems.wheel_badge(lib.ns, material)
            elif name in fh4_emblems.DIFFUSE_FOLDERS and shader == "carpaint_standard":
                material.wheel_emblem = fh4_emblems.diffuse(lib.ns, material) or fh4_emblems.paint_cutout(
                    lib.ns, material
                )
            elif name in fh4_emblems.DIFFUSE_FOLDERS and shader in (
                "badge_simplemetal",
                "badge_ch1difnormglossao",
                fh4_emblems.CLC,
            ):
                material.wheel_emblem = fh4_emblems.wheel_badge(lib.ns, material)
            elif name == "wheel_badge" and not layered:
                material.wheel_emblem = fh4_emblems.badge(lib.ns, material)
        if mask is None or not constant_paint(keys, material):
            continue
        if wheel:
            if mask == 0 and material.params.shader_name == "carpaint_standard":
                material.wheel_paint = material.params.parameters[keys.PaintColorColorParam].value
            continue
        if mask in PRIMARY_PAINT_MASKS:
            # ManufacturerColors group 29 contains the body, hood,
            # mirror and wing bits. Preserve the car's selectable paint.
            material.primary_paint = True
        if (mfr_rgb := _mfr_finish_rgb(mask, mfr_groups)) is not None:
            material.mfr_paint = mfr_rgb
    return model
