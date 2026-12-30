"""Vertex encoding, baked lighting (sky and Forza AO), glass UVs and links, and Placement
(Forza space to the host's)."""

from __future__ import annotations

import functools
import math
import struct
import weakref

from dsfforza.convert.dsf_common import GLASS, Placement  # noqa: F401 - Placement re-exported for forza2dsf.__init__
from dsfforza.convert.forza2dsf.materials import POSITION_SCALE
from dsfforza.formats.chnk import Entry
from dsfforza.formats.vehicle_mesh import child, payload

# --- vertex encoding ------------------------------------------------------------


def spherical(n: tuple[float, float, float]) -> tuple[int, int]:
    nx, ny, nz = n
    length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
    nx, ny, nz = nx / length, ny / length, nz / length
    polar = math.acos(max(-1.0, min(1.0, ny)))
    azimuth = math.atan2(nx, nz)
    b0 = max(0, min(255, round(128 + polar / math.pi * 127)))
    b1 = round(128 + azimuth / math.pi * 128) & 0xFF
    return b0, b1


RIGID = bytes((0, 0, 0, 1))  # vertex semantic 9: follow the chassis

_BATCH_DTYPE: dict[int, object] = {}


def encode_vertices_batch(stride: int, pos, uv0, uv1, normal, s9_list: list[bytes], sky) -> bytes:
    """Encode vertices in the host's VDCL layouts (stride 32/28/20) in batch.

    s9 (VDCL semantic 9, 4 x u8) binds each vertex to a hierarchy node:
    (record +0x34 slot, record +0x2A model, light, 1); (0, 0, 0, 1) is the chassis.
    sky (0..1) goes into position.w (x 4096) as a baked ambient/sky-light term.
    """
    n = len(pos)
    if n == 0:
        return b""
    from dsfforza import _accel

    fast = _accel.encode_vertices(stride, pos, uv0, uv1, normal, s9_list, sky, position_scale=POSITION_SCALE)
    if fast is not None:
        return fast
    import numpy as np

    dt = _BATCH_DTYPE.get(stride)
    if dt is None:
        if stride == 32:
            dt = np.dtype(
                [("pos", "<4i2"), ("uv", "<4f2"), ("s9", "V4"), ("s5", "4u1"), ("s12", "<4f2")],
                align=False,
            )
        elif stride == 28:
            dt = np.dtype(
                [("pos", "<4i2"), ("uv", "<2f2"), ("s9", "V4"), ("s5", "4u1"), ("s12", "<4f2")],
                align=False,
            )
        elif stride == 20:
            dt = np.dtype(
                [("pos", "<4i2"), ("uv", "<2f2"), ("s9", "V4"), ("s5", "4u1")],
                align=False,
            )
        else:
            raise ValueError(stride)
        _BATCH_DTYPE[stride] = dt

    p = np.asarray(pos, dtype=np.float64).reshape(n, 3)
    nrm = np.asarray(normal, dtype=np.float64).reshape(n, 3)
    sk = np.asarray(sky, dtype=np.float64).reshape(n)

    out = np.empty(n, dtype=dt)
    q = np.clip(np.rint(p * POSITION_SCALE), -32768.0, 32767.0).astype(np.int16)
    out["pos"][:, :3] = q
    out["pos"][:, 3] = np.clip(np.rint(sk * 4096.0), 0.0, 4096.0).astype(np.int16)

    nx, ny, nz = nrm[:, 0], nrm[:, 1], nrm[:, 2]
    length = np.sqrt(nx * nx + ny * ny + nz * nz)
    length = np.where(length == 0.0, 1.0, length)
    nx = nx / length
    ny = ny / length
    nz = nz / length
    polar = np.arccos(np.clip(ny, -1.0, 1.0))
    azimuth = np.arctan2(nx, nz)
    out["s5"][:, 0] = np.clip(np.rint(128.0 + polar / math.pi * 127.0), 0.0, 255.0).astype(np.uint8)
    out["s5"][:, 1] = np.rint(128.0 + azimuth / math.pi * 128.0).astype(np.int64) & 0xFF
    out["s5"][:, 2] = 128
    out["s5"][:, 3] = 128

    if isinstance(s9_list, np.ndarray):
        out["s9"] = s9_list.view("V4").reshape(n)
    elif isinstance(s9_list, (bytes, bytearray, memoryview)):
        out["s9"] = np.frombuffer(s9_list, dtype="V4", count=n)
    else:
        s9_raw = b"".join(s9_list)
        out["s9"] = np.frombuffer(s9_raw, dtype="V4", count=n)

    u0 = np.asarray(uv0, dtype=np.float64).reshape(n, 2)
    if stride == 32:
        u1 = np.asarray(uv1, dtype=np.float64).reshape(n, 2)
        out["uv"][:, :2] = u0.astype("<f2")
        out["uv"][:, 2:] = u1.astype("<f2")
        out["s12"][:, :3] = p.astype("<f2")
        out["s12"][:, 3] = np.float16(1.0)
    elif stride == 28:
        out["uv"] = u0.astype("<f2")
        out["s12"][:, :3] = p.astype("<f2")
        out["s12"][:, 3] = np.float16(1.0)
    else:
        out["uv"] = u0.astype("<f2")
    return out.tobytes()


# --- baked lighting and glass UVs -------------------------------------------------
#
# Fourth position component (s0.w, int16 / 4096): every vanilla vertex carries a
# baked sky-light term. DSF's pixel shaders multiply ambient by s0.w directly and
# apply directional occlusion (1 + g_vDirectionalOcclusionAmount * (s0.w - 1)) to
# sun (GPCH 104, PixelShader.hlsl lines 121, 126, 469; research/wheels.md, "Wheel
# sky term"). Across 140 four-wheeled vanilla exteriors, s0.w follows single-sided
# cosine-weighted sky visibility at full scale 1: the fraction of a cosine-weighted
# hemisphere about the vertex normal whose rays clear front-facing opaque body
# triangles (glass and wheels excluded) and point above the horizon (d_y > 0; open
# limit (1 + n_y) / 2 from n_y = -1 to +1; the 0.10..0.25 values below n_y = -0.6
# are predominantly flat artist constants on detachable bonnet/boot/door
# undersides, handled separately by damage/exposed.py).
#
# `body_sky` / `body_skies` bakes this sky-visibility integral on Forza's own
# geometry via a solid entry-before-exit BVH ray trace (`dsff_body_sky` in
# tools/accel/src/body_sky.cpp; #597, #895, #975): an upward ray is occluded iff it
# enters a front face (`det > 1e-12`) and subsequently exits a back face
# (`det < -1e-12`, `min_t_front < max_t_back`). Requiring solid exit after entry
# ignores coarse inward-facing underside/inner liners poking 0.1-2 mm outside
# curved outer skins (lone front hits with open sky beyond, or grazing backface
# then poking liner `[B, F]`) while preserving occlusion from every real solid
# occluder (`[F, B]`). A smooth right-handed orthonormal tangent frame (Duff et
# al. 2017 / Frisvad 2012, single singularity at `n_y = -1` where all rays point
# below the horizon) and 256 cosine-weighted Fibonacci rays prevent coarse
# quantization and tangent-frame seams on curved low-visibility surfaces
# (steering wheels, A-pillars, dashboard brows, door cards, recessed bodywork;
# #975). This removes reliance on Forza's L=1 SH bytes (`extra4`/`extra8`,
# inferred to carry multi-bounce PRT) and handles pools without valid AO bytes
# (FM4 glass and lamp housings) uniformly.
# `vertex_sky` stays as the per-vertex analytical fallback (Forza AO x (1 + n_y) / 2,
# open default 1.0 matching vanilla exterior glass) for standalone callers without
# scene geometry.
FORZA_AO_FULL = 105  # Forza PRT c0 byte (~105..107 / 127) for a fully open vertex
DEFAULT_AO = 1.0  # open-hemisphere sky factor when no AO byte is present (vanilla exterior glass median 0.961)
SKY_FLOOR, SKY_RANGE = 0.0, 1.0  # cosine-weighted sky visibility above the horizon: (1 + n_y) / 2
# 256 cosine-weighted Fibonacci hemisphere directions: RMSE ~0.006 vs 2048-ray ground truth,
# 0.00% false zeros on lit cabin surfaces (true sky >= 0.015), eliminating 32-ray polygonal
# banding inside closed cabins and exterior recesses (research/wheels.md, #975).
BODY_SKY_RAYS = 256
# Ray-origin offset along unit normal (0.1 mm): just above one carbin int16 position quantum
# (~5 m / 65535 ~= 7.6e-5 m across a full-length body pool), clearing quantized seams without
# skipping real panels separated by 1-2 mm (research/wheels.md).
BODY_SKY_EPS = 1e-4
_BODY_SKY_T_MIN = 1e-6
_BODY_SKY_DET_MIN = 1e-12
_BODY_SKY_LEAF = 32
_BODY_SKY_CHUNK = 16384
_BODY_SKY_CACHE_KEEP = 8
_ao_valid: dict[int, tuple[object, int, bool]] = {}  # id(pool) -> (pool, len(pool), valid)
AO_VALID_KEEP = 1024  # pools remembered (a car has a few hundred)
_body_hemi_cache: dict[int, object] = {}
_body_sky_cache: dict[tuple, tuple[tuple, dict]] = {}


