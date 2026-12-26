"""Derived placement of engine-read UPVH markers and trail attachments (#394).

Static RE of Driver.exe 1.04 (research/marker-roles.md) establishes the active
consumers of every marker and attachment role outside steering (47), seats
(10/11) and exhaust (77):

- Glass markers 63 (windscreen), 64 (rear window), 65 (+x front door glass),
  67 (-x front door glass): read by 00885050 -> 00882DF0 -> 0088D230 on damage
  state 3 (particle effect 3 + sound 00540060). Roles 63 and 64 are also read
  by 005B6180 (called from particle renderer 00522CDE and trail renderer
  008A0996 in cockpit/bonnet camera modes 4/5) to compute the glass-distance
  shader uniform 0x75C3DADD (00F40B64). In 00420490, the marker's local -Z axis
  points along the glass panel's outward surface normal (vanilla fleet median
  dot -0.9998 on 63 and -0.9999 on 64).
- Front coupling marker 46: loaded at 0088F0E9 into spec+0x3B58 and read by
  0087BC30 / 0087E6D0 during tow coupling. Sits at the front bumper (role 35)
  on 127/140 vanilla vehicles and maps from host front bumper box to Forza
  front bumper box with the same box-map rule used for panel hinges and bodies.
- Engine marker 81: cached at spec+0x3B00..+0x3B28 by 0088E310 (adding model
  offset spec+0x35F0) and read by engine audio source A (00550F2F: forward dot
  product >= 0 -> sound+0x78=0 and length at +0x68; < 0 -> sound+0x78=1 and
  1.0 m default) and engine damage smoke/fire effect 16 (008811F7..00881304,
  gated by vehicle+0x113C > 0.05). Relocated (and inserted under chassis on
  anchorless hosts 161/185/186/242/244) from Forza Data_Car.EnginePlacementID
  (front/mid/rear) and Forza's engine-bay cover section (hood* for front,
  trunk* for mid/rear, with geometric cowl/axle/rear-overhang fallback when a
  car has no separate engine-cover section; #892).
- Role 85 attachments (attachment+0x18 == 0, two per vehicle): read directly
  from spec+0x4894 by 008E8950 (called exclusively by 008D5A90, Lua
  GameVehicleResource.setTrail and 7 C++ trail callers). Vanilla places the
  pair on the rear tail/brake lamps (median 4.7 cm across 146 vanilla vehicles)
  with identical xyz bytes in both the attachment row and the paired role-85
  marker row (296/296 vanilla rows).

Roles 69-76 and 92 have zero static readers in Driver.exe 1.04 and are left
untouched. Role 86 (ETrailType=1) has no single unambiguous Forza mesh across
the roster and is left untouched.
"""

from __future__ import annotations

import math
import struct
from dataclasses import replace

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.core import Box
from dsfforza.formats import upvh as upvh_mod
from dsfforza.formats.carbin import pool_arrays
from dsfforza.formats.upvh_writer import Node, Tree, make_record

# Forza LampPlan functions for rear tail/brake light trails (lights.py).
TAIL_LAMP_FUNCTIONS = frozenset({"tail", "brake_ind"})
BRAKE_LAMP_FUNCTIONS = frozenset({"brake"})

# DSF UPVH light-table type bytes (flags >> 24, research/lights-re.md), used as
# fallback when patch_markers is called without a LampPlan.
TAIL_LIGHT_TYPES = frozenset({24, 25, 26, 27, 28})
TAIL_BRAKE_LIGHT_TYPES = frozenset({2, 3, 24, 25, 26, 27, 28})

# Mirror-pair tolerance for the UPVH-table fallback separating genuine L/R
# tail-lamp pairs (vanilla max 0.028 m, Forza max 0.034 m on KOE_CC8_02) from
# unpaired single-side rear fog or side-marker lamps (min 0.133 m on
# MER_SL65AMG_09 across 706 ports).
SYMMETRIC_PAIR_TOL = 0.05

# Same centre-preservation band used by DamagePlan.patch_upvh for hinges/bodies.
CENTRE_X_EPS = 0.02

