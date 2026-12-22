"""Offline unit tests for src/dsfforza/game/savecheck.py.

uv run python -m tests savecheck
"""

from __future__ import annotations

import struct
import tempfile
from pathlib import Path

from dsfforza.game import savecheck


def _make_block(
    *,
    flags: dict[int, int] | None = None,
    bits: dict[str, list[int]] | None = None,
    owned: list[int] | None = None,
    version: int = 1,
) -> bytes:
    buf = bytearray(savecheck.BLOCK)
    for idx in savecheck.GUARD_WORDS:
        struct.pack_into("<I", buf, idx * 4, savecheck.GUARD)
    struct.pack_into("<i", buf, savecheck.VERSION_AT, version)
    for i in range(304):
        struct.pack_into("<iI", buf, savecheck.FLAG_LIST + 8 * i, -1, 0)
        struct.pack_into("<i", buf, savecheck.OWNED_LIST + 4 * i, -1)
    for slot, (vid, f) in enumerate((flags or {}).items()):
        struct.pack_into("<iI", buf, savecheck.FLAG_LIST + 8 * slot, vid, f)
    for name, ids in (bits or {}).items():
        raw = 0
        for vid in ids:
            raw |= 1 << vid
        off = savecheck.BITS[name]
        buf[off : off + 40] = raw.to_bytes(40, "little")
    for slot, vid in enumerate(owned or []):
        struct.pack_into("<i", buf, savecheck.OWNED_LIST + 4 * slot, vid)
    return bytes(buf)


def _make_side(entries: list[tuple[int, int, int]]) -> bytes:
    body = b"".join(struct.pack("<HHI", vid, what, flags) for vid, what, flags in entries)
    header = struct.pack("<4sIII", b"DSFG", 1, len(entries), savecheck.fnv1a(body))
    return header + body


def test_read_block_ok_and_high_ids():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "autosave.dat"
        p.write_bytes(
            _make_block(
                flags={10: 0x3, 266: 0x7},
                bits={"unlocked-ever": [10, 266], "driven": [266], "take-a-ride": [266]},
                owned=[10, 266],
            )
        )
        block = savecheck.read_block(p)
        assert block["problems"] == []
        assert block["size"] == savecheck.BLOCK
        assert block["version"] == 1
        assert block["flags"] == {10: 0x3, 266: 0x7}
        assert block["bits"]["driven"] == [266]
        assert block["owned"] == [10, 266]


def test_read_block_rejects_bad_size_and_guard():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "autosave.dat"
        p.write_bytes(b"\x00" * 100)
        block = savecheck.read_block(p)
        assert block["problems"] and "size 100" in block["problems"][0]

        raw = bytearray(_make_block())
        raw[0:4] = b"\x00\x00\x00\x00"
        p.write_bytes(bytes(raw))
        block = savecheck.read_block(p)
        assert block["problems"] and "guard words" in block["problems"][0]


def test_read_side_round_trip_and_corruption():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "dsfcars-garage.dat"
        p.write_bytes(_make_side([(305, 0x3B, 0x7), (999, 0x3B, 0x7)]))
        side = savecheck.read_side(p)
        assert side["problems"] == []
        assert side["count"] == 2
        assert side["entries"][305] == (0x3B, 0x7)
        assert side["entries"][999] == (0x3B, 0x7)

        # Flip one byte in the body -> FNV-1a mismatch detected.
        corrupt = bytearray(p.read_bytes())
        corrupt[-1] ^= 0x01
        p.write_bytes(bytes(corrupt))
        side = savecheck.read_side(p)
        assert side["problems"] and "hash differs" in side["problems"][0]


def test_read_side_extended_roster_and_count_limit():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "dsfcars-garage.dat"
        entries = [(i, 0x3B, 0x7) for i in range(2201)]
        p.write_bytes(_make_side(entries))
        side = savecheck.read_side(p)
        assert side["problems"] == []
        assert side["entries"][2200] == (0x3B, 0x7)
        p.write_bytes(_make_side([*entries, (2201, 0x3B, 0x7)]))
        assert savecheck.read_side(p)["problems"]
