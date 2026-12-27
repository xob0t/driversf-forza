"""Rim profiles, face rasterisation and speed-blur disc geometry."""

from __future__ import annotations

import math
from itertools import pairwise

import numpy as np

from dsfforza.formats import carbin

from ._materials import is_blur_disc, wheel_role

# --- wheel speed blur (research/wheels.md, "Speed blur") ---------------------------------
#
# Vanilla wheels fade a blurred disc in as they spin. Their wheel parts draw the sharp rim on
# GLOBAL_Wheel_Blur and a disc over the rim face on GLOBAL_Wheel_Blur_SpokeDisc (or _Disc),
# both alpha-blended, MODL flag 7, stride 20. The blur programs (SSIC GPCH 21 to 40) take the
# opacity from vertex semantic 9 byte 3 and the wheel's blur amount b (1.15 x
# g_v4PerPanelData[s9 byte 1].y, set by the engine per wheel): byte 3 = 0 fades out
# (1.15 - b), 1 stays opaque, 2 fades in (2.5 b - 0.15, opaque from b ~ 0.46). Of the 140
# four-wheeled vanilla vehicles, 116 put their sharp rim on byte 3 = 0, 93 add a SpokeDisc
# and 26 a Disc on byte 3 = 2; caps on the vehicle's Chassis material stay at byte 3 = 1.
# The SpokeDisc pixel shader draws grey (texel red) x g_vec4WheelBlurColour (the vehicle's
# SPSR third set), gloss from green, alpha = blue x opacity.
#
# A port's sharp rims fade out via FORZA_WheelRim (s9.byte3 = 0, rs_zwriteenable = 1, PS clip
# at zero opacity) or vanilla GLOBAL_Wheel_Blur (cars without wheel.xds / tiling rims, no PS
# clip). The blur disc (wheel_blur_section) sits flush on the front-most front-facing sharp-rim
# swept envelope x_env(r) sampled on dsf_materials.WHEEL_BLUR_RINGS x WHEEL_BLUR_ANGLES (64 x 180)
# via face_raster, simplified by Douglas-Peucker within WHEEL_BLUR_FLAT (1 mm) and refined to
# WHEEL_BLUR_NORMAL_FLAT (0.05) on rotational-mean 3D normals, out to the outboard tyre inner
# bead radius. Lifting by WHEEL_BLUR_LIFT (WHEEL_BLUR_FLAT + 1 DSF stride-20 int16 LSB = 1.244 mm)
# keeps the rs_zwriteenable = 0 disc strictly in front of the rs_zwriteenable = 1 sharp rim
# across the 15 mph cross-fade and on vanilla GLOBAL_Wheel_Blur wheels without inflating deep
# dishes or overhanging the tyre sidewall (research/wheels.md, "Speed blur").
# Both UVs map the disc like vanilla discs (u = 0.5 - z / 2R, v = 0.5 - y / 2R in the DSF wheel
# frame): UV0 into that slot, R the largest edge of the disc's LODs (one map for all of them,
# as they share the slot's ramp); UV1 onto the shared SpokeDisc's texture, R each LOD's edge.
# Without the picture (no wheel archive, --textures none) the disc uses the shared SpokeDisc.
# Forza's own LOD 5 wheel (503 of the 573 roster cars; 17 at LOD 3) has no sharp rim at all,
# only its blur_rim disc; there the disc is the rim and stays (byte 3 = 1).
WHEEL_BLUR_SECTION = "dsf_wheel_blur"
WHEEL_BLUR_FADE_OUT = bytes((0, 0, 0, 0))  # s9: sharp rim fades out with the wheel's speed
WHEEL_BLUR_FADE_IN = bytes((0, 0, 0, 2))  # s9: fades in with the wheel's speed
WHEEL_BLUR_ALWAYS = bytes((0, 0, 0, 1))  # s9: always drawn (a LOD whose rim is the disc)
WHEEL_BLUR_FLAT = 0.001  # m: radial polyline simplification bound on the rim depth profile x_env(r)
# ~2 DSF s5 spherical-normal quantization steps (pi / 127 ~= 0.0247 rad in vertices.spherical);
# segment RMS normal error above this inserts a knot, paralleling WHEEL_BLUR_FLAT.
WHEEL_BLUR_NORMAL_FLAT = 0.05
WHEEL_BLUR_SEGMENTS = 24
# Axial clearance over x_env(r): one radial polyline tolerance (WHEEL_BLUR_FLAT = 1 mm) plus two
# DSF stride-20 short4 position LSBs (2/4096 m ~= 0.488 mm, vertices.py: +/-0.5 LSB rounding on
# rim and disc plus 1 LSB strict separation), keeping the zwrite=0 blur disc strictly in front of
# the zwrite=1 sharp rim even after int16 quantization during the 15 mph cross-fade and on vanilla
# GLOBAL_Wheel_Blur wheels (GPCH 124, no PS clip).
WHEEL_BLUR_LIFT = WHEEL_BLUR_FLAT + 2.0 / 4096.0


