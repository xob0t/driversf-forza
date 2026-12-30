"""Patch UPVH panel records, collision shapes, hinges, root hull and markers."""

from __future__ import annotations

import math
import struct

import numpy as np

from dsfforza.convert.damage.core import COLLISION_SCALE, MAX_HINGE_MOVE, NOT_MOVED, _dot, role_name
from dsfforza.convert.damage.hull import (
    build_root_hull,
    can_replace_root_hull,
    pack_root_hull_pdl,
    replace_root_hull_in_upvh,
    y_ground_from_upvh,
)
from dsfforza.convert.damage.markers import FRONT_BUMPER_ROLE, patch_markers
from dsfforza.convert.damage.tree import (
    PDL_CAR_BOX_FLAGS,
    TILTED_PANEL_ROLES,
    _collision_bottom,
    _floor_collision,
    _map_collision,
    _scale_collision,
    panel_body_mass,
    panel_box_from_points,
    panel_box_inertia,
    robust_box,
    trimmed_box,
    write_single_box_panel,
)
from dsfforza.formats import upvh as upvh_mod


class _HierarchyPatchMixin:
    @staticmethod
    def _shared_lamp_body(record, data, pdl, centre):
        """A front lens cannot size a stock collision volume spanning both ends (#842)."""
        if record.role not in (50, 51) or record.collision < 0:
            return False
        # PDL bounding radius at model +8, in the body's frame (_scale_collision).
        # Only one of 288 stock headlight volumes reaches behind the origin.
        radius = struct.unpack_from("<f", data, pdl + 0x10 + record.collision + 8)[0]
        return centre[2] < radius

    def _move_body(self, r, out, h, hb, fb, scale, centred, entry):
        """Return whether the collision model should follow the resized body."""
        at = h.offsets["bodies"] + r.body * 0xB0
        m = struct.unpack_from("<12f", out, at)
        rows = (m[0:3], m[4:7], m[8:11])
        pos = struct.unpack_from("<3f", out, at + 0x30)
        centre = tuple(-_dot(rows[a], pos) for a in range(3))
        if self._shared_lamp_body(r, out, h.pdl_offset, centre):
            entry["kept_stock_body"] = True
            return False
        new_c = hb.to(fb, centre)
        if abs(centre[0]) < 0.02 and centred:
            new_c = (centre[0],) + new_c[1:]
        new_pos = tuple(-sum(rows[k][a] * new_c[k] for k in range(3)) for a in range(3))
        struct.pack_into("<3f", out, at + 0x30, *new_pos)
        inertia = struct.unpack_from("<3f", out, at + 0x40)
        new_i = (
            inertia[0] * (scale[1] ** 2 + scale[2] ** 2) / 2,
            inertia[1] * (scale[0] ** 2 + scale[2] ** 2) / 2,
            inertia[2] * (scale[0] ** 2 + scale[1] ** 2) / 2,
        )
        struct.pack_into("<3f", out, at + 0x40, *new_i)
        entry["centre"] = [round(c, 3) for c in new_c]
        return True

    @staticmethod
    def _resize_panel_collision(r, out: bytearray, h, scale) -> None:
        """Scale a panel's PDL primitives (donor fallback for compound/cylinder/
        shared-model panels), rebuild 00BD5200 bounds/radius in car space, and update
        body mass (`max(5, 20*V)`) and single-box cuboid inertia."""
        coll_at = h.pdl_offset + 0x10 + r.collision
        body_rot = None
        if r.body >= 0:
            bat = h.offsets["bodies"] + r.body * 0xB0
            body_rot = np.array(struct.unpack_from("<12f", out, bat), dtype=float).reshape(3, 4)[:, :3]
        _scale_collision(out, coll_at, scale, body_rot=body_rot)
        if r.body >= 0:
            mass = panel_body_mass(out, coll_at)
            if mass is not None:
                struct.pack_into("<f", out, bat + 0x4C, mass)
            else:
                mass = struct.unpack_from("<f", out, bat + 0x4C)[0]
            exact_i = panel_box_inertia(out, coll_at, mass)
            if exact_i is not None:
                struct.pack_into("<3f", out, bat + 0x40, *exact_i)

    def _patch_hinge(self, r, out, h, hb, fb, pair, centred, entry) -> None:
        from dsfforza.convert import fh4_doors

        at = h.offsets["hinges"] + r.hinge * 0x30
        old = struct.unpack_from("<3f", out, at)
        # The animation pivot is already in placed vehicle coordinates.
        group = self.independent.groups.get(pair) if self.independent else None
        fh4_hinge = fh4_doors.active_door_hinge(self, r, pair, raw=out, hierarchy=h, box=fb)
        fh4_ax = None
        if fh4_hinge is not None:
            ax_raw = (-fh4_hinge.axis[0], fh4_hinge.axis[1], -fh4_hinge.axis[2])
            ax_len = math.sqrt(ax_raw[0] ** 2 + ax_raw[1] ** 2 + ax_raw[2] ** 2)
            if ax_len >= 1e-6:
                fh4_ax = (ax_raw[0] / ax_len, ax_raw[1] / ax_len, ax_raw[2] / ax_len)
        if group is not None:
            new = group.pivot
        elif fh4_hinge is not None and fh4_ax is not None:
            new = self.place.point(fh4_hinge.pivot)
            ax = fh4_ax
            struct.pack_into("<3f", out, at + 0x10, *ax)
            rec_off = upvh_mod.HEADER_SIZE + r.index * upvh_mod.RECORD_SIZE
            if rec_off + 0x14 <= len(out):
                flags = struct.unpack_from("<I", out, rec_off + 0x10)[0]
                if flags & upvh_mod.FLAG_HINGE_AXIS_MASK:
                    flags = (flags & ~upvh_mod.FLAG_HINGE_AXIS_MASK) | (upvh_mod.hinge_axis_bit(ax) << 16)
                    struct.pack_into("<I", out, rec_off + 0x10, flags)
            entry["hinge_source"] = "fh4"
            entry["hinge_axis"] = [round(c, 4) for c in ax]
        elif hb is not None:
            new = hb.to(fb, old)
            if abs(old[0]) < 0.02 and centred:
                new = (old[0],) + new[1:]  # keep centred hinges centred
            if math.dist(old, new) > MAX_HINGE_MOVE:
                entry["hinge_kept"] = round(math.dist(old, new), 3)  # implausible: keep the host's
                new = old
        else:
            return
        struct.pack_into("<3f", out, at, *new)
        entry["hinge"] = [round(c, 3) for c in new]
        entry["hinge_moved"] = round(math.dist(old, new), 3)

    @staticmethod
    def _try_direct_panel_box(r, panel, pts, out: bytearray, h, entry: dict) -> bool:
        """Build a single-box panel's rigid body and PDL collision box directly from
        its intact Forza vertices (host-free, no donor scaling or COLLISION_SCALE).
        Returns True when written, False to fall back to donor scaling."""
        if len(panel.records) != 1 or r.body < 0 or r.collision < 0:
            return False
        if upvh_mod.read_alt_collision(r.raw) >= 0:
            return False
        coll_at = h.pdl_offset + 0x10 + r.collision
        if out[coll_at + 12] != 1 or struct.unpack_from("<I", out, coll_at + 0x10 + 0x44)[0] != PDL_CAR_BOX_FLAGS:
            return False
        box = panel_box_from_points(pts, tilted=r.role in TILTED_PANEL_ROLES)
        if box is None:
            return False
        bat = h.offsets["bodies"] + r.body * 0xB0
        written = write_single_box_panel(out, bat, coll_at, box)
        if written is None:
            return False
        mass, _ = written
        _, centre_car, half_ext = box
        entry["centre"] = [round(float(c), 3) for c in centre_car]
        entry["extents"] = [round(float(e), 3) for e in half_ext]
        entry["mass"] = round(mass, 3)
        entry["collision_source"] = "forza_box"
        return True

    def _patch_panel_record(self, r, panel, pair, pts, hb, fb, out: bytearray, h) -> dict:
        entry = {"role": role_name(r.role)}
        # Centred hinges and bodies stay centred while the Forza panel
        # spans the centre line too; a host twin exhaust taken by the
        # RX-7's one-sided pipe gets its body moved onto the pipe.
        centred = fb.lo[0] < 0 < fb.hi[0]
        if r.hinge >= 0:
            self._patch_hinge(r, out, h, hb, fb, pair, centred, entry)
        if self._try_direct_panel_box(r, panel, pts, out, h, entry):
            return entry
        if hb is None:
            return entry
        scale = tuple(min(COLLISION_SCALE[1], max(COLLISION_SCALE[0], c)) for c in hb.scale_to(fb))
        resize = r.body < 0 or self._move_body(r, out, h, hb, fb, scale, centred, entry)
        if resize and r.collision >= 0:
            self._resize_panel_collision(r, out, h, scale)
            entry["collision_scale"] = [round(s, 3) for s in scale]
        return entry

    def patch_upvh(self, data: bytes) -> tuple[bytes, dict]:
        """Build host-free single-box panel bodies/PDLs directly from Forza panel
        vertices (with donor-box scaling fallback for compounds/cylinders/shared
        models), and map panel hinge pivots. With opts.hull, build the host-free
        root collision hull directly from Forza geometry (with donor-box fallback
        only on non-standard trailer/ramp/cylinder donor roots)."""
        h = upvh_mod.parse(data)
        out = bytearray(data)
        report = {}
        for pair, pts in sorted(self.boxes.items()):
            panel = self.panels.get(pair)
            hb, fb = self._host_box(pair), robust_box(pts)
            if panel is None or fb is None:
                continue
            for r in panel.records:
                if r.role in NOT_MOVED or r.type != 1:
                    continue
                if r.role == 38 and not self.opts.hull:
                    continue  # the chassis body/box is the car's; only with the hull option
                report[f"record {r.index}"] = self._patch_panel_record(r, panel, pair, pts, hb, fb, out, h)
        out, mirrors = self._remount_mirrors(bytes(out))
        planned_mirrors = self.__dict__.get("_mirror_plan_report")
        if planned_mirrors:
            mirrors = {**planned_mirrors, **mirrors}
        report["mirrors"] = mirrors
        out = bytearray(out)
        if self.opts.hull:
            out = self._patch_root_hull(out, report)
        data = bytes(out)
        data = self.independent.finish(data) if self.independent else data
        out = bytearray(data)
        self._unbind_fixed_spoiler(upvh_mod.parse(data), out, report)
        data = bytes(out)
        data = self._patch_markers(data, report)
        self.report["upvh"] = report
        return data, report

    def _patch_root_hull(self, out: bytearray, report: dict) -> bytearray:
        """Build a host-free compound root collision hull directly from Forza geometry
        on all standard ``0x900`` car box roots, falling back to donor-box mapping only
        for special non-box / ramp / trailer-guard / linked-primitive roots."""
        raw = bytes(out)
        h = upvh_mod.parse(raw)
        if not h.records or h.records[0].collision < 0:
            return out
        car = getattr(self, "car", None)
        place = getattr(self, "place", None)
        if car is not None and place is not None and can_replace_root_hull(h, raw):
            y_g = y_ground_from_upvh(raw)
            if y_g is not None:
                spec = build_root_hull(
                    car,
                    place,
                    y_ground=y_g,
                    exclude_sections=getattr(self, "_exclude_box_sections", frozenset()),
                )
                if spec is not None:
                    pdl = pack_root_hull_pdl(spec)
                    report["hull"] = {
                        "source": "forza_silhouette",
                        "boxes": len(spec.boxes),
                        "clearance": round(spec.clearance, 4),
                        "y_floor": round(spec.y_floor, 4),
                        "y_belt": round(spec.y_belt, 4),
                        "y_roof": round(spec.y_roof, 4),
                        "forza": [
                            [round(c, 3) for c in spec.body_box.lo],
                            [round(c, 3) for c in spec.body_box.hi],
                        ],
                    }
                    return bytearray(replace_root_hull_in_upvh(raw, pdl))
        host_box, forza_box = trimmed_box(self.full_field.points), self.forza_hull_box
        at = h.pdl_offset + 0x10 + h.records[0].collision
        floor = _collision_bottom(out, at)
        _map_collision(out, at, host_box, forza_box)
        raised = _floor_collision(out, at, floor)
        report["hull"] = {
            "source": "donor_map",
            **{
                k: [[round(c, 3) for c in b.lo], [round(c, 3) for c in b.hi]]
                for k, b in (("host", host_box), ("forza", forza_box))
            },
        }
        if raised:
            report["hull"]["bottom_raised"] = round(raised, 3)
        return out

    def _patch_markers(self, data: bytes, report: dict) -> bytes:
        car = getattr(self, "car", None)
        place = getattr(self, "place", None)
        if car is None or place is None:
            return data
        bumper_boxes = None
        for pair, pts in sorted(self.boxes.items()):
            panel = self.panels.get(pair)
            if panel is not None and panel.role == FRONT_BUMPER_ROLE:
                hb, fb = self._host_box(pair), robust_box(pts)
                if hb is not None and fb is not None:
                    bumper_boxes = (hb, fb)
                    break
        data, markers = patch_markers(
            data,
            car,
            place,
            bumper_boxes=bumper_boxes,
            lamps=getattr(self, "_lamps", None),
            engine=getattr(self, "engine", None),
        )
        if markers:
            report["markers"] = markers
        return data
