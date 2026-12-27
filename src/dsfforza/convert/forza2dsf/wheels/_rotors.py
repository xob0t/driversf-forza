"""Brake rotor geometry, layout and plain disc fallback."""

from __future__ import annotations

import math
import weakref
from pathlib import Path

import numpy as np

from dsfforza.formats import carbin

from ._materials import _ROTOR_DISC_FM4, _ROTOR_HUB_FM4, ROTOR_DISC, ROTOR_HUB
from ._rotor_texture import (
    _is_rotor_placeholder,
    _pick_rotor_swatch,
    _radial_two_level_split,
    _sample_rotor_texture,
    _textured_roles,
)

# Brake rotors (research/wheels.md, "Brake rotors"). Forza draws the disc and hub behind the
# spokes from separate carbins, <car>_rotor{LF,RF,LR,RR}_LOD0.carbin (LOD 0 only, in the hub's
# frame: spin axis x, the hub face at -x like the wheel's rim face; 567 of the 573 roster cars
# have them); vanilla DSF wheels have none, so through open spokes a port showed the dark inside
# of its barrel. The rotor turns with the wheel, so it goes into the wheel part: the front rotor
# into the front (or only) wheel part, the rear rotor into a rear one. One model serves both
# sides there, so the left rotors stand for the right ones (their mirror images). It keeps
# Forza's own size (the wheel part's fit scales the wheel model, not the rotor) and its place
# against the tyre's centre. It is drawn on the shared tyre material with swatches derived from
# the car's nodamage_LOD0.xds (FH1 0x82da3394, FM4 0x828fc82c) and the `rotor` pixel shader
# (FH1 0xe10c8, FM4 0x41178). Full source geometry is kept unless an entry exceeds DSF's engine
# limits in port_car.check_entry, which retries with plain_rotor before dropping rotors. Only on
# each entry's finest LOD (the exterior, the full entry's mask 4). Calipers, which don't turn,
# are left out.
ROTOR_CARBINS = {"front": "rotorLF_LOD0.carbin", "rear": "rotorLR_LOD0.carbin"}  # port_car.extract_brakes
BRAKE_ROTOR_SECTION = "dsf_brake_rotor"
# Untextured fallback hub-to-outer-radius ratio measured from Forza's Shared.zip/rotor0.xds
# steel quadrant (FH1 0x82da29d0 256x256, FM4 0x828fbe64 512x512; the same Forza asset that
# supplies ROTOR_DISC / ROTOR_HUB and _ROTOR_DISC_FM4 / _ROTOR_HUB_FM4): two-level linear-
# luminance radial split after Xenos PWLGammaToLinear over opaque steel-quadrant texels
# (FH1 41.970 / 63.973 = 0.6561, FM4 83.759 / 127.994 = 0.6544; used only without
# nodamage_LOD0.xds, i.e. --textures none or synthetic rotors, 0 real textured Forza cars).
_ROTOR0_HUB_RATIO_FH1 = 41.970 / 63.973
_ROTOR0_HUB_RATIO_FM4 = 83.759 / 127.994
ROTOR_RING = _ROTOR0_HUB_RATIO_FM4  # FM4 512x512 shared/rotor0.xds steel hub-to-ring ratio
PLAIN_ROTOR_SEGMENTS = 32
# Exact upper triangle count of a 32-segment plain_rotor: 4 disc quads (8) + up to 2 protruding
# hat walls (4) + 2 caps (2).
PLAIN_ROTOR_MAX_TRIANGLES = 14 * PLAIN_ROTOR_SEGMENTS


def _rotor_radial_quantisation(rotor) -> float:
    """Upper bound on one 16-bit carbin radial position quantisation step in the rotor's (y, z)
    plane, derived from each section's decoded vertex pool (`carbin._decode_pool` scale and pool
    extrema: (tmax - tmin) / span * max(|s|) / 32767) with a fallback to the section's int16
    bounding box `(target_max - target_min) / 65535` for synthetic sections."""
    q_max = 0.0
    for s in rotor:
        used_pool = False
        for pool in (s.lod0_vertices, s.lod_vertices):
            step = getattr(pool, "position_step", None)
            if step is not None:
                q_max = max(q_max, math.hypot(step[1], step[2]))
                used_pool = True
        if not used_pool:
            q_max = max(
                q_max,
                math.hypot(
                    (s.target_max[1] - s.target_min[1]) / 65535.0, (s.target_max[2] - s.target_min[2]) / 65535.0
                ),
            )
    return q_max


