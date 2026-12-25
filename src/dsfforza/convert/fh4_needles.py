"""Correct opposing FH4 automatic needle sweeps and first-key start poses. See research/fh4-gauges.md."""

import logging
import math
import struct
import zipfile
import zlib
from dataclasses import replace

import numpy as np

from dsfforza.convert.cockpit import geometry
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import fh4_skeleton, forza_gr2

_LOG = logging.getLogger(__name__)


def _scene(archive):
    names = [
        i
        for i in archive.infolist()
        if i.filename.lower().startswith("scene/") and i.filename.lower().endswith("_skeleton.gr2")
    ]
    if len(names) != 1:
        raise ValueError("expected one scene skeleton")
    if names[0].file_size > fh4_skeleton._MAX_FILE:
        raise ValueError("oversized scene skeleton")
    return fh4_skeleton.read_skeleton(archive.read(names[0]))


def _group_tracks(clip, model, bone):
    (animation,) = clip.refs(120)
    (duration,) = clip.read(animation + 8, "f")
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("invalid hand clip duration")
    groups = clip.refs(animation + 20)
    matches = []
    for group in groups:
        tracks = [(clip.name(p), p) for p in clip.array(group + 20, 60)]
        matches.extend((group, p, tracks) for name, p in tracks if name == bone)
    if len(matches) != 1:
        raise ValueError("expected one hand track")
    group, pos, tracks = matches[0]
    if clip.name(group) != model or sum(clip.name(g) == model for g in groups) != 1:
        raise ValueError("ambiguous or mismatched track group")
    # GR2 TrackGroup.InitialPlacement at +56. The scene model and the
    # matching group must use the same identity placement.
    placement = forza_gr2.transform(
        clip.read(group + 60, "3f"), clip.read(group + 72, "4f"), clip.read(group + 88, "9f")
    )
    if clip.read(group + 56) != (0,) or not np.array_equal(placement, np.eye(4)) or clip.read(pos + 8) != (0,):
        raise ValueError("unsupported group placement or track flags")
    return {name for name, _ in tracks}


def _parent(scene, clip, bone):
    B = scene.basis
    if not np.array_equal(clip.basis(), B) or not np.array_equal(scene.placement, np.eye(4)):
        raise ValueError("clip basis or scene placement mismatch")
    tracks = _group_tracks(clip, scene.name, bone)
    hand = scene.bones[bone]
    parent = hand.parent
    depth = 0
    while parent is not None:
        if parent in tracks:
            raise ValueError(f"animated ancestor {parent}")
        parent = scene.bones[parent].parent
        depth += 1
    # The supported scene basis flips Z and is its own inverse. Test
    # rigidity allowing float32 roundoff in the two chains of 3-term
    # dot products forming R.T @ R, one matrix per ancestor.
    R = (B @ hand.parent_world @ B)[:3, :3]
    rounding = 2 * 3 * depth * np.finfo(np.float32).eps
    if np.linalg.det(R) <= 0 or not np.allclose(R.T @ R, np.eye(3), atol=rounding, rtol=0):
        raise ValueError("non-rigid hand parent")
    return R, depth


def _stored_axis(axis):
    # cockpit.hierarchy writes a float32 quaternion taking +Z to the
    # placed normal. Placement.normal is a half turn, hence self-inverse.
    q = geometry.quat_from_to((0, 0, 1), geometry._norm(Placement.normal(axis)))
    placed = geometry.quat_rotate(np.asarray(q, dtype=np.float32).tolist(), (0, 0, 1))
    return np.array(Placement.normal(geometry._norm(placed)))


def _check_travel(track, rotation, old, new):
    curve = track.orientation
    if curve.knots[0] != 0 or not np.isfinite(curve.knots).all() or not (np.diff(curve.knots) > 0).all():
        raise ValueError("unsupported hand knot sequence")
    if len(track.position.controls) != 1 or not np.array_equal(track.scale.controls, np.eye(3).reshape(1, 9)):
        raise ValueError("moving pivot or scaled hand")
    # Each quadratic span blends at most three consecutive controls.
    # Require every contributing pair's signed spatial increment to
    # oppose the old axis and agree with the new one. No shortest-arc
    # replacement of the end quaternion, including on sweeps over 180°.
    q = curve.controls
    if len(q) < 3 or not ((q[1:] * q[:-1]).sum(axis=1) > 0).all():
        raise ValueError("expected quadratic hand track")
    for gap in (1, 2):
        a, b = q[:-gap], q[gap:]
        step = b[:, :3] * a[:, 3:] - a[:, :3] * b[:, 3:] + np.cross(a[:, :3], b[:, :3])
        if not (step @ (rotation.T @ old) < 0).all() or not (step @ (rotation.T @ new) > 0).all():
            raise ValueError("ambiguous hand travel")


def _correct(scene, track, rotation, axis):
    target = rotation @ axis
    target /= np.linalg.norm(target)
    old = _stored_axis(axis)
    dot = old @ target
    if dot > 0 and axis @ target > 0:
        return axis
    if not (dot < 0 and axis @ target < 0):
        raise ValueError("indeterminate sweep direction")
    # needle_arc already applies det(B) B to the local rotation vector.
    # Transport the entire signed axis, including tilt, only for opposing
    # travel. The original sweep word stays intact.
    lift = rotation @ (-scene.basis[:3, :3])
    _check_travel(track, lift, old, _stored_axis(target))
    return tuple(target.tolist())


