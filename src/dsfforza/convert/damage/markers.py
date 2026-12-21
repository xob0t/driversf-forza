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
- Role 85 attachments (attachment+0x18 == 0, two per vehicle): read directly
  from spec+0x4894 by 008E8950 (called exclusively by 008D5A90, Lua
  GameVehicleResource.setTrail and 7 C++ trail callers). Vanilla places the
  pair on the rear tail/brake lamps (median 4.7 cm across 146 vanilla vehicles)
  with identical xyz bytes in both the attachment row and the paired role-85
  marker row (296/296 vanilla rows).

Roles 69-76 and 92 have zero static readers in Driver.exe 1.04 and are left
untouched. Role 81 (engine) and role 86 (ETrailType=1) have no single
unambiguous Forza mesh across the roster and are left untouched.
"""

from __future__ import annotations

import math
import struct

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.core import Box
from dsfforza.formats import upvh as upvh_mod
from dsfforza.formats.carbin import pool_arrays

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


def patch_markers(
    data: bytes,
    car,
    place,
    bumper_boxes: tuple[Box, Box] | None = None,
    lamps=None,
) -> tuple[bytes, dict]:
    """Relocate active glass (63/64/65/67), front coupling (46) and light-trail
    (85) markers/attachments onto the ported Forza geometry."""
    h = upvh_mod.parse(data)
    out = bytearray(data)
    report: dict = {}
    _patch_glass_markers(out, h, car, place, report)
    _patch_coupling_marker(out, h, bumper_boxes, report)
    _patch_trail_attachments(out, h, report, lamps=lamps)
    return bytes(out), report
