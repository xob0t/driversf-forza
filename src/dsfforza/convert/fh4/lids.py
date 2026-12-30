"""Bind bonnet and boot accessories to their moving panels."""

from __future__ import annotations

import struct
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

import numpy as np

from dsfforza.convert import fh4_forzavista
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.uv import _closest
from dsfforza.formats import carbin

from .materials import PANELS, hood_gauge_cover, role

# UPVH roles of the canonical PANELS sections (damage/host.py).
_LID_ROLES = {"hooda": 4, "trunk": 5}
# Canonical rigid root bone names in FH4 Modelbin skeletons (#1272).
_ROOT_BONES = frozenset({"root", "<root>"})
# Exterior part kinds eligible for explicit non-root boneHood/boneTrunk binding.
_LID_EXTERIOR_KINDS = frozenset(
    {
        "hood",
        "trunk",
        "fenders",
        "platform",
        "doors",
        "sideskirts",
        "primarylights",
        "secondarylights",
    }
)
# Stock Hood/Trunk accessory suffixes joined with the lid token (#1272, P0 #2B).
_ROOT_ACCESSORY_SUFFIXES = frozenset(
    {"badge", "emblem", "trim", "vent", "handle", "honeycomb", "diamond", "livery", "custom"}
)
# Stationary bays/frames never bound to moving lids even when packaged under Hood/Trunk.
_STATIONARY_LID_PREFIXES = ("trunkbay", "trunkframe", "enginebay", "storagerbay")
# Wing companion mesh stems that inherit their sibling wing mesh's resolved owner
# (role 5, role 124, or fh4_aero) rather than Voronoi-testing above the trunk.
_WING_COMPANION_PARTS = frozenset(
    {"winglivery", "wingcustom", "wingemblem", "wingbadge", "wingtrim", "wingcustomlivery"}
)
# Physical mounting-base contact radius (0.005 m; compare SEAM_NEAR = 0.003 m vs
# MOUNT_TOUCH = 0.02 m in damage/core.py) and trunk-share threshold for root-boned
# Trunk/wing binding on un-boned/un-animated trunks. At 0.02-0.04 m, non-touching
# wing overhangs above rear quarter panels dilute trunk_share on pedestal wings
# (PON_GTOJudge_69, TOY_MR2GT_95, NIS_SkylineGTR_93); 0.005 m isolates direct base
# contact across all 84 un-boned Trunk/wing FH4 cars (research/hierarchy.md, P0 #2B).
_WING_CONTACT_RADIUS = 0.005
_WING_CONTACT_SHARE = 0.70
# Non-structural lamp/interior section prefixes excluded from competing wing mount
# surfaces so embedded CHMSLs inside spoilers never out-vote the trunk mount.
_WING_NON_STRUCTURAL_PREFIXES = ("taillight", "headlight", "indicator", "primarylights")
# Wheel sections live at the car origin before DSF places them at the hubs.
_WHEEL_SECTIONS = frozenset({"wheel", "rear_wheel"})
# Conservative float64 rounding guard for AABB prefiltering before exact _closest.
_AABB_REL_GUARD = 1.0 + 1e-12
_AABB_ABS_GUARD = 1e-15


@dataclass
class LidSection(carbin.SubSection):
    """Keep the stock bind and any Forzavista identity through split_exposed."""

    lid_bind: tuple = field(compare=False)
    assembly: str | None = field(compare=False)


@dataclass
class FixedWingSection(carbin.SubSection):
    """Keep stock FH4 chassis-mounted fixed rear wing identity through split_exposed."""

    assembly: str | None = field(default=None, compare=False)


def _skin_indices(model, mesh):
    """Positive Skel influences of just this draw. Skin v1.0, research/fh4-import.md (#1218)."""
    # Mesh v1.2 already has the count, but only v1.4+ supplies the buffer ID.
    skin_buffers = getattr(model, "skin_buffers", None)
    if not isinstance(skin_buffers, dict):
        return None
    data = skin_buffers.get(getattr(mesh, "skinning_data_buffer_id", None))
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 16:
        return None
    count, size, stride, fmt = struct.unpack_from("<IIH2xI", data)
    n = getattr(mesh, "skinning_elements_count", 0)
    # DXGI 34 (R16G16_FLOAT): one binary16 (weight, bone index) pair per element.
    if fmt != 34 or stride < 4 * n or size != count * stride or len(data) != 16 + size:
        return None
    ib = getattr(model, "index_buffer", None)
    if ib is None:
        return None
    start, length = mesh.start_index_location, mesh.index_count
    if ib.stride not in (2, 4) or start < 0 or length <= 0 or start + length > ib.length:
        return None
    if (start + length) * ib.stride > len(ib.stream):
        return None
    raw = np.frombuffer(ib.stream, "<u2" if ib.stride == 2 else "<u4", length, start * ib.stride)
    vertices = np.unique(raw).astype(np.int64) + mesh.base_vertex_location
    if vertices[0] < 0 or vertices[-1] >= count:
        return None
    pairs = np.ndarray((count, n, 2), "<f2", data, 16, (stride, 4, 2))[vertices]
    weights = pairs[:, :, 0]
    positive = weights > 0
    # Rounded half weights need not sum to one. Padding carries no bone identity.
    if not np.isfinite(weights).all() or (weights < 0).any() or not positive.any(axis=1).all():
        return None
    indices = pairs[:, :, 1][positive]
    if not np.isfinite(indices).all() or (indices != np.floor(indices)).any():
        return None
    return np.unique(indices).astype(int).tolist()


