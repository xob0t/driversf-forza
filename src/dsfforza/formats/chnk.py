"""Read Driver: San Francisco CHNK containers (.sp, .dngc, .fchunk).

Layout, little-endian:

    header  "CHNK" u32 total_size, u32 count, u32 version (3; bit 31 = LZW)
    entry   4cc tag, u32 offset (from this CHNK's start), u8 version,
            u8 name_len, u8 align_log2, u8 reserved, u32 size

When name_len is non-zero, a name of exactly that many bytes (no terminator)
follows the entry's data at offset + size. Any entry whose payload starts with
"CHNK" is a nested container. Only headers are read, so walking a whole
archive is cheap.

Layout rules the writer reproduces (checked byte for byte against
dngvehicles.sp):

- payloads are stored in entry order, each at a multiple of
  1 << align_log2 from the start of its CHNK, the first one following the
  entry table;
- the name sits right after the payload, but the space reserved before the
  next entry is the payload size rounded up to 4, plus the name, rounded up
  to the entry's own alignment;
- a nested CHNK's entry size equals its header's total_size;
- total_size is the end of the last payload and name, rounded up to the
  largest align_log2 among the entries;
- every gap is filled with '>'.
"""

from __future__ import annotations

import argparse
import contextlib
import struct
import sys
import weakref
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

MAGIC = b"CHNK"
HEADER = struct.Struct("<4sIII")
ENTRY = struct.Struct("<4sIBBBBI")
FILL = b">"
_FILL_BUF = FILL * 4096
COPY_BLOCK = 1 << 20
_HEADER_PACK_INTO = HEADER.pack_into
_ENTRY_PACK_INTO = ENTRY.pack_into
_TAG_BYTES: dict[str, bytes] = {}
# Entries per CHNK the game's vanilla reader holds: root entries of an archive, children
# of a DRSP (research/spool-limits.md). dsfcars.asi [archive] lifts it for the root.
ENTRY_LIMIT = 1100
# The largest CHNK: total_size and every entry offset are u32 (HEADER, ENTRY), so one
# file holds at most 4 GiB - 1 bytes.
SIZE_LIMIT = 0xFFFFFFFF


@dataclass(slots=True)
class Entry:
    tag: str
    offset: int  # absolute file offset of the payload in the source file
    size: int
    version: int
    align_log2: int
    name: str | None
    children: list[Entry] | None = field(default=None)
    name_raw: bytes = b""
    reserved: int = 0
    chunk_version: int = 3  # raw header version of a nested CHNK, LZW bit included
    payload: bytes | None = None  # replaces the source bytes of a leaf when writing
    _raw_meta: tuple | None = field(default=None, repr=False, compare=False)

    @property
    def is_chunk(self) -> bool:
        return self.children is not None

    def _meta_snapshot(self, index: int = -1) -> tuple:
        return (
            index,
            self.tag,
            self.offset,
            self.size,
            self.version,
            self.align_log2,
            self.name,
            self.name_raw,
            self.reserved,
            self.chunk_version,
            len(self.children) if self.children is not None else -1,
        )

    def __deepcopy__(self, memo: dict[int, Any]) -> Entry:
        src_children = self.children
        children = [c.__deepcopy__(memo) for c in src_children] if src_children is not None else None
        pl = bytearray(self.payload) if isinstance(self.payload, bytearray) else self.payload
        out = Entry(
            self.tag,
            self.offset,
            self.size,
            self.version,
            self.align_log2,
            self.name,
            children,
            self.name_raw,
            self.reserved,
            self.chunk_version,
            pl,
            self._raw_meta,
        )
        memo[id(self)] = out
        return out


class _LazyEntry(Entry):
    """Depth-stopped container Entry that parses its subtree on first `.children` access."""

    __slots__ = ("_lazy_path", "_lazy_stream_ref")

    def __init__(
        self,
        tag: str,
        offset: int,
        size: int,
        version: int,
        align_log2: int,
        name: str | None,
        name_raw: bytes,
        reserved: int,
        chunk_version: int,
        raw_meta: tuple,
        lazy_path: str,
        lazy_stream_ref,
    ) -> None:
        self._lazy_path: str | None = lazy_path
        self._lazy_stream_ref = lazy_stream_ref
        Entry.__init__(
            self,
            tag,
            offset,
            size,
            version,
            align_log2,
            name,
            None,
            name_raw,
            reserved,
            chunk_version,
            None,
            raw_meta,
        )
        self._lazy_path = lazy_path
        self._lazy_stream_ref = lazy_stream_ref

    @property
    def is_chunk(self) -> bool:
        return self._lazy_path is not None or Entry.children.__get__(self) is not None

    @property
    def children(self) -> list[Entry] | None:
        path = self._lazy_path
        if path is not None:
            ref = self._lazy_stream_ref
            stream = ref() if ref is not None else None
            if stream is not None and not stream.closed:
                pos = stream.tell()
                try:
                    nested = read_chunk(stream, self.offset, depth=None)
                finally:
                    stream.seek(pos)
            else:
                with Path(path).open("rb") as f:
                    nested = read_chunk(f, self.offset, depth=None)
            self._lazy_path = None
            self._lazy_stream_ref = None
            Entry.children.__set__(self, nested.entries)
            self.chunk_version = nested.version | (0x80000000 if nested.compressed else 0)
        return Entry.children.__get__(self)

    @children.setter
    def children(self, value: list[Entry] | None) -> None:
        self._lazy_path = None
        self._lazy_stream_ref = None
        Entry.children.__set__(self, value)


