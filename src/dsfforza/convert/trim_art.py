"""Map visible trim to shared trim, solid atlas cells or textured UV charts.

Only race techniques that sample baseSampler RGB have body artwork at their UVs.
A single shared texel cannot represent both the white and green of the Alfa GTA's
quadrifoglio, or even two different flat greys. Compare the scaled samples of a
whole UV chart at the precision of the destination's solid cells. Keep the source
technique on every moved subsection so Texturing can apply its gloss.

Run split_trim_art before atlas planning. The visibility pass leaves hidden trim
available for damage.split_exposed when panels detach. See research/forza-materials.md,
"Trim artwork" and "Forza's trim shaders".
"""

from __future__ import annotations

import dataclasses
import math

from dsfforza.convert import _geom
from dsfforza.convert import forza_materials as fm
from dsfforza.formats import carbin

ART_TECHNIQUE = {fm.NODAMAGE: "dsf_trim_art", fm.LIGHTS: "dsf_trim_art_lights"}
# TODO(fit, #508): which texels are trim colour. Half the triangle's texel centres (its
# corners and centroid if it holds none) at alpha 128 or more, and only those texels
# count. The decoded race shaders differ (research/forza-materials.md, "Forza's trim
# shaders", alpha): misc, plastic2, matte_colors... don't read the texel's alpha (they
# draw the paint-through filler's RGB), frame multiplies the RGB by it, the paint
# shaders (weatherstrip, engine, cage) blend PaintColor x PaintScale behind it. Following
# them needs dsf_materials to handle the same alpha modes in _art_swatch and
# _convert_texels_batch (which substitutes plain grey for light paint-through filler).
ART_MIN_OPAQUE = 0.5
ALPHA_OPAQUE = 128
# The trim techniques whose race pixel shader samples baseSampler (tf0) RGB, the atlas
# texel (confirmed-static: the technique table of media/shaders/cars/shaders_v16.fxobj,
# FH1 and FM4 alike, `tools/re/fxl.py techniques` and `dis`; research/forza-materials.md,
# "Forza's trim shaders"). The other trim techniques draw something else at their UVs:
# black BlackColor x the ambient light (0x8adf4: no texture fetch at all), black_glass
# and black_glass_breakable only a specular and a reflection (0x956e8, 0x95e20), bottom
# BottomColor, undercarriage UndercarriageSampler, rubber_trim DiffuseColor and its
# dirt, bumper_frame BumperFrameSampler, grille1/2 their grille textures, carbon_fiber
# its weave, smooth_metal and rubber the cockpit atlas, numplate the Lights atlas,
# numberplate NumplateSampler, the mirrors their render target, scaling_text the tyre
# sidewall. mottled, cloth and cloth2 read only alpha as a stripe mask (0xb5b90,
# 0xb61c0, 0xb67f0 / FM4 0x34bb4). Unknown techniques lack a verified binding.
BASE_RGB_TRIMS = fm.TEXEL_PAINT_SCALE.keys() | {
    "dullplastic",
    "frame",
    "defrost_lines",
    "weatherstrip",
    "race_kit_red",
    "engine",
    "cage",
    "rotor",
}
# TODO(fit, #508): keep the existing mean body colour as a gloss swatch until
# DiffuseColor and BumperFrameSampler can be drawn with gloss. Shared trim loses
# the specular term (rubber_trim 0x89034, bumper_frame 0xd9050). Neither shader
# reads body RGB, so variation under those UVs cannot justify a picture.
GLOSS_ATLAS_FALLBACK = frozenset({"rubber_trim", "rubber_trim_2", "bumper_frame"})
# formats.dds._colour_blocks_chunk writes RGB565 endpoints for DXT1 and DXT5.
# For a uniform block the inset is zero, so the rounded channel codes below are
# exactly what the encoder writes. Compare *scaled* texels before pooling colours.
RGB565_MAX = (31, 63, 31)
# The grey of the shared trim's dark block (forza2dsf.TRIM_UV: R and G about 24 in SSIC
# 00122b73d1fa1227; GLOBAL_Chassis_Simple(_LOD1) draws `light * tex.R`). A flat colour
# that DXT5 stores as the same RGB565 colour (dxt_cell) looks the same on the shared trim
# as in a colour cell of DSF's own DXT5 chassis texture (TRIM_CELL); any other is drawn in
# its own colour. Vanilla trims draw many greys besides (research/forza-materials.md,
# "Trim artwork", vanilla trim greys: 0 to 65 every 2 to 5 levels), so DSF tells them apart.
TRIM_GREY = 24
DETAIL_TECHNIQUE = "dsf_trim_detail"
GREY_TECHNIQUE = "dsf_trim_grey"
# A flat match still needs a gloss cell if the source technique adds specular
# or reflection. The shared material has no reflection (see "Gloss").
GLOSS_TECHNIQUE = "dsf_trim_gloss"
# TODO(fit, #508): rounding grid for welding UV0 and position (m) across split vertices.
CHART_WELD = 1e-4

# seen_from_outside: views around the car (azimuth step VIEW_AZIMUTH_STEP degrees)
# level and from VIEW_ELEVATION above, plus one from straight above; none from below.
# TODO(fit, #508): the view set, the depth buffers' pixel and slack, the probes' quarter
# pull-in and the 3x3 hole fill are sampling choices shared with damage.exposed, not
# derived from where DSF's cameras can be.
VIEW_AZIMUTH_STEP = 45
VIEW_ELEVATION = 35
VIEW_PIXEL = 0.02  # m per depth-buffer pixel
VIEW_SLACK = 0.02  # m: a point this far behind what its pixel shows still counts as seen


CELLS_CHUNK = _geom.CELLS_CHUNK  # triangles_cells: bounding-box texels tested at a time
CELLS_ONE_BY_ONE = _geom.CELLS_ONE_BY_ONE  # triangles_cells: boxes of more texels go through triangle_cells
triangle_cells = _geom.triangle_cells


def triangles_cells(shape, pts):
    """triangle_cells of many texel-space triangles at once (pts: (n, 3, 2))."""
    return _geom.triangles_cells(shape, pts, chunk=CELLS_CHUNK, one_by_one=CELLS_ONE_BY_ONE)


def texel_points(m, pool, tris, width: int, height: int):
    """(n, 3, 2) texel-space corners of triangles `tris` (indices into `pool`) of a subsection
    resolved as `m` (fm.SubMaterial): m.uv of each vertex's UV0 times the image size, each
    vertex's m.uv worked out once."""
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays

    index = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    uv0 = pool_arrays(pool)[2]
    x_off, x_scale, y_off, y_scale = m.uv_transform
    pts = np.empty((len(index), 3, 2), dtype=np.float64)
    raw = uv0[index]
    pts[:, :, 0] = (raw[:, :, 0] * x_scale + x_off) * width
    pts[:, :, 1] = (raw[:, :, 1] * y_scale + y_off) * height
    return pts


def triangle_texels(image, pts):
    """RGBA rows (numpy, int) of the texels whose centres lie inside a texel-space
    triangle; its corners' and centroid's texels if it covers no centre."""
    ys, xs = triangle_cells(image.shape, pts)
    return image[ys, xs].astype(int)


def triangles_texels(image, pts):
    """triangle_texels of many triangles (triangles_cells): the RGBA rows of all of them one
    after the other and the offsets where each triangle's start."""
    import numpy as np

    from dsfforza import _accel

    fast = _accel.triangles_texels(image, pts)
    if fast is not None:
        rows, offsets = fast
    else:
        ys, xs, offsets = triangles_cells(image.shape, pts)
        rows = image[ys, xs]
    if rows.dtype.kind != "i":
        rows = rows.astype(np.int16)
    return rows, offsets


ART, DETAIL, GREY, GLOSS = "art", "detail", "grey", "gloss"


