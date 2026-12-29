"""Exhaust markers of a converted car, moved onto its Forza tailpipes (research/upvh.md, "Exhaust markers").

Where DSF puts exhaust effects (confirmed-static, FUN_0088E310): every UPVH
marker record (type 3) with role 0x4D (77) is one exhaust. The parser copies
its position (+ the model offset at spec+0x35F0) and quaternion into a
0x2C-byte slot at spec+0x39A0, with the record index and the body of its
nearest ancestor that has one; the slot count is a byte at spec+0x4931. The
next array (role 0x57) starts at spec+0x3A50, so there is room for 4 and no
bounds check. FUN_00881DD0 emits one particle effect per slot through
the marker's matrix, and the engine sound's emitter B sits at the first one
(engine-sound.md). The flow direction is the marker's local -z: 139 of 289 vanilla markers tilt
from -z (downward on downturned tips like Classic 04 at -30.8 deg and id 154 at
-65.3 deg, outward on angled tips like Saloon 15 at +-12.1 deg, and +-x on side
exits like Classic 06). Vanilla cars have 0 to 4 (150 cars: 13, 33, 80, 0, 24),
one per tailpipe, as children of the exhaust parts (roles 136 at -x, 15 at +x)
or of the body.

A converted car kept the host's markers, so the smoke came out where the
host's pipes were (the Focus ST on host 127: two pipes 0.49 m either side of
the centre line and 15 cm inside its bumper, under a car with one twin-tip
outlet in the middle of the diffuser).

The fix finds the openings on the Forza `exhaust*` sections (the vanilla
variant the body uses) and moves the host's markers onto them:

1. Tips (find_tips): each connected piece of exhaust mesh flows straight
   back (DSF -z), or out of its side when it ends flush with the body's side
   (GT1 and touring cars' pipes behind the front wheels). A unique downturned
   cavity whose lip forms the end of the piece supplies the opening directly.
   For other pieces the triangles
   reaching into the outermost DEPTH along the flow are the opening, split
   where they don't connect. Match physical rims to each pipe-sized band
   before testing occlusion. Disjoint bores get separate tips even in a
   single housing. The outermost overlapping projection stays unless it
   is a mouthless shroud over a nearby cavity or a nonplanar bezel
   around separate visible bores. Filter by body inset and
   rear stagger, recutting mixed flows from behind to check for sill pipes.
   With planar rims present, discard unrelated fittings and opposing open
   ends. On named pieces, check unresolved boxes against pipe inlets
   and terminal side cavities, and recut proven small conical bores. If no band
   survives, check the named mesh for physical exits on other axes.
   A car whose exhaust sections give no opening (or that has none: the F40,
   the 360, the Corvette 60 model their pipes in the bumper or body) takes
   the openings of its pipes elsewhere (find_pipes: tubes round the flow at
   the body's rear or flush with its side, low on the body, no lamp inside).
2. Markers (patch_upvh): as many as the openings, up to the 4 the game has
   room for. A host with fewer gets copies of its own exhaust marker records
   (inserted next to the one copied, same parent); a host with more loses the
   extra records (innermost first). Both write the fields that follow the
   tree's shape again (_retree: the hinge pop counts), so a copy after the
   last leaf of a hinged bumper pops its hinge once. Markers go to the openings in x order; a
   wide opening (twin tip) gets two at the centres of its halves when the
   host has the markers; more tips than 4 share markers between neighbours.
3. No tip found: the host's markers are moved by the host-body-to-Forza-body
   box map the damage plan uses for its panels, or kept without one. A host
   with no exhaust marker needs a unique body for every opening across
   all emitted LODs (exhaust_mounts.py).

Inserting or dropping markers shifts later indices. Finish damage and cockpit
edits first, then resolve light parents again after the marker edits.

    uv run dsff exhaust tips out/cache/fh1/FOR_FocusST_12 [--dy -0.165 --dz -0.05]
    uv run dsff exhaust host <archive> --id 127
    uv run dsff exhaust survey out/final/work --out out/exhaust/survey.json   # host markers vs Forza tips
"""

from __future__ import annotations

import argparse
import json
import math
import re
import struct
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import combinations
from pathlib import Path

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.formats import upvh as upvh_mod
from dsfforza.formats.upvh import parents
from dsfforza.formats.upvh import retree as _retree

ROLE = 0x4D  # UPVH marker role of an exhaust (FUN_0088E310)
MAX_MARKERS = 4  # slots at spec+0x39A0, 0x2C each, up to the role-0x57 array at +0x3A50
MARKER_TYPE = 3
SECTION = re.compile(r"exhaus", re.IGNORECASE)  # exhaustLa, exhaustRa, exhausta; `exhausb` on five FM4 cars
WELD = 1e-3  # m: Cartesian cell width for the rounded vertex keys in _welded
# Candidate gaps in metres, measured with each test omitted on the 722 cached models
# (research/upvh.md, "Exhaust markers", #529). Keep the two reach tests independent:
# an end can be near the curved bumper there but well ahead of the rearmost tip.
REACH = 0.15  # extra inset relative to the nearest opening: 0.1462 to 0.1590
REAR_REACH = 0.08  # forward of the rearmost opening: 0.0621 to 0.0979
MAX_GAP = 1.0  # absolute inset from the local body: 0.9202 to 1.0482
MIN_SIZE, MAX_SIZE = 0.03, 0.45  # larger side: 0.0234 to 0.0337 and 0.4412 to 0.4850
MIN_THICK = 0.01  # smaller side: 0.0037 to 0.0191
# Geometric packing of two side-by-side circular pipes of diameter h: width >= 2h.
TWIN_ASPECT = 2.0  # an opening this many times wider than tall can take two markers
# TODO(fit, #529): neither game supplies the band/corner cuts or corresponding
# outer/centre rim reaches. The Xbox plateau doesn't hold on FH4 (research/upvh.md).
DEPTH = 0.04  # m: the rear end of a piece that counts as its opening
BOX_DEPTH = 0.12  # m: the part of the opening's triangles that gives its cross-section
# Side-exit inset measured against lower-half body triangles (window-free):
# exhaust sections gap 0.0818 to 0.0990 m (fallback pipes 0.0633 to 0.1498 m).
SIDE_GAP = 0.09  # m: how close to the body's side a side exit ends
BACK = (0.0, 0.0, -1.0)  # DSF model space: +z forward, so the flow of a rear pipe is -z
# find_pipes: 47 models reach this fallback. Gaps below are for trim and chrome on those bodies.
PIPE_MAX_SIZE = 0.25  # m: larger side 0.2025 to 0.3165
PIPE_REAR = 0.3  # m from the back: 0.2533 to 3.0800 (0.2784 to 0.3559 on the other bodies)
PIPE_MAX_SIDE_HEIGHT = 0.25  # lower quarter of the body: centre heights 0.2088 to 0.2672
PIPE_WALL = math.sqrt(0.5)  # cos(45 deg): wall triangles face closer to radial than axial
PIPE_MEAN_WALL = 0.5  # max area-weighted mean |normal . axis| on walls: tubes <= 0.426, 45-deg cones >= 0.504
PIPE_MAX_GAP = math.pi / 4  # 45 deg: max empty angular gap round axis (tubes <= 36.5 deg, next >= 46.4 deg)
# Forza's names exclude wheels, the cabin, suspension tubes and door seals.
PIPE_SKIP_SECTIONS = ("wheel", "interior")
PIPE_SKIP_TECHNIQUES = frozenset({"undercarriage", "weatherstrip"})
# Open-rim refinement (#684): refine each selected opening from the piece's actual rim loop
# (concave inner cavity boundary or uncapped tube boundary; Stokes vector area gives the outward
# normal and area centroid). Gaps measured on the 722 cached models (1,436 tips; research/upvh.md).
RIM_DIHEDRAL = 0.02  # numeric flatness tolerance (~1.1 deg) for concave vs convex dihedral edges
RIM_RAY_CLEAR = 0.005  # m: min ray distance along +normal to reject loops facing an opposite wall
RIM_PLANARITY = 0.10  # SVD sv2/sv0 of loop vertices (planar rims <= 0.0768)
RIM_OUTWARD = 0.2  # min of max(normal . nominal, -normal_y): wall cuts <= 0.065, real mouths >= 0.322
RIM_DEPTH_RATIO = 0.05  # cavity depth / max(loop span): shallow wall strips <= 0.043, mouths >= 0.053
RIM_FORWARD = 0.1  # max +z component of a side exit's outward normal (forbids forward-facing cuts)
RIM_TWIN_SHARE = 0.25  # min area / max_area for sibling barrels of one multi-barrel opening (0.061 to 0.265)
RIM_SIBLING_COS = 0.9  # min normal . primary_normal (~26 deg) to combine parallel sibling barrels
RIM_BROKEN_SIBLING_COS = 0.5  # min normal . primary_normal (60 deg) for non-planar Siamese barrel guard
RIM_DOT_FLOOR = -0.01  # numeric tolerance on normal . nominal >= 0 for 90-degree downturned rims


@dataclass
class Tip:
    """One tailpipe opening, DSF model space."""

    centre: tuple[float, float, float]
    direction: tuple[float, float, float]  # unit, outward flow normal of the opening
    size: tuple[float, float]  # width and height of the opening in its rim plane (or across nominal flow)
    gap: float = 0.0  # m from the opening out to the body's surface along the flow

    @property
    def across(self) -> tuple[float, float, float]:
        """The opening's horizontal axis: x, or z on a side exit."""
        return (1.0, 0.0, 0.0) if abs(self.direction[2]) >= abs(self.direction[0]) else (0.0, 0.0, 1.0)

    def report(self) -> dict:
        return {
            "centre": [round(c, 4) for c in self.centre],
            "direction": [round(c, 3) for c in self.direction],
            "size": [round(c, 3) for c in self.size],
            "gap": round(self.gap, 3),
        }


# --- the Forza tips ---------------------------------------------------------------


@dataclass
class _ExhaustDraws:
    """Only the pipe draws of a mixed FH4 section, still owned by that section."""

    owner: object
    subsections: list

    @property
    def name(self):
        return self.owner.name


def exhaust_sections(body) -> list:
    sections = []
    mixed = False
    for section in body:
        if SECTION.match(section.name):
            sections.append(section)
        elif draws := [s for s in section.subsections if getattr(s, "is_exhaust", False)]:
            sections.append(_ExhaustDraws(section, draws))
            mixed = True
    if mixed:
        # FH4 can join L/R into one C mesh at another LOD (or the reverse).
        # Read one exterior LOD across both owners, never both copies.
        finest = min(sub.lod for group in sections for sub in group.subsections)
        return [group for group in sections if any(sub.lod == finest for sub in group.subsections)]
    return sections


