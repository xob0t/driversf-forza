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
    ys, xs, offsets = triangles_cells(image.shape, pts)
    return image[ys, xs].astype(int), offsets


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

    return np.concatenate((image.astype(np.int64), local_contrast(image)), axis=-1)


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


def _unique_view_axes(ordered_views):
    """Deduplicate (d, right, up) view vectors -> (unique vectors, [(di, ri, ui), ...])."""
    axis_vecs = []
    axis_idx: dict[bytes, int] = {}

    def _axis_id(v):
        key = v.tobytes()
        idx = axis_idx.get(key)
        if idx is None:
            idx = len(axis_vecs)
            axis_idx[key] = idx
            axis_vecs.append(v)
        return idx

    view_axes = [(_axis_id(d), _axis_id(right), _axis_id(up)) for d, right, up in ordered_views]
    return axis_vecs, view_axes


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


def _probe_depth_at(ix, iy, depth, h: int, w: int, px, py, need=None):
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
        np.minimum.at(buffer, flat[keep], depth[keep])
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


def _cull_occluders(ov_x, ov_y, ov_z, need, x0: float, y0: float, inv_px: float, w: int, h: int, max_probe_d: float):
    """Mask of occluder triangles whose pixel AABB overlaps `need` and whose nearest vertex can occlude."""
    import numpy as np

    sat = np.zeros((h + 1, w + 1), dtype=np.int32)
    np.cumsum(need, axis=0, dtype=np.int32, out=sat[1:, 1:])
    np.cumsum(sat[1:, 1:], axis=1, out=sat[1:, 1:])
    tx0 = np.clip(((ov_x.min(axis=1) - x0) * inv_px).astype(np.int32) - 1, 0, w - 1)
    tx1 = np.clip(((ov_x.max(axis=1) - x0) * inv_px).astype(np.int32) + 1, 0, w - 1) + 1
    ty0 = np.clip(((ov_y.min(axis=1) - y0) * inv_px).astype(np.int32) - 1, 0, h - 1)
    ty1 = np.clip(((ov_y.max(axis=1) - y0) * inv_px).astype(np.int32) + 1, 0, h - 1) + 1
    overlaps = (sat[ty1, tx1] - sat[ty0, tx1] - sat[ty1, tx0] + sat[ty0, tx0]) > 0
    tri_min_d = -ov_z.max(axis=1)
    return overlaps & (tri_min_d <= max_probe_d + VIEW_SLACK + 1e-6)


def _gather_occ_proj(occluders, keep_occ, tri_done, chunks, spacing: float, basis_t):
    """Sample any never-sampled triangles in `keep_occ` once, and project all `keep_occ` points."""
    import numpy as np

    new_occ = keep_occ & ~tri_done
    if new_occ.any():
        new_idx = np.flatnonzero(new_occ).astype(np.int32)
        pts, local_tid = _surface_points_with_ids(occluders[new_idx], spacing)
        if len(pts):
            chunks.append((pts, new_idx[local_tid]))
        tri_done[new_idx] = True
    parts = []
    for c_pts, c_tid in chunks:
        mask = keep_occ[c_tid]
        if mask.all():
            parts.append(c_pts @ basis_t)
        elif mask.any():
            parts.append(c_pts[mask] @ basis_t)
    return parts


