"""Trim triangles that carry Forza artwork on the outside, moved to the car's atlas.

The converter draws Forza's trim techniques (misc, frame, matte_colors,
plastic2...) with DSF's shared trim material on one dark texel
(`forza2dsf.TRIM_UV`): right for the near-black swatches and plastics most of
them sample, wrong where a trim technique's UVs land on light artwork. The Alfa
Romeo GTA's quadrifoglio badges (a white triangle with the green cloverleaf on
each front wing, one on the tail) are `misc` triangles on opaque white and green
texels of `nodamage.xds`; drawn as trim they are solid black triangles
(research/forza-materials.md, "Trim artwork").

`split_trim_art` moves the trim triangles that can be seen from outside the car
and that the shared trim misdraws into subsections of their own
(classify_texels): light artwork to ART_TECHNIQUE[family] and dark detail (the
Cougar Eliminator's grille bars, flat black as trim) to DETAIL_TECHNIQUE,
both of which `forza_materials` classifies as textured, so `dsf_materials.Texturing`
draws them through the atlas (host Chassis or Lights material) like badges; flat
mid-grey to GREY_TECHNIQUE (one colour cell); bare metal to METAL_TECHNIQUE (the
shared chrome). Some of Forza's shaders scale the texel (PristinePaintScale, or
PaintScale in the ones without paint: fm.texel_scale, research/forza-materials.md
"Forza's trim shaders and flat black grilles"), so the classes see the scaled colours and the textured
subsections are named with the scale (fm.with_scale). Run it before the atlas is
planned.

- Artwork: at least ART_MIN_OPAQUE of the texel centres inside the triangle's UV
  triangle (its corners and centroid if it holds none) have alpha >= 128, and the
  brightest channel of their mean colour is ART_MIN_LEVEL or more (the shared
  trim's dark block is about 24). Mid-grey plastics stay trim (the DMC-12's and
  the Volt's bumpers, 73 to 90). Alpha-0 texels are paint-through filler, not
  trim colour (forza-materials.md).
- Seen: `seen_from_outside`, orthographic depth buffers of the LOD's body from
  around and above the car (glass doesn't hide anything). Light frames under the
  bonnet and in the boot (the Lancer Evo VI's 1.3 m2 of `frame` there) stay trim:
  no atlas room for them, and damage.split_exposed still projects the engine bay
  when the bonnet comes off.
- Techniques whose name says what they look like stay trim: black*, the
  underbody and the engine bay (KEEP_TRIM), and so do the plates (keeps_trim).

    split_trim_art(sections, atlases, lods) -> (sections, report)
"""

from __future__ import annotations

import dataclasses
import math

from dsfforza.convert import _geom
from dsfforza.convert import forza_materials as fm
from dsfforza.formats import carbin