_ROTOR_TRIS_CACHE: dict[tuple[int, ...], tuple[tuple, tuple[list, list[str], list]]] = {}


def _rotor_triangles_and_uvs(rotor) -> tuple[list, list[str], list]:
    """Drawn triangles ((3 positions, 3 normals)), their Forza techniques, and decompressed UV0s."""
    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    secs = tuple(rotor)
    key = tuple(id(s) for s in secs)
    hit = _ROTOR_TRIS_CACHE.get(key)
    if hit is not None and all(r() is s for r, s in zip(hit[0], secs, strict=True)):
        return hit[1]

    out = []
    materials = []
    uvs = []
    for section in secs:
        for sub in section.subsections:
            if "shadow" in sub.material.lower() or "blur" in sub.material.lower():
                continue
            t_arr = sub_tri_array(sub)
            if not len(t_arr):
                continue
            pos, nrm, uv0, *_ = pool_arrays(section.vertices_for(sub))
            u0, us, v0, vs = sub.uv_transform[:4]
            uv_scaled = np.empty_like(uv0)
            uv_scaled[:, 0] = uv0[:, 0] * us + u0
            uv_scaled[:, 1] = uv0[:, 1] * vs + v0
            materials.extend([sub.material] * len(t_arr))
            pos_l = pos[t_arr].tolist()
            nrm_l = nrm[t_arr].tolist()
            uv_l = uv_scaled[t_arr].tolist()
            for p, n, uv in zip(pos_l, nrm_l, uv_l, strict=True):
                out.append(
                    (
                        [(p[0][0], p[0][1], p[0][2]), (p[1][0], p[1][1], p[1][2]), (p[2][0], p[2][1], p[2][2])],
                        [(n[0][0], n[0][1], n[0][2]), (n[1][0], n[1][1], n[1][2]), (n[2][0], n[2][1], n[2][2])],
                    )
                )
                uvs.append(((uv[0][0], uv[0][1]), (uv[1][0], uv[1][1]), (uv[2][0], uv[2][1])))
    res = (out, materials, uvs)
    if len(_ROTOR_TRIS_CACHE) >= 32:
        _ROTOR_TRIS_CACHE.clear()
    _ROTOR_TRIS_CACHE[key] = (tuple(weakref.ref(s) for s in secs), res)
    return res


def _rotor_triangles(rotor) -> tuple[list, list[str]]:
    """Drawn triangles (3 positions, 3 normals) in the hub frame and their Forza techniques."""
    out, materials, _ = _rotor_triangles_and_uvs(rotor)
    return out, materials


def _radius(p):
    return math.hypot(p[1], p[2])


def _rotor_mat_group(material: str) -> str:
    m = material.lower().rstrip("_")
    if m.endswith("_noocclude"):
        m = m[:-10].rstrip("_")
    return m


def _is_hub_material(material: str) -> bool:
    return _rotor_mat_group(material) in {"hub", "badge"}


def _rotor_joint(triangles, materials) -> float | None:
    """Outer radius of the hub where it joins the disc (research/wheels.md, #524).

    Check the two techniques against the mesh. Separate vertex pools and UV seams can
    duplicate vertices, so match exact decoded positions. All 459 qualifying axles also
    have a closed loop of shared edges in the 721-car survey.
    """
    if set(materials) not in ({"hub", "brake"}, {"hub", "rotor"}):
        return None
    hub, disc = set(), set()
    for (ps, _), material in zip(triangles, materials, strict=True):
        (hub if material == "hub" else disc).update(ps)
    joint = hub & disc
    if not joint or not hub - joint or not disc - joint:
        return None
    # The joint surrounds the spin axis iff its points lie in no closed half-plane
    # through the axis, i.e. no angular gap of half a turn or more.
    angles = sorted(math.atan2(z, y) for _, y, z in joint)
    if any(b - a >= math.pi for a, b in zip(angles, [*angles[1:], angles[0] + math.tau], strict=True)):
        return None
    inner, outer = min(map(_radius, joint)), max(map(_radius, joint))
    if max(map(_radius, hub - joint)) >= inner or max(map(_radius, disc)) <= outer:
        return None
    # The hat projects outboard (-x). A disc may have a centre vertex on its back
    # cap, but nothing inside the joint in front of or alongside the hub.
    if min(hub)[0] >= min(disc)[0]:
        return None
    back = max(hub)[0]
    if any(_radius(p) <= outer and p[0] <= back for p in disc - joint):
        return None
    return outer