def _collect_blur_lod_geometry(sections, lod: int, centre, *, has_rim: bool):
    """Front-facing rim triangles, their vertex normals, and outboard tyre inner bead radius at
    `lod` (Forza wheel frame: axle along x, rim face toward -x). Excludes shadows, ghosts, our own
    blur disc, and Forza's `blur_*` subsections when a sharp rim exists at `lod`."""
    _, cy, cz = centre
    tri_chunks, nrm_chunks, tyre_chunks = [], [], []
    for s in sections:
        for sub in s.subsections:
            n = sub.material.lower()
            if sub.lod != lod or "shadow" in n or n.startswith("ghost") or is_blur_disc(sub):
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            arrs = carbin.pool_arrays(s.vertices_for(sub))
            tris = arrs[0][t_arr]
            if wheel_role(sub.material) == "tyre":
                tyre_chunks.append(tris.reshape(-1, 3))
                continue
            if has_rim and "blur" in n:
                continue
            tri_chunks.append(tris)
            nrm_chunks.append(arrs[1][t_arr])
    if not tri_chunks:
        return None, None, 0.0
    tris = np.concatenate(tri_chunks, axis=0)
    nrms = np.concatenate(nrm_chunks, axis=0)
    # D3D9 backface culling when viewing the rim face from outside (-x): keep front-facing winding.
    fn_x = (tris[:, 1, 1] - tris[:, 0, 1]) * (tris[:, 2, 2] - tris[:, 0, 2]) - (tris[:, 1, 2] - tris[:, 0, 2]) * (
        tris[:, 2, 1] - tris[:, 0, 1]
    )
    front = fn_x < 0.0
    if front.any():
        tris, nrms = tris[front], nrms[front]
    edge = float(np.hypot(tris[..., 1] - cy, tris[..., 2] - cz).max())
    if tyre_chunks:
        tv = np.concatenate(tyre_chunks, axis=0)
        tr = np.hypot(tv[:, 1] - cy, tv[:, 2] - cz)
        r_max = float(tr.max())
        # Split pooled tyre vertices at the tyre's own axial midpoint to measure the outboard
        # sidewall inner bead (avoids clamping to a smaller inboard tyre bead on 253/721 Forza
        # cars, up to 27.5 mm on SUZ_1_SX4_11). DOD_ViperSRT10_03 also closes the wheel at r = 0,
        # hence the > 0.5 * r_max guard.
        tx_mid = 0.5 * (float(tv[:, 0].min()) + float(tv[:, 0].max()))
        out_r = tr[tv[:, 0] < tx_mid]
        outer = out_r[out_r > 0.5 * r_max]
        if not len(outer):
            outer = tr[tr > 0.5 * r_max]
        if len(outer):
            edge = min(edge, float(outer.min()))
    return tris, nrms, edge