@dataclass(slots=True)
class Chunk:
    offset: int
    total_size: int
    version: int
    compressed: bool
    entries: list[Entry]


def read_chunk(stream: BinaryIO, base: int = 0, depth: int | None = None) -> Chunk:
    """Read the CHNK at ``base``; recurse ``depth`` levels (None = unlimited). A file
    on disk is read through a memory map (a whole archive is about a million small
    reads); other streams by seek and read."""
    view_fn = getattr(stream, "view_part", None)
    if view_fn is not None:
        viewed = view_fn(base)
        if viewed is not None:
            mv, bias = viewed
            return _read_chunk_mv(mv, base - bias, depth, bias)
    part_fn = getattr(stream, "mapped_part", None)
    if part_fn is not None:
        mapped = part_fn(base)
        if mapped is not None:
            view, bias = mapped
            try:
                mv = memoryview(view)
                try:
                    return _read_chunk_mv(mv, base - bias, depth, bias)
                finally:
                    mv.release()
            finally:
                view.close()
    view = _mapped(stream)
    if view is None:
        return _read_chunk(_read_at_fn(stream), base, depth)
    try:
        mv = memoryview(view)
        try:
            return _read_chunk_mv(mv, base, depth)
        finally:
            mv.release()
    finally:
        view.close()


_ROOTS: OrderedDict[tuple[str, int, int], Chunk] = OrderedDict()
_ROOT_CACHE_SIZE = 2  # before + after archives in render_diff without holding extra shard trees per worker
_MISSING = object()


def find(entries: list[Entry], tag: str, default: Any = _MISSING) -> Any:
    """First entry in ``entries`` with FourCC ``tag``; raises ``StopIteration`` unless ``default`` is given."""
    for entry in entries:
        if entry.tag == tag:
            return entry
    if default is not _MISSING:
        return default
    raise StopIteration(tag)


def child(entry: Entry, tag: str, default: Any = _MISSING) -> Any:
    """First direct child of ``entry`` with FourCC ``tag``; raises ``StopIteration`` unless ``default`` is given."""
    return find(entry.children or [], tag, default)


def parse_entry(stream: BinaryIO, orig: Entry, depth: int | None = None) -> Entry:
    """Return a copy of shallow entry ``orig`` with its nested children parsed from ``stream``."""
    return Entry(
        orig.tag,
        orig.offset,
        orig.size,
        orig.version,
        orig.align_log2,
        orig.name,
        read_chunk(stream, orig.offset, depth=depth).entries,
        orig.name_raw,
        orig.reserved,
        orig.chunk_version,
    )


def leaf_bytes(stream: BinaryIO, entry: Entry) -> bytes:
    """A leaf entry's bytes: its edited ``payload`` if set, else read from ``stream``."""
    pl = entry.payload
    if pl is not None:
        return pl
    slice_fn = getattr(stream, "read_slice", None)
    if slice_fn is not None:
        return slice_fn(entry.offset, entry.size)
    stream.seek(entry.offset)
    return stream.read(entry.size)


class MappedStream:
    """Read-only wrapper holding one mmap + memoryview for the lifetime of a `with` block so
    repeated `read_chunk` / `parse_entry` / `leaf_bytes` calls on a large archive never recreate
    OS mmaps or issue seek/read syscalls. Falls back transparently on Emscripten/non-files."""

    __slots__ = ("__weakref__", "_closed", "_mm", "_mv", "_stream", "name")

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self._closed = False
        self.name = getattr(stream, "name", None)
        mm = _mapped(stream)
        self._mm = mm
        self._mv = memoryview(mm) if mm is not None else None

    def view_part(self, pos: int):
        mv = self._mv
        if mv is not None and 0 <= pos <= len(mv):
            return mv, 0
        return None

    def read_slice(self, offset: int, size: int) -> bytes:
        mv = self._mv
        if mv is not None:
            return bytes(mv[offset : offset + size])
        self._stream.seek(offset)
        return self._stream.read(size)

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._stream.seek(offset, whence)

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def tell(self) -> int:
        return self._stream.tell()

    def fileno(self) -> int:
        return self._stream.fileno()

    @property
    def closed(self) -> bool:
        return self._closed or self._stream.closed

    def close(self) -> None:
        self._closed = True
        if self._mv is not None:
            self._mv.release()
            self._mv = None
        if self._mm is not None:
            self._mm.close()
            self._mm = None

    def __enter__(self) -> MappedStream:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