# Role-46 parent panel (front bumper).
FRONT_BUMPER_ROLE = 35

# Role-81 engine marker (Driver.exe 0088E310 -> spec+0x3B00, read by 00550F2F
# engine sound A and 008811F7..00881304 damage smoke/fire effect 16).
ENGINE_MARKER_ROLE = 81
# Identity quaternion (138/142 vanilla role-81 markers; spec+0x3B10 has 0 static readers).
ENGINE_MARKER_QUAT = (0.0, 0.0, 0.0, 1.0)
CHASSIS_ROLE = 38
# Exterior appendages excluded from fallback body bounds when a car lacks hood*/trunk*.
_ENGINE_BODY_SKIP = ("wing", "spoiler", "mirror")
# Driver.exe 00890320 reads header+0x28 marker count as u8.
_MAX_MARKERS = 0xFF
# Record +0x0C bit 2 (1 << (type - 1) for type 3): marker descendant mask read by
# Driver.exe 0088E310 / 0088EFB4 (research/upvh.md).
_MARKER_SUBTREE_BIT = 1 << (3 - 1)


def glass_normal_quat(ny: float, nz: float) -> tuple[float, float, float, float]:
    """Unit quaternion (x, y, z, w) rotating local -Z onto (0, ny, nz) about +X.

    Derived from Driver.exe 00420490 (row-vector quaternion-to-matrix):
    for q = (sin(theta/2), 0, 0, cos(theta/2)), row 0 is (1, 0, 0) and
    -row 2 (local -Z) is (0, sin(theta), -cos(theta)). Setting that equal to
    (0, ny, nz) gives theta = atan2(ny, -nz).
    """
    theta = math.atan2(ny, -nz)
    half = 0.5 * theta
    return (math.sin(half), 0.0, 0.0, math.cos(half))


def _section_triangles(car, place, wanted: set[str]) -> dict[str, np.ndarray]:
    """Placed finest-LOD triangles (T, 3, 3) in DSF model space keyed by glass_name."""
    chunks: dict[str, list[np.ndarray]] = {}
    dy, dz = place.dy, place.dz
    for section in car.body:
        gn = fm.glass_name(section.name)
        if gn not in wanted:
            continue
        lods = [sub.lod for sub in section.subsections if sub.lod > 0 and fm.classify(sub.material)[0] != fm.SKIP]
        if not lods:
            continue
        finest = min(lods)
        for sub in section.subsections:
            if sub.lod != finest or fm.classify(sub.material)[0] == fm.SKIP:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pos = pool_arrays(section.vertices_for(sub))[0]
            placed = np.column_stack((-pos[:, 0], pos[:, 1] + dy, -pos[:, 2] + dz))
            chunks.setdefault(gn, []).append(placed[t_arr])
    return {k: (v[0] if len(v) == 1 else np.concatenate(v, axis=0)) for k, v in chunks.items()}


def _glass_pose(
    tris: np.ndarray,
    *,
    centreline: bool,
    outward_z_sign: float | None,
) -> tuple[tuple[float, float, float], tuple[float, float, float, float] | None] | None:
    """Area-weighted centroid and optional outward-normal quaternion for a glass section."""
    if not len(tris):
        return None
    cross = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    areas = np.linalg.norm(cross, axis=1)
    ok = areas > 1e-12
    if not ok.any():
        return None
    tris_ok = tris[ok]
    areas_ok = areas[ok]
    total_area = float(areas_ok.sum())
    if total_area <= 0.0:
        return None
    centres = tris_ok.mean(axis=1)
    c = (centres * areas_ok[:, None]).sum(axis=0) / total_area
    pos = (0.0 if centreline else float(c[0]), float(c[1]), float(c[2]))
    quat = None
    if outward_z_sign is not None:
        normals = cross[ok] / areas_ok[:, None]
        # Orient triangle normals toward (+y, outward_z_sign * z) so front glass
        # faces up+forward and rear glass faces up+backward.
        dot_out = normals[:, 1] + outward_z_sign * normals[:, 2]
        oriented = np.where(dot_out[:, None] < 0.0, -normals, normals)
        avg_n = (oriented * areas_ok[:, None]).sum(axis=0)
        ny, nz = float(avg_n[1]), float(avg_n[2])
        if math.hypot(ny, nz) > 1e-6:
            quat = glass_normal_quat(ny, nz)
    return pos, quat


