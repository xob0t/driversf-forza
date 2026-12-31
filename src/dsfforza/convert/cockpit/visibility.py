"""What the driver can see: decimated shells, ray hits, the software rasteriser behind
visible_triangles and culling."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert._geom import ray_hit
from dsfforza.convert.cockpit.geometry import CockpitFit, PopupPanel, Wheel, _cross, _dot, _norm, _scale, _sub
from dsfforza.formats import carbin


def _decimate_section_scalar(section: carbin.Section, cell: float, *, lod: int = 0) -> carbin.Section:
    import copy

    out = copy.copy(section)
    pool = section.lod0_vertices if lod == 0 else section.lod_vertices
    verts: list = []
    subs = []
    for sub in section.subsections:
        if sub.lod != lod:
            if lod == 0:
                subs.append(sub)
            continue
        mapping: dict = {}
        kept_idx: list[int] = []
        for a, b, c in sub.triangles():
            ids = []
            for idx in (a, b, c):
                v = pool[idx]
                k = (
                    round(v.position[0] / cell),
                    round(v.position[1] / cell),
                    round(v.position[2] / cell),
                    round(v.normal[0] * 2.0),
                    round(v.normal[1] * 2.0),
                    round(v.normal[2] * 2.0),
                )
                nid = mapping.get(k)
                if nid is None:
                    nid = len(verts)
                    mapping[k] = nid
                    verts.append(v)
                ids.append(nid)
            if len(set(ids)) == 3:
                kept_idx.extend(ids)
        s2 = copy.copy(sub)
        s2.index_type = 4
        s2.indices = kept_idx
        s2._triangles = None
        subs.append(s2)
    if lod == 0:
        out.lod0_vertices = verts
    else:
        out.lod_vertices = verts
    out.subsections = subs
    return out


def _decimate_empty_pool(section: carbin.Section, *, lod: int = 0) -> carbin.Section:
    import copy

    import numpy as np

    out = copy.copy(section)
    if lod == 0:
        out.lod0_vertices = []
    else:
        out.lod_vertices = []
    subs = []
    for sub in section.subsections:
        if sub.lod != lod:
            if lod == 0:
                subs.append(sub)
            continue
        s2 = copy.copy(sub)
        s2.index_type = 4
        s2.indices = []
        s2._triangles = (s2.indices, 4, 0, (), np.empty((0, 3), dtype=np.int32))
        subs.append(s2)
    out.subsections = subs
    return out


def _decimate_pool_keys(pos: np.ndarray, nrm: np.ndarray, cell: float) -> np.ndarray | None:
    pos_scaled = np.rint(pos / cell)
    nrm_scaled = np.rint(nrm * 2.0)
    max_i64 = float(1 << 52)
    if not (
        np.isfinite(pos_scaled).all()
        and np.isfinite(nrm_scaled).all()
        and float(np.abs(pos_scaled).max()) <= max_i64
        and float(np.abs(nrm_scaled).max()) <= max_i64
    ):
        return None
    qpos = pos_scaled.astype(np.int64)
    qnrm = nrm_scaled.astype(np.int64)
    pos_ok = bool((qpos >= -131072).all() and (qpos < 131072).all())
    nrm_ok = bool((qnrm >= -4).all() and (qnrm < 4).all())
    if pos_ok and nrm_ok:
        return (
            ((qpos[:, 0] + 131072) << 45)
            | ((qpos[:, 1] + 131072) << 27)
            | ((qpos[:, 2] + 131072) << 9)
            | ((qnrm[:, 0] + 4) << 6)
            | ((qnrm[:, 1] + 4) << 3)
            | (qnrm[:, 2] + 4)
        )
    packed = np.ascontiguousarray(np.concatenate((qpos, qnrm), axis=1))
    return packed.view(np.dtype((np.void, packed.dtype.itemsize * 6))).ravel()


def decimate_section(section: carbin.Section, cell: float, *, lod: int = 0) -> carbin.Section:
    """Vertex clustering: snap `lod` vertices to a `cell` grid per (subsection
    material, rounded normal), keep one representative each, drop collapsed
    triangles. Crude, but keeps UVs per material."""
    import copy

    if cell <= 0:
        return section
    pool = section.lod0_vertices if lod == 0 else section.lod_vertices
    if not pool:
        return _decimate_empty_pool(section, lod=lod)
    out = copy.copy(section)
    pos, nrm, uv0, uv1, ao = carbin.pool_arrays(pool)
    pool_keys = _decimate_pool_keys(pos, nrm, cell)
    if pool_keys is None:
        return _decimate_section_scalar(section, cell, lod=lod)
    chosen_parts: list[np.ndarray] = []
    subs = []
    base = 0
    for sub in section.subsections:
        if sub.lod != lod:
            if lod == 0:
                subs.append(sub)
            continue
        tri = carbin.sub_tri_array(sub)
        s2 = copy.copy(sub)
        s2.index_type = 4
        if not len(tri):
            s2.indices = []
            s2._triangles = (s2.indices, 4, 0, (), np.empty((0, 3), dtype=np.int32))
            subs.append(s2)
            continue
        flat = tri.ravel()
        fkeys = pool_keys[flat]
        _, first_pos, inv = np.unique(fkeys, return_index=True, return_inverse=True)
        order = np.argsort(first_pos)
        rank = np.empty_like(order)
        rank[order] = np.arange(len(order), dtype=order.dtype)
        local_ids = rank[inv]
        rep_orig = flat[first_pos[order]]
        chosen_parts.append(rep_orig)
        ids3 = local_ids.reshape(-1, 3)
        keep = (ids3[:, 0] != ids3[:, 1]) & (ids3[:, 0] != ids3[:, 2]) & (ids3[:, 1] != ids3[:, 2])
        kept = (ids3[keep] + base).astype(np.int32, copy=False)
        s2.indices = kept.ravel().tolist()
        s2._triangles = (s2.indices, 4, len(s2.indices), None, kept)
        base += len(rep_orig)
        subs.append(s2)
    if chosen_parts:
        chosen = chosen_parts[0] if len(chosen_parts) == 1 else np.concatenate(chosen_parts)
        new_arrays = (
            pos[chosen],
            nrm[chosen],
            uv0[chosen],
            uv1[chosen],
            ao[chosen] if ao is not None else None,
        )
        if isinstance(pool, carbin._VertexPool) and pool._items is None:
            extra_arr = pool._extra_arr[chosen] if pool._extra_arr is not None else None
            quats = pool.quaternions[chosen] if pool.quaternions is not None else None
            new_pool: object = carbin._VertexPool(
                None,
                new_arrays,
                extra_arr=extra_arr,
                position_step=pool._position_step,
                quaternions=quats,
            )
        else:
            new_verts = [pool[i] for i in chosen.tolist()]
            new_pool = carbin._VertexPool(new_verts, new_arrays)
    else:
        new_pool = []
    if lod == 0:
        out.lod0_vertices = new_pool
    else:
        out.lod_vertices = new_pool
    out.subsections = subs
    return out


CUBE_FACES = [  # (axis, sign): view direction of each cube-map face
    (0, 1),
    (0, -1),
    (1, 1),
    (1, -1),
    (2, 1),
    (2, -1),
]


def _ray_hit(origin, direction, tri) -> float | None:
    return ray_hit(origin, direction, tri, dot=_dot)


# Rays from the eye (Forza space, front -z) that must reach the windscreen.
# A 3 x 3 fan, 0 to 11 deg up and 17 deg either side: single rays catch the
# cowl, the frit band or a sun strip (black_glass) on cars whose windscreen is open.
WINDSCREEN_RAYS = [_norm((x, y, -1.0)) for x in (-0.3, 0.0, 0.3) for y in (0.0, 0.1, 0.2)]


def _shell_lod_tris_array(shell: list[carbin.Section], lod: int, *, skip_glass: bool) -> np.ndarray:
    chunks = []
    for s in shell:
        for sub in s.subsections:
            if sub.lod != lod:
                continue
            if skip_glass and fm.classify(sub.material)[0] == fm.GLASS:
                continue
            pool = s.vertices_for(sub)
            if hasattr(sub, "tri_array"):
                idx = sub.tri_array()
                if len(idx):
                    pos, *_ = carbin.pool_arrays(pool)
                    chunks.append(pos[idx])
            else:
                ts = sub.triangles()
                if ts:
                    chunks.append(np.array([[pool[i].position for i in t] for t in ts], dtype=np.float64))
    if not chunks:
        return np.empty((0, 3, 3), dtype=np.float64)
    return np.ascontiguousarray(np.concatenate(chunks, axis=0), dtype=np.float64)


def shell_blocks_view(shell: list[carbin.Section], lod: int, eye, reach: float = 2.5) -> bool:
    """Does the shell at `lod` close the windscreen (two thirds of the rays
    from the eye stopped within `reach`)? Some main carbins close the window
    openings at their coarsest LOD (FH1 Dodge Durango, Chevrolet Express:
    LOD 5 body)."""
    from dsfforza import _accel

    tri_arr = _shell_lod_tris_array(shell, lod, skip_glass=True)
    if not len(tri_arr):
        return False
    bvh = _accel.body_sky_bvh_create(tri_arr)
    if bvh is not None:
        try:
            origins = np.broadcast_to(np.asarray(eye, dtype=np.float64), (len(WINDSCREEN_RAYS), 3))
            dirs = np.asarray(WINDSCREEN_RAYS, dtype=np.float64)
            hits = bvh.ray_hits(origins, dirs, t_max=reach, two_sided=True, compensated_dot=True, inclusive_max=False)
        finally:
            bvh.close()
        if hits is not None:
            return int(hits.sum()) * 3 >= len(WINDSCREEN_RAYS) * 2
    tris = tri_arr.tolist()
    stopped = sum(
        1 for ray in WINDSCREEN_RAYS if any((d := _ray_hit(eye, ray, tri)) is not None and d < reach for tri in tris)
    )
    return stopped * 3 >= len(WINDSCREEN_RAYS) * 2


def wheel_targets(wheel: Wheel) -> list[tuple]:
    """The steering wheel's hub and eight points around its rim (Forza space)."""
    a = wheel.axis
    t = _norm(_cross(a, (1.0, 0.0, 0.0)) if abs(a[0]) < 0.9 else _cross(a, (0.0, 1.0, 0.0)))
    b = _cross(a, t)
    rim = [
        tuple(wheel.centre[k] + wheel.radius * (math.cos(th) * t[k] + math.sin(th) * b[k]) for k in range(3))
        for th in (i * math.pi / 4 for i in range(8))
    ]
    return [wheel.centre] + rim


