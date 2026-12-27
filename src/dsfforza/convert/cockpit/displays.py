"""Digital displays: the dash scene drawn live on the cockpit's displays (digital_displays),
a steering-wheel display moved onto a virtual display on the dash (wheel_display_pod), and
the scene's needles as DSF needles (dash_needles). Where the converter can't put a live
needle on the car's own gauges it adds none: no generic dials (research/cockpit.md, "No
virtual dials")."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.cockpit import arms
from dsfforza.convert.cockpit.geometry import (
    DIGITAL_TECHNIQUES,
    DISPLAY_FACE,
    GAUGE_IDS,
    GAUGE_UNITS,
    CockpitFit,
    Gauge,
    GaugeCalibration,
    Wheel,
    _add,
    _cross,
    _dot,
    _mean,
    _norm,
    _scale,
    _sub,
    section_points,
)
from dsfforza.convert.cockpit.hierarchy import ARMS_GRIPS
from dsfforza.convert.cockpit.visibility import _raster, _ray_hit, _screen_parts
from dsfforza.formats import carbin
from dsfforza.formats.vo3d import VO3D, exe_default


@dataclass
class Display:
    """A virtual display's screen (pod_display): its plane and rectangle, Forza space."""

    section: str
    centre: tuple
    normal: tuple  # unit, into the dash (the driver looks along it)
    up: tuple  # unit, in the plane
    right: tuple  # unit, in the plane: the driver's right
    rect: tuple  # (u0, u1, v0, v1): extent along right and up from the centre

    @property
    def size(self) -> tuple[float, float]:
        return self.rect[1] - self.rect[0], self.rect[3] - self.rect[2]

    def point(self, u: float, v: float, lift: float = 0.0) -> tuple:
        """The display point at (u, v) of its plane, `lift` towards the driver."""
        return _add(_add(_add(self.centre, _scale(self.right, u)), _scale(self.up, v)), _scale(self.normal, -lift))


def display_patches(static: dict, eye, *, on_wheel: bool = False) -> list:
    """The digital displays a dash scene is drawn on (digital_dash.DisplayPatch): every
    LOD-0 digital_gauge subsection (or its textured face, display_face) in the cabin,
    not on the steering wheel (the digital dials aren't skinned to it). With
    `on_wheel`, the steering wheel's instead (wheel_display_pod moves them)."""
    from dsfforza.convert import digital_dash

    out = []
    for name, s in static.items():
        if fm.is_cockpit_exterior(name) or (name.lower() == "steering_wheel") != on_wheel:
            continue
        for ui, sub in enumerate(s.subsections):
            m = sub.material.lower()
            if sub.lod or not (m in DIGITAL_TECHNIQUES or sub.material == DISPLAY_FACE):
                continue
            # display_face swapped the transforms: the face first, the scene's window second.
            t = tuple(sub.uv_transform[4:8] if sub.material == DISPLAY_FACE else sub.uv_transform[:4])
            pool = s.vertices_for(sub)
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            import numpy as np

            pos_arr, _, uv0_arr, _, _ = carbin.pool_arrays(pool)
            tri_pts = pos_arr[t_arr]  # (T, 3, 3)
            tri_uvs = uv0_arr[t_arr]  # (T, 3, 2)
            crosses = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
            n_sum = crosses.sum(axis=0)
            n = (float(n_sum[0]), float(n_sum[1]), float(n_sum[2]))
            if _dot(n, n) < 1e-18:
                continue
            n = _norm(n)
            c_arr = tri_pts.reshape(-1, 3).mean(axis=0)
            centre = (float(c_arr[0]), float(c_arr[1]), float(c_arr[2]))
            if _dot(n, _sub(eye, centre)) < 0:
                n = _scale(n, -1)
            pts = [[tuple(p) for p in tri] for tri in tri_pts.tolist()]
            uvs = [[tuple(u) for u in tri] for tri in tri_uvs.tolist()]
            out.append(digital_dash.DisplayPatch(name, ui, t, pts, uvs, n))
    return out


def _quad(pool, idx, corners, normal):
    """Append a double-sided quad (four Forza points, in order round it)."""
    base = len(pool)
    for p in corners:
        pool.append(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), normal, bytes(8)))
    idx += [base, base + 1, base + 2, base, base + 2, base + 3]
    idx += [base, base + 2, base + 1, base, base + 3, base + 2]


def _dial_section(name: str, version: int, parts: dict[str, list]) -> carbin.Section:
    """A Forza-space section with one LOD-0 subsection per technique; `parts`:
    technique -> [quad corners]."""
    pool, subs = [], []
    for technique, quads in parts.items():
        if not quads:
            continue
        idx: list[int] = []
        for corners, normal in quads:
            _quad(pool, idx, corners, normal)
        subs.append(carbin.SubSection(technique, 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, idx))
    zero = (0.0, 0.0, 0.0)
    return carbin.Section(name, zero, zero, zero, pool, pool, subs, version)


# DSF cockpit camera projection (Driver.exe 1.04, confirmed-static; research/cockpit.md):
# - 0x005b6660..0x005b6792, 0x005b8927..0x005b895f smooth speed into +0x4c8.
#   0x005b89bc..0x005b89eb lerps horizontal FOV p436 -> p540 by that fraction.
#   0x005b8a3e..0x005b8b06 advances the straight-ahead eye by the same fraction of p542.
# - 0x005aba3e..0x005abab3: P[0][0] = cot(H/2), P[1][1] = aspect * cot(H/2).
#   Vanilla 16:9 (0x00de50b0) and 4:3 (0x00de408c) share H and the normalised
#   1280 x 720 HUD (0x008105cb..0x0081064a, 0x0081259c..0x00812638). Only v changes.
# - Active cockpit near plane: 0x005b8b0c..0x005b8b38 calls 0x0049a2d0(1) -> 0.0035
#   ([0x00dda8c8]), blends toward 0.0026 ([0x00dda8c4]) by 0.5 * xmm7, and writes camera
#   +0x1d8 via 0x005ab680; 0x005aba02..0x005aba31 scales +0x1d8 by 56.0 / hFOV_radians
#   ([0x00dda920]) when +0x205 is set (enabled by ctor 0x005abf31). At rest (70.0 deg,
#   zero blend) that gives 0.0035 * (56.0 / radians(70)) = 0.160428 m (furthest / worst
#   case; positive blend and higher-speed hFOV pull the near plane closer).
# - Level forward sightline: Forza CCamCockpit::vt[29] (FM4 0x82680710, FH1 0x82851518)
#   and DSF cockpit look-at (0x005b6324..0x005b63a0, p434 = eye.y) look horizontally
#   (0.0 deg pitch, eye-relative y = 0, screen v = 0.5); keeping every bezel corner at
#   y <= 0 guarantees pods stay below the horizon and off the roof/windscreen header.
DSF_HFOV_DEG = exe_default(436)
DSF_SPEED_HFOV_DEG = exe_default(540)
DSF_ASPECT = 16.0 / 9.0
VANILLA_ASPECTS = (DSF_ASPECT, 4.0 / 3.0)
DSF_NEAR_BASE = 0.0035
DSF_NEAR_FOV_SCALE = 56.0
DSF_NEAR_CLIP = DSF_NEAR_BASE * (DSF_NEAR_FOV_SCALE / math.radians(DSF_HFOV_DEG))
_TAN_HFOV_HALF = math.tan(math.radians(DSF_HFOV_DEG / 2.0))
_SPEED_FOV_SCALE = _TAN_HFOV_HALF / math.tan(math.radians(DSF_SPEED_HFOV_DEG / 2.0))

