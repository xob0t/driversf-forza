"""Format-level lossless compression (DSFZ v1) for car.sp packages.

Both the desktop builder and the browser Web Builder write the same portable
DSFZ v1 container when car compression is enabled (default ``deflate``).
``dsfcars.asi`` (capability ``archive.compressed_packages``) validates the
header and VSCT at startup without decompressing, and inflates each VEHC entry
on demand on its background streaming thread.

Layout (little-endian, packed, matching ``DsfzHeader`` / ``DsfzEntry`` in
``tools/asi/src/mod_archive.cpp``):

    Header (32 bytes):
      0x00  4s  magic          = b"DSFZ"
      0x04  u32 format_version = 1
      0x08  u32 codec          = 1 (raw DEFLATE, RFC 1951)
      0x0C  u32 root_version   = 3 or 4 (vehicle_spool.root_version)
      0x10  u32 entry_count    = 3 (VEHC kinds 0, 1, 2)
      0x14  u32 flags          = 0
      0x18  u32 vsct_offset    = offset of 84-byte uncompressed VSCT
      0x1C  u32 vsct_size      = 84 (3 * 28 bytes)

    Entries (3 * 40 bytes = 120 bytes):
      0x00  16s chnk_entry     = Reflections ENTRY struct (<4sIBBBBI)
      0x10  u32 nonr_size      = NONR child size inside this VEHC (0 if none)
      0x14  u32 stored_offset  = byte offset of raw-DEFLATE VEHC stream
      0x18  u32 stored_size    = byte length of raw-DEFLATE VEHC stream
      0x1C  u32 unpacked_size  = exact uncompressed span (= vehicle_spool.entry_span)
      0x20  u32 name_offset    = byte offset of uncompressed name (0 when name_len == 0)
      0x24  u32 crc32          = IEEE 802.3 CRC-32 of the unpacked_size bytes

    Body:
      - Uncompressed VSCT (84 bytes)
      - Uncompressed entry names (if any)
      - Raw-DEFLATE VEHC payloads (each compressing ``plain[offset : offset + span]``)
"""

from __future__ import annotations

import io
import struct
import sys
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from dsfforza.formats import vehicle_spool
from dsfforza.formats.chnk import ENTRY, FILL, HEADER, MAGIC, Entry, read_chunk
from dsfforza.formats.vehicles import VSCT_RECORD

MAGIC_DSFZ = b"DSFZ"
FORMAT_VERSION = 1
CODEC_DEFLATE = 1
CAPABILITY = "archive.compressed_packages"
DEFAULT = "deflate"
CHOICES = ("deflate", "off")
DEFLATE_LEVEL = 6
KINDS = 3
VSCT_SIZE = KINDS * VSCT_RECORD.size  # 84 bytes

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
        help="lossless car.sp compression (default: %(default)s; 'off' writes plain CHNK)",
    )


def normalize_mode(mode: str | None) -> str:
    if mode is None:
        return DEFAULT
    value = str(mode).strip().lower()
    if value not in CHOICES:
        raise ValueError(f"unsupported car compression mode {mode!r} (expected one of {CHOICES})")
    return value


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


def _parse_dsfz_entry(mv: memoryview, index: int, n: int) -> tuple[DsfzEntryInfo, int]:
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
    )
    return info, read


def parse_dsfz(data: bytes | bytearray | memoryview) -> DsfzInfo:
    """Validate and parse a DSFZ v1 header, entry table, names and VSCT without inflating."""
    mv = memoryview(data)
    n = len(mv)
    if n < DSFZ_HEADER.size:
        raise ValueError("DSFZ header cut short")
    magic, fmt_ver, codec, root_ver, count, flags, vsct_off, vsct_size = DSFZ_HEADER.unpack_from(mv, 0)
    if magic != MAGIC_DSFZ:
        raise ValueError(f"not a DSFZ container (magic {magic!r})")
    if fmt_ver != FORMAT_VERSION or codec != CODEC_DEFLATE or count != KINDS or flags != 0:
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
        entry, read = _parse_dsfz_entry(mv, i, n)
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


def inflate_entry(data: bytes | bytearray | memoryview, entry: DsfzEntryInfo) -> bytes:
    """Inflate one DSFZ VEHC entry and check CRC-32, CHNK header, name and NONR size."""
    mv = memoryview(data)
    comp = mv[entry.stored_offset : entry.stored_offset + entry.stored_size]
    out = _inflate_raw(comp, entry.unpacked_size)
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


def _compress_payloads(payloads: list[memoryview], level: int, want: int) -> list[tuple[bytes, int]]:
    """Compress raw VEHC payloads, leasing extra jobpool slots without blocking when nested (#1070)."""

    def _compress_one(payload: memoryview) -> tuple[bytes, int]:
        return _deflate_raw(payload, level=level), zlib.crc32(payload) & 0xFFFFFFFF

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
    mv: memoryview, n: int, level: int, *, parallel: bool = True, max_workers: int | None = None
) -> tuple[list[tuple[bytes, int, int, int, int, int, int, int, bytes, bytes, int, int]], int]:
    """Read, validate, and raw-DEFLATE the 3 VEHC entries (in parallel on desktop for >=128 KiB)."""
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

    # Parallelize the 3 independent GIL-releasing zlib streams on desktop (100% bit-identical),
    # leasing slots from the shared jobpool and honoring max_workers so --jobs and active holds
    # are never exceeded.
    want = 1
    if parallel and sys.platform != "emscripten" and total_span >= (128 << 10):
        from dsfforza.build import jobpool

        cap = max(1, jobpool.capacity())
        limit = KINDS if max_workers is None else max(1, max_workers)
        want = min(KINDS, limit, cap)
    comp_crc = _compress_payloads([item[9] for item in raw_entries], level, want)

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
    level: int = DEFLATE_LEVEL,
    parallel: bool = True,
    max_workers: int | None = None,
) -> bytes:
    """Encode a plain CHNK v3/v4 car.sp as DSFZ v1 (or return bytes unchanged when mode=='off')."""
    resolved = normalize_mode(mode)
    if resolved == "off":
        return decompress_car_sp(plain_car_sp) if is_compressed(plain_car_sp) else bytes(plain_car_sp)
    if is_compressed(plain_car_sp):
        parse_dsfz(plain_car_sp)
        return bytes(plain_car_sp)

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

    packed_entries, peak = _compress_vehc_entries(mv, n, level, parallel=parallel, max_workers=max_workers)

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

    out = bytearray(cursor)
    DSFZ_HEADER.pack_into(
        out,
        0,
        MAGIC_DSFZ,
        FORMAT_VERSION,
        CODEC_DEFLATE,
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
    """Decode DSFZ v1 back into a plain CHNK v3/v4 car.sp (or return plain CHNK unchanged)."""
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