def _place_pool(pool, place) -> np.ndarray:
    from dsfforza.formats import carbin

    pos = carbin.pool_arrays(pool)[0]
    if not len(pos):
        return pos
    fn = getattr(place, "points_array", None)
    if fn is not None:
        return fn(pos)
    return np.asarray([place.point(p) for p in pos.tolist()], dtype=np.float64)


def _triangles(sections, place, *, sources=None) -> np.ndarray:
    """(n, 3, 3) triangles of the sections at each one's finest LOD, DSF space."""
    from dsfforza.formats import carbin

    chunks = []
    placed_cache: dict[int, np.ndarray] = {}
    for group in sections:
        # Keep the original identities for exhaust_mounts._bands. A pipe in
        # the body must not count as its own bumper when measuring inset.
        if isinstance(group, _ExhaustDraws):
            section, draws = group.owner, group.subsections
        else:
            section = group
            draws = [s for s in section.subsections if not getattr(s, "is_exhaust", False)]
        lods = {sub.lod for sub in draws}
        if not lods:
            continue
        use = min(lods)
        for sub in draws:
            if sub.lod != use:
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            pool = section.vertices_for(sub)
            pid = id(pool)
            placed = placed_cache.get(pid)
            if placed is None:
                placed = _place_pool(pool, place)
                placed_cache[pid] = placed
            chunks.append(placed[t_arr])
            if sources is not None:
                sources.extend((id(section), id(sub), k) for k in range(len(t_arr)))
    if not chunks:
        return np.empty((0, 3, 3), dtype=np.float64)
    return np.concatenate(chunks, axis=0)


def _welded(tris: np.ndarray) -> np.ndarray:
    """(n, 3) vertex ids, vertices in the same rounded cell sharing one."""
    keys = np.ascontiguousarray(np.round(tris.reshape(-1, 3) / WELD).astype(np.int64))
    if not len(keys):
        return np.empty((0, 3), dtype=np.intp)
    _, vid = np.unique(keys.view(np.dtype((np.void, keys.dtype.itemsize * 3))).ravel(), return_inverse=True)
    return vid.reshape(-1, 3)


def _pieces(vid: np.ndarray) -> list[np.ndarray]:
    """Triangle index arrays of the connected pieces of a welded mesh."""
    if not len(vid):
        return []
    parent = list(range(int(vid.max()) + 1))

    def find(a: int) -> int:
        root = a
        while parent[root] != root:
            root = parent[root]
        while parent[a] != root:
            parent[a], a = root, parent[a]
        return root

    for a, b, c in vid.tolist():
        ra = find(a)
        rb = find(b)
        if rb != ra:
            parent[rb] = ra
        rc = find(c)
        if rc != ra:
            parent[rc] = ra
    roots = np.fromiter((find(v) for v in vid[:, 0].tolist()), dtype=np.intp, count=len(vid))
    return [np.nonzero(roots == r)[0] for r in np.unique(roots)]


def _pieces_of(vid: np.ndarray, subset: np.ndarray) -> list[np.ndarray]:
    """_pieces over the triangles `subset` (indices into vid) alone."""
    return [subset[p] for p in _pieces(vid[subset])]


def _body_profile(others: np.ndarray) -> tuple[np.ndarray, np.ndarray, float, float]:
    """Lower-half body triangle AABBs `(t_lo, t_hi)` and `(floor, top)` y bounds.
    Using the lower half excludes upper-body overhangs (rear wings, door mirrors)
    while measuring the bumper and sill surface across a piece's own extent with
    no padding window. Accepts `(n, 3, 3)` triangles or `(m, 3)` points."""
    if not len(others):
        empty = np.empty((0, 3), dtype=np.float64)
        return empty, empty, 0.0, 0.0
    pts = others.reshape(-1, 3)
    floor, top = float(pts[:, 1].min()), float(pts[:, 1].max())
    mid_y = (floor + top) / 2
    if others.ndim == 3:
        t_lo = others.min(axis=1)
        t_hi = others.max(axis=1)
    else:
        t_lo = t_hi = others
    low = t_lo[:, 1] <= mid_y
    return t_lo[low], t_hi[low], floor, top


def _gaps(pts: np.ndarray, t_lo: np.ndarray, t_hi: np.ndarray) -> tuple[float, float | None, bool, float]:
    """`(rear_gap, side_gap, crosses_centre, side_sign)` from `pts` to lower-half body AABBs."""
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    centre = (lo + hi) / 2
    behind = (t_hi[:, 0] >= lo[0]) & (t_lo[:, 0] <= hi[0])
    rear_gap = max(0.0, float(lo[2] - t_lo[behind, 2].min())) if behind.any() else 0.0
    crosses = bool(lo[0] <= 0 <= hi[0])
    side = 1.0 if centre[0] > 0 else -1.0
    beside = (t_hi[:, 2] >= lo[2]) & (t_lo[:, 2] <= hi[2])
    if beside.any():
        outer = float(t_hi[beside, 0].max()) if side > 0 else float((-t_lo[beside, 0]).max())
        side_gap: float | None = max(0.0, outer - float((side * pts[:, 0]).max()))
    else:
        side_gap = None
    return rear_gap, side_gap, crosses, side


def _outward(pts: np.ndarray, t_lo: np.ndarray, t_hi: np.ndarray) -> list[tuple[tuple[float, float, float], float]]:
    """A piece's flow directions to try, each with how far the piece's end
    stays inside the body that way: straight back (always last), or first out of the side
    it is on when its outer end is nearer the body's side there than its rear
    end is to the body's back (GT1 cars' pipes behind the front wheels)."""
    rear_gap, side_gap, crosses, side = _gaps(pts, t_lo, t_hi)
    # A piece spanning the centre line has no unique outward side. All 213
    # side candidates lie wholly on one side (at least 0.248 m clear).
    if crosses:
        return [(BACK, rear_gap)]
    sg = 0.0 if side_gap is None else side_gap
    if sg < min(rear_gap, SIDE_GAP):
        return [((side, 0.0, 0.0), sg), (BACK, rear_gap)]
    return [(BACK, rear_gap)]


@dataclass(eq=False)
class _Opening:
    direction: tuple[float, float, float]
    gap: float
    lo: np.ndarray
    hi: np.ndarray
    end: float
    part: np.ndarray  # source triangles for exhaust_mounts
    fitting: list[_RimLoop]  # includes ambiguous and non-planar rims
    chosen: list[_RimLoop]  # one barrel, possibly several concentric rims

    def fits(self) -> bool:
        # A direct mouth already passed the size test in its own plane.
        return bool(self.chosen) or _fits(self.hi - self.lo, self.direction)

    @property
    def cavity(self) -> bool:
        return bool(self.chosen) and self.chosen[0].kind == "cavity"

    @cached_property
    def projection(self) -> np.ndarray:
        k = _across_axes(self.direction)
        # A non-planar sibling can veto refinement without erasing the
        # physical outline of the fitting rims (Zonda Cinque).
        rims = self.chosen or self.fitting
        if rims:
            hull = _hull(np.concatenate([lp.pts[:, k] for lp in rims]))
            # A broken patch that misses the box's own axis cannot define
            # that box's footprint. Keep the rectangle for such partial rims.
            if self.chosen or _contains(hull, (self.lo[k] + self.hi[k]) / 2):
                return hull
        (x, y), (u, v) = self.lo[k], self.hi[k]
        return np.array([(x, y), (u, y), (u, v), (x, v)])

    def overlaps(self, other: _Opening) -> bool:
        if self.direction != other.direction:
            return False
        # Siblings from one cut have already separated in the true mouth
        # plane, even if a tilted pair overlaps in the nominal projection.
        if self.fitting and self.fitting is other.fitting:
            return False
        # A broken loop can touch several disjoint bands. Its vertices
        # outside either cut cannot join them (Divo, RX-7 Spirit R).
        axes = _across_axes(self.direction)
        if not ((self.lo[axes] < other.hi[axes]).all() and (other.lo[axes] < self.hi[axes]).all()):
            return False
        return _overlap(self.projection, other.projection)

    @cached_property
    def tip(self) -> Tip:
        if self.chosen:
            return _rim_tip(self.direction, self.gap, self.chosen)
        centre = (self.lo + self.hi) / 2
        a = int(np.argmax(np.abs(self.direction)))
        centre[a] = self.end * self.direction[a]
        size = (self.hi - self.lo)[_across_axes(self.direction)]
        return Tip(tuple(float(c) for c in centre), self.direction, (float(size[0]), float(size[1])), self.gap)


def _incident(piece, vid, rims):
    vertices = set().union(*(lp.vids for lp in rims))
    return piece[np.isin(vid[piece], list(vertices)).any(axis=1)]


def _openings(tris: np.ndarray, vid: np.ndarray, piece: np.ndarray, flow, loops: list[_RimLoop]) -> list[_Opening]:
    """One proven downturned mouth or the connected end bands of a piece.
    The fallback takes triangles reaching DEPTH and spans their corners
    within BOX_DEPTH so an angled cut can include the full cross-section."""
    direction, gap = flow
    d = np.asarray(direction)
    out = tris[piece] @ d  # (n, 3): how far out each corner is along the flow
    end = out.max()
    rim = _downturned_mouth(loops, d)
    if rim is not None and _lip_reaches_end(rim, d, tris[piece], vid[piece]):
        # Use the actual lip for overlap, and only its incident triangles for
        # damage ownership. The end-on projection can have zero height.
        part = _incident(piece, vid, [rim])
        return [_Opening(direction, gap, rim.pts.min(axis=0), rim.pts.max(axis=0), float(end), part, [rim], [rim])]
    band = piece[out.max(axis=1) >= end - DEPTH]
    found = []
    for part in _pieces_of(vid, band):
        q = tris[part].reshape(-1, 3)
        q = q[q @ d >= end - BOX_DEPTH]
        found.append(_Opening(direction, gap, q.min(axis=0), q.max(axis=0), float((q @ d).max()), part, [], []))
    return found


def _across_axes(direction) -> list[int]:
    """The coordinates across the flow: (x, y) for a rear pipe, (z, y) for a side exit."""
    return [0, 1] if abs(direction[2]) >= abs(direction[0]) else [2, 1]