def _skeleton_lid_ancestor(skeleton, bone_name: str, animated: set[str]) -> str | None:
    """Walk `_skeleton.gr2` parents when a local modelbin omits an intermediate bone."""
    skel_bones = getattr(skeleton, "bones", None)
    if not isinstance(skel_bones, dict) or not bone_name:
        return None
    low = bone_name.casefold()
    cur = bone_name if bone_name in skel_bones else next((k for k in skel_bones if k.casefold() == low), None)
    seen: set[str] = set()
    while cur is not None and cur not in seen and cur in skel_bones:
        seen.add(cur)
        clow = cur.casefold()
        if clow in animated:
            return None
        if clow in ("bonehood", "bonetrunk"):
            return clow
        cur = getattr(skel_bones[cur], "parent", None)
    return None


def _bone_transform(bone) -> tuple | None:
    xf = getattr(bone, "transform", None)
    if xf is None:
        return None
    try:
        return tuple(map(tuple, xf))
    except TypeError:
        return None


def _ancestor_lid(
    bones, index: int, animated: set[str], *, skeleton=None
) -> tuple[str, tuple | None, int | None] | None:
    """Walk local `bone.parent_index` (with `_skeleton.gr2` fallback) to `bonehood`/`bonetrunk`."""
    if not isinstance(bones, (list, tuple)) or not isinstance(index, int) or not 0 <= index < len(bones):
        return None
    seen: set[int] = set()
    start_name = getattr(bones[index], "name", None)
    cur = index
    while 0 <= cur < len(bones) and cur not in seen:
        seen.add(cur)
        bone = bones[cur]
        bname = getattr(bone, "name", None)
        if not isinstance(bname, str):
            return None
        low = bname.casefold()
        if low in animated:
            return None
        if low in ("bonehood", "bonetrunk"):
            xf = _bone_transform(bone)
            return (low, xf, cur) if xf is not None else None
        parent = getattr(bone, "parent_index", -1)
        cur = parent if isinstance(parent, int) else -1
    if skeleton is not None and isinstance(start_name, str) and start_name.casefold() not in _ROOT_BONES:
        lid_key = _skeleton_lid_ancestor(skeleton, start_name, animated)
        if lid_key is not None:
            for bi, bone in enumerate(bones):
                bname = getattr(bone, "name", None)
                if isinstance(bname, str) and bname.casefold() == lid_key:
                    xf = _bone_transform(bone)
                    if xf is not None:
                        return lid_key, xf, bi
            return lid_key, None, None
    return None


def _skinned_lid(model, mesh, kind: str, aero, *, skeleton=None) -> tuple[str, tuple | None] | None:
    indices = _skin_indices(model, mesh)
    if not indices:
        return None
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    if not isinstance(bones, (list, tuple)):
        return None
    # fh4_aero.prepare includes descendants of the moving GR2 tracks.
    animated = {name.casefold() for name in aero.affected_bones} if aero else set()
    owners = {_ancestor_lid(bones, i, animated, skeleton=skeleton) for i in indices}
    if None in owners or len(owners) != 1:
        return None
    (owner,) = owners
    if kind in ("hood", "trunk") and owner[0] != "bone" + kind:
        return None
    return owner[0], owner[1]


def _hood_tach_sibling(part, mat, render_pass):
    # Accept a non-damage rigid gauge face (int_gauges) or clear hood cover
    # (int_simpleglass) on boneHood, without relying on omitted gls_clear slots (#1265, #1304).
    if part.startswith("damage"):
        return False
    tech = role("Hood", part, mat)
    if tech is None:
        return False
    if mat.params.shader_name == "int_gauges":
        return True
    return tech == "dsf_trim_art" and hood_gauge_cover("Hood", part, mat, render_pass)


def _hood_tach_parent(model, mesh, aero=None):
    # The static hood tach needle and hub are direct children of boneHood.
    # Require the same Modelbin, rigid boneHood parent, shared LOD, no active-aero
    # track on either bone, and an emitted rigid hood gauge face or cover (#1265, #1304).
    bones = model.skeleton.bones
    bone = bones[mesh.bone_index]
    parent = bone.parent_index
    if not 0 <= parent < len(bones) or bones[parent].name.casefold() != "bonehood":
        return None
    if aero and {bone.name.casefold(), "bonehood"} & {n.casefold() for n in aero.affected_bones}:
        return None
    for sibling in model.meshes:
        if (
            sibling.bone_index == parent
            and not sibling.skinning_elements_count
            and sibling.levels_of_detail & mesh.levels_of_detail
            and sibling.render_pass & 16
            and sibling.material_id >= 0
        ):
            mat = model.materials[sibling.material_id]
            part = sibling.name.split("_")[0].strip().lower()
            if _hood_tach_sibling(part, mat, sibling.render_pass):
                return bones[parent]
    return None


# Front windscreens and front windscreen banners stay on role 8 / chassis 38.
_FIXED_WINDSCREEN_SECTIONS = frozenset({"glassF", "glassF_fh4"})
_FIXED_WINDSCREEN_PARTS = frozenset({"glassf", "glassfint", "glassflivery", "glassfliveryint"})
# Explicit trunk-spindle parts (e.g. KOE_Agera_11 trunk & trunkglass on boneTrunkSpindle).
_TRUNK_SPINDLE_PARTS = frozenset({"trunk", "trunkglass", "glasstrunk", "trunkglassint"})


