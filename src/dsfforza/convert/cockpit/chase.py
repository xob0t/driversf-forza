"""The cockpit carbin's cabin in the clean exterior entry (issue #429).

Forza's LOD 0 of a car is two carbins: `<car>_lod0.carbin` holds the outside without
the cabin, the bonnet, the mirrors and the front glass, and `<car>_cockpit.carbin` holds
exactly those (research/cockpit.md, "Forza's LOD 0 is the lod0 carbin and the cockpit
carbin"). The main carbin's LOD 1 cabin is the far stand-in: about a thousand triangles,
no steering column, its wheel on the dash, its UVs on `nodamage.xds` artwork a livery can
paint over. The chase views see the player's car from 5.8 m, where Forza draws LOD 0.

With `ChaseCabin`, convert_interior also takes the cockpit's cabin sections (not the
outside parts, the glass or the needles: the exterior has its own), plans the interior
atlas for them too, and hands them over with its binding. The exterior entry then draws
them whole, with the interior entry's own materials and atlas, in place of the LOD-1
cabin: the free, thrill and cinematic cameras and Film Director look into the cabin from
anywhere (#572). Its steering wheel is the cockpit's, skinned to the steering record, on
the hinge.

Only where the whole cabin puts the exterior over the build's size checks (port_car's
check_entry for kind 2) does the cabin give way, before the body's LOD does: to what the
chase camera sees through the windows from any side (`chase_eyes`), then from the ring's
rear half, then to the LOD-1 cabin (forza2dsf.conversion.build_exterior_with_cabin).
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field, replace

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.cockpit import chase_lamps
from dsfforza.convert.cockpit.geometry import DISPLAY_FACE, LIGHT_SECTIONS, SKIP_SECTIONS, promote_lod
from dsfforza.convert.cockpit.visibility import cull_sections, visible_triangles

# The main carbin's cabin sections, which the cockpit's replace in the exterior entry.
LOD1_CABIN = ("interior", "seatl", "seatr", "steering_wheel", "cagerace")
# Confirmed-static (Driver.exe 1.04 chase camera, 150-host VO3D audit):
# - 0x005b2c2f calls FUN_0088DF80(0x11) -> (p300, p301, p302) (camera offset from target;
#   p300 always 0, p301 0.96..5.20 m med 1.27 m, p302 4.70..18.50 m med 5.88 m).
# - 0x005af51b calls FUN_0088E230(0x11) -> (p303, p304, p305) (target offset; p304
#   0.00..3.32 m med 0.45 m). Rest camera height above car origin is p301 + p304 (1.25..8.32 m,
#   med 1.71 m; matches clonetest.lua probe 1.65..1.77 m on hosts 134/147/266).
# - Note: 0x005b2c97 subtracts clamp(speed_frac, 0, 1) * p600 (1.0 m on 149/150 hosts) from
#   p302 at speed, and post-conversion settle_wheels shifts body-relative height by ~10..25 mm
#   where both p301 and p304 are present in the final post-handling VO3D.
# Fallback values below are the 150-host vanilla medians when no host VO3D is given.
CHASE_CAMERA_PARAMS = (301, 302, 304)
CHASE_DISTANCE = 5.88
CHASE_HEIGHT = 1.71
# TODO(fit, #507): azimuth sampling count around the chase ring (discretisation) and
# chase tiny_slack (0.005) in _cull_variant.
CHASE_AZIMUTHS = 12


def chase_camera(vo3d_data: bytes | None) -> tuple[float, float]:
    """(distance, height) of DSF's rest Normal chase camera in car-origin space from a
    host's VO3D: distance = p302 behind origin, height = p301 + p304 above origin
    (Driver.exe 0x005b2c2f / 0x005af51b). Falls back to (CHASE_DISTANCE, CHASE_HEIGHT)
    when `vo3d_data` is None or yields non-positive distance/height."""
    if not vo3d_data:
        return CHASE_DISTANCE, CHASE_HEIGHT
    from dsfforza.formats.vo3d import VO3D

    v = VO3D.parse(vo3d_data)
    dist = float(v.get(302))
    height = float(v.get(301)) + float(v.get(304))
    return (
        dist if dist > 0.0 else CHASE_DISTANCE,
        height if height > 0.0 else CHASE_HEIGHT,
    )


def chase_eyes(
    place,
    *,
    rear: bool = False,
    distance: float = CHASE_DISTANCE,
    height: float = CHASE_HEIGHT,
) -> list[tuple]:
    """Eyes (Forza space) on a ring `distance` about the car's origin at `height`;
    `rear`: only those beside and behind the car (DSF z <= 0), where the chase camera
    looks from as it swings with the steering."""
    eyes = []
    for k in range(CHASE_AZIMUTHS):
        a = 2 * math.pi * k / CHASE_AZIMUTHS
        dsf = (distance * math.sin(a), height, distance * math.cos(a))
        if rear and dsf[2] > 1e-9:
            continue
        eyes.append(place.forza(dsf))
    return eyes


@dataclass
class ChaseCabin:
    """In: the conversion's placement, the main carbin's body (the occluder of the
    fallback cullings) at the exterior's LOD, and the host's chase camera distance/height
    (chase_camera). Out (convert_interior): the cabin sections, whole and culled, the
    interior's binding and shared materials, and a report."""

    place: object
    body: list
    lod: int
    chase_distance: float = CHASE_DISTANCE
    chase_height: float = CHASE_HEIGHT
    sections: list = field(default_factory=list)  # the whole cabin
    # For an exterior the whole cabin puts over the size checks: culled to the chase ring,
    # then to its rear half (computed lazily when the whole cabin overflows).
    ring_sections: list = field(default_factory=list)
    rear_sections: list = field(default_factory=list)
    exterior: list | None = field(default=None, repr=False)  # selected main-carbin draws, before cabin culling
    _whole: list | None = field(default=None, repr=False)
    _lazy_resolution: int = field(default=512, repr=False)
    _lazy_cell: float = field(default=0.0, repr=False)
    _ring_done: bool = field(default=False, repr=False)
    _rear_done: bool = field(default=False, repr=False)
    binding: object = None
    shared: dict | None = None
    layout: dict | None = None  # material UID -> (stride, MODL flag), the interior's included
    report: dict = field(default_factory=dict)

    def ensure_culled(self, *, rear: bool = False) -> list:
        """Compute ring_sections (rear=False) or rear_sections (rear=True) on demand.

        When `self.sections` is already populated (including any decimation from
        convert_interior), cull `self.sections` directly so every kept triangle is an
        exact subset of the sections planned in `chase_flats`/`chase_swatches` (issue #802)."""
        from dsfforza.convert.cockpit.visibility import decimate_section

        source = self.sections or self._whole
        if source is None:
            return self.rear_sections if rear else self.ring_sections
        need_decimate = self._lazy_cell > 0 and source is self._whole
        if not rear:
            if not self._ring_done:
                raw = _cull_variant(
                    self,
                    source,
                    rear=False,
                    resolution=self._lazy_resolution,
                )
                self.report["seen_from_the_ring"] = sum(
                    len(u.triangles()) for s in raw for u in s.subsections if u.lod == 0
                )
                self.ring_sections = [decimate_section(s, self._lazy_cell) for s in raw] if need_decimate else raw
                self._ring_done = True
            return self.ring_sections
        if not self._rear_done:
            raw = _cull_variant(
                self,
                source,
                rear=True,
                resolution=self._lazy_resolution,
            )
            self.report["seen_from_its_rear_half"] = sum(
                len(u.triangles()) for s in raw for u in s.subsections if u.lod == 0
            )
            self.rear_sections = [decimate_section(s, self._lazy_cell) for s in raw] if need_decimate else raw
            self._rear_done = True
        return self.rear_sections