@contextlib.contextmanager
def mapped_view(stream: BinaryIO):
    """Yield a `MappedStream` (single mmap for the `with` block) unless `stream` already
    exposes `view_part` (e.g. `MultiStream` / `MappedStream`)."""
    if getattr(stream, "view_part", None) is not None:
        yield stream
        return
    ms = MappedStream(stream)
    try:
        yield ms
    finally:
        ms.close()


def read_root(stream: BinaryIO) -> Chunk:
    """read_chunk(stream, 0) for code that only looks at the tree: read once per file
    (path, size and modification time) in this process and shared (LRU of the last
    _ROOT_CACHE_SIZE archives, so before/after diffs don't thrash), so several lookups in
    one archive (a port_batch worker's vanilla materials, buffer and paints) parse its
    230,000 entries once. Other streams are read every time. Don't change what it returns."""
    import os

    name = getattr(stream, "name", None)
    try:
        st = os.fstat(stream.fileno())
        key = (os.path.realpath(os.fspath(name)), st.st_size, st.st_mtime_ns) if isinstance(name, (str, Path)) else None
    except (AttributeError, OSError, ValueError):
        key = None
    if key is None:
        return read_chunk(stream, 0)
    cached = _ROOTS.get(key)
    if cached is not None:
        _ROOTS.move_to_end(key)
        return cached
    position = stream.tell()
    if st.st_size >= 1 << 20:
        stream_ref = weakref.ref(stream)
        chunk = _read_chunk_lazy_root(stream, key[0], stream_ref)
    else:
        chunk = read_chunk(stream, 0)
    stream.seek(position)
    _ROOTS[key] = chunk
    while len(_ROOTS) > _ROOT_CACHE_SIZE:
        _ROOTS.popitem(last=False)
    return chunk


def _mapped(stream):
    """A read-only memory map of the file behind `stream`, or None (not a plain file)."""
    import io
    import mmap

    # Under Emscripten/Pyodide, mmap reads the entire file into the wasm heap on every call.
    if sys.platform == "emscripten" or not isinstance(stream, io.BufferedReader):
        return None
    try:
        saved = stream.tell()
        mm = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
        # On Windows, mmap.mmap(fd, 0) resets the OS file pointer to 0 without invalidating
        # BufferedReader's internal buffer; flush the buffer and restore the exact position.
        stream.seek(0, 2)
        stream.seek(saved)
    except (OSError, ValueError):  # empty file, or no file descriptor
        return None
    return mm


_TAG_CACHE: dict[bytes, str] = {}
_HEADER_UNPACK_FROM = HEADER.unpack_from
_HEADER_SIZE = HEADER.size
_ENTRY_ITER_UNPACK = ENTRY.iter_unpack
_ENTRY_UNPACK_FROM = ENTRY.unpack_from
_ENTRY_SIZE = ENTRY.size


def _decode_tag(raw: bytes) -> str:
    tag = _TAG_CACHE.get(raw)
    if tag is None:
        tag = raw.decode("latin-1")
        _TAG_CACHE[raw] = tag
    return tag


def _read_at_fn(stream: BinaryIO):
    """Return a ``(pos, n) -> bytes`` reader for ``stream``. Uses ``os.pread`` with a single
    filesystem-block (``st_blksize``) window on a plain BufferedReader when available (e.g.
    Emscripten, where mmap copies the whole file and Python 3.14's 128 KiB BufferedReader
    read-ahead would otherwise amplify random CHNK header seeks)."""
    import io
    import os

    if isinstance(stream, io.BufferedReader) and hasattr(os, "pread"):
        try:
            fd = stream.fileno()
            blk = os.fstat(fd).st_blksize or 4096
        except (AttributeError, OSError, ValueError):
            fd = None
            blk = 0
        if fd is not None:
            buf = b""
            buf_pos = 0

            def pread_exact(pos: int, n: int) -> bytes:
                out = os.pread(fd, n, pos)
                if len(out) == n or not out:
                    return out
                parts = [out]
                got = len(out)
                while got < n:
                    part = os.pread(fd, n - got, pos + got)
                    if not part:
                        break
                    parts.append(part)
                    got += len(part)
                return b"".join(parts)

            def pread_at(pos: int, n: int) -> bytes:
                nonlocal buf, buf_pos
                if n <= 0:
                    return b""
                if buf_pos <= pos and pos + n <= buf_pos + len(buf):
                    off = pos - buf_pos
                    return buf[off : off + n]
                if n >= blk:
                    return pread_exact(pos, n)
                buf_pos = pos
                buf = pread_exact(pos, blk)
                return buf[:n]

            return pread_at

    def read_at(pos: int, n: int) -> bytes:
        stream.seek(pos)
        return stream.read(n)

    return read_at


