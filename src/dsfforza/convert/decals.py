"""Exterior paint-through pictures and alpha-tested markings. See forza-decal-re.md §6."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field, replace
from functools import cached_property
from itertools import chain

import numpy as np

from dsfforza.convert import decal_shaders as fx
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import lamp_shaders as ls
from dsfforza.convert import trims
from dsfforza.formats import carbin, dds, vehicle_spool, xds
from dsfforza.formats.chnk import child, leaf_bytes

# Exact kind-0 serialized CHNK container overhead for split trim maps (measured
# from built VEHC chunks: full FORZA_Decal_* trim MACO = 9,952 B; TEXC container
# headers around DXTC = 80 B; research/forza-materials.md).
_TRIM_MACO_BYTES = 9952
_TEXC_OVERHEAD_BYTES = 80

BODY = frozenset({"body", "body_2", "body_3"})
TRIMS = frozenset({"weatherstrip", "race_kit_red", "cage", "engine", "dullplastic"})
CUTOUT = frozenset({"badge", "badge2", "emblem", "stripe_badge", "brake_badge", "defrost_lines", "liverybadge"})
COCKPIT_CUTOUT = frozenset(
    {
        "badge",
        "badge2",
        "cockpit_badge",
        fm.CABIN_BADGES,
        "emblem",
        "stripe_badge",
        "brake_badge",
        "z_gauge_emissive_alpha",
    }
)
WHEEL = frozenset({"wheel_emblem", "wheel_emblem_v2"})
EXTERIOR = BODY | TRIMS | CUTOUT
# The !psIsStockRaceCar branches in the FH1/FM4 pixel programs skip the
# palette mix. Other techniques (including dullplastic) still use it (§10).
STOCK_PAINT = BODY | {"cockpit_body", "lights_body", "headlight_paint"}
STOCK_RGB = STOCK_PAINT | (TRIMS - {"dullplastic"}) | {"stripe_badge", "liverybadge"}
PREFIX = "FORZA_Decal_"


@dataclass(frozen=True)
class Spec:
    clip: float
    mode: tuple[float, float, float, float]  # ink, paint, paint blend, live finish
    gloss: tuple[float, float, float, float]  # specular, exponent, F0, FresnelScalar
    tint: tuple[float, float, float, float]  # wheel TintColor, emblem CubeScale


def spec(tech: str, settings: dict, *, factory_livery=False) -> Spec:
    """Factor the albedo into independent ink and live-paint coefficients (§3.3).

    Emblem multiplies *both* terms by PaintScale after the blend. Unlike
    emblem, the plain badge never reads the palette.
    """
    from dsfforza.convert.dsf_materials import GLOSS_SPECULAR_SCALE

    p = settings.get(tech, {})
    paint = p.get("PaintScale", 1.0)
    # Stock liveryBadge skips both alpha multiplication and the paint add
    # (FM4 PS 0x3bf5c CF11/14, FH1 0xda0bc CF12/15). Alpha only clips.
    ink = p.get("PristinePaintScale", 1.0) if tech in TRIMS or tech in {"defrost_lines", "liverybadge"} else 1.0
    if tech in {"badge", "brake_badge"}:
        ink = p.get("PaintScale", 0.5 if tech == "badge" else 1.0)
    elif tech == "emblem":
        ink = p.get("PaintScale", 0.13)
        paint = ink * ink
    elif tech == "dullplastic":
        ink = 1.0
    finish = tech in STOCK_PAINT or tech == "stripe_badge"
    blend = finish or tech in TRIMS or tech in {"badge2", "emblem"}
    if factory_livery and tech in STOCK_RGB:
        blend = False
    # Keep the existing DSF trim specular units (TODO(fit, #796)).
    g = fm.gloss_params(settings, tech)
    if tech == "stripe_badge":
        # FH1 0xDDABC / FM4 0x3F4F4 CTAB defaults (not in Shared.zip Normal.xml).
        # Separate stripe coat optics from the underlying live body palette (#806).
        index = max(1.0, p.get("FresnelIndex", 1.65))
        f0 = ((index - 1.0) / (index + 1.0)) ** 2
        gloss = (0.0, 1.0, f0, max(0.0, p.get("FresnelScalar", 1.0)))
    elif g is None:
        gloss = (0.0, 1.0, 0.0, 0.0)
    else:
        gloss = (g.specular * GLOSS_SPECULAR_SCALE, g.power, g.f0, g.fresnel_scalar)
    cube = g.cube if tech == "emblem" else 0.0
    tint = tuple(p.get("TintColor." + c, 1.0) for c in "rgb") if tech in WHEEL else (1.0, 1.0, 1.0)
    return Spec(
        0.5 if tech in CUTOUT | WHEEL else -1.0, (ink, paint, float(blend), float(finish)), gloss, (*tint, cube)
    )


def cockpit_spec(tech: str, settings: dict, *, outside: bool, xbox_lod0: bool = True) -> Spec:
    """Shader parameters for alpha-tested cutouts in kind 1 (interior).

    Outside sections (`hooda`, `a_pillar`, `mirrorL`/`R`, ...) reuse `spec(tech, settings)`
    so emblems, badges, and stripes match kind 0/2 and pick up live garage paint.
    Cabin sections (`interior`, `steering_wheel`, `seatL`/`R`) and FH4 `cockpit_badge`
    layers sit alongside `_Interior` (GPCH 169, whose diffuse baseline is Forza's
    `CABIN_BASE_PAINT_SCALE = 0.50`, `research/cockpit.md`):
    - Xbox LOD0 cabin `badge` maps to `cockpit_badge` (`PaintScale = 0.5`, no Phong).
    - `z_gauge_emissive_alpha` (`cockpit_gauge_emissive_alpha`, Normal.xml):
      `CockpitPlasticPaintScale = 1.0`, `CockpitSpecularAmount2 = 0.13`,
      `CockpitSpecularPower2 = 38.0`, `FresnelScalar = 0.0`.
    """
    if outside and tech in CUTOUT:
        return spec(tech, settings)
    from dsfforza.convert.cockpit.geometry import CABIN_BASE_PAINT_SCALE
    from dsfforza.convert.dsf_materials import GLOSS_SPECULAR_SCALE

    if tech == "z_gauge_emissive_alpha":
        p = settings.get("cockpit_gauge_emissive_alpha", settings.get(tech, {}))
        ink = float(p.get("CockpitPlasticPaintScale", 1.0))
        gloss = (
            float(p.get("CockpitSpecularAmount2", 0.13)) * GLOSS_SPECULAR_SCALE,
            float(p.get("CockpitSpecularPower2", 38.0)),
            0.0,
            0.0,
        )
        return Spec(0.5, (ink, 1.0, 0.0, 0.0), gloss, (1.0, 1.0, 1.0, 0.0))
    p = settings.get("cockpit_badge", settings.get(tech, {}))
    ink = float(p.get("PaintScale", CABIN_BASE_PAINT_SCALE)) / CABIN_BASE_PAINT_SCALE
    if xbox_lod0 and tech in {"badge", "cockpit_badge"}:
        # FH1 PS 0xDB13C / FM4 0x3D050 ignore both XML specular fields.
        # Keep the existing zero reflection (Normal.xml FresnelScalar = 0).
        gloss = (0.0, 1.0, 0.0, 0.0)
    else:
        gloss = (
            float(p.get("SpecularAmount", 0.17)) * GLOSS_SPECULAR_SCALE,
            float(p.get("SpecularPower", 20.0)),
            0.0,
            0.0,
        )
    return Spec(0.5, (ink, 1.0, 0.0, 0.0), gloss, (1.0, 1.0, 1.0, 0.0))


def source_uv(section, sub):
    """Race atlas coordinates use UV0, with the submesh transform applied exactly once."""
    uv = carbin.pool_arrays(section.vertices_for(sub))[2][carbin.sub_tri_array(sub)]
    xo, xs, yo, ys = sub.uv_transform[:4]
    return uv * (xs, ys) + (xo, yo)


def _tri_intersects_boxes(tri: np.ndarray, x0: np.ndarray, y0: np.ndarray, x1: np.ndarray, y1: np.ndarray) -> bool:
    """Exact 2D SAT: whether triangle `tri` (3, 2) intersects any box [x0, x1] x [y0, y1]."""
    tx0, ty0 = float(tri[:, 0].min()), float(tri[:, 1].min())
    tx1, ty1 = float(tri[:, 0].max()), float(tri[:, 1].max())
    hit = (x1 >= tx0) & (x0 <= tx1) & (y1 >= ty0) & (y0 <= ty1)
    if not hit.any():
        return False
    for i in range(3):
        v0, v1 = tri[i], tri[(i + 1) % 3]
        nx, ny = float(-(v1[1] - v0[1])), float(v1[0] - v0[0])
        if nx == 0.0 and ny == 0.0:
            continue
        p = tri[:, 0] * nx + tri[:, 1] * ny
        tmin, tmax = float(p.min()), float(p.max())
        bx_min = (x0 if nx >= 0 else x1) * nx + (y0 if ny >= 0 else y1) * ny
        bx_max = (x1 if nx >= 0 else x0) * nx + (y1 if ny >= 0 else y0) * ny
        hit &= (bx_max >= tmin) & (bx_min <= tmax)
        if not hit.any():
            return False
    return True


def _bilinear_quick_hit(pts: np.ndarray, alpha_pos: np.ndarray, w: int, h: int) -> np.ndarray:
    """Fast O(1) bilinear 2x2 footprint check at each triangle's 3 vertices and centroid."""
    probes = np.concatenate((pts, pts.mean(axis=1, keepdims=True)), axis=1)
    px0 = np.clip(np.floor(probes[:, :, 0] - 0.5).astype(np.int64), 0, w - 1)
    py0 = np.clip(np.floor(probes[:, :, 1] - 0.5).astype(np.int64), 0, h - 1)
    px1 = np.clip(px0 + 1, 0, w - 1)
    py1 = np.clip(py0 + 1, 0, h - 1)
    return (alpha_pos[py0, px0] | alpha_pos[py0, px1] | alpha_pos[py1, px0] | alpha_pos[py1, px1]).any(axis=1)


def paint_mask(uv, summed, alpha_pos=None):
    """Exact conservative bilinear support of each UV triangle. Only triangles
    proven entirely alpha zero across their D3D9 bilinear footprint can use the
    shared DSF paint block. Never threshold fractional paint."""
    h, w = np.subtract(summed.shape, 1)
    lo = np.floor(uv.min(1) * (w, h) - 0.5).astype(np.int64)
    hi = np.floor(uv.max(1) * (w, h) - 0.5).astype(np.int64) + 2
    x, y = np.clip(lo, 0, (w, h)).T
    X, Y = np.clip(hi, 0, (w, h)).T
    oob = (lo < 0).any(1) | (hi > (w, h)).any(1)
    broad = ((summed[Y, X] - summed[y, X] - summed[Y, x] + summed[y, x]) > 0) | oob
    check = np.flatnonzero(broad & ~oob)
    if not len(check):
        return broad
    if alpha_pos is None:
        alpha_pos = (summed[1:, 1:] - summed[:-1, 1:] - summed[1:, :-1] + summed[:-1, :-1]) > 0
    out = broad.copy()
    pts = uv[check] * (w, h)
    quick = _bilinear_quick_hit(pts, alpha_pos, w, h)
    for idx_pos in np.flatnonzero(~quick):
        k = int(check[idx_pos])
        x0_i, y0_i, x1_i, y1_i = int(x[k]), int(y[k]), int(X[k]), int(Y[k])
        ys, xs = np.nonzero(alpha_pos[y0_i:y1_i, x0_i:x1_i])
        if not len(xs):
            out[k] = False
            continue
        cx = xs.astype(np.float64) + (x0_i + 0.5)
        cy = ys.astype(np.float64) + (y0_i + 0.5)
        out[k] = _tri_intersects_boxes(pts[idx_pos], cx - 1.0, cy - 1.0, cx + 1.0, cy + 1.0)
    return out


