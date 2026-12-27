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
import threading
from contextlib import contextmanager
from functools import lru_cache

from dsfforza.convert import _geom
from dsfforza.convert import forza_materials as fm
from dsfforza.formats import carbin

ART_TECHNIQUE = {fm.NODAMAGE: "dsf_trim_art", fm.LIGHTS: "dsf_trim_art_lights"}
# Body chart shaders sample baseSampler (tf0) RGB, the atlas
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
# Only these bindings can be baked independently of live paint or tint. RGB-only
# tfetch omits w (FH1 misc 0x86914, FM4 0x1a7ec). Frame multiplies by w on
# the straight-alpha path (0x8afd8 / 0x1cb68), as in trims.surface. The paint
# blends and defrost_lines belong to decals.TRIMS / CUTOUT even without trim_media.
# caliper and hub use alpha for caliperTintColor on separate brake meshes.
RGB_ONLY_TRIMS = frozenset(fm.TEXEL_PAINT_SCALE.keys() - {"caliper", "hub"} | {"rotor"})
PREMUL_ALPHA_TRIMS = frozenset({"frame"})
BASE_RGB_TRIMS = RGB_ONLY_TRIMS | PREMUL_ALPHA_TRIMS
# Confirmed-static (FH1/FM4 media/shaders/cars/shaders_v16.fxobj + Shared.zip):
# non-baseSampler trims with procedural/shared-map diffuse inputs and Phong specular:
# `rubber_trim` (FH1 0x89034, FM4 0x1c1a0) and `rubber_trim_2` (FH1 0x897a8) read
# `DiffuseColor` (Normal.xml 0.15 -> sRGB (38, 38, 38)); `bumper_frame` (FH1 0xd9050,
# FM4 0x3ad10) reads `BumperFrameSampler` (`bumper_frame.xds` Xenos PWL linear mean ->
# sRGB (97, 97, 97)). Complete builds render them via native exterior shaders (`trims.py` /
# `decals.py`); when shared trim media is absent in a cache-only build (`port_car.py`),
# emit a solid swatch in their derived Forza colour so exterior gloss is preserved without
# reading `nodamage.xds`.
PROCEDURAL_TRIMS = frozenset({"rubber_trim", "rubber_trim_2", "bumper_frame"})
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

# seen_from_outside: views around the car (azimuth step VIEW_AZIMUTH_STEP degrees)
# level and from VIEW_ELEVATION above, plus one from straight above; none from below.
# TODO(fit, #508): the discrete upper-hemisphere view direction grid is a sampling choice
# shared with damage.exposed, not derived from where DSF's cameras can be.
VIEW_AZIMUTH_STEP = 45
VIEW_ELEVATION = 35
# Self-occlusion tolerance (1 mm): matches damage.exposed.RAY_EPS (above carbin int16
# vertex rounding ~0.08 mm, well below panel clearances).
RAY_EPS = 1e-3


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
    """Class and cell of a chart's shader-evaluated RGB samples. A picture with
    the shared trim's mean gets the detail fallback priority in Texturing.plan.
    A swatch already has a single source colour in fm.resolve."""
    cell = dxt_cell(rgb.mean(0))
    if not flat and is_varying(rgb):
        return (DETAIL if cell == TRIM_CELL else ART), None
    return (None if cell == TRIM_CELL else GREY), cell


def uv_charts(pool, tris) -> list[list[int]]:
    """Group triangle indices by connected corners with identical position and UV0."""
    import numpy as np

    index = np.array(tris, dtype=np.int64).reshape(-1, 3)
    if not len(index):
        return []
    used, inverse = np.unique(index, return_inverse=True)
    pos_arr, _, uv0_arr, *_ = carbin.pool_arrays(pool)
    # One subsection uses one position decode and one UV transform. Split
    # normals can duplicate a corner, but adjacent u16 UV codes are distinct
    # sampler inputs (carbin._decode_pool, research/forza-materials.md, "Trim artwork").
    corners = np.column_stack((pos_arr[used], uv0_arr[used]))
    _, weld = np.unique(corners, axis=0, return_inverse=True)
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


