"""Body and exposed geometry bounds and host-free damage fields."""

from __future__ import annotations

import numpy as np

from dsfforza.convert.damage.core import BODY, Box, Grid
from dsfforza.convert.damage.exposed import BAY_DEPTH, BOOT_DEPTH, exposed_zones
from dsfforza.convert.damage.host import HostField, Panel
from dsfforza.convert.damage.parts import SWINGS
from dsfforza.convert.damage.tree import trimmed_box
from dsfforza.formats import upvh as upvh_mod


def _exposed_boxes_from_secs(sec_boxes: list[tuple[str, Box]], engine: str | None) -> dict[str, Box]:
    exposed_boxes: dict[str, Box] = {}
    for name in ("hood", "trunk"):
        box = Box.of([p for n, b in sec_boxes if n.startswith(name) for p in (b.lo, b.hi)])
        if box is not None:
            exposed_boxes[name] = box
    for kind, is_panel, axis, sign, _, reach in exposed_zones(engine):
        box = Box.of([p for n, b in sec_boxes if is_panel(n) for p in (b.lo, b.hi)])
        if box is None:
            continue
        lo, hi = list(box.lo), list(box.hi)
        if kind in ("bay", "boot"):
            lo[1] -= BAY_DEPTH if kind == "bay" else BOOT_DEPTH
        elif sign > 0:
            hi[axis] = lo[axis] + reach
        else:
            lo[axis] = hi[axis] - reach
        exposed_boxes[kind] = Box(tuple(lo), tuple(hi))
    return exposed_boxes


def _body_boxes(body, place, engine: str | None) -> tuple[Box | None, Box | None, dict[str, Box]]:
    """(forza_box, forza_hull_box, exposed_boxes) computed in a single pass over lods[0]."""
    from dsfforza.formats.carbin import pool_arrays

    lod0 = min(sub.lod for s in body for sub in s.subsections if sub.lod > 0)
    has_fast = hasattr(place, "dy") and hasattr(place, "dz")
    dy = place.dy if has_fast else 0.0
    dz = place.dz if has_fast else 0.0
    sec_boxes: list[tuple[str, Box]] = []
    all_pts_chunks: list[np.ndarray] = []
    for s in body:
        used_by_pool: dict[int, tuple[object, list[np.ndarray]]] = {}
        for sub in s.subsections:
            if sub.lod != lod0:
                continue
            t_arr = sub.tri_array()
            if len(t_arr):
                pool = s.vertices_for(sub)
                used_by_pool.setdefault(id(pool), (pool, []))[1].append(t_arr.ravel())
        if not used_by_pool:
            continue
        sec_chunks = []
        for pool, idx_list in used_by_pool.values():
            u_idx = np.unique(idx_list[0] if len(idx_list) == 1 else np.concatenate(idx_list))
            p_pos = pool_arrays(pool)[0][u_idx]
            placed = (
                np.column_stack((-p_pos[:, 0], p_pos[:, 1] + dy, -p_pos[:, 2] + dz))
                if has_fast
                else np.array([place.point(p) for p in p_pos.tolist()], dtype=np.float64)
            )
            sec_chunks.append(placed)
        sec_arr = sec_chunks[0] if len(sec_chunks) == 1 else np.concatenate(sec_chunks, axis=0)
        if len(sec_arr):
            lo_s, hi_s = sec_arr.min(axis=0), sec_arr.max(axis=0)
            sec_boxes.append(
                (
                    s.name.lower(),
                    Box(
                        (float(lo_s[0]), float(lo_s[1]), float(lo_s[2])),
                        (float(hi_s[0]), float(hi_s[1]), float(hi_s[2])),
                    ),
                )
            )
            all_pts_chunks.append(sec_arr)
    forza_box = Box.of([p for _, b in sec_boxes for p in (b.lo, b.hi)])
    if all_pts_chunks:
        all_pts = all_pts_chunks[0] if len(all_pts_chunks) == 1 else np.concatenate(all_pts_chunks, axis=0)
        forza_hull_box = trimmed_box(np.unique(all_pts + 0.0, axis=0))
    else:
        forza_hull_box = None
    return forza_box, forza_hull_box, _exposed_boxes_from_secs(sec_boxes, engine)


def _box_corners(box: Box) -> list[tuple[float, float, float]]:
    lo, hi = box.lo, box.hi
    return [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]


