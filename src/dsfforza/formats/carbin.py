"""Parse Xbox 360 Forza .carbin car models: FH1 (TypeId 5) and FM4 (TypeId 1/2/3).

Written from the format description in carbin-garage's docs
(docs/FH1_CARBIN_CONDENSED.md, FH1_CARBIN_MASTER.md, FM4_CARBIN_CONDENSED.md,
CARBIN_TRANSCODE.md; GPL-3.0 project, github.com/ItsNotPaths/carbin-garage).
No code is taken from it. Everything is big-endian.

File: header (variable; 0x4DC bytes in an FH1 main carbin, 0x1020 in the FM4
370Z main carbin), then u32 part_count, then part_count sections. The parser
finds the start by trying each plausible part_count position. FH1 layout
(section version 3):

    u32 marker (5), f32 offset[3], target_min[3], target_max[3]
    28 bytes, u32 perm_count + perm_count*16, 4, u32 cnt2 + cnt2*2, 12
    u8 name_len + name, u32 version (3)
    u32 lod_vcount, u32 lod_vsize, [u32 bone_weights, (u32 section_id if bone_weights)]
    LOD pool (LOD1..4 vertices), 4, u32 subpart_count, subsections
    4, i32 lod0_vcount, u32 lod0_vsize, [same bone block if lod0_vcount]
    LOD0 pool, tail

Subsection: 5, f32 uv_offset_scale[8], 36, i32 name_len + name, i32 lod,
u32 index_type (4 list, 6 strip), f32[6], f32[8], u32 version (4),
u32 0, i32 index_count, i32 index_size, indices, 4.

Vertex (28 bytes): int16 x,y,z,s (spos = ShortN(xyz) * ShortN(s)),
u16 uv0[2], u16 uv1[2], int16 quaternion[4] (normal = rotation row 0), 4 bytes.
World position = remap(spos, pool min/max, target_min/max) + offset.

FM4 differences (section version 2, CARBIN_TRANSCODE.md "four deltas"):
  * no bone-weight words before either vertex pool;
  * vertices are 32 bytes: the same first 24 bytes, then 8 opaque bytes
    (FH1 keeps 4);
  * subsections carry u32 3 before the index count, without FH1's extra u32 0;
  * the section tail is 9 bytes, u32 a, u32 b, a*b, 4, u32 c, u32 d, c*d
    (no padding probe needed);
  * the file ends with a 24-byte footer after the last section.
TypeIds: FH1 main/lod0/cockpit 5, FM4 ones 2; caliper/rotor carbins are 1
in both games, so the game is told apart by the section version.
"""

from __future__ import annotations

import argparse
import math
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

MAIN_BODY_START = 0x4DC  # FH1 main carbins
TYPE_IDS = (1, 2, 3, 5)  # 5: FH1 main/lod0/cockpit; 2 (3): FM4 ones; 1: caliper/rotor in both
SECTION_VERSIONS = {3: "FH1", 2: "FM4"}
VERTEX_SIZES = (28, 32)  # FH1, FM4
# Cockpit carbin header's 15-entry Gauges table: parsed by FM4 0x82880a68 -> 0x8286fb20
# (offset 0x270, section version 2) and FH1 0x82c58580 -> 0x82c55da0 (offset 0x274, version 3).
# Each entry is 36 bytes BE: GaugePivot (4 x f32), GaugeAxis (4 x f32), MaxRotation (f32 rad).
GAUGE_HEADER_NAMES = (
    "speed",
    "tach",
    "fuel",
    "boost",
    "oiltemp",
    "oilpressure",
    "watertemp",
    "volt",
    "gaugea",
    "gaugeb",
    "gaugec",
    "gauged",
    "gaugee",
    "gaugef",
    "power",
)
GAUGE_HEADER_OFFSETS = {2: 0x270, 3: 0x274}
GAUGE_HEADER_STRIDE = 36
# Cockpit carbin header's CDriverControls RightHandOuterPosition / LeftHandOuterPosition
# (4 x f32 BE each; FM4 0x8286df00..0x8286e200 at 0x1C8/0x1D8, FH1 +4 header delta).
# Their midpoint is usable on 707/718 cached carbins (701 matching CarPartPositions[PartId=9]
# within 1 mm) and acts as a DB-free fallback when CarPartPositions is absent.
DRIVER_HAND_OFFSETS = {2: (0x1C8, 0x1D8), 3: (0x1CC, 0x1DC)}
# CDriverControls::SteeringWheelPositionLOD0 (4 x f32 BE; FM4 0x8286e0f8 at 0x228,
# FH1 +4 header delta at 0x22C): exact pivot for ICarPresentation::SetSteeringWheelAngle
# (FM4 0x82314794..0x823147ac).
WHEEL_POS_HEADER_OFFSETS = {2: 0x228, 3: 0x22C}
# CDriverControls::SteeringWheelAxisLOD0 (4 x f32 BE; FM4 at 0x238, FH1 +4 header
# delta at 0x23C, immediately after SteeringWheelPositionLOD0): unit steering-column
# axis pointing towards the driver (+z in carbin space; confirmed across 709/709
# non-stub cached FM4/FH1 cockpit carbins: ||a|| in 0.9999999..1.0000001, w == 0.0).
WHEEL_AXIS_HEADER_OFFSETS = {2: 0x238, 3: 0x23C}


