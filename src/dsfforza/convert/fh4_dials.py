"""Printed faces and clear instrument covers. See research/fh4-dials.md."""

import io
import struct
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

from dsfforza.convert import paint
from dsfforza.convert.damage.parts import part_components_arrays
from dsfforza.formats import carbin


@dataclass
class GaugeCover:
    vertices: list
    indices: np.ndarray
    half_cell: np.ndarray | None

    @classmethod
    def read(cls, model, mesh, vertices, indices):
        # process_mesh decodes POSITION0 format 13 as SNORM16 * scale +
        # translate. Only compare unmodified cells in common model axes.
        position = model.vertex_layouts[mesh.vertex_layout_id].elements["POSITION0"]
        bones = model.skeleton.bones
        half_cell = None
        if (
            position.format == 13
            and not mesh.morph_weights_count
            and not mesh.skinning_elements_count
            and 0 <= mesh.bone_index < len(bones)
            and bones[mesh.bone_index].name == "root"
            and np.array_equal(model.transform, np.eye(4))
            and np.array_equal(bones[mesh.bone_index].transform, np.eye(4))
        ):
            half_cell = np.abs(mesh.scale[:3]) / (2 * 32767)
        return cls(vertices, indices, half_cell)

    def duplicates(self, other):
        """The same indexed surface encoded on two modelbin grids (#1006)."""
        if self.half_cell is None or other.half_cell is None or not np.array_equal(self.indices, other.indices):
            return False
        limit = self.half_cell + other.half_cell
        for i in np.unique(self.indices):
            a, b = self.vertices[i], other.vertices[i]
            if a.normal != b.normal or not np.all(np.abs(np.subtract(a.position, b.position)) <= limit):
                return False
        return True


