"""Tests for Emscripten/Pyodide I/O paths (Part of #621):
- chnk._mapped and MultiStream.mapped_part return None under Emscripten (no whole-file mmap);
- chnk._read_chunk_lazy_root seek/read fallback matches mmap and defers depth-2+ subtrees;
- chnk._read_at_fn os.pread window avoids 128 KiB read-ahead and handles short reads;
- engine_sound.pck_ids reads AKPK LUTs and BKHD/DIDX/HIRC headers by seek/read, skipping DATA;
- engine_sound.vanilla_index cache key depends on pck size + mtime, not mount path.

No game data is read.

    uv run python -m tests emscripten_io
"""

from __future__ import annotations

import io
import mmap
import os
import struct
import sys
import tempfile
import weakref
from pathlib import Path
from unittest import mock

from tests.test_engine_sound_volume import _synthetic_bank

from dsfforza.build.port_batch import MultiStream
from dsfforza.convert import engine_sound as es
from dsfforza.formats import chnk


class _CountingStream:
    """File wrapper counting read calls and bytes read while disabling BufferedReader mmap."""

    def __init__(self, inner: io.BufferedReader) -> None:
        self._inner = inner
        self.reads = 0
        self.bytes_read = 0
        self.seeks = 0

    @property
    def closed(self) -> bool:
        return self._inner.closed

    def seek(self, pos: int, whence: int = 0) -> int:
        self.seeks += 1
        return self._inner.seek(pos, whence)

    def tell(self) -> int:
        return self._inner.tell()

    def read(self, n: int = -1) -> bytes:
        data = self._inner.read(n)
        self.reads += 1
        self.bytes_read += len(data)
        return data

    def __enter__(self) -> _CountingStream:
        return self

    def __exit__(self, *exc) -> None:
        self._inner.close()


def _leaf(tag: str, payload: bytes, align: int = 2, name: bytes = b"") -> chnk.Entry:
    e = chnk.Entry(tag, 0, len(payload), 1, align, name.decode("latin-1") or None, name_raw=name)
    e.payload = payload
    return e


def _container(tag: str, children: list[chnk.Entry], align: int = 4, name: bytes = b"", version: int = 3) -> chnk.Entry:
    return chnk.Entry(
        tag,
        0,
        0,
        1,
        align,
        name.decode("latin-1") or None,
        children=children,
        name_raw=name,
        chunk_version=version,
    )


def _sample_archive_bytes() -> bytes:
    """Multi-level CHNK archive with VEHC -> MDXN/NONR -> deeper containers and large leaves."""
    big_blob_a = b"\xaa" * 65536
    big_blob_b = b"\xbb" * 65536
    vehc_a = _container(
        "VEHC",
        [
            _container(
                "MDXN",
                [
                    _container("DRSP", [_container("TEXC", [_leaf("DXTC", big_blob_a, 4)])]),
                    _leaf("VXDT", b"\x11" * 128, 4),
                ],
                name=b"MDXN Root",
            ),
            _container("NONR", [_container("VSRT", [_leaf("SBAK", b"\x22" * 64), _leaf("VSVH", b"\x33" * 32)])]),
            _leaf("TINY", b"abcd"),
            _leaf("RAWB", b"NOT_A_CHNK_HEADER_DATA_BYTES"),
        ],
        name=b"CarA",
    )
    vehc_b = _container(
        "VEHC",
        [
            _container("MDXN", [_leaf("BIGB", big_blob_b, 4)], name=b"MDXN Root"),
            _container("NONR", [_leaf("VO3D", b"\x44" * 48)]),
        ],
        name=b"CarB",
    )
    ssic = _container("SSIC", [_container("NONR", [_leaf("SSLP", b"\x00" * 16)])])
    buf = io.BytesIO()
    chnk.write_chunk(buf, None, [ssic, vehc_a, vehc_b], version=3)
    return buf.getvalue()


def _entry_fields(entry: chnk.Entry) -> tuple:
    return (
        entry.tag,
        entry.offset,
        entry.size,
        entry.version,
        entry.align_log2,
        entry.name,
        entry.name_raw,
        entry.reserved,
        entry.chunk_version,
        entry.is_chunk,
        entry._raw_meta,
    )


def _assert_trees_equal(a: list[chnk.Entry], b: list[chnk.Entry]) -> None:
    assert len(a) == len(b)
    for ea, eb in zip(a, b, strict=True):
        assert _entry_fields(ea) == _entry_fields(eb)
        if ea.is_chunk:
            assert eb.is_chunk
            _assert_trees_equal(ea.children or [], eb.children or [])
        else:
            assert not eb.is_chunk
            assert ea.children is None and eb.children is None


