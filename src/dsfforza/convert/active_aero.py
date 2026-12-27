"""Rigid active-aero rear wings. Forza supplies poses and durations, DSF the triggers and 120 Hz clock.

See research/active-aero.md for the supported linkages, 3D rotation encoding,
descriptor padding proof and VM checks.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import numpy as np

from dsfforza.convert.damage.core import MOUNT_TOUCH
from dsfforza.convert.damage.independent import PanelGroup, has_structural_owner, native_spoiler_record
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import carbin, forza_animation, panel_animation, upvh

# 00538270 steps at 120 Hz, calling 00889800 -> 008890E0 -> 0087D920 -> 008795C0
# -> 008788F0 -> 00899E50 once per tick, advancing elapsed by DAT_00DD6D80 (1/120 s).
_TICKS = 120
# All 11 references to spec+0x4884 in Driver.exe read only u16 fields +00..+08;
# +0A..+0F is unread exporter padding (identical to the last mirror vec4 tail on 12/12
# vanilla cars with mirrors).
_ZERO_TAIL = b"\x00" * 6
# Float32 bind/inverse_world residual reaches 2.61e-5 in art space (forza-animation.md);
# rigid GR2 deltas across all 54 in-race models satisfy max|R^T R - I| <= 1.52e-6.
_ORTHO_TOL = 1e-4
# Carbin-to-DSF linear map A = diag(-1, 1, -1) (Placement negates x and z).
_AXES = np.diag((-1.0, 1.0, -1.0))
# 16/16 FH1 in-race CarAnimationEvents.xml `headlight` triggers specify 1.0 s
# (120 ticks at DSF's 120 Hz clock; research/pop-up-headlamps.md). FM4 ships no
# headlamp event timing and stock DSF uses static chassis variants.
_POPUP_PAIR_DURATION = 1.0

_SPEED_OPEN = frozenset({("SpeedMPH", "GreaterOrEqual")})
_SPEED_CLOSE = frozenset({("SpeedMPH", "StrictlyLess")})
_BRAKE_OPEN = frozenset({("SpeedMPH", "GreaterOrEqual"), ("BrakeInput", "GreaterOrEqual")})
_BRAKE_RELEASE = ("BrakeInput", "StrictlyLess")
_HEADLIGHT_OPEN = frozenset({("Headlight", "GreaterOrEqual")})
_HEADLIGHT_CLOSE = frozenset({("Headlight", "LessOrEqual")})


@dataclass(frozen=True)
class Stage:
    """One native DSF descriptor stage backed by a Forza in-race clip."""

    kind: int  # 1 = speed (27/24.3 m/s), 0 = speed-gated air brake (brake > 0.1)
    clip: forza_animation.Clip
    duration: float  # Forza Trigger/@Duration in wall seconds


@dataclass(frozen=True)
class Timing:
    ticks: int
    tail: bytes


def _conditions(trigger: forza_animation.Event) -> frozenset[tuple[str | None, str | None]] | None:
    if trigger.kind != "trigger" or not trigger.children:
        return None
    if any(c.kind != "condition" or c.children for c in trigger.children):
        return None
    return frozenset((c.attributes.get("inputtype"), c.attributes.get("operator")) for c in trigger.children)


def _duration(trigger: forza_animation.Event) -> float | None:
    raw = trigger.attributes.get("duration")
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def _clip_index(source: forza_animation.Source) -> dict[str, forza_animation.Clip | None]:
    """Map clip names to unique clips; repeated names map to None."""
    index: dict[str, forza_animation.Clip | None] = {}
    for clip in source.clips:
        index[clip.name] = None if clip.name in index else clip
    return index


def _valid_clip(
    clips: dict[str, forza_animation.Clip | None], name: str | None, duration: float
) -> forza_animation.Clip | None:
    if name is None:
        return None
    clip = clips.get(name)
    if clip is None or not 0 <= clip.start < clip.end <= duration:
        return None
    return clip


def _staged_brake(
    source: forza_animation.Source,
    states: dict[str, forza_animation.Event],
    clips: dict[str, forza_animation.Clip | None],
    rest_name: str,
    speed_name: str,
    root: str,
) -> Stage | None:
    """Optional air-brake stage triggered from the deployed speed state."""
    openers = [t for t in states[speed_name].children if _conditions(t) == _BRAKE_OPEN]
    if len(openers) != 1:
        return None
    trigger = openers[0]
    target = trigger.attributes.get("target")
    if target not in states or target in (rest_name, speed_name):
        return None
    returns = [
        t
        for t in states[target].children
        if t.attributes.get("target") == speed_name and _BRAKE_RELEASE in (_conditions(t) or ())
    ]
    clip = _valid_clip(clips, trigger.attributes.get("animationname"), source.animation.duration)
    seconds = _duration(trigger)
    if not returns or clip is None or seconds is None or clip.root != root:
        return None
    return Stage(0, clip, seconds)


def stages(source: forza_animation.Source) -> tuple[Stage, ...]:
    """Extract DSF-compatible RearWing stages (speed, air-brake, or staged speed + air-brake)."""
    parts = [e for e in source.events if e.kind == "part" and e.attributes.get("name") == "RearWing"]
    if len(parts) != 1:
        return ()
    part = parts[0]
    default = part.attributes.get("defaultstate")
    states = {s.attributes.get("name"): s for s in part.children if s.kind == "state"}
    if default is None or default not in states or None in states or len(states) != len(part.children):
        return ()
    clips = _clip_index(source)
    rest = states[default]

    # 1. Reversible speed stage (kind 1), with optional staged air-brake (kind 0).
    speed_open = [t for t in rest.children if _conditions(t) == _SPEED_OPEN]
    if len(speed_open) == 1:
        trigger = speed_open[0]
        target = trigger.attributes.get("target")
        if target in states and target != default:
            speed_close = [
                t
                for t in states[target].children
                if t.attributes.get("target") == default and _conditions(t) == _SPEED_CLOSE
            ]
            clip = _valid_clip(clips, trigger.attributes.get("animationname"), source.animation.duration)
            seconds = _duration(trigger)
            if len(speed_close) == 1 and clip is not None and seconds is not None:
                down_clip = _valid_clip(
                    clips, speed_close[0].attributes.get("animationname"), source.animation.duration
                )
                if down_clip is not None and down_clip != clip and down_clip.root == clip.root:
                    result = [Stage(1, clip, seconds)]
                    brake = _staged_brake(source, states, clips, default, target, clip.root)
                    if brake is not None:
                        result.append(brake)
                    return tuple(result)

    # 2. Pure speed-gated air-brake (kind 0 only, matching vanilla 224).
    brake_open = [t for t in rest.children if _conditions(t) == _BRAKE_OPEN]
    if len(brake_open) == 1 and len(rest.children) == 1:
        trigger = brake_open[0]
        target = trigger.attributes.get("target")
        if target in states and target != default:
            returns = [_conditions(t) for t in states[target].children if t.attributes.get("target") == default]
            clip = _valid_clip(clips, trigger.attributes.get("animationname"), source.animation.duration)
            seconds = _duration(trigger)
            if frozenset({_BRAKE_RELEASE}) in returns and clip is not None and seconds is not None:
                return (Stage(0, clip, seconds),)
    return ()


def opening(source: forza_animation.Source) -> forza_animation.Clip | None:
    """First active-aero stage clip, if any."""
    found = stages(source)
    return found[0].clip if found else None


def _timing(track: panel_animation.Track) -> Timing | None:
    seconds = track.translation[-1].time
    ticks = round(seconds * _TICKS)
    if ticks <= 0 or seconds != track.rotation[-1].time or float(np.float32(ticks / _TICKS)) != seconds:
        return None
    return Timing(ticks, track.tail)


def _controller(data: bytes) -> dict[int, Timing] | None:
    """Native timings bound to the unique spoiler owner (role 124, or unique native
    non-124 aero record such as host 224 rec[3]), or empty dict on a trackless role-124 host."""
    h = upvh.parse(data)
    animation = panel_animation.read(data)
    spoiler = native_spoiler_record(h, animation)
    if spoiler is None:
        return None
    bound = animation.bindings.get(spoiler.index, range(0))
    if bound and spoiler.hinge < 0:
        return None
    timings: dict[int, Timing] = {}
    for index in bound:
        track = animation.tracks[index]
        if track.kind not in (0, 1) or track.kind in timings:
            return None
        timing = _timing(track)
        if timing is None:
            return None
        timings[track.kind] = timing
    return timings


def _section_points(sec) -> np.ndarray:
    """Carbin-metre vertex coordinates referenced by the finest positive LOD (or LOD 0)."""
    pos_lods = sorted({sub.lod for sub in sec.subsections if sub.lod > 0 and len(sub.tri_array())})
    if pos_lods:
        lod = pos_lods[0]
        pool = sec.lod_vertices
        tris = [sub.tri_array() for sub in sec.subsections if sub.lod == lod and len(sub.tri_array())]
    else:
        pool = getattr(sec, "lod0_vertices", None) or sec.lod_vertices
        tris = [sub.tri_array() for sub in sec.subsections if sub.lod == 0 and len(sub.tri_array())]
    if not pool or not tris:
        return np.empty((0, 3), dtype=np.float64)
    verts = carbin.pool_arrays(pool)[0]
    idx = np.unique(np.concatenate(tris))
    return verts[idx].astype(np.float64)


def _contact_score(wing_pts: np.ndarray, target_pts: np.ndarray) -> tuple[int, float]:
    """`(within_MOUNT_TOUCH_count, -min_distance_m)` matching damage mount rules."""
    if not len(wing_pts) or not len(target_pts):
        return (0, -math.inf)
    lo = wing_pts.min(axis=0) - MOUNT_TOUCH
    hi = wing_pts.max(axis=0) + MOUNT_TOUCH
    near = target_pts[((target_pts >= lo) & (target_pts <= hi)).all(axis=1)]
    if not len(near):
        return (0, -math.inf)
    # Exact 2 cm spatial hash (with 1e-6 cell margin so any pair with ||p - q|| <= MOUNT_TOUCH
    # always lands in the same or an adjacent cell without float-division boundary misses).
    inv_cell = 1.0 / (MOUNT_TOUCH * (1.0 + 1e-6))
    near_cells = np.floor(near * inv_cell).astype(np.int64)
    grid: dict[tuple[int, int, int], list[int]] = {}
    for idx, key in enumerate(map(tuple, near_cells.tolist())):
        grid.setdefault(key, []).append(idx)
    cell_pts = {k: near[idxs] for k, idxs in grid.items()}

    wing_cells = np.floor(wing_pts * inv_cell).astype(np.int64)
    wing_groups: dict[tuple[int, int, int], list[int]] = {}
    for idx, key in enumerate(map(tuple, wing_cells.tolist())):
        wing_groups.setdefault(key, []).append(idx)

    thresh2 = MOUNT_TOUCH * MOUNT_TOUCH
    hits = 0
    best2 = math.inf
    for (cx, cy, cz), w_idxs in wing_groups.items():
        cands = [
            cell_pts[nb]
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
            for dz in (-1, 0, 1)
            if (nb := (cx + dx, cy + dy, cz + dz)) in cell_pts
        ]
        if not cands:
            continue
        nbrs = cands[0] if len(cands) == 1 else np.vstack(cands)
        w_arr = wing_pts[w_idxs]
        step = max(1, 65536 // len(nbrs))
        for i in range(0, len(w_arr), step):
            diff = w_arr[i : i + step, None, :] - nbrs[None, :, :]
            d2 = np.einsum("ijk,ijk->ij", diff, diff).min(axis=1)
            hits += int((d2 <= thresh2).sum())
            best2 = min(best2, float(d2.min()))
    return (hits, -math.sqrt(best2)) if hits else (0, -math.inf)


def _mount_role(body, wing_sections: frozenset[str], donor: bytes) -> int | None:
    """Choose boot (role 5) vs chassis (role 38) from Forza MOUNT_TOUCH (2 cm) contact."""
    wing_arrs = [_section_points(s) for s in body if s.name in wing_sections]
    wing_arrs = [a for a in wing_arrs if len(a)]
    trunk_arrs = [_section_points(s) for s in body if s.name not in wing_sections and s.name.casefold() == "trunk"]
    trunk_arrs = [a for a in trunk_arrs if len(a)]
    body_arrs = [_section_points(s) for s in body if s.name not in wing_sections and s.name.casefold() == "body"]
    body_arrs = [a for a in body_arrs if len(a)]
    if wing_arrs and trunk_arrs and has_structural_owner(donor, 5):
        wing_pts = np.vstack(wing_arrs)
        trunk_score = _contact_score(wing_pts, np.vstack(trunk_arrs))
        body_score = _contact_score(wing_pts, np.vstack(body_arrs)) if body_arrs else (0, -math.inf)
        if trunk_score[0] > 0 and trunk_score > body_score:
            return 5
    return 38 if has_structural_owner(donor, 38) else None


def _wing_owner(donor: bytes, body, wing_sections: frozenset[str]) -> tuple[int, dict[int, Timing]] | None:
    """Resolve `(owner_role, native_timings)` for a RearWing assembly on `donor`.

    - Unique role-124 with an eligible boot (5) or chassis (38) parent, or unique
      native non-124 aero record (e.g. host 224 rec[3]) -> `owner_role=124`
      (rejecting invalid/unrelated track bindings on that record).
    - Multiple role-124 records (e.g. host 217), or an animated role-124 record on
      an ineligible parent -> rejected (`None`).
    - No spoiler record (101 trackless no-124 hosts), or a unique trackless role-124
      record parented under an ineligible role such as rear bumper role 36 (hosts
      163, 181, 244, 265) -> structural owner (`role=5` boot or `role=38` chassis)
      derived from Forza `MOUNT_TOUCH` contact, preserving the donor's role-124 as
      a stationary damage record.
    """
    h = upvh.parse(donor)
    anim = panel_animation.read(donor)
    spoiler = native_spoiler_record(h, anim)
    if spoiler is not None:
        timings = _controller(donor)
        return (124, timings) if timings is not None else None
    r124 = [r for r in h.records if r.type == 1 and r.role == 124]
    if len(r124) > 1 or (len(r124) == 1 and anim.bindings.get(r124[0].index)):
        return None
    # Reject ambiguous hosts with multiple non-124 kind-0/1 aero records.
    if (
        sum(
            1
            for r in h.records
            if r.type == 1 and (b := anim.bindings.get(r.index)) and all(anim.tracks[i].kind in (0, 1) for i in b)
        )
        > 1
    ):
        return None
    role = _mount_role(body, wing_sections, donor)
    return (role, {}) if role is not None else None


def _bone_path(model, mesh: str) -> tuple[str, ...]:
    parts = tuple(model.meshes[mesh].split("|"))
    return parts[:-1] if len(parts) >= 2 else parts


def _root_ancestor(model, meshes) -> str | None:
    """Unique drawn mesh whose bone path is a strict prefix of every other drawn wing mesh."""
    paths = {m: _bone_path(model, m) for m in meshes}
    if len(paths) < 2:
        return None
    roots = [
        m
        for m, bp in paths.items()
        if all(len(bp) < len(other) and other[: len(bp)] == bp for om, other in paths.items() if om != m)
    ]
    return roots[0] if len(roots) == 1 else None


def _varies(curve) -> bool:
    return bool(np.any(curve.controls != curve.controls[0]))


def _pivots(source: forza_animation.Source, root: str, body) -> dict[str, tuple[str, np.ndarray]]:
    """Resolve every drawn non-damage mesh under root to its carbin section and bind pivot."""
    model = source.models[root]
    tracks = source.animation.groups[root]
    draws = [d for d in forza_animation.draws(model, body) if not d.mesh.casefold().startswith("damage_")]
    if not draws:
        return {}
    owners: dict[str, int] = {}
    for draw in draws:
        prev = owners.setdefault(draw.mesh, draw.section_index)
        if prev != draw.section_index:
            return {}
    if len(set(owners.values())) != len(owners):
        return {}
    world = model.world()
    result: dict[str, tuple[str, np.ndarray]] = {}
    for mesh, index in owners.items():
        path = model.meshes[mesh].split("|")
        if any(_varies(tracks[name].scale) for name in path):
            return {}
        pivot_bone = path[-2] if len(path) >= 2 else mesh
        pivot = (model.basis @ world[pivot_bone])[:3, 3]
        result[mesh] = (body[index].name, pivot)
    return result


def _rotvec(matrix: np.ndarray) -> np.ndarray | None:
    """Exact singularity-free 3D DSF rotation vector log(A R A) via Shepperd's method."""
    rotation = matrix[:3, :3]
    if np.max(np.abs(rotation.T @ rotation - np.eye(3))) > _ORTHO_TOL or float(np.linalg.det(rotation)) <= 0:
        return None
    r = _AXES @ rotation @ _AXES
    tr = float(r[0, 0] + r[1, 1] + r[2, 2])
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w, x, y, z = 0.25 * s, (r[2, 1] - r[1, 2]) / s, (r[0, 2] - r[2, 0]) / s, (r[1, 0] - r[0, 1]) / s
    elif r[0, 0] > r[1, 1] and r[0, 0] > r[2, 2]:
        s = math.sqrt(1.0 + r[0, 0] - r[1, 1] - r[2, 2]) * 2.0
        w, x, y, z = (r[2, 1] - r[1, 2]) / s, 0.25 * s, (r[0, 1] + r[1, 0]) / s, (r[0, 2] + r[2, 0]) / s
    elif r[1, 1] > r[2, 2]:
        s = math.sqrt(1.0 + r[1, 1] - r[0, 0] - r[2, 2]) * 2.0
        w, x, y, z = (r[0, 2] - r[2, 0]) / s, (r[0, 1] + r[1, 0]) / s, 0.25 * s, (r[1, 2] + r[2, 1]) / s
    else:
        s = math.sqrt(1.0 + r[2, 2] - r[0, 0] - r[1, 1]) * 2.0
        w, x, y, z = (r[1, 0] - r[0, 1]) / s, (r[0, 2] + r[2, 0]) / s, (r[1, 2] + r[2, 1]) / s, 0.25 * s
    if w < 0.0:
        x, y, z, w = -x, -y, -z, -w
    v = np.array([x, y, z], dtype=float)
    vn = float(np.linalg.norm(v))
    if vn < 1e-12:
        return np.zeros(3)
    return (v / vn) * (2.0 * math.atan2(vn, w))