def _blur_rim_profile(tris: np.ndarray, nrms: np.ndarray, centre, edge: float):
    """Combined axial outer-envelope depth profile `x_env(r)`, rotational-mean outward normal
    profile `(u_ax(r), u_rad(r))`, and per-ring radial coverage mask `ring_cov` of the front-most
    rim surface on `dsf_materials.WHEEL_BLUR_RINGS` x `WHEEL_BLUR_ANGLES` (64 x 180) plus endpoints
    `r = 0` and `r = edge` (Forza wheel frame: axle along x, rim face toward -x, outward radial
    vector e_r in (y, z)).
    Returns `(r_grid, x_env, normal_profile, ring_cov)` where `normal_profile = (rr, u_ax, u_rad,
    weight)` (or None if no normals were sampled)."""
    from dsfforza.convert.dsf_materials import WHEEL_BLUR_ANGLES as _ANGLES
    from dsfforza.convert.dsf_materials import WHEEL_BLUR_RINGS as _RINGS

    if edge <= 0.0 or tris is None or not len(tris):
        return None, None, None, None
    cy, cz = centre[1], centre[2]
    rr = (np.arange(_RINGS) + 0.5) / _RINGS * edge
    # Sample r = 0 and just inside edge (0.999 * edge so polygonal rim outer chords still hit)
    # alongside the 64 interior rings in a single face_raster pass.
    r_sample = np.concatenate(([0.0], rr, [edge * 0.999]))
    idx, bw = face_raster(tris, (cy, cz), r_sample, _ANGLES)
    cov = idx >= 0
    if not cov.any():
        return None, None, None, None
    rx = (bw * tris[np.where(cov, idx, 0), :, 0]).sum(-1)
    x_env = np.array([float(rx[k, cov[k]].min()) if cov[k].any() else np.nan for k in range(len(r_sample))])
    if not cov[-1].any():
        v = tris.reshape(-1, 3)
        vr = np.hypot(v[:, 1] - cy, v[:, 2] - cz)
        rim_edge = (vr >= rr[-1]) & (vr <= edge + 1e-6)
        if rim_edge.any():
            x_env[-1] = float(v[rim_edge, 0].min())
    ok_x = np.isfinite(x_env)
    x_env = np.interp(r_sample, r_sample[ok_x], x_env[ok_x])
    r_grid = r_sample.copy()
    r_grid[-1] = edge

    # Rotational-mean outward normals on the 64 interior rings (research/forza-lamps-blur-re.md 2.7).
    idx_in, bw_in, cov_in = idx[1:-1], bw[1:-1], cov[1:-1]
    ring_cov = cov_in.any(1)
    hit_n = (bw_in[..., None] * nrms[np.where(cov_in, idx_in, 0)]).sum(-2)
    nlen = np.linalg.norm(hit_n, axis=-1, keepdims=True)
    ok_n = cov_in & np.isfinite(hit_n).all(-1) & (nlen[..., 0] > 1e-6) & (hit_n[..., 0] < 0.0)
    if not ok_n.any():
        return r_grid, x_env, None, ring_cov
    hit_n = np.where(ok_n[..., None], hit_n / np.where(ok_n[..., None], nlen, 1.0), 0.0)
    theta = (np.arange(_ANGLES) + 0.5) / _ANGLES * 2 * np.pi
    cos, sin = np.cos(theta), np.sin(theta)
    cnt = ok_n.sum(1)
    m_ax = np.where(cnt > 0, (hit_n[..., 0] * ok_n).sum(1) / np.maximum(cnt, 1), -1.0)
    m_rad = np.where(
        cnt > 0,
        ((hit_n[..., 1] * cos[None, :] + hit_n[..., 2] * sin[None, :]) * ok_n).sum(1) / np.maximum(cnt, 1),
        0.0,
    )
    length = np.hypot(m_ax, m_rad)
    u_ax = np.where(length > 1e-6, m_ax / np.maximum(length, 1e-6), -1.0)
    u_rad = np.where(length > 1e-6, m_rad / np.maximum(length, 1e-6), 0.0)
    weight = rr * (cnt / _ANGLES)
    return r_grid, x_env, (rr, u_ax, u_rad, weight), ring_cov


def _blur_rim_normal_profile(sections, lod: int, centre, edge: float):
    """Rotational-mean outward normal (u_ax(r), u_rad(r)) of the front-most rim surface at `lod`."""
    has_rim = wheel_has_rim(sections, lod, centre)
    tris, nrms, _ = _collect_blur_lod_geometry(sections, lod, centre, has_rim=has_rim)
    if tris is None:
        return None
    _, _, normal_profile, _ = _blur_rim_profile(tris, nrms, centre, edge)
    return normal_profile