# DSF's single-player driving HUD rectangles on the 1280 x 720 canvas, normalised to
# (u0, u1, v0, v1) in [0, 1] x [0, 1] (media/GUI_SinglePlayer.fchunk SDFF[0] SDF4 payload
# at +0x20, pointer base SDFF[0]+0x34 = SDF4+0x14; confirmed-static and verified to 1 px
# against 1280 x 720 in-game -Ui shots; research/cockpit.md):
# - Bottom-left tier-4 boost/resource bar: SP_resource_bar_front_4 (@SDF4+0x390ed8,
#   410 x 26 centred at (330, 642) -> x in [125, 535], y in [629, 655]; back_4 @0x390b88,
#   407 x 26 at (331, 642)), extended to left/bottom screen edges.
# - Bottom-left ~HINT prompt: Msh.HintIcon (@SDF4+0x397804, 43 x 43 centred at (143, 595)
#   -> x in [121.5, 164.5], y in [573.5, 616.5]) + hint_text (@SDF4+0x3dce8c, left-centred
#   at (165, 596), rendered "HINT" right edge x = 209 px on 1280 x 720), extended to left
#   screen edge and down to the resource bar at y = 629.
# - Bottom-right brand badge: vehicle_brand_driving (@SDF4+0x3d21bc, bottom-centre anchor
#   (1020, 586), scale 0.9 x 0.9 on BADGE_BOX 98 x 56 = 88.2 x 50.4 -> x in [975.9, 1064.1],
#   y in [535.6, 586.0]).
# - Bottom-right car panel: speedometer_number (@SDF4+0x3d22f8, right-centre (1147, 605),
#   scale 0.8 x 0.9, digit cap top y = 576), 2d_car_mph (@SDF4+0x37f7c4, 32 x 18 at
#   (1164, 614)), 2d_cardamage_front (@SDF4+0x37f1f8, 175 x 26 at (1065, 642) -> left
#   x = 977.5), vehicle_model_driving (@SDF4+0x3d2080, top-centre (1020, 585)), extended to
#   right/bottom edges. (2d_MiniMap_front @SDF4+0x380928 sits at top-centre v < 0.27.)
HUD_RECTS: tuple[tuple[float, float, float, float], ...] = (
    (0.0, 535.0 / 1280.0, 629.0 / 720.0, 1.0),
    (0.0, 209.0 / 1280.0, 573.5 / 720.0, 629.0 / 720.0),
    (975.9 / 1280.0, 1064.1 / 1280.0, 535.6 / 720.0, 586.0 / 720.0),
    (977.5 / 1280.0, 1.0, 576.0 / 720.0, 1.0),
)

# Virtual display housing & placement parameters (pod_display / wheel_display_pod):
# - DSF vertex quantisation lattice (forza2dsf.POSITION_SCALE = 4096): each int16 axis step
#   is 1/4096 m = 0.2441 mm, so two adjacent surfaces can close by at most sqrt(3)/4096 =
#   0.4229 mm (24-bit Z-buffer ULP at 1.1 m with n = 0.1604 m is 0.00045 mm). Using 4 steps
#   (4/4096 = 0.9766 mm > 2 * sqrt(3)/4096) for each inter-plane guard guarantees non-overlap
#   after 16-bit quantisation against exact frustum-clipped dash/cowl triangles:
#   live patches (+POD_QUANT_GUARD) > screen (0) > bezel (-POD_BEZEL_INSET) > exact dash
#   (-POD_SCREEN_LIFT), and housing back extends POD_QUANT_GUARD behind exact deepest dash.
DSF_POS_STEP = 1.0 / 4096.0
POD_QUANT_GUARD = 4.0 * DSF_POS_STEP
POD_BEZEL_INSET = 4.0 * DSF_POS_STEP
POD_SCREEN_LIFT = POD_BEZEL_INSET + POD_QUANT_GUARD
# Only for callers without posed arms (hands=False): measured on the vanilla 177 mm rim.
POD_WHEEL_CLEAR = arms.FIST_RIM_OVERHANG
POD_RESOLUTION = 256  # pixels across the 90-degree search buffer
POD_TILE = 16  # screen tile size (pixels) for exact frustum-triangle lookup
POD_STEP = 3  # pixels between candidate centres
POD_ALPHA_STEPS = 64  # descending linear scan steps for planar size-ratio fraction (step 1/64 ~ 1.6%)

# Pure design parameters not determined by DSF/Forza data (kept unchanged, marked per AGENTS.md):
POD_BEZEL = 0.006  # TODO(fit, #505): housing bezel width (m); pure design choice
POD_DEPTH = 0.15  # TODO(fit, #505): max dashboard fall-away behind housing (m); pure design choice
POD_COWL_SUPPORT = 0.5  # TODO(fit, #505): min cowl-backed fraction of an open-cockpit pod and its base band
POD_COWL_BASE_FRAC = 0.25  # TODO(fit, #505): bottom fraction of an open-cockpit pod required to be cowl-backed
# An open cockpit's bodywork round the wheel (ARX-02a: a_pillar; R10: hood): pod_display(cowl=True).
COWL_SECTIONS = re.compile(r"^(hood|a_pillar)", re.I)


@dataclass(frozen=True)
class PodCamera:
    """Straight-ahead DriverEye. Angles in radians, travel in Forza metres."""

    rest: float = math.radians(DSF_HFOV_DEG)
    speed: float = math.radians(DSF_SPEED_HFOV_DEG)
    advance: float = exe_default(542)

    @classmethod
    def from_vo3d(cls, data: bytes) -> PodCamera:
        v = VO3D.parse(data)
        return cls(math.radians(v.get(436)), math.radians(v.get(540)), v.get(542))

    def max_half_width(self, depth: float) -> float:
        """Upper bound on D(s) tan(H(s)/2), tight to roundoff. See research/cockpit.md."""
        delta = self.speed - self.rest
        travel = self.advance

        def slope(s):
            # Sign of the derivative. This numerator has derivative -travel * delta * (1 + cos H).
            return delta * (depth - travel * s) - travel * math.sin(self.rest + delta * s)

        if slope(0) <= 0:
            return depth * math.tan(self.rest / 2)
        if slope(1) >= 0:
            return (depth - travel) * math.tan(self.speed / 2)
        lo, hi = 0.0, 1.0
        while lo < (mid := (lo + hi) / 2) < hi:
            if slope(mid) > 0:
                lo = mid
            else:
                hi = mid
        # Bracket the peak from above with the larger of each factor on [lo, hi].
        return (depth - travel * lo) * math.tan((self.rest + delta * hi) / 2)


_DEFAULT_CAMERA = PodCamera()


def _pod_camera(source: bytes | Path | None, name: str) -> PodCamera:
    """Evaluate only for wheel displays. Host-free ports replace the template's
    camera during post-conversion handling. Use that same synthesis here. Hub
    offsets only re-anchor the chassis and never enter p436/p540/p542."""
    if source is None:
        return _DEFAULT_CAMERA
    if isinstance(source, Path):
        from dsfforza.build import handling_dsf

        params, _ = handling_dsf.synthesize_vo3d(name, [source], hub_y=0, axle_mid=0, log=lambda _: None)
        source = VO3D(0, params).build()
    return PodCamera.from_vo3d(source)


def project_uv(rays, *, aspect=DSF_ASPECT, hfov=_DEFAULT_CAMERA.rest, advance=0.0):
    """Forza eye-relative points (N, 3) to normalised screen coordinates (-z forward)."""
    import numpy as np

    arr = np.asarray(rays, dtype=np.float64)
    depth = -arr[:, 2] - advance
    ok = depth > 0
    width = 2 * np.where(ok, depth, 1.0) * math.tan(hfov / 2)
    u = np.where(ok, 0.5 + arr[:, 0] / width, -1.0)
    v = np.where(ok, 0.5 - aspect * arr[:, 1] / width, -1.0)
    return u, v


