"""Clean-room Arxan TFIT + ObfuscationStream decryptor for FH4 `media/stripped/gamedbRC.slt`.

Implements the white-box AES-256-CBC, AES-128-CMAC, and CustomCRC32 stream deobfuscation
documented in `research/fh4-gamedb.md` using the compact key/table blob in `fh4_gamedb_keys.bin`
(tables verified byte-for-byte against `ForzaHorizon4.exe` `.rdata`; keys and framing per
`research/fh4-gamedb.md` and community ForzaTech crypto research).
"""

from __future__ import annotations

import hashlib
import os
import struct
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

KEYS_PATH = Path(__file__).with_name("fh4_gamedb_keys.bin")
KEYS_MAGIC = b"FH4DBK01"
KEYS_SIZE = 173_004
SQLITE_MAGIC = b"SQLite format 3\0"

HEADER_SIZE = 36
CHUNK_DATA_SIZE = 0x20000
CHUNK_MAC_SIZE = 16
CHUNK_STRIDE = CHUNK_DATA_SIZE + CHUNK_MAC_SIZE

_DEC_ROUNDS = 17
_MAC_ROUNDS = 13
_POOL_TABLES = 84
_POOL_BYTES = _POOL_TABLES * 1024

_PLAIN_ORDER = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15)
_DEC_INNER_ORDER = (0, 7, 10, 13, 1, 4, 11, 14, 2, 5, 8, 15, 3, 6, 9, 12)
_MAC_INNER_ORDER = (0, 5, 10, 15, 3, 4, 9, 14, 2, 7, 8, 13, 1, 6, 11, 12)


@dataclass(frozen=True)
class _Fh4KeyBundle:
    seed: int
    dec_tables: np.ndarray  # shape (17, 16, 256), dtype uint32
    dec_keys: np.ndarray  # shape (17, 4), dtype uint32
    mac_tables: np.ndarray  # shape (13, 16, 256), dtype uint32
    mac_keys: np.ndarray  # shape (13, 4), dtype uint32
    mac_k1: bytes
    mac_k2: bytes
    crc32_table: np.ndarray  # shape (256,), dtype uint32
    crc_map: np.ndarray  # shape (256,), dtype uint8


def _build_crc_tables() -> tuple[np.ndarray, np.ndarray]:
    crc32_list: list[int] = []
    for n in range(256):
        c = n
        for _ in range(8):
            c = (0xEDB88320 ^ (c >> 1)) if (c & 1) else (c >> 1)
        crc32_list.append(c)
    crc32_table = np.array(crc32_list, dtype=np.uint32)
    # Signed-char lookup underflow in FH4's CustomCRC32 reads crc32_table[224..255]
    # immediately preceding lowerAsciiTable in ForzaHorizon4.exe .data (research/fh4-gamedb.md).
    lower_ascii = bytes(b + 32 if 65 <= b <= 90 else b for b in range(128))
    underflow = struct.pack("<32I", *crc32_list[224:256])
    crc_map = np.frombuffer(lower_ascii + underflow, dtype=np.uint8).copy()
    return crc32_table, crc_map


def _cmac_subkey_shift(block: bytes) -> bytes:
    out = bytearray(16)
    carry = (block[0] & 0x80) != 0
    for i in range(15):
        out[i] = ((block[i] << 1) | (block[i + 1] >> 7)) & 0xFF
    out[15] = ((block[15] << 1) ^ (0x87 if carry else 0)) & 0xFF
    return bytes(out)


def _tfit_block_single(
    block: bytes,
    tables: np.ndarray,
    keys: np.ndarray,
    inner_order: tuple[int, ...],
) -> bytes:
    rounds = tables.shape[0]
    s = bytearray(block)
    for r in range(rounds):
        order = _PLAIN_ORDER if (r <= 1 or r == rounds - 1) else inner_order
        tr = tables[r]
        kr = keys[r]
        w0 = int(
            tr[order[0], s[order[0]]]
            ^ tr[order[1], s[order[1]]]
            ^ tr[order[2], s[order[2]]]
            ^ tr[order[3], s[order[3]]]
            ^ kr[0]
        )
        w1 = int(
            tr[order[4], s[order[4]]]
            ^ tr[order[5], s[order[5]]]
            ^ tr[order[6], s[order[6]]]
            ^ tr[order[7], s[order[7]]]
            ^ kr[1]
        )
        w2 = int(
            tr[order[8], s[order[8]]]
            ^ tr[order[9], s[order[9]]]
            ^ tr[order[10], s[order[10]]]
            ^ tr[order[11], s[order[11]]]
            ^ kr[2]
        )
        w3 = int(
            tr[order[12], s[order[12]]]
            ^ tr[order[13], s[order[13]]]
            ^ tr[order[14], s[order[14]]]
            ^ tr[order[15], s[order[15]]]
            ^ kr[3]
        )
        struct.pack_into("<4I", s, 0, w0, w1, w2, w3)
    return bytes(s)


