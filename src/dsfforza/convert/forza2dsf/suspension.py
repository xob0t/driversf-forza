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


def _profile_contact(wheel, centre):
    """First wheel face touched by a wall of the open shaft.

    A narrow cone can protrude through the opening without touching a
    single wall (Bora, research/wheels.md). In the YZ projection, clip
    each profile edge against the wheel triangles. X varies linearly on
    the clipped interval, so its minimum is at one of the endpoints.
    """
    yz = wheel[:, :, 1:]
    near = (yz.min(axis=1) <= _PROFILE.max(axis=0)) & (yz.max(axis=1) >= _PROFILE.min(axis=0))
    a, b, c = wheel[near.all(axis=1)].transpose(1, 0, 2)
    u, v = b - a, c - a
    det = u[:, 1] * v[:, 2] - u[:, 2] * v[:, 1]
    valid = det != 0
    a, u, v, det = a[valid], u[valid], v[valid], det[valid]
    dy, dz = (_PROFILE[:, None, :] - a[:, 1:]).transpose(2, 0, 1)
    s = (dy * v[:, 2] - dz * v[:, 1]) / det
    t = (dz * u[:, 1] - dy * u[:, 2]) / det
    x = a[:, 0] + s * u[:, 0] + t * v[:, 0]
    # Parameter q along an edge must satisfy weight + q * delta >= 0
    # for each of the three barycentric weights, and 0 <= q <= 1.
    weight = np.stack((s, t, 1 - s - t))
    delta = np.roll(weight, -1, axis=1) - weight
    with np.errstate(divide="ignore", invalid="ignore"):
        cut = -weight / delta
    lo = np.where(delta > 0, cut, 0).max(axis=0).clip(min=0)
    hi = np.where(delta < 0, cut, 1).min(axis=0).clip(max=1)
    hit = (lo <= hi) & ~((delta == 0) & (weight < 0)).any(axis=0)
    dx = np.roll(x, -1, axis=0) - x
    first = (x + dx * np.where(dx < 0, hi, lo))[hit]
    # On a domed wheel disc the centre projects beyond the face. Stop at
    # the first wall contact in either direction (research/wheels.md).
    return first.min() if len(first) else centre


def _section_mount(body, hub, sign, inboard):
    """Closest mount to the hub on the body's transverse section at the axle.

    Simplified floors can end above the axle. A hollow axle can also surround
    the centre line. Keep the mount on this side, inboard of the wheel's
    inner lip, so the arch over the tyre cannot serve as a suspension mount.
    """
    x, y, z = hub
    # Each straddling triangle has two crossing edges. Include edges lying
    # exactly in the plane separately, including fully coplanar faces.
    a = body.reshape(-1, 3)
    b = np.roll(body, -1, axis=1).reshape(-1, 3)
    flat = (a[:, 2] == z) & (b[:, 2] == z)
    on_plane = np.stack((a[flat, :2], b[flat, :2]), axis=1)
    cross = (a[:, 2] < z) != (b[:, 2] < z)
    a, b = a[cross], b[cross]
    t = (z - a[:, 2]) / (b[:, 2] - a[:, 2])
    cuts = a[:, :2] + t[:, None] * (b[:, :2] - a[:, :2])
    segments = np.concatenate((cuts.reshape(-1, 2, 2), on_plane))
    segments[:, :, 0] *= sign

    # Clip each segment to the space between the centre and the wheel.
    xs = segments[:, :, 0]
    segments = segments[(xs.max(axis=1) >= 0) & (xs.min(axis=1) <= inboard)]
    if not len(segments) or inboard < 0:
        return None
    start, end = segments.transpose(1, 0, 2)
    dx = end[:, 0] - start[:, 0]
    slope = np.divide(end[:, 1] - start[:, 1], dx, out=np.zeros_like(dx), where=dx != 0)
    for point in (start, end):
        clipped = np.clip(point[:, 0], 0, inboard)
        point[:, 1] += (clipped - point[:, 0]) * slope
        point[:, 0] = clipped

    delta = end - start
    length2 = (delta * delta).sum(axis=1)
    dot = (([x, y] - start) * delta).sum(axis=1)
    t = np.divide(dot, length2, out=np.zeros_like(dot), where=length2 != 0)
    points = start + np.clip(t, 0, 1)[:, None] * delta
    return points[((points - [x, y]) ** 2).sum(axis=1).argmin()]


def spans(body, wheel, hub):
    """Signed inner and outer X and fixed mount Y, independently for each side.

    The shared wheel is local, with +X outboard. Its opposite instance turns
    180 degrees about Y. A centre line is invariant under the wheel spin.
    """
    x, y, z = hub
    rim = _crossings(wheel, 0, 0)
    if not len(rim):
        return []
    contact = x + rim.min()
    outer = x + _profile_contact(wheel, rim.min())
    hits = _crossings(body, y, z)
    links = []
    for sign in (1, -1):
        side = sign * hits
        mounts = side[(side >= 0) & (side <= x)]
        if len(mounts):
            inner, mount_y = mounts.max(), y
        else:
            mount = _section_mount(body, hub, sign, x + wheel[:, :, 0].min())
            if mount is None:
                continue
            inner, mount_y = mount
        # A protruding tip or a domed face can already reach the body.
        if round(inner * POSITION_SCALE) >= round(min(contact, outer) * POSITION_SCALE):
            continue
        links.append((sign * float(inner), sign * float(outer), float(mount_y)))
    return links


def _mesh(links, hub):
    """Open trapezoidal links, winding reversed on the right side."""
    points, faces = [], []
    for inner, outer, mount_y in links:
        base = len(points)
        for x, centre_y in ((inner, mount_y), (outer, hub[1])):
            points.extend((x, centre_y + y, hub[2] + z) for y, z in _PROFILE)
        for i in range(4):
            j = (i + 1) % 4
            for face in ((i, i + 4, j), (j, i + 4, j + 4)):
                faces.append([base + k for k in (face if outer > 0 else face[::-1])])
    # Smooth around the profile, as on 126. The tangent joins the neighbours
    # of each corner. Its cross product with the shaft gives the normal,
    # including on sloping links. Orient the shaft towards +X on both sides.
    tangent = np.roll(_PROFILE, -1, axis=0) - np.roll(_PROFILE, 1, axis=0)
    slopes = [(hub[1] - mount_y) / (outer - inner) for inner, outer, mount_y in links]
    normals = np.array([[(slope * dz, -dz, dy) for dy, dz in tangent] for slope in slopes])
    normals /= np.linalg.norm(normals, axis=2, keepdims=True)
    return np.array(points), np.array(faces), np.tile(normals, (1, 2, 1)).reshape(-1, 3)


def _encode(mesh, pair, body):
    from dsfforza.convert.damage.mesh_fields import SUSPENSION_TRAVEL_DY
    from dsfforza.convert.damage.normals import _write_normal_deltas

    points, faces, normals = mesh
    n = len(points)
    sky = vertices.body_sky(points, normals, body)
    uv = np.tile(TRIM_UV, (n, 1))
    raw = bytearray(vertices.encode_vertices_batch(28, points, uv, None, normals, bytes((*pair, 0, 1)) * n, sky))
    target = points.copy()
    target.reshape(-1, 8, 3)[:, 4:, 1] += SUSPENSION_TRAVEL_DY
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
    # Resolve the wheel well before the upright and caliper draws join the
    # body. Coarser Forza LODs put the well in body instead of undercarriage.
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
