"""Texture sampling and linear base colours for studio and physical shading."""

from __future__ import annotations

import numpy as np

from dsfforza.game.car_render.model import PAINT_KINDS, Material, _srgb_to_linear

_U8_F32 = (np.arange(256, dtype=np.float32) / 255).astype(np.float32)
_U8_SRGB_LIN = _srgb_to_linear(_U8_F32).astype(np.float32)


def _sample_raw(tex: np.ndarray, uv: np.ndarray) -> np.ndarray:
    h, w = tex.shape[:2]
    x = np.clip(((uv[:, 0] % 1) * w).astype(np.int64), 0, w - 1)
    y = np.clip(((uv[:, 1] % 1) * h).astype(np.int64), 0, h - 1)
    return tex[y, x]


def _sample_clamp(tex: np.ndarray, uv: np.ndarray) -> np.ndarray:
    h, w = tex.shape[:2]
    x = np.clip((np.clip(uv[:, 0], 0.0, 1.0) * w).astype(np.int64), 0, w - 1)
    y = np.clip((np.clip(uv[:, 1], 0.0, 1.0) * h).astype(np.int64), 0, h - 1)
    vals = tex[y, x]
    return _U8_F32[vals] if vals.dtype == np.uint8 else vals


def _sample(tex: np.ndarray, uv: np.ndarray) -> np.ndarray:
    vals = _sample_raw(tex, uv)
    return _U8_F32[vals] if vals.dtype == np.uint8 else vals


def _base_u8(mat: Material, raw: np.ndarray, colour: np.ndarray, n: int) -> np.ndarray:
    """Bit-exact fast path of `_base` for raw uint8 texels via `_U8_SRGB_LIN` / `_U8_F32`."""
    if mat.kind in PAINT_KINDS:
        return _U8_SRGB_LIN[raw[:, 0:1]] * (1 + (colour - 1) * _U8_F32[raw[:, 2:3]])
    if mat.packed:
        return np.repeat(_U8_SRGB_LIN[raw[:, 0:1]], 3, axis=1)
    if mat.kind not in ("chrome",):
        return _U8_SRGB_LIN[raw[:, :3]]
    return np.broadcast_to(mat.colour, (n, 3))


def _base(mat: Material, t: np.ndarray | None, colour: np.ndarray, n: int) -> np.ndarray:
    """Linear base colour of n points of a material (t: their texels, or None)."""
    if mat.kind in PAINT_KINDS:
        if t is not None:
            return _srgb_to_linear(t[:, 0:1]) * (1 + (colour - 1) * t[:, 2:3])
        return colour
    if mat.packed and t is not None:
        return np.repeat(_srgb_to_linear(t[:, 0:1]), 3, axis=1)
    if t is not None and mat.kind not in ("chrome",):
        return _srgb_to_linear(t[:, :3])
    return np.broadcast_to(mat.colour, (n, 3))
