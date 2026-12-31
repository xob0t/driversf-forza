"""Inward-facing `GLOBAL_Chassis_Simple` back-face linings for single-sided detachable panels.

Vanilla DSF (`dngvehicles.sp` hosts 266, 227, 189, 139, 251, 150) authors inward-facing
`GLOBAL_Chassis_Simple` (`TRIM`, stride 28, `sky = 0.09`, verified `B == 0` dark mechanical
UV0 rect) linings on detachable exterior body panels (`roles {4, 5, 31..36, 54, 55}`).
Forza body skins are often single-sided (`D3DCULL_CW`), making detached or lifted panels
transparent when viewed from behind.

For each eligible detachable body panel (`BACKING_ROLES`) and opaque structural body/trim
submodel (`PAINT`/`PAINT_LOD1`, `TRIM`/`TRIM_LOD1`, per-car `chassis`/`gloss<N>` art), this
module casts an exact geometric inward ray from each candidate triangle's centroid `c_T`
along `-n_T` against the panel's existing opaque triangles (`t > 1e-4`):
- If the first triangle `U` hit along `-n_T` opposes `T` (`dot(n_T, n_U) < 0`, pure geometric
  opposition with zero fitted distance or angle thresholds), `T` already has an interior
  backing surface (such as `hoodliner`, `trunkliner`, `doorcard`, or a closed 2-sided skin)
  and is skipped.
- Otherwise `T` is single-sided and emits a reversed-winding (`(i0, i2, i1)`) lockstep
  back-face on `TRIM` / `TRIM_LOD1`:
  - Byte-identical `(p0, s9, s12)` copied from the outer vertices (zero drift across
    `f in [0, 1]` crush and zero z-fighting because `D3DCULL_CW` culls the reversed faces
    from the front side).
  - Normal `-normalize(cross(v1 - v0, v2 - v0))`, `sky = 0.09`, `B == 0` `UV_SUBFRAME` UV0,
    and recomputed `s5` damage normal deltas via `_write_normal_deltas`.
  - Invoked only for exterior/full detail masks `{2, 4, 8, 16}` (never `kind=1` DriverEye or
    `mask=1` shadow).
"""

from __future__ import annotations

import math

import numpy as np

from dsfforza import _accel
from dsfforza.convert.damage.core import LAYOUT, POSITION_UNITS
from dsfforza.convert.damage.inner_core import UV_SUBFRAME
from dsfforza.convert.damage.normals import _write_normal_deltas
from dsfforza.convert.dsf_common import PAINT, PAINT_LOD1, TRIM, TRIM_LOD1
from dsfforza.convert.dsf_materials.gloss import GLOSS_PREFIX

# Detachable exterior body-panel UPVH roles receiving single-sided back-face linings.
BACKING_ROLES = frozenset({4, 5, 31, 32, 33, 34, 35, 36, 54, 55})
VALID_MASKS = frozenset({2, 4, 8, 16})

# Vanilla 266 inner wing/bumper GLOBAL_Chassis_Simple baked sky level.
BACKING_SKY = 0.09
# Verified B == 0 dark mechanical UV0 center on SSIC 00122b73d1fa1227 (UV_SUBFRAME).
_BACKING_UV = (
    0.5 * (UV_SUBFRAME[0] + UV_SUBFRAME[1]),
    0.5 * (UV_SUBFRAME[2] + UV_SUBFRAME[3]),
)
_BACKING_UV_F16 = np.asarray(_BACKING_UV, dtype="<f2")
_BACKING_SKY_I16 = int(round(BACKING_SKY * POSITION_UNITS))

# Ray self-intersection offset (0.1 mm, strictly smaller than 1/4096 m = 0.244 mm DSF step).
_RAY_T_MIN = 1e-4
_BISECT_ITERS = 20

# 16-bit local vertex index limit per emitted submodel chunk.
_MAX_CHUNK_VERTS = 0xFFFF
_OPAQUE_MODL_FLAG = 5

_SHARED_STRUCTURAL_MATERIALS = frozenset({PAINT, PAINT_LOD1, TRIM, TRIM_LOD1})


