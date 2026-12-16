"""Vertex encoding, baked lighting (sky and Forza AO), glass UVs and links, and Placement
(Forza space to the host's)."""

from __future__ import annotations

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
# sky term"). Across 140 four-wheeled vanilla exteriors, s0.w is single-sided
# cosine-weighted sky visibility at full scale 1: the fraction of a cosine-weighted
# hemisphere about the vertex normal whose rays clear front-facing opaque body
# triangles (glass and wheels excluded) and point above the horizon (d_y > 0; open
# limit (1 + n_y) / 2 from n_y = -1 to +1, zero ground bounce; the 0.10..0.25 values
# below n_y = -0.6 are flat artist constants on detachable bonnet/boot/door
# undersides, handled separately by damage/exposed.py).
#
# `body_sky` / `body_skies` bakes this exact integral on Forza's own geometry via a
# single-sided BVH ray trace (`dsff_body_sky` in tools/accel/src/body_sky.cpp),
# removing any reliance on Forza's multi-bounce L=1 SH PRT bytes (`extra4`/`extra8`)
# and handling pools without valid AO bytes (FM4 glass and lamp housings) uniformly.
# `vertex_sky` stays as the per-vertex analytical fallback (Forza AO x (1 + n_y) / 2,
# open default 1.0 matching vanilla exterior glass) for standalone callers without
# scene geometry.
FORZA_AO_FULL = 105  # Forza PRT c0 byte (~105..107 / 127) for a fully open vertex
DEFAULT_AO = 1.0  # open-hemisphere sky factor when no AO byte is present (vanilla exterior glass median 0.961)
SKY_FLOOR, SKY_RANGE = 0.0, 1.0  # cosine-weighted sky visibility above the horizon: (1 + n_y) / 2
BODY_SKY_RAYS = 32  # cosine-weighted Fibonacci hemisphere directions (RMSE 0.025 vs 256 rays)
BODY_SKY_EPS = 0.003  # m; ray-origin offset along unit normal (same 3 mm scale as wheels.WHEEL_AO_VOXEL)
_BODY_SKY_T_MIN = 1e-6
_BODY_SKY_DET_MIN = 1e-12
_BODY_SKY_CACHE_KEEP = 8
_ao_valid: dict[int, tuple[list, bool]] = {}  # id(pool) -> (the pool, so its id stays its own; valid)
AO_VALID_KEEP = 1024  # pools remembered (a car has a few hundred)
_body_hemi_cache: dict[int, object] = {}
_body_sky_cache: dict[tuple, tuple[tuple, dict]] = {}


def _pool_has_ao(pool) -> bool:
    hit = _ao_valid.get(id(pool))
    if hit is None or hit[0] is not pool:
        if len(_ao_valid) >= AO_VALID_KEEP:
            _ao_valid.clear()
        arrays = getattr(pool, "_arrays", None)
        if arrays is not None and len(arrays[0]) == len(pool):
            ao = arrays[4]
            if ao is None or not len(ao):
                valid = False
            else:
                valid = int(ao.max()) <= FORZA_AO_FULL + 10 and len(set(ao.tolist())) >= 3
        else:
            values = {v.extra[0] for v in pool if v.extra}
            valid = bool(values) and max(values) <= FORZA_AO_FULL + 10 and len(values) >= 3
        hit = _ao_valid[id(pool)] = (pool, valid)
    return hit[1]


def vertex_sky(vertex, pool, normal_dsf) -> float:
    """Fallback per-vertex s0.w when no scene mesh is available: Forza AO x (1 + ny) / 2."""
    ao = min(1.0, vertex.extra[0] / FORZA_AO_FULL) if _pool_has_ao(pool) else DEFAULT_AO
    nx, ny, nz = normal_dsf
    length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
    up = (1 + ny / length) / 2
    return ao * (SKY_FLOOR + SKY_RANGE * up)


def _body_hemisphere(n: int):
    """`n` cosine-weighted Fibonacci hemisphere directions (z along normal)."""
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