@lru_cache(maxsize=fm.DECODED_KEEP)
def _chart_lut(scale: float, *, premultiply: bool):
    """Scale in linear light, rounding only once, even for scales above unity."""
    import numpy as np

    codes = np.arange(256)
    if not premultiply:
        return fm.scale_texels(codes, scale).astype(np.uint8)
    linear = fm.srgb_to_linear(codes / 255.0) * (codes[:, None] / 255.0)
    return np.rint(fm.linear_to_srgb(linear * scale) * 255).astype(np.uint8)


def chart_rgb(texels, scale: float, *, premultiply: bool):
    """RGB written by a body trim shader, using the scale stored on the material."""
    lut = _chart_lut(float(fm.scale_key(scale)), premultiply=premultiply)
    rgb = texels[..., :3]
    return lut[texels[..., 3:4], rgb] if premultiply else lut[rgb]


def classify_charts(
    charts, every, offsets, scale: float, *, premultiply: bool = False, flat: bool = False, glossy: bool = False
):
    """Pool sampled triangles by UV chart before deciding between a picture
    and a solid cell. Return (class, cell) per triangle, with None for shared trim."""
    import numpy as np

    # Empty footprints (non-finite UVs) stay on shared trim.
    rgb = chart_rgb(every, scale, premultiply=premultiply)
    sampled = np.diff(offsets) > 0
    classes = [None] * len(sampled)
    for chart in charts:
        keep = [k for k in chart if sampled[k]]
        if not keep:
            continue
        samples = np.concatenate([rgb[offsets[k] : offsets[k + 1]] for k in keep])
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


def procedural_trim_colour(
    technique: str,
    settings: dict[str, dict[str, float]],
) -> tuple[int, int, int, int]:
    """Derived sRGB RGBA for a `PROCEDURAL_TRIMS` shader (never samples `nodamage.xds`)."""
    from dsfforza.convert.cockpit.geometry import BUMPER_FRAME_COLOR, RUBBER_TRIM_COLOR

    name = technique.lower()
    if name == "bumper_frame":
        return BUMPER_FRAME_COLOR
    params = settings.get(name, {})
    rgb = tuple(params.get(f"DiffuseColor.{c}", d) for c, d in zip("rgb", RUBBER_TRIM_COLOR, strict=True))
    return tuple(max(0, min(255, round(c * 255))) for c in rgb) + (255,)


def _procedural_entry(section, sub, settings):
    t_arr = carbin.sub_tri_array(sub)
    if not len(t_arr):
        return None
    colour = procedural_trim_colour(sub.material, settings)
    cell = dxt_cell(colour[:3])
    if cell != TRIM_CELL:
        kind = GREY
    elif has_gloss(settings, sub.material):
        kind = GLOSS
    else:
        return None
    pos_arr = carbin.pool_arrays(section.vertices_for(sub))[0]
    k_keep = list(range(len(t_arr)))
    return (fm.NODAMAGE, 1.0, k_keep, pos_arr[t_arr], dict.fromkeys(k_keep, (kind, cell)), colour)


def keeps_trim(technique: str) -> bool:
    """Leave techniques outside the baked trim paths to their own materials."""
    name = technique.lower()
    return name not in BASE_RGB_TRIMS and name not in PROCEDURAL_TRIMS


def _view_directions():
    """Unit vectors from the car towards the cameras (Forza space, +y up)."""
    out = [(0.0, 1.0, 0.0)]
    for elevation in (0, VIEW_ELEVATION):
        e = math.radians(elevation)
        for k in range(0, 360, VIEW_AZIMUTH_STEP):
            a = math.radians(k)
            out.append((math.cos(e) * math.sin(a), math.sin(e), math.cos(e) * math.cos(a)))
    return out