def _align_rotvec(prev: np.ndarray, cur: np.ndarray) -> np.ndarray:
    """Keep consecutive SO(3) rotation vectors on a continuous branch near pi without drifting."""
    angle = float(np.linalg.norm(cur))
    if angle < 1e-12:
        return cur
    alt = (cur / angle) * (angle - 2.0 * math.pi)
    return alt if float(np.linalg.norm(alt - prev)) < float(np.linalg.norm(cur - prev)) else cur


def _sample_track(
    source: forza_animation.Source,
    stage: Stage,
    timing: Timing,
    mesh: str,
    pivot: np.ndarray,
    *,
    rest_identity: bool = False,
    parent_mesh: str | None = None,
) -> panel_animation.Track | None:
    translations, rotations = [], []
    prev_rv = np.zeros(3)
    for i in range(timing.ticks + 1):
        if i == 0 and rest_identity:
            # The carbin's parked geometry is already identity. Writing exact
            # identity at t=0 ensures Driver.exe 0089A7EC sets state[+0x84] = 1
            # when closing finishes, even when GR2 B-spline quantization has a
            # small residual at clip start.
            translations.append(panel_animation.Key(0.0, 0.0, 0.0, 0.0))
            rotations.append(panel_animation.Key(0.0, 0.0, 0.0, 0.0))
            continue
        sampled = source.sample(stage.clip, i / timing.ticks)
        matrix = sampled[mesh]
        if parent_mesh is not None:
            parent = sampled[parent_mesh]
            if not np.isfinite(parent).all() or _rotvec(parent) is None:
                return None
            # Exact rigid inverse M_parent(t_i)^-1 @ M_child(t_i) so DSF's nested
            # transform stack (008A3EB5: M_parent @ M_rel) reproduces M_child.
            rp = parent[:3, :3]
            inv_parent = np.eye(4)
            inv_parent[:3, :3] = rp.T
            inv_parent[:3, 3] = -(rp.T @ parent[:3, 3])
            matrix = inv_parent @ matrix
        if not np.isfinite(matrix).all() or (rv := _rotvec(matrix)) is None:
            return None
        rv = _align_rotvec(prev_rv, rv)
        prev_rv = rv
        # P M P^-1 evaluated at the placed pivot, minus the pivot.
        # Translation of P cancels; P negates x and z.
        dx, dy, dz = matrix[:3, :3] @ pivot + matrix[:3, 3] - pivot
        time = i / _TICKS
        translations.append(panel_animation.Key(-dx, dy, -dz, time))
        rotations.append(panel_animation.Key(float(rv[0]), float(rv[1]), float(rv[2]), time))
    return panel_animation.Track(stage.kind, tuple(translations), tuple(rotations), timing.tail)


