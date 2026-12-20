"""Read the 64-bit little-endian Granny 7 layout of stock car_*_lod05.gr2.

Offsets below are from these files' embedded type definitions. The stock
files use sections 0 (data) and 6 (types). See research/forza-animation.md.
"""

import math
import struct
import zlib
from dataclasses import dataclass

import numpy as np

from dsfforza.formats import oodle1


def _section(blob, index):
    codec, pos, n, size, _, stop16, stop8, reloc, num = struct.unpack_from("<9I", blob, 104 + 44 * index)
    if codec != 2 or pos + n > len(blob) or reloc + num * 12 > len(blob):
        raise ValueError("invalid GR2 section")
    data = oodle1.decompress(blob[pos : pos + n], stop16, stop8, size)
    links = {}
    for src, target, dest in struct.iter_unpack("<III", blob[reloc : reloc + 12 * num]):
        if src + 8 > size or target not in (0, 6) or src in links:
            raise ValueError("bad GR2 relocation")
        links[src] = (target, dest)
    return data, links


class _Data:
    def __init__(self, blob: bytes):
        if len(blob) < 456 or blob[:16] != bytes.fromhex("e59b495e6f631f141e13eba990beedc4"):
            raise ValueError("expected LE64 GR2")
        version, length, crc, table, count, _, _, section, offset, tag = struct.unpack_from("<10I", blob, 32)
        if (version, table, count, section, offset, tag) != (7, 72, 8, 0, 0, 0x80000033):
            raise ValueError("unsupported GR2 layout")
        if length != len(blob) or zlib.crc32(blob[104:]) != crc:
            raise ValueError("bad GR2 length or CRC")
        self.data, self.links = _section(blob, 0)

    def ptr(self, field):
        target, dest = self.links.get(field, (None, None))
        if target != 0 or dest >= len(self.data):
            raise ValueError(f"bad GR2 pointer at {field:#x}")
        return dest

    def mesh_path(self, mesh, types):
        """Mesh.ExtendedData.FullPath follows variable 3ds Max properties."""
        schema, links = types
        section, pos = self.links.get(mesh + 60, (None, None))
        if section != 6:
            raise ValueError("missing mesh extended type")
        value = self.ptr(mesh + 68)
        # GR2 member types before FullPath: reference, array, string, f32, i32.
        widths = {2: 8, 3: 12, 8: 8, 10: 4, 19: 4}
        while pos + 44 <= len(schema):
            kind, width = struct.unpack_from("<I16xI", schema, pos)
            target, offset = links.get(pos + 4, (None, None))
            if target != 0 or kind not in widths:
                break
            if kind == 8 and self.data.startswith(b"FullPath\0", offset):
                return self.name(value)
            value += widths[kind] * (width or 1)
            pos += 44
        raise ValueError("missing GR2 mesh FullPath")

    def name(self, field):
        start = self.ptr(field)
        return self.data[start : self.data.index(0, start)].decode("ascii")

    def read(self, pos, fmt="I"):
        return struct.unpack_from("<" + fmt, self.data, pos)

    def array(self, field, stride):
        (count,) = self.read(field)
        if not count:
            return range(0)
        base = self.ptr(field + 4)
        end = base + stride * count
        if end > len(self.data):
            raise ValueError("GR2 array outside data")
        return range(base, end, stride)

    def refs(self, field):
        return [self.ptr(i) for i in self.array(field, 8)]

    def numbers(self, field, dtype):
        values = self.array(field, np.dtype(dtype).itemsize)
        return np.frombuffer(self.data, dtype, len(values), values.start).astype(float)

    def basis(self):
        # ArtToolInfo.UnitsPerMeter, Origin, RightVector, UpVector, BackVector
        units, *frame = self.read(self.ptr(0) + 20, "13f")
        if units <= 0:
            raise ValueError("invalid GR2 units")
        matrix = np.eye(4)
        matrix[:3, :3] = np.reshape(frame[3:], (3, 3)) / units
        matrix[:3, 3] = -matrix[:3, :3] @ frame[:3]
        return matrix


def transform(position, orientation, scale) -> np.ndarray:
    """Local-to-parent homogeneous transform acting on column vectors."""
    q = np.asarray(orientation, dtype=float)
    x, y, z, w = q / np.linalg.norm(q)
    rotation = np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )
    matrix = np.eye(4)
    matrix[:3, :3] = rotation @ np.reshape(scale, (3, 3)).T
    matrix[:3, 3] = position
    return matrix


