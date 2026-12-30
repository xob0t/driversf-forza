"""Bind bonnet and boot accessories to their moving panels."""

from __future__ import annotations

import struct
from collections import defaultdict
from dataclasses import dataclass, field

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
# Stock Hood/Trunk accessory suffixes joined with the lid token (#1272).
_ROOT_ACCESSORY_SUFFIXES = frozenset({"badge", "emblem", "trim", "vent", "handle", "honeycomb", "diamond"})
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


def _skin_indices(model, mesh):
    """Positive Skel influences of just this draw. Skin v1.0, research/fh4-import.md (#1218)."""
    # Mesh v1.2 already has the count, but only v1.4+ supplies the buffer ID.
    data = model.skin_buffers.get(getattr(mesh, "skinning_data_buffer_id", None))
    if data is None or len(data) < 16:
        return None
    count, size, stride, fmt = struct.unpack_from("<IIH2xI", data)
    n = mesh.skinning_elements_count
    # DXGI 34 (R16G16_FLOAT): one binary16 (weight, bone index) pair per element.
    if fmt != 34 or stride < 4 * n or size != count * stride or len(data) != 16 + size:
        return None
    ib = model.index_buffer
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


def _ancestor(bones, index, animated):
    seen = set()
    while 0 <= index < len(bones) and index not in seen:
        seen.add(index)
        bone = bones[index]
        name = bone.name.casefold()
        if name in animated:
            return None
        if name in ("bonehood", "bonetrunk"):
            return index
        index = getattr(bone, "parent_index", -1)
    return None


def _wing_lid(model, mesh, kind, aero):
    indices = _skin_indices(model, mesh)
    if indices is None:
        return None
    bones = model.skeleton.bones
    # fh4_aero.prepare includes descendants of the moving GR2 tracks.
    animated = {name.casefold() for name in aero.affected_bones} if aero else set()
    owners = {_ancestor(bones, i, animated) for i in indices}
    if None in owners or len(owners) != 1:
        return None
    (index,) = owners
    return index if bones[index].name.casefold() == "bone" + kind else None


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


def _window_lid_bind(name, tech, model, mesh, *, part="", aero=None):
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
    if not isinstance(bones, (list, tuple)) or not isinstance(index, int) or not 0 <= index < len(bones):
        return None
    animated = {n.casefold() for n in aero.affected_bones} if aero else set()
    anc = _ancestor(bones, index, animated)
    if anc is None:
        return None
    bone = bones[anc]
    return "window", bone.name.casefold(), tuple(map(tuple, bone.transform))


def _lid_bind(kind, name, tech, model, mesh, *, part="", aero=None):
    """Rigid lids (#1161), hood tach needles (#1265, #1304), single-lid wings (#1218) and lid glass."""
    kind = kind.casefold()
    if kind in ("windows", "interiorwindows"):
        return _window_lid_bind(name, tech, model, mesh, part=part, aero=aero)
    if kind not in ("hood", "trunk") or name not in ("body", "hooda", "trunk"):
        return None
    # Passive covers share the lights atlas but have no emitter binding (#1265).
    if fm.classify(tech)[1] == fm.LIGHTS and tech != "detail_glass_fh4":
        return None
    bones = model.skeleton.bones
    index = mesh.bone_index
    if mesh.skinning_elements_count:
        if name != "body" or not part.startswith("wing"):
            return None
        index = _wing_lid(model, mesh, kind, aero)
    if index is None or not 0 <= index < len(bones):
        return None
    bone = bones[index]
    if kind == "hood" and part == "tach" and bone.name.casefold() == "bonetach":
        bone = _hood_tach_parent(model, mesh, aero)
        if bone is None:
            return None
    key = bone.name.casefold()
    if key not in ("bonehood", "bonetrunk"):
        if kind == "trunk" and part in _TRUNK_SPINDLE_PARTS and key == "bonetrunkspindle":
            animated = {n.casefold() for n in aero.affected_bones} if aero else set()
            if key in animated:
                return None
            return kind, key, tuple(map(tuple, bone.transform))
        return None
    return kind, key, tuple(map(tuple, bone.transform))


def _lid_owners(body) -> dict[tuple, set[int]]:
    owners = defaultdict(set)
    for section in body:
        if section.name in _LID_ROLES:
            for sub in section.subsections:
                if isinstance(sub, LidSection):
                    owners[sub.lid_bind[1:]].add(_LID_ROLES[section.name])
    return owners