ART_TECHNIQUE = {fm.NODAMAGE: "dsf_trim_art", fm.LIGHTS: "dsf_trim_art_lights"}
ART_MIN_OPAQUE = 0.5  # share of the triangle's texels with alpha >= ALPHA_OPAQUE
ART_MIN_LEVEL = 128  # brightest channel of the opaque texels' mean RGB
ALPHA_OPAQUE = 128
# Light artwork that is bare metal (is_metal) takes DSF's shared chrome instead of the
# atlas, as Forza's chrome techniques do (research/forza-materials.md, "Chrome trim"):
# on the host Chassis material (specular 0.03, no reflection) the Veyron's grey 177
# scoops read as flat white in game. Each triangle on the chrome texel nearest its Forza
# grey as drawn (metal_grey; forza2dsf.CHROME_GREYS, vanilla's chrome greys), named
# "dsf_trim_metal#<grey>" (fm.with_grey), not one shared grey for every car.
METAL_TECHNIQUE = "dsf_trim_metal"
METAL_WORDS = ("metal", "alum", "steel")
METAL_MAX_CHROMA = 24  # brightest minus darkest channel of the mean colour
METAL_MAX_SPREAD = 12  # standard deviation of the texels' luminance
METAL_MAX_LEVEL = 240  # white is paint
# Dark trims that aren't one flat near-black (research/forza-materials.md, "Flat black
# grilles"). Forza draws every trim texel times the technique's texel scale
# (fm.texel_scale) times its lighting; the shared trim is one dark texel (about 24) for
# all of them, which keeps the outline of a grille and loses its bars. On the texels
# after the scale:
# - detail: around the triangle's texels the atlas has contrast. Per texel, the
#   luminance's maximum and minimum over a window of DETAIL_WINDOW texels
#   (local_contrast); the median texel's maximum is DETAIL_MIN_LEVEL or more and lies
#   DETAIL_MIN_SPREAD or more above its minimum (the Cougar Eliminator's hidden-headlamp
#   doors: bars of 40 to 90 three texels apart on black, drawn by triangles too small
#   to hold a bar each): through the atlas like artwork (DETAIL_TECHNIQUE);
# - grey: one flat colour whose brightest channel is GREY_MIN_LEVEL or more (the Volt's
#   and the DMC-12's mid-grey bumpers): a flat colour cell (GREY_TECHNIQUE);
# - darker and flat stays on the shared trim, which looks the same.
DETAIL_TECHNIQUE = "dsf_trim_detail"
GREY_TECHNIQUE = "dsf_trim_grey"
# Flat dark trims whose Forza technique has a specular or a reflection (fm.gloss_params:
# the Cougar Eliminator's satin-black scoop, `misc` on texels of 2 to 7): one colour
# cell each, drawn with a gloss material (dsf_materials.GLOSS) instead of the shared
# trim, which has next to no specular (research/forza-materials.md, "Gloss"). Swatch
# subsections (one texel for the whole subsection) are taken too, by triangle.
GLOSS_TECHNIQUE = "dsf_trim_gloss"
DETAIL_WINDOW = 5  # texels (odd)
DETAIL_MIN_LEVEL = 40
DETAIL_MIN_SPREAD = 20
GREY_MIN_LEVEL = 48
CHART_WELD = 1e-4  # uv_charts: corners this close in position (m) and UV0 are one
KEEP_TRIM = frozenset({"undercarriage", "engine", "cage", "bottom", "bottom_2"})
# black, black_glass, black_glass_breakable; mirror glass (a render target in Forza).
KEEP_TRIM_PREFIX = ("black", "mirror")

# seen_from_outside: views around the car (azimuth step VIEW_AZIMUTH_STEP degrees)
# level and from VIEW_ELEVATION above, plus one from straight above; none from below.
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


def is_artwork(texels) -> bool:
    """Whether these texels (triangle_texels) are light opaque artwork, not dark trim."""
    opaque = texels[texels[:, 3] >= ALPHA_OPAQUE]
    if len(opaque) == 0 or len(opaque) < ART_MIN_OPAQUE * len(texels):
        return False
    return float(opaque[:, :3].mean(0).max()) >= ART_MIN_LEVEL


def is_metal(technique: str, texels) -> bool:
    """Whether artwork texels (is_artwork) are bare metal rather than paint: a
    technique named for metal, or one flat (luminance spread METAL_MAX_SPREAD or
    less) neutral (chroma METAL_MAX_CHROMA or less) grey below METAL_MAX_LEVEL.
    Forza draws its polished parts this way: the Veyron's roof scoops and engine
    cover are `misc` triangles on one texel of grey 177, its fuel cap and
    window frames `frame` on grey 227, the Crossfire's vent strakes `misc` on a
    strip of (205, 200, 191). Painted artwork has colour (the quadrifoglio's
    green), detail (lettering) or is white."""
    n = technique.lower()
    if any(word in n for word in METAL_WORDS):
        return True
    opaque = texels[texels[:, 3] >= ALPHA_OPAQUE][:, :3].astype(float)
    if len(opaque) == 0:
        return False
    mean = opaque.mean(0)
    lum = opaque @ (0.299, 0.587, 0.114)
    return (
        float(mean.max() - mean.min()) <= METAL_MAX_CHROMA
        and float(lum.std()) <= METAL_MAX_SPREAD
        and float(mean.max()) < METAL_MAX_LEVEL
    )


