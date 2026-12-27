"""Recess backing faces behind display quads and repair the clipped mesh."""

from __future__ import annotations

import copy
import math

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4_gauges.geometry import (
    _BACKING_F32_TOL,
    _BACKING_FACE_COS_MIN,
    _BACKING_MIN_AREA_M2,
    _BACKING_RECESS_DEPTH,
    _BACKING_SKIP_TECHNIQUES,
    _F32_EPS,
    _F64_EPS,
    _backing_camera_eyes,
    _BackingSlab,
    _bary_poly_area,
    _blend_quat_one,
    _GeomPointRegistry,
    _quad_backing_slabs,
    _quat_match,
    _split_bary_poly,
)
from dsfforza.convert.forza2dsf.materials import POSITION_SCALE
from dsfforza.formats import carbin


def _extract_pool_arrays(pool):
    """Extract (pos, nrm, uv0, uv1, ao, extra_arr, extra_bytes, quats) from a lazy _VertexPool or list[Vertex]."""
    quats = getattr(pool, "quaternions", None)
    if isinstance(pool, carbin._VertexPool) and pool._items is None and pool._arrays is not None:
        pos_a, nrm_a, uv0_a, uv1_a, ao_a = pool._arrays
        return pos_a, nrm_a, uv0_a, uv1_a, ao_a, pool._extra_arr, None, quats
    pos_a = np.array([v.position for v in pool], dtype=np.float64)
    nrm_a = np.array([v.normal for v in pool], dtype=np.float64)
    uv0_a = np.array([v.uv0 for v in pool], dtype=np.float64) if pool and pool[0].uv0 else None
    uv1_a = np.array([v.uv1 for v in pool], dtype=np.float64) if pool and pool[0].uv1 else None
    extra_b = [v.extra for v in pool]
    ao_a = np.array([e[0] if e else 0 for e in extra_b], dtype=np.uint8) if any(extra_b) else None
    return pos_a, nrm_a, uv0_a, uv1_a, ao_a, None, extra_b, quats