def _fits(extent, direction) -> bool:
    """A tailpipe's size across the flow: not flat (the Leaf's `exhaust` panel), not a sill."""
    size = np.asarray(extent)[_across_axes(direction)]
    return size.min() >= MIN_THICK and MIN_SIZE <= size.max() <= MAX_SIZE


def _pick_spread(group: list[Tip], count: int) -> list[Tip]:
    """Deterministically pick `count` well-separated tips from one side bank."""
    ordered = sorted(group, key=lambda t: (t.centre[0], t.centre[2], t.centre[1]))
    if count <= 0:
        return []
    if count >= len(ordered):
        return ordered
    if count == 1:
        return [max(ordered, key=lambda t: abs(t.centre[0]))]
    best = (0, 1)
    best_dist = -1.0
    for i in range(len(ordered)):
        for j in range(i + 1, len(ordered)):
            dist = math.dist(ordered[i].centre, ordered[j].centre)
            if dist > best_dist:
                best_dist = dist
                best = (i, j)
    chosen_idx = [best[0], best[1]]
    chosen_set = set(chosen_idx)
    while len(chosen_idx) < count:
        nxt = max(
            (i for i in range(len(ordered)) if i not in chosen_set),
            key=lambda i: min(math.dist(ordered[i].centre, ordered[j].centre) for j in chosen_idx),
        )
        chosen_set.add(nxt)
        chosen_idx.append(nxt)
    return [ordered[i] for i in chosen_idx]


