"""DSF's side of the cockpit: the host's hierarchy and gauge records, the driver's hands on the
rim, the seats and the head camera."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

from dsfforza.convert.cockpit.geometry import (
    GAUGE_IDS,
    GAUGE_UNITS,
    STEERING_MARKER_ROLE,
    CockpitFit,
    PopupPanel,
    PopupSwapPanels,
    Wheel,
    _add,
    _dot,
    _mean,
    _norm,
    _scale,
    _sub,
    fit_wheel_points,
    quat_from_to,
    quat_rotate,
)
from dsfforza.convert.cockpit.occupant import (
    OccupantRig,
    occupant_rig,
)
from dsfforza.formats.vo3d import VO3D, patch_vo3d  # noqa: F401 - re-exported for cockpit.__init__

# --- DSF hierarchy and camera --------------------------------------------------------


@dataclass
class HostCockpit:
    """Where the host keeps its cockpit animation (from the full entry's UPVH)."""

    wheel_record: int
    wheel_hinge: int
    wheel_marker: int  # the first steering marker: the head camera's (FUN_0088D3B0)
    wheel_skin: bytes  # vertex semantic 9 for steering-wheel vertices
    gauge_slots: dict[int, int]  # gauge id -> gauge ("seat") table index
    gauge_parent_hinge: int | None
    mirror_slots: list[int]
    # Every steering marker, in record order. FUN_0088E310 keeps the last one for the
    # wheel, the cockpit arms and the chase views' driver; the head camera reads the
    # first. Hosts 132 and 243 have two (research/cockpit.md, "Hosts with two steering markers").
    wheel_markers: tuple[int, ...] = ()

    @property
    def engine_marker(self) -> int:
        """The steering marker the engine turns the wheel and the hands about."""
        return self.wheel_markers[-1] if self.wheel_markers else self.wheel_marker


def host_wheel(mesh, skin: bytes, to_forza) -> Wheel | None:
    """The steering wheel a vanilla interior entry draws (`mesh`, damage.load_mesh): its
    vertices bound to the steering record (vertex semantic 9 == `skin`), fitted
    (fit_wheel_points) in Forza space (`to_forza`: DSF point -> Forza point). The
    placeholder-cockpit path keeps the host's interior; the chase views' wheel goes
    onto this one (issue #86). None when no vertex carries the binding."""
    from dsfforza.formats import vehicle_mesh as vm

    pts = set()
    for sub in mesh.submodels:
        vb = mesh.vertex_buffers.get(sub.vertex_buffer)
        e9 = vb and vb.element(9)
        if not e9:
            continue
        for _, tri in vm.triangles(mesh, sub):
            for i in tri:
                if bytes(vb.read(e9, i)) == skin:
                    pts.add(to_forza(vm.position(vb, i)))
    return fit_wheel_points(sorted(pts)) if len(pts) >= 12 else None


def parent_of(h, index: int) -> int | None:
    for j in range(index - 1, -1, -1):
        if j + h.records[j].subtree > index:
            return j
    return None


def host_cockpit(upvh_data: bytes) -> HostCockpit:
    from dsfforza.formats import upvh

    h = upvh.parse(upvh_data)
    markers = [r for r in h.records if r.type == 3 and r.role == STEERING_MARKER_ROLE and r.marker >= 0]
    if not markers:
        raise ValueError("no steering marker (record type 3, role 0x2F) in the hierarchy")
    marker = markers[0].marker
    # FUN_0088E310 overwrites spec+0x37E0 at every role-0x2F record, so the last marker
    # is the one at the steering wheel (host 243 puts its first one 3 m above the car).
    mpos = struct.unpack_from("<3f", h.table("markers")[markers[-1].marker])
    best = None
    for r in h.records:
        if r.hinge < 0 or r.type not in (1, 5):
            continue
        pivot = struct.unpack_from("<3f", h.table("hinges")[r.hinge])
        d = math.dist(pivot, mpos)
        if best is None or d < best[0]:
            best = (d, r)
    if best is None or best[0] > 0.05:
        raise ValueError("no hinge at the steering marker")
    rec = best[1]
    slot = max(0, struct.unpack_from("<h", rec.raw, 0x34)[0])
    model = max(0, struct.unpack_from("<h", rec.raw, 0x2A)[0])
    gauge_slots, parent_hinge = {}, None
    for r in h.records:
        if r.type == 18 and r.seat >= 0:
            gid = struct.unpack_from("<I", h.table("seats")[r.seat], 32)[0]
            gauge_slots[gid] = r.seat
            p = parent_of(h, r.index)
            if p is not None and h.records[p].hinge >= 0:
                parent_hinge = h.records[p].hinge
    return HostCockpit(
        rec.index,
        rec.hinge,
        marker,
        bytes((slot & 0xFF, model & 0xFF, 0, 1)),
        gauge_slots,
        parent_hinge,
        list(range(h.counts["mirrors"])),
        tuple(r.marker for r in markers),
    )


# Vanilla gauge records (type 18) are leaves under the cluster part (role 185):
# the speedometer's has role 0, the tachometer's 187, and every record field
# but the role and the gauge-table index is the same (144 speedometers, 126
# tachometers over the 150 vanilla hierarchies). FUN_0088E310 keeps, per gauge
# table index (at most 7), the record of each type-18 record whose role isn't
# 185 and whose entry's gauge id is below 8; the render loop turns a needle
# through every kept record's entry (research/cockpit.md, "Gauges").
GAUGE_RECORD_TYPE = 18
CLUSTER_ROLE = 185
GAUGE_ROLES = {2: 0, 1: 187}  # gauge id -> the vanilla record's role
MAX_GAUGES = 7


def gauge_records(h) -> dict[int, int]:
    """Gauge id -> record index of the records the engine keeps (FUN_0088E310)."""
    out = {}
    seats = h.table("seats")
    for r in h.records:
        if r.type == GAUGE_RECORD_TYPE and r.role != CLUSTER_ROLE and 0 <= r.seat < len(seats):
            gid = struct.unpack_from("<I", seats[r.seat], 0x20)[0]
            if gid < 8:
                out.setdefault(gid, r.index)
    return out


def add_gauge_records(upvh_data: bytes, ids) -> tuple[bytes, list[int]]:
    """Give the hierarchy a gauge record and gauge-table entry for each id in
    `ids` it lacks, so the engine turns that needle too. 19 vanilla hosts carry a
    speedometer only (146 the 1968 Camaro, 230, 249...), 225 (MP4-12C) a
    tachometer only. The new record is a copy of the host's own gauge record
    (same parent, the cluster part; the vanilla role for the id), the speedometer's
    before the tachometer's as in vanilla hierarchies; its entry is a copy of
    that record's entry with the new id, appended to the table (patch_hierarchy
    sets the pivot, dial and sweep). A host without any gauge record (250,
    the Volt's, and 293) gets none: its only dial material is a digital one
    (`*_Digital_Dials`), whose program doesn't read g_InstrumentTransforms, so no
    needle could turn there (research/cockpit.md, "Displays on the steering wheel").
    Returns the new hierarchy and the ids added."""
    from dsfforza.formats import upvh

    h = upvh.parse(upvh_data)
    have = gauge_records(h)
    missing = sorted(set(ids) - set(have), reverse=True)  # speedometer (2) first
    if not have or not missing:
        return upvh_data, []
    data = upvh_data
    added = []
    for gid in missing:
        h = upvh.parse(data)
        have = gauge_records(h)
        if h.counts["seats"] >= MAX_GAUGES or gid not in GAUGE_ROLES:
            break
        src = h.records[min(have.values())]
        if src.subtree != 1:
            break
        seat = h.counts["seats"]
        rec = bytearray(src.raw)
        struct.pack_into("<H", rec, 0x0A, GAUGE_ROLES[gid])
        struct.pack_into("<b", rec, 0x26, seat)
        at = src.index + 1 if gid == 1 else src.index
        records = bytearray(b"".join(r.raw for r in h.records))
        records[at * upvh.RECORD_SIZE : at * upvh.RECORD_SIZE] = rec
        # Every ancestor's subtree grows by one (they all come before `at`).
        p = parent_of(h, src.index)
        while p is not None:
            o = p * upvh.RECORD_SIZE + 0x14
            struct.pack_into("<H", records, o, struct.unpack_from("<H", records, o)[0] + 1)
            p = parent_of(h, p)
        # The fields that follow the tree's shape (upvh.tree_fields: +0x0C bit 0 and
        # the hinge pop counts +0x16/+0x18) are written again for the new tree on every
        # record that followed them before. The record that ended the cluster's subtree
        # popped its hinge there; a leaf before the new one pops nothing.
        source = [k if k < at else k - 1 for k in range(len(h.records) + 1)]
        source[at] = src.index
        records = bytes(upvh.retree(h, records, source))
        entry = bytearray(h.table("seats")[src.seat])
        struct.pack_into("<I", entry, 0x20, gid)
        tables = upvh.HEADER_SIZE + len(h.records) * upvh.RECORD_SIZE
        seats_end = h.offsets["seats"] + seat * 0x30
        out = bytearray(data[: upvh.HEADER_SIZE] + records + data[tables:seats_end] + entry + data[seats_end:])
        struct.pack_into("<I", out, 0x10, len(h.records) + 1)
        out[0x2C] = seat + 1
        data = bytes(out)
        added.append(gid)
    return data, added


# --- driver's hands -------------------------------------------------------------------
# The cockpit hands are one rig for every car (research/cockpit.md, "Driver's hands").
# In game the hands sit at A + H and the skinned wheel at
# A + (v - hinge), where A = steering marker (role 47) + (0, VO3D p538, p559)
# (FUN_005743E0) and H is fixed. When the car steers, both turn about A, about the
# marker's column (FUN_005756E0 -> FUN_00514150). So the marker and p538/p559
# move the wheel and the hands together. Only the hinge, the point of the wheel
# mesh drawn at A, moves the hands against the wheel. The marker's quaternion
# leaves both alone at rest.
#
# The cockpit arms grip at ARMS_GRIPS: each fist (the mean of its hand's 16 joints) in
# the pose frame (origin A, the car's axes: DSF model space), as dsfcars.asi [hands]
# debug=1 logs it before its move (research/cockpit.md, "Hands on Forza's rim"; run
# vm1-20261028-174107, the same on both ported cars of the run, rims 0.141 and 0.166 m):
# 0.177 m from the column, the right fist 49 and the left 52 degrees from the top.
# Both the cockpit arms (kArmsCircle) and the full-body occupant (kBodyCircle, in the
# seat marker's frame) turn their fists about RIG_COLUMN (26.6 degrees up;
# tools/asi/src/mod_hands.cpp).
ARMS_GRIPS = ((0.140, 0.099, 0.044), (-0.133, 0.105, 0.050))  # left (+x), right
# Full-body occupant fists in the seat marker's frame, relative to VANILLA_MARKER_FROM_SEAT
# (left then right; DriverSport default; per-rig measured poses in occupant.OCCUPANT_RIGS):
# DriverSport is 0.193 m from RIG_COLUMN, BODY_GRIP_OUT (1.7 cm) outside a vanilla 0.176 m
# rim (kBodyCircle in tools/asi/src/mod_hands.cpp).
BODY_GRIPS = occupant_rig("DriverSport").grips
BODY_GRIP_OUT = 0.017
RIG_COLUMN = (0.0, 0.448, -0.894)  # DSF model space, towards the driver
HAND_PARAMS = (538, 559)


def _rim_nearest(p, centre, axis, radius):
    d = _sub(p, centre)
    d = _sub(d, _scale(axis, _dot(d, axis)))
    return _add(centre, _scale(_norm(d), radius))


def hand_grips(pivot) -> list[tuple]:
    """Where the cockpit arms grip (ARMS_GRIPS, left then right) when the steering
    pivot (hinge = marker, p538/p559 zero) is at `pivot` (DSF model space)."""
    return [_add(pivot, g) for g in ARMS_GRIPS]


def body_grips(pivot, rig: int | str | OccupantRig | None = None) -> list[tuple]:
    """Where the full-body occupant's fists grip (left then right) about `pivot`
    (VANILLA_MARKER_FROM_SEAT in the seat marker's frame) for `rig`."""
    return [_add(pivot, g) for g in occupant_rig(rig).grips]


def chase_grips(seat, seat_quat, rig: int | str | OccupantRig | None = None) -> tuple[list[tuple], tuple]:
    """The full-body occupant's rest fists and turn axis (unit) in car model space,
    posed from the driver seat marker `(seat, seat_quat)` for `rig` (VSCT byte +3)."""
    grips = [_add(seat, quat_rotate(seat_quat, g)) for g in body_grips(VANILLA_MARKER_FROM_SEAT, rig)]
    return grips, _norm(quat_rotate(seat_quat, RIG_COLUMN))


def chase_grip_error(seat, seat_quat, centre, axis, radius, rig: int | str | OccupantRig | None = None) -> float:
    """Largest distance (m) from the full-body occupant's rest fists (chase_grips)
    to the drawn rim circle shifted outward by BODY_GRIP_OUT (kBodyCircle)."""
    grips, _ = chase_grips(seat, seat_quat, rig)
    unit_axis = _norm(axis)
    return max(math.dist(g, _rim_nearest(g, centre, unit_axis, radius + BODY_GRIP_OUT)) for g in grips)


def hand_shift(centre, axis, radius) -> tuple[float, float, float]:
    """Offset from the Forza wheel centre for the steering hinge and marker,
    along the column only: the least-squares move along the axis that brings the
    arms' grips (hand_grips) to the rim's plane. The engine turns the wheel about
    the marker's direction through the hinge, so any part of the shift in the
    wheel plane makes the hub circle by 2 |shift| sin(angle / 2) while steering
    (research/cockpit.md, "The steering wheel turns about its hub"); the grips
    reach the rim through dsfcars.asi [hands] instead (grip_params)."""
    axis = _norm(axis)
    grips = hand_grips(centre)
    t = 0.0
    for _ in range(8):
        shift = _scale(axis, t)
        moves = [_sub(_rim_nearest(_add(g, shift), centre, axis, radius), _add(g, shift)) for g in grips]
        t += _dot(_mean(moves), axis)
    return _scale(axis, t)


def hand_grip_error(pivot, centre, axis, radius) -> float:
    """Largest distance (m) from an arms grip (hand_grips) to the Forza rim."""
    return max(math.dist(g, _rim_nearest(g, centre, _norm(axis), radius)) for g in hand_grips(pivot))


def hand_params(steering: dict | None = None) -> dict[int, float]:
    """VO3D p538/p559 (the hand rig's offset from the marker) to zero: they move
    the wheel with the hands, away from where Forza puts it (Cuda host:
    -4 cm y, +7.5 cm z). With patch_hierarchy's steering report, also the rim
    dsfcars.asi [hands] puts the driver's hands on (GRIP_PARAMS)."""
    params = dict.fromkeys(HAND_PARAMS, 0.0)
    if steering:
        params.update(grip_params(steering))
    return params


# dsfcars.asi [hands] (tools/asi/src/mod_hands.cpp) moves the driver's hands onto each
# car's rim (research/cockpit.md, "Hands on Forza's rim"). It reads the rim from VO3D
# parameters that nothing in the game uses: type 3 ("unused") in the parameter type table
# at 0x00F3E450, no displacement or immediate reference in Driver.exe at either base
# (spec + 0x2C70, block + 0x2960), set by no vanilla VO3D. Vanilla cars leave them at 0 and
# keep the vanilla grips.
GRIP_RADIUS_PARAM = 95  # the drawn rim's radius (m)
GRIP_ALONG_PARAM = 87  # the rim centre from the steering marker along the engine's column direction (m)
GRIP_PARAMS = (GRIP_RADIUS_PARAM, GRIP_ALONG_PARAM)


def grip_params(steering: dict) -> dict[int, float]:
    """VO3D values for dsfcars.asi [hands] from patch_hierarchy's steering report:
    the rim's radius and its centre's offset from the marker along the column (the
    marker sits on the hub's column, hand_shift). The engine's column direction
    (spec + 0x37F0) is the marker quaternion's +z: away from the driver, the
    opposite of the report's axis. The centre is the marker minus the shift."""
    shift = steering["hands"]["shift"]
    axis = _norm(steering["axis"])
    return {GRIP_RADIUS_PARAM: float(steering["radius"]), GRIP_ALONG_PARAM: _dot(shift, axis)}


def popup_panels(upvh_data: bytes) -> tuple[PopupPanel, ...]:
    """Read every type-1 UPVH panel bound to a POPUP_HEADLAMP (0x4C48) animation track.

    Confirmed-static (Driver.exe 1.04 0x008A5C90 -> 0x008A5220 -> 0x008AA570 and
    0x008A8A50 -> 0x008A8180): kind 1 (mask 0x40) uploads the exact same 32
    g_PanelTransforms (0x00F400F4) as kind 0 and kind 2, so skinning kind-1 pop-up
    vertices to these (slot, model) bindings animates them live with mod_popup_lamps.
    """
    from dsfforza.formats import panel_animation, upvh

    h = upvh.parse(upvh_data)
    if not h.counts["anim_descriptors"]:
        return ()
    anim = panel_animation.read(upvh_data)
    hinges = h.table("hinges")
    out: list[PopupPanel] = []
    for r in h.records:
        if r.type != 1 or r.slot <= 0 or r.model < 0 or not 0 <= r.hinge < len(hinges):
            continue
        bound = anim.bindings.get(r.index, ())
        track = next((anim.tracks[i] for i in bound if anim.tracks[i].kind == panel_animation.POPUP_HEADLAMP), None)
        if track is None or not track.translation:
            continue
        pivot = struct.unpack_from("<3f", hinges[r.hinge])
        out.append(PopupPanel(r.slot, r.model, pivot, track))
    return tuple(out)


def popup_swap_panels(upvh_data: bytes) -> PopupSwapPanels | None:
    """Read paired DOWN (vmask != 0) and UP (vmask == 0) POPUP_SWAP (0x4C53) records
    from the full entry's UPVH.

    Confirmed-static (Driver.exe 1.04 0x008A456B / 0x008A3D6E -> 0x008A21FF -> 0x008A64F0
    -> 0x008A5220/0x008AA570 and 0x008A8A50/0x008A8180): the 64-bit visibility mask test
    (`1ULL << record.model`, including model == 32 in edx) zeroes `g_PanelTransforms[slot]`
    via 0x0049A440 for hidden panels and uploads that exact 32-panel table to kind-1
    (`mask 0x40`) draws, so mod_popup_lamps swaps kind-1 DOWN/UP geometry live.
    """
    from dsfforza.formats import panel_animation, upvh

    h = upvh.parse(upvh_data)
    if not h.counts["anim_descriptors"]:
        return None
    anim = panel_animation.read(upvh_data)
    down = up = None
    for r in h.records:
        if r.type != 1 or r.slot <= 0 or r.model < 0:
            continue
        bound = anim.bindings.get(r.index, ())
        if not any(anim.tracks[i].kind == panel_animation.POPUP_SWAP for i in bound):
            continue
        vmask = struct.unpack_from("<H", r.raw, 0x32)[0]
        if vmask == 0:
            up = (r.slot, r.model)
        else:
            down = (r.slot, r.model)
    if down is None or up is None:
        return None
    return PopupSwapPanels(down[0], down[1], up[0], up[1])


def patch_hierarchy(upvh_data: bytes, host: HostCockpit, place, cf: CockpitFit) -> tuple[bytes, dict]:
    """Move the steering hinge and marker, the gauges and the mirrors to the
    Forza cockpit (all in DSF model space through `place`). The hinge and
    marker sit at the wheel centre plus hand_shift (along the column, so the
    wheel turns about its own hub); dsfcars.asi [hands] moves the vanilla hands
    onto the Forza rim (hand_params in VO3D)."""
    from dsfforza.formats import upvh

    h = upvh.parse(upvh_data)
    data = bytearray(upvh_data)
    report = {}
    centre = place.point(cf.wheel.centre)
    axis = _norm(place.normal(cf.wheel.axis))
    hinge_at = h.offsets["hinges"] + host.wheel_hinge * 0x30
    old_axis = struct.unpack_from("<3f", data, hinge_at + 0x10)
    if _dot(axis, old_axis) < 0:
        axis = _scale(axis, -1)
    shift = hand_shift(centre, axis, cf.wheel.radius)
    pivot = _add(centre, shift)
    struct.pack_into("<3f", data, hinge_at, *pivot)
    struct.pack_into("<3f", data, hinge_at + 0x10, *axis)
    # The vanilla marker quaternion turns (0, 0, -1) onto the column (Desanne: 24.4 deg about x);
    # the engine turns the wheel and hands about it.
    q = quat_from_to((0, 0, -1), axis)
    # Every steering marker: the head camera reads the first, the wheel and the hands the
    # last (host 132 has two; moving only the first left them at the host's wheel).
    for marker in host.wheel_markers or (host.wheel_marker,):
        marker_at = h.offsets["markers"] + marker * 0x20
        struct.pack_into("<3f", data, marker_at, *pivot)
        struct.pack_into("<4f", data, marker_at + 0x10, *q)
    along = _dot(shift, axis)
    report["steering"] = {
        "record": host.wheel_record,
        "hinge": host.wheel_hinge,
        "marker": host.wheel_marker,
        **({"markers": list(host.wheel_markers)} if len(host.wheel_markers) > 1 else {}),
        "centre": [round(c, 4) for c in centre],
        "pivot": [round(c, 5) for c in pivot],
        "axis": [round(c, 4) for c in axis],
        "radius": round(cf.wheel.radius, 4),
        "skin": list(host.wheel_skin),
        "hands": {
            "shift": [round(c, 4) for c in shift],
            "along_column": round(along, 4),
            "in_plane": round(math.sqrt(max(0.0, _dot(shift, shift) - along * along)), 4),
            "grip_error": [
                round(hand_grip_error(centre, centre, axis, cf.wheel.radius), 4),
                round(hand_grip_error(pivot, centre, axis, cf.wheel.radius), 4),
            ],
        },
    }
    moved = []
    for family, gid in GAUGE_IDS.items():
        g = cf.gauges.get(family)
        if g is None or gid not in host.gauge_slots:
            continue
        at = h.offsets["seats"] + host.gauge_slots[gid] * 0x30
        pivot = place.point(g.pivot)
        normal = _norm(place.normal(g.normal))
        cal = cf.calibration.get(family)
        if cal is not None and cal.reverse:
            normal = _scale(normal, -1)  # vanilla counter-clockwise needles (Pacer, Aston tachs) do this
        # Vanilla gauge quaternions turn (0, 0, 1) onto the dial normal (Desanne: 21.8 deg about x);
        # the engine turns the needle right-handed about it.
        struct.pack_into("<3f", data, at, *pivot)
        struct.pack_into("<4f", data, at + 0x10, *quat_from_to((0, 0, 1), normal))
        old_sweep = struct.unpack_from("<I", data, at + 0x24)[0]
        if cal is not None:
            struct.pack_into("<I", data, at + 0x24, cal.sweep)
        moved.append(pivot)
        entry = {
            "id": gid,
            "pivot": [round(c, 4) for c in pivot],
            "normal": [round(c, 4) for c in normal],
            "forza_sweep_deg": round(g.sweep_deg, 1),
            "host_sweep": old_sweep,
        }
        if cal is not None:
            entry.update(
                {
                    "sweep": cal.sweep,
                    "unit": GAUGE_UNITS[family],
                    "reverse": cal.reverse,
                    "rest_deg": round(cal.rest_deg, 2),
                    "dial_max": cal.dial_max,
                    "residual_deg": cal.residual_deg,
                    "source": cal.source,
                }
            )
        report.setdefault("gauges", {})[family] = entry
    if moved and host.gauge_parent_hinge is not None:
        at = h.offsets["hinges"] + host.gauge_parent_hinge * 0x30
        struct.pack_into("<3f", data, at, *_mean(moved))
    for slot in host.mirror_slots:
        at = h.offsets["mirrors"] + slot * 0x10
        x = struct.unpack_from("<f", data, at)[0]
        # DSF +x is the driver's left (Forza -x after the turn).
        side = "left" if x > 0 else "right"
        if side in cf.mirrors:
            struct.pack_into("<3f", data, at, *place.point(cf.mirrors[side]))
            report.setdefault("mirrors", {})[side] = [round(c, 4) for c in place.point(cf.mirrors[side])]
    popups = popup_panels(upvh_data)
    cf.popup_panels = popups
    if popups:
        report["popup_lamps"] = [
            {"slot": p.slot, "model": p.model, "pivot": [round(c, 4) for c in p.pivot]} for p in popups
        ]
    swap = popup_swap_panels(upvh_data)
    cf.popup_swap = swap
    if swap is not None:
        report["popup_swap"] = {
            "down": {"slot": swap.down_slot, "model": swap.down_model},
            "up": {"slot": swap.up_slot, "model": swap.up_model},
        }
    return bytes(data), report


DRIVER_SEAT_ROLE, PASSENGER_SEAT_ROLE = 10, 11
# The driver model in the chase views is one animated rig placed on the driver seat
# marker (role 10), hands included: they hold the wheel only where the vanilla wheel is
# in the seat's frame (research/cockpit.md, "The driver's seat follows the wheel").
# 138 of 147 vanilla cars put the steering marker (role 47) at this point of the seat
# marker's frame within 1 cm, all but two within 2 cm (the seat tilt, 0 or -5 deg,
# turns the frame; `dsff driver_survey vanilla`).
VANILLA_MARKER_FROM_SEAT = (0.0, 0.469, 0.428)
# DriverSport defaults (per-rig Head joint, peak crown, and full 3D upper convex hull of
# John Tanner's posed head mesh live in occupant.OCCUPANT_RIGS).
OCCUPANT_HEAD_ABOVE_SEAT = occupant_rig("DriverSport").head
OCCUPANT_CROWN_ABOVE_SEAT = occupant_rig("DriverSport").crown
OCCUPANT_CROWN_CAP = occupant_rig("DriverSport").crown_hull


def seat_markers(upvh_data: bytes) -> dict[int, int]:
    """Role (10 driver, 11 passenger) -> marker table index."""
    from dsfforza.formats import upvh

    h = upvh.parse(upvh_data)
    out = {}
    for r in h.records:
        if r.type == 3 and r.marker >= 0 and r.role in (DRIVER_SEAT_ROLE, PASSENGER_SEAT_ROLE):
            out.setdefault(r.role, r.marker)
    return out


def seat_for_marker(marker, seat_quat) -> tuple[float, float, float]:
    """The driver seat position that puts the steering marker where vanilla cars have
    it in the seat's frame (VANILLA_MARKER_FROM_SEAT), for a seat turned by seat_quat."""
    return _sub(marker, quat_rotate(seat_quat, VANILLA_MARKER_FROM_SEAT))


def _outer_roof_ys(pts_xz, min_y: float, tris):
    """Vectorized highest y > min_y where each vertical line (px, pz) in `pts_xz`
    ((M, 2) array) meets `tris` ((N, 3, 3) array or sequence of 3-point triangles),
    rejecting non-finite triangles. Returns an (M,) float64 array with NaN where no
    exterior roof lies overhead."""
    import numpy as np

    xz = np.asarray(pts_xz, dtype=np.float64)
    if xz.size == 0:
        return np.empty(0, dtype=np.float64)
    arr = np.asarray(tris, dtype=np.float64)
    if arr.size == 0:
        return np.full(len(xz), np.nan)
    finite = np.all(np.isfinite(arr), axis=(1, 2))
    arr = arr[finite]
    if arr.size == 0:
        return np.full(len(xz), np.nan)
    a, b, c = arr[:, 0, :], arr[:, 1, :], arr[:, 2, :]
    px_min, px_max = float(np.min(xz[:, 0])), float(np.max(xz[:, 0]))
    pz_min, pz_max = float(np.min(xz[:, 1])), float(np.max(xz[:, 1]))
    mask = (
        (np.maximum(np.maximum(a[:, 1], b[:, 1]), c[:, 1]) > min_y)
        & (np.minimum(np.minimum(a[:, 0], b[:, 0]), c[:, 0]) <= px_max)
        & (np.maximum(np.maximum(a[:, 0], b[:, 0]), c[:, 0]) >= px_min)
        & (np.minimum(np.minimum(a[:, 2], b[:, 2]), c[:, 2]) <= pz_max)
        & (np.maximum(np.maximum(a[:, 2], b[:, 2]), c[:, 2]) >= pz_min)
    )
    if not np.any(mask):
        return np.full(len(xz), np.nan)
    a, b, c = a[mask], b[mask], c[mask]
    det = (b[:, 2] - c[:, 2]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 2] - c[:, 2])
    ok = np.abs(det) >= 1e-12
    if not np.any(ok):
        return np.full(len(xz), np.nan)
    a, b, c, det = a[ok], b[ok], c[ok], det[ok]
    px = xz[:, 0:1]
    pz = xz[:, 1:2]
    u = ((b[:, 2] - c[:, 2]) * (px - c[:, 0]) + (c[:, 0] - b[:, 0]) * (pz - c[:, 2])) / det
    v = ((c[:, 2] - a[:, 2]) * (px - c[:, 0]) + (a[:, 0] - c[:, 0]) * (pz - c[:, 2])) / det
    w = 1.0 - u - v
    hit = (u >= -1e-9) & (v >= -1e-9) & (w >= -1e-9)
    ys = u * a[:, 1] + v * b[:, 1] + w * c[:, 1]
    ys_valid = np.where(hit & (ys > min_y), ys, -np.inf)
    out = np.max(ys_valid, axis=1)
    out[~np.isfinite(out)] = np.nan
    return out


