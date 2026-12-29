"""add_geometry: Forza sections into a Builder at one LOD."""

from __future__ import annotations

import math

from dsfforza.convert.forza2dsf.builder import ROLE_OF, SHARED, Builder, NewSub
from dsfforza.convert.forza2dsf.materials import (
    CHROME,
    GLASS,
    PAINT,
    PAINT_UV,
    PLATE_TECHNIQUE,
    POSITION_SCALE,
    TRIM,
    TRIM_UV,
    chrome_uv,
    material_for,
)
from dsfforza.convert.forza2dsf.vertices import (
    DEFAULT_AO,
    FORZA_AO_FULL,
    GLASS_RECT,
    INTERIOR_GLASS_RECT,
    RIGID,
    SKY_FLOOR,
    SKY_RANGE,
    Placement,
    _pool_has_ao,
    body_skies,
    encode_vertices_batch,
    glass_link,
    vertex_sky,
)
from dsfforza.convert.forza2dsf.wheels import (
    TYRE_RING_UV,
    TYRE_TREAD_UV,
    WHEEL_BLUR_ALWAYS,
    WHEEL_BLUR_FADE_IN,
    WHEEL_BLUR_FADE_OUT,
    WHEEL_BLUR_SECTION,
    WHEEL_UV,
    TyreMap,
    is_blur_disc,
    is_rotor,
    wheel_blur_skies,
    wheel_lod,
    wheel_material,
    wheel_role,
    wheel_skies,
)


def build_glass_slots(sections, lod: int, place: Placement, *, textures=None, shared: dict | None = None):
    """Build glass.SlotMapper once over all glass subsections of `sections` at `lod`."""
    from dsfforza.convert import glass

    textured = textures is not None
    shared = SHARED if shared is None else shared
    glass_materials = {GLASS} | ({shared["glass"]} if shared.get("glass") else set())
    slots = glass.SlotMapper()
    p_point = place.point
    for section in sections:
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            if textured:
                material = textures.material(section, sub, shared)
            else:
                material = material_for(sub.material)
                material = shared.get(ROLE_OF[material], material) if material in ROLE_OF else material
            if material in glass_materials:
                from dsfforza.formats import carbin

                t_arr = carbin.sub_tri_array(sub)
                if not len(t_arr):
                    continue
                pos = carbin.pool_arrays(section.vertices_for(sub))[0]
                p_fn = getattr(place, "points_array", None)
                pts_all = (
                    p_fn(pos)[t_arr].tolist()
                    if p_fn is not None
                    else [[p_point(p) for p in tri] for tri in pos[t_arr].tolist()]
                )
                for tri_pts in pts_all:
                    slots.add(section.name, tri_pts, sub.material)
    return slots


def _first_seen_unique(arr, n_bound: int | None = None):
    """Unique values of 1-D integer array in exact first-occurrence order, plus their first indices."""
    import numpy as np

    n = len(arr)
    if n == 0:
        empty = np.empty(0, dtype=arr.dtype)
        return empty, np.empty(0, dtype=np.intp)
    if n_bound is not None and n_bound > 0 and n_bound <= max(4096, 4 * n):
        first_of = np.full(n_bound, -1, dtype=np.int32)
        first_of[arr[::-1]] = np.arange(n - 1, -1, -1, dtype=np.int32)
        first_pos = np.flatnonzero(first_of[arr] == np.arange(n, dtype=np.int32))
        return arr[first_pos], first_pos
    u, first = np.unique(arr, return_index=True)
    order = np.argsort(first)
    return u[order], first[order]


def _pack_s9_bytes(s9_list: list[bytes]):
    """List of 4-byte s9 tags -> (K,) numpy V4 array."""
    import numpy as np

    return np.frombuffer(b"".join(s9_list), dtype="V4", count=len(s9_list))


def _resolve_sub_s9(sub, k_arr, base_s9: bytes, lamps):
    """Return (s9_ids_or_None, s9_table_list) for `sub`'s triangles `k_arr`."""
    import numpy as np

    if lamps is None:
        return None, [base_s9]
    sub_map = lamps.sub_light_map(sub)
    if not sub_map:
        return None, [base_s9]
    s9_table = [base_s9]
    byte_to_idx: dict[int, int] = {0: 0}
    ids = np.empty(len(k_arr), dtype=np.int32)
    b01, b3 = base_s9[:2], base_s9[3:]
    sub_map_get = sub_map.get
    b_get = byte_to_idx.get
    for idx_t, k in enumerate(k_arr.tolist()):
        b = sub_map_get(k, 0)
        si = b_get(b)
        if si is None:
            si = len(s9_table)
            byte_to_idx[b] = si
            s9_table.append(b01 + bytes([b]) + b3)
        ids[idx_t] = si
    if len(s9_table) == 1:
        return None, s9_table
    return ids, s9_table


def _remap_uniform_sub(flat_i, n_pool: int, rkey, batch_remap: dict, cur_verts: int, *, merge: bool):
    """Assign/lookup vertex indices for a subsection with a single (tag, s9). Returns (out_idx, new_i, first_pos) or None."""
    import numpy as np

    from dsfforza import _accel

    remap_arr = batch_remap.get(rkey)
    max_verts = (0xFFFF - 3) if merge else -1
    if remap_arr is None:
        fresh = np.full(n_pool, -1, dtype=np.int32)
        fast = _accel.remap_indices_i32(fresh, flat_i, cur_verts, max_verts)
        if fast is not None:
            if fast == -3:
                return None
            batch_remap[rkey] = fresh
            return fast
        new_i, first_pos = _first_seen_unique(flat_i, n_pool)
        if merge and cur_verts + len(new_i) > 0xFFFF - 3:
            return None
        fresh[new_i] = np.arange(cur_verts, cur_verts + len(new_i), dtype=np.int32)
        batch_remap[rkey] = fresh
        return fresh[flat_i], new_i, first_pos
    fast = _accel.remap_indices_i32(remap_arr, flat_i, cur_verts, max_verts)
    if fast is not None:
        return None if fast == -3 else fast
    missing_pos = np.flatnonzero(remap_arr[flat_i] < 0)
    if len(missing_pos):
        new_i, rel_first = _first_seen_unique(flat_i[missing_pos], n_pool)
        first_pos = missing_pos[rel_first]
        if merge and cur_verts + len(new_i) > 0xFFFF - 3:
            return None
        remap_arr[new_i] = np.arange(cur_verts, cur_verts + len(new_i), dtype=np.int32)
    else:
        new_i = np.empty(0, dtype=np.int32)
        first_pos = new_i
    return remap_arr[flat_i], new_i, first_pos