ART, METAL, DETAIL, GREY, GLOSS = "art", "metal", "detail", "grey", "gloss"


def metal_grey(texels, scale: float = 1.0) -> float:
    """The grey level (sRGB, 0..255) Forza draws bare-metal texels (triangle_texels) at:
    the luminance of their opaque texels' mean, times the technique's texel scale in
    linear light (fm.scale_texels: the Veyron's 227 `frame` at PristinePaintScale 0.3 is
    drawn at 133)."""
    import numpy as np

    opaque = texels[texels[:, 3] >= ALPHA_OPAQUE]
    rows = opaque if len(opaque) else texels
    mean = rows[:, :3].astype(float).mean(0)
    lum = float(np.dot(fm.scale_texels(mean, scale), (0.299, 0.587, 0.114)))
    return min(255.0, max(0.0, lum))


def local_contrast(image):
    """(height, width, 2) int: per texel the largest and the smallest luminance of the
    opaque texels in the DETAIL_WINDOW square around it (transparent texels count as
    the texel itself)."""
    import numpy as np

    lum = np.rint(image[..., :3].astype(np.float64) @ (0.299, 0.587, 0.114)).astype(np.int64)
    opaque = image[..., 3] >= ALPHA_OPAQUE
    r = DETAIL_WINDOW // 2
    h, w = lum.shape
    # The window's max (min) as the max over its rows of the max over its columns: the same
    # values (-1..256 fit int16), a tenth of the passes.
    out = []
    for src, reduce in ((np.where(opaque, lum, -1), np.maximum), (np.where(opaque, lum, 256), np.minimum)):
        padded = np.pad(src.astype(np.int16), r, mode="edge")
        rows = padded[:h].copy()
        for dy in range(1, DETAIL_WINDOW):
            reduce(rows, padded[dy : dy + h], out=rows)
        win = rows[:, :w].copy()
        for dx in range(1, DETAIL_WINDOW):
            reduce(win, rows[:, dx : dx + w], out=win)
        out.append(win.astype(np.int64))
    hi, lo = out
    hi = np.where(hi < 0, lum, hi)
    lo = np.where(lo > 255, lum, lo)
    return np.stack((hi, lo), axis=-1)


def with_contrast(image):
    """The atlas (h, w, 4) with local_contrast's two channels appended: triangle_texels
    of it gives the rows classify_texels reads."""
    import numpy as np

    return np.concatenate((image.astype(np.int16), local_contrast(image).astype(np.int16)), axis=-1)


def classify_texels(technique: str, texels, scale: float = 1.0) -> str | None:
    """What a trim triangle on these texels (triangle_texels) becomes: ART (light
    artwork, the atlas), METAL (bare metal, the shared chrome), DETAIL (dark with
    detail, the atlas), GREY (one flat mid-grey, a colour cell) or None (stays on the
    shared trim). `scale` is the technique's texel scale (fm.texel_scale): Forza draws
    the texels that much darker (linear light), so the classes after the metal test see
    the scaled colours. DETAIL needs rows with local_contrast's columns (with_contrast).
    Bare metal is judged on the texels as painted (the Veyron's 177-grey `frame`
    parts at PristinePaintScale 0.3 with a specular: a polished metal, not a dark
    grey)."""
    import numpy as np

    opaque = texels[texels[:, 3] >= ALPHA_OPAQUE]
    if len(opaque) == 0 or len(opaque) < ART_MIN_OPAQUE * len(texels):
        return None
    if is_artwork(texels) and is_metal(technique, texels):
        return METAL
    rgb = fm.scale_texels(opaque[:, :3], scale)
    level = float(rgb.mean(0).max())
    if level >= ART_MIN_LEVEL:
        return ART
    if texels.shape[1] >= 6:  # with_contrast rows
        rows = texels[texels[:, 3] >= ALPHA_OPAQUE]
        high = fm.scale_texels(rows[:, 4], scale)
        low = fm.scale_texels(rows[:, 5], scale)
        if np.median(high) >= DETAIL_MIN_LEVEL and np.median(high - low) >= DETAIL_MIN_SPREAD:
            return DETAIL
    if level >= GREY_MIN_LEVEL:
        return GREY
    return None


