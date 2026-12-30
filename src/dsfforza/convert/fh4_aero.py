"""FH4 stock active rear wings and speed-gated air brakes from GSF + scene skeleton + GR2 clips.

See research/active-aero.md for the confirmed-static GSF state-machine rules,
multi-level skeleton composition, rake-pitch conjugation, and 761-car survey.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert import active_aero
from dsfforza.convert.damage.independent import PanelGroup
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import fh4_gsf, fh4_skeleton, panel_animation, upvh
from dsfforza.formats import forza_gr2 as gr

# Confirmed-static FH4 scene/*_skeleton.gr2 art-to-Forza basis B = diag(1, 1, -1, 1).
_SCALE_TOL = 1e-3
_ORIGIN_TOL = 1e-3
_EYE3 = np.eye(3).ravel()
_SECTION_PREFIX = "wing_fh4_"
_UNDECIDED_OWNER = -1


@dataclass(frozen=True)
class _StageClip:
    kind: int
    clip_name: str
    duration: float
    tracks: dict[str, gr.Track]
    basis: np.ndarray
    basis_inv: np.ndarray


@dataclass
class Fh4AeroPlan:
    """Prepared active-aero clips and affected skeleton bones for one FH4 archive."""

    stages: tuple[_StageClip, ...]
    skeleton: fh4_skeleton.Skeleton
    affected_bones: frozenset[str]
    bind_origins: dict[str, np.ndarray]  # bone name -> Forza-space (x, y, z)
    drawn_bones: set[str] = field(default_factory=set)
    has_trunk_clip: bool = False

    def sample(self, stage: _StageClip, phase: float) -> dict[str, np.ndarray]:
        """Bind-to-pose delta matrix M_forza(b, t) = B @ W(b, t) @ I_b @ B^-1 for every affected bone."""
        time = stage.duration * phase
        cache: dict[str, np.ndarray] = {}
        bones = self.skeleton.bones
        tracks = stage.tracks

        def world(name: str) -> np.ndarray:
            if name in cache:
                return cache[name]
            bone = bones[name]
            local = tracks[name].matrix(time) if name in tracks else bone.local
            mat = local if bone.parent is None else world(bone.parent) @ local
            cache[name] = mat
            return mat

        basis = stage.basis
        inv = stage.basis_inv
        return {name: basis @ world(name) @ bones[name].inverse_world @ inv for name in self.affected_bones}


def _find_member(archive, suffix: str, *, prefix: str = "") -> str | None:
    p = prefix.casefold()
    s = suffix.casefold()
    matches = [n for n in archive.namelist() if n.casefold().startswith(p) and n.casefold().endswith(s)]
    return matches[0] if len(matches) == 1 else None


def _read_clip(archive, clip_name: str) -> _StageClip | None:
    from dsfforza.convert.fh4 import ClipData

    member = _find_member(archive, f"animations/{clip_name}.gr2")
    if member is None:
        return None
    try:
        data = ClipData(archive.read(member))
        (anim_pos,) = data.refs(120)
        duration, _step = data.read(anim_pos + 8, "ff")
        if not math.isfinite(duration) or duration <= 0:
            return None
        tracks: dict[str, gr.Track] = {}
        for pos in data.refs(anim_pos + 20):
            for entry in data.array(pos + 20, 60):
                bone = data.name(entry)
                if bone in tracks:
                    return None
                tracks[bone] = gr.Track(
                    *(gr._curve(data, data.ptr(entry + off), dim) for off, dim in ((20, 4), (36, 3), (52, 9)))
                )
        basis = data.basis()
        basis_inv = np.linalg.inv(basis)
    except (ValueError, IndexError, KeyError, struct.error, np.linalg.LinAlgError):
        return None
    return _StageClip(0, clip_name, float(duration), tracks, basis, basis_inv)


def _moving_bones(stage: _StageClip, skeleton: fh4_skeleton.Skeleton) -> set[str] | None:
    """Return bones in skeleton with non-constant motion; None if any curve has non-unit scale."""
    moving: set[str] = set()
    for bone_name, track in stage.tracks.items():
        if bone_name not in skeleton.bones:
            continue
        if (
            np.any(track.position.controls != track.position.controls[0])
            or np.any(track.orientation.controls != track.orientation.controls[0])
            or np.any(track.scale.controls != track.scale.controls[0])
        ):
            if float(np.max(np.abs(track.scale.controls - _EYE3))) > _SCALE_TOL:
                return None
            moving.add(bone_name)
    return moving


def _ancestors_unit_scale(stage: _StageClip, skeleton: fh4_skeleton.Skeleton, bones: set[str]) -> bool:
    checked: set[str] = set()
    for name in bones:
        cur: str | None = name
        while cur is not None and cur not in checked:
            checked.add(cur)
            track = stage.tracks.get(cur)
            if track is not None and float(np.max(np.abs(track.scale.controls - _EYE3))) > _SCALE_TOL:
                return False
            cur = skeleton.bones[cur].parent
    return True


def prepare(archive) -> Fh4AeroPlan | None:
    """Inspect the archive's GSF, skeleton, and selected active-aero GR2 clips."""
    gsf_stages = fh4_gsf.read_aero_stages(archive)
    if not gsf_stages:
        return None
    skel_member = _find_member(archive, "_skeleton.gr2", prefix="scene/")
    if skel_member is None:
        return None
    try:
        skeleton = fh4_skeleton.read_skeleton(archive.read(skel_member))
    except (ValueError, struct.error):
        return None

    loaded: list[_StageClip] = []
    moving: set[str] = set()
    for stage in gsf_stages:
        clip = _read_clip(archive, stage.clip)
        if clip is None or not np.array_equal(clip.basis, skeleton.basis):
            return None
        found = _moving_bones(clip, skeleton)
        if found is None or not found:
            return None
        moving.update(found)
        loaded.append(_StageClip(stage.kind, clip.clip_name, clip.duration, clip.tracks, clip.basis, clip.basis_inv))

    if not moving:
        return None

    # Expand moving bones to include all skeleton descendants so rigid attachments
    # parented under a moving wing bone move with the assembly.
    affected = set(moving)
    changed = True
    while changed:
        changed = False
        for name, bone in skeleton.bones.items():
            if name not in affected and bone.parent in affected:
                affected.add(name)
                changed = True

    if any(not _ancestors_unit_scale(clip, skeleton, affected) for clip in loaded):
        return None

    bind_origins: dict[str, np.ndarray] = {}
    for name in affected:
        bone = skeleton.bones[name]
        world = skeleton.basis @ (bone.parent_world @ bone.local)
        bind_origins[name] = world[:3, 3].copy()

    # Reject front-only active aero assemblies (e.g. ALF_Giulia_16, TOY_SupraRZ_98)
    # whose moving bone origins all lie forward of the car centre (Forza z < 0).
    if all(bind_origins[name][2] < 0.0 for name in moving):
        return None

    has_trunk_clip = _find_member(archive, "animations/trunk_open.gr2") is not None
    return Fh4AeroPlan(tuple(loaded), skeleton, frozenset(affected), bind_origins, has_trunk_clip=has_trunk_clip)


