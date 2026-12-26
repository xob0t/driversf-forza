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

    - Unique role-124 or unique native non-124 aero record (e.g. host 224 rec[3]) ->
      `owner_role=124` (rejecting invalid/unrelated track bindings on that record).
    - Multiple role-124 records (e.g. host 217) -> rejected (`None`).
    - No spoiler record (101 trackless no-124 hosts) -> structural owner (`role=5`
      boot or `role=38` chassis) derived from Forza `MOUNT_TOUCH` contact.
    """
    h = upvh.parse(donor)
    anim = panel_animation.read(donor)
    spoiler = native_spoiler_record(h, anim)
    if spoiler is not None:
        timings = _controller(donor)
        return (124, timings) if timings is not None else None
    if any(r.type == 1 and r.role == 124 for r in h.records):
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
