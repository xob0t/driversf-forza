"""Coplanar display partitioning, redundant-sheet culling, and single-sided quad emission."""

from __future__ import annotations

import numpy as np

from dsfforza.convert.digital_dash.geometry import (
    _bary_3d,
    _clip_axis,
    _insert_tjunctions,
    _oriented_fan,
    _patch_components,
    _point_in_tris_2d,
    _poly_area,
    _poly_bbox,
    _rect_covered,
    _split_by_convex,
)
from dsfforza.convert.digital_dash.model import (
    RPM,
    RT_H,
    RT_W,
    SHEET_SAFE_DEPTH,
    SHEET_SEPARATION_MIN,
    STATIC,
    DigitalPlan,
    DisplayPatch,
    Quad,
)


def _collect_planar_interior_runs(
    comp: dict,
    rows: dict,
    digs: list,
    segs: list,
    front_safe: list[list],
    front_near: list[list],
    cell_px: int,
) -> tuple[dict, list]:
    """On a flat affine-planar component, collect cell_runs strictly inside `comp` that don't
    overlap any digit or segment so they emit once without splitting across internal diagonals."""
    interior: dict[tuple[float, float], set[tuple[float, float]]] = {}
    pieces: list = []
    if not comp["is_planar"] or not rows:
        return interior, pieces
    tris_2d = comp["tris_2d"]
    seg_boxes = [
        (min(p[0] for p in sc), max(p[0] for p in sc), min(p[1] for p in sc), max(p[1] for p in sc))
        for scuts, _, _ in segs
        for sc in scuts
    ]
    for (y0, y1), rlist in rows.items():
        for x0, x1, u, v in rlist:
            rect = (x0, x1, y0, y1)
            if _rect_covered(rect, 0.0, front_safe):
                continue
            if not all(_point_in_tris_2d(cx, cy, tris_2d) for cx, cy in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))):
                continue
            if any(dx0 < x1 and x0 < dx1 and dy0 < y1 and y0 < dy1 for dx0, dx1, dy0, dy1, _, _ in digs):
                continue
            if any(sx0 < x1 and x0 < sx1 and sy0 < y1 and y0 < sy1 for sx0, sx1, sy0, sy1 in seg_boxes):
                continue
            interior.setdefault((y0, y1), set()).add((x0, x1))
            if not _rect_covered(rect, float(cell_px), front_near):
                pieces.append(([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], (None, RPM, (u, v))))
    return interior, pieces


def _slice_row_bands_prepared(
    rem: list[list[tuple[float, float]]],
    prepared_rows: list[tuple[tuple[float, float], list[tuple[float, float, float, float, bool]]]],
) -> tuple[dict[tuple[float, float], list], list]:
    """Slice remaining polygons horizontally at all active prepared row-band y-boundaries."""
    tx0 = min(pt[0] for p in rem for pt in p)
    tx1 = max(pt[0] for p in rem for pt in p)
    ty0 = min(pt[1] for p in rem for pt in p)
    ty1 = max(pt[1] for p in rem for pt in p)
    active = [
        rk
        for rk, rlist in prepared_rows
        if rk[1] > ty0 + 1e-9 and rk[0] < ty1 - 1e-9 and any(r[1] > tx0 + 1e-9 and r[0] < tx1 - 1e-9 for r in rlist)
    ]
    if not active:
        return {}, rem
    ys = sorted({v for rk in active for v in rk})
    bands: dict[tuple[float, float], list] = {}
    cur = [(poly, min(pt[1] for pt in poly), max(pt[1] for pt in poly)) for poly in rem]
    rem_out: list = []
    for yi, ycut in enumerate(ys):
        below, above = [], []
        for poly, py0, py1 in cur:
            if py0 >= ycut - 1e-9:
                above.append((poly, py0, py1))
            elif py1 <= ycut + 1e-9:
                below.append(poly)
            else:
                p_ab, p_bl = _clip_axis(poly, 1, ycut)
                if p_bl:
                    below.append(p_bl)
                if p_ab:
                    above.append((p_ab, ycut, py1))
        if yi == 0:
            rem_out.extend(below)
        else:
            bands[(ys[yi - 1], ycut)] = below
        cur = above
        if not cur:
            break
    rem_out.extend(poly for poly, _, _ in cur)
    return bands, rem_out