class _BackingSectionPool:
    """Attribute-preserving vertex pool for one section backed by the global geometric registry."""

    def __init__(self, pool, geom: _GeomPointRegistry) -> None:
        self.pool = pool
        self.geom = geom
        pos_a, nrm_a, uv0_a, uv1_a, ao_a, extra_arr, extra_b, quats = _extract_pool_arrays(pool)
        self.base_vcount = len(pos_a)
        self.base_pos = pos_a
        self.base_nrm = nrm_a
        self.base_uv0 = uv0_a
        self.base_uv1 = uv1_a
        self.base_ao = ao_a
        self.base_extra_arr = extra_arr
        self.base_extra_bytes = extra_b
        self.base_quats = quats
        self.added_pos: list[np.ndarray] = []
        self.added_nrm: list[np.ndarray] = []
        self.added_uv0: list[np.ndarray] = []
        self.added_uv1: list[np.ndarray] = []
        self.added_ao: list[int] = []
        self.added_extra_row: list[np.ndarray] = []
        self.added_extra_bytes: list[bytes] = []
        self.added_quats: list[np.ndarray] = []
        self.vid_gid: dict[int, int] = {}
        self.by_gid: dict[int, list[int]] = {}
        self.deep_map: dict[int, int] = {}

    def vpos(self, vid: int) -> np.ndarray:
        return self.base_pos[vid] if vid < self.base_vcount else self.added_pos[vid - self.base_vcount]

    def vnrm(self, vid: int) -> np.ndarray:
        return self.base_nrm[vid] if vid < self.base_vcount else self.added_nrm[vid - self.base_vcount]

    def vuv0(self, vid: int) -> np.ndarray | None:
        if self.base_uv0 is None:
            return None
        return self.base_uv0[vid] if vid < self.base_vcount else self.added_uv0[vid - self.base_vcount]

    def vuv1(self, vid: int) -> np.ndarray | None:
        if self.base_uv1 is None:
            return None
        return self.base_uv1[vid] if vid < self.base_vcount else self.added_uv1[vid - self.base_vcount]

    def vao(self, vid: int) -> int | None:
        if self.base_ao is None:
            return None
        return int(self.base_ao[vid]) if vid < self.base_vcount else self.added_ao[vid - self.base_vcount]

    def vextra_tail(self, vid: int) -> bytes:
        if self.base_extra_arr is not None:
            row = self.base_extra_arr[vid] if vid < self.base_vcount else self.added_extra_row[vid - self.base_vcount]
            return row[1:].tobytes() if len(row) > 1 else b""
        if self.base_extra_bytes is not None:
            b = self.base_extra_bytes[vid] if vid < self.base_vcount else self.added_extra_bytes[vid - self.base_vcount]
            return b[1:] if len(b) > 1 else b""
        return b""

    def vquat(self, vid: int) -> np.ndarray | None:
        if self.base_quats is None:
            return None
        return self.base_quats[vid] if vid < self.base_vcount else self.added_quats[vid - self.base_vcount]

    def gid_of(self, vid: int) -> int:
        gid = self.vid_gid.get(vid)
        if gid is None:
            gid = self.geom.intern(self.vpos(vid))
            self.vid_gid[vid] = gid
            bucket = self.by_gid.setdefault(gid, [])
            if vid not in bucket:
                bucket.append(vid)
        return gid

    def _attrs_match(
        self,
        vid: int,
        nrm: np.ndarray,
        uv0: np.ndarray | None,
        uv1: np.ndarray | None,
        ao: int | None,
        extra_tail: bytes,
        quat: np.ndarray | None,
    ) -> bool:
        if ao is not None and self.vao(vid) != ao:
            return False
        if self.vextra_tail(vid) != extra_tail:
            return False
        if uv0 is not None and float(np.linalg.norm(self.vuv0(vid) - uv0)) > _BACKING_F32_TOL:
            return False
        if uv1 is not None and float(np.linalg.norm(self.vuv1(vid) - uv1)) > _BACKING_F32_TOL:
            return False
        en = self.vnrm(vid)
        enl = float(np.linalg.norm(en))
        if enl > _F64_EPS and float(np.dot(en / enl, nrm)) < 1.0 - _BACKING_F32_TOL:
            return False
        return quat is None or _quat_match(self.vquat(vid), quat, self.base_quats.dtype)

    def _append_vertex(
        self,
        pos: np.ndarray,
        nrm: np.ndarray,
        uv0: np.ndarray | None,
        uv1: np.ndarray | None,
        ao: int | None,
        extra_src_vid: int,
        quat: np.ndarray | None,
        gid: int | None,
    ) -> int:
        vid = self.base_vcount + len(self.added_pos)
        self.added_pos.append(pos)
        self.added_nrm.append(nrm)
        if self.base_uv0 is not None:
            self.added_uv0.append(uv0)
        if self.base_uv1 is not None:
            self.added_uv1.append(uv1)
        if self.base_ao is not None:
            self.added_ao.append(ao)
        if self.base_extra_arr is not None:
            row = (
                self.base_extra_arr[extra_src_vid]
                if extra_src_vid < self.base_vcount
                else self.added_extra_row[extra_src_vid - self.base_vcount]
            ).copy()
            if ao is not None and len(row) > 0:
                row[0] = ao
            self.added_extra_row.append(row)
        elif self.base_extra_bytes is not None:
            src_b = (
                self.base_extra_bytes[extra_src_vid]
                if extra_src_vid < self.base_vcount
                else self.added_extra_bytes[extra_src_vid - self.base_vcount]
            )
            self.added_extra_bytes.append(bytes([ao]) + src_b[1:] if src_b and ao is not None else src_b)
        if self.base_quats is not None:
            self.added_quats.append(quat)
        if gid is not None:
            self.vid_gid[vid] = gid
            self.by_gid.setdefault(gid, []).append(vid)
        return vid

    def _interp_and_intern(self, src_vids: tuple[int, ...], weights: np.ndarray, gid: int | None = None) -> int:
        if gid is None:
            p_raw = weights @ np.array([self.vpos(v) for v in src_vids], dtype=np.float64)
            gid = self.geom.intern(p_raw)
        n_raw = weights @ np.array([self.vnrm(v) for v in src_vids], dtype=np.float64)
        nl = float(np.linalg.norm(n_raw))
        nrm = n_raw / nl if nl > _F64_EPS else self.vnrm(src_vids[0])
        uv0 = (
            weights @ np.array([self.vuv0(v) for v in src_vids], dtype=np.float64)
            if self.base_uv0 is not None
            else None
        )
        uv1 = (
            weights @ np.array([self.vuv1(v) for v in src_vids], dtype=np.float64)
            if self.base_uv1 is not None
            else None
        )
        ao = (
            max(0, min(255, round(float(weights @ np.array([self.vao(v) for v in src_vids], dtype=np.float64)))))
            if self.base_ao is not None
            else None
        )
        extra_tail = self.vextra_tail(src_vids[0])
        quat = (
            _blend_quat_one(np.array([self.vquat(v) for v in src_vids]), weights, self.base_quats.dtype)
            if self.base_quats is not None
            else None
        )
        for existing in self.by_gid.get(gid, ()):
            if self._attrs_match(existing, nrm, uv0, uv1, ao, extra_tail, quat):
                return existing
        return self._append_vertex(self.geom.pos[gid].copy(), nrm, uv0, uv1, ao, src_vids[0], quat, gid)

    def surface_vertex(self, tri_idx: tuple[int, int, int], w: np.ndarray) -> int:
        for corner in range(3):
            if w[corner] >= 1.0 - _BACKING_F32_TOL:
                vid = tri_idx[corner]
                self.gid_of(vid)
                return vid
        return self._interp_and_intern(tri_idx, w)

    def edge_split_vertex(self, e0: int, e1: int, t: float, gid: int) -> int:
        return self._interp_and_intern((e0, e1), np.array((1.0 - t, t), dtype=np.float64), gid=gid)

    def deep_vertex(self, vid: int, eye: np.ndarray, slabs: list[_BackingSlab] = ()) -> int:
        cached = self.deep_map.get(vid)
        if cached is not None:
            return cached
        p = self.vpos(vid)
        ray = p - eye
        rl = float(np.linalg.norm(ray))
        if rl > _BACKING_F32_TOL:
            u_ray = ray / rl
            shift = _BACKING_RECESS_DEPTH + 2.0 * _BACKING_F32_TOL
            for slab in slabs:
                if (
                    p[0] < slab.bmin[0]
                    or p[0] > slab.bmax[0]
                    or p[1] < slab.bmin[1]
                    or p[1] > slab.bmax[1]
                    or p[2] < slab.bmin[2]
                    or p[2] > slab.bmax[2]
                ):
                    continue
                if np.all(np.einsum("pc,pc->p", p - slab.origins, slab.normals) >= -_BACKING_F32_TOL):
                    dn = slab.normals[-1]
                    denom = -float(np.dot(u_ray, dn))
                    if denom > _F32_EPS:
                        needed = (float(np.dot(p - slab.origins[-1], dn)) + 2.0 * _BACKING_F32_TOL) / denom
                        shift = max(shift, needed)
            shifted = p + shift * u_ray
        else:
            shifted = p.copy()
        dvid = self._append_vertex(
            shifted,
            self.vnrm(vid).copy(),
            self.vuv0(vid).copy() if self.base_uv0 is not None else None,
            self.vuv1(vid).copy() if self.base_uv1 is not None else None,
            self.vao(vid),
            vid,
            self.vquat(vid).copy() if self.base_quats is not None else None,
            gid=None,
        )
        self.deep_map[vid] = dvid
        return dvid

    def all_positions(self) -> np.ndarray:
        if not self.added_pos:
            return self.base_pos
        return np.vstack((self.base_pos, np.asarray(self.added_pos, dtype=np.float64)))

    def materialize(self):
        if not self.added_pos:
            return self.pool
        add_pos = np.asarray(self.added_pos, dtype=np.float64)
        add_nrm = np.asarray(self.added_nrm, dtype=np.float64)
        if isinstance(self.pool, carbin._VertexPool) and self.pool._items is None and self.pool._arrays is not None:
            pos_a, nrm_a, uv0_a, uv1_a, ao_a = self.pool._arrays
            new_ao = np.concatenate((ao_a, np.asarray(self.added_ao, dtype=np.uint8))) if ao_a is not None else None
            new_extra = (
                np.vstack((self.base_extra_arr, np.asarray(self.added_extra_row, dtype=self.base_extra_arr.dtype)))
                if self.base_extra_arr is not None
                else None
            )
            new_quats = (
                np.vstack((self.base_quats, np.asarray(self.added_quats, dtype=self.base_quats.dtype)))
                if self.base_quats is not None
                else None
            )
            return carbin._VertexPool(
                None,
                (
                    np.vstack((pos_a, add_pos)),
                    np.vstack((nrm_a, add_nrm)),
                    np.vstack((uv0_a, np.asarray(self.added_uv0, dtype=np.float64))),
                    np.vstack((uv1_a, np.asarray(self.added_uv1, dtype=np.float64))),
                    new_ao,
                ),
                extra_arr=new_extra,
                position_step=self.pool._position_step,
                quaternions=new_quats,
            )
        added: list[carbin.Vertex] = []
        for i in range(len(self.added_pos)):
            pos_t = tuple(float(c) for c in add_pos[i])
            nrm_t = tuple(float(c) for c in add_nrm[i])
            uv0_t = tuple(float(c) for c in self.added_uv0[i]) if self.base_uv0 is not None else ()
            uv1_t = tuple(float(c) for c in self.added_uv1[i]) if self.base_uv1 is not None else ()
            extra = self.added_extra_bytes[i] if self.base_extra_bytes is not None else b""
            added.append(carbin.Vertex(pos_t, uv0_t, uv1_t, nrm_t, extra))
        if self.base_quats is not None:
            new_quats = np.vstack((self.base_quats, np.asarray(self.added_quats, dtype=self.base_quats.dtype)))
            return carbin._VertexPool(list(self.pool) + added, quaternions=new_quats)
        return list(self.pool) + added


