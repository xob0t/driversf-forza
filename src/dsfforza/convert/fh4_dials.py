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


def _mark_triangle(mask, a, b, c, radius):
    """Mark wrapped texels whose centres lie within L_inf <= radius of triangle (a, b, c)."""
    h, w = mask.shape
    xmin, xmax = min(a[0], b[0], c[0]), max(a[0], b[0], c[0])
    ymin, ymax = min(a[1], b[1], c[1]), max(a[1], b[1], c[1])
    x0, x1 = int(np.ceil(xmin - radius - 0.5)), int(np.floor(xmax + radius - 0.5))
    y0, y1 = int(np.ceil(ymin - radius - 0.5)), int(np.floor(ymax + radius - 0.5))
    if x1 < x0 or y1 < y0:
        return
    if (x1 - x0 + 1) * (y1 - y0 + 1) > 4 * w * h:
        mask[:, :] = True
        return
    gx, gy = np.meshgrid(np.arange(x0, x1 + 1, dtype=float) + 0.5, np.arange(y0, y1 + 1, dtype=float) + 0.5)
    area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    p0, p1, p2 = (a, b, c) if area >= 0 else (a, c, b)
    hit = np.ones(gx.shape, dtype=bool)
    for u, v in ((p0, p1), (p1, p2), (p2, p0)):
        nx, ny = v[1] - u[1], -(v[0] - u[0])
        hit &= nx * (gx - u[0]) + ny * (gy - u[1]) <= (abs(nx) + abs(ny)) * radius
    yy, xx = np.nonzero(hit)
    if yy.size:
        mask[(y0 + yy) % h, (x0 + xx) % w] = True


def _triangle_bilinear_mask(model, mesh, size, *, radius=1.0):
    """Wrap-addressed texels within L_inf <= radius of any triangle in source texel space.

    With radius=1.0 this is the exact base-mip bilinear tap support of the
    continuous triangles under g_samplerLinearWrap (|x - (tx+0.5)| <= 1 and
    |y - (ty+0.5)| <= 1).
    """
    process = getattr(model, "process_mesh", None)
    if process is None:
        return None
    _, faces, points, _, start, _ = process(mesh)
    tris = _triangles(faces)
    uvs = getattr(model, "uvs", None)
    if tris is None or not len(points) or tris.max() >= len(points) or not uvs or start < 0:
        return None
    if start + len(points) > len(uvs[0]):
        return None
    uv = np.asarray(uvs[0][start : start + len(points)], dtype=float)
    if uv.ndim != 2 or uv.shape[1] != 2 or not np.isfinite(uv).all():
        return None
    w, h = size
    # Undo the reader's V flip into unwrapped source texel coordinates.
    with np.errstate(over="ignore"):
        xy = np.column_stack((uv[:, 0] * w, (1.0 - uv[:, 1]) * h))
    if not np.isfinite(xy).all():
        return None
    mask = np.zeros((h, w), dtype=bool)
    for a, b, c in xy[tris]:
        _mark_triangle(mask, a, b, c, radius)
    return mask


def footprint_opaque(image, draws, threshold):
    """Return True iff every triangle-covered + +-1 bilinear wrap texel has alpha >= threshold."""
    alpha = np.asarray(image)[:, :, 3]
    for model, mesh in draws:
        mask = _triangle_bilinear_mask(model, mesh, image.size, radius=1.0)
        if mask is None or not mask.any() or int(alpha[mask].min()) < threshold:
            return False
    return True


def footprint_cutout(alpha, draws, low_threshold, high_threshold=128):
    """Return True iff every draw covers both transparent (< low_threshold) and passing (>= high_threshold) texels.

    Matches DSF's PAINT_THROUGH_ALPHA (16) opacity boundary and FORZA_Decal_LOD1's
    clip(t.a - 0.5) cutoff (128/255 > 0.5 > 127/255) over the exact +-1 bilinear
    wrap footprint of int_gauges t16/s1.
    """
    if not draws or alpha.ndim != 2 or not alpha.size:
        return False
    size = (alpha.shape[1], alpha.shape[0])
    for model, mesh in draws:
        mask = _triangle_bilinear_mask(model, mesh, size, radius=1.0)
        if mask is None or not mask.any():
            return False
        vals = alpha[mask]
        if int(vals.min()) >= low_threshold or int(vals.max()) < high_threshold:
            return False
    return True


