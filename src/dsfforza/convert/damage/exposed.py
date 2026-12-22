"""Exposed inner geometry: the zones (bays, boot, bumpers) a crushed panel opens, and
split_exposed, which makes the inner faces drawn there."""

from __future__ import annotations

import dataclasses
import functools
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from dsfforza.convert.damage.core import ISLAND_AREA, ISLAND_AREA_MAX, ISLAND_TRIANGLES, Grid

# --- exposed inner geometry -----------------------------------------------------------
#
# When the bonnet, boot lid or a bumper swings open or falls off, vanilla cars
# show structure drawn from the shared chassis texture (SSIC 00122b73d1fa1227,
# which every GLOBAL_Chassis* material samples: radiator, bulkhead, inner wings,
# strut towers, subframe, boot tub, crash beam and undercarriage pictures) and
# the panel's underside in body paint over the texture's inner-frame picture
# (GLOBAL_Chassis; its blue channel is the paint mask). Baked sky there follows
# the facing: bay floors 0.4-0.7, walls ~0.34, undersides ~0.03, bonnet
# undersides 0.01-0.24 (hosts 147, 193, 227, 251, 266); boot wells 0.23-0.34 and
# the structure behind the bumpers 0.09-0.41 (out/underside/vanillaref-ext.txt).
# Forza models have that geometry too (techniques frame, black, bottom,
# undercarriage...), but the converter put every trim on TRIM_UV, one dark
# texel (R 24), and Forza's AO is baked with the panels shut: a flat black void
# once a panel was gone (BMW M5 bay, testdrive3; M5 and Skyline boot wells and
# rear panels, testdrive4). split_exposed puts that geometry into subsections
# of its own:
#   inner: trim triangles of hood*/trunk* sections facing away from the
#          section's paint (the panel's underside): technique INNER_TECHNIQUE,
#          the shared paint material;
#   zones: trim triangles of other sections hidden by a removable panel
#          (EXPOSED_ZONES): under the bonnet ("bay") or the boot lid ("boot"),
#          behind the rear or front bumper skin ("rear", "front").
# With DamagePlan (add_geometry(exposed=True)) their vertices carry a sentinel
# UV0 per tag, which _expose replaces by a planar projection of the vertex
# (in the zone's or the panel's box) onto that tag's picture, and a
# facing-based sky. Forza bay triangles are large (the M5's floor is 44
# triangles over 1.65 m2), so copying the host's UVs per vertex stretched its
# pictures into streaks; a projection keeps them continuous.

INNER_TECHNIQUE = "dsf_inner"  # forza_materials: paint role
BAY_CELL = 0.05  # m; panel height/depth maps
BAY_CLEARANCE = 0.01  # m below the hood surface
BAY_DEPTH = 0.55  # m below the hood's lowest point that the bay box spans
BOOT_DEPTH = 0.55  # m below the boot lid's lowest point that the boot box spans
BUMPER_CLEARANCE = 0.02  # m inward of a bumper skin's outer surface
BUMPER_DEPTH = 0.6  # m inward of it that counts as behind the bumper
INNER_REACH = 0.2  # m; trim triangle to the nearest paint triangle of its panel
ZONE_SKIP = (
    "hood",
    "headlight",
    "taillight",
    "glass",
    "window",
    "mirror",
    "steering",
    "interior",
    "seat",
    "wheel",
    "trunk",
    "bumper",
    "exhaust",
    "numplate",
    "numberplate",
)
# Exact ray-triangle occlusion for zone-tagged triangles that pass trim_art.seen_from_outside's
# 2 cm depth buffer (which aliases fine slatted grilles into solid walls).
RAY_EPS = 1e-3  # m; self-occlusion tolerance (above vertex rounding, well below BAY_CLEARANCE)
RAY_CELL = 0.08  # m; 2D spatial-grid cell size for ray-triangle acceleration
# Upper-hemisphere camera elevation rings at trim_art.VIEW_AZIMUTH_STEP (45 deg) azimuths plus
# top-down (90 deg): 0 deg sees straight through front/rear grilles, 18 deg catches upward-tilted
# recessed grilles, 35 deg matches trim_art.VIEW_ELEVATION, 65 deg sees into deep bays past fenders.
RAY_ELEVATIONS = (0, 18, 35, 65)


def _rear_bumper(n: str) -> bool:
    return n.startswith(("bumperr", "bumperframer"))


def _front_bumper(n: str) -> bool:
    return n.startswith("bumperf") and not n.startswith("bumperframer")


def _hood(n: str) -> bool:
    return n.startswith("hood")


def _trunk(n: str) -> bool:
    return n.startswith("trunk")


def exposed_zones(engine: str | None = None) -> tuple:
    """Zones a removable panel hides, in priority order: (kind, panel sections,
    map axis, inward sign along it, map value per cell ("inner": the panel's
    innermost point, "outer": its outermost), reach inward of it (None: any)).
    Placed (DSF) space: +y up, +z front. The engine bay ("bay") is under the
    bonnet, or under the boot lid (engine cover) of a mid- or rear-engined car
    (Forza Data_Car.EnginePlacementID; engine_placement), whose bonnet then
    covers a luggage well ("boot")."""
    front, rear = (_hood, _trunk) if engine not in ("mid", "rear") else (_trunk, _hood)
    return (
        ("bay", front, 1, -1, "inner", None),
        ("boot", rear, 1, -1, "inner", None),
        ("rear", _rear_bumper, 2, +1, "outer", BUMPER_DEPTH),
        ("front", _front_bumper, 2, -1, "outer", BUMPER_DEPTH),
    )


EXPOSED_ZONES = exposed_zones()


def engine_placement(name: str, gamedbs=(), folder=None) -> str | None:
    """'front', 'mid' or 'rear' from Forza's gamedb.slt (Data_Car.EnginePlacementID
    of the car's MediaName), from the first of `gamedbs` (else the one next to
    the car's folder) that lists it; None if unknown."""
    import sqlite3

    dbs = [Path(g) for g in gamedbs or () if g]
    if folder is not None:
        from dsfforza.build import fm4_dlc

        dbs.append(fm4_dlc.beside(folder))
    for db in dbs:
        if not db.exists():
            continue
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        except sqlite3.Error:
            continue
        try:
            row = con.execute(
                "SELECT p.EnginePlacement FROM Data_Car c JOIN List_EnginePlacement p "
                "ON p.ID = c.EnginePlacementID WHERE c.MediaName = ? COLLATE NOCASE",
                (name,),
            ).fetchone()
        except sqlite3.Error:
            continue  # a gamedb without these tables
        finally:
            con.close()
        if row and row[0]:
            return str(row[0]).lower()
    return None