def glass_lid_role(body, section_name: str = "glassR") -> int | None:
    """Unique UPVH lid role (4 or 5) owning rigid LidSection window panes in `section_name`."""
    owners = _lid_owners(body)
    if not owners:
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
            roles = owners.get((bone, transform))
            if roles and len(roles) == 1:
                found.update(roles)
            else:
                return None
    return next(iter(found)) if len(found) == 1 else None


def lid_accessories(body, sections, lod):
    """Match across emitted exterior LODs, independent of attachment order and host."""
    owners = _lid_owners(body)
    for section in sections:
        if section.name in _LID_ROLES:
            continue
        for sub in section.subsections:
            if sub.lod == lod and isinstance(sub, LidSection):
                kind, bone, transform = sub.lid_bind
                if kind == "window":
                    roles = owners.get((bone, transform))
                    if roles and len(roles) == 1:
                        yield sub, next(iter(roles))
                elif section.name == "body":
                    role = _LID_ROLES[PANELS[kind]]
                    if owners.get((bone, transform)) == {role}:
                        yield sub, role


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
    if mesh.skinning_elements_count:
        return False
    bones = model.skeleton.bones
    return 0 <= mesh.bone_index < len(bones) and bones[mesh.bone_index].name.casefold() in _ROOT_BONES


def _mesh_tokens(mesh_name: str) -> list[str]:
    return [seg.split("_")[0].strip().lower() for seg in mesh_name.split("|")]


def _root_accessory_tokens(mesh_name: str, kind: str) -> bool:
    """True when every |-joined mesh token is <lid> or <lid><suffix>, with at least one accessory."""
    allowed = {kind} | {kind + suffix for suffix in _ROOT_ACCESSORY_SUFFIXES}
    tokens = _mesh_tokens(mesh_name)
    return bool(tokens) and all(tok in allowed for tok in tokens) and any(tok != kind for tok in tokens)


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


def _promote_subsections(section, target_ids: set[int], bind_key: tuple) -> None:
    """Replace eligible plain/DrivingSection subsections in-place with LidSection."""
    for i, sub in enumerate(section.subsections):
        if id(sub) in target_ids and type(sub) in (carbin.SubSection, fh4_forzavista.DrivingSection):
            section.subsections[i] = LidSection(
                sub.material,
                sub.lod,
                sub.index_type,
                sub.uv_transform,
                sub.indices,
                bind_key,
                getattr(sub, "assembly", None),
            )


