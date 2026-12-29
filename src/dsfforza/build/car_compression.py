"""Format-level lossless compression (DSFZ v1 & v2) for car.sp packages.

Both the desktop builder and the browser Web Builder write the same portable
DSFZ container when car compression is enabled (default ``deflate``).
``dsfcars.asi`` validates the header and VSCT at startup without decompressing,
and decodes each VEHC entry on demand on its background streaming thread:
- ``archive.compressed_packages`` (DSFZ v1): ``codec = 1`` (raw DEFLATE)
- ``archive.compressed_packages_v2`` (DSFZ v2): ``codec = 2`` (raw Zstd) and
  ``codec = 3`` (Zstd + reversible in-place ``F1`` CHNK pre-filter)

Layout (little-endian, packed, matching ``DsfzHeader`` / ``DsfzEntry`` in
``tools/asi/src/mod_archive.cpp`` and ``research/dsfz.md``):

    Header (32 bytes):
      0x00  4s  magic          = b"DSFZ"
      0x04  u32 format_version = 1 (codec 1) or 2 (codecs 2, 3)
      0x08  u32 codec          = 1 (raw DEFLATE), 2 (raw Zstd), 3 (Zstd + F1)
      0x0C  u32 root_version   = 3 or 4 (vehicle_spool.root_version)
      0x10  u32 entry_count    = 3 (VEHC kinds 0, 1, 2)
      0x14  u32 flags          = 0
      0x18  u32 vsct_offset    = offset of 84-byte uncompressed VSCT
      0x1C  u32 vsct_size      = 84 (3 * 28 bytes)

    Entries (3 * 40 bytes = 120 bytes):
      0x00  16s chnk_entry     = Reflections ENTRY struct (<4sIBBBBI)
      0x10  u32 nonr_size      = NONR child size inside this VEHC (0 if none)
      0x14  u32 stored_offset  = byte offset of compressed VEHC stream
      0x18  u32 stored_size    = byte length of compressed VEHC stream
      0x1C  u32 unpacked_size  = exact uncompressed span (= vehicle_spool.entry_span)
      0x20  u32 name_offset    = byte offset of uncompressed name (0 when name_len == 0)
      0x24  u32 crc32          = IEEE 802.3 CRC-32 of the uncompressed, unfiltered bytes

    Body:
      - Uncompressed VSCT (84 bytes)
      - Uncompressed entry names (if any)
      - Compressed VEHC payloads (each compressing ``plain[offset : offset + span]``)
"""

from __future__ import annotations

import io
import struct
import sys
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from dsfforza.formats import vehicle_spool
from dsfforza.formats.chnk import ENTRY, FILL, HEADER, MAGIC, Entry, read_chunk
from dsfforza.formats.vehicles import VSCT_RECORD

try:
    from compression import zstd as _stdlib_zstd  # Python 3.14+ (PEP 784, incl. Pyodide 3.14)
except ImportError:
    _stdlib_zstd = None

MAGIC_DSFZ = b"DSFZ"
FORMAT_VERSION = 1
FORMAT_VERSION_V2 = 2
SUPPORTED_FORMAT_VERSIONS = (FORMAT_VERSION, FORMAT_VERSION_V2)
CODEC_DEFLATE = 1
CODEC_ZSTD = 2
CODEC_ZSTD_F1 = 3
SUPPORTED_CODECS = (CODEC_DEFLATE, CODEC_ZSTD, CODEC_ZSTD_F1)
CAPABILITY = "archive.compressed_packages"
CAPABILITY_V2 = "archive.compressed_packages_v2"
DEFAULT = "deflate"
CHOICES = ("deflate", "zstd-f1", "zstd", "off")
DEFLATE_LEVEL = 6
ZSTD_LEVEL = 12
ZSTD_WINDOW_LOG = 25  # 32 MiB, matching vehicle_spool.PLUGIN_READ_BUFFER
KINDS = 3
VSCT_SIZE = KINDS * VSCT_RECORD.size  # 84 bytes

# F1 reversible in-place CHNK pre-filter constants (matching tools/asi/src/zstd_unfilter.cpp).
F1_MAX_DEPTH = 16
_DDS_HEADER_SIZE = 128
_DDS_FOURCC_OFFSET = 84
_VXHD_MIN_SIZE = 16  # {u64 uid, u32 vertex_count, u32 stride}
_IXHD_MIN_SIZE = 16  # {u64 uid, u32 index_count, u32 index_size, ...}
_MAX_VXDT_STRIDE = 256

_MODE_TO_CODEC = {
    "deflate": CODEC_DEFLATE,
    "zstd": CODEC_ZSTD,
    "zstd-f1": CODEC_ZSTD_F1,
}

DSFZ_HEADER = struct.Struct("<4s7I")
DSFZ_ENTRY = struct.Struct("<4sIBBBBI6I")