def dxt_cell(colour) -> tuple[int, int, int]:
    """RGB565 endpoint of a solid atlas cell, including _art_swatch's rounding."""
    return tuple((round(float(c)) * m + 127) // 255 for c, m in zip(colour[:3], RGB565_MAX, strict=True))


TRIM_CELL = dxt_cell((TRIM_GREY,) * 3)


def is_varying(rgb) -> bool:
    """Whether the samples require distinct solid cells. RGB565 is monotone per channel."""
    return bool(len(rgb)) and dxt_cell(rgb.min(0)) != dxt_cell(rgb.max(0))


def classify_texels(rgb, *, flat: bool = False):
    """Class and cell of a chart's scaled, opaque RGB samples. A picture with
    the shared trim's mean gets the detail fallback priority in Texturing.plan.
    A swatch already has a single source colour in fm.resolve."""
    cell = dxt_cell(rgb.mean(0))
    if not flat and is_varying(rgb):
        return (DETAIL if cell == TRIM_CELL else ART), None
    return (None if cell == TRIM_CELL else GREY), cell


def uv_charts(pool, tris) -> list[list[int]]:
    """The triangles (indices into tris) of a subsection's UV charts: joined where they
    share a vertex, or a corner with position and UV0 in the same CHART_WELD grid cell."""
    import numpy as np

    index = np.array(tris, dtype=np.int64).reshape(-1, 3)
    if not len(index):
        return []
    used, inverse = np.unique(index, return_inverse=True)
    pos_arr, _, uv0_arr, *_ = carbin.pool_arrays(pool)
    corners = np.column_stack((pos_arr[used], uv0_arr[used]))
    _, weld = np.unique(np.round(corners / CHART_WELD).astype(np.int64), axis=0, return_inverse=True)
    vid = weld.reshape(-1)[inverse].reshape(-1, 3)
    parent = list(range(int(vid.max()) + 1))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a, b, c in vid.tolist():
        ra = find(a)
        for v in (b, c):
            rv = find(v)
            if rv != ra:
                parent[rv] = ra
    charts: dict[int, list[int]] = {}
    for k, a in enumerate(vid[:, 0].tolist()):
        charts.setdefault(find(a), []).append(k)
    return list(charts.values())


def _classify_charts_int(charts, rgb, bounds, passed, opaque, classes, *, flat: bool, glossy: bool):
    import numpy as np

    n_tris = len(opaque)
    ne_idx = np.flatnonzero(passed > 0)
    ne_starts = bounds[ne_idx]
    tri_sum = np.zeros((n_tris, 3), dtype=np.int64)
    tri_sum[ne_idx] = np.add.reduceat(rgb, ne_starts, axis=0, dtype=np.int64)
    if not flat:
        tri_min = np.zeros((n_tris, 3), dtype=np.int64)
        tri_max = np.zeros((n_tris, 3), dtype=np.int64)
        tri_min[ne_idx] = np.minimum.reduceat(rgb, ne_starts, axis=0)
        tri_max[ne_idx] = np.maximum.reduceat(rgb, ne_starts, axis=0)
        min_list, max_list = tri_min.tolist(), tri_max.tolist()
    else:
        min_list = max_list = None
    op_list = opaque.tolist()
    passed_list = passed.tolist()
    sum_list = tri_sum.tolist()
    for chart in charts:
        keep = [k for k in chart if op_list[k]]
        if not keep:
            continue
        s0 = s1 = s2 = cnt = 0
        if flat:
            for k in keep:
                sv = sum_list[k]
                s0 += sv[0]
                s1 += sv[1]
                s2 += sv[2]
                cnt += passed_list[k]
            cell = dxt_cell((s0 / cnt, s1 / cnt, s2 / cnt))
            kind = None if cell == TRIM_CELL else GREY
        else:
            k0 = keep[0]
            lo0, lo1, lo2 = min_list[k0]
            hi0, hi1, hi2 = max_list[k0]
            for k in keep:
                sv = sum_list[k]
                s0 += sv[0]
                s1 += sv[1]
                s2 += sv[2]
                cnt += passed_list[k]
                mn, mx = min_list[k], max_list[k]
                lo0, lo1, lo2 = min(lo0, mn[0]), min(lo1, mn[1]), min(lo2, mn[2])
                hi0, hi1, hi2 = max(hi0, mx[0]), max(hi1, mx[1]), max(hi2, mx[2])
            cell = dxt_cell((s0 / cnt, s1 / cnt, s2 / cnt))
            if dxt_cell((lo0, lo1, lo2)) != dxt_cell((hi0, hi1, hi2)):
                kind, cell = (DETAIL if cell == TRIM_CELL else ART), None
            else:
                kind = None if cell == TRIM_CELL else GREY
        if kind is None:
            if not glossy:
                continue
            kind = GLOSS
        val = (kind, cell)
        for k in keep:
            classes[k] = val
    return classes


def classify_charts(charts, every, offsets, scale: float, *, flat: bool = False, glossy: bool = False):
    """Pool opaque triangles by UV chart before deciding between a picture
    and a solid cell. Return (class, cell) per triangle, with None for shared trim."""
    import numpy as np

    # Same lookup as fm.AtlasCache.get for a scaled family. Empty footprints
    # (non-finite UVs) have no samples and must stay on shared trim.
    lut = fm.scale_texels(np.arange(256), float(fm.scale_key(scale)))
    mask = every[:, 3] >= ALPHA_OPAQUE
    counts = np.empty(len(mask) + 1, np.int64)
    counts[0] = 0
    np.cumsum(mask, out=counts[1:])
    bounds = counts[offsets]
    passed = np.diff(bounds)
    opaque = (passed > 0) & (passed >= ART_MIN_OPAQUE * np.diff(offsets))
    rgb = lut[every[mask, :3]]
    classes = [None] * len(opaque)
    if not opaque.any():
        return classes
    if np.issubdtype(rgb.dtype, np.integer):
        return _classify_charts_int(charts, rgb, bounds, passed, opaque, classes, flat=flat, glossy=glossy)
    for chart in charts:
        keep = [k for k in chart if opaque[k]]
        if not keep:
            continue
        samples = np.concatenate([rgb[bounds[k] : bounds[k + 1]] for k in keep])
        kind, cell = classify_texels(samples, flat=flat)
        if kind is None:
            if not glossy:
                continue
            kind = GLOSS
        for k in keep:
            classes[k] = kind, cell
    return classes


def has_gloss(settings, technique: str) -> bool:
    """Whether Forza gives this trim technique a specular or a reflection that DSF's gloss
    materials draw (fm.gloss_params with the car's ShaderSettings, dsf_materials.gloss_material):
    `weatherstrip` (SpecularAmount 0.3, no reflection) has too little to draw and stays."""
    from dsfforza.convert import dsf_materials

    g = fm.gloss_params(settings, technique)
    return g is not None and dsf_materials.gloss_material(g, 255) is not None


def keeps_trim(technique: str) -> bool:
    """Leave non-RGB techniques on shared trim except the legacy gloss fallback."""
    name = technique.lower()
    return name not in BASE_RGB_TRIMS and name not in GLOSS_ATLAS_FALLBACK


def _view_directions():
    """Unit vectors from the car towards the cameras (Forza space, +y up)."""
    out = [(0.0, 1.0, 0.0)]
    for elevation in (0, VIEW_ELEVATION):
        e = math.radians(elevation)
        for k in range(0, 360, VIEW_AZIMUTH_STEP):
            a = math.radians(k)
            out.append((math.cos(e) * math.sin(a), math.sin(e), math.cos(e) * math.cos(a)))
    return out


def _surface_points_with_ids(tris, spacing: float):
    """Like _surface_points, also returning the int32 source triangle index per sample point."""
    import numpy as np

    n = len(tris)
    if n == 0:
        return np.zeros((0, 3)), np.zeros(0, dtype=np.int32)
    t0, t1, t2 = tris[:, 0], tris[:, 1], tris[:, 2]
    d0 = t1 - t0
    d1 = t2 - t1
    d2 = t0 - t2
    l0 = np.sqrt(d0[:, 0] * d0[:, 0] + d0[:, 1] * d0[:, 1] + d0[:, 2] * d0[:, 2])
    l1 = np.sqrt(d1[:, 0] * d1[:, 0] + d1[:, 1] * d1[:, 1] + d1[:, 2] * d1[:, 2])
    l2 = np.sqrt(d2[:, 0] * d2[:, 0] + d2[:, 1] * d2[:, 1] + d2[:, 2] * d2[:, 2])
    k = np.where((l0 >= l1) & (l0 >= l2), 0, np.where(l1 >= l2, 1, 2))
    rows = np.arange(n, dtype=np.int32)
    a = tris[rows, k]
    b = tris[rows, (k + 1) % 3]
    c = tris[rows, (k + 2) % 3]
    base = np.where(k == 0, l0, np.where(k == 1, l1, l2))
    ab = b - a
    ac = c - a
    cx = ab[:, 1] * ac[:, 2] - ab[:, 2] * ac[:, 1]
    cy = ab[:, 2] * ac[:, 0] - ab[:, 0] * ac[:, 2]
    cz = ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]
    height = np.sqrt(cx * cx + cy * cy + cz * cz) / np.maximum(base, 1e-12)
    inv_sp = 1.0 / spacing
    k1 = np.clip(np.ceil(base * inv_sp), 1, 400).astype(np.int32)
    k2 = np.clip(np.ceil(height * inv_sp), 1, 400).astype(np.int32)
    k1p1 = k1 + 1
    counts = k1p1 * (k2 + 1)
    total = int(counts.sum())
    tri = np.repeat(rows, counts)
    offsets = np.empty(n, dtype=np.int32)
    offsets[0] = 0
    if n > 1:
        np.cumsum(counts[:-1], out=offsets[1:])
    local = np.arange(total, dtype=np.int32)
    local -= np.repeat(offsets, counts)
    q, rem = np.divmod(local, k1p1[tri])
    s = (rem / k1[tri])[:, None]
    t = (q / k2[tri])[:, None]
    at = a[tri]
    out = b[tri]
    out -= at
    out *= s
    out += at
    out *= 1.0 - t
    ct = c[tri]
    ct *= t
    out += ct
    return out, tri