def _window_lid_bind(name, tech, model, mesh, *, part="", aero=None, skeleton=None):
    """Rigid Windows/InteriorWindows draws whose bone descends from boneTrunk or boneHood."""
    if name in _FIXED_WINDSCREEN_SECTIONS or part in _FIXED_WINDSCREEN_PARTS:
        return None
    if name != "body" and not name.startswith("glass"):
        return None
    if fm.classify(tech)[1] == fm.LIGHTS and tech != "detail_glass_fh4":
        return None
    if getattr(mesh, "skinning_elements_count", 0):
        return None
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    index = getattr(mesh, "bone_index", None)
    animated = {n.casefold() for n in aero.affected_bones} if aero else set()
    hit = _ancestor_lid(bones, index, animated, skeleton=skeleton)
    if hit is None:
        return None
    return "window", hit[0], hit[1]


def _rigid_lid_bind(kind: str, part: str, model, mesh, bones, *, aero=None, skeleton=None):
    index = getattr(mesh, "bone_index", None)
    if not isinstance(index, int) or not 0 <= index < len(bones):
        return None
    bone = bones[index]
    bname = getattr(bone, "name", None)
    if not isinstance(bname, str):
        return None
    key = bname.casefold()
    if key == "bonetach":
        if kind != "hood" or part != "tach":
            return None
        parent_bone = _hood_tach_parent(model, mesh, aero)
        if parent_bone is None:
            return None
        return kind, parent_bone.name.casefold(), tuple(map(tuple, parent_bone.transform))
    animated = {n.casefold() for n in aero.affected_bones} if aero else set()
    hit = _ancestor_lid(bones, index, animated, skeleton=skeleton)
    if hit is not None:
        return kind, hit[0], hit[1]
    if kind == "trunk" and part in _TRUNK_SPINDLE_PARTS and key == "bonetrunkspindle" and key not in animated:
        xf = _bone_transform(bone)
        return (kind, key, xf) if xf is not None else None
    return None


def _lid_bind(kind, name, tech, model, mesh, *, part="", aero=None, skeleton=None):
    """Rigid lids (#1161), unskinned/skinned lid descendants, cross-kind lid bones, and lid glass."""
    kind = kind.casefold()
    if kind in ("windows", "interiorwindows"):
        return _window_lid_bind(name, tech, model, mesh, part=part, aero=aero, skeleton=skeleton)
    if kind not in _LID_EXTERIOR_KINDS:
        return None
    if name not in (("body", "hooda", "trunk") if kind in ("hood", "trunk") else ("body",)):
        return None
    # Passive covers share the lights atlas but have no emitter binding (#1265).
    if fm.classify(tech)[1] == fm.LIGHTS and tech != "detail_glass_fh4":
        return None
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    if not isinstance(bones, (list, tuple)):
        return None
    if getattr(mesh, "skinning_elements_count", 0):
        if name != "body":
            return None
        hit = _skinned_lid(model, mesh, kind, aero, skeleton=skeleton)
        return (kind, hit[0], hit[1]) if hit is not None else None
    return _rigid_lid_bind(kind, part, model, mesh, bones, aero=aero, skeleton=skeleton)


def _lid_owners(body) -> tuple[dict[tuple, set[int]], dict[str, set[int]]]:
    exact = defaultdict(set)
    by_bone = defaultdict(set)
    for section in body:
        if section.name in _LID_ROLES:
            role_id = _LID_ROLES[section.name]
            for sub in section.subsections:
                if isinstance(sub, LidSection):
                    _, bone, transform = sub.lid_bind
                    exact[(bone, transform)].add(role_id)
                    by_bone[bone].add(role_id)
    return exact, by_bone


def _resolve_owner_roles(exact: dict[tuple, set[int]], by_bone: dict[str, set[int]], bone: str, transform) -> set[int]:
    if transform is None:
        return by_bone.get(bone, set())
    return exact.get((bone, transform), set())


def glass_lid_role(body, section_name: str = "glassR") -> int | None:
    """Unique UPVH lid role (4 or 5) owning rigid LidSection window panes in `section_name`."""
    exact, by_bone = _lid_owners(body)
    if not exact:
        return None
    found: set[int] = set()
    for section in body:
        if section.name != section_name:
            continue
        for sub in section.subsections:
            if sub.material != "window":
                continue
            if not isinstance(sub, LidSection):
                return None
            kind, bone, transform = sub.lid_bind
            if kind != "window":
                continue
            roles = _resolve_owner_roles(exact, by_bone, bone, transform)
            if roles and len(roles) == 1:
                found.update(roles)
            else:
                return None
    return next(iter(found)) if len(found) == 1 else None


def lid_accessories(body, sections, lod):
    """Match across emitted exterior LODs, independent of attachment order and host."""
    exact, by_bone = _lid_owners(body)
    for section in sections:
        if section.name in _LID_ROLES:
            continue
        for sub in section.subsections:
            if sub.lod == lod and isinstance(sub, LidSection):
                kind, bone, transform = sub.lid_bind
                roles = _resolve_owner_roles(exact, by_bone, bone, transform)
                if kind in ("hood", "trunk"):
                    if section.name == "body":
                        lid_role = _LID_ROLES[PANELS[kind]]
                        if roles == {lid_role}:
                            yield sub, lid_role
                elif (kind == "window" or section.name == "body") and roles and len(roles) == 1:
                    yield sub, next(iter(roles))


def _animated_lids(archive) -> set[str]:
    """Lids with opening or closing GR2 clips in the car archive (#1272)."""
    namelist = getattr(archive, "namelist", None)
    if not callable(namelist):
        return set()
    animated = set()
    for member in namelist():
        low = member.lower()
        if low.startswith("animations/") and low.endswith(".gr2"):
            for kind in ("hood", "trunk"):
                if kind in low:
                    animated.add(kind)
    return animated


