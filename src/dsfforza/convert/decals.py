"""Exterior paint-through pictures and alpha-tested markings. See forza-decal-re.md §6."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert import decal_shaders as fx
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import lamp_shaders as ls
from dsfforza.convert import trims
from dsfforza.formats import carbin, dds, xds
from dsfforza.formats.chnk import child, leaf_bytes

BODY = frozenset({"body", "body_2", "body_3"})
TRIMS = frozenset({"weatherstrip", "race_kit_red", "cage", "engine", "dullplastic"})
CUTOUT = frozenset({"badge", "badge2", "emblem", "stripe_badge", "brake_badge", "defrost_lines"})
WHEEL = frozenset({"wheel_emblem", "wheel_emblem_v2"})
EXTERIOR = BODY | TRIMS | CUTOUT
PREFIX = "FORZA_Decal_"


@dataclass(frozen=True)
class Spec:
    clip: float
    mode: tuple[float, float, float, float]  # ink, paint, paint blend, live finish
    gloss: tuple[float, float, float, float]  # specular, exponent, F0, FresnelScalar
    tint: tuple[float, float, float, float]  # wheel TintColor, emblem CubeScale


def spec(tech: str, settings: dict) -> Spec:
    """Factor the albedo into independent ink and live-paint coefficients (§3.3).

    Emblem multiplies *both* terms by PaintScale after the blend. Unlike
    emblem, the plain badge never reads the palette.
    """
    from dsfforza.convert.dsf_materials import GLOSS_SPECULAR_SCALE

    p = settings.get(tech, {})
    paint = p.get("PaintScale", 1.0)
    ink = p.get("PristinePaintScale", 1.0) if tech in TRIMS or tech == "defrost_lines" else 1.0
    if tech in {"badge", "brake_badge"}:
        ink = p.get("PaintScale", 0.5 if tech == "badge" else 1.0)
    elif tech == "emblem":
        ink = p.get("PaintScale", 0.13)
        paint = ink * ink
    elif tech == "dullplastic":
        ink = 1.0
    finish = tech in BODY or tech == "stripe_badge"
    blend = finish or tech in TRIMS or tech in {"badge2", "emblem"}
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


def source_uv(section, sub):
    """Race atlas coordinates use UV0, with the submesh transform applied exactly once."""
    uv = carbin.pool_arrays(section.vertices_for(sub))[2][carbin.sub_tri_array(sub)]
    xo, xs, yo, ys = sub.uv_transform[:4]
    return uv * (xs, ys) + (xo, yo)


def paint_mask(uv, summed):
    """Conservative bilinear support. Only boxes proven entirely alpha zero
    can use the shared DSF paint block. Never threshold fractional paint."""
    h, w = np.subtract(summed.shape, 1)
    lo = np.floor(uv.min(1) * (w, h) - 0.5).astype(np.int64)
    hi = np.floor(uv.max(1) * (w, h) - 0.5).astype(np.int64) + 2
    x, y = np.clip(lo, 0, (w, h)).T
    X, Y = np.clip(hi, 0, (w, h)).T
    return ((summed[Y, X] - summed[y, X] - summed[Y, x] + summed[y, x]) > 0) | (lo < 0).any(1) | (hi > (w, h)).any(1)


@dataclass
class Route:
    name: str
    uv: np.ndarray
    selected: np.ndarray
    origin: tuple | None = None
    lod: int = 0
    regions: np.ndarray | None = None


@dataclass
class Plan:
    routes: dict[int, Route] = field(default_factory=dict)
    textures: dict[str, bytes] = field(default_factory=dict)
    materials: dict[str, tuple[str, Spec | trims.Surface]] = field(default_factory=dict)

    def for_lods(self, lods):
        """Select trim MACOs per entry. All passes share the same MACO, and
        full includes the shadow LOD and every detachable panel. Retain the
        global ordinal for UID assignment, including across .coarse aliases.
        Wheel LOD selection is independent of body LODs, so leave the old
        decal and wheel routes alone.
        """
        active = {r.name for r in self.routes.values() if r.lod in lods}
        materials = [
            (i, name, family, spec)
            for i, (name, (family, spec)) in enumerate(self.materials.items())
            if name in active or not isinstance(spec, trims.Surface)
        ]
        names = {name for _, name, _, _ in materials}
        return {k: r for k, r in self.routes.items() if r.name in names}, materials

    def report(self):
        counts = dict.fromkeys(self.materials, 0)
        for r in self.routes.values():
            counts[r.name] += int(r.selected.sum())
        return {"triangles": counts, "bytes": {k: len(v) for k, v in self.textures.items()}}


def _layout(uv, w, h):
    """Pack at 1:1 with block-aligned real borders. Use the original atlas
    for wrapping UVs or when packing cannot reduce storage."""
    from dsfforza.convert import dsf_materials as dm

    if (uv < 0).any() or (uv > 1).any():
        return None
    rects, owners = dm.find_regions(uv, (w, h))
    boxes = np.asarray(rects)
    origin = boxes[:, :2] // 4 * 4 - 4
    sizes = (boxes[:, 2:] + 3) // 4 * 4 + 4 - origin
    dims = [
        (x, y)
        for x in (1 << n for n in range(2, w.bit_length()))
        for y in (1 << n for n in range(2, h.bit_length()))
        if x * y < w * h
    ]
    area = int((sizes[:, 0] * sizes[:, 1]).sum())
    for width, height in sorted(dims, key=lambda t: (t[0] * t[1], max(t))):
        if width * height < area or (sizes > (width, height)).any():
            continue
        pos = dm.skyline_pack(sizes.tolist(), width, height)
        if pos is not None:
            offsets = (np.asarray(pos) - origin)[owners]
            mapped = (uv * (w, h) + offsets[:, None, :]) / (width, height)
            return width, height, mapped, list(zip(origin, sizes, pos))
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


def pack(path, image, routes, *, repeat=False, layout=None, opaque=False):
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
        np.concatenate([r.uv[r.selected] for r in routes])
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
        width, height, mapped, rects = layout
        start = 0
        for r in routes:
            end = start + int(r.selected.sum())
            if r.name.split(".")[0] in trims.RGB:
                # XY-cut may give two triangles sharing one vertex different
                # translations. Include the translation in the vertex key.
                offsets = mapped[start:end, 0] * (width, height) - uv[start:end, 0] * (w, h)
                r.regions = np.rint(offsets).astype(np.int32)
            r.uv[r.selected] = mapped[start:end]
            start = end
    rgba = np.zeros((height, width, 4), np.uint8)
    blocks, sw, sh, fmt = _untiled(path)
    src = np.frombuffer(blocks, np.uint8).reshape(h // 4, w // 4, 16) if fmt == b"DXT5" and (sw, sh) == (w, h) else None
    for (x, y), (dx, dy), (u, v) in rects:
        rgba[v : v + dy, u : u + dx] = image[np.arange(y, y + dy)[:, None] % h, np.arange(x, x + dx) % w]
    rgba[:, :, :3] = ls.PWL_TO_SRGB_LUT[rgba[:, :, :3]]
    # BC1 shared sheets (bumper frame and undercarriage) have no alpha input.
    fourcc = b"DXT1" if opaque or (repeat and fmt == b"DXT1") else b"DXT5"
    data = bytearray(dds.dds_file(rgba.tobytes(), width, height, fourcc=fourcc))
    # DDS dwCaps 0x8000 selects the sRGB read, as on DSF's shared paint.
    struct.pack_into("<I", data, 108, struct.unpack_from("<I", data, 108)[0] | 0x8000)
    if src is not None and not opaque:
        dst = np.frombuffer(data, np.uint8, width * height, 128).reshape(height // 4, width // 4, 16)
        for (x, y), (dx, dy), (u, v) in rects:
            dst[v // 4 : (v + dy) // 4, u // 4 : (u + dx) // 4, :8] = src[
                np.arange(y // 4, (y + dy) // 4)[:, None] % (h // 4), np.arange(x // 4, (x + dx) // 4) % (w // 4), :8
            ]
    out_bytes = bytes(data)
    if cache_key is not None:
        _REPEAT_PACK_CACHE[cache_key] = out_bytes
        while len(_REPEAT_PACK_CACHE) > _REPEAT_PACK_KEEP:
            del _REPEAT_PACK_CACHE[next(iter(_REPEAT_PACK_CACHE))]
    return out_bytes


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


def _share_detail(near, far, detail, w, h):
    """Reuse the nearest chart at later LODs whenever its area suffices.

    A wrapping or oversized triangle cannot be translated into the cropped
    map. Keep the entire subsection containing it on the coarse material,
    without penalizing other panels in the same LOD.
    """
    area = detail[0] * detail[1]
    remaining = []
    for lod in sorted({r.lod for r in far}):
        candidates = []
        for r in far:
            if r.lod != lod:
                continue
            extent = np.ptp(r.uv, axis=1) * (w, h)
            if r.uv.min() < 0 or r.uv.max() > 1 or (extent.prod(axis=1) > area).any():
                remaining.append(r)
            else:
                candidates.append(r)
        if candidates:
            layout = _layout(np.concatenate([r.uv for r in near + candidates]), w, h)
            if layout and layout[0] * layout[1] <= area:
                near.extend(candidates)
                detail = layout
            else:
                remaining.extend(candidates)
    return detail, remaining


def _trim_maps(group, w, h):
    """Keep lower LOD outliers from expanding the nearest LOD's source footprint."""
    layout = _layout(np.concatenate([r.uv for r in group]), w, h)
    first = min(r.lod for r in group)
    near = [r for r in group if r.lod == first]
    if len(near) != len(group):
        detail = _layout(np.concatenate([r.uv for r in near]), w, h)
        if detail and (not layout or detail[0] * detail[1] < layout[0] * layout[1]):
            far = [r for r in group if r.lod != first]
            detail, far = _share_detail(near, far, detail, w, h)
            yield "", near, detail
            if far:
                yield ".coarse", far, _layout(np.concatenate([r.uv for r in far]), w, h)
            return
    yield "", group, layout