def read_header_hand_midpoint(
    data: bytes, version: int, header_end: int | None = None
) -> tuple[float, float, float] | None:
    """Midpoint of CDriverControls RightHandOuterPosition and LeftHandOuterPosition
    from a cockpit carbin header (carbin space, front -z), or None on stubs/short headers."""
    offsets = DRIVER_HAND_OFFSETS.get(version)
    limit = len(data) if header_end is None else min(len(data), header_end)
    if offsets is None or limit < max(offsets) + 16:
        return None
    right = struct.unpack_from(">4f", data, offsets[0])
    left = struct.unpack_from(">4f", data, offsets[1])
    if not all(math.isfinite(v) and abs(v) < 10.0 for v in (*right, *left)):
        return None
    if abs(right[3]) > 1e-4 or abs(left[3]) > 1e-4:
        return None
    if math.dist(right[:3], left[:3]) < 0.05:
        return None
    return (0.5 * (right[0] + left[0]), 0.5 * (right[1] + left[1]), 0.5 * (right[2] + left[2]))


def read_header_wheel_position(
    data: bytes, version: int, header_end: int | None = None
) -> tuple[float, float, float] | None:
    """CDriverControls::SteeringWheelPositionLOD0 from a cockpit carbin header
    (TypeId 2/5, carbin space, front -z), or None on stubs/zero/short headers.
    Low-level reader: callers should invoke only on cockpit carbins (parse_full
    gates on TypeId in (2, 5) and pairs this with SteeringWheelAxisLOD0)."""
    offset = WHEEL_POS_HEADER_OFFSETS.get(version)
    limit = len(data) if header_end is None else min(len(data), header_end)
    if offset is None or limit < offset + 16:
        return None
    x, y, z, w = struct.unpack_from(">4f", data, offset)
    if not all(math.isfinite(v) and abs(v) < 10.0 for v in (x, y, z, w)):
        return None
    if abs(w) > 1e-4 or (x == 0.0 and y == 0.0 and z == 0.0):
        return None
    return (x, y, z)


def read_header_wheel_axis(
    data: bytes, version: int, header_end: int | None = None
) -> tuple[float, float, float] | None:
    """CDriverControls::SteeringWheelAxisLOD0 from a cockpit carbin header
    (TypeId 2/5, unit vector in carbin space pointing from the wheel towards
    the driver, +z), or None on zero/non-unit/non-finite/short headers.
    Low-level reader: callers should invoke only on cockpit carbins (parse_full
    gates on TypeId in (2, 5) and pairs this with SteeringWheelPositionLOD0)."""
    offset = WHEEL_AXIS_HEADER_OFFSETS.get(version)
    limit = len(data) if header_end is None else min(len(data), header_end)
    if offset is None or limit < offset + 16:
        return None
    ax, ay, az, aw = struct.unpack_from(">4f", data, offset)
    if not all(math.isfinite(v) for v in (ax, ay, az, aw)) or abs(aw) > 1e-4:
        return None
    length = math.sqrt(ax * ax + ay * ay + az * az)
    if not 0.9 < length < 1.1:
        return None
    return (ax / length, ay / length, az / length)


@dataclass(slots=True)
class HeaderGauge:
    """One slot of a cockpit carbin header's Gauges table (research/cockpit.md)."""

    pivot: tuple[float, float, float]
    axis: tuple[float, float, float]
    max_rotation: float  # radians; rotated linearly as MaxRotation * param (FM4 0x8236ff70)


def read_header_gauges(data: bytes, version: int, header_end: int | None = None) -> dict[str, HeaderGauge]:
    """Read the 15-entry Gauges table from a cockpit carbin header, or {} when the
    header is shorter (e.g. a main carbin with emitters) or fails sanity checks."""
    offset = GAUGE_HEADER_OFFSETS.get(version)
    limit = len(data) if header_end is None else min(len(data), header_end)
    if offset is None or limit < offset + len(GAUGE_HEADER_NAMES) * GAUGE_HEADER_STRIDE:
        return {}
    out: dict[str, HeaderGauge] = {}
    for i, name in enumerate(GAUGE_HEADER_NAMES):
        x, y, z, w, ax, ay, az, aw, mr = struct.unpack_from(">9f", data, offset + i * GAUGE_HEADER_STRIDE)
        if not all(math.isfinite(v) for v in (x, y, z, w, ax, ay, az, aw, mr)):
            return {}
        axis_len = math.sqrt(ax * ax + ay * ay + az * az)
        if abs(w) > 1e-4 or abs(aw) > 1e-4 or not 0.9 < axis_len < 1.1 or abs(mr) >= 10.0:
            return {}
        out[name] = HeaderGauge((x, y, z), (ax, ay, az), mr)
    return out


class CarbinError(ValueError):
    pass


@dataclass(slots=True)
class Vertex:
    position: tuple[float, float, float]
    uv0: tuple[float, float]
    uv1: tuple[float, float]
    normal: tuple[float, float, float]
    extra: bytes = b""  # trailing undecoded bytes: 4 in FH1, 8 in FM4


