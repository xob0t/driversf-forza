"""Inward-facing `GLOBAL_Chassis_Simple` back-face linings for single-sided detachable panels.

Vanilla DSF (`dngvehicles.sp` hosts 266, 227, 189, 139, 251, 150) authors inward-facing
`GLOBAL_Chassis_Simple` (`TRIM`, stride 28, `sky = 0.09`, verified `B == 0` dark mechanical
UV0 rect) linings on detachable exterior body panels (`roles {4, 5, 31..36, 54, 55}`).
Forza body skins are often single-sided (`D3DCULL_CW`), making detached or lifted panels
transparent when viewed from behind.

For each eligible detachable body panel (`BACKING_ROLES`) and opaque structural body/trim
submodel (`PAINT`/`PAINT_LOD1`, `TRIM`/`TRIM_LOD1`, per-car `chassis`/`gloss_*` art), this
module detects unbacked triangles via an exact vectorized spatial-hash opposing-triangle check
and emits reversed-winding (`(i0, i2, i1)`) lockstep back-faces on `TRIM` / `TRIM_LOD1`:
- Exact byte-identical `(p0, s9, s12)` copied from the outer vertices (zero drift across
  `f in [0, 1]` crush and zero z-fighting because `D3DCULL_CW` culls the reversed faces from
  the front side).
- Normal `-normalize(cross(v1 - v0, v2 - v0))`, `sky = 0.09`, `B == 0` `UV_SUBFRAME` UV0,
  and recomputed `s5` damage normal deltas via `_write_normal_deltas`.
- Invoked only for exterior/full detail masks `{2, 4, 8, 16}` (never `kind=1` DriverEye or
  `mask=1` shadow).
"""

from __future__ import annotations

import math

import numpy as np

from dsfforza.convert.damage.core import LAYOUT, POSITION_UNITS
from dsfforza.convert.damage.inner_core import UV_SUBFRAME
from dsfforza.convert.damage.normals import _write_normal_deltas
from dsfforza.convert.dsf_common import PAINT, PAINT_LOD1, TRIM, TRIM_LOD1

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

# Geometric opposing-triangle backing criteria (metres / cosine).
_OPPOSE_DOT_MAX = -0.5
_DEPTH_MIN = -0.005  # -5 mm along -n_T
_DEPTH_MAX = 0.035  # +35 mm along -n_T
_LATERAL_MAX = 0.035  # 35 mm perpendicular to n_T
_LATERAL_MAX2 = _LATERAL_MAX * _LATERAL_MAX
# Spatial hash cell size > sqrt(0.035^2 + 0.035^2) = 0.0495 m so 3x3x3 lookup is exact.
_GRID_CELL = 0.05
_CELL_OFFSETS = tuple((dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1))
_GRID_BIAS = 512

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
        for key, uid in inst_mats.items():
            if not isinstance(uid, (bytes, bytearray)):
                continue
            if key == "chassis" or (isinstance(key, str) and key.startswith("gloss_")):
                mats.add(bytes(uid))
    return frozenset(mats)


def _pack_cells(ix: np.ndarray, iy: np.ndarray, iz: np.ndarray) -> np.ndarray:
    return ((ix + _GRID_BIAS) << 20) | ((iy + _GRID_BIAS) << 10) | (iz + _GRID_BIAS)


def _match_cell_slots(
    active_q: np.ndarray,
    c_starts: np.ndarray,
    c_counts: np.ndarray,
    order: np.ndarray,
    src_cent: np.ndarray,
    src_nrm: np.ndarray,
    pool_cent: np.ndarray,
    pool_nrm: np.ndarray,
    backed: np.ndarray,
) -> None:
    """Vectorized slot sweep marking source triangles backed by an opposing pool triangle."""
    slot = 0
    while len(active_q):
        has_slot = c_counts > slot
        if not has_slot.any():
            break
        if not has_slot.all():
            active_q = active_q[has_slot]
            c_counts = c_counts[has_slot]
            c_starts = c_starts[has_slot]
        u_idx = order[c_starts + slot]
        nt = src_nrm[active_q]
        opp = (nt * pool_nrm[u_idx]).sum(axis=1) < _OPPOSE_DOT_MAX
        if opp.any():
            aq_opp = active_q[opp]
            diff = pool_cent[u_idx[opp]] - src_cent[aq_opp]
            depth = -(diff * nt[opp]).sum(axis=1)
            in_depth = (depth >= _DEPTH_MIN) & (depth <= _DEPTH_MAX)
            if in_depth.any():
                d_ok = diff[in_depth]
                dep_ok = depth[in_depth]
                matched = (d_ok * d_ok).sum(axis=1) - dep_ok * dep_ok <= _LATERAL_MAX2
                if matched.any():
                    backed[aq_opp[in_depth][matched]] = True
                    keep_a = ~backed[active_q]
                    active_q = active_q[keep_a]
                    c_counts = c_counts[keep_a]
                    c_starts = c_starts[keep_a]
        slot += 1


