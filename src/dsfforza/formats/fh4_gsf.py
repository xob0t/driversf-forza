"""FH4 Granny animation graph gauge scales from Animations/*.gsf.

See research/fh4-gauges.md. Read the named parameter and track edges,
rather than assuming a node label or a fixed position within the graph.
"""

from __future__ import annotations

import math
import struct
import zlib
from collections import defaultdict

# Granny file magic for little-endian 32- or 64-bit pointers.
_POINTER = {
    bytes.fromhex("29de6cc0baa4532b25f5b7a5f666e2ee"): 4,
    bytes.fromhex("e59b495e6f631f141e13eba990beedc4"): 8,
}
_SLOTS = {"speedometer": "speed", "tachometer": "tach"}


class _Graph:
    def __init__(self, blob):
        self.width = _POINTER.get(blob[:16])
        if self.width is None or len(blob) < 456:
            raise ValueError("Not a Granny GSF")
        version, length, crc, table, count, ts, _, section, base, tag = struct.unpack_from("<10I", blob, 32)
        if (
            (version, table, count, ts, section, base, tag) != (7, 72, 8, 6, 0, 0, 0x806574E2)
            or len(blob) != length
            or zlib.crc32(blob[104:]) != crc
        ):
            raise ValueError("Unexpected FH4 GSF header")
        self.data, self.links = self._section(blob, 0)
        _, refs = self._section(blob, 6)
        # The first member of each concrete node schema is ContextUID_<kind>.
        # The corresponding variant references precede each instance pointer.
        types = {}
        for field, (target, offset) in refs.items():
            if target == 0 and self.data.startswith(b"ContextUID_", offset):
                types[field - 4] = self._text(offset).removeprefix("ContextUID_")
        self.nodes = {}
        for field, (target, offset) in self.links.items():
            if target == 6 and offset in types and field + self.width in self.links:
                self.nodes[self.ptr(field + self.width)] = types[offset]

    def _section(self, blob, index):
        codec, pos, n, size, _, _, _, reloc, count = struct.unpack_from("<9I", blob, 104 + 44 * index)
        if pos + n > len(blob) or reloc + 12 * count > len(blob):
            raise ValueError("Truncated GSF section")
        if codec or n != size:
            raise ValueError("Unsupported GSF section")
        links = {}
        for src, target, dest in struct.iter_unpack("<III", blob[reloc : reloc + 12 * count]):
            if src + self.width > size or target not in (0, 6) or src in links:
                raise ValueError("Invalid GSF relocation")
            links[src] = (target, dest)
        return blob[pos : pos + n], links

    def ptr(self, field):
        target, offset = self.links.get(field, (None, None))
        if target != 0 or offset >= len(self.data):
            raise ValueError("Bad GSF node pointer")
        return offset

    def _text(self, pos):
        return self.data[pos : self.data.index(0, pos)].decode("ascii")

    def name(self, field):
        return self._text(self.ptr(field))

    def u32(self, pos):
        return struct.unpack_from("<I", self.data, pos)[0]

    def array(self, field, stride):
        n = self.u32(field)
        if not n:
            return range(0)
        start = self.ptr(field + 4)
        end = start + n * stride
        if end > len(self.data):
            raise ValueError("Bad GSF array")
        return range(start, end, stride)

    def edges(self, node, *, outputs=False):
        # nodeToken.Name pointer, NameIsDefault and X,Y, then InputEdges and OutputEdges.
        base = self.ptr(node + 4) + self.width + 12
        if outputs:
            base += 4 + self.width
        return self.array(base, 16 + 3 * self.width)

    def other(self, edge):
        # EdgeName, EdgeType, IsInternal, ForwardEdge, OtherNode variant, OtherNodeEdge.
        field = edge + 12 + 2 * self.width
        # Unconnected sockets have no OtherNode relocation. Keep the other
        # branches readable, while still rejecting invalid non-null pointers.
        if field not in self.links:
            return None, None
        return self.ptr(field), self.u32(edge + 12 + 3 * self.width)

    def payload(self, node):
        return self.ptr(node + 4 + self.width)

    def _parameter(self, node, index, family):
        # Public output names run parallel to the 36-byte records.
        if self.name(self.ptr(node + 4)).casefold() != "gauges":
            return None
        records = self.array(self.payload(node), 36)
        outputs = self.edges(node, outputs=True)
        if index >= len(records) or len(outputs) != len(records) or self.name(outputs[index]).casefold() != family:
            return None
        low, _, high = struct.unpack_from("<fff", self.data, records[index])
        if low != 0 or high <= 0 or not math.isfinite(high):
            return None
        return high

    def _maximum(self, node, family):
        # Follow the equation's sole edge through the state-machine and blend
        # graph sockets. Autovista and InRace_Focus have separate branches.
        edges = self.edges(node)
        if len(edges) != 1:
            return None
        edge = edges[0]
        seen = set()
        while edge not in seen:
            seen.add(edge)
            parent, index = self.other(edge)
            kind = self.nodes.get(parent)
            if kind == "parameters":
                return self._parameter(parent, index, family)
            if kind not in ("blend_graph", "state_machine"):
                return None
            inputs = self.edges(parent)
            if index >= len(inputs):
                return None
            edge = inputs[index]
        return None

    def _equation(self, node, family):
        if self.nodes.get(node) != "linear_equation":
            return None
        a, b = struct.unpack_from("<ff", self.data, self.payload(node))
        if a <= 0 or not math.isfinite(a) or b != 0:
            return None
        maximum = self._maximum(node, family)
        return (maximum, a) if maximum is not None else None

    def scales(self):
        slopes = defaultdict(set)
        for node, kind in self.nodes.items():
            if kind != "timeselect":
                continue
            # Pose must refer to the slot of the corresponding GR2. Several
            # builds use generic node labels "Time select" and "Linear Eq.".
            edges = {self.name(o).casefold(): o for o in self.edges(node)}
            if "pose" not in edges or "time" not in edges:
                continue
            source, _ = self.other(edges["pose"])
            if self.nodes.get(source) != "anim_source":
                continue
            payload = self.payload(source)
            if payload not in self.links:
                continue
            slot = self.name(self.ptr(payload)).casefold()
            if slot not in _SLOTS:
                continue
            family = _SLOTS[slot]
            time, _ = self.other(edges["time"])
            # A nonlinear remap or differing LOD graph invalidates the
            # automatic single-slope conversion for that needle only.
            slope = self._equation(time, family) if self.u32(self.payload(node)) == 1 else None
            slopes[family].add(slope)
        return {k: next(iter(seq)) for k, seq in slopes.items() if len(seq) == 1 and None not in seq}