@dataclass
class Bone:
    name: str
    parent: int
    local: np.ndarray
    inverse_world: np.ndarray


@dataclass
class Model:
    name: str
    bones: list[Bone]
    meshes: dict[str, str]  # mesh name -> authored FullPath
    basis: np.ndarray

    def world(self, tracks=None, time=0.0) -> dict[str, np.ndarray]:
        """Absolute matrices in art units. No tracks means skeleton bind pose."""
        result = []
        for bone in self.bones:
            local = bone.local if tracks is None else tracks[bone.name].matrix(time)
            result.append(local if bone.parent == -1 else result[bone.parent] @ local)
        return {b.name: m for b, m in zip(self.bones, result, strict=True)}

    def deltas(self, tracks, time: float) -> dict[str, np.ndarray]:
        """Mesh deformation from bind to time, in carbin metres."""
        world = self.world(tracks, time)
        inverse = np.linalg.inv(self.basis)
        return {
            b.name: self.basis @ world[b.name] @ b.inverse_world @ inverse for b in self.bones if b.name in self.meshes
        }


def _bone(data, pos, index):
    parent, flags = data.read(pos + 8, "iI")
    if not -1 <= parent < index or flags & ~7:
        raise ValueError("invalid GR2 parent or transform")
    # InverseWorldTransform includes even the small rotations with flag 2 clear
    # (LEX_LFA_10 suspension). The transform always stores all three fields.
    translation = data.read(pos + 16, "3f")
    rotation = data.read(pos + 28, "4f")
    scale = data.read(pos + 44, "9f")
    inverse = np.reshape(data.read(pos + 80, "16f"), (4, 4)).T
    return Bone(data.name(pos), parent, transform(translation, rotation, scale), inverse)


def read_models(blob: bytes) -> dict[str, Model]:
    data = _Data(blob)
    types = _section(blob, 6)
    models = {}
    for pos in data.refs(96):  # FileInfo.Models
        skeleton = data.ptr(pos + 8)
        name = data.name(skeleton)
        if name in models or data.name(pos) != name or data.read(pos + 16) != (0,):
            raise ValueError("expected unique GR2 model with identity placement")
        bones = [_bone(data, b, i) for i, b in enumerate(data.array(skeleton + 8, 164))]
        refs = data.refs(pos + 84)  # Model.MeshBindings[].Mesh
        meshes = {data.name(m): data.mesh_path(m, types) for m in refs}
        paths = {}
        for bone in bones:
            prefix = "" if bone.parent == -1 else paths[bones[bone.parent].name] + "|"
            paths[bone.name] = prefix + bone.name
        if len(paths) != len(bones) or len(meshes) != len(refs) or any(data.read(m + 48) != (0,) for m in refs):
            raise ValueError("expected rigid GR2 meshes with names in this skeleton")
        if not meshes.items() <= paths.items():
            raise ValueError(f"mesh FullPath disagrees with skeleton {name}")
        models[name] = Model(name, bones, meshes, data.basis())
    if not models:
        raise ValueError("missing GR2 models")
    return models


@dataclass
class Curve:
    format: int
    knots: np.ndarray
    controls: np.ndarray

    def sample(self, time: float) -> np.ndarray:
        """Constant or quadratic B-spline. The first and last controls extend past the curve."""
        if len(self.controls) == 1 or time <= self.knots[0]:
            return self.controls[0]
        if time >= self.knots[-1]:
            return self.controls[-1]
        # De Boor on [k[i-1],k[i]). Pad control and knot at either end.
        i = int(np.searchsorted(self.knots, time, side="right"))
        left, right = self.knots[i - 1 : i + 1]
        prev = self.knots[max(0, i - 2)]
        following = self.knots[min(len(self.knots) - 1, i + 1)]
        a, b, c = self.controls[[max(0, i - 2), i - 1, i]]
        u = (time - left) / (right - left)
        first = a + (b - a) * ((time - prev) / (right - prev))
        second = b + (c - b) * ((time - left) / (following - left))
        return first + (second - first) * u