@lru_cache(maxsize=1)
def _ordered_view_dirs():
    """Cardinal-first unit view directions (top + 0/90/180/270 level, then remaining)."""
    import numpy as np

    dirs = [np.array(d, dtype=np.float64) for d in _view_directions()]
    cardinal = [
        i
        for i, d in enumerate(dirs)
        if abs(d[1]) > 0.99 or (abs(d[1]) < 1e-6 and (abs(d[0]) < 1e-6 or abs(d[2]) < 1e-6))
    ]
    cardinal_set = set(cardinal)
    return tuple(dirs[i] for i in cardinal) + tuple(dirs[i] for i in range(len(dirs)) if i not in cardinal_set)


class _BvhEntry:
    """Ref-counted lease around a cached BVH handle so eviction/clear never closes an in-use handle."""

    __slots__ = ("_lock", "_refs", "bvh")

    def __init__(self, bvh) -> None:
        self.bvh = bvh
        self._lock = threading.Lock()
        self._refs = 1  # owned by the cache until retired

    def acquire(self) -> bool:
        """Increment refcount while still alive; returns False once reclaimed."""
        with self._lock:
            if self._refs <= 0:
                return False
            self._refs += 1
            return True

    def release(self) -> None:
        """Drop one reference and close the native handle once the last owner/reader finishes."""
        close_now = False
        with self._lock:
            if self._refs <= 0:
                return
            self._refs -= 1
            close_now = self._refs == 0
        if close_now and hasattr(self.bvh, "close"):
            self.bvh.close()

    def retire(self) -> None:
        """Release the cache's ownership reference (closes immediately iff no reader holds a lease)."""
        self.release()


