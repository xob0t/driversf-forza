"""Stock FH4 wheel artwork and two-colour caps. See research/fh4-paint.md."""

import io
import math
import struct
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

import numpy as np
from PIL import Image

from dsfforza.convert import paint
from dsfforza.formats import carbin, dds

# m_ch1normglossalphaemissiveCarLightScenario.pc.pso CBMP and TXMP.
COLOUR = 237580586  # [1]
MULTIPLIER = 530277512  # [2]
TILING = 1334899531  # [9].xy
DIFFUSE_MAP = 259058124  # [14].y
LERP = 1898331831  # [14].z
EMISSION = 200487307  # [15].z
USE_OPACITY = 2797540840  # [16].y
OPACITY = 1770825295  # t16.r

# ch1diffnormglossalphaemissiveCarLightScenario.pc.pso CBMP and TXMP.
BASE_COLOUR = 4111874494  # [1] diffuse colour
BASE_MAP = 83425786  # [15].x
OVERLAY = 4285728127  # [15].y
EMISSION_MAP = 2582529718  # t27

# m_ch2normglossalphaemissiveCarLightScenario.pc.pso. [1], [2] and
# the emission switch retain the same hashes as the CH1 program.
FIRST = 2434032491  # [0]
CH2_TILING = (2964886654, 3436818853)  # [8].xy
CH2_DIFFUSE = 1870714593  # [13].y
CH2_LERP = 582772019  # [13].z
CH2_OPACITY = 2680666280  # [15].x
GLOSS = 2837404023  # t17.r

# carpaint_standardCarLightScenario.pc.pso CBMP and TXMP.
PAINT_GROUP_COLOUR = 1352962  # [1] PaintColorGroupColorParam
PAINT_UNIQUE_TEX = 2518010538  # [14].x UniqueBaseTextureSwitchBool
PAINT_USE_DIFFUSE_ALPHA = 3494355569  # [14].z UseDiffuseAlphaBool
PAINT_OPACITY_MAP = 3719701651  # T7[16].r BC4 opacity mask
PAINT_DIFFUSE = 3165326196  # t17, unlike the CH1/CH2 programs above
PAINT_SCALE = 1948413061  # [9].x
PAINT_OPACITY = 3780761211  # [16].x

# badge_simplemetalCarLightScenario.pc.pso and badge_ch1difnormglossaoCarLightScenario.pc.pso.
# They reuse the parameter hashes above for BASE_COLOUR, FIRST, COLOUR, MULTIPLIER,
# BASE_MAP, DIFFUSE_MAP, LERP and USE_OPACITY.
BADGE_DIFFUSE_TILING = 1972415244  # badge_ch1difnormglossao [4].xy
BADGE_GLOSS_TILING = 1711498804  # badge_ch1difnormglossao [4].zw, t17.r (GLOSS)
BADGE_NORMAL_TILING = 2485952580  # badge_simplemetal [3].xy, badge_ch1difnormglossao [5].zw
BADGE_METAL_SWITCH = 2560295535  # badge_simplemetal [5].x
BADGE_DIFFUSE_MAP = 2165207588  # badge_ch1difnormglossao T5[16]
BADGE_NORMAL_MAP = 4192733069  # badge_simplemetal T10[21].w, badge_ch1difnormglossao T12[23].w

# badge_clc_diffusemetallerpch1masknormCarLightScenario.pc.pso CBMP/TXMP.
CLC = "badge_clc_diffusemetallerpch1masknorm"
CLC_COLOUR = 1661209993  # [0].rgb, [1] and [2] are MULTIPLIER and FIRST
CLC_MASK_TILING = 734603102  # [4].xy, [4].zw is BADGE_NORMAL_TILING
CLC_DIFFUSE_MAP = 94634471  # [7].x
CLC_LERP = 145932671  # [7].y
CLC_OPACITY = 3417561480  # [7].z, t22.a (BADGE_NORMAL_MAP)
CLC_MASK = 70589296  # t16.r

RGBA8_UNORM, BC4, BC5, BC7_UNORM, BC7_SRGB = 28, 80, 83, 98, 99  # DDS_HEADER_DXT10.dxgiFormat
_BLOCK_BYTES = {RGBA8_UNORM: 64, BC4: 8, BC5: 16, BC7_UNORM: 16, BC7_SRGB: 16}
BLOCK_START = dds.DDS_HEADER_SIZE + 20  # DDS_HEADER_DXT10
_SRGB_TO_LINEAR = np.array([paint.srgb_to_linear(i / 255) for i in range(256)], dtype=np.float64)

# Restrict each slot to its supported library. It can also bind screws, local
# symbol sheets and even the library's CH_1 placeholder.
MANUFACTURER = tuple(
    f"game:/media/cars/_library/textures/{kind}/swatches/" for kind in ("mfr", "mfr_model", "mfr_trimlevel")
)
AMW_BADGES = "game:/media/cars/_library/textures/amw_badges/swatches/"
CAP_FOLDERS = (*MANUFACTURER, AMW_BADGES, "game:/media/cars/_library/textures/mfr_partsbrands/swatches/")
BADGE_FOLDERS = {
    "wheel_badge": MANUFACTURER,
    "detail": MANUFACTURER,
    "wheel_badge3": AMW_BADGES,
    "detail2": AMW_BADGES,
}
# Stock symbol sheets share the t17 cutout branch. The mesh transform
# selects the island, including a different one on the F9's third level.
SYMBOL_SHEETS = {
    "wheel_badge2": "game:/media/cars/_library/textures/*/symbols/swatches/*_doortags_diff_*.swatchbin",
    "detail2": "game:/media/cars/*/textures/symbols/swatches/*_doortags_diff_*.swatchbin",
}
DIFFUSE_FOLDERS = BADGE_FOLDERS.keys() | SYMBOL_SHEETS.keys()


def bind(ns):
    """Retain the two colour vectors skipped by the pinned reader."""
    parameter = ns["ShaderParameter"]
    original = parameter.deserialize

    def deserialize(self, stream):
        original(self, stream)
        if self.type == 0 and self.hash in (FIRST, MULTIPLIER):
            end = stream.tell()
            self.value = struct.unpack("<4f", stream[end - 16 : end])

    parameter.deserialize = deserialize


