"""Forza lamp lenses baked over the lamp behind them, for DSF's opaque Lights material.

Forza draws its lamp lenses as filters: `detail_glass_clear`, `_red` and `_amber`
(fluted, dotted or tinted lens covers on the Lights atlas) multiply the reflector,
bulb, housing or trim behind them by the lens texel plus the car's GlassColor (the red
lens by a remap of its red); they read no alpha, have no colour of their own and don't
glow (research/forza-lenses-re.md, decoded from Forza's shader microcode).
The converter draws them with the host's Lights material, which is opaque, so
each lens hid its lamp and showed its own texture as a flat plate: the Lancer
Evo VI's fluted headlamp covers as white frosted plates, the Lotus Carlton's as
white blobs, the Panoz Esperante GTLM's yellow lexan covers as solid yellow
(user reports on out/final4).

Vanilla DSF lamps are opaque Lights texels with the lens pattern painted in, so the
lens keeps its triangles and the atlas gets what Forza shows through it: for each
lens texel (finest planned LOD), a ray from its point on the lens straight in
along the lens normal meets every lens layer behind it and the first opaque surface
(lamp, reflector, housing, trim; their texels, or their flat colour; a lens ray that
meets no lamp that way looks in along the car's axis, _axis_fallback), and

    out = behind x filter        (lens_filter, in Forza's square light space)

The glow is the lamp behind's, times the filter. The lamp glass (lights_gls_*) and the
lights_glass covers are blended at their opacity (opacity_rule). Lens texels that
non-lens triangles also sample are left alone, and so are rays that meet nothing within
RAY_DEPTH (they keep the lens's own texel, unlit).

Head lamps by day (issue #124) glow from the lamp, not from the lens: clear front lenses
get a raw glow from the lamp behind them (lens_glow), head lamp surfaces seen directly
from their own mask (lamp_glow), both shaped by the reflector's depth, and day_glow ranks
each lamp's raw glow, as a camera straight ahead sees it, onto vanilla's day-lit head lamps.

    bake(sections, lods, atlases, lens_ids, car_dir, glow=None) -> report
    glow = new_glow(h, w); lamp_glow(sections, lods, atlases, glow); day_glow(glow, view)
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from dsfforza.convert import _geom
from dsfforza.convert import forza_materials as fm

# Lens techniques on the Lights atlas: filters over what lies behind (lens_filter).
LENS_PREFIXES = ("detail_glass",)
# The other lamp glass on the Lights atlas is blended over what lies behind at Forza's opacity
# (research/forza-lenses-re.md): the cover lights_glass at max(texel alpha, GlassColor.w) capped by
# GlassMaxOpacity, with no glow of its own (the lamp behind glows through it); the lamp glass
# (lights_gls_tail_light, _oldhead...) at GlassMaxOpacity (1 unless the car sets less), its texel
# alpha the lamp's glow mask (baked with the texel alpha as opacity, the Lancer Evo VI's red tail
# glass came out mostly white); lights_gls_noemit is lamp glass without a glow.
COVERS = ("lights_glass",)  # = dsf_materials.TEXTURED_COVERS
LAMP_GLASS = "lights_gls_"
NO_GLOW_GLASS = "lights_gls_noemit"
# technique prefix -> (GlassColor.w, GlassMaxOpacity) when the car's ShaderSettings.xml sets
# none: media/cars/Shared.zip ShaderSettings/Normal.xml, the same on FH1 and FM4.
GLASS_DEFAULTS = {"lights_glass": (0.0, 1.0), LAMP_GLASS: (1.0, 1.0)}
# A clear or amber lens's GlassColor.rgb when the car sets none (Normal.xml): the filter's floor.
# As written in the settings: Forza converts the RGB of every four-component setting from sRGB to
# linear before it uploads it (research/forza-lenses-re.md, section 7), so the clear lens's 0.2
# is 0.033 in the shader (_linear_setting).
LENS_GLASS_COLOUR = {"detail_glass_clear": 0.2, "detail_glass_amber": 0.0}


def _linear_setting(rgb) -> np.ndarray:
    """A ShaderSettings colour's RGB as Forza's shaders get it: sRGB to linear, unclamped."""
    c = np.asarray(rgb, float)
    return np.where(c <= 0.04045, c / 12.92, ((np.abs(c) + 0.055) / 1.055) ** 2.4 * np.sign(c))


RAY_DEPTH = 0.4  # m: how deep a lamp housing can be behind its lens
SAME_LAYER = 0.004  # m: a lens hit this close to the ray's start is the lens's own other face
MAX_LAYERS = 4  # lens layers composited before the opaque surface
# Forza draws some lenses from a small tint swatch stretched over the whole lens (the BMW X5 M's
# red tail glass: 202 texels over 756 cm2, 19 mm a texel). Each texel then stands for lens points
# far apart, and the bake (one ray per block of texels) gave each a different lamp part: the
# stretched swatch showed them as dark blobs over the red (issue #141). A coarse lens (texels
# over COARSE_TEXEL on the car) keeps its own texels where points farther apart than
# SCRAMBLED_SPREAD sample one (|x|: the left and right lamps folded onto one side), and all of
# them when that is most of the lens: Forza's flat tint. Finer lenses whose texels repeat
# (tiled flutes) keep the bake: their texels are a millimetre or two on the car, so the mix
# reads as the lens's grain. Roster lenses: median 1.25 mm a texel, 98th percentile 5.8 mm.
SCRAMBLED_SPREAD = 0.03  # m
COARSE_TEXEL = 0.006  # m: sqrt(lens area / its distinct texels)
SWATCH_SHARE = 0.5  # a coarse lens with more of its texel samples scrambled keeps all its texels
# Such a swatch lens is left out and its tint laid over the Lights surfaces behind it
# (_tint_behind) when this share of its rays meets one; else it keeps its flat tint.
SWATCH_TINT = 0.5
RAY_CHUNK = 256
# A lens whose points face out of the car's end at least this much on average (the z component of
# their normals: the Panoz Esperante's laid-back head lamp lens 0.59, the Maserati MC12's tails 0.57)
# may look in along the axis (_axis_fallback). Not side markers (0), nor glass balls and domes
# (the Fiat 595's round lamps 0.0, the Dino 246's tails 0.2), whose texels other lamps share.
AXIS_MIN_FACING = 0.25
RAY_CELL = 0.04  # m: rays are chunked by these cells
RAY_STEP = 2  # texels per ray, each way, at least
RAYS_PER_LENS = 3000  # the head lamp glow's shape (lens_glow): one ray per block of RAY_STEP texels or more
# What lies behind a lens: one ray per lens texel up to this many rays a lens, else per block of
# texels, read filtered over the block (bake). The DSF atlas holds the Lights texels at 0.33 to 0.77
# of their size (512 atlases), so finer rays draw nothing more; a lens of 104,000 texels (the
# Corvette Grand Sport's tails) takes 3 x 3 blocks, and a bake about 1.5 s more than one ray per
# RAY_STEP block with RAYS_PER_LENS (#403).
FINE_RAYS_PER_LENS = 20000
DILATE = 2  # texels: baked values spread into unused neighbours (the atlas box filter reads them)
# Flat colours of what lies behind a lens when it isn't a textured surface (alpha: no glow).
HOUSING = (22, 22, 24, 0)  # nothing within RAY_DEPTH: a dark housing
ROLE_COLOUR = {
    fm.PAINT: (110, 110, 112, 0),
    fm.CHROME: (175, 175, 180, 0),
    fm.TRIM: (28, 28, 30, 0),
}

# Head lamps by day (lens_glow, lamp_glow, day_glow; research/lights.md, "Head lamp glow by
# day"). A Forza lens's alpha is its opacity, not a glow mask, so keeping the lens texel's lamp
# score made the glow follow the lens: the BMW M3 E30's half-clear round lenses (alpha 126 over
# an `oldhead` reflector at 255) glowed about 20 and looked unlit by day, where vanilla round
# 0x1D lamps glow white. Blending the reflector's glow mask through the lens alone fixed the
# M3 but made the Lotus Carlton a flat blob: its reflector's mask is 255 everywhere. Vanilla
# lamps glow from a bulb or reflector hot spot and stay dim at the lens edge. The reflector
# behind a lens is a bowl, deepest behind the bulb's axis and meeting the lens at its rim (M3
# E30 48 mm at the centre to 3 mm at the rim, Carlton 95 to 7), so the depth of what each
# texel's ray meets gives the lamp that shape whatever the Forza mask holds.
GLOW_FRONT_Z = 0.0  # lens subsections whose mean Forza z is below this (front is -z)
# What a ray meets first behind a clear front lens is the lamp when it is a Lights surface
# (bulb, reflector; atlas or tiling: the Firebird Trans Am 77's `oldhead`) or chrome (the chrome reflector bowls of the Honda Civic Si 99 and
# the Nissan Versa: 80% and 24% of their lens rays); its glow is its Forza mask, at least this
# (Forza leaves most reflectors at mask 0 to 10 and lights the bulb).
GLOW_REFLECTOR = 128
GLOW_DEPTH_REF = 90  # percentile of a lens's ray depths over its lamp taken as full depth
GLOW_BULB = 0.02  # m: a bulb (a dip in the depth behind the lens) up to about this wide is filled
GLOW_FLAT = 0.005  # m: a lamp shallower than this is flat (its mask alone)
GLOW_MIN_SAMPLES = 50  # fewer visible samples of a lamp (about 12 cm2): its converted alpha, as before
GLOW_MIN_SHARE = 0.1  # a lens with less of its texels over a lamp keeps its score
# The rim of a lamp (front view) fades in over this share of its edge-to-middle distance. The
# vanilla 0x1D lamps' visible alpha by thirds of that distance, outer to inner, is median 32 / 88
# / 131; without the fade the ports' was 50 / 71 / 101 (the depth of a box reflector like the
# Carlton's stays high out to the lens edge), 0.4 brings six of them to 18-37 / 77-101 / 125-171.
GLOW_RIM = 0.4
GLOW_SHARED = 0.01  # m: a texel whose surfaces lie further apart than this has no one place
# Structure (#286): vanilla's day-lit lamps glow along their lens pattern (flutes, the bulb, LED
# dots) with dark texels between, the ports' raw glow (mask x the reflector's depth) is a smooth
# blob, which by day reads as a white plate. Before the ranking, each lamp's raw glow is
# multiplied by (its visible texel's brightness against the mean over GLOW_DETAIL_RADIUS round
# it) ** GLOW_DETAIL_GAMMA, clipped to GLOW_DETAIL_CLIP: the brighter parts of the lamp's own
# picture rank high, the smooth stretches between them low.
GLOW_DETAIL_RADIUS = 0.015  # m
GLOW_DETAIL_GAMMA = 2.0
GLOW_DETAIL_CLIP = (0.25, 2.0)
# Vanilla DSF day-lit head lamps (type 0x1D) seen from straight ahead: the visible white lamp
# texels' alpha at dsf_materials.LAMP_PERCENTILES, pooled over the 32 vanilla vehicles that have
# them (out/dayglow/dsffront.py on the full entries; per-vehicle mean p10/50/90 41/74/102).
DAY_HEAD_ALPHA = (0, 0, 5, 14, 24, 37, 55, 74, 97, 135, 157, 180, 199, 215, 235, 247, 254, 255, 255)


def _resolve(section, sub, atlases: fm.AtlasCache | None = None) -> fm.SubMaterial:
    """A subsection's material, tiling lamp parts laid on the atlas as Texturing draws them."""
    from dsfforza.convert import dsf_materials

    return dsf_materials.resolve_lamp(section, sub, atlases=atlases)