def uv_charts(pool, tris) -> list[list[int]]:
    """The triangles (indices into tris) of a subsection's UV charts: joined where they
    share a vertex, or a corner with the same position and UV0 (CHART_WELD apart at most)."""
    import numpy as np

    index = np.array(tris, dtype=np.int64).reshape(-1, 3)
    if not len(index):
        return []
    used, inverse = np.unique(index, return_inverse=True)
    corners = np.array([(*pool[i].position, *pool[i].uv0) for i in used.tolist()], dtype=np.float64)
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


def whole_charts(classes, pool, tris, every, offsets, technique: str, scale: float, family) -> None:
    """Draw a picture whole: in a UV chart (uv_charts) with triangles for the atlas (ART,
    DETAIL) whose texels together pass classify_texels as ART or DETAIL, the chart's
    other opaque triangles that would stay on the shared trim or take a flat grey cell
    take that class too (`classes`, per triangle, in place). Judged per triangle, the
    F40's engine picture under its rear cover (one `frame` quad of four triangles, two
    with detail past DETAIL_MIN_LEVEL and two just short) was drawn half from the atlas
    and half as the trim's dark texel, split along the diagonals."""
    import numpy as np

    atlas = (ART, DETAIL) if family == fm.NODAMAGE else (ART,)
    for chart in uv_charts(pool, tris):
        if len(chart) < 2 or not any(classes[k] in atlas for k in chart):
            continue
        rest = [k for k in chart if classes[k] in (None, GREY)]
        if not rest:
            continue
        texels = np.concatenate([every[offsets[k] : offsets[k + 1]] for k in chart])
        kind = classify_texels(technique, texels, scale)
        if kind not in atlas:
            continue
        for k in rest:
            if is_opaque(every[offsets[k] : offsets[k + 1]]):
                classes[k] = kind


def has_gloss(settings, technique: str) -> bool:
    """Whether Forza gives this trim technique a specular or a reflection that DSF's gloss
    materials draw (fm.gloss_params with the car's ShaderSettings, dsf_materials.gloss_material):
    `weatherstrip` (SpecularAmount 0.3, no reflection) has too little to draw and stays."""
    from dsfforza.convert import dsf_materials

    g = fm.gloss_params(settings, technique)
    return g is not None and dsf_materials.gloss_material(g, 255) is not None


def is_opaque(texels) -> bool:
    """Half the texels or more opaque: trim colour, not paint-through filler."""
    return len(texels) > 0 and int((texels[:, 3] >= ALPHA_OPAQUE).sum()) >= ART_MIN_OPAQUE * len(texels)


def keeps_trim(technique: str) -> bool:
    """Techniques left as they are: KEEP_TRIM, KEEP_TRIM_PREFIX, and the plates
    (plates.apply replaces Forza's numberplate quads by name; numplate is the plate
    lamp strip)."""
    n = technique.lower()
    return n in KEEP_TRIM or n.startswith(KEEP_TRIM_PREFIX) or "plate" in n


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
    import numpy as np

    axis_vecs: list[np.ndarray] = []

    def _axis_id(v):
        for idx, u in enumerate(axis_vecs):
            if np.allclose(v, u, atol=1e-12, rtol=0.0):
                return idx, 1.0
            if np.allclose(v, -u, atol=1e-12, rtol=0.0):
                return idx, -1.0
        idx = len(axis_vecs)
        axis_vecs.append(v)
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


def _probe_depth_at(ix, iy, depth_src, depth_sign: float, h: int, w: int, px, py, need=None):
    """Depth buffer evaluated at (py, px) with 3x3 hole fill, scattering only points in
    the 3x3 neighbourhood of probe pixels."""
    import numpy as np

    if need is None:
        need = _need_mask(h, w, px, py)
    flat = iy * np.int32(w)
    flat += ix
    keep = need.reshape(-1)[flat]
    buffer = np.full(w * h, np.inf)
    if keep.any():
        d_keep = depth_src[keep]
        if depth_sign < 0.0:
            d_keep = -d_keep
        np.minimum.at(buffer, flat[keep], d_keep)
    buffer = buffer.reshape(h, w)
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