def popup_stage(source: forza_animation.Source) -> Stage | None:
    """Extract a DSF-compatible pop-up / hidden headlamp stage from CarAnimationEvents."""
    parts = [
        e for e in source.events if e.kind == "part" and (e.attributes.get("name") or "").casefold() == "headlight"
    ]
    if len(parts) != 1:
        return None
    part = parts[0]
    default = part.attributes.get("defaultstate")
    states = {s.attributes.get("name"): s for s in part.children if s.kind == "state"}
    if default is None or default not in states or None in states or len(states) != len(part.children):
        return None
    clips = _clip_index(source)
    rest = states[default]
    openers = [t for t in rest.children if _conditions(t) == _HEADLIGHT_OPEN]
    if len(openers) != 1:
        return None
    trigger = openers[0]
    target = trigger.attributes.get("target")
    if target not in states or target == default:
        return None
    closers = [
        t
        for t in states[target].children
        if t.attributes.get("target") == default and _conditions(t) == _HEADLIGHT_CLOSE
    ]
    if len(closers) != 1:
        return None
    open_clip = _valid_clip(clips, trigger.attributes.get("animationname"), source.animation.duration)
    seconds = _duration(trigger)
    if open_clip is None or seconds is None:
        return None
    # On MAZ_RX7_97 the closing clip XML endtime (3.33 s) slightly exceeds the GR2
    # animation duration (3.266667 s). DSF plays the opening clip in reverse to close,
    # so only the opening clip's end must fit within animation.duration.
    close_clip = clips.get(closers[0].attributes.get("animationname"))
    if close_clip is None or close_clip == open_clip or close_clip.root != open_clip.root:
        return None
    if not 0 <= close_clip.start < close_clip.end:
        return None
    return Stage(panel_animation.POPUP_HEADLAMP, open_clip, seconds)