def _knot_normals(knots: np.ndarray, profile) -> tuple[np.ndarray, np.ndarray]:
    """Fit unit (n_ax, n_rad) at the disc's ring radii `knots` to `_blur_rim_normal_profile`,
    linear between rings and area-weighted like `_knot_skies`, with the hub axis (`knots[0] = 0`)
    pinned to `(-1, 0)` by rotational symmetry and bounded by the rim's own normal range."""
    ax_k = np.full(len(knots), -1.0, dtype=np.float64)
    rad_k = np.zeros(len(knots), dtype=np.float64)
    if profile is None or len(knots) < 2 or knots[-1] <= 0.0:
        return ax_k, rad_k
    rr, u_ax, u_rad, weight = profile
    on = weight > 0.0
    if not on.any():
        return ax_k, rad_k
    basis = np.stack([np.interp(rr, knots, np.eye(len(knots))[j]) for j in range(len(knots))], 1)
    root = np.sqrt(weight[on])
    b0 = basis[on, 0]
    a = basis[on, 1:] * root[:, None]
    # Require non-trivial hat-basis support (> 1e-5) so rounding noise (~1e-16..5e-10 when a knot
    # sits at rr[-1]) never yields a rank-deficient lstsq column that snaps the outer lip to (-1, 0).
    seen = basis[on, 1:].max(0) > 1e-5
    if seen.any():
        ax_fit = np.linalg.lstsq(a[:, seen], (u_ax[on] + b0) * root, rcond=None)[0]
        rad_fit = np.linalg.lstsq(a[:, seen], u_rad[on] * root, rcond=None)[0]
        seen_idx = np.concatenate([[0], np.flatnonzero(seen) + 1])
        ax_k = np.interp(knots, knots[seen_idx], np.concatenate([[-1.0], ax_fit]))
        rad_k = np.interp(knots, knots[seen_idx], np.concatenate([[0.0], rad_fit]))
    ax_lo, ax_hi = float(u_ax[on].min()), float(u_ax[on].max())
    rad_lo, rad_hi = float(u_rad[on].min()), float(u_rad[on].max())
    ax_k[1:] = np.clip(ax_k[1:], min(ax_lo, -1e-3), min(ax_hi, -1e-3))
    rad_k[1:] = np.clip(rad_k[1:], rad_lo, rad_hi)
    ax_k[0], rad_k[0] = -1.0, 0.0
    norm = np.hypot(ax_k, rad_k)
    return ax_k / norm, rad_k / norm


def _select_blur_knots(r_grid: np.ndarray, x_env: np.ndarray, profile) -> list[int]:
    """Select ring knots on `r_grid` (endpoints 0 and edge always kept) so BOTH hold on exit:
    1. max |x_interp - x_env| <= WHEEL_BLUR_FLAT (1 mm) everywhere (Douglas-Peucker);
    2. every interval with >= 2 covered normal rings has area-weighted RMS normal chord error
       against `_knot_normals` <= WHEEL_BLUR_NORMAL_FLAT (0.05).
    Looping depth + normal refinement guarantees that inserting a normal knot never leaves a split
    sub-interval exceeding WHEEL_BLUR_FLAT; strictly increasing len(keep) <= len(r_grid) bounds
    termination."""
    keep = [0, len(r_grid) - 1]
    rr = u_ax = u_rad = weight = on = None
    if profile is not None:
        rr, u_ax, u_rad, weight = profile
        on = weight > 0.0
        if not on.any():
            on = None
    while True:
        while True:
            errs = np.abs(x_env - np.interp(r_grid, r_grid[keep], x_env[keep]))
            errs[keep] = 0.0
            worst = int(np.argmax(errs))
            if float(errs[worst]) <= WHEEL_BLUR_FLAT:
                break
            keep.append(worst)
            keep.sort()
        if on is None:
            return keep
        knots_r = r_grid[keep]
        ax_k, rad_k = _knot_normals(knots_r, profile)
        ax_hat = np.interp(rr, knots_r, ax_k)
        rad_hat = np.interp(rr, knots_r, rad_k)
        err2 = (u_ax - ax_hat) ** 2 + (u_rad - rad_hat) ** 2
        best_idx = None
        best_rms = WHEEL_BLUR_NORMAL_FLAT
        for ka, kb in pairwise(keep):
            if kb - ka < 2:
                continue
            a, b = float(r_grid[ka]), float(r_grid[kb])
            sel = on & (rr > a) & (rr < b)
            if int(sel.sum()) < 2:
                continue
            rms = math.sqrt(float((err2[sel] * weight[sel]).sum() / weight[sel].sum()))
            if rms > best_rms:
                best_rms = rms
                j_rr = int(np.flatnonzero(sel)[int(np.argmax(err2[sel]))])
                cands = r_grid[ka + 1 : kb]
                best_idx = ka + 1 + int(np.argmin(np.abs(cands - rr[j_rr])))
        if best_idx is None:
            return keep
        keep.append(best_idx)
        keep.sort()


