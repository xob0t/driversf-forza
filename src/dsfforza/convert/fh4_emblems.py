"""Stock FH4 wheel cutouts and two-colour caps. See research/fh4-paint.md."""

import io
import math
import struct
from dataclasses import dataclass, replace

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

# m_ch2normglossalphaemissiveCarLightScenario.pc.pso. [1], [2] and
# the emission switch retain the same hashes as the CH1 program.
FIRST = 2434032491  # [0]
CH2_TILING = (2964886654, 3436818853)  # [8].xy
CH2_DIFFUSE = 1870714593  # [13].y
CH2_LERP = 582772019  # [13].z
CH2_OPACITY = 2680666280  # [15].x
GLOSS = 2837404023  # t17.r
BC4_START = dds.DDS_HEADER_SIZE + 20  # DDS_HEADER_DXT10

# Stock manufacturer art only. The same slot also binds screws, local
# symbol sheets and even the library's CH_1 placeholder.
MANUFACTURER = tuple(
    f"game:/media/cars/_library/textures/{kind}/swatches/" for kind in ("mfr", "mfr_model", "mfr_trimlevel")
)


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


def _mask(ns, path, folders):
    if not path or not path.replace("\\", "/").casefold().startswith(folders):
        return None
    try:
        texture = ns["Texture"].from_path(path)
    except KeyError:
        return None
    if texture is None:
        return None
    data = texture.buffer
    # DDS_HEADER_DXT10.dxgiFormat = DXGI_FORMAT_BC4_UNORM.
    if data[:4] != b"DDS " or data[84:88] != b"DX10" or data[128:132] != struct.pack("<I", 80):
        return None
    h, w = struct.unpack_from("<II", data, 12)
    # The DSF mip path needs powers of two and complete 4x4 BC4 blocks.
    if any(d < 4 or d & (d - 1) for d in (w, h)) or len(data) < BC4_START + w * h // 2:
        return None
    return bytes(data)


def image(ns, material):
    if material.params.shader_name != "m_ch1normglossalphaemissive":
        return None
    fields = material.params.parameters
    if any(getattr(fields.get(k), "value", None) is not False for k in (DIFFUSE_MAP, LERP, EMISSION)):
        return None
    if getattr(fields.get(USE_OPACITY), "value", None) is not True:
        return None
    if getattr(fields.get(TILING), "value", None) != (1, 1):
        return None
    colour, scale = fields.get(COLOUR), fields.get(MULTIPLIER)
    if not colour or colour.type != 1 or not scale or scale.type != 0:
        return None
    data = _mask(ns, getattr(fields.get(OPACITY), "path", None), MANUFACTURER)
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
    data = _mask(ns, getattr(fields.get(GLOSS), "path", None), "game:/media/cars/_library/textures/roughness/swatches/")
    if data is None:
        return None
    rgb = tuple(round(paint.linear_to_srgb(x) * 255) for x in b)
    return Badge(rgb, data, tuple(x / y for x, y in zip(a, b, strict=True)), tiling)


@dataclass
class Emblem(carbin.SubSection):
    # Include the binding in section equality when comparing LF and LR.
    image: tuple[tuple[int, ...], bytes] | Badge


def _pack(rgb, data):
    mask = Image.open(io.BytesIO(data))
    w, h = mask.size
    pixels = np.empty((h, w, 4), np.uint8)
    pixels[:, :, :3] = rgb
    pixels[:, :, 3] = np.asarray(mask)
    result = bytearray(dds.dds_file(pixels, w, h, skip_mip0_alpha=True))
    # DSF sRGB read, as in decals.pack. A BC4 block is exactly the alpha
    # half of a BC3 block. Keep the authored endpoints and indices.
    struct.pack_into("<I", result, 108, struct.unpack_from("<I", result, 108)[0] | 0x8000)
    blocks = np.frombuffer(result, np.uint8, w * h, dds.DDS_HEADER_SIZE).reshape(-1, 16)
    blocks[:, :8] = np.frombuffer(data, np.uint8, w * h // 2, BC4_START).reshape(-1, 8)
    return bytes(result)


def _crop(data, routes):
    """Use the decal packer's wrapped UV islands and copy whole BC4 blocks."""
    from dsfforza.convert import decals

    h, w = struct.unpack_from("<II", data, 12)
    uv = np.concatenate([route.uv for route in routes])
    layout = decals._layout(uv, w, h)
    if layout is None:
        return data
    slices = [(route, route.selected) for route in routes]
    width, height, rects = decals._apply_layout(slices, uv, w, h, layout)
    src = np.frombuffer(data, "V8", w * h // 16, BC4_START).reshape(h // 4, w // 4)
    dst = np.zeros((height // 4, width // 4), "V8")
    for (x, y), (dx, dy), (u, v) in rects:
        xs = np.arange(x // 4, (x + dx) // 4) % (w // 4)
        ys = np.arange(y // 4, (y + dy) // 4) % (h // 4)
        dst[v // 4 : (v + dy) // 4, u // 4 : (u + dx) // 4] = src[ys[:, None], xs]
    header = dds.dds_header(width, height, 1, fourcc=b"DX10", linear_size=dst.nbytes)
    return header + data[dds.DDS_HEADER_SIZE : BC4_START] + dst.tobytes()


def plan(artwork, sections, lods):
    """Override only the sharp draw. Blur still samples the original rim swatch."""
    from dsfforza.convert import decals

    groups = {}
    for section in sections:
        for sub in section.subsections:
            if not isinstance(sub, Emblem) or sub.lod not in lods or id(sub) in artwork.routes:
                continue
            uv = carbin.pool_arrays(section.vertices_for(sub))[3][sub.tri_array()]
            groups.setdefault(sub.image, {})[id(sub)] = (uv, sub.lod)
    if not groups:
        return
    # Install the existing cutouts first so their UIDs stay stable.
    spec = decals.spec("wheel_emblem", {})
    for i, binding in enumerate(sorted(groups, key=lambda b: isinstance(b, Badge))):
        name = f"wheel_badge.{i}" if isinstance(binding, Badge) else f"wheel_emblem.{i}"
        routes = []
        for sid, (uv, lod) in groups[binding].items():
            route = decals.Route(name, uv, np.ones(len(uv), bool), lod=lod)
            artwork.routes[sid] = route
            routes.append(route)
        if isinstance(binding, Badge):
            artwork.textures[name] = _pack(binding.rgb, _crop(binding.mask, routes))
            # Alpha carries the colour weight. Use the opaque depth passes.
            artwork.materials[name] = (name, replace(spec, clip=-1.0, tint=(*binding.tint, 0.0)))
        else:
            artwork.textures[name] = _pack(*binding)
            artwork.materials[name] = (name, spec)
