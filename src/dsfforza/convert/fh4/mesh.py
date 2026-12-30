"""Decode mesh geometry and map texture coordinates to the atlas."""

from __future__ import annotations

import math
from pathlib import PureWindowsPath

import numpy as np

from dsfforza.convert import fh4_emblems
from dsfforza.formats import carbin

from .clips import pivot
from .materials import LENS_TILING, OPACITY, SIZE, WINDSCREEN_LIVERY, lens_key, masked_lens, part_type, section_name
from .selection import HEATER_TILING, banner_colour, cutout_heater, heater_mask, opaque_banner

# ForzaTech d126767b, carbin_importer.py: Modelbin.process_mesh and BinaryStream.read_*.
# Every layout element advances its own input slot, including unused tangents.
_ELEMENT_BYTES = {6: 12, 10: 8, 13: 8, 24: 4, 28: 4, 35: 4, 37: 4}
_ATTRIBUTES = {
    "POSITION0": {13: ("<i2", 4), 6: ("<f4", 3)},
    "NORMAL0": {37: ("<i2", 2), 10: ("<f2", 3)},
    "COLOR0": {28: ("u1", 4)},
    **{f"TEXCOORD{i}": {35: ("<u2", 2)} for i in range(5)},
}


def _elements(model, mesh, start, count):
    offsets = [0] * mesh.vertex_buffer_indices_length
    fields = {}
    for name, desc in model.vertex_layouts[mesh.vertex_layout_id].elements.items():
        slot = desc.input_slot
        binding = mesh.vertex_buffer_indices[slot]
        buf = model.vertex_buffers[binding.id]
        offset = binding.offset + (start + mesh.base_vertex_location) * buf.stride + offsets[slot]
        offsets[slot] += _ELEMENT_BYTES[desc.format]
        if name in _ATTRIBUTES:
            dtype, size = _ATTRIBUTES[name][desc.format]
            fields[name] = np.ndarray(
                (count, size), dtype, buf.stream, offset, (buf.stride, np.dtype(dtype).itemsize)
            ).astype(float)
    return fields


def _transform(values, matrix, *, point):
    # Keep the reader's sequential binary64 additions (including the initial +0).
    # A matrix product can fuse multiply-adds or reassociate the two transforms.
    result = np.zeros_like(values)
    for k in range(3):
        result += values[:, k, None] * matrix[k, :3]
    if point:
        result += matrix[3, :3]
    return result


def _normalize(nrm):
    x, y, z = nrm.T
    with np.errstate(invalid="raise", divide="raise"):
        nrm /= np.sqrt(x * x + y * y + z * z)[:, None]


def _morph(model, mesh, start, xyz, nrm):
    buf = model.morph_data_buffers[mesh.morph_data_buffer_id]
    first = (start + mesh.base_vertex_location) * buf.stride
    end = first + len(xyz) * buf.stride
    if buf.format != 10 or not 0 <= first < end <= len(buf.stream) or not model.scale_x:
        raise ValueError(mesh.name)
    # Modelbin.process_mesh uses stride only for the slice. It never seeks by
    # morph_data.advance: each vertex consumes count position then count normal half4s.
    count = mesh.morph_weights_count
    records = np.ndarray((len(xyz), 2, count, 4), "<f2", memoryview(buf.stream)[first:end]).astype(float)
    weights = np.asarray(model.weights, dtype=float)
    ids = records[..., 3]
    if not ((ids >= 0) & (ids < len(weights))).all():
        raise ValueError(mesh.name)
    # Vectorize across vertices only. Keep each binary64 multiply and addition
    # separate and in stream order, including the initial unweighted value.
    factors = weights[ids.astype(np.intp)]
    for channel, values in enumerate((xyz, nrm)):
        for i in range(count):
            values += records[:, channel, i, :3] * factors[:, channel, i, None]
    _normalize(nrm)
    xyz[:, 0] *= model.scale_x
    nrm[:, 0] /= model.scale_x