def _start_pose(scene, bone, track, pivot, depth):
    """Forza-space delta D0 = B H G(0) K B and pivot (B H G(0))[:3, 3] at playback zero."""
    curve = track.orientation
    if (
        not len(curve.knots)
        or curve.knots[0] != 0
        or not np.isfinite(curve.knots).all()
        or not np.isfinite(curve.controls[0]).all()
        or not np.linalg.norm(curve.controls[0]) > 0
    ):
        raise ValueError("unsupported hand start key")
    if (
        len(track.position.controls) != 1
        or not np.isfinite(track.position.controls).all()
        or not np.array_equal(track.scale.controls, np.eye(3).reshape(1, 9))
    ):
        raise ValueError("moving pivot or scaled hand")
    B = scene.basis
    hand = scene.bones[bone]
    eps = np.finfo(np.float32).eps
    bind_world = hand.parent_world @ hand.local
    bind_scale = max(1.0, float(np.linalg.norm(bind_world[:3, 3])))
    bind_tol = 2 * 3 * (depth + 2) * eps * bind_scale
    if not np.allclose(bind_world @ hand.inverse_world, np.eye(4), atol=bind_tol, rtol=0):
        raise ValueError("inconsistent scene inverse bind")
    bind_pivot = (B @ bind_world)[:3, 3]
    pivot_tol = 2 * 3 * (depth + 1) * eps * max(1.0, float(np.linalg.norm(bind_pivot)))
    if not np.allclose(pivot, bind_pivot, atol=pivot_tol, rtol=0):
        raise ValueError("hand pivot disagrees with scene bind")
    first = track.matrix(0.0)
    delta = B @ hand.parent_world @ first @ hand.inverse_world @ B
    rotation = delta[:3, :3]
    # Rigidity of D0 = B H G(0) K B allowing float32 accumulation across the
    # ancestor chain, the first key and the stored inverse world bind.
    rot_tol = 2 * 3 * (depth + 2) * eps
    if (
        not np.isfinite(delta).all()
        or not np.array_equal(delta[3], [0, 0, 0, 1])
        or np.linalg.det(rotation) <= 0
        or not np.allclose(rotation.T @ rotation, np.eye(3), atol=rot_tol, rtol=0)
    ):
        raise ValueError("non-rigid hand start pose")
    start_pivot = (B @ hand.parent_world @ first)[:3, 3]
    if np.allclose(start_pivot, pivot, atol=pivot_tol, rtol=0):
        return delta, pivot
    return delta, tuple(start_pivot.tolist())


def _transform_vertices(vertices, delta):
    if not vertices:
        return []
    rot = delta[:3, :3]
    shift = delta[:3, 3]
    pos = np.asarray([v.position for v in vertices], dtype=np.float64) @ rot.T + shift
    nrm = np.asarray([v.normal for v in vertices], dtype=np.float64) @ rot.T
    length = np.linalg.norm(nrm, axis=1, keepdims=True)
    nrm = np.divide(nrm, length, out=nrm.copy(), where=length > 0)
    return [
        replace(v, position=tuple(p), normal=tuple(n))
        for v, p, n in zip(vertices, pos.tolist(), nrm.tolist(), strict=True)
    ]


def _transform_section(section, delta):
    if np.array_equal(delta, np.eye(4)):
        return section
    return replace(
        section,
        lod0_vertices=_transform_vertices(section.lod0_vertices, delta),
        lod_vertices=_transform_vertices(section.lod_vertices, delta),
    )


def corrected_dials(archive, inputs, pivots, cabin, clips, *, speed_kmh, tach_rpm):
    """Correct opposing axes and apply GR2 first-key start poses to bound automatic hands."""
    automatic = {family for family, limit in (("speed", speed_kmh), ("tach", tach_rpm)) if limit is None}
    bound = automatic.intersection(inputs, pivots)
    if not bound:
        return inputs, pivots, cabin
    try:
        scene = _scene(archive)
    except (ValueError, OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
        _LOG.warning("%s: keeping original needle poses (%s)", archive.filename, exc)
        return inputs, pivots, cabin

    out_inputs = inputs.copy()
    out_pivots = pivots.copy()
    out_cabin = cabin.copy() if cabin is not None else None
    for family in sorted(bound):
        bone = "bone" + family.title()
        axis, sweep, limit, source = inputs[family]
        try:
            clip, track = clips[bone]
            with np.errstate(invalid="raise", divide="raise", over="raise"):
                R, depth = _parent(scene, clip, bone)
                corrected = _correct(scene, track, R, axis)
                pose = None
                section_name = family + "_min"
                if out_cabin is not None and section_name in out_cabin:
                    pose = _start_pose(scene, bone, track, pivots[family], depth)
        except (ValueError, KeyError, IndexError, struct.error, ArithmeticError) as exc:
            _LOG.warning("%s: keeping original %s pose (%s)", archive.filename, family, exc)
            continue
        if corrected is not axis:
            out_inputs[family] = corrected, sweep, limit, source
        if pose is not None:
            delta, start_pivot = pose
            out_pivots[family] = start_pivot
            out_cabin[section_name] = _transform_section(out_cabin[section_name], delta)
    return out_inputs, out_pivots, out_cabin


def corrected_inputs(archive, inputs, pivots, clips, *, speed_kmh, tach_rpm):
    """Use the already parsed (ClipData, Track) pairs keyed by bone after binding."""
    return corrected_dials(archive, inputs, pivots, None, clips, speed_kmh=speed_kmh, tach_rpm=tach_rpm)[0]