def _eligible_materials(textures) -> frozenset[bytes]:
    """Opaque structural body/trim material UIDs allowed to emit panel back-faces.

    Strictly excludes glass, lamps/lights, decals/badges/liveries, optics/reflectors,
    mirrors, plates, wheels, and chrome trim strips.
    """
    mats = set(_SHARED_STRUCTURAL_MATERIALS)
    installed = getattr(textures, "installed", None)
    inst_mats = getattr(installed, "materials", None)
    if isinstance(inst_mats, dict):
        prefix_len = len(GLOSS_PREFIX)
        for key, uid in inst_mats.items():
            if not isinstance(uid, (bytes, bytearray)):
                continue
            if key == "chassis" or (
                isinstance(key, str) and key.startswith(GLOSS_PREFIX) and key[prefix_len:].isdigit()
            ):
                mats.add(bytes(uid))
    return frozenset(mats)


def _first_hit_opposing_python(
    origins: np.ndarray,
    dirs: np.ndarray,
    pool_tris: np.ndarray,
    pool_nrm: np.ndarray,
) -> np.ndarray:
    """Pure-Python vectorized exact first-hit Möller-Trumbore ray test along `dirs` (`t > _RAY_T_MIN`).

    Returns bool `(N,)` where True means the closest hit triangle `U` has `dot(dirs, n_U) > 0`
    (equivalently `dot(n_T, n_U) < 0` when `dirs = -n_T`).
    """
    n_rays = len(origins)
    if n_rays == 0 or len(pool_tris) == 0:
        return np.zeros(n_rays, dtype=bool)

    v0 = pool_tris[:, 0]
    e1 = pool_tris[:, 1] - v0
    e2 = pool_tris[:, 2] - v0
    lo = pool_tris.min(axis=1) - 1e-6
    hi = pool_tris.max(axis=1) + 1e-6
    best_t = np.full(n_rays, np.inf, dtype=np.float64)
    best_idx = np.full(n_rays, -1, dtype=np.int64)

    chunk = 64
    for s in range(0, n_rays, chunk):
        o = origins[s : s + chunk]
        d = dirs[s : s + chunk]
        nz = np.abs(d) > 1e-12
        inv_d = np.where(nz, 1.0 / np.where(nz, d, 1.0), 1e12)
        t0 = (lo[None, :, :] - o[:, None, :]) * inv_d[:, None, :]
        t1 = (hi[None, :, :] - o[:, None, :]) * inv_d[:, None, :]
        tmin = np.minimum(t0, t1).max(axis=2)
        tmax = np.maximum(t0, t1).min(axis=2)
        # Parallel-axis slab guard where |d| <= 1e-12.
        par_ok = (nz[:, None, :] | ((o[:, None, :] >= lo[None, :, :]) & (o[:, None, :] <= hi[None, :, :]))).all(axis=2)
        cand = par_ok & (tmax >= np.maximum(tmin, _RAY_T_MIN))
        ri, ti = np.nonzero(cand)
        if not len(ri):
            continue
        dr = d[ri]
        or_ = o[ri]
        pvec = np.cross(dr, e2[ti])
        det = (e1[ti] * pvec).sum(axis=1)
        ok = np.abs(det) > 1e-12
        if not ok.any():
            continue
        ri, ti, dr, or_, pvec, det = ri[ok], ti[ok], dr[ok], or_[ok], pvec[ok], det[ok]
        inv_det = 1.0 / det
        tvec = or_ - v0[ti]
        u = (tvec * pvec).sum(axis=1) * inv_det
        ok2 = (u >= -1e-6) & (u <= 1.0 + 1e-6)
        if not ok2.any():
            continue
        ri, ti, dr, tvec, u, inv_det = ri[ok2], ti[ok2], dr[ok2], tvec[ok2], u[ok2], inv_det[ok2]
        qvec = np.cross(tvec, e1[ti])
        v = (dr * qvec).sum(axis=1) * inv_det
        ok3 = (v >= -1e-6) & (u + v <= 1.0 + 1e-6)
        if not ok3.any():
            continue
        ri, ti, qvec, inv_det = ri[ok3], ti[ok3], qvec[ok3], inv_det[ok3]
        t = (e2[ti] * qvec).sum(axis=1) * inv_det
        ok4 = t > _RAY_T_MIN
        if not ok4.any():
            continue
        ri, ti, t = ri[ok4], ti[ok4], t[ok4]
        order = np.argsort(t, kind="mergesort")
        ri, ti, t = ri[order], ti[order], t[order]
        # Because `order` is ascending in `t`, first occurrence per ray is exact closest hit.
        uniq_r, first_pos = np.unique(ri, return_index=True)
        best_t[s + uniq_r] = t[first_pos]
        best_idx[s + uniq_r] = ti[first_pos]

    hit = best_idx >= 0
    backed = np.zeros(n_rays, dtype=bool)
    if hit.any():
        backed[hit] = (dirs[hit] * pool_nrm[best_idx[hit]]).sum(axis=1) > 0.0
    return backed