@dataclass(frozen=True)
class DsfzEntryInfo:
    tag: str
    offset: int
    version: int
    name_len: int
    align_log2: int
    flag: int
    size: int
    nonr_size: int
    stored_offset: int
    stored_size: int
    unpacked_size: int
    name_offset: int
    crc32: int
    name_raw: bytes
    codec: int = CODEC_DEFLATE


@dataclass(frozen=True)
class DsfzInfo:
    format_version: int
    codec: int
    root_version: int
    vsct_offset: int
    vsct_size: int
    entries: tuple[DsfzEntryInfo, ...]
    vsct: bytes
    peak_read: int


def add_option(parser) -> None:
    parser.add_argument(
        "--car-compression",
        choices=CHOICES,
        default=DEFAULT,
        help="lossless car.sp compression (default: %(default)s; 'zstd-f1' / 'zstd' write DSFZ v2; 'off' writes plain CHNK)",
    )


def normalize_mode(mode: str | None) -> str:
    if mode is None:
        return DEFAULT
    value = str(mode).strip().lower()
    if value not in CHOICES:
        raise ValueError(f"unsupported car compression mode {mode!r} (expected one of {CHOICES})")
    return value


def codec_for_mode(mode: str | None) -> int | None:
    resolved = normalize_mode(mode)
    return _MODE_TO_CODEC.get(resolved)


def capability_for_codec(codec: int, format_version: int = FORMAT_VERSION) -> str:
    if format_version not in SUPPORTED_FORMAT_VERSIONS:
        raise ValueError(f"unsupported DSFZ format_version {format_version}")
    if codec not in SUPPORTED_CODECS:
        raise ValueError(f"unsupported DSFZ codec {codec}")
    if format_version == FORMAT_VERSION and codec == CODEC_DEFLATE:
        return CAPABILITY
    return CAPABILITY_V2


def default_level(mode: str) -> int:
    resolved = normalize_mode(mode)
    if resolved == "deflate":
        return DEFLATE_LEVEL
    if resolved in ("zstd", "zstd-f1"):
        return ZSTD_LEVEL
    return 0


def _resolve_level(mode: str, level: int | None) -> int:
    if level is None:
        return default_level(mode)
    if isinstance(level, bool) or not isinstance(level, int):
        raise TypeError(f"compression level must be an int, got {level!r}")
    if mode == "deflate":
        if not 0 <= level <= 9:
            raise ValueError(f"DEFLATE level must be 0..9, got {level}")
    elif mode in ("zstd", "zstd-f1") and not -7 <= level <= 22:
        raise ValueError(f"Zstd level must be -7..22, got {level}")
    return level


def is_compressed(data: bytes | bytearray | memoryview) -> bool:
    return len(data) >= 4 and bytes(data[:4]) == MAGIC_DSFZ


def _entry_span_raw(size: int, name_len: int, align_log2: int) -> int:
    if name_len > 252 or not 0 <= align_log2 <= 31:
        raise ValueError(f"invalid spool name length {name_len} or alignment {align_log2}")
    name_pad = (name_len + 3) & ~3
    align = 1 << align_log2
    return (size + name_pad + align - 1) & -align


def _vehc_nonr_size(mv: memoryview, offset: int, size: int) -> int:
    if size < HEADER.size or offset + HEADER.size > len(mv):
        raise ValueError("VEHC is smaller than a CHNK header")
    magic, _, count, raw_ver = HEADER.unpack_from(mv, offset)
    if magic != MAGIC or (raw_ver & 0x80000000):
        raise ValueError("VEHC is not an uncompressed CHNK")
    table_end = offset + HEADER.size + count * ENTRY.size
    if table_end > offset + size:
        raise ValueError("VEHC entry table ends past VEHC")
    nonr = 0
    for i in range(count):
        tag_b, koff, _kv, _knl, _kal, _kfl, ksize = ENTRY.unpack_from(mv, offset + HEADER.size + i * ENTRY.size)
        if koff + ksize > size:
            raise ValueError(f"VEHC child {tag_b!r} ends past VEHC")
        if tag_b == b"NONR":
            nonr = ksize
    return nonr


# --- raw DEFLATE and Zstd codecs --------------------------------------------------------------


def _deflate_raw(payload: bytes | memoryview, level: int = DEFLATE_LEVEL) -> bytes:
    comp = zlib.compressobj(level, zlib.DEFLATED, -15)
    return comp.compress(payload) + comp.flush()