class _VertexPool:
    """Lazy Sequence[Vertex] backed by decoded numpy arrays so vectorized passes avoid
    allocating hundreds of thousands of Python Vertex objects unless actually indexed."""

    __slots__ = ("_arrays", "_extra_arr", "_items", "_n", "_position_step", "_reads", "quaternions")
    __hash__ = None

    def __init__(self, items=None, arrays=None, *, extra_arr=None, position_step=None, quaternions=None):
        self.quaternions = quaternions
        if items is not None:
            self._items: list[Vertex] | None = list(items)
            self._n = len(self._items)
        else:
            self._items = None if arrays is not None else []
            self._n = len(arrays[0]) if arrays is not None else 0
        self._arrays = arrays
        self._extra_arr = extra_arr
        self._position_step: tuple[float, float, float] | None = position_step
        self._reads = 0

    @property
    def position_step(self) -> tuple[float, float, float] | None:
        """Per-axis upper bound on 16-bit encoded XYZ quantisation step from the decoded pool."""
        return self._position_step

    def _invalidate(self) -> None:
        self._arrays = None
        self._extra_arr = None
        self.quaternions = None

    def _materialize(self) -> list[Vertex]:
        items = self._items
        if items is not None:
            return items
        pos_arr, nrm_arr, uv0_arr, uv1_arr, _ = self._arrays
        positions = zip(pos_arr[:, 0].tolist(), pos_arr[:, 1].tolist(), pos_arr[:, 2].tolist())
        normals = zip(nrm_arr[:, 0].tolist(), nrm_arr[:, 1].tolist(), nrm_arr[:, 2].tolist())
        uv0s = zip(uv0_arr[:, 0].tolist(), uv0_arr[:, 1].tolist())
        uv1s = zip(uv1_arr[:, 0].tolist(), uv1_arr[:, 1].tolist())
        extra_arr = self._extra_arr
        if extra_arr is not None and extra_arr.shape[1] > 0:
            raw_b = extra_arr.tobytes()
            elen = extra_arr.shape[1]
            extras = (raw_b[off : off + elen] for off in range(0, len(raw_b), elen))
        else:
            import itertools

            extras = itertools.repeat(b"", self._n)
        items = list(map(Vertex, positions, uv0s, uv1s, normals, extras))
        self._items = items
        return items

    def __len__(self) -> int:
        return self._n

    def __bool__(self) -> bool:
        return self._n > 0

    def __getitem__(self, idx):
        items = self._items
        if items is not None:
            return items[idx]
        if isinstance(idx, int):
            n = self._n
            if idx < 0:
                idx += n
            if idx < 0 or idx >= n:
                raise IndexError("list index out of range")
            self._reads += 1
            if self._reads <= max(64, n >> 2):
                pos_arr, nrm_arr, uv0_arr, uv1_arr, _ = self._arrays
                p = pos_arr[idx]
                u0 = uv0_arr[idx]
                u1 = uv1_arr[idx]
                nm = nrm_arr[idx]
                ea = self._extra_arr
                ex = ea[idx].tobytes() if (ea is not None and ea.shape[1] > 0) else b""
                return Vertex(
                    (float(p[0]), float(p[1]), float(p[2])),
                    (float(u0[0]), float(u0[1])),
                    (float(u1[0]), float(u1[1])),
                    (float(nm[0]), float(nm[1]), float(nm[2])),
                    ex,
                )
        return self._materialize()[idx]

    def __setitem__(self, idx, value) -> None:
        items = self._materialize()
        items[idx] = value
        self._n = len(items)
        self._invalidate()

    def __delitem__(self, idx) -> None:
        items = self._materialize()
        del items[idx]
        self._n = len(items)
        self._invalidate()

    def append(self, item: Vertex) -> None:
        items = self._materialize()
        items.append(item)
        self._n = len(items)
        self._invalidate()

    def extend(self, more) -> None:
        items = self._materialize()
        items.extend(more)
        self._n = len(items)
        self._invalidate()

    def __iter__(self):
        return iter(self._materialize())

    def __add__(self, other):
        return self._materialize() + (other._materialize() if isinstance(other, _VertexPool) else list(other))

    def __radd__(self, other):
        return list(other) + self._materialize()

    def __iadd__(self, other):
        self.extend(other)
        return self

    def __eq__(self, other):
        if isinstance(other, _VertexPool):
            return self._materialize() == other._materialize()
        if isinstance(other, list):
            return self._materialize() == other
        return NotImplemented

    def copy(self) -> list[Vertex]:
        return list(self._materialize())

    def __getstate__(self):
        return (self._items, self._arrays, self._extra_arr, self._n, self.quaternions, self._position_step)

    def __setstate__(self, state):
        self.quaternions = None
        self._position_step = None
        self._reads = 0
        if isinstance(state, tuple) and len(state) == 6:
            self._items, self._arrays, self._extra_arr, self._n, self.quaternions, self._position_step = state
        elif isinstance(state, tuple) and len(state) == 5:
            self._items, self._arrays, self._extra_arr, self._n, self.quaternions = state
        elif isinstance(state, tuple) and len(state) == 4:
            self._items, self._arrays, self._extra_arr, self._n = state
        elif isinstance(state, dict):
            # Legacy list-subclass pickles carry __dict__ with `_arrays` and populate items via append/extend.
            self._items = []
            self._arrays = state.get("_arrays")
            self._extra_arr = state.get("_extra_arr")
            self._n = 0
        else:
            self._items = []
            self._arrays = None
            self._extra_arr = None
            self._n = 0


_POOL_ARRAYS: dict[int, tuple[list, tuple]] = {}
_POOL_ARRAYS_KEEP = 256


