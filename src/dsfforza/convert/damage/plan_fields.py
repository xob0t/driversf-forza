"""Body and exposed geometry bounds and host-free damage fields."""

from __future__ import annotations

import numpy as np

from dsfforza.convert.damage.core import BODY, Box, Grid
from dsfforza.convert.damage.exposed import BAY_DEPTH, BOOT_DEPTH, exposed_zones
from dsfforza.convert.damage.host import HostField, Panel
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


def _build_host_free_field(panels: dict[tuple, Panel], layout, upvh_data: bytes) -> HostField:
    """Build a donor-free HostField purely from Forza panel boxes and shut-line triangles
    (zero reads of any donor MODL vertex/index buffer, s12, or UV1)."""
    from dsfforza.convert.damage.hierarchy_gen import _glass_side

    h = upvh_mod.parse(upvh_data)
    body_box = layout.body_box
    centre = np.asarray(body_box.centre, dtype=np.float64)
    half_size = np.maximum(np.asarray(body_box.size, dtype=np.float64) * 0.5, 1e-3)

    points: list[tuple[float, float, float]] = []
    disp: list[tuple[float, float, float]] = []
    pairs_out: list[tuple[int, int]] = []
    by_pair: dict[tuple[int, int], Grid] = {}
    pair_box_cache: dict[tuple[int, int], Box] = {}
    all_norm: list[tuple[float, float, float]] = []
    tris: list[tuple] = []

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

        if panel.role not in BODY:
            continue
        is_paint = panel.role != 37
        raw_tris = None if panel.role == 37 else layout.panel_tris.get(panel.role)
        tri_arr = raw_tris if (raw_tris is not None and len(raw_tris)) else _box_surface_tris(box)
        e1 = tri_arr[:, 1] - tri_arr[:, 0]
        e2 = tri_arr[:, 2] - tri_arr[:, 0]
        cr = np.cross(e1, e2)
        clen = np.sqrt((cr * cr).sum(axis=1))
        valid = clen > 1e-12
        if not valid.any():
            continue
        t_ok = tri_arr[valid]
        n_ok = cr[valid] / clen[valid, None]
        nt = (t_ok - centre) / half_size
        nt_list = nt.tolist()
        nm_list = n_ok.tolist()
        for tri_c, nm in zip(nt_list, nm_list, strict=True):
            tris.append(
                (
                    (
                        (tri_c[0][0], tri_c[0][1], tri_c[0][2]),
                        (tri_c[1][0], tri_c[1][1], tri_c[1][2]),
                        (tri_c[2][0], tri_c[2][1], tri_c[2][2]),
                    ),
                    pair,
                    (nm[0], nm[1], nm[2]),
                    is_paint,
                )
            )

    f = HostField(
        points=points,
        disp=disp,
        pairs=pairs_out,
        box=body_box,
        by_pair=by_pair,
        all_grid=Grid(all_norm, list(range(len(all_norm)))) if all_norm else None,
        uv1=None,
        local=set(),
        tris=tris,
    )
    f._pair_box_cache = pair_box_cache
    return f


def _remap_host_free_field(f: HostField, moved: np.ndarray) -> HostField:
    """Remap all panel pair keys in a host-free HostField after UPVH renumbering."""

    def mp(pair: tuple[int, int]) -> tuple[int, int]:
        return (int(moved[0, pair[0]]), int(moved[1, pair[1]]))

    out = HostField(
        points=f.points,
        disp=f.disp,
        pairs=[mp(p) for p in f.pairs],
        box=f.box,
        by_pair={mp(k): v for k, v in f.by_pair.items()},
        all_grid=f.all_grid,
        uv1=None,
        local=set(),
        tris=[(corners, mp(pair), nrm, is_paint) for corners, pair, nrm, is_paint in f.tris],
    )
    old_cache = f.__dict__.get("_pair_box_cache")
    if old_cache is not None:
        out._pair_box_cache = {mp(k): v for k, v in old_cache.items()}
    return out
