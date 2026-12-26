"""Shader Model 3 bytecode in DSF GPUS effects (research/lights-re.md, section 1)."""

import re
import struct


def shader_length(code: bytes, start: int) -> int | None:
    """Bytes of the SM3 token stream at `start` (comments skipped by length, END 0x0000FFFF)."""
    p = start + 4
    while p + 4 <= len(code):
        (tok,) = struct.unpack_from("<I", code, p)
        if tok == 0x0000FFFF:
            return p + 4 - start
        if tok & 0xFFFF == 0xFFFE:
            p += 4 + (tok >> 16) * 4
            continue
        p += 4 + ((tok >> 24) & 0xF) * 4
    return None


def shaders(code: bytes):
    """(kind 'vs'/'ps', offset, bytecode) of every SM3 shader in an fx_2_0 effect."""
    for m in re.finditer(rb"\x00\x03(\xfe|\xff)\xff\xfe\xff", code):
        start = m.start()
        n = shader_length(code, start)
        if n:
            yield ("vs" if code[start + 2] == 0xFE else "ps"), start, code[start : start + n]


def fnv(code: bytes) -> str:
    """DSF Enhanced's shader hash (D5HashBytecode: FNV-1a over the bytes, end token included),
    the vs=/ps= names in its Trace log."""
    h = 2166136261
    for b in code:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return f"{h:08X}"


def registers(shader: bytes, register_set: int) -> dict[str, int]:
    """D3DXSHADER_CONSTANTTABLE is relative to the byte after CTAB, little endian on PC."""
    result = {}
    pos = 4
    while pos + 8 <= len(shader):
        token = struct.unpack_from("<I", shader, pos)[0]
        if token & 0xFFFF != 0xFFFE:
            break
        start = pos + 8
        pos += 4 + 4 * (token >> 16)
        if shader[start - 4 : start] != b"CTAB":
            continue
        count, info = struct.unpack_from("<II", shader, start + 12)
        for n in range(count):
            name, kind, index = struct.unpack_from("<IHH", shader, start + info + 20 * n)
            if kind == register_set:
                result[shader[start + name : shader.index(b"\0", start + name)].decode("ascii")] = index
        return result
    raise ValueError("missing SM3 constant table")


def samplers(shader: bytes) -> dict[int, str]:
    return {index: name for name, index in registers(shader, 3).items()}  # D3DXRS_SAMPLER
