"""DDS / DXT1 / DXT5 binary codec and mipmap generator."""

from __future__ import annotations

import struct

import numpy as np

DDS_HEADER_SIZE = 128
DEFAULT_MIPS = 4


_CHUNK_BLOCKS = 16384  # ~2-5 MiB working set per chunk (L3-resident, avoids >400 MiB peaks on 2048x2048)
_SHIFT_2 = (2 * np.arange(16, dtype=np.int32))[None, :]
_SHIFT_3 = (3 * np.arange(16, dtype=np.int64))[None, :]
_ALPHA_K = np.arange(1, 7, dtype=np.int32)
_CH3 = np.arange(3, dtype=np.int32)[None, :]


def _blocks(rgba: bytes | bytearray, width: int, height: int) -> np.ndarray:
    """RGBA8 (width, height multiples of 4) as (blocks, 16 texels, 4) uint8, blocks row-major."""
    px = np.frombuffer(rgba, dtype=np.uint8, count=width * height * 4).reshape(height // 4, 4, width // 4, 4, 4)
    return px.transpose(0, 2, 1, 3, 4).reshape(-1, 16, 4)


def _colour_blocks_chunk(px: np.ndarray) -> np.ndarray:
    """One chunk of DXT1 colour blocks (px: (n, 16, 3) uint8 or int): (n, 8) uint8."""
    px = np.asarray(px, dtype=np.int32)
    n = len(px)
    lo, hi = px.min(axis=1), px.max(axis=1)
    axis = (hi - lo).argmax(axis=1)  # the first widest channel, as max(range(3), key=...)
    rows = np.arange(n)
    # 16 * cov(axis, c) = 16 * sum(x_axis * x_c) - sum(x_axis) * sum(x_c): exact in int32,
    # identical sign to float64 covariance (every term is an integer / 256).
    sums = px.sum(axis=1)  # (n, 3)
    ax_px = px[rows, :, axis]  # (n, 16)
    cov16 = 16 * (ax_px[:, :, None] * px).sum(axis=1) - sums[rows, axis][:, None] * sums
    flip = (cov16 < 0) & (axis[:, None] != _CH3)
    e0, e1 = np.where(flip, lo, hi), np.where(flip, hi, lo)
    inset = (e0 - e1) / 16.0
    e0 = np.clip(np.rint(e0 - inset), 0, 255).astype(np.int32)  # round(): half to even, as np.rint
    e1 = np.clip(np.rint(e1 + inset), 0, 255).astype(np.int32)

    c0 = (e0[:, 0] * 31 + 127) // 255 << 11 | (e0[:, 1] * 63 + 127) // 255 << 5 | (e0[:, 2] * 31 + 127) // 255
    c1 = (e1[:, 0] * 31 + 127) // 255 << 11 | (e1[:, 1] * 63 + 127) // 255 << 5 | (e1[:, 2] * 31 + 127) // 255
    c0, c1 = np.maximum(c0, c1), np.minimum(c0, c1)

    def x565(c: np.ndarray) -> np.ndarray:
        r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
        return np.stack(((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)), axis=1)

    p0, p1 = x565(c0), x565(c1)
    pal = np.stack((p0, p1, (2 * p0 + p1) // 3, (p0 + 2 * p1) // 3), axis=1)  # (n, 4, 3)
    d = px[:, :, 0:1] - pal[:, None, :, 0]
    dist = d * d
    d = px[:, :, 1:2] - pal[:, None, :, 1]
    dist += d * d
    d = px[:, :, 2:3] - pal[:, None, :, 2]
    dist += d * d
    best = dist.argmin(axis=2).astype(np.int32)  # the first nearest, as min(range(4), key=...)
    bits = (best << _SHIFT_2).sum(axis=1)
    bits = np.where(c0 == c1, 0, bits)
    out = np.empty((n, 8), dtype=np.uint8)
    out[:, 0] = c0 & 0xFF
    out[:, 1] = (c0 >> 8) & 0xFF
    out[:, 2] = c1 & 0xFF
    out[:, 3] = (c1 >> 8) & 0xFF
    out[:, 4] = bits & 0xFF
    out[:, 5] = (bits >> 8) & 0xFF
    out[:, 6] = (bits >> 16) & 0xFF
    out[:, 7] = (bits >> 24) & 0xFF
    return out


def _colour_blocks(px) -> np.ndarray:
    """DXT1 colour blocks (px: (blocks, 16, 3) ints): (blocks, 8) uint8, the same bytes as the
    per-block reference in tests/test_speed_dds.py."""
    from dsfforza import _accel

    fast = _accel.dds_colour_blocks(px)
    if fast is not None:
        return fast
    n = len(px)
    if n <= _CHUNK_BLOCKS:
        return _colour_blocks_chunk(px)
    out = np.empty((n, 8), dtype=np.uint8)
    for start in range(0, n, _CHUNK_BLOCKS):
        end = min(start + _CHUNK_BLOCKS, n)
        out[start:end] = _colour_blocks_chunk(px[start:end])
    return out


def _alpha_blocks_chunk(alpha: np.ndarray) -> np.ndarray:
    """One chunk of DXT5 alpha blocks (alpha: (n, 16) uint8 or int): (n, 8) uint8."""
    alpha = np.asarray(alpha, dtype=np.int32)
    n = len(alpha)
    a0, a1 = alpha.max(axis=1), alpha.min(axis=1)
    pal = np.concatenate(
        (a0[:, None], a1[:, None], ((7 - _ALPHA_K) * a0[:, None] + _ALPHA_K * a1[:, None]) // 7), axis=1
    )
    best = np.abs(alpha[:, :, None] - pal[:, None, :]).argmin(axis=2).astype(np.int64)  # the first nearest
    bits = (best << _SHIFT_3).sum(axis=1)
    bits = np.where(a0 == a1, 0, bits)
    out = np.empty((n, 8), dtype=np.uint8)
    out[:, 0], out[:, 1] = a0, a1
    for i in range(6):
        out[:, 2 + i] = (bits >> (8 * i)) & 0xFF
    return out


def _alpha_blocks(alpha) -> np.ndarray:
    """DXT5 alpha blocks (alpha: (blocks, 16) ints): (blocks, 8) uint8, the same bytes as the
    per-block reference in tests/test_speed_dds.py."""
    from dsfforza import _accel

    fast = _accel.dds_alpha_blocks(alpha)
    if fast is not None:
        return fast
    n = len(alpha)
    if n <= _CHUNK_BLOCKS:
        return _alpha_blocks_chunk(alpha)
    out = np.empty((n, 8), dtype=np.uint8)
    for start in range(0, n, _CHUNK_BLOCKS):
        end = min(start + _CHUNK_BLOCKS, n)
        out[start:end] = _alpha_blocks_chunk(alpha[start:end])
    return out


def encode_dxt5(rgba: bytes | bytearray, width: int, height: int) -> bytes:
    """Encode RGBA8 (width, height multiples of 4) as DXT5 blocks, row-major
    (an alpha block and a colour block each)."""
    from dsfforza import _accel

    fast = _accel.dds_encode_dxt5(rgba, width, height)
    if fast is not None:
        return fast
    px = _blocks(rgba, width, height)
    n = len(px)
    if n <= _CHUNK_BLOCKS:
        return np.concatenate((_alpha_blocks_chunk(px[:, :, 3]), _colour_blocks_chunk(px[:, :, :3])), axis=1).tobytes()
    out = np.empty((n, 16), dtype=np.uint8)
    for start in range(0, n, _CHUNK_BLOCKS):
        end = min(start + _CHUNK_BLOCKS, n)
        chunk = px[start:end]
        out[start:end, :8] = _alpha_blocks_chunk(chunk[:, :, 3])
        out[start:end, 8:] = _colour_blocks_chunk(chunk[:, :, :3])
    return out.tobytes()


def encode_dxt1(rgba: bytes | bytearray, width: int, height: int) -> bytes:
    """Encode RGB of RGBA8 as opaque DXT1 blocks (four-colour mode only;
    alpha is dropped). Vanilla interior entries ship DXT1 textures too."""
    from dsfforza import _accel

    fast = _accel.dds_encode_dxt1(rgba, width, height)
    if fast is not None:
        return fast
    return _colour_blocks(_blocks(rgba, width, height)[:, :, :3]).tobytes()


def downsample(rgba: bytes | bytearray, width: int, height: int) -> tuple[bytearray, int, int]:
    """2x2 box filter."""
    w2, h2 = max(1, width // 2), max(1, height // 2)
    if width < 2 or height < 2:  # a one-texel row or column: clamp neighbour indices
        out = bytearray(w2 * h2 * 4)
        for y in range(h2):
            r0 = (2 * y) * width * 4
            r1 = min(2 * y + 1, height - 1) * width * 4
            for x in range(w2):
                x0 = (2 * x) * 4
                x1 = min(2 * x + 1, width - 1) * 4
                a0, a1, b0, b1 = r0 + x0, r0 + x1, r1 + x0, r1 + x1
                o = (y * w2 + x) * 4
                for c in range(4):
                    out[o + c] = (rgba[a0 + c] + rgba[a1 + c] + rgba[b0 + c] + rgba[b1 + c] + 2) // 4
        return out, w2, h2
    from dsfforza import _accel

    fast = _accel.dds_downsample_rgba(rgba, width, height)
    if fast is not None:
        return fast
    px = np.frombuffer(rgba, dtype=np.uint8, count=width * height * 4).reshape(height, width, 4)
    px = px[: 2 * h2, : 2 * w2].astype(np.uint16)
    out = (px[0::2, 0::2] + px[0::2, 1::2] + px[1::2, 0::2] + px[1::2, 1::2] + 2) // 4
    return bytearray(out.astype(np.uint8).tobytes()), w2, h2


def dds_header(
    width: int,
    height: int,
    mips: int,
    template: bytes | None = None,
    fourcc: bytes = b"DXT5",
    *,
    flags: int = 0xA1007,
    caps: int = 0x401008,
    linear_size: int | None = None,
) -> bytes:
    """A DXT5 (or DXT1) DDS header; copies ``template`` (e.g. the host texture's)
    and patches the size fields, so flags and caps match what the game ships."""
    if template is not None and template[:4] == b"DDS " and template[84:88] in (b"DXT5", b"DXT1"):
        h = bytearray(template[:DDS_HEADER_SIZE])
    else:
        h = bytearray(
            struct.pack(
                "<4s7I44s2I4s5I5I",
                b"DDS ",
                124,
                flags,
                0,
                0,
                0,
                0,
                0,
                bytes(44),
                32,
                0x4,
                b"DXT5",
                0,
                0,
                0,
                0,
                0,
                caps,
                0,
                0,
                0,
                0,
            )
        )
    linear = width * height // (2 if fourcc == b"DXT1" else 1) if linear_size is None else linear_size
    struct.pack_into("<IIII", h, 12, height, width, linear, 0)
    struct.pack_into("<I", h, 28, mips)
    h[84:88] = fourcc
    return bytes(h)


def dds_file(
    rgba: bytes | bytearray | np.ndarray,
    width: int,
    height: int,
    mips: int = DEFAULT_MIPS,
    template: bytes | None = None,
    fourcc: bytes = b"DXT5",
    reuse: dict | None = None,
    *,
    skip_mip0_alpha: bool = False,
) -> bytes:
    """DXT5 (or DXT1) DDS with ``mips`` levels (top level included), box-filtered.
    reuse: a dict kept between calls (Texturing.dds): each level's texels and blocks, so a
    texture drawn again with a few texels changed encodes only the 4 x 4 blocks that changed
    (each block's encoding depends on its own texels only)."""
    if reuse is None:
        from dsfforza import _accel

        fast = _accel.dds_encode_mips(
            rgba, width, height, mips, is_dxt5=fourcc != b"DXT1", skip_mip0_alpha=skip_mip0_alpha
        )
        if fast is not None:
            actual_mips, blocks = fast
            return dds_header(width, height, actual_mips, template, fourcc) + blocks
    if isinstance(rgba, np.ndarray):
        rgba = rgba.tobytes()
    encode = encode_dxt1 if fourcc == b"DXT1" else encode_dxt5
    levels, level = [], (rgba, width, height)
    for n in range(mips):
        levels.append(encode(*level) if reuse is None else _encode_reusing(reuse, n, level, fourcc))
        if n + 1 < mips:
            level = downsample(*level)
            if level[1] < 4 or level[2] < 4:
                mips = n + 1
                break
    return dds_header(width, height, mips, template, fourcc) + b"".join(levels[:mips])


def _encode_reusing(reuse: dict, n: int, level, fourcc: bytes) -> bytes:
    """dds_file's level n (rgba, width, height) encoded as encode_dxt5 / encode_dxt1 would, from
    the blocks reuse holds for the same level where their texels are the same."""
    rgba, width, height = level
    texels = bytes(rgba[: width * height * 4])
    key = (n, width, height, fourcc)
    prev = reuse.get(key)
    if prev is None:
        data = encode_dxt1(texels, width, height) if fourcc == b"DXT1" else encode_dxt5(texels, width, height)
    else:
        shape = (height // 4, 4, width // 4, 4, 4)
        new = np.frombuffer(texels, dtype=np.uint8).reshape(shape)
        changed = (new != np.frombuffer(prev[0], dtype=np.uint8).reshape(shape)).any(axis=(1, 3, 4)).reshape(-1)
        if not changed.any():
            data = prev[1]
        else:
            blocks = np.frombuffer(prev[1], dtype=np.uint8).reshape(len(changed), -1).copy()
            px = new.transpose(0, 2, 1, 3, 4).reshape(-1, 16, 4)[changed]
            if fourcc == b"DXT1":
                blocks[changed] = _colour_blocks(px[:, :, :3])
            else:
                blocks[changed] = np.concatenate((_alpha_blocks(px[:, :, 3]), _colour_blocks(px[:, :, :3])), axis=1)
            data = blocks.tobytes()
    reuse[key] = (texels, data)
    return data


def dds_size(width: int, height: int, mips: int) -> int:
    return DDS_HEADER_SIZE + sum(max(4, width >> n) * max(4, height >> n) for n in range(mips))


def decode_dds(dds: bytes) -> tuple[int, int, bytearray]:
    from dsfforza.formats import xds

    height, width = struct.unpack_from("<II", dds, 12)
    return width, height, xds.decode_rgba(dds[DDS_HEADER_SIZE:], width, height, dds[84:88])