def _inflate_raw(comp: bytes | memoryview, expected_size: int) -> bytes:
    dec = zlib.decompressobj(-15)
    try:
        out = dec.decompress(comp, expected_size + 1)
        out += dec.flush()
    except zlib.error as error:
        raise ValueError(f"DEFLATE stream corrupt: {error}") from error
    if not dec.eof or dec.unused_data or dec.unconsumed_tail:
        raise ValueError("DEFLATE stream truncated or has trailing bytes")
    if len(out) != expected_size:
        raise ValueError(f"DEFLATE output length {len(out)} != expected {expected_size}")
    return out


def _zstd_compress(payload: bytes | bytearray | memoryview, level: int = ZSTD_LEVEL) -> bytes:
    if _stdlib_zstd is not None:
        cp = _stdlib_zstd.CompressionParameter
        options = {
            cp.compression_level: level,
            cp.window_log: ZSTD_WINDOW_LOG,
            cp.content_size_flag: 1,
        }
        return _stdlib_zstd.compress(payload, options=options)
    import zstandard

    params = zstandard.ZstdCompressionParameters.from_level(
        level,
        window_log=ZSTD_WINDOW_LOG,
        write_content_size=True,
    )
    return zstandard.ZstdCompressor(compression_params=params).compress(payload)


def _zstd_decompress(comp: bytes | bytearray | memoryview, expected_size: int) -> bytes:
    if _stdlib_zstd is not None:
        dp = _stdlib_zstd.DecompressionParameter
        dec = _stdlib_zstd.ZstdDecompressor(options={dp.window_log_max: ZSTD_WINDOW_LOG})
        try:
            out = dec.decompress(comp, max_length=expected_size + 1)
        except _stdlib_zstd.ZstdError as error:
            raise ValueError(f"Zstd stream corrupt: {error}") from error
        if not dec.eof or dec.unused_data:
            raise ValueError("Zstd stream truncated or has trailing bytes")
        if len(out) != expected_size:
            raise ValueError(f"Zstd output length {len(out)} != expected {expected_size}")
        return out
    import zstandard

    try:
        frame = zstandard.get_frame_parameters(comp)
        if frame.content_size not in (zstandard.CONTENTSIZE_UNKNOWN, expected_size):
            raise ValueError(f"Zstd frame content_size {frame.content_size} != expected {expected_size}")
        dctx = zstandard.ZstdDecompressor(max_window_size=1 << ZSTD_WINDOW_LOG)
        dec = dctx.decompressobj()
        out = dec.decompress(comp)
    except zstandard.ZstdError as error:
        raise ValueError(f"Zstd stream corrupt: {error}") from error
    if not dec.eof or dec.unused_data or dec.unconsumed_tail:
        raise ValueError("Zstd stream truncated or has trailing bytes")
    if len(out) != expected_size:
        raise ValueError(f"Zstd output length {len(out)} != expected {expected_size}")
    return out


# --- F1 reversible in-place CHNK pre-filter ---------------------------------------------------


def _f1_dxtc(buf: bytearray, off: int, size: int, *, inverse: bool) -> None:
    if size < _DDS_HEADER_SIZE or buf[off : off + 4] != b"DDS ":
        return
    body_len = size - _DDS_HEADER_SIZE
    if body_len == 0:
        return
    fourcc = bytes(buf[off + _DDS_FOURCC_OFFSET : off + _DDS_FOURCC_OFFSET + 4])
    body_off = off + _DDS_HEADER_SIZE
    if fourcc == b"DXT1":
        if body_len & 7:
            return
        n = body_len >> 3
        view = np.frombuffer(buf, dtype=np.uint8, count=body_len, offset=body_off)
        if not inverse:
            blocks = view.reshape(n, 8)
            out = np.empty(body_len, dtype=np.uint8)
            p1 = 4 * n
            out[:p1] = blocks[:, 0:4].reshape(-1)
            out[p1:] = blocks[:, 4:8].reshape(-1)
            view[:] = out
        else:
            out = np.empty((n, 8), dtype=np.uint8)
            p1 = 4 * n
            out[:, 0:4] = view[:p1].reshape(n, 4)
            out[:, 4:8] = view[p1:].reshape(n, 4)
            view[:] = out.reshape(-1)
    elif fourcc == b"DXT5":
        if body_len & 15:
            return
        n = body_len >> 4
        view = np.frombuffer(buf, dtype=np.uint8, count=body_len, offset=body_off)
        p1, p2, p3 = 2 * n, 8 * n, 12 * n
        if not inverse:
            blocks = view.reshape(n, 16)
            out = np.empty(body_len, dtype=np.uint8)
            out[:p1] = blocks[:, 0:2].reshape(-1)
            out[p1:p2] = blocks[:, 2:8].reshape(-1)
            out[p2:p3] = blocks[:, 8:12].reshape(-1)
            out[p3:] = blocks[:, 12:16].reshape(-1)
            view[:] = out
        else:
            out = np.empty((n, 16), dtype=np.uint8)
            out[:, 0:2] = view[:p1].reshape(n, 2)
            out[:, 2:8] = view[p1:p2].reshape(n, 6)
            out[:, 8:12] = view[p2:p3].reshape(n, 4)
            out[:, 12:16] = view[p3:].reshape(n, 4)
            view[:] = out.reshape(-1)


