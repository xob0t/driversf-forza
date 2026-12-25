"""Round-trip and edge-case checks for the file-format modules in tools/, on
synthetic data only (no game or Forza files needed).

    uv run python tests/test_formats.py     # or every test: uv run python -m tests

Each test_* function is a plain assert-based check (pytest collects them too).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import math
import struct
import tempfile
import zlib
from pathlib import Path

from dsfforza.build import handling
from dsfforza.formats import (
    chnk,
    forzazip,
    lua_scripts,
    lzx,
    minidump,
    stfs,
    xds,
    xiso,
)
from dsfforza.formats import wwise_bank as wb
from dsfforza.game import (
    game_data,
    gui_assets,
    traffic_sets,
)

# --- CHNK ---------------------------------------------------------------------------


def _leaf(tag: str, payload: bytes, align: int = 2, name: bytes = b"") -> chnk.Entry:
    e = chnk.Entry(tag, 0, len(payload), 1, align, name.decode() or None, name_raw=name)
    e.payload = payload
    return e


def test_chnk_round_trip() -> None:
    nested = chnk.Entry("NONR", 0, 0, 2, 4, None, children=[_leaf("VO3D", b"\1" * 13), _leaf("UPVH", b"\2" * 7, 3)])
    entries = [_leaf("SSIC", b"abc", 2, b"named"), nested, _leaf("BINF", b"x" * 40, 6)]
    out = io.BytesIO()
    total = chnk.write_chunk(out, None, entries)
    raw = out.getvalue()
    assert len(raw) == total and total % 64 == 0  # rounded to the largest alignment
    root = chnk.read_chunk(io.BytesIO(raw))
    assert [e.tag for e in root.entries] == ["SSIC", "NONR", "BINF"]
    assert root.entries[0].name == "named"
    assert [c.tag for c in root.entries[1].children] == ["VO3D", "UPVH"]
    for e in root.entries:
        assert e.offset % (1 << e.align_log2) == 0
    nonr = root.entries[1]
    assert nonr.size == struct.unpack_from("<I", raw, nonr.offset + 4)[0]  # nested entry size = its total_size
    again = io.BytesIO()
    chnk.write_chunk(again, io.BytesIO(raw), root.entries, root.version)
    assert again.getvalue() == raw


def test_chnk_read_root_reads_a_file_once() -> None:
    def archive(payload: bytes) -> bytes:
        out = io.BytesIO()
        chnk.write_chunk(out, None, [_leaf("SSIC", payload, 2), _leaf("BINF", b"x" * 40, 6)])
        return out.getvalue()

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "a.sp"
        path.write_bytes(archive(b"abc"))
        with path.open("rb") as one, path.open("rb") as two:
            one.seek(5)
            first = chnk.read_root(one)
            assert one.tell() == 5 and chnk.read_root(two) is first  # the same file: read once
            assert [e.tag for e in first.entries] == [e.tag for e in chnk.read_chunk(two, 0).entries]
        path.write_bytes(archive(b"x" * 300))  # another size (past the chunk padding): read again
        with path.open("rb") as stream:
            assert chnk.read_root(stream) is not first
        assert chnk.read_root(io.BytesIO(archive(b"abc"))) is not chnk.read_root(io.BytesIO(archive(b"abc")))


def test_chnk_read_root_lru_and_helpers() -> None:
    def archive(tag: str, payload: bytes) -> bytes:
        out = io.BytesIO()
        chnk.write_chunk(out, None, [_leaf(tag, payload, 2)])
        return out.getvalue()

    with tempfile.TemporaryDirectory() as tmp:
        paths = [Path(tmp) / f"{k}.sp" for k in range(5)]
        for k, p in enumerate(paths):
            p.write_bytes(archive("SSIC", f"car{k}".encode()))
        # Two archives (e.g. render_diff before + after) stay cached together.
        with paths[0].open("rb") as s0, paths[1].open("rb") as s1:
            r0, r1 = chnk.read_root(s0), chnk.read_root(s1)
            assert chnk.read_root(s0) is r0 and chnk.read_root(s1) is r1
            leaf = chnk.find(r0.entries, "SSIC")
            assert chnk.leaf_bytes(s0, leaf) == b"car0"
            leaf.payload = b"edited"
            assert chnk.leaf_bytes(s0, leaf) == b"edited"
            leaf.payload = None
            parent = chnk.Entry("VEHC", 0, 0, 1, 2, None, children=[leaf])
            assert chnk.child(parent, "SSIC") is leaf
            assert chnk.child(parent, "NONE", None) is None
            assert chnk.find(r0.entries, "NONE", None) is None
        # Filling past _ROOT_CACHE_SIZE (4) evicts the least recently used entry.
        for p in paths[2:]:
            with p.open("rb") as s:
                chnk.read_root(s)
        with paths[0].open("rb") as s0:
            assert chnk.read_root(s0) is not r0


def test_vo3d_patch_round_trip() -> None:
    from dsfforza.formats import vo3d

    raw = vo3d.VO3D(304, {0: 1500.0, 430: 0.1}).build()
    patched = vo3d.patch_vo3d(raw, {430: 0.25, 431: 0.5})
    parsed = vo3d.VO3D.parse(patched)
    assert parsed.spool_id == 304 and parsed.params[0] == 1500.0
    assert abs(parsed.params[430] - 0.25) < 1e-6 and abs(parsed.params[431] - 0.5) < 1e-6


# --- LZX (a minimal verbatim-block encoder) -------------------------------------------


class _BitWriter:
    """LZX bit order: 16-bit little-endian words, most significant bit first."""

    def __init__(self):
        self.out, self.word, self.n = bytearray(), 0, 0

    def write(self, value: int, bits: int) -> None:
        for i in range(bits - 1, -1, -1):
            self.word = (self.word << 1) | ((value >> i) & 1)
            self.n += 1
            if self.n == 16:
                self.out += struct.pack("<H", self.word)
                self.word, self.n = 0, 0

    def bytes(self) -> bytes:
        if self.n:
            self.write(0, 16 - self.n)
        return bytes(self.out)


def _lzx_verbatim(tokens: list, total: int) -> bytes:
    """One verbatim block for window 2^17: every main-tree symbol 10 bits long
    (code = symbol), no length tree. Tokens: an int (literal) or (offset,
    length) with length 2..8."""
    w = _BitWriter()
    w.write(0, 1)  # no E8 translation
    w.write(lzx.VERBATIM, 3)
    w.write(total >> 8, 16)
    w.write(total & 0xFF, 8)
    main_elements = lzx.NUM_CHARS + lzx.POSITION_SLOTS[17] * 8

    def lengths(count: int, z: int) -> None:
        # Pre-tree with one 1-bit symbol z (code 0): every length becomes (0 - z) % 17.
        for sym in range(lzx.PRETREE_SYMBOLS):
            w.write(1 if sym == z else 0, 4)
        for _ in range(count):
            w.write(0, 1)

    lengths(256, 7)  # length 10
    lengths(main_elements - 256, 7)
    lengths(249, 0)  # length tree empty
    for t in tokens:
        if isinstance(t, int):
            w.write(t, 10)
            continue
        offset, length = t
        formatted = offset + 2
        slot = max(s for s in range(3, lzx.POSITION_SLOTS[17]) if lzx.POSITION_BASE[s] <= formatted)
        w.write(lzx.NUM_CHARS + (slot << 3) + (length - 2), 10)
        w.write(formatted - lzx.POSITION_BASE[slot], lzx.EXTRA_BITS[slot])
    return w.bytes()


def _xmem(chunks: list[tuple[int, bytes]]) -> bytes:
    return b"".join(b"\xff" + struct.pack(">HH", frame, len(data)) + data for frame, data in chunks)


def test_lzx_literals_and_match() -> None:
    stream = _lzx_verbatim([ord("a"), ord("b"), ord("c"), (3, 6), ord("z")], 10)
    assert lzx.xmem_decompress(_xmem([(10, stream)]), 10) == b"abcabcabcz"


def test_lzx_match_across_frames() -> None:
    # The match (offset 3, length 5) starts in frame 1 (4 bytes) and ends in frame 2;
    # frame 2 must start with the match's 2nd byte, not skip what it already decoded.
    stream = _lzx_verbatim([ord("a"), ord("b"), ord("c"), (3, 5)], 8)
    data = lzx.xmem_decompress(_xmem([(4, stream), (4, b"\0\0")]), 8)
    assert data == b"abcabcab", data


def test_lzx_short_uncompressed_block() -> None:
    w = _BitWriter()
    w.write(0, 1)
    w.write(lzx.UNCOMPRESSED, 3)
    w.write(0, 16)
    w.write(16, 8)
    stream = w.bytes() + struct.pack("<3I", 1, 1, 1) + b"0123456789"  # 6 of the 16 bytes missing
    try:
        lzx.xmem_decompress(_xmem([(16, stream)]), 16)
    except lzx.LzxError:
        return
    raise AssertionError("a truncated uncompressed block decoded")


def _lzx_uncompressed_block(payload: bytes, *, first_block: bool, r: tuple[int, int, int] = (1, 1, 1)) -> bytes:
    w = _BitWriter()
    if first_block:
        w.write(0, 1)  # no E8 translation
    w.write(lzx.UNCOMPRESSED, 3)
    w.write(len(payload) >> 8, 16)
    w.write(len(payload) & 0xFF, 8)
    was_aligned = w.n == 0
    raw = bytearray(w.bytes())
    if was_aligned:
        raw += b"\x00\x00"
    raw += struct.pack("<3I", *r) + payload
    if len(payload) & 1:
        raw.append(0)
    return bytes(raw)


def test_lzx_odd_uncompressed_at_chunk_boundary() -> None:
    """Issue #1064: odd-length UNCOMPRESSED block ending at a chunk boundary must not skip byte 0 of chunk 2."""
    c1 = _lzx_uncompressed_block(b"abc", first_block=True, r=(3, 2, 1))
    c2 = _lzx_uncompressed_block(b"DEFG", first_block=False, r=(1, 1, 1))
    blob = _xmem([(3, c1), (4, c2)])
    assert lzx.xmem_decompress(blob, 7) == b"abcDEFG"
    assert lzx._xmem_decompress_py(blob, 7) == b"abcDEFG"

    # Also test odd-length uncompressed chunk 1 followed by a verbatim chunk 2 using persisted R0=3.
    w = _BitWriter()
    w.write(lzx.VERBATIM, 3)
    w.write(0, 16)
    w.write(3, 8)
    main_elements = lzx.NUM_CHARS + lzx.POSITION_SLOTS[17] * 8

    def lengths(count: int, z: int) -> None:
        for sym in range(lzx.PRETREE_SYMBOLS):
            w.write(1 if sym == z else 0, 4)
        for _ in range(count):
            w.write(0, 1)

    lengths(256, 7)
    lengths(main_elements - 256, 7)
    lengths(249, 0)
    w.write(lzx.NUM_CHARS + (0 << 3) + (3 - 2), 10)  # repeat R0=3, length 3 -> "abc"
    blob2 = _xmem([(3, c1), (3, w.bytes())])
    assert lzx.xmem_decompress(blob2, 6) == b"abcabc"
    assert lzx._xmem_decompress_py(blob2, 6) == b"abcabc"