def read_archive(archive):
    """Read the car's sole animation graph. Missing or ambiguous graphs keep static needles."""
    files = [
        name
        for name in archive.namelist()
        if name.casefold().startswith("animations/") and name.casefold().endswith(".gsf")
    ]
    if len(files) != 1:
        return {}
    return read_scales(archive.read(files[0]))


def read_scales(blob: bytes) -> dict[str, tuple[float, float]]:
    """Map speed and tach to the declared maximum and time equation coefficient."""
    try:
        return _Graph(blob).scales()
    except (struct.error, ValueError):
        # An unreadable optional animation graph keeps the original static cabin.
        return {}


def dial_limit(scale: tuple[float, float], family: str, sweep: float) -> float | None:
    """Return the DSF endpoint only if both source fields encode the same DSF values."""
    maximum, a = scale
    # DSF writes integer degrees per 80 mph / 5000 rpm and stores the top mark
    # to tenths in GaugeCalibration (convert/cockpit/geometry.py). GSF uses
    # mph and thousands of rpm. See research/fh4-gauges.md for the dial faces.
    if family not in _SLOTS.values() or any(not math.isfinite(v) or v <= 0 for v in (*scale, sweep)):
        return None
    units = 1000 if family == "tach" else 1
    top = maximum * units
    end = units / a
    if round(top, 1) <= 0:
        return None
    per = (5000 if family == "tach" else 80) * sweep
    if round(top, 1) == round(end, 1) and round(per / top) == round(per / end):
        return top
    return None
