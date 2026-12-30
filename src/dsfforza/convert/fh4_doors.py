"""FH4 door ownership and single-axis door hinges. See research/fh4-doors.md and fh4-glass.md."""

from __future__ import annotations

import contextlib
import functools
import io
import math
import struct
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

import numpy as np

from dsfforza.convert import fh4_glass
from dsfforza.formats import fh4_skeleton, upvh

# UPVH front-door roles: 31 is +x (LF in DSF), 32 is -x (RF in DSF).
# Keep DOOR_ROLES front-only until hierarchy_gen claims proved rear doors too
# (otherwise <0.05 m^2 rear-door components would fall into chassis_pts).
DOOR_ROLES = (("boneDoorLF", 31), ("boneDoorRF", 32))
# Rear doors on vanilla 266 (UPVH records 70 and 66): 54 is +x (LR), 55 is -x (RR).
REAR_DOOR_ROLES = (("boneDoorLR", 54), ("boneDoorRR", 55))
ALL_DOOR_ROLES = DOOR_ROLES + REAR_DOOR_ROLES
# Lid roles on vanilla 266 (UPVH records 59 and 68): 4 is bonnet, 5 is boot/tailgate.
LID_ROLES = (("hood", 4), ("trunk", 5))
# Mirror child bones below boneDoorLF/RF route to mirrorL (40) / mirrorR (41),
# falling back to doorLF (31) / doorRF (32) -> chassis (38) when mirror role is absent.
MIRROR_BONE_ROLES = (("boneMirrorL", 40), ("boneMirrorR", 41))
MIRROR_FALLBACK_DOOR = {"boneMirrorL": "boneDoorLF", "boneMirrorR": "boneDoorRF"}
_LID_ROLE_SET = frozenset(role for _, role in LID_ROLES)
_CANONICAL_DOOR_BONES = {bone.casefold(): bone for bone, _ in ALL_DOOR_ROLES}
# Alias retained for host_select._fh4_rear_doors.
REAR_GLASS_ROLES = dict(REAR_DOOR_ROLES)
DOOR_PARTS = (("LF", "doorlf"), ("RF", "doorrf"), ("LR", "doorlr"), ("RR", "doorrr"))
_DOOR_PART_BONES = {part: "boneDoor" + side for side, part in DOOR_PARTS}
_AXLE_BONE_SETS = (
    frozenset(("boneDoorLF", "boneDoorRF")),
    frozenset(("boneDoorLR", "boneDoorRR")),
)
# Symmetry-plane x signs for side doors: Forza model space uses -x left / +x right,
# while DSF car space uses +x left / -x right (research/hosts.md #1394, #1402).
_DOOR_FORZA_SIGN = {
    "boneDoorLF": -1.0,
    "boneDoorRF": 1.0,
    "boneDoorLR": -1.0,
    "boneDoorRR": 1.0,
}
_DOOR_PARTNER = {
    "boneDoorLF": "boneDoorRF",
    "boneDoorRF": "boneDoorLF",
    "boneDoorLR": "boneDoorRR",
    "boneDoorRR": "boneDoorLR",
}
_FRONT_BONE_PARTNER_ROLE = {"boneDoorLF": 32, "boneDoorRF": 31}
_REAR_FORZA_SIGN = {"boneDoorLR": -1.0, "boneDoorRR": 1.0}
_REAR_DSF_SIGN = {54: 1.0, 55: -1.0}
_REAR_ROLE_BONE = {role: bone for bone, role in REAR_DOOR_ROLES}
_INVALID_UPVH_INFO = (b"", 0, 0, None)

# Kinematic gates across all 759 FH4 stock player cars (research/fh4-doors.md,
# research/hierarchy.md):
# - Pure-translation lift-off lids (63 hoods, 45 trunks) and sliding doors
#   (VW_94_IDR_18 0.0 deg, GMC_Vandura_83 RR 1.1 deg) all have net rotation <= 1.1 deg,
#   while every genuinely rotating hood (>= 18.4 deg), trunk (>= 23.2 deg), and door
#   (>= 37.3 deg) sits above the empty [1.1 deg, 18.4 deg) chasm.
# - All valid orthogonal rotations have max |R^T R - I| <= 0.00351 (< 1e-2).
MIN_SCREW_SWING_DEG = 15.0
MAX_ORTHO_ERR = 1e-2


@dataclass(frozen=True, slots=True)
class DoorHinge:
    """Rigid door hinge in Forza model space (pitched with body rake)."""

    pivot: tuple[float, float, float]
    axis: tuple[float, float, float]


@functools.lru_cache(maxsize=1)
def _carscene_reader():
    from dsfforza.convert import fh4

    return fh4.reader()


def _rear_axle_z(archive) -> float | None:
    """Rearmost wheel-hub Z in Forza model space (+z rear) from the archive's CarScene."""
    if archive is None or not hasattr(archive, "namelist"):
        return None
    matches = [
        name for name in archive.namelist() if "/" not in name and "\\" not in name and name.lower().endswith(".carbin")
    ]
    if len(matches) != 1:
        return None
    from dsfforza.convert import fh4

    try:
        with contextlib.redirect_stdout(io.StringIO()):
            scene = fh4.scene_file(_carscene_reader(), archive, Path(matches[0]).stem)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, EOFError, struct.error, OSError):
        return None
    models = getattr(getattr(scene, "part_wheels", None), "models", None) or ()
    hub_zs = [-m.transform[3][2] for m in models]
    return max(hub_zs) if hub_zs else None