def _find_unbacked_mask(
    src_cent: np.ndarray,
    src_nrm: np.ndarray,
    pool_cent: np.ndarray,
    pool_nrm: np.ndarray,
) -> np.ndarray:
    """Return bool mask `(N_src,)` where True means the triangle has NO opposing triangle
    within `[-5 mm, +35 mm]` along `-n_T`, `<= 35 mm` laterally, and `dot(n_T, n_U) < -0.5`."""
    n_src = len(src_cent)
    if n_src == 0:
        return np.zeros(0, dtype=bool)
    if len(pool_cent) == 0:
        return np.ones(n_src, dtype=bool)

    u_keys = _pack_cells(
        np.floor(pool_cent[:, 0] / _GRID_CELL).astype(np.int64),
        np.floor(pool_cent[:, 1] / _GRID_CELL).astype(np.int64),
        np.floor(pool_cent[:, 2] / _GRID_CELL).astype(np.int64),
    )
    order = np.argsort(u_keys, kind="mergesort")
    uniq_keys, starts, counts = np.unique(u_keys[order], return_index=True, return_counts=True)
    n_uniq = len(uniq_keys)
    # Exact per-cell normal AABB: if even the minimum possible dot(nt, n_U) over every
    # triangle U in a cell is >= _OPPOSE_DOT_MAX, no triangle in that cell can oppose T.
    pn_ord = pool_nrm[order]
    cell_nmin = np.minimum.reduceat(pn_ord, starts, axis=0)
    cell_nmax = np.maximum.reduceat(pn_ord, starts, axis=0)

    q_ix = np.floor(src_cent[:, 0] / _GRID_CELL).astype(np.int64)
    q_iy = np.floor(src_cent[:, 1] / _GRID_CELL).astype(np.int64)
    q_iz = np.floor(src_cent[:, 2] / _GRID_CELL).astype(np.int64)

    backed = np.zeros(n_src, dtype=bool)
    rem = np.arange(n_src, dtype=np.int64)
    for dx, dy, dz in _CELL_OFFSETS:
        if not len(rem):
            break
        q_keys = _pack_cells(q_ix[rem] + dx, q_iy[rem] + dy, q_iz[rem] + dz)
        pos = np.searchsorted(uniq_keys, q_keys)
        safe_pos = np.minimum(pos, n_uniq - 1)
        hit = (pos < n_uniq) & (uniq_keys[safe_pos] == q_keys)
        if not hit.any():
            continue
        active_c = safe_pos[hit]
        active_q = rem[hit]
        nt_h = src_nrm[active_q]
        min_dot = np.where(nt_h >= 0.0, nt_h * cell_nmin[active_c], nt_h * cell_nmax[active_c]).sum(axis=1)
        can_opp = min_dot < _OPPOSE_DOT_MAX
        if not can_opp.any():
            continue
        active_c = active_c[can_opp]
        active_q = active_q[can_opp]
        _match_cell_slots(
            active_q, starts[active_c], counts[active_c], order, src_cent, src_nrm, pool_cent, pool_nrm, backed
        )
        rem = rem[~backed[rem]]

    return ~backed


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
    pool_cents: list[np.ndarray] = []
    pool_nrms: list[np.ndarray] = []
    src_entries: list[tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    for sub in subs:
        stride = getattr(sub, "stride", None)
        if stride not in LAYOUT or getattr(sub, "flag", None) != _OPAQUE_MODL_FLAG:
            continue
        is_src = getattr(sub, "material", None) in allowed_mats and getattr(sub, "uid", None) not in exclude_sub_uids
        decoded = _extract_sub_tris(builder, sub, filter_lit=is_src)
        if decoded is None:
            continue
        g_tris, _, cents, unit_n, cr = decoded
        pool_cents.append(cents)
        pool_nrms.append(unit_n)
        if is_src:
            src_entries.append((stride, g_tris, cents, unit_n, cr))
    if not src_entries:
        return 0, 0, []

    all_pool_c = pool_cents[0] if len(pool_cents) == 1 else np.concatenate(pool_cents, axis=0)
    all_pool_n = pool_nrms[0] if len(pool_nrms) == 1 else np.concatenate(pool_nrms, axis=0)
    src_c = src_entries[0][2] if len(src_entries) == 1 else np.concatenate([e[2] for e in src_entries], axis=0)
    src_n = src_entries[0][3] if len(src_entries) == 1 else np.concatenate([e[3] for e in src_entries], axis=0)
    unbacked = _find_unbacked_mask(src_c, src_n, all_pool_c, all_pool_n)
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