def shell_lids_cockpit(shell: list[carbin.Section], lod: int, eye, wheel: Wheel, margin: float = 0.02) -> int:
    """How many rays from the eye to the steering wheel (wheel_targets) the
    shell at `lod` stops before they reach it, glass included. Open cars' main
    carbins close the cockpit with a lid at their coarsest LOD (Audi R10, R15:
    a flat body panel at the height of the wheel's top), which the
    windscreen rays pass over."""
    from dsfforza import _accel

    targets = wheel_targets(wheel)
    lo = np.array([min(p[k] for p in [eye, *targets]) for k in range(3)], dtype=np.float64)
    hi = np.array([max(p[k] for p in [eye, *targets]) for k in range(3)], dtype=np.float64)
    tri_arr = _shell_lod_tris_array(shell, lod, skip_glass=False)
    if not len(tri_arr):
        return 0
    in_box = ((tri_arr.min(axis=1) <= hi) & (tri_arr.max(axis=1) >= lo)).all(axis=1)
    tri_arr = np.ascontiguousarray(tri_arr[in_box], dtype=np.float64)
    if not len(tri_arr):
        return 0
    rays_list = []
    tmax_list = []
    for p in targets:
        d = _sub(p, eye)
        length = math.sqrt(_dot(d, d))
        rays_list.append(_scale(d, 1 / length))
        tmax_list.append(length - margin)
    bvh = _accel.body_sky_bvh_create(tri_arr)
    if bvh is not None:
        try:
            origins = np.broadcast_to(np.asarray(eye, dtype=np.float64), (len(targets), 3))
            dirs = np.asarray(rays_list, dtype=np.float64)
            tmax_arr = np.asarray(tmax_list, dtype=np.float64)
            hits = bvh.ray_hits(
                origins, dirs, t_max=tmax_arr, two_sided=True, compensated_dot=True, inclusive_max=False
            )
        finally:
            bvh.close()
        if hits is not None:
            return int(hits.sum())
    tris = tri_arr.tolist()
    stopped = 0
    for ray, tmax in zip(rays_list, tmax_list, strict=True):
        if any((h := _ray_hit(eye, ray, tri)) is not None and h < tmax for tri in tris):
            stopped += 1
    return stopped


