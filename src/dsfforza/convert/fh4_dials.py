"""Periodic t16 windows for printed int_gauges faces. See research/fh4-dials.md."""

from dataclasses import dataclass

import numpy as np
from PIL import Image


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