def pool_arrays(pool: list[Vertex]):
    """Return (pos (V,3), nrm (V,3), uv0 (V,2), uv1 (V,2), ao_u8 (V,) or None) as float64/uint8 arrays."""
    arrays = getattr(pool, "_arrays", None)
    if arrays is not None and len(arrays[0]) == len(pool):
        return arrays
    pid = id(pool)
    hit = _POOL_ARRAYS.get(pid)
    if hit is not None and hit[0] is pool and len(hit[1][0]) == len(pool):
        return hit[1]
    import numpy as np

    n = len(pool)
    if n == 0:
        return (
            np.empty((0, 3), dtype=np.float64),
            np.empty((0, 3), dtype=np.float64),
            np.empty((0, 2), dtype=np.float64),
            np.empty((0, 2), dtype=np.float64),
            None,
        )
    v0 = pool[0]
    pos = np.array([v.position for v in pool], dtype=np.float64).reshape(n, 3)
    nrm = (
        np.array([v.normal for v in pool], dtype=np.float64).reshape(n, 3)
        if hasattr(v0, "normal")
        else np.zeros((n, 3), dtype=np.float64)
    )
    uv0 = (
        np.array([v.uv0 for v in pool], dtype=np.float64).reshape(n, 2)
        if hasattr(v0, "uv0")
        else np.zeros((n, 2), dtype=np.float64)
    )
    uv1 = (
        np.array([v.uv1 for v in pool], dtype=np.float64).reshape(n, 2)
        if hasattr(v0, "uv1")
        else np.zeros((n, 2), dtype=np.float64)
    )
    ao = (
        np.fromiter((v.extra[0] if v.extra else 0 for v in pool), dtype=np.uint8, count=n)
        if hasattr(v0, "extra") and any(v.extra for v in pool)
        else None
    )
    res = (pos, nrm, uv0, uv1, ao)
    if isinstance(pool, _VertexPool):
        pool._arrays = res
    else:
        if len(_POOL_ARRAYS) >= _POOL_ARRAYS_KEEP:
            _POOL_ARRAYS.clear()
        _POOL_ARRAYS[pid] = (pool, res)
    return res


def sub_tri_array(sub):
    """Return `sub.tri_array()`, falling back to `sub.triangles()` for lightweight test stubs."""
    fn = getattr(sub, "tri_array", None)
    if fn is not None:
        return fn()
    import numpy as np

    return np.array(sub.triangles(), dtype=np.int32).reshape(-1, 3)


class _IndexBuffer:
    """Lazy Sequence[int] backed by raw big-endian u16/u32 bytes from a carbin subsection,
    avoiding allocating millions of Python int objects when only tri_array() is needed."""

    __slots__ = ("_count", "_elem_size", "_items", "_raw")
    __hash__ = None

    def __init__(self, raw: bytes, count: int, elem_size: int):
        self._raw: bytes | None = raw
        self._count = count
        self._elem_size = elem_size
        self._items: list[int] | None = None

    def _materialize(self) -> list[int]:
        items = self._items
        if items is not None:
            return items
        fmt = f">{self._count:d}{'H' if self._elem_size == 2 else 'I'}"
        items = list(struct.unpack(fmt, self._raw))
        self._items = items
        return items

    def __len__(self) -> int:
        return self._count if self._items is None else len(self._items)

    def __bool__(self) -> bool:
        return len(self) > 0

    def __getitem__(self, idx):
        items = self._items
        if items is not None:
            return items[idx]
        if isinstance(idx, int):
            n = self._count
            if idx < 0:
                idx += n
            if idx < 0 or idx >= n:
                raise IndexError("list index out of range")
            fmt = ">H" if self._elem_size == 2 else ">I"
            return struct.unpack_from(fmt, self._raw, idx * self._elem_size)[0]
        return self._materialize()[idx]

    def __setitem__(self, idx, value) -> None:
        items = self._materialize()
        items[idx] = value
        self._raw = None
        self._count = len(items)

    def __delitem__(self, idx) -> None:
        items = self._materialize()
        del items[idx]
        self._raw = None
        self._count = len(items)

    def append(self, value: int) -> None:
        items = self._materialize()
        items.append(value)
        self._raw = None
        self._count = len(items)

    def extend(self, values) -> None:
        items = self._materialize()
        items.extend(values)
        self._raw = None
        self._count = len(items)

    def __iter__(self):
        return iter(self._materialize())

    def __eq__(self, other):
        if isinstance(other, _IndexBuffer):
            if self._raw is not None and other._raw is not None and self._elem_size == other._elem_size:
                return self._count == other._count and self._raw == other._raw
            return self._materialize() == other._materialize()
        if isinstance(other, list):
            return self._materialize() == other
        return NotImplemented

    def copy(self) -> list[int]:
        return list(self._materialize())

    def __getstate__(self):
        return (self._raw, self._count, self._elem_size, self._items)

    def __setstate__(self, state):
        self._raw, self._count, self._elem_size, self._items = state