def _lamp_plan_trail_targets(lamps) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """Main (-x, +x) rear tail/brake lamp pair directly from Forza's LampPlan.

    LampPlan already separates L/R/C sides, excludes fog/reverse/indicator
    lamps, and ranks the main largest-area tail lamp on each side as cluster 0
    (rejecting quarter-panel side markers and centre 3rd brake lamps).
    """
    items = getattr(lamps, "lamps", None)
    if not items:
        return None
    for funcs in (TAIL_LAMP_FUNCTIONS, BRAKE_LAMP_FUNCTIONS):
        left = [l for l in items.values() if not l.front and l.side == "L" and l.function in funcs and l.area > 0.0]
        right = [l for l in items.values() if not l.front and l.side == "R" and l.function in funcs and l.area > 0.0]
        if left and right:
            pl = max(left, key=lambda l: l.area).position
            pr = max(right, key=lambda l: l.area).position
            return (float(pr[0]), float(pr[1]), float(pr[2])), (float(pl[0]), float(pl[1]), float(pl[2]))
        if left:
            pl = max(left, key=lambda l: l.area).position
            return (-float(pl[0]), float(pl[1]), float(pl[2])), (float(pl[0]), float(pl[1]), float(pl[2]))
        if right:
            pr = max(right, key=lambda l: l.area).position
            return (float(pr[0]), float(pr[1]), float(pr[2])), (-float(pr[0]), float(pr[1]), float(pr[2]))
    return None


