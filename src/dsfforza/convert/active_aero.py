"""Rigid speed spoilers. Forza supplies poses, DSF the clock and controller.

See research/active-aero.md for the supported linkage, timing and VM checks.
"""

import math
from dataclasses import dataclass

import numpy as np

from dsfforza.convert.damage.independent import PanelGroup
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import forza_animation, panel_animation, upvh

# 00899E50 advances by DAT_00DD6D80 per evaluation (panel-playback.md).
_TICKS = 120


def _edge(state, target, operator):
    if state.kind != "state" or len(state.children) != 1:
        return None
    trigger = state.children[0]
    if trigger.kind != "trigger" or trigger.attributes.get("target") != target or len(trigger.children) != 1:
        return None
    condition = trigger.children[0]
    if (
        condition.kind != "condition"
        or condition.children
        or condition.attributes.get("inputtype") != "SpeedMPH"
        or condition.attributes.get("operator") != operator
    ):
        return None
    return trigger.attributes.get("animationname")


def opening(source: forza_animation.Source) -> forza_animation.Clip | None:
    """Require a single reversible speed state. Names alone also match throttle vents."""
    if len(source.events) != 1 or len(source.clips) != 2:
        return None
    part = source.events[0]
    if part.kind != "part" or part.attributes.get("name") != "RearWing" or len(part.children) != 2:
        return None
    states = {s.attributes.get("name"): s for s in part.children}
    default = part.attributes.get("defaultstate")
    if len(states) != 2 or None in states or default not in states:
        return None
    rest = states.pop(default)
    name, raised = states.popitem()
    up = _edge(rest, name, "GreaterOrEqual")
    down = _edge(raised, default, "StrictlyLess")
    clips = {c.name: c for c in source.clips}
    if up == down or set(clips) != {up, down}:
        return None
    a, b = clips[up], clips[down]
    if a.root != b.root or not 0 <= a.start < a.end <= source.animation.duration:
        return None
    return a


@dataclass(frozen=True)
class Timing:
    ticks: int
    tail: bytes


def _timing(track):
    seconds = track.translation[-1].time
    ticks = round(seconds * _TICKS)
    if ticks <= 0 or seconds != track.rotation[-1].time or float(np.float32(ticks / _TICKS)) != seconds:
        return None
    return Timing(ticks, track.tail)


def _controller(data):
    spoilers = [r for r in upvh.parse(data).records if r.type == 1 and r.role == 124]
    if len(spoilers) != 1:
        return None
    spoiler = spoilers[0]
    animation = panel_animation.read(data)
    # Replacing a staged or shared controller would also change unrelated panels.
    if spoiler.hinge < 0 or animation.bindings != {spoiler.index: range(1)} or len(animation.tracks) != 1:
        return None
    track = animation.tracks[0]
    return _timing(track) if track.kind == 1 else None


def _varies(curve):
    return np.any(curve.controls != curve.controls[0])


def _pivots(source, clip, body):
    """Each supported rigid leaf sits directly on a translating pivot.
    Reject the entire assembly if any visible member needs a rotary linkage,
    local deformation or an ambiguous mesh binding.
    """
    model = source.models[clip.root]
    tracks = source.animation.groups[clip.root]
    draws = forza_animation.draws(model, body)
    owners = {d.mesh: d.section_index for d in draws}
    visible = {name for name in model.meshes if not name.casefold().startswith("damage_")}
    if owners.keys() != visible or any(d.section_index != owners[d.mesh] for d in draws):
        return {}
    world = model.world()
    result = {}
    for mesh, index in owners.items():
        path = model.meshes[mesh].split("|")
        if len(path) < 2 or not _varies(tracks[path[-2]].position):
            return {}
        if _varies(tracks[mesh].position) or _varies(tracks[mesh].orientation):
            return {}
        for name in path:
            track = tracks[name]
            q = track.orientation.controls
            if _varies(track.scale) or np.any((q[1:] * q[:-1]).sum(axis=1) < 0):
                return {}
        pivot = (model.basis @ world[path[-2]])[:3, 3]
        result[mesh] = (body[index].name, pivot)
    return result


def _pitch(matrix):
    """Only transverse-axis rigid poses. Check all entries against Rx."""
    angle = math.atan2(matrix[2, 1] - matrix[1, 2], matrix[1, 1] + matrix[2, 2])
    c, s = math.cos(angle), math.sin(angle)
    rotation = np.array([[1, 0, 0], [0, c, -s], [0, s, c]])
    # Float32 dot-product roundoff bound gamma(4) for the homogeneous
    # world * inverse bind product. Do not turn scale/shear into a pose.
    u = np.finfo(np.float32).eps / 2
    if np.max(np.abs(matrix[:3, :3] - rotation)) > 4 * u / (1 - 4 * u):
        return None
    return angle


def groups(source, body, place: Placement, donor: bytes) -> tuple[PanelGroup, ...]:
    """One rigid mesh and its own host's single bound speed controller."""
    clip = opening(source)
    if clip is None or (timing := _controller(donor)) is None:
        return ()
    pivots = _pivots(source, clip, body)
    if len(pivots) != 1:
        return ()
    ((mesh, (section, pivot)),) = pivots.items()
    translations, rotations = [], []
    for i in range(timing.ticks + 1):
        matrix = source.sample(clip, i / timing.ticks)[mesh]
        if not np.isfinite(matrix).all() or (pitch := _pitch(matrix)) is None:
            return ()
        # P M P^-1 evaluated at the placed pivot, minus the pivot.
        # Translation of P cancels. P maps both +x and +z to negatives.
        dx, dy, dz = matrix[:3, :3] @ pivot + matrix[:3, 3] - pivot
        time = i / _TICKS
        translations.append(panel_animation.Key(-dx, dy, -dz, time))
        rotations.append(panel_animation.Key(-pitch, 0, 0, time))
    track = panel_animation.Track(1, tuple(translations), tuple(rotations), timing.tail)
    return (PanelGroup((section,), place.point(pivot), (track,)),)
