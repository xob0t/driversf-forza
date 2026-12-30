"""One dedicated, mip-safe FORZA_Decal sheet per FH4 car. See research/fh4-badges.md."""

import struct
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

import numpy as np

from dsfforza.convert import decals, fh4_emblems, fh4_forzavista, fh4_paint
from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import fh4_badge_bake as bake
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.parts import part_components_arrays
from dsfforza.convert.fh4.materials import CABIN, SIZE, part_type
from dsfforza.convert.fh4.mesh import decode
from dsfforza.convert.fh4.scene import Library
from dsfforza.formats import carbin, dds

# upvh._check_decal_maco uses the stem before the first dot to identify
# cutouts with dedicated clean and damaged depth passes.
CUTOUT = "badge.fh4"
OPAQUE = "badge_opaque.fh4"
FAMILY = "ext_badges"


class BadgeDraw(NamedTuple):
    """From selected_meshes with a nonempty exterior LOD list."""

    kind: str
    part: str
    model: Any
    mesh: Any
    mat: Any


@dataclass(frozen=True)
class BadgeCell:
    x: int
    y: int
    width: int
    height: int
    is_cutout: bool


@dataclass(frozen=True)
class BadgeRoute:
    cell: BadgeCell
    uv: np.ndarray  # vertex order from fh4.mesh.decode, ready for decal UVs

    @property
    def is_cutout(self) -> bool:
        return self.cell.is_cutout

    @property
    def material(self) -> str:
        return CUTOUT if self.is_cutout else OPAQUE


@dataclass
class BadgePlan:
    rgba: np.ndarray | None = None
    cells: list[BadgeCell] = field(default_factory=list)
    routes: dict[int, BadgeRoute] = field(default_factory=dict)
    rejected: dict[int, str] = field(default_factory=dict)

    def texture(self) -> bytes | None:
        """Crop only unused right/bottom space, like decals._pack_slices."""
        if self.rgba is None:
            return None
        width = 1 << (max(c.x + c.width for c in self.cells) - 1).bit_length()
        height = 1 << (max(c.y + c.height for c in self.cells) - 1).bit_length()
        # bake_badge encodes sRGB ink. As on wheel emblems, dwCaps bit 15
        # enables D3DSAMP_SRGBTEXTURE (Driver.exe 0xbc017e -> 0xbc3b2c).
        return bytes(fh4_emblems._srgb(np.ascontiguousarray(self.rgba[:height, :width])))


@dataclass(frozen=True)
class BadgeSheets(fm.SceneSheets):
    """Carry the shared DDS through the existing per-car scene_atlas scope."""

    badges: bytes


def bind(artwork: decals.Plan, sections, lods, sheets: fm.SceneSheets | None) -> None:
    """Resolve final triangle IDs after plate and damage splits, as for wheel emblems."""
    if not isinstance(sheets, BadgeSheets):
        return
    height, width = struct.unpack_from("<II", sheets.badges, 12)  # DDS_HEADER.dwHeight/dwWidth
    scale = np.array((SIZE / width, SIZE / height))
    spec = decals.spec("wheel_emblem", {})
    for section in sections:
        for sub in section.subsections:
            if sub.lod not in lods or sub.material not in (CUTOUT, OPAQUE):
                continue
            uv = carbin.pool_arrays(section.vertices_for(sub))[3][sub.tri_array()] * scale
            artwork.routes[id(sub)] = decals.Route(sub.material, uv, np.ones(len(uv), bool), lod=sub.lod)
            artwork.textures[FAMILY] = sheets.badges
            artwork.materials[sub.material] = FAMILY, spec if sub.material == CUTOUT else replace(spec, clip=-1.0)


def _is_ch1_art_cutout(mat: Any) -> bool:
    fields = getattr(getattr(mat, "params", None), "parameters", None)
    if not isinstance(fields, dict):
        return False
    if getattr(fields.get(fh4_emblems.USE_OPACITY), "value", None) is not True:
        return False
    opac_path = getattr(fields.get(fh4_emblems.OPACITY), "path", None)
    return isinstance(opac_path, str) and fh4_forzavista._art_path(opac_path)