def _tri_uv(m: fm.SubMaterial, pool, tri) -> list:
    """One triangle's UVs as Texturing lays them (dsf_materials.triangle_uv)."""
    from dsfforza.convert import dsf_materials

    return dsf_materials.triangle_uv(m, [pool[i].uv0 for i in tri])


def _sub_texels(m: fm.SubMaterial, pool, tris, w: int, h: int):
    """_texels_many of triangles `tris` of a subsection resolved as m on a (w, h) atlas."""
    from dsfforza.convert import dsf_materials
    from dsfforza.formats.carbin import pool_arrays

    if isinstance(m, dsf_materials.TileWrapped):
        uv = np.array([_tri_uv(m, pool, t) for t in tris], float).reshape(-1, 3, 2)
    else:
        t_idx = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
        if not len(t_idx):
            return _texels_many(np.zeros((0, 3, 2), dtype=np.float64))
        uv0 = pool_arrays(pool)[2][t_idx]
        x_off, x_scale, y_off, y_scale = m.uv_transform
        uv = np.empty_like(uv0)
        uv[:, :, 0] = uv0[:, :, 0] * x_scale + x_off
        uv[:, :, 1] = uv0[:, :, 1] * y_scale + y_off
    return _texels_many(uv * (w, h))


def is_lens_technique(technique: str) -> bool:
    return technique.startswith(LENS_PREFIXES)


def is_glass_technique(technique: str) -> bool:
    """Lamp glass bake() takes: lenses, the lamp glass (lights_gls_*) and covers."""
    t = technique.lower()
    return is_lens_technique(technique) or t.startswith(LAMP_GLASS) or t in COVERS


def glass_settings(car_dir: Path) -> dict[str, dict]:
    """technique -> {"GlassMaxOpacity": 0..1 (values above 1: no cap), "GlassColor": (r, g, b,
    a), "DarkValues", "LightValues"} from the car's ShaderSettings.xml, the parameters it sets;
    {} without the file. Read leniently, as forza_materials.parse_shader_settings reads it: 30
    roster files aren't well-formed XML (Latin-1 no-break spaces in the indentation, a
    technique closed with another's tag: the Ferrari F50's, Lamborghini Diablo SV's, Lexus IS F's),
    and a strict parse dropped every lens and cover setting of 13 of those cars."""
    path = next((p for p in Path(car_dir).iterdir() if p.name.lower() == "shadersettings.xml"), None)
    if path is None:
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    out: dict[str, dict] = {}
    stack: list[str] = []
    for m in fm._SETTINGS_TOKEN.finditer(text):
        if m.group(0).startswith("<!--"):
            continue
        close, name, attrs, selfclose = m.groups()
        if close:
            if stack and stack[-1].lower() == name.lower():
                stack.pop()
            continue
        values = dict(fm._SETTINGS_ATTR.findall(attrs))
        if not (selfclose or values):
            stack.append(name)
            continue
        if len(stack) < 2:  # <ShaderSettings><technique><Param .../>
            continue
        try:
            if name == "GlassMaxOpacity":
                got = {name: min(1.0, max(0.0, float(values["value"])))}
            elif name in ("DarkValues", "LightValues"):
                got = {name: float(values["value"])}
            elif name == "GlassColor":
                got = {name: tuple(float(values[c]) for c in "rgba")}
            else:
                continue
        except (KeyError, ValueError):
            continue
        out.setdefault(stack[-1], {}).update(got)
    return out


def glass_max_opacity(car_dir: Path) -> dict[str, float]:
    """technique -> GlassMaxOpacity from the car's ShaderSettings.xml (glass_settings)."""
    return {t: v["GlassMaxOpacity"] for t, v in glass_settings(car_dir).items() if "GlassMaxOpacity" in v}


def opacity_rule(technique: str, settings: dict) -> tuple[float, float]:
    """(floor, cap) of a lamp glass or cover technique's opacity, max(texel alpha, floor) capped
    by cap: Forza's rule with the shared defaults (GLASS_DEFAULTS). Lenses have none (they
    filter: lens_filter). settings: glass_settings."""
    own = settings.get(technique, {})
    t = technique.lower()
    floor, cap = next((v for k, v in GLASS_DEFAULTS.items() if t.startswith(k)), (0.0, 1.0))
    colour = own.get("GlassColor")
    return (min(1.0, max(0.0, colour[3])) if colour else floor), own.get("GlassMaxOpacity", cap)


def lens_filter(technique: str, rgb, settings: dict) -> np.ndarray:
    """What a lens passes per channel, in Forza's square light space (byte / 255, squared), for
    lens texels rgb (..., 3+): L + GlassColor.rgb on clear and amber lenses (LENS_GLASS_COLOUR
    unless the car sets its own, linear: _linear_setting), DarkValues + (LightValues -
    DarkValues) L.r with L.g and L.b
    as they are on red ones (defaults 0 and 1); clipped at 1 (research/forza-lenses-re.md:
    detail_glass_clear, _amber, _red, their first pass). The baked colour in bytes is the one
    behind times its square root."""
    lin = (np.asarray(rgb, float)[..., :3] / 255) ** 2
    own = settings.get(technique, {})
    t = technique.lower()
    if t.startswith("detail_glass_red"):
        dark, light = own.get("DarkValues", 0.0), own.get("LightValues", 1.0)
        f = lin.copy()
        f[..., 0] = dark + (light - dark) * lin[..., 0]
    else:
        base = next((v for k, v in LENS_GLASS_COLOUR.items() if t.startswith(k)), 0.0)
        colour = own.get("GlassColor")
        f = lin + _linear_setting(colour[:3] if colour else base)
    return np.clip(f, 0.0, 1.0)


def emits(technique: str) -> bool:
    """Whether the glass glows by its own texel alpha: the lamp glass (a lamp itself) but
    lights_gls_noemit. Lenses pass the glow of the lamp behind, filtered; covers (COVERS)
    (1 - opacity)^2 of it."""
    t = technique.lower()
    return t.startswith(LAMP_GLASS) and t != NO_GLOW_GLASS


TEXELS_CHUNK = _geom.TEXELS_CHUNK  # _texels_many: bounding-box texels tested at a time
TEXELS_ONE_BY_ONE = _geom.TEXELS_ONE_BY_ONE  # _texels_many: boxes of more texels go through _texels
# _texels_many: fewer small boxes than this and every triangle goes through _texels
TEXELS_BATCH_MIN = _geom.TEXELS_BATCH_MIN
_texels = _geom.texels


def _texels_many(uv_px: np.ndarray):
    """_texels of many UV triangles in pixel units (n, 3, 2) at once."""
    return _geom.texels_many(uv_px, chunk=TEXELS_CHUNK, one_by_one=TEXELS_ONE_BY_ONE, batch_min=TEXELS_BATCH_MIN)


RAY_GROUP = 32  # _intersect: rays tested together against the triangles near them
GROUP_MARGIN = 0.001  # m: a triangle this far outside a group's reach can't be hit, rounding and all


def _intersect_sparse(origins, dirs, tris, bounds=None):
    """Sparse Möller-Trumbore: returns (ray_idx, tri_idx, t, u, v) for all hits without
    allocating dense (n, m) arrays."""
    v0, e1, e2 = tris
    n, m = len(origins), len(v0)
    empty_i = np.empty(0, dtype=np.intp)
    empty_f = np.empty(0, dtype=np.float64)
    if not n or not m:
        return empty_i, empty_i, empty_f, empty_f, empty_f
    if bounds is not None:
        lo, hi = bounds
    else:
        with np.errstate(invalid="ignore"):
            corners = np.stack([v0, v0 + e1, v0 + e2])
            lo, hi = corners.min(0), corners.max(0)
    from dsfforza import _accel

    fast = _accel.lenses_intersect(origins, dirs, v0, e1, e2, lo, hi, RAY_DEPTH, GROUP_MARGIN)
    if fast is not None:
        return fast
    odd = ~(np.isfinite(lo).all(1) & np.isfinite(hi).all(1))
    ends = origins + dirs * RAY_DEPTH
    all_pts = np.concatenate((origins, ends))
    all_fin = all_pts[np.isfinite(all_pts).all(1)]
    if len(all_fin):
        u_lo, u_hi = all_fin.min(0) - GROUP_MARGIN, all_fin.max(0) + GROUP_MARGIN
        cand = np.flatnonzero(
            odd
            | (
                (hi[:, 0] >= u_lo[0])
                & (hi[:, 1] >= u_lo[1])
                & (hi[:, 2] >= u_lo[2])
                & (lo[:, 0] <= u_hi[0])
                & (lo[:, 1] <= u_hi[1])
                & (lo[:, 2] <= u_hi[2])
            )
        )
    else:
        cand = np.flatnonzero(odd)
    if not len(cand):
        return empty_i, empty_i, empty_f, empty_f, empty_f
    c_v0 = tuple(np.ascontiguousarray(v0[cand, a]) for a in range(3))
    c_e1 = tuple(np.ascontiguousarray(e1[cand, a]) for a in range(3))
    c_e2 = tuple(np.ascontiguousarray(e2[cand, a]) for a in range(3))
    c_lo0, c_lo1, c_lo2 = (np.ascontiguousarray(lo[cand, a]) for a in range(3))
    c_hi0, c_hi1, c_hi2 = (np.ascontiguousarray(hi[cand, a]) for a in range(3))
    c_odd = odd[cand]
    o_soa = tuple(np.ascontiguousarray(origins[:, a]) for a in range(3))
    d_soa = tuple(np.ascontiguousarray(dirs[:, a]) for a in range(3))
    hi_i, hi_j, hi_t, hi_u, hi_v = [], [], [], [], []
    for g0 in range(0, n, RAY_GROUP):
        g1 = min(n, g0 + RAY_GROUP)
        seg = np.concatenate((origins[g0:g1], ends[g0:g1]))
        seg = seg[np.isfinite(seg).all(1)]
        if len(seg):
            g_lo, g_hi = seg.min(0) - GROUP_MARGIN, seg.max(0) + GROUP_MARGIN
            sub_cols = np.flatnonzero(
                c_odd
                | (
                    (c_hi0 >= g_lo[0])
                    & (c_hi1 >= g_lo[1])
                    & (c_hi2 >= g_lo[2])
                    & (c_lo0 <= g_hi[0])
                    & (c_lo1 <= g_hi[1])
                    & (c_lo2 <= g_hi[2])
                )
            )
        else:
            sub_cols = np.flatnonzero(c_odd)
        if not len(sub_cols):
            continue
        i, j, ts, us, vs = _hits_soa(
            o_soa[0][g0:g1],
            o_soa[1][g0:g1],
            o_soa[2][g0:g1],
            d_soa[0][g0:g1],
            d_soa[1][g0:g1],
            d_soa[2][g0:g1],
            c_v0[0][sub_cols],
            c_v0[1][sub_cols],
            c_v0[2][sub_cols],
            c_e1[0][sub_cols],
            c_e1[1][sub_cols],
            c_e1[2][sub_cols],
            c_e2[0][sub_cols],
            c_e2[1][sub_cols],
            c_e2[2][sub_cols],
        )
        if len(i):
            hi_i.append(g0 + i)
            hi_j.append(cand[sub_cols[j]])
            hi_t.append(ts)
            hi_u.append(us)
            hi_v.append(vs)
    if not hi_i:
        return empty_i, empty_i, empty_f, empty_f, empty_f
    if len(hi_i) == 1:
        return hi_i[0], hi_j[0], hi_t[0], hi_u[0], hi_v[0]
    return np.concatenate(hi_i), np.concatenate(hi_j), np.concatenate(hi_t), np.concatenate(hi_u), np.concatenate(hi_v)


