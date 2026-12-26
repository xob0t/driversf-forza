"""Forza model-label lettering. Source scenes and shader references in research/gui-assets.md."""

from __future__ import annotations

import os
import struct
import zipfile
from contextlib import closing
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.formats import anark

# fontmap.xml and TEXT_CAR_MODEL on the *visible* Car Details labels:
# FM4 104_c_car_details object 138, FH1 object 27. Both have tracking 0.
_XBOX = {"FM4": ("d_vector_aa.dt", 255), "FH1": ("a_vector_aa.dt", 233)}


@dataclass
class Glyph:
    advance: float
    triangles: np.ndarray  # (n, 3, 4) signed x, y, u, v in em space

    @cached_property
    def bounds(self):
        from dsfforza.convert.fh4_gauges import _glyph_contour_xy

        # AA fins can extend well outside the ink. Fit the actual curves.
        contour = _glyph_contour_xy(self.triangles)
        if contour is None:
            return None
        x, y = contour
        return np.array([x.min(), -y.max(), x.max(), -y.min()])


@dataclass
class Face:
    glyphs: dict[str, Glyph]
    space: float
    gray: int
    kern: dict[str, float] | None = None  # Xbox MeasureChar has no pair table

    def layout(self, text: str):
        pen = 0.0
        prev = ""
        run = []
        for char in text.upper().replace("\xa0", " "):
            if self.kern:
                pen += self.kern.get(prev + char, 0.0)
            prev = char
            if char == " ":
                pen += self.space
                continue
            glyph = self.glyphs.get(char)
            if glyph is None or glyph.bounds is None:
                return []
            run.append((pen, glyph))
            pen += glyph.advance
        return run

    def render(self, text: str, box: tuple[int, int]) -> np.ndarray | None:
        """One line, one scale. Cropping to ink cancels the common baseline and x origin."""
        run = self.layout(text)
        if not run:
            return None
        bounds = np.stack([g.bounds + (pen, 0, pen, 0) for pen, g in run])
        lo, hi = bounds[:, :2].min(0), bounds[:, 2:].max(0)
        if (hi <= lo).any():
            return None
        scale = min(box / (hi - lo))
        width, height = np.minimum(box, np.ceil((hi - lo) * scale).astype(int))
        tris = np.concatenate([g.triangles for _, g in run])
        xy = tris[:, :, :2].copy()
        # Same half-em origin as _glyph_contour_xy; on Xbox it cancels in the crop.
        xy[:, :, 0] = (
            np.abs(xy[:, :, 0]) - 0.5 + np.repeat([p for p, _ in run], [len(g.triangles) for _, g in run])[:, None]
        )
        xy[:, :, 1] *= -1
        xy = (xy - (lo + hi) / 2) * scale + np.array([width, height]) / 2
        coverage = _xbox_coverage if self.kern is None else _fh4_coverage
        alpha = np.rint(255 * coverage(xy, tris, width, height)).astype(np.uint8)
        if not alpha.any():
            return None
        rgba = np.empty((*alpha.shape, 4), np.uint8)
        rgba[:, :, :3] = self.gray
        rgba[:, :, 3] = alpha
        return rgba


def _xbox_coverage(xy, tris, width, height):
    from dsfforza.convert.dash_scene import _rasterize_curves_batch

    # dash_scene.Canvas.triangles' 4 x 4 coverage, including straight interiors (u=0).
    ss = 4
    cov = np.zeros((height * ss, width * ss), np.float32)
    for sign in (1, -1):
        mask = tris[:, 0, 0] * sign > 0
        _rasterize_curves_batch(cov, xy[mask] * ss, tris[mask, :, 2:], sign=sign)
    return cov.reshape(height, ss, width, ss).mean((1, 3))