def _f1_vxdt(buf: bytearray, off: int, size: int, stride: int, *, inverse: bool) -> None:
    if not 2 <= stride <= _MAX_VXDT_STRIDE or size == 0 or size % stride != 0:
        return
    n = size // stride
    view = np.frombuffer(buf, dtype=np.uint8, count=size, offset=off)
    if not inverse:
        lanes = np.ascontiguousarray(view.reshape(n, stride).T)
        out = np.empty_like(lanes)
        out[:, 0] = lanes[:, 0]
        if n > 1:
            np.subtract(lanes[:, 1:], lanes[:, :-1], out=out[:, 1:])
        view[:] = out.reshape(-1)
    else:
        lanes = view.reshape(stride, n)
        restored = np.cumsum(lanes, axis=1, dtype=np.uint8)
        view[:] = restored.T.reshape(-1)


def _f1_ixdt(buf: bytearray, off: int, size: int, index_size: int, *, inverse: bool) -> None:
    if index_size != 2 or size == 0 or (size & 1):
        return
    n = size >> 1
    view = np.frombuffer(buf, dtype=np.uint8, count=size, offset=off)
    if not inverse:
        vals = np.frombuffer(buf, dtype="<u2", count=n, offset=off)
        delta = np.empty(n, dtype=np.uint16)
        delta[0] = vals[0]
        if n > 1:
            np.subtract(vals[1:], vals[:-1], out=delta[1:])
        zz = (delta << np.uint16(1)) ^ ((delta >> np.uint16(15)) * np.uint16(0xFFFF))
        out = np.empty(size, dtype=np.uint8)
        out[:n] = (zz & np.uint16(0xFF)).astype(np.uint8)
        out[n:] = (zz >> np.uint16(8)).astype(np.uint8)
        view[:] = out
    else:
        lo = view[:n].astype(np.uint16)
        hi = view[n:].astype(np.uint16)
        zz = lo | (hi << np.uint16(8))
        delta = (zz >> np.uint16(1)) ^ ((zz & np.uint16(1)) * np.uint16(0xFFFF))
        restored = np.cumsum(delta, dtype=np.uint16)
        view[:] = restored.astype("<u2", copy=False).view(np.uint8)


def _find_sibling_meta(
    buf: bytearray,
    base: int,
    total: int,
    entries: list[tuple[bytes, int, int]],
    want_tag: bytes,
    min_size: int,
    table_end: int,
) -> int:
    for tag_b, rel_off, size in entries:
        if tag_b != want_tag or size < min_size:
            continue
        if rel_off < table_end or rel_off + size > total:
            continue
        return struct.unpack_from("<I", buf, base + rel_off + 12)[0]
    return 0


def _parse_f1_chunk(buf: bytearray, base: int, span: int, depth: int) -> tuple[int, int, list[tuple[bytes, int, int]]]:
    if depth > F1_MAX_DEPTH or span < HEADER.size or base < 0 or base + span > len(buf):
        raise ValueError(f"F1 CHNK bounds or depth invalid (depth={depth} base={base:#x} span={span:#x})")
    magic, total, count, raw_ver = HEADER.unpack_from(buf, base)
    if magic != MAGIC:
        raise ValueError(f"F1 expected CHNK magic at {base:#x}, got {magic!r}")
    if raw_ver & 0x80000000:
        raise ValueError(f"F1 does not support LZW-compressed CHNK at {base:#x}")
    if total < HEADER.size or total > span:
        raise ValueError(f"F1 CHNK total_size {total:#x} out of span {span:#x}")
    table_end = HEADER.size + count * ENTRY.size
    if table_end > total:
        raise ValueError(f"F1 CHNK entry table ({count} entries) ends past total_size {total:#x}")

    entries: list[tuple[bytes, int, int]] = []
    pos = base + HEADER.size
    for _ in range(count):
        tag_b, rel_off, _ver, _nlen, _al, _flag, size = ENTRY.unpack_from(buf, pos)
        pos += ENTRY.size
        if (size > 0 and rel_off < table_end) or rel_off + size > total:
            raise ValueError(
                f"F1 CHNK child {tag_b!r} out of bounds (off={rel_off:#x} size={size:#x} total={total:#x})"
            )
        entries.append((tag_b, rel_off, size))
    return total, table_end, entries


