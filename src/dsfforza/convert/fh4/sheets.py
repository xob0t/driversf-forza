"""Load source textures and plan and assemble the shared atlas."""

from __future__ import annotations

import io
import math
import struct
from collections import defaultdict
from dataclasses import dataclass, replace

import numpy as np
from PIL import Image

from dsfforza.convert import (
    fh4_badge_bake,
    fh4_calipers,
    fh4_emblems,
    fh4_emboss,
    fh4_ext_badges,
    fh4_forzavista,
    fh4_lamps,
    paint,
)
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4_dials import (
    DialAlphaSheet,
    PrivateGauge,
    _mark_triangle,
    _padded_bounds,
    black_mask,
    decode_face_alpha_image,
    footprint_cutout,
    joint_gauge_window,
)
from dsfforza.formats import dds

from .materials import (
    _KNOCKOUT_FORBIDDEN_KEYS,
    ALPHA_KNOCKOUT_COV_MAP,
    ALPHA_KNOCKOUT_COV_TILING,
    ALPHA_KNOCKOUT_OP_MAP,
    ALPHA_KNOCKOUT_OP_MAP_ENABLED,
    ALPHA_KNOCKOUT_OP_TILING,
    ALPHA_KNOCKOUT_SHADERS,
    ALPHA_KNOCKOUT_UPDATED,
    ART,
    BANNER_BASE,
    BANNER_DIFFUSE,
    BANNER_FORCE_COVERAGE,
    BANNER_MASK,
    BANNER_OPACITY,
    BANNER_USE_MASK,
    CHECK_LENS,
    DIFFUSE,
    DIFFUSE_GLASS_SHADERS,
    DIFFUSE_GLASS_TINT,
    EMIT_RGB_MAP,
    GLASS_TINT,
    ILLUMINATING_GLASS,
    LBK_SCALES,
    LENS_CELL,
    LENS_MASK,
    LENS_MASK_ENABLED,
    LENS_MIN,
    LENS_STRIP_X,
    LENS_TILING,
    LIT_GLASS_SHADERS,
    MASK_TINT_ENABLED,
    MASK_TINT_GLASS,
    MASK_TINT_MAP,
    METAL_EMISSIVE_CH2_SHADERS,
    METAL_EMISSIVE_SHADERS,
    OPACITY,
    PATTERN_GLASS_SHADERS,
    PATTERN_MASK,
    PATTERN_TINT,
    PATTERN_TINT_2,
    RIDGED_TINT,
    ROTOR_SHADERS,
    RTNT_SW,
    SIMPLE_EMIT_SHADERS,
    SIMPLE_RGB_MAP,
    SIZE,
    SRGB_MASK_FORMATS,
    UNORM_MASK_FORMATS,
    _banner_base_rgb,
    _finite_nonbool,
    _knockout_assembly,
    _passive_lamp_assembly,
    _pre_lens_role,
    _sample_wrap,
    _slot_role,
    _valid_lens_opacity,
    art_opacity_state,
    atlas_uv,
    backing_pbr,
    backing_technique,
    blended_banner,
    cabin_pure_metal_chrome,
    constant_transmission,
    emission_mode,
    gauge_art,
    inset_lens_uv,
    lamp_cover,
    lens_filter,
    lens_key,
    lens_tint,
    masked_lens,
    part_type,
    pattern_mask_active,
    role,
    rotor_swatch,
    section_name,
    srgb_tint_rgb,
    swatch,
    unit_chromaticity,
    valid_knockout_opacity,
    valid_lens_min,
    valid_lens_tiling,
    valid_lens_tint,
    valid_tiling_vec,
    zero_emission_cover,
    zero_emission_lens,
)
from .selection import heater_mask, interior_label_binding, selected_meshes, shift_pattern_path


def _load_texture(ns, path, cache=None):
    key = path.casefold()
    if cache is not None and key in cache:
        return cache[key]
    try:
        texture = ns["Texture"].from_path(path)
    except KeyError:
        texture = None
    if cache is not None:
        cache[key] = texture
    return texture


