"""Stock FH4 wheel_emblem cutouts. See research/fh4-paint.md."""

import io
import struct
from dataclasses import dataclass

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

# Stock manufacturer art only. The same slot also binds screws, local
# symbol sheets and even the library's CH_1 placeholder.
MANUFACTURER = tuple(
    f"game:/media/cars/_library/textures/{kind}/swatches/" for kind in ("mfr", "mfr_model", "mfr_trimlevel")
)


def bind(ns):
    """Retain just the vector skipped by the pinned reader on this path."""
    parameter = ns["ShaderParameter"]
    original = parameter.deserialize

    def deserialize(self, stream):
        original(self, stream)
        if self.type == 0 and self.hash == MULTIPLIER:
            end = stream.tell()
            self.value = struct.unpack("<4f", stream[end - 16 : end])

    parameter.deserialize = deserialize


def _mask(ns, path):
    if not path or not path.replace("\\", "/").casefold().startswith(MANUFACTURER):
        return None
    try:
        texture = ns["Texture"].from_path(path)
    except KeyError:
        return None
    if texture is None:
        return None
    data = texture.buffer
    # DDS_HEADER_DXT10.dxgiFormat = DXGI_FORMAT_BC4_UNORM.
    if data[84:88] != b"DX10" or data[128:132] != struct.pack("<I", 80):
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
    data = _mask(ns, getattr(fields.get(OPACITY), "path", None))
    if data is None:
        return None
    rgb = tuple(
        round(paint.linear_to_srgb(a * b) * 255) for a, b in zip(colour.value[:3], scale.value[:3], strict=True)
    )
    return rgb, data


@dataclass
class Emblem(carbin.SubSection):
    # Include the binding in section equality when comparing LF and LR.
    image: tuple[tuple[int, ...], bytes]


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
    blocks[:, :8] = np.frombuffer(data, np.uint8, w * h // 2, dds.DDS_HEADER_SIZE + 20).reshape(-1, 8)
    return bytes(result)


def plan(artwork, sections, lods):
    """Override only the sharp draw. Blur still samples the original rim swatch."""
    from dsfforza.convert import decals

    names = {}
    for section in sections:
        for sub in section.subsections:
            if not isinstance(sub, Emblem) or sub.lod not in lods or id(sub) in artwork.routes:
                continue
            if sub.image not in names:
                name = names[sub.image] = f"wheel_emblem.{len(names)}"
                artwork.textures[name] = _pack(*sub.image)
                artwork.materials[name] = (name, decals.spec("wheel_emblem", {}))
            uv = carbin.pool_arrays(section.vertices_for(sub))[3][sub.tri_array()]
            artwork.routes[id(sub)] = decals.Route(names[sub.image], uv, np.ones(len(uv), bool), lod=sub.lod)