class RootLidTracker:
    """Bind un-boned root Hood/Trunk accessories via unanimous strict Voronoi proximity (#1272).

    Only un-boned, un-animated canonical ``hood``/``trunk`` skins are eligible; boned (#1161)
    and animated lids are never overridden. Candidate ``body`` draws with joined
    ``<lid> + badge/emblem/trim/vent/handle/honeycomb/diamond`` mesh tokens are grouped by
    ``(kind, part)`` and promoted via the unique greatest fixed point: every referenced
    vertex and triangle centroid of every promoted draw across every emitted LOD must be
    strictly closer (exact Euclidean point-to-triangle distance) to the matching lid section
    than to any remaining non-lid exterior triangle.
    """

    def __init__(self, archive=None):
        self.excluded: set[str] = _animated_lids(archive)
        self.root_skins: dict[str, list] = {"hood": [], "trunk": []}
        self.candidates: dict[str, dict[str, list]] = {"hood": defaultdict(list), "trunk": defaultdict(list)}
        self.part_tokens: dict[str, dict[str, set[str]]] = {"hood": defaultdict(set), "trunk": defaultdict(set)}
        self.vetoed_parts: dict[str, set[str]] = {"hood": set(), "trunk": set()}

    def record(self, kind, ext_name, ext_tech, model, mesh, part, lid_bind, subs) -> None:
        if not subs:
            return
        k = kind.casefold()
        if ext_name in _LID_ROLES:
            target = "hood" if ext_name == "hooda" else "trunk"
            if lid_bind is not None or not _is_root_draw(model, mesh):
                self.excluded.add(target)
            elif k == target and part == target and fm.classify(ext_tech)[1] != fm.LIGHTS:
                self.root_skins[target].extend(subs)
            return
        if k in ("hood", "trunk") and ext_name == "body" and lid_bind is None and fm.classify(ext_tech)[1] != fm.LIGHTS:
            tokens = _mesh_tokens(mesh.name)
            accessories = {k + suffix for suffix in _ROOT_ACCESSORY_SUFFIXES}
            if _is_root_draw(model, mesh) and _root_accessory_tokens(mesh.name, k):
                eligible = [s for s in subs if type(s) in (carbin.SubSection, fh4_forzavista.DrivingSection)]
                if eligible:
                    self.candidates[k][part].extend(eligible)
                    self.part_tokens[k][part].update(tok for tok in tokens if tok in accessories)
            else:
                # Any rejected draw carrying a lid-accessory token (e.g. grille_a_LODS0|hoodHoneycomb_a_LODS0)
                # vetoes standalone coarser-LOD draws of that token so ownership never splits across LODs.
                self.vetoed_parts[k].update(tok for tok in tokens if tok in accessories)

    def _eligible_candidates(self, kind: str) -> dict[str, list]:
        vetoed = self.vetoed_parts[kind]
        return {
            p: subs
            for p, subs in self.candidates[kind].items()
            if p not in vetoed and not (self.part_tokens[kind][p] & vetoed)
        }

    def bind(self, sections: dict[str, carbin.Section]) -> None:
        active_by_kind = {
            k: cands
            for k in ("hood", "trunk")
            if k not in self.excluded and self.root_skins[k] and (cands := self._eligible_candidates(k))
        }
        if not active_by_kind:
            return
        lods_needed = {sub.lod for cands in active_by_kind.values() for subs in cands.values() for sub in subs}
        cand_ids = {id(sub) for cands in active_by_kind.values() for subs in cands.values() for sub in subs}
        by_lod = _collect_exterior_triangles(sections, lods_needed, cand_ids)
        for k, parts_map in active_by_kind.items():
            self._resolve_lid(k, parts_map, sections, by_lod)

    def _resolve_lid(
        self, kind: str, parts_map: dict[str, list], sections: dict[str, carbin.Section], by_lod: dict
    ) -> None:
        target_sec = PANELS[kind]
        d2_lid, pts_map = _lid_distances(target_sec, parts_map, by_lod)
        active = _voronoi_fixed_point(target_sec, parts_map, d2_lid, pts_map, by_lod)
        if not active:
            return
        bind_key = (kind, "root", (kind,))
        skin_ids = {id(s) for s in self.root_skins[kind]}
        cand_ids = {id(s) for p in active for s in parts_map[p]}
        _promote_subsections(sections[target_sec], skin_ids, bind_key)
        _promote_subsections(sections["body"], cand_ids, bind_key)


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


def _lid_distances(target_sec: str, parts_map: dict[str, list], by_lod: dict) -> tuple[dict, dict]:
    """Precompute exact point-to-lid squared distances for every candidate subsection."""
    lid_geoms = {}
    pts_map = {sid: pts for entries in by_lod.values() for _, sid, _, pts in entries if pts is not None}
    for lod, entries in by_lod.items():
        lid_tris = [tris for name, _, tris, _ in entries if name == target_sec]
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
    target_sec: str, parts_map: dict[str, list], d2_lid: dict, pts_map: dict, by_lod: dict
) -> set[str]:
    """Greatest fixed point of unanimous strict Voronoi proximity over (kind, part) groups."""
    active = set(parts_map)
    while active:
        active_ids = {id(s) for p in active for s in parts_map[p]}
        comp_cache: dict[int, tuple | None] = {}
        next_active = {
            p
            for p in active
            if _part_passes_voronoi(parts_map[p], target_sec, active_ids, d2_lid, pts_map, by_lod, comp_cache)
        }
        if next_active == active:
            return active
        active = next_active
    return active


def _part_passes_voronoi(
    subs: list,
    target_sec: str,
    active_ids: set[int],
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
            comp_tris = [
                tris for name, oid, tris, _ in by_lod.get(lod, ()) if name != target_sec and oid not in active_ids
            ]
            comp_cache[lod] = _tri_geometry(np.concatenate(comp_tris, axis=0)) if comp_tris else None
        comp_geom = comp_cache[lod]
        if comp_geom is not None and _any_competing_closer_or_equal(pts_map[sid], d2, comp_geom):
            return False
    return True