def _walk_f1(buf: bytearray, base: int, span: int, depth: int, *, inverse: bool) -> None:
    total, table_end, entries = _parse_f1_chunk(buf, base, span, depth)
    cur_stride = 0
    cur_index_size = 0
    for tag_b, rel_off, size in entries:
        at = base + rel_off
        if tag_b == b"VXHD":
            if size >= _VXHD_MIN_SIZE:
                cur_stride = struct.unpack_from("<I", buf, at + 12)[0]
        elif tag_b == b"IXHD":
            if size >= _IXHD_MIN_SIZE:
                cur_index_size = struct.unpack_from("<I", buf, at + 12)[0]
        elif tag_b == b"DXTC":
            _f1_dxtc(buf, at, size, inverse=inverse)
        elif tag_b == b"VXDT":
            stride = cur_stride or _find_sibling_meta(buf, base, total, entries, b"VXHD", _VXHD_MIN_SIZE, table_end)
            _f1_vxdt(buf, at, size, stride, inverse=inverse)
        elif tag_b == b"IXDT":
            idx_sz = cur_index_size or _find_sibling_meta(buf, base, total, entries, b"IXHD", _IXHD_MIN_SIZE, table_end)
            _f1_ixdt(buf, at, size, idx_sz, inverse=inverse)
        elif size >= HEADER.size and buf[at : at + 4] == MAGIC:
            _walk_f1(buf, at, size, depth + 1, inverse=inverse)


def filter_f1(data: bytes | bytearray | memoryview) -> bytes:
    """Apply the reversible in-place F1 CHNK pre-filter (DXTC/VXDT/IXDT) to a VEHC span."""
    buf = bytearray(data)
    _walk_f1(buf, 0, len(buf), 0, inverse=False)
    return bytes(buf)


def unfilter_f1(data: bytes | bytearray | memoryview) -> bytes:
    """Reverse the in-place F1 CHNK pre-filter back to original VEHC bytes."""
    buf = bytearray(data)
    _walk_f1(buf, 0, len(buf), 0, inverse=True)
    return bytes(buf)


# --- DSFZ container parsing / encoding / decoding ---------------------------------------------


def _parse_dsfz_entry(mv: memoryview, index: int, n: int, codec: int = CODEC_DEFLATE) -> tuple[DsfzEntryInfo, int]:
    (
        tag_b,
        offset,
        ver,
        name_len,
        align_log2,
        flag,
        size,
        nonr_size,
        stored_off,
        stored_size,
        unpacked_size,
        name_off,
        crc,
    ) = DSFZ_ENTRY.unpack_from(mv, DSFZ_HEADER.size + index * DSFZ_ENTRY.size)
    if tag_b != b"VEHC":
        raise ValueError(f"DSFZ entry {index} tag {tag_b!r}, expected b'VEHC'")
    if size < HEADER.size:
        raise ValueError(f"DSFZ entry {index} size {size} smaller than a CHNK header")
    span = _entry_span_raw(size, name_len, align_log2)
    if span > vehicle_spool.PLUGIN_READ_BUFFER:
        raise ValueError(f"DSFZ entry {index} span {span:#x} exceeds plugin buffer")
    if unpacked_size != span:
        raise ValueError(f"DSFZ entry {index} unpacked_size {unpacked_size} != entry span {span}")
    if nonr_size > size:
        raise ValueError(f"DSFZ entry {index} nonr_size {nonr_size} exceeds VEHC size {size}")
    if stored_size < 2 or stored_off + stored_size > n:
        raise ValueError(f"DSFZ entry {index} compressed payload out of bounds")
    if name_len == 0:
        if name_off != 0:
            raise ValueError(f"DSFZ entry {index} has name_offset {name_off} with empty name")
        name_raw = b""
    else:
        if name_off + name_len > n:
            raise ValueError(f"DSFZ entry {index} name span out of bounds")
        name_raw = bytes(mv[name_off : name_off + name_len])
    read = (span + vehicle_spool.SECTOR - 1) & -vehicle_spool.SECTOR
    info = DsfzEntryInfo(
        tag="VEHC",
        offset=offset,
        version=ver,
        name_len=name_len,
        align_log2=align_log2,
        flag=flag,
        size=size,
        nonr_size=nonr_size,
        stored_offset=stored_off,
        stored_size=stored_size,
        unpacked_size=unpacked_size,
        name_offset=name_off,
        crc32=crc,
        name_raw=name_raw,
        codec=codec,
    )
    return info, read