def tail_trail_targets(
    h: upvh_mod.Hierarchy,
    lamps=None,
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """(-x, +x) rear tail/brake light pair for role-85 light trails.

    Uses Forza's LampPlan when available (so generated-light builds that write
    the UPVH light table after DamagePlan.patch_upvh still get the Forza tail
    lamps), falling back to the UPVH light table when called standalone.
    """
    if lamps is not None:
        return _lamp_plan_trail_targets(lamps)
    rows = h.table("lights")
    if not rows:
        return None
    parsed = [struct.unpack("<4f4f2f2I", row[:48]) for row in rows]
    for types in (TAIL_LIGHT_TYPES, TAIL_BRAKE_LIGHT_TYPES):
        rear = [(l[0], l[1], l[2]) for l in parsed if (l[11] >> 24) in types and l[2] < 0.0]
        if not rear:
            continue
        neg = [p for p in rear if p[0] < 0.0]
        pos = [p for p in rear if p[0] > 0.0]
        pairs = [
            (pp[0] - pn[0], pn, pp)
            for pn in neg
            for pp in pos
            if math.dist((-pn[0], pn[1], pn[2]), pp) <= SYMMETRIC_PAIR_TOL
        ]
        if pairs:
            _, pn, pp = max(pairs, key=lambda item: item[0])
            return pn, pp
        best = max(rear, key=lambda p: abs(p[0]))
        if abs(best[0]) > 0.0:
            x = abs(best[0])
            return (-x, best[1], best[2]), (x, best[1], best[2])
    return None


def _patch_glass_markers(out: bytearray, h: upvh_mod.Hierarchy, car, place, report: dict) -> None:
    tris_by_name = _section_triangles(car, place, {"glassf", "glassr", "glasslf", "glassrf"})
    targets: dict[int, tuple[tuple[float, float, float], tuple[float, float, float, float] | None]] = {}
    if "glassf" in tris_by_name:
        pose = _glass_pose(tris_by_name["glassf"], centreline=True, outward_z_sign=1.0)
        if pose is not None:
            targets[63] = pose
    if "glassr" in tris_by_name:
        pose = _glass_pose(tris_by_name["glassr"], centreline=True, outward_z_sign=-1.0)
        if pose is not None:
            targets[64] = pose
    for name in ("glasslf", "glassrf"):
        if name not in tris_by_name:
            continue
        pose = _glass_pose(tris_by_name[name], centreline=False, outward_z_sign=None)
        if pose is None:
            continue
        role = 65 if pose[0][0] >= 0.0 else 67
        targets.setdefault(role, pose)

    if not targets:
        return
    base = h.offsets["markers"]
    for r in h.records:
        if r.type != 3 or r.marker < 0 or r.role not in targets:
            continue
        pos, quat = targets[r.role]
        at = base + r.marker * 0x20
        old = struct.unpack_from("<3f", out, at)
        struct.pack_into("<3f", out, at, *pos)
        entry = {"pos": [round(c, 3) for c in pos], "moved": round(math.dist(old, pos), 3)}
        if quat is not None:
            struct.pack_into("<4f", out, at + 0x10, *quat)
            entry["quat"] = [round(c, 4) for c in quat]
        report[f"role {r.role} (rec {r.index})"] = entry


def _patch_coupling_marker(
    out: bytearray,
    h: upvh_mod.Hierarchy,
    bumper_boxes: tuple[Box, Box] | None,
    report: dict,
) -> None:
    if bumper_boxes is None:
        return
    hb, fb = bumper_boxes
    centred = fb.lo[0] < 0.0 < fb.hi[0]
    base = h.offsets["markers"]
    for r in h.records:
        if r.type != 3 or r.role != 46 or r.marker < 0:
            continue
        at = base + r.marker * 0x20
        old = struct.unpack_from("<3f", out, at)
        new = hb.to(fb, old)
        if abs(old[0]) < CENTRE_X_EPS and centred:
            new = (old[0], new[1], new[2])
        struct.pack_into("<3f", out, at, *new)
        report[f"role 46 (rec {r.index})"] = {
            "pos": [round(c, 3) for c in new],
            "moved": round(math.dist(old, new), 3),
        }


def _patch_trail_attachments(out: bytearray, h: upvh_mod.Hierarchy, report: dict, lamps=None) -> None:
    recs = [r for r in h.records if r.type == 3 and r.role == 85 and r.attachment >= 0]
    if len(recs) != 2:
        return
    targets = tail_trail_targets(h, lamps=lamps)
    if targets is None:
        return
    pn, pp = targets
    att_base = h.offsets["attachments"]
    mkr_base = h.offsets["markers"]
    # Match (-x, +x) target to the pair by original attachment x coordinate.
    ordered = sorted(recs, key=lambda r: struct.unpack_from("<f", out, att_base + r.attachment * 0x20)[0])
    for r, target in zip(ordered, (pn, pp)):
        att_at = att_base + r.attachment * 0x20
        old = struct.unpack_from("<3f", out, att_at)
        struct.pack_into("<3f", out, att_at, *target)
        if r.marker >= 0:
            struct.pack_into("<3f", out, mkr_base + r.marker * 0x20, *target)
        report[f"role 85 (rec {r.index})"] = {
            "pos": [round(c, 3) for c in target],
            "moved": round(math.dist(old, target), 3),
        }


def _wheel_axle_z(h: upvh_mod.Hierarchy) -> tuple[float, float] | None:
    """`(rear_axle_z, front_axle_z)` in car space from UPVH type-2 wheel bodies."""
    bodies = h.table("bodies")
    zs: list[float] = []
    for r in h.records:
        if r.type != 2 or r.body < 0 or r.body >= len(bodies):
            continue
        m = np.array(struct.unpack_from("<16f", bodies[r.body], 0), dtype=float).reshape(4, 4)
        c = -m[3, :3] @ m[:3, :3].T
        zs.append(float(c[2]))
    return (min(zs), max(zs)) if zs else None


def _section_boxes(car, place) -> tuple[dict[str, Box], Box | None]:
    """Placed per-section finest-LOD AABB keyed by lowercased name, plus mirror/wing-free body AABB."""
    body = getattr(car, "body", None) or ()
    dy, dz = place.dy, place.dz
    by_name: dict[str, list[np.ndarray]] = {}
    for section in body:
        lods = [sub.lod for sub in section.subsections if sub.lod > 0 and fm.classify(sub.material)[0] != fm.SKIP]
        if not lods:
            continue
        finest = min(lods)
        sn = section.name.lower()
        for sub in section.subsections:
            if sub.lod != finest or fm.classify(sub.material)[0] == fm.SKIP:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pos = pool_arrays(section.vertices_for(sub))[0][np.unique(t_arr)]
            by_name.setdefault(sn, []).append(np.column_stack((-pos[:, 0], pos[:, 1] + dy, -pos[:, 2] + dz)))
    if not by_name:
        return {}, None
    sec_boxes: dict[str, Box] = {}
    body_corners: list[tuple[float, float, float]] = []
    all_corners: list[tuple[float, float, float]] = []
    for sn, chunks in by_name.items():
        arr = chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)
        lo = tuple(float(c) for c in arr.min(axis=0))
        hi = tuple(float(c) for c in arr.max(axis=0))
        sec_boxes[sn] = Box(lo, hi)
        all_corners.extend((lo, hi))
        if not sn.startswith(_ENGINE_BODY_SKIP):
            body_corners.extend((lo, hi))
    body_box = Box.of(body_corners) if body_corners else Box.of(all_corners)
    return sec_boxes, body_box