def _backing_sub_changes(
    c_xyz: np.ndarray, c_n: np.ndarray, c_area: np.ndarray, slabs: list[_BackingSlab]
) -> dict[int, tuple[list[list[np.ndarray]], list[list[np.ndarray]]]]:
    """Partition each hit backing triangle into (outside_polys, inside_polys)."""
    changes: dict[int, tuple[list[list[np.ndarray]], list[list[np.ndarray]]]] = {}
    unit_tri = [
        np.array((1.0, 0.0, 0.0), dtype=np.float64),
        np.array((0.0, 1.0, 0.0), dtype=np.float64),
        np.array((0.0, 0.0, 1.0), dtype=np.float64),
    ]
    for slab in slabs:
        par = np.abs(c_n @ slab.quad_normal) >= _BACKING_FACE_COS_MIN
        if not par.any():
            continue
        hit_mask = (
            par
            & (c_xyz[:, :, 0].max(axis=1) >= slab.bmin[0])
            & (c_xyz[:, :, 0].min(axis=1) <= slab.bmax[0])
            & (c_xyz[:, :, 1].max(axis=1) >= slab.bmin[1])
            & (c_xyz[:, :, 1].min(axis=1) <= slab.bmax[1])
            & (c_xyz[:, :, 2].max(axis=1) >= slab.bmin[2])
            & (c_xyz[:, :, 2].min(axis=1) <= slab.bmax[2])
        )
        if not hit_mask.any():
            continue
        hit_local = np.flatnonzero(hit_mask)
        dists = np.einsum("kvc,pc->kvp", c_xyz[hit_local], slab.normals) - (slab.origins * slab.normals).sum(axis=1)
        active = (dists.max(axis=1) >= 0.0).all(axis=1)
        for li in np.flatnonzero(active):
            ci = int(hit_local[li])
            out_polys, in_polys = changes.get(ci, ([unit_tri], []))
            if not out_polys:
                continue
            tri_area = float(c_area[ci])
            planes = dists[li].T
            next_out: list[list[np.ndarray]] = []
            did_cut = False
            for poly in out_polys:
                o_pieces, i_piece = _split_bary_poly(poly, planes)
                if i_piece is not None and _bary_poly_area(i_piece, tri_area) > _BACKING_MIN_AREA_M2:
                    did_cut = True
                    in_polys.append(i_piece)
                    next_out.extend(p for p in o_pieces if _bary_poly_area(p, tri_area) > _BACKING_MIN_AREA_M2)
                else:
                    next_out.append(poly)
            if did_cut:
                changes[ci] = (next_out, in_polys)
    return changes