def seen_from_outside(occluders, candidates):
    """For each candidate triangle (array (n, 3, 3), Forza space), whether a point
    of it (centroid, or a corner pulled a quarter of the way in) is in front of or
    within VIEW_SLACK of what an orthographic depth buffer of `occluders` (array
    (m, 3, 3), the candidates among them) shows, from any of the views of
    _view_directions.

    Every sample point of _surface_points(occluders) is a convex combination of its
    triangle's three vertices (and includes the vertices), so per view we cull
    occluder triangles whose 2D pixel box misses the 3x3 probe mask or whose nearest
    vertex lies behind every remaining probe, sampling each needed occluder triangle
    at most once across all views."""
    import numpy as np

    if len(candidates) == 0:
        return np.zeros(0, bool)
    centroid = candidates.mean(1, keepdims=True)
    probes = np.concatenate([centroid, candidates + (centroid - candidates) * 0.25], axis=1)  # (n, 4, 3)
    seen = np.zeros(len(candidates), bool)
    ordered_views = _ordered_views()
    axis_vecs, view_axes = _unique_view_axes(ordered_views)
    axis_mat = np.asarray(axis_vecs, dtype=np.float64)  # (A, 3)

    n_occ = len(occluders)
    cand_proj = np.ascontiguousarray(candidates.reshape(-1, 3)) @ axis_mat.T  # (3*n, A)
    occ_proj = (np.ascontiguousarray(occluders.reshape(-1, 3)) @ axis_mat.T).reshape(n_occ, 3, -1) if n_occ else None
    tri_done = np.zeros(n_occ, dtype=bool)
    chunks: list[tuple[np.ndarray, np.ndarray]] = []
    inv_px = 1.0 / VIEW_PIXEL
    spacing = VIEW_PIXEL * 0.7

    for (d, right, up), (di, ri, ui) in zip(ordered_views, view_axes, strict=True):
        todo = ~seen
        if not todo.any():
            break
        cv_x, cv_y, cv_z = cand_proj[:, ri], cand_proj[:, ui], cand_proj[:, di]
        if occ_proj is not None:
            ov_x, ov_y, ov_z = occ_proj[:, :, ri], occ_proj[:, :, ui], occ_proj[:, :, di]
            x0 = min(float(ov_x.min()), float(cv_x.min()))
            x1 = max(float(ov_x.max()), float(cv_x.max()))
            y0 = min(float(ov_y.min()), float(cv_y.min()))
            y1 = max(float(ov_y.max()), float(cv_y.max()))
        else:
            x0, x1 = float(cv_x.min()), float(cv_x.max())
            y0, y1 = float(cv_y.min()), float(cv_y.max())
        w = int((x1 - x0) * inv_px) + 1
        h = int((y1 - y0) * inv_px) + 1
        basis_t = np.column_stack((right, up, d))  # (3, 3)
        pp = probes[todo].reshape(-1, 3) @ basis_t
        px = np.clip(((pp[:, 0] - x0) * inv_px).astype(np.int64), 0, w - 1)
        py = np.clip(((pp[:, 1] - y0) * inv_px).astype(np.int64), 0, h - 1)
        p_depth = -pp[:, 2]
        need = _need_mask(h, w, px, py)
        sx, sy, sd = cv_x, cv_y, -cv_z
        if occ_proj is not None:
            keep_occ = _cull_occluders(ov_x, ov_y, ov_z, need, x0, y0, inv_px, w, h, float(p_depth.max()))
            if keep_occ.any():
                parts = _gather_occ_proj(occluders, keep_occ, tri_done, chunks, spacing, basis_t)
                if parts:
                    sp = parts[0] if len(parts) == 1 else np.concatenate(parts, axis=0)
                    sx = np.concatenate((sp[:, 0], sx))
                    sy = np.concatenate((sp[:, 1], sy))
                    sd = np.concatenate((-sp[:, 2], sd))
        ix = np.clip(((sx - x0) * inv_px).astype(np.int32), 0, w - 1)
        iy = np.clip(((sy - y0) * inv_px).astype(np.int32), 0, h - 1)
        b = _probe_depth_at(ix, iy, sd, h, w, px, py, need=need)
        visible = p_depth <= b + VIEW_SLACK
        seen[np.flatnonzero(todo)] = visible.reshape(-1, probes.shape[1]).any(1)
    return seen


def lod_triangles(sections, lod):
    """Every triangle at `lod` that hides what lies behind it (all but glass and
    skipped techniques), as an array (n, 3, 3)."""
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays

    out = []
    for section in sections:
        for sub in section.subsections:
            if sub.lod != lod or fm.classify(sub.material)[0] in (fm.GLASS, fm.SKIP):
                continue
            tris = sub.tri_array()
            if len(tris):
                out.append(pool_arrays(section.vertices_for(sub))[0][tris])
    return np.concatenate(out) if out else np.zeros((0, 3, 3))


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
            classes = []
            for k in range(len(tris)):
                texels = every[offsets[k] : offsets[k + 1]]
                if m.kind == "swatch":  # one texel for the whole subsection: only its gloss
                    kind = GLOSS if is_opaque(texels) else None
                else:
                    kind = classify_texels(sub.material, texels, scale)
                classes.append(kind)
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
        seen = seen_from_outside(lod_triangles(sections, lod), candidates)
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
            keep, parts, area = [], {ART: [], DETAIL: [], GREY: [], GLOSS: []}, 0.0
            pool = section.vertices_for(sub)
            for k, tri in enumerate(sub.triangles()):
                if k not in picked:
                    keep += tri
                    continue
                parts.setdefault(kinds[k], []).extend(tri)
                p = np.array([pool[i].position for i in tri])
                area += 0.5 * float(np.linalg.norm(np.cross(p[1] - p[0], p[2] - p[0])))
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