def _geometry(fields, mesh, model, start, local, bone, shift):
    xyz, nrm = fields["POSITION0"], fields["NORMAL0"]
    if xyz.shape[1] == 4:
        xyz /= 32767
        if nrm.shape[1] == 2:
            nrm = np.column_stack((xyz[:, 3], nrm / 32767))
        xyz = xyz[:, :3] * mesh.scale[:3] + mesh.translate[:3]
    if mesh.morph_weights_count > 0 and model.weights:
        _morph(model, mesh, start, xyz, nrm)
    for matrix in (local, bone):
        xyz = _transform(xyz, matrix, point=True)
        nrm = _transform(nrm, matrix, point=False)
    _normalize(nrm)
    # Reader (-x,-z,y) then DSF (-X,Z,Y), research/fh4-native.md, Geometry.
    xyz[:, 2] *= -1
    nrm[:, 2] *= -1
    xyz[:, 0] += shift
    return xyz, nrm


def _channels(fields, mesh):
    uvs = []
    for i in range(5):
        uv = fields.get(f"TEXCOORD{i}")
        if uv is not None:
            (u0, du), (v0, dv) = mesh.uv_transforms[i]
            uv /= 65535
            uv[:, 0] = uv[:, 0] * du + u0
            uv[:, 1] = 1 - (uv[:, 1] * dv + v0)
        uvs.append(uv)
    colors = fields.get("COLOR0")
    if colors is not None:
        colors /= 255
    return uvs, colors


def _decode_buffers(model, mesh, shift, local, bone):
    buf = model.index_buffer
    raw = np.frombuffer(
        buf.stream, {2: "<u2", 4: "<u4"}[buf.stride], mesh.index_count, mesh.start_index_location * buf.stride
    )
    start, end = int(raw.min()), int(raw.max()) + 1
    if end > next(iter(model.vertex_buffers.values())).length:
        raise ValueError(mesh.name)
    indices = raw.reshape(-1, 3)[:, [0, 2, 1]].astype(np.int64).ravel()
    indices -= start
    fields = _elements(model, mesh, start, end - start)
    xyz, nrm = _geometry(fields, mesh, model, start, local, bone, shift)
    if not np.isfinite(xyz).all() or not np.isfinite(nrm).all():
        raise ValueError(mesh.name)
    uvs, colors = _channels(fields, mesh)
    for array in (xyz, nrm, indices, *uvs, colors):
        if array is not None:
            array.setflags(write=False)
    return (xyz, nrm, start, indices), uvs, colors


def _channel(values, start, length, width, default):
    # Callers slice model.uvs with absolute vertex IDs. Keep only the active
    # range in the cache and expose the reader's defaults outside that range.
    if values is None:
        return np.broadcast_to(default, (length, width))
    if start == 0 and len(values) == length:
        return values
    result = np.full((length, width), default)
    result[start : start + len(values)] = values
    result.setflags(write=False)
    return result


def decode(model, mesh, shift=0):
    # scene.reader creates a fresh Modelbin class for each namespace.
    if type(model).__name__ != "Modelbin" or not hasattr(mesh, "morph_weights_count"):
        return _reference_decode(model, mesh, shift)
    try:
        local = np.asarray(model.transform, dtype=float)
        bone = np.asarray(model.skeleton.bones[mesh.bone_index].transform, dtype=float)
        # Mesh metadata and buffers are fixed after deserialization. Poses and
        # wheel/tyre weights and width can change between draws.
        weights = np.asarray(model.weights or (), dtype=float).tobytes()
        key = mesh, shift, local.tobytes(), bone.tobytes(), weights, float(model.scale_x)
        length = next(iter(model.vertex_buffers.values())).length
        cache = vars(model).setdefault("_dsff_decoded", {})
        if key not in cache:
            cache[key] = _decode_buffers(model, mesh, shift, local, bone)
        result, uvs, colors = cache[key]
        start = result[2]
        model.uvs = [_channel(uv, start, length, 2, 0.0) for uv in uvs]
        model.colors = _channel(colors, start, length, 4, 1.0)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, StopIteration, FloatingPointError):
        return _reference_decode(model, mesh, shift)
    return result


