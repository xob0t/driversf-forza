"""Baked wheel sky and occlusion by the body over a steering turn."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from dsfforza.formats import carbin

from ._materials import is_blur_disc

# Baked sky term (s0.w) of the wheel model. Forza's wheel vertices carry no AO byte
# (all 0 on the 40 testdrive cars), so vertex_sky gave every wheel vertex
# DEFAULT_AO x the hemisphere factor of its wheel-local normal: about 0.42 on the rim
# face, the back of the spokes and the inside of the barrel alike. Vanilla wheels bake
# their own occlusion (wheel parts of the 140 four-wheeled vanilla vehicles, exterior
# entry, median of per-vehicle medians): outward faces 0.64, inward faces 0.02, the
# barrel's inside 0.15, the tread 0.29, with no up/down term (the wheel turns). With
# the flat 0.42 the inside of a wheel lit like its face: the 205 T16's white rim read
# as a plain disc, its holes showing the white barrel behind (research/wheels.md,
# "Wheel shading"). Each escaping ray points above the horizon for half a
# revolution. Its upper half-turn is then clipped against the body at each hub
# sharing the part (research/wheels.md, "Wheel sky term", #525).
WHEEL_SKY_OPEN = 0.5
# The isolated wheel has no arch. tools/re/sky_bake.py varies this diagnostic
# weight for exits through the sides of the voxel box. Ports test ALL exits.
WHEEL_SKY_SIDE = 1.0
WHEEL_AO_RAYS = 24
WHEEL_AO_VOXEL = 0.003  # metres
WHEEL_AO_SKIP = 3  # voxels
WHEEL_AO_BLOCK = 16  # ray steps at a time


def _hemisphere(count: int):
    """Cosine-weighted unit vectors about +z (Hammersley points)."""
    import numpy as np

    k = np.arange(count)
    u = (k + 0.5) / count
    v = np.array([int(f"{n:016b}"[::-1], 2) / 65536.0 for n in k])
    r, phi = np.sqrt(u), 2 * np.pi * v
    return np.stack([r * np.cos(phi), r * np.sin(phi), np.sqrt(1 - u)], 1)


_VOXEL_UV_CACHE: dict[int, tuple] = {}
_VOXEL_UV_CACHE_MAX = 64


def _voxel_uv(n: int):
    hit = _VOXEL_UV_CACHE.get(n)
    if hit is None:
        import numpy as np

        i, j = np.mgrid[0 : n + 1, 0 : n + 1]
        keep = i + j <= n
        hit = ((i[keep] / n)[None, :], (j[keep] / n)[None, :])
        if len(_VOXEL_UV_CACHE) >= _VOXEL_UV_CACHE_MAX:
            _VOXEL_UV_CACHE.clear()
        _VOXEL_UV_CACHE[n] = hit
    return hit


def wheel_sky(points, normals, triangles, *, arches=()) -> list[float]:
    """s0.w for wheel vertices (DSF wheel frame: outboard +x): WHEEL_SKY_OPEN x the
    unoccluded share of each vertex's hemisphere, the wheel's own `triangles`
    ((n, 3, 3) positions) as occluders and the inboard half-space closed.
    Each arch is the body in one hub frame. Average the clear upper arc
    of each surviving ray over all instances of this part."""
    import numpy as np

    pts = np.asarray(points, float).reshape(-1, 3)
    if not len(pts):
        return []
    nrm = np.asarray(normals, float).reshape(-1, 3)
    nrm = nrm / np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    pn = np.ascontiguousarray(np.hstack((pts, nrm)))
    _, uniq_idx, inv_idx = np.unique(
        pn.view(np.dtype((np.void, pn.dtype.itemsize * 6))).ravel(),
        return_index=True,
        return_inverse=True,
    )
    if len(uniq_idx) < len(pts):
        pts, nrm = pts[uniq_idx], nrm[uniq_idx]
    else:
        inv_idx = None
    tri = np.asarray(triangles, float).reshape(-1, 3, 3)
    h = WHEEL_AO_VOXEL
    from dsfforza import _accel

    side = 1.0 if arches else WHEEL_SKY_SIDE
    light = _accel.wheel_rays(pts, nrm, tri, _hemisphere(WHEEL_AO_RAYS), h, WHEEL_AO_SKIP, WHEEL_AO_BLOCK, side)
    if light is None:
        light = _wheel_rays_py(pts, nrm, tri, h, side)
    if arches:
        _shade_escapes(light, pts, nrm, arches)
    vis = light.mean(axis=1)
    if inv_idx is not None:
        vis = vis[inv_idx]
    return [round(float(WHEEL_SKY_OPEN * v), 4) for v in vis]


def _wheel_rays_py(pts, nrm, tri, h: float, side: float):
    import numpy as np

    corners = np.concatenate([tri.reshape(-1, 3), pts])
    lo = corners.min(0) - 2 * h
    dims = np.ceil((corners.max(0) + 2 * h - lo) / h).astype(int) + 1
    d0, d1, d2 = int(dims[0]), int(dims[1]), int(dims[2])
    grid = np.zeros((d0, d1, d2), bool)
    solid = grid.reshape(-1)
    if len(tri):  # each triangle sampled at half-voxel spacing
        a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
        ba, ca = b - a, c - a
        longest = np.max([np.linalg.norm(ba, axis=1), np.linalg.norm(c - b, axis=1), np.linalg.norm(ca, axis=1)], 0)
        steps = np.maximum(1, np.ceil(longest / (0.5 * h)).astype(int))
        dim_t = (d0, d1, d2)
        for n in np.unique(steps):
            sel = steps == n
            fu, fv = _voxel_uv(int(n))
            # Per axis, a + fu (b - a) + fv (c - a) and its voxel, in place.
            cell = None
            for x in range(3):
                ax = a[sel, x][:, None]
                s = fu * ba[sel, x][:, None]
                s += ax
                s += fv * ca[sel, x][:, None]
                s -= lo[x]
                s /= h
                k = np.floor(s, out=s).astype(np.int32)
                cell = k if cell is None else cell * dim_t[x] + k
            solid[cell.reshape(-1)] = True
    dirs = _wheel_directions(nrm)
    pos = np.repeat(pts + nrm * h, WHEEL_AO_RAYS, 0)
    light = np.zeros(len(dirs))  # per ray: 1 out of the wheel's face, WHEEL_SKY_SIDE out of its side
    # Each ray steps h along its direction until it leaves the grid, or (once
    # WHEEL_AO_SKIP voxels out) enters a wheel voxel, for at most the grid's
    # diagonal; inboard rays are the car's (closed). The steps go WHEEL_AO_BLOCK
    # at a time: add.accumulate adds `step` in order, as one step after another.
    ticks, travelled, length = [], 0.0, float(np.linalg.norm(dims * h))
    while travelled < length:
        ticks.append(travelled >= WHEEL_AO_SKIP * h)  # per step: hits count
        travelled += h
    ticks = np.array(ticks, bool)
    idx = np.flatnonzero(dirs[:, 0] >= 0)
    pos = [np.ascontiguousarray(pos[idx, x]) for x in range(3)]
    step = [dirs[idx, x] * h for x in range(3)]
    strides = (d1 * d2, d2, 1)
    dim_t = (d0, d1, d2)
    inv_h = 1.0 / h
    for s0 in range(0, len(ticks), WHEEL_AO_BLOCK):
        if not len(idx):
            break
        m = min(WHEEL_AO_BLOCK, len(ticks) - s0)
        path = np.empty((len(idx), m), dtype=np.float64)
        inside, cell, front = None, None, None
        for axis in range(3):
            path[:, 0], path[:, 1:] = pos[axis], step[axis][:, None]
            np.add.accumulate(path, axis=1, out=path)
            pos[axis] = path[:, m - 1] + step[axis]
            path -= lo[axis]
            path *= inv_h
            np.floor(path, out=path)
            lim = dim_t[axis]
            if axis == 0:
                front = path >= lim
                inside = (path >= 0) & ~front
                np.clip(path, 0, lim - 1, out=path)
                cell = path.astype(np.int32) * strides[0]
            else:
                inside &= (path >= 0) & (path < lim)
                np.clip(path, 0, lim - 1, out=path)
                cell += path.astype(np.int32) * strides[axis]
        hit = solid[cell]
        end = ~inside | (hit & ticks[None, s0 : s0 + m])
        stops = end.any(1)
        if stops.any():
            rays = np.flatnonzero(stops)
            at = end[rays].argmax(1)
            out = ~inside[rays, at]
            if out.any():
                ro = rays[out]
                light[idx[ro]] = np.where(front[ro, at[out]], 1.0, side)
            go = ~stops
            idx, pos, step = idx[go], [c[go] for c in pos], [c[go] for c in step]
    return light.reshape(-1, WHEEL_AO_RAYS)


def _wheel_directions(nrm):
    hemi = _hemisphere(WHEEL_AO_RAYS)
    helper = np.where(np.abs(nrm[:, :1]) < 0.9, [[1.0, 0.0, 0.0]], [[0.0, 1.0, 0.0]])
    t = np.cross(nrm, helper)
    t /= np.linalg.norm(t, axis=1, keepdims=True)
    bt = np.cross(nrm, t)
    return (
        hemi[None, :, :1] * t[:, None] + hemi[None, :, 1:2] * bt[:, None] + hemi[None, :, 2:] * nrm[:, None]
    ).reshape(-1, 3)


_ARCH_BODY_CACHE: dict[tuple, tuple] = {}
_ARCH_TREE_CACHE: dict[tuple, tuple] = {}


@dataclass(frozen=True)
class WheelArches:
    """The unsteered hubs that share one bake, in Forza body coordinates."""

    sections: tuple = field(compare=False)
    hubs: tuple
    body_ids: tuple = field(init=False)

    def __post_init__(self):
        # Keep the sections alive for as long as their IDs are in the bake cache.
        object.__setattr__(self, "body_ids", tuple(map(id, self.sections)))

    def _body_tris_and_x(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        hit = _ARCH_BODY_CACHE.get(self.body_ids)
        if hit is not None and len(hit[0]) == len(self.sections) and all(a is b for a, b in zip(hit[0], self.sections)):
            return hit[1], hit[2], hit[3]
        from dsfforza.convert import forza_materials as fm

        # The same finest exterior geometry for every wheel LOD (as in car._arch_fit_wheels).
        lod = min((s.lod for section in self.sections for s in section.subsections if s.lod > 0), default=1)
        parts = [
            carbin.pool_arrays(section.vertices_for(sub))[0][sub.tri_array()]
            for section in self.sections
            for sub in section.subsections
            if sub.lod == lod and fm.classify(sub.material)[0] not in (fm.SKIP, fm.GLASS)
        ]
        body = np.concatenate(parts) if parts else np.empty((0, 3, 3))
        if len(body):
            body = body[np.isfinite(body).all((1, 2))]
        body_min_x = body[:, :, 0].min(1) if len(body) else np.empty(0, dtype=np.float64)
        body_max_x = body[:, :, 0].max(1) if len(body) else np.empty(0, dtype=np.float64)
        if len(_ARCH_BODY_CACHE) >= 8:
            _ARCH_BODY_CACHE.clear()
        _ARCH_BODY_CACHE[self.body_ids] = (self.sections, body, body_min_x, body_max_x)
        return body, body_min_x, body_max_x

    def _body_tris(self) -> np.ndarray:
        return self._body_tris_and_x()[0]

    def frames(self):
        body = self._body_tris()
        # Placement turns about y. The negative DSF side turns back again (UPVH).
        return tuple((body - hub) * (side, 1, side) for hub, side in self.hubs)

    def trees(self, min_x: float | None = None):
        """Cached (_arch_tree(tri)) per hub (pre-filtered for finite triangles and optional min_x)."""
        q_min_x = math.floor(min_x * 10.0) / 10.0 if min_x is not None and math.isfinite(min_x) else None
        out = []
        body = body_min_x = body_max_x = None
        for hub, side in self.hubs:
            tkey = (self.body_ids, hub, side, q_min_x)
            hit = _ARCH_TREE_CACHE.get(tkey)
            if (
                hit is not None
                and len(hit[0]) == len(self.sections)
                and all(a is b for a, b in zip(hit[0], self.sections))
            ):
                out.append(hit[1])
                continue
            if body is None:
                body, body_min_x, body_max_x = self._body_tris_and_x()
            if q_min_x is not None and len(body):
                if side > 0:
                    sel = body[body_max_x >= hub[0] + q_min_x / side - 1e-9]
                elif side < 0:
                    sel = body[body_min_x <= hub[0] + q_min_x / side + 1e-9]
                else:
                    sel = body
            else:
                sel = body
            tri = (sel - hub) * (side, 1, side) if len(sel) else np.empty((0, 3, 3))
            if q_min_x is not None and len(tri):
                tri = tri[tri[:, :, 0].max(1) >= q_min_x]
            tree = _arch_tree(tri) if len(tri) else None
            if len(_ARCH_TREE_CACHE) >= 32:
                _ARCH_TREE_CACHE.clear()
            _ARCH_TREE_CACHE[tkey] = (self.sections, tree)
            out.append(tree)
        return tuple(out)


def wheel_arches(body, place, front, rear):
    def pair(half_track, y, z):
        return tuple((place.forza((side * half_track, y, z)), -side) for side in (1, -1))

    f, r = pair(*front), pair(*rear)
    return {k: WheelArches(tuple(body), hubs) for k, hubs in (("front", f), ("rear", r), ("both", f + r))}


def _shade_escapes(light, pts, nrm, arches):
    """The wheel rotates rigidly. Only the rays surviving its march need a body test."""
    idx = np.flatnonzero(light)
    if not len(idx):
        return
    p = (pts + nrm * WHEEL_AO_VOXEL)[idx // WHEEL_AO_RAYS]
    d = _wheel_directions(nrm)[idx]
    # Shift the start angle for each ray so d points up in yz. Then sky is
    # -pi/2 < angle < pi/2. Rotate the origin by the SAME angle as the ray.
    r = np.hypot(d[:, 1], d[:, 2])
    # Exactly axial directions stay on the horizon for the whole turn.
    if np.any(r == 0):
        light.flat[idx[r == 0]] = 0
        keep = r > 0
        idx, p, d, r = idx[keep], p[keep], d[keep], r[keep]
        if not len(idx):
            return
    rays = np.column_stack(
        (p[:, 0], (p[:, 1] * d[:, 1] + p[:, 2] * d[:, 2]) / r, (p[:, 2] * d[:, 1] - p[:, 1] * d[:, 2]) / r, d[:, 0], r)
    )
    blocked = sum(_blocked_turn(rays, tri) for tri in arches)
    light.flat[idx] = np.maximum(0, 1 - blocked / (len(arches) * np.pi))


def _arch_bounds(tri):
    """Conservative axial and squared-radius bounds of each triangle."""
    lo, hi = tri.min(1), tri.max(1)
    near = np.maximum(0, np.maximum(lo[:, 1:], -hi[:, 1:]))
    return np.column_stack((lo[:, 0], hi[:, 0], (near**2).sum(1), (tri[:, :, 1:] ** 2).sum(2).max(1)))


def _overlap(rays, bounds):
    # In the ray's frame r(t)^2 = (y + t*dy)^2 + z^2. Test its range in the
    # triangle's x slab, scaling by dx^2 to include even axial-plane rays.
    x, y, z, dx, dy = rays.T
    lo, hi, rmin, rmax = bounds.T
    a = y * dx + dy * np.maximum(0, lo - x)
    b = y * dx + dy * (hi - x)
    near = np.maximum(0, np.maximum(a, -b))
    far = np.maximum(-a, b)
    return (x <= hi) & (near**2 <= (rmax - z * z) * dx**2) & ((dx == 0) | (far**2 >= (rmin - z * z) * dx**2))


def _arch_tree(tri):
    """Binary bounds tree, leaves n..2n-1 ordered by distance from axle."""
    n = len(tri)
    bounds = np.zeros((2 * n, 4))
    boxes = _arch_bounds(tri)
    order = np.argsort(boxes[:, 2] + boxes[:, 3])
    bounds[n:] = boxes[order]
    stop = n
    while stop > 1:
        start = (stop + 1) // 2
        children = bounds[2 * start : 2 * stop].reshape(-1, 2, 4)
        bounds[start:stop, ::2] = children[:, :, ::2].min(1)
        bounds[start:stop, 1::2] = children[:, :, 1::2].max(1)
        stop = start
    a = tri[order]
    b = a[:, [1, 2, 0]]
    normal = np.cross(a[:, 1] - a[:, 0], a[:, 2] - a[:, 0])
    edges = np.concatenate((b - a, np.cross(a, b)), axis=2)
    plane = np.column_stack((normal, a[:, 0]))
    return bounds, np.concatenate((edges, plane[:, None, :]), axis=1)


def _arch_pairs(rays, bounds):
    n = len(bounds) // 2
    i = np.arange(len(rays))
    j = np.ones(len(i), int)
    while len(i):
        hit = _overlap(rays[i], bounds[j])
        leaf = hit & (j >= n)
        if leaf.any():
            yield i[leaf], j[leaf] - n
        branch = hit & (j < n)
        i = np.tile(i[branch], 2)
        j = np.concatenate((2 * j[branch], 2 * j[branch] + 1))


def _turn_intervals(rays, tri):
    """For each edge test dot(d, cross(A-p,B-p)) and the plane test
    dot(A-p,N), split at its zeros in t = tan(angle/2). See wheels.md."""
    x, y, z, dx, dy = rays.T[:, :, None]
    ex, ey, ez, cx, cy, cz = np.moveaxis(tri[:, :3], 2, 0)
    nx, ny, nz, ax, ay, az = tri[:, 3].T[:, :, None]
    # dot(d, cross(A,B)) + dot(cross(p,d), B-A), plus the plane numerator.
    const = np.hstack((dx * cx - z * dy * ex, (ax - x) * nx + ay * ny + az * nz))
    cos = np.hstack((dy * cy + z * dx * ey + (x * dy - y * dx) * ez, -y * ny - z * nz))
    sin = np.hstack((dy * cz - (x * dy - y * dx) * ey + z * dx * ez, z * ny - y * nz))
    a, b, c = const - cos, 2 * sin, const + cos
    disc = b * b - 4 * a * c
    q = -0.5 * (b + np.copysign(np.sqrt(np.maximum(0, disc)), b))
    roots = np.hstack(
        [np.divide(u, v, out=np.ones_like(u), where=(disc >= 0) & (abs(u) < abs(v))) for u, v in ((q, a), (c, q))]
    )
    cuts = np.sort(roots, axis=1)
    lo = np.pad(cuts, ((0, 0), (1, 0)), constant_values=-1)
    hi = np.pad(cuts, ((0, 0), (0, 1)), constant_values=1)
    pair, k = np.nonzero(hi > lo)
    left, right = lo[pair, k], hi[pair, k]
    mid = ((left + right) / 2)[:, None]
    value = (a[pair] * mid + b[pair]) * mid + c[pair]
    hit = (value >= 0).all(1) | (value <= 0).all(1)
    hit &= value[:, :3].sum(1) != 0
    return pair[hit], left[hit], right[hit]


def _blocked_turn(rays, tri):
    """Measure the union of blocked intervals on each ray's upper half-turn."""
    from dsfforza import _accel

    if tri is None:
        return np.zeros(len(rays))
    if isinstance(tri, tuple) and len(tri) == 2:
        bounds, faces = tri
        if not len(faces):
            return np.zeros(len(rays))
    else:
        tri = tri[np.isfinite(tri).all((1, 2))]
        tri = tri[tri[:, :, 0].max(1) >= rays[:, 0].min()]
        if not len(tri):
            return np.zeros(len(rays))
        bounds, faces = _arch_tree(tri)
    blocked = _accel.wheel_turn(rays, bounds, faces)
    if blocked is not None:
        return blocked
    out = np.zeros(len(rays))
    # Bound peak scratch space in the NumPy fallback.
    block_size = 512
    for start in range(0, len(rays), block_size):
        block = rays[start : start + block_size]
        pairs = list(_arch_pairs(block, bounds))
        if not pairs:
            continue
        i, j = map(np.concatenate, zip(*pairs))
        pair, a, b = _turn_intervals(block[i], faces[j])
        if not len(pair):
            continue
        # Sort all starts and ends together. The bracket count returns to
        # zero at each union boundary (and always between different rays).
        ids = np.tile(i[pair], 2)
        ends = np.concatenate((a, b))
        order = np.lexsort((ends, ids))
        depth = np.cumsum(np.where(order < len(a), 1, -1))
        end = order[depth == 0]
        begin = order[np.roll(depth == 0, 1)]
        angles = 2 * (np.arctan(ends[end]) - np.arctan(ends[begin]))
        out[start : start + len(block)] = np.bincount(ids[end], angles, minlength=len(block))
    return out