LID_RAYS = 3  # eye-to-wheel rays (of 9) a shell may stop before it counts as a lid


def shell_closes(shell: list[carbin.Section], lod: int, cf: CockpitFit) -> str | None:
    """What the shell at `lod` closes from the eye: "windscreen"
    (shell_blocks_view), "cockpit" (shell_lids_cockpit) or None."""
    if shell_blocks_view(shell, lod, cf.eye):
        return "windscreen"
    if shell_lids_cockpit(shell, lod, cf.eye, cf.wheel) >= LID_RAYS:
        return "cockpit"
    return None


NEAR_PLANE = 0.01  # m, cube-face near plane for the visibility pass
# Confirmed-static (Driver.exe 1.04 cockpit camera):
# - 0x005b84c2..0x005b8870: 3D G-force sway vector is clamped to Euclidean norm
#   <= [0x00f08c88] = 0.10 m, with vertical component scaled by 1 + [0x00f08c94]
#   = 1 + (-1.7) = -0.7 (|dx| <= 0.10 m, |dy| <= 0.07 m, |dz| <= 0.10 m).
# - 0x005b6660..0x005b6792, 0x005b8a3e..0x005b8b06, 0x008d4470: the speed term
#   advances along yawed forward (+Z DSF / -Z Forza) by p542 * s * (1 - |u|),
#   combining with parked right look to dZ_DSF <= max(p583, p542 * s) across all
#   150 vanilla hosts (research/cockpit.md, #937). Retain the existing rearward
#   samples for compatibility.
# - 0x005b8159..0x005b82a7: right look advances along neutral forward by
#   clamp(-look, 0, 1) * p583. Confirmed in both seats (research/cockpit.md, #937).
# - 0x005b6c20: collision-spring clamp keeps x=0, y in [-p462, +p461] = +-0.125 m,
#   z in [-p418, +p419] = [-0.30, +0.125] m; longitudinal surge 0x005b6a50 params
#   (p442/446/447/449/450) are 0 on 150/150 vanilla hosts.
GFORCE_SWAY_MAX = 0.10
GFORCE_SWAY_Y_SCALE = 0.7
COLLISION_SPRING_Y_DEFAULT = 0.125  # Driver.exe 0x005b6c20 VO3D p461 (0.125 m on 150/150 vanilla hosts)
SPEED_PULLBACK_DEFAULT = 0.20
SPEED_PULLBACK_MAX = 0.275  # 150-host max of max(p542, p583) (host 286)


def cull_offsets(vo3d_data: bytes | None = None) -> list[tuple[float, float, float]]:
    """Forza-space eye samples in metres. Keep the sway and rearward samples,
    and when the host is known add the parked full-right eye (p583), the
    steady-state driving forward eye (p542) when it extends past sway and p583,
    and the combined vertical sway (+dy) / collision-spring (+p461) + forward
    speed-advance (-p542) corners that Driver.exe sums simultaneously."""
    pullback = SPEED_PULLBACK_MAX
    p542 = 0.0
    p583 = 0.0
    p461 = 0.0
    if vo3d_data is not None:
        from dsfforza.formats.vo3d import VO3D

        v = VO3D.parse(vo3d_data)
        p542 = float(v.get(542))
        p583 = float(v.get(583))
        p461 = float(v.get(461))
        if p542 > 0.0 or p583 > 0.0:
            pullback = max(0.0, p542, p583)
    dy = round(GFORCE_SWAY_MAX * GFORCE_SWAY_Y_SCALE, 6)
    pb = round(pullback, 6)
    offsets = [
        (0.0, 0.0, 0.0),
        (GFORCE_SWAY_MAX, 0.0, 0.0),
        (-GFORCE_SWAY_MAX, 0.0, 0.0),
        (0.0, dy, 0.0),
        (0.0, -dy, 0.0),
        (0.0, 0.0, -GFORCE_SWAY_MAX),
        (0.0, 0.0, GFORCE_SWAY_MAX),
    ]
    if pb > 0.0:
        offsets.extend(
            [
                (0.0, 0.0, round(pb + GFORCE_SWAY_MAX, 6)),
                (GFORCE_SWAY_MAX, 0.0, pb),
                (-GFORCE_SWAY_MAX, 0.0, pb),
                (0.0, dy, pb),
                (0.0, -dy, pb),
            ]
        )
    # camera_params sets a level target along DSF +Z, hence Forza -Z for either seat.
    p583_r = round(p583, 6)
    right_eye = (0.0, 0.0, -p583_r)
    if right_eye not in offsets:
        offsets.append(right_eye)
    # Steady-state speed advance (0x005b6660..0x005b6792, 0x005b8a3e..0x005b8b06, 0x008d4470):
    # advances forward (+Z DSF / -Z Forza) by p542 * s * (1 - |u|), bounded by max(p583, p542).
    p542_r = round(p542, 6)
    if p542_r > max(GFORCE_SWAY_MAX, p583_r):
        offsets.append((0.0, 0.0, -p542_r))
    # Combined vertical sway (+dy, 0x005b84c2) / collision spring (+p461, 0x005b6c20)
    # with forward speed advance (-p542, 0x005b6660): Driver.exe sums these simultaneously.
    if p542_r > 0.0:
        for corner in ((0.0, dy, -p542_r), (0.0, round(p461, 6), -p542_r)):
            if corner[1] > 0.0 and corner not in offsets:
                offsets.append(corner)
    return offsets


CULL_OFFSETS = cull_offsets()


def _clip_near(poly: list[tuple], near: float = NEAR_PLANE) -> list[tuple]:
    """Clip a polygon of (u, v, z) points to z >= near (Sutherland-Hodgman, one plane)."""
    out = []
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        ina, inb = a[2] >= near, b[2] >= near
        if ina:
            out.append(a)
        if ina != inb:
            t = (near - a[2]) / (b[2] - a[2])
            out.append(tuple(a[k] + (b[k] - a[k]) * t for k in range(3)))
    return out


