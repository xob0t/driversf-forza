"""One dedicated, mip-safe FORZA_Decal sheet per FH4 car. See research/fh4-badges.md."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, NamedTuple

import numpy as np

from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import fh4_badge_bake as bake
from dsfforza.convert.fh4.materials import CABIN, SIZE, part_type
from dsfforza.convert.fh4.mesh import decode
from dsfforza.convert.fh4.scene import Library
from dsfforza.formats import dds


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


@dataclass
class BadgePlan:
    rgba: np.ndarray | None = None
    cells: list[BadgeCell] = field(default_factory=list)
    routes: dict[int, BadgeRoute] = field(default_factory=dict)
    rejected: dict[int, str] = field(default_factory=dict)


def is_exterior_badge(kind: str, part: str, mat: Any) -> bool:
    """Filter exterior draws only. Wheels and driver art have separate owners."""
    return (
        part_type(kind) not in CABIN
        and part_type(kind) not in ("Wheels", "Brakes", "TireCompound", "InteriorWindows", "ControlArm", "Plate")
        and not part.casefold().startswith(("doorcard", "steeringwheel"))
        and getattr(getattr(mat, "params", None), "shader_name", None) in bake.SHADERS
    )


def _coordinates(draw: BadgeDraw, tile: bake.BadgeBake) -> np.ndarray:
    model, mesh = draw.model, draw.mesh
    if hasattr(model, "vertex_layouts") and "TEXCOORD0" not in model.vertex_layouts[mesh.vertex_layout_id].elements:
        raise bake.UnsupportedBadgeError("missing UV0")
    xyz, _, start, indices = decode(model, mesh)
    uv = np.array(model.uvs[0][start : start + len(xyz)], dtype=float)
    if uv.shape != (len(xyz), 2) or not len(indices) or indices.min() < 0 or indices.max() >= len(xyz):
        raise bake.UnsupportedBadgeError("invalid mesh")
    # The decoder flips V for Blender. Restore the VS result *before*
    # applying PS tiling. Gaps in the draw's index range are not sampled.
    uv[:, 1] = 1 - uv[:, 1]
    used = np.zeros(len(xyz), bool)
    used[indices] = True
    uv[~used] = uv[indices[0]]
    if not np.isfinite(uv).all():
        raise bake.UnsupportedBadgeError("nonfinite UV")
    if uv.min() < 0 or uv.max() > 1:
        raise bake.UnsupportedBadgeError("UV outside [0,1]")
    uv *= tile.tiling
    if uv.max() > 1:
        raise bake.UnsupportedBadgeError("tiled UV outside [0,1]")
    return uv * tile.rgba.shape[1::-1]


@dataclass
class _Group:
    tile: bake.BadgeBake
    pixels: dict[int, np.ndarray] = field(default_factory=dict)

    def bounds(self) -> tuple[np.ndarray, tuple[int, int]]:
        # Include both bilinear taps at the last mip, plus the maximum
        # binary16 rounding error on SIZE=2048. Keep complete BC3 blocks
        # at every level, as in fh4_forzavista._art_draws.
        last = 1 << (dds.DEFAULT_MIPS - 1)
        block = dm.ALIGN * last
        pad = last / 2 + SIZE * np.finfo(np.float16).eps / 4
        pixels = np.concatenate(list(self.pixels.values()))
        lo = np.floor((pixels.min(axis=0) - pad) / block).astype(int) * block
        hi = np.ceil((pixels.max(axis=0) + pad) / block).astype(int) * block
        return lo, tuple(map(int, hi - lo))

    def install(self, plan: BadgePlan, x: int, y: int) -> None:
        (u, v), (w, h) = self.bounds()
        source = self.tile.rgba
        # Only the filter border may cross a source edge. RGB wraps,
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


def _pack(plan: BadgePlan, groups: Iterable[_Group]) -> None:
    # Retain complete cells only. A single oversized group must not
    # invalidate the other badges on the car.
    accepted = []
    sizes = []
    positions = []
    for group in groups:
        _, size = group.bounds()
        candidate = dm.skyline_pack([*sizes, size], SIZE, SIZE)
        if candidate is None:
            plan.rejected.update(dict.fromkeys(group.pixels, "atlas capacity"))
            continue
        accepted.append(group)
        sizes.append(size)
        positions = candidate
    for group, (x, y) in zip(accepted, positions, strict=True):
        group.install(plan, x, y)


def plan_exterior_badges(draws: Iterable[BadgeDraw], lib: Library, ns: dict[str, Any]) -> BadgePlan:
    """Plan one car. Only id(mesh) entries in routes may replace the existing material."""
    plan = BadgePlan()
    cache = {}
    tiles = {}
    groups = {}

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
        # are already scaled so they may share one exact texel grid.
        groups.setdefault(ident, _Group(tile)).pixels[key] = pixels
    _pack(plan, groups.values())
    return plan
