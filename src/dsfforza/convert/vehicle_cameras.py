"""The Bonnet camera of a converted car, placed on its Forza windscreen.

DSF's camera modes (LuaScripts cameraselection.lua: Normal, DriverEye, Bonnet,
Bumper) take their mounts from VO3D (research/cockpit.md, "Cameras"). Measured in
game (clonetest.lua logs the camera in the car's frame):

- Bonnet: (p535, p536 + 0.30, p537) above the ground, +z forward (147: p536 0.91,
  p537 0.87 -> (0, 1.21, 0.87)). 140 vanilla cars set p536/p537 per car: the camera
  sits just in front of the windscreen's centre, at the role-63 marker (on the
  windscreen, 57% of its height up the centre line) + (0, 0.058, 0.085) (fleet
  medians, quartiles 0.014..0.094 and 0.028..0.154; out/cameras/bonnet_fleet.py).
- Bumper: (p327, p328 + 0.30, z from the host's collision box + p329); no vanilla car
  sets them, the player's car is hidden in that view, so they stay the host's.
- The ground those heights count from is the host's: model y = highest hub y - p360
  of the host as shipped (147, 266, 205, 278 within 3 mm, 163 within 8 mm).

A converted car kept the host's p535..537, so on a car lower than its host the
camera sat inside the cabin behind the glass (the Agera on host 163: 6 cm under
its roof top). bonnet_params puts it at the same place relative to the Forza
windscreen (`glassF`; `lexanF` on race cars) as vanilla cars have it relative to theirs.
"""

from __future__ import annotations

import math
import statistics
import struct

from dsfforza.convert._geom import ray_hit
from dsfforza.convert.forza_materials import glass_name
from dsfforza.formats.vo3d import VO3D, patch_vo3d  # noqa: F401 - re-exported for callers/tests

BONNET = (535, 536, 537)
BONNET_REAR = (545, 546, 547)  # FUN_005CCEA0: same ground-relative frame + BONNET_LIFT as BONNET
COCKPIT_REAR = (451, 452, 453)  # FUN_005B6420: model-space eye (x, y, -z), same frame as p430..432
COCKPIT_REAR_LOOK = (454, 455, 456)  # FUN_005B6420: model-space target (x, y, -z); p456=+10 looks back
COCKPIT_REAR_LOOK_BACK = 10.0  # FUN_0088AC20 default p456 (135/137 four-wheel vanilla cars)
CHASE_PIVOT = (598, 599)  # FUN_005B0400/5B0A90: chase pivot (z, y); p599 = p30 cancels CoG Y shift
BONNET_LIFT = 0.30  # in game: p536 + 0.30 and p546 + 0.30 above the ground (0x00DD6868 in FUN_005CCEA0)
BONNET_OFFSET = (0.0, 0.058, 0.085)  # camera - windscreen centre, vanilla fleet median (DSF model space)
WINDSCREEN_HEIGHT = 0.57  # the role-63 marker's place up the windscreen (vanilla median)
CENTRE_BAND = (
    0.15  # m either side of the centre line (vanilla windscreens all span >= +/-0.208 m; split pillars <= +/-0.073 m)
)
SAMPLE_STEP = 0.01  # m between rays when measuring windscreen extent and centre gaps
MIN_CLEARANCE = 0.09  # m over the car below it (vanilla: 10th percentile 0.087, median 0.12)
WINDSCREEN_SECTION = "glassF"  # or lexanF on race cars (forza_materials.glass_name, #439)


class _PreparedTris:
    """Precomputed (p0, e1, e2) numpy arrays for vectorized Moller-Trumbore ray casts."""

    __slots__ = ("e1", "e2", "p0")

    def __init__(self, p0, e1, e2) -> None:
        self.p0 = p0
        self.e1 = e1
        self.e2 = e2


def _prep_tris(tris) -> _PreparedTris:
    import numpy as np

    arr = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    p0 = arr[:, 0]
    return _PreparedTris(p0, arr[:, 1] - p0, arr[:, 2] - p0)


