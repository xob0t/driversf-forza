"""Keep the exterior lamp assembly when swapping in a higher-detail cabin (#816).

The body and cockpit carbins can disagree on the shape of the housing. Clear
the path from each emitting triangle both straight out and to the host's
chase eye in the replacement trim. See research/cockpit.md, "Cabin-mounted lamps".
"""

from __future__ import annotations

import copy
from dataclasses import replace

import numpy as np

from dsfforza.convert import lights
from dsfforza.formats import carbin

# Dedicated lenses/covers and backing in the same section as an emitter
# (Camaro SS, Rampage Challenger and FR-S). Plain glass and reflector double
# as cabin materials, e.g. mirrors on the Commodore race cars.
# head_light/2 have no glow term in either game (forza-lenses-re.md §2).
# Inside a cabin these can be dashboard trim, e.g. the 911 GT3 Cup.
_EMITTERS = {
    t.lower(): f
    for t, (f, _) in lights.TECHNIQUE_FUNCTION.items()
    if f != lights.LENS and t not in ("head_light", "head_light2")
}
_OPTICS = {t for t, (f, _) in lights.TECHNIQUE_FUNCTION.items() if f == lights.LENS} | {
    "lights_glass",
    "lights_gls_noemit",
    "textured_reflector",
}


def is_lamp_part(technique: str) -> bool:
    """An exterior lamp technique even when the containing section is cabin."""
    return technique.lower() in _EMITTERS or technique.lower() in _OPTICS


def lamp_subsections(section, lod):
    subs = [u for u in section.subsections if u.lod == lod]
    if not any(u.material.lower() in _EMITTERS for u in subs):
        return []
    return [u for u in subs if is_lamp_part(u.material)]


def _sight_volumes(chase, section, subs):
    """Convex hull of a lamp triangle and the chase eye, swept outwards
    parallel to the car's longitudinal axis (Forza +Z is rearward). The sweep
    keeps the opening clear from lamp height up to the VO3D chase eye."""
    for sub in subs:
        if sub.material.lower() not in _EMITTERS:
            continue
        pos = carbin.pool_arrays(section.vertices_for(sub))[0]
        for tri in pos[sub.tri_array()]:
            distance = chase.chase_distance if tri[:, 2].mean() < 0 else -chase.chase_distance
            eye = chase.place.forza((0, chase.chase_height, distance))
            corners = np.vstack((tri, eye))
            # Each face points towards its opposite vertex, independent of winding.
            a, b, c = (np.roll(corners, i, axis=0) for i in (1, 2, 3))
            normals = np.cross(b - a, c - a)
            sign = np.sign(np.sum(normals * (corners - a), axis=1))
            if not sign.all():
                continue
            normals *= sign[:, None]
            # Keep inward planes facing along the sweep. A silhouette edge
            # (adjacent faces of opposite sign) sweeps out a new side plane.
            axis = np.array([0, 0, -np.sign(distance)])
            keep = normals @ axis >= 0
            points, planes = list(a[keep]), list(normals[keep])
            for i in np.flatnonzero(keep):
                for j in np.flatnonzero(~keep):
                    p, q = np.delete(corners, [i, j], axis=0)
                    n = np.cross(q - p, axis)
                    points.append(p)
                    planes.append(n if n @ (corners[i] - p) >= 0 else -n)
            yield np.array(points), np.array(planes)


def _subtract(poly, planes):
    """Convex polygon minus a sight volume, in barycentric coordinates on
    the original trim triangle. Each outside piece is final. Only the inside
    piece can meet the remaining planes. Leave a miss untessellated."""
    inside = poly
    pieces = []
    for plane in planes:
        outside, rest = [], []
        for i, end in enumerate(inside):
            start = inside[i - 1]
            a, b = start @ plane, end @ plane
            if (a < 0 < b) or (b < 0 < a):
                cut = start + (end - start) * (a / (a - b))
                outside.append(cut)
                rest.append(cut)
            if b <= 0:
                outside.append(end)
            if b >= 0:
                rest.append(end)
        if len(rest) < 3:
            return [poly]
        if len(outside) >= 3 and any(v @ plane < 0 for v in outside):
            pieces.append(outside)
        inside = rest
    return pieces


def _interpolate(vertices, weights):
    """Keep both UV sets and the source vertex AO along each cut edge."""

    def blend(attr):
        return weights @ np.array([getattr(v, attr) for v in vertices])

    normal = blend("normal")
    normal /= np.linalg.norm(normal) or 1
    extra = vertices[0].extra
    if extra:
        extra = bytes([round(weights @ [v.extra[0] for v in vertices])]) + extra[1:]
    return carbin.Vertex(tuple(blend("position")), tuple(blend("uv0")), tuple(blend("uv1")), tuple(normal), extra)