def popup_groups(source, body, place: Placement, donor: bytes) -> tuple[PanelGroup, ...]:
    """Rigid pop-up / hidden headlamp panel groups mounted as children of front structure (role 37)."""
    stage = popup_stage(source)
    if stage is None:
        return ()
    front = [r for r in upvh.parse(donor).records if r.type == 1 and r.role == 37]
    if len(front) != 1:
        return ()
    pivots = _pivots(source, stage.clip.root, body)
    if not pivots:
        return ()
    ticks = round(stage.duration * _TICKS)
    if ticks <= 0:
        return ()
    timing = Timing(ticks, _ZERO_TAIL)
    result = []
    for mesh, (section, pivot) in pivots.items():
        track = _sample_track(source, stage, timing, mesh, pivot, rest_identity=True)
        if track is None:
            return ()
        end_disp, end_rot = track.pose(track.translation[-1].time)
        if math.hypot(*end_disp) < 1e-4 and math.hypot(*end_rot) < 1e-3:
            return ()
        result.append(PanelGroup((section,), place.point(pivot), (track,), owner_role=37, reuse_owner=False))
    return tuple(result)


def rodrigues_matrix(rv: tuple[float, float, float]) -> np.ndarray:
    """Exact 3D rotation matrix matching Driver.exe 00514150..00514328."""
    angle = math.hypot(*rv)
    if angle == 0.0:
        return np.eye(3)
    ux, uy, uz = (c / angle for c in rv)
    s = math.sin(angle * 0.5)
    c = math.cos(angle * 0.5)
    x, y, z = ux * s, uy * s, uz * s
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * c), 2 * (x * z + y * c)],
            [2 * (x * y + z * c), 1 - 2 * (x * x + z * z), 2 * (y * z - x * c)],
            [2 * (x * z - y * c), 2 * (y * z + x * c), 1 - 2 * (x * x + y * y)],
        ]
    )


