"""Granny format 4 streams used by FH4 scene skeletons.

Implemented from the public BitKnit2 format description, including its
adaptive model and cache rules. See research/fh4-skeleton.md for validation.
https://github.com/carbonenginejs/runtime/blob/7007beb1339c04659f4a3f279d33e06d17d5c7a3/docs/resource/formats/bitknit2.md
"""

import struct
from bisect import bisect_right
from itertools import accumulate

# Reader resource limit per expanded stream, not a Granny format limit.
MAX_SIZE = 1 << 20
_QUANTUM = 1 << 16
_TOTAL = 1 << 15


class _Model:
    """15-bit cumulative frequencies, updated every 1024 observations."""

    def __init__(self, size, minimum=0):
        common = size - minimum
        self.table = [(_TOTAL - minimum) * i // common for i in range(common)]
        self.table.extend(range(_TOTAL - minimum, _TOTAL + 1))
        self.counts = [1] * size
        self.step, self.extra = divmod(_TOTAL - size, 1024)
        self.left = 1024

    def decode(self, state):
        base, code = divmod(state, _TOTAL)
        symbol = bisect_right(self.table, code) - 1
        low = self.table[symbol]
        state = base * (self.table[symbol + 1] - low) + code - low
        self.counts[symbol] += self.step
        self.left -= 1
        if not self.left:
            self.counts[symbol] += self.extra + 1
            totals = accumulate(self.counts, initial=0)
            self.table = [(a + b) // 2 for a, b in zip(self.table, totals, strict=True)]
            self.counts = [1] * len(self.counts)
            self.left = 1024
        return symbol, state


class _Stream:
    def __init__(self, data):
        self.data = data
        self.pos = 0
        # These models, distances and literal predictor persist across quanta.
        self.commands = [_Model(300, 36) for _ in range(4)]
        self.references = [_Model(40) for _ in range(4)]
        self.exponents = _Model(21)
        self.recent = [1] * 8
        self.distance = 1

    def word(self):
        if self.pos + 2 > len(self.data):
            raise ValueError("Truncated BitKnit2 word")
        self.pos += 2
        return struct.unpack_from("<H", self.data, self.pos - 2)[0]

    def normalize(self, state):
        return state if state >= 65536 else (state << 16) | self.word()

    def pop(self, model):
        # Raw bit counts and model symbols both alternate the two range states.
        if isinstance(model, int):
            state, value = divmod(self.a, 1 << model)
        else:
            value, state = model.decode(self.a)
        self.a, self.b = self.b, self.normalize(state)
        return value

    def offset(self, phase):
        rank = self.pop(self.references[phase])
        if rank < 8:
            value = self.recent.pop(rank)
            self.recent.insert(0, value)
            return value
        exponent = self.pop(self.exponents)
        extra = self.pop(exponent & 15)
        if exponent >= 16:
            extra = (extra << 16) | self.word()
        value = 32 * ((1 << exponent) + extra) + rank - 39
        # A new distance enters at rank 6. Only a cache hit promotes to rank 0.
        self.recent[7] = self.recent[6]
        self.recent[6] = value
        return value

    def quantum(self, out, end, size):
        first = self.word()
        if not first:
            stop = self.pos + end - len(out)
            if stop > len(self.data) or stop % 2:
                raise ValueError("Truncated or unaligned raw BitKnit2 quantum")
            out.extend(self.data[self.pos : stop])
            self.pos = stop
            return

        merged, split = divmod((first << 16) | self.word(), 16)
        merged = self.normalize(merged)
        self.a = self.normalize(merged >> split)
        high = 65536 << split
        self.b = high + ((merged << 16) | self.word()) % high
        if not out:
            out.append(self.pop(8))
        while len(out) < end:
            phase = len(out) & 3
            cmd = self.pop(self.commands[phase])
            if cmd < 256:
                out.append((cmd + out[-self.distance]) & 255)
                continue
            length = cmd - 254 if cmd < 288 else 32 + (1 << (cmd - 287)) + self.pop(cmd - 287)
            self.distance = self.offset(phase)
            # 61 FH4 scene payloads finish a match across the 64 KiB boundary.
            # The boundary ends command decoding, the stream size bounds writes.
            if self.distance > len(out) or len(out) + length > size:
                raise ValueError("Invalid BitKnit2 match")
            for _ in range(length):
                out.append(out[-self.distance])
        # Both states terminate here in every coded FH4 skeleton quantum.
        if self.a != 65536 or self.b != 65536:
            raise ValueError("Invalid BitKnit2 terminal states")


def decompress(data: bytes, size: int) -> bytes:
    """Expand one nonempty, word-aligned FH4 section or pointer-fixup stream."""
    if not 0 < size <= MAX_SIZE or size % 2 or len(data) % 2:
        raise ValueError("Invalid BitKnit2 size")
    stream = _Stream(data)
    if stream.word() != 0x75B1:
        raise ValueError("Bad BitKnit2 marker")
    out = bytearray()
    while len(out) < size:
        boundary = (len(out) // _QUANTUM + 1) * _QUANTUM
        stream.quantum(out, min(size, boundary), size)
    # Section payloads can have a final zero word to align to four bytes.
    if len(data) != stream.pos and not (len(data) == stream.pos + 2 and stream.pos % 4 == 2 and data.endswith(b"\0\0")):
        raise ValueError("Trailing BitKnit2 data")
    return bytes(out)