def _face_parts(r, axis: int, sign: int, half: float) -> list[list[tuple]]:
    """A triangle relative to the eye, projected on the cube-map face looking
    along `sign` x `axis`: screen triangles of (x, y, 1 / z), clipped at
    NEAR_PLANE where it crosses it; none if it lies behind."""
    u_axis, v_axis = [a for a in range(3) if a != axis]
    face = [(p[u_axis], p[v_axis], sign * p[axis]) for p in r]
    if max(z for _, _, z in face) < NEAR_PLANE:
        return []
    if min(z for _, _, z in face) < NEAR_PLANE:
        poly = _clip_near(face)
        parts = [(poly[0], poly[i], poly[i + 1]) for i in range(1, len(poly) - 1)]
    else:
        parts = [face]
    return [[(half + half * u / z, half - half * v / z, 1 / z) for u, v, z in part] for part in parts]


def _screen_parts(rel, axis: int, sign: int, half: float, skip=None, *, frustum_cull: bool = False):
    """_face_parts for many triangles at once: rel (T, 3, 3) eye-relative points
    (or a 3-tuple of contiguous (T, 3) coordinate arrays).
    Returns (parts (P, 3, 3) of screen (x, y, 1 / z), owner (P,) triangle index),
    ordered by triangle, then part. The same float operations as _face_parts; the
    triangles crossing the near plane are clipped as _clip_near_many does.
    With frustum_cull=True, whole triangles guaranteed outside [0, 2*half) are skipped
    before projection and sorting."""
    import numpy as np

    u_axis, v_axis = [a for a in range(3) if a != axis]
    if isinstance(rel, tuple):
        u_all, v_all, a_all = rel[u_axis], rel[v_axis], rel[axis]
    else:
        u_all, v_all, a_all = rel[:, :, u_axis], rel[:, :, v_axis], rel[:, :, axis]
    z = a_all if sign == 1 else -a_all
    z0, z1, z2 = z[:, 0], z[:, 1], z[:, 2]
    live = np.maximum(np.maximum(z0, z1), z2) >= NEAR_PLANE
    if skip is not None:
        live &= ~skip
    crossing = live & (np.minimum(np.minimum(z0, z1), z2) < NEAR_PLANE)
    whole_mask = live & ~crossing
    if whole_mask.any():
        whole_idx = np.flatnonzero(whole_mask)
        u_w = u_all[whole_idx]
        v_w = v_all[whole_idx]
        z_w = z[whole_idx]
        if frustum_cull:
            zm = z_w * (1.0 + 2.0 / half)
            off = (
                ((u_w[:, 0] < -zm[:, 0]) & (u_w[:, 1] < -zm[:, 1]) & (u_w[:, 2] < -zm[:, 2]))
                | ((u_w[:, 0] > zm[:, 0]) & (u_w[:, 1] > zm[:, 1]) & (u_w[:, 2] > zm[:, 2]))
                | ((v_w[:, 0] < -zm[:, 0]) & (v_w[:, 1] < -zm[:, 1]) & (v_w[:, 2] < -zm[:, 2]))
                | ((v_w[:, 0] > zm[:, 0]) & (v_w[:, 1] > zm[:, 1]) & (v_w[:, 2] > zm[:, 2]))
            )
            keep_w = ~off
            whole = whole_idx[keep_w]
            u_w, v_w, z_w = u_w[keep_w], v_w[keep_w], z_w[keep_w]
        else:
            whole = whole_idx
    else:
        whole = np.empty(0, dtype=np.intp)
        u_w = v_w = z_w = np.empty((0, 3), dtype=np.float64)
    cross = np.flatnonzero(crossing)
    if len(cross):
        uvz_w = np.empty((len(whole), 3, 3), dtype=np.float64)
        uvz_w[..., 0] = u_w
        uvz_w[..., 1] = v_w
        uvz_w[..., 2] = z_w
        face = np.empty((len(cross), 3, 3), dtype=np.float64)
        face[..., 0] = u_all[cross]
        face[..., 1] = v_all[cross]
        face[..., 2] = z[cross]
        clipped, which = _clip_near_many(face)
        uvz = np.concatenate((uvz_w, clipped))
        owner = np.concatenate((whole, cross[which]))
        # By triangle, then part: an owner's parts are consecutive and in order.
        order = np.argsort(owner, kind="stable")
        uvz, owner = uvz[order], owner[order]
        u, v, zz = uvz[..., 0], uvz[..., 1], uvz[..., 2]
    else:
        owner = whole
        u, v, zz = u_w, v_w, z_w
    out = np.empty((len(owner), 3, 3), dtype=np.float64)
    out[..., 0] = half + half * u / zz
    out[..., 1] = half - half * v / zz
    out[..., 2] = 1 / zz
    return out, owner


def _clip_near_many(face):
    """_clip_near and the fan of _face_parts for triangles (C, 3, 3) of (u, v, z)
    that cross the near plane (at least one vertex either side): (parts (P, 3, 3),
    index into `face` (P,)), ordered by triangle, then part. The same float
    operations: per edge the start vertex if inside, then the crossing point
    a + (b - a) * t if the edge crosses; the polygon of 3 or 4 points is fanned
    from its first point."""
    import numpy as np

    count = len(face)
    inside = face[:, :, 2] >= NEAR_PLANE
    slots = np.zeros((count, 6, 3))
    valid = np.zeros((count, 6), dtype=bool)
    for i in range(3):
        a, b = face[:, i], face[:, (i + 1) % 3]
        slots[:, 2 * i] = a
        valid[:, 2 * i] = inside[:, i]
        crosses = np.flatnonzero(inside[:, i] != inside[:, (i + 1) % 3])
        a, b = a[crosses], b[crosses]
        t = (NEAR_PLANE - a[:, 2]) / (b[:, 2] - a[:, 2])
        slots[crosses, 2 * i + 1] = a + (b - a) * t[:, None]
        valid[crosses, 2 * i + 1] = True
    # The valid slots in order: the polygon (3 or 4 points; pad the 3s with their last).
    order = np.argsort(~valid, axis=1, kind="stable")[:, :4]
    poly = np.take_along_axis(slots, order[:, :, None], axis=1)
    parts = np.stack((poly[:, [0, 1, 2]], poly[:, [0, 2, 3]]), axis=1)  # (C, 2, 3, 3)
    has = np.stack((np.ones(count, dtype=bool), valid.sum(axis=1) == 4), axis=1)  # (C, 2)
    which = np.repeat(np.arange(count), 2)[has.ravel()]
    return parts.reshape(-1, 3, 3)[has.ravel()], which


