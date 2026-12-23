"""Builder: the new submodels, buffers and materials of a DSF model package."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from dsfforza.convert.dsf_common import (  # noqa: F401 - re-exported for forza2dsf.__init__
    MATERIAL_LAYOUT,
    ROLE_OF,
    SHARED,
    SHARED_EXTERIOR,
)

# --- building a DSF model package ---------------------------------------------


@dataclass
class NewSub:
    uid: bytes
    material: bytes
    stride: int
    base_vertex: int
    first_index: int
    index_count: int
    flag: int


@dataclass
class Builder:
    uid_prefix: bytes
    counter: int = 0
    buffers: dict[int, bytearray] = field(default_factory=dict)  # stride -> vertex bytes
    indices: list[int] = field(default_factory=list)
    subs: list[NewSub] = field(default_factory=list)
    # material UID -> (vertex stride, MODL flag): MATERIAL_LAYOUT plus this conversion's
    # host materials (convert shares one dict between its builders).
    layout: dict[bytes, tuple[int, int]] = field(default_factory=lambda: dict(MATERIAL_LAYOUT))

    # Optional private face. Keep only the trace of the winning conversion.
    dial_trace: list = field(default_factory=list)

    def rebase_dial(self, sources):
        """Follow the exterior panel merge. compact moved the merged draws
        and left each discarded source's first index and base intact."""
        mapped = []
        for draw, group in sources:
            first = draw.first_index
            for sub in group:
                for start, ids, uv in self.dial_trace:
                    offset = start - sub.first_index
                    if offset >= 0 and offset + ids.size <= sub.index_count:
                        mapped.append((first + offset, ids + (sub.base_vertex - draw.base_vertex), uv))
                first += sub.index_count
        self.dial_trace = sorted(mapped, key=lambda t: t[0]) if len(mapped) == len(self.dial_trace) else []

    def split_scene_draws(self, part_lods: dict) -> None:
        """Keep every index in order while fitting DSF's 16-bit primitive count."""
        # Chiron, vm1-20261222-062410: 65,535 triangles visible, 65,536
        # disappear with the same index buffer. research/fh4-import.md.
        limit = 3 * 0xFFFF
        groups = {}
        for sub in self.subs:
            if sub.index_count <= limit:
                continue
            groups[sub.uid] = [
                replace(
                    sub,
                    uid=self.new_uid() if start else sub.uid,
                    first_index=sub.first_index + start,
                    index_count=min(limit, sub.index_count - start),
                )
                for start in range(0, sub.index_count, limit)
            ]
        if groups:
            self.subs = [draw for sub in self.subs for draw in groups.get(sub.uid, [sub])]
            for masks in part_lods.values():
                for mask, subs in masks.items():
                    masks[mask] = [draw for sub in subs for draw in groups.get(sub.uid, [sub])]

    def new_uid(self) -> bytes:
        """A vanilla-looking resource UID: [counter<<4] 0x12 [counter>>4] prefix[3]
        then byte 7 = 0x2D.

        The engine stores a resolved resource as a pointer in the same 8-byte
        slot and marks it by setting the top bit of byte 7 (research/upvh.md),
        so byte 7 must keep that bit clear. Our first scheme put a counter in
        byte 7 and crashed once it reached 0x80; a scheme with byte 7 = 0x2E
        and arbitrary bytes 0..6 crashed too. This layout, copied from vanilla
        UIDs (byte 1 = 0x12, byte 7 = 0x2D), loads with 130+ new submodels
        (runs 20261022-004457 and -004637). Unique for 4095 resources per
        builder; different builders must use different prefixes."""
        self.counter += 1
        if self.counter > 0xFFF:
            raise ValueError("too many resources for one UID prefix")
        p = self.uid_prefix
        return bytes([(self.counter << 4) & 0xFF, 0x12, self.counter >> 4, p[0], p[1], p[2], p[3] & 0x7F, 0x2D])

    def add(self, material: bytes, verts: list[bytes] | bytes | bytearray, tris: list[tuple[int, int, int]]) -> NewSub:
        stride, flag = self.layout[material]
        buf = self.buffers.setdefault(stride, bytearray())
        base = len(buf) // stride
        if isinstance(verts, (bytes, bytearray, memoryview)):
            buf += verts
        else:
            buf += b"".join(verts)
        first = len(self.indices)
        ext = self.indices.extend
        for t in tris:
            ext(t)
        sub = NewSub(self.new_uid(), material, stride, base, first, len(tris) * 3, flag)
        self.subs.append(sub)
        return sub

    def add_flat(self, material: bytes, verts_bytes: bytes, flat_indices: list[int]) -> NewSub:
        stride, flag = self.layout[material]
        buf = self.buffers.setdefault(stride, bytearray())
        base = len(buf) // stride
        buf += verts_bytes
        first = len(self.indices)
        self.indices.extend(flat_indices)
        sub = NewSub(self.new_uid(), material, stride, base, first, len(flat_indices), flag)
        self.subs.append(sub)
        return sub