def _first_hit_arr(prepped: _PreparedTris, origin, direction, reach: float = math.inf) -> float | None:
    import numpy as np

    p0, e1, e2 = prepped.p0, prepped.e1, prepped.e2
    if not len(p0):
        return None
    dx, dy, dz = direction
    hx = dy * e2[:, 2] - dz * e2[:, 1]
    hy = dz * e2[:, 0] - dx * e2[:, 2]
    hz = dx * e2[:, 1] - dy * e2[:, 0]
    a = e1[:, 0] * hx + e1[:, 1] * hy + e1[:, 2] * hz
    ok = np.abs(a) >= 1e-12
    if not ok.any():
        return None
    f = 1.0 / a[ok]
    sx = origin[0] - p0[ok, 0]
    sy = origin[1] - p0[ok, 1]
    sz = origin[2] - p0[ok, 2]
    u = f * (sx * hx[ok] + sy * hy[ok] + sz * hz[ok])
    ok2 = (u >= 0.0) & (u <= 1.0)
    if not ok2.any():
        return None
    e1_ok = e1[ok][ok2]
    e2_ok = e2[ok][ok2]
    f2, u2 = f[ok2], u[ok2]
    sx2, sy2, sz2 = sx[ok2], sy[ok2], sz[ok2]
    qx = sy2 * e1_ok[:, 2] - sz2 * e1_ok[:, 1]
    qy = sz2 * e1_ok[:, 0] - sx2 * e1_ok[:, 2]
    qz = sx2 * e1_ok[:, 1] - sy2 * e1_ok[:, 0]
    v = f2 * (dx * qx + dy * qy + dz * qz)
    ok3 = (v >= 0.0) & (u2 + v <= 1.0)
    if not ok3.any():
        return None
    t = f2[ok3] * (e2_ok[ok3, 0] * qx[ok3] + e2_ok[ok3, 1] * qy[ok3] + e2_ok[ok3, 2] * qz[ok3])
    hits = t[(t > 0.0) & (t <= reach)]
    return float(hits.min()) if len(hits) else None


def first_hit(tris, origin, direction, reach: float = math.inf) -> float | None:
    if isinstance(tris, _PreparedTris):
        return _first_hit_arr(tris, origin, direction, reach)
    if hasattr(tris, "ndim"):
        return _first_hit_arr(_prep_tris(tris), origin, direction, reach) if len(tris) else None
    if not isinstance(tris, (list, tuple)):
        tris = list(tris)
    if not tris:
        return None
    if len(tris) >= 64:
        return _first_hit_arr(_prep_tris(tris), origin, direction, reach)
    best = None
    for tri in tris:
        t = ray_hit(origin, direction, tri)
        if t is not None and t <= reach and (best is None or t < best):
            best = t
    return best


def _hits_at_x(prepped: _PreparedTris, x: float, ys: list[float], front: float) -> list[float]:
    return [y for y in ys if _first_hit_arr(prepped, (x, y, front), (0.0, 0.0, -1.0)) is not None]


def _split_windscreen_centre(
    prepped: _PreparedTris, ys: list[float], front: float, y: float | None
) -> tuple[float, float, float] | None:
    """Centre point for a windscreen split on x = 0 (or hitting a triangle seam at x = 0):
    measure symmetric +/-dx rays across CENTRE_BAND on both halves and average their depth."""
    steps = int(round(CENTRE_BAND / SAMPLE_STEP))
    offsets = [SAMPLE_STEP * k for k in range(1, steps + 1)]
    if y is None:
        y_samples = []
        for dx in offsets:
            hl = _hits_at_x(prepped, -dx, ys, front)
            hr = _hits_at_x(prepped, dx, ys, front)
            if hl and hr:
                yl = min(hl) + WINDSCREEN_HEIGHT * (max(hl) - min(hl))
                yr = min(hr) + WINDSCREEN_HEIGHT * (max(hr) - min(hr))
                y_samples.append(0.5 * (yl + yr))
        if not y_samples:
            return None
        y = statistics.median(y_samples)
    for dx in offsets:
        tl = _first_hit_arr(prepped, (-dx, y, front), (0.0, 0.0, -1.0))
        tr = _first_hit_arr(prepped, (dx, y, front), (0.0, 0.0, -1.0))
        if tl is not None and tr is not None:
            return (0.0, y, front - 0.5 * (tl + tr))
    return None