def section_for_bone(plan: Fh4AeroPlan | None, model, mesh) -> str | None:
    """Exterior-only wing section routing for rigid meshes bound to an affected aero bone."""
    if plan is None or getattr(mesh, "skinning_elements_count", 0) != 0:
        return None
    skel = getattr(model, "skeleton", None)
    if skel is None or not 0 <= mesh.bone_index < len(skel.bones):
        return None
    bone = skel.bones[mesh.bone_index]
    if bone.name not in plan.affected_bones:
        return None
    x, y, z, _ = bone.transform[3]
    origin = np.array((x, y, -z), dtype=float)
    if float(np.linalg.norm(origin - plan.bind_origins[bone.name])) > _ORIGIN_TOL:
        return None
    plan.drawn_bones.add(bone.name)
    return _SECTION_PREFIX + bone.name


def _rake_matrices(rake_pose: tuple[float, float, float] | None) -> tuple[np.ndarray, np.ndarray] | None:
    if rake_pose is None or abs(rake_pose[2]) <= 1e-6:
        return None
    y_pivot, mid_z, theta = rake_pose
    c, s = math.cos(theta), math.sin(theta)
    rot = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]], dtype=float)
    origin = np.array([0.0, y_pivot, mid_z], dtype=float)
    p = np.eye(4)
    p[:3, :3] = rot
    p[:3, 3] = origin - rot @ origin
    p_inv = np.eye(4)
    p_inv[:3, :3] = rot.T
    p_inv[:3, 3] = origin - rot.T @ origin
    return p, p_inv