def _read_chunk_lazy_root(stream: BinaryIO, lazy_path: str, stream_ref) -> Chunk:
    """Parse root + depth-1 entries (VEHC/SSIC children like MDXN/NONR) and defer deeper
    subtrees to on-demand `_LazyEntry.children` loading."""
    view = _mapped(stream)
    if view is None:
        return _read_chunk(_read_at_fn(stream), 0, 1, lazy_path, stream_ref)
    try:
        mv = memoryview(view)
        try:
            return _read_chunk_mv(mv, 0, 1, 0, lazy_path, stream_ref)
        finally:
            mv.release()
    finally:
        view.close()


def _read_chunk_mv_lazy(
    mv: memoryview,
    base: int,
    table_start: int,
    table_end: int,
    bias: int,
    lazy_path: str,
    stream_ref,
) -> list[Entry]:
    entries: list[Entry] = []
    append = entries.append
    tag_get = _TAG_CACHE.get
    mv_len = len(mv)
    for idx, (tag_b, offset, ver, name_len, align, reserved, size) in enumerate(
        _ENTRY_ITER_UNPACK(mv[table_start:table_end])
    ):
        start = base + offset
        if name_len:
            name_raw = bytes(mv[start + size : start + size + name_len])
            name: str | None = name_raw.split(b"\0", 1)[0].decode("latin-1")
        else:
            name_raw = b""
            name = None
        tag = tag_get(tag_b)
        if tag is None:
            tag = tag_b.decode("latin-1")
            _TAG_CACHE[tag_b] = tag
        if (
            size >= _HEADER_SIZE
            and start + _HEADER_SIZE <= mv_len
            and mv[start] == 67
            and mv[start : start + 4] == MAGIC
        ):
            _, _, ncount, nver = _HEADER_UNPACK_FROM(mv, start)
            raw_meta = (idx, tag, start + bias, size, ver, align, name, name_raw, reserved, nver, ncount)
            append(
                _LazyEntry(
                    tag, start + bias, size, ver, align, name, name_raw, reserved, nver, raw_meta, lazy_path, stream_ref
                )
            )
        else:
            e = Entry(tag, start + bias, size, ver, align, name, name_raw=name_raw, reserved=reserved)
            e._raw_meta = e._meta_snapshot(idx)
            append(e)
    return entries


def _read_chunk_mv(
    mv: memoryview,
    base: int,
    depth: int | None,
    bias: int = 0,
    lazy_path: str | None = None,
    stream_ref=None,
) -> Chunk:
    magic, total_size, count, version = _HEADER_UNPACK_FROM(mv, base)
    if magic != MAGIC:
        raise ValueError(f"no CHNK at {base + bias:#x}: {magic!r}")
    table_start = base + _HEADER_SIZE
    table_end = table_start + count * _ENTRY_SIZE
    mv_len = len(mv)
    if table_end > mv_len:
        raise struct.error(f"unpack requires a buffer of {_ENTRY_SIZE} bytes")
    if depth == 0 and lazy_path is not None:
        entries = _read_chunk_mv_lazy(mv, base, table_start, table_end, bias, lazy_path, stream_ref)
        return Chunk(base + bias, total_size, version & 0x7FFFFFFF, bool(version & 0x80000000), entries)
    entries: list[Entry] = []
    append = entries.append
    tag_get = _TAG_CACHE.get
    entry_cls = Entry
    hdr_size = _HEADER_SIZE
    ent_size = _ENTRY_SIZE
    entry_unpack = _ENTRY_UNPACK_FROM
    recurse = depth != 0
    next_depth = None if depth is None else depth - 1
    idx = 0
    pos = table_start
    while pos < table_end:
        tag_b, offset, ver, name_len, align, reserved, size = entry_unpack(mv, pos)
        pos += ent_size
        start = base + offset
        if name_len:
            name_raw = bytes(mv[start + size : start + size + name_len])
            name: str | None = name_raw.split(b"\0", 1)[0].decode("latin-1")
        else:
            name_raw = b""
            name = None
        tag = tag_get(tag_b)
        if tag is None:
            tag = tag_b.decode("latin-1")
            _TAG_CACHE[tag_b] = tag
        abs_off = start + bias
        if (
            recurse
            and size >= hdr_size
            and start + 4 <= mv_len
            and mv[start] == 67
            and mv[start + 1] == 72
            and mv[start + 2] == 78
            and mv[start + 3] == 75
        ):
            nested = _read_chunk_mv(mv, start, next_depth, bias, lazy_path, stream_ref)
            children = nested.entries
            cver = nested.version | (0x80000000 if nested.compressed else 0)
            raw_meta = (idx, tag, abs_off, size, ver, align, name, name_raw, reserved, cver, len(children))
            append(entry_cls(tag, abs_off, size, ver, align, name, children, name_raw, reserved, cver, None, raw_meta))
        else:
            raw_meta = (idx, tag, abs_off, size, ver, align, name, name_raw, reserved, 3, -1)
            append(entry_cls(tag, abs_off, size, ver, align, name, None, name_raw, reserved, 3, None, raw_meta))
        idx += 1
    return Chunk(base + bias, total_size, version & 0x7FFFFFFF, bool(version & 0x80000000), entries)