def _rotor_hub_boundary(triangles, materials, q_rad: float = 0.0) -> float | None:
    """Outer radius of Forza's `hub` subsection when it forms a full inner hat inside the disc:
    either meeting along a closed seam (_rotor_joint, 459 axles) or a multi-material (`hub` +
    `brake`/`rotor`, including `_noocclude`/trailing-`_` variants and optional inner `badge` on the
    hub) axle whose `hub` surrounds the spin axis strictly inside the disc's outer radius beyond
    one carbin int16 radial quantisation step `q_rad` (422 axles: 411 plain two-material + 11 with
    `badge`/`_noocclude`/`_`; rejects LOT_Elise111S_05 front where `hub` reaches the outer rim
    within 3.54 um <= q_rad = 6.63 um)."""
    joint = _rotor_joint(triangles, materials)
    if joint is not None:
        return joint
    groups = [_rotor_mat_group(m) for m in materials]
    if set(groups) - {"badge"} not in ({"hub", "brake"}, {"hub", "rotor"}):
        return None
    hub = [p for (ps, _), g in zip(triangles, groups, strict=True) if g == "hub" for p in ps]
    badge = [p for (ps, _), g in zip(triangles, groups, strict=True) if g == "badge" for p in ps]
    disc = [p for (ps, _), g in zip(triangles, groups, strict=True) if g not in {"hub", "badge"} for p in ps]
    if not hub or not disc:
        return None
    r_hub = max(map(_radius, hub))
    r_disc = max(map(_radius, disc))
    if r_hub <= 0.0 or r_disc - r_hub <= q_rad:
        return None
    if badge and max(map(_radius, badge)) > r_hub + q_rad:
        return None
    angles = sorted(math.atan2(p[2], p[1]) for p in hub if _radius(p) > q_rad)
    if not angles or any(b - a >= math.pi for a, b in zip(angles, [*angles[1:], angles[0] + math.tau], strict=True)):
        return None
    return r_hub


def _rotor0_roles(
    triangles,
    *,
    ring_ratio: float = ROTOR_RING,
    disc_role: str = ROTOR_DISC,
    hub_role: str = ROTOR_HUB,
) -> list[str]:
    """Untextured fallback split using Forza's Shared.zip/rotor0.xds steel-quadrant hub ratio."""
    outer = max(_radius(p) for ps, _ in triangles for p in ps)
    return [disc_role if _radius(_centroid(ps)) >= ring_ratio * outer else hub_role for ps, _ in triangles]