def parse_dsfz(data: bytes | bytearray | memoryview) -> DsfzInfo:
    """Validate and parse a DSFZ v1/v2 header, entry table, names and VSCT without decoding."""
    mv = memoryview(data)
    n = len(mv)
    if n < DSFZ_HEADER.size:
        raise ValueError("DSFZ header cut short")
    magic, fmt_ver, codec, root_ver, count, flags, vsct_off, vsct_size = DSFZ_HEADER.unpack_from(mv, 0)
    if magic != MAGIC_DSFZ:
        raise ValueError(f"not a DSFZ container (magic {magic!r})")
    if fmt_ver not in SUPPORTED_FORMAT_VERSIONS or codec not in SUPPORTED_CODECS or count != KINDS or flags != 0:
        raise ValueError(f"unsupported DSFZ header (ver={fmt_ver} codec={codec} entries={count} flags={flags:#x})")
    if root_ver not in (3, vehicle_spool.EXTENDED_VERSION):
        raise ValueError(f"unsupported DSFZ root_version {root_ver}")
    if vsct_size != VSCT_SIZE or vsct_off + vsct_size > n:
        raise ValueError("DSFZ VSCT span invalid")
    if DSFZ_HEADER.size + KINDS * DSFZ_ENTRY.size > n:
        raise ValueError("DSFZ entry table cut short")

    entries: list[DsfzEntryInfo] = []
    peak = 0
    for i in range(KINDS):
        entry, read = _parse_dsfz_entry(mv, i, n, codec)
        entries.append(entry)
        peak = max(peak, read)
    expected_root = vehicle_spool.root_version(peak)
    if root_ver != expected_root:
        raise ValueError(f"DSFZ root_version {root_ver}, expected {expected_root} for VEHC read size {peak:#x}")
    vsct = bytes(mv[vsct_off : vsct_off + vsct_size])
    return DsfzInfo(
        format_version=fmt_ver,
        codec=codec,
        root_version=root_ver,
        vsct_offset=vsct_off,
        vsct_size=vsct_size,
        entries=tuple(entries),
        vsct=vsct,
        peak_read=peak,
    )


def inflate_entry(
    data: bytes | bytearray | memoryview,
    entry: DsfzEntryInfo,
    *,
    codec: int | None = None,
) -> bytes:
    """Decode one DSFZ VEHC entry (codecs 1, 2, 3) and check CRC-32, CHNK header, name and NONR size."""
    mv = memoryview(data)
    comp = mv[entry.stored_offset : entry.stored_offset + entry.stored_size]
    active_codec = entry.codec if codec is None else codec
    if active_codec == CODEC_DEFLATE:
        out = _inflate_raw(comp, entry.unpacked_size)
    elif active_codec == CODEC_ZSTD:
        out = _zstd_decompress(comp, entry.unpacked_size)
    elif active_codec == CODEC_ZSTD_F1:
        out = unfilter_f1(_zstd_decompress(comp, entry.unpacked_size))
    else:
        raise ValueError(f"unsupported DSFZ codec {active_codec}")
    actual_crc = zlib.crc32(out) & 0xFFFFFFFF
    if actual_crc != entry.crc32:
        raise ValueError(f"DSFZ CRC-32 mismatch ({actual_crc:#010x} != {entry.crc32:#010x})")
    out_mv = memoryview(out)
    try:
        actual_nonr = _vehc_nonr_size(out_mv, 0, entry.size)
        if actual_nonr != entry.nonr_size:
            raise ValueError(f"DSFZ NONR size mismatch ({actual_nonr} != {entry.nonr_size})")
        if entry.name_len and bytes(out_mv[entry.size : entry.size + entry.name_len]) != entry.name_raw:
            raise ValueError("DSFZ uncompressed name differs from VEHC name")
    finally:
        out_mv.release()
    return out


def _compress_payloads(payloads: list[memoryview], codec: int, level: int, want: int) -> list[tuple[bytes, int]]:
    """Compress raw VEHC payloads, leasing extra jobpool slots without blocking when nested (#1070)."""

    def _compress_one(payload: memoryview) -> tuple[bytes, int]:
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        if codec == CODEC_DEFLATE:
            comp = _deflate_raw(payload, level=level)
        elif codec == CODEC_ZSTD:
            comp = _zstd_compress(payload, level=level)
        elif codec == CODEC_ZSTD_F1:
            comp = _zstd_compress(filter_f1(payload), level=level)
        else:
            raise ValueError(f"unsupported DSFZ codec {codec}")
        return comp, crc

    if want <= 1:
        return [_compress_one(p) for p in payloads]
    from dsfforza.build import jobpool

    slots: list[jobpool.Slot] = []
    try:
        if jobpool.held() > 0:
            # Caller already holds a pool slot: never block in jobpool.acquire() (nested
            # acquire across workers deadlocks a full pool, #1070). Only take free extra slots.
            while len(slots) < want - 1:
                slot = jobpool.try_acquire("car_compression", 0, queue=False)
                if slot is None:
                    break
                slots.append(slot)
            workers = 1 + len(slots)
        else:
            slots = jobpool.lease("car_compression", want, 0)
            workers = len(slots)
        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                return list(pool.map(_compress_one, payloads))
        return [_compress_one(p) for p in payloads]
    finally:
        for slot in slots:
            slot.release()


