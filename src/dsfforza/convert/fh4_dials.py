"""Daytime t16 artwork for int_gauges faces. See research/fh4-dials.md."""

import io
import struct
from dataclasses import dataclass

import numpy as np
from PIL import Image

from dsfforza.convert import paint


def decode_face(data, capacity):
    """Decode the complete native t16 base level with the t17 controller off."""
    from dsfforza.convert.dsf_materials import PAINT_THROUGH_ALPHA

    # DDS magic, 124-byte header and 20-byte DDS_HEADER_DXT10. The reader
    # maps TXCH encoding 0/9 and colour profile 0/1 to these DXGI formats.
    if len(data) < 148 or data[:4] != b"DDS " or data[84:88] != b"DX10":
        return None
    fmt = struct.unpack_from("<I", data, 128)[0]
    h, w = struct.unpack_from("<II", data, 12)
    if fmt not in (71, 72, 98, 99) or not 0 < w <= capacity[0] or not 0 < h <= capacity[1]:
        return None
    # Each 4x4 block is 8 bytes for BC1 or 16 for BC7.
    block_bytes = 8 if fmt in (71, 72) else 16
    if w % 4 or h % 4 or len(data) < 148 + (w // 4) * (h // 4) * block_bytes:
        return None
    if fmt == 72:
        # Pillow needs the BC1_UNORM tag to return the stored sRGB bytes.
        data = bytearray(data)
        struct.pack_into("<I", data, 128, 71)
    image = Image.open(io.BytesIO(data)).convert("RGBA")
    if image.getextrema()[3][0] < PAINT_THROUGH_ALPHA:
        return None
    # The PS clamps in linear light. Encode for DSF's sRGB sampler and
    # preserve t16.a independently, including BC1 three-colour blocks.
    linear = [paint.srgb_to_linear(i / 255) if fmt in (72, 99) else i / 255 for i in range(256)]
    rgb = [round(255 * paint.linear_to_srgb(min(0.75, max(0.001, x)))) for x in linear]
    return image.point(rgb * 3 + list(range(256)))


@dataclass(frozen=True)
class GaugeWindow:
    source_size: tuple[int, int]
    origin: tuple[int, int]
    size: tuple[int, int]

    def repeat(self, image):
        # Repeat texels, never individual vertex UVs. A triangle can cross
        # a seam or span several copies of the same source texel.
        x, y = self.origin
        w, h = self.size
        cols = np.arange(x, x + w) % image.width
        rows = np.arange(y, y + h) % image.height
        return Image.fromarray(np.asarray(image)[np.ix_(rows, cols)])

    def pixels(self, uv):
        # The reader flipped V after applying the mesh transform.
        return (uv * (1, -1) + (0, 1)) * self.source_size - self.origin


def gauge_window(model, mesh, source_size, capacity):
    """Bound the whole TEXCOORD0 domain without clipping or rescaling."""
    from dsfforza.convert.dsf_materials import ALIGN, PAD

    uv = model.vertex_layouts[mesh.vertex_layout_id].elements.get("TEXCOORD0")
    if getattr(uv, "format", None) != 35 or not mesh.uv_transforms or mesh.uv_transforms[0] is None:
        return None
    # DXGI 35 is R16G16_UNORM. The VS expands each axis to offset + scale * [0, 1].
    transform = np.asarray(mesh.uv_transforms[0], dtype=float)
    if transform.shape != (2, 2) or not np.isfinite(transform).all():
        return None
    offset, scale = transform.T
    ends = np.array([offset, offset + scale]) * source_size
    # At native scale _find_regions_arr adds one texel outside floor/ceil,
    # _pack adds PAD at both ends and rounds the right/bottom out to ALIGN.
    # Include their source data even for regions split within the face.
    low, high = ends.min(0), ends.max(0)
    before, after = 1 + PAD, 1 + PAD + ALIGN - 1
    lo = np.floor((low - before) / ALIGN) * ALIGN
    hi = np.ceil((high + after) / ALIGN) * ALIGN
    if not ((low - lo >= before) & (hi - high >= after) & (hi - lo <= capacity)).all():
        return None
    return GaugeWindow(source_size, tuple(map(int, lo)), tuple(map(int, hi - lo)))