def roof_drop(seat, seat_quat, roof_tris, rig: int | str | OccupantRig | None = None) -> tuple[float, float | None]:
    """How far (m) `seat` must drop vertically so every vertex of John Tanner's posed
    head upper convex hull (`occupant_rig(rig).crown_hull`, index 0 = peak `r.crown`)
    clears Forza's outer exterior roof (`roof_tris`, DSF model space, excluding cabin
    sections), and the minimum clearance (m) before any drop (None on an open-top car).
    An open-top / open-cockpit car has no exterior triangle directly above `r.crown`
    (index 0), so rear headrest fairings and roll hoops behind the head do not trigger
    a drop. Returns (0.0, clearance) when the posed head already clears the roof."""
    import numpy as np

    r = occupant_rig(rig)
    head_y = _add(seat, quat_rotate(seat_quat, r.head))[1]
    hull = np.asarray(r.crown_hull, dtype=np.float64)
    qx, qy, qz, qw = seat_quat
    u = np.array([qx, qy, qz], dtype=np.float64)
    t = 2.0 * np.cross(u, hull)
    world = np.asarray(seat, dtype=np.float64) + hull + qw * t + np.cross(u, t)
    rys = _outer_roof_ys(world[:, [0, 2]], head_y, roof_tris)
    if not np.isfinite(rys[0]):
        return 0.0, None
    valid = np.isfinite(rys)
    min_clear = float(np.min(rys[valid] - world[valid, 1]))
    return max(0.0, -min_clear), min_clear