def _triangulate_split_tri(e0: list[int], e1: list[int], e2: list[int]) -> list[tuple[int, int, int]]:
    """Triangulate a triangle whose 3 directed edge chains are e0=[a..b], e1=[b..c], e2=[c..a]
    with zero collinear triangles in one exact pass (1 + p + q + r triangles)."""
    p, q, r = len(e0) - 2, len(e1) - 2, len(e2) - 2
    if p == 0 and q == 0 and r == 0:
        return [(e0[0], e1[0], e2[0])]
    if q == 0 and r == 0:
        return [(e0[i], e0[i + 1], e2[0]) for i in range(p + 1)]
    if p == 0 and r == 0:
        return [(e0[0], e1[j], e1[j + 1]) for j in range(q + 1)]
    if p == 0 and q == 0:
        return [(e1[0], e2[k], e2[k + 1]) for k in range(r + 1)]
    if r == 0:
        return [(e0[i], e0[i + 1], e1[1]) for i in range(p + 1)] + [(e0[0], e1[j], e1[j + 1]) for j in range(1, q + 1)]
    if p == 0:
        return [(e1[j], e1[j + 1], e2[1]) for j in range(q + 1)] + [(e1[0], e2[k], e2[k + 1]) for k in range(1, r + 1)]
    if q == 0:
        return [(e2[k], e2[k + 1], e0[1]) for k in range(r + 1)] + [(e2[0], e0[i], e0[i + 1]) for i in range(1, p + 1)]
    return (
        [(e0[1], e1[1], e2[1])]
        + [(e0[i], e0[i + 1], e1[1]) for i in range(1, p + 1)]
        + [(e1[j], e1[j + 1], e2[1]) for j in range(1, q + 1)]
        + [(e2[k], e2[k + 1], e0[1]) for k in range(1, r + 1)]
    )