def _resolve_ambiguous_bvh(
    bvh_rev,
    bvh_fwd,
    origins: np.ndarray,
    dirs: np.ndarray,
    pool_tris: np.ndarray,
    pool_nrm: np.ndarray,
    diag: float,
) -> np.ndarray:
    """Resolve rays hitting both an opposing and a same-facing triangle by bisecting `t_max`
    in C++ BVH4 (`t_opp < t_same` -> backed), falling back to exact Möller-Trumbore for ties."""
    n = len(origins)
    backed = np.zeros(n, dtype=bool)
    active = np.arange(n, dtype=np.int64)
    lo = np.full(n, _RAY_T_MIN, dtype=np.float64)
    hi = np.full(n, diag, dtype=np.float64)
    for _ in range(_BISECT_ITERS):
        if not len(active):
            break
        mid = 0.5 * (lo[active] + hi[active])
        o_a = origins[active]
        d_a = dirs[active]
        opp_m = _accel.ray_hits_bvh(bvh_rev, o_a, d_a, t_min=_RAY_T_MIN, t_max=mid, two_sided=False, inclusive_max=True)
        same_m = _accel.ray_hits_bvh(
            bvh_fwd, o_a, d_a, t_min=_RAY_T_MIN, t_max=mid, two_sided=False, inclusive_max=True
        )
        if opp_m is None or same_m is None:
            backed[active] = _first_hit_opposing_python(o_a, d_a, pool_tris, pool_nrm)
            return backed
        opp_wins = opp_m & ~same_m
        both = opp_m & same_m
        neither = ~opp_m & ~same_m
        if opp_wins.any():
            backed[active[opp_wins]] = True
        if both.any():
            hi[active[both]] = mid[both]
        if neither.any():
            lo[active[neither]] = mid[neither]
        active = active[both | neither]
    if len(active):
        backed[active] = _first_hit_opposing_python(origins[active], dirs[active], pool_tris, pool_nrm)
    return backed


def _find_unbacked_mask(
    src_cent: np.ndarray,
    src_nrm: np.ndarray,
    pool_tris: np.ndarray,
    pool_nrm: np.ndarray,
) -> np.ndarray:
    """Return bool mask `(N_src,)` where True means an inward ray from `src_cent` along `-src_nrm`
    (`t > _RAY_T_MIN`) does NOT hit an opposing triangle (`dot(n_T, n_U) < 0`) first."""
    n_src = len(src_cent)
    if n_src == 0:
        return np.zeros(0, dtype=bool)
    if len(pool_tris) == 0:
        return np.ones(n_src, dtype=bool)

    dirs = -src_nrm
    bvh_rev = _accel.body_sky_bvh_create(pool_tris[:, [0, 2, 1]])
    bvh_fwd = _accel.body_sky_bvh_create(pool_tris) if bvh_rev is not None else None
    if bvh_rev is not None and bvh_fwd is not None:
        try:
            has_opp = _accel.ray_hits_bvh(bvh_rev, src_cent, dirs, t_min=_RAY_T_MIN, two_sided=False)
            if has_opp is not None:
                backed = np.zeros(n_src, dtype=bool)
                cand = np.flatnonzero(has_opp)
                if len(cand):
                    has_same = _accel.ray_hits_bvh(
                        bvh_fwd, src_cent[cand], dirs[cand], t_min=_RAY_T_MIN, two_sided=False
                    )
                    if has_same is not None:
                        backed[cand[~has_same]] = True
                        amb = cand[has_same]
                        if len(amb):
                            diag = float(np.linalg.norm(pool_tris.max(axis=(0, 1)) - pool_tris.min(axis=(0, 1)))) + 1e-2
                            backed[amb] = _resolve_ambiguous_bvh(
                                bvh_rev, bvh_fwd, src_cent[amb], dirs[amb], pool_tris, pool_nrm, diag
                            )
                        return ~backed
        finally:
            bvh_rev.close()
            bvh_fwd.close()
    elif bvh_rev is not None:
        bvh_rev.close()

    return ~_first_hit_opposing_python(src_cent, dirs, pool_tris, pool_nrm)