def _fh4_coverage(xy, tris, width, height):
    """Batched fh4_gauges._vfont_coverage for UI faces outside the gauge whitelist.
    PS 0x56c9970 uses coarse derivatives at the even corner of each 2x2 pixel quad.
    """
    lo = np.maximum(0, np.floor(xy.min(1)).astype(int))
    size = np.maximum(0, np.minimum((width, height), np.ceil(xy.max(1)).astype(int)) - lo)
    basis = xy[:, :2] - xy[:, 2:3]
    counts = size.prod(1) * (np.linalg.det(basis) != 0)
    t = np.repeat(np.arange(len(tris)), counts)
    n = np.arange(len(t)) - (counts.cumsum() - counts)[t]
    x, y = (lo[t] + np.column_stack((n % size[t, 0], n // size[t, 0]))).T
    inv = np.linalg.inv(basis[t])
    delta = np.column_stack((x, y)) + 0.5 - xy[t, 2]
    weights = np.einsum("ij,ijk->ik", delta, inv)
    inside = (weights >= 0).all(1) & (weights.sum(1) <= 1)
    t, x, y = t[inside], x[inside], y[inside]
    attrs = np.dstack((tris[t, :, 2:], np.sign(tris[t, :, 0])))
    grad = inv[inside] @ (attrs[:, :2] - attrs[:, 2:3])
    sample = attrs[:, 2] + np.einsum("ij,ijk->ik", delta[inside], grad)

    def distance(values):
        u, v, sign = values.T
        return (v - u * u) * sign

    corner = sample - (x & 1)[:, None] * grad[:, 0] - (y & 1)[:, None] * grad[:, 1]
    d00 = distance(corner)
    length = np.hypot(distance(corner + grad[:, 0]) - d00, distance(corner + grad[:, 1]) - d00)
    d = distance(sample)
    alpha = np.where(length > 0, np.clip(0.5 + d / np.where(length > 0, length, 1), 0, 1), d > 0)
    transmittance = np.ones((height, width))
    np.multiply.at(transmittance, (y, x), 1 - alpha)
    return 1 - transmittance


def read_xbox(data: bytes, game: str) -> Face:
    font = anark.load_font(data)
    glyphs = {chr(c): Glyph(g.advance, g.verts[g.tris].astype(float)) for c, g in font.glyphs.items()}
    return Face(glyphs, font.header[0], _XBOX[game][1])


def xbox_face(game: str, isos=None) -> Face | None:
    """Read a dashboard extraction or the build's discs, without populating the shared cache."""
    from dsfforza.build.forza_roster import discs_of
    from dsfforza.formats.forzazip import ForzaZip
    from dsfforza.formats.xiso import XIso

    if game not in _XBOX:
        return None
    filename = _XBOX[game][0]
    root = Path(os.environ.get("DSFFORZA_CACHE_DIR") or REPO / "out/cache")
    path = root / game.lower() / "dash_media/fonts" / filename
    if path.is_file():
        try:
            return read_xbox(path.read_bytes(), game)
        except (OSError, ValueError, AssertionError, IndexError, struct.error):
            pass
    for disc in discs_of(isos, game):
        try:
            with closing(XIso(disc)) as image, image.open(image.find("media/ui/fonts.zip")) as stream:
                archive = ForzaZip(stream)
                return read_xbox(archive.read(filename), game)
        except (OSError, ValueError, AssertionError, LookupError, struct.error, zipfile.BadZipFile):
            continue
    return None


@lru_cache(maxsize=1)
def _fh4_face(path: Path, _stamp: tuple[int, int]) -> Face:
    from dsfforza.convert.fh4_gauges import read_vfont

    with zipfile.ZipFile(path) as z:
        header = z.read("Horizon_A.vfont")
        font = read_vfont(header, z.read("Horizon_A.vfont0"))
    if font.family != "Horizon_A":
        raise ValueError("Unexpected FH4 model label face")
    # read_vfont validates the pair block but retains only its keys for the gauges.
    end = 196 + 28 * len(font.glyphs)
    kern = {chr(a) + chr(b): v for a, b, v in struct.iter_unpack("<IIf", header[end:-12])}
    glyphs = {c: Glyph(g.advance, g.triangles) for c, g in font.glyphs.items()}
    # Keep Shared_CarSelect's Horizon_A. On DSF's dark panel use A_PostRaceCarReward's
    # A_Color_SubHeader_Text (#FFFFFFFF), also the colour of both FH4 HUD text styles.
    return Face(glyphs, glyphs[" "].advance, 0xFF, kern)


def fh4_face(path: Path) -> Face | None:
    try:
        stat = path.stat()
        return _fh4_face(path, (stat.st_size, stat.st_mtime_ns))
    except (OSError, ValueError, LookupError, struct.error, zipfile.BadZipFile):
        return None