def test_mapped_disabled_under_emscripten() -> None:
    payload = bytes(range(256)) * 16
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sample.sp"
        path.write_bytes(payload)
        with path.open("rb") as f:
            with mock.patch.object(sys, "platform", "emscripten"):
                assert chnk._mapped(f) is None
            mm = chnk._mapped(f)
            assert mm is not None
            mm.close()
        ms = MultiStream(path)
        try:
            with mock.patch.object(sys, "platform", "emscripten"):
                assert ms.mapped_part(0) is None
            mp = ms.mapped_part(0)
            assert mp is not None
            mp[0].close()
        finally:
            ms.close()


def test_lazy_root_seek_fallback_matches_mmap_and_defers_subtrees() -> None:
    raw = _sample_archive_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "archive.sp"
        path.write_bytes(raw)

        # Reference lazy root via mmap.
        with path.open("rb") as f_ref:
            root_mmap = chnk._read_chunk_lazy_root(f_ref, str(path), weakref.ref(f_ref))

        # Seek-mode fallback via _CountingStream (_mapped returns None).
        with path.open("rb") as raw_f:
            cs = _CountingStream(raw_f)
            root_seek = chnk._read_chunk_lazy_root(cs, str(path), weakref.ref(cs))
            # Root + depth-1 headers only: never touches the two 64 KiB leaf payloads.
            assert cs.bytes_read < 4096

            assert (root_seek.offset, root_seek.total_size, root_seek.version, root_seek.compressed) == (
                root_mmap.offset,
                root_mmap.total_size,
                root_mmap.version,
                root_mmap.compressed,
            )
            assert len(root_seek.entries) == len(root_mmap.entries)

            # Check depth-0 and depth-1 metadata match before materialising any _LazyEntry.
            for ea, eb in zip(root_seek.entries, root_mmap.entries, strict=True):
                assert _entry_fields(ea) == _entry_fields(eb)
                assert ea.children is not None and eb.children is not None
                for ca, cb in zip(ea.children, eb.children, strict=True):
                    assert type(ca) is type(cb)
                    assert _entry_fields(ca) == _entry_fields(cb)

            vehc_a_seek = root_seek.entries[1]
            vehc_b_seek = root_seek.entries[2]
            mdxn_a, nonr_a, tiny_a, rawb_a = vehc_a_seek.children
            mdxn_b, nonr_b = vehc_b_seek.children
            assert isinstance(mdxn_a, chnk._LazyEntry) and mdxn_a._lazy_path == str(path)
            assert isinstance(nonr_a, chnk._LazyEntry) and nonr_a._lazy_path == str(path)
            assert not isinstance(tiny_a, chnk._LazyEntry) and not tiny_a.is_chunk
            assert not isinstance(rawb_a, chnk._LazyEntry) and not rawb_a.is_chunk
            assert isinstance(mdxn_b, chnk._LazyEntry) and mdxn_b._lazy_path == str(path)
            assert isinstance(nonr_b, chnk._LazyEntry) and nonr_b._lazy_path == str(path)

            # Accessing only CarA/NONR.children resolves via seek/read without calling mmap
            # and leaves CarA/MDXN and CarB's subtrees deferred.
            with (
                mock.patch.object(sys, "platform", "emscripten"),
                mock.patch.object(mmap, "mmap", side_effect=AssertionError("mmap must not be called")),
            ):
                bytes_before = cs.bytes_read
                nonr_a_kids = nonr_a.children
                assert nonr_a_kids is not None and [c.tag for c in nonr_a_kids] == ["VSRT"]
                assert [c.tag for c in nonr_a_kids[0].children] == ["SBAK", "VSVH"]
                assert cs.bytes_read > bytes_before
                assert cs.bytes_read < 4096
                assert mdxn_a._lazy_path == str(path)
                assert mdxn_b._lazy_path == str(path)
                assert nonr_b._lazy_path == str(path)

        # Full recursive equality after resolving all lazy subtrees (even after stream closed),
        # still without calling mmap under Emscripten.
        with (
            mock.patch.object(sys, "platform", "emscripten"),
            mock.patch.object(mmap, "mmap", side_effect=AssertionError("mmap must not be called")),
        ):
            _assert_trees_equal(root_seek.entries, root_mmap.entries)

        # Round-trip write_chunk using the seek-parsed tree matches original bytes identically.
        rebuilt = io.BytesIO()
        with path.open("rb") as src:
            chnk.write_chunk(rebuilt, src, root_seek.entries, root_seek.version)
        assert rebuilt.getvalue() == raw