def _intersect(origins, dirs, tris, bounds=None):
    """Möller-Trumbore for every ray against every triangle of `tris` (v0, e1, e2:
    (m, 3) each): distances (n, m), inf where a ray misses or the hit is beyond
    RAY_DEPTH, and the barycentrics (b1, b2) of the hits."""
    n, m = len(origins), len(tris[0])
    t = np.full((n, m), np.inf)
    u, v = np.zeros((n, m)), np.zeros((n, m))
    gi, gj, ts, us, vs = _intersect_sparse(origins, dirs, tris, bounds=bounds)
    if len(gi):
        t[gi, gj], u[gi, gj], v[gi, gj] = ts, us, vs
    return t, u, v


def _hits_soa(ox, oy, oz, dx_1d, dy_1d, dz_1d, v0x, v0y, v0z, e1x, e1y, e1z, e2x, e2y, e2z):
    """Möller-Trumbore over contiguous 1D SoA ray and triangle component arrays."""
    dx, dy, dz = dx_1d[:, None], dy_1d[:, None], dz_1d[:, None]
    ax, ay, az = e1x[None, :], e1y[None, :], e1z[None, :]
    bx, by, bz = e2x[None, :], e2y[None, :], e2z[None, :]

    px = dy * bz
    px -= dz * by
    py = dz * bx
    py -= dx * bz
    pz = dx * by
    pz -= dy * bx
    det = ax * px
    det += ay * py
    det += az * pz
    ok = np.abs(det) > 1e-12
    inv = 1.0 / np.where(ok, det, 1.0)
    sx = ox[:, None] - v0x[None, :]
    sy = oy[:, None] - v0y[None, :]
    sz = oz[:, None] - v0z[None, :]
    u = sx * px
    u += sy * py
    u += sz * pz
    u *= inv
    # v >= 0 and u + v <= 1 need 0 <= u <= 1 (rounding too).
    i, j = np.nonzero(ok & (u >= 0) & (u <= 1))
    if not len(i):
        empty = np.empty(0, dtype=np.intp)
        empty_f = np.empty(0, dtype=np.float64)
        return empty, empty, empty_f, empty_f, empty_f
    sx, sy, sz = sx[i, j], sy[i, j], sz[i, j]
    ax_h, ay_h, az_h = e1x[j], e1y[j], e1z[j]
    bx_h, by_h, bz_h = e2x[j], e2y[j], e2z[j]
    qx = sy * az_h
    qx -= sz * ay_h
    qy = sz * ax_h
    qy -= sx * az_h
    qz = sx * ay_h
    qz -= sy * ax_h
    inv_h = inv[i, j]
    vs = dx_1d[i] * qx
    vs += dy_1d[i] * qy
    vs += dz_1d[i] * qz
    vs *= inv_h
    ts = bx_h * qx
    ts += by_h * qy
    ts += bz_h * qz
    ts *= inv_h
    us = u[i, j]
    hit = (vs >= 0) & (us + vs <= 1) & (ts > 0) & (ts <= RAY_DEPTH)
    return i[hit], j[hit], ts[hit], us[hit], vs[hit]


def _hits(origins, dirs, v0, e1, e2):
    """Möller-Trumbore of rays against triangles (_intersect): the (ray, triangle) of every hit
    and its distance and barycentrics; v and t only where u can hit."""
    return _hits_soa(
        np.ascontiguousarray(origins[:, 0]),
        np.ascontiguousarray(origins[:, 1]),
        np.ascontiguousarray(origins[:, 2]),
        np.ascontiguousarray(dirs[:, 0]),
        np.ascontiguousarray(dirs[:, 1]),
        np.ascontiguousarray(dirs[:, 2]),
        np.ascontiguousarray(v0[:, 0]),
        np.ascontiguousarray(v0[:, 1]),
        np.ascontiguousarray(v0[:, 2]),
        np.ascontiguousarray(e1[:, 0]),
        np.ascontiguousarray(e1[:, 1]),
        np.ascontiguousarray(e1[:, 2]),
        np.ascontiguousarray(e2[:, 0]),
        np.ascontiguousarray(e2[:, 1]),
        np.ascontiguousarray(e2[:, 2]),
    )


def _sub_uv_array(m, pool, sub, t_idx, uv0_arr) -> np.ndarray:
    from dsfforza.convert import dsf_materials

    if isinstance(m, dsf_materials.TileWrapped):
        return np.array([_tri_uv(m, pool, t) for t in sub.triangles()], dtype=np.float64).reshape(-1, 3, 2)
    x_off, x_scale, y_off, y_scale = m.uv_transform
    uv_t = uv0_arr[t_idx]
    uv_out = np.empty_like(uv_t)
    uv_out[:, :, 0] = uv_t[:, :, 0] * x_scale + x_off
    uv_out[:, :, 1] = uv_t[:, :, 1] * y_scale + y_off
    return uv_out


class _Surfaces:
    """The finest LOD's triangles a ray from a lens can meet: lenses (composited) and
    opaque surfaces (their texel or flat colour). Glass, skipped techniques and tyres
    are not in it (rays pass through them)."""

    def __init__(
        self,
        sections,
        lod: int,
        atlases: fm.AtlasCache,
        lens_ids: set,
        settings: dict,
        *,
        skip_ids: set[int] | frozenset[int] | None = None,
    ):
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        self.atlases = atlases
        pts_arrs, uv_arrs, kinds, colours, fams, rules, lamps = [], [], [], [], [], [], []
        self.lens_subs = []  # (section, sub, SubMaterial)
        for section in sections:
            for sub in section.subsections:
                if sub.lod != lod or (skip_ids and id(sub) in skip_ids):
                    continue
                m = _resolve(section, sub, atlases)
                t_idx = sub_tri_array(sub)
                n_tri = len(t_idx)
                if not n_tri:
                    continue
                lens = id(sub) in lens_ids
                if not lens and m.role in (fm.GLASS, fm.SKIP, fm.TYRE):
                    continue
                pool = section.vertices_for(sub)
                if lens:
                    self.lens_subs.append((section, sub, m))
                textured = m.kind == "textured" and m.family in (fm.LIGHTS, fm.NODAMAGE)
                colour = ROLE_COLOUR.get(m.role, ROLE_COLOUR[fm.TRIM])
                if not textured and m.kind == "swatch" and m.family is not None and m.role != fm.PAINT:
                    fm.sample_colours([m], atlases)
                    if m.colour is not None:
                        colour = (*m.colour[:3], 0)
                pos_arr, _, uv0_arr, *_ = pool_arrays(pool)
                pts_arrs.append(pos_arr[t_idx])
                uv_arrs.append(
                    _sub_uv_array(m, pool, sub, t_idx, uv0_arr)
                    if textured
                    else np.zeros((n_tri, 3, 2), dtype=np.float64)
                )
                # The same for every triangle of the subsection.
                kinds += [2 if lens else (1 if textured else 0)] * n_tri
                fams += [m.family if textured else None] * n_tri
                lamps += [not lens and (m.family == fm.LIGHTS or m.role == fm.CHROME)] * n_tri
                colours += [colour] * n_tri
                rules += [opacity_rule(m.technique, settings)] * n_tri
        self.pts = np.concatenate(pts_arrs) if pts_arrs else np.zeros((0, 3, 3), float)
        self.uvs = np.concatenate(uv_arrs) if uv_arrs else np.zeros((0, 3, 2), float)
        self.kind = np.array(kinds, int)  # 0 flat, 1 textured, 2 lens (textured on Lights)
        self.lamp = np.array(lamps, bool)  # Lights surfaces (atlas or tiling) and chrome: a bulb or reflector
        self.family = fams
        self.colour = np.array(colours, float).reshape(-1, 4)
        self.opacity = np.array(rules, float).reshape(-1, 2)  # per triangle: (floor, cap), opacity_rule
        self.lo = self.pts.min(1) if len(self.pts) else np.zeros((0, 3))
        self.hi = self.pts.max(1) if len(self.pts) else np.zeros((0, 3))
        self._lo0, self._lo1, self._lo2 = (np.ascontiguousarray(self.lo[:, a]) for a in range(3))
        self._hi0, self._hi1, self._hi2 = (np.ascontiguousarray(self.hi[:, a]) for a in range(3))
        self.images = {}
        self.pyramids = {}
        # Texels per metre of each textured triangle on its atlas (0 for flat ones): with a
        # lens texel's size on the car, how many texels of the surface one lens texel covers.
        self.density = np.zeros(len(self.pts))
        for family in {f for f in fams if f is not None}:
            sel = np.array([f == family for f in fams], bool)
            w, h, _ = atlases.get(family)
            p, q = self.pts[sel], self.uvs[sel] * (w, h)
            area = 0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
            e1, e2 = q[:, 1] - q[:, 0], q[:, 2] - q[:, 0]
            uv_area = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
            self.density[sel] = np.sqrt(uv_area / np.maximum(area, 1e-12))

    def image(self, family: str) -> np.ndarray:
        if family not in self.images:
            w, h, rgba = self.atlases.get(family)
            self.images[family] = np.frombuffer(rgba, np.uint8).reshape(h, w, 4).astype(float)
        return self.images[family]

    def pyramid(self, family: str) -> list:
        if family not in self.pyramids:
            self.pyramids[family] = _pyramid(self.image(family).astype(np.float32))
        return self.pyramids[family]

    def sample(self, tri: np.ndarray, b1: np.ndarray, b2: np.ndarray, footprint=None) -> np.ndarray:
        """RGBA (n, 4) of hits on triangles `tri` at barycentrics (b1, b2): texels of
        textured surfaces (nodamage alpha is no glow mask: 0; paint-through texels are
        paint), flat colours otherwise. footprint (n,): the size on the car (m) of the lens
        texel each hit is for: a Lights surface is then read filtered over that size (its
        mipmaps, _fetch), as Forza's sampler reads it on screen; without it, its texel."""
        out = self.colour[tri].copy()
        for family in (fm.LIGHTS, fm.NODAMAGE):
            sel = np.array([self.family[k] == family for k in tri], bool) & (self.kind[tri] > 0)
            if not sel.any():
                continue
            img = self.image(family)
            h, w = img.shape[:2]
            t = tri[sel]
            uv = (
                (1 - b1[sel] - b2[sel])[:, None] * self.uvs[t, 0]
                + b1[sel][:, None] * self.uvs[t, 1]
                + b2[sel][:, None] * self.uvs[t, 2]
            )
            if family == fm.LIGHTS and footprint is not None:
                # The surface's texels one lens texel covers, as a mip level: point samples of a
                # finer picture (a dimpled bowl's 0.9 mm texels under 2.75 mm lens texels) alias
                # into mottle (issue #403).
                level = np.log2(np.maximum(np.asarray(footprint, float)[sel] * self.density[t], 1.0))
                out[sel] = _fetch(self.pyramid(family), uv, level)
                continue
            px = img[(uv[:, 1] * h).astype(int).clip(0, h - 1), (uv[:, 0] * w).astype(int).clip(0, w - 1)]
            if family == fm.NODAMAGE:
                through = (px[:, 3] < 16) & (px[:, :3].min(1) > 200)
                px = px.copy()
                px[through] = ROLE_COLOUR[fm.PAINT]
                px[:, 3] = 0
            out[sel] = px
        return out

    def near(self, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
        """Indices of triangles whose bounding box meets the box (lo, hi)."""
        return np.flatnonzero(
            (self._hi0 >= lo[0])
            & (self._hi1 >= lo[1])
            & (self._hi2 >= lo[2])
            & (self._lo0 <= hi[0])
            & (self._lo1 <= hi[1])
            & (self._lo2 <= hi[2])
        )


def _pyramid(img: np.ndarray) -> list:
    """Box-filtered mipmaps of an (h, w, c) image, down to one texel: level k averages 2^k x 2^k
    texels (an odd edge repeats its last row or column)."""
    levels = [img]
    while max(levels[-1].shape[:2]) > 1:
        a = levels[-1]
        if a.shape[0] % 2:
            a = np.concatenate([a, a[-1:]], 0)
        if a.shape[1] % 2:
            a = np.concatenate([a, a[:, -1:]], 1)
        levels.append(0.25 * (a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2]))
    return levels


