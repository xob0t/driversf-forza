"""Resolve lamp materials and unwrap tiled triangles for the atlas."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.base import TILE_CROSS_SHARE

# --- the converter-facing object ------------------------------------------------------


@dataclass
class TileWrapped(fm.SubMaterial):
    """A tiling subsection laid on the atlas triangle by triangle (triangle()): each
    triangle's UVs less the whole tile its UV centroid lies in, so it samples the texels
    Forza's wrapping sampler reads, inside 0..1 (a triangle across a tile edge clamped into
    it). Vertices of triangles in different tiles get UVs apart: the tile goes into the
    vertex tag (Texturing.triangle_uvs). collapse: (axis, value) of a streak part, whose
    triangles run over many tiles along that axis: every UV there is `value` (one texel
    column or row, unwrap_tiles). uv() of one vertex alone is its first triangle's (shift:
    raw UV0 -> (du, dv)); per triangle, use triangle()."""

    shift: dict = field(default_factory=dict)
    collapse: tuple | None = None
    drifted: bool = False  # a coarse LOD's part laid though it crosses (_finer_in_a_tile)

    def _place(self, u: float, v: float, tile) -> tuple[float, float]:
        out = [min(1.0, max(0.0, c - t)) for c, t in zip((u, v), tile)]
        if self.collapse is not None:
            out[self.collapse[0]] = self.collapse[1]
        return out[0], out[1]

    def uv(self, raw: tuple[float, float]) -> tuple[float, float]:
        return self._place(*super().uv(raw), self.shift.get(tuple(raw), (0.0, 0.0)))

    def tile(self, raw_tri) -> tuple[int, int]:
        """The tile a triangle (its raw UV0s) is laid from: its UV centroid's (0 along a
        collapsed axis)."""
        uvs = [super(TileWrapped, self).uv(r) for r in raw_tri]
        tile = [math.floor(sum(c[a] for c in uvs) / len(uvs)) for a in (0, 1)]
        if self.collapse is not None:
            tile[self.collapse[0]] = 0
        return tile[0], tile[1]

    def triangle(self, raw_tri) -> list[tuple[float, float]]:
        """The UVs of one triangle (its raw UV0s), inside the 0..1 tile."""
        tile = self.tile(raw_tri)
        return [self._place(*super(TileWrapped, self).uv(r), tile) for r in raw_tri]


def triangle_uv(m: fm.SubMaterial, raw_tri) -> list[tuple[float, float]]:
    """The UVs of one triangle (its raw UV0s) as Texturing lays it on the atlas: a tiling lamp
    part's per triangle (TileWrapped.triangle), else each vertex's own."""
    if isinstance(m, TileWrapped):
        return m.triangle(raw_tri)
    return [m.uv(r) for r in raw_tri]


def _tile_samples(n: int = 8) -> np.ndarray:
    """Barycentric points a triangle is sampled at for the share of it outside its tile
    (unwrap_tiles): the centres of its n x n sub-triangles, one per equal area."""
    pts = [(i + 1 / 3, j + 1 / 3) for i in range(n) for j in range(n - i)]
    pts += [(i + 2 / 3, j + 2 / 3) for i in range(n) for j in range(n - i - 1)]
    a = np.array(pts) / n
    return np.stack([a[:, 0], a[:, 1], 1 - a.sum(1)], 1)


_TILE_SAMPLES = _tile_samples()


def _outside_share(uv: np.ndarray, axes) -> float:
    """Share of the UV area of triangles `uv` (n, 3, 2) that lies outside the tile of each
    triangle's UV centroid along `axes` (all triangles alike when none has an area)."""
    tile = np.floor(uv.mean(1))
    pts = np.einsum("sk,tkc->tsc", _TILE_SAMPLES, uv) - tile[:, None, :]
    out = ((pts[..., axes] < 0) | (pts[..., axes] > 1)).any(2).mean(1)
    d1, d2 = uv[:, 1] - uv[:, 0], uv[:, 2] - uv[:, 0]
    area = np.abs(d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0])
    if area.sum() <= 0:
        area = np.ones(len(uv))
    return float((out * area).sum() / area.sum())


def _streak_value(uv: np.ndarray, axis: int, image: np.ndarray | None) -> float:
    """The atlas coordinate a streak part's long axis is laid on (unwrap_tiles): the texel
    column (axis 0; a row for axis 1) closest to the mean of each row it crosses over the
    whole atlas, which is what Forza's sampler shows of a texture repeated many times along
    that axis (the lowest mip). 0.5 without the atlas."""
    if image is None:
        return 0.5
    img = image.astype(float) if axis == 0 else image.transpose(1, 0, 2).astype(float)
    n = img.shape[0]
    other = uv[..., 1 - axis] - np.floor(uv[..., 1 - axis].mean(1))[:, None]
    lo = int(np.clip(math.floor(other.min() * n), 0, n - 1))
    hi = int(np.clip(math.ceil(other.max() * n), lo + 1, n))
    rows = img[lo:hi]  # (rows, columns, 4)
    err = ((rows - rows.mean(1, keepdims=True)) ** 2).sum((0, 2))
    return (int(err.argmin()) + 0.5) / img.shape[1]