def _is_primary_body_carpaint(mat: Any) -> bool:
    """Preserve selectable DSF body_fh4 panels on PRIMARY_PAINT_MASKS + bare carpaint slots."""
    name = getattr(mat, "name", None)
    if not isinstance(name, str) or name.lower().split("|")[0] != "carpaint":
        return False
    for attr in ("paint_mask", "raw_paint_mask"):
        mask = getattr(mat, attr, None)
        if isinstance(mask, int) and not isinstance(mask, bool) and mask in fh4_paint.PRIMARY_PAINT_MASKS:
            return True
    return False


def _is_livery_or_banner(shader: str, mat: Any, fields: dict[int, Any] | None) -> bool:
    if not isinstance(fields, dict):
        return False
    if shader in bake.LIVERY_CARPAINT_SHADERS:
        if _is_primary_body_carpaint(mat):
            return False
        if (
            getattr(fields.get(bake.PAINT_DIFFUSE_TEX_SWITCH), "value", None) is not True
            or getattr(fields.get(bake.PAINT_UNIQUE_COL_SWITCH), "value", None) is not False
            or getattr(fields.get(bake.PAINT_METALLIC_MAP_SWITCH), "value", None) is not False
        ):
            return False
        return not fh4_paint.is_placeholder_t17(bake._slot_path(mat, fields, bake.PAINT_DIFFUSE_TEX))
    if shader == bake.CARPAINT_LIVERYLERP:
        if _is_primary_body_carpaint(mat):
            return False
        if getattr(fields.get(bake.PAINT_DIFFUSE_TEX_SWITCH), "value", None) is not True:
            return False
        return not fh4_paint.is_placeholder_t17(bake._slot_path(mat, fields, bake.PAINT_DIFFUSE_TEX))
    if shader in bake.BANNER_SHADERS:
        use_tex = getattr(fields.get(bake.BANNER_DIFFUSE_SWITCH), "value", None)
        use_alpha = getattr(fields.get(bake.PAINT_ALPHA_SWITCH), "value", None)
        if not isinstance(use_tex, bool) or not isinstance(use_alpha, bool):
            return False
        if use_tex or use_alpha:
            return not fh4_paint.is_placeholder_t17(bake._slot_path(mat, fields, bake.PAINT_DIFFUSE_TEX))
        return True
    return False


def is_exterior_badge(kind: str, part: str, mat: Any) -> bool:
    """Filter exterior draws only. Wheels and driver art have separate owners."""
    if (
        getattr(mat, "primary_paint", False) is True
        or getattr(mat, "mfr_nodraw", False) is True
        or getattr(mat, "mfr_solid_override", False) is True
        or part_type(kind) in CABIN
        or part_type(kind) in ("Wheels", "Brakes", "TireCompound", "InteriorWindows", "ControlArm", "Plate")
        or part.casefold().startswith(("doorcard", "steeringwheel"))
    ):
        return False
    shader, fields = fh4_paint.effective_livery_params(mat)
    if shader in bake.SHADERS:
        return True
    if shader == bake.DIFF_CH1_EMISSIVE:
        return _is_ch1_art_cutout(mat)
    return isinstance(shader, str) and shader in bake.LIVERY_SHADERS and _is_livery_or_banner(shader, mat, fields)


def _bounds(lo_px: np.ndarray, hi_px: np.ndarray) -> tuple[np.ndarray, tuple[int, int]]:
    # Include both bilinear taps at the last mip, plus the maximum
    # binary16 rounding error on SIZE=2048. Keep complete BC3 blocks
    # at every level, as in fh4_forzavista._art_draws.
    last = 1 << (dds.DEFAULT_MIPS - 1)
    block = dm.ALIGN * last
    pad = last / 2 + SIZE * np.finfo(np.float16).eps / 4
    lo = np.floor((lo_px - pad) / block).astype(np.int64) * block
    hi = np.ceil((hi_px + pad) / block).astype(np.int64) * block
    return lo, (int(hi[0] - lo[0]), int(hi[1] - lo[1]))