def popup_open_transforms(allocation) -> dict[str, np.ndarray]:
    """Map each bound pop-up headlamp section name to its 4x4 DSF vehicle-space open pose."""
    if allocation is None:
        return {}
    out: dict[str, np.ndarray] = {}
    for group in allocation.groups.values():
        track = next((t for t in group.tracks if t.kind == panel_animation.POPUP_HEADLAMP), None)
        if track is None:
            continue
        disp, rv = track.pose(track.translation[-1].time)
        rot = rodrigues_matrix(rv)
        pivot = np.array(group.pivot, dtype=float)
        mat = np.eye(4)
        mat[:3, :3] = rot
        mat[:3, 3] = pivot + np.array(disp, dtype=float) - rot @ pivot
        for name in group.sections:
            out[name] = mat
    return out


def groups(source, body, place: Placement, donor: bytes) -> tuple[PanelGroup, ...]:
    """Rigid active-aero panel groups on native spoiler hosts or structural (5/38) fallbacks."""
    plan = stages(source)
    if not plan:
        return ()
    pivots = _pivots(source, plan[0].clip.root, body)
    if not pivots:
        return ()
    wing_sections = frozenset(sec for sec, _ in pivots.values())
    owner_info = _wing_owner(donor, body, wing_sections)
    if owner_info is None:
        return ()
    owner_role, native = owner_info
    stage_timings: list[tuple[Stage, Timing]] = []
    for stage in plan:
        timing = native.get(stage.kind)
        if timing is None:
            ticks = round(stage.duration * _TICKS)
            if ticks <= 0:
                return ()
            timing = Timing(ticks, _ZERO_TAIL)
        stage_timings.append((stage, timing))
    # Reclaim the spoiler owner's own transform slot (Option B) when a multi-part
    # assembly on a role-124/native owner overflows 32 slots by exactly 1 (e.g.
    # POR_Panamera_10 8 meshes on host 206 max_slot=24 -> 24 + 7 = 31 < 32), leaving
    # all existing single-124 multi-part allocations that already fit byte-identical.
    root_mesh: str | None = None
    if owner_role == 124 and len(pivots) > 1:
        max_slot = max(r.slot for r in upvh.parse(donor).records)
        if max_slot + len(pivots) == 32:
            root_mesh = _root_ancestor(source.models[plan[0].clip.root], pivots)
    ordered = [root_mesh, *(m for m in pivots if m != root_mesh)] if root_mesh is not None else list(pivots)
    result = []
    for mesh in ordered:
        section, pivot = pivots[mesh]
        parent_mesh = root_mesh if (root_mesh is not None and mesh != root_mesh) else None
        tracks = []
        for stage, timing in stage_timings:
            track = _sample_track(source, stage, timing, mesh, pivot, parent_mesh=parent_mesh)
            if track is None:
                return ()
            tracks.append(track)
        if owner_role != 124:
            reuse_owner = False
        elif root_mesh is not None:
            reuse_owner = mesh == root_mesh
        else:
            reuse_owner = True
        result.append(
            PanelGroup((section,), place.point(pivot), tuple(tracks), owner_role=owner_role, reuse_owner=reuse_owner)
        )
    return tuple(result)