def _reference_decode(model, mesh, shift):
    _, faces, points, normals, start, _ = model.process_mesh(mesh)
    if np.shape(points) != (len(points), 3) or np.shape(normals) != np.shape(points) or not len(points):
        raise ValueError(f"Invalid positions or normals in {mesh.name}")
    if np.shape(faces) != (len(faces), 3) or not len(faces):
        raise ValueError(f"Invalid triangles in {mesh.name}")
    xyz = np.asarray(points, dtype=float)[:, [0, 2, 1]] * (-1, 1, 1)
    nrm = np.asarray(normals)[:, [0, 2, 1]] * (-1, 1, 1)
    xyz[:, 0] += shift
    indices = np.asarray(faces, dtype=np.int64)
    if not np.isfinite(xyz).all() or not np.isfinite(nrm).all() or indices.min() < 0 or indices.max() >= len(points):
        raise ValueError(mesh.name)
    return xyz, nrm, start, indices.ravel()


def tiled_uv(xyz, normals, indices, uv):
    """Cut each face at whole repeats before putting its UVs in a single atlas cell."""
    from dsfforza.convert.forza2dsf.calipers import _split_poly

    if np.all((uv >= 0) & (uv <= 1)):
        return xyz, normals, indices, uv
    points, directions, faces, coords = [], [], [], []
    for tri in indices.reshape(-1, 3):
        src = uv[tri]
        polys = [list(zip(np.eye(3), src, strict=True))]
        for axis, values in enumerate(src.T):
            for line in range(math.floor(values.min()) + 1, math.ceil(values.max())):
                polys = [piece for poly in polys for piece in _split_poly(poly, axis, line)]
        for poly in polys:
            weights, samples = map(np.asarray, zip(*poly, strict=True))
            base = len(points)
            points.extend(weights @ xyz[tri])
            directions.extend(weights @ normals[tri])
            coords.extend(samples - np.floor(samples.min(axis=0)))
            for j in range(1, len(poly) - 1):
                faces.extend((base, base + j, base + j + 1))
    directions = np.asarray(directions)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    return np.asarray(points), directions, np.asarray(faces), np.asarray(coords)


def heater_bands(mask):
    """Group identical rows into V bands, each with its opaque U intervals."""
    if mask.ndim != 2 or not np.isin(mask, (0, 255)).all():
        raise ValueError("Unsupported heater opacity mask")
    changes = np.flatnonzero(np.any(mask[1:] != mask[:-1], axis=1)) + 1
    for start, end in zip(np.r_[0, changes], np.r_[changes, len(mask)], strict=True):
        row = mask[start] == 255
        if row.any():
            runs = None
            if not row.all():
                edges = np.flatnonzero(np.diff(np.r_[False, row, False]))
                runs = [(a, b, None) for a, b in edges.reshape(-1, 2) / len(row)]
            yield start / len(mask), end / len(mask), runs


def heater_strips(poly, axis, bands):
    """Intersect with each repeated half-open interval, including constant UVs."""
    from dsfforza.convert.forza2dsf.calipers import _split_poly

    values = [uv[axis] for _, uv in poly]
    low, high = min(values), max(values)
    for offset in range(math.floor(low), math.floor(high) + 1):
        for start, end, runs in bands:
            start, end = start + offset, end + offset
            if (high <= start and low < start) or low >= end:
                continue
            piece = _split_poly(poly, axis, start)[-1] if low < start else poly
            if high > end:
                piece = _split_poly(piece, axis, end)[0]
            if runs is None:
                yield piece
            else:
                yield from heater_strips(piece, 0, runs)