def _rear_mesh_on_side(side: str, rows) -> bool:
    """True when decoded Doors meshes stay strictly on their side of the x=0 symmetry plane.

    Across all 759 FH4 stock cars (113 rear-bone cars, research/hosts.md #1394):
    - All 215 side rear doors (110 cars) satisfy min(x * sign) >= +0.4995 m.
    - All 5 non-side rear bones (MIN_Traveller_65 LR/RR, FOR_Transit_65 LR/RR split
      rear cargo doors and HOT_2JetZ_18 LR centred canopy) touch or cross x = 0.
    """
    from dsfforza.convert.fh4 import mesh as fh4_mesh

    sign = -1.0 if side == "LR" else 1.0
    for model, mesh in rows:
        if not (hasattr(model, "vertex_layouts") and hasattr(model, "index_buffer")):
            continue
        bone = model.skeleton.bones[mesh.bone_index]
        (xyz, _nrm, _start, idx), _uvs, _cols = fh4_mesh._decode_buffers(
            model,
            mesh,
            0,
            np.asarray(model.transform, dtype=float),
            np.asarray(bone.transform, dtype=float),
        )
        if len(idx) and float((xyz[np.unique(idx), 0] * sign).min()) <= 0.0:
            return False
    return True


def _is_rear_side_door(side: str, transform, rows, rear_axle: float | None) -> bool:
    """Exclude rear split tailgates/barn doors behind the rear axle and wrong-side/x=0 pivots."""
    sign = -1.0 if side == "LR" else 1.0
    # Side doors pivot on their own side of x = 0 and ahead of the rear axle
    # (0.889 m empty chasm [-0.394, +0.495] m across all 759 FH4 cars, #1394).
    if transform[3][0] * sign <= 0.0:
        return False
    if rear_axle is not None and -transform[3][2] >= rear_axle:
        return False
    return _rear_mesh_on_side(side, rows)


def door_bindings(parts, panes, archive, *, known=None):
    """Prove rigid door bone transforms from finest-LOD stock Doors meshes and clips."""
    from dsfforza.convert import fh4

    groups = defaultdict(list)
    part_to_side = {part: side for side, part in DOOR_PARTS}
    for kind, model, mask, *_ in parts:
        if kind != "Doors":
            continue
        for mesh, part, _mat, lods, _driver in fh4.selected_meshes(kind, model, mask, panes):
            if lods and part in part_to_side:
                groups[part_to_side[part]].append((model, mesh, lods))

    bindings = dict(known or {})
    rear_axle_loaded = False
    rear_axle = None
    for side, _door_part in DOOR_PARTS:
        bone_name = "boneDoor" + side
        if bone_name in bindings:
            continue
        rows = groups.get(side)
        if not rows:
            continue
        # Evaluate the finest LOD present (DSF LOD 1 / FH4 LODS0, ForzaVista hero LOD);
        # coarse driving LODs (>= 2) re-bind door skins onto root (often merged as
        # doorLF|doorRF or doorLR|doorRR) on 37 stock FH4 cars (research/hierarchy.md, #1402).
        finest = min(lod for _model, _mesh, lods in rows for lod in lods)
        finest_rows = [(model, mesh) for model, mesh, lods in rows if finest in lods]
        transforms = _rigid_bone_transforms(bone_name, finest_rows)
        if len(transforms) == 1 and fh4_glass._opens(archive, side):
            transform = next(iter(transforms))
            if side in ("LR", "RR"):
                if not rear_axle_loaded:
                    rear_axle = _rear_axle_z(archive)
                    rear_axle_loaded = True
                if not _is_rear_side_door(side, transform, finest_rows, rear_axle):
                    continue
            bindings[bone_name] = transform
    return bindings


def _rigid_bone_transforms(bone_name, rows):
    want = bone_name.casefold()
    transforms = set()
    for model, mesh in rows:
        bones = model.skeleton.bones
        if mesh.skinning_elements_count or not 0 <= mesh.bone_index < len(bones):
            return set()
        bone = bones[mesh.bone_index]
        if bone.name.casefold() != want:
            return set()
        transforms.add(tuple(map(tuple, bone.transform)))
    return transforms


def _coarse_root_door_bone(bindings, kind, mesh, bone_name):
    """Recover coarse-LOD (LOD >= 2) root-bound Doors skin draws whose pipe-delimited
    tokens are strictly door skins on one axle with a proved bone in ``bindings`` (#1402)."""
    if kind != "Doors" or bone_name not in ("root", "<root>") or mesh.levels_of_detail & 2:
        return None
    tokens = tuple(seg.split("_")[0].strip().lower() for seg in mesh.name.split("|"))
    if not tokens or not all(tok in _DOOR_PART_BONES for tok in tokens):
        return None
    token_bones = tuple(_DOOR_PART_BONES[tok] for tok in tokens)
    if not any(set(token_bones) <= axle for axle in _AXLE_BONE_SETS):
        return None
    for candidate in token_bones:
        if candidate in bindings:
            return candidate
    return None


def _mirror_bone_tag(bone_name_low: str) -> str | None:
    if bone_name_low.startswith("bonemirrorl"):
        return "boneMirrorL"
    if bone_name_low.startswith("bonemirrorr"):
        return "boneMirrorR"
    return None


