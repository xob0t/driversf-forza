"""Decode mesh geometry and map texture coordinates to the atlas."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.convert import fh4_emblems
from dsfforza.formats import carbin

from .clips import pivot
from .materials import LENS_TILING, OPACITY, SIZE, WINDSCREEN_LIVERY, lens_key, masked_lens, section_name
from .selection import HEATER_TILING, banner_colour, cutout_heater, heater_mask, opaque_banner


def decode(model, mesh, shift=0):
    _, faces, points, normals, start, _ = model.process_mesh(mesh)
    if np.shape(points) != (len(points), 3) or np.shape(normals) != np.shape(points) or not len(points):
        raise ValueError(f"Invalid positions or normals in {mesh.name}")
    if np.shape(faces) != (len(faces), 3) or not len(faces):
        raise ValueError(f"Invalid triangles in {mesh.name}")
    xyz = np.asarray(points, dtype=float)[:, [0, 2, 1]] * (-1, 1, 1)
    nrm = np.asarray(normals)[:, [0, 2, 1]] * (-1, 1, 1)
    xyz[:, 0] += shift
    indices = np.asarray(faces, dtype=np.int64)
    if not np.isfinite(xyz).all() or not np.isfinite(nrm).all() or indices.min() < 0 or indices.max() >= len(points):
        raise ValueError(mesh.name)
    return xyz, nrm, start, indices.ravel()


def tiled_uv(xyz, normals, indices, uv):
    """Cut each face at whole repeats before putting its UVs in a single atlas cell."""
    from dsfforza.convert.forza2dsf.calipers import _split_poly

    if np.all((uv >= 0) & (uv <= 1)):
        return xyz, normals, indices, uv
    points, directions, faces, coords = [], [], [], []
    for tri in indices.reshape(-1, 3):
        src = uv[tri]
        polys = [list(zip(np.eye(3), src, strict=True))]
        for axis, values in enumerate(src.T):
            for line in range(math.floor(values.min()) + 1, math.ceil(values.max())):
                polys = [piece for poly in polys for piece in _split_poly(poly, axis, line)]
        for poly in polys:
            weights, samples = map(np.asarray, zip(*poly, strict=True))
            base = len(points)
            points.extend(weights @ xyz[tri])
            directions.extend(weights @ normals[tri])
            coords.extend(samples - np.floor(samples.min(axis=0)))
            for j in range(1, len(poly) - 1):
                faces.extend((base, base + j, base + j + 1))
    directions = np.asarray(directions)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    return np.asarray(points), directions, np.asarray(faces), np.asarray(coords)


def heater_bands(mask):
    """Group identical rows into V bands, each with its opaque U intervals."""
    if mask.ndim != 2 or not np.isin(mask, (0, 255)).all():
        raise ValueError("Unsupported heater opacity mask")
    changes = np.flatnonzero(np.any(mask[1:] != mask[:-1], axis=1)) + 1
    for start, end in zip(np.r_[0, changes], np.r_[changes, len(mask)], strict=True):
        row = mask[start] == 255
        if row.any():
            runs = None
            if not row.all():
                edges = np.flatnonzero(np.diff(np.r_[False, row, False]))
                runs = [(a, b, None) for a, b in edges.reshape(-1, 2) / len(row)]
            yield start / len(mask), end / len(mask), runs


def heater_strips(poly, axis, bands):
    """Intersect with each repeated half-open interval, including constant UVs."""
    from dsfforza.convert.forza2dsf.calipers import _split_poly

    values = [uv[axis] for _, uv in poly]
    low, high = min(values), max(values)
    for offset in range(math.floor(low), math.floor(high) + 1):
        for start, end, runs in bands:
            start, end = start + offset, end + offset
            if (high <= start and low < start) or low >= end:
                continue
            piece = _split_poly(poly, axis, start)[-1] if low < start else poly
            if high > end:
                piece = _split_poly(piece, axis, end)[0]
            if runs is None:
                yield piece
            else:
                yield from heater_strips(piece, 0, runs)


def heater_lines(xyz, normals, indices, uv, mask):
    """Clip a tiled binary mask into geometry, preserving the source triangle winding."""
    bands = list(heater_bands(mask))
    points = []
    directions = []
    faces = []
    basis = np.eye(3)
    for tri in indices.reshape(-1, 3):
        triangle = list(zip(basis, uv[tri], strict=True))
        for poly in heater_strips(triangle, 1, bands):
            weights = np.array([b for b, _ in poly])
            base = len(points)
            points.extend(weights @ xyz[tri])
            directions.extend(weights @ normals[tri])
            for j in range(1, len(poly) - 1):
                faces.extend((base, base + j, base + j + 1))
    if not faces:
        return xyz[:0], normals[:0], indices[:0]
    directions = np.asarray(directions)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    return np.asarray(points), directions, np.asarray(faces)


def indicator_faces(xyz, indices):
    """Merged markerL|markerR submeshes share one material. Split at the centre plane."""
    triangles = indices.reshape(-1, 3)
    x = xyz[triangles, 0]
    if ((x.min(axis=1) < 0) & (x.max(axis=1) > 0)).any():
        raise ValueError("Indicator triangle crosses vehicle centre")
    left = x.mean(axis=1) < 0
    for mask, side in ((left, "left"), (~left, "right")):
        if mask.any():
            used, local = np.unique(triangles[mask].ravel(), return_inverse=True)
            yield "indicator_" + side, used, local


def section_for_mesh(kind, part, model, mesh, pivots, *, articulated):
    if part == "steering" and model.skeleton.bones[mesh.bone_index].name == "boneSteeringWheelSpindle":
        return "steering_wheel"
    if kind == "PrimaryLights":
        bone = model.skeleton.bones[mesh.bone_index].name
        if bone.split("_")[0] in ("boneHeadlightL", "boneHeadlightR"):
            name = "headlight" + bone[len("boneHeadlight") :]
            if articulated:
                hinge = pivot(model, mesh)
                if pivots.setdefault(name, hinge) != hinge:
                    raise ValueError(f"Conflicting {bone} pivots")
            return name
        if articulated and section_name(kind, part) in ("headlightL", "headlightR"):
            return "body"
    return section_name(kind, part)


def heater_geometry(xyz, normals, indices, uv, mask, tiling, *, cutout=False):
    """Clip binary wires, or return UVs for the two-dimensional atlas."""
    # Undo the reader's V flip before the shader's UV0 * tiling.
    # Only ch1_alphablend has existing unit-scale atlas artwork.
    scaled = tuple(tiling) != (1, 1)
    binary = mask.ndim == 2 and np.isin(mask, (0, 255)).all()
    clip = cutout or (binary and (scaled or np.all(mask == mask[:, :1])))
    if scaled or clip:
        uv = np.array(uv, dtype=float)
        uv[:, 1] = 1 - uv[:, 1]
        uv *= tiling
        if clip:
            # Clip in source space. Atlas edges clamp and the cabin badge
            # material fills transparent gaps (research/fh4-glass.md).
            return (*heater_lines(xyz, normals, indices, uv, mask), None)
        uv[:, 1] = 1 - uv[:, 1]
    return tiled_uv(xyz, normals, indices, np.asarray(uv, dtype=float))


def mesh_data(model, mesh, mat, part, shift, sheets, *, lamp_lens=False, chrome=False, decoded=None):
    xyz, nrm, start, indices = decoded if decoded is not None else decode(model, mesh, shift)
    opacity = mat.params.parameters.get(OPACITY)
    heater = False
    samples = None
    mask = lamp_lens and masked_lens(mat)
    cutout = cutout_heater(part, mesh, mat)
    if cutout or heater_mask(part, mat):
        xyz, nrm, indices, samples = heater_geometry(
            xyz,
            nrm,
            indices,
            model.uvs[0][start : start + len(xyz)],
            np.asarray(sheets.texture(opacity.path)),
            mat.params.parameters[HEATER_TILING].value,
            cutout=cutout,
        )
        heater = samples is not None
    elif mask or (mat.name.lower().split("|")[0] == "rivet_003" and opacity):
        source = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        if mask:
            source = source * mat.params.parameters[LENS_TILING].value
        if mask and lens_key(mat.params.parameters) in sheets.wrapped_lenses:
            samples = source
        else:
            xyz, nrm, indices, samples = tiled_uv(xyz, nrm, indices, source)
    badge = heater
    if chrome:
        # Cockpit exterior chrome routes to GLOBAL_LOD_Chrome (CHROME_UV); keep UVs in
        # [0, 1]^2 without allocating an unused white swatch or flagging unresolved.
        uv = [(0.5, 0.5)] * len(xyz)
    elif mat.params.shader_name == "int_ch1_normdiffuseopacity" and (pattern := sheets.shift_patterns.get(id(mesh))):
        window, pos = pattern
        source = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        uv = [tuple(p) for p in (window.pixels(source) + pos) / SIZE]
        badge = True
    elif mat.params.shader_name == WINDSCREEN_LIVERY and opaque_banner(mat):
        stored = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        colour = banner_colour(sheets, mat.params.parameters, stored[indices])
        if colour is None:
            return xyz[:0], [], indices[:0], False
        uv = sheets.solid(colour, len(xyz))
    else:
        uv = sheets.uv(mat, model, start, len(xyz), samples=samples, heater=heater, lamp_lens=lamp_lens)
    uv1 = uv
    if (emblem := getattr(mat, "wheel_emblem", None)) is not None:
        # process_mesh applied the mesh transform and flipped V. The CH2
        # vertex shader reads TEXCOORD1, then its PS scales the unflipped UV.
        channel, (sx, sy) = (1, emblem.tiling) if isinstance(emblem, fh4_emblems.Badge) else (0, (1, 1))
        uv1 = [(u * sx, (1 - v) * sy) for u, v in model.uvs[channel][start : start + len(xyz)]]
    vertices = [
        carbin.Vertex(tuple(p), u, v, tuple(n)) for p, n, u, v in zip(xyz.tolist(), nrm.tolist(), uv, uv1, strict=True)
    ]
    return xyz, vertices, indices, badge
