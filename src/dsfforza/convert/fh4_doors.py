"""FH4 door ownership and single-axis door hinges. See research/fh4-doors.md and fh4-glass.md."""

from __future__ import annotations

import contextlib
import functools
import io
import math
import struct
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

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

# Pure 1-DOF hinge kinematic gates across all 759 FH4 stock cars / 1,518 sides
# (research/fh4-doors.md, "759-car kinematics"):
# - 1,322 non-ancestor-animated rotating sides have 0.00 mm animated origin
#   translation, 0 sit in (0.00, 1.00) mm, and all 87 translating sides are >= 1.24 mm.
# - 1,371 sides have <= 0.03 deg rotation-axis drift across 17 poses, 0 sit in
#   (0.03, 0.737) deg, and all 38 multi-axis sides are >= 0.737 deg.
# - Every rotating door opens >= 37.3 deg; pure translation (VW_94_IDR_18) is 0.0 deg.
# - All 1,409 rotating doors have rotation orthogonality error <= 0.00351 (1,408 are 0.0).
HINGE_SAMPLES = 17
MIN_SWING_DEG = 1.0
MAX_ORIGIN_DISP_M = 1e-3
MAX_AXIS_DRIFT_DEG = 0.5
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
    transforms = set()
    for model, mesh in rows:
        bones = model.skeleton.bones
        if mesh.skinning_elements_count or not 0 <= mesh.bone_index < len(bones):
            return set()
        bone = bones[mesh.bone_index]
        if bone.name != bone_name:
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


def door_origin(bindings, kind, model, mesh, part, mat):
    """Tag direct rigid companions on proved front and rear door bones, excluding child bones."""
    if not bindings or mesh.skinning_elements_count:
        return None
    bones = model.skeleton.bones
    if not 0 <= mesh.bone_index < len(bones):
        return None
    bone = bones[mesh.bone_index]
    bone_name = bone.name
    transform = bindings.get(bone_name)
    if transform is not None:
        if tuple(map(tuple, bone.transform)) != transform:
            return None
    else:
        bone_name = _coarse_root_door_bone(bindings, kind, mesh, bone_name)
        if bone_name is None:
            return None
        transform = bindings[bone_name]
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


def _ancestors(skeleton, bone_name):
    names = set()
    parent = skeleton.bones[bone_name].parent
    while parent is not None:
        names.add(parent)
        parent = skeleton.bones[parent].parent
    return names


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


def _pure_hinge(archive, skeleton, side, bone_name):
    from dsfforza.convert import fh4

    clip = f"door{side}_open"
    if bone_name not in skeleton.bones:
        return None
    try:
        if _ancestors(skeleton, bone_name) & _clip_track_names(archive, clip):
            return None
        duration, track, basis = fh4.motion(archive, clip, bone_name)
    except (ValueError, KeyError, IndexError, struct.error):
        return None
    if duration <= 0:
        return None
    bone = skeleton.bones[bone_name]
    parent_world = bone.parent_world
    inv_parent = np.linalg.inv(parent_world)
    g0 = track.matrix(0.0)
    inv_g0 = np.linalg.inv(g0)
    inv_basis = np.linalg.inv(basis)
    p0_art = (parent_world @ g0)[:3, 3]
    axes = []
    end_angle = 0.0
    for i in range(HINGE_SAMPLES):
        gt = track.matrix(duration * i / (HINGE_SAMPLES - 1))
        pt_art = (parent_world @ gt)[:3, 3]
        if float(np.linalg.norm(pt_art - p0_art)) >= MAX_ORIGIN_DISP_M:
            return None
        world_delta = parent_world @ gt @ inv_g0 @ inv_parent
        rot_forza = (basis @ world_delta @ inv_basis)[:3, :3]
        if float(np.max(np.abs(rot_forza.T @ rot_forza - np.eye(3)))) >= MAX_ORTHO_ERR:
            return None
        axis, angle, skew_norm = _axis_angle(rot_forza)
        if i == HINGE_SAMPLES - 1:
            end_angle = angle
        if angle >= MIN_SWING_DEG:
            if axis is None:
                return None
            axes.append((skew_norm, axis))
    if end_angle < MIN_SWING_DEG or not axes:
        return None
    _, ref_axis = max(axes, key=lambda item: item[0])
    for _, axis in axes:
        drift = math.degrees(math.acos(float(np.clip(np.dot(axis, ref_axis), -1.0, 1.0))))
        if drift >= MAX_AXIS_DRIFT_DEG:
            return None
    pivot_forza = tuple(float(v) for v in (basis[:3, :3] @ p0_art))
    axis_forza = tuple(float(v) for v in ref_axis)
    return DoorHinge(pivot_forza, axis_forza)


def door_hinges(archive, door_bones):
    """Derive exact 3D Forza-space door hinges for proved pure-1-DOF front and rear side doors."""
    if not door_bones or archive is None:
        return {}
    sk_name = _skeleton_member(archive)
    if sk_name is None:
        return {}
    try:
        skeleton = fh4_skeleton.read_skeleton(archive.read(sk_name))
    except (ValueError, KeyError, struct.error):
        return {}
    rear_axle = _rear_axle_z(archive) if any(b in door_bones for b, _ in REAR_DOOR_ROLES) else None
    hinges = {}
    for bone_name, role in ALL_DOOR_ROLES:
        if bone_name not in door_bones:
            continue
        hinge = _pure_hinge(archive, skeleton, bone_name[-2:], bone_name)
        if hinge is None:
            continue
        if role in _REAR_DSF_SIGN:
            if hinge.pivot[0] * _REAR_FORZA_SIGN[bone_name] <= 0.0:
                continue
            if rear_axle is not None and hinge.pivot[2] >= rear_axle:
                continue
        hinges[role] = hinge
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


def active_door_hinge(damage, record, pair, *, raw=None, hierarchy=None) -> DoorHinge | None:
    """Return the FH4 3D DoorHinge for a swinging UPVH door record when donor-compatible."""
    scene = getattr(getattr(damage, "car", None), "scene", None)
    door_hinges_map = getattr(scene, "door_hinges", None) or {}
    hinge_index = getattr(record, "hinge", -1)
    if not door_hinges_map or pair not in getattr(damage, "swinging", ()) or hinge_index < 0:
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