def _tfit_blocks_vec(
    blocks: np.ndarray,
    tables: np.ndarray,
    keys: np.ndarray,
    inner_order: tuple[int, ...],
) -> np.ndarray:
    """Apply TFIT rounds across `(N, 16)` uint8 blocks in parallel using NumPy."""
    rounds = tables.shape[0]
    state = blocks.copy()
    n = state.shape[0]
    nxt_words = np.empty((n, 4), dtype=np.uint32)
    for r in range(rounds):
        order = _PLAIN_ORDER if (r <= 1 or r == rounds - 1) else inner_order
        tr = tables[r]
        kr = keys[r]
        for w in range(4):
            a, b, c, d = order[w * 4 : w * 4 + 4]
            val = tr[a][state[:, a]]
            val = np.bitwise_xor(val, tr[b][state[:, b]])
            val = np.bitwise_xor(val, tr[c][state[:, c]])
            val = np.bitwise_xor(val, tr[d][state[:, d]])
            nxt_words[:, w] = np.bitwise_xor(val, kr[w])
        state = nxt_words.view(np.uint8).copy()
    return state


@lru_cache(maxsize=2)
def _load_keys(path: Path = KEYS_PATH) -> _Fh4KeyBundle:
    raw = path.read_bytes()
    if len(raw) != KEYS_SIZE or raw[:8] != KEYS_MAGIC:
        raise ValueError(f"{path}: invalid FH4 GameDB key blob")
    (seed,) = struct.unpack_from("<I", raw, 8)
    off = 12
    dec_pool = np.frombuffer(raw, dtype="<u4", count=_POOL_TABLES * 256, offset=off).reshape(_POOL_TABLES, 256)
    off += _POOL_BYTES
    dec_slots = np.frombuffer(raw, dtype=np.uint8, count=_DEC_ROUNDS * 16, offset=off).reshape(_DEC_ROUNDS, 16)
    off += _DEC_ROUNDS * 16
    dec_keys = np.frombuffer(raw, dtype="<u4", count=_DEC_ROUNDS * 4, offset=off).reshape(_DEC_ROUNDS, 4).copy()
    off += _DEC_ROUNDS * 16
    mac_pool = np.frombuffer(raw, dtype="<u4", count=_POOL_TABLES * 256, offset=off).reshape(_POOL_TABLES, 256)
    off += _POOL_BYTES
    mac_slots = np.frombuffer(raw, dtype=np.uint8, count=_MAC_ROUNDS * 16, offset=off).reshape(_MAC_ROUNDS, 16)
    off += _MAC_ROUNDS * 16
    mac_keys = np.frombuffer(raw, dtype="<u4", count=_MAC_ROUNDS * 4, offset=off).reshape(_MAC_ROUNDS, 4).copy()

    dec_tables = np.ascontiguousarray(dec_pool[dec_slots])
    mac_tables = np.ascontiguousarray(mac_pool[mac_slots])
    zero_enc = _tfit_block_single(bytes(16), mac_tables, mac_keys, _MAC_INNER_ORDER)
    k1 = _cmac_subkey_shift(zero_enc)
    k2 = _cmac_subkey_shift(k1)
    crc32_table, crc_map = _build_crc_tables()
    return _Fh4KeyBundle(
        seed=seed,
        dec_tables=dec_tables,
        dec_keys=dec_keys,
        mac_tables=mac_tables,
        mac_keys=mac_keys,
        mac_k1=k1,
        mac_k2=k2,
        crc32_table=crc32_table,
        crc_map=crc_map,
    )


