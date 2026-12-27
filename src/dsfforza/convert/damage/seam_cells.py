"""Group nearby vertices into seam cells using raw or packed position codes."""

from __future__ import annotations

import itertools
from collections import defaultdict

import numpy as np

_SEAM_FWD13 = tuple(off for off in itertools.product((-1, 0, 1), repeat=3) if off > (0, 0, 0))


def _union_bucket_pairs(
    parent: list[int],
    a_idxs: list[int],
    b_idxs: list[int],
    kx_l: list[int],
    ky_l: list[int],
    kz_l: list[int],
    tags: list[int],
    order_keys,
    near2: float,
    *,
    same_cell: bool,
) -> None:
    for pos_a, ia in enumerate(a_idxs):
        pa = tags[ia]
        x0, y0, z0 = kx_l[ia], ky_l[ia], kz_l[ia]
        for ib in b_idxs[pos_a + 1 :] if same_cell else b_idxs:
            if tags[ib] == pa:
                continue
            ex, ey, ez = x0 - kx_l[ib], y0 - ky_l[ib], z0 - kz_l[ib]
            if ex * ex + ey * ey + ez * ez > near2:
                continue
            ra, rb = ia, ib
            while parent[ra] != ra:
                parent[ra] = parent[parent[ra]]
                ra = parent[ra]
            while parent[rb] != rb:
                parent[rb] = parent[parent[rb]]
                rb = parent[rb]
            if ra != rb:
                if order_keys[ra] < order_keys[rb]:
                    parent[rb] = ra
                else:
                    parent[ra] = rb


def _group_seam_cells_packed(codes: np.ndarray, pair_masks: np.ndarray, near: float) -> dict[int, int]:
    """Union-find parent map (child_idx -> parent_idx) for packed int64 vertex codes whose
    near-coincident positions belong to different rigid panel sets."""
    n = len(codes)
    if not n:
        return {}
    near2 = near * near
    kx = (codes >> 32) - 32768
    ky = ((codes >> 16) & 0xFFFF) - 32768
    kz = (codes & 0xFFFF) - 32768
    cx = np.floor(kx / near).astype(np.int64)
    cy = np.floor(ky / near).astype(np.int64)
    cz = np.floor(kz / near).astype(np.int64)
    ccode = ((cx + 32768) << 36) | ((cy + 32768) << 18) | (cz + 32768)
    order = np.argsort(ccode, kind="mergesort")
    sc = ccode[order]
    cuts = np.flatnonzero(sc[1:] != sc[:-1]) + 1
    starts = np.r_[0, cuts]
    stops = np.r_[cuts, n]
    cell_buckets: dict[int, tuple[list[int], int]] = {}
    ord_l = order.tolist()
    pm_l = pair_masks.tolist()
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        bucket = ord_l[a:b]
        first_m = pm_l[bucket[0]]
        uniform = first_m if all(pm_l[i] == first_m for i in bucket[1:]) else -1
        cell_buckets[int(sc[a])] = (bucket, uniform)
    parent = list(range(n))
    kx_l, ky_l, kz_l = kx.tolist(), ky.tolist(), kz.tolist()
    codes_l = codes.tolist()
    fwd_deltas = tuple((dx << 36) + (dy << 18) + dz for dx, dy, dz in _SEAM_FWD13)
    cb_get = cell_buckets.get
    for ck, (bucket, u_a) in cell_buckets.items():
        if u_a < 0:
            _union_bucket_pairs(parent, bucket, bucket, kx_l, ky_l, kz_l, pm_l, codes_l, near2, same_cell=True)
        for delta in fwd_deltas:
            other = cb_get(ck + delta)
            if other is not None:
                other_bucket, u_b = other
                if not (u_a >= 0 and u_b == u_a):
                    _union_bucket_pairs(
                        parent, bucket, other_bucket, kx_l, ky_l, kz_l, pm_l, codes_l, near2, same_cell=False
                    )
    return {i: p for i, p in enumerate(parent) if p != i}


def _pack_raw_codes(raw_v: np.ndarray) -> np.ndarray:
    """Pack int16/int64 (N, 3) quantised coordinates into unique int64 keys."""
    r = raw_v.astype(np.int64, copy=False)
    return ((r[:, 0] + 32768) << 32) | ((r[:, 1] + 32768) << 16) | (r[:, 2] + 32768)


def _unpack_raw_code(code: int) -> tuple[int, int, int]:
    return ((code >> 32) - 32768, ((code >> 16) & 0xFFFF) - 32768, (code & 0xFFFF) - 32768)


def _group_seam_cells(users: dict, near: float) -> dict:
    """Union-find parent map linking near-coincident positions belonging to different panel sets."""
    if not users:
        return {}
    near2 = near * near
    keys_list = list(users)
    n = len(keys_list)
    k_arr = np.array(keys_list, dtype=np.int64)
    c_arr = np.floor(k_arr / near).astype(np.int64)
    pair_map: dict[frozenset, int] = {}
    pair_ids = [0] * n
    for i, key in enumerate(keys_list):
        fs = frozenset(users[key])
        pid = pair_map.get(fs)
        if pid is None:
            pid = len(pair_map)
            pair_map[fs] = pid
        pair_ids[i] = pid
    cell: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for i, ck in enumerate(zip(c_arr[:, 0].tolist(), c_arr[:, 1].tolist(), c_arr[:, 2].tolist(), strict=True)):
        cell[ck].append(i)
    cell_uniform = {
        ck: (pair_ids[b[0]] if all(pair_ids[i] == pair_ids[b[0]] for i in b[1:]) else -1) for ck, b in cell.items()
    }
    parent = list(range(n))
    kx_l, ky_l, kz_l = k_arr[:, 0].tolist(), k_arr[:, 1].tolist(), k_arr[:, 2].tolist()
    cell_get = cell.get
    for ck, bucket in cell.items():
        cx, cy, cz = ck
        u_a = cell_uniform[ck]
        if u_a < 0:
            _union_bucket_pairs(parent, bucket, bucket, kx_l, ky_l, kz_l, pair_ids, keys_list, near2, same_cell=True)
        for dx, dy, dz in _SEAM_FWD13:
            nb_ck = (cx + dx, cy + dy, cz + dz)
            other_bucket = cell_get(nb_ck)
            if other_bucket is not None and not (u_a >= 0 and cell_uniform[nb_ck] == u_a):
                _union_bucket_pairs(
                    parent, bucket, other_bucket, kx_l, ky_l, kz_l, pair_ids, keys_list, near2, same_cell=False
                )
    return {keys_list[i]: keys_list[p] for i, p in enumerate(parent) if p != i}