def _select_locator_tips(tips: list[Tip], cap: int = MAX_MARKERS) -> list[Tip]:
    """Cap authoritative locator tips to DSF's `MAX_MARKERS` (4) role-77 slots
    with deterministic left/right symmetry."""
    if len(tips) <= cap:
        return sorted(tips, key=lambda t: (t.centre[0], t.centre[2], t.centre[1]))
    left = [t for t in tips if t.centre[0] < 0.0]
    right = [t for t in tips if t.centre[0] > 0.0]
    centre = [t for t in tips if t.centre[0] == 0.0]
    n_left = min(len(left), cap // 2)
    n_right = min(len(right), cap // 2)
    rem = cap - n_left - n_right
    n_centre = min(len(centre), rem)
    rem -= n_centre
    while rem > 0:
        if len(left) - n_left >= len(right) - n_right and n_left < len(left):
            n_left += 1
        elif n_right < len(right):
            n_right += 1
        else:
            break
        rem -= 1
    chosen = _pick_spread(left, n_left) + _pick_spread(centre, n_centre) + _pick_spread(right, n_right)
    return sorted(chosen, key=lambda t: (t.centre[0], t.centre[2], t.centre[1]))


def _locator_tips(locators, place) -> list[Tip]:
    """Transform Forza-space stock exhaust locators into DSF-space `Tip`s.

    Fails closed (returns `[]`) if any locator carries non-finite coordinates
    or a zero-length direction vector so `find_tips` falls back cleanly to the
    geometric detector.
    """
    tips: list[Tip] = []
    for loc in locators:
        pos = getattr(loc, "position", None)
        direction = getattr(loc, "direction", None)
        if pos is None or direction is None or len(pos) != 3 or len(direction) != 3:
            return []
        if not all(math.isfinite(v) for v in (*pos, *direction)):
            return []
        centre = tuple(float(c) for c in place.point(pos))
        # Placement rotates 180 deg around Y: (x, y, z) -> (-x, y, -z).
        dx, dy, dz = -float(direction[0]), float(direction[1]), -float(direction[2])
        norm = math.sqrt(dx * dx + dy * dy + dz * dz)
        if norm <= 1e-6 or not math.isfinite(norm) or not all(math.isfinite(c) for c in centre):
            return []
        tips.append(Tip(centre, (dx / norm, dy / norm, dz / norm), (0.0, 0.0), 0.0))
    return _select_locator_tips(tips) if tips else []


def find_tips(body, place, *, locators=None) -> list[Tip]:
    """The tailpipe openings of the Forza body's exhaust sections, DSF space,
    in x order; using authoritative FH4 `Locators.xml` stock entries when
    supplied (via `locators` or `body.exhaust_locators`), else the geometric
    opening detector and `find_pipes` fallback."""
    raw = getattr(body, "exhaust_locators", None) if locators is None else locators
    if raw:
        tips = _locator_tips(raw, place)
        if tips:
            return tips
    others = [s for s in body if not SECTION.match(s.name)]
    other_tris = _triangles(others, place)
    tips = _tips(_triangles(exhaust_sections(body), place), other_tris)
    if tips:
        return tips
    pipes = find_pipes(others, place, body_tris=other_tris)
    return _tips(pipes, other_tris, named=False) if len(pipes) else []


def _section_triangles(section, sub, place) -> np.ndarray:
    from dsfforza.formats import carbin

    t_arr = carbin.sub_tri_array(sub)
    if not len(t_arr):
        return np.empty((0, 3, 3), dtype=np.float64)
    return _place_pool(section.vertices_for(sub), place)[t_arr]


def _is_pipe(
    tris: np.ndarray,
    t_lo: np.ndarray,
    t_hi: np.ndarray,
    rear_min_z: float,
    lamps: np.ndarray,
    floor: float,
    top: float,
) -> bool:
    """Whether a connected piece is a tailpipe (find_pipes): a tube round the
    flow, back or out of the side it is on."""
    pts = tris.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    if not (np.isfinite(lo).all() and np.isfinite(hi).all()):
        return False
    centre = (lo + hi) / 2
    # Rear pipes in the lower half (0.358 to 0.515), side exits lower still.
    if centre[1] > (floor + top) / 2:
        return False
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    area = np.linalg.norm(n, axis=1)
    if area.sum() < 1e-8:
        return False
    n /= np.maximum(area, 1e-12)[:, None]
    _, side_gap, crosses, _ = _gaps(pts, t_lo, t_hi)
    for axis, across in ((2, (0, 1)), (0, (2, 1))):
        size = (hi - lo)[list(across)]
        # MIN_SIZE also separates both dimensions of tubes from narrow
        # trim (smaller side 0.0103 to 0.0355 m).
        if size.min() < MIN_SIZE or size.max() > PIPE_MAX_SIZE:
            continue
        # With both cross-section dimensions and wall majority required,
        # trim rings end at 0.0054 m and tubes start at 0.0152 m.
        if (hi - lo)[axis] < MIN_THICK:
            continue
        an = np.abs(n[:, axis])
        wall = an < PIPE_WALL
        w_area = area[wall]
        w_sum = float(w_area.sum())
        # More wall than end face, and cylindrical on average (not a 45-degree cone).
        if w_sum <= area.sum() / 2 or float((w_area * an[wall]).sum()) / w_sum >= PIPE_MEAN_WALL:
            continue
        # The walls wrap round the axis with no wide angular gap: a rounded tube,
        # not a half-pipe, scoop, or 90-degree rectangular box/frame.
        u, v = n[wall, across[0]], n[wall, across[1]]
        valid = np.hypot(u, v) > 1e-9
        if valid.sum() < 3:
            continue
        ang = np.sort(np.arctan2(v[valid], u[valid]))
        if float(max(np.diff(ang).max(), (ang[0] + 2 * math.pi) - ang[-1])) > PIPE_MAX_GAP + 1e-6:
            continue
        if axis == 2:
            if len(t_lo) and lo[2] - rear_min_z > PIPE_REAR:
                continue
        else:
            if crosses or side_gap is None:
                continue
            if centre[1] > floor + PIPE_MAX_SIDE_HEIGHT * (top - floor):
                continue
            if side_gap > SIDE_GAP:
                continue
        # A bezel surrounds a lamp in all three dimensions. All 19 such
        # pieces contain a lamp centre, none of the tubes do.
        return not ((lamps > lo) & (lamps < hi)).all(axis=1).any()
    return False


def find_pipes(sections, place, *, sources=None, body_tris: np.ndarray | None = None) -> np.ndarray:
    """Triangles (n, 3, 3), DSF space, of the tailpipes a car without exhaust
    sections models in its bumper or body: the F40's three centre pipes are
    chrome tubes of `bumperRa`, the 360's four sit in its bumper, the Cerbera's
    and the Astra V8's exit under the doors. Each connected piece of a trim or
    chrome subsection (its finest LOD) is a pipe when it is a tube round the
    flow (its walls, the triangles facing closer to radial than axial, wrap
    round the axis with no gap wider than PIPE_MAX_GAP), pipe-sized across, in
    the lower part of the body, and ends at the body's rear (PIPE_REAR) or
    flush with its side (SIDE_GAP); with no lamp or glass inside (a lamp's
    bezel). The underbody (`undercarriage`: springs and dampers) and the door
    seals are no pipes."""
    parts, lamps = [], []
    for section in sections:
        lods = {sub.lod for sub in section.subsections}
        if not lods or section.name.lower().startswith(PIPE_SKIP_SECTIONS):
            continue
        for sub in section.subsections:
            if sub.lod != min(lods):
                continue
            role, family = fm.classify(sub.material)
            tris = _section_triangles(section, sub, place)
            if role == fm.GLASS or family == fm.LIGHTS:
                lamps.append(tris.mean(axis=1))
            elif role in (fm.TRIM, fm.CHROME) and sub.material.lower() not in PIPE_SKIP_TECHNIQUES:
                parts.append((id(section), id(sub), tris))
    if body_tris is None:
        body_tris = _triangles(sections, place)
    t_lo, t_hi, floor, top = _body_profile(body_tris)
    if not parts or not len(t_lo):
        return np.zeros((0, 3, 3))
    rear_min_z = float(t_lo[:, 2].min())
    lamp_centres = np.concatenate(lamps) if lamps else np.zeros((0, 3))
    found = []
    for section_id, sub_id, tris in parts:
        vid = _welded(tris)
        for p in _pieces(vid):
            if _is_pipe(tris[p], t_lo, t_hi, rear_min_z, lamp_centres, floor, top):
                found.append(tris[p])
                if sources is not None:
                    sources.extend((section_id, sub_id, int(k)) for k in p)
    return np.concatenate(found) if found else np.zeros((0, 3, 3))


@dataclass
class _RimLoop:
    """One closed boundary loop of a concave cavity or uncapped tube."""

    kind: str  # "cavity" or "open"
    vids: frozenset[int]
    pts: np.ndarray
    centre: np.ndarray
    normal: np.ndarray
    area: float
    planarity: float
    span: tuple[float, float]
    depth: float
    blocked: bool
    edges: tuple[tuple[int, int], ...]  # directed boundary, before the open-loop sign flip


def _ray_hits_mesh(orig: np.ndarray, direction: np.ndarray, tris: np.ndarray) -> bool:
    """Whether ray orig + t * direction (t > RIM_RAY_CLEAR) hits any triangle in `tris`."""
    v0 = tris[:, 0]
    e1 = tris[:, 1] - v0
    e2 = tris[:, 2] - v0
    h = np.cross(direction, e2)
    det = np.einsum("ij,ij->i", e1, h)
    valid = np.abs(det) > 1e-10
    if not valid.any():
        return False
    inv = np.zeros_like(det)
    inv[valid] = 1.0 / det[valid]
    s = orig - v0
    u = inv * np.einsum("ij,ij->i", s, h)
    valid &= (u >= -1e-6) & (u <= 1.0 + 1e-6)
    if not valid.any():
        return False
    q = np.cross(s[valid], e1[valid])
    v = inv[valid] * (q @ direction)
    ok = (v >= -1e-6) & (u[valid] + v <= 1.0 + 1e-6)
    if not ok.any():
        return False
    hit_t = inv[valid][ok] * np.einsum("ij,ij->i", e2[valid][ok], q[ok])
    return bool((hit_t > RIM_RAY_CLEAR).any())


def _piece_vpos(t: np.ndarray, pvid: np.ndarray, *, preserve_constants: bool = True) -> dict[int, np.ndarray]:
    flat_v = pvid.ravel()
    if not len(flat_v):
        return {}
    u_v, inv = np.unique(flat_v, return_inverse=True)
    flat_p = t.reshape(-1, 3)
    cnt = np.bincount(inv).astype(np.float64)
    pos_u = np.column_stack(
        (
            np.bincount(inv, weights=flat_p[:, 0]) / cnt,
            np.bincount(inv, weights=flat_p[:, 1]) / cnt,
            np.bincount(inv, weights=flat_p[:, 2]) / cnt,
        )
    )
    if preserve_constants:
        # Summing identical corners then dividing can round differently at
        # different vertex degrees. Keep level edges and tied extremes exact
        # under translation along any of the cardinal flow axes (#529).
        lo = np.full_like(pos_u, np.inf)
        hi = np.full_like(pos_u, -np.inf)
        np.minimum.at(lo, inv, flat_p)
        np.maximum.at(hi, inv, flat_p)
        np.copyto(pos_u, lo, where=lo == hi)
    return {int(v): pos_u[i] for i, v in enumerate(u_v.tolist())}


def _classify_edges(
    pvid: np.ndarray, normals: np.ndarray, area: np.ndarray, vpos: dict[int, np.ndarray]
) -> tuple[dict[int, list[int]], np.ndarray, np.ndarray, list[tuple[int, int]]]:
    """Classify welded edges of a piece into non-convex flood-fill links, concave/convex counts,
    and open boundary half-edges."""
    edges: dict[tuple[int, int], list[tuple[int, int, int, int]]] = defaultdict(list)
    for li, ((ia, ib, ic), a_val) in enumerate(zip(pvid.tolist(), area.tolist(), strict=True)):
        if a_val < 1e-10:
            continue
        for u, v, opp in ((ia, ib, ic), (ib, ic, ia), (ic, ia, ib)):
            if u != v:
                edges[(u, v) if u < v else (v, u)].append((li, u, v, opp))

    non_convex: dict[int, list[int]] = defaultdict(list)
    concave = np.zeros(len(pvid), dtype=int)
    convex = np.zeros(len(pvid), dtype=int)
    open_edges: list[tuple[int, int]] = []
    pairs_list: list[tuple[int, int, int, int, int, int]] = []
    for inc in edges.values():
        if len(inc) == 1:
            open_edges.append((inc[0][1], inc[0][2]))
        elif len(inc) == 2 and inc[0][1] != inc[1][1]:
            (t0, u0, v0, opp0), (t1, _u1, _v1, opp1) = inc
            pairs_list.append((t0, u0, v0, opp0, t1, opp1))
    if not pairs_list:
        return non_convex, concave, convex, open_edges
    n_p = len(pairs_list)
    pu = np.array([vpos[p[1]] for p in pairs_list], dtype=np.float64)
    pv = np.array([vpos[p[2]] for p in pairs_list], dtype=np.float64)
    po0 = np.array([vpos[p[3]] for p in pairs_list], dtype=np.float64)
    po1 = np.array([vpos[p[5]] for p in pairs_list], dtype=np.float64)
    t0_arr = np.fromiter((p[0] for p in pairs_list), dtype=np.intp, count=n_p)
    t1_arr = np.fromiter((p[4] for p in pairs_list), dtype=np.intp, count=n_p)
    e_vec = pv - pu
    elen = np.sqrt((e_vec * e_vec).sum(axis=1))
    d1 = po1 - pu
    d0 = po0 - pu
    c1 = np.cross(d1, e_vec)
    c0 = np.cross(d0, e_vec)
    safe_el = np.where(elen >= 1e-9, elen, 1.0)
    h1 = np.sqrt((c1 * c1).sum(axis=1)) / safe_el
    h0 = np.sqrt((c0 * c0).sum(axis=1)) / safe_el
    s01 = (d1 * normals[t0_arr]).sum(axis=1) / np.maximum(h1, 1e-9)
    s10 = (d0 * normals[t1_arr]).sum(axis=1) / np.maximum(h0, 1e-9)
    for idx_e in range(n_p):
        if float(elen[idx_e]) < 1e-9:
            continue
        t0, t1 = int(t0_arr[idx_e]), int(t1_arr[idx_e])
        v01, v10 = float(s01[idx_e]), float(s10[idx_e])
        if v01 < -RIM_DIHEDRAL or v10 < -RIM_DIHEDRAL:
            if v01 < -RIM_DIHEDRAL and v10 < -RIM_DIHEDRAL:
                convex[t0] += 1
                convex[t1] += 1
        else:
            non_convex[t0].append(t1)
            non_convex[t1].append(t0)
            if v01 > RIM_DIHEDRAL or v10 > RIM_DIHEDRAL:
                concave[t0] += 1
                concave[t1] += 1
    return non_convex, concave, convex, open_edges


def _build_loops(
    dir_edges: list[tuple[int, int]],
    sign: float,
    kind: str,
    vpos: dict[int, np.ndarray],
    comp_pts: np.ndarray,
    piece_tris: np.ndarray,
) -> list[_RimLoop]:
    """Closed oriented boundary loops from directed half-edges, with Stokes outward normal and
    area-weighted polygon centroid."""
    if not dir_edges:
        return []
    adj: dict[int, list[int]] = defaultdict(list)
    out_deg: Counter[int] = Counter()
    in_deg: Counter[int] = Counter()
    for u, v in dir_edges:
        adj[u].append(v)
        adj[v].append(u)
        out_deg[u] += 1
        in_deg[v] += 1

    seen: set[int] = set()
    loops: list[_RimLoop] = []
    for start in adj:
        if start in seen:
            continue
        comp: set[int] = set()
        stack = [start]
        seen.add(start)
        while stack:
            x = stack.pop()
            comp.add(x)
            for y in adj[x]:
                if y not in seen:
                    seen.add(y)
                    stack.append(y)
        if len(comp) < 3 or not all(out_deg[v] == 1 and in_deg[v] == 1 for v in comp):
            continue
        comp_edges = [(u, v) for u, v in dir_edges if u in comp and v in comp]
        loop = _measure_loop(comp, comp_edges, sign, kind, vpos, comp_pts, piece_tris)
        if loop is not None:
            loops.append(loop)
    return loops


def _measure_loop(
    comp: set[int],
    comp_edges: list[tuple[int, int]],
    sign: float,
    kind: str,
    vpos: dict[int, np.ndarray],
    comp_pts: np.ndarray,
    piece_tris: np.ndarray,
) -> _RimLoop | None:
    pts = np.array([vpos[v] for v in comp])
    # Exact when a coordinate is constant across the loop, vertex-order-independent otherwise.
    p0 = np.where((pts == pts[0]).all(axis=0), pts[0], pts.mean(axis=0))
    du = np.array([vpos[u] for u, _ in comp_edges], dtype=np.float64) - p0
    dv = np.array([vpos[v] for _, v in comp_edges], dtype=np.float64) - p0
    cr = np.cross(du, dv)
    vec_a = (0.5 * cr).sum(axis=0) * sign
    amag = float(np.linalg.norm(vec_a))
    if amag < 1e-6:
        return None
    normal = vec_a / amag
    tri_a = 0.5 * (cr @ normal) * sign
    den = float(tri_a.sum())
    num = (tri_a[:, None] * ((du + dv) / 3.0)).sum(axis=0)
    centre = p0 + num / den if abs(den) > 1e-8 else pts.mean(axis=0)
    _, sv, vh = np.linalg.svd(pts - centre)
    planarity = float(sv[2] / max(sv[0], 1e-9))
    pu = (pts - centre) @ vh[0]
    pv = (pts - centre) @ vh[1]
    span = (float(pu.max() - pu.min()), float(pv.max() - pv.min()))
    depth = float(((centre - comp_pts) @ normal).max())
    blocked = _ray_hits_mesh(centre, normal, piece_tris)
    return _RimLoop(
        kind, frozenset(comp), pts, centre, normal, amag, planarity, span, depth, blocked, tuple(comp_edges)
    )


def _rim_loops(tris: np.ndarray, vid: np.ndarray, piece: np.ndarray) -> list[_RimLoop]:
    """Candidate rim loops of one connected exhaust piece: boundary loops of its concave inner
    cavities (sign +1) plus open boundary loops of the piece itself (sign -1)."""
    t = tris[piece]
    pvid = vid[piece]
    cross = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area = np.linalg.norm(cross, axis=1)
    normals = cross / np.maximum(area, 1e-12)[:, None]
    # Keep the original means for Stokes normals and marker centres. Only
    # lip reach compares welded coordinates for exact ties (#529).
    vpos = _piece_vpos(t, pvid, preserve_constants=False)
    non_convex, concave, convex, open_edges = _classify_edges(pvid, normals, area, vpos)

    found: list[_RimLoop] = []
    visited = np.zeros(len(piece), dtype=bool)
    for i in range(len(piece)):
        if visited[i] or concave[i] == 0:
            continue
        comp: list[int] = []
        stack = [i]
        visited[i] = True
        while stack:
            x = stack.pop()
            comp.append(x)
            for y in non_convex[x]:
                if not visited[y]:
                    visited[y] = True
                    stack.append(y)
        comp_arr = np.array(comp, dtype=int)
        if concave[comp_arr].sum() <= convex[comp_arr].sum():
            continue
        ec: Counter[tuple[int, int]] = Counter()
        dir_map: dict[tuple[int, int], tuple[int, int]] = {}
        for li in comp_arr:
            ia, ib, ic = int(pvid[li, 0]), int(pvid[li, 1]), int(pvid[li, 2])
            for u, v in ((ia, ib), (ib, ic), (ic, ia)):
                if u != v:
                    key = (u, v) if u < v else (v, u)
                    ec[key] += 1
                    dir_map[key] = (u, v)
        bnd = [dir_map[k] for k, cnt in ec.items() if cnt == 1]
        found.extend(_build_loops(bnd, 1.0, "cavity", vpos, t[comp_arr].reshape(-1, 3), t))

    found.extend(_build_loops(open_edges, -1.0, "open", vpos, t.reshape(-1, 3), t))
    return found


def _is_mouth(lp: _RimLoop, d: np.ndarray) -> bool:
    """Physical tests common to direct detection and box refinement."""
    dot_flow = float(lp.normal @ d)
    if dot_flow < RIM_DOT_FLOOR:
        return False
    if max(dot_flow, -float(lp.normal[1])) < RIM_OUTWARD:
        return False
    return _physical_mouth(lp)


def _pipe_depth(lp: _RimLoop) -> bool:
    return lp.depth >= max(MIN_THICK, RIM_DEPTH_RATIO * max(lp.span))


def _physical_mouth(lp: _RimLoop) -> bool:
    return (
        not lp.blocked
        and lp.normal[2] <= RIM_FORWARD
        and min(lp.span) >= MIN_THICK
        and MIN_SIZE <= max(lp.span) <= MAX_SIZE
        and _pipe_depth(lp)
    )


def _downturned_mouth(loops: list[_RimLoop], d: np.ndarray) -> _RimLoop | None:
    """A single downward-facing bore eligible for the lip reach test.

    A rear or side projection can measure the bend instead of the aperture when the
    closest cardinal direction to the rim normal is down.
    """
    mouths = [lp for lp in loops if _is_mouth(lp, d)]
    if len(mouths) != 1:
        return None
    rim = mouths[0]
    if rim.kind != "cavity" or rim.planarity > RIM_PLANARITY:
        return None
    x, y, z = rim.normal
    if -y <= max(abs(x), abs(z)):
        return None
    return rim


def _lip_reaches_end(rim: _RimLoop, d: np.ndarray, t: np.ndarray, pvid: np.ndarray) -> bool:
    """Can the outermost lip reach every piece extreme without turning back?

    Follow welded edges along nominal flow, including level edges. This admits
    multi-edge bevels and rejects bends requiring a reversal. An uninterrupted
    monotone extension is indistinguishable from a bevel by this test (#529).
    """
    projection = {v: float(p @ d) for v, p in _piece_vpos(t, pvid).items()}
    lip = max(projection[v] for v in rim.vids)
    reached = {v for v in rim.vids if projection[v] == lip}
    end = max(projection.values())
    targets = {v for v, value in projection.items() if value == end}
    if targets <= reached:
        return True

    outward: dict[int, list[int]] = defaultdict(list)
    for a, b, c in pvid.tolist():
        for u, v in ((a, b), (b, c), (c, a)):
            if projection[u] <= projection[v]:
                outward[u].append(v)
            if projection[v] <= projection[u]:
                outward[v].append(u)
    stack = list(reached)
    while stack:
        for v in outward[stack.pop()]:
            if v not in reached:
                reached.add(v)
                stack.append(v)
    return targets <= reached


def _loop_fits_opening(lp: _RimLoop, part_vids: set[int], d: np.ndarray, end: float) -> bool:
    """Keep non-planar siblings visible to the multi-barrel guard."""
    if not (lp.vids & part_vids) or not _is_mouth(lp, d):
        return False
    outer_behind = end - float((lp.pts @ d).max())
    centre_behind = end - float(lp.centre @ d)
    return outer_behind <= DEPTH and centre_behind <= BOX_DEPTH


def _choose_rims(fitting: list[_RimLoop], d: np.ndarray, end: float) -> list[_RimLoop]:
    """Prefer cavities and keep the box for ambiguous Siamese housings."""
    cavs = [lp for lp in fitting if lp.kind == "cavity"]
    pool = cavs if cavs else fitting
    planar = [lp for lp in pool if lp.planarity <= RIM_PLANARITY]
    if not planar:
        return []
    max_area = max(lp.area for lp in planar)
    major = [lp for lp in planar if lp.area >= RIM_TWIN_SHARE * max_area]
    primary = min(major, key=lambda lp: end - float(lp.centre @ d))
    # If a multi-barrel housing (e.g. Siamese twin tips) has a comparable-area sibling barrel whose
    # rim loop failed planarity, keep the full opening box instead of collapsing onto one barrel.
    if any(
        lp.planarity > RIM_PLANARITY
        and lp.area >= RIM_TWIN_SHARE * max_area
        and float(lp.normal @ primary.normal) >= RIM_BROKEN_SIBLING_COS
        for lp in pool
    ):
        return []
    return [lp for lp in major if float(lp.normal @ primary.normal) >= RIM_SIBLING_COS]


def _hull(points):
    from dsfforza.convert.damage.tree import _convex_hull_2d

    return _convex_hull_2d(points)


def _contains(hull: np.ndarray, point: np.ndarray) -> bool:
    """Inside every directed edge of a counterclockwise convex hull."""
    x, y = (hull - point).T
    return bool((x * np.roll(y, -1) >= y * np.roll(x, -1)).all())


def _overlap(a: np.ndarray, b: np.ndarray) -> bool:
    """Convex polygons overlap iff no edge normal separates their interiors."""
    if not ((a.min(0) < b.max(0)).all() and (b.min(0) < a.max(0)).all()):
        return False
    edges = np.concatenate([np.roll(p, 1, axis=0) - p for p in (a, b)])
    axes = np.stack((-edges[:, 1], edges[:, 0]))
    u, v = a @ axes, b @ axes
    return bool((u.min(0) < v.max(0)).all() and (v.min(0) < u.max(0)).all())


def _barrels(chosen: list[_RimLoop]) -> list[list[_RimLoop]]:
    """Connected components of rim hulls in the mean mouth plane (#1257)."""
    if len(chosen) < 2:
        return [chosen] if chosen else []
    n = sum(lp.area * lp.normal for lp in chosen)
    u = np.cross(n, np.eye(3)[np.argmin(abs(n))])
    plane = np.column_stack((u, np.cross(n, u)))
    hulls = [_hull(lp.pts @ plane) for lp in chosen]
    groups: list[list[int]] = []
    for i, hull in enumerate(hulls):
        joined = [g for g in groups if any(_overlap(hull, hulls[j]) for j in g)]
        groups = [g for g in groups if g not in joined]
        groups.append([j for g in joined for j in g] + [i])
    return [[chosen[i] for i in group] for group in groups]


def _strip_boundary(rim: _RimLoop, faces: np.ndarray) -> list[tuple[int, int]]:
    """Opposite edges of an oriented one-row annulus (#1257, F9)."""
    n = len(rim.vids)
    other = set(faces.ravel().tolist()) - rim.vids
    if len(faces) != 2 * n or len(other) != n:
        return []
    # Each internal edge occurs exactly once each way. Each triangle
    # joins the rings, with its third edge on one of the two boundaries.
    edges = set()
    for a, b, c in faces.tolist():
        if len({a, b, c} & rim.vids) not in (1, 2):
            return []
        for u, v in ((a, b), (b, c), (c, a)):
            if u == v or (u, v) in edges:
                return []
            edges.add((u, v))
    boundary = {(u, v) for u, v in edges if (v, u) not in edges}
    opposite = boundary.difference(rim.edges)
    if (
        len(boundary) != 2 * n
        or len(opposite) != n
        or {u for u, _ in opposite} != other
        or {v for _, v in opposite} != other
    ):
        return []
    return sorted(opposite)


def _strip_mouths(tris, vid, piece, loops):
    """Convex folds can split a continuous bore wall in the concavity flood."""
    t = tris[piece]
    vpos = _piece_vpos(t, vid[piece], preserve_constants=False)
    for rim in loops:
        if rim.kind != "open" or rim.planarity > RIM_PLANARITY:
            continue
        strip = _incident(piece, vid, [rim])
        edges = _strip_boundary(rim, vid[strip])
        if not edges:
            continue
        wall = tris[strip]
        mouths = _build_loops(edges, 1.0, "cavity", vpos, wall.reshape(-1, 3), t)
        if len(mouths) != 1 or len(mouths[0].vids) != len(rim.vids):
            continue
        mouth = mouths[0]
        if mouth.planarity > RIM_PLANARITY or mouth.normal @ rim.normal < RIM_SIBLING_COS:
            continue
        if any(lp.vids == mouth.vids for lp in loops) or _ray_hits_mesh(mouth.centre, mouth.normal, tris):
            continue
        normals = np.cross(wall[:, 1] - wall[:, 0], wall[:, 2] - wall[:, 0])
        radial = wall.mean(1) - mouth.centre
        radial -= (radial @ mouth.normal)[:, None] * mouth.normal
        if ((normals * radial).sum(axis=1) < 0).all():
            yield mouth


def _refine(o: _Opening, piece: np.ndarray, vid: np.ndarray, loops: list[_RimLoop], tris: np.ndarray) -> list[_Opening]:
    if o.chosen or not o.fits():
        return [o]
    vertices = set(vid[o.part].ravel().tolist())
    d = np.asarray(o.direction)
    fitting = [lp for lp in loops if _loop_fits_opening(lp, vertices, d, o.end)]
    if not fitting and any(lp.kind == "cavity" and lp.planarity <= RIM_PLANARITY and _is_mouth(lp, d) for lp in loops):
        fitting = [lp for lp in _strip_mouths(tris, vid, piece, loops) if _loop_fits_opening(lp, vertices, d, o.end)]
    chosen = _choose_rims(fitting, d, o.end)
    groups = _barrels(chosen)
    if len(groups) <= 1:
        return [replace(o, fitting=fitting, chosen=chosen)]
    return [replace(o, fitting=fitting, chosen=g, part=_incident(piece, vid, g)) for g in groups]


def _rim_tip(nominal: tuple[float, float, float], gap: float, chosen: list[_RimLoop]) -> Tip:
    """Area-weighted centre, normal and in-plane size of the chosen rims."""
    d = np.asarray(nominal, dtype=float)
    areas = np.array([lp.area for lp in chosen])
    weights = areas / areas.sum()
    centre = sum(wi * lp.centre for wi, lp in zip(weights, chosen))
    direction = sum(wi * lp.normal for wi, lp in zip(weights, chosen))
    norm = float(np.linalg.norm(direction))
    direction = direction / norm if norm > 1e-9 else d
    pts = np.concatenate([lp.pts for lp in chosen], axis=0)
    across = np.zeros(3)
    across[_across_axes(nominal)[0]] = 1.0
    u_vec = across - float(across @ direction) * direction
    un = float(np.linalg.norm(u_vec))
    if un < 1e-6:
        fallback = np.array([1.0, 0.0, 0.0]) if abs(direction[0]) < 0.9 else np.array([0.0, 0.0, 1.0])
        u_vec = fallback - float(fallback @ direction) * direction
        u_vec /= float(np.linalg.norm(u_vec))
    else:
        u_vec /= un
    v_vec = np.cross(direction, u_vec)
    pu = (pts - centre) @ u_vec
    pv = (pts - centre) @ v_vec
    size = (float(pu.max() - pu.min()), float(pv.max() - pv.min()))
    return Tip(
        tuple(float(c) for c in centre),
        tuple(float(c) for c in direction),
        size,
        gap,
    )


def _tips(tris: np.ndarray, others: np.ndarray, *, named: bool = True) -> list[Tip]:
    """The openings of exhaust mesh `tris` against the rest of the body (`others`,
    triangles or points), in x order."""
    return [tip for tip, _ in _tip_parts(tris, others, named=named)]


def _tip_parts(tris: np.ndarray, others: np.ndarray, *, named: bool = True) -> list[tuple[Tip, np.ndarray]]:
    """Retain the opening band of source triangles through rim refinement and sorting."""
    if not len(tris):
        return []
    vid = _welded(tris)
    t_lo, t_hi, _, _ = _body_profile(others)
    pieces = [
        (p, _outward(tris[p].reshape(-1, 3), t_lo, t_hi), _rim_loops(tris, vid, p))
        for p in _pieces(vid)
        if np.isfinite(tris[p]).all()
    ]
    selected, owners = _select_tips(tris, vid, pieces)
    # A sill pipe can run flush with the side on its way back. Recut
    # mixed sets along -z to recover a pair split across the two axes.
    rear = sum(o.direction == BACK for o in selected)
    if 0 < rear < len(selected):
        recut, rear_owners = _select_tips(tris, vid, [(p, tries[-1:], loops) for p, tries, loops in pieces])
        if recut:
            selected, owners = recut, rear_owners
    if named and selected:
        selected = _named_outlets(selected, owners, pieces, tris, vid, t_lo, t_hi)
    elif named:
        selected = _physical_exits(tris, vid, pieces)
    refined = [(o.tip, o.part) for o in selected]
    return sorted(refined, key=lambda item: item[0].centre[0])


def _bezel(box, owners, tris):
    """A folded surround can have cavity evidence of its own (LP700-4)."""
    if box.chosen or not box.fitting or not box.fits():
        return False
    if any(lp.kind != "cavity" or lp.planarity <= RIM_PLANARITY for lp in box.fitting):
        return False
    piece, _ = owners[box]
    axes = _across_axes(box.direction)
    inner = [
        o
        for o, (p, _) in owners.items()
        if p is not piece
        and o.fitting
        and o.fits()
        and o.end < box.end
        and o.gap <= box.gap + REACH
        and o.overlaps(box)
        and _contains(box.projection, np.asarray(o.tip.centre)[axes])
    ]
    if sum(o.cavity for o in inner) < 2 or any(
        owners[a][0] is owners[b][0] or a.overlaps(b) for a, b in combinations(inner, 2)
    ):
        return False
    return not any(_ray_hits_mesh(np.asarray(o.tip.centre), np.asarray(o.tip.direction), tris[piece]) for o in inner)


def _select_tips(tris: np.ndarray, vid: np.ndarray, pieces):
    owners = {}
    for piece, tries, loops in pieces:
        for k, flow in enumerate(tries):
            found = _openings(tris, vid, piece, flow, loops)
            if k == len(tries) - 1 or any(o.fits() for o in found):
                for o in found:
                    for c in _refine(o, piece, vid, loops, tris):
                        owners[c] = piece, loops
                break
    cands = [o for o in owners if not _bezel(o, owners, tris)]
    return _select_bands(cands), owners


def _select_bands(cands: list[_Opening]) -> list[_Opening]:
    kept, replacements = _outermost(cands)
    if not kept:
        return []
    limit = min(min(o.gap for o in kept) + REACH, MAX_GAP)
    selected = [o for o in kept if o.gap <= limit and o.fits()]
    # Rear flow is -z, so the largest projected end is the rearmost.
    rearmost = max((o.end for o in selected if o.direction == BACK), default=0.0)
    selected = [o for o in selected if o.direction != BACK or o.end >= rearmost - REAR_REACH]
    # Don't lose the exterior box if all its replacements failed stagger (Cayenne).
    for box, bores in replacements.items():
        if box.direction == BACK and box.end < rearmost - REAR_REACH:
            continue
        if box.fits() and box.gap <= limit and bores.isdisjoint(selected):
            selected.append(box)
    return _reject_fittings(selected)


def _outermost(cands: list[_Opening]):
    """A recessed bore can displace a nearby empty shroud, never another mouth."""
    kept = []
    replacements = defaultdict(set)
    for o in sorted(cands, key=lambda o: -o.end):
        hits = [k for k in kept if o.overlaps(k)]
        if any(not o.cavity or k.fitting or o.gap > k.gap + REACH for k in hits):
            continue
        for k in hits:
            replacements[k].add(o)
        kept.append(o)
    return [o for o in kept if o not in replacements], replacements


def _mirrored(o: _Opening, rimmed: _Opening) -> bool:
    # As in _outward, a centre-spanning part has no distinct L/R side.
    if not (o.hi[0] < 0 < rimmed.lo[0] or rimmed.hi[0] < 0 < o.lo[0]):
        return False
    x, y, z = o.tip.centre
    return math.dist((-x, y, z), rimmed.tip.centre) <= max(rimmed.tip.size)


def _reject_fittings(selected: list[_Opening]) -> list[_Opening]:
    rimmed = [o for o in selected if o.chosen]
    if not rimmed:
        return selected
    mirrors = [o for o in selected if o.fitting]
    cavities = [o.tip.direction for o in rimmed if o.cavity]
    kept = []
    for o in selected:
        if not o.fitting and not any(_mirrored(o, r) for r in mirrors):
            continue
        if o.chosen and not o.cavity and cavities and all(np.dot(o.tip.direction, n) < 0 for n in cavities):
            continue
        kept.append(o)
    return kept


def _supported_end(lp, t):
    # A raw corner and its welded mean share a Cartesian cell.
    # Their difference is at most WELD on each axis (#529).
    protrusion = (t @ lp.normal).max() - (lp.pts @ lp.normal).max()
    return protrusion <= WELD * np.abs(lp.normal).sum()


def _inlet_box(selected, owners, tris):
    """Only one run can accept a pipe at its upstream end (2JetZ)."""
    supported = []
    for o in selected:
        piece, loops = owners[o]
        boundaries = [lp for lp in loops if lp.kind == "open"]
        if not boundaries:
            return selected
        large = [lp for lp in boundaries if min(lp.span) >= MIN_THICK and max(lp.span) >= MIN_SIZE]
        if not large:
            continue
        if not any(
            max(lp.span) <= MAX_SIZE
            and lp.planarity <= RIM_PLANARITY
            and not lp.blocked
            and -(lp.normal @ o.direction) > max(abs(lp.normal[_across_axes(o.direction)]))
            and _pipe_depth(lp)
            and _supported_end(lp, tris[piece])
            for lp in large
        ):
            return selected
        supported.append(o)
    return supported if len(supported) == 1 else selected


def _terminal(rim, direction, piece, tris, vid):
    d = np.asarray(direction)
    return (
        (not d[0] or (tris[piece] @ d).min() > 0)
        and _lip_reaches_end(rim, d, tris[piece], vid[piece])
        and not _ray_hits_mesh(rim.centre, rim.normal, tris)
    )


def _recut(rim, direction, piece, tris, vid, t_lo, t_hi):
    # A side mouth may have failed SIDE_GAP and only supplied a rear box.
    # Report the inset of this piece along the new cut, even in that case.
    t = tris[piece]
    rear, side, _, _ = _gaps(t.reshape(-1, 3), t_lo, t_hi)
    gap = rear if direction == BACK else (side or 0.0)
    part = _incident(piece, vid, [rim])
    return _Opening(direction, gap, rim.pts.min(0), rim.pts.max(0), float((t @ direction).max()), part, [rim], [rim])


def _side_cavities(direction, pieces, tris, vid):
    for piece, _, loops in pieces:
        for lp in loops:
            if lp.kind != "cavity" or lp.planarity > RIM_PLANARITY or not _physical_mouth(lp):
                continue
            if lp.normal @ direction > max(abs(lp.normal[1:])) and _terminal(lp, direction, piece, tris, vid):
                yield piece, lp


def _conical_fan(rim, t, pvid):
    """Every directed lip edge must bound a face of the same recessed fan."""
    pairs = np.isin(pvid, list(rim.vids)).sum(1) == 2
    apexes = Counter(v for v in pvid[pairs].ravel() if v not in rim.vids)
    for apex, count in apexes.items():
        if count != len(rim.vids):
            continue
        fan = (pvid == apex).any(1)
        if fan.sum() != count:
            continue
        # Cyclically rotate each face to put its apex last.
        edges = set()
        for face in pvid[fan].tolist():
            i = face.index(apex)
            edges.add((face[i - 2], face[i - 1]))
        if edges != set(rim.edges):
            continue
        faces = t[fan]
        point = _piece_vpos(faces, pvid[fan])[apex]
        normals = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
        if ((rim.pts - point) @ rim.normal > 0).all() and (normals @ rim.normal > 0).all():
            return True
    return False


def _small_bores(o, piece, loops, tris, vid, t_lo, t_hi):
    for lp in loops:
        if lp.kind != "cavity" or lp.planarity > RIM_PLANARITY or lp.blocked or lp.normal[2] > RIM_FORWARD:
            continue
        if max(lp.span) >= MIN_SIZE or min(lp.span) < MIN_THICK or not _pipe_depth(lp):
            continue
        x, y, z = lp.normal
        if abs(x) > max(abs(y), abs(z)):
            direction = (math.copysign(1.0, x), 0.0, 0.0)
        elif -z > max(abs(x), abs(y)):
            direction = BACK
        else:
            continue
        if not _conical_fan(lp, tris[piece], vid[piece]) or not _terminal(lp, direction, piece, tris, vid):
            continue
        if any(_lip_reaches_end(k, np.asarray(direction), tris[piece], vid[piece]) for k in o.fitting):
            continue
        yield _recut(lp, direction, piece, tris, vid, t_lo, t_hi)


def _named_outlets(selected, owners, pieces, tris, vid, t_lo, t_hi):
    direction = selected[0].direction
    if all(not o.fitting and o.direction == direction for o in selected):
        if len(selected) > 1:
            selected = _inlet_box(selected, owners, tris)
        if direction != BACK:
            sides = list(_side_cavities(direction, pieces, tris, vid))
            if len(sides) == 1:
                piece, lp = sides[0]
                return [_recut(lp, direction, piece, tris, vid, t_lo, t_hi)]
    # A recut can change axis. Check the new footprints together, including
    # mouths on other pieces, before accepting any of the replacements.
    counts = Counter(int(owners[o][0][0]) for o in selected)
    out = []
    recovered = set()
    for o in selected:
        piece, loops = owners[o]
        if counts[int(piece[0])] != 1:
            out.append(o)
            continue
        bores = list(_small_bores(o, piece, loops, tris, vid, t_lo, t_hi))
        recovered.update(bores)
        out.extend(bores or [o])
    if recovered and any(
        (a in recovered or b in recovered) and (a.overlaps(b) or _same_bore(a, b)) for a, b in combinations(out, 2)
    ):
        return selected
    return out


def _physical_exits(tris, vid, pieces) -> list[_Opening]:
    """Named mesh only. A top or inset outlet need not face a nominal flow."""
    candidates = []
    owners = {}
    for piece, tries, loops in pieces:
        direction, gap = tries[0]
        for lp in loops:
            if lp.planarity > RIM_PLANARITY or not _physical_mouth(lp):
                continue
            end = float((lp.pts @ lp.normal).max())
            if lp.kind == "open" and not _supported_end(lp, tris[piece]):
                continue
            part = _incident(piece, vid, [lp])
            o = _Opening(direction, gap, lp.pts.min(0), lp.pts.max(0), end, part, [lp], [lp])
            candidates.append(o)
            owners[o] = piece, loops
    if not candidates:
        return []
    # Apply relative reach first. A remote manifold cavity must not suppress
    # the pair of clear open outlets at the end of the run (Pro2 truck).
    nearest = min(o.gap for o in candidates)
    nearby = [o for o in candidates if o.gap <= nearest + REACH]
    cavities = [o for o in nearby if o.cavity]
    if not cavities:
        nearby = _outward_ends(nearby, tris, vid, owners)
    kept = []
    for o in sorted(cavities or nearby, key=lambda o: -o.end):
        if not any(_same_bore(o, k) for k in kept):
            kept.append(o)
    return kept


def _same_bore(a: _Opening, b: _Opening) -> bool:
    if not a.chosen or not b.chosen:
        return a.overlaps(b)
    r, s = a.chosen[0], b.chosen[0]
    return float(r.normal @ s.normal) >= RIM_SIBLING_COS and len(_barrels([r, s])) == 1


def _outward_ends(nearby, tris, vid, owners):
    """An open transverse tube can have its sole boundary at the muffler.

    On the Sagaris the two inlet loops point at one another. Cut the
    pipe-sized run at its exterior end, keeping that end's triangles.
    """
    out = []
    for o in nearby:
        rim = o.chosen[0]
        x, y, z = rim.normal
        inward = abs(x) > max(abs(y), abs(z)) and x * rim.centre[0] < 0
        if not inward or not any(_mirrored(o, other) for other in nearby):
            out.append(o)
            continue
        piece, loops = owners[o]
        pts = tris[piece].reshape(-1, 3)
        side = (float(np.sign(rim.centre[0])), 0.0, 0.0)
        if (pts @ side).min() <= 0 or not _fits(np.ptp(pts, axis=0), side):
            out.append(o)
            continue
        bands = _openings(tris, vid, piece, (side, o.gap), loops)
        out.extend(k for k in bands if k.fits())
    return out


# --- markers ----------------------------------------------------------------------


def quaternion(direction) -> tuple[float, float, float, float]:
    """(x, y, z, w) turning the marker's -z onto `direction` by the shortest arc
    (no roll): Classic 06's side exit (0, -0.71, 0, 0.71) turns -z onto +x."""
    a = BACK
    d = direction
    cross = (a[1] * d[2] - a[2] * d[1], a[2] * d[0] - a[0] * d[2], a[0] * d[1] - a[1] * d[0])
    w = 1.0 + (a[0] * d[0] + a[1] * d[1] + a[2] * d[2])
    if w < 1e-6:  # pointing forward: half a turn about y
        return (0.0, 1.0, 0.0, 0.0)
    norm = math.sqrt(sum(c * c for c in cross) + w * w)
    return (cross[0] / norm, cross[1] / norm, cross[2] / norm, w / norm)


@dataclass
class HostMarker:
    record: int  # record index
    marker: int  # marker table index
    position: tuple[float, float, float]
    quaternion: tuple[float, float, float, float]
    parent: int | None  # record index of the parent


def host_markers(data: bytes) -> list[HostMarker]:
    h = upvh_mod.parse(data)
    par = parents(h)
    table = h.table("markers")
    out = []
    for r in h.records:
        if r.type == MARKER_TYPE and r.role == ROLE and r.marker >= 0:
            out.append(
                HostMarker(
                    r.index,
                    r.marker,
                    struct.unpack_from("<3f", table[r.marker]),
                    struct.unpack_from("<4f", table[r.marker], 16),
                    par[r.index],
                )
            )
    return out


def targets(tips: list[Tip], n: int) -> list[tuple[tuple, tuple]]:
    """n (position, direction) pairs over the tips, in x order: one per tip;
    with more markers than tips the widest openings take a second one at the
    centres of their halves, then the rest double up from the outside in;
    with fewer, the tips merge in neighbouring pairs (closest first)."""
    groups = [[t] for t in tips]
    while len(groups) > n:
        gaps = [math.dist(_mean(groups[i], "centre"), _mean(groups[i + 1], "centre")) for i in range(len(groups) - 1)]
        i = gaps.index(min(gaps))
        groups[i : i + 2] = [groups[i] + groups[i + 1]]
    slots = [[(_mean(g, "centre"), _unit(_mean(g, "direction")))] for g in groups]
    extra = n - len(groups)
    if extra > 0:
        # Twin tips modelled as one wide opening: split those first, widest first.
        wide = sorted(
            (
                i
                for i, g in enumerate(groups)
                if len(g) == 1 and g[0].size[1] > 0.0 and g[0].size[0] >= TWIN_ASPECT * g[0].size[1]
            ),
            key=lambda i: -groups[i][0].size[0],
        )
        for i in wide[:extra]:
            t = groups[i][0]
            q = tuple(c * t.size[0] / 4 for c in t.across)
            slots[i] = [
                (tuple(c - o for c, o in zip(t.centre, q)), t.direction),
                (tuple(c + o for c, o in zip(t.centre, q)), t.direction),
            ]
            extra -= 1
    k = 0
    order = _outside_in(len(slots))
    while extra > 0 and slots:
        i = order[k % len(order)]
        slots[i].append(slots[i][0])
        k += 1
        extra -= 1
    return [s for group in slots for s in group]


def _outside_in(n: int) -> list[int]:
    out, lo, hi = [], 0, n - 1
    while lo <= hi:
        out.append(lo)
        if hi != lo:
            out.append(hi)
        lo, hi = lo + 1, hi - 1
    return out


def _mean(tips, attr) -> tuple[float, float, float]:
    vals = [getattr(t, attr) for t in tips]
    return tuple(sum(v[k] for v in vals) / len(vals) for k in range(3))


def _unit(v) -> tuple[float, float, float]:
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


# --- editing the hierarchy ------------------------------------------------------------


def _header_counts(out: bytearray, records: int, markers: int) -> None:
    struct.pack_into("<I", out, 0x10, records)
    struct.pack_into("<H", out, 0x28, markers)


def insert_marker(data: bytes, after: int) -> bytes:
    """A copy of marker record `after` right after it (same parent), with a new
    marker table entry (a copy of its marker) appended to the marker table."""
    h = upvh_mod.parse(data)
    src = h.records[after]
    if src.type != MARKER_TYPE or src.subtree != 1:
        raise ValueError(f"record {after} is not a leaf marker")
    par = parents(h)
    new_marker = h.counts["markers"]
    rec = bytearray(src.raw)
    struct.pack_into("<h", rec, 0x1A, new_marker)
    records = bytearray(b"".join(r.raw for r in h.records))
    at = (after + 1) * upvh_mod.RECORD_SIZE
    records[at:at] = rec
    # Every ancestor's subtree grows by one.
    p = par[after]
    while p is not None:
        o = p * upvh_mod.RECORD_SIZE + 0x14
        struct.pack_into("<H", records, o, struct.unpack_from("<H", records, o)[0] + 1)
        p = par[p]
    # The copy comes from `after`; the records after it from the one before them.
    records = _retree(h, records, [k if k <= after else k - 1 for k in range(len(h.records) + 1)])
    tables_start = upvh_mod.HEADER_SIZE + len(h.records) * upvh_mod.RECORD_SIZE
    markers_end = h.offsets["markers"] + h.counts["markers"] * 0x20
    marker_entry = h.table("markers")[src.marker]
    out = bytearray(
        data[: upvh_mod.HEADER_SIZE] + records + data[tables_start:markers_end] + marker_entry + data[markers_end:]
    )
    _header_counts(out, len(h.records) + 1, new_marker + 1)
    return bytes(out)


def remove_marker(data: bytes, index: int) -> bytes:
    """Drop leaf marker record `index` and its marker table entry (later marker
    indices move down by one)."""
    h = upvh_mod.parse(data)
    src = h.records[index]
    if src.type != MARKER_TYPE or src.subtree != 1:
        raise ValueError(f"record {index} is not a leaf marker")
    par = parents(h)
    records = bytearray(b"".join(r.raw for r in h.records))
    p = par[index]
    while p is not None:
        o = p * upvh_mod.RECORD_SIZE + 0x14
        struct.pack_into("<H", records, o, struct.unpack_from("<H", records, o)[0] - 1)
        p = par[p]
    del records[index * upvh_mod.RECORD_SIZE : (index + 1) * upvh_mod.RECORD_SIZE]
    records = _retree(h, records, [k if k < index else k + 1 for k in range(len(h.records) - 1)])
    for i in range(len(h.records) - 1):
        o = i * upvh_mod.RECORD_SIZE + 0x1A
        m = struct.unpack_from("<h", records, o)[0]
        if m > src.marker:
            struct.pack_into("<h", records, o, m - 1)
    tables_start = upvh_mod.HEADER_SIZE + len(h.records) * upvh_mod.RECORD_SIZE
    entry = h.offsets["markers"] + src.marker * 0x20
    out = bytearray(data[: upvh_mod.HEADER_SIZE] + records + data[tables_start:entry] + data[entry + 0x20 :])
    _header_counts(out, len(h.records) - 1, h.counts["markers"] - 1)
    return bytes(out)


def set_count(data: bytes, n: int) -> bytes:
    """Make the host's exhaust markers n: copy the outermost ones (alternating
    sides) or drop from the inside out. A host without any keeps none."""
    while True:
        ms = host_markers(data)
        if not ms or len(ms) == n:
            return data
        by_x = sorted(ms, key=lambda m: m.position[0])
        if len(ms) < n:
            # Copy the marker on the side with fewer markers (left on a tie).
            left = sum(m.position[0] < 0 for m in ms)
            right = len(ms) - left
            src = by_x[0] if left <= right else by_x[-1]
            data = insert_marker(data, src.record)
        else:
            # Drop the innermost marker of the side with more.
            left = [m for m in by_x if m.position[0] < 0]
            right = [m for m in by_x if m.position[0] >= 0]
            side = left if len(left) >= len(right) else right
            drop = min(side, key=lambda m: abs(m.position[0]))
            data = remove_marker(data, drop.record)


def patch_upvh(
    data: bytes, tips: list[Tip], boxes=None, *, body=None, place=None, damage=None, lods=()
) -> tuple[bytes, dict]:
    """Move the exhaust markers onto the tips (adding or dropping marker
    records to match their number, up to MAX_MARKERS). Without tips, map the
    host's markers from the host body's box to the Forza body's (`boxes`, two
    damage.Box), if given."""
    before = host_markers(data)
    report: dict = {"host": [[round(c, 4) for c in m.position] for m in before]}
    if not before:
        if tips and body and place is not None and damage is not None and lods:
            from dsfforza.convert import exhaust_mounts

            return exhaust_mounts.add(data, tips, body, place, damage, sorted(set(lods)))
        report["kept"] = "host has no exhaust marker"
        return data, report
    if not tips:
        if boxes is None:
            report["kept"] = "no Forza tip"
            return data, report
        out = bytearray(data)
        h = upvh_mod.parse(data)
        moved = []
        for m in before:
            p = boxes[0].to(boxes[1], m.position)
            struct.pack_into("<3f", out, h.offsets["markers"] + m.marker * 0x20, *p)
            moved.append([round(c, 4) for c in p])
        report["fallback"] = moved
        return bytes(out), report
    # One marker per tip; a twin opening modelled as one piece takes two if the
    # host has the markers.
    n = max(min(MAX_MARKERS, len(tips)), min(len(before), MAX_MARKERS, len(tips) + _twins(tips)))
    data = set_count(data, n)
    ms = sorted(host_markers(data), key=lambda m: m.position[0])
    goals = targets(tips, len(ms))
    out = bytearray(data)
    h = upvh_mod.parse(data)
    for m, (pos, direction) in zip(ms, goals):
        at = h.offsets["markers"] + m.marker * 0x20
        w = struct.unpack_from("<f", out, at + 12)[0]
        struct.pack_into("<4f", out, at, *pos, w)
        struct.pack_into("<4f", out, at + 16, *quaternion(direction))
    report["tips"] = [t.report() for t in tips]
    report["markers"] = [[round(c, 4) for c in pos] for pos, _ in goals]
    if len(ms) != len(before):
        report["count"] = [len(before), len(ms)]
    return bytes(out), report


def _twins(tips: list[Tip]) -> int:
    return sum(t.size[1] > 0.0 and t.size[0] >= TWIN_ASPECT * t.size[1] for t in tips)


def describe(report: dict) -> str:
    """One log line for a patch_upvh report."""
    if "kept" in report:
        return f"exhaust: host's {len(report['host'])} markers kept ({report['kept']})"
    if "fallback" in report:
        return f"exhaust: no Forza tip; host's {len(report['host'])} markers moved with the body box"
    count = report.get("count", [len(report["host"])] * 2)
    return f"exhaust: {len(report['tips'])} Forza tips, markers {count[0]} -> {count[1]} at " + ", ".join(
        f"({p[0]:+.2f}, {p[1]:+.2f}, {p[2]:+.2f})" for p in report["markers"]
    )


# --- survey and CLI -------------------------------------------------------------------


def _nearest(points, others) -> list[float]:
    return [min(math.dist(p, q) for q in others) for p in points] if others else []


def survey(work: Path, cache: Path, archive: Path, log=print) -> dict:
    """Every car of a port_batch work folder: the host's exhaust markers, the
    Forza tips and the distance from each marker to the nearest tip, before
    (the host's markers as shipped) and after (patch_upvh)."""
    from dsfforza.convert import forza2dsf
    from dsfforza.formats.chnk import read_chunk
    from dsfforza.formats.vehicle_mesh import child, payload

    cars = {}
    with archive.open("rb") as stream:
        root = read_chunk(stream, 0)
        hosts: dict[int, bytes] = {}
        for rep in sorted(work.glob("*.json")):
            if rep.name.endswith((".job.json", ".fp.json")):
                continue
            r = json.loads(rep.read_text())
            if not r.get("ok") or r.get("host") is None:
                continue
            media, game = r["media"], r["game"].lower()
            place_rep = r["entry"]["placement"]
            place = forza2dsf.Placement(dy=place_rep["dy"], dz=place_rep["dz"])
            try:
                car = forza2dsf.load_car(cache / game / media, media)
            except (FileNotFoundError, ValueError) as error:
                log(f"{media}: {error}")
                continue
            if r["host"] not in hosts:
                full = upvh_mod.entries_for(stream, root.entries, r["host"], None)[0]
                hosts[r["host"]] = payload(stream, child(child(full, "NONR"), "UPVH"))
            data = hosts[r["host"]]
            tips = find_tips(car.body, place)
            before = [m.position for m in host_markers(data)]
            new, rep_ = patch_upvh(data, tips)
            after = [m.position for m in host_markers(new)]
            centres = [t.centre for t in tips]
            cars[media] = {
                "host": r["host"],
                "sections": [s.name for s in exhaust_sections(car.body)],
                "tips": [t.report() for t in tips],
                "markers_before": len(before),
                "markers_after": len(after),
                "before": [round(d, 4) for d in _nearest(before, centres)],
                "after": [round(d, 4) for d in _nearest(after, centres)],
                "tips_uncovered_before": [round(d, 4) for d in _nearest(centres, before)],
                "kept": rep_.get("kept"),
            }
    return cars


def summarise(cars: dict) -> dict:
    def stats(vals):
        if not vals:
            return {}
        v = sorted(vals)
        return {
            "n": len(v),
            "median": round(v[len(v) // 2], 3),
            "p90": round(v[int(len(v) * 0.9)], 3),
            "max": round(v[-1], 3),
            "over_10cm": sum(x > 0.10 for x in v),
        }

    with_tips = {k: c for k, c in cars.items() if c["tips"]}
    tip_counts: dict[int, int] = {}
    for c in cars.values():
        tip_counts[len(c["tips"])] = tip_counts.get(len(c["tips"]), 0) + 1
    count_changes: dict[str, int] = {}
    for c in with_tips.values():
        if c["markers_before"] != c["markers_after"]:
            key = f"{c['markers_before']}->{c['markers_after']}"
            count_changes[key] = count_changes.get(key, 0) + 1
    worst = max(with_tips.items(), key=lambda kv: max(kv[1]["before"] or [0]), default=None)
    return {
        "cars": len(cars),
        "no_tip": sorted(k for k, c in cars.items() if not c["tips"]),
        "no_host_marker": sorted(k for k, c in cars.items() if not c["markers_before"]),
        "tips_per_car": dict(sorted(tip_counts.items())),
        # Per car, the worst marker: how far it is from the nearest tip.
        "before": stats([max(c["before"]) for c in with_tips.values() if c["before"]]),
        "after": stats([max(c["after"]) for c in with_tips.values() if c["after"]]),
        "count_changes": count_changes,
        "worst_before": worst[0] if worst else None,
    }


def main(argv: list[str] | None = None) -> None:
    from dsfforza import REPO

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tips", help="the Forza tailpipe openings of a cached car")
    t.add_argument("folder", type=Path)
    t.add_argument("--dy", type=float, default=0.0)
    t.add_argument("--dz", type=float, default=0.0)
    h = sub.add_parser("host", help="a vanilla vehicle's exhaust markers")
    h.add_argument("archive", type=Path)
    h.add_argument("--id", type=int, required=True)
    s = sub.add_parser("survey", help="markers vs Forza tips over a port_batch work folder")
    s.add_argument("work", type=Path)
    s.add_argument("--cache", type=Path, default=REPO / "out/cache")
    s.add_argument("--archive", type=Path, default=REPO / "out/vanilla/Install/dngvehicles.sp")
    s.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "tips":
        from dsfforza.convert import forza2dsf

        car = forza2dsf.load_car(args.folder, args.folder.name)
        for tip in find_tips(car.body, forza2dsf.Placement(args.dy, args.dz)):
            print(json.dumps(tip.report()))
    elif args.cmd == "host":
        from dsfforza.formats.chnk import read_chunk
        from dsfforza.formats.vehicle_mesh import child, payload

        with args.archive.open("rb") as stream:
            full = upvh_mod.entries_for(stream, read_chunk(stream, 0).entries, args.id, None)[0]
            data = payload(stream, child(child(full, "NONR"), "UPVH"))
        h_ = upvh_mod.parse(data)
        for m in host_markers(data):
            parent = h_.records[m.parent] if m.parent is not None else None
            print(
                f"record {m.record} marker {m.marker} parent {m.parent} (role {parent.role if parent else '-'}): "
                f"position {tuple(round(c, 3) for c in m.position)} quaternion {tuple(round(c, 3) for c in m.quaternion)}"
            )
    else:
        cars = survey(args.work, args.cache, args.archive)
        summary = summarise(cars)
        print(json.dumps(summary, indent=1))
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps({"summary": summary, "cars": cars}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