def test_read_at_fn_pread_window_and_short_reads() -> None:
    raw = _sample_archive_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "archive.sp"
        path.write_bytes(raw)

        pread_calls: list[tuple[int, int]] = []

        def fake_pread(_fd: int, n: int, pos: int) -> bytes:
            # Cap each return at 17 bytes to exercise the short-read loop.
            take = min(n, 17)
            pread_calls.append((pos, take))
            return raw[pos : pos + take]

        fake_stat = mock.MagicMock(st_blksize=64)
        with path.open("rb") as f:
            f.seek(123)
            with (
                mock.patch.object(os, "pread", fake_pread, create=True),
                mock.patch.object(os, "fstat", return_value=fake_stat),
            ):
                read_at = chnk._read_at_fn(f)
                assert read_at(0, 16) == raw[0:16]
                calls_after_first = len(pread_calls)
                # Adjacent read inside the 64-byte st_blksize window must hit cache (0 pread calls).
                assert read_at(16, 16) == raw[16:32]
                assert len(pread_calls) == calls_after_first
                # Read >= st_blksize bypasses window and returns exact bytes across short reads.
                assert read_at(32, 100) == raw[32:132]
                assert read_at(0, 0) == b""
                # File pointer on BufferedReader is untouched by os.pread.
                assert f.tell() == 123

            # End-to-end read_chunk under Emscripten with mocked os.pread matches normal read_chunk.
            ref = chnk.read_chunk(f, 0)
            with (
                mock.patch.object(sys, "platform", "emscripten"),
                mock.patch.object(os, "pread", fake_pread, create=True),
                mock.patch.object(os, "fstat", return_value=fake_stat),
            ):
                got = chnk.read_chunk(f, 0)
            _assert_trees_equal(got.entries, ref.entries)