def plain_rotor(
    triangles,
    roles,
    joint,
    *,
    disc_role: str | None = None,
    hub_role: str | None = None,
    uniform_role: str | None = None,
    hub_mask: list[bool] | None = None,
    ring_ratio: float = ROTOR_RING,
) -> tuple[list, list[str]]:
    """A plain stand-in of the rotor's size: the friction ring (both faces, its rim and its inner
    edge) over the ring triangles' axial extent, and a hat (a cylinder and its face) over the
    rest's, PLAIN_ROTOR_SEGMENTS round. With `uniform_role` (a uniform drum brake with no radial
    hub/disc step), builds a single closed cylinder of the rotor's full radius and thickness.
    Returns triangles and their roles."""
    pts = [p for ps, _ in triangles for p in ps]
    r1 = max(map(_radius, pts))
    d_role = disc_role or ROTOR_DISC
    h_role = hub_role or ROTOR_HUB
    n = PLAIN_ROTOR_SEGMENTS
    ang = [2 * math.pi * k / n for k in range(n + 1)]
    out = []
    generated = []

    def tri(a, b, c, normal):
        u = [b[k] - a[k] for k in range(3)]
        v = [c[k] - a[k] for k in range(3)]
        if (
            math.dist(
                (0.0, 0.0, 0.0), (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            )
            > 1e-12
        ):
            out.append(([a, b, c], [normal] * 3))  # no flat ones (a ring of no thickness has no rim)

    def quad(a, b, c, d, normal):
        tri(a, b, c, normal)
        tri(a, c, d, normal)

    def at(x, r, t):
        return (x, r * math.cos(t), r * math.sin(t))

    if uniform_role is not None:
        x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
        for k in range(n):
            t0, t1 = ang[k], ang[k + 1]
            tm = (t0 + t1) / 2
            radial = (0.0, math.cos(tm), math.sin(tm))
            for x, nx in ((x0, -1.0), (x1, 1.0)):
                tri(at(x, 0.0, t0), at(x, r1, t0), at(x, r1, t1), (nx, 0.0, 0.0))
            quad(at(x0, r1, t0), at(x1, r1, t0), at(x1, r1, t1), at(x0, r1, t1), radial)
        return out, [uniform_role] * len(out)

    if hub_mask is not None:
        ring = [p for (ps, _), is_h in zip(triangles, hub_mask, strict=True) if not is_h for p in ps]
        hat = [p for (ps, _), is_h in zip(triangles, hub_mask, strict=True) if is_h for p in ps] or ring
    else:
        ring = [p for (ps, _), role in zip(triangles, roles, strict=True) if role == d_role for p in ps]
        hat = [p for (ps, _), role in zip(triangles, roles, strict=True) if role == h_role for p in ps] or ring
    r0 = joint if joint is not None else ring_ratio * r1
    rx = (
        (min(p[0] for p in ring), max(p[0] for p in ring)) if ring else (min(p[0] for p in pts), max(p[0] for p in pts))
    )
    hx = (min(p[0] for p in hat), max(p[0] for p in hat))
    # Hat and disc always meet cleanly at r0 (no floating gap between hat and friction ring).
    # Protruding sides emit cylinder walls strictly outside [rx[0], rx[1]] (both outboard and
    # inboard when a hat protrudes past both disc faces, e.g. AST_Rapide_10, BMW_M5_12); recessed
    # or flush hats (hx[0] >= rx[0] and hx[1] <= rx[1], e.g. SAL_S5SRaptor_10) sit inside the
    # disc's own inner bore wall with no overlapping cylindrical wall and close the bore with
    # cap(s) only.
    rh = r0
    protrudes_out = hx[0] < rx[0]
    protrudes_in = hx[1] > rx[1]
    for k in range(n):
        t0, t1 = ang[k], ang[k + 1]
        tm = (t0 + t1) / 2
        radial = (0.0, math.cos(tm), math.sin(tm))
        for x, nx in ((rx[0], -1.0), (rx[1], 1.0)):  # the ring's two faces
            quad(at(x, r0, t0), at(x, r1, t0), at(x, r1, t1), at(x, r0, t1), (nx, 0.0, 0.0))
        quad(at(rx[0], r1, t0), at(rx[1], r1, t0), at(rx[1], r1, t1), at(rx[0], r1, t1), radial)  # rim
        inward = (0.0, -radial[1], -radial[2])
        quad(at(rx[0], r0, t0), at(rx[1], r0, t0), at(rx[1], r0, t1), at(rx[0], r0, t1), inward)
        generated.extend([d_role] * (len(out) - len(generated)))
        if protrudes_out:
            quad(at(rx[0], rh, t0), at(hx[0], rh, t0), at(hx[0], rh, t1), at(rx[0], rh, t1), radial)
        if protrudes_in:
            quad(at(rx[1], rh, t0), at(hx[1], rh, t0), at(hx[1], rh, t1), at(rx[1], rh, t1), radial)
        out_nx = 1.0 if hx[0] == hx[1] == rx[1] and rx[1] > rx[0] else -1.0
        tri(at(hx[0], 0.0, t0), at(hx[0], rh, t0), at(hx[0], rh, t1), (out_nx, 0.0, 0.0))
        if hx[1] > hx[0]:
            tri(at(hx[1], 0.0, t0), at(hx[1], rh, t0), at(hx[1], rh, t1), (1.0, 0.0, 0.0))
        generated.extend([h_role] * (len(out) - len(generated)))
    return (
        out,
        generated
        if (joint is not None or disc_role is not None)
        else _rotor0_roles(out, ring_ratio=ring_ratio, disc_role=d_role, hub_role=h_role),
    )


def _winding(triangles) -> bool:
    """Whether most of `triangles` wind counter-clockwise about their vertex normals."""
    votes = 0
    for ps, ns in triangles:
        a, b, c = ps
        u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
        cross = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        n = [sum(n[k] for n in ns) for k in range(3)]
        votes += 1 if sum(cross[k] * n[k] for k in range(3)) > 0 else -1
    return votes >= 0


def _centroid(ps):
    return tuple(sum(p[k] for p in ps) / 3 for k in range(3))


def _plain_rotor_from_texture(triangles, materials, joint, tex, q_rad: float) -> tuple[list, list[str]]:
    """Build plain_rotor with boundary and swatches derived from Forza's `hub`/`disc` geometry or
    nodamage_LOD0.xds radial brightness step over disc-plane projected area (uniform drum for
    `drum` or single-swatch rotors)."""
    tri_lf, tri_r, tri_area, tri_area_yz, g_rotor = tex

    def part_swatch(idxs: list[int]) -> str:
        w = tri_area[idxs]
        lf = float(np.average(tri_lf[idxs], weights=w)) if w.sum() > 0.0 else float(tri_lf[idxs].mean())
        return _pick_rotor_swatch(lf, g_rotor)

    if joint is not None:
        hub_mask = [_is_hub_material(m) for m in materials]
        hub_i = [k for k, h in enumerate(hub_mask) if h]
        disc_i = [k for k, h in enumerate(hub_mask) if not h]
        h_role = part_swatch(hub_i)
        d_role = part_swatch(disc_i)
        roles = [h_role if h else d_role for h in hub_mask]
        return plain_rotor(triangles, roles, joint, disc_role=d_role, hub_role=h_role, hub_mask=hub_mask)
    all_i = list(range(len(triangles)))
    if {m.lower() for m in materials} == {"drum"}:
        u_role = part_swatch(all_i)
        return plain_rotor(triangles, [u_role] * len(triangles), None, uniform_role=u_role)
    radial_w = tri_area_yz if float(tri_area_yz.sum()) > 0.0 else tri_area
    split = _radial_two_level_split(all_i, tri_r, tri_lf, radial_w, q_rad)
    if split is not None:
        inner_i, outer_i, r_cut = split
        h_role = part_swatch(inner_i)
        d_role = part_swatch(outer_i)
        if h_role != d_role:
            inner_set = set(inner_i)
            roles = [d_role] * len(triangles)
            for k in inner_i:
                roles[k] = h_role
            return plain_rotor(
                triangles,
                roles,
                r_cut,
                disc_role=d_role,
                hub_role=h_role,
                hub_mask=[k in inner_set for k in range(len(triangles))],
            )
    u_role = part_swatch(all_i)
    return plain_rotor(triangles, [u_role] * len(triangles), None, uniform_role=u_role)


def _untextured_rotor(triangles, materials, joint, version: int, *, plain: bool) -> tuple[list, list[str]]:
    """Untextured fallback (--textures none or synthetic rotors without nodamage_LOD0.xds):
    swatches and single-material hub-to-ring split from Forza's Shared.zip/rotor0.xds steel
    quadrant, uniform hub swatch for `drum` brakes, and exact `_rotor_hub_boundary` when known."""
    fb_disc, fb_hub = (_ROTOR_DISC_FM4, _ROTOR_HUB_FM4) if version == 2 else (ROTOR_DISC, ROTOR_HUB)
    ratio = _ROTOR0_HUB_RATIO_FM4 if version == 2 else _ROTOR0_HUB_RATIO_FH1
    if {m.lower() for m in materials} == {"drum"}:
        roles = [fb_hub] * len(triangles)
        return plain_rotor(triangles, roles, None, uniform_role=fb_hub) if plain else (triangles, roles)
    if joint is not None:
        hub_mask = [_is_hub_material(m) for m in materials]
        roles = [fb_hub if h else fb_disc for h in hub_mask]
        return (
            plain_rotor(triangles, roles, joint, disc_role=fb_disc, hub_role=fb_hub, hub_mask=hub_mask)
            if plain
            else (triangles, roles)
        )
    roles = _rotor0_roles(triangles, ring_ratio=ratio, disc_role=fb_disc, hub_role=fb_hub)
    if plain:
        return plain_rotor(triangles, roles, None, disc_role=fb_disc, hub_role=fb_hub, ring_ratio=ratio)
    return triangles, roles


_ROTOR_LAYOUT_CACHE: dict[tuple, tuple[tuple, tuple | None]] = {}


def _rotor_layout(rotor, car_dir: Path | None, *, plain: bool):
    from dsfforza.convert import forza_materials as fm

    secs = tuple(rotor)
    cacheable = car_dir is None or getattr(fm._decoded, "__module__", None) == fm.__name__
    key = (
        tuple(id(s) for s in secs),
        tuple(s.version for s in secs),
        str(car_dir) if car_dir is not None else None,
        bool(plain),
    )
    if cacheable:
        hit = _ROTOR_LAYOUT_CACHE.get(key)
        if hit is not None and all(r() is s for r, s in zip(hit[0], secs, strict=True)):
            return hit[1]
    triangles, materials, uvs = _rotor_triangles_and_uvs(rotor)
    if not triangles or _is_rotor_placeholder(triangles, uvs):
        layout = None
    else:
        q_rad = _rotor_radial_quantisation(rotor)
        joint = _rotor_hub_boundary(triangles, materials, q_rad)
        version = rotor[0].version
        tex = _sample_rotor_texture(triangles, uvs, car_dir, version)
        if plain:  # wound like the carbin's own triangles
            front = _winding(triangles)
            if tex is not None:
                triangles, roles = _plain_rotor_from_texture(triangles, materials, joint, tex, q_rad)
            else:
                triangles, roles = _untextured_rotor(triangles, materials, joint, version, plain=True)
            triangles = [(ps if _winding([(ps, ns)]) == front else [ps[0], ps[2], ps[1]], ns) for ps, ns in triangles]
        elif tex is not None:
            roles = _textured_roles(triangles, materials, uvs, tex, q_rad)
        else:
            triangles, roles = _untextured_rotor(triangles, materials, joint, version, plain=False)
        raw_verts: list[tuple[float, float, float, float, float, float]] = []
        remap: dict = {}
        indices: dict[str, list[int]] = {}
        for (ps, ns), role in zip(triangles, roles, strict=True):
            out = indices.setdefault(role, [])
            for (x, y, z), (nx, ny, nz) in zip(ps, ns):
                vkey = (x, y, z, nx, ny, nz)
                idx = remap.get(vkey)
                if idx is None:
                    idx = len(raw_verts)
                    remap[vkey] = idx
                    raw_verts.append(vkey)
                out.append(idx)
        layout = (raw_verts, sorted(indices.items()), version)
    if cacheable:
        if len(_ROTOR_LAYOUT_CACHE) >= 32:
            _ROTOR_LAYOUT_CACHE.clear()
        _ROTOR_LAYOUT_CACHE[key] = (tuple(weakref.ref(s) for s in secs), layout)
    return layout


def brake_rotor_section(
    rotor,
    lod: int,
    fit=(1.0, 1.0),
    *,
    car_dir: Path | None = None,
    plain: bool = False,
) -> carbin.Section | None:
    """The rotor carbin's sections as one wheel section at Forza `lod`, its vertices placed so
    that wheel_point(p, fit) lands them at Forza's own size: the wheel part's fit scales the
    wheel model, not the rotor. With `car_dir`, swatches and radial splits derive from the car's
    nodamage_LOD0.xds and Forza's `rotor` shader; without it, fallback swatches and hub ratio
    come from Xenos-decoded shared/rotor0.xds (FH1 R 128/21 at 0.6561, FM4 R 161/28 at 0.6544).
    Turn 10's 8-triangle unit-square traffic placeholder pyramids return None. Full source
    geometry is kept unless `plain=True` (engine-limit fallback in port_car.build_car). The
    section's `plain` says which. None without triangles."""
    layout = _rotor_layout(rotor, car_dir, plain=plain)
    if layout is None:
        return None
    raw_verts, sorted_indices, version = layout
    ax, rad = fit[0], fit[1]
    cx, cy, cz = fit[2:5] if len(fit) >= 5 else (0.0, 0.0, 0.0)
    z_uv = (0.0, 0.0)
    Vertex = carbin.Vertex
    verts = [
        Vertex((cx + (x - cx) / ax, cy + y / rad, cz + z / rad), z_uv, z_uv, (nx * ax, ny * rad, nz * rad))
        for x, y, z, nx, ny, nz in raw_verts
    ]
    identity = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
    subs = [carbin.SubSection(role, lod, 4, identity, list(idx)) for role, idx in sorted_indices]
    lo = tuple(min(v.position[k] for v in verts) for k in range(3))
    hi = tuple(max(v.position[k] for v in verts) for k in range(3))
    section = carbin.Section(BRAKE_ROTOR_SECTION, (0.0, 0.0, 0.0), lo, hi, verts, verts, subs, version)
    section.plain = plain
    return section