def _ordered_views():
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
    return [views[i] for i in cardinal] + [views[i] for i in range(len(views)) if i not in cardinal_set]


_OCCLUDER_CACHE: dict = {}
_OCCLUDER_CACHE_MAX = 4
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
    for vec in axis_vecs:
        vp = _project_axis(verts, vcols, vec).reshape(n_tris, 3)
        tmin = vp.min(axis=1)
        tmax = vp.max(axis=1)
        gmin = float(tmin.min())
        gmax = float(tmax.max())
        tol = 1e-6 * max(1.0, abs(gmin), abs(gmax))
        extreme |= (tmin <= gmin + tol) | (tmax >= gmax - tol)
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


def _occ_view_buffer(entry: dict, vi: int, view_axes, axis_vecs, inv_px: float):
    hit = entry["views"].get(vi)
    if hit is not None:
        return hit
    # Build all views in a single streaming pass so `_surface_points` runs once per mesh
    # rather than twice (hidden trim/exposed triangles almost always reach the oblique views).
    _fill_occ_views(entry, list(range(len(view_axes))), view_axes, axis_vecs, inv_px)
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
    buf = np.full(w * h, np.inf)
    eix = np.clip(((ex - x0) * inv_px).astype(np.int32), 0, w - 1)
    eiy = np.clip(((ey - y0) * inv_px).astype(np.int32), 0, h - 1)
    eflat = eiy * np.int32(w) + eix
    ekeep = need_flat[eflat]
    if ekeep.any():
        np.minimum.at(buf, eflat[ekeep], ez[ekeep])
    if occ_c is not None and len(occ_c):
        occ_need = _tris_overlapping_need(occ_c, need, x0, y0, inv_px, (axis_vecs[ri], sr), (axis_vecs[ui], su))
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
    ordered_views = _ordered_views()
    axis_vecs, view_axes = _unique_signed_axes(ordered_views)
    cand_verts = np.ascontiguousarray(candidates.reshape(-1, 3))
    if extra_occluders is not None and len(extra_occluders):
        extra_pts = np.concatenate((_surface_points(extra_occluders, VIEW_PIXEL * 0.7), cand_verts), axis=0)
    else:
        extra_pts = cand_verts
    inv_px = 1.0 / VIEW_PIXEL
    occ_entry = _occluder_entry(occluders)

    for vi, ((d, right, up), view_ax) in enumerate(zip(ordered_views, view_axes, strict=True)):
        todo = ~seen
        if not todo.any():
            break
        basis_t = np.column_stack((right, up, d))
        ep = extra_pts @ basis_t
        ep_x0, ep_x1 = float(ep[:, 0].min()), float(ep[:, 0].max())
        ep_y0, ep_y1 = float(ep[:, 1].min()), float(ep[:, 1].max())
        use_cached = False
        if occ_entry is not None:
            hit = occ_entry["views"].get(vi)
            if hit is not None:
                occ_buf, x0, x1, y0, y1, w, h = hit
                if ep_x0 >= x0 and ep_x1 <= x1 and ep_y0 >= y0 and ep_y1 <= y1:
                    use_cached = True
            else:
                ax_minmax = _ensure_ax_minmax(occ_entry, axis_vecs)
                (_di, _sd), (ri, sr), (ui, su) = view_ax
                rx_min, rx_max = ax_minmax[ri]
                uy_min, uy_max = ax_minmax[ui]
                ox0, ox1 = (rx_min, rx_max) if sr > 0.0 else (-rx_max, -rx_min)
                oy0, oy1 = (uy_min, uy_max) if su > 0.0 else (-uy_max, -uy_min)
                if ep_x0 >= ox0 and ep_x1 <= ox1 and ep_y0 >= oy0 and ep_y1 <= oy1:
                    occ_buf, x0, x1, y0, y1, w, h = _occ_view_buffer(occ_entry, vi, view_axes, axis_vecs, inv_px)
                    use_cached = True
        if use_cached:
            pp = probes[todo].reshape(-1, 3) @ basis_t
            px = np.clip(((pp[:, 0] - x0) * inv_px).astype(np.int32), 0, w - 1)
            py = np.clip(((pp[:, 1] - y0) * inv_px).astype(np.int32), 0, h - 1)
            p_depth = -pp[:, 2]
            buf = occ_buf.copy()
            eix = np.clip(((ep[:, 0] - x0) * inv_px).astype(np.int32), 0, w - 1)
            eiy = np.clip(((ep[:, 1] - y0) * inv_px).astype(np.int32), 0, h - 1)
            np.minimum.at(buf.reshape(-1), eiy * np.int32(w) + eix, -ep[:, 2])
            b = _sample_with_hole_fill(buf, py, px)
        else:
            p_depth, b = _seen_fallback_view(
                occ_entry, extra_pts, probes[todo].reshape(-1, 3), basis_t, view_ax, axis_vecs, inv_px
            )
        visible = p_depth <= b + VIEW_SLACK
        seen[np.flatnonzero(todo)] = visible.reshape(-1, probes.shape[1]).any(1)
    return seen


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