def _surface_points(tris, spacing: float):
    """Points on triangles (n, 3, 3) no farther apart than about `spacing`. Each
    triangle ABC (AB its longest edge, C opposite) is swept by rows parallel to AB,
    `spacing` apart over its height, each row sampled `spacing` apart:
    P = (1 - t) (A + s (B - A)) + t C. About 2 x area / spacing^2 points plus
    its edges, so long thin slivers cost little."""
    return _surface_points_with_ids(tris, spacing)[0]


def _unique_signed_axes(ordered_views):
    """Deduplicate (d, right, up) view vectors up to sign (v and -v share one projection)."""
    axis_vecs: list = []
    axis_tuples: list[tuple[float, float, float]] = []

    def _axis_id(v):
        vx, vy, vz = float(v[0]), float(v[1]), float(v[2])
        for idx, (ux, uy, uz) in enumerate(axis_tuples):
            if abs(vx - ux) <= 1e-12 and abs(vy - uy) <= 1e-12 and abs(vz - uz) <= 1e-12:
                return idx, 1.0
            if abs(vx + ux) <= 1e-12 and abs(vy + uy) <= 1e-12 and abs(vz + uz) <= 1e-12:
                return idx, -1.0
        idx = len(axis_vecs)
        axis_vecs.append(v)
        axis_tuples.append((vx, vy, vz))
        return idx, 1.0

    view_axes = [(_axis_id(d), _axis_id(right), _axis_id(up)) for d, right, up in ordered_views]
    return axis_vecs, view_axes


def _project_axis(surface, cols, v):
    """Exact projection `surface @ v`, using zero-copy column slices for coordinate axes."""
    if abs(v[1]) < 1e-12 and abs(v[2]) < 1e-12:
        return cols[0] if v[0] > 0 else -cols[0]
    if abs(v[0]) < 1e-12 and abs(v[2]) < 1e-12:
        return cols[1] if v[1] > 0 else -cols[1]
    if abs(v[0]) < 1e-12 and abs(v[1]) < 1e-12:
        return cols[2] if v[2] > 0 else -cols[2]
    return surface @ v


def _need_mask(h: int, w: int, px, py):
    """3x3 dilated boolean mask of probe pixels (py, px) in an (h, w) image."""
    import numpy as np

    need = np.zeros((h, w), dtype=bool)
    need[py, px] = True
    if w > 1:
        need[:, 1:] |= need[:, :-1]
        need[:, :-1] |= need[:, 1:]
    if h > 1:
        need[1:, :] |= need[:-1, :]
        need[:-1, :] |= need[1:, :]
    return need


_ORDERED_VIEWS_CACHE: dict[tuple[int, int], tuple] = {}


def _ordered_views():
    key = (VIEW_AZIMUTH_STEP, VIEW_ELEVATION)
    hit = _ORDERED_VIEWS_CACHE.get(key)
    if hit is not None:
        return hit[0]
    import numpy as np

    views = []
    for d in _view_directions():
        d_arr = np.array(d)
        up = np.array([0.0, 1.0, 0.0]) if abs(d_arr[1]) < 0.99 else np.array([0.0, 0.0, 1.0])
        right = np.cross(up, d_arr)
        right /= np.linalg.norm(right)
        views.append((d_arr, right, np.cross(d_arr, right)))
    # Run cardinal views (top + axis-aligned 0/90/180/270) first to eliminate most probes early.
    cardinal = [
        i
        for i, (dv, _, _) in enumerate(views)
        if abs(dv[1]) > 0.99 or (abs(dv[1]) < 1e-6 and (abs(dv[0]) < 1e-6 or abs(dv[2]) < 1e-6))
    ]
    cardinal_set = set(cardinal)
    ordered = [views[i] for i in cardinal] + [views[i] for i in range(len(views)) if i not in cardinal_set]
    axis_vecs, view_axes = _unique_signed_axes(ordered)
    _ORDERED_VIEWS_CACHE[key] = (ordered, axis_vecs, view_axes)
    return ordered


def _cached_ordered_views_and_axes():
    key = (VIEW_AZIMUTH_STEP, VIEW_ELEVATION)
    hit = _ORDERED_VIEWS_CACHE.get(key)
    if hit is None:
        _ordered_views()
        hit = _ORDERED_VIEWS_CACHE[key]
    return hit


_OCCLUDER_CACHE: dict = {}
_OCCLUDER_CACHE_MAX = 8
_OCC_TRI_CHUNK = 4096
_OCC_MIX1 = (
    0x9E3779B97F4A7C15,
    0xBF58476D1CE4E5B9,
    0x94D049BB133111EB,
    0xD6E8FEB86659FD93,
    0xA0761D6478BD642F,
    0xE7037ED1A0B428DB,
    0x8EBC6AF09C88C6E3,
    0x589965CC75374CC3,
    0x1D8E4E27C47D124F,
)
_OCC_MIX2 = (
    0xF1357AEA2E62A9C5,
    0xD1B54A32D192ED03,
    0x94D049BB133111EB,
    0x6C62272E07BB0142,
    0x2545F4914F6CDD1D,
    0xC4CEB9FE1A85EC53,
    0xFF51AFD7ED558CCD,
    0x4CF5AD432745937F,
    0x369DEA0F31A53F85,
)


def _occ_multiset_key(occ_c):
    """Order-independent 192-bit multiset fingerprint of triangle array (N, 3, 3) float64."""
    import numpy as np

    u = occ_c.view(np.uint64).reshape(-1, 9)
    with np.errstate(over="ignore"):
        h1 = np.zeros(len(u), dtype=np.uint64)
        h2 = np.zeros(len(u), dtype=np.uint64)
        for k in range(9):
            w = u[:, k] * np.uint64(_OCC_MIX1[k])
            w ^= w >> np.uint64(31)
            h1 += w
            h2 ^= w * np.uint64(_OCC_MIX2[k])
        h1 ^= h1 >> np.uint64(33)
        h1 *= np.uint64(0xFF51AFD7ED558CCD)
        h1 ^= h1 >> np.uint64(33)
        h2 ^= h2 >> np.uint64(30)
        h2 *= np.uint64(0xBF58476D1CE4E5B9)
        h2 ^= h2 >> np.uint64(27)
        s1 = int(h1.sum(dtype=np.uint64))
        s2 = int(h2.sum(dtype=np.uint64))
        xr = int(np.bitwise_xor.reduce(h1 ^ h2))
    return (len(u), s1, s2, xr, VIEW_PIXEL)


def _occluder_entry(occluders):
    """Cached per-occluder depth buffers per view (without retaining the multi-million-point
    surface cloud or projected axis arrays). Keyed by an order-independent multiset
    fingerprint so split_trim_art and damage.exposed._seen_zone_triangles share the same
    depth buffers even after subsection splitting reorders triangles."""
    import numpy as np

    if len(occluders) == 0:
        return None
    occ_c = np.ascontiguousarray(occluders, dtype=np.float64)
    key = _occ_multiset_key(occ_c)
    hit = _OCCLUDER_CACHE.get(key)
    if hit is not None:
        return hit
    entry = {
        "occ": occ_c,
        "views": {},  # view_idx -> (buffer (h, w), x0, x1, y0, y1, w, h)
    }
    if len(_OCCLUDER_CACHE) >= _OCCLUDER_CACHE_MAX:
        _OCCLUDER_CACHE.pop(next(iter(_OCCLUDER_CACHE)))
    _OCCLUDER_CACHE[key] = entry
    return entry