# tag -> (picture in the shared chassis texture (u0, u1, v0, v1), axis along u, axis along v);
# an axis "y" runs up the picture. Measured on the shared chassis texture's grid.
_TUB = (0.420, 0.495, 0.170, 0.300)  # boot tub panels, the part vanilla boot wells use (147: R ~48)
_BEAM = (0.310, 0.500, 0.365, 0.530)  # rear panel and crash beam (vanilla 147/229 behind the bumper)
_SUBFRAME = (0.495, 0.598, 0.560, 0.875)  # subframe from below
_INNER_WING = (0.095, 0.172, 0.100, 0.550)  # inner wing, strut tower
_RADIATOR = (0.207, 0.300, 0.005, 0.135)
EXPOSED_MAP = {
    "bay+y": ((0.216, 0.312, 0.356, 0.534), 2, 0),  # floor: engine and wiring, from above
    "bay-y": (_SUBFRAME, 0, 2),  # underside: subframe from below
    "bay x": (_INNER_WING, 1, 2),  # side walls: inner wing, strut tower
    "bay+z": ((0.315, 0.495, 0.030, 0.330), 0, 1),  # facing forward: bulkhead panelling
    "bay-z": (_RADIATOR, 0, 1),  # facing back: radiator
    "inner y": ((0.354, 0.487, 0.562, 0.746), 0, 2),  # bonnet/boot lid undersides: inner frame (paint)
    "inner z": ((0.354, 0.487, 0.562, 0.746), 0, 1),  # hatch inner faces
    "inner x": ((0.354, 0.487, 0.562, 0.746), 2, 1),
    "boot+y": (_TUB, 0, 2),  # boot floor
    "boot-y": (_SUBFRAME, 0, 2),  # under the boot floor
    "boot x": (_TUB, 2, 1),  # boot side walls
    "boot+z": (_TUB, 0, 1),  # boot rear wall (faces forward)
    "boot-z": (_TUB, 0, 1),  # boot front wall (seat back side)
    "rear+y": (_SUBFRAME, 0, 2),
    "rear-y": (_SUBFRAME, 0, 2),
    "rear x": (_INNER_WING, 2, 1),
    "rear+z": (_BEAM, 0, 1),
    "rear-z": (_BEAM, 0, 1),  # rear panel / crash beam, facing back
    "front+y": (_SUBFRAME, 0, 2),
    "front-y": (_SUBFRAME, 0, 2),
    "front x": (_INNER_WING, 2, 1),
    "front+z": (_RADIATOR, 0, 1),  # facing forward: radiator
    "front-z": (_BEAM, 0, 1),
}
# Sentinel UV0 per tag (exact in half floats; add_geometry writes them, _expose replaces them).
EXPOSED_SENTINEL = {tag: (-2.0, -1.0 - n) for n, tag in enumerate(EXPOSED_MAP)}
INNER_SKY = 0.2  # vanilla bonnet undersides 0.01-0.24
BAY_SKY = (0.04, 0.35, 0.62)  # facing down, sideways, up (vanilla front structure)
ZONE_SKY = {
    "bay": BAY_SKY,
    "boot": (0.08, 0.28, 0.40),  # vanilla boot wells 0.23-0.34 (147, 227, 229, 266, 193)
    "rear": (0.08, 0.28, 0.40),  # vanilla behind the bumpers 0.09-0.41
    "front": (0.08, 0.28, 0.40),
}


def exposed_sky(tag: str, normal) -> float:
    kind = _kind_of(tag)
    if kind == "inner":
        return INNER_SKY
    ny = normal[1] if normal else 0.0
    lo, mid, hi = ZONE_SKY[kind]
    return mid + (hi - mid) * ny if ny >= 0 else mid + (mid - lo) * ny


def _kind_of(tag: str) -> str:
    return re.match(r"[a-z]+", tag).group(0)


def _axis_tag(kind: str, normal) -> str:
    """kind + the dominant axis of a face normal (zones: with its sign for y and z)."""
    a = max(range(3), key=lambda k: abs(normal[k]))
    if kind == "inner":
        return f"inner {'xyz'[a]}"
    if a == 0:
        return f"{kind} x"
    return f"{kind}{'+' if normal[a] > 0 else '-'}{'xyz'[a]}"


def _tri_samples(pts, step: float):
    """Points spread over a triangle about `step` apart (corners included)."""
    longest = max(math.dist(pts[a], pts[b]) for a, b in ((0, 1), (1, 2), (2, 0)))
    n = max(1, min(40, int(math.ceil(longest / step))))
    for i in range(n + 1):
        for j in range(n + 1 - i):
            a, b = i / n, j / n
            yield tuple(pts[0][k] * (1 - a - b) + pts[1][k] * a + pts[2][k] * b for k in range(3))


_SAMPLES_BARY_CACHE: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}