def _bilinear(img: np.ndarray, uv: np.ndarray) -> np.ndarray:
    """img (h, w, c) read bilinearly at uv (n, 2) (0..1 over the image, edges clamped)."""
    h, w = img.shape[:2]
    x = np.clip(uv[:, 0] * w - 0.5, 0, w - 1)
    y = np.clip(uv[:, 1] * h - 0.5, 0, h - 1)
    x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
    x1, y1 = np.minimum(x0 + 1, w - 1), np.minimum(y0 + 1, h - 1)
    fx, fy = (x - x0)[:, None], (y - y0)[:, None]
    top = img[y0, x0] * (1 - fx) + img[y0, x1] * fx
    bottom = img[y1, x0] * (1 - fx) + img[y1, x1] * fx
    return top * (1 - fy) + bottom * fy


def _fetch(levels: list, uv: np.ndarray, level: np.ndarray) -> np.ndarray:
    """A mip pyramid (_pyramid) read trilinearly at uv (n, 2) and mip level (n,) (0: the image)."""
    level = np.clip(level, 0, len(levels) - 1)
    lo = np.floor(level).astype(int)
    frac = (level - lo)[:, None]
    out = np.zeros((len(uv), levels[0].shape[2]))
    for k in np.unique(lo).tolist():
        sel = lo == k
        a = _bilinear(levels[k], uv[sel])
        if k + 1 < len(levels):
            a = a + (_bilinear(levels[k + 1], uv[sel]) - a) * frac[sel]
        out[sel] = a
    return out


def _behind(surf: _Surfaces, origins, dirs, cand, footprint=None):
    """What each ray sees behind its lens: the lens layers and the first opaque surface
    (HOUSING if none) composited front to back. Returns the RGBA, whether the ray met
    anything, and the distance to the first opaque surface, its glow mask, whether it is
    a lamp (_Surfaces.lamp; RAY_DEPTH, 0 and False if none) and its triangle (-1 if none).
    footprint (n,): each ray's lens texel size on the car (_Surfaces.sample)."""
    n = len(origins)
    acc = np.zeros((n, 4))
    trans = np.ones(n)
    hits = np.zeros(n, bool)
    solid_at = np.full(n, RAY_DEPTH)
    solid_mask = np.zeros(n)
    solid_lamp = np.zeros(n, bool)
    solid_tri = np.full(n, -1)
    if len(cand):
        tris = (surf.pts[cand, 0], surf.pts[cand, 1] - surf.pts[cand, 0], surf.pts[cand, 2] - surf.pts[cand, 0])
        hi_i, hi_j, hi_t, hi_u, hi_v = _intersect_sparse(origins, dirs, tris, bounds=(surf.lo[cand], surf.hi[cand]))
        if len(hi_i):
            # Sort sparse hits by (ray, distance, candidate index) and composite up to MAX_LAYERS + 2 per ray.
            order = np.lexsort((hi_j, hi_t, hi_i))
            hi_i, hi_j, hi_t, hi_u, hi_v = hi_i[order], hi_j[order], hi_t[order], hi_u[order], hi_v[order]
            cnt = np.bincount(hi_i, minlength=n)
            starts = np.cumsum(cnt) - cnt
            rank = np.arange(len(hi_i), dtype=np.int64) - np.repeat(starts, cnt)
            max_layers = min(MAX_LAYERS + 2, int(cnt.max()))
            for j_layer in range(max_layers):
                sel = np.flatnonzero(rank == j_layer)
                if not len(sel):
                    break
                r_all = hi_i[sel]
                tri_all = cand[hi_j[sel]]
                dist_all = hi_t[sel]
                live = (trans[r_all] > 0.01) & ~((surf.kind[tri_all] == 2) & (dist_all < SAME_LAYER))
                if not live.any():
                    continue
                lsel = sel[live]
                r = hi_i[lsel]
                tri = cand[hi_j[lsel]]
                dist = hi_t[lsel]
                rgba = surf.sample(tri, hi_u[lsel], hi_v[lsel], None if footprint is None else footprint[r])
                hits[r] = True
                solid = surf.kind[tri] != 2
                rule = surf.opacity[tri]
                a = np.where(solid, 1.0, np.minimum(np.maximum(rgba[:, 3] / 255.0, rule[:, 0]), rule[:, 1]))
                acc[r] += (trans[r] * a)[:, None] * rgba
                if solid.any():
                    rs = r[solid]
                    solid_at[rs] = dist[solid]
                    solid_mask[rs] = rgba[solid, 3]
                    solid_lamp[rs] = surf.lamp[tri[solid]]
                    solid_tri[rs] = tri[solid]
                trans[r] *= 1 - a
    acc += trans[:, None] * np.array(HOUSING, float)
    return acc, hits, solid_at, solid_mask, solid_lamp, solid_tri


def _axis_fallback(surf: _Surfaces, origins, dirs, found, front: bool = True, footprint=None) -> int:
    """A lens's rays that met no lamp along the lens normal, again along the car's axis into
    the car (+z from the front, -z from the rear: Forza's front is -z): a laid-back head lamp
    lens (the Panoz Esperante's, its normal 65% up) sees the housing floor along its normal
    and the reflector bowls a camera ahead of the car sees through it along the axis; a tail
    lamp lens wrapped round the wing or laid along the boot lid, the same from behind. A ray's
    results (`found`: _behind's arrays, in place) take the axis ray's where that meets a lamp.
    Only a lens facing out of the car's end (AXIS_MIN_FACING on average over its rays: along the
    axis, a side marker's would run along the flank), and only its points that face out. Returns
    the rays changed. footprint: each ray's lens texel size (_behind)."""
    outward = dirs[:, 2] if front else -dirs[:, 2]  # dirs point in: -normal
    if not len(outward) or outward.mean() < AXIS_MIN_FACING:
        return 0
    redo = np.nonzero(~found[4] & (outward > 0))[0]
    if not len(redo):
        return 0
    axis = np.tile([0.0, 0.0, 1.0 if front else -1.0], (len(redo), 1))
    start = origins[redo] + dirs[redo] * 0.001 - axis * 0.002  # off the lens along the axis
    if len(redo) > RAY_CHUNK:
        order = np.lexsort((np.floor(start[:, 1] * 25.0), np.floor(start[:, 0] * 25.0)))
        redo = redo[order]
        start = start[order]
    changed = 0
    for c0 in range(0, len(redo), RAY_CHUNK):
        rows = redo[c0 : c0 + RAY_CHUNK]
        o, d = start[c0 : c0 + RAY_CHUNK], axis[: len(rows)]
        ends = o + d * RAY_DEPTH
        got = _behind(
            surf,
            o,
            d,
            surf.near(np.minimum(o.min(0), ends.min(0)), np.maximum(o.max(0), ends.max(0))),
            None if footprint is None else footprint[rows],
        )
        take = got[4]
        for out, new in zip(found, (got[0], got[1], got[2], got[3], got[4], got[5])):
            out[rows[take]] = new[take]
        changed += int(take.sum())
    return changed


def _neighbours(pos: np.ndarray, radius: float) -> list:
    """The points (pos: (n, 3)) within `radius` of each other, as np.linalg.norm of their
    difference finds them, each point with itself: (rows, columns, mask (rows, columns))
    per chunk of RAY_CHUNK rows."""
    finite = np.nonzero(np.isfinite(pos).all(1))[0]
    if not len(finite):
        return []
    fp = pos[finite]
    cell = np.floor(fp / (2 * radius)).astype(np.int64)
    order = finite[np.lexsort((cell[:, 2], cell[:, 1], cell[:, 0]))]
    # Sort finite points by x so each chunk narrows candidate columns via binary search.
    x_order = finite[np.argsort(fp[:, 0])]
    x_sorted = pos[x_order, 0]
    y_sorted = pos[x_order, 1]
    z_sorted = pos[x_order, 2]
    margin = radius * (1 + 1e-6)
    r2 = radius * radius
    eps = float(np.finfo(pos.dtype).eps) if np.issubdtype(pos.dtype, np.floating) else 2.220446049250313e-16
    r2_tol = max(1e-12, 64.0 * eps) * r2
    chunk = min(RAY_CHUNK, 128)
    out = []
    for c0 in range(0, len(order), chunk):
        rows = order[c0 : c0 + chunk]
        p = pos[rows]
        lo, hi = p.min(0) - margin, p.max(0) + margin
        a = int(np.searchsorted(x_sorted, lo[0], "left"))
        b = int(np.searchsorted(x_sorted, hi[0], "right"))
        if a >= b:
            out.append((rows, np.empty(0, dtype=np.intp), np.zeros((len(rows), 0), dtype=bool)))
            continue
        sub_y = y_sorted[a:b]
        sub_z = z_sorted[a:b]
        keep = (sub_y >= lo[1]) & (sub_y <= hi[1]) & (sub_z >= lo[2]) & (sub_z <= hi[2])
        cols = np.sort(x_order[a:b][keep])
        q = pos[cols]
        dx = p[:, 0:1] - q[None, :, 0]
        dy = p[:, 1:2] - q[None, :, 1]
        dz = p[:, 2:3] - q[None, :, 2]
        d2 = dx * dx
        d2 += dy * dy
        d2 += dz * dz
        near = d2 < r2
        edge = np.abs(d2 - r2) <= r2_tol
        if edge.any():
            near[edge] = np.sqrt(d2[edge]) < radius
        out.append((rows, cols, near))
    return out