def _read_chunk_lazy(read_at, base: int, table: bytes, lazy_path: str, stream_ref) -> list[Entry]:
    entries: list[Entry] = []
    append = entries.append
    for idx, (tag_b, offset, ver, name_len, align, reserved, size) in enumerate(_ENTRY_ITER_UNPACK(table)):
        start = base + offset
        if name_len:
            name_raw = read_at(start + size, name_len)
            name: str | None = name_raw.split(b"\0", 1)[0].decode("latin-1")
        else:
            name_raw = b""
            name = None
        tag = _decode_tag(tag_b)
        hdr = read_at(start, _HEADER_SIZE) if size >= _HEADER_SIZE else b""
        if len(hdr) == _HEADER_SIZE and hdr[:4] == MAGIC:
            _, _, ncount, nver = _HEADER_UNPACK_FROM(hdr, 0)
            raw_meta = (idx, tag, start, size, ver, align, name, name_raw, reserved, nver, ncount)
            append(
                _LazyEntry(
                    tag, start, size, ver, align, name, name_raw, reserved, nver, raw_meta, lazy_path, stream_ref
                )
            )
        else:
            e = Entry(tag, start, size, ver, align, name, name_raw=name_raw, reserved=reserved)
            e._raw_meta = e._meta_snapshot(idx)
            append(e)
    return entries


def _read_chunk(
    read_at,
    base: int,
    depth: int | None,
    lazy_path: str | None = None,
    stream_ref=None,
) -> Chunk:
    magic, total_size, count, version = HEADER.unpack(read_at(base, HEADER.size))
    if magic != MAGIC:
        raise ValueError(f"no CHNK at {base:#x}: {magic!r}")
    table = read_at(base + HEADER.size, count * ENTRY.size)
    if len(table) != count * ENTRY.size:  # cut short, as the entry-by-entry reads failed
        raise struct.error(f"unpack requires a buffer of {ENTRY.size} bytes")
    if depth == 0 and lazy_path is not None:
        entries = _read_chunk_lazy(read_at, base, table, lazy_path, stream_ref)
        return Chunk(base, total_size, version & 0x7FFFFFFF, bool(version & 0x80000000), entries)
    raw = list(ENTRY.iter_unpack(table))
    entries = []
    for tag, offset, ver, name_len, align, reserved, size in raw:
        start = base + offset
        name_raw = b""
        if name_len:
            name_raw = read_at(start + size, name_len)
        name = name_raw.split(b"\0", 1)[0].decode("latin-1") if name_len else None
        entries.append(Entry(_decode_tag(tag), start, size, ver, align, name, name_raw=name_raw, reserved=reserved))
    for idx, entry in enumerate(entries):
        if depth != 0 and entry.size >= HEADER.size and read_at(entry.offset, 4) == MAGIC:
            next_depth = None if depth is None else depth - 1
            nested = _read_chunk(read_at, entry.offset, next_depth, lazy_path, stream_ref)
            entry.children = nested.entries
            entry.chunk_version = nested.version | (0x80000000 if nested.compressed else 0)
        entry._raw_meta = entry._meta_snapshot(idx)
    return Chunk(base, total_size, version & 0x7FFFFFFF, bool(version & 0x80000000), entries)