def _lod_subsections(sec, lod: int) -> list:
    return [sub for sub in sec.subsections if sub.lod == lod and len(carbin.sub_tri_array(sub))]


def _pair_lod_subsections(down_subs: list, up_subs: list) -> list[tuple] | None:
    """Match LOD subsections by exact order or unique (material, triangle count)."""
    if not down_subs or len(down_subs) != len(up_subs):
        return None
    if all(
        a.material == b.material and len(carbin.sub_tri_array(a)) == len(carbin.sub_tri_array(b))
        for a, b in zip(down_subs, up_subs, strict=True)
    ):
        return list(zip(down_subs, up_subs, strict=True))
    down_by_mat: dict[str, list] = {}
    up_by_mat: dict[str, list] = {}
    for sub in down_subs:
        down_by_mat.setdefault(sub.material, []).append(sub)
    for sub in up_subs:
        up_by_mat.setdefault(sub.material, []).append(sub)
    if set(down_by_mat) != set(up_by_mat):
        return None
    paired: list[tuple] = []
    for mat in sorted(down_by_mat):
        ds, us = down_by_mat[mat], up_by_mat[mat]
        if len(ds) != len(us):
            return None
        if len(ds) == 1:
            if len(carbin.sub_tri_array(ds[0])) != len(carbin.sub_tri_array(us[0])):
                return None
            paired.append((ds[0], us[0]))
            continue
        ds_sorted = sorted(ds, key=lambda s: len(carbin.sub_tri_array(s)))
        us_sorted = sorted(us, key=lambda s: len(carbin.sub_tri_array(s)))
        d_counts = [len(carbin.sub_tri_array(s)) for s in ds_sorted]
        u_counts = [len(carbin.sub_tri_array(s)) for s in us_sorted]
        if d_counts != u_counts or len(set(d_counts)) != len(d_counts):
            return None
        paired.extend(zip(ds_sorted, us_sorted, strict=True))
    return paired


def _uv0_quant_bound(sa, sb) -> float:
    """Upper bound on UV0 difference from carbin's uint16/65535 encoding and uv_transform."""
    if len(sa.uv_transform) >= 4 and len(sb.uv_transform) >= 4:
        return (
            math.hypot(sa.uv_transform[1], sa.uv_transform[3]) + math.hypot(sb.uv_transform[1], sb.uv_transform[3])
        ) / 65535.0
    return 1e-9


def _transformed_uv0(uv0: np.ndarray, uv_transform) -> np.ndarray:
    if len(uv_transform) >= 4:
        xo, xs, yo, ys = uv_transform[:4]
        return np.column_stack((uv0[:, 0] * xs + xo, uv0[:, 1] * ys + yo))
    return uv0


def _lod1_correspondence(down_sec, up_sec) -> tuple[np.ndarray, np.ndarray] | None:
    """Exact LOD-1 bijective vertex correspondence with matching materials and UV0."""
    paired = _pair_lod_subsections(_lod_subsections(down_sec, 1), _lod_subsections(up_sec, 1))
    if paired is None:
        return None
    pos_d, _, uv0_d, _, _ = carbin.pool_arrays(down_sec.lod_vertices)
    pos_u, _, uv0_u, _, _ = carbin.pool_arrays(up_sec.lod_vertices)
    vmap: dict[int, int] = {}
    for sa, sb in paired:
        ta = carbin.sub_tri_array(sa).ravel()
        tb = carbin.sub_tri_array(sb).ravel()
        uva = _transformed_uv0(uv0_d, sa.uv_transform)
        uvb = _transformed_uv0(uv0_u, sb.uv_transform)
        if float(np.linalg.norm(uva[ta] - uvb[tb], axis=1).max()) > _uv0_quant_bound(sa, sb):
            return None
        for ia, ib in zip(ta.tolist(), tb.tolist(), strict=True):
            prev = vmap.get(ia)
            if prev is None:
                vmap[ia] = ib
            elif prev != ib:
                return None
    if len(vmap) < 3 or len(set(vmap.values())) != len(vmap):
        return None
    ia_arr = np.fromiter(sorted(vmap), dtype=np.int64, count=len(vmap))
    ib_arr = np.fromiter((vmap[int(i)] for i in ia_arr), dtype=np.int64, count=len(vmap))
    return pos_d[ia_arr].astype(np.float64), pos_u[ib_arr].astype(np.float64)