def _closing(pos: np.ndarray, values: np.ndarray, radius: float) -> np.ndarray:
    """Morphological closing of per-ray values over the lens (max, then min, of the rays
    within `radius` of each): fills dips narrower than the radius, keeps the rim's falloff."""
    from dsfforza import _accel

    fast = _accel.lenses_closing(pos, values, radius)
    if fast is not None:
        return fast
    chunks = _neighbours(pos, radius)
    out = values
    for reduce, fill in ((np.max, -np.inf), (np.min, np.inf)):
        res = np.full_like(out, fill)  # rays near nothing (non-finite) get the fill
        for rows, cols, near in chunks:
            res[rows] = reduce(np.where(near, out[cols][None], fill), axis=1)
        out = res
    return out


def _shape(pos: np.ndarray, depth: np.ndarray, lamp: np.ndarray) -> np.ndarray:
    """The reflector's shape at each sample: the depth of the lamp there (0 where no lamp),
    its bulb filled (_closing, GLOW_BULB), against the lamp's full depth (GLOW_DEPTH_REF);
    0..1. A lamp under GLOW_FLAT deep is flat: 1 everywhere over it."""
    closed = _closing(pos, np.where(lamp, depth, 0.0), GLOW_BULB)
    ref = np.percentile(closed[lamp], GLOW_DEPTH_REF) if lamp.any() else 0.0
    if ref < GLOW_FLAT:
        return lamp.astype(float)
    return np.clip(closed / ref, 0.0, 1.0)


def lens_glow(passed, ray, ray_pos, depth, mask, lamp) -> np.ndarray | None:
    """Raw glow (0..255, Forza's scale) of one clear front lens's texels from the lamp behind
    them, or None when too little of the lens lies over a lamp (it keeps its own score).
    Per texel: the share of the lamp's light it passes (a lens's filter, a cover's 1 - opacity
    plus its own mask), ray index; per ray: start point, the distance to its first opaque
    surface, that surface's glow mask and whether it is a lamp (bulb, reflector:
    _Surfaces.lamp).

    The lamp's glow (its mask, at least GLOW_REFLECTOR) as the glass passes it, times the
    reflector's shape (_shape: the depth of the lamp behind each texel). Over a housing, paint
    or trim it is 0."""
    if len(ray) == 0 or lamp[ray].mean() < GLOW_MIN_SHARE:
        return None
    shape = _shape(ray_pos, depth, lamp)
    light = np.where(lamp, np.maximum(mask, GLOW_REFLECTOR), 0.0) * shape
    return light[ray] * passed


