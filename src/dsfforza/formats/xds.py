"""Convert Xbox 360 .xds textures (Forza) to PC DDS, and preview them as PNG.

An .xds is a 52-byte D3DBaseTexture header (big-endian) followed by the GPU
texture data: DXT blocks laid out in the Xbox 360 tiled order, byte-swapped
in 16-bit units. Converting to DDS needs no image decoding: untile the blocks
of the top mip level with the standard XGAddress2DTiledX/Y formulas, swap the
bytes back, and prepend a DDS header.

Header fields used (fetch constant at +0x1C, big-endian dwords):
    dword1 bits 0..5   data format (18 DXT1, 19 DXT2/3, 20 DXT4/5, 49 DXN;
                       51..53 are the "AS_16_16_16_16" aliases of 18..20)
    dword2 bits 0..12  width - 1;  bits 13..25 height - 1

    uv run dsff xds <in.xds> <out.dds> [--png preview.png]
"""

from __future__ import annotations

import argparse
import io
import struct
import sys
from pathlib import Path

import numpy as np

HEADER_SIZE = 52
FORMATS = {18: (b"DXT1", 8), 19: (b"DXT3", 16), 20: (b"DXT5", 16), 49: (b"ATI2", 16)}
# Some FH1 textures use the "AS_16_16_16_16" variants of the same block formats.
FORMATS.update({51: FORMATS[18], 52: FORMATS[19], 53: FORMATS[20]})


def parse_header(data: bytes) -> tuple[int, int, int]:
    if len(data) < HEADER_SIZE:
        raise ValueError("too small for an xds header")
    dword1, dword2 = struct.unpack_from(">II", data, 0x1C + 4)
    fmt = dword1 & 0x3F
    width = (dword2 & 0x1FFF) + 1
    height = ((dword2 >> 13) & 0x1FFF) + 1
    return fmt, width, height


def _log2(n: int) -> int:
    return n.bit_length() - 1


PACKED_TAIL_OFFSET = 4  # blocks (16 texels): where a packed base level sits in its tile


def packed_base_offset(data: bytes) -> tuple[int, int]:
    """(x, y) block offset of the top level inside the tiled surface. With the fetch
    constant's packed_mips bit set (dword5 bit 11; dword5 bits 9..10 are the dimension,
    1 = 2D) and the smaller side at most 16 texels (ceil(log2) <= 4), the top level is
    stored in the packed mip tail, 16 texels (4 blocks) in: along y when ceil(log2(width))
    > ceil(log2(height)) (wider than tall), else along x. Read off every Forza dash
    texture (1,826 in both games, 390 with a side of 16 px or less, sides 2 to 16 px): each
    small one has its blocks there and nowhere else, or (Generic_RGB_White, the NSX's
    txt_km) only its blocks there decode to the picture (research/cockpit.md, "Dash
    textures with a side of 16 px or less")."""
    _, width, height = parse_header(data)
    dword5 = struct.unpack_from(">I", data, 0x1C + 20)[0]
    if not (dword5 >> 11) & 1:
        return 0, 0
    lw, lh = (max(0, (n - 1).bit_length()) for n in (width, height))  # ceil(log2)
    if min(lw, lh) > 4:
        return 0, 0
    return (0, PACKED_TAIL_OFFSET) if lw > lh else (PACKED_TAIL_OFFSET, 0)


def tiled_x(offset: int, width: int, texel_pitch: int) -> int:
    aligned_width = (width + 31) & ~31
    log_bpp = _log2(texel_pitch)
    offset_b = offset << log_bpp
    offset_t = ((offset_b & ~4095) >> 3) + ((offset_b & 1792) >> 2) + (offset_b & 63)
    offset_m = offset_t >> (7 + log_bpp)
    macro_x = (offset_m % (aligned_width >> 5)) << 2
    tile = (((offset_t >> (5 + log_bpp)) & 2) + (offset_b >> 6)) & 3
    macro = (macro_x + tile) << 3
    micro = ((((offset_t >> 1) & ~15) + (offset_t & 15)) & ((texel_pitch << 3) - 1)) >> log_bpp
    return macro + micro