def _skeleton_door_ancestor(skeleton, bone_name: str, bindings: dict) -> tuple[str | None, str | None]:
    """Walk `_skeleton.gr2` parents to find `(proved_door_bone, mirror_tag_below_door)`."""
    skel_bones = getattr(skeleton, "bones", None)
    if not isinstance(skel_bones, dict) or not bone_name:
        return None, None
    exact = _find_bone_ci(skeleton, bone_name)
    if exact is None:
        return None, None
    mirror_tag = None
    seen: set[str] = set()
    cur: str | None = exact
    while cur is not None and cur not in seen and cur in skel_bones:
        seen.add(cur)
        low = cur.casefold()
        if mirror_tag is None:
            mirror_tag = _mirror_bone_tag(low)
        door = _CANONICAL_DOOR_BONES.get(low)
        if door is not None and door in bindings:
            return door, mirror_tag
        cur = getattr(skel_bones[cur], "parent", None)
    return None, None


def _bone_transform(bone) -> tuple | None:
    xf = getattr(bone, "transform", None)
    if xf is None:
        return None
    try:
        return tuple(map(tuple, xf))
    except TypeError:
        return None


def _resolve_door_bone_index(bones, index: int, bindings: dict, *, skeleton=None) -> tuple[str, tuple] | None:
    """Resolve one bone index to `(canonical_door_or_mirror_bone, door_transform)` via
    local `parent_index` walk with `_skeleton.gr2` fallback."""
    if not isinstance(bones, (list, tuple)) or not isinstance(index, int) or not 0 <= index < len(bones):
        return None
    start_name = getattr(bones[index], "name", None)
    if not isinstance(start_name, str):
        return None
    mirror_tag = None
    seen: set[int] = set()
    cur = index
    while 0 <= cur < len(bones) and cur not in seen:
        seen.add(cur)
        bone = bones[cur]
        bname = getattr(bone, "name", None)
        if not isinstance(bname, str):
            return None
        low = bname.casefold()
        if mirror_tag is None:
            mirror_tag = _mirror_bone_tag(low)
        door = _CANONICAL_DOOR_BONES.get(low)
        if door is not None:
            transform = bindings.get(door)
            if transform is None or _bone_transform(bone) != transform:
                return None
            if mirror_tag is not None and door in ("boneDoorLF", "boneDoorRF"):
                return mirror_tag, transform
            return door, transform
        parent = getattr(bone, "parent_index", -1)
        cur = parent if isinstance(parent, int) else -1
    if skeleton is not None and start_name.casefold() not in ("root", "<root>"):
        door, sk_mirror = _skeleton_door_ancestor(skeleton, start_name, bindings)
        if door is not None:
            transform = bindings[door]
            final_mirror = mirror_tag or sk_mirror
            if final_mirror is not None and door in ("boneDoorLF", "boneDoorRF"):
                return final_mirror, transform
            return door, transform
    return None


def _skinned_door_bone(model, mesh, bindings: dict, *, skeleton=None) -> tuple[str, tuple] | None:
    """Resolve a skinned draw when every positively weighted bone descends from one proved door."""
    from dsfforza.convert.fh4.lids import _skin_indices

    indices = _skin_indices(model, mesh)
    if not indices:
        return None
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    if not isinstance(bones, (list, tuple)):
        return None
    owners = {_resolve_door_bone_index(bones, i, bindings, skeleton=skeleton) for i in indices}
    if None in owners or len(owners) != 1:
        return None
    return next(iter(owners))


def door_origin(bindings, kind, model, mesh, part, mat, *, skeleton=None):
    """Tag rigid/skinned companions on proved doors and their child bones (splitting mirror child bones)."""
    if not bindings:
        return None
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    if not isinstance(bones, (list, tuple)):
        return None
    resolved: tuple[str, tuple] | None
    if getattr(mesh, "skinning_elements_count", 0):
        resolved = _skinned_door_bone(model, mesh, bindings, skeleton=skeleton)
    else:
        idx = getattr(mesh, "bone_index", None)
        if not isinstance(idx, int) or not 0 <= idx < len(bones):
            return None
        resolved = _resolve_door_bone_index(bones, idx, bindings, skeleton=skeleton)
        if resolved is None:
            raw_name = getattr(bones[idx], "name", None)
            if isinstance(raw_name, str):
                coarse = _coarse_root_door_bone(bindings, kind, mesh, raw_name)
                if coarse is not None:
                    resolved = (coarse, bindings[coarse])
    if resolved is None:
        return None
    bone_name, transform = resolved
    index = next(i for i, item in enumerate(model.meshes) if item is mesh)
    return fh4_glass.DoorDraw(*model.attachment, index, kind, part, mat.params.shader_name, bone_name, transform)


def _skeleton_member(archive):
    matches = [
        name
        for name in archive.namelist()
        if name.lower().startswith("scene/") and name.lower().endswith("_skeleton.gr2")
    ]
    return matches[0] if len(matches) == 1 else None


def _clip_track_names(archive, clip_name):
    from dsfforza.convert import fh4

    data = fh4.ClipData(archive.read(fh4.member(archive, "Animations/" + clip_name + ".gr2")))
    (animation,) = data.refs(120)
    return {data.name(b) for pos in data.refs(animation + 20) for b in data.array(pos + 20, 60)}


def _axis_angle(rot):
    """Right-handed (unit_axis, angle_deg) of a 3x3 rotation matrix."""
    cos_a = float(np.clip((np.trace(rot) - 1.0) * 0.5, -1.0, 1.0))
    angle = math.degrees(math.acos(cos_a))
    skew = np.array([rot[2, 1] - rot[1, 2], rot[0, 2] - rot[2, 0], rot[1, 0] - rot[0, 1]], dtype=float)
    norm = float(np.linalg.norm(skew))
    if norm > 1e-6:
        return skew / norm, angle, norm
    if angle < 90.0:
        return None, angle, 0.0
    # Near-180 deg fallback: diagonal of (R + I) / 2 gives squared axis components.
    diag = np.maximum(0.0, (np.diag(rot) + 1.0) * 0.5)
    k = int(np.argmax(diag))
    if diag[k] <= 1e-12:
        return None, angle, 0.0
    axis = np.zeros(3, dtype=float)
    axis[k] = math.sqrt(float(diag[k]))
    for j in range(3):
        if j != k:
            axis[j] = float(rot[k, j] + rot[j, k]) / (4.0 * axis[k])
    axis /= float(np.linalg.norm(axis))
    return axis, angle, norm