@dataclass(frozen=True, eq=False)
class DialAlphaSheet:
    """Clamped daytime sRGB + preserved linear alpha for a kind-1 z_gauge_emissive_alpha cutout."""

    key: str
    rgba: np.ndarray


def _decode_dds_rgba(data, capacity):
    """Validate and decode a BC1/BC7 DX10 DDS base level, returning (RGBA Image, dxgi_format) or None."""
    # DDS magic, 124-byte header and 20-byte DDS_HEADER_DXT10. The reader
    # maps TXCH encoding 0/9 and colour profile 0/1 to these DXGI formats.
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 148:
        return None
    if bytes(data[:4]) != b"DDS " or bytes(data[84:88]) != b"DX10":
        return None
    fmt = struct.unpack_from("<I", data, 128)[0]
    h, w = struct.unpack_from("<II", data, 12)
    if fmt not in (71, 72, 98, 99) or not 0 < w <= capacity[0] or not 0 < h <= capacity[1]:
        return None
    # Each 4x4 block is 8 bytes for BC1 or 16 for BC7.
    block_bytes = 8 if fmt in (71, 72) else 16
    if w % 4 or h % 4 or len(data) < 148 + (w // 4) * (h // 4) * block_bytes:
        return None
    buf = data
    if fmt == 72:
        # Pillow needs the BC1_UNORM tag to return the stored sRGB bytes.
        buf = bytearray(data)
        struct.pack_into("<I", buf, 128, 71)
    try:
        image = Image.open(io.BytesIO(buf)).convert("RGBA")
    except (OSError, ValueError, NotImplementedError):
        return None
    if image.size != (w, h):
        return None
    return image, fmt


def _daytime_rgb_lut(fmt):
    """int_gaugesCarLightScenario.pc.pso linear [0.001, 0.75] clamp -> DSF sRGB bytes."""
    linear = [paint.srgb_to_linear(i / 255) if fmt in (72, 99) else i / 255 for i in range(256)]
    return [round(255 * paint.linear_to_srgb(min(0.75, max(0.001, x)))) for x in linear]


def decode_face_alpha_image(data, capacity):
    """Decode daytime t16 with linear [0.001, 0.75] RGB clamp while preserving linear source alpha."""
    decoded = _decode_dds_rgba(data, capacity)
    if decoded is None:
        return None
    image, fmt = decoded
    rgb = _daytime_rgb_lut(fmt)
    mapped = image.point(rgb * 3 + list(range(256)))
    return mapped, np.asarray(mapped)[:, :, 3]


def decode_face_alpha(data, capacity, *, draws):
    """Decode an alpha-cutout daytime int_gauges t16 face verified over its covered bilinear footprint."""
    from dsfforza.convert.dsf_materials import PAINT_THROUGH_ALPHA

    decoded = decode_face_alpha_image(data, capacity)
    if decoded is None:
        return None
    image, alpha = decoded
    if not footprint_cutout(alpha, draws, PAINT_THROUGH_ALPHA):
        return None
    return image


def resolve_shared_face(entries):
    """Return one decoded image that matches every draw's t16 over its padded footprint.

    Each entry is (model, mesh, image, guid). Identical decoded images pass
    immediately; distinct swatchbins with the same TXCH GUID pass only when
    one image agrees byte-for-byte with every other draw across its covered +
    PAD bilinear wrap footprint (e.g. BC7 re-encode noise outside the other
    draw's triangles).
    """
    from dsfforza.convert.dsf_materials import PAD

    if not entries:
        return None
    size = entries[0][2].size
    if any(im.size != size for _, _, im, _ in entries):
        return None
    raw = [im.tobytes() for _, _, im, _ in entries]
    if all(b == raw[0] for b in raw[1:]):
        return entries[0][2]
    guid = entries[0][3]
    if not guid or any(g != guid for _, _, _, g in entries):
        return None
    arrs = [np.asarray(im) for _, _, im, _ in entries]
    masks = [_triangle_bilinear_mask(m, mesh, size, radius=1.0 + PAD) for m, mesh, _, _ in entries]
    if any(mask is None for mask in masks):
        return None
    seen = set()
    for b, (_, _, im, _), cand in zip(raw, entries, arrs, strict=True):
        if b in seen:
            continue
        seen.add(b)
        if all(not (np.any(cand != arr, axis=-1) & mask).any() for arr, mask in zip(arrs, masks, strict=True)):
            return im
    return None


def black_mask(data):
    """The engine-start placeholder is a black BC4_UNORM base level."""
    if len(data) < 148 or data[:4] != b"DDS " or data[84:88] != b"DX10" or struct.unpack_from("<I", data, 128)[0] != 80:
        return False
    h, w = struct.unpack_from("<II", data, 12)
    if not w or not h or len(data) < 148 + ((w + 3) // 4) * ((h + 3) // 4) * 8:
        return False
    return Image.open(io.BytesIO(data)).getextrema() == (0, 0)


def decode_face(data, capacity, *, draws=None, engine_start=False):
    """Decode t16, or the engine-running blend of a black t16 and t17."""
    from dsfforza.convert.dsf_materials import PAINT_THROUGH_ALPHA

    decoded = _decode_dds_rgba(data, capacity)
    if decoded is None:
        return None
    image, fmt = decoded
    linear = [paint.srgb_to_linear(i / 255) if fmt in (72, 99) else i / 255 for i in range(256)]
    if engine_start:
        # Lowest alpha on the stock opaque nav maps (fh4-dials.md, Part 4B).
        # Only t16 is clamped. Engine=1 gives lerp(0.001, t17.rgb, t17.a).
        opaque = 253
        if image.getextrema()[3][0] < opaque:
            return None
        # Tabulate the three admitted weights once, in linear light.
        a = np.arange(opaque, 256)[:, None] / 255
        encoded = paint.encode_srgb(0.001 + a * (np.asarray(linear) - 0.001))
        table = np.rint(encoded * 255).astype(np.uint8)
        rgba = np.asarray(image)
        rgb = table[rgba[:, :, 3:] - opaque, rgba[:, :, :3]]
        return Image.fromarray(rgb).convert("RGBA")
    if image.getextrema()[3][0] < PAINT_THROUGH_ALPHA and (
        not draws or not footprint_opaque(image, draws, PAINT_THROUGH_ALPHA)
    ):
        return None
    # The PS clamps in linear light. Encode for DSF's sRGB sampler. Every
    # sampled texel passed the opacity gate above; force out_a = 255 so
    # unused canvas padding inside Texturing's PAD/ALIGN box can never
    # trigger NODAMAGE _paint_through.
    rgb = _daytime_rgb_lut(fmt)
    return image.point(rgb * 3 + [255] * 256)


@dataclass(frozen=True)
class GaugeWindow:
    source_size: tuple[int, int]
    origin: tuple[int, int]
    size: tuple[int, int]
    row_gap: tuple[int, int] | None = None  # offset and length of unused rows omitted from the copy

    def fits(self, capacity):
        return all(n <= limit for n, limit in zip(self.size, capacity, strict=True))

    def repeat(self, image):
        # Repeat texels, never individual vertex UVs. A triangle can cross
        # a seam or span several copies of the same source texel.
        x, y = self.origin
        w, h = self.size
        cols = np.arange(x, x + w) % image.width
        rows = np.arange(h)
        if self.row_gap:
            offset, length = self.row_gap
            rows[offset:] += length
        return Image.fromarray(np.asarray(image)[np.ix_((rows + y) % image.height, cols)])

    def pixels(self, uv):
        # The reader flipped V after applying the mesh transform.
        pixels = (uv * (1, -1) + (0, 1)) * self.source_size - self.origin
        if self.row_gap:
            offset, length = self.row_gap
            pixels[..., 1] -= np.where(pixels[..., 1] >= offset + length, length, 0)
        return pixels


def _padded_bounds(model, mesh, source_size):
    """Bound the whole TEXCOORD0 domain without clipping or rescaling."""
    uv = model.vertex_layouts[mesh.vertex_layout_id].elements.get("TEXCOORD0")
    if getattr(uv, "format", None) != 35 or not mesh.uv_transforms or mesh.uv_transforms[0] is None:
        return None
    # DXGI 35 is R16G16_UNORM. The VS expands each axis to offset + scale * [0, 1].
    transform = np.asarray(mesh.uv_transforms[0], dtype=float)
    if transform.shape != (2, 2) or not np.isfinite(transform).all():
        return None
    offset, scale = transform.T
    ends = np.array([offset, offset + scale]) * source_size
    return _aligned_bounds(ends.min(0), ends.max(0))


def _aligned_bounds(low, high):
    from dsfforza.convert.dsf_materials import ALIGN, PAD

    # At native scale _find_regions_arr adds one texel outside floor/ceil,
    # _pack adds PAD at both ends and rounds the right/bottom out to ALIGN.
    # Include their source data even for regions split within the face.
    before, after = 1 + PAD, 1 + PAD + ALIGN - 1
    lo = np.floor((low - before) / ALIGN) * ALIGN
    hi = np.ceil((high + after) / ALIGN) * ALIGN
    if not ((low - lo >= before) & (hi - high >= after)).all():
        return None
    return lo.astype(int), hi.astype(int)


def _padded_window(model, mesh, source_size):
    bounds = _padded_bounds(model, mesh, source_size)
    if bounds is None:
        return None
    lo, hi = bounds
    return GaugeWindow(source_size, tuple(lo.tolist()), tuple((hi - lo).tolist()))


def gauge_window(model, mesh, source_size, capacity):
    window = _padded_window(model, mesh, source_size)
    if window is not None and window.fits(capacity):
        return window
    return None


def joint_gauge_window(draws, source_size, capacity):
    """Return one padded GaugeWindow covering all draws, or None if unbounded/oversized."""
    if not draws:
        return None
    bounds = [_padded_bounds(model, mesh, source_size) for model, mesh in draws]
    if any(b is None for b in bounds):
        return None
    lo = np.minimum.reduce([b[0] for b in bounds])
    hi = np.maximum.reduce([b[1] for b in bounds])
    window = GaugeWindow(source_size, tuple(lo.tolist()), tuple((hi - lo).tolist()))
    return window if window.fits(capacity) else None


def _triangles(indices):
    ids = np.asarray(indices)
    if not ids.size or ids.dtype.kind not in "iu" or ids.min() < 0:
        return None
    if ids.size % 3 or ids.shape not in ((ids.size,), (ids.size // 3, 3)):
        return None
    return ids.reshape(-1, 3)


@dataclass(frozen=True, eq=False)
class PrivateGauge:
    """Native t16 for one selected draw whose full padded window overflows."""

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

    def sheet_window(self, model, capacity):
        """Fit a legacy face without private DDS resources if a whole strip is unused."""
        from dsfforza.convert.fh4.mesh import decode

        window = _padded_window(model, self.mesh, self.image.size)
        if window is None or window.size[0] > capacity[0]:
            return None
        xyz, _, start, indices = decode(model, self.mesh)
        uv = np.asarray(model.uvs[0][start : start + len(xyz)])
        # Merge the padded vertical spans of actual triangles. Only a gap
        # between spans can be removed by translating all lower UVs equally.
        rows = window.pixels(uv[indices.reshape(-1, 3)])[..., 1]
        bounds = _aligned_bounds(rows.min(1), rows.max(1))
        if bounds is None or len(rows) < 2:
            return None
        lo, hi = bounds
        order = lo.argsort()
        ends = np.maximum.accumulate(hi[order])[:-1]
        gaps = lo[order[1:]] - ends
        i = gaps.argmax()
        w, h = window.size
        if gaps[i] <= 0 or h - gaps[i] > capacity[1]:
            return None
        return GaugeWindow(window.source_size, window.origin, (w, h - int(gaps[i])), (int(ends[i]), int(gaps[i])))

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