def heater_lines(xyz, normals, indices, uv, mask):
    """Clip a tiled binary mask into geometry, preserving the source triangle winding."""
    bands = list(heater_bands(mask))
    points = []
    directions = []
    faces = []
    basis = np.eye(3)
    for tri in indices.reshape(-1, 3):
        triangle = list(zip(basis, uv[tri], strict=True))
        for poly in heater_strips(triangle, 1, bands):
            weights = np.array([b for b, _ in poly])
            base = len(points)
            points.extend(weights @ xyz[tri])
            directions.extend(weights @ normals[tri])
            for j in range(1, len(poly) - 1):
                faces.extend((base, base + j, base + j + 1))
    if not faces:
        return xyz[:0], normals[:0], indices[:0]
    directions = np.asarray(directions)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    return np.asarray(points), directions, np.asarray(faces)


def indicator_faces(xyz, indices):
    """Merged markerL|markerR submeshes share one material. Split at the centre plane."""
    triangles = indices.reshape(-1, 3)
    x = xyz[triangles, 0]
    if ((x.min(axis=1) < 0) & (x.max(axis=1) > 0)).any():
        raise ValueError("Indicator triangle crosses vehicle centre")
    left = x.mean(axis=1) < 0
    for mask, side in ((left, "left"), (~left, "right")):
        if mask.any():
            used, local = np.unique(triangles[mask].ravel(), return_inverse=True)
            yield "indicator_" + side, used, local


_LID_BONE_PREFIX = {"hooda": "bonehood", "trunk": "bonetrunk"}
_STEERING_MODEL_STEMS = frozenset({"steeringwheel", "steeringwheelcustom", "steeringcolumn"})


def _steering_wheel_draw(kind, part, model, mesh, attachment_path) -> bool:
    """True for rigid steering-assembly draws bound to boneSteeringWheelSpindle.

    Forza binds every rotating steering-wheel sub-mesh (rim, spokes, hub
    badges, custom trim, wheel-mounted paddles, wheel-hub displays, and
    pipe-joined merges such as paddleShifterL|steeringWheel or
    nav|steeringWheel) rigidly to boneSteeringWheelSpindle. Requiring a
    steering-assembly .modelbin stem (or a pipe-joined steeringWheel/steering
    token) keeps KOE_Jesko_20's separate gaugepod_a / gaugecluster_a
    SmartCluster out of steering_wheel (research/fh4-import.md, #1332).
    """
    is_dash = part_type(kind) == "Dash"
    if part != "steering" and not is_dash:
        return False
    skeleton = getattr(model, "skeleton", None)
    bones = getattr(skeleton, "bones", ())
    bone_index = getattr(mesh, "bone_index", -1)
    if (
        not (0 <= bone_index < len(bones))
        or bones[bone_index].name != "boneSteeringWheelSpindle"
        or getattr(mesh, "skinning_elements_count", 0)
        or getattr(mesh, "morph_weights_count", 0)
    ):
        return False
    if part == "steering":
        return True
    if attachment_path and PureWindowsPath(attachment_path).stem.lower().split("_")[0] in _STEERING_MODEL_STEMS:
        return True
    mesh_name = getattr(mesh, "name", None)
    return bool(
        mesh_name
        and "|" in mesh_name
        and any(seg.split("_")[0].strip().lower() in ("steeringwheel", "steering") for seg in mesh_name.split("|"))
    )