def _find_bone_ci(skeleton, bone_name: str) -> str | None:
    if bone_name in skeleton.bones:
        return bone_name
    low = bone_name.casefold()
    for name in skeleton.bones:
        if name.casefold() == low:
            return name
    return None


def _chain_to_root(skeleton, bone_name: str) -> list[str]:
    """Ordered ancestor chain [GrannyRootBone, ..., bone_name]."""
    chain: list[str] = []
    seen: set[str] = set()
    cur: str | None = bone_name
    while cur is not None and cur not in seen and cur in skeleton.bones:
        seen.add(cur)
        chain.append(cur)
        cur = skeleton.bones[cur].parent
    chain.reverse()
    return chain


def _is_descendant_ci(skeleton, bone_name: str, ancestor_name: str) -> bool:
    """True when ``bone_name`` equals or descends from ``ancestor_name`` (case-insensitive)."""
    exact = _find_bone_ci(skeleton, bone_name)
    if exact is None:
        return False
    want = ancestor_name.casefold()
    return any(b.casefold() == want for b in _chain_to_root(skeleton, exact))


def _load_chain_tracks(archive, clip_name: str, chain: list[str]):
    """Load GR2 tracks for every animated bone in ``chain``."""
    from dsfforza.convert import fh4

    try:
        clip_tracks = _clip_track_names(archive, clip_name)
    except (ValueError, KeyError, IndexError, struct.error):
        return None
    track_ci = {name.casefold(): name for name in clip_tracks}
    animated = [(i, bn, track_ci[bn.casefold()]) for i, bn in enumerate(chain) if bn.casefold() in track_ci]
    if not animated:
        return None
    tracks = {}
    duration = 0.0
    basis = None
    for _, bn, track_name in animated:
        try:
            dur, trk, bmat = fh4.motion(archive, clip_name, track_name)
        except (ValueError, KeyError, IndexError, struct.error):
            return None
        if dur <= 0.0:
            return None
        if duration <= 0.0:
            duration = dur
        if basis is None:
            basis = bmat
        tracks[bn] = trk
    if duration <= 0.0 or basis is None:
        return None
    return animated[0][0], duration, basis, tracks


def _screw_from_poses(w0: np.ndarray, wt: np.ndarray, *, center_x: bool = False) -> DoorHinge | None:
    """Compute exact 1-DOF finite screw hinge ``(pivot, axis)`` from Forza-space start/end poses."""
    try:
        delta = wt @ np.linalg.inv(w0)
    except np.linalg.LinAlgError:
        return None
    rot = delta[:3, :3]
    if not np.all(np.isfinite(delta)) or float(np.max(np.abs(rot.T @ rot - np.eye(3)))) >= MAX_ORTHO_ERR:
        return None
    axis, angle_deg, _ = _axis_angle(rot)
    if axis is None or angle_deg < MIN_SCREW_SWING_DEG:
        return None
    half_rad = math.radians(angle_deg) * 0.5
    if math.sin(half_rad) < 1e-6:
        return None
    p0 = w0[:3, 3]
    dp = wt[:3, 3] - p0
    r_perp = dp - float(np.dot(axis, dp)) * axis
    p_screw = p0 + 0.5 * r_perp + (0.5 / math.tan(half_rad)) * np.cross(axis, r_perp)
    if center_x and abs(float(axis[0])) >= 0.99:
        # Transverse X-axis lids (hoods/trunks): slide strictly along the hinge axis
        # line L onto the x=0 symmetry plane (mathematically identical 3D rotation,
        # eliminating off-centre artist bone origins such as for_superdeluxewoody_46).
        p_screw = p_screw + (-float(p_screw[0]) / float(axis[0])) * axis
    if not (np.all(np.isfinite(p_screw)) and np.all(np.isfinite(axis))):
        return None
    return DoorHinge(tuple(float(v) for v in p_screw), tuple(float(v) for v in axis))


def _world_screw_hinge(
    archive, skeleton, clip_name: str, bone_name: str, *, center_x: bool = False
) -> DoorHinge | None:
    """Derive exact 3D Forza-space 1-DOF hinge via finite screw motion of ``W_bone(0) -> W_bone(T)``."""
    exact_bone = _find_bone_ci(skeleton, bone_name)
    if exact_bone is None:
        return None
    chain = _chain_to_root(skeleton, exact_bone)
    loaded = _load_chain_tracks(archive, clip_name, chain)
    if loaded is None:
        return None
    first_idx, duration, basis, tracks = loaded
    sub_chain = chain[first_idx:]
    base_world = skeleton.bones[sub_chain[0]].parent_world

    def _world_art(t: float) -> np.ndarray:
        mat = base_world
        for bn in sub_chain:
            mat = mat @ (tracks[bn].matrix(t) if bn in tracks else skeleton.bones[bn].local)
        return mat

    try:
        inv_basis = np.linalg.inv(basis)
        w0 = basis @ _world_art(0.0) @ inv_basis
        wt = basis @ _world_art(duration) @ inv_basis
    except (ValueError, ZeroDivisionError, ArithmeticError, np.linalg.LinAlgError):
        return None
    return _screw_from_poses(w0, wt, center_x=center_x)