def _split_edge_chain(
    u: int,
    v: int,
    gu: int,
    gv: int,
    cand_gids: list[int],
    cand_pts: np.ndarray,
    sec_pool: _BackingSectionPool,
) -> list[int]:
    """Split directed edge (u -> v) at every strictly interior collinear geometric point in one sorted pass."""
    p0 = sec_pool.geom.pos[gu]
    p1 = sec_pool.geom.pos[gv]
    ab = p1 - p0
    ab2 = float(np.dot(ab, ab))
    tol = _BACKING_F32_TOL
    if ab2 <= (2.0 * tol) ** 2:
        return [u, v]
    ab_len = math.sqrt(ab2)
    tol2 = tol * tol
    splits: list[tuple[float, int]] = []
    for idx, gid in enumerate(cand_gids):
        if gid in (gu, gv):
            continue
        pv = cand_pts[idx]
        proj = float(np.dot(pv - p0, ab)) / ab_len
        if not (tol < proj < ab_len - tol):
            continue
        t = proj / ab_len
        diff = (pv - p0) - t * ab
        if float(np.dot(diff, diff)) <= tol2:
            splits.append((t, gid))
    if not splits:
        return [u, v]
    splits.sort(key=lambda item: item[0])
    chain = [u]
    for t, gid in splits:
        chain.append(sec_pool.edge_split_vertex(u, v, t, gid))
    chain.append(v)
    return chain


def _split_tjunctions_single_pass(
    tris: list[tuple[int, int, int]],
    cut_gids: list[int],
    cut_pts: np.ndarray,
    sec_pool: _BackingSectionPool,
) -> list[tuple[int, int, int]]:
    """Eliminate all T-junctions on `tris` in one exact O(k log k) sorted-parameter pass per edge."""
    if not tris or not cut_gids:
        return tris
    pad = _BACKING_F32_TOL
    out: list[tuple[int, int, int]] = []
    for a, b, c in tris:
        ga, gb, gc = sec_pool.gid_of(a), sec_pool.gid_of(b), sec_pool.gid_of(c)
        pts = np.array((sec_pool.geom.pos[ga], sec_pool.geom.pos[gb], sec_pool.geom.pos[gc]), dtype=np.float64)
        lo = pts.min(axis=0) - pad
        hi = pts.max(axis=0) + pad
        in_box = np.flatnonzero(
            (cut_pts[:, 0] >= lo[0])
            & (cut_pts[:, 0] <= hi[0])
            & (cut_pts[:, 1] >= lo[1])
            & (cut_pts[:, 1] <= hi[1])
            & (cut_pts[:, 2] >= lo[2])
            & (cut_pts[:, 2] <= hi[2])
        )
        if not len(in_box):
            out.append((a, b, c))
            continue
        c_gids = [cut_gids[i] for i in in_box.tolist()]
        c_pts = cut_pts[in_box]
        e0 = _split_edge_chain(a, b, ga, gb, c_gids, c_pts, sec_pool)
        e1 = _split_edge_chain(b, c, gb, gc, c_gids, c_pts, sec_pool)
        e2 = _split_edge_chain(c, a, gc, ga, c_gids, c_pts, sec_pool)
        out.extend(_triangulate_split_tri(e0, e1, e2))
    return out


def _fan_polys(
    polys: list[list[np.ndarray]],
    tri_idx: tuple[int, int, int],
    sec_pool: _BackingSectionPool,
    cut_gids: set[int],
) -> list[tuple[int, int, int]]:
    tris: list[tuple[int, int, int]] = []
    for poly in polys:
        vids = [sec_pool.surface_vertex(tri_idx, w) for w in poly]
        for vid in vids:
            cut_gids.add(sec_pool.gid_of(vid))
        for i in range(1, len(vids) - 1):
            a, b, c = vids[0], vids[i], vids[i + 1]
            if len({a, b, c}) == 3:
                tris.append((a, b, c))
    return tris