def _collapsed_lid_pipe(model, mesh, section):
    """Reject root-bound pipe merges inside a lid modelbin rigged to a lid bone.

    When Forza's LOD baker merges parts from different bones (e.g. boneTrunk +
    boneTrunk_latch on AST_DBR1_58 or boneTrunk + boneTrunkArm1/2 on
    for_f100_56), the unskinned pipe-joined draw drops its bone_index to root
    while sibling draws in the same modelbin keep the lid bone. Promoting such
    a draw onto the single DSF lid hinge would move independently articulated
    or chassis-anchored geometry with the lid (#1148, #1318).
    """
    prefix = _LID_BONE_PREFIX.get(section)
    if not prefix:
        return False
    bones = model.skeleton.bones
    if bones[mesh.bone_index].name not in ("root", "<root>"):
        return False
    return any(
        getattr(other, "render_pass", 0) != 0x9
        and 0 <= other.bone_index < len(bones)
        and bones[other.bone_index].name.lower().startswith(prefix)
        for other in getattr(model, "meshes", ())
    )


def section_for_mesh(kind, part, model, mesh, pivots, *, articulated):
    attachment = getattr(model, "attachment", None)
    attachment_path = attachment[1] if attachment else None
    if _steering_wheel_draw(kind, part, model, mesh, attachment_path):
        return "steering_wheel"
    mesh_name = getattr(mesh, "name", None)
    if kind == "PrimaryLights":
        bone = model.skeleton.bones[mesh.bone_index].name
        if bone.split("_")[0] in ("boneHeadlightL", "boneHeadlightR"):
            name = "headlight" + bone[len("boneHeadlight") :]
            if articulated:
                hinge = pivot(model, mesh)
                if pivots.setdefault(name, hinge) != hinge:
                    raise ValueError(f"Conflicting {bone} pivots")
            return name
        if articulated and section_name(kind, part, mesh_name=mesh_name, attachment_path=attachment_path) in (
            "headlightL",
            "headlightR",
        ):
            return "body"
    section = section_name(kind, part, mesh_name=mesh_name, attachment_path=attachment_path)
    if (
        mesh_name
        and "|" in mesh_name
        and section != section_name(kind, part)
        and _collapsed_lid_pipe(model, mesh, section)
    ):
        return section_name(kind, part)
    return section


def heater_geometry(xyz, normals, indices, uv, mask, tiling, *, cutout=False):
    """Clip binary wires, or return UVs for the two-dimensional atlas."""
    # Undo the reader's V flip before the shader's UV0 * tiling.
    # Only ch1_alphablend has existing unit-scale atlas artwork.
    scaled = tuple(tiling) != (1, 1)
    binary = mask.ndim == 2 and np.isin(mask, (0, 255)).all()
    clip = cutout or (binary and (scaled or np.all(mask == mask[:, :1])))
    if scaled or clip:
        uv = np.array(uv, dtype=float)
        uv[:, 1] = 1 - uv[:, 1]
        uv *= tiling
        if clip:
            # Clip in source space. Atlas edges clamp and the cabin badge
            # material fills transparent gaps (research/fh4-glass.md).
            return (*heater_lines(xyz, normals, indices, uv, mask), None)
        uv[:, 1] = 1 - uv[:, 1]
    return tiled_uv(xyz, normals, indices, np.asarray(uv, dtype=float))


class _MeshPool(carbin._VertexPool):
    """Keep the reader's NumPy scalar UVs when a caller requests Vertex objects.

    Atlas coordinates were np.float64, solid cells Python floats. In cutout._blend,
    Python 3.13 sum() compensates only the latter. A one-bit UV change there can
    cross a texel boundary and change the entire downstream atlas layout.
    """

    __slots__ = ("numpy_uv",)

    def __init__(self, arrays, numpy_uv):
        super().__init__(arrays=arrays)
        self.numpy_uv = numpy_uv

    def _restore_uv(self, vertex, i):
        if self.numpy_uv[i, 0]:
            vertex.uv0 = tuple(self._arrays[2][i])
        if self.numpy_uv[i, 1]:
            vertex.uv1 = tuple(self._arrays[3][i])

    def _materialize(self):
        if self._items is None:
            items = super()._materialize()
            for i in np.flatnonzero(self.numpy_uv.any(axis=1)):
                self._restore_uv(items[i], i)
        return self._items

    def __getitem__(self, index):
        vertex = super().__getitem__(index)
        if self._items is None:
            self._restore_uv(vertex, index)
        return vertex

    def __getstate__(self):
        return super().__getstate__(), self.numpy_uv

    def __setstate__(self, state):
        pool, self.numpy_uv = state
        super().__setstate__(pool)