def in_hud(u, v):
    """True where normalised screen coordinates (u, v) fall inside any HUD_RECTS box."""
    import numpy as np

    u_arr = np.asarray(u, dtype=np.float64)
    v_arr = np.asarray(v, dtype=np.float64)
    mask = np.zeros(u_arr.shape, dtype=bool)
    for u0, u1, v0, v1 in HUD_RECTS:
        mask |= (u_arr >= u0) & (u_arr <= u1) & (v_arr >= v0) & (v_arr <= v1)
    return mask


def in_hud_swept(u, v):
    """Fixed-eye diagnostic only. True where rest-FOV coordinates `(u, v)` sweep through any HUD_RECTS box as DSF's
    cockpit hFOV widens from DSF_HFOV_DEG (70 deg) to DSF_SPEED_HFOV_DEG (100 deg) with
    speed (exact 1D slab test over scale s in [_SPEED_FOV_SCALE, 1.0])."""
    import numpy as np

    du = np.asarray(u, dtype=np.float64) - 0.5
    dv = np.asarray(v, dtype=np.float64) - 0.5
    mask = np.zeros(du.shape, dtype=bool)
    for u0, u1, v0, v1 in HUD_RECTS:
        lo = np.full(du.shape, _SPEED_FOV_SCALE, dtype=np.float64)
        hi = np.ones(du.shape, dtype=np.float64)
        ok = np.ones(du.shape, dtype=bool)
        for d, a, b in ((du, u0 - 0.5, u1 - 0.5), (dv, v0 - 0.5, v1 - 0.5)):
            pos = d > 1e-12
            neg = d < -1e-12
            zero = ~(pos | neg)
            ok &= ~(zero & ((a > 0.0) | (b < 0.0)))
            safe = np.where(pos | neg, d, 1.0)
            t1 = np.where(pos, a / safe, np.where(neg, b / safe, _SPEED_FOV_SCALE))
            t2 = np.where(pos, b / safe, np.where(neg, a / safe, 1.0))
            lo = np.maximum(lo, t1)
            hi = np.minimum(hi, t2)
        mask |= ok & (lo <= hi)
    return mask


def _convex_hull_2d(pts):
    """Counter-clockwise 2D convex hull (Monotone Chain) of an iterable of (x, y) pairs."""
    import numpy as np

    ordered = sorted({(float(x), float(y)) for x, y in pts})
    if len(ordered) <= 2:
        return np.array(ordered, dtype=np.float64)

    def cross(o, a, b) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in ordered:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0.0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(ordered):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0.0:
            upper.pop()
        upper.append(p)
    return np.array(lower[:-1] + upper[:-1], dtype=np.float64)


def _poly_hits_hud(poly) -> bool:
    """Exact 2D Separating Axis Theorem intersection between convex polygon `poly` (M, 2)
    and any box in HUD_RECTS."""
    import numpy as np

    pmin_u, pmax_u = float(poly[:, 0].min()), float(poly[:, 0].max())
    pmin_v, pmax_v = float(poly[:, 1].min()), float(poly[:, 1].max())
    edges = np.roll(poly, -1, axis=0) - poly
    axes = np.stack((-edges[:, 1], edges[:, 0]), axis=-1)
    p_proj = poly @ axes.T
    p_lo, p_hi = p_proj.min(axis=0), p_proj.max(axis=0)
    for u0, u1, v0, v1 in HUD_RECTS:
        if pmax_u < u0 or pmin_u > u1 or pmax_v < v0 or pmin_v > v1:
            continue
        rc = np.array(((u0, v0), (u1, v0), (u1, v1), (u0, v1)), dtype=np.float64)
        r_proj = rc @ axes.T
        if not ((p_hi < r_proj.min(axis=0)) | (r_proj.max(axis=0) < p_lo)).any():
            return True
    return False


def _quad_hits_hud(cu, cv) -> bool:
    """True if the convex 4-corner projected bezel quad `(cu, cv)` intersects any HUD_RECTS
    box at rest FOV (exact 2D SAT check)."""
    import numpy as np

    return _poly_hits_hud(np.stack((cu, cv), axis=-1))


def _camera_clear(corners, camera: PodCamera, *, hud: bool) -> bool:
    """Test a bezel over the whole speed interval. D*H is concave and D*tan(H/2)
    has no interior minimum (PodCamera.max_half_width), so endpoint tests suffice
    for near and viewport. 16:9 is tighter vertically, with identical horizontal bounds."""
    import numpy as np

    depth = -corners[:, 2]
    end = depth - camera.advance
    if (np.minimum(depth * camera.rest, end * camera.speed) < DSF_NEAR_BASE * DSF_NEAR_FOV_SCALE).any():
        return False
    outer = np.minimum(depth * math.tan(camera.rest / 2), end * math.tan(camera.speed / 2))
    if (np.maximum(abs(corners[:, 0]), DSF_ASPECT * abs(corners[:, 1])) > outer).any():
        return False
    if not hud:
        return True

    # The top edge of the highest HUD rectangle is the same in either aspect.
    if np.all(-DSF_ASPECT * corners[:, 1] < (2 * min(r[2] for r in HUD_RECTS) - 1) * outer):
        return True
    # Each corner stays on its own radial segment, including any interior
    # turnaround. Their hull contains every projected quad by convexity. It
    # can conservatively include points reached at different times on a tilted face.
    inner = np.array([camera.max_half_width(float(d)) for d in depth])
    offsets = corners[:, :2] / (2 * np.stack((outer, inner))[:, :, None])
    hull = _convex_hull_2d(offsets.reshape(-1, 2))
    return not any(_poly_hits_hud(0.5 + hull * (1, -aspect)) for aspect in VANILLA_ASPECTS)


def rim_grips(wheel: Wheel) -> list[tuple]:
    """Where the hands hold the rim (Forza space): dsfcars.asi [hands] moves each of
    the arms' fists (hierarchy.ARMS_GRIPS, about the hub's column) onto the rim at its
    angle about the column."""
    out = []
    for g in ARMS_GRIPS:
        d = (-g[0], g[1], -g[2])  # DSF model axes -> Forza's
        d = _sub(d, _scale(wheel.axis, _dot(d, wheel.axis)))
        out.append(_add(wheel.centre, _scale(_norm(d), wheel.radius)))
    return out


def _disc_mask(rays, eye, centre, normal, radius):
    """Rays (N, 3) from `eye` that cross the plane through `centre` (normal
    `normal`) ahead of the eye within `radius` of the centre."""
    import numpy as np

    normal = np.array(normal, dtype=np.float64)
    rel = np.array(centre, dtype=np.float64) - np.array(eye, dtype=np.float64)
    denom = rays @ normal
    with np.errstate(divide="ignore", invalid="ignore"):
        t = (rel @ normal) / denom
        off = rays * t[:, None] - rel
    return (t > 0) & ((off * off).sum(axis=1) < radius * radius)


def _hand_sweep(wheel: Wheel, fists):
    """Axial position and full-turn radius of each posed hand vertex about the steering column."""
    import numpy as np

    axis = _norm(wheel.axis)
    rel = fists - wheel.centre
    return rel @ axis, np.linalg.norm(np.cross(rel, axis), axis=1)


def _wheel_sweep_radius(wheel: Wheel, fists) -> float:
    """Outer radius of the wheel and both fists through a full steering turn."""
    if fists is None or not len(fists):
        return wheel.radius + POD_WHEEL_CLEAR
    # Rotation preserves each vertex's radius. Its maximum on a triangle is
    # at a vertex. Projecting that maximum at the rim plane chose the same
    # pods as revolving the hull edges at their own depths on all 31 cars
    # (research/cockpit.md, "Posed hand sweep").
    _, radii = _hand_sweep(wheel, fists)
    return max(wheel.radius, float(radii.max()))