def _classify_sub_texels(technique: str, m_kind: str, every, offsets, n_tris: int, scale: float) -> list:
    if m_kind == "swatch":
        return [GLOSS if is_opaque(every[offsets[k] : offsets[k + 1]]) else None for k in range(n_tris)]
    import numpy as np

    from dsfforza import _accel

    lut = fm.scale_texels(np.arange(256, dtype=np.float64), scale)
    metal_word = any(word in technique.lower() for word in METAL_WORDS)
    raw = _accel.trim_classify_batch(
        every,
        offsets,
        ALPHA_OPAQUE,
        ART_MIN_OPAQUE,
        ART_MIN_LEVEL,
        DETAIL_MIN_LEVEL,
        DETAIL_MIN_SPREAD,
        GREY_MIN_LEVEL,
        METAL_MAX_CHROMA,
        METAL_MAX_SPREAD,
        METAL_MAX_LEVEL,
        lut,
        is_metal_word=metal_word,
    )
    if raw is not None:
        table = (None, ART, METAL, DETAIL, GREY)
        return [table[c] for c in raw.tolist()]
    return [classify_texels(technique, every[offsets[k] : offsets[k + 1]], scale) for k in range(n_tris)]


def split_trim_art(sections, atlases: fm.AtlasCache, lods=None, settings: dict | None = None):
    """Sections with every trim triangle that classify_texels sends off the shared
    trim and that is seen from outside (seen_from_outside) moved into a subsection
    of its own at the same LOD with the same UV transform: ART_TECHNIQUE[family]
    (light artwork), METAL_TECHNIQUE (bare metal), DETAIL_TECHNIQUE (dark detail)
    or GREY_TECHNIQUE (flat mid-grey), the textured ones named with the
    technique's texel scale (fm.with_scale; `settings`: the car's ShaderSettings,
    read from the atlases' folder when None). The other triangles keep theirs.
    Only textured trims of the main atlases at `lods` (None: all); on the Lights
    atlas only artwork, unscaled. Bare metal goes into one subsection per chrome grey
    (forza2dsf.chrome_grey of metal_grey: METAL_TECHNIQUE#<grey>). Unchanged sections
    are returned as they are. Report: per section/technique, the triangles moved, how
    many of them as metal (and per chrome grey, metal_greys), detail and grey, and their
    area (m2)."""
    import numpy as np

    from dsfforza.convert import forza2dsf

    if settings is None:
        car_dir = getattr(atlases, "car_dir", None)
        try:
            settings = fm.shader_settings(car_dir) if car_dir is not None else {}
        except OSError:
            settings = {}
    images = {}
    # (section index, subsection index) -> (family, scale, [triangle index], [triangle], {triangle index: class})
    found: dict = {}
    for si, section in enumerate(sections):
        for ui, sub in enumerate(section.subsections):
            if lods is not None and sub.lod not in lods:
                continue
            m = fm.resolve(section, sub)
            if m.role != fm.TRIM or m.kind not in ("textured", "swatch") or m.family not in ART_TECHNIQUE:
                continue
            if keeps_trim(sub.material):
                continue
            glossy = m.family == fm.NODAMAGE and has_gloss(settings, sub.material)
            if m.kind == "swatch" and not glossy:
                continue
            if m.family not in images:
                try:
                    width, height, rgba = atlases.get(m.family)
                except (FileNotFoundError, OSError):
                    images[m.family] = None
                else:
                    image = np.frombuffer(bytes(rgba), dtype=np.uint8).reshape(height, width, 4)
                    images[m.family] = with_contrast(image) if m.family == fm.NODAMAGE else image
            image = images[m.family]
            if image is None:
                continue
            scale = fm.texel_scale(settings, sub.material) if m.family == fm.NODAMAGE else 1.0
            height, width = image.shape[:2]
            pool = section.vertices_for(sub)
            tris = sub.triangles()
            every, offsets = triangles_texels(image, texel_points(m, pool, tris, width, height))
            classes = _classify_sub_texels(sub.material, m.kind, every, offsets, len(tris), scale)
            if m.kind != "swatch":
                whole_charts(classes, pool, tris, every, offsets, sub.material, scale, m.family)
            for k, tri in enumerate(tris):
                kind = classes[k]
                texels = every[offsets[k] : offsets[k + 1]]
                # The gloss fallback after whole_charts: a glossy picture goes whole too.
                if kind is None and glossy and m.kind != "swatch" and is_opaque(texels):
                    kind = GLOSS
                if kind is None or (m.family != fm.NODAMAGE and kind in (DETAIL, GREY)):
                    continue
                entry = found.setdefault((si, ui), (m.family, scale, [], [], {}))
                entry[2].append(k)
                entry[3].append([pool[i].position for i in tri])
                entry[4][k] = (METAL, forza2dsf.chrome_grey(metal_grey(texels, scale))) if kind == METAL else kind
    if not found:
        return list(sections), {}
    moved: dict = {}  # (si, ui) -> set of triangle indices
    for lod in sorted({sections[si].subsections[ui].lod for si, ui in found}):
        keys = [key for key in found if sections[key[0]].subsections[key[1]].lod == lod]
        candidates = np.array([t for key in keys for t in found[key][3]], dtype=np.float64).reshape(-1, 3, 3)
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
            keep, parts = [], {ART: [], DETAIL: [], GREY: [], GLOSS: []}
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
            metal = sorted(kind for kind in parts if isinstance(kind, tuple))  # (METAL, grey), darkest first
            for kind in [ART, *metal, DETAIL, GREY, GLOSS]:
                if parts[kind]:
                    name = fm.with_grey(METAL_TECHNIQUE, kind[1]) if kind in metal else names[kind]
                    subs.append(carbin.SubSection(name, sub.lod, 4, sub.uv_transform, parts[kind]))
            stats = report.setdefault(
                f"{section.name}/{sub.material}",
                {"triangles": 0, "metal": 0, "detail": 0, "grey": 0, "gloss": 0, "area": 0.0},
            )
            stats["triangles"] += sum(len(v) for v in parts.values()) // 3
            stats["metal"] += sum(len(parts[kind]) for kind in metal) // 3
            for kind in metal:
                greys = stats.setdefault("metal_greys", {})
                greys[str(kind[1])] = greys.get(str(kind[1]), 0) + len(parts[kind]) // 3
            stats["detail"] += len(parts[DETAIL]) // 3
            stats["grey"] += len(parts[GREY]) // 3
            stats["gloss"] += len(parts[GLOSS]) // 3
            stats["area"] += area
        out.append(dataclasses.replace(section, subsections=subs))
    return out, report