def _cmac_compute(data: bytes | memoryview, kb: _Fh4KeyBundle) -> bytes:
    """RFC 4493 CMAC using FH4's 13-round TFIT MAC cipher."""
    length = len(data)
    if length == 0:
        raise ValueError("Cannot compute CMAC of empty input")
    rem = length % 16
    last_start = length - 16 if rem == 0 else length - rem

    chain = bytearray(16)
    # Process all full preceding blocks
    mt = kb.mac_tables
    mk = kb.mac_keys
    # Pre-extract plain Python tuples/lists for inner serial loop speed on 8192-block chunks
    mt_list = [[row.tolist() for row in mt[r]] for r in range(_MAC_ROUNDS)]
    mk_list = [mk[r].tolist() for r in range(_MAC_ROUNDS)]
    orders = [_PLAIN_ORDER if (r <= 1 or r == _MAC_ROUNDS - 1) else _MAC_INNER_ORDER for r in range(_MAC_ROUNDS)]

    def enc_block(buf: bytearray) -> None:
        s = buf
        for r in range(_MAC_ROUNDS):
            o = orders[r]
            tr = mt_list[r]
            kr = mk_list[r]
            w0 = tr[o[0]][s[o[0]]] ^ tr[o[1]][s[o[1]]] ^ tr[o[2]][s[o[2]]] ^ tr[o[3]][s[o[3]]] ^ kr[0]
            w1 = tr[o[4]][s[o[4]]] ^ tr[o[5]][s[o[5]]] ^ tr[o[6]][s[o[6]]] ^ tr[o[7]][s[o[7]]] ^ kr[1]
            w2 = tr[o[8]][s[o[8]]] ^ tr[o[9]][s[o[9]]] ^ tr[o[10]][s[o[10]]] ^ tr[o[11]][s[o[11]]] ^ kr[2]
            w3 = tr[o[12]][s[o[12]]] ^ tr[o[13]][s[o[13]]] ^ tr[o[14]][s[o[14]]] ^ tr[o[15]][s[o[15]]] ^ kr[3]
            struct.pack_into("<4I", s, 0, w0, w1, w2, w3)

    mv = memoryview(data)
    for off in range(0, last_start, 16):
        blk = mv[off : off + 16]
        for i in range(16):
            chain[i] ^= blk[i]
        enc_block(chain)

    last = bytearray(16)
    if rem == 0:
        last[:] = mv[last_start : last_start + 16]
        subkey = kb.mac_k1
    else:
        last[:rem] = mv[last_start:]
        last[rem] = 0x80
        subkey = kb.mac_k2

    for i in range(16):
        chain[i] ^= last[i] ^ subkey[i]
    enc_block(chain)
    return bytes(chain)