def _shift_wrap_islands(uv: np.ndarray, indices: np.ndarray, used: np.ndarray) -> None:
    """Shift each connected UV island by an integer period under LinearWrap."""
    tris = indices.reshape(-1, 3)
    comps = np.asarray(part_components_arrays(tris, len(uv)))
    vcomp = np.full(len(uv), -1, dtype=int)
    vcomp[tris] = comps[:, None]
    used_ids = np.flatnonzero(used)
    vc = vcomp[used_ids]
    n_comps = int(comps.max()) + 1
    lo = np.full((n_comps, 2), np.inf)
    hi = np.full((n_comps, 2), -np.inf)
    np.minimum.at(lo, vc, uv[used_ids])
    np.maximum.at(hi, vc, uv[used_ids])
    uv[used_ids] -= np.floor((lo + hi) / 2.0)[vc]


def _uv_coords(draw: BadgeDraw, tile: bake.BadgeBake) -> np.ndarray:
    model, mesh = draw.model, draw.mesh
    if hasattr(model, "vertex_layouts") and "TEXCOORD0" not in model.vertex_layouts[mesh.vertex_layout_id].elements:
        raise bake.UnsupportedBadgeError("missing UV0")
    xyz, _, start, indices = decode(model, mesh)
    uv = np.array(model.uvs[0][start : start + len(xyz)], dtype=float)
    if (
        uv.shape != (len(xyz), 2)
        or not len(indices)
        or len(indices) % 3
        or indices.min() < 0
        or indices.max() >= len(xyz)
    ):
        raise bake.UnsupportedBadgeError("invalid mesh")
    # The decoder flips V for Blender. Restore the VS result *before*
    # applying PS tiling. Gaps in the draw's index range are not sampled.
    uv[:, 1] = 1 - uv[:, 1]
    used = np.zeros(len(xyz), bool)
    used[indices] = True
    if not np.isfinite(uv[used]).all():
        raise bake.UnsupportedBadgeError("nonfinite UV")
    uv *= tile.tiling
    if not np.isfinite(uv[used]).all():
        raise bake.UnsupportedBadgeError("nonfinite UV")
    # The non-clamp shaders use LinearWrap on every active map, and opaque
    # draws have constant alpha=255. On hybrid clamp_alpha cutouts (s12 CLAMP
    # on normal alpha), keep UVs unshifted so alpha clamps while RGB wraps.
    if not (tile.clamp_alpha and tile.is_cutout):
        _shift_wrap_islands(uv, indices, used)
    uv[~used] = uv[indices[0]]
    lo_uv, hi_uv = uv.min(axis=0), uv.max(axis=0)
    if not (np.isfinite(lo_uv).all() and np.isfinite(hi_uv).all()):
        raise bake.UnsupportedBadgeError("nonfinite UV")
    # Reject immediately only when even a 1x1 texel per period exceeds SIZE.
    # Oversized full-resolution tiles (e.g. 2048^2 / 4096^2 liveries) step down
    # via dds.downsample in _pack.
    _, (min_w, min_h) = _bounds(lo_uv, hi_uv)
    if min_w > SIZE or min_h > SIZE:
        raise bake.UnsupportedBadgeError("cell exceeds atlas")
    return uv


def _coordinates(draw: BadgeDraw, tile: bake.BadgeBake) -> np.ndarray:
    uv = _uv_coords(draw, tile)
    pixels = uv * tile.rgba.shape[1::-1]
    lo_px, hi_px = pixels.min(axis=0), pixels.max(axis=0)
    if not (np.isfinite(lo_px).all() and np.isfinite(hi_px).all()) or (hi_px - lo_px).max() > SIZE:
        raise bake.UnsupportedBadgeError("cell exceeds atlas")
    _, (dw, dh) = _bounds(lo_px, hi_px)
    if dw > SIZE or dh > SIZE:
        raise bake.UnsupportedBadgeError("cell exceeds atlas")
    return pixels