def _pool_has_ao(pool) -> bool:
    n = len(pool)
    hit = _ao_valid.get(id(pool))
    if hit is None or hit[0] is not pool or hit[1] != n:
        if len(_ao_valid) >= AO_VALID_KEEP:
            _ao_valid.clear()
        arrays = getattr(pool, "_arrays", None)
        if arrays is not None and len(arrays[0]) == n:
            ao = arrays[4]
            if ao is None or not len(ao):
                valid = False
            else:
                valid = int(ao.max()) <= FORZA_AO_FULL + 10 and len(set(ao.tolist())) >= 3
        else:
            values = {v.extra[0] for v in pool if v.extra}
            valid = bool(values) and max(values) <= FORZA_AO_FULL + 10 and len(values) >= 3
        hit = _ao_valid[id(pool)] = (pool, n, valid)
    return hit[2]


def vertex_sky(vertex, pool, normal_dsf) -> float:
    """Fallback per-vertex s0.w when no scene mesh is available: Forza AO x (1 + ny) / 2."""
    ao = min(1.0, vertex.extra[0] / FORZA_AO_FULL) if _pool_has_ao(pool) else DEFAULT_AO
    nx, ny, nz = normal_dsf
    length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
    up = (1 + ny / length) / 2
    return ao * (SKY_FLOOR + SKY_RANGE * up)


def _body_hemisphere(n: int):
    """`n` cosine-weighted Fibonacci hemisphere directions (z along normal)."""
    if n <= 0:
        raise ValueError(f"rays must be positive, got {n}")
    hit = _body_hemi_cache.get(n)
    if hit is not None:
        return hit
    import numpy as np

    golden = (1.0 + math.sqrt(5.0)) / 2.0
    i = np.arange(n, dtype=np.float64) + 0.5
    r = np.sqrt(i / n)
    phi = i * (2.0 * math.pi / golden)
    hemi = np.ascontiguousarray(
        np.stack((r * np.cos(phi), r * np.sin(phi), np.sqrt(np.maximum(0.0, 1.0 - r * r))), axis=1),
        dtype=np.float64,
    )
    _body_hemi_cache[n] = hemi
    return hemi


def _dedup_pos_nrm(pts, nrm):
    """Exact deduplication of `(pts, nrm)` float64 rows, canonicalising -0.0 to +0.0."""
    import numpy as np

    from dsfforza import _accel

    fast = _accel.dedup_pos_nrm(pts, nrm)
    if fast is not None:
        return fast
    keys = np.ascontiguousarray(np.concatenate((pts, nrm), axis=1) + 0.0, dtype=np.float64)
    _, first, inv = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    return (
        np.ascontiguousarray(pts[first], dtype=np.float64),
        np.ascontiguousarray(nrm[first], dtype=np.float64),
        inv,
    )


def _build_sky_bvh(valid_tri):
    """Compact binary BVH over finite triangles (N, 3, 3) for vectorized packet traversal."""
    import numpy as np

    n = len(valid_tri)
    a0 = valid_tri[:, 0]
    e10 = valid_tri[:, 1] - a0
    e20 = valid_tri[:, 2] - a0
    t_lo = valid_tri.min(axis=1)
    t_hi = valid_tri.max(axis=1)
    cent = ((valid_tri[:, 0] + valid_tri[:, 1]) + valid_tri[:, 2]) / 3.0
    order = np.arange(n, dtype=np.int32)

    node_lo: list = []
    node_hi: list = []
    node_left: list[int] = []
    node_right: list[int] = []
    node_start: list[int] = []
    node_count: list[int] = []

    def add_node(start: int, count: int, depth: int) -> int:
        ni = len(node_left)
        sl = order[start : start + count]
        node_lo.append(t_lo[sl].min(axis=0))
        node_hi.append(t_hi[sl].max(axis=0))
        node_left.append(-1)
        node_right.append(-1)
        node_start.append(start)
        node_count.append(count)
        if count <= _BODY_SKY_LEAF or depth >= 48:
            return ni
        c_sub = cent[sl]
        spans = c_sub.max(axis=0) - c_sub.min(axis=0)
        axis = int(np.argmax(spans))
        if not (spans[axis] > 1e-12):
            return ni
        mid = count // 2
        part = np.argpartition(c_sub[:, axis], mid)
        order[start : start + count] = sl[part]
        left = add_node(start, mid, depth + 1)
        right = add_node(start + mid, count - mid, depth + 1)
        node_left[ni] = left
        node_right[ni] = right
        node_start[ni] = 0
        node_count[ni] = 0
        return ni

    add_node(0, n, 0)
    return (
        np.asarray(node_lo, dtype=np.float64),
        np.asarray(node_hi, dtype=np.float64),
        node_left,
        node_right,
        node_start,
        node_count,
        np.ascontiguousarray(a0[order], dtype=np.float64),
        np.ascontiguousarray(e10[order], dtype=np.float64),
        np.ascontiguousarray(e20[order], dtype=np.float64),
    )


def _safe_inv_dir_vec(d):
    """IEEE-754 reciprocal matching C++ `safe_inv_dir` (`±0.0 -> +inf`, overflow -> `±inf`)."""
    import numpy as np

    with np.errstate(divide="ignore", over="ignore"):
        return np.where(d == 0.0, np.inf, 1.0 / np.where(d == 0.0, 1.0, d))


def _hit_aabb_vec(lo, hi, rox, roy, roz, invx, invy, invz, idx):
    """Conservative slab-test of rays `idx` against AABB `(lo, hi)` (NaN-free for parallel rays)."""
    import numpy as np

    tmin = np.full(len(idx), _BODY_SKY_T_MIN, dtype=np.float64)
    tmax = np.full(len(idx), np.inf, dtype=np.float64)
    ok = np.ones(len(idx), dtype=bool)
    pad = 1e-7 * max(1.0, float(np.max(np.abs(lo))), float(np.max(np.abs(hi))))
    for ro, lo_a, hi_a, inv_arr in zip((rox, roy, roz), lo, hi, (invx, invy, invz), strict=True):
        r = ro[idx]
        inv = inv_arr[idx]
        lo_p = float(lo_a) - pad
        hi_p = float(hi_a) + pad
        finite = np.isfinite(inv)
        if np.all(finite):
            t0 = (lo_p - r) * inv
            t1 = (hi_p - r) * inv
            tmin = np.maximum(tmin, np.minimum(t0, t1))
            tmax = np.minimum(tmax, np.maximum(t0, t1))
        else:
            ok &= finite | ((r >= lo_p) & (r <= hi_p))
            safe_inv = np.where(finite, inv, 0.0)
            t0 = (lo_p - r) * safe_inv
            t1 = (hi_p - r) * safe_inv
            tmin = np.maximum(tmin, np.where(finite, np.minimum(t0, t1), -np.inf))
            tmax = np.minimum(tmax, np.where(finite, np.maximum(t0, t1), np.inf))
    with np.errstate(invalid="ignore"):
        return ok & (tmax + np.abs(tmax) * 1e-9 + 1e-9 >= tmin)