def test_lzx_match_overrun_and_truncated_framing_py() -> None:
    """Issue #1064: match overrun past block_remaining and truncated framing raise LzxError in pure-Python fallback."""
    # Block length 3, but tokens emit 1 literal + match of length 5 -> overruns block_remaining (-3).
    overrun = _xmem([(10, _lzx_verbatim([ord("a"), (1, 5)], 3))])
    for fn in (lzx.xmem_decompress, lzx._xmem_decompress_py):
        try:
            fn(overrun, 10)
        except lzx.LzxError:
            pass
        else:
            raise AssertionError(f"{fn.__name__} accepted match overrun past block_remaining")

    # Truncated XMemCompress framing headers must raise LzxError (not IndexError).
    for bad in (b"\xff\x00\x10", b"\x01"):
        for fn in (lzx.xmem_decompress, lzx._xmem_decompress_py):
            try:
                fn(bad, 16)
            except lzx.LzxError:
                pass
            else:
                raise AssertionError(f"{fn.__name__} accepted truncated framing {bad!r}")


def test_forzazip_lzx_entry() -> None:
    """A method-21 entry reads back through ForzaZip (LZX + CRC check)."""
    content = b"abcabcabcz"
    packed = _xmem([(len(content), _lzx_verbatim([97, 98, 99, (3, 6), ord("z")], len(content)))])
    name = b"media/cars/x.bin"
    crc = zlib.crc32(content)
    local = (
        struct.pack(
            "<4sHHHHHIIIHH", b"PK\3\4", 20, 0, forzazip.LZX_METHOD, 0, 0, crc, len(packed), len(content), len(name), 0
        )
        + name
        + packed
    )
    central = (
        struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\1\2",
            20,
            20,
            0,
            forzazip.LZX_METHOD,
            0,
            0,
            crc,
            len(packed),
            len(content),
            len(name),
            0,
            0,
            0,
            0,
            0,
            0,
        )
        + name
    )
    end = struct.pack("<4sHHHHIIH", b"PK\5\6", 0, 0, 1, 1, len(central), len(local), 0)
    archive = forzazip.ForzaZip(io.BytesIO(local + central + end))
    assert archive.read(name.decode()) == content


