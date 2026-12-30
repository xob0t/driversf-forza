"""FH4 v16 scene paint bindings and solid stock wheel finishes. See research/fh4-paint.md."""

import io
import math
import os
import struct

from dsfforza.convert import fh4_emblems, paint

CARPAINT_SHADERS = ("carpaint_standard", "carpaint_standard_interior")
LIVERY_CARPAINT_SHADERS = ("carpaint_standard", "carpaint_standard_flakeglossmask")
PRIMARY_PAINT_MASKS = (1, 4, 8, 16)
# carpaint_standardCarLightScenario.pc.pso CBMP & TXMP hashes (research/fh4-paint.md).
CARPAINT_BASE_COLOUR = 3234539552  # CB0[0][2] PaintColorColorParam (type 1 linear RGBA)
CARPAINT_METALLIC_F0 = 2752865311  # CB0[0][3] metallic/flake F0 (type 0 vector)
CARPAINT_GROUP_SWITCH = 2013285020  # CB0[0][14].y ColorGroupSwitchBool
CARPAINT_DIFFUSE_TEX_SWITCH = 1902750849  # CB0[0][14].w CH1DiffuseTextureSwitchBool
CARPAINT_UNIQUE_COL_SWITCH = 3789039613  # CB0[0][15].x UniqueBaseColorSwitchBool
CARPAINT_DIFFUSE_TEX = 3165326196  # T8[17] diffuse/livery texture
_PLACEHOLDER_T17_PREFIXES = ("defaultch1_diff", "defaultshader", "ch1_normao_diffopac_diff")


def _read_material_flags(stream) -> tuple[dict[str, int], dict[str, int]]:
    """Read CarRenderModel11 v16 overrides and paint masks, returning (filtered, raw)."""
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
    raw_flags = {}
    for _ in range(stream.read_u32()):
        name = stream.read_string()
        mask = stream.read_u32()
        raw_flags[name] = mask
        # Override bundles can change the shader and switches. Keep their
        # existing path until the override data is applied.
        if name not in overrides:
            flags[name] = mask
    return flags, raw_flags


def material_flags(stream):
    """Read the two CarRenderModel11 v16 arrays skipped by the pinned reader."""
    return _read_material_flags(stream)[0]


def bind(ns):
    model = ns["CarRenderModel11"]
    original = model.deserialize

    def deserialize(self, stream):
        start = stream.tell()
        original(self, stream)
        if self.version == 16:
            end = stream.tell()
            stream.seek(start + 2)
            self.paint_flags, self.raw_paint_flags = _read_material_flags(stream)
            stream.seek(end)

    model.deserialize = deserialize

    # Retain carpaint_standard / flakeglossmask / liverylerp type-0 metallic F0
    # vector (2752865311) skipped by carbin_importer (shared with bind_wheel_paint).
    param_cls = ns.get("ShaderParameter") if isinstance(ns, dict) else None
    if param_cls is not None and not getattr(param_cls, "_wheel_paint_bound", False):
        orig_param = param_cls.deserialize

        def param_deserialize(self, stream):
            orig_param(self, stream)
            if self.type == 0 and self.hash == CARPAINT_METALLIC_F0 and not hasattr(self, "value"):
                end = stream.tell()
                self.value = struct.unpack("<4f", stream[end - 16 : end])

        param_cls.deserialize = param_deserialize
        param_cls._wheel_paint_bound = True


def effective_livery_params(mat) -> tuple[str | None, dict | None]:
    """Return (shader_name, parameters) from mfr_livery_ref when attached, else mat.params."""
    ref = getattr(mat, "mfr_livery_ref", None)
    if ref is not None:
        ref_shader = getattr(ref, "shader_name", None)
        ref_params = getattr(ref, "parameters", None)
        if isinstance(ref_shader, str) and isinstance(ref_params, dict):
            return ref_shader, ref_params
    params = getattr(mat, "params", None)
    shader = getattr(params, "shader_name", None)
    fields = getattr(params, "parameters", None)
    return (shader if isinstance(shader, str) else None), (fields if isinstance(fields, dict) else None)


def is_placeholder_t17(path: str | None) -> bool:
    """True when t17 (3165326196) is empty or a library placeholder swatchbin."""
    if not isinstance(path, str) or not path.strip():
        return True
    name = path.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return name.startswith(_PLACEHOLDER_T17_PREFIXES)