def _leaf_any_hit_small(active, hit, start, count, a, e1, e2, rox, roy, roz, dx, dy, dz) -> None:
    """Broadcast single-sided Moller-Trumbore over a small ray packet and one BVH leaf."""
    import numpy as np

    sl = slice(start, start + count)
    r_dx, r_dy, r_dz = dx[active, None], dy[active, None], dz[active, None]
    e1x, e1y, e1z = e1[sl, 0][None, :], e1[sl, 1][None, :], e1[sl, 2][None, :]
    e2x, e2y, e2z = e2[sl, 0][None, :], e2[sl, 1][None, :], e2[sl, 2][None, :]
    px, py, pz = r_dy * e2z - r_dz * e2y, r_dz * e2x - r_dx * e2z, r_dx * e2y - r_dy * e2x
    det = (e1x * px + e1y * py) + e1z * pz
    ri, ti = np.nonzero(det > _BODY_SKY_DET_MIN)
    if not len(ri):
        return
    inv_det = 1.0 / det[ri, ti]
    sub, t_abs = active[ri], start + ti
    tvx, tvy, tvz = rox[sub] - a[t_abs, 0], roy[sub] - a[t_abs, 1], roz[sub] - a[t_abs, 2]
    u = ((tvx * px[ri, ti] + tvy * py[ri, ti]) + tvz * pz[ri, ti]) * inv_det
    m2 = (u >= 0.0) & (u <= 1.0)
    if not np.any(m2):
        return
    sub, t_abs, tvx, tvy, tvz, inv_det, u = sub[m2], t_abs[m2], tvx[m2], tvy[m2], tvz[m2], inv_det[m2], u[m2]
    qx = tvy * e1[t_abs, 2] - tvz * e1[t_abs, 1]
    qy = tvz * e1[t_abs, 0] - tvx * e1[t_abs, 2]
    qz = tvx * e1[t_abs, 1] - tvy * e1[t_abs, 0]
    v = ((dx[sub] * qx + dy[sub] * qy) + dz[sub] * qz) * inv_det
    m3 = (v >= 0.0) & (u + v <= 1.0)
    if not np.any(m3):
        return
    sub, t_abs, qx, qy, qz, inv_det = sub[m3], t_abs[m3], qx[m3], qy[m3], qz[m3], inv_det[m3]
    dist = ((e2[t_abs, 0] * qx + e2[t_abs, 1] * qy) + e2[t_abs, 2] * qz) * inv_det
    if np.any(dist >= _BODY_SKY_T_MIN):
        hit[sub[dist >= _BODY_SKY_T_MIN]] = True


def _leaf_any_hit(active, hit, start, count, a, e1, e2, rox, roy, roz, dx, dy, dz) -> None:
    """Single-sided Moller-Trumbore over a BVH leaf (used by calipers._hits NumPy fallback)."""
    import numpy as np

    if len(active) <= 64 and count > 1:
        _leaf_any_hit_small(active, hit, start, count, a, e1, e2, rox, roy, roz, dx, dy, dz)
        return

    for ti in range(start, start + count):
        ax, ay, az = float(a[ti, 0]), float(a[ti, 1]), float(a[ti, 2])
        e1x, e1y, e1z = float(e1[ti, 0]), float(e1[ti, 1]), float(e1[ti, 2])
        e2x, e2y, e2z = float(e2[ti, 0]), float(e2[ti, 1]), float(e2[ti, 2])
        px = dy[active] * e2z - dz[active] * e2y
        py = dz[active] * e2x - dx[active] * e2z
        pz = dx[active] * e2y - dy[active] * e2x
        det = (e1x * px + e1y * py) + e1z * pz
        m = det > _BODY_SKY_DET_MIN
        if not np.any(m):
            continue
        sub = active[m]
        inv_det = 1.0 / det[m]
        tvx = rox[sub] - ax
        tvy = roy[sub] - ay
        tvz = roz[sub] - az
        u = ((tvx * px[m] + tvy * py[m]) + tvz * pz[m]) * inv_det
        m2 = (u >= 0.0) & (u <= 1.0)
        if not np.any(m2):
            continue
        sub, tvx, tvy, tvz, inv_det, u = sub[m2], tvx[m2], tvy[m2], tvz[m2], inv_det[m2], u[m2]
        qx = tvy * e1z - tvz * e1y
        qy = tvz * e1x - tvx * e1z
        qz = tvx * e1y - tvy * e1x
        v = ((dx[sub] * qx + dy[sub] * qy) + dz[sub] * qz) * inv_det
        m3 = (v >= 0.0) & (u + v <= 1.0)
        if not np.any(m3):
            continue
        sub, qx, qy, qz, inv_det = sub[m3], qx[m3], qy[m3], qz[m3], inv_det[m3]
        dist = ((e2x * qx + e2y * qy) + e2z * qz) * inv_det
        m4 = dist >= _BODY_SKY_T_MIN
        if np.any(m4):
            hit[sub[m4]] = True
            active = active[~hit[active]]
            if not len(active):
                return


def _trace_packet_bvh(bvh, rox, roy, roz, dx, dy, dz):
    """Single-sided packet BVH traversal (matching `ray_hits_bvh(..., two_sided=False)`)."""
    import numpy as np

    node_lo, node_hi, node_left, node_right, node_start, node_count, a, e1, e2 = bvh
    invx, invy, invz = _safe_inv_dir_vec(dx), _safe_inv_dir_vec(dy), _safe_inv_dir_vec(dz)
    n_rays = len(dx)
    hit = np.zeros(n_rays, dtype=bool)
    all_idx = np.arange(n_rays, dtype=np.int32)
    root_m = _hit_aabb_vec(node_lo[0], node_hi[0], rox, roy, roz, invx, invy, invz, all_idx)
    root_idx = all_idx[root_m]
    if not len(root_idx):
        return hit
    stack = [(0, root_idx)]
    while stack:
        ni, idx = stack.pop()
        idx = idx[~hit[idx]]
        if not len(idx):
            continue
        left = node_left[ni]
        if left < 0:
            _leaf_any_hit(idx, hit, node_start[ni], node_count[ni], a, e1, e2, rox, roy, roz, dx, dy, dz)
            continue
        right = node_right[ni]
        rm = _hit_aabb_vec(node_lo[right], node_hi[right], rox, roy, roz, invx, invy, invz, idx)
        if np.any(rm):
            stack.append((right, idx[rm]))
        lm = _hit_aabb_vec(node_lo[left], node_hi[left], rox, roy, roz, invx, invy, invz, idx)
        if np.any(lm):
            stack.append((left, idx[lm]))
    return hit


def _leaf_solid_hit_small(active, hit, min_tf, max_tb, start, count, a, e1, e2, rox, roy, roz, dx, dy, dz) -> None:
    """Broadcast two-sided Moller-Trumbore over a small ray packet and all triangles in one BVH leaf."""
    import numpy as np

    sl = slice(start, start + count)
    r_dx, r_dy, r_dz = dx[active, None], dy[active, None], dz[active, None]
    e1x, e1y, e1z = e1[sl, 0][None, :], e1[sl, 1][None, :], e1[sl, 2][None, :]
    e2x, e2y, e2z = e2[sl, 0][None, :], e2[sl, 1][None, :], e2[sl, 2][None, :]
    px, py, pz = r_dy * e2z - r_dz * e2y, r_dz * e2x - r_dx * e2z, r_dx * e2y - r_dy * e2x
    det = (e1x * px + e1y * py) + e1z * pz
    ri, ti = np.nonzero(np.abs(det) > _BODY_SKY_DET_MIN)
    if not len(ri):
        return
    det_h = det[ri, ti]
    inv_det = 1.0 / det_h
    sub, t_abs = active[ri], start + ti
    tvx, tvy, tvz = rox[sub] - a[t_abs, 0], roy[sub] - a[t_abs, 1], roz[sub] - a[t_abs, 2]
    u = ((tvx * px[ri, ti] + tvy * py[ri, ti]) + tvz * pz[ri, ti]) * inv_det
    m2 = (u >= 0.0) & (u <= 1.0)
    if not np.any(m2):
        return
    sub, t_abs, tvx, tvy, tvz, inv_det, u, det_h = (
        sub[m2],
        t_abs[m2],
        tvx[m2],
        tvy[m2],
        tvz[m2],
        inv_det[m2],
        u[m2],
        det_h[m2],
    )
    qx = tvy * e1[t_abs, 2] - tvz * e1[t_abs, 1]
    qy = tvz * e1[t_abs, 0] - tvx * e1[t_abs, 2]
    qz = tvx * e1[t_abs, 1] - tvy * e1[t_abs, 0]
    v = ((dx[sub] * qx + dy[sub] * qy) + dz[sub] * qz) * inv_det
    m3 = (v >= 0.0) & (u + v <= 1.0)
    if not np.any(m3):
        return
    sub, t_abs, qx, qy, qz, inv_det, det_h = sub[m3], t_abs[m3], qx[m3], qy[m3], qz[m3], inv_det[m3], det_h[m3]
    dist = ((e2[t_abs, 0] * qx + e2[t_abs, 1] * qy) + e2[t_abs, 2] * qz) * inv_det
    m4 = dist >= _BODY_SKY_T_MIN
    if not np.any(m4):
        return
    sub, dist, det_h = sub[m4], dist[m4], det_h[m4]
    is_f = det_h > 0.0
    if np.any(is_f):
        np.minimum.at(min_tf, sub[is_f], dist[is_f])
    if np.any(~is_f):
        np.maximum.at(max_tb, sub[~is_f], dist[~is_f])
    hit[sub] = min_tf[sub] < max_tb[sub]