def tiled_y(offset: int, width: int, texel_pitch: int) -> int:
    aligned_width = (width + 31) & ~31
    log_bpp = _log2(texel_pitch)
    offset_b = offset << log_bpp
    offset_t = ((offset_b & ~4095) >> 3) + ((offset_b & 1792) >> 2) + (offset_b & 63)
    offset_m = offset_t >> (7 + log_bpp)
    macro_y = (offset_m // (aligned_width >> 5)) << 2
    tile = ((offset_t >> (6 + log_bpp)) & 1) + ((offset_b & 2048) >> 10)
    macro = (macro_y + tile) << 3
    micro = (((offset_t & (((texel_pitch << 6) - 1) & ~31)) + ((offset_t & 15) << 1)) >> (3 + log_bpp)) & ~1
    return macro + micro + ((offset_t & 16) >> 4)


def untile(data: bytes) -> tuple[bytes, int, int, bytes]:
    """Return (linear top-level blocks, width, height, fourcc)."""
    from dsfforza import _accel

    fmt, width, height = parse_header(data)
    if fmt not in FORMATS:
        raise ValueError(f"unsupported xds format {fmt}")
    fourcc, block_size = FORMATS[fmt]
    payload = memoryview(data)[HEADER_SIZE:]
    blocks_w, blocks_h = max(1, (width + 3) // 4), max(1, (height + 3) // 4)
    ox, oy = packed_base_offset(data)
    if ox == 0 and oy == 0:
        fast = _accel.xds_untile(payload, blocks_w, blocks_h, block_size)
        if fast is not None:
            return fast, width, height, fourcc
    aligned_w, aligned_h = (blocks_w + 31) & ~31, (blocks_h + 31) & ~31
    out = np.zeros((blocks_w * blocks_h, block_size), dtype=np.uint8)
    # Every whole block of the payload, up to the aligned surface (as the block loop read them).
    count = min(aligned_w * aligned_h, len(payload) // block_size)
    n = np.arange(count, dtype=np.int64)
    x, y = tiled_x(n, blocks_w, block_size) - ox, tiled_y(n, blocks_w, block_size) - oy
    inside = (x >= 0) & (y >= 0) & (x < blocks_w) & (y < blocks_h)
    src = np.frombuffer(payload, dtype=np.uint8, count=count * block_size).reshape(count, block_size)[inside]
    dst = (y * blocks_w + x)[inside]
    # A later block wins where two land on one place (never seen; the loop's order).
    _, last = np.unique(dst[::-1], return_index=True)
    keep = len(dst) - 1 - last
    swapped = src[keep].reshape(-1, block_size // 2, 2)[:, :, ::-1].reshape(-1, block_size)  # 16-bit byte swap
    out[dst[keep]] = swapped
    return out.tobytes(), width, height, fourcc


def dds_bytes(blocks: bytes, width: int, height: int, fourcc: bytes) -> bytes:
    from dsfforza.formats.dds import dds_header

    flags = 0x1 | 0x2 | 0x4 | 0x1000 | 0x80000  # caps, height, width, pixelformat, linearsize
    return dds_header(width, height, 1, fourcc=fourcc, flags=flags, caps=0x1000, linear_size=len(blocks)) + blocks


_LUT5 = np.arange(32, dtype=np.uint16) * 255 // 31
_LUT6 = np.arange(64, dtype=np.uint16) * 255 // 63
_SHIFTS_A8 = (3 * np.arange(8, dtype=np.uint32))[None, :]
_SHIFTS_C = (2 * np.arange(16, dtype=np.uint32))[None, :]
_I6 = np.arange(6, dtype=np.uint16)[None, :]
_I4 = np.arange(4, dtype=np.uint16)[None, :]


def _decode_dxt5_alpha(b_u8: np.ndarray, n_blk: int) -> np.ndarray:
    a0 = b_u8[:, 0:1].astype(np.uint16)
    a1 = b_u8[:, 1:2].astype(np.uint16)
    t_gt = np.empty((n_blk, 8), dtype=np.uint8)
    t_gt[:, 0] = b_u8[:, 0]
    t_gt[:, 1] = b_u8[:, 1]
    t_gt[:, 2:] = (((6 - _I6) * a0 + (_I6 + 1) * a1) // 7).astype(np.uint8)
    t_le = np.empty((n_blk, 8), dtype=np.uint8)
    t_le[:, 0] = b_u8[:, 0]
    t_le[:, 1] = b_u8[:, 1]
    t_le[:, 2:6] = (((4 - _I4) * a0 + (_I4 + 1) * a1) // 5).astype(np.uint8)
    t_le[:, 6] = 0
    t_le[:, 7] = 255
    table = np.where(a0 > a1, t_gt, t_le)
    lo24 = b_u8[:, 2].astype(np.uint32) | (b_u8[:, 3].astype(np.uint32) << 8) | (b_u8[:, 4].astype(np.uint32) << 16)
    hi24 = b_u8[:, 5].astype(np.uint32) | (b_u8[:, 6].astype(np.uint32) << 8) | (b_u8[:, 7].astype(np.uint32) << 16)
    a_idx = np.empty((n_blk, 16), dtype=np.int32)
    a_idx[:, :8] = (lo24[:, None] >> _SHIFTS_A8) & np.uint32(7)
    a_idx[:, 8:] = (hi24[:, None] >> _SHIFTS_A8) & np.uint32(7)
    base8 = np.arange(0, n_blk * 8, 8, dtype=np.int32)[:, None]
    return table.ravel()[base8 + a_idx]


def decode_rgba(blocks: bytes, width: int, height: int, fourcc: bytes) -> bytearray:
    """Minimal DXT1/DXT5 decoder for previews (DXT3 and ATI2 blocks are read as DXT5).
    Decodes in bounded block-row strips using compact integer dtypes and writes directly into
    the output bytearray (keeping temporary memory under a few MiB even on 4K atlases)."""
    from dsfforza import _accel

    fast = _accel.dds_decode_rgba(blocks, width, height, is_dxt5=fourcc != b"DXT1")
    if fast is not None:
        return fast
    block_size = 8 if fourcc == b"DXT1" else 16
    blocks_w, blocks_h = max(1, (width + 3) // 4), max(1, (height + 3) // 4)
    raw = np.frombuffer(blocks, dtype=np.uint8, count=blocks_w * blocks_h * block_size).reshape(
        blocks_h, blocks_w, block_size
    )
    out = bytearray(width * height * 4)
    dst = np.frombuffer(out, dtype=np.uint8).reshape(height, width, 4)
    strip_rows = max(1, 65536 // max(1, blocks_w))
    for by0 in range(0, blocks_h, strip_rows):
        by1 = min(blocks_h, by0 + strip_rows)
        nh = by1 - by0
        b_u8 = raw[by0:by1].reshape(nh * blocks_w, block_size)
        n_blk = len(b_u8)
        cb = b_u8[:, 8:] if block_size == 16 else b_u8
        c0 = cb[:, 0].astype(np.uint16) | (cb[:, 1].astype(np.uint16) << np.uint16(8))
        c1 = cb[:, 2].astype(np.uint16) | (cb[:, 3].astype(np.uint16) << np.uint16(8))
        idx = (
            cb[:, 4].astype(np.uint32)
            | (cb[:, 5].astype(np.uint32) << 8)
            | (cb[:, 6].astype(np.uint32) << 16)
            | (cb[:, 7].astype(np.uint32) << 24)
        )
        r0, g0, b0 = _LUT5[(c0 >> 11) & 31], _LUT6[(c0 >> 5) & 63], _LUT5[c0 & 31]
        r1, g1, b1 = _LUT5[(c1 >> 11) & 31], _LUT6[(c1 >> 5) & 63], _LUT5[c1 & 31]
        four = (c0 > c1) | (block_size == 16)
        r2 = np.where(four, (2 * r0 + r1) // 3, (r0 + r1) // 2)
        g2 = np.where(four, (2 * g0 + g1) // 3, (g0 + g1) // 2)
        b2 = np.where(four, (2 * b0 + b1) // 3, (b0 + b1) // 2)
        r3 = np.where(four, (r0 + 2 * r1) // 3, 0)
        g3 = np.where(four, (g0 + 2 * g1) // 3, 0)
        b3 = np.where(four, (b0 + 2 * b1) // 3, 0)
        c_u32 = np.empty((n_blk, 4), dtype=np.uint32)
        a_opaque = np.uint32(0) if block_size == 16 else np.uint32(0xFF000000)
        a3 = np.uint32(0) if block_size == 16 else np.where(four, np.uint32(0xFF000000), np.uint32(0))
        c_u32[:, 0] = r0.astype(np.uint32) | (g0.astype(np.uint32) << 8) | (b0.astype(np.uint32) << 16) | a_opaque
        c_u32[:, 1] = r1.astype(np.uint32) | (g1.astype(np.uint32) << 8) | (b1.astype(np.uint32) << 16) | a_opaque
        c_u32[:, 2] = r2.astype(np.uint32) | (g2.astype(np.uint32) << 8) | (b2.astype(np.uint32) << 16) | a_opaque
        c_u32[:, 3] = r3.astype(np.uint32) | (g3.astype(np.uint32) << 8) | (b3.astype(np.uint32) << 16) | a3
        base4 = np.arange(0, n_blk * 4, 4, dtype=np.int32)[:, None]
        texel = ((idx[:, None] >> _SHIFTS_C) & np.uint32(3)).astype(np.int32)
        rgba_u32 = c_u32.ravel()[base4 + texel]
        if block_size == 16:
            rgba_u32 |= _decode_dxt5_alpha(b_u8, n_blk).astype(np.uint32) << np.uint32(24)
        img = (
            rgba_u32.view(np.uint8)
            .reshape(nh, blocks_w, 4, 4, 4)
            .transpose(0, 2, 1, 3, 4)
            .reshape(nh * 4, blocks_w * 4, 4)
        )
        py0 = by0 * 4
        py1 = min(height, by1 * 4)
        dst[py0:py1, :width] = img[: py1 - py0, :width]
    return out


def write_png(path: Path, width: int, height: int, rgba: bytearray) -> None:
    path.write_bytes(png_bytes(width, height, rgba))


def png_rgba(data: bytes) -> tuple[int, int, bytearray]:
    """(width, height, RGBA pixels) of an 8-bit RGBA PNG (png_bytes' kind;
    every row filter, as other writers use them)."""
    from PIL import Image, UnidentifiedImageError

    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    try:
        with Image.open(io.BytesIO(data)) as img:
            rgba = img.convert("RGBA")
            return rgba.width, rgba.height, bytearray(rgba.tobytes())
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise ValueError(f"invalid PNG: {exc}") from exc


def png_bytes(width: int, height: int, rgba: bytearray) -> bytes:
    """An 8-bit RGBA PNG of the pixels (row-major)."""
    from PIL import Image

    buf = io.BytesIO()
    Image.frombytes("RGBA", (width, height), bytes(rgba)).save(buf, format="PNG")
    return buf.getvalue()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("xds", type=Path)
    parser.add_argument("dds", type=Path, nargs="?")
    parser.add_argument("--png", type=Path)
    args = parser.parse_args(argv)
    blocks, width, height, fourcc = untile(args.xds.read_bytes())
    print(f"{args.xds.name}: {fourcc.decode()} {width}x{height}")
    if args.dds:
        args.dds.write_bytes(dds_bytes(blocks, width, height, fourcc))
    if args.png:
        if fourcc not in (b"DXT1", b"DXT5", b"DXT3"):
            raise SystemExit(f"preview not supported for {fourcc.decode()}")
        write_png(args.png, width, height, decode_rgba(blocks, width, height, fourcc))


if __name__ == "__main__":
    sys.exit(main())