_wheel_sky_cache: dict = {}


def wheel_skies(sections, lod: int, fit=(1.0, 1.0), *, arches=None) -> dict:
    """{(id(pool), index): s0.w} for the vertices of the wheel model's drawn
    subsections at `lod` (wheel_sky over those triangles, in the fitted frame).
    Cached per (sections, lod, fit, arches): the full and exterior entries draw the same LODs."""
    from dsfforza.convert import forza_materials as fm

    non_blur = [s for s in sections if not (s.subsections and all(is_blur_disc(sub) for sub in s.subsections))]
    wheel_sig = tuple(
        (
            id(sub),
            id(pool),
            len(pool) if pool is not None else 0,
            id(idx),
            len(idx) if idx is not None else 0,
            getattr(sub, "index_type", None),
        )
        for s in non_blur
        for sub in s.subsections
        if sub.lod == lod
        for pool in (s.vertices_for(sub),)
        for idx in (getattr(sub, "indices", None),)
    )
    key = (tuple(id(s) for s in non_blur), lod, tuple(fit), arches)
    hit = _wheel_sky_cache.get(key)
    if hit is not None and hit[1] == wheel_sig and all(a is b for a, b in zip(hit[0], non_blur)):
        return hit[2]
    tri_chunks = []
    keys = []
    pt_chunks = []
    nrm_chunks = []
    seen_pools: dict[int, set[int]] = {}
    sx, sr = fit[0], fit[1]
    cx, cy, cz = fit[2:5] if len(fit) >= 5 else (0.0, 0.0, 0.0)
    for section in non_blur:
        for sub in section.subsections:
            if sub.lod != lod or fm.classify_wheel(sub.material)[0] == fm.SKIP or is_blur_disc(sub):
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            pool = section.vertices_for(sub)
            pos, nrm, *_ = carbin.pool_arrays(pool)
            fitted_pos = np.empty_like(pos)
            fitted_pos[:, 0] = -(pos[:, 0] - cx) * sx
            fitted_pos[:, 1] = (pos[:, 1] - cy) * sr
            fitted_pos[:, 2] = -(pos[:, 2] - cz) * sr
            tri_chunks.append(fitted_pos[t_arr])
            pid = id(pool)
            seen = seen_pools.setdefault(pid, set())
            new_idx = [i for i in t_arr.ravel().tolist() if i not in seen and not seen.add(i)]
            if new_idx:
                idx_arr = np.asarray(new_idx, dtype=np.intp)
                keys.extend((pid, i) for i in new_idx)
                pt_chunks.append(fitted_pos[idx_arr])
                fn_out = np.empty((len(idx_arr), 3), dtype=np.float64)
                fn_out[:, 0] = -nrm[idx_arr, 0] / sx
                fn_out[:, 1] = nrm[idx_arr, 1] / sr
                fn_out[:, 2] = -nrm[idx_arr, 2] / sr
                nrm_chunks.append(fn_out)
    tris = np.concatenate(tri_chunks, axis=0) if tri_chunks else np.empty((0, 3, 3), dtype=np.float64)
    points = np.concatenate(pt_chunks, axis=0) if pt_chunks else np.empty((0, 3), dtype=np.float64)
    normals = np.concatenate(nrm_chunks, axis=0) if nrm_chunks else np.empty((0, 3), dtype=np.float64)
    if arches is None:
        skies = wheel_sky(points, normals, tris)
    else:
        if isinstance(arches, WheelArches):
            min_x = float(points[:, 0].min()) - WHEEL_AO_VOXEL if len(points) else None
            arch_data = arches.trees(min_x=min_x)
        elif hasattr(arches, "trees"):
            arch_data = arches.trees()
        else:
            arch_data = arches.frames()
        skies = wheel_sky(points, normals, tris, arches=arch_data)
    out = dict(zip(keys, skies))
    if len(_wheel_sky_cache) > 32:
        _wheel_sky_cache.clear()
    _wheel_sky_cache[key] = (list(non_blur), wheel_sig, out)
    return out
