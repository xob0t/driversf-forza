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
PAINT_DIFFUSE = 3165326196  # t17, unlike the CH1/CH2 programs above
PAINT_SCALE = 1948413061  # [9].x
PAINT_OPACITY = 3780761211  # [16].x
BC4, BC7_UNORM, BC7_SRGB = 80, 98, 99  # DDS_HEADER_DXT10.dxgiFormat
BLOCK_START = dds.DDS_HEADER_SIZE + 20  # DDS_HEADER_DXT10

# Restrict each slot to its supported library. It can also bind screws, local
# symbol sheets and even the library's CH_1 placeholder.
MANUFACTURER = tuple(
    f"game:/media/cars/_library/textures/{kind}/swatches/" for kind in ("mfr", "mfr_model", "mfr_trimlevel")
)
AMW_BADGES = "game:/media/cars/_library/textures/amw_badges/swatches/"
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
    # The DSF mip path needs powers of two and complete 4x4 blocks.
    block_bytes = 8 if fmt == BC4 else 16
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


@dataclass
class Emblem(carbin.SubSection):
    # Include the binding in section equality when comparing LF and LR.
    image: tuple[tuple[int, ...], bytes] | Badge | Diffuse | Embossed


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


def plan(artwork, sections, lods):
    """Override only the sharp draw. Blur still samples the original rim swatch."""
    from dsfforza.convert import decals

    groups = _groups(artwork, sections, lods)
    if not groups:
        return
    # Install the existing cutouts first so their UIDs stay stable.
    spec = decals.spec("wheel_emblem", {})
    order = (tuple, Badge, Diffuse, Embossed)
    for i, binding in enumerate(sorted(groups, key=lambda b: order.index(type(b)))):
        opaque = isinstance(binding, Badge) or (isinstance(binding, Diffuse) and not binding.cutout)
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
        else:
            artwork.textures[name] = _pack(*binding)
        artwork.materials[name] = (name, finish)
