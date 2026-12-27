"""Decode stored normals and write their angular deltas after deformation."""

from __future__ import annotations

import math

import numpy as np

_SN_SIN = np.array([math.sin(b / 255 * 2 * math.pi - math.pi) for b in range(256)], dtype=np.float64)
_SN_COS = np.array([math.cos(b / 255 * 2 * math.pi - math.pi) for b in range(256)], dtype=np.float64)
_SN_SIN_L = _SN_SIN.tolist()
_SN_COS_L = _SN_COS.tolist()
_STORED_NORMAL_CACHE: dict[tuple[int, int], tuple[float, float, float]] = {}


def _stored_normal_cached(b0: int, b1: int) -> tuple[float, float, float]:
    key = (b0, b1)
    hit = _STORED_NORMAL_CACHE.get(key)
    if hit is None:
        s0 = _SN_SIN_L[b0]
        hit = (s0 * _SN_SIN_L[b1], _SN_COS_L[b0], s0 * _SN_COS_L[b1])
        _STORED_NORMAL_CACHE[key] = hit
    return hit


def _stored_normals_arr(b0: np.ndarray, b1: np.ndarray) -> np.ndarray:
    """Vectorized stored_normal for uint8 arrays (b0, b1), bit-exact with _normal_of(_angles_of)."""
    s0 = _SN_SIN[b0]
    out = np.empty((len(b0), 3), dtype=np.float64)
    out[:, 0] = s0 * _SN_SIN[b1]
    out[:, 1] = _SN_COS[b0]
    out[:, 2] = s0 * _SN_COS[b1]
    return out


def _area_weighted_normals(pos_arr: np.ndarray, t0, t1, t2, tri_flat, nv: int):
    e1 = pos_arr[t1] - pos_arr[t0]
    e2 = pos_arr[t2] - pos_arr[t0]
    nx = np.bincount(tri_flat, weights=np.repeat(e1[:, 1] * e2[:, 2] - e1[:, 2] * e2[:, 1], 3), minlength=nv)
    ny = np.bincount(tri_flat, weights=np.repeat(e1[:, 2] * e2[:, 0] - e1[:, 0] * e2[:, 2], 3), minlength=nv)
    nz = np.bincount(tri_flat, weights=np.repeat(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0], 3), minlength=nv)
    return nx, ny, nz, np.sqrt(nx * nx + ny * ny + nz * nz)


def _rotate_normals_rodrigues(vnx, vny, vnz, f0, f1) -> None:
    f0x, f0y, f0z = f0
    f1x, f1y, f1z = f1
    cx = f0y * f1z - f0z * f1y
    cy = f0z * f1x - f0x * f1z
    cz = f0x * f1y - f0y * f1x
    s = np.sqrt(cx * cx + cy * cy + cz * cz)
    rot = s >= 1e-9
    if not rot.any():
        return
    sr = s[rot]
    cr = (f0x * f1x + f0y * f1y + f0z * f1z)[rot]
    omc = 1.0 - cr
    kx, ky, kz = cx[rot] / sr, cy[rot] / sr, cz[rot] / sr
    vrx, vry, vrz = vnx[rot], vny[rot], vnz[rot]
    kd = kx * vrx + ky * vry + kz * vrz
    vnx[rot] = vrx * cr + (ky * vrz - kz * vry) * sr + kx * kd * omc
    vny[rot] = vry * cr + (kz * vrx - kx * vrz) * sr + ky * kd * omc
    vnz[rot] = vrz * cr + (kx * vry - ky * vrx) * sr + kz * kd * omc


def _write_normal_deltas(
    buf: bytearray,
    stride: int,
    o5: int,
    base: int,
    idx,
    verts: list[int],
    pos,
    dmg,
):
    """Write s5 normal delta bytes from intact/crushed area-weighted face normals."""
    nv = len(verts)
    if nv == 0:
        return
    v_arr = np.asarray(verts, dtype=np.int64)
    pos_arr = pos if isinstance(pos, np.ndarray) else np.array([pos[v] for v in verts], dtype=np.float64)
    dmg_arr = dmg if isinstance(dmg, np.ndarray) else np.array([dmg[v] for v in verts], dtype=np.float64)
    n_tris = len(idx) // 3
    idx_arr = np.asarray(idx[: n_tris * 3], dtype=np.int64) + base
    if int(v_arr[-1] - v_arr[0]) + 1 == nv:
        tri_loc = (idx_arr - v_arr[0]).reshape(n_tris, 3)
    else:
        tri_loc = np.searchsorted(v_arr, idx_arr).reshape(n_tris, 3)
    same_pos = bool((dmg_arr == pos_arr).all())
    from dsfforza import _accel

    if _accel.damage_normal_deltas(buf, stride, o5, tri_loc, v_arr, pos_arr, dmg_arr, same_pos=same_pos):
        return
    u8 = np.frombuffer(buf, dtype=np.uint8)
    offs = v_arr * stride + o5
    t0, t1, t2 = tri_loc[:, 0], tri_loc[:, 1], tri_loc[:, 2]
    tri_flat = tri_loc.ravel()
    n0x, n0y, n0z, l0 = _area_weighted_normals(pos_arr, t0, t1, t2, tri_flat, nv)
    if same_pos:
        valid = l0 > 1e-12
    else:
        n1x, n1y, n1z, l1 = _area_weighted_normals(dmg_arr, t0, t1, t2, tri_flat, nv)
        valid = (l0 > 1e-12) & (l1 > 1e-12)
    d0 = np.full(nv, 128, dtype=np.uint8)
    d1 = np.full(nv, 128, dtype=np.uint8)
    if valid.any():
        vi = np.flatnonzero(valid)
        b0 = u8[offs[vi]]
        b1 = u8[offs[vi] + 1]
        two_pi = 2.0 * math.pi
        a0 = b0.astype(np.float64) / 255.0 * two_pi - math.pi
        a1 = b1.astype(np.float64) / 255.0 * two_pi - math.pi
        sa0 = _SN_SIN[b0]
        vnx, vny, vnz = sa0 * _SN_SIN[b1], _SN_COS[b0], sa0 * _SN_COS[b1]
        if not same_pos:
            il0, il1 = 1.0 / l0[vi], 1.0 / l1[vi]
            _rotate_normals_rodrigues(
                vnx,
                vny,
                vnz,
                (n0x[vi] * il0, n0y[vi] * il0, n0z[vi] * il0),
                (n1x[vi] * il1, n1y[vi] * il1, n1z[vi] * il1),
            )
        dp = ((np.arccos(np.clip(vny, -1.0, 1.0)) - a0) + math.pi) % two_pi - math.pi
        da = ((np.arctan2(vnx, vnz) - a1) + math.pi) % two_pi - math.pi
        d0[vi] = np.clip(np.rint((dp + math.pi) / two_pi * 255.0), 0.0, 255.0).astype(np.uint8)
        d1[vi] = np.clip(np.rint((da + math.pi) / two_pi * 255.0), 0.0, 255.0).astype(np.uint8)
    u8[offs + 2] = d0
    u8[offs + 3] = d1