def _ray_hits_any_tri(orig, direction, a, e1, e2, box_lo, box_hi) -> bool:
    """Single-sided Moller-Trumbore intersection (det > 1e-12, t >= 1e-6) against triangle arrays."""
    import numpy as np

    inv = np.where(np.abs(direction) > 1e-18, 1.0 / np.where(np.abs(direction) > 1e-18, direction, 1.0), 1e18)
    inv = np.where((np.abs(direction) <= 1e-18) & (direction < 0.0), -1e18, inv)
    t0 = (box_lo - orig) * inv
    t1 = (box_hi - orig) * inv
    tmin = np.maximum(
        np.maximum(np.minimum(t0[:, 0], t1[:, 0]), np.minimum(t0[:, 1], t1[:, 1])), np.minimum(t0[:, 2], t1[:, 2])
    )
    tmax = np.minimum(
        np.minimum(np.maximum(t0[:, 0], t1[:, 0]), np.maximum(t0[:, 1], t1[:, 1])), np.maximum(t0[:, 2], t1[:, 2])
    )
    cand = np.flatnonzero(tmax >= np.maximum(tmin, _BODY_SKY_T_MIN))
    if not len(cand):
        return False
    a_c, e1_c, e2_c = a[cand], e1[cand], e2[cand]
    pvec = np.cross(direction, e2_c)
    det = np.einsum("ij,ij->i", e1_c, pvec)
    ok = det > _BODY_SKY_DET_MIN
    if not np.any(ok):
        return False
    a_c, e1_c, e2_c, pvec, det = a_c[ok], e1_c[ok], e2_c[ok], pvec[ok], det[ok]
    inv_det = 1.0 / det
    tvec = orig - a_c
    u = np.einsum("ij,ij->i", tvec, pvec) * inv_det
    ok = (u >= 0.0) & (u <= 1.0)
    if not np.any(ok):
        return False
    tvec, e1_c, e2_c, inv_det, u = tvec[ok], e1_c[ok], e2_c[ok], inv_det[ok], u[ok]
    qvec = np.cross(tvec, e1_c)
    v = (qvec @ direction) * inv_det
    ok = (v >= 0.0) & (u + v <= 1.0)
    if not np.any(ok):
        return False
    dist = np.einsum("ij,ij->i", e2_c[ok], qvec[ok]) * inv_det[ok]
    return bool(np.any(dist >= _BODY_SKY_T_MIN))


def _body_sky_py(pts, nrm, tris, hemi, eps: float):
    """Pure-NumPy single-sided sky visibility, matching tools/accel/src/body_sky.cpp."""
    import numpy as np

    n_pts = len(pts)
    n_rays = len(hemi)
    out = np.zeros(n_pts, dtype=np.float64)
    if n_pts == 0:
        return out
    valid_tri = tris[np.all(np.isfinite(tris), axis=(1, 2))] if len(tris) else tris
    has_tris = len(valid_tri) > 0
    if has_tris:
        a = valid_tri[:, 0]
        e1 = valid_tri[:, 1] - a
        e2 = valid_tri[:, 2] - a
        box_lo = valid_tri.min(axis=1)
        box_hi = valid_tri.max(axis=1)
    else:
        a = e1 = e2 = box_lo = box_hi = None

    inv_rays = 1.0 / float(n_rays)
    for idx in range(n_pts):
        p = pts[idx]
        n = nrm[idx]
        if not (np.all(np.isfinite(p)) and np.all(np.isfinite(n))):
            continue
        nl = float(np.linalg.norm(n))
        if not (nl > 0.0):
            continue
        nu = n / nl
        orig = p + nu * eps
        helper = np.array((1.0, 0.0, 0.0)) if abs(nu[0]) < 0.9 else np.array((0.0, 1.0, 0.0))
        t = np.cross(nu, helper)
        t = t / float(np.linalg.norm(t))
        bt = np.cross(nu, t)
        dirs = hemi[:, 0:1] * t + hemi[:, 1:2] * bt + hemi[:, 2:3] * nu
        up = dirs[dirs[:, 1] > 0.0]
        if not len(up):
            continue
        if not has_tris:
            out[idx] = len(up) * inv_rays
            continue
        open_sky = sum(1 for d in up if not _ray_hits_any_tri(orig, d, a, e1, e2, box_lo, box_hi))
        out[idx] = open_sky * inv_rays
    return out


def body_sky(points, normals, triangles, *, rays: int = BODY_SKY_RAYS, eps: float = BODY_SKY_EPS) -> list[float]:
    """Single-sided cosine-weighted sky visibility for body/cockpit vertices (#597).

    Each vertex casts `rays` cosine-weighted hemisphere directions from `p + eps * unit(n)`.
    Rays pointing below the horizon (d_y <= 0) hit the ground plane (0); rays above the
    horizon score 1 iff they clear every front-facing triangle in `triangles`.
    """
    import numpy as np

    from dsfforza import _accel

    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    nrm = np.asarray(normals, dtype=np.float64).reshape(-1, 3)
    if not len(pts):
        return []
    tri = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    hemi = _body_hemisphere(rays)

    keys = np.round(np.concatenate((pts, nrm), axis=1), 4)
    _, first, inv = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    u_pts = np.ascontiguousarray(pts[first], dtype=np.float64)
    u_nrm = np.ascontiguousarray(nrm[first], dtype=np.float64)
    vis = _accel.body_sky(u_pts, u_nrm, tri, hemi, eps)
    if vis is None:
        vis = _body_sky_py(u_pts, u_nrm, tri, hemi, eps)
    return vis[inv].tolist()