def lamp_glow(sections, lods, atlases: fm.AtlasCache, glow: np.ndarray, owners: dict | None = None) -> int:
    """Raw glow (0..255, Forza's scale) of the front head lamp surfaces (lights.TECHNIQUE_FUNCTION
    head lamp techniques: reflectors and bulbs, seen directly or through DSF's clear glass) of
    the finest of `lods`, into `glow` (new_glow) where it is still NaN: the texel's Forza mask
    (at least GLOW_REFLECTOR) times the reflector's shape (_shape: how deep each point sits
    behind the subsection's front). One lamp per subsection (owners: _GlowSum). Returns the number
    of texels set."""
    from dsfforza.convert import lights

    head = {t for t, (f, _) in lights.TECHNIQUE_FUNCTION.items() if f == lights.HEAD}
    lod = min(lods)
    w, h, rgba = atlases.get(fm.LIGHTS)
    src = np.frombuffer(bytes(rgba), np.uint8).reshape(h, w, 4)
    acc = _GlowSum(h, w, glow, owners)
    for section in sections:
        for sub in section.subsections:
            if sub.lod != lod or sub.material not in head:
                continue
            m = _resolve(section, sub, atlases)
            if m.family != fm.LIGHTS or m.kind != "textured":
                continue
            pool = section.vertices_for(sub)
            cols, rows, pos = [], [], []
            tris = sub.triangles()
            every_x, every_y, every_b, at = _sub_texels(m, pool, tris, w, h)
            for k, t in enumerate(tris):
                P = np.array([pool[i].position for i in t], float)
                ix, iy, bary = (a[at[k] : at[k + 1]] for a in (every_x, every_y, every_b))
                ok = (ix >= 0) & (ix < w) & (iy >= 0) & (iy < h)
                cols.append(ix[ok])
                rows.append(iy[ok])
                pos.append(bary[ok] @ P)
            if not cols:
                continue
            ix, iy, pos = np.concatenate(cols), np.concatenate(rows), np.concatenate(pos)
            if not len(ix) or pos[:, 2].mean() >= GLOW_FRONT_Z:
                continue
            step = max(RAY_STEP, math.ceil(math.sqrt(len(ix) / RAYS_PER_LENS)))
            _, first, inverse = np.unique((iy // step) * w + ix // step, return_index=True, return_inverse=True)
            # Forza's front is -z: depth behind the subsection's frontmost point.
            depth = pos[first, 2] - pos[:, 2].min()
            shape = _shape(pos[first], depth, np.ones(len(first), bool))
            acc.add(iy, ix, np.maximum(src[iy, ix, 3], GLOW_REFLECTOR) * shape[inverse], pos, (section, sub))
    new = acc.done & np.isnan(glow[..., 0])
    acc.write(glow, new)
    return int(new.sum())


def new_glow(h: int, w: int) -> np.ndarray:
    """An empty glow map for bake and lamp_glow, the size of the Lights atlas: per texel the raw
    glow, its lamp (a number per lens or head lamp subsection), where the surface it covers
    sits in a front view (|x|: the left and right lamps often share their texels, and y, in
    Forza model space) and the share of the lamp's light the glass in front of it passes (a
    lens's filter, a cover's (1 - opacity)^2; 1 bare), applied after day_glow's ranking; NaN
    where none."""
    return np.full((h, w, 5), np.nan)


class _GlowSum:
    """Raw glow and positions summed over the triangles sampling each texel, one lamp number per
    add() (after those already in `glow`). owners: gets lamp number -> (section, sub) each lamp
    comes from."""

    def __init__(self, h: int, w: int, glow: np.ndarray, owners: dict | None = None):
        self.total = np.zeros((h, w, 6))  # raw, |x|, y, |x|^2, y^2, passed
        self.count = np.zeros((h, w))
        self.lamp = np.full((h, w), np.nan)
        self.owners = owners if owners is not None else {}
        lamps = glow[..., 1]
        self.next = int(np.nanmax(lamps)) + 1 if np.isfinite(lamps).any() else 0

    def add(self, iy, ix, raw, pos, owner=None, passed=None) -> None:
        x, y = np.abs(pos[:, 0]), pos[:, 1]
        passed = np.ones(len(raw)) if passed is None else passed
        np.add.at(self.total, (iy, ix), np.stack([raw, x, y, x * x, y * y, passed], 1))
        np.add.at(self.count, (iy, ix), 1)
        self.lamp[iy, ix] = self.next
        self.owners[self.next] = owner
        self.next += 1

    @property
    def done(self) -> np.ndarray:
        return self.count > 0

    def write(self, glow: np.ndarray, where: np.ndarray) -> None:
        mean = self.total[where] / self.count[where, None]
        glow[where, 0] = mean[:, 0]
        glow[where, 1] = self.lamp[where]
        # A texel that lamps in different places share (the Mercedes SLR's four projector
        # lenses, two a side) has no one place: no rim fade (NaN).
        spread = mean[:, 3] - mean[:, 1] ** 2 + mean[:, 4] - mean[:, 2] ** 2
        one = spread < GLOW_SHARED**2
        glow[where, 2:4] = np.where(one[:, None], mean[:, 1:3], np.nan)
        glow[where, 4] = mean[:, 5]


def _rim(mask: np.ndarray) -> np.ndarray:
    """Each pixel of `mask`'s distance to its edge (chessboard, in pixels; 0 outside)."""
    dist = np.zeros(mask.shape)
    inside = mask.copy()
    k = 0
    while inside.any():
        k += 1
        dist[inside] = k
        core = inside.copy()
        core[1:] &= inside[:-1]
        core[:-1] &= inside[1:]
        core[:, 1:] &= inside[:, :-1]
        core[:, :-1] &= inside[:, 1:]
        core[0] = core[-1] = False
        core[:, 0] = core[:, -1] = False
        inside = core
    return dist


def _detail(image: np.ndarray, mask: np.ndarray, radius: int) -> np.ndarray:
    """image / (its mean over the (2 radius + 1)^2 box within mask), 1 outside mask."""
    v = np.where(mask, image, 0.0)
    n = mask.astype(float)
    for a in (0, 1):
        for arr in (v, n):
            c = np.cumsum(np.pad(arr, [(radius + 1, radius) if k == a else (0, 0) for k in (0, 1)]), axis=a)
            arr[...] = np.take(c, np.arange(2 * radius + 1, c.shape[a]), axis=a) - np.take(
                c, np.arange(0, c.shape[a] - 2 * radius - 1), axis=a
            )
    mean = np.where(n > 0, v / np.maximum(n, 1e-9), 1.0)
    return np.where(mask & (mean > 1e-6), image / np.maximum(mean, 1e-6), 1.0)


def day_glow(glow: np.ndarray, view, colour: np.ndarray | None = None) -> np.ndarray | None:
    """Glow alpha (DSF, 0..255) from a glow map (new_glow: raw glow from lens_glow and
    lamp_glow, lamps, positions). view: what a camera straight ahead sees (Texturing._lamp_view:
    the (rows, columns) of the texel each sample sees, the (H, W) mask of the samples, and the
    view's origin x, y and step in metres).

    Each lamp's rim as the camera sees it fades out: a texel GLOW_RIM or less of the way from
    the lamp's edge to its middle has its raw glow scaled down to 0 at the edge (vanilla lamps
    are dark at the rim). Then per lamp each value's rank among the lamp's visible samples
    goes onto vanilla's day-lit head lamp alpha (DAY_HEAD_ALPHA). So every head lamp glows as
    much as vanilla's, brightest where Forza's light and the reflector's shape are, and a bumper
    lamp doesn't push the main lamps down; raw 0 (a lens over a dark housing) stays 0. Lamps
    with fewer than GLOW_MIN_SAMPLES visible samples keep NaN (hidden reflectors behind a lens;
    the converted alpha). None when no lamp is mapped.

    colour: the Lights atlas (h, w, 3+) the car is drawn with: each lamp's raw glow follows the
    detail of its visible picture (GLOW_DETAIL_*) before the ranking (#286)."""
    from dsfforza.convert import dsf_materials as dm

    seen, grid, (x0, y0), step = view
    raw, lamps = glow[..., 0].copy(), glow[..., 1]
    seen_lamp = lamps[seen]
    image = np.full(grid.shape, np.nan)
    image[grid] = np.where(np.isfinite(raw[seen]), seen_lamp, np.nan)
    out = np.full(raw.shape, np.nan)
    for g in np.unique(image[np.isfinite(image)]):
        mask = image == g
        if mask.sum() < GLOW_MIN_SAMPLES:
            continue
        mine = (lamps == g) & np.isfinite(raw)
        if GLOW_RIM > 0:
            rim = _rim(mask)
            row = np.floor(np.nan_to_num(glow[..., 3][mine] - y0) / step).astype(int)
            placed = np.isfinite(glow[..., 3][mine])
            row = np.where(placed, row, 0)
            d = np.zeros(len(row))
            for side in (1, -1):  # |x| on either side: the lamp's own
                col = np.floor(np.nan_to_num(side * glow[..., 2][mine] - x0) / step).astype(int)
                inside = placed & (row >= 0) & (row < grid.shape[0]) & (col >= 0) & (col < grid.shape[1])
                d[inside] = np.maximum(d[inside], rim[row[inside], col[inside]])
            raw[mine] *= np.where(placed, np.minimum(1.0, d / (GLOW_RIM * rim.max())), 1.0)
        if colour is not None and GLOW_DETAIL_GAMMA:
            # The lamp's own picture as the camera sees it: each seen texel's brightness against
            # its neighbourhood's; a texel seen by several samples takes their mean.
            lum = colour[..., :3].max(-1).astype(float)
            picture = np.zeros(grid.shape)
            picture[grid] = lum[seen]
            ratio = _detail(picture, mask, max(1, round(GLOW_DETAIL_RADIUS / step)))
            rows, cols = seen
            pick = mask[grid]
            acc = np.zeros(raw.shape)
            cnt = np.zeros(raw.shape)
            np.add.at(acc, (rows[pick], cols[pick]), ratio[mask])
            np.add.at(cnt, (rows[pick], cols[pick]), 1)
            factor = np.where(cnt > 0, acc / np.maximum(cnt, 1), 1.0)
            factor = np.clip(factor, *GLOW_DETAIL_CLIP) ** GLOW_DETAIL_GAMMA
            raw[mine] *= factor[mine]
        visible = (seen_lamp == g) & np.isfinite(raw[seen])
        pool = np.sort(raw[seen][visible])
        r = raw[mine]
        # The share of the lamp's visible samples below each value (ties: the middle).
        rank = (np.searchsorted(pool, r, "left") + np.searchsorted(pool, r, "right")) / (2 * len(pool))
        alpha = np.where(r > 0, np.interp(rank * 100, dm.LAMP_PERCENTILES, DAY_HEAD_ALPHA), 0.0)
        out[mine] = alpha * np.nan_to_num(glow[..., 4][mine], nan=1.0)
    return out if np.isfinite(out).any() else None


# Tail and brake lamps seen from behind (#290, #391). Each rear lamp the lamp plan makes a tail
# lamp (0x18) or a brake and indicator lamp (0x19 / 0x1A) is ranked on its own onto vanilla's
# visible 0x18 tail alpha (TAIL_RED_ALPHA): every texel of its triangles (lenses included), in the
# pool of what a camera straight behind sees of that lamp, by its picture's detail (GLOW_DETAIL_*)
# and its glow order (the matched score; FM4's lamps by the texel's red, the mask Forza glows them
# with). The game glows each lamp as a whole (lights-re.md); before the plan, the red patches a view
# saw stood in for lamps and missed grey FM4 tail texels and lenses over a tail (the V12 Vantage).
TAIL_MIN_SAMPLES = 40
# The dimmest share of each ported tail lamp's visible pixels that stays dark: a ported tail lamp is
# drawn over about 2.5 times vanilla's red area (render_compare's rear view: median 7,108 px against
# 2,867; reflectors, bezels and lens edges), so ranked whole onto vanilla's distribution 56% of it
# lit where vanilla lights 26% of its own, an even glow. The rest is ranked onto TAIL_RED_ALPHA.
# A geometry heuristic: the game thresholds nothing (each texel glows alpha x the lamp's colour,
# research/lights-re.md); it stands for the lamp's lit area, which DSF can't otherwise match.
TAIL_DARK = 0.4
# Vanilla's 0x18 tail lamps (DaytimeRunning + Brakes, the converter's tail type): the texel alpha
# of the visible red lamp pixels at dsf_materials.LAMP_PERCENTILES (render_compare's renderer,
# rear view, 56 vehicles, 137,610 pixels; out/l8/head_survey.py HEAD_REAR, HEAD_ALPHA_DUMP; per vehicle
# p95 52 / 106 / 210).
TAIL_RED_ALPHA = (0, 3, 12, 23, 33, 41, 49, 62, 80, 103, 122, 141, 158, 186, 243, 243, 247, 247, 255)


def rear_lamp_glow(atlas: np.ndarray, view, tris, lamp_ids, order: np.ndarray | None = None) -> np.ndarray | None:
    """Glow alpha (DSF, 0..255) of the planned rear lamps a camera straight behind the car sees, a
    float array the size of the Lights atlas, NaN elsewhere; None without any. atlas: the Lights
    atlas (h, w, 4) the car is drawn with (lenses baked); view: Texturing._lamp_view(front=False,
    grid=True, rear_half=True); tris: atlas UVs (n, 3, 2) of the lamps' triangles; lamp_ids (n,):
    each triangle's planned lamp; order (h, w): the glow order of the texels within a lamp (default
    the matched score, dsf_materials.lamp_score). A lamp's pool is what the view sees of it (the
    samples on its texels, TAIL_MIN_SAMPLES or more), each sample's order times its picture's
    detail; every texel of its triangles is ranked in that pool by its own order times its detail
    (its samples', else the triangle's mean), onto TAIL_RED_ALPHA, the dimmest TAIL_DARK of the lamp
    at 0. A texel of several triangles takes their mean."""
    from dsfforza.convert import dsf_materials as dm

    seen, grid, _, step = view
    rows, cols = seen
    h, w = atlas.shape[:2]
    rgb = atlas[..., :3].astype(float)
    if order is None:
        order = atlas[..., 3] / 255 * (0.6 + 0.4 * rgb.max(-1) / 255)
    tris = np.asarray(tris, float).reshape(-1, 3, 2)
    lamp_ids = np.asarray(lamp_ids, int)
    every_x, every_y, _, at = _texels_many(tris * (w, h))
    # Each texel's lamp (the last triangle's where lamps share it: mirrored sides share pictures).
    texel_lamp = np.full((h, w), -1)
    for n in range(len(tris)):
        ix, iy = every_x[at[n] : at[n + 1]], every_y[at[n] : at[n + 1]]
        ok = (ix >= 0) & (ix < w) & (iy >= 0) & (iy < h)
        texel_lamp[iy[ok], ix[ok]] = lamp_ids[n]
    image = np.full(grid.shape, -1)
    image[grid] = texel_lamp[rows, cols]
    bright = np.zeros(grid.shape)
    bright[grid] = rgb[rows, cols].max(-1)
    score = np.zeros(grid.shape)
    score[grid] = order[rows, cols]
    radius = max(1, round(GLOW_DETAIL_RADIUS / step))
    factor = np.ones(grid.shape)
    pools = {}
    for k in np.unique(lamp_ids):
        lamp = image == k
        if lamp.sum() < TAIL_MIN_SAMPLES:
            continue
        if GLOW_DETAIL_GAMMA:
            f = np.clip(_detail(bright, lamp, radius), *GLOW_DETAIL_CLIP) ** GLOW_DETAIL_GAMMA
            factor[lamp] = f[lamp]
        pools[int(k)] = np.sort((score * factor)[lamp])
    if not pools:
        return None
    # The detail factor of the atlas texel each sample sees, for the triangles' texels below.
    seen_factor = np.zeros((h, w))
    seen_count = np.zeros((h, w))
    np.add.at(seen_factor, (rows, cols), factor[grid])
    np.add.at(seen_count, (rows, cols), 1)
    acc, cnt = np.zeros((h, w)), np.zeros((h, w))
    for n in range(len(tris)):
        pool = pools.get(int(lamp_ids[n]))
        if pool is None:
            continue
        ix, iy = every_x[at[n] : at[n + 1]], every_y[at[n] : at[n + 1]]
        ok = (ix >= 0) & (ix < w) & (iy >= 0) & (iy < h)
        ix, iy = ix[ok], iy[ok]
        if not len(ix):
            continue
        # A texel the view sees takes its own samples' detail (as the pool does); the others the
        # triangle's mean over its seen texels.
        on = seen_count[iy, ix] > 0
        own = np.where(on, seen_factor[iy, ix] / np.maximum(seen_count[iy, ix], 1), 0.0)
        f = np.where(on, own, own[on].mean() if on.any() else 1.0)
        values = order[iy, ix] * f
        r = (np.searchsorted(pool, values, "left") + np.searchsorted(pool, values, "right")) / (2 * len(pool))
        r = np.clip((r - TAIL_DARK) / (1 - TAIL_DARK), 0.0, 1.0)
        np.add.at(acc, (iy, ix), np.interp(r * 100, dm.LAMP_PERCENTILES, TAIL_RED_ALPHA))
        np.add.at(cnt, (iy, ix), 1)
    if not cnt.any():
        return None
    return np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan)


def _lens_samples(section, sub, m, w: int, h: int):
    """A lens subsection's texel samples on the (w, h) Lights atlas: (ix, iy, position,
    normal) arrays, one row per texel centre inside each triangle, the size of its texels
    on the car (m, sqrt(area / distinct texels)) and each sample's (its triangle's: a lens
    subsection may hold fine and coarse lenses, m); None without any."""
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    pool = section.vertices_for(sub)
    t_arr = sub_tri_array(sub)
    if not len(t_arr):
        return None
    pos_arr, nrm_arr, uv0_arr, *_ = pool_arrays(pool)
    if isinstance(m, dm.TileWrapped):
        tris = sub.triangles()
        uv_px = np.array([_tri_uv(m, pool, t) for t in tris], dtype=np.float64).reshape(-1, 3, 2) * (w, h)
    else:
        x_off, x_scale, y_off, y_scale = m.uv_transform
        uv_t = uv0_arr[t_arr]
        uv_px = np.empty_like(uv_t)
        uv_px[:, :, 0] = (uv_t[:, :, 0] * x_scale + x_off) * w
        uv_px[:, :, 1] = (uv_t[:, :, 1] * y_scale + y_off) * h
    every_x, every_y, every_b, at = _texels_many(uv_px)
    p_all = pos_arr[t_arr]  # (T, 3, 3)
    n_all = nrm_arr[t_arr]  # (T, 3, 3)
    e1 = p_all[:, 1] - p_all[:, 0]
    e2 = p_all[:, 2] - p_all[:, 0]
    faces = np.cross(e1, e2)
    face_len = np.linalg.norm(faces, axis=1)
    tri_areas = 0.5 * face_len
    area = 0.0
    for a in tri_areas.tolist():
        area += a
    ok = (every_x >= 0) & (every_x < w) & (every_y >= 0) & (every_y < h)
    if not ok.any():
        return None
    counts = np.diff(at)
    owner = np.repeat(np.arange(len(t_arr), dtype=np.intp), counts)
    ix = every_x[ok]
    iy = every_y[ok]
    ti = owner[ok]
    # Keep 2D (M, 3) @ (3, 3) BLAS dgemm per sampled triangle to avoid 1-ULP ray-edge drift.
    n_out = len(ix)
    pos = np.empty((n_out, 3), dtype=np.float64)
    n_raw = np.empty((n_out, 3), dtype=np.float64)
    at_list = at.tolist()
    pos_cursor = 0
    for k in np.flatnonzero(counts).tolist():
        s, e = at_list[k], at_list[k + 1]
        ok_k = ok[s:e]
        if not ok_k.any():
            continue
        bk = every_b[s:e][ok_k]
        m_k = len(bk)
        pos[pos_cursor : pos_cursor + m_k] = bk @ p_all[k]
        n_raw[pos_cursor : pos_cursor + m_k] = bk @ n_all[k]
        pos_cursor += m_k
    length = np.linalg.norm(n_raw, axis=1)
    fn = faces / np.where(face_len > 0.0, face_len, 1.0)[:, None]
    flip = (fn * n_all.sum(axis=1)).sum(axis=1) < 0.0
    fn = np.where(flip[:, None], -fn, fn)
    nrm = np.where(length[:, None] > 1e-6, n_raw / np.maximum(length, 1e-12)[:, None], fn[ti])
    uv_areas = 0.5 * np.abs(
        (uv_px[:, 1, 0] - uv_px[:, 0, 0]) * (uv_px[:, 2, 1] - uv_px[:, 0, 1])
        - (uv_px[:, 1, 1] - uv_px[:, 0, 1]) * (uv_px[:, 2, 0] - uv_px[:, 0, 0])
    )
    tri_sizes = np.sqrt(tri_areas / np.maximum(uv_areas, 1.0))
    sizes = tri_sizes[ti]
    texel = math.sqrt(area / len(np.unique(iy * w + ix)))
    return ix, iy, pos, nrm, texel, sizes


def _scrambled(samples, h: int, w: int) -> np.ndarray:
    """(h, w) mask of the texels left as the lens's own: the texels of a coarse lens (texels
    over COARSE_TEXEL) that lens points more than SCRAMBLED_SPREAD apart sample (positions
    with x folded to |x|, so mirrored left and right lamps on one texel agree), and all its
    texels when they are most of it (a swatch stretched over the lens keeps its flat tint).
    `samples`: (section, sub, m, _lens_samples or None) of every lens."""
    lo = np.full((h * w, 3), np.inf)
    hi = np.full((h * w, 3), -np.inf)
    for *_, got in samples:
        if got is None:
            continue
        ix, iy, pos = got[:3]
        folded = pos.copy()
        folded[:, 0] = np.abs(folded[:, 0])
        k = iy * w + ix
        for a in range(3):
            np.minimum.at(lo[:, a], k, folded[:, a])
            np.maximum.at(hi[:, a], k, folded[:, a])
    spread = np.where(np.isfinite(lo).all(1), (hi - lo).max(1), 0.0)
    out = np.zeros(h * w, bool)
    for *_, got in samples:
        if got is None:
            continue
        ix, iy, _, _, texel, _ = got
        k = iy * w + ix
        far = spread[k] > SCRAMBLED_SPREAD
        if texel > COARSE_TEXEL and far.any():
            out[k if far.mean() > SWATCH_SHARE else k[far]] = True
    return out.reshape(h, w)


def _tint_behind(surf: _Surfaces, tris, tint: np.ndarray, out, w: int, h: int, tinted) -> int:
    """A swatch lens's flat tint (the root of lens_filter: per channel in bytes) multiplied into every texel of
    the Lights surfaces behind it (surf triangles `tris`), into `out` (h, w, 4), once a texel
    (`tinted` marks those). The texels keep their alpha (their glow mask). Returns the texels
    tinted."""
    count = 0
    tris = [k for k in tris if surf.kind[k] == 1 and surf.family[k] == fm.LIGHTS]
    every_x, every_y, _, at = _texels_many(surf.uvs[np.array(tris, np.int64)] * (w, h))
    for n in range(len(tris)):
        ix, iy = every_x[at[n] : at[n + 1]], every_y[at[n] : at[n + 1]]
        ok = (ix >= 0) & (ix < w) & (iy >= 0) & (iy < h)
        ix, iy = ix[ok], iy[ok]
        new = ~tinted[iy, ix]
        ix, iy = ix[new], iy[new]
        out[iy, ix, :3] = out[iy, ix, :3] * tint
        tinted[iy, ix] = True
        count += len(ix)
    return count


def _weight(rgb: np.ndarray) -> np.ndarray:
    """The brightness factor of dsf_materials.lamp_score: 0.6 + 0.4 x brightest channel."""
    return 0.6 + 0.4 * rgb[:, :3].max(1) / 255


def _bake_cache_get(retry_cache, bake_key, rgba, glow, dropped, owners, filters):
    import copy as _copy

    hit = retry_cache.get(bake_key)
    if hit is None:
        return None
    c_rgba, c_glow, c_dropped, c_owners, c_filters, c_report = hit
    rgba[:] = c_rgba
    if glow is not None and c_glow is not None:
        glow[:] = c_glow
    if dropped is not None and c_dropped is not None:
        dropped.update(c_dropped)
    if owners is not None and c_owners is not None:
        owners.update(c_owners)
    if filters is not None and c_filters is not None:
        filters[:] = c_filters
    return _copy.deepcopy(c_report)


def _bake_cache_put(retry_cache, bake_key, rgba, glow, dropped, owners, filters, report):
    import copy as _copy

    if retry_cache is None or bake_key is None:
        return
    retry_cache[bake_key] = (
        bytes(rgba),
        glow.copy() if glow is not None else None,
        set(dropped) if dropped is not None else None,
        dict(owners) if owners is not None else None,
        filters.copy() if filters is not None else None,
        _copy.deepcopy(report),
    )


def bake(
    sections,
    lods,
    atlases: fm.AtlasCache,
    lens_ids: set,
    car_dir: Path,
    glow: np.ndarray | None = None,
    dropped: set | None = None,
    owners: dict | None = None,
    filters: np.ndarray | None = None,
    *,
    retry_cache: dict | None = None,
    skip_ids: set[int] | frozenset[int] | None = None,
) -> dict:
    """Bake every lamp glass subsection (id(sub) in lens_ids, Lights atlas: lenses, lamp glass,
    covers; is_glass_technique) of the finest of `lods` over what lies behind it, into atlases'
    Lights texels (in place). glow: a glow map (new_glow) that gets the raw glow of the clear
    front lens and cover texels (lens_glow, one lamp per lens, for day_glow); without it they
    keep their lamp score like the coloured ones; owners: gets their lamps' subsections
    (_GlowSum). filters: an (h, w, 3) array (NaN) that gets each lens texel's filter (lens_filter,
    linear RGB: what the lens multiplies the light behind it by). dropped: gets (section name,
    technique) of the
    swatch lenses left out (their tint goes onto the lamp behind them, SWATCH_TINT).
    Returns a report: {"<section>/<technique>": {"texels", "behind" (share of rays that met
    something), "shared" (texels left alone)}}."""
    from dsfforza.convert import lights

    lod = min(lods)
    settings = glass_settings(car_dir)
    surf = _Surfaces(sections, lod, atlases, lens_ids, settings, skip_ids=skip_ids)
    if not surf.lens_subs:
        return {}
    w, h, rgba = atlases.get(fm.LIGHTS)
    src = np.frombuffer(bytes(rgba), np.uint8).reshape(h, w, 4).astype(float)
    # Texels non-lens triangles sample (any planned LOD): left as they are.
    used = np.zeros((h, w), bool)
    for section in sections:
        for sub in section.subsections:
            if sub.lod not in lods or id(sub) in lens_ids or (skip_ids and id(sub) in skip_ids):
                continue
            m = _resolve(section, sub, atlases)
            if m.family != fm.LIGHTS or m.kind != "textured" or m.role not in (fm.TEXTURED, fm.TRIM, fm.PAINT):
                continue
            if getattr(m, "drifted", False):
                continue  # a coarse LOD's drifted UVs (dsf_materials.unwrap_tiles): the Ferrari F50's lens kept them
            pool = section.vertices_for(sub)
            ix, iy, _, _ = _sub_texels(m, pool, sub.triangles(), w, h)
            used[iy.clip(0, h - 1), ix.clip(0, w - 1)] = True
    bake_key = (
        (
            "lenses_bake",
            lod,
            tuple(id(s) for s in sections),
            tuple(id(sub) for _, sub, _ in surf.lens_subs),
            tuple(sorted(skip_ids)) if skip_ids else (),
            used.tobytes(),
            glow is not None,
            dropped is not None,
            owners is not None,
            filters is not None,
        )
        if retry_cache is not None
        else None
    )
    if bake_key is not None:
        cached = _bake_cache_get(retry_cache, bake_key, rgba, glow, dropped, owners, filters)
        if cached is not None:
            return cached
    lamp_tris = np.nonzero((surf.kind == 1) & np.array([f == fm.LIGHTS for f in surf.family], bool))[0]
    total = np.zeros((h, w, 4))
    count = np.zeros((h, w))
    lit = _GlowSum(h, w, glow, owners) if glow is not None else None
    report = {}
    samples = [(section, sub, m, _lens_samples(section, sub, m, w, h)) for section, sub, m in surf.lens_subs]
    scramble_samples = list(samples)
    if skip_ids:
        for section in sections:
            for sub in section.subsections:
                if sub.lod == lod and id(sub) in skip_ids and is_glass_technique(sub.material):
                    m = _resolve(section, sub, atlases)
                    if m.family == fm.LIGHTS and m.kind == "textured":
                        scramble_samples.append((section, sub, m, _lens_samples(section, sub, m, w, h)))
    scrambled = _scrambled(scramble_samples, h, w)
    tints = []  # (behind triangles, lens_filter) of the swatch lenses left out
    for section, sub, _m, got in samples:
        if got is None:
            continue
        ix, iy, pos, nrm, _, size = got
        free = ~used[iy, ix] & ~scrambled[iy, ix]
        key = f"{section.name}/{sub.material}"
        entry = report.setdefault(key, {"texels": 0, "behind": 0, "shared": 0})
        entry["shared"] += int(used[iy, ix].sum())
        mixed = scrambled[iy, ix] & ~used[iy, ix]
        if mixed.any():
            entry["scrambled"] = entry.get("scrambled", 0) + int(mixed.sum())
        floor, cap = opacity_rule(sub.material, settings)
        # A swatch lens (most of its texels scrambled: each stands for lens points far apart, so
        # no one ray says what is behind it) is one flat filter over the whole lamp, as Forza
        # draws it over the lamp's graphics. Its filter (lens_filter) goes onto the Lights
        # surfaces behind it and the lens is left out (the BMW X5 M's tails, issue #145).
        swatch = dropped is not None and is_lens_technique(sub.material) and scrambled[iy, ix].mean() > SWATCH_SHARE
        # A front lens's glow covers its shared texels too (the AST DB5 Vantage's lens shares
        # 95% of its texels with its reflector's coarser LODs): the same lamp. Not its
        # scrambled ones: they hold no one lamp. The lamp glass is a lamp itself (lamp_glow).
        front = glow is not None and pos[:, 2].mean() < GLOW_FRONT_Z and not sub.material.lower().startswith(LAMP_GLASS)
        keep = np.ones(len(ix), bool) if swatch else (~scrambled[iy, ix] if front else free)
        ix, iy, pos, nrm, free, size = ix[keep], iy[keep], pos[keep], nrm[keep], free[keep], size[keep]
        if not len(ix):
            continue
        lens_rgba = src[iy, ix]
        lens_a = np.minimum(np.maximum(lens_rgba[:, 3] / 255.0, floor), cap)
        # One ray per lens texel (per block of `fine` x `fine` on the largest lenses,
        # FINE_RAYS_PER_LENS), each reading what it meets filtered over the texel's (block's) size
        # on the car (_Surfaces.sample): what lies behind a lens is often finer than the lens's
        # texels (a dimpled bowl's 0.9 mm texels behind the Holden Commodore's 2.75 mm red lens
        # texels), and one point sample per block of RAY_STEP x RAY_STEP texels turned it into
        # mottle (#403). The head lamp glow's shape (lens_glow) is a smooth field: it keeps one
        # ray per such block (`shape`). A swatch lens's texels stand for points far apart: one
        # ray per lens point, RAYS_PER_LENS at most.
        footprint = None
        if swatch:
            first = np.arange(0, len(ix), max(1, math.ceil(len(ix) / RAYS_PER_LENS)))
            inverse = np.zeros(len(ix), int)
        else:
            fine = max(1, math.ceil(math.sqrt(len(ix) / FINE_RAYS_PER_LENS)))
            _, first, inverse = np.unique((iy // fine) * w + ix // fine, return_index=True, return_inverse=True)
            step = max(RAY_STEP, math.ceil(math.sqrt(len(ix) / RAYS_PER_LENS)))
            _, shape_first, shape_inverse = np.unique(
                (iy // step) * w + ix // step, return_index=True, return_inverse=True
            )
        # Rays in compact spatial chunks, so each chunk tests few triangles.
        cell = np.floor(pos[first] / RAY_CELL).astype(np.int64)
        order = np.lexsort((cell[:, 2], cell[:, 1], cell[:, 0]))
        first = first[order]
        inverse = np.argsort(order)[inverse]
        if not swatch:
            footprint = size[first] * fine
            shape = inverse[shape_first]  # the ray of each block's first sample
        dirs = -nrm[first]
        origins = pos[first] + nrm[first] * 0.001
        behind = np.zeros((len(first), 4))
        met = np.zeros(len(first), bool)
        depth = np.full(len(first), RAY_DEPTH)
        mask = np.zeros(len(first))
        lamp = np.zeros(len(first), bool)
        solid = np.full(len(first), -1)
        for c0 in range(0, len(first), RAY_CHUNK):
            c1 = min(len(first), c0 + RAY_CHUNK)
            ends = origins[c0:c1] + dirs[c0:c1] * RAY_DEPTH
            lo = np.minimum(origins[c0:c1].min(0), ends.min(0))
            hi = np.maximum(origins[c0:c1].max(0), ends.max(0))
            behind[c0:c1], met[c0:c1], depth[c0:c1], mask[c0:c1], lamp[c0:c1], solid[c0:c1] = _behind(
                surf, origins[c0:c1], dirs[c0:c1], surf.near(lo, hi), None if footprint is None else footprint[c0:c1]
            )
        axis = _axis_fallback(
            surf,
            origins,
            dirs,
            (behind, met, depth, mask, lamp, solid),
            front=pos[:, 2].mean() < GLOW_FRONT_Z,
            footprint=footprint,
        )
        if axis:
            entry["axis"] = entry.get("axis", 0) + axis
            entry["front"] = bool(pos[:, 2].mean() < GLOW_FRONT_Z)
        lens = is_lens_technique(sub.material)
        if swatch:
            on_lamp = solid[np.isin(solid, lamp_tris)]
            # A clear one over a lamp goes whatever else lies behind it: kept, it was an opaque
            # grey plate over the lamp, which glowed white by day (the Hennessey Venom GT's lexan
            # head lamp covers over the projectors and their housing, #250).
            clear = lights.texel_class(tuple(lens_rgba.mean(0))) == "white"
            if len(on_lamp) >= SWATCH_TINT * len(first) or (clear and len(on_lamp)):
                tints.append((np.unique(on_lamp), np.sqrt(lens_filter(sub.material, lens_rgba.mean(0), settings))))
                dropped.add((section.name, sub.material))
                entry["dropped"] = True
            continue
        hit_any = met[inverse]
        baked = lens_a[:, None] * lens_rgba + (1 - lens_a[:, None]) * behind[inverse]
        through = None
        if lens:
            # What lies behind (lamp, reflector, trim, paint) through the lens's filter, and the
            # glow of the lamp behind times the filter in the channel the result shows brightest
            # (a red lamp under a red lens: its red); the lens's own colour and alpha don't count.
            f = lens_filter(sub.material, lens_rgba, settings)
            if filters is not None:
                filters[iy, ix] = f[:, :3]
            baked[:, :3] = behind[inverse][:, :3] * np.sqrt(f)
            through = f[np.arange(len(f)), np.argmax(baked[:, :3], 1)]
            baked[:, 3] = mask[inverse] * _weight(behind[inverse]) / _weight(baked) * through
        elif emits(sub.material):
            # The glow stays the lens's: the alpha is set so the converter's lamp score
            # (dsf_materials.lamp_score: alpha x (0.6 + 0.4 x brightest channel)) is the lens
            # texel's own. Blending in the reflector's glow mask too gave the Subaru WRX STI's
            # flat red tail lens (85% opaque) blotches of 7 to 32 when lit: the car's red
            # curve stretches small differences over vanilla's whole range.
            baked[:, 3] = lens_rgba[:, 3] * _weight(lens_rgba) / _weight(baked)
        elif sub.material.lower() == NO_GLOW_GLASS:
            # Lamp glass without a glow: only what its opacity lets through of the lamp behind.
            baked[:, 3] = mask[inverse] * _weight(behind[inverse]) / _weight(baked) * (1 - lens_a)
        else:
            # A cover has no glow of its own: Forza blends it over the lamp at its opacity in its
            # square light space (SRCALPHA, INVSRCALPHA on sqrt output; research/forza-lenses-re.md
            # section 7), so (1 - opacity)^2 of the lamp's glow passes (a median 4% over the roster).
            baked[:, 3] = mask[inverse] * _weight(behind[inverse]) / _weight(baked) * (1 - lens_a) ** 2
        entry["texels"] += int(free.sum())
        entry["behind"] += int(hit_any[free].sum())
        # Rays that met nothing keep the lens texel: a lens with nothing behind it in
        # reach (a lamp outside the body's shell, a side marker) is drawn as Forza's texel,
        # unlit (a lens has no glow of its own).
        keep = ~hit_any
        baked[keep] = lens_rgba[keep]
        if lens:
            baked[keep, 3] = 0
        np.add.at(total, (iy[free], ix[free]), baked[free])
        np.add.at(count, (iy[free], ix[free]), 1)
        if front:
            # Clear texels (dsf_materials.lamp_hue white).
            r, g, b = lens_rgba[:, 0], lens_rgba[:, 1], lens_rgba[:, 2]
            red = (r > 1.6 * g) & (r > 1.6 * b)
            amber = (r > 1.2 * b + 20) & (g > 0.35 * r) & (g > 1.2 * b)
            # A selective-yellow lens covers a head lamp (lights.yellow_lens: the Panoz
            # Esperante GTLM's lexan) and glows with it like a clear one.
            if lights.yellow_lens(tuple(lens_rgba.mean(0))):
                amber[:] = False
            sel = ~red & ~amber
            if through is not None:  # a lens: the lamp's glow through its filter
                passed = through[sel]
            elif emits(sub.material):  # lamp glass: its own mask where it glows, the lamp behind through it
                passed = lens_a[sel] * lens_rgba[sel, 3] / 255 + (1 - lens_a[sel]) ** 2
            else:  # a cover: (1 - opacity)^2 of the lamp behind
                passed = (1 - lens_a[sel]) ** 2
            raw = lens_glow(
                np.ones(int(sel.sum())), shape_inverse[sel], origins[shape], depth[shape], mask[shape], lamp[shape]
            )
            if raw is not None:
                lit.add(iy[sel], ix[sel], raw, pos[sel], (section, sub), passed)
    glowing = lit.done if lit is not None else np.zeros((h, w), bool)
    if lit is not None:
        lit.write(glow, glowing)
    done = count > 0
    if not done.any() and not tints:
        _bake_cache_put(retry_cache, bake_key, rgba, glow, dropped, owners, filters, report)
        return report
    out = src.copy()
    out[done] = total[done] / count[done, None]
    # Spread baked texels into unused neighbours, so the atlas's box filter at the
    # region edges reads baked colour (and glow) rather than the bare lens.
    grown = done.copy()
    for _ in range(DILATE):
        acc = np.zeros((h, w, 4))
        n = np.zeros((h, w))
        g_acc, g_n = np.zeros((h, w, glow.shape[2] if glow is not None else 5)), np.zeros((h, w))
        for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            shifted = np.roll(np.roll(grown, dy, 0), dx, 1)
            vals = np.roll(np.roll(out, dy, 0), dx, 1)
            take = shifted & ~grown & ~used & ~scrambled
            acc[take] += vals[take]
            n[take] += 1
            if glow is not None:
                near = take & np.roll(np.roll(glowing, dy, 0), dx, 1)
                g_acc[near] = np.roll(np.roll(glow, dy, 0), dx, 1)[near]  # a neighbour's (one lamp)
                g_n[near] = 1
        new = n > 0
        out[new] = acc[new] / n[new, None]
        if glow is not None:
            near = g_n > 0
            glow[near] = g_acc[near]
            glowing |= near
        grown |= new
    tinted = np.zeros((h, w), bool)
    for tris, tint in tints:
        report.setdefault("tinted", {"texels": 0, "behind": 0, "shared": 0})["texels"] += _tint_behind(
            surf, tris, tint, out, w, h, tinted
        )
    rgba[:] = np.clip(np.rint(out), 0, 255).astype(np.uint8).tobytes()
    for v in report.values():
        v["behind"] = round(v["behind"] / v["texels"], 3) if v["texels"] else 0.0
    _bake_cache_put(retry_cache, bake_key, rgba, glow, dropped, owners, filters, report)
    return report