def _root_ancestor(skeleton: fh4_skeleton.Skeleton, bones: list[str]) -> str | None:
    """Unique drawn bone that is a strict skeleton ancestor of every other drawn bone."""
    if len(bones) < 2:
        return None

    def ancestors(name: str) -> set[str]:
        seen: set[str] = set()
        cur = skeleton.bones[name].parent
        while cur is not None:
            seen.add(cur)
            cur = skeleton.bones[cur].parent
        return seen

    anc = {b: ancestors(b) for b in bones}
    roots = [b for b in bones if all(b in anc[other] for other in bones if other != b)]
    return roots[0] if len(roots) == 1 else None


def _sample_track(
    plan: Fh4AeroPlan,
    stage: _StageClip,
    timing: active_aero.Timing,
    bone: str,
    pivot: np.ndarray,
    rake: tuple[np.ndarray, np.ndarray] | None,
    *,
    parent_bone: str | None = None,
) -> panel_animation.Track | None:
    translations = []
    rotations = []
    prev_rv = np.zeros(3)
    for i in range(timing.ticks + 1):
        sampled = plan.sample(stage, i / timing.ticks)
        matrix = sampled[bone]
        if rake is not None:
            matrix = rake[0] @ matrix @ rake[1]
        if parent_bone is not None:
            parent = sampled[parent_bone]
            if rake is not None:
                parent = rake[0] @ parent @ rake[1]
            if not np.isfinite(parent).all() or active_aero._rotvec(parent) is None:
                return None
            rp = parent[:3, :3]
            inv_parent = np.eye(4)
            inv_parent[:3, :3] = rp.T
            inv_parent[:3, 3] = -(rp.T @ parent[:3, 3])
            matrix = inv_parent @ matrix
        if not np.isfinite(matrix).all() or (rv := active_aero._rotvec(matrix)) is None:
            return None
        rv = active_aero._align_rotvec(prev_rv, rv)
        prev_rv = rv
        dx, dy, dz = matrix[:3, :3] @ pivot + matrix[:3, 3] - pivot
        time = i / active_aero._TICKS
        translations.append(panel_animation.Key(-dx, dy, -dz, time))
        rotations.append(panel_animation.Key(float(rv[0]), float(rv[1]), float(rv[2]), time))
    return panel_animation.Track(stage.kind, tuple(translations), tuple(rotations), timing.tail)


def _has_ancestor(skeleton: fh4_skeleton.Skeleton, bone: str, target_low: str) -> bool:
    seen: set[str] = set()
    cur = skeleton.bones[bone].parent if bone in skeleton.bones else None
    while cur is not None and cur not in seen:
        seen.add(cur)
        if cur.casefold() == target_low:
            return True
        cur = skeleton.bones[cur].parent if cur in skeleton.bones else None
    return False


def _skeleton_mount_role(plan: Fh4AeroPlan, drawn: list[str], body, donor: bytes) -> int | None:
    """Resolve structural boot (5) vs chassis (38) owner from `_skeleton.gr2` ancestry.

    - Any moving/drawn wing bone descending from `boneTrunk` on a car with a `trunk`
      section -> boot (5) if the donor has role 5, else chassis (38).
    - Moving/drawn wing bones descending from root on a car whose trunk is explicitly
      boned (`boneTrunk`) or animated (`trunk_open.gr2`) -> chassis (38).
    - Un-boned and un-animated trunk -> `_UNDECIDED_OWNER` (fall back to MOUNT_TOUCH).
    """
    from dsfforza.convert.damage.independent import has_structural_owner

    has_trunk_sec = any(s.name.casefold() == "trunk" for s in body)
    if has_trunk_sec and any(_has_ancestor(plan.skeleton, b, "bonetrunk") for b in drawn):
        if has_structural_owner(donor, 5):
            return 5
        return 38 if has_structural_owner(donor, 38) else None
    has_bone_trunk = any(name.casefold() == "bonetrunk" for name in plan.skeleton.bones)
    if has_bone_trunk or plan.has_trunk_clip:
        return 38 if has_structural_owner(donor, 38) else None
    return _UNDECIDED_OWNER