def _quant_axis_chunk(quant_cache, ax_proj, sf, idx: int, sign: float, origin: float, dim: int, inv_px: float):
    import numpy as np

    key = (idx, sign > 0.0, dim)
    q = quant_cache.get(key)
    if q is None:
        arr = ax_proj[idx]
        if sign > 0.0:
            np.subtract(arr, origin, out=sf)
        else:
            np.subtract(-origin, arr, out=sf)
        sf *= inv_px
        q = np.clip(sf.astype(np.int32), 0, dim - 1)
        quant_cache[key] = q
    return q


def _ensure_ax_minmax(entry: dict, axis_vecs) -> dict[int, tuple[float, float]]:
    """Compute exact sampled min/max along each unique axis by sampling only triangles
    near the vertex extrema along any axis (convex combinations stay within vertex bounds
    up to floating-point rounding, so non-extreme triangles cannot set any sampled extremum)."""
    import numpy as np

    minmax = entry.get("ax_minmax")
    if minmax is not None:
        return minmax
    occ_c = entry["occ"]
    n_tris = len(occ_c)
    if n_tris == 0:
        minmax = dict.fromkeys(range(len(axis_vecs)), (math.inf, -math.inf))
        entry["ax_minmax"] = minmax
        return minmax
    verts = occ_c.reshape(-1, 3)
    vcols = (verts[:, 0], verts[:, 1], verts[:, 2])
    extreme = np.zeros(n_tris, dtype=bool)
    oblique_idx = [
        i
        for i, v in enumerate(axis_vecs)
        if not (
            (abs(v[1]) < 1e-12 and abs(v[2]) < 1e-12)
            or (abs(v[0]) < 1e-12 and abs(v[2]) < 1e-12)
            or (abs(v[0]) < 1e-12 and abs(v[1]) < 1e-12)
        )
    ]
    oblique_proj = verts @ np.column_stack([axis_vecs[i] for i in oblique_idx]) if oblique_idx else None
    oblique_pos = {idx: pos for pos, idx in enumerate(oblique_idx)}
    for idx, vec in enumerate(axis_vecs):
        pos = oblique_pos.get(idx)
        vp = oblique_proj[:, pos] if pos is not None else _project_axis(verts, vcols, vec)
        gmin = float(vp.min())
        gmax = float(vp.max())
        tol = 1e-12 * max(1.0, abs(gmin), abs(gmax))
        hit_v = np.flatnonzero((vp <= gmin + tol) | (vp >= gmax - tol))
        if len(hit_v):
            extreme[hit_v // 3] = True
    ext_tris = occ_c[extreme] if extreme.any() else occ_c
    lo = [math.inf] * len(axis_vecs)
    hi = [-math.inf] * len(axis_vecs)
    for start in range(0, len(ext_tris), _OCC_TRI_CHUNK):
        pts = _surface_points(ext_tris[start : start + _OCC_TRI_CHUNK], VIEW_PIXEL * 0.7)
        if not len(pts):
            continue
        pcols = (pts[:, 0], pts[:, 1], pts[:, 2])
        for idx, vec in enumerate(axis_vecs):
            p = _project_axis(pts, pcols, vec)
            pmin, pmax = float(p.min()), float(p.max())
            lo[idx] = min(lo[idx], pmin)
            hi[idx] = max(hi[idx], pmax)
    minmax = {idx: (lo[idx], hi[idx]) for idx in range(len(axis_vecs))}
    entry["ax_minmax"] = minmax
    return minmax


def _fill_occ_views(entry: dict, view_indices: list[int], view_axes, axis_vecs, inv_px: float) -> None:
    """Populate `entry["views"][vi]` for all `vi` in `view_indices` by streaming
    `_surface_points` in bounded triangle chunks (keeping peak RAM in the tens of MiB
    and hot in L3 cache instead of retaining hundreds of MiB of point projections)."""
    import numpy as np

    todo = [vi for vi in view_indices if vi not in entry["views"]]
    if not todo:
        return
    occ_c = entry["occ"]
    needed_axes = {idx for vi in todo for idx, _ in view_axes[vi]}
    ax_minmax = _ensure_ax_minmax(entry, axis_vecs)
    buffers: dict[int, tuple] = {}
    for vi in todo:
        (di, sd), (ri, sr), (ui, su) = view_axes[vi]
        rx_min, rx_max = ax_minmax[ri]
        uy_min, uy_max = ax_minmax[ui]
        x0, x1 = (rx_min, rx_max) if sr > 0.0 else (-rx_max, -rx_min)
        y0, y1 = (uy_min, uy_max) if su > 0.0 else (-uy_max, -uy_min)
        w = int((x1 - x0) * inv_px) + 1
        h = int((y1 - y0) * inv_px) + 1
        buffers[vi] = (np.full(w * h, np.inf), x0, x1, y0, y1, w, h, di, sd, ri, sr, ui, su)

    from dsfforza import _accel

    if not _accel.trim_fill_views(occ_c, VIEW_PIXEL * 0.7, inv_px, axis_vecs, [buffers[vi] for vi in todo]):
        for start in range(0, len(occ_c), _OCC_TRI_CHUNK):
            pts = _surface_points(occ_c[start : start + _OCC_TRI_CHUNK], VIEW_PIXEL * 0.7)
            if not len(pts):
                continue
            pcols = (pts[:, 0], pts[:, 1], pts[:, 2])
            ax_proj = {idx: _project_axis(pts, pcols, axis_vecs[idx]) for idx in needed_axes}
            sf = np.empty(len(pts), dtype=np.float64)
            flat = np.empty(len(pts), dtype=np.int32)
            quant_cache: dict[tuple[int, bool, int], np.ndarray] = {}
            for vi in todo:
                buf, x0, _x1, y0, _y1, w, h, di, sd, ri, sr, ui, su = buffers[vi]
                ix = _quant_axis_chunk(quant_cache, ax_proj, sf, ri, sr, x0, w, inv_px)
                iy = _quant_axis_chunk(quant_cache, ax_proj, sf, ui, su, y0, h, inv_px)
                np.multiply(iy, np.int32(w), out=flat)
                flat += ix
                dz = ax_proj[di]
                if sd > 0.0:
                    np.negative(dz, out=sf)
                    np.minimum.at(buf, flat, sf)
                else:
                    np.minimum.at(buf, flat, dz)
    for vi in todo:
        buf, x0, x1, y0, y1, w, h = buffers[vi][:7]
        entry["views"][vi] = (buf.reshape(h, w), x0, x1, y0, y1, w, h)


def _occ_view_buffer(entry: dict, vi: int, view_axes, axis_vecs, inv_px: float, batch_views: list[int] | None = None):
    hit = entry["views"].get(vi)
    if hit is not None:
        return hit
    if batch_views is not None:
        todo = [v for v in batch_views if v not in entry["views"]]
        if vi not in todo:
            todo.append(vi)
    else:
        todo = [vi]
    _fill_occ_views(entry, todo, view_axes, axis_vecs, inv_px)
    return entry["views"][vi]


def _sample_with_hole_fill(buffer, py, px):
    import numpy as np

    h, w = buffer.shape
    b = buffer[py, px]
    holes = np.isinf(b)
    if holes.any():
        hy, hx = py[holes], px[holes]
        near = np.full(len(hy), np.inf)
        for dy in (-1, 0, 1):
            ny = np.clip(hy + dy, 0, h - 1)
            for dx in (-1, 0, 1):
                nx = np.clip(hx + dx, 0, w - 1)
                np.minimum(near, buffer[ny, nx], out=near)
        b = b.copy()
        b[holes] = near
    return b


def _tris_overlapping_need(occ_c, need, x0: float, y0: float, inv_px: float, rx_ax, uy_ax):
    """Return the subset of `occ_c` whose padded 2D vertex bbox overlaps `need`."""
    import numpy as np

    h, w = need.shape
    cs = np.zeros((h + 1, w + 1), dtype=np.int32)
    np.cumsum(need, axis=0, out=cs[1:, 1:])
    np.cumsum(cs[1:, 1:], axis=1, out=cs[1:, 1:])
    occ_v = occ_c.reshape(-1, 3)
    vcols = (occ_v[:, 0], occ_v[:, 1], occ_v[:, 2])
    r_vec, sr = rx_ax
    u_vec, su = uy_ax
    vr = _project_axis(occ_v, vcols, r_vec).reshape(-1, 3)
    vu = _project_axis(occ_v, vcols, u_vec).reshape(-1, 3)
    vx_min, vx_max = (vr.min(axis=1), vr.max(axis=1)) if sr > 0.0 else (-vr.max(axis=1), -vr.min(axis=1))
    vy_min, vy_max = (vu.min(axis=1), vu.max(axis=1)) if su > 0.0 else (-vu.max(axis=1), -vu.min(axis=1))
    tx0 = np.clip(np.floor((vx_min - x0) * inv_px).astype(np.int32) - 1, 0, w - 1)
    tx1 = np.clip(np.ceil((vx_max - x0) * inv_px).astype(np.int32) + 1, 0, w - 1)
    ty0 = np.clip(np.floor((vy_min - y0) * inv_px).astype(np.int32) - 1, 0, h - 1)
    ty1 = np.clip(np.ceil((vy_max - y0) * inv_px).astype(np.int32) + 1, 0, h - 1)
    overlaps = cs[ty1 + 1, tx1 + 1] - cs[ty0, tx1 + 1] - cs[ty1 + 1, tx0] + cs[ty0, tx0] > 0
    return occ_c[overlaps]


def _seen_fallback_view(occ_entry, extra_pts, probes_todo, basis_t, view_ax, axis_vecs, inv_px):
    """Streaming fallback when `extra_pts` extends outside the cached occluder bbox."""
    import numpy as np

    (di, sd), (ri, sr), (ui, su) = view_ax
    ecols = (extra_pts[:, 0], extra_pts[:, 1], extra_pts[:, 2])
    er = _project_axis(extra_pts, ecols, axis_vecs[ri])
    eu = _project_axis(extra_pts, ecols, axis_vecs[ui])
    ed = _project_axis(extra_pts, ecols, axis_vecs[di])
    ex = er if sr > 0.0 else -er
    ey = eu if su > 0.0 else -eu
    ez = -ed if sd > 0.0 else ed
    x0, x1 = float(ex.min()), float(ex.max())
    y0, y1 = float(ey.min()), float(ey.max())
    occ_c = occ_entry["occ"] if occ_entry is not None else None
    if occ_c is not None and len(occ_c):
        ax_minmax = _ensure_ax_minmax(occ_entry, axis_vecs)
        rx_min, rx_max = ax_minmax[ri]
        uy_min, uy_max = ax_minmax[ui]
        ox0, ox1 = (rx_min, rx_max) if sr > 0.0 else (-rx_max, -rx_min)
        oy0, oy1 = (uy_min, uy_max) if su > 0.0 else (-uy_max, -uy_min)
        x0, x1 = min(x0, ox0), max(x1, ox1)
        y0, y1 = min(y0, oy0), max(y1, oy1)
    w = int((x1 - x0) * inv_px) + 1
    h = int((y1 - y0) * inv_px) + 1
    pp = probes_todo @ basis_t
    px = np.clip(((pp[:, 0] - x0) * inv_px).astype(np.int32), 0, w - 1)
    py = np.clip(((pp[:, 1] - y0) * inv_px).astype(np.int32), 0, h - 1)
    need = _need_mask(h, w, px, py)
    need_flat = need.reshape(-1)
    # Pixels outside the 3x3 probe neighborhood (`need`) are never sampled; filling them
    # with -inf lets trim_fill_views's 4x4 Hi-Z skip all non-needed tiles in O(1).
    buf = np.full(w * h, -np.inf)
    buf[need_flat] = np.inf
    eix = np.clip(((ex - x0) * inv_px).astype(np.int32), 0, w - 1)
    eiy = np.clip(((ey - y0) * inv_px).astype(np.int32), 0, h - 1)
    eflat = eiy * np.int32(w) + eix
    ekeep = need_flat[eflat]
    if ekeep.any():
        np.minimum.at(buf, eflat[ekeep], ez[ekeep])
    if occ_c is not None and len(occ_c):
        occ_need = _tris_overlapping_need(occ_c, need, x0, y0, inv_px, (axis_vecs[ri], sr), (axis_vecs[ui], su))
        if len(occ_need):
            from dsfforza import _accel

            view_axes_local = [axis_vecs[di], axis_vecs[ri], axis_vecs[ui]]
            view_spec = [(buf, x0, x1, y0, y1, w, h, 0, sd, 1, sr, 2, su)]
            if not _accel.trim_fill_views(occ_need, VIEW_PIXEL * 0.7, inv_px, view_axes_local, view_spec):
                for start in range(0, len(occ_need), _OCC_TRI_CHUNK):
                    pts = _surface_points(occ_need[start : start + _OCC_TRI_CHUNK], VIEW_PIXEL * 0.7)
                    if not len(pts):
                        continue
                    pcols = (pts[:, 0], pts[:, 1], pts[:, 2])
                    rx = _project_axis(pts, pcols, axis_vecs[ri])
                    uy = _project_axis(pts, pcols, axis_vecs[ui])
                    ix = np.clip(((rx - x0) * inv_px if sr > 0.0 else (-x0 - rx) * inv_px).astype(np.int32), 0, w - 1)
                    iy = np.clip(((uy - y0) * inv_px if su > 0.0 else (-y0 - uy) * inv_px).astype(np.int32), 0, h - 1)
                    flat = iy * np.int32(w) + ix
                    keep = need_flat[flat]
                    if keep.any():
                        dz = _project_axis(pts, pcols, axis_vecs[di])[keep]
                        np.minimum.at(buf, flat[keep], -dz if sd > 0.0 else dz)
    return -pp[:, 2], _sample_with_hole_fill(buf.reshape(h, w), py, px)


def _try_direct_extra_view(
    occ_entry,
    vi: int,
    d,
    right,
    up,
    basis_t,
    view_ax,
    view_axes,
    axis_vecs,
    cand_verts,
    extra_occ_c,
    extra_occ_verts,
    probes_todo,
    inv_px: float,
    batch_views: list[int] | None = None,
):
    """Evaluate one view directly via `_accel.trim_fill_views` when `extra_occ_c` + `cand_verts`
    lie strictly inside `occ_entry`'s own view bbox (avoiding `_surface_points(extra_occ_c)`)."""
    import numpy as np

    from dsfforza import _accel

    cv_p = cand_verts @ basis_t
    ev_p = extra_occ_verts @ basis_t
    ev_x0, ev_x1 = float(ev_p[:, 0].min()), float(ev_p[:, 0].max())
    ev_y0, ev_y1 = float(ev_p[:, 1].min()), float(ev_p[:, 1].max())
    vx0 = min(float(cv_p[:, 0].min()), ev_x0)
    vx1 = max(float(cv_p[:, 0].max()), ev_x1)
    vy0 = min(float(cv_p[:, 1].min()), ev_y0)
    vy1 = max(float(cv_p[:, 1].max()), ev_y1)
    ax_minmax = _ensure_ax_minmax(occ_entry, axis_vecs)
    (_di, _sd), (ri, sr), (ui, su) = view_ax
    rx_min, rx_max = ax_minmax[ri]
    uy_min, uy_max = ax_minmax[ui]
    ox0, ox1 = (rx_min, rx_max) if sr > 0.0 else (-rx_max, -rx_min)
    oy0, oy1 = (uy_min, uy_max) if su > 0.0 else (-uy_max, -uy_min)
    if not (vx0 - 1e-9 >= ox0 and vx1 + 1e-9 <= ox1 and vy0 - 1e-9 >= oy0 and vy1 + 1e-9 <= oy1):
        return None
    occ_buf, x0, x1, y0, y1, w, h = _occ_view_buffer(occ_entry, vi, view_axes, axis_vecs, inv_px, batch_views)
    pp = probes_todo @ basis_t
    px = np.clip(((pp[:, 0] - x0) * inv_px).astype(np.int32), 0, w - 1)
    py = np.clip(((pp[:, 1] - y0) * inv_px).astype(np.int32), 0, h - 1)
    p_depth = -pp[:, 2]
    b_occ = _sample_with_hole_fill(occ_buf, py, px)
    may_see = p_depth <= b_occ + VIEW_SLACK
    if not np.any(may_see):
        return p_depth, b_occ
    # Check if extra_occ_c's 2D bbox (padded by +-1 px for 3x3 hole fill) overlaps any may_see probe.
    px_ms = px[may_see]
    py_ms = py[may_see]
    ex_lo = int(math.floor((ev_x0 - x0) * inv_px)) - 1
    ex_hi = int(math.ceil((ev_x1 - x0) * inv_px)) + 1
    ey_lo = int(math.floor((ev_y0 - y0) * inv_px)) - 1
    ey_hi = int(math.ceil((ev_y1 - y0) * inv_px)) + 1
    extra_hits = bool(np.any((px_ms >= ex_lo) & (px_ms <= ex_hi) & (py_ms >= ey_lo) & (py_ms <= ey_hi)))
    buf = occ_buf.copy()
    if extra_hits:
        view_spec = [(buf.ravel(), x0, x1, y0, y1, w, h, 0, 1.0, 1, 1.0, 2, 1.0)]
        if not _accel.trim_fill_views(extra_occ_c, VIEW_PIXEL * 0.7, inv_px, [d, right, up], view_spec):
            return None
    cix = np.clip(((cv_p[:, 0] - x0) * inv_px).astype(np.int32), 0, w - 1)
    ciy = np.clip(((cv_p[:, 1] - y0) * inv_px).astype(np.int32), 0, h - 1)
    np.minimum.at(buf.ravel(), ciy * np.int32(w) + cix, -cv_p[:, 2])
    return p_depth, _sample_with_hole_fill(buf, py, px)


def _fill_need_views_fallback(tris, view_specs, axis_vecs, inv_px: float):
    """Pure-Python streaming fallback for need-masked views when `_accel` is disabled."""
    import numpy as np

    needed_axes = {idx for spec in view_specs for idx in (spec[7], spec[9], spec[11])}
    for start in range(0, len(tris), _OCC_TRI_CHUNK):
        pts = _surface_points(tris[start : start + _OCC_TRI_CHUNK], VIEW_PIXEL * 0.7)
        if not len(pts):
            continue
        pcols = (pts[:, 0], pts[:, 1], pts[:, 2])
        ax_proj = {idx: _project_axis(pts, pcols, axis_vecs[idx]) for idx in needed_axes}
        for buf, x0, _x1, y0, _y1, w, h, di, sd, ri, sr, ui, su in view_specs:
            rx = ax_proj[ri]
            uy = ax_proj[ui]
            ix = np.clip(((rx - x0) * inv_px if sr > 0.0 else (-x0 - rx) * inv_px).astype(np.int32), 0, w - 1)
            iy = np.clip(((uy - y0) * inv_px if su > 0.0 else (-y0 - uy) * inv_px).astype(np.int32), 0, h - 1)
            flat = iy * np.int32(w) + ix
            dz = ax_proj[di]
            np.minimum.at(buf, flat, -dz if sd > 0.0 else dz)


def _seen_axis_bounds(cand_verts, occ_minmax, extra_occ_c, axis_vecs):
    cv_cols = (cand_verts[:, 0], cand_verts[:, 1], cand_verts[:, 2])
    cv_proj = [_project_axis(cand_verts, cv_cols, vec) for vec in axis_vecs]
    ax_lo = [float(p.min()) for p in cv_proj]
    ax_hi = [float(p.max()) for p in cv_proj]
    n_ax = len(axis_vecs)
    if occ_minmax is not None:
        for ai in range(n_ax):
            olo, ohi = occ_minmax[ai]
            ax_lo[ai] = min(ax_lo[ai], olo)
            ax_hi[ai] = max(ax_hi[ai], ohi)
    lo_ext = [False] * n_ax
    hi_ext = [False] * n_ax
    if extra_occ_c is not None:
        ev = extra_occ_c.reshape(-1, 3)
        ev_cols = (ev[:, 0], ev[:, 1], ev[:, 2])
        needs_extra_sample = False
        for ai, vec in enumerate(axis_vecs):
            ep = _project_axis(ev, ev_cols, vec)
            elo, ehi = float(ep.min()), float(ep.max())
            if elo < ax_lo[ai] - 1e-9:
                lo_ext[ai] = True
                needs_extra_sample = True
            elif elo < ax_lo[ai] + 1e-9:
                needs_extra_sample = True
            if ehi > ax_hi[ai] + 1e-9:
                hi_ext[ai] = True
                needs_extra_sample = True
            elif ehi > ax_hi[ai] - 1e-9:
                needs_extra_sample = True
        if needs_extra_sample:
            epts = _surface_points(extra_occ_c, VIEW_PIXEL * 0.7)
            if len(epts):
                ep_cols = (epts[:, 0], epts[:, 1], epts[:, 2])
                for ai, vec in enumerate(axis_vecs):
                    ep = _project_axis(epts, ep_cols, vec)
                    ax_lo[ai] = min(ax_lo[ai], float(ep.min()))
                    ax_hi[ai] = max(ax_hi[ai], float(ep.max()))
    return cv_proj, ax_lo, ax_hi, lo_ext, hi_ext


def _init_need_buf(h: int, w: int, px, py, *, build_mask: bool):
    import numpy as np

    if build_mask or len(px) * 16 >= h * w:
        need = _need_mask(h, w, px, py)
        buf = np.full(w * h, -np.inf)
        buf[need.reshape(-1)] = np.inf
        return buf, need
    buf = np.full(w * h, -np.inf)
    w_i = np.int32(w)
    for dy in (-1, 0, 1):
        ny = np.clip(py + dy, 0, h - 1) * w_i
        for dx in (-1, 0, 1):
            buf[ny + np.clip(px + dx, 0, w - 1)] = np.inf
    return buf, None


def _seen_eval_batch(
    batch,
    probes_todo,
    n_probes: int,
    view_axes,
    axis_vecs,
    cv_proj,
    ax_lo,
    ax_hi,
    inv_px: float,
    occ_c,
    extra_occ_c,
    all_occ,
    lo_ext,
    hi_ext,
):
    import numpy as np

    from dsfforza import _accel

    pt_cols = (probes_todo[:, 0], probes_todo[:, 1], probes_todo[:, 2])
    needed_axes = {idx for vi in batch for idx, _ in view_axes[vi]}
    pt_proj = {ai: _project_axis(probes_todo, pt_cols, axis_vecs[ai]) for ai in needed_axes}

    batched_specs = []
    shifted_items = []
    view_meta = []
    has_occ = occ_c is not None and len(occ_c) > 0
    for vi in batch:
        (di, sd), (ri, sr), (ui, su) = view_axes[vi]
        rx_min, rx_max = ax_lo[ri], ax_hi[ri]
        uy_min, uy_max = ax_lo[ui], ax_hi[ui]
        x0, x1 = (rx_min, rx_max) if sr > 0.0 else (-rx_max, -rx_min)
        y0, y1 = (uy_min, uy_max) if su > 0.0 else (-uy_max, -uy_min)
        w = int((x1 - x0) * inv_px) + 1
        h = int((y1 - y0) * inv_px) + 1
        pr, pu, pd = pt_proj[ri], pt_proj[ui], pt_proj[di]
        px = np.clip(((pr - x0) * inv_px if sr > 0.0 else (-x0 - pr) * inv_px).astype(np.int32), 0, w - 1)
        py = np.clip(((pu - y0) * inv_px if su > 0.0 else (-y0 - pu) * inv_px).astype(np.int32), 0, h - 1)
        p_depth = -pd if sd > 0.0 else pd
        lo_shifted = has_occ and ((lo_ext[ri] if sr > 0.0 else hi_ext[ri]) or (lo_ext[ui] if su > 0.0 else hi_ext[ui]))
        buf, need = _init_need_buf(h, w, px, py, build_mask=lo_shifted)
        cr, cu, cd = cv_proj[ri], cv_proj[ui], cv_proj[di]
        cix = np.clip(((cr - x0) * inv_px if sr > 0.0 else (-x0 - cr) * inv_px).astype(np.int32), 0, w - 1)
        ciy = np.clip(((cu - y0) * inv_px if su > 0.0 else (-y0 - cu) * inv_px).astype(np.int32), 0, h - 1)
        cflat = ciy * np.int32(w) + cix
        ckeep = need.reshape(-1)[cflat] if need is not None else np.isposinf(buf[cflat])
        if ckeep.any():
            np.minimum.at(buf, cflat[ckeep], -cd[ckeep] if sd > 0.0 else cd[ckeep])
        spec = (buf, x0, x1, y0, y1, w, h, di, sd, ri, sr, ui, su)
        if lo_shifted:
            shifted_items.append((spec, need, x0, y0, ri, sr, ui, su))
        else:
            batched_specs.append(spec)
        view_meta.append((buf, h, w, py, px, p_depth))

    if (
        batched_specs
        and all_occ is not None
        and not _accel.trim_fill_views(all_occ, VIEW_PIXEL * 0.7, inv_px, axis_vecs, batched_specs)
    ):
        _fill_need_views_fallback(all_occ, batched_specs, axis_vecs, inv_px)
    for spec, need_m, x0_m, y0_m, ri_m, sr_m, ui_m, su_m in shifted_items:
        occ_need = _tris_overlapping_need(
            occ_c, need_m, x0_m, y0_m, inv_px, (axis_vecs[ri_m], sr_m), (axis_vecs[ui_m], su_m)
        )
        tris_v = np.concatenate((occ_need, extra_occ_c), axis=0) if len(occ_need) else extra_occ_c
        if len(tris_v) and not _accel.trim_fill_views(tris_v, VIEW_PIXEL * 0.7, inv_px, axis_vecs, [spec]):
            _fill_need_views_fallback(tris_v, [spec], axis_vecs, inv_px)

    batch_seen = np.zeros(len(probes_todo) // n_probes, dtype=bool)
    for buf, h, w, py, px, p_depth in view_meta:
        b = _sample_with_hole_fill(buf.reshape(h, w), py, px)
        visible = p_depth <= b + VIEW_SLACK
        batch_seen |= visible.reshape(-1, n_probes).any(1)
    return batch_seen


def seen_from_outside(occluders, candidates, extra_occluders=None):
    """For each candidate triangle (array (n, 3, 3), Forza space), whether a point
    of it (centroid, or a corner pulled a quarter of the way in) is in front of or
    within VIEW_SLACK of what an orthographic depth buffer of `occluders` (array
    (m, 3, 3), the candidates among them) shows, from any of the views of
    _view_directions. `extra_occluders` (optional (k, 3, 3)) are combined with
    `occluders` without perturbing `occluders`'s cached depth buffers."""
    import numpy as np

    if len(candidates) == 0:
        return np.zeros(0, bool)
    centroid = candidates.mean(1, keepdims=True)
    probes = np.concatenate([centroid, candidates + (centroid - candidates) * 0.25], axis=1)  # (n, 4, 3)
    seen = np.zeros(len(candidates), bool)
    ordered_views, axis_vecs, view_axes = _cached_ordered_views_and_axes()
    cand_verts = np.ascontiguousarray(candidates.reshape(-1, 3), dtype=np.float64)
    has_extra_occ = extra_occluders is not None and len(extra_occluders) > 0
    extra_occ_c = np.ascontiguousarray(extra_occluders, dtype=np.float64) if has_extra_occ else None
    inv_px = 1.0 / VIEW_PIXEL
    occ_entry = _occluder_entry(occluders)
    occ_c = occ_entry["occ"] if occ_entry is not None else None
    occ_minmax = _ensure_ax_minmax(occ_entry, axis_vecs) if occ_entry is not None else None
    cv_proj, ax_lo, ax_hi, lo_ext, hi_ext = _seen_axis_bounds(cand_verts, occ_minmax, extra_occ_c, axis_vecs)

    if occ_c is not None and len(occ_c) and has_extra_occ:
        all_occ = np.concatenate((occ_c, extra_occ_c), axis=0)
    elif occ_c is not None and len(occ_c):
        all_occ = occ_c
    elif has_extra_occ:
        all_occ = extra_occ_c
    else:
        all_occ = None

    # 2 progressive batches: 5 cardinal views [0..4], then 12 oblique views [5..16].
    n_views = len(ordered_views)
    for batch in (list(range(min(5, n_views))), list(range(5, n_views))):
        if not batch:
            continue
        todo = ~seen
        if not todo.any():
            break
        todo_idx = np.flatnonzero(todo)
        seen[todo_idx] = _seen_eval_batch(
            batch,
            probes[todo_idx].reshape(-1, 3),
            probes.shape[1],
            view_axes,
            axis_vecs,
            cv_proj,
            ax_lo,
            ax_hi,
            inv_px,
            occ_c,
            extra_occ_c,
            all_occ,
            lo_ext,
            hi_ext,
        )
    return seen


def _try_cached_occ_view(
    occ_entry,
    vi: int,
    view_ax,
    view_axes,
    axis_vecs,
    ep_x0: float,
    ep_x1: float,
    ep_y0: float,
    ep_y1: float,
    inv_px: float,
    batch_views: list[int] | None = None,
):
    hit = occ_entry["views"].get(vi)
    if hit is not None:
        occ_buf, x0, x1, y0, y1, w, h = hit
        if ep_x0 < x0 or ep_y0 < y0:
            return None
        return _pad_occ_view_for_extra(occ_buf, x0, x1, y0, y1, w, h, ep_x1, ep_y1, inv_px)
    ax_minmax = _ensure_ax_minmax(occ_entry, axis_vecs)
    (_di, _sd), (ri, sr), (ui, su) = view_ax
    rx_min, rx_max = ax_minmax[ri]
    uy_min, uy_max = ax_minmax[ui]
    ox0 = rx_min if sr > 0.0 else -rx_max
    oy0 = uy_min if su > 0.0 else -uy_max
    if ep_x0 < ox0 or ep_y0 < oy0:
        return None
    occ_buf, x0, x1, y0, y1, w, h = _occ_view_buffer(occ_entry, vi, view_axes, axis_vecs, inv_px, batch_views)
    return _pad_occ_view_for_extra(occ_buf, x0, x1, y0, y1, w, h, ep_x1, ep_y1, inv_px)


def _pad_occ_view_for_extra(
    occ_buf, x0: float, x1: float, y0: float, y1: float, w: int, h: int, ep_x1: float, ep_y1: float, inv_px: float
):
    import numpy as np

    if ep_x1 > x1 or ep_y1 > y1:
        x1 = max(x1, ep_x1)
        y1 = max(y1, ep_y1)
        nw = int((x1 - x0) * inv_px) + 1
        nh = int((y1 - y0) * inv_px) + 1
        padded = np.full((nh, nw), np.inf)
        padded[:h, :w] = occ_buf
        return padded, x0, x1, y0, y1, nw, nh
    return occ_buf, x0, x1, y0, y1, w, h


def _is_dynamic_section(name: str) -> bool:
    """Sections moved or added between split_trim_art and split_exposed (steering wheel, plates)."""
    return name == "steering_wheel" or "_plate_" in name


def lod_triangles_split(sections, lod):
    """(static_tris, dynamic_tris) of lod_triangles(sections, lod), split so the unchanged
    static body keeps its cached depth buffers across split_trim_art and split_exposed."""
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    static, dynamic = [], []
    for section in sections:
        dst = dynamic if _is_dynamic_section(section.name) else static
        for sub in section.subsections:
            if sub.lod != lod or fm.classify(sub.material)[0] in (fm.GLASS, fm.SKIP):
                continue
            tris = sub_tri_array(sub)
            if len(tris):
                dst.append(pool_arrays(section.vertices_for(sub))[0][tris])
    empty = np.zeros((0, 3, 3), dtype=np.float64)
    return (np.concatenate(static) if static else empty), (np.concatenate(dynamic) if dynamic else empty)


def lod_triangles(sections, lod):
    """Every triangle at `lod` that hides what lies behind it (all but glass and
    skipped techniques), as an array (n, 3, 3)."""
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    out = []
    for section in sections:
        for sub in section.subsections:
            if sub.lod != lod or fm.classify(sub.material)[0] in (fm.GLASS, fm.SKIP):
                continue
            tris = sub_tri_array(sub)
            if len(tris):
                out.append(pool_arrays(section.vertices_for(sub))[0][tris])
    return np.concatenate(out) if out else np.zeros((0, 3, 3))


_SPLIT_TRIM_CACHE: dict = {}
_SPLIT_TRIM_CACHE_MAX = 8


def _split_trim_key(sections, atlases, lods, settings, native):
    car_dir = getattr(atlases, "car_dir", None)
    if car_dir is None or settings is not None:
        return None
    if not isinstance(atlases, fm.AtlasCache):
        return None
    sec_ids = tuple(
        (id(s), tuple((id(u), len(u.indices) if u.indices is not None else -1) for u in s.subsections))
        for s in sections
    )
    lod_key = frozenset(lods) if lods is not None else None
    return (str(car_dir), getattr(atlases, "lod0", False), sec_ids, lod_key, frozenset(native))


def split_trim_art(sections, atlases: fm.AtlasCache, lods=None, settings: dict | None = None, *, native=()):
    """Sections with every trim triangle that classify_charts sends off the shared
    trim and that is seen from outside (seen_from_outside) moved into a subsection
    of its own at the same LOD with the same UV transform: ART_TECHNIQUE (a picture),
    DETAIL_TECHNIQUE (a dark picture), GREY_TECHNIQUE (one flat colour that isn't the
    shared trim's) or GLOSS_TECHNIQUE (a flat shared-trim colour with Forza's gloss),
    named with the technique's texel scale (fm.with_scale; `settings`: the car's
    ShaderSettings, read from the atlases' folder when None) and its source technique
    (fm.with_source). The other triangles keep theirs. Only the textured and swatch
    subsections of BASE_RGB_TRIMS and GLOSS_ATLAS_FALLBACK on nodamage at `lods` (None: all).
    Unchanged sections are returned as they are. Report: per section/technique, the
    triangles moved, how many of them as detail, grey and gloss, and their area (m2)."""
    import numpy as np

    from dsfforza.convert import dsf_materials

    cache_key = _split_trim_key(sections, atlases, lods, settings, native)
    if cache_key is not None:
        hit = _SPLIT_TRIM_CACHE.get(cache_key)
        if (
            hit is not None
            and len(hit[0]) == len(sections)
            and all(a is b for a, b in zip(hit[0], sections, strict=True))
        ):
            _SPLIT_TRIM_CACHE[cache_key] = _SPLIT_TRIM_CACHE.pop(cache_key)
            return list(hit[1]), {k: dict(v) for k, v in hit[2].items()}

    car_dir = getattr(atlases, "car_dir", None)
    fm4 = car_dir is not None and dsf_materials.fm4_car(car_dir)
    if settings is None:
        try:
            settings = fm.shader_settings(car_dir) if car_dir is not None else {}
        except OSError:
            settings = {}
    images = {}
    # (section index, subsection index) -> (family, scale, [triangle index], np.ndarray (M,3,3), {triangle index: class})
    found: dict = {}
    for si, section in enumerate(sections):
        for ui, sub in enumerate(section.subsections):
            if lods is not None and sub.lod not in lods:
                continue
            if sub.material.lower() in native:
                continue
            m = fm.resolve(section, sub)
            if m.role != fm.TRIM or m.kind not in ("textured", "swatch") or m.family != fm.NODAMAGE:
                continue
            if keeps_trim(sub.material):
                continue
            if m.family not in images:
                try:
                    width, height, rgba = atlases.get(m.family)
                except (FileNotFoundError, OSError):
                    images[m.family] = None
                else:
                    images[m.family] = np.frombuffer(rgba, dtype=np.uint8).reshape(height, width, 4)
            image = images[m.family]
            if image is None:
                continue
            scale = fm.texel_scale(settings, sub.material, fm4=fm4)
            height, width = image.shape[:2]
            pool = section.vertices_for(sub)
            t_arr = carbin.sub_tri_array(sub)
            every, offsets = triangles_texels(image, texel_points(m, pool, t_arr, width, height))
            # One colour per source swatch or deferred gloss subsection.
            swatch = m.kind == "swatch" or sub.material.lower() in GLOSS_ATLAS_FALLBACK
            charts = [list(range(len(t_arr)))] if swatch else uv_charts(pool, t_arr)
            classes = classify_charts(
                charts, every, offsets, scale, flat=swatch, glossy=has_gloss(settings, sub.material)
            )
            k_keep = [k for k, kind in enumerate(classes) if kind is not None]
            if k_keep:
                pos_arr = carbin.pool_arrays(pool)[0]
                found[(si, ui)] = (
                    m.family,
                    scale,
                    k_keep,
                    pos_arr[t_arr[np.asarray(k_keep, dtype=np.intp)]],
                    {k: classes[k] for k in k_keep},
                )
    if not found:
        res_out, res_rep = list(sections), {}
        if cache_key is not None:
            _SPLIT_TRIM_CACHE[cache_key] = (tuple(sections), tuple(res_out), res_rep)
            while len(_SPLIT_TRIM_CACHE) > _SPLIT_TRIM_CACHE_MAX:
                del _SPLIT_TRIM_CACHE[next(iter(_SPLIT_TRIM_CACHE))]
        return res_out, res_rep
    moved: dict = {}  # (si, ui) -> set of triangle indices
    for lod in sorted({sections[si].subsections[ui].lod for si, ui in found}):
        keys = [key for key in found if sections[key[0]].subsections[key[1]].lod == lod]
        candidates = np.concatenate([found[key][3] for key in keys], axis=0)
        static_occ, dyn_occ = lod_triangles_split(sections, lod)
        seen = seen_from_outside(static_occ, candidates, extra_occluders=dyn_occ)
        n = 0
        for key in keys:
            count = len(found[key][2])
            picked = {k for k, s in zip(found[key][2], seen[n : n + count]) if s}
            n += count
            if picked:
                moved[key] = picked
    out, report = [], {}
    for si, section in enumerate(sections):
        if not any(key[0] == si for key in moved):
            out.append(section)
            continue
        subs = []
        for ui, sub in enumerate(section.subsections):
            picked = moved.get((si, ui))
            if not picked:
                subs.append(sub)
                continue
            family, scale, _, _, kinds = found[(si, ui)]
            keep, parts = [], {}
            pool = section.vertices_for(sub)
            for k, tri in enumerate(sub.triangles()):
                if k not in picked:
                    keep += tri
                    continue
                parts.setdefault(kinds[k], []).extend(tri)
            picked_arr = np.array(sorted(picked), dtype=np.intp)
            p_sub = carbin.pool_arrays(pool)[0][carbin.sub_tri_array(sub)[picked_arr]]
            e1_s, e2_s = p_sub[:, 1] - p_sub[:, 0], p_sub[:, 2] - p_sub[:, 0]
            cx = e1_s[:, 1] * e2_s[:, 2] - e1_s[:, 2] * e2_s[:, 1]
            cy = e1_s[:, 2] * e2_s[:, 0] - e1_s[:, 0] * e2_s[:, 2]
            cz = e1_s[:, 0] * e2_s[:, 1] - e1_s[:, 1] * e2_s[:, 0]
            area = float(0.5 * np.sqrt(cx * cx + cy * cy + cz * cz).sum())
            if keep:
                subs.append(dataclasses.replace(sub, index_type=4, indices=keep))
            # The textured classes keep the Forza technique they came from (its gloss).
            names = {
                ART: fm.with_source(fm.with_scale(ART_TECHNIQUE[family], scale), sub.material),
                DETAIL: fm.with_source(fm.with_scale(DETAIL_TECHNIQUE, scale), sub.material),
                GREY: fm.with_source(fm.with_scale(GREY_TECHNIQUE, scale), sub.material),
                GLOSS: fm.with_source(fm.with_scale(GLOSS_TECHNIQUE, scale), sub.material),
            }
            counts = dict.fromkeys(names, 0)
            for kind, name in names.items():
                for key in sorted(k for k in parts if k[0] == kind):
                    indices = parts[key]
                    subs.append(carbin.SubSection(name, sub.lod, 4, sub.uv_transform, indices))
                    counts[kind] += len(indices) // 3
            # conversion.convert still logs the legacy metal count.
            stats = report.setdefault(
                f"{section.name}/{sub.material}",
                {"triangles": 0, "metal": 0, "detail": 0, "grey": 0, "gloss": 0, "area": 0.0},
            )
            stats["triangles"] += sum(counts.values())
            stats["detail"] += counts[DETAIL]
            stats["grey"] += counts[GREY]
            stats["gloss"] += counts[GLOSS]
            stats["area"] += area
        out.append(dataclasses.replace(section, subsections=subs))
    if cache_key is not None:
        _SPLIT_TRIM_CACHE[cache_key] = (tuple(sections), tuple(out), {k: dict(v) for k, v in report.items()})
        while len(_SPLIT_TRIM_CACHE) > _SPLIT_TRIM_CACHE_MAX:
            del _SPLIT_TRIM_CACHE[next(iter(_SPLIT_TRIM_CACHE))]
    return out, report