def _downsample_cutout(rgba: np.ndarray) -> np.ndarray:
    """Alpha-weighted 2x2 RGB box filter for cutout tiles (avoids dark background fringe halos)."""
    h, w = rgba.shape[:2]
    sh, sw = (2 if h >= 2 else 1), (2 if w >= 2 else 1)
    nh, nw = h // sh, w // sw
    blocks = rgba[: nh * sh, : nw * sw].reshape(nh, sh, nw, sw, 4)
    rgb = blocks[..., :3].astype(np.float64)
    a = blocks[..., 3:4].astype(np.float64)
    a_sum = a.sum(axis=(1, 3))
    a_mean = a.mean(axis=(1, 3))
    rgb_weighted = (rgb * a).sum(axis=(1, 3))
    rgb_plain = rgb.mean(axis=(1, 3))
    rgb_out = np.where(a_sum > 0.0, rgb_weighted / np.where(a_sum > 0.0, a_sum, 1.0), rgb_plain)
    out = np.empty((nh, nw, 4), dtype=np.uint8)
    out[..., :3] = np.rint(np.clip(rgb_out, 0.0, 255.0)).astype(np.uint8)
    out[..., 3:4] = np.rint(np.clip(a_mean, 0.0, 255.0)).astype(np.uint8)
    return out


@dataclass
class _Group:
    tile: bake.BadgeBake
    pixels: dict[int, np.ndarray] = field(default_factory=dict)
    lo_px: np.ndarray | None = None
    hi_px: np.ndarray | None = None
    uvs: dict[int, np.ndarray] = field(default_factory=dict)
    lo_uv: np.ndarray | None = None
    hi_uv: np.ndarray | None = None

    def _scale(self) -> np.ndarray:
        return np.array(self.tile.rgba.shape[1::-1], dtype=float)

    def add(self, key: int, pixels: np.ndarray, lo_px: np.ndarray, hi_px: np.ndarray) -> None:
        self.pixels[key] = pixels
        if self.lo_px is None or self.hi_px is None:
            self.lo_px = lo_px.copy()
            self.hi_px = hi_px.copy()
        else:
            self.lo_px = np.minimum(self.lo_px, lo_px)
            self.hi_px = np.maximum(self.hi_px, hi_px)

    def add_uv(self, key: int, uv: np.ndarray, lo_uv: np.ndarray, hi_uv: np.ndarray) -> None:
        self.uvs[key] = uv
        if self.lo_uv is None or self.hi_uv is None:
            self.lo_uv = lo_uv.copy()
            self.hi_uv = hi_uv.copy()
        else:
            self.lo_uv = np.minimum(self.lo_uv, lo_uv)
            self.hi_uv = np.maximum(self.hi_uv, hi_uv)

    def bounds(self) -> tuple[np.ndarray, tuple[int, int]]:
        if self.uvs:
            scale = self._scale()
            return _bounds(self.lo_uv * scale, self.hi_uv * scale)
        if self.lo_px is None or self.hi_px is None:
            pixels = np.concatenate(list(self.pixels.values()))
            return _bounds(pixels.min(axis=0), pixels.max(axis=0))
        return _bounds(self.lo_px, self.hi_px)

    def keys(self) -> Iterable[int]:
        return self.uvs.keys() if self.uvs else self.pixels.keys()

    def can_downsample(self) -> bool:
        if not self.uvs or self.tile.rgba.shape[:2] == (1, 1):
            return False
        cur_w, cur_h = self.bounds()[1]
        min_w, min_h = _bounds(self.lo_uv, self.hi_uv)[1]
        return min_w < cur_w or min_h < cur_h

    def downsample(self) -> None:
        if self.tile.is_cutout:
            rgba = _downsample_cutout(self.tile.rgba)
        else:
            data, w, h = dds.downsample(self.tile.rgba.tobytes(), *self.tile.rgba.shape[1::-1])
            rgba = np.frombuffer(data, np.uint8).reshape(h, w, 4)
        self.tile = replace(self.tile, rgba=rgba)

    def install(self, plan: BadgePlan, x: int, y: int) -> None:
        (u, v), (w, h) = self.bounds()
        source = self.tile.rgba
        # Geometry and filter padding may cross a source edge. RGB wraps,
        # while s12 normal alpha on CLC and local AO clamps independently.
        rows, cols = np.arange(v, v + h)[:, None], np.arange(u, u + w)
        tile = source[rows % source.shape[0], cols % source.shape[1]]
        if self.tile.clamp_alpha:
            tile[..., 3] = source[rows.clip(0, source.shape[0] - 1), cols.clip(0, source.shape[1] - 1), 3]
        if plan.rgba is None:
            plan.rgba = np.zeros((SIZE, SIZE, 4), np.uint8)
        plan.rgba[y : y + h, x : x + w] = tile
        cell = BadgeCell(x, y, w, h, self.tile.is_cutout)
        plan.cells.append(cell)
        if self.uvs:
            scale = self._scale()
            for key, uv in self.uvs.items():
                plan.routes[key] = BadgeRoute(cell, (uv * scale + (x - u, y - v)) / SIZE)
        else:
            for key, pixels in self.pixels.items():
                plan.routes[key] = BadgeRoute(cell, (pixels + (x - u, y - v)) / SIZE)