def _encode_normals_u8(nrm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Encode unit normals `(N, 3)` into DSF spherical `(b0, b1)` uint8 bytes matching `vertices.py`."""
    two_pi = 2.0 * math.pi
    theta = np.arccos(np.clip(nrm[:, 1], -1.0, 1.0))
    phi = np.arctan2(nrm[:, 0], nrm[:, 2])
    b0 = np.clip(np.rint((theta + math.pi) / two_pi * 255.0), 0.0, 255.0).astype(np.uint8)
    b1 = np.clip(np.rint((phi + math.pi) / two_pi * 255.0), 0.0, 255.0).astype(np.uint8)
    return b0, b1


def _extract_sub_tris(
    builder,
    sub,
    *,
    filter_lit: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Decode `(g_tris, p0_tris, cents, unit_g_nrm, cross_raw)` for one opaque submodel."""
    stride = sub.stride
    buf = builder.buffers.get(stride)
    if buf is None or sub.index_count < 3:
        return None
    n_tris = sub.index_count // 3
    idx_sl = builder.indices[sub.first_index : sub.first_index + n_tris * 3]
    if len(idx_sl) < 3:
        return None
    g_tris = np.asarray(idx_sl, dtype=np.int64).reshape(-1, 3) + sub.base_vertex
    n_buf_v = len(buf) // stride
    raw_p0 = np.ndarray((n_buf_v, 3), dtype="<i2", buffer=buf, offset=0, strides=(stride, 2))
    tri_p0 = raw_p0[g_tris].astype(np.float64) / POSITION_UNITS
    cr = np.cross(tri_p0[:, 1] - tri_p0[:, 0], tri_p0[:, 2] - tri_p0[:, 0])
    ln = np.sqrt((cr * cr).sum(axis=1))
    valid = ln > 1e-12
    if filter_lit:
        o9 = LAYOUT[stride][0]
        s9_b2 = np.frombuffer(buf, dtype=np.uint8)[o9 + 2 :: stride]
        valid &= (s9_b2[g_tris[:, 0]] == 0) & (s9_b2[g_tris[:, 1]] == 0) & (s9_b2[g_tris[:, 2]] == 0)
    if not valid.any():
        return None
    if not valid.all():
        g_tris = g_tris[valid]
        tri_p0 = tri_p0[valid]
        cr = cr[valid]
        ln = ln[valid]
    cents = tri_p0.mean(axis=1)
    unit_n = cr / ln[:, None]
    return g_tris, tri_p0, cents, unit_n, cr


def _split_chunks(all_vkeys: np.ndarray, all_cr: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """Partition triangles into slices each referencing `<= _MAX_CHUNK_VERTS` unique vertices."""
    chunks: list[tuple[np.ndarray, np.ndarray]] = []
    n_total = len(all_vkeys)
    start = 0
    while start < n_total:
        end = n_total
        if end - start > _MAX_CHUNK_VERTS // 3 and len(np.unique(all_vkeys[start:end])) > _MAX_CHUNK_VERTS:
            lo = start + (_MAX_CHUNK_VERTS // 3)
            hi = end
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if len(np.unique(all_vkeys[start:mid])) <= _MAX_CHUNK_VERTS:
                    lo = mid
                else:
                    hi = mid - 1
            end = lo
        chunks.append((all_vkeys[start:end], all_cr[start:end]))
        start = end
    return chunks


def _encode_one_chunk(builder, material: bytes, c_vkeys: np.ndarray, c_cr: np.ndarray):
    o9_28, o5_28, o12_28 = LAYOUT[28]
    uniq_vk, inv = np.unique(c_vkeys.ravel(), return_inverse=True)
    n_v = len(uniq_vk)
    loc_tris = inv.reshape(-1, 3)
    rev_tris = loc_tris[:, [0, 2, 1]]

    flat_loc = loc_tris.ravel()
    nx = np.bincount(flat_loc, weights=np.repeat(-c_cr[:, 0], 3), minlength=n_v)
    ny = np.bincount(flat_loc, weights=np.repeat(-c_cr[:, 1], 3), minlength=n_v)
    nz = np.bincount(flat_loc, weights=np.repeat(-c_cr[:, 2], 3), minlength=n_v)
    nl = np.sqrt(nx * nx + ny * ny + nz * nz)
    good_n = nl > 1e-12
    safe_nl = np.where(good_n, nl, 1.0)
    nrm = np.column_stack(
        (np.where(good_n, nx / safe_nl, 0.0), np.where(good_n, ny / safe_nl, -1.0), np.where(good_n, nz / safe_nl, 0.0))
    )
    b0, b1 = _encode_normals_u8(nrm)

    raw = bytearray(n_v * 28)
    raw_p0_out = np.ndarray((n_v, 3), dtype="<i2", buffer=raw, offset=0, strides=(28, 2))
    sky_out = np.ndarray((n_v,), dtype="<i2", buffer=raw, offset=6, strides=(28,))
    uv0_out = np.ndarray((n_v, 2), dtype="<f2", buffer=raw, offset=8, strides=(28, 2))
    s9_out = np.ndarray((n_v, 4), dtype=np.uint8, buffer=raw, offset=o9_28, strides=(28, 1))
    s5_out = np.ndarray((n_v, 4), dtype=np.uint8, buffer=raw, offset=o5_28, strides=(28, 1))
    s12_out = np.ndarray((n_v, 3), dtype="<f2", buffer=raw, offset=o12_28, strides=(28, 2))

    is_32 = (uniq_vk & 1) == 1
    g_idx = uniq_vk >> 1
    for stride, mask_s in ((28, ~is_32), (32, is_32)):
        if not mask_s.any():
            continue
        src_buf = builder.buffers[stride]
        n_src_v = len(src_buf) // stride
        o9_s, _, o12_s = LAYOUT[stride]
        vi_s = g_idx[mask_s]
        raw_p0_out[mask_s] = np.ndarray((n_src_v, 3), dtype="<i2", buffer=src_buf, offset=0, strides=(stride, 2))[vi_s]
        s9_out[mask_s] = np.ndarray((n_src_v, 4), dtype=np.uint8, buffer=src_buf, offset=o9_s, strides=(stride, 1))[
            vi_s
        ]
        s12_out[mask_s] = np.ndarray((n_src_v, 3), dtype="<f2", buffer=src_buf, offset=o12_s, strides=(stride, 2))[vi_s]

    sky_out[:] = _BACKING_SKY_I16
    uv0_out[:] = _BACKING_UV_F16
    s5_out[:, 0], s5_out[:, 1], s5_out[:, 2], s5_out[:, 3] = b0, b1, 128, 128
    p0_q = raw_p0_out.astype(np.float64) / POSITION_UNITS
    p1_q = s12_out.astype(np.float64)
    del raw_p0_out, sky_out, uv0_out, s9_out, s5_out, s12_out

    flat_idx = rev_tris.ravel().tolist()
    sub = builder.add_flat(material, bytes(raw), flat_idx)
    verts = list(range(sub.base_vertex, sub.base_vertex + n_v))
    _write_normal_deltas(builder.buffers[28], 28, o5_28, sub.base_vertex, flat_idx, verts, p0_q, p1_q)
    return sub


def _emit_backing_chunks(
    builder,
    material: bytes,
    src_records: list[tuple[int, np.ndarray, np.ndarray]],
) -> list:
    """Emit reversed-winding `(i0, i2, i1)` lockstep stride-28 backing submodels,
    chunked to `<= _MAX_CHUNK_VERTS` vertices per submodel."""
    if not src_records:
        return []
    vkey_chunks = [(g_tris << 1) | np.int64(1 if stride == 32 else 0) for stride, g_tris, _ in src_records]
    cr_chunks = [cr for _, _, cr in src_records]
    all_vkeys = vkey_chunks[0] if len(vkey_chunks) == 1 else np.concatenate(vkey_chunks, axis=0)
    all_cr = cr_chunks[0] if len(cr_chunks) == 1 else np.concatenate(cr_chunks, axis=0)
    if not len(all_vkeys):
        return []
    return [_encode_one_chunk(builder, material, cv, cc) for cv, cc in _split_chunks(all_vkeys, all_cr)]


def _back_one_panel(
    builder,
    subs: list,
    material: bytes,
    allowed_mats: frozenset[bytes],
    exclude_sub_uids: frozenset[bytes] | set[bytes],
) -> tuple[int, int, list]:
    """Process one detachable panel and return `(source_tris, emitted_tris, new_subs)`."""
    pool_tris_l: list[np.ndarray] = []
    pool_nrms_l: list[np.ndarray] = []
    src_entries: list[tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    for sub in subs:
        stride = getattr(sub, "stride", None)
        if stride not in LAYOUT or getattr(sub, "flag", None) != _OPAQUE_MODL_FLAG:
            continue
        is_src = getattr(sub, "material", None) in allowed_mats and getattr(sub, "uid", None) not in exclude_sub_uids
        decoded = _extract_sub_tris(builder, sub, filter_lit=is_src)
        if decoded is None:
            continue
        g_tris, tri_p0, cents, unit_n, cr = decoded
        pool_tris_l.append(tri_p0)
        pool_nrms_l.append(unit_n)
        if is_src:
            src_entries.append((stride, g_tris, cents, unit_n, cr))
    if not src_entries:
        return 0, 0, []

    all_pool_t = pool_tris_l[0] if len(pool_tris_l) == 1 else np.concatenate(pool_tris_l, axis=0)
    all_pool_n = pool_nrms_l[0] if len(pool_nrms_l) == 1 else np.concatenate(pool_nrms_l, axis=0)
    src_c = src_entries[0][2] if len(src_entries) == 1 else np.concatenate([e[2] for e in src_entries], axis=0)
    src_n = src_entries[0][3] if len(src_entries) == 1 else np.concatenate([e[3] for e in src_entries], axis=0)
    unbacked = _find_unbacked_mask(src_c, src_n, all_pool_t, all_pool_n)
    if not unbacked.any():
        return len(src_c), 0, []

    records: list[tuple[int, np.ndarray, np.ndarray]] = []
    cursor = 0
    for stride, g_tris, cents, _, cr in src_entries:
        cnt = len(cents)
        m = unbacked[cursor : cursor + cnt]
        cursor += cnt
        if m.any():
            records.append((stride, g_tris[m], cr[m]))
    new_subs = _emit_backing_chunks(builder, material, records)
    return len(src_c), sum(s.index_count // 3 for s in new_subs), new_subs


def append_panel_backfaces(
    dmg,
    builder,
    panel_subs: dict[tuple, list],
    *,
    mask: int,
    exterior: bool = False,
    textures=None,
    exclude_sub_uids: frozenset[bytes] | set[bytes] = frozenset(),
) -> dict[str, int]:
    """Append inward-facing `GLOBAL_Chassis_Simple` back-faces for unbacked single-sided
    triangles on detachable exterior body panels (`BACKING_ROLES`).

    Safely returns `{}` for mock/partial `DamagePlan` objects or unsupported masks.
    """
    if mask not in VALID_MASKS:
        return {}
    material = TRIM_LOD1 if exterior else TRIM
    layout = getattr(builder, "layout", None)
    panels = getattr(dmg, "panels", None)
    if (
        not isinstance(layout, dict)
        or material not in layout
        or not isinstance(getattr(builder, "buffers", None), dict)
        or getattr(builder, "indices", None) is None
        or not isinstance(panels, dict)
        or not isinstance(panel_subs, dict)
    ):
        return {}

    allowed_mats = _eligible_materials(textures)
    total_src = total_emitted = panels_backed = 0
    for pair in sorted(panel_subs):
        panel = panels.get(pair)
        if panel is None or getattr(panel, "role", None) not in BACKING_ROLES or not panel_subs[pair]:
            continue
        n_src, n_new, new_subs = _back_one_panel(builder, panel_subs[pair], material, allowed_mats, exclude_sub_uids)
        total_src += n_src
        if new_subs:
            panel_subs[pair].extend(new_subs)
            total_emitted += n_new
            panels_backed += 1

    counts = {"panels": panels_backed, "source_tris": total_src, "emitted_tris": total_emitted}
    rep = getattr(dmg, "report", None)
    if isinstance(rep, dict):
        rep.setdefault("panel_backing", {})[str(mask)] = counts
    return counts