def _cut_row_runs_prepared(
    bands: dict,
    prepared_rows_map: dict[tuple[float, float], list[tuple[float, float, float, float, bool]]],
    k: int,
    out_pieces: list,
) -> list:
    """Split horizontal bands vertically at each active prepared cell_run; return remaining static polys."""
    rem_out: list = []
    for band_key, bpolys in bands.items():
        if not bpolys:
            continue
        rlist = prepared_rows_map.get(band_key)
        if not rlist:
            rem_out.extend(bpolys)
            continue
        cur = [(poly, min(pt[0] for pt in poly), max(pt[0] for pt in poly)) for poly in bpolys]
        bx0 = min(item[1] for item in cur)
        bx1 = max(item[2] for item in cur)
        for rx0, rx1, u, v, emit_here in rlist:
            if rx1 <= bx0 + 1e-9 or rx0 >= bx1 - 1e-9:
                continue
            next_b = []
            for poly, px0, px1 in cur:
                if px1 <= rx0 + 1e-9 or px0 >= rx1 - 1e-9:
                    next_b.append((poly, px0, px1))
                    continue
                r_part, l_part = _clip_axis(poly, 0, rx0)
                if l_part:
                    next_b.append((l_part, px0, rx0))
                if r_part:
                    rr_part, in_part = _clip_axis(r_part, 0, rx1)
                    if rr_part:
                        next_b.append((rr_part, rx1, px1))
                    if in_part and emit_here and abs(_poly_area(in_part)) > 1e-7:
                        out_pieces.append((in_part, (k, RPM, (u, v))))
            cur = next_b
            if not cur:
                break
        rem_out.extend(poly for poly, _, _ in cur)
    return rem_out


def _cut_tri_overlays_prepared(
    rem: list[list[tuple[float, float]]],
    tx0: float,
    tx1: float,
    ty0: float,
    ty1: float,
    prepared_digs: list,
    prepared_segs: list,
    k: int,
    pieces: list,
) -> list[list[tuple[float, float]]]:
    """Cut overlapping digit/gear boxes and RPM segments out of one triangle's remaining static polys."""
    for x0, x1, y0, y1, uvbox, slot, box_poly in prepared_digs:
        if x1 <= tx0 + 1e-9 or x0 >= tx1 - 1e-9 or y1 <= ty0 + 1e-9 or y0 >= ty1 - 1e-9:
            continue
        ins, rem = _split_by_convex(rem, box_poly)
        for g in ins:
            pieces.append((g, (k, slot, ((x0, x1, y0, y1), uvbox))))
        if not rem:
            return rem
    for sx0, sx1, sy0, sy1, sc, u, v, emit_near in prepared_segs:
        if sx1 <= tx0 + 1e-9 or sx0 >= tx1 - 1e-9 or sy1 <= ty0 + 1e-9 or sy0 >= ty1 - 1e-9:
            continue
        ins, rem = _split_by_convex(rem, sc)
        if emit_near:
            for g in ins:
                pieces.append((g, (k, RPM, (u, v))))
        if not rem:
            return rem
    return rem