def _pack_minimal(sizes: list[tuple[int, int]]) -> tuple[tuple[int, int], list[tuple[int, int]]] | None:
    if not sizes:
        return None
    area = sum(w * h for w, h in sizes)
    min_w = max(w for w, _ in sizes)
    min_h = max(h for _, h in sizes)
    if min_w > SIZE or min_h > SIZE or area > SIZE * SIZE:
        return None
    dims = [1 << i for i in range(SIZE.bit_length())]
    fits = [(w, h) for w in dims for h in dims if w >= min_w and h >= min_h and w * h >= area]
    for w, h in sorted(fits, key=lambda s: (s[0] * s[1], max(s))):
        positions = dm.skyline_pack(sizes, w, h)
        if positions is not None:
            return (w, h), positions
    return None


def _pack(plan: BadgePlan, groups: Iterable[_Group]) -> None:
    # Step down one DDS mip on oversized cells first, then on the largest area
    # cell that can still shrink (matching fh4/sheets.py:_pack_badges), keeping
    # smaller native badge_* cells at full resolution unless needed.
    active = list(groups)
    if not active:
        return
    while active:
        sizes = [group.bounds()[1] for group in active]
        packed = _pack_minimal(sizes)
        if packed is not None:
            (width, height), positions = packed
            plan.rgba = np.zeros((height, width, 4), np.uint8)
            for group, (x, y) in zip(active, positions, strict=True):
                group.install(plan, x, y)
            return
        candidates = [i for i, group in enumerate(active) if group.can_downsample()]
        if not candidates:
            break
        g_idx = max(candidates, key=lambda i: (max(sizes[i]) > SIZE, sizes[i][0] * sizes[i][1]))
        active[g_idx].downsample()
    # Retain complete cells only. A single oversized group must not
    # invalidate the other badges on the car.
    accepted = []
    sizes = []
    positions = []
    for group in active:
        size = group.bounds()[1]
        if size[0] > SIZE or size[1] > SIZE:
            plan.rejected.update(dict.fromkeys(group.keys(), "cell exceeds atlas"))
            continue
        candidate = dm.skyline_pack([*sizes, size], SIZE, SIZE)
        if candidate is None:
            plan.rejected.update(dict.fromkeys(group.keys(), "atlas capacity"))
            continue
        accepted.append(group)
        sizes.append(size)
        positions = candidate
    if not accepted:
        return
    tight = _pack_minimal(sizes)
    if tight is not None:
        (width, height), positions = tight
    else:
        width = height = SIZE
    plan.rgba = np.zeros((height, width, 4), np.uint8)
    for group, (x, y) in zip(accepted, positions, strict=True):
        group.install(plan, x, y)