def _is_root_draw(model, mesh) -> bool:
    """True for an unskinned rigid draw bound to the skeleton root."""
    if getattr(mesh, "skinning_elements_count", 0):
        return False
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    idx = getattr(mesh, "bone_index", None)
    if not isinstance(bones, (list, tuple)) or not isinstance(idx, int) or not 0 <= idx < len(bones):
        return False
    bname = getattr(bones[idx], "name", None)
    return isinstance(bname, str) and bname.casefold() in _ROOT_BONES


def _mesh_tokens(mesh_name: str) -> list[str]:
    if not isinstance(mesh_name, str) or not mesh_name:
        return []
    return [seg.split("_")[0].strip().lower() for seg in mesh_name.split("|")]


def _attachment_stem(model) -> str:
    att = getattr(model, "attachment", None)
    if isinstance(att, tuple) and len(att) >= 2 and isinstance(att[1], str):
        return PureWindowsPath(att[1]).stem.lower().split("_")[0]
    return ""


def _attachment_path(model) -> str | None:
    att = getattr(model, "attachment", None)
    if isinstance(att, tuple) and len(att) >= 2 and isinstance(att[1], str):
        return att[1]
    return None


def _is_root_accessory_token(tok: str, kind: str) -> bool:
    if not tok or tok.startswith(_STATIONARY_LID_PREFIXES):
        return False
    if kind == "trunk" and tok.startswith("wiperbase"):
        return True
    return tok in {kind + suffix for suffix in _ROOT_ACCESSORY_SUFFIXES}


def _root_accessory_tokens(mesh_name: str, kind: str) -> bool:
    """True when every |-joined mesh token is <lid> or an eligible accessory, with at least one accessory."""
    tokens = _mesh_tokens(mesh_name)
    return (
        bool(tokens)
        and all(tok == kind or _is_root_accessory_token(tok, kind) for tok in tokens)
        and any(tok != kind for tok in tokens)
    )


def _tri_geometry(tris: np.ndarray) -> tuple:
    """Precompute AABBs and component/edge arrays for exact point-to-triangle distance."""
    lo = tris.min(axis=1)
    hi = tris.max(axis=1)
    ax, ay, az = tris[:, 0, 0], tris[:, 0, 1], tris[:, 0, 2]
    bx, by, bz = tris[:, 1, 0], tris[:, 1, 1], tris[:, 1, 2]
    cx, cy, cz = tris[:, 2, 0], tris[:, 2, 1], tris[:, 2, 2]
    edges = (bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az)
    return lo, hi, (ax, ay, az, bx, by, bz, cx, cy, cz), edges