def _merge_section_boxes(sec_boxes: dict[str, Box], pred) -> Box | None:
    pts = [p for name, box in sec_boxes.items() if pred(name) for p in (box.lo, box.hi)]
    return Box.of(pts) if pts else None


def _placement_sign_ok(placement: str, z: float, mid_z: float = 0.0) -> bool:
    """Verify a placed DSF z-coordinate (`+z` forward/front, `-z` rear/mid, NOT raw
    Forza mesh space) lies on the side of the car's longitudinal midpoint `mid_z`
    matching Forza's front (`z > mid_z`) vs mid/rear (`z < mid_z`) placement."""
    return z > mid_z if placement == "front" else z < mid_z


def _engine_fallback_z(
    placement: str,
    body_box: Box,
    glass_f_box: Box | None,
    axles: tuple[float, float] | None,
) -> float:
    """Zero-constant geometric fallback z when no matching engine-cover section exists."""
    if placement == "front":
        if glass_f_box is not None:
            return 0.5 * (glass_f_box.hi[2] + body_box.hi[2])
        if axles is not None:
            return axles[1]
        return 0.5 * (body_box.centre[2] + body_box.hi[2])
    if placement == "mid":
        return axles[0] if axles is not None else 0.5 * (body_box.lo[2] + body_box.centre[2])
    if axles is not None:
        return 0.5 * (axles[0] + body_box.lo[2])
    return 0.5 * (body_box.lo[2] + body_box.centre[2])