def _surface_cells(paths, count):
    # The gap below leather_embossed ends at the swatch strip. Other cells
    # are available only after gauge, named artwork and shift-pattern planning.
    cells = [(768, 1664, 512, 128)]
    cells.extend(rect[1:] for name, rect in ART.items() if name != "gayge_001" and name not in paths)
    while len(cells) < count:
        cell = max(cells, key=lambda c: c[2] * c[3])
        cells.remove(cell)
        x, y, w, h = cell
        if w >= h:
            cells.extend(((x, y, w // 2, h), (x + w // 2, y, w // 2, h)))
        else:
            cells.extend(((x, y, w, h // 2), (x, y + h // 2, w, h // 2)))
    return cells


def _padded_bounds_ch(model, mesh, source_size, channel: int = 0):
    """Bound TEXCOORD<channel> domain without clipping or rescaling."""
    if channel == 0:
        return _padded_bounds(model, mesh, source_size)
    from dsfforza.convert.fh4_dials import _aligned_bounds

    uv = model.vertex_layouts[mesh.vertex_layout_id].elements.get(f"TEXCOORD{channel}")
    transforms = getattr(mesh, "uv_transforms", None)
    if getattr(uv, "format", None) != 35 or not transforms or len(transforms) <= channel or transforms[channel] is None:
        return None
    transform = np.asarray(transforms[channel], dtype=float)
    if transform.shape != (2, 2) or not np.isfinite(transform).all():
        return None
    offset, scale = transform.T
    ends = np.array([offset, offset + scale]) * source_size
    return _aligned_bounds(ends.min(0), ends.max(0))


def _joint_window_ch(draws, source_size, channel: int = 0):
    if channel == 0:
        return joint_gauge_window(draws, source_size, (math.inf, math.inf))
    from dsfforza.convert.fh4_dials import GaugeWindow

    if not draws:
        return None
    bounds = [_padded_bounds_ch(model, mesh, source_size, channel) for model, mesh in draws]
    if any(b is None for b in bounds):
        return None
    lo = np.minimum.reduce([b[0] for b in bounds])
    hi = np.maximum.reduce([b[1] for b in bounds])
    return GaugeWindow(source_size, tuple(lo.tolist()), tuple((hi - lo).tolist()))


def _surface_window(draws, size, tiling, capacity, *, channel: int = 0):
    # The VS expands UNORM16, then the PS scales the unflipped coordinates.
    # Keep the full repeat domain and padding. Reduce resolution only along
    # axes which overflow the available sheet cell.
    from dsfforza.convert.dsf_materials import ALIGN, PAD

    if np.shape(tiling) != (2,) or not np.isfinite(tiling).all():
        return None
    # _padded_bounds adds 1 + PAD on both sides, up to ALIGN-1 for
    # the packed right edge and up to ALIGN-1 per aligned end.
    border = 2 * (1 + PAD) + 3 * (ALIGN - 1)
    scale = np.asarray(size)
    while True:
        effective = tuple(scale * tiling)
        window = _joint_window_ch(draws, effective, channel)
        if window is None:
            return None
        if window.fits(capacity):
            return window, tuple(scale)
        reduced = np.maximum(1, np.floor(scale * (np.asarray(capacity) - border) / window.size).astype(int))
        reduced = np.where(np.asarray(window.size) > capacity, reduced, scale)
        if np.array_equal(reduced, scale):
            return None
        scale = reduced


def _inset_cell(cell: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """Inset a sheet cell by one ALIGN (4 px) transparent moat on all four sides."""
    from dsfforza.convert.dsf_materials import ALIGN

    x, y, w, h = cell
    iw, ih = w - 2 * ALIGN, h - 2 * ALIGN
    return (x + ALIGN, y + ALIGN, iw, ih) if iw > 0 and ih > 0 else None


def _uv_window(draws, size, tiling, capacity, *, channel: int = 0):
    """Fallback periodic GaugeWindow from decoded TEXCOORD<channel> when uv_transforms is absent."""
    from dsfforza.convert.dsf_materials import ALIGN, PAD
    from dsfforza.convert.fh4_dials import GaugeWindow, _aligned_bounds

    from .mesh import decode

    if np.shape(tiling) != (2,) or not np.isfinite(tiling).all():
        return None
    uvs = []
    for model, mesh in draws:
        xyz, _, start, indices = decode(model, mesh)
        if not len(indices):
            continue
        model_uvs = getattr(model, "uvs", None)
        chan_uvs = model_uvs[channel] if (model_uvs and len(model_uvs) > channel) else None
        if chan_uvs is None or start < 0 or start + len(xyz) > len(chan_uvs):
            return None
        uv = np.asarray(chan_uvs[start : start + len(xyz)], dtype=float)[indices]
        if not len(uv) or not np.isfinite(uv).all():
            return None
        uvs.append(uv * (1.0, -1.0) + (0.0, 1.0))
    if not uvs:
        return None
    pts = np.vstack(uvs)
    lo_uv, hi_uv = pts.min(axis=0), pts.max(axis=0)
    border = 2 * (1 + PAD) + 3 * (ALIGN - 1)
    scale = np.asarray(size)
    while True:
        effective = tuple(scale * tiling)
        bounds = _aligned_bounds(lo_uv * effective, hi_uv * effective)
        if bounds is None:
            return None
        lo, hi = bounds
        window = GaugeWindow(effective, tuple(lo.tolist()), tuple((hi - lo).tolist()))
        if window.fits(capacity):
            return window, tuple(scale)
        reduced = np.maximum(1, np.floor(scale * (np.asarray(capacity) - border) / window.size).astype(int))
        reduced = np.where(np.asarray(window.size) > capacity, reduced, scale)
        if np.array_equal(reduced, scale):
            return None
        scale = reduced


def _surface_fit(cells, draws, size, tiling):
    options = []
    for cell in cells:
        if fit := _surface_window(draws, size, tiling, cell[2:]):
            window, scale = fit
            options.append((math.prod(scale), -math.prod(cell[2:]), cell, window, scale))
    return max(options)[2:] if options else None


def gauge_face(ns, path, size, *, draws=None, cache=None, engine_start=False):
    """Printed diffuse or engine-running artwork (research/fh4-dials.md)."""
    from dsfforza.convert.fh4_dials import decode_face

    texture = _load_texture(ns, path, cache)
    if texture is None:
        return None
    return decode_face(texture.buffer, size, draws=draws, engine_start=engine_start)


def signed_mask(data):
    return Image.fromarray(np.rint(np.clip(fh4_badge_bake.signed_red(data), 0, 1) * 255).astype(np.uint8))


def _collect_badges(exterior, cabin, emboss, kind, part, model, mesh, mat, lods, driver):
    if lods and exterior is not None and fh4_ext_badges.is_exterior_badge(kind, part, mat):
        exterior.append(fh4_ext_badges.BadgeDraw(kind, part, model, mesh, mat))
    if not driver or getattr(mat, "primary_paint", False):
        return
    if getattr(mat.params, "shader_name", None) in fh4_badge_bake.SHADERS and section_name(kind, part) in (
        "interior",
        "steering_wheel",
    ):
        cabin.append((model, mesh, mat))
    elif fh4_emboss.is_candidate(mat):
        from .mesh import section_for_mesh

        if section_for_mesh(kind, part, model, mesh, {}, articulated=False) in ("interior", "steering_wheel"):
            emboss.append((model, mesh, mat))


def _badge_uv(model, mesh, tile):
    from .mesh import decode

    if hasattr(model, "vertex_layouts") and "TEXCOORD0" not in model.vertex_layouts[mesh.vertex_layout_id].elements:
        return None
    xyz, _, start, indices = decode(model, mesh)
    if not len(indices):
        return None
    uv = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)[indices].reshape(-1, 3, 2)
    uv[..., 1] = 1 - uv[..., 1]
    uv *= tile.tiling
    if not np.isfinite(uv).all():
        return None
    # One integer translation per whole triangle preserves interpolation
    # through seams on repeated stitches. Hybrid s12 coverage must clamp.
    if not (tile.clamp_alpha and tile.is_cutout):
        uv -= np.floor((uv.min(axis=1) + uv.max(axis=1)) / 2)[:, None, :]
    return uv.reshape(-1, 2)


def _decode_label_t17(data: bytes | None) -> np.ndarray | None:
    """Decode active t17 BC7_UNORM_SRGB (99) or BC7_UNORM (98) to sRGB RGB + linear A."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 148:
        return None
    if bytes(data[:4]) != b"DDS " or bytes(data[84:88]) != b"DX10":
        return None
    fmt = struct.unpack_from("<I", data, 128)[0]
    if fmt not in (98, 99):
        return None
    height, width = struct.unpack_from("<II", data, 12)
    if not width or not height or width % 4 or height % 4:
        return None
    if len(data) < 148 + (width // 4) * (height // 4) * 16:
        return None
    try:
        rgba = np.asarray(Image.open(io.BytesIO(data)).convert("RGBA"), dtype=np.uint8).copy()
    except (OSError, ValueError, NotImplementedError):
        return None
    if rgba.shape != (height, width, 4):
        return None
    if fmt == 98:
        # DXGI_FORMAT_BC7_UNORM carries linear RGB; encode for DSF's sRGB sampler
        # while keeping coverage alpha linear (research/fh4-glass.md, #1223).
        rgba[..., :3] = np.rint(255.0 * paint.encode_srgb(rgba[..., :3] / 255.0)).astype(np.uint8)
    return rgba


def _label_mean_rgb(rgba: np.ndarray, *, cutout: bool) -> tuple[int, int, int]:
    """Linear-light area mean RGB of active t17 (opaque texels only for cutouts)."""
    mask = rgba[..., 3] >= 128 if cutout else None
    rgb = rgba[mask, :3] if mask is not None and mask.any() else rgba[..., :3].reshape(-1, 3)
    mean = fh4_emblems._SRGB_TO_LINEAR[rgb].mean(axis=0)
    return tuple(round(paint.linear_to_srgb(float(c)) * 255) for c in mean)


def _group_badge_items(items, shared):
    """Build badge packing groups, merging shared label tiles without area bloat."""
    if not shared:
        groups = [fh4_ext_badges._Group(tile, {id(mesh): uv * tile.rgba.shape[1::-1]}) for mesh, tile, uv in items]
        return groups, [[idx] for idx in range(len(items))]
    groups = []
    members = []
    group_pos = {}
    buckets = defaultdict(list)
    for idx, (mesh, tile, uv) in enumerate(items):
        pixels = uv * tile.rgba.shape[1::-1]
        key = shared.get(id(mesh))
        if key is None:
            group = fh4_ext_badges._Group(tile, {id(mesh): pixels})
            group_pos[id(group)] = len(groups)
            groups.append(group)
            members.append([idx])
            continue
        bucket = buckets[key, tile.rgba.shape, tile.clamp_alpha]
        before = len(bucket)
        fh4_ext_badges._assign_group(bucket, tile, id(mesh), pixels)
        if len(bucket) > before:
            group = bucket[-1]
            group_pos[id(group)] = len(groups)
            groups.append(group)
            members.append([idx])
        else:
            target = next(g for g in bucket if id(mesh) in g.pixels)
            members[group_pos[id(target)]].append(idx)
    return groups, members


def _pack_badges(items, *, shared=None):
    # Use the same padded cells and power-of-two budget as exterior badges.
    # Some stitch triangles span many periods. Step down one DDS mip on
    # oversized cells first, then on the largest area only if still full.
    while items:
        groups, members = _group_badge_items(items, shared)
        cells = [group.bounds()[1] for group in groups]
        if packed := fh4_ext_badges._pack_minimal(cells):
            (w, h), positions = packed
            plan = fh4_ext_badges.BadgePlan(rgba=np.zeros((h, w, 4), np.uint8))
            for group, pos in zip(groups, positions, strict=True):
                group.install(plan, *pos)
            routes = {k: route.uv * (SIZE / w, SIZE / h) for k, route in plan.routes.items()}
            return (w, h, plan.rgba.tobytes()), routes
        g_idx = max(range(len(groups)), key=lambda i: (max(cells[i]) > SIZE, math.prod(cells[i])))
        idxs = members[g_idx]
        if items[idxs[0]][1].rgba.shape[:2] == (1, 1):
            for idx in reversed(idxs):
                items.pop(idx)  # Even a single texel per period cannot fit this draw.
            continue
        for idx in idxs:
            mesh, tile, uv = items[idx]
            data, w, h = dds.downsample(tile.rgba.tobytes(), *tile.rgba.shape[1::-1])
            items[idx] = mesh, replace(tile, rgba=np.frombuffer(data, np.uint8).reshape(h, w, 4)), uv
    return None, {}


def _collect_lens(kind, part, mat, model, mesh, existing, candidates, trim_filters, black_filters):
    fields = mat.params.parameters
    name = mat.name.lower().split("|")[0]
    tech = _pre_lens_role(kind, part, name, mat)
    if tech == "detail_glass_fh4":
        existing.add(lens_key(fields))
    elif tech is CHECK_LENS and zero_emission_cover(kind, part, mat):
        # Every draw promoted by this key must pass the UV checks, even
        # when its unplanned slot has a named glass or window fallback.
        key = lens_key(fields)
        candidates[key].append((model, mesh, fields[LENS_MASK].path))
        fallback = _slot_role(kind, part, name, mat)
        if fallback in ("dsf_trim_art", None):
            trim_filters.add(key)
        if (
            fallback == "dsf_trim_art"
            and getattr(fields.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is True
            and fh4_lamps.black_scalar_emission(fields)
        ):
            black_filters.add(key)


def _lens_strip(existing, fits, wrapped):
    # Even an unused source cell can move existing filters in the packed
    # DSF atlas. Only use an empty strip for periodic masks (fh4-lenses.md).
    capacity = (SIZE - LENS_STRIP_X) // LENS_CELL
    if not existing and not fits and len(wrapped) <= capacity:
        return wrapped, wrapped
    return (fits if len(existing | fits) <= capacity else set()), set()


def _emission_maps(shader, fields):
    """TXMP texture, CBMP tiling and UV channel. See fh4-emitters.md, v5."""

    def enabled(key):
        return getattr(fields.get(key), "value", False) is True

    if (
        shader in ILLUMINATING_GLASS
        or shader in LIT_GLASS_SHADERS
        or shader in ("gls_ch1glossopacityemissive", "gls_ch1glossopacityemissive_lego", "lighting_ch1normlitertint")
    ):
        yield 1156339763, 763429556, int(shader.startswith("glm_ch2"))
        if shader not in LIT_GLASS_SHADERS and enabled(3589082118):
            yield 3714532035, 2949269687, 0  # optional T8.r
    elif shader == "lighting_ch1simple_wrad":
        if enabled(SIMPLE_RGB_MAP):
            yield 2408123936, 694459652, 0
    elif shader in SIMPLE_EMIT_SHADERS:
        # Scalar branch (128760095=False) takes T5.r; RGB branch requires 3755275132=True.
        if enabled(SIMPLE_RGB_MAP) or not enabled(EMIT_RGB_MAP):
            yield 2408123936, 694459652, 0
    elif shader in fh4_lamps.LIGHTING:
        if enabled(2088924629):
            if shader.startswith("lighting_ch2"):
                yield 3692254628, 11282934, 1
            else:
                yield 2408123936, 694459652, 0
        if enabled(fh4_lamps.LIGHT_MASK_ENABLED):
            yield 70589296, 734603102, 0
    elif shader in METAL_EMISSIVE_SHADERS:
        # m_ch1 PS L748/L833-843, int_m_ch1 PS L159/L189-213: UV0 * 763429556;
        # m_ch2 PS L194/L824-832, int_m_ch2 PS L114/L188-209: UV1 * (2964886654, 3436818853).
        # Strictly gated by EMISSIVE_ENABLED (200487307).
        if enabled(fh4_lamps.EMISSIVE_ENABLED):
            ch = int(shader in METAL_EMISSIVE_CH2_SHADERS)
            yield 1156339763, (fh4_emblems.CH2_TILING if ch else 763429556), ch


def _sample_channel(image, x, y, channel="R"):
    """Bilinear periodic samples at unflipped source coordinates."""
    plane = image if image.mode == "L" else image.getchannel(channel)
    data = np.asarray(plane, dtype=np.float32) / 255
    if "gamma" in image.info or image.info.get("srgb"):
        data = np.where(data <= 0.04045, data / 12.92, ((data + 0.055) / 1.055) ** 2.4)
    u, v = x * plane.width - 0.5, y * plane.height - 0.5
    i, j = np.floor(u).astype(int), np.floor(v).astype(int)
    a, b = u - i, v - j

    def row(index):
        line = data[index % plane.height, i % plane.width]
        return line + a * (data[index % plane.height, (i + 1) % plane.width] - line)

    return (1 - b) * row(j) + b * row(j + 1)


def _project_ch2(window, draws, image, tiling):
    """Resample TEXCOORD1 on the TEXCOORD0 grid shared with tint and mask."""
    from dsfforza.convert.dsf_materials.zbuffer import _zbuffer_fragments

    from .mesh import decode

    result = np.zeros(window.size[::-1])
    for model, mesh in reversed(draws):
        xyz, _, start, indices = decode(model, mesh)
        uv, uv2 = (np.asarray(ch[start : start + len(xyz)]) for ch in model.uvs[:2])
        pos = np.column_stack((window.pixels(uv), np.zeros(len(xyz))))
        samples = (uv2 * (1, -1) + (0, 1)) * tiling
        tris = indices.reshape(-1, 3)
        idx, _, u, v = _zbuffer_fragments(pos[tris], samples[tris], 0, 0, *window.size, step_x=1, step_y=1)
        result.flat[idx] = _sample_channel(image, u, v)
    return result


def _mip_plane_for_samples(plane: np.ndarray, pos: np.ndarray, samples: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Box-downsample power-of-two plane axes to match D3D11 mip footprint (texels per window pixel)."""
    if not len(tris):
        return plane
    p0, p1, p2 = pos[tris[:, 0], :2], pos[tris[:, 1], :2], pos[tris[:, 2], :2]
    s0, s1, s2 = samples[tris[:, 0]], samples[tris[:, 1]], samples[tris[:, 2]]
    e1 = p1 - p0
    e2 = p2 - p0
    det = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
    valid = np.abs(det) > 0.25
    if not valid.any():
        return plane
    e1x, e1y = e1[valid, 0], e1[valid, 1]
    e2x, e2y = e2[valid, 0], e2[valid, 1]
    d = det[valid]
    du1, dv1 = s1[valid, 0] - s0[valid, 0], s1[valid, 1] - s0[valid, 1]
    du2, dv2 = s2[valid, 0] - s0[valid, 0], s2[valid, 1] - s0[valid, 1]
    du_dx = (du1 * e2y - du2 * e1y) / d
    du_dy = (e1x * du2 - e2x * du1) / d
    dv_dx = (dv1 * e2y - dv2 * e1y) / d
    dv_dy = (e1x * dv2 - e2x * dv1) / d
    # Median exact 2x2 Jacobian gradient magnitude (periods per output pixel).
    pu = float(np.median(np.hypot(du_dx, du_dy)))
    pv = float(np.median(np.hypot(dv_dx, dv_dy)))
    out = plane
    for axis, periods_per_px in ((0, pu), (1, pv)):
        dim = out.shape[1 - axis]
        rho = periods_per_px * dim
        while dim >= 2 and dim % 2 == 0 and rho >= 2.0:
            out = 0.5 * (out[:, 0::2] + out[:, 1::2]) if axis == 0 else 0.5 * (out[0::2, :] + out[1::2, :])
            dim //= 2
            rho *= 0.5
    return out


def _project_uv_plane(window, draws, plane, tiling, *, channel: int = 1, rot_deg: float = 0.0):
    """Resample a linear float64 mask plane on TEXCOORD<channel> onto window's TEXCOORD0 grid."""
    from dsfforza.convert.dsf_materials.zbuffer import _zbuffer_fragments

    from .mesh import decode

    result = np.zeros(window.size[::-1], dtype=np.float64)
    if plane is None or not plane.size:
        return result
    sx = _finite_nonbool(tiling[0]) if isinstance(tiling, (tuple, list)) and len(tiling) == 2 else None
    sy = _finite_nonbool(tiling[1]) if isinstance(tiling, (tuple, list)) and len(tiling) == 2 else None
    rot_val = _finite_nonbool(rot_deg)
    if sx is None or sy is None or rot_val is None:
        return result
    rad = rot_val * 0.017453292519943295
    sin_r, cos_r = math.sin(rad), math.cos(rad)
    for model, mesh in reversed(draws):
        xyz, _, start, indices = decode(model, mesh)
        uvs = getattr(model, "uvs", None)
        if (
            not len(indices)
            or len(indices) % 3
            or not uvs
            or len(uvs) <= channel
            or start < 0
            or start + len(xyz) > len(uvs[0])
            or start + len(xyz) > len(uvs[channel])
        ):
            continue
        uv = np.asarray(uvs[0][start : start + len(xyz)], dtype=np.float64)
        uv_src = np.asarray(uvs[channel][start : start + len(xyz)], dtype=np.float64)
        if not (np.isfinite(uv).all() and np.isfinite(uv_src).all()):
            continue
        pos = np.column_stack((window.pixels(uv), np.zeros(len(xyz))))
        su = uv_src[:, 0]
        sv = 1.0 - uv_src[:, 1]
        if rot_val:
            ru = cos_r * su - sin_r * sv
            rv = cos_r * sv + sin_r * su
            samples = np.column_stack((ru * sx, rv * sy))
        else:
            samples = np.column_stack((su * sx, sv * sy))
        if not np.isfinite(samples).all():
            continue
        tris = indices.reshape(-1, 3)
        mip = _mip_plane_for_samples(plane, pos, samples, tris)
        idx, _, u, v = _zbuffer_fragments(pos[tris], samples[tris], 0, 0, *window.size, step_x=1, step_y=1)
        result.flat[idx] = _sample_wrap(mip, u, v)
    return result


def _b2_ch2_equal_uv0(draws, channel: int) -> bool:
    from .mesh import decode

    for model, mesh in draws:
        xyz, _, start, indices = decode(model, mesh)
        if not len(indices):
            continue
        uvs = getattr(model, "uvs", None)
        if (
            len(indices) % 3
            or not uvs
            or len(uvs) <= channel
            or start < 0
            or start + len(xyz) > len(uvs[0])
            or start + len(xyz) > len(uvs[channel])
        ):
            return False
        uv0 = np.asarray(uvs[0][start : start + len(xyz)], dtype=np.float64)[indices]
        uvc = np.asarray(uvs[channel][start : start + len(xyz)], dtype=np.float64)[indices]
        if not (np.isfinite(uv0).all() and np.isfinite(uvc).all()):
            return False
        if not np.allclose(uv0, uvc, atol=1e-5):
            return False
    return bool(draws)


def _b2_emission_alpha(window, draws, ns, shader, fields, mask_lin, mask_cache):
    """Exact CarLightScenario.pc.pso spatial emission mask in [0, 1] for B2 shaders."""
    x, y = _window_grid(window)
    plane_w = _downsample_plane(mask_lin, window, (1.0, 1.0))
    w = _sample_wrap(plane_w, x[None, :], y[:, None])
    c_e0 = valid_lens_tint(getattr(fields.get(fh4_lamps.PATTERN_EMISSION_COLOURS[0]), "value", None))
    c_e1 = valid_lens_tint(getattr(fields.get(fh4_lamps.PATTERN_EMISSION_COLOURS[1]), "value", None))
    if c_e0 is None or c_e1 is None:
        return np.ones(window.size[::-1], dtype=np.float64)
    e0, e1 = max(c_e0), max(c_e1)
    e_max = max(e0, e1)
    if e_max <= 0.0:
        return np.zeros(window.size[::-1], dtype=np.float64)
    col_w = np.clip((e0 + w * (e1 - e0)) / e_max, 0.0, 1.0)

    def _rot(key):
        num = _finite_nonbool(getattr(fields.get(key), "value", 0.0))
        return num if num is not None else 0.0

    def _tile(key):
        val = getattr(fields.get(key), "value", (1.0, 1.0))
        if isinstance(val, np.ndarray):
            if val.ndim != 1 or len(val) != 2 or val.dtype == np.bool_:
                return 1.0, 1.0
            items = val.tolist()
        elif isinstance(val, (tuple, list)) and len(val) == 2:
            items = val
        else:
            return 1.0, 1.0
        sx, sy = _finite_nonbool(items[0]), _finite_nonbool(items[1])
        return (sx, sy) if sx is not None and sy is not None else (1.0, 1.0)

    p24 = getattr(fields.get(2784679285), "path", None)
    plane24 = _decode_pattern_mask_red(ns, p24, mask_cache) if p24 else None
    m0 = (
        _project_uv_plane(window, draws, plane24, _tile(898915583), channel=1, rot_deg=_rot(4009315450))
        if plane24 is not None
        else np.ones_like(w)
    )
    use_m1 = shader != "lighting_gls_2ch2maps_ch1lerp" or getattr(fields.get(2432376131), "value", None) is True
    if use_m1:
        p25 = getattr(fields.get(2625104304), "path", None)
        plane25 = _decode_pattern_mask_red(ns, p25, mask_cache) if p25 else None
        m1 = (
            _project_uv_plane(window, draws, plane25, _tile(3139132188), channel=1, rot_deg=_rot(97449849))
            if plane25 is not None
            else np.ones_like(w)
        )
    else:
        m1 = np.zeros_like(w)
    m = m0 + w * (m1 - m0)
    if shader != "lighting_gls_2ch2maps_ch1lerp" and getattr(fields.get(71343150), "value", None) is True:
        p26 = getattr(fields.get(1494378059), "path", None)
        plane26 = _decode_pattern_mask_red(ns, p26, mask_cache) if p26 else None
        if plane26 is not None:
            if _b2_ch2_equal_uv0(draws, 2):
                p26_mip = _downsample_plane(plane26, window, (1.0, 1.0))
                m = m * _sample_wrap(p26_mip, x[None, :], y[:, None])
            else:
                m = m * _project_uv_plane(window, draws, plane26, (1.0, 1.0), channel=2)
    return np.clip(m * col_w, 0.0, 1.0)


def _lamp_image(window, rgb, maps, colour, draws, *, b2_alpha=None, cell_channel: int = 0):
    w, h = window.size
    x, y = (
        (np.arange(n) + off + 0.5) / scale
        for n, off, scale in zip(window.size, window.origin, window.source_size, strict=True)
    )
    y = y[:, None]
    image = Image.new("RGBA", (w, h), rgb)
    if colour:
        if colour[0] == "rgb":
            image = _rgb_lens_image(window, colour[1])
        elif colour[0] == "lerp":
            image = _pattern_lens_image(window, colour[1], colour[2], colour[3])
        else:
            src, (sx, sy), tint, minimum = colour
            if minimum is None:  # T7/T8.rgb reflectance
                linear = np.stack([_sample_channel(src, x * sx, y * sy, c) for c in "RGB"], axis=-1) * tint[:3]
            else:  # T9.r transmission
                linear = np.maximum(_sample_channel(src, x * sx, y * sy), minimum)[:, :, None] * tint[:3]
            linear = np.clip(linear, 0.0, 1.0)
            encoded = np.where(linear <= 0.0031308, 12.92 * linear, 1.055 * linear ** (1 / 2.4) - 0.055)
            image = Image.fromarray(np.rint(encoded * 255).astype(np.uint8)).convert("RGBA")
    if b2_alpha is not None:
        alpha = b2_alpha(window)
    else:
        alpha = np.ones((h, w), dtype=float)
        for item in maps:
            if item[0] == "lin_plane":
                _, plane, (sx, sy), channel = item
                if channel != cell_channel:
                    alpha *= _project_uv_plane(window, draws, plane, (sx, sy), channel=channel)
                else:
                    mip = _downsample_plane(plane, window, (sx, sy))
                    alpha *= _sample_wrap(mip, x[None, :] * sx, y * sy)
            else:
                src, (sx, sy), channel = item
                if channel != cell_channel:
                    alpha *= _project_ch2(window, draws, src, (sx, sy))
                else:
                    alpha *= _sample_channel(src, x * sx, y * sy)
    image.putalpha(Image.fromarray(np.rint(np.clip(alpha, 0.0, 1.0) * 255).astype(np.uint8)))
    return image


def _decode_lens_mask_red(ns, path: str, cache: dict[str, np.ndarray | None]) -> np.ndarray | None:
    """Decode an UNORM DX10 DDS mask red channel to hardware-linear float64 (H, W).

    Honors D3D11 sRGB decode on DXGI 29/72/75/78/99 and linear UNORM on
    DXGI 28/71/74/77/80/98. Fails closed (None) on float/signed/corrupt payloads.
    """
    if not isinstance(ns, dict) or "Texture" not in ns or not isinstance(path, str) or not path:
        return None
    key = path.replace("\\", "/").casefold()
    if key in cache:
        return cache[key]
    data = fh4_calipers._load_dds_bytes(ns, path, {})
    plane = _decode_lens_mask_bytes(data)
    cache[key] = plane
    return plane


def _decode_lens_mask_bytes(data: bytes | None) -> np.ndarray | None:
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 148:
        return None
    if bytes(data[:4]) != b"DDS " or bytes(data[84:88]) != b"DX10":
        return None
    fmt = struct.unpack_from("<I", data, 128)[0]
    if fmt not in UNORM_MASK_FORMATS:
        return None
    h, w = struct.unpack_from("<II", data, 12)
    if w <= 0 or h <= 0:
        return None
    if fmt in (28, 29):
        if len(data) < 148 + w * h * 4:
            return None
        red_u8 = np.frombuffer(data, np.uint8, w * h * 4, 148).reshape(h, w, 4)[:, :, 0]
    else:
        block_bytes = 8 if fmt in (71, 72, 80) else 16
        if len(data) < 148 + ((w + 3) // 4) * ((h + 3) // 4) * block_bytes:
            return None
        decoded = fh4_calipers._decode_dds_rgba(bytes(data))
        if decoded is None or decoded[0].shape[:2] != (h, w):
            return None
        red_u8 = decoded[0][:, :, 0]
    if fmt in SRGB_MASK_FORMATS:
        return fh4_emblems._SRGB_TO_LINEAR[red_u8]
    return red_u8.astype(np.float64) / 255.0


def _decode_pattern_mask_bytes(data: bytes | None) -> np.ndarray | None:
    """Decode B2 pattern mask red channel: UNORM formats plus BC4_SNORM (81)."""
    plane = _decode_lens_mask_bytes(data)
    if plane is not None:
        return plane
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 148:
        return None
    if bytes(data[:4]) != b"DDS " or bytes(data[84:88]) != b"DX10":
        return None
    if struct.unpack_from("<I", data, 128)[0] != 81:
        return None
    h, w = struct.unpack_from("<II", data, 12)
    if w <= 0 or h <= 0 or len(data) < 148 + ((w + 3) // 4) * ((h + 3) // 4) * 8:
        return None
    arr = np.asarray(fh4_badge_bake.signed_red(bytes(data)), dtype=np.float64)
    return arr if arr.shape == (h, w) and np.isfinite(arr).all() else None


def _decode_pattern_mask_red(ns, path: str, cache: dict[str, np.ndarray | None]) -> np.ndarray | None:
    if not isinstance(ns, dict) or "Texture" not in ns or not isinstance(path, str) or not path:
        return None
    key = ("pat", path.replace("\\", "/").casefold())
    if key in cache:
        return cache[key]
    data = fh4_calipers._load_dds_bytes(ns, path, {})
    plane = _decode_pattern_mask_bytes(data)
    cache[key] = plane
    return plane


def _decode_lens_rgb_bytes(data: bytes | None) -> np.ndarray | None:
    """Decode an UNORM DX10 DDS texture to hardware-linear float64 RGB (H, W, 3).

    Honors D3D11 sRGB decode on DXGI 29/72/75/78/99, linear UNORM on
    28/71/74/77/80/98, and BC4 missing-channel zero fill. Fails closed on
    float, signed, truncated, or corrupt payloads.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 148:
        return None
    if bytes(data[:4]) != b"DDS " or bytes(data[84:88]) != b"DX10":
        return None
    fmt = struct.unpack_from("<I", data, 128)[0]
    if fmt not in UNORM_MASK_FORMATS:
        return None
    h, w = struct.unpack_from("<II", data, 12)
    if w <= 0 or h <= 0:
        return None
    if fmt in (28, 29):
        if len(data) < 148 + w * h * 4:
            return None
        rgb_u8 = np.frombuffer(data, np.uint8, w * h * 4, 148).reshape(h, w, 4)[:, :, :3]
    else:
        block_bytes = 8 if fmt in (71, 72, 80) else 16
        if len(data) < 148 + ((w + 3) // 4) * ((h + 3) // 4) * block_bytes:
            return None
        decoded = fh4_calipers._decode_dds_rgba(bytes(data))
        if decoded is None or decoded[0].shape[:2] != (h, w):
            return None
        rgb_u8 = decoded[0][:, :, :3]
    if fmt == 80:
        out = np.zeros((h, w, 3), dtype=np.float64)
        out[:, :, 0] = rgb_u8[:, :, 0].astype(np.float64) / 255.0
        return out
    if fmt in SRGB_MASK_FORMATS:
        return fh4_emblems._SRGB_TO_LINEAR[rgb_u8]
    return rgb_u8.astype(np.float64) / 255.0


@dataclass(frozen=True, eq=False)
class BannerSheet:
    """Baked sRGB RGB + linear fractional alpha for kind-1 FORZA_Trim_LOD1 (#937)."""

    key: tuple
    rgba: np.ndarray


def _decode_banner_rgba_bytes(data: bytes | None) -> tuple[np.ndarray, np.ndarray] | None:
    """Decode an UNORM/SRGB DX10 DDS to hardware-linear (rgb_f64, alpha_f64).

    Honors D3D11 semantics:
    - BC4_UNORM (DXGI 80) samples (R, 0, 0, 1.0) (no greyscale expansion).
    - SRGB formats (29/72/75/78/99) decode RGB from sRGB while keeping alpha linear.
    - Linear UNORM formats (28/71/74/77/98) keep RGB and alpha linear.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 148:
        return None
    if bytes(data[:4]) != b"DDS " or bytes(data[84:88]) != b"DX10":
        return None
    fmt = struct.unpack_from("<I", data, 128)[0]
    if fmt not in UNORM_MASK_FORMATS:
        return None
    h, w = struct.unpack_from("<II", data, 12)
    if w <= 0 or h <= 0:
        return None
    if fmt in (28, 29):
        if len(data) < 148 + w * h * 4:
            return None
        rgba_u8 = np.frombuffer(data, np.uint8, w * h * 4, 148).reshape(h, w, 4)
    else:
        block_bytes = 8 if fmt in (71, 72, 80) else 16
        if w % 4 or h % 4 or len(data) < 148 + (w // 4) * (h // 4) * block_bytes:
            return None
        decoded = fh4_calipers._decode_dds_rgba(bytes(data))
        if decoded is None or decoded[0].shape != (h, w, 4):
            return None
        rgba_u8 = decoded[0]
    if fmt == 80:
        rgb_lin = np.zeros((h, w, 3), dtype=np.float64)
        rgb_lin[:, :, 0] = rgba_u8[:, :, 0].astype(np.float64) / 255.0
        return rgb_lin, np.ones((h, w), dtype=np.float64)
    alpha_lin = rgba_u8[:, :, 3].astype(np.float64) / 255.0
    if fmt in SRGB_MASK_FORMATS:
        return fh4_emblems._SRGB_TO_LINEAR[rgba_u8[:, :, :3]], alpha_lin
    return rgba_u8[:, :, :3].astype(np.float64) / 255.0, alpha_lin


def _decode_banner_rgba_linear(
    ns, path: str, cache: dict[str, tuple[np.ndarray, np.ndarray] | None]
) -> tuple[np.ndarray, np.ndarray] | None:
    if not isinstance(ns, dict) or "Texture" not in ns or not isinstance(path, str) or not path:
        return None
    key = path.replace("\\", "/").casefold()
    if key in cache:
        return cache[key]
    data = fh4_calipers._load_dds_bytes(ns, path, {})
    decoded = _decode_banner_rgba_bytes(data)
    cache[key] = decoded
    return decoded


def _bake_banner_sheet(ns, mat, rgba_cache, mask_cache, sheets_by_key) -> BannerSheet | None:
    """Evaluate int_ch1_windshieldlivery_001CarLightScenario.pc.pso (L97-126, 1581-1584)."""
    fields = mat.params.parameters
    use_mask = fields[BANNER_USE_MASK].value
    force_cov = fields[BANNER_FORCE_COVERAGE].value
    opacity = float(fields[BANNER_OPACITY].value)
    diff_path = fields[BANNER_DIFFUSE].path
    mask_path = fields[BANNER_MASK].path if use_mask else None
    base_rgb = _banner_base_rgb(fields.get(BANNER_BASE)) if force_cov else None
    key = (
        diff_path.replace("\\", "/").casefold(),
        mask_path.replace("\\", "/").casefold() if mask_path is not None else None,
        use_mask,
        force_cov,
        base_rgb,
        opacity,
    )
    if key in sheets_by_key:
        return sheets_by_key[key]
    decoded = _decode_banner_rgba_linear(ns, diff_path, rgba_cache)
    if decoded is None:
        return None
    rgb_lin, alpha_lin = decoded
    if use_mask:
        weight = _decode_lens_mask_red(ns, mask_path, mask_cache)
        if weight is None:
            return None
    else:
        weight = alpha_lin
    if weight.shape != rgb_lin.shape[:2]:
        shape = (max(weight.shape[0], rgb_lin.shape[0]), max(weight.shape[1], rgb_lin.shape[1]))
        if weight.shape != shape:
            weight = fh4_badge_bake._sample(weight[:, :, None], shape, clamp=False)[:, :, 0]
        if rgb_lin.shape[:2] != shape:
            rgb_lin = fh4_badge_bake._sample(rgb_lin, shape, clamp=False)
    h, w = weight.shape
    if h < 4 or w < 4:
        return None
    if force_cov:
        base_arr = np.asarray(base_rgb, dtype=np.float64).reshape(1, 1, 3)
        albedo_lin = base_arr + weight[:, :, None] * (rgb_lin - base_arr)
        alpha_out = np.full((h, w), opacity, dtype=np.float64)
    else:
        albedo_lin = rgb_lin
        alpha_out = weight * opacity
    rgba = np.empty((h, w, 4), dtype=np.uint8)
    rgba[:, :, :3] = np.rint(paint.encode_srgb(np.clip(albedo_lin, 0.0, 1.0)) * 255.0).astype(np.uint8)
    rgba[:, :, 3] = np.rint(np.clip(alpha_out, 0.0, 1.0) * 255.0).astype(np.uint8)
    sheet = BannerSheet(key, rgba)
    sheets_by_key[key] = sheet
    return sheet


def _decode_lens_rgb(ns, path: str, cache: dict[str, np.ndarray | None]) -> np.ndarray | None:
    if not isinstance(ns, dict) or "Texture" not in ns or not isinstance(path, str) or not path:
        return None
    key = path.replace("\\", "/").casefold()
    if key in cache:
        return cache[key]
    data = fh4_calipers._load_dds_bytes(ns, path, {})
    rgb = _decode_lens_rgb_bytes(data)
    cache[key] = rgb
    return rgb


def _valid_tiling2(fields: dict, key: int) -> tuple[float, float] | None:
    """Validate a 2-component finite non-bool tiling parameter (defaults to (1.0, 1.0) if absent)."""
    if key not in fields:
        return 1.0, 1.0
    val = getattr(fields[key], "value", None)
    if isinstance(val, np.ndarray):
        if val.ndim != 1 or len(val) != 2 or val.dtype == np.bool_:
            return None
        items = val.tolist()
    elif isinstance(val, (tuple, list)) and len(val) == 2:
        items = val
    else:
        return None
    sx, sy = _finite_nonbool(items[0]), _finite_nonbool(items[1])
    return (sx, sy) if sx is not None and sy is not None else None


def _valid_tiling(fields: dict, key: int | tuple[int, int]) -> tuple[float, float] | None:
    """Validate a 2-component tiling vector or split (ku, kv) scalar tiling pair."""
    if isinstance(key, tuple):
        if len(key) != 2 or key[0] not in fields or key[1] not in fields:
            return None
        sx = _finite_nonbool(getattr(fields[key[0]], "value", None))
        sy = _finite_nonbool(getattr(fields[key[1]], "value", None))
        return (sx, sy) if sx is not None and sy is not None else None
    return _valid_tiling2(fields, key)


def _mean_plane_alpha(draws, plane: np.ndarray, tiling: tuple[float, float], *, channel: int = 0) -> float:
    """Fallback linear mean alpha on UV footprint (or full plane) when a window cannot fit."""
    if tiling == (0.0, 0.0):
        z = np.array([0.0])
        return float(_sample_wrap(plane, z, z)[0])
    h, w = plane.shape
    hit = np.zeros((h, w), dtype=bool)
    any_decoded = False
    for model, mesh in draws:
        mask = _draw_hit_mask(model, mesh, h, w, tiling, channel=channel)
        if mask is not None:
            any_decoded = True
            hit |= mask
            if hit.all():
                break
    return float(plane[hit].mean()) if (any_decoded and hit.any()) else float(plane.mean())


def _lamp_fallback_image(
    shader: str,
    rgb,
    maps,
    draws,
    cell_size: tuple[int, int],
    *,
    emissive_disabled: bool = False,
) -> Image.Image:
    """Fallback flat Lights cell when no periodic UV window fits."""
    if emissive_disabled:
        return Image.new("RGBA", cell_size, (*rgb, 0))
    if shader in METAL_EMISSIVE_SHADERS and maps:
        mean_a = 1.0
        for item in maps:
            if item[0] == "lin_plane":
                mean_a *= _mean_plane_alpha(draws, item[1], item[2], channel=item[3])
        return Image.new("RGBA", cell_size, (*rgb, round(min(max(mean_a, 0.0), 1.0) * 255)))
    return Image.new("RGBA", cell_size, rgb)


def _draw_hit_mask(model, mesh, h: int, w: int, tiling: tuple[float, float], *, channel: int = 0) -> np.ndarray | None:
    """Boolean (H, W) mask of texels inside a draw's bilinear tap support on TEXCOORD<channel>."""
    from .mesh import decode

    try:
        xyz, _, start, indices = decode(model, mesh)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, StopIteration, FloatingPointError):
        return None
    uvs = getattr(model, "uvs", None)
    chan_uvs = uvs[channel] if (uvs and len(uvs) > channel) else None
    if not len(indices) or len(indices) % 3 or chan_uvs is None:
        return None
    if start < 0 or start + len(xyz) > len(chan_uvs):
        return None
    uv = np.asarray(chan_uvs[start : start + len(xyz)], dtype=np.float64)
    if uv.ndim != 2 or uv.shape[1] != 2 or not np.isfinite(uv).all():
        return None
    with np.errstate(over="ignore", invalid="ignore"):
        xy = np.column_stack((uv[:, 0] * tiling[0] * w, (1.0 - uv[:, 1]) * tiling[1] * h))
    if not np.isfinite(xy).all():
        return None
    hit = np.zeros((h, w), dtype=bool)
    for a, b, c in xy[indices.reshape(-1, 3)]:
        _mark_triangle(hit, a, b, c, 1.0)
        if hit.all():
            break
    return hit if hit.any() else None


def _footprint_mean_rgb(
    draws, rgb_lin: np.ndarray, tiling: tuple[float, float], *, channel: int = 0
) -> tuple[float, float, float] | None:
    """Intensity-weighted hardware-linear mean RGB over the draws' UV footprint."""
    if rgb_lin is None or not rgb_lin.size:
        return None
    if tiling == (0.0, 0.0):
        z = np.array([0.0])
        return tuple(float(_sample_wrap(rgb_lin[:, :, ch], z, z)[0]) for ch in range(3))
    h, w = rgb_lin.shape[:2]
    hit = np.zeros((h, w), dtype=bool)
    any_decoded = False
    for model, mesh in draws:
        mask = _draw_hit_mask(model, mesh, h, w, tiling, channel=channel)
        if mask is not None:
            any_decoded = True
            hit |= mask
            if hit.all():
                break
    mean = rgb_lin[hit].mean(axis=0) if (any_decoded and hit.any()) else rgb_lin.mean(axis=(0, 1))
    return float(mean[0]), float(mean[1]), float(mean[2])


def _pattern_emit_chromaticity(ns, fields, draws, c0, c1, mask_cache) -> tuple[float, float, float] | None:
    """UV-footprint intensity-weighted unit chromaticity of lerp(c0, c1, T_mask.r)."""
    path = getattr(fields.get(PATTERN_MASK), "path", None)
    mask_lin = _decode_pattern_mask_red(ns, path, mask_cache) if path else None
    if mask_lin is None or not mask_lin.size:
        return None
    h, w = mask_lin.shape
    hit = np.zeros((h, w), dtype=bool)
    any_decoded = False
    for model, mesh in draws:
        mask = _draw_hit_mask(model, mesh, h, w, (1.0, 1.0))
        if mask is not None:
            any_decoded = True
            hit |= mask
            if hit.all():
                break
    vals = mask_lin[hit] if (any_decoded and hit.any()) else mask_lin.ravel()
    w_mean = float(vals.mean())
    c0_arr = np.asarray(c0, dtype=np.float64)
    c1_arr = np.asarray(c1, dtype=np.float64)
    return unit_chromaticity(c0_arr + w_mean * (c1_arr - c0_arr))


def _mask_region_stats(
    model,
    mesh,
    red_lin: np.ndarray,
    tiling: tuple[float, float],
    tint: tuple[float, float, float],
    lmin: float,
) -> tuple[int, float] | None:
    """Return (max_srgb_spread, effective_linear_mean) across a draw's bilinear tap support."""
    if tiling == (0.0, 0.0):
        sample = float(_sample_wrap(red_lin, np.array([0.0]), np.array([0.0]))[0])
        return 0, max(sample, lmin)
    if lmin >= 1.0:
        return 0, lmin
    g_lo = srgb_tint_rgb(tint, max(float(red_lin.min()), lmin))
    g_hi = srgb_tint_rgb(tint, max(float(red_lin.max()), lmin))
    g_spread = max(g_hi[i] - g_lo[i] for i in range(3))
    if g_spread <= 1:
        return g_spread, max(float(red_lin.mean()), lmin)
    h, w = red_lin.shape
    hit = _draw_hit_mask(model, mesh, h, w, tiling)
    if hit is None:
        return None
    vals = red_lin[hit]
    r_lo = srgb_tint_rgb(tint, max(float(vals.min()), lmin))
    r_hi = srgb_tint_rgb(tint, max(float(vals.max()), lmin))
    return max(r_hi[i] - r_lo[i] for i in range(3)), max(float(vals.mean()), lmin)


def _pattern_region_stats(
    model,
    mesh,
    mask_lin: np.ndarray,
    c0: tuple[float, float, float],
    c1: tuple[float, float, float],
) -> tuple[int, tuple[int, int, int]] | None:
    """Return (max_srgb_spread, mean_srgb) of lerp(c0, c1, T_mask.r) on a draw's tap support."""

    def _lerp_rgb(w_val: float) -> tuple[int, int, int]:
        return srgb_tint_rgb(tuple(c0[i] + w_val * (c1[i] - c0[i]) for i in range(3)))

    w_min, w_max = float(mask_lin.min()), float(mask_lin.max())
    g_a, g_b = _lerp_rgb(w_min), _lerp_rgb(w_max)
    g_spread = max(abs(g_b[i] - g_a[i]) for i in range(3))
    if g_spread <= 1:
        return g_spread, _lerp_rgb(float(mask_lin.mean()))
    h, w = mask_lin.shape
    hit = _draw_hit_mask(model, mesh, h, w, (1.0, 1.0))
    if hit is None:
        return None
    vals = mask_lin[hit]
    r_a, r_b = _lerp_rgb(float(vals.min())), _lerp_rgb(float(vals.max()))
    return max(abs(r_b[i] - r_a[i]) for i in range(3)), _lerp_rgb(float(vals.mean()))


def _rgb_region_stats(model, mesh, rgb_lin: np.ndarray) -> tuple[int, tuple[int, int, int]] | None:
    """Return (max_srgb_spread, mean_srgb) of direct linear T8[18].rgb on a draw's tap support."""
    g_lo = srgb_tint_rgb(tuple(float(x) for x in rgb_lin.min(axis=(0, 1))))
    g_hi = srgb_tint_rgb(tuple(float(x) for x in rgb_lin.max(axis=(0, 1))))
    g_spread = max(g_hi[i] - g_lo[i] for i in range(3))
    if g_spread <= 1:
        return g_spread, srgb_tint_rgb(tuple(float(x) for x in rgb_lin.mean(axis=(0, 1))))
    h, w = rgb_lin.shape[:2]
    hit = _draw_hit_mask(model, mesh, h, w, (1.0, 1.0))
    if hit is None:
        return None
    vals = rgb_lin[hit]
    r_lo = srgb_tint_rgb(tuple(float(x) for x in vals.min(axis=0)))
    r_hi = srgb_tint_rgb(tuple(float(x) for x in vals.max(axis=0)))
    return max(r_hi[i] - r_lo[i] for i in range(3)), srgb_tint_rgb(tuple(float(x) for x in vals.mean(axis=0)))


def _cluster_passive_draws(draws, eff_size):
    """Split draws of one mask binding so wide-repeat outliers never bloat sibling cells."""
    clusters = []
    for model, mesh in draws:
        bounds = _padded_bounds(model, mesh, eff_size)
        if bounds is None:
            clusters.append(([(model, mesh)], None))
            continue
        lo, hi = bounds
        size = hi - lo
        area = int(size[0]) * int(size[1])
        placed = False
        for idx, (group, box) in enumerate(clusters):
            if box is None:
                continue
            clo, chi = box
            mlo, mhi = np.minimum(clo, lo), np.maximum(chi, hi)
            csize = chi - clo
            msize = mhi - mlo
            carea = int(csize[0]) * int(csize[1])
            marea = int(msize[0]) * int(msize[1])
            if marea <= 2 * min(carea, area) and int(msize.max()) <= 2 * min(int(csize.max()), int(size.max())):
                group.append((model, mesh))
                clusters[idx] = (group, (mlo, mhi))
                placed = True
                break
        if not placed:
            clusters.append(([(model, mesh)], (lo, hi)))
    return [group for group, _ in clusters]


def _window_grid(window):
    return tuple(
        (np.arange(n) + off + 0.5) / scale
        for n, off, scale in zip(window.size, window.origin, window.source_size, strict=True)
    )


def _downsample_plane(plane: np.ndarray, window, tiling: tuple[float, float]) -> np.ndarray:
    """Box-downsample power-of-two axes before periodic sampling to avoid minification aliasing."""
    for axis, (scale, rep) in enumerate(zip(window.source_size, tiling, strict=True)):
        target = abs(scale / rep) if rep else plane.shape[1 - axis]
        while True:
            dim = plane.shape[1 - axis]
            if dim < 2 or dim % 2 or dim < 2 * target:
                break
            plane = (
                0.5 * (plane[:, 0::2, ...] + plane[:, 1::2, ...])
                if axis == 0
                else 0.5 * (plane[0::2, :, ...] + plane[1::2, :, ...])
            )
    return plane


def _passive_lens_image(
    window,
    red_lin: np.ndarray,
    tiling: tuple[float, float],
    tint: tuple[float, float, float],
    minimum: float,
) -> Image.Image:
    """Bake periodic LinearWrap max(T_mask.r, minimum) * tint into a Lights cell."""
    x, y = _window_grid(window)
    plane = _downsample_plane(red_lin, window, tiling)
    samples = _sample_wrap(plane, x[None, :] * tiling[0], y[:, None] * tiling[1])
    linear = np.clip(np.maximum(samples, minimum)[:, :, None] * tint, 0.0, 1.0)
    encoded = np.rint(paint.encode_srgb(linear) * 255.0).astype(np.uint8)
    return Image.fromarray(encoded).convert("RGBA")


def _pattern_lens_image(
    window,
    mask_lin: np.ndarray,
    c0: tuple[float, float, float],
    c1: tuple[float, float, float],
) -> Image.Image:
    """Bake periodic LinearWrap lerp(c0, c1, T_mask.r) into a Lights cell."""
    x, y = _window_grid(window)
    plane = _downsample_plane(mask_lin, window, (1.0, 1.0))
    samples = _sample_wrap(plane, x[None, :], y[:, None])[:, :, None]
    c0_arr = np.asarray(c0, dtype=np.float64)
    c1_arr = np.asarray(c1, dtype=np.float64)
    linear = np.clip(c0_arr + samples * (c1_arr - c0_arr), 0.0, 1.0)
    encoded = np.rint(paint.encode_srgb(linear) * 255.0).astype(np.uint8)
    return Image.fromarray(encoded).convert("RGBA")


def _rgb_lens_image(window, rgb_lin: np.ndarray) -> Image.Image:
    """Bake periodic LinearWrap hardware-linear T8[18].rgb into a Lights cell."""
    x, y = _window_grid(window)
    plane = _downsample_plane(rgb_lin, window, (1.0, 1.0))
    linear = np.stack([_sample_wrap(plane[:, :, ch], x[None, :], y[:, None]) for ch in range(3)], axis=-1)
    encoded = np.rint(paint.encode_srgb(np.clip(linear, 0.0, 1.0)) * 255.0).astype(np.uint8)
    return Image.fromarray(encoded).convert("RGBA")


def _knockout_region_stats(
    model,
    mesh,
    cov_lin: np.ndarray,
    cov_tiling: tuple[float, float],
    tint: tuple[float, float, float],
    op_scalar: float | None,
    op_lin: np.ndarray | None,
    op_tiling: tuple[float, float] | None,
) -> tuple[str, tuple[int, int, int] | None] | None:
    """Classify an alpha-knockout draw as constant solid (cov==1, uniform op<1) or varying."""
    if cov_tiling == (0.0, 0.0):
        z = np.array([0.0])
        c_min = float(_sample_wrap(cov_lin, z, z)[0])
    else:
        hit = _draw_hit_mask(model, mesh, cov_lin.shape[0], cov_lin.shape[1], cov_tiling)
        if hit is None:
            return None
        c_min = float(cov_lin[hit].min())
    if c_min < 1.0 - 0.5 / 255.0:
        # Validate op_lin tap support when opacity map is enabled so broken UVs fail closed.
        if (
            op_lin is not None
            and op_tiling != (0.0, 0.0)
            and _draw_hit_mask(model, mesh, op_lin.shape[0], op_lin.shape[1], op_tiling) is None
        ):
            return None
        return "varying", None
    # Constant full coverage (cov == 1.0 everywhere on draw footprint).
    if op_lin is not None:
        if op_tiling == (0.0, 0.0):
            z = np.array([0.0])
            o_val = float(_sample_wrap(op_lin, z, z)[0])
            o_min = o_max = o_val
        else:
            ohit = _draw_hit_mask(model, mesh, op_lin.shape[0], op_lin.shape[1], op_tiling)
            if ohit is None:
                return None
            ovals = op_lin[ohit]
            o_min, o_max = float(ovals.min()), float(ovals.max())
        o_lo = srgb_tint_rgb(tint, 1.0 - o_max)
        o_hi = srgb_tint_rgb(tint, 1.0 - o_min)
        if max(o_hi[i] - o_lo[i] for i in range(3)) > 1:
            return "varying", None
        eff_op = 0.5 * (o_min + o_max)
    else:
        eff_op = op_scalar
    if eff_op is None or eff_op >= 1.0:
        return None  # Zero clean transmission on a solid sheet: fail closed.
    return "solid", srgb_tint_rgb(tint, 1.0 - eff_op)


def _knockout_fallback_image(
    cov_lin: np.ndarray,
    cov_tiling: tuple[float, float],
    tint: tuple[float, float, float],
    op_scalar: float | None,
    op_lin: np.ndarray | None,
    op_tiling: tuple[float, float] | None,
    draws,
    cell_size: tuple[int, int],
) -> Image.Image:
    """1x1 linear mip fallback when high-repeat knockout UVs overflow the Lights cell."""
    cov_mean = min(max(_mean_plane_alpha(draws, cov_lin, cov_tiling), 0.0), 1.0)
    op_mean = (
        min(max(_mean_plane_alpha(draws, op_lin, op_tiling), 0.0), 1.0) if op_lin is not None else float(op_scalar)
    )
    o1 = tuple(1.0 + cov_mean * ((1.0 - op_mean) * c - 1.0) for c in tint[:3])
    rgb = srgb_tint_rgb(o1)
    return Image.new("RGBA", cell_size, (*rgb, round(cov_mean * 255.0)))


def _knockout_lens_image(
    window,
    cov_lin: np.ndarray,
    cov_tiling: tuple[float, float],
    tint: tuple[float, float, float],
    op_scalar: float | None,
    op_lin: np.ndarray | None,
    op_tiling: tuple[float, float] | None,
) -> Image.Image:
    """Bake o1 = lerp(1, (1 - op) * tint, cov) in sRGB RGB and cov in linear alpha."""
    x, y = _window_grid(window)
    cov_plane = _downsample_plane(cov_lin, window, cov_tiling)
    cov = np.clip(_sample_wrap(cov_plane, x[None, :] * cov_tiling[0], y[:, None] * cov_tiling[1]), 0.0, 1.0)
    tint_arr = np.asarray(tint, dtype=np.float64)
    if op_lin is not None:
        op_plane = _downsample_plane(op_lin, window, op_tiling)
        op = np.clip(_sample_wrap(op_plane, x[None, :] * op_tiling[0], y[:, None] * op_tiling[1]), 0.0, 1.0)
        trans = (1.0 - op)[:, :, None] * tint_arr
    else:
        trans = (1.0 - float(op_scalar)) * tint_arr
    o1 = np.clip(1.0 + cov[:, :, None] * (trans - 1.0), 0.0, 1.0)
    rgba = np.empty((*cov.shape, 4), dtype=np.uint8)
    rgba[:, :, :3] = np.rint(paint.encode_srgb(o1) * 255.0).astype(np.uint8)
    rgba[:, :, 3] = np.rint(cov * 255.0).astype(np.uint8)
    return Image.fromarray(rgba, mode="RGBA")


def _collect_passive_candidate(out, kind, part, model, mesh, mat, lods):
    if not lods or mesh.render_pass != 0x3C:
        return
    shader = getattr(mat.params, "shader_name", None)
    if shader in ALPHA_KNOCKOUT_SHADERS:
        if _knockout_assembly(kind, part):
            out.append((kind, part, model, mesh, mat))
        return
    if not _passive_lamp_assembly(kind, part):
        return
    fields = mat.params.parameters
    if (
        (shader in ILLUMINATING_GLASS and getattr(fields.get(LENS_MASK_ENABLED), "value", None) is True)
        or pattern_mask_active(shader, fields)
        or shader in DIFFUSE_GLASS_SHADERS
        or (shader == MASK_TINT_GLASS and getattr(fields.get(MASK_TINT_ENABLED), "value", None) is True)
    ):
        out.append((kind, part, model, mesh, mat))


_LAMP_GLASS_SHADERS = fh4_lamps.GLASS_EMISSIVE_SHADERS | PATTERN_GLASS_SHADERS | LIT_GLASS_SHADERS


def _collect_lamp(lamps, kind, part, mat, model, mesh, sheets):
    shader = getattr(mat.params, "shader_name", "")
    has_pbr = backing_pbr(mat.params) is not None
    if shader not in _LAMP_GLASS_SHADERS and not has_pbr:
        return
    tech = backing_technique(role(kind, part, mat, sheets=sheets), mat.params)
    if not tech or fm.classify(tech) != (fm.TEXTURED, fm.LIGHTS):
        return
    lens = tech.startswith(fh4_lamps.EMITTING_LENS)
    non_lens_glass = (
        shader == "gls_ch1glossopacityemissive"
        and tech != "white_brake"
        and getattr(mat.params.parameters.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is True
    )
    if lens or (not tech.startswith("detail_glass") and (has_pbr or non_lens_glass)):
        lamps[id(mat)].append((model, mesh, mat, lens, tech != "fh4_reflector"))


_AMBIGUOUS_ROTOR = object()


def _valid_uv3_transform(mesh) -> bool:
    transforms = getattr(mesh, "uv_transforms", None)
    if not isinstance(transforms, (tuple, list)) or len(transforms) <= 3:
        return False
    tr3 = transforms[3]
    if not isinstance(tr3, (tuple, list)) or len(tr3) != 2:
        return False
    return all(
        isinstance(pair, (tuple, list))
        and len(pair) == 2
        and all(
            not isinstance(v, (bool, np.bool_))
            and isinstance(v, (int, float, np.integer, np.floating))
            and math.isfinite(float(v))
            for v in pair
        )
        for pair in tr3
    )


class Sheets:
    """In-memory diffuse textures, kept out of the disc cache."""

    def __init__(self, ns):
        self.ns = ns
        self.cells = {}
        self.lamp_cells = {}
        self.lamp_uv_channels = {}
        self.lamp_images = {}
        self.backings = []
        self.emissions = []
        self.lens_cells = {}
        self.wrapped_lenses = set()
        self.variable_lenses = set()
        self.passive_lens_solids = {}
        self.passive_lens_cells = {}
        self.images = {}
        self.paths = {}
        self.counts = defaultdict(int)
        self.unresolved = set()
        self.printed_gauges = {}
        self.printed_gauge_placements = {}
        self.dial_alpha_cells = {}
        self.dial_alpha_sheets = {}
        self.banner_sheets = {}
        self.shift_patterns = {}
        self.label_art = {}
        self.surfaces = {}
        self.surface_solids = {}
        self.chrome_draws = set()
        self.rotors = {}
        self._rotor_uvs = {}
        self.private_gauge = None
        self.badges = None
        self.cabin_art = None
        self.cabin_emboss = None

    @property
    def printed_gauge(self):
        return next(iter(self.printed_gauges.values())) if len(self.printed_gauges) == 1 else None

    def plan(self, parts, panes, *, badge_draws=None):
        # Count actual source images before allocating any UVs. A family owns
        # its ART rectangle, divided into independent cells when needed.
        paths = defaultdict(set)
        existing, trim_filters, black_filters = set(), set(), set()
        candidates, lamps, patterns, surfaces = (
            defaultdict(list),
            defaultdict(list),
            defaultdict(list),
            defaultdict(list),
        )
        gauges, auxiliary, doors, passive_candidates = [], [], [], []
        interior_labels, rotors, cabin_badges, cabin_emboss, banners = [], [], [], [], []
        label_cache, other_gayge, other_mats = {}, False, set()
        for kind, model, mask, *_ in parts:
            for mesh, part, mat, lods, driver in selected_meshes(kind, model, mask, panes):
                if driver and blended_banner(mat):
                    banners.append((model, mesh, mat))
                    continue
                _collect_badges(badge_draws, cabin_badges, cabin_emboss, kind, part, model, mesh, mat, lods, driver)
                if path := shift_pattern_path(mesh, mat):
                    patterns[path].append((model, mesh))
                shader = getattr(mat.params, "shader_name", None)
                if shader in ROTOR_SHADERS:
                    rotors.append((model, mesh, mat))
                cluster = kind == "Gauges" and shader in ("int_gauges", "int_gauges_normal", "gauges_diffemissivelerp")
                aux = kind in ("Dash", "CenterStack", "CenterConsole", "Hood") and shader == "int_gauges"
                if cluster:
                    # An exterior-only mesh can reuse the same material with other UVs.
                    gauges.append((model, mesh, mat) if driver else None)
                elif aux and driver:
                    auxiliary.append((model, mesh, mat))
                elif kind == "Doors" and driver and shader == "int_gauges" and not gauge_art(mat):
                    doors.append((model, mesh, mat))
                else:
                    other_mats.add(id(mat))
                _collect_lamp(lamps, kind, part, mat, model, mesh, self)
                if lamp_cover(kind, part) and masked_lens(mat):
                    _collect_lens(kind, part, mat, model, mesh, existing, candidates, trim_filters, black_filters)
                _collect_passive_candidate(passive_candidates, kind, part, model, mesh, mat, lods)
                slot_name = mat.name.lower().split("|")[0]
                name = "gayge_001" if gauge_art(mat) else slot_name
                if name == "gayge_001" and (slot_name == "gayge_001" or not (driver and (cluster or aux))):
                    other_gayge = True
                if opacity := heater_mask(part, mat):
                    paths["heater_mask"].add((opacity.path.casefold(), swatch(self.ns, mat)))
                if section_name(kind, part) in ("interior", "steering_wheel") and cabin_pure_metal_chrome(mat):
                    self.chrome_draws.add((id(model), id(mesh)))
                self._collect_art(model, mesh, mat, driver, name, interior_labels, paths, surfaces, label_cache)
        # A material is promoted for all of its draws or none. Keep legacy
        # allocations when even one of their draws is outside the candidate set.
        # Door labels participate only in the overflow path. Don't let
        # a normal allocation claim a shared material without their UVs.
        door_ids = {id(mat) for _, _, mat in doors}
        other_mats.update(id(d[2]) for d in (*gauges, *auxiliary) if d and id(d[2]) in door_ids)
        all_aux = list(auxiliary)
        if not other_gayge and all(g is not None and id(g[2]) not in other_mats for g in gauges):
            auxiliary = [d for d in auxiliary if id(d[2]) not in other_mats]
            doors = [d for d in doors if id(d[2]) not in other_mats]
            if doors or any(not gauge_art(mat) for _, _, mat in (*gauges, *auxiliary)):
                self.plan_gauges(gauges, auxiliary, paths, doors)
        self.plan_dial_alpha(
            [*(g for g in gauges if g is not None), *all_aux],
            paths,
            other_gayge=other_gayge,
        )
        self.plan_shift_patterns(patterns, paths)
        remaining_cells = self.plan_surfaces(surfaces, paths, reserve=self._opaque_label_count(interior_labels))
        self.counts.update({name: len(group) for name, group in paths.items()})
        cabin_labels = self.plan_interior_labels(interior_labels, remaining_cells)
        self.plan_rotors(rotors)
        self.plan_lenses(existing, candidates, trim_filters, black_filters)
        self.plan_lamps(lamps, self.plan_passive_lenses(passive_candidates))
        self.plan_cabin_badges(cabin_badges, cabin_labels)
        self.plan_cabin_emboss(cabin_emboss)
        self.plan_banners(banners)

    def plan_banners(self, draws):
        """Bake zero-flag int_ch1_windshieldlivery_001 draws for kind-1 FORZA_Trim_LOD1 (#937)."""
        if not draws:
            return
        rgba_cache: dict[str, tuple[np.ndarray, np.ndarray] | None] = {}
        mask_cache: dict[str, np.ndarray | None] = {}
        sheets_by_key: dict[tuple, BannerSheet] = {}
        for model, mesh, mat in draws:
            sheet = _bake_banner_sheet(self.ns, mat, rgba_cache, mask_cache, sheets_by_key)
            if sheet is not None:
                self.banner_sheets[id(model), id(mesh)] = sheet

    def _rotor_draw_rgb(self, model, mesh, mat):
        from .mesh import decode

        if not _valid_uv3_transform(mesh):
            return None, None
        if hasattr(model, "vertex_layouts") and "TEXCOORD3" not in model.vertex_layouts[mesh.vertex_layout_id].elements:
            return None, None
        xyz, _, start, indices = decode(model, mesh)
        if not len(indices) or len(indices) % 3 or len(getattr(model, "uvs", ())) <= 3:
            return None, None
        uv3_raw = np.asarray(model.uvs[3][start : start + len(xyz)], dtype=np.float64)
        if uv3_raw.ndim != 2 or uv3_raw.shape != (len(xyz), 2) or not len(uv3_raw) or not np.isfinite(uv3_raw).all():
            return None, None
        tris = indices.reshape(-1, 3)
        p3 = xyz[tris]
        areas = 0.5 * np.linalg.norm(np.cross(p3[:, 1] - p3[:, 0], p3[:, 2] - p3[:, 0]), axis=1)
        # Undo the reader's V inversion once to match VS mad o1.zw, v7, tr3.
        uv3 = np.column_stack((uv3_raw[:, 0], 1.0 - uv3_raw[:, 1]))
        rgb = rotor_swatch(self.ns, mat, uv3_tris=uv3[tris], areas=areas)
        uv_key = (id(model), id(mat), start, len(xyz), uv3_raw.tobytes())
        return rgb, uv_key

    def plan_rotors(self, draws):
        """Evaluate rotor / ambakes_rotor draws over their transformed TEXCOORD3 triangles."""
        for model, mesh, mat in draws:
            rgb, uv_key = self._rotor_draw_rgb(model, mesh, mat)
            self.rotors[id(model), id(mesh)] = rgb
            if uv_key is not None:
                if uv_key in self._rotor_uvs and self._rotor_uvs[uv_key] != rgb:
                    self._rotor_uvs[uv_key] = _AMBIGUOUS_ROTOR
                else:
                    self._rotor_uvs[uv_key] = rgb

    def plan_cabin_badges(self, draws, extra=()):
        items = []
        shared = {}
        cache = {}

        def load(path):
            return fh4_calipers._load_dds_bytes(self.ns, path, cache)

        for model, mesh, mat in draws:
            try:
                # decals.cockpit_spec has zero Fresnel bias, unlike wheel_emblem.
                tile = fh4_badge_bake.bake_badge(mat, load, bias=0.0)
            except fh4_badge_bake.UnsupportedBadgeError:
                continue
            if (uv := _badge_uv(model, mesh, tile)) is not None:
                items.append((mesh, tile, uv))
        for mesh, tile, uv, share_key in extra:
            items.append((mesh, tile, uv))
            shared[id(mesh)] = share_key
        if items:
            self.cabin_art, self.cabin_routes = _pack_badges(items, shared=shared or None)

    def plan_cabin_emboss(self, draws):
        if not draws:
            return
        cache = {}

        def load(path):
            return fh4_calipers._load_dds_bytes(self.ns, path, cache)

        self.cabin_emboss = fh4_emboss.plan_cabin_emboss(draws, load)

    def _resolve_lamp_emission(self, mat, draws, rgb_cache, mask_cache):
        """Return (unit_chromaticity, rgb_alpha_override) from confirmed-static DXBC bindings."""
        shader = getattr(mat.params, "shader_name", None)
        fields = getattr(mat.params, "parameters", None)
        mode = emission_mode(shader, fields)
        if mode is None:
            return None, None
        tag = mode[0]
        if tag == "scalar":
            return mode[1], None
        if tag == "rgb_map":
            _, tex_key, tiling_key, uv_ch, mult_rgb = mode
            path = getattr(fields.get(tex_key), "path", None)
            tiling = _valid_tiling2(fields, tiling_key)
            rgb_lin = _decode_lens_rgb(self.ns, path, rgb_cache) if path and tiling is not None else None
            if rgb_lin is None:
                return None, None
            eff_rgb = rgb_lin * np.asarray(mult_rgb, dtype=np.float64) if mult_rgb is not None else rgb_lin
            alpha_plane = eff_rgb.max(axis=2)
            mean_rgb = _footprint_mean_rgb(draws, eff_rgb, tiling, channel=uv_ch)
            return unit_chromaticity(mean_rgb), ((tex_key, tiling_key, uv_ch), alpha_plane, tiling)
        if tag == "lbk_rgb":
            _, t6_key, add_t4, t4_key, t4_tiling_key, t4_ch = mode
            p6 = getattr(fields.get(t6_key), "path", None)
            rgb6 = _decode_lens_rgb(self.ns, p6, rgb_cache) if p6 else None
            if rgb6 is None:
                return None, None
            mean = np.asarray(rgb6.mean(axis=(0, 1)), dtype=np.float64)
            if add_t4:
                p4 = getattr(fields.get(t4_key), "path", None)
                t4_tiling = _valid_tiling2(fields, t4_tiling_key)
                rgb4 = _decode_lens_rgb(self.ns, p4, rgb_cache) if p4 and t4_tiling is not None else None
                if rgb4 is None:
                    return None, None
                m4 = _footprint_mean_rgb(draws, rgb4, t4_tiling, channel=t4_ch)
                if m4 is None:
                    return None, None
                mean = mean + np.asarray(m4, dtype=np.float64)
            return unit_chromaticity(mean), None
        if tag == "pattern_lerp":
            return _pattern_emit_chromaticity(self.ns, fields, draws, mode[1], mode[2], mask_cache), None
        return None, None

    def _lamp_colour_map(self, shader, fields, load, *, lens, mask_cache, rgb_cache):
        if lens and shader in PATTERN_GLASS_SHADERS:
            if not pattern_mask_active(shader, fields):
                return None
            c0 = valid_lens_tint(getattr(fields.get(PATTERN_TINT), "value", None))
            c1 = valid_lens_tint(getattr(fields.get(PATTERN_TINT_2), "value", None))
            path = getattr(fields.get(PATTERN_MASK), "path", None)
            if c0 is None or c1 is None or c0 == c1 or not path:
                return None
            mask_lin = _decode_pattern_mask_red(self.ns, path, mask_cache if mask_cache is not None else {})
            return ("lerp", mask_lin, c0, c1) if mask_lin is not None else None
        if lens and (
            shader in DIFFUSE_GLASS_SHADERS
            or (shader == MASK_TINT_GLASS and getattr(fields.get(MASK_TINT_ENABLED), "value", None) is True)
        ):
            key = DIFFUSE_GLASS_TINT if shader in DIFFUSE_GLASS_SHADERS else MASK_TINT_MAP
            path = getattr(fields.get(key), "path", None)
            rgb_lin = _decode_lens_rgb(self.ns, path, rgb_cache if rgb_cache is not None else {}) if path else None
            return ("rgb", rgb_lin) if rgb_lin is not None else None
        if (
            lens
            and getattr(fields.get(LENS_MASK_ENABLED), "value", False)
            and fields[LENS_MIN].value < 1
            and (mask := load(LENS_MASK, LENS_TILING))
        ):
            return (*mask, fields[GLASS_TINT].value, fields[LENS_MIN].value)
        if (
            (shader == "lighting_ch1normlitertint" or shader in LBK_SCALES)
            and getattr(fields.get(RTNT_SW), "value", False)
            and (texture := load(1284940182, 977636089))
        ):
            scale = fields[LBK_SCALES[shader]].value if shader in LBK_SCALES else (1, 1, 1)
            return (*texture, scale, None)
        return None

    def _lamp_maps(self, mat, *, lens, mask_cache=None, rgb_cache=None, rgb_alpha=None):
        fields = mat.params.parameters

        def load(texture, tiling):
            path = getattr(fields.get(texture), "path", None)
            if not path:
                return None
            scale = _valid_tiling2(fields, tiling)
            if scale is None:
                return None
            try:
                src = self.texture(path)
            except (KeyError, FileNotFoundError, NotImplementedError, TypeError, OSError, ValueError):
                return None
            return src, scale

        shader = mat.params.shader_name
        maps = []
        for key, scale, ch in _emission_maps(shader, fields):
            if rgb_alpha is not None and (key, scale, ch) == rgb_alpha[0]:
                maps.append(("lin_plane", rgb_alpha[1], rgb_alpha[2], ch))
            elif shader in METAL_EMISSIVE_SHADERS:
                path = getattr(fields.get(key), "path", None)
                tiling = _valid_tiling(fields, scale)
                cache = mask_cache if mask_cache is not None else {}
                plane = _decode_lens_mask_red(self.ns, path, cache) if path and tiling is not None else None
                if plane is not None:
                    maps.append(("lin_plane", plane, tiling, ch))
            elif m := load(key, scale):
                maps.append((*m, ch))
        colour_map = self._lamp_colour_map(shader, fields, load, lens=lens, mask_cache=mask_cache, rgb_cache=rgb_cache)
        return maps, colour_map

    def _lamp_lens_rgb(self, mat, rgb_cache):
        """Fallback sRGB transmission tint for an active EMITTING_LENS cell."""
        shader = mat.params.shader_name
        fields = mat.params.parameters
        if shader in PATTERN_GLASS_SHADERS:
            c0 = valid_lens_tint(getattr(fields.get(PATTERN_TINT), "value", None))
            return srgb_tint_rgb(c0) if c0 is not None else None
        if shader == "lighting_gls_ch2norm_ch1patternmask":
            c0 = valid_lens_tint(getattr(fields.get(RIDGED_TINT), "value", None))
            return srgb_tint_rgb(c0) if c0 is not None else None
        if shader == MASK_TINT_GLASS:
            use_map = getattr(fields.get(MASK_TINT_ENABLED), "value", None)
            if use_map is False:
                c0 = valid_lens_tint(getattr(fields.get(RIDGED_TINT), "value", None))
                return srgb_tint_rgb(c0) if c0 is not None else None
            if use_map is True:
                path = getattr(fields.get(MASK_TINT_MAP), "path", None)
                rgb_lin = _decode_lens_rgb(self.ns, path, rgb_cache) if path else None
                if rgb_lin is not None:
                    return srgb_tint_rgb(tuple(float(x) for x in rgb_lin.mean(axis=(0, 1))))
            return None
        if shader in DIFFUSE_GLASS_SHADERS:
            path = getattr(fields.get(DIFFUSE_GLASS_TINT), "path", None)
            rgb_lin = _decode_lens_rgb(self.ns, path, rgb_cache) if path else None
            if rgb_lin is not None:
                return srgb_tint_rgb(tuple(float(x) for x in rgb_lin.mean(axis=(0, 1))))
            return None
        return swatch(self.ns, mat, texture_fallback=True)

    def has_passive_lens(self, model, mesh) -> bool:
        key = (id(model), id(mesh))
        return key in self.passive_lens_solids or key in self.passive_lens_cells

    @staticmethod
    def _is_trim_or_ps_black(kind: str, name: str, fallback) -> bool:
        return fallback == "dsf_trim_art" or (
            fallback == "black_glass" and kind in ("PrimaryLights", "SecondaryLights") and name == "blackglass"
        )

    def _eligible_illuminating_mask(self, kind, part, name, mat, fields):
        if not fh4_lamps.glass_emission_zero(fields):
            return None
        if zero_emission_lens(kind, part, mat, self) or constant_transmission(fields, self):
            return None
        if not lamp_cover(kind, part) and not self._is_trim_or_ps_black(kind, name, _slot_role(kind, part, name, mat)):
            return None
        tint = valid_lens_tint(getattr(fields.get(GLASS_TINT), "value", None))
        lmin = valid_lens_min(fields)
        tiling = valid_lens_tiling(fields)
        path = getattr(fields.get(LENS_MASK), "path", None)
        if tint is None or lmin is None or tiling is None or not isinstance(path, str) or not path:
            return None
        return "mask", path, tint, lmin, tiling

    def _eligible_knockout_mask(self, kind, part, name, mat, fields):
        if not _knockout_assembly(kind, part) or not self._is_trim_or_ps_black(
            kind, name, _slot_role(kind, part, name, mat)
        ):
            return None
        if any(k in fields for k in _KNOCKOUT_FORBIDDEN_KEYS):
            return None
        tint = valid_lens_tint(getattr(fields.get(GLASS_TINT), "value", None))
        cov_path = getattr(fields.get(ALPHA_KNOCKOUT_COV_MAP), "path", None)
        cov_tiling = valid_tiling_vec(fields, ALPHA_KNOCKOUT_COV_TILING)
        if tint is None or not isinstance(cov_path, str) or not cov_path or cov_tiling is None:
            return None
        if mat.params.shader_name == ALPHA_KNOCKOUT_UPDATED:
            op_en = getattr(fields.get(ALPHA_KNOCKOUT_OP_MAP_ENABLED), "value", None)
            if not isinstance(op_en, bool):
                return None
            if op_en:
                op_path = getattr(fields.get(ALPHA_KNOCKOUT_OP_MAP), "path", None)
                op_tiling = valid_tiling_vec(fields, ALPHA_KNOCKOUT_OP_TILING)
                if not isinstance(op_path, str) or not op_path or op_tiling is None:
                    return None
                return "knockout", cov_path, cov_tiling, tint, None, op_path, op_tiling
        op_scalar = valid_knockout_opacity(fields)
        if op_scalar is None:
            return None
        return "knockout", cov_path, cov_tiling, tint, op_scalar, None, None

    def _eligible_passive_mask(self, kind, part, mat):
        k = part_type(kind)
        name = mat.name.lower().split("|")[0]
        if _pre_lens_role(k, part, name, mat, self) is not CHECK_LENS:
            return None
        shader = mat.params.shader_name
        fields = mat.params.parameters
        if shader in ALPHA_KNOCKOUT_SHADERS:
            return self._eligible_knockout_mask(k, part, name, mat, fields)
        if fh4_lamps.LIGHT_OFFSET in fields or not _valid_lens_opacity(shader, fields):
            return None
        if shader in ILLUMINATING_GLASS:
            return self._eligible_illuminating_mask(k, part, name, mat, fields)
        if not self._is_trim_or_ps_black(k, name, _slot_role(k, part, name, mat)):
            return None
        if shader in PATTERN_GLASS_SHADERS:
            if not fh4_lamps.pattern_emission_zero(fields) or not pattern_mask_active(shader, fields):
                return None
            c0 = valid_lens_tint(getattr(fields.get(PATTERN_TINT), "value", None))
            c1 = valid_lens_tint(getattr(fields.get(PATTERN_TINT_2), "value", None))
            path = getattr(fields.get(PATTERN_MASK), "path", None)
            if c0 is None or c1 is None or c0 == c1 or not isinstance(path, str) or not path:
                return None
            return "lerp", path, c0, c1
        if shader in DIFFUSE_GLASS_SHADERS or shader == MASK_TINT_GLASS:
            if not fh4_lamps.lit_glass_emission_zero(fields):
                return None
            if shader == MASK_TINT_GLASS and getattr(fields.get(MASK_TINT_ENABLED), "value", None) is not True:
                return None
            tex_key = DIFFUSE_GLASS_TINT if shader in DIFFUSE_GLASS_SHADERS else MASK_TINT_MAP
            path = getattr(fields.get(tex_key), "path", None)
            return ("rgb", path) if isinstance(path, str) and path else None
        return None

    def _classify_knockout_candidate(self, spec, model, mesh, mask_cache, varying):
        _, cov_path, cov_tiling, tint, op_scalar, op_path, op_tiling = spec
        cov_plane = _decode_lens_mask_red(self.ns, cov_path, mask_cache)
        if cov_plane is None:
            return
        op_plane = _decode_lens_mask_red(self.ns, op_path, mask_cache) if op_path is not None else None
        if op_path is not None and op_plane is None:
            return
        stats = _knockout_region_stats(model, mesh, cov_plane, cov_tiling, tint, op_scalar, op_plane, op_tiling)
        if stats is None:
            return
        if stats[0] == "solid":
            self.passive_lens_solids[id(model), id(mesh)] = stats[1]
            return
        vkey = (
            "knockout",
            cov_path.replace("\\", "/").casefold(),
            cov_tiling,
            tint,
            op_scalar,
            op_path.replace("\\", "/").casefold() if op_path is not None else None,
            op_tiling,
        )
        varying[vkey].append((model, mesh, (cov_plane, op_plane)))

    def _classify_passive_candidate(self, spec, model, mesh, mask_cache, rgb_cache, varying):
        mode = spec[0]
        if mode == "knockout":
            self._classify_knockout_candidate(spec, model, mesh, mask_cache, varying)
        elif mode == "mask":
            _, path, tint, lmin, tiling = spec
            plane = _decode_lens_mask_red(self.ns, path, mask_cache)
            stats = _mask_region_stats(model, mesh, plane, tiling, tint, lmin) if plane is not None else None
            if stats is None:
                return
            spread, mean_scale = stats
            if spread <= 1:
                self.passive_lens_solids[id(model), id(mesh)] = srgb_tint_rgb(tint, mean_scale)
            else:
                varying["mask", path.replace("\\", "/").casefold(), tint, lmin, tiling].append((model, mesh, plane))
        elif mode == "lerp":
            _, path, c0, c1 = spec
            plane = _decode_pattern_mask_red(self.ns, path, mask_cache)
            stats = _pattern_region_stats(model, mesh, plane, c0, c1) if plane is not None else None
            if stats is None:
                return
            spread, mean_rgb = stats
            if spread <= 1:
                self.passive_lens_solids[id(model), id(mesh)] = mean_rgb
            else:
                varying["lerp", path.replace("\\", "/").casefold(), c0, c1].append((model, mesh, plane))
        elif mode == "rgb":
            _, path = spec
            plane = _decode_lens_rgb(self.ns, path, rgb_cache)
            stats = _rgb_region_stats(model, mesh, plane) if plane is not None else None
            if stats is None:
                return
            spread, mean_rgb = stats
            if spread <= 1:
                self.passive_lens_solids[id(model), id(mesh)] = mean_rgb
            else:
                varying["rgb", path.replace("\\", "/").casefold()].append((model, mesh, plane))

    def plan_passive_lenses(self, candidates):
        """Classify masked/textured passive B1, B2, and B3 draws into solid swatches and Lights cells."""
        if not candidates:
            return []
        mask_cache: dict[str, np.ndarray | None] = {}
        rgb_cache: dict[str, np.ndarray | None] = {}
        varying = defaultdict(list)
        for kind, part, model, mesh, mat in candidates:
            spec = self._eligible_passive_mask(kind, part, mat)
            if spec is not None:
                self._classify_passive_candidate(spec, model, mesh, mask_cache, rgb_cache, varying)
        groups = []
        for key, items in varying.items():
            mode = key[0]
            if mode == "knockout":
                cov_plane, op_plane = items[0][2]
                cov_tiling = key[2]
                op_tiling = key[6]
                eff_size = np.maximum(
                    np.ceil(np.asarray((cov_plane.shape[1], cov_plane.shape[0])) * np.abs(cov_tiling)), 1
                )
                if op_plane is not None:
                    op_eff = np.maximum(
                        np.ceil(np.asarray((op_plane.shape[1], op_plane.shape[0])) * np.abs(op_tiling)), 1
                    )
                    eff_size = np.maximum(eff_size, op_eff)
                for cluster in _cluster_passive_draws([(m, mesh) for m, mesh, _ in items], eff_size):
                    groups.append(("knockout", cluster, cov_plane, cov_tiling, key[3], key[4], op_plane, op_tiling))
                continue
            plane = items[0][2]
            src_size = (plane.shape[1], plane.shape[0])
            tiling = key[4] if mode == "mask" else (1.0, 1.0)
            eff_size = np.maximum(np.ceil(np.asarray(src_size) * np.abs(tiling)), 1)
            for cluster in _cluster_passive_draws([(m, mesh) for m, mesh, _ in items], eff_size):
                if mode == "mask":
                    groups.append(("mask", cluster, plane, tiling, key[2], key[3]))
                elif mode == "lerp":
                    groups.append(("lerp", cluster, plane, key[2], key[3]))
                else:
                    groups.append(("rgb", cluster, plane))
        return groups

    def _fit_passive_spec(self, group, pos, cell_size):
        mode = group[0]
        draws, plane = group[1], group[2]
        tiling = group[3] if mode in ("mask", "knockout") else (1.0, 1.0)
        src_size = (plane.shape[1], plane.shape[0])
        eff_size = np.maximum(np.ceil(np.asarray(src_size) * np.abs(tiling)), 1)
        if mode == "knockout" and group[6] is not None:
            op_plane, op_tiling = group[6], group[7]
            op_eff = np.maximum(np.ceil(np.asarray((op_plane.shape[1], op_plane.shape[0])) * np.abs(op_tiling)), 1)
            eff_size = np.maximum(eff_size, op_eff)
        fit = _surface_window(draws, eff_size, (1, 1), cell_size) or _uv_window(draws, eff_size, (1, 1), cell_size)
        if fit is None:
            if mode != "knockout":
                return
            image = _knockout_fallback_image(plane, tiling, group[4], group[5], group[6], group[7], draws, cell_size)
            self.lamp_images[pos] = image
            for model, mesh in draws:
                self.passive_lens_cells[id(model), id(mesh)] = None, pos, image.size
            return
        window = fit[0]
        if mode == "mask":
            image = _passive_lens_image(window, plane, tiling, group[4], group[5])
        elif mode == "lerp":
            image = _pattern_lens_image(window, plane, group[3], group[4])
        elif mode == "knockout":
            image = _knockout_lens_image(window, plane, tiling, group[4], group[5], group[6], group[7])
        else:
            image = _rgb_lens_image(window, plane)
        self.lamp_images[pos] = image
        for model, mesh in draws:
            self.passive_lens_cells[id(model), id(mesh)] = window, pos, image.size

    def _fit_passive_group(self, draws, red_lin, tiling, tint, lmin, pos, cell_size):
        self._fit_passive_spec(("mask", draws, red_lin, tiling, tint, lmin), pos, cell_size)

    def _b2_lamp_alpha(self, mat, draws, size_terms, mask_cache):
        shader = mat.params.shader_name
        fields = mat.params.parameters
        p28 = getattr(fields.get(PATTERN_MASK), "path", None)
        mask_lin = _decode_pattern_mask_red(self.ns, p28, mask_cache) if p28 else None
        if mask_lin is None:
            return None
        size_terms.append(np.asarray((mask_lin.shape[1], mask_lin.shape[0]), dtype=float))
        if shader != "lighting_gls_2ch2maps_ch1lerp" and getattr(fields.get(71343150), "value", None) is True:
            p26 = getattr(fields.get(1494378059), "path", None)
            plane26 = _decode_pattern_mask_red(self.ns, p26, mask_cache) if p26 else None
            if plane26 is not None:
                size_terms.append(np.asarray((plane26.shape[1], plane26.shape[0]), dtype=float))

        def eval_alpha(win):
            return _b2_emission_alpha(win, draws, self.ns, shader, fields, mask_lin, mask_cache)

        return eval_alpha

    def plan_lamps(self, lamps, passive_groups=()):
        # The lights sheet can reuse the 2048 x 1024 gauge rectangle. Keep
        # source repeats and padding in each cell, including across UV seams.
        total = len(lamps) + len(passive_groups)
        if not total:
            return
        _, _, _, w, h = ART["gayge_001"]
        columns = math.ceil(math.sqrt(total * w / h))
        cw, ch = w // columns, h // math.ceil(total / columns)
        mask_cache: dict[str, np.ndarray | None] = {}
        rgb_cache: dict[str, np.ndarray | None] = {}
        for i, (key, group) in enumerate(lamps.items()):
            mat = group[0][2]
            lens = any(entry[3] for entry in group)
            active = any(entry[4] if len(entry) >= 5 else True for entry in group)
            x, y = (i % columns) * cw, (i // columns) * ch
            # Use the shader's constant F0 branch if T7/T8 is missing or the
            # UV window cannot fit. A fitted colour map replaces RGB below.
            rgb = (
                self._lamp_lens_rgb(mat, rgb_cache)
                if (lens or mat.params.shader_name in PATTERN_GLASS_SHADERS)
                else swatch(self.ns, mat, texture_fallback=True, lamp=True)
            )
            if rgb is None:
                continue
            draws = [(entry[0], entry[1]) for entry in group]
            uv_ch = 1 if (not lens and mat.params.shader_name in METAL_EMISSIVE_CH2_SHADERS) else 0
            chroma, rgb_alpha = (
                self._resolve_lamp_emission(mat, draws, rgb_cache, mask_cache) if active else (None, None)
            )
            maps, colour_map = self._lamp_maps(
                mat, lens=lens, mask_cache=mask_cache, rgb_cache=rgb_cache, rgb_alpha=rgb_alpha
            )
            size_terms = [
                np.asarray((item[1].shape[1], item[1].shape[0]), dtype=float) * np.abs(item[2])
                if item[0] == "lin_plane"
                else np.asarray(item[0].size) * np.abs(item[1])
                for item in maps
            ]
            if colour_map:
                if colour_map[0] in ("rgb", "lerp"):
                    plane = colour_map[1]
                    size_terms.append(np.asarray((plane.shape[1], plane.shape[0]), dtype=float))
                else:
                    size_terms.append(np.asarray(colour_map[0].size) * np.abs(colour_map[1]))
            b2_alpha = (
                self._b2_lamp_alpha(mat, draws, size_terms, mask_cache)
                if mat.params.shader_name in PATTERN_GLASS_SHADERS
                else None
            )
            size = np.ceil(np.max(size_terms, axis=0)) if size_terms else None
            fit = (
                _surface_window(draws, np.maximum(size, 1), (1, 1), (cw, ch), channel=uv_ch)
                if size is not None
                else None
            )
            if fit is None and (lens or uv_ch != 0) and size is not None and all(hasattr(m, "uvs") for m, _ in draws):
                fit = _uv_window(draws, np.maximum(size, 1), (1, 1), (cw, ch), channel=uv_ch)
            if fit:
                window = fit[0]
                image = _lamp_image(window, rgb, maps, colour_map, draws, b2_alpha=b2_alpha, cell_channel=uv_ch)
            else:
                window = None
                image = _lamp_fallback_image(
                    mat.params.shader_name,
                    rgb,
                    maps,
                    draws,
                    (cw, ch),
                    emissive_disabled=(
                        mat.params.shader_name in METAL_EMISSIVE_SHADERS
                        and getattr(mat.params.parameters.get(fh4_lamps.EMISSIVE_ENABLED), "value", None) is False
                    ),
                )
            self.lamp_cells[key] = window, (x, y), image.size
            if uv_ch:
                self.lamp_uv_channels[key] = uv_ch
            self.lamp_images[x, y] = image
            if not lens and (pbr := backing_pbr(mat.params)) is not None:
                self.backings.append((x / SIZE, y / SIZE, (x + cw) / SIZE, (y + ch) / SIZE, pbr))
            if active and chroma is not None:
                self.emissions.append((x / SIZE, y / SIZE, (x + cw) / SIZE, (y + ch) / SIZE, chroma))
        for offset, group in enumerate(passive_groups):
            idx = len(lamps) + offset
            pos = (idx % columns) * cw, (idx // columns) * ch
            self._fit_passive_spec(group, pos, (cw, ch))

    def _collect_art(self, model, mesh, mat, driver, name, labels, paths, surfaces, cache) -> None:
        if self._collect_interior_label(model, mesh, mat, driver, name, labels, paths, cache):
            return
        if name in ART and (param := mat.params.parameters.get(ART[name][0])):
            if ART[name][0] == OPACITY:
                if art_opacity_state(mat, self) == "cutout":
                    paths[name].add((param.path.casefold(), swatch(self.ns, mat)))
            else:
                paths[name].add((param.path.casefold(), None))
        elif name != "gayge_001" and (binding := fh4_forzavista.driving_binding(mat)):
            surfaces[binding].append((model, mesh, mat))

    def _collect_interior_label(self, model, mesh, mat, driver, name, labels, paths, cache) -> bool:
        binding = interior_label_binding(mesh, mat)
        if binding is None:
            return False
        path, tiling = binding
        key = path.casefold()
        if key not in cache:
            tex = _load_texture(self.ns, path)
            cache[key] = _decode_label_t17(tex.buffer if tex is not None else None)
        rgba = cache[key]
        if rgba is None:
            return False
        if name in ART and ART[name][0] == OPACITY and OPACITY in mat.params.parameters:
            # Active t17 replaces inactive t16 (OPACITY) on named ART slots.
            art_key = key if tiling == (1.0, 1.0) else f"{key}@{tiling[0]:g}x{tiling[1]:g}"
            paths[name].add((art_key, None))
            self.label_art[id(mat)] = (art_key, Image.fromarray(rgba), tiling, None, None)
        labels.append((model, mesh, mat, driver, name, key, tiling, rgba))
        return True

    def _opaque_label_count(self, labels) -> int:
        return len(
            {
                (key, tiling)
                for _, _, mat, _, _, key, tiling, rgba in labels
                if id(mat) not in self.label_art and not (rgba[..., 3] < 128).any()
            }
        )

    def plan_interior_labels(self, labels, cells):
        """Route active t17 RGBA labels: DriverEye cutouts to cabin_art, opaque to interior."""
        if not labels:
            return []
        cabin_items = []
        opaque = defaultdict(list)
        art_groups = defaultdict(list)
        tiles = {}
        for model, mesh, mat, driver, name, key, tiling, rgba in labels:
            is_art = id(mat) in self.label_art
            if is_art:
                art_groups[name, self.label_art[id(mat)][0], tiling].append((model, mesh, mat))
            is_cutout = bool((rgba[..., 3] < 128).any())
            if not is_cutout:
                if not is_art:
                    opaque[key, tiling].append((model, mesh, mat, rgba))
                continue
            if not is_art:
                # Never promote alpha-bearing draws to exterior geometric cutouts
                # (decals.prepare_body); supply t17's opaque linear mean for exterior.
                self.surface_solids[id(mat)] = _label_mean_rgb(rgba, cutout=True)
            if driver and name != "rivet_003":
                tile = tiles.get((key, tiling))
                if tile is None:
                    tile = fh4_badge_bake.BadgeBake(rgba, tiling, True, False)
                    tiles[key, tiling] = tile
                if (uv := _badge_uv(model, mesh, tile)) is not None:
                    cabin_items.append((mesh, tile, uv, key))
        self._plan_label_art(art_groups)
        self._plan_opaque_labels(opaque, cells)
        return cabin_items

    def _plan_label_art(self, art_groups):
        """Bake periodic LinearWrap windows for named ART label slots inside an ALIGN moat."""
        for (name, art_key, tiling), group in art_groups.items():
            _, ax, ay, aw, ah = ART[name]
            slot = self.paths.setdefault((name, art_key, None), sum(n == name for n, _, _ in self.paths))
            total = self.counts[name] or 1
            if slot >= total:
                continue
            columns = math.ceil(math.sqrt(total))
            sw, sh = aw // columns, ah // math.ceil(total / columns)
            inset = _inset_cell((ax + slot % columns * sw, ay + slot // columns * sh, sw, sh))
            if inset is None:
                continue
            ix, iy, iw, ih = inset
            image = self.label_art[id(group[0][2])][1]
            draws = [(model, mesh) for model, mesh, _ in group]
            fit = _surface_window(draws, image.size, tiling, (iw, ih)) or _uv_window(
                draws, image.size, tiling, (iw, ih)
            )
            if fit is None:
                continue
            window, scale = fit
            scaled = tuple(int(v) for v in scale)
            self.images[ix, iy] = window.repeat(image.resize(scaled, Image.Resampling.LANCZOS))
            for _, _, mat in group:
                self.label_art[id(mat)] = (art_key, image, tiling, window, (ix, iy))

    def _plan_opaque_labels(self, opaque, cells):
        if not opaque:
            return
        pool = list(cells)
        while pool and len(pool) < len(opaque):
            cell = max(pool, key=lambda c: c[2] * c[3])
            pool.remove(cell)
            x, y, w, h = cell
            if w >= h:
                pool.extend(((x, y, w // 2, h), (x + w // 2, y, w // 2, h)))
            else:
                pool.extend(((x, y, w, h // 2), (x, y + h // 2, w, h // 2)))
        for (_, tiling), group in opaque.items():
            rgba = group[0][3].copy()
            rgba[..., 3] = 255  # Opaque interior art must never trigger NODAMAGE _paint_through.
            image = Image.fromarray(rgba)
            draws = [(model, mesh) for model, mesh, _, _ in group]
            # Keep an ALIGN (4 px) transparent moat (> cutout.MASK_MARGIN = 2 px)
            # so opaque labels never bleed alpha into adjacent badge/symbol ART cells.
            inset_map = {inset: raw for raw in pool if (inset := _inset_cell(raw)) is not None}
            fit = _surface_fit(list(inset_map), draws, image.size, tiling)
            if fit is None:
                rgb = _label_mean_rgb(rgba, cutout=False)
                for _, _, mat, _ in group:
                    self.surface_solids[id(mat)] = rgb
                continue
            inset_cell, window, size = fit
            pool.remove(inset_map[inset_cell])
            pos = inset_cell[:2]
            scaled = tuple(int(v) for v in size)
            self.images[pos] = window.repeat(image.resize(scaled, Image.Resampling.LANCZOS))
            for _, _, mat, _ in group:
                self.surfaces[id(mat)] = window, pos

    def plan_surfaces(self, surfaces, paths, *, reserve=0):
        cells = _surface_cells(paths, len(surfaces) + reserve)
        cache = {}
        # Prefer native resolution for the engine photo and the symbol cutouts.
        for binding in sorted(surfaces, key=lambda key: key[0] == "undercarriage"):
            group = surfaces[binding]
            sheet = fh4_forzavista.driving_sheet(self.ns, group[0][2], cache)
            if sheet is None:
                continue
            rgba, tiling = sheet
            image = Image.fromarray(rgba)
            draws = [(model, mesh) for model, mesh, _ in group]
            fit = _surface_fit(cells, draws, image.size, tiling)
            if fit is None and binding[0] == "undercarriage":
                # Some LODs span thousands of periods, even at one texel
                # per repeat. Keep a window for the other draws sharing the
                # binding and use the linear 1x1 mip outside it.
                linear = np.array([paint.srgb_to_linear(i / 255) for i in range(256)])
                mean = linear[rgba[:, :, :3]].mean(axis=(0, 1))
                rgb = tuple(round(paint.linear_to_srgb(c) * 255) for c in mean)
                for _, _, mat in group:
                    self.surface_solids[id(mat)] = rgb
                bounded = [d for d in draws if any(joint_gauge_window([d], tiling, c[2:]) for c in cells)]
                fit = _surface_fit(cells, bounded, image.size, tiling)
            if fit is None:
                continue
            cell, window, size = fit
            cells.remove(cell)
            pos = cell[:2]
            self.images[pos] = window.repeat(image.resize(size, Image.Resampling.LANCZOS))
            for _, _, mat in group:
                self.surfaces[id(mat)] = window, pos
        return cells

    def plan_shift_patterns(self, patterns, paths):
        for path, draws in patterns.items():
            texture = _load_texture(self.ns, path)
            if texture is None:
                continue
            data = texture.buffer
            # DDS_HEADER_DXT10.dxgiFormat = BC7_UNORM_SRGB. Pillow returns
            # the encoded RGB bytes and linear alpha, ready for DSF's sRGB read.
            if data[:4] != b"DDS " or data[84:88] != b"DX10" or data[128:132] != struct.pack("<I", 99):
                continue
            height, width = struct.unpack_from("<II", data, 12)
            if not width or not height or len(data) < 148 + ((width + 3) // 4) * ((height + 3) // 4) * 16:
                continue  # Complete base level, 16 bytes per 4x4 BC7 block.
            image = Image.open(io.BytesIO(data))
            # Borrow only unused symbol cells, smallest first. One native
            # periodic window per binding, shared only by the selected meshes.
            for name in ("int_symbolscustom_001", "symbols_embossed"):
                if name in paths:
                    continue
                _, x, y, w, h = ART[name]
                window = joint_gauge_window(draws, image.size, (w, h))
                if window is not None:
                    self.images[x, y] = window.repeat(image)
                    paths[name].add((path.casefold(), None))
                    for _, mesh in draws:
                        self.shift_patterns[id(mesh)] = (window, (x, y))
                    break

    @staticmethod
    def _gauge_path(mesh, mat):
        fields = mat.params.parameters
        path = getattr(fields.get(DIFFUSE), "path", None)
        # CarLightScenario binds DIFFUSE at t16 (int_gauges), t17 (normal)
        # or t18 (lerp), all with this tiling key. See fh4-dials.md, Part 3.
        if not path or getattr(fields.get(1972415244), "value", None) != (1, 1):
            return None
        if mat.params.shader_name == "gauges_diffemissivelerp":
            # CBMP bytes 144 and 164 select the diffuse and opacity maps.
            if (
                mesh.render_pass != 0x11
                or getattr(fields.get(83425786), "value", None) is not True
                or getattr(fields.get(2797540840), "value", None) is not False
            ):
                return None
        elif mesh.render_pass != 0x38:
            return None
        if mat.name.lower().split("|")[0] in ART:
            return None  # The draw already has a different allocation.
        return path

    def _gauge_source(self, mesh, mat, cache):
        path = self._gauge_path(mesh, mat)
        fields = mat.params.parameters
        # int_gauges CBMP byte 48 selects Offset_EngineStart. t17 uses
        # its own tiling at byte 24 (research/fh4-dials.md, Part 4B).
        if (
            path
            and mat.params.shader_name == "int_gauges"
            and getattr(fields.get(423718142), "value", None) == 12
            and getattr(fields.get(1447328092), "value", None) == (1, 1)
            and (lit := getattr(fields.get(3930519298), "path", None))
            and (mask := _load_texture(self.ns, path, cache)) is not None
            and black_mask(mask.buffer)
        ):
            return lit, True
        return path, False

    def _resolve_gauge_group(self, draws, size, cache):
        from dsfforza.convert.fh4_dials import resolve_shared_face

        by_path = defaultdict(list)
        paths_for = []
        for model, mesh, mat in draws:
            path, engine_start = self._gauge_source(mesh, mat, cache)
            if path is None:
                return None, None
            key = path.casefold(), engine_start
            by_path[key].append((model, mesh))
            paths_for.append((model, mesh, path, key))
        decoded = {}
        for key, group_draws in by_path.items():
            raw_path = next(p for _, _, p, k in paths_for if k == key)
            image = gauge_face(self.ns, raw_path, size, draws=group_draws, cache=cache, engine_start=key[1])
            if image is None:
                return None, None
            if key[1] and joint_gauge_window(group_draws, image.size, size) is None:
                return None, None
            decoded[key] = (image, raw_path)
        if len(decoded) == 1:
            return next(iter(decoded.values()))
        entries = [
            (model, mesh, decoded[key][0], getattr(cache.get(key[0]), "guid", None))
            for model, mesh, _, key in paths_for
        ]
        chosen = resolve_shared_face(entries)
        if chosen is None:
            return None, None
        chosen_path = next(p for im, p in decoded.values() if im is chosen)
        return chosen, chosen_path

    def _gauge_group_window(self, draws, image_size, capacity):
        if all(inset_lens_uv(model, mesh, image_size) for model, mesh, _ in draws):
            return None, True
        window = joint_gauge_window([(model, mesh) for model, mesh, _ in draws], image_size, capacity)
        return window, window is not None

    def _split_gauge_windows(self, group, image, distinct, cache, first=None):
        # Even inset faces need the complete PAD + ALIGN footprint when
        # another image borders them. Each window already fits both axes.
        _, x, y, width, height = ART["gayge_001"]
        capacity = (width, height)
        if first is None:
            first = joint_gauge_window([(m, mesh) for m, mesh, _ in group], image.size, capacity)
        if first is None:
            return None
        for draws in distinct:
            second_image, _ = self._resolve_gauge_group(draws, capacity, cache)
            if second_image is None:
                continue
            second = joint_gauge_window([(m, mesh) for m, mesh, _ in draws], second_image.size, capacity)
            if second is None:
                continue
            w, h = first.size
            if w + second.size[0] <= width:
                pos = (x + w, y)
            elif h + second.size[1] <= height:
                pos = (x, y + h)
            else:
                continue
            return [(group, image, first, (x, y)), (draws, second_image, second, pos)]
        return None

    def _overflow_gauges(self, primary, secondary, paths, image, capacity, cache):
        if len(primary) != 1 or primary[0][2].params.shader_name != "int_gauges":
            return None
        model, mesh, mat = primary[0]
        face = PrivateGauge.from_overflow(model, mesh, image, capacity)
        if "gayge_001" not in paths:
            self.private_gauge = face
            return None
        if not face or not gauge_art(mat) or not secondary:
            return None
        # Keep all draws of the same source together, even an invalid
        # pass that must veto the whole group in _resolve_gauge_group.
        distinct = defaultdict(list)
        for draw in secondary:
            if path := getattr(draw[2].params.parameters.get(DIFFUSE), "path", None):
                distinct[path.casefold()].append(draw)
        # A private DDS would cost two extra textures. Only replace the
        # legacy slot if the periodic face and new artwork fit together.
        first = face.sheet_window(model, capacity)
        if first is None:
            return None
        return self._split_gauge_windows(primary, image, distinct.values(), cache, first)

    def plan_gauges(self, gauges, auxiliary, paths, doors=()):
        capacity = ART["gayge_001"][3:]
        cache = {}
        primary_ids = {id(mat) for _, _, mat in gauges}
        primary = [*gauges, *(d for d in auxiliary if id(d[2]) in primary_ids)] if gauges else list(auxiliary)
        secondary = [d for d in auxiliary if id(d[2]) not in primary_ids] if gauges else []
        image, chosen_path = self._resolve_gauge_group(primary, capacity, cache)
        if image is None:
            return
        window, ok = self._gauge_group_window(primary, image.size, capacity)
        if ok:
            placements, chosen_path = self._shared_gauges(
                primary, secondary, image, chosen_path, window, capacity, cache
            )
        elif gauges:
            placements = self._overflow_gauges(primary, [*secondary, *doors], paths, image, capacity, cache)
        else:
            return
        if not placements:
            return
        legacy = {id(mat) for _, _, mat in (*gauges, *auxiliary) if gauge_art(mat)}
        chosen_ids = {id(mat) for draws, *_ in placements for _, _, mat in draws}
        if legacy and (not legacy <= chosen_ids or len(chosen_ids) <= len(legacy)):
            return
        for draws, source, window, pos in placements:
            self.images[pos] = source if window is None else window.repeat(source)
            for _, _, mat in draws:
                self.printed_gauges[id(mat)] = mat
                self.printed_gauge_placements[id(mat)] = window, pos
        paths["gayge_001"] = {(chosen_path.casefold(), None)}

    def _shared_gauges(self, primary, secondary, image, chosen_path, window, capacity, cache):
        group = list(primary)
        by_mat = defaultdict(list)
        for draw in secondary:
            by_mat[id(draw[2])].append(draw)
        distinct = defaultdict(list)
        for mat_draws in by_mat.values():
            trial = [*group, *mat_draws]
            trial_image, trial_path = self._resolve_gauge_group(trial, capacity, cache)
            if trial_image is None:
                # A second source can itself be shared by multiple materials.
                _, mesh, mat = mat_draws[0]
                path = self._gauge_path(mesh, mat)
                if path:
                    distinct[path.casefold()].extend(mat_draws)
                continue
            trial_window, trial_ok = self._gauge_group_window(trial, trial_image.size, capacity)
            if not trial_ok:
                continue
            group, image, chosen_path, window = trial, trial_image, trial_path, trial_window
        placements = self._split_gauge_windows(group, image, distinct.values(), cache) if distinct else None
        return placements or [(group, image, window, ART["gayge_001"][1:3])], chosen_path

    def plan_dial_alpha(self, draws, paths, *, other_gayge=False):
        """Route uncovered alpha-cutout int_gauges overlays to kind-1 z_gauge_emissive_alpha (#986).

        When gayge_001 is vacant and the padded periodic window fits inside an
        ALIGN (4 px) transparent moat, place it in gayge_001 so decals.plan_cockpit
        shares fm.INTERIOR's FORZA_Decal_LOD1 DXT5 sheet. Oversized 1024^2 overlays
        and draws on cars whose gayge_001 is already occupied carry a dedicated
        DialAlphaSheet packed by decals.plan_cockpit's wrapped layout.
        """
        from dsfforza.convert.dsf_materials import PAINT_THROUGH_ALPHA

        by_path = defaultdict(list)
        raw_paths = {}
        for model, mesh, mat in draws:
            if (
                getattr(model, "process_mesh", None) is None
                or getattr(mat.params, "shader_name", None) != "int_gauges"
                or id(mat) in self.printed_gauges
                or gauge_art(mat)
                or (self.private_gauge is not None and mesh is self.private_gauge.mesh)
                or mat.name.lower().split("|")[0] == "gayge_001"
            ):
                continue
            path = self._gauge_path(mesh, mat)
            if path is None:
                continue
            key = path.casefold()
            raw_paths.setdefault(key, path)
            by_path[key].append((model, mesh, mat))
        if not by_path:
            return
        cache = {}
        gayge_free = (
            not other_gayge and "gayge_001" not in paths and not self.printed_gauges and self.private_gauge is None
        )
        inset = _inset_cell(ART["gayge_001"][1:])
        for key, group in by_path.items():
            tex = _load_texture(self.ns, raw_paths[key], cache)
            if tex is None:
                continue
            decoded = decode_face_alpha_image(tex.buffer, (SIZE, SIZE))
            if decoded is None:
                continue
            image, alpha = decoded
            admitted = [(m, mesh) for m, mesh, _ in group if footprint_cutout(alpha, [(m, mesh)], PAINT_THROUGH_ALPHA)]
            if not admitted:
                continue
            if gayge_free and inset is not None:
                window = joint_gauge_window(admitted, image.size, inset[2:])
                if window is not None:
                    pos = inset[:2]
                    self.images[pos] = window.repeat(image)
                    paths["gayge_001"] = {(key, None)}
                    gayge_free = False
                    for model, mesh in admitted:
                        self.dial_alpha_cells[id(model), id(mesh)] = (window, pos)
                    continue
            sheet = DialAlphaSheet(key, np.asarray(image, dtype=np.uint8).copy())
            for model, mesh in admitted:
                self.dial_alpha_sheets[id(model), id(mesh)] = sheet

    def plan_lenses(self, existing, candidates, trim_filters, black_filters):
        fits = set()
        wrapped = set()
        for key, draws in candidates.items():
            size = self.bc4_size(draws[0][2])
            if size is None or not all(0 < length <= LENS_CELL for length in size):
                continue
            if all(inset_lens_uv(model, mesh, size) for model, mesh, _ in draws):
                fits.add(key)
            elif (
                key not in existing
                and 3 * max(size) <= LENS_CELL
                and all(inset_lens_uv(model, mesh, size, wrapped=True) for model, mesh, _ in draws)
            ):
                wrapped.add(key)
        # Check all UVs first. Then preserve the original black filters and
        # trim/omitted bindings when named slots compete for the three cells
        # or displace periodic masks (fh4-lenses.md, Periodic borders).
        admitted, periodic = _lens_strip(existing, fits & black_filters, wrapped & black_filters)
        for keys in (trim_filters, candidates.keys()):
            proposed, borders = _lens_strip(existing, fits & keys, wrapped & keys)
            if admitted <= proposed:
                admitted, periodic = proposed, borders
        self.variable_lenses, self.wrapped_lenses = admitted, periodic

    def unorm_mask_size(self, path):
        if not isinstance(self.ns, dict) or "Texture" not in self.ns:
            return None
        try:
            tex = self.ns["Texture"].from_path(path)
        except (KeyError, OSError, ValueError):
            return None
        if tex is None or not getattr(tex, "buffer", None):
            return None
        data = tex.buffer
        if len(data) < 132 or data[84:88] != b"DX10":
            return None
        if struct.unpack_from("<I", data, 128)[0] not in UNORM_MASK_FORMATS:
            return None
        height, width = struct.unpack_from("<II", data, 12)
        return (width, height) if width > 0 and height > 0 else None

    def bc4_size(self, path):
        try:
            dds = self.ns["Texture"].from_path(path)
        except KeyError:
            return None  # unresolved library reference
        if dds is None:
            return None
        data = dds.buffer
        # DDS_HEADER_DXT10.dxgiFormat at byte 128, DXGI_FORMAT_BC4_UNORM.
        if data[84:88] != b"DX10" or data[128:132] != struct.pack("<I", 80):
            return None
        # DDS_HEADER.dwHeight and dwWidth follow the magic, size and flags.
        height, width = struct.unpack_from("<II", data, 12)
        return (width, height) if width > 0 and height > 0 else None

    def texture(self, path):
        dds = self.ns["Texture"].from_path(path)
        # DDS_HEADER_DXT10 starts after magic plus the 124-byte DDS_HEADER.
        data = dds.buffer
        if data[84:88] == b"DX10":
            fmt = struct.unpack_from("<I", data, 128)[0]
            if fmt == 81:
                return signed_mask(data)
            # BC1/2/3_UNORM_SRGB share UNORM block layouts (DXGI_FORMAT).
            # Pillow needs the linear format tag to return the encoded bytes.
            if fmt in (72, 75, 78):
                data = bytearray(data)
                struct.pack_into("<I", data, 128, fmt - 1)
                image = Image.open(io.BytesIO(data))
                if hasattr(image, "info"):
                    image.info["srgb"] = True
                return image
        return Image.open(io.BytesIO(data))

    def lens_uv(self, params, samples):
        key = lens_key(params)
        wrapped = key in self.wrapped_lenses
        cell = self.lens_cells.setdefault(key, len(self.lens_cells))
        pos = LENS_STRIP_X + cell * LENS_CELL, 1536
        if pos not in self.images:
            src = self.texture(params[LENS_MASK].path)
            if max(src.size) > LENS_CELL or pos[0] + src.width > SIZE:
                raise ValueError("FH4 lamp mask exceeds sheet space")
            _, tint, minimum = key
            image = lens_filter(src, tint, minimum)
            if wrapped:
                image = Image.fromarray(np.tile(np.asarray(image), (3, 3, 1)))
            self.images[pos] = image
        if wrapped:
            # Keep the unwrapped interpolation across each triangle.
            samples = (samples + 1) / 3
        return atlas_uv(samples, *pos, *self.images[pos].size)

    @staticmethod
    def _cell_uv(cell, model, start, count, *, channel: int = 0):
        window, pos, size = cell
        uvs = getattr(model, "uvs", None)
        chan_uvs = uvs[channel] if (uvs and len(uvs) > channel) else None
        if window is None or chan_uvs is None or start < 0 or start + count > len(chan_uvs):
            return [tuple((np.asarray(size) / 2 + pos) / SIZE)] * count
        uv = np.asarray(chan_uvs[start : start + count], dtype=float)
        return [tuple(p) for p in (window.pixels(uv) + pos) / SIZE]

    def lamp_uv(self, mat, model, start, count):
        return self._cell_uv(
            self.lamp_cells[id(mat)], model, start, count, channel=self.lamp_uv_channels.get(id(mat), 0)
        )

    def _swatch_rgb(self, mat, model, start: int, count: int, mesh=None):
        if self.rotors and model is not None:
            if mesh is not None and (id(model), id(mesh)) in self.rotors:
                return self.rotors[id(model), id(mesh)]
            if mesh is None and count > 0 and len(getattr(model, "uvs", ())) > 3:
                uv3_raw = np.asarray(model.uvs[3][start : start + count], dtype=np.float64)
                if uv3_raw.ndim == 2 and uv3_raw.shape == (count, 2):
                    uv_key = (id(model), id(mat), start, count, uv3_raw.tobytes())
                    if uv_key in self._rotor_uvs:
                        rgb = self._rotor_uvs[uv_key]
                        return None if rgb is _AMBIGUOUS_ROTOR else rgb
        return swatch(self.ns, mat)

    def _art_uv(self, name, mat, model, start, count, *, samples, heater):
        params = mat.params.parameters
        key, x, y, w, h = ART[name]
        label = None if heater else self.label_art.get(id(mat))
        if label is not None and label[3] is not None:
            window, pos = label[3], label[4]
            uv = (
                np.asarray(model.uvs[0][start : start + count], dtype=float)
                if samples is None
                else np.asarray(samples, dtype=float)
            )
            return [tuple(p) for p in (window.pixels(uv) + pos) / SIZE]
        if label is None and key not in params:
            return None
        if label is None and key == OPACITY and not heater and art_opacity_state(mat, self) != "cutout":
            return None
        path = label[0] if label is not None else params[key].path.casefold()
        colour = swatch(self.ns, mat) if (label is None and key == OPACITY) else None
        slot = self.paths.setdefault((name, path, colour), sum(n == name for n, _, _ in self.paths))
        total = self.counts[name] or 1
        if slot >= total:
            raise ValueError(f"Multiple textures in FH4 sheet slot {name}")
        columns = math.ceil(math.sqrt(total))
        w //= columns
        h //= math.ceil(total / columns)
        x += slot % columns * w
        y += slot // columns * h
        if label is not None and (inset := _inset_cell((x, y, w, h))) is not None:
            x, y, w, h = inset
        if (x, y) not in self.images:
            if label is not None:
                im = label[1]
            else:
                src = self.texture(params[key].path)
                im = src.convert("RGBA")
                if key == OPACITY:
                    im = Image.new("RGBA", src.size, colour or "white")
                    im.putalpha(src.convert("L"))
            self.images[x, y] = im.resize((w, h), Image.Resampling.LANCZOS)
        uv = np.asarray(model.uvs[0][start : start + count], dtype=float) if samples is None else samples
        if label is not None and label[2] != (1.0, 1.0):
            uv = np.array(uv, dtype=float, copy=True)
            uv[:, 0] *= label[2][0]
            uv[:, 1] = 1.0 - (1.0 - uv[:, 1]) * label[2][1]
        return atlas_uv(uv, x, y, w, h)

    def uv(self, mat, model, start, count, *, samples=None, heater=False, lamp_lens=False, lamp=True, mesh=None):
        if lamp_lens:
            # The native filter multiplies by the sampled RGB. Encode the
            # linear tint once for the Lights sRGB sampler.
            draw_id = (id(model), id(mesh)) if model is not None and mesh is not None else None
            if draw_id is not None and (rgb := self.passive_lens_solids.get(draw_id)) is not None:
                return self._solid_fallback(rgb, count)
            if draw_id is not None and (cell := self.passive_lens_cells.get(draw_id)) is not None:
                return self._cell_uv(cell, model, start, count)
            if masked_lens(mat):
                return self.lens_uv(mat.params.parameters, samples)
            tint = lens_tint(mat)
            rgb = tuple(round(paint.linear_to_srgb(c) * 255) for c in tint[:3])
            return self._solid_fallback(rgb, count)
        if lamp and id(mat) in self.lamp_cells:
            return self.lamp_uv(mat, model, start, count)
        if id(mat) in self.printed_gauges:
            window, (x, y) = self.printed_gauge_placements[id(mat)]
            uv = np.asarray(model.uvs[0][start : start + count], dtype=float) if samples is None else samples
            if window is not None:
                return [tuple(p) for p in (window.pixels(uv) + (x, y)) / SIZE]
            return atlas_uv(uv, x, y, *self.images[x, y].size)
        fallback = None if heater else self.surface_solids.get(id(mat))
        if not heater and id(mat) in self.surfaces:
            window, pos = self.surfaces[id(mat)]
            uv = np.asarray(model.uvs[0][start : start + count], dtype=float)
            pixels = window.pixels(uv)
            if fallback is None or ((pixels >= 1) & (pixels + 1 <= window.size)).all():
                return [tuple(p) for p in (pixels + pos) / SIZE]
        if (
            not heater
            and not lamp_lens
            and model is not None
            and mesh is not None
            and (id(model), id(mesh)) in self.chrome_draws
        ):
            # Outside TILING_LIMIT (1.05) so CockpitBinding routes cabin chrome to
            # GLOBAL_LOD_Chrome (forza2dsf.CHROME at CHROME_UV) without a diffuse swatch.
            return [(2.0, 2.0)] * count
        if fallback is not None:
            return self._solid_fallback(fallback, count)
        name = "heater_mask" if heater else mat.name.lower().split("|")[0]
        if gauge_art(mat, self):
            name = "gayge_001"
        if name in ART and (coords := self._art_uv(name, mat, model, start, count, samples=samples, heater=heater)):
            return coords
        rgb = self._swatch_rgb(mat, model, start, count, mesh=mesh)
        if rgb is None:
            self.unresolved.add(name)
            rgb = (255, 255, 255)
        return self.solid(rgb, count)

    def _solid_fallback(self, rgb, count):
        if rgb not in self.cells and len(self.cells) >= 128:
            target = fh4_emblems._SRGB_TO_LINEAR[np.asarray(rgb, dtype=np.uint8)]
            rgb = min(
                self.cells,
                key=lambda c: float(np.sum((fh4_emblems._SRGB_TO_LINEAR[np.asarray(c, dtype=np.uint8)] - target) ** 2)),
            )
        return self.solid(rgb, count)

    def solid(self, rgb, count):
        k = self.cells.get(rgb)
        if k is None:
            if len(self.cells) >= 128:
                raise ValueError("too many source swatches")
            k = len(self.cells)
            self.cells[rgb] = k
        return [((k % 16 + 0.5) / 16, (k // 16 + 56.5) / 64)] * count

    def finish(self):
        self.sheet = Image.new("RGBA", (SIZE, SIZE))
        for pos, im in self.images.items():
            self.sheet.paste(im, pos)
        for rgb, i in self.cells.items():
            x, y = i % 16 * SIZE // 16, (56 + i // 16) * SIZE // 64
            self.sheet.paste((*rgb, 255), (x, y, x + SIZE // 16, y + SIZE // 64))
        self.raw = self.sheet.tobytes()
        lights = self.raw
        if self.lamp_images:
            lights = self.sheet.copy()
            for pos, image in self.lamp_images.items():
                lights.paste(image, pos)
            lights = lights.tobytes()
        if self.badges is not None:
            self.raw = fh4_ext_badges.BadgeSheets(
                self.raw,
                lights,
                tuple(self.backings),
                self.badges,
                cabin_badges=self.cabin_art,
                emissions=tuple(self.emissions),
            )
        elif self.lamp_images or self.cabin_art or self.emissions:
            self.raw = fm.SceneSheets(
                self.raw,
                lights,
                tuple(self.backings),
                cabin_badges=self.cabin_art,
                emissions=tuple(self.emissions),
            )
        print("Unresolved swatches:", sorted(self.unresolved))