def _pack_body(result, folder, image, routes):
    """Pack the race RGB charts separately from the livery and cabin (#315).

    Frame can share the original sheet if it wraps or cannot be
    reduced. Each cropped map is a texel translation with real neighbours
    around every rectangle. Only frame needs the source alpha.
    """
    path = fm.texture_path(folder, fm.NODAMAGE)
    h, w = image.shape[:2]
    shared = []
    groups = {}
    for r in routes:
        if r.name in trims.RGB:
            groups.setdefault(r.name, []).append(r)
        else:
            shared.append(r)
    for name, group in groups.items():
        for suffix, parts, layout in _trim_maps(group, w, h):
            key = name + suffix
            for r in parts:
                r.name = key
            family = "trim_" + key
            if layout is None and name == "frame":
                shared.extend(parts)
                family = fm.NODAMAGE
            else:
                result.textures[family] = pack(path, image, parts, layout=layout, opaque=name != "frame")
            result.materials[key] = (family, result.materials[name][1])
    if shared:
        result.textures[fm.NODAMAGE] = pack(path, image, shared)


def _pack_family(result, folder, family, groups, image, routes):
    if not routes:
        return
    if family == fm.NODAMAGE:
        _pack_body(result, folder, image, routes)
    elif family == "solid":
        result.textures[family] = dds.dds_file(bytes([255]) * 64, 4, 4)
    else:
        path = folder.parent / trims.FOLDER / family if family in groups else fm.texture_path(folder, family)
        result.textures[family] = pack(path, image, routes, repeat=family in groups)