def _finer_in_a_tile(section, sub, m: fm.SubMaterial) -> bool:
    """Whether the finer LODs of a subsection's part (same section and technique, a lower LOD)
    lie in one tile, every triangle inside it: the part doesn't tile, a coarse LOD's UVs only
    drift over the tile's edge."""
    tiles = set()
    for other in section.subsections:
        if other.material != sub.material or other.lod >= sub.lod or not other.triangles():
            continue
        pool = section.vertices_for(other)
        uv = np.array([[m.uv(pool[i].uv0) for i in t] for t in other.triangles()], float)
        if _outside_share(uv, [0, 1]) > 0:
            return False
        tiles |= {tuple(t) for t in np.floor(uv.mean(1)).astype(int).tolist()}
    return len(tiles) == 1


def unwrap_tiles(section, sub, m: fm.SubMaterial, image: np.ndarray | None = None) -> TileWrapped | None:
    """A tiling lamp part (UVs past 0..1) laid into the 0..1 tile triangle by triangle
    (TileWrapped): an ordinary textured part. The FM4 Mustang GT's round head lamp bowls
    (`textured_reflector`, u -2.9 to 3.9) sit in tiles -3, 0 and 3; drawn as one flat colour
    (_tiling_swatch) they were plain white domes. Each triangle takes the tile its UV
    centroid is in, and what lies past that tile is clamped into it: at most
    TILE_CROSS_SHARE of the part's UV area (the KIA Forte Koup's bowls 0.4%, a mesh
    continuous across a tile edge). A streak part, whose triangles run over many tiles along
    one axis (median span a tile or more) and stay inside one along the other, is laid on
    one texel column or row (_streak_value; `image`: the Lights atlas, (h, w, 4)): the Ford
    Shelby GT500 13's tail strips repeat a red band 187 times along u, which Forza draws as
    the band's rows. A coarse LOD's part whose finer LODs lie in one tile (_finer_in_a_tile) is
    laid triangle by triangle whatever it clamps: decimated, its UVs drift over the tile's edge
    (the Dodge Viper SRT-10 03's LOD 5 reflector, u -0.06 to 0.15 against its finer LODs' 0.01
    to 0.84, 41% of its UV area past the edge; the Ferrari F50's LOD 3 head lamps 27%).
    None otherwise (_tiling_swatch: one flat colour)."""
    import dataclasses

    pool = section.vertices_for(sub)
    tris = sub.triangles()
    if not tris:
        return None
    uv = np.array([[m.uv(pool[i].uv0) for i in t] for t in tris], float)
    collapse, drifted = None, False
    if _outside_share(uv, [0, 1]) > TILE_CROSS_SHARE and not (drifted := _finer_in_a_tile(section, sub, m)):
        long = np.median(uv.max(1) - uv.min(1), 0) >= 1.0
        if long.sum() != 1:
            return None
        axis = int(np.argmax(long))
        if _outside_share(uv, [1 - axis]) > TILE_CROSS_SHARE:
            return None
        collapse = (axis, _streak_value(uv, axis, image))
    base = {f.name: getattr(m, f.name) for f in dataclasses.fields(fm.SubMaterial)}
    base["kind"] = "textured"
    wrapped = TileWrapped(**base, collapse=collapse, drifted=drifted)
    laid = np.array([wrapped.triangle([pool[i].uv0 for i in t]) for t in tris], float)
    for t in tris:
        tile = wrapped.tile([pool[i].uv0 for i in t])
        for i in t:
            wrapped.shift.setdefault(tuple(pool[i].uv0), tile)
    wrapped.bounds = (*laid.reshape(-1, 2).min(0).tolist(), *laid.reshape(-1, 2).max(0).tolist())
    return wrapped


def resolve_lamp(section, sub, classifier=None, atlases: fm.AtlasCache | None = None) -> fm.SubMaterial:
    """fm.resolve, with a tiling Lights subsection unwrapped (unwrap_tiles) when it can be: what
    lenses and lights sample of a lamp part is what Texturing draws (atlases: the car's, for a
    streak part's texel column)."""
    m = fm.resolve(section, sub, classifier or fm.classify)
    if m.kind == "tiling" and fm.base_family(m.family or "") == fm.LIGHTS:
        return unwrap_tiles(section, sub, m, lights_image(atlases)) or m
    return m


def lights_image(atlases: fm.AtlasCache | None) -> np.ndarray | None:
    """The Lights atlas of `atlases` as (h, w, 4) uint8 (None without it)."""
    if atlases is None:
        return None
    try:
        w, h, rgba = atlases.get(fm.LIGHTS)
    except (FileNotFoundError, OSError):
        return None
    return np.frombuffer(bytes(rgba), np.uint8).reshape(h, w, 4)