def windscreen_centre(tris) -> tuple[float, float, float] | None:
    """The point on a windscreen (triangles in DSF model space, +z forward) on the
    centre line, WINDSCREEN_HEIGHT of the way up: where vanilla cars put their
    role-63 marker.

    Requires the glass to span both sides of [-CENTRE_BAND, +CENTRE_BAND], matching all
    144 vanilla DSF windscreens (narrowest +/-0.208 m) and rejecting single-driver
    asymmetric aero screens that barely graze x = 0 (#714). When x = 0 falls in a
    centre-pillar gap (11 vanilla split-windscreen vehicles, gaps up to +/-0.073 m;
    split Forza windscreens such as the GT-R GT500s, #450), falls back to symmetric
    +/-dx rays inside CENTRE_BAND on both halves."""
    import numpy as np

    if len(tris) == 0:
        return None
    arr = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    if float(arr[:, :, 0].min()) > -CENTRE_BAND or float(arr[:, :, 0].max()) < CENTRE_BAND:
        return None
    # The glass's extent on the centre line: rays from ahead every centimetre.
    band = arr[(arr[:, :, 0].min(axis=1) <= CENTRE_BAND) & (arr[:, :, 0].max(axis=1) >= -CENTRE_BAND)]
    if not len(band):
        return None
    lo, hi = float(band[:, :, 1].min()), float(band[:, :, 1].max())
    front = float(band[:, :, 2].max()) + 1.0
    prepped = _prep_tris(band)
    ys = [lo + SAMPLE_STEP * k for k in range(int((hi - lo) / SAMPLE_STEP) + 1)]
    hits = _hits_at_x(prepped, 0.0, ys, front)
    y = None
    if hits:
        y = min(hits) + WINDSCREEN_HEIGHT * (max(hits) - min(hits))
        t = _first_hit_arr(prepped, (0.0, y, front), (0.0, 0.0, -1.0))
        if t is not None:
            return (0.0, y, front - t)
    return _split_windscreen_centre(prepped, ys, front, y)


def section_triangles(sections, place, lod: int | None = None):
    """Triangles of Forza sections in DSF model space, each section at `lod` or,
    without it (or None), at its finest LOD."""
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    dy, dz = place.dy, place.dz
    parts = []
    for section in sections:
        lods = {sub.lod for sub in section.subsections}
        if not lods:
            continue
        use = lod if lod in lods else min(lods)
        pool_placed: dict[int, tuple[object, np.ndarray]] = {}
        for sub in section.subsections:
            if sub.lod != use:
                continue
            t = sub_tri_array(sub)
            if not len(t):
                continue
            pool = section.vertices_for(sub)
            pid = id(pool)
            hit = pool_placed.get(pid)
            if hit is None:
                p = pool_arrays(pool)[0]
                placed = np.column_stack((-p[:, 0], p[:, 1] + dy, -p[:, 2] + dz))
                pool_placed[pid] = (pool, placed)
            else:
                placed = hit[1]
            parts.append(placed[t])
    return np.concatenate(parts, axis=0) if parts else np.zeros((0, 3, 3), dtype=np.float64)


def forza_windscreen(body_sections, place) -> list[tuple]:
    """The Forza windscreen (`glassF`, or `lexanF` on race cars) at its finest LOD, in DSF
    model space."""
    name = WINDSCREEN_SECTION.lower()
    return section_triangles([s for s in body_sections if glass_name(s.name) == name], place)


def bonnet_position(windscreen, body_tris) -> tuple[tuple[float, float, float], dict]:
    """The camera at the windscreen centre + BONNET_OFFSET, raised to at least
    MIN_CLEARANCE over the body below it (a long, flat windscreen can put the
    offset point just over the bonnet). Returns it and what the rays found:
    up/ahead within 2 m / 1.5 m would mean inside the cabin or a blocked view."""
    cam = tuple(w + o for w, o in zip(windscreen, BONNET_OFFSET))
    prepped = _prep_tris(body_tris) if len(body_tris) else body_tris
    raised = 0.0
    below = first_hit(prepped, cam, (0.0, -1.0, 0.0), reach=3.0)
    for _ in range(8):  # glass has two skins: rising above one can meet the next
        if below is None or below >= MIN_CLEARANCE - 1e-6:
            break
        raised += MIN_CLEARANCE - below
        cam = (cam[0], cam[1] + MIN_CLEARANCE - below, cam[2])
        below = first_hit(prepped, cam, (0.0, -1.0, 0.0), reach=3.0)
    above = first_hit(prepped, cam, (0.0, 1.0, 0.0), reach=2.0)
    ahead = first_hit(prepped, cam, (0.0, 0.0, 1.0), reach=1.5)

    def r(t):
        return None if t is None else round(t, 3)

    return cam, {"over": r(below), "raised": round(raised, 3), "above": r(above), "ahead": r(ahead)}