def mesh_data(model, mesh, mat, part, shift, sheets, *, lamp_lens=False, lamp=True, chrome=False, decoded=None):
    xyz, nrm, start, indices = decoded if decoded is not None else decode(model, mesh, shift)
    opacity = mat.params.parameters.get(OPACITY)
    heater = False
    samples = None
    planned_passive = lamp_lens and sheets.has_passive_lens(model, mesh)
    mask = lamp_lens and not planned_passive and masked_lens(mat)
    cutout = cutout_heater(part, mesh, mat)
    if cutout or heater_mask(part, mat):
        xyz, nrm, indices, samples = heater_geometry(
            xyz,
            nrm,
            indices,
            model.uvs[0][start : start + len(xyz)],
            np.asarray(sheets.texture(opacity.path)),
            mat.params.parameters[HEATER_TILING].value,
            cutout=cutout,
        )
        heater = samples is not None
    elif mask or (mat.name.lower().split("|")[0] == "rivet_003" and opacity):
        source = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        if mask:
            source = source * mat.params.parameters[LENS_TILING].value
        if mask and lens_key(mat.params.parameters) in sheets.wrapped_lenses:
            samples = source
        else:
            xyz, nrm, indices, samples = tiled_uv(xyz, nrm, indices, source)
    badge = heater
    if chrome:
        # Cockpit exterior chrome routes to GLOBAL_LOD_Chrome (CHROME_UV); keep UVs in
        # [0, 1]^2 without allocating an unused white swatch or flagging unresolved.
        uv = [(0.5, 0.5)] * len(xyz)
    elif mat.params.shader_name == "int_ch1_normdiffuseopacity" and (pattern := sheets.shift_patterns.get(id(mesh))):
        window, pos = pattern
        source = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        uv = (window.pixels(source) + pos) / SIZE
        badge = True
    elif mat.params.shader_name == WINDSCREEN_LIVERY and opaque_banner(mat):
        stored = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        colour = banner_colour(sheets, mat.params.parameters, stored[indices])
        if colour is None:
            return xyz[:0], [], indices[:0], False
        uv = sheets.solid(colour, len(xyz))
    else:
        uv = sheets.uv(
            mat, model, start, len(xyz), samples=samples, heater=heater, lamp_lens=lamp_lens, lamp=lamp, mesh=mesh
        )
    numpy_uv = bool(len(xyz)) and isinstance(uv[0][0], np.floating)
    numpy_uv1 = numpy_uv
    uv = np.asarray(uv, dtype=float).reshape(len(xyz), 2)
    uv1 = uv
    if (emblem := getattr(mat, "wheel_emblem", None)) is not None:
        # process_mesh applied the mesh transform and flipped V. The CH2
        # vertex shader reads TEXCOORD1, then its PS scales the unflipped UV.
        channel, (sx, sy) = (1, emblem.tiling) if isinstance(emblem, fh4_emblems.Badge) else (0, (1, 1))
        source = model.uvs[channel][start : start + len(xyz)]
        numpy_uv1 = bool(len(xyz)) and isinstance(source[0][0], np.floating)
        uv1 = np.array(source, dtype=float).reshape(len(xyz), 2)
        uv1[:, 0] *= sx
        uv1[:, 1] = (1 - uv1[:, 1]) * sy
    types = np.broadcast_to((numpy_uv, numpy_uv1), (len(xyz), 2))
    vertices = _MeshPool((xyz, nrm, uv, uv1, None), types)
    return xyz, vertices, indices, badge