def _pure_hinge(archive, skeleton, side, bone_name):
    return _world_screw_hinge(archive, skeleton, f"door{side}_open", bone_name)


def _rodrigues(axis: np.ndarray, rad: float) -> np.ndarray:
    u = axis / float(np.linalg.norm(axis))
    c, s = math.cos(rad), math.sin(rad)
    ux, uy, uz = float(u[0]), float(u[1]), float(u[2])
    skew = np.array([[0.0, -uz, uy], [uz, 0.0, -ux], [-uy, ux, 0.0]], dtype=float)
    return c * np.eye(3) + s * skew + (1.0 - c) * np.outer(u, u)


def hinge_opens_outward(
    role: int,
    piv_dsf: tuple[float, float, float],
    ax_dsf: tuple[float, float, float],
    box,
) -> bool:
    """Verify in DSF car space (+x left, +y up, +z front) that positive rotation about
    ``(piv_dsf, ax_dsf)`` swings panel ``box`` strictly outward/upward, never inward."""
    ax = np.asarray(ax_dsf, dtype=float)
    nrm = float(np.linalg.norm(ax))
    if not np.all(np.isfinite(ax)) or nrm < 1e-6:
        return False
    ax = ax / nrm
    piv = np.asarray(piv_dsf, dtype=float)
    if not np.all(np.isfinite(piv)):
        return False
    c0 = np.asarray(box.centre, dtype=float)
    rot = _rodrigues(ax, math.radians(30.0))
    dc = (piv + rot @ (c0 - piv)) - c0
    if role in (31, 32, 54, 55):
        side = 1.0 if role in (31, 54) else -1.0
        return float(dc[0]) * side > 0.01 or float(dc[1]) > 0.01
    if role in _LID_ROLE_SET:
        # Reject longitudinal axes bisecting a symmetric two-half lid (twin-flap bonnets
        # whose halves swing in opposite vertical directions around the centreline).
        if abs(float(ax[2])) > max(abs(float(ax[0])), abs(float(ax[1]))) and box.lo[0] < piv[0] < box.hi[0]:
            return False
        if role == 4:
            return float(dc[1]) > 0.01 or (float(dc[2]) > 0.01 and float(dc[1]) >= 0.0)
        return float(dc[1]) > 0.01 or float(dc[2]) < -0.01
    return True


def _majority_non_root_bone(counts: Counter[str], *, default_when_empty: str | None = None) -> str | None:
    """Return the single non-root bone owning > 50% of counted skin triangles."""
    total = sum(counts.values())
    non_root = [(cnt, bn) for bn, cnt in counts.items() if bn.casefold() not in ("root", "<root>")]
    if not non_root:
        return default_when_empty
    non_root.sort(reverse=True)
    top_cnt, top_bone = non_root[0]
    return top_bone if top_cnt * 2 > total else None