def _deobfuscate_chunk(chunk_u8: np.ndarray, byte_offset: int, kb: _Fh4KeyBundle) -> None:
    """XOR a decrypted 128 KiB chunk in place with FH4's CustomCRC32 ObfuscationStream."""
    word_count = chunk_u8.size // 4
    inc = np.uint64((kb.seed + 1) & 0xFFFFFFFF)
    start = np.uint64((kb.seed + int(inc) * (byte_offset // 4)) & 0xFFFFFFFF)
    steps = ((start + np.arange(word_count, dtype=np.uint64) * inc) & np.uint64(0xFFFFFFFF)).astype(np.uint32)

    crc_map = kb.crc_map
    crc_tbl = kb.crc32_table
    res = np.full(word_count, 0xFFFFFFFF, dtype=np.uint32)
    step_bytes = steps.view(np.uint8).reshape(word_count, 4)
    for col in range(4):
        idx = np.bitwise_xor(res & np.uint32(0xFF), crc_map[step_bytes[:, col]].astype(np.uint32))
        res = np.bitwise_xor(res >> np.uint32(8), crc_tbl[idx])
    np.bitwise_not(res, out=res)

    words = chunk_u8.view(np.uint32)
    np.bitwise_xor(words, res, out=words)


def _parse_header(header: bytes, total_size: int, kb: _Fh4KeyBundle) -> tuple[bytes, int, int] | None:
    """Validate FH4 TFIT container framing and header CMAC; return `(base_iv, pad_size, chunk_count)` or None."""
    if len(header) < HEADER_SIZE or total_size <= HEADER_SIZE:
        return None
    body_len = total_size - HEADER_SIZE
    if body_len % CHUNK_STRIDE != 0:
        return None
    chunk_count = body_len // CHUNK_STRIDE
    base_iv = bytes(header[:16])
    (pad_size,) = struct.unpack_from("<I", header, 16)
    header_mac = bytes(header[20:36])
    if pad_size > CHUNK_DATA_SIZE:
        return None
    data_bytes = chunk_count * CHUNK_DATA_SIZE
    if data_bytes >= (1 << 32):
        return None
    integrity = struct.pack("<I", data_bytes) + base_iv + struct.pack("<I", pad_size)
    if _cmac_compute(integrity, kb) != header_mac:
        return None
    return base_iv, pad_size, chunk_count


def is_encrypted_fh4_gamedb(source: bytes | bytearray | memoryview | Path) -> bool:
    """Return True iff `source` has a valid FH4 TFIT `gamedbRC.slt` header and CMAC."""
    kb = _load_keys()
    if isinstance(source, Path):
        try:
            size = source.stat().st_size
            if size <= HEADER_SIZE or (size - HEADER_SIZE) % CHUNK_STRIDE != 0:
                return False
            with source.open("rb") as f:
                header = f.read(HEADER_SIZE)
        except OSError:
            return False
        return _parse_header(header, size, kb) is not None
    mv = memoryview(source)
    return _parse_header(bytes(mv[:HEADER_SIZE]), len(mv), kb) is not None


def decrypt_bytes(data: bytes | bytearray | memoryview, *, verify_chunk_macs: bool = True) -> bytes:
    """Decrypt an FH4 `gamedbRC.slt` buffer into plaintext SQLite 3 bytes."""
    kb = _load_keys()
    mv = memoryview(data)
    parsed = _parse_header(bytes(mv[:HEADER_SIZE]), len(mv), kb)
    if parsed is None:
        raise ValueError("Not a valid encrypted FH4 GameDB (header framing or CMAC mismatch)")
    base_iv, pad_size, chunk_count = parsed

    out_len = chunk_count * CHUNK_DATA_SIZE - pad_size
    out = bytearray(out_len)
    prev = np.frombuffer(base_iv, dtype=np.uint8).copy()
    blocks_per_chunk = CHUNK_DATA_SIZE // 16

    for b in range(chunk_count):
        off = HEADER_SIZE + b * CHUNK_STRIDE
        ct_chunk = np.frombuffer(mv[off : off + CHUNK_DATA_SIZE], dtype=np.uint8).reshape(blocks_per_chunk, 16)
        ct_mac = bytes(mv[off + CHUNK_DATA_SIZE : off + CHUNK_STRIDE])

        # Vectorized AES-256-CBC decryption of all 8,192 blocks in this 128 KiB chunk
        plain_blocks = _tfit_blocks_vec(ct_chunk, kb.dec_tables, kb.dec_keys, _DEC_INNER_ORDER)
        plain_blocks[0] ^= prev
        plain_blocks[1:] ^= ct_chunk[:-1]

        last_ct = bytes(ct_chunk[-1])
        dec_mac = bytearray(_tfit_block_single(ct_mac, kb.dec_tables, kb.dec_keys, _DEC_INNER_ORDER))
        for i in range(16):
            dec_mac[i] ^= last_ct[i]
        prev = np.frombuffer(ct_mac, dtype=np.uint8).copy()

        chunk_flat = plain_blocks.reshape(CHUNK_DATA_SIZE)
        if verify_chunk_macs:
            computed = _cmac_compute(chunk_flat.data, kb)
            if computed != bytes(dec_mac):
                raise ValueError(f"FH4 GameDB chunk {b} CMAC mismatch")

        _deobfuscate_chunk(chunk_flat, b * CHUNK_DATA_SIZE, kb)
        write_len = CHUNK_DATA_SIZE - pad_size if b == chunk_count - 1 else CHUNK_DATA_SIZE
        dst_off = b * CHUNK_DATA_SIZE
        out[dst_off : dst_off + write_len] = chunk_flat[:write_len].tobytes()

    if bytes(out[:16]) != SQLITE_MAGIC:
        raise ValueError("Decrypted FH4 GameDB does not begin with a SQLite 3 header")
    return bytes(out)


def decrypt_file(src: Path, dst: Path) -> Path:
    """Decrypt encrypted FH4 `gamedbRC.slt` at `src` atomically into `dst`."""
    plain = decrypt_bytes(src.read_bytes())
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=dst.name + ".", suffix=".tmp", dir=dst.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(plain)
        tmp_path.replace(dst)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return dst


def ensure_decrypted(path: Path, cache_dir: Path | None = None) -> Path:
    """Return `path` if already SQLite 3, else decrypt an encrypted FH4 `gamedbRC.slt` into cache."""
    with path.open("rb") as f:
        head = f.read(16)
    if head == SQLITE_MAGIC:
        return path
    if not is_encrypted_fh4_gamedb(path):
        raise ValueError(f"{path.name}: expected a readable SQLite 3 export or encrypted FH4 gamedbRC.slt")

    st = path.stat()
    tag = hashlib.sha256(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
    root = Path(cache_dir) if cache_dir is not None else Path(tempfile.gettempdir()) / "dsfforza-fh4-db"
    cached = root / f"fh4_gamedb_{tag}.slt"
    if cached.is_file():
        with cached.open("rb") as f:
            if f.read(16) == SQLITE_MAGIC:
                return cached
    return decrypt_file(path, cached)