def plan(folder, sections, lods, wheels, *, encode=True):
    result = Plan()
    atlases = fm.AtlasCache(folder, read_only=True)
    body_settings = fm.shader_settings(folder)
    native = trims.settings(folder)
    root = folder.parent / trims.FOLDER
    groups = {}
    for tech in native.keys() - trims.RGB:
        groups.setdefault(trims.SHARED.get(tech, "solid"), set()).add(tech)
    body_techs = (EXTERIOR - {"badge2"}) | (trims.RGB & native.keys())
    for family, parts, levels, techniques, settings in (
        (fm.NODAMAGE, sections, lods, body_techs, body_settings),
        *((family, sections, lods, groups[family], body_settings) for family in sorted(groups)),
        (fm.BADGE2, sections, lods, {"badge2"}, body_settings),
        (fm.WHEEL, *wheels, WHEEL, fm.wheel_shader_settings(folder)),
    ):
        routes = []
        summed = image = None
        for section in parts:
            for sub in section.subsections:
                tech = sub.material.lower()
                if sub.lod not in levels or tech not in techniques or not _eligible(section, sub, tech, native):
                    continue
                if image is None and family != "solid":
                    try:
                        w, h, raw = fm._decoded(root / family) if family in groups else atlases.get(family)
                    except FileNotFoundError:
                        continue
                    image = np.frombuffer(raw, np.uint8).reshape(h, w, 4)
                uv = source_uv(section, sub)
                if not np.isfinite(uv).all():
                    continue
                # A transparent texel still multiplies live paint by PaintScale.
                # Shared DSF paint can replace it only for the identity scale.
                if tech in BODY and settings.get(tech, {}).get("PaintScale", 1.0) == 1:
                    if summed is None:
                        summed = (
                            np.pad(image[:, :, 3] > 0, ((1, 0), (1, 0)))
                            .cumsum(0, dtype=np.int32)
                            .cumsum(1, dtype=np.int32)
                        )
                    chosen = paint_mask(uv, summed)
                    if not chosen.any():
                        continue
                else:
                    chosen = np.ones(len(uv), bool)
                s = trims.surface(tech, native[tech]) if tech in native else spec(tech, settings)
                r = Route(tech, uv, chosen, lod=sub.lod)
                if family in groups:
                    r.origin = trims.transform(uv, family, s.scale)
                routes.append(r)
                result.routes[id(sub)] = r
                result.materials[tech] = (family, s)
        if encode:
            _pack_family(result, folder, family, groups, image, routes)
    if encode and trims.CARBON & result.materials.keys():
        result.textures[trims.NORMAL] = trims.normal_map(root / trims.NORMAL)
    return result