def _is_backing_subsection(section: carbin.Section, sub: carbin.SubSection) -> bool:
    """True iff `sub` draws opaque `_Interior` backing (excluding glass, skip, alpha-tested decals, and needles)."""
    if sub.lod != 0:
        return False
    if fm.classify_cockpit(sub.material, section.name)[0] in (fm.GLASS, fm.SKIP):
        return False
    return sub.material.lower() not in _BACKING_SKIP_TECHNIQUES


def _find_sub_backing_changes(
    sub: carbin.SubSection,
    pos: np.ndarray,
    slabs: list[_BackingSlab],
    g_bmin: np.ndarray,
    g_bmax: np.ndarray,
) -> tuple[np.ndarray, dict[int, tuple[list[list[np.ndarray]], list[list[np.ndarray]]]]]:
    t_arr = carbin.sub_tri_array(sub)
    if not len(t_arr):
        return t_arr, {}
    tp = pos[t_arr]
    cand = (
        (tp[:, :, 0].max(axis=1) >= g_bmin[0])
        & (tp[:, :, 0].min(axis=1) <= g_bmax[0])
        & (tp[:, :, 1].max(axis=1) >= g_bmin[1])
        & (tp[:, :, 1].min(axis=1) <= g_bmax[1])
        & (tp[:, :, 2].max(axis=1) >= g_bmin[2])
        & (tp[:, :, 2].min(axis=1) <= g_bmax[2])
    )
    if not cand.any():
        return t_arr, {}
    c_idx = np.flatnonzero(cand)
    c_xyz = tp[c_idx]
    c_cross = np.cross(c_xyz[:, 1] - c_xyz[:, 0], c_xyz[:, 2] - c_xyz[:, 0])
    c_len = np.linalg.norm(c_cross, axis=1)
    valid = c_len > _BACKING_MIN_AREA_M2
    if not valid.any():
        return t_arr, {}
    c_idx = c_idx[valid]
    c_xyz = c_xyz[valid]
    c_n = c_cross[valid] / c_len[valid, None]
    c_area = 0.5 * c_len[valid]
    changes = _backing_sub_changes(c_xyz, c_n, c_area, slabs)
    return t_arr, {int(c_idx[ci]): pair for ci, pair in changes.items()}


def _filter_quantized_nondegenerate(tris: list[tuple[int, int, int]], qpos: np.ndarray) -> list[tuple[int, int, int]]:
    """Drop triangles that collapse to exact zero area on DSF's 1/4096 m int16 position lattice."""
    if not tris:
        return []
    arr = np.asarray(tris, dtype=np.intp)
    qa = qpos[arr[:, 0]]
    ab = qpos[arr[:, 1]] - qa
    ac = qpos[arr[:, 2]] - qa
    cross = np.cross(ab, ac)
    keep = (cross[:, 0] != 0) | (cross[:, 1] != 0) | (cross[:, 2] != 0)
    if bool(keep.all()):
        return tris
    return [tris[i] for i in np.flatnonzero(keep).tolist()]


def _pool_positions(pool) -> np.ndarray:
    arrays = getattr(pool, "_arrays", None)
    if arrays is not None and len(arrays[0]) == len(pool):
        return arrays[0]
    return np.array([v.position for v in pool], dtype=np.float64)


def _split_near_untouched(
    untouched: np.ndarray, pos: np.ndarray, c_lo: np.ndarray, c_hi: np.ndarray
) -> tuple[np.ndarray, list[tuple[int, int, int]]]:
    if not len(untouched):
        return untouched, []
    up = pos[untouched]
    near_mask = (
        (up[:, :, 0].max(axis=1) >= c_lo[0])
        & (up[:, :, 0].min(axis=1) <= c_hi[0])
        & (up[:, :, 1].max(axis=1) >= c_lo[1])
        & (up[:, :, 1].min(axis=1) <= c_hi[1])
        & (up[:, :, 2].max(axis=1) >= c_lo[2])
        & (up[:, :, 2].min(axis=1) <= c_hi[2])
    )
    if not near_mask.any():
        return untouched, []
    return untouched[~near_mask], [(int(a), int(b), int(c)) for a, b, c in untouched[near_mask].tolist()]


