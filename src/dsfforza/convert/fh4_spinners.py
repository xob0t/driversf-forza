"""Opposite stock CH2 wheel spinners. See research/fh4-tyres.md, Handed spinners."""

from dataclasses import dataclass, replace

import numpy as np

from dsfforza.convert import fh4_emblems, fh4_paint


def _corners(scene):
    from dsfforza.convert import fh4

    models = scene.part_wheels.models
    if len(models) != 4:
        return {}
    mid = sum(m.transform[3][2] for m in models) / 4
    corners = {}
    for m in models:
        x, _, z, _ = m.transform[3]
        if not m.draw_groups & fh4.EXTERIOR or not np.isfinite(m.transform).all() or x == 0 or z == mid:
            return {}
        # CarScene is -X left, +Z front. Some scenes swap the rear labels.
        corner = ("L" if x < 0 else "R") + ("F" if z > mid else "R")
        if corner in corners or fh4.spindle(m.bone_name) != "spindle" + corner:
            return {}
        corners[corner] = m
    return corners


@dataclass
class _Draw:
    finish: fh4_emblems.Badge
    points: np.ndarray
    origin: np.ndarray
    half_cell: np.ndarray
    vertices: list
    indices: np.ndarray


def _supported(model, mesh):
    if not 0 <= mesh.bone_index < len(model.skeleton.bones):
        return False
    if not 0 <= mesh.vertex_layout_id < len(model.vertex_layouts):
        return False
    position = model.vertex_layouts[mesh.vertex_layout_id].elements.get("POSITION0")
    # DXGI 13 is R16G16B16A16_SNORM. Only use its axis steps in the original model frame.
    transforms = model.transform, model.skeleton.bones[mesh.bone_index].transform
    return position is not None and position.format == 13 and all(np.array_equal(t, np.eye(4)) for t in transforms)


def _draws(lib, mount, size, sheets):
    from dsfforza.convert import fh4

    model = fh4_paint.apply(lib, mount, wheel=True)
    width, _, rim = size
    # Same stock rim and width morphs and tyre centre as fh4._wheel_models.
    model.set_weights(((rim - 10) / 14, (1 - width / 1000) / 0.9), 1)
    draws = {}
    for mesh, part, mat, lods, _ in fh4.selected_meshes("Wheels", model, mount.levels_of_detail, {}):
        finish = getattr(mat, "wheel_emblem", None)
        if not lods or not isinstance(finish, fh4_emblems.Badge):
            continue
        if not _supported(model, mesh) or draws.keys() & set(lods):
            return {}
        # read_sn16 divides by 32767. fh4.decode reverses source Z and centres the tyre.
        half_cell = np.abs(mesh.scale[:3]) / (2 * np.iinfo(np.int16).max)
        origin = np.asarray(mesh.translate[:3]) * (1, 1, -1) - (width / 2000, 0, 0)
        xyz, vertices, indices, _ = fh4.mesh_data(model, mesh, mat, part, -width / 2000, sheets)
        points = np.unique(xyz[indices], axis=0)
        # UPVH turns the right part about Y. Reject extra clocking or tilt
        # that moves a drawn position by more than half a source cell.
        sign = 1 if mount.transform[3][0] < 0 else -1
        delta = np.asarray(mount.transform)[:3, :3] - np.diag([sign, 1, sign])
        # SetWheelAndTireTransforms applies the mount before process_mesh
        # and decode change axes and shift the tyre to its centre.
        source = (points + (width / 2000, 0, 0)) * (1, 1, -1)
        if not np.all(half_cell > 0) or not np.all(abs(source @ delta) <= half_cell):
            return {}
        draws.update(dict.fromkeys(lods, _Draw(finish, points, origin, half_cell, vertices, indices)))
    return draws


def _solid(points):
    # Enclose the spindle in projection, with actual depth at a projected point.
    yz = np.unique(points[:, 1:], axis=0)
    if len(yz) == len(points):
        return False
    # A point on the spindle has no direction. Enclosure needs at least three.
    yz = yz[np.any(yz != 0, axis=1)]
    if len(yz) < 3:
        return False
    angles = np.sort(np.arctan2(yz[:, 1], yz[:, 0]))
    return np.diff(angles, append=angles[0] + 2 * np.pi).max() < np.pi


def _reflected(left, right, step):
    # Compare mesh translation and encoded shape separately. The TR3 meshes
    # have the same nonzero translate.z, which changes sign under reflection.
    flip = (1, 1, -1)
    if not np.all(abs(left.origin - right.origin * flip) <= step):
        return False
    p, q = left.points, right.points
    if len(p) != len(q) or not (_solid(p) and _solid(q)):
        return False
    q = (q - right.origin) * flip
    # One-to-one at the mesh scale's float32 precision, including when the
    # half cells just touch. Triangulation can differ between the sides.
    seen = set()
    for point in p - left.origin:
        hits = np.flatnonzero(np.all(abs(q - point).astype(np.float32) <= step.astype(np.float32), axis=1))
        if len(hits) != 1 or hits[0] in seen:
            return False
        seen.add(hits[0])
    return True