def _remap_multi_sub_accel(
    flat_i,
    tri_gid,
    n_pool: int,
    sub_key,
    tag_table,
    s9_table,
    batch_remap: dict,
    cur_verts: int,
    max_verts: int,
):
    import numpy as np

    from dsfforza import _accel

    n_s9 = len(s9_table)
    n_gids = len(tag_table) * n_s9
    used_gids = np.unique(tri_gid).tolist()
    gid_remaps_list: list[np.ndarray] = []
    if len(used_gids) == n_gids:
        for gid in range(n_gids):
            ti, si = divmod(gid, n_s9)
            rkey = (sub_key, tag_table[ti], s9_table[si])
            arr = batch_remap.get(rkey)
            if arr is None:
                arr = np.full(n_pool, -1, dtype=np.int32)
                batch_remap[rkey] = arr
            gid_remaps_list.append(arr)
        q_gid = tri_gid
    else:
        gid_remap_lut = np.empty(n_gids, dtype=np.int32)
        for dense_i, gid in enumerate(used_gids):
            gid_remap_lut[gid] = dense_i
            ti, si = divmod(gid, n_s9)
            rkey = (sub_key, tag_table[ti], s9_table[si])
            arr = batch_remap.get(rkey)
            if arr is None:
                arr = np.full(n_pool, -1, dtype=np.int32)
                batch_remap[rkey] = arr
            gid_remaps_list.append(arr)
        q_gid = gid_remap_lut[tri_gid]
    fast = _accel.remap_sub_multi(gid_remaps_list, n_pool, flat_i, q_gid, cur_verts, max_verts)
    if fast == -3:
        return -3
    if fast is None:
        return None
    out_idx, new_i, first_pos, new_g = fast
    if not len(new_i):
        empty = np.empty(0, dtype=np.int32)
        return out_idx, empty, empty, None, False
    orig_g = new_g if len(used_gids) == n_gids else np.asarray(used_gids, dtype=np.int32)[new_g]
    new_s9 = _pack_s9_bytes(s9_table)[orig_g % n_s9]
    tag_not_none = np.array([t is not None and t != "decal" for t in tag_table], dtype=bool)[orig_g // n_s9]
    return out_idx, new_i, first_pos, new_s9, tag_not_none


def _remap_multi_sub(
    flat_i,
    n_pool: int,
    sub_key,
    tag_ids,
    tag_table,
    s9_ids,
    s9_table,
    batch_remap: dict,
    cur_verts: int,
    *,
    merge: bool,
):
    """Assign/lookup vertex indices for a subsection with multiple (tag, s9) groups."""
    import numpy as np

    from dsfforza import _accel

    n_s9 = len(s9_table)
    n_t = len(flat_i) // 3
    t_col = np.zeros(n_t, dtype=np.int32) if tag_ids is None else tag_ids
    s_col = np.zeros(n_t, dtype=np.int32) if s9_ids is None else s9_ids
    tri_gid = (t_col * n_s9 + s_col).astype(np.int32, copy=False)
    n_gids = len(tag_table) * n_s9
    max_verts = (0xFFFF - 3) if merge else -1
    if _accel.load() is not None and n_gids <= 64:
        ares = _remap_multi_sub_accel(
            flat_i, tri_gid, n_pool, sub_key, tag_table, s9_table, batch_remap, cur_verts, max_verts
        )
        if ares == -3:
            return None
        if ares is not None:
            return ares

    gid_flat = np.repeat(tri_gid, 3)
    used_gids = np.unique(tri_gid).tolist()
    out_idx = np.empty(len(flat_i), dtype=np.int32)
    missing_mask = np.zeros(len(flat_i), dtype=bool)
    gid_remaps: dict[int, np.ndarray] = {}
    for gid in used_gids:
        ti, si = divmod(gid, n_s9)
        rkey = (sub_key, tag_table[ti], s9_table[si])
        arr = batch_remap.get(rkey)
        if arr is None:
            arr = np.full(n_pool, -1, dtype=np.int32)
            batch_remap[rkey] = arr
        gid_remaps[gid] = arr
        sel = gid_flat == gid
        mapped = arr[flat_i[sel]]
        out_idx[sel] = mapped
        missing_mask[sel] = mapped < 0
    if not missing_mask.any():
        empty = np.empty(0, dtype=np.int32)
        return out_idx, empty, empty, None, False
    m_pos = np.flatnonzero(missing_mask)
    g_stride = int(max(used_gids)) + 1
    comp = flat_i[m_pos].astype(np.int64) * g_stride + gid_flat[m_pos]
    u_comp, rel_first = _first_seen_unique(comp)
    first_pos = m_pos[rel_first]
    if merge and cur_verts + len(u_comp) > 0xFFFF - 3:
        return None
    new_i = (u_comp // g_stride).astype(np.int32)
    new_g = (u_comp % g_stride).astype(np.int32)
    new_ids = np.arange(cur_verts, cur_verts + len(u_comp), dtype=np.int32)
    for gid in used_gids:
        gsel = new_g == gid
        if gsel.any():
            gid_remaps[gid][new_i[gsel]] = new_ids[gsel]
            sel = missing_mask & (gid_flat == gid)
            out_idx[sel] = gid_remaps[gid][flat_i[sel]]
    s9_v4 = _pack_s9_bytes(s9_table)
    new_s9 = s9_v4[new_g % n_s9]
    tag_not_none = np.array([t is not None and t != "decal" for t in tag_table], dtype=bool)[new_g // n_s9]
    return out_idx, new_i, first_pos, new_s9, tag_not_none


def _compute_uv0_uv1(
    p_uv0,
    p_uv1,
    new_i,
    first_pos,
    uv0_out,
    tag_not_none,
    x_off: float,
    x_scale: float,
    y_off: float,
    y_scale: float,
    *,
    shown,
    is_plate: bool,
    is_paint: bool,
    is_trim: bool,
    is_chrome: bool,
    paint_uv_val,
    grey_uv,
):
    import numpy as np

    n_new = len(new_i)
    uv1_arr = p_uv1[new_i]
    const_uv = (
        shown
        if shown is not None
        else (
            paint_uv_val
            if is_paint
            else (TRIM_UV if is_trim else (grey_uv if is_chrome else (uv0_out if isinstance(uv0_out, tuple) else None)))
        )
    )
    if is_plate and shown is None:
        return p_uv0[new_i], uv1_arr
    if const_uv is not None:
        uv0_arr = np.empty((n_new, 2), dtype=np.float64)
        uv0_arr[:, 0] = const_uv[0]
        uv0_arr[:, 1] = const_uv[1]
        if shown is None and not (is_paint or is_trim or is_chrome):
            if isinstance(tag_not_none, bool):
                if tag_not_none:
                    uv1_arr = uv0_arr
            elif tag_not_none.any():
                uv1_arr = np.where(tag_not_none[:, None], uv0_arr, uv1_arr)
        return uv0_arr, uv1_arr
    if uv0_out is not None:
        uv0_arr = uv0_out.reshape(-1, 2)[first_pos]
    else:
        su = p_uv0[new_i]
        uv0_arr = np.empty((n_new, 2), dtype=np.float64)
        uv0_arr[:, 0] = su[:, 0] * x_scale + x_off
        uv0_arr[:, 1] = su[:, 1] * y_scale + y_off
    if isinstance(tag_not_none, bool):
        if tag_not_none:
            uv1_arr = uv0_arr
    elif tag_not_none.any():
        uv1_arr = np.where(tag_not_none[:, None], uv0_arr, uv1_arr)
    return uv0_arr, uv1_arr


def _filter_only_ks(tris_idx, k_arr, only_ks, *, full_range: bool):
    """Filter `(tris_idx, k_arr)` to triangle indices in `only_ks`, preserving original order."""
    import numpy as np

    if isinstance(only_ks, np.ndarray):
        ok_arr = only_ks.astype(np.int64, copy=False)
    else:
        if not only_ks:
            return None, None
        ok_arr = np.fromiter(only_ks, dtype=np.int64, count=len(only_ks))
    if not len(ok_arr):
        return None, None
    if full_range:
        n_t = len(tris_idx)
        if len(ok_arr) > 1 and not bool((ok_arr[1:] > ok_arr[:-1]).all()):
            ok_arr = np.unique(ok_arr)
        if int(ok_arr[0]) < 0 or int(ok_arr[-1]) >= n_t:
            ok_arr = ok_arr[(ok_arr >= 0) & (ok_arr < n_t)]
            if not len(ok_arr):
                return None, None
        return tris_idx[ok_arr], ok_arr
    if (len(k_arr) <= 1 or bool((k_arr[1:] > k_arr[:-1]).all())) and (
        len(ok_arr) <= 1 or bool((ok_arr[1:] > ok_arr[:-1]).all())
    ):
        pos = np.searchsorted(k_arr, ok_arr)
        valid = pos < len(k_arr)
        if valid.any():
            p_v = pos[valid]
            hit = k_arr[p_v] == ok_arr[valid]
            if hit.any():
                sel = p_v[hit]
                return tris_idx[sel], k_arr[sel]
        return None, None
    mask = np.isin(k_arr, ok_arr)
    if not mask.any():
        return None, None
    return tris_idx[mask], k_arr[mask]


def _sub_tris_and_keys(sub, sub_tris: dict[int, object] | None, only_ks=None):
    import numpy as np

    if sub_tris is not None:
        tri_pairs = sub_tris.get(id(sub))
        if tri_pairs is None:
            return None, None
        if isinstance(tri_pairs, tuple) and len(tri_pairs) == 2 and hasattr(tri_pairs[0], "dtype"):
            k_arr, tris_idx = tri_pairs
            if not len(k_arr):
                return None, None
        else:
            if not tri_pairs:
                return None, None
            n_t = len(tri_pairs)
            k_arr = np.fromiter((p[0] for p in tri_pairs), dtype=np.int64, count=n_t)
            tris_idx = np.array([p[1] for p in tri_pairs], dtype=np.int32).reshape(n_t, 3)
        if only_ks is not None:
            return _filter_only_ks(tris_idx, k_arr, only_ks, full_range=False)
        return tris_idx, k_arr
    if hasattr(sub, "tri_array"):
        tris_idx = sub.tri_array()
    else:
        raw_tris = sub.triangles()
        tris_idx = np.asarray(raw_tris, dtype=np.int32).reshape(-1, 3) if raw_tris else np.empty((0, 3), dtype=np.int32)
    if not len(tris_idx):
        return None, None
    if only_ks is not None:
        return _filter_only_ks(tris_idx, None, only_ks, full_range=True)
    return tris_idx, np.arange(len(tris_idx), dtype=np.int64)


def _append_sub_attrs(
    chunks: list,
    pool,
    p_arrays: tuple,
    new_i,
    first_pos,
    uv0_out,
    new_s9,
    tag_not_none,
    sub,
    dy: float,
    dz: float,
    *,
    shown,
    is_paint: bool,
    is_trim: bool,
    is_chrome: bool,
    paint_uv_val,
    grey_uv,
    pool_skies: dict | None = None,
) -> None:
    import numpy as np

    p_pos, p_nrm, p_uv0, p_uv1, p_ao = p_arrays
    x_off, x_scale, y_off, y_scale = sub.uv_transform[:4]
    sp = p_pos[new_i]
    pos_arr = np.column_stack((-sp[:, 0], sp[:, 1] + dy, -sp[:, 2] + dz))
    sn = p_nrm[new_i]
    nrm_arr = np.column_stack((-sn[:, 0], sn[:, 1], -sn[:, 2]))
    uv0_arr, uv1_arr = _compute_uv0_uv1(
        p_uv0,
        p_uv1,
        new_i,
        first_pos,
        uv0_out,
        tag_not_none,
        x_off,
        x_scale,
        y_off,
        y_scale,
        shown=shown,
        is_plate=sub.material == PLATE_TECHNIQUE,
        is_paint=is_paint,
        is_trim=is_trim,
        is_chrome=is_chrome,
        paint_uv_val=paint_uv_val,
        grey_uv=grey_uv,
    )
    baked = pool_skies.get(id(pool)) if pool_skies is not None else None
    if baked is not None:
        sky_arr = baked[new_i]
    else:
        ao = (
            np.minimum(1.0, p_ao[new_i].astype(np.float64) / FORZA_AO_FULL)
            if (_pool_has_ao(pool) and p_ao is not None)
            else DEFAULT_AO
        )
        length = np.sqrt(nrm_arr[:, 0] ** 2 + nrm_arr[:, 1] ** 2 + nrm_arr[:, 2] ** 2)
        sky_arr = ao * (SKY_FLOOR + SKY_RANGE * ((1.0 + nrm_arr[:, 1] / np.where(length == 0.0, 1.0, length)) / 2.0))
    for dst, arr in zip(chunks[:6], (pos_arr, uv0_arr, uv1_arr, nrm_arr, new_s9, sky_arr)):
        dst.append(arr)


def _lookup_sky(pool_skies, skies, pool_id: int, idx: int, pool, normal, *, disc: dict | None = None) -> float:
    if disc is not None:
        return disc[(pool_id, idx)]  # wheel_blur_skies: the rim's sky ring by ring
    if skies is not None:
        hit = skies.get((pool_id, idx))
        if hit is not None:
            return hit
    if pool_skies is not None:
        arr = pool_skies.get(pool_id)
        if arr is not None:
            return float(arr[idx])
    return vertex_sky(pool[idx], pool, normal)


def _lookup_route(routes, sub):
    """Look up a decal/trim Route for `sub`, falling back to `_source_sub` for lazily-culled
    ChaseCabin copies (`cockpit.visibility.cull_sections`)."""
    if not routes:
        return None
    route = routes.get(id(sub))
    if route is None and (src := getattr(sub, "_source_sub", None)) is not None:
        route = routes.get(id(src))
    return route


def _append_angles(angles, sub, pool, indices, routes):
    from dsfforza.convert import trims

    if sub.material.lower() in trims.CARBON and _lookup_route(routes, sub) is not None:
        angles.append(trims.angles(pool, indices))


def _transform_pool_subset(p_pos, p_nrm, *, wheel: bool, wheel_fit, place):
    import numpy as np

    if wheel:
        cx, cy, cz = wheel_fit[2:5] if len(wheel_fit) >= 5 else (0.0, 0.0, 0.0)
        sx, sr = wheel_fit[0], wheel_fit[1]
        t_pos = np.empty_like(p_pos)
        t_pos[:, 0] = -(p_pos[:, 0] - cx) * sx
        t_pos[:, 1] = (p_pos[:, 1] - cy) * sr
        t_pos[:, 2] = -(p_pos[:, 2] - cz) * sr
        t_nrm = np.empty_like(p_nrm)
        t_nrm[:, 0] = -p_nrm[:, 0] / sx
        t_nrm[:, 1] = p_nrm[:, 1] / sr
        t_nrm[:, 2] = -p_nrm[:, 2] / sr
    else:
        p_fn = getattr(place, "points_array", None)
        t_pos = (
            p_fn(p_pos) if p_fn is not None else np.asarray([place.point(p) for p in p_pos.tolist()], dtype=np.float64)
        )
        t_nrm = np.empty_like(p_nrm)
        t_nrm[:, 0] = -p_nrm[:, 0]
        t_nrm[:, 1] = p_nrm[:, 1]
        t_nrm[:, 2] = -p_nrm[:, 2]
    return t_pos, t_nrm


def _get_pool_np_views(pool, pool_id: int, *, wheel: bool, wheel_fit, place, pool_skies, cache: dict):
    """Pure-NumPy transformed vertex arrays cached per `pool_id` (no `.tolist()` or `dict(zip)`)."""
    hit = cache.get(pool_id)
    if hit is not None:
        return hit
    from dsfforza.formats import carbin as _carbin

    p_pos_arr, p_nrm_arr, p_uv0_arr, p_uv1_arr, p_ao_arr = _carbin.pool_arrays(pool)
    has_ao = _pool_has_ao(pool) and p_ao_arr is not None
    sky_pool_arr = pool_skies.get(pool_id) if pool_skies is not None else None
    t_pos, t_nrm = _transform_pool_subset(p_pos_arr, p_nrm_arr, wheel=wheel, wheel_fit=wheel_fit, place=place)
    res = (t_pos, t_nrm, p_uv0_arr, p_uv1_arr, p_ao_arr if has_ao else None, sky_pool_arr)
    cache[pool_id] = res
    return res


def _get_sub_pool_views(pool, pool_id: int, sub, tri_pairs, *, wheel: bool, wheel_fit, place, pool_skies, cache: dict):
    t_pos, t_nrm, p_uv0_arr, p_uv1_arr, p_ao_arr, sky_pool_arr = _get_pool_np_views(
        pool, pool_id, wheel=wheel, wheel_fit=wheel_fit, place=place, pool_skies=pool_skies, cache=cache
    )
    import numpy as np

    from dsfforza.formats import carbin as _carbin

    n_pool = len(t_pos)
    n_tri = len(tri_pairs) if tri_pairs is not None else len(_carbin.sub_tri_array(sub))
    if n_pool > 512 and n_tri * 3 < n_pool // 4:
        if tri_pairs is not None:
            used_set = {i for _, tri in tri_pairs for i in tri}
            used_i = np.fromiter(used_set, dtype=np.intp, count=len(used_set))
        else:
            used_i = np.unique(_carbin.sub_tri_array(sub))
        if not len(used_i):
            return {}, {}, {}, {}, None, None
        u_l = used_i.tolist()
        t_pos_d = dict(zip(u_l, t_pos[used_i].tolist(), strict=True))
        t_nrm_d = dict(zip(u_l, t_nrm[used_i].tolist(), strict=True))
        p_uv0_d = dict(zip(u_l, p_uv0_arr[used_i].tolist(), strict=True))
        p_uv1_d = dict(zip(u_l, p_uv1_arr[used_i].tolist(), strict=True))
        ao_d = dict(zip(u_l, p_ao_arr[used_i].tolist(), strict=True)) if p_ao_arr is not None else None
        sky_d = dict(zip(u_l, sky_pool_arr[used_i].tolist(), strict=True)) if sky_pool_arr is not None else None
        return t_pos_d, t_nrm_d, p_uv0_d, p_uv1_d, ao_d, sky_d
    list_key = ("list", pool_id)
    lhit = cache.get(list_key)
    if lhit is not None:
        return lhit
    res = (
        t_pos.tolist(),
        t_nrm.tolist(),
        p_uv0_arr.tolist(),
        p_uv1_arr.tolist(),
        p_ao_arr.tolist() if p_ao_arr is not None else None,
        sky_pool_arr.tolist() if sky_pool_arr is not None else None,
    )
    cache[list_key] = res
    return res


def _dict_skies_to_pool_arrays(sky_dict: dict | None, sections, lod: int, wheel_fit) -> dict[int, object]:
    """Convert `{(pool_id, idx): sky}` dict into `{pool_id: float64[n_pool]}` with AO fallback."""
    if not sky_dict:
        return {}
    import numpy as np

    from dsfforza.formats import carbin as _carbin

    pools: dict[int, object] = {}
    for s in sections:
        for sub in s.subsections:
            if sub.lod == lod:
                pool = s.vertices_for(sub)
                pools.setdefault(id(pool), pool)
    by_pool: dict[int, tuple[list[int], list[float]]] = {}
    for (pid, idx), val in sky_dict.items():
        if pid in pools:
            entry = by_pool.get(pid)
            if entry is None:
                by_pool[pid] = ([idx], [val])
            else:
                entry[0].append(idx)
                entry[1].append(val)
    sx, sr = float(wheel_fit[0]), float(wheel_fit[1])
    out: dict[int, object] = {}
    for pid, (idxs, vals) in by_pool.items():
        pool = pools[pid]
        n_pool = len(pool)
        if len(idxs) == n_pool:
            arr = np.empty(n_pool, dtype=np.float64)
        else:
            _, p_nrm, _, _, p_ao = _carbin.pool_arrays(pool)
            nx = -p_nrm[:, 0] / sx
            ny = p_nrm[:, 1] / sr
            nz = -p_nrm[:, 2] / sr
            ao = (
                np.minimum(1.0, p_ao.astype(np.float64) / FORZA_AO_FULL)
                if (_pool_has_ao(pool) and p_ao is not None)
                else DEFAULT_AO
            )
            ln = np.sqrt(nx * nx + ny * ny + nz * nz)
            arr = ao * (SKY_FLOOR + SKY_RANGE * ((1.0 + ny / np.where(ln == 0.0, 1.0, ln)) / 2.0))
        arr[np.asarray(idxs, dtype=np.intp)] = np.asarray(vals, dtype=np.float64)
        out[pid] = arr
    return out


def _resolve_uv_encode_mode(
    uv0_out,
    tag_not_none,
    *,
    wheel: bool,
    disc: bool,
    do_tyre: bool,
    role: str | None,
    all_tag_none: bool,
    shown,
    is_plate: bool,
    is_paint: bool,
    is_trim: bool,
    is_chrome: bool,
    paint_uv_val,
    grey_uv,
    tyre_uv_corners,
):
    """Return `(uv0_mode, const_uv, uv0_corners, uv1_from_uv0_mode, uv1_from_uv0_mask)` for C++ encoder."""
    import numpy as np

    if wheel and all_tag_none:
        if disc:
            return 4, (0.0, 0.0), None, 0, None
        if do_tyre:
            return 2, (0.0, 0.0), tyre_uv_corners, 0, None
        return 1, WHEEL_UV[role], None, 0, None
    if shown is not None:
        return 1, shown, None, 0, None
    if is_plate:
        return 3, (0.0, 0.0), None, 0, None
    if is_paint:
        return 1, paint_uv_val, None, 0, None
    if is_trim:
        return 1, TRIM_UV, None, 0, None
    if is_chrome:
        return 1, grey_uv, None, 0, None
    if isinstance(tag_not_none, bool):
        uv1_mode, uv1_mask = (1 if tag_not_none else 0), None
    elif tag_not_none.any():
        uv1_mode, uv1_mask = 2, tag_not_none.astype(np.uint8, copy=False)
    else:
        uv1_mode, uv1_mask = 0, None
    if isinstance(uv0_out, tuple):
        return 1, uv0_out, None, uv1_mode, uv1_mask
    if uv0_out is not None:
        return 2, (0.0, 0.0), uv0_out, uv1_mode, uv1_mask
    return 0, (0.0, 0.0), None, uv1_mode, uv1_mask


def _store_angles(raw, angles):
    import numpy as np

    if not angles:
        return raw
    data = bytearray(raw)
    np.ndarray(len(data) // 32, "<f2", data, 30, strides=(32,))[:] = np.concatenate(angles)
    return data


def _emboss_tangents(sub, pool, indices):
    """Transform Forza-carbin-space `(T_c.xyz, h_dsf)` in `pool.quaternions` into DSF space."""
    import numpy as np

    if getattr(sub, "emboss", None) is None:
        return None
    quats = getattr(pool, "quaternions", None)
    if quats is None:
        return None
    arr = np.asarray(quats[indices], dtype=np.float32).copy()
    # Placement M_2 = diag(-1, +1, -1) (det = +1); handedness h_dsf stays unchanged.
    arr[:, 0] = -arr[:, 0]
    arr[:, 2] = -arr[:, 2]
    return arr


def _append_emboss_tangents(tangents, stride: int, sub, pool, indices) -> None:
    if stride == 32 and (tan := _emboss_tangents(sub, pool, indices)) is not None:
        tangents.append(tan)


def _store_tangents(raw, tangents):
    """Pack DSF-space `(T_dsf.xyz, h_dsf)` into stride-32 `s12` (TEXCOORD4, bytes 24..32)."""
    import numpy as np

    if not tangents:
        return raw
    data = bytearray(raw)
    merged = tangents[0] if len(tangents) == 1 else np.concatenate(tangents, axis=0)
    if len(merged) != len(data) // 32:
        raise ValueError(f"emboss tangent count {len(merged)} != vertex count {len(data) // 32}")
    np.ndarray((len(data) // 32, 4), "<f2", data, 24, strides=(32, 2))[:] = merged
    return bytes(data)


def _compute_tyre_uvs_fast(p_pos, tris_idx, wheel_fit, tyre_map):
    import numpy as np

    from dsfforza import _accel

    sx, sr = float(wheel_fit[0]), float(wheel_fit[1])
    cx, cy, cz = wheel_fit[2:5] if len(wheel_fit) >= 5 else (0.0, 0.0, 0.0)
    raw_t = p_pos[tris_idx]
    w_tris = np.empty_like(raw_t)
    w_tris[:, :, 0] = -(raw_t[:, :, 0] - cx) * sx
    w_tris[:, :, 1] = (raw_t[:, :, 1] - cy) * sr
    w_tris[:, :, 2] = -(raw_t[:, :, 2] - cz) * sr
    return _accel.tyre_uvs(
        w_tris,
        tyre_map.r_in,
        tyre_map.r_out,
        tyre_map.x_min,
        tyre_map.x_max,
        tyre_map.tread_edges,
        tyre_map.side_edges,
        TYRE_TREAD_UV,
        TYRE_RING_UV,
    )


def _remap_sub_dispatch(
    flat_i,
    n_pool: int,
    sub_key,
    tag_ids,
    tag_table,
    s9_ids,
    s9_table,
    tyre_qkeys,
    batch_remap: dict,
    cur_verts: int,
    max_verts: int,
    *,
    single_use: bool,
    use_fused_c: bool,
    merge: bool,
):
    import numpy as np

    from dsfforza import _accel

    if single_use:
        if tag_ids is None and s9_ids is None:
            lres = _accel.remap_sub_local(flat_i, n_pool, cur_verts, max_verts, corner_key=tyre_qkeys)
            if lres == -3 or lres is None:
                return None
            out_idx, new_i, first_pos, _ = lres
            new_s9_idx = None
            tag_not_none: object = tag_table[0] is not None and tag_table[0] != "decal"
        else:
            n_s9 = len(s9_table)
            n_t = len(flat_i) // 3
            t_col = np.zeros(n_t, dtype=np.int32) if tag_ids is None else tag_ids
            s_col = np.zeros(n_t, dtype=np.int32) if s9_ids is None else s9_ids
            tri_gid = (t_col * n_s9 + s_col).astype(np.int32, copy=False)
            lres = _accel.remap_sub_local(flat_i, n_pool, cur_verts, max_verts, tri_gid=tri_gid, corner_key=tyre_qkeys)
            if lres == -3 or lres is None:
                return None
            out_idx, new_i, first_pos, new_g = lres
            new_s9_idx = (new_g % n_s9).astype(np.int32, copy=False)
            tag_not_none = np.array([t is not None and t != "decal" for t in tag_table], dtype=bool)[new_g // n_s9]
        return out_idx, new_i, first_pos, None, new_s9_idx, tag_not_none
    if tag_ids is None and s9_ids is None:
        res = _remap_uniform_sub(
            flat_i, n_pool, (sub_key, tag_table[0], s9_table[0]), batch_remap, cur_verts, merge=merge
        )
        if res is None:
            return None
        out_idx, new_i, first_pos = res
        new_s9 = None if use_fused_c else np.full(len(new_i), np.frombuffer(s9_table[0], dtype="V4")[0], dtype="V4")
        return out_idx, new_i, first_pos, new_s9, None, (tag_table[0] is not None and tag_table[0] != "decal")
    res = _remap_multi_sub(
        flat_i, n_pool, sub_key, tag_ids, tag_table, s9_ids, s9_table, batch_remap, cur_verts, merge=merge
    )
    if res is None:
        return None
    out_idx, new_i, first_pos, new_s9, tag_not_none = res
    new_s9_idx = None
    if use_fused_c and len(new_i) and len(s9_table) > 1:
        s9_u32 = new_s9.view(np.uint32)
        tbl_u32 = _pack_s9_bytes(s9_table).view(np.uint32)
        new_s9_idx = np.zeros(len(new_i), dtype=np.int32)
        for si_k in range(1, len(s9_table)):
            new_s9_idx[s9_u32 == tbl_u32[si_k]] = si_k
    return out_idx, new_i, first_pos, new_s9, new_s9_idx, tag_not_none


def _encode_sub_fused(
    stride: int,
    pool,
    p_arrays: tuple,
    new_i,
    first_pos,
    uv0_out,
    tag_not_none,
    s9_table: list[bytes],
    new_s9_idx,
    sub,
    place: Placement,
    route,
    *,
    wheel: bool,
    disc: bool,
    do_tyre: bool,
    role: str | None,
    all_tag_none: bool,
    shown,
    is_paint: bool,
    is_trim: bool,
    is_chrome: bool,
    paint_uv_val,
    grey_uv,
    tyre_uv_corners,
    wheel_fit: tuple,
    pool_skies: dict | None,
    disc_pool_skies: dict | None,
) -> bytes | None:
    from dsfforza import _accel

    p_pos, p_nrm, p_uv0, p_uv1, p_ao = p_arrays
    ao_arg = p_ao if (_pool_has_ao(pool) and p_ao is not None) else None
    sky_src = disc_pool_skies if disc else pool_skies
    baked_arg = sky_src.get(id(pool)) if sky_src is not None else None
    uv0_mode, const_uv, uvc_arg, uv1_mode, uv1_mask = _resolve_uv_encode_mode(
        uv0_out,
        False if route else tag_not_none,
        wheel=wheel,
        disc=disc,
        do_tyre=do_tyre,
        role=role,
        all_tag_none=all_tag_none,
        shown=shown,
        is_plate=sub.material == PLATE_TECHNIQUE,
        is_paint=is_paint,
        is_trim=is_trim,
        is_chrome=is_chrome,
        paint_uv_val=paint_uv_val,
        grey_uv=grey_uv,
        tyre_uv_corners=tyre_uv_corners,
    )
    ang_arg = None
    if stride == 32 and route is not None:
        from dsfforza.convert import trims

        if sub.material.lower() in trims.CARBON:
            ang_arg = trims.angles(pool, new_i)
    enc = _accel.encode_sub_vertices(
        stride,
        p_pos,
        p_nrm,
        p_uv0,
        p_uv1,
        ao_arg,
        baked_arg,
        new_i,
        first_pos,
        wheel_mode=wheel,
        dy=place.dy,
        dz=place.dz,
        wheel_fit=wheel_fit,
        uv0_mode=uv0_mode,
        uv_xform=sub.uv_transform[:4],
        const_uv=const_uv,
        uv0_corners=uvc_arg,
        uv1_from_uv0_mode=uv1_mode,
        uv1_from_uv0_mask=uv1_mask,
        s9_table_bytes=b"".join(s9_table),
        s9_idx=new_s9_idx,
        angles=ang_arg,
        position_scale=POSITION_SCALE,
        default_ao=DEFAULT_AO,
        forza_ao_full=FORZA_AO_FULL,
        sky_floor=SKY_FLOOR,
        sky_range=SKY_RANGE,
    )
    if enc is not None and stride == 32 and (tan := _emboss_tangents(sub, pool, new_i)) is not None:
        return _store_tangents(enc, [tan])
    return enc


def _prepare_fast_items(
    items: list,
    sub_tris: dict[int, list] | None,
    routes,
    *,
    wheel: bool,
    is_chrome: bool,
    exposed: bool,
) -> tuple[list[tuple], dict[tuple, int]]:
    sub_key_counts: dict[tuple, int] = {}
    item_meta: list[tuple] = []
    for item in items:
        section, sub = item[0], item[1]
        tris_idx, k_arr = _sub_tris_and_keys(sub, sub_tris, item[2] if len(item) > 2 else None)
        if tris_idx is None:
            continue
        pool = section.vertices_for(sub)
        x_off, x_scale, y_off, y_scale = sub.uv_transform[:4]
        role = wheel_role(sub.material) if wheel else None
        grey_uv = chrome_uv(sub.material) if is_chrome else None
        shown = getattr(sub, "exposed_uv", None) if (exposed and not wheel) else None
        route = _lookup_route(routes, sub)
        sub_key = (id(pool), x_off, x_scale, y_off, y_scale, role, shown, grey_uv, route.origin if route else None)
        sub_key_counts[sub_key] = sub_key_counts.get(sub_key, 0) + 1
        item_meta.append((section, sub, tris_idx, k_arr, pool, role, grey_uv, shown, route, sub_key))
    return item_meta, sub_key_counts


def _resolve_sub_uv_and_tyre(
    section,
    sub,
    tris_idx,
    k_arr,
    p_arrays: tuple,
    role: str | None,
    sub_uv_batch_fn,
    wheel_fit: tuple,
    tyre_map,
    *,
    textured: bool,
    wheel: bool,
    single_use: bool,
):
    if textured and not (wheel and is_rotor(sub)):
        if sub_uv_batch_fn is None:
            return None
        uv_res = sub_uv_batch_fn(section, sub, k_arr, p_arrays[2][tris_idx])
        if uv_res is None:
            return None
        keep_mask, uv0_out, tag_ids, tag_table = uv_res
        if keep_mask is not None:
            if not keep_mask.any():
                return "empty"
            tris_idx, k_arr = tris_idx[keep_mask], k_arr[keep_mask]
    else:
        uv0_out, tag_ids, tag_table = None, None, (None,)
    all_tag_none = len(tag_table) == 1 and tag_table[0] is None
    if wheel and not all_tag_none and (None in tag_table):
        return None
    do_tyre = wheel and tyre_map is not None and role == "tyre"
    tyre_uv_corners = tyre_qkeys = None
    if do_tyre and all_tag_none:
        if not single_use:
            return None
        tuv = _compute_tyre_uvs_fast(p_arrays[0], tris_idx, wheel_fit, tyre_map)
        if tuv is None:
            return None
        tyre_uv_corners, tyre_qkeys = tuv
    return tris_idx, k_arr, uv0_out, tag_ids, tag_table, all_tag_none, do_tyre, tyre_uv_corners, tyre_qkeys


def _resolve_base_s9(section, sub, skin: dict[str, bytes], *, disc: bool, fade_rim: bool, role, route) -> bytes:
    if disc:
        return WHEEL_BLUR_ALWAYS if getattr(sub, "always", False) else WHEEL_BLUR_FADE_IN
    if fade_rim and not is_rotor(sub) and role != "tyre" and route is None:
        return WHEEL_BLUR_FADE_OUT
    return skin.get(section.name, RIGID)


def _try_add_material_fast(
    builder: Builder,
    material: bytes,
    stride: int,
    items: list,
    place: Placement,
    *,
    merge: bool,
    textured: bool,
    sub_uv_batch_fn,
    routes,
    skin: dict[str, bytes],
    lamps,
    exposed: bool,
    sub_tris: dict[int, list] | None,
    is_paint: bool,
    is_trim: bool,
    is_chrome: bool,
    paint_uv_val: tuple[float, float],
    pool_skies: dict | None = None,
    wheel: bool = False,
    wheel_fit: tuple = (1.0, 1.0),
    tyre_map=None,
    disc_pool_skies: dict | None = None,
    fade_rim: bool = False,
) -> list[NewSub] | None:
    """Vectorized / fused-C++ fast path for add_geometry on non-glass, non-keep batches.
    Returns list[NewSub] on success, or None to fall back to the per-triangle loop."""
    import numpy as np

    from dsfforza import _accel
    from dsfforza.formats.carbin import pool_arrays

    use_fused_c = _accel.load() is not None and stride in (32, 28, 20)
    if wheel and not use_fused_c:
        return None
    item_meta, sub_key_counts = _prepare_fast_items(
        items, sub_tris, routes, wheel=wheel, is_chrome=is_chrome, exposed=exposed
    )
    chunks: list[list[np.ndarray]] = [[] for _ in range(7)]
    raw_chunks: list[bytes] = []
    idx_chunks: list[np.ndarray] = []
    pending = []
    batch_remap: dict[tuple, np.ndarray] = {}
    cur_verts = 0
    tangent_angles = []
    emboss_tangents = []
    max_verts = (0xFFFF - 3) if merge else -1

    for section, sub, tris_idx, k_arr, pool, role, grey_uv, shown, route, sub_key in item_meta:
        p_arrays = pool_arrays(pool)
        disc = wheel and is_blur_disc(sub)
        base_s9 = _resolve_base_s9(section, sub, skin, disc=disc, fade_rim=fade_rim, role=role, route=route)
        single_use = sub_key_counts[sub_key] == 1 and use_fused_c
        ut = _resolve_sub_uv_and_tyre(
            section,
            sub,
            tris_idx,
            k_arr,
            p_arrays,
            role,
            sub_uv_batch_fn,
            wheel_fit,
            tyre_map,
            textured=textured,
            wheel=wheel,
            single_use=single_use,
        )
        if ut is None:
            return None
        if ut == "empty":
            continue
        tris_idx, k_arr, uv0_out, tag_ids, tag_table, all_tag_none, do_tyre, tyre_uv_corners, tyre_qkeys = ut
        s9_ids, s9_table = (None, [base_s9]) if wheel else _resolve_sub_s9(sub, k_arr, base_s9, lamps)
        rres = _remap_sub_dispatch(
            tris_idx.reshape(-1),
            len(pool),
            sub_key,
            tag_ids,
            tag_table,
            s9_ids,
            s9_table,
            tyre_qkeys,
            batch_remap,
            cur_verts,
            max_verts,
            single_use=single_use,
            use_fused_c=use_fused_c,
            merge=merge,
        )
        if rres is None:
            return None
        out_idx, new_i, first_pos, new_s9, new_s9_idx, tag_not_none = rres
        if trace := getattr(sub, "dial_trace", None):
            prior = idx_chunks if use_fused_c else chunks[6]
            start = len(builder.indices) + sum(chunk.size for chunk in prior)
            pending.append(trace(pool, start, tris_idx, out_idx))
        if use_fused_c:
            idx_chunks.append(out_idx)
            if len(new_i):
                cur_verts += len(new_i)
                enc = _encode_sub_fused(
                    stride,
                    pool,
                    p_arrays,
                    new_i,
                    first_pos,
                    uv0_out,
                    tag_not_none,
                    s9_table,
                    new_s9_idx,
                    sub,
                    place,
                    route,
                    wheel=wheel,
                    disc=disc,
                    do_tyre=do_tyre,
                    role=role,
                    all_tag_none=all_tag_none,
                    shown=shown,
                    is_paint=is_paint,
                    is_trim=is_trim,
                    is_chrome=is_chrome,
                    paint_uv_val=paint_uv_val,
                    grey_uv=grey_uv,
                    tyre_uv_corners=tyre_uv_corners,
                    wheel_fit=wheel_fit,
                    pool_skies=pool_skies,
                    disc_pool_skies=disc_pool_skies,
                )
                if enc is None:
                    return None
                raw_chunks.append(enc)
        else:
            chunks[6].append(out_idx)
            if len(new_i):
                cur_verts += len(new_i)
                _append_angles(tangent_angles, sub, pool, new_i, routes)
                _append_emboss_tangents(emboss_tangents, stride, sub, pool, new_i)
                _append_sub_attrs(
                    chunks,
                    pool,
                    p_arrays,
                    new_i,
                    first_pos,
                    uv0_out,
                    new_s9,
                    False if route else tag_not_none,
                    sub,
                    place.dy,
                    place.dz,
                    shown=shown,
                    is_paint=is_paint,
                    is_trim=is_trim,
                    is_chrome=is_chrome,
                    paint_uv_val=paint_uv_val,
                    grey_uv=grey_uv,
                    pool_skies=pool_skies,
                )

    if cur_verts > 0xFFFF:
        raise ValueError(f"{items[0][0].name}: {cur_verts} vertices in one submodel")
    # If any fast remap failed the slow path will collect its own trace.
    builder.dial_trace.extend(pending)
    if use_fused_c:
        if not idx_chunks:
            return []
        raw = raw_chunks[0] if len(raw_chunks) == 1 else b"".join(raw_chunks)
        flat_all = idx_chunks[0] if len(idx_chunks) == 1 else np.concatenate(idx_chunks, axis=0)
        return [builder.add_flat(material, raw, flat_all.tolist())]
    if not chunks[6]:
        return []
    merged = [c[0] if len(c) == 1 else np.concatenate(c, axis=0) for c in chunks]
    raw = _store_tangents(
        _store_angles(
            encode_vertices_batch(stride, merged[0], merged[1], merged[2], merged[3], merged[4], merged[5]),
            tangent_angles,
        ),
        emboss_tangents,
    )
    return [builder.add_flat(material, raw, merged[6].tolist())]


def _lookup_fast_sky(
    idx_i: int, nrm_i: tuple[float, float, float], pool_id: int, sky_disc, skies, sky_pool_l, ao_l
) -> float:
    if sky_disc is not None:
        return sky_disc[(pool_id, idx_i)]
    if skies is not None:
        hit = skies.get((pool_id, idx_i))
        if hit is not None:
            return hit
    if sky_pool_l is not None:
        return sky_pool_l[idx_i]
    ao_v = min(1.0, ao_l[idx_i] / FORZA_AO_FULL) if ao_l is not None else DEFAULT_AO
    nx, ny, nz = nrm_i
    ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
    return ao_v * (SKY_FLOOR + SKY_RANGE * ((1.0 + ny / ln) / 2.0))


def add_geometry(
    builder: Builder,
    sections,
    lod: int,
    place: Placement,
    wheel: bool,
    textures=None,
    merge: bool = False,
    shared: dict | None = None,
    skin: dict[str, bytes] | None = None,
    glass_links: dict | None = None,
    glass_rect: tuple[float, float, float, float] = GLASS_RECT,
    lamps=None,
    keep=None,
    wheel_fit: tuple[float, float] = (1.0, 1.0),
    exposed: bool = False,
    host_glass=None,
    *,
    sub_tris: dict[int, list] | None = None,
    glass_slots=None,
    wheel_arches=None,
    wheel_source_sections=None,
    sky_map: dict | None = None,
) -> list[NewSub]:
    """Add every subsection of `sections` at Forza `lod`, one DSF submodel per
    (section, material), and return the submodels.

    wheel: the sections are the Forza wheel model: turned into DSF's wheel frame
    (wheel_point, scaled by wheel_fit), Forza's blur sections left out (wheel_blur_section's
    disc, among the sections, fades in instead). `lod` goes through
    wheel_lod; the tyre is on the shared tyre material, unwrapped onto the vanilla
    tread strip and sidewall ring (TyreMap). Rims sample the car's wheel texture
    through `textures` (planned with the wheel, wheel_material), else they are on
    the shared tyre material with a swatch per wheel_role.

    textures: a dsf_materials.Binding (see dsf_materials.prepare). Lamps,
    badges and interior then use the entry's Chassis/Lights materials with UVs
    in the converted atlas, other parts DSF's shared materials by
    forza_materials role, and paint points at the atlas's plain texel.
    merge: one submodel per material across all sections (split at 64K
    vertices), for fewer render objects when the sections share a MODL part.
    shared: role -> material UID map instead of SHARED (the interior entry
    uses its host's own paint and glass). skin: section name -> vertex
    semantic 9 bytes (`encode_vertices_batch`), e.g. the steering wheel's hierarchy node.
    glass_links: {"front": s9, "rear": s9} (host_glass_links): windscreen and
    rear-window triangles are bound to the host's glass-panel records like
    vanilla glass, instead of the chassis. glass_rect: GLASS_RECT (default) maps
    each window onto its slot of the glass texture (glass.SlotMapper);
    INTERIOR_GLASS_RECT (the interior entry) lays each window out like vanilla
    interior glass (glass.InteriorGlass; per-window report in
    builder.interior_glass), with the cracks and shards of the vanilla windows
    they match (host_glass: glass.donor_library)."""
    textured = textures is not None
    tyre_map = skies = pool_skies = disc_skies = None
    if wheel:
        lod = wheel_lod(sections, lod)
        rims = [s for s in sections if s.name != WHEEL_BLUR_SECTION]
        skies = wheel_skies(rims, lod, wheel_fit, arches=wheel_arches)
        import numpy as np

        from dsfforza.formats import carbin as _carbin

        cx, cy, cz = wheel_fit[2:5] if len(wheel_fit) >= 5 else (0.0, 0.0, 0.0)
        sx, sr = wheel_fit[0], wheel_fit[1]
        tyre_chunks = []
        for s in sections:
            for sub in s.subsections:
                if sub.lod == lod and wheel_role(sub.material) == "tyre":
                    t_arr = _carbin.sub_tri_array(sub)
                    if not len(t_arr):
                        continue
                    p_raw = _carbin.pool_arrays(s.vertices_for(sub))[0]
                    wp = np.empty_like(p_raw)
                    wp[:, 0] = -(p_raw[:, 0] - cx) * sx
                    wp[:, 1] = (p_raw[:, 1] - cy) * sr
                    wp[:, 2] = -(p_raw[:, 2] - cz) * sr
                    tyre_chunks.append(wp[t_arr])
        tyre_tris = np.concatenate(tyre_chunks, axis=0).tolist() if tyre_chunks else []
        tyre_map = TyreMap.build(tyre_tris)
    else:
        pool_skies = body_skies(sections, lod) if sky_map is None else sky_map
    shared = SHARED if shared is None else shared
    has_blur_disc = wheel and any(is_blur_disc(sub) and sub.lod == lod for s in sections for sub in s.subsections)
    if has_blur_disc:
        # The blur disc's sky: the rim's, ring by ring (wheel_blur_skies), as drawn here.
        # For an always-visible lower-LOD disc, `wheel_source_sections(source)` supplies the
        # source sharp-rim LOD's sections (including its axle-specific brake rotor) even when
        # the destination LOD omits the rotor.
        sky_at = {lod: skies}

        def source_sections(at: int) -> list:
            return sections if at == lod or wheel_source_sections is None else wheel_source_sections(at)

        def skies_at(at: int) -> dict:
            if at not in sky_at:
                src_rims = [s for s in source_sections(at) if s.name != WHEEL_BLUR_SECTION]
                sky_at[at] = wheel_skies(src_rims, at, wheel_fit, arches=wheel_arches)
            return sky_at[at]

        disc_skies = wheel_blur_skies(
            sections,
            lod,
            skies_at,
            lambda s, u: wheel_material(textures, s, u, shared) is not None,
            albedo=getattr(getattr(textures, "texturing", None), "wheel_albedo", None),
            sections_at=source_sections,
        )
    glass_materials = {GLASS} | ({shared["glass"]} if shared.get("glass") else set())
    skin = skin or {}
    batches: list[dict[bytes, list]] = []  # per batch: material -> [(section, sub, only_ks_or_None)]
    tri_mat_fn = getattr(textures, "sub_tri_materials", None) if (textured and not wheel) else None
    for section in sections:
        if not merge or not batches:
            batches.append({})
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            if wheel:
                material = wheel_material(textures, section, sub, shared)
            elif textured:
                material = textures.material(section, sub, shared)
            else:
                material = material_for(sub.material)
                material = shared.get(ROLE_OF[material], material) if material in ROLE_OF else material
            if material is None:
                continue
            if tri_mat_fn is not None:
                sub_sel = sub_tris.get(id(sub)) if sub_tris is not None else None
                if isinstance(sub_sel, tuple) and len(sub_sel) == 2 and hasattr(sub_sel[0], "dtype"):
                    sub_ks_arg = sub_sel[0]
                elif sub_sel is not None:
                    sub_ks_arg = [k for k, _ in sub_sel]
                else:
                    sub_ks_arg = None
                by_target = tri_mat_fn(section, sub, material, lamps, sub_ks_arg)
            else:
                by_target = None
            if by_target:
                if len(by_target) == 1:
                    only_target = next(iter(by_target))
                    batches[-1].setdefault(only_target, []).append((section, sub, None))
                else:
                    for target, ks in by_target.items():
                        batches[-1].setdefault(target, []).append((section, sub, ks))
            else:
                batches[-1].setdefault(material, []).append((section, sub, None))
    # Exterior/full glass: each window mapped by its own shape onto its panel
    # slot of the glass texture (src/dsfforza/convert/glass.py), from all of the section's
    # glass triangles, so per-panel calls (keep) agree on the mapping.
    slots = glass_slots
    if slots is None and not wheel and glass_rect == GLASS_RECT:
        from dsfforza.convert import glass
        from dsfforza.formats import carbin as _carbin

        slots = glass.SlotMapper()
        p_fn_slot = getattr(place, "points_array", None)
        for groups in batches:
            for material, items in groups.items():
                if material in glass_materials:
                    for section, sub, _ in items:
                        t_arr = _carbin.sub_tri_array(sub)
                        if not len(t_arr):
                            continue
                        pos = _carbin.pool_arrays(section.vertices_for(sub))[0]
                        pts_all = (
                            p_fn_slot(pos)[t_arr].tolist()
                            if p_fn_slot is not None
                            else [[place.point(p) for p in tri] for tri in pos[t_arr].tolist()]
                        )
                        for tri_pts in pts_all:
                            slots.add(section.name, tri_pts, sub.material)
    # Interior glass (glass_rect=INTERIOR_GLASS_RECT): collected per window and
    # rebuilt in the vanilla interior layout (glass.InteriorGlass: smear surface,
    # and the host window's crack lines for states 1-2 and rim shards for state 3),
    # each window on its own s9 so the panel's crack state shows from the cockpit.
    interior_glass = not wheel and glass_rect == INTERIOR_GLASS_RECT
    added = []
    paint_mats = {PAINT, shared.get("paint")}
    trim_mats = {TRIM, shared.get("trim")}
    chrome_mats = {CHROME, shared.get("chrome")}
    paint_uv_val = textures.paint_uv if textured else PAINT_UV
    sub_uv_getter = getattr(textures, "sub_uv_fn", None) if textured else None
    sub_uv_batch_fn = getattr(textures, "sub_uv_batch", None) if textured else None
    wheel_pool_skies = _dict_skies_to_pool_arrays(skies, sections, lod, wheel_fit) if wheel else None
    disc_pool_skies = _dict_skies_to_pool_arrays(disc_skies, sections, lod, wheel_fit) if wheel else None
    pool_view_cache: dict = {}
    for groups in batches:
        for material, items in groups.items():
            stride, mat_flag = builder.layout[material]
            fade_rim = has_blur_disc and mat_flag == 7
            is_glass = material in glass_materials
            is_paint = material in paint_mats
            is_trim = material in trim_mats
            is_chrome = material in chrome_mats
            if not is_glass and keep is None:
                fast_added = _try_add_material_fast(
                    builder,
                    material,
                    stride,
                    items,
                    place,
                    merge=merge,
                    textured=textured,
                    sub_uv_batch_fn=sub_uv_batch_fn,
                    routes=getattr(textures, "decals", {}),
                    skin=skin,
                    lamps=lamps,
                    exposed=exposed,
                    sub_tris=sub_tris,
                    is_paint=is_paint,
                    is_trim=is_trim,
                    is_chrome=is_chrome,
                    paint_uv_val=paint_uv_val,
                    pool_skies=wheel_pool_skies if wheel else pool_skies,
                    wheel=wheel,
                    wheel_fit=wheel_fit,
                    tyre_map=tyre_map,
                    disc_pool_skies=disc_pool_skies,
                    fade_rim=fade_rim,
                )
                if fast_added is not None:
                    added.extend(fast_added)
                    continue
            v_pos: list = []
            v_uv0: list = []
            v_uv1: list = []
            v_nrm: list = []
            v_s9: list[bytes] = []
            v_sky: list[float] = []
            v_angles = []
            v_tangents = []
            remap: dict = {}
            tris_flat: list[int] = []
            window = None
            if interior_glass and is_glass:
                from dsfforza.convert import glass

                window = glass.InteriorGlass(host=host_glass)

            def flush():  # called within this iteration only
                if tris_flat:  # noqa: B023
                    raw = encode_vertices_batch(stride, v_pos, v_uv0, v_uv1, v_nrm, v_s9, v_sky)  # noqa: B023
                    if v_angles:  # noqa: B023
                        raw = _store_angles(raw, [v_angles])  # noqa: B023
                        v_angles.clear()  # noqa: B023
                    if v_tangents:  # noqa: B023
                        import numpy as np

                        raw = _store_tangents(raw, [np.asarray(v_tangents, dtype=np.float32)])  # noqa: B023
                        v_tangents.clear()  # noqa: B023
                    added.append(builder.add_flat(material, raw, tris_flat))  # noqa: B023
                v_pos.clear()  # noqa: B023
                v_uv0.clear()  # noqa: B023
                v_uv1.clear()  # noqa: B023
                v_nrm.clear()  # noqa: B023
                v_s9.clear()  # noqa: B023
                v_sky.clear()  # noqa: B023
                remap.clear()  # noqa: B023
                tris_flat.clear()  # noqa: B023

            do_glass_links = bool(glass_links and is_glass and not wheel)
            do_slots = bool(slots is not None and is_glass)
            for section, sub, only_ks in items:
                if sub_tris is not None:
                    tri_pairs = sub_tris.get(id(sub))
                    if tri_pairs is None:
                        continue
                    if isinstance(tri_pairs, tuple) and len(tri_pairs) == 2 and hasattr(tri_pairs[0], "dtype"):
                        if not len(tri_pairs[0]):
                            continue
                        tri_pairs = list(zip(tri_pairs[0].tolist(), tri_pairs[1].tolist(), strict=True))
                    elif not tri_pairs:
                        continue
                else:
                    tri_pairs = None
                only_ks_set = (
                    frozenset(only_ks.tolist())
                    if hasattr(only_ks, "tolist")
                    else (
                        frozenset(only_ks)
                        if only_ks is not None and not isinstance(only_ks, (set, frozenset))
                        else only_ks
                    )
                )
                pool = section.vertices_for(sub)
                pool_id = id(pool)
                routes_map = getattr(textures, "decals", {})
                route = _lookup_route(routes_map, sub)
                angles = None
                if sub.material.lower().startswith("carbon_fiber") and route is not None:
                    from dsfforza.convert import trims

                    angles = trims.angles(pool, slice(None))
                sub_tangents = _emboss_tangents(sub, pool, slice(None)) if stride == 32 else None
                x_off, x_scale, y_off, y_scale = sub.uv_transform[:4]
                role = wheel_role(sub.material) if wheel else None
                # Shared chrome: its grey's texel (bare metal's own, chrome_uv); in the vertex
                # key, so metal of two greys on one vertex pool keeps both.
                grey_uv = chrome_uv(sub.material) if is_chrome else None
                disc = wheel and is_blur_disc(sub)  # wheel_blur_section: fades in, or always drawn
                base_s9 = _resolve_base_s9(section, sub, skin, disc=disc, fade_rim=fade_rim, role=role, route=route)
                is_plate = sub.material == PLATE_TECHNIQUE
                shown = getattr(sub, "exposed_uv", None) if exposed and not wheel else None
                use_tex = textured and not (wheel and is_rotor(sub))
                if use_tex:
                    uv_fn = (
                        sub_uv_getter(section, sub)
                        if sub_uv_getter is not None
                        else (lambda k_, raw_, _s=section, _u=sub: textures.triangle_uvs(_s, _u, k_, raw_))
                    )
                else:
                    uv_fn = None
                do_tyre = tyre_map is not None and role == "tyre"
                do_lamps = lamps is not None and not wheel
                sub_key = (
                    pool_id,
                    x_off,
                    x_scale,
                    y_off,
                    y_scale,
                    role,
                    shown,
                    grey_uv,
                    route.origin if route else None,
                )
                t_pos_l, t_nrm_l, p_uv0_l, p_uv1_l, ao_l, sky_pool_l = _get_sub_pool_views(
                    pool,
                    pool_id,
                    sub,
                    tri_pairs,
                    wheel=wheel,
                    wheel_fit=wheel_fit,
                    place=place,
                    pool_skies=pool_skies,
                    cache=pool_view_cache,
                )
                sky_disc = disc_skies if disc else None

                trace = getattr(sub, "dial_trace", None)
                for k, tri in tri_pairs if tri_pairs is not None else enumerate(sub.triangles()):
                    if only_ks_set is not None and k not in only_ks_set:
                        continue
                    if keep is not None and not keep(section, sub, k, tri):
                        continue  # damage.DamagePlan: another panel's triangle
                    if merge and len(v_pos) > 0xFFFF - 3:
                        flush()
                    if uv_fn is not None:
                        uvs, tag = uv_fn(k, [p_uv0_l[i] for i in tri])
                        if tag == "drop":
                            continue  # alpha-tested away in Forza (dsf_materials.DROP)
                    else:
                        uvs, tag = None, None
                    s9 = base_s9
                    if do_glass_links:
                        s9 = glass_link(
                            glass_links,
                            section.name,
                            [t_pos_l[i] for i in tri],
                            [t_nrm_l[i] for i in tri],
                            s9,
                        )
                    if do_lamps:
                        s9 = lamps.s9(sub, k, s9)  # lights.LampPlan: light id + 1 in byte 2
                    if window is not None:
                        normals = [t_nrm_l[i] for i in tri]
                        window.add(
                            section.name,
                            [t_pos_l[i] for i in tri],
                            normals,
                            [
                                _lookup_fast_sky(i, n, pool_id, sky_disc, skies, sky_pool_l, ao_l)
                                for i, n in zip(tri, normals, strict=True)
                            ],
                            s9,
                            sub.material,
                        )
                        continue
                    pane = None  # glass: the window (slot group) this triangle belongs to
                    if do_slots:
                        pane = slots.classify(section.name, [t_pos_l[i] for i in tri], sub.material)[1]
                    tyre_uv = None  # tyre: tread strip / sidewall ring UVs for this triangle (TyreMap)
                    if do_tyre:
                        tyre_uv = [(round(u, 5), round(w, 5)) for u, w in tyre_map.uvs([t_pos_l[i] for i in tri])]
                    for n, i in enumerate(tri):
                        region = tuple(route.regions[k]) if route and route.regions is not None else tag
                        key = (sub_key, i, region, s9, pane, tyre_uv[n] if tyre_uv else None)
                        idx = remap.get(key)
                        if idx is None:
                            pos = t_pos_l[i]
                            u0_raw = p_uv0_l[i]
                            uv0 = uvs[n] if uvs else (u0_raw[0] * x_scale + x_off, u0_raw[1] * y_scale + y_off)
                            uv1 = p_uv1_l[i]
                            if disc and tag is None:
                                uv0 = uv1  # the shared SpokeDisc texture, mapped like vanilla discs
                            elif wheel and tag is None:
                                uv0 = tyre_uv[n] if tyre_uv else WHEEL_UV[role]
                            elif is_plate:
                                uv0 = u0_raw  # the plate in the shared paint atlas (src/dsfforza/convert/plates.py)
                            elif is_paint:
                                # The paint shader overlays the chassis texture: a plain texel.
                                uv0 = paint_uv_val
                            elif is_glass and pane is not None:
                                uv0 = slots.uv(pane, pos)  # the window's own slot (src/dsfforza/convert/glass.py)
                            elif is_trim:
                                uv0 = TRIM_UV
                            elif is_chrome:
                                uv0 = grey_uv
                            elif tag is not None and tag != "decal" and route is None:
                                uv1 = uv0  # atlas-textured; the Lights material's UV1 feeds its decal map
                            if shown:
                                uv0 = shown
                            idx = len(v_pos)
                            remap[key] = idx
                            normal = t_nrm_l[i]
                            sky = _lookup_fast_sky(i, normal, pool_id, sky_disc, skies, sky_pool_l, ao_l)
                            if angles is not None:
                                v_angles.append(angles[i])
                            if sub_tangents is not None:
                                v_tangents.append(sub_tangents[i])
                            v_pos.append(pos)
                            v_uv0.append(uv0)
                            v_uv1.append(uv1)
                            v_nrm.append(normal)
                            v_s9.append(s9)
                            v_sky.append(sky)
                        tris_flat.append(idx)
                    if trace:
                        start = len(builder.indices) + len(tris_flat) - 3
                        builder.dial_trace.append(trace(pool, start, tri, tris_flat[-3:]))
            if window is not None:
                for corners, _region in window.triangles():
                    if merge and len(v_pos) > 0xFFFF - 3:
                        flush()
                    for pos, uv0, normal, sky, s9 in corners:
                        key = ("glass", (round(pos[0], 5), round(pos[1], 5), round(pos[2], 5)), uv0, s9)
                        idx = remap.get(key)
                        if idx is None:
                            idx = len(v_pos)
                            remap[key] = idx
                            v_pos.append(pos)
                            v_uv0.append(uv0)
                            v_uv1.append(uv0)
                            v_nrm.append(normal)
                            v_s9.append(s9)
                            v_sky.append(sky)
                        tris_flat.append(idx)
                report = getattr(builder, "interior_glass", {})
                report.update(window.report)
                builder.interior_glass = report
            if len(v_pos) > 0xFFFF:
                raise ValueError(f"{items[0][0].name}: {len(v_pos)} vertices in one submodel")
            flush()
    return added