def _cuts(xyz, volumes):
    changes = {}
    for origin, normals in volumes:
        # Signed distances at the three vertices interpolate linearly over the face.
        distances = xyz @ normals.T - (origin * normals).sum(axis=1)
        for k in np.flatnonzero((distances.max(axis=1) >= 0).all(axis=1)):
            polys = changes.get(k, [list(np.eye(3))])
            result = [piece for p in polys for piece in _subtract(p, distances[k].T)]
            if len(result) != len(polys) or any(a is not b for a, b in zip(result, polys, strict=True)):
                changes[k] = result
    return changes


def _lower_shelf(section, volumes, lamp, eye):
    """Keep a shelf continuous where it lies below the chase ray but
    intercepts the axial ray. Lower its obstructing edge to the bottom of
    the emitter, moving coincident vertices together across material seams."""
    pool = section.lod0_vertices
    pos = carbin.pool_arrays(pool)[0]
    bottom = lamp[:, 1].min()
    rear = lamp[:, 2].max()
    if eye[2] <= rear:
        return pool
    slope = (eye[1] - bottom) / (eye[2] - rear)
    below = (pos[:, 2] > rear) & (pos[:, 1] < bottom + (pos[:, 2] - rear) * slope)
    lower = set()
    for sub in section.subsections:
        tris = sub.tri_array()
        xyz = pos[tris[below[tris].all(axis=1)]]
        xyz = xyz[xyz[:, :, 1].max(axis=1) > bottom]
        # Only shelf faces (largest projected area on the XZ plane).
        # Flattening a vertical wall onto that plane would collapse it.
        normal = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0])
        xyz = xyz[np.abs(normal).argmax(axis=1) == 1]
        for k in _cuts(xyz, volumes):
            lower.update(tuple(p) for p in xyz[k] if p[1] > bottom)
    if not lower:
        return pool
    out = list(pool)
    for i in np.flatnonzero(below & (pos[:, 1] > bottom)):
        p = pos[i]
        if tuple(p) in lower:
            out[i] = replace(pool[i], position=(p[0], bottom, p[2]))
    return out


def _cut_subsection(sub, pool, pos, volumes, added, bottom):
    triangles = sub.tri_array()
    xyz = pos[triangles]
    # A shelf exactly on the lower boundary cannot occlude the lamp.
    candidates = np.flatnonzero(xyz[:, :, 1].max(axis=1) > bottom)
    changes = {candidates[k]: p for k, p in _cuts(xyz[candidates], volumes).items()}
    if not changes:
        return sub
    out = copy.copy(sub)
    out.index_type = 4
    out.indices = np.delete(triangles, list(changes), axis=0).ravel().tolist()
    for k, polys in changes.items():
        vertices = [pool[i] for i in triangles[k].tolist()]
        for poly in polys:
            start = len(pool) + len(added)
            added.extend(_interpolate(vertices, w) for w in poly)
            for i in range(1, len(poly) - 1):
                out.indices.extend((start, start + i, start + i + 1))
    return out


def _clear_section(section, volumes, functions, lamp, eye):
    pool = _lower_shelf(section, volumes, lamp, eye)
    pos = carbin.pool_arrays(pool)[0]
    added = []
    subs = []
    for sub in section.subsections:
        # Cockpit tail_light_lod0 on the S4 and Camaro would draw the same
        # lamp again on the interior atlas without a light byte.
        if _EMITTERS.get(sub.material.lower()) in functions:
            continue
        cut = _cut_subsection(sub, pool, pos, volumes, added, lamp[:, 1].min())
        if cut.indices:
            subs.append(cut)
    out = copy.copy(section)
    out.subsections = subs
    out.lod0_vertices = pool + added if added else pool
    return out


def clear_lamps(chase, cabin, cabin_names):
    for s in chase.body:
        if s.name.lower() not in cabin_names:
            continue
        subs = lamp_subsections(s, chase.lod)
        if not subs:
            continue
        volumes = list(_sight_volumes(chase, s, subs))
        functions = {_EMITTERS[u.material.lower()] for u in subs if u.material.lower() in _EMITTERS}
        lamp = np.vstack(
            [
                carbin.pool_arrays(s.vertices_for(u))[0][u.tri_array().ravel()]
                for u in subs
                if u.material.lower() in _EMITTERS
            ]
        )
        if not len(lamp):
            continue
        eye = chase.place.forza((0, chase.chase_height, -chase.chase_distance))
        cabin = [
            _clear_section(c, volumes, functions, lamp, eye) if c.name.lower() == s.name.lower() else c for c in cabin
        ]
    return [s for s in cabin if s.subsections]