@dataclass
class Route:
    name: str
    uv: np.ndarray
    selected: np.ndarray
    origin: tuple | None = None
    lod: int = 0
    regions: np.ndarray | None = None
    coarse: np.ndarray | None = None  # bool mask over len(uv) routed to `name + ".coarse"`


@dataclass
class Plan:
    routes: dict[int, Route] = field(default_factory=dict)
    textures: dict[str, bytes] = field(default_factory=dict)
    materials: dict[str, tuple[str, Spec | trims.Surface]] = field(default_factory=dict)
    multi_textures: dict[str, list[str]] = field(default_factory=dict)

    def for_lods(self, lods):
        """Select trim MACOs per entry. All passes share the same MACO, and
        full includes the shadow LOD and every detachable panel. Retain the
        global ordinal for UID assignment, including across .coarse aliases.
        Wheel LOD selection is independent of body LODs, so leave the old
        decal and wheel routes alone.
        """
        active = set()
        for r in self.routes.values():
            if r.lod not in lods:
                continue
            if r.coarse is None or not r.coarse.all():
                active.add(r.name)
            if r.coarse is not None and r.coarse.any():
                active.add(r.name + ".coarse")
        materials = [
            (i, name, family, spec)
            for i, (name, (family, spec)) in enumerate(self.materials.items())
            if name in active or not isinstance(spec, trims.Surface)
        ]
        names = {name for _, name, _, _ in materials}
        routes = {
            k: r
            for k, r in self.routes.items()
            if r.name in names or (r.coarse is not None and (r.name + ".coarse") in names)
        }
        return routes, materials

    def report(self):
        counts = dict.fromkeys(self.materials, 0)
        for r in self.routes.values():
            if r.coarse is not None:
                counts[r.name] += int((r.selected & ~r.coarse).sum())
                counts[r.name + ".coarse"] += int((r.selected & r.coarse).sum())
            else:
                counts[r.name] += int(r.selected.sum())
        return {"triangles": counts, "bytes": {k: len(v) for k, v in self.textures.items()}}


def _dds_sizes(w: int, h: int, *, opaque: bool) -> tuple[int, int]:
    """(full DDS bytes, 1-mip minimum DDS bytes) matching dds.dds_file."""
    div = 2 if opaque else 1
    total = dds.DDS_HEADER_SIZE
    last = 0
    cw, ch = w, h
    for n in range(dds.DEFAULT_MIPS):
        last = cw * ch // div
        total += last
        if n + 1 < dds.DEFAULT_MIPS:
            cw, ch = cw // 2, ch // 2
            if cw < 4 or ch < 4:
                break
    return total, dds.DDS_HEADER_SIZE + last


def _find_wrapped_regions(uv: np.ndarray, w: int, h: int):
    """Shift each triangle by its box midpoint's integer tile (exact under
    D3DTADDRESS_WRAP) and return (uv_shifted, boxes, rects, owners), or None if
    any triangle spans a full period (>= 1 in U or V)."""
    from dsfforza.convert import dsf_materials as dm

    if (uv >= 0).all() and (uv <= 1).all():
        uv_s = uv
        u_px, v_px = uv_s[:, :, 0] * w, uv_s[:, :, 1] * h
        boxes = np.stack(
            (
                np.maximum(0, np.floor(u_px.min(axis=1)).astype(np.int64) - 1),
                np.maximum(0, np.floor(v_px.min(axis=1)).astype(np.int64) - 1),
                np.minimum(w, np.ceil(u_px.max(axis=1)).astype(np.int64) + 1),
                np.minimum(h, np.ceil(v_px.max(axis=1)).astype(np.int64) + 1),
            ),
            axis=1,
        )
        rects, owners = dm._find_regions_np_arr(boxes)
        return uv_s, boxes, rects, owners
    lo, hi = uv.min(axis=1), uv.max(axis=1)
    if ((hi - lo) >= 1.0).any():
        return None
    uv_s = uv - np.floor(0.5 * (lo + hi))[:, None, :]
    u_px, v_px = uv_s[:, :, 0] * w, uv_s[:, :, 1] * h
    if (uv_s >= 0).all() and (uv_s <= 1).all():
        boxes = np.stack(
            (
                np.maximum(0, np.floor(u_px.min(axis=1)).astype(np.int64) - 1),
                np.maximum(0, np.floor(v_px.min(axis=1)).astype(np.int64) - 1),
                np.minimum(w, np.ceil(u_px.max(axis=1)).astype(np.int64) + 1),
                np.minimum(h, np.ceil(v_px.max(axis=1)).astype(np.int64) + 1),
            ),
            axis=1,
        )
    else:
        boxes = np.stack(
            (
                np.floor(u_px.min(axis=1)).astype(np.int64) - 1,
                np.floor(v_px.min(axis=1)).astype(np.int64) - 1,
                np.ceil(u_px.max(axis=1)).astype(np.int64) + 1,
                np.ceil(v_px.max(axis=1)).astype(np.int64) + 1,
            ),
            axis=1,
        )
    rects, owners = dm._find_regions_np_arr(boxes)
    return uv_s, boxes, rects, owners


def _padded_boxes(rects):
    arr = np.asarray(rects)
    origin = arr[:, :2] // 4 * 4 - 4
    sizes = (arr[:, 2:] + 3) // 4 * 4 + 4 - origin
    return origin, sizes


def _split_to_fit(boxes: np.ndarray, rects: list, owners: np.ndarray, width: int, height: int):
    """Split any region whose padded size exceeds (width, height) along its
    overflowing axis at the median triangle box centre, if every single
    triangle's own padded box fits within (width, height)."""
    _, t_sizes = _padded_boxes(boxes)
    if (t_sizes[:, 0] > width).any() or (t_sizes[:, 1] > height).any():
        return None
    new_rects = []
    new_owners = np.empty_like(owners)
    stack = [np.flatnonzero(owners == i) for i in range(len(rects) - 1, -1, -1)]
    while stack:
        ids = stack.pop()
        b = boxes[ids]
        r = (int(b[:, 0].min()), int(b[:, 1].min()), int(b[:, 2].max()), int(b[:, 3].max()))
        ox, oy = r[0] // 4 * 4 - 4, r[1] // 4 * 4 - 4
        dx, dy = (r[2] + 3) // 4 * 4 + 4 - ox, (r[3] + 3) // 4 * 4 + 4 - oy
        if dx <= width and dy <= height:
            new_owners[ids] = len(new_rects)
            new_rects.append(r)
            continue
        if len(ids) < 2:
            return None
        axis = 0 if dx > width else 1
        order = ids[np.argsort(b[:, axis] + b[:, axis + 2], kind="stable")]
        mid = len(order) // 2
        stack.append(order[mid:])
        stack.append(order[:mid])
    return new_rects, new_owners


def _layout(uv, w, h):
    """Pack at 1:1 with block-aligned real borders, shifting wrapped triangles
    by whole tile periods under D3DTADDRESS_WRAP. Use the original atlas when a
    triangle spans a full period or packing cannot reduce storage."""
    from dsfforza.convert import dsf_materials as dm

    if not len(uv):
        return None
    found = _find_wrapped_regions(uv, w, h)
    if found is None:
        return None
    uv_s, boxes, rects, owners = found
    origin, sizes = _padded_boxes(rects)
    dims = [
        (x, y)
        for x in (1 << n for n in range(2, w.bit_length()))
        for y in (1 << n for n in range(2, h.bit_length()))
        if x * y < w * h
    ]
    area = int((sizes[:, 0] * sizes[:, 1]).sum())
    for width, height in sorted(dims, key=lambda t: (t[0] * t[1], max(t))):
        if width * height < area:
            continue
        if (sizes > (width, height)).any():
            split = _split_to_fit(boxes, rects, owners, width, height)
            if split is None:
                continue
            r_use, own_use = split
            orig_use, sz_use = _padded_boxes(r_use)
            if int((sz_use[:, 0] * sz_use[:, 1]).sum()) > width * height:
                continue
        else:
            orig_use, sz_use, own_use = origin, sizes, owners
        pos = dm.skyline_pack(sz_use.tolist(), width, height)
        if pos is not None:
            offsets = (np.asarray(pos) - orig_use)[own_use]
            mapped = (uv_s * (w, h) + offsets[:, None, :]) / (width, height)
            return width, height, mapped, list(zip(orig_use, sz_use, pos))
    return None


_UNTILED_CACHE: dict[tuple[str, int, int], tuple[bytes, int, int, bytes]] = {}
_UNTILED_KEEP = 16
_REPEAT_PACK_CACHE: dict[tuple[str, int, int, bool], bytes] = {}
_REPEAT_PACK_KEEP = 16


def _path_stat_key(path) -> tuple[str, int, int]:
    st = path.stat()
    return (str(path.resolve()), st.st_size, st.st_mtime_ns)


def _untiled(path) -> tuple[bytes, int, int, bytes]:
    """Untile an XDS file once per process while unchanged (pack() reads nodamage.xds 4-8x/car)."""
    key = _path_stat_key(path)
    hit = _UNTILED_CACHE.get(key)
    if hit is not None:
        _UNTILED_CACHE[key] = _UNTILED_CACHE.pop(key)
        return hit
    val = xds.untile(path.read_bytes())
    _UNTILED_CACHE[key] = val
    while len(_UNTILED_CACHE) > _UNTILED_KEEP:
        del _UNTILED_CACHE[next(iter(_UNTILED_CACHE))]
    return val


def _apply_layout(slices, uv, w: int, h: int, layout):
    """Rewrite each slice's UVs into the packed atlas and record per-triangle vertex-key offsets."""
    width, height, mapped, rects = layout
    start = 0
    for r, mask in slices:
        count = int(mask.sum())
        end = start + count
        if count:
            # XY-cut and wrapped tile shifts can give two triangles sharing
            # one vertex different translations. Include the translation in
            # the vertex key whenever it varies (and always for RGB trims).
            offsets = np.rint(mapped[start:end, 0] * (width, height) - uv[start:end, 0] * (w, h)).astype(np.int32)
            if r.name.split(".")[0] in trims.RGB or (offsets != offsets[0]).any():
                if r.regions is None:
                    r.regions = np.zeros((len(r.uv), 2), dtype=np.int32)
                r.regions[mask] = offsets
            r.uv[mask] = mapped[start:end]
        start = end
    return width, height, rects


