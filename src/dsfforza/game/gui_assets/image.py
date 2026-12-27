"""RGBA image primitives and mask geometry."""

from __future__ import annotations

import numpy as np

from dsfforza import _accel

# --- RGBA image helpers (bytearray, row-major) ----------------------------------------


class Image:
    def __init__(self, width: int, height: int, rgba=None, fill=(0, 0, 0, 0)):
        self.w, self.h = width, height
        self.px = bytearray(rgba) if rgba is not None else bytearray(bytes(fill) * (width * height))

    @classmethod
    def from_array(cls, rgba) -> Image:
        """From an (h, w, 4) uint8 array."""
        h, w = rgba.shape[:2]
        return cls(w, h, np.ascontiguousarray(rgba, dtype=np.uint8).tobytes())

    def array(self):
        """(h, w, 4) uint8 view of the pixels (writes go to the image)."""
        return np.frombuffer(self.px, np.uint8).reshape(self.h, self.w, 4)

    def crop(self, x0: int, y0: int, x1: int, y1: int) -> Image:
        return Image.from_array(self.array()[y0:y1, x0:x1])

    def bbox(self, threshold: int = 8, region=None) -> tuple[int, int, int, int] | None:
        x0, y0, x1, y1 = region or (0, 0, self.w, self.h)
        hit = self.array()[y0:y1, x0:x1, 3] > threshold
        ys, xs = np.flatnonzero(hit.any(axis=1)), np.flatnonzero(hit.any(axis=0))
        if not len(ys):
            return None
        return (x0 + int(xs[0]), y0 + int(ys[0]), x0 + int(xs[-1]) + 1, y0 + int(ys[-1]) + 1)

    def flip_h(self) -> Image:
        return Image.from_array(self.array()[:, ::-1])

    def resize(self, width: int, height: int) -> Image:
        """Area-average resample with alpha weighting (for shrinking): each output
        pixel averages the source area it covers, colours weighted by alpha."""
        fast = _accel.image_resize(self.array(), width, height)
        if fast is not None:
            return Image.from_array(fast)
        wy, wx = _area_weights(self.h, height), _area_weights(self.w, width)
        src = self.array().astype(np.float64)
        a = src[..., 3]
        acc_a = wy @ a @ wx.T
        acc = np.stack([wy @ (src[..., c] * a) @ wx.T for c in range(3)], axis=-1)
        total = wy.sum(axis=1)[:, None] * wx.sum(axis=1)[None]
        out = np.zeros((height, width, 4), np.uint8)
        rgb = np.minimum(255, np.floor(acc / np.where(acc_a > 0, acc_a, 1)[..., None] + 0.5))
        out[..., :3] = np.where((acc_a > 0)[..., None], rgb, 0)
        out[..., 3] = np.minimum(255, np.floor(acc_a / np.maximum(total, 1e-9) + 0.5))
        return Image.from_array(out)

    def fit(self, max_w: int, max_h: int) -> Image:
        scale = min(max_w / self.w, max_h / self.h)
        return self.resize(max(1, round(self.w * scale)), max(1, round(self.h * scale)))

    def paste(self, other: Image, left: int, top: int) -> None:
        """Alpha-composite `other` over this image (both straight alpha)."""
        x0, y0 = max(0, left), max(0, top)
        x1, y1 = min(self.w, left + other.w), min(self.h, top + other.h)
        if x0 >= x1 or y0 >= y1:
            return
        src_u8 = other.array()[y0 - top : y1 - top, x0 - left : x1 - left]
        dst = self.array()[y0:y1, x0:x1]
        sa = src_u8[..., 3]
        opaque = sa == 255
        if opaque.any():
            dst[opaque] = src_u8[opaque]
        partial = (sa > 0) & ~opaque
        if not partial.any():
            return
        s = src_u8[partial].astype(np.float64)
        d = dst[partial]
        a = s[:, 3] / 255
        b = d[:, 3] / 255
        out_a = a + b * (1 - a)
        rgb = (s[:, :3] * a[:, None] + d[:, :3] * (b * (1 - a))[:, None]) / out_a[:, None]
        out_px = np.empty((len(s), 4), dtype=np.uint8)
        out_px[:, :3] = np.floor(rgb + 0.5)
        out_px[:, 3] = np.floor(out_a * 255 + 0.5)
        dst[partial] = out_px


def _area_weights(size: int, out: int):
    """(out, size) matrix: how much of source cell j output cell i covers."""
    edges = np.arange(out + 1) * (size / out)
    lo, hi = edges[:-1, None], edges[1:, None]
    j = np.arange(size)[None]
    return np.clip(np.minimum(hi, j + 1) - np.maximum(lo, j), 0, None)


def _mask_box(mask) -> tuple[int, int, int, int] | None:
    ys, xs = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    return (int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1) if len(ys) else None


def _rescale(mask, width: int, height: int):
    """Nearest-neighbour resize of a bool mask."""
    ys = (np.arange(height) + 0.5) * mask.shape[0] / height
    xs = (np.arange(width) + 0.5) * mask.shape[1] / width
    return mask[ys.astype(int)][:, xs.astype(int)]
