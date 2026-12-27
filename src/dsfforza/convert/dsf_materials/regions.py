"""Split UV islands into regions and pack their rectangles into the chassis atlas."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import numpy as np

# --- atlas layout -------------------------------------------------------------------

SOLID_CELL = 8  # destination texels per solid-colour cell
PAD = 4  # destination texels of real neighbouring content around each region
ALIGN = 4  # DXT block alignment
MIN_GAP = 2  # source texels of empty seam needed to cut regions apart
# Large nodamage pictures drawn over the outside of the car. The atlas packs every
# region at one scale, so a picture spread over a large surface gets as few texels per
# metre as Forza gave it relative to the rest, halved or worse by the pack: the F50's
# engine, a 198 x 137 picture over 1.37 m2 under the rear window, came out at 68 texels/m
# (Forza's own LOD 1 texture: 131), while its 2 cm badges kept 500 to 1800. A region whose
# triangles outside the cabin (CABIN_SECTIONS) cover FLOOR_MIN_AREA or more of the car is
# packed at no fewer than FLOOR_DENSITY DSF texels per metre over them, never above its
# Forza resolution; the rest of the atlas pays for it through the uniform scale. Only a
# region whose outside triangles use FLOOR_MIN_COVER of its texels or more: one that
# merges the picture with other artwork (find_regions cuts only along empty seams) would
# raise all of it (the Zonda R's 236 x 818, 4% used by the outside triangles, would take
# half the atlas). At most FLOOR_MAX_SHARE of the atlas goes to raised regions (their
# floors shrink together past that). The cabin stays at the uniform scale: the exterior's
# low-detail cabin covers 3 to 9 m2 at Forza's lowest densities and doesn't fit raised
# (the F50's would take more than the whole atlas at Forza's resolution).
FLOOR_DENSITY = 120.0
FLOOR_MIN_AREA = 0.25
FLOOR_MIN_COVER = 0.4
FLOOR_MAX_SHARE = 0.15
CABIN_SECTIONS = re.compile(r"(interior|seat[lr]?|steering_wheel|cage\w*|driver\w*)", re.I)


@dataclass
class Region:
    """A rectangle of a Forza atlas copied into the DSF atlas at `scale`."""

    family: str
    src: tuple[int, int, int, int]  # x0, y0, x1, y1 in source texels
    dst: tuple[int, int] = (0, 0)  # top-left of the padded block in the DSF atlas
    size: tuple[int, int] = (0, 0)  # padded block size in DSF texels
    scale: float = 0.0  # DSF texels per source texel (Texturing._pack)
    floor: float = 0.0  # the least scale it may get (Texturing._floors; 0: the family's)

    def map(
        self, u: float, v: float, src_size: tuple[int, int], scale: float, atlas: tuple[int, int]
    ) -> tuple[float, float]:
        x = self.dst[0] + PAD + (u * src_size[0] - self.src[0]) * scale
        y = self.dst[1] + PAD + (v * src_size[1] - self.src[1]) * scale
        return x / atlas[0], y / atlas[1]


def _groups(ids: list[int], boxes, axis: int) -> list[list[int]]:
    """Split box ids along one axis wherever an empty seam of MIN_GAP texels
    separates them."""
    order = sorted(ids, key=lambda i: boxes[i][axis])
    groups, end = [], None
    for i in order:
        if end is None or boxes[i][axis] >= end + MIN_GAP:
            groups.append([])
            end = boxes[i][axis + 2]
        groups[-1].append(i)
        end = max(end, boxes[i][axis + 2])
    return groups


def _area(b) -> int:
    return (b[2] - b[0]) * (b[3] - b[1])


def _bbox(a, b):
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _best_split(ids: list[int], boxes, gain: float = 0.85, min_area: int = 64 * 64) -> list[list[int]] | None:
    """For a group with no empty seam (an L shape, say): split the boxes by
    centre along x or y where the two halves' bounding boxes have the least
    total area. The halves may overlap (texels get duplicated). None unless it
    saves at least 1 - `gain` of the area."""
    whole = (
        min(boxes[i][0] for i in ids),
        min(boxes[i][1] for i in ids),
        max(boxes[i][2] for i in ids),
        max(boxes[i][3] for i in ids),
    )
    if len(ids) < 2 or _area(whole) < min_area:
        return None
    best = None
    for axis in (0, 1):
        order = sorted(ids, key=lambda i: boxes[i][axis] + boxes[i][axis + 2])
        prefix, acc = [], None
        for i in order:
            acc = boxes[i] if acc is None else _bbox(acc, boxes[i])
            prefix.append(acc)
        acc = None
        for k in range(len(order) - 1, 0, -1):
            acc = boxes[order[k]] if acc is None else _bbox(acc, boxes[order[k]])
            total = _area(prefix[k - 1]) + _area(acc)
            if best is None or total < best[0]:
                best = (total, order[:k], order[k:])
    if best is None or best[0] > gain * _area(whole):
        return None
    return [best[1], best[2]]


def _find_regions_arr(triangles, src_size: tuple[int, int]) -> tuple[list[tuple[int, int, int, int]], np.ndarray]:
    """Array-native find_regions returning (rects, owner int64 ndarray)."""
    width, height = src_size
    try:
        uv = np.asarray(triangles, dtype=np.float64)
    except (ValueError, TypeError):
        uv = None
    if uv is None or uv.ndim != 3 or uv.shape[1:] != (3, 2) or np.isnan(uv).any():
        rects, owner_l = _find_regions_loop(triangles, src_size)
        return rects, np.asarray(owner_l, dtype=np.int64)
    us = np.minimum(1.0, np.maximum(0.0, uv[:, :, 0])) * width
    vs = np.minimum(1.0, np.maximum(0.0, uv[:, :, 1])) * height
    boxes = np.stack(
        (
            np.maximum(0, np.floor(us.min(axis=1)).astype(np.int64) - 1),
            np.maximum(0, np.floor(vs.min(axis=1)).astype(np.int64) - 1),
            np.minimum(width, np.ceil(us.max(axis=1)).astype(np.int64) + 1),
            np.minimum(height, np.ceil(vs.max(axis=1)).astype(np.int64) + 1),
        ),
        axis=1,
    )
    if not ((boxes[:, 2] >= boxes[:, 0]).all() and (boxes[:, 3] >= boxes[:, 1]).all()):
        rects, owner_l = _find_regions_loop(triangles, src_size)
        return rects, np.asarray(owner_l, dtype=np.int64)
    return _find_regions_np_arr(boxes)


def find_regions(triangles: list, src_size: tuple[int, int]) -> tuple[list[tuple[int, int, int, int]], list[int]]:
    """Recursive XY cut of the UV triangles' boxes (in source texels): split
    along empty seams until none is left, so every triangle lies inside one
    rectangle. Returns the rectangles (x0, y0, x1, y1) and each triangle's
    rectangle index. With numpy (_find_regions_np_arr) unless a UV is NaN or a box
    is inside out; then box by box (_find_regions_loop)."""
    rects, owner = _find_regions_arr(triangles, src_size)
    return rects, owner.tolist()


def _groups_np(ids, boxes, axis: int) -> list:
    """_groups for a box array with x1 >= x0, y1 >= y0: in the loop's sweep, the
    running end of a group is then the running end of all boxes so far (a new
    group starts at or past every earlier end, and its own end is past its
    start), so the seams are where a start reaches the earlier boxes' largest
    end + MIN_GAP."""
    order = ids[np.argsort(boxes[ids, axis], kind="stable")]  # sorted() is stable
    start, end = boxes[order, axis], boxes[order, axis + 2]
    seam = np.flatnonzero(start[1:] >= np.maximum.accumulate(end)[:-1] + MIN_GAP) + 1
    return np.split(order, seam)


def _best_split_np(ids, boxes, gain: float = 0.85, min_area: int = 64 * 64):
    """_best_split on a box array: prefix and suffix boxes by accumulated min /
    max; per axis the smallest total, at the largest k among equals (the loop
    goes down from the end and keeps the first), y only if strictly smaller."""
    b = boxes[ids]
    whole = (int(b[:, 0].min()), int(b[:, 1].min()), int(b[:, 2].max()), int(b[:, 3].max()))
    if len(ids) < 2 or _area(whole) < min_area:
        return None
    best = None
    for axis in (0, 1):
        order = ids[np.argsort(b[:, axis] + b[:, axis + 2], kind="stable")]
        s = boxes[order]
        lo, hi = np.minimum.accumulate(s[:, :2], axis=0), np.maximum.accumulate(s[:, 2:], axis=0)
        rlo = np.minimum.accumulate(s[::-1, :2], axis=0)[::-1]
        rhi = np.maximum.accumulate(s[::-1, 2:], axis=0)[::-1]
        head = (hi[:-1] - lo[:-1]).prod(axis=1)  # area of the boxes [0, k), k = 1 .. n - 1
        tail = (rhi[1:] - rlo[1:]).prod(axis=1)  # area of the boxes [k, n)
        total = head + tail
        k = len(total) - int(np.argmin(total[::-1]))  # the largest k with the smallest total
        if best is None or int(total[k - 1]) < best[0]:
            best = (int(total[k - 1]), order[:k], order[k:])
    if best is None or best[0] > gain * _area(whole):
        return None
    return [best[1], best[2]]


def _find_regions_np_arr(boxes) -> tuple[list[tuple[int, int, int, int]], np.ndarray]:
    """find_regions' cut on a box array (_groups_np, _best_split_np): the same
    rectangles in the same order, returning owner as an int64 array."""
    rects, owner = [], np.zeros(len(boxes), dtype=np.int64)
    stack = [(np.arange(len(boxes)), 0)]
    while stack:
        ids, axis = stack.pop()
        if not len(ids):
            continue
        for a in (axis, 1 - axis):
            groups = _groups_np(ids, boxes, a)
            if len(groups) > 1:
                stack.extend((g, 1 - a) for g in groups)
                break
        else:
            halves = _best_split_np(ids, boxes)
            if halves:
                stack.extend((g, axis) for g in halves)
                continue
            b = boxes[ids]
            owner[ids] = len(rects)
            rects.append((int(b[:, 0].min()), int(b[:, 1].min()), int(b[:, 2].max()), int(b[:, 3].max())))
    return rects, owner


def _find_regions_loop(triangles: list, src_size: tuple[int, int]) -> tuple[list[tuple[int, int, int, int]], list[int]]:
    """find_regions box by box."""
    width, height = src_size
    boxes = []
    for tri in triangles:
        us = [min(1.0, max(0.0, u)) * width for u, _ in tri]
        vs = [min(1.0, max(0.0, v)) * height for _, v in tri]
        boxes.append(
            (
                max(0, math.floor(min(us)) - 1),
                max(0, math.floor(min(vs)) - 1),
                min(width, math.ceil(max(us)) + 1),
                min(height, math.ceil(max(vs)) + 1),
            )
        )
    rects, owner = [], [0] * len(boxes)
    stack = [(list(range(len(boxes))), 0)]
    while stack:
        ids, axis = stack.pop()
        if not ids:
            continue
        for a in (axis, 1 - axis):
            groups = _groups(ids, boxes, a)
            if len(groups) > 1:
                stack.extend((g, 1 - a) for g in groups)
                break
        else:
            halves = _best_split(ids, boxes)
            if halves:
                stack.extend((g, axis) for g in halves)
                continue
            rect = (
                min(boxes[i][0] for i in ids),
                min(boxes[i][1] for i in ids),
                max(boxes[i][2] for i in ids),
                max(boxes[i][3] for i in ids),
            )
            for i in ids:
                owner[i] = len(rects)
            rects.append(rect)
    return rects, owner


def _round_up(n: float, step: int = ALIGN) -> int:
    return -(-int(math.ceil(n)) // step) * step


def skyline_pack(sizes: list[tuple[int, int]], width: int, height: int) -> list[tuple[int, int]] | None:
    """Skyline bottom-left packing, largest first: each rectangle goes where
    its far edge ends up lowest. None if they don't fit."""
    order = sorted(range(len(sizes)), key=lambda i: (-max(sizes[i]), -sizes[i][0] * sizes[i][1]))
    sky = [(0, 0, width)]  # segments (x, y, w), left to right
    pos: list[tuple[int, int] | None] = [None] * len(sizes)
    for i in order:
        w, h = sizes[i]
        best = None
        for k, (x, _, _) in enumerate(sky):
            if x + w > width:
                break
            y, end, j = 0, x + w, k
            while j < len(sky) and sky[j][0] < end:
                y = max(y, sky[j][1])
                j += 1
            if y + h <= height and (best is None or (y + h, x) < (best[1] + h, best[0])):
                best = (x, y)
        if best is None:
            return None
        x, y = best
        pos[i] = best
        new = []
        for sx, sy, sw in sky:
            if sx + sw <= x or sx >= x + w:
                new.append((sx, sy, sw))
                continue
            if sx < x:
                new.append((sx, sy, x - sx))
            if sx + sw > x + w:
                new.append((x + w, sy, sx + sw - x - w))
        new.append((x, y + h, w))
        new.sort()
        sky = []
        for seg in new:
            if sky and sky[-1][1] == seg[1] and sky[-1][0] + sky[-1][2] == seg[0]:
                sky[-1] = (sky[-1][0], seg[1], sky[-1][2] + seg[2])
            else:
                sky.append(seg)
    return pos  # type: ignore[return-value]