def _decoded_image(path) -> np.ndarray:
    w, h, raw = fm._decoded(path)
    return np.frombuffer(raw, np.uint8).reshape(h, w, 4)


def _encode_rects(
    path, image: np.ndarray, width: int, height: int, rects, *, opaque=False, is_srgb=False, repeat=False
):
    """PWL to DSF sRGB over `rects`, preserving BC3 alpha blocks at mip zero when available."""
    h, w = image.shape[:2]
    rgba = np.zeros((height, width, 4), np.uint8)
    src = None
    fmt = None
    if path is not None:
        blocks, sw, sh, fmt = _untiled(path)
        if fmt == b"DXT5" and (sw, sh) == (w, h):
            src = np.frombuffer(blocks, np.uint8).reshape(h // 4, w // 4, 16)
    for (x, y), (dx, dy), (u, v) in rects:
        if x >= 0 and x + dx <= w and y >= 0 and y + dy <= h:
            rgba[v : v + dy, u : u + dx] = image[y : y + dy, x : x + dx]
        else:
            rgba[v : v + dy, u : u + dx] = image[np.arange(y, y + dy)[:, None] % h, np.arange(x, x + dx) % w]
    if not is_srgb:
        rgba[:, :, :3] = ls.PWL_TO_SRGB_LUT[rgba[:, :, :3]]
    # BC1 shared sheets (bumper frame and undercarriage) have no alpha input.
    fourcc = b"DXT1" if opaque or (repeat and fmt == b"DXT1") else b"DXT5"
    overwrite_mip0_alpha = src is not None and not opaque and fourcc == b"DXT5"
    data = bytearray(dds.dds_file(rgba, width, height, fourcc=fourcc, skip_mip0_alpha=overwrite_mip0_alpha))
    # DDS dwCaps 0x8000 selects the sRGB read, as on DSF's shared paint.
    struct.pack_into("<I", data, 108, struct.unpack_from("<I", data, 108)[0] | 0x8000)
    if src is not None and not opaque:
        dst = np.frombuffer(data, np.uint8, width * height, 128).reshape(height // 4, width // 4, 16)
        for (x, y), (dx, dy), (u, v) in rects:
            dst[v // 4 : (v + dy) // 4, u // 4 : (u + dx) // 4, :8] = src[
                np.arange(y // 4, (y + dy) // 4)[:, None] % (h // 4), np.arange(x // 4, (x + dx) // 4) % (w // 4), :8
            ]
    return bytes(data)


def _pack_multi_rects(paths, images, width: int, height: int, rects, *, opaque=False, is_srgb=False):
    """Pack multiple variant sheets onto shared `rects`, deduplicating identical paths and DDS blobs."""
    by_path: dict[object, int] = {}
    by_blob: dict[bytes, int] = {}
    unique: list[bytes] = []
    slots: list[int] = []
    for path, img in zip(paths, images):
        pkey = path.resolve() if path is not None else None
        if pkey is not None and pkey in by_path:
            slots.append(by_path[pkey])
            continue
        blob = _encode_rects(path, img, width, height, rects, opaque=opaque, is_srgb=is_srgb)
        idx = by_blob.get(blob)
        if idx is None:
            idx = len(unique)
            unique.append(blob)
            by_blob[blob] = idx
        if pkey is not None:
            by_path[pkey] = idx
        slots.append(idx)
    return unique, slots


def _store_multi_textures(
    textures: dict[str, bytes], multi: dict[str, list[str]], family: str, unique, slots
) -> list[str]:
    keys = [family if i == 0 else f"{family}#{i}" for i in range(len(unique))]
    textures.update(zip(keys, unique))
    slot_keys = [keys[i] for i in slots]
    if len(unique) >= 2:
        multi[family] = slot_keys
    return keys


def _group_differs(images: list[np.ndarray], group: list[Route], *, opaque: bool) -> bool:
    """True if any variant differs from sheet 0 across `group`'s wrapped UV pixel support."""
    base = images[0]
    h, w = base.shape[:2]
    if any(img.shape[:2] != (h, w) for img in images[1:]):
        return True
    uv = np.concatenate([r.uv[r.selected] for r in group if r.selected.any()])
    if not len(uv):
        return False
    lo, hi = uv.min(axis=1), uv.max(axis=1)
    ch = 3 if opaque else 4
    if ((hi - lo) >= 1.0).any():
        return any(not np.array_equal(base[:, :, :ch], img[:, :, :ch]) for img in images[1:])
    mask = np.zeros((h, w), dtype=bool)
    u_px, v_px = uv[:, :, 0] * w, uv[:, :, 1] * h
    x0 = np.floor(u_px.min(axis=1)).astype(np.int64) - 1
    y0 = np.floor(v_px.min(axis=1)).astype(np.int64) - 1
    x1 = np.ceil(u_px.max(axis=1)).astype(np.int64) + 1
    y1 = np.ceil(v_px.max(axis=1)).astype(np.int64) + 1
    for a, b, c, d in zip(x0.tolist(), y0.tolist(), x1.tolist(), y1.tolist()):
        xs = np.arange(a, c) % w
        ys = np.arange(b, d) % h
        mask[np.ix_(ys, xs)] = True
    ref = base[mask, :ch]
    return any(not np.array_equal(ref, img[mask, :ch]) for img in images[1:])


def _pack_slices(path, image, slices, *, repeat=False, layout=None, opaque=False):
    """PWL to DSF sRGB, preserving the original BC3 alpha block bits at mip zero."""
    cache_key = None
    if repeat and layout is None:
        try:
            cache_key = (*_path_stat_key(path), bool(opaque))
        except OSError:
            cache_key = None
        if cache_key is not None and cache_key in _REPEAT_PACK_CACHE:
            _REPEAT_PACK_CACHE[cache_key] = _REPEAT_PACK_CACHE.pop(cache_key)
            return _REPEAT_PACK_CACHE[cache_key]
    h, w = image.shape[:2]
    uv = (
        np.concatenate([r.uv[mask] for r, mask in slices])
        if (not repeat and layout is None) or layout is not None
        else None
    )
    # A wrapping, non-block-sized source (512 x 249 in the cache) needs a
    # whole number of BC3 blocks in D3D9. Sample normalized texel centres
    # on the next complete block grid for the mip chain, keeping a period of one.
    if w & (w - 1) or h & (h - 1):
        width, height = 1 << (w - 1).bit_length(), 1 << (h - 1).bit_length()
        x = ((np.arange(width) + 0.5) * w / width).astype(int)
        y = ((np.arange(height) + 0.5) * h / height).astype(int)
        image = image[y[:, None], x]
        w, h = width, height
        layout = None
    elif not repeat and layout is None:
        layout = _layout(uv, w, h)
    if layout is None:
        width, height, rects = w, h, [((0, 0), (w, h), (0, 0))]
    else:
        width, height, rects = _apply_layout(slices, uv, w, h, layout)
    out_bytes = _encode_rects(path, image, width, height, rects, opaque=opaque, repeat=repeat)
    if cache_key is not None:
        _REPEAT_PACK_CACHE[cache_key] = out_bytes
        while len(_REPEAT_PACK_CACHE) > _REPEAT_PACK_KEEP:
            del _REPEAT_PACK_CACHE[next(iter(_REPEAT_PACK_CACHE))]
    return out_bytes


def pack(path, image, routes, *, repeat=False, layout=None, opaque=False):
    """PWL to DSF sRGB, preserving the original BC3 alpha block bits at mip zero."""
    return _pack_slices(path, image, [(r, r.selected) for r in routes], repeat=repeat, layout=layout, opaque=opaque)


def prepare_body(car, lods, *, for_plates=False):
    """Geometry seen by the converter and both plate tools, before plate placement.

    Preserve original triangles for direct UV sampling. Only techniques
    outside the verified families can still need synthetic cutouts or
    analysis of flat, dark and chrome trim (research/forza-materials.md).
    """
    from dsfforza.convert import cutout, trim_art

    atlases = fm.AtlasCache(car.folder, read_only=True)
    available = trims.settings(car.folder).keys()
    # Without the shared map, keep #797's nodamage cutout for atlas-range UVs.
    body, cut = cutout.cut_alpha_tested(car.body, atlases, lods=lods, native=CUTOUT | (trims.CLIPPED & available))
    body, art = trim_art.split_trim_art(body, atlases, lods=lods, native=TRIMS | CUTOUT | available)
    return plate_body(body, car.folder, lods) if for_plates else body, cut, art


def plate_body(body, folder, lods):
    """Preserve #797 mounting-face classes in the plate planner alone.

    The planner uses material features only at LOD 1. At other levels
    lod_depths reads positions, unchanged by splitting a trim subsection.
    Only classify techniques skipped by prepare_body for native shading.
    """
    return classified_body(body, folder, {1} & lods)


def classified_body(body, folder, lods):
    """Restore the pre-native material classes for consumers outside the race shaders."""
    from dsfforza.convert import trim_art

    if not lods or not (native := trims.settings(folder).keys()):
        return body
    skip = {sub.material.lower() for s in body for sub in s.subsections if sub.lod in lods} - native
    return trim_art.split_trim_art(body, fm.AtlasCache(folder, read_only=True), lods=lods, native=skip)[0]


def _eligible(section, sub, tech, native):
    if tech in native and getattr(sub, "exposed_uv", None) is not None:
        return False  # The existing DSF engine-bay projection owns UV0 here.
    if tech in trims.CARBON and getattr(section.vertices_for(sub), "quaternions", None) is None:
        return False
    return len(carbin.sub_tri_array(sub)) > 0


def shared_trim_ids(sections, lods, native):
    """Subsections whose race shader binds a dedicated Shared.zip texture.

    Match plan's requirements before damage can replace their UV0. In
    particular, missing shared media or a missing carbon tangent still
    needs the existing fallback. See forza-materials.md, "Engine pictures
    and storage".
    """
    shared = trims.SHARED.keys() & native
    if not shared:
        return set()
    return {
        id(sub)
        for section in sections
        for sub in section.subsections
        if sub.lod in lods
        and (tech := sub.material.lower()) in shared
        and _eligible(section, sub, tech, native)
        and np.isfinite(source_uv(section, sub)).all()
    }


def _inside_rects(uv: np.ndarray, rects: list, w: int, h: int) -> np.ndarray:
    """Boolean mask of triangles whose tile-shifted UVs lie inside any packed rect's core."""
    lo, hi = uv.min(axis=1), uv.max(axis=1)
    if ((hi - lo) >= 1.0).any():
        ok_span = ~((hi - lo) >= 1.0).any(axis=1)
    else:
        ok_span = np.ones(len(uv), dtype=bool)
    uv_s = uv - np.floor(0.5 * (lo + hi))[:, None, :]
    u_px, v_px = uv_s[:, :, 0] * w, uv_s[:, :, 1] * h
    u_lo, u_hi = u_px.min(axis=1), u_px.max(axis=1)
    v_lo, v_hi = v_px.min(axis=1), v_px.max(axis=1)
    hit = np.zeros(len(uv), dtype=bool)
    for orig, sz, _ in rects:
        x0, y0 = int(orig[0]) + 4, int(orig[1]) + 4
        x1, y1 = int(orig[0] + sz[0]) - 4, int(orig[1] + sz[1]) - 4
        hit |= ok_span & (u_lo >= x0) & (u_hi <= x1) & (v_lo >= y0) & (v_hi <= y1)
    return hit


def _split_route_triangles(r: Route, w: int, h: int, area: int):
    """Split `r`'s selected triangles into (packable_mask, outlier_mask) at triangle level."""
    sel = r.selected
    u = r.uv[sel]
    span = np.ptp(u, axis=1)
    ext = span * (w, h)
    bad = (span >= 1.0).any(axis=1) | ((ext[:, 0] * ext[:, 1]) > area)
    if bad.all():
        return None, sel.copy()
    if not bad.any():
        return sel.copy(), None
    idx = np.flatnonzero(sel)
    good_m = np.zeros(len(r.uv), dtype=bool)
    bad_m = np.zeros(len(r.uv), dtype=bool)
    good_m[idx[~bad]] = True
    bad_m[idx[bad]] = True
    return good_m, bad_m


def _merge_slices(slices: list[tuple[Route, np.ndarray]]) -> list[tuple[Route, np.ndarray]]:
    """Combine multiple masks for the same Route preserving first-seen order."""
    merged: dict[int, tuple[Route, np.ndarray]] = {}
    for r, mask in slices:
        key = id(r)
        if key in merged:
            merged[key] = (r, merged[key][1] | mask)
        else:
            merged[key] = (r, mask.copy())
    return list(merged.values())


def _absorb_candidates(near, candidates, detail, w, h, area):
    """Absorb candidate (Route, mask) slices into `near` when `detail`'s area suffices."""
    near_uv = np.concatenate([r.uv[m] for r, m in near + candidates])
    layout = _layout(near_uv, w, h)
    if layout and layout[0] * layout[1] <= area:
        near.extend(candidates)
        return layout, []
    rejected = []
    for r, mask in candidates:
        trial = _layout(np.concatenate([x.uv[xm] for x, xm in near] + [r.uv[mask]]), w, h)
        if trial and trial[0] * trial[1] <= area:
            near.append((r, mask))
            detail = trial
            continue
        in_rect = _inside_rects(r.uv[mask], detail[3], w, h)
        if in_rect.any():
            idx = np.flatnonzero(mask)
            in_m = np.zeros(len(r.uv), dtype=bool)
            out_m = np.zeros(len(r.uv), dtype=bool)
            in_m[idx[in_rect]] = True
            out_m[idx[~in_rect]] = True
            trial2 = _layout(np.concatenate([x.uv[xm] for x, xm in near] + [r.uv[in_m]]), w, h)
            if trial2 and trial2[0] * trial2[1] <= area:
                near.append((r, in_m))
                detail = trial2
                if out_m.any():
                    rejected.append((r, out_m))
                continue
        rejected.append((r, mask))
    return detail, rejected


def _share_detail(near, far, detail, w, h):
    """Reuse the nearest chart at later LODs whenever its area suffices,
    separating wrapping or oversized outliers at the triangle level."""
    area = detail[0] * detail[1]
    remaining = []
    for lod in sorted({r.lod for r in far}):
        candidates = []
        for r in far:
            if r.lod != lod:
                continue
            good_m, bad_m = _split_route_triangles(r, w, h, area)
            if bad_m is not None:
                remaining.append((r, bad_m))
            if good_m is not None:
                candidates.append((r, good_m))
        if candidates:
            detail, rejected = _absorb_candidates(near, candidates, detail, w, h, area)
            remaining.extend(rejected)
    return detail, _merge_slices(remaining)


def _worth_splitting(layout, detail, coarse_layout, w, h, *, opaque: bool, near_in_full: bool) -> bool:
    """Only emit a separate .coarse map when it saves serialized kind-0 bytes
    immediately, isolates an unpackable combined layout, or frees at least one
    VEHC read sector under mip shedding after accounting for MACO/TEXC overhead."""
    if layout is None:
        return True
    b_comb, _ = _dds_sizes(layout[0], layout[1], opaque=opaque)
    b_near, _ = _dds_sizes(detail[0], detail[1], opaque=opaque)
    cw, ch = (coarse_layout[0], coarse_layout[1]) if coarse_layout is not None else (w, h)
    b_coarse, b_coarse_min = _dds_sizes(cw, ch, opaque=opaque)
    overhead = (_TRIM_MACO_BYTES + _TEXC_OVERHEAD_BYTES) if near_in_full else _TEXC_OVERHEAD_BYTES
    if b_near + b_coarse + overhead < b_comb:
        return True
    return b_comb - (b_near + b_coarse_min + overhead) >= vehicle_spool.SECTOR


def _trim_maps(group, w, h, *, opaque: bool = True):
    """Keep lower LOD outliers from expanding the nearest LOD's source footprint."""
    all_slices = [(r, r.selected) for r in group]
    layout = _layout(np.concatenate([r.uv[m] for r, m in all_slices]), w, h)
    first = min(r.lod for r in group)
    near = [(r, r.selected.copy()) for r in group if r.lod == first]
    if len(near) != len(group):
        detail = _layout(np.concatenate([r.uv[m] for r, m in near]), w, h)
        if detail and (not layout or detail[0] * detail[1] < layout[0] * layout[1]):
            far = [r for r in group if r.lod != first]
            detail, coarse = _share_detail(near, far, detail, w, h)
            if not coarse:
                yield "", near, detail
                return
            coarse_layout = _layout(np.concatenate([r.uv[m] for r, m in coarse]), w, h)
            near_in_full = any(r.lod != first for r, _ in near)
            if _worth_splitting(layout, detail, coarse_layout, w, h, opaque=opaque, near_in_full=near_in_full):
                yield "", near, detail
                yield ".coarse", coarse, coarse_layout
                return
    yield "", all_slices, layout


def _pack_trim_group(result, path, image, name, group, w: int, h: int, shared: list) -> None:
    opaque = name != "frame"
    maps = list(_trim_maps(group, w, h, opaque=opaque))
    near_ids = {id(r) for suffix, parts, _ in maps if not suffix for r, _ in parts}
    for suffix, parts, layout in maps:
        key = name + suffix
        for r, mask in parts:
            if suffix and id(r) in near_ids:
                r.coarse = mask
            else:
                r.name = key
        family = "trim_" + key
        if layout is None and name == "frame":
            shared.extend(parts)
            family = fm.NODAMAGE
        else:
            result.textures[family] = _pack_slices(path, image, parts, layout=layout, opaque=opaque)
        result.materials[key] = (family, result.materials[name][1])


def _pack_body(result, folder, image, routes, *, base_paths=None, base_images=None):
    """Pack the race RGB charts separately from the livery and cabin (#315).

    Frame can share the original sheet if it wraps or cannot be
    reduced. Each cropped map is a texel translation with real neighbours
    around every rectangle. Only frame needs the source alpha.

    For multi-base Xbox cars (`len(base_paths) >= 2`), keep all active main
    sheets uncropped in kind 0 so kind 2 and retained kind-1 main-shell parts
    share the same TEXC UIDs, and route any RGB-varying trims to those sheets
    with zero duplicate TEXC bytes (#1209).
    """
    multi = base_paths is not None and len(base_paths) >= 2
    path = base_paths[0] if multi else fm.texture_path(folder, fm.NODAMAGE)
    h, w = image.shape[:2]
    shared: list[tuple[Route, np.ndarray]] = []
    groups: dict[str, list[Route]] = {}
    for r in routes:
        if r.name in trims.RGB:
            groups.setdefault(r.name, []).append(r)
        else:
            shared.append((r, r.selected))
    varying_trims = False
    for name, group in groups.items():
        if multi and base_images is not None and _group_differs(base_images, group, opaque=name != "frame"):
            varying_trims = True
            result.materials[name] = (fm.NODAMAGE, result.materials[name][1])
        else:
            _pack_trim_group(result, path, image, name, group, w, h, shared)
    if shared or varying_trims:
        if multi and base_images is not None:
            rects = [((0, 0), (w, h), (0, 0))]
            unique, slots = _pack_multi_rects(base_paths, base_images, w, h, rects, opaque=False)
            _store_multi_textures(result.textures, result.multi_textures, fm.NODAMAGE, unique, slots)
        else:
            result.textures[fm.NODAMAGE] = _pack_slices(path, image, shared)


def _pack_family(result, folder, family, groups, image, routes, *, base_paths=None, base_images=None):
    if not routes:
        return
    if family == fm.NODAMAGE:
        _pack_body(result, folder, image, routes, base_paths=base_paths, base_images=base_images)
    elif family == "solid":
        result.textures[family] = dds.dds_file(bytes([255]) * 64, 4, 4)
    else:
        path = folder.parent / trims.FOLDER / family if family in groups else fm.texture_path(folder, family)
        result.textures[family] = pack(path, image, routes, repeat=family in groups)


def _nodamage_techniques(native, *, factory_livery):
    techniques = (EXTERIOR - {"badge2"}) | (trims.RGB & native.keys())
    if factory_livery:
        return techniques | (STOCK_PAINT - {"lights_body"})
    return techniques - {"liverybadge"}


def _union_alpha_mask(images: list[np.ndarray], *, threshold: int) -> tuple[np.ndarray, np.ndarray]:
    """Union of `alpha >= threshold` (or `> 0` when threshold == 1) across variant sheets."""
    h, w = images[0].shape[:2]
    mask = images[0][:, :, 3] >= threshold
    for img in images[1:]:
        if img.shape[:2] == (h, w):
            mask = mask | (img[:, :, 3] >= threshold)
        else:
            mask = np.ones((h, w), dtype=bool)
            break
    summed = np.pad(mask, ((1, 0), (1, 0))).cumsum(0, dtype=np.int32).cumsum(1, dtype=np.int32)
    return summed, mask


def _load_family_images(family, groups, root, atlases, multi_bases):
    if family == "solid":
        return None, None
    if family == fm.NODAMAGE and multi_bases is not None:
        variant_images = [_decoded_image(p) for p in multi_bases]
        return variant_images[0], variant_images
    w, h, raw = fm._decoded(root / family) if family in groups else atlases.get(family)
    return np.frombuffer(raw, np.uint8).reshape(h, w, 4), None


def _plan_family(
    result,
    folder,
    family,
    parts,
    levels,
    techniques,
    settings,
    *,
    native,
    groups,
    root,
    atlases,
    factory_livery,
    encode,
    multi_bases,
):
    routes = []
    alpha_pos = summed = image = variant_images = None
    for section in parts:
        for sub in section.subsections:
            tech = sub.material.lower()
            if sub.lod not in levels or tech not in techniques or not _eligible(section, sub, tech, native):
                continue
            if image is None and family != "solid":
                try:
                    image, variant_images = _load_family_images(family, groups, root, atlases, multi_bases)
                except FileNotFoundError:
                    continue
            uv = source_uv(section, sub)
            if not np.isfinite(uv).all():
                continue
            # A transparent texel still multiplies live paint by PaintScale.
            # Shared DSF paint can replace it only for the identity scale.
            if not factory_livery and tech in BODY and settings.get(tech, {}).get("PaintScale", 1.0) == 1:
                if summed is None:
                    summed, alpha_pos = _union_alpha_mask(variant_images or [image], threshold=1)
                chosen = paint_mask(uv, summed, alpha_pos)
                if not chosen.any():
                    continue
            else:
                chosen = np.ones(len(uv), bool)
            s = (
                trims.surface(tech, native[tech])
                if tech in native
                else spec(tech, settings, factory_livery=factory_livery)
            )
            r = Route(tech, uv, chosen, lod=sub.lod)
            if family in groups:
                r.origin = trims.transform(uv, family, s.scale)
            routes.append(r)
            result.routes[id(sub)] = r
            result.materials[tech] = (family, s)
    if encode:
        _pack_family(
            result,
            folder,
            family,
            groups,
            image,
            routes,
            base_paths=multi_bases if family == fm.NODAMAGE else None,
            base_images=variant_images if family == fm.NODAMAGE else None,
        )


def plan(folder, sections, lods, wheels, *, factory_livery=False, encode=True, base_paths=None):
    result = Plan()
    atlases = fm.AtlasCache(folder, read_only=True)
    body_settings = fm.shader_settings(folder)
    native = trims.settings(folder)
    root = folder.parent / trims.FOLDER
    groups = {}
    for tech in native.keys() - trims.RGB:
        groups.setdefault(trims.SHARED.get(tech, "solid"), set()).add(tech)
    body_techs = _nodamage_techniques(native, factory_livery=factory_livery)
    multi_bases = list(base_paths) if base_paths and len(base_paths) >= 2 else None
    for family, parts, levels, techniques, settings in (
        (fm.NODAMAGE, sections, lods, body_techs, body_settings),
        (fm.LIGHTS, sections, lods, {"lights_body"} if factory_livery else set(), body_settings),
        *((family, sections, lods, groups[family], body_settings) for family in sorted(groups)),
        (fm.BADGE2, sections, lods, {"badge2"}, body_settings),
        (fm.WHEEL, *wheels, WHEEL, fm.wheel_shader_settings(folder)),
    ):
        _plan_family(
            result,
            folder,
            family,
            parts,
            levels,
            techniques,
            settings,
            native=native,
            groups=groups,
            root=root,
            atlases=atlases,
            factory_livery=factory_livery,
            encode=encode,
            multi_bases=multi_bases,
        )
    if encode and trims.CARBON & result.materials.keys():
        result.textures[trims.NORMAL] = trims.normal_map(root / trims.NORMAL)
    return result


def _maco(stream, template, uid, name, tex, s, lod1, normal=None):
    multi = isinstance(tex, (list, tuple))
    diffuse_uid = tex[0] if multi else tex
    textures = fx.make_base_marps(list(tex)) if multi else [ls.marp_tex("g_texDiffuseMap", tex)]
    program = fx.EXTERIOR if lod1 else fx.FULL
    blended_trim = isinstance(s, trims.Surface) and s.clip >= 0
    clip = ls.marp_float("g_fAlphaClip", 0.0 if blended_trim else s.clip)
    if isinstance(s, trims.Surface):
        program = fx.TRIM_EXTERIOR if lod1 else fx.TRIM_FULL
        material = [
            ls.marp_vec4("g_v4TrimMode", s.mode),
            ls.marp_vec4("g_v4TrimGloss", s.gloss),
            ls.marp_vec4("g_v4TrimTint", s.tint),
            ls.marp_vec4("g_v4TrimThread", s.thread),
            ls.marp_float("g_fTrimReflection", s.reflection),
            ls.marp_tex("g_texWeaveMap", normal if name in trims.CARBON else diffuse_uid),
        ]
    else:
        material = [
            ls.marp_vec4("g_v4DecalMode", s.mode),
            ls.marp_vec4("g_v4DecalGloss", s.gloss),
            ls.marp_vec4("g_v4DecalTint", s.tint),
        ]
    params = [
        *textures,
        clip,
        *material,
        ls.marp_tex("g_texDecalNormalMap", ls.SHARED_DECAL_NORMAL_UID),
        # GLOBAL_Chassis(_LOD1) shared dirt/rust sampler.
        ls.marp_tex("g_texDirtinessDecalMap", bytes.fromhex("001251560b05e528")),
    ]
    if not lod1:
        params.append(ls.marp_tex("g_texCubeMap", ls.SHARED_CUBEMAP_UID))
    if blended_trim:
        # Forza bucket 0x29 (FH1 0x82da8cb0/0x82da1148, FM4 0x82900f58/0x828fa8a8):
        # single-sided back-face culled (D3DCULL_CW) with fractional SRCALPHA/INVSRCALPHA
        # blending (no ALPHATEST/ALPHATOMASK). Keep z-write off in DSF's transparent pass so
        # a==0 mesh holes never occlude glass/lamps behind the grille, and preserve RT depth-in-alpha.
        params.extend(
            [
                ls.marp_rs("rs_alphablendenable", 1),
                ls.marp_rs("rs_srcblend", ls.RS_BLEND_SRCALPHA),
                ls.marp_rs("rs_destblend", ls.RS_BLEND_INVSRCALPHA),
                ls.marp_rs("rs_blendfunction", ls.RS_BLENDOP_ADD),
                ls.marp_rs("rs_srcblendalpha", ls.RS_BLEND_ZERO),
                ls.marp_rs("rs_destblendalpha", ls.RS_BLEND_ONE),
                ls.marp_rs("rs_blendfunctionalpha", ls.RS_BLENDOP_ADD),
                ls.marp_rs("rs_cullmode", ls.RS_CULL_CW),
                ls.marp_rs("rs_zwriteenable", 0),
                ls.marp_sortmode(1),
            ]
        )
    else:
        params.append(ls.marp_sortmode(0))
    program_uid = fx.MULTI_BASE_UIDS[fx.MULTI_BASE_NAMES[program]] if multi else (fx.UIDS | fx.TRIM_UIDS)[program]
    maco = ls.build_optics_maco(stream, template, uid, PREFIX + name, program_uid, params, opaque=True)
    if s.clip < 0:
        return maco  # solid panel, keep vanilla depth programs
    depth_clip = ls.marp_float("g_fAlphaClip", s.clip)
    depth_uid = fx.MULTI_BASE_UIDS[fx.MULTI_BASE_NAMES[fx.DEPTH]] if multi else fx.UIDS[fx.DEPTH]
    sample = next(p for m in maco.children if m.tag == "MARC" for p in m.children if p.tag == "MARP")
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        header = child(marc, "MARH")
        mh = list(struct.unpack_from("<10I", leaf_bytes(stream, header)))
        if mh[0] in (fx.DAMAGED_DEPTH, fx.CLEAN_DEPTH):
            values = [
                *textures,
                depth_clip,
                ls.marp_float("g_fDamageEnabled", float(mh[0] == fx.DAMAGED_DEPTH)),
                ls.marp_sortmode(0),
            ]
            mh[4:6] = struct.unpack("<II", depth_uid)
            mh[6], mh[8] = mh[0], len(values)
            header.payload = struct.pack("<10I", *mh)
            marc.children = [header] + [ls._make_marp_entry(sample, v) for v in values]
    return maco


def install(stream, full, exterior, bindings, data, seed, *, trim_lods):
    """One shared TEXC per source in kind 0. Both entries define their own MACOs."""
    from dsfforza.convert import dsf_materials as dm

    def uid(namespace, index):
        return dm.gloss_uid(seed[:3] + bytes([seed[3] ^ namespace]), index)

    drsp = child(child(full, "MDXN"), "DRSP")
    tex_uids = {}
    for i, (family, blob) in enumerate(data.textures.items()):
        tex_uid = tex_uids[family] = uid(0x71, i)
        tex = dm.texture_entry(child(drsp, "TEXC"), blob, tex_uid)
        dm._upsert_drsp_entry(drsp, stream, "TEXC", "UIDC", tex_uid, tex)
    for lod1, (vehc, binding) in enumerate(zip((full, exterior), bindings)):
        if binding is None:
            continue
        drsp = child(child(vehc, "MDXN"), "DRSP")
        binding.decals, materials = data.for_lods(trim_lods[lod1])
        for i, name, family, s in materials:
            key = uid(0x72 + lod1, i)
            tex_arg = (
                [tex_uids[k] for k in data.multi_textures[family]]
                if family in data.multi_textures
                else tex_uids[family]
            )
            maco = _maco(
                stream,
                binding._lights_template or bindings[0]._lights_template,
                key,
                name,
                tex_arg,
                s,
                bool(lod1),
                tex_uids.get(trims.NORMAL),
            )
            dm._upsert_drsp_entry(drsp, stream, "MACO", "MAHE", key, maco)
            binding.installed.materials[PREFIX + name] = key
            if isinstance(s, trims.Surface) and s.clip >= 0:
                binding.installed.layout[key] = (32, 7)
                # Forza bucket 0x29 draws after opaques and strictly before lamp optics & glass (0x2a..0x3e).
                binding.installed.optics_order[key] = -3
            else:
                binding.installed.layout[key] = (32, 5)
    return {name: uid.hex() for name, uid in tex_uids.items()}


def fit(full, report, check, log):
    """When a serialized VEHC exceeds the existing spool budget, spend decal
    mips before sacrificing geometry. Keep at least one level and never
    touch shared chassis, lighting or host textures."""
    if not report or not report.get("uids"):
        return
    drsp = child(child(full, "MDXN"), "DRSP")
    names = {bytes.fromhex(v): k for k, v in report["uids"].items()}
    textures = {
        names[e.payload]: child(t, "DXTC")
        for t in drsp.children
        if t.tag == "TEXC" and (e := child(t, "UIDC")).payload in names
    }

    def overflow():
        return any(p.startswith(("VEHC read size", "MDXN ")) for p in check(full))

    if not overflow():
        return
    stacks = {name: [] for name in textures}
    while overflow():
        choices = [
            (name.endswith(".coarse") or name in trims.SHARED.values(), len(t.payload), name)
            for name, t in textures.items()
            if name not in trims.KEEP_MIPS and struct.unpack_from("<I", t.payload, 28)[0] > 1
        ]
        if not choices:
            break
        _, _, name = max(choices)
        tex = textures[name]
        stacks[name].append(tex.payload)
        tex.payload = _next_mip(tex.payload)
    # Prioritize the car's own artwork at the nearest LOD over duplicate
    # distant charts and global tiles. Reclaim all spare space after the
    # serialized size check, smallest mip first. The spool limits are unchanged.
    _restore_mips(textures, stacks, overflow)
    for name, history in stacks.items():
        if not history:
            continue
        h, w = struct.unpack_from("<II", history[0], 12)
        height, width = struct.unpack_from("<II", textures[name].payload, 12)
        report["bytes"][name] = len(textures[name].payload)
        report.setdefault("mips_skipped", {})[name] = len(history)
        log(f"decals: {name} {w}x{h} -> {width}x{height} to fit full vehicle spool")


def _next_mip(blob):
    h, w = struct.unpack_from("<II", blob, 12)
    levels = struct.unpack_from("<I", blob, 28)[0]
    fourcc = blob[84:88]
    size = w * h // (2 if fourcc == b"DXT1" else 1)
    return dds.dds_header(w // 2, h // 2, levels - 1, blob, fourcc=fourcc) + blob[128 + size :]


def _is_secondary(name: str) -> bool:
    return name.endswith(".coarse") or name in trims.SHARED.values()


def _restore_mips(textures, stacks, overflow):
    candidates = {name for name, stack in stacks.items() if stack}
    while candidates:
        name = min(candidates, key=lambda n: (_is_secondary(n), len(stacks[n][-1]), n))
        tex = textures[name]
        previous, tex.payload = tex.payload, stacks[name][-1]
        if overflow():
            tex.payload = previous
            candidates.remove(name)
        else:
            stacks[name].pop()
            if not stacks[name]:
                candidates.remove(name)


# --- kind 1 (interior) alpha-tested decals ----------------------------------------------


@dataclass
class CockpitAtlasLayout:
    """1:1 block-aligned UV layout for one kind-1 decal family, supporting both unculled
    and lazily-culled ChaseCabin subsections without pre-indexed triangle tables."""

    src_size: tuple[int, int]
    dst_size: tuple[int, int]
    rects: list | None  # [(orig, sz, pos), ...] or None for full-atlas identity
    summed_128: np.ndarray | None = None
    alpha_128: np.ndarray | None = None
    wrapped: bool = False
    _core: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = field(default=None, init=False, repr=False)
    _pad: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = field(default=None, init=False, repr=False)
    _delta: np.ndarray | None = field(default=None, init=False, repr=False)

    @cached_property
    def opaque(self) -> CockpitAtlasLayout:
        return replace(self, summed_128=None, alpha_128=None)

    def __post_init__(self) -> None:
        if not self.rects:
            return
        orig = np.array([r[0] for r in self.rects], dtype=np.float64)
        sz = np.array([r[1] for r in self.rects], dtype=np.float64)
        pos = np.array([r[2] for r in self.rects], dtype=np.float64)
        self._core = (orig[:, 0] + 4.0, orig[:, 1] + 4.0, orig[:, 0] + sz[:, 0] - 4.0, orig[:, 1] + sz[:, 1] - 4.0)
        self._pad = (orig[:, 0], orig[:, 1], orig[:, 0] + sz[:, 0], orig[:, 1] + sz[:, 1])
        self._delta = pos - orig

    def _map_kept_uvs(self, uv: np.ndarray) -> tuple[np.ndarray, np.ndarray | None, tuple]:
        if not self.rects or self._core is None or self._pad is None or self._delta is None:
            return uv, None, ("decal",)
        w, h = self.src_size
        dst_w, dst_h = self.dst_size
        if self.wrapped:
            lo, hi = uv.min(axis=1), uv.max(axis=1)
            uv_s = uv - np.floor(0.5 * (lo + hi))[:, None, :]
        else:
            uv_s = uv
        u_px, v_px = uv_s[:, :, 0] * w, uv_s[:, :, 1] * h
        u_lo, u_hi = u_px.min(axis=1), u_px.max(axis=1)
        v_lo, v_hi = v_px.min(axis=1), v_px.max(axis=1)
        cx0, cy0, cx1, cy1 = self._core
        eps = 1e-4
        hits = (
            (u_lo[:, None] >= cx0 - eps)
            & (u_hi[:, None] <= cx1 + eps)
            & (v_lo[:, None] >= cy0 - eps)
            & (v_hi[:, None] <= cy1 + eps)
        )
        matched = hits.any(axis=1)
        idx = hits.argmax(axis=1)
        if not matched.all():
            px0, py0, px1, py1 = self._pad
            miss = np.flatnonzero(~matched)
            phits = (
                (u_lo[miss, None] >= px0 - eps)
                & (u_hi[miss, None] <= px1 + eps)
                & (v_lo[miss, None] >= py0 - eps)
                & (v_hi[miss, None] <= py1 + eps)
            )
            idx[miss] = phits.argmax(axis=1)
        deltas = self._delta[idx]
        mapped = (uv_s * (w, h) + deltas[:, None, :]) / (dst_w, dst_h)
        offsets = np.rint(mapped[:, 0] * (dst_w, dst_h) - uv[:, 0] * (w, h)).astype(np.int32)
        if (offsets == offsets[0]).all():
            if len(self.rects) == 1 and not self.wrapped:
                return mapped, None, ("decal",)
            return mapped, None, ((int(offsets[0, 0]), int(offsets[0, 1])),)
        uniq, inv = np.unique(offsets, axis=0, return_inverse=True)
        return mapped, inv.reshape(-1).astype(np.int32), tuple(map(tuple, uniq.tolist()))

    def map_batch(
        self, raw_uv0: np.ndarray, uv_transform: tuple
    ) -> tuple[np.ndarray | None, np.ndarray | None, np.ndarray | None, tuple]:
        xo, xs, yo, ys = uv_transform[:4]
        uv = raw_uv0 * (xs, ys) + (xo, yo)
        keep_mask = None
        if self.summed_128 is not None:
            keep = paint_mask(uv, self.summed_128, self.alpha_128)
            if not keep.any():
                return keep, None, None, ("decal",)
            if not keep.all():
                keep_mask = keep
                uv = uv[keep]
        mapped, tag_ids, tags = self._map_kept_uvs(uv)
        return keep_mask, mapped, tag_ids, tags

    def map_single(self, raw_uvs, uv_transform: tuple) -> tuple[list[tuple[float, float]] | None, object]:
        raw = np.asarray(raw_uvs, dtype=np.float64).reshape(1, -1, 2)
        keep, mapped, tag_ids, tags = self.map_batch(raw, uv_transform)
        if keep is not None and not keep[0]:
            return None, "drop"
        tag = tags[0] if tag_ids is None else tags[int(tag_ids[0])]
        return [tuple(p) for p in mapped[0].tolist()], tag


@dataclass
class CockpitDecalPlan:
    routes: dict[int, Route] = field(default_factory=dict)
    sub_info: dict[int, tuple[str, str]] = field(default_factory=dict)  # id(sub) -> (mat_name, family)
    empty_subs: set[int] = field(default_factory=set)
    routed_keys: set[tuple[str, str]] = field(default_factory=set)  # (section.name, tech_lower)
    textures: dict[str, bytes] = field(default_factory=dict)
    min_bytes: dict[str, int] = field(default_factory=dict)
    layouts: dict[str, CockpitAtlasLayout] = field(default_factory=dict)
    materials: dict[str, tuple[str, Spec | fx.EmbossSpec | trims.Surface]] = field(default_factory=dict)
    emboss_normals: dict[str, str] = field(default_factory=dict)  # emboss mat_name -> normal texture family
    triangles: dict[str, int] = field(default_factory=dict)
    multi_textures: dict[str, list[str]] = field(default_factory=dict)
    shared_textures: dict[str, list[bytes]] = field(default_factory=dict)
    inline_images: dict[str, tuple[np.ndarray, np.ndarray | None, np.ndarray | None]] = field(default_factory=dict)

    def layout_for(self, info: tuple[str, str]) -> CockpitAtlasLayout:
        """Stock paint and fractional blended trims skip binary alpha-128 cutout culling."""
        name, family = info
        layout = self.layouts[family]
        if self.materials[name][1].clip <= 0:
            return layout.opaque
        return layout

    def report(self, mips_skipped: dict[str, int] | None = None, final_bytes: dict[str, int] | None = None) -> dict:
        out: dict = {
            "materials": sorted(self.materials),
            "triangles": dict(self.triangles),
            "bytes": dict(final_bytes) if final_bytes is not None else {k: len(v) for k, v in self.textures.items()},
        }
        if mips_skipped:
            out["mips_skipped"] = dict(mips_skipped)
        return out


def _cockpit_source_path(folder, family: str, *, lod0: bool):
    if family.startswith(("dial_alpha_", "banner_")) or fm.decoded_atlas(folder) is not None:
        return None, True
    use_lod0 = lod0 and family not in fm.COCKPIT_MAIN.values()
    base_fam = fm.base_family(family)
    try:
        return fm.texture_path(folder, base_fam, lod0=use_lod0), False
    except FileNotFoundError:
        return None, False


def _pack_cockpit_family(
    folder,
    family: str,
    image: np.ndarray,
    uvs: np.ndarray,
    summed_128: np.ndarray | None,
    alpha_128: np.ndarray | None,
    *,
    lod0: bool,
) -> tuple[bytes, int, CockpitAtlasLayout]:
    """Pack one kind-1 decal family into 1:1 block-aligned DXT5 with sRGB dwCaps 0x8000.

    FM4/FH1 `.xds` sources convert Xenos PWL RGB to DSF sRGB and copy the original BC3
    alpha blocks verbatim at mip zero. FH4 `scene_atlas` buffers are already sRGB.
    """
    path, is_srgb = _cockpit_source_path(folder, family, lod0=lod0)
    h, w = image.shape[:2]
    layout = None
    if w & (w - 1) or h & (h - 1):
        width, height = 1 << (w - 1).bit_length(), 1 << (h - 1).bit_length()
        x = ((np.arange(width) + 0.5) * w / width).astype(int)
        y = ((np.arange(height) + 0.5) * h / height).astype(int)
        image = image[y[:, None], x]
        w, h = width, height
    else:
        layout = _layout(uvs, w, h)
    if layout is None:
        width, height, rects, layout_rects = w, h, [((0, 0), (w, h), (0, 0))], None
    else:
        width, height, _, rects = layout
        layout_rects = rects
    rgba = np.zeros((height, width, 4), np.uint8)
    src = None
    if path is not None:
        blocks, sw, sh, fmt = _untiled(path)
        if fmt == b"DXT5" and (sw, sh) == (w, h):
            src = np.frombuffer(blocks, np.uint8).reshape(h // 4, w // 4, 16)
    for (x, y), (dx, dy), (u, v) in rects:
        if x >= 0 and x + dx <= w and y >= 0 and y + dy <= h:
            rgba[v : v + dy, u : u + dx] = image[y : y + dy, x : x + dx]
        else:
            rgba[v : v + dy, u : u + dx] = image[np.arange(y, y + dy)[:, None] % h, np.arange(x, x + dx) % w]
    if not is_srgb:
        rgba[:, :, :3] = ls.PWL_TO_SRGB_LUT[rgba[:, :, :3]]
    overwrite_mip0_alpha = src is not None
    data = bytearray(dds.dds_file(rgba, width, height, fourcc=b"DXT5", skip_mip0_alpha=overwrite_mip0_alpha))
    struct.pack_into("<I", data, 108, struct.unpack_from("<I", data, 108)[0] | 0x8000)
    if src is not None:
        dst = np.frombuffer(data, np.uint8, width * height, 128).reshape(height // 4, width // 4, 16)
        for (x, y), (dx, dy), (u, v) in rects:
            dst[v // 4 : (v + dy) // 4, u // 4 : (u + dx) // 4, :8] = src[
                np.arange(y // 4, (y + dy) // 4)[:, None] % (h // 4),
                np.arange(x // 4, (x + dx) // 4) % (w // 4),
                :8,
            ]
    _, min_sz = _dds_sizes(width, height, opaque=False)
    wrapped = bool(layout_rects is not None and not ((uvs >= 0.0).all() and (uvs <= 1.0).all()))
    atlas_layout = CockpitAtlasLayout(
        (w, h), (width, height), layout_rects, summed_128=summed_128, alpha_128=alpha_128, wrapped=wrapped
    )
    return bytes(data), min_sz, atlas_layout


def _classify_cockpit_sub(classifier, name: str, section_name: str):
    if getattr(classifier, "section_aware", False):
        return classifier(name, section_name)
    return classifier(name)


def _cockpit_mat_name(tech: str, family: str, *, is_out: bool) -> str:
    if is_out and tech in CUTOUT and family != fm.INTERIOR:
        name = tech
    elif family in (fm.INTERIOR, fm.CABIN_BADGES):
        name = f"cabin_{tech}"
    else:
        name = f"ext_{tech}"
    return f"main_{name}" if family in fm.COCKPIT_MAIN.values() else name


def _cockpit_variant_paths(folder, family: str, base_textures, *, lod0: bool) -> list | None:
    if not base_textures or len(base_textures) < 2 or fm.decoded_atlas(folder) is not None:
        return None
    if family not in (fm.NODAMAGE, fm.COCKPIT_MAIN[fm.NODAMAGE]):
        return None
    use_lod0 = lod0 and family not in fm.COCKPIT_MAIN.values()
    try:
        return fm.resolve_base_paths(folder, base_textures, lod0=use_lod0)
    except FileNotFoundError:
        return None


def _cockpit_family_image(atlases, images: dict, family: str, *, folder=None, base_textures=(), lod0: bool = True):
    if family.startswith("emboss_"):
        return None
    cached = images.get(family)
    if cached is not None:
        return cached
    if family.startswith(("dial_alpha_", "banner_")):
        return None
    paths = _cockpit_variant_paths(folder, family, base_textures, lod0=lod0) if folder is not None else None
    if paths is not None:
        by_path = {}
        variant_imgs = []
        for p in paths:
            rp = p.resolve()
            if rp not in by_path:
                by_path[rp] = _decoded_image(p)
            variant_imgs.append(by_path[rp])
        img = variant_imgs[0]
        summed_128, alpha_128 = _union_alpha_mask(variant_imgs, threshold=128)
        cached = (img, summed_128, alpha_128)
        images[family] = cached
        return cached
    try:
        w, h, raw = atlases.get(family)
    except FileNotFoundError:
        return None
    img = np.frombuffer(raw, np.uint8).reshape(h, w, 4)
    alpha_128 = img[:, :, 3] >= 128
    summed_128 = np.pad(alpha_128, ((1, 0), (1, 0))).cumsum(0, dtype=np.int32).cumsum(1, dtype=np.int32)
    cached = (img, summed_128, alpha_128)
    images[family] = cached
    return cached


def _encode_cockpit_plan(
    result: CockpitDecalPlan,
    folder,
    atlases,
    images: dict,
    fam_uvs: dict[str, list[np.ndarray]],
    *,
    lod0: bool = True,
    base_textures=(),
    shared_textures: dict[str, list[bytes]] | None = None,
) -> None:
    """Encode kind-1 decal textures, sharing kind-0 TEXCs for main-shell multi-base families
    and 1:1 UV-packing multi-base LOD0 sheets onto one shared layout (#1209)."""
    if result.inline_images:
        images = {**result.inline_images, **images}
    for family, chunks in fam_uvs.items():
        cached = _cockpit_family_image(atlases, images, family, folder=folder, base_textures=base_textures, lod0=lod0)
        if cached is None:
            continue
        img, summed_128, alpha_128 = cached
        if shared_textures and family in shared_textures:
            h, w = img.shape[:2]
            result.shared_textures[family] = list(shared_textures[family])
            result.layouts[family] = CockpitAtlasLayout(
                (w, h), (w, h), None, summed_128=summed_128, alpha_128=alpha_128
            )
            continue
        paths = _cockpit_variant_paths(folder, family, base_textures, lod0=lod0)
        if paths is not None:
            uvs = np.concatenate(chunks, axis=0)
            h, w = img.shape[:2]
            layout = None if (w & (w - 1) or h & (h - 1)) else _layout(uvs, w, h)
            if layout is None:
                width, height, rects, layout_rects = w, h, [((0, 0), (w, h), (0, 0))], None
            else:
                width, height, _, rects = layout
                layout_rects = rects
            by_path = {}
            variant_imgs = []
            for p in paths:
                rp = p.resolve()
                if rp not in by_path:
                    by_path[rp] = _decoded_image(p)
                variant_imgs.append(by_path[rp])
            unique, slots = _pack_multi_rects(paths, variant_imgs, width, height, rects, opaque=False, is_srgb=False)
            keys = _store_multi_textures(result.textures, result.multi_textures, family, unique, slots)
            _, min_sz = _dds_sizes(width, height, opaque=False)
            for key in keys:
                result.min_bytes[key] = min_sz
            wrapped = bool(layout_rects is not None and not ((uvs >= 0.0).all() and (uvs <= 1.0).all()))
            result.layouts[family] = CockpitAtlasLayout(
                (w, h), (width, height), layout_rects, summed_128=summed_128, alpha_128=alpha_128, wrapped=wrapped
            )
            continue
        blob, min_sz, atlas_layout = _pack_cockpit_family(
            folder,
            family,
            img,
            np.concatenate(chunks, axis=0),
            summed_128,
            alpha_128,
            lod0=lod0,
        )
        result.textures[family] = blob
        result.min_bytes[family] = min_sz
        result.layouts[family] = atlas_layout


def stock_rgb(tech: str, *, outside: bool) -> bool:
    """Cabin body remaps to cockpit_body, which also reads baseSampler (§10)."""
    return tech in STOCK_RGB and (outside or tech in {"body", "cockpit_body"})


def _iter_cockpit_decals(sections, *, classifier, outside, factory_livery):
    from dsfforza.convert.cockpit.geometry import FORCE_FLAT

    seen: set[int] = set()
    for section in sections:
        if getattr(section, "flat", False):
            continue
        is_out = bool(outside(section))
        for sub in section.subsections:
            sid = id(sub)
            if (
                sub.lod != 0
                or sid in seen
                or getattr(sub, "dial_alpha", None) is not None
                or getattr(sub, "banner_sheet", None) is not None
            ):
                continue
            seen.add(sid)
            tech = sub.material.lower()
            # Cabin badges use a different sampler. Only exterior liveryBadge
            # can use badge's binding, including promoted main panels (§10).
            stock = factory_livery and stock_rgb(tech, outside=is_out)
            if (tech not in COCKPIT_CUTOUT and not stock) or FORCE_FLAT.match(sub.material):
                continue
            name = "badge" if tech == "liverybadge" else sub.material
            role, family = _classify_cockpit_sub(classifier, name, section.name)
            if role == fm.SKIP or family is None or not len(carbin.sub_tri_array(sub)):
                continue
            uv = source_uv(section, sub)
            if np.isfinite(uv).all():
                yield section, sub, tech, family, is_out, stock, uv


def _iter_stock_shell(shell, lod, *, lod0):
    """Only stock artwork on the retained main-carbin shell uses the cockpit decal pass."""
    for section in shell:
        for sub in section.subsections:
            tech = sub.material.lower()
            if sub.lod != lod or tech not in STOCK_RGB or not len(carbin.sub_tri_array(sub)):
                continue
            _, family = fm.classify(sub.material, factory_livery=True)
            if family not in fm.COCKPIT_MAIN:
                continue
            uv = source_uv(section, sub)
            if np.isfinite(uv).all():
                yield section, sub, tech, fm.COCKPIT_MAIN[family] if lod0 else family, True, True, uv


def plan_cockpit(
    folder,
    sections,
    *,
    atlases,
    classifier,
    outside,
    settings: dict,
    factory_livery: bool = False,
    lod0: bool = True,
    shell=(),
    shell_lod: int = 1,
    encode: bool = True,
    base_textures=(),
    shared_textures: dict[str, list[bytes]] | None = None,
) -> CockpitDecalPlan:
    """Plan cockpit cutouts and opaque stock race artwork on the same 1:1 DXT5 sheets."""
    result = CockpitDecalPlan()
    images: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    fam_uvs: dict[str, list[np.ndarray]] = {}
    xbox_lod0 = lod0 and fm.decoded_atlas(folder) is None
    cabin = _iter_cockpit_decals(sections, classifier=classifier, outside=outside, factory_livery=factory_livery)
    exterior = _iter_stock_shell(shell, shell_lod, lod0=lod0) if factory_livery else ()
    for section, sub, tech, family, is_out, stock, uv in chain(cabin, exterior):
        sid = id(sub)
        cached = _cockpit_family_image(atlases, images, family, folder=folder, base_textures=base_textures, lod0=lod0)
        if cached is None:
            continue
        _img, summed_128, alpha_128 = cached
        material = (
            spec(tech, settings, factory_livery=True)
            if stock
            else cockpit_spec(tech, settings, outside=is_out, xbox_lod0=xbox_lod0)
        )
        keep = paint_mask(uv, summed_128, alpha_128) if material.clip >= 0 else np.ones(len(uv), bool)
        if sub.lod == 0:  # Only the LOD0 atlas planner skips these section/technique keys.
            result.routed_keys.add((section.name, tech))
        if not keep.any():
            result.empty_subs.add(sid)
            continue
        mat_name = _cockpit_mat_name(tech, family, is_out=is_out)
        if mat_name not in result.materials:
            result.materials[mat_name] = (family, material)
        fam_uvs.setdefault(family, []).append(uv[keep])
        result.routes[sid] = Route(mat_name, uv, keep, lod=sub.lod)
        result.sub_info[sid] = (mat_name, family)
        result.triangles[mat_name] = result.triangles.get(mat_name, 0) + int(keep.sum())
    _collect_cockpit_dial_alpha(
        result, sections, outside=outside, settings=settings, xbox_lod0=xbox_lod0, images=images, fam_uvs=fam_uvs
    )
    _collect_cockpit_banners(result, sections, images=images, fam_uvs=fam_uvs)
    _collect_cockpit_emboss(result, sections)
    if encode:
        _encode_cockpit_plan(
            result,
            folder,
            atlases,
            images,
            fam_uvs,
            lod0=lod0,
            base_textures=base_textures,
            shared_textures=shared_textures,
        )
    return result


def _collect_cockpit_dial_alpha(
    result: CockpitDecalPlan,
    sections,
    *,
    outside,
    settings: dict,
    xbox_lod0: bool,
    images: dict,
    fam_uvs: dict[str, list[np.ndarray]],
) -> None:
    """Register FH4 Bucket D2 alpha-cutout int_gauges subsections carrying a dedicated DialAlphaSheet."""
    seen: set[int] = set()
    sheet_fams: dict[str, str] = {}
    for section in sections:
        if getattr(section, "flat", False):
            continue
        is_out = bool(outside(section))
        for sub in section.subsections:
            sid = id(sub)
            if sub.lod != 0 or sid in seen:
                continue
            sheet = getattr(sub, "dial_alpha", None)
            if sheet is None or not len(carbin.sub_tri_array(sub)):
                continue
            img = getattr(sheet, "rgba", None)
            if (
                not isinstance(img, np.ndarray)
                or img.dtype != np.uint8
                or img.ndim != 3
                or img.shape[2] != 4
                or img.shape[0] < 4
                or img.shape[1] < 4
            ):
                seen.add(sid)
                result.empty_subs.add(sid)
                continue
            seen.add(sid)
            uv = source_uv(section, sub)
            if not np.isfinite(uv).all():
                result.empty_subs.add(sid)
                continue
            family = sheet_fams.setdefault(sheet.key, f"dial_alpha_{len(sheet_fams)}")
            if family not in images:
                alpha_128 = img[:, :, 3] >= 128
                summed_128 = np.pad(alpha_128, ((1, 0), (1, 0))).cumsum(0, dtype=np.int32).cumsum(1, dtype=np.int32)
                images[family] = (img, summed_128, alpha_128)
            result.inline_images[family] = images[family]
            _, summed_128, alpha_128 = images[family]
            material = cockpit_spec("z_gauge_emissive_alpha", settings, outside=is_out, xbox_lod0=xbox_lod0)
            keep = paint_mask(uv, summed_128, alpha_128)
            result.routed_keys.add((section.name, sub.material.lower()))
            if not keep.any():
                result.empty_subs.add(sid)
                continue
            prefix = "ext" if is_out else "cabin"
            mat_name = f"{prefix}_z_gauge_emissive_alpha_{family.removeprefix('dial_alpha_')}"
            if mat_name not in result.materials:
                result.materials[mat_name] = (family, material)
            fam_uvs.setdefault(family, []).append(uv[keep])
            result.routes[sid] = Route(mat_name, uv, keep, lod=0)
            result.sub_info[sid] = (mat_name, family)
            result.triangles[mat_name] = result.triangles.get(mat_name, 0) + int(keep.sum())


# Shipped kind-1 FORZA_Trim_LOD1 surface for FH4 zero-flag int_ch1_windshieldlivery_001
# (DXBC dual-target o0 + o1*dst == SRCALPHA/INVSRCALPHA; g_fAlphaClip=0.0, zwrite=0, SortMode=1).
_BANNER_SURFACE = trims.Surface(
    clip=0.0,
    mode=(1.0, 0.0, 0.0, 0.0),
    tint=(1.0, 1.0, 1.0, 0.0),
    gloss=(0.03, 0.03, 0.03, 24.0),
    thread=(0.0, 0.0, 0.0, 0.04),
    reflection=0.0,
    scale=1.0,
)


def _collect_cockpit_banners(
    result: CockpitDecalPlan,
    sections,
    *,
    images: dict,
    fam_uvs: dict[str, list[np.ndarray]],
) -> None:
    """Register FH4 zero-flag int_ch1_windshieldlivery_001 subsections on kind-1 FORZA_Trim_LOD1 (#937)."""
    seen: set[int] = set()
    sheet_fams: dict[object, str] = {}
    for section in sections:
        if getattr(section, "flat", False):
            continue
        for sub in section.subsections:
            sid = id(sub)
            if sub.lod != 0 or sid in seen:
                continue
            sheet = getattr(sub, "banner_sheet", None)
            if sheet is None or not len(carbin.sub_tri_array(sub)):
                continue
            seen.add(sid)
            result.routed_keys.add((section.name, sub.material.lower()))
            img = getattr(sheet, "rgba", None)
            if (
                not isinstance(img, np.ndarray)
                or img.dtype != np.uint8
                or img.ndim != 3
                or img.shape[2] != 4
                or img.shape[0] < 4
                or img.shape[1] < 4
            ):
                result.empty_subs.add(sid)
                continue
            uv = source_uv(section, sub)
            if not np.isfinite(uv).all():
                result.empty_subs.add(sid)
                continue
            family = sheet_fams.setdefault(sheet.key, f"banner_{len(sheet_fams)}")
            if family not in images:
                images[family] = (img, None, None)
            result.inline_images[family] = images[family]
            mat_name = f"cabin_interior_banner_{family.removeprefix('banner_')}"
            if mat_name not in result.materials:
                result.materials[mat_name] = (family, _BANNER_SURFACE)
            keep = np.ones(len(uv), dtype=bool)
            fam_uvs.setdefault(family, []).append(uv)
            result.routes[sid] = Route(mat_name, uv, keep, lod=0)
            result.sub_info[sid] = (mat_name, family)
            result.triangles[mat_name] = result.triangles.get(mat_name, 0) + len(uv)


def _collect_cockpit_emboss(result: CockpitDecalPlan, sections) -> None:
    """Register FH4 Category 1 embossed subsections on pre-packed sRGB diffuse + DXT5_NM sheets."""
    seen: set[int] = set()
    spec_names: dict[fx.EmbossSpec, str] = {}
    for section in sections:
        if getattr(section, "flat", False):
            continue
        for sub in section.subsections:
            sid = id(sub)
            if (
                sub.lod != 0
                or sid in seen
                or getattr(sub, "dial_alpha", None) is not None
                or getattr(sub, "banner_sheet", None) is not None
            ):
                continue
            emb = getattr(sub, "emboss", None)
            if emb is None or not len(carbin.sub_tri_array(sub)):
                continue
            seen.add(sid)
            uv = source_uv(section, sub)
            if not np.isfinite(uv).all():
                continue
            result.routed_keys.add((section.name, sub.material.lower()))
            diff_fam, nrm_fam = "emboss_diff", "emboss_nrm"
            if diff_fam not in result.textures:
                result.textures[diff_fam] = emb.plan.diff_dds
                result.textures[nrm_fam] = emb.plan.nrm_dds
                _, result.min_bytes[diff_fam] = _dds_sizes(*emb.plan.size, opaque=False)
                _, result.min_bytes[nrm_fam] = _dds_sizes(*emb.plan.size, opaque=False)
                result.layouts[diff_fam] = CockpitAtlasLayout(emb.plan.size, emb.plan.size, None)
            mat_name = spec_names.get(emb.spec)
            if mat_name is None:
                mat_name = f"emboss_{len(spec_names)}"
                spec_names[emb.spec] = mat_name
                result.materials[mat_name] = (diff_fam, emb.spec)
                result.emboss_normals[mat_name] = nrm_fam
            keep = np.ones(len(uv), dtype=bool)
            result.routes[sid] = Route(mat_name, uv, keep, lod=0)
            result.sub_info[sid] = (mat_name, diff_fam)
            result.triangles[mat_name] = result.triangles.get(mat_name, 0) + len(uv)


def install_cockpit(
    stream,
    drsp,
    template,
    data: CockpitDecalPlan,
    seed: bytes,
    *,
    tex_template=None,
    optics_order: dict[bytes, int] | None = None,
) -> tuple[dict[str, bytes], dict[str, bytes], dict[bytes, tuple[int, int]]]:
    """Install kind-1 decal TEXC (`seed[3] ^ 0x74`) and `FORZA_Decal_LOD1` /
    `FORZA_Trim_LOD1` MACO (`seed[3] ^ 0x75`, stride 32, MODL flag 5 or 7) into kind 1's DRSP."""
    from dsfforza.convert import dsf_materials as dm

    if not data.materials:
        return {}, {}, {}

    def uid(namespace: int, index: int) -> bytes:
        return dm.gloss_uid(seed[:3] + bytes([seed[3] ^ namespace]), index)

    tex_tpl = tex_template if tex_template is not None else child(drsp, "TEXC")
    tex_uids: dict[str, bytes] = {}
    for i, (family, blob) in enumerate(data.textures.items()):
        t_uid = tex_uids[family] = uid(0x74, i)
        dm._upsert_drsp_entry(drsp, stream, "TEXC", "UIDC", t_uid, dm.texture_entry(tex_tpl, blob, t_uid))
    mat_uids: dict[str, bytes] = {}
    mat_layout: dict[bytes, tuple[int, int]] = {}
    for i, (name, (family, s)) in enumerate(data.materials.items()):
        m_uid = mat_uids[name] = uid(0x75, i)
        if isinstance(s, fx.EmbossSpec):
            nrm_uid = tex_uids[data.emboss_normals[name]]
            maco = ls.build_optics_maco(
                stream,
                template,
                m_uid,
                PREFIX + name,
                fx.EMBOSS_UIDS[fx.EMBOSS_LOD1],
                fx.make_emboss_marps(s, tex_uids[family], nrm_uid),
                opaque=True,
            )
        else:
            if family in data.shared_textures:
                tex_arg = data.shared_textures[family]
            elif family in data.multi_textures:
                tex_arg = [tex_uids[k] for k in data.multi_textures[family]]
            else:
                tex_arg = tex_uids[family]
            maco = _maco(stream, template, m_uid, name, tex_arg, s, True)
        dm._upsert_drsp_entry(drsp, stream, "MACO", "MAHE", m_uid, maco)
        if isinstance(s, trims.Surface) and s.clip >= 0:
            mat_layout[m_uid] = (32, 7)
            if optics_order is not None:
                optics_order[m_uid] = -3
        else:
            mat_layout[m_uid] = (32, 5)
    return mat_uids, tex_uids, mat_layout


def fit_cockpit(drsp, tex_uids: dict[str, bytes], is_over, log) -> tuple[dict[str, int], dict[str, int]]:
    """Shed top mips on kind-1 decal textures before decimating cockpit geometry when
    kind 1 exceeds `mdxn_limit` or `read_limit`. Keeps at least one mip level."""
    if not tex_uids or not is_over():
        return {}, {}
    names = {uid: fam for fam, uid in tex_uids.items()}
    textures = {
        names[e.payload]: child(t, "DXTC")
        for t in drsp.children
        if t.tag == "TEXC" and (e := child(t, "UIDC")).payload in names
    }
    stacks: dict[str, list[bytes]] = {name: [] for name in textures}
    while is_over():
        choices = [
            (len(t.payload), name) for name, t in textures.items() if struct.unpack_from("<I", t.payload, 28)[0] > 1
        ]
        if not choices:
            break
        _, name = max(choices)
        tex = textures[name]
        stacks[name].append(tex.payload)
        tex.payload = _next_mip(tex.payload)
    _restore_mips(textures, stacks, is_over)
    skipped: dict[str, int] = {}
    for name, history in stacks.items():
        if not history:
            continue
        h, w = struct.unpack_from("<II", history[0], 12)
        height, width = struct.unpack_from("<II", textures[name].payload, 12)
        skipped[name] = len(history)
        log(f"interior decals: {name} {w}x{h} -> {width}x{height} to fit interior spool")
    return skipped, {name: len(t.payload) for name, t in textures.items()}