def _assign_group(bucket: list[_Group], tile: bake.BadgeBake, key: int, pixels: np.ndarray) -> None:
    lo_px, hi_px = pixels.min(axis=0), pixels.max(axis=0)
    _, (dw, dh) = _bounds(lo_px, hi_px)
    draw_area = dw * dh
    best: _Group | None = None
    best_extra = draw_area + 1
    for group in bucket:
        _, (cur_w, cur_h) = group.bounds()
        merged_lo = np.minimum(group.lo_px, lo_px)
        merged_hi = np.maximum(group.hi_px, hi_px)
        _, (merged_w, merged_h) = _bounds(merged_lo, merged_hi)
        if merged_w > SIZE or merged_h > SIZE:
            continue
        extra = merged_w * merged_h - cur_w * cur_h
        if extra <= draw_area and extra < best_extra:
            best = group
            best_extra = extra
    if best is None:
        best = _Group(tile)
        bucket.append(best)
    best.add(key, pixels, lo_px, hi_px)


def _assign_uv_group(bucket: list[_Group], tile: bake.BadgeBake, key: int, uv: np.ndarray) -> None:
    scale = np.array(tile.rgba.shape[1::-1], dtype=float)
    lo_uv, hi_uv = uv.min(axis=0), uv.max(axis=0)
    _, (dw, dh) = _bounds(lo_uv * scale, hi_uv * scale)
    draw_area = dw * dh
    best: _Group | None = None
    best_extra = draw_area + 1
    for group in bucket:
        _, (cur_w, cur_h) = group.bounds()
        merged_lo = np.minimum(group.lo_uv, lo_uv)
        merged_hi = np.maximum(group.hi_uv, hi_uv)
        _, (min_w, min_h) = _bounds(merged_lo, merged_hi)
        if min_w > SIZE or min_h > SIZE:
            continue
        _, (merged_w, merged_h) = _bounds(merged_lo * scale, merged_hi * scale)
        extra = merged_w * merged_h - cur_w * cur_h
        if extra <= draw_area and extra < best_extra:
            best = group
            best_extra = extra
    if best is None:
        best = _Group(tile)
        bucket.append(best)
    best.add_uv(key, uv, lo_uv, hi_uv)


def plan_exterior_badges(draws: Iterable[BadgeDraw], lib: Library, ns: dict[str, Any]) -> BadgePlan:
    """Plan one car. Only id(mesh) entries in routes may replace the existing material."""
    plan = BadgePlan()
    cache = {}
    tiles = {}
    groups: dict[Any, list[_Group]] = {}

    def load(path: str) -> bytes | None:
        key = lib.resolve(path)
        if key not in cache:
            try:
                texture = ns["Texture"].from_path(path)
            except KeyError:
                texture = None
            cache[key] = texture.buffer if texture else None
        return cache[key]

    for draw in draws:
        if not is_exterior_badge(draw.kind, draw.part, draw.mat):
            continue
        key = id(draw.mesh)
        try:
            mid = id(draw.mat)
            if mid not in tiles:
                tile = bake.bake_badge(draw.mat, load)
                tiles[mid] = draw.mat, tile, (tile.rgba.shape, tile.clamp_alpha, tile.rgba.tobytes())
            _, tile, ident = tiles[mid]
            uv = _uv_coords(draw, tile)
        except bake.UnsupportedBadgeError as exc:
            plan.rejected[key] = str(exc)
            continue
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            plan.rejected[key] = "invalid mesh"
            continue
        # Different scene attachments can bind identical artwork. Coordinates
        # are already scaled so they may share one exact texel grid when doing
        # so does not inflate the cell beyond their separate padded areas.
        _assign_uv_group(groups.setdefault(ident, []), tile, key, uv)
    _pack(plan, (group for bucket in groups.values() for group in bucket))
    return plan