RASTER_TILE = 8  # largest tile side of _raster, in pixels


def _cull_tiles_4corner(p, tx, ty, side_w: int, side_h: int, x1, y1, px, py, qx, qy, rx, ry, area):
    """Exact conservative 4-corner affine reject for tiles with side_w * side_h >= 16.
    Since w0, w1, w2 are affine functions of (xc, yc), if all 4 corners of the clamped
    tile box have w_i < -1e-9, no pixel centre inside the tile can have w_i >= 0."""
    import numpy as np

    cx0 = tx + 0.5
    cx1 = np.minimum(tx + (side_w - 1), x1[p] - 1) + 0.5
    cy0 = ty + 0.5
    cy1 = np.minimum(ty + (side_h - 1), y1[p] - 1) + 0.5
    xc = np.stack((cx0, cx1), axis=0)  # (2, T)
    yc = np.stack((cy0, cy1), axis=0)  # (2, T)
    qx_c, rx_c, px_c = (qx[p] - xc)[None], (rx[p] - xc)[None], (px[p] - xc)[None]
    ry_c, qy_c, py_c = (ry[p] - yc)[:, None], (qy[p] - yc)[:, None], (py[p] - yc)[:, None]
    a = area[p]
    w0 = (qx_c * ry_c - qy_c * rx_c) / a
    w1 = (rx_c * py_c - ry_c * px_c) / a
    w2 = 1.0 - w0 - w1
    eps = -1e-9
    keep = (w0.max(axis=(0, 1)) >= eps) & (w1.max(axis=(0, 1)) >= eps) & (w2.max(axis=(0, 1)) >= eps)
    return keep


def _commit_frags(fk, fw, fn, nearest, first, n_parts: int) -> None:
    """Stream fragments (pixel k, depth w, part n) into nearest / first (earliest part on ties)."""
    import numpy as np

    better = fw >= nearest[fk]
    if not better.any():
        return
    fk_b = fk[better]
    fw_b = fw[better]
    if first is None:
        np.maximum.at(nearest, fk_b, fw_b)
        return
    fn_b = fn[better]
    old_max = nearest[fk_b]
    np.maximum.at(nearest, fk_b, fw_b)
    new_max = nearest[fk_b]
    win = fw_b == new_max
    if win.any():
        fk_w = fk_b[win]
        raised = new_max[win] > old_max[win]
        if raised.any():
            first[fk_w[raised]] = n_parts
        np.minimum.at(first, fk_w, fn_b[win])


def _raster_1x1(p, x0, y0, px, py, pw, qx, qy, qw, rx, ry, rw, area, resolution, covered, nearest, first, n_parts):
    import numpy as np

    x = x0[p]
    y = y0[p]
    xc, yc = x + 0.5, y + 0.5
    qx_xc, rx_xc, px_xc = qx[p] - xc, rx[p] - xc, px[p] - xc
    ry_yc, qy_yc, py_yc = ry[p] - yc, qy[p] - yc, py[p] - yc
    a = area[p]
    w0 = (qx_xc * ry_yc - qy_yc * rx_xc) / a
    w1 = (rx_xc * py_yc - ry_yc * px_xc) / a
    w2 = np.subtract(1, w0)
    w2 -= w1
    f = np.flatnonzero((w0 >= 0) & (w1 >= 0) & (w2 >= 0))
    if not len(f):
        return
    n = p[f]
    covered[n] = True
    w = w0[f] * pw[n] + w1[f] * qw[n] + w2[f] * rw[n]
    keep = w > 0
    if keep.any():
        fk = f[keep]
        _commit_frags(y[fk] * resolution + x[fk], w[keep], n[keep], nearest, first, n_parts)