def _layout_size(entries: list[Entry]) -> int:
    """Fast iterative total_size computation for a CHNK without building offset/size lists
    or incurring Python recursion overhead across thousands of nested entries."""
    hdr_sz = _HEADER_SIZE
    ent_sz = _ENTRY_SIZE
    # Explicit stack of [entries, index, position, largest] frames.
    stack: list[list[Any]] = [[entries, 0, hdr_sz + ent_sz * len(entries), 0]]
    while True:
        frame = stack[-1]
        cur_entries = frame[0]
        i = frame[1]
        n = len(cur_entries)
        pos = frame[2]
        largest = frame[3]
        descended = False
        while i < n:
            entry = cur_entries[i]
            al = entry.align_log2
            largest = max(largest, al)
            mask = (1 << al) - 1
            if mask:
                pos = (pos + mask) & ~mask
            ch = entry.children
            if ch is not None:
                frame[1] = i
                frame[2] = pos
                frame[3] = largest
                stack.append([ch, 0, hdr_sz + ent_sz * len(ch), 0])
                descended = True
                break
            pl = entry.payload
            size = len(pl) if pl is not None else entry.size
            pos = (pos + ((size + 3) & ~3) + len(entry.name_raw) + mask) & ~mask
            i += 1
        if descended:
            continue
        if largest:
            lmask = (1 << largest) - 1
            pos = (pos + lmask) & ~lmask
        stack.pop()
        if not stack:
            return pos
        parent = stack[-1]
        p_entry = parent[0][parent[1]]
        p_mask = (1 << p_entry.align_log2) - 1
        parent[2] = (parent[2] + ((pos + 3) & ~3) + len(p_entry.name_raw) + p_mask) & ~p_mask
        parent[1] += 1


def entry_size(entry: Entry, memo: dict | None = None) -> int:
    ch = entry.children
    if ch is not None:
        return _layout_size(ch) if memo is None else layout(ch, memo)[0]
    pl = entry.payload
    return len(pl) if pl is not None else entry.size


def layout(entries: list[Entry], memo: dict | None = None) -> tuple[int, list[int], list[int]]:
    """Return (total_size, payload offsets, payload sizes) for a CHNK holding entries.
    `memo` (id of a children list -> its layout, for one write_chunk call while the
    lists don't change): each nested chunk is laid out once, not once per level above it."""
    if memo is not None:
        hit = memo.get(id(entries))
        if hit is not None:
            return hit
    position = _HEADER_SIZE + _ENTRY_SIZE * len(entries)
    offsets: list[int] = []
    sizes: list[int] = []
    off_append = offsets.append
    sz_append = sizes.append
    largest = 0
    for entry in entries:
        al = entry.align_log2
        largest = max(largest, al)
        mask = (1 << al) - 1
        if mask:
            position = (position + mask) & ~mask
        ch = entry.children
        if ch is not None:
            size = _layout_size(ch) if memo is None else layout(ch, memo)[0]
        else:
            pl = entry.payload
            size = len(pl) if pl is not None else entry.size
        off_append(position)
        sz_append(size)
        position = (position + ((size + 3) & ~3) + len(entry.name_raw) + mask) & ~mask
    if largest:
        lmask = (1 << largest) - 1
        position = (position + lmask) & ~lmask
    out = position, offsets, sizes
    if memo is not None:
        memo[id(entries)] = out
    return out


def _fill(out: BinaryIO, start: int, target: int) -> None:
    n = target - start
    if n == 0:
        return
    if n < 0:
        raise ValueError(f"layout overlap: at {start:#x}, next payload at {target:#x}")
    if n <= 4096:
        out.write(_FILL_BUF[:n])
    else:
        out.write(FILL * n)


def _copy_raw(out: BinaryIO, source: BinaryIO, offset: int, size: int, tag: str) -> None:
    if size == 0:
        return
    slice_fn = getattr(source, "read_slice", None)
    if slice_fn is not None and size <= COPY_BLOCK:
        block = slice_fn(offset, size)
        if len(block) != size:
            raise EOFError(f"{tag}: source ended early")
        out.write(block)
        return
    source.seek(offset)
    remaining = size
    while remaining:
        block = source.read(min(remaining, COPY_BLOCK))
        if not block:
            raise EOFError(f"{tag}: source ended early")
        out.write(block)
        remaining -= len(block)