def _leaf_solid_hit(active, hit, min_tf, max_tb, start, count, a, e1, e2, rox, roy, roz, dx, dy, dz) -> None:
    """Solid entry-before-exit Moller-Trumbore over a BVH leaf with exact C++ IEEE-754 order."""
    import numpy as np

    if len(active) <= 64 and count > 1:
        _leaf_solid_hit_small(active, hit, min_tf, max_tb, start, count, a, e1, e2, rox, roy, roz, dx, dy, dz)
        return

    for ti in range(start, start + count):
        ax, ay, az = float(a[ti, 0]), float(a[ti, 1]), float(a[ti, 2])
        e1x, e1y, e1z = float(e1[ti, 0]), float(e1[ti, 1]), float(e1[ti, 2])
        e2x, e2y, e2z = float(e2[ti, 0]), float(e2[ti, 1]), float(e2[ti, 2])
        px = dy[active] * e2z - dz[active] * e2y
        py = dz[active] * e2x - dx[active] * e2z
        pz = dx[active] * e2y - dy[active] * e2x
        det = (e1x * px + e1y * py) + e1z * pz
        m = np.abs(det) > _BODY_SKY_DET_MIN
        if not np.any(m):
            continue
        sub = active[m]
        det_h = det[m]
        inv_det = 1.0 / det_h
        tvx = rox[sub] - ax
        tvy = roy[sub] - ay
        tvz = roz[sub] - az
        u = ((tvx * px[m] + tvy * py[m]) + tvz * pz[m]) * inv_det
        m2 = (u >= 0.0) & (u <= 1.0)
        if not np.any(m2):
            continue
        sub, tvx, tvy, tvz, inv_det, u, det_h = (
            sub[m2],
            tvx[m2],
            tvy[m2],
            tvz[m2],
            inv_det[m2],
            u[m2],
            det_h[m2],
        )
        qx = tvy * e1z - tvz * e1y
        qy = tvz * e1x - tvx * e1z
        qz = tvx * e1y - tvy * e1x
        v = ((dx[sub] * qx + dy[sub] * qy) + dz[sub] * qz) * inv_det
        m3 = (v >= 0.0) & (u + v <= 1.0)
        if not np.any(m3):
            continue
        sub, qx, qy, qz, inv_det, det_h = sub[m3], qx[m3], qy[m3], qz[m3], inv_det[m3], det_h[m3]
        dist = ((e2x * qx + e2y * qy) + e2z * qz) * inv_det
        m4 = dist >= _BODY_SKY_T_MIN
        if not np.any(m4):
            continue
        sub, dist, det_h = sub[m4], dist[m4], det_h[m4]
        is_f = det_h > 0.0
        if np.any(is_f):
            sub_f = sub[is_f]
            min_tf[sub_f] = np.minimum(min_tf[sub_f], dist[is_f])
        if np.any(~is_f):
            sub_b = sub[~is_f]
            max_tb[sub_b] = np.maximum(max_tb[sub_b], dist[~is_f])
        newly_hit = min_tf[sub] < max_tb[sub]
        if np.any(newly_hit):
            hit[sub[newly_hit]] = True
            active = active[~hit[active]]
            if not len(active):
                return


def _trace_packet_bvh_solid(bvh, rox, roy, roz, dx, dy, dz, *, any_two_sided: bool = False):
    """Trace upward rays against `bvh`, returning boolean hit mask (solid `min_tf < max_tb`,
    or any two-sided hit when `any_two_sided=True`)."""
    import numpy as np

    node_lo, node_hi, node_left, node_right, node_start, node_count, a, e1, e2 = bvh
    invx, invy, invz = _safe_inv_dir_vec(dx), _safe_inv_dir_vec(dy), _safe_inv_dir_vec(dz)
    n_rays = len(dx)
    hit = np.zeros(n_rays, dtype=bool)
    min_tf = np.full(n_rays, np.inf, dtype=np.float64)
    max_tb = np.full(n_rays, -1.0, dtype=np.float64)
    all_idx = np.arange(n_rays, dtype=np.int32)
    root_m = _hit_aabb_vec(node_lo[0], node_hi[0], rox, roy, roz, invx, invy, invz, all_idx)
    root_idx = all_idx[root_m]
    if not len(root_idx):
        return hit
    stack = [(0, root_idx)]
    while stack:
        ni, idx = stack.pop()
        idx = idx[~hit[idx]]
        if not len(idx):
            continue
        left = node_left[ni]
        if left < 0:
            _leaf_solid_hit(
                idx, hit, min_tf, max_tb, node_start[ni], node_count[ni], a, e1, e2, rox, roy, roz, dx, dy, dz
            )
            if any_two_sided:
                hit[idx] |= np.isfinite(min_tf[idx]) | (max_tb[idx] >= 0.0)
            continue
        right = node_right[ni]
        rm = _hit_aabb_vec(node_lo[right], node_hi[right], rox, roy, roz, invx, invy, invz, idx)
        if np.any(rm):
            stack.append((right, idx[rm]))
        lm = _hit_aabb_vec(node_lo[left], node_hi[left], rox, roy, roz, invx, invy, invz, idx)
        if np.any(lm):
            stack.append((left, idx[lm]))
    return hit


def _tangent_basis(n_ok, nl):
    """Unit normal and smooth orthonormal tangent basis (Duff et al. 2017 / Frisvad 2012,
    singularity at n_y = -1 where no cosine-hemisphere ray points above the horizon; for
    n_y < 0 uses 1 + n_y = (n_x^2 + n_z^2) / (1 - n_y) to avoid cancellation), matching
    body_sky_internal.h IEEE-754 order."""
    import numpy as np

    nx, ny, nz = n_ok[:, 0] / nl, n_ok[:, 1] / nl, n_ok[:, 2] / nl
    upper = ny >= 0.0
    r2 = nx * nx + nz * nz
    ok = upper | (r2 > 1e-24)
    a_up = -1.0 / np.where(upper, 1.0 + ny, 1.0)
    a_dn = -(1.0 - ny) / np.where(~upper & (r2 > 1e-24), r2, 1.0)
    a = np.where(upper, a_up, np.where(r2 > 1e-24, a_dn, 0.0))
    b = (nx * nz) * a
    tx = np.where(ok, 1.0 + (nx * nx) * a, 1.0)
    ty = np.where(ok, -nx, 0.0)
    tz = np.where(ok, b, 0.0)
    btx = np.where(ok, -b, 0.0)
    bty = np.where(ok, nz, 0.0)
    btz = np.where(ok, -(1.0 + (nz * nz) * a), 1.0)
    return nx, ny, nz, tx, ty, tz, btx, bty, btz