def patch_seats(
    upvh_data: bytes,
    eye_dsf=None,
    roof_tris=None,
    rig: int | str | OccupantRig | None = None,
) -> tuple[bytes, dict]:
    """Move the driver's seat marker (role 10, where the game seats the driver
    model) so the steering marker (role 0x2F, last record) sits where vanilla
    cars have it in the seat's frame (VANILLA_MARKER_FROM_SEAT), and the
    passenger's (role 11) to the mirrored x at the same height and depth.
    When `roof_tris` (Forza's outer exterior body triangles in DSF model space,
    without cabin sections) is given and Tanner's posed head upper hull for
    `rig` (VSCT byte +3) intersects the outer roof, lowers the seat vertically
    by that exact intersection depth (roof_drop). Call after patch_hierarchy
    with VO3D p538/p559 at zero (hand_params). The marker quaternions (seat
    tilt) stay the host's. `eye_dsf` (the head camera) only goes into the
    report, against the occupant's head joint."""
    from dsfforza.formats import upvh

    r = occupant_rig(rig)
    h = upvh.parse(upvh_data)
    slots = seat_markers(upvh_data)
    data = bytearray(upvh_data)
    report: dict = {}
    if DRIVER_SEAT_ROLE not in slots:
        return bytes(data), report
    # The last steering marker: the one the engine turns the hands about (FUN_0088E310).
    rec = [r_ for r_ in h.records if r_.type == 3 and r_.role == STEERING_MARKER_ROLE and r_.marker >= 0][-1]
    marker = struct.unpack_from("<3f", h.table("markers")[rec.marker])
    driver_at = h.offsets["markers"] + slots[DRIVER_SEAT_ROLE] * 0x20
    quat = struct.unpack_from("<4f", data, driver_at + 0x10)
    seat = seat_for_marker(marker, quat)
    drop, clear = roof_drop(seat, quat, roof_tris, rig=r) if roof_tris is not None else (0.0, None)
    if drop > 0.0:
        seat = (seat[0], seat[1] - drop, seat[2])
    for role, pos in ((DRIVER_SEAT_ROLE, seat), (PASSENGER_SEAT_ROLE, (-seat[0], seat[1], seat[2]))):
        if role in slots:
            at = h.offsets["markers"] + slots[role] * 0x20
            report["driver" if role == DRIVER_SEAT_ROLE else "passenger"] = {
                "from": [round(c, 4) for c in struct.unpack_from("<3f", data, at)],
                "to": [round(c, 4) for c in pos],
            }
            struct.pack_into("<3f", data, at, *pos)
    head = _add(seat, quat_rotate(quat, r.head))
    crown = _add(seat, quat_rotate(quat, r.crown))
    report["rig"] = r.name
    report["head"] = [round(c, 4) for c in head]
    report["crown"] = [round(c, 4) for c in crown]
    if clear is not None:
        report["crown_clearance"] = round(clear + drop, 4)
    if drop > 0.0:
        report["roof_drop"] = round(drop, 4)
    if eye_dsf is not None:
        report["head_from_camera"] = [round(b - e, 4) for b, e in zip(head, eye_dsf)]
    return bytes(data), report