def engine_marker_target(
    car,
    place,
    h: upvh_mod.Hierarchy | None,
    engine: str | None,
    *,
    axles: tuple[float, float] | None = None,
    engine_box: Box | None = None,
) -> tuple[float, float, float] | None:
    """Centreline `(0.0, y, z)` for engine marker role 81 from Forza's engine placement
    (`Data_Car.EnginePlacementID`: `'front'`, `'mid'`, `'rear'`) and Forza body geometry.

    All spatial inputs (`engine_box`, placed cover/body boxes, `axles`, and the returned
    coordinates) are in **placed DSF coordinates** (`+z` forward/front, `-z` rear/mid),
    NOT raw Forza mesh space. Sign guards compare against the car's longitudinal midpoint
    `mid_z = 0.5 * (rear_z + front_z)` when axles are available (else `body_box.centre[2]`,
    else `0.0`), so vanilla hosts with large `axle_mid` offsets stay shift-invariant.

    Zero fitted constants (shared between donor `patch_markers` and host-free `hierarchy_gen`):
    - Tier 1 (optional `engine_box` hook, e.g. FH4 `Engine` attachment, in placed DSF coords):
      box centre `(0.0, cy, cz)` when its `z` relative to `mid_z` matches `engine`.
    - Tier 2 (engine-bay cover, midpoint-relative sign-guarded):
      - Front: `hood*` section box centre with `cz > mid_z` (514/525 FM4/FH1 cars).
      - Mid: `trunk*` engine-cover box centre with `cz < mid_z` whose forward edge reaches
        ahead of the rear axle (`trunk.hi.z > rear_z`, excluding rear luggage boots behind
        the axle such as Miura/XJ220/Boxster/Clio V6/MR2; 144/165 cars).
      - Rear: `trunk*` engine-lid box centre with `cz < mid_z` (20/31 cars).
    - Tier 3 (geometric fallback at windscreen cowl height `glassF.lo.y`, or `body_box.centre[1]`):
      - Front: midpoint between `glassF.hi.z` and `body.hi.z` (else `front_z`).
      - Mid: `rear_z`.
      - Rear: midpoint of the rear overhang `0.5 * (rear_z + body.lo.z)`.
    """
    placement = (engine or "").strip().lower()
    if placement not in ("front", "mid", "rear"):
        return None
    resolved_axles = axles if axles is not None else (_wheel_axle_z(h) if h is not None else None)
    sec_boxes: dict[str, Box] | None = None
    body_box: Box | None = None
    if resolved_axles is not None:
        mid_z = 0.5 * (resolved_axles[0] + resolved_axles[1])
    else:
        sec_boxes, body_box = _section_boxes(car, place)
        mid_z = body_box.centre[2] if body_box is not None else 0.0
    if engine_box is not None and _placement_sign_ok(placement, engine_box.centre[2], mid_z):
        return (0.0, engine_box.centre[1], engine_box.centre[2])
    if sec_boxes is None:
        sec_boxes, body_box = _section_boxes(car, place)
    if body_box is None:
        return None
    hood_box = _merge_section_boxes(sec_boxes, lambda n: n.startswith("hood"))
    trunk_box = _merge_section_boxes(sec_boxes, lambda n: n.startswith("trunk"))
    glass_f_box = _merge_section_boxes(sec_boxes, lambda n: fm.glass_name(n) == "glassf")
    rear_z = resolved_axles[0] if resolved_axles is not None else None

    if placement == "front" and hood_box is not None and _placement_sign_ok(placement, hood_box.centre[2], mid_z):
        return (0.0, hood_box.centre[1], hood_box.centre[2])
    if (
        placement == "mid"
        and trunk_box is not None
        and _placement_sign_ok(placement, trunk_box.centre[2], mid_z)
        and (rear_z is None or trunk_box.hi[2] > rear_z)
    ):
        return (0.0, trunk_box.centre[1], trunk_box.centre[2])
    if placement == "rear" and trunk_box is not None and _placement_sign_ok(placement, trunk_box.centre[2], mid_z):
        return (0.0, trunk_box.centre[1], trunk_box.centre[2])

    fallback_y = glass_f_box.lo[1] if glass_f_box is not None else body_box.centre[1]
    return (0.0, fallback_y, _engine_fallback_z(placement, body_box, glass_f_box, resolved_axles))