def _prepare_partition_inputs(
    digs: list,
    segs: list,
    rows: dict,
    interior_runs: dict,
    front_safe: list[list],
    front_near: list[list],
    cell_px: int,
):
    prepared_digs = [
        (x0, x1, y0, y1, uvbox, slot, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
        for x0, x1, y0, y1, uvbox, slot in digs
        if not _rect_covered((x0, x1, y0, y1), 0.0, front_safe)
    ]
    prepared_segs = []
    for scuts, u, v in segs:
        for sc in scuts:
            if abs(_poly_area(sc)) < 1e-7:
                continue
            sx0, sx1, sy0, sy1 = _poly_bbox(sc)
            rect = (sx0, sx1, sy0, sy1)
            if _rect_covered(rect, 0.0, front_safe):
                continue
            prepared_segs.append((sx0, sx1, sy0, sy1, sc, u, v, not _rect_covered(rect, float(cell_px), front_near)))
    prepared_rows: list[tuple[tuple[float, float], list[tuple[float, float, float, float, bool]]]] = []
    prepared_rows_map: dict[tuple[float, float], list[tuple[float, float, float, float, bool]]] = {}
    for rk in sorted(rows):
        int_set = interior_runs.get(rk, set())
        rlist = []
        for rx0, rx1, u, v in sorted(rows[rk]):
            rect = (rx0, rx1, rk[0], rk[1])
            if _rect_covered(rect, 0.0, front_safe):
                continue
            emit_here = (rx0, rx1) not in int_set and not _rect_covered(rect, float(cell_px), front_near)
            rlist.append((rx0, rx1, u, v, emit_here))
        if rlist:
            prepared_rows.append((rk, rlist))
            prepared_rows_map[rk] = rlist
    return prepared_digs, prepared_segs, prepared_rows, prepared_rows_map


def _partition_component(
    patch: DisplayPatch,
    comp: dict,
    front_safe: list[list],
    front_near: list[list],
    digs: list,
    segs: list,
    rows: dict,
    cell_px: int,
) -> list:
    """Partition all triangles of one connected component into mutually disjoint convex
    polygons for digits/gear, RPM bar pieces, and remaining static artwork."""
    interior_runs, pieces = _collect_planar_interior_runs(comp, rows, digs, segs, front_safe, front_near, cell_px)
    prepared_digs, prepared_segs, prepared_rows, prepared_rows_map = _prepare_partition_inputs(
        digs, segs, rows, interior_runs, front_safe, front_near, cell_px
    )
    for k in comp["tris"]:
        T = [patch.rt(uv) for uv in patch.uv0[k]]
        area = _poly_area(T)
        if abs(area) < 1e-7:
            continue
        if area < 0:
            T = [T[2], T[1], T[0]]
        tx0, tx1, ty0, ty1 = _poly_bbox(T)
        rem = _cut_tri_overlays_prepared([T], tx0, tx1, ty0, ty1, prepared_digs, prepared_segs, k, pieces)
        if prepared_rows and rem:
            bands, rem_out = _slice_row_bands_prepared(rem, prepared_rows)
            if bands:
                rem_out.extend(_cut_row_runs_prepared(bands, prepared_rows_map, k, pieces))
            rem = rem_out
        for g in rem:
            if abs(_poly_area(g)) > 1e-7:
                pieces.append((g, (k, STATIC, None)))
    return _insert_tjunctions(pieces) if (digs or segs or rows) else pieces


def _comp_rt_area(patch: DisplayPatch, comp: dict) -> float:
    return sum(abs(_poly_area([patch.rt(uv) for uv in patch.uv0[k]])) for k in comp["tris"])


def _drop_redundant_sheets(patch: DisplayPatch, comps: list[dict]) -> list[dict]:
    """Drop stacked duplicate sheets on the same physical display whose entire UV0 footprint
    is already covered by another sheet (e.g. HON_S2000_03's +2.09 mm masked glass strips
    100% inside its full backplate, or LEX_LFA_10's rear ring 100% behind its front oval).
    DSF's Digital_Dials pixel shader is opaque, so opaque duplicate sub-sheets parallax-clip
    the live screen behind them."""
    if len(comps) < 2:
        return comps
    areas = [_comp_rt_area(patch, c) for c in comps]
    pts_list = [[patch.rt(uv) for k in c["tris"] for uv in patch.uv0[k]] for c in comps]
    keep = []
    for i, ci in enumerate(comps):
        redundant = False
        for j, cj in enumerate(comps):
            if j == i:
                continue
            if abs(cj["z_mean"] - ci["z_mean"]) <= SHEET_SEPARATION_MIN:
                continue
            if not (np.all(ci["bmax"] + 0.01 >= cj["bmin"]) and np.all(cj["bmax"] + 0.01 >= ci["bmin"])):
                continue
            # Prefer the sheet with larger UV0 coverage; break ties by frontmost (higher z_mean).
            if areas[j] < areas[i] - 1e-3 or (abs(areas[j] - areas[i]) <= 1e-3 and cj["z_mean"] <= ci["z_mean"]):
                continue
            if pts_list[i] and all(_point_in_tris_2d(x, y, cj["tris_2d"]) for x, y in pts_list[i]):
                redundant = True
                break
        if not redundant:
            keep.append(ci)
    return keep


def _face_uvs(poly, slot, uv_info, art_uv, layers=()):
    if slot == STATIC:
        return [art_uv(x, y) for x, y in poly]
    if slot == RPM:
        return [uv_info] * len(poly)
    if slot[0] < 0:
        # Centre on the 1280x720 presentation before packing half floats.
        return [(*art_uv(x, y), x - RT_W / 2, y - RT_H / 2) for x, y in poly]
    (rx0, rx1, ry0, ry1), (u0, v0, u1, v1) = uv_info
    dx, dy = max(1e-9, rx1 - rx0), max(1e-9, ry1 - ry0)
    uvs = [(u0 + (u1 - u0) * (x - rx0) / dx, v0 + (v1 - v0) * (y - ry0) / dy) for x, y in poly]
    # The partition gives the cell one opaque draw. Preserve a light
    # crossing its background by supplying both the strip UV and scene XY.
    if any(x0 < rx1 and x1 > rx0 and y0 < ry1 and y1 > ry0 for (x0, x1, y0, y1), _, _ in layers):
        return [(*uv, x - RT_W / 2, y - RT_H / 2) for uv, (x, y) in zip(uvs, poly, strict=True)]
    return uvs


def _bar_layer_overlaps(layers, segs, rows):
    """Count potential conflicts before the partition gives live layers priority.

    Sampled bars lack the extra UVs that let a gear cell share a live layer.
    Segment bounds are conservative, so this is a diagnostic only.
    """
    if not layers or not (segs or rows):
        return 0
    boxes = [(x0, x1, y0, y1) for (y0, y1), runs in rows.items() for x0, x1, *_ in runs]
    boxes.extend(_poly_bbox(poly) for polys, _, _ in segs for poly in polys)
    return sum(
        1
        for (left, right, top, bottom), _, _ in layers
        for x0, x1, y0, y1 in boxes
        if left < x1 and right > x0 and top < y1 and bottom > y0
    )


def _emit_partitioned_quads(
    plan: DigitalPlan,
    patches: list[DisplayPatch],
    digs: list,
    segs: list,
    rows: dict,
    cell_px: int,
    art_uv,
) -> None:
    """Emit coplanar, non-overlapping, single-sided quads for every DisplayPatch."""
    for patch in patches:
        comps = _drop_redundant_sheets(patch, _patch_components(patch))
        for ci, comp in enumerate(comps):
            front_safe: list[list] = []
            front_near: list[list] = []
            for oj, other in enumerate(comps):
                if oj <= ci:
                    continue
                dz = other["z_mean"] - comp["z_mean"]
                if dz <= SHEET_SEPARATION_MIN:
                    continue
                if bool(np.all(comp["bmax"] + 0.01 >= other["bmin"]) and np.all(other["bmax"] + 0.01 >= comp["bmin"])):
                    (front_safe if dz > SHEET_SAFE_DEPTH else front_near).append(other["tris_2d"])
            pieces = _partition_component(patch, comp, front_safe, front_near, digs, segs, rows, cell_px)
            is_planar, coef = comp["is_planar"], comp["coef"]
            if is_planar:
                c00, c01, c02 = float(coef[0, 0]), float(coef[0, 1]), float(coef[0, 2])
                c10, c11, c12 = float(coef[1, 0]), float(coef[1, 1]), float(coef[1, 2])
                c20, c21, c22 = float(coef[2, 0]), float(coef[2, 1]), float(coef[2, 2])
            pt_cache: dict[tuple[float, float], tuple[float, float, float]] = {}
            for poly, (k, slot, uv_info) in pieces:
                corners = []
                for x, y in poly:
                    if is_planar:
                        key = (round(x, 6), round(y, 6))
                        p3 = pt_cache.get(key)
                        if p3 is None:
                            p3 = (
                                x * c00 + y * c10 + c20,
                                x * c01 + y * c11 + c21,
                                x * c02 + y * c12 + c22,
                            )
                            pt_cache[key] = p3
                    else:
                        p3 = _bary_3d(patch, k, x, y)
                    corners.append(p3)
                uvs = _face_uvs(poly, slot, uv_info, art_uv, plan.layers)
                tris = _oriented_fan(corners, patch.towards_eye)
                q = Quad(corners, uvs, slot, tris, single_sided=True)
                q.rt = poly
                plan.quads.append(q)