# --- XDVDFS image holding an STFS package ----------------------------------------------


def _stfs_package(payload: bytes) -> bytes:
    """A female (single hash table) PIRS package: block 0 the file table, block 1
    the file. The table has an empty slot 0, so slot numbers and entry order differ."""
    header_size = 0x971A
    first = (header_size + 0xFFF) & ~0xFFF
    pkg = bytearray(first + 3 * stfs.BLOCK)
    pkg[0:4] = b"PIRS"
    struct.pack_into(">II", pkg, 0x340, header_size, 0x2)
    table = bytearray(stfs.BLOCK)

    def entry(slot: int, name: bytes, flags: int, start: int, parent: int, size: int) -> None:
        e = bytearray(0x40)
        e[: len(name)] = name
        e[0x28] = len(name) | flags
        e[0x29:0x2C] = e[0x2C:0x2F] = (1 if size else 0).to_bytes(3, "little")
        e[0x2F:0x32] = start.to_bytes(3, "little")
        struct.pack_into(">hI", e, 0x32, parent, size)
        table[slot * 0x40 : (slot + 1) * 0x40] = e

    entry(1, b"Media", 0x80, 0, -1, 0)
    entry(2, b"a.bin", 0x40, 1, 1, len(payload))
    data = payload.ljust(stfs.BLOCK, b"\0")
    hashes = bytearray(stfs.BLOCK)
    for block, content in enumerate((bytes(table), data)):
        hashes[block * 0x18 : block * 0x18 + 0x18] = hashlib.sha1(content).digest() + b"\x80" + b"\xff\xff\xff"
    pkg[first : first + stfs.BLOCK] = hashes
    pkg[first + stfs.BLOCK : first + 2 * stfs.BLOCK] = table
    pkg[first + 2 * stfs.BLOCK : first + 3 * stfs.BLOCK] = data
    vd = bytearray(0x24)
    vd[0], vd[2] = 0x24, 1  # size, flags: female
    struct.pack_into("<H", vd, 3, 1)  # file table: 1 block from block 0
    vd[8:28] = hashlib.sha1(bytes(hashes)).digest()
    struct.pack_into(">II", vd, 0x1C, 2, 0)
    pkg[0x379 : 0x379 + 0x24] = vd
    return bytes(pkg)