def _point_aabb_d2(p: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    dx = np.maximum(np.maximum(lo[:, 0] - p[0], 0.0), p[0] - hi[:, 0])
    dy = np.maximum(np.maximum(lo[:, 1] - p[1], 0.0), p[1] - hi[:, 1])
    dz = np.maximum(np.maximum(lo[:, 2] - p[2], 0.0), p[2] - hi[:, 2])
    return dx * dx + dy * dy + dz * dz


def _closest_subset(p: np.ndarray, corners: tuple, edges: tuple, idx: np.ndarray | None = None) -> float:
    if idx is None:
        return float(_closest(p, *corners, edges)[0].min())
    c = tuple(arr[idx] for arr in corners)
    e = tuple(arr[idx] for arr in edges)
    return float(_closest(p, *c, e)[0].min())


def _min_dist2_to_triangles(points: np.ndarray, geom: tuple) -> np.ndarray:
    """Exact minimum squared Euclidean distance from each point to a triangle soup."""
    lo, hi, corners, edges = geom
    n = len(lo)
    out = np.empty(len(points), dtype=np.float64)
    for i, p in enumerate(points):
        if n <= 16:
            out[i] = _closest_subset(p, corners, edges)
            continue
        box_d2 = _point_aabb_d2(p, lo, hi)
        near = np.argpartition(box_d2, 8)[:8]
        ub = _closest_subset(p, corners, edges, near)
        cand = np.flatnonzero(box_d2 <= ub * _AABB_REL_GUARD + _AABB_ABS_GUARD)
        out[i] = ub if not len(cand) else _closest_subset(p, corners, edges, cand)
    return out


def _any_competing_closer_or_equal(points: np.ndarray, lid_d2: np.ndarray, comp_geom: tuple) -> bool:
    """True when any query point has a competing triangle at distance <= its lid distance."""
    lo, hi, corners, edges = comp_geom
    r_max = float(np.sqrt(lid_d2.max())) + 1e-6
    pmin = points.min(axis=0) - r_max
    pmax = points.max(axis=0) + r_max
    idx = np.flatnonzero(
        (hi[:, 0] >= pmin[0])
        & (lo[:, 0] <= pmax[0])
        & (hi[:, 1] >= pmin[1])
        & (lo[:, 1] <= pmax[1])
        & (hi[:, 2] >= pmin[2])
        & (lo[:, 2] <= pmax[2])
    )
    if not len(idx):
        return False
    sub_lo, sub_hi = lo[idx], hi[idx]
    sub_corners = tuple(arr[idx] for arr in corners)
    sub_edges = tuple(arr[idx] for arr in edges)
    # Test the furthest points from the lid first for immediate rejection of stationary draws.
    for i in np.argsort(-lid_d2):
        p = points[i]
        thresh = lid_d2[i]
        box_d2 = _point_aabb_d2(p, sub_lo, sub_hi)
        cand = np.flatnonzero(box_d2 <= thresh * _AABB_REL_GUARD + _AABB_ABS_GUARD)
        if len(cand) and _closest_subset(p, sub_corners, sub_edges, cand) <= thresh:
            return True
    return False


def _sub_triangles(xyz: np.ndarray, sub, *, need_points: bool) -> tuple[np.ndarray, np.ndarray | None]:
    """Return (triangles (T,3,3), query_points (V+T,3) or None) for a subsection."""
    tri_idx = sub.tri_array()
    if not len(tri_idx):
        return np.empty((0, 3, 3), dtype=np.float64), None
    tris = np.asarray(xyz[tri_idx], dtype=np.float64)
    if not need_points:
        return tris, None
    used = np.unique(tri_idx)
    pts = np.vstack((np.asarray(xyz[used], dtype=np.float64), tris.mean(axis=1)))
    return tris, pts


def _is_promotable_lid_sub(sub) -> bool:
    """True for plain, DrivingSection, or FenderSection draws eligible for LidSection promotion."""
    return type(sub) in (carbin.SubSection, fh4_forzavista.DrivingSection) or type(sub).__name__ == "FenderSection"


def _promote_subsections(section, target_ids: set[int], bind_key: tuple) -> None:
    """Replace eligible plain/DrivingSection/FenderSection subsections in-place with LidSection."""
    for i, sub in enumerate(section.subsections):
        if id(sub) in target_ids and _is_promotable_lid_sub(sub):
            section.subsections[i] = LidSection(
                sub.material,
                sub.lod,
                sub.index_type,
                sub.uv_transform,
                sub.indices,
                bind_key,
                getattr(sub, "assembly", None),
            )


def _promote_fixed_wings(section, target_ids: set[int]) -> None:
    """Replace eligible plain/DrivingSection subsections in-place with FixedWingSection."""
    for i, sub in enumerate(section.subsections):
        if id(sub) in target_ids and type(sub) in (carbin.SubSection, fh4_forzavista.DrivingSection):
            section.subsections[i] = FixedWingSection(
                sub.material,
                sub.lod,
                sub.index_type,
                sub.uv_transform,
                sub.indices,
                getattr(sub, "assembly", None),
            )


def _unique_boned_lid_key(section: carbin.Section | None) -> tuple[str, object] | None:
    """Return the unique `(bone, transform)` of existing boned `LidSection` draws in `section`."""
    if section is None:
        return None
    keys = {sub.lid_bind[1:] for sub in section.subsections if isinstance(sub, LidSection)}
    return next(iter(keys)) if len(keys) == 1 else None


def _is_wing_companion_part(part: str, stem: str) -> bool:
    return part in _WING_COMPANION_PARTS or (stem in _WING_COMPANION_PARTS and part == stem)


def _is_trunk_wing_draw(kind: str, ext_name: str, part: str, stem: str) -> bool:
    if kind != "trunk" or ext_name != "body":
        return False
    if part.startswith("wingmirror") or stem.startswith("wingmirror"):
        return False
    return part.startswith("wing") or stem.startswith("wing")


def _min_dist2_within_radius(points: np.ndarray, tris: np.ndarray, radius: float) -> np.ndarray:
    """Exact minimum squared distance to `tris` for points within `radius`, else `+inf`."""
    out = np.full(len(points), np.inf, dtype=np.float64)
    if not len(tris) or not len(points):
        return out
    lo = tris.min(axis=1)
    hi = tris.max(axis=1)
    pmin = points.min(axis=0) - radius
    pmax = points.max(axis=0) + radius
    idx = np.flatnonzero(
        (hi[:, 0] >= pmin[0])
        & (lo[:, 0] <= pmax[0])
        & (hi[:, 1] >= pmin[1])
        & (lo[:, 1] <= pmax[1])
        & (hi[:, 2] >= pmin[2])
        & (lo[:, 2] <= pmax[2])
    )
    if not len(idx):
        return out
    sub_lo, sub_hi, sub_corners, sub_edges = _tri_geometry(tris[idx])
    t_lo = sub_lo.min(axis=0) - radius
    t_hi = sub_hi.max(axis=0) + radius
    in_box = np.flatnonzero(
        (points[:, 0] >= t_lo[0])
        & (points[:, 0] <= t_hi[0])
        & (points[:, 1] >= t_lo[1])
        & (points[:, 1] <= t_hi[1])
        & (points[:, 2] >= t_lo[2])
        & (points[:, 2] <= t_hi[2])
    )
    r2 = radius * radius
    thresh = r2 * _AABB_REL_GUARD + _AABB_ABS_GUARD
    for i in in_box:
        box_d2 = _point_aabb_d2(points[i], sub_lo, sub_hi)
        cand = np.flatnonzero(box_d2 <= thresh)
        if len(cand):
            d2 = _closest_subset(points[i], sub_corners, sub_edges, cand)
            if d2 <= r2:
                out[i] = d2
    return out


def _is_non_structural_wing_competitor(section_name: str) -> bool:
    low = section_name.lower()
    return low == "interior" or low.startswith(_WING_NON_STRUCTURAL_PREFIXES)


def _wing_touches_trunk(sections: dict[str, carbin.Section], wing_subs: list, excluded_ids: set[int]) -> bool:
    """True when >= 70% of finest-LOD wing contact points within 0.005 m sit strictly closer to trunk."""
    if not wing_subs or "trunk" not in sections or "body" not in sections:
        return False
    finest = min(sub.lod for sub in wing_subs)
    finest_ids = {id(sub) for sub in wing_subs if sub.lod == finest}
    by_lod = _collect_exterior_triangles(sections, {finest}, finest_ids)
    entries = by_lod.get(finest, ())
    lid_ids = _lid_surface_ids("trunk", sections)
    trunk_tris = [tris for _, oid, tris, _ in entries if oid in lid_ids]
    if not trunk_tris:
        return False
    pts_list = [pts for _, sid, _, pts in entries if sid in finest_ids and pts is not None]
    if not pts_list:
        return False
    pts = pts_list[0] if len(pts_list) == 1 else np.vstack(pts_list)
    comp_tris = [
        tris
        for name, sid, tris, _ in entries
        if sid not in lid_ids and sid not in excluded_ids and not _is_non_structural_wing_competitor(name)
    ]
    trunk_d2 = _min_dist2_within_radius(pts, np.concatenate(trunk_tris, axis=0), _WING_CONTACT_RADIUS)
    if comp_tris:
        comp_d2 = _min_dist2_within_radius(pts, np.concatenate(comp_tris, axis=0), _WING_CONTACT_RADIUS)
    else:
        comp_d2 = np.full(len(pts), np.inf, dtype=np.float64)
    contact = np.isfinite(trunk_d2) | np.isfinite(comp_d2)
    if not contact.any():
        return False
    return float((trunk_d2[contact] < comp_d2[contact]).mean()) >= _WING_CONTACT_SHARE


class RootLidTracker:
    """Bind root Hood/Trunk accessories via strict Voronoi, carry forward coarse-LOD lid
    binds, mount un-boned trunk wings via surface contact, and tag fixed rear wings (#1272, P0 #2B)."""

    def __init__(self, archive=None):
        self.animated: set[str] = _animated_lids(archive)
        self.boned_lids: set[str] = set()
        self.root_skins: dict[str, list] = {"hood": [], "trunk": []}
        self.candidates: dict[str, dict[str, list]] = {"hood": defaultdict(list), "trunk": defaultdict(list)}
        self.part_tokens: dict[str, dict[str, set[str]]] = {"hood": defaultdict(set), "trunk": defaultdict(set)}
        self.vetoed_parts: dict[str, set[str]] = {"hood": set(), "trunk": set()}
        self._lod1_binds: dict[tuple[str, str, str, str], set] = defaultdict(set)
        self._coarse_root_draws: list[tuple[str, str, tuple[str, ...], str, object]] = []
        self._promoted_coarse_ids: set[int] = set()
        self.boned_wing_binds: set[tuple] = set()
        self.trunk_wing_subs: list[tuple[object, bool]] = []  # (sub, is_root)
        self.wing_companions: list[tuple[object, bool]] = []  # (sub, is_root)

    @property
    def excluded(self) -> set[str]:
        return self.animated | self.boned_lids

    def record(self, kind, ext_name, ext_tech, model, mesh, part, lid_bind, subs, *, mat_name: str = "") -> None:
        if not subs:
            return
        k = kind.casefold()
        is_root = _is_root_draw(model, mesh)
        is_light = fm.classify(ext_tech)[1] == fm.LIGHTS and ext_tech != "detail_glass_fh4"
        self._record_coarse_tracking(
            ext_name, model, mesh, part, lid_bind, subs, mat_name, is_light=is_light, is_root=is_root
        )
        if ext_name in _LID_ROLES:
            target = "hood" if ext_name == "hooda" else "trunk"
            if lid_bind is not None or not is_root:
                self.boned_lids.add(target)
            elif k == target and part == target and not is_light:
                self.root_skins[target].extend(subs)
            return
        if is_light or ext_name != "body":
            return
        self._record_body_draw(k, model, mesh, part, lid_bind, subs, is_root=is_root)

    def _record_body_draw(self, k: str, model, mesh, part: str, lid_bind, subs, *, is_root: bool) -> None:
        stem = _attachment_stem(model)
        if lid_bind is not None:
            if _is_trunk_wing_draw(k, "body", part, stem) and not _is_wing_companion_part(part, stem):
                self.boned_wing_binds.add(lid_bind)
            return
        eligible = [s for s in subs if type(s) in (carbin.SubSection, fh4_forzavista.DrivingSection)]
        if k == "trunk" and _is_wing_companion_part(part, stem):
            self.wing_companions.extend((s, is_root) for s in eligible)
            return
        if _is_trunk_wing_draw(k, "body", part, stem):
            self.trunk_wing_subs.extend((s, is_root) for s in eligible)
            return
        if k in ("hood", "trunk"):
            tokens = _mesh_tokens(getattr(mesh, "name", ""))
            acc_toks = {tok for tok in tokens if _is_root_accessory_token(tok, k)}
            if is_root and _root_accessory_tokens(getattr(mesh, "name", ""), k):
                if eligible:
                    self.candidates[k][part].extend(eligible)
                    self.part_tokens[k][part].update(acc_toks)
            elif acc_toks:
                # Any rejected draw carrying a lid-accessory token vetoes standalone
                # coarser-LOD draws of that token so ownership never splits across LODs.
                self.vetoed_parts[k].update(acc_toks)

    def _record_coarse_tracking(
        self,
        ext_name: str,
        model,
        mesh,
        part: str,
        lid_bind,
        subs,
        mat_name: str,
        *,
        is_light: bool,
        is_root: bool,
    ) -> None:
        if is_light:
            return
        att_path = _attachment_path(model)
        if not att_path:
            return
        tokens = _mesh_tokens(getattr(mesh, "name", "")) or ([part] if part else [])
        if not tokens:
            return
        for sub in subs:
            if sub.lod == 1:
                for tok in tokens:
                    self._lod1_binds[(att_path, tok, mat_name, ext_name)].add(lid_bind)
            elif sub.lod > 1 and lid_bind is None and is_root and _is_promotable_lid_sub(sub):
                self._coarse_root_draws.append((ext_name, att_path, tuple(tokens), mat_name, sub))

    def _propagate_coarse_lid_binds(self, sections: dict[str, carbin.Section]) -> None:
        by_sec_bind: dict[tuple[str, tuple], set[int]] = defaultdict(set)
        for ext_name, att_path, tokens, mat_name, sub in self._coarse_root_draws:
            if ext_name not in sections:
                continue
            binds = None
            for tok in tokens:
                found = self._lod1_binds.get((att_path, tok, mat_name, ext_name))
                if not found or len(found) != 1:
                    binds = None
                    break
                val = next(iter(found))
                if val is None or (binds is not None and val != binds):
                    binds = None
                    break
                binds = val
            if binds is not None:
                by_sec_bind[(ext_name, binds)].add(id(sub))
                self._promoted_coarse_ids.add(id(sub))
        for (ext_name, bind_key), target_ids in by_sec_bind.items():
            _promote_subsections(sections[ext_name], target_ids, bind_key)

    def _eligible_candidates(self, kind: str) -> dict[str, list]:
        vetoed = self.vetoed_parts[kind]
        out: dict[str, list] = {}
        for p, subs in self.candidates[kind].items():
            if p in vetoed or (self.part_tokens[kind][p] & vetoed):
                continue
            rem = [s for s in subs if id(s) not in self._promoted_coarse_ids]
            if rem:
                out[p] = rem
        return out

    def _lid_bind_target(self, kind: str, sections: dict[str, carbin.Section]) -> tuple[tuple, bool] | None:
        """Return `(bind_key, promote_skin)` for `kind`, or None if ineligible."""
        target_sec = PANELS[kind]
        if target_sec not in sections:
            return None
        if kind in self.boned_lids:
            boned = _unique_boned_lid_key(sections[target_sec])
            return ((kind, boned[0], boned[1]), False) if boned is not None else None
        if kind in self.animated or not self.root_skins[kind]:
            return None
        return (kind, "root", (kind,)), True

    def bind(self, sections: dict[str, carbin.Section]) -> None:
        self._propagate_coarse_lid_binds(sections)
        active_by_kind: dict[str, tuple[dict[str, list], tuple, bool]] = {}
        for k in ("hood", "trunk"):
            target = self._lid_bind_target(k, sections)
            if target is not None and (cands := self._eligible_candidates(k)):
                active_by_kind[k] = (cands, target[0], target[1])
        if active_by_kind:
            lods_needed = {
                sub.lod for cands, _, _ in active_by_kind.values() for subs in cands.values() for sub in subs
            }
            cand_ids = {id(sub) for cands, _, _ in active_by_kind.values() for subs in cands.values() for sub in subs}
            by_lod = _collect_exterior_triangles(sections, lods_needed, cand_ids)
            for k, (parts_map, bind_key, promote_skin) in active_by_kind.items():
                self._resolve_lid(k, parts_map, sections, by_lod, bind_key=bind_key, promote_skin=promote_skin)
        self._resolve_wings(sections)

    def _resolve_lid(
        self,
        kind: str,
        parts_map: dict[str, list],
        sections: dict[str, carbin.Section],
        by_lod: dict,
        *,
        bind_key: tuple,
        promote_skin: bool,
    ) -> None:
        target_sec = PANELS[kind]
        lid_ids = _lid_surface_ids(target_sec, sections)
        d2_lid, pts_map = _lid_distances(lid_ids, parts_map, by_lod)
        active = _voronoi_fixed_point(kind, lid_ids, parts_map, d2_lid, pts_map, by_lod)
        if not active:
            return
        if promote_skin:
            skin_ids = {id(s) for s in self.root_skins[kind]}
            _promote_subsections(sections[target_sec], skin_ids, bind_key)
        cand_ids = {id(s) for p in active for s in parts_map[p]}
        _promote_subsections(sections["body"], cand_ids, bind_key)

    def _resolve_wings(self, sections: dict[str, carbin.Section]) -> None:
        """Bind root trunk wings via 0.005 m base contact on un-boned trunks, tag fixed rear
        wings as FixedWingSection, and route wing companions to their sibling wing's owner."""
        if "body" not in sections:
            return
        has_aero_wings = any(name.startswith("wing_fh4_") for name in sections)
        primary = [(s, r) for s, r in self.trunk_wing_subs if id(s) not in self._promoted_coarse_ids]
        companions = [(s, r) for s, r in self.wing_companions if id(s) not in self._promoted_coarse_ids]
        if not primary and not companions:
            return
        unboned_trunk = (
            "trunk" not in self.boned_lids
            and "trunk" not in self.animated
            and bool(self.root_skins["trunk"])
            and "trunk" in sections
        )
        owner_kind: str | None = None
        owner_val = None
        if primary:
            prim_subs = [s for s, _ in primary]
            prim_ids = {id(s) for s in prim_subs}
            comp_ids = {id(s) for s, _ in companions}
            finest_lod = min(s.lod for s in prim_subs)
            finest_all_root = all(r for s, r in primary if s.lod == finest_lod)
            if (
                not has_aero_wings
                and unboned_trunk
                and finest_all_root
                and _wing_touches_trunk(sections, prim_subs, prim_ids | comp_ids)
            ):
                bind_key = ("trunk", "root", ("trunk",))
                _promote_subsections(sections["trunk"], {id(s) for s in self.root_skins["trunk"]}, bind_key)
                _promote_subsections(sections["body"], prim_ids, bind_key)
                owner_kind, owner_val = "lid", bind_key
            elif not has_aero_wings:
                _promote_fixed_wings(sections["body"], prim_ids)
                owner_kind = "fixed"
        elif len(self.boned_wing_binds) == 1:
            owner_kind, owner_val = "lid", next(iter(self.boned_wing_binds))
        elif not has_aero_wings and companions:
            # Cars whose sole wing mesh is named wingCustom (e.g. BMW_M3GTR_05).
            comp_subs = [s for s, _ in companions]
            comp_ids = {id(s) for s in comp_subs}
            finest_lod = min(s.lod for s in comp_subs)
            finest_all_root = all(r for s, r in companions if s.lod == finest_lod)
            if unboned_trunk and finest_all_root and _wing_touches_trunk(sections, comp_subs, comp_ids):
                bind_key = ("trunk", "root", ("trunk",))
                _promote_subsections(sections["trunk"], {id(s) for s in self.root_skins["trunk"]}, bind_key)
                _promote_subsections(sections["body"], comp_ids, bind_key)
            else:
                _promote_fixed_wings(sections["body"], comp_ids)
            return

        if not companions:
            return
        comp_ids = {id(s) for s, _ in companions}
        if owner_kind == "lid":
            _promote_subsections(sections["body"], comp_ids, owner_val)
        elif owner_kind == "fixed":
            _promote_fixed_wings(sections["body"], comp_ids)


def _collect_exterior_triangles(sections: dict[str, carbin.Section], lods: set[int], cand_ids: set[int]) -> dict:
    """Decode triangles once per exterior (non-wheel) subsection at needed LODs."""
    by_lod: dict[int, list[tuple[str, int, np.ndarray, np.ndarray | None]]] = defaultdict(list)
    for name, sec in sections.items():
        if name in _WHEEL_SECTIONS:
            continue
        xyz_cache: dict[int, np.ndarray] = {}
        for sub in sec.subsections:
            if sub.lod not in lods:
                continue
            pool = sec.vertices_for(sub)
            pid = id(pool)
            if pid not in xyz_cache:
                xyz_cache[pid] = carbin.pool_arrays(pool)[0]
            tris, pts = _sub_triangles(xyz_cache[pid], sub, need_points=id(sub) in cand_ids)
            if len(tris):
                by_lod[sub.lod].append((name, id(sub), tris, pts))
    return by_lod


def _lid_surface_ids(target_sec: str, sections: dict[str, carbin.Section]) -> set[int]:
    """Subsections already moving with `target_sec` (its skin plus existing lid-bound draws)."""
    lid_role = _LID_ROLES[target_sec]
    ids = {id(s) for s in sections[target_sec].subsections}
    exact, by_bone = _lid_owners(list(sections.values()))
    if not exact:
        return ids
    for sec in sections.values():
        for sub in sec.subsections:
            if isinstance(sub, LidSection):
                _, bone, xf = sub.lid_bind
                if _resolve_owner_roles(exact, by_bone, bone, xf) == {lid_role}:
                    ids.add(id(sub))
    return ids


def _lid_distances(lid_ids: set[int], parts_map: dict[str, list], by_lod: dict) -> tuple[dict, dict]:
    """Precompute exact point-to-lid squared distances for every candidate subsection."""
    lid_geoms = {}
    pts_map = {sid: pts for entries in by_lod.values() for _, sid, _, pts in entries if pts is not None}
    for lod, entries in by_lod.items():
        lid_tris = [tris for _, oid, tris, _ in entries if oid in lid_ids]
        if lid_tris:
            lid_geoms[lod] = _tri_geometry(np.concatenate(lid_tris, axis=0))
    d2_lid = {}
    for subs in parts_map.values():
        for sub in subs:
            sid = id(sub)
            geom = lid_geoms.get(sub.lod)
            pts = pts_map.get(sid)
            d2_lid[sid] = None if geom is None or pts is None else _min_dist2_to_triangles(pts, geom)
    return d2_lid, pts_map


def _voronoi_fixed_point(
    kind: str, lid_ids: set[int], parts_map: dict[str, list], d2_lid: dict, pts_map: dict, by_lod: dict
) -> set[str]:
    """Greatest fixed point of unanimous strict Voronoi proximity over (kind, part) groups.

    Paint-skin decal overlays (`<lid>livery`) sit ~0.5 mm off the lid paint, so any 3D
    `<lid>vent`/`<lid>trim` bezel resting on the lid intersects the decal plane; test
    `<lid>livery` against non-candidate exterior geometry while keeping the full fixed
    point over all 3D accessory candidates.
    """
    livery_part = kind + "livery"
    all_cand_ids = {id(s) for subs in parts_map.values() for s in subs}
    livery_ok = False
    if livery_part in parts_map:
        livery_ok = _part_passes_voronoi(parts_map[livery_part], lid_ids | all_cand_ids, d2_lid, pts_map, by_lod, {})
    active = {p for p in parts_map if p != livery_part}
    livery_ids = {id(s) for s in parts_map[livery_part]} if livery_ok else set()
    while active:
        excluded = lid_ids | livery_ids | {id(s) for p in active for s in parts_map[p]}
        comp_cache: dict[int, tuple | None] = {}
        next_active = {
            p for p in active if _part_passes_voronoi(parts_map[p], excluded, d2_lid, pts_map, by_lod, comp_cache)
        }
        if next_active == active:
            break
        active = next_active
    if livery_ok:
        active.add(livery_part)
    return active


def _part_passes_voronoi(
    subs: list,
    excluded_ids: set[int],
    d2_lid: dict,
    pts_map: dict,
    by_lod: dict,
    comp_cache: dict[int, tuple | None],
) -> bool:
    for sub in subs:
        sid = id(sub)
        d2 = d2_lid.get(sid)
        if d2 is None:
            return False
        lod = sub.lod
        if lod not in comp_cache:
            comp_tris = [tris for _, oid, tris, _ in by_lod.get(lod, ()) if oid not in excluded_ids]
            comp_cache[lod] = _tri_geometry(np.concatenate(comp_tris, axis=0)) if comp_tris else None
        comp_geom = comp_cache[lod]
        if comp_geom is not None and _any_competing_closer_or_equal(pts_map[sid], d2, comp_geom):
            return False
    return True