def _box_surface_tris(box: Box) -> np.ndarray:
    """12 outward-facing surface triangles (12, 3, 3) of an axis-aligned Box."""
    x0, y0, z0 = box.lo
    x1, y1, z1 = box.hi
    return np.array(
        [
            ((x1, y0, z0), (x1, y1, z0), (x1, y1, z1)),
            ((x1, y0, z0), (x1, y1, z1), (x1, y0, z1)),
            ((x0, y0, z1), (x0, y1, z1), (x0, y1, z0)),
            ((x0, y0, z1), (x0, y1, z0), (x0, y0, z0)),
            ((x0, y1, z0), (x0, y1, z1), (x1, y1, z1)),
            ((x0, y1, z0), (x1, y1, z1), (x1, y1, z0)),
            ((x0, y0, z1), (x0, y0, z0), (x1, y0, z0)),
            ((x0, y0, z1), (x1, y0, z0), (x1, y0, z1)),
            ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1)),
            ((x0, y0, z1), (x1, y1, z1), (x0, y1, z1)),
            ((x1, y0, z0), (x0, y0, z0), (x0, y1, z0)),
            ((x1, y0, z0), (x0, y1, z0), (x1, y1, z0)),
        ],
        dtype=np.float64,
    )


class _ArrayTris:
    """Array-backed HostField.tris sequence avoiding per-triangle Python tuple allocation."""

    __slots__ = ("_corners", "_normals", "_paint", "_pairs")

    def __init__(
        self,
        corners: np.ndarray,
        normals: np.ndarray,
        pairs: list[tuple[int, int]],
        paint: np.ndarray,
    ):
        self._corners = corners
        self._normals = normals
        self._pairs = pairs
        self._paint = paint

    def __len__(self) -> int:
        return len(self._corners)

    def __bool__(self) -> bool:
        return len(self._corners) > 0

    def _item(self, idx: int) -> tuple:
        c = self._corners[idx]
        nm = self._normals[idx]
        return (
            (
                (float(c[0, 0]), float(c[0, 1]), float(c[0, 2])),
                (float(c[1, 0]), float(c[1, 1]), float(c[1, 2])),
                (float(c[2, 0]), float(c[2, 1]), float(c[2, 2])),
            ),
            self._pairs[idx],
            (float(nm[0]), float(nm[1]), float(nm[2])),
            bool(self._paint[idx]),
        )

    def __getitem__(self, idx):
        if isinstance(idx, slice):
            return [self._item(i) for i in range(*idx.indices(len(self._corners)))]
        n = len(self._corners)
        if idx < 0:
            idx += n
        if idx < 0 or idx >= n:
            raise IndexError(idx)
        return self._item(idx)

    def __iter__(self):
        for i in range(len(self._corners)):
            yield self._item(i)