def _xiso_image(files: dict[str, bytes]) -> bytes:
    """A rebuilt-xiso style image (partition at 0): root directory with one
    subdirectory per first path part. Paths have exactly two parts."""
    sector = xiso.SECTOR
    image = bytearray(0x10000 + sector)
    data_sector = 64

    def add_dir(entries: list[tuple[str, int, int, int]]) -> tuple[int, int]:
        """Entries chained through their right pointers; returns (sector, size)."""
        table = bytearray()
        for i, (name, sec, size, attr) in enumerate(entries):
            raw = struct.pack("<HHIIBB", 0, 0, sec, size, attr, len(name)) + name.encode()
            raw += b"\xff" * (-len(raw) % 4)
            nxt = (len(table) + len(raw)) // 4 if i + 1 < len(entries) else 0
            table += struct.pack("<HH", 0, nxt) + raw[4:]
        return place(bytes(table)), len(table)

    def place(blob: bytes) -> int:
        nonlocal data_sector
        start = data_sector
        end = start * sector + len(blob)
        if len(image) < end:
            image.extend(b"\0" * (end - len(image)))
        image[start * sector : end] = blob
        data_sector += -(-len(blob) // sector) or 1
        return start

    groups: dict[str, list] = {}
    for path, blob in files.items():
        folder, name = path.split("/")
        groups.setdefault(folder, []).append((name, place(blob), len(blob), 0x80))
    root = [(folder, *add_dir(items), xiso.DIRECTORY) for folder, items in groups.items()]
    root_sector, root_size = add_dir(root)
    image[0x10000 : 0x10000 + 28] = xiso.MAGIC + struct.pack("<II", root_sector, root_size)
    image.extend(b"\0" * (-len(image) % sector))
    return bytes(image)


def test_stfs_parent_slots_and_data() -> None:
    payload = bytes(range(256)) * 9
    pkg = stfs.Stfs(io.BytesIO(_stfs_package(payload)))
    assert [(e.index, e.path) for e in pkg.files()] == [(1, "Media"), (2, "Media/a.bin")]
    assert pkg.read("media/A.BIN", verify=True) == payload
    assert pkg.verify_tree(data=True) == (1, 2)
    f = pkg.open("Media/a.bin")
    f.seek(1000)
    assert f.read(10) == payload[1000:1010]


def test_xiso_with_package() -> None:
    payload = b"hello stfs" * 50
    blob = _stfs_package(payload)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "disc.iso"
        path.write_bytes(_xiso_image({"content/pkg": blob, "media/readme.txt": b"0123456789"}))
        image = xiso.XIso(path)
        try:
            assert image.format == "xiso"
            names = sorted(e.path for e in image.files())
            assert names == ["content", "content/pkg", "media", "media/readme.txt"], names
            readme = image.find("MEDIA/README.TXT")
            assert image.read(readme) == b"0123456789"
            assert image.read(readme, 4, 3) == b"456"
            assert image.read(readme, 20) == b""  # past the end: nothing, not the rest of the image
            pkg = stfs.in_image(image, image.find("content/pkg"))
            assert pkg.read("Media/a.bin") == payload
        finally:
            image.close()
        pkg = stfs.open_package(f"{path}::content/pkg")
        assert pkg.read("Media/a.bin") == payload
        pkg.src.stream.close()


# --- minidump ---------------------------------------------------------------------------


def test_minidump_access_violation() -> None:
    blob = bytearray(0x1000)
    blob[0:4] = b"MDMP"
    struct.pack_into("<II", blob, 8, 3, 0x20)  # 3 streams, directory at 0x20
    mod, exc, mem, ctx, name, stack = 0x100, 0x200, 0x300, 0x400, 0x500, 0x600
    struct.pack_into("<III", blob, 0x20, minidump.MODULE_LIST, 4 + 108, mod)
    struct.pack_into("<III", blob, 0x2C, minidump.EXCEPTION, 168, exc)
    struct.pack_into("<III", blob, 0x38, minidump.MEMORY_LIST, 4 + 16, mem)
    struct.pack_into("<IQI", blob, mod, 1, 0x400000, 0x100000)
    struct.pack_into("<I", blob, mod + 4 + 20, name)
    text = "C:\\Game\\Driver.exe".encode("utf-16-le")
    struct.pack_into("<I", blob, name, len(text))
    blob[name + 4 : name + 4 + len(text)] = text
    struct.pack_into("<IQII", blob, mem, 1, 0x19F000, 16, stack)
    struct.pack_into("<4I", blob, stack, 0, 0x401234, 7, 0)
    struct.pack_into("<IIIIQQI", blob, exc, 42, 0, 0xC0000005, 0, 0, 0x4CD230, 2)
    struct.pack_into("<2Q", blob, exc + 8 + 32, 0, 0x43938357)  # read of 0x43938357
    struct.pack_into("<II", blob, exc + 8 + 152, 0xCC, ctx)
    struct.pack_into("<11I", blob, ctx + 0x9C, 1, 2, 3, 4, 5, 6, 7, 0x4CD230, 0x23, 0x202, 0x19F000)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "crash.dmp"
        path.write_bytes(blob)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            minidump.main([str(path), "--stack", "4"])
    text = out.getvalue()
    assert "Driver.exe+0xcd230" in text, text
    assert "access violation: read of 0x43938357" in text, text
    assert "[esp+0x004] 0x00401234 Driver.exe+0x1234" in text, text


# --- VO3D, CRC, textures, Wwise -----------------------------------------------------------


def test_vo3d_round_trip() -> None:
    v = handling.VO3D(304, {18: 420.5, 0: 1500.0, 345: 0.51})
    raw = v.build()
    again = handling.VO3D.parse(raw)
    assert again.spool_id == 304 and list(again.params) == [18, 0, 345]
    assert again.build() == raw


def test_name_hashes_share_the_crc() -> None:
    assert gui_assets.name_hash("Nissan_370Z") == lua_scripts.crc("nissan_370z")
    assert lua_scripts.com_hash("Common\\A.lua") == lua_scripts.crc("com:luascripts\\common\\a.lua")
    assert lua_scripts.crc("") == 0xFFFFFFFF
    assert traffic_sets.name_hash("Chapter 1") == lua_scripts.crc("Chapter 1")  # case kept


def test_vehiclestats_read_back() -> None:
    """game_data.read_vehiclestats (handling.lua_stats, gui_assets.vanilla_stats) on the
    layout game_data.vehiclestats_text writes."""
    table = {
        62: {
            "Manufacturer": game_data.Num(41, 4),
            "Year": "1970",
            "Picture1": "dodge, challenger",
            "Price": game_data.Num(1.5, 4),
        },
        63: {"Selectable": True, "Drivetrain": "RWD"},
    }
    text = game_data.format_table("vehicleStats", table).replace("\n", "\r\n")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "vehiclestats.lua"
        path.write_bytes(text.encode("utf-8"))
        expected = {
            62: {"Manufacturer": "41", "Year": "1970", "Picture1": "dodge, challenger", "Price": "1.5"},
            63: {"Selectable": "true", "Drivetrain": "RWD"},
        }
        assert game_data.read_vehiclestats(path) == expected
        assert handling.lua_stats(path) == expected


def test_xds_tiling_is_a_permutation() -> None:
    for width, pitch in ((32, 8), (32, 16), (64, 16), (64, 4)):
        seen = {(xds.tiled_x(n, width, pitch), xds.tiled_y(n, width, pitch)) for n in range(width * width)}
        assert seen == {(x, y) for x in range(width) for y in range(width)}, (width, pitch)


def test_xds_untile_places_blocks() -> None:
    width = height = 128  # 32 x 32 DXT1 blocks
    header = bytearray(xds.HEADER_SIZE)
    struct.pack_into(">II", header, 0x20, 18, (width - 1) | ((height - 1) << 13))
    payload = bytearray(32 * 32 * 8)
    for n in range(32 * 32):
        x, y = xds.tiled_x(n, 32, 8), xds.tiled_y(n, 32, 8)
        block = struct.pack("<HH4x", x, y)
        payload[n * 8 : n * 8 + 8] = bytes(b for pair in zip(block[1::2], block[0::2]) for b in pair)
    blocks, w, h, fourcc = xds.untile(bytes(header + payload))
    assert (w, h, fourcc) == (width, height, b"DXT1")
    for y in range(32):
        for x in range(32):
            assert struct.unpack_from("<HH", blocks, (y * 32 + x) * 8) == (x, y)


def _packed_xds(width: int, height: int, offset: tuple[int, int], *, packed: bool = True) -> bytes:
    """A DXT5 xds whose top level's opaque white blocks sit `offset` blocks into the tile."""
    header = bytearray(xds.HEADER_SIZE)
    struct.pack_into(">II", header, 0x20, 53, (width - 1) | ((height - 1) << 13))
    struct.pack_into(">I", header, 0x1C + 20, 0xA00 if packed else 0x200)  # 2D, packed_mips bit 11
    bw, bh = (width + 3) // 4, (height + 3) // 4
    white = bytes((0xFF, 0xFF)) + bytes(6) + bytes((0xFF, 0xFF, 0xFF, 0xFF)) + bytes(4)  # alpha 255, colour 0xFFFF
    swapped = bytes(b for pair in zip(white[1::2], white[0::2]) for b in pair)
    payload = bytearray(32 * 32 * 16)
    for n in range(32 * 32):
        x, y = xds.tiled_x(n, bw, 16) - offset[0], xds.tiled_y(n, bw, 16) - offset[1]
        if 0 <= x < bw and 0 <= y < bh:
            payload[n * 16 : n * 16 + 16] = swapped
    return bytes(header + payload)


def test_xds_packed_base_offset() -> None:
    from dsfforza.convert import dash_scene

    # the Omni GLHS's needle (8 x 90), a 16 x 16 glyph, a 32 x 8 label, a 56 x 12 label
    for (w, h), offset in (((8, 90), (4, 0)), ((16, 16), (4, 0)), ((32, 8), (0, 4)), ((56, 12), (0, 4))):
        data = _packed_xds(w, h, offset)
        assert xds.packed_base_offset(data) == offset, (w, h)
        blocks, uw, uh, fourcc = xds.untile(data)
        assert (uw, uh, fourcc) == (w, h, b"DXT5")
        rgba = xds.decode_rgba(blocks, uw, uh, fourcc)
        assert min(rgba[3::4]) == 255 and min(rgba[0::4]) == 255, (w, h)
        img = dash_scene.decode_xds(data)
        assert img.shape == (h, w, 4) and img[..., 3].min() == 1.0, (w, h)
    assert xds.packed_base_offset(_packed_xds(32, 32, (0, 0))) == (0, 0)  # no side under 32 px
    assert xds.packed_base_offset(_packed_xds(8, 90, (0, 0), packed=False)) == (0, 0)


def test_dds_downsample_thin_dimensions() -> None:
    """Issue #1065: dds.downsample clamps neighbour coordinates when width < 2 or height < 2."""
    from dsfforza.formats import dds

    # 1x1 preserves pixel verbatim
    out, w, h = dds.downsample(bytes([10, 20, 30, 40]), 1, 1)
    assert (w, h) == (1, 1) and bytes(out) == bytes([10, 20, 30, 40])
    # 1x4 averages vertical pairs (0,1) and (2,3)
    col = bytes([0, 10, 20, 255, 100, 30, 40, 255, 50, 60, 70, 0, 150, 80, 90, 255])
    out, w, h = dds.downsample(col, 1, 4)
    assert (w, h) == (1, 2) and bytes(out) == bytes([50, 20, 30, 255, 100, 70, 80, 128])
    # 4x1 averages horizontal pairs (0,1) and (2,3)
    out, w, h = dds.downsample(col, 4, 1)
    assert (w, h) == (2, 1) and bytes(out) == bytes([50, 20, 30, 255, 100, 70, 80, 128])
    # 1x2 and 2x1
    pair = bytes([10, 20, 30, 40, 20, 30, 40, 50])
    for dims in ((1, 2), (2, 1)):
        out, w, h = dds.downsample(pair, *dims)
        assert (w, h) == (1, 1) and bytes(out) == bytes([15, 25, 35, 45])


def test_dxt1_1bit_alpha_decode() -> None:
    """Issue #1065: DXT1 blocks with c0 <= c1 decode palette index 3 as transparent black (0, 0, 0, 0)."""
    # c0=0x001F (blue), c1=0xF800 (red) -> c0 <= c1 (3-colour + 1-bit alpha mode)
    # Row 0 indices: 0, 1, 2, 3; remaining rows: 3
    idx = 0 | (1 << 2) | (2 << 4) | (3 << 6) | (0xFFFFFF00)
    block_1bit = struct.pack("<HHI", 0x001F, 0xF800, idx)
    rgba = xds.decode_rgba(block_1bit, 4, 4, b"DXT1")
    assert tuple(rgba[0:4]) == (0, 0, 255, 255)
    assert tuple(rgba[4:8]) == (255, 0, 0, 255)
    assert tuple(rgba[8:12]) == (127, 0, 127, 255)
    assert tuple(rgba[12:16]) == (0, 0, 0, 0)
    # c0 == c1 also uses 1-bit alpha mode for index 3
    block_eq = struct.pack("<HHI", 0xFFFF, 0xFFFF, 0xFFFFFFFF)
    assert tuple(xds.decode_rgba(block_eq, 4, 4, b"DXT1")[0:4]) == (0, 0, 0, 0)
    # c0 > c1 uses 4-colour opaque mode for index 3
    block_4col = struct.pack("<HHI", 0xF800, 0x001F, 0xFFFFFFFF)
    assert tuple(xds.decode_rgba(block_4col, 4, 4, b"DXT1")[0:4]) == (85, 0, 170, 255)


def test_fxobj_disassemble_xenos_encoding() -> None:
    """Issue #1066: fxobj.disassemble matches Xenos encoding for tfetch swizzle, mulsc/addsc/subsc, export dst, dp2add."""
    from dsfforza.formats import fxobj

    def pack_program(insns: list[tuple[bool, int, int, int]]) -> bytes:
        # One 48-bit exec_end CF at slot 0 (addr=1, count=len(insns), seq bits) + nop at slot 1.
        seq = sum((1 << (2 * k)) for k, (is_fetch, _, _, _) in enumerate(insns) if is_fetch)
        cf0 = (2 << 44) | (seq << 16) | (len(insns) << 12) | 1
        d0 = cf0 & 0xFFFFFFFF
        d1 = (cf0 >> 32) & 0xFFFF
        d2 = 0
        words = [d0, d1, d2]
        for _, a0, a1, a2 in insns:
            words.extend((a0, a1, a2))
        return struct.pack(f">{len(words)}I", *words)

    # 1. tfetch: op=1, src=r2, dst=r3, slot=tf4, absolute src_swiz=.xyz (0 | 1<<2 | 2<<4 = 0x24), dst=.xyzw
    tf_xyz = (True, 1 | (2 << 5) | (3 << 12) | (4 << 20) | (0x24 << 26), 0 | (1 << 3) | (2 << 6) | (3 << 9), 0)
    # tfetch with .xyx (0 | 1<<2 | 0<<4 = 0x04)
    tf_xyx = (True, 1 | (5 << 5) | (6 << 12) | (1 << 20) | (0x04 << 26), 0 | (1 << 3) | (2 << 6) | (3 << 9), 0)

    # 2. dp2add (vop=17): vdst=r1, vmask=0xF, src1=r2, src2=r3, src3=c7
    dp2add = (False, 1 | (0xF << 16), 0, 7 | (3 << 8) | (2 << 16) | (17 << 24) | (1 << 30) | (1 << 31))

    # 3. mulsc1 (sop=43) + export=1 (vdst=0, sdst=5 -> must export to oC0, NOT oC5!)
    #    r3=12 (constant c12), sel3=1, s3 = 0x10 (temp bits 2..5 = 16, x-slot=0->x, w-slot=(0+3)&3=3->w), n3=1
    #    expected temp = (43 & 1) | (1 << 1) | (0x10 & 0x3C) = 1 | 2 | 16 = 19 -> r19.x
    mulsc1_export = (
        False,
        0 | (5 << 8) | (1 << 15) | (0x8 << 20) | (43 << 26),
        0x10 | (1 << 24),
        12 | (1 << 29),
    )

    # 4. subsc0 (sop=46), non-export (sdst=4), r3=9, sel3=0, s3=0xC9 (bits 0..1=1->y, bits 2..5=8, bits 6..7=3->(3+3)&3=2->z)
    #    expected temp = (46 & 1) | (0 << 1) | (0xC9 & 0x3C) = 8 -> r8.y; constant c9.z
    subsc0 = (
        False,
        0 | (4 << 8) | (0x1 << 20) | (46 << 26),
        0xC9,
        9,
    )

    lines = fxobj.disassemble(pack_program([tf_xyz, tf_xyx, dp2add, mulsc1_export, subsc0]), names={12: "PaintScale"})
    text = "\n".join(lines)
    assert "tfetch r3.xyzw, r2.xyz, tf4" in text, text
    assert "tfetch r6.xyzw, r5.xyx, tf1" in text, text
    assert "dp2add r1.xyzw, r2.xyzw, r3.xyzw, c7.xyzw" in text, text
    assert "+mulsc1 oC0.___w, -c12{PaintScale}.w, r19.x" in text, text
    assert "+subsc0 r4.x___, c9.z, r8.y" in text, text


def test_xds_dds_header() -> None:
    from dsfforza.convert import dsf_materials

    blocks = bytes(range(8)) * 4  # 8 x 8 texels, DXT1
    dds = xds.dds_bytes(blocks, 8, 8, b"DXT1")
    assert len(dds) == dsf_materials.DDS_HEADER_SIZE + len(blocks)
    assert dds[84:88] == b"DXT1" and struct.unpack_from("<I", dds, 4)[0] == 124
    assert dsf_materials.decode_dds(dds) == (8, 8, xds.decode_rgba(blocks, 8, 8, b"DXT1"))


def _wem(samples: list[int]) -> bytes:
    data = wb.encode_ima(samples)
    fmt = struct.pack("<HHIIHH", 2, 1, 24000, 24000 * wb.BLOCK // wb.BLOCK_SAMPLES, wb.BLOCK, 4)
    return wb.Wem(fmt, [(b"fmt ", fmt), (b"data", data)]).build()


def test_ima_round_trip() -> None:
    x = [int(12000 * math.sin(i / 7)) for i in range(640)]
    w = wb.Wem.parse(_wem(x))
    y = w.pcm()[0]
    assert len(y) == 640 and w.rate == 24000
    noise = sum((a - b) ** 2 for a, b in zip(x, y))
    signal = sum(a * a for a in x)
    assert 10 * math.log10(signal / noise) > 30


def test_ima_first_block_starts_at_its_step() -> None:
    """A loud start: the first block picks its own step index instead of climbing
    from the smallest one (9 dB SNR from index 0 here)."""
    x = [int(20000 * math.sin(i / 3)) for i in range(256)]
    data = wb.encode_ima(x)
    assert data[2] > 40  # the first block header's step index
    y = wb.decode_ima(data)[0]
    noise = sum((a - b) ** 2 for a, b in zip(x[:64], y[:64]))
    assert 10 * math.log10(sum(a * a for a in x[:64]) / noise) > 25


def test_bank_round_trip_and_media_swap() -> None:
    a, b = _wem([0] * 64), _wem([1000] * 128)
    bkhd = struct.pack("<IIII", wb.VERSION, 0x1234, 0, 0) + b"\0" * 8
    didx = struct.pack("<III", 1, 0, len(a)) + struct.pack("<III", 2, -(-len(a) // 16) * 16, len(b))
    data = a.ljust(-(-len(a) // 16) * 16, b"\0") + b

    def section(tag: bytes, payload: bytes) -> bytes:
        return tag + struct.pack("<I", len(payload)) + payload

    raw = section(b"BKHD", bkhd) + section(b"DIDX", didx) + section(b"DATA", data)
    bank = wb.Bank.parse(raw)
    assert bank.build() == raw and bank.bank_id == 0x1234
    bank.replace_media({1: b})
    again = wb.Bank.parse(bank.build())
    assert [m for _, m in again.media] == [b, b]
    try:
        wb.Bank.parse(raw[:-10])
    except ValueError:
        pass
    else:
        raise AssertionError("a truncated bank parsed")


def test_read_strings_unterminated() -> None:
    """gui_assets.read_strings stops at the end of SLRS when the last string has no 0."""
    slrc = struct.pack("<II", 0, 7) + struct.pack("<II", 6, 9)
    slrs = "AB\0".encode("utf-16-le") + "CD".encode("utf-16-le")
    slrr = chnk.Entry("SLRR", 0, 0, 1, 2, None, children=[_leaf("SLRC", slrc), _leaf("SLRS", slrs)])
    spoo = chnk.Entry("SPOO", 0, 0, 1, 2, None, children=[chnk.Entry("NONR", 0, 0, 1, 2, None, children=[slrr])])
    out = io.BytesIO()
    chnk.write_chunk(out, None, [spoo])
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "global.fchunk"
        path.write_bytes(out.getvalue())
        assert gui_assets.read_strings(path) == {7: "AB", 9: "CD"}