def parse_manufacturer_materials(mfr_data: bytes) -> dict[int, tuple[tuple[float, float, float], str]]:
    """Parse seq=0 finish colour layers (group_mask -> ((r, g, b), materialbin_ref)) from ManufacturerColors.bin."""
    if (
        not isinstance(mfr_data, (bytes, bytearray, memoryview))
        or len(mfr_data) < 44
        or bytes(mfr_data[:6]) != b"burG\x01\x01"
        or bytes(mfr_data[20:26]) != b"LCNM\x01\x01"
    ):
        return {}
    pos, size, raw = struct.unpack_from("<III", mfr_data, 32)
    if pos != 44 or not size or size != raw or pos + size > len(mfr_data):
        return {}
    s = io.BytesIO(mfr_data[pos : pos + size])
    nseq = s.read(1)
    if not nseq or not nseq[0]:
        return {}
    nlayers = s.read(1)
    if not nlayers or not nlayers[0]:
        return {}
    materials: dict[int, tuple[tuple[float, float, float], str]] = {}
    for _ in range(nlayers[0]):
        rec = s.read(17)
        if len(rec) != 17:
            return {}
        group, r, g, b, length = struct.unpack("<I3fB", rec)
        ref_raw = s.read(length)
        if len(ref_raw) != length:
            return {}
        try:
            ref = ref_raw.decode("ascii")
        except UnicodeDecodeError:
            return {}
        if all(math.isfinite(c) and 0.0 <= c <= 1.0 for c in (r, g, b)) and ref.lower().endswith(".materialbin"):
            materials[group] = ((r, g, b), ref)
    return materials


def _valid_mfr_rgb(rgb):
    if not isinstance(rgb, (tuple, list)) or len(rgb) < 3:
        return None
    if not all(
        isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) and 0.0 <= c <= 1.0
        for c in rgb[:3]
    ):
        return None
    return (round(rgb[0] * 255.0), round(rgb[1] * 255.0), round(rgb[2] * 255.0))


def _ref_solid_srgb(ref_obj) -> tuple[int, int, int] | None:
    """Decode PaintColorColorParam (linear RGB) from a solid carpaint_standard ref .materialbin."""
    if getattr(ref_obj, "shader_name", None) != "carpaint_standard":
        return None
    params = getattr(ref_obj, "parameters", None)
    if not isinstance(params, dict):
        return None
    if getattr(params.get(CARPAINT_UNIQUE_COL_SWITCH), "value", None) is True:
        return None
    if getattr(params.get(CARPAINT_GROUP_SWITCH), "value", None) is True:
        return None
    val = getattr(params.get(CARPAINT_BASE_COLOUR), "value", None)
    if not isinstance(val, (tuple, list)) or len(val) < 3:
        return None
    if not all(
        isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) and 0.0 <= c <= 1.0
        for c in val[:3]
    ):
        return None
    return tuple(round(paint.linear_to_srgb(float(c)) * 255.0) for c in val[:3])


def _mfr_finish_rgb(mask, mfr_groups):
    """Exact seq=0 ManufacturerColors sRGB swatch for a positive bitmask, or None."""
    if not isinstance(mask, int) or isinstance(mask, bool) or mask <= 0 or not isinstance(mfr_groups, dict):
        return None
    for group, rgb in mfr_groups.items():
        if isinstance(group, int) and not isinstance(group, bool) and (group & mask):
            return _valid_mfr_rgb(rgb)
    return None


def _mfr_material_entry(mask, mfr_materials) -> tuple[tuple[int, int, int], str] | None:
    """Exact seq=0 ManufacturerColors (sRGB, materialbin_ref) for a positive bitmask, or None."""
    if not isinstance(mask, int) or isinstance(mask, bool) or mask <= 0 or not isinstance(mfr_materials, dict):
        return None
    for group, entry in mfr_materials.items():
        if isinstance(group, int) and not isinstance(group, bool) and (group & mask):
            if not isinstance(entry, tuple) or len(entry) != 2:
                return None
            rgb, ref = entry
            srgb = _valid_mfr_rgb(rgb)
            if srgb is None or not isinstance(ref, str) or not ref:
                return None
            return srgb, ref
    return None


def _load_mfr_ref(lib, ref_path: str):
    """Load and cache a ManufacturerColors seq=0 .materialbin reference, failing closed on errors."""
    ns = getattr(lib, "ns", None)
    if not isinstance(ns, dict):
        return None
    cache = ns.setdefault("_mfr_ref_cache", {})
    key = ref_path.replace("\\", "/").casefold()
    if key in cache:
        return cache[key]
    read_fn = getattr(lib, "read", None)
    mat_cls = ns.get("MaterialSystemObject")
    stream_cls = ns.get("BinaryStream")
    if not callable(read_fn) or mat_cls is None or stream_cls is None:
        cache[key] = None
        return None
    try:
        raw = read_fn(ref_path)
        mobj = mat_cls()
        mobj.deserialize(stream_cls(raw))
    except (KeyError, OSError, EOFError, ValueError, TypeError, AttributeError, IndexError, struct.error):
        mobj = None
    cache[key] = mobj
    return mobj