def _quaternions(values, selectors, bits):
    # D4n scale/offset codebook, in units of 1/sqrt(128), per gr2.cpp
    # (nwn2mdk). High bits store sign of omitted component and its index.
    table = np.array([(16, -8), (8, -4), (4, -6), (4, -2), (4, 2), (2, -2), (2, -1), (2, 0)]) / math.sqrt(128)
    codes = np.array([(selectors >> (4 * i)) & 15 for i in range(4)])
    scales, offsets = (table[codes % 8] * np.where(codes[:, None] < 8, 1, -1)).T
    top = 1 << (bits - 1)
    packed = values.astype(int).reshape(-1, 3)
    omitted = (packed[:, 1] // top) * 2 + packed[:, 2] // top
    columns = (omitted[:, None] + [1, 2, 3]) % 4
    rows = np.arange(len(packed))
    q = np.zeros((len(packed), 4))
    q[rows[:, None], columns] = (packed % top) / (top - 1) * scales[columns] + offsets[columns]
    q[rows, omitted] = np.sqrt(1 - (q * q).sum(axis=1)) * np.where(packed[:, 0] < top, 1, -1)
    return q


def _packed(data, pos, fmt, field):
    if fmt in (8, 9):  # D4nK16uC15u / D4nK8uC7u
        (scale,) = data.read(pos + 4, "f")
        values = data.numbers(pos + 8, "<u2" if fmt == 8 else "u1")
        n = len(values) // 4
        controls = _quaternions(values[n:], field, 16 if fmt == 8 else 8)
    elif fmt in (11, 17, 18):  # D3K8uC8u or D3I1 (one scalar for all three channels)
        (scale,) = struct.unpack("<f", struct.pack("<I", field << 16))
        values = data.numbers(pos + 28, "<u2" if fmt == 17 else "u1")
        width = 3 if fmt == 11 else 1
        n = len(values) // (width + 1)
        controls = values[n:].reshape(-1, width) * data.read(pos + 4, "3f") + data.read(pos + 16, "3f")
    else:
        raise ValueError(f"unsupported packed GR2 curve {fmt}")
    if not scale > 0:
        raise ValueError("invalid GR2 knot scale")
    return values[:n] / scale, controls


def _curve(data, pos, dim):
    fmt, degree, field = data.read(pos, "BBH")
    if fmt in (2, 3, 4, 5):
        knots = np.zeros(1)
        if fmt == 2:
            if field != dim:
                raise ValueError("wrong identity dimension")
            controls = np.array([{3: [0, 0, 0], 4: [0, 0, 0, 1], 9: np.eye(3).ravel()}[dim]])
        elif fmt == 3:
            controls = data.numbers(pos + 4, "<f4")[None, :]
        else:
            controls = np.array([data.read(pos + 4, f"{fmt - 1}f")])
    elif fmt == 1:
        knots = data.numbers(pos + 4, "<f4")
        controls = data.numbers(pos + 16, "<f4").reshape(-1, dim)
    else:
        knots, controls = _packed(data, pos, fmt, field)
    if (degree, len(knots)) != (0, 1) and (degree != 2 or len(knots) < 3):
        raise ValueError("unsupported GR2 spline degree or knot count")
    if controls.shape != (len(knots), dim) or not np.isfinite(controls).all() or not np.all(np.diff(knots) >= 0):
        raise ValueError("invalid GR2 controls or knots")
    return Curve(fmt, knots, controls)


@dataclass
class Track:
    orientation: Curve
    position: Curve
    scale: Curve

    def matrix(self, time: float) -> np.ndarray:
        return transform(self.position.sample(time), self.orientation.sample(time), self.scale.sample(time))


@dataclass
class Animation:
    duration: float
    step: float
    groups: dict[str, dict[str, Track]]
    basis: np.ndarray


def read_animation(blob: bytes) -> Animation:
    data = _Data(blob)
    (animation,) = data.refs(120)  # FileInfo.Animations
    duration, step = data.read(animation + 8, "ff")
    groups = {}
    for pos in data.refs(animation + 20):
        name = data.name(pos)
        if name in groups or data.read(pos + 56) != (0,):
            raise ValueError("expected unique GR2 track group with identity placement")
        tracks = {}
        for b in data.array(pos + 20, 60):
            bone = data.name(b)
            if bone in tracks or data.read(b + 8) != (0,):
                raise ValueError("duplicate GR2 track or unknown flags")
            tracks[bone] = Track(
                *(_curve(data, data.ptr(b + offset), dim) for offset, dim in ((20, 4), (36, 3), (52, 9)))
            )
        groups[name] = tracks
    return Animation(duration, step, groups, data.basis())
