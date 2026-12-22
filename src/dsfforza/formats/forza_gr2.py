"""Read the 64-bit little-endian Granny 7 layout of stock car_*_lod05.gr2.

Offsets below are from these files' embedded type definitions. The stock
files use sections 0 (data) and 6 (types). See research/forza-animation.md.
"""

import bisect
import math
import struct
import zlib
from dataclasses import dataclass, field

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
    ox = float(orientation[0])
    oy = float(orientation[1])
    oz = float(orientation[2])
    ow = float(orientation[3])
    n_ori = math.sqrt((ox * ox + oy * oy) + (oz * oz + ow * ow))
    x, y, z, w = ox / n_ori, oy / n_ori, oz / n_ori, ow / n_ori
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    xw, yw, zw = x * w, y * w, z * w
    r00, r01, r02 = 1.0 - 2.0 * (yy + zz), 2.0 * (xy - zw), 2.0 * (xz + yw)
    r10, r11, r12 = 2.0 * (xy + zw), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - xw)
    r20, r21, r22 = 2.0 * (xz - yw), 2.0 * (yz + xw), 1.0 - 2.0 * (xx + yy)
    sc = scale.ravel() if isinstance(scale, np.ndarray) else scale
    s0, s1, s2, s3, s4, s5, s6, s7, s8 = (
        float(sc[0]),
        float(sc[1]),
        float(sc[2]),
        float(sc[3]),
        float(sc[4]),
        float(sc[5]),
        float(sc[6]),
        float(sc[7]),
        float(sc[8]),
    )
    matrix = np.empty((4, 4), dtype=np.float64)
    # Multiply rotation by the transpose of the 3x3 scale matrix.
    matrix[0, 0] = r00 * s0 + r01 * s1 + r02 * s2
    matrix[0, 1] = r00 * s3 + r01 * s4 + r02 * s5
    matrix[0, 2] = r00 * s6 + r01 * s7 + r02 * s8
    matrix[0, 3] = float(position[0])
    matrix[1, 0] = r10 * s0 + r11 * s1 + r12 * s2
    matrix[1, 1] = r10 * s3 + r11 * s4 + r12 * s5
    matrix[1, 2] = r10 * s6 + r11 * s7 + r12 * s8
    matrix[1, 3] = float(position[1])
    matrix[2, 0] = r20 * s0 + r21 * s1 + r22 * s2
    matrix[2, 1] = r20 * s3 + r21 * s4 + r22 * s5
    matrix[2, 2] = r20 * s6 + r21 * s7 + r22 * s8
    matrix[2, 3] = float(position[2])
    matrix[3, 0] = 0.0
    matrix[3, 1] = 0.0
    matrix[3, 2] = 0.0
    matrix[3, 3] = 1.0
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
    _basis_inv: np.ndarray | None = field(default=None, init=False, repr=False, compare=False)
    _mesh_bones: list[tuple[str, int, np.ndarray]] | None = field(default=None, init=False, repr=False, compare=False)
    _rig_cache: tuple[dict, tuple] | None = field(default=None, init=False, repr=False, compare=False)

    def _world_list(self, tracks=None, time=0.0) -> list[np.ndarray]:
        result: list[np.ndarray] = []
        if tracks is None:
            for bone in self.bones:
                local = bone.local
                result.append(local if bone.parent == -1 else result[bone.parent] @ local)
        else:
            for bone in self.bones:
                local = tracks[bone.name].matrix(time)
                result.append(local if bone.parent == -1 else result[bone.parent] @ local)
        return result

    def world(self, tracks=None, time=0.0) -> dict[str, np.ndarray]:
        """Absolute matrices in art units. No tracks means skeleton bind pose."""
        result = self._world_list(tracks, time)
        return {b.name: m for b, m in zip(self.bones, result, strict=True)}

    def _pack_rig(self, tracks) -> tuple:
        mesh_bones = self._mesh_bones
        if mesh_bones is None:
            inv = np.linalg.inv(self.basis)
            self._basis_inv = inv
            mesh_bones = [(b.name, idx, b.inverse_world) for idx, b in enumerate(self.bones) if b.name in self.meshes]
            self._mesh_bones = mesh_bones
        inv = self._basis_inv
        assert inv is not None
        n_bones = len(self.bones)
        parents = np.array([b.parent for b in self.bones], dtype=np.int32)
        is_const = np.zeros(n_bones, dtype=np.uint8)
        const_mats = np.zeros((n_bones, 4, 4), dtype=np.float64)
        knot_offs = np.zeros(n_bones * 3 + 1, dtype=np.int32)
        ctrl_offs = np.zeros(n_bones * 3 + 1, dtype=np.int32)
        knots_parts: list[np.ndarray] = []
        ctrl_parts: list[np.ndarray] = []
        k_pos = 0
        c_pos = 0
        for b_idx, bone in enumerate(self.bones):
            tr = tracks[bone.name]
            const = len(tr.orientation.controls) == 1 and len(tr.position.controls) == 1 and len(tr.scale.controls) == 1
            if const:
                is_const[b_idx] = 1
                const_mats[b_idx] = tr.matrix(0.0)
                for s in range(3):
                    knot_offs[b_idx * 3 + s + 1] = k_pos
                    ctrl_offs[b_idx * 3 + s + 1] = c_pos
            else:
                for s, curve in enumerate((tr.position, tr.orientation, tr.scale)):
                    kn = np.ascontiguousarray(curve.knots, dtype=np.float64).ravel()
                    ct = np.ascontiguousarray(curve.controls, dtype=np.float64).ravel()
                    knots_parts.append(kn)
                    ctrl_parts.append(ct)
                    k_pos += len(kn)
                    c_pos += len(ct)
                    knot_offs[b_idx * 3 + s + 1] = k_pos
                    ctrl_offs[b_idx * 3 + s + 1] = c_pos
        knots = np.concatenate(knots_parts) if knots_parts else np.empty(0, dtype=np.float64)
        controls = np.concatenate(ctrl_parts) if ctrl_parts else np.empty(0, dtype=np.float64)
        basis_c = np.ascontiguousarray(self.basis, dtype=np.float64)
        basis_inv_c = np.ascontiguousarray(inv, dtype=np.float64)
        mesh_names = [name for name, _, _ in mesh_bones]
        mesh_bone_idx = np.array([idx for _, idx, _ in mesh_bones], dtype=np.int32)
        inverse_world = (
            np.ascontiguousarray(np.stack([m for _, _, m in mesh_bones], axis=0), dtype=np.float64)
            if mesh_bones
            else np.empty((0, 4, 4), dtype=np.float64)
        )
        return (
            mesh_names,
            parents,
            is_const,
            const_mats,
            knot_offs,
            ctrl_offs,
            knots,
            controls,
            basis_c,
            basis_inv_c,
            mesh_bone_idx,
            inverse_world,
        )

    def deltas(self, tracks, time: float) -> dict[str, np.ndarray]:
        """Mesh deformation from bind to time, in carbin metres."""
        from dsfforza import _accel

        if _accel.load() is not None:
            cached = self._rig_cache
            if cached is not None and cached[0] is tracks:
                rig, bound = cached[1], cached[2]
            else:
                rig = self._pack_rig(tracks)
                bound = _accel.gr2_bind_rig(*rig[1:])
                self._rig_cache = (tracks, rig, bound)
            if bound is not None:
                out = _accel.gr2_deltas_bound(bound, time)
                if out is None:
                    bound = _accel.gr2_bind_rig(*rig[1:])
                    self._rig_cache = (tracks, rig, bound)
                    if bound is not None:
                        out = _accel.gr2_deltas_bound(bound, time)
            else:
                out = _accel.gr2_deltas(*rig[1:], time)
            if out is not None:
                return {name: out[i] for i, name in enumerate(rig[0])}

        world = self._world_list(tracks, time)
        basis = self.basis
        mesh_bones = self._mesh_bones
        if mesh_bones is None:
            inv = np.linalg.inv(basis)
            self._basis_inv = inv
            mesh_bones = [(b.name, idx, b.inverse_world) for idx, b in enumerate(self.bones) if b.name in self.meshes]
            self._mesh_bones = mesh_bones
        inv = self._basis_inv
        assert inv is not None
        return {name: basis @ world[idx] @ iw @ inv for name, idx, iw in mesh_bones}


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
    _knots_list: list[float] | None = field(default=None, init=False, repr=False, compare=False)
    _controls_list: list[list[float]] | None = field(default=None, init=False, repr=False, compare=False)

    def _sample_fast(self, time: float) -> list[float]:
        cl = self._controls_list
        if cl is None:
            self._knots_list = self.knots.tolist()
            cl = self._controls_list = self.controls.tolist()
        if len(cl) == 1:
            return cl[0]
        kl = self._knots_list
        assert kl is not None
        if time <= kl[0]:
            return cl[0]
        if time >= kl[-1]:
            return cl[-1]
        i = bisect.bisect_right(kl, time)
        left = kl[i - 1]
        right = kl[i]
        prev = kl[i - 2] if i >= 2 else kl[0]
        following = kl[i + 1] if i + 1 < len(kl) else kl[-1]
        a = cl[i - 2] if i >= 2 else cl[0]
        b = cl[i - 1]
        c = cl[i]
        u = (time - left) / (right - left)
        w1 = (time - prev) / (right - prev)
        w2 = (time - left) / (following - left)
        out = []
        for ai, bi, ci in zip(a, b, c):
            f1 = ai + (bi - ai) * w1
            f2 = bi + (ci - bi) * w2
            out.append(f1 + (f2 - f1) * u)
        return out

    def sample(self, time: float) -> np.ndarray:
        """Constant or quadratic B-spline. The first and last controls extend past the curve."""
        if len(self.controls) == 1 or time <= self.knots[0]:
            return self.controls[0]
        if time >= self.knots[-1]:
            return self.controls[-1]
        return np.asarray(self._sample_fast(time), dtype=np.float64)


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
    _const_matrix: np.ndarray | None = field(default=None, init=False, repr=False, compare=False)
    _is_const: bool | None = field(default=None, init=False, repr=False, compare=False)

    def matrix(self, time: float) -> np.ndarray:
        is_const = self._is_const
        if is_const is None:
            is_const = (
                len(self.orientation.controls) == 1
                and len(self.position.controls) == 1
                and len(self.scale.controls) == 1
            )
            self._is_const = is_const
            if is_const:
                self._const_matrix = transform(
                    self.position._sample_fast(0.0),
                    self.orientation._sample_fast(0.0),
                    self.scale._sample_fast(0.0),
                )
        if is_const:
            assert self._const_matrix is not None
            return self._const_matrix
        return transform(
            self.position._sample_fast(time),
            self.orientation._sample_fast(time),
            self.scale._sample_fast(time),
        )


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