def _switch_value(params, key, fallback_hash):
    if not isinstance(params, dict):
        return None
    field = params.get(key)
    if field is None and key != fallback_hash:
        field = params.get(fallback_hash)
    return getattr(field, "value", None)


def _apply_mfr_ref(lib, material, mask, mfr_materials, diff_sw_key) -> bool:
    """Apply ManufacturerColors seq=0 materialbin metadata; return True when material is nodraw."""
    entry = _mfr_material_entry(mask, mfr_materials)
    if entry is None:
        return False
    mfr_rgb, ref_path = entry
    ref_obj = _load_mfr_ref(lib, ref_path)
    if ref_obj is None:
        return False
    ref_shader = getattr(ref_obj, "shader_name", None)
    if ref_shader == "nodraw":
        material.mfr_nodraw = True
        return True
    shader = getattr(getattr(material, "params", None), "shader_name", None)
    fields = getattr(getattr(material, "params", None), "parameters", None)
    if shader not in LIVERY_CARPAINT_SHADERS or not isinstance(fields, dict):
        return False
    if _switch_value(fields, diff_sw_key, CARPAINT_DIFFUSE_TEX_SWITCH) is not True:
        return False
    t17_path = getattr(fields.get(CARPAINT_DIFFUSE_TEX), "path", None)
    if not is_placeholder_t17(t17_path):
        # Preserve real modelbin cutout decals even when the seq=0 ref is solid.
        return False
    ref_params = getattr(ref_obj, "parameters", None)
    ref_ch1d = _switch_value(ref_params, diff_sw_key, CARPAINT_DIFFUSE_TEX_SWITCH)
    if ref_ch1d is True:
        ref_t17 = getattr(ref_params.get(CARPAINT_DIFFUSE_TEX), "path", None) if isinstance(ref_params, dict) else None
        if not is_placeholder_t17(ref_t17):
            material.mfr_livery_t17 = ref_t17
            material.mfr_livery_ref = ref_obj
    elif ref_ch1d is False or ref_shader == "carpaint_pbc":
        solid_rgb = _ref_solid_srgb(ref_obj) if ref_ch1d is False else None
        material.mfr_paint = solid_rgb if solid_rgb is not None else mfr_rgb
        material.mfr_solid_override = True
    return False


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


def _apply_wheel_emblem(lib, material, *, layered: bool) -> None:
    name = material.name.lower().split("|")[0]
    shader = material.params.shader_name
    if name == "wheel_emblem":
        material.wheel_emblem = fh4_emblems.image(lib.ns, material) or fh4_emblems.wheel_badge(lib.ns, material)
    elif name in fh4_emblems.DIFFUSE_FOLDERS and shader == "carpaint_standard":
        material.wheel_emblem = fh4_emblems.diffuse(lib.ns, material) or fh4_emblems.paint_cutout(lib.ns, material)
    elif name in fh4_emblems.DIFFUSE_FOLDERS and shader in (
        "badge_simplemetal",
        "badge_ch1difnormglossao",
        fh4_emblems.CLC,
    ):
        material.wheel_emblem = fh4_emblems.wheel_badge(lib.ns, material)
    elif name == "wheel_badge" and not layered:
        material.wheel_emblem = fh4_emblems.badge(lib.ns, material)


def apply(lib, attachment, *, wheel=False):
    """Match full slot names, including the suffix after a vertical bar."""
    model = lib.model(lib.read(attachment.path))
    flags = getattr(attachment, "paint_flags", {})
    raw_flags = getattr(attachment, "raw_paint_flags", {})
    if not flags and not raw_flags:
        return model
    keys = lib.ns.get("ShaderParameterName") if isinstance(lib.ns, dict) else None
    diff_sw_key = getattr(keys, "CH1DiffuseTextureSwitchBool", CARPAINT_DIFFUSE_TEX_SWITCH)
    mfr_groups = lib.ns.get("manufacturer_groups") if isinstance(lib.ns, dict) else None
    mfr_materials = lib.ns.get("manufacturer_materials") if isinstance(lib.ns, dict) else None
    # A separate emblem can sit over the cap. Keep those finishes together
    # until their different lighting is mapped (RX-7, research/fh4-paint.md).
    layered = wheel and any(m.name.lower().startswith("wheel_emblem") for m in model.materials)
    for material in model.materials:
        if not wheel and isinstance(raw_flags, dict) and (raw_mask := raw_flags.get(material.name)) is not None:
            material.raw_paint_mask = raw_mask
        mask = flags.get(material.name) if isinstance(flags, dict) else None
        if wheel and mask == 0:
            _apply_wheel_emblem(lib, material, layered=layered)
        if not wheel and mask is not None:
            material.paint_mask = mask
            if mask > 0 and _apply_mfr_ref(lib, material, mask, mfr_materials, diff_sw_key):
                continue
        if mask is None or keys is None or not constant_paint(keys, material):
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