@dataclass
class SubSection:
    material: str
    lod: int
    index_type: int
    uv_transform: tuple[float, ...]  # (x_off, x_scale, y_off, y_scale) for uv0, then uv1
    indices: list[int]
    # (indices list, index type, length, triangles, tri_array_or_None) of the last triangles() call
    _triangles: tuple | None = field(default=None, init=False, repr=False, compare=False)

    def triangles(self) -> list[tuple[int, int, int]]:
        """The index buffer's triangles, a new list each call. Worked out once per index
        list (the converter asks for one subsection's dozens of times): assigning other
        indices or another index type makes them again; don't change `indices` in place."""
        cached = self._triangles
        if (
            cached is not None
            and cached[0] is self.indices
            and cached[1] == self.index_type
            and cached[2] == len(self.indices)
        ):
            if cached[3] is not None:
                return cached[3].copy()
            arr = cached[4]
            tris = list(zip(arr[:, 0].tolist(), arr[:, 1].tolist(), arr[:, 2].tolist(), strict=True))
            self._triangles = (cached[0], cached[1], cached[2], tris, arr)
            return tris.copy()
        arr = self._decode_triangles_array()
        tris = list(zip(arr[:, 0].tolist(), arr[:, 1].tolist(), arr[:, 2].tolist(), strict=True))
        self._triangles = (self.indices, self.index_type, len(self.indices), tris, arr)
        return tris.copy()

    def tri_array(self):
        """(T, 3) int32 numpy array of triangle vertex indices, cached alongside triangles()."""
        cached = self._triangles
        if (
            cached is not None
            and cached[0] is self.indices
            and cached[1] == self.index_type
            and cached[2] == len(self.indices)
        ):
            return cached[4]
        arr = self._decode_triangles_array()
        self._triangles = (self.indices, self.index_type, len(self.indices), None, arr)
        return arr

    def _decode_triangles_array(self):
        import numpy as np

        idx = self.indices
        if isinstance(idx, _IndexBuffer) and idx._raw is not None:
            if self.index_type not in (4, 6):
                raise CarbinError(f"unknown index type {self.index_type}")
            from dsfforza import _accel

            fast = _accel.carbin_decode_indices(idx._raw, idx._count, idx._elem_size, self.index_type)
            if fast is not None:
                return fast
            dt = ">u2" if idx._elem_size == 2 else ">u4"
            raw_arr = np.frombuffer(idx._raw, dtype=dt, count=idx._count)
            if self.index_type == 4:
                n = (idx._count // 3) * 3
                return raw_arr[:n].astype(np.int32).reshape(-1, 3)
            arr = raw_arr.astype(np.int64)
            return self._strip_to_tris_np(arr)
        if self.index_type == 4:
            n = (len(idx) // 3) * 3
            return np.asarray(idx[:n], dtype=np.int32).reshape(-1, 3)
        if self.index_type == 6:
            m = len(idx)
            if m < 3:
                return np.empty((0, 3), dtype=np.int32)
            return self._strip_to_tris_np(np.asarray(idx, dtype=np.int64))
        raise CarbinError(f"unknown index type {self.index_type}")

    @staticmethod
    def _strip_to_tris_np(arr):
        import numpy as np

        m = len(arr)
        if m < 3:
            return np.empty((0, 3), dtype=np.int32)
        is_rst = (arr == 0xFFFFFF) | (arr == 0xFFFFFFFF)
        non_rst = arr[~is_rst]
        if not len(non_rst) or int(non_rst.max()) <= 0xFFFF:
            is_rst |= arr == 0xFFFF
        valid = ~(is_rst[:-2] | is_rst[1:-1] | is_rst[2:])
        a, b, c = arr[:-2], arr[1:-1], arr[2:]
        valid &= (a != b) & (a != c) & (b != c)
        pos = np.flatnonzero(valid)
        if not len(pos):
            return np.empty((0, 3), dtype=np.int32)
        last_rst = np.maximum.accumulate(np.where(is_rst, np.arange(m, dtype=np.int64), -1))
        odd = ((pos - (last_rst[pos] + 1)) & 1) != 0
        va = a[pos].astype(np.int32)
        vb = b[pos].astype(np.int32)
        vc = c[pos].astype(np.int32)
        out = np.empty((len(pos), 3), dtype=np.int32)
        out[:, 0] = np.where(odd, vb, va)
        out[:, 1] = np.where(odd, va, vb)
        out[:, 2] = vc
        return out


@dataclass
class Section:
    name: str
    offset: tuple[float, float, float]
    target_min: tuple[float, float, float]
    target_max: tuple[float, float, float]
    lod_vertices: list[Vertex] = field(default_factory=list)
    lod0_vertices: list[Vertex] = field(default_factory=list)
    subsections: list[SubSection] = field(default_factory=list)
    version: int = 0  # 3 = FH1, 2 = FM4

    def vertices_for(self, sub: SubSection) -> list[Vertex]:
        return self.lod0_vertices if sub.lod == 0 else self.lod_vertices


class _Reader:
    def __init__(self, data: bytes, pos: int = 0):
        self.data, self.pos = data, pos

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise CarbinError(f"read past end at {self.pos:#x}")
        chunk = self.data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def skip(self, n: int) -> None:
        self.take(n)

    def u8(self) -> int:
        return self.take(1)[0]

    def u32(self) -> int:
        return struct.unpack(">I", self.take(4))[0]

    def i32(self) -> int:
        return struct.unpack(">i", self.take(4))[0]

    def floats(self, n: int) -> tuple[float, ...]:
        return struct.unpack(f">{n}f", self.take(4 * n))


def _decode_pool(raw: bytes, count: int, size: int, section: Section) -> list[Vertex]:
    """The pool's vertices, decoded with numpy over the whole pool. Every value is the
    one the per-vertex loop gave (tests/test_speed.py keeps it as the reference): the
    same IEEE double operations in the same order, sum()'s Neumaier summation for the
    normal's length, and min()/max()'s first-of-equals for the bounds (0.0 vs -0.0)."""
    if count == 0:
        return []
    if size not in VERTEX_SIZES:
        raise CarbinError(f"{section.name}: unsupported vertex size {size}")
    import numpy as np

    if len(raw) < count * size:
        raise struct.error(f"unpack_from requires a buffer of at least {count * size} bytes")
    from dsfforza import _accel

    fast = _accel.carbin_decode_pool(raw, count, size, section.target_min, section.target_max, section.offset)
    if fast is not None:
        pos_arr, nrm_arr, uv0_arr, uv1_arr, ao_arr, extra_arr, quat_arr, pos_steps = fast
        return _VertexPool(
            None,
            (pos_arr, nrm_arr, uv0_arr, uv1_arr, ao_arr),
            extra_arr=extra_arr if extra_arr.shape[1] > 0 else None,
            position_step=pos_steps,
            quaternions=quat_arr,
        )
    dt = np.dtype(
        [("xyzs", ">4i2"), ("uv", ">4u2"), ("q", ">4i2"), ("extra", f"V{size - 24}")],
        align=False,
    )
    rec = np.frombuffer(raw, dt, count=count)
    xyzs = rec["xyzs"].astype(np.float64)
    scale = xyzs[:, 3] / 32767.0
    spos = [xyzs[:, a] / 32767.0 * scale for a in range(3)]
    uv = rec["uv"].astype(np.float64) / 65535
    q = rec["q"].astype(np.float64) / 32767.0
    qx, qy, qz, qw = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    flip = qw < 0
    if flip.any():
        qx = np.where(flip, -qx, qx)
        qy = np.where(flip, -qy, qy)
        qz = np.where(flip, -qz, qz)
        qw = np.where(flip, -qw, qw)
    n0 = 1 - 2 * (qy * qy + qz * qz)
    n1 = 2 * (qx * qy + qw * qz)
    n2 = 2 * (qx * qz - qw * qy)
    length = np.sqrt(_neumaier3(n0 * n0, n1 * n1, n2 * n2))
    length = np.where(length == 0.0, 1.0, length)  # math.sqrt(...) or 1.0
    n0_u, n1_u, n2_u = n0 / length, n1 / length, n2 / length
    nrm_arr = np.column_stack((n0_u, n1_u, n2_u))
    world_arrs = []
    max_abs_scale = float(np.abs(scale).max())
    pos_steps = []
    for a in range(3):
        values = spos[a]
        lo = values[np.flatnonzero(values == values.min())[0]]  # min(): the first of equal values
        hi = values[np.flatnonzero(values == values.max())[0]]
        span = hi - lo
        t = (values - lo) / span if abs(span) > 1e-12 else np.zeros(count)
        tmin, tmax = section.target_min[a], section.target_max[a]
        world_arrs.append(tmin + t * (tmax - tmin) + section.offset[a])
        pos_steps.append(abs(tmax - tmin) / abs(span) * (max_abs_scale / 32767.0) if abs(span) > 1e-12 else 0.0)
    pos_arr = np.column_stack(world_arrs)
    uv0_arr = np.ascontiguousarray(uv[:, :2])
    uv1_arr = np.ascontiguousarray(uv[:, 2:])
    extra_len = size - 24
    extra_arr = (
        np.frombuffer(raw, dtype=np.uint8, count=count * size).reshape(count, size)[:, 24:].copy()
        if extra_len > 0
        else None
    )
    ao_arr = np.ascontiguousarray(extra_arr[:, 0]) if extra_arr is not None else None
    return _VertexPool(
        None,
        (pos_arr, nrm_arr, uv0_arr, uv1_arr, ao_arr),
        extra_arr=extra_arr,
        position_step=tuple(pos_steps),
        quaternions=rec["q"].copy(),
    )


def _neumaier3(a, b, c):
    """sum((a, b, c)) element-wise as Python (3.12+) adds floats: Neumaier's compensated
    sum, the compensation added at the end when it is non-zero and finite."""
    import numpy as np

    total, comp = a, np.zeros_like(a)
    for x in (b, c):
        t = total + x
        comp = comp + np.where(np.abs(total) >= np.abs(x), (total - t) + x, (x - t) + total)
        total = t
    return np.where((comp != 0) & np.isfinite(comp), total + comp, total)


# An empty section (no vertices, e.g. FIA_595_68's roof1) has the bounds of an empty
# box: target_min FLT_MAX, target_max -FLT_MAX on every axis.
FLT_MAX = struct.unpack(">f", b"\x7f\x7f\xff\xff")[0]
EMPTY_BOUNDS = (FLT_MAX,) * 3 + (-FLT_MAX,) * 3


def _looks_like_section(data: bytes, pos: int) -> bool:
    if pos + 40 > len(data) or struct.unpack_from(">I", data, pos)[0] not in (2, 5):
        return False
    values = struct.unpack_from(">9f", data, pos + 4)
    if not all(math.isfinite(v) and abs(v) < 100 for v in values[:3]):
        return False
    return values[3:] == EMPTY_BOUNDS or all(math.isfinite(v) and abs(v) < 100 for v in values[3:])


def _section_header_ok(data: bytes, pos: int) -> bool:
    """Stricter check: walk the section header to the name and version."""
    if not _looks_like_section(data, pos):
        return False
    try:
        p = pos + 40 + 28
        p += 4 + struct.unpack_from(">I", data, p)[0] * 16 + 4
        p += 4 + struct.unpack_from(">I", data, p)[0] * 2 + 12
        name = data[p + 1 : p + 1 + data[p]]
        version = struct.unpack_from(">I", data, p + 1 + data[p])[0]
    except (struct.error, IndexError):
        return False
    return len(name) > 0 and all(32 < c < 127 for c in name) and version in (2, 3)


def _parse_subsection(r: _Reader, version: int) -> SubSection:
    r.skip(5)
    uv = r.floats(8)
    r.skip(36)
    name_len = r.i32()
    if not 0 <= name_len < 256:
        raise CarbinError(f"bad subsection name length {name_len} at {r.pos - 4:#x}")
    name = r.take(name_len).decode("latin-1")
    lod = r.i32()
    index_type = r.u32()
    r.floats(6)
    r.floats(8)
    r.u32()  # 4 in FH1, 3 in FM4 (subsection version)
    if version >= 3:
        r.u32()  # FH1 reserved, 0
    count = r.i32()
    size = r.i32()
    if size not in (2, 4) or not 0 <= count < 10_000_000:
        raise CarbinError(f"{name}: bad index buffer {count} x {size} at {r.pos - 8:#x}")
    indices = _IndexBuffer(r.take(count * size), count, size)
    r.skip(4)
    return SubSection(name, lod, index_type, uv, indices)


def _parse_section(r: _Reader) -> Section:
    marker = r.u32()
    if marker not in (2, 5):
        raise CarbinError(f"bad section marker {marker} at {r.pos - 4:#x}")
    floats = r.floats(9)
    section = Section("", floats[0:3], floats[3:6], floats[6:9])
    r.skip(28)
    r.skip(r.u32() * 16)
    r.skip(4)
    r.skip(r.u32() * 2)
    r.skip(12)
    raw_name = r.take(r.u8())
    if not all(32 < c < 127 for c in raw_name):  # a wrong start (cf. _section_header_ok)
        raise CarbinError(f"section name {raw_name[:24]!r} is not text at {r.pos - len(raw_name):#x}")
    section.name = raw_name.decode("latin-1")
    version = section.version = r.u32()
    if version not in (2, 3):
        raise CarbinError(f"{section.name!r}: unsupported section version {version} at {r.pos - 4:#x}")
    lod_count, lod_size = r.u32(), r.u32()
    if version >= 3 and r.u32():
        r.u32()
    lod_raw = r.take(lod_count * lod_size)
    r.skip(4)
    subs = [_parse_subsection(r, version) for _ in range(r.u32())]
    r.skip(4)
    lod0_count, lod0_size = r.i32(), r.u32()
    if version >= 3 and lod0_count > 0 and r.u32():
        r.u32()
    lod0_raw = r.take(max(lod0_count, 0) * lod0_size)
    section.lod_vertices = _decode_pool(lod_raw, lod_count, lod_size, section)
    section.lod0_vertices = _decode_pool(lod0_raw, max(lod0_count, 0), lod0_size, section)
    section.subsections = subs
    _skip_tail(r, version, lod0_count)
    return section


def _skip_tail(r: _Reader, version: int, lod0_count: int) -> None:
    """Skip the section tail; ends where the next section (or EOF) begins."""
    if version >= 3:
        start = r.pos
        try:
            _skip_tail_v3(r, lod0_count)
        except (CarbinError, struct.error):
            r.pos = start
            _skip_tail_blocks(r)
    else:
        r.skip(9)
        a, b = r.u32(), r.u32()
        r.skip(a * b)
        r.skip(4)
        c, d = r.u32(), r.u32()
        r.skip(c * d)


def _skip_tail_v3(r: _Reader, lod0_count: int) -> None:
    """The FH1 tail of a main or cockpit carbin section: 13 bytes, then one
    per-vertex record block of the LOD pool (4 bytes a vertex), then the same
    for LOD0; the end is found by probing for the next section header."""
    r.skip(13)
    a, b = r.u32(), r.u32()
    r.skip(4)
    r.skip(a * b)
    r.skip(4)
    c, d = r.u32(), r.u32()
    r.skip(c * d)
    base = r.pos
    candidates = [base + extra for extra in (0, 4, 8)]
    candidates += [base + extra + lod0_count * 4 for extra in (0, 4, 8)] if lod0_count > 0 else []
    for pos in candidates:
        if _section_header_ok(r.data, pos) or pos >= len(r.data) - 32:
            r.pos = min(pos, len(r.data))
            return
    r.pos = base + 4


# Each per-vertex record block of an FH1 tail: u32 3, u32 count, u32 record size,
# u32 1, count * size bytes. Skinned pools (the wheel archives' carbins, whose LOD0
# pool has bone weights) carry 16-byte records, and their tail starts 4 bytes
# earlier than _skip_tail_v3's fixed 13, so it reads garbage counts there.
_TAIL_BLOCKS = b"\x01\x01\x00\x00\x00\x03"


def _skip_tail_blocks(r: _Reader) -> None:
    """Fallback for tails _skip_tail_v3 can't read: find the 01 01 marker in the
    first bytes, walk the record blocks, then probe for the next section header."""
    data = r.data
    at = data.find(_TAIL_BLOCKS, r.pos, r.pos + 16)
    if at < 0:
        raise CarbinError(f"section tail not recognised at {r.pos:#x}")
    pos = at + 2
    while pos + 16 <= len(data):
        if struct.unpack_from(">I", data, pos)[0] != 3:
            # a block may be followed by one more u32 before the next block
            if pos + 20 <= len(data) and struct.unpack_from(">I", data, pos + 4)[0] == 3:
                pos += 4
                continue
            break
        count, size = struct.unpack_from(">II", data, pos + 4)
        end = pos + 16 + count * size
        if (count and size not in (4, 8, 12, 16, 20, 24, 28, 32)) or end > len(data):
            raise CarbinError(f"bad tail block {count} x {size} at {pos:#x}")
        pos = end
    for candidate in range(pos, min(pos + 40, len(data)) + 1, 4):
        if _section_header_ok(data, candidate) or candidate >= len(data) - 32:
            r.pos = min(candidate, len(data))
            return
    raise CarbinError(f"no section after the tail at {pos:#x}")


def _check_type(data: bytes) -> int:
    type_id = struct.unpack_from(">I", data)[0]
    if type_id not in TYPE_IDS:
        raise CarbinError(
            f"TypeId {type_id} not supported (FH1: 5, FM4: 2, either: 1; 0 is a stripped header-only carbin)"
        )
    return type_id


def game_of(sections: list[Section]) -> str:
    """'FH1' or 'FM4', from the section version."""
    games = {SECTION_VERSIONS.get(s.version, "?") for s in sections}
    return games.pop() if len(games) == 1 else "/".join(sorted(games))


@dataclass
class ParseResult:
    sections: list[Section]
    start: int  # offset of the u32 part_count
    declared: int  # part_count
    end: int  # offset just past the last parsed section
    gauges: dict[str, HeaderGauge] = field(default_factory=dict)
    steering_wheel_position: tuple[float, float, float] | None = None
    steering_wheel_axis: tuple[float, float, float] | None = None

    @property
    def complete(self) -> bool:
        return len(self.sections) == self.declared

    @property
    def game(self) -> str:
        return game_of(self.sections)


def parse_full(data: bytes) -> ParseResult:
    """Like parse(), but also report where the sections are and whether all parsed."""
    type_id = _check_type(data)
    best: ParseResult | None = None
    if type_id == 5 and _looks_like_section(data, MAIN_BODY_START + 4):
        start = MAIN_BODY_START
    else:
        start = 0x100
    for pos in range(start, min(len(data) - 44, start + 0x4000), 4):
        count = struct.unpack_from(">I", data, pos)[0]
        if not 1 <= count <= 255 or not _looks_like_section(data, pos + 4):
            continue
        r = _Reader(data, pos + 4)
        sections = []
        try:
            for _ in range(count):
                sections.append(_parse_section(r))
        except (CarbinError, struct.error):
            pass
        ver = sections[0].version if sections else 0
        gauges = read_header_gauges(data, ver, pos) if sections else {}
        if sections and type_id in (2, 5):
            wheel_pos = read_header_wheel_position(data, ver, pos)
            wheel_axis = read_header_wheel_axis(data, ver, pos)
            if wheel_pos is None or wheel_axis is None:
                wheel_pos = wheel_axis = None
        else:
            wheel_pos = wheel_axis = None
        result = ParseResult(sections, pos, count, r.pos, gauges, wheel_pos, wheel_axis)
        if result.complete:
            return result
        if best is None or len(sections) > len(best.sections):
            best = result
    if best is None or not best.sections:
        raise CarbinError("no parsable sections found")
    return best


def parse(data: bytes) -> list[Section]:
    """All sections of a carbin (best partial result if some section fails)."""
    return parse_full(data).sections


def write_obj(sections: list[Section], path: Path, lod: int) -> int:
    count = 0
    with path.open("w") as out:
        base = 1
        for section in sections:
            for sub in section.subsections:
                if sub.lod != lod:
                    continue
                verts = section.vertices_for(sub)
                tris = sub.triangles()
                used = sorted({i for t in tris for i in t})
                remap = {v: n for n, v in enumerate(used)}
                out.write(f"o {section.name}.{sub.material}\n")
                for v in used:
                    out.write("v {:.5f} {:.5f} {:.5f}\n".format(*verts[v].position))
                for v in used:
                    x_off, x_scale, y_off, y_scale = sub.uv_transform[:4]
                    u, w = verts[v].uv0
                    out.write(f"vt {u * x_scale + x_off:.5f} {1 - (w * y_scale + y_off):.5f}\n")
                for v in used:
                    out.write("vn {:.4f} {:.4f} {:.4f}\n".format(*verts[v].normal))
                for t in tris:
                    a, b, c = (base + remap[i] for i in t)
                    out.write(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}\n")
                base += len(used)
                count += len(tris)
    return count


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("carbin", type=Path)
    parser.add_argument("--lod", type=int, default=1, help="LOD to export (0 high .. 4 low; main carbins hold 1..4)")
    parser.add_argument("--obj", type=Path)
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args(argv)

    data = args.carbin.read_bytes()
    result = parse_full(data)
    sections = result.sections
    sizes = sorted({len(v.extra) + 24 for s in sections for v in (s.lod_vertices or s.lod0_vertices)[:1]})
    print(
        f"{args.carbin.name}: {result.game} TypeId {struct.unpack_from('>I', data)[0]}, "
        f"{len(sections)}/{result.declared} sections from {result.start:#x}, "
        f"{len(data) - result.end} trailing bytes, vertex size {sizes}"
    )
    if args.summary:
        for s in sections:
            lods = sorted({sub.lod for sub in s.subsections})
            mats = sorted({sub.material for sub in s.subsections})
            print(
                f"  {s.name:24} lodV {len(s.lod_vertices):6} lod0V {len(s.lod0_vertices):6} "
                f"subs {len(s.subsections):3} lods {lods} mats {mats}"
            )
    if args.obj:
        print(f"wrote {write_obj(sections, args.obj, args.lod)} triangles to {args.obj}")


if __name__ == "__main__":
    sys.exit(main())