def _body_sky_py(pts, nrm, tris, hemi, eps: float):
    """Pure-NumPy BVH single-sided sky visibility, bit-for-bit identical to body_sky.cpp."""
    import numpy as np

    n_rays = len(hemi)
    if n_rays <= 0:
        raise ValueError("rays must be positive")
    n_pts = len(pts)
    out = np.zeros(n_pts, dtype=np.float64)
    if n_pts == 0:
        return out
    valid_tri = tris[np.all(np.isfinite(tris), axis=(1, 2))] if len(tris) else tris
    bvh = _build_sky_bvh(valid_tri) if len(valid_tri) else None
    inv_rays = 1.0 / float(n_rays)
    hu, hv, hw = hemi[:, 0], hemi[:, 1], hemi[:, 2]
    # Spatially order finite vertices along length (z) so each chunk hits fewer BVH subtrees.
    finite = np.all(np.isfinite(pts), axis=1) & np.all(np.isfinite(nrm), axis=1)
    order_all = np.flatnonzero(finite)
    if len(order_all) > _BODY_SKY_CHUNK and bvh is not None:
        order_all = order_all[np.argsort(pts[order_all, 2], kind="mergesort")]

    for c0 in range(0, len(order_all), _BODY_SKY_CHUNK):
        chunk = order_all[c0 : c0 + _BODY_SKY_CHUNK]
        p_ok, n_ok = pts[chunk], nrm[chunk]
        nl = np.sqrt((n_ok[:, 0] * n_ok[:, 0] + n_ok[:, 1] * n_ok[:, 1]) + n_ok[:, 2] * n_ok[:, 2])
        pos_nl = nl > 0.0
        if not np.any(pos_nl):
            continue
        ok_idx = chunk[pos_nl]
        p_ok, n_ok, nl = p_ok[pos_nl], n_ok[pos_nl], nl[pos_nl]
        nx, ny, nz, tx, ty, tz, btx, bty, btz = _tangent_basis(n_ok, nl)
        dy_all = (hu[None, :] * ty[:, None] + hv[None, :] * bty[:, None]) + hw[None, :] * ny[:, None]
        up_v, up_r = np.nonzero(dy_all > 0.0)
        if not len(up_v):
            continue
        if bvh is None:
            out[ok_idx] = np.bincount(up_v, minlength=len(ok_idx)) * inv_rays
            continue
        ox, oy, oz = p_ok[:, 0] + nx * eps, p_ok[:, 1] + ny * eps, p_ok[:, 2] + nz * eps
        dx = (hu[up_r] * tx[up_v] + hv[up_r] * btx[up_v]) + hw[up_r] * nx[up_v]
        dy = dy_all[up_v, up_r]
        dz = (hu[up_r] * tz[up_v] + hv[up_r] * btz[up_v]) + hw[up_r] * nz[up_v]
        hit = _trace_packet_bvh_solid(bvh, ox[up_v], oy[up_v], oz[up_v], dx, dy, dz)
        out[ok_idx] = np.bincount(up_v[~hit], minlength=len(ok_idx)) * inv_rays
    return out


def body_sky(points, normals, triangles, *, rays: int = BODY_SKY_RAYS, eps: float = BODY_SKY_EPS) -> list[float]:
    """Solid entry-before-exit cosine-weighted sky visibility for body/cockpit vertices (#597, #895).

    Each vertex casts `rays` cosine-weighted hemisphere directions from `p + eps * unit(n)`.
    Rays pointing below the horizon (d_y <= 0) hit the ground plane (0); rays above the
    horizon are occluded iff they enter a front-facing triangle (`det > 1e-12`) and later
    exit a back-facing triangle (`det < -1e-12`, `min_t_front < max_t_back`).
    """
    import numpy as np

    from dsfforza import _accel

    hemi = _body_hemisphere(rays)
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    nrm = np.asarray(normals, dtype=np.float64).reshape(-1, 3)
    if not len(pts):
        return []
    tri = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)

    u_pts, u_nrm, inv = _dedup_pos_nrm(pts, nrm)
    vis = _accel.body_sky(u_pts, u_nrm, tri, hemi, eps)
    if vis is None:
        vis = _body_sky_py(u_pts, u_nrm, tri, hemi, eps)
    return vis[inv].tolist()


# Confirmed-static (FH1/FM4 media/shaders/Cars/shaders_v16.fxobj):
# - Glass ceramic frit (`black_glass`, `black_glass_breakable`) sits directly inside
#   Forza's glass group (FH1 #34..46, FM4 #32..42); `forza_materials` classifies them as
#   TRIM only so DSF renders windscreen/rear-glass frit opaque, not as a solid sky wall.
# - Floating badge/decal/overlay techniques (`badge_chrome` FH1 #174/FM4 #126,
#   `defrost_lines` FH1 #106/FM4 #100, `scaling_text` FH1 #220/FM4 #162,
#   `interior_banner` FH1 #179/FM4 #131, `gauge_emissive_alpha` FH1 #58) plus
#   `forza_materials.ALPHA_TESTED` sit 0.1-3 mm above exterior paint/glass or are
#   perforated alpha-cutout grilles; including them as solid occluders casts false
#   polygonal shadow stars onto paint and dashboards (#1026).
_EXTRA_NON_OCCLUDER_TECHNIQUES: frozenset[str] = frozenset(
    {
        "black_glass",
        "black_glass_breakable",
        "badge_chrome",
        "badge.fh4",  # FORZA_Decal coverage cutout, unlike the opaque badge_opaque.fh4.
        "cockpit_badge_emboss.fh4",  # FORZA_CockpitEmboss_LOD1 cutout, unlike cockpit_badge_emboss_opaque.fh4.
        "defrost_lines",
        "scaling_text",
        "interior_banner",
        "interior_banner.fh4",  # Kind-1 FORZA_Trim_LOD1 fractional alpha-blended FH4 windscreen banner / overlay.
        "gauge_emissive_alpha",
    }
)


@functools.cache
def _non_occluder_techniques() -> frozenset[str]:
    from dsfforza.convert import forza_materials as fm

    return _EXTRA_NON_OCCLUDER_TECHNIQUES | {t.lower() for t in fm.ALPHA_TESTED}


def _is_sky_occluder_material(material: str) -> bool:
    """True when `material` represents opaque solid bodywork that should occlude sky rays.

    Resolves `forza_materials.technique_source(material)` first because `decals.prepare_body`
    (`trim_art`) renames trim subsections to `dsf_trim_<kind>~<source>` before `body_skies`
    runs (e.g. `black_glass` -> `dsf_trim_gloss~black_glass`), and also checks the name with
    any `cockpit_` prefix stripped (#1026).
    """
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert import lenses

    if fm.classify(material)[0] in (fm.SKIP, fm.GLASS):
        return False
    source = fm.technique_source(material).lower()
    base = source.removeprefix("cockpit_")
    non_occ = _non_occluder_techniques()
    if source in non_occ or base in non_occ:
        return False
    if fm.classify(source)[0] in (fm.SKIP, fm.GLASS) or fm.classify(base)[0] in (fm.SKIP, fm.GLASS):
        return False
    return not (lenses.is_glass_technique(source) or lenses.is_glass_technique(base))


def body_occluder_triangles(sections, lod: int | None = None):
    """Opaque triangles of `sections` at `lod` (default: per-section finest positive LOD, or 0
    for LOD-0-only cockpit sections).

    Glass, glass ceramic frit (`black_glass*`), skipped/shadow techniques, and alpha-tested
    or floating decal/badge overlays are excluded, matching vanilla's body bake (#597, #1026).
    """
    import numpy as np

    from dsfforza.formats import carbin

    parts = []
    for sec in sections:
        sec_lod = min((s.lod for s in sec.subsections if s.lod > 0), default=0) if lod is None else lod
        for sub in sec.subsections:
            if sub.lod != sec_lod or not _is_sky_occluder_material(sub.material):
                continue
            tris = sub.tri_array()
            if not len(tris):
                continue
            pos = carbin.pool_arrays(sec.vertices_for(sub))[0]
            parts.append(pos[tris])
    return np.concatenate(parts) if parts else np.empty((0, 3, 3), dtype=np.float64)


def _collect_sky_pools(sec_tuple: tuple, lod_set: tuple[int, ...]):
    """Collect `{id(pool): pool}` and `{id(pool): [flat_tri_idx, ...]}` for `sec_tuple` at `lod_set`."""
    from dsfforza.convert import forza_materials as fm

    pools: dict[int, object] = {}
    used: dict[int, list] = {}
    for sec in sec_tuple:
        for sub in sec.subsections:
            # Native factory decals bypass the generic SKIP binding. Include their
            # vertices as sky receivers, never as occluders (as for other badges).
            if sub.lod not in lod_set or (
                fm.classify(sub.material)[0] == fm.SKIP and sub.material.lower() != "liverybadge"
            ):
                continue
            pool = sec.vertices_for(sub)
            if not pool:
                continue
            tris = sub.tri_array()
            if not len(tris):
                continue
            pid = id(pool)
            pools[pid] = pool
            used.setdefault(pid, []).append(tris.ravel())
    return pools, used


_BVH_CACHE: dict = {}
_BVH_CACHE_KEEP = 4