def _is_raw_copyable(entry: Entry, memo: dict, raw_memo: dict[int, bool] | None = None) -> bool:
    """True when a container entry's serialized bytes in ``source`` are guaranteed identical to
    recursive write_chunk (unmodified metadata, same size, exact child order, and every
    descendant sits at its exact laid-out offset with no replacement payload or metadata change)."""
    if raw_memo is not None:
        hit = raw_memo.get(id(entry))
        if hit is not None:
            return hit
    if (
        entry.children is None
        or entry.payload is not None
        or not entry.children
        or entry._raw_meta is None
        or entry._raw_meta[1:] != entry._meta_snapshot()[1:]
    ):
        if raw_memo is not None:
            raw_memo[id(entry)] = False
        return False
    sub_total, sub_offsets, sub_sizes = layout(entry.children, memo)
    if sub_total != entry.size:
        if raw_memo is not None:
            raw_memo[id(entry)] = False
        return False
    base = entry.offset
    for idx, (c, rel_off, c_size) in enumerate(zip(entry.children, sub_offsets, sub_sizes, strict=True)):
        if (
            c.payload is not None
            or c._raw_meta is None
            or c._raw_meta != c._meta_snapshot(idx)
            or c.offset != base + rel_off
            or c.size != c_size
        ):
            if raw_memo is not None:
                raw_memo[id(entry)] = False
            return False
        if c.children is not None and not _is_raw_copyable(c, memo, raw_memo):
            if raw_memo is not None:
                raw_memo[id(entry)] = False
            return False
    if raw_memo is not None:
        raw_memo[id(entry)] = True
    return True


def write_chunk(
    out: BinaryIO,
    source: BinaryIO | None,
    entries: list[Entry],
    version: int = 3,
    _memo: dict | None = None,
    _raw_memo: dict[int, bool] | None = None,
) -> int:
    """Write a CHNK holding ``entries`` at the current position of ``out``.

    Leaves without a ``payload`` are copied from ``source`` at their original
    offset. Returns the number of bytes written.
    """
    if _memo is None:
        _memo = {}
    if _raw_memo is None:
        _raw_memo = {}
    total, offsets, sizes = layout(entries, _memo)
    n_entries = len(entries)
    position = _HEADER_SIZE + _ENTRY_SIZE * n_entries
    hdr = bytearray(position)
    _HEADER_PACK_INTO(hdr, 0, MAGIC, total, n_entries, version)
    tag_bytes = _TAG_BYTES
    pack_entry = _ENTRY_PACK_INTO
    pos = _HEADER_SIZE
    ent_sz = _ENTRY_SIZE
    for entry, offset, size in zip(entries, offsets, sizes):
        tb = tag_bytes.get(entry.tag)
        if tb is None:
            tb = entry.tag.encode("latin-1")
            tag_bytes[entry.tag] = tb
        pack_entry(hdr, pos, tb, offset, entry.version, len(entry.name_raw), entry.align_log2, entry.reserved, size)
        pos += ent_sz
    out.write(hdr)
    for entry, offset, size in zip(entries, offsets, sizes):
        if offset != position:
            _fill(out, position, offset)
        ch = entry.children
        if ch is not None:
            if source is not None and entry.size == size and _is_raw_copyable(entry, _memo, _raw_memo):
                _copy_raw(out, source, entry.offset, size, entry.tag)
            else:
                write_chunk(out, source, ch, entry.chunk_version, _memo, _raw_memo)
        else:
            pl = entry.payload
            if pl is not None:
                out.write(pl)
            else:
                if source is None:
                    raise ValueError(f"{entry.tag}: no payload and no source file")
                _copy_raw(out, source, entry.offset, size, entry.tag)
        name_raw = entry.name_raw
        if name_raw:
            out.write(name_raw)
        position = offset + size + len(name_raw)
    if total != position:
        _fill(out, position, total)
    return total


def walk(entries: list[Entry], path: tuple[int, ...] = ()) -> Iterator[tuple[tuple[int, ...], Entry]]:
    for index, entry in enumerate(entries):
        here = path + (index,)
        yield here, entry
        if entry.children:
            yield from walk(entry.children, here)


def walk_collapsed(entries: list[Entry], path: tuple[int, ...] = ()) -> Iterator[tuple[tuple[int, ...], Entry, int]]:
    """Like walk, but a run of siblings sharing tag and name yields only its first
    member (with its subtree) plus the run length."""
    index = 0
    while index < len(entries):
        entry = entries[index]
        run = 1
        while (
            index + run < len(entries)
            and entries[index + run].tag == entry.tag
            and entries[index + run].name == entry.name
        ):
            run += 1
        here = path + (index,)
        yield here, entry, run
        if entry.children:
            yield from walk_collapsed(entry.children, here)
        index += run


def resolve(entries: list[Entry], path: str) -> Entry:
    """Resolve a dotted index path such as ``12.0.3``."""
    entry = None
    for part in path.split("."):
        if entries is None:
            raise KeyError(f"{path}: not a container")
        entry = entries[int(part)]
        entries = entry.children
    if entry is None:
        raise KeyError(path)
    return entry


def describe(entry: Entry) -> str:
    name = f" '{entry.name}'" if entry.name else ""
    kind = f"[{len(entry.children)}]" if entry.is_chunk else ""
    return f"{entry.tag}{kind} off={entry.offset:#x} size={entry.size:#x} v{entry.version} a{entry.align_log2}{name}"