def _opposite(p, q, step):
    # A spin preserves each radius and the signed area between two radial
    # vectors. A reflection reverses the area. Use only unambiguous radii.
    a, b = (np.unique(points[:, 1:], axis=0) for points in (p, q))
    r, s = (np.linalg.norm(x, axis=1) for x in (a, b))
    tol = np.linalg.norm(step[1:])
    # Sorted radial intervals avoid a Cartesian product of the two meshes.
    order = s.argsort()
    lo = np.searchsorted(s, r - tol, sorter=order)
    hi = np.searchsorted(s, r + tol, side="right", sorter=order)
    i = np.flatnonzero(hi == lo + 1)
    j = order[lo[i]]
    radii = np.sort(r)
    unique = np.searchsorted(radii, s[j] + tol, side="right") == np.searchsorted(radii, s[j] - tol) + 1
    mirrored = np.all(abs(a[i] - b[j] * (1, -1)) <= step[1:], axis=1)
    i, j = i[unique & mirrored], j[unique & mirrored]
    if len(i) < 2:
        return False

    # Use the longest matched radius for leverage. A centre point or a
    # near-zero radius can give an inconclusive area against every other point.
    anchor = np.argmax(np.minimum(r[i], s[j]))

    def area(v):
        return v[anchor, 0] * v[:, 1] - v[anchor, 1] * v[:, 0]

    left, right = area(a[i]), area(b[j])
    # Bilinearity bounds a determinant's error by e*(r1+r2)+e**2.
    margin = tol * (np.maximum(r[i[anchor]] + r[i], s[j[anchor]] + s[j]) + tol)
    return np.any((left * right < 0) & (np.minimum(abs(left), abs(right)) > margin))


def _handed(left, right, *, finest):
    if left.finish != right.finish or np.array_equal(left.points, right.points):
        return False

    # Both draws must cover the same CH2 scratch sheet with the same scale.
    def samples(draw):
        return sorted(draw.vertices[i].uv1 for i in draw.indices)

    if samples(left) != samples(right):
        return False
    step = left.half_cell + right.half_cell
    return (not finest or _reflected(left, right, step)) and _opposite(left.points, right.points, step)


def read(lib, scene, spec, sections, hidden):
    """Read only eligible pairs. Speculative reads must not allocate cells in the car atlas."""
    from dsfforza.convert import fh4

    if hidden or not any(
        isinstance(getattr(sub, "image", None), fh4_emblems.Badge)
        for name in ("wheel", "rear_wheel")
        if name in sections
        for sub in sections[name].subsections
    ):
        return {}
    mounts = _corners(scene)
    if not mounts:
        return {}
    sheets = fh4.Sheets(lib.ns)
    result = {}
    for axle in "FR":
        size = spec.tyre if axle == "F" else spec.rear_tyre or spec.tyre
        try:
            left, right = (_draws(lib, mounts[side + axle], size, sheets) for side in "LR")
        except (KeyError, FileNotFoundError):
            continue
        if not left or left.keys() != right.keys():
            continue
        lods = [lod for lod in left if _handed(left[lod], right[lod], finest=lod == min(left))]
        if min(left) not in lods:
            continue
        wheel = {}
        for lod in lods:
            draw = right[lod]
            fh4.add(wheel, "wheel", lod, "wheel_badge", draw.vertices, draw.indices, emblem=draw.finish)
        result["R" + axle] = wheel["wheel"]
    return result


def substitute(wheel, spinner, drawn):
    """Preserve the original axle's tyre, rotor, draw order and swatch for speed blur."""
    (base,) = wheel
    replacements = {sub.lod: sub for sub in spinner.subsections if sub.lod in drawn}
    if not replacements:
        return None
    vertices = base.lod_vertices.copy()
    subs = base.subsections.copy()
    for lod, right in replacements.items():
        matches = [i for i, sub in enumerate(subs) if sub.lod == lod and getattr(sub, "image", None) == right.image]
        if len(matches) != 1:
            return None
        index = matches[0]
        left = subs[index]
        swatches = {base.lod_vertices[i].uv0 for i in left.indices}
        if len(swatches) != 1:
            return None
        uv = swatches.pop()
        source = list(dict.fromkeys(right.indices))
        remap = {i: len(vertices) + j for j, i in enumerate(source)}
        vertices.extend(replace(spinner.lod_vertices[i], uv0=uv) for i in source)
        subs[index] = replace(left, indices=[remap[i] for i in right.indices])
    return replace(base, subsections=subs, lod_vertices=vertices)