def _chase_display_sub(sub):
    """A cabin display subsection stripped from `cf.static` for kind 1's live `digital_plan`,
    restored for the chase cabin as `digital_gauge`. Forza's `cockpit_digital_gauge` shader
    (FH1 0x9f250 / FM4) samples only `digitalGaugeSampler` (never `interior_LOD0`), and
    44/82 stripped `DISPLAY_FACE` subsections point at transparent/filler `interior_LOD0`
    texels (e.g. `(255, 255, 255, 0)` on `HON_CivicR_04`), so restoring them as `digital_gauge`
    closes the hole via `DIGITAL_TECHNIQUES` (`DISPLAY_COLOUR`) without sampling unrelated
    `interior_LOD0` artwork or repacking kind 1's atlas (#460)."""
    if sub.material != DISPLAY_FACE:
        return sub
    sub2 = copy.copy(sub)
    sub2.material = "digital_gauge"
    return sub2


def cabin_sections(static: dict, replaced_displays: dict | None = None) -> list:
    """The cockpit carbin's cabin: its static cabin sections (fm.is_cockpit_cabin) plus
    stock roll cages (`cagerace`, which LOD1_CABIN replaces from the main carbin, #575),
    minus SKIP_SECTIONS, any lamp section, and every glass subsection: the exterior entry
    has the main carbin's outside parts and glass. Sections the converter makes for the
    cockpit view (dsf_*: virtual displays and their panels, moved wheel displays) stay
    out too: they stand in for Forza's displays from the driver's seat, and a panel on
    the ARX-02a's dash stood up through its bodywork from outside.

    `replaced_displays`: `{section_name: [SubSection, ...]}` stripped from `static` by
    `displays.digital_displays` because kind 1 draws `cf.digital_plan` in their place.
    Kind 2 does not draw `digital_plan`, so those original Forza display subsections are
    restored here to keep dashboards solid in chase view (#460)."""
    out = []
    for name, s in static.items():
        if (
            (fm.is_cockpit_exterior(name) and name.lower() != "cagerace")
            or name in SKIP_SECTIONS
            or LIGHT_SECTIONS.search(name)
            or name.lower().startswith("dsf_")
        ):
            continue
        extra_subs = [_chase_display_sub(u) for u in (replaced_displays or {}).get(name, ())]
        subs = [
            u
            for u in (*s.subsections, *extra_subs)
            if u.lod == 0 and fm.classify_cockpit(u.material, name)[0] != fm.GLASS
        ]
        if subs:
            s2 = copy.copy(s)
            s2.subsections = subs
            out.append(s2)
    return out


def _edges(tri):
    a, b, c = tri
    return (a, b), (b, c), (c, a)


def _position_error(pool):
    # Length of one decoded int16 step, as in active_aero._position_quant_bound.
    # Unquantised positions must match exactly.
    return math.hypot(*(getattr(pool, "position_step", None) or ()))


def _open_edges(glass, lod, pos, normal):
    """Directed open edges. Weld UV splits, but never cancel against the
    opposite face of a two-sided pane."""
    edges = {}
    for sub in glass.subsections:
        if sub.lod != lod or fm.classify(sub.material)[0] != fm.GLASS:
            continue
        for tri in sub.triangles():
            for i, j in _edges(tri):
                edges.setdefault((tuple(pos[i]), tuple(pos[j])), []).append((i, j))
    return [
        (i, j)
        for (a, b), pairs in edges.items()
        for i, j in pairs
        if a != b and not any(normal[i] @ normal[q] > 0 and normal[j] @ normal[p] > 0 for p, q in edges.get((b, a), ()))
    ]


def _window_rim(glass, lod):
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays

    pool = glass.lod0_vertices if lod == 0 else glass.lod_vertices
    pos, normal = pool_arrays(pool)[:2]
    rim = _open_edges(glass, lod, pos, normal)
    if not rim:
        return None
    # A curved edge can be subdivided differently. Only bridge two points
    # on this rim when Forza itself joins them in the same glass pool
    # (F430GT and Viper LOD 4 have the edge drawn in LOD 5).
    if lod:
        points = {tuple(pos[i]) for e in rim for i in e}
        for other in {u.lod for u in glass.subsections if u.lod > lod}:
            rim.extend(
                (a, b)
                for a, b in _open_edges(glass, other, pos, normal)
                if tuple(pos[a]) in points and tuple(pos[b]) in points
            )
    ids = np.asarray(rim)
    return pos[ids], normal[ids].sum(axis=1), _position_error(pool)


def _on_segment(short, long, error):
    """Both endpoints lie on the other segment within the two grids' precision.
    Either draw may subdivide the edge. Never bridge a corner of the pane."""
    import numpy as np

    d = long[:, 1] - long[:, 0]
    rel = short - long[:, :1]
    t = (rel * d[:, None]).sum(axis=2) / (d * d).sum(axis=1)[:, None]
    delta = rel - np.clip(t, 0, 1)[:, :, None] * d[:, None]
    return (np.linalg.norm(delta, axis=2) <= error).all(axis=1)