def _tally_model_skin_bones(model, folder: str, door_parts: dict[str, str], lid_counts, door_counts) -> None:
    lods = [m.levels_of_detail for m in model.meshes if m.render_pass & 16]
    finest_bit = 2 if any(lod & 2 for lod in lods) else (1 if any(lod & 1 for lod in lods) else 0)
    if not finest_bit:
        return
    bones = model.skeleton.bones
    for mesh in model.meshes:
        if not (mesh.render_pass & 16 and (mesh.levels_of_detail & finest_bit)):
            continue
        if mesh.skinning_elements_count or not 0 <= mesh.bone_index < len(bones):
            continue
        part = mesh.name.split("_")[0].strip().lower()
        tris = max(1, mesh.index_count // 3)
        bname = bones[mesh.bone_index].name
        if folder in ("hood", "trunk"):
            if part in (folder, folder + "a"):
                lid_counts[folder][bname] += tris
        elif part in door_parts:
            door_counts[door_parts[part]][bname] += tris


def _scene_panel_bones(lib, scene) -> tuple[dict[int, str | None], dict[str, str]]:
    """Inspect finest-LOD stock exterior Hood/Trunk/Doors modelbins (metadata only, zero
    vertex-buffer decoding) to identify each panel's strict-majority rigid skin bone."""
    from dsfforza.convert.fh4.scene import stock

    lid_counts: dict[str, Counter[str]] = {"hood": Counter(), "trunk": Counter()}
    door_counts: dict[str, Counter[str]] = defaultdict(Counter)
    door_parts = {part: side for side, part in DOOR_PARTS}
    for md in stock(scene):
        if not (md.draw_groups & 1):
            continue
        folder = PureWindowsPath(md.path).parent.name.lower()
        if folder not in ("hood", "trunk", "doors"):
            continue
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                model = lib.model(lib.read(md.path))
        except (ValueError, KeyError, IndexError, TypeError, struct.error, OSError):
            continue
        _tally_model_skin_bones(model, folder, door_parts, lid_counts, door_counts)

    lid_bones = {
        role: _majority_non_root_bone(lid_counts[kind], default_when_empty="bone" + kind.title())
        for kind, role in LID_ROLES
    }
    door_skin_bones = {
        side: bone for side, counts in door_counts.items() if (bone := _majority_non_root_bone(counts)) is not None
    }
    return lid_bones, door_skin_bones


def _extract_door_hinge(
    archive, skeleton, bone_name: str, skin_bone: str | None, *, in_door_bones: bool
) -> DoorHinge | None:
    side = bone_name[-2:]
    candidates: list[str] = []
    if skin_bone is not None:
        candidates.append(skin_bone)
    if in_door_bones and bone_name not in candidates:
        candidates.append(bone_name)
    for cand in candidates:
        hinge = _world_screw_hinge(archive, skeleton, f"door{side}_open", cand)
        if hinge is not None:
            return hinge
    return None


def door_hinges(archive, door_bones, *, door_skin_bones: dict[str, str] | None = None):
    """Derive exact 3D Forza-space door hinges for front and rear side doors."""
    if (not door_bones and not door_skin_bones) or archive is None:
        return {}
    sk_name = _skeleton_member(archive)
    if sk_name is None:
        return {}
    try:
        skeleton = fh4_skeleton.read_skeleton(archive.read(sk_name))
    except (ValueError, KeyError, struct.error):
        return {}
    skin_map = door_skin_bones or {}
    rear_axle = _rear_axle_z(archive) if any(b in door_bones for b, _ in REAR_DOOR_ROLES) else None
    hinges = {}
    for bone_name, role in ALL_DOOR_ROLES:
        in_door_bones = bone_name in door_bones
        skin_bone = skin_map.get(bone_name[-2:])
        skin_descends = skin_bone is not None and _is_descendant_ci(skeleton, skin_bone, bone_name)
        is_rear = role in _REAR_DSF_SIGN
        if (is_rear and not in_door_bones) or (not is_rear and not in_door_bones and not skin_descends):
            continue
        hinge = _extract_door_hinge(
            archive, skeleton, bone_name, skin_bone if skin_descends else None, in_door_bones=in_door_bones
        )
        if hinge is None:
            continue
        if is_rear and (
            hinge.pivot[0] * _REAR_FORZA_SIGN[bone_name] <= 0.0
            or (rear_axle is not None and hinge.pivot[2] >= rear_axle)
        ):
            continue
        hinges[role] = hinge
    return hinges


def lid_hinges(archive, *, lid_bones: dict[int, str | None] | None = None):
    """Derive exact 3D Forza-space hinges for FH4 Hood (role 4) and Trunk (role 5)."""
    if archive is None:
        return {}
    sk_name = _skeleton_member(archive)
    if sk_name is None:
        return {}
    try:
        skeleton = fh4_skeleton.read_skeleton(archive.read(sk_name))
    except (ValueError, KeyError, struct.error):
        return {}
    hinges = {}
    for kind, role in LID_ROLES:
        if lid_bones is not None and role in lid_bones:
            bone_name = lid_bones[role]
            if bone_name is None:
                continue
        else:
            bone_name = "bone" + kind.title()
        other = "trunk" if kind == "hood" else "hood"
        hinge = None
        for clip_name in (f"{kind}_open", f"{other}_open"):
            hinge = _world_screw_hinge(archive, skeleton, clip_name, bone_name, center_x=True)
            if hinge is not None:
                break
        if hinge is not None:
            hinges[role] = hinge
    return hinges


def panel_hinges(archive, door_bones, *, lib=None, scene=None):
    """Derive exact 3D Forza-space hinges for FH4 doors (31/32/54/55) and lids (4/5)."""
    lid_bones: dict[int, str | None] | None = None
    door_skin_bones: dict[str, str] | None = None
    if lib is not None and scene is not None:
        lid_bones, door_skin_bones = _scene_panel_bones(lib, scene)
    hinges = door_hinges(archive, door_bones, door_skin_bones=door_skin_bones)
    hinges.update(lid_hinges(archive, lid_bones=lid_bones))
    return hinges


def _donor_upvh_rear_info(damage, *, raw=None, hierarchy=None):
    donor = getattr(damage, "upvh", None)
    if donor and isinstance(donor, (bytes, bytearray)):
        buf = donor
        h = hierarchy if raw is donor else None
    elif raw and isinstance(raw, (bytes, bytearray)):
        buf = raw
        h = hierarchy
    else:
        return None
    if h is None:
        try:
            h = upvh.parse(buf)
        except (ValueError, struct.error):
            return _INVALID_UPVH_INFO
    hinges_off = h.offsets["hinges"]
    counts = getattr(h, "counts", None)
    n_hinges = counts["hinges"] if isinstance(counts, dict) and "hinges" in counts else None
    wheels = h.vec4s("wheels") if hasattr(h, "vec4s") else ()
    rear_axle_dsf = min(w[2] for w in wheels) if wheels else None
    return buf, hinges_off, n_hinges, rear_axle_dsf


def _hinge_in_bounds(upvh_info, hinge_index: int) -> bool:
    if hinge_index < 0:
        return False
    if upvh_info is None:
        return True
    raw, hinges_off, n_hinges, _rear_axle_dsf = upvh_info
    if n_hinges is not None and hinge_index >= n_hinges:
        return False
    at = hinges_off + hinge_index * 0x30
    return at >= 0 and at + 12 <= len(raw)


def _donor_rear_side_hinge(upvh_info, hinge_index: int, role: int) -> bool:
    """Require a donor's rear role 54/55 hinge to sit on the matching side ahead of its rear axle."""
    if not _hinge_in_bounds(upvh_info, hinge_index):
        return False
    if upvh_info is None:
        return True
    raw, hinges_off, _n_hinges, rear_axle_dsf = upvh_info
    if rear_axle_dsf is None:
        return False
    at = hinges_off + hinge_index * 0x30
    px, _py, pz = struct.unpack_from("<3f", raw, at)
    return px * _REAR_DSF_SIGN[role] > 0.0 and pz > rear_axle_dsf


def _door_sections_on_side(sections, bone: str) -> bool:
    """True when the finest-LOD DoorSection geometry for ``bone`` stays strictly on
    ``bone``'s side of ``x = 0``.

    Across all 759 FH4 stock cars:
    - All 215 side rear doors and all 1,300+ side front doors stay strictly on their bone's
      side at LODS0 (min(x * sign) > 0), while Forza's coarse LOD packer merges opposite-side
      skins, handles, door cards, mirror bases, or quarter glass at LOD >= 2.
    - Only single centred nose/canopy doors (bmw_isetta_62 front nose door, and rejected rear
      cargo/canopy doors) touch or cross x = 0 at LODS0.
    """
    from dsfforza.formats import carbin

    sign = _DOOR_FORZA_SIGN.get(bone)
    if sign is None or not sections:
        return True
    subs = [
        (section, sub, t)
        for section in sections
        for sub in section.subsections
        if isinstance(sub, fh4_glass.DoorSection) and sub.origin.bone == bone and len(t := sub.tri_array())
    ]
    if not subs:
        return True
    finest = min(sub.lod for _, sub, _ in subs)
    xs = [
        carbin.pool_arrays(section.vertices_for(sub))[0][np.unique(t), 0]
        for section, sub, t in subs
        if sub.lod == finest
    ]
    all_x = xs[0] if len(xs) == 1 else np.concatenate(xs)
    return float((all_x * sign).min()) > 0.0


def _rear_sections_on_side(damage, bone: str) -> bool:
    """Defense in depth: reject rear DoorSection geometry touching/crossing x = 0 at finest LOD."""
    return _door_sections_on_side(getattr(getattr(damage, "car", None), "body", None), bone)


def active_door_hinge(damage, record, pair, *, raw=None, hierarchy=None, box=None) -> DoorHinge | None:
    """Return the FH4 3D DoorHinge for an active UPVH door (31/32/54/55) or lid (4/5) record."""
    scene = getattr(getattr(damage, "car", None), "scene", None)
    door_hinges_map = getattr(scene, "door_hinges", None)
    hinge_index = getattr(record, "hinge", -1)
    if not isinstance(door_hinges_map, dict) or not door_hinges_map or hinge_index < 0:
        return None
    if record.role not in _LID_ROLE_SET and pair not in getattr(damage, "swinging", ()):
        return None
    hinge = door_hinges_map.get(record.role)
    if hinge is None:
        return None
    panels_with = getattr(damage, "panels_with", None)
    if callable(panels_with):
        panels = panels_with((record.role,))
        if len(panels) != 1 or panels[0].pair != pair:
            return None
    upvh_info = _donor_upvh_rear_info(damage, raw=raw, hierarchy=hierarchy)
    if not _hinge_in_bounds(upvh_info, hinge_index):
        return None
    if record.role in _REAR_DSF_SIGN:
        bone = _REAR_ROLE_BONE[record.role]
        door_bones = getattr(scene, "door_bones", None)
        if door_bones and bone not in door_bones:
            return None
        if not _donor_rear_side_hinge(upvh_info, hinge_index, record.role) or not _rear_sections_on_side(damage, bone):
            return None
    if box is not None:
        place = getattr(damage, "place", None)
        if place is not None and callable(getattr(place, "point", None)):
            piv_dsf = place.point(hinge.pivot)
            ax_dsf = (-hinge.axis[0], hinge.axis[1], -hinge.axis[2])
            if not hinge_opens_outward(record.role, piv_dsf, ax_dsf, box):
                return None
    return hinge


def swinging_doors(damage, door_bones, *, roles=ALL_DOOR_ROLES):
    """Map proved front and rear side-door bones to active UPVH (slot, model) pairs."""
    has_rear = any(bone in door_bones and role in _REAR_DSF_SIGN for bone, role in roles)
    upvh_info = _donor_upvh_rear_info(damage) if has_rear else None
    result = {}
    for bone, role in roles:
        if bone not in door_bones:
            continue
        panels = damage.panels_with((role,))
        if len(panels) != 1:
            continue
        panel = panels[0]
        if not (panel.pair in damage.swinging and panel.pair[0] and panel.part and panel.record.hinge >= 0):
            continue
        if role in _REAR_DSF_SIGN and (
            not _donor_rear_side_hinge(upvh_info, panel.record.hinge, role) or not _rear_sections_on_side(damage, bone)
        ):
            continue
        result[bone] = panel.pair
    return result


def cabin_door_glass(damage, car, skin):
    """Fill gaps left by exterior panes grouped into body (#937)."""
    # glassLFSmall/RFSmall become glassLF/RF only in the cockpit. Require
    # the actual exterior alias on the same rigid door as the inward draw.
    small = {
        sub.origin.bone
        for section in car.body
        for sub in section.subsections
        if isinstance(sub, fh4_glass.DoorSection)
        and sub.origin.kind == "Windows"
        and sub.origin.part in ("glasslfsmall", "glassrfsmall")
        and sub.origin.shader == "car_window"
    }
    pairs = swinging_doors(damage, small, roles=DOOR_ROLES)
    pairs.update(swinging_doors(damage, car.scene.door_bones, roles=REAR_DOOR_ROLES))
    if not pairs:
        return
    for section in car.scene.cockpit:
        # driver_binding keeps nonstandard aliases such as glassRMSmallInt
        # under window_glass*. Never infer the door side from that spelling.
        if section.name in skin or not section.name.startswith(
            ("glassLF", "glassRF", "glassLM", "glassRM", "glassLR", "glassRR", "window_glass")
        ):
            continue
        # Skin applies to a whole section, including the crack and shard
        # overlays. Don't move a fixed quarter alongside a moving pane.
        owners = {
            sub.origin.bone
            if isinstance(sub, fh4_glass.DoorSection)
            and sub.origin.kind == "InteriorWindows"
            and sub.material == "window"
            else None
            for sub in section.subsections
        }
        if len(owners) == 1 and (pair := pairs.get(owners.pop())):
            skin[section.name] = bytes((*pair, 0, 1))


def span_from_centroids(chunks):
    """Match parts.part_spans tuple layout: (z_lo, z_hi, side, x_inner_min, y_lo, y_hi)."""
    pts = chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)
    side = 1.0 if float(pts[:, 0].sum()) >= 0.0 else -1.0
    return (
        float(pts[:, 2].min()),
        float(pts[:, 2].max()),
        side,
        float(np.abs(pts[:, 0]).min()),
        float(pts[:, 1].min()),
        float(pts[:, 1].max()),
    )