# DSF cockpit look-at target (Driver.exe 0x005b6324..0x005b63a0, 0x005b7971..0x005b7a12):
# target = (eye.x + p433, p434, eye.z + p435) in the 180-deg frame (p435 < 0 is forward;
# 149/150 vanilla cars use p435 = -10.0). Setting p433 = 0 and p434 = eye.y matches Forza's
# strictly level 0-deg look direction (CCamCockpit::vt[29], FM4 0x82680710 / FH1 0x82851518).
COCKPIT_LOOK_AHEAD = -10.0


def camera_params(eye_dsf, marker_x: float) -> dict[int, float]:
    """VO3D head camera position (FUN_0088DF80 case 0x14: eye = (marker.x - p430, p431, -p432))
    and level look-at target (0x005b6324 / 0x005b7971: target = (eye.x + p433, p434, eye.z + p435))."""
    return {
        430: marker_x - eye_dsf[0],
        431: eye_dsf[1],
        432: -eye_dsf[2],
        433: 0.0,
        434: eye_dsf[1],
        435: COCKPIT_LOOK_AHEAD,
    }


def head_camera(upvh_data: bytes, vo3d_data: bytes) -> tuple[tuple, tuple]:
    """(eye, steering marker) in DSF model space, as the engine computes them:
    eye from the first role-0x2F marker's x (FUN_0088D3B0), steering marker from the
    last (FUN_0088E310)."""
    from dsfforza.formats import upvh

    h = upvh.parse(upvh_data)
    markers = [r for r in h.records if r.type == 3 and r.role == STEERING_MARKER_ROLE and r.marker >= 0]
    if not markers:
        raise ValueError("no steering marker (record type 3, role 0x2F) in the hierarchy")
    first = struct.unpack_from("<3f", h.table("markers")[markers[0].marker])
    last = struct.unpack_from("<3f", h.table("markers")[markers[-1].marker])
    v = VO3D.parse(vo3d_data)
    return (first[0] - v.get(430), v.get(431), -v.get(432)), last
