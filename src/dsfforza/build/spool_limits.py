"""Lossless retries for the clean exterior's rejected cabin levels (#578)."""

from __future__ import annotations

import copy
import struct
from collections.abc import Callable

from dsfforza.convert import chassis_variants
from dsfforza.formats.chnk import Entry, child, entry_size, walk

# Generic CHNK descriptions from the 1.04 MACO templates. Preserve any
# other names, including any added by future tools.
_LABELS = {
    "MACO": b"Material Container",
    "MAHE": b"Material Header",
    "MATX": b"Material MatXML",
    "MARC": b"Render Method Container",
    "MARH": b"Render Method Header",
    "MARP": b"Render Method Parameter",
}


def compact_materials(drsp: Entry) -> None:
    """Omit descriptive CHNK labels, retaining every material field and resource UID.

    Driver.exe 00BBAC20 and 00BBA220 dispatch by tag. The parameter's actual
    name is inside the MARP payload. Its 32-byte string and five dwords are
    read with byte and dword accesses (also 00BB9DB0), so a 4-byte boundary
    suffices. See research/spool-limits.md, "Exterior cabin packing".
    """
    for material in drsp.children:
        if material.tag != "MACO":
            continue
        for _, entry in walk([material]):
            if entry.name_raw == _LABELS.get(entry.tag):
                entry.name = None
                entry.name_raw = b""
            if entry.tag == "MARP" and entry_size(entry) == 52:
                entry.align_log2 = 2


def _draws(drsp: Entry, ib: bytes, count: int) -> dict | None:
    """The disjoint index ranges rebuild_drsp emits, including shared lens passes.

    SBBH v4 (00BB9A60): two stream UIDs, two base vertices, IB UID, first
    index and index count. Decline other layouts instead of guessing how
    to remap them. Only freshly built buffers have all these payloads.
    """
    ranges = {}
    for sub in drsp.children:
        if sub.tag != "SBMC":
            continue
        header = child(sub, "SBBH")
        data = header.payload
        if not data or len(data) != 0x48 or header.version != 4:
            return None
        if data[24:32] != bytes(8) or data[36:48] != bytes(12) or data[48:56] != ib or data[64:] != bytes(8):
            return None
        base = struct.unpack_from("<I", data, 32)[0]
        first, length = struct.unpack_from("<II", data, 56)
        ranges.setdefault((first, length, data[16:24], base), []).append(header)
    end = 0
    for first, length, _, _ in sorted(ranges):
        if first != end or length % 3:
            return None
        end += length
    return ranges if end == count else None


def _vertex_buffers(drsp: Entry) -> dict:
    vertices = {}
    for vb in drsp.children:
        if vb.tag == "VXCK":
            header, raw = child(vb, "VXHD"), child(vb, "VXDT")
            if not header.payload or len(header.payload) != 16 or raw.payload is None:
                return {}
            uid, n, stride = struct.unpack("<8sII", header.payload)
            if not stride or n * stride != len(raw.payload) or uid in vertices:
                return {}
            vertices[uid] = (header, raw, stride, bytearray())
    return vertices


def compact_vertices(drsp: Entry) -> bool:
    """Reindex within each draw using the entire encoded vertex as the key.

    The D3D9 triangle list reads VXDT[base + IXDT[first + i]]. Keep first,
    count, order and all stream bytes, including damage and skin attributes.
    Each draw still has its own contiguous, zero-based set of vertices, at
    most as many as its original uint16 indices addressed. Twins keep sharing.
    """
    buffers = [e for e in drsp.children if e.tag == "IXCK"]
    if len(buffers) != 1:
        return False
    hd = child(buffers[0], "IXHD").payload
    data = child(buffers[0], "IXDT")
    if not hd or len(hd) < 16 or data.payload is None:
        return False
    count, width = struct.unpack_from("<II", hd, 8)
    if width != 2 or count * width != len(data.payload):
        return False
    draws = _draws(drsp, hd[:8], count)
    if not draws:
        return False
    vertices = _vertex_buffers(drsp)
    if vertices.keys() != {key[2] for key in draws}:
        return False
    indices = list(struct.unpack(f"<{count}H", data.payload))
    new_bases = []
    for (first, length, uid, base), headers in draws.items():
        _, raw, stride, packed = vertices[uid]
        new_bases.append((headers, len(packed) // stride))
        seen = {}
        for i in range(first, first + length):
            offset = (base + indices[i]) * stride
            vertex = raw.payload[offset : offset + stride]
            if len(vertex) != stride:
                return False
            indices[i] = seen.setdefault(vertex, len(seen))
        packed.extend(b"".join(seen))
    if any(len(packed) > len(raw.payload) for _, raw, _, packed in vertices.values()):
        return False
    for header, raw, stride, packed in vertices.values():
        header.payload = header.payload[:8] + struct.pack("<II", len(packed) // stride, stride)
        raw.payload = bytes(packed)
    for headers, base in new_bases:
        for header in headers:
            header.payload = header.payload[:32] + struct.pack("<I", base) + header.payload[36:]
    data.payload = struct.pack(f"<{count}H", *indices)
    return True


def recover_cabin[T](
    stream,
    full: Entry,
    seed: bytes,
    exterior: Entry,
    rejected: list[tuple[Entry, T]],
    check: Callable[[Entry], list[str]],
) -> T | None:
    """Try higher detail only after the normal cabin ladder has a viable result.

    The outer LOD and brake-rotor retries must see the original failure if even
    the fallback is over. Measure actual variant records and alignment on a
    disposable entry. The real fill still runs once, in full/interior/exterior
    order with its original UID sequence. Each rejected entry is an owned
    snapshot paired with the converter's report for that detail level.
    """

    def fits(candidate: Entry) -> bool:
        if check(candidate):
            return False
        trial = copy.deepcopy(candidate)
        chassis_variants.fill(stream, full, None, trial, seed, log=lambda _: None, full_rebuilt=False)
        return not check(trial)

    if not fits(exterior):
        return None
    for candidate, info in rejected:
        drsp = child(child(candidate, "MDXN"), "DRSP")
        compact_materials(drsp)
        if fits(candidate) or (compact_vertices(drsp) and fits(candidate)):
            exterior.children = candidate.children
            return info
    return None