def is_side_split_door(sections, bone: str, active_doors: dict) -> bool:
    """True when ``bone`` is a side door whose coarse-LOD opposite-side triangles should
    split across ``x = 0`` (always True for rear doors and paired front doors; for an
    unpaired front door, True iff its finest-LOD DoorSection geometry stays strictly on its
    own side, preserving centred nose doors like bmw_isetta_62)."""
    if bone not in _DOOR_FORZA_SIGN:
        return False
    if bone in _REAR_FORZA_SIGN or _DOOR_PARTNER[bone] in active_doors:
        return True
    return _door_sections_on_side(sections, bone)


def split_door_side_tris(
    bone: str,
    tri_x: np.ndarray,
    active_doors: dict,
    *,
    dsf_space: bool = False,
    fallback_partner: tuple | None = None,
) -> tuple[np.ndarray, np.ndarray, tuple | None] | None:
    """Return ``(own_mask, opp_mask, partner_pair)`` when a DoorSection crosses onto
    the opposite side of ``x = 0``, or ``None`` when all vertices stay strictly on ``bone``'s
    side.

    At coarse LODs (>= 2), FH4 merges opposite-side door skins, handles, door cards, mirror
    bases, or quarter glass onto a single door bone (or root-merged ``doorLF|doorRF`` /
    ``doorLR|doorRR``) with 0 triangles crossing ``x = 0`` (research/fh4-glass.md #937,
    research/hierarchy.md #1402).
    """
    sign = _DOOR_FORZA_SIGN.get(bone)
    if sign is None or not len(tri_x):
        return None
    if dsf_space:
        sign = -sign
    signed = tri_x * sign
    if float(signed.min()) > 0.0:
        return None
    own_mask = (signed > 0.0).all(axis=1)
    opp_mask = (signed < 0.0).all(axis=1)
    partner_pair = active_doors.get(_DOOR_PARTNER[bone])
    if partner_pair is None:
        partner_pair = fallback_partner
    return own_mask, opp_mask, partner_pair