def _build_blur_dish(
    verts: list[carbin.Vertex],
    rings: np.ndarray,
    face: np.ndarray,
    ax: np.ndarray,
    rad: np.ndarray,
    *,
    cy: float,
    cz: float,
    edge: float,
    slot: float,
    lod: int,
    has_rim: bool,
) -> carbin.SubSection:
    """Append one LOD's blur-disc vertices and return its SubSection."""
    from dsfforza.convert import forza_materials as fm

    base = len(verts)

    def add(x: float, y: float, z: float, normal: tuple[float, float, float]) -> None:
        dy, dz = y - cy, z - cz
        plain = (0.5 + dz / (2 * edge), 0.5 - dy / (2 * edge))  # the vanilla map, before the turn
        uv0 = (0.5 + dz / (2 * slot), 0.5 - dy / (2 * slot))
        verts.append(carbin.Vertex((x, y, z), uv0, plain, normal))

    add(float(face[0]) - WHEEL_BLUR_LIFT, cy, cz, (-1.0, 0.0, 0.0))
    count = WHEEL_BLUR_SEGMENTS
    for k in range(1, len(rings)):
        n_ax, n_rad = float(ax[k]), float(rad[k])
        rk = float(rings[k])
        xk = float(face[k]) - WHEEL_BLUR_LIFT
        for j in range(count):
            a = 2 * math.pi * j / count
            sin_a, cos_a = math.sin(a), math.cos(a)
            add(xk, cy + rk * sin_a, cz + rk * cos_a, (n_ax, n_rad * sin_a, n_rad * cos_a))
    idx: list[int] = []
    for j in range(count):  # the centre fan
        idx += [base, base + 1 + j, base + 1 + (j + 1) % count]
    for k in range(1, len(rings) - 1):
        inner, outer = base + 1 + (k - 1) * count, base + 1 + k * count
        for j in range(count):
            a, b = inner + j, inner + (j + 1) % count
            c, d = outer + j, outer + (j + 1) % count
            idx += [a, c, d, a, d, b]
    sub = carbin.SubSection(fm.WHEEL_BLUR_TECHNIQUE, lod, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0), idx)
    sub.always = not has_rim
    return sub


def wheel_has_rim(sections, lod: int, centre=(0.0, 0.0, 0.0)) -> bool:
    """Whether the wheel model has a sharp rim at `lod`, not just its blur disc (Forza's
    LOD 5 on 503 roster cars): a subsection the converter draws from the wheel texture
    (fm.classify_wheel; DOD_StealthTurbo_96's whole rim is `wheel_emblem`), not the inner
    rim, reaching half the radius of the wheel's non-tyre geometry (a lone centre cap is
    not a rim)."""
    from dsfforza.convert import forza_materials as fm

    rim = whole = 0.0
    cy, cz = centre[1], centre[2]
    for s in sections:
        for sub in s.subsections:
            n = sub.material.lower()
            role, family = fm.classify_wheel(n)
            if sub.lod != lod or role == fm.TYRE or is_blur_disc(sub):
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            pos = carbin.pool_arrays(s.vertices_for(sub))[0][np.unique(t_arr)]
            reach = float(np.hypot(pos[:, 1] - cy, pos[:, 2] - cz).max())
            whole = max(whole, reach)
            if role == fm.TEXTURED and family == fm.WHEEL and "inner" not in n:
                rim = max(rim, reach)
    return rim > 0 and rim >= 0.5 * whole


def _incomplete_rim_coverage(ring_cov: np.ndarray | None) -> bool:
    """Whether a front-facing sharp rim leaves over half of either the inner (r < 0.5*edge) or
    outer (r >= 0.5*edge) radial band uncovered (e.g. hollow-barrel LOD 5 rims where Forza's
    blur_rim/blur_lip carries the face; across all 728 cached cars every real sharp rim covers
    >= 22/32 inner rings and 32/32 outer rings, while the 12 hollow/partial LOD 5 wheels cover
    0/32 inner or <= 7/32 outer rings)."""
    if ring_cov is None:
        return True
    half = len(ring_cov) // 2
    return int(ring_cov[:half].sum()) < half // 2 or int(ring_cov[half:].sum()) < half // 2