def _attach_tri_caches(
    f: HostField,
    corners: np.ndarray,
    normals: np.ndarray,
    pairs: list[tuple[int, int]],
    paint: np.ndarray,
    *,
    tri_arrays=None,
    lo_hi: tuple[np.ndarray, np.ndarray] | None = None,
) -> None:
    """Populate HostField._tri_arrays and _tri_meta directly from float64 arrays."""
    n = len(corners)
    if tri_arrays is not None:
        f._tri_arrays = tri_arrays
        c9 = tri_arrays[1]
    else:
        c9 = tuple(np.ascontiguousarray(corners[:, i // 3, i % 3]) for i in range(9))
        edges = (c9[3] - c9[0], c9[4] - c9[1], c9[5] - c9[2], c9[6] - c9[0], c9[7] - c9[1], c9[8] - c9[2])
        f._tri_arrays = (
            n,
            c9,
            tuple(np.ascontiguousarray(normals[:, i]) for i in range(3)),
            edges,
        )
    cell = 0.08
    if lo_hi is not None:
        lo, hi = lo_hi
    elif n:
        ax, ay, az, bx, by, bz, cx, cy, cz = c9
        lo = np.stack(
            (
                np.floor(np.minimum(np.minimum(ax, bx), cx) / cell),
                np.floor(np.minimum(np.minimum(ay, by), cy) / cell),
                np.floor(np.minimum(np.minimum(az, bz), cz) / cell),
            ),
            axis=1,
        ).astype(np.int64)
        hi = np.stack(
            (
                np.floor(np.maximum(np.maximum(ax, bx), cx) / cell),
                np.floor(np.maximum(np.maximum(ay, by), cy) / cell),
                np.floor(np.maximum(np.maximum(az, bz), cz) / cell),
            ),
            axis=1,
        ).astype(np.int64)
    else:
        lo = np.empty((0, 3), dtype=np.int64)
        hi = np.empty((0, 3), dtype=np.int64)
    f._tri_meta = (n, cell, lo, hi, pairs, paint)


def _split_front_structure_tris(layout) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Split non-detachable chassis triangles (`layout.panel_tris[38]`) into front-structure
    (`role 37`: ahead of `_front_crumple_zone` and below bonnet height `y_fmax`, matching
    vanilla's 100% below-bonnet / 89.4% front-zone `role 37` geometry) and rear/cabin
    chassis (`role 38`), preserving per-triangle paint flags."""
    from dsfforza.convert.damage import mesh_fields

    raw_38 = layout.panel_tris.get(38)
    if raw_38 is None or not len(raw_38):
        return None
    pboxes = dict(layout.panels)
    if layout.windscreen is not None:
        pboxes[mesh_fields.GLASS_ROLE] = layout.windscreen[0]
    lo = np.asarray(layout.body_box.lo, dtype=np.float64)
    hi = np.asarray(layout.body_box.hi, dtype=np.float64)
    empty_pos = np.empty((0, 3), dtype=np.float64)
    empty_rol = np.empty(0, dtype=np.int32)
    z_fmin, y_fmax, front_depth, _ = mesh_fields._front_crumple_zone(empty_pos, empty_rol, lo, hi, pboxes)
    if front_depth <= 1e-3:
        return None
    cent = raw_38.mean(axis=1)
    is_37 = (cent[:, 2] >= z_fmin) & (cent[:, 1] <= y_fmax)
    if not is_37.any() or is_37.all():
        return None
    paint_map = getattr(layout, "panel_tris_paint", None)
    raw_paint = paint_map.get(38) if paint_map is not None else None
    if raw_paint is not None and len(raw_paint) == len(raw_38):
        paint_38 = np.asarray(raw_paint, dtype=bool)
    else:
        paint_38 = np.ones(len(raw_38), dtype=bool)
    return raw_38[is_37], paint_38[is_37], raw_38[~is_37], paint_38[~is_37]


def _panel_norm_tris(
    panel: Panel,
    box: Box,
    layout,
    centre: np.ndarray,
    half_size: np.ndarray,
    *,
    split_37_38: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Normalised triangle corners, unit face normals and per-triangle paint flags for one BODY panel."""
    if panel.role not in BODY:
        return None
    raw_paint = None
    if split_37_38 is not None and panel.role == 37:
        raw_tris, raw_paint = split_37_38[0], split_37_38[1]
    elif split_37_38 is not None and panel.role == 38:
        raw_tris, raw_paint = split_37_38[2], split_37_38[3]
    else:
        raw_tris = None if panel.role == 37 else layout.panel_tris.get(panel.role)
    has_real = raw_tris is not None and len(raw_tris) > 0
    if not has_real and panel.role in SWINGS:
        chassis_tris = layout.panel_tris.get(38)
        if chassis_tris is not None and len(chassis_tris):
            return None
    tri_arr = raw_tris if has_real else _box_surface_tris(box)
    cr = np.cross(tri_arr[:, 1] - tri_arr[:, 0], tri_arr[:, 2] - tri_arr[:, 0])
    clen = np.sqrt((cr * cr).sum(axis=1))
    valid = clen > 1e-12
    if not valid.any():
        return None
    if raw_paint is None and has_real:
        paint_map = getattr(layout, "panel_tris_paint", None)
        if paint_map is not None:
            raw_paint = paint_map.get(panel.role)
    if raw_paint is not None and len(raw_paint) == len(tri_arr):
        paint_ok = np.asarray(raw_paint, dtype=bool)[valid]
    else:
        paint_ok = np.full(int(valid.sum()), panel.role != 37, dtype=bool)
    return (tri_arr[valid] - centre) / half_size, cr[valid] / clen[valid, None], paint_ok


def _build_host_free_field(
    panels: dict[tuple, Panel], layout, upvh_data: bytes, *, norm_box: Box | None = None
) -> HostField:
    """Build a donor-free HostField purely from Forza panel boxes and shut-line triangles
    (zero reads of any donor MODL vertex/index buffer, s12, or UV1)."""
    from dsfforza.convert.damage.hierarchy_gen import _glass_side

    h = upvh_mod.parse(upvh_data)
    ref_box = norm_box if norm_box is not None else layout.body_box
    centre = np.asarray(ref_box.centre, dtype=np.float64)
    half_size = np.maximum(np.asarray(ref_box.size, dtype=np.float64) * 0.5, 1e-3)
    has_r37 = any(p.role == 37 for p in panels.values())
    split_37_38 = _split_front_structure_tris(layout) if has_r37 else None

    points: list[tuple[float, float, float]] = []
    disp: list[tuple[float, float, float]] = []
    pairs_out: list[tuple[int, int]] = []
    by_pair: dict[tuple[int, int], Grid] = {}
    pair_box_cache: dict[tuple[int, int], Box] = {}
    all_norm: list[tuple[float, float, float]] = []
    nt_chunks: list[np.ndarray] = []
    nm_chunks: list[np.ndarray] = []
    tri_pairs: list[tuple[int, int]] = []
    paint_chunks: list[np.ndarray] = []

    for pair, panel in sorted(panels.items()):
        if panel.role == 8:
            side = _glass_side(h, panel.record)
            spec = layout.windscreen if side == "front" else layout.rear_glass
            box = spec[0] if spec is not None else None
        else:
            box = layout.panels.get(panel.role)
        if box is None:
            continue
        pair_box_cache[pair] = box
        corners = _box_corners(box)
        base_idx = len(points)
        norm_c = [tuple(((corners[i][a] - centre[a]) / half_size[a]) for a in range(3)) for i in range(len(corners))]
        points.extend(corners)
        disp.extend([(0.0, 0.0, 0.0)] * len(corners))
        pairs_out.extend([pair] * len(corners))
        all_norm.extend(norm_c)
        by_pair[pair] = Grid(norm_c, list(range(base_idx, base_idx + len(corners))))

        panel_tris = _panel_norm_tris(panel, box, layout, centre, half_size, split_37_38=split_37_38)
        if panel_tris is not None:
            nt, n_ok, paint_ok = panel_tris
            nt_chunks.append(nt)
            nm_chunks.append(n_ok)
            tri_pairs.extend([pair] * len(nt))
            paint_chunks.append(paint_ok)

    if nt_chunks:
        corners_arr = nt_chunks[0] if len(nt_chunks) == 1 else np.concatenate(nt_chunks, axis=0)
        normals_arr = nm_chunks[0] if len(nm_chunks) == 1 else np.concatenate(nm_chunks, axis=0)
        paint_arr = paint_chunks[0] if len(paint_chunks) == 1 else np.concatenate(paint_chunks)
    else:
        corners_arr = np.empty((0, 3, 3), dtype=np.float64)
        normals_arr = np.empty((0, 3), dtype=np.float64)
        paint_arr = np.empty(0, dtype=bool)
    tris = _ArrayTris(corners_arr, normals_arr, tri_pairs, paint_arr)

    f = HostField(
        points=points,
        disp=disp,
        pairs=pairs_out,
        box=ref_box,
        by_pair=by_pair,
        all_grid=Grid(all_norm, list(range(len(all_norm)))) if all_norm else None,
        uv1=None,
        local=set(),
        tris=tris,
    )
    f._pair_box_cache = pair_box_cache
    _attach_tri_caches(f, corners_arr, normals_arr, tri_pairs, paint_arr)
    return f


def _remap_host_free_field(f: HostField, moved: np.ndarray) -> HostField:
    """Remap all panel pair keys in a host-free HostField after UPVH renumbering."""

    def mp(pair: tuple[int, int]) -> tuple[int, int]:
        return (int(moved[0, pair[0]]), int(moved[1, pair[1]]))

    if isinstance(f.tris, _ArrayTris):
        pair_map = {p: mp(p) for p in set(f.tris._pairs)}
        new_pairs = [pair_map[p] for p in f.tris._pairs]
        new_tris = _ArrayTris(f.tris._corners, f.tris._normals, new_pairs, f.tris._paint)
    else:
        new_tris = [(corners, mp(pair), nrm, is_paint) for corners, pair, nrm, is_paint in f.tris]

    out = HostField(
        points=f.points,
        disp=f.disp,
        pairs=[mp(p) for p in f.pairs],
        box=f.box,
        by_pair={mp(k): v for k, v in f.by_pair.items()},
        all_grid=f.all_grid,
        uv1=None,
        local=set(),
        tris=new_tris,
    )
    if isinstance(new_tris, _ArrayTris):
        old_meta = f.__dict__.get("_tri_meta")
        lo_hi = (old_meta[2], old_meta[3]) if old_meta is not None and old_meta[0] == len(new_tris) else None
        old_arrays = f.__dict__.get("_tri_arrays")
        if old_arrays is not None and old_arrays[0] != len(new_tris):
            old_arrays = None
        _attach_tri_caches(
            out,
            new_tris._corners,
            new_tris._normals,
            new_tris._pairs,
            new_tris._paint,
            tri_arrays=old_arrays,
            lo_hi=lo_hi,
        )
    old_cache = f.__dict__.get("_pair_box_cache")
    if old_cache is not None:
        out._pair_box_cache = {mp(k): v for k, v in old_cache.items()}
    return out