def _assign_interior_sub(section, sub, pair, active_doors, side_split_bones, out) -> bool:
    from dsfforza.formats import carbin

    t_arr = sub.tri_array()
    n_t = len(t_arr)
    if not n_t:
        return False
    bone = sub.origin.bone
    split = None
    if bone in side_split_bones:
        tri_x = carbin.pool_arrays(section.vertices_for(sub))[0][t_arr, 0]
        split = split_door_side_tris(bone, tri_x, active_doors)
    if split is None:
        out.set_sub_uniform(id(sub), pair, n_t)
        return True
    own_mask, opp_mask, partner_pair = split
    sid = id(sub)
    moved = False
    for k in np.flatnonzero(own_mask).tolist():
        out[(sid, k)] = pair
        moved = True
    if partner_pair is not None:
        for k in np.flatnonzero(opp_mask).tolist():
            out[(sid, k)] = partner_pair
            moved = True
    return moved


def assign_interior_doors(sections, lod, active_doors, out, per_section):
    """Assign proved interior DoorSection draws directly to their swinging doors."""
    side_split_bones = {b for b in active_doors if is_side_split_door(sections, b, active_doors)}
    for section in sections:
        if section.name.lower() != "interior":
            continue
        moved = False
        for sub in section.subsections:
            if sub.lod != lod or not isinstance(sub, fh4_glass.DoorSection):
                continue
            pair = active_doors.get(sub.origin.bone)
            if pair is None:
                continue
            if _assign_interior_sub(section, sub, pair, active_doors, side_split_bones, out):
                moved = True
        if moved:
            counts = Counter()
            for sub in section.subsections:
                if sub.lod != lod:
                    continue
                n_t = len(sub.tri_array())
                if not n_t:
                    continue
                for pr, ks in out.sub_pairs_ks(id(sub), n_t).items():
                    counts[pr] += len(ks)
            per_section[section.name] = counts


def majority_door_subs(sections, lod, active_doors):
    """Map every proved majority-section DoorSection subsection id to its door pair."""
    from dsfforza.convert.damage.host import section_rule
    from dsfforza.formats import carbin

    side_split_bones = {b for b in active_doors if is_side_split_door(sections, b, active_doors)}
    owners = {}
    for section in sections:
        if section_rule(section.name)[0] != "majority":
            continue
        for sub in section.subsections:
            if sub.lod != lod or not isinstance(sub, fh4_glass.DoorSection):
                continue
            bone = sub.origin.bone
            pair = active_doors.get(bone)
            if pair is None:
                continue
            if bone in side_split_bones:
                t_arr = sub.tri_array()
                if len(t_arr):
                    tri_x = carbin.pool_arrays(section.vertices_for(sub))[0][t_arr, 0]
                    if split_door_side_tris(bone, tri_x, active_doors) is not None:
                        continue
            owners[id(sub)] = pair
    return owners
