"""Single-axis Tach rectangles and static rectangular Path geometry (#935 Part 9B)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert.fh4_gauges.geometry import _element_transform, _parse_rto

type Keys = tuple[tuple[float, float], ...]
type Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class _Edge:
    # Distance along an outward-facing axis. Over each key interval u in [0,1],
    # p(u) = p0 + (p1 - p0 - q) u + q u², q from the size * scale product.
    pos: np.ndarray
    q: np.ndarray

    def monotone(self) -> bool:
        # The two endpoint derivatives are delta +/- q. Holds are permissible.
        return bool(np.all(np.diff(self.pos) >= np.abs(self.q)))

    def crossing(self, times: np.ndarray, target: np.ndarray) -> np.ndarray:
        """First time p >= target. Rationalize the quadratic root to avoid cancellation."""
        result = np.where(target <= self.pos[0], 0.0, 1.0)
        active = (target > self.pos[0]) & (target <= self.pos[-1])
        j = np.searchsorted(self.pos, target[active], side="left") - 1
        distance = target[active] - self.pos[j]
        q = self.q[j]
        b = self.pos[j + 1] - self.pos[j] - q
        u = 2 * distance / (b + np.sqrt(np.maximum(0, b * b + 4 * q * distance)))
        result[active] = times[j] + u * (times[j + 1] - times[j])
        return result


@dataclass(frozen=True)
class Wipe:
    axis: int
    times: np.ndarray
    near: _Edge  # negated left (or top)
    far: _Edge
    cross: tuple[float, float]

    def bounds(self, offset: tuple[float, float], index: int) -> Box:
        lo, hi = -self.near.pos[index], self.far.pos[index]
        a, b = self.cross
        x, y = offset
        if self.axis:
            return x + a, y + lo, x + b, y + hi
        return x + lo, y + a, x + hi, y + b

    def thresholds(self, pixels: np.ndarray, offset: float, scale: float) -> np.ndarray:
        """Invert the VS 0x5a688c0 AA ramp at half the change in coverage."""

        def coverage(i):
            lo = (offset - self.near.pos[i]) * scale
            hi = (offset + self.far.pos[i]) * scale
            if hi == lo:  # A collapsed rectangle emits no fragments.
                return np.zeros_like(pixels, dtype=float)
            return np.clip(np.minimum(pixels + 1 - lo, hi - pixels), 0, 1)

        mid = (coverage(0) + coverage(-1)) / 2
        # min(1, x + 1 - left, right - x) reaches mid when BOTH edges do.
        t_left = self.near.crossing(self.times, offset - (pixels + 1 - mid) / scale)
        t_right = self.far.crossing(self.times, (pixels + mid) / scale - offset)
        return np.maximum(t_left, t_right)


def _values(times: np.ndarray, base: float, keys: Keys) -> np.ndarray:
    if not keys or keys[0][0] > 0:
        keys = ((0.0, base), *keys)
    t, v = zip(*keys, strict=True)
    return np.interp(times, t, v)


def _edges(times, layout, origin, size, scale, shift, keys):
    w = _values(times, size, keys.get("size", ()))
    s = _values(times, scale, keys.get("scale", ()))
    x = layout + _values(times, shift, keys.get("shift", ()))
    if np.any(w < 0) or np.any(s < 0):
        return None
    q = np.diff(w) * np.diff(s)
    near = _Edge(-x - origin * w * (1 - s), origin * q)
    far = _Edge(x + w * (origin + (1 - origin) * s), (1 - origin) * q)
    if not all(np.isfinite(e.pos).all() and np.isfinite(e.q).all() and e.monotone() for e in (near, far)):
        return None
    if near.pos[0] == near.pos[-1] and far.pos[0] == far.pos[-1]:
        return None
    return near, far


def rectangle(node: ET.Element, axis: int, keys: dict[str, Keys]) -> Wipe | None:
    """Prove nested screen-space rectangles on the union of all property key times."""
    transform = _element_transform(node, "Rectangle")
    origin = _parse_rto(node)
    if transform is None or transform[4] or origin is None:
        return None
    layout = (float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0)))
    size = (float(node.attrib["Width"]), float(node.attrib["Height"]))
    if not all(map(math.isfinite, (*layout, *size))) or min(size) < 0:
        return None
    times = np.array(sorted({0.0, 1.0} | {t for curve in keys.values() for t, _ in curve}))
    edges = _edges(times, layout[axis], origin[axis], size[axis], transform[axis], transform[axis + 2], keys)
    other = 1 - axis
    extent = size[other] * transform[other]
    start = layout[other] + transform[other + 2] + origin[other] * (size[other] - extent)
    if edges is None or extent <= 0 or not math.isfinite(start + extent):
        return None
    return Wipe(axis, times, *edges, (start, start + extent))


# Blend emits absolute M x,y L x,y x,y x,y z. Do not infer a rectangle
# from the bounds of a curve, a bow tie or an open/overlapping figure.
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_POINT = rf"({_NUMBER})\s*,\s*({_NUMBER})"
_RECT = re.compile(rf"\s*M\s*{_POINT}\s*L\s*{_POINT}\s+(?:L\s*)?{_POINT}\s+(?:L\s*)?{_POINT}\s*[zZ]\s*")


def _subpaths(data: str) -> list[Box] | None:
    boxes: list[Box] = []
    pos = 0
    while pos < len(data):
        match = _RECT.match(data, pos)
        if not match:
            return None
        pos = match.end()
        coords = tuple(map(float, match.groups()))
        if not all(map(math.isfinite, coords)):
            return None
        points = list(zip(coords[::2], coords[1::2], strict=True))
        xs, ys = sorted(set(coords[::2])), sorted(set(coords[1::2]))
        if len(xs) != 2 or len(ys) != 2 or len(set(points)) != 4:
            return None
        if any(x != u and y != v for (x, y), (u, v) in zip(points, points[1:] + points[:1], strict=True)):
            return None
        if any(a < xs[1] and xs[0] < c and b < ys[1] and ys[0] < d for a, b, c, d in boxes):
            return None
        boxes.append((xs[0], ys[0], xs[1], ys[1]))
    return boxes or None


def path_rects(data: str, bounds: Box) -> list[Box] | None:
    """Stretch=Fill maps the union bounds (including nonzero minima) to the layout rect."""
    boxes = _subpaths(data)
    if not boxes:
        return None
    x0, y0, x1, y1 = bounds
    left = min(r[0] for r in boxes)
    top = min(r[1] for r in boxes)
    sx = (x1 - x0) / (max(r[2] for r in boxes) - left)
    sy = (y1 - y0) / (max(r[3] for r in boxes) - top)
    return [
        (x0 + (a - left) * sx, y0 + (b - top) * sy, x0 + (c - left) * sx, y0 + (d - top) * sy) for a, b, c, d in boxes
    ]