def _build_akpk(
    banks: list[tuple[int, bytes]],
    streams: list[int],
    *,
    block: int = 16,
    lang_bytes: bytes = b"\x00" * 16,
) -> bytes:
    """Build a synthetic AKPK file matching Wwise's header + LUT + block-aligned bank layout."""
    # LUT entry layout: <IIQII (id, block, size, start_block, lang) = 24 bytes each.
    bank_lut_size = 4 + 24 * len(banks)
    stream_lut_size = 4 + 24 * len(streams)
    header_size = len(lang_bytes) + bank_lut_size + stream_lut_size
    data_start = ((0x18 + header_size + block - 1) // block) * block

    payloads = bytearray()
    bank_entries = bytearray(struct.pack("<I", len(banks)))
    for fid, data in banks:
        pos = data_start + len(payloads)
        assert pos % block == 0
        start_block = pos // block
        bank_entries += struct.pack("<IIQII", fid, block, len(data), start_block, 0)
        payloads += data
        rem = len(payloads) % block
        if rem:
            payloads += b"\x00" * (block - rem)

    stream_entries = bytearray(struct.pack("<I", len(streams)))
    for sid in streams:
        stream_entries += struct.pack("<IIQII", sid, block, 0, 0, 0)

    hdr = struct.pack("<4sIIIII", b"AKPK", header_size, 1, len(lang_bytes), bank_lut_size, stream_lut_size)
    prefix = hdr + lang_bytes + bank_entries + stream_entries
    pad = b"\x00" * (data_start - len(prefix))
    return bytes(prefix + pad + payloads)


def _akpk_chunk(tag: bytes, body: bytes) -> bytes:
    return tag + struct.pack("<I", len(body)) + body


def _hirc_body(objects: list[tuple[int, int, bytes]]) -> bytes:
    """Build Wwise v48 HIRC body: u32 count, then {u32 type, u32 size, u32 id, rest}."""
    out = bytearray(struct.pack("<I", len(objects)))
    for otype, oid, rest in objects:
        osize = 4 + len(rest)
        out += struct.pack("<III", otype, osize, oid) + rest
    return bytes(out)


def test_pck_ids_seek_reader_and_skips_data() -> None:
    big_data = b"\x55" * (128 * 1024)  # 128 KiB DATA payload that must be skipped, not read
    didx = struct.pack("<III", 0x1111, 0, 100) + struct.pack("<III", 0x2222, 100, 200)
    hirc1 = _hirc_body([(2, 0x3333, b"\x00" * 10), (4, 0x4444, b"\x01" * 6)])
    bank1 = (
        _akpk_chunk(b"BKHD", struct.pack("<II", 48, 0x1001))
        + _akpk_chunk(b"DIDX", didx)
        + _akpk_chunk(b"DATA", big_data)
        + _akpk_chunk(b"HIRC", hirc1)
        + _akpk_chunk(b"STID", b"\x00" * 8)
    )
    hirc2 = _hirc_body([(3, 0x5555, b"\x02" * 4)])
    bank2 = _akpk_chunk(b"BKHD", struct.pack("<II", 48, 0x1002)) + _akpk_chunk(b"HIRC", hirc2)
    non_bank = b"RIFF" + b"\x00" * 12

    akpk = _build_akpk(
        banks=[(0x1001, bank1), (0x1002, bank2), (0x1003, non_bank)],
        streams=[0x9001, 0x9002, 0x9003],
    )
    expected = {0x1001, 0x1002, 0x1003, 0x1111, 0x2222, 0x3333, 0x4444, 0x5555, 0x9001, 0x9002, 0x9003}

    with tempfile.TemporaryDirectory() as tmp:
        pck = Path(tmp) / "WWiseDefault.pck"
        pck.write_bytes(akpk)

        counter: list[_CountingStream] = []
        orig_open = Path.open

        def counting_open(self: Path, mode: str = "r", *args, **kwargs):
            handle = orig_open(self, mode, *args, **kwargs)
            if self == pck and "b" in mode:
                wrapped = _CountingStream(handle)
                counter.append(wrapped)
                return wrapped
            return handle

        with (
            mock.patch.object(mmap, "mmap", side_effect=AssertionError("pck_ids must not call mmap")),
            mock.patch.object(Path, "open", counting_open),
        ):
            got = es.pck_ids(pck)

        assert got == expected
        assert len(counter) == 1
        # Must skip the 128 KiB DATA payload (buffered reads still stay tiny compared to DATA).
        assert counter[0].bytes_read < 32 * 1024

        # Invalid magic / truncated file raise ValueError.
        bad = Path(tmp) / "bad.pck"
        bad.write_bytes(b"NOPE" + b"\x00" * 32)
        for bad_bytes in (b"NOPE" + b"\x00" * 32, b"AKPK"):
            bad.write_bytes(bad_bytes)
            try:
                es.pck_ids(bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"expected ValueError for {bad_bytes!r}")


def test_vanilla_index_cache_key_independent_of_pck_path() -> None:
    sbak, vsvh = _synthetic_bank()
    # Minimal dngvehicles.sp with SSIC/NONR/SSLP (one kind-0 car at root index 1, spool ID 249)
    # and VEHC[1] holding NONR/VSRT/{SBAK, VSVH}.
    sslp = struct.pack("<HHIIIII", 0, 1, 0, 0, 0, 0, 0) + b"\x00" * 4 + struct.pack("<HHH", 249, 1, 0)
    ssic = _container("SSIC", [_container("NONR", [_leaf("SSLP", sslp)])])
    vehc = _container(
        "VEHC",
        [_container("NONR", [_container("VSRT", [_leaf("SBAK", sbak), _leaf("VSVH", vsvh)])])],
        name=b"TestCar",
    )
    buf = io.BytesIO()
    chnk.write_chunk(buf, None, [ssic, vehc], version=3)

    akpk = _build_akpk(
        banks=[(0x7001, _akpk_chunk(b"BKHD", struct.pack("<II", 48, 0x7001)))],
        streams=[0x7002],
    )

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dsf = root / "dngvehicles.sp"
        dsf.write_bytes(buf.getvalue())
        cache = root / "vanilla-banks.json"

        game_a = root / "mount_a"
        game_b = root / "mount_b"
        pck_a = game_a / "Media" / "WWiseDefault.pck"
        pck_b = game_b / "Media" / "WWiseDefault.pck"
        for p in (pck_a, pck_b):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(akpk)
            os.utime(p, (1700000000, 1700000000))

        first = es.vanilla_index(dsf=dsf, cache=cache, game=game_a)
        assert {0x7001, 0x7002}.issubset(first["reserved"])
        assert 249 in first["banks"]
        # Key must not embed the mount path.
        assert "mount_a" not in first["key"]

        # Reading from a different mount point with identical pck size & mtime hits the cache.
        with mock.patch.object(es, "pck_ids", side_effect=AssertionError("cache miss on new mount path")):
            second = es.vanilla_index(dsf=dsf, cache=cache, game=game_b)
        assert second["key"] == first["key"]
        assert second["reserved"] == first["reserved"]
        assert second["banks"] == first["banks"]

        # Changing the pck's mtime invalidates the cache.
        os.utime(pck_b, (1700000100, 1700000100))
        with mock.patch.object(es, "pck_ids", wraps=es.pck_ids) as spy:
            third = es.vanilla_index(dsf=dsf, cache=cache, game=game_b)
        assert spy.call_count == 1
        assert third["key"] != first["key"]