def _compress_vehc_entries(
    mv: memoryview,
    n: int,
    codec: int,
    level: int,
    *,
    parallel: bool = True,
    max_workers: int | None = None,
) -> tuple[list[tuple[bytes, int, int, int, int, int, int, int, bytes, bytes, int, int]], int]:
    """Read, validate, and compress the 3 VEHC entries (in parallel on desktop for >=128 KiB)."""
    raw_entries: list[tuple[bytes, int, int, int, int, int, int, int, bytes, memoryview, int]] = []
    peak = 0
    total_span = 0
    for i in range(KINDS):
        tag_b, offset, ver, name_len, align_log2, flag, size = ENTRY.unpack_from(mv, HEADER.size + i * ENTRY.size)
        span = _entry_span_raw(size, name_len, align_log2)
        if offset + span > n:
            raise ValueError(f"car.sp VEHC {i} ends past file")
        nonr = _vehc_nonr_size(mv, offset, size)
        payload = mv[offset : offset + span]
        name_raw = bytes(mv[offset + size : offset + size + name_len]) if name_len else b""
        peak = max(peak, (span + vehicle_spool.SECTOR - 1) & -vehicle_spool.SECTOR)
        total_span += span
        raw_entries.append((tag_b, offset, ver, name_len, align_log2, flag, size, nonr, name_raw, payload, span))

    # Parallelize the 3 independent GIL-releasing compression streams on desktop (100% bit-identical),
    # leasing slots from the shared jobpool and honoring max_workers so --jobs and active holds
    # are never exceeded.
    want = 1
    if parallel and sys.platform != "emscripten" and total_span >= (128 << 10):
        from dsfforza.build import jobpool

        cap = max(1, jobpool.capacity())
        limit = KINDS if max_workers is None else max(1, max_workers)
        want = min(KINDS, limit, cap)
    comp_crc = _compress_payloads([item[9] for item in raw_entries], codec, level, want)

    packed = [
        (tag_b, offset, ver, name_len, align_log2, flag, size, nonr, name_raw, comp, span, crc)
        for (tag_b, offset, ver, name_len, align_log2, flag, size, nonr, name_raw, _payload, span), (comp, crc) in zip(
            raw_entries, comp_crc, strict=True
        )
    ]
    return packed, peak


def compress_car_sp(
    plain_car_sp: bytes | bytearray | memoryview,
    mode: str = DEFAULT,
    *,
    level: int | None = None,
    parallel: bool = True,
    max_workers: int | None = None,
) -> bytes:
    """Encode a plain CHNK v3/v4 car.sp as DSFZ v1/v2 (or return plain CHNK when mode=='off')."""
    resolved = normalize_mode(mode)
    if resolved == "off":
        return decompress_car_sp(plain_car_sp) if is_compressed(plain_car_sp) else bytes(plain_car_sp)
    target_codec = _MODE_TO_CODEC[resolved]
    resolved_level = _resolve_level(resolved, level)
    if is_compressed(plain_car_sp):
        existing = parse_dsfz(plain_car_sp)
        if existing.codec == target_codec and level is None:
            return bytes(plain_car_sp)
        plain_car_sp = decompress_car_sp(plain_car_sp)

    mv = memoryview(plain_car_sp)
    n = len(mv)
    with io.BytesIO(plain_car_sp) as stream:
        root = read_chunk(stream, 0, depth=0)
    if root.compressed:
        raise ValueError("plain car.sp must be an uncompressed CHNK")
    if [e.tag for e in root.entries] != ["VEHC", "VEHC", "VEHC", "VSCT"]:
        raise ValueError(f"car.sp entries {[e.tag for e in root.entries]}, expected VEHC, VEHC, VEHC, VSCT")
    vsct_entry = root.entries[3]
    if vsct_entry.size != VSCT_SIZE or vsct_entry.offset + vsct_entry.size > n:
        raise ValueError("car.sp VSCT entry invalid")
    vsct = bytes(mv[vsct_entry.offset : vsct_entry.offset + vsct_entry.size])

    packed_entries, peak = _compress_vehc_entries(
        mv, n, target_codec, resolved_level, parallel=parallel, max_workers=max_workers
    )

    expected_root = vehicle_spool.root_version(peak)
    if root.version != expected_root:
        raise ValueError(f"car.sp CHNK version {root.version}, expected {expected_root} for VEHC read size {peak:#x}")

    vsct_off = DSFZ_HEADER.size + KINDS * DSFZ_ENTRY.size
    cursor = vsct_off + VSCT_SIZE
    name_offsets: list[int] = []
    name_blobs: list[bytes] = []
    for item in packed_entries:
        name_raw = item[8]
        if name_raw:
            name_offsets.append(cursor)
            name_blobs.append(name_raw)
            cursor += len(name_raw)
        else:
            name_offsets.append(0)

    comp_offsets: list[int] = []
    for item in packed_entries:
        comp_offsets.append(cursor)
        cursor += len(item[9])

    fmt_ver = FORMAT_VERSION if target_codec == CODEC_DEFLATE else FORMAT_VERSION_V2
    out = bytearray(cursor)
    DSFZ_HEADER.pack_into(
        out,
        0,
        MAGIC_DSFZ,
        fmt_ver,
        target_codec,
        expected_root,
        KINDS,
        0,
        vsct_off,
        VSCT_SIZE,
    )
    for i, item in enumerate(packed_entries):
        tag_b, offset, ver, name_len, align_log2, flag, size, nonr, _name_raw, comp, span, crc = item
        DSFZ_ENTRY.pack_into(
            out,
            DSFZ_HEADER.size + i * DSFZ_ENTRY.size,
            tag_b,
            offset,
            ver,
            name_len,
            align_log2,
            flag,
            size,
            nonr,
            comp_offsets[i],
            len(comp),
            span,
            name_offsets[i],
            crc,
        )
    out[vsct_off : vsct_off + VSCT_SIZE] = vsct
    pos = vsct_off + VSCT_SIZE
    for blob in name_blobs:
        out[pos : pos + len(blob)] = blob
        pos += len(blob)
    for i, item in enumerate(packed_entries):
        comp = item[9]
        off = comp_offsets[i]
        out[off : off + len(comp)] = comp
    return bytes(out)