def _lod_blur_profile(sections, lod: int, centre):
    """Resolve `(r_grid, x_env, own_profile, edge, has_rim)` for one wheel LOD, falling back to
    the LOD's own `blur_*` geometry (`has_rim = False`, `always = True`) when `wheel_has_rim` is
    True only because of an edge-on/tapered barrel or partial hubcap/emblem and Forza's `blur_*`
    fills the missing face."""
    has_rim = wheel_has_rim(sections, lod, centre)
    tris, nrms, edge = _collect_blur_lod_geometry(sections, lod, centre, has_rim=has_rim)
    if tris is None or edge < 0.05:
        return None
    r_grid, x_env, own_profile, ring_cov = _blur_rim_profile(tris, nrms, centre, edge)
    if has_rim:
        b_tris, b_nrms, b_edge = _collect_blur_lod_geometry(sections, lod, centre, has_rim=False)
        incomplete = _incomplete_rim_coverage(ring_cov) or (b_tris is not None and edge < 0.75 * b_edge)
        if incomplete and b_tris is not None and b_edge >= 0.05:
            b_rg, b_xe, b_prof, b_cov = _blur_rim_profile(b_tris, b_nrms, centre, b_edge)
            rim_n = 0 if ring_cov is None else int(ring_cov.sum())
            blur_n = 0 if b_cov is None else int(b_cov.sum())
            if b_rg is not None and (blur_n > rim_n or b_edge > edge):
                return b_rg, b_xe, b_prof, b_edge, False
    if r_grid is None:
        return None
    return r_grid, x_env, own_profile, edge, has_rim


def wheel_blur_section(sections, lods, centre=(0.0, 0.0, 0.0)) -> carbin.Section | None:
    """The speed-blur disc of the Forza wheel model (Forza wheel frame, like the model):
    for each Forza wheel LOD in `lods`, a dish round the axle through `centre`
    (CarDims.tyre_centre) hugging the front-most front-facing sharp-rim swept envelope x_env(r)
    (sampled on 64 rings x 180 angles via face_raster, simplified to WHEEL_BLUR_FLAT = 1 mm on
    depth and WHEEL_BLUR_NORMAL_FLAT = 0.05 on rotational-mean normals, lifted by WHEEL_BLUR_LIFT),
    out to the rim's edge clamped by the outboard tyre inner bead radius. One subsection per LOD,
    technique fm.WHEEL_BLUR_TECHNIQUE: UV0 the vanilla disc map over the largest edge of all the
    LODs (the slot dsf_materials writes the disc's texels into), UV1 the vanilla disc map over the
    LOD's own edge (the shared SpokeDisc's texture), and `always` when the LOD has no sharp rim
    (wheel_has_rim). None without a rim."""
    _, cy, cz = centre  # the face's x is the model's own
    raw_dishes = []  # (lod, r_grid, x_env, own_normal_profile, edge, has_rim)
    for lod in sorted(set(lods)):
        resolved = _lod_blur_profile(sections, lod, centre)
        if resolved is not None:
            raw_dishes.append((lod, *resolved))
    finest_rim = min((d[0] for d in raw_dishes if d[5]), default=None)
    profiles: dict[tuple[int, float], tuple | None] = {
        (lod, float(edge)): prof for lod, _, _, prof, edge, _ in raw_dishes
    }
    dishes = []  # (lod, rings, face, ax, rad, edge, has_rim)
    for lod, r_grid, x_env, own_profile, edge, has_rim in raw_dishes:
        src_lod = lod if has_rim or finest_rim is None else finest_rim
        key = (src_lod, float(edge))
        if key not in profiles:
            profiles[key] = own_profile if src_lod == lod else _blur_rim_normal_profile(sections, src_lod, centre, edge)
        prof = profiles[key]
        keep = _select_blur_knots(r_grid, x_env, prof)
        rings = r_grid[keep]
        ax, rad = _knot_normals(rings, prof)
        dishes.append((lod, rings, x_env[keep], ax, rad, edge, has_rim))
    # UV0: one map for every LOD, the largest edge at the slot's border, so the LODs share the
    # slot's radial ramp (dsf_materials._disc_map inverts it) and no vertex leaves the slot.
    slot = max((d[5] for d in dishes), default=1.0)
    verts: list[carbin.Vertex] = []
    subs = [
        _build_blur_dish(verts, rings, face, ax, rad, cy=cy, cz=cz, edge=edge, slot=slot, lod=lod, has_rim=has_rim)
        for lod, rings, face, ax, rad, edge, has_rim in dishes
    ]
    if not subs:
        return None
    lo = tuple(min(v.position[k] for v in verts) for k in range(3))
    hi = tuple(max(v.position[k] for v in verts) for k in range(3))
    version = sections[0].version if sections else 0
    return carbin.Section(WHEEL_BLUR_SECTION, (0.0, 0.0, 0.0), lo, hi, verts, [], subs, version)