def decode_face(data, capacity):
    """Decode the complete native t16 base level with the t17 controller off."""
    from dsfforza.convert.dsf_materials import PAINT_THROUGH_ALPHA

    # DDS magic, 124-byte header and 20-byte DDS_HEADER_DXT10. The reader
    # maps TXCH encoding 0/9 and colour profile 0/1 to these DXGI formats.
    if len(data) < 148 or data[:4] != b"DDS " or data[84:88] != b"DX10":
        return None
    fmt = struct.unpack_from("<I", data, 128)[0]
    h, w = struct.unpack_from("<II", data, 12)
    if fmt not in (71, 72, 98, 99) or not 0 < w <= capacity[0] or not 0 < h <= capacity[1]:
        return None
    # Each 4x4 block is 8 bytes for BC1 or 16 for BC7.
    block_bytes = 8 if fmt in (71, 72) else 16
    if w % 4 or h % 4 or len(data) < 148 + (w // 4) * (h // 4) * block_bytes:
        return None
    if fmt == 72:
        # Pillow needs the BC1_UNORM tag to return the stored sRGB bytes.
        data = bytearray(data)
        struct.pack_into("<I", data, 128, 71)
    image = Image.open(io.BytesIO(data)).convert("RGBA")
    if image.getextrema()[3][0] < PAINT_THROUGH_ALPHA:
        return None
    # The PS clamps in linear light. Encode for DSF's sRGB sampler and
    # preserve t16.a independently, including BC1 three-colour blocks.
    linear = [paint.srgb_to_linear(i / 255) if fmt in (72, 99) else i / 255 for i in range(256)]
    rgb = [round(255 * paint.linear_to_srgb(min(0.75, max(0.001, x)))) for x in linear]
    return image.point(rgb * 3 + list(range(256)))


@dataclass(frozen=True)
class GaugeWindow:
    source_size: tuple[int, int]
    origin: tuple[int, int]
    size: tuple[int, int]

    def fits(self, capacity):
        return all(n <= limit for n, limit in zip(self.size, capacity, strict=True))

    def repeat(self, image):
        # Repeat texels, never individual vertex UVs. A triangle can cross
        # a seam or span several copies of the same source texel.
        x, y = self.origin
        w, h = self.size
        cols = np.arange(x, x + w) % image.width
        rows = np.arange(y, y + h) % image.height
        return Image.fromarray(np.asarray(image)[np.ix_(rows, cols)])

    def pixels(self, uv):
        # The reader flipped V after applying the mesh transform.
        return (uv * (1, -1) + (0, 1)) * self.source_size - self.origin


def _padded_window(model, mesh, source_size):
    """Bound the whole TEXCOORD0 domain without clipping or rescaling."""
    from dsfforza.convert.dsf_materials import ALIGN, PAD

    uv = model.vertex_layouts[mesh.vertex_layout_id].elements.get("TEXCOORD0")
    if getattr(uv, "format", None) != 35 or not mesh.uv_transforms or mesh.uv_transforms[0] is None:
        return None
    # DXGI 35 is R16G16_UNORM. The VS expands each axis to offset + scale * [0, 1].
    transform = np.asarray(mesh.uv_transforms[0], dtype=float)
    if transform.shape != (2, 2) or not np.isfinite(transform).all():
        return None
    offset, scale = transform.T
    ends = np.array([offset, offset + scale]) * source_size
    # At native scale _find_regions_arr adds one texel outside floor/ceil,
    # _pack adds PAD at both ends and rounds the right/bottom out to ALIGN.
    # Include their source data even for regions split within the face.
    low, high = ends.min(0), ends.max(0)
    before, after = 1 + PAD, 1 + PAD + ALIGN - 1
    lo = np.floor((low - before) / ALIGN) * ALIGN
    hi = np.ceil((high + after) / ALIGN) * ALIGN
    if not ((low - lo >= before) & (hi - high >= after)).all():
        return None
    return GaugeWindow(source_size, tuple(map(int, lo)), tuple(map(int, hi - lo)))


def gauge_window(model, mesh, source_size, capacity):
    window = _padded_window(model, mesh, source_size)
    if window is not None and window.fits(capacity):
        return window
    return None


def _triangles(indices):
    ids = np.asarray(indices)
    if not ids.size or ids.dtype.kind not in "iu" or ids.min() < 0:
        return None
    if ids.size % 3 or ids.shape not in ((ids.size,), (ids.size // 3, 3)):
        return None
    return ids.reshape(-1, 3)


@dataclass(frozen=True, eq=False)
class PrivateGauge:
    """Native t16 for one selected draw. Leave its baseline sheet assignment intact."""

    mesh: object
    image: Image.Image

    @classmethod
    def from_overflow(cls, model, mesh, image, capacity):
        """After plan_gauge's draw, decode_face and inset checks, accept only a size miss."""
        # Only the native 1024-square t16 maps were verified with both donor
        # materials and their distinct mip chains (#986).
        if image is None or image.size != (1024, 1024) or min(capacity) < 1024:
            return None
        window = _padded_window(model, mesh, image.size)
        if window is None or window.fits(capacity):
            return None
        return cls(mesh, image)

    def corners(self, mesh, reader_uv, indices):
        """Return UV0 in original triangle/corner order, before culling or welding."""
        if mesh is not self.mesh:
            return None
        uv = np.asarray(reader_uv, dtype=float)
        triangles = _triangles(indices)
        if triangles is None or uv.ndim != 2 or uv.shape[1] != 2 or triangles.max() >= len(uv):
            return None
        # Undo the reader's V flip. FH4 t16/s1 and the DSF Interior and
        # Chassis_LOD1 diffuse samplers all wrap on both axes (GPPM
        # 4256497666 ss_addressu/v = 0, research/fh4-dials.md and #986).
        corners = uv[triangles] * (1, -1) + (0, 1)
        if not np.isfinite(corners).all():
            return None
        # One integer translation per indexed component preserves every
        # interpolated sample and derivative, including seam crossings.
        # Centre each axis to minimise the largest magnitude for binary16.
        groups = np.asarray(part_components_arrays(triangles, len(uv)))
        low = np.full((groups.max() + 1, 2), np.inf)
        high = -low
        np.minimum.at(low, groups, corners.min(axis=1))
        np.maximum.at(high, groups, corners.max(axis=1))
        corners -= np.rint(low / 2 + high / 2)[groups, None, :]
        if not (np.abs(corners) <= np.finfo(np.float16).max).all():
            return None
        return corners

    def vertex_uv(self, mesh, reader_uv, indices):
        corners = self.corners(mesh, reader_uv, indices)
        if corners is None:
            return None
        flat = np.asarray(indices).ravel()
        uv = np.full((len(reader_uv), 2), np.nan)
        uv[flat] = corners.reshape(-1, 2)
        if np.array_equal(uv[flat], corners.reshape(-1, 2)):
            return uv
        return None


@dataclass
class DialSection(carbin.SubSection):
    """Track UV0 by original pool index through subsets and the actual DSF weld."""

    vertices: tuple = field(compare=False, repr=False)
    offset: int = field(compare=False, repr=False)
    uv: np.ndarray = field(compare=False, repr=False)

    def dial_trace(self, pool, start, source, dest):
        ids = np.asarray(source).reshape(-1, 3).astype(np.int64) - self.offset
        uv = None
        # cutout can copy the list and append decal vertices. Each retained
        # index must still address the exact object emitted by the importer.
        if (
            ids.size
            and ids.min() >= 0
            and ids.max() < len(self.uv)
            and all(pool[i + self.offset] is self.vertices[i] for i in np.unique(ids))
        ):
            uv = self.uv[ids]
        return start, np.asarray(dest).ravel().copy(), uv


def welded_uv(indices, corners):
    """Resolve retained face corners to DSF vertex IDs, or decline a conflicting weld.

    The caller must separately ensure these IDs are exclusive to the face.
    """
    triangles = _triangles(indices)
    if triangles is None:
        return None
    corners = np.asarray(corners, dtype=float)
    if corners.shape != (*triangles.shape, 2) or not (np.abs(corners) <= np.finfo(np.float16).max).all():
        return None
    # Compare exactly what the DSF binary16 stream can represent. Choosing
    # one side of a seam would change interpolation on the other triangle.
    packed = corners.astype(np.float16).reshape(-1, 2)
    vertices, first, inverse = np.unique(triangles.ravel(), return_index=True, return_inverse=True)
    values = packed[first]
    if not np.array_equal(values[inverse], packed):
        return None
    return vertices, values