class _BvhCache(dict):
    """Thread-safe dict of cached occluder BVHs with ref-counted native BodySkyBvh lifetimes."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._lock = threading.Lock()

    @staticmethod
    def _wrap(value) -> _BvhEntry:
        return value if isinstance(value, _BvhEntry) else _BvhEntry(value)

    @staticmethod
    def _retire_entry(entry) -> None:
        if isinstance(entry, _BvhEntry):
            entry.retire()
        elif hasattr(entry, "close"):
            entry.close()

    def acquire(self, key) -> _BvhEntry | None:
        with self._lock:
            entry = super().get(key)
            if entry is not None and entry.acquire():
                return entry
            return None

    def put_and_acquire(self, key, bvh, *, max_entries: int) -> _BvhEntry:
        evicted = []
        discard = None
        with self._lock:
            existing = super().get(key)
            if existing is not None and existing.acquire():
                entry = existing
                discard = bvh if bvh is not existing.bvh else None
            else:
                while len(self) >= max_entries and self:
                    evicted.append(super().pop(next(iter(self))))
                entry = _BvhEntry(bvh)
                entry.acquire()
                super().__setitem__(key, entry)
        for old in evicted:
            self._retire_entry(old)
        if discard is not None and hasattr(discard, "close"):
            discard.close()
        return entry

    def clear(self) -> None:
        with self._lock:
            entries = list(super().values())
            super().clear()
        for entry in entries:
            self._retire_entry(entry)

    def pop(self, key, *args):
        with self._lock:
            present = super().__contains__(key)
            entry = super().pop(key, *args)
        if present:
            self._retire_entry(entry)
        return entry

    def __delitem__(self, key) -> None:
        with self._lock:
            entry = super().pop(key)
        self._retire_entry(entry)

    def __setitem__(self, key, value) -> None:
        wrapped = self._wrap(value)
        with self._lock:
            old = super().get(key)
            super().__setitem__(key, wrapped)
        if old is not None and old is not wrapped:
            self._retire_entry(old)


_OCCLUDER_CACHE: dict = _BvhCache()
_OCCLUDER_CACHE_MAX = 8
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
    return (len(u), s1, s2, xr)


def _build_bvh(tris, *, use_native: bool):
    """Build a native BodySkyBvh (or pure-Python BVH fallback) over finite triangles `(N, 3, 3)`."""
    import numpy as np

    occ_c = np.ascontiguousarray(tris, dtype=np.float64)
    if len(occ_c) == 0:
        return None
    if use_native:
        from dsfforza import _accel

        bvh = _accel.body_sky_bvh_create(occ_c)
        if bvh is not None:
            return bvh
    from dsfforza.convert.forza2dsf.vertices import _build_sky_bvh

    valid = occ_c[np.all(np.isfinite(occ_c), axis=(1, 2))]
    return _build_sky_bvh(valid) if len(valid) else None


@contextmanager
def _lease_occluder_bvh(occluders, *, use_native: bool):
    """Lease a cached occluder BVH keyed by an order-independent multiset fingerprint so
    split_trim_art and damage.exposed._seen_zone_triangles share one BVH safely across threads."""
    import numpy as np

    if len(occluders) == 0:
        yield None
        return
    occ_c = np.ascontiguousarray(occluders, dtype=np.float64)
    key = (_occ_multiset_key(occ_c), use_native)
    entry = _OCCLUDER_CACHE.acquire(key)
    if entry is None:
        bvh = _build_bvh(occ_c, use_native=use_native)
        entry = _OCCLUDER_CACHE.put_and_acquire(key, bvh, max_entries=_OCCLUDER_CACHE_MAX)
    try:
        yield entry.bvh
    finally:
        entry.release()


def _hit_aabb_dir(lo, hi, rox, roy, roz, d_info, idx, t_min: float):
    """Conservative slab-test of rays `idx` with shared direction `d_info` against AABB `(lo, hi)`.

    Pads each AABB bound outward by `1e-7 * max(1, |lo|, |hi|)` (matching C++ `f32_lo`/`f32_hi`'s
    conservative float32 rounding margin) so grazing boundary rays with near-zero direction
    components (e.g. `sin(pi) = 1.22e-16`) are never falsely rejected before exact leaf testing.
    """
    import numpy as np

    tmin = np.full(len(idx), t_min, dtype=np.float64)
    tmax = np.full(len(idx), np.inf, dtype=np.float64)
    ok = np.ones(len(idx), dtype=bool)
    for ro, lo_a, hi_a, inv_a in zip((rox, roy, roz), lo, hi, d_info, strict=True):
        r = ro[idx]
        lo_f = float(lo_a)
        hi_f = float(hi_a)
        pad = 1e-7 * max(1.0, abs(lo_f), abs(hi_f))
        lo_p = lo_f - pad
        hi_p = hi_f + pad
        if inv_a is None:
            ok &= (r >= lo_p) & (r <= hi_p)
        else:
            t0 = (lo_p - r) * inv_a
            t1 = (hi_p - r) * inv_a
            tmin = np.maximum(tmin, np.minimum(t0, t1))
            tmax = np.minimum(tmax, np.maximum(t0, t1))
    return ok & (tmax + np.abs(tmax) * 1e-9 + 1e-9 >= tmin)


def _leaf_ray_hits_py(active, hit, start: int, count: int, a, e1, e2, rox, roy, roz, d, t_min: float) -> None:
    """Two-sided Moller-Trumbore over a BVH leaf matching `hit_tri_ray_exact` IEEE-754 order."""
    import numpy as np

    dx, dy, dz = float(d[0]), float(d[1]), float(d[2])
    for ti in range(start, start + count):
        e2x, e2y, e2z = float(e2[ti, 0]), float(e2[ti, 1]), float(e2[ti, 2])
        px = dy * e2z - dz * e2y
        py = dz * e2x - dx * e2z
        pz = dx * e2y - dy * e2x
        e1x, e1y, e1z = float(e1[ti, 0]), float(e1[ti, 1]), float(e1[ti, 2])
        det = (e1x * px + e1y * py) + e1z * pz
        if not (abs(det) >= 1e-12):
            continue
        inv_det = 1.0 / det
        tvx = rox[active] - float(a[ti, 0])
        tvy = roy[active] - float(a[ti, 1])
        tvz = roz[active] - float(a[ti, 2])
        u = inv_det * ((tvx * px + tvy * py) + tvz * pz)
        m2 = (u >= 0.0) & (u <= 1.0)
        if not np.any(m2):
            continue
        sub, tvx, tvy, tvz, u = active[m2], tvx[m2], tvy[m2], tvz[m2], u[m2]
        qx = tvy * e1z - tvz * e1y
        qy = tvz * e1x - tvx * e1z
        qz = tvx * e1y - tvy * e1x
        v = inv_det * ((dx * qx + dy * qy) + dz * qz)
        m3 = (v >= 0.0) & (u + v <= 1.0)
        if not np.any(m3):
            continue
        sub, qx, qy, qz = sub[m3], qx[m3], qy[m3], qz[m3]
        dist = inv_det * ((e2x * qx + e2y * qy) + e2z * qz)
        m4 = dist > t_min
        if np.any(m4):
            hit[sub[m4]] = True
            active = active[~hit[active]]
            if not len(active):
                return


def _trace_ray_hits_py(bvh, origins, d, t_min: float):
    """Two-sided packet BVH traversal matching `ray_hits_bvh(..., t_min=t_min, two_sided=True)`."""
    import numpy as np

    node_lo, node_hi, node_left, node_right, node_start, node_count, a, e1, e2 = bvh
    n_rays = len(origins)
    hit = np.zeros(n_rays, dtype=bool)
    if n_rays == 0:
        return hit
    rox, roy, roz = origins[:, 0], origins[:, 1], origins[:, 2]
    d_info = tuple(1.0 / float(c) if abs(float(c)) > 1e-18 else None for c in d)
    all_idx = np.arange(n_rays, dtype=np.int32)
    root_m = _hit_aabb_dir(node_lo[0], node_hi[0], rox, roy, roz, d_info, all_idx, t_min)
    root_idx = all_idx[root_m]
    if not len(root_idx):
        return hit
    stack = [(0, root_idx)]
    while stack:
        ni, idx = stack.pop()
        idx = idx[~hit[idx]]
        if not len(idx):
            continue
        left = node_left[ni]
        if left < 0:
            _leaf_ray_hits_py(idx, hit, node_start[ni], node_count[ni], a, e1, e2, rox, roy, roz, d, t_min)
            continue
        right = node_right[ni]
        rm = _hit_aabb_dir(node_lo[right], node_hi[right], rox, roy, roz, d_info, idx, t_min)
        if np.any(rm):
            stack.append((right, idx[rm]))
        lm = _hit_aabb_dir(node_lo[left], node_hi[left], rox, roy, roz, d_info, idx, t_min)
        if np.any(lm):
            stack.append((left, idx[lm]))
    return hit


def _query_bvh(bvh, orig, d):
    import numpy as np

    if bvh is None or len(orig) == 0:
        return np.zeros(len(orig), dtype=bool)
    if hasattr(bvh, "ray_hits"):
        dirs = np.ascontiguousarray(np.broadcast_to(d, orig.shape), dtype=np.float64)
        hits = bvh.ray_hits(orig, dirs, t_min=RAY_EPS, two_sided=True)
        if hits is None:
            raise RuntimeError("BodySkyBvh.ray_hits returned None on an active handle")
        return hits
    return _trace_ray_hits_py(bvh, orig, d, RAY_EPS)


def seen_from_outside(occluders, candidates, extra_occluders=None):
    """For each candidate triangle (array (n, 3, 3), Forza space), whether any of its
    four exact 1-to-4 midpoint-subdivision centroids `(cent, 0.5 * (corners + cent))`
    has an unobstructed front-facing ray (`nrm @ d > 1e-3`, `t_min = RAY_EPS`,
    two-sided occlusion against `occluders` and optional `extra_occluders`) along any
    view direction of `_view_directions`."""
    import numpy as np

    from dsfforza import _accel

    cands = np.asarray(candidates, dtype=np.float64)
    if len(cands) == 0:
        return np.zeros(0, bool)
    cent = cands.mean(1, keepdims=True)
    probes = np.concatenate((cent, 0.5 * (cands + cent)), axis=1)  # (n, 4, 3)
    cr = np.cross(cands[:, 1] - cands[:, 0], cands[:, 2] - cands[:, 0])
    nrms = cr / np.maximum(np.linalg.norm(cr, axis=1, keepdims=True), 1e-12)
    use_native = _accel.load() is not None
    seen = np.zeros(len(cands), bool)
    with _lease_occluder_bvh(occluders, use_native=use_native) as static_bvh:
        extra_bvh = None
        has_extra = extra_occluders is not None and len(extra_occluders) > 0
        try:
            for d in _ordered_view_dirs():
                todo = np.flatnonzero(~seen & ((nrms @ d) > 1e-3))
                if not len(todo):
                    continue
                orig = probes[todo].reshape(-1, 3)
                hit = _query_bvh(static_bvh, orig, d)
                if has_extra:
                    miss = np.flatnonzero(~hit)
                    if len(miss):
                        if extra_bvh is None:
                            extra_bvh = _build_bvh(extra_occluders, use_native=use_native)
                            if extra_bvh is None:
                                has_extra = False
                        if extra_bvh is not None:
                            hit[miss] = _query_bvh(extra_bvh, orig[miss], d)
                vis = (~hit).reshape(-1, 4).any(axis=1)
                if vis.any():
                    seen[todo[vis]] = True
                if seen.all():
                    break
        finally:
            if extra_bvh is not None and hasattr(extra_bvh, "close"):
                extra_bvh.close()
    return seen


def _is_dynamic_section(name: str) -> bool:
    """Sections moved or added between split_trim_art and split_exposed (steering wheel, plates)."""
    return name == "steering_wheel" or "_plate_" in name


def lod_triangles_split(sections, lod):
    """(static_tris, dynamic_tris) of lod_triangles(sections, lod), split so the unchanged
    static body keeps its cached BVH across split_trim_art and split_exposed."""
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
    subsections of BASE_RGB_TRIMS (and PROCEDURAL_TRIMS, using their derived Forza colour
    without reading nodamage) on nodamage at `lods` (None: all).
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
            settings = fm.shader_settings(car_dir, colours=True) if car_dir is not None else {}
        except OSError:
            settings = {}
    images = {}
    # (section index, subsection index) -> (family, scale, [triangle index], np.ndarray (M,3,3), {triangle index: class}, colour|None)
    found: dict = {}
    for si, section in enumerate(sections):
        for ui, sub in enumerate(section.subsections):
            if lods is not None and sub.lod not in lods:
                continue
            # Test the shader binding before resolving UV footprints. Chrome,
            # plate faces and lamp strips never sample the body atlas here.
            low = sub.material.lower()
            if low in native or keeps_trim(sub.material):
                continue
            if low in PROCEDURAL_TRIMS:
                entry = _procedural_entry(section, sub, settings)
                if entry is not None:
                    found[(si, ui)] = entry
                continue
            m = fm.resolve(section, sub)
            if m.role != fm.TRIM or m.kind not in ("textured", "swatch") or m.family != fm.NODAMAGE:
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
            # One colour per source swatch.
            swatch = m.kind == "swatch"
            charts = [list(range(len(t_arr)))] if swatch else uv_charts(pool, t_arr)
            classes = classify_charts(
                charts,
                every,
                offsets,
                scale,
                premultiply=low in PREMUL_ALPHA_TRIMS,
                flat=swatch,
                glossy=has_gloss(settings, sub.material),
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
                    None,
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
            family, scale, _, _, kinds, colour = found[(si, ui)]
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
                GREY: fm.with_source(
                    fm.with_colour(GREY_TECHNIQUE, colour)
                    if colour is not None
                    else fm.with_scale(GREY_TECHNIQUE, scale),
                    sub.material,
                ),
                GLOSS: fm.with_source(
                    fm.with_colour(GLOSS_TECHNIQUE, colour)
                    if colour is not None
                    else fm.with_scale(GLOSS_TECHNIQUE, scale),
                    sub.material,
                ),
            }
            counts = dict.fromkeys(names, 0)
            for kind, name in names.items():
                for key in sorted(k for k in parts if k[0] == kind):
                    indices = parts[key]
                    subs.append(dataclasses.replace(sub, material=name, index_type=4, indices=indices))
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