def _raster(parts, owner, resolution: int, depth, ids=None, chunk: int = 1 << 16):
    """Rasterise screen parts (from _screen_parts) into `depth` (1 / z, larger is
    nearer; a flat float array of resolution**2) and, if given, `ids` (the owner
    of the nearest part), with the per-pixel loop's float operations: a pixel
    centre inside a part (barycentric weights all >= 0) whose w is above the
    pixel's depth takes it, so among equal depths the earlier part keeps it.
    Returns (covered: the part covered a pixel centre, bbox: its pixel box isn't
    empty), one bool per part.

    The loop's result doesn't depend on the order the pixels are visited in: per
    pixel it is the largest w (if above the depth it had), from the earliest part
    with that w. So the parts' pixel boxes are cut into tiles of 1 to RASTER_TILE
    pixels a side (powers of two, the smallest that fit the box), and the tiles of
    one size are evaluated together as (tiles, rows, columns) arrays; the edge
    terms (qx - xc), (ry - yc) ... are computed per column and per row and
    broadcast, the same subtractions the loop does per pixel. Tile pixels outside
    the box are masked off. The largest w per pixel and the earliest part among
    equals are streamed directly into `nearest`/`first` (largest tiles first so
    small occluded triangles reject before ufunc.at)."""
    import numpy as np

    from dsfforza import _accel

    fast = _accel.visibility_raster(parts, owner, resolution, depth, ids)
    if fast is not None:
        return fast

    px, py, pw = parts[:, 0, 0], parts[:, 0, 1], parts[:, 0, 2]
    qx, qy, qw = parts[:, 1, 0], parts[:, 1, 1], parts[:, 1, 2]
    rx, ry, rw = parts[:, 2, 0], parts[:, 2, 1], parts[:, 2, 2]
    # int() truncates toward zero, as np.trunc does.
    x0 = np.maximum(np.trunc(np.minimum(np.minimum(px, qx), rx)), 0).astype(np.int32)
    x1 = np.minimum(np.trunc(np.maximum(np.maximum(px, qx), rx)) + 1, resolution).astype(np.int32)
    y0 = np.maximum(np.trunc(np.minimum(np.minimum(py, qy), ry)), 0).astype(np.int32)
    y1 = np.minimum(np.trunc(np.maximum(np.maximum(py, qy), ry)) + 1, resolution).astype(np.int32)
    bbox = (x0 < x1) & (y0 < y1)
    area = (qx - px) * (ry - py) - (qy - py) * (rx - px)
    drawn = np.flatnonzero(bbox & ~(np.abs(area) < 1e-12))
    n_parts = len(parts)
    covered = np.zeros(n_parts, dtype=bool)
    if not len(drawn):
        return covered, bbox
    # Tile sides per part: the smallest power of two >= the box side, at most RASTER_TILE.
    sides = [1 << b for b in range(RASTER_TILE.bit_length())]
    width, height = (x1 - x0)[drawn], (y1 - y0)[drawn]
    tw, th = np.ones_like(width), np.ones_like(height)
    for side in sides[1:]:
        tw[width > side // 2] = side
        th[height > side // 2] = side
    nx, ny = -(-width // tw), -(-height // th)
    nearest = depth.copy()
    first = np.full(len(depth), n_parts, dtype=np.int64) if ids is not None else None
    for side_w in reversed(sides):
        for side_h in reversed(sides):
            sel = np.flatnonzero((tw == side_w) & (th == side_h))
            if not len(sel):
                continue
            single_tile = bool((nx[sel] == 1).all() and (ny[sel] == 1).all())
            if side_w == 1 and side_h == 1 and single_tile:
                _raster_1x1(
                    drawn[sel],
                    x0,
                    y0,
                    px,
                    py,
                    pw,
                    qx,
                    qy,
                    qw,
                    rx,
                    ry,
                    rw,
                    area,
                    resolution,
                    covered,
                    nearest,
                    first,
                    n_parts,
                )
                continue
            # One work item per tile: (part, tile column, tile row).
            if single_tile:
                item_part = drawn[sel]
                item_x = x0[item_part]
                item_y = y0[item_part]
            else:
                count = nx[sel] * ny[sel]
                item_part = np.repeat(drawn[sel], count)
                local = np.arange(len(item_part), dtype=np.int32) - np.repeat(np.cumsum(count) - count, count)
                item_nx = np.repeat(nx[sel], count)
                item_x = x0[item_part] + (local % item_nx) * side_w
                item_y = y0[item_part] + (local // item_nx) * side_h
                if side_w * side_h >= 16:
                    keep_t = _cull_tiles_4corner(
                        item_part, item_x, item_y, side_w, side_h, x1, y1, px, py, qx, qy, rx, ry, area
                    )
                    if not keep_t.any():
                        continue
                    item_part, item_x, item_y = item_part[keep_t], item_x[keep_t], item_y[keep_t]
            step = max(1, chunk // (side_w * side_h))
            cols, rows = np.arange(side_w, dtype=np.int32), np.arange(side_h, dtype=np.int32)
            shift_w = side_w.bit_length() - 1
            for start in range(0, len(item_part), step):
                # Arrays are (rows, columns, tiles): the tile axis innermost and contiguous.
                p = item_part[start : start + step]
                m_tiles = len(p)
                x = cols[:, None] + item_x[start : start + step]  # (columns, tiles)
                y = rows[:, None] + item_y[start : start + step]  # (rows, tiles)
                xc, yc = x + 0.5, y + 0.5
                # Tile pixels outside the box: NaN centres, never inside (NaN >= 0 is False).
                xc[x >= x1[p]] = np.nan
                yc[y >= y1[p]] = np.nan
                qx_xc, rx_xc, px_xc = (qx[p] - xc)[None], (rx[p] - xc)[None], (px[p] - xc)[None]
                ry_yc, qy_yc, py_yc = (ry[p] - yc)[:, None], (qy[p] - yc)[:, None], (py[p] - yc)[:, None]
                a = area[p]
                w0 = qx_xc * ry_yc
                w0 -= qy_yc * rx_xc
                w0 /= a
                w1 = rx_xc * py_yc
                w1 -= ry_yc * px_xc
                w1 /= a
                w2 = np.subtract(1.0, w0)
                w2 -= w1
                inside = w0 >= 0
                inside &= w1 >= 0
                inside &= w2 >= 0
                f = np.flatnonzero(inside)
                if not len(f):
                    continue
                rc, t = np.divmod(f, m_tiles)
                n = p[t]
                covered[n] = True
                w = w0.ravel()[f] * pw[n] + w1.ravel()[f] * qw[n] + w2.ravel()[f] * rw[n]
                keep = w > 0
                if keep.any():
                    rc, t, n = rc[keep], t[keep], n[keep]
                    _commit_frags(
                        y[rc >> shift_w, t] * resolution + x[rc & (side_w - 1), t],
                        w[keep],
                        n,
                        nearest,
                        first,
                        n_parts,
                    )
    won = nearest > depth
    if ids is not None and won.any():
        ids[won] = owner[first[won]]
    depth[won] = nearest[won]
    return covered, bbox


# Confirmed-static (FH1/FM4 shaders_v16.fxobj, FH4 CarLightScenario, decals.py):
# alpha-tested badges, emblems, perforated grilles, gauge overlays, and translucent
# windscreen banners have alpha-0 holes and must never write into the occlusion depth
# buffer and cull solid cowl/cabin geometry behind them.
_NON_OCCLUDING_LOD0 = frozenset(
    {
        *(t.lower() for t in fm.ALPHA_TESTED),
        fm.CABIN_BADGES,
        "cockpit_badge_emboss.fh4",  # fh4_emboss.EMBOSS_CUTOUT (avoid fh4_emboss -> fh4 -> cockpit import cycle)
        "badge.fh4",
        "defrost_lines",
        "gauge_emissive_alpha",
        "interior_banner.fh4",
    }
)
# Confirmed-static (FH1/FM4/FH4 cockpit carbins + damage/host.py section_rule):
# crushable/detachable exterior bonnet panels deform, lift, or detach in-game, so they
# must never occlude stationary cowl/engine-bay/interior geometry behind them.
_DETACHABLE_OCCLUDER_SECTIONS = frozenset({"hooda", "hood", "hooda_vent"})


def _non_occluding(material: str, want_lod: int) -> bool:
    """True for glass, alpha-cutout overlays/badges/grilles, and translucent banners that must not occlude solid surfaces behind them."""
    role = fm.classify_cockpit(material)[0] if want_lod == 0 else fm.classify(material)[0]
    if role == fm.GLASS:
        return True
    if want_lod != 0:
        return False
    source = fm.technique_source(material).lower()
    return source in _NON_OCCLUDING_LOD0 or source.removeprefix("cockpit_") in _NON_OCCLUDING_LOD0


def _visibility_blocks(sections: list[carbin.Section], lods: list[int] | tuple[int, ...] | None):
    """Collect per-subsection triangle coordinates, global vertex IDs, non-occluding mask, and detachable-hood mask."""
    blocks, points, vertex_ids, glass, detachable = [], [], [], [], []
    vertex_base = 0
    for si, s in enumerate(sections):
        want_lod = 0 if lods is None else lods[si]
        vpool = s.lod0_vertices if want_lod == 0 else s.lod_vertices
        is_detachable = s.name.lower() in _DETACHABLE_OCCLUDER_SECTIONS
        pool = None
        for ui, sub in enumerate(s.subsections):
            if sub.lod != want_lod:
                continue
            if pool is None:
                pool = carbin.pool_arrays(vpool)[0]
            t = sub.tri_array().astype(np.int64, copy=False)
            blocks.append(((si, ui), len(t)))
            points.append(pool[t])
            vertex_ids.append(t + vertex_base)
            glass.append(np.full(len(t), _non_occluding(sub.material, want_lod)))
            detachable.append(np.full(len(t), is_detachable, dtype=bool))
        vertex_base += len(vpool)
    return blocks, points, vertex_ids, glass, detachable, vertex_base


def _raster_eye(
    rx: np.ndarray,
    ry: np.ndarray,
    rz: np.ndarray,
    skip: np.ndarray,
    resolution: int,
    tiny_slack: float,
    seen: np.ndarray,
) -> None:
    """Run one eye's 6-face cube-map visibility pass (native `_accel` or pure-Python fallback)."""
    from dsfforza import _accel

    if _accel.visible_triangles_eye(rx, ry, rz, skip, resolution, NEAR_PLANE, tiny_slack, seen):
        return
    half = resolution / 2
    rel_xyz = (rx, ry, rz)
    n_tris = len(rx)
    for axis, sign in CUBE_FACES:
        ids = np.full(resolution * resolution, -1, dtype=np.int64)
        depth = np.zeros(resolution * resolution)  # 1 / z, larger is nearer
        parts, owner = _screen_parts(rel_xyz, axis, sign, half, skip, frustum_cull=True)
        covered, bbox = _raster(parts, owner, resolution, depth, ids)
        seen[ids[ids >= 0]] = True
        # A triangle that covered no pixel centre: the pixel under the centroid of
        # its last part whose pixel box isn't empty, at that part's nearest 1 / z.
        cx = np.trunc((parts[:, 0, 0] + parts[:, 1, 0] + parts[:, 2, 0]) / 3)
        cy = np.trunc((parts[:, 0, 1] + parts[:, 1, 1] + parts[:, 2, 1]) / 3)
        best = bbox & (cx >= 0) & (cx < resolution) & (cy >= 0) & (cy < resolution)
        hit = np.zeros(n_tris, dtype=bool)
        hit[owner[covered]] = True
        n = owner[best]  # ascending: parts are ordered by triangle
        k = (cy[best] * resolution + cx[best]).astype(np.int64)
        w = parts[best, :, 2].max(axis=1)
        last = np.ones(len(n), dtype=bool)  # each triangle's last such part
        last[:-1] = n[1:] != n[:-1]
        n, k, w = n[last], k[last], w[last]
        seen[n[~hit[n] & (w >= depth[k] * (1 - tiny_slack))]] = True


def visible_triangles(
    sections: list[carbin.Section],
    eyes: list[tuple],
    resolution: int = 256,
    # TODO(fit, #507): near_keep (25 cm vertex keep radius around each eye) and tiny_slack
    # (3% relative depth tolerance for sub-pixel triangles) are rasteriser visibility guards.
    near_keep: float = 0.25,
    tiny_slack: float = 0.03,
    *,
    lods: list[int] | tuple[int, ...] | None = None,
) -> dict[tuple[int, int], set[int]]:
    """Triangles of the LOD-0 (or per-section `lods[si]`) subsections that are seen
    from any of `eyes`:
    an ID buffer per cube-map face with exact per-eye D3D9 `D3DCULL_CW` back-face
    culling, plus every triangle with a vertex within `near_keep` of an eye, plus
    one ring of neighbours (triangles sharing a vertex with a visible one) so
    slivers along visible surfaces stay. Glass and alpha-cutout overlays neither
    occlude nor are culled; detachable/crushable bonnet panels (`hooda`/`hood`/
    `hooda_vent`) never occlude stationary geometry while remaining culled against
    stationary cabin occluders. Triangles crossing a face's near plane are clipped,
    not skipped (large dash and floor triangles next to the head, the IS F's and
    M3's); triangles too small to cover a pixel centre count as seen when they are
    within `tiny_slack` (relative depth) of what the pixel shows. Returns
    {(section index, subsection index): kept triangle indices}. Forza space."""
    blocks, points, vertex_ids, glass, detachable, vertex_base = _visibility_blocks(sections, lods)
    if not blocks:
        return {}
    points = np.concatenate(points)
    vertex_ids = np.concatenate(vertex_ids)
    glass = np.concatenate(glass)
    detachable = np.concatenate(detachable)
    has_detachable = bool(detachable.any())
    pts_x = np.ascontiguousarray(points[..., 0])
    pts_y = np.ascontiguousarray(points[..., 1])
    pts_z = np.ascontiguousarray(points[..., 2])
    # Confirmed-static (D3D9 D3DCULL_CW, Driver.exe 0x00BBC491 / Forza D3DRS_CULLMODE=2):
    # Forza triangles are CCW front-facing so cross(p1 - p0, p2 - p0) aligns with the
    # outward vertex normal (>99.97% across FH1/FM4/FH4), preserved by Placement's proper
    # 180-deg Y rotation. A triangle is back-facing (or edge-on) from an eye iff
    # dot(face_n, p0 - eye) >= 0; skipping it per eye prevents invisible back-faces from
    # writing depth and culling front-facing cowl/cabin geometry behind them.
    face_n = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
    fn_x = np.ascontiguousarray(face_n[:, 0])
    fn_y = np.ascontiguousarray(face_n[:, 1])
    fn_z = np.ascontiguousarray(face_n[:, 2])
    n_tris = len(points)
    seen = glass.copy()
    near_sq = near_keep * near_keep

    for eye in eyes:
        ex, ey, ez = float(eye[0]), float(eye[1]), float(eye[2])
        rx = pts_x - ex
        ry = pts_y - ey
        rz = pts_z - ez
        seen[(rx * rx + ry * ry + rz * rz).min(axis=1) < near_sq] = True
        back_facing = (fn_x * rx[:, 0] + fn_y * ry[:, 0] + fn_z * rz[:, 0]) >= 0.0
        skip_eye = glass | back_facing
        if has_detachable:
            seen_stat = np.zeros(n_tris, dtype=bool)
            _raster_eye(rx, ry, rz, skip_eye | detachable, resolution, tiny_slack, seen_stat)
            seen |= seen_stat
            # Pass 2: test detachable bonnet triangles against Pass-1 winning stationary
            # occluders (bit-identical stationary depth buffer) plus themselves.
            active = np.flatnonzero(seen_stat | (detachable & ~skip_eye))
            if len(active):
                seen_det = np.zeros(len(active), dtype=bool)
                _raster_eye(
                    np.ascontiguousarray(rx[active]),
                    np.ascontiguousarray(ry[active]),
                    np.ascontiguousarray(rz[active]),
                    skip_eye[active],
                    resolution,
                    tiny_slack,
                    seen_det,
                )
                seen[active[seen_det & detachable[active]]] = True
        else:
            _raster_eye(rx, ry, rz, skip_eye, resolution, tiny_slack, seen)
    near = np.zeros(vertex_base, dtype=bool)
    near[vertex_ids[seen & ~glass].ravel()] = True
    keep = seen | near[vertex_ids].any(axis=1)
    kept: dict[tuple[int, int], set[int]] = {}
    start = 0
    for key, count in blocks:
        local = np.flatnonzero(keep[start : start + count])
        if len(local):
            kept[key] = set(local.tolist())
        start += count
    return kept


def cull_sections(
    sections: list[carbin.Section], kept: dict[tuple[int, int], set[int]], *, lod: int = 0
) -> list[carbin.Section]:
    """Copies of `sections` whose `lod` subsections hold only the kept triangles."""
    import copy

    out = []
    for si, s in enumerate(sections):
        s2 = copy.copy(s)
        s2._source_section = getattr(s, "_source_section", s)
        subs = []
        for ui, sub in enumerate(s.subsections):
            if sub.lod != lod:
                subs.append(sub)
                continue
            keep = kept.get((si, ui), set())
            tris = [t for k, t in enumerate(sub.triangles()) if k in keep]
            if not tris:
                continue
            sub2 = copy.copy(sub)
            sub2._source_sub = getattr(sub, "_source_sub", sub)
            sub2.index_type = 4
            sub2.indices = [i for t in tris for i in t]
            sub2._triangles = None
            subs.append(sub2)
        s2.subsections = subs
        out.append(s2)
    return out


# Fractions along a UPVH POPUP_HEADLAMP track sampled during cockpit visibility culling:
# stowed (0.0), intermediate sweep (0.25/0.5/0.75, needed for 180-deg rolling drums such
# as CHE_CorvetteStingray_67), and fully raised (1.0).
POPUP_CULL_FRACS = (0.0, 0.25, 0.5, 0.75, 1.0)


def transform_section_lod0(section: carbin.Section, matrix: np.ndarray) -> carbin.Section:
    """Shallow copy of `section` with LOD-0 vertex positions and normals transformed by 4x4 `matrix`."""
    import copy

    out = copy.copy(section)
    pool = section.lod0_vertices
    if not pool:
        return out
    pos, nrm, uv0, uv1, ao = carbin.pool_arrays(pool)
    rot = matrix[:3, :3]
    trans = matrix[:3, 3]
    new_pos = (pos @ rot.T) + trans
    new_nrm = nrm @ rot.T
    out.lod0_vertices = carbin._VertexPool(None, (new_pos, new_nrm, uv0, uv1, ao))
    return out


def popup_forza_matrix(panel: PopupPanel, place, frac: float) -> np.ndarray:
    """Forza-space 4x4 transform matrix of a UPVH POPUP_HEADLAMP panel at `frac` in [0, 1]."""
    from dsfforza.convert import active_aero

    end_t = panel.track.translation[-1].time
    disp, rv = panel.track.pose(end_t * frac)
    rot_dsf = active_aero.rodrigues_matrix(rv)
    axes = np.diag((-1.0, 1.0, -1.0))
    rot_forza = axes @ rot_dsf @ axes
    pivot_forza = np.asarray(place.forza(panel.pivot), dtype=np.float64)
    disp_forza = axes @ np.asarray(disp, dtype=np.float64)
    mat = np.eye(4, dtype=np.float64)
    mat[:3, :3] = rot_forza
    mat[:3, 3] = pivot_forza + disp_forza - rot_forza @ pivot_forza
    return mat


def visible_triangles_animated(
    sections: list[carbin.Section],
    eyes: list[tuple],
    resolution: int,
    animated: dict[str, tuple[np.ndarray, ...]],
) -> dict[tuple[int, int], set[int]]:
    """Union of `visible_triangles` across all pose frames in `animated`
    (section name -> tuple of equal-length 4x4 Forza-space pose matrices)."""
    if not animated:
        return visible_triangles(sections, eyes, resolution)
    n_frames = len(next(iter(animated.values())))
    kept: dict[tuple[int, int], set[int]] = {}
    for frame in range(n_frames):
        posed = [transform_section_lod0(s, animated[s.name][frame]) if s.name in animated else s for s in sections]
        vis = visible_triangles(posed, eyes, resolution)
        for key, tris in vis.items():
            if key in kept:
                kept[key].update(tris)
            else:
                kept[key] = set(tris)
    return kept