def _texture(ns, path, folders, formats=(BC4,)):
    if not path or not path.replace("\\", "/").casefold().startswith(folders):
        return None
    try:
        texture = ns["Texture"].from_path(path)
    except KeyError:
        return None
    if texture is None:
        return None
    data = texture.buffer
    if len(data) < BLOCK_START or data[:4] != b"DDS " or data[84:88] != b"DX10":
        return None
    (fmt,) = struct.unpack_from("<I", data, dds.DDS_HEADER_SIZE)
    if fmt not in formats:
        return None
    h, w = struct.unpack_from("<II", data, 12)
    # The DSF mip path needs powers of two and complete 4x4 blocks (or RGBA8 rows).
    block_bytes = _BLOCK_BYTES[fmt]
    if any(d < 4 or d & (d - 1) for d in (w, h)) or len(data) < BLOCK_START + (w * h // 16) * block_bytes:
        return None
    return bytes(data)


@dataclass(frozen=True)
class Embossed:
    rgb: tuple[int, ...]
    mask: bytes


def _embossed(ns, fields):
    # PS 166-190 select [1].rgb when the t17 and overlay switches
    # are off. The t27 emission mask is black on these stock wheels.
    if any(getattr(fields.get(k), "value", None) is not False for k in (BASE_MAP, OVERLAY)):
        return None
    colour = fields.get(BASE_COLOUR)
    if not colour or colour.type != 1:
        return None
    emission = getattr(fields.get(EMISSION_MAP), "path", None)
    if not emission or not PurePosixPath(emission.replace("\\", "/").casefold()).full_match(
        "game:/media/cars/_library/textures/globaltextures/swatches/flatcolor_maskonechnblack_*.swatchbin"
    ):
        return None
    path = getattr(fields.get(OPACITY), "path", None)
    if not path:
        return None
    source = PurePosixPath(path.replace("\\", "/").casefold())
    # The joined spelling also binds t16 on local sheets. The similar
    # symbolsembossed_diff input has no verified opacity interpretation.
    joined = source.full_match("game:/media/cars/*/textures/symbols/swatches/*_symbolsembossed_opac_*.swatchbin")
    if joined and source.is_relative_to("game:/media/cars/_library"):
        return None
    if not joined and not any(
        source.full_match(f"game:/media/cars/{folder}/symbols/swatches/*_symbols_embossed_opac_*.swatchbin")
        for folder in ("*/textures", "_library/textures/*")
    ):
        return None
    data = _texture(ns, path, "game:/media/cars/")
    if data is None:
        return None
    return Embossed(tuple(round(paint.linear_to_srgb(x) * 255) for x in colour.value[:3]), data)


def image(ns, material):
    fields = material.params.parameters
    # Both CH1 variants sample t16.r on transformed UV0 when enabled.
    if getattr(fields.get(USE_OPACITY), "value", None) is not True:
        return None
    if getattr(fields.get(TILING), "value", None) != (1, 1):
        return None
    if material.params.shader_name == "ch1diffnormglossalphaemissive":
        return _embossed(ns, fields)
    if material.params.shader_name != "m_ch1normglossalphaemissive":
        return None
    if any(getattr(fields.get(k), "value", None) is not False for k in (DIFFUSE_MAP, LERP, EMISSION)):
        return None
    colour, scale = fields.get(COLOUR), fields.get(MULTIPLIER)
    if not colour or colour.type != 1 or not scale or scale.type != 0:
        return None
    data = _texture(ns, getattr(fields.get(OPACITY), "path", None), MANUFACTURER)
    if data is None:
        return None
    rgb = tuple(
        round(paint.linear_to_srgb(a * b) * 255) for a, b in zip(colour.value[:3], scale.value[:3], strict=True)
    )
    return rgb, data


@dataclass(frozen=True)
class Badge:
    rgb: tuple[int, ...]
    mask: bytes
    tint: tuple[float, ...]
    tiling: tuple[float, ...]


def badge(ns, material):
    """Opaque CH2 cap finish. The gloss input mixes two colours, even without a diffuse map."""
    if material.params.shader_name != "m_ch2normglossalphaemissive":
        return None
    fields = material.params.parameters
    if any(getattr(fields.get(k), "value", None) is not False for k in (CH2_DIFFUSE, EMISSION, CH2_OPACITY)):
        return None
    if getattr(fields.get(CH2_LERP), "value", None) is not True:
        return None
    for key, kind in ((FIRST, 0), (COLOUR, 1), (MULTIPLIER, 0), (CH2_TILING[0], 2), (CH2_TILING[1], 2)):
        if getattr(fields.get(key), "type", None) != kind:
            return None
    tiling = tuple(fields[k].value for k in CH2_TILING)
    a = fields[FIRST].value[:3]
    b = tuple(x * y for x, y in zip(fields[COLOUR].value[:3], fields[MULTIPLIER].value[:3], strict=True))
    # The decal computes B * lerp(tint, 1, alpha). Use tint=A/B to
    # reproduce lerp(A, B, t17.r) before the DSF texture quantization.
    if a == b or not all(0 < x <= 1 for x in b) or not all(0 <= x <= 1 for x in a):
        return None
    if not all(math.isfinite(x) and x > 0 for x in tiling):
        return None
    rgb = tuple(round(paint.linear_to_srgb(x) * 255) for x in b)
    # A/B cannot recover nonzero A from a zero BC3 colour channel.
    # For constant RGB, dds._colour_blocks_chunk quantizes both endpoints identically.
    if any(x and (c * levels + 127) // 255 == 0 for x, c, levels in zip(a, rgb, (31, 63, 31), strict=True)):
        return None
    path = getattr(fields.get(GLOSS), "path", None)
    data = _texture(ns, path, "game:/media/cars/_library/textures/roughness/swatches/")
    if data is None:
        return None
    return Badge(rgb, data, tuple(x / y for x, y in zip(a, b, strict=True)), tiling)


@dataclass(frozen=True)
class Diffuse:
    texture: bytes
    cutout: bool = True


def diffuse(ns, material):
    """Standard wheel paint with t17 RGB on UV0 and explicit opacity selection."""
    if material.params.shader_name != "carpaint_standard":
        return None
    keys = ns["ShaderParameterName"]
    fields = material.params.parameters
    if any(
        getattr(fields.get(k), "value", None) is not False
        for k in (keys.UniqueBaseColorSwitchBool, keys.ColorGroupSwitchBool)
    ):
        return None
    if getattr(fields.get(keys.CH1DiffuseTextureSwitchBool), "value", None) is not True:
        return None
    scale = fields.get(PAINT_SCALE)
    if getattr(scale, "type", None) != 2 or getattr(scale, "value", None) != 1.0:
        return None
    slot = material.name.lower().partition("|")[0]
    path = getattr(fields.get(PAINT_DIFFUSE), "path", None)
    # PS lines 917-924 force coverage to one with [16].x off. Both axles
    # of the Fiesta use detail2 but only the rear enables the alpha ramp.
    cutout = getattr(fields.get(PAINT_OPACITY), "value", None)
    data = _paint_texture(ns, slot, path, cutout)
    return Diffuse(data, cutout) if data is not None else None


def _paint_texture(ns, slot, path, cutout):
    if not path:
        return None
    if cutout is True and slot in SYMBOL_SHEETS:
        source = PurePosixPath(path.replace("\\", "/").casefold())
        if source.full_match(SYMBOL_SHEETS[slot]) and (
            slot != "detail2" or not source.is_relative_to("game:/media/cars/_library")
        ):
            return _texture(ns, path, "game:/media/cars/", (BC7_UNORM,))
    folders = BADGE_FOLDERS.get(slot)
    if not folders or (cutout is not True and not (folders == AMW_BADGES and cutout is False)):
        return None
    formats = (BC7_UNORM, BC7_SRGB) if folders == MANUFACTURER else (BC7_SRGB,)
    return _texture(ns, path, folders, formats)


@dataclass(frozen=True)
class PaintCutout:
    """carpaint_standard [14].y ColorGroupSwitchBool wheel cutout (T7[16].r BC4 mask)."""

    rgb: tuple[int, ...]
    mask: bytes


@dataclass(frozen=True)
class BadgeMetal:
    """badge_simplemetal wheel cutout (constant metallic/dielectric colour + T10[21].w)."""

    rgb: tuple[int, ...]
    normal: bytes


@dataclass(frozen=True)
class BadgeDiffuse:
    """CH1 or CLC badge. Weight comes from diffuse alpha or a separate red channel."""

    diffuse: bytes | tuple[float, ...]
    normal: bytes | None
    f0_lo: tuple[float, ...] | None
    f0_hi: tuple[float, ...]
    cutout: bool = True
    mask: bytes | None = None
    clc: bool = False


def paint_cutout(ns, material):
    """Standard wheel paint with [14].y ColourGroup constant RGB and T7[16].r BC4 opacity."""
    if material.params.shader_name != "carpaint_standard":
        return None
    keys = ns["ShaderParameterName"]
    fields = material.params.parameters
    false_keys = (
        keys.UniqueBaseColorSwitchBool,
        keys.CH1DiffuseTextureSwitchBool,
        PAINT_UNIQUE_TEX,
        PAINT_USE_DIFFUSE_ALPHA,
    )
    if any(getattr(fields.get(k), "value", None) is not False for k in false_keys):
        return None
    if getattr(fields.get(keys.ColorGroupSwitchBool), "value", None) is not True:
        return None
    if getattr(fields.get(PAINT_OPACITY), "value", None) is not True:
        return None
    scale = fields.get(PAINT_SCALE)
    if getattr(scale, "type", None) != 2 or getattr(scale, "value", None) != 1.0:
        return None
    colour = fields.get(PAINT_GROUP_COLOUR)
    if getattr(colour, "type", None) != 1 or not all(0.0 <= x <= 1.0 for x in colour.value[:3]):
        return None
    data = _texture(ns, getattr(fields.get(PAINT_OPACITY_MAP), "path", None), MANUFACTURER)
    if data is None:
        return None
    rgb = tuple(round(paint.linear_to_srgb(x) * 255) for x in colour.value[:3])
    return PaintCutout(rgb, data)


def badge_metal(ns, material):
    """badge_simplemetal wheel cutout: [5].x picks [1]*[2] (metal) vs [0] (dielectric), [5].z enables T10[21].w."""
    if material.params.shader_name != "badge_simplemetal":
        return None
    fields = material.params.parameters
    if getattr(fields.get(USE_OPACITY), "value", None) is not True:
        return None
    if getattr(fields.get(BADGE_NORMAL_TILING), "value", None) != (1, 1):
        return None
    metal = getattr(fields.get(BADGE_METAL_SWITCH), "value", None)
    if not isinstance(metal, bool):
        return None
    if metal:
        colour, scale = fields.get(COLOUR), fields.get(MULTIPLIER)
        if getattr(colour, "type", None) != 1 or getattr(scale, "type", None) != 0:
            return None
        linear_rgb = tuple(a * b for a, b in zip(colour.value[:3], scale.value[:3], strict=True))
    else:
        base = fields.get(BASE_COLOUR)
        if getattr(base, "type", None) != 1:
            return None
        linear_rgb = base.value[:3]
    if not all(math.isfinite(x) and 0.0 <= x <= 1.0 for x in linear_rgb):
        return None
    data = _texture(ns, getattr(fields.get(BADGE_NORMAL_MAP), "path", None), MANUFACTURER, (RGBA8_UNORM,))
    if data is None:
        return None
    rgb = tuple(round(paint.linear_to_srgb(x) * 255) for x in linear_rgb)
    return BadgeMetal(rgb, data)


def _badge_vector(fields, key, kind):
    param = fields.get(key)
    if getattr(param, "type", None) != kind:
        return None
    rgb = tuple(param.value[:3])
    return rgb if len(rgb) == 3 and all(0 <= c <= 1 for c in rgb) else None


def _badge_f0(fields, *, lerp_on: bool):
    # PS line 150 always multiplies CB0[0][2] (COLOUR) by CB0[0][3] (MULTIPLIER).
    colour, scale = fields.get(COLOUR), fields.get(MULTIPLIER)
    if getattr(colour, "type", None) != 1 or getattr(scale, "type", None) != 0:
        return None
    if len(colour.value) < 3 or len(scale.value) < 3:
        return None
    f0_hi = tuple(a * b for a, b in zip(colour.value[:3], scale.value[:3], strict=True))
    if not all(0.0 <= x <= 1.0 for x in f0_hi):
        return None
    if not lerp_on:
        return None, f0_hi
    f0_lo = _badge_vector(fields, FIRST, 0)
    return (f0_lo, f0_hi) if f0_lo is not None else None


def _badge_texture(ns, fields, key, tiling, formats, folders=CAP_FOLDERS):
    if getattr(fields.get(tiling), "value", None) != (1, 1):
        return None
    return _texture(ns, getattr(fields.get(key), "path", None), folders, formats)


def _clc_badge(ns, fields):
    # PS 134-149: [7].x selects t17.rgba or [0].rgb with t16.r.
    # [7].y applies the weight to both diffuse and F0, [7].z enables coverage.
    switches = [getattr(fields.get(k), "value", None) for k in (CLC_DIFFUSE_MAP, CLC_LERP, CLC_OPACITY)]
    if not all(isinstance(s, bool) for s in switches):
        return None
    mapped, lerp_on, cutout = switches
    lo = _badge_vector(fields, MULTIPLIER, 0) if lerp_on else None
    hi = _badge_vector(fields, FIRST, 0)
    if (lerp_on and lo is None) or hi is None:
        return None
    normal = _badge_texture(ns, fields, BADGE_NORMAL_MAP, BADGE_NORMAL_TILING, (RGBA8_UNORM, BC5)) if cutout else None
    if cutout and normal is None:
        return None
    if normal is not None and struct.unpack_from("<I", normal, dds.DDS_HEADER_SIZE)[0] == BC5:
        # DXGI BC5_UNORM stores RG. D3D supplies 1 for missing alpha,
        # so the coverage ramp is identically opaque.
        normal, cutout = None, False
    if mapped:
        # t17 is sampled on unscaled v0.xy, irrespective of the t16 tiling.
        data = _texture(ns, getattr(fields.get(BADGE_DIFFUSE_MAP), "path", None), CAP_FOLDERS, (BC7_UNORM, BC7_SRGB))
        return BadgeDiffuse(data, normal, lo, hi, cutout, clc=True) if data is not None else None
    colour = _badge_vector(fields, CLC_COLOUR, 1)
    mask = _badge_texture(ns, fields, CLC_MASK, CLC_MASK_TILING, (BC4,)) if lerp_on else None
    if colour is None or (lerp_on and mask is None) or not (lerp_on or cutout):
        return None
    return BadgeDiffuse(colour, normal, lo, hi, cutout, mask=mask, clc=True)


def badge_diffuse(ns, material):
    """badge_ch1difnormglossao: t16.rgb/a or [0].rgb and t17.r, with optional t23.a."""
    if material.params.shader_name != "badge_ch1difnormglossao":
        return None
    fields = material.params.parameters
    mapped = getattr(fields.get(BASE_MAP), "value", None)
    if not isinstance(mapped, bool) or getattr(fields.get(DIFFUSE_MAP), "value", None) is not False:
        return None
    lerp_on = getattr(fields.get(LERP), "value", None)
    cutout = getattr(fields.get(USE_OPACITY), "value", None)
    if not isinstance(lerp_on, bool) or not isinstance(cutout, bool):
        return None
    endpoints = _badge_f0(fields, lerp_on=lerp_on)
    if endpoints is None:
        return None
    f0_lo, f0_hi = endpoints
    normal_data = None
    if cutout:
        folders = MANUFACTURER if mapped else CAP_FOLDERS
        normal_data = _badge_texture(ns, fields, BADGE_NORMAL_MAP, BADGE_NORMAL_TILING, (RGBA8_UNORM,), folders)
        if normal_data is None:
            return None
    if not mapped:
        # PS 139-143: [0] bypasses the texture clamp. Only the F0 lerp
        # consumes t17.r. Without either map there is no artwork to route.
        colour = _badge_vector(fields, BASE_COLOUR, 1)
        if colour is None or not (lerp_on or cutout):
            return None
        mask = _badge_texture(ns, fields, GLOSS, BADGE_GLOSS_TILING, (BC4, BC7_SRGB)) if lerp_on else None
        if lerp_on and mask is None:
            return None
        return BadgeDiffuse(colour, normal_data, f0_lo, f0_hi, cutout, mask=mask)
    diff_data = _badge_texture(ns, fields, BADGE_DIFFUSE_MAP, BADGE_DIFFUSE_TILING, (BC7_UNORM, BC7_SRGB), MANUFACTURER)
    if diff_data is None:
        return None
    return BadgeDiffuse(diff_data, normal_data, f0_lo, f0_hi, cutout)


def wheel_badge(ns, material):
    """Dispatch the newer FH4 wheel cutout/badge shaders without affecting legacy paths."""
    shader = material.params.shader_name
    if shader == "carpaint_standard":
        return paint_cutout(ns, material)
    if shader == "badge_simplemetal":
        return badge_metal(ns, material)
    if shader == "badge_ch1difnormglossao":
        return badge_diffuse(ns, material)
    if shader == CLC:
        return _clc_badge(ns, material.params.parameters)
    return None


@dataclass
class Emblem(carbin.SubSection):
    # Include the binding in section equality when comparing LF and LR.
    image: tuple[tuple[int, ...], bytes] | Badge | Diffuse | Embossed | PaintCutout | BadgeMetal | BadgeDiffuse


def _srgb(pixels, *, skip_mip0_alpha=False):
    h, w = pixels.shape[:2]
    result = bytearray(dds.dds_file(pixels, w, h, skip_mip0_alpha=skip_mip0_alpha))
    # DSF sRGB read, as in decals.pack.
    struct.pack_into("<I", result, 108, struct.unpack_from("<I", result, 108)[0] | 0x8000)
    return result


def _pack_diffuse(data):
    pixels = np.array(Image.open(io.BytesIO(data)).convert("RGBA"))
    # TXCH profile zero gives linear t17 RGB. DSF decodes the sRGB DDS
    # on sample. Alpha stays linear in both formats for the opacity ramp.
    if struct.unpack_from("<I", data, dds.DDS_HEADER_SIZE)[0] == BC7_UNORM:
        pixels[:, :, :3] = np.rint(255 * paint.encode_srgb(pixels[:, :, :3] / 255))
    return bytes(_srgb(pixels))


def _rgba8_alpha(data: bytes) -> np.ndarray:
    h, w = struct.unpack_from("<II", data, 12)
    return np.frombuffer(data, np.uint8, w * h * 4, BLOCK_START).reshape(h, w, 4)[:, :, 3]


def _pack_badge_metal(rgb: tuple[int, ...], normal: bytes) -> bytes:
    alpha = _rgba8_alpha(normal)
    h, w = alpha.shape
    pixels = np.empty((h, w, 4), np.uint8)
    pixels[:, :, :3] = rgb
    pixels[:, :, 3] = alpha
    return bytes(_srgb(pixels))


def _badge_inputs(binding: BadgeDiffuse):
    if isinstance(binding.diffuse, bytes):
        raw = np.array(Image.open(io.BytesIO(binding.diffuse)).convert("RGBA"))
        fmt = struct.unpack_from("<I", binding.diffuse, dds.DDS_HEADER_SIZE)[0]
        rgb = _SRGB_TO_LINEAR[raw[:, :, :3]] if fmt == BC7_SRGB else raw[:, :, :3] / 255.0
        # CH1 PS 137-138 clamps only t16.rgb. Lines 152-153 take the weight from t16.a.
        weight = raw[:, :, 3:4] / 255
        if binding.clc:
            # CLC PS 144-146 forces w = 1 with [7].y disabled.
            diffuse = np.minimum(rgb, 0.75)
            if binding.f0_lo is not None:
                diffuse *= weight
        else:
            diffuse = np.clip(rgb, 0.02, 0.75)
        return diffuse, weight, raw.shape[:2]
    colour = np.asarray(binding.diffuse)
    if binding.mask is None:
        return colour, None, _rgba8_alpha(binding.normal).shape
    mask = Image.open(io.BytesIO(binding.mask))
    if struct.unpack_from("<I", binding.mask, dds.DDS_HEADER_SIZE)[0] == BC7_SRGB:
        # The aftermarket t17 can be an sRGB colour map. PS 141
        # reads linear red, including when the same image also binds t16.
        mask = Image.fromarray(_SRGB_TO_LINEAR[np.asarray(mask.getchannel("R"))].astype(np.float32))
    else:
        mask = mask.convert("F").point(lambda x: x / 255)
    if binding.normal is not None:
        size = _rgba8_alpha(binding.normal).shape[::-1]
        if mask.size != size:
            mask = mask.resize(size, Image.Resampling.BILINEAR)
    weight = np.asarray(mask, dtype=np.float64)[:, :, None]
    return colour * weight if binding.clc else colour, weight, weight.shape[:2]


def _pack_badge_diffuse(binding: BadgeDiffuse, f0_dsf: float) -> bytes:
    diff_lin, weight, (h, w) = _badge_inputs(binding)
    # CH1 PS 1716-1727: normal-incidence linear reflectance
    # is R_fh4 = diff_lin * (1 - F0) + F0. Invert DSF FORZA_Decal's normal-incidence
    # reflectance R_dsf(A) = A * (1 - f0_dsf) + f0_dsf (decal_shaders.py, wheel_emblem
    # FresnelIndex=1.65) to recover the linear decal albedo A without lifting dielectrics.
    f0_hi = np.asarray(binding.f0_hi, dtype=np.float64)
    if binding.f0_lo is not None:
        f0 = np.asarray(binding.f0_lo, dtype=np.float64) * (1.0 - weight) + f0_hi * weight
    else:
        f0 = f0_hi
    r_fh4 = diff_lin * (1.0 - f0) + f0
    lin = np.clip((r_fh4 - f0_dsf) / (1.0 - f0_dsf), 0.0, 1.0)
    pixels = np.empty((h, w, 4), np.uint8)
    pixels[:, :, :3] = np.rint(255 * paint.encode_srgb(lin))
    if binding.normal is not None:
        alpha = _rgba8_alpha(binding.normal)
        if binding.clc:
            # CLC PS 768-770 expands normal.a from [0.3, 0.7].
            alpha = np.rint(np.clip((alpha.astype(float) - 0.3 * 255) * 2.5, 0, 255)).astype(np.uint8)
        if alpha.shape != (h, w):
            alpha = np.asarray(Image.fromarray(alpha).resize((w, h), Image.Resampling.BILINEAR))
        pixels[:, :, 3] = alpha
    else:
        pixels[:, :, 3] = 255
    return bytes(_srgb(pixels))


def _pack(rgb, data):
    mask = Image.open(io.BytesIO(data))
    w, h = mask.size
    pixels = np.empty((h, w, 4), np.uint8)
    pixels[:, :, :3] = rgb
    pixels[:, :, 3] = np.asarray(mask)
    result = _srgb(pixels, skip_mip0_alpha=True)
    # BC4 is the alpha half of a BC3 block. Keep the authored endpoints and indices.
    blocks = np.frombuffer(result, np.uint8, w * h, dds.DDS_HEADER_SIZE).reshape(-1, 16)
    blocks[:, :8] = np.frombuffer(data, np.uint8, w * h // 2, BLOCK_START).reshape(-1, 8)
    return bytes(result)


def _last_mip_scale(w, h):
    # _texture requires powers of two. dds_file stops before either
    # dimension would shrink below one four-texel compression block.
    return min(1 << (dds.DEFAULT_MIPS - 1), min(w, h) // 4)


def _embossed_layout(uv, w, h):
    """Keep the whole sheet's sampling grid at every mip (research/fh4-paint.md)."""
    scale = _last_mip_scale(w, h)
    block = 4 * scale
    # Translate the three packed corners together. The periodic shift
    # preserves gradients and _apply_layout records each triangle's offset.
    pixels = (uv - np.floor(uv[:, :1])) * (w, h)
    # Include both bilinear taps at the last mip. Align to complete BC3
    # blocks there so every box filter and every alpha palette sees the
    # same texels as on the original sheet, including at finer mips.
    lo = np.floor((pixels.min(axis=(0, 1)) - scale / 2) / block).astype(int) * block
    hi = np.ceil((pixels.max(axis=(0, 1)) + scale / 2) / block).astype(int) * block
    size = tuple(1 << (int(span) - 1).bit_length() for span in hi - lo)
    if size == (w, h):
        return None
    origin = np.minimum(lo, (w - size[0], h - size[1]))
    mapped = (pixels - origin) / size
    # A negative UV near zero can lose precision after translation.
    # In that case keep the original UVs and let DSF wrap the full sheet.
    if not np.array_equal(mapped.astype(np.float16), mapped):
        return None
    return *size, mapped, [(origin, size, (0, 0))]


def _crop(data, routes, *, embossed=False):
    """Copy whole BC4 blocks. Only two-colour badges allow wrapped islands."""
    from dsfforza.convert import decals

    h, w = struct.unpack_from("<II", data, 12)
    uv = np.concatenate([route.uv for route in routes])
    if embossed:
        # Round in the original binary16 UV space. Translating first
        # changes the rounding step and can flip even mip-zero cutouts.
        uv = uv.astype(np.float16).astype(np.float32)
        layout = _embossed_layout(uv, w, h)
    else:
        layout = decals._layout(uv, w, h)
    if layout is None:
        return data
    slices = [(route, route.selected) for route in routes]
    width, height, rects = decals._apply_layout(slices, uv, w, h, layout)
    src = np.frombuffer(data, "V8", w * h // 16, BLOCK_START).reshape(h // 4, w // 4)
    dst = np.zeros((height // 4, width // 4), "V8")
    for (x, y), (dx, dy), (u, v) in rects:
        xs = np.arange(x // 4, (x + dx) // 4) % (w // 4)
        ys = np.arange(y // 4, (y + dy) // 4) % (h // 4)
        dst[v // 4 : (v + dy) // 4, u // 4 : (u + dx) // 4] = src[ys[:, None], xs]
    header = dds.dds_header(width, height, 1, fourcc=b"DX10", linear_size=dst.nbytes)
    return header + data[dds.DDS_HEADER_SIZE : BLOCK_START] + dst.tobytes()


def _fits_one_tile_per_triangle(uv, w, h):
    # CH1 t16 uses s1 (LinearWrap) and FORZA_Decal wraps on both axes.
    # Check the same tile before and after packing. A triangle crossing
    # its boundary still needs separate treatment (research/fh4-paint.md).
    scale = _last_mip_scale(w, h)
    w, h = w // scale, h // scale
    tile = np.floor(uv[:, :1])
    local = uv - tile
    if not uv.size or (np.minimum(local, 1 - local) * (w, h) < 0.5).any():
        return False
    packed = uv.astype(np.float16).astype(np.float32) - tile
    return (np.minimum(packed, 1 - packed) * (w, h) >= 0.5).all()


def _embossed_draws(binding, draws):
    """Require every triangle in a draw to fit its own repeat of the mask."""
    h, w = struct.unpack_from("<II", binding.mask, 12)
    return {sid: (uv, lod) for sid, (uv, lod) in draws.items() if _fits_one_tile_per_triangle(uv, w, h)}


def _groups(artwork, sections, lods):
    groups = {}
    for section in sections:
        for sub in section.subsections:
            if not isinstance(sub, Emblem) or sub.lod not in lods or id(sub) in artwork.routes:
                continue
            uv = carbin.pool_arrays(section.vertices_for(sub))[3][sub.tri_array()]
            if not np.isfinite(uv).all():
                continue
            groups.setdefault(sub.image, {})[id(sub)] = (uv, sub.lod)
    for binding, draws in list(groups.items()):
        if isinstance(binding, Embossed):
            groups[binding] = _embossed_draws(binding, draws)
    return {binding: draws for binding, draws in groups.items() if draws}


# DSF encodes wheel positions as int16 / 4096 m (forza2dsf/materials.py,
# vertices.py). Vanilla wheel caps clear the rim purely in quantized int16
# geometry (0 vanilla MACOs set rs_zbias/rs_zslopebias, and Driver.exe
# 0x00BBC420 does not restore them; research/forza-decal-re.md §2.1).
_POS_SCALE = 4096.0
_DET_EPS = 1e-14
_CLIP_EPS = 1e-12
_AREA_EPS = 1e-12
_DEFAULT_FIT = (1.0, 1.0, 0.0, 0.0, 0.0)


def _clip_halfspace(poly, a: float, b: float, c: float):
    """Clip a 2D convex polygon to the closed half-space a + b*y + c*z >= 0."""
    if not poly:
        return []
    out = []
    n = len(poly)
    for i in range(n):
        y0, z0 = poly[i]
        y1, z1 = poly[(i + 1) % n]
        d0 = a + b * y0 + c * z0
        d1 = a + b * y1 + c * z1
        if d0 >= 0.0:
            out.append((y0, z0))
            if d1 < 0.0:
                t = d0 / (d0 - d1)
                out.append((y0 + t * (y1 - y0), z0 + t * (z1 - z0)))
        elif d1 >= 0.0:
            t = d0 / (d0 - d1)
            out.append((y0 + t * (y1 - y0), z0 + t * (z1 - z0)))
    return out


def _clip_tri(poly, tri2d):
    """Clip a 2D convex polygon against the three oriented edges of `tri2d` (3, 2)."""
    area2 = (tri2d[1, 0] - tri2d[0, 0]) * (tri2d[2, 1] - tri2d[0, 1]) - (tri2d[1, 1] - tri2d[0, 1]) * (
        tri2d[2, 0] - tri2d[0, 0]
    )
    if abs(area2) < _DET_EPS:
        return []
    sign = 1.0 if area2 > 0 else -1.0
    for i in range(3):
        ay, az = float(tri2d[i, 0]), float(tri2d[i, 1])
        by, bz = float(tri2d[(i + 1) % 3, 0]), float(tri2d[(i + 1) % 3, 1])
        dy, dz = by - ay, bz - az
        # Keep the interior half-space of the oriented triangle edge.
        poly = _clip_halfspace(poly, sign * (dz * ay - dy * az), -sign * dz, sign * dy)
        if not poly:
            return []
    return poly


def _poly_area(poly) -> float:
    if len(poly) < 3:
        return 0.0
    s = 0.0
    n = len(poly)
    for i in range(n):
        y0, z0 = poly[i]
        y1, z1 = poly[(i + 1) % n]
        s += y0 * z1 - y1 * z0
    return 0.5 * abs(s)


def _plane(tri):
    """Exact affine plane x = c0 + c1*y + c2*z through `tri` (3, 3), or None if edge-on."""
    y0, z0, x0 = float(tri[0, 1]), float(tri[0, 2]), float(tri[0, 0])
    y1, z1, x1 = float(tri[1, 1]), float(tri[1, 2]), float(tri[1, 0])
    y2, z2, x2 = float(tri[2, 1]), float(tri[2, 2]), float(tri[2, 0])
    det = (y1 - y0) * (z2 - z0) - (y2 - y0) * (z1 - z0)
    if abs(det) < _DET_EPS:
        return None
    inv = 1.0 / det
    c1 = ((x1 - x0) * (z2 - z0) - (x2 - x0) * (z1 - z0)) * inv
    c2 = ((y1 - y0) * (x2 - x0) - (y2 - y0) * (x1 - x0)) * inv
    return x0 - c1 * y0 - c2 * z0, c1, c2


def _transform_wheel_tris(pos: np.ndarray, tris_i: np.ndarray, fit: tuple[float, ...]):
    """Transform Forza wheel triangles into DSF wheel space (+x outward) and return (front_tris, ff_mask)."""
    sx, sr = float(fit[0]), float(fit[1])
    cx, cy, cz = (float(c) for c in fit[2:5]) if len(fit) >= 5 else (0.0, 0.0, 0.0)
    wp = np.empty_like(pos, dtype=np.float64)
    wp[:, 0] = -(pos[:, 0] - cx) * sx
    wp[:, 1] = (pos[:, 1] - cy) * sr
    wp[:, 2] = -(pos[:, 2] - cz) * sr
    tris = wp[tris_i]
    fn_x = (tris[:, 1, 1] - tris[:, 0, 1]) * (tris[:, 2, 2] - tris[:, 0, 2]) - (tris[:, 1, 2] - tris[:, 0, 2]) * (
        tris[:, 2, 1] - tris[:, 0, 1]
    )
    ff = fn_x > _CLIP_EPS
    return tris[ff], ff


def _alpha_mask(texture_dds: bytes) -> np.ndarray:
    w, h, raw = dds.decode_dds(texture_dds)
    # Match FORZA_Decal's clip(t.a - 0.5): 128/255 > 0.5 > 127/255.
    return np.frombuffer(raw, np.uint8).reshape(h, w, 4)[:, :, 3] >= 128


def _has_ink(poly, te: np.ndarray, euv_i: np.ndarray, alpha_pos: np.ndarray) -> bool:
    u_c = _plane(np.column_stack((euv_i[:, 0], te[:, 1], te[:, 2])))
    v_c = _plane(np.column_stack((euv_i[:, 1], te[:, 1], te[:, 2])))
    if u_c is None or v_c is None:
        return False
    us = [u_c[0] + u_c[1] * y + u_c[2] * z for y, z in poly]
    vs = [v_c[0] + v_c[1] * y + v_c[2] * z for y, z in poly]
    ah, aw = alpha_pos.shape
    xu0, xu1 = math.floor(min(us) * aw), math.floor(max(us) * aw)
    yv0, yv1 = math.floor(min(vs) * ah), math.floor(max(vs) * ah)
    cols = slice(None) if xu1 - xu0 + 1 >= aw else np.arange(xu0, xu1 + 1) % aw
    rows = slice(None) if yv1 - yv0 + 1 >= ah else np.arange(yv0, yv1 + 1) % ah
    patch = (
        alpha_pos[rows, :][:, cols]
        if isinstance(rows, slice) or isinstance(cols, slice)
        else alpha_pos[np.ix_(rows, cols)]
    )
    return bool(patch.any())


def _pair_inv_min(te, teq, tr, trq, pe, peq):
    """For a strictly-in-front source overlap T_E ∩ T_R, return (pinv, min_gq) if quantization
    flips or ties its depth order on T_E ∩ T_R ∩ T_Eq ∩ T_Rq, else None."""
    poly = _clip_tri([(float(te[k, 1]), float(te[k, 2])) for k in range(3)], tr[:, 1:])
    if len(poly) < 3:
        return None
    pr, prq = _plane(tr), _plane(trq)
    if pr is None or prq is None:
        return None
    da, db, dc = pe[0] - pr[0], pe[1] - pr[1], pe[2] - pr[2]
    # Require strictly positive source clearance across the entire overlap
    # so penetrating 3D edges and legitimately occluded layers stay untouched.
    if min(da + db * y + dc * z for y, z in poly) <= 0.0:
        return None
    poly = _clip_tri(poly, teq[:, 1:])
    poly = _clip_tri(poly, trq[:, 1:])
    if len(poly) < 3:
        return None
    qa, qb, qc = peq[0] - prq[0], peq[1] - prq[1], peq[2] - prq[2]
    pinv = _clip_halfspace(poly, -qa + _CLIP_EPS, -qb, -qc)
    if _poly_area(pinv) <= _AREA_EPS:
        return None
    return pinv, min(qa + qb * y + qc * z for y, z in pinv)


def _grid_steps(etris: np.ndarray, euv: np.ndarray, rtris: np.ndarray, texture_dds: bytes) -> int:
    """Minimum integer DSF position-grid steps (1/4096 m) along +x to restore strict outward
    ordering for every strictly-in-front source cutout overlap that inverts or ties after int16
    quantization (#984)."""
    if not len(etris) or not len(rtris):
        return 0
    eq = np.rint(etris * _POS_SCALE) / _POS_SCALE
    rq = np.rint(rtris * _POS_SCALE) / _POS_SCALE
    ry0 = np.minimum(rtris[:, :, 1].min(1), rq[:, :, 1].min(1))
    ry1 = np.maximum(rtris[:, :, 1].max(1), rq[:, :, 1].max(1))
    rz0 = np.minimum(rtris[:, :, 2].min(1), rq[:, :, 2].min(1))
    rz1 = np.maximum(rtris[:, :, 2].max(1), rq[:, :, 2].max(1))
    alpha_pos = None
    min_gq = math.inf
    for i in range(len(etris)):
        te, teq = etris[i], eq[i]
        ey0, ey1 = (
            min(float(te[:, 1].min()), float(teq[:, 1].min())),
            max(float(te[:, 1].max()), float(teq[:, 1].max())),
        )
        ez0, ez1 = (
            min(float(te[:, 2].min()), float(teq[:, 2].min())),
            max(float(te[:, 2].max()), float(teq[:, 2].max())),
        )
        cand = np.flatnonzero((ry1 >= ey0) & (ry0 <= ey1) & (rz1 >= ez0) & (rz0 <= ez1))
        if not len(cand):
            continue
        pe, peq = _plane(te), _plane(teq)
        if pe is None or peq is None:
            continue
        for j in cand:
            hit = _pair_inv_min(te, teq, rtris[j], rq[j], pe, peq)
            if hit is None:
                continue
            pinv, gq_min = hit
            if alpha_pos is None:
                alpha_pos = _alpha_mask(texture_dds)
            if _has_ink(pinv, te, euv[i], alpha_pos):
                min_gq = min(min_gq, gq_min)
    if not math.isfinite(min_gq):
        return 0
    return math.floor(max(0.0, -min_gq + _CLIP_EPS) * _POS_SCALE) + 1


def _shift_sub(section, sub_idx: int, fit: tuple[float, ...], steps: int) -> Emblem:
    """Append shifted vertices to the section's pool so every vertex of `sub` advances by exactly
    `steps` int16 quanta along DSF +x without mutating shared rim vertices."""
    sub = section.subsections[sub_idx]
    pool = section.vertices_for(sub)
    sx = float(fit[0])
    cx = float(fit[2]) if len(fit) >= 5 else 0.0
    used = list(dict.fromkeys(sub.indices))
    base = len(pool)
    remap = {i: base + j for j, i in enumerate(used)}
    for i in used:
        v = pool[i]
        x_dsf = -(v.position[0] - cx) * sx
        # Snap to the exact integer tick (rint + steps) so round-half-to-even
        # (both NumPy np.rint and C++ _accel std::nearbyint) advances by exact +steps
        # instead of 0 on odd .5 half-ticks or 2 on even .5 half-ticks.
        qx = float(np.rint(x_dsf * _POS_SCALE)) + steps
        x_new = cx - qx / (_POS_SCALE * sx)
        pool.append(replace(v, position=(x_new, v.position[1], v.position[2])))
    shifted = replace(sub, indices=[remap[i] for i in sub.indices])
    section.subsections[sub_idx] = shifted
    return shifted


def _rim_triangles(section, sub, fit: tuple[float, ...]) -> np.ndarray:
    from dsfforza.convert.forza2dsf.wheels import wheel_role

    chunks = []
    for other in section.subsections:
        if other is sub or other.lod != sub.lod or wheel_role(other.material) in (None, "tyre"):
            continue
        tris_i = other.tri_array()
        if not len(tris_i):
            continue
        pos = carbin.pool_arrays(section.vertices_for(other))[0]
        rtris, _ = _transform_wheel_tris(pos, tris_i, fit)
        if len(rtris):
            chunks.append(rtris)
    return np.concatenate(chunks, axis=0) if chunks else np.empty((0, 3, 3), dtype=np.float64)


def _clear_grid(artwork, sections, lods, fits) -> None:
    """Restore positive outward depth order on DSF's 1/4096 m grid for cutout wheel emblems (#984)."""
    from dsfforza.convert.forza2dsf.wheels import WHEEL_BLUR_SECTION

    seen = set()
    unique_sections = []
    for section in sections:
        if id(section) in seen or section.name == WHEEL_BLUR_SECTION:
            continue
        seen.add(id(section))
        unique_sections.append(section)

    replaced_ids = set()
    for section in unique_sections:
        fit = fits.get(id(section), _DEFAULT_FIT) if fits else _DEFAULT_FIT
        for idx, sub in enumerate(section.subsections):
            if not isinstance(sub, Emblem) or sub.lod not in lods:
                continue
            route = artwork.routes.get(id(sub))
            if route is None or artwork.materials[route.name][1].clip < 0:
                continue
            tris_i = sub.tri_array()
            if not len(tris_i):
                continue
            pos = carbin.pool_arrays(section.vertices_for(sub))[0]
            etris, ff = _transform_wheel_tris(pos, tris_i, fit)
            if not len(etris):
                continue
            rtris = _rim_triangles(section, sub, fit)
            steps = _grid_steps(etris, route.uv[ff], rtris, artwork.textures[route.name])
            if steps > 0:
                replaced_ids.add(id(sub))
                shifted = _shift_sub(section, idx, fit, steps)
                artwork.routes[id(shifted)] = route

    if replaced_ids:
        still_used = {id(sub) for s in unique_sections for sub in s.subsections}
        for old_id in replaced_ids - still_used:
            artwork.routes.pop(old_id, None)


def plan(artwork, sections, lods, *, fits=None):
    """Override only the sharp draw. Blur still samples the original rim swatch."""
    from dsfforza.convert import decals

    groups = _groups(artwork, sections, lods)
    if not groups:
        return
    # Install the existing cutouts first so their UIDs stay stable.
    spec = decals.spec("wheel_emblem", {})
    order = (tuple, Badge, Diffuse, Embossed, PaintCutout, BadgeMetal, BadgeDiffuse)

    def priority(binding):
        if isinstance(binding, BadgeDiffuse) and (binding.clc or not isinstance(binding.diffuse, bytes)):
            return len(order)
        return order.index(type(binding))

    for i, binding in enumerate(sorted(groups, key=priority)):
        opaque = isinstance(binding, Badge) or (isinstance(binding, (Diffuse, BadgeDiffuse)) and not binding.cutout)
        name = f"wheel_badge.{i}" if opaque else f"wheel_emblem.{i}"
        finish = replace(spec, clip=-1.0) if opaque else spec
        routes = []
        for sid, (uv, lod) in groups[binding].items():
            route = decals.Route(name, uv, np.ones(len(uv), bool), lod=lod)
            artwork.routes[sid] = route
            routes.append(route)
        if isinstance(binding, (Badge, Embossed)):
            mask = _crop(binding.mask, routes, embossed=isinstance(binding, Embossed))
            artwork.textures[name] = _pack(binding.rgb, mask)
            if isinstance(binding, Badge):
                # Alpha carries the colour weight.
                finish = replace(finish, tint=(*binding.tint, 0.0))
        elif isinstance(binding, Diffuse):
            # The FH4 ramp saturate((a - .3) * 2.5) crosses the DSF
            # half-alpha clip at exactly .5. Preserve a before filtering.
            artwork.textures[name] = _pack_diffuse(binding.texture)
        elif isinstance(binding, PaintCutout):
            artwork.textures[name] = _pack(binding.rgb, binding.mask)
        elif isinstance(binding, BadgeMetal):
            artwork.textures[name] = _pack_badge_metal(binding.rgb, binding.normal)
        elif isinstance(binding, BadgeDiffuse):
            artwork.textures[name] = _pack_badge_diffuse(binding, finish.gloss[2])
        else:
            artwork.textures[name] = _pack(*binding)
        artwork.materials[name] = (name, finish)
    _clear_grid(artwork, sections, lods, fits)