def _solve_pure_hinge(
    p_down: np.ndarray, p_up: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Closed-form Kabsch SVD -> Mozzi-Chasles pure-hinge `(R, t_perp, pivot_forza, rv_dsf)`."""
    cp = p_down.mean(axis=0)
    cq = p_up.mean(axis=0)
    x = p_down - cp
    y = p_up - cq
    _, sv, _ = np.linalg.svd(x, full_matrices=False)
    if len(sv) < 2 or float(sv[1]) <= 1e-9:
        return None
    u, _, vt = np.linalg.svd(x.T @ y)
    det = float(np.linalg.det(vt.T @ u.T))
    rot = vt.T @ np.diag((1.0, 1.0, 1.0 if det >= 0.0 else -1.0)) @ u.T
    trans = cq - rot @ cp
    rv_dsf = _rotvec(rot)
    if rv_dsf is None:
        return None
    rv_forza = _AXES @ rv_dsf
    theta = float(np.linalg.norm(rv_forza))
    if not math.isfinite(theta) or theta <= panel_animation._MIN_ANGLE:
        return None
    axis = rv_forza / theta
    pitch = float(np.dot(axis, trans))
    t_perp = trans - pitch * axis
    cot_half = math.cos(theta * 0.5) / math.sin(theta * 0.5)
    p0 = 0.5 * (t_perp + cot_half * np.cross(axis, t_perp))
    pivot = p0 + axis * float(np.dot(axis, cp - p0))
    if not np.isfinite(pivot).all():
        return None
    return rot, t_perp, pivot, rv_dsf


def _position_quant_bound(down_sec, up_sec) -> float:
    """Sum of 16-bit carbin position quantization step norms `||step_down|| + ||step_up||`."""
    sd = getattr(down_sec.lod_vertices, "position_step", None)
    su = getattr(up_sec.lod_vertices, "position_step", None)
    if sd is not None and su is not None:
        return float(np.linalg.norm(sd) + np.linalg.norm(su))
    return 1e-9


def _bidir_max_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Exact bidirectional Hausdorff nearest-vertex distance between two (N, 3) point sets."""
    if not len(a) or not len(b):
        return math.inf
    min_a = np.full(len(a), math.inf, dtype=np.float64)
    min_b = np.full(len(b), math.inf, dtype=np.float64)
    step = max(1, 65536 // max(len(b), 1))
    for i in range(0, len(a), step):
        diff = a[i : i + step, None, :] - b[None, :, :]
        d2 = np.einsum("ijk,ijk->ij", diff, diff)
        min_a[i : i + step] = d2.min(axis=1)
        np.minimum(min_b, d2.min(axis=0), out=min_b)
    return math.sqrt(max(float(min_a.max()), float(min_b.max())))


def _lod_material_geometry(sec, lod: int) -> tuple[dict[str, int], dict[str, np.ndarray]]:
    pos = carbin.pool_arrays(sec.lod_vertices)[0]
    counts: dict[str, int] = {}
    idxs: dict[str, list[np.ndarray]] = {}
    for sub in _lod_subsections(sec, lod):
        tri = carbin.sub_tri_array(sub)
        counts[sub.material] = counts.get(sub.material, 0) + len(tri)
        idxs.setdefault(sub.material, []).append(np.unique(tri.ravel()))
    pts = {m: np.unique(pos[np.unique(np.concatenate(arrs))], axis=0) for m, arrs in idxs.items()}
    return counts, pts


def _verify_pure_hinge_all_lods(
    down_sec,
    up_sec,
    rot: np.ndarray,
    t_perp: np.ndarray,
    q_bound: float,
) -> bool:
    lods_d = sorted({sub.lod for sub in down_sec.subsections if sub.lod > 0 and len(carbin.sub_tri_array(sub))})
    lods_u = sorted({sub.lod for sub in up_sec.subsections if sub.lod > 0 and len(carbin.sub_tri_array(sub))})
    if lods_d != lods_u or 1 not in lods_d:
        return False
    for lod in lods_d:
        d_counts, d_pts = _lod_material_geometry(down_sec, lod)
        u_counts, u_pts = _lod_material_geometry(up_sec, lod)
        if d_counts != u_counts:
            return False
        for mat, pts_d in d_pts.items():
            if _bidir_max_distance(pts_d @ rot.T + t_perp, u_pts[mat]) > q_bound:
                return False
    return True


def popup_mesh_pair_groups(
    sections,
    body,
    place: Placement,
    donor: bytes,
    folder=None,
) -> tuple[PanelGroup, ...]:
    """Derive exact pure-hinge POPUP_HEADLAMP (0x4C48) groups from FM4 (<base>down, <base>up) pairs.

    Requires every paired section on the car to have exact LOD-1 topology, material,
    and UV0 bijection, a closed-form Kabsch + Mozzi-Chasles pure rotation (zero axial
    screw ambiguity), and every positive LOD (1..5) matching under that pure rotation
    within Forza's 16-bit carbin position quantization bound `||step_down|| + ||step_up||`.
    Returns `()` when any pair fails so the car falls back cleanly to `0x4C53` swap.
    """
    down_names, up_names = popup_swap_pairs(sections, body, folder)
    if not down_names or not up_names:
        return ()
    front = [r for r in upvh.parse(donor).records if r.type == 1 and r.role == 37]
    if len(front) != 1:
        return ()
    body_by_name = {s.name: s for s in body}
    up_by_base = {s.name[:-2].lower(): s for s in sections if s.name in up_names}
    result: list[PanelGroup] = []
    zero = panel_animation.Key(0.0, 0.0, 0.0, 0.0)
    for down_name in down_names:
        down_sec = body_by_name.get(down_name)
        up_sec = up_by_base.get(down_name[:-4].lower())
        if down_sec is None or up_sec is None or not down_sec.lod_vertices or not up_sec.lod_vertices:
            return ()
        corr = _lod1_correspondence(down_sec, up_sec)
        if corr is None:
            return ()
        p_down, p_up = corr
        solved = _solve_pure_hinge(p_down, p_up)
        if solved is None:
            return ()
        rot, t_perp, pivot, rv_dsf = solved
        q_bound = _position_quant_bound(down_sec, up_sec)
        if float(np.linalg.norm((p_down @ rot.T + t_perp) - p_up, axis=1).max()) > q_bound:
            return ()
        if not _verify_pure_hinge_all_lods(down_sec, up_sec, rot, t_perp, q_bound):
            return ()
        track = panel_animation.Track(
            panel_animation.POPUP_HEADLAMP,
            (zero, panel_animation.Key(0.0, 0.0, 0.0, _POPUP_PAIR_DURATION)),
            (zero, panel_animation.Key(float(rv_dsf[0]), float(rv_dsf[1]), float(rv_dsf[2]), _POPUP_PAIR_DURATION)),
            _ZERO_TAIL,
        )
        result.append(PanelGroup((down_sec.name,), place.point(pivot), (track,), owner_role=37, reuse_owner=False))
    return tuple(result)


def popup_swap_pairs(sections, body, folder=None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Paired (<base>down, <base>up) section names for static mesh-pair pop-up cars (FM4).

    FH1 cars with in-race headlight GR2 clips keep smooth POPUP_HEADLAMP playback.
    Requires an explicit `<base>down` in `body` beside `<base>up` in `sections`, both
    with positive-LOD geometry: preserves fixed `<base>` lamps (BMW_850CSi_96), includes
    paired pop-up glass (MIT_Starion_88), and skips orphan `<base>up` with no `<base>down`
    counterpart (ALF_Montreal_70, whose closed eyelids are fused into `body`).
    """
    if folder is not None:
        from dsfforza.convert.damage.host import headlight_articulated

        if headlight_articulated(folder) is True:
            return (), ()

    def _has_pos_lod_tris(sec) -> bool:
        return any(sub.lod > 0 and len(sub.tri_array()) for sub in sec.subsections)

    body_down = {
        s.name[:-4].lower(): s.name
        for s in body
        if s.name.lower().endswith("down") and len(s.name) > 4 and _has_pos_lod_tris(s)
    }
    if not body_down:
        return (), ()
    body_names = {s.name for s in body}
    down_out: list[str] = []
    up_out: list[str] = []
    seen_bases: set[str] = set()
    for sec in sections:
        if sec.name in body_names or not _has_pos_lod_tris(sec):
            continue
        m = re.fullmatch(r"(.+)up", sec.name, re.I)
        if not m:
            continue
        base = m.group(1).lower()
        down_name = body_down.get(base)
        if down_name is None or base in seen_bases:
            continue
        seen_bases.add(base)
        down_out.append(down_name)
        up_out.append(sec.name)
    if not down_out:
        return (), ()
    return tuple(sorted(down_out)), tuple(sorted(up_out))


def popup_swap_groups(down_names: tuple[str, ...], up_names: tuple[str, ...], donor: bytes) -> tuple[PanelGroup, ...]:
    """Bodyless hinge-less DOWN (vmask 0xFFFF) and UP (vmask 0x0000) swap groups under role 37."""
    if not down_names or not up_names:
        return ()
    front = [r for r in upvh.parse(donor).records if r.type == 1 and r.role == 37]
    if len(front) != 1:
        return ()
    # Minimal canonical 2-key identity descriptor tagged POPUP_SWAP (0x4C53).
    # Never played by 00876F20 (hinge == -1); read by dsfcars.asi [popup_lamps]
    # after 0087A8E0 to toggle DOWN/UP bits in the 64-bit render snapshot mask.
    zero0 = panel_animation.Key(0.0, 0.0, 0.0, 0.0)
    zero1 = panel_animation.Key(0.0, 0.0, 0.0, 1.0 / _TICKS)
    track = panel_animation.Track(panel_animation.POPUP_SWAP, (zero0, zero1), (zero0, zero1), _ZERO_TAIL)
    return (
        PanelGroup(
            down_names,
            (0.0, 0.0, 0.0),
            (track,),
            owner_role=37,
            reuse_owner=False,
            vmask=0xFFFF,
            needs_hinge=False,
        ),
        PanelGroup(
            up_names,
            (0.0, 0.0, 0.0),
            (track,),
            owner_role=37,
            reuse_owner=False,
            vmask=0x0000,
            needs_hinge=False,
        ),
    )


def popup_swap_sets(allocation) -> tuple[frozenset[str], frozenset[str]]:
    """(stowed_down_sections, raised_up_sections) bound as POPUP_SWAP groups."""
    if allocation is None:
        return frozenset(), frozenset()
    stowed: set[str] = set()
    raised: set[str] = set()
    for group in allocation.groups.values():
        if not any(t.kind == panel_animation.POPUP_SWAP for t in group.tracks):
            continue
        if group.vmask == 0:
            raised.update(group.sections)
        else:
            stowed.update(group.sections)
    return frozenset(stowed), frozenset(raised)


def all_groups(source, body, place: Placement, donor: bytes) -> tuple[PanelGroup, ...]:
    """Combined active-aero wing and pop-up headlamp panel groups."""
    return groups(source, body, place, donor) + popup_groups(source, body, place, donor)