def _collect_backing_hits(
    sections: list, slabs: list[_BackingSlab], g_bmin: np.ndarray, g_bmax: np.ndarray
) -> tuple[dict[int, np.ndarray], dict[tuple[int, int], tuple[np.ndarray, dict]]]:
    sec_pos: dict[int, np.ndarray] = {}
    sub_hits: dict[tuple[int, int], tuple[np.ndarray, dict]] = {}
    for si, section in enumerate(sections):
        if not section.lod0_vertices:
            continue
        pos = _pool_positions(section.lod0_vertices)
        sec_pos[si] = pos
        for ui, sub in enumerate(section.subsections):
            if not _is_backing_subsection(section, sub):
                continue
            t_arr, real_changes = _find_sub_backing_changes(sub, pos, slabs, g_bmin, g_bmax)
            if real_changes:
                sub_hits[(si, ui)] = (t_arr, real_changes)
    return sec_pos, sub_hits


def _stage_clipped_backing(
    sections: list,
    sub_hits: dict[tuple[int, int], tuple[np.ndarray, dict]],
    geom: _GeomPointRegistry,
) -> tuple[
    dict[int, _BackingSectionPool],
    set[int],
    dict[tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]]]],
]:
    sec_pools: dict[int, _BackingSectionPool] = {}
    cut_gids: set[int] = set()
    staged: dict[tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]]]] = {}
    for (si, ui), (t_arr, real_changes) in sub_hits.items():
        sp = sec_pools.get(si)
        if sp is None:
            sp = _BackingSectionPool(sections[si].lod0_vertices, geom)
            sec_pools[si] = sp
        out_tris: list[tuple[int, int, int]] = []
        in_tris: list[tuple[int, int, int]] = []
        for ti, (kept_out, kept_in) in real_changes.items():
            tri_idx = (int(t_arr[ti, 0]), int(t_arr[ti, 1]), int(t_arr[ti, 2]))
            out_tris.extend(_fan_polys(kept_out, tri_idx, sp, cut_gids))
            in_tris.extend(_fan_polys(kept_in, tri_idx, sp, cut_gids))
        untouched = np.delete(t_arr, sorted(real_changes), axis=0)
        staged[(si, ui)] = (untouched, out_tris, in_tris)
    return sec_pools, cut_gids, staged


def _split_and_collect_surface_edges(
    sections: list,
    sec_pos: dict[int, np.ndarray],
    staged_clipped: dict[tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]]]],
    sec_pools: dict[int, _BackingSectionPool],
    geom: _GeomPointRegistry,
    cut_list: list[int],
    cut_pts: np.ndarray,
) -> tuple[
    set[tuple[int, int]],
    dict[tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]], bool]],
]:
    c_lo = cut_pts.min(axis=0) - _BACKING_F32_TOL
    c_hi = cut_pts.max(axis=0) + _BACKING_F32_TOL
    surface_geom_edges: set[tuple[int, int]] = set()
    staged_final: dict[
        tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]], bool]
    ] = {}
    for si, section in enumerate(sections):
        pos = sec_pos.get(si)
        if pos is None:
            continue
        for ui, sub in enumerate(section.subsections):
            if not _is_backing_subsection(section, sub):
                continue
            clipped_info = staged_clipped.get((si, ui))
            if clipped_info is not None:
                untouched, out_tris, in_tris = clipped_info
                far_tris, near_tris = _split_near_untouched(untouched, pos, c_lo, c_hi)
                sp = sec_pools[si]
                surf_tris = _split_tjunctions_single_pass(out_tris + near_tris, cut_list, cut_pts, sp)
                recess_base = _split_tjunctions_single_pass(in_tris, cut_list, cut_pts, sp)
                staged_final[(si, ui)] = (far_tris, surf_tris, recess_base, True)
            else:
                far_tris, near_tris = _split_near_untouched(carbin.sub_tri_array(sub), pos, c_lo, c_hi)
                if not near_tris:
                    continue
                sp = sec_pools.get(si)
                if sp is None:
                    sp = _BackingSectionPool(section.lod0_vertices, geom)
                    sec_pools[si] = sp
                surf_tris = _split_tjunctions_single_pass(near_tris, cut_list, cut_pts, sp)
                staged_final[(si, ui)] = (far_tris, surf_tris, [], len(surf_tris) != len(near_tris))
            for a, b, c in surf_tris:
                ga, gb, gc = sp.gid_of(a), sp.gid_of(b), sp.gid_of(c)
                surface_geom_edges.add((ga, gb) if ga < gb else (gb, ga))
                surface_geom_edges.add((gb, gc) if gb < gc else (gc, gb))
                surface_geom_edges.add((gc, ga) if gc < ga else (ga, gc))
    return surface_geom_edges, staged_final