def _cached_sky_bvh(occ_secs: tuple, occluder_lod: int | None, occ_sig: tuple):
    from dsfforza import _accel

    if _accel.load() is None:
        return None
    occ_ids = tuple(id(s) for s in occ_secs)
    bvh_key = (occ_ids, occluder_lod)
    hit = _BVH_CACHE.get(bvh_key)
    if (
        hit is not None
        and hit[0][1] == occ_sig
        and not hit[1].closed
        and all(r() is s for r, s in zip(hit[0][0], occ_secs, strict=True))
    ):
        _BVH_CACHE[bvh_key] = _BVH_CACHE.pop(bvh_key)
        return hit[1]
    tri = body_occluder_triangles(occ_secs, occluder_lod)
    bvh = _accel.body_sky_bvh_create(tri)
    if bvh is None:
        return None
    while len(_BVH_CACHE) >= _BVH_CACHE_KEEP:
        _, old_bvh = _BVH_CACHE.pop(next(iter(_BVH_CACHE)))
        old_bvh.close()
    _BVH_CACHE[bvh_key] = ((tuple(weakref.ref(s) for s in occ_secs), occ_sig), bvh)
    return bvh


def _accel_threads() -> int:
    import os

    raw = os.environ.get("DSFFORZA_ACCEL_THREADS", "")
    if raw.isdigit():
        return max(1, min(16, int(raw)))
    return 1


def _run_body_sky(u_pts, u_nrm, tri, hemi, *, bvh=None):
    from dsfforza import _accel

    threads = _accel_threads()
    if bvh is not None:
        vis = _accel.body_sky_bvh_query(bvh, u_pts, u_nrm, hemi, BODY_SKY_EPS, threads=threads)
        if vis is not None:
            return vis
    vis = _accel.body_sky(u_pts, u_nrm, tri, hemi, BODY_SKY_EPS, threads=threads)
    return _body_sky_py(u_pts, u_nrm, tri, hemi, BODY_SKY_EPS) if vis is None else vis


def _sky_section_sig(sec_tuple: tuple, lod_set: tuple[int, ...] | None) -> tuple:
    """Lightweight geometry signature for `sec_tuple` at `lod_set` (or each section's finest
    positive LOD when `lod_set is None`, matching `body_occluder_triangles`) so in-place pool
    appends or subsection index rewrites invalidate `_body_sky_cache`."""
    sig = []
    for sec in sec_tuple:
        sec_lod = min((s.lod for s in sec.subsections if s.lod > 0), default=0) if lod_set is None else None
        for sub in sec.subsections:
            if lod_set is not None:
                if sub.lod not in lod_set:
                    continue
            elif sub.lod != sec_lod:
                continue
            pool = sec.vertices_for(sub)
            idx = getattr(sub, "indices", None)
            if idx is not None:
                idx_sig: object = (id(idx), len(idx), getattr(sub, "index_type", None))
            else:
                idx_sig = len(sub.tri_array()) if hasattr(sub, "tri_array") else len(sub.triangles())
            sig.append((id(sub), id(pool), len(pool) if pool is not None else 0, idx_sig))
    return tuple(sig)


def _scatter_sky_result(spans, flat, key, occ_refs, sec_tuple, occ_sig, sec_sig) -> dict[int, object]:
    import numpy as np

    out = {}
    for pid, total_n, idx, lo, hi in spans:
        arr = np.zeros(total_n, dtype=np.float64)
        arr[idx] = flat[lo:hi]
        out[pid] = arr
    if len(_body_sky_cache) >= _BODY_SKY_CACHE_KEEP:
        _body_sky_cache.clear()
    _body_sky_cache[key] = ((occ_refs, tuple(weakref.ref(s) for s in sec_tuple), occ_sig, sec_sig), out)
    return out


def body_skies_multi(groups, *, occluders, occluder_lod: int | None = None) -> list[dict[int, object]]:
    """Compute `body_skies(sections, lods, occluders=occluders, occluder_lod=occluder_lod)`
    for multiple `(sections, lods)` groups in a single BVH build and `_accel.body_sky` call."""
    import numpy as np

    from dsfforza.formats import carbin

    occ_secs = tuple(occluders)
    occ_ids = tuple(id(s) for s in occ_secs)
    occ_sig = _sky_section_sig(occ_secs, (int(occluder_lod),) if occluder_lod is not None else None)
    results: list[dict[int, object] | None] = [None] * len(groups)
    pending = []
    for gi, (sections, lods) in enumerate(groups):
        lod_set = (int(lods),) if isinstance(lods, int) else tuple(sorted({int(x) for x in lods}))
        sec_tuple = tuple(sections)
        sec_sig = _sky_section_sig(sec_tuple, lod_set)
        key = (occ_ids, occluder_lod, tuple(id(s) for s in sec_tuple), lod_set)
        hit = _body_sky_cache.get(key)
        if (
            hit is not None
            and hit[0][2] == occ_sig
            and hit[0][3] == sec_sig
            and all(r() is s for r, s in zip(hit[0][0], occ_secs, strict=True))
            and all(r() is s for r, s in zip(hit[0][1], sec_tuple, strict=True))
        ):
            results[gi] = hit[1]
            continue
        pools, used = _collect_sky_pools(sec_tuple, lod_set)
        if not pools:
            results[gi] = {}
        else:
            pending.append((gi, key, sec_tuple, sec_sig, pools, used))

    if not pending:
        return [r if r is not None else {} for r in results]

    pos_chunks, nrm_chunks, group_spans = [], [], []
    offset = 0
    for gi, key, sec_tuple, sec_sig, pools, used in pending:
        spans = []
        for pid, pool in pools.items():
            pos, nrm, _, _, _ = carbin.pool_arrays(pool)
            idx = np.unique(np.concatenate(used[pid]))
            pos_chunks.append(pos[idx])
            nrm_chunks.append(nrm[idx])
            spans.append((pid, len(pos), idx, offset, offset + len(idx)))
            offset += len(idx)
        group_spans.append((gi, key, sec_tuple, sec_sig, spans))

    u_pts, u_nrm, inv = _dedup_pos_nrm(np.concatenate(pos_chunks), np.concatenate(nrm_chunks))
    bvh = _cached_sky_bvh(occ_secs, occluder_lod, occ_sig)
    tri = None if bvh is not None else body_occluder_triangles(occ_secs, occluder_lod)
    flat = _run_body_sky(u_pts, u_nrm, tri, _body_hemisphere(BODY_SKY_RAYS), bvh=bvh)[inv]
    occ_refs = tuple(weakref.ref(s) for s in occ_secs)
    for gi, key, sec_tuple, sec_sig, spans in group_spans:
        results[gi] = _scatter_sky_result(spans, flat, key, occ_refs, sec_tuple, occ_sig, sec_sig)
    return [r if r is not None else {} for r in results]


