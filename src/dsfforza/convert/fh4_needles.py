"""Correct opposing FH4 automatic needle sweeps. See research/fh4-gauges.md."""

import logging
import math
import struct
import zipfile
import zlib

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
    return R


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


def _correct(scene, bone, clip, track, axis):
    R = _parent(scene, clip, bone)
    target = R @ axis
    target /= np.linalg.norm(target)
    old = _stored_axis(axis)
    dot = old @ target
    if dot > 0 and axis @ target > 0:
        return axis
    if not (dot < 0 and axis @ target < 0):
        raise ValueError("indeterminate sweep direction")
    # needle_arc already applies det(B) B to the local rotation vector.
    # Transport the entire signed axis, including tilt, only for opposing
    # travel. The original mesh bind, pivot and sweep word stay intact.
    lift = R @ (-scene.basis[:3, :3])
    _check_travel(track, lift, old, _stored_axis(target))
    return tuple(target.tolist())


def corrected_inputs(archive, inputs, pivots, clips, *, speed_kmh, tach_rpm):
    """Use the already parsed (ClipData, Track) pairs keyed by bone after binding."""
    automatic = {family for family, limit in (("speed", speed_kmh), ("tach", tach_rpm)) if limit is None}
    bound = automatic.intersection(inputs, pivots)
    if not bound:
        return inputs
    try:
        scene = _scene(archive)
    except (ValueError, OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
        _LOG.warning("%s: keeping original needle axes (%s)", archive.filename, exc)
        return inputs

    result = inputs.copy()
    for family in sorted(bound):
        bone = "bone" + family.title()
        axis, sweep, limit, source = inputs[family]
        try:
            clip, track = clips[bone]
            with np.errstate(invalid="raise", divide="raise", over="raise"):
                corrected = _correct(scene, bone, clip, track, axis)
        except (ValueError, KeyError, IndexError, struct.error, ArithmeticError) as exc:
            _LOG.warning("%s: keeping original %s axis (%s)", archive.filename, family, exc)
            continue
        if corrected is not axis:
            result[family] = corrected, sweep, limit, source
    return result