def _is_open_cockpit(static: dict, eye) -> bool:
    """True when no opaque LOD-0 cockpit geometry lies directly above `eye` (+y):
    open-cockpit racers (LMP, FLM, Furai) have open sky overhead, whereas closed coupes
    have a roof and windscreen so their `a_pillar` must not be used as an open cowl.
    Known edge cases: transparent glass roofs (not opaque) and localized overhead bars
    directly above the single eye ray."""

    ex, ey, ez = float(eye[0]), float(eye[1]), float(eye[2])
    for s in static.values():
        if s.name.lower().startswith("dsf_"):
            continue
        pos = None
        for sub in s.subsections:
            role = fm.classify_cockpit(sub.material)[0]
            if sub.lod != 0 or role in (fm.GLASS, fm.SKIP):
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            if pos is None:
                pos = carbin.pool_arrays(s.lod0_vertices)[0]
            tp = pos[t_arr]  # (T, 3, 3)
            cand = (
                (tp[:, :, 1].max(axis=1) > ey)
                & (tp[:, :, 0].min(axis=1) <= ex)
                & (tp[:, :, 0].max(axis=1) >= ex)
                & (tp[:, :, 2].min(axis=1) <= ez)
                & (tp[:, :, 2].max(axis=1) >= ez)
            )
            if not cand.any():
                continue
            for tri in tp[cand].tolist():
                pa, pb, pc = tuple(tri[0]), tuple(tri[1]), tuple(tri[2])
                if _ray_hit(eye, (0.0, 1.0, 0.0), (pa, pb, pc)) is not None:
                    return False
    return True


@dataclass
class _PodView:
    camera: PodCamera
    rays: object  # (res*res, 3) unit rays
    hit: object  # (res, res) bool
    bad: object  # (res, res) bool
    hits: object  # (res, res, 3) eye-relative surface hits
    ids: object  # (res, res) int64 triangle ids from rasterisation
    tris_rel: object  # (N, 3, 3) eye-relative triangle vertices
    tile_grid: list  # NT x NT screen-tile lookup of support (~bad) triangle ids
    z_cap: float  # open-cockpit forward bulkhead (-z from eye); inf on closed cockpits
    candidates: list[list[tuple[float, int, int]]]  # per floor, sorted by angle from rim top


def _cabin_front_z(sections, eye) -> float:
    """Forward distance (eye.z - min_z) to Forza's cabin tub bulkhead (non-exterior cabin
    sections other than steering_wheel/dsf_*). Separates an open cockpit's cowl from the
    distant outer nose/bonnet without a fitted range constant; returns inf when no cabin
    tub section is present (synthetic tests)."""
    best = 0.0
    ez = float(eye[2])
    for s in sections:
        low = s.name.lower()
        if fm.is_cockpit_exterior(low) or low == "steering_wheel" or low.startswith("dsf_"):
            continue
        if not s.lod0_vertices:
            continue
        pos = carbin.pool_arrays(s.lod0_vertices)[0]
        dz = ez - float(pos[:, 2].min())
        best = max(best, dz)
    return best if best > 0.0 else float("inf")