def _joins_window(tris, pos, normal, error, screen):
    import numpy as np

    rim, normals, step = screen
    eps = error + step
    # Narrow both sets to the intersection of their bounds before
    # pairing edges. Most cabin draws never come near the window.
    vertices = pos[tris]
    lo = np.maximum(vertices.min((0, 1)), rim.min((0, 1))) - eps
    hi = np.minimum(vertices.max((0, 1)), rim.max((0, 1))) + eps
    if (hi < lo).any():
        return ()
    candidates = np.flatnonzero(((vertices.max(1) >= lo) & (vertices.min(1) <= hi)).all(1))
    rows = np.flatnonzero(((rim.max(1) >= lo) & (rim.min(1) <= hi)).all(1))
    if not len(candidates) or not len(rows):
        return ()
    edges = tris[candidates][:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    p = pos[edges]
    q = rim[rows]
    a, b = np.nonzero(((p.max(1)[:, None] + eps >= q.min(1)) & (p.min(1)[:, None] - eps <= q.max(1))).all(2))
    direction = ((p[a, 1] - p[a, 0]) * (q[b, 1] - q[b, 0])).sum(1)
    facing = (normal[edges[a]].sum(1) * normals[rows[b]]).sum(1)
    valid = (direction < 0) & (facing > 0)
    a, b = a[valid], b[valid]
    match = _on_segment(p[a], q[b], eps) | _on_segment(q[b], p[a], eps)
    return candidates[a[match] // 3]


def _in_cabin(panel, error, cabin):
    """A shared face identifies the same component in the replacement, even
    if the cockpit mesh subdivides the rest (Commodore side-window ducts)."""
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays

    for section in cabin:
        pool = section.lod0_vertices
        points = pool_arrays(pool)[0]
        eps = error + _position_error(pool)
        lo, hi = panel.min(axis=(0, 1)) - eps, panel.max(axis=(0, 1)) + eps
        inside = ((points >= lo) & (points <= hi)).all(axis=1)
        if not inside.any():
            continue
        for sub in section.subsections:
            tris = sub.tri_array()
            other = points[tris[inside[tris].all(axis=1)]]
            if not len(other):
                continue
            # Minimum X is invariant to corner order even on unquantised
            # meshes, where a one-ULP rounding difference would miss a face.
            x = other[:, :, 0].min(axis=1)
            order = x.argsort()
            cx = panel[:, :, 0].min(axis=1)
            lo_idx = np.searchsorted(x[order], cx - eps)
            hi_idx = np.searchsorted(x[order], cx + eps, side="right")
            for k in np.flatnonzero(lo_idx < hi_idx):
                candidates = other[order[lo_idx[k] : hi_idx[k]]]
                close = np.linalg.norm(candidates[:, :, None] - panel[k], axis=3) <= eps
                if (close.any(axis=1).all(axis=1) & close.any(axis=2).all(axis=1)).any():
                    return True
    return False


def _fine_triangles(section, subs):
    """Forza can move a whole insert at a coarser LOD. Identify the same
    draw by its topology and both UV sets before checking cockpit overlap."""
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays

    uv = pool_arrays(section.lod_vertices)[2:4]
    fine = []
    for sub in subs:
        tri = sub.tri_array()
        matches = []
        for other in section.subsections:
            if other.lod != 1 or other.material != sub.material or other.uv_transform != sub.uv_transform:
                continue
            ref = other.tri_array()
            if ref.shape != tri.shape or not all(np.array_equal(a[tri], a[ref]) for a in uv):
                continue
            if np.array_equal(np.unique(tri, return_inverse=True)[1], np.unique(ref, return_inverse=True)[1]):
                matches.append(ref)
        # Repeated inserts can have identical topology and UVs. Don't
        # transfer the cockpit overlap of an arbitrary copy to this one.
        fine.append(matches[0] if len(matches) == 1 else tri)
    return np.concatenate(fine)


def _panel_triangles(pool, tris, screens, shell, cabin, fine):
    """Continue an exposed window edge into the replaced assembly (#1205).
    Adjacent exterior faces traverse the rim in opposite directions and
    their normals agree (research/cockpit.md, "Window panels in the cabin")."""
    import numpy as np

    from dsfforza.convert.damage.parts import part_components
    from dsfforza.convert.vehicle_cameras import first_hit
    from dsfforza.formats.carbin import pool_arrays

    if not len(tris):
        return set()
    pos, normal = pool_arrays(pool)[:2]
    error = _position_error(pool)
    seeds = {k for screen in screens for k in _joins_window(tris, pos, normal, error, screen)}
    if not seeds:
        return set()
    # Weld shared edges across draws (the McLaren has a separate black back face) and
    # UV seams, without taking disconnected pieces such as the DBR9 floor.
    _, welded = np.unique(pos, axis=0, return_inverse=True)
    groups = part_components([[tuple(sorted(e)) for e in _edges(t)] for t in welded.ravel()[tris].tolist()])
    # An inner frame can meet the same rim (Delta hatch lining, NSX
    # engine partition). Its outside is already closed by the retained shell.
    panels = set()
    for k in seeds:
        direction = normal[tris[k]].mean(axis=0)
        if (
            groups[k] not in panels
            and direction.any()
            and first_hit(shell(), pos[tris[k]].mean(axis=0), direction) is None
        ):
            panels.add(groups[k])
    keep = set()
    reference = fine() if panels and fine else None
    for group in panels:
        ids = np.flatnonzero(np.asarray(groups) == group)
        if _in_cabin(pos[tris[ids]], error, cabin):
            continue
        if (
            reference is not None
            and not np.array_equal(tris[ids], reference[ids])
            and _in_cabin(pos[reference[ids]], error, cabin)
        ):
            continue
        keep.update(ids.tolist())
    return keep


def _badge_triangles(pool, sub, support):
    """Keep artwork supported by the exterior. A second copy on the
    replaced interior would double the cockpit's stickers (FLM09)."""

    from dsfforza.convert.damage.uv import closest_on_triangles
    from dsfforza.formats.carbin import pool_arrays

    outside, inside = support
    if not len(outside[0]):
        return set()

    def nearest(point, surface):
        triangles, steps = surface
        if not len(triangles):
            return math.inf, 0.0
        d2 = closest_on_triangles(point, triangles)[0]
        i = d2.argmin()
        return math.sqrt(d2[i]), steps[i]

    # The Astra has both windings. Compare unsigned distances to the
    # source surfaces, including coincident exterior and lining within
    # their two position grids (HKS side markings).
    keep = set()
    for k, centre in enumerate(pool_arrays(pool)[0][sub.tri_array()].mean(axis=1)):
        outer, de = nearest(centre, outside)
        inner, di = nearest(centre, inside)
        if outer <= inner + de + di:
            keep.add(k)
    return keep


def _selected_sub(sub, selected, partial):
    if len(selected) == len(sub.tri_array()):
        return sub
    if partial is None:
        return _filtered_sub(sub, selected)
    partial[id(sub)] = selected
    return sub


def _outside_subs(section, lod, screens, partial, decals, shell, cabin, support):
    import numpy as np

    lamps = {id(u) for u in chase_lamps.lamp_subsections(section, lod)}
    pool = section.lod0_vertices if lod == 0 else section.lod_vertices
    retained = {}
    candidates = []
    for u in section.subsections:
        if u.lod != lod:
            continue
        if id(u) in lamps:
            retained[id(u)] = u
            continue
        if u.material.lower() == "liverybadge":
            if id(u) in decals and (selected := _badge_triangles(pool, u, support())):
                retained[id(u)] = _selected_sub(u, selected, partial)
            continue
        # The interior technique is the far cabin itself. It shares the
        # window seam too, e.g. the roof lining of the Supra 2.0 GT.
        if screens and u.material.lower() != "interior" and fm.classify(u.material)[0] not in (fm.GLASS, fm.SKIP):
            candidates.append(u)
    if not candidates:
        return list(retained.values())
    arrays = [u.tri_array() for u in candidates]
    tris = np.concatenate(arrays)

    def fine():
        return _fine_triangles(section, candidates)

    keep = _panel_triangles(pool, tris, screens, shell, cabin, fine if lod > 1 and cabin else None)
    if not keep:
        return list(retained.values())
    start = 0
    for u, arr in zip(candidates, arrays, strict=True):
        end = start + len(arr)
        selected = {k - start for k in keep if start <= k < end}
        start = end
        if selected:
            retained[id(u)] = _selected_sub(u, selected, partial)
    return [retained[id(u)] for u in section.subsections if id(u) in retained]


def exterior_sections(body, lod: int, *, partial=None, decals=(), cabin=(), hidden=()) -> list:
    """Replace only cabin geometry. LampPlan, native optics and texturing key on
    id(sub) and triangle index. Record partial draws by original triangle index,
    retaining the original subsections and vertex pools."""
    from functools import cache

    import numpy as np

    from dsfforza.convert.dsf_materials import WINDOW_SECTIONS
    from dsfforza.convert.forza2dsf.vertices import _non_occluder_techniques
    from dsfforza.convert.vehicle_cameras import _prep_tris
    from dsfforza.formats.carbin import pool_arrays

    def surfaces(level, *, inside):
        # Decals sit on top of the panel. In particular the Viper's
        # liveryBadge is 4.65 mm above its windscreen strip.
        # A pane or its opaque frit closes an opening even where it
        # transmits sky light (the Taurus side window).
        overlays = _non_occluder_techniques() - {"black_glass", "black_glass_breakable"}
        # The separate wing assembly (forza2dsf.materials) can shadow the
        # pane but cannot close it. On the Viper the hit is 287 mm above
        # the lower rear frit.
        for s in body:
            if (s.name.lower() in LOD1_CABIN) != inside or s.name in hidden or s.name.lower().startswith("wing"):
                continue
            for u in s.subsections:
                if u.lod != level or fm.classify(u.material)[0] == fm.SKIP:
                    continue
                if fm.technique_source(u.material).lower() not in overlays:
                    pool = s.vertices_for(u)
                    yield pool_arrays(pool)[0][u.tri_array()], _position_error(pool)

    @cache
    def shell():
        parts = [tris for tris, _ in surfaces(lod, inside=False)]
        return _prep_tris(np.concatenate(parts) if parts else [])

    @cache
    def support():
        # Use Forza's finest exterior reference. The C5-R keeps its badge
        # positions while simplifying the glass underneath them at LOD 2.
        def surface(*, inside):
            parts = list(surfaces(1, inside=inside))
            if not parts:
                return (), ()
            return np.concatenate([t for t, _ in parts]), np.concatenate([np.full(len(t), e) for t, e in parts])

        return surface(inside=False), surface(inside=True)

    screens = [
        rim
        for s in body
        if s.name not in hidden and fm.glass_name(s.name) in WINDOW_SECTIONS and (rim := _window_rim(s, lod))
    ]
    out = []
    for section in body:
        if section.name.lower() not in LOD1_CABIN:
            out.append(section)
        elif subs := _outside_subs(section, lod, screens, partial, decals, shell, cabin, support):
            retained = copy.copy(section)
            retained.subsections = subs
            out.append(retained)
    return out


def occlusion_sections(outside, partial):
    """Use the selected body for lazy culling, with no bindings or floating decals."""
    out = []
    for section in outside:
        if section.name.lower() not in LOD1_CABIN:
            out.append(section)
            continue
        subs = []
        for u in section.subsections:
            if u.material.lower() == "liverybadge":
                continue
            if id(u) in partial:
                u = _filtered_sub(u, partial[id(u)])
            subs.append(u)
        if subs:
            out.append(replace(section, subsections=subs))
    return out


def _filtered_sub(sub, keep):
    indices = [v for k, t in enumerate(sub.triangles()) if k in keep for v in t]
    return replace(sub, index_type=4, indices=indices)


def body_triangles(sections, lod, partial):
    """The non-damage builder wants all draws when given an index map."""
    if not partial:
        return None
    import numpy as np

    draws = {}
    for s in sections:
        for sub in s.subsections:
            if sub.lod != lod:
                continue
            tris = sub.tri_array()
            ks = partial.get(id(sub))
            if ks is None:
                draws[id(sub)] = np.arange(len(tris)), tris
            else:
                keys = np.array(sorted(ks), dtype=np.int64)
                draws[id(sub)] = keys, tris[keys]
    return draws


def _chase_occluders(chase: ChaseCabin) -> list:
    occluders = []
    outside = (
        chase.exterior
        if chase.exterior is not None
        else exterior_sections(chase.body, chase.lod, cabin=chase._whole or ())
    )
    for s in outside:
        if s.name.lower().startswith(("wheel", "blur")):
            continue
        p = promote_lod(s, chase.lod) if any(u.lod == chase.lod for u in s.subsections) else None
        if p is not None:
            occluders.append(p)
    return occluders


def _cull_variant(chase: ChaseCabin, cabin: list, *, rear: bool, resolution: int = 512) -> list:
    occluders = _chase_occluders(chase)
    eyes = chase_eyes(chase.place, rear=rear, distance=chase.chase_distance, height=chase.chase_height)
    # TODO(fit, #507): tiny_slack = 0.005 (3 cm at chase distance) is a rasteriser visibility guard.
    kept = visible_triangles(cabin + occluders, eyes, resolution, near_keep=0.0, tiny_slack=0.005)
    culled = cull_sections(cabin, {k: v for k, v in kept.items() if k[0] < len(cabin)})
    return [s for s in culled if s.subsections]


def prepare_chase_cabin(
    chase: ChaseCabin,
    static: dict,
    resolution: int = 512,
    replaced_displays: dict | None = None,
) -> list:
    """Whole cabin sections for the chase exterior, deferring the chase-ring and rear-half
    cullings until the whole cabin actually overflows exterior_check."""
    cabin = cabin_sections(static, replaced_displays)
    cabin = chase_lamps.clear_lamps(chase, cabin, LOD1_CABIN)
    lod1 = sum(
        len(u.triangles())
        for s in chase.body
        if s.name.lower() in LOD1_CABIN
        for u in s.subsections
        if u.lod == chase.lod
    )
    chase._whole = cabin
    chase._lazy_resolution = resolution
    chase._ring_done = False
    chase._rear_done = False
    chase.report = {
        "cockpit_cabin_triangles": sum(len(u.triangles()) for s in cabin for u in s.subsections if u.lod == 0),
        "lod1_cabin_triangles": lod1,
    }
    return cabin


def cull_for_chase(
    chase: ChaseCabin,
    static: dict,
    resolution: int = 512,
    replaced_displays: dict | None = None,
) -> tuple[list, list, list]:
    """(cabin_sections whole, culled to what chase_eyes see through the main body's windows
    from the whole ring, and from its rear half). The cullings are the fallbacks for an
    exterior the whole cabin puts over the size checks. The body at the exterior's LOD
    occludes, its glass doesn't. Small triangles count as seen within 0.5% of the depth a
    pixel shows (3 cm at the chase distance; the head view's 3% would be 17 cm)."""
    cabin = prepare_chase_cabin(chase, static, resolution, replaced_displays=replaced_displays)
    ring = chase.ensure_culled(rear=False)
    rear = chase.ensure_culled(rear=True)
    return cabin, ring, rear


# --- the interior atlas, planned for the head view alone ---------------------------------
#
# The cockpit view keeps its atlas as it was: plan() lays out the regions the head-culled
# cockpit needs, at the scale they get without the chase cabin (on 17 of 555 cars the
# chase cabin's texels would have shrunk it: the Panoz LMP 03's outside parts from 1.0 to
# 0.25, the Agera's cabin from 0.92 to 0.82; roster survey, research/cockpit.md). A chase
# triangle whose texels a planned region holds maps into it; the others draw flat, in the
# converted mean of their own texels (one cell per subsection).


def region_of(t, family: str, uvs):
    """The planned region of `family` whose source rectangle holds every UV of a triangle
    (atlas UVs, clamped as Texturing.triangle_uvs clamps them), else None."""
    w, h = t.src_sizes[family]
    u0, v0 = uvs[0]
    u1, v1 = uvs[1]
    u2, v2 = uvs[2]
    x0 = (1.0 if u0 > 1.0 else (0.0 if u0 < 0.0 else u0)) * w
    x1 = (1.0 if u1 > 1.0 else (0.0 if u1 < 0.0 else u1)) * w
    x2 = (1.0 if u2 > 1.0 else (0.0 if u2 < 0.0 else u2)) * w
    y0 = (1.0 if v0 > 1.0 else (0.0 if v0 < 0.0 else v0)) * h
    y1 = (1.0 if v1 > 1.0 else (0.0 if v1 < 0.0 else v1)) * h
    y2 = (1.0 if v2 > 1.0 else (0.0 if v2 < 0.0 else v2)) * h
    lo_x = x0 if x0 <= x1 and x0 <= x2 else (x1 if x1 <= x2 else x2)
    hi_x = x0 if x0 >= x1 and x0 >= x2 else (x1 if x1 >= x2 else x2)
    lo_y = y0 if y0 <= y1 and y0 <= y2 else (y1 if y1 <= y2 else y2)
    hi_y = y0 if y0 >= y1 and y0 >= y2 else (y1 if y1 >= y2 else y2)
    for r in t.regions.get(family, ()):
        s = r.src
        if s[0] <= lo_x and hi_x <= s[2] and s[1] <= lo_y and hi_y <= s[3]:
            return r
    return None


def _atlas_submaterial(t, section, sub):
    """Texturing's SubMaterial when the subsection samples a planned atlas family
    (not a digital display, mirror, FORCE_FLAT or borrowed flat section), else None."""
    from dsfforza.convert.cockpit.geometry import DIGITAL_TECHNIQUES, FORCE_FLAT

    low = sub.material.lower()
    if (
        low in DIGITAL_TECHNIQUES
        or low.startswith("mirror")
        or FORCE_FLAT.match(sub.material)
        or getattr(section, "flat", False)
    ):
        return None
    m = t.submaterial(section, sub)
    return m if t._uses_atlas(m) else None


def _atlas_textured(t, section, sub):
    """Texturing's SubMaterial when the subsection samples a planned atlas family as a
    picture (not a swatch, tiling, flat, mirror, digital display), else None."""
    m = _atlas_submaterial(t, section, sub)
    return m if m is not None and m.kind == "textured" else None


def _atlas_swatch(t, section, sub):
    """Texturing's SubMaterial when the subsection samples a planned atlas family as a
    swatch (not a picture, tiling, flat, mirror, digital display), else None."""
    m = _atlas_submaterial(t, section, sub)
    return m if m is not None and m.kind == "swatch" else None


def _flat_key(section, sub) -> tuple:
    return (section.name, sub.material, sub.uv_transform)


def _chase_flat_scalar(t, m, s, sub, w: int, h: int, rgba):
    from dsfforza.convert import dsf_materials as dm

    pool = s.vertices_for(sub)
    acc, n = [0, 0, 0, 0], 0
    for tri in sub.triangles():
        uvs = dm.triangle_uv(m, [pool[i].uv0 for i in tri])
        if region_of(t, m.family, uvs) is not None:
            continue
        centre = (sum(u for u, _ in uvs) / 3, sum(v for _, v in uvs) / 3)
        for u, v in [*uvs, centre]:
            x = min(w - 1, max(0, int(min(1.0, max(0.0, u)) * w)))
            y = min(h - 1, max(0, int(min(1.0, max(0.0, v)) * h)))
            o = (y * w + x) * 4
            for c in range(4):
                acc[c] += rgba[o + c]
            n += 1
    if not n:
        return None
    return ("flat", *t._convert_texel(m.family, *(round(a / n) for a in acc)))


def _chase_flat_unmatched_uvs(t, fam: str, u, v, w: int, h: int, reg_cache: dict):
    import numpy as np

    if fam not in reg_cache:
        regions = t.regions.get(fam, ())
        if regions:
            reg_cache[fam] = (
                np.array([r.src[0] for r in regions], dtype=np.float64),
                np.array([r.src[1] for r in regions], dtype=np.float64),
                np.array([r.src[2] for r in regions], dtype=np.float64),
                np.array([r.src[3] for r in regions], dtype=np.float64),
            )
        else:
            reg_cache[fam] = None
    reg = reg_cache[fam]
    if reg is None:
        return u, v
    rx0, ry0, rx1, ry1 = reg
    cu = np.clip(u, 0.0, 1.0) * w
    cv = np.clip(v, 0.0, 1.0) * h
    lo_x, hi_x = cu.min(axis=1), cu.max(axis=1)
    lo_y, hi_y = cv.min(axis=1), cv.max(axis=1)
    hits = (
        (rx0[None, :] <= lo_x[:, None])
        & (hi_x[:, None] <= rx1[None, :])
        & (ry0[None, :] <= lo_y[:, None])
        & (hi_y[:, None] <= ry1[None, :])
    ).any(axis=1)
    if hits.all():
        return None
    unmatched = ~hits
    return u[unmatched], v[unmatched]


def chase_flats(t, sections) -> dict:
    """id(subsection) (and (section.name, sub.material, sub.uv_transform) for lazy culled
    copies) -> its flat cell key ("flat", r, g, b, a): the converted mean of the source texels
    at the corners and centre of each triangle no planned region holds, for every chase
    subsection that has such triangles. `t` is planned for the head view."""
    import numpy as np

    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats import carbin

    out = {}
    img_cache: dict[str, tuple[int, int, np.ndarray, object]] = {}
    reg_cache: dict[str, tuple | None] = {}
    for s in sections:
        for sub in s.subsections:
            m = _atlas_textured(t, s, sub)
            if m is None:
                continue
            fam = m.family
            cached = img_cache.get(fam)
            if cached is None:
                w, h, rgba = t.atlases.get(fam)
                img = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
                cached = (w, h, img, rgba)
                img_cache[fam] = cached
            else:
                w, h, img, rgba = cached
            if isinstance(m, dm.TileWrapped):
                val = _chase_flat_scalar(t, m, s, sub, w, h, rgba)
                if val is not None:
                    out[id(sub)] = val
                    out[_flat_key(s, sub)] = val
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            uv0_arr = carbin.pool_arrays(s.vertices_for(sub))[2]
            raw = uv0_arr[t_arr]
            x_off, x_scale, y_off, y_scale = m.uv_transform
            u = raw[:, :, 0] * x_scale + x_off
            v = raw[:, :, 1] * y_scale + y_off
            unmatched_uv = _chase_flat_unmatched_uvs(t, fam, u, v, w, h, reg_cache)
            if unmatched_uv is None:
                continue
            u_m, v_m = unmatched_uv
            # Match Python's compensated sum()/3 on exact integer texel boundaries.
            cu_mid = ((u_m[:, 0] + u_m[:, 1]) + u_m[:, 2]) / 3.0
            cv_mid = ((v_m[:, 0] + v_m[:, 1]) + v_m[:, 2]) / 3.0
            amb_u = np.flatnonzero(np.abs(cu_mid * w - np.rint(cu_mid * w)) < 1e-11)
            for idx in amb_u.tolist():
                cu_mid[idx] = sum(u_m[idx].tolist()) / 3.0
            amb_v = np.flatnonzero(np.abs(cv_mid * h - np.rint(cv_mid * h)) < 1e-11)
            for idx in amb_v.tolist():
                cv_mid[idx] = sum(v_m[idx].tolist()) / 3.0
            all_u = np.concatenate((u_m.ravel(), cu_mid))
            all_v = np.concatenate((v_m.ravel(), cv_mid))
            xs = np.clip((np.clip(all_u, 0.0, 1.0) * w).astype(np.int64), 0, w - 1)
            ys = np.clip((np.clip(all_v, 0.0, 1.0) * h).astype(np.int64), 0, h - 1)
            acc = img[ys, xs].sum(axis=0, dtype=np.int64)
            n = len(xs)
            val = ("flat", *t._convert_texel(fam, *(round(int(a) / n) for a in acc)))
            out[id(sub)] = val
            out[_flat_key(s, sub)] = val
    return out


def chase_swatches(t, sections) -> dict:
    """id(subsection) (and (section.name, sub.material, sub.uv_transform) for lazy culled
    copies) -> its solid swatch cell key ("swatch", r, g, b, a), or None for alpha-tested
    swatches cut out below alpha 128, matching Texturing._layout's swatch resolution on
    `t`'s atlases. Unplanned chase_whole / decimated / culled SubSection copies have fresh
    Python object ids not in t.planned, so t.material() would otherwise see m.colour=None
    and fall back to fm.TRIM (FLAT_DEFAULT or GLOBAL_LOD_Chrome; issue #758)."""
    out = {}
    for s in sections:
        for sub in s.subsections:
            m = _atlas_swatch(t, s, sub)
            if m is None or not all(math.isfinite(b) for b in m.bounds):
                continue
            raw = m.colour if m.colour is not None else fm.footprint_colour(t.atlases.get(m.family), m.bounds)
            if m.technique in fm.ALPHA_TESTED and raw[3] < 128:
                val = None
            else:
                if m.family in t.filler and raw[3] < 128:
                    raw = tuple(t.filler[m.family][:3]) + (raw[3],)
                val = ("swatch", *t._convert_texel(m.family, *raw))
            out[id(sub)] = val
            out[_flat_key(s, sub)] = val
    return out


class ChaseBinding:
    """add_geometry's binding for the chase cabin: CockpitBinding (the interior's materials
    and atlas), with textured triangles mapped into the head view's regions or onto their
    subsection's flat cell (chase_flats), and swatch subsections mapped onto their sampled
    swatch cell (chase_swatches)."""

    def __init__(self, inner, flats: dict, swatches: dict | None = None):
        self.inner, self.texturing, self.flats = inner, inner.texturing, flats
        self.swatches = swatches or {}
        self.atlas_triangles = self.flat_triangles = 0  # textured triangles drawn, from the atlas / flat
        self._partial_masks: dict[int, object] = {}

    @staticmethod
    def _source(section, sub):
        """Return the unculled (section, sub) from chase.sections when `sub` was produced by
        cull_sections, so material classification (e.g. tiling vs textured) and flat/swatch
        keys stay consistent with the whole cabin planned into the interior atlas (#802)."""
        return getattr(section, "_source_section", section), getattr(sub, "_source_sub", sub)

    def _flat_uv(self, section, sub):
        src_section, src_sub = self._source(section, sub)
        key = self.flats.get(id(sub))
        if key is None:
            key = self.flats.get(id(src_sub))
        if key is None:
            key = self.flats.get(_flat_key(src_section, src_sub))
        return key, (self.texturing.solid_uv(key) if key is not None else None)

    def _swatch_key(self, section, sub):
        src_section, src_sub = self._source(section, sub)
        for sid in (id(sub), id(src_sub)):
            if sid in self.swatches:
                return True, self.swatches[sid]
        fk = _flat_key(src_section, src_sub)
        if fk in self.swatches:
            return True, self.swatches[fk]
        return False, None

    def _is_outside_chrome(self, section, sub, shared) -> bool:
        return bool(shared.get("chrome") and self.inner.outside(section) and fm.classify(sub.material)[0] == fm.CHROME)

    def material(self, section, sub, shared):
        from dsfforza.convert import forza2dsf

        src_section, src_sub = self._source(section, sub)
        if _atlas_textured(self.texturing, src_section, src_sub) is not None:
            return (
                forza2dsf.CHROME
                if self._is_outside_chrome(src_section, src_sub, shared)
                else self.inner.materials.textured
            )
        found, swatch_key = self._swatch_key(section, sub)
        if found:
            if swatch_key is None:
                return shared.get(fm.SKIP)
            return (
                forza2dsf.CHROME
                if self._is_outside_chrome(src_section, src_sub, shared)
                else self.inner.materials.textured
            )
        return self.inner.material(src_section, src_sub, shared)

    def _culled_paint_mask(self, section, sub, src_sub):
        """Boolean paint-artwork mask for a lazily-culled chase copy of a split body route."""
        mask = self._partial_masks.get(id(sub))
        if mask is not None:
            return mask
        plan = getattr(self.inner, "decal_plan", None)
        if plan is None:
            return None
        info = plan.sub_info.get(id(src_sub))
        if info is None:
            return None
        cached = getattr(plan, "alpha_pos_masks", {}).get(info[1])
        if cached is None:
            return None
        from dsfforza.convert import decals

        summed_pos, alpha_pos = cached
        mask = decals.paint_mask(decals.source_uv(section, sub), summed_pos, alpha_pos)
        self._partial_masks[id(sub)] = mask
        return mask

    def sub_tri_materials(self, section, sub, material, lamps, ks=None):
        src_section, src_sub = self._source(section, sub)
        if id(sub) == id(src_sub):
            fn = getattr(self.inner, "sub_tri_materials", None)
            return fn(src_section, src_sub, material, lamps, ks) if fn is not None else None
        split_fn = getattr(self.inner, "_split_route", None)
        if split_fn is None or split_fn(src_sub) is None:
            return None
        paint = self.inner.materials.shared.get("paint") if getattr(self.inner, "materials", None) is not None else None
        if paint is None or paint == material:
            return None
        mask = self._culled_paint_mask(section, sub, src_sub)
        if mask is None:
            return None
        from dsfforza.convert.cockpit.body_art import split_tri_mask

        return split_tri_mask(mask, ks, material, paint)

    def sub_uv_fn(self, section, sub):
        from dsfforza.convert import dsf_materials as dm

        t = self.texturing
        src_section, src_sub = self._source(section, sub)
        m = _atlas_textured(t, src_section, src_sub)
        if m is None:
            found, swatch_key = self._swatch_key(section, sub)
            if found and swatch_key is not None:
                suv = t.solid_uv(swatch_key)
                return lambda _k, raw, _suv=suv, _key=swatch_key: ([_suv] * len(raw), _key)
            if (mask := self._partial_masks.get(id(sub))) is not None:
                info = self.inner.decal_plan.sub_info[id(src_sub)]
                lay = self.inner.decal_plan.layout_for(info)
                xf = sub.uv_transform
                puv = self.inner.paint_uv
                return lambda k, raw, _lay=lay, _xf=xf, _m=mask, _puv=puv: (
                    _lay.map_single(raw, _xf) if _m[k] else ([_puv] * len(raw), None)
                )
            return self.inner.sub_uv_fn(src_section, src_sub)
        family = m.family
        size = t.src_sizes[family]
        w, h = size
        dst_size = t.size
        regions = t.regions.get(family, ())
        reg_info = [
            (r.src[0], r.src[1], r.src[2], r.src[3], r, t._scale_of(r), (family, idx)) for idx, r in enumerate(regions)
        ]
        flat_key, flat_suv = self._flat_uv(section, sub)
        is_tile = isinstance(m, dm.TileWrapped)
        m_uv = m.uv

        def _chase_fn(_k, raw):
            uvs = m.triangle(raw) if is_tile else [m_uv(r0) for r0 in raw]
            u0, v0 = uvs[0]
            u1, v1 = uvs[1]
            u2, v2 = uvs[2]
            c0 = 1.0 if u0 > 1.0 else (0.0 if u0 < 0.0 else u0)
            c1 = 1.0 if u1 > 1.0 else (0.0 if u1 < 0.0 else u1)
            c2 = 1.0 if u2 > 1.0 else (0.0 if u2 < 0.0 else u2)
            d0 = 1.0 if v0 > 1.0 else (0.0 if v0 < 0.0 else v0)
            d1 = 1.0 if v1 > 1.0 else (0.0 if v1 < 0.0 else v1)
            d2 = 1.0 if v2 > 1.0 else (0.0 if v2 < 0.0 else v2)
            x0, x1, x2 = c0 * w, c1 * w, c2 * w
            y0, y1, y2 = d0 * h, d1 * h, d2 * h
            lo_x = x0 if x0 <= x1 and x0 <= x2 else (x1 if x1 <= x2 else x2)
            hi_x = x0 if x0 >= x1 and x0 >= x2 else (x1 if x1 >= x2 else x2)
            lo_y = y0 if y0 <= y1 and y0 <= y2 else (y1 if y1 <= y2 else y2)
            hi_y = y0 if y0 >= y1 and y0 >= y2 else (y1 if y1 >= y2 else y2)
            for rx0, ry0, rx1, ry1, r, sc, tag in reg_info:
                if rx0 <= lo_x and hi_x <= rx1 and ry0 <= lo_y and hi_y <= ry1:
                    self.atlas_triangles += 1
                    rmap = r.map
                    return [
                        rmap(c0, d0, size, sc, dst_size),
                        rmap(c1, d1, size, sc, dst_size),
                        rmap(c2, d2, size, sc, dst_size),
                    ], tag
            self.flat_triangles += 1
            return [flat_suv, flat_suv, flat_suv], flat_key

        return _chase_fn

    def _partial_batch(self, sub, src_sub, k_arr, raw_uv0):
        mask = self._partial_masks.get(id(sub))
        if mask is None:
            return None
        if len(k_arr) and not mask[k_arr[0]]:
            return None, self.inner.paint_uv, None, (None,)
        info = self.inner.decal_plan.sub_info[id(src_sub)]
        return self.inner.decal_plan.layout_for(info).map_batch(raw_uv0, sub.uv_transform)

    def sub_uv_batch(self, section, sub, k_arr, raw_uv0):
        import numpy as np

        from dsfforza.convert import dsf_materials as dm

        t = self.texturing
        src_section, src_sub = self._source(section, sub)
        m = _atlas_textured(t, src_section, src_sub)
        if m is None:
            found, swatch_key = self._swatch_key(section, sub)
            if found and swatch_key is not None:
                return None, t.solid_uv(swatch_key), None, (swatch_key,)
            if (partial := self._partial_batch(sub, src_sub, k_arr, raw_uv0)) is not None:
                return partial
            return self.inner.sub_uv_batch(src_section, src_sub, k_arr, raw_uv0)
        if isinstance(m, dm.TileWrapped):
            return None
        family = m.family
        w, h = t.src_sizes[family]
        dst_w, dst_h = t.size
        regions = t.regions.get(family, ())
        flat_key, flat_suv = self._flat_uv(section, sub)
        n_tris = len(k_arr)
        if not regions:
            self.flat_triangles += n_tris
            return None, flat_suv, None, (flat_key,)
        x_off, x_scale, y_off, y_scale = m.uv_transform
        cu = np.clip(raw_uv0[:, :, 0] * x_scale + x_off, 0.0, 1.0)
        cv = np.clip(raw_uv0[:, :, 1] * y_scale + y_off, 0.0, 1.0)
        xs = cu * w
        ys = cv * h
        lo_x = xs.min(axis=1)
        hi_x = xs.max(axis=1)
        lo_y = ys.min(axis=1)
        hi_y = ys.max(axis=1)
        n_reg = len(regions)
        rx0 = np.array([r.src[0] for r in regions], dtype=np.float64)
        ry0 = np.array([r.src[1] for r in regions], dtype=np.float64)
        rx1 = np.array([r.src[2] for r in regions], dtype=np.float64)
        ry1 = np.array([r.src[3] for r in regions], dtype=np.float64)
        hits = (
            (rx0[None, :] <= lo_x[:, None])
            & (hi_x[:, None] <= rx1[None, :])
            & (ry0[None, :] <= lo_y[:, None])
            & (hi_y[:, None] <= ry1[None, :])
        )
        matched = hits.any(axis=1)
        n_atlas = int(matched.sum())
        self.atlas_triangles += n_atlas
        self.flat_triangles += n_tris - n_atlas
        if n_atlas == 0:
            return None, flat_suv, None, (flat_key,)
        first_reg = hits.argmax(axis=1).astype(np.int32)
        tag_ids = np.where(matched, first_reg, n_reg).astype(np.int32)
        tags = tuple((family, idx) for idx in range(n_reg)) + (flat_key,)
        scales = np.array([t._scale_of(r) for r in regions], dtype=np.float64)
        dst_x = np.array([r.dst[0] for r in regions], dtype=np.float64)
        dst_y = np.array([r.dst[1] for r in regions], dtype=np.float64)
        uv_out = np.empty((n_tris, 3, 2), dtype=np.float64)
        if n_atlas == n_tris:
            if (first_reg == first_reg[0]).all():
                idx0 = int(first_reg[0])
                sc = scales[idx0]
                uv_out[:, :, 0] = (dst_x[idx0] + dm.PAD + (cu * w - rx0[idx0]) * sc) / dst_w
                uv_out[:, :, 1] = (dst_y[idx0] + dm.PAD + (cv * h - ry0[idx0]) * sc) / dst_h
                return None, uv_out, None, (tags[idx0],)
            sc = scales[first_reg][:, None]
            uv_out[:, :, 0] = (dst_x[first_reg][:, None] + dm.PAD + (cu * w - rx0[first_reg][:, None]) * sc) / dst_w
            uv_out[:, :, 1] = (dst_y[first_reg][:, None] + dm.PAD + (cv * h - ry0[first_reg][:, None]) * sc) / dst_h
            return None, uv_out, tag_ids, tags
        m_reg = first_reg[matched]
        sc = scales[m_reg][:, None]
        uv_out[matched, :, 0] = (dst_x[m_reg][:, None] + dm.PAD + (cu[matched] * w - rx0[m_reg][:, None]) * sc) / dst_w
        uv_out[matched, :, 1] = (dst_y[m_reg][:, None] + dm.PAD + (cv[matched] * h - ry0[m_reg][:, None]) * sc) / dst_h
        uv_out[~matched, :, 0] = flat_suv[0]
        uv_out[~matched, :, 1] = flat_suv[1]
        return None, uv_out, tag_ids, tags

    def triangle_uvs(self, section, sub, triangle_index, raw_uvs):
        from dsfforza.convert import dsf_materials as dm

        t = self.texturing
        src_section, src_sub = self._source(section, sub)
        m = _atlas_textured(t, src_section, src_sub)
        if m is None:
            found, swatch_key = self._swatch_key(section, sub)
            if found and swatch_key is not None:
                return [t.solid_uv(swatch_key)] * len(raw_uvs), swatch_key
            if (mask := self._partial_masks.get(id(sub))) is not None:
                if not mask[triangle_index]:
                    return [self.inner.paint_uv] * len(raw_uvs), None
                info = self.inner.decal_plan.sub_info[id(src_sub)]
                return self.inner.decal_plan.layout_for(info).map_single(raw_uvs, sub.uv_transform)
            return self.inner.triangle_uvs(src_section, src_sub, triangle_index, raw_uvs)
        uvs = dm.triangle_uv(m, raw_uvs)
        r = region_of(t, m.family, uvs)
        if r is None:
            self.flat_triangles += 1
            key, suv = self._flat_uv(section, sub)
            return [suv] * len(uvs), key
        self.atlas_triangles += 1
        size, scale = t.src_sizes[m.family], t._scale_of(r)
        mapped = [r.map(min(1.0, max(0.0, u)), min(1.0, max(0.0, v)), size, scale, t.size) for u, v in uvs]
        return mapped, (m.family, t.regions[m.family].index(r))

    @property
    def paint_uv(self):
        return self.inner.paint_uv