_RASTER_CELLS = 1 << 21  # (triangle, angle) pairs tested at a time (memory only)
# Barycentric slack: a sample on an edge two triangles share is inside both despite rounding
# (without it the samples on a fan's spokes fell through to the surface behind).
_EDGE = 1e-9


def face_raster(tris, centre, radii, angles: int):
    """What a spinning wheel shows round the axle: on each ring of `radii` round `centre`
    ((y, z), Forza wheel frame: axle along x, the face toward -x), at `angles` angles
    ((k + 0.5) / angles of a turn), the front-most triangle of `tris` ((n, 3, 3) positions)
    along the axle (smallest x). Triangles seen edge on (no area across the axle) or with
    non-finite corners cover nothing. Returns (triangle index (rings, angles), -1 where
    none covers the sample; barycentric weights of the sample in it (rings, angles, 3))."""
    tris = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    radii = np.asarray(radii, dtype=np.float64).reshape(-1)
    if not len(tris) or not len(radii):
        return np.full((len(radii), angles), -1, dtype=np.int64), np.zeros((len(radii), angles, 3))
    theta = (np.arange(angles) + 0.5) / angles * 2 * np.pi
    cos, sin = np.cos(theta), np.sin(theta)
    from dsfforza import _accel

    fast = _accel.wheel_face_raster(tris, (float(centre[0]), float(centre[1])), radii, cos, sin, _EDGE)
    if fast is not None:
        return fast
    index = np.full((len(radii), angles), -1, dtype=np.int64)
    weights = np.zeros((len(radii), angles, 3))
    y = tris[..., 1] - centre[0]
    z = tris[..., 2] - centre[1]
    x = tris[..., 0]
    dz12 = z[:, 1] - z[:, 2]
    dy21 = y[:, 2] - y[:, 1]
    dz20 = z[:, 2] - z[:, 0]
    dy02 = y[:, 0] - y[:, 2]
    d = dz12 * (y[:, 0] - y[:, 2]) + dy21 * (z[:, 0] - z[:, 2])
    ok = np.isfinite(tris).all((1, 2)) & (np.abs(d) > 1e-12)
    lo_y, hi_y, lo_z, hi_z = y.min(1), y.max(1), z.min(1), z.max(1)
    # The ring crosses the triangle's box only between the box's nearest and farthest points.
    near = np.hypot(np.maximum(0.0, np.maximum(lo_y, -hi_y)), np.maximum(0.0, np.maximum(lo_z, -hi_z)))
    far = np.hypot(np.maximum(np.abs(lo_y), np.abs(hi_y)), np.maximum(np.abs(lo_z), np.abs(hi_z)))
    every = np.arange(angles)
    for k, r in enumerate(radii):
        cand = np.flatnonzero(ok & (near <= r) & (far >= r))
        if not len(cand):
            continue
        py, pz = r * cos, r * sin
        depth = np.full(angles, np.inf)
        step = max(1, _RASTER_CELLS // angles)
        for s0 in range(0, len(cand), step):
            c = cand[s0 : s0 + step]
            qy = py[None, :] - y[c, 2:3]
            qz = pz[None, :] - z[c, 2:3]
            dc = d[c, None]
            l1 = (dz12[c, None] * qy + dy21[c, None] * qz) / dc
            l2 = (dz20[c, None] * qy + dy02[c, None] * qz) / dc
            l3 = 1.0 - l1 - l2
            at = l1 * x[c, 0:1] + l2 * x[c, 1:2] + l3 * x[c, 2:3]
            at = np.where((l1 >= -_EDGE) & (l2 >= -_EDGE) & (l3 >= -_EDGE), at, np.inf)
            j = np.argmin(at, axis=0)  # the first of equals, as a strict test in triangle order
            best = at[j, every]
            nearer = best < depth
            if not nearer.any():
                continue
            depth[nearer] = best[nearer]
            index[k, nearer] = c[j[nearer]]
            weights[k, nearer] = np.stack([l1[j, every], l2[j, every], l3[j, every]], 1)[nearer]
    return index, weights