def _layout_chnk_parts(parts: list[tuple[int, int, int]]) -> tuple[int, list[int]]:
    """Exact offset layout matching `chnk.layout` for top-level entries `(align_log2, name_len, size)`."""
    position = HEADER.size + ENTRY.size * len(parts)
    offsets: list[int] = []
    largest = 0
    for align_log2, name_len, size in parts:
        largest = max(largest, align_log2)
        mask = (1 << align_log2) - 1
        if mask:
            position = (position + mask) & ~mask
        offsets.append(position)
        position = (position + ((size + 3) & ~3) + name_len + mask) & ~mask
    if largest:
        lmask = (1 << largest) - 1
        position = (position + lmask) & ~lmask
    return position, offsets


def decompress_car_sp(data: bytes | bytearray | memoryview) -> bytes:
    """Decode DSFZ v1/v2 back into a plain CHNK v3/v4 car.sp (or return plain CHNK unchanged)."""
    if not is_compressed(data):
        return bytes(data)
    info = parse_dsfz(data)
    payloads = [inflate_entry(data, e) for e in info.entries]
    parts = [(e.align_log2, e.name_len, e.size) for e in info.entries]
    parts.append((4, 0, len(info.vsct)))
    total, offsets = _layout_chnk_parts(parts)
    buf = bytearray(total)
    HEADER.pack_into(buf, 0, MAGIC, total, len(parts), info.root_version)
    cur_pos = HEADER.size + ENTRY.size * len(parts)
    for i, e in enumerate(info.entries):
        dst_off = offsets[i]
        ENTRY.pack_into(
            buf,
            HEADER.size + i * ENTRY.size,
            b"VEHC",
            dst_off,
            e.version,
            e.name_len,
            e.align_log2,
            e.flag,
            e.size,
        )
        if dst_off > cur_pos:
            buf[cur_pos:dst_off] = FILL * (dst_off - cur_pos)
        content_len = e.size + e.name_len
        buf[dst_off : dst_off + content_len] = payloads[i][:content_len]
        cur_pos = dst_off + content_len
    vsct_off = offsets[KINDS]
    ENTRY.pack_into(buf, HEADER.size + KINDS * ENTRY.size, b"VSCT", vsct_off, 0, 0, 4, 0, len(info.vsct))
    if vsct_off > cur_pos:
        buf[cur_pos:vsct_off] = FILL * (vsct_off - cur_pos)
    buf[vsct_off : vsct_off + len(info.vsct)] = info.vsct
    cur_pos = vsct_off + len(info.vsct)
    if total > cur_pos:
        buf[cur_pos:total] = FILL * (total - cur_pos)
    return bytes(buf)


def fake_chnk_entries(info: DsfzInfo) -> list[Entry]:
    """Synthetic CHNK Entry objects matching `info.entries` + VSCT for diagnostics."""
    out = [
        Entry(
            tag="VEHC",
            offset=e.offset,
            size=e.size,
            version=e.version,
            align_log2=e.align_log2,
            name=e.name_raw.decode("ascii", "replace") if e.name_raw else None,
            name_raw=e.name_raw,
            reserved=e.flag,
        )
        for e in info.entries
    ]
    out.append(Entry(tag="VSCT", offset=info.vsct_offset, size=info.vsct_size, version=0, align_log2=4, name=None))
    return out