def host_ground(upvh_data: bytes, vo3d_data: bytes) -> float:
    """Model y of the ground the engine counts camera heights from (the host as shipped)."""
    from dsfforza.formats import upvh

    hubs = [struct.unpack_from("<3f", w)[1] for w in upvh.parse(upvh_data).table("wheels")]
    return max(hubs) - VO3D.parse(vo3d_data).get(360)


def bonnet_camera(vo3d_data: bytes, ground: float) -> tuple[float, float, float]:
    """Where the Bonnet camera is, in DSF model space."""
    v = VO3D.parse(vo3d_data)
    return (v.get(BONNET[0]), v.get(BONNET[1]) + BONNET_LIFT + ground, v.get(BONNET[2]))


def bonnet_params(cam, ground: float) -> dict[int, float]:
    """VO3D p535..537 that put the Bonnet camera at `cam` (DSF model space)."""
    return {BONNET[0]: cam[0], BONNET[1]: cam[1] - BONNET_LIFT - ground, BONNET[2]: cam[2]}


def bonnet_rear_camera(vo3d_data: bytes, ground: float) -> tuple[float, float, float]:
    """Where the Bonnet look-back camera is, in DSF model space (FUN_005CCEA0 adds
    BONNET_LIFT = 0.30 m to p546 in the same ground-relative frame as p536)."""
    v = VO3D.parse(vo3d_data)
    return (v.get(BONNET_REAR[0]), v.get(BONNET_REAR[1]) + BONNET_LIFT + ground, v.get(BONNET_REAR[2]))


def bonnet_rear_params(cam, ground: float) -> dict[int, float]:
    """VO3D p545..547 that put the Bonnet look-back camera at `cam` (DSF model space)."""
    return {BONNET_REAR[0]: cam[0], BONNET_REAR[1]: cam[1] - BONNET_LIFT - ground, BONNET_REAR[2]: cam[2]}


def cockpit_rear_camera(vo3d_data: bytes) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """(eye, look_at) of the Cockpit look-back camera in DSF model space (+Z forward).

    Confirmed-static (FUN_005B6420, 0x005B6420..0x005B6659): shifts the vehicle matrix by
    spec+0x35F0 (0, -p30, -p32) into model space and passes eye (p451, p452, p453) and
    target (p454, p455, p456) to FUN_005B5F80 using the same negated-Z sign as p432/p435."""
    v = VO3D.parse(vo3d_data)
    eye = (v.get(COCKPIT_REAR[0]), v.get(COCKPIT_REAR[1]), -v.get(COCKPIT_REAR[2]))
    target = (v.get(COCKPIT_REAR_LOOK[0]), v.get(COCKPIT_REAR_LOOK[1]), -v.get(COCKPIT_REAR_LOOK[2]))
    return eye, target


def cockpit_rear_params(eye_y: float, rear_z: float, look_y: float | None = None) -> dict[int, float]:
    """VO3D p451..456 placing the centred Cockpit look-back camera at (0, eye_y, rear_z)
    in DSF model space (+Z forward), looking straight backward at height `look_y` (default
    `eye_y`)."""
    return {
        COCKPIT_REAR[0]: 0.0,
        COCKPIT_REAR[1]: eye_y,
        COCKPIT_REAR[2]: -rear_z,
        COCKPIT_REAR_LOOK[0]: 0.0,
        COCKPIT_REAR_LOOK[1]: eye_y if look_y is None else look_y,
        COCKPIT_REAR_LOOK[2]: COCKPIT_REAR_LOOK_BACK,
    }


def cockpit_rear_vertical_from_head(params: dict[int, float]) -> dict[int, float]:
    """Align Cockpit look-back vertical eye (p452) and look-at target (p455) to the car's
    Cockpit forward head height (p431, p434). Confirmed-static (FUN_005B6420 uses the same
    model-space Y frame as FUN_005B62E0/p431/p434); zero fitted constants (cuts 48-pair MAE
    from 0.173/0.193 m on LOO hosts to 0.044/0.072 m)."""
    if 431 not in params:
        return {}
    eye_y = float(params[431])
    look_y = float(params[434]) if 434 in params else eye_y
    return {COCKPIT_REAR[1]: eye_y, COCKPIT_REAR_LOOK[1]: look_y}


def chase_pivot_y_for_cog(cog_y: float) -> float:
    """VO3D p599 (camera_chase_pivot_y) matching CoG height p30: FUN_005B0400/5B0A90 adds
    (0, p599, p598) to the vehicle position to cancel FUN_008902C0's -p30 hierarchy shift."""
    return float(cog_y)