def _vertices_touching_extra(p_pos, n_pos, hemi, extra_tri, extra_bvh):
    """Return local indices into `(p_pos, n_pos)` whose upward rays hit any triangle of
    `extra_tri` (front or back). Under entry-before-exit occlusion, a ray whose hit set on
    `extra_tri` is empty is guaranteed unchanged when `extra_tri` is unioned with `base_tri`."""
    import numpy as np

    from dsfforza import _accel

    finite = np.all(np.isfinite(p_pos), axis=1) & np.all(np.isfinite(n_pos), axis=1)
    ok_idx = np.flatnonzero(finite)
    if not len(ok_idx):
        return np.empty(0, dtype=np.int64)
    p_ok, n_ok = p_pos[ok_idx], n_pos[ok_idx]
    nl = np.sqrt((n_ok[:, 0] * n_ok[:, 0] + n_ok[:, 1] * n_ok[:, 1]) + n_ok[:, 2] * n_ok[:, 2])
    pos_nl = nl > 0.0
    if not np.any(pos_nl):
        return np.empty(0, dtype=np.int64)
    ok_idx, p_ok, n_ok, nl = ok_idx[pos_nl], p_ok[pos_nl], n_ok[pos_nl], nl[pos_nl]
    # Exact conservative cull against extra_tri's finite AABB:
    # 1. Every upward ray (dy > 0, t > 0) stays strictly above orig.y, so orig.y > ex_hi.y cannot hit.
    # 2. Every hemisphere ray satisfies dir . n > 0, so if the AABB support corner along n lies behind
    #    the tangent plane at orig ((support - orig) . n <= 0), no hemisphere ray can hit extra_tri.
    valid_extra = extra_tri[np.all(np.isfinite(extra_tri), axis=(1, 2))]
    if not len(valid_extra):
        return np.empty(0, dtype=np.int64)
    ex_lo = valid_extra.min(axis=(0, 1))
    ex_hi = valid_extra.max(axis=(0, 1))
    nx0 = n_ok[:, 0] / nl
    ny0 = n_ok[:, 1] / nl
    nz0 = n_ok[:, 2] / nl
    ox0 = p_ok[:, 0] + nx0 * BODY_SKY_EPS
    oy0 = p_ok[:, 1] + ny0 * BODY_SKY_EPS
    oz0 = p_ok[:, 2] + nz0 * BODY_SKY_EPS
    sx = np.where(nx0 >= 0.0, ex_hi[0], ex_lo[0])
    sy = np.where(ny0 >= 0.0, ex_hi[1], ex_lo[1])
    sz = np.where(nz0 >= 0.0, ex_hi[2], ex_lo[2])
    max_dot = (sx - ox0) * nx0 + (sy - oy0) * ny0 + (sz - oz0) * nz0
    cand = (oy0 <= ex_hi[1] + 1e-9) & (max_dot >= -1e-9)
    if not np.any(cand):
        return np.empty(0, dtype=np.int64)
    if not np.all(cand):
        ok_idx, p_ok, n_ok, nl = ok_idx[cand], p_ok[cand], n_ok[cand], nl[cand]
    nx, ny, nz, tx, ty, tz, btx, bty, btz = _tangent_basis(n_ok, nl)
    hu, hv, hw = hemi[:, 0], hemi[:, 1], hemi[:, 2]
    dy_all = (hu[None, :] * ty[:, None] + hv[None, :] * bty[:, None]) + hw[None, :] * ny[:, None]
    up_v, up_r = np.nonzero(dy_all > 0.0)
    if not len(up_v):
        return np.empty(0, dtype=np.int64)
    ox = p_ok[:, 0] + nx * BODY_SKY_EPS
    oy = p_ok[:, 1] + ny * BODY_SKY_EPS
    oz = p_ok[:, 2] + nz * BODY_SKY_EPS
    dx = (hu[up_r] * tx[up_v] + hv[up_r] * btx[up_v]) + hw[up_r] * nx[up_v]
    dy = dy_all[up_v, up_r]
    dz = (hu[up_r] * tz[up_v] + hv[up_r] * btz[up_v]) + hw[up_r] * nz[up_v]
    if extra_bvh is not None:
        origins = np.ascontiguousarray(np.column_stack((ox[up_v], oy[up_v], oz[up_v])), dtype=np.float64)
        dirs = np.ascontiguousarray(np.column_stack((dx, dy, dz)), dtype=np.float64)
        near = float(np.nextafter(_BODY_SKY_T_MIN, 0.0))
        hits = _accel.ray_hits_bvh(extra_bvh, origins, dirs, t_min=near, two_sided=True)
        if hits is not None:
            return ok_idx[np.unique(up_v[hits])]
    valid_tri = extra_tri[np.all(np.isfinite(extra_tri), axis=(1, 2))]
    if not len(valid_tri):
        return np.empty(0, dtype=np.int64)
    bvh_py = _build_sky_bvh(valid_tri)
    hits = _trace_packet_bvh_solid(bvh_py, ox[up_v], oy[up_v], oz[up_v], dx, dy, dz, any_two_sided=True)
    return ok_idx[np.unique(up_v[hits])]


def _refine_affected_sky(
    u_pts,
    u_nrm,
    u_base,
    affected,
    hemi,
    base_secs,
    extra_tri,
    occluder_lod: int | None,
    *,
    extra_bvh=None,
) -> None:
    import numpy as np

    from dsfforza import _accel

    if extra_bvh is not None:
        base_occ_sig = _sky_section_sig(base_secs, (int(occluder_lod),) if occluder_lod is not None else None)
        base_bvh = _cached_sky_bvh(base_secs, occluder_lod, base_occ_sig)
        if base_bvh is not None:
            vis = _accel.body_sky_bvh_query_union(
                base_bvh, extra_bvh, u_pts[affected], u_nrm[affected], hemi, BODY_SKY_EPS
            )
            if vis is not None:
                u_base[affected] = vis
                return
    base_tri = body_occluder_triangles(base_secs, occluder_lod)
    full_tri = np.concatenate((base_tri, extra_tri)) if len(base_tri) else extra_tri
    u_base[affected] = _run_body_sky(u_pts[affected], u_nrm[affected], full_tri, hemi)


def body_skies_refine(
    sections,
    lods,
    *,
    base_sky: dict[int, object],
    base_occluders,
    extra_occluders,
    occluder_lod: int | None = None,
) -> dict[int, object]:
    """Exact `body_skies(sections, lods, occluders=(*base_occluders, *extra_occluders))`
    reusing `base_sky` (already traced against `base_occluders`) so only vertices whose rays
    can actually hit `extra_occluders` are re-traced against the union."""
    import numpy as np

    from dsfforza.formats import carbin

    extra_secs = tuple(extra_occluders)
    if not extra_secs:
        return base_sky
    extra_tri = body_occluder_triangles(extra_secs, occluder_lod)
    if not len(extra_tri):
        return base_sky

    lod_set = (int(lods),) if isinstance(lods, int) else tuple(sorted({int(x) for x in lods}))
    sec_tuple = tuple(sections)
    base_secs = tuple(base_occluders)
    all_occ = (*base_secs, *extra_secs)
    occ_sig = _sky_section_sig(all_occ, (int(occluder_lod),) if occluder_lod is not None else None)
    sec_sig = _sky_section_sig(sec_tuple, lod_set)
    key = (tuple(id(s) for s in all_occ), occluder_lod, tuple(id(s) for s in sec_tuple), lod_set)
    hit = _body_sky_cache.get(key)
    if (
        hit is not None
        and hit[0][2] == occ_sig
        and hit[0][3] == sec_sig
        and all(r() is s for r, s in zip(hit[0][0], all_occ, strict=True))
        and all(r() is s for r, s in zip(hit[0][1], sec_tuple, strict=True))
    ):
        return hit[1]
    pools, used = _collect_sky_pools(sec_tuple, lod_set)
    if not pools:
        return {}
    if any(pid not in base_sky or len(base_sky[pid]) != len(pool) for pid, pool in pools.items()):
        return body_skies(sec_tuple, lod_set, occluders=all_occ, occluder_lod=occluder_lod)

    pos_chunks, nrm_chunks, base_chunks, spans = [], [], [], []
    offset = 0
    for pid, pool in pools.items():
        pos, nrm, _, _, _ = carbin.pool_arrays(pool)
        idx = np.unique(np.concatenate(used[pid]))
        pos_chunks.append(pos[idx])
        nrm_chunks.append(nrm[idx])
        base_chunks.append(base_sky[pid][idx])
        spans.append((pid, len(pos), idx, offset, offset + len(idx)))
        offset += len(idx)

    u_pts, u_nrm, inv = _dedup_pos_nrm(np.concatenate(pos_chunks), np.concatenate(nrm_chunks))
    u_base = np.empty(len(u_pts), dtype=np.float64)
    u_base[inv] = np.concatenate(base_chunks)

    hemi = _body_hemisphere(BODY_SKY_RAYS)
    pos_idx = np.flatnonzero(u_base > 0.0)
    if len(pos_idx):
        from dsfforza import _accel

        p_pos = np.ascontiguousarray(u_pts[pos_idx], dtype=np.float64)
        n_pos = np.ascontiguousarray(u_nrm[pos_idx], dtype=np.float64)
        extra_bvh = _accel.body_sky_bvh_create(extra_tri) if _accel.load() is not None else None
        try:
            touch = _vertices_touching_extra(p_pos, n_pos, hemi, extra_tri, extra_bvh)
            affected = pos_idx[touch]
            if len(affected):
                _refine_affected_sky(
                    u_pts, u_nrm, u_base, affected, hemi, base_secs, extra_tri, occluder_lod, extra_bvh=extra_bvh
                )
        finally:
            if extra_bvh is not None:
                extra_bvh.close()

    return _scatter_sky_result(
        spans, u_base[inv], key, tuple(weakref.ref(s) for s in all_occ), sec_tuple, occ_sig, sec_sig
    )