def _build_tile_grid(parts, owner, flags) -> list:
    """Index support (~flags) triangles into POD_TILE x POD_TILE screen tiles over
    [0, POD_RESOLUTION] for fast exact frustum-depth clipping."""
    import numpy as np

    nt = POD_RESOLUTION // POD_TILE
    grid: list[list[list[int]]] = [[[] for _ in range(nt)] for _ in range(nt)]
    if not len(parts):
        return [[np.empty(0, dtype=np.int64) for _ in range(nt)] for _ in range(nt)]
    px_lo, px_hi = parts[:, :, 0].min(axis=1), parts[:, :, 0].max(axis=1)
    py_lo, py_hi = parts[:, :, 1].min(axis=1), parts[:, :, 1].max(axis=1)
    on = (~flags[owner]) & (px_hi >= 0) & (px_lo <= POD_RESOLUTION) & (py_hi >= 0) & (py_lo <= POD_RESOLUTION)
    x0 = np.clip(px_lo.astype(np.int64) // POD_TILE, 0, nt - 1)
    x1 = np.clip(px_hi.astype(np.int64) // POD_TILE, 0, nt - 1)
    y0 = np.clip(py_lo.astype(np.int64) // POD_TILE, 0, nt - 1)
    y1 = np.clip(py_hi.astype(np.int64) // POD_TILE, 0, nt - 1)
    for i in np.nonzero(on)[0]:
        tid = int(owner[i])
        for ty in range(int(y0[i]), int(y1[i]) + 1):
            row = grid[ty]
            for tx in range(int(x0[i]), int(x1[i]) + 1):
                row[tx].append(tid)
    return [
        [np.unique(np.array(cell, dtype=np.int64)) if cell else np.empty(0, dtype=np.int64) for cell in row]
        for row in grid
    ]


def _clip_poly_plane(poly, plane):
    nxt = []
    n = len(poly)
    for i in range(n):
        va, vb = poly[i], poly[(i + 1) % n]
        da, db = float(va @ plane), float(vb @ plane)
        if da >= 0.0:
            nxt.append(va)
        if (da >= 0.0) != (db >= 0.0):
            nxt.append(va + (da / (da - db)) * (vb - va))
    return nxt


def _clip_tris_frustum(tris, planes, n_vec, upper_d: float, back_cap: float, *, clamp_cap: bool) -> tuple[float, float]:
    """Clip eye-relative triangles `tris` (K, 3, 3) against the 4 inward pod-frustum planes
    and return exact (min_axial, max_axial) along `n_vec`."""
    import numpy as np

    if len(tris) == 0:
        return float("inf"), -float("inf")
    ax = np.einsum("nvc,c->nv", tris, n_vec)
    keep = (ax.max(axis=1) > 0.0) & (ax.min(axis=1) <= upper_d)
    if not keep.any():
        return float("inf"), -float("inf")
    sub = tris[keep]
    ax_k = ax[keep]
    dots = np.einsum("nvc,pc->nvp", sub, planes)
    keep2 = (dots.max(axis=1) >= 0.0).all(axis=1)
    if not keep2.any():
        return float("inf"), -float("inf")
    sub2 = sub[keep2]
    ax2 = ax_k[keep2]
    dots2 = dots[keep2]
    all_in = (dots2 >= 0.0).all(axis=(1, 2))
    lo_all, hi_all = float("inf"), -float("inf")
    if all_in.any():
        lo_in = ax2[all_in].min(axis=1)
        hi_in = ax2[all_in].max(axis=1)
        pos_lo = lo_in[lo_in > 0.0]
        if len(pos_lo):
            lo_all = min(lo_all, float(pos_lo.min()))
        if clamp_cap:
            valid_hi = np.where(lo_in <= back_cap, np.minimum(hi_in, back_cap), -np.inf)
            hi_all = max(hi_all, float(valid_hi.max()))
        else:
            hi_all = max(hi_all, float(hi_in.max()))
    for tri in sub2[~all_in]:
        poly = [tri[0], tri[1], tri[2]]
        for plane in planes:
            if not poly:
                break
            poly = _clip_poly_plane(poly, plane)
        if len(poly) < 3:
            continue
        ds = [float(v @ n_vec) for v in poly]
        lo, hi = min(ds), max(ds)
        if 0.0 < lo < lo_all:
            lo_all = lo
        if clamp_cap:
            hi = min(hi, back_cap) if lo <= back_cap else -float("inf")
        hi_all = max(hi_all, hi)
    return lo_all, hi_all


def _exact_frustum_bounds(
    view: _PodView, vis_ids, corners, px, py, n_vec, cur_dmin: float, back_cap: float, *, cowl: bool
) -> tuple[float, float]:
    """Exact nearest depth across all support triangles overlapping the pod's screen tiles
    (preventing sub-pixel dash/cowl front-clipping) and exact deepest depth across visible
    support triangles `vis_ids` (preventing housing back-edge gaps without inflating depth
    from occluded firewall geometry)."""
    import numpy as np

    planes = np.empty((4, 3), dtype=np.float64)
    for k in range(4):
        p = np.cross(corners[k], corners[(k + 1) % 4])
        if np.dot(p, n_vec) < 0:
            p = -p
        planes[k] = p / np.linalg.norm(p)
    nt = POD_RESOLUTION // POD_TILE
    tx0 = max(0, min(nt - 1, int(px.min()) // POD_TILE))
    tx1 = max(0, min(nt - 1, int(px.max()) // POD_TILE))
    ty0 = max(0, min(nt - 1, int(py.min()) // POD_TILE))
    ty1 = max(0, min(nt - 1, int(py.max()) // POD_TILE))
    cells = [
        view.tile_grid[ty][tx]
        for ty in range(ty0, ty1 + 1)
        for tx in range(tx0, tx1 + 1)
        if len(view.tile_grid[ty][tx])
    ]
    cand_ids = np.unique(np.concatenate(cells)) if cells else np.empty(0, dtype=np.int64)
    ed_min, _ = _clip_tris_frustum(view.tris_rel[cand_ids], planes, n_vec, cur_dmin, back_cap, clamp_cap=False)
    _, ed_max = _clip_tris_frustum(
        view.tris_rel[vis_ids], planes, n_vec, back_cap if cowl else float("inf"), back_cap, clamp_cap=cowl
    )
    return ed_min, ed_max


def _collect_pod_triangles(sections, wheel: Wheel, avoid, *, cowl: bool, hands: bool):
    import numpy as np

    points, flags = [], []
    for s in sections:
        section = s.name.lower()
        pool = None
        for sub in s.subsections:
            role = fm.classify_cockpit(sub.material)[0]
            if sub.lod != 0 or role in (fm.GLASS, fm.SKIP):
                continue
            t = carbin.sub_tri_array(sub)
            if not len(t):
                continue
            if pool is None:
                pool = carbin.pool_arrays(s.lod0_vertices)[0]
            m = sub.material.lower()
            bad = (
                section == "steering_wheel"
                or section.startswith("dsf_")  # another virtual display's housing
                or (fm.is_cockpit_exterior(section) and not (cowl and COWL_SECTIONS.match(section)))
                or m in DIGITAL_TECHNIQUES
                or m == DISPLAY_FACE
                or m.startswith(("gauge", "z_gauge"))
            )
            points.append(pool[t])
            flags.append(np.full(len(t), bad))
    if avoid:  # displays drawn elsewhere (digital_displays): kept clear too
        points.append(np.array(avoid, dtype=np.float64).reshape(-1, 3, 3))
        flags.append(np.full(len(avoid), True))
    if not points:
        return None, None, None
    fists = None
    if hands:
        # Posed 3D cockpit arms (tanner_in_car_arms 6-segment hulls + mod_hands.cpp IK)
        # rasterise directly into the depth buffer so hands, wrists and forearms occlude
        # the dash/cowl accurately in perspective (#287, #505).
        arm_tris, fists = arms.posed_arms(wheel)
        points.append(arm_tris)
        flags.append(np.full(len(arm_tris), True))
    return np.concatenate(points), np.concatenate(flags), fists


def _prepare_pod_view(
    static: dict,
    eye,
    wheel: Wheel,
    gauges: dict,
    *,
    sight_sections=None,
    avoid=(),
    cowl: bool = False,
    hud: bool = True,
    hands: bool = True,
    camera: PodCamera = _DEFAULT_CAMERA,
) -> _PodView | None:
    import numpy as np

    sections = list(sight_sections if sight_sections is not None else static.values())
    points, flags, fists = _collect_pod_triangles(sections, wheel, avoid, cowl=cowl, hands=hands)
    if points is None:
        return None
    res, half = POD_RESOLUTION, POD_RESOLUTION / 2
    e = np.array(eye, dtype=np.float64)
    tris_rel = points - e
    depth = np.zeros(res * res)
    ids = np.full(res * res, -1, dtype=np.int64)
    parts, owner = _screen_parts(tris_rel, 2, -1, half)
    _raster(parts, owner, res, depth, ids)
    tile_grid = _build_tile_grid(parts, owner, flags)
    z_cap = _cabin_front_z(sections, eye) if cowl else float("inf")

    xc = (np.arange(res) + 0.5 - half) / half
    a, b = np.meshgrid(xc, -xc)
    rays = np.stack((a, b, -np.ones_like(a)), axis=-1).reshape(-1, 3)
    rays /= np.linalg.norm(rays, axis=1)[:, None]
    hit = depth > 0
    z = np.where(hit, 1 / np.where(hit, depth, 1), np.inf)
    hits = np.stack((a.ravel() * z, b.ravel() * z, -z), axis=-1)  # eye-relative
    # Open-cockpit candidate centres stay at or aft of the cabin tub's own front bulkhead
    # (-hits[:, 2] <= z_cap), separating the cowl from the outer nose; closed cockpits
    # already flag exterior sections as bad so every non-bad surface is cabin geometry.
    excluded_centres = (-hits[:, 2] > z_cap) if cowl else np.zeros(res * res, dtype=bool)
    bad = (~hit & (not cowl)) | (hit & ((ids < 0) | flags[np.maximum(ids, 0)]))
    bad |= _disc_mask(rays, eye, wheel.centre, wheel.axis, _wheel_sweep_radius(wheel, fists))
    u_pix, v_pix = project_uv(rays, hfov=camera.rest)
    bad |= (u_pix < 0.0) | (u_pix > 1.0) | (v_pix < 0.0) | (v_pix > 1.0)
    # Rays have no placement depth. Only reject centres at rest here, then
    # test the entire finite bezel at its actual depth in _camera_clear.
    if hud:
        excluded_centres |= in_hud(u_pix, v_pix) | in_hud(u_pix, 0.5 + (v_pix - 0.5) * VANILLA_ASPECTS[1] / DSF_ASPECT)
    for g in gauges.values():
        reach = max((math.dist(p, g.pivot) for p in section_points(g.rest)), default=0.0)
        bad |= _disc_mask(rays, eye, g.pivot, g.normal, reach)
    bad_2d = bad.reshape(res, res)
    hit_2d = hit.reshape(res, res)
    excluded_centres_2d = excluded_centres.reshape(res, res)
    hits_3d = hits.reshape(res, res, 3)
    ids_2d = ids.reshape(res, res)

    up_w = _norm(_sub((0.0, 1.0, 0.0), _scale(wheel.axis, wheel.axis[1])))
    top = np.array(_norm(_sub(_add(wheel.centre, _scale(up_w, wheel.radius)), eye)))
    hub = _norm(_sub(wheel.centre, eye))
    score = np.degrees(np.arccos(np.clip(rays @ top, -1.0, 1.0))).reshape(res, res)
    floors = [hub[1]]
    if cowl:
        floors.append(_norm(_sub(_sub(wheel.centre, _scale(up_w, wheel.radius)), eye))[1])
    pix = np.arange(POD_STEP // 2, res, POD_STEP)
    candidates = []
    for floor in floors:
        # Stay at or below the level eye horizon (y = 0, CCamCockpit::vt[29] / DSF p434 = eye.y).
        low = ((rays[:, 1] < floor) | (rays[:, 1] > 0.0)).reshape(res, res)
        candidates.append(
            sorted(
                (float(score[y, x]), int(x), int(y))
                for y in pix
                for x in pix
                if hit_2d[y, x] and not excluded_centres_2d[y, x] and not bad_2d[y, x] and not low[y, x]
            )
        )
    return _PodView(camera, rays, hit_2d, bad_2d, hits_3d, ids_2d, tris_rel, tile_grid, z_cap, candidates)


def _pod_quad_support(view: _PodView, n_vec, px, py, s: float, *, cowl: bool):
    """Evaluate raster coverage, bad pixels, visible triangle ids, and axial depth
    `hits . n_vec` inside the projected pod bezel quad `(px, py)`. Returns
    `(d_min, d_max, vis_ids)` or None."""
    import numpy as np

    res = POD_RESOLUTION
    x0, x1 = max(0, int(px.min())), min(res, int(px.max()) + 1)
    y0, y1 = max(0, int(py.min())), min(res, int(py.max()) + 1)
    if px.min() < 0 or py.min() < 0 or px.max() > res or py.max() > res or x0 >= x1 or y0 >= y1:
        return None
    # Fast corner-pixel reject before building the per-pixel meshgrid.
    cx_i = np.clip(px.astype(np.int64), 0, res - 1)
    cy_i = np.clip(py.astype(np.int64), 0, res - 1)
    if view.bad[cy_i, cx_i].any():
        return None
    gx, gy = np.meshgrid(np.arange(x0, x1) + 0.5, np.arange(y0, y1) + 0.5)
    inside = np.ones(gx.shape, dtype=bool)
    orient = (px[1] - px[0]) * (py[2] - py[0]) - (py[1] - py[0]) * (px[2] - px[0])
    for k in range(4):
        ax, ay, bx, by = px[k], py[k], px[(k + 1) % 4], py[(k + 1) % 4]
        inside &= ((bx - ax) * (gy - ay) - (by - ay) * (gx - ax)) * orient >= 0
    if not inside.any() or view.bad[y0:y1, x0:x1][inside].any():
        return None
    held = view.hit[y0:y1, x0:x1].copy()
    safe_hits = np.where(held[..., None], view.hits[y0:y1, x0:x1], 0.0)
    axial = safe_hits @ n_vec
    if cowl:
        # Distant nose/fender beyond the housing's POD_DEPTH behind `s` (or past the cabin
        # bulkhead + POD_DEPTH) is background sky beyond the cowl lip.
        held &= (axial <= s + POD_DEPTH) & (-safe_hits[..., 2] <= view.z_cap + POD_DEPTH)
        base = inside & (gy >= y1 - POD_COWL_BASE_FRAC * (y1 - y0))
        if not base.any() or held[inside].mean() < POD_COWL_SUPPORT or held[base].mean() < POD_COWL_SUPPORT:
            return None
    mask = inside & held
    d = axial[mask]
    if d.size == 0:
        return None
    vis_ids = np.unique(view.ids[y0:y1, x0:x1][mask])
    vis_ids = vis_ids[vis_ids >= 0]
    return float(d.min()), float(d.max()), vis_ids


def _fits_pod(view: _PodView, n, s: float, size_fn, *, cowl: bool, hud: bool):
    """Test whether a pod centred on unit ray `n` at distance `s` (with display size
    `size_fn(s) -> (w, h)`) fits inside DSF's 16:9 frustum, below the level eye horizon
    (y <= 0), clear of all `view.bad` pixels and both vanilla HUDs across the
    translated speed sweep, and clear of exact frustum-clipped support triangles by POD_SCREEN_LIFT within POD_DEPTH. Returns
    `(front, back, w, h)` or None."""
    import numpy as np

    if s < DSF_NEAR_BASE * DSF_NEAR_FOV_SCALE / view.camera.rest:
        return None
    half = POD_RESOLUTION / 2
    n_vec = np.array(n, dtype=np.float64)
    up_t = _norm(_sub((0.0, 1.0, 0.0), _scale(tuple(n_vec), float(n_vec[1]))))
    right = np.array(_cross(tuple(n_vec), up_t), dtype=np.float64)
    up = np.array(up_t, dtype=np.float64)
    for _ in range(5):
        if cowl and -(n_vec[2] * s) > view.z_cap:
            return None
        w, h = size_fn(s)
        hw, hh = w / 2 + POD_BEZEL, h / 2 + POD_BEZEL
        corners = np.array(
            [n_vec * s + right * cx + up * cy for cx, cy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh))]
        )
        if (corners[:, 1] > 0.0).any():
            return None
        pz = -corners[:, 2]
        if not _camera_clear(corners, view.camera, hud=hud):
            return None
        px = half + half * corners[:, 0] / pz
        py = half - half * corners[:, 1] / pz
        support = _pod_quad_support(view, n_vec, px, py, s, cowl=cowl)
        if support is None:
            return None
        d_min, d_max, vis_ids = support
        if d_min - POD_SCREEN_LIFT < s - 1e-4:
            s = d_min - POD_SCREEN_LIFT
            continue
        if d_max - s > POD_DEPTH + 1e-9:
            return None
        ed_min, ed_max = _exact_frustum_bounds(view, vis_ids, corners, px, py, n_vec, d_min, s + POD_DEPTH, cowl=cowl)
        d_min = min(d_min, ed_min)
        d_max = max(d_max, ed_max)
        if d_min - POD_SCREEN_LIFT < s - 1e-4:
            s = d_min - POD_SCREEN_LIFT
            continue
        if d_max - s > POD_DEPTH + 1e-9:
            return None
        return s, d_max, w, h
    return None


def _find_on_view(view: _PodView, size_fn, *, cowl: bool, hud: bool):
    """First candidate on `view` (nearest the top of the rim) where `_fits_pod` succeeds."""
    res = POD_RESOLUTION
    for scored in view.candidates:
        for ang, x, y in scored:
            n = view.rays[y * res + x]
            got = _fits_pod(view, n, float(view.hits[y, x] @ n), size_fn, cowl=cowl, hud=hud)
            if got is not None:
                front, back, w, h = got
                return n, front, back, w, h, ang
    return None


def _build_pod_result(eye, hit, version: int, name: str, *, cowl: bool, hud: bool, alpha: float | None = None):
    n_arr, front, back, w, h, ang = hit
    n = tuple(float(c) for c in n_arr)
    up = _norm(_sub((0.0, 1.0, 0.0), _scale(n, n[1])))
    right = _cross(n, up)
    centre = _add(eye, _scale(n, front))
    d = Display(name, centre, n, up, right, (-w / 2, w / 2, -h / 2, h / 2))
    housing = _housing(d, back - front, version)
    info = {
        "size_cm": [round(100 * w, 1), round(100 * h, 1)],
        "centre": [round(c, 4) for c in centre],
        "distance_m": round(front, 3),
        "depth_cm": round(100 * (back - front), 1),
        "from_rim_top_deg": round(ang, 1),
    }
    if alpha is not None:
        info["visual_angle_ratio"] = round(alpha, 3)
    if cowl:
        info["cowl"] = True
    if not hud:
        info["under_hud"] = True
    return d, housing, {"virtual_display": info}


def _validate_pod_inputs(eye, wheel: Wheel, sizes, angular_size) -> None:
    if sizes is None and angular_size is None:
        raise ValueError("pod_display requires either `sizes` or `angular_size`")
    if not all(math.isfinite(c) for c in eye):
        raise ValueError(f"eye must be finite: {eye}")
    if not (
        all(math.isfinite(c) for c in wheel.centre)
        and all(math.isfinite(c) for c in wheel.axis)
        and math.isfinite(wheel.radius)
        and wheel.radius > 0.0
    ):
        raise ValueError(f"wheel must be finite with positive radius: {wheel}")
    if angular_size is not None:
        w0, h0, d0 = angular_size
        if not (math.isfinite(w0) and math.isfinite(h0) and math.isfinite(d0) and w0 > 0.0 and h0 > 0.0 and d0 > 0.0):
            raise ValueError(f"angular_size (w0, h0, d0) must be positive and finite: {angular_size}")
    if sizes is not None:
        for w, h in sizes:
            if not (math.isfinite(w) and math.isfinite(h) and w > 0.0 and h > 0.0):
                raise ValueError(f"pod size (w, h) must be positive and finite: {(w, h)}")


def pod_display(
    static: dict,
    eye,
    wheel: Wheel,
    gauges: dict,
    version: int,
    sight_sections=None,
    avoid=(),
    sizes=None,
    angular_size: tuple[float, float, float] | None = None,
    *,
    cowl: bool = False,
    name: str = "dsf_dial_panel",
    hud: bool = True,
    hands: bool = True,
    camera: PodCamera = _DEFAULT_CAMERA,
):
    """A virtual display for a moved steering-wheel display, nearest the point just above
    the steering wheel's rim, in front of the dashboard and facing the eye.

    Sizing is specified either by `angular_size=(w0, h0, d0)` (preserving the wheel
    display's planar size-to-distance ratio `k(s) = alpha * (s / d0)` at `alpha = 1.0`,
    or descending over `alpha = k / POD_ALPHA_STEPS` so non-monotonic feasible islands
    are not skipped; a tilted source display has slightly smaller true foreshortened
    angular extent) or by explicit `sizes` ((width, height) in m, largest first). Every
    bezel corner must stay inside both vanilla frusta including the active near
    plane throughout the speed sweep. The pod must clear the swept rim and fists,
    Forza's own gauges/displays, DSF's posed 3D cockpit arms
    (`hands`), and DSF's HUD (`hud`, HUD_RECTS).

    With `cowl` (open cockpits), the bodywork round the wheel (`hood*`, `a_pillar`) holds
    it too, and it may rise above that bodywork into the open sky when POD_COWL_SUPPORT of
    it and of its bottom POD_COWL_BASE_FRAC band is cowl-backed.
    Returns (Display, housing section, report) or (None, None, report)."""
    _validate_pod_inputs(eye, wheel, sizes, angular_size)
    view = _prepare_pod_view(
        static,
        eye,
        wheel,
        gauges,
        sight_sections=sight_sections,
        avoid=avoid,
        cowl=cowl,
        hud=hud,
        hands=hands,
        camera=camera,
    )
    if view is None:
        return None, None, {"virtual_display": "nothing in view"}
    if angular_size is not None:
        w0, h0, d0 = angular_size
        # Descending linear scan rather than binary search: feasibility over alpha is not
        # guaranteed monotonic (a larger pod can pull in nearer support or shift clearance).
        for step in range(POD_ALPHA_STEPS, 0, -1):
            alpha = step / POD_ALPHA_STEPS
            hit = _find_on_view(view, lambda s, a=alpha: (w0 * a * s / d0, h0 * a * s / d0), cowl=cowl, hud=hud)
            if hit is not None:
                return _build_pod_result(eye, hit, version, name, cowl=cowl, hud=hud, alpha=alpha)
        return None, None, {"virtual_display": "no room"}
    for w, h in sizes:
        hit = _find_on_view(view, lambda _s, ww=w, hh=h: (ww, hh), cowl=cowl, hud=hud)
        if hit is not None:
            return _build_pod_result(eye, hit, version, name, cowl=cowl, hud=hud)
    return None, None, {"virtual_display": "no room"}


# pod_display's passes, (cowl, hud): closed cockpits stay on the interior dashboard
# (never floating off an exterior windscreen A-pillar); open cockpits allow the cowl
# bodywork round the wheel (`hood*`, `a_pillar`). Clear of DSF's HUD is always tried first.
POD_CLOSED_PASSES = ((False, True), (False, False))
POD_OPEN_PASSES = ((True, True), (True, False))
POD_PASSES = ((False, True), (True, True), (False, False))


def place_pod(
    static: dict,
    eye,
    wheel: Wheel,
    gauges: dict,
    version: int,
    sight_sections=None,
    passes=None,
    **kw,
):
    """pod_display over `passes` (defaulting to POD_OPEN_PASSES when no roof lies above
    `eye`, else POD_CLOSED_PASSES): the first that finds room, seen from the Forza head
    camera eye."""
    if passes is None:
        passes = POD_OPEN_PASSES if _is_open_cockpit(static, eye) else POD_CLOSED_PASSES
    d, housing, report = None, None, {}
    for cowl, hud in passes:
        d, housing, report = pod_display(static, eye, wheel, gauges, version, sight_sections, cowl=cowl, hud=hud, **kw)
        if d is not None:
            break
    return d, housing, report


def _housing(d: Display, depth: float, version: int) -> carbin.Section:
    """The virtual display's geometry: the screen over the display rectangle, a
    bezel POD_BEZEL wider just behind it, and sides from the bezel back `depth`
    (to the dashboard behind it)."""
    u0, u1, v0, v1 = d.rect
    nrm = _scale(d.normal, -1)
    screen = [d.point(u, v) for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
    b = POD_BEZEL
    rim = [(u0 - b, v0 - b), (u1 + b, v0 - b), (u1 + b, v1 + b), (u0 - b, v1 + b)]
    bezel = [d.point(u, v, -POD_BEZEL_INSET) for u, v in rim]
    back = [d.point(u, v, -depth - POD_QUANT_GUARD) for u, v in rim]
    sides = []
    for k in range(4):
        q = [bezel[k], bezel[(k + 1) % 4], back[(k + 1) % 4], back[k]]
        sides.append((q, _norm(_cross(_sub(q[1], q[0]), _sub(q[3], q[0])))))
    return _dial_section(
        d.section, version, {"dsf_dial_display": [(screen, nrm)], "dsf_dial_bezel": [(bezel, nrm)] + sides}
    )


def drop_unturned(cf: CockpitFit, gauge_slots: dict[int, int]) -> list[str]:
    """Take out the speed and tach needles (Forza's or the dash scene's) whose
    gauge id the host's gauge table has no entry for, after add_gauge_records:
    only hosts without any gauge record (vanilla 250, the Volt's, and four
    unused ones). The engine would leave such a needle unturned, so it isn't
    drawn at all. Returns the families dropped (cf.unturned, the report's
    `no_host_gauge`)."""
    dropped = [f for f in cf.gauges if f in GAUGE_IDS and GAUGE_IDS[f] not in gauge_slots]
    for f in dropped:
        cf.gauges.pop(f)
        cf.needles.pop(f, None)
        cf.calibration.pop(f, None)
    cf.unturned = dropped
    return dropped


def _needle_section(n, version):
    """Clip the moving quad to the source mask. GPCH 151 ignores texture alpha.
    Share run boundaries even at holes and forks so position quantisation
    cannot open T-junction cracks (research/cockpit.md, Moving needle artwork)."""
    import numpy as np

    from dsfforza.convert import digital_dash as dd

    image = n["rgba"]
    uv, indices = dd.needle_geometry(image)
    u, v = uv.T[..., None]
    # Both the pivot triangle (Anark) and the planar WPF fit (FH4)
    # give a single affine mapping over the entire rotating image.
    tl, tr, _, bl = np.asarray(n["corners"])
    positions = tl + (tr - tl) * u + (bl - tl) * v
    normal = n["patch"].towards_eye
    pool = [
        carbin.Vertex(tuple(p), tuple(t), (0, 0), normal, bytes(8))
        for p, t in zip(positions.tolist(), uv.tolist(), strict=True)
    ]
    sub = carbin.SubSection("dsf_needle", 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, indices)
    sub.needle_image = image
    zero = (0.0, 0.0, 0.0)
    return carbin.Section(f"{n['family']}_min", zero, zero, zero, pool, pool, [sub], version)


def dash_needles(plan, version: int) -> list:
    """The dash scene's needles (digital_dash._needles) as DSF needles: (Gauge,
    GaugeCalibration) with the moving subtree on a clipped textured quad at its fitted rest
    (0 rpm / 0 mph), turned by the engine like a Forza needle."""
    out = []
    for n in plan.needles:
        normal = _scale(n["patch"].towards_eye, -1)  # into the dash
        section = _needle_section(n, version)
        unit = GAUGE_UNITS[n["family"]]
        sweep = max(1, round(n["per_unit"] * unit))
        span = (-1 if n["reverse"] else 1) * n["per_unit"] * n["top"]
        g = Gauge(n["family"], n["pivot3d"], normal, span, section)
        cal = GaugeCalibration(
            n["family"], GAUGE_IDS[n["family"]], sweep, n["reverse"], 0.0, round(n["top"], 1), 0.0, "dash scene needle"
        )
        out.append((g, cal))
    return out


WHEEL_DISPLAY_LIFT = POD_QUANT_GUARD  # m: 4/4096 m DSF vertex quantisation guard in front of housing screen
DASH_PANEL = "dsf_dash_panel"  # the housing of a moved wheel display (pod_display name)


def wheel_display_pod(
    static: dict,
    eye,
    wheel: Wheel,
    gauges: dict,
    version: int,
    sight_sections=None,
    *,
    pod_source: bytes | Path | None = None,
    name: str = "",
) -> tuple:
    """The steering wheel's digital displays (display_patches(on_wheel=True)) moved onto a
    virtual display in view (pod_display: on the dashboard, or on an open cockpit's cowl),
    so the dash scene can be drawn on them live. DSF's digital dials can't follow the
    wheel: their shader has no skin input and transforms by g_ObjectToWorld alone, and the
    needles' by g_InstrumentTransforms alone (research/cockpit.md, "Displays on the
    steering wheel"). The patches keep their UVs, so they show the same window of the
    scene; their points move rigidly (and scale by planar size-to-distance ratio `k = alpha * s / d0`)
    from the wheel display's plane onto the virtual display's. Returns (moved patches,
    housing section, report) or ([], None, report)."""
    from dsfforza.convert import digital_dash

    patches = display_patches(static, eye, on_wheel=True)
    if not patches:
        return [], None, {"virtual_display": "no display on the steering wheel"}
    towards = _norm(_mean([p.towards_eye for p in patches]))
    n = _scale(towards, -1)  # into the wheel, as Display.normal
    up = _norm(_sub((0.0, 1.0, 0.0), _scale(n, n[1])))
    right = _cross(n, up)
    pts = [q for p in patches for tri in p.points for q in tri]
    centre = _mean(pts)
    us = [_dot(_sub(q, centre), right) for q in pts]
    vs = [_dot(_sub(q, centre), up) for q in pts]
    w, h = max(us) - min(us), max(vs) - min(vs)
    centre = _add(_add(centre, _scale(right, (max(us) + min(us)) / 2)), _scale(up, (max(vs) + min(vs)) / 2))
    d0 = math.dist(eye, centre)
    if not (math.isfinite(w) and math.isfinite(h) and math.isfinite(d0) and w > 0.0 and h > 0.0 and d0 > 0.0):
        return [], None, {"virtual_display": "degenerate wheel display"}
    d, housing, report = place_pod(
        static,
        eye,
        wheel,
        gauges,
        version,
        sight_sections,
        angular_size=(w, h, d0),
        name=DASH_PANEL,
        camera=_pod_camera(pod_source, name),
    )
    if d is None:
        return [], None, report
    k = d.size[0] / w
    report["virtual_display"]["scale"] = round(k, 2)
    report["virtual_display"]["wheel_display_cm"] = [round(100 * w, 1), round(100 * h, 1)]

    def move(q):
        rel = _sub(q, centre)
        return d.point(k * _dot(rel, right), k * _dot(rel, up), WHEEL_DISPLAY_LIFT)

    moved = [
        digital_dash.DisplayPatch(
            DASH_PANEL,
            p.subsection,
            p.transform,
            [[move(q) for q in tri] for tri in p.points],
            p.uv0,
            _scale(d.normal, -1),
        )
        for p in patches
    ]
    return moved, housing, report


def digital_displays(
    static: dict,
    eye,
    folder: Path,
    forza,
    wheel: Wheel | None = None,
    gauges=None,
    version: int = 3,
    sight_sections=None,
    *,
    hd_dash: bool = False,
    pod_source: bytes | Path | None = None,
) -> tuple:
    """The car's dash scene (folder/digitalgauge, formats/anark.py; shared textures and
    fonts in <cache>/<game>/dash_media) drawn live on its digital displays
    (digital_dash.build_plan): the displays' subsections leave the cabin (the plan draws
    them in kind 1) and are saved on `plan.replaced_subsections` (`{section: [SubSection]}`)
    so the chase cabin (kind 2, which does not draw `plan`) can restore them without a
    dashboard hole (#460). A car whose only display is on the steering wheel and whose
    needles (`gauges`) lack a speedometer or tachometer gets it on a virtual display
    (wheel_display_pod, needs `wheel`; the wheel keeps its own). Returns (plan
    or None, report: "provides" lists the speed/tach readouts it drives, extra static
    sections: the virtual display's housing)."""
    import copy

    from dsfforza.convert import dash_scene, digital_dash

    dash_dir = Path(folder) / "digitalgauge"
    media = Path(folder).parent / "dash_media"
    if not dash_dir.is_dir() or not media.is_dir():
        return None, {"skipped": "no dash scene"}, {}
    stems = [p for p in dash_dir.iterdir() if p.suffix.lower() == ".bsg"]
    own = [p for p in stems if p.stem.lower() == f"dash_{Path(folder).name}".lower()] or stems
    if len(own) != 1:
        return None, {"skipped": f"{len(stems)} dash scenes"}, {}
    patches = display_patches(static, eye)
    extra, moved = {}, {}
    if not patches and wheel is not None and not {"speed", "tach"} <= set(gauges or {}):
        patches, housing, moved = wheel_display_pod(
            static, eye, wheel, gauges or {}, version, sight_sections, pod_source=pod_source, name=folder.name
        )
        if housing is not None:
            extra[housing.name] = housing
    if not patches:
        return None, {"skipped": "no display off the steering wheel", **moved}, {}
    try:
        dash = dash_scene.Dash(own[0].with_suffix(""), media)
        dash.is_fm4 = version == 2
        redline = getattr(forza, "redline", 0.0) or dash.number("TACH_MAX")
        needs_rpm = (
            any(dash.bound(k) is not None for k in digital_dash.RPM_METERS)
            or "tach" in digital_dash._turning(dash).values()
        )
        if needs_rpm and not redline:
            return None, {"skipped": "no redline or TACH_MAX"}, {}
        plan = digital_dash.build_plan(dash, patches, redline, hd_dash=hd_dash)
    except Exception as error:  # noqa: BLE001 - a scene this decoder can't draw: logged (convert_interior), the display stays
        return None, {"skipped": f"{type(error).__name__}: {error}"[:200]}, {}
    if plan is None:
        return None, {"skipped": "no room in the texture"}, {}
    drawn: dict = {}
    for p in patches:  # the plan draws these now (a moved wheel display: the wheel keeps its own)
        if p.section in static:
            drawn.setdefault(p.section, set()).add(p.subsection)
    replaced: dict[str, list] = {}
    for name, subs in drawn.items():
        sec = copy.copy(static[name])
        replaced[name] = [sub for k, sub in enumerate(sec.subsections) if k in subs]
        sec.subsections = [sub for k, sub in enumerate(sec.subsections) if k not in subs]
        static[name] = sec
    plan.replaced_subsections = replaced
    rep = dict(plan.report)
    rep["provides"] = sorted(
        {f for f, k in (("speed", "speed"), ("tach", "bar_pieces"), ("tach", "tach")) if rep.get(k)}
        | {n["family"] for n in plan.needles}
        | ({"tach"} if "METER_TACH" in rep.get("live_meters", []) else set())
    )
    rep["missing"] = sorted(dash.assets.missing)
    if moved:
        rep["moved_from_wheel"] = moved["virtual_display"]
    return plan, rep, extra