def cmd_tree(args: argparse.Namespace) -> None:
    with Path(args.file).open("rb") as stream:
        root = read_chunk(stream, 0, None if args.path or args.depth is None else args.depth)
        print(
            f"CHNK v{root.version} entries={len(root.entries)} size={root.total_size:#x}"
            f"{' LZW' if root.compressed else ''}"
        )
        entries = root.entries
        if args.path:
            entry = resolve(entries, args.path)
            print(f"{args.path} {describe(entry)}")
            entries, prefix = entry.children or [], tuple(int(p) for p in args.path.split("."))
        else:
            prefix = ()
        if args.full:
            rows = ((path, entry, 1) for path, entry in walk(entries, prefix))
        else:
            rows = walk_collapsed(entries, prefix)
        for path, entry, run in rows:
            if args.depth is not None and len(path) - len(prefix) > args.depth + 1:
                continue
            more = f"  (x{run})" if run > 1 else ""
            print(f"{'  ' * (len(path) - len(prefix))}{'.'.join(map(str, path))} {describe(entry)}{more}")


def cmd_list(args: argparse.Namespace) -> None:
    with Path(args.file).open("rb") as stream:
        root = read_chunk(stream, 0, 0)
        for index, entry in enumerate(root.entries):
            if args.tag and entry.tag != args.tag:
                continue
            print(f"{index}\t{entry.tag}\t{entry.offset:#x}\t{entry.size:#x}\t{entry.version}\t{entry.name or ''}")


def cmd_tags(args: argparse.Namespace) -> None:
    from collections import Counter

    with Path(args.file).open("rb") as stream:
        root = read_chunk(stream, 0, args.depth)
    counts: Counter[tuple[int, str]] = Counter()
    for path, entry in walk(root.entries):
        counts[(len(path), entry.tag)] += 1
    for (level, tag), count in sorted(counts.items()):
        print(f"{level}\t{tag}\t{count}")


def cmd_extract(args: argparse.Namespace) -> None:
    with Path(args.file).open("rb") as stream:
        entry = resolve(read_chunk(stream, 0).entries, args.path)
        stream.seek(entry.offset)
        data = stream.read(entry.size)
    Path(args.out).write_bytes(data)
    print(f"wrote {len(data):#x} bytes of {describe(entry)} to {args.out}")


def cmd_rebuild(args: argparse.Namespace) -> None:
    import hashlib

    with Path(args.file).open("rb") as source, Path(args.out).open("w+b") as out:
        root = read_chunk(source, 0)
        write_chunk(out, source, root.entries, root.version | (0x80000000 if root.compressed else 0))
        if not args.verify:
            return
        digests = []
        for stream in (source, out):
            stream.seek(0)
            digest = hashlib.sha256()
            while block := stream.read(COPY_BLOCK):
                digest.update(block)
            digests.append(digest.hexdigest())
    print(f"source  {digests[0]}\nrebuilt {digests[1]}\n{'identical' if digests[0] == digests[1] else 'DIFFERENT'}")
    if digests[0] != digests[1]:
        raise SystemExit(1)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(required=True)

    tree = sub.add_parser("tree", help="print the nested chunk tree")
    tree.add_argument("file")
    tree.add_argument("path", nargs="?", help="dotted index path to start from, e.g. 0.2")
    tree.add_argument("--depth", type=int, default=None, help="levels to descend (default: all)")
    tree.add_argument(
        "--full", action="store_true", help="print every sibling instead of collapsing runs with the same tag and name"
    )
    tree.set_defaults(func=cmd_tree)

    lst = sub.add_parser("list", help="list top-level entries as TSV")
    lst.add_argument("file")
    lst.add_argument("--tag", help="only entries with this FourCC")
    lst.set_defaults(func=cmd_list)

    tags = sub.add_parser("tags", help="count FourCCs per nesting level")
    tags.add_argument("file")
    tags.add_argument("--depth", type=int, default=None)
    tags.set_defaults(func=cmd_tags)

    extract = sub.add_parser("extract", help="write one entry's payload to a file")
    extract.add_argument("file")
    extract.add_argument("path", help="dotted index path, e.g. 3.1")
    extract.add_argument("out")
    extract.set_defaults(func=cmd_extract)

    rebuild = sub.add_parser("rebuild", help="re-serialize an archive from its parsed tree")
    rebuild.add_argument("file")
    rebuild.add_argument("out")
    rebuild.add_argument("--verify", action="store_true", help="compare SHA-256 of input and output")
    rebuild.set_defaults(func=cmd_rebuild)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
