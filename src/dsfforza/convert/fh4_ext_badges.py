"""One dedicated, mip-safe FORZA_Decal sheet per FH4 car. See research/fh4-badges.md."""

import struct
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

import numpy as np

from dsfforza.convert import decals, fh4_emblems, fh4_forzavista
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


def is_exterior_badge(kind: str, part: str, mat: Any) -> bool:
    """Filter exterior draws only. Wheels and driver art have separate owners."""
    if (
        getattr(mat, "primary_paint", False)
        or part_type(kind) in CABIN
        or part_type(kind) in ("Wheels", "Brakes", "TireCompound", "InteriorWindows", "ControlArm", "Plate")
        or part.casefold().startswith(("doorcard", "steeringwheel"))
    ):
        return False
    shader = getattr(getattr(mat, "params", None), "shader_name", None)
    if shader in bake.SHADERS:
        return True
    return shader == bake.DIFF_CH1_EMISSIVE and _is_ch1_art_cutout(mat)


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


def _coordinates(draw: BadgeDraw, tile: bake.BadgeBake) -> np.ndarray:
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
    # The 5 non-clamp shaders use LinearWrap on every active map, and opaque
    # draws have constant alpha=255. On hybrid clamp_alpha cutouts (s12 CLAMP
    # on normal alpha), keep UVs unshifted so alpha clamps while RGB wraps.
    if not (tile.clamp_alpha and tile.is_cutout):
        _shift_wrap_islands(uv, indices, used)
    uv[~used] = uv[indices[0]]
    pixels = uv * tile.rgba.shape[1::-1]
    lo_px, hi_px = pixels.min(axis=0), pixels.max(axis=0)
    if not (np.isfinite(lo_px).all() and np.isfinite(hi_px).all()) or (hi_px - lo_px).max() > SIZE:
        raise bake.UnsupportedBadgeError("cell exceeds atlas")
    _, (dw, dh) = _bounds(lo_px, hi_px)
    if dw > SIZE or dh > SIZE:
        raise bake.UnsupportedBadgeError("cell exceeds atlas")
    return pixels


@dataclass
class _Group:
    tile: bake.BadgeBake
    pixels: dict[int, np.ndarray] = field(default_factory=dict)
    lo_px: np.ndarray | None = None
    hi_px: np.ndarray | None = None

    def add(self, key: int, pixels: np.ndarray, lo_px: np.ndarray, hi_px: np.ndarray) -> None:
        self.pixels[key] = pixels
        if self.lo_px is None or self.hi_px is None:
            self.lo_px = lo_px.copy()
            self.hi_px = hi_px.copy()
        else:
            self.lo_px = np.minimum(self.lo_px, lo_px)
            self.hi_px = np.maximum(self.hi_px, hi_px)

    def bounds(self) -> tuple[np.ndarray, tuple[int, int]]:
        if self.lo_px is None or self.hi_px is None:
            pixels = np.concatenate(list(self.pixels.values()))
            return _bounds(pixels.min(axis=0), pixels.max(axis=0))
        return _bounds(self.lo_px, self.hi_px)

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
    # Retain complete cells only. A single oversized group must not
    # invalidate the other badges on the car.
    items = [(group, group.bounds()[1]) for group in groups]
    if not items:
        return
    packed = _pack_minimal([size for _, size in items])
    if packed is not None:
        accepted = [group for group, _ in items]
        (width, height), positions = packed
    else:
        accepted = []
        sizes = []
        positions = []
        for group, size in items:
            candidate = dm.skyline_pack([*sizes, size], SIZE, SIZE)
            if candidate is None:
                plan.rejected.update(dict.fromkeys(group.pixels, "atlas capacity"))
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
            pixels = _coordinates(draw, tile)
        except bake.UnsupportedBadgeError as exc:
            plan.rejected[key] = str(exc)
            continue
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            plan.rejected[key] = "invalid mesh"
            continue
        # Different scene attachments can bind identical artwork. Coordinates
        # are already scaled so they may share one exact texel grid when doing
        # so does not inflate the cell beyond their separate padded areas.
        _assign_group(groups.setdefault(ident, []), tile, key, pixels)
    _pack(plan, (group for bucket in groups.values() for group in bucket))
    return plan