def body_skies(sections, lods, *, occluders=None, occluder_lod: int | None = None) -> dict[int, object]:
    """`{id(pool): float64 ndarray (len(pool),)}` of single-sided sky visibility for `sections`
    at `lods` (an int or iterable of ints), traced against `occluders` (default: `sections`).

    Works in Forza coordinates directly: Placement is a proper 180-degree rotation about +y,
    which preserves +y, triangle winding, and ray intersections identically.
    """
    return body_skies_multi(
        [(sections, lods)],
        occluders=sections if occluders is None else occluders,
        occluder_lod=occluder_lod,
    )[0]


# Glass UVs. Every vanilla glass submodel uses one of the shared glass materials
# GLOBAL_Glass / _LOD1 / _LOD5 (defined in SSIC, the archive's shared chunk),
# which all sample texture 00122b77dffa1227 (SSIC, DXT1 512 x 1024). Its four
# v bands are damage states: 0..0.25 clean, then light cracks, heavy cracks,
# shattered: the damage-aware glass techniques add 0.25 * floor(
# g_v4PerPanelData[s9 byte 1].y) to v (confirmed-static, src/dsfforza/convert/glass.py).
# Within the clean band:
#   u 0.12..1:       exterior glass, flat except the rear-window defroster
#                    lines (u 0.17..0.62, v 0.13..0.23);
#   u 0..0.12:       the strip GLOBAL_Glass_LOD5 (interior glass) samples:
#                    a grey smear texture at v 0..0.06, flat black at
#                    v 0.06..0.125 and at u 0.06..0.12, v 0.125..0.25, a dark
#                    red block at u 0..0.06, v 0.125..0.25.
# Vanilla interior windows use that strip in three layers (src/dsfforza/convert/glass.py,
# "interior glass"): a smear surface (states 0-2; the windscreen only along
# its top and pillars), crack-line slivers on the red block (states 1-2) and
# rim shards on the black blocks (state 3). The pixel shader discards texels
# with blue < 0.01, so each layer shows only in its states. A single smear
# patch would disappear in state 3 and never show the crack lines.
# With glass_rect=INTERIOR_GLASS_RECT add_geometry rebuilds each window in
# the vanilla layout (glass.InteriorGlass). With glass_rect=GLASS_RECT
# add_geometry maps each window by its shape onto its panel slot (windscreen,
# rear window, side glass; src/dsfforza/convert/glass.py), so the cracks and the shattered
# hole of each damage state line up with the window.
GLASS_RECT = (0.14, 0.98, 0.004, 0.12)  # exterior/full: selects the slot mapping
INTERIOR_GLASS_RECT = (0.0664, 0.0859, 0.0371, 0.0469)  # interior: selects glass.InteriorGlass (vanilla layout)


def host_glass_links(stream, vehc: Entry, glass: tuple = (GLASS,)) -> dict[str, bytes]:
    """s9 bytes of the host's windscreen and rear-window glass, read from the
    host's own glass vertices (call before the geometry is replaced). Vanilla
    glass vertices are never bound to the chassis (0, 0): on the Desanne the
    windscreen carries (0, 5) (record 29, role 8), the rear window (0, 20)
    (record 61, role 8), side windows their doors, lamp glass the lamps.
    Returns {"front": s9, "rear": s9}: of the s9 groups of front/rear-facing
    glass ahead of / behind z = 0, the highest one (lamp glass sits lower).
    `glass`: the entry's glass material UIDs (the interior has its own)."""
    from dsfforza.formats import vehicle_mesh as vm

    drsp = child(child(vehc, "MDXN"), "DRSP")
    buffers, index_buffers, subs = {}, {}, []
    for e in drsp.children:
        if e.tag == "VXCK":
            hd = payload(stream, child(e, "VXHD"))
            buffers[hd[:8]] = vm.VertexBuffer(
                hd[:8],
                *struct.unpack_from("<II", hd, 8),
                vm.parse_vdcl(payload(stream, child(e, "VDCL"))),
                payload(stream, child(e, "VXDT")),
            )
        elif e.tag == "IXCK":
            index_buffers[payload(stream, child(e, "IXHD"))[:8]] = payload(stream, child(e, "IXDT"))
        elif e.tag == "SBMC":
            subs.append(payload(stream, child(e, "SBBH")))
    groups: dict[bytes, list] = {}
    for d in subs:
        vb = buffers.get(d[16:24])
        if d[8:16] not in glass or vb is None or vb.stride != 28:
            continue
        ib = index_buffers[d[0x30:0x38]]
        (base,) = struct.unpack_from("<I", d, 0x20)
        first, count = struct.unpack_from("<II", d, 0x38)
        e9, e5 = vb.element(9), vb.element(5)
        for t in range(first, first + count):
            i = base + struct.unpack_from("<H", ib, t * 2)[0]
            s9 = bytes(vb.read(e9, i))
            if s9[:2] == bytes(2):
                continue
            b0, b1 = vb.read(e5, i)[:2]
            polar, azimuth = (b0 - 128) / 127 * math.pi, (b1 - 128) / 128 * math.pi
            nx, nz = math.sin(polar) * math.sin(azimuth), math.sin(polar) * math.cos(azimuth)
            g = groups.setdefault(s9, [0, 0.0, 0.0, 0.0, 0.0])
            g[0] += 1
            g[1] += vm.position(vb, i)[2]
            g[2] += abs(nx)
            g[3] += abs(nz)
            g[4] += vm.position(vb, i)[1]
    facing = [(g[1] / g[0], g[4] / g[0], s9) for s9, g in groups.items() if g[3] > g[2] and g[0] >= 6]
    out = {}
    for name, half in (("front", [f for f in facing if f[0] > 0]), ("rear", [f for f in facing if f[0] < 0])):
        if half:
            out[name] = max(half, key=lambda f: f[1])[2]
    return out


def glass_link(links: dict, section: str, pts, normals, default: bytes) -> bytes:
    """Front-/rear-facing glass triangles in the cabin go to the windscreen /
    rear-window record; side windows and lamp glass keep `default`."""
    # A rotating door's pane can include a slide or edge facing along the car.
    if section in ("glassLF", "glassRF") and section in links:
        return links[section]
    # Paired FH4 windows already have the exterior section's damage
    # record. Their vent and roof normals can point along the car.
    if "light" in section.lower() or (section.startswith("glass") and section.endswith("_fh4")):
        return default
    n = [sum(c[a] for c in normals) for a in range(3)]
    if abs(n[2]) < abs(n[0]):
        return default  # side window
    z = sum(p[2] for p in pts) / len(pts)
    return links.get("front" if z > 0 else "rear", default)


def interior_glass_skin(dmg, car, opts) -> dict[str, bytes]:
    """Section name -> s9 bytes for the interior entry's glass sections: the
    panel the damage plan put that window on in the full entry (vanilla
    interiors bind their glass like the exterior: windscreen (0, 5), door
    glass on its door). Glass on the chassis showed the chassis record's
    crack state, so a knocked car lost its interior windscreen. {} without
    --damage."""
    if dmg is None:
        return {}
    from collections import Counter

    from dsfforza.convert.damage.host import glass_name

    lod = min(opts.lods.values())
    # lexan* too: the exterior puts lexanF on the glass record like glassF (#411)
    glass_sections = [s for s in car.body if glass_name(s.name).startswith("glass")]
    assign = dmg.assignment(car.body, lod)
    owner = {id(sub): s.name for s in glass_sections for sub in s.subsections}
    votes: dict[str, Counter] = {}
    for (sid, _), pair in assign.items():
        if sid in owner:
            votes.setdefault(owner[sid], Counter())[pair] += 1
    # dmg.bound: door glass keeps the door's crack state but not its swing,
    # like the exterior door it sits in (damage.DamagePlan.bound).
    skin = {name: bytes((*dmg.bound(c.most_common(1)[0][0]), 0, 1)) for name, c in votes.items()}
    # A race car's cockpit carbin can name its glazing glass<suffix> where the main
    # carbin says lexan<suffix> (the Maserati MC12: cockpit glassF/LF/RF, body lexanF/
    # LF/RF): the same window (glass_name), so it takes that panel's binding, not
    # the chassis' (#459).
    for name in list(skin):
        if name.lower().startswith("lexan"):
            skin.setdefault("glass" + name[5:], skin[name])
    return skin