def body_occluder_triangles(sections, lod: int | None = None):
    """Opaque triangles of `sections` at `lod` (default: per-section finest positive LOD, or 0
    for LOD-0-only cockpit sections).

    Glass and skipped/shadow techniques are excluded, matching vanilla's body bake and
    wheels.WheelArches.
    """
    import numpy as np

    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert import lenses
    from dsfforza.formats import carbin

    parts = []
    for sec in sections:
        sec_lod = min((s.lod for s in sec.subsections if s.lod > 0), default=0) if lod is None else lod
        for sub in sec.subsections:
            if (
                sub.lod != sec_lod
                or fm.classify(sub.material)[0] in (fm.SKIP, fm.GLASS)
                or lenses.is_glass_technique(sub.material)
            ):
                continue
            tris = sub.tri_array()
            if not len(tris):
                continue
            pos = carbin.pool_arrays(sec.vertices_for(sub))[0]
            parts.append(pos[tris])
    return np.concatenate(parts) if parts else np.empty((0, 3, 3), dtype=np.float64)


def body_skies(sections, lods, *, occluders=None, occluder_lod: int | None = None) -> dict[int, object]:
    """`{id(pool): float64 ndarray (len(pool),)}` of single-sided sky visibility for `sections`
    at `lods` (an int or iterable of ints), traced against `occluders` (default: `sections`).

    Works in Forza coordinates directly: Placement is a proper 180-degree rotation about +y,
    which preserves +y, triangle winding, and ray intersections identically.
    """
    import numpy as np

    from dsfforza import _accel
    from dsfforza.convert import forza_materials as fm
    from dsfforza.formats import carbin

    lod_set = (int(lods),) if isinstance(lods, int) else tuple(sorted({int(x) for x in lods}))
    occ_secs = tuple(sections if occluders is None else occluders)
    sec_tuple = tuple(sections)
    key = (tuple(id(s) for s in occ_secs), occluder_lod, tuple(id(s) for s in sec_tuple), lod_set)
    hit = _body_sky_cache.get(key)
    if hit is not None:
        occ_refs, sec_refs = hit[0]
        if all(r() is s for r, s in zip(occ_refs, occ_secs, strict=True)) and all(
            r() is s for r, s in zip(sec_refs, sec_tuple, strict=True)
        ):
            return hit[1]

    pools: dict[int, object] = {}
    used: dict[int, list] = {}
    for sec in sec_tuple:
        for sub in sec.subsections:
            if sub.lod not in lod_set or fm.classify(sub.material)[0] == fm.SKIP:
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

    if not pools:
        return {}

    pos_chunks, nrm_chunks, spans = [], [], []
    offset = 0
    for pid, pool in pools.items():
        pos, nrm, _, _, _ = carbin.pool_arrays(pool)
        idx = np.unique(np.concatenate(used[pid]))
        pos_chunks.append(pos[idx])
        nrm_chunks.append(nrm[idx])
        spans.append((pid, len(pos), idx, offset, offset + len(idx)))
        offset += len(idx)

    all_pos = np.concatenate(pos_chunks)
    all_nrm = np.concatenate(nrm_chunks)
    tri = body_occluder_triangles(occ_secs, occluder_lod)
    hemi = _body_hemisphere(BODY_SKY_RAYS)

    dedup_keys = np.round(np.concatenate((all_pos, all_nrm), axis=1), 4)
    _, first, inv = np.unique(dedup_keys, axis=0, return_index=True, return_inverse=True)
    u_pts = np.ascontiguousarray(all_pos[first], dtype=np.float64)
    u_nrm = np.ascontiguousarray(all_nrm[first], dtype=np.float64)
    vis = _accel.body_sky(u_pts, u_nrm, tri, hemi, BODY_SKY_EPS)
    if vis is None:
        vis = _body_sky_py(u_pts, u_nrm, tri, hemi, BODY_SKY_EPS)
    flat = vis[inv]
    out = {}
    for pid, total_n, idx, lo, hi in spans:
        arr = np.zeros(total_n, dtype=np.float64)
        arr[idx] = flat[lo:hi]
        out[pid] = arr

    if len(_body_sky_cache) >= _BODY_SKY_CACHE_KEEP:
        _body_sky_cache.clear()
    _body_sky_cache[key] = (
        (tuple(weakref.ref(s) for s in occ_secs), tuple(weakref.ref(s) for s in sec_tuple)),
        out,
    )
    return out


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
# with blue < 0.01, so each layer shows only in its states. Converted cockpits
# first spread Forza's UVs over the smear (broad white streaks, M5,
# img/fix3-m5-cockpit.png), then sat in the black block (no glass in states
# 0-2, stretched shard streaks in 3), then in a 10 x 10 texel smear patch
# (uniform in states 0-2, gone in 3: no cracks ever showed from the cockpit).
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
    if "light" in section.lower():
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
