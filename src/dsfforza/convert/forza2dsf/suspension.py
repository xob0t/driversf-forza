"""Transverse links for Xbox cars with an empty DSF suspension (research/wheels.md, #1324)."""

from __future__ import annotations

import numpy as np

from dsfforza.convert.forza2dsf import hubs, vertices
from dsfforza.convert.forza2dsf.materials import POSITION_SCALE, TRIM, TRIM_LOD1, TRIM_UV
from dsfforza.formats import upvh

# Stock 126, exterior role 190. Both transverse links have an open trapezoidal
# section, 209 position units across below, 339 above, 233 high. Centre that
# section on the actual axle. The two X endpoints come from the packed car.
_PROFILE = np.array([(-233, -209), (-233, 209), (233, 339), (233, -339)]) / (2 * POSITION_SCALE)


# The moving housing on the same part measures 391 x 405 units across.
# Its depth here is the recess of the wheel face inside the inboard rim.
_HOUSING = np.sign(_PROFILE) * (391, 405) / (2 * POSITION_SCALE)


def _triangles(builder, draws):
    """Read emitted, indexed faces so both LOD selection and rotor retries are respected."""
    batches = []
    for sub in draws:
        if not sub.index_count:
            continue
        buf, stride = builder.buffers[sub.stride], sub.stride
        idx = np.asarray(builder.indices[sub.first_index : sub.first_index + sub.index_count], dtype=np.intp).reshape(
            -1, 3
        )
        xyz = np.ndarray((len(buf) // stride, 3), "<i2", buf, 0, (stride, 2))
        batches.append(xyz[idx + sub.base_vertex])
    return np.concatenate(batches) / POSITION_SCALE if batches else np.empty((0, 3, 3))


def _crossings(tris, y, z):
    """X intersections of a line with triangles, via barycentrics in the YZ projection."""
    a, b, c = tris.transpose(1, 0, 2)
    u, v = b - a, c - a
    det = u[:, 1] * v[:, 2] - u[:, 2] * v[:, 1]
    dy, dz = y - a[:, 1], z - a[:, 2]
    with np.errstate(divide="ignore", invalid="ignore"):
        s = (dy * v[:, 2] - dz * v[:, 1]) / det
        t = (dz * u[:, 1] - dy * u[:, 2]) / det
        hit = (det != 0) & (s >= 0) & (t >= 0) & (s + t <= 1)
    return a[hit, 0] + s[hit] * u[hit, 0] + t[hit] * v[hit, 0]


def spans(body, wheel, hub):
    """Car-space X from the wheel well to the hub, independently for each side.

    The shared wheel is local, with +X outboard. Its opposite instance turns
    180 degrees about Y. A centre line is invariant under the wheel spin.
    """
    x, y, z = hub
    rim = _crossings(wheel, 0, 0)
    if not len(rim):
        return []
    contact = x + rim.min()
    # End inside the hub at the steering pivot when the wheel encloses it.
    # Otherwise stop at the face. Never extend through the outside of a wheel.
    outer = x if rim.min() <= 0 <= rim.max() else contact
    lip = x + wheel[:, :, 0].min()
    hits = _crossings(body, y, z)
    links = []
    for sign in (1, -1):
        side = sign * hits
        mounts = side[(side >= 0) & (side <= x)]
        if not len(mounts):
            continue
        inner = mounts.max()
        if round(inner * POSITION_SCALE) >= round(contact * POSITION_SCALE):
            continue
        links.append((sign * float(inner), sign * float(lip), sign * float(outer)))
    return links


def _mesh(links, hub):
    """A transverse arm and, where the wheel has a recess, a moving hub housing."""
    points, faces, moving, normals = [], [], [], []
    for inner, lip, outer in links:
        rings = [(inner, _PROFILE)]
        if abs(round(inner * POSITION_SCALE)) < abs(round(lip * POSITION_SCALE)) < abs(round(outer * POSITION_SCALE)):
            rings.extend(((lip, _PROFILE), (lip, _HOUSING)))
        rings.append((outer, rings[-1][1]))
        for index, (x, profile) in enumerate(rings):
            base = len(points)
            points.extend((x, hub[1] + y, hub[2] + z) for y, z in profile)
            moving.extend([index != 0] * 4)
            # Average the adjacent face directions around each ring.
            tangent = np.roll(profile, -1, axis=0) - np.roll(profile, 1, axis=0)
            normals.extend((0, -dz, dy) for dy, dz in tangent)
            if not index:
                continue
            for i in range(4):
                j = (i + 1) % 4
                for face in ((i - 4, i, j - 4), (j - 4, i, j)):
                    faces.append([base + k for k in (face if outer > 0 else face[::-1])])
    normals = np.array(normals)
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    return np.array(points), np.array(faces), np.array(moving), normals


def _encode(mesh, pair, body):
    from dsfforza.convert.damage.mesh_fields import SUSPENSION_TRAVEL_DY
    from dsfforza.convert.damage.normals import _write_normal_deltas

    points, faces, moving, normals = mesh
    n = len(points)
    sky = vertices.body_sky(points, normals, body)
    uv = np.tile(TRIM_UV, (n, 1))
    raw = bytearray(vertices.encode_vertices_batch(28, points, uv, None, normals, bytes((*pair, 0, 1)) * n, sky))
    target = points.copy()
    target[moving, 1] += SUSPENSION_TRAVEL_DY
    np.ndarray((n, 3), "<f2", raw, 20, (28, 2))[:] = target
    _write_normal_deltas(raw, 28, 16, 0, faces.ravel(), list(range(n)), points, target)
    return raw


def add_parts(builder, lods, mask, hierarchy, template, centres, *, exterior):
    """Share each draw between the merged car and the panel, as in vanilla."""
    h = upvh.parse(hierarchy)
    ids = upvh.modl_part_uids(template)
    links = h.lod_links()

    def part(record):
        uid = links[record.lod_link][1] if exterior else record.uid
        return ids.index(uid)

    records = {r.role: r for r in h.records if r.type in (1, 2)}
    body = _triangles(builder, lods[0][mask])
    report = {}
    for role, wheel_role, hub in ((188, 27, centres[0]), (190, 29, centres[1])):
        panel, wheel = records[role], records[wheel_role]
        owner = part(panel)
        if lods.get(owner, {}).get(mask):
            continue
        drawn = _triangles(builder, lods[part(wheel)][mask])
        sections = spans(body, drawn, hub)
        if not sections:
            continue
        pair = max(0, panel.slot), panel.model
        mesh = _mesh(sections, hub)
        raw = _encode(mesh, pair, body)
        draw = builder.add_flat(TRIM_LOD1 if exterior else TRIM, raw, mesh[1].ravel().tolist())
        lods[0][mask].append(draw)
        lods.setdefault(owner, {})[mask] = [draw]
        report[str(role)] = {"pair": pair, "wheel": wheel.wheel, "y": hub[1], "spans": sections}
    return report


def settle(stream, full, exterior, reports):
    """Lower only the moving ends by the final VO3D rest offset, like the wheel hubs."""
    from dsfforza.convert.damage.mesh_fields import SUSPENSION_TRAVEL_DY

    node = upvh.child(upvh.child(full, "NONR"), "UPVH")
    wheels = upvh.parse(upvh.leaf_bytes(stream, node)).vec4s("wheels")
    for vehc, kind in ((full, "full"), (exterior, "exterior")):
        if vehc is None or not reports.get(kind):
            continue
        for target, data, panel, stride in hubs._buffers(stream, vehc):
            if stride != 28:
                continue
            y = np.ndarray(len(panel), "<i2", data, 2, (stride,))
            morph = np.ndarray(len(panel), "<f2", data, 22, (stride,))
            for item in reports[kind].values():
                delta = wheels[item["wheel"]][1] - item["y"]
                # Classify the two authored targets (zero and one unit of travel)
                # after the half-float and int16 encodings have rounded separately.
                moving = morph - y / POSITION_SCALE > SUSPENSION_TRAVEL_DY / 2
                sel = (panel == item["pair"]).all(axis=1) & moving
                y[sel] += round(delta * POSITION_SCALE)
                morph[sel] = y[sel] / POSITION_SCALE + SUSPENSION_TRAVEL_DY
            target.payload = bytes(data)