def _wing_owner(
    plan: Fh4AeroPlan, drawn: list[str], donor: bytes, body, wing_sections: frozenset[str]
) -> tuple[int, dict[int, active_aero.Timing]] | None:
    """Resolve `(owner_role, native_timings)` using `_skeleton.gr2` ancestry before MOUNT_TOUCH."""
    from dsfforza.convert.damage.independent import native_spoiler_record

    h = upvh.parse(donor)
    anim = panel_animation.read(donor)
    if native_spoiler_record(h, anim) is not None:
        timings = active_aero._controller(donor)
        return (124, timings) if timings is not None else None
    r124 = [r for r in h.records if r.type == 1 and r.role == 124]
    if len(r124) > 1 or (len(r124) == 1 and anim.bindings.get(r124[0].index)):
        return None
    if (
        sum(
            1
            for r in h.records
            if r.type == 1 and (b := anim.bindings.get(r.index)) and all(anim.tracks[i].kind in (0, 1) for i in b)
        )
        > 1
    ):
        return None
    role = _skeleton_mount_role(plan, drawn, body, donor)
    if role == _UNDECIDED_OWNER:
        role = active_aero._mount_role(body, wing_sections, donor)
    return (role, {}) if role is not None else None


def groups(
    plan: Fh4AeroPlan | None,
    rake_pose: tuple[float, float, float] | None,
    body,
    place: Placement,
    donor: bytes,
) -> tuple[PanelGroup, ...]:
    """Build rigid DSF active-aero PanelGroups for all drawn FH4 wing bones."""
    if plan is None or not plan.drawn_bones:
        return ()
    body_names = {s.name for s in body}
    drawn = sorted(b for b in plan.drawn_bones if (_SECTION_PREFIX + b) in body_names)
    if not drawn:
        return ()
    wing_sections = frozenset(_SECTION_PREFIX + b for b in drawn)
    owner_info = _wing_owner(plan, drawn, donor, body, wing_sections)
    if owner_info is None:
        return ()
    owner_role, native = owner_info

    stage_timings: list[tuple[_StageClip, active_aero.Timing]] = []
    for stage in plan.stages:
        timing = native.get(stage.kind)
        if timing is None:
            ticks = round(stage.duration * active_aero._TICKS)
            if ticks <= 0:
                return ()
            timing = active_aero.Timing(ticks, active_aero._ZERO_TAIL)
        stage_timings.append((stage, timing))

    # Option B slot reclamation (matching active_aero.groups): reclaim the role-124
    # owner's slot when a hierarchical multi-part assembly overflows 32 slots by 1.
    root_bone: str | None = None
    if owner_role == 124 and len(drawn) > 1:
        max_slot = max(r.slot for r in upvh.parse(donor).records)
        if max_slot + len(drawn) == 32:
            root_bone = _root_ancestor(plan.skeleton, drawn)

    ordered = [root_bone, *(b for b in drawn if b != root_bone)] if root_bone is not None else drawn
    rake = _rake_matrices(rake_pose)
    result = []
    for bone in ordered:
        pivot = plan.bind_origins[bone]
        if rake is not None:
            pivot = rake[0][:3, :3] @ pivot + rake[0][:3, 3]
        parent_bone = root_bone if (root_bone is not None and bone != root_bone) else None
        tracks = []
        for stage, timing in stage_timings:
            track = _sample_track(plan, stage, timing, bone, pivot, rake, parent_bone=parent_bone)
            if track is None:
                return ()
            tracks.append(track)
        if owner_role != 124:
            reuse_owner = False
        elif root_bone is not None:
            reuse_owner = bone == root_bone
        else:
            reuse_owner = True
        result.append(
            PanelGroup(
                (_SECTION_PREFIX + bone,),
                place.point(tuple(pivot.tolist())),
                tuple(tracks),
                owner_role=owner_role,
                reuse_owner=reuse_owner,
            )
        )
    return tuple(result)