def _emit_recessed_section(
    section: carbin.Section,
    si: int,
    sp: _BackingSectionPool,
    staged_final: dict[
        tuple[int, int], tuple[np.ndarray, list[tuple[int, int, int]], list[tuple[int, int, int]], bool]
    ],
    surface_geom_edges: set[tuple[int, int]],
    eye: np.ndarray,
    slabs: list[_BackingSlab],
    place,
) -> carbin.Section:
    recess_and_skirts: dict[int, tuple[np.ndarray, list[tuple[int, int, int]]]] = {}
    for ui in range(len(section.subsections)):
        entry = staged_final.get((si, ui))
        if entry is None or not entry[3]:
            continue
        far_tris, surf_tris, recess_base, _ = entry
        recess_tris: list[tuple[int, int, int]] = []
        skirt_tris: list[tuple[int, int, int]] = []
        for a, b, c in recess_base:
            da, db, dc = (sp.deep_vertex(v, eye, slabs) for v in (a, b, c))
            recess_tris.append((da, db, dc))
            ga, gb, gc = sp.gid_of(a), sp.gid_of(b), sp.gid_of(c)
            for u, v, du, dv, gu, gv in ((a, b, da, db, ga, gb), (b, c, db, dc, gb, gc), (c, a, dc, da, gc, ga)):
                if ((gu, gv) if gu < gv else (gv, gu)) in surface_geom_edges:
                    skirt_tris.extend(((u, v, dv), (u, dv, du)))
        recess_and_skirts[ui] = (far_tris, [*surf_tris, *recess_tris, *skirt_tris])

    all_pos = sp.all_positions()
    dsf_pos = place.points_array(all_pos) if place is not None else all_pos
    qpos = np.rint(dsf_pos * POSITION_SCALE).astype(np.int64)
    new_subs: list[carbin.SubSection] = []
    for ui, sub in enumerate(section.subsections):
        mod = recess_and_skirts.get(ui)
        if mod is None:
            new_subs.append(sub)
            continue
        far_tris, built_tris = mod
        kept_tris = _filter_quantized_nondegenerate(built_tris, qpos)
        out_indices = far_tris.ravel().tolist() if len(far_tris) else []
        for a, b, c in kept_tris:
            out_indices.extend((a, b, c))
        if out_indices:
            out_sub = copy.copy(sub)
            out_sub.index_type = 4
            out_sub.indices = out_indices
            out_sub._triangles = None
            new_subs.append(out_sub)
    updated = copy.copy(section)
    updated.subsections = new_subs
    updated.lod0_vertices = sp.materialize()
    return updated


def _clip_backing_faces(sections: list, quads: list, eye_or_fit, *, vo3d_data: bytes | None = None, place=None) -> None:
    """Recess behind-display eye-frustum slabs past SHEET_SAFE_DEPTH with watertight conforming skirts."""
    cam = _backing_camera_eyes(eye_or_fit, vo3d_data)
    if cam is None:
        return
    eye, extra_eyes = cam
    slabs = _quad_backing_slabs(quads, eye, extra_eyes)
    if not slabs:
        return
    g_bmin = np.minimum.reduce([s.bmin for s in slabs])
    g_bmax = np.maximum.reduce([s.bmax for s in slabs])
    sec_pos, sub_hits = _collect_backing_hits(sections, slabs, g_bmin, g_bmax)
    if not sub_hits:
        return
    geom = _GeomPointRegistry()
    sec_pools, cut_gids, staged_clipped = _stage_clipped_backing(sections, sub_hits, geom)
    cut_list = sorted(cut_gids)
    cut_pts = np.array([geom.pos[g] for g in cut_list], dtype=np.float64)
    surface_geom_edges, staged_final = _split_and_collect_surface_edges(
        sections, sec_pos, staged_clipped, sec_pools, geom, cut_list, cut_pts
    )
    for si in sorted({s for (s, _u), (_f, _sf, _r, dirty) in staged_final.items() if dirty}):
        sections[si] = _emit_recessed_section(
            sections[si], si, sec_pools[si], staged_final, surface_geom_edges, eye, slabs, place
        )