def _maco(stream, template, uid, name, tex, s, lod1, normal=None):
    program = fx.EXTERIOR if lod1 else fx.FULL
    texture = ls.marp_tex("g_texDiffuseMap", tex)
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
            ls.marp_tex("g_texWeaveMap", normal if name in trims.CARBON else tex),
        ]
    else:
        material = [
            ls.marp_vec4("g_v4DecalMode", s.mode),
            ls.marp_vec4("g_v4DecalGloss", s.gloss),
            ls.marp_vec4("g_v4DecalTint", s.tint),
        ]
    params = [
        texture,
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
    maco = ls.build_optics_maco(
        stream, template, uid, PREFIX + name, (fx.UIDS | fx.TRIM_UIDS)[program], params, opaque=True
    )
    if s.clip < 0:
        return maco  # solid panel, keep vanilla depth programs
    depth_clip = ls.marp_float("g_fAlphaClip", s.clip)
    sample = next(p for m in maco.children if m.tag == "MARC" for p in m.children if p.tag == "MARP")
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        header = child(marc, "MARH")
        mh = list(struct.unpack_from("<10I", leaf_bytes(stream, header)))
        if mh[0] in (fx.DAMAGED_DEPTH, fx.CLEAN_DEPTH):
            values = [
                texture,
                depth_clip,
                ls.marp_float("g_fDamageEnabled", float(mh[0] == fx.DAMAGED_DEPTH)),
                ls.marp_sortmode(0),
            ]
            mh[4:6] = struct.unpack("<II", fx.UIDS[fx.DEPTH])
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
            maco = _maco(
                stream,
                binding._lights_template or bindings[0]._lights_template,
                key,
                name,
                tex_uids[family],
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


def _restore_mips(textures, stacks, overflow):
    candidates = {name for name, stack in stacks.items() if stack}
    while candidates:
        name = min(candidates, key=lambda n: (len(stacks[n][-1]), n))
        tex = textures[name]
        previous, tex.payload = tex.payload, stacks[name][-1]
        if overflow():
            tex.payload = previous
            candidates.remove(name)
        else:
            stacks[name].pop()
            if not stacks[name]:
                candidates.remove(name)