def _insert_engine_marker(data: bytes, target: tuple[float, float, float]) -> tuple[bytes, int] | None:
    """Append a role-81 engine marker leaf under chassis (role 38) on anchorless hosts
    (e.g. vanilla 161/185/186/242/244) preserving all existing record and table indices.

    Copies the vehicle's existing marker trailer (`+0x2C`, `+0x44:0x50`) so downstream
    `exhaust_mounts._template` sees a uniform trailer across all markers, and sets
    record `+0x0C` bit 2 (`0x04`, type-3 descendant) on chassis and its ancestors so
    `Driver.exe 0088E310` / `0088EFB4` traverses the subtree even on a markerless chassis.
    """
    h = upvh_mod.parse(data)
    m_idx = h.counts["markers"]
    if m_idx >= _MAX_MARKERS:
        return None
    try:
        tree = Tree.decode(data)
    except ValueError:
        return None
    parent_of: dict[Node, Node | None] = {tree.root: None}
    for node in tree.root.walk():
        for child_node in node.children:
            parent_of[child_node] = node
    chassis = next((n for n in tree.root.walk() if n.record.type == 1 and n.record.role == CHASSIS_ROLE), tree.root)
    base_rec = make_record(3, ENGINE_MARKER_ROLE)
    raw = bytearray(base_rec.raw)
    sample_marker = next((n.record for n in tree.root.walk() if n.record.type == 3), None)
    if sample_marker is not None:
        raw[0x2C:0x2E] = sample_marker.raw[0x2C:0x2E]
        raw[0x44:] = sample_marker.raw[0x44:]
    else:
        raw[0x44:] = tree.root.record.raw[0x44:]
    rec = replace(base_rec, marker=m_idx, raw=bytes(raw))
    entry = struct.pack("<8f", *target, 1.0, *ENGINE_MARKER_QUAT)
    leaf = Node(rec, {"markers": entry})
    chassis.children.append(leaf)
    anc: Node | None = chassis
    while anc is not None:
        r_anc = anc.record
        mask = struct.unpack_from("<I", r_anc.raw, 0x0C)[0]
        if not (mask & _MARKER_SUBTREE_BIT):
            anc.record = replace(
                r_anc,
                raw=r_anc.raw[:0x0C] + struct.pack("<I", mask | _MARKER_SUBTREE_BIT) + r_anc.raw[0x10:],
            )
        anc = parent_of[anc]
    try:
        out = tree.encode(preserve_indices=True)
    except ValueError:
        return None
    rec_index = next(i for i, n in enumerate(tree.root.walk()) if n is leaf)
    return out, rec_index


def _patch_engine_marker(
    data: bytes,
    car,
    place,
    engine: str | None,
    report: dict,
    *,
    engine_box: Box | None = None,
) -> bytes:
    h = upvh_mod.parse(data)
    target = engine_marker_target(car, place, h, engine, engine_box=engine_box)
    if target is None:
        return data
    recs = [r for r in h.records if r.type == 3 and r.role == ENGINE_MARKER_ROLE and r.marker >= 0]
    if recs:
        out = bytearray(data)
        base = h.offsets["markers"]
        for r in recs:
            at = base + r.marker * 0x20
            old = struct.unpack_from("<3f", out, at)
            struct.pack_into("<3f", out, at, *target)
            struct.pack_into("<4f", out, at + 0x10, *ENGINE_MARKER_QUAT)
            report[f"role {ENGINE_MARKER_ROLE} (rec {r.index})"] = {
                "pos": [round(c, 3) for c in target],
                "moved": round(math.dist(old, target), 3),
                "engine": (engine or "").strip().lower(),
            }
        return bytes(out)
    inserted = _insert_engine_marker(data, target)
    if inserted is not None:
        new_data, rec_index = inserted
        report[f"role {ENGINE_MARKER_ROLE} (rec {rec_index})"] = {
            "pos": [round(c, 3) for c in target],
            "inserted": True,
            "engine": (engine or "").strip().lower(),
        }
        return new_data
    return data


def patch_markers(
    data: bytes,
    car,
    place,
    bumper_boxes: tuple[Box, Box] | None = None,
    lamps=None,
    engine: str | None = None,
    engine_box: Box | None = None,
) -> tuple[bytes, dict]:
    """Relocate active glass (63/64/65/67), front coupling (46), engine (81) and
    light-trail (85) markers/attachments onto the ported Forza geometry."""
    h = upvh_mod.parse(data)
    out = bytearray(data)
    report: dict = {}
    _patch_glass_markers(out, h, car, place, report)
    _patch_coupling_marker(out, h, bumper_boxes, report)
    _patch_trail_attachments(out, h, report, lamps=lamps)
    patched = _patch_engine_marker(bytes(out), car, place, engine, report, engine_box=engine_box)
    return patched, report