def _samples_bary(n: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    hit = _SAMPLES_BARY_CACHE.get(n)
    if hit is None:
        ij = [(i, j) for i in range(n + 1) for j in range(n + 1 - i)]
        a = np.array([i / n for i, _ in ij], dtype=np.float64)[None, :, None]
        b = np.array([j / n for _, j in ij], dtype=np.float64)[None, :, None]
        hit = (1.0 - a - b, a, b)
        _SAMPLES_BARY_CACHE[n] = hit
    return hit


def _samples_of(tris, step: float) -> tuple[np.ndarray, np.ndarray]:
    """_tri_samples of many triangles (three placed corners each) at once: the
    points as an (m, 3) array, triangle by triangle in _tri_samples' order, with
    its float operations; and each triangle's number of points."""
    corners = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    if not len(corners):
        return np.empty((0, 3), dtype=np.float64), np.empty(0, dtype=np.intp)
    e01 = corners[:, 1] - corners[:, 0]
    e12 = corners[:, 2] - corners[:, 1]
    e20 = corners[:, 0] - corners[:, 2]
    d01 = np.sqrt((e01 * e01).sum(axis=1))
    d12 = np.sqrt((e12 * e12).sum(axis=1))
    d20 = np.sqrt((e20 * e20).sum(axis=1))
    longest = np.maximum(np.maximum(d01, d12), d20)
    ratio = longest / step
    ns = np.clip(np.ceil(ratio).astype(np.intp), 1, 40)
    near_int = np.abs(ratio - np.rint(ratio)) <= 1e-12
    if near_int.any():
        for i in np.flatnonzero(near_int).tolist():
            pts = corners[i]
            lon = max(math.dist(pts[a], pts[b]) for a, b in ((0, 1), (1, 2), (2, 0)))
            ns[i] = max(1, min(40, int(math.ceil(lon / step))))
    counts = (ns + 1) * (ns + 2) // 2
    start = np.cumsum(counts) - counts
    out = np.empty((int(counts.sum()), 3), dtype=np.float64)
    order = np.argsort(ns, kind="mergesort")
    s_ns = ns[order]
    cuts = np.flatnonzero(s_ns[1:] != s_ns[:-1]) + 1
    starts = np.r_[0, cuts]
    stops = np.r_[cuts, len(s_ns)]
    for a_i, b_i in zip(starts.tolist(), stops.tolist(), strict=True):
        n = int(s_ns[a_i])
        w0, w1, w2 = _samples_bary(n)
        m_pts = w1.shape[1]
        sel = order[a_i:b_i]
        c = corners[sel]
        pts = c[:, 0, None, :] * w0 + c[:, 1, None, :] * w1 + c[:, 2, None, :] * w2
        out[(start[sel][:, None] + np.arange(m_pts)[None, :]).reshape(-1)] = pts.reshape(-1, 3)
    return out, counts


def _cell_codes(kx, ky) -> np.ndarray:
    """A zone map's (x, y) cell keys as one int64 each."""
    return (np.asarray(kx, dtype=np.int64) + (1 << 30)) * (1 << 31) + (np.asarray(ky, dtype=np.int64) + (1 << 30))


def _zone_map_from_points(pts: np.ndarray, across: list[int], axis: int, sign: float, which: str) -> dict:
    kx = np.floor(pts[:, across[0]] / BAY_CELL).astype(np.int64)
    ky = np.floor(pts[:, across[1]] / BAY_CELL).astype(np.int64)
    d = sign * pts[:, axis]
    kx0, kx1 = int(kx.min()), int(kx.max())
    ky0, ky1 = int(ky.min()), int(ky.max())
    nx, ny = kx1 - kx0 + 1, ky1 - ky0 + 1
    if nx * ny <= 2_000_000:
        flat = (kx - kx0) * ny + (ky - ky0)
        if which == "inner":
            grid = np.full(nx * ny, -np.inf, dtype=np.float64)
            np.maximum.at(grid, flat, d)
        else:
            grid = np.full(nx * ny, np.inf, dtype=np.float64)
            np.minimum.at(grid, flat, d)
        if (d == 0.0).any():
            z_idx = np.flatnonzero(d == 0.0)
            z_hits = z_idx[grid[flat[z_idx]] == 0.0]
            if len(z_hits):
                _, first_z = np.unique(flat[z_hits], return_index=True)
                grid[flat[z_hits[first_z]]] = d[z_hits[first_z]]
        hit = np.flatnonzero(np.isfinite(grid))
        return dict(
            zip(
                zip((hit // ny + kx0).tolist(), (hit % ny + ky0).tolist(), strict=True),
                grid[hit].tolist(),
                strict=True,
            )
        )
    o = np.lexsort((np.arange(len(d)), -d if which == "inner" else d, ky, kx))
    code = _cell_codes(kx[o], ky[o])
    first = o[np.flatnonzero(np.r_[True, code[1:] != code[:-1]])]
    return dict(zip(zip(kx[first].tolist(), ky[first].tolist(), strict=True), d[first].tolist(), strict=True))


class _ZoneCells(dict):
    """dict[(kx, ky), d0] that also carries pre-sorted (codes, d0) arrays for `_pack_zone_tables`."""

    __slots__ = ("_sorted",)

    def __init__(self, mapping, sorted_arrays: tuple[np.ndarray, np.ndarray]):
        super().__init__(mapping)
        self._sorted = sorted_arrays


def _axis_tags_array(kind: str, nrms: np.ndarray) -> list[str]:
    """Vectorized `_axis_tag(kind, normal)` for an (M, 3) float64 array of normals."""
    if not len(nrms):
        return []
    abs_n = np.abs(nrms)
    # Match `max(range(3), key=lambda k: abs(normal[k]))` exact tie-breaking (0 beats 1 beats 2).
    ax = np.argmax(abs_n, axis=1)
    if kind == "inner":
        lut = ("inner x", "inner y", "inner z")
        return [lut[i] for i in ax.tolist()]
    lut = (f"{kind} x", f"{kind}+y", f"{kind}-y", f"{kind}+z", f"{kind}-z")
    code = np.where(
        ax == 0,
        0,
        np.where(ax == 1, np.where(nrms[:, 1] > 0.0, 1, 2), np.where(nrms[:, 2] > 0.0, 3, 4)),
    )
    return [lut[i] for i in code.tolist()]


def _zone_map_for_lod(
    secs,
    lod: int,
    kind: str,
    across: list[int],
    axis: int,
    sign: float,
    which: str,
    place,
    *,
    has_fast_place: bool,
    dy: float,
    dz: float,
    placed_cache: dict[int, np.ndarray],
    use_accel: bool,
):
    from dsfforza import _accel
    from dsfforza.formats.carbin import pool_arrays

    tri_chunks = []
    tri_rows = []
    for s in secs:
        for sub in s.subsections:
            if sub.lod != lod:
                continue
            if has_fast_place:
                t_arr = sub.tri_array()
                if not len(t_arr):
                    continue
                pool = s.vertices_for(sub)
                pid = id(pool)
                placed = placed_cache.get(pid)
                if placed is None:
                    p_pos = pool_arrays(pool)[0]
                    placed = np.column_stack((-p_pos[:, 0], p_pos[:, 1] + dy, -p_pos[:, 2] + dz))
                    placed_cache[pid] = placed
                tri_chunks.append(placed[t_arr])
            else:
                pool = s.vertices_for(sub)
                tri_rows += ([place.point(pool[i].position) for i in t] for t in sub.triangles())
    if has_fast_place:
        if not tri_chunks:
            return None
        tris_arr = tri_chunks[0] if len(tri_chunks) == 1 else np.concatenate(tri_chunks, axis=0)
        if use_accel:
            fast = _accel.exposed_zone_map(
                tris_arr,
                across[0],
                across[1],
                axis,
                float(sign),
                is_inner=(which == "inner"),
                bay_cell=BAY_CELL,
                sample_step=BAY_CELL / 2,
            )
            if fast is not None:
                codes_a, kx_a, ky_a, d0_a = fast
                return _ZoneCells(
                    zip(zip(kx_a.tolist(), ky_a.tolist(), strict=True), d0_a.tolist(), strict=True),
                    (codes_a, d0_a),
                )
        pts, _ = _samples_of(tris_arr, BAY_CELL / 2)
    else:
        if not tri_rows:
            return None
        pts, _ = _samples_of(tri_rows, BAY_CELL / 2)
    if not np.isfinite(pts).all():
        raise ValueError(f"zone_maps: a {kind} panel point is not finite")
    return _zone_map_from_points(pts, across, axis, sign, which)


def zone_maps(body, place, lods, zones=EXPOSED_ZONES) -> dict:
    """Per (LOD, EXPOSED_ZONES kind): the panel sections' map over BAY_CELL
    cells across the zone's axis (inward coordinate of the panel's innermost or
    outermost point per cell). The points are _tri_samples (BAY_CELL / 2) of
    the sections' triangles; per cell the first innermost or outermost of them
    in that order, as a running max() or min() keeps it."""
    from dsfforza import _accel

    maps = {}
    has_fast_place = hasattr(place, "dy") and hasattr(place, "dz")
    dy = place.dy if has_fast_place else 0.0
    dz = place.dz if has_fast_place else 0.0
    placed_cache: dict[int, np.ndarray] = {}
    use_accel = _accel.load() is not None
    for kind, is_panel, axis, sign, which, _ in zones:
        across = [a for a in range(3) if a != axis]
        secs = [s for s in body if is_panel(s.name.lower())]
        for lod in lods:
            zmap = _zone_map_for_lod(
                secs,
                lod,
                kind,
                across,
                axis,
                sign,
                which,
                place,
                has_fast_place=has_fast_place,
                dy=dy,
                dz=dz,
                placed_cache=placed_cache,
                use_accel=use_accel,
            )
            if zmap is not None:
                maps[(lod, kind)] = zmap
    return maps


def zone_of(maps: dict, lod: int, c, zones=EXPOSED_ZONES) -> str | None:
    """The first zone kind whose panel hides point c (placed) at this LOD."""
    for kind, _, axis, sign, which, reach in zones:
        cells = maps.get((lod, kind))
        if not cells:
            continue
        across = [a for a in range(3) if a != axis]
        d0 = cells.get((math.floor(c[across[0]] / BAY_CELL), math.floor(c[across[1]] / BAY_CELL)))
        if d0 is None:
            continue
        d = sign * c[axis] - d0
        if d > (BAY_CLEARANCE if which == "inner" else BUMPER_CLEARANCE) and (reach is None or d < reach):
            return kind
    return None


ZONE_STEP = 0.1  # m; sample spacing over a triangle for zone_vote
ZONE_SHARE = 0.25  # share of a triangle's samples a zone needs


def zone_vote(maps: dict, lod: int, pts, zones=EXPOSED_ZONES) -> str | None:
    """The zone hiding most of a triangle (corners, centroid and points about
    ZONE_STEP apart), if it hides at least ZONE_SHARE of them. Forza's
    structure behind the panels is a few large triangles (the M5's rear panel,
    the Skyline's boot walls) whose centroids alone often sat just outside the
    panel's map or reach."""
    c = tuple(sum(p[k] for p in pts) / 3 for k in range(3))
    samples = [c] + list(_tri_samples(pts, ZONE_STEP))
    votes = Counter(zone_of(maps, lod, q, zones) for q in samples)
    votes.pop(None, None)
    if not votes:
        return None
    kind, n = votes.most_common(1)[0]
    return kind if n >= ZONE_SHARE * len(samples) else None


def _vote_samples(tris) -> tuple[np.ndarray, np.ndarray]:
    """zone_vote's samples of many triangles at once: per triangle its centroid
    and then its _tri_samples (ZONE_STEP), as an (m, 3) array; and each
    triangle's number of samples. The centroid is zone_vote's own sum() / 3
    (Python's float sum is compensated, not left to right)."""
    if isinstance(tris, np.ndarray):
        from dsfforza.formats.carbin import _neumaier3

        c_arr = np.empty((len(tris), 3), dtype=np.float64)
        for k in range(3):
            c_arr[:, k] = _neumaier3(tris[:, 0, k], tris[:, 1, k], tris[:, 2, k]) / 3.0
    else:
        c_arr = np.array(
            [tuple(sum(p[k] for p in pts) / 3 for k in range(3)) for pts in tris], dtype=np.float64
        ).reshape(-1, 3)
    rest, counts = _samples_of(tris, ZONE_STEP)
    total = counts + 1
    start = np.cumsum(total) - total
    pts = np.empty((int(total.sum()), 3), dtype=np.float64)
    rest_at = np.ones(len(pts), dtype=bool)
    rest_at[start] = False
    pts[start] = c_arr
    pts[rest_at] = rest
    return pts, total


def _zones_at(maps: dict, lod: int, pts: np.ndarray, zones=EXPOSED_ZONES) -> np.ndarray:
    """zone_of for many points at once: per point the index in `zones` of the
    first zone kind whose map cell hides it, or -1."""
    if not np.isfinite(pts).all():
        raise ValueError("zone_votes: a triangle point is not finite")
    zone = np.full(len(pts), -1, dtype=np.int64)
    for z, (kind, _, axis, sign, which, reach) in enumerate(zones):
        cells = maps.get((lod, kind))
        if not cells:
            continue
        across = [a for a in range(3) if a != axis]
        keys = np.array(list(cells), dtype=np.int64).reshape(-1, 2)
        code = _cell_codes(keys[:, 0], keys[:, 1])
        order = np.argsort(code)
        code, d0 = code[order], np.array(list(cells.values()), dtype=np.float64)[order]
        mine = np.flatnonzero(zone < 0)
        p = pts[mine]
        qk = _cell_codes(np.floor(p[:, across[0]] / BAY_CELL), np.floor(p[:, across[1]] / BAY_CELL))
        at = np.minimum(np.searchsorted(code, qk), len(code) - 1)
        d = sign * p[:, axis] - d0[at]
        hit = (code[at] == qk) & (d > (BAY_CLEARANCE if which == "inner" else BUMPER_CLEARANCE))
        if reach is not None:
            hit &= d < reach
        zone[mine[hit]] = z
    return zone


def _pack_zone_tables(maps: dict, lod: int, zones) -> tuple:
    """Pack `maps` for `(lod, zones)` into flat sorted arrays for `dsff_exposed_zone_votes`."""
    n_z = len(zones)
    z_axis = np.empty(n_z, dtype=np.int32)
    z_a0 = np.empty(n_z, dtype=np.int32)
    z_a1 = np.empty(n_z, dtype=np.int32)
    z_sign = np.empty(n_z, dtype=np.float64)
    z_clear = np.empty(n_z, dtype=np.float64)
    z_has_r = np.zeros(n_z, dtype=np.uint8)
    z_reach = np.zeros(n_z, dtype=np.float64)
    z_off = np.empty(n_z, dtype=np.int64)
    z_len = np.empty(n_z, dtype=np.int64)
    code_parts: list[np.ndarray] = []
    d0_parts: list[np.ndarray] = []
    off = 0
    for z, (kind, _, axis, sign, which, reach) in enumerate(zones):
        across = [a for a in range(3) if a != axis]
        z_axis[z] = axis
        z_a0[z] = across[0]
        z_a1[z] = across[1]
        z_sign[z] = float(sign)
        z_clear[z] = float(BAY_CLEARANCE if which == "inner" else BUMPER_CLEARANCE)
        if reach is not None:
            z_has_r[z] = 1
            z_reach[z] = float(reach)
        cells = maps.get((lod, kind))
        z_off[z] = off
        if cells:
            pre = getattr(cells, "_sorted", None)
            if pre is not None and len(pre[0]) == len(cells):
                c_s, d_s = pre
            else:
                keys = np.array(list(cells), dtype=np.int64).reshape(-1, 2)
                code = _cell_codes(keys[:, 0], keys[:, 1])
                order = np.argsort(code)
                c_s = np.ascontiguousarray(code[order], dtype=np.int64)
                d_s = np.ascontiguousarray(np.array(list(cells.values()), dtype=np.float64)[order], dtype=np.float64)
            code_parts.append(c_s)
            d0_parts.append(d_s)
            z_len[z] = len(c_s)
            off += len(c_s)
        else:
            z_len[z] = 0
    codes_all = np.concatenate(code_parts) if code_parts else np.empty(0, dtype=np.int64)
    d0_all = np.concatenate(d0_parts) if d0_parts else np.empty(0, dtype=np.float64)
    return z_axis, z_a0, z_a1, z_sign, z_clear, z_has_r, z_reach, z_off, z_len, codes_all, d0_all


def zone_votes(maps: dict, lod: int, tris, zones=EXPOSED_ZONES, *, _packed: dict | None = None) -> list:
    """zone_vote for many triangles at once, with the same result for each: the
    samples at once (_vote_samples), each one's zone as zone_of finds it
    (_zones_at), and per triangle the zone with the most samples, the one met
    first among equals (Counter.most_common keeps insertion order)."""
    if len(tris) == 0:
        return []
    from dsfforza import _accel

    if _accel.load() is not None and len(zones) <= 32:
        tris_arr = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
        if not np.isfinite(tris_arr).all():
            raise ValueError("zone_votes: a triangle point is not finite")
        if _packed is not None:
            tbl = _packed.get(lod)
            if tbl is None:
                tbl = _pack_zone_tables(maps, lod, zones)
                _packed[lod] = tbl
        else:
            tbl = _pack_zone_tables(maps, lod, zones)
        fast = _accel.exposed_zone_votes(tris_arr, *tbl, BAY_CELL, ZONE_STEP, ZONE_SHARE)
        if fast is not None:
            names = [z[0] for z in zones]
            out_f: list = [None if z < 0 else names[z] for z in fast.tolist()]
            if (fast == -2).any():
                for t in np.flatnonzero(fast == -2).tolist():
                    out_f[t] = zone_vote(maps, lod, tris[t], zones)
            return out_f
    pts, total = _vote_samples(tris)
    zone = _zones_at(maps, lod, pts, zones)
    owner = np.repeat(np.arange(len(tris)), total)
    voted = np.flatnonzero(zone >= 0)
    out: list = [None] * len(tris)
    if not len(voted):
        return out
    key, at, cnt = np.unique(owner[voted] * len(zones) + zone[voted], return_index=True, return_counts=True)
    tri, z = key // len(zones), key % len(zones)
    o = np.lexsort((voted[at], -cnt, tri))
    best = o[np.flatnonzero(np.r_[True, tri[o][1:] != tri[o][:-1]])]
    for t, k, n in zip(tri[best].tolist(), z[best].tolist(), cnt[best].tolist(), strict=True):
        if n >= ZONE_SHARE * int(total[t]):
            out[t] = zones[k][0]
    return out


def split_exposed(
    body, place, log=None, engine: str | None = None, visible: bool = True, lods=None, *, native_bay=()
) -> tuple[list, dict]:
    """Split the trim subsections of `body` that a missing bonnet, boot lid or
    bumper exposes into their own subsections, one per EXPOSED_MAP tag (inner
    faces of hood*/trunk*, technique INNER_TECHNIQUE; trims hidden by a panel,
    by EXPOSED_ZONES zone and facing). Each new subsection carries `exposed`
    (the tag) and `exposed_uv` (its EXPOSED_SENTINEL, which
    add_geometry(exposed=True) writes as UV0). Returns (new body, report).
    Untouched sections and subsections stay the same objects.

    A zone's map only says that a trim lies under the cover or inward of the
    bumper skin. With `visible` (default) a zone triangle that can be seen from
    outside the intact car (trim_art.seen_from_outside plus exact front-facing
    ray-triangle visibility and panel occlusion, so slatted grilles whose gaps
    alias in seen_from_outside's 2 cm depth buffer do not hide backing trims)
    keeps its trim: no removable panel hides it, and Forza draws it as the trim
    it is. FER_355Challenge_95's black tail panel and FER_512TR_91's rear grille
    backing both lie under the rear edge of their engine cover and drew the bay
    pictures (research/damage.md, "Visible trims keep their trim")."""
    from dsfforza.convert import forza_materials as fm
    from dsfforza.formats import carbin

    all_lods = sorted({sub.lod for s in body for sub in s.subsections if sub.lod > 0})
    active_lods = sorted(set(all_lods) & set(lods)) if lods is not None else all_lods
    lod_set = set(active_lods)
    zones = exposed_zones(engine)
    maps = zone_maps(body, place, active_lods, zones)
    zone_packed: dict[int, tuple] = {}
    report = Counter()
    tagged = {}  # (section index, subsection index) -> (triangles, [tag per triangle])
    dy, dz = place.dy, place.dz
    for si, section in enumerate(body):
        name = section.name.lower()
        panel = name.startswith(("hood", "trunk"))
        zone_ok = not name.startswith(ZONE_SKIP)
        paint_grid = {}
        for ui, sub in enumerate(section.subsections):
            role = fm.classify(sub.material)[0]
            if sub.lod not in lod_set or role != fm.TRIM or "plate" in sub.material.lower() or not (panel or zone_ok):
                continue
            pool = section.vertices_for(sub)
            if panel and sub.lod not in paint_grid:
                cents, normals = [], []
                for other in section.subsections:
                    if other.lod != sub.lod or fm.classify(other.material)[0] != fm.PAINT:
                        continue
                    ot = other.tri_array()
                    if not len(ot):
                        continue
                    op = carbin.pool_arrays(section.vertices_for(other))[0]
                    op_d = np.column_stack((-op[:, 0], op[:, 1] + dy, -op[:, 2] + dz))
                    p0, p1, p2 = op_d[ot[:, 0]], op_d[ot[:, 1]], op_d[ot[:, 2]]
                    cr = np.cross(p1 - p0, p2 - p0)
                    clen = np.sqrt((cr * cr).sum(axis=1))
                    ok = clen > 1e-12
                    if ok.any():
                        cn = (p0[ok] + p1[ok] + p2[ok]) / 3.0
                        nm = cr[ok] / clen[ok, None]
                        cents.extend(zip(cn[:, 0].tolist(), cn[:, 1].tolist(), cn[:, 2].tolist(), strict=True))
                        normals.extend(zip(nm[:, 0].tolist(), nm[:, 1].tolist(), nm[:, 2].tolist(), strict=True))
                paint_grid[sub.lod] = Grid(cents, normals, cell=0.1)
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pp = carbin.pool_arrays(pool)[0]
            pp_d = np.column_stack((-pp[:, 0], pp[:, 1] + dy, -pp[:, 2] + dz))
            p0, p1, p2 = pp_d[t_arr[:, 0]], pp_d[t_arr[:, 1]], pp_d[t_arr[:, 2]]
            cr = np.cross(p1 - p0, p2 - p0)
            clen = np.sqrt((cr * cr).sum(axis=1))
            valid_n = clen > 1e-12
            safe_l = np.where(valid_n, clen, 1.0)[:, None]
            nrms_arr = cr / safe_l
            tags: list[str | None] = [None] * len(t_arr)
            vi = np.flatnonzero(valid_n)
            if len(vi):
                if panel:
                    grid = paint_grid[sub.lod]
                    if grid.points:
                        cents_v = (p0[vi] + p1[vi] + p2[vi]) / 3.0
                        dists, n_idx, lens = grid.nearest_arrays(cents_v, 1)
                        starts = np.cumsum(lens) - lens
                        hit_m = (lens > 0) & (dists[np.minimum(starts, max(0, len(dists) - 1))] < INNER_REACH)
                        if hit_m.any():
                            hi_j = np.flatnonzero(hit_m)
                            hi_ti = vi[hi_j]
                            g_nrms = grid.__dict__.get("_val_nrms")
                            if g_nrms is None:
                                g_nrms = grid._val_nrms = np.asarray(grid.values, dtype=np.float64).reshape(-1, 3)
                            dots_p = (nrms_arr[hi_ti] * g_nrms[n_idx[starts[hi_j]]]).sum(axis=1)
                            keep_p = dots_p < -0.3
                            if keep_p.any():
                                sel_ti = hi_ti[keep_p]
                                for ti, tg in zip(
                                    sel_ti.tolist(), _axis_tags_array("inner", nrms_arr[sel_ti]), strict=True
                                ):
                                    tags[ti] = tg
                else:
                    v_tris = np.stack((p0[vi], p1[vi], p2[vi]), axis=1)
                    votes = zone_votes(maps, sub.lod, v_tris, zones, _packed=zone_packed)
                    skip_bay = sub.material.lower() in native_bay
                    by_kind: dict[str, list[int]] = defaultdict(list)
                    for ti, kind in zip(vi.tolist(), votes, strict=True):
                        if kind is None or (skip_bay and kind == "bay"):
                            continue
                        by_kind[kind].append(ti)
                    for kind, tis in by_kind.items():
                        for ti, tg in zip(tis, _axis_tags_array(kind, nrms_arr[tis]), strict=True):
                            tags[ti] = tg
            if any(tags):
                tagged[(si, ui)] = (t_arr, tags)
    if visible and tagged:
        _apply_seen_filter(body, tagged, zones, maps, place, report)
    out = []
    for si, section in enumerate(body):
        if not any(key[0] == si and any(tagged[key][1]) for key in tagged):
            out.append(section)
            continue
        new_subs = []
        for ui, sub in enumerate(section.subsections):
            if (si, ui) not in tagged or not any(tagged[(si, ui)][1]):
                new_subs.append(sub)
                continue
            t_arr, tags_list = tagged[(si, ui)]
            groups: dict[str | None, list[int]] = defaultdict(list)
            for k_i, tag in enumerate(tags_list):
                groups[tag].append(k_i)
            for tag, ks in groups.items():
                idx = t_arr[ks].reshape(-1).tolist()
                material = INNER_TECHNIQUE if tag and tag.startswith("inner") else sub.material
                part = carbin.SubSection(material, sub.lod, 4, sub.uv_transform, idx)
                part.exposed, part.exposed_uv = tag, EXPOSED_SENTINEL.get(tag)
                new_subs.append(part)
                if tag:
                    report[f"{_kind_of(tag)} lod {sub.lod}"] += len(idx) // 3
        out.append(dataclasses.replace(section, subsections=new_subs))
    if log and report:
        log("exposed geometry: " + ", ".join(f"{k} {v}" for k, v in sorted(report.items())))
    return out, dict(report)


@functools.cache
def _ray_directions() -> tuple[np.ndarray, ...]:
    """Upper-hemisphere unit view directions (Forza space, +y up) for exact ray occlusion."""
    from dsfforza.convert import trim_art

    dirs = [np.array([0.0, 1.0, 0.0], dtype=np.float64)]
    for elevation in RAY_ELEVATIONS:
        e = math.radians(elevation)
        ce, se = math.cos(e), math.sin(e)
        for az in range(0, 360, trim_art.VIEW_AZIMUTH_STEP):
            a = math.radians(az)
            dirs.append(np.array([ce * math.sin(a), se, ce * math.cos(a)], dtype=np.float64))
    return tuple(dirs)


def _ray_probes(tris: np.ndarray) -> np.ndarray:
    """7 interior barycentric probes per triangle (centroid, 3 corners and 3 edge midpoints pulled 25% in)."""
    cent = tris.mean(1, keepdims=True)
    v_in = tris + (cent - tris) * 0.25
    mids = 0.5 * (tris + np.roll(tris, -1, axis=1))
    m_in = mids + (cent - mids) * 0.25
    return np.concatenate((cent, v_in, m_in), axis=1)


def _lod_occluders_with_zones(body, lod: int, zones) -> tuple[np.ndarray, np.ndarray]:
    """Opaque triangles (non-glass, non-skip) at `lod` in Forza space and each triangle's
    removable-panel zone index (-1 for fixed/non-panel geometry)."""
    from dsfforza.convert import forza_materials as fm
    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    chunks, zids = [], []
    for section in body:
        sn = section.name.lower()
        zid = next((zi for zi, (_, is_panel, *_) in enumerate(zones) if is_panel(sn)), -1)
        for sub in section.subsections:
            if sub.lod != lod or fm.classify(sub.material)[0] in (fm.GLASS, fm.SKIP):
                continue
            ta = sub_tri_array(sub)
            if len(ta):
                chunks.append(pool_arrays(section.vertices_for(sub))[0][ta])
                zids.append(np.full(len(ta), zid, dtype=np.int8))
    if not chunks:
        return np.zeros((0, 3, 3), dtype=np.float64), np.zeros(0, dtype=np.int8)
    return np.concatenate(chunks, axis=0), np.concatenate(zids, axis=0)


def _ray_cell_grid(
    pu: np.ndarray,
    pv: np.ndarray,
    tu_min: np.ndarray,
    tu_max: np.ndarray,
    tv_min: np.ndarray,
    tv_max: np.ndarray,
    valid: np.ndarray,
) -> tuple[dict[tuple[int, int], list[int]], dict[tuple[int, int], list[int]]]:
    """Bin 2D view-plane probes and valid occluder triangles overlapping probe cells into RAY_CELL cells."""
    u0, v0 = float(pu.min()), float(pv.min())
    inv_cell = 1.0 / RAY_CELL
    p_cu = np.floor((pu - u0) * inv_cell).astype(np.int64)
    p_cv = np.floor((pv - v0) * inv_cell).astype(np.int64)
    nu = int(p_cu.max()) + 1
    nv = int(p_cv.max()) + 1
    p_cell: dict[tuple[int, int], list[int]] = defaultdict(list)
    for loc_i, (cu, cv) in enumerate(zip(p_cu.tolist(), p_cv.tolist(), strict=True)):
        p_cell[(cu, cv)].append(loc_i)
    # 2D prefix sum over probe-occupied cells eliminates triangles whose 2D bbox misses all probes.
    has_p = np.zeros((nu + 1, nv + 1), dtype=np.int32)
    has_p[p_cu + 1, p_cv + 1] = 1
    np.cumsum(has_p, axis=0, out=has_p)
    np.cumsum(has_p, axis=1, out=has_p)
    t_cu0 = np.clip(np.floor((tu_min - u0) * inv_cell).astype(np.int64), 0, nu - 1)
    t_cu1 = np.clip(np.floor((tu_max - u0) * inv_cell).astype(np.int64), 0, nu - 1)
    t_cv0 = np.clip(np.floor((tv_min - v0) * inv_cell).astype(np.int64), 0, nv - 1)
    t_cv1 = np.clip(np.floor((tv_max - v0) * inv_cell).astype(np.int64), 0, nv - 1)
    hit_any = valid & (
        has_p[t_cu1 + 1, t_cv1 + 1] - has_p[t_cu0, t_cv1 + 1] - has_p[t_cu1 + 1, t_cv0] + has_p[t_cu0, t_cv0] > 0
    )
    cell_tris: dict[tuple[int, int], list[int]] = defaultdict(list)
    cu0_l, cu1_l = t_cu0.tolist(), t_cu1.tolist()
    cv0_l, cv1_l = t_cv0.tolist(), t_cv1.tolist()
    for ti in np.flatnonzero(hit_any).tolist():
        for cu in range(cu0_l[ti], cu1_l[ti] + 1):
            for cv in range(cv0_l[ti], cv1_l[ti] + 1):
                if (cu, cv) in p_cell:
                    cell_tris[(cu, cv)].append(ti)
    return p_cell, cell_tris


def _ray_view_step(
    origins: np.ndarray,
    tri_idx: np.ndarray,
    nrms: np.ndarray,
    d: np.ndarray,
    occ_verts: np.ndarray,
    occ_zid: np.ndarray,
    best_miss: np.ndarray,
    best_panel: np.ndarray,
) -> None:
    """Exact 2D-grid-accelerated ray-triangle occlusion along one upper-hemisphere direction `d`."""
    dots = nrms @ d
    p_ids = np.flatnonzero((dots > 1e-3)[tri_idx])
    if not len(p_ids):
        return
    ref = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.99 else np.array([0.0, 0.0, 1.0])
    u = np.cross(ref, d)
    u /= np.linalg.norm(u)
    basis = np.column_stack((u, np.cross(d, u), d))
    pp = origins[p_ids] @ basis
    pu, pv, pd = pp[:, 0], pp[:, 1], pp[:, 2]
    tp = (occ_verts @ basis).reshape(-1, 3, 3)
    tu, tv, td = tp[:, :, 0], tp[:, :, 1], tp[:, :, 2]
    tu_min, tu_max = tu.min(1), tu.max(1)
    tv_min, tv_max = tv.min(1), tv.max(1)
    om = (
        (tu_max >= pu.min())
        & (tu_min <= pu.max())
        & (tv_max >= pv.min())
        & (tv_min <= pv.max())
        & (td.max(1) > pd.min() + RAY_EPS)
    )
    oidx = np.flatnonzero(om)
    if not len(oidx):
        t_ids = tri_idx[p_ids]
        np.maximum.at(best_miss, t_ids, dots[t_ids])
        return
    tu, tv, td = tu[oidx], tv[oidx], td[oidx]
    oz = occ_zid[oidx]
    e1u, e1v = tu[:, 1] - tu[:, 0], tv[:, 1] - tv[:, 0]
    e2u, e2v = tu[:, 2] - tu[:, 0], tv[:, 2] - tv[:, 0]
    det = e1u * e2v - e1v * e2u
    valid = np.abs(det) > 1e-12
    inv_det = np.where(valid, 1.0 / np.where(valid, det, 1.0), 0.0)
    p_cell, cell_tris = _ray_cell_grid(pu, pv, tu_min[oidx], tu_max[oidx], tv_min[oidx], tv_max[oidx], valid)
    for ck, loc_list in p_cell.items():
        lp = np.array(loc_list, dtype=np.int64)
        t_ids = tri_idx[p_ids[lp]]
        tlist = cell_tris.get(ck)
        if not tlist:
            np.maximum.at(best_miss, t_ids, dots[t_ids])
            continue
        tarr = np.array(tlist, dtype=np.int64)
        ru = pu[lp][:, None] - tu[tarr, 0][None, :]
        rv = pv[lp][:, None] - tv[tarr, 0][None, :]
        b1 = (ru * e2v[tarr][None, :] - rv * e2u[tarr][None, :]) * inv_det[tarr][None, :]
        b2 = (e1u[tarr][None, :] * rv - e1v[tarr][None, :] * ru) * inv_det[tarr][None, :]
        inside = (b1 >= -1e-6) & (b2 >= -1e-6) & (b1 + b2 <= 1.0 + 1e-6)
        hit_d = (
            td[tarr, 0][None, :] + b1 * (td[tarr, 1] - td[tarr, 0])[None, :] + b2 * (td[tarr, 2] - td[tarr, 0])[None, :]
        )
        dist = np.where(inside & (hit_d > pd[lp][:, None] + RAY_EPS), hit_d - pd[lp][:, None], np.inf)
        best_j = np.argmin(dist, axis=1)
        is_miss = np.isinf(dist[np.arange(len(lp)), best_j])
        if is_miss.any():
            mt = t_ids[is_miss]
            np.maximum.at(best_miss, mt, dots[mt])
        hit_z = np.where(is_miss, -1, oz[tarr[best_j]])
        hit_panel = hit_z >= 0
        if hit_panel.any():
            pt, pz = t_ids[hit_panel], hit_z[hit_panel]
            np.maximum.at(best_panel, (pt, pz), dots[pt])


def _ray_panel_visibility(body, lod: int, tris: np.ndarray, zones) -> tuple[np.ndarray, np.ndarray]:
    """Per triangle in `tris` (Forza space): (best_miss_dot, best_panel_dot[zone]) over
    front-facing upper-hemisphere rays from 7 interior probes."""
    n = len(tris)
    best_miss = np.zeros(n, dtype=np.float64)
    best_panel = np.zeros((n, len(zones)), dtype=np.float64)
    if not n:
        return best_miss, best_panel
    occ_tris, occ_zid = _lod_occluders_with_zones(body, lod, zones)
    if not len(occ_tris):
        best_miss[:] = 1.0
        return best_miss, best_panel
    from dsfforza import _accel

    fast = _accel.exposed_ray_visibility(
        tris, occ_tris, occ_zid, _ray_directions(), len(zones), ray_eps=RAY_EPS, ray_cell=RAY_CELL
    )
    if fast is not None:
        return fast
    occ_verts = np.ascontiguousarray(occ_tris.reshape(-1, 3), dtype=np.float64)
    cr = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    nrms = cr / np.maximum(np.linalg.norm(cr, axis=1, keepdims=True), 1e-12)
    origins = _ray_probes(tris).reshape(-1, 3)
    tri_idx = np.repeat(np.arange(n, dtype=np.int64), 7)
    for d in _ray_directions():
        _ray_view_step(origins, tri_idx, nrms, d, occ_verts, occ_zid, best_miss, best_panel)
    return best_miss, best_panel


def _retag_or_drop_by_rays(
    items: list,
    rem_idx: list[int],
    best_miss: np.ndarray,
    best_panel: np.ndarray,
    lod: int,
    zones,
    maps: dict | None,
    place,
    out: dict,
    retagged: dict,
) -> None:
    """Keep triangles occluded by their voted panel (not more face-on unobstructed intact),
    reassign behind-bumper triangles occluded by another covering zone, and drop the rest."""
    zone_index = {kind: zi for zi, (kind, *_) in enumerate(zones)}
    retag_by_z2: dict[int, list[tuple[tuple, int, list]]] = defaultdict(list)
    best_z2_arr = np.argmax(best_panel, axis=1).tolist()
    miss_l = best_miss.tolist()
    panel_l = best_panel.tolist()
    can_retag = maps is not None and place is not None
    for r_i, item_i in enumerate(rem_idx):
        key, k, corners, tag = items[item_i]
        zi = zone_index[_kind_of(tag)]
        miss_d = miss_l[r_i]
        p_row = panel_l[r_i]
        if p_row[zi] > 0.0 and miss_d <= p_row[zi]:
            continue
        best_z2 = best_z2_arr[r_i]
        if can_retag and best_z2 != zi and p_row[best_z2] > 0.0 and miss_d <= p_row[best_z2]:
            retag_by_z2[best_z2].append((key, k, corners))
            continue
        out[key].add(k)
    if retag_by_z2:
        has_fast = hasattr(place, "dy") and hasattr(place, "dz")
        dy = place.dy if has_fast else 0.0
        dz = place.dz if has_fast else 0.0
        for z2, group in retag_by_z2.items():
            raw_c = np.asarray([g[2] for g in group], dtype=np.float64).reshape(-1, 3, 3)
            if has_fast:
                placed = np.empty_like(raw_c)
                placed[:, :, 0] = -raw_c[:, :, 0]
                placed[:, :, 1] = raw_c[:, :, 1] + dy
                placed[:, :, 2] = -raw_c[:, :, 2] + dz
            else:
                placed = np.array([[place.point(p) for p in g[2]] for g in group], dtype=np.float64)
            votes = zone_votes(maps, lod, placed, (zones[z2],))
            hit_idx = [i for i, v in enumerate(votes) if v is not None]
            miss_set = set(range(len(group))) - set(hit_idx)
            for i in miss_set:
                out[group[i][0]].add(group[i][1])
            if hit_idx:
                ph = placed[hit_idx]
                e1 = ph[:, 1] - ph[:, 0]
                e2 = ph[:, 2] - ph[:, 0]
                nrms = np.cross(e1, e2)
                tags_z2 = _axis_tags_array(zones[z2][0], nrms)
                for i, tg in zip(hit_idx, tags_z2, strict=True):
                    retagged[group[i][0]][group[i][1]] = tg


def _apply_seen_filter(body, tagged: dict, zones, maps: dict, place, report: Counter) -> None:
    """Apply _seen_zone_triangles in place on `tagged` and record dropped counts in `report`."""
    seen_map, retagged = _seen_zone_triangles(body, tagged, zones=zones, maps=maps, place=place)
    for key, updates in retagged.items():
        tags = tagged[key][1]
        for k, new_tag in updates.items():
            tags[k] = new_tag
    for key, picked in seen_map.items():
        tags = tagged[key][1]
        lod = body[key[0]].subsections[key[1]].lod
        for k in picked:
            report[f"seen {_kind_of(tags[k])} lod {lod}"] += 1
            tags[k] = None


def _seen_zone_triangles(body, tagged: dict, zones=EXPOSED_ZONES, maps=None, place=None) -> tuple[dict, dict]:
    """(seen, retagged) for the zone-tagged (not "inner") triangles in `tagged`, LOD by LOD.
    First runs trim_art.seen_from_outside (reusing its cached depth buffers), then exact
    front-facing ray-triangle visibility and panel occlusion on remaining non-downward
    triangles so open slatted grilles and unoccluded trims keep their Forza trim."""
    from dsfforza.convert import trim_art
    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    found = defaultdict(list)  # lod -> [(key, triangle index, corners, tag)]
    for key, (_tris, tags) in tagged.items():
        section = body[key[0]]
        sub = section.subsections[key[1]]
        pool = section.vertices_for(sub)
        pos = pool_arrays(pool)[0]
        t_arr = sub_tri_array(sub)
        z_idx = [k for k, tag in enumerate(tags) if tag and not tag.startswith("inner")]
        if not z_idx:
            continue
        corners_all = pos[t_arr[z_idx]].tolist()
        bucket = found[sub.lod]
        for k, c in zip(z_idx, corners_all, strict=True):
            bucket.append((key, k, c, tags[k]))
    out: dict = defaultdict(set)
    retagged: dict = defaultdict(dict)
    for lod, items in sorted(found.items()):
        candidates = np.array([c for _, _, c, _ in items], dtype=np.float64).reshape(-1, 3, 3)
        static_occ, dyn_occ = trim_art.lod_triangles_split(body, lod)
        seen = trim_art.seen_from_outside(static_occ, candidates, extra_occluders=dyn_occ)
        rem_idx = []
        for idx, ((key, k, _, tag), is_seen) in enumerate(zip(items, seen.tolist(), strict=True)):
            if is_seen:
                out[key].add(k)
            elif not tag.endswith("-y"):
                rem_idx.append(idx)
        if rem_idx:
            best_miss, best_panel = _ray_panel_visibility(body, lod, candidates[rem_idx], zones)
            _retag_or_drop_by_rays(items, rem_idx, best_miss, best_panel, lod, zones, maps, place, out, retagged)
    return dict(out), {k: v for k, v in retagged.items() if v}


def _smooth_labels_from_nbrs(labels: list, areas: list, nbrs: list[list[int]], passes: int) -> tuple[list, int]:
    n = len(labels)
    labels = list(labels)
    for _ in range(passes):
        new = list(labels)
        for t in range(n):
            nb = nbrs[t]
            if not nb:
                continue
            lt = labels[t]
            same = True
            for u in nb:
                if labels[u] != lt:
                    same = False
                    break
            if same:
                continue
            w: dict = {lt: areas[t]}
            for u in nb:
                lu = labels[u]
                w[lu] = w.get(lu, 0.0) + areas[u]
            best_k = lt
            best_v = w[lt]
            for k, v in w.items():
                if v > best_v:
                    best_v = v
                    best_k = k
            new[t] = best_k
        labels = new
    merged = 0
    for _ in range(12):
        comp, patches = [-1] * n, []
        for t in range(n):
            if comp[t] >= 0:
                continue
            cid = len(patches)
            comp[t] = cid
            lt = labels[t]
            members = []
            area_sum = 0.0
            stack = [t]
            while stack:
                x = stack.pop()
                members.append(x)
                area_sum += areas[x]
                for u in nbrs[x]:
                    if comp[u] < 0 and labels[u] == lt:
                        comp[u] = cid
                        stack.append(u)
            patches.append((area_sum, members))
        changed = 0
        for area, members in sorted(patches, key=lambda p: p[0]):
            if area >= ISLAND_AREA_MAX:
                break
            if area >= ISLAND_AREA and len(members) > ISLAND_TRIANGLES:
                continue
            own = labels[members[0]]
            border: Counter = Counter()
            for x in members:
                for u in nbrs[x]:
                    lu = labels[u]
                    if lu != own:
                        border[lu] += 1
            if not border:
                continue  # a separate piece of geometry: keep its vote
            new_lab = border.most_common(1)[0][0]
            for x in members:
                labels[x] = new_lab
            changed += 1
        merged += changed
        if not changed:
            break
    return labels, merged


def _smooth_labels_accel(labels: list, areas: list, tri_qcodes: np.ndarray, passes: int) -> tuple[list, int] | None:
    from dsfforza import _accel

    if _accel.load() is None:
        return None
    n = len(labels)
    uniq: list = []
    lmap: dict = {}
    lab_ids = np.empty(n, dtype=np.int32)
    for i, lab in enumerate(labels):
        lid = lmap.get(lab)
        if lid is None:
            lid = len(uniq)
            lmap[lab] = lid
            uniq.append(lab)
        lab_ids[i] = lid
    corners_i64 = np.zeros((n, 3, 3), dtype=np.int64)
    corners_i64[:, :, 0] = tri_qcodes
    fast = _accel.exposed_smooth_labels(
        lab_ids,
        np.asarray(areas, dtype=np.float64),
        corners_i64,
        passes=passes,
        island_area=ISLAND_AREA,
        island_triangles=ISLAND_TRIANGLES,
        island_area_max=ISLAND_AREA_MAX,
    )
    if fast is None:
        return None
    new_ids, merged = fast
    return [uniq[i] for i in new_ids.tolist()], merged


def smooth_labels_arrays(labels: list, areas: list, tri_qcodes: np.ndarray, passes: int = 2) -> tuple[list, int]:
    """Array-native smooth_labels for packed int64 corner codes (T, 3)."""
    n = len(labels)
    if not n:
        return [], 0
    fast = _smooth_labels_accel(labels, areas, tri_qcodes, passes)
    if fast is not None:
        return fast
    # Build interleaved (t*3 + slot) edges so stable sort preserves exact dict insertion order.
    ea = np.empty(n * 3, dtype=np.int64)
    eb = np.empty(n * 3, dtype=np.int64)
    ea[0::3] = tri_qcodes[:, 0]
    eb[0::3] = tri_qcodes[:, 1]
    ea[1::3] = tri_qcodes[:, 1]
    eb[1::3] = tri_qcodes[:, 2]
    ea[2::3] = tri_qcodes[:, 2]
    eb[2::3] = tri_qcodes[:, 0]
    valid = ea != eb
    va = ea[valid]
    vb = eb[valid]
    orig_pos = np.flatnonzero(valid)
    ts = (orig_pos // 3).astype(np.int32)
    rec = np.empty(len(va), dtype=[("lo", "<i8"), ("hi", "<i8")])
    rec["lo"] = np.minimum(va, vb)
    rec["hi"] = np.maximum(va, vb)
    order = np.argsort(rec, kind="stable")
    s_rec = rec[order]
    m = len(s_rec)
    nbrs: list[list[int]] = [[] for _ in range(n)]
    if m:
        diff = np.empty(m, dtype=bool)
        diff[0] = True
        diff[1:] = s_rec[1:] != s_rec[:-1]
        starts = np.flatnonzero(diff)
        ends = np.empty_like(starts)
        ends[:-1] = starts[1:]
        ends[-1] = m
        cnts = ends - starts
        keep = (cnts >= 2) & (cnts <= 4)
        k_starts = starts[keep]
        k_cnts = cnts[keep]
        if len(k_starts):
            # Sort edge groups by first occurrence (exact Python dict insertion order).
            first_orig = orig_pos[order[k_starts]]
            g_ord = np.argsort(first_orig)
            k_starts = k_starts[g_ord]
            k_cnts = k_cnts[g_ord]
            s_ts = ts[order].tolist()
            for st_i, cn_i in zip(k_starts.tolist(), k_cnts.tolist(), strict=True):
                if cn_i == 2:
                    a, b = s_ts[st_i], s_ts[st_i + 1]
                    nbrs[a].append(b)
                    nbrs[b].append(a)
                else:
                    grp = s_ts[st_i : st_i + cn_i]
                    for a in grp:
                        nbrs[a].extend(b for b in grp if b != a)
    return _smooth_labels_from_nbrs(labels, areas, nbrs, passes)


def smooth_labels(labels: list, areas: list, corners: list, passes: int = 2) -> tuple[list, int]:
    """Clean up a per-triangle panel labelling over the mesh (triangles joined
    by shared edges, corners given as position keys): `passes` rounds of an
    area-weighted majority filter, then connected patches of one label smaller
    than ISLAND_AREA (or of at most ISLAND_TRIANGLES triangles, below
    ISLAND_AREA_MAX) take the label they share most edges with. Returns
    (labels, patches merged)."""
    n = len(labels)
    owners: dict = {}
    owners_get = owners.get
    for t, cs in enumerate(corners):
        c0, c1, c2 = cs[0], cs[1], cs[2]
        if c0 != c1:
            e = (c0, c1) if c0 < c1 else (c1, c0)
            lst = owners_get(e)
            if lst is None:
                owners[e] = [t]
            else:
                lst.append(t)
        if c1 != c2:
            e = (c1, c2) if c1 < c2 else (c2, c1)
            lst = owners_get(e)
            if lst is None:
                owners[e] = [t]
            else:
                lst.append(t)
        if c2 != c0:
            e = (c2, c0) if c2 < c0 else (c0, c2)
            lst = owners_get(e)
            if lst is None:
                owners[e] = [t]
            else:
                lst.append(t)
    nbrs: list[list[int]] = [[] for _ in range(n)]
    for ts in owners.values():
        m = len(ts)
        if m == 2:
            a, b = ts[0], ts[1]
            nbrs[a].append(b)
            nbrs[b].append(a)
        elif 2 < m <= 4:
            for a in ts:
                nbrs[a].extend(b for b in ts if b != a)
    return _smooth_labels_from_nbrs(labels, areas, nbrs, passes)
